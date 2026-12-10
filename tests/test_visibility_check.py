"""小红书可见性检查：每次巡查多调一次 detail，看这篇对外还打不打得开
（Settings.visibility_check / VISIBILITY_CHECK，runner._check_visibility）。

2026-12-09 用两篇测试帖实测（docs/待验证清单.md §8c）：
① 不留评论、发布后隐藏：评论接口回「还没有评论哦」，作者 id、排序策略都在；
② 留一条评论再隐藏：评论接口照常回那条评论。
两篇 detail 都说「该笔记已被用户删除或隐藏，无法查看」（data 为 []）。
评论接口和一篇正常帖一模一样，只有 detail 看得出。① 删掉之后评论接口也还是
正常形态，detail 先回 400，一小时后也回「删除或隐藏」——删了和藏了分不出来。

查不到的帖子走两击定罪（runner._unreachable_outcome，2026-12-09 运营定）：第 1 次巡查
状态「疑似受限」、1 小时后复查，第 2 次「已失效」、流量状态打失效标签「待确认」。
机器不碰「风控中」——那是人工判的内容风控，运营要分得出来。
"""

from __future__ import annotations

import json
import os
import unittest
from dataclasses import replace
from unittest import mock

import cli
from xhsearch import analyze, rows, runner, transport
from xhsearch.config import Settings

from tests.test_failover import (
    FailoverTest, tikhub_empty_shell, tikhub_err, tikhub_hidden_detail, tikhub_ok_comments,
    tikhub_ok_detail, xhs_row, NOW,
)
from tests.test_hidden_note import tikhub_count_but_no_comments

TIKHUB_ONLY = {"tikhub": "t-key"}
TIKHUB_XHS = 0.01 * 7.2


def tikhub_no_comments_yet() -> transport.Response:
    """测试帖 ①（隐藏、零评论）的评论页：和一篇没人评论的正常帖一样。"""
    return transport.Response(200, "application/json", json.dumps({
        "code": 200, "request_id": "th-1", "data": {"success": True, "version": "v1", "data": {
            "comments": [], "user_id": "5a9d478fe8ac2b2ce964018b",
            "guide_info": {"type": "objective_empty", "content": "还没有评论哦", "button": "抢首评"},
            "cursor": "{\"index\":2}", "current_sort_strategy": "latest_v2"}}},
        ensure_ascii=False), "th-1")


def tikhub_one_author_comment() -> transport.Response:
    """测试帖 ②（隐藏、作者自己留了一条）的评论页：评论照常返回。"""
    return transport.Response(200, "application/json", json.dumps({
        "code": 200, "request_id": "th-1", "data": {"success": True, "version": "v1", "data": {
            "comments": [{"id": "6b18d12b000000002c017e57", "content": "一点都不冷啊哈哈哈",
                          "show_tags": ["is_author"], "ip_location": "上海",
                          "user": {"nickname": "原谅我这一生不羁放纵爱自由"}}],
            "user_id": "5a9d478fe8ac2b2ce964018b", "current_sort_strategy": "latest_v2",
            "comment_count": 1, "comment_count_l1": 1}}},
        ensure_ascii=False), "th-1")


def tikhub_deleted_or_hidden_detail() -> transport.Response:
    """两篇测试帖的 detail：data 为 []，带一句「该笔记已被用户删除或隐藏，无法查看」。"""
    return transport.Response(200, "application/json", json.dumps({
        "code": 200, "request_id": "th-2", "data": {
            "data": [], "msg": "该笔记已被用户删除或隐藏，无法查看", "success": True,
            "version": "v3"}},
        ensure_ascii=False), "th-2")


class VisibilityTest(FailoverTest):
    def setUp(self):
        super().setUp()
        self.settings.detail_within_days = 0
        self.settings.visibility_check = True

    def run_vis(self, comments, detail, *, row=None, rows_=None, **kwargs):
        return self.run_with(
            on_get=self.by_path(comments=comments, detail=detail),
            on_post=lambda i: self.fail("不该降级到备胎"),
            rows=rows_ or [row or xhs_row(age_days=37)], keys=TIKHUB_ONLY, **kwargs)

    def paths(self):
        return ["comments" if "get_note_comments" in url else "detail"
                for url in self.get_calls]

    def tags(self, outcome):
        return set(outcome.tag_plan.computed) if outcome.tag_plan else set()

    def reason(self, outcome):
        return outcome.fields.get(self.settings.fields.failure_reason, "")


FIRST_STRIKE = "→ 流量状态打「疑似受限」（第 1 次，1 小时后复查，连续 2 次查不到判已失效）"


def suspect(row: rows.Row) -> rows.Row:
    """上一轮已经查不到一次：巡查状态正常、流量状态挂着「疑似受限」、计数 1。"""
    tags = list(dict.fromkeys([*(row.current_tags or ()), "疑似受限"]))
    return replace(row, refresh_status=runner.STATUS_OK, current_tags=tags, consecutive_failures=1)


def legacy_suspect(row: rows.Row) -> rows.Row:
    """旧版过渡行：巡查状态写着「疑似受限」、流量状态还没有「疑似受限」。"""
    return replace(row, refresh_status=runner.STATUS_SUSPECT, consecutive_failures=1)


