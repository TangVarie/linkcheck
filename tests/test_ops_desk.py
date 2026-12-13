"""运营面板 → 写作台的客户端（ops_desk.py），和它用到的两样底层：飞书附件的上传 / 下载（feishu.Bitable 的
upload_media、media_download_url、download_media）、按字节收发（transport.post_bytes / get_bytes）。

全部离线：写作台是注入的假 `send`，飞书那几个是把 transport 换成记账的假的。钥匙、地址都是编的。
"""

import base64
import email.message
import io
import json
import unittest
import urllib.error
from unittest import mock

from xhsearch import feishu, ops_desk, transport

URL = "https://desk.example.cn"
TOKEN = "t" * 40


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class FakeSend:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, method, url, headers, body="", timeout=30.0):
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": body, "timeout": timeout})
        status, payload = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        return transport.Response(status, "application/json", text)


STATUS = {"in_brief": True, "projects": [
    {"name": "DEMO_示例", "card": {"status": "ready", "version": 3, "at": "2026-12-12T10:09:00+08:00",
                                  "show": "卡的全文\n第二行", "gaps": ["还缺一样"]},
     "history": [{"version": v, "status": "ready", "at": "x"} for v in range(7, 0, -1)]},
    {"name": "DEMO_二号", "card": {"status": "weird"}}]}


def desk(send, clock=None, logs=None, **kw):
    return ops_desk.Desk(URL, TOKEN, send=send, clock=clock or Clock(),
                         log=(logs.append if logs is not None else (lambda *_: None)), **kw)


class TestConfig(unittest.TestCase):
    def test_both_variables_are_optional(self):
        self.assertIsNone(ops_desk.from_env({}))
        self.assertIsNone(ops_desk.from_env({"OPS_DESK_URL": URL}))
        self.assertIsNone(ops_desk.from_env({"OPS_DESK_TOKEN": TOKEN}))
        found = ops_desk.from_env({"OPS_DESK_URL": URL + "/", "OPS_DESK_TOKEN": TOKEN})
        self.assertIsInstance(found, ops_desk.Desk)
        self.assertEqual(found.base, URL)

    def test_https_only(self):
        logs = []
        self.assertIsNone(ops_desk.from_env({"OPS_DESK_URL": "http://desk.example.cn", "OPS_DESK_TOKEN": TOKEN},
                                            log=logs.append))
        self.assertEqual(len(logs), 1)
        self.assertNotIn(TOKEN, logs[0])
        for bad in ("http://desk.example.cn", "ftp://desk.example.cn", "desk.example.cn", "https://",
                    "https://desk.example.cn/?a=1", "https://desk.example.cn/#x", "https://u@desk.example.cn"):
            with self.subTest(url=bad), self.assertRaises(ValueError):
                ops_desk.check_url(bad)
        self.assertEqual(ops_desk.check_url("http://127.0.0.1:8000/", allow_http=True), "http://127.0.0.1:8000")


