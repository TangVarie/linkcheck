"""双通道降级：主通道倒下时，备胎顶上而不是整批停摆。

这一组测的是双通道**唯一真正值钱的地方**。省钱只是顺带的——一家挂了另一家
接着跑，才是把「半夜 Key 失效 = 一整晚的监控全丢」这个故障模式消掉。

关键的反面用例也在这里：**「笔记没了」绝不能触发降级**。那是行级结论不是
通道故障，换一家只会再花一次钱得到同一个答案。
"""

import hashlib
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from xhsearch import analyze, runner, transport
from xhsearch.config import Channels, Settings
from xhsearch.rows import Row

UTC = timezone.utc
NOW = datetime(2026, 8, 21, 12, 0, tzinfo=UTC)
KEYS = {"tikhub": "t-key", "socialdatax": "s-key"}


def tikhub_ok_comments(count=150) -> transport.Response:
    comments = [] if count == 0 else [
        {"content": "戳主页", "like_count": 9, "ip_location": "Shanghai",
         "show_tags_v2": [{"type": "user_top"}, {"type": "is_author"}],
         "user": {"nickname": "官号"}}
    ]
    return transport.Response(200, "application/json", json.dumps({
        "code": 200, "request_id": "th-1", "data": {
            "code": 0, "success": True, "data": {
                "comments": comments,
                "comment_count": count, "comment_count_l1": count,
                "all_sort_strategies": [{"type": "default"}], "user_id": "u9",
            },
        },
    }, ensure_ascii=False), "th-1")


def tikhub_ok_detail() -> transport.Response:
    return transport.Response(200, "application/json", json.dumps({
        "code": 200, "data": {"code": 0, "success": True, "data": [{"note_list": [{
            "liked_count": 500, "collected_count": 60, "shared_count": 7,
            "comments_count": 150, "in_censor": False}]}]},
    }), "th-2")


def tikhub_empty_shell() -> transport.Response:
    """TikHub 小红书评论接口对不存在的笔记回的空壳：无作者、无排序策略、无评论（实测形态）。"""
    return transport.Response(200, "application/json", json.dumps({
        "code": 200, "data": {"code": 0, "success": True, "data": {
            "comments": [], "comment_count": 0, "comment_count_l1": 0,
            "all_sort_strategies": [], "user_id": "",
        }},
    }), "th-gone")


def tikhub_dead_detail() -> transport.Response:
    """TikHub 小红书 detail 对不存在的笔记：data 直接是 []（实测，权威死讯 no_note）。"""
    return transport.Response(200, "application/json", json.dumps({
        "code": 200, "data": {"code": 0, "success": True, "data": []},
    }), "th-dead")


def tikhub_hidden_detail() -> transport.Response:
    """detail 只回「Note is not available」占位：对外不可见（2026-09-14 实测形态）。"""
    return transport.Response(200, "application/json", json.dumps({
        "code": 200, "data": {"code": 0, "success": True, "data": [{"note_list": [{
            "model_type": "error", "text": "Note is not available", "countdown": 3}]}]},
    }), "th-hidden")


def tikhub_err(status: int, message: str) -> transport.Response:
    return transport.Response(status, "application/json", json.dumps(
        {"detail": {"code": status, "message_zh": message, "request_id": "th-e"}},
        ensure_ascii=False), "th-e")


def sdx_ok_comments(count=150) -> transport.Response:
    return transport.Response(200, "application/json", json.dumps({
        "items": [{"content": "戳主页", "like_count": 9, "is_pinned": True,
                   "is_author_comment": True, "ip_location": "上海",
                   "author": {"name": "官号"}}],
        "comment_count": count, "top_level_comment_count": count,
        "points": {"cost": 10, "balance": 8000},
    }, ensure_ascii=False), "sdx-1")


def sdx_ok_detail() -> transport.Response:
    return transport.Response(200, "application/json", json.dumps({
        "like_count": 500, "collect_count": 60, "comment_count": 150,
        "points": {"cost": 10, "balance": 7990},
    }), "sdx-2")


def sdx_err(status: int, code: int, message: str) -> transport.Response:
    return transport.Response(status, "application/json",
                              json.dumps({"code": code, "message": message}, ensure_ascii=False),
                              "sdx-e")


def note_id(record_id: str) -> str:
    """每行一篇**不同**的笔记。同一个 note_id 现在会被认成同一篇内容、一轮只付
    一次钱（runner.FetchShare），所以「几行各自独立」的固件必须各有各的 ID。
    前 8 位留成 aaaaaaaa：解出来在 2060 年，不会被当成发布时间（links.id_timestamp）。"""
    return "a" * 8 + hashlib.md5(record_id.encode()).hexdigest()[:16]


def xhs_row(record_id="rec1", *, age_days=1.0) -> Row:
    return Row(
        record_id=record_id,
        link_cell="https://www.xiaohongshu.com/explore/" + note_id(record_id),
        publish_time_ms=int((NOW - timedelta(days=age_days)).timestamp() * 1000),
    )


def no_redirect_unreachable(url, headers, timeout=10.0) -> transport.Response:
    """短链展开那一跳的默认替身：网络不通。

    展开是免费的辅助步骤，失败必须退回原路径——所以默认让它失败，
    这样每一个既有用例验的都是「展不开时的行为」，和改造前完全一致。
    要验展开成功的路径，用 on_expand 显式给一个 302。
    """
    return transport.Response(0, "", "网络错误：test harness")