class TestTheTwoTestPosts(VisibilityTest):
    def test_hidden_with_no_comments_is_a_first_strike(self):
        """测试帖 ①：以前巡查写「正常」（无水花），谁都看不出。现在第一次查不到：
        巡查状态保持正常、流量状态打「疑似受限」，诊断第一句就是它，不打风控中、也还不打待确认。"""
        report = self.run_vis(tikhub_no_comments_yet, tikhub_deleted_or_hidden_detail)
        [outcome] = report.outcomes
        f, t = self.settings.fields, self.settings.tags
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        self.assertEqual(outcome.fields[f.refresh_status], runner.STATUS_OK)
        self.assertIn(t.suspect, self.tags(outcome))
        self.assertIn(t.suspect, outcome.fields[f.traffic_status])
        self.assertNotIn(t.risk, self.tags(outcome))
        self.assertNotIn(t.link_dead, self.tags(outcome))
        reason = self.reason(outcome)
        self.assertTrue(reason.startswith("⚠ 评论接口照常回答，详情接口却查不到这篇笔记"), reason)
        self.assertIn("笔记可能已删除或对外不可见，别人打不开 " + FIRST_STRIKE, reason)
        self.assertNotIn("风控中", reason)
        self.assertEqual(outcome.fields[f.consecutive_failures], 1)
        self.assertAlmostEqual(report.cost_yuan, 2 * TIKHUB_XHS)

    def test_hidden_with_comments_showing_is_a_first_strike(self):
        """测试帖 ②：评论照常显示、别人却打不开。评论数照常写，流量状态打「疑似受限」，巡查状态正常。"""
        report = self.run_vis(tikhub_one_author_comment, tikhub_deleted_or_hidden_detail)
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        self.assertIn(self.settings.tags.suspect, self.tags(outcome))
        self.assertNotIn(self.settings.tags.risk, self.tags(outcome))
        self.assertEqual(outcome.fields[self.settings.fields.comment_count], 1)
        self.assertIn("详情接口却查不到这篇笔记", self.reason(outcome))

    def test_a_just_deleted_post_whose_detail_errors_is_only_noted(self):
        """① 删掉以后：评论接口还是正常形态，detail 回 400（不计费）。这一轮分不清
        是删了还是 TikHub 自己出错（它整段时间对每个请求都回过 400），只说一句。"""
        report = self.run_vis(tikhub_no_comments_yet, lambda: tikhub_err(400, "请求失败，请重试"))
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertFalse(outcome.suspect)
        self.assertNotIn(self.settings.tags.suspect, self.tags(outcome))
        self.assertNotIn(self.settings.tags.risk, self.tags(outcome))
        self.assertIn("想用详情接口确认这篇对外还看不看得到，没查成（transport/", self.reason(outcome))


