"""详情接口说「这篇我这边看不到」、别人其实打得开：不打「风控中」（2026-12-14 运营报的误报）。

那天运营拿来 11 条监控面板报「风控中」的小红书帖：客服都打得开，没登录也能看。同一刻用真 Key
挨个调 TikHub 的两代详情：10 条 app_v2 回 `model_type: "error"` 占位「当前内容存在限制无法展示」
（互动数全是 0），web_v3 回 300031「当前笔记暂时无法浏览」；剩下 1 条两边都回了整篇笔记。公开的
对照帖 web_v3 照常 code 0。原来的代码把 app_v2 的占位一律当成「对外不可见」打风控中，把 web_v3
那句当成「链接里的 xsec_token 不认」，还接一句「主接口和网页接口都不行，截图发 owner」。

钉的几件事：

* 这两句都归 providers.RESTRICTED（UNKNOWN）：不打风控中、不算查不到（不进两击定罪），
  这一轮可见性算没查成（上一轮的疑似受限照旧保住），不换备胎、不记接口坏了；
* 诊断照原话说清楚是数据通道那边看不到、不代表别人打不开；
* 「Note is not available」（2026-09-14 实测的仅作者可见）照旧打风控中；
* web_v3 的 300031 只有「未传 xsec_token」那一句才是 token 的事；
* 行上已经挂着风控中的（以前凭这句打的），诊断提醒点开看一眼、打得开就摘（机器照旧不摘）；
* 运营怎么知道要看：面板待办出一条黄色的「数据通道看不到」（不打飞书标签），点过「已处理」
  通道一直看不到也不再冒出来；说明表和运营手册 §3.2 写了怎么判。
"""

from __future__ import annotations

import json
import unittest
from dataclasses import replace

from xhsearch import panel_view, providers, runner, summary, transport
from xhsearch.config import Settings
from xhsearch.protocol import Failure

from tests.test_failover import tikhub_err, tikhub_hidden_detail, tikhub_ok_detail, xhs_row
from tests.test_hidden_note import HiddenTest, tikhub_count_but_no_comments
from tests.test_visibility_check import (
    TIKHUB_XHS, VisibilityTest, suspect, tikhub_deleted_or_hidden_detail, tikhub_no_comments_yet,
    tikhub_one_author_comment,
)
from tests.test_web_detail import WebDetailTest, web_code, web_ok

APP_SAYS = "当前内容存在限制无法展示"
WEB_SAYS = "当前笔记暂时无法浏览"


def tikhub_restricted_detail() -> transport.Response:
    """app_v2 详情对「数据通道看不到、别人打得开」的帖（2026-12-14 实测形态，字段删减）。"""
    return transport.Response(200, "application/json", json.dumps({
        "code": 200, "data": {"code": 0, "success": True, "data": [{"note_list": [{
            "model_type": "error", "text": APP_SAYS, "countdown": 3,
            "in_censor": False, "liked_count": 0, "comments_count": 0, "collected_count": 0,
            "shared_count": 0, "time": 0}]}]},
    }, ensure_ascii=False), "th-restricted")


def web_restricted() -> transport.Response:
    return web_code(300031, WEB_SAYS)


def _app_parse(response):
    return providers.get_provider(providers.TIKHUB).parse(
        "xhs", "detail", response.status, response.content_type, response.body,
        response.request_id, "t-key")


def _web_parse(response):
    return providers.get_provider(providers.TIKHUB).parse(
        "xhs", providers.DETAIL_WEB, response.status, response.content_type, response.body,
        response.request_id, "t-key")