class FailoverTest(unittest.TestCase):
    """把两家的传输层分开顶掉：GET 一定是 TikHub，POST 一定是 SocialDataX。

    短链展开走的是第三个入口 transport.get_no_redirect，也一并顶掉，
    免得测试里一条 v.douyin.com 真的去敲抖音。
    """

    def setUp(self):
        self.settings = Settings()
        self.settings.max_concurrency = 1
        self.settings.soft_deadline_seconds = 0
        # 降级要在**两种** purpose 上都验，所以显式开着 detail
        # （出厂默认是 0，见 config.Settings.detail_within_days）。
        self.settings.detail_within_days = 7
        self.get_calls: list[str] = []
        self.post_calls: list[str] = []
        self.expand_calls: list[str] = []

    def run_with(self, *, on_get, on_post, rows=None, keys=None,
                 on_expand=no_redirect_unreachable, **kwargs):
        def _get(url, headers, timeout=30.0):
            self.get_calls.append(url)
            return on_get(len(self.get_calls) - 1)

        def _post(url, headers, body, timeout=30.0):
            self.post_calls.append(url)
            return on_post(len(self.post_calls) - 1)

        def _no_redirect(url, headers, timeout=10.0):
            self.expand_calls.append(url)
            return on_expand(url, headers, timeout)

        with mock.patch.object(transport, "get", side_effect=_get), \
             mock.patch.object(transport, "post", side_effect=_post), \
             mock.patch.object(transport, "get_no_redirect", side_effect=_no_redirect), \
             mock.patch("time.sleep"):
            return runner.refresh(rows or [xhs_row()], keys or KEYS,
                                  self.settings, now=NOW, **kwargs)

    def by_path(self, *, comments, detail):
        """on_get 按请求的接口分派（评论页 / detail），不按第几次调用——
        多行、同篇共享时调用顺序不好数。"""
        def answer(i):
            return comments() if "get_note_comments" in self.get_calls[i] else detail()
        return answer


class TestHappyPathUsesPrimary(FailoverTest):
    def test_only_tikhub_is_called_when_it_works(self):
        report = self.run_with(
            on_get=lambda i: [tikhub_ok_comments(), tikhub_ok_detail()][i],
            on_post=lambda i: self.fail("不该降级"),
        )
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(self.post_calls, [])
        self.assertEqual(report.used_providers, {"tikhub": 2})
        self.assertEqual(report.failovers, 0)

    def test_cost_is_counted_at_the_channel_actually_used(self):
        report = self.run_with(
            on_get=lambda i: [tikhub_ok_comments(), tikhub_ok_detail()][i],
            on_post=lambda i: self.fail("不该降级"),
        )
        # 小红书 2 次 × $0.01 × 7.2 ≈ ¥0.144，明显低于 SocialDataX 的 ¥0.20
        self.assertLess(report.cost_yuan, 0.20)
        self.assertGreater(report.cost_yuan, 0.0)


class TestFailover(FailoverTest):
    def test_transport_failure_falls_back(self):
        report = self.run_with(
            on_get=lambda i: transport.Response(0, "", "网络错误：timed out"),
            on_post=lambda i: [sdx_ok_comments(), sdx_ok_detail()][i],
        )
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(report.outcomes[0].fields[self.settings.fields.comment_count], 150)
        self.assertEqual(report.used_providers, {"socialdatax": 2})
        self.assertEqual(report.failovers, 2)
        self.assertFalse(report.fatal)

    def test_dead_key_on_primary_is_survivable(self):
        """主通道 Key 失效，在单通道时代等于整批停摆。现在只是换一家继续。"""
        report = self.run_with(
            on_get=lambda i: tikhub_err(401, "无效的API令牌"),
            on_post=lambda i: [sdx_ok_comments(), sdx_ok_detail()][i],
        )
        self.assertFalse(report.fatal)
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)

    def test_dead_primary_is_tried_once_not_once_per_row(self):
        """600 行各撞一次 401 既慢又会把限流打出来，所以要把它整轮拉黑。"""
        rows = [xhs_row(f"rec{i}") for i in range(5)]
        self.run_with(
            on_get=lambda i: tikhub_err(401, "无效的API令牌"),
            on_post=lambda i: sdx_ok_comments() if i % 2 == 0 else sdx_ok_detail(),
            rows=rows,
        )
        self.assertEqual(len(self.get_calls), 1)
        self.assertEqual(len(self.post_calls), 10)   # 5 行 × （评论 + detail）

    def test_quota_exhausted_on_primary_falls_back(self):
        report = self.run_with(
            on_get=lambda i: tikhub_err(403, "账户余额不足，请充值。"),
            on_post=lambda i: [sdx_ok_comments(), sdx_ok_detail()][i],
        )
        self.assertFalse(report.fatal)
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)

    def test_a_tikhub_400_outage_is_caught_by_the_standby(self):
        """2026-11-28：TikHub 整段回 400，以前每一行都「刷新失败」、备胎一次没试。"""
        rows = [xhs_row(f"rec{i}") for i in range(3)]
        report = self.run_with(
            on_get=lambda i: tikhub_err(400, "请求失败，请重试。本次请求不会被扣费。"),
            on_post=lambda i: sdx_ok_comments() if i % 2 == 0 else sdx_ok_detail(),
            rows=rows,
        )
        self.assertEqual([o.status for o in report.outcomes], [runner.STATUS_OK] * 3)
        self.assertEqual(report.used_providers, {"socialdatax": 6})
        # 400 不计费：这一轮的账只有 SocialDataX 那几次。
        self.assertAlmostEqual(report.cost_yuan, 0.10 * 6, places=6)

    def test_a_400_does_not_blacklist_tikhub_for_the_round(self):
        """400 可能只是这一行的事（参数它不认）：不能像 401 那样整轮拉黑，
        下一行照样先问 TikHub——它是便宜的那一家。"""
        rows = [xhs_row(f"rec{i}") for i in range(2)]
        replies = iter([tikhub_err(400, "请求失败，请重试。本次请求不会被扣费。"),
                        tikhub_ok_detail(), tikhub_ok_comments(), tikhub_ok_detail()])
        report = self.run_with(
            on_get=lambda i: next(replies),
            on_post=lambda i: sdx_ok_comments(),
            rows=rows,
        )
        self.assertEqual([o.status for o in report.outcomes], [runner.STATUS_OK] * 2)
        self.assertEqual(len(self.post_calls), 1)
        self.assertEqual(len(self.get_calls), 4)

    def test_both_channels_down_is_finally_fatal(self):
        report = self.run_with(
            on_get=lambda i: tikhub_err(401, "无效的API令牌"),
            on_post=lambda i: sdx_err(401, 1401, "API Key 无效或已失效。"),
        )
        self.assertTrue(report.fatal)