class TestSecondStrike(VisibilityTest):
    def test_the_second_strike_convicts_with_the_dead_tag_not_risk(self):
        """1 小时后再查还是查不到：巡查状态已失效，流量状态把「疑似受限」换成「待确认」，评论数照写。"""
        report = self.run_vis(tikhub_one_author_comment, tikhub_deleted_or_hidden_detail,
                              row=suspect(xhs_row(age_days=37)))
        [outcome] = report.outcomes
        f, t = self.settings.fields, self.settings.tags
        self.assertEqual(outcome.status, runner.STATUS_GONE)
        self.assertFalse(outcome.suspect)
        self.assertEqual(t.link_dead, "待确认")
        self.assertIn(t.link_dead, self.tags(outcome))
        self.assertNotIn(t.suspect, outcome.fields[f.traffic_status])
        self.assertNotIn(t.risk, self.tags(outcome))
        self.assertEqual(outcome.fields[f.consecutive_failures], 2)
        self.assertIs(outcome.fields[f.alive_confirmed], False)
        self.assertEqual(outcome.fields[f.comment_count], 1)
        reason = self.reason(outcome)
        self.assertTrue(reason.startswith("⚠ 评论接口照常回答，详情接口却查不到这篇笔记"), reason)
        self.assertIn("（连续第 2 次）→ 已失效，流量状态打「待确认」，请点开确认是删了还是被藏了",
                      reason)

    def test_legacy_status_suspect_second_strike_still_convicts(self):
        """旧版过渡行（巡查状态=疑似受限、流量状态还没标签）第 2 次查不到仍直接判已失效 + 待确认。"""
        report = self.run_vis(tikhub_one_author_comment, tikhub_deleted_or_hidden_detail,
                              row=legacy_suspect(xhs_row(age_days=37)))
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_GONE)
        self.assertIn("待确认", self.tags(outcome))
        self.assertEqual(outcome.fields[self.settings.fields.consecutive_failures], 2)

    def test_a_manual_risk_tag_is_left_alone_and_not_explained_away(self):
        """行上人工打的风控中（内容被封）：机器不摘，也不再说「可以摘掉」。"""
        row = replace(xhs_row(age_days=37), current_tags=[self.settings.tags.risk])
        report = self.run_vis(tikhub_ok_comments, tikhub_ok_detail, row=row)
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertNotIn("摘", self.reason(outcome))
        self.assertIn(self.settings.tags.risk, outcome.tag_plan.sticky)

    def test_a_suspect_that_opens_again_goes_back_to_normal(self):
        report = self.run_vis(tikhub_ok_comments, tikhub_ok_detail,
                              row=suspect(xhs_row(age_days=37)))
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertFalse(outcome.suspect)
        self.assertNotIn("疑似受限", outcome.fields.get(self.settings.fields.traffic_status, []))
        self.assertEqual(outcome.fields[self.settings.fields.consecutive_failures], 0)

    def test_a_convicted_post_that_opens_again_loses_the_dead_tag(self):
        row = replace(xhs_row(age_days=37), refresh_status=runner.STATUS_GONE,
                      consecutive_failures=2, current_tags=["无水花", "待确认"])
        report = self.run_vis(tikhub_ok_comments, tikhub_ok_detail, row=row)
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertNotIn("待确认", outcome.fields.get(self.settings.fields.traffic_status, []))

    def test_a_suspect_whose_recheck_did_not_go_through_stays_suspect(self):
        """上一轮疑似受限、这一轮 detail 400：评论页本来就是好的，证明不了别人打得开；
        巡查状态保持正常，流量状态保住「疑似受限」。"""
        report = self.run_vis(tikhub_no_comments_yet, lambda: tikhub_err(400, "请求失败，请重试"),
                              row=suspect(xhs_row(age_days=20)))
        [outcome] = report.outcomes
        f = self.settings.fields
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        self.assertIn("疑似受限", self.tags(outcome))
        self.assertEqual(outcome.fields[f.consecutive_failures], 1)
        self.assertTrue(self.reason(outcome).startswith(
            "⚠ 上一轮查不到这篇（疑似受限），这一轮详情接口没查成，1 小时后再查"))
        self.assertFalse(report.breaker_tripped)

    def test_an_archived_suspect_is_not_retried_every_hour_forever(self):
        """已归档的老帖：复查没查成就不再自动复查（计数清零），流量状态保住疑似受限等人看。
        不然每次没查成都推进「最近检查时间」，24 小时的窗口跟着挪，每小时花一次钱停不下来。"""
        report = self.run_vis(tikhub_no_comments_yet, lambda: tikhub_err(400, "请求失败，请重试"),
                              row=suspect(xhs_row(age_days=37)))
        [outcome] = report.outcomes
        f = self.settings.fields
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        self.assertIn("疑似受限", self.tags(outcome))
        self.assertEqual(outcome.fields[f.consecutive_failures], 0)
        self.assertTrue(self.reason(outcome).startswith(
            "⚠ 上一轮查不到这篇（疑似受限），这一轮详情接口没查成；帖子已归档，不再自动复查"),
            self.reason(outcome))
        written = replace(suspect(xhs_row(age_days=37)), consecutive_failures=0,
                          last_updated_ms=int(NOW.timestamp() * 1000))
        from datetime import timedelta
        self.assertFalse(written.is_due(self.settings, NOW + timedelta(hours=1.1)))

    def test_a_hand_queued_archived_suspect_is_still_held(self):
        """已归档、自动复查已经停了（计数清零）的疑似受限，运营手动排队刷新，detail 又 400：
        仍然保住流量状态「疑似受限」，不摘标签。"""
        row = replace(suspect(xhs_row(age_days=37)), consecutive_failures=0)
        report = self.run_vis(tikhub_no_comments_yet, lambda: tikhub_err(400, "请求失败，请重试"),
                              row=row)
        [outcome] = report.outcomes
        f = self.settings.fields
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        self.assertIn("疑似受限", self.tags(outcome))
        self.assertEqual(outcome.fields[f.consecutive_failures], 0)
        self.assertTrue(self.reason(outcome).startswith(
            "⚠ 之前查不到这篇（疑似受限），这一轮详情接口还是没查成，结论先不变"),
            self.reason(outcome))

    def test_a_cleared_count_still_counts_as_the_first_strike(self):
        """已归档的行自动复查没查成、计数清零（只为停掉自动复查）；运营手动排队再查到一次
        查不到，就是连续第 2 次，判已失效。"""
        row = replace(suspect(xhs_row(age_days=37)), consecutive_failures=0)
        report = self.run_vis(tikhub_one_author_comment, tikhub_deleted_or_hidden_detail, row=row)
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_GONE)
        self.assertEqual(outcome.fields[self.settings.fields.consecutive_failures], 2)

    def test_a_failed_fetch_does_not_wipe_out_a_suspicion(self):
        """疑似受限（已归档、计数已清零）这一轮评论页取失败：不动流量状态（疑似受限标签还在），
        巡查状态写刷新失败；旧版只挂在巡查状态上的行则照旧保住巡查状态=疑似受限。"""
        row = replace(suspect(xhs_row(age_days=37)), consecutive_failures=0)
        report = self.run_vis(lambda: tikhub_err(500, "服务器开小差"),
                              lambda: self.fail("评论页没取到，不该查 detail"), row=row)
        [outcome] = report.outcomes
        f = self.settings.fields
        self.assertEqual(outcome.status, runner.STATUS_FAILED)
        self.assertNotIn(f.traffic_status, outcome.fields)
        self.assertNotIn(f.consecutive_failures, outcome.fields)
        self.assertTrue(self.reason(outcome).startswith("⚠ 这一轮没取到（"), self.reason(outcome))
        self.assertFalse(report.breaker_tripped)
        legacy = replace(legacy_suspect(xhs_row(age_days=37)), consecutive_failures=0)
        legacy_report = self.run_vis(lambda: tikhub_err(500, "服务器开小差"),
                                     lambda: self.fail("评论页没取到，不该查 detail"), row=legacy)
        self.assertEqual(legacy_report.outcomes[0].status, runner.STATUS_SUSPECT)

    def test_an_archived_suspect_stops_after_a_failed_fetch(self):
        """已归档、刚记了一次嫌疑的疑似受限，1 小时后的复查评论页没取到：同样只给这一次，
        计数清零、流量状态里的疑似受限留着。不然每次没取到都推进「最近检查时间」，24 小时窗口
        跟着挪，老帖每小时花一次钱停不下来。"""
        report = self.run_vis(lambda: tikhub_err(500, "服务器开小差"),
                              lambda: self.fail("评论页没取到，不该查 detail"),
                              row=suspect(xhs_row(age_days=37)))
        [outcome] = report.outcomes
        f = self.settings.fields
        self.assertEqual(outcome.status, runner.STATUS_FAILED)
        self.assertNotIn(f.traffic_status, outcome.fields)
        self.assertEqual(outcome.fields[f.consecutive_failures], 0)
        self.assertIn("帖子已归档，不再自动复查", self.reason(outcome))
        written = replace(suspect(xhs_row(age_days=37)), refresh_status=runner.STATUS_FAILED,
                          consecutive_failures=0, last_updated_ms=int(NOW.timestamp() * 1000))
        from datetime import timedelta
        self.assertFalse(written.is_due(self.settings, NOW + timedelta(hours=1.1)))

    def test_a_live_suspect_keeps_its_count_after_a_failed_fetch(self):
        """没归档的疑似受限这一轮没取到：计数不动、流量状态里的疑似受限不动，1 小时后照常再查。"""
        report = self.run_vis(lambda: tikhub_err(500, "服务器开小差"),
                              lambda: self.fail("评论页没取到，不该查 detail"),
                              row=suspect(xhs_row(age_days=3)))
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_FAILED)
        self.assertNotIn(self.settings.fields.traffic_status, outcome.fields)
        self.assertNotIn(self.settings.fields.consecutive_failures, outcome.fields)
        self.assertIn("下一轮再查", self.reason(outcome))

    def test_an_empty_shell_after_a_cleared_count_convicts(self):
        """计数清零的疑似受限，这一次评论接口回空壳：也是连续第 2 次，判已失效。"""
        row = replace(suspect(xhs_row(age_days=37)), consecutive_failures=0)
        report = self.run_vis(tikhub_empty_shell, tikhub_deleted_or_hidden_detail, row=row)
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_GONE)
        self.assertEqual(outcome.fields[self.settings.fields.consecutive_failures], 2)

    def test_a_convicted_post_whose_recheck_did_not_go_through_stays_dead(self):
        """已失效的帖、这一轮 detail 400：评论页照常不算它还在，已失效和「待确认」都留着。"""
        row = replace(xhs_row(age_days=20), refresh_status=runner.STATUS_GONE,
                      consecutive_failures=2, current_tags=["无水花", "待确认"])
        report = self.run_vis(tikhub_no_comments_yet, lambda: tikhub_err(400, "请求失败，请重试"),
                              row=row)
        [outcome] = report.outcomes
        f = self.settings.fields
        self.assertEqual(outcome.status, runner.STATUS_GONE)
        self.assertIn("待确认", self.tags(outcome))
        self.assertIn("待确认", outcome.fields.get(f.traffic_status, ["待确认"]))
        self.assertEqual(outcome.fields[f.consecutive_failures], 2)
        self.assertNotIn(f.alive_confirmed, outcome.fields)
        self.assertTrue(self.reason(outcome).startswith(
            "⚠ 这篇已判已失效（连续 2 次查不到），这一轮详情接口没查成，结论不变，下一轮再查"),
            self.reason(outcome))
        self.assertFalse(report.breaker_tripped)

    def test_a_failed_round_in_between_does_not_reset_a_convicted_post(self):
        """已失效 → 中间一轮评论页取失败（巡查状态刷新失败，「待确认」和计数都还在）→
        这一轮评论页好了、detail 400：仍然已失效，不能因为上一轮状态是刷新失败就放行。"""
        row = replace(xhs_row(age_days=20), refresh_status=runner.STATUS_FAILED,
                      consecutive_failures=2, current_tags=["无水花", "待确认"])
        report = self.run_vis(tikhub_no_comments_yet, lambda: tikhub_err(400, "请求失败，请重试"),
                              row=row)
        [outcome] = report.outcomes
        f = self.settings.fields
        self.assertEqual(outcome.status, runner.STATUS_GONE)
        self.assertIn("待确认", self.tags(outcome))
        self.assertEqual(outcome.fields[f.consecutive_failures], 2)
        self.assertNotIn(f.alive_confirmed, outcome.fields)

    def test_a_failed_round_in_between_does_not_clear_a_first_strike(self):
        """熔断或首击后中间一轮刷新失败（计数 1 还在）→ 评论页好了、detail 400：流量状态打疑似受限、
        巡查状态正常，1 小时后再查，不清计数。"""
        row = replace(xhs_row(age_days=20), refresh_status=runner.STATUS_FAILED,
                      consecutive_failures=1)
        report = self.run_vis(tikhub_no_comments_yet, lambda: tikhub_err(400, "请求失败，请重试"),
                              row=row)
        [outcome] = report.outcomes
        f = self.settings.fields
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        self.assertIn("疑似受限", self.tags(outcome))
        self.assertEqual(outcome.fields[f.consecutive_failures], 1)
        self.assertTrue(self.reason(outcome).startswith(
            "⚠ 之前查不到过这篇（连续 1 次），这一轮详情接口没查成 → 流量状态打「疑似受限」，1 小时后再查"),
            self.reason(outcome))

    def test_a_failed_round_then_a_visible_post_goes_back_to_normal(self):
        row = replace(xhs_row(age_days=20), refresh_status=runner.STATUS_FAILED,
                      consecutive_failures=2, current_tags=["无水花", "待确认"])
        report = self.run_vis(tikhub_ok_comments, tikhub_ok_detail, row=row)
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertNotIn("待确认", self.tags(outcome))

    def test_the_comment_scan_is_still_journaled(self):
        """评论页读到了、detail 查不到：这一轮扫过的评论照样记进留痕，
        日报的扫描覆盖和负面命中不漏这一行。第一次、第二次、没查成接着等，三条路都记。"""
        cases = [
            ("第一次", xhs_row(age_days=20), tikhub_deleted_or_hidden_detail,
             runner.STATUS_OK, True),
            ("第二次", suspect(xhs_row(age_days=20)), tikhub_deleted_or_hidden_detail,
             runner.STATUS_GONE, False),
            ("没查成", suspect(xhs_row(age_days=20)),
             lambda: tikhub_err(400, "请求失败，请重试"), runner.STATUS_OK, True),
        ]
        for name, row, detail, status, is_suspect in cases:
            with self.subTest(name):
                self.get_calls.clear()
                report = self.run_vis(tikhub_one_author_comment, detail, row=row)
                [outcome] = report.outcomes
                self.assertEqual(outcome.status, status)
                self.assertEqual(outcome.suspect, is_suspect)
                self.assertIsNotNone(outcome.scan_event)
                self.assertEqual(outcome.scan_event["visible_comments"], 1)

    def test_a_batch_of_hidden_posts_does_not_trip_the_breaker(self):
        """运营成批勾老帖复查，一批里一大半是藏起来的：第一次照样写流量状态疑似受限 + 巡查正常，
        不被熔断改写成「刷新失败：疑似上游故障」。"""
        batch = [xhs_row(f"r{i}", age_days=37) for i in range(12)]
        report = self.run_vis(tikhub_no_comments_yet, tikhub_deleted_or_hidden_detail,
                              rows_=batch)
        self.assertFalse(report.breaker_tripped)
        self.assertEqual({o.status for o in report.outcomes}, {runner.STATUS_OK})
        self.assertTrue(all(o.suspect for o in report.outcomes))
        for o in report.outcomes:
            self.assertIn("疑似受限", self.tags(o))


