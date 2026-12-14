"""小红书详情：app_v2 没查成时换网页那一代（web_v3/fetch_note_detail）补一次。

运营定的顺序（2026-12-11）：主接口 app_v2 → 网页接口 web_v3 → 两个都不行，才在诊断里
提示要不要开 SocialDataX 备用通道（它少置顶等字段，不自动切）。

起因：2026-12-11 北京时间 11:20 起 app_v2 详情对每篇帖都回 HTTP 400（不扣费），可见性检查
整段没查成。同一天实测 web_v3 是好的，公开 / 私密 / 删除三种分得开（docs/供应商对比.md 8.4）：
code 0 / -510001「当前内容无法展示」/ -510000「笔记不存在」。它光给笔记 ID 不行，要分享短链
或带 xsec_token 的长链，不然回 300031 照扣钱——凑不出就不发。
"""

from __future__ import annotations

import json
import unittest
from dataclasses import replace

from xhsearch import links, providers, rows, runner, transport
from xhsearch.protocol import Failure

from tests.test_failover import (
    KEYS, NOW, note_id, sdx_ok_comments, sdx_ok_detail, tikhub_err, tikhub_ok_detail,
)
from tests.test_visibility_check import (
    FIRST_STRIKE, TIKHUB_ONLY, TIKHUB_XHS, VisibilityTest, tikhub_one_author_comment,
)

TOKEN = "ABtokenFromShareLink1234567890abcdefghijklmn="


def token_row(record_id="rec1", *, age_days=37) -> rows.Row:
    row = rows.Row(
        record_id=record_id,
        link_cell=(f"https://www.xiaohongshu.com/discovery/item/{note_id(record_id)}"
                   f"?xsec_token={TOKEN}&xsec_source=app_share"),
        publish_time_ms=int((NOW.timestamp() - age_days * 86400) * 1000),
    )
    return row


def short_row(record_id="rec1", *, age_days=37) -> rows.Row:
    """表里贴的是分享文案（短链），「作品ID」已经记着展开出来的 ID。"""
    link = "https://xhslink.cn/o/AbCdEf123"
    return rows.Row(
        record_id=record_id,
        link_cell=f"什么样的留学顾问 {link} 把这段复制好，然后去【小红书】就能看笔记。",
        publish_time_ms=int((NOW.timestamp() - age_days * 86400) * 1000),
        resolved_id_cell=f"{note_id(record_id)} ← {link}",
    )


def bare_row(record_id="rec1", *, age_days=37) -> rows.Row:
    """不带 xsec_token 的长链：网页详情用不了。"""
    return rows.Row(
        record_id=record_id,
        link_cell="https://www.xiaohongshu.com/explore/" + note_id(record_id),
        publish_time_ms=int((NOW.timestamp() - age_days * 86400) * 1000),
    )


def web_ok(comment_count="1") -> transport.Response:
    """web_v3 公开帖（实测形态，互动数是字符串）。"""
    return transport.Response(200, "application/json", json.dumps({
        "code": 200, "request_id": "th-web", "data": {
            "ok": True, "status": 200, "code": 0, "success": True, "msg": "成功",
            "data": {"items": [{"model_type": "note", "note_card": {
                "note_id": "x", "title": "t", "interact_info": {
                    "comment_count": comment_count, "liked_count": "55",
                    "collected_count": "33", "share_count": "19"}}}],
                "current_time": 1797001839470}}},
        ensure_ascii=False), "th-web")


def web_code(code: int, msg: str) -> transport.Response:
    """web_v3 看不到 / 没 token（实测形态：success=false、data=null）。"""
    return transport.Response(200, "application/json", json.dumps({
        "code": 200, "request_id": "th-web", "data": {
            "ok": True, "success": False, "code": code, "data": None, "msg": msg}},
        ensure_ascii=False), "th-web")


def web_private() -> transport.Response:
    return web_code(-510001, "当前内容无法展示")