class TestSubmit(unittest.TestCase):
    def test_bearer_header_and_json_shape(self):
        send = FakeSend((200, {"status": "queued", "chars": 12, "message": "已交给后台：1 个写作台项目",
                               "projects": [{"name": "DEMO_示例", "result": "queued", "version": 3}]}))
        result = desk(send).submit("DEMO", "方向", "2026-12-12", "一句话", "周会纪要.docx", b"PK-demo")
        call = send.calls[0]
        self.assertEqual((call["method"], call["url"], call["timeout"]), ("POST", URL + "/ops/context", 30.0))
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {TOKEN}")
        self.assertTrue(call["headers"]["Content-Type"].startswith("application/json"))
        body = json.loads(call["body"])
        self.assertEqual(set(body), {"code", "kind", "day", "note", "filename", "content_b64"})
        self.assertEqual((body["code"], body["kind"], body["day"], body["note"], body["filename"]),
                         ("DEMO", "方向", "2026-12-12", "一句话", "周会纪要.docx"))
        self.assertEqual(base64.b64decode(body["content_b64"]), b"PK-demo")
        self.assertEqual((result.outcome, result.message, result.chars, result.projects),
                         ("queued", "已交给后台：1 个写作台项目", 12, (("DEMO_示例", "queued", 3),)))

    def test_no_project(self):
        send = FakeSend((200, {"status": "no_project", "message": "代号 DEMO 还没对上"}))
        self.assertEqual(desk(send).submit("DEMO", "知识", "2026-12-12", "", "a.md", b"x").outcome, "no_project")

    def test_duplicate_and_partial_are_answers_not_failures(self):
        # 写作台回 200 + duplicate / partial（重传一份已经交过的文件、几个项目只存上一部分）：
        # 不能当成「没交成」，把它那句话原样带回去。
        for status, said in (("duplicate", "这份文件之前传过，没有重复整理"),
                             ("partial", "1 个写作台项目交给了后台，1 个没存上（原因看各项目的说明），过几分钟重新上传一次")):
            with self.subTest(status=status):
                send = FakeSend((200, {"status": status, "chars": 3, "message": said,
                                       "projects": [{"name": "DEMO_示例", "result": "duplicate", "version": 2}]}))
                result = desk(send).submit("DEMO", "方向", "2026-12-12", "x", "a.md", b"x")
                self.assertEqual((result.outcome, result.message, result.http, result.projects),
                                 (status, said, 200, (("DEMO_示例", "duplicate", 2),)))

    def test_4xx_with_a_message_is_rejected_verbatim(self):
        said = "文件有 50000 字，后台一次最多收 4 万字，请删减后再传"
        send = FakeSend((422, {"error": "too_long", "chars": 50000, "message": said}))
        result = desk(send).submit("DEMO", "方向", "2026-12-12", "x", "a.md", b"x")
        self.assertEqual((result.outcome, result.message, result.http), ("rejected", said, 422))

    def test_non_200_without_a_message_timeout_and_5xx_are_failed(self):
        for status, payload in ((413, ""), (0, ""), (500, {"message": "内部错误"}), (502, "<html>"),
                                (200, {"status": "huh"}), (200, "not json")):
            with self.subTest(status=status, payload=payload):
                result = desk(FakeSend((status, payload))).submit("DEMO", "方向", "2026-12-12", "x", "a.md", b"x")
                self.assertEqual(result.outcome, "failed")

    def test_too_big_is_not_sent(self):
        send = FakeSend((200, {"status": "queued"}))
        result = desk(send).submit("DEMO", "方向", "2026-12-12", "x", "a.md", b"x" * (12 * 1024 * 1024))
        self.assertEqual((result.outcome, send.calls), ("failed", []))

    def test_logs_only_code_bytes_and_status(self):
        logs = []
        desk(FakeSend((200, {"status": "queued", "message": "好"})), logs=logs).submit(
            "DEMO", "方向", "2026-12-12", "一句话说明", "周会纪要.docx", b"secret-body")
        self.assertEqual(len(logs), 1)
        self.assertIn("DEMO", logs[0])
        self.assertIn("11 字节", logs[0])
        for secret in ("一句话说明", "周会纪要", "secret-body", TOKEN):
            self.assertNotIn(secret, logs[0])


