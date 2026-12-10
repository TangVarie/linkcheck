"""小红书评论页「报有 N 条、一条都不给」时，补查一次 detail 看笔记对外还在不在
（runner._check_visibility，Settings.hidden_comments_detail）。查不到笔记走两击定罪
（runner._unreachable_outcome），detail 回占位（上游审核标记）才打风控中。

2026-12-08 BJS 那一条：电脑、手机都打不开，TikHub 评论接口回「评论数 1、作者和
排序策略都在、列表是空的」——不是空壳，巡查写「正常」。对外不可见只有 detail 看得出。
"""

from __future__ import annotations

import json
import unittest
from dataclasses import replace

from xhsearch import analyze, rows, runner, transport

from tests.test_failover import (
    FailoverTest, sdx_err, tikhub_dead_detail, tikhub_err, tikhub_hidden_detail,
    tikhub_ok_comments, tikhub_ok_detail, xhs_row, NOW,
)

TIKHUB_ONLY = {"tikhub": "t-key"}
TIKHUB_XHS = 0.01 * 7.2


def tikhub_count_but_no_comments(count=1) -> transport.Response:
    """评论接口说「共 N 条」、列表是空的，笔记本身在（作者、排序策略都有）。"""
    return transport.Response(200, "application/json", json.dumps({
        "code": 200, "request_id": "th-1", "data": {"code": 0, "success": True, "data": {
            "comments": [], "comment_count": count, "comment_count_l1": count,
            "all_sort_strategies": [{"type": "default"}], "user_id": "u9"}}}), "th-1")


class HiddenTest(FailoverTest):
    def setUp(self):
        super().setUp()
        # 出厂默认：小红书不调 detail，补查那一次是额外发的。
        self.settings.detail_within_days = 0

    def run_hidden(self, detail, *, row=None, rows_=None, comments=tikhub_count_but_no_comments,
                   **kwargs):
        return self.run_with(
            on_get=self.by_path(comments=comments, detail=detail),
            on_post=lambda i: self.fail("不该降级到备胎"),
            rows=rows_ or [row or xhs_row(age_days=37)], keys=TIKHUB_ONLY, **kwargs)

    def paths(self):
        return ["comments" if "get_note_comments" in url else "detail"
                for url in self.get_calls]

    def tags(self, outcome):
        return set(outcome.tag_plan.computed) if outcome.tag_plan else set()


class TestWhatDetailSays(HiddenTest):
    def test_a_placeholder_brings_back_the_risk_tag(self):
        """detail 只回「Note is not available」：对外不可见 → 风控中，巡查状态照旧。"""
        report = self.run_hidden(tikhub_hidden_detail)
        [outcome] = report.outcomes
        f = self.settings.fields
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertIn(self.settings.tags.risk, self.tags(outcome))
        reason = outcome.fields[f.failure_reason]
        self.assertIn("Note is not available", reason)
        self.assertIn("→ 风控中，请人工确认", reason)
        self.assertEqual(outcome.fields.get(f.consecutive_failures, 0), 0)
        self.assertAlmostEqual(report.cost_yuan, 2 * TIKHUB_XHS)

    def test_no_note_at_all_is_a_first_strike_not_risk(self):
        """detail 查不到笔记（data 为 []）：评论页不是空壳，detail 分不清删了还是藏了。
        运营定：不打「风控中」（那是人工的），走两击定罪——第一次巡查状态保持「正常」、
        流量状态打「疑似受限」、记一次失败，诊断第一句就是这件事。熔断不拦、也不算嫌疑。"""
        report = self.run_hidden(tikhub_dead_detail)
        [outcome] = report.outcomes
        f = self.settings.fields
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        self.assertIn(self.settings.tags.suspect, self.tags(outcome))
        self.assertNotIn(self.settings.tags.risk, self.tags(outcome))
        self.assertNotIn(self.settings.tags.link_dead, self.tags(outcome))
        self.assertTrue(outcome.fields[f.failure_reason].startswith(
            "⚠ 评论接口报 1 条评论却一条都不给，详情接口也查不到这篇笔记"))
        self.assertEqual(outcome.fields[f.consecutive_failures], 1)
        self.assertFalse(report.breaker_tripped)
        self.assertEqual(report.breaker_gone, 0)

    def test_a_visible_note_says_so(self):
        report = self.run_hidden(tikhub_ok_detail)
        [outcome] = report.outcomes
        reason = outcome.fields[self.settings.fields.failure_reason]
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertNotIn(self.settings.tags.risk, self.tags(outcome))
        self.assertIn("详情接口查得到笔记本体，笔记对外可见", reason)
        self.assertIn("接口报评论数 1，但评论区一条都看不到", reason)
        # 实时评论数仍按别人看得到的记：detail 报的 150 不回填。
        self.assertEqual(outcome.fields[self.settings.fields.comment_count], 0)

    def test_a_check_that_did_not_go_through_changes_nothing(self):
        report = self.run_hidden(lambda: tikhub_err(429, "请求过于频繁"))
        [outcome] = report.outcomes
        reason = outcome.fields[self.settings.fields.failure_reason]
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertNotIn(self.settings.tags.risk, self.tags(outcome))
        self.assertIn("没查成（rate_limit/", reason)
        self.assertIn("下一轮再查", reason)


    def test_a_bare_404_is_not_taken_as_a_missing_note(self):
        report = self.run_hidden(lambda: tikhub_err(404, "Not Found"))
        [outcome] = report.outcomes
        self.assertNotIn(self.settings.tags.risk, self.tags(outcome))
        self.assertIn("没查成（gone/", outcome.fields[self.settings.fields.failure_reason])

    def test_the_backup_channel_can_answer_the_check(self):
        """TikHub 的 detail 这一次挂了、备用通道开着：SocialDataX 说不存在或不可见（1003）
        也是可见性的证据。"""
        report = self.run_with(
            on_get=self.by_path(comments=tikhub_count_but_no_comments,
                                detail=lambda: tikhub_err(503, "上游繁忙")),
            on_post=lambda i: sdx_err(200, 1003, "未找到对应内容"),
            rows=[xhs_row(age_days=37)], keys={"tikhub": "t-key", "socialdatax": "s-key"})
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        self.assertIn(self.settings.tags.suspect, self.tags(outcome))
        self.assertNotIn(self.settings.tags.risk, self.tags(outcome))
        self.assertIn("详情接口也查不到这篇笔记", outcome.fields[self.settings.fields.failure_reason])


