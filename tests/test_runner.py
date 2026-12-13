"""编排层的端到端测试。用假传输层顶掉网络，不需要任何 Key。

这一组测的是最容易出事、也最难在生产上发现的行为：失败时不要写坏表。
"""

import hashlib
import json
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from xhsearch import protocol, providers, runner, transport
from xhsearch.config import Settings
from xhsearch.rows import Row

UTC = timezone.utc
NOW = datetime(2026, 8, 21, 12, 0, tzinfo=UTC)


def sse(payload: dict) -> transport.Response:
    """成功响应。REST 接口返回纯 JSON，成功时不带 code 字段。

    （函数名沿用 sse 只是历史习惯，实际是普通 JSON。）
    """
    return transport.Response(200, "application/json", json.dumps(payload), "req-ok")


def err(status: int, code: int, message: str, **extra) -> transport.Response:
    """错误响应。注意业务错误的 HTTP 状态码是 200，靠 body 里的 code 区分。"""
    return transport.Response(
        status, "application/json", json.dumps({"code": code, "message": message, **extra}), "req-err"
    )


def comment_page(count=50, pinned=True, balance=9000):
    items = []
    if pinned:
        items.append({"content": "戳主页领券", "like_count": 10, "is_pinned": True,
                      "is_author_comment": True, "ip_location": "上海", "author": {"name": "官号"}})
    items.append({"content": "好用！", "like_count": 3, "is_pinned": False,
                  "is_author_comment": False, "ip_location": "广东", "author": {"name": "路人"}})
    return {"items": items, "comment_count": count, "top_level_comment_count": count,
            "next_page_token": "", "points": {"cost": 10, "balance": balance}}


def note_id(record_id: str) -> str:
    """每行一篇**不同**的笔记。同一个 note_id 现在会被认成同一篇内容、一轮只付
    一次钱（runner.FetchShare），所以「几行各自独立」的固件必须各有各的 ID。
    前 8 位留成 aaaaaaaa：解出来在 2060 年，不会被当成发布时间（links.id_timestamp）。"""
    return "a" * 8 + hashlib.md5(record_id.encode()).hexdigest()[:16]


def xhs_row(record_id="rec1", *, age_days=1.0, tags=None, prev_count=None, keywords=None):
    published = NOW - timedelta(days=age_days)
    return Row(
        record_id=record_id,
        link_cell="https://www.xiaohongshu.com/explore/" + note_id(record_id),
        publish_time_ms=int(published.timestamp() * 1000),
        current_tags=tags or [],
        previous_comment_count=prev_count,
        seed_keywords=keywords or [],
    )


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()
        self.settings.max_concurrency = 1     # 让断言顺序可预期
        self.settings.soft_deadline_seconds = 0
        # 出厂默认已经是 0（不调 detail），但这一组测的是「评论 + detail」
        # 两段响应拼起来的完整链路，所以显式打开——detail 仍是受支持的配置。
        # 新默认值由 TestDetailIsOffByDefault 单独钉。
        self.settings.detail_within_days = 7

    @staticmethod
    def trusted_channel():
        """把这一组固件所走的通道临时标成「置顶/作者值可信」。

        这些固件是 **SocialDataX** 形状的（裸字符串 key 只登记给它），而实测
        它会对真正置顶的评论返回 `is_pinned: false`，所以线上不拿它的值判置顶
        （见 providers.XHS_COMMENT_CAPABILITIES 里的实测记录）。

        下面用到它的那几个用例测的是**三值阶梯本身**（置顶成功 / 置顶掉了 /
        无置顶）和写回形状，不是「哪家通道可不可信」——后者由
        TestChannelPinCapability 单独钉，两件事分开测才看得出是哪一个坏了。
        """
        return mock.patch.dict(
            providers.XHS_COMMENT_CAPABILITIES,
            {providers.SOCIALDATAX: {"pinned": True, "author": True}})

    def run_with(self, responses, rows, **kwargs):
        """responses: 按调用顺序返回的响应列表，或一个 callable(url, headers, body)。"""
        if callable(responses):
            side_effect = responses
        else:
            queue = list(responses)
            side_effect = lambda *a, **k: queue.pop(0) if queue else err(500, 1005, "测试响应队列已耗尽")
        # 退避是真的会 sleep，测试里一律掐掉，否则重试用例会让整套跑十几秒。
        with mock.patch.object(transport, "post", side_effect=side_effect), \
             mock.patch("time.sleep"):
            return runner.refresh(rows, "fake-key", self.settings, now=NOW, **kwargs)


