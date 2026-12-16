"""面板上的「转交执行」（2026-12-07）：链接失效、风控中的行按项目整批转给执行的人。

全部离线、全是合成的例子。这个文件钉的几条：名单让人不开面板也能在飞书里定位每一行；
整批一次存、一次写留痕，不挤掉别人早先点的记录、不丢事件；和「转交评论区」分开记、
分开数；刷新失败的那一轮不会把转交执行的记录当成问题消了收掉；面板不发消息、不写业务表。
"""

from tests import run_node_program
import json
import re
import shutil
import subprocess
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

from xhsearch import daily_report as d, handoff, panel, panel_view, summary
from xhsearch.config import Settings

from tests.test_daily_report import FakeTable as JournalTable, FakeWorkspace
from tests.test_panel import FakeTable, _imported_modules, healthy_meta
from tests.test_panel_workflow import MemoryStore

TZ = timezone(timedelta(hours=8))
NOW = datetime(2026, 10, 28, 14, tzinfo=TZ)
TS = int(NOW.timestamp() * 1000)
HOUR = 3_600_000
DAY = 24 * HOUR
START, END = d.window_for_date("2026-10-28")
LINK = "https://www.xiaohongshu.com/explore/65a1b2c3d4e5f60718293a4b"
ROW_URL = "https://example.feishu.cn/base/baseA?table=tblA&record="


def todo(record_id="r", **kwargs):
    values = dict(record_id=record_id, project="项目甲", record_url=ROW_URL + record_id,
                  link_cell=LINK, table_id="tblA", reasons=["已失效"], refresh_status="已失效",
                  checked_at_ms=TS, post_url=LINK, post_key=f"xhs:{record_id}post",
                  label="合成的示例标题", persona="S-01", diagnosis="合成的诊断：内容取不到",
                  publish_ms=TS - 5 * DAY, consecutive_failures=2)
    values.update(kwargs)
    return summary.TodoRow(**values)


def overview(*rows):
    return summary.Overview(projects=[summary.ProjectSnapshot(
        label="项目甲", app_token="baseA", table_id="tblA", todos=list(rows))])


def exec_list(*rows, now_ms=TS + HOUR):
    return handoff.exec_list(list(rows or [todo()]), settings=Settings(), now_ms=now_ms)


class TestExecList(unittest.TestCase):
    def test_it_carries_what_the_execution_role_needs_to_find_each_row(self):
        lines = exec_list().split("\n")
        self.assertEqual(lines[0], "【转交执行】项目甲 · 1 条 · 10月28日 15:00 生成（内部，勿外发）")
        self.assertEqual(lines[1], "1. S-01 / 小红书 / 已失效")
        for line in (f"   帖子链接：{LINK}", "   标题：合成的示例标题", "   发布时间：10月23日 14:00",
                     "   最近一次确认失效：10月28日 14:00（北京时间，已连续 2 次取不到）",
                     "   诊断：合成的诊断：内容取不到", f"   飞书这一行：{ROW_URL}r"):
            self.assertIn(line, lines)
        text = "\n".join(lines)
        self.assertIn("不补发的：在飞书把这一行的「是否巡查」勾掉", text, "不补发的要勾掉，只点已处理会回来")
        self.assertIn("补发了的：在飞书原行换上新链接、改成新的发布时间，「是否巡查」照旧勾着", text,
                      "补发占原行（2026-12-09 定），不叫人勾掉")
        self.assertNotIn("旧行", text, "补发不新开行，就没有「旧行」可勾")
        self.assertIn("单独勾这一行「排队刷新」", text)
        self.assertNotIn("风控中：", text, "没有风控行就不写风控那条")

    def test_risk_rows_say_the_tag_has_no_time_and_who_removes_it(self):
        text = exec_list(todo(reasons=["风控中"], refresh_status="正常"))
        self.assertIn("1. S-01 / 小红书 / 风控中", text)
        self.assertIn("最近检查：10月28日 14:00（北京时间；「风控中」这个标签不记打上的时刻）", text)
        self.assertIn("机器不会自己摘这个标签", text)
        self.assertNotIn("是否巡查", text, "只有风控行就不写失效那两条")
        self.assertIn("已失效、风控中", exec_list(todo(reasons=["风控中", "已失效"])))

    def test_a_failed_refresh_with_the_tag_still_on_is_not_called_a_confirmation(self):
        text = exec_list(todo(reasons=["已失效", "刷新失败"], refresh_status="刷新失败"))
        self.assertIn("最近检查：10月28日 14:00（北京时间，这一次刷新失败，失效标签还在）", text)
        self.assertNotIn("最近一次确认失效", text)

    def test_missing_pieces_are_said_plainly_and_long_cells_are_clipped(self):
        text = exec_list(todo(persona="", post_url="", post_key="row:r", label="示例" * 30,
                              publish_ms=None, checked_at_ms=None, diagnosis="诊" * 60,
                              record_url="", consecutive_failures=0, archived=True))
        self.assertIn("1. 素人编号空着 / 平台未识别 / 已失效 / 老帖·不自动查", text)
        self.assertIn("帖子链接：这一行没有可点开的链接，请按标题找", text)
        self.assertIn("标题：" + "示例" * 12 + "…\n", text)
        self.assertIn("发布时间：表里没填", text)
        self.assertIn("最近检查：表里没有", text)
        self.assertIn("诊断：" + "诊" * 48 + "…\n", text)
        self.assertIn("飞书这一行：没有链接，请按素人编号或标题找", text)
        self.assertIn("（北京时间）", exec_list(todo(consecutive_failures=0)), "没记次数就不编")

    def test_which_rows_can_be_handed_over(self):
        settings = Settings()
        for reasons, kinds in ((["已失效"], ["gone"]), (["风控中"], ["risk"]),
                               (["风控中", "已失效"], ["gone", "risk"]),
                               (["疑似受限"], []), (["有负面"], []), (["刷新失败"], []),
                               (["疑似限流"], [])):
            with self.subTest(reasons=reasons):
                self.assertEqual(handoff.exec_kinds(todo(reasons=reasons), settings), kinds)

    def test_the_module_still_only_builds_text(self):
        imported = _imported_modules(handoff)
        for layer in ("feishu", "transport", "providers", "runner", "panel_settings"):
            self.assertNotIn(layer, imported)