class TestStatus(unittest.TestCase):
    def test_get_and_parse(self):
        send = FakeSend((200, STATUS))
        found = desk(send).status("DEMO")
        call = send.calls[0]
        self.assertEqual((call["method"], call["url"], call["timeout"]), ("GET", URL + "/ops/context?code=DEMO", 5.0))
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {TOKEN}")
        self.assertTrue(found.ok and found.in_brief)
        first, second = found.projects
        self.assertEqual((first.name, first.card.status, first.card.version, first.card.show, first.card.gaps),
                         ("DEMO_示例", "ready", 3, "卡的全文\n第二行", ("还缺一样",)))
        self.assertEqual([h[0] for h in first.history], [7, 6, 5, 4, 3], "最多 5 版")
        self.assertEqual(second.card.status, "unavailable", "不认识的状态不照抄")

    def test_in_brief_only_when_literally_true(self):
        self.assertFalse(ops_desk.parse_status({"in_brief": "yes", "projects": []}).in_brief)
        self.assertEqual(ops_desk.parse_status({"in_brief": False, "projects": []}).projects, ())
        self.assertIsNone(ops_desk.parse_status({"projects": "x"}))
        self.assertIsNone(ops_desk.parse_status([1]))

    def test_cached_for_sixty_seconds_per_code(self):
        clock = Clock()
        send = FakeSend((200, STATUS))
        client = desk(send, clock=clock)
        client.status("DEMO")
        clock.now += 59
        client.status("DEMO")
        self.assertEqual(len(send.calls), 1)
        client.status("DEMO2")
        self.assertEqual(len(send.calls), 2, "别的代号各问各的")
        clock.now += 2
        client.status("DEMO")
        self.assertEqual(len(send.calls), 3)

    def test_failures_are_cached_too_and_say_unread(self):
        clock = Clock()
        send = FakeSend((0, ""), (200, STATUS))
        client = desk(send, clock=clock)
        self.assertFalse(client.status("DEMO").ok)
        self.assertFalse(client.status("DEMO").ok)
        self.assertEqual(len(send.calls), 1, "写作台慢的时候不是每开一次页面都等 5 秒")
        clock.now += 61
        self.assertTrue(client.status("DEMO").ok)
        for status, payload in ((401, {"error": "x"}), (500, ""), (200, "not json")):
            with self.subTest(status=status):
                self.assertFalse(desk(FakeSend((status, payload))).status("DEMO").ok)

    def test_a_successful_submit_clears_that_code(self):
        clock = Clock()
        send = FakeSend((200, STATUS), (200, STATUS), (200, {"status": "queued", "message": "好"}), (200, STATUS))
        client = desk(send, clock=clock)
        client.status("DEMO")
        client.status("DEMO2")
        client.submit("DEMO", "方向", "2026-12-12", "x", "a.md", b"x")
        client.status("DEMO")
        client.status("DEMO2")
        self.assertEqual([c["method"] for c in send.calls], ["GET", "GET", "POST", "GET"],
                         "交成功后只清这个代号；DEMO2 还在缓存里")

    def test_a_failed_submit_keeps_the_cache(self):
        send = FakeSend((200, STATUS), (500, ""), (200, STATUS))
        client = desk(send)
        client.status("DEMO")
        client.submit("DEMO", "方向", "2026-12-12", "x", "a.md", b"x")
        client.status("DEMO")
        self.assertEqual(len(send.calls), 2)


# ---------------------------------------------------------------- 写作台的代号表（GET /ops/codes，12-11 晚加）


CODES = {"recent_days": 30, "codes": [
    {"code": "DEMO", "projects": ["DEMO_示例项目", "DEMO_二号"], "inactive": 1},
    {"code": "IDLE", "projects": [], "inactive": 2},
    {"code": "demo2", "projects": ["小写的代号不认"]},
    {"code": "DEMO", "projects": ["重了的不要"]},
    {"code": "X" * 33, "projects": []},
    {"code": "DEMO3", "projects": ["示例乐园-一号", "", 5, None, " 示例乐园-二号 "], "inactive": "3"},
    {"code": "DEMO4", "projects": "不是列表", "inactive": -2},
    "不是对象"]}


