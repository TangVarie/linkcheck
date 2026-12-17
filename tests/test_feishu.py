"""飞书读写层的测试。全部离线：用假的 transport 顶掉网络。

这一层是生产表唯一的写入路径，此前零测试覆盖。重点钉四件事：
读记录要翻页翻到底、写回要把坏行隔离出来而不是整批陪葬、
取 token 要能扛一次网络抖动、错误信息要带得上排查线索。
"""

import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from xhsearch import feishu, transport


def ok(payload: dict) -> transport.Response:
    return transport.Response(200, "application/json",
                              json.dumps({"code": 0, "data": payload}, ensure_ascii=False),
                              "req-ok")


def feishu_err(code: int, msg: str) -> transport.Response:
    return transport.Response(200, "application/json",
                              json.dumps({"code": code, "msg": msg}, ensure_ascii=False),
                              "req-err")


def make_table() -> feishu.Bitable:
    table = feishu.Bitable("app-id", "app-secret", "app-token", "table-id")
    # 测试不走真鉴权，直接塞一个没过期的 token。
    table._token = feishu._Token("test-token", float("inf"))
    return table


class TestSearchPagination(unittest.TestCase):
    def test_follows_page_token_to_the_end(self):
        pages = [
            ok({"items": [{"record_id": "rec1"}],
                "has_more": True, "page_token": "tok+special="}),
            ok({"items": [{"record_id": "rec2"}], "has_more": False}),
        ]
        urls: list[str] = []

        def fake_post(url, headers, body, timeout=30.0):
            urls.append(url)
            return pages[len(urls) - 1]

        with mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep"):
            records = make_table().search(["链接"])

        self.assertEqual([r["record_id"] for r in records], ["rec1", "rec2"])
        self.assertEqual(len(urls), 2)
        # page_token 是服务端的不透明字符串，必须 URL 编码后再拼。
        self.assertIn("page_token=tok%2Bspecial%3D", urls[1])


class TestTransientReadRetry(unittest.TestCase):
    """读接口上飞书说「过一会儿再试」的业务码（1254002 / 1254607）要退避重发。

    2026-10 线上：queue 模式两张表同一轮各报一次 1254002，其余表照常，之后自己好了。
    它是 HTTP 200 带业务码，传输层当成功响应、从不重试——一次抖动就是这张表
    这一轮整张不巡查。"""

    def _search(self, responses, **kwargs):
        sent: list[tuple[str, dict]] = []

        def fake_post(url, headers, body, timeout=30.0):
            sent.append((url, json.loads(body)))
            return responses[len(sent) - 1]

        with mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep") as slept:
            result = make_table().search(["链接"], **kwargs)
        return result, sent, slept

    def test_a_blip_is_retried_and_the_table_is_read(self):
        records, sent, slept = self._search([
            feishu_err(1254002, "Fail"),
            ok({"items": [{"record_id": "rec1"}], "has_more": False}),
        ], filter_spec={"conjunction": "and", "conditions": []})
        self.assertEqual([r["record_id"] for r in records], ["rec1"])
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0][1], sent[1][1], "重发的是同一个请求")
        self.assertEqual(slept.call_count, 1, "重发前要退避，不能立刻捶回去")

    def test_a_retry_on_page_two_does_not_reread_page_one(self):
        records, sent, _ = self._search([
            ok({"items": [{"record_id": "rec1"}], "has_more": True, "page_token": "p2"}),
            feishu_err(1254002, "Fail"),
            ok({"items": [{"record_id": "rec2"}], "has_more": False}),
        ])
        self.assertEqual([r["record_id"] for r in records], ["rec1", "rec2"])
        self.assertNotIn("page_token", sent[0][0])
        self.assertIn("page_token=p2", sent[1][0])
        self.assertIn("page_token=p2", sent[2][0])

    def test_data_not_ready_is_retried_too(self):
        """1254607 是 HTTP 400：传输层只重试 0/429/5xx，原来同样一次就放弃。"""
        not_ready = transport.Response(
            400, "application/json",
            json.dumps({"code": 1254607, "msg": "Data not ready, please try again later"}),
            "req-400")
        records, sent, _ = self._search([
            not_ready, ok({"items": [{"record_id": "rec1"}], "has_more": False})])
        self.assertEqual(len(records), 1)
        self.assertEqual(len(sent), 2)

    def test_rate_limit_is_retried_too(self):
        """1254290 TooManyRequest：sweep 改成每 5 分钟一轮后，和面板每分钟读表撞上，
        面板上一张表整张报「读记录失败」。频控挡下的请求没执行，等一下重发就好。"""
        records, sent, slept = self._search([
            feishu_err(feishu.RATE_LIMIT_CODE, "TooManyRequest"),
            ok({"items": [{"record_id": "rec1"}], "has_more": False}),
        ])
        self.assertEqual([r["record_id"] for r in records], ["rec1"])
        self.assertEqual(len(sent), 2)
        self.assertEqual(slept.call_count, 1)

    def test_a_write_conflict_on_a_read_is_retried_too(self):
        """1254291 写冲突：2026-11-09 sweep 读 SPX 时撞上（有人在同时写这张表），
        原来一次就放弃，整张表这一轮跳过、退出码 1，Railway 记成 Crashed。读不改表，
        等一下重发就好。"""
        records, sent, slept = self._search([
            feishu_err(feishu.WRITE_CONFLICT_CODE, "LockNotObtainedError"),
            ok({"items": [{"record_id": "rec1"}], "has_more": False}),
        ])
        self.assertEqual([r["record_id"] for r in records], ["rec1"])
        self.assertEqual(len(sent), 2)
        self.assertEqual(slept.call_count, 1)

    def test_an_internal_error_on_a_read_is_retried_too(self):
        """1255001 InternalError：2026-11-26 14:44–14:54 飞书抖了十分钟，cron 两轮读
        「TUGE_phase1」各报一次、整张跳过、退出码 1，Railway 记成失败；同一轮别的表照常。"""
        records, sent, slept = self._search([
            feishu_err(feishu.INTERNAL_ERROR_CODE, "InternalError"),
            ok({"items": [{"record_id": "rec1"}], "has_more": False}),
        ])
        self.assertEqual([r["record_id"] for r in records], ["rec1"])
        self.assertEqual((len(sent), slept.call_count), (2, 1))

    def test_it_gives_up_after_a_bounded_number_of_tries_and_says_so(self):
        with self.assertRaises(feishu.FeishuError) as ctx:
            self._search([feishu_err(1254002, "Fail")] * feishu._READ_ATTEMPTS)
        self.assertEqual(ctx.exception.code, 1254002)
        self.assertIn(f"连试了 {feishu._READ_ATTEMPTS} 次", str(ctx.exception),
                      "日志里要分得清一次抖动和一直读不出来")

    def test_other_errors_are_not_retried(self):
        """权限、列名这类每次都一样的错，重试只是白等。"""
        for code in (91403, 1254045, 99991672):
            with self.subTest(code):
                with self.assertRaises(feishu.FeishuError):
                    self._search([feishu_err(code, "nope")] * 3)

    def test_other_errors_cost_exactly_one_request(self):
        calls = {"n": 0}

        def fake_post(url, headers, body, timeout=30.0):
            calls["n"] += 1
            return feishu_err(1254045, "FieldNameNotFound")

        with mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep"):
            with self.assertRaises(feishu.FeishuError):
                make_table().search(["链接"])
        self.assertEqual(calls["n"], 1)

    def test_batch_get_is_retried(self):
        responses = [feishu_err(1254002, "Fail"), ok({"records": [{"record_id": "a"}]})]
        calls = {"n": 0}

        def fake_post(url, headers, body, timeout=30.0):
            calls["n"] += 1
            return responses[calls["n"] - 1]

        with mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep"):
            got = make_table().batch_get(["a"])
        self.assertEqual([r["record_id"] for r in got], ["a"])
        self.assertEqual(calls["n"], 2)

    def test_the_column_list_is_retried_and_still_none_when_it_never_clears(self):
        """读不到列清单 cron 会整张表拒跑这一轮——一次抖动不该落到这一步。"""
        good = ok({"items": [{"field_name": "反馈链接", "type": 1}], "has_more": False})
        with mock.patch.object(transport, "get",
                               side_effect=[feishu_err(1254002, "Fail"), good]), \
             mock.patch("time.sleep"):
            meta = make_table().fields_meta()
        self.assertEqual(meta["反馈链接"]["type"], 1)
        with mock.patch.object(transport, "get",
                               return_value=feishu_err(1254002, "Fail")) as got, \
             mock.patch("time.sleep"):
            self.assertIsNone(make_table().fields_meta())
        self.assertEqual(got.call_count, feishu._READ_ATTEMPTS)

    def test_writes_are_not_retried_on_the_same_code(self):
        """1254002 也可能是「其实写进去了、回包说失败」——写不能盲目重发。"""
        calls = {"n": 0}

        def fake_post(url, headers, body, timeout=30.0):
            calls["n"] += 1
            return feishu_err(1254002, "Fail")

        with mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep"):
            with self.assertRaises(feishu.FeishuError):
                make_table().batch_update([{"record_id": "a", "fields": {"x": 1}}],
                                          errors=[])
        self.assertEqual(calls["n"], 1)