class TestHappyPath(RunnerTest):
    def test_writes_all_expected_columns(self):
        # 置顶那一列只在通道的置顶值可信时才写，所以这里显式标成可信——
        # 这个用例问的是「该写的列都写了吗」，不是「这家通道可不可信」。
        with self.trusted_channel():
            report = self.run_with(
                [sse(comment_page(count=150)), sse({"like_count": 8000, "collect_count": 900,
                                                    "comment_count": 150, "points": {"cost": 10, "balance": 8990}})],
                [xhs_row()],
            )
        self.assertEqual(report.counts(), {runner.STATUS_OK: 1})
        fields = report.outcomes[0].fields
        f = self.settings.fields
        self.assertEqual(fields[f.comment_count], 150)
        # 赞藏不再落表：上游给了数字也不写（四列已去掉）
        self.assertNotIn("点赞数", fields)
        self.assertNotIn("收藏数", fields)
        self.assertEqual(fields[f.pinned_status], self.settings.pin_status.pinned_ok)
        self.assertIn("1. [置顶", fields[f.comment_digest])
        self.assertIn("戳主页领券", fields[f.comment_digest])   # 置顶内容在快照里看
        self.assertEqual(fields[f.platform], "小红书")
        self.assertIn("大爆", fields[f.traffic_status])
        self.assertEqual(report.credits, 20)
        self.assertEqual(report.points_balance, 8990)

    def test_credits_reported_in_yuan(self):
        report = self.run_with([sse(comment_page()), sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
                               [xhs_row()])
        self.assertIn("¥0.20", report.summary())


class TestHumanTagsAreNeverClobbered(RunnerTest):
    def test_manual_tags_survive_machine_write(self):
        """人工标签原样保留；行上已有的「风控中」**也**保留（机器只加不减，
        2026-09-15 起）——运营人工判定的风控不能被这一轮的热度档覆盖掉。"""
        report = self.run_with(
            [sse(comment_page(count=150)), sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
            [xhs_row(tags=["已复盘", "客户确认", "风控中"])],
        )
        final = report.outcomes[0].fields[self.settings.fields.traffic_status]
        self.assertIn("已复盘", final)
        self.assertIn("客户确认", final)
        self.assertIn("大爆", final)
        self.assertIn("风控中", final)      # sticky：机器不摘，人来摘

    def test_human_risk_tag_is_not_overwritten_by_flop(self):
        """现场：运营人工把一条帖标成「风控中」（比如仅作者可见那种机器抓不到的），
        下一轮机器算出「无水花」——以前会把「风控中」摘掉换成「无水花」，
        现在两个并存：无水花是机器的结论，风控中是人的结论，互不覆盖。"""
        report = self.run_with(
            [sse(comment_page(count=3)), sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
            [xhs_row(tags=["风控中"], age_days=5)],
        )
        final = report.outcomes[0].fields[self.settings.fields.traffic_status]
        self.assertIn("风控中", final)
        self.assertIn("无水花", final)

    def test_throttled_stays_until_a_human_removes_it(self):
        """「疑似限流」同样 sticky：评论数回升了机器也不摘，运营看过再清。"""
        report = self.run_with(
            [sse(comment_page(count=80)), sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
            [xhs_row(tags=["疑似限流", "爆贴"], prev_count=75)],
        )
        fields = report.outcomes[0].fields
        if self.settings.fields.traffic_status in fields:
            self.assertIn("疑似限流", fields[self.settings.fields.traffic_status])

    def test_unknown_option_is_filtered_out(self):
        report = self.run_with(
            [sse(comment_page(count=150)), sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
            [xhs_row()],
            known_options=["风控中", "已失效"],       # 表里没建热度档位的选项
        )
        fields = report.outcomes[0].fields
        # 过滤后无标签可写 → 该字段根本不进 payload，而不是写个空数组把人工标签抹掉
        self.assertNotIn(self.settings.fields.traffic_status, fields)
        self.assertIn("还没建选项", fields[self.settings.fields.failure_reason])

    def test_retired_gone_tag_is_cleaned_up(self):
        """旧版机器会打「已失效」，这个标签已退役（失效并入「风控中」）——
        行上的残留旧值要在下一轮成功刷新时被自动摘掉，不能永远挂着。"""
        report = self.run_with(
            [sse(comment_page(count=150)), sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
            [xhs_row(tags=["已失效", "已复盘"])],
        )
        final = report.outcomes[0].fields[self.settings.fields.traffic_status]
        self.assertNotIn("已失效", final)
        self.assertIn("已复盘", final)
        self.assertIn("大爆", final)

    def test_no_tag_change_means_no_write(self):
        """无变化不写：省一次写、避开选项冲突，也不让人看到这行被反复改动。"""
        # 发布 24 小时、10 条评论 → 本轮算出「观察中」，而这一行已经是
        # 「观察中」了，所以合并结果和现值一字不差 = 这一列根本不进 payload。
        report = self.run_with(
            [sse(comment_page(count=10)), sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
            [xhs_row(tags=["已复盘", "观察中"])],
        )
        self.assertNotIn(self.settings.fields.traffic_status, report.outcomes[0].fields)

    def test_heat_tier_never_downgrades(self):
        """爆过就是爆过。评论被删导致数字掉下去，不该从大爆退回评估中。"""
        report = self.run_with(
            [sse(comment_page(count=25)), sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
            [xhs_row(tags=["大爆"], prev_count=25)],
        )
        fields = report.outcomes[0].fields
        # 没变化就不写；关键是没被降档
        if self.settings.fields.traffic_status in fields:
            self.assertIn("大爆", fields[self.settings.fields.traffic_status])


class TestObservingTagRollout(RunnerTest):
    """「观察中」要新建一个飞书多选选项。选项建好之前必须**安全降级**——
    上线一个默认打开、又会让写回整批失败的标签，比不上线还糟。"""

    def _run_young_low_traffic_row(self, **kwargs):
        return self.run_with(
            [sse(comment_page(count=4, pinned=False)),
             sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
            [xhs_row(age_days=1.0)],      # 发布 24 小时 < 48，评论数 4 < 20
            **kwargs,
        )

    def test_option_built_writes_the_tag(self):
        f = self.settings.fields
        report = self._run_young_low_traffic_row(
            known_options=self.settings.tags.machine_written())
        self.assertEqual(report.outcomes[0].fields[f.traffic_status], ["观察中"])

    def test_option_not_built_yet_skips_safely_and_says_why(self):
        f = self.settings.fields
        built = [t for t in self.settings.tags.machine_written() if t != "观察中"]
        outcome = self._run_young_low_traffic_row(known_options=built).outcomes[0]
        self.assertNotIn(f.traffic_status, outcome.fields)
        self.assertIn("观察中", outcome.fields[f.failure_reason])
        self.assertIn("还没建选项", outcome.fields[f.failure_reason])

    def test_it_does_not_touch_human_tags(self):
        """人工标签照旧零权限——新加一档不能成为碰它们的借口。"""
        f = self.settings.fields
        report = self.run_with(
            [sse(comment_page(count=4, pinned=False)),
             sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
            [xhs_row(age_days=1.0, tags=["爆帖预备", "客户确认"])],
            known_options=self.settings.tags.machine_written() + ["爆帖预备", "客户确认"],
        )
        final = report.outcomes[0].fields[f.traffic_status]
        self.assertIn("爆帖预备", final)
        self.assertIn("客户确认", final)
        self.assertIn("观察中", final)


class TestCheckedAtIsPerRow(RunnerTest):
    """「最近检查时间」按行盖章，不是整轮共用开跑时间。

    治的是一个具体的对不上：一轮 sweep 跑几分钟，几百行如果共用开跑时刻，
    表里那一格就永远比日志里那一行早几分钟；再叠上容器日志是 UTC、
    飞书渲染是北京时间，运营拿两边对，怎么对都对不上。
    """

    def _ticking_clock(self, step_seconds=7):
        """每调一次往前走一步的假时钟。"""
        state = {"n": 0}

        def tick():
            state["n"] += 1
            return NOW + timedelta(seconds=step_seconds * state["n"])

        return tick

    def test_each_row_gets_its_own_timestamp(self):
        f = self.settings.fields
        pages = [sse(comment_page(count=150)) for _ in range(3)]
        report = self.run_with(
            pages,
            [xhs_row("rec1"), xhs_row("rec2"), xhs_row("rec3")],
            clock=self._ticking_clock(),
        )
        stamps = [o.fields[f.last_updated] for o in report.outcomes]
        self.assertEqual(len(set(stamps)), 3, "三行盖出了同一个时间戳")
        self.assertEqual(stamps, sorted(stamps))
        # 日志里打印的那个时刻，就是写进表里的那个值——这是两边能对上的全部机制
        for outcome in report.outcomes:
            self.assertEqual(int(outcome.checked_at.timestamp() * 1000),
                             outcome.fields[f.last_updated])

    def test_clock_going_backwards_never_writes_a_stale_stamp(self):
        """时钟回拨时不写比开跑还早的时刻，否则同一轮里的先后关系会乱。"""
        f = self.settings.fields
        report = self.run_with(
            [sse(comment_page(count=150))],
            [xhs_row()],
            clock=lambda: NOW - timedelta(hours=3),
        )
        self.assertEqual(report.outcomes[0].fields[f.last_updated],
                         int(NOW.timestamp() * 1000))

    def test_deferred_rows_carry_no_stamp(self):
        """顺延的行本来就不推进时间戳，日志也不该显示它盖了章。"""
        report = self.run_with([], [xhs_row()], deadline=time.monotonic() - 1)
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_DEFERRED)
        self.assertIsNone(outcome.checked_at)

    def test_checked_span_renders_in_the_display_timezone(self):
        """收尾那行打印的时刻必须和飞书里那一格逐字相同（默认 +8）。"""
        report = self.run_with(
            [sse(comment_page(count=150)) for _ in range(2)],
            [xhs_row("rec1"), xhs_row("rec2")],
            clock=self._ticking_clock(step_seconds=60),
        )
        span = report.checked_span(self.settings.display)
        # NOW = 2026-08-21 12:00 UTC → 北京时间 20:01 起
        self.assertIn("2026-08-21 20:01:00 +08", span)
        self.assertIn("20:02:00", span)

    def test_rows_that_failed_to_write_drop_out_of_the_span(self):
        """写回逐行失败的那些（读表之后记录被删等）时间戳压根没落表。
        把它们算进跨度，就是报一个表里根本不存在的时刻——正是这次要修的毛病。"""
        report = self.run_with(
            [sse(comment_page(count=150)) for _ in range(3)],
            [xhs_row("rec1"), xhs_row("rec2"), xhs_row("rec3")],
            clock=self._ticking_clock(step_seconds=60),
        )
        display = self.settings.display
        # 首尾两行没写进去 → 跨度只能是中间那一行
        span = report.checked_span(display, skip=["rec1", "rec3"])
        self.assertEqual(span, display.stamp(report.outcomes[1].checked_at))
        # 一行都没写进去 → 什么都不报，别编一个时刻出来
        self.assertEqual(report.checked_span(display, skip=["rec1", "rec2", "rec3"]), "")

    def test_breaker_rows_stay_in_the_span(self):
        """熔断轮照常盖「最近检查时间」（那是「已经看过一次」的跨轮记忆），
        报告里的巡查时间跨度就要把它们算进去——表里那一格确实写了。"""
        rows = [xhs_row(f"rec{i}", tags=["已复盘"]) for i in range(3)]
        report = self.run_with([err(200, 1003, "未找到对应内容")] * 3, rows)
        self.assertTrue(report.breaker_tripped)
        self.assertNotEqual(report.checked_span(self.settings.display), "")
        for outcome in report.outcomes:
            self.assertIsNotNone(outcome.checked_at)
            self.assertIn(self.settings.fields.last_updated, outcome.fields)


class TestDeadPostDetection(RunnerTest):
    def test_first_strike_does_not_convict(self):
        """两击定罪。一次抖动/一次上游话术变化就判死，会把整张表刷红。
        2026-12-10 起第 1 次在流量状态打「疑似受限」，巡查状态保持「正常」，人工标签原样保住。"""
        report = self.run_with([err(200, 1003, "未找到对应内容")], [xhs_row(tags=["已复盘"])])
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        final = outcome.fields[self.settings.fields.traffic_status]
        self.assertIn("疑似受限", final)
        self.assertIn("已复盘", final)
        self.assertNotIn("待确认", final)
        self.assertNotIn("风控中", final)
        self.assertEqual(outcome.fields[self.settings.fields.consecutive_failures], 1)
        self.assertIn("第 1 次", outcome.fields[self.settings.fields.failure_reason])

    def test_first_strike_does_not_strip_existing_risk_tag(self):
        """上一轮判过风控，这一轮取不到 —— 不能因此把风控摘掉。"""
        report = self.run_with([err(200, 1003, "未找到对应内容")],
                               [xhs_row(tags=["风控中", "已复盘"])])
        final = report.outcomes[0].fields[self.settings.fields.traffic_status]
        self.assertIn("风控中", final)
        self.assertIn("已复盘", final)
        self.assertIn("疑似受限", final)

    def test_second_strike_convicts(self):
        row = xhs_row(tags=["已复盘"])
        row.consecutive_failures = 1
        report = self.run_with([err(200, 1003, "未找到对应内容")], [row])
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_GONE)
        final = outcome.fields[self.settings.fields.traffic_status]
        self.assertIn("待确认", final)   # 2026-10-26 起不再打「风控中」
        self.assertNotIn("风控中", final)
        self.assertNotIn("已失效", final)  # 该标签已退役，不再产出
        self.assertIn("已复盘", final)     # 人工标签照样保住
        self.assertIn("未找到对应内容", outcome.fields[self.settings.fields.failure_reason])

    def test_content_deleted_convicts_on_first_strike(self):
        """错误码 1008 是上游的权威结论（规范原文「不要重试」）——
        再等一轮只是让运营晚一天看到，没有任何收益。"""
        report = self.run_with([err(200, 1008, "当前作品已删除。")], [xhs_row()])
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_GONE)
        self.assertIn("待确认", outcome.fields[self.settings.fields.traffic_status])
        self.assertNotIn("风控中", outcome.fields[self.settings.fields.traffic_status])

    def test_surface_unavailable_is_not_treated_as_dead(self):
        """1007「页面暂时不可访问」是瞬时故障，不是内容没了。
        判错这条会把好帖子标成失效。"""
        report = self.run_with([err(200, 1007, "当前页面暂时不可访问")] * 3, [xhs_row()])
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_FAILED)
        self.assertNotIn(self.settings.fields.traffic_status, outcome.fields)

    def test_request_id_is_written_into_the_table(self):
        """找厂商排查时唯一的凭据，运营截图就能给出去。"""
        report = self.run_with([err(200, 1003, "未找到对应内容")], [xhs_row()])
        self.assertIn("req-err", report.outcomes[0].fields[self.settings.fields.failure_reason])

    def test_success_resets_the_strike_counter(self):
        row = xhs_row()
        row.consecutive_failures = 1
        report = self.run_with(
            [sse(comment_page()), sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})], [row])
        self.assertEqual(report.outcomes[0].fields[self.settings.fields.consecutive_failures], 0)


class TestCircuitBreaker(RunnerTest):
    """几百条笔记不可能在同一小时里被集体删除。真出现这种批量失效，
    一定是上游挂了或错误话术改版了，宁可这轮什么都不写。"""

    def test_mass_failure_voids_all_tag_writes(self):
        """第一次整批取不到：当上游故障，不打标签、只记一次失败。"""
        rows = [xhs_row(f"rec{i}", tags=["已复盘"]) for i in range(12)]
        report = self.run_with(lambda *a, **k: err(200, 1003, "未找到对应内容"), rows)

        self.assertTrue(report.breaker_tripped)
        for outcome in report.outcomes:
            self.assertNotIn(self.settings.fields.traffic_status, outcome.fields)
            self.assertEqual(outcome.status, runner.STATUS_FAILED)
            self.assertIn("疑似上游故障", outcome.fields[self.settings.fields.failure_reason])

    def test_second_look_is_convicted_even_when_the_whole_batch_is_dead(self):
        """熔断只拦一次。这批行上一轮已经记过一次失败，这一轮仍然取不到，
        就按两击定罪判失效往下走——不管这批的失效比例多高。
        否则一张本来就全是死链的复查表永远得不到结论、每轮重刷（owner 2026-09）。"""
        rows = []
        for i in range(12):
            row = xhs_row(f"rec{i}", tags=["已复盘"])
            row.consecutive_failures = 1
            row.refresh_status = runner.STATUS_FAILED   # 上一轮就是被熔断记的
            rows.append(row)
        report = self.run_with(lambda *a, **k: err(200, 1003, "未找到对应内容"), rows)

        self.assertFalse(report.breaker_tripped)
        self.assertEqual(report.breaker_attempted, 0, "第二次看的行不进熔断样本")
        for outcome in report.outcomes:
            self.assertEqual(outcome.status, runner.STATUS_GONE)
            self.assertIn("待确认", outcome.fields[self.settings.fields.traffic_status])
            self.assertNotIn("风控中", outcome.fields[self.settings.fields.traffic_status])
            self.assertEqual(outcome.fields[self.settings.fields.consecutive_failures], 2)

    def test_first_look_rows_are_still_protected_when_mixed_with_second_looks(self):
        """同一批里混着第一次看的和第二次看的：第二次的判死，第一次的照样被拦。"""
        rows = []
        for i in range(12):
            row = xhs_row(f"second{i}")
            row.consecutive_failures = 1
            rows.append(row)
        rows += [xhs_row(f"first{i}") for i in range(12)]
        report = self.run_with(lambda *a, **k: err(200, 1003, "未找到对应内容"), rows)

        self.assertTrue(report.breaker_tripped)
        self.assertEqual(report.breaker_attempted, 12)
        for outcome in report.outcomes:
            if outcome.record_id.startswith("second"):
                self.assertEqual(outcome.status, runner.STATUS_GONE)
            else:
                self.assertEqual(outcome.status, runner.STATUS_FAILED)
                self.assertEqual(outcome.fields[self.settings.fields.consecutive_failures], 1)

    def test_small_batch_does_not_trip_breaker(self):
        row = xhs_row()
        row.consecutive_failures = 1
        report = self.run_with([err(200, 1003, "未找到对应内容")], [row])
        self.assertFalse(report.breaker_tripped)
        self.assertEqual(report.outcomes[0].status, runner.STATUS_GONE)


class TestCooldown(RunnerTest):
    def test_recently_refreshed_row_is_skipped_free(self):
        row = xhs_row()
        row.last_updated_ms = int((NOW - timedelta(seconds=30)).timestamp() * 1000)
        with mock.patch.object(transport, "post") as posted:
            report = runner.refresh([row], "k", self.settings, now=NOW)
        posted.assert_not_called()
        self.assertEqual(report.outcomes[0].status, runner.STATUS_COOLDOWN)
        self.assertEqual(report.credits, 0)

    def test_forced_refresh_ignores_cooldown(self):
        row = xhs_row()
        row.last_updated_ms = int((NOW - timedelta(seconds=30)).timestamp() * 1000)
        report = self.run_with(
            [sse(comment_page()), sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
            [row], forced=True)
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)

    def test_network_blip_does_NOT_tag_as_dead(self):
        # 这是最重要的一条：一次 5xx 不能把好帖子标成风控/失效
        blip = transport.Response(0, "", "网络错误：timed out")
        report = self.run_with([blip, blip, blip], [xhs_row(tags=["大爆"])])
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_FAILED)
        # 流量状态整列不写 —— 保留上一次的结论
        self.assertNotIn(self.settings.fields.traffic_status, outcome.fields)
        self.assertEqual(outcome.fields[self.settings.fields.refresh_status], runner.STATUS_FAILED)


class TestPartialFailure(RunnerTest):
    def test_detail_failure_still_writes_comment_data(self):
        # 评论拿到了，detail 挂了 —— 不该整行判失败
        report = self.run_with(
            [sse(comment_page(count=42)), err(500, 1005, "服务暂时不可用，请稍后重试")],
            [xhs_row()],
        )
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertEqual(outcome.fields[self.settings.fields.comment_count], 42)

    def test_comments_failure_fails_the_row(self):
        report = self.run_with([err(500, 1005, "服务暂时不可用，请稍后重试")] * 3, [xhs_row()])
        self.assertEqual(report.outcomes[0].status, runner.STATUS_FAILED)


class TestFatalErrorsStopTheBatch(RunnerTest):
    def test_invalid_key_aborts_but_keeps_finished_rows(self):
        calls = {"n": 0}

        def responder(url, headers, body, **kwargs):
            calls["n"] += 1
            if calls["n"] <= 2:
                return sse(comment_page()) if calls["n"] == 1 else sse(
                    {"like_count": 1, "points": {"cost": 10, "balance": 1}})
            return err(401, 1401, "API Key 无效或已失效。")

        report = self.run_with(responder, [xhs_row("rec1"), xhs_row("rec2"), xhs_row("rec3")])
        # 第一行的结果保住了；中止后的行产出「留待下一轮」的空结果，**不写回**——
        # 它们的最后更新时间保持原样，Key 修好后下一轮自然重捞。
        written = [o for o in report.outcomes if o.fields]
        self.assertEqual([o.record_id for o in written], ["rec1"])
        self.assertEqual(written[0].status, runner.STATUS_OK)
        deferred = [o for o in report.outcomes if o.status == runner.STATUS_DEFERRED]
        self.assertEqual({o.record_id for o in deferred}, {"rec2", "rec3"})
        self.assertIn("1401", report.aborted_reason)
        self.assertTrue(report.fatal)

    def test_insufficient_balance_aborts(self):
        report = self.run_with([err(200, 1004, "当前 API Key 积分不足。")], [xhs_row()])
        # 中止的行不写回任何字段，只在报告里留痕。
        self.assertEqual([o for o in report.outcomes if o.fields], [])
        self.assertIn("积分不足", report.aborted_reason)
        self.assertTrue(report.fatal)


class TestRateLimit(RunnerTest):
    def test_retries_once_then_succeeds(self):
        queue = [
            transport.Response(429, "application/json", json.dumps(
                {"error": "rate_limited", "error_description": "请求过于频繁", "retry_after": 0})),
            sse(comment_page(count=7)),
            sse({"like_count": 1, "points": {"cost": 10, "balance": 1}}),
        ]
        with mock.patch.object(transport, "post", side_effect=lambda *a, **k: queue.pop(0)), \
             mock.patch("time.sleep"):
            report = runner.refresh([xhs_row()], "k", self.settings, now=NOW)
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(report.outcomes[0].fields[self.settings.fields.comment_count], 7)


class TestBadLink(RunnerTest):
    def test_unparseable_link_costs_nothing(self):
        row = Row(record_id="rec9", link_cell="待补链接")
        with mock.patch.object(transport, "post") as posted:
            report = runner.refresh([row], "k", self.settings, now=NOW)
        posted.assert_not_called()
        self.assertEqual(report.outcomes[0].status, runner.STATUS_SKIPPED)
        self.assertEqual(report.credits, 0)

    def test_unparseable_link_does_not_strip_existing_tags(self):
        """链接识别不了 ≠ 帖子没事了。这一轮没获得任何新信息，就别碰流量状态。"""
        row = Row(record_id="rec9", link_cell="待补链接", current_tags=["风控中", "已复盘"])
        with mock.patch.object(transport, "post"):
            report = runner.refresh([row], "k", self.settings, now=NOW)
        self.assertNotIn(self.settings.fields.traffic_status, report.outcomes[0].fields)


class TestDouyin(RunnerTest):
    def _row(self):
        return Row(record_id="d1", link_cell="https://www.douyin.com/video/7123456789012345678",
                   publish_time_ms=int((NOW - timedelta(days=1)).timestamp() * 1000))

    def test_null_comment_count_backfilled_from_detail(self):
        page = {"items": [{"content": "哈哈", "like_count": 2, "is_hot": True,
                           "ip_location": "浙江", "author": {"nickname": "路人"}}],
                "comment_count": None, "points": {"cost": 10, "balance": 100}}
        report = self.run_with(
            [sse(page), sse({"comment_count": 321, "like_count": 5000, "points": {"cost": 10, "balance": 90}})],
            [self._row()],
        )
        fields = report.outcomes[0].fields
        self.assertEqual(fields[self.settings.fields.comment_count], 321)
        self.assertEqual(fields[self.settings.fields.platform], "抖音")

    def test_douyin_never_touches_pin_status(self):
        """抖音评论接口没有置顶字段，判不了——「置顶状态」列绝不碰，
        写「无置顶」冒充结论会被运营当真。"""
        page = {"items": [], "comment_count": 5, "points": {"cost": 10, "balance": 1}}
        report = self.run_with([sse(page), sse({"comment_count": 5, "points": {"cost": 10, "balance": 1}})],
                               [self._row()])
        self.assertNotIn(self.settings.fields.pinned_status, report.outcomes[0].fields)

    def test_douyin_never_touches_comment_status(self):
        """没填关键词的抖音行判不了「显示没显示」，绝不能碰「评论状态」列。
        （填了关键词的抖音行现在能判——匹配的是第一页评论，不依赖置顶字段。）"""
        page = {"items": [], "comment_count": 5, "points": {"cost": 10, "balance": 1}}
        report = self.run_with([sse(page), sse({"comment_count": 5, "points": {"cost": 10, "balance": 1}})],
                               [self._row()])
        self.assertNotIn(self.settings.fields.comment_status, report.outcomes[0].fields)


class TestPinnedTracking(RunnerTest):
    """「置顶状态」「评论状态」都是单选，机器直接覆盖当前值。
    置顶三值的「掉了/从来没有」全看「置顶状态」列自己的历史。"""

    def _row(self, *, keywords=None, pin_status=""):
        row = xhs_row(keywords=keywords)
        row.pin_status = pin_status
        return row

    def _run(self, pinned, row, **kwargs):
        with self.trusted_channel():
            return self.run_with(
                [sse(comment_page(pinned=pinned)),
                 sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
                [row], **kwargs,
            )

    def test_hit_writes_displayed(self):
        fields = self._run(True, self._row(keywords=["好用"])).outcomes[0].fields
        self.assertEqual(fields[self.settings.fields.comment_status],
                         self.settings.comment_status.displayed)

    def test_miss_writes_not_displayed(self):
        fields = self._run(True, self._row(keywords=["OKMAN口溶膜"])).outcomes[0].fields
        self.assertEqual(fields[self.settings.fields.comment_status],
                         self.settings.comment_status.not_displayed)

    def test_a_hand_filled_comment_status_is_not_overwritten(self):
        """2026-10-26 运营定：只覆盖机器自己写的那两个值。手填的「改评发布 /
        二次评论 / 改评显示」原样保留，诊断信息说一声这一轮判出来是什么。"""
        f = self.settings.fields
        row = self._row(keywords=["好用"])
        row.comment_status = "改评发布"
        fields = self._run(True, row).outcomes[0].fields
        self.assertNotIn(f.comment_status, fields)
        self.assertIn("手填的「改评发布」，不覆盖", fields[f.failure_reason])

    def test_the_machines_own_values_are_still_updated(self):
        row = self._row(keywords=["好用"])
        row.comment_status = self.settings.comment_status.not_displayed
        fields = self._run(True, row).outcomes[0].fields
        self.assertEqual(fields[self.settings.fields.comment_status],
                         self.settings.comment_status.displayed)

    def test_no_keywords_leaves_comment_status_alone(self):
        """没填关键词的行判不了「显示没显示」，这一列绝不能碰。"""
        fields = self._run(False, self._row()).outcomes[0].fields
        self.assertNotIn(self.settings.fields.comment_status, fields)

    def test_pinned_writes_ok(self):
        fields = self._run(True, self._row()).outcomes[0].fields
        self.assertEqual(fields[self.settings.fields.pinned_status],
                         self.settings.pin_status.pinned_ok)

    def test_never_pinned(self):
        fields = self._run(False, self._row()).outcomes[0].fields
        self.assertEqual(fields[self.settings.fields.pinned_status],
                         self.settings.pin_status.never_pinned)

    def test_pin_fell_off_after_ok(self):
        """上一轮「置顶成功」、这一轮没置顶 → 「置顶掉了」，
        掉落那一轮诊断信息里额外报警。"""
        ps = self.settings.pin_status
        fields = self._run(False, self._row(pin_status=ps.pinned_ok)).outcomes[0].fields
        self.assertEqual(fields[self.settings.fields.pinned_status], ps.pinned_lost)
        self.assertIn("置顶已不在", fields[self.settings.fields.failure_reason])

    def test_lost_stays_lost(self):
        """掉了之后一直没恢复保持「置顶掉了」，不退回「无置顶」。"""
        ps = self.settings.pin_status
        fields = self._run(False, self._row(pin_status=ps.pinned_lost)).outcomes[0].fields
        self.assertEqual(fields[self.settings.fields.pinned_status], ps.pinned_lost)


    def test_unknown_option_is_skipped_with_note(self):
        """选项还没建：跳过这一列并在诊断里提示，别拖垮整行写回。"""
        report = self._run(True, self._row(keywords=["好用"]),
                           comment_status_options=["待评论"],
                           pin_status_options=["无置顶"])
        fields = report.outcomes[0].fields
        self.assertNotIn(self.settings.fields.comment_status, fields)
        self.assertNotIn(self.settings.fields.pinned_status, fields)
        self.assertIn("还没建选项", fields[self.settings.fields.failure_reason])


class TestChannelPinCapability(RunnerTest):
    """端到端钉住那次真实事故：**置顶值不可信的通道一格都不许写**。

    2026-09-21 实测，同一条笔记的同一条 comment_id：
        TikHub       show_tags_v2: [{"type": "user_top"}]   ← 置顶
        SocialDataX  "is_pinned": false                      ← 说没置顶
    当时 TikHub 余额耗尽、整轮降到 SocialDataX，于是一整表的「置顶成功」
    被刷成「置顶掉了」，运营对着一屋子好好的置顶去补置顶。

    注意这里**不加 trusted_channel()**——测的就是默认那家（SocialDataX）
    在默认声明下的行为。上面那组阶梯用例才需要把它标成可信。
    """

    def _run(self, *, pin_status=""):
        row = xhs_row()
        row.pin_status = pin_status
        return self.run_with(
            [sse(comment_page(pinned=False)),
             sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
            [row],
        ).outcomes[0].fields

    def test_untrusted_channel_never_writes_pin_lost(self):
        """这就是那个假告警的正解：那一格保持原样，不是写「掉了」。"""
        fields = self._run(pin_status=self.settings.pin_status.pinned_ok)
        self.assertNotIn(self.settings.fields.pinned_status, fields)

    def test_untrusted_channel_never_writes_never_pinned_either(self):
        """没历史的行同样不写「无置顶」——那也是它没资格下的结论。"""
        self.assertNotIn(self.settings.fields.pinned_status, self._run())

    def test_untrusted_round_says_so_in_the_diagnosis(self):
        """不碰那一列和「什么都没发生」长得一样，必须在诊断信息里出声，
        否则运营盯着一个再也不更新的旧状态还以为机器在正常巡查。"""
        fields = self._run(pin_status=self.settings.pin_status.pinned_ok)
        note = fields[self.settings.fields.failure_reason]
        self.assertIn("没查过，不是没置顶", note)
        # 而且绝不能同时再报一句「置顶已不在」——那正是要消灭的假告警。
        self.assertNotIn("置顶已不在", note)

    def test_the_other_columns_still_get_written(self):
        """只掐置顶这一件事。评论数、快照、平台这些照常落表——
        否则一次降级会变成整行不更新，那是另一种坏。"""
        fields = self._run()
        f = self.settings.fields
        self.assertEqual(fields[f.comment_count], 50)
        self.assertEqual(fields[f.platform], "小红书")
        self.assertIn("好用！", fields[f.comment_digest])

    def test_trusted_channel_is_unaffected(self):
        """对照组：同样的响应，通道可信时照常判「掉了」——
        这道闸只在通道不可信时收紧，别把正常链路一起掐了。"""
        with self.trusted_channel():
            row = xhs_row()
            row.pin_status = self.settings.pin_status.pinned_ok
            fields = self.run_with(
                [sse(comment_page(pinned=False)),
                 sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
                [row],
            ).outcomes[0].fields
        self.assertEqual(fields[self.settings.fields.pinned_status],
                         self.settings.pin_status.pinned_lost)

class BlueWordCase(RunnerTest):
    """蓝词那几组用例共用的固件：一页带蓝词标记的评论 + 写回前重读的假表。"""

    CHECKED = NOW + timedelta(minutes=3)      # 「蓝词来源」里写的就是它（+8 显示）
    WHEN = "2026-08-21 20:03"

    def setUp(self):
        super().setUp()
        # 固件是 SocialDataX 形状的，而线上 SocialDataX 会抹平蓝词标记、不报这一维
        # （见 TestBlueWordChannel）。这一组测的是扫描口径，不是通道，所以标成会报。
        patcher = mock.patch.dict(
            providers.XHS_COMMENT_CAPABILITIES,
            {providers.SOCIALDATAX: {"pinned": False, "author": False, "blue_words": True}})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _page(self, *contents, count=30):
        return sse({
            "items": [{"content": c, "like_count": 5, "is_pinned": False,
                       "is_author_comment": False, "ip_location": "上海",
                       "author": {"name": "路人"}} for c in contents],
            "comment_count": count, "top_level_comment_count": count,
            "points": {"cost": 10, "balance": 900},
        })

    def _detail(self):
        return sse({"like_count": 100, "collect_count": 20,
                    "points": {"cost": 10, "balance": 890}})

    def _run(self, row, *contents, count=30, **kwargs):
        kwargs.setdefault("clock", lambda: self.CHECKED)
        return self.run_with([self._page(*contents, count=count), self._detail()], [row],
                             **kwargs)

    @staticmethod
    def _row(*, words=(), tags=None, sources=""):
        row = xhs_row(tags=list(tags or []))
        row.blue_words = list(words)
        row.blue_word_sources = sources
        return row

    class _FakeTable:
        """写回前会重读「蓝词字段」「蓝词来源」的现值：cells 就是那一刻表里的值。"""

        def __init__(self, cells, *, fail=False):
            self.cells = cells
            self.fail = fail
            self.updates = None

        def batch_get(self, record_ids):
            if self.fail:
                raise RuntimeError("重读失败")
            return [{"record_id": rid, "fields": dict(self.cells)} for rid in record_ids]

        def batch_update(self, updates, errors=None):
            self.updates = updates
            return len(updates)

    def _written(self, report, fresh_words, sources="", **kwargs):
        f = self.settings.fields
        table = self._FakeTable({f.blue_words: list(fresh_words), f.blue_word_sources: sources})
        runner.write_back(table, report, **kwargs)
        return table.updates[0]["fields"]



class TestBlueWordBackfill(BlueWordCase):
    """蓝词回填（2026-10-22 起的口径）：只在三个时刻扫——

    1. 「蓝词字段」还空着 → 每轮扫，抓到一次就停；
    2. 帖子到爆贴 → 再扫一次；3. 到大爆 → 再扫一次。

    扫到的新词只加不减，「蓝词来源」记出自哪条评论、什么时候。「是否截图」
    只在爆贴（含）以上的那次扫描里翻：三五条评论的帖子不叫人截图。
    """

    # —— 1. 首抓：还没抓到过就每轮扫，抓到一次就停 ——

    def test_first_capture_below_hot_records_the_word_but_asks_for_no_screenshot(self):
        """三五条评论的帖子：词记下来、出处记下来，但不翻「是否截图」——
        截图提醒只针对爆贴的蓝词。"""
        f = self.settings.fields
        report = self._run(self._row(), "普通评论", "是我理解的这个 #XIWU型号B[搜索高亮]# 吗",
                           count=3)
        self.assertIn("新蓝词：XIWU型号B", report.outcomes[0].reason)   # 日志行看得到
        written = self._written(report, [])
        self.assertEqual(written[f.blue_words], ["XIWU型号B"])
        self.assertEqual(written[f.blue_word_sources],
                         f"{self.WHEN} 【观察中】XIWU型号B ← 路人: 是我理解的这个 "
                         "#XIWU型号B[搜索高亮]# 吗")
        self.assertNotIn(f.blue_word_shot, written)
        note = written[f.failure_reason]
        self.assertIn("新蓝词：XIWU型号B", note)
        self.assertIn("先不用截图", note)
        self.assertNotIn("请截图", note)
        self.assertNotIn(f.blue_word_images, written)                       # 附件列机器不碰

    def test_first_capture_on_a_hot_post_asks_for_a_screenshot(self):
        f = self.settings.fields
        report = self._run(self._row(tags=["爆贴"]), "#XIWU按摩椅[搜索高亮]# 真不错", count=60)
        written = self._written(report, [])
        self.assertEqual(written[f.blue_words], ["XIWU按摩椅"])
        self.assertEqual(written[f.blue_word_shot], "未截图")
        self.assertIn("（已加进「蓝词字段」，请截图）", written[f.failure_reason])
        self.assertTrue(written[f.blue_word_sources].startswith(f"{self.WHEN} 【爆贴】XIWU按摩椅 ← "))

    def test_no_highlight_keeps_scanning_and_touches_nothing(self):
        """还没抓到过、这一轮也没有：什么都不写，下一轮接着扫。"""
        report = self._run(self._row(), "好用！", "回购了")
        self.assertIsNone(report.outcomes[0].blue_word_plan)

    def test_after_the_first_capture_new_words_are_ignored_until_hot(self):
        """抓到过一次就停：同一档里评论再冒出新词，这几列一个字都不碰。"""
        row = self._row(words=["XIWU型号A"], tags=["评估中"],
                        sources=f"2026-08-20 10:00 【评估中】XIWU型号A ← 路人: ...")
        report = self._run(row, "#XIWU按摩椅[搜索高亮]# 真不错", count=40)
        self.assertIsNone(report.outcomes[0].blue_word_plan)
        written = self._written(report, ["XIWU型号A"])
        f = self.settings.fields
        for column in (f.blue_words, f.blue_word_shot, f.blue_word_sources):
            self.assertNotIn(column, written)
        self.assertNotIn("蓝词", written[f.failure_reason])

    def test_a_word_added_by_hand_during_the_run_survives(self):
        """开跑到写回隔着几分钟：运营这中间手工补了「新款」，整列覆盖不能把它抹掉。"""
        report = self._run(self._row(), "#XIWU按摩椅[搜索高亮]#")
        written = self._written(report, ["新款"])
        self.assertEqual(written[self.settings.fields.blue_words], ["新款", "XIWU按摩椅"])

    def test_operator_already_added_the_word_means_nothing_to_do(self):
        """首抓那几分钟里运营自己把这个词填上了：不写、不记、不翻开关——人已经看到了。"""
        f = self.settings.fields
        report = self._run(self._row(tags=["爆贴"]), "#XIWU按摩椅[搜索高亮]#", count=60)
        written = self._written(report, ["XIWU按摩椅"])
        for column in (f.blue_words, f.blue_word_shot, f.blue_word_sources):
            self.assertNotIn(column, written)
        self.assertNotIn("新蓝词", written[f.failure_reason])

    # —— 2/3. 到爆贴、到大爆各再扫一次 ——

    def test_reaching_hot_rescans_once_and_asks_for_a_screenshot(self):
        f = self.settings.fields
        old = "2026-08-20 10:00 【评估中】XIWU型号A ← 路人: 买了 #XIWU型号A[搜索高亮]#"
        row = self._row(words=["XIWU型号A"], tags=["评估中"], sources=old)
        report = self._run(row, "#XIWU型号A[搜索高亮]# 好用", "#XIWU按摩椅[搜索高亮]# 真不错",
                           count=55)
        self.assertIn("到了爆贴，蓝词复扫一次", report.outcomes[0].reason)
        written = self._written(report, ["XIWU型号A"], sources=old)
        self.assertEqual(written[f.blue_words], ["XIWU型号A", "XIWU按摩椅"])   # 只加不减
        self.assertEqual(written[f.blue_word_sources],
                         old + f"\n{self.WHEN} 【爆贴】XIWU按摩椅 ← 路人: #XIWU按摩椅[搜索高亮]# 真不错")
        self.assertEqual(written[f.blue_word_shot], "未截图")
        self.assertIn("到了爆贴，蓝词复扫一次：新蓝词 XIWU按摩椅（已加进「蓝词字段」），请截图",
                      written[f.failure_reason])

    def test_rescan_without_new_words_still_asks_for_a_screenshot_of_what_is_there(self):
        """爆贴之前抓到的词当时没叫人截图；到了爆贴还看得到，就是要截的「爆贴蓝词」。
        没有新词也记一行——那一行就是「爆贴这一档扫过了」的账。"""
        f = self.settings.fields
        row = self._row(words=["XIWU型号A"], tags=["评估中"])
        report = self._run(row, "#XIWU型号A[搜索高亮]# 好用", count=55)
        written = self._written(report, ["XIWU型号A"])
        self.assertNotIn(f.blue_words, written)
        self.assertEqual(written[f.blue_word_sources],
                         f"{self.WHEN} 【爆贴】复扫：没有新蓝词，评论里还看得到：XIWU型号A")
        self.assertEqual(written[f.blue_word_shot], "未截图")
        self.assertIn("没有新蓝词，评论里还看得到 XIWU型号A，请截图", written[f.failure_reason])

    def test_rescan_with_no_blue_words_on_the_page_records_it_and_asks_nothing(self):
        f = self.settings.fields
        row = self._row(words=["XIWU型号A"], tags=["评估中"])
        report = self._run(row, "好用！", count=55)
        written = self._written(report, ["XIWU型号A"])
        self.assertEqual(written[f.blue_word_sources],
                         f"{self.WHEN} 【爆贴】复扫：没有新蓝词，评论里也没看到蓝词")
        self.assertNotIn(f.blue_word_shot, written)
        self.assertIn("蓝词复扫一次：评论里没看到蓝词", written[f.failure_reason])

    def test_once_hot_is_scanned_it_stops_until_super_hot(self):
        log = f"2026-08-20 10:00 【爆贴】复扫：没有新蓝词，评论里也没看到蓝词"
        row = self._row(words=["XIWU型号A"], tags=["爆贴"], sources=log)
        report = self._run(row, "#XIWU按摩椅[搜索高亮]#", count=80)
        self.assertIsNone(report.outcomes[0].blue_word_plan)

    def test_reaching_super_hot_rescans_once_more(self):
        f = self.settings.fields
        log = f"2026-08-20 10:00 【爆贴】复扫：没有新蓝词，评论里也没看到蓝词"
        row = self._row(words=["XIWU型号A"], tags=["爆贴"], sources=log)
        report = self._run(row, "#XIWU按摩椅[搜索高亮]#", count=120)
        written = self._written(report, ["XIWU型号A"], sources=log)
        self.assertEqual(written[f.blue_words], ["XIWU型号A", "XIWU按摩椅"])
        self.assertIn(f"\n{self.WHEN} 【大爆】XIWU按摩椅 ← ", written[f.blue_word_sources])
        self.assertEqual(written[f.blue_word_shot], "未截图")
        # 扫完大爆就再也不扫了
        row = self._row(words=["XIWU型号A", "XIWU按摩椅"], tags=["大爆"],
                        sources=written[f.blue_word_sources])
        report = self._run(row, "#又一个[搜索高亮]#", count=300)
        self.assertIsNone(report.outcomes[0].blue_word_plan)

    def test_jumping_straight_to_super_hot_is_one_scan(self):
        row = self._row(words=["XIWU型号A"], tags=["评估中"],
                        sources="2026-08-20 10:00 【评估中】XIWU型号A ← 路人: …")
        report = self._run(row, "#XIWU按摩椅[搜索高亮]#", count=150)
        plan = report.outcomes[0].blue_word_plan
        self.assertTrue(plan.rescan)
        self.assertEqual(plan.stage, "大爆")

    def test_old_rows_that_are_already_hot_do_not_all_rescan_on_day_one(self):
        """「蓝词来源」是新加的列，老行上它是空的。拿开跑时的档位当账：上线那天
        已经爆贴的老帖不会集体再被翻一遍「未截图」，把运营截过的图撤销掉。"""
        row = self._row(words=["XIWU型号A"], tags=["爆贴"])
        report = self._run(row, "#XIWU按摩椅[搜索高亮]#", count=70)
        self.assertIsNone(report.outcomes[0].blue_word_plan)

    def test_a_missed_rescan_is_made_up_from_the_ledger(self):
        """跨过爆贴那一轮没扫成（降到了抹掉蓝词标记的备胎），「流量状态」却已经
        升上去了：账上记的最高还是评估中，下一轮照样补扫。"""
        row = self._row(words=["XIWU型号A"], tags=["爆贴"],
                        sources="2026-08-20 10:00 【评估中】XIWU型号A ← 路人: …")
        report = self._run(row, "#XIWU按摩椅[搜索高亮]#", count=70)
        plan = report.outcomes[0].blue_word_plan
        self.assertTrue(plan.rescan)
        self.assertEqual(plan.stage, "爆贴")

    def test_a_tier_that_cannot_land_does_not_trigger_its_rescan(self):
        """「流量状态」里没建「大爆」选项：这一档写不进去，复扫也不做——
        否则账上永远差这一档，每轮都会像是刚到大爆。"""
        log = "2026-08-20 10:00 【爆贴】复扫：没有新蓝词，评论里也没看到蓝词"
        row = self._row(words=["XIWU型号A"], tags=["爆贴"], sources=log)
        known = [t for t in self.settings.tags.machine_written() if t != "大爆"]
        report = self._run(row, "#XIWU按摩椅[搜索高亮]#", count=150, known_options=known)
        self.assertIsNone(report.outcomes[0].blue_word_plan)

    def test_text_inside_a_comment_is_not_read_as_the_ledger(self):
        """评论正文里有人打了「【大爆】」：账只认行首，不认正文。"""
        log = "2026-08-20 10:00 【评估中】XIWU型号A ← 路人: 这个必须 【大爆】 啊"
        row = self._row(words=["XIWU型号A"], tags=["评估中"], sources=log)
        report = self._run(row, "#XIWU按摩椅[搜索高亮]#", count=60)
        self.assertTrue(report.outcomes[0].blue_word_plan.rescan)

    def test_clearing_the_word_column_starts_over(self):
        """运营想让机器重新抓一遍：把「蓝词字段」清空就回到「每轮扫、抓到就停」。"""
        log = "2026-08-20 10:00 【大爆】复扫：没有新蓝词，评论里也没看到蓝词"
        report = self._run(self._row(tags=["大爆"], sources=log), "#XIWU按摩椅[搜索高亮]#",
                           count=150)
        plan = report.outcomes[0].blue_word_plan
        self.assertFalse(plan.rescan)
        self.assertEqual(plan.new_words, ["XIWU按摩椅"])

    # —— 写回的几道闸 ——

    def test_reread_failure_skips_this_round(self):
        """重读失败就这一轮不回填：词没记下来，下一轮照样当新词扫到，什么都不丢。"""
        f = self.settings.fields
        report = self._run(self._row(), "#XIWU按摩椅[搜索高亮]#")
        table = self._FakeTable({}, fail=True)
        runner.write_back(table, report)
        written = table.updates[0]["fields"]
        for column in (f.blue_words, f.blue_word_shot, f.blue_word_sources):
            self.assertNotIn(column, written)
        self.assertIn(f.refresh_status, written)   # 其余列照常

    def test_missing_column_does_not_flip_the_flag_or_claim_success(self):
        """表里还没建「蓝词字段」：开关不翻、也不能说「已加进」——否则运营会被
        叫去截一个表里根本没记下来的词，下一轮又当新词再叫一次。"""
        f = self.settings.fields
        report = self._run(self._row(tags=["爆贴"]), "#XIWU按摩椅[搜索高亮]#", count=60)
        known = {f.refresh_status, f.failure_reason, f.last_updated, f.queued,
                 f.comment_count, f.platform, f.traffic_status, f.comment_digest,
                 f.alive_confirmed, f.consecutive_failures, f.blue_word_shot,
                 f.blue_word_sources}
        dropped: set = set()
        written = self._written(report, [], known_fields=known, dropped_fields=dropped)
        self.assertIn(f.blue_words, dropped)
        for column in (f.blue_words, f.blue_word_shot, f.blue_word_sources):
            self.assertNotIn(column, written)
        self.assertIn("未能记录", written[f.failure_reason])
        self.assertNotIn("已加进", written[f.failure_reason])

    def test_mistyped_column_does_not_flip_the_flag_either(self):
        f = self.settings.fields
        report = self._run(self._row(tags=["爆贴"]), "#XIWU按摩椅[搜索高亮]#", count=60)
        mistyped: set = set()
        written = self._written(report, [], field_types={f.blue_words: 1, f.blue_word_shot: 3},
                                mistyped_fields=mistyped)
        self.assertIn(f.blue_words, mistyped)
        self.assertNotIn(f.blue_words, written)
        self.assertNotIn(f.blue_word_shot, written)
        self.assertIn("不是多选列", written[f.failure_reason])

    def test_missing_sources_column_still_records_the_words(self):
        """「蓝词来源」还没建（老表没点「补齐缺的列」）：词照记、开关照翻，
        这一列被写回的列闸挡下、运行日志点名缺列。复扫退回只看「流量状态」跨没跨门槛。"""
        f = self.settings.fields
        report = self._run(self._row(tags=["爆贴"]), "#XIWU按摩椅[搜索高亮]#", count=60)
        known = {f.refresh_status, f.failure_reason, f.last_updated, f.queued,
                 f.comment_count, f.platform, f.traffic_status, f.comment_digest,
                 f.alive_confirmed, f.consecutive_failures, f.blue_words, f.blue_word_shot}
        dropped: set = set()
        written = self._written(report, [], known_fields=known, dropped_fields=dropped)
        self.assertEqual(written[f.blue_words], ["XIWU按摩椅"])
        self.assertEqual(written[f.blue_word_shot], "未截图")
        self.assertIn(f.blue_word_sources, dropped)

    def test_known_word_in_another_case_is_not_new(self):
        """表里人工填的「型号a」和评论里高亮的「型号A」是同一个词：复扫不重复追加。"""
        f = self.settings.fields
        row = self._row(words=["型号a"], tags=["评估中"])
        report = self._run(row, "买了 #型号A[搜索高亮]#", count=55)
        self.assertEqual(report.outcomes[0].blue_word_plan.new_words, [])
        written = self._written(report, ["型号a"])
        self.assertNotIn(f.blue_words, written)
        self.assertIn("复扫：没有新蓝词", written[f.blue_word_sources])

    def test_missing_shot_option_still_appends_the_word(self):
        """「是否截图」还没建「未截图」选项：词照样回填，翻转跳过并在诊断里提示，
        别让一个缺选项拖垮整行写回。"""
        f = self.settings.fields
        report = self._run(self._row(tags=["爆贴"]), "#XIWU按摩椅[搜索高亮]#", count=60,
                           blue_word_shot_options=["已截图"])
        written = self._written(report, [])
        self.assertEqual(written[f.blue_words], ["XIWU按摩椅"])
        self.assertNotIn(f.blue_word_shot, written)
        self.assertIn("还没建选项「未截图」", written[f.failure_reason])

    def test_missing_shot_option_is_not_mentioned_below_hot(self):
        """爆贴以下本来就不翻开关：缺不缺「未截图」选项和这一轮无关，别报。"""
        report = self._run(self._row(), "#XIWU按摩椅[搜索高亮]#", count=3,
                           blue_word_shot_options=["已截图"])
        written = self._written(report, [])
        self.assertNotIn("还没建选项", written[self.settings.fields.failure_reason])

    def test_failed_round_never_touches_the_blue_word_columns(self):
        report = self.run_with(lambda *a, **k: err(500, 1005, "服务暂时不可用"), [self._row()])
        self.assertIsNone(report.outcomes[0].blue_word_plan)


class TestBlueWordExcludes(BlueWordCase):
    """登记表里的「蓝词排除词」：写进「蓝词字段」之前就筛掉。"""

    def setUp(self):
        super().setUp()
        self.settings.blue_word_excludes = ("竞品J", "rivalb")

    def test_only_excluded_words_change_nothing(self):
        """一轮里只出现了排除词：不记词、不翻「是否截图」，还算「没抓到过」。"""
        report = self._run(self._row(tags=["爆贴"]), "#竞品J[搜索高亮]# 也行",
                           "#RivalB黑胶[搜索高亮]#", count=60)
        self.assertIsNone(report.outcomes[0].blue_word_plan)

    def test_excluded_words_are_left_out_and_named(self):
        f = self.settings.fields
        report = self._run(self._row(tags=["爆贴"]), "#竞品J[搜索高亮]#",
                           "#SPX能量胶[搜索高亮]#", count=60)
        written = self._written(report, [])
        self.assertEqual(written[f.blue_words], ["SPX能量胶"])
        self.assertEqual(written[f.blue_word_shot], "未截图")
        self.assertNotIn("竞品J", written[f.blue_word_sources])
        self.assertIn("排除词不记：竞品J", written[f.failure_reason])

    def test_rescan_with_only_excluded_words_does_not_ask_for_a_screenshot(self):
        f = self.settings.fields
        row = self._row(words=["SPX"], tags=["评估中"])
        report = self._run(row, "#竞品J[搜索高亮]#", count=55)
        written = self._written(report, ["SPX"])
        self.assertNotIn(f.blue_word_shot, written)
        self.assertIn("排除词不记：竞品J", written[f.blue_word_sources])

    def test_existing_words_are_never_removed(self):
        """格子里已有的竞品词不自动删：分不清是不是人手填的（要删走一次性脚本）。"""
        f = self.settings.fields
        row = self._row(words=["竞品J"], tags=["评估中"])
        report = self._run(row, "#SPX[搜索高亮]#", count=55)
        written = self._written(report, ["竞品J"])
        self.assertEqual(written[f.blue_words], ["竞品J", "SPX"])


class TestBlueWordChannel(RunnerTest):
    """通道把蓝词标记抹平了（SocialDataX，线上实测）：那一轮蓝词判定整个不做。

    首抓无所谓（抠不到就下一轮再扫），复扫却会被记成「爆贴扫过了、没有新词」，
    从此不再扫——所以复扫也不能在这种轮次里做，留给通道恢复之后。
    """

    def test_rescan_waits_for_a_channel_that_keeps_the_markers(self):
        row = xhs_row(tags=["评估中"])
        row.blue_words = ["XIWU型号A"]
        row.blue_word_sources = "2026-08-20 10:00 【评估中】XIWU型号A ← 路人: …"
        page = sse({"items": [{"content": "XIWU按摩椅 真不错", "like_count": 1,
                               "is_pinned": False, "is_author_comment": False}],
                    "comment_count": 60, "top_level_comment_count": 60,
                    "points": {"cost": 10, "balance": 900}})
        detail = sse({"like_count": 1, "points": {"cost": 10, "balance": 890}})
        report = self.run_with([page, detail], [row])
        self.assertIsNone(report.outcomes[0].blue_word_plan)
        self.assertNotIn(self.settings.fields.blue_word_sources, report.outcomes[0].fields)


class TestThrottleRecoveryWriteBack(RunnerTest):
    """「疑似限流」恢复后机器自己摘：落表时摘掉标签、「限流前评论数」写回 0；
    写回前重读现值的那一步（_reconcile_tags）也得认这一轮的「摘」。"""

    def _row(self, *, baseline=100, tags=("疑似限流", "爆贴")):
        row = xhs_row(age_days=3, tags=list(tags))
        row.previous_comment_count = 60
        row.throttle_baseline = baseline
        return row

    def _run(self, row, count, **kwargs):
        page = sse(comment_page(count=count, pinned=False))
        detail = sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})
        return self.run_with([page, detail], [row], **kwargs).outcomes[0]

    def test_recovered_row_loses_the_tag_and_resets_the_column(self):
        f = self.settings.fields
        outcome = self._run(self._row(), 90, throttle_ready=True)
        self.assertEqual(outcome.fields[f.traffic_status], ["爆贴"])
        self.assertEqual(outcome.fields[f.throttle_baseline], 0)
        self.assertNotIn("疑似限流", outcome.tag_plan.sticky)

    def test_without_the_column_the_tag_stays(self):
        f = self.settings.fields
        outcome = self._run(self._row(), 90)
        self.assertNotIn(f.traffic_status, outcome.fields)
        self.assertNotIn(f.throttle_baseline, outcome.fields)

    def test_a_drop_writes_the_count_before_it(self):
        f = self.settings.fields
        row = self._row(baseline=None, tags=("爆贴",))
        outcome = self._run(row, 20, throttle_ready=True)
        self.assertIn("疑似限流", outcome.fields[f.traffic_status])
        self.assertEqual(outcome.fields[f.throttle_baseline], 60)


class TestThrottleBaselineFollowsTheTag(RunnerTest):
    """「限流前评论数」跟着标签那一列走：标签没写成，它也不单独写——
    否则标签还挂着、恢复的依据却清零了，之后再也摘不掉。"""

    class _FakeTable:
        def __init__(self, fail=False):
            self.fail = fail
            self.updates = None

        def batch_get(self, record_ids):
            if self.fail:
                raise RuntimeError("重读失败")
            return [{"record_id": rid, "fields": {}} for rid in record_ids]

        def batch_update(self, updates, errors=None):
            self.updates = updates
            return len(updates)

    def _recovered(self):
        row = xhs_row(age_days=3, tags=["疑似限流", "爆贴"])
        row.previous_comment_count = 60
        row.throttle_baseline = 100
        return self.run_with(
            [sse(comment_page(count=90, pinned=False)),
             sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
            [row], throttle_ready=True)

    def test_a_failed_reread_keeps_the_baseline_too(self):
        f = self.settings.fields
        report = self._recovered()
        table = self._FakeTable(fail=True)
        runner.write_back(table, report)
        written = table.updates[0]["fields"]
        self.assertNotIn(f.traffic_status, written)
        self.assertNotIn(f.throttle_baseline, written)
        self.assertIn(f.refresh_status, written)       # 其余列照常写

    def test_a_mistyped_tag_column_keeps_the_baseline_too(self):
        f = self.settings.fields
        report = self._recovered()
        table = self._FakeTable()
        report.outcomes[0].tag_plan.snapshot_tags = []      # 跳过重读那一步的短路
        runner.write_back(table, report, field_types={f.traffic_status: 3,
                                                      f.throttle_baseline: 2})
        written = table.updates[0]["fields"]
        self.assertNotIn(f.traffic_status, written)
        self.assertNotIn(f.throttle_baseline, written)

    def test_a_clean_write_carries_both(self):
        f = self.settings.fields
        report = self._recovered()
        table = self._FakeTable()
        report.outcomes[0].tag_plan.snapshot_tags = []
        runner.write_back(table, report)
        written = table.updates[0]["fields"]
        self.assertEqual(written[f.traffic_status], ["爆贴"])
        self.assertEqual(written[f.throttle_baseline], 0)


class TestEvalBaselineWriteBack(RunnerTest):
    """评估中的增长判据落表：基线两列只在量到评论数的轮次写，时刻就是「最近检查时间」。"""

    CHECKED = NOW + timedelta(minutes=2)

    def _row(self, *, base=None, hours_ago=24.0, tags=("评估中",)):
        row = xhs_row(age_days=2.5, tags=list(tags))
        if base is not None:
            row.eval_baseline_count = base
            row.eval_baseline_ms = int((NOW - timedelta(hours=hours_ago)).timestamp() * 1000)
        return row

    def _run(self, row, count, **kwargs):
        kwargs.setdefault("clock", lambda: self.CHECKED)
        page = sse(comment_page(count=count, pinned=False))
        detail = sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})
        return self.run_with([page, detail], [row], **kwargs).outcomes[0].fields

    def test_first_round_writes_the_baseline(self):
        f = self.settings.fields
        fields = self._run(self._row(), 30)
        self.assertEqual(fields[f.eval_baseline_count], 30)
        self.assertEqual(fields[f.eval_baseline_time], fields[f.last_updated])
        self.assertIn("记下评估基线", fields[f.failure_reason])

    def test_a_stalled_row_becomes_flop_and_keeps_its_baseline(self):
        f = self.settings.fields
        fields = self._run(self._row(base=30), 39)
        self.assertEqual(fields[f.traffic_status], ["无水花"])
        self.assertNotIn(f.eval_baseline_count, fields)
        self.assertNotIn(f.eval_baseline_time, fields)

    def test_a_growing_row_stays_evaluating_and_moves_the_baseline(self):
        f = self.settings.fields
        fields = self._run(self._row(base=30), 40)
        self.assertNotIn(f.traffic_status, fields)        # 评估中没变，不写
        self.assertEqual(fields[f.eval_baseline_count], 40)

    def test_a_failed_round_never_touches_the_baseline(self):
        f = self.settings.fields
        report = self.run_with(lambda *a, **k: err(500, 1005, "服务暂时不可用"),
                               [self._row(base=30)])
        fields = report.outcomes[0].fields
        self.assertNotIn(f.eval_baseline_count, fields)
        self.assertNotIn(f.eval_baseline_time, fields)
        self.assertNotIn(f.traffic_status, fields)

    def test_missing_columns_skip_the_check_with_a_note(self):
        f = self.settings.fields
        fields = self._run(self._row(base=30), 31,
                           eval_unready="表里没建「评估基线评论数」「评估基线时间」")
        self.assertNotIn(f.eval_baseline_count, fields)
        self.assertNotIn(f.traffic_status, fields)
        self.assertIn("表里没建「评估基线评论数」「评估基线时间」", fields[f.failure_reason])

    def test_hand_set_flop_survives_a_round(self):
        """人手改成的无水花（还挂着评估中）：这一轮把评估中摘掉，无水花留着。"""
        fields = self._run(self._row(tags=("评估中", "无水花")), 35)
        self.assertEqual(fields[self.settings.fields.traffic_status], ["无水花"])


class TestFailurePathsLeaveStatusColumnsAlone(RunnerTest):
    """失败/存疑路径对「评论状态」「置顶状态」零发言权。

    一旦有人让失败路径也下「没有显示/无置顶」的结论，一次上游故障就会
    给全表批量覆盖真实状态，诱导运营无谓补评论/补置顶。
    """

    def _row(self, *, strikes=0):
        row = xhs_row(keywords=["OKMAN口溶膜"])
        row.pin_status = self.settings.pin_status.pinned_ok
        row.consecutive_failures = strikes
        return row

    def assert_untouched(self, outcome):
        self.assertNotIn(self.settings.fields.comment_status, outcome.fields)
        self.assertNotIn(self.settings.fields.pinned_status, outcome.fields)

    def test_first_strike_suspect(self):
        report = self.run_with([err(200, 1003, "未找到对应内容")], [self._row()])
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        self.assertIn("疑似受限", outcome.fields[self.settings.fields.traffic_status])
        self.assert_untouched(outcome)

    def test_convicted_gone(self):
        report = self.run_with([err(200, 1008, "当前作品已删除。")],
                               [self._row(strikes=1)])
        self.assertEqual(report.outcomes[0].status, runner.STATUS_GONE)
        self.assert_untouched(report.outcomes[0])

    def test_network_failure(self):
        blip = transport.Response(0, "", "网络错误：timed out")
        report = self.run_with([blip] * 3, [self._row()])
        self.assertEqual(report.outcomes[0].status, runner.STATUS_FAILED)
        self.assert_untouched(report.outcomes[0])


class TestSeedKeywordColumn(RunnerTest):
    """关键词命中不占单独一列：命中的那条评论排在「评论区快照」第一行
    并带「命中」标记；未命中由「评论状态=没有显示」+ 诊断信息表达。"""

    def test_hit_comment_leads_the_digest(self):
        page = comment_page(pinned=True)
        page["items"].append({"content": "朋友安利的西地那非口溶膜", "like_count": 2,
                              "is_pinned": False, "is_author_comment": False,
                              "ip_location": "上海", "author": {"name": "路人"}})
        report = self.run_with(
            [sse(page), sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
            [xhs_row(keywords=["西地那非口溶膜", "cGMP因子"])],
        )
        digest = report.outcomes[0].fields[self.settings.fields.comment_digest]
        first = digest.splitlines()[0]
        self.assertTrue(first.startswith("1. [命中「西地那非口溶膜」"))
        self.assertIn("西地那非口溶膜", first)
        # 置顶那条紧随其后，没有因为命中置前而丢
        self.assertIn("置顶", digest.splitlines()[1])

    def test_miss_reported_via_status_and_notes(self):
        report = self.run_with(
            [sse(comment_page(pinned=False)),
             sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
            [xhs_row(keywords=["西地那非口溶膜"])],
        )
        fields = report.outcomes[0].fields
        self.assertEqual(fields[self.settings.fields.comment_status],
                         self.settings.comment_status.not_displayed)
        self.assertIn("未命中", fields[self.settings.fields.failure_reason])
        # 快照保持普通排序，第一行不是命中标记
        self.assertNotIn("命中「", fields[self.settings.fields.comment_digest])

    def test_zero_comment_page_is_a_real_miss(self):
        """评论数确认为 0 的空页不是空壳：第一页真的什么都没有，
        「没有显示」是可靠结论，端到端也要落列。"""
        page = {"items": [], "comment_count": 0, "top_level_comment_count": 0,
                "next_page_token": "", "points": {"cost": 10, "balance": 1}}
        report = self.run_with(
            [sse(page), sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
            [xhs_row(keywords=["OKMAN口溶膜"])],
        )
        fields = report.outcomes[0].fields
        self.assertEqual(fields[self.settings.fields.comment_status],
                         self.settings.comment_status.not_displayed)


class TestPreviousMetricsShift(RunnerTest):
    """写新的评论数之前先把现值搬进「上次评论数」，公式列才能算增量。

    赞藏那两组曾经和评论数完全对称，四列去掉之后只剩评论数这一组。
    """

    def test_previous_values_are_shifted(self):
        row = xhs_row(prev_count=40)
        report = self.run_with(
            [sse(comment_page(count=50)),
             sse({"like_count": 800, "collect_count": 90,
                  "points": {"cost": 10, "balance": 1}})],
            [row],
        )
        f = self.settings.fields
        fields = report.outcomes[0].fields
        self.assertEqual(fields[f.previous_comment_count], 40)
        self.assertEqual(fields[f.comment_count], 50)

    def test_first_round_writes_only_current(self):
        report = self.run_with(
            [sse(comment_page(count=50)),
             sse({"points": {"cost": 10, "balance": 1}})],
            [xhs_row()],
        )
        f = self.settings.fields
        fields = report.outcomes[0].fields
        self.assertNotIn(f.previous_comment_count, fields)
        self.assertEqual(fields[f.comment_count], 50)

    def test_upstream_likes_never_reach_the_table(self):
        """上游照样返回赞藏（存活判定还用得上），但一个字都不该落表。"""
        report = self.run_with(
            [sse(comment_page(count=50)),
             sse({"like_count": 800, "collect_count": 90,
                  "points": {"cost": 10, "balance": 1}})],
            [xhs_row(prev_count=40)],
        )
        written = set(report.outcomes[0].fields)
        for gone in ("点赞数", "上次点赞数", "收藏数", "上次收藏数"):
            self.assertNotIn(gone, written)


class TestSurgeTime(RunnerTest):
    """「起量时间」只记第一次，而且和「最近检查时间」是同一个时刻。"""

    def _run(self, count, *, prev_count, surge_time_ms=None):
        row = xhs_row(prev_count=prev_count)
        row.surge_time_ms = surge_time_ms
        return self.run_with(
            [sse(comment_page(count=count)),
             sse({"points": {"cost": 10, "balance": 1}})],
            [row],
        )

    def test_a_surge_stamps_the_column(self):
        fields = self._run(60, prev_count=12).outcomes[0].fields
        f = self.settings.fields
        self.assertIn(f.surge_time, fields)
        # 和「最近检查时间」逐字相同：两列对不上，运营拿它对运行日志
        # 会差出几分钟，而这个项目已经为「时间对不上」返过工。
        self.assertEqual(fields[f.surge_time], fields[f.last_updated])

    def test_the_first_stamp_is_never_overwritten(self):
        """第二波更猛也不覆盖。这一列回答「什么时候起来的」，是历史事实；
        每轮都覆盖的话它就退化成「最近一次涨得猛的时间」，而那个问题
        「评论增量」已经回答了。"""
        old = int((NOW - timedelta(days=9)).timestamp() * 1000)
        fields = self._run(400, prev_count=100, surge_time_ms=old).outcomes[0].fields
        self.assertNotIn(self.settings.fields.surge_time, fields)

    def test_only_the_first_surge_is_called_the_first(self):
        """诊断信息不能让人去表里找一个没变过的格子：
        第二波照样如实报「这一轮起量」，但只有第一次才说「这是它第一次起量」。"""
        f = self.settings.fields
        first = self._run(60, prev_count=12).outcomes[0]
        self.assertIn("这一轮起量", first.fields[f.failure_reason])
        self.assertIn("第一次起量", first.fields[f.failure_reason])

        old = int((NOW - timedelta(days=9)).timestamp() * 1000)
        again = self._run(400, prev_count=100, surge_time_ms=old).outcomes[0]
        self.assertIn("这一轮起量", again.fields[f.failure_reason])
        self.assertNotIn("第一次起量", again.fields[f.failure_reason])

    def test_the_diagnosis_never_claims_the_cell_was_written(self):
        """**表里还没建「起量时间」时，这一列会被 write_back 整列挡下
        （dropped_fields），而诊断照样落表。** 所以诊断里绝不能出现
        「已记进/已写入某某列」——那会变成「表里写着已记录、格子根本不存在」。
        同一条纪律在 cli 里已有先例：整列被挡下时连「本轮巡查时间区间」都不报。
        """
        f = self.settings.fields
        note = self._run(60, prev_count=12).outcomes[0].fields[f.failure_reason]
        for claim in ("已记进", "已写入", "已记录", f.surge_time):
            self.assertNotIn(claim, note, f"诊断里出现了对写入结果的断言：{claim}")

    def test_a_dropped_column_leaves_a_diagnosis_that_is_still_true(self):
        """把「表里没建这一列」这条路走完整：write_back 挡掉整列之后，
        真正落表的那份 fields 里不能剩下任何自相矛盾的话。"""
        f = self.settings.fields
        report = self._run(60, prev_count=12)
        known = {f.refresh_status, f.failure_reason, f.last_updated, f.queued,
                 f.comment_count, f.previous_comment_count, f.platform,
                 f.traffic_status, f.comment_digest, f.alive_confirmed,
                 f.consecutive_failures, f.pinned_status}
        dropped, written = set(), []

        class _Table:
            def batch_update(self, updates, errors=None):
                written.extend(updates)
                return len(updates)

            def search(self, *a, **k):
                raise AssertionError("重算标签不该在这条用例里发请求")

        with mock.patch.object(runner, "_reconcile_tags", lambda *a, **k: None):
            runner.write_back(_Table(), report, known_fields=known,
                              dropped_fields=dropped)
        self.assertIn(f.surge_time, dropped, "缺列没有被记进 dropped_fields")
        landed = written[0]["fields"]
        self.assertNotIn(f.surge_time, landed)
        self.assertIn("这一轮起量", landed[f.failure_reason])
        self.assertNotIn("已记进", landed[f.failure_reason])

    def test_an_ordinary_round_does_not_stamp(self):
        fields = self._run(44, prev_count=40).outcomes[0].fields
        self.assertNotIn(self.settings.fields.surge_time, fields)

    def test_the_first_ever_round_does_not_stamp(self):
        """「上次评论数」还空着的那一轮没有速率信息，不能盖戳
        （否则整张新入册的表会被盖上同一个日期）。"""
        fields = self._run(800, prev_count=None).outcomes[0].fields
        self.assertNotIn(self.settings.fields.surge_time, fields)

    def test_a_failed_round_does_not_stamp(self):
        """取不到内容的轮次对「涨没涨」零信息，一个字都不该写。"""
        row = xhs_row(prev_count=12)
        report = self.run_with([err(200, 1005, "上游炸了")] * 8, [row])
        self.assertNotIn(self.settings.fields.surge_time,
                         report.outcomes[0].fields)


class TestAliveConfirmed(RunnerTest):
    def test_ok_ticks_the_box(self):
        report = self.run_with(
            [sse(comment_page()), sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
            [xhs_row()],
        )
        self.assertIs(report.outcomes[0].fields[self.settings.fields.alive_confirmed], True)

    def test_confirmed_gone_unticks(self):
        row = xhs_row()
        row.consecutive_failures = 1
        report = self.run_with([err(200, 1003, "未找到对应内容")], [row])
        self.assertIs(report.outcomes[0].fields[self.settings.fields.alive_confirmed], False)

    def test_suspect_leaves_box_alone(self):
        report = self.run_with([err(200, 1003, "未找到对应内容")], [xhs_row()])
        self.assertNotIn(self.settings.fields.alive_confirmed, report.outcomes[0].fields)

    def test_likes_only_round_ticks_the_box(self):
        """有点赞没评论的活帖：非零互动数就是存活证据。之前只认评论数，
        这种行明明点赞/收藏都写进表了，存活勾却一直空着。"""
        report = self.run_with(
            [sse({"items": [], "comment_count": 0, "points": {"cost": 10, "balance": 1}}),
             sse({"like_count": 500, "collect_count": 0, "comment_count": 0,
                  "points": {"cost": 10, "balance": 1}})],
            [xhs_row()],
        )
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertIs(outcome.fields[self.settings.fields.alive_confirmed], True)

    def test_zero_engagement_round_still_ticks_the_box(self):
        """互动全为 0 但确实是「量到的」（不是 None）——本轮巡查成功本身
        就证明这篇内容还在，不需要互动数字非零才算存活。"""
        report = self.run_with(
            [sse({"items": [], "comment_count": 0, "points": {"cost": 10, "balance": 1}}),
             sse({"like_count": 0, "collect_count": 0, "comment_count": 0,
                  "points": {"cost": 10, "balance": 1}})],
            [xhs_row()],
        )
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertIs(outcome.fields[self.settings.fields.alive_confirmed], True)

    def test_ok_round_without_evidence_leaves_box_alone(self):
        """评论页空壳（comment_count 是 None，不是 0）+ detail 兜底也失败：
        这一轮「成功」但对存亡零信息（压根没量到任何数字）。
        勾上「已确认存活」等于替上游缺数作保——复选框必须原样不动。"""
        row = Row(record_id="d1",
                  link_cell="https://www.douyin.com/video/7123456789012345678",
                  publish_time_ms=int((NOW - timedelta(days=1)).timestamp() * 1000))
        calls = {"n": 0}

        def responder(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return sse({"items": [], "comment_count": None,
                            "points": {"cost": 10, "balance": 100}})
            return err(500, 1005, "服务暂时不可用，请稍后重试")

        report = self.run_with(responder, [row])
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertNotIn(self.settings.fields.alive_confirmed, outcome.fields)


class TestSoftDeadline(RunnerTest):
    """软截止的承诺是「没跑到的行**不写回**，留给下一轮」。

    写成「刷新失败」会顶掉最后更新时间（行要等满整个分层间隔才再被捞）、
    清掉排队勾（运营的手动请求被静默吞掉）、给失败计数 +1（为下一次
    非权威 GONE 一击定罪铺路）——断点续跑就全毁了。
    """

    def test_rows_past_deadline_are_not_written_back(self):
        # 负值 = 起跑线上截止就已过。0.0001 这种「快到期」在快机器上会让
        # 第一行赶在 100µs 内被派发出去，CI 上必挂——测试要的是确定性。
        self.settings.soft_deadline_seconds = -1
        rows = [xhs_row(f"rec{i}") for i in range(3)]
        row_with_history = rows[1]
        row_with_history.consecutive_failures = 1
        row_with_history.queued = True

        with mock.patch.object(transport, "post") as posted:
            report = runner.refresh(rows, "fake-key", self.settings, now=NOW)

        posted.assert_not_called()                       # 一个请求都没发，一分钱没花
        for outcome in report.outcomes:
            self.assertEqual(outcome.status, runner.STATUS_DEFERRED)
            self.assertEqual(outcome.fields, {})         # 不写回 = 不动任何列
        self.assertIn("留给下一轮", report.aborted_reason)
        self.assertFalse(report.fatal)                   # 正常分批，不是故障

    def test_deferred_rows_do_not_trip_the_breaker(self):
        self.settings.soft_deadline_seconds = -1
        rows = [xhs_row(f"rec{i}") for i in range(12)]
        with mock.patch.object(transport, "post"):
            report = runner.refresh(rows, "fake-key", self.settings, now=NOW)
        self.assertFalse(report.breaker_tripped)


class TestStrikeSemantics(RunnerTest):
    """「连续失败次数」是两击定罪的计数器，只有 GONE 观测才有资格累加。

    超时、5xx 这类失败对「内容在不在」没有证据力：计进去的话，
    一次网络抖动 + 一次非权威空壳嫌疑就能把活帖标成「已失效」。
    """

    def test_network_failure_does_not_touch_the_counter(self):
        blip = transport.Response(0, "", "网络错误：timed out")
        report = self.run_with([blip] * 3, [xhs_row()])
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_FAILED)
        self.assertNotIn(self.settings.fields.consecutive_failures, outcome.fields)

    def test_network_failure_does_not_erase_previous_gone_strike(self):
        """已经有一击 GONE 在案，中间隔一次网络故障：计数保持 1，不清零也不 +1。"""
        row = xhs_row()
        row.consecutive_failures = 1
        blip = transport.Response(0, "", "网络错误：timed out")
        report = self.run_with([blip] * 3, [row])
        self.assertNotIn(self.settings.fields.consecutive_failures,
                         report.outcomes[0].fields)

    def test_two_gone_strikes_still_convict_across_a_blip(self):
        """GONE → (网络故障，不计) → GONE：两次「取不到内容」的观测依然定罪。"""
        row = xhs_row()
        row.consecutive_failures = 1          # 上一轮的 GONE 一击
        report = self.run_with([err(200, 1003, "未找到对应内容")], [row])
        self.assertEqual(report.outcomes[0].status, runner.STATUS_GONE)


class TestRateLimitThenGone(RunnerTest):
    def test_definitive_death_after_rate_limit_retry_still_convicts(self):
        """限流退避重试拿到的结果必须走同一套分类。

        之前的写法在重试后直接 return，权威的 1008「内容已删除」会被
        降级成一条备注、行状态「正常」、计数清零——一次限流抖动就让
        该死的行漏判。
        """
        queue = [
            transport.Response(429, "application/json", json.dumps(
                {"code": 1429, "message": "请求过于频繁，请稍后重试。",
                 "retry_after_seconds": 0})),
            err(200, 1008, "当前作品已删除。"),
        ]
        with mock.patch.object(transport, "post", side_effect=lambda *a, **k: queue.pop(0)), \
             mock.patch("time.sleep"):
            report = runner.refresh([xhs_row()], "fake-key", self.settings, now=NOW)
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_GONE)
        self.assertIn("待确认", outcome.fields[self.settings.fields.traffic_status])
        self.assertNotIn("风控中", outcome.fields[self.settings.fields.traffic_status])


class TestUnknownCommentCount(RunnerTest):
    """comment_count 为 None 的「成功」轮：热度/风控标签必须保持原样。

    抖音评论接口的 total 是 integer|null，detail 兜底又恰好失败时，
    这一轮对热度没有获得任何新证据——merge 把「大爆」「风控中」摘掉，
    等于用一次上游缺数抹掉棘轮历史和一条在生效的告警。
    """

    def _douyin_row(self):
        return Row(record_id="d1",
                   link_cell="https://www.douyin.com/video/7123456789012345678",
                   publish_time_ms=int((NOW - timedelta(days=1)).timestamp() * 1000),
                   current_tags=["大爆", "风控中", "已复盘"])

    def test_null_count_with_failed_detail_keeps_tags(self):
        calls = {"n": 0}

        def responder(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return sse({"items": [], "comment_count": None,
                            "points": {"cost": 10, "balance": 100}})
            return err(500, 1005, "服务暂时不可用，请稍后重试")

        report = self.run_with(responder, [self._douyin_row()])
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_OK)
        # 标签无变化 → 字段根本不进 payload（保持原样的最强形式）
        self.assertNotIn(self.settings.fields.traffic_status, outcome.fields)
        self.assertIn("保持原样", outcome.fields[self.settings.fields.failure_reason])
        # 空壳轮也不该拿「暂无评论」覆盖上一轮的真实快照，或写置顶结论
        self.assertNotIn(self.settings.fields.comment_digest, outcome.fields)
        self.assertNotIn(self.settings.fields.pinned_status, outcome.fields)


def mixed_gone(counter={"n": 0}):
    """交替返回两个不同的失效错误码。

    小样本一致性熔断（ROB-010）看的是「是不是全都栽在同一个非权威码上」，
    所以凡是要测**比例**闸门的用例都必须让错误码有分歧，否则一致性闸门
    会先一步触发，测出来的就不是比例闸门了。
    """
    def responder(*args, **kwargs):
        counter["n"] += 1
        return (err(200, 1003, "未找到对应内容") if counter["n"] % 2
                else err(200, 1006, "内容当前不可读"))
    return responder


class TestNegativeColumns(RunnerTest):
    """负面词/竞品词判定：复用同一份第一页评论，不额外发任何请求。"""

    def _page(self, *contents, count=30):
        return sse({
            "items": [{"content": c, "like_count": 5, "is_pinned": False,
                       "is_author_comment": False, "ip_location": "上海",
                       "author": {"name": "路人"}} for c in contents],
            "comment_count": count, "top_level_comment_count": count,
            "points": {"cost": 10, "balance": 900},
        })

    def _detail(self):
        return sse({"like_count": 100, "collect_count": 20,
                    "points": {"cost": 10, "balance": 890}})

    def test_no_extra_request_is_made_for_the_new_columns(self):
        """多一列判定不该多花一分钱——调用计划必须和没配负面词时完全一样。"""
        from xhsearch.rows import plan_calls

        plain = xhs_row()
        with_negative = xhs_row()
        with_negative.negative_keywords = ["过敏", "竞品A"]
        self.assertEqual(len(plan_calls(plain, self.settings, NOW)),
                         len(plan_calls(with_negative, self.settings, NOW)))

        posts = {"n": 0}

        def responder(url, headers, body, timeout=30.0):
            posts["n"] += 1
            return [self._page("用了过敏"), self._detail()][min(posts["n"] - 1, 1)]

        self.run_with(responder, [with_negative],
                      negative_status_options=["有负面", "无负面"])
        self.assertEqual(posts["n"], 2, "评论 1 次 + detail 1 次，没有额外调用")

    def test_hit_writes_both_new_columns(self):
        row = xhs_row()
        row.negative_keywords = ["过敏", "竞品A"]
        posts = {"n": 0}

        def responder(url, headers, body, timeout=30.0):
            posts["n"] += 1
            return [self._page("好用，回购了", "用了过敏，客服还不理人"),
                    self._detail()][min(posts["n"] - 1, 1)]

        report = self.run_with(responder, [row],
                               negative_status_options=["有负面", "无负面"])
        fields = report.outcomes[0].fields
        f = self.settings.fields
        self.assertEqual(fields[f.negative_status], self.settings.negative_status.found)
        self.assertIn("命中「过敏」", fields[f.negative_digest])
        self.assertNotIn("回购", fields[f.negative_digest])

    def test_clean_row_says_so_instead_of_leaving_a_stale_digest(self):
        """上一轮的负面评论留在格子里，运营会以为负面还在——比不写更误导。"""
        row = xhs_row()
        row.negative_keywords = ["过敏"]
        report = self.run_with(
            [self._page("好用，回购了"), self._detail()], [row],
            negative_status_options=["有负面", "无负面"])
        fields = report.outcomes[0].fields
        f = self.settings.fields
        self.assertEqual(fields[f.negative_status], self.settings.negative_status.clean)
        self.assertEqual(fields[f.negative_digest], "（未命中）")

    def test_row_without_negative_words_touches_neither_column(self):
        report = self.run_with([self._page("用了过敏"), self._detail()], [xhs_row()])
        fields = report.outcomes[0].fields
        f = self.settings.fields
        self.assertNotIn(f.negative_status, fields)
        self.assertNotIn(f.negative_digest, fields)

    def test_missing_option_is_skipped_not_written(self):
        """表里还没建选项时安全跳过并提示，别让一个缺选项拖垮整行写回。"""
        row = xhs_row()
        row.negative_keywords = ["过敏"]
        report = self.run_with([self._page("用了过敏"), self._detail()], [row],
                               negative_status_options=[])
        fields = report.outcomes[0].fields
        f = self.settings.fields
        self.assertNotIn(f.negative_status, fields)
        self.assertIn("还没建选项", fields[f.failure_reason])
        # 快照列没有选项概念，照常写
        self.assertIn("命中「过敏」", fields[f.negative_digest])

    def test_failed_round_never_claims_clean(self):
        """取不到内容的行完全不碰负面列——不能拿失败当「无负面」的证据。"""
        row = xhs_row()
        row.negative_keywords = ["过敏"]
        report = self.run_with(lambda *a, **k: err(500, 1005, "服务暂时不可用"), [row])
        fields = report.outcomes[0].fields
        f = self.settings.fields
        self.assertEqual(report.outcomes[0].status, runner.STATUS_FAILED)
        self.assertNotIn(f.negative_status, fields)
        self.assertNotIn(f.negative_digest, fields)


class TestBreakerAccounting(RunnerTest):
    def _gone_rows(self, n):
        """第一次看的行（没有记过失败）。熔断只拦第一次，样本只算这种行。"""
        return [xhs_row(f"gone{i}") for i in range(n)]

    def _cooldown_rows(self, n):
        rows = []
        for i in range(n):
            row = xhs_row(f"cool{i}")
            row.last_updated_ms = int((NOW - timedelta(seconds=30)).timestamp() * 1000)
            rows.append(row)
        return rows

    def test_cooldown_rows_do_not_dilute_the_ratio(self):
        """分母只算真正打过上游的行。9 行全失效 + 3 行冷却 = 样本 9，
        不到 10 就不该熔断（旧算法会把冷却行混进分母凑够样本）。"""
        report = self.run_with(mixed_gone({"n": 0}),
                               self._gone_rows(9) + self._cooldown_rows(3))
        self.assertFalse(report.breaker_tripped)
        self.assertEqual(report.breaker_attempted, 9)

    def test_small_batch_all_failing_the_same_way_trips(self):
        """ROB-010：比例闸门要 10 行样本，queue 一批常常只有三五行。
        三行全部栽在同一个**非权威**码上 = 上游漂移的形态，必须熔断。"""
        report = self.run_with(lambda *a, **k: err(200, 1003, "未找到对应内容"),
                               self._gone_rows(3))
        self.assertTrue(report.breaker_tripped)
        for outcome in report.outcomes:
            self.assertEqual(outcome.status, runner.STATUS_FAILED)

    def test_small_batch_with_mixed_codes_does_not_trip(self):
        """错误码有分歧 = 更像内容各自出了各自的事，不是上游整体漂移。"""
        report = self.run_with(mixed_gone({"n": 0}), self._gone_rows(4))
        self.assertFalse(report.breaker_tripped)

    def test_definitive_death_is_never_blocked_by_the_small_sample_breaker(self):
        """一张只有三行、三条都**真被删了**的表必须能判「已失效」。
        权威死讯（1008，规范明写不要重试）不参与小样本一致性熔断。"""
        report = self.run_with(lambda *a, **k: err(200, 1008, "内容已删除"),
                               self._gone_rows(3))
        self.assertFalse(report.breaker_tripped)
        for outcome in report.outcomes:
            self.assertEqual(outcome.status, runner.STATUS_GONE)

    def test_small_batch_below_uniform_sample_stays_calm(self):
        report = self.run_with(lambda *a, **k: err(200, 1003, "未找到对应内容"),
                               self._gone_rows(2))
        self.assertFalse(report.breaker_tripped)

    def test_breaker_keeps_the_strike_and_the_diagnostics(self):
        report = self.run_with(lambda *a, **k: err(200, 1003, "未找到对应内容"),
                               self._gone_rows(12))
        self.assertTrue(report.breaker_tripped)
        for outcome in report.outcomes:
            # 计数**保留**：它就是「已经看过一次」的跨轮记忆，下一次取不到就定罪
            self.assertEqual(outcome.fields[self.settings.fields.consecutive_failures], 1)
            # 「已确认存活=False」是这轮 GONE 判定的产物，要撤销——
            # 留着它，熔断就只救了状态列，没救勾选框。
            self.assertNotIn(self.settings.fields.alive_confirmed, outcome.fields)
            reason = outcome.fields[self.settings.fields.failure_reason]
            self.assertIn("未找到对应内容", reason)     # 原始错误（含 request_id 线索）还在
            self.assertIn("疑似上游故障", reason)       # 熔断说明是追加的，不是覆盖
            self.assertIn("1 小时后自动复查", reason)   # 运营知道下一步是什么


class TestCrossRunBreaker(RunnerTest):
    """多表部署：单表可能只有三五行，永远凑不满熔断的最小样本——
    但上游故障是通道级的，跟行分在哪张表没关系，样本要全局算。"""

    def _gone_report(self, n, prefix, responder=None):
        rows = [xhs_row(f"{prefix}{i}") for i in range(n)]   # 第一次看的行
        # 默认让错误码有分歧：这一组测的是**比例**闸门跨表加总，
        # 不掺分歧的话小样本一致性闸门会先在单表里触发。
        return self.run_with(responder or mixed_gone({"n": 0}), rows)

    def test_small_tables_add_up_and_trip_together(self):
        r1 = self._gone_report(6, "a")
        r2 = self._gone_report(6, "b")
        self.assertFalse(r1.breaker_tripped)    # 单表 6 行不到样本线
        self.assertFalse(r2.breaker_tripped)
        self.assertTrue(runner.apply_cross_run_breaker([r1, r2], self.settings))
        for report in (r1, r2):
            self.assertTrue(report.breaker_tripped)
            self.assertEqual(report.breaker_scope, "cross", "日报那一句要说「几个项目一起取不到触发的」")
            for outcome in report.outcomes:
                self.assertEqual(outcome.status, runner.STATUS_FAILED)
                self.assertNotIn(self.settings.fields.traffic_status, outcome.fields)
                self.assertEqual(outcome.fields[self.settings.fields.consecutive_failures], 1)
                self.assertIn("疑似上游故障",
                              outcome.fields[self.settings.fields.failure_reason])

    def test_below_global_sample_stays_calm(self):
        r1 = self._gone_report(2, "a")
        r2 = self._gone_report(2, "b")
        self.assertFalse(runner.apply_cross_run_breaker([r1, r2], self.settings))
        self.assertEqual(r1.outcomes[0].status, runner.STATUS_OK)
        self.assertTrue(r1.outcomes[0].suspect)
        self.assertIn("疑似受限", r1.outcomes[0].fields[self.settings.fields.traffic_status])

    def test_second_looks_do_not_count_toward_the_global_sample(self):
        """跨表加总也只算第一次看的行：第二次的结论已经定了。"""
        rows = []
        for i in range(12):
            row = xhs_row(f"s{i}")
            row.consecutive_failures = 1
            rows.append(row)
        r1 = self.run_with(mixed_gone({"n": 0}), rows)
        r2 = self._gone_report(2, "b")
        self.assertFalse(runner.apply_cross_run_breaker([r1, r2], self.settings))
        for outcome in r1.outcomes:
            self.assertEqual(outcome.status, runner.STATUS_GONE)

    def test_already_tripped_table_is_not_voided_twice(self):
        """大表自己熔断过：全局熔断不能给它的诊断信息再追加一遍，
        但它的原始样本要照常计入全局比例，小表才能被一起救下。"""
        big = self._gone_report(12, "big")
        small = self._gone_report(3, "small")
        self.assertTrue(big.breaker_tripped)
        self.assertTrue(runner.apply_cross_run_breaker([big, small], self.settings))
        self.assertTrue(small.breaker_tripped)
        self.assertEqual((big.breaker_scope, small.breaker_scope), ("", "cross"),
                         "自己熔断的表按自己的样本说")
        reason = big.outcomes[0].fields[self.settings.fields.failure_reason]
        self.assertEqual(reason.count("疑似上游故障"), 1)


class TestSharedRunBudget(RunnerTest):
    """多表共享的运行预算：deadline 传绝对截止点（软截止是整次运行一份，
    不是每张表各一份），disabled 传共享集合（死讯跨表生效）。"""

    def test_external_deadline_defers_everything(self):
        with mock.patch.object(transport, "post") as posted:
            report = runner.refresh([xhs_row()], "fake-key", self.settings,
                                    now=NOW, deadline=time.monotonic() - 1)
        posted.assert_not_called()
        self.assertEqual(report.outcomes[0].status, runner.STATUS_DEFERRED)

    def test_shared_disabled_channel_prevents_any_spend(self):
        """上一张表已确认唯一的 Key 失效：这张表一个请求都不该发。"""
        with mock.patch.object(transport, "post") as posted:
            report = runner.refresh([xhs_row()], "fake-key", self.settings,
                                    now=NOW, disabled={"socialdatax"})
        posted.assert_not_called()
        self.assertTrue(report.fatal)
        self.assertIn("没有可用的数据通道", report.aborted_reason)
        # 这句会进面板「诊断信息」和告警带原话：和通道那一栏一样叫「钥匙」，不写英文 key。
        self.assertIn("钥匙没配", report.aborted_reason)
        self.assertNotIn("key", report.aborted_reason.lower())

    def test_disabled_set_is_shared_back_to_caller(self):
        """本表发现的死讯要落进调用方传入的集合，下一张表才看得见。"""
        shared: set[str] = set()
        self.run_with([err(401, 1401, "API Key 无效或已失效。")], [xhs_row()],
                      disabled=shared)
        self.assertIn("socialdatax", shared)


class TestBreakerLeavesAFootprint(RunnerTest):
    """熔断轮必须留下「已经看过一次」的痕迹，否则下一轮原样重刷。

    以前熔断行不推进「最近检查时间」也不清排队勾，承诺「宁可这一轮什么都不写」。
    结果是 cron 每 5 分钟把同一批 50 行重刷一遍、每遍再熔断，一天烧两百多块，
    没有任何东西让它停（2026-09「LNKT复查」）。现在：盖时间戳、记一次失败、
    排队勾保留；选行时按 breaker_recheck_hours 挡一段，到点复查，第二次仍取不到
    就判失效往下走。"""

    def _queued_rows(self, n):
        rows = []
        for i in range(n):
            row = xhs_row(f"q{i}")
            row.queued = True
            rows.append(row)
        return rows

    def test_tripped_rows_advance_time_and_record_a_strike_but_keep_the_queue_flag(self):
        report = self.run_with(lambda *a, **k: err(200, 1003, "未找到对应内容"),
                               self._queued_rows(12))
        self.assertTrue(report.breaker_tripped)
        f = self.settings.fields
        for outcome in report.outcomes:
            self.assertIn(f.last_updated, outcome.fields,
                          "熔断行要盖时间戳，否则首轮小闸和「从没刷过」下一轮又把它捞起来")
            self.assertEqual(outcome.fields[f.consecutive_failures], 1)
            self.assertNotIn(f.queued, outcome.fields,
                             "排队勾保留：运营的请求还没得到答案，等待期后自动再看一次")
            self.assertNotIn(f.traffic_status, outcome.fields)
            # 状态和诊断仍要写：运营得看得见发生了什么
            self.assertEqual(outcome.fields[f.refresh_status], runner.STATUS_FAILED)
            self.assertIn("疑似上游故障", outcome.fields[f.failure_reason])

    def test_the_second_look_after_a_breaker_round_settles_the_rows(self):
        """第二轮：上一轮被熔断记过失败的行再次取不到 → 判失效、清排队勾，
        往下走。这就是「最多两次」。"""
        rows = []
        for i in range(12):
            row = xhs_row(f"q{i}")
            row.queued = True
            row.consecutive_failures = 1
            row.refresh_status = runner.STATUS_FAILED
            row.last_updated_ms = int((NOW - timedelta(hours=2)).timestamp() * 1000)
            rows.append(row)
        report = self.run_with(lambda *a, **k: err(200, 1003, "未找到对应内容"), rows)
        self.assertFalse(report.breaker_tripped)
        f = self.settings.fields
        for outcome in report.outcomes:
            self.assertEqual(outcome.status, runner.STATUS_GONE)
            self.assertIs(outcome.fields[f.queued], False)
            self.assertIn("待确认", outcome.fields[f.traffic_status])
            self.assertNotIn("风控中", outcome.fields[f.traffic_status])

    def test_recovery_on_the_second_look_clears_the_strike(self):
        """上游真只是抖了一下：第二次取到了，计数清零，排队勾清掉，一切照常。"""
        row = xhs_row("q0")
        row.queued = True
        row.consecutive_failures = 1
        row.refresh_status = runner.STATUS_FAILED
        report = self.run_with(
            [sse(comment_page(count=150)),
             sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})], [row])
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertEqual(outcome.fields[self.settings.fields.consecutive_failures], 0)
        self.assertIs(outcome.fields[self.settings.fields.queued], False)

    def test_healthy_rows_in_the_same_batch_still_advance_time(self):
        """熔断只作废失效判定，同一批里正常完成的行照常落表。"""
        rows = self._queued_rows(11) + [xhs_row("ok1")]
        responses = {"n": 0}

        def responder(url, headers, body, timeout=30.0):
            responses["n"] += 1
            if responses["n"] <= 11:
                return err(200, 1003, "未找到对应内容")
            return sse(comment_page(count=150))

        report = self.run_with(responder, rows)
        self.assertTrue(report.breaker_tripped)
        healthy = [o for o in report.outcomes if o.record_id == "ok1"][0]
        self.assertEqual(healthy.status, runner.STATUS_OK)
        self.assertIn(self.settings.fields.last_updated, healthy.fields)


class TestRowLevelExceptionIsolation(RunnerTest):
    """ROB-003：一行抛出未预期的异常，不该让整表已经付过钱的结果一条都不写回。"""

    def test_one_exploding_row_does_not_take_down_the_batch(self):
        boom = xhs_row("boom")

        real_plan = runner.plan_calls

        def flaky_plan(row, settings, now=None):
            if row.record_id == "boom":
                raise RuntimeError("上游形状漂移导致的内部错误")
            return real_plan(row, settings, now)

        with mock.patch.object(runner, "plan_calls", side_effect=flaky_plan):
            report = self.run_with(
                lambda *a, **k: sse(comment_page(count=150)),
                [xhs_row("a"), boom, xhs_row("c")])

        by_id = {o.record_id: o for o in report.outcomes}
        self.assertEqual(len(report.outcomes), 3)
        self.assertEqual(by_id["a"].status, runner.STATUS_OK)
        self.assertEqual(by_id["c"].status, runner.STATUS_OK)
        self.assertEqual(by_id["boom"].status, runner.STATUS_FAILED)
        self.assertIn("RuntimeError", by_id["boom"].reason)


class TestPointsBalanceIsNotRaceDependent(RunnerTest):
    """ROB-012：余额随消费单调下降，最终该显示**最小**的那个，
    而不是「最后一个线程恰好写进去的那个」——一个会高报余额的资金监控
    比没有监控更危险。"""

    def test_lowest_balance_wins(self):
        balances = [1000, 980, 990]
        state = {"n": 0}

        def responder(url, headers, body, timeout=30.0):
            index = state["n"] % len(balances)
            state["n"] += 1
            return sse(comment_page(count=30, balance=balances[index]))

        self.settings.detail_within_days = 0     # 每行只发一个请求，balance 一一对应
        report = self.run_with(responder, [xhs_row(f"r{i}") for i in range(3)])
        self.assertEqual(report.points_balance, 980)


class TestRunBudget(RunnerTest):
    """SUP-001：预算是**发请求之前**预留的，不是事后统计。"""

    def test_row_limit_stops_dispatch_and_leaves_the_rest_untouched(self):
        self.settings.budget.max_records_per_run = 2
        posts = {"n": 0}

        def responder(url, headers, body, timeout=30.0):
            posts["n"] += 1
            return sse(comment_page(count=30))

        self.settings.detail_within_days = 0
        rows = [xhs_row(f"r{i}") for i in range(5)]
        report = self.run_with(responder, rows)
        done = [o for o in report.outcomes if o.status == runner.STATUS_OK]
        deferred = [o for o in report.outcomes if o.status == runner.STATUS_DEFERRED]
        self.assertEqual(len(done), 2)
        self.assertEqual(len(deferred), 3)
        self.assertEqual(posts["n"], 2, "超预算的行一个请求都不该发")
        # 顺延的行完全不写回：排队勾和最近检查时间都保持原样
        for outcome in deferred:
            self.assertEqual(outcome.fields, {})
        self.assertIn("行数上限", report.budget_stopped)

    def test_yuan_limit_is_reserved_before_spending(self):
        self.settings.detail_within_days = 0
        # SocialDataX 一次调用 ¥0.10，预算 ¥0.25 只够两行
        self.settings.budget.max_yuan_per_run = 0.25
        posts = {"n": 0}

        def responder(url, headers, body, timeout=30.0):
            posts["n"] += 1
            return sse(comment_page(count=30))

        report = self.run_with(responder, [xhs_row(f"r{i}") for i in range(5)])
        self.assertEqual(posts["n"], 2)
        self.assertIn("金额上限", report.budget_stopped)

    def test_reservation_uses_the_channel_that_will_actually_run(self):
        """主通道已被判死时，这一行**实际**走的是备胎，两家单价能差 14 倍。

        按被禁用的便宜通道预留，`MAX_YUAN_PER_RUN` 就不再是上限：
        抖音一行按 TikHub 预留 ¥0.0144、实际按 SocialDataX 花 ¥0.20，
        预算 ¥1 能放行十几倍的开销。
        """
        from xhsearch.rows import estimate_yuan

        row = Row(record_id="d1",
                  link_cell="https://www.douyin.com/video/7412345678901234567",
                  publish_time_ms=int((NOW - timedelta(days=1)).timestamp() * 1000))
        keys = {"tikhub": "t", "socialdatax": "s"}
        cheap = estimate_yuan([row], self.settings, NOW, keys=keys)
        after_tikhub_died = estimate_yuan([row], self.settings, NOW, keys=keys,
                                          disabled={"tikhub"})
        self.assertLess(cheap, after_tikhub_died)
        self.assertAlmostEqual(after_tikhub_died, 0.20, places=6)

    def test_reservation_is_pessimistic_so_the_cap_cannot_be_crossed(self):
        """预留时主通道健康、跑到一半它倒了 —— 这一行就走了贵十几倍的备胎。

        乐观预留下 settle() 是**事后**校正：等它反应过来，钱已经花出去，
        MAX_YUAN_PER_RUN 在这一行上已经被越过。所以预留必须按
        「这一行可能被收到的最多的钱」算：主通道收了钱却没给出能用的结果、
        再降到备胎，是两家都收（2026-11-15，见 tests/test_review_1115.py）。
        """
        from xhsearch.rows import estimate_yuan

        row = Row(record_id="d1",
                  link_cell="https://www.douyin.com/video/7412345678901234567",
                  publish_time_ms=int((NOW - timedelta(days=1)).timestamp() * 1000))
        keys = {"tikhub": "t", "socialdatax": "s"}
        optimistic = estimate_yuan([row], self.settings, NOW, keys=keys)
        pessimistic = estimate_yuan([row], self.settings, NOW, keys=keys, worst_case=True)
        self.assertAlmostEqual(optimistic, 0.0144, places=4)   # TikHub 两次
        self.assertAlmostEqual(pessimistic, 0.2144, places=4)  # 两次 ×（TikHub + SocialDataX）

        # 上限落在两者之间时，悲观预留必须把这一行拦下
        budget = runner.RunBudget(runner.Budget(max_yuan_per_run=0.10))
        self.assertFalse(budget.reserve(2, pessimistic))
        self.assertIn("金额上限", budget.stopped_reason)

    def test_optimistic_estimate_stays_the_default_for_human_facing_numbers(self):
        """报给人看的「预计花费」仍用乐观口径——按最贵的报会让每次估算虚高。"""
        from xhsearch.rows import estimate_yuan

        row = Row(record_id="d1",
                  link_cell="https://www.douyin.com/video/7412345678901234567",
                  publish_time_ms=int((NOW - timedelta(days=1)).timestamp() * 1000))
        keys = {"tikhub": "t", "socialdatax": "s"}
        self.assertLess(estimate_yuan([row], self.settings, NOW, keys=keys),
                        estimate_yuan([row], self.settings, NOW, keys=keys, worst_case=True))

    def test_transport_retries_are_counted_as_real_calls(self):
        """一个「计划中的调用」在传输层可能变成 3 个真实请求，降级还会再打
        另一家。按计划数记账会让 MAX_CALLS_PER_RUN 名不副实。"""
        budget = runner.RunBudget(runner.Budget(max_calls_per_run=100))
        self.assertTrue(budget.reserve(2, 0.0))
        self.assertEqual(budget.calls, 2)
        budget.settle(0.0, 0.0, 2, 6)      # 实际发了 6 个 HTTP 请求
        self.assertEqual(budget.calls, 6)

    def test_actual_spend_is_settled_back_into_the_budget(self):
        """跑到一半降级到更贵的那家（预留时它还健康）会超出预留额。
        不校正的话，后面的行是拿一个假的余量在放行。"""
        budget = runner.RunBudget(runner.Budget(max_yuan_per_run=1.0))
        self.assertTrue(budget.reserve(2, 0.02))
        self.assertAlmostEqual(budget.yuan, 0.02, places=6)
        budget.settle(0.02, 0.20, 2, 2)      # 实际按备胎的价花掉了
        self.assertAlmostEqual(budget.yuan, 0.20, places=6)

    def test_budget_is_shared_across_tables(self):
        """预算是整次运行的，不是每张表各领一份。"""
        self.settings.detail_within_days = 0
        budget = runner.RunBudget(runner.Budget(max_records_per_run=2))
        first = self.run_with(lambda *a, **k: sse(comment_page(count=30)),
                              [xhs_row("a1"), xhs_row("a2")], budget=budget)
        second = self.run_with(lambda *a, **k: sse(comment_page(count=30)),
                               [xhs_row("b1")], budget=budget)
        self.assertEqual(first.counts().get(runner.STATUS_OK), 2)
        self.assertEqual(second.outcomes[0].status, runner.STATUS_DEFERRED)


class TestGracefulStop(RunnerTest):
    """ROB-009：收到 SIGTERM 后停止派发新行，语义和软截止完全一致——
    没轮到的行一个字段都不写，下一轮自然重捞。"""

    def test_stop_event_defers_remaining_rows(self):
        import threading

        stop = threading.Event()
        stop.set()
        with mock.patch.object(transport, "post") as posted:
            report = runner.refresh([xhs_row()], "fake-key", self.settings,
                                    now=NOW, stop=stop)
        posted.assert_not_called()
        self.assertEqual(report.outcomes[0].status, runner.STATUS_DEFERRED)
        self.assertEqual(report.outcomes[0].fields, {})


class TestStructuredEventsSeeTheFinalStatus(RunnerTest):
    """事件必须在**所有**熔断定案之后才发。

    在行跑完时就发的话，一旦事后触发熔断，原本记成「已失效」的行会被
    改写成「刷新失败」再落表——看板和告警消费到的就是一个比表里更吓人的
    结论，而这恰恰发生在上游故障、最不该误报的时候。
    """

    def _gone_rows(self, n):
        return [xhs_row(f"g{i}") for i in range(n)]   # 第一次看的行，熔断会拦

    def test_events_report_the_post_breaker_status(self):
        report = self.run_with(lambda *a, **k: err(200, 1003, "未找到对应内容"),
                               self._gone_rows(12))
        self.assertTrue(report.breaker_tripped)

        events: list = []
        runner.emit_run_events(report, events.append, table="表A")
        rows = [e for e in events if e["event"] == runner.EVENT_ROW]
        self.assertEqual(len(rows), 12)
        for event in rows:
            self.assertEqual(event["status"], runner.STATUS_FAILED)
            self.assertTrue(event["breaker_tripped"])
            self.assertEqual(event["table"], "表A")

    def test_a_table_level_summary_is_emitted_alongside_the_rows(self):
        """面板要从容器日志里还原「这张表处理了多少行、花了多少、有没有熔断」，
        不该为此把几百条行级事件拉回来自己加总。"""
        report = self.run_with(lambda *a, **k: err(200, 1003, "未找到对应内容"),
                               self._gone_rows(12))
        events: list = []
        runner.emit_run_events(report, events.append, table="表A", mode="sweep")
        tables = [e for e in events if e["event"] == runner.EVENT_TABLE]
        self.assertEqual(len(tables), 1)
        summary = tables[0]
        self.assertEqual(summary["table"], "表A")
        self.assertEqual(summary["mode"], "sweep")
        self.assertEqual(summary["rows"], 12)
        self.assertTrue(summary["breaker_tripped"])
        self.assertEqual(summary["counts"], report.counts())
        self.assertAlmostEqual(summary["cost_yuan"], report.cost_yuan, places=6)

    def test_the_table_summary_comes_before_its_rows(self):
        """消费方按顺序读日志时，先看到「这张表开始报了」再看到逐行明细。"""
        report = self.run_with(lambda *a, **k: err(200, 1003, "未找到对应内容"),
                               self._gone_rows(12))
        events: list = []
        runner.emit_run_events(report, events.append, table="表A")
        self.assertEqual(events[0]["event"], runner.EVENT_TABLE)
        self.assertTrue(all(e["event"] == runner.EVENT_ROW for e in events[1:]))

    def test_emit_helper_swallows_a_broken_sink(self):
        def exploding(_event):
            raise RuntimeError("日志后端挂了")
        runner.emit(exploding, runner.EVENT_RUN_START, mode="sweep")   # 不抛即通过
        runner.emit(None, runner.EVENT_RUN_START, mode="sweep")        # sink 为 None 也行

    def test_a_broken_sink_never_breaks_the_run(self):
        report = self.run_with([sse(comment_page(count=150)),
                                sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
                               [xhs_row()])

        def exploding(_event):
            raise RuntimeError("日志后端挂了")

        runner.emit_run_events(report, exploding)   # 不抛异常即通过


class TestTagWriteBackIsOptimisticallyConcurrent(RunnerTest):
    """COR-002：读表和写回之间隔着几分钟的付费调用。运营在这几分钟里
    手工加的人工标签，绝不能被按旧快照算出来的整列值覆盖。"""

    class _FakeTable:
        def __init__(self, fresh_tags, field_name, fail=False):
            self.fresh_tags = fresh_tags
            self.field_name = field_name
            self.fail = fail
            self.updates = None

        def batch_get(self, record_ids):
            if self.fail:
                raise RuntimeError("重读失败")
            return [{"record_id": rid, "fields": {self.field_name: list(self.fresh_tags)}}
                    for rid in record_ids]

        def batch_update(self, updates, errors=None):
            self.updates = updates
            return len(updates)

    def _report_with_tags(self):
        return self.run_with(
            [sse(comment_page(count=150)),
             sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
            [xhs_row(tags=["已复盘"])])

    def test_tag_added_during_the_run_survives(self):
        f = self.settings.fields
        report = self._report_with_tags()
        self.assertIn("已复盘", report.outcomes[0].fields[f.traffic_status])
        # 运行期间运营又加了「客户已确认」
        table = self._FakeTable(["已复盘", "客户已确认"], f.traffic_status)
        runner.write_back(table, report)
        written = table.updates[0]["fields"][f.traffic_status]
        self.assertIn("已复盘", written)
        self.assertIn("客户已确认", written, "运行期间新增的人工标签被覆盖了")
        self.assertIn("大爆", written)          # 机器标签照常写

    def test_reread_failure_leaves_the_column_alone(self):
        """重读失败时宁可这一轮不打机器标签，也不能拿旧快照赌一把。"""
        f = self.settings.fields
        report = self._report_with_tags()
        table = self._FakeTable([], f.traffic_status, fail=True)
        runner.write_back(table, report)
        self.assertNotIn(f.traffic_status, table.updates[0]["fields"])
        # 其余列照常写，不受影响
        self.assertIn(f.refresh_status, table.updates[0]["fields"])


class TestOneMistypedColumnCannotKillTheTable(RunnerTest):
    """线上事故：一张表的某列类型建错，飞书回 1254063
    （MultiSelectFieldConvFail）。batch_update 全成功或全失败，于是
    4 行付了钱、0 行落表。写回前按类型筛一遍，坏列单独摘掉。"""

    class _FakeTable:
        def __init__(self):
            self.updates = None

        def batch_get(self, record_ids):
            return [{"record_id": rid, "fields": {}} for rid in record_ids]

        def batch_update(self, updates, errors=None):
            self.updates = updates
            return len(updates)

    def _report(self):
        # 这一组测的是写回时的类型错配处置，拿「置顶状态」当样本——
        # 要有这一列才测得了，所以把通道标成置顶值可信。
        with self.trusted_channel():
            return self.run_with(
                [sse(comment_page(count=150)),
                 sse({"like_count": 1, "points": {"cost": 10, "balance": 1}})],
                [xhs_row()])

    def _types(self, **overrides):
        """一张类型全对的表，再按需要把某几列改错。"""
        f = self.settings.fields
        types = {
            f.platform: 3, f.comment_count: 2, f.previous_comment_count: 2,
            f.pinned_status: 3, f.comment_status: 3, f.comment_digest: 1,
            f.negative_status: 3, f.negative_digest: 1,
            f.traffic_status: 4, f.refresh_status: 3, f.failure_reason: 1,
            f.last_updated: 5, f.alive_confirmed: 7, f.consecutive_failures: 2,
            f.queued: 7,
        }
        types.update(overrides)
        return types

    def test_all_columns_land_when_the_schema_is_right(self):
        f = self.settings.fields
        report = self._report()
        table = self._FakeTable()
        mistyped: set = set()
        runner.write_back(table, report, field_types=self._types(),
                          mistyped_fields=mistyped)
        self.assertEqual(mistyped, set(), f"类型全对却被摘掉了列：{mistyped}")
        self.assertIn(f.traffic_status, table.updates[0]["fields"])
        self.assertIn(f.comment_count, table.updates[0]["fields"])

    def test_multi_select_built_as_single_select_drops_only_that_column(self):
        """事故现场：「流量状态」建成了单选，机器写的是列表。"""
        f = self.settings.fields
        report = self._report()
        self.assertIsInstance(report.outcomes[0].fields[f.traffic_status], list)
        table = self._FakeTable()
        mistyped: set = set()
        runner.write_back(table, report, field_types=self._types(**{f.traffic_status: 3}),
                          mistyped_fields=mistyped)
        self.assertEqual(mistyped, {f.traffic_status})
        written = table.updates[0]["fields"]
        self.assertNotIn(f.traffic_status, written)
        # 付过钱的那些数字和状态照样落表——这才是这个改动的意义
        self.assertIn(f.comment_count, written)
        self.assertIn(f.refresh_status, written)
        self.assertIn(f.last_updated, written)

    def test_single_select_built_as_multi_select_drops_only_that_column(self):
        """反过来：单选列被建成多选，机器写的是字符串。

        这里拿「置顶状态」当样本；「评论状态」「负面状态」是同一个形状。
        """
        f = self.settings.fields
        report = self._report()
        self.assertIsInstance(report.outcomes[0].fields[f.pinned_status], str)
        table = self._FakeTable()
        mistyped: set = set()
        runner.write_back(table, report, field_types=self._types(**{f.pinned_status: 4}),
                          mistyped_fields=mistyped)
        self.assertEqual(mistyped, {f.pinned_status})
        self.assertIn(f.traffic_status, table.updates[0]["fields"])

    def test_read_only_column_is_never_written(self):
        """「最近检查时间」被建成系统的「最后更新时间」（1002）：机器写不进去。"""
        f = self.settings.fields
        report = self._report()
        table = self._FakeTable()
        mistyped: set = set()
        runner.write_back(table, report, field_types=self._types(**{f.last_updated: 1002}),
                          mistyped_fields=mistyped)
        self.assertEqual(mistyped, {f.last_updated})
        self.assertNotIn(f.last_updated, table.updates[0]["fields"])

    def test_a_row_with_nothing_writable_left_is_skipped_entirely(self):
        report = self._report()
        table = self._FakeTable()
        # 每一列的类型都判成不可写
        types = {k: 1002 for k in report.outcomes[0].fields}
        self.assertEqual(runner.write_back(table, report, field_types=types), 0)
        self.assertIsNone(table.updates)

    def test_no_field_types_keeps_the_old_behaviour(self):
        """None = 不过滤。老调用方（和测试）不受影响。"""
        f = self.settings.fields
        report = self._report()
        table = self._FakeTable()
        runner.write_back(table, report)
        self.assertIn(f.traffic_status, table.updates[0]["fields"])

    def test_doctor_and_the_write_gate_agree_on_every_written_column(self):
        """这道闸最危险的失败方式不是漏放，是**误伤**：在一张建对了的表上
        把一列判成类型不对，运营看到一段假警告、那一列还是落不下来。

        所以反过来钉：机器真的写出来的每一列，按 doctor 的期望类型建表时，
        必须全部过闸。列表取自真实 outcome，加新列不会漏掉。
        """
        import cli
        from xhsearch import feishu
        expected = {name: (allowed, label)
                    for name, allowed, label, _o, _n in cli._expected_schema(self.settings)}
        written: dict = {}
        for report in (self._report(),
                       self.run_with(lambda *a, **k: err(200, 1003, "未找到对应内容"),
                                     [xhs_row()])):
            for o in report.outcomes:
                written.update(o.fields)
        self.assertTrue(written)
        for name, value in written.items():
            with self.subTest(column=name):
                self.assertIn(name, expected,
                              f"机器在写「{name}」，doctor 的清单里却没有这一列")
                allowed, label = expected[name]
                self.assertTrue(
                    any(feishu.value_fits(code, value) for code in allowed),
                    f"doctor 说「{name}」该建成「{label}」，但机器写的值 "
                    f"{value!r} 过不了写回的类型闸——这一列会被永远摘掉，"
                    f"而 doctor 还说表是健康的")

    def test_columns_absent_from_the_meta_are_left_to_the_name_filter(self):
        """类型表里没有的列不归类型闸管——那是 known_fields 的活儿，
        两道闸各管各的，别互相顶替。"""
        f = self.settings.fields
        report = self._report()
        table = self._FakeTable()
        mistyped: set = set()
        runner.write_back(table, report, field_types={f.traffic_status: 4},
                          mistyped_fields=mistyped)
        self.assertEqual(mistyped, set())
        self.assertIn(f.comment_count, table.updates[0]["fields"])


if __name__ == "__main__":
    unittest.main()