class TestOnlyWhenItCanTellSomething(HiddenTest):
    def test_a_row_already_flagged_is_checked_too(self):
        """不看行上的标签：恢复可见时诊断里会说一句，运营知道可以摘了。"""
        row = replace(xhs_row(age_days=37), current_tags=[self.settings.tags.risk])
        report = self.run_hidden(tikhub_ok_detail, row=row)
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertIn("笔记对外可见",
                      report.outcomes[0].fields[self.settings.fields.failure_reason])

    def test_every_row_of_a_shared_post_gets_the_verdict(self):
        """Codex 复现：同一篇登记了两行、取数的那一行已经挂着风控中，没标的那一行
        照抄结果时不能漏掉。"""
        first = replace(xhs_row("a", age_days=37), current_tags=[self.settings.tags.risk])
        second = replace(xhs_row("b", age_days=37), link_cell=first.link_cell)
        report = self.run_hidden(tikhub_hidden_detail, rows_=[first, second])
        self.assertEqual(self.paths(), ["comments", "detail"])
        for outcome in report.outcomes:
            self.assertIn(self.settings.tags.risk, self.tags(outcome))

    def test_a_row_whose_risk_tag_was_removed_is_checked_again(self):
        """运营把风控中摘了（以为是人工标错的）：下一轮照查，机器的结论会回来。"""
        row = replace(xhs_row(age_days=37), current_tags=[self.settings.tags.flop])
        report = self.run_hidden(tikhub_hidden_detail, row=row)
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertIn(self.settings.tags.risk, self.tags(report.outcomes[0]))

    def test_the_switch_turns_it_off(self):
        self.settings.hidden_comments_detail = False
        report = self.run_hidden(lambda: self.fail("开关关着"))
        self.assertEqual(self.paths(), ["comments"])
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)

    def test_ordinary_pages_cost_what_they_did_before(self):
        for comments in (tikhub_ok_comments, lambda: tikhub_ok_comments(0)):
            with self.subTest(comments=comments):
                self.get_calls.clear()
                report = self.run_hidden(lambda: self.fail("评论看得到 / 真的零评论，不查"),
                                         comments=comments)
                self.assertEqual(self.paths(), ["comments"])
                self.assertAlmostEqual(report.cost_yuan, TIKHUB_XHS)

    def test_a_page_too_big_to_judge_is_left_alone(self):
        """评论多到要翻页时空页更可能是上游没给（analyze._hidden_count），不查。"""
        report = self.run_hidden(lambda: self.fail("不是「有数没条」"),
                                 comments=lambda: tikhub_count_but_no_comments(500))
        self.assertEqual(self.paths(), ["comments"])
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)

    def test_a_table_that_already_plans_detail_reuses_that_call(self):
        """计划里的那一次 detail 照同一套判，不多发。Codex 复现：它说「查不到」时以前被当成
        上游矛盾丢掉，不补查的表反而漏标。"""
        self.settings.detail_within_days = 60
        for detail, says, suspect_flag, risk in (
                (tikhub_hidden_detail, "Note is not available", False, True),
                (tikhub_dead_detail, "详情接口也查不到这篇笔记", True, False)):
            with self.subTest(says=says):
                self.get_calls.clear()
                report = self.run_hidden(detail)
                [outcome] = report.outcomes
                self.assertEqual(self.paths(), ["comments", "detail"])
                self.assertEqual(outcome.status, runner.STATUS_OK)
                self.assertEqual(outcome.suspect, suspect_flag)
                self.assertEqual(self.settings.tags.suspect in self.tags(outcome), suspect_flag)
                self.assertEqual(self.settings.tags.risk in self.tags(outcome), risk)
                self.assertIn(says, outcome.fields[self.settings.fields.failure_reason])
        self.get_calls.clear()
        report = self.run_hidden(tikhub_ok_detail)
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertIn("笔记对外可见",
                      report.outcomes[0].fields[self.settings.fields.failure_reason])