class TestBatchUpdateIsolation(unittest.TestCase):
    """batch_update 是全成功或全失败：一个坏行不该让同分片的好行陪葬，
    更不该让后续分片全部丢掉。"""

    def run_update(self, updates, errors=None):
        def fake_post(url, headers, body, timeout=30.0):
            payload = json.loads(body)
            records = payload.get("records") or []
            if any(r.get("record_id") == "bad" for r in records):
                return feishu_err(1254005, "RecordIdNotFound")
            return ok({})

        with mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep"):
            return make_table().batch_update(updates, errors=errors)

    def test_bad_row_is_isolated_and_good_rows_are_written(self):
        updates = [{"record_id": rid, "fields": {"x": 1}} for rid in ("a", "bad", "c", "d")]
        errors: list = []
        written = self.run_update(updates, errors)
        self.assertEqual(written, 3)
        self.assertEqual([rid for rid, _ in errors], ["bad"])
        self.assertEqual(errors[0][1].code, 1254005)

    def test_without_collector_raises_summary_after_trying_everything(self):
        updates = [{"record_id": rid, "fields": {"x": 1}} for rid in ("a", "bad", "c")]
        with self.assertRaises(feishu.FeishuError) as ctx:
            self.run_update(updates)
        self.assertIn("1 行写回失败", str(ctx.exception))
        self.assertIn("2 行已写回", str(ctx.exception))
        self.assertIn("bad", str(ctx.exception))

    def test_table_level_error_is_not_bisected(self):
        """表级错误（权限/列名）每个子分片都会同样失败：二分只会把一次失败
        放大成上千次请求。必须立刻抛出，而不是逐行捶打飞书接口。"""
        calls = {"n": 0}

        def fake_post(url, headers, body, timeout=30.0):
            calls["n"] += 1
            return feishu_err(91403, "Forbidden")

        updates = [{"record_id": rid, "fields": {"x": 1}} for rid in ("a", "b", "c", "d")]
        with mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep"):
            with self.assertRaises(feishu.FeishuError) as ctx:
                make_table().batch_update(updates, errors=[])
        self.assertEqual(calls["n"], 1)          # 一次失败就收手，不二分
        self.assertEqual(ctx.exception.code, 91403)

    def test_all_good_rows_write_in_one_call(self):
        calls = {"n": 0}

        def fake_post(url, headers, body, timeout=30.0):
            calls["n"] += 1
            return ok({})

        with mock.patch.object(transport, "post", side_effect=fake_post):
            written = make_table().batch_update(
                [{"record_id": "a", "fields": {}}, {"record_id": "b", "fields": {}}])
        self.assertEqual(written, 2)
        self.assertEqual(calls["n"], 1)   # 没有失败就不该有二分开销