class TestNoPointlessFailover(FailoverTest):
    def test_gone_does_not_burn_a_second_channel(self):
        """「笔记没了」是行级结论。换一家只会再花一次钱换来同一个答案。"""
        report = self.run_with(
            on_get=self.by_path(comments=tikhub_empty_shell, detail=tikhub_dead_detail),
            on_post=lambda i: self.fail("GONE 不该触发降级"),
        )
        self.assertEqual(self.post_calls, [])
        # 一次判死靠的是 TikHub 自己的 detail 当场确认，不是降到备胎去问。
        self.assertEqual(report.outcomes[0].status, runner.STATUS_GONE)
        self.assertEqual(report.failovers, 0)

    def test_an_unconfirmed_shell_still_waits_for_the_second_look(self):
        """确认没成（detail 只回「不可见」占位）：空壳仍是启发式，第一次不定罪。"""
        report = self.run_with(
            on_get=self.by_path(comments=tikhub_empty_shell, detail=tikhub_hidden_detail),
            on_post=lambda i: self.fail("GONE 不该触发降级"),
        )
        self.assertEqual(self.post_calls, [])
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        self.assertIn(self.settings.tags.suspect, outcome.fields[self.settings.fields.traffic_status])
        self.assertEqual(report.failovers, 0)

    def test_a_billed_failure_still_shows_up_on_the_bill(self):
        """TikHub 对不存在的笔记「正常响应、正常计费」，只是 data 是空壳。

        只记成功的调用，账面就会比账单少——少报成本的监控系统没有价值。
        """
        report = self.run_with(
            on_get=self.by_path(comments=tikhub_empty_shell, detail=tikhub_dead_detail),
            on_post=lambda i: self.fail("GONE 不该触发降级"),
        )
        self.assertGreater(report.cost_yuan, 0.0)
        # 空壳那一次 + 当场确认的 detail 那一次，两次都照扣。
        self.assertEqual(report.used_providers, {"tikhub": 2})

    def test_an_unbilled_failure_does_not_show_up_on_the_bill(self):
        """401 根本没进业务层，对方明说不计费——算进去就是虚报。"""
        report = self.run_with(
            on_get=lambda i: tikhub_err(401, "无效的API令牌"),
            on_post=lambda i: [sdx_ok_comments(), sdx_ok_detail()][i],
        )
        self.assertNotIn("tikhub", report.used_providers)
        self.assertEqual(report.used_providers, {"socialdatax": 2})

    def test_no_note_behind_a_real_comment_page_is_a_first_strike(self):
        """评论页是正常形态（作者、排序策略都在，零评论）、detail 却返回空 data：
        2026-12-09 两篇测试帖实测，被藏起来（仅自己可见）的帖子和刚删的帖子评论接口
        都是这个样子，detail 也分不清删了还是藏了。运营定：走两击定罪，第一次流量状态
        打「疑似受限」、巡查状态保持「正常」，不打「风控中」（那是人工的），也不打失效标签。"""
        row = xhs_row()
        row.consecutive_failures = 0
        dead_detail = transport.Response(200, "application/json", json.dumps({
            "code": 200, "data": {"code": 0, "success": True, "data": []},
        }), "th-dead")
        report = self.run_with(
            on_get=lambda i: [tikhub_ok_comments(count=0), dead_detail][i],
            on_post=lambda i: self.fail("GONE 不该触发降级"),
            rows=[row],
        )
        [outcome] = report.outcomes
        f = self.settings.fields
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        computed = set(outcome.tag_plan.computed)
        self.assertIn(self.settings.tags.suspect, computed)
        self.assertNotIn(self.settings.tags.risk, computed)
        self.assertNotIn(self.settings.tags.link_dead, computed)
        self.assertTrue(outcome.fields[f.failure_reason].startswith(
            "⚠ 评论接口照常回答，详情接口却查不到这篇笔记"))
        self.assertEqual(outcome.fields[f.consecutive_failures], 1)

    def test_live_note_is_not_killed_by_a_contradictory_detail(self):
        """评论接口刚拿回 150 条评论、detail 却说笔记不存在 —— 那是上游自相矛盾。

        这时候信 detail 一次就判死，就是拿一次抖动杀掉一条好帖子，正是这个项目最不能
        犯的错。评论照常、别人却打不开的帖（2026-12-09 测试帖 ②）也是这个样子，所以
        记一次嫌疑（流量状态打疑似受限、巡查状态保持正常），评论数照写，1 小时后再看。
        """
        dead_detail = transport.Response(200, "application/json", json.dumps({
            "code": 200, "data": {"code": 0, "success": True, "data": []},
        }), "th-dead")
        report = self.run_with(
            on_get=lambda i: [tikhub_ok_comments(count=150), dead_detail][i],
            on_post=lambda i: self.fail("不该降级"),
        )
        [outcome] = report.outcomes
        self.assertEqual(outcome.status, runner.STATUS_OK)
        self.assertTrue(outcome.suspect)
        self.assertEqual(outcome.fields[self.settings.fields.comment_count], 150)
        computed = set(outcome.tag_plan.computed)
        self.assertIn(self.settings.tags.suspect, computed)
        self.assertNotIn(self.settings.tags.risk, computed)
        self.assertNotIn(self.settings.tags.link_dead, computed)


class TestSingleChannelIsUnchanged(FailoverTest):
    def test_bare_string_key_behaves_exactly_as_before(self):
        """老调用方传裸字符串：只打 SocialDataX，一次 GET 都不该发出去。"""
        report = self.run_with(
            on_get=lambda i: self.fail("裸 key 不该去打 TikHub"),
            on_post=lambda i: [sdx_ok_comments(), sdx_ok_detail()][i],
            keys="only-sdx",
        )
        self.assertEqual(self.get_calls, [])
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)

    def test_channel_can_be_pinned_to_one_vendor(self):
        self.settings.channels = Channels(order={"xhs": ["socialdatax"]})
        self.run_with(
            on_get=lambda i: self.fail("已经指定只走 SocialDataX"),
            on_post=lambda i: [sdx_ok_comments(), sdx_ok_detail()][i],
        )
        self.assertEqual(self.get_calls, [])

    def test_missing_key_for_primary_silently_uses_the_spare(self):
        report = self.run_with(
            on_get=lambda i: self.fail("没配 TikHub 的 key 就不该去打它"),
            on_post=lambda i: [sdx_ok_comments(), sdx_ok_detail()][i],
            keys={"socialdatax": "s-key"},
        )
        self.assertEqual(self.get_calls, [])
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)