class TestCodes(unittest.TestCase):
    def test_get_and_parse(self):
        send = FakeSend((200, CODES))
        found = desk(send).codes()
        call = send.calls[0]
        self.assertEqual((call["method"], call["url"], call["body"], call["timeout"]),
                         ("GET", URL + "/ops/codes", "", 5.0))
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual(found, [
            ops_desk.DeskCode("DEMO", ("DEMO_示例项目", "DEMO_二号"), 1),
            ops_desk.DeskCode("IDLE", (), 2),
            ops_desk.DeskCode("DEMO3", ("示例乐园-一号", "示例乐园-二号"), 3),
            ops_desk.DeskCode("DEMO4", (), 0)])

    def test_parse_codes_shapes(self):
        self.assertEqual(ops_desk.parse_codes({"codes": []}), [])
        for bad in (None, [], {"codes": "x"}, {"recent_days": 30}, "codes"):
            with self.subTest(payload=bad):
                self.assertIsNone(ops_desk.parse_codes(bad))
        for code in ("A", "Z" * 32, "DEMO", "0", "DEMOLONGCODE2"):
            self.assertTrue(ops_desk.DESK_CODE.fullmatch(code))
        for code in ("", "bjs", "B-JS", "B JS", "Ｂ", "示例", "Z" * 33):
            self.assertFalse(ops_desk.DESK_CODE.fullmatch(code))

    def test_cached_five_minutes_when_read(self):
        clock = Clock()
        send = FakeSend((200, CODES))
        client = desk(send, clock=clock)
        first = client.codes()
        first.append("别人改了手里这一份")
        clock.now += 299
        self.assertEqual(len(client.codes()), 4, "缓存里那一份不跟着调用方改")
        self.assertEqual(len(send.calls), 1)
        clock.now += 2
        client.codes()
        self.assertEqual(len(send.calls), 2)

    def test_failures_cached_sixty_seconds(self):
        clock = Clock()
        send = FakeSend((500, ""), (200, CODES))
        client = desk(send, clock=clock)
        self.assertIsNone(client.codes())
        clock.now += 59
        self.assertIsNone(client.codes())
        self.assertEqual(len(send.calls), 1)
        clock.now += 2
        self.assertEqual(len(client.codes()), 4)

    def test_fresh_skips_the_cache_and_refills_it(self):
        clock = Clock()
        send = FakeSend((200, {"codes": [{"code": "DEMO", "projects": ["甲"]}]}), (200, CODES))
        client = desk(send, clock=clock)
        self.assertEqual(len(client.codes()), 1)
        self.assertEqual(len(client.codes(fresh=True)), 4)
        self.assertEqual(len(client.codes()), 4, "现读的那一份记上了")
        self.assertEqual(len(send.calls), 2)

    def test_404_bad_json_and_other_statuses_are_unread(self):
        for status, payload in ((404, {"error": "not_found"}), (200, "not json"), (200, {"codes": "x"}),
                                (401, {"error": "x"}), (0, ""), (502, "<html>")):
            with self.subTest(status=status, payload=payload):
                self.assertIsNone(desk(FakeSend((status, payload))).codes())

    def test_never_throws(self):
        def boom(*_a, **_k):
            raise OSError("down")
        logs = []
        self.assertIsNone(desk(boom, logs=logs).codes())
        self.assertEqual(len(logs), 1)

    def test_logs_one_line_with_the_count_or_the_status_only(self):
        read, missing = [], []
        client = desk(FakeSend((200, CODES)), logs=read)
        client.codes()
        client.codes()
        self.assertEqual(read, ["[运营面板] 读写作台代号表 → 4 个代号"], "读一次打一行；缓存命中不打")
        desk(FakeSend((404, {"error": "x"})), logs=missing).codes()
        self.assertEqual(missing, ["[运营面板] 读写作台代号表 → 没读到（HTTP 404）"])
        joined = "\n".join(read + missing)
        for secret in ("DEMO_示例项目", "示例乐园", "IDLE", TOKEN):
            self.assertNotIn(secret, joined)


# ---------------------------------------------------------------- 飞书附件


def ok(data):
    return transport.Response(200, "application/json", json.dumps({"code": 0, "data": data}))


class TestExtract(unittest.TestCase):
    """「AI 找节点和指标」读 PDF：POST /ops/extract，写作台读成字回来。永远不抛，日志不打文件名和字。"""

    def test_read(self):
        send = FakeSend((200, {"chars": 52000, "text": "示例正文" * 3, "truncated": True}))
        logs = []
        got = desk(send, logs=logs).extract("示例资料.pdf", b"%PDF-demo")
        call = send.calls[0]
        self.assertEqual((call["method"], call["url"], call["timeout"]), ("POST", URL + "/ops/extract", 30.0))
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {TOKEN}")
        body = json.loads(call["body"])
        self.assertEqual(set(body), {"filename", "content_b64"})
        self.assertEqual((body["filename"], base64.b64decode(body["content_b64"])), ("示例资料.pdf", b"%PDF-demo"))
        self.assertEqual(got, ops_desk.Extracted(ops_desk.READ, "示例正文" * 3, 52000, True, 200))
        self.assertEqual(logs, ["[运营面板] 写作台读字：9 字节 → 12 字（截断）"])

    def test_no_text_is_its_own_outcome(self):
        send = FakeSend((422, {"error": "no_text", "message": "读不出字"}))
        logs = []
        got = desk(send, logs=logs).extract("示例资料.pdf", b"%PDF-demo")
        self.assertEqual((got.outcome, got.text, got.http), (ops_desk.NO_TEXT, "", 422))
        self.assertEqual(logs, ["[运营面板] 写作台读字：9 字节 → 读不出字"])

    def test_everything_else_failed_never_raises(self):
        class Boom:
            def __call__(self, *a, **k):
                raise OSError("down")

        cases = {"404": FakeSend((404, {"error": "not_found"})), "422 别的": FakeSend((422, {"error": "too_big"})),
                 "200 没有字": FakeSend((200, {"chars": 1})), "200 不是 JSON": FakeSend((200, "<html>")),
                 "连不上": Boom()}
        for what, send in cases.items():
            with self.subTest(what=what):
                logs = []
                got = desk(send, logs=logs).extract("示例资料.pdf", b"%PDF-demo")
                self.assertEqual(got.outcome, ops_desk.FAILED)
                self.assertNotIn("示例资料", logs[0])

    def test_too_big_is_not_sent(self):
        send = FakeSend((200, {"text": "x"}))
        got = desk(send).extract("a.pdf", b"x" * ops_desk.MAX_REQUEST_BYTES)
        self.assertEqual((got.outcome, send.calls), (ops_desk.FAILED, []))