class TestErrorCodeContract(unittest.TestCase):
    """错误码契约（COR-001）。这张表校对自官方 batch_update 文档：
    1254043 是行级的「记录不存在」，1254291 是**整块**的写冲突。
    把冲突当行级错误二分，会在冲突最严重的时候用最大的请求量去捶打同一张表。"""

    def test_write_conflict_retries_the_whole_chunk_without_bisecting(self):
        bodies: list[list[str]] = []

        def fake_post(url, headers, body, timeout=30.0):
            records = json.loads(body).get("records") or []
            bodies.append([r["record_id"] for r in records])
            # 前两次冲突，第三次成功
            if len(bodies) <= 2:
                return feishu_err(1254291, "write conflict")
            return ok({})

        updates = [{"record_id": f"rec{i}", "fields": {"x": 1}} for i in range(8)]
        with mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep"):
            written = make_table().batch_update(updates, errors=[])

        self.assertEqual(written, 8)
        # 三次请求，每次都是**同样的 8 行**——一次都没有被拆开
        self.assertEqual(len(bodies), 3)
        for sent in bodies:
            self.assertEqual(len(sent), 8)

    def test_write_conflict_that_never_clears_raises_and_still_does_not_bisect(self):
        calls = {"n": 0}

        def fake_post(url, headers, body, timeout=30.0):
            calls["n"] += 1
            self.assertEqual(len(json.loads(body)["records"]), 8)
            return feishu_err(1254291, "write conflict")

        updates = [{"record_id": f"rec{i}", "fields": {"x": 1}} for i in range(8)]
        with mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep"):
            with self.assertRaises(feishu.FeishuError) as ctx:
                make_table().batch_update(updates, errors=[])
        self.assertEqual(ctx.exception.code, 1254291)
        # 退避次数有上界；旧写法这里是 2n-1 = 15 次立即请求
        self.assertEqual(calls["n"], feishu._CONFLICT_ATTEMPTS)

    def test_rate_limit_on_write_back_retries_the_whole_chunk(self):
        """写回撞上限流：这些行的结果已经付过钱了，丢掉就是白花。
        限流的请求没被执行，整块退避重发，不拆、不会写两遍。"""
        bodies: list[list[str]] = []

        def fake_post(url, headers, body, timeout=30.0):
            bodies.append([r["record_id"] for r in json.loads(body).get("records") or []])
            if len(bodies) == 1:
                return feishu_err(feishu.RATE_LIMIT_CODE, "TooManyRequest")
            return ok({})

        updates = [{"record_id": f"rec{i}", "fields": {"x": 1}} for i in range(8)]
        with mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep") as slept:
            written = make_table().batch_update(updates, errors=[])
        self.assertEqual(written, 8)
        self.assertEqual([len(b) for b in bodies], [8, 8], "整块重发，没有二分")
        self.assertEqual(slept.call_count, 1, "重发前要退避")

    def test_rate_limit_that_never_clears_is_bounded_and_explained(self):
        calls = {"n": 0}

        def fake_post(url, headers, body, timeout=30.0):
            calls["n"] += 1
            return feishu_err(feishu.RATE_LIMIT_CODE, "TooManyRequest")

        with mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep"):
            with self.assertRaises(feishu.FeishuError) as ctx:
                make_table().batch_update([{"record_id": "a", "fields": {"x": 1}}], errors=[])
        self.assertEqual(ctx.exception.code, feishu.RATE_LIMIT_CODE)
        self.assertEqual(calls["n"], feishu._CONFLICT_ATTEMPTS)
        self.assertIn("请求过快", ctx.exception.hint)

    def test_record_id_not_found_is_the_code_that_gets_bisected(self):
        """1254043 RecordIdNotFound：这一行的问题不影响别的行，隔离出来其余照写。"""
        def fake_post(url, headers, body, timeout=30.0):
            records = json.loads(body).get("records") or []
            if any(r["record_id"] == "deleted" for r in records):
                return feishu_err(1254043, "RecordIdNotFound")
            return ok({})

        updates = [{"record_id": rid, "fields": {"x": 1}}
                   for rid in ("a", "b", "c", "deleted", "e", "f", "g", "h")]
        errors: list = []
        with mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep"):
            written = make_table().batch_update(updates, errors=errors)
        self.assertEqual(written, 7)
        self.assertEqual([rid for rid, _ in errors], ["deleted"])
        self.assertEqual(errors[0][1].code, 1254043)


class TestBatchCreateDeleteBackoff(unittest.TestCase):
    """新增 / 删行和写回一样，限流（1254290）、写冲突（1254291）整片退避重发。

    原来只有 batch_update 退避：巡检留痕、注册表新增一次 1254290 就整批失败，
    日报因此判成不完整。可能已经执行过的码（1254002 等）照旧不重发。
    """

    TOKEN = feishu.idempotency_key("留痕-测试")

    def test_batch_create_retries_a_rate_limited_chunk_with_the_same_token(self):
        urls: list[str] = []

        def fake_post(url, headers, body, timeout=30.0):
            urls.append(url)
            if len(urls) == 1:
                return feishu_err(feishu.RATE_LIMIT_CODE, "TooManyRequest")
            return ok({"records": [{"record_id": "recNEW"}]})

        with mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep") as slept:
            got = make_table().batch_create([{"fields": {"a": "b"}}], client_token=self.TOKEN)
        self.assertEqual(got, ["recNEW"])
        self.assertEqual(len(urls), 2)
        self.assertIn(f"client_token={self.TOKEN}", urls[0])
        self.assertEqual(urls[0], urls[1], "同一片重发用同一个幂等键，飞书才会去重")
        self.assertEqual(slept.call_count, 1, "重发前要退避")

    def test_batch_create_does_not_resend_a_maybe_executed_failure(self):
        calls = {"n": 0}

        def fake_post(url, headers, body, timeout=30.0):
            calls["n"] += 1
            return feishu_err(1254002, "Fail")

        with mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep"):
            with self.assertRaises(feishu.FeishuError) as ctx:
                make_table().batch_create([{"fields": {"a": "b"}}], client_token=self.TOKEN)
        self.assertEqual(ctx.exception.code, 1254002)
        self.assertEqual(calls["n"], 1)

    def test_batch_delete_retries_a_rate_limited_chunk(self):
        bodies: list[list[str]] = []

        def fake_post(url, headers, body, timeout=30.0):
            bodies.append(json.loads(body)["records"])
            if len(bodies) == 1:
                return feishu_err(feishu.RATE_LIMIT_CODE, "TooManyRequest")
            return ok({})

        with mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep") as slept:
            self.assertEqual(make_table().batch_delete(["rec1", "rec2"]), 2)
        self.assertEqual(bodies, [["rec1", "rec2"], ["rec1", "rec2"]])
        self.assertEqual(slept.call_count, 1)

    def test_rate_limit_that_never_clears_is_bounded(self):
        calls = {"n": 0}

        def fake_post(url, headers, body, timeout=30.0):
            calls["n"] += 1
            return feishu_err(feishu.RATE_LIMIT_CODE, "TooManyRequest")

        with mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep"):
            with self.assertRaises(feishu.FeishuError) as ctx:
                make_table().batch_create([{"fields": {"a": "b"}}], client_token=self.TOKEN)
        self.assertEqual(ctx.exception.code, feishu.RATE_LIMIT_CODE)
        self.assertEqual(calls["n"], feishu._CONFLICT_ATTEMPTS)


class TestNonNumericCode(unittest.TestCase):
    """上游/代理返回一个非数字 code 时，必须是 FeishuError 而不是裸 ValueError
    ——后者不是 FeishuError，会绕过 CLI 的按表隔离，整轮异常退出（COR-011）。"""

    def test_check_wraps_bad_code_in_feishu_error(self):
        resp = transport.Response(
            200, "application/json",
            json.dumps({"code": "oops", "msg": "网关改写了响应",
                        "request_id": "req-xyz"}),
            "req-header")
        with self.assertRaises(feishu.FeishuError) as ctx:
            feishu._check(resp)
        self.assertEqual(ctx.exception.code, -1)
        self.assertIn("oops", str(ctx.exception))       # 原始 code 还在
        self.assertIn("req-xyz", str(ctx.exception))    # request_id 还在

    def test_parse_code_handles_every_shape(self):
        self.assertEqual(feishu.parse_code(1254043), 1254043)
        self.assertEqual(feishu.parse_code("1254043"), 1254043)
        self.assertEqual(feishu.parse_code("oops"), -1)
        self.assertEqual(feishu.parse_code(None), -1)
        self.assertEqual(feishu.parse_code(True), -1)   # bool 不是错误码