def web_deleted() -> transport.Response:
    return web_code(-510000, "笔记不存在")


def app_refused() -> transport.Response:
    """app_v2 详情 HTTP 200、里层说没成功（扣了钱的失败）。"""
    return transport.Response(200, "application/json", json.dumps({
        "code": 200, "data": {"code": 500, "success": False, "msg": "服务异常"}},
        ensure_ascii=False), "th-2")


class WebDetailTest(VisibilityTest):
    def run_three(self, *, comments, detail, web, row=None, keys=TIKHUB_ONLY, on_post=None):
        def answer(i):
            url = self.get_calls[i]
            if "get_note_comments" in url:
                return comments()
            if "web_v3/fetch_note_detail" in url:
                return web()
            return detail()
        return self.run_with(
            on_get=answer,
            on_post=on_post or (lambda i: self.fail("不该降级到备胎")),
            rows=[row or token_row()], keys=keys)

    def paths(self):
        return ["web" if "web_v3/fetch_note_detail" in url
                else "comments" if "get_note_comments" in url else "detail"
                for url in self.get_calls]


class TestOrder(WebDetailTest):
    def test_app_v2_ok_never_touches_web(self):
        report = self.run_three(comments=tikhub_one_author_comment, detail=tikhub_ok_detail,
                                web=lambda: self.fail("主接口好的时候不该换网页接口"))
        [outcome] = report.outcomes
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertFalse(outcome.suspect)

    def test_app_v2_400_then_web_says_visible(self):
        """今天这种：app_v2 回 400（不扣费），网页接口查到了 → 这一轮可见性照常有结论。"""
        report = self.run_three(comments=tikhub_one_author_comment,
                                detail=lambda: tikhub_err(400, "请求失败，请重试。本次请求不会被扣费。"),
                                web=web_ok)
        [outcome] = report.outcomes
        self.assertEqual(self.paths(), ["comments", "detail", "web"])
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertFalse(outcome.suspect)
        self.assertNotIn("没查成", self.reason(outcome))
        # 400 不扣费：评论一次 + 网页详情一次。
        self.assertAlmostEqual(report.cost_yuan, 2 * TIKHUB_XHS)
        get = self.get_calls[2]
        self.assertIn("note_id=" + note_id("rec1"), get)
        self.assertIn("xsec_token=", get)

    def test_app_v2_400_then_web_private_is_a_first_strike(self):
        report = self.run_three(comments=tikhub_one_author_comment,
                                detail=lambda: tikhub_err(400, "请求失败，请重试"), web=web_private)
        [outcome] = report.outcomes
        self.assertTrue(outcome.suspect)
        self.assertIn(self.settings.tags.suspect, self.tags(outcome))
        self.assertNotIn(self.settings.tags.risk, self.tags(outcome))
        reason = self.reason(outcome)
        self.assertIn("当前内容无法展示", reason)
        self.assertIn(FIRST_STRIKE, reason)
        self.assertAlmostEqual(report.cost_yuan, 2 * TIKHUB_XHS)

    def test_app_v2_400_then_web_deleted_is_a_first_strike(self):
        report = self.run_three(comments=tikhub_one_author_comment,
                                detail=lambda: tikhub_err(400, "请求失败，请重试"), web=web_deleted)
        [outcome] = report.outcomes
        self.assertTrue(outcome.suspect)
        self.assertIn("笔记不存在", self.reason(outcome))

    def test_both_fail_says_so_and_asks_owner(self):
        report = self.run_three(comments=tikhub_one_author_comment,
                                detail=lambda: tikhub_err(400, "请求失败，请重试"),
                                web=lambda: tikhub_err(400, "请求失败，请重试"))
        [outcome] = report.outcomes
        self.assertEqual(self.paths(), ["comments", "detail", "web"])
        self.assertFalse(outcome.suspect)
        reason = self.reason(outcome)
        self.assertIn("想用详情接口确认这篇对外还看不看得到，没查成（transport/", reason)
        self.assertIn("网页详情接口也没查成（transport/", reason)
        self.assertIn(runner.BACKUP_HINT, reason)
        # 进「诊断信息」的这句不叫人自己开备用通道、不写第三方名字：一直这样就截图发 owner。
        self.assertIn("一直这样的话，截图发 owner", reason)
        for gone in ("备用通道", "SocialDataX", "打开"):
            self.assertNotIn(gone, reason)
        self.assertAlmostEqual(report.cost_yuan, TIKHUB_XHS)   # 两个 400 都不扣费

    def test_web_no_token_is_not_gone(self):
        """没带 / 不认 xsec_token（300031「未传 xsec_token」）：这一轮没查成，不算查不到。
        同一个码的另一句「当前笔记暂时无法浏览」是数据通道看不到这篇，见 test_restricted_not_risk。"""
        report = self.run_three(comments=tikhub_one_author_comment,
                                detail=lambda: tikhub_err(400, "请求失败，请重试"),
                                web=lambda: web_code(300031, "未传 xsec_token"))
        [outcome] = report.outcomes
        self.assertFalse(outcome.suspect)
        self.assertIn("no_xsec_token", self.reason(outcome))

    def test_with_backup_on_web_still_comes_first(self):
        """备胎开着（运营自己打开的）：顺序是 app_v2 → 网页接口 → 备胎。"""
        posts = []
        report = self.run_three(comments=tikhub_one_author_comment,
                                detail=lambda: tikhub_err(400, "请求失败，请重试"),
                                web=lambda: tikhub_err(400, "请求失败，请重试"),
                                keys=KEYS,
                                on_post=lambda i: posts.append(i) or sdx_ok_detail())
        [outcome] = report.outcomes
        self.assertEqual(self.paths(), ["comments", "detail", "web"])
        self.assertEqual(len(posts), 1)
        self.assertFalse(outcome.suspect)