class TestRecheckWithTheSwitchOff(VisibilityTest):
    """VISIBILITY_CHECK 关着、「有数没条」补查开着（默认）：那条窄路判过的疑似受限，复查时
    评论页回得像正常帖，也要再查一次 detail，不能只凭评论页放回正常。"""

    def setUp(self):
        super().setUp()
        self.settings.visibility_check = False
        self.settings.hidden_comments_detail = True

    def test_a_suspect_is_rechecked_with_detail_even_when_comments_look_normal(self):
        report = self.run_vis(tikhub_one_author_comment, tikhub_deleted_or_hidden_detail,
                              row=suspect(xhs_row(age_days=20)))
        [outcome] = report.outcomes
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertEqual(outcome.status, runner.STATUS_GONE)
        self.assertIn("待确认", self.tags(outcome))

    def test_a_suspect_that_opens_again_goes_back_to_normal(self):
        report = self.run_vis(tikhub_ok_comments, tikhub_ok_detail,
                              row=suspect(xhs_row(age_days=20)))
        [outcome] = report.outcomes
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertNotIn("疑似受限", outcome.fields.get(self.settings.fields.traffic_status, []))

    def test_a_normal_owner_rechecks_for_its_suspect_sibling(self):
        """同一篇登记在两行，去取的那一行是正常的、照抄的那一行是疑似受限：取的时候也补查
        detail，照抄的那一行不会只凭评论页被放回正常。"""
        owner = xhs_row("a", age_days=20)
        sibling = suspect(replace(owner, record_id="b"))
        report = self.run_vis(tikhub_one_author_comment, tikhub_deleted_or_hidden_detail,
                              rows_=[owner, sibling])
        self.assertEqual(self.paths(), ["comments", "detail"])
        by_id = {o.record_id: o for o in report.outcomes}
        self.assertEqual(by_id["a"].status, runner.STATUS_OK)
        self.assertTrue(by_id["a"].suspect)
        self.assertIn("疑似受限", self.tags(by_id["a"]))
        self.assertEqual(by_id["b"].status, runner.STATUS_GONE)

    def test_a_result_shared_from_an_earlier_table_is_not_taken_as_proof(self):
        """整次运行共用一个 FetchShare：前一张表的正常行只取了评论页，后一张表同一篇的疑似受限
        不吃那一份，自己取一次、带补查。"""
        share = runner.FetchShare()
        first = self.run_vis(tikhub_one_author_comment, tikhub_deleted_or_hidden_detail,
                             rows_=[xhs_row("a", age_days=20)], share=share)
        self.assertEqual(first.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(self.paths(), ["comments"])
        second = self.run_vis(tikhub_one_author_comment, tikhub_deleted_or_hidden_detail,
                              rows_=[suspect(replace(xhs_row("a", age_days=20), record_id="b"))],
                              share=share)
        self.assertEqual(self.paths(), ["comments", "comments", "detail"])
        self.assertEqual(second.outcomes[0].status, runner.STATUS_GONE)

    def test_a_recheck_without_tikhub_keeps_the_verdict(self):
        """补查用不了（这一轮 TikHub 倒了，没有 afford）：按没查成算，不凭评论页放回正常。"""
        calls = rows.plan_calls(xhs_row(age_days=20), self.settings, NOW)
        snapshot = analyze.Snapshot(platform="xhs", comment_count=1)
        runner._check_visibility(snapshot, calls, lambda c: self.fail("不该发请求"), None, None,
                                 recheck=True)
        self.assertTrue(snapshot.visibility_inconclusive)
        self.assertFalse(snapshot.visibility_answered)
        fresh = analyze.Snapshot(platform="xhs", comment_count=1)
        runner._check_visibility(fresh, calls, lambda c: self.fail("不该发请求"), None, None)
        self.assertFalse(fresh.visibility_inconclusive)

    def test_with_both_switches_off_comments_still_decide(self):
        """两个开关都关着就是没有这套检查：疑似受限照旧凭评论页回到正常，不多查。"""
        self.settings.hidden_comments_detail = False
        report = self.run_vis(tikhub_ok_comments, lambda: self.fail("开关都关着不该查"),
                              row=suspect(xhs_row(age_days=20)))
        self.assertEqual(self.paths(), ["comments"])
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)

    def test_a_normal_row_is_not_charged_for_a_detail(self):
        report = self.run_vis(tikhub_ok_comments, lambda: self.fail("正常的行不该多查"),
                              row=xhs_row(age_days=20))
        self.assertEqual(self.paths(), ["comments"])
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)


