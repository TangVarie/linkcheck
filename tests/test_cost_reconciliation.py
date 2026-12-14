"""将费用、覆盖与未完成（待核）状态分开及共享账户余额差去重对账（Task F 专项单测）。

全部离线运行，仅用标准库与合成占位数据（零真实凭据、零真实客户或人名、零真实余额）。
覆盖：
1. 标准化七列分类账：`attempts`, `reserved`, `explicit_free`, `unknown_pending`,
   `confirmed_spend`, `kept_items`, `currency`（结果未知显示「待核」，明确免单不计为节省）；
2. 64 次明确免单 HTTP 400 模拟：实扣 0、尝试 64 次、入库 0、明确免单 64 次，严禁将免单标为成本节省；
3. 参数回显防伪造免单（词中含「不扣费」但错误信封未写免单时归入结果未知待核，绝不漏记预算占用）；
4. 巡查（`runner.py`）：首次预留、在途 `reserved`、`in_doubt=True` 超时待核、HTTP 200 实扣（有效观测 >0 vs 空壳 0）、
   同篇共享（`FetchShare`）不重复计次计费计入库、行级异常隔离（`ROB-003`）不丢已发生账目、`EVENT_TABLE` 结构化输出；
5. 搜索可见试跑与每日日检（`visibility.py` / `search_daily.py`）：预扣存盘、免单退钱保次数、2xx 确认实扣、
   非 2xx/超时转待核、旧版无分项进度文件无损迁移为待核、跨天/跨月归档与单格裁剪保留分类账；
6. 共享供应商账户余额差对账（`balance.reconcile_shared_balance`）：支持纯差额（`balance_delta`）对账、
   输出零原始余额（`raw_balance_included=False`，不含 `balance_before`/`balance_after`）、
   严禁携带密钥或原始余额字段（含嵌套列表/字典），与外部语料（`JevforCoentent` 账本形状）跨币种联合对账时
   共享账户余额差只计一次，绝不与各服务分项实扣重复累加。
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from tests.test_search_trial import ok as ok_search_page, page_of
from tests.test_trial_panel import Clock, settings_store
from tests.test_search_daily import DailyTable, WORD_A, WORD_B, bj
from xhsearch import balance, providers, runner, search_daily, transport, visibility
from xhsearch.config import Budget, Channels, Settings
from xhsearch.rows import Row

UTC = timezone.utc
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
TIKHUB_ONLY = {"tikhub": "synthetic-key"}
PRICE_XHS = 0.072


def _synthetic_note_id(tag: str) -> str:
    return "a" * 8 + hashlib.md5(tag.encode("utf-8")).hexdigest()[:16]


def _xhs_row(record_id: str, *, age_days: float = 1.0, url_override: str = "") -> Row:
    nid = _synthetic_note_id(record_id)
    link = url_override or f"https://www.xiaohongshu.com/explore/{nid}"
    return Row(
        record_id=record_id,
        link_cell=link,
        publish_time_ms=int((NOW - timedelta(days=age_days)).timestamp() * 1000),
    )


def _ok_comments(count: int = 12) -> transport.Response:
    comments = [{
        "id": "c_0",
        "content": "合成评论文本",
        "like_count": 2,
        "ip_location": "Shanghai",
        "show_tags_v2": [],
        "user": {"nickname": "占位读者"},
        "sub_comments": [],
        "sub_comment_count": 0,
        "sub_comment_has_more": False,
    }] if count > 0 else []
    return transport.Response(200, "application/json", json.dumps({
        "code": 200,
        "request_id": "req-ok",
        "data": {
            "code": 0,
            "success": True,
            "data": {
                "comments": comments,
                "comment_count": count,
                "comment_count_l1": count,
                "all_sort_strategies": [{"type": "default"}],
                "user_id": "u_synth",
            },
        },
    }, ensure_ascii=False), "req-ok")


def _empty_shell_200() -> transport.Response:
    """HTTP 200 空壳响应（TikHub 照常计费，但无有效帖子观测）。"""
    return transport.Response(200, "application/json", json.dumps({
        "code": 200,
        "request_id": "req-shell",
        "data": {"code": 0, "success": True, "data": {}},
    }), "req-shell")


def _explicit_free_400() -> transport.Response:
    return transport.Response(400, "application/json", json.dumps({
        "code": 400,
        "detail": {
            "code": 400,
            "message": "Request failed, please retry; this request will not be charged.",
            "message_zh": "请求失败，请重试，本次请求不会被扣费。",
        },
    }, ensure_ascii=False), "req-free400")


def _timeout_in_doubt() -> transport.Response:
    return transport.Response(
        0, "", "timed out reading response", "", not_sent=False, in_doubt=True
    )


def _not_sent_connect_error() -> transport.Response:
    return transport.Response(
        0, "", "connection refused before send", "", not_sent=True, in_doubt=False
    )


class TestSpendLedgerAndSharedReconciliation(unittest.TestCase):
    """核心分类账不变量、64 次免单模拟、防泄密/防原始余额泄漏与跨仓（Jev + LC）共享账户去重对账。"""

    def test_required_seven_columns_and_fixed_point_precision(self):
        # 693 次 × ¥0.072 = ¥49.896（定点整数纳元，零浮点漂移）
        led = balance.build_spend_ledger(
            attempts=693,
            reserved=0.0,
            explicit_free=0,
            unknown_pending=0.0,
            confirmed_spend=693 * PRICE_XHS,
            confirmed_calls=693,
            kept_items=231,
            currency="CNY",
            service="linkcheck.patrol",
        ).to_dict()
        for col in balance.LEDGER_COLUMNS:
            self.assertIn(col, led)
        self.assertEqual(led["attempts"], 693)
        self.assertEqual(led["reserved"], 0.0)
        self.assertEqual(led["explicit_free"], 0)
        self.assertEqual(led["unknown_pending"], 0.0)
        self.assertEqual(led["confirmed_spend"], 49.896)
        self.assertEqual(led["kept_items"], 231)
        self.assertEqual(led["currency"], "CNY")
        self.assertEqual(led["pending_status"], "已结清")
        self.assertFalse(led["historical_waiver_is_savings"])
        self.assertTrue(led["historical_free_not_savings"])

        as_usd = balance.convert_ledger_currency(led, "USD", usd_to_cny=7.2)
        self.assertEqual(as_usd.confirmed_spend, 6.93)
        self.assertEqual(as_usd.currency, "USD")

    def test_64_explicit_free_400_reports_zero_spend_64_attempts_zero_kept_and_not_savings(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = visibility.State(pathlib.Path(tmp) / "state.json")
            words = [f"占位词{i:02d}" for i in range(64)]
            state.register(words)
            ordered = [(w, visibility.keyword_hash(w)) for w in words]
            round_64 = visibility.Round("sim64", "general", 1, 64, "64次免单模拟")

            result = visibility.run_round(
                round_64,
                ordered,
                state,
                "synthetic-key",
                send=lambda _req, _timeout: _explicit_free_400(),
                sleep=lambda _s: None,
                clock=lambda: 1_765_600_000.0,
                log=lambda _m: None,
                pace=0.0,
            )
            ledger = result.cost_ledger()
            self.assertEqual(ledger["attempts"], 64)
            self.assertEqual(ledger["explicit_free"], 64)
            self.assertEqual(ledger["confirmed_spend"], 0.0)
            self.assertEqual(ledger["unknown_pending"], 0.0)
            self.assertEqual(ledger["reserved"], 0.0)
            self.assertEqual(ledger["kept_items"], 0)
            self.assertEqual(ledger["currency"], "CNY")
            self.assertFalse(ledger["historical_waiver_is_savings"])

            recon = balance.reconcile_shared_balance(
                local_ledger=ledger,
                balance_delta=0.0,
                account_currency="USD",
                usd_to_cny=7.2,
            )
            self.assertEqual(recon["status"], "reconciled_zero")
            self.assertEqual(recon["total_deduplicated_spend"], 0.0)
            self.assertEqual(recon["local_confirmed_spend"], 0.0)
            self.assertEqual(recon["local_explicit_free"], 64)
            self.assertAlmostEqual(recon["waived_not_savings_amount"], 0.64, places=6)
            self.assertFalse(recon["historical_waiver_is_savings"])
            self.assertIn("不计为成本节省", recon["note"])
            self.assertNotIn("balance_before", recon)
            self.assertNotIn("balance_after", recon)

    def test_shared_account_reconciliation_with_jev_peer_counts_delta_once_and_omits_raw_balances(self):
        # LC 巡查花费 ¥0.72 ($0.10 确认实扣) + ¥0.144 ($0.02 待核)；
        # Jev 外部语料花费 $0.05 确认实扣 + 2 次待核 ($0.02) + 3 次明确免单 ($0.03)。
        lc_ledger = balance.build_spend_ledger(
            attempts=12,
            reserved=0.0,
            explicit_free=0,
            unknown_pending=0.144,
            unknown_pending_calls=2,
            confirmed_spend=0.72,
            confirmed_calls=10,
            kept_items=10,
            currency="CNY",
            service="linkcheck.patrol",
        ).to_dict()
        # JevforCoentent PR #58 标准导出形状（unknown_pending 为次数、unknown_pending_spend 为金额）
        jev_peer_ledger = {
            "service": "jev.external_corpus",
            "provider": "tikhub",
            "currency": "USD",
            "window_start": "2026-12-13T08:00:00Z",
            "window_end": "2026-12-13T08:05:00Z",
            "attempts": 10,
            "reserved": 0.0,
            "reserved_calls": 0,
            "explicit_free": 3,
            "explicit_free_released": 0.03,
            "unknown_pending": 2,
            "unknown_pending_spend": 0.02,
            "unknown_status": "待核",
            "confirmed_calls": 5,
            "confirmed_spend": 0.05,
            "kept_items": 4,
            "shared_account": True,
            "reconciliation_policy": "per_account_delta_counted_once_no_key_sharing",
            "historical_free_not_savings": True,
        }

        # 共享账户净降幅 $0.25：已知确认实扣 $0.10 + $0.05 = $0.15，待核上限 $0.02 + $0.02 = $0.04，
        # 剩余 $0.06 为未归因/跨窗口差额；总去重支出必须只计一次 $0.25（绝不是 0.25 + 0.15 = 0.40）。
        recon = balance.reconcile_shared_balance(
            local_ledger=lc_ledger,
            peer_ledgers=[jev_peer_ledger],
            balance_delta=0.25,
            account_currency="USD",
            usd_to_cny=7.2,
            shared_account=True,
        )
        self.assertEqual(recon["status"], "shared_external_delta")
        self.assertEqual(recon["pending_status"], "待核")
        self.assertEqual(recon["local_confirmed_spend"], 0.10)
        self.assertEqual(recon["local_unknown_pending"], 0.02)
        self.assertEqual(recon["peer_confirmed_spend"], 0.05)
        self.assertEqual(recon["peer_unknown_pending"], 0.02)
        self.assertEqual(recon["known_confirmed_spend"], 0.15)
        self.assertEqual(recon["unconfirmed_within_pending"], 0.04)
        self.assertEqual(recon["external_or_unattributed_spend"], 0.06)
        self.assertEqual(recon["account_balance_delta"], 0.25)
        self.assertEqual(recon["total_deduplicated_spend"], 0.25)
        self.assertFalse(recon["secret_shared"])
        self.assertFalse(recon["raw_balance_included"])
        self.assertTrue(recon["balance_delta_counted_once"])
        self.assertNotIn("balance_before", recon)
        self.assertNotIn("balance_after", recon)

        # 使用进程内快照（before/after）调用时，导出结果同样不含任何原始余额字段
        recon_from_snap = balance.reconcile_shared_balance(
            local_ledger=lc_ledger,
            peer_ledgers=[jev_peer_ledger],
            balance_before=20.00,
            balance_after=19.75,
            account_currency="USD",
            usd_to_cny=7.2,
        )
        self.assertEqual(recon_from_snap["account_balance_delta"], 0.25)
        self.assertEqual(recon_from_snap["total_deduplicated_spend"], 0.25)
        self.assertNotIn("balance_before", recon_from_snap)
        self.assertNotIn("balance_after", recon_from_snap)

    def test_reconciliation_edge_modes_and_strict_secret_or_raw_balance_rejection(self):
        local = balance.build_spend_ledger(
            attempts=2, confirmed_spend=0.144, confirmed_calls=2, kept_items=2, currency="CNY"
        ).to_dict()

        # 1. 同时传 balance_delta 与 balance_before/after 拒绝歧义
        with self.assertRaises(ValueError):
            balance.reconcile_shared_balance(
                local_ledger=local, balance_delta=0.02, balance_before=10.0, balance_after=9.98
            )

        # 2. 余额读不到 -> balance_unavailable（待核），不报 0 差额，保留确认实扣
        unavail = balance.reconcile_shared_balance(local_ledger=local, account_currency="USD", usd_to_cny=7.2)
        self.assertEqual(unavail["status"], "balance_unavailable")
        self.assertEqual(unavail["pending_status"], "待核")
        self.assertIsNone(unavail["account_balance_delta"])
        self.assertEqual(unavail["total_deduplicated_spend"], 0.02)

        # 3. 窗口内充值/退款（负 delta 或 after > before）-> topup_detected，不冲抵实扣
        topup = balance.reconcile_shared_balance(
            local_ledger=local, balance_delta=-5.0, account_currency="USD", usd_to_cny=7.2
        )
        self.assertEqual(topup["status"], "topup_detected")
        self.assertTrue(topup["topup_or_refund_detected"])
        self.assertEqual(topup["balance_increase"], 5.0)
        self.assertEqual(topup["total_deduplicated_spend"], 0.02)
        self.assertNotIn("balance_before", topup)
        self.assertNotIn("balance_after", topup)

        # 4. 赠送额度抵扣或延迟入账（delta < confirmed）-> delta_below_confirmed（待核），去重支出仍取确认实扣
        shortfall = balance.reconcile_shared_balance(
            local_ledger=local, balance_delta=0.01, account_currency="USD", usd_to_cny=7.2
        )
        self.assertEqual(shortfall["status"], "delta_below_confirmed")
        self.assertEqual(shortfall["free_credit_or_delayed_gap"], 0.01)
        self.assertEqual(shortfall["total_deduplicated_spend"], 0.02)

        # 5. 严禁在对账载荷（含嵌套字典与列表）中夹带任何密钥或原始账户余额
        bad_payloads = [
            {**local, "api_key": "k-secret"},
            {**local, "headers": [{"Authorization": "Bearer secret"}]},
            {**local, "balance_before": 100.0},
            {**local, "nested": [{"account_balance": 50.0}]},
            {**local, "free_credit": 3.0},
        ]
        for bad in bad_payloads:
            with self.assertRaises(ValueError):
                balance.ledger_from_mapping(bad)
            with self.assertRaises(ValueError):
                balance.reconcile_shared_balance(local_ledger=local, peer_ledgers=[bad], balance_delta=0.02)


class TestPatrolLedgerSeparation(unittest.TestCase):
    """巡查（`runner.py`）：在途预留、明确免单、超时待核、0 vs >0 入库、同篇共享与异常隔离对账。"""

    def _settings(self) -> Settings:
        s = Settings(
            budget=Budget(max_yuan_per_run=10.0, max_calls_per_run=200),
            max_concurrency=2,
        )
        s.detail_within_days = 0
        s.safety.max_attempts = 1
        return s

    def test_run_budget_tracks_in_flight_reserved_confirmed_unknown_and_waived(self):
        rb = runner.RunBudget(Budget(max_yuan_per_run=1.0, max_calls_per_run=20))
        row_pool = rb.reserve_row(4, 4 * PRICE_XHS)
        self.assertIsNotNone(row_pool)
        assert row_pool is not None

        t_conf = row_pool.reserve_attempt(1, PRICE_XHS)
        t_unk = row_pool.reserve_attempt(1, PRICE_XHS)
        t_free = row_pool.reserve_attempt(1, PRICE_XHS)
        t_hold = row_pool.reserve_attempt(1, PRICE_XHS)
        assert t_conf and t_unk and t_free and t_hold

        # 在途阶段：4 张票都在飞，reserved = 4 * 0.072 = 0.288
        mid = rb.cost_ledger()
        self.assertEqual(mid["attempts"], 4)
        self.assertEqual(mid["reserved_calls"], 4)
        self.assertEqual(mid["reserved"], 0.288)
        self.assertEqual(mid["pending_status"], "待核")

        t_conf.commit()
        t_unk.commit(in_doubt=True)
        t_free.release_free()
        # t_hold 未显式结算即关闭行池（模拟行中断）：自动按结果未知保留为待核
        row_pool.close()

        done = rb.cost_ledger(kept_items=1)
        self.assertEqual(done["attempts"], 4)
        self.assertEqual(done["reserved"], 0.0)
        self.assertEqual(done["reserved_calls"], 0)
        self.assertEqual(done["explicit_free"], 1)
        self.assertEqual(done["explicit_free_amount"], 0.072)
        self.assertEqual(done["confirmed_calls"], 1)
        self.assertEqual(done["confirmed_spend"], 0.072)
        self.assertEqual(done["unknown_pending_calls"], 2)
        self.assertEqual(done["unknown_pending"], 0.144)
        self.assertEqual(done["kept_items"], 1)
        self.assertEqual(rb.yuan, 0.216)

    def test_patrol_refresh_separates_ok_empty_shell_free_waiver_timeout_and_shared_row(self):
        settings = self._settings()
        # row_ok1 与 row_dup 指向同一篇笔记（验证同篇共享不双计 attempts / confirmed_spend / kept_items）
        shared_url = f"https://www.xiaohongshu.com/explore/{_synthetic_note_id('shared')}"
        row_ok = _xhs_row("r_ok", url_override=shared_url)
        row_dup = _xhs_row("r_dup", url_override=shared_url)
        row_shell = Row(
            record_id="r_shell",
            link_cell=f"https://www.xiaohongshu.com/explore/{_synthetic_note_id('r_shell')}",
            publish_time_ms=int((NOW - timedelta(days=1.0)).timestamp() * 1000),
            consecutive_failures=1,
        )
        row_free = _xhs_row("r_free")
        row_timeout = _xhs_row("r_timeout")

        nid_shared = _synthetic_note_id("shared")
        nid_shell = _synthetic_note_id("r_shell")
        nid_free = _synthetic_note_id("r_free")

        def fake_request(method, url, headers, body=None, *, timeout=30.0):
            if nid_shared in url:
                return _ok_comments(count=18)
            if nid_shell in url:
                return _empty_shell_200()
            if nid_free in url:
                return _explicit_free_400()
            return _timeout_in_doubt()

        budget = runner.RunBudget(settings.budget)
        events: list[dict] = []
        with mock.patch.object(transport, "request", side_effect=fake_request), \
                mock.patch("time.sleep", return_value=None):
            report = runner.refresh(
                [row_ok, row_dup, row_shell, row_free, row_timeout],
                api_key=TIKHUB_ONLY,
                settings=settings,
                now=NOW,
                budget=budget,
            )

        runner.emit_run_events(report, events.append, project="SYNTH_01")
        ledger = report.cost_ledger()
        # 4 个独立笔记（r_dup 复用 r_ok，0 次额外请求）：
        # r_ok (200, 计费×1, kept=1) + r_shell (200 空壳, TikHub 计费×1, kept=0)
        # + r_free (400 免单×1, 0 元, kept=0) + r_timeout (超时 in_doubt 首次+重试×2, 待核 0.144, kept=0)
        self.assertEqual(ledger["attempts"], 5)
        self.assertEqual(ledger["reserved"], 0.0)
        self.assertEqual(ledger["explicit_free"], 1)
        self.assertEqual(ledger["explicit_free_amount"], 0.072)
        self.assertEqual(ledger["unknown_pending_calls"], 2)
        self.assertEqual(ledger["unknown_pending"], 0.144)
        self.assertEqual(ledger["confirmed_calls"], 2)
        self.assertEqual(ledger["confirmed_spend"], 0.144)
        self.assertEqual(ledger["kept_items"], 1)
        self.assertEqual(ledger["currency"], "CNY")
        self.assertEqual(ledger["pending_status"], "待核")
        self.assertAlmostEqual(report.cost_yuan, 0.288, places=6)
        self.assertAlmostEqual(budget.yuan, 0.288, places=6)

        summary_text = report.summary()
        self.assertIn("明确免单 1 次", summary_text)
        self.assertIn("结果未知（待核 ¥0.14）", summary_text)
        self.assertIn("确认实扣 ¥0.14", summary_text)

        table_events = [e for e in events if e.get("event") == runner.EVENT_TABLE]
        self.assertEqual(len(table_events), 1)
        self.assertEqual(table_events[0]["cost_ledger"], ledger)

        # 多表合并 + 仅凭账户余额差对账（零原始余额输出）
        merged = runner.merge_report_ledgers([report, report])
        self.assertEqual(merged["attempts"], 10)
        self.assertEqual(merged["confirmed_spend"], 0.288)
        self.assertEqual(merged["unknown_pending"], 0.288)
        self.assertEqual(merged["kept_items"], 2)

        recon = runner.reconcile_patrol_balance(
            report, balance_delta_usd=0.04, usd_to_cny=7.2, shared_account=True
        )
        self.assertEqual(recon["status"], "pending_verification")
        self.assertEqual(recon["local_confirmed_spend"], 0.02)
        self.assertEqual(recon["local_unknown_pending"], 0.02)
        self.assertEqual(recon["total_deduplicated_spend"], 0.04)
        self.assertNotIn("balance_before", recon)
        self.assertNotIn("balance_after", recon)

    def test_crashed_row_after_paid_fetch_preserves_spend_conservation(self):
        settings = self._settings()
        row_boom = _xhs_row("r_boom")
        budget = runner.RunBudget(settings.budget)

        with mock.patch.object(transport, "request", return_value=_ok_comments(count=10)), \
                mock.patch.object(runner.analyze, "decide", side_effect=RuntimeError("synthetic bug")):
            report = runner.refresh(
                [row_boom], api_key=TIKHUB_ONLY, settings=settings, now=NOW, budget=budget
            )

        self.assertEqual(report.outcomes[0].status, runner.STATUS_FAILED)
        ledger = report.cost_ledger()
        self.assertEqual(ledger["attempts"], 1)
        self.assertEqual(ledger["confirmed_calls"], 1)
        self.assertEqual(ledger["confirmed_spend"], 0.072)
        self.assertEqual(ledger["kept_items"], 0)
        self.assertAlmostEqual(report.cost_yuan, 0.072, places=6)
        self.assertAlmostEqual(budget.yuan, 0.072, places=6)


class TestSearchTrialAndDailyLedgerSeparation(unittest.TestCase):
    """搜索可见试跑（`visibility.py`）与每日日检（`search_daily.py`）分项记账、防伪造免单与历史迁移。"""

    def test_trial_mixed_outcomes_anti_spoofing_report_rendering_and_legacy_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = pathlib.Path(tmp) / "trial_state.json"
            state = visibility.State(state_path)
            # 第 2 个词故意包含「不扣费」字样，验证参数回显绝不会被误判成供应商免单
            words = ["占位词甲", "测试不扣费词", "占位词丙", "占位词丁"]
            state.register(words)
            ordered = [(w, visibility.keyword_hash(w)) for w in words]
            one_page_round = visibility.Round("first", "general", 1, 4, "单页四词对照")

            calls = {"n": 0}

            def fake_send(req: providers.Request, _timeout: float) -> transport.Response:
                calls["n"] += 1
                if "占位词甲" in req.url or "%E5%8D%A0%E4%BD%8D%E8%AF%8D%E7%94%B2" in req.url:
                    return ok_search_page(page_of(101, 2), session=False)
                if "%E4%B8%8D%E6%89%A3%E8%B4%B9" in req.url or "不扣费" in req.url:
                    # 错误体里只有 params 回显了该词，message 未写免单 -> 必须按结果未知（待核）保留占用！
                    return transport.Response(400, "application/json", json.dumps({
                        "code": 400,
                        "params": {"keyword": "测试不扣费词"},
                        "detail": {"code": 400, "message": "upstream bad request"},
                    }, ensure_ascii=False))
                if "%E4%B8%99" in req.url or "丙" in req.url:
                    return _explicit_free_400()
                # 第 4 个词：第 1 次本地未发出（not_sent=True，退账），重试第 2 次返回 502（待核）
                if calls["n"] == 4:
                    return _not_sent_connect_error()
                return transport.Response(502, "text/plain", "bad gateway")

            res = visibility.run_round(
                one_page_round,
                ordered,
                state,
                "synthetic-key",
                send=fake_send,
                sleep=lambda _s: None,
                clock=lambda: 1_765_600_100.0,
                log=lambda _m: None,
                pace=0.0,
            )
            self.assertEqual(res.requests, 4)
            self.assertEqual(res.confirmed_calls, 1)
            self.assertEqual(res.free, 1)
            self.assertEqual(res.unknown_calls, 2)
            self.assertEqual(res.fetched, 1)

            state.data["balance"].append(
                visibility.record_balance_reconciliation(
                    "first", res, balance_delta_usd=0.05, at=1_765_600_120, usd_to_cny=7.2
                )
            )
            state.save()

            ledger = state.cost_ledger()
            self.assertEqual(ledger["attempts"], 4)
            self.assertEqual(ledger["reserved"], 0.0)
            self.assertEqual(ledger["explicit_free"], 1)
            self.assertEqual(ledger["unknown_pending_calls"], 2)
            self.assertEqual(ledger["unknown_pending"], 0.144)
            self.assertEqual(ledger["confirmed_calls"], 1)
            self.assertEqual(ledger["confirmed_spend"], 0.072)
            self.assertEqual(ledger["kept_items"], 1)
            self.assertEqual(ledger["pending_status"], "待核")

            post = visibility.Post(
                note_id=f"{101:024x}",
                keywords=tuple(words),
                publish_ms=int((1_765_600_100 - 86400) * 1000),
            )
            rep = visibility.build_report(state, [post], tz=UTC, now=1_765_600_200.0)
            rendered = visibility.render_report(rep)
            self.assertIn("费用分类账（CNY）", rendered)
            self.assertIn("明确免单 1 次（不计节省）", rendered)
            self.assertIn("结果未知（待核）¥0.14", rendered)
            self.assertIn("供应商确认实扣 ¥0.07", rendered)
            self.assertIn("共享余额差只计一次", rendered)
            self.assertIn("共享账户他方或未归因差额 $0.02", rendered)

            # 旧版进度文件（仅有 calls / yuan，无分项字段）加载时如实归入 unknown_pending（待核），绝不伪造确认实扣
            legacy_path = pathlib.Path(tmp) / "legacy.json"
            legacy_path.write_text(json.dumps({
                "version": visibility.STATE_VERSION,
                "trial": visibility.TRIAL_NAME,
                "calls": 5,
                "yuan": 0.36,
                "keywords": {},
                "pages": {},
                "rounds": {},
                "failures": [],
                "balance": [],
                "top": {},
            }), encoding="utf-8")
            legacy_loaded = visibility.State.load(legacy_path)
            legacy_ledger = legacy_loaded.cost_ledger()
            self.assertEqual(legacy_ledger["attempts"], 5)
            self.assertEqual(legacy_ledger["confirmed_spend"], 0.0)
            self.assertEqual(legacy_ledger["unknown_pending"], 0.36)
            self.assertEqual(legacy_ledger["unknown_pending_calls"], 5)
            self.assertEqual(legacy_ledger["pending_status"], "待核")

    def test_daily_state_day_and_month_ledgers_rollover_fit_and_reconciliation(self):
        clock = Clock(bj(8, 12, 0))
        table = DailyTable()
        store = search_daily.make_store(settings_store(table), clock=clock)
        state = search_daily.DailyState(store)
        state.cap_yuan = 50.0
        self.assertEqual(state.roll("2026-12-08", "2026-12"), "")
        state.register([WORD_A, WORD_B])
        d_a = visibility.keyword_hash(WORD_A)
        d_b = visibility.keyword_hash(WORD_B)
        r_name = search_daily.round_for("2026-12-08").name

        # 词 A 第 1 页：预扣 -> 200 确认实扣 + 有效入库 1 页
        state.word = d_a
        state.charge(PRICE_XHS)
        state.settle_confirmed(PRICE_XHS)
        parsed_page = providers.get_provider("tikhub").parse(
            "xhs", providers.SEARCH, 200, "application/json",
            ok_search_page(page_of(201, 2), session=False).body, "rid-1", "synthetic-key"
        ).data
        state.keep_page(r_name, d_a, 1, parsed_page, clock())

        # 词 B 第 1 页：预扣 -> 400 明确免单；重试 -> 500 结果未知（待核）
        state.word = d_b
        state.charge(PRICE_XHS)
        state.waive(PRICE_XHS)
        state.charge(PRICE_XHS)
        state.settle_unknown(PRICE_XHS)

        day_led = state.day_cost_ledger(round_name=r_name)
        self.assertEqual(day_led["attempts"], 3)
        self.assertEqual(day_led["reserved"], 0.0)
        self.assertEqual(day_led["explicit_free"], 1)
        self.assertEqual(day_led["unknown_pending_calls"], 1)
        self.assertEqual(day_led["unknown_pending"], 0.072)
        self.assertEqual(day_led["confirmed_calls"], 1)
        self.assertEqual(day_led["confirmed_spend"], 0.072)
        self.assertEqual(day_led["kept_items"], 1)
        self.assertEqual(day_led["pending_status"], "待核")

        today_block = {
            "day": "2026-12-08",
            "done": False,
            "words": 2,
            "requests_today": 3,
            "free_today": 1,
            "yuan_today": 0.14,
            "ledger": day_led,
            "started_at": int(clock()) - 10,
            "finished_at": int(clock()),
            "tables": [],
        }
        month_block = {
            "month": "2026-12",
            "calls": state.calls,
            "yuan": round(state.yuan, 2),
            "ledger": state.month_cost_ledger(),
            "capped": "",
        }
        line = search_daily.count_line(today_block, month_block, {
            "requests": 3,
            "yuan": 0.144,
            "free": 1,
            "confirmed_spend": 0.072,
            "unknown_pending": 0.072,
        }, cap=50.0)
        self.assertIn("实扣 ¥0.07，待核 ¥0.07", line)
        self.assertIn("TikHub 写明不扣费的 1 次没记钱", line)

        # fit() 裁剪超大单元格时必须完整保留 today.ledger 与 month.ledger
        merged_res = search_daily.merge_result(
            None, today_block, month_block, cap=50.0, price=PRICE_XHS, now=clock()
        )
        fitted = json.loads(search_daily.fit(merged_res, limit=1200))
        self.assertEqual(fitted["today"]["ledger"]["confirmed_spend"], 0.072)
        self.assertEqual(fitted["today"]["ledger"]["unknown_pending"], 0.072)
        self.assertEqual(fitted["month"]["ledger"]["kept_items"], 1)

        # 日检与共享账户余额差对账（零原始余额、零密钥）
        recon = search_daily.reconcile_day_balance(
            fitted, balance_delta_usd=0.05, usd_to_cny=7.2, shared_account=True
        )
        self.assertEqual(recon["status"], "shared_external_delta")
        self.assertEqual(recon["local_confirmed_spend"], 0.01)
        self.assertEqual(recon["local_unknown_pending"], 0.01)
        self.assertEqual(recon["external_or_unattributed_spend"], 0.03)
        self.assertEqual(recon["total_deduplicated_spend"], 0.05)
        self.assertNotIn("balance_before", recon)
        self.assertNotIn("balance_after", recon)

        # 跨天（同月）保留月度累计入库页数；跨月归档保留上月完整 ledger
        self.assertEqual(state.roll("2026-12-09", "2026-12"), "")
        self.assertEqual(state.month_cost_ledger()["kept_items"], 1)
        self.assertEqual(state.roll("2027-01-01", "2027-01"), "")
        archived = state.data["months"]["2026-12"]["ledger"]
        self.assertEqual(archived["attempts"], 3)
        self.assertEqual(archived["confirmed_spend"], 0.072)
        self.assertEqual(archived["unknown_pending"], 0.072)
        self.assertEqual(archived["kept_items"], 1)

    def test_legacy_daily_state_migrates_day_unknown_yuan_and_kept_pages(self):
        """回归单测：加载无分项字段的旧版当日日检进度时，day_unknown_yuan 与 month_kept_pages 必须一并迁移。"""
        clock = Clock(bj(8, 12, 0))
        table = DailyTable()
        store = search_daily.make_store(settings_store(table), clock=clock)
        r_name = search_daily.round_for("2026-12-08").name
        d_a = visibility.keyword_hash(WORD_A)
        parsed_page = providers.get_provider("tikhub").parse(
            "xhs", providers.SEARCH, 200, "application/json",
            ok_search_page(page_of(301, 2), session=False).body, "rid-1", "synthetic-key"
        ).data
        legacy_payload = {
            "version": visibility.STATE_VERSION,
            "trial": search_daily.NAME,
            "month": "2026-12",
            "months": {},
            "calls": 10,
            "yuan": 0.72,
            "day": "2026-12-08",
            "day_calls": 10,
            "day_free": 0,
            "passes": 1,
            "word_calls": {d_a: 10},
            "done": "",
            "capped": {},
            "unpublished": False,
            "keywords": {d_a: 1},
            "pages": {f"{r_name}|{d_a}|1": {"at": int(clock()), **parsed_page}},
            "rounds": {},
            "failures": [],
            "balance": [],
            "top": {},
        }
        state = search_daily.DailyState(store)
        state.adopt(legacy_payload, "legacy-daily")

        day_led = state.day_cost_ledger(round_name=r_name)
        self.assertEqual(day_led["attempts"], 10)
        self.assertEqual(day_led["unknown_pending_calls"], 10)
        self.assertEqual(day_led["unknown_pending"], 0.72)
        self.assertEqual(day_led["budget_occupied"], 0.72)
        self.assertEqual(day_led["kept_items"], 1)
        self.assertEqual(day_led["pending_status"], "待核")

        # 与当日 $0.10 账户降幅对账：全部由当日 ¥0.72 ($0.10) 待核覆盖，绝不误报为 external_or_unattributed_spend
        recon = search_daily.reconcile_day_balance(
            {"day": "2026-12-08", "ledger": day_led},
            balance_delta_usd=0.10,
            usd_to_cny=7.2,
            shared_account=True,
        )
        self.assertEqual(recon["status"], "pending_verification")
        self.assertEqual(recon["pending_status"], "待核")
        self.assertEqual(recon["local_unknown_pending"], 0.10)
        self.assertEqual(recon["unconfirmed_within_pending"], 0.10)
        self.assertEqual(recon["external_or_unattributed_spend"], 0.0)

        # 次日翻篇后，旧版当天已入库的 1 页仍保留在月度累计 kept_items 中
        self.assertEqual(state.roll("2026-12-09", "2026-12"), "")
        self.assertEqual(state.month_cost_ledger()["kept_items"], 1)

    def test_unexplained_excess_remains_pending_even_when_peers_are_supplied(self):
        """回归单测：即便传入了 peer_ledgers（含非空或空账本），只要账户降幅仍超出已知上限，pending_status 必须保持「待核」。"""
        local = balance.build_spend_ledger(
            attempts=10, confirmed_spend=0.10, confirmed_calls=10, kept_items=10, currency="USD"
        ).to_dict()
        peer = balance.build_spend_ledger(
            attempts=10, confirmed_spend=0.10, confirmed_calls=10, kept_items=10, currency="USD",
            service="jev.external_corpus",
        ).to_dict()

        recon = balance.reconcile_shared_balance(
            local_ledger=local,
            peer_ledgers=[peer],
            balance_delta=1.00,
            account_currency="USD",
            shared_account=True,
        )
        self.assertEqual(recon["status"], "shared_external_delta")
        self.assertEqual(recon["external_or_unattributed_spend"], 0.80)
        self.assertEqual(recon["pending_status"], "待核")

        empty_peer = balance.build_spend_ledger(currency="USD", service="jev.external_corpus").to_dict()
        recon_empty = balance.reconcile_shared_balance(
            local_ledger=local,
            peer_ledgers=[empty_peer],
            balance_delta=0.25,
            account_currency="USD",
            shared_account=True,
        )
        self.assertEqual(recon_empty["external_or_unattributed_spend"], 0.15)
        self.assertEqual(recon_empty["pending_status"], "待核")

    def test_dual_supplier_failover_scopes_patrol_reconciliation_to_selected_supplier_account(self):
        """回归单测：TikHub 计费契约失败（¥0.072 = $0.01）后降级 SocialDataX 成功（10 积分 = ¥0.10）时，
        按 TikHub 账户对账只核计 TikHub 的 $0.01，按 SocialDataX 账户对账只核计 ¥0.10，绝不跨供应商混算。"""
        s = Settings(
            channels=Channels(),
            budget=Budget(max_yuan_per_run=5.0, max_calls_per_run=50),
            max_concurrency=1,
        )
        s.detail_within_days = 0
        row = _xhs_row("r_failover")

        # TikHub 返回 HTTP 200 但 data 结构损坏（bad_schema -> TRANSPORT，计费 ¥0.072 并触发备胎降级）；
        # SocialDataX 返回成功（10 积分 = ¥0.10）
        tikhub_bad_schema_200 = transport.Response(
            200, "application/json", json.dumps({"code": 200, "data": "not_a_dict"}), "req-bad200"
        )
        sdx_ok_resp = transport.Response(
            200,
            "application/json",
            json.dumps({
                "items": [{
                    "content": "备胎通道评论",
                    "like_count": 3,
                    "is_pinned": False,
                    "is_author_comment": False,
                    "ip_location": "上海",
                    "author": {"name": "占位读者"},
                }],
                "comment_count": 20,
                "top_level_comment_count": 20,
                "points": {"cost": 10, "balance": 4990},
            }, ensure_ascii=False),
            "sdx-1",
        )

        def dual_request(method, url, headers, body=None, *, timeout=30.0):
            if "tikhub" in url:
                return tikhub_bad_schema_200
            return sdx_ok_resp

        with mock.patch.object(transport, "request", side_effect=dual_request), \
                mock.patch("time.sleep", return_value=None):
            rep = runner.refresh(
                [row],
                api_key={"tikhub": "th-synth", "socialdatax": "sdx-synth"},
                settings=s,
                now=NOW,
            )

        total_led = rep.cost_ledger()
        self.assertEqual(total_led["attempts"], 2)
        self.assertEqual(total_led["confirmed_calls"], 2)
        self.assertEqual(total_led["confirmed_spend"], 0.172)
        self.assertEqual(total_led["kept_items"], 1)

        th_led = rep.cost_ledger(provider="tikhub")
        self.assertEqual(th_led["attempts"], 1)
        self.assertEqual(th_led["confirmed_calls"], 1)
        self.assertEqual(th_led["confirmed_spend"], 0.072)
        self.assertEqual(th_led["kept_items"], 0)
        self.assertEqual(th_led["provider"], "tikhub")

        sdx_led = rep.cost_ledger(provider="socialdatax")
        self.assertEqual(sdx_led["attempts"], 1)
        self.assertEqual(sdx_led["confirmed_calls"], 1)
        self.assertEqual(sdx_led["confirmed_spend"], 0.10)
        self.assertEqual(sdx_led["kept_items"], 1)
        self.assertEqual(sdx_led["provider"], "socialdatax")

        # 对账 TikHub 账户（实际扣减 $0.01）：精确对齐，零虚假差额！
        recon_th = rep.reconcile_balance(balance_delta_usd=0.01, usd_to_cny=7.2)
        self.assertEqual(recon_th["provider"], "tikhub")
        self.assertEqual(recon_th["local_confirmed_spend"], 0.01)
        self.assertEqual(recon_th["free_credit_or_delayed_gap"], 0.0)
        self.assertEqual(recon_th["status"], "reconciled")
        self.assertEqual(recon_th["pending_status"], "已结清")

        # 多表 reconcile_patrol_balance 同样按选定供应商隔离对账
        recon_multi_th = runner.reconcile_patrol_balance([rep], balance_delta_usd=0.01, usd_to_cny=7.2)
        self.assertEqual(recon_multi_th["local_confirmed_spend"], 0.01)
        self.assertEqual(recon_multi_th["status"], "reconciled")

        # 对账 SocialDataX 积分账户（10 积分 = ¥0.10）
        recon_sdx = runner.reconcile_patrol_balance(
            rep, provider="socialdatax", balance_delta_usd=0.10, usd_to_cny=7.2
        )
        self.assertEqual(recon_sdx["currency"], "CNY")
        self.assertEqual(recon_sdx["provider"], "socialdatax")
        self.assertEqual(recon_sdx["local_confirmed_spend"], 0.10)
        self.assertEqual(recon_sdx["status"], "reconciled")


if __name__ == "__main__":
    unittest.main()
