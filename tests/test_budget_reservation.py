"""按每次可能收费的出站请求守住预算（Task D 专项单测）。

覆盖以下核心不变量：
1. 定点最小货币单位（纳元 10^-9 元）：消除 `0.01 * 7.2` 等 IEEE-754 浮点累加漂移；
2. 首次已预留的请求消费行预留池，绝不重复扣减；重试、最新评论页、楼中楼、详情、网页详情、备用通道降级均在发送前原子领票；
3. 确认免单（429、供应商明确免单信封、本地未发出）才释放金额，`in_doubt=True` / 超时 / 结果未知一律按可能收费保留；
4. 每次尝试绑定唯一 `AttemptTicket`，多线程并发释放/确认严格幂等，绝不双释放；
5. 多表并发共享 `RunBudget`、多步骤行中途停步、可用额度为零均输出明确的停止原因、未完成行数、预留与实扣对账。
"""

from __future__ import annotations

import hashlib
import json
import math
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from xhsearch import providers, runner, transport
from xhsearch.config import Budget, Channels, Settings
from xhsearch.rows import Row

UTC = timezone.utc
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
TIKHUB_ONLY = {"tikhub": "t-key"}
BOTH_KEYS = {"tikhub": "t-key", "socialdatax": "s-key"}
PRICE_XHS = 0.072
PRICE_SDX = 0.10


def _note_id(tag: str) -> str:
    return "a" * 8 + hashlib.md5(tag.encode("utf-8")).hexdigest()[:16]


def _xhs_row(record_id: str, *, age_days: float = 1.0, with_token: bool = False) -> Row:
    nid = _note_id(record_id)
    suffix = "?xsec_token=tok_valid_123456&xsec_source=pc_feed" if with_token else ""
    return Row(
        record_id=record_id,
        link_cell=f"https://www.xiaohongshu.com/explore/{nid}{suffix}",
        publish_time_ms=int((NOW - timedelta(days=age_days)).timestamp() * 1000),
    )


def _ok_comments(count: int = 150, *, folded_replies: int = 0) -> transport.Response:
    comments = []
    if count > 0:
        for idx in range(max(1, folded_replies)):
            comments.append({
                "id": f"c_{idx}",
                "content": f"评论 {idx}",
                "like_count": 5,
                "ip_location": "Shanghai",
                "show_tags_v2": [{"type": "user_top"}] if idx == 0 else [],
                "user": {"nickname": f"路人{idx}"},
                "sub_comments": [],
                "sub_comment_count": 5 if idx < folded_replies else 0,
                "sub_comment_has_more": idx < folded_replies,
            })
    return transport.Response(200, "application/json", json.dumps({
        "code": 200,
        "request_id": "th-c",
        "data": {
            "code": 0,
            "success": True,
            "data": {
                "comments": comments,
                "comment_count": count,
                "comment_count_l1": count,
                "all_sort_strategies": [{"type": "default"}],
                "user_id": "u_author",
            },
        },
    }, ensure_ascii=False), "th-c")


def _ok_replies() -> transport.Response:
    return transport.Response(200, "application/json", json.dumps({
        "code": 200,
        "request_id": "th-r",
        "data": {
            "code": 0,
            "success": True,
            "data": {
                "comments": [{
                    "id": "sub_1",
                    "content": "楼中楼回复",
                    "like_count": 1,
                    "ip_location": "Beijing",
                    "show_tags_v2": [],
                    "user": {"nickname": "回复者"},
                }],
            },
        },
    }, ensure_ascii=False), "th-r")


def _ok_detail() -> transport.Response:
    return transport.Response(200, "application/json", json.dumps({
        "code": 200,
        "request_id": "th-d",
        "data": {
            "code": 0,
            "success": True,
            "data": [{
                "note_list": [{
                    "liked_count": 120,
                    "collected_count": 30,
                    "shared_count": 8,
                    "comments_count": 150,
                    "in_censor": False,
                }],
            }],
        },
    }, ensure_ascii=False), "th-d")


def _ok_web_detail() -> transport.Response:
    return transport.Response(200, "application/json", json.dumps({
        "code": 200,
        "request_id": "th-wd",
        "data": {
            "ok": True,
            "status": 200,
            "code": 0,
            "success": True,
            "msg": "成功",
            "data": {
                "items": [{
                    "model_type": "note",
                    "note_card": {
                        "note_id": "x",
                        "title": "t",
                        "interact_info": {
                            "comment_count": "150",
                            "liked_count": "120",
                            "collected_count": "30",
                            "share_count": "8",
                        },
                    },
                }],
            },
        },
    }, ensure_ascii=False), "th-wd")


