"""策略面板三端（首屏决策句、块①冒头小结、复制小结）与 /api/strategy 统一时效判定的单测（Task B）。

覆盖场景：
1. 整批成功（含评论数字未变）推进有效观测时钟，三端与 API 零误报；整批 400 失败仅推进尝试时间（遵守 D-214
   不重复触发付费巡查），三端与 API 同步限定结论并指明有效观测时长；整批未尝试（skip）同步提示未更新。
2. 混合批次（一半成功、一半失败）：只对有效子集下结论，明确列出被排除篇数、平台、字段与旧观测时长。
3. 跨日旧值日期展示与 8h / 24h / 72h 三档分层刷新周期时效阈值。
4. 首次巡查失败且无历史有效观测：记为未知（待核实），绝不显示或计为 0。
5. 单字段失败与按字段恢复：详情成功不能刷新失败的评论观测时钟；评论恢复但详情未恢复时，只解除评论陈旧警示、
   保留详情字段失败状态，待详情恢复后再全部解除。
6. 双平台（小红书 / 抖音）一正常一异常并存：正常平台照常判断，异常平台单独点名隔离。
7. 复制小结导出（textarea#copySummary）与页面可见文案逐句一致、无因果词、数字与中文量词留空、转义安全。
8. 与 Task C 表级分页残缺状态联动：首次无快照残缺表、保留上一份完整快照只读表、多表一好一坏及恢复后自动解除。
"""

import html
import json
import re
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest import mock

from xhsearch import panel, panel_view, protocol, rising, rising_view, runner, strategy, summary, transport
from xhsearch.config import Settings

from tests.test_failover import tikhub_err, tikhub_ok_comments, tikhub_ok_detail
from tests.test_strategy import F, NOW, NOW_MS, FrozenDatetime, build, dy, ms, rec, snap, visible_text, xhs
from tests.test_strategy_new_posts import ago

WARNING_RE = re.compile(
    r"数是旧的|数据陈旧|旧数|旧值|已过期|尚未更新|未更新|该查没查|先别算|待核实|"
    r"刷新失败|刷新没成功|未刷新|没刷到|未成功|没取到|暂不可用|暂时不可用|"
    r"无法判断|不能判断|不可判断|暂不判断|判不了|答不了|先别判断|别据此|暂停判断|"
    r"(?:观测|评论数|数据|上次成功).{0,12}(?:过旧|滞后|超时|过期|小时前|天前|不新鲜|未更新)"
)


def _douyin_ok_comments(total: int) -> transport.Response:
    body = {
        "code": 200,
        "data": {
            "total": total,
            "comments": [
                {
                    "cid": "c1",
                    "text": "好用的",
                    "digg_count": 2,
                    "ip_label": "浙江",
                    "reply_comment_total": 0,
                    "user": {"nickname": "路人甲", "uid": "u_passer"},
                }
            ],
        },
    }
    return transport.Response(200, "application/json", json.dumps(body), "th-dy-c")


def _douyin_ok_detail(total: int) -> transport.Response:
    body = {
        "code": 200,
        "data": {
            "aweme_detail": {
                "aweme_id": "7300000000000000001",
                "author_user_id": "u_author",
                "author": {"uid": "u_author", "sec_uid": "sec_author"},
                "statistics": {
                    "digg_count": 10,
                    "collect_count": 3,
                    "share_count": 1,
                    "comment_count": total,
                },
                "status": {"is_prohibited": False, "in_reviewing": False},
            }
        },
    }
    return transport.Response(200, "application/json", json.dumps(body), "th-dy-d")


def _xhs_empty_shell() -> transport.Response:
    body = {
        "code": 200,
        "data": {
            "data": {
                "user_id": "",
                "all_sort_strategies": [],
                "comments": [],
                "comment_count": 0,
            }
        },
    }
    return transport.Response(200, "application/json", json.dumps(body), "th-shell")