class TestContractWatch(WebDetailTest):
    """网页接口改版（收了钱、回的东西认不出来）也要让看门狗数到（Codex 审查 PR 163）。

    app_v2 那一次是 400、不扣钱，看门狗原本只看它，数不到网页那一次的扣费失败；
    备胎开着的部署就会每行付两家的钱，一直停不下来。
    """

    def drift(self) -> transport.Response:
        return transport.Response(200, "application/json", json.dumps({
            "code": 200, "request_id": "th-web",
            "data": {"code": 0, "success": True, "data": {"items": []}}}), "th-web")

    def run_rows(self, count, *, keys):
        def answer(i):
            url = self.get_calls[i]
            if "get_note_comments" in url:
                return tikhub_one_author_comment()
            if "web_v3/fetch_note_detail" in url:
                return self.drift()
            return tikhub_err(400, "请求失败，请重试")

        def backup(i):
            return sdx_ok_comments() if "comment" in self.post_calls[i] else sdx_ok_detail()

        return self.run_with(on_get=answer, on_post=backup, keys=keys,
                             rows=[token_row(f"rec{n}") for n in range(1, count + 1)])

    def test_billed_web_drift_trips_the_watchdog_when_the_backup_is_on(self):
        """同平台的评论接口每行都好好的，也不能把网页详情的连续失败清零。"""
        limit = self.settings.safety.contract_failures_before_disable
        report = self.run_rows(limit + 2, keys=KEYS)
        self.assertEqual(report.contract_trips, [(providers.TIKHUB, "xhs", providers.DETAIL_WEB)])
        # 够数以后只停网页这一步：评论、app_v2 详情照旧走 TikHub，详情没查成直接备胎。
        self.assertEqual(self.paths(),
                         ["comments", "detail", "web"] * limit + ["comments", "detail"] * 2)
        self.assertEqual(len(self.post_calls), limit + 2)
        self.assertTrue(all("detail" in url for url in self.post_calls))
        self.assertIn("tikhub 的 xhs 网页详情接口连续返回认不出的响应", report.summary())
        self.assertTrue(all(o.status == runner.STATUS_OK for o in report.outcomes))

    def test_without_a_backup_it_keeps_trying(self):
        """没有备胎就不停（停了这一平台就没数据了），和 app_v2 自己改版时一样。"""
        limit = self.settings.safety.contract_failures_before_disable
        report = self.run_rows(limit + 1, keys=TIKHUB_ONLY)
        self.assertEqual(report.contract_trips, [])
        self.assertEqual(sum("web" == p for p in self.paths()), limit + 1)

    def test_a_good_web_answer_resets_the_count(self):
        limit = self.settings.safety.contract_failures_before_disable
        replies = iter([self.drift] * (limit - 1) + [web_ok] + [self.drift] * (limit - 1))

        def answer(i):
            url = self.get_calls[i]
            if "get_note_comments" in url:
                return tikhub_one_author_comment()
            if "web_v3/fetch_note_detail" in url:
                return next(replies)()
            return tikhub_err(400, "请求失败，请重试")

        report = self.run_with(
            on_get=answer, on_post=lambda i: sdx_ok_detail(), keys=KEYS,
            rows=[token_row(f"rec{n}") for n in range(1, 2 * limit)])
        self.assertEqual(report.contract_trips, [])
        self.assertEqual(sum("web" == p for p in self.paths()), 2 * limit - 1)

    def test_once_the_backup_is_gone_web_is_tried_again(self):
        """网页接口停了、后来备胎也停了（Key / 余额）：再躲着它，详情这一步就一家都不剩。
        和「没有备胎就不停」同一个道理，照旧试它。"""
        off = runner.Disabled({providers.scoped(providers.TIKHUB, "xhs", providers.DETAIL_WEB)})
        self.run_with(on_get=self.by_web(web_ok), on_post=lambda i: sdx_ok_detail(),
                      keys=KEYS, rows=[token_row()], disabled=off)
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertEqual(len(self.post_calls), 1, "备胎还在：网页接口照旧跳过")

        self.get_calls.clear()
        self.post_calls.clear()
        off.add(providers.SOCIALDATAX)
        report = self.run_with(on_get=self.by_web(web_ok),
                               on_post=lambda i: self.fail("备胎已经停了"),
                               keys=KEYS, rows=[token_row()], disabled=off)
        self.assertEqual(self.paths(), ["comments", "detail", "web"])
        self.assertFalse(report.outcomes[0].suspect)

    def by_web(self, web):
        def answer(i):
            url = self.get_calls[i]
            if "get_note_comments" in url:
                return tikhub_one_author_comment()
            if "web_v3/fetch_note_detail" in url:
                return web()
            return tikhub_err(400, "请求失败，请重试")
        return answer