class TestSecrets(FailoverTest):
    def test_api_key_never_reaches_the_table(self):
        """TikHub 的报错会回显 Key，而报错文案是要写进飞书诊断列的。"""
        leaky = transport.Response(401, "application/json", json.dumps({
            "detail": {"code": 401, "message_zh": "无效的API令牌，您提交的API令牌为 t-key。"},
        }, ensure_ascii=False), "th-e")
        report = self.run_with(
            on_get=lambda i: leaky,
            on_post=lambda i: sdx_err(500, 1005, "服务暂时不可用"),
        )
        blob = json.dumps([o.fields for o in report.outcomes], ensure_ascii=False)
        self.assertNotIn("t-key", blob)
        self.assertNotIn("t-key", report.summary())

    def test_redaction_actually_fires_without_a_backup_channel(self):
        """单通道版本：泄漏文案没有备胎可以顶替，必然要落进报告——
        这才是真正逼 _redact 出手的场景（双通道版本里 TikHub 的文案
        会被 SDX 的结果顶掉，脱敏根本没被触发也能过）。

        Key 要用真实长度：_redact 对 6 个字符以下的 key 不做替换。
        """
        secret = "tikhub-secret-key-1234567890"
        leaky = transport.Response(401, "application/json", json.dumps({
            "detail": {"code": 401,
                       "message_zh": f"无效的API令牌，您提交的API令牌为 {secret}。"},
        }, ensure_ascii=False), "th-e")
        report = self.run_with(
            on_get=lambda i: leaky,
            on_post=lambda i: self.fail("只配了 TikHub，不该打到 SDX"),
            keys={"tikhub": secret},
        )
        # 单通道 AUTH = 整批中止；中止原因也是人会看到的文本，同样不能带 Key。
        self.assertTrue(report.fatal)
        self.assertNotIn(secret, report.aborted_reason)
        self.assertIn("***", report.aborted_reason)


class TestDouyinLinkOnlyRows(FailoverTest):
    """抖音短链（提不出数字 ID）的行。

    TikHub 的抖音端点只收 aweme_id、不收链接——图文和视频共用同一对端点，
    形态无关，问题只在参数形状。这种行必须直接让给吃链接的 SocialDataX，
    而不是把 URL 塞进 aweme_id 白花一次钱、再被空响应骗成「已失效」。
    """

    def _short_link_row(self):
        return Row(
            record_id="dy-url",
            link_cell="7.86 复制打开抖音，看看作品 https://v.douyin.com/iRxYzAb/",
            publish_time_ms=int((NOW - timedelta(days=1)).timestamp() * 1000),
        )

    def _sdx_douyin(self, i):
        if i % 2 == 0:
            return transport.Response(200, "application/json", json.dumps({
                "items": [{"content": "好", "like_count": 1, "ip_location": "上海",
                           "author": {"name": "路人"}}],
                "comment_count": 5, "points": {"cost": 10, "balance": 100},
            }, ensure_ascii=False), "sdx-dy")
        return transport.Response(200, "application/json", json.dumps({
            "like_count": 10, "comment_count": 5, "points": {"cost": 10, "balance": 90},
        }), "sdx-dy2")

    def test_short_link_goes_straight_to_socialdatax(self):
        report = self.run_with(
            on_get=lambda i: self.fail("TikHub 不吃链接，就不该打它"),
            on_post=self._sdx_douyin,
            rows=[self._short_link_row()],
        )
        self.assertEqual(self.get_calls, [])
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(report.used_providers, {"socialdatax": 2})
        # 这是能力路由，不是主通道故障，不该算进「降级」指标——
        # 运营手册教人看到降级不为 0 就去查主通道。
        self.assertEqual(report.failovers, 0)

    def test_tikhub_only_deployment_skips_the_row_cleanly(self):
        """只配了 TikHub：这行没法刷，但要败得明白——
        按「跳过」处理（和坏链接同类）并说清原因：不烧钱、不中止整批、
        不碰定罪计数，也不进熔断的失效比例分母。"""
        report = self.run_with(
            on_get=lambda i: self.fail("不该发出任何请求"),
            on_post=lambda i: self.fail("没配 SDX 的 key"),
            rows=[self._short_link_row()],
            keys={"tikhub": "t-key"},
        )
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_SKIPPED)
        self.assertFalse(report.fatal)
        self.assertEqual(report.cost_yuan, 0.0)
        self.assertIn("不支持这种链接形态", outcome.fields[self.settings.fields.failure_reason])
        self.assertNotIn(self.settings.fields.consecutive_failures, outcome.fields)
        self.assertNotIn(self.settings.fields.traffic_status, outcome.fields)

    def test_full_video_link_still_uses_tikhub(self):
        """带数字 ID 的完整链接不受影响，照走便宜的主通道。"""
        row = Row(record_id="dy-id",
                  link_cell="https://www.douyin.com/video/7123456789012345678",
                  publish_time_ms=int((NOW - timedelta(days=1)).timestamp() * 1000))
        tik_comments = transport.Response(200, "application/json", json.dumps({
            "code": 200, "data": {"comments": [], "total": 5}}), "th-dy")
        tik_detail = transport.Response(200, "application/json", json.dumps({
            "code": 200, "data": {"aweme_detail": {
                "statistics": {"digg_count": 10, "comment_count": 5}}}}), "th-dy2")
        report = self.run_with(
            on_get=lambda i: [tik_comments, tik_detail][i],
            on_post=lambda i: self.fail("不该降级"),
            rows=[row],
        )
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(report.used_providers, {"tikhub": 2})


LANDING = "https://www.iesdouyin.com/share/video/7123456789012345678/?region=CN"


def expand_ok(url, headers, timeout=10.0) -> transport.Response:
    return transport.Response(302, "text/html", "", location=LANDING)


def tikhub_douyin(i) -> transport.Response:
    if i % 2 == 0:
        return transport.Response(200, "application/json", json.dumps({
            "code": 200, "data": {"comments": [], "total": 5}}), "th-dy")
    return transport.Response(200, "application/json", json.dumps({
        "code": 200, "data": {"aweme_detail": {
            "statistics": {"digg_count": 10, "comment_count": 5}}}}), "th-dy2")


XHS_SHORT = "xhslink.cn/o/ExAmPlE1"
XHS_NOTE = "6ad8209b0000000000000001"


def xhs_expand_ok(url, headers, timeout=10.0) -> transport.Response:
    return transport.Response(
        302, "text/html", "",
        location=f"https://www.xiaohongshu.com/discovery/item/{XHS_NOTE}?xsec_token=x")