def _tikhub_err(status: int, message: str) -> transport.Response:
    return transport.Response(status, "application/json", json.dumps({
        "detail": {"code": status, "message_zh": message, "request_id": "th-err"},
    }, ensure_ascii=False), "th-err")


def _sdx_ok_comments(count: int = 150) -> transport.Response:
    return transport.Response(200, "application/json", json.dumps({
        "items": [{"content": "好", "like_count": 2, "is_pinned": False,
                   "is_author_comment": False, "ip_location": "上海",
                   "author": {"name": "路人"}}],
        "comment_count": count,
        "top_level_comment_count": count,
        "points": {"cost": 10, "balance": 5000},
    }, ensure_ascii=False), "sdx-c")


class TestFixedPointAndTicketInvariants(unittest.TestCase):
    """定点货币与单次预留凭证的数学不变量。"""

    def test_fixed_point_eliminates_binary_float_drift(self):
        # IEEE-754 下 3 * (0.01 * 7.2) == 0.21600000000000003 > 0.216，定点预算必须精确放行 3 次、拦截第 4 次。
        budget = runner.RunBudget(Budget(max_yuan_per_run=0.216))
        t1 = budget.reserve_attempt(1, 0.01 * 7.2)
        t2 = budget.reserve_attempt(1, 0.01 * 7.2)
        t3 = budget.reserve_attempt(1, 0.01 * 7.2)
        self.assertIsNotNone(t1)
        self.assertIsNotNone(t2)
        self.assertIsNotNone(t3)
        self.assertIsNone(budget.reserve_attempt(1, 0.01 * 7.2))
        self.assertIn("金额上限", budget.stopped_reason)
        for t in (t1, t2, t3):
            self.assertTrue(t.commit())
        self.assertEqual(budget.calls, 3)
        self.assertEqual(budget.yuan, 0.216)
        self.assertEqual(budget.reserved_yuan, 0.0)
        self.assertEqual(budget.charged_yuan, 0.216)

    def test_thousands_of_reserve_and_release_cycles_leave_zero_residual(self):
        budget = runner.RunBudget(Budget(max_yuan_per_run=50.0))
        for i in range(2000):
            ticket = budget.reserve_attempt(1, 0.072 if i % 2 == 0 else 0.0072)
            self.assertIsNotNone(ticket)
            if i % 2 == 0:
                self.assertTrue(ticket.release_free())
            else:
                self.assertTrue(ticket.abort_unsent())
        self.assertEqual(budget.minor_yuan, 0)
        self.assertEqual(budget.yuan, 0.0)
        self.assertEqual(budget.reserved_yuan, 0.0)
        self.assertEqual(budget.calls, 1000)  # release_free 保留已发出次数，abort_unsent 退回未发出次数

    def test_concurrent_double_release_and_commit_on_same_ticket_is_strictly_idempotent(self):
        budget = runner.RunBudget(Budget(max_yuan_per_run=1.0))
        anchor = budget.reserve_attempt(1, 0.072)
        self.assertIsNotNone(anchor)
        self.assertTrue(anchor.commit())

        contested = budget.reserve_attempt(1, 0.072)
        self.assertIsNotNone(contested)
        barrier = threading.Barrier(16)
        outcomes: list[bool] = []
        guard = threading.Lock()

        def worker(idx: int) -> None:
            barrier.wait()
            if idx % 3 == 0:
                ok = contested.release_free()
            elif idx % 3 == 1:
                ok = contested.abort_unsent()
            else:
                ok = contested.release(sent=True)
            with guard:
                outcomes.append(ok)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(16)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()

        # 16 个并发线程同时争抢同一张票据：有且仅有 1 次状态迁移成功，绝不误退 anchor 的 0.072 元。
        self.assertEqual(outcomes.count(True), 1)
        self.assertEqual(outcomes.count(False), 15)
        self.assertEqual(budget.yuan, 0.072)
        self.assertEqual(budget.charged_yuan, 0.072)
        self.assertEqual(budget.released_yuan, 0.072)

    def test_unconfirmed_in_flight_ticket_on_crash_is_retained_not_refunded(self):
        """行中途崩溃退出、票据仍处于未确认的 reserved 状态时，按「结果未知按可能收费保留」入账。"""
        budget = runner.RunBudget(Budget(max_yuan_per_run=1.0))
        row_scope = budget.reserve_row(3, 0.216)
        self.assertIsNotNone(row_scope)
        in_flight = row_scope.reserve_attempt(1, 0.072)
        self.assertIsNotNone(in_flight)
        # 模拟传输过程中发生未捕获中断：未调 commit 也未调 release_free，直接触发 finally 的 close()。
        row_scope.close()
        self.assertEqual(in_flight.state, "committed")
        self.assertEqual(budget.calls, 1)
        self.assertEqual(budget.yuan, 0.072)
        self.assertEqual(budget.reserved_yuan, 0.0)
        self.assertEqual(budget.charged_yuan, 0.072)


