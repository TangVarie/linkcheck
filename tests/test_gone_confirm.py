"""TikHub 小红书评论接口回空壳时，当场拿 detail 确认（runner._confirm_gone）。

以前空壳只记一次「疑似受限」，等下一档（8 / 24 / 72 小时）复检第二次才判「已失效」；
备用通道（SocialDataX）的 1008 却一次就判。现在主通道读到空壳就当场问一次 detail：
detail 也说没了（data 为 []，权威）就这一轮判死，和 1008 一个待遇。
"""

from __future__ import annotations

import json
import unittest

from xhsearch import rows, runner, transport

from tests.test_failover import (
    FailoverTest, note_id, sdx_err, tikhub_dead_detail, tikhub_empty_shell, tikhub_err,
    tikhub_hidden_detail, tikhub_ok_comments, tikhub_ok_detail, xhs_row, NOW,
)

TIKHUB_ONLY = {"tikhub": "t-key"}
TIKHUB_XHS = 0.01 * 7.2
SDX = 0.10


class ConfirmTest(FailoverTest):
    def setUp(self):
        super().setUp()
        # 出厂默认：小红书不调 detail。确认那一次是额外发的，不是计划里的。
        self.settings.detail_within_days = 0

    def run_shell(self, detail, *, row=None, keys=TIKHUB_ONLY, **kwargs):
        return self.run_with(
            on_get=self.by_path(comments=tikhub_empty_shell, detail=detail),
            on_post=lambda i: self.fail("空壳不该降级到备胎"),
            rows=[row or xhs_row()], keys=keys, **kwargs)

    def paths(self):
        return ["comments" if "get_note_comments" in url else "detail"
                for url in self.get_calls]


class TestFirstSighting(ConfirmTest):
    def test_confirmed_death_is_convicted_in_one_round(self):
        report = self.run_shell(tikhub_dead_detail)
        outcome = report.outcomes[0]
        f = self.settings.fields
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertEqual(outcome.status, runner.STATUS_GONE)
        self.assertEqual(outcome.fields[f.consecutive_failures], 1)
        self.assertTrue(outcome.failure_definitive)
        self.assertEqual(outcome.failure_code, "shell_no_note")
        self.assertIn("错误码 shell_no_note", outcome.fields[f.failure_reason])
        reason = outcome.fields[f.failure_reason]
        self.assertIn(runner.CONFIRMED_GONE, reason)
        self.assertIn("request_id=th-dead", reason)
        self.assertNotIn("达到 2 次", reason)

    def test_a_note_that_detail_still_finds_is_not_a_strike(self):
        """评论接口回空壳、detail 却查得到笔记：空壳不可信，不记死讯。"""
        report = self.run_shell(tikhub_ok_detail)
        outcome = report.outcomes[0]
        f = self.settings.fields
        self.assertEqual(outcome.status, runner.STATUS_FAILED)
        # 计数只由死讯路径 +1：这一行下一轮照样是「第一次看到」，照样确认。
        self.assertNotIn(f.consecutive_failures, outcome.fields)
        self.assertIn(runner.SHELL_BUT_ALIVE, outcome.fields[f.failure_reason])
        self.assertFalse(report.breaker_tripped)

    def test_a_hidden_note_keeps_the_two_look_rule(self):
        """detail 只回「笔记不可见」占位：不是权威死讯，也不是活着的证据。"""
        report = self.run_shell(tikhub_hidden_detail)
        outcome = report.outcomes[0]
        reason = outcome.fields[self.settings.fields.failure_reason]
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        self.assertIn(self.settings.tags.suspect, outcome.fields[self.settings.fields.traffic_status])
        self.assertIn("「笔记不可见」占位", reason)
        self.assertIn("第 1 次", reason)
        self.assertIn("错误码 empty_shell", reason)

    def test_a_confirmation_that_did_not_go_through_falls_back(self):
        report = self.run_shell(lambda: tikhub_err(429, "请求过于频繁"))
        outcome = report.outcomes[0]
        reason = outcome.fields[self.settings.fields.failure_reason]
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        self.assertIn(self.settings.tags.suspect, outcome.fields[self.settings.fields.traffic_status])
        self.assertIn("当场用详情接口确认没成（rate_limit/", reason)
        self.assertEqual(outcome.failure_code, "empty_shell")