def app_drift() -> transport.Response:
    """app_v2 详情 HTTP 200、成功信封，data 却是认不出的形状：扣了钱的 unexpected_shape。"""
    return transport.Response(200, "application/json",
                              json.dumps({"code": 200, "data": {"weird": 1}}), "th-2")


def comments_drift() -> transport.Response:
    """评论接口 HTTP 200、成功信封，data 却不是对象：扣了钱的 no_data。"""
    return transport.Response(200, "application/json",
                              json.dumps({"code": 200, "data": "upstream changed"}), "th-1")


SDX_XHS = 0.10


class TestOneEndpointDrifts(WebDetailTest):
    """同一平台上只有一个端点改版，另一个照常（2026-12 复现）。

    看门狗以前按（通道, 平台）数：同一行的评论接口一成功，就把详情刚记的那一笔清零，
    永远数不到门槛。备胎开着的部署 6 行付了 6 次 TikHub 详情 + 6 次备胎详情，一次都没停。
    现在一个端点一格，停也只停坏掉的那一步：评论照旧走 TikHub（置顶 / 作者 / IP 备胎不给）。
    """

    def run_rows(self, count, *, keys, comments=tikhub_one_author_comment, detail=app_drift,
                 **kwargs):
        def answer(i):
            url = self.get_calls[i]
            if "get_note_comments" in url:
                return comments()
            if "web_v3/fetch_note_detail" in url:
                self.fail("扣了钱的失败不该再换网页接口")
            return detail()

        def backup(i):
            return sdx_ok_comments() if "comment" in self.post_calls[i] else sdx_ok_detail()

        return self.run_with(on_get=answer, on_post=backup, keys=keys,
                             rows=[token_row(f"rec{n}") for n in range(1, count + 1)], **kwargs)

    def test_detail_drift_trips_detail_only(self):
        limit = self.settings.safety.contract_failures_before_disable
        report = self.run_rows(limit + 3, keys=KEYS)
        self.assertEqual(report.contract_trips, [(providers.TIKHUB, "xhs", "detail")])
        # 够数以后详情直接走备胎、不再付 TikHub；评论每行照旧走 TikHub。
        self.assertEqual(self.paths(), ["comments", "detail"] * limit + ["comments"] * 3)
        self.assertEqual(len(self.post_calls), limit + 3)
        self.assertTrue(all("comment" not in url for url in self.post_calls))
        self.assertTrue(all(o.status == runner.STATUS_OK for o in report.outcomes))
        self.assertAlmostEqual(report.cost_yuan,
                               (limit + 3 + limit) * TIKHUB_XHS + (limit + 3) * SDX_XHS)
        # 停了以后直接走备胎不算「降级」：降级率是看主通道健康度的那个数。
        self.assertEqual(report.failovers, limit)
        summary = report.summary()
        self.assertIn("tikhub 在 xhs 的详情接口上连续返回认不出的响应", summary)
        self.assertIn("本轮剩下的 xhs 行详情直接走备胎，别的接口不跟着停", summary)

    def test_without_a_backup_nothing_is_switched_off(self):
        limit = self.settings.safety.contract_failures_before_disable
        report = self.run_rows(limit + 3, keys=TIKHUB_ONLY)
        self.assertEqual(report.contract_trips, [])
        self.assertEqual(self.paths(), ["comments", "detail"] * (limit + 3))
        self.assertEqual(self.post_calls, [])
        self.assertFalse(report.fatal)

    def test_comments_drift_trips_comments_only(self):
        """反过来也一样：评论接口改版、详情照常，停评论，详情留在 TikHub。"""
        limit = self.settings.safety.contract_failures_before_disable
        report = self.run_rows(limit + 2, keys=KEYS, comments=comments_drift,
                               detail=tikhub_ok_detail)
        self.assertEqual(report.contract_trips, [(providers.TIKHUB, "xhs", "comments")])
        self.assertEqual(self.paths(), ["comments", "detail"] * limit + ["detail"] * 2)
        self.assertEqual(len(self.post_calls), limit + 2)
        self.assertTrue(all("comment" in url for url in self.post_calls))
        self.assertIn("本轮剩下的 xhs 行评论直接走备胎，别的接口不跟着停", report.summary())

    def test_once_the_backup_is_gone_detail_goes_back_to_tikhub(self):
        """详情停了、后来备胎也停了（Key / 余额）：照旧打 TikHub，不能报成「没有通道」。"""
        off = runner.Disabled({providers.scoped(providers.TIKHUB, "xhs", "detail"),
                               providers.SOCIALDATAX})
        report = self.run_rows(2, keys=KEYS, detail=tikhub_ok_detail, disabled=off)
        self.assertEqual(self.paths(), ["comments", "detail"] * 2)
        self.assertEqual(self.post_calls, [])
        self.assertFalse(report.fatal)
        self.assertTrue(all(o.status == runner.STATUS_OK for o in report.outcomes))

    def test_budget_reserves_the_route_that_will_be_taken(self):
        """预算预留（悲观口径）和 _call 实际走的一样：详情停了就不再为 TikHub 详情留钱。"""
        row = token_row()

        def worst(keys, *off):
            return rows.estimate_yuan([row], self.settings, NOW, keys=keys,
                                      disabled=runner.Disabled(set(off)), worst_case=True)

        detail_off = providers.scoped(providers.TIKHUB, "xhs", "detail")
        self.assertAlmostEqual(worst(KEYS) - worst(KEYS, detail_off), TIKHUB_XHS)
        self.assertAlmostEqual(worst(KEYS, detail_off, providers.SOCIALDATAX),
                               worst(TIKHUB_ONLY))