class TestWhatTheEndpointsSay(unittest.TestCase):
    def test_app_v2_restricted_placeholder_is_not_a_censor_mark(self):
        result = _app_parse(tikhub_restricted_detail())
        self.assertIs(result.kind, Failure.UNKNOWN)
        self.assertEqual(result.code, providers.RESTRICTED)
        self.assertFalse(result.definitive)
        self.assertIn(APP_SAYS, result.message)
        self.assertIn("不代表别人打不开", result.message)
        self.assertIn("不算风控证据", result.message)

    def test_the_author_only_placeholder_still_is(self):
        result = _app_parse(tikhub_hidden_detail())
        self.assertTrue(result.data["_censored"])
        self.assertIn("Note is not available", result.data["_censor_reason"])

    def test_web_temporarily_unavailable_is_restricted_not_a_token_problem(self):
        result = _web_parse(web_restricted())
        self.assertIs(result.kind, Failure.UNKNOWN)
        self.assertEqual(result.code, providers.RESTRICTED)
        self.assertIn(WEB_SAYS, result.message)
        self.assertNotIn("xsec_token", result.message)

    def test_web_missing_token_still_is_a_token_problem(self):
        self.assertEqual(_web_parse(web_code(300031, "未传 xsec_token")).code, "no_xsec_token")

    def test_restricted_is_neither_failover_nor_contract_breach(self):
        self.assertNotIn(Failure.UNKNOWN, providers.FAILOVER_KINDS)
        self.assertNotIn(providers.RESTRICTED, providers.CONTRACT_CODES)


class TestVisibilityCheck(VisibilityTest):
    def test_restricted_post_is_not_tagged_risk(self):
        """今天那 10 条：评论页照常、app_v2 回「存在限制」占位 → 不打风控中，整行照常。"""
        report = self.run_vis(tikhub_one_author_comment, tikhub_restricted_detail)
        [outcome] = report.outcomes
        t = self.settings.tags
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertFalse(outcome.suspect)
        self.assertNotIn(t.risk, self.tags(outcome))
        self.assertNotIn(t.suspect, self.tags(outcome))
        reason = self.reason(outcome)
        self.assertIn(APP_SAYS, reason)
        self.assertIn("不代表别人打不开", reason)
        self.assertIn("这一轮确认不了这篇对外还看不看得到", reason)
        self.assertNotIn("→ 风控中", reason)
        self.assertNotIn("截图发 owner", reason)
        # 排在诊断最前面：写回飞书截到 500 字，面板待办认的那句不能被挤掉。
        self.assertTrue(reason.startswith(f"详情接口只回「{APP_SAYS}」"), reason)
        self.assertEqual(outcome.fields.get(self.settings.fields.consecutive_failures, 0), 0)
        # HTTP 200 的占位照样扣钱，但不再换网页接口多花一次。
        self.assertAlmostEqual(report.cost_yuan, 2 * TIKHUB_XHS)

    def test_a_risk_tag_already_on_the_row_gets_a_nudge_not_removed(self):
        """以前凭这句打过风控中的行：机器不摘（只人摘），诊断说点开看一眼、打得开就摘。"""
        risk = self.settings.tags.risk
        row = replace(xhs_row(age_days=37), current_tags=[risk])
        report = self.run_vis(tikhub_one_author_comment, tikhub_restricted_detail, row=row)
        [outcome] = report.outcomes
        self.assertIn(risk, outcome.tag_plan.sticky)
        reason = self.reason(outcome)
        self.assertIn(f"打得开就把「{risk}」摘掉", reason)
        # 提醒紧跟着那句「看不到」（「上面这句」指的就是它）。
        first, second = reason.split("；")[:3:2]
        self.assertTrue(first.startswith("详情接口只回"), reason)
        self.assertTrue(second.startswith(f"行上挂着「{risk}」"), reason)

    def test_no_nudge_without_a_risk_tag(self):
        report = self.run_vis(tikhub_one_author_comment, tikhub_restricted_detail)
        self.assertNotIn("摘", self.reason(report.outcomes[0]))

    def test_a_suspect_row_stays_suspect(self):
        """上一轮查不到（疑似受限）、这一轮只说「存在限制」：证明不了别人打得开，也不是查不到，
        和 detail 没查成一样保住疑似受限，不往待确认推。"""
        report = self.run_vis(tikhub_no_comments_yet, tikhub_restricted_detail,
                              row=suspect(xhs_row(age_days=20)))
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        self.assertIn("疑似受限", self.tags(outcome))
        self.assertNotIn("待确认", self.tags(outcome))
        self.assertEqual(outcome.fields[self.settings.fields.consecutive_failures], 1)