class TestOnlyWhenItChangesTheVerdict(ConfirmTest):
    def test_the_second_look_does_not_pay_for_a_confirmation(self):
        """上一轮已经记过一次（疑似受限，或熔断挡过一次）：这一次空壳本来就定罪。"""
        row = xhs_row()
        row.consecutive_failures = 1
        report = self.run_shell(lambda: self.fail("第二次不该再确认"), row=row)
        self.assertEqual(self.paths(), ["comments"])
        self.assertEqual(report.outcomes[0].status, runner.STATUS_GONE)

    def test_a_dead_row_rechecks_with_one_call(self):
        row = xhs_row()
        row.refresh_status = runner.STATUS_GONE
        row.consecutive_failures = 3
        report = self.run_shell(lambda: self.fail("已失效的复查不该再确认"), row=row)
        self.assertEqual(self.paths(), ["comments"])
        self.assertEqual(report.outcomes[0].status, runner.STATUS_GONE)

    def test_a_table_that_already_plans_detail_reuses_that_call(self):
        self.settings.detail_within_days = 7
        row = xhs_row()
        row.consecutive_failures = 1
        report = self.run_shell(tikhub_dead_detail, row=row)
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertTrue(report.outcomes[0].failure_definitive)

    def test_a_live_note_costs_what_it_did_before(self):
        from tests.test_failover import tikhub_ok_comments
        report = self.run_with(on_get=lambda i: tikhub_ok_comments(),
                               on_post=lambda i: self.fail("不该降级"), keys=TIKHUB_ONLY)
        self.assertEqual(self.paths(), ["comments"])
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)

    def test_backup_channel_codes_are_left_alone(self):
        """备胎自己的非权威码（1003 不存在或不可见）不拿它家的 detail 再问一遍。"""
        report = self.run_with(
            on_get=lambda i: self.fail("只配了备胎"),
            on_post=lambda i: sdx_err(200, 1003, "未找到对应内容"),
            keys={"socialdatax": "s-key"})
        self.assertEqual(len(self.post_calls), 1)
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        self.assertIn(self.settings.tags.suspect, outcome.fields[self.settings.fields.traffic_status])