class TestOtherAnswers(VisibilityTest):
    def test_a_visible_post_gets_no_extra_words(self):
        report = self.run_vis(tikhub_ok_comments, tikhub_ok_detail)
        [outcome] = report.outcomes
        self.assertNotIn(self.settings.tags.risk, self.tags(outcome))
        self.assertNotIn("详情接口", self.reason(outcome))
        self.assertNotIn("对外", self.reason(outcome))

    def test_the_placeholder_still_means_risk(self):
        """2026-09-14 那种「Note is not available」占位：上游自己的审核标记，和以前一样打风控中。"""
        report = self.run_vis(tikhub_ok_comments, tikhub_hidden_detail)
        [outcome] = report.outcomes
        self.assertIn(self.settings.tags.risk, self.tags(outcome))
        self.assertIn("Note is not available", self.reason(outcome))

    def test_an_empty_shell_is_still_convicted_with_the_planned_call(self):
        """评论页是空壳、detail 也查不到：照旧一轮判已失效，确认用的就是计划里那一次。"""
        report = self.run_vis(tikhub_empty_shell, tikhub_deleted_or_hidden_detail)
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_GONE)
        self.assertIn("待确认", self.tags(outcome))
        self.assertEqual(self.paths(), ["comments", "detail"])

    def test_count_but_no_comments_reuses_the_planned_call(self):
        """「有数没条」那条窄路（HIDDEN_COMMENTS_DETAIL）不再多发：用计划里那一次。"""
        report = self.run_vis(tikhub_count_but_no_comments, tikhub_deleted_or_hidden_detail)
        [outcome] = report.outcomes
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        self.assertIn(self.settings.tags.suspect, self.tags(outcome))
        self.assertNotIn(self.settings.tags.risk, self.tags(outcome))
        self.assertTrue(self.reason(outcome).startswith("⚠ 评论接口报 1 条评论却一条都不给"))

    def test_a_bare_404_is_not_taken_as_a_missing_note(self):
        report = self.run_vis(tikhub_ok_comments, lambda: tikhub_err(404, "Not Found"))
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertIn("没查成（gone/", self.reason(outcome))

    def test_a_rate_limited_check_does_not_push_the_row_to_the_next_round(self):
        """每一行都多了这一次 detail：它被限流不能把已经到手的评论页一起扔掉。"""
        report = self.run_vis(tikhub_ok_comments, lambda: tikhub_err(429, "请求过于频繁"))
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertEqual(outcome.fields[self.settings.fields.comment_count], 150)
        self.assertNotIn(self.settings.tags.risk, self.tags(outcome))
        self.assertIn("没查成（rate_limit/", self.reason(outcome))

    def test_every_row_of_a_shared_post_gets_the_verdict(self):
        """同一篇登记在两行：只取一次，两行各按自己的计数走（都是第 1 次）。"""
        first = xhs_row("a", age_days=37)
        second = replace(first, record_id="b")
        report = self.run_vis(tikhub_no_comments_yet, tikhub_deleted_or_hidden_detail,
                              rows_=[first, second])
        self.assertEqual(self.paths(), ["comments", "detail"])
        for outcome in report.outcomes:
            self.assertEqual(outcome.status, runner.STATUS_OK)
            self.assertTrue(outcome.suspect)
            self.assertIn(self.settings.tags.suspect, self.tags(outcome))
            self.assertNotIn(self.settings.tags.risk, self.tags(outcome))