class ExecCase(unittest.TestCase):
    def setUp(self):
        self.clock = [NOW.timestamp()]
        self.store = MemoryStore()
        self.projects = mock.Mock(spec=panel.Projects)
        self.projects.enabled = True
        self.projects.settings = Settings()
        self.projects._store.return_value = self.store
        self.resolutions = panel.Resolutions(self.projects, log=lambda *_: None,
                                             wall=lambda: self.clock[0])
        self.source = overview(todo("r1"), todo("r2", reasons=["风控中"], refresh_status="正常"),
                               todo("r3", reasons=["有负面"], refresh_status="正常"))
        self.reports = mock.Mock()
        self.cache = mock.Mock()
        self.cache.view.side_effect = lambda: (self.source, "", self.clock[0])
        self.deps = SimpleNamespace(resolutions=self.resolutions, projects=self.projects,
                                    reports=self.reports, cache=self.cache,
                                    settings=Settings(), config=SimpleNamespace(show_digest=False))
        self.handler = object.__new__(panel.PanelHandler)
        self.handler.server = SimpleNamespace(deps=self.deps)
        self.handler._send_json = lambda status, body: (status, body)
        self.handler.log_error = mock.Mock()

    def rows(self, *ids):
        found = {t.record_id: t for t in self.source.projects[0].todos}
        return [{"record_id": rid, "reasons": found[rid].reasons if rid in found else ["已失效"],
                 "checked_at_ms": TS} for rid in ids]

    def post(self, rows=None, **changes):
        body = {"table_id": "tblA", "rows": self.rows("r1", "r2") if rows is None else rows,
                **changes}
        self.handler._read_body = lambda: json.dumps(body).encode()
        return self.handler._handoff_exec_action()