class TestXhsShortLinkExpansion(FailoverTest):
    """2026-10：SPX 等表里几条小红书短链（App 里能打开、之前也刷成功过）
    有几轮被 TikHub 回 400「请求失败，请重试……本次请求不会被扣费」。
    那是 TikHub 自己跟短链（share_text）那一步失败了。现在我们先免费展开，
    把笔记 ID 交给它，和贴了完整链接的行走同一条路。"""

    def _row(self, cell=""):
        return Row(record_id="xhs-short", link_cell=XHS_SHORT, resolved_id_cell=cell,
                   publish_time_ms=int((NOW - timedelta(days=1)).timestamp() * 1000))

    def test_short_link_goes_to_tikhub_as_a_note_id(self):
        report = self.run_with(
            on_get=lambda i: [tikhub_ok_comments(), tikhub_ok_detail()][i],
            on_post=lambda i: self.fail("不该降级"),
            on_expand=xhs_expand_ok, rows=[self._row()])
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(self.expand_calls, ["https://" + XHS_SHORT])
        for url in self.get_calls:
            self.assertIn(f"note_id={XHS_NOTE}", url)
            self.assertNotIn("share_text", url)
        f = self.settings.fields
        self.assertEqual(report.outcomes[0].fields[f.resolved_id], f"{XHS_NOTE} ← {XHS_SHORT}")

    def test_next_round_does_not_expand_again(self):
        report = self.run_with(
            on_get=lambda i: [tikhub_ok_comments(), tikhub_ok_detail()][i],
            on_post=lambda i: self.fail("不该降级"),
            on_expand=lambda *a: self.fail("记过 ID 就不该再展开"),
            rows=[self._row(f"{XHS_NOTE} ← {XHS_SHORT}")])
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertIn(f"note_id={XHS_NOTE}", self.get_calls[0])

    def test_failed_expansion_falls_back_to_share_text_as_before(self):
        report = self.run_with(
            on_get=lambda i: [tikhub_ok_comments(), tikhub_ok_detail()][i],
            on_post=lambda i: self.fail("不该降级"),
            rows=[self._row()])
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertIn("share_text=", self.get_calls[0])
        self.assertEqual(report.short_links_failed, 1)

    def test_a_400_after_a_failed_expansion_says_both(self):
        report = self.run_with(
            on_get=lambda i: tikhub_err(400, "请求失败，请重试。本次请求不会被扣费。"),
            on_post=lambda i: self.fail("只配了 TikHub，没有备胎可换"),
            rows=[self._row()], keys={"tikhub": "t-key"})
        reason = report.outcomes[0].fields[self.settings.fields.failure_reason]
        self.assertIn("请求失败", reason)
        self.assertIn("曾尝试展开短链但失败", reason)

    def test_socialdatax_only_deployment_never_expands(self):
        report = self.run_with(
            on_get=lambda i: self.fail("没配 TikHub 的 key"),
            on_post=lambda i: [sdx_ok_comments(), sdx_ok_detail()][i],
            on_expand=lambda *a: self.fail("只配 SDX 时不该展开短链"),
            rows=[self._row()], keys={"socialdatax": "s-key"})
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(self.expand_calls, [])

    def test_long_links_are_never_expanded(self):
        self.run_with(
            on_get=lambda i: [tikhub_ok_comments(), tikhub_ok_detail()][i],
            on_post=lambda i: self.fail("不该降级"),
            on_expand=lambda *a: self.fail("完整链接本来就有 ID"))
        self.assertEqual(self.expand_calls, [])