class TestFeishuMedia(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(feishu.Bitable, "token", return_value="t-demo")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.table = feishu.Bitable("cli_demo", "s", "bascnDEMO1", "tblNOTES")

    def test_upload_builds_the_multipart_itself(self):
        sent = []

        def post_bytes(url, headers, data, timeout=30.0):
            sent.append((url, headers, data, timeout))
            return ok({"file_token": "boxNEW1"})

        with mock.patch.object(transport, "post_bytes", post_bytes):
            token = self.table.upload_media('周会"纪要\r\n.md', b"# body\n")
        self.assertEqual(token, "boxNEW1")
        url, headers, data, timeout = sent[0]
        self.assertEqual(url, feishu.BASE + "/drive/v1/medias/upload_all")
        self.assertEqual(headers["Authorization"], "Bearer t-demo")
        boundary = headers["Content-Type"].split("boundary=", 1)[1]
        self.assertTrue(headers["Content-Type"].startswith("multipart/form-data; "))
        parts = data.split(f"--{boundary}".encode())
        self.assertEqual(parts[-1], b"--\r\n")
        text = data.decode("utf-8")
        self.assertIn('name="parent_type"\r\n\r\nbitable_file\r\n', text)
        self.assertIn('name="parent_node"\r\n\r\nbascnDEMO1\r\n', text)
        self.assertIn('name="size"\r\n\r\n7\r\n', text)
        self.assertIn('name="file_name"\r\n\r\n周会_纪要__.md\r\n', text)
        self.assertIn('filename="周会_纪要__.md"', text)
        self.assertIn("\r\n\r\n# body\n\r\n--", text)

    def test_upload_error_and_missing_token(self):
        with mock.patch.object(transport, "post_bytes",
                               lambda *a, **k: transport.Response(200, "application/json",
                                                                  json.dumps({"code": 1061002, "msg": "params error"}))):
            with self.assertRaises(feishu.FeishuError) as ctx:
                self.table.upload_media("a.md", b"x")
        self.assertEqual(ctx.exception.code, 1061002)
        with mock.patch.object(transport, "post_bytes", lambda *a, **k: ok({})):
            with self.assertRaises(feishu.FeishuError):
                self.table.upload_media("a.md", b"x")

    def test_tmp_download_url_carries_the_extra(self):
        seen = []

        def request_with_retry(method, url, headers, body="", **kw):
            seen.append((method, url))
            return ok({"tmp_download_urls": [{"file_token": "boxA", "tmp_download_url": "https://x.feishu.cn/d"}]})

        with mock.patch.object(transport, "request_with_retry", request_with_retry):
            extra = self.table.media_extra("fldFILES", "recA", "boxA")
            self.assertEqual(self.table.media_download_url("boxA", extra), "https://x.feishu.cn/d")
        self.assertEqual(json.loads(extra), {"bitablePerm": {"tableId": "tblNOTES",
                                                             "attachments": {"fldFILES": {"recA": ["boxA"]}}}})
        method, url = seen[0]
        self.assertEqual(method, "GET")
        self.assertIn("/drive/v1/medias/batch_get_tmp_download_url?file_tokens=boxA&extra=", url)
        with mock.patch.object(transport, "request_with_retry", lambda *a, **k: ok({"tmp_download_urls": []})):
            with self.assertRaises(feishu.FeishuError):
                self.table.media_download_url("boxA")

    def test_download(self):
        seen = []

        def get_bytes(url, headers, *, timeout=30.0, limit=0):
            seen.append((url, headers, limit))
            return 200, b"%PDF-demo", "application/pdf"

        with mock.patch.object(transport, "get_bytes", get_bytes):
            self.assertEqual(self.table.download_media("boxA", '{"a":1}', limit=99), b"%PDF-demo")
        self.assertEqual(seen[0][0], feishu.BASE + "/drive/v1/medias/boxA/download?extra=%7B%22a%22%3A1%7D")
        self.assertEqual(seen[0][2], 99)
        for reply in ((200, b'{"code":91403,"msg":"Forbidden"}', "application/json"), (0, b"", ""),
                      (404, b"<html>", "text/html")):
            with self.subTest(reply=reply), mock.patch.object(transport, "get_bytes", lambda *a, **k: reply):
                with self.assertRaises(feishu.FeishuError):
                    self.table.download_media("boxA", limit=99)


# ---------------------------------------------------------------- transport 按字节


class FakeResp(io.BytesIO):
    def __init__(self, data, status=200, kind="application/octet-stream", length=None):
        super().__init__(data)
        self.status = status
        self.headers = email.message.Message()
        self.headers["Content-Type"] = kind
        if length is not None:
            self.headers["Content-Length"] = str(length)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestTransportBytes(unittest.TestCase):
    def test_get_bytes_ok_capped_and_errors(self):
        with mock.patch("urllib.request.urlopen", lambda req, timeout: FakeResp(b"abc")):
            self.assertEqual(transport.get_bytes("https://x.feishu.cn/a", {}, limit=3),
                             (200, b"abc", "application/octet-stream"))
        with mock.patch("urllib.request.urlopen", lambda req, timeout: FakeResp(b"abcd")):
            self.assertEqual(transport.get_bytes("https://x.feishu.cn/a", {}, limit=3), (0, b"", ""),
                             "超过上限不交半截文件")

        def boom(req, timeout):
            raise TimeoutError()
        with mock.patch("urllib.request.urlopen", boom):
            self.assertEqual(transport.get_bytes("https://x.feishu.cn/a", {}), (0, b"", ""))

        def http_error(req, timeout):
            raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {"Content-Type": "application/json"},
                                         io.BytesIO(b'{"code":1}'))
        with mock.patch("urllib.request.urlopen", http_error):
            self.assertEqual(transport.get_bytes("https://x.feishu.cn/a", {}),
                             (403, b'{"code":1}', "application/json"))

    def test_get_bytes_rejects_a_download_shorter_than_content_length(self):
        """连接中途断了: 回包头说 100 字节、只收到 10 个, 不把半截文件交出去(Codex 复审 12-11)。"""
        cases = ((b"%PDF-short", 100, (0, b"", "")),
                 (b"%PDF-short", 10, (200, b"%PDF-short", "application/pdf")),
                 (b"%PDF-short", "不是数", (200, b"%PDF-short", "application/pdf")))
        for body, length, want in cases:
            with self.subTest(length=length), mock.patch(
                    "urllib.request.urlopen", lambda req, timeout: FakeResp(body, kind="application/pdf", length=length)):
                self.assertEqual(transport.get_bytes("https://x.feishu.cn/a", {}), want)

    def test_gaps_only_from_a_list_and_capped(self):
        for raw, want in ((["一", "", 2, "三"], ("一", "2", "三")), ("一串字", ()), (None, ())):
            with self.subTest(raw=raw):
                status = ops_desk.parse_status({"ok": True, "projects": [{"name": "DEMO_x", "card": {
                    "status": "ready", "gaps": raw}}]})
                self.assertEqual(status.projects[0].card.gaps, want)
        many = ops_desk.parse_status({"ok": True, "projects": [{"name": "DEMO_x", "card": {
            "status": "ready", "gaps": [f"缺{i}" for i in range(40)]}}]})
        self.assertEqual(len(many.projects[0].card.gaps), ops_desk.GAPS_MAX)

    def test_post_bytes_sends_the_bytes_as_they_are(self):
        seen = []

        def urlopen(req, timeout):
            seen.append((req.get_method(), req.data, timeout))
            return FakeResp(b'{"code":0}', kind="application/json")

        with mock.patch("urllib.request.urlopen", urlopen):
            resp = transport.post_bytes("https://open.feishu.cn/x", {"A": "b"}, b"\x00\xff", timeout=7)
        self.assertEqual(seen, [("POST", b"\x00\xff", 7)])
        self.assertEqual(resp.status, 200)