class TestExecAction(ExecCase):
    def test_the_batch_goes_to_processing_with_one_write_and_one_journal_call(self):
        writes = []
        update = self.store.update_json
        self.store.update_json = lambda *a: writes.append(1) or update(*a)
        status, body = self.post()
        self.assertEqual(status, 200)
        self.assertEqual((body["records"], body["repeat"], body["other"], body["skipped"]),
                         (["r1", "r2"], [], 0, []))
        self.assertEqual(body["exec_handoff_at_ms"], {"r1": TS, "r2": TS + 1}, "时刻逐行加 1")
        self.assertIn("【转交执行】项目甲 · 2 条", body["text"])
        self.assertEqual(len(writes), 2, "显示状态一次，留痕补写完清待补写一次")
        self.reports.record_events.assert_called_once()
        events = self.reports.record_events.call_args.args[0]
        self.assertEqual([(e["record_id"], e["state"], e["exec_handoff"], e["at"]) for e in events],
                         [("r1", "processing", "gone", TS), ("r2", "processing", "risk", TS + 1)])
        self.assertTrue(all("handoff" not in e for e in events),
                        "不借评论区的键：回滚之后旧代码不会把它数成转交评论区")
        d._plan(events)                     # 留痕认这条事件（还是一条「正在处理」）
        entry = self.store.value["tblA/r1"]
        self.assertEqual((entry["state"], entry["exec_handoff"], entry["reasons"]),
                         ("processing", TS, ["已失效"]))
        self.assertEqual(body["work_stats"][0]["processing"], 2)
        shown = summary.apply_resolutions(self.source, self.resolutions.snapshot(), Settings())
        rows = {t.record_id: t for t in shown.projects[0].todos}
        self.assertEqual((rows["r1"].work_state, rows["r1"].exec_handoff_at_ms), ("processing", TS))
        self.assertIsNone(rows["r1"].handoff_at_ms, "不是转交评论区")
        self.assertEqual(panel._todo_json(rows["r2"])["exec_handoff_at_ms"], TS + 1)

    def test_rows_that_do_not_qualify_or_changed_are_left_out_not_the_whole_batch(self):
        rows = [*self.rows("r1", "r3"), {"record_id": "gone", "reasons": ["已失效"]},
                {"record_id": "r2", "reasons": ["风控中"], "checked_at_ms": TS - 1}]
        status, body = self.post(rows)
        self.assertEqual(status, 200)
        self.assertEqual((body["records"], body["other"]), (["r1"], 1))
        self.assertEqual(body["skipped"], ["gone 已不在待办中", "S-01 扫描结果已更新，刷新后再转交"])
        self.assertEqual(set(self.store.value) - {panel.Resolutions.OUTBOX}, {"tblA/r1"})

    def test_a_ticked_row_that_never_qualifies_is_not_told_to_refresh(self):
        """勾选框和排队刷新共用，页面把勾着的行全送来。有负面的行扫描变了，刷新了也进不了名单，
        只算进「另有几行」，不写「刷新后再转交」。"""
        rows = [*self.rows("r1"),
                {"record_id": "r3", "reasons": ["有负面", "卡住了"], "checked_at_ms": TS - 1}]
        status, body = self.post(rows)
        self.assertEqual(status, 200)
        self.assertEqual((body["records"], body["other"], body["skipped"]), (["r1"], 1, []))

    def test_nothing_that_qualifies_writes_nothing(self):
        status, body = self.post(self.rows("r3"))
        self.assertEqual(status, 409)
        self.assertIn("没有能转交执行的", body["error"])
        self.assertEqual((self.store.value, body["other"]), ({}, 1))
        self.reports.record_events.assert_not_called()

    def test_asking_again_rebuilds_the_list_without_recording_twice(self):
        self.post()
        self.clock[0] += 600
        status, again = self.post()
        self.assertEqual((status, again["repeat"]), (200, ["r1", "r2"]))
        self.assertEqual(again["exec_handoff_at_ms"], {"r1": TS, "r2": TS + 1}, "时刻不往后挪")
        self.assertIn("10月28日 14:10 生成", again["text"])
        self.assertEqual(self.reports.record_events.call_count, 1)

    def test_bad_cross_project_or_oversized_requests_never_write(self):
        many = [{"record_id": f"r{i}", "reasons": ["已失效"], "checked_at_ms": TS} for i in range(60)]
        self.source = overview(*(todo(f"r{i}") for i in range(60)))
        for rows, changes, expected in (
                (None, {"table_id": "../x"}, 400), ([], {}, 400), (["r1"], {}, 400),
                ([{"record_id": "r1", "table_id": "tblB", "reasons": ["已失效"]}], {}, 400),
                ([{"record_id": "r1", "reasons": ["已失效"], "checked_at_ms": "1"}], {}, 400),
                (None, {"table_id": "tblGone"}, 409), (many, {}, 400)):
            with self.subTest(rows=str(rows)[:40], changes=changes):
                status, body = self.post(rows, **changes)
                self.assertEqual(status, expected)
        self.assertIn("一批最多转交 50 行", self.post(many)[1]["error"])
        self.assertEqual(self.store.value, {})
        self.reports.record_events.assert_not_called()

    def test_both_kinds_of_handoff_live_side_by_side(self):
        """同一行先转交评论区、再转交执行：两个时刻都留着；再点普通的「正在处理」两个都带过去；
        点「已处理」两个都收掉（验收不分类别）。"""
        self.source = overview(todo("r1", reasons=["已失效", "有负面"]))
        self.handler._read_body = lambda: json.dumps({
            "table_id": "tblA", "record_id": "r1", "reasons": ["已失效", "有负面"],
            "checked_at_ms": TS}).encode()
        self.assertEqual(self.handler._handoff_action()[0], 200)
        self.clock[0] += 60
        self.assertEqual(self.post([{"record_id": "r1", "reasons": ["已失效", "有负面"],
                                     "checked_at_ms": TS}])[0], 200)
        entry = self.store.value["tblA/r1"]
        self.assertEqual((entry["handoff"], entry["exec_handoff"]), (TS, TS + 60_000))
        self.clock[0] += 60
        self.handler._read_body = lambda: json.dumps({
            "table_id": "tblA", "record_id": "r1", "reasons": ["已失效", "有负面"],
            "checked_at_ms": TS, "state": "processing"}).encode()
        self.assertEqual(self.handler._resolve_action()[0], 200)
        entry = self.store.value["tblA/r1"]
        self.assertEqual((entry["handoff"], entry["exec_handoff"]), (TS, TS + 60_000))
        self.handler._read_body = lambda: json.dumps({
            "table_id": "tblA", "record_id": "r1", "reasons": ["已失效", "有负面"],
            "checked_at_ms": TS, "state": "resolved"}).encode()
        self.assertEqual(self.handler._resolve_action()[0], 200)
        self.assertNotIn("exec_handoff", self.store.value["tblA/r1"])
        self.assertNotIn("handoff", self.store.value["tblA/r1"])

    def test_journal_failure_does_not_block_the_list(self):
        self.reports.record_events.side_effect = RuntimeError("journal unavailable")
        status, body = self.post()
        self.assertEqual(status, 200)
        self.assertIn("留痕待同步", body["warning"])
        self.assertEqual([e["exec_handoff"] for e in self.store.value[panel.Resolutions.OUTBOX]],
                         ["gone", "risk"])

    def test_store_failure_hands_nothing_over(self):
        with mock.patch.object(self.store, "update_json", side_effect=RuntimeError("unavailable")):
            status, body = self.post()
        self.assertEqual(status, 500)
        self.assertNotIn("text", body)
        self.reports.record_events.assert_not_called()

    def test_it_never_touches_a_business_table_and_needs_the_registry(self):
        self.post()
        self.projects._bitable.assert_not_called()
        self.assertEqual(panel.BUSINESS_WRITE_WHITELIST, ("排队刷新",))
        self.projects.enabled = False
        self.projects.why_disabled.return_value = "没配 FEISHU_REGISTRY"
        status, body = self.post()
        self.assertEqual(status, 400)
        self.assertIn("FEISHU_REGISTRY", body["error"])

    def test_authentication_and_csrf_come_first(self):
        self.handler.path = "/api/handoff-exec"
        self.handler._handoff_exec_action = mock.Mock(return_value=(200, {}))
        self.handler._authed = lambda: False
        self.assertEqual(self.handler.do_POST()[0], 401)
        self.handler._authed = lambda: True
        self.handler._csrf_ok = lambda: False
        self.assertEqual(self.handler.do_POST()[0], 403)
        self.handler._handoff_exec_action.assert_not_called()
        self.handler._csrf_ok = lambda: True
        self.handler.do_POST()
        self.handler._handoff_exec_action.assert_called_once()


