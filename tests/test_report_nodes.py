"""「复制汇报」里每个项目的「7 天内要到的节点」那一行（飞轮更新第 8 步；搭法照 tests/test_report_fallback.py）。

全是编的：项目 DEMO（两张表 DEMO_phase1、DEMO_phase2）、DEMO2，节点「阶段汇报」「交付」这种。此刻 = 北京时间 2026-12-11 14:40。

钉的几件事：
* 行在这个项目汇报正文的最后（浏览器拼「注意点」接在所有正文后面，这一行自然在注意点前面）；
* 同一个代号几张表只出一次，在第一份有正文的汇报后面；
* 表没接、在读、读挂了、没建、被删了、缺列、7 天内没有节点、旧日子的汇报都不出；当前这一期和刚结算的那一期出；
* 「部分处理状态留痕待同步」那句预警仍在最前；
* 不给 notes（AI 草稿那些调用方）和以前一字不差；拼的时候出错一行不加、汇报照旧；
* /api/daily-report 拿 Feed 内存里那一份（notes_view），不读飞书。
"""

import json
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

from xhsearch import daily_report, manual_numbers, panel, project_notes, summary
from xhsearch.config import Settings

from tests.test_panel import GOOD_PASSWORD
from tests.test_report_fallback import business_record

TZ = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 11, 14, 40, tzinfo=TZ)
NODE_LINE = "7 天内要到的节点：12-14 阶段汇报；12-16 交付"
WARN = "部分处理状态留痕待同步，本报可能不完整。"


def snap(label, table_id):
    records = [business_record(1, negative=True, digest="1. [命中「贵」] 示例评论"), business_record(2)]
    for record in records:                                     # 发布、检查时间挪到这一期里
        f = Settings().fields
        record["fields"][f.publish_time] = int(NOW.timestamp() * 1000) - 12 * 3_600_000
        record["fields"][f.last_updated] = int(NOW.timestamp() * 1000) - 2 * 3_600_000
    return summary.build_snapshot(label=label, app_token="baseA", table_id=table_id, records=records,
                                  settings=Settings(), now=NOW, max_todos=1)


def overview(*tables):
    tables = tables or (("DEMO_phase1", "tblD1"), ("DEMO_phase2", "tblD2"), ("DEMO2", "tblE"))
    return summary.Overview(projects=[snap(label, tid) for label, tid in tables], generated_at=NOW)


def note_row(n, day, code="DEMO", kind="节点", text="阶段汇报", target=""):
    return {"record_id": f"rec{n}", "日期": day, "项目代号": code, "类别": kind, "内容": text,
            "目标": target, "链接": ""}


def rows():
    """DEMO：12-14 阶段汇报、12-16 交付（7 天内），12-25 结案汇报（太远）、12-01 过了的；DEMO2 一个节点都没有，只有指标。"""
    return (note_row(1, "2026-12-16", text="交付"), note_row(2, "2026-12-14"),
            note_row(3, "2026-12-25", text="结案汇报"), note_row(4, "2026-12-01", text="过了的"),
            note_row(5, "2026-12-15", code="DEMO2", kind="指标", text="爆贴", target="10"))


def notes(state="ready", missing=(), the_rows=None):
    found = rows() if the_rows is None else the_rows
    return manual_numbers.NotesSnapshot(state=state, rows=found if state == "ready" and not missing else (),
                                        read_at=1.0, row_count=len(found), missing=tuple(missing))


def journal_for(*table_ids):
    """有覆盖记录、有一次扫描的巡检留痕（每个窗口都有），旧日子的汇报也有正文可看。"""
    def read_window(start, end):
        out = []
        for tid in table_ids:
            out += [{"type": "coverage", "at": start - 1000, "table_id": tid},
                    {"type": "scan", "at": start + 1000, "table_id": tid, "record_id": f"old{tid}",
                     "post_key": f"xhs:old{tid}", "negative_checked": True, "hits": [{"id": "a"}]}]
        return out
    return read_window


class ReportCase(unittest.TestCase):
    def setUp(self):
        self.journal = mock.Mock()
        self.journal.read_window.side_effect = journal_for("tblD1", "tblD2", "tblE")
        self.clock = [NOW.timestamp()]
        self.reports = panel.DailyReports(SimpleNamespace(settings=Settings()), journal=self.journal,
                                          wall=lambda: self.clock[0])

    def texts(self, the_notes=None, **kw):
        return {r["label"]: r["text"] for r in self.reports.get(overview(), notes=the_notes, **kw)["reports"]}