class TestPaginationGuards(unittest.TestCase):
    """上游/代理反复返回同一个 page_token 时不能无限翻页——
    进程会被挂住，后续的 cron 会因为「上一轮还在跑」被永远跳过（ROB-008）。"""

    def test_page_guard_can_always_reach_the_record_cap(self):
        """两道闸必须对得上。页数闸写死 200 页时，默认 page_size=200 只能翻到
        40,000 行——一张 45,000 行的合法大表会被页数闸拦下，
        而它明明没超过 50,000 行的行数硬上限。"""
        for page_size in (100, 200, 500):
            with self.subTest(page_size=page_size):
                reachable = feishu._page_limit(page_size) * page_size
                self.assertGreaterEqual(reachable, feishu.MAX_RECORDS_HARD_CAP)

    def test_repeated_page_token_aborts(self):
        calls = {"n": 0}

        def fake_post(url, headers, body, timeout=30.0):
            calls["n"] += 1
            return ok({"items": [{"record_id": f"rec{calls['n']}"}],
                       "has_more": True, "page_token": "same-token"})

        with mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep"):
            with self.assertRaises(feishu.FeishuError) as ctx:
                make_table().search(["链接"])
        self.assertIn("重复的 page_token", str(ctx.exception))
        self.assertLessEqual(calls["n"], 3)   # 两页之内就收手


class TestTimestampRange(unittest.TestCase):
    """超范围的日期值必须在读的时候就变成 None：
    留到 datetime.fromtimestamp 那一步会抛 OverflowError，
    而那个调用发生在**选行阶段**，一格脏数据能让整张表一行都刷不了（COR-007）。"""

    def test_absurd_values_become_none(self):
        for value in (10 ** 30, -(10 ** 30), 10 ** 18):
            self.assertIsNone(feishu.read_timestamp_ms(value), value)

    def test_normal_values_survive(self):
        self.assertEqual(feishu.read_timestamp_ms(1_755_000_000_000), 1_755_000_000_000)
        # 秒级时间戳照旧宽松兼容
        self.assertEqual(feishu.read_timestamp_ms(1_755_000_000), 1_755_000_000_000)


class TestTokenRetry(unittest.TestCase):
    def test_one_network_blip_does_not_kill_the_run(self):
        responses = [
            transport.Response(0, "", "网络错误：timed out"),
            transport.Response(200, "application/json",
                               json.dumps({"code": 0, "tenant_access_token": "tok-1",
                                           "expire": 7200})),
        ]
        with mock.patch.object(transport, "post", side_effect=responses), \
             mock.patch("time.sleep"):
            table = feishu.Bitable("a", "b", "c", "d")
            self.assertEqual(table.token(), "tok-1")


class TestErrorContext(unittest.TestCase):
    def test_non_json_response_keeps_status_and_request_id(self):
        """网关吐 HTML 时，「响应不是 JSON：None」等于把排查线索全丢了。"""
        bad = transport.Response(502, "text/html", "<html>bad gateway</html>", "rid-42")
        with mock.patch.object(transport, "post", return_value=bad), \
             mock.patch("time.sleep"):
            with self.assertRaises(feishu.FeishuError) as ctx:
                make_table().search(["链接"])
        text = str(ctx.exception)
        self.assertIn("502", text)
        self.assertIn("bad gateway", text)
        self.assertIn("rid-42", text)


class TestReadKeywords(unittest.TestCase):
    def test_multi_select_list(self):
        self.assertEqual(feishu.read_keywords(["西地那非口溶膜", "cGMP因子"]),
                         ["西地那非口溶膜", "cGMP因子"])

    def test_rich_text_list_is_not_swallowed(self):
        """单行文本列的返回形态是富文本分段（带 text 的对象）。
        按多选取会全部丢掉——关键词静默消失，「关键词命中」永远不更新。"""
        value = [{"text": "西地那非口溶膜、cGMP因子", "type": "text"}]
        self.assertEqual(feishu.read_keywords(value),
                         ["西地那非口溶膜", "cGMP因子"])

    def test_plain_text_split_and_dedup(self):
        self.assertEqual(feishu.read_keywords("甲，乙、甲; 丙\n丁"),
                         ["甲", "乙", "丙", "丁"])

    def test_space_inside_keyword_survives(self):
        self.assertEqual(feishu.read_keywords("cGMP 因子、OKMAN口溶膜"),
                         ["cGMP 因子", "OKMAN口溶膜"])

    def test_empty(self):
        self.assertEqual(feishu.read_keywords(None), [])
        self.assertEqual(feishu.read_keywords(""), [])


