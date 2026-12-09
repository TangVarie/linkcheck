"""小红书可见性检查：每次巡查多调一次 detail，看这篇对外还打不打得开
（Settings.visibility_check / VISIBILITY_CHECK，runner._check_visibility）。

2026-12-09 用两篇测试帖实测（docs/待验证清单.md §8c）：
① 不留评论、发布后隐藏：评论接口回「还没有评论哦」，作者 id、排序策略都在；
② 留一条评论再隐藏：评论接口照常回那条评论。
两篇 detail 都说「该笔记已被用户删除或隐藏，无法查看」（data 为 []）。
评论接口和一篇正常帖一模一样，只有 detail 看得出。① 删掉之后评论接口也还是
正常形态，detail 回 400。
"""

from __future__ import annotations

import json
import os
import unittest
from dataclasses import replace
from unittest import mock

import cli
from xhsearch import rows, runner, transport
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


class TestTheTwoTestPosts(VisibilityTest):
    def test_hidden_with_no_comments_is_flagged(self):
        """测试帖 ①：以前巡查写「正常」（无水花），谁都看不出。"""
        report = self.run_vis(tikhub_no_comments_yet, tikhub_deleted_or_hidden_detail)
        [outcome] = report.outcomes
        f = self.settings.fields
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertIn(self.settings.tags.risk, self.tags(outcome))
        self.assertNotIn(self.settings.tags.link_dead, self.tags(outcome))
        reason = self.reason(outcome)
        self.assertIn("评论接口照常回答，详情接口却查不到这篇笔记", reason)
        self.assertIn("笔记已删除或对外不可见，别人打不开 → 风控中，请人工确认", reason)
        self.assertEqual(outcome.fields.get(f.consecutive_failures, 0), 0)
        self.assertAlmostEqual(report.cost_yuan, 2 * TIKHUB_XHS)

    def test_hidden_with_comments_showing_is_flagged(self):
        """测试帖 ②：评论照常显示、别人却打不开。评论数照常写。"""
        report = self.run_vis(tikhub_one_author_comment, tikhub_deleted_or_hidden_detail)
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertIn(self.settings.tags.risk, self.tags(outcome))
        self.assertEqual(outcome.fields[self.settings.fields.comment_count], 1)
        self.assertIn("详情接口却查不到这篇笔记", self.reason(outcome))

    def test_a_just_deleted_post_whose_detail_errors_is_only_noted(self):
        """① 删掉以后：评论接口还是正常形态，detail 回 400（不计费）。这一轮分不清
        是删了还是 TikHub 自己出错（它整段时间对每个请求都回过 400），只说一句。"""
        report = self.run_vis(tikhub_no_comments_yet, lambda: tikhub_err(400, "请求失败，请重试"))
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertNotIn(self.settings.tags.risk, self.tags(outcome))
        self.assertIn("想用详情接口确认这篇对外还看不看得到，没查成（transport/", self.reason(outcome))


class TestOtherAnswers(VisibilityTest):
    def test_a_visible_post_gets_no_extra_words(self):
        report = self.run_vis(tikhub_ok_comments, tikhub_ok_detail)
        [outcome] = report.outcomes
        self.assertNotIn(self.settings.tags.risk, self.tags(outcome))
        self.assertNotIn("详情接口", self.reason(outcome))
        self.assertNotIn("对外", self.reason(outcome))

    def test_a_flagged_post_that_opens_again_says_so(self):
        """风控中机器只加不摘：帖子恢复可见时得告诉运营可以摘了。"""
        row = replace(xhs_row(age_days=37), current_tags=[self.settings.tags.risk])
        report = self.run_vis(tikhub_ok_comments, tikhub_ok_detail, row=row)
        [outcome] = report.outcomes
        self.assertIn("详情接口查得到这篇笔记，对外打得开", self.reason(outcome))
        self.assertIn("确认后可以摘掉", self.reason(outcome))

    def test_the_placeholder_still_means_risk(self):
        """2026-09-14 那种「Note is not available」占位：和以前一样打风控中。"""
        report = self.run_vis(tikhub_ok_comments, tikhub_hidden_detail)
        [outcome] = report.outcomes
        self.assertIn(self.settings.tags.risk, self.tags(outcome))
        self.assertIn("Note is not available", self.reason(outcome))

    def test_an_empty_shell_is_still_convicted_with_the_planned_call(self):
        """评论页是空壳、detail 也查不到：照旧一轮判已失效，确认用的就是计划里那一次。"""
        report = self.run_vis(tikhub_empty_shell, tikhub_deleted_or_hidden_detail)
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_GONE)
        self.assertEqual(self.paths(), ["comments", "detail"])

    def test_count_but_no_comments_reuses_the_planned_call(self):
        """「有数没条」那条窄路（HIDDEN_COMMENTS_DETAIL）不再多发：用计划里那一次。"""
        report = self.run_vis(tikhub_count_but_no_comments, tikhub_deleted_or_hidden_detail)
        [outcome] = report.outcomes
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertIn(self.settings.tags.risk, self.tags(outcome))
        self.assertIn("评论接口报 1 条评论却一条都不给", self.reason(outcome))

    def test_a_bare_404_is_not_taken_as_a_missing_note(self):
        report = self.run_vis(tikhub_ok_comments, lambda: tikhub_err(404, "Not Found"))
        [outcome] = report.outcomes
        self.assertNotIn(self.settings.tags.risk, self.tags(outcome))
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
        """同一篇登记在两行：只取一次，两行都打风控中。"""
        first = xhs_row("a", age_days=37)
        second = replace(first, record_id="b")
        report = self.run_vis(tikhub_no_comments_yet, tikhub_deleted_or_hidden_detail,
                              rows_=[first, second])
        self.assertEqual(self.paths(), ["comments", "detail"])
        for outcome in report.outcomes:
            self.assertIn(self.settings.tags.risk, self.tags(outcome))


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
    原始响应跑一遍，两篇都该打「风控中」。"""

    def check(self, comments, age_hours, count):
        report = self.run_vis(comments, tikhub_old_post_detail,
                              row=xhs_row(age_days=age_hours / 24))
        [outcome] = report.outcomes
        f, t = self.settings.fields, self.settings.tags
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertIn(t.risk, self.tags(outcome))
        self.assertNotIn(t.link_dead, self.tags(outcome))
        self.assertEqual(outcome.fields[f.comment_count], count)
        reason = self.reason(outcome)
        self.assertIn(f"发布 {age_hours} 小时评论数仍只有 {count}", reason)
        self.assertIn("评论接口照常回答，详情接口却查不到这篇笔记", reason)
        self.assertAlmostEqual(report.cost_yuan, 2 * TIKHUB_XHS)

    def test_old_post_with_no_comments(self):
        self.check(tikhub_old_post_no_comments, 2460, 0)

    def test_old_post_with_three_comments(self):
        self.check(tikhub_old_post_three_comments, 2412, 3)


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