class TestRecheckInAnHour(unittest.TestCase):
    """疑似受限的行 1 小时后复查（rows.Row.is_due），不等分层间隔。"""

    def setUp(self):
        self.settings = Settings()

    def row(self, *, age_days, checked_hours_ago, status=runner.STATUS_OK, strikes=1,
            tags=("疑似受限",)):
        from datetime import timedelta
        checked = NOW - timedelta(hours=checked_hours_ago)
        return replace(xhs_row(age_days=age_days), refresh_status=status,
                       current_tags=list(tags),
                       consecutive_failures=strikes,
                       last_updated_ms=int(checked.timestamp() * 1000))

    def test_a_suspect_is_due_after_an_hour_not_after_its_tier(self):
        self.assertFalse(self.row(age_days=20, checked_hours_ago=0.5).is_due(self.settings, NOW))
        self.assertTrue(self.row(age_days=20, checked_hours_ago=1.1).is_due(self.settings, NOW))
        # 旧版巡查状态=疑似受限照样 1 小时复查
        legacy = self.row(age_days=20, checked_hours_ago=1.1, status=runner.STATUS_SUSPECT, tags=())
        self.assertTrue(legacy.is_due(self.settings, NOW))
        # 选项未建、流量状态没落上疑似受限，但巡查状态=正常 且 连续失败次数=1：照样 1 小时复查
        no_opt = self.row(age_days=20, checked_hours_ago=1.1, status=runner.STATUS_OK, strikes=1, tags=())
        self.assertTrue(no_opt.is_due(self.settings, NOW))
        normal = self.row(age_days=20, checked_hours_ago=1.1, status=runner.STATUS_OK, strikes=0, tags=())
        self.assertFalse(normal.is_due(self.settings, NOW))

    def test_an_archived_post_queued_by_hand_gets_its_second_look(self):
        """运营勾排队刷新查一篇 100 天的老帖，第一次查不到：1 小时后机器自己补第二次。"""
        self.assertTrue(self.row(age_days=100, checked_hours_ago=1.1).is_due(self.settings, NOW))
        self.assertFalse(self.row(age_days=100, checked_hours_ago=0.5).is_due(self.settings, NOW))

    def test_dispatch_priority_uses_the_hour_too(self):
        """积压时按逾期排队：疑似受限的行按 1 小时算逾期，不按分层间隔（老帖 72 小时）排到最后。"""
        waiting = self.row(age_days=20, checked_hours_ago=2)
        self.assertAlmostEqual(waiting.overdue_hours(self.settings, NOW), 1.0, places=3)
        archived = self.row(age_days=100, checked_hours_ago=2)
        self.assertAlmostEqual(archived.overdue_hours(self.settings, NOW), 1.0, places=3)
        normal = self.row(age_days=20, checked_hours_ago=2, status=runner.STATUS_OK, strikes=0, tags=())
        self.assertLess(normal.overdue_hours(self.settings, NOW), 0)

    def test_old_suspicions_on_archived_posts_are_left_alone(self):
        self.assertFalse(self.row(age_days=100, checked_hours_ago=30).is_due(self.settings, NOW))
        convicted = self.row(age_days=100, checked_hours_ago=1.1, status=runner.STATUS_GONE,
                             strikes=2, tags=("待确认",))
        self.assertFalse(convicted.is_due(self.settings, NOW))


class TestTheOldDeadTagName(unittest.TestCase):
    """2026-12-09 起失效标签叫「待确认」，以前叫「链接失效」。"""

    def setUp(self):
        self.tags = Settings().tags

    def test_both_names_count_as_dead(self):
        self.assertTrue(self.tags.has_dead(["链接失效"]))
        self.assertTrue(self.tags.has_dead(["无水花", "待确认"]))
        self.assertFalse(self.tags.has_dead(["无水花", "风控中"]))

    def test_the_old_name_is_replaced_on_the_next_conviction(self):
        from xhsearch import tags as tags_mod
        merged = tags_mod.merge(["爆贴", "链接失效"], ["爆贴", "待确认"], self.tags.namespace(),
                                known_options=["爆贴", "待确认", "链接失效", "风控中"],
                                exclusive=(self.tags.heat_tiers(), self.tags.dead_group()),
                                sticky=self.tags.sticky())
        self.assertEqual(set(merged.final), {"爆贴", "待确认"})

    def test_the_old_name_stays_until_the_new_option_exists(self):
        """表里还没建「待确认」这个选项：旧的「链接失效」先留着，不能一下子什么都没有。"""
        from xhsearch import tags as tags_mod
        merged = tags_mod.merge(["爆贴", "链接失效"], ["爆贴", "待确认"], self.tags.namespace(),
                                known_options=["爆贴", "链接失效", "风控中"],
                                exclusive=(self.tags.heat_tiers(), self.tags.dead_group()),
                                sticky=self.tags.sticky())
        self.assertEqual(merged.final, ["爆贴", "链接失效"])
        self.assertEqual(merged.dropped_unknown, ["待确认"])

    def test_a_post_that_comes_back_loses_the_old_name_too(self):
        from xhsearch import tags as tags_mod
        merged = tags_mod.merge(["爆贴", "链接失效"], ["爆贴"], self.tags.namespace(),
                                exclusive=(self.tags.heat_tiers(), self.tags.dead_group()),
                                sticky=self.tags.sticky())
        self.assertEqual(merged.final, ["爆贴"])


def _old_comment(cid, nickname, content, t, **extra):
    """线上老帖评论页里的一条（2026-12-09 原样取回，昵称、用户 id 换成占位）。"""
    return {"id": cid, "content": content, "like_count": 0, "show_tags": [], "hidden": False,
            "status": 0, "sub_comment_count": 0, "sub_comments": [], "score": 0,
            "user": {"nickname": nickname, "userid": "u-" + nickname[-1]},
            "show_type": "common", "show_tags_v2": [], "note_id": "6a94f9e1000000000502b165",
            "time": t, "comment_type": 0, **extra}


def _real(request_id, data) -> transport.Response:
    return transport.Response(200, "application/json", json.dumps(
        {"code": 200, "request_id": request_id, "data": data}, ensure_ascii=False), request_id)


def tikhub_old_post_no_comments() -> transport.Response:
    """线上老帖（发布 2460 小时、0 评论）的评论页原文：英文的「No comments yet」，
    评论数 0，排序方式只有一种。和一篇没人评论的正常帖没有区别。"""
    return _real("th-1", {"code": 0, "success": True, "msg": "", "version": "v1", "data": {
        "comment_count": 0, "comment_count_l1": 0, "comments": [], "has_more": False,
        "guide_info": {"type": "objective_empty", "content": "No comments yet",
                       "button": "Be the first to comment"},
        "cursor": "{\"index\":2}", "user_id": "author-id",
        "all_sort_strategies": [{"type": "default", "optional_name": "Default",
                                 "suffix_name": ""}],
        "current_sort_strategy": "default"}})