class TestLoadRowsFieldFiltering(unittest.TestCase):
    """search 按名字请求列：请求一个还没建的列会让整个 search 报 1254045，
    一行都读不到——所以读侧也要按表里实际存在的列过滤。"""

    class _StubTable:
        def __init__(self):
            self.requested_fields = None

        def search(self, field_names, *, filter_spec=None, max_records=None):
            self.requested_fields = list(field_names)
            return []

    def test_missing_columns_are_not_requested(self):
        from xhsearch import runner
        from xhsearch.config import Settings

        settings = Settings()
        f = settings.fields
        table = self._StubTable()
        known = {f.link, f.publish_time, f.monitoring, f.queued,
                 f.traffic_status, f.comment_count, f.last_updated,
                 f.consecutive_failures, f.comment_status}
        # 表里没建 评论关键词/负面词/置顶状态 —— 请求里就不该出现它们
        runner.load_rows(table, settings, known_fields=known)
        self.assertNotIn(f.seed_keywords, table.requested_fields)
        self.assertNotIn(f.negative_keywords, table.requested_fields)
        self.assertNotIn(f.pinned_status, table.requested_fields)
        self.assertIn(f.link, table.requested_fields)

    def test_pin_status_cell_is_read_as_text(self):
        """「置顶状态」的现值是「掉了/从来没有」区分的唯一依据。
        单选列读回来可能是字符串也可能是带 text 的对象，必须拼回纯文本——
        读错形态的话，掉落判定要么永不触发、要么每轮误报。"""
        from xhsearch import runner
        from xhsearch.config import Settings

        settings = Settings()
        f = settings.fields

        class _Table:
            def search(self, field_names, *, filter_spec=None, max_records=None):
                self.requested = list(field_names)
                return [{"record_id": "rec1", "fields": {
                    f.link: "https://www.xiaohongshu.com/explore/" + "a" * 24,
                    f.pinned_status: "置顶成功",
                }}]

        table = _Table()
        rows = runner.load_rows(table, settings, only_due=False)
        self.assertEqual(rows[0].pin_status, "置顶成功")
        self.assertIn(f.pinned_status, table.requested)

    def test_surge_time_cell_is_read_back(self):
        """「起量时间」的现值决定这一轮写不写它（只记第一次）。
        读不回来的话每一轮起量都会重新盖戳，第一次起量的时刻就丢了。"""
        from xhsearch import runner
        from xhsearch.config import Settings

        settings = Settings()
        f = settings.fields

        class _Table:
            def search(self, field_names, *, filter_spec=None, max_records=None):
                self.requested = list(field_names)
                return [{"record_id": "rec1", "fields": {
                    f.link: "https://www.xiaohongshu.com/explore/" + "a" * 24,
                    f.surge_time: 1_755_000_000_000,
                }}]

        table = _Table()
        rows = runner.load_rows(table, settings, only_due=False)
        self.assertEqual(rows[0].surge_time_ms, 1_755_000_000_000)
        self.assertIn(f.surge_time, table.requested)

    def test_queue_mode_without_queued_column_does_nothing(self):
        """「排队刷新」列没建时 queue 模式必须空转——退化成无过滤全表刷新
        会花掉一整轮 sweep 的钱。"""
        from xhsearch import runner
        from xhsearch.config import Settings

        settings = Settings()
        table = self._StubTable()
        rows = runner.load_rows(table, settings, only_queued=True,
                                known_fields={settings.fields.link})
        self.assertEqual(rows, [])
        self.assertIsNone(table.requested_fields)   # 连 search 都没发

    def test_queue_does_not_filter_on_the_monitoring_checkbox(self):
        """勾「排队刷新」是**主动的单次取数请求**，和「这一行日常要不要维护」
        是两件事。旧行为是 `是否巡查=true AND 排队刷新=true`：取消巡查的行
        勾了永远不会被接走，勾也永远不会被清掉（清勾是处理完顺带做的），
        而面板还回一句「cron 五分钟内接手」——一句不成立的承诺。
        """
        from xhsearch import runner
        from xhsearch.config import Settings

        settings = Settings()
        f = settings.fields

        class _Table:
            def __init__(self):
                self.filter_spec = None

            def search(self, field_names, *, filter_spec=None, max_records=None):
                self.filter_spec = filter_spec
                return []

        queue_table = _Table()
        runner.load_rows(queue_table, settings, only_due=False, only_queued=True)
        names = [c["field_name"] for c in queue_table.filter_spec["conditions"]]
        self.assertEqual(names, [f.queued])
        self.assertNotIn(f.monitoring, names)

        # sweep 那一侧一个字没变：日常巡查照旧只看勾着「是否巡查」的行。
        sweep_table = _Table()
        runner.load_rows(sweep_table, settings, only_due=False)
        self.assertEqual([c["field_name"] for c in sweep_table.filter_spec["conditions"]],
                         [f.monitoring])

    def test_a_queued_row_with_monitoring_off_is_refreshed(self):
        from xhsearch import runner
        from xhsearch.config import Settings

        settings = Settings()
        f = settings.fields

        class _Table:
            def search(self, field_names, *, filter_spec=None, max_records=None):
                return [{"record_id": "rec1", "fields": {
                    f.link: "https://xhslink.com/a",
                    f.monitoring: False,
                    f.queued: True,
                }}]

        rows = runner.load_rows(_Table(), settings, only_due=False, only_queued=True)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].queued)
        self.assertFalse(rows[0].monitoring, "没开巡查这件事要读回来，日志里要说")

    def test_a_row_without_the_monitoring_cell_counts_as_monitored(self):
        """定点读（batch_get）和老快照都可能不带这一列。默认 False 会让日志
        把一整批正常的行说成「没开巡查」。"""
        from xhsearch import runner
        from xhsearch.config import Settings

        settings = Settings()
        row = runner.row_from_record({"record_id": "r", "fields": {}}, settings)
        self.assertTrue(row.monitoring)

    def test_sweep_without_timestamp_column_does_nothing(self):
        """「最近检查时间」列没建时 sweep 必须空转：分层刷新失去依据，
        每一行都会被判成该刷，一轮就是全表重刷；写回侧又写不进时间戳，
        下一轮照样全刷——烧钱死循环。"""
        from xhsearch import runner
        from xhsearch.config import Settings

        settings = Settings()
        f = settings.fields
        table = self._StubTable()
        rows = runner.load_rows(table, settings, only_due=True,
                                known_fields={f.link, f.monitoring, f.queued})
        self.assertEqual(rows, [])
        self.assertIsNone(table.requested_fields)   # 连 search 都没发


class TestDispatchOrderIsFair(unittest.TestCase):
    """派发顺序 = 等得最久的先走，不是飞书返回的表顺序。

    `refresh` 就按 load_rows 给的顺序派发，而单轮预算（MAX_RECORDS_PER_RUN /
    MAX_YUAN_PER_RUN / 软截止）是从前往后花的。不排序的话，到期行数长期
    超过单轮容量时，排在表上面的那批每轮都先花掉预算、表尾那批永远轮不到
    ——运营看到的就是「有些行像被遗忘了一样」。
    """

    NOW = datetime(2026, 8, 21, 12, 0, tzinfo=timezone.utc)

    def _table(self, spec):
        """spec: [(record_id, 帖龄天, 上次检查几小时前 或 None)]，按表顺序给。"""
        from xhsearch.config import Settings
        f = Settings().fields
        items = []
        for record_id, age_days, checked_hours_ago in spec:
            cells = {
                f.link: "https://www.xiaohongshu.com/explore/" + "a" * 24,
                f.publish_time: int(
                    (self.NOW - timedelta(days=age_days)).timestamp() * 1000),
                f.queued: True,
            }
            if checked_hours_ago is not None:
                cells[f.last_updated] = int(
                    (self.NOW - timedelta(hours=checked_hours_ago)).timestamp() * 1000)
            items.append({"record_id": record_id, "fields": cells})

        class _Table:
            def search(self, field_names, *, filter_spec=None, max_records=None):
                return items
        return _Table()

    def _ids(self, **kwargs):
        from xhsearch import runner
        from xhsearch.config import Settings
        table = kwargs.pop("table")
        return [r.record_id for r in runner.load_rows(
            table, Settings(), now=self.NOW, **kwargs)]

    def test_the_most_overdue_row_goes_first(self):
        # 表顺序：刚到期的在最前，逾期最久的在最后。
        table = self._table([("just", 1, 9),      # 8h 档，逾期 1 小时
                             ("never", 1, None),  # 从没刷过
                             ("worst", 1, 40)])   # 8h 档，逾期 32 小时
        self.assertEqual(self._ids(table=table, only_due=True),
                         ["never", "worst", "just"])

    def test_rows_that_wait_the_same_keep_their_table_order(self):
        """并列时保持表内顺序：排序是稳定的，不该把表搅乱。"""
        table = self._table([("a", 1, 9), ("b", 1, 9), ("c", 1, 9)])
        self.assertEqual(self._ids(table=table, only_due=True), ["a", "b", "c"])

    def test_a_hot_row_outranks_a_cold_one_that_waited_longer_in_absolute_terms(self):
        """比的是「逾期多久」，不是「距上次多久」——老帖本来就该刷得慢。"""
        table = self._table([("cold", 20, 80),   # 72h 档，逾期 8 小时
                             ("hot", 1, 30)])    # 8h 档，逾期 22 小时
        self.assertEqual(self._ids(table=table, only_due=True), ["hot", "cold"])

    def test_queue_mode_serves_the_stalest_data_first(self):
        """排队刷新没有「到期」可言（勾了就是要看），按数据最旧的先看。
        已归档的老行也能排在前面——那正是「结案的表里想临时查一行」。"""
        table = self._table([("fresh", 1, 1), ("ancient", 40, 900)])
        self.assertEqual(self._ids(table=table, only_queued=True, only_due=False),
                         ["ancient", "fresh"])

    def test_named_rows_keep_the_callers_order(self):
        """人点名的几行按调用方给的顺序，别重排。"""
        from xhsearch import runner
        from xhsearch.config import Settings

        class _Table:
            def batch_get(self, record_ids):
                return [{"record_id": rid, "fields": {}} for rid in record_ids]

        got = runner.load_rows(_Table(), Settings(), now=self.NOW,
                               only_record_ids=["z", "a", "m"])
        self.assertEqual([r.record_id for r in got], ["z", "a", "m"])