class TestSharedNote(WebDetailTest):
    def test_tokenless_row_first_does_not_hide_the_share_link(self):
        """同一篇先登记了不带 token 的长链、后登记了分享链接（Codex 审查 PR 163）：
        带链接的那一行自己去取、换网页详情查到了私密，不照抄前一行的「没查成」。"""
        def answer(i):
            url = self.get_calls[i]
            if "get_note_comments" in url:
                return tikhub_one_author_comment()
            if "web_v3/fetch_note_detail" in url:
                return web_private()
            return tikhub_err(400, "请求失败，请重试")

        bare = bare_row("rec1")
        token = replace(token_row("rec1"), record_id="rec2")
        report = self.run_with(on_get=answer, on_post=lambda i: self.fail("不该降级到备胎"),
                               rows=[bare, token], keys=TIKHUB_ONLY)
        first, second = report.outcomes
        self.assertEqual(self.paths(), ["comments", "detail", "comments", "detail", "web"])
        self.assertFalse(first.suspect)
        self.assertIn("换不了网页详情接口", self.reason(first))
        self.assertTrue(second.suspect)
        self.assertIn("当前内容无法展示", self.reason(second))


class TestCallLimit(WebDetailTest):
    """MAX_CALLS_PER_RUN 记的是实际发出的请求：网页详情那一次也要先留出来（Codex 审查 PR 163）。"""

    def run_limited(self, limit):
        self.settings.budget.max_calls_per_run = limit
        return self.run_three(comments=tikhub_one_author_comment,
                              detail=lambda: tikhub_err(400, "请求失败，请重试"), web=web_ok)

    def test_not_enough_room_for_the_web_request_defers_the_row(self):
        report = self.run_limited(2)
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_DEFERRED)
        self.assertEqual(self.get_calls, [])

    def test_room_for_it_runs_as_usual(self):
        report = self.run_limited(3)
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertEqual(self.paths(), ["comments", "detail", "web"])

    def test_bare_link_reserves_no_web_request(self):
        """凑不出网页详情参数的行不会发它，也不为它留。"""
        self.settings.budget.max_calls_per_run = 2
        report = self.run_three(comments=tikhub_one_author_comment,
                                detail=lambda: tikhub_err(400, "请求失败，请重试"),
                                web=lambda: self.fail("凑不出参数就不该发"), row=bare_row())
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertEqual(self.paths(), ["comments", "detail"])

    def test_reserve_counts(self):
        from xhsearch.config import Settings
        settings = Settings()
        settings.visibility_check = True
        detail = next(c for c in rows.plan_calls(token_row(), settings, NOW)
                      if c.purpose == "detail")
        self.assertEqual(rows.web_detail_requests(detail, settings, KEYS, set()), 1)
        self.assertEqual(rows.web_detail_requests(detail, settings, {"socialdatax": "s"}, set()), 0)
        self.assertEqual(rows.web_detail_requests(detail, settings, KEYS, {"tikhub:xhs"}), 0)
        bare = next(c for c in rows.plan_calls(bare_row(), settings, NOW) if c.purpose == "detail")
        self.assertEqual(rows.web_detail_requests(bare, settings, KEYS, set()), 0)