class TestBreaker(ConfirmTest):
    """评论、详情两个接口都确认没了的行不进熔断（owner 2026-12-08）。

    场景是运营成批勾老帖复查：一批里 20%～40% 真没了，以前熔断每次都当上游故障。
    """

    def run_batch(self, *, dead=0, hidden=0, alive=0, sdx_dead=0):
        """dead：两个接口都说没了；hidden：空壳 + detail 只回「不可见」占位（启发式）；
        alive：正常；sdx_dead：只配备胎时的 1008（单接口权威死讯）。"""
        kinds = ["dead"] * dead + ["hidden"] * hidden + ["alive"] * alive
        batch = [xhs_row(f"r{i}") for i in range(len(kinds))]
        by_note = {note_id(r.record_id): k for r, k in zip(batch, kinds)}

        def answer(i):
            url = self.get_calls[i]
            kind = next(k for n, k in by_note.items() if n in url)
            if kind == "alive":
                return tikhub_ok_comments() if "get_note_comments" in url else tikhub_ok_detail()
            if "get_note_comments" in url:
                return tikhub_empty_shell()
            return tikhub_dead_detail() if kind == "dead" else tikhub_hidden_detail()

        return self.run_with(on_get=answer, on_post=lambda i: self.fail("不该降级"),
                             rows=batch, keys=TIKHUB_ONLY)

    def statuses(self, report):
        return sorted(o.status for o in report.outcomes)

    def test_a_batch_of_confirmed_deaths_is_convicted_in_the_first_round(self):
        """12-08 Hatherine 那一批的形态：66 行里 20 行没了，以前熔断、先写「刷新失败」。"""
        report = self.run_batch(dead=4, alive=6)
        f = self.settings.fields
        self.assertFalse(report.breaker_tripped)
        self.assertEqual((report.breaker_attempted, report.breaker_gone,
                          report.breaker_confirmed), (10, 0, 4))
        gone = [o for o in report.outcomes if o.status == runner.STATUS_GONE]
        self.assertEqual(len(gone), 4)
        for outcome in gone:
            self.assertIn(f.traffic_status, outcome.fields)
            self.assertNotIn("疑似上游故障", outcome.fields[f.failure_reason])

    def test_heuristic_shells_in_the_same_batch_are_still_held(self):
        """同一批里 detail 确认不了的空壳照常按比例熔断；确认了的不受连累。"""
        report = self.run_batch(dead=3, hidden=3, alive=4)
        f = self.settings.fields
        self.assertTrue(report.breaker_tripped)
        self.assertEqual((report.breaker_attempted, report.breaker_gone,
                          report.breaker_confirmed), (10, 3, 3))
        by_code = {}
        for outcome in report.outcomes:
            by_code.setdefault(outcome.status, []).append(outcome)
        self.assertEqual(len(by_code[runner.STATUS_GONE]), 3)
        self.assertEqual(len(by_code[runner.STATUS_FAILED]), 3)
        for outcome in by_code[runner.STATUS_GONE]:
            self.assertEqual(outcome.failure_code, "shell_no_note")
            self.assertIn(f.traffic_status, outcome.fields)
        for outcome in by_code[runner.STATUS_FAILED]:
            self.assertIn("疑似上游故障", outcome.fields[f.failure_reason])

    def test_confirmed_deaths_alone_do_not_trip_the_cross_table_breaker(self):
        first = self.run_batch(dead=3, alive=1)
        second = self.run_batch(dead=3, alive=1)
        self.assertFalse(runner.apply_cross_run_breaker([first, second], self.settings))
        for report in (first, second):
            self.assertEqual(sorted(o.status for o in report.outcomes),
                             sorted([runner.STATUS_GONE] * 3 + [runner.STATUS_OK]))

    def test_a_cross_table_trip_leaves_confirmed_deaths_alone(self):
        """另一张表的启发式空壳把跨表熔断凑满了：这张表确认了的死讯照写。"""
        mine = self.run_batch(dead=2, alive=2)
        other = self.run_batch(hidden=3, alive=5)
        self.assertTrue(runner.apply_cross_run_breaker([mine, other], self.settings))
        self.assertEqual(sorted(o.status for o in mine.outcomes),
                         sorted([runner.STATUS_GONE] * 2 + [runner.STATUS_OK] * 2))

    def test_refused_envelopes_from_both_endpoints_convict_nothing(self):
        """Codex 复现：十行、两个接口都回 HTTP 200 + 里层 {code:-1, success:false}
        （detail 还带着 data: []）。这是上游没查成，不能当双接口确认。"""
        def refused(i):
            inner = {"code": -1, "success": False}
            if "get_note_comments" not in self.get_calls[i]:
                inner["data"] = []
            return transport.Response(200, "application/json", json.dumps(
                {"code": 200, "data": inner}), "th-refused")

        report = self.run_with(on_get=refused, on_post=lambda i: self.fail("不该降级"),
                               rows=[xhs_row(f"x{i}") for i in range(10)], keys=TIKHUB_ONLY)
        self.assertEqual(report.breaker_confirmed, 0)
        self.assertEqual({o.status for o in report.outcomes}, {runner.STATUS_FAILED})
        self.assertEqual({o.failure_code for o in report.outcomes}, {""})
        self.assertEqual(self.paths(), ["comments"] * 10)

    def test_a_single_endpoint_death_is_still_held_once(self):
        """1008 只有一个接口说没了：比例熔断照旧拦它一次。"""
        report = self.run_with(on_get=lambda i: self.fail("只配了备胎"),
                               on_post=lambda i: sdx_err(200, 1008, "内容已删除"),
                               rows=[xhs_row(f"s{i}") for i in range(10)],
                               keys={"socialdatax": "s-key"})
        self.assertTrue(report.breaker_tripped)
        self.assertEqual(report.breaker_confirmed, 0)
        self.assertEqual({o.status for o in report.outcomes}, {runner.STATUS_FAILED})