class TestBreakerHoldInSelection(unittest.TestCase):
    """熔断记过一次失败的行：等待期内谁都不接（排队勾也不接），到点复查一次。

    这是「同一批行每 5 分钟重刷一次、每次再熔断」那个死循环的出口。
    熔断轮现在照常盖「最近检查时间」、连续失败次数 +1、巡查状态=刷新失败，
    选行就按这三样认出它们。
    """

    NOW = datetime(2026, 9, 7, 14, 20, tzinfo=timezone.utc)

    def _table(self, spec):
        """spec: [(record_id, 帖龄天, 上次检查几小时前, 巡查状态, 连续失败次数, 排队勾)]"""
        from xhsearch.config import Settings
        f = Settings().fields
        items = []
        for record_id, age_days, checked_hours_ago, status, strikes, queued in spec:
            cells = {
                f.link: "https://www.xiaohongshu.com/explore/" + "a" * 24,
                f.publish_time: int(
                    (self.NOW - timedelta(days=age_days)).timestamp() * 1000),
                f.queued: queued,
                f.refresh_status: status,
                f.consecutive_failures: strikes,
            }
            if checked_hours_ago is not None:
                cells[f.last_updated] = int(
                    (self.NOW - timedelta(hours=checked_hours_ago)).timestamp() * 1000)
            items.append({"record_id": record_id, "fields": cells})

        class _Table:
            def search(self, field_names, *, filter_spec=None, max_records=None):
                return items
        return _Table()

    def _ids(self, table, **kwargs):
        from xhsearch import runner
        from xhsearch.config import Settings
        return [r.record_id for r in runner.load_rows(table, Settings(), now=self.NOW, **kwargs)]

    def test_queued_rows_in_the_hold_window_are_not_served(self):
        """现场复现：熔断轮 5 分钟前刚记过失败、排队勾还在 → 这一轮不接。"""
        table = self._table([("held", 1, 5 / 60, "刷新失败", 1, True)])
        self.assertEqual(self._ids(table, only_queued=True, only_due=False), [])

    def test_queued_rows_are_served_again_once_the_hold_has_passed(self):
        table = self._table([("due", 1, 2, "刷新失败", 1, True)])
        self.assertEqual(self._ids(table, only_queued=True, only_due=False), ["due"])

    def test_sweep_rechecks_after_the_hold_instead_of_the_tier_interval(self):
        """老帖是 72 小时一档；熔断记过失败的要按等待期提前复查，给「两次」一个明确的第二次。"""
        table = self._table([("old", 20, 2, "刷新失败", 1, False)])
        self.assertEqual(self._ids(table, only_due=True), ["old"])

    def test_sweep_does_not_recheck_inside_the_hold(self):
        table = self._table([("old", 1, 0.5, "刷新失败", 1, False)])
        self.assertEqual(self._ids(table, only_due=True), [])

    def test_archived_rows_stay_archived(self):
        """归档线照旧：熔断记过失败也不把已归档的行拉回 sweep。排队勾另算。"""
        table = self._table([("archived", 40, 2, "刷新失败", 1, False)])
        self.assertEqual(self._ids(table, only_due=True), [])

    def test_plain_failures_are_not_held(self):
        """普通的刷新失败（网络抖动，计数为 0）不是熔断记的，不该被挡。"""
        table = self._table([("net", 1, 5 / 60, "刷新失败", 0, True)])
        self.assertEqual(self._ids(table, only_queued=True, only_due=False), ["net"])

    def test_suspect_rows_are_not_held(self):
        """疑似受限是正常的第一击（没被熔断），照旧按排队勾/分层间隔走。"""
        table = self._table([("suspect", 1, 5 / 60, "疑似受限", 1, True)])
        self.assertEqual(self._ids(table, only_queued=True, only_due=False), ["suspect"])

    def test_named_rows_ignore_the_hold(self):
        """人点名刷一行（cli.py row）：无视一切节流，包括这个等待期。"""
        from xhsearch import runner
        from xhsearch.config import Settings
        f = Settings().fields
        five_minutes_ago = int((self.NOW - timedelta(minutes=5)).timestamp() * 1000)

        class _Table:
            def batch_get(self, record_ids):
                return [{"record_id": rid, "fields": {
                    f.link: "https://www.xiaohongshu.com/explore/" + "b" * 24,
                    f.refresh_status: "刷新失败", f.consecutive_failures: 1,
                    f.last_updated: five_minutes_ago,
                }} for rid in record_ids]

        got = runner.load_rows(_Table(), Settings(), now=self.NOW, only_record_ids=["x"])
        self.assertEqual([r.record_id for r in got], ["x"])