class TestBatchWrite(ExecCase):
    """整批一次存进「面板设置」那一格，撞得上两处现有的上限。"""

    def fill(self, count):
        self.store.value = {f"tblOld/rec{i:04d}": {
            "reasons": ["已失效"], "seen": TS - DAY, "at": TS - DAY + i,
            "post_key": f"xhs:{i:024x}"} for i in range(count)}

    def test_a_full_batch_does_not_push_out_older_records(self):
        """一条记录一百来字：按一条一千字预留的话，五十行一批会挤掉几万字别人早先点的
        「已处理」，那几行会重新冒出来。按这一批实际的字数预留就不会。"""
        self.fill(480)
        size = len(json.dumps(self.store.value, ensure_ascii=False))
        self.assertGreater(size, panel.Resolutions.ENTRIES_MAX_CHARS - 50 * 1000)
        self.source = overview(*(todo(f"r{i}") for i in range(20)))
        self.assertEqual(self.post(self.rows(*(f"r{i}" for i in range(20))))[0], 200)
        old = [k for k in self.store.value if k.startswith("tblOld/")]
        self.assertEqual(len(old), 480, "一条都没挤掉")
        self.assertEqual(sum(k.startswith("tblA/") for k in self.store.value), 20)

    def replace_the_oldest(self, others):
        """存着的记录里最早的一条是 r1 转交执行的记录，r1 多了个原因、显示回了待处理；
        和一行新的 r2 一起再拼一次名单。返回 (接口的回复, r1 当时转交的时刻)。"""
        old = TS - 2 * DAY
        self.fill(others)
        self.store.value["tblA/r1"] = {"reasons": ["已失效"], "seen": old, "at": old,
                                       "state": "processing", "post_key": "xhs:r1post",
                                       "exec_handoff": old}
        self.source = overview(todo("r1", reasons=["已失效", "刷新失败"], refresh_status="刷新失败"),
                               todo("r2", reasons=["风控中"], refresh_status="正常"))
        status, body = self.post(self.rows("r1", "r2"))
        self.assertEqual((status, body["repeat"]), (200, ["r1"]))
        return body, old

    def assert_the_handoff_was_carried(self, body, old):
        entry = self.store.value["tblA/r1"]
        self.assertEqual((entry["state"], entry.get("exec_handoff"), entry["reasons"]),
                         ("processing", old, ["已失效", "刷新失败"]), "转交的时刻原样带过去")
        self.assertEqual(body["exec_handoff_at_ms"], {"r1": old, "r2": TS + 1})
        events = self.reports.record_events.call_args.args[0]
        self.assertEqual([(e["record_id"], e.get("exec_handoff")) for e in events],
                         [("r1", None), ("r2", "risk")], "r1 不再记一次转交")

    def test_a_full_store_keeps_the_handoff_it_is_replacing(self):
        """记录攒满 500 条，最早的一条正好是这一批要换掉的：先收掉最早的再换，旧记录没了，
        转交的时刻带不过去，再拼一次名单就又记一次转交。换完也不超过条数上限。"""
        body, old = self.replace_the_oldest(panel.Resolutions.MAX_ENTRIES - 1)
        self.assert_the_handoff_was_carried(body, old)
        self.assertEqual(len(self.store.value), panel.Resolutions.MAX_ENTRIES)
        self.assertNotIn("tblOld/rec0000", self.store.value, "挤掉的是别人最早点的那条")

    def test_a_store_at_the_char_limit_keeps_the_handoff_it_is_replacing(self):
        """按字数收也一样：不收这一批要换掉的那条，换完也不超过字数上限。"""
        self.fill(20)
        cap = len(json.dumps(self.store.value, ensure_ascii=False)) + 200
        self.store.value.clear()
        with mock.patch.object(panel.Resolutions, "ENTRIES_MAX_CHARS", cap):
            body, old = self.replace_the_oldest(20)
        self.assert_the_handoff_was_carried(body, old)
        self.assertLessEqual(len(json.dumps(self.store.value, ensure_ascii=False)), cap)
        self.assertLess(sum(k.startswith("tblOld/") for k in self.store.value), 20)

    def test_fifty_events_fit_in_the_outbox_while_the_journal_is_down(self):
        self.reports.record_events.side_effect = RuntimeError("journal unavailable")
        self.source = overview(*(todo(f"r{i:02d}", post_key=f"douyin:{7300000000000000000 + i}")
                                 for i in range(50)))
        self.assertEqual(self.post(self.rows(*(f"r{i:02d}" for i in range(50))))[0], 200)
        self.assertEqual(len(self.store.value[panel.Resolutions.OUTBOX]), 50)
        self.assertNotIn(panel.Resolutions.DROPPED, self.store.value, "一条都没丢")

    def test_without_a_journal_only_the_display_state_is_saved(self):
        item = {"table_id": "tblA", "record_id": "r1", "reasons": ["已失效"], "seen": TS,
                "exec_handoff": "gone"}
        self.assertEqual(self.resolutions.transition_many([], self.reports), "")
        self.assertEqual(self.store.value, {})
        self.resolutions.transition_many([item])
        self.assertEqual(self.store.value["tblA/r1"]["exec_handoff"], TS)
        self.assertNotIn(panel.Resolutions.OUTBOX, self.store.value)


