"""Card O · 飞书 Workspace 同批次鉴权与字节安全页长、日检设置表读写分离及离线调度模拟回归测试。

全部离线运行，零真实网络请求，零生产凭据。
"""

from __future__ import annotations

from collections import Counter
import hashlib
import json
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse

import cli
from tests.test_failover import NOW as FAILOVER_NOW, xhs_row
from tests.test_panel import healthy_meta
from tests.test_search_daily import (
    DailyTable,
    Day,
    KEY as FAKE_DAILY_KEY,
    NOON,
    PRICE,
    WORD_A,
    WORD_B,
    bj,
    logged_store,
    many_words,
    one_table,
    query,
)
from tests.test_search_trial import by_page
from tests.test_trial_panel import settings_store
from tools import estimate_cost
from xhsearch import feishu, panel, search_daily, tablespec, transport, trial, visibility
from xhsearch.config import Settings


class TestFeishuWorkspaceAndByteSafePageSize(unittest.TestCase):
    """10 表 × 620 行 × 2 轮同应用鉴权 + page_size=500（120 -> 62/61 次 HTTP）、跨凭据隔离、失效重取与大包整表降档重读。"""

    def test_10_tables_620_rows_2_cycles_drops_from_120_to_62_and_61_with_identical_snapshot(self):
        settings = Settings()
        f_names = settings.fields
        meta_items = [
            {
                "field_name": name,
                "type": entry["type"],
                "property": {"options": [{"name": o} for o in (entry["options"] or [])]},
            }
            for name, entry in healthy_meta().items()
        ]
        rows_620 = []
        for i in range(620):
            r = xhs_row(f"r_{i}")
            rows_620.append(
                {
                    "record_id": r.record_id,
                    "fields": {
                        f_names.link: r.link_cell,
                        f_names.monitoring: True,
                        f_names.publish_time: r.publish_time_ms,
                    },
                }
            )
        targets = [tablespec.TableTarget(f"proj_{j}", f"app_{j}", f"t_{j}") for j in range(10)]

        def _run_two_cycles(mode: str):
            counts = Counter()

            def _fake_feishu(method, url, *_a, **_kw):
                if "/auth/" in url:
                    counts["auth"] += 1
                    return transport.Response(
                        200,
                        "application/json",
                        '{"code":0,"tenant_access_token":"tok-shared","expire":7200}',
                    )
                if "/fields?" in url:
                    counts["fields"] += 1
                    return transport.Response(
                        200,
                        "application/json",
                        json.dumps(
                            {"code": 0, "data": {"items": meta_items, "has_more": False}},
                            ensure_ascii=False,
                        ),
                    )
                if "/records/search?" in url:
                    counts["search"] += 1
                    qp = parse_qs(urlparse(url).query)
                    pos = int(qp.get("page_token", ["0"])[0])
                    step = 200 if mode == "baseline_unshared_200" else int(qp["page_size"][0])
                    end = pos + step
                    res_data = {
                        "items": rows_620[pos:end],
                        "has_more": end < 620,
                        "page_token": str(end),
                    }
                    return transport.Response(
                        200,
                        "application/json",
                        json.dumps({"code": 0, "data": res_data}, ensure_ascii=False),
                    )
                raise AssertionError(url)

            ov_last = None
            with mock.patch.object(transport, "request", side_effect=_fake_feishu):
                reused_tbls = cli._bitables(targets, "app_id", "app_secret") if mode == "reused_workspace_500" else None
                for _ in range(2):
                    if mode == "baseline_unshared_200":
                        tbls = [
                            (t.label, feishu.Bitable("app_id", "app_secret", t.app_token, t.table_id))
                            for t in targets
                        ]
                        for _, bt in tbls:
                            bt._safe_record_page_size = 200
                    elif mode == "per_cycle_workspace_500":
                        tbls = cli._bitables(targets, "app_id", "app_secret")
                    else:
                        tbls = reused_tbls
                    ov_last = panel.collect(
                        tbls, settings, {"tikhub": "synthetic"}, now=FAILOVER_NOW
                    )
            snap_summary = [
                (p.label, p.total_rows, p.due_rows, round(p.due_yuan, 4), p.error)
                for p in ov_last.projects
            ]
            digest = hashlib.sha256(
                json.dumps(snap_summary, ensure_ascii=False).encode("utf-8")
            ).hexdigest()[:16]
            return counts, snap_summary, digest

        base_counts, base_snap, base_digest = _run_two_cycles("baseline_unshared_200")
        batch_counts, batch_snap, batch_digest = _run_two_cycles("per_cycle_workspace_500")
        reuse_counts, reuse_snap, reuse_digest = _run_two_cycles("reused_workspace_500")

        self.assertEqual(sum(base_counts.values()), 120)
        self.assertEqual((base_counts["auth"], base_counts["fields"], base_counts["search"]), (20, 20, 80))

        self.assertEqual(sum(batch_counts.values()), 62)
        self.assertEqual((batch_counts["auth"], batch_counts["fields"], batch_counts["search"]), (2, 20, 40))

        self.assertEqual(sum(reuse_counts.values()), 61)
        self.assertEqual((reuse_counts["auth"], reuse_counts["fields"], reuse_counts["search"]), (1, 20, 40))

        self.assertEqual(batch_snap, base_snap)
        self.assertEqual(reuse_snap, base_snap)
        self.assertEqual(batch_digest, base_digest)
        self.assertEqual(reuse_digest, base_digest)

    def test_workspace_isolation_and_invalid_shared_token_eviction_retry(self):
        auth_calls: list[tuple[str, str]] = []
        search_tokens: list[str] = []

        def _fake(method, url, headers=None, body="", **_kw):
            if "/auth/" in url:
                payload = json.loads(body)
                cred = (payload["app_id"], payload["app_secret"])
                auth_calls.append(cred)
                tok = f"tok-{cred[0]}-{len(auth_calls)}"
                return transport.Response(
                    200,
                    "application/json",
                    json.dumps({"code": 0, "tenant_access_token": tok, "expire": 7200}),
                )
            if "/records/search?" in url:
                auth_hdr = (headers or {}).get("Authorization", "")
                search_tokens.append(auth_hdr)
                if auth_hdr == "Bearer tok-appA-1" and len(search_tokens) == 2:
                    return transport.Response(
                        200,
                        "application/json",
                        json.dumps({"code": 99991663, "msg": "tenant_access_token invalid"}),
                    )
                return transport.Response(
                    200,
                    "application/json",
                    json.dumps({"code": 0, "data": {"items": [{"record_id": "r1"}], "has_more": False}}),
                )
            raise AssertionError(url)

        with mock.patch.object(transport, "request", side_effect=_fake):
            ws_a = feishu.Workspace("appA", "secA")
            ws_b = feishu.Workspace("appB", "secB")
            a1 = ws_a.table("bascn1", "tbl1")
            a2 = ws_a.table("bascn2", "tbl2")
            b1 = ws_b.table("bascn1", "tbl1")

            self.assertEqual(a1.search(["链接"])[0]["record_id"], "r1")
            self.assertEqual(b1.token(), "tok-appB-2")
            # a2 复用 ws_a 共享的 tok-appA-1，遇 99991663 驱逐后重取 tok-appA-3 重试成功
            self.assertEqual(a2.search(["链接"])[0]["record_id"], "r1")
            self.assertEqual(a1.token(), "tok-appA-3")

        self.assertEqual(auth_calls, [("appA", "secA"), ("appB", "secB"), ("appA", "secA")])

    def test_byte_safe_page_size_restarts_cleanly_on_oversized_without_midstream_size_mismatch(self):
        seen_calls: list[tuple[int, str]] = []
        rows = [{"record_id": f"rec{i}", "fields": {"链接": f"x_{i}"}} for i in range(450)]

        def _fake_post(url, headers, body, timeout=30.0):
            qp = parse_qs(urlparse(url).query)
            ps = int(qp["page_size"][0])
            tok = qp.get("page_token", [""])[0]
            pos = int(tok or "0")
            seen_calls.append((ps, tok))
            if ps == 500:
                return transport.Response(0, "application/json", "oversized", oversized=True)
            end = min(pos + ps, len(rows))
            payload = {
                "code": 0,
                "data": {
                    "items": rows[pos:end],
                    "total": len(rows),
                    "has_more": end < len(rows),
                    **({"page_token": str(end)} if end < len(rows) else {}),
                },
            }
            text = json.dumps(payload, ensure_ascii=False)
            if ps == 200 and pos == 0:
                pad = " " * (feishu.HIGH_RECORD_PAGE_BYTES + 16)
                text = text[:-1] + pad + "}"
            return transport.Response(200, "application/json", text)

        tbl = feishu.Bitable("app", "sec", "bascn", "tbl")
        tbl._token = feishu._Token("fixed", float("inf"))
        with mock.patch.object(transport, "post", side_effect=_fake_post), mock.patch("time.sleep"):
            got1 = tbl.search(["链接"])
            seen_calls.clear()
            got2 = tbl.search(["链接"])

        self.assertEqual([r["record_id"] for r in got1], [f"rec{i}" for i in range(450)])
        self.assertEqual([r["record_id"] for r in got2], [f"rec{i}" for i in range(450)])
        # 下一轮自动以 100 页长从首页整表读取，每趟翻页内部 page_size 恒定不变
        self.assertEqual([ps for ps, _ in seen_calls], [100, 100, 100, 100, 100])