class TestTheLine(ReportCase):
    def test_the_line_ends_the_project_text(self):
        found = self.texts(notes())
        self.assertTrue(found["DEMO_phase1"].endswith("\n" + NODE_LINE), found["DEMO_phase1"][-120:])
        self.assertEqual(found["DEMO_phase1"].count("7 天内要到的节点"), 1)
        self.assertTrue(found["DEMO_phase1"].startswith("DEMO_phase1｜"), "抬头照旧在最前")
        for bad in ("结案汇报", "过了的", "目标", "10"):
            self.assertNotIn(bad, found["DEMO_phase1"].split("\n")[-1])

    def test_one_code_with_several_tables_gets_it_once(self):
        found = self.texts(notes())
        self.assertNotIn("7 天内要到的节点", found["DEMO_phase2"], "同一个代号只在第一份后面出")
        self.assertNotIn("7 天内要到的节点", found["DEMO2"], "DEMO2 7 天内没有节点：整行不出")

    def test_a_single_project_still_gets_it(self):
        found = self.texts(notes(), table_id="tblD2")
        self.assertTrue(found["DEMO_phase2"].endswith("\n" + NODE_LINE), "只看第二期这一张也有")

    def test_the_first_table_without_text_passes_it_to_the_next(self):
        reports = [{"label": "DEMO_phase1", "text": ""}, {"label": "DEMO_phase2", "text": "DEMO_phase2｜正文"},
                   {"label": "DEMO2", "text": "DEMO2｜正文"}]
        panel.DailyReports._near_nodes(reports, overview(), notes(), NOW.date())
        self.assertEqual([r["text"] for r in reports], ["", "DEMO_phase2｜正文\n" + NODE_LINE, "DEMO2｜正文"])

    def test_the_warning_prefix_stays_first(self):
        self.reports.warning = "x"
        text = self.texts(notes())["DEMO_phase1"]
        self.assertTrue(text.startswith(WARN + "DEMO_phase1｜"), text[:60])
        self.assertTrue(text.endswith("\n" + NODE_LINE))

    def test_without_notes_the_report_is_as_before(self):
        before = self.texts()
        self.assertNotIn("7 天内要到的节点", "".join(before.values()))
        after = self.texts(notes())
        self.assertEqual(after["DEMO_phase1"], before["DEMO_phase1"] + "\n" + NODE_LINE)
        self.assertEqual({k: v for k, v in after.items() if k != "DEMO_phase1"},
                         {k: v for k, v in before.items() if k != "DEMO_phase1"})

    def test_the_payload_has_no_other_change(self):
        plain = self.reports.get(overview())
        with_notes = self.reports.get(overview(), notes=notes())
        for shown in with_notes["reports"]:
            shown["text"] = shown["text"].replace("\n" + NODE_LINE, "")
        self.assertEqual(json.dumps(with_notes, ensure_ascii=False, sort_keys=True),
                         json.dumps(plain, ensure_ascii=False, sort_keys=True))


class TestWhenItStaysOut(ReportCase):
    def assertNoLine(self, the_notes, msg=None, **kw):
        found = self.texts(the_notes, **kw)
        self.assertTrue(any(found.values()), "汇报本身有正文")
        self.assertNotIn("7 天内要到的节点", "".join(found.values()), msg)

    def test_not_wired_reading_failed_not_built_deleted(self):
        self.assertNoLine(None, "没接登记表")
        for state in ("loading", "error", "missing", "broken", "deleted"):
            with self.subTest(state=state):
                self.assertNoLine(notes(state=state), state)

    def test_a_missing_column(self):
        self.assertNoLine(notes(missing=(project_notes.COL_KIND,)))

    def test_no_node_within_seven_days(self):
        self.assertNoLine(notes(the_rows=(note_row(1, "2026-12-19"), note_row(2, "2026-12-10"))))
        self.assertNoLine(notes(the_rows=()))

    def test_unreadable_rows_are_skipped_not_fatal(self):
        found = self.texts(notes(the_rows=(*rows(), note_row(9, "明天"), note_row(10, "2026-12-13", code="ZZZ"))))
        self.assertTrue(found["DEMO_phase1"].endswith("\n" + NODE_LINE), "读不懂的行不用，读得懂的照常")

    def test_an_old_report_does_not_get_it(self):
        older = self.texts(notes(), date="2026-12-09")
        self.assertIn("已记录扫描", older["DEMO_phase1"], "往期汇报有正文")
        self.assertNotIn("7 天内要到的节点", "".join(older.values()), "「7 天内」对不上那天")

    def test_the_just_settled_period_still_gets_it(self):
        settled = self.texts(notes(), date="2026-12-10")
        self.assertTrue(settled["DEMO_phase1"].endswith("\n" + NODE_LINE))
        self.clock[0] = datetime(2026, 12, 11, 16, 58, tzinfo=TZ).timestamp()
        self.assertNotIn("7 天内要到的节点", "".join(self.texts(notes(), date="2026-12-10").values()),
                         "16 点以后它就不是刚结算的那一期了")
        self.assertTrue(self.texts(notes(), date="2026-12-11")["DEMO_phase1"].endswith("\n" + NODE_LINE))

    def test_a_crash_adds_nothing_and_logs_only_the_class(self):
        with mock.patch.object(panel.project_notes, "near_nodes_line",
                               side_effect=[NODE_LINE, KeyError("secret 交付")]), \
                mock.patch("builtins.print") as printed:
            found = self.texts(notes(), table_id="")
        self.assertNotIn("7 天内要到的节点", "".join(found.values()), "拼到一半出错：一行都不加")
        logged = " ".join(str(c) for c in printed.call_args_list)
        self.assertIn("KeyError", logged)
        self.assertNotIn("secret", logged)
        self.assertNotIn("交付", logged)