class TestARefreshFailureKeepsTheRecord(ExecCase):
    """已转交执行的失效行赶上一轮「刷新失败」：「链接失效」标签还在，帖子没被确认活过来。
    记录不能被当成问题消了收掉。"""

    def collect(self, *, tags, status):
        settings = Settings()
        f = settings.fields
        record = {"record_id": "r1", "fields": {
            f.link: LINK, f.traffic_status: list(tags), f.refresh_status: status,
            f.last_updated: TS, f.consecutive_failures: 2}}
        return panel.collect([("项目甲", FakeTable(healthy_meta(settings), [record],
                                                   app_token="baseA", table_id="tblA"))],
                             settings, {}, now=NOW)

    def test_the_reason_stays_while_the_tag_is_still_on(self):
        for status in ("刷新失败", "疑似受限"):
            with self.subTest(status=status):
                row = self.collect(tags=["链接失效"], status=status).projects[0].todos[0]
                self.assertEqual(row.reasons, ["已失效", status])
        self.assertEqual(self.collect(tags=[], status="刷新失败").projects[0].todos[0].reasons,
                         ["刷新失败"], "没有标签的刷新失败照旧")
        settings = Settings()
        settings.tags.link_dead = ""
        self.assertEqual(summary._todo_reasons(
            summary.runner.row_from_record({"record_id": "r", "fields": {
                settings.fields.link: LINK, settings.fields.traffic_status: ["链接失效"]}},
                settings), settings, refresh_status="刷新失败", negative_status="", stale=False),
            ["刷新失败"], "关掉「链接失效」标签的配置不受影响")

    def test_a_failed_round_does_not_close_the_handoff_and_the_next_round_brings_it_back(self):
        self.source = self.collect(tags=["链接失效"], status="已失效")
        self.assertEqual(self.source.projects[0].todos[0].reasons, ["已失效"])
        self.resolutions.journaling = True
        self.assertEqual(self.post([{"record_id": "r1", "reasons": ["已失效"],
                                     "checked_at_ms": TS}])[0], 200)
        failed = self.collect(tags=["链接失效"], status="刷新失败")
        self.assertEqual(self.resolutions.reconcile(failed), 0, "记录不收")
        row = summary.apply_resolutions(failed, self.resolutions.snapshot(), Settings())
        self.assertEqual(row.projects[0].todos[0].work_state, "pending",
                         "多了个原因，这一轮提示待处理")
        back = summary.apply_resolutions(self.source, self.resolutions.snapshot(), Settings())
        self.assertEqual((back.projects[0].todos[0].work_state,
                          back.projects[0].todos[0].exec_handoff_at_ms), ("processing", TS))
        self.assertEqual(self.reports.record_events.call_count, 1, "没补自动的待处理")

    def test_handing_it_over_again_after_a_failed_round_is_not_a_second_handoff(self):
        """转交过的行赶上一轮刷新失败，多了个原因、显示回了待处理（行上没有转交时刻），
        第二天又勾上它拼一次名单：存着的记录里这次转交还在，不能再记一次新的转交——
        日报会把转交挪到第二天那一期、再数一遍。这一行回到正在处理，转交时刻照旧，
        留痕记一条普通的「正在处理」（日报认作还是那次转交）。"""
        self.source = self.collect(tags=["链接失效"], status="已失效")
        self.resolutions.journaling = True
        self.assertEqual(self.post([{"record_id": "r1", "reasons": ["已失效"],
                                     "checked_at_ms": TS}])[0], 200)
        self.clock[0] += DAY / 1000
        self.source = self.collect(tags=["链接失效"], status="刷新失败")
        row = summary.apply_resolutions(self.source, self.resolutions.snapshot(),
                                        Settings()).projects[0].todos[0]
        self.assertEqual((row.work_state, row.exec_handoff_at_ms), ("pending", None))
        status, body = self.post([{"record_id": "r1", "reasons": row.reasons,
                                   "checked_at_ms": row.checked_at_ms}])
        self.assertEqual((status, body["records"], body["repeat"], body["exec_handoff_at_ms"]),
                         (200, ["r1"], ["r1"], {"r1": TS}))
        events = [e for call in self.reports.record_events.call_args_list for e in call.args[0]]
        self.assertEqual([(e["at"], e["state"], e.get("exec_handoff")) for e in events],
                         [(TS, "processing", "gone"), (TS + DAY, "processing", None)])
        row = summary.apply_resolutions(self.source, self.resolutions.snapshot(),
                                        Settings()).projects[0].todos[0]
        self.assertEqual((row.work_state, row.exec_handoff_at_ms), ("processing", TS))
        self.assertEqual(report(events, *d.window_for_date("2026-10-29"))["exec_handoff"], ZERO,
                         "第二天那一期没有新转交")

    def test_a_link_that_comes_back_closes_it_automatically(self):
        self.source = self.collect(tags=["链接失效"], status="已失效")
        self.resolutions.journaling = True
        self.post([{"record_id": "r1", "reasons": ["已失效"], "checked_at_ms": TS}])
        self.clock[0] += 60
        self.assertEqual(self.resolutions.reconcile(self.collect(tags=[], status="正常")), 1)
        self.assertNotIn("tblA/r1", self.store.value)
        auto = self.store.value[panel.Resolutions.OUTBOX][-1]
        self.assertEqual((auto["state"], auto["auto"]), ("pending", True))