class TestBudget(ConfirmTest):
    def test_extra_reservation_is_the_gap_between_the_two_paths(self):
        planned = rows.plan_calls(xhs_row(), self.settings, NOW)
        # 只有 TikHub：计划 0.072；空壳 0.072 + detail 0.072 = 0.144 → 多留 0.072、1 次。
        calls, yuan = rows.gone_check_reserve(planned, self.settings, TIKHUB_ONLY, set(),
                                              channels=1, planned_calls=1,
                                              planned_yuan=TIKHUB_XHS)
        self.assertEqual(calls, 1)
        self.assertAlmostEqual(yuan, TIKHUB_XHS)
        # 备胎开着：计划悲观 0.172；空壳 0.072 + detail 悲观 0.172 = 0.244 → 多留 0.072。
        both = {"tikhub": "t-key", "socialdatax": "s-key"}
        calls, yuan = rows.gone_check_reserve(planned, self.settings, both, set(),
                                              channels=2, planned_calls=2,
                                              planned_yuan=TIKHUB_XHS + SDX)
        self.assertEqual(calls, 1)
        self.assertAlmostEqual(yuan, TIKHUB_XHS)

    def test_a_plan_with_detail_needs_nothing_extra(self):
        self.settings.detail_within_days = 7
        planned = rows.plan_calls(xhs_row(), self.settings, NOW)
        self.assertEqual(rows.gone_check_reserve(planned, self.settings, TIKHUB_ONLY, set(),
                                                 channels=1, planned_calls=2,
                                                 planned_yuan=2 * TIKHUB_XHS), (0, 0.0))

    def test_the_hard_cap_holds_when_a_confirmation_is_paid(self):
        """正常回答时上限守得住。读超时后重打的那一次不预留，和计划里的调用同一个口径
        （rows.gone_check_reserve、rows._call_price 的 ⚠️）。"""
        self.settings.budget.max_yuan_per_run = 2 * TIKHUB_XHS + 1e-6
        report = self.run_shell(tikhub_dead_detail)
        self.assertEqual(report.outcomes[0].status, runner.STATUS_GONE)
        self.assertAlmostEqual(report.cost_yuan, 2 * TIKHUB_XHS)

    def test_a_cap_too_small_for_the_confirmation_defers_before_spending(self):
        self.settings.budget.max_yuan_per_run = 0.10
        report = self.run_shell(lambda: self.fail("预算不够，不该发"))
        self.assertEqual(report.outcomes[0].status, runner.STATUS_DEFERRED)
        self.assertEqual(self.get_calls, [])
        self.assertEqual(report.cost_yuan, 0)

    def test_estimates_do_not_count_the_confirmation(self):
        """活帖不发它：报给人看的预计花费、30 天预估都不算。"""
        self.assertAlmostEqual(
            rows.estimate_yuan([xhs_row()], self.settings, NOW, keys=TIKHUB_ONLY), TIKHUB_XHS)
        self.assertEqual(len(rows.plan_calls(xhs_row(), self.settings, NOW)), 1)


if __name__ == "__main__":
    unittest.main()
