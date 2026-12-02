"""面板上的「转交评论区」：转交单内容、状态变化、留痕事件、日报计数、界面契约。

全部离线、全是合成的例子。这个文件里最要紧的几条不变量：评论原文不比面板多露出
一个字（PANEL_SHOW_DIGEST 关着时转交单里没有评论正文、昵称、IP 属地；开着时 IP 属地
和赞数也不带，昵称按快照的格式剥掉）；面板不发消息、不写业务表；验收不另造，还是
「已处理」那一套。
"""

import copy
import json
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
START, END = d.window_for_date("2026-10-28")
NEXT, THIRD = d.window_for_date("2026-10-29"), d.window_for_date("2026-10-30")   # 之后两期
LINK = "https://www.xiaohongshu.com/explore/65a1b2c3d4e5f60718293a4b"
# 表里「负面评论快照」那一格的样子（analyze.format_negative_digest）：带昵称、赞数、IP 属地。
DIGEST = "1. [命中「踩雷」 · 3赞 · 某省] 路人甲: 用了两天就踩雷\n2. [命中「退款」] 路人乙: 想退款了"
PRIVATE = ("用了两天就踩雷", "想退款了", "路人甲", "路人乙", "某省", "3赞")


def todo(record_id="r", **kwargs):
    values = dict(record_id=record_id, project="项目甲", record_url="", link_cell=LINK,
                  table_id="tblA", reasons=["有负面"], checked_at_ms=TS, post_url=LINK,
                  post_key="xhs:65a1b2c3d4e5f60718293a4b", label="合成的示例标题",
                  persona="S-01", negative_digest=DIGEST)
    values.update(kwargs)
    return summary.TodoRow(**values)


def overview(*rows, **project):
    return summary.Overview(projects=[summary.ProjectSnapshot(
        label="项目甲", app_token="baseA", table_id="tblA", todos=list(rows), **project)])


def ticket(row=None, **kwargs):
    kwargs.setdefault("want", "control")
    kwargs.setdefault("cause", "negative")
    return handoff.ticket(row or todo(), settings=Settings(), **kwargs)