def tikhub_old_post_three_comments() -> transport.Response:
    """线上老帖（发布 2412 小时、3 条评论）的评论页原文：三条照常返回，带蓝词。"""
    text = "尽量送小巧一些的礼物 不要挑太占地方的大件儿 不喜欢的话真成负担了[捂脸R]"
    return _real("th-1", {"code": 0, "success": True, "msg": "", "version": "v1", "data": {
        "comments": [
            _old_comment("6a950e500000000015000105", "评论人A", text, 1788153425),
            _old_comment("6a950e47000000000201110e", "评论人A", text, 1788153415,
                         show_tags_v2=[{"text": "First comment", "style_id": "gray",
                                        "pos": "cmt_bottom", "type": "note_first"}]),
            _old_comment("6a963816000000001402d98e", "评论人B",
                         "如果是送领导或者长辈，颜色最好保守一点。我买 #西屋[搜索高亮]# 也是选了"
                         "最普通的深咖色，虽然没那么抢眼，但放在客厅里看着很稳重，也比较耐脏。",
                         1788229654, score=-1000, status=-2,
                         hash_tags=[{"name": "西屋", "type": "搜索高亮", "disable_jump": False,
                                     "link": "xhsdiscover://search/result?keyword=..."}]),
        ],
        "cursor": "{\"index\":2}", "user_id": "author-id",
        "all_sort_strategies": [
            {"type": "default", "optional_name": "Default", "suffix_name": ""},
            {"type": "latest_v2", "optional_name": "Latest", "suffix_name": ""},
            {"type": "like_count", "optional_name": "Most liked", "suffix_name": ""}],
        "current_sort_strategy": "default", "comment_count": 3, "comment_count_l1": 3,
        "has_more": False}})


def tikhub_old_post_detail() -> transport.Response:
    """两篇线上老帖的 detail 原文（一字不差，两篇相同）。"""
    return _real("th-2", {"code": 0, "data": [], "msg": "该笔记已被用户删除或隐藏，无法查看",
                          "success": True, "version": "v3"})


class TestOldPostsFromProduction(VisibilityTest):
    """2026-12-09 运营报来两篇老帖：线上巡查只写「无水花」，没报错。用当天取回的
    原始响应跑一遍：两篇第一次都是巡查状态正常 + 流量状态打「疑似受限」，诊断第一句就是查不到。"""

    def check(self, comments, age_hours, count):
        report = self.run_vis(comments, tikhub_old_post_detail,
                              row=xhs_row(age_days=age_hours / 24))
        [outcome] = report.outcomes
        f, t = self.settings.fields, self.settings.tags
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        self.assertIn(t.suspect, self.tags(outcome))
        self.assertNotIn(t.risk, self.tags(outcome))
        self.assertNotIn(t.link_dead, self.tags(outcome))
        self.assertEqual(outcome.fields[f.comment_count], count)
        reason = self.reason(outcome)
        # 2026-12-09 运营要的：这句放最前面，和常规帖子一眼分开；发布多久放后面。
        self.assertTrue(reason.startswith("⚠ 评论接口照常回答，详情接口却查不到这篇笔记"), reason)
        self.assertLess(reason.index("详情接口却查不到"),
                        reason.index(f"发布 {age_hours} 小时评论数仍只有 {count}"))
        self.assertAlmostEqual(report.cost_yuan, 2 * TIKHUB_XHS)

    def test_old_post_with_no_comments(self):
        self.check(tikhub_old_post_no_comments, 2460, 0)

    def test_old_post_with_three_comments(self):
        self.check(tikhub_old_post_three_comments, 2412, 3)