class TestDouyinShortLinkExpansion(FailoverTest):
    """抖音短链开跑时先免费展开成 aweme_id，再挑通道。

    这是让抖音真正走上 TikHub 的那一步。没有它，表里的抖音行实际上是
    SocialDataX 单通道：SocialDataX 积分一空整个抖音平台停摆——
    2026-09 那次「douyin 平台本轮无可用通道：[quota/1004]」就是这么来的。
    """

    def _short_link_row(self, record_id="dy-url"):
        return Row(
            record_id=record_id,
            link_cell="7.86 复制打开抖音，看看作品 https://v.douyin.com/iRxYzAb/",
            publish_time_ms=int((NOW - timedelta(days=1)).timestamp() * 1000),
        )

    def test_expanded_short_link_goes_to_tikhub(self):
        report = self.run_with(
            on_get=tikhub_douyin,
            on_post=lambda i: self.fail("展开成功就该走 TikHub，不该碰 SocialDataX"),
            on_expand=expand_ok,
            rows=[self._short_link_row()],
        )
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(report.used_providers, {"tikhub": 2})
        self.assertEqual(self.expand_calls, ["https://v.douyin.com/iRxYzAb/"])
        # 两个付费请求都带上了展开出来的 ID，而不是把短链塞进 aweme_id
        for url in self.get_calls:
            self.assertIn("aweme_id=7123456789012345678", url)
        self.assertEqual(report.failovers, 0)
        self.assertEqual(report.short_links_expanded, 1)
        self.assertEqual(report.short_links_failed, 0)
        # 单价跟着 TikHub 走：¥0.0072 × 2，不是 SocialDataX 的 ¥0.10 × 2
        self.assertAlmostEqual(report.cost_yuan, 2 * 0.001 * 7.2)

    def test_the_quota_incident_no_longer_kills_douyin(self):
        """现场复现：SocialDataX 积分为 0（1004），TikHub 健康。
        改造前抖音短链行只能走 SocialDataX → 平台判死、整批抖音顺延。
        改造后它根本不需要 SocialDataX。"""
        report = self.run_with(
            on_get=tikhub_douyin,
            on_post=lambda i: sdx_err(200, 1004, "当前 API Key 积分不足"),
            on_expand=expand_ok,
            rows=[self._short_link_row("a"), self._short_link_row("b")],
        )
        self.assertFalse(report.fatal)
        self.assertEqual(report.dead_platforms, {})
        self.assertEqual([o.status for o in report.outcomes],
                         [runner.STATUS_OK, runner.STATUS_OK])
        self.assertEqual(self.post_calls, [])

    def test_failed_expansion_falls_back_to_socialdatax_as_before(self):
        """展不开（默认替身就是网络不通）：行为和改造前逐字相同——
        短链原样交给吃链接的 SocialDataX，不算降级。"""
        report = self.run_with(
            on_get=lambda i: self.fail("展不开就不该打 TikHub"),
            on_post=TestDouyinLinkOnlyRows._sdx_douyin.__get__(self),
            rows=[self._short_link_row()],
        )
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(report.used_providers, {"socialdatax": 2})
        self.assertEqual(report.failovers, 0)
        self.assertEqual(report.short_links_failed, 1)
        self.assertIn("失败 1", report.summary())

    def test_tikhub_only_deployment_now_works_when_the_link_expands(self):
        report = self.run_with(
            on_get=tikhub_douyin,
            on_post=lambda i: self.fail("没配 SDX 的 key"),
            on_expand=expand_ok,
            rows=[self._short_link_row()],
            keys={"tikhub": "t-key"},
        )
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(report.used_providers, {"tikhub": 2})

    def test_tikhub_only_deployment_explains_why_when_it_cannot_expand(self):
        """只配 TikHub 又展不开：还是「跳过」，但诊断信息要说清免费那一步
        也试过了、为什么失败——运营才知道该补链接还是等一等。"""
        report = self.run_with(
            on_get=lambda i: self.fail("不该发出任何付费请求"),
            on_post=lambda i: self.fail("没配 SDX 的 key"),
            rows=[self._short_link_row()],
            keys={"tikhub": "t-key"},
        )
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_SKIPPED)
        reason = outcome.fields[self.settings.fields.failure_reason]
        self.assertIn("不支持这种链接形态", reason)
        self.assertIn("曾尝试展开短链但失败", reason)
        self.assertEqual(report.cost_yuan, 0.0)

    def test_socialdatax_only_deployment_never_expands(self):
        """SocialDataX 本来就吃短链：换成 ID 不改变路由，就别多发那一跳。"""
        report = self.run_with(
            on_get=lambda i: self.fail("没配 TikHub 的 key"),
            on_post=TestDouyinLinkOnlyRows._sdx_douyin.__get__(self),
            on_expand=lambda *a: self.fail("只配 SDX 时不该展开短链"),
            rows=[self._short_link_row()],
            keys={"socialdatax": "s-key"},
        )
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(self.expand_calls, [])

    def test_dead_tikhub_this_round_skips_expansion(self):
        """TikHub 本轮已判死：换成 ID 也没通道接，同样不多发那一跳。"""
        report = self.run_with(
            on_get=lambda i: self.fail("TikHub 已判死"),
            on_post=TestDouyinLinkOnlyRows._sdx_douyin.__get__(self),
            on_expand=lambda *a: self.fail("TikHub 已判死时不该展开短链"),
            rows=[self._short_link_row()],
            disabled={"tikhub"},
        )
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(self.expand_calls, [])

    def test_full_video_link_is_not_expanded(self):
        row = Row(record_id="dy-id",
                  link_cell="https://www.douyin.com/video/7123456789012345678",
                  publish_time_ms=int((NOW - timedelta(days=1)).timestamp() * 1000))
        report = self.run_with(
            on_get=tikhub_douyin,
            on_post=lambda i: self.fail("不该降级"),
            on_expand=lambda *a: self.fail("已带 ID 的链接不该展开"),
            rows=[row],
        )
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(self.expand_calls, [])

    def test_same_short_link_twice_expands_once(self):
        from xhsearch.config import Budget

        budget = runner.RunBudget(Budget(max_calls_per_run=100))
        report = self.run_with(
            on_get=tikhub_douyin,
            on_post=lambda i: self.fail("不该碰 SocialDataX"),
            on_expand=expand_ok,
            rows=[self._short_link_row("a"), self._short_link_row("b")],
            budget=budget,
        )
        self.assertEqual([o.status for o in report.outcomes],
                         [runner.STATUS_OK, runner.STATUS_OK])
        self.assertEqual(len(self.expand_calls), 1)
        self.assertEqual(report.short_links_expanded, 1)
        # 1 跳展开（第二行命中缓存，不再记账）+ 第一行 2 个付费请求。
        # 第二行是同一篇内容：直接用第一行本轮的结果，一个付费请求都不发
        # （runner.FetchShare）——以前这里是每行各 2 个，共 5。
        self.assertEqual(budget.calls, 3)
        self.assertEqual(report.shared_rows, 1)

    def test_expansion_hop_counts_against_the_call_budget(self):
        """展开免费，但它是一个真实请求：MAX_CALLS_PER_RUN 记的是请求数。"""
        from xhsearch.config import Budget

        budget = runner.RunBudget(Budget(max_calls_per_run=100))
        self.run_with(
            on_get=tikhub_douyin,
            on_post=lambda i: self.fail("不该碰 SocialDataX"),
            on_expand=expand_ok,
            rows=[self._short_link_row()],
            budget=budget,
        )
        self.assertEqual(budget.calls, 3)   # 1 跳展开 + 评论 + detail

    def test_expansion_failure_never_raises_into_the_row(self):
        """展开里抛了异常也不能让这一行变成「内部错误」——它只是个免费辅助步骤。"""
        def boom(*a):
            raise RuntimeError("DNS exploded")

        report = self.run_with(
            on_get=lambda i: self.fail("展不开就不该打 TikHub"),
            on_post=TestDouyinLinkOnlyRows._sdx_douyin.__get__(self),
            on_expand=boom,
            rows=[self._short_link_row()],
        )
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(report.used_providers, {"socialdatax": 2})


class TestFailoverMetricHonesty(FailoverTest):
    def test_running_on_the_only_configured_channel_is_not_a_failover(self):
        """只配了备胎 key 的部署完全合法：每次成功调用都不是「降级」。

        报成降级的话，运营会按手册去查一个根本不存在的主通道故障。
        """
        report = self.run_with(
            on_get=lambda i: self.fail("没配 TikHub 的 key"),
            on_post=lambda i: [sdx_ok_comments(), sdx_ok_detail()][i],
            keys={"socialdatax": "s-key"},
        )
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(report.failovers, 0)
        self.assertNotIn("降级", report.summary())

    def test_already_disabled_primary_is_not_counted_as_a_failover(self):
        """COR-008：主通道在本轮早些时候已经被判死之后，后面每一行都直接
        走备胎——那不是「这一行发生了降级」。

        漏掉这条，降级次数会被持续高估，而降级率恰恰是判断主通道健康度的
        那个指标：运营会照着一个虚高的数字去查一个已经查过的故障。
        """
        report = self.run_with(
            on_get=lambda i: self.fail("TikHub 已被判死，不该再打它"),
            on_post=lambda i: [sdx_ok_comments(), sdx_ok_detail()][i],
            disabled={"tikhub"},
        )
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(report.failovers, 0)

    def test_first_failure_of_the_run_still_counts_as_a_failover(self):
        """反面：主通道是在这一行**当场**倒下的，那就是真的降级，必须记。"""
        report = self.run_with(
            on_get=lambda i: tikhub_err(500, "服务暂时不可用"),
            on_post=lambda i: [sdx_ok_comments(), sdx_ok_detail()][i],
        )
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertGreaterEqual(report.failovers, 1)