class TestTicket(unittest.TestCase):
    def test_it_carries_what_the_comment_writer_needs(self):
        lines = ticket().split("\n")
        self.assertEqual(lines[0], "【转交评论区】项目甲")
        for line in (f"帖子链接：{LINK}", "标题：合成的示例标题", "素人编号：S-01", "平台：小红书",
                     "命中原因：负面词（命中词：踩雷、退款）",
                     "发现时间：10月28日 14:00（北京时间，最近一次巡查看到负面）",
                     "期望动作：控评（补新评论把负面压下去）"):
            self.assertIn(line, lines)
        self.assertTrue(any(line.startswith("负面摘要：共 2 条负面评论") for line in lines))
        self.assertTrue(lines[-1].startswith("验收："))

    def test_the_person_says_which_kind_of_word_and_which_action(self):
        """负面词和竞品词在表里是同一份词表，机器分不出：由转交的人选，照选的写。"""
        text = ticket(want="follow", cause="competitor")
        self.assertIn("命中原因：竞品词（命中词：踩雷、退款）", text)
        self.assertIn("期望动作：补承接评", text)
        self.assertIn("命中原因：负面词和竞品词", ticket(cause="both"))
        self.assertIn("命中原因：负面词或竞品词，没区分（命中词：踩雷、退款）", ticket(cause="unsure"))
        for bad in ({"want": "delete"}, {"cause": "guess"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ticket(**bad)

    def test_comment_text_stays_out_while_the_digest_switch_is_off(self):
        text = ticket(show_comments=False)
        for private in PRIVATE:
            self.assertNotIn(private, text)
        self.assertIn("评论原文不在转交单里", text)
        self.assertEqual(text, ticket(), "不传就是关着")

    def test_switch_on_adds_bodies_but_never_names_likes_or_locations(self):
        text = ticket(show_comments=True)
        self.assertIn("1. 命中「踩雷」：用了两天就踩雷", text)
        self.assertIn("2. 命中「退款」：想退款了", text)
        for private in ("路人甲", "路人乙", "某省", "3赞"):
            self.assertNotIn(private, text)

    def test_the_full_page_snapshot_never_enters_the_ticket(self):
        """「评论区快照」（整页评论）开着开关也不进转交单：转交的是那几条负面。"""
        row = todo(digest="路人丙: 整页评论里的一条")
        for on in (False, True):
            self.assertNotIn("整页评论", ticket(row, show_comments=on))

    def test_missing_pieces_are_said_plainly_not_invented(self):
        row = todo(post_url="", post_key="row:r", label="示例" * 30, persona="",
                   checked_at_ms=None, negative_digest="")
        text = ticket(row)
        self.assertIn("帖子链接：这一行没有可点开的链接", text)
        self.assertIn("平台：未识别", text)
        self.assertIn("发现时间：未知", text)
        self.assertIn("负面摘要：条数待核实", text)
        self.assertIn("命中原因：负面词\n", text, "没读到命中词就不写括号")
        self.assertNotIn("素人编号", text)
        self.assertIn("标题：" + "示例" * 12 + "…\n", text, "整段文案不带出去，只带开头")
        self.assertIn("平台：抖音", ticket(todo(post_key="douyin:7301234567890123456")))

    def test_a_full_snapshot_reports_a_lower_bound(self):
        full = "\n".join(f"{i}. [命中「踩雷」] 合成评论{i}" for i in range(1, 9))
        self.assertIn("负面摘要：至少 8 条负面评论", ticket(todo(negative_digest=full)))

    def test_the_module_only_builds_text(self):
        """转交单模块不发消息、不读写任何东西：它连 feishu / transport 都不 import。"""
        imported = _imported_modules(handoff)
        for layer in ("feishu", "transport", "providers", "runner", "panel_settings"):
            self.assertNotIn(layer, imported)

    def test_only_what_the_panel_already_read_can_reach_the_ticket(self):
        """走一遍面板真正的读表路径：开关关着时「评论区快照」那一列根本没读回来，
        负面评论的正文、昵称也进不了转交单。"""
        settings = Settings()
        f = settings.fields
        record = {"record_id": "r1", "fields": {
            f.link: LINK, f.negative_status: settings.negative_status.found,
            f.negative_digest: DIGEST, f.comment_digest: "路人丙: 整页评论里的一条",
            f.last_updated: TS}}
        table = FakeTable(healthy_meta(settings), [record])
        row = panel.collect([("项目甲", table)], settings, {}, now=NOW,
                            show_digest=False).projects[0].todos[0]
        self.assertEqual(row.reasons, ["有负面"])
        self.assertNotIn(f.comment_digest, table.searched_fields)
        text = handoff.ticket(row, want="control", cause="negative", settings=settings)
        for private in (*PRIVATE, "整页评论"):
            self.assertNotIn(private, text)
        self.assertIn("命中词：踩雷、退款", text)
        self.assertIn(f"帖子链接：{LINK}", text)


class HandoffCase(unittest.TestCase):
    def setUp(self):
        self.clock = [NOW.timestamp()]
        self.store = MemoryStore()
        self.projects = mock.Mock(spec=panel.Projects)
        self.projects.enabled = True
        self.projects.settings = Settings()
        self.projects._store.return_value = self.store
        self.resolutions = panel.Resolutions(self.projects, log=lambda *_: None,
                                             wall=lambda: self.clock[0])
        self.source = overview(todo())
        self.reports = mock.Mock()
        self.cache = mock.Mock()
        self.cache.view.side_effect = lambda: (self.source, "", self.clock[0])
        self.config = SimpleNamespace(show_digest=False)
        self.deps = SimpleNamespace(resolutions=self.resolutions, projects=self.projects,
                                    reports=self.reports, cache=self.cache,
                                    settings=Settings(), config=self.config)
        self.handler = object.__new__(panel.PanelHandler)
        self.handler.server = SimpleNamespace(deps=self.deps)
        self.handler._send_json = lambda status, body: (status, body)
        self.handler.log_error = mock.Mock()

    def post(self, action="_handoff_action", **changes):
        body = {"table_id": "tblA", "record_id": "r", "reasons": ["有负面"],
                "checked_at_ms": TS, **changes}
        self.handler._read_body = lambda: json.dumps(body).encode()
        return getattr(self.handler, action)()


class TestHandoffAction(HandoffCase):
    def test_it_moves_the_row_to_processing_and_remembers_when(self):
        status, body = self.post(want="follow", cause="competitor")
        self.assertEqual(status, 200)
        self.assertEqual((body["state"], body["repeat"], body["handoff_at_ms"]),
                         ("processing", False, TS))
        self.assertIn("【转交评论区】项目甲", body["text"])
        self.assertIn("期望动作：补承接评", body["text"])
        self.assertIn("命中原因：竞品词", body["text"])
        entry = self.store.value["tblA/r"]
        self.assertEqual((entry["state"], entry["handoff"], entry["at"]), ("processing", TS, TS))
        self.assertEqual(body["work_stats"][0]["processing"], 1)
        shown = summary.apply_resolutions(self.source, self.resolutions.snapshot(), Settings())
        row = shown.projects[0].todos[0]
        self.assertEqual((row.work_state, row.handoff_at_ms), ("processing", TS))
        self.assertEqual(panel._todo_json(row)["handoff_at_ms"], TS)
        self.assertIsNone(self.source.projects[0].todos[0].handoff_at_ms, "缓存里那份不动")

    def test_the_journal_gets_one_status_event_marked_as_a_handoff(self):
        self.post(want="control")
        self.reports.record_events.assert_called_once()
        events = self.reports.record_events.call_args.args[0]
        self.assertEqual(events, [{"type": "status", "at": TS, "table_id": "tblA",
                                   "record_id": "r", "state": "processing",
                                   "post_key": "xhs:65a1b2c3d4e5f60718293a4b",
                                   "handoff": "control"}])
        self.assertNotIn("用了两天就踩雷", json.dumps(events, ensure_ascii=False),
                         "留痕里只有状态，没有评论正文")
        d._plan(events)                     # 留痕认这条事件（还是一条「正在处理」）

    def test_a_request_without_a_cause_says_it_was_not_told_apart(self):
        """人没选命中原因：转交单照实写「没区分」，不拿「负面词」当默认。"""
        text = self.post()[1]["text"]
        self.assertIn("命中原因：负面词或竞品词，没区分（命中词：踩雷、退款）", text)
        self.assertEqual(next(iter(handoff.CAUSES)), "unsure", "页面下拉的第一项就是它")

    def test_asking_again_only_rebuilds_the_ticket(self):
        first = self.post()[1]
        self.clock[0] += 600
        status, again = self.post(want="follow")
        self.assertEqual(status, 200)
        self.assertTrue(again["repeat"])
        self.assertEqual(again["handoff_at_ms"], TS, "转交的时刻不往后挪")
        self.assertIn("期望动作：补承接评", again["text"])
        self.assertNotEqual(first["text"], again["text"])
        self.assertEqual(self.reports.record_events.call_count, 1, "不重复记一条转交")
        self.assertEqual(self.store.value["tblA/r"]["at"], TS)

    def test_a_row_someone_is_already_working_on_can_still_be_handed_off(self):
        self.assertEqual(self.post("_resolve_action", state="processing")[0], 200)
        self.assertNotIn("handoff", self.store.value["tblA/r"])
        self.clock[0] += 60
        status, body = self.post()
        self.assertEqual((status, body["repeat"]), (200, False))
        self.assertEqual(self.store.value["tblA/r"]["handoff"], body["handoff_at_ms"])
        self.assertEqual(self.reports.record_events.call_args.args[0][0]["handoff"], "control")

    def test_comment_text_follows_the_panel_switch(self):
        text = self.post()[1]["text"]
        for private in PRIVATE:
            self.assertNotIn(private, text)
        self.config.show_digest = True
        text = self.post()[1]["text"]
        self.assertIn("用了两天就踩雷", text)
        self.assertNotIn("路人甲", text)

    def test_only_rows_with_a_negative_can_be_handed_off(self):
        self.source = overview(todo(reasons=["风控中"]))
        status, body = self.post(reasons=["风控中"])
        self.assertEqual(status, 409)
        self.assertIn("没有负面", body["error"])
        self.assertEqual(self.store.value, {})

    def test_forged_stale_or_unknown_requests_never_write(self):
        for changes, expected in (({"record_id": "absent"}, 409), ({"table_id": "absent"}, 409),
                                  ({"checked_at_ms": TS - 1}, 409),
                                  ({"reasons": ["有负面", "风控中"]}, 409),
                                  ({"want": "delete"}, 400), ({"cause": ["negative"]}, 400),
                                  ({"table_id": "../x"}, 400)):
            with self.subTest(changes=changes):
                self.assertEqual(self.post(**changes)[0], expected)
        self.assertEqual(self.store.value, {})
        self.reports.record_events.assert_not_called()

    def test_acceptance_is_the_existing_resolved_button(self):
        """验收不另造：转交之后点「已处理」就是验收，记录回到普通的「已处理」。"""
        self.post()
        self.clock[0] += 3600
        self.assertEqual(self.post("_resolve_action", state="resolved")[0], 200)
        entry = self.store.value["tblA/r"]
        self.assertNotIn("handoff", entry)
        self.assertNotIn("state", entry)
        shown = summary.apply_resolutions(self.source, self.resolutions.snapshot(), Settings())
        self.assertEqual(shown.resolved[0].work_state, "resolved")
        states = [call.args[0][0]["state"] for call in self.reports.record_events.call_args_list]
        self.assertEqual(states, ["processing", "resolved"])

    def test_returning_to_pending_drops_the_handoff(self):
        self.post()
        self.assertEqual(self.post("_resolve_action", state="pending")[0], 200)
        self.assertNotIn("tblA/r", self.store.value)

    def test_a_new_problem_reopens_the_row_and_it_can_be_handed_off_again(self):
        self.post()
        self.clock[0] += 3600
        later = TS + HOUR
        self.source = overview(todo(reasons=["有负面", "刷新失败"], checked_at_ms=later))
        shown = summary.apply_resolutions(self.source, self.resolutions.snapshot(), Settings())
        row = shown.projects[0].todos[0]
        self.assertEqual((row.work_state, row.handoff_at_ms), ("pending", None))
        status, body = self.post(reasons=["有负面", "刷新失败"], checked_at_ms=later)
        self.assertEqual((status, body["repeat"], body["handoff_at_ms"]), (200, False, later))

    def test_marking_processing_again_keeps_the_handoff(self):
        """已转交的行多了一个原因、显示回了待处理，监控的人顺手点了「正在处理」：
        记录整条重写，但转交没有被撤回——「已转交」和转交的时刻都还在。"""
        self.post()
        self.clock[0] += 3600
        later = TS + HOUR
        self.source = overview(todo(reasons=["有负面", "刷新失败"], checked_at_ms=later))
        self.assertEqual(self.post("_resolve_action", state="processing",
                                   reasons=["有负面", "刷新失败"], checked_at_ms=later)[0], 200)
        entry = self.store.value["tblA/r"]
        self.assertEqual((entry["state"], entry["handoff"], entry["at"]),
                         ("processing", TS, later))
        self.assertEqual(entry["reasons"], ["有负面", "刷新失败"])
        shown = summary.apply_resolutions(self.source, self.resolutions.snapshot(), Settings())
        row = shown.projects[0].todos[0]
        self.assertEqual((row.work_state, row.handoff_at_ms), ("processing", TS))
        events = [call.args[0][0] for call in self.reports.record_events.call_args_list]
        self.assertEqual([e.get("handoff") for e in events], ["control", None],
                         "留痕里第二条是普通的正在处理，不重复记一次转交")
        status, again = self.post(reasons=["有负面", "刷新失败"], checked_at_ms=later)
        self.assertEqual((status, again["repeat"], again["handoff_at_ms"]), (200, True, TS))

    def test_another_tab_marking_processing_keeps_the_handoff(self):
        """另一个标签页还没同步到转交，在同一行上点了「正在处理」。"""
        self.post()
        self.clock[0] += 5
        self.assertEqual(self.post("_resolve_action", state="processing")[0], 200)
        self.assertEqual(self.store.value["tblA/r"]["handoff"], TS)

    def test_the_handoff_is_not_carried_onto_another_post_or_another_state(self):
        mark = self.resolutions.mark
        mark("tblA", "r", ["有负面"], TS, state="processing", at_ms=TS, post_key="xhs:a",
             handoff=True)
        mark("tblA", "r", ["有负面"], TS, state="processing", at_ms=TS + 1, post_key="xhs:a")
        self.assertEqual(self.store.value["tblA/r"]["handoff"], TS, "没接留痕的那条路也一样")
        mark("tblA", "r", ["有负面"], TS, state="processing", at_ms=TS + 2, post_key="xhs:b")
        self.assertNotIn("handoff", self.store.value["tblA/r"], "换了链接是另一篇帖子")
        mark("tblA", "r", ["有负面"], TS, state="processing", at_ms=TS + 3, post_key="xhs:b",
             handoff=True)
        mark("tblA", "r", ["有负面"], TS, state="resolved", at_ms=TS + 4, post_key="xhs:b")
        mark("tblA", "r", ["有负面"], TS, state="processing", at_ms=TS + 5, post_key="xhs:b")
        self.assertNotIn("handoff", self.store.value["tblA/r"], "验收过的转交不会被带回来")

    def test_journal_failure_does_not_block_the_handoff(self):
        self.reports.record_events.side_effect = RuntimeError("journal unavailable")
        status, body = self.post()
        self.assertEqual(status, 200)
        self.assertIn("留痕待同步", body["warning"])
        self.assertTrue(body["text"])
        self.assertEqual(self.store.value[panel.Resolutions.OUTBOX][0]["handoff"], "control")

    def test_store_failure_reports_nothing_as_handed_off(self):
        with mock.patch.object(self.store, "update_json", side_effect=RuntimeError("unavailable")):
            status, body = self.post()
        self.assertEqual(status, 500)
        self.assertNotIn("text", body)
        self.reports.record_events.assert_not_called()

    def test_it_never_touches_a_business_table(self):
        self.post()
        self.projects._bitable.assert_not_called()
        self.assertEqual(panel.BUSINESS_WRITE_WHITELIST, ("排队刷新",))

    def test_without_a_registry_there_is_nowhere_to_record_it(self):
        self.projects.enabled = False
        self.projects.why_disabled.return_value = "没配 FEISHU_REGISTRY"
        status, body = self.post()
        self.assertEqual(status, 400)
        self.assertIn("FEISHU_REGISTRY", body["error"])

    def test_authentication_and_csrf_come_first(self):
        self.handler.path = "/api/handoff"
        self.handler._handoff_action = mock.Mock(return_value=(200, {}))
        self.handler._authed = lambda: False
        self.assertEqual(self.handler.do_POST()[0], 401)
        self.handler._authed = lambda: True
        self.handler._csrf_ok = lambda: False
        self.assertEqual(self.handler.do_POST()[0], 403)
        self.handler._handoff_action.assert_not_called()
        self.handler._csrf_ok = lambda: True
        self.handler.do_POST()
        self.handler._handoff_action.assert_called_once()

    def test_transition_refuses_a_handoff_that_is_not_processing(self):
        with self.assertRaises(ValueError):
            self.resolutions.transition("tblA", "r", ["有负面"], TS, "resolved", self.reports,
                                        handoff="control")
        self.resolutions.transition("tblA", "r", ["有负面"], TS, "processing", handoff="control")
        self.assertEqual(self.store.value["tblA/r"]["handoff"], self.store.value["tblA/r"]["at"])


def handed(at, post="xhs:a", record="a", **extra):
    return {"type": "status", "at": at, "table_id": "tblA", "record_id": record,
            "state": "processing", "post_key": post, "handoff": "control", **extra}


def marked(state, at, post="xhs:a", record="a", **extra):
    return {"type": "status", "at": at, "table_id": "tblA", "record_id": record,
            "state": state, "post_key": post, **extra}


def seen(at, post="xhs:a", record="a"):
    return {"type": "scan", "at": at, "table_id": "tblA", "record_id": record,
            "post_key": post, "negative_checked": True,
            "hits": [{"id": "c-" + record, "content": "合成评论", "keywords": ["踩雷"]}]}


def report(events, start=START, end=END):
    return d.aggregate(events, start, end, "tblA", "项目甲", as_of_ms=end)


class TestHandoffInTheDailyReport(unittest.TestCase):
    def test_no_handoff_means_no_line_and_all_zero(self):
        r = report([seen(START + 1000), marked("processing", START + 2000),
                    marked("resolved", START + 3000)])
        self.assertEqual(r["handoff"], {"sent": 0, "accepted": 0, "accepted_auto": 0,
                                        "accepted_earlier": 0, "accepted_earlier_auto": 0})
        self.assertNotIn("转交评论区", r["text"], "一条都没有就不写「转交 0 篇」")

    def test_sent_and_accepted_are_counted_per_post(self):
        events = [
            # a：转交 → 有人点了已处理
            seen(START + 1000), handed(START + 2000), marked("resolved", START + 3 * HOUR),
            # b：转交 → 下一轮看不到负面，面板自动收掉
            seen(START + 1000, "xhs:b", "b"), handed(START + 2000, "xhs:b", "b"),
            marked("pending", START + 3 * HOUR, "xhs:b", "b", auto=True),
            # c：转交了，还在等
            seen(START + 1000, "xhs:c", "c"), handed(START + 2000, "xhs:c", "c"),
            # e：转交之后又退回待处理，这次转交不算
            handed(START + 2000, "xhs:e", "e"), marked("pending", START + 2500, "xhs:e", "e"),
            # f：自己标的正在处理，不是转交
            marked("processing", START + 2000, "xhs:f", "f"),
            marked("resolved", START + 3000, "xhs:f", "f"),
            # g：上一期转交，这一期才验收
            handed(START - 2 * HOUR, "xhs:g", "g"), marked("resolved", START + HOUR, "xhs:g", "g"),
            # h：验收之后这一期又扫到负面，不算已验收
            handed(START + 2000, "xhs:h", "h"), marked("resolved", START + 3000, "xhs:h", "h"),
            seen(START + 5 * HOUR, "xhs:h", "h"),
            # 同一篇连着转交两次只算一篇
            handed(START + 4000, "xhs:c", "c"),
        ]
        r = report(events)
        self.assertEqual(r["handoff"], {"sent": 4, "accepted": 2, "accepted_auto": 1,
                                        "accepted_earlier": 1, "accepted_earlier_auto": 0})
        self.assertIn("时段内转交评论区 4 篇，其中 2 篇已验收（1 篇是不再挂着问题、自动收起的，"
                      "没人点「已处理」）；此前转交评论区、时段内验收 1 篇。", r["text"])
        self.assertEqual(r["operations"]["processing"], 6, "转交也是一次「标为正在处理」")

    def test_acceptance_after_the_cutoff_belongs_to_the_next_period(self):
        events = [seen(START + 1000), handed(START + 2000), marked("resolved", END + HOUR)]
        self.assertEqual(report(events)["handoff"]["accepted"], 0)
        later = d.window_for_date("2026-10-29")
        self.assertEqual(report(events, *later)["handoff"],
                         {"sent": 0, "accepted": 0, "accepted_auto": 0, "accepted_earlier": 1,
                          "accepted_earlier_auto": 0})

    def test_undoing_the_acceptance_takes_the_handoff_out_of_the_count(self):
        r = report([handed(START + 2000), marked("resolved", START + 3000),
                    marked("pending", START + 4000)])
        self.assertEqual((r["handoff"]["sent"], r["handoff"]["accepted"]), (0, 0))

    def test_accepting_again_after_a_reopen_is_still_this_handoff(self):
        """没攒负面的表最常见的一条路：转交 → 已处理 → 下一轮负面还在第一页，这一行自动
        复开 → 再点一次已处理。还是这一次转交，验收按最后一次算。"""
        events = [seen(START + 1000), handed(START + 2000), marked("resolved", START + 3000),
                  seen(START + 2 * HOUR)]
        r = report(events)
        self.assertEqual((r["handoff"]["sent"], r["handoff"]["accepted"]), (1, 0))
        r = report(events + [marked("resolved", START + 3 * HOUR)])
        self.assertEqual((r["handoff"]["sent"], r["handoff"]["accepted"]), (1, 1))
        self.assertIn("时段内转交评论区 1 篇，其中 1 篇已验收。", r["text"])

    def test_one_post_registered_on_two_rows_counts_once(self):
        """同一篇帖子在表里登记了两行：两行都转交、都点了已处理，算一篇。"""
        events = [seen(START + 1000, "xhs:p", "r1"), seen(START + 1000, "xhs:p", "r2"),
                  handed(START + 2000, "xhs:p", "r1"), handed(START + 2100, "xhs:p", "r2"),
                  marked("resolved", START + 3 * HOUR, "xhs:p", "r1")]
        r = report(events)
        self.assertEqual((r["handoff"]["sent"], r["handoff"]["accepted"]), (1, 1))
        r = report(events + [marked("resolved", START + 3 * HOUR + 5000, "xhs:p", "r2")])
        self.assertEqual((r["handoff"]["sent"], r["handoff"]["accepted"]), (1, 1))

    def test_a_plain_processing_mark_does_not_erase_the_handoff(self):
        """转交之后同一篇再来一条不带 handoff 的「正在处理」（多了个原因后重点了一下、
        另一个标签页点的、同帖另一行别人标的）：还是这次转交，只是回到没验收。"""
        events = [seen(START + 1000), handed(START + 2000), marked("processing", START + 2500)]
        r = report(events)
        self.assertEqual((r["handoff"]["sent"], r["handoff"]["accepted"]), (1, 0))
        r = report(events + [marked("resolved", START + 3 * HOUR)])
        self.assertEqual((r["handoff"]["sent"], r["handoff"]["accepted"]), (1, 1))
        # 验收之后又标回正在处理：这次转交还在，回到没验收；面板再自动收掉才又算验收。
        again = events + [marked("resolved", START + HOUR), marked("processing", START + 2 * HOUR)]
        r = report(again)
        self.assertEqual((r["handoff"]["sent"], r["handoff"]["accepted"]), (1, 0))
        r = report(again + [marked("pending", START + 3 * HOUR, auto=True)])
        self.assertEqual((r["handoff"]["accepted"], r["handoff"]["accepted_auto"]), (1, 1))

    def test_an_automatic_close_after_a_person_accepted_changes_nothing(self):
        """同帖两行：一行有人点了已处理，另一行的「正在处理」后来被面板自动收掉——
        验收还是人点的那一次，不改记成自动收起。"""
        r = report([handed(START + 2000, "xhs:p", "r1"), marked("processing", START + 2100, "xhs:p", "r2"),
                    marked("resolved", START + HOUR, "xhs:p", "r1"),
                    marked("pending", START + 2 * HOUR, "xhs:p", "r2", auto=True)])
        self.assertEqual(r["handoff"], {"sent": 1, "accepted": 1, "accepted_auto": 0,
                                        "accepted_earlier": 0, "accepted_earlier_auto": 0})

    def test_a_handoff_settled_in_an_earlier_period_is_closed(self):
        """验收落在更早周期的转交已经结清：这篇帖子以后再出负面、监控的人自己处理掉，
        不能每次都写成「此前转交评论区、时段内验收」。再转交一次才重新算。"""
        old = [handed(START - 5 * HOUR), marked("resolved", START - 4 * HOUR)]
        for later in ([marked("resolved", START + HOUR)],
                      [marked("processing", START + HOUR), marked("resolved", START + 2 * HOUR)],
                      [marked("processing", START + HOUR),
                       marked("pending", START + 2 * HOUR, auto=True)]):
            with self.subTest(later=[e["state"] for e in later]):
                r = report(old + [seen(START + 1000)] + later)
                self.assertEqual(set(r["handoff"].values()), {0})
                self.assertNotIn("转交评论区", r["text"])
        r = report(old + [handed(START + HOUR), marked("resolved", START + 2 * HOUR)])
        self.assertEqual((r["handoff"]["sent"], r["handoff"]["accepted"],
                          r["handoff"]["accepted_earlier"]), (1, 1, 0))

    def test_an_acceptance_reopened_before_its_period_closed_leaves_the_handoff_open(self):
        """13:00 转交、14:00 点已处理、15:00 又扫到负面、16:00 结算、17:00 再点已处理：
        第一期报的是没验收，这次转交还开着，17:00 那次验收报在第二期——不能因为 14:00
        那次早于第二期的起点就当它结清了，两期都数不到。验收之后同一期里又标回「正在
        处理」的一样。再点得晚，落在哪一期报在哪一期；报过一次之后各期不再报。"""
        for reopened in (seen(END - HOUR), marked("processing", END - HOUR)):
            with self.subTest(reopened=reopened["type"]):
                events = [handed(END - 3 * HOUR), marked("resolved", END - 2 * HOUR), reopened]
                again = events + [marked("resolved", END + HOUR)]
                first = report(again)["handoff"]
                self.assertEqual((first["sent"], first["accepted"]), (1, 0))
                second = report(again, *NEXT)
                self.assertEqual(second["handoff"], {
                    "sent": 0, "accepted": 0, "accepted_auto": 0,
                    "accepted_earlier": 1, "accepted_earlier_auto": 0})
                self.assertIn("此前转交评论区、时段内验收 1 篇。", second["text"])
                self.assertEqual(set(report(again, *THIRD)["handoff"].values()), {0})
                late = events + [marked("resolved", THIRD[0] + HOUR)]
                self.assertEqual(report(late, *NEXT)["handoff"]["accepted_earlier"], 0)
                self.assertEqual(report(late, *THIRD)["handoff"]["accepted_earlier"], 1)

    def test_a_negative_after_the_close_does_not_reopen_a_settled_handoff(self):
        """验收之后到那一期结算都没再扫到负面：那一期已经报了已验收，结清。下一期（哪怕
        正好 16:00）又扫到负面、监控的人自己点掉，不算到这次转交头上。"""
        for again in (END, END + HOUR):
            with self.subTest(after_the_close_ms=again - END):
                events = [handed(END - 3 * HOUR), marked("resolved", END - 2 * HOUR),
                          seen(again), marked("resolved", again + HOUR)]
                first = report(events)["handoff"]
                self.assertEqual((first["sent"], first["accepted"]), (1, 1))
                second = report(events, *NEXT)
                self.assertEqual(set(second["handoff"].values()), {0})
                self.assertNotIn("转交评论区", second["text"])

    def test_a_first_acceptance_two_periods_later_still_counts(self):
        """转交之后隔了一整期才第一次验收（中间那一期还扫到过负面）：照旧报在验收那一期。"""
        events = [seen(START + 1000), handed(START + 2000), seen(END + HOUR),
                  marked("resolved", THIRD[0] + HOUR)]
        first = report(events)["handoff"]
        self.assertEqual((first["sent"], first["accepted"]), (1, 0))
        self.assertEqual(set(report(events, *NEXT)["handoff"].values()), {0})
        self.assertEqual(report(events, *THIRD)["handoff"], {
            "sent": 0, "accepted": 0, "accepted_auto": 0,
            "accepted_earlier": 1, "accepted_earlier_auto": 0})

    def test_an_automatic_close_is_not_passed_off_as_a_persons_acceptance(self):
        """自动收起不一定是负面被压下去了：没勾巡查、临时查出负面的行，转交之后超过
        24 小时没再查，会自己从待办里消失、「正在处理」被面板收掉——没人处理也没人
        看过。汇报里要单说，不能和人点的验收混成一个数。"""
        r = report([handed(START - 2 * HOUR), marked("pending", START + HOUR, auto=True)])
        self.assertEqual(r["handoff"], {"sent": 0, "accepted": 0, "accepted_auto": 0,
                                        "accepted_earlier": 1, "accepted_earlier_auto": 1})
        self.assertIn("此前转交评论区、时段内验收 1 篇（1 篇是不再挂着问题、自动收起的，"
                      "没人点「已处理」）。", r["text"])
        r = report([handed(START + 1000), marked("pending", START + HOUR, auto=True),
                    handed(START + 1000, "xhs:b", "b"), marked("resolved", START + HOUR, "xhs:b", "b")])
        self.assertIn("时段内转交评论区 2 篇，其中 2 篇已验收（1 篇是不再挂着问题、自动收起的，"
                      "没人点「已处理」）。", r["text"])

    def test_a_shortlink_alias_is_recognised_as_the_same_post(self):
        scan = {**seen(START + 1000), "post_alias": "xhs:url:abc"}
        r = report([scan, handed(START + 2000, "xhs:url:abc"), marked("resolved", START + 3000)])
        self.assertEqual((r["handoff"]["sent"], r["handoff"]["accepted"]), (1, 1))

    def test_the_copied_report_carries_the_line(self):
        events = [{"type": "coverage", "at": START - 86_400_000, "table_id": "tblA"},
                  {"type": "run_start", "at": START + 1, "table_id": "tblA", "run_id": "n",
                   "mode": "queue"},
                  {"type": "run_end", "at": START + 2, "table_id": "tblA", "run_id": "n",
                   "mode": "queue"},
                  seen(START + 1000), handed(START + 2000), marked("resolved", START + 3000)]
        shown = d.present_report(report(events), None, END + 1)
        self.assertEqual(shown["display_mode"], "journal")
        self.assertIn("时段内转交评论区 1 篇，其中 1 篇已验收。", shown["text"].split("\n"))
        quiet = d.present_report(report(events[:4]), None, END + 1)
        self.assertNotIn("转交评论区", quiet["text"])

    def test_the_live_period_report_carries_the_line_too(self):
        """当期（按现有表快照出的那一种汇报）也带这一句，数来自留痕。"""
        snapshot = {"available": True, "monitoring_posts": 10, "window_checked_posts": 5,
                    "as_of_ms": START + 5 * HOUR, "window_negative_posts": 0,
                    "window_negative_comments": 0, "negative_posts": 0, "negative_comments": 0,
                    "window_post_states": dict.fromkeys(d.STATES, 0),
                    "post_states": dict.fromkeys(d.STATES, 0)}
        events = [seen(START + 1000), handed(START + 2000),
                  handed(START - HOUR, "xhs:g", "g"), marked("resolved", START + HOUR, "xhs:g", "g")]
        live = d.aggregate(events, START, END, "tblA", "项目甲", as_of_ms=START + 5 * HOUR)
        shown = d.present_report(live, snapshot, START + 5 * HOUR)
        self.assertEqual(shown["display_mode"], "snapshot")
        self.assertEqual(shown["text"].split("\n")[-1],
                         "时段内转交评论区 1 篇，其中 0 篇已验收；此前转交评论区、时段内验收 1 篇。")


class TestHandoffReachesTheReport(HandoffCase):
    """从点按钮到日报：面板写进「巡检留痕」（假的表）的那条事件，日报读回来数得出来。"""

    def setUp(self):
        super().setUp()
        self.table = JournalTable()
        self.journal = d.Journal(FakeWorkspace(), lambda *_: self.table, "base",
                                 log=lambda _: None, wall=lambda: self.clock[0])
        self.journal.append([{"type": "coverage", "at": START - 86_400_000, "table_id": "tblA"},
                             {**seen(START + 1000, "xhs:65a1b2c3d4e5f60718293a4b", "r")}])
        self.reports = panel.DailyReports(self.projects, journal=self.journal,
                                          wall=lambda: self.clock[0])
        self.reports.resolutions = self.resolutions
        self.resolutions.journaling = True
        self.deps.reports = self.reports

    def today(self):
        self.clock[0] += 1                  # 日报只数「此刻之前」的事件
        return self.reports.get(self.source, date="2026-10-28")["reports"][0]

    def test_handoff_then_acceptance_shows_up_in_todays_report(self):
        self.assertEqual(self.post()[0], 200)
        stored = [json.loads(row["fields"][d.COL_DATA]) for row in self.table.rows
                  if row["fields"][d.COL_KIND] == "status"]
        self.assertEqual([e["handoff"] for batch in stored for e in batch], ["control"])
        shown = self.today()
        self.assertEqual((shown["handoff"]["sent"], shown["handoff"]["accepted"]), (1, 0))
        self.assertIn("时段内转交评论区 1 篇，其中 0 篇已验收。", shown["text"])
        self.clock[0] += 1800
        self.assertEqual(self.post("_resolve_action", state="resolved")[0], 200)
        shown = self.today()
        self.assertEqual((shown["handoff"]["sent"], shown["handoff"]["accepted"]), (1, 1))
        self.assertIn("时段内转交评论区 1 篇，其中 1 篇已验收。", shown["text"])
        self.assertNotIn("用了两天就踩雷", json.dumps(shown, ensure_ascii=False))

    def test_a_problem_that_disappears_counts_as_accepted_automatically(self):
        """没攒负面的表：控评压下去之后下一轮查不到负面，这一行自己消失、
        「正在处理」被面板收掉——日报把它算成已验收（自动）。"""
        self.post()
        self.clock[0] += 1800
        self.assertEqual(self.resolutions.reconcile(overview()), 1)
        shown = self.today()
        self.assertEqual(shown["handoff"], {"sent": 1, "accepted": 1, "accepted_auto": 1,
                                            "accepted_earlier": 0, "accepted_earlier_auto": 0})
        self.assertIn("时段内转交评论区 1 篇，其中 1 篇已验收（1 篇是不再挂着问题、自动收起的，"
                      "没人点「已处理」）。", shown["text"])

    def test_accepting_twice_around_a_reopen_keeps_the_handoff_in_the_report(self):
        """转交 → 已处理 → 下一轮巡查负面还在（这一行自动复开）→ 再点一次已处理。"""
        self.post()
        self.clock[0] += 1800
        self.assertEqual(self.post("_resolve_action", state="resolved")[0], 200)
        self.clock[0] += 1800
        later = int(self.clock[0] * 1000)
        self.journal.append([seen(later, "xhs:65a1b2c3d4e5f60718293a4b", "r")])
        self.source = overview(todo(checked_at_ms=later))
        shown = self.today()
        self.assertEqual((shown["handoff"]["sent"], shown["handoff"]["accepted"]), (1, 0))
        self.clock[0] += 600
        self.assertEqual(self.post("_resolve_action", state="resolved", checked_at_ms=later)[0], 200)
        shown = self.today()
        self.assertEqual((shown["handoff"]["sent"], shown["handoff"]["accepted"]), (1, 1))
        self.assertIn("时段内转交评论区 1 篇，其中 1 篇已验收。", shown["text"])

    def test_the_next_period_reads_back_the_scan_that_reopened_the_acceptance(self):
        """复开验收的那次扫描留痕在上一期。看下一期的日报时要把那一期的扫描读回来，
        不然 17:00 那次验收照样数不到；这一期没人动过这篇帖子时不多读。"""
        post = "xhs:65a1b2c3d4e5f60718293a4b"
        self.journal.append([handed(END - 3 * HOUR, post, "r"),
                             marked("resolved", END - 2 * HOUR, post, "r"),
                             seen(END - HOUR, post, "r")])
        self.clock[0] = (END + 2 * HOUR) / 1000

        def next_period():
            self.table.searches.clear()
            self.clock[0] += 120                # 过了日报那 60 秒的缓存
            shown = self.reports.get(self.source, date="2026-10-29")["reports"][0]
            scans = {"field_name": d.COL_KIND, "operator": "is", "value": ["scan"]}
            return shown, sum(scans in spec["conditions"] for spec in self.table.searches)

        shown, scan_reads = next_period()
        self.assertEqual((shown["handoff"]["accepted_earlier"], scan_reads), (0, 1))
        self.journal.append([marked("resolved", END + HOUR, post, "r")])
        shown, scan_reads = next_period()
        self.assertEqual((shown["handoff"]["accepted_earlier"], scan_reads), (1, 2))
        self.assertIn("此前转交评论区、时段内验收 1 篇。", shown["text"])

    def test_a_post_handed_off_again_first_thing_reads_nothing_back(self):
        """老问题帖最常见的走法：上一期转交、验收过（验收之后还又扫到过负面），这一期第一条
        状态就是重新转交。旧转交被新转交整个替换，上一期的扫描读不读结果一样：不多读，
        数和把上一期的扫描也摆出来算的相同。新转交之后再验收也一样。"""
        post = "xhs:65a1b2c3d4e5f60718293a4b"
        events = [handed(END - 3 * HOUR, post, "r"), marked("resolved", END - 2 * HOUR, post, "r"),
                  seen(END - HOUR, post, "r"), handed(END + HOUR, post, "r")]
        self.journal.append(events)
        self.clock[0] = (END + 3 * HOUR) / 1000
        scans = {"field_name": d.COL_KIND, "operator": "is", "value": ["scan"]}
        for accepted, more in ((0, []), (1, [marked("resolved", END + 2 * HOUR, post, "r")])):
            with self.subTest(accepted=accepted):
                self.journal.append(more)
                events += more
                self.table.searches.clear()
                self.clock[0] += 120                # 过了日报那 60 秒的缓存
                shown = self.reports.get(self.source, date="2026-10-29")["reports"][0]
                self.assertEqual(sum(scans in spec["conditions"] for spec in self.table.searches),
                                 1, "只读本期的扫描")
                self.assertEqual(shown["handoff"], report(events, *NEXT)["handoff"])
                self.assertEqual(shown["handoff"], {
                    "sent": 1, "accepted": accepted, "accepted_auto": 0,
                    "accepted_earlier": 0, "accepted_earlier_auto": 0})

    def test_a_new_reason_then_processing_again_keeps_the_mark_and_the_count(self):
        """转交 → 下一轮这一行多了一个原因（显示回待处理）→ 点「正在处理」→ 已处理：
        行上的「已转交」和日报里的这次转交从头到尾都在。"""
        self.post()
        self.clock[0] += 1800
        later = int(self.clock[0] * 1000)
        more = {"reasons": ["有负面", "刷新失败"], "checked_at_ms": later}
        self.source = overview(todo(**more))
        self.assertEqual(self.post("_resolve_action", state="processing", **more)[0], 200)
        row = summary.apply_resolutions(self.source, self.resolutions.snapshot(),
                                        Settings()).projects[0].todos[0]
        self.assertEqual((row.work_state, row.handoff_at_ms), ("processing", TS))
        self.assertIn(panel_view._HANDOFF_CHIP,
                      panel_view._todo_row(row, 8, False, main=True, resolvable=True))
        shown = self.today()
        self.assertEqual((shown["handoff"]["sent"], shown["handoff"]["accepted"]), (1, 0))
        self.clock[0] += 1800
        self.assertEqual(self.post("_resolve_action", state="resolved", **more)[0], 200)
        shown = self.today()
        self.assertEqual((shown["handoff"]["sent"], shown["handoff"]["accepted"]), (1, 1))


class TestHandoffInThePage(unittest.TestCase):
    def test_the_drawer_has_the_section_between_the_actions_and_the_diagnosis(self):
        drawer = panel_view._DRAWER
        order = [drawer.index(mark) for mark in (
            "id=drawerActs", "id=drawerError", "id=drawerHandoff hidden", "id=handoffWant",
            "id=handoffCause", "id=handoffBtn", "id=handoffNote", "id=handoffText",
            "id=handoffCopy hidden", "id=drawerBody")]
        self.assertEqual(order, sorted(order))
        block = drawer[drawer.index("id=drawerHandoff"):drawer.index("<h4>诊断信息</h4>")]
        import re
        self.assertEqual(set(re.findall(r"<option value=(\w+)>", block)),
                         set(handoff.WANTS) | set(handoff.CAUSES),
                         "页面上的选项和服务端认的代号是同一套")
        self.assertIn("readonly hidden", block, "转交单拼出来之前不占地方")

    def test_a_handed_off_row_says_so_and_keeps_the_time(self):
        row = todo(work_state="processing", handoff_at_ms=TS)
        markup = panel_view._todo_row(row, 8, False, main=True, resolvable=True)
        self.assertIn(f"data-handoff={TS}", markup)
        self.assertIn(panel_view._HANDOFF_CHIP, markup)
        self.assertEqual(markup.count("已转交"), 2, "标记一次 + 它的 title 一次")
        for plain in (todo(work_state="processing"), todo(),
                      todo(work_state="pending", handoff_at_ms=TS)):
            markup = panel_view._todo_row(plain, 8, False, main=True, resolvable=True)
            self.assertNotIn("data-handoff", markup)
            self.assertNotIn("已转交", markup)

    def test_the_script_posts_to_the_handoff_route_and_never_to_a_messenger(self):
        script = panel_view._SCRIPT
        self.assertIn('fetch("/api/handoff", {method: "POST"', script)
        self.assertIn('"X-Panel-Token": token', script[script.index('fetch("/api/handoff"'):][:200])
        self.assertIn("这类表的验收需要人看", script)
        self.assertIn("面板不发消息", script)
        self.assertEqual(script.count(panel_view._HANDOFF_CHIP.replace("'", '"')), 1,
                         "脚本里的标记和服务端画的是同一段")
        self.assertNotIn("open.feishu.cn", script)
        self.assertIn('" · 转交评论区：本期转交 "', script, "统计说明里也列出来")

    def test_the_page_tells_the_script_which_tables_accumulate_negatives(self):
        projects = [summary.ProjectSnapshot(label="攒着的", app_token="b", table_id="tblKeep",
                                            negatives_accumulate=True),
                    summary.ProjectSnapshot(label="普通的", app_token="b", table_id="tblPlain")]
        markup = panel_view._workbench(projects, resolvable=True)
        self.assertIn("data-accumulating='[&quot;tblKeep&quot;]'", markup)
        self.assertTrue(panel._project_json(projects[0])["negatives_accumulate"])
        self.assertFalse(panel._project_json(projects[1])["negatives_accumulate"])

    def test_collect_marks_tables_whose_negatives_accumulate(self):
        settings, keeping = Settings(), Settings()
        keeping.latest_comments_over = 0
        tables = [("攒着的", FakeTable(healthy_meta(settings), [], table_id="tblKeep")),
                  ("普通的", FakeTable(healthy_meta(settings), [], table_id="tblPlain"))]
        found = panel.collect(tables, settings, {}, now=NOW,
                              settings_for=lambda t: keeping if t == "tblKeep" else settings)
        self.assertEqual([p.negatives_accumulate for p in found.projects], [True, False])


@unittest.skipUnless(shutil.which("node"), "浏览器脚本行为检查需要 Node")
class TestHandoffSectionInTheDrawer(unittest.TestCase):
    """执行抽屉里那一节的实际渲染函数：什么行露出来、对攒负面的表怎么说。"""

    def render(self, *, reasons=("有负面",), state="pending", handoff="", table="tblPlain",
               resolvable="true", text="", solo=False):
        script = panel_view._SCRIPT
        start = script.index("  function fillHandoff(tr){")
        function = script[start:script.index("  var handoffBtn = document.getElementById", start)]
        row = {"reasons": json.dumps(list(reasons), ensure_ascii=False), "workState": state,
               "handoff": handoff, "tbl": table, "rec": "r"}
        program = """
var nodes = {};
var document = {getElementById:function(id){ return nodes[id] || (nodes[id] = {textContent:'', value:'', hidden:false}); }};
var workbench = {dataset:{resolvable:RESOLVABLE}};
var accumulating = {tblKeep:true}, handoffTexts = TEXTS;
function chinaTime(){ return '10/28 14:00'; }
FUNCTION
fillHandoff({dataset:ROW, querySelector:function(selector){
  return SOLO && selector === ".todoPick.solo" ? {} : null; }});
process.stdout.write(JSON.stringify(nodes));
""".replace("RESOLVABLE", json.dumps(resolvable)).replace("SOLO", json.dumps(solo)).replace(
            "TEXTS", json.dumps({f"{table}/r": text} if text else {}, ensure_ascii=False)).replace(
            "ROW", json.dumps(row, ensure_ascii=False)).replace("FUNCTION", function)
        result = subprocess.run([shutil.which("node"), "-e", program], capture_output=True,
                                text=True, check=True)
        return json.loads(result.stdout)

    def test_only_negative_rows_get_the_section(self):
        self.assertFalse(self.render()["drawerHandoff"]["hidden"])
        self.assertTrue(self.render(reasons=("风控中",))["drawerHandoff"]["hidden"])
        self.assertTrue(self.render(resolvable="false")["drawerHandoff"]["hidden"],
                        "处理状态没地方存的面板上不摆这个按钮")

    def test_before_and_after_the_handoff(self):
        before = self.render()
        self.assertEqual(before["handoffBtn"]["textContent"], "转交评论区")
        self.assertIn("面板不发消息", before["handoffNote"]["textContent"])
        self.assertTrue(before["handoffText"]["hidden"])
        self.assertTrue(before["handoffCopy"]["hidden"])
        after = self.render(state="processing", handoff="1793167200000", text="【转交评论区】项目甲")
        self.assertEqual(after["handoffBtn"]["textContent"], "重拼转交单")
        self.assertIn("已于 10/28 14:00 转交评论区", after["handoffNote"]["textContent"])
        self.assertIn("处理好了点「已处理」", after["handoffNote"]["textContent"])
        self.assertEqual(after["handoffText"]["value"], "【转交评论区】项目甲")
        self.assertFalse(after["handoffCopy"]["hidden"])

    def test_tables_that_accumulate_negatives_need_a_person_to_accept(self):
        for state, mark in (("pending", ""), ("processing", "1793167200000")):
            keeping = self.render(table="tblKeep", state=state, handoff=mark)
            self.assertIn("这类表的验收需要人看", keeping["handoffNote"]["textContent"])
            self.assertNotIn("这一行会自己收起", keeping["handoffNote"]["textContent"],
                             "不能前半句说会自己收起、后半句说不会")
            plain = self.render(state=state, handoff=mark)
            self.assertNotIn("需要人看", plain["handoffNote"]["textContent"])
        self.assertIn("已于 10/28 14:00 转交评论区。这张表的负面评论是攒着的",
                      keeping["handoffNote"]["textContent"])

    def test_rows_the_machine_never_rechecks_are_not_told_to_wait_for_the_next_round(self):
        """老帖（不自动查）和没勾巡查的行没有「下一轮巡查」：说明换一句。"""
        for state, mark in (("pending", ""), ("processing", "1793167200000")):
            note = self.render(state=state, handoff=mark, solo=True)["handoffNote"]["textContent"]
            self.assertIn("这一行机器不会自动再查", note)
            self.assertIn("单独勾「排队刷新」查一次", note)
            self.assertNotIn("下一轮巡查", note)
            self.assertNotIn("这一行会自己收起", note)
        self.assertIn("已于 10/28 14:00 转交评论区。这一行机器不会自动再查", note)
        both = self.render(table="tblKeep", solo=True)["handoffNote"]["textContent"]
        self.assertIn("这类表的验收需要人看", both)
        self.assertNotIn("排队刷新", both, "攒负面的表本来就要人去评论区看，不用再查一次")
        self.assertIn("下一轮巡查后回来验收",
                      self.render(state="processing", handoff="1793167200000")["handoffNote"]["textContent"])

    def test_a_handed_off_row_keeps_the_note_after_the_negative_is_gone(self):
        """负面消了、还挂着别的问题的行：留着「已于……转交」，但不再给转交按钮。"""
        left = self.render(reasons=("疑似限流",), state="processing", handoff="1793167200000")
        self.assertFalse(left["drawerHandoff"]["hidden"])
        self.assertTrue(left["handoffBtn"]["hidden"])
        stale = self.render(reasons=("疑似限流",), state="pending", handoff="1793167200000")
        self.assertTrue(stale["drawerHandoff"]["hidden"], "退回待处理的行不算转交着")


if __name__ == "__main__":
    unittest.main()