def _render_strategy(projects, settings=None, now=NOW):
    settings = settings or Settings()
    overview = summary.Overview(projects=list(projects), generated_at=now)
    view = lambda: (overview, "", now.timestamp())  # noqa: E731
    handler = panel.PanelHandler.__new__(panel.PanelHandler)
    handler.headers = {}
    handler.path = "/strategy"
    handler.log_message = lambda *a, **kw: None
    cfg = panel.PanelConfig(password="example-password", secret=b"x" * 32)
    handler.server = NS(
        deps=panel._Deps(
            cfg,
            NS(view=view, snapshot=view),
            settings=settings,
            render_page=panel_view.overview_page,
        )
    )
    handler._session_token = lambda: "fake-session"
    with mock.patch.object(panel, "datetime", FrozenDatetime):
        page = handler._strategy_page()
        api = handler._strategy_payload()
    header = visible_text(re.search(r"<p class=strat-decide>(.*?)</p>", page, re.S).group(1))
    rising_block = page[page.index("<h2 id=s-rising>"):page.index("<details class='fold strat-detail'>")]
    rising_says = [visible_text(m) for m in re.findall(r"<p class=pc-say>(.*?)</p>", rising_block, re.S)]
    copy_raw = re.search(r"<textarea id=copySummary[^>]*>(.*?)</textarea>", page, re.S).group(1)
    copy_text = html.unescape(copy_raw)
    return page, header, "\n".join(rising_says), copy_text, api