class TestWhenNotToSwitch(WebDetailTest):
    def test_billed_app_v2_failure_does_not_pay_twice(self):
        """app_v2 HTTP 200 里层报错（扣了钱）：不再发网页详情，预算没给第二次 TikHub 留钱。"""
        report = self.run_three(comments=tikhub_one_author_comment, detail=app_refused,
                                web=lambda: self.fail("扣了钱的失败不该再换网页接口"))
        [outcome] = report.outcomes
        self.assertEqual(self.paths(), ["comments", "detail"])
        self.assertIn("没查成（unknown/inner_error）", self.reason(outcome))

    def test_link_without_token_cannot_switch(self):
        """不带 xsec_token 的长链：网页接口用不了，不发（发了也是 300031 白扣钱），说清为什么。"""
        report = self.run_three(comments=tikhub_one_author_comment,
                                detail=lambda: tikhub_err(400, "请求失败，请重试"),
                                web=lambda: self.fail("凑不出参数就不该发"), row=bare_row())
        [outcome] = report.outcomes
        self.assertEqual(self.paths(), ["comments", "detail"])
        reason = self.reason(outcome)
        self.assertIn("换不了网页详情接口", reason)
        self.assertNotIn(runner.BACKUP_HINT, reason)

    def test_short_link_goes_as_share_text(self):
        """分享短链（「作品ID」已记着 ID）：网页接口拿短链当 share_text，自己跟那一跳。"""
        report = self.run_three(comments=tikhub_one_author_comment,
                                detail=lambda: tikhub_err(400, "请求失败，请重试"),
                                web=web_ok, row=short_row())
        [outcome] = report.outcomes
        self.assertEqual(self.paths(), ["comments", "detail", "web"])
        self.assertIn("share_text=https%3A%2F%2Fxhslink.cn%2Fo%2FAbCdEf123", self.get_calls[2])
        self.assertFalse(outcome.suspect)
        # 评论、app_v2 详情照旧只用 ID：分享链接不进它们的请求。
        self.assertNotIn("xhslink", self.get_calls[0])
        self.assertNotIn("xhslink", self.get_calls[1])