class TestRetryAfterHeaderReachesTheRunner(FailoverTest):
    """429 的等待时间只有一部分供应商放在 body 里（SocialDataX 有
    retry_after_seconds，TikHub 只给标准响应头）。

    传输层刻意不重试 429（那是 _fetch_one 的活，它还要照顾软截止），
    所以响应头必须被补进解析出来的 Err——否则一个明确说「等 30 秒」的 429
    会被按默认的 5 秒重试，撞回同一堵墙。
    """

    def test_header_only_429_carries_its_wait_into_the_error(self):
        from xhsearch import runner as runner_mod
        from xhsearch.protocol import Err
        from xhsearch.rows import ToolCall

        throttled = transport.Response(
            429, "application/json",
            json.dumps({"detail": {"code": 429, "message_zh": "请求过于频繁"}}),
            "th-429", retry_after=30.0)
        with mock.patch.object(transport, "get", return_value=throttled), \
             mock.patch.object(transport, "post", return_value=throttled), \
             mock.patch("time.sleep"):
            result, attempts, _unanswered = runner_mod._call_once(
                "tikhub", "t-key",
                ToolCall("xhs", "comments", {"note_id": "a" * 24}),
                deadline=None, timeout=30.0)
        self.assertIsInstance(result, Err)
        self.assertEqual(result.retry_after_seconds, 30.0)
        self.assertEqual(attempts, 1, "429 不该在传输层被重试")

    def test_body_supplied_wait_is_not_overwritten_by_the_header(self):
        from xhsearch import runner as runner_mod
        from xhsearch.rows import ToolCall

        both = transport.Response(
            429, "application/json",
            json.dumps({"code": 1429, "message": "过于频繁", "retry_after_seconds": 12}),
            "sdx-429", retry_after=30.0)
        with mock.patch.object(transport, "post", return_value=both), \
             mock.patch("time.sleep"):
            result, _, _unanswered = runner_mod._call_once(
                "socialdatax", "s-key",
                ToolCall("xhs", "comments", {"note_id": "a" * 24}),
                deadline=None, timeout=30.0)
        self.assertEqual(result.retry_after_seconds, 12.0)   # body 优先


class TestPlatformScopedAbort(FailoverTest):
    """COR-004：一个平台的通道全倒，不该让另一个平台的健康行也停摆。

    场景来自审计报告：xhs 只配了一条已失效的 TikHub，douyin 配着健康的
    SocialDataX。整批级中止会让抖音那些本来能跑完的行全部顺延——
    一个平台的配置故障拖停另一个平台，丢掉本可完成的监控。
    """

    def _douyin_row(self, record_id="dy1") -> Row:
        return Row(record_id=record_id,
                   link_cell="https://www.douyin.com/video/7412345678901234567",
                   publish_time_ms=int((NOW - timedelta(days=1)).timestamp() * 1000))

    def test_dead_xhs_channel_does_not_stop_healthy_douyin_rows(self):
        self.settings.channels = Channels(order={"xhs": ["tikhub"],
                                                 "douyin": ["socialdatax"]})
        report = self.run_with(
            on_get=lambda i: tikhub_err(401, "无效的API令牌"),
            on_post=lambda i: [sdx_ok_comments(count=12), sdx_ok_detail()][i],
            rows=[xhs_row("x1"), self._douyin_row("d1")],
        )
        by_id = {o.record_id: o for o in report.outcomes}
        self.assertEqual(by_id["x1"].status, runner.STATUS_DEFERRED)
        self.assertEqual(by_id["d1"].status, runner.STATUS_OK,
                         "抖音有健康通道，不该被小红书的配置故障拖停")
        self.assertIn("xhs", report.dead_platforms)
        self.assertNotIn("douyin", report.dead_platforms)

    def test_all_platforms_dead_still_reports_fatal(self):
        self.settings.channels = Channels(order={"xhs": ["tikhub"],
                                                 "douyin": ["tikhub"]})
        report = self.run_with(
            on_get=lambda i: tikhub_err(401, "无效的API令牌"),
            on_post=lambda i: self.fail("没配 douyin 的备胎"),
            rows=[xhs_row("x1"), self._douyin_row("d1")],
            keys={"tikhub": "t-key"},
        )
        self.assertTrue(report.fatal)
        for outcome in report.outcomes:
            self.assertEqual(outcome.status, runner.STATUS_DEFERRED)
            self.assertEqual(outcome.fields, {})