class TestUnifiedFreshnessSurfaces(unittest.TestCase):
    def test_unchanged_count_advances_observation_and_emits_no_false_warning(self):
        """评论刷新成功且数字未变（40 -> 40, 5 -> 5）：有效观测时钟推进到当前，三端和 API 均不误报警。"""
        for count, want_mode in ((40, rising.MODE_NEAR), (5, rising.MODE_NONE)):
            with self.subTest(count=count):
                settings = Settings()
                settings.max_concurrency = 1
                records = [
                    rec(f"rec{i}", xhs(i), days=2, comments=count, checked_hours=32,
                        **{F.count_observed_at: ago(32), F.refresh_status: "正常",
                           F.previous_comment_count: count, F.surge_time: None})
                    for i in range(1, 5)
                ]
                rows = [runner.row_from_record(r, settings, now=NOW) for r in records]
                with mock.patch.object(transport, "get", return_value=tikhub_ok_comments(count)), \
                        mock.patch("time.sleep"):
                    report = runner.refresh(rows, {"tikhub": "fake"}, settings, now=NOW, clock=lambda: NOW)
                for r, out in zip(records, report.outcomes):
                    r["fields"].update(out.fields)
                project = summary.build_snapshot(
                    label="DEMO_phase1", app_token="bascDEMO", table_id="tblDEMO",
                    records=records, settings=settings, now=NOW)
                _page, header, rising_text, copy_text, api = _render_strategy([project], settings)
                for surface in (header, rising_text, copy_text):
                    self.assertIsNone(WARNING_RE.search(surface), surface)
                self.assertTrue(api["freshness"]["fresh"])
                self.assertTrue(api["freshness"]["can_judge"])
                self.assertEqual(api["freshness"]["warnings"], [])
                self.assertEqual(api["rising"][0]["mode"], want_mode)
                self.assertTrue(all(p["observed_ms"] == NOW_MS and p["checked_ms"] == NOW_MS
                                    for p in api["new_posts"]))

    def test_all_failed_advances_attempt_only_and_withholds_conclusions_everywhere(self):
        """整批 400 失败：尝试时间推进（防故障期重复付费，D-214），观测时间停在 32 小时前，三端和 API 统一限定结论。"""
        for count in (40, 5):
            with self.subTest(count=count):
                settings = Settings()
                settings.max_concurrency = 1
                records = [
                    rec(f"rec{i}", xhs(i), days=2, comments=count, checked_hours=32,
                        **{F.count_observed_at: ago(32), F.refresh_status: "正常",
                           F.previous_comment_count: count, F.surge_time: None})
                    for i in range(1, 11)
                ]
                rows = [runner.row_from_record(r, settings, now=NOW) for r in records]
                with mock.patch.object(
                    transport, "get",
                    return_value=tikhub_err(400, "请求失败，请重试。本次请求不会被扣费。"),
                ), mock.patch("time.sleep"):
                    report = runner.refresh(rows, {"tikhub": "fake"}, settings, now=NOW, clock=lambda: NOW)
                for r, out in zip(records, report.outcomes):
                    r["fields"].update(out.fields)
                    after_row = runner.row_from_record(r, settings, now=NOW)
                    self.assertFalse(after_row.is_due(settings, now=NOW), "D-214：调度仍按尝试时间退避，不立即重复付费请求")

                project = summary.build_snapshot(
                    label="DEMO_phase1", app_token="bascDEMO", table_id="tblDEMO",
                    records=records, settings=settings, now=NOW)
                page, header, rising_text, copy_text, api = _render_strategy([project], settings)
                for surface in (header, rising_text, copy_text):
                    self.assertIn("10 篇小红书评论刷新失败", surface)
                    self.assertIn("以下为 32 小时前的数据", surface)
                    self.assertIn("暂不能判断", surface)
                    self.assertNotIn("10 篇离线不到 20 条", surface)
                    self.assertNotIn("10 篇快到线", surface)
                    self.assertNotIn("今天要你定的：没有。", surface)
                # 跨日旧值在明细表中带完整日期 12-07 06:00 并标明刷新失败。
                self.assertGreaterEqual(visible_text(page).count("12-07 06:00，刷新失败"), 10)
                self.assertEqual(len(api["new_posts"]), 10)
                self.assertFalse(api["freshness"]["fresh"])
                self.assertFalse(api["freshness"]["can_judge"])
                self.assertEqual(api["freshness"]["status"], "failed")
                self.assertEqual(api["freshness"]["valid_new_posts"], 0)
                self.assertEqual(api["freshness"]["excluded_new_posts"], 10)
                self.assertEqual(api["rising"][0]["mode"], rising.MODE_STALE)

    def test_mixed_batch_half_ok_half_failed_concludes_only_on_valid_subset(self):
        """一半成功、一半失败：只对 5 篇成功刷新的有效子集下结论，并明确列出排除的 5 篇及原因。"""
        settings = Settings()
        settings.max_concurrency = 1
        records = [
            rec(f"rec{i}", xhs(i), days=2, comments=40, checked_hours=32,
                **{F.count_observed_at: ago(32), F.refresh_status: "正常",
                   F.previous_comment_count: 40, F.surge_time: None})
            for i in range(1, 11)
        ]
        rows = [runner.row_from_record(r, settings, now=NOW) for r in records]
        calls = {"n": 0}

        def half_ok(*_a, **_kw):
            calls["n"] += 1
            if calls["n"] <= 5:
                return tikhub_ok_comments(40)
            return tikhub_err(400, "请求失败，请重试。本次请求不会被扣费。")

        with mock.patch.object(transport, "get", side_effect=half_ok), mock.patch("time.sleep"):
            report = runner.refresh(rows, {"tikhub": "fake"}, settings, now=NOW, clock=lambda: NOW)
        for r, out in zip(records, report.outcomes):
            r["fields"].update(out.fields)

        project = summary.build_snapshot(
            label="DEMO_phase1", app_token="bascDEMO", table_id="tblDEMO",
            records=records, settings=settings, now=NOW)
        _page, header, rising_text, copy_text, api = _render_strategy([project], settings)
        self.assertIn("5 篇离线不到 20 条", header)
        self.assertNotIn("10 篇离线不到 20 条", header)
        self.assertIn("另 5 篇小红书评论刷新失败（数据停在 32 小时前），未计入结论", header)
        self.assertIn("5 篇快到线", rising_text)
        self.assertNotIn("10 篇快到线", rising_text)
        self.assertIn("另 5 篇小红书评论刷新失败（数据停在 32 小时前），未计入结论", rising_text)
        self.assertIn("5 篇离线不到 20 条", copy_text)
        self.assertIn("另 5 篇小红书评论刷新失败（数据停在 32 小时前），未计入结论", copy_text)
        self.assertEqual(api["rising"][0]["near_count"], 5)
        self.assertEqual(api["freshness"]["valid_new_posts"], 5)
        self.assertEqual(api["freshness"]["excluded_new_posts"], 5)
        self.assertEqual(api["freshness"]["status"], "degraded")

        # 有效子集无冒头 / 快到线（5 条评论）而另 5 篇失败时：绝不下「没有」的整批结论。
        low_records = [
            rec(f"low{i}", xhs(20 + i), days=2, comments=5,
                checked_hours=0,
                **{F.count_observed_at: NOW_MS if i <= 5 else ago(32),
                   F.refresh_status: "正常" if i <= 5 else "刷新失败"})
            for i in range(1, 11)
        ]
        low_proj = summary.build_snapshot(
            label="DEMO_phase1", app_token="bascDEMO", table_id="tblDEMO",
            records=low_records, settings=settings, now=NOW)
        _p2, h2, r2, c2, api2 = _render_strategy([low_proj], settings)
        self.assertNotIn("今天要你定的：没有。", h2)
        self.assertIn("但这不是结论：5 篇小红书评论刷新失败（数据停在 32 小时前），未计入结论", h2)
        self.assertIn("已有效观测的帖里没有冒头的", r2)
        self.assertIn("另 5 篇小红书评论刷新失败（数据停在 32 小时前），暂不能对整批下结论", r2)
        self.assertIn("暂不能对整批下结论", c2)
        self.assertFalse(api2["freshness"]["fresh"])

    def test_first_failure_without_history_is_unknown_never_zero(self):
        """首次失败无历史有效观测：记为未知（待核实），评论数保持 None，绝不显示或计为 0。"""
        settings = Settings()
        settings.max_concurrency = 1
        records = [
            rec(f"new{i}", xhs(50 + i), days=0.5, comments=None, checked_hours=None,
                **{F.count_observed_at: None, F.refresh_status: "", F.previous_comment_count: None})
            for i in range(1, 4)
        ]
        rows = [runner.row_from_record(r, settings, now=NOW) for r in records]
        with mock.patch.object(
            transport, "get",
            return_value=tikhub_err(400, "请求失败，请重试。本次请求不会被扣费。"),
        ), mock.patch("time.sleep"):
            report = runner.refresh(rows, {"tikhub": "fake"}, settings, now=NOW, clock=lambda: NOW)
        for r, out in zip(records, report.outcomes):
            r["fields"].update(out.fields)

        project = summary.build_snapshot(
            label="DEMO_phase1", app_token="bascDEMO", table_id="tblDEMO",
            records=records, settings=settings, now=NOW)
        page, header, rising_text, copy_text, api = _render_strategy([project], settings)
        for surface in (header, rising_text, copy_text):
            self.assertIn("3 篇小红书评论刷新失败，尚无有效评论观测", surface)
            self.assertIn("暂不能判断", surface)
            self.assertNotIn("0 条评论", surface)
        new_table = page[page.index("<h2 id=s-new>"):page.index("</table>", page.index("<h2 id=s-new>"))]
        self.assertEqual(new_table.count("待核实</span><span class=bad>（评论刷新失败）</span>"), 3)
        self.assertNotIn("<span class=num>0</span>", new_table)
        self.assertEqual(api["freshness"]["unknown_rows"], 3)
        for post in api["new_posts"]:
            self.assertIsNone(post["comment_count"])
            self.assertIsNone(post["to_line"])
            self.assertEqual(post["count_status"], strategy.COUNT_UNKNOWN)

    def test_single_field_failures_and_partial_field_recovery(self):
        """单字段失败与恢复：
        1. 评论空壳失败但详情接口成功（SHELL_BUT_ALIVE）绝不推进评论有效观测时钟；
        2. 后续评论恢复但详情接口失败时，只清除评论陈旧警示，保留详情字段失败状态；
        3. 详情也恢复后，两个字段状态全部恢复。"""
        settings = Settings()
        settings.max_concurrency = 1
        settings.visibility_check = True
        records = [
            rec("rec1", xhs(1), days=1, comments=40, checked_hours=20,
                **{F.count_observed_at: ago(20), F.refresh_status: "正常",
                   F.previous_comment_count: 40, F.surge_time: None})
        ]

        # 第 1 轮：评论回空壳失败，详情成功（detail 报 comments_count=150）——绝不能用详情刷新评论观测时间或评论数。
        def detail_ok_comment_shell(url, *_a, **_kw):
            if "get_note_comments" in url:
                return _xhs_empty_shell()
            return tikhub_ok_detail()

        rows = [runner.row_from_record(r, settings, now=NOW) for r in records]
        with mock.patch.object(transport, "get", side_effect=detail_ok_comment_shell), \
                mock.patch("time.sleep"):
            rep1 = runner.refresh(rows, {"tikhub": "fake"}, settings, now=NOW, clock=lambda: NOW)
        self.assertIn("详情接口查得到这篇笔记", rep1.outcomes[0].fields[F.failure_reason])
        records[0]["fields"].update(rep1.outcomes[0].fields)
        self.assertEqual(records[0]["fields"][F.comment_count], 40)
        self.assertEqual(records[0]["fields"][F.count_observed_at], ago(20))
        self.assertEqual(records[0]["fields"][F.last_updated], NOW_MS)

        proj1 = summary.build_snapshot(
            label="DEMO_phase1", app_token="bascDEMO", table_id="tblDEMO",
            records=records, settings=settings, now=NOW)
        _p1, h1, r1, _c1, api1 = _render_strategy([proj1], settings)
        self.assertIn("1 篇小红书评论刷新失败，以下为 20 小时前的数据", h1)
        self.assertIn("1 篇小红书评论刷新失败，以下为 20 小时前的数据", r1)
        self.assertFalse(api1["freshness"]["fields"]["comments"]["fresh"])

        # 第 2 轮（10 分钟后手动复查）：评论恢复成功（仍是 40 条），但详情接口 500 失败 -> 只清评论警示，保留详情失败。
        later = NOW + timedelta(minutes=10)
        later_ms = ms(later)

        def comment_ok_detail_500(url, *_a, **_kw):
            if "get_note_comments" in url:
                return tikhub_ok_comments(40)
            return tikhub_err(500, "详情服务暂不可用")

        rows2 = [runner.row_from_record(r, settings, now=later) for r in records]
        with mock.patch.object(transport, "get", side_effect=comment_ok_detail_500), \
                mock.patch("time.sleep"):
            rep2 = runner.refresh(
                rows2, {"tikhub": "fake"}, settings, now=later, clock=lambda: later, forced=True
            )
        records[0]["fields"].update(rep2.outcomes[0].fields)
        self.assertEqual(records[0]["fields"][F.count_observed_at], later_ms)

        proj2 = summary.build_snapshot(
            label="DEMO_phase1", app_token="bascDEMO", table_id="tblDEMO",
            records=records, settings=settings, now=later)
        _p2, h2, r2, c2, api2 = _render_strategy([proj2], settings, now=later)
        for surface in (h2, r2, c2):
            self.assertIsNone(WARNING_RE.search(surface), surface)
        self.assertTrue(api2["freshness"]["fields"]["comments"]["fresh"])
        self.assertFalse(api2["freshness"]["fields"]["detail"]["fresh"])
        self.assertEqual(api2["freshness"]["fields"]["detail"]["failed_rows"], 1)
        self.assertEqual(api2["new_posts"][0]["detail_status"], "failed")

        # 第 3 轮：评论和详情全部成功 -> 详情字段状态一并恢复。
        final_t = later + timedelta(minutes=10)

        def both_ok(url, *_a, **_kw):
            if "get_note_comments" in url:
                return tikhub_ok_comments(40)
            return tikhub_ok_detail()

        rows3 = [runner.row_from_record(r, settings, now=final_t) for r in records]
        with mock.patch.object(transport, "get", side_effect=both_ok), mock.patch("time.sleep"):
            rep3 = runner.refresh(
                rows3, {"tikhub": "fake"}, settings, now=final_t, clock=lambda: final_t, forced=True
            )
        records[0]["fields"].update(rep3.outcomes[0].fields)
        proj3 = summary.build_snapshot(
            label="DEMO_phase1", app_token="bascDEMO", table_id="tblDEMO",
            records=records, settings=settings, now=final_t)
        _p3, _h3, _r3, _c3, api3 = _render_strategy([proj3], settings, now=final_t)
        self.assertTrue(api3["freshness"]["fields"]["comments"]["fresh"])
        self.assertTrue(api3["freshness"]["fields"]["detail"]["fresh"])
        self.assertEqual(api3["new_posts"][0]["detail_status"], "ok")

    def test_multi_platform_healthy_douyin_and_broken_xhs_isolated(self):
        """双平台并存：抖音正常刷新、小红书 400 失败时，只对抖音有效子集下结论，并单独点名小红书评论故障。"""
        settings = Settings()
        settings.max_concurrency = 1
        records = [
            rec("dy1", dy(1), days=1, comments=42, checked_hours=20,
                **{F.count_observed_at: ago(20), F.refresh_status: "正常", F.previous_comment_count: 42}),
            rec("dy2", dy(2), days=1, comments=44, checked_hours=20,
                **{F.count_observed_at: ago(20), F.refresh_status: "正常", F.previous_comment_count: 44}),
            rec("xhs1", xhs(1), days=1, comments=45, checked_hours=20,
                **{F.count_observed_at: ago(20), F.refresh_status: "正常", F.previous_comment_count: 45}),
            rec("xhs2", xhs(2), days=1, comments=46, checked_hours=20,
                **{F.count_observed_at: ago(20), F.refresh_status: "正常", F.previous_comment_count: 46}),
            rec("xhs3", xhs(3), days=1, comments=47, checked_hours=20,
                **{F.count_observed_at: ago(20), F.refresh_status: "正常", F.previous_comment_count: 47}),
        ]

        def route_by_platform(url, *_a, **_kw):
            if "douyin" in url and "fetch_video_comments" in url:
                return _douyin_ok_comments(43)
            if "douyin" in url:
                return _douyin_ok_detail(43)
            return tikhub_err(400, "小红书评论上游异常")

        rows = [runner.row_from_record(r, settings, now=NOW) for r in records]
        with mock.patch.object(transport, "get", side_effect=route_by_platform), \
                mock.patch("time.sleep"):
            report = runner.refresh(rows, {"tikhub": "fake"}, settings, now=NOW, clock=lambda: NOW)
        for r, out in zip(records, report.outcomes):
            r["fields"].update(out.fields)

        project = summary.build_snapshot(
            label="DEMO_phase1", app_token="bascDEMO", table_id="tblDEMO",
            records=records, settings=settings, now=NOW)
        _page, header, rising_text, copy_text, api = _render_strategy([project], settings)
        self.assertIn("2 篇离线不到 20 条", header)
        self.assertIn("另 3 篇小红书评论刷新失败（数据停在 20 小时前），未计入结论", header)
        self.assertNotIn("抖音评论刷新失败", header)
        self.assertIn("2 篇快到线", rising_text)
        self.assertIn("另 3 篇小红书评论刷新失败（数据停在 20 小时前），未计入结论", rising_text)
        self.assertIn("另 3 篇小红书评论刷新失败（数据停在 20 小时前），未计入结论", copy_text)
        self.assertEqual(api["freshness"]["platforms"]["douyin"],
                         {"total": 2, "valid": 2, "failed": 0, "stale": 0, "unknown": 0})
        self.assertEqual(api["freshness"]["platforms"]["xhs"],
                         {"total": 3, "valid": 0, "failed": 3, "stale": 0, "unknown": 0})

    def test_tier_specific_freshness_thresholds_across_8h_24h_72h(self):
        """按行分层周期（0-2d 8h、3-7d 24h、8-30d 72h）判观测时效：同为 15 小时前的有效观测，
        对 1 天帖（且期间已有非评论尝试推进 checked_ms）判陈旧，对 5 天帖（24h 档）和 10 天帖（72h 档）仍新鲜。"""
        cases = [
            # (days, obs_hours, checked_hours, want_status)
            (1, 6, 0, strategy.COUNT_FRESH),
            (1, 15, 0, strategy.COUNT_STALE),
            (5, 15, 0, strategy.COUNT_FRESH),
            (5, 26, 0, strategy.COUNT_STALE),
            (10, 30, 0, strategy.COUNT_FRESH),
            (10, 75, 0, strategy.COUNT_STALE),
        ]
        for days, obs_h, chk_h, want in cases:
            with self.subTest(days=days, obs_h=obs_h):
                project = snap([
                    rec("r1", xhs(1), days=days, comments=30, checked_hours=chk_h,
                        **{F.count_observed_at: ago(obs_h), F.refresh_status: "正常"})
                ])
                row = project.report_rows[0]
                got = strategy.comment_freshness(row, NOW_MS)
                self.assertEqual(got, want)

    def test_copy_summary_matches_visible_surfaces_and_escapes_html(self):
        """复制小结导出（copySummary）与首屏决策句、块①冒头小结逐句一致，且特殊字符只还原一次、无标签残留。"""
        project = summary.build_snapshot(
            label="DEMO&<甲>", app_token="bascDEMO", table_id="tblDEMO",
            records=[
                rec("r1", xhs(1), days=1, comments=40, checked_hours=0,
                    **{F.count_observed_at: ago(28), F.refresh_status: "刷新失败"})
            ],
            settings=Settings(), now=NOW)
        page, header, rising_text, copy_text, _api = _render_strategy([project])
        lines = copy_text.splitlines()
        self.assertEqual(lines[1], header)
        self.assertIn(f"DEMO&<甲>：{rising_text}", lines)
        self.assertNotIn("&amp;", copy_text)
        self.assertNotIn("<span", copy_text)
        self.assertNotIn("<b>DEMO&<甲>", page)

    def test_table_level_incomplete_and_retained_snapshot_from_task_c(self):
        """消费 Task C 表级分页残缺状态：
        1. 首次残缺无历史完整快照（incomplete=True, retained_snapshot=False）-> 按没读全阻断结论，不影响健康兄弟表；
        2. 保留上一份完整快照（incomplete=True, retained_snapshot=True, snapshot_at=...）-> 只读展示旧快照并标注未读全；
        3. 后续恢复完整分页 -> 自动解除全部限制与警示。"""
        healthy = snap([
            rec("h1", xhs(1), days=1, comments=5, checked_hours=1,
                **{F.count_observed_at: ago(1), F.refresh_status: "正常"})
        ], label="健康项目", table_id="tblOK")

        # 1) 无历史快照的分页残缺表（即使 error 为空、仅置 incomplete=True 也不得把残缺行当全量发布）
        truncated_first = snap([
            rec("t1", xhs(2), days=1, comments=40, checked_hours=1,
                **{F.count_observed_at: ago(1), F.refresh_status: "正常"})
        ], label="残缺项目", table_id="tblBAD")
        truncated_first.incomplete = True
        truncated_first.incomplete_reason = "分页缺少 page_token"
        truncated_first.retained_snapshot = False
        _p1, h1, r1, c1, api1 = _render_strategy([healthy, truncated_first])
        self.assertNotIn("今天要你定的：没有。", h1)
        self.assertIn("1 个项目这一趟没读全", h1)
        self.assertIn("这一趟没读全，答不了。", r1)
        self.assertIn("残缺项目：这一趟没读全，答不了。", c1)
        self.assertFalse(api1["freshness"]["fresh"])
        self.assertEqual(api1["freshness"]["incomplete_projects"], 1)
        by_label = {p["label"]: p for p in api1["projects"]}
        self.assertTrue(by_label["残缺项目"]["incomplete"])
        self.assertFalse(by_label["残缺项目"]["data_fresh"])
        self.assertTrue(by_label["健康项目"]["data_fresh"])

        # 2) 保留上一份完整快照的残缺表（retained_snapshot=True）
        retained = snap([
            rec("t1", xhs(2), days=1, comments=5, checked_hours=2,
                **{F.count_observed_at: ago(2), F.refresh_status: "正常"})
        ], label="保留快照项目", table_id="tblRET")
        retained.error = "第 2 页缺少 page_token"
        retained.incomplete = True
        retained.incomplete_reason = "第 2 页缺少 page_token"
        retained.retained_snapshot = True
        retained.snapshot_at = datetime.fromtimestamp((NOW_MS - 2 * 3_600_000) / 1000, tz=timezone.utc)
        page2, h2, r2, c2, api2 = _render_strategy([retained])
        self.assertNotIn("今天要你定的：没有。", h2)
        self.assertIn("1 个项目这一趟没读全", h2)
        self.assertIn("这一趟没读全，以下为上一份完整快照的数据，暂不能按最新全量下判断", r2)
        self.assertIn("这一趟没读全，以下为上一份完整快照的数据", c2)
        self.assertIn("暂按 12:00 的上一份完整快照显示", visible_text(page2))
        self.assertFalse(api2["freshness"]["fresh"])
        self.assertTrue(api2["projects"][0]["retained_snapshot"])

        # 3) 下一轮恢复完整分页 -> 自动解除全部限制与警示
        recovered = snap([
            rec("t1", xhs(2), days=1, comments=5, checked_hours=0,
                **{F.count_observed_at: NOW_MS, F.refresh_status: "正常"})
        ], label="保留快照项目", table_id="tblRET")
        recovered.incomplete = False
        recovered.retained_snapshot = False
        _p3, h3, r3, c3, api3 = _render_strategy([recovered])
        self.assertEqual(h3, "今天要你定的：没有。近 72 小时 1 篇新帖，没有在起量或离线不到 20 条的。")
        self.assertIsNone(WARNING_RE.search(r3), r3)
        self.assertIsNone(WARNING_RE.search(c3), c3)
        self.assertTrue(api3["freshness"]["fresh"])
        self.assertTrue(api3["freshness"]["can_judge"])

    def test_legacy_suspect_status_with_fresh_comment_observation_is_not_failed(self):
        """老表退回 巡查状态=疑似受限 时：若本轮评论页已读到（observed_ms == checked_ms == now），不误判为评论刷新失败；若评论观测未推进则判失败。"""
        # 1) 评论已在本轮成功观测（仅详情可见性存疑退回旧版 STATUS_SUSPECT）
        legacy_ok = snap([
            rec("s_ok", xhs(1), days=1, comments=42, checked_hours=0,
                **{F.count_observed_at: NOW_MS, F.refresh_status: "疑似受限", F.previous_comment_count: 35})
        ], label="老表项目", table_id="tblLEG")
        _p1, h1, r1, c1, api1 = _render_strategy([legacy_ok])
        self.assertIn("1 篇离线不到 20 条", h1)
        for surface in (h1, r1, c1):
            self.assertIsNone(WARNING_RE.search(surface), surface)
        self.assertEqual(api1["freshness"]["status"], "fresh")
        self.assertTrue(api1["freshness"]["fresh"])
        self.assertEqual(api1["new_posts"][0]["count_status"], "fresh")

        # 2) 对照：老表 STATUS_SUSPECT 且评论页本轮没读到（observed_ms 仍停在 20 小时前）-> 准确判为 failed
        legacy_fail = snap([
            rec("s_fail", xhs(2), days=1, comments=42, checked_hours=0,
                **{F.count_observed_at: ago(20), F.refresh_status: "疑似受限", F.previous_comment_count: 35})
        ], label="老表项目", table_id="tblLEG")
        _p2, h2, _r2, _c2, api2 = _render_strategy([legacy_fail])
        self.assertIn("评论刷新失败", h2)
        self.assertEqual(api2["freshness"]["status"], "failed")
        self.assertEqual(api2["new_posts"][0]["count_status"], "failed")


if __name__ == "__main__":
    unittest.main()