class TestParsing(unittest.TestCase):
    def parse(self, response):
        return providers.get_provider(providers.TIKHUB).parse(
            "xhs", providers.DETAIL_WEB, response.status, response.content_type,
            response.body, response.request_id, "t-key")

    def test_visible(self):
        result = self.parse(web_ok("164"))
        self.assertEqual(result.data, {"like_count": 55, "collect_count": 33,
                                       "share_count": 19, "comment_count": 164})

    def test_private_and_deleted_are_definitive_gone_with_their_own_codes(self):
        private, deleted = self.parse(web_private()), self.parse(web_deleted())
        self.assertIs(private.kind, Failure.GONE)
        self.assertIs(deleted.kind, Failure.GONE)
        self.assertTrue(private.definitive and deleted.definitive)
        self.assertEqual((private.code, deleted.code), ("not_visible", "no_note"))

    def test_no_token_and_other_inner_errors_are_not_gone(self):
        self.assertEqual(self.parse(web_code(300031, "未传 xsec_token")).code, "no_xsec_token")
        other = self.parse(web_code(-1, "服务繁忙"))
        self.assertIs(other.kind, Failure.UNKNOWN)

    def test_unknown_success_shape_is_protocol_drift(self):
        response = transport.Response(200, "application/json", json.dumps({
            "code": 200, "data": {"code": 0, "success": True, "data": {"items": []}}}), "x")
        result = self.parse(response)
        self.assertIs(result.kind, Failure.TRANSPORT)
        self.assertEqual(result.code, "unexpected_shape")

    def test_odd_counts_become_none(self):
        result = self.parse(web_ok("1万+"))
        self.assertIsNone(result.data["comment_count"])