def handed(at, post="xhs:a", record="a", what="gone", **extra):
    return {"type": "status", "at": at, "table_id": "tblA", "record_id": record,
            "state": "processing", "post_key": post, "exec_handoff": what, **extra}


def marked(state, at, post="xhs:a", record="a", **extra):
    return {"type": "status", "at": at, "table_id": "tblA", "record_id": record,
            "state": state, "post_key": post, **extra}


def seen(at, post="xhs:a", record="a"):
    return {"type": "scan", "at": at, "table_id": "tblA", "record_id": record,
            "post_key": post, "negative_checked": True,
            "hits": [{"id": "c-" + record, "content": "合成评论", "keywords": ["踩雷"]}]}


def report(events, start=START, end=END):
    return d.aggregate(events, start, end, "tblA", "项目甲", as_of_ms=end)


ZERO = {"sent": 0, "accepted": 0, "accepted_auto": 0, "accepted_earlier": 0,
        "accepted_earlier_auto": 0, "sent_gone": 0, "sent_risk": 0}


class TestExecInTheDailyReport(unittest.TestCase):
    def test_no_exec_handoff_means_no_line_and_all_zero(self):
        r = report([seen(START + 1000), marked("processing", START + 2000)])
        self.assertEqual(r["exec_handoff"], ZERO)
        self.assertNotIn("转交执行", r["text"])

    def test_sent_and_accepted_are_counted_per_post_and_split_by_kind(self):
        events = [
            handed(START + 1000), marked("resolved", START + 3 * HOUR),               # a：人点已处理
            handed(START + 1000, "xhs:b", "b"),                                       # b：链接恢复，自动收起
            marked("pending", START + 3 * HOUR, "xhs:b", "b", auto=True),
            handed(START + 1000, "xhs:c", "c", what="risk"),                          # c：还在等
            handed(START + 1000, "xhs:e", "e"), marked("pending", START + 2000, "xhs:e", "e"),  # e：撤回
            handed(START - 2 * HOUR, "xhs:g", "g"), marked("resolved", START + HOUR, "xhs:g", "g"),
        ]
        r = report(events)
        self.assertEqual(r["exec_handoff"], {"sent": 3, "accepted": 2, "accepted_auto": 1,
                                             "accepted_earlier": 1, "accepted_earlier_auto": 0,
                                             "sent_gone": 2, "sent_risk": 1})
        self.assertIn("时段内转交执行 3 篇（已失效 2、风控中 1），其中 2 篇已验收（1 篇是不再挂着"
                      "失效或风控、自动收起的，没人点「已处理」）；此前转交执行、时段内验收 1 篇。",
                      r["text"])
        self.assertEqual(r["handoff"]["sent"], 0, "转交执行不算进转交评论区")

    def test_the_two_kinds_are_counted_apart(self):
        comment = {**marked("processing", START + 1000, "xhs:n", "n"), "handoff": "control"}
        r = report([seen(START + 500, "xhs:n", "n"), comment, handed(START + 2000)])
        self.assertEqual((r["handoff"]["sent"], r["exec_handoff"]["sent"]), (1, 1))

    def test_a_negative_scan_does_not_reopen_an_accepted_exec_handoff(self):
        """失效没有扫描留痕，验收不按负面判：验收之后扫到负面，转交评论区会算回没验收，
        转交执行不会。"""
        r = report([handed(START + 1000), marked("resolved", START + 2000), seen(START + 3000)])
        self.assertEqual(r["exec_handoff"]["accepted"], 1)
        r = report([handed(START + 1000), marked("resolved", START + 2000),
                    seen(START + 3000), marked("pending", START + 4000, auto=True)])
        self.assertEqual((r["exec_handoff"]["accepted"], r["exec_handoff"]["accepted_auto"]), (1, 0),
                         "人点过的验收不被后来的自动收起改成自动")

    def test_an_acceptance_settles_once_its_period_closes(self):
        events = [handed(START - DAY + HOUR), marked("resolved", START - DAY + 2 * HOUR),
                  marked("processing", START + HOUR), marked("resolved", START + 2 * HOUR)]
        self.assertEqual(report(events)["exec_handoff"], ZERO,
                         "上一期已经报过已验收，这一期的状态不再算到那次转交头上")

    def test_the_line_reaches_the_copied_report(self):
        events = [{"type": "coverage", "at": START - DAY, "table_id": "tblA"},
                  {"type": "run_start", "at": START + 1, "table_id": "tblA", "run_id": "n",
                   "mode": "queue"},
                  {"type": "run_end", "at": START + 2, "table_id": "tblA", "run_id": "n",
                   "mode": "queue"},
                  handed(START + 1000, what="risk")]
        shown = d.present_report(report(events), None, END + 1)
        self.assertEqual(shown["display_mode"], "journal")
        self.assertIn("时段内转交执行 1 篇（风控中 1），其中 0 篇已验收。", shown["text"].split("\n"))
        quiet = d.present_report(report(events[:3]), None, END + 1)
        self.assertNotIn("转交执行", quiet["text"])