class TestSocialDataXShapeIsFailClosed(FailoverTest):
    """COR-005：成功响应的形状不符时必须**失败关闭**。

    原来是失败开放：任何 HTTP<400、能解析成 dict、又没有 code 字段的 body
    都算成功。网关兜底返回 `{"message":"gateway fallback"}` 时，这一行会被
    记成巡查正常——死亡计数清零、最近检查时间推进、排队勾清掉，
    表上一切正常，实际这一轮什么都没量到。
    """

    def test_message_only_body_is_not_success(self):
        gateway = transport.Response(
            200, "application/json", json.dumps({"message": "gateway fallback"}), "gw-1")
        report = self.run_with(
            on_get=lambda i: self.fail("只配了 SocialDataX"),
            on_post=lambda i: gateway,
            keys={"socialdatax": "s-key"},
        )
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_FAILED)
        self.assertIn("形状不对", outcome.reason)
        # 关键：不能推进成功路径的那几个副作用
        f = self.settings.fields
        self.assertNotIn(f.consecutive_failures, outcome.fields)
        self.assertNotIn(f.alive_confirmed, outcome.fields)

    def test_empty_object_is_not_success(self):
        empty = transport.Response(200, "application/json", "{}", "gw-2")
        report = self.run_with(
            on_get=lambda i: self.fail("只配了 SocialDataX"),
            on_post=lambda i: empty,
            keys={"socialdatax": "s-key"},
        )
        self.assertEqual(report.outcomes[0].status, runner.STATUS_FAILED)

    def test_shape_drift_fails_over_to_the_backup_channel(self):
        """主通道 schema 一漂移就整轮全灭、而旁边有条好通道闲着，
        那正好否定了双通道存在的理由。

        形状错误必须是**可降级**的分类：归 UNKNOWN 的话它不在
        FAILOVER_KINDS 里，配好的备胎一次都不会被尝试。
        """
        self.settings.channels = Channels(order={"xhs": ["socialdatax", "tikhub"],
                                                 "douyin": ["socialdatax", "tikhub"]})
        gateway = transport.Response(
            200, "application/json", json.dumps({"message": "gateway fallback"}), "gw-1")
        report = self.run_with(
            on_get=lambda i: [tikhub_ok_comments(150), tikhub_ok_detail()][i],
            on_post=lambda i: gateway,
        )
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK,
                         "主通道形状漂移时应当降级到备胎，而不是把行判失败")
        self.assertGreaterEqual(report.failovers, 1)
        self.assertIn("tikhub", report.used_providers)

    def test_shape_drift_is_still_a_row_failure_when_there_is_no_backup(self):
        """只有一条通道时，形状错误照旧是行级失败——不能被降级逻辑吞掉。"""
        gateway = transport.Response(
            200, "application/json", json.dumps({"message": "gateway fallback"}), "gw-1")
        report = self.run_with(
            on_get=lambda i: self.fail("只配了 SocialDataX"),
            on_post=lambda i: gateway,
            keys={"socialdatax": "s-key"},
        )
        self.assertEqual(report.outcomes[0].status, runner.STATUS_FAILED)

    def test_zero_comment_page_is_still_a_valid_success(self):
        """空 items 是合法的成功（真的零评论），不能被这道闸误伤。"""
        page = transport.Response(200, "application/json", json.dumps({
            "items": [], "comment_count": 0, "top_level_comment_count": 0,
            "points": {"cost": 10, "balance": 10}}), "sdx-0")
        report = self.run_with(
            on_get=lambda i: self.fail("只配了 SocialDataX"),
            on_post=lambda i: [page, sdx_ok_detail()][i],
            keys={"socialdatax": "s-key"},
        )
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)


if __name__ == "__main__":
    unittest.main()


class TestCommentsNobodyCanSee(FailoverTest):
    """2026-10-16 实例走一遍真的巡查路径：评论接口说「共 1 条」、列表是空的、
    笔记活着（有作者、有排序策略）。表里挂着上一轮的「有负面」。"""

    def test_the_stale_negative_status_is_cleared(self):
        from dataclasses import replace
        f = self.settings.fields
        row = replace(xhs_row(age_days=5), negative_keywords=["过敏"],
                      seed_keywords=["领券"])
        self.settings.detail_within_days = 0
        hidden = transport.Response(200, "application/json", json.dumps({
            "code": 200, "request_id": "th-1", "data": {"code": 0, "success": True, "data": {
                "comments": [], "comment_count": 1, "comment_count_l1": 1,
                "all_sort_strategies": [{"type": "default"}], "user_id": "u9"}}}), "th-1")
        # 「有数没条」会补查一次 detail（runner._check_visibility）：这里笔记对外可见。
        report = self.run_with(on_get=self.by_path(comments=lambda: hidden,
                                                   detail=tikhub_ok_detail),
                               on_post=lambda i: self.fail("评论接口好好的，不该降级"),
                               rows=[row])
        [outcome] = report.outcomes
        self.assertIn("笔记对外可见", outcome.fields[f.failure_reason])
        self.assertEqual(outcome.fields[f.negative_status],
                         self.settings.negative_status.clean)
        self.assertEqual(outcome.fields[f.negative_digest], "（未命中）")
        self.assertEqual(outcome.fields[f.comment_status],
                         self.settings.comment_status.not_displayed)
        self.assertIn("一条都看不到", outcome.fields[f.comment_digest])
        self.assertEqual(outcome.fields[f.comment_count], 0, "和小红书界面一致")
        self.assertIn("接口报评论数 1，但评论区一条都看不到", outcome.fields[f.failure_reason])
        self.assertNotIn("本轮未取到评论页内容", outcome.fields[f.failure_reason])

    def test_hidden_comments_still_prove_the_post_is_alive(self):
        """实时评论数按 0 记了，但接口说有的那 1 条照样是「活着」的强证据：
        detail 同时说笔记不存在，那是上游自相矛盾，不能据此判死。"""
        snap = analyze.read_comment_page(
            "xhs", {"items": [], "comment_count": 1, "top_level_comment_count": 1,
                    "_empty_page": True})
        self.assertEqual(snap.comment_count, 0)
        self.assertTrue(runner._looks_alive(snap))

    def _negative_after(self, comments_field):
        """走一遍真的巡查：评论接口说「共 1 条」，comments 字段是给定的样子。"""
        from dataclasses import replace
        f = self.settings.fields
        row = replace(xhs_row(age_days=5), negative_keywords=["过敏"])
        self.settings.detail_within_days = 0
        page = {"comment_count": 1, "comment_count_l1": 1,
                "all_sort_strategies": [{"type": "default"}], "user_id": "u9"}
        if comments_field is not ...:
            page["comments"] = comments_field
        response = transport.Response(200, "application/json", json.dumps({
            "code": 200, "request_id": "th-1",
            "data": {"code": 0, "success": True, "data": page}}), "th-1")
        report = self.run_with(on_get=lambda i: response,
                               on_post=lambda i: transport.Response(0, "", "不通"),
                               rows=[row])
        [outcome] = report.outcomes
        return outcome.fields.get(f.negative_status), outcome.fields.get(f.comment_count)

    def test_a_malformed_comment_field_never_clears_a_negative(self):
        """Codex 指出的：上游缺 comments 字段、给了别的类型、或者条目全解析不了，
        归一化之后也是空列表——那是没拿到，不能拿来清掉一条真负面、也不能把
        评论数改成 0。"""
        for field in (..., None, "oops", [1, "x"]):
            with self.subTest(comments=field):
                self.get_calls.clear()
                status, count = self._negative_after(field)
                self.assertIsNone(status, "负面状态保持原样")
                self.assertEqual(count, 1, "评论数照接口报的记")