class TestFieldsMeta(unittest.TestCase):
    """fields_meta 是 doctor 全量体检的地基：类型、选项都得原样带回来。"""

    def test_types_and_options_are_preserved(self):
        page = ok({"items": [
            {"field_name": "反馈链接", "type": 1, "ui_type": "Text"},
            {"field_name": "流量状态", "type": 4, "ui_type": "MultiSelect",
             "property": {"options": [{"name": "爆贴"}, {"name": "大爆"}]}},
            {"field_name": "评论状态", "type": 4, "ui_type": "MultiSelect",
             "property": {"options": []}},
        ], "has_more": False})
        with mock.patch.object(transport, "get", return_value=page):
            meta = make_table().fields_meta()
        self.assertEqual(meta["反馈链接"]["type"], 1)
        # None = 没有「选项」概念的字段；空列表 = 建了选择列但零选项。两者不能混。
        self.assertIsNone(meta["反馈链接"]["options"])
        self.assertEqual(meta["流量状态"]["options"], ["爆贴", "大爆"])
        self.assertEqual(meta["评论状态"]["options"], [])

    def test_unreadable_returns_none(self):
        with mock.patch.object(transport, "get",
                               return_value=transport.Response(403, "", "denied")):
            self.assertIsNone(make_table().fields_meta())

    def test_formula_references_are_turned_back_into_column_names(self):
        """接口按 id 引用列（字段编辑指南的示例就是这种写法），人和模板写的是
        [列名]。翻回来才能和标准公式逐字比。"""
        items = [
            {"field_name": "数据整理", "type": 1, "field_id": "fldDATA"},
            {"field_name": "曝光量", "type": 20, "field_id": "fldX", "property": {
                "formula_expression":
                    'IFERROR(VALUE(MID(bitable::$table[tblB].$field[fldDATA], 5, 3)), "")'}},
            {"field_name": "别处", "type": 20, "field_id": "fldY", "property": {
                "formula_expression": "LEN(bitable::$table[tblOTHER].$field[fldDATA])"}},
            {"field_name": "认不出", "type": 20, "field_id": "fldZ", "property": {
                "formula_expression": "LEN(bitable::$table[tblB].$field[fldGONE])"}},
            {"field_name": "已经是列名", "type": 20, "field_id": "fldW", "property": {
                "formula_expression": "LEN([数据整理])"}},
            {"field_name": "没给公式", "type": 20, "field_id": "fldV"},
            {"field_name": "反馈链接", "type": 1, "field_id": "fldL"},
        ]
        table = feishu.Bitable("app-id", "app-secret", "bascnA", "tblB")
        with mock.patch.object(feishu.Bitable, "_fetch_fields", return_value=items):
            meta = table.fields_meta()
        self.assertEqual(meta["曝光量"]["formula"],
                         'IFERROR(VALUE(MID([数据整理], 5, 3)), "")')
        # 翻不回来的原样留着——比对那边看到残留的 bitable:: 就不会报「对不上」
        self.assertEqual(meta["别处"]["formula"],
                         "LEN(bitable::$table[tblOTHER].$field[fldDATA])")
        self.assertEqual(meta["认不出"]["formula"],
                         "LEN(bitable::$table[tblB].$field[fldGONE])")
        self.assertEqual(meta["已经是列名"]["formula"], "LEN([数据整理])")
        # 接口没给公式原文 = 不知道，不是「空公式」
        self.assertNotIn("formula", meta["没给公式"])
        self.assertNotIn("formula", meta["反馈链接"])


class TestFieldOptionsPagination(unittest.TestCase):
    def test_field_on_second_page_is_found(self):
        pages = [
            ok({"items": [{"field_name": "别的列"}],
                "has_more": True, "page_token": "t2"}),
            ok({"items": [{"field_name": "流量状态",
                           "property": {"options": [{"name": "爆贴"}, {"name": "大爆"}]}}],
                "has_more": False}),
        ]
        urls: list[str] = []

        def fake_get(url, headers, timeout=30.0):
            urls.append(url)
            return pages[len(urls) - 1]

        with mock.patch.object(transport, "get", side_effect=fake_get):
            options = make_table().list_field_options("流量状态")

        self.assertEqual(options, ["爆贴", "大爆"])
        # 列字段接口的上限是 100，超了会被拒。
        self.assertIn("page_size=100", urls[0])

    def test_unreadable_returns_none_not_empty(self):
        """None = 别过滤（宁可试着写）；空列表 = 全拦下。两者不能混。"""
        with mock.patch.object(transport, "get",
                               return_value=transport.Response(403, "", "denied")):
            self.assertIsNone(make_table().list_field_options("流量状态"))


class TestValueFits(unittest.TestCase):
    """写回前的类型闸。判错的代价不对称：放行一个坏值 = 整表写回全灭
    （1254063），挡下一个好值 = 这一列这一轮没落表。所以从严。"""

    def test_the_six_writable_types_accept_their_own_shape(self):
        for code, value in [(1, "文本"), (2, 3000), (2, 1.5), (3, "正常"),
                            (4, ["大爆"]), (4, []), (5, 1787313600000), (7, True),
                            (7, False)]:
            with self.subTest(code=code, value=value):
                self.assertTrue(feishu.value_fits(code, value))

    def test_shape_mismatches_are_blocked(self):
        for code, value in [
            (4, "大爆"),          # 多选列写字符串 —— 事故的另一半
            (3, ["大爆"]),        # 单选列写列表 —— 事故现场
            (1, ["大爆"]),
            (1, 3000),
            (2, "3000"),
            (5, "1787313600000"),
            (7, "true"),
            (2, True),            # bool 是 int 的子类，但数字列不收 True
            (5, False),
        ]:
            with self.subTest(code=code, value=value):
                self.assertFalse(feishu.value_fits(code, value))

    def test_types_the_machine_cannot_write_are_blocked(self):
        # 人员/超链接/附件/公式/创建时间/最后更新时间/自动编号……
        for code in (11, 13, 15, 17, 18, 19, 20, 21, 22, 23,
                     1001, 1002, 1003, 1004, 1005):
            with self.subTest(code=code):
                self.assertFalse(feishu.value_fits(code, "随便什么值"))

    def test_an_unreadable_type_is_blocked_not_guessed(self):
        """类型缺失或不是数字：判不了就别赌，摘掉这一列比赔上整表便宜。"""
        for code in (None, "", "多选", {}, 9999):
            with self.subTest(code=code):
                self.assertFalse(feishu.value_fits(code, "值"))


class TestMultiSelectConvFailHasAHint(unittest.TestCase):
    """线上真实报错：[1254063] MultiSelectFieldConvFail，原文一个字的
    线索都没有。异常里必须直接给出下一步动作。"""

    def test_the_hint_names_the_diagnostic_and_the_usual_suspects(self):
        with self.assertRaises(feishu.FeishuError) as caught:
            feishu._raise_business_error(
                {"code": 1254063, "msg": "MultiSelectFieldConvFail",
                 "request_id": "b2fae448"}, transport.Response(200, "", "{}"))
        text = str(caught.exception)
        self.assertIn("doctor", text)
        self.assertIn("流量状态", text)
        self.assertIn("b2fae448", text)          # request_id 不能丢
        self.assertEqual(caught.exception.code, 1254063)

    def test_it_is_a_table_level_code_not_a_row_level_one(self):
        """整表的配置问题。放进行级集合会让一次失败被二分放大成 2n-1 次
        请求，而每一个子分片都会同样失败。"""
        self.assertNotIn(1254063, feishu._ROW_LEVEL_CODES)