class TestExecReachesTheReport(ExecCase):
    """从点按钮到日报：面板写进「巡检留痕」（假的表）的事件，日报读回来数得出来。"""

    def setUp(self):
        super().setUp()
        self.table = JournalTable()
        self.journal = d.Journal(FakeWorkspace(), lambda *_: self.table, "base",
                                 log=lambda _: None, wall=lambda: self.clock[0])
        self.journal.append([{"type": "coverage", "at": START - DAY, "table_id": "tblA"},
                             {"type": "scan", "at": START + 1000, "table_id": "tblA",
                              "record_id": "r9", "post_key": "xhs:r9post", "hits": [],
                              "negative_checked": True}])
        self.reports = panel.DailyReports(self.projects, journal=self.journal,
                                          wall=lambda: self.clock[0])
        self.reports.resolutions = self.resolutions
        self.resolutions.journaling = True
        self.deps.reports = self.reports

    def today(self):
        self.clock[0] += 1
        return self.reports.get(self.source, date="2026-10-28")["reports"][0]

    def test_handover_then_automatic_close_shows_up_in_todays_report(self):
        self.assertEqual(self.post()[0], 200)
        shown = self.today()
        self.assertEqual((shown["exec_handoff"]["sent"], shown["exec_handoff"]["accepted"]), (2, 0))
        self.assertIn("时段内转交执行 2 篇（已失效 1、风控中 1），其中 0 篇已验收。", shown["text"])
        self.clock[0] += 1800
        self.source = overview(todo("r2", reasons=["风控中"], refresh_status="正常"))
        self.assertEqual(self.resolutions.reconcile(self.source), 1)        # r1 链接恢复
        shown = self.today()
        self.assertEqual((shown["exec_handoff"]["accepted"],
                          shown["exec_handoff"]["accepted_auto"]), (1, 1))