class TestPreSendBudgetGuardScenarios(unittest.TestCase):
    """核对每个出站点：超时重试、429、明确免单、多步骤中途触顶、多表并发与零可用额度。"""

    def setUp(self):
        self.settings = Settings()
        self.settings.max_concurrency = 1
        self.settings.soft_deadline_seconds = 0
        self.settings.detail_within_days = 0
        self.settings.visibility_check = True
        self.settings.latest_comments_over = 20

    def test_blocked_expensive_retry_can_still_use_cheaper_backup(self):
        self.settings.channels = Channels(order={"xhs": ["socialdatax", "tikhub"]})
        self.settings.latest_comments_over = None
        self.settings.visibility_check = False
        self.settings.budget = Budget(max_yuan_per_run=0.18)
        budget = runner.RunBudget(self.settings.budget)
        with mock.patch.object(transport, "request", side_effect=[
            transport.Response(0, "", "timeout", in_doubt=True), _ok_comments(15)
        ]) as send:
            report = runner.refresh([_xhs_row("fallback")], BOTH_KEYS, self.settings,
                                    now=NOW, budget=budget, forced=True)
        self.assertEqual([c.args[0] for c in send.call_args_list], ["POST", "GET"])
        self.assertEqual(budget.calls, 2)
        self.assertEqual(budget.yuan, 0.172)
        self.assertEqual(report.cost_yuan, 0.172)

    def test_timeout_in_doubt_retry_blocked_at_exact_cap_and_50_yuan_boundary(self):
        # 1) 单行 0.216 元上限：default + latest_v2 成功，detail 首次超时（in_doubt=True），第 4 次重试必须被拦下。
        self.settings.budget = Budget(max_yuan_per_run=0.216, max_records_per_run=10)
        budget_one = runner.RunBudget(self.settings.budget)
        sent_one: list[str] = []
        detail_seen = False

        def fake_one(method, url, *args, **kwargs):
            nonlocal detail_seen
            sent_one.append(url)
            if "get_image_note_detail" in url and not detail_seen:
                detail_seen = True
                return transport.Response(0, "", "timeout", in_doubt=True)
            if "get_image_note_detail" in url:
                return _ok_detail()
            return _ok_comments(150)

        with mock.patch.object(transport, "request", new=fake_one), \
             mock.patch("time.sleep", new=lambda _: None):
            report_one = runner.refresh([_xhs_row("r0")], TIKHUB_ONLY, self.settings,
                                        now=NOW, budget=budget_one, forced=True)

        self.assertEqual(len(sent_one), 3, "第 4 次越界重试绝不能发出")
        self.assertEqual(budget_one.calls, 3)
        self.assertEqual(budget_one.yuan, 0.216)
        self.assertEqual(report_one.cost_yuan, 0.216)
        self.assertIn("金额上限", budget_one.stopped_reason)
        self.assertIn("金额上限", report_one.budget_stopped)

        # 2) 50 元档 231 行：前 230 行正常（690 次 = 49.680 元），尾行 3 类全部首次超时，第 695 次绝不能发出。
        self.settings.budget = Budget(max_yuan_per_run=50.0, max_records_per_run=300)
        budget_50 = runner.RunBudget(self.settings.budget)
        rows_231 = [_xhs_row(f"b_{i}") for i in range(231)]
        tail_nid = _note_id("b_230")
        timed_out_kinds: set[str] = set()
        attempts_50 = 0
        charged_50 = 0.0

        def fake_50(method, url, *args, **kwargs):
            nonlocal attempts_50, charged_50
            attempts_50 += 1
            kind = ("detail" if "get_image_note_detail" in url
                    else "latest_v2" if "latest_v2" in url
                    else "default")
            if f"note_id={tail_nid}" in url and kind not in timed_out_kinds:
                timed_out_kinds.add(kind)
                charged_50 += PRICE_XHS
                return transport.Response(0, "", "timeout", in_doubt=True)
            charged_50 += PRICE_XHS
            return _ok_detail() if kind == "detail" else _ok_comments(150)

        with mock.patch.object(transport, "request", new=fake_50), \
             mock.patch("time.sleep", new=lambda _: None):
            report_50 = runner.refresh(rows_231, TIKHUB_ONLY, self.settings,
                                       now=NOW, budget=budget_50, forced=True)

        self.assertEqual(attempts_50, 694, "50 元档第 695 次 0.072 元请求绝不能发出")
        self.assertEqual(budget_50.calls, 694)
        self.assertTrue(math.isclose(charged_50, 49.968, rel_tol=0, abs_tol=1e-9))
        self.assertEqual(budget_50.yuan, 49.968)
        self.assertEqual(report_50.cost_yuan, 49.968)
        self.assertIn("金额上限", report_50.budget_stopped)

    def test_429_releases_yuan_for_retry_and_respects_call_cap(self):
        # 场景 A：金额上限刚好只够 1 次付费评论（0.072 元），首次 429 免单释放金额后，退避重试仍可成功完成。
        self.settings.visibility_check = False
        self.settings.latest_comments_over = None
        row = _xhs_row("rl_ok")
        row.consecutive_failures = 1  # 不额外预留空壳确认 detail
        self.settings.budget = Budget(max_yuan_per_run=0.072, max_calls_per_run=2)
        budget_a = runner.RunBudget(self.settings.budget)
        replies_a = iter([_tikhub_err(429, "请求过于频繁"), _ok_comments(30)])
        sent_a = 0

        def fake_a(method, url, *args, **kwargs):
            nonlocal sent_a
            sent_a += 1
            return next(replies_a)

        with mock.patch.object(transport, "request", new=fake_a), \
             mock.patch("time.sleep", new=lambda _: None):
            report_a = runner.refresh([row], TIKHUB_ONLY, self.settings,
                                      now=NOW, budget=budget_a, forced=True)

        self.assertEqual(sent_a, 2)
        self.assertEqual(report_a.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(budget_a.calls, 2)
        self.assertEqual(budget_a.free_waived_calls, 1)
        self.assertEqual(budget_a.released_yuan, 0.072)
        self.assertEqual(budget_a.yuan, 0.072)
        self.assertEqual(report_a.cost_yuan, 0.072)

        # 场景 B：调用次数上限 = 1，首次 429 占掉 1 次出站调用，退避后的第 2 次在发出前被次数上限拦下并顺延。
        row_b = _xhs_row("rl_cap")
        row_b.consecutive_failures = 1
        self.settings.budget = Budget(max_yuan_per_run=1.0, max_calls_per_run=1)
        budget_b = runner.RunBudget(self.settings.budget)
        sent_b = 0

        def fake_b(method, url, *args, **kwargs):
            nonlocal sent_b
            sent_b += 1
            return _tikhub_err(429, "请求过于频繁")

        with mock.patch.object(transport, "request", new=fake_b), \
             mock.patch("time.sleep", new=lambda _: None):
            report_b = runner.refresh([row_b], TIKHUB_ONLY, self.settings,
                                      now=NOW, budget=budget_b, forced=True)

        self.assertEqual(sent_b, 1, "次数触顶后 429 的退避重打不能发出")
        self.assertEqual(report_b.outcomes[0].status, runner.STATUS_DEFERRED)
        self.assertEqual(report_b.outcomes[0].fields, {})
        self.assertEqual(report_b.unfinished_rows, 1)
        self.assertEqual(budget_b.records, 0)
        self.assertEqual(budget_b.calls, 1)
        self.assertEqual(budget_b.yuan, 0.0)
        self.assertEqual(report_b.cost_yuan, 0.0)
        self.assertIn("调用次数上限", report_b.budget_stopped)

    def test_explicit_free_waiver_releases_yuan_while_chargeable_error_retains_it(self):
        self.settings.visibility_check = False
        self.settings.latest_comments_over = None

        # 1) 供应商在 JSON 信封里明确声明「本次请求不会被扣费」（即便 HTTP 200 错误信封也认免单，释放金额）。
        waiver_200 = transport.Response(200, "application/json", json.dumps({
            "code": 200,
            "detail": {"code": 5001, "message_zh": "上游临时繁忙，本次请求不会被扣费"},
        }, ensure_ascii=False), "th-free")
        row1 = _xhs_row("free_row")
        row1.consecutive_failures = 1
        budget_free = runner.RunBudget(Budget(max_yuan_per_run=0.50))
        with mock.patch.object(transport, "request", return_value=waiver_200), \
             mock.patch("time.sleep", new=lambda _: None):
            rep_free = runner.refresh([row1], TIKHUB_ONLY, self.settings,
                                      now=NOW, budget=budget_free, forced=True)
        self.assertEqual(budget_free.calls, 1)
        self.assertEqual(budget_free.yuan, 0.0)
        self.assertEqual(budget_free.released_yuan, 0.072)
        self.assertEqual(rep_free.cost_yuan, 0.0)

        # 2) 反例：HTTP 200 业务里层错误（无免单声明，且评论内容里恰好带「不扣费」字样不能误触发免单）→ 必须保留计费。
        billed_200 = transport.Response(200, "application/json", json.dumps({
            "code": 200,
            "data": {"code": -1, "success": False, "echo_query": "不会扣费", "msg": "内部查询失败"},
        }, ensure_ascii=False), "th-billed")
        row2 = _xhs_row("billed_err_row")
        row2.consecutive_failures = 1
        budget_billed = runner.RunBudget(Budget(max_yuan_per_run=0.50))
        with mock.patch.object(transport, "request", return_value=billed_200), \
             mock.patch("time.sleep", new=lambda _: None):
            rep_billed = runner.refresh([row2], TIKHUB_ONLY, self.settings,
                                        now=NOW, budget=budget_billed, forced=True)
        self.assertEqual(budget_billed.calls, 1)
        self.assertEqual(budget_billed.yuan, 0.072)
        self.assertEqual(budget_billed.released_yuan, 0.0)
        self.assertEqual(rep_billed.cost_yuan, 0.072)

    def test_partial_row_multi_step_stops_mid_row_with_clean_reason_and_defers_rest(self):
        """单行含 default + latest_v2 + 2 页楼中楼 + detail（共 5 步，悲观预留 5 * 0.072 = 0.360 元）。
        上限设为 0.360 元：若 default 与 latest_v2 各发生 1 次超时重试（耗掉 4 * 0.072 = 0.288 元），
        则第 1 页楼中楼（第 5 次 = 0.360 元）完成后，第 2 页楼中楼与 detail 均在出站前被拦下；
        已到手的评论与第 1 页楼中楼照常落表，第 2 行整行顺延，停止原因、未完成数与对账全部一致。"""
        self.settings.reply_pages_per_post = 2
        self.settings.negative_keywords = ["差评"]
        self.settings.budget = Budget(max_yuan_per_run=0.360, max_records_per_run=10)
        budget = runner.RunBudget(self.settings.budget)

        rows = [_xhs_row("multi_0"), _xhs_row("multi_1")]
        first_nid = _note_id("multi_0")
        seen_timeouts: set[str] = set()
        outbound_paths: list[str] = []

        def fake(method, url, *args, **kwargs):
            if "get_note_sub_comments" in url:
                kind = "replies"
            elif "get_image_note_detail" in url:
                kind = "detail"
            elif "latest_v2" in url:
                kind = "latest_v2"
            else:
                kind = "default"
            outbound_paths.append(kind)
            if f"note_id={first_nid}" in url and kind in ("default", "latest_v2") and kind not in seen_timeouts:
                seen_timeouts.add(kind)
                return transport.Response(0, "", "timeout", in_doubt=True)
            if kind == "replies":
                return _ok_replies()
            if kind == "detail":
                return _ok_detail()
            return _ok_comments(150, folded_replies=2)

        with mock.patch.object(transport, "request", new=fake), \
             mock.patch("time.sleep", new=lambda _: None):
            report = runner.refresh(rows, TIKHUB_ONLY, self.settings,
                                    now=NOW, budget=budget, forced=True)

        # default(超时+成功=2) + latest_v2(超时+成功=2) + replies第1页(成功=1) = 5 次 = 0.360 元；
        # replies第2页、detail、以及第 2 行全部在发送前被拦截！
        self.assertEqual(outbound_paths, ["default", "default", "latest_v2", "latest_v2", "replies"])
        self.assertEqual(budget.calls, 5)
        self.assertEqual(budget.yuan, 0.360)
        self.assertEqual(report.cost_yuan, 0.360)
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        self.assertEqual(report.outcomes[1].status, runner.STATUS_DEFERRED)
        self.assertEqual(report.unfinished_rows, 1)
        self.assertIn("金额上限", report.budget_stopped)
        self.assertIn("1 行未处理", report.aborted_reason)
        reason_col = report.outcomes[0].fields[self.settings.fields.failure_reason]
        self.assertIn("本轮额度不够", reason_col)
        snap = budget.snapshot()
        self.assertEqual(snap["reserved_yuan"], 0.0)
        self.assertEqual(snap["charged_yuan"], 0.360)
        self.assertEqual(snap["remaining_yuan"], 0.0)

    def test_web_detail_fallback_and_backup_channel_are_blocked_when_cap_is_reached(self):
        """app_v2 详情 400 免单后切 web_v3，若此前重试已吃满调用次数上限，web_v3 和备胎均不得越界发出。"""
        self.settings.channels = Channels(order={"xhs": ["tikhub", "socialdatax"]})
        self.settings.latest_comments_over = None
        row = _xhs_row("web_cap", with_token=True)
        # 双通道：comments(2) + detail(2) + web_detail(1) = 预留 5 次调用。设上限 = 5 次。
        # 让 comments 先发生 3 次 500 传输尝试（第 3 次成功，耗 3 次调用），再让 app_v2 detail 发生 2 次（500 + 400 免单，耗 2 次），
        # 此时累计 5 次已满上限，web_v3 与 SocialDataX 备胎都必须在出站前被拦下！
        self.settings.budget = Budget(max_calls_per_run=5, max_yuan_per_run=5.0)
        budget = runner.RunBudget(self.settings.budget)
        seq = iter([
            _tikhub_err(500, "上游抖动 1"),
            _tikhub_err(500, "上游抖动 2"),
            _ok_comments(10),
            _tikhub_err(500, "详情抖动 1"),
            _tikhub_err(400, "请求失败，请重试。本次请求不会被扣费。"),
        ])
        sent: list[str] = []

        def fake(method, url, *args, **kwargs):
            sent.append(f"{method} {url}")
            return next(seq)

        with mock.patch.object(transport, "request", new=fake), \
             mock.patch("time.sleep", new=lambda _: None):
            report = runner.refresh([row], BOTH_KEYS, self.settings,
                                    now=NOW, budget=budget, forced=True)

        self.assertEqual(len(sent), 5, "达到 5 次调用上限后，web_v3 和 SocialDataX 均不能再发出")
        self.assertFalse(any("fetch_note_detail" in u for u in sent))
        self.assertFalse(any(u.startswith("POST ") for u in sent))
        self.assertEqual(budget.calls, 5)
        self.assertEqual(budget.yuan, PRICE_XHS)  # 仅第 3 次 comments 计费，4 次 500/400 全部免单释放
        self.assertEqual(report.cost_yuan, PRICE_XHS)
        self.assertIn("调用次数上限", report.budget_stopped)

    def test_multi_table_concurrent_runs_never_exceed_shared_budget(self):
        """多表 + 多线程并发共享同一个 RunBudget（含随机超时重试与 429 免单释放），绝不越界。"""
        self.settings.max_concurrency = 6
        self.settings.budget = Budget(max_yuan_per_run=1.50, max_records_per_run=100)
        shared_budget = runner.RunBudget(self.settings.budget)
        shared_share = runner.FetchShare()

        tables = [[_xhs_row(f"t{t}_r{r}") for r in range(6)] for t in range(3)]
        wire_lock = threading.Lock()
        wire_attempts = 0
        wire_charged_minor = 0
        over_cap_at: list[int] = []
        cap_minor = runner._to_minor_yuan(1.50)
        price_minor = runner._to_minor_yuan(PRICE_XHS, is_charge=True)

        def fake(method, url, *args, **kwargs):
            nonlocal wire_attempts, wire_charged_minor
            with wire_lock:
                wire_attempts += 1
                idx = wire_attempts
                # 每第 5 次模拟 429 免单，每第 4 次模拟 in_doubt 超时（计费），其余 200 OK（计费）
                if idx % 5 == 0:
                    return _tikhub_err(429, "请求过于频繁")
                wire_charged_minor += price_minor
                if wire_charged_minor > cap_minor:
                    over_cap_at.append(idx)
                if idx % 4 == 0:
                    return transport.Response(0, "", "timeout", in_doubt=True)
            return _ok_detail() if "get_image_note_detail" in url else _ok_comments(150)

        reports: list[runner.RunReport] = []
        rep_lock = threading.Lock()

        def run_table(table_rows: list[Row]) -> None:
            rep = runner.refresh(
                table_rows, TIKHUB_ONLY, self.settings,
                now=NOW, budget=shared_budget, share=shared_share, forced=True,
            )
            with rep_lock:
                reports.append(rep)

        with mock.patch.object(transport, "request", new=fake), \
             mock.patch("time.sleep", new=lambda _: None):
            threads = [threading.Thread(target=run_table, args=(tbl,)) for tbl in tables]
            for th in threads:
                th.start()
            for th in threads:
                th.join()

        self.assertEqual(over_cap_at, [], "并发多表运行中任何一次出站实扣都不得越过 ¥1.50 硬上限")
        self.assertEqual(shared_budget.calls, wire_attempts)
        expected_yuan = runner._from_minor_yuan(wire_charged_minor)
        self.assertLessEqual(expected_yuan, 1.50)
        self.assertEqual(shared_budget.yuan, expected_yuan)
        total_report_yuan = runner._from_minor_yuan(
            sum(runner._to_minor_yuan(r.cost_yuan) for r in reports)
        )
        self.assertEqual(total_report_yuan, expected_yuan)
        snap = shared_budget.snapshot()
        self.assertEqual(snap["reserved_yuan"], 0.0)
        self.assertEqual(snap["reserved_calls"], 0)
        self.assertEqual(snap["charged_yuan"], expected_yuan)
        self.assertIn("金额上限", snap["stopped_reason"])
        total_unfinished = sum(r.unfinished_rows for r in reports)
        self.assertGreater(total_unfinished, 0)

    def test_zero_available_budget_sends_zero_requests_and_defers_all_rows(self):
        """可用额度为零（显式 available_yuan=0 / strict_zero=True，以及前表已耗尽剩余额度为零）时 0 出站。"""
        rows = [_xhs_row("z0"), _xhs_row("z1")]

        # 1) 显式可用金额为 0
        for zero_budget in (
            runner.RunBudget(Budget(max_yuan_per_run=0.0), strict_zero=True),
            runner.RunBudget(Budget(max_yuan_per_run=10.0), available_yuan=0.0),
        ):
            with mock.patch.object(transport, "request",
                                   side_effect=AssertionError("0 可用额度绝不该发请求")):
                rep = runner.refresh(rows, TIKHUB_ONLY, self.settings,
                                     now=NOW, budget=zero_budget, forced=True)
            self.assertEqual(rep.unfinished_rows, 2)
            self.assertEqual([o.status for o in rep.outcomes], [runner.STATUS_DEFERRED] * 2)
            self.assertEqual(zero_budget.calls, 0)
            self.assertEqual(zero_budget.yuan, 0.0)
            self.assertEqual(rep.cost_yuan, 0.0)
            self.assertIn("金额上限", rep.budget_stopped)
            self.assertEqual(zero_budget.remaining_yuan, 0.0)

        # 2) 跨表共享预算：表 1 刚好花完 0.216 元（剩余可用额度 = 0），表 2 进入时 0 请求、整表顺延。
        shared = runner.RunBudget(Budget(max_yuan_per_run=0.216))
        with mock.patch.object(
            transport, "request",
            side_effect=lambda m, u, *a, **k: _ok_detail() if "detail" in u else _ok_comments(150),
        ):
            rep1 = runner.refresh([_xhs_row("t1_0")], TIKHUB_ONLY, self.settings,
                                  now=NOW, budget=shared, forced=True)
        self.assertEqual(rep1.cost_yuan, 0.216)
        self.assertEqual(shared.remaining_yuan, 0.0)

        with mock.patch.object(transport, "request",
                               side_effect=AssertionError("前表已耗尽额度，后表绝不该发请求")):
            rep2 = runner.refresh(rows, TIKHUB_ONLY, self.settings,
                                  now=NOW, budget=shared, forced=True)
        self.assertEqual(rep2.unfinished_rows, 2)
        self.assertEqual(rep2.cost_yuan, 0.0)
        self.assertIn("金额上限", rep2.budget_stopped)


if __name__ == "__main__":
    unittest.main()
