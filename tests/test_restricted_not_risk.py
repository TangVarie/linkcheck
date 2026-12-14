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
* 行上已经挂着风控中的（以前凭这句打的），诊断提醒点开看一眼、打得开就摘（机器照旧不摘）。
"""

from __future__ import annotations

import json
import unittest
from dataclasses import replace

from xhsearch import providers, runner, transport
from xhsearch.protocol import Failure

from tests.test_failover import tikhub_err, tikhub_hidden_detail, xhs_row
from tests.test_hidden_note import HiddenTest, tikhub_count_but_no_comments
from tests.test_visibility_check import (
    TIKHUB_XHS, VisibilityTest, suspect, tikhub_no_comments_yet, tikhub_one_author_comment,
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
        self.assertIn(f"打得开就把「{risk}」摘掉", self.reason(outcome))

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