class TestExecInThePage(unittest.TestCase):
    def test_a_handed_over_row_says_so_and_keeps_the_time(self):
        row = todo(work_state="processing", exec_handoff_at_ms=TS)
        markup = panel_view._todo_row(row, 8, False, main=True, resolvable=True)
        self.assertIn(f"data-exec-handoff={TS}", markup)
        self.assertIn(panel_view._EXEC_CHIP, markup)
        self.assertNotIn(panel_view._HANDOFF_CHIP, markup)
        for plain in (todo(work_state="processing"), todo(exec_handoff_at_ms=TS)):
            markup = panel_view._todo_row(plain, 8, False, main=True, resolvable=True)
            self.assertNotIn("data-exec-handoff", markup)
            self.assertNotIn("已转交执行", markup)

    def test_the_button_sits_next_to_queueing_only_where_states_can_be_saved(self):
        for rows in ([todo()], []):
            on = panel_view._todo_table(rows, 8, False, resolvable=True)
            self.assertLess(on.index("id=btnQueue"), on.index("id=btnExec"))
            self.assertLess(on.index("id=queueBar"), on.index("id=execBox hidden"))
            self.assertIn("id=execCopy", on)
            off = panel_view._todo_table(rows, 8, False, resolvable=False)
            self.assertNotIn("btnExec", off)
            self.assertNotIn("execBox", off)

    def test_the_script_posts_to_the_route_and_clears_the_ticks(self):
        script = panel_view._SCRIPT
        start = script.index('fetch("/api/handoff-exec", {method: "POST"')
        self.assertIn('"X-Panel-Token": token', script[start:start + 200])
        block = script[start:script.index("if (execCopy)", start)]
        self.assertIn('confirmed[tr.dataset.tbl + "/" + tr.dataset.rec]', block,
                      "只按服务端确认的 table_id + record_id 清勾")
        self.assertIn("box.checked = false", block, "交完清勾，免得接着误点排队刷新")
        self.assertIn("else left++", block, "没确认成功的行留着勾供手动重试")
        self.assertEqual(script.count(panel_view._EXEC_CHIP.replace("'", '"')), 1,
                         "脚本里的标记和服务端画的是同一段")
        self.assertIn('".chip.exec-handoff"', script, "退回待处理 / 已处理时收掉标记")
        self.assertIn('" · 转交执行：本期转交 "', script, "统计说明里也列出来")
        self.assertNotIn("open.feishu.cn", script)

    def execable(self, risk, reasons):
        """页面脚本里的 execable，按钮上的 data-risk 是 risk。"""
        script = panel_view._SCRIPT
        start = script.index("  function reasonsOf(tr)")
        function = script[start:script.index("  function sync()", start)]
        program = (f"var btnExec = {{dataset: {{risk: {json.dumps(risk)}}}}};\n" + function + """
var rows = REASONS.map(function(r){ return {dataset: {reasons: JSON.stringify(r)}}; });
rows.push({dataset: {reasons: "not json"}});
process.stdout.write(JSON.stringify(rows.map(execable)));
""").replace("REASONS", json.dumps(reasons, ensure_ascii=False))
        result = run_node_program(program)
        return json.loads(result.stdout)

    @unittest.skipUnless(shutil.which("node"), "浏览器脚本行为检查需要 Node")
    def test_the_count_only_takes_dead_link_and_risk_rows(self):
        self.assertEqual(
            self.execable("风控中", [["已失效"], ["风控中", "有负面"], ["疑似受限"], ["有负面"],
                                     ["刷新失败"]]),
            [True, True, False, False, False, False])

    @unittest.skipUnless(shutil.which("node"), "浏览器脚本行为检查需要 Node")
    def test_the_count_takes_the_configured_risk_tag(self):
        """风控标签改了名：页面按配置里的名字认，和服务端 exec_kinds 一样；关掉了就不认。"""
        settings = Settings()
        settings.tags.risk = "风控标记"
        reasons = [["风控标记"], ["风控中"], ["已失效"]]
        expected = [bool(handoff.exec_kinds(todo(reasons=r), settings)) for r in reasons]
        self.assertEqual(expected, [True, False, True])
        self.assertEqual(self.execable("风控标记", reasons), [*expected, False])
        self.assertEqual(self.execable("", [["风控中"], ["已失效"]]), [False, True, False])


class TestExecPageGetsTheRiskTag(ExecCase):
    def test_the_served_page_puts_the_configured_risk_tag_on_the_button(self):
        self.deps.settings.tags.risk = "风控标记"
        self.deps.config = panel.PanelConfig.from_env({
            "PANEL_PASSWORD": "a-long-enough-password", "FEISHU_DOMAIN": "https://x.feishu.cn"})
        self.deps.render_page = panel_view.overview_page
        self.deps.logs = self.deps.balances = self.deps.standby = self.deps.keeping = None
        self.handler._view = lambda: (self.source, "", NOW.timestamp())
        self.handler._outages = lambda balances: []
        self.handler._session_token = lambda: ""
        page = self.handler._page()
        button = re.search(r"<button[^>]*id=btnExec[^>]*>", page).group(0)
        self.assertIn("data-risk='风控标记'", button)


if __name__ == "__main__":
    unittest.main()