class TestWebDetailSaysTheSame(WebDetailTest):
    def test_app_v2_400_then_web_temporarily_unavailable(self):
        """第一张截图那条：app_v2 回 400（故障）、web_v3 回「暂时无法浏览」→ 照这句说，
        不说 token 不认，也不说两个接口都坏了。"""
        report = self.run_three(comments=tikhub_one_author_comment,
                                detail=lambda: tikhub_err(400, "请求失败，请重试"),
                                web=web_restricted)
        [outcome] = report.outcomes
        self.assertEqual(self.paths(), ["comments", "detail", "web"])
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertFalse(outcome.suspect)
        self.assertNotIn(self.settings.tags.risk, self.tags(outcome))
        reason = self.reason(outcome)
        self.assertIn(WEB_SAYS, reason)
        self.assertIn("不代表别人打不开", reason)
        for wrong in ("xsec_token", "no_xsec_token", runner.BACKUP_HINT, "没查成（transport/"):
            self.assertNotIn(wrong, reason)
        self.assertAlmostEqual(report.cost_yuan, 2 * TIKHUB_XHS)   # 400 不扣费

    def test_web_visible_still_wins(self):
        report = self.run_three(comments=tikhub_one_author_comment,
                                detail=lambda: tikhub_err(400, "请求失败，请重试"), web=web_ok)
        self.assertNotIn("不代表别人打不开", self.reason(report.outcomes[0]))


class TestPanelTodo(VisibilityTest):
    """面板待办：「数据通道看不到」从哪来、什么时候收、长什么样。"""

    def reasons_for(self, row, fields):
        f = self.settings.fields
        return summary._todo_reasons(
            row, self.settings, refresh_status=fields.get(f.refresh_status, runner.STATUS_OK),
            negative_status="", stale=False, diagnosis=fields.get(f.failure_reason, ""))

    def test_a_restricted_round_puts_the_row_on_the_todo_list(self):
        row = xhs_row(age_days=37)
        [outcome] = self.run_vis(tikhub_one_author_comment, tikhub_restricted_detail, row=row).outcomes
        self.assertEqual(self.reasons_for(row, outcome.fields), [summary.CHANNEL_BLIND])

    def test_the_web_endpoint_saying_it_too(self):
        diagnosis = _web_parse(web_restricted()).message
        self.assertIn(providers.RESTRICTED_MARK, diagnosis)

    def test_a_visible_round_does_not(self):
        """通道又看得到了：诊断换了，这一条自己没了（点过的「已处理」由 trim_resolutions 划掉）。"""
        row = xhs_row(age_days=37)
        [outcome] = self.run_vis(tikhub_one_author_comment, tikhub_ok_detail, row=row).outcomes
        self.assertNotIn(providers.RESTRICTED_MARK, self.reason(outcome))
        self.assertEqual(self.reasons_for(row, outcome.fields), [])

    def test_read_from_the_diagnosis_whatever_the_status(self):
        """刷新失败的行 runner 也会接着写那句（STILL_BLIND）：照样出。巡查状态读成空的
        （原行重发、新帖还没查过）：诊断是旧帖的，不出。"""
        row = xhs_row(age_days=37)
        diagnosis = "评论接口超时；" + runner.STILL_BLIND
        reasons = summary._todo_reasons(row, self.settings, refresh_status=runner.STATUS_FAILED,
                                        negative_status="", stale=False, diagnosis=diagnosis)
        self.assertEqual(reasons, [runner.STATUS_FAILED, summary.CHANNEL_BLIND])
        self.assertEqual(summary._todo_reasons(row, self.settings, refresh_status="",
                                               negative_status="", stale=False, diagnosis=diagnosis), [])
        self.assertNotIn(summary.CHANNEL_BLIND, summary._todo_reasons(
            row, self.settings, refresh_status=runner.STATUS_OK, negative_status="", stale=False))

    def test_already_handled_stays_hidden_while_the_channel_still_cannot_see_it(self):
        """每一轮原样再说一遍不是新发现：点过「已处理」，刷了也不再冒出来；冒出别的问题照样显示。"""
        sticky = summary.sticky_reasons(Settings())
        seen = 1_796_000_000_000
        entry = {"reasons": [summary.CHANNEL_BLIND], "seen": seen, "at": seen + 1000}

        def todo(reasons):
            return summary.TodoRow(record_id="r", project="A", record_url="", link_cell="",
                                   table_id="t", reasons=list(reasons), checked_at_ms=seen + 3_600_000)

        self.assertTrue(summary.still_resolved(todo([summary.CHANNEL_BLIND]), entry, sticky))
        self.assertFalse(summary.still_resolved(todo([summary.CHANNEL_BLIND, "有负面"]), entry, sticky))

    def test_sorted_after_throttled_before_stuck(self):
        rank = summary._REASON_RANK
        self.assertLess(rank["疑似限流"], rank[summary.CHANNEL_BLIND])
        self.assertLess(rank[summary.CHANNEL_BLIND], rank["卡住了"])

    def test_the_panel_shows_it_yellow_with_steps(self):
        blind = summary.CHANNEL_BLIND
        self.assertEqual(panel_view._REASON_CLASS[blind], "a")
        self.assertIn(f'"{blind}"', panel_view._SCRIPT[panel_view._SCRIPT.index("function reasonClass"):][:200])
        self.assertIn(blind, panel_view._REASON_PICKS)
        title = panel_view.reason_title(blind)
        self.assertTrue(title.startswith("监控投流："), title)
        for step in ("没登录的浏览器", "打得开就不是风控", "在飞书摘掉", "手动打「风控中」"):
            self.assertIn(step, title)
        self.assertTrue(title.endswith("做完：点「已处理」；通道又看得到了自己收起"), title)