# ---------------------------------------------------------------- /api/daily-report

class NotesFeed:
    """只有 view()、notes_view() 的假 Feed：notes_view 记一笔被调了几次，从不读飞书。"""

    def __init__(self, the_notes):
        self.the_notes = the_notes
        self.calls = 0

    def view(self):
        return manual_numbers.Snapshot(state="missing")

    def notes_view(self):
        self.calls += 1
        return self.the_notes


class TestRoute(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        quiet = mock.patch.object(panel.PanelHandler, "log_message", lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)
        cls.cache = panel.Cache(lambda: overview(), ttl=999)
        cls.cache.refresh()
        journal = mock.Mock()
        journal.read_window.side_effect = journal_for("tblD1", "tblD2", "tblE")
        cls.reports = panel.DailyReports(SimpleNamespace(settings=Settings()), journal=journal,
                                         wall=lambda: NOW.timestamp())
        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0, cache_seconds=999)
        cls.server = panel.build_server(cls.config, cls.cache, settings=Settings(), reports=cls.reports,
                                        host="localhost")
        threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.cache.stop()

    def _get(self, path):
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(_NoRedirect)
        port = self.server.server_address[1]
        cookie = ""
        try:
            opener.open(urllib.request.Request(f"http://localhost:{port}/login",
                                               data=b"password=" + GOOD_PASSWORD.encode()), timeout=5)
        except urllib.error.HTTPError as exc:
            cookie = exc.headers.get("Set-Cookie") or ""
        token = cookie.split("=", 1)[1].split(";")[0]
        request = urllib.request.Request(f"http://localhost:{port}{path}",
                                         headers={"Cookie": f"{panel.COOKIE_NAME}={token}"})
        with urllib.request.urlopen(request, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def use(self, feed):
        old, self.server.deps.manual = getattr(self.server.deps, "manual", None), feed
        self.addCleanup(setattr, self.server.deps, "manual", old)

    def test_the_route_passes_the_notes_feed(self):
        feed = NotesFeed(notes())
        self.use(feed)
        found = {r["label"]: r["text"] for r in self._get("/api/daily-report")["reports"]}
        self.assertTrue(found["DEMO_phase1"].endswith("\n" + NODE_LINE))
        self.assertNotIn("7 天内要到的节点", found["DEMO_phase2"] + found["DEMO2"])
        self.assertEqual(feed.calls, 1, "拿的是 Feed 内存里那一份")

    def test_without_a_feed_or_with_a_view_only_feed_nothing_changes(self):
        self.use(None)
        plain = self._get("/api/daily-report")
        self.assertNotIn("7 天内要到的节点", json.dumps(plain, ensure_ascii=False))
        self.use(SimpleNamespace(view=lambda: manual_numbers.Snapshot(state="missing")))
        self.assertNotIn("7 天内要到的节点", json.dumps(self._get("/api/daily-report"), ensure_ascii=False))

    def test_a_notes_feed_that_raises_does_not_break_the_report(self):
        self.use(SimpleNamespace(view=lambda: None, notes_view=mock.Mock(side_effect=RuntimeError("secret"))))
        payload = self._get("/api/daily-report")
        self.assertTrue(payload["reports"])
        self.assertNotIn("secret", json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