class TestParams(unittest.TestCase):
    def can(self, args):
        return providers.get_provider(providers.TIKHUB).can_handle("xhs", providers.DETAIL_WEB, args)

    def test_token_link_gives_id_and_token(self):
        args = {"note_id": "n1", providers.SHARE_URL:
                "https://www.xiaohongshu.com/explore/6afa73ed000000002b000178?xsec_token=T1"}
        self.assertEqual(providers._web_detail_params(args), {"note_id": "n1", "xsec_token": "T1"})

    def test_short_link_gives_share_text(self):
        args = {"note_id": "n1", providers.SHARE_URL: "https://xhslink.cn/o/AbC"}
        self.assertEqual(providers._web_detail_params(args), {"share_text": "https://xhslink.cn/o/AbC"})

    def test_bare_id_cannot(self):
        self.assertFalse(self.can({"note_id": "n1"}))

    def test_only_tikhub_takes_it(self):
        args = {"note_id": "n1", providers.SHARE_URL: "https://xhslink.cn/o/AbC"}
        self.assertTrue(self.can(args))
        self.assertFalse(providers.get_provider(providers.SOCIALDATAX).can_handle(
            "xhs", providers.DETAIL_WEB, args))

    def test_socialdatax_body_never_carries_the_share_link(self):
        request = providers.get_provider(providers.SOCIALDATAX).build(
            "s-key", "xhs", "detail", {"note_id": "n1", providers.SHARE_URL: "https://xhslink.cn/o/AbC"})
        self.assertNotIn("xhslink", request.body)


class TestRows(unittest.TestCase):
    def test_share_link_rides_along_and_is_not_in_the_fingerprint(self):
        """同一篇贴了两条 token 不一样的分享链接：主请求一样，一轮照样只付一次钱。"""
        from xhsearch.config import Settings
        settings = Settings()
        settings.visibility_check = True
        a = token_row("rec1")
        b = rows.Row(record_id="rec2", link_cell=a.link_cell.replace(TOKEN, "OtherToken"),
                     publish_time_ms=a.publish_time_ms)
        calls_a = rows.plan_calls(a, settings, NOW)
        calls_b = rows.plan_calls(b, settings, NOW)
        detail = next(c for c in calls_a if c.purpose == "detail")
        self.assertEqual(detail.arguments[providers.SHARE_URL], links.xhs_share_url(a.link_cell))
        self.assertEqual(rows.share_key(calls_a), rows.share_key(calls_b))

    def test_link_and_no_link_do_not_share(self):
        """同一篇，一行是不带 token 的长链、一行能换网页详情：不能共用一次取数。"""
        from xhsearch.config import Settings
        settings = Settings()
        settings.visibility_check = True
        bare = bare_row("rec1")
        token = replace(token_row("rec1"), record_id="rec2")
        self.assertNotEqual(rows.share_key(rows.plan_calls(bare, settings, NOW)),
                            rows.share_key(rows.plan_calls(token, settings, NOW)))

    def test_bare_link_has_no_share_link(self):
        from xhsearch.config import Settings
        settings = Settings()
        settings.visibility_check = True
        detail = next(c for c in rows.plan_calls(bare_row(), settings, NOW) if c.purpose == "detail")
        self.assertNotIn(providers.SHARE_URL, detail.arguments)


class TestLinks(unittest.TestCase):
    def test_share_url(self):
        self.assertEqual(links.xhs_share_url("看 xhslink.cn/o/AbC12 很火"), "https://xhslink.cn/o/AbC12")
        self.assertEqual(links.xhs_share_url("https://xhslink.com/o/5qLxFQDi3ZL 复制"),
                         "https://xhslink.com/o/5qLxFQDi3ZL")
        self.assertIsNone(links.xhs_share_url("https://www.xiaohongshu.com/explore/" + "a" * 24))
        self.assertIsNone(links.xhs_share_url("a" * 24))
        self.assertIsNone(links.xhs_share_url("https://evil.example/?u=xhslink.com/o/x"))

    def test_token(self):
        url = "https://www.xiaohongshu.com/explore/" + "a" * 24 + "?xsec_token=T1&xsec_source=app_share"
        self.assertEqual(links.xhs_token_in_url(url), "T1")
        self.assertIsNone(links.xhs_token_in_url("https://evil.example/?xsec_token=T1"))


if __name__ == "__main__":
    unittest.main()