class TestPaginationCompleteness(unittest.TestCase):
    """分页完整性不变量（Task C）：残缺页绝不能冒充全表返回。"""

    def _run_search(self, pages, **kwargs):
        urls: list[str] = []

        def fake_post(url, headers, body, timeout=30.0):
            urls.append(url)
            step = pages[len(urls) - 1]
            if isinstance(step, Exception):
                raise step
            return step

        with mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep"):
            return make_table().search(["链接"], **kwargs), urls

    def test_empty_table_final_page_needs_no_page_token(self):
        records, urls = self._run_search([ok({"items": [], "has_more": False, "total": 0})])
        self.assertEqual(records, [])
        self.assertEqual(len(urls), 1)

    def test_missing_or_empty_or_non_string_token_when_has_more_raises(self):
        cases = [
            ("第一页缺令牌", [ok({"items": [{"record_id": "rec1"}], "has_more": True})]),
            ("第二页缺令牌", [
                ok({"items": [{"record_id": "rec1"}], "has_more": True, "page_token": "tok1"}),
                ok({"items": [{"record_id": "rec2"}], "has_more": True}),
            ]),
            ("第二页空令牌", [
                ok({"items": [{"record_id": "rec1"}], "has_more": True, "page_token": "tok1"}),
                ok({"items": [{"record_id": "rec2"}], "has_more": True, "page_token": ""}),
            ]),
            ("空白字符令牌", [
                ok({"items": [{"record_id": "rec1"}], "has_more": True, "page_token": "   "}),
            ]),
            ("非字符串令牌", [
                ok({"items": [{"record_id": "rec1"}], "has_more": True, "page_token": 12345}),
            ]),
        ]
        for name, pages in cases:
            with self.subTest(name):
                with self.assertRaises(feishu.FeishuError) as ctx:
                    self._run_search(pages)
                self.assertIn("page_token", str(ctx.exception))

    def test_opaque_page_token_with_surrounding_spaces_is_passed_verbatim(self):
        raw_token = "  opaque+/tok=  "
        records, urls = self._run_search([
            ok({"items": [{"record_id": "rec1"}], "has_more": True, "page_token": raw_token}),
            ok({"items": [{"record_id": "rec2"}], "has_more": False}),
        ])
        self.assertEqual([r["record_id"] for r in records], ["rec1", "rec2"])
        self.assertIn("page_token=%20%20opaque%2B%2Ftok%3D%20%20", urls[1])

    def test_multi_page_token_cycle_a_to_b_to_a_aborts_immediately(self):
        pages = [
            ok({"items": [{"record_id": "rec1"}], "has_more": True, "page_token": "tok-A"}),
            ok({"items": [{"record_id": "rec2"}], "has_more": True, "page_token": "tok-B"}),
            ok({"items": [{"record_id": "rec3"}], "has_more": True, "page_token": "tok-A"}),
        ]
        with self.assertRaises(feishu.FeishuError) as ctx:
            self._run_search(pages)
        self.assertIn("重复的 page_token", str(ctx.exception))

    def test_mid_pagination_http_or_expired_permission_error_never_returns_partial(self):
        for name, second_page, expected in [
            ("中途网关502", [transport.Response(502, "text/plain", "bad gateway")] * 5, "502"),
            ("中途用户权限过期99991668", [feishu_err(99991668, "user access token expired")], "过期"),
            ("中途令牌过期99991677", [feishu_err(99991677, "token expired")], "过期"),
            ("中途权限收回91403", [feishu_err(91403, "Forbidden")], "权限"),
        ]:
            with self.subTest(name):
                pages = [
                    ok({"items": [{"record_id": f"rec{i}"} for i in range(200)],
                        "has_more": True, "page_token": "p2"}),
                    *second_page,
                ]
                with self.assertRaises(feishu.FeishuError) as ctx:
                    self._run_search(pages)
                self.assertIn(expected, str(ctx.exception))

    def test_duplicate_record_ids_are_deduplicated_and_stalled_pages_abort(self):
        # 跨页边界出现少量重复记录时保序去重，不双倍计数
        records, _ = self._run_search([
            ok({"items": [{"record_id": "rec1"}, {"record_id": "rec2"}],
                "has_more": True, "page_token": "p2"}),
            ok({"items": [{"record_id": "rec2"}, {"record_id": "rec3"}],
                "has_more": False}),
        ])
        self.assertEqual([r["record_id"] for r in records], ["rec1", "rec2", "rec3"])

        # 新令牌但整页全是已见记录或空页且仍称 has_more=True → 未前进死循环，立即中止
        for name, second_items in [
            ("整页重复记录", [{"record_id": "rec1"}, {"record_id": "rec2"}]),
            ("空页却称还有下一页", []),
        ]:
            with self.subTest(name):
                with self.assertRaises(feishu.FeishuError) as ctx:
                    self._run_search([
                        ok({"items": [{"record_id": "rec1"}, {"record_id": "rec2"}],
                            "has_more": True, "page_token": "p2"}),
                        ok({"items": second_items, "has_more": True, "page_token": "p3"}),
                    ])
                self.assertIn("未前进", str(ctx.exception))

    def test_total_mismatch_or_drift_detects_skipped_pages(self):
        # 上游声明 total=4，末页实读唯一记录只有 3（漏页/跳页）→ 抛 FeishuError
        with self.assertRaises(feishu.FeishuError) as ctx:
            self._run_search([
                ok({"items": [{"record_id": "rec1"}, {"record_id": "rec2"}],
                    "has_more": True, "page_token": "p2", "total": 4}),
                ok({"items": [{"record_id": "rec2"}, {"record_id": "rec3"}],
                    "has_more": False, "total": 4}),
            ])
        self.assertIn("total=4", str(ctx.exception))

        # 翻页期间 total 变化（并发增删引发偏移跳页）→ 抛 FeishuError
        with self.assertRaises(feishu.FeishuError) as ctx2:
            self._run_search([
                ok({"items": [{"record_id": "rec1"}],
                    "has_more": True, "page_token": "p2", "total": 3}),
                ok({"items": [{"record_id": "rec2"}],
                    "has_more": False, "total": 2}),
            ])
        self.assertIn("总行数变化", str(ctx2.exception))

        # 恰好整页倍数的合法末页（第 1 页 2 条 + has_more=True，第 2 页 0 条 + has_more=False）正常通过
        records, _ = self._run_search([
            ok({"items": [{"record_id": "rec1"}, {"record_id": "rec2"}],
                "has_more": True, "page_token": "end-tok", "total": 2}),
            ok({"items": [], "has_more": False, "total": 2}),
        ])
        self.assertEqual([r["record_id"] for r in records], ["rec1", "rec2"])

    def test_workspace_list_tables_and_chats_reject_missing_or_cyclic_tokens(self):
        ws = feishu.Workspace("cli_x", "sec_y")
        ws._auth._token = feishu._Token("tok", float("inf"))
        with mock.patch.object(
            transport,
            "request_with_retry",
            side_effect=[ok({"items": [{"table_id": "tbl1", "name": "表1"}], "has_more": True})],
        ):
            with self.assertRaises(feishu.FeishuError):
                ws.list_tables("appSim")

        with mock.patch.object(
            transport,
            "request_with_retry",
            side_effect=[
                ok({"items": [{"chat_id": "oc_1", "name": "群1"}], "has_more": True, "page_token": "cA"}),
                ok({"items": [{"chat_id": "oc_2", "name": "群2"}], "has_more": True, "page_token": "cB"}),
                ok({"items": [{"chat_id": "oc_3", "name": "群3"}], "has_more": True, "page_token": "cA"}),
            ],
        ):
            with self.assertRaises(feishu.FeishuError) as ctx:
                ws.list_chats()
            self.assertIn("重复的 page_token", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