class TestSearchDailySplitStoreAndOfflineSimulations(unittest.TestCase):
    """日检设置表读写分离、拿页即时持久化崩溃零双扣、跨天有界槽位及离线模拟红线校验。"""

    def test_15_words_3_pages_reduces_settings_rw_and_bytes_with_exact_result_parity(self):
        def _run_with_store(legacy: bool):
            day_sim = Day()
            rw = Counter()

            class _CountTable(DailyTable):
                def search(self, *a, **kw):
                    rw["read"] += 1
                    return super().search(*a, **kw)

                def _check(self, key, value):
                    rw["write"] += 1
                    rw["bytes"] += len(value.encode("utf-8"))
                    return super()._check(key, value)

            day_sim.table = _CountTable()
            tables = one_table(words=many_words(15, tag="0_"), table_id="t_daily")
            store = logged_store(day_sim.table, day_sim.store_logs)
            factory = (
                (lambda s, **kw: trial.TrialStore(
                    s, log=lambda _m: None, prefix=search_daily.KEY_PREFIX,
                    state_class=search_daily.DailyState,
                    takeover_window=search_daily.SEAT_GRACE_SECONDS, **kw))
                if legacy
                else search_daily.make_store
            )
            with mock.patch.object(search_daily, "make_store", factory):
                outcome = search_daily.run_day(
                    cap=day_sim.cap,
                    settings_store=store,
                    tables=tables,
                    settings=Settings(),
                    api_key=FAKE_DAILY_KEY,
                    now=day_sim.clock,
                    monotonic=day_sim.mono,
                    sleep=lambda _s: None,
                    send=lambda req, to: day_sim.sender(req, to),
                    resolver=lambda: (lambda _u: None),
                    log=day_sim.logs.append,
                )
            return outcome, rw, day_sim.mark(), day_sim.result()["today"], len(day_sim.sender.requests)

        leg_out, leg_rw, leg_mark, leg_today, leg_calls = _run_with_store(legacy=True)
        new_out, new_rw, new_mark, new_today, new_calls = _run_with_store(legacy=False)

        self.assertEqual((leg_calls, new_calls), (45, 45))
        self.assertEqual((leg_out.status, leg_out.requests), (new_out.status, new_out.requests))
        self.assertAlmostEqual(leg_out.yuan, new_out.yuan)
        self.assertEqual(leg_mark, new_mark)
        self.assertEqual(leg_today, new_today)

        self.assertEqual(leg_rw["read"] + leg_rw["write"], 435)
        self.assertEqual(new_rw["read"] + new_rw["write"], 341)
        self.assertLess(new_rw["bytes"], leg_rw["bytes"] * 0.20)

    def test_crash_or_alarm_immediately_after_page_1_persists_page_and_never_double_charges(self):
        day_sim = Day()
        rname = search_daily.round_for("2026-12-08").name
        kw_a = visibility.keyword_hash(WORD_A)

        # 1. 先用旧版 TrialStore 写入第一页（unsplit manifest）
        legacy_store = trial.TrialStore(
            settings_store(day_sim.table),
            log=lambda _m: None,
            prefix=search_daily.KEY_PREFIX,
            state_class=search_daily.DailyState,
            takeover_window=search_daily.SEAT_GRACE_SECONDS,
        )
        leg_state = legacy_store.load_state()
        leg_state.roll("2026-12-08", "2026-12")
        leg_state.register([WORD_A, WORD_B])
        leg_state.word = kw_a
        leg_state.charge(PRICE)
        leg_state.settle_confirmed(PRICE)
        leg_state.keep_page(
            rname,
            kw_a,
            1,
            {
                "items": 1,
                "notes": [{"note_id": "674100000000000000000069"}],
                "search_id": "s1",
                "session_id": "ss1",
            },
            NOON,
            word=WORD_A,
        )
        leg_state.save()

        # 2. 新版 DailySplitStore 无缝接读旧账本；模拟 p2 成功后在翻页间隔 sleep 时被硬闹钟打断（BaseException）
        class _HardAlarm(BaseException):
            pass

        attempts = []

        def _record_send(req, _to):
            attempts.append((query(req)["keyword"], int(query(req)["page"])))
            return by_page(req)

        def _alarm_during_interpage_sleep(_sec):
            if len(attempts) == 1:
                raise _HardAlarm()

        tables = one_table(words=f"{WORD_A}，{WORD_B}")
        with mock.patch.object(trial.Lease, "release", lambda _self: None):
            with self.assertRaises(_HardAlarm):
                search_daily.run_day(
                    cap=day_sim.cap,
                    settings_store=logged_store(day_sim.table, day_sim.store_logs),
                    tables=tables,
                    settings=Settings(),
                    api_key=FAKE_DAILY_KEY,
                    now=day_sim.clock,
                    monotonic=day_sim.mono,
                    sleep=_alarm_during_interpage_sleep,
                    send=_record_send,
                    resolver=lambda: (lambda _u: None),
                    log=day_sim.logs.append,
                )

        # p2 拿到时已即时落盘并结算为 confirmed，p3 在发请求前预扣落盘后于限速 sleep 被硬闹钟打断；恢复时绝不重抓 p1 或 p2
        self.assertEqual(attempts, [(WORD_A, 2)])
        mid_state = day_sim.state()
        self.assertEqual(mid_state.calls, 3)
        self.assertIsNotNone(mid_state.page(rname, kw_a, 2))
        mid_led = mid_state.day_cost_ledger(round_name=rname)
        self.assertEqual(mid_led["confirmed_calls"], 2)
        self.assertEqual(mid_led["reserved_calls"], 1)

        # 3. 租约过期后恢复续跑：只补 WORD_A p3 + WORD_B p1..p3（共 4 次，累计 7 次，已拿到的 p1/p2 零重发零双扣）
        day_sim.clock.at += trial.LEASE_SECONDS + 60
        resumed_sent = []
        outcome = day_sim.run(
            tables,
            send=lambda r, _t: (resumed_sent.append((query(r)["keyword"], int(query(r)["page"]))), by_page(r))[1],
        )
        self.assertEqual(outcome.status, "ran")
        self.assertEqual(
            resumed_sent,
            [(WORD_A, 3), (WORD_B, 1), (WORD_B, 2), (WORD_B, 3)],
        )
        final_state = day_sim.state()
        self.assertEqual(final_state.calls, 7)

        # 4. 跨天换一批全新词：分片键复用 state.pg.01..02.{a|b}，行数有界不无限膨胀
        day_sim.clock.at = bj(9)
        day_sim.run(one_table(words="新词丙，新词丁"))
        shard_keys = sorted(day_sim.table.prefixed(search_daily.KEY_PREFIX + "state.pg.").keys())
        self.assertTrue(all(k.startswith(search_daily.KEY_PREFIX + "state.pg.0") for k in shard_keys))
        self.assertLessEqual(len(shard_keys), 4)

        # 5. 篡改当前生效页面分片校验和必须显式报 StateError（fail-closed）
        manifest_now = json.loads(day_sim.table.value(search_daily.KEY_PREFIX + "manifest"))
        active_keys = {
            f"{search_daily.KEY_PREFIX}state.pg.{m['id']}.{m['slot']}"
            for m in manifest_now["pages_map"].values()
        }
        for row_item in day_sim.table.rows:
            if row_item["fields"][search_daily.panel_settings.COL_KEY] in active_keys:
                row_item["fields"][search_daily.panel_settings.COL_VALUE] += " "
                break
        with self.assertRaises(visibility.StateError):
            day_sim.state()

    def test_offline_simulations_do_not_alter_live_patrol_tiers_or_order(self):
        before_tiers = Settings().refresh.tiers
        backoff = estimate_cost.simulate_old_post_backoff()
        self.assertTrue(backoff["offline_only"])
        self.assertEqual(backoff["live_tiers_unchanged"], ((2, 8), (7, 24), (30, 72)))
        self.assertEqual(Settings().refresh.tiers, before_tiers)
        self.assertAlmostEqual(backoff["baseline_tikhub_month_cny"], 711.36, places=2)
        self.assertAlmostEqual(backoff["theoretical_max_saving_cny"], 143.84, places=2)
        self.assertAlmostEqual(backoff["theoretical_max_saving_pct"], 20.22, places=2)
        self.assertGreaterEqual(backoff["excluded_from_backoff"], 1)
        self.assertGreaterEqual(backoff["missed_midpoint_hot_alerts"] + backoff["delayed_hot_alerts"], 2)

        q_ab = {
            "A": [{"id": "A1", "overdue_hours": 1.0}, {"id": "A2", "overdue_hours": 1.0}],
            "B": [{"id": "B1", "overdue_hours": 34.0}, {"id": "B2", "overdue_hours": 34.0}],
        }
        q_ba = {"B": q_ab["B"], "A": q_ab["A"]}
        sim_ab = estimate_cost.simulate_cross_table_fairness(q_ab, max_records_per_run=2, min_share_per_table=1)
        sim_ba = estimate_cost.simulate_cross_table_fairness(q_ba, max_records_per_run=2, min_share_per_table=1)
        self.assertTrue(sim_ab["sequential_order_dependent"])
        self.assertEqual(sim_ab["fair_schedule"], sim_ba["fair_schedule"])
        self.assertEqual(sim_ab["fair_schedule"][0][0], "B")


if __name__ == "__main__":
    unittest.main()