def seen_once(record_id="rec1") -> rows.Row:
    """上一轮已经记过一次失败的行：空壳确认那一次（rows.gone_check_needed）不再预留，
    账面上只剩这里要验的这一笔。"""
    row = xhs_row(record_id, age_days=37)
    row.consecutive_failures = 1
    return row


class TestBudget(HiddenTest):
    def test_rows_do_not_reserve_for_it_up_front(self):
        """很少见，开跑前不给每一行留：三行正常帖在刚好三次评论页的上限里照样都跑。"""
        self.settings.budget.max_yuan_per_run = 3 * TIKHUB_XHS + 1e-6
        batch = [seen_once(f"r{i}") for i in range(3)]
        report = self.run_hidden(lambda: self.fail("看得到评论，不查"), rows_=batch,
                                 comments=tikhub_ok_comments)
        self.assertEqual([o.status for o in report.outcomes], [runner.STATUS_OK] * 3)

    def test_no_room_left_skips_the_check_not_the_row(self):
        self.settings.budget.max_yuan_per_run = TIKHUB_XHS + 1e-6
        report = self.run_hidden(lambda: self.fail("额度不够，不该发"), row=seen_once())
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertIn("本轮额度不够", outcome.fields[self.settings.fields.failure_reason])
        self.assertEqual(self.paths(), ["comments"])
        self.assertAlmostEqual(report.cost_yuan, TIKHUB_XHS)

    def test_the_check_is_paid_out_of_the_same_cap(self):
        """两行都「有数没条」，上限只够一行补查：第二行照样刷完，只是不补查。"""
        self.settings.budget.max_yuan_per_run = 3 * TIKHUB_XHS + 1e-6
        self.settings.max_concurrency = 1
        batch = [seen_once("a"), seen_once("b")]
        report = self.run_hidden(tikhub_hidden_detail, rows_=batch)
        self.assertEqual([o.status for o in report.outcomes], [runner.STATUS_OK] * 2)
        self.assertEqual(sorted(self.paths()), ["comments", "comments", "detail"])
        self.assertLessEqual(report.cost_yuan, 3 * TIKHUB_XHS + 1e-6)

    def test_the_unused_shell_confirmation_reservation_pays_for_it(self):
        """Codex 复现：第一次看的行已经为空壳确认多留了一次 detail；评论页不是空壳时
        那一截用不上，补查先拿它抵。上限 ¥0.144 时照样查得成。"""
        self.settings.budget.max_yuan_per_run = 2 * TIKHUB_XHS + 1e-6
        report = self.run_hidden(tikhub_hidden_detail)
        [outcome] = report.outcomes
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertIn(self.settings.tags.risk, self.tags(outcome))
        self.assertAlmostEqual(report.cost_yuan, 2 * TIKHUB_XHS)

    def test_the_call_cap_is_credited_the_same_way(self):
        self.settings.budget.max_calls_per_run = 2
        report = self.run_hidden(tikhub_hidden_detail)
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertIn(self.settings.tags.risk, self.tags(report.outcomes[0]))

    def test_the_reservation_is_the_whole_detail(self):
        planned = rows.plan_calls(xhs_row(), self.settings, NOW)
        self.assertEqual(rows.hidden_check_reserve(planned, self.settings, TIKHUB_ONLY, set(),
                                                   channels=1), (1, TIKHUB_XHS))
        self.settings.detail_within_days = 7
        planned = rows.plan_calls(xhs_row(), self.settings, NOW)
        self.assertEqual(rows.hidden_check_reserve(planned, self.settings, TIKHUB_ONLY, set(),
                                                   channels=1), (0, 0.0))

    def test_estimates_do_not_count_it(self):
        self.assertAlmostEqual(
            rows.estimate_yuan([xhs_row()], self.settings, NOW, keys=TIKHUB_ONLY), TIKHUB_XHS)
        self.assertEqual(len(rows.plan_calls(xhs_row(), self.settings, NOW)), 1)


class TestNeeded(unittest.TestCase):
    def test_only_xiaohongshu_rows(self):
        from xhsearch.config import Settings
        settings = Settings()
        self.assertTrue(rows.hidden_check_needed(xhs_row(), settings))
        flagged = replace(xhs_row(), current_tags=[settings.tags.risk])
        self.assertTrue(rows.hidden_check_needed(flagged, settings), "不看行上的标签")
        douyin = rows.Row(record_id="d", link_cell="https://www.douyin.com/video/7300000000000000000")
        self.assertFalse(rows.hidden_check_needed(douyin, settings))

    def test_the_diagnosis_line_only_when_there_is_one(self):
        snap = analyze.read_comment_page(
            "xhs", {"items": [], "comment_count": 1, "top_level_comment_count": 1,
                    "_empty_page": True})
        self.assertEqual(snap.hidden_note_check, "")


if __name__ == "__main__":
    unittest.main()