class TestZeroInfo1213(unittest.TestCase):
    """owner 12-13「0 信息的情况也都需要能处理」：写作台回 401 / 404 单算、5xx 说了一句的带上、卡上多四样。"""

    def test_401_and_404_are_denied_and_remembered_until_a_200(self):
        for status, payload in ((401, {"detail": "钥匙不对"}), (404, {"detail": "Not Found"})):
            with self.subTest(status=status):
                send = FakeSend((status, payload), (200, STATUS))
                client = desk(send)
                result = client.submit("DEMO", "方向", "2026-12-12", "x", "a.md", b"x")
                self.assertEqual((result.outcome, result.message, result.http), ("denied", "", status))
                self.assertTrue(client.denied)
                self.assertTrue(client.status("DEMO").ok)
                self.assertFalse(client.denied, "回 200 就清掉")

    def test_status_and_codes_remember_denied_and_status_carries_the_http(self):
        client = desk(FakeSend((401, {"detail": "x"})))
        self.assertEqual(client.status("DEMO"), ops_desk.DeskStatus(ok=False, http=401))
        self.assertTrue(client.denied)
        client = desk(FakeSend((404, {"detail": "Not Found"})))
        self.assertIsNone(client.codes())
        self.assertTrue(client.denied)
        client = desk(FakeSend((503, {"error": "unavailable", "message": "x"})))
        self.assertEqual(client.status("DEMO"), ops_desk.DeskStatus(ok=False, http=503))
        self.assertFalse(client.denied, "别的没读到不算")

    def test_a_5xx_that_says_something_keeps_the_sentence(self):
        said = "写作台这会儿读不了库，过几分钟重新上传一次"
        result = desk(FakeSend((503, {"error": "unavailable", "message": said}))).submit(
            "DEMO", "方向", "2026-12-12", "x", "a.md", b"x")
        self.assertEqual((result.outcome, result.message, result.http), ("failed", said, 503))
        result = desk(FakeSend((413, {"error": "x"}))).submit("DEMO", "方向", "2026-12-12", "x", "a.md", b"x")
        self.assertEqual((result.outcome, result.message), ("failed", ""), "4xx 没说话的照旧")

    def test_card_failure_class_open_and_newer_failed(self):
        payload = {"projects": [
            {"name": "a", "card": {"status": "failed", "error_class": "budget"}},
            {"name": "b", "card": {"status": "failed", "error_class": "Budget <b>"}},
            {"name": "c", "card": {"status": "ready", "version": 3, "open": "pending",
                                   "open_at": "2026-12-13T08:00:00+00:00",
                                   "newer_failed": {"version": 4, "error_class": "timeout"}}},
            {"name": "d", "card": {"status": "ready", "open": "retired", "newer_failed": {"version": 5}}},
            {"name": "e", "card": {"status": "pending", "open": "pending", "open_at": "2026-12-13T08:00:00+00:00"}},
            {"name": "f", "card": {"status": "ready", "newer_failed": "x"}}]}
        cards = [p.card for p in ops_desk.parse_status(payload).projects]
        self.assertEqual(cards[0].error_class, "budget")
        self.assertEqual(cards[1].error_class, "other", "样子不对的不放上页面")
        self.assertEqual((cards[2].open, cards[2].open_at, cards[2].newer_failed),
                         ("pending", "2026-12-13T08:00:00+00:00", (4, "timeout")))
        self.assertEqual((cards[3].open, cards[3].newer_failed), ("", (5, "other")))
        self.assertEqual(cards[4].open_at, "2026-12-13T08:00:00+00:00")
        self.assertIsNone(cards[5].newer_failed)
        old = ops_desk.parse_status(STATUS).projects[0].card
        self.assertEqual((old.error_class, old.open, old.open_at, old.newer_failed), ("", "", "", None),
                         "旧写作台不回这几样：都是空的")


if __name__ == "__main__":
    unittest.main()