class TestBlindUntilAnswered(VisibilityTest):
    """点过「已处理」的那一条，中间一轮没查成不能消（2026-12-14 Codex 复核）：上一轮是「数据通道看不到」、
    这一轮可见性没回答（详情接口出错、整行刷新失败、熔断作废），runner 照上一轮接着写；
    详情接口真回答了（看得到 / 查不到）才消。"""

    def blind(self, row=None):
        row = row or xhs_row(age_days=37)
        return replace(row, channel_blind_before=True)

    def reasons_for(self, row, outcome):
        f = self.settings.fields
        return summary._todo_reasons(
            row, self.settings, refresh_status=outcome.fields.get(f.refresh_status, runner.STATUS_OK),
            negative_status="", stale=False, diagnosis=outcome.fields.get(f.failure_reason, ""))

    def test_detail_error_keeps_it(self):
        row = self.blind()
        [outcome] = self.run_vis(tikhub_one_author_comment,
                                 lambda: tikhub_err(400, "请求失败，请重试"), row=row).outcomes
        reason = self.reason(outcome)
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(reason.startswith(runner.STILL_BLIND), reason)
        self.assertIn("没查成（transport/", reason)
        self.assertNotIn(self.settings.tags.risk, self.tags(outcome))
        self.assertEqual(self.reasons_for(row, outcome), [summary.CHANNEL_BLIND])

    def test_a_failed_refresh_keeps_it_after_the_failure(self):
        row = self.blind()
        [outcome] = self.run_vis(lambda: tikhub_err(500, "服务器开小差" * 200),
                                 lambda: self.fail("评论页没取到，不该查 detail"), row=row).outcomes
        reason = self.reason(outcome)
        self.assertEqual(outcome.status, runner.STATUS_FAILED)
        self.assertFalse(reason.startswith(runner.STILL_BLIND), "失败原因排前面，面板摘要看的是它")
        self.assertTrue(reason.endswith(runner.STILL_BLIND), reason)
        self.assertLessEqual(len(reason), runner.DIAGNOSIS_LIMIT)
        self.assertEqual(self.reasons_for(row, outcome), [runner.STATUS_FAILED, summary.CHANNEL_BLIND])

    def test_a_visible_answer_clears_it(self):
        row = self.blind()
        [outcome] = self.run_vis(tikhub_one_author_comment, tikhub_ok_detail, row=row).outcomes
        self.assertNotIn(providers.RESTRICTED_MARK, self.reason(outcome))
        self.assertEqual(self.reasons_for(row, outcome), [])

    def test_a_not_found_answer_clears_it(self):
        """查不到也是回答：走疑似受限那一条，不再说看不到。"""
        row = self.blind()
        [outcome] = self.run_vis(tikhub_one_author_comment, tikhub_deleted_or_hidden_detail,
                                 row=row).outcomes
        self.assertNotIn(providers.RESTRICTED_MARK, self.reason(outcome))
        self.assertNotIn(summary.CHANNEL_BLIND, self.reasons_for(row, outcome))

    def test_restricted_again_says_it_once(self):
        row = self.blind()
        [outcome] = self.run_vis(tikhub_one_author_comment, tikhub_restricted_detail, row=row).outcomes
        reason = self.reason(outcome)
        self.assertEqual(reason.count(providers.RESTRICTED_MARK), 1, reason)
        self.assertNotIn(runner.STILL_BLIND, reason)

    def test_a_reposted_row_does_not_inherit_it(self):
        row = replace(self.blind(), old_post_measured=True)
        self.assertFalse(runner._still_blind(row))

    def test_the_marker_survives_a_full_diagnosis(self):
        self.assertEqual(runner._keep_blind_note(""), runner.STILL_BLIND)
        long = runner._keep_blind_note("长" * 600)
        self.assertEqual(len(long), runner.DIAGNOSIS_LIMIT)
        self.assertTrue(long.endswith(runner.STILL_BLIND))
        said = "详情接口只回「x」" + providers.RESTRICTED_TAIL
        self.assertEqual(runner._keep_blind_note(said), said)

    def test_a_voided_not_found_keeps_it(self):
        """熔断把整批的失效判定作废：等于这一轮可见性没回答，照上一轮接着说。"""
        f = self.settings.fields

        def gone(blind):
            outcome = runner.Outcome("rec1", runner.STATUS_GONE, {f.failure_reason: "评论接口回了空壳"},
                                     platform="xhs")
            outcome.blind_before = blind
            return outcome

        report = runner.RunReport(outcomes=[gone(True), gone(False)])
        runner._void_gone_writes(report, self.settings, 2, 2)
        blind, other = (o.fields[f.failure_reason] for o in report.outcomes)
        self.assertEqual(report.outcomes[0].status, runner.STATUS_FAILED)
        self.assertTrue(blind.endswith(runner.STILL_BLIND), blind)
        self.assertNotIn(providers.RESTRICTED_MARK, other)

    def test_the_cron_reads_the_diagnosis_column(self):
        f = self.settings.fields
        record = {"record_id": "rec1", "fields": {f.failure_reason: "x；" + runner.STILL_BLIND}}
        self.assertTrue(runner.row_from_record(record, self.settings).channel_blind_before)
        self.assertFalse(runner.row_from_record({"record_id": "rec1", "fields": {}},
                                                self.settings).channel_blind_before)

    def test_load_rows_asks_for_the_column_only_when_the_table_has_it(self):
        f = self.settings.fields
        asked = []

        class Table:
            def search(self, fields, filter_spec=None, max_records=None):
                asked.append(list(fields))
                return []

        runner.load_rows(Table(), self.settings, known_fields=set(f.must_read()) | {f.failure_reason})
        runner.load_rows(Table(), self.settings, known_fields=set(f.must_read()))
        self.assertEqual(len(asked), 2, asked)
        self.assertIn(f.failure_reason, asked[0])
        self.assertNotIn(f.failure_reason, asked[1])


class TestHiddenCommentsPath(HiddenTest):
    def test_count_but_no_comments_with_restricted_detail(self):
        """「有数没条」补查那一次（可见性检查关着）也一样：不打风控中，照原话说。"""
        report = self.run_hidden(tikhub_restricted_detail)
        [outcome] = report.outcomes
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertNotIn(self.settings.tags.risk, self.tags(outcome))
        self.assertIn(APP_SAYS, outcome.fields[self.settings.fields.failure_reason])

    def test_the_old_placeholder_still_tags_risk(self):
        report = self.run_hidden(tikhub_hidden_detail, comments=tikhub_count_but_no_comments)
        self.assertIn(self.settings.tags.risk, self.tags(report.outcomes[0]))


if __name__ == "__main__":
    unittest.main()