class TestSuspectInTrafficStatus(unittest.TestCase):
    """2026-12-10：疑似受限放进「流量状态」、巡查状态保持「正常」后，schema / 看板 / 待办 /
    日报 / 搜索试跑 / gone_history 全链路都能认出来（同时兼容旧版巡查状态=疑似受限）。"""

    def test_schema_expects_suspect_in_traffic_status_not_refresh_status(self):
        from xhsearch import schema
        settings = Settings()
        by_name = {col: opts for col, _t, _tn, opts, _n in schema.expected_schema(settings)}
        self.assertIn("疑似受限", by_name[settings.fields.traffic_status])
        self.assertIn("待确认", by_name[settings.fields.traffic_status])
        self.assertNotIn("疑似受限", by_name[settings.fields.refresh_status])

    def test_board_summary_visibility_and_gone_history_recognize_suspect_tag(self):
        from xhsearch import board, summary, visibility
        from tools import gone_history
        settings = Settings()
        # 待办原因
        r = suspect(xhs_row(age_days=10))
        reasons = summary._todo_reasons(r, settings, refresh_status=runner.STATUS_OK,
                                        negative_status="", stale=False)
        self.assertEqual(reasons, ["疑似受限"])
        # 日报 suspect_rows 与流量看板
        rr = summary.ReportRow(
            record_id="rec1", post_key="xhs:n1", last_checked_ms=1796100000000,
            successfully_checked=True, negative_found=False, negative_digest_count=None,
            negative_count_lower_bound=False, label="标题",
            tags=["无水花", "疑似受限"], refresh_status=runner.STATUS_OK,
            platform="xhs", publish_ms=1796000000000, comment_count=5)
        proj = summary.ProjectSnapshot(
            app_token="app1", table_id="tbl1", label="项目A", report_rows=[rr],
            report_tags_available=True, report_checked_available=True)
        flags = summary.report_flags(proj, settings)
        self.assertEqual(flags["suspect"], 1)
        missing_tags = summary.ProjectSnapshot(
            app_token="app1", table_id="tbl1", label="项目A", report_rows=[rr],
            report_tags_available=False, report_checked_available=True)
        self.assertIsNone(summary.report_flags(missing_tags, settings)["suspect"])
        posts = board.posts_of(proj, settings)
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].dead, runner.STATUS_SUSPECT)
        self.assertTrue(posts[0].has(board.CAT_SUSPECT))
        self.assertTrue(posts[0].has(board.CAT_DEAD))
        # 搜索试跑跳过疑似受限
        self.assertTrue(r.is_suspect)
        # gone_history 识别流量状态=疑似受限（巡查状态=正常）
        finding = gone_history.classify("项目A", "rec1", runner.STATUS_OK, 1,
                                        1796100000000, "diag", "xhs", 72, tags=("疑似受限",))
        self.assertIsNotNone(finding)
        self.assertEqual(finding.kind, "疑似受限")

    def test_missing_suspect_option_preserves_legacy_status_on_archived_inconclusive(self):
        """Codex P2 回归：老表「流量状态」还没建「疑似受限」选项时，已归档的旧版疑似受限行
        复查没查成、计数清零，巡查状态必须保持「疑似受限」，不能同时丢掉标签和巡查状态。"""
        from xhsearch import summary
        settings = Settings()
        settings.visibility_check = True
        settings.detail_within_days = 0
        row = legacy_suspect(xhs_row(age_days=37))
        calls = []

        def fake_get(url, headers=None, params=None, timeout=None):
            calls.append(url)
            if "get_note_comments" in url:
                return tikhub_no_comments_yet()
            return tikhub_err(400, "请求失败，请重试")

        old_options = ["观察中", "无水花", "评估中", "爆贴", "大爆", "风控中", "疑似限流", "待确认"]
        with mock.patch.object(runner.transport, "get", side_effect=fake_get):
            report = runner.refresh([row], TIKHUB_ONLY, settings, now=NOW,
                                    known_options=old_options)
        [outcome] = report.outcomes
        f = settings.fields
        self.assertEqual(outcome.status, runner.STATUS_SUSPECT)
        self.assertEqual(outcome.fields[f.refresh_status], runner.STATUS_SUSPECT)
        self.assertEqual(outcome.fields[f.consecutive_failures], 0)
        # 落表后的行依然是未决嫌疑，且照常进待办
        written = replace(row, refresh_status=outcome.status, consecutive_failures=0,
                          current_tags=outcome.fields.get(f.traffic_status, row.current_tags))
        self.assertTrue(written.has_unresolved_verdict(settings))
        self.assertIn("疑似受限", summary._todo_reasons(
            written, settings, refresh_status=written.refresh_status,
            negative_status="", stale=False))

    def test_report_row_successfully_checked_excludes_failed_first_strike_fetch(self):
        """Codex P2 回归：第 1 次取数失败（巡查状态=正常 + 流量状态=疑似受限，但评论数观测时间
        没跟最近检查时间一起推进）不算 successfully_checked；评论页读到了、只是 detail 查不到的
        （评论数观测时间 == 最近检查时间）和普通正常行照常算 successfully_checked。"""
        from xhsearch import summary
        settings = Settings()
        f = settings.fields
        t_old, t_now = 1796000000000, 1796100000000
        # 1) 评论页没取到（非权威 GONE 第 1 击）：评论数观测时间停在旧时刻 → False
        failed_row = replace(suspect(xhs_row(age_days=10)), last_updated_ms=t_now)
        rr_failed = summary._report_row(
            failed_row, {f.refresh_status: runner.STATUS_OK, f.count_observed_at: t_old},
            settings, reasons=["疑似受限"], now=NOW)
        self.assertFalse(rr_failed.successfully_checked)
        # 1b) 没建评论数观测时间列时，第 1 击也保守不算 successfully_checked
        rr_no_obs = summary._report_row(
            failed_row, {f.refresh_status: runner.STATUS_OK},
            settings, reasons=["疑似受限"], now=NOW)
        self.assertFalse(rr_no_obs.successfully_checked)
        # 2) 评论页读到了、detail 查不到：评论数观测时间 == 最近检查时间 → True
        rr_read = summary._report_row(
            failed_row, {f.refresh_status: runner.STATUS_OK, f.count_observed_at: t_now},
            settings, reasons=["疑似受限"], now=NOW)
        self.assertTrue(rr_read.successfully_checked)
        # 3) 普通正常行（即使老表没建评论数观测时间列）→ True
        ok_row = replace(xhs_row(age_days=10), refresh_status=runner.STATUS_OK,
                         consecutive_failures=0, last_updated_ms=t_now)
        rr_ok = summary._report_row(
            ok_row, {f.refresh_status: runner.STATUS_OK}, settings, reasons=[], now=NOW)
        self.assertTrue(rr_ok.successfully_checked)


class TestPlanAndMoney(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()
        self.settings.detail_within_days = 0

    def detail_planned(self, row):
        return any(c.platform == "xhs" and c.purpose == "detail"
                   for c in rows.plan_calls(row, self.settings, NOW))

    def test_off_by_default(self):
        self.assertFalse(Settings().visibility_check)
        self.assertFalse(self.detail_planned(xhs_row(age_days=1)))

    def test_on_means_every_age(self):
        self.settings.visibility_check = True
        for age in (0.1, 5, 37, 400):
            with self.subTest(age=age):
                self.assertTrue(self.detail_planned(xhs_row(age_days=age)))
        undated = replace(xhs_row(), publish_time_ms=None)
        self.assertTrue(self.detail_planned(undated))

    def test_it_only_adds_one_detail_even_with_the_day_window(self):
        self.settings.visibility_check = True
        self.settings.detail_within_days = 7
        details = [c for c in rows.plan_calls(xhs_row(age_days=1), self.settings, NOW)
                   if c.purpose == "detail"]
        self.assertEqual(len(details), 1)

    def test_douyin_is_unchanged(self):
        douyin = rows.Row(record_id="d", link_cell="https://www.douyin.com/video/7300000000000000000")
        before = rows.plan_calls(douyin, self.settings, NOW)
        self.settings.visibility_check = True
        self.assertEqual(rows.plan_calls(douyin, self.settings, NOW), before)

    def test_a_row_costs_two_calls(self):
        self.settings.visibility_check = True
        self.assertAlmostEqual(
            rows.estimate_yuan([xhs_row()], self.settings, NOW, keys=TIKHUB_ONLY),
            2 * TIKHUB_XHS)

    def test_the_window_helper(self):
        self.assertEqual(self.settings.xhs_detail_window_days(), 0.0)
        self.settings.detail_within_days = 7
        self.assertEqual(self.settings.xhs_detail_window_days(), 7.0)
        self.settings.visibility_check = True
        self.assertEqual(self.settings.xhs_detail_window_days(), float("inf"))

    def test_the_cost_estimator_counts_it(self):
        from tools import estimate_cost
        lean = estimate_cost.estimate(20, 1.0, self.settings)
        self.settings.visibility_check = True
        full = estimate_cost.estimate(20, 1.0, self.settings)
        # 全是小红书：每次巡查一次评论 + 一次 detail，调用数正好翻倍。
        self.assertAlmostEqual(full["calls_per_day"], 2 * lean["calls_per_day"], places=6)

    def test_the_env_switch(self):
        with mock.patch.dict(os.environ, {"VISIBILITY_CHECK": "1"}):
            self.assertTrue(cli.build_settings().visibility_check)
        with mock.patch.dict(os.environ, {"VISIBILITY_CHECK": "0"}):
            self.assertFalse(cli.build_settings().visibility_check)


if __name__ == "__main__":
    unittest.main()
