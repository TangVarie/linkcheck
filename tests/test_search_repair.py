"""搜索可见试跑：定向修复旧的第 1 页 `nosid` 记录（只重拿第 1 页一次）。

覆盖：
- 修复函数只请求目标词第 1 页、成功后换掉旧 nosid 页并记一次账，其他词/页不动；
- 失败时旧记录原样保留、不丢页；
- 非 nosid 词拒绝、不发请求；
- CLI 默认只预览（零请求零改账），`--apply` 才发一次并在本地保存新报告。
"""
from __future__ import annotations

import copy
import io
import json
import pathlib
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import cli
from tests.test_search_trial import (KEY, Sender, TrialTable, nid, ok, page_of, trial_record)
from tests.test_trial_panel import SettingsTable, trial_store
from xhsearch import transport, trial, visibility

ROUND = visibility.ROUNDS["first"]
AT = 1_800_000_100.0


def nosid_page(word: str) -> dict:
    return {
        "notes": [{"note_id": nid(i), "ad": False} for i in range(100, 120)],
        "items": 20, "other_items": 0, "model_types": {"note": 20},
        "item_keys": ["model_type"], "note_keys": ["id"], "shape": {"data": {}},
    }


class RepairFirstOnlyFunction(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = pathlib.Path(self.dir.name, "state.json")
        self.state = visibility.State(self.path)
        self.state.register(["坏词", "好词"])
        self.bad = visibility.keyword_hash("坏词")
        self.good = visibility.keyword_hash("好词")
        self.state.keep_page("first", self.bad, 1, nosid_page("坏词"), AT, nosid=True)
        self.state.keep_page("first", self.good, 1, {
            "notes": [{"note_id": nid(900), "ad": False}], "items": 1,
            "search_id": "sid-good", "search_session_id": "ssid-good",
        }, AT)
        self.state.keep_page("first", self.good, 2, {
            "notes": [{"note_id": nid(901), "ad": False}], "items": 1,
        }, AT)
        self.state.save()

    def test_repair_refetches_only_page_one_and_replaces_nosid(self):
        old_good = copy.deepcopy(self.state.page("first", self.good, 1))
        old_good2 = copy.deepcopy(self.state.page("first", self.good, 2))
        old_bad = copy.deepcopy(self.state.page("first", self.bad, 1))
        sender = Sender([ok(page_of(200), session=True)])
        logs = []
        result = visibility.repair_first_only(
            ROUND, [("坏词", self.bad)], self.state, KEY, send=sender,
            sleep=lambda _s: None, clock=lambda: AT + 10, log=logs.append, pace=0)
        self.assertEqual(len(sender.requests), 1)
        self.assertIn("page=1", sender.requests[0].url)
        self.assertIn("keyword=", sender.requests[0].url)
        self.assertNotIn("page=2", sender.requests[0].url)
        self.assertEqual((result.fetched, result.failed, result.requests, result.no_session),
                         (1, 0, 1, 0))
        self.assertAlmostEqual(result.yuan, 0.072, places=3)
        self.assertEqual((self.state.calls, round(self.state.yuan, 3)), (1, 0.072))
        fixed = self.state.page("first", self.bad, 1)
        self.assertFalse(fixed.get("nosid"))
        self.assertEqual(fixed["ids"][0], nid(200))
        self.assertEqual(fixed["sid"], {"search_id": "sid-1",
                                        "search_session_id": "ssid-1"})
        self.assertNotEqual(fixed["ids"], old_bad["ids"])
        listing = visibility.listing(ROUND, self.bad, self.state)
        self.assertFalse(listing.first_only)
        self.assertEqual((listing.pages, listing.complete), (1, False),
                         "只修第 1 页，不顺手翻第 2、3 页")
        self.assertEqual(self.state.page("first", self.good, 1), old_good)
        self.assertEqual(self.state.page("first", self.good, 2), old_good2)
        self.assertEqual(len(self.state.data["pages"]), 3, "只改目标词的第 1 页")
        self.assertIn("K01", "\n".join(logs))

    def test_failed_refetch_keeps_the_old_nosid_page(self):
        old = copy.deepcopy(self.state.page("first", self.bad, 1))
        bad = transport.Response(400, "application/json", json.dumps({
            "detail": {"code": 400, "message": "请求失败，请重试。本次请求不会被扣费。"}}))
        result = visibility.repair_first_only(
            ROUND, [("坏词", self.bad)], self.state, KEY, send=Sender([bad]),
            sleep=lambda _s: None, clock=lambda: AT + 10, log=lambda _l: None, pace=0)
        self.assertEqual((result.requests, result.free, result.fetched, result.failed),
                         (1, 1, 0, 1))
        self.assertEqual(self.state.page("first", self.bad, 1), old,
                         "失败不能弄丢旧的 nosid 页")
        self.assertEqual((self.state.calls, self.state.yuan), (1, 0.0))

    def test_only_nosid_pages_are_repairable_and_nothing_is_sent_otherwise(self):
        for targets in ([("好词", self.good)], [("好词", self.good), ("好词", self.good)], []):
            sender = Sender()
            with self.assertRaises(ValueError):
                visibility.repair_first_only(
                    ROUND, targets, self.state, KEY, send=sender,
                    sleep=lambda _s: None, clock=lambda: AT, log=lambda _l: None, pace=0)
            self.assertEqual(sender.requests, [])
        self.assertEqual((self.state.calls, self.state.yuan), (0, 0.0))


class RepairCommand(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.table = TrialTable([trial_record(100, "坏词"), trial_record(300, "好词", age_days=5)])
        self.state_path = pathlib.Path(self.dir.name, "state.json")
        state = visibility.State(self.state_path)
        state.register(["坏词", "好词"])
        state.mark_round("first", AT, [visibility.keyword_hash("坏词"), visibility.keyword_hash("好词")])
        self.bad = visibility.keyword_hash("坏词")
        self.good = visibility.keyword_hash("好词")
        state.keep_page("first", self.bad, 1, nosid_page("坏词"), AT, nosid=True)
        state.data["session_probe"] = {"round": "first", "kw": self.bad, "at": int(AT),
                                       "items": 20, "shape": {"data": {}}}
        state.keep_page("first", self.good, 1, {
            "notes": [{"note_id": nid(901), "ad": False}], "items": 1,
            "search_id": "sid-good", "search_session_id": "ssid-good",
        }, AT)
        state.save()
        patches = [
            mock.patch.object(cli, "_search_trial_tables", lambda selected: [("甲表", self.table)]),
            mock.patch.object(cli, "_tikhub_balance_usd", lambda *_a: None),
            mock.patch.dict(cli.os.environ, {"TIKHUB_API_KEY": KEY}),
            mock.patch("time.sleep", lambda _s: None),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def invoke(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            try:
                code = cli.cmd_search_trial([*args, "--state-dir", self.dir.name])
            except SystemExit as exc:
                code = exc.code
                if isinstance(code, str):
                    out.write(code)
                    code = 1
        return code, out.getvalue()

    def test_preview_sends_nothing_and_changes_nothing(self):
        before = self.state_path.read_text(encoding="utf-8")
        def explode(*_a, **_k):
            raise AssertionError("预览不该发请求")
        with mock.patch.object(visibility, "_send_once", explode):
            code, out = self.invoke("--repair-first-only", "K01")
        self.assertEqual(code, 0)
        self.assertIn("预览", out)
        self.assertIn("K01", out)
        self.assertIn("不动其他词和其他页", out)
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), before)
        self.assertNotIn("坏词", out)

    def test_apply_fetches_one_page_and_refreshes_the_report(self):
        sender = Sender([ok(page_of(200), session=True)])
        with mock.patch.object(visibility, "_send_once", sender):
            code, out = self.invoke("--repair-first-only", "K01", "--apply")
        self.assertEqual(code, 0)
        self.assertEqual(len(sender.requests), 1)
        self.assertIn("page=1", sender.requests[0].url)
        self.assertIn("新拿到 1 页", out)
        self.assertIn("- K01：这个词翻了 1 页", out)
        self.assertNotIn("第 1 页没给翻页用的值", out)
        state = visibility.State.load(self.state_path)
        self.assertFalse(state.page("first", self.bad, 1).get("nosid"))
        self.assertEqual(state.calls, 1)
        self.assertTrue(pathlib.Path(self.dir.name, "report.md").exists())
        self.assertTrue(pathlib.Path(self.dir.name, "report.json").exists())

    def test_non_nosid_target_is_refused_without_requests(self):
        sender = Sender()
        with mock.patch.object(visibility, "_send_once", sender):
            code, out = self.invoke("--repair-first-only", "K02", "--apply")
        self.assertEqual(code, 1)
        self.assertIn("没有 nosid", out)
        self.assertEqual(sender.requests, [])


    def test_registry_state_repair_uses_same_ledger_and_lock(self):
        from unittest import mock as _mock
        table = SettingsTable()
        store = trial_store(table)
        lease = store.acquire("测试", "first")
        state = store.load_state(lease)
        state.register(["坏词", "好词"])
        state.mark_round("first", AT, [self.bad, self.good])
        state.keep_page("first", self.bad, 1, nosid_page("坏词"), AT, nosid=True)
        state.keep_page("first", self.good, 1, {
            "notes": [{"note_id": nid(901), "ad": False}], "items": 1,
            "search_id": "sid-good", "search_session_id": "ssid-good",
        }, AT)
        state.save()
        lease.release()
        sender = Sender([ok(page_of(200), session=True)])
        out = io.StringIO()
        with _mock.patch.object(cli, "_search_trial_tables", lambda selected: [("甲表", self.table)]), \
                _mock.patch.object(cli, "_search_trial_store", lambda: trial_store(table)), \
                _mock.patch.object(cli, "_tikhub_balance_usd", lambda *_a: None), \
                _mock.patch.object(visibility, "_send_once", sender), \
                _mock.patch.dict(cli.os.environ, {"TIKHUB_API_KEY": KEY}), \
                redirect_stdout(out):
            code = cli.cmd_search_trial(["--state", "registry", "--repair-first-only", "K01", "--apply"])
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(len(sender.requests), 1)
        saved = trial_store(table).load_state()
        self.assertFalse(saved.page("first", self.bad, 1).get("nosid"))
        self.assertEqual(saved.calls, 1)
        self.assertIsNotNone(table.value(trial.KEY_RESULT))
        self.assertIn("报告也存了一份到登记表 base 里", out.getvalue())

    def test_budget_or_bad_flags_are_refused(self):
        state = visibility.State.load(self.state_path)
        state.data["calls"] = visibility.MAX_CALLS
        state.save()
        sender = Sender()
        with mock.patch.object(visibility, "_send_once", sender):
            code, out = self.invoke("--repair-first-only", "K01", "--apply")
        self.assertEqual(code, 1)
        self.assertIn("额度不够", out)
        self.assertEqual(sender.requests, [])
        for args in (["--apply"], ["--dry-run", "--apply", "--repair-first-only", "K01"],
                     ["--repair-first-only", "Kx"], ["--repair-first-only", "K01,K01"],
                     ["--repair-first-only", "K01", "--report-only"]):
            with self.assertRaises(SystemExit):
                cli._search_trial_options(args)
        self.assertEqual(cli._search_trial_options(["--repair-first-only", "k7,K12"]),
                         {**cli._search_trial_options([]), "repair_first_only": ["K07", "K12"]})


if __name__ == "__main__":
    unittest.main()
