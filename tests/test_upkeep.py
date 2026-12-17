"""评论维护汇总（/upkeep，upkeep.py + panel.Upkeep）：结案要的「巡查覆盖多少篇、删评控评各多少、
处理过几次负面」。只读、不花钱；不知道的写原因不写 0；评论正文一个字都不出。"""

from __future__ import annotations

import csv
import io
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date
from unittest import mock

from xhsearch import panel, panel_view, summary, upkeep
from xhsearch.config import Settings

H = 3_600_000
T0 = 1_765_000_000_000          # 2025-12-06 13:46 北京时间
GOOD_PASSWORD = "a-very-long-passphrase"
S = Settings()
F = S.fields
LINK_A = "https://www.xiaohongshu.com/explore/6650c1c1000000000a01b2c3"
LINK_B = "https://www.xiaohongshu.com/explore/6650c1c1000000000a01b2c4"
SECRET_TEXT = "这条负面评论的正文不能出现在页面和导出里"


def scan(at, record, post, hits=(), table="t1", **extra):
    return {"type": "scan", "at": at, "table_id": table, "record_id": record, "post_key": post,
            "negative_checked": True, "hits": [dict(h) for h in hits], **extra}


def status(at, record, post, state, table="t1", **extra):
    return {"type": "status", "at": at, "table_id": table, "record_id": record, "post_key": post,
            "state": state, **extra}


def hit(cid, text=SECRET_TEXT, word="差"):
    return {"id": cid, "content": text, "keywords": [word]}


def events():
    return [
        {"type": "coverage", "at": T0, "table_id": "t1"},
        # r1 / 帖 a：负面 c1，转交控评、标已处理，之后再查 c1 不在了
        scan(T0 + 1 * H, "r1", "xhs:a", [hit("c1")]),
        status(T0 + 2 * H, "r1", "xhs:a", "processing", handoff="control"),
        status(T0 + 3 * H, "r1", "xhs:a", "resolved"),
        scan(T0 + 4 * H, "r1", "xhs:a"),
        # r2 / 帖 b：负面 c2、c3；点了已处理又撤销（退回待处理），再补承接评转交，一直没再标
        scan(T0 + 5 * H, "r2", "xhs:b", [hit("c2"), hit("c3", word="竞品J")]),
        status(T0 + 6 * H, "r2", "xhs:b", "resolved"),
        status(T0 + 6 * H + 60_000, "r2", "xhs:b", "pending"),
        status(T0 + 7 * H, "r2", "xhs:b", "processing", handoff="follow"),
        # r3：只巡查过，没负面；它的「已处理」（别的问题）不算处理负面
        scan(T0 + 8 * H, "r3", "xhs:c"),
        status(T0 + 9 * H, "r3", "xhs:c", "resolved"),
        # 面板自己补的状态不算
        status(T0 + 9 * H, "r2", "xhs:b", "resolved", auto=True),
        # 别的表的事件不算
        scan(T0 + 1 * H, "r9", "xhs:z", [hit("c9")], table="t2"),
        status(T0 + 2 * H, "r9", "xhs:z", "processing", table="t2", handoff="control"),
    ]


def records():
    return [
        {"record_id": "r1", "fields": {F.link: LINK_A, F.monitoring: True, "素人编号": "S-01",
                                       "笔记状态": ["已发布", "控评&置顶✅"],
                                       "已删除评论留底": [{"file_token": "x", "name": "1.png"},
                                                    {"file_token": "y", "name": "2.png"}]}},
        {"record_id": "r2", "fields": {F.link: LINK_B, "笔记状态": ["待删除竞品评论"]}},   # 没勾巡查：格子不在
        {"record_id": "r3", "fields": {F.link: "https://www.xiaohongshu.com/explore/6650c1c1000000000a01b2c5",
                                       F.monitoring: True}},
        {"record_id": "r4", "fields": {F.link: "  "}},                                     # 没链接的行不算
    ]


KNOWN = frozenset({F.link, F.monitoring, "素人编号", "笔记状态", "已删除评论留底"})


class TestTableFacts(unittest.TestCase):
    def test_reads_the_manual_marks(self):
        facts = upkeep.table_facts(records(), KNOWN, S)
        self.assertEqual(set(facts.posts), {"r1", "r2", "r3"})
        self.assertEqual(facts.posts["r1"].shots, 2)
        self.assertEqual(facts.posts["r1"].persona, "S-01")
        self.assertTrue(facts.posts["r1"].monitored)
        self.assertFalse(facts.posts["r2"].monitored)       # 没勾的格子飞书不返回
        self.assertEqual(facts.posts["r2"].tags, ("待删除竞品评论",))

    def test_missing_columns_are_unknown_not_zero(self):
        facts = upkeep.table_facts(records(), frozenset({F.link}), S)
        self.assertEqual((facts.status_column, facts.shots_column, facts.has_monitoring), ("", "", False))
        totals, _ = upkeep.summarize("SPX", "t1", events(), facts=facts)
        self.assertEqual(totals.table_posts, 3)
        self.assertIsNone(totals.monitored)
        self.assertIsNone(totals.control_tagged)
        self.assertIsNone(totals.shots)
        self.assertTrue(any("笔记状态" in n for n in totals.notes))

    def test_shots_column_alias(self):
        known = frozenset({F.link, "删评留底"})
        recs = [{"record_id": "r1", "fields": {F.link: LINK_A, "删评留底": [{"file_token": "a"}]}}]
        self.assertIn("删评留底", upkeep.wanted_columns(known, S))
        self.assertEqual(upkeep.summarize("SPX", "t1", [], facts=upkeep.table_facts(recs, known, S))[0].shots, 1)

    def test_only_asks_for_columns_that_exist(self):
        wanted = upkeep.wanted_columns(frozenset({F.link, "笔记状态"}), S)
        self.assertEqual(wanted, [F.link, "笔记状态"])

    def test_tag_words(self):
        self.assertTrue(upkeep.is_control("控评&置顶✅"))
        self.assertTrue(upkeep.is_control("控评/置顶"))
        self.assertTrue(upkeep.is_delete("待删除竞品评论"))
        self.assertFalse(upkeep.is_delete("已删除"))
        self.assertFalse(upkeep.is_control("重点关注⭐️"))


class TestSummarize(unittest.TestCase):
    def setUp(self):
        self.totals, self.lines = upkeep.summarize(
            "SPX", "t1", events(), facts=upkeep.table_facts(records(), KNOWN, S))

    def test_patrol_coverage(self):
        t = self.totals
        self.assertEqual((t.patrolled_posts, t.patrol_times), (3, 4))
        self.assertEqual((t.table_posts, t.monitored), (3, 2))
        self.assertEqual(t.started_ms, T0)

    def test_negatives_and_gone(self):
        t = self.totals
        self.assertEqual((t.negative_comments, t.negative_posts), (3, 2))
        self.assertEqual(t.gone_comments, 1)          # c1：下一次查负面时不在了

    def test_handling_counts_only_after_a_negative_and_skips_undo(self):
        t = self.totals
        # r1 点了一次算数；r2 点完又退回待处理 = 撤销；r3 没负面；auto 的不算
        self.assertEqual((t.handled_posts, t.handled_clicks), (1, 1))
        self.assertEqual(t.open_posts, 1)             # r2 的两条还没标

    def test_handoffs_by_wanted_action(self):
        t = self.totals
        self.assertEqual((t.control_handoffs, t.control_posts), (1, 1))
        self.assertEqual((t.follow_handoffs, t.follow_posts), (1, 1))

    def test_table_marks(self):
        t = self.totals
        self.assertEqual((t.control_tagged, t.delete_tagged), (1, 1))
        self.assertEqual((t.shots, t.shot_posts), (2, 1))

    def test_post_lines(self):
        by_id = {p.record_id: p for p in self.lines}
        self.assertEqual(set(by_id), {"r1", "r2", "r3"})
        r1 = by_id["r1"]
        self.assertEqual((r1.patrol_times, r1.negative_comments, r1.gone_comments), (2, 1, 1))
        self.assertEqual((r1.handled_clicks, r1.control_handoffs, r1.first_handled_ms), (1, 1, T0 + 3 * H))
        self.assertEqual(by_id["r2"].follow_handoffs, 1)
        self.assertEqual(by_id["r2"].handled_clicks, 0)

    def test_window(self):
        since, until = upkeep.window(None, None)
        self.assertEqual((since, until), (None, None))
        # 只看 c2、c3 那一段：r1 的负面、处理、转交都在之前
        totals, _ = upkeep.summarize("SPX", "t1", events(), facts=None,
                                     since_ms=T0 + 5 * H, until_ms=T0 + 8 * H)
        self.assertEqual((totals.negative_comments, totals.handled_clicks, totals.control_handoffs), (2, 0, 0))
        self.assertEqual((totals.follow_handoffs, totals.patrol_times), (1, 1))
        self.assertIsNone(totals.table_posts)

    def test_same_post_in_two_rows_counts_each_comment_once(self):
        """同一篇登记了两行（两行都扫到同一条评论）：项目合计按「帖子 + 评论」去重，明细照旧一行一份。"""
        evs = [{"type": "coverage", "at": T0, "table_id": "t1"},
               scan(T0 + 1 * H, "r1", "xhs:a", [hit("c1")]),
               scan(T0 + 1 * H + 60_000, "r5", "xhs:a", [hit("c1")]),
               scan(T0 + 2 * H, "r1", "xhs:a"),                       # r1 下一次查：c1 不在了
               status(T0 + 3 * H, "r5", "xhs:a", "resolved")]
        totals, lines = upkeep.summarize("SPX", "t1", evs, facts=None)
        self.assertEqual((totals.negative_comments, totals.negative_posts), (1, 1))
        self.assertEqual(totals.gone_comments, 1)
        self.assertEqual(totals.open_posts, 0)                       # r5 那行标了已处理，这一篇算处理过
        by_id = {p.record_id: p for p in lines}
        self.assertEqual((by_id["r1"].negative_comments, by_id["r5"].negative_comments), (1, 1))
        # r1 查的时候不在、可 r5 之后又扫到了：不算「没再扫到」
        later = evs + [scan(T0 + 2 * H + 60_000, "r5", "xhs:a", [hit("c1")])]
        self.assertEqual(upkeep.summarize("SPX", "t1", later, facts=None)[0].gone_comments, 0)
        # ……r1 再查一次又不在了（晚于各行最后一次扫到）：算「没再扫到」
        again = later + [scan(T0 + 2 * H + 120_000, "r1", "xhs:a")]
        self.assertEqual(upkeep.summarize("SPX", "t1", again, facts=None)[0].gone_comments, 1)
        # 一行在选的日子之前就扫到了，另一行在日子里才扫到：按最早那次算，不算日子里新检出的
        totals, _ = upkeep.summarize("SPX", "t1", evs, facts=None,
                                     since_ms=T0 + 1 * H + 30_000, until_ms=T0 + 9 * H)
        self.assertEqual((totals.negative_comments, totals.negative_posts), (0, 0))

    def test_negative_found_before_the_window_still_qualifies_handling_inside_it(self):
        """周一检出、周二标已处理：只看周二，处理那一下照算（负面条数不算，它不是周二检出的）。"""
        totals, lines = upkeep.summarize("SPX", "t1", events(), facts=None,
                                         since_ms=T0 + 2 * H, until_ms=T0 + 4 * H)
        self.assertEqual((totals.handled_posts, totals.handled_clicks), (1, 1))
        self.assertEqual(totals.negative_comments, 0)
        self.assertEqual({p.record_id: p.handled_clicks for p in lines}.get("r1"), 1)

    def test_copied_closeout_keeps_coverage_caveats(self):
        """「复制结案口径」那段话要带上留痕从几点开始、有缺口：贴进结案报告不能当整段日子的全数。"""
        evs = events() + [{"type": "gap", "at": T0 + 5 * H, "table_id": "t1", "end": T0 + 6 * H}]
        totals, _ = upkeep.summarize("SPX", "t1", evs, facts=None,
                                     since_ms=T0 - 48 * H, until_ms=T0 + 24 * H)
        text = upkeep.summary_text(totals, T0 + 30 * H)
        self.assertIn("留痕从", text)
        self.assertIn("缺口", text)
        self.assertIn(f"（{upkeep.day_text(T0)} 至", text)      # 起点写留痕真正开始那天，不写选的那天

    def test_window_from_dates(self):
        since, until = upkeep.window(date(2026, 12, 1), date(2026, 12, 1))
        self.assertEqual(until - since, upkeep.DAY_MS)
        self.assertEqual(upkeep.day_text(since), "2026-12-01")
        with self.assertRaises(ValueError):
            upkeep.window(date(2026, 12, 2), date(2026, 12, 1))
        with self.assertRaises(ValueError):
            upkeep.parse_day("12/01", "开始日期")
        self.assertIsNone(upkeep.parse_day("", "开始日期"))

    def test_short_link_expanded_later_is_one_post(self):
        evs = [{"type": "coverage", "at": T0, "table_id": "t1"},
               scan(T0 + H, "r1", "link:xhslink.com/abc"),
               scan(T0 + 2 * H, "r1", "xhs:a", post_alias="link:xhslink.com/abc")]
        totals, _ = upkeep.summarize("SPX", "t1", evs, facts=None)
        self.assertEqual((totals.patrolled_posts, totals.patrol_times), (1, 2))

    def test_no_journal_yet(self):
        totals, _ = upkeep.summarize("SPX", "t1", [], facts=None)
        self.assertIsNone(totals.started_ms)
        self.assertTrue(any("还没有启用记录" in n for n in totals.notes))
        cells = upkeep.summary_cells(totals, T0)
        self.assertIn("还没留痕", cells)
        self.assertNotIn(0, cells[6:18])
        self.assertIn("查不到", upkeep.summary_text(totals, T0))

    def test_gaps_are_said(self):
        evs = [*events(), {"type": "gap", "at": T0 + H, "end": T0 + 2 * H, "table_id": "t1",
                           "reason": "留痕分片缺失"}]
        totals, _ = upkeep.summarize("SPX", "t1", evs, facts=None)
        self.assertEqual(totals.gaps, 1)
        self.assertTrue(any("缺口" in n for n in totals.notes))


class TestOutput(unittest.TestCase):
    def setUp(self):
        self.item = upkeep.summarize("SPX", "t1", events(), facts=upkeep.table_facts(records(), KNOWN, S))

    def test_summary_csv(self):
        text = upkeep.summary_csv([self.item[0]], T0 + 10 * H)
        self.assertTrue(text.startswith("\ufeff"))
        rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
        self.assertEqual(tuple(rows[0]), upkeep.SUMMARY_HEAD)
        row = dict(zip(rows[0], rows[1]))
        self.assertEqual(row["巡查看过评论的篇数"], "3")
        self.assertEqual(row["检出负面/竞品评论条数"], "3")
        self.assertEqual(row["转交评论区·控评次数"], "1")
        self.assertEqual(row["已删除评论留底截图张数（此刻）"], "2")
        self.assertNotIn(SECRET_TEXT, text)

    def test_posts_csv_has_no_comment_text_and_guards_formulas(self):
        totals, lines = self.item
        lines[0].info.title = "=HYPERLINK(\"x\")"
        text = upkeep.posts_csv([(totals, lines)])
        rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
        self.assertEqual(tuple(rows[0]), upkeep.POSTS_HEAD)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[1][2], "'=HYPERLINK(\"x\")")
        self.assertNotIn(SECRET_TEXT, text)

    def test_summary_text_names_the_caveats(self):
        text = upkeep.summary_text(self.item[0], T0 + 10 * H)
        for part in ("巡查看过 3 篇", "检出负面/竞品评论 3 条", "转交评论区控评 1 次", "可能被删",
                     "「已删除评论留底」截图 2 张"):
            self.assertIn(part, text)


class TestPage(unittest.TestCase):
    def render(self, **kw):
        args = dict(projects=[("t1", "SPX")], table_id="", since="", until="", problems=[],
                    found=upkeep.Found(items=[upkeep.summarize(
                        "SPX", "t1", events(), facts=upkeep.table_facts(records(), KNOWN, S))],
                        as_of=(T0 + 10 * H) / 1000),
                    error="", now_ms=T0 + 11 * H)
        args.update(kw)
        return panel_view.upkeep_page(**args)

    def test_numbers_exports_and_no_comment_text(self):
        html = self.render(table_id="t1", since="2025-12-01")
        self.assertIn("<h1>评论维护汇总</h1>", html)
        self.assertIn("监控面板 › 评论维护", html)
        self.assertIn("href='/upkeep.csv?t=t1&amp;from=2025-12-01'", html)
        self.assertIn("href='/upkeep-posts.csv?t=t1&amp;from=2025-12-01'", html)
        self.assertIn("data-copy=upText", html)
        self.assertIn("1 次<span class=muted>（1 篇）</span>", html)
        self.assertNotIn(SECRET_TEXT, html)

    def test_unknown_cells_say_why(self):
        html = self.render(found=upkeep.Found(items=[upkeep.summarize("XIWU", "t2", [], facts=None)],
                                              as_of=1.0))
        self.assertIn("<td class=na>还没留痕</td>", html)
        self.assertIn("<td class=na>业务表没读到</td>", html)

    def test_error_and_first_read(self):
        html = self.render(found=upkeep.Found(error="读取「巡检留痕」失败：boom"))
        self.assertIn("读取「巡检留痕」失败：boom", html)
        self.assertNotIn("导出汇总 CSV", html)
        html = self.render(found=None, problems=["开始日期要写成 2026-11-01 这样的日期"])
        self.assertIn("开始日期要写成", html)
        self.assertIn("action=/upkeep", html)

    def test_nav_links(self):
        self.assertIn(("/upkeep", "评论维护"), panel_view._BD_LINKS)
        self.assertIn("<a class=on aria-current=page>评论维护</a>", self.render())


class FakeJournal:
    def __init__(self, evs):
        self.evs = evs
        self.reads = 0

    def read_scans(self, start, end):
        self.reads += 1
        return [e for e in self.evs if e["type"] in ("scan", "gap") and start <= e["at"] < end]

    def read_history(self, end):
        return [e for e in self.evs if e["type"] in ("status", "coverage") and e["at"] < end]


class FakeReports:
    def __init__(self, journal):
        self.journal = journal
        self.resolutions = None
        self.warning = ""

    def _journal(self):
        return self.journal


class FakeTable:
    def __init__(self, rows, fail=False):
        self.rows, self.fail, self.asked = rows, fail, []

    def search(self, names, filter_spec=None):
        self.asked.append(list(names))
        if self.fail:
            raise RuntimeError("1254045 没权限")
        return self.rows


class FakeStore:
    def get_json(self, key, default):
        return default


class FakeProjects:
    def __init__(self, table):
        self.settings = S
        self.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0)
        self.table = table

    def _bitable(self, app_token, table_id):
        return self.table

    def _store(self):
        return FakeStore()


def overview(columns=KNOWN):
    return summary.Overview(projects=[summary.ProjectSnapshot(
        label="SPX", app_token="app", table_id="t1", columns=columns)])


class TestUpkeepReader(unittest.TestCase):
    def setUp(self):
        self.clock = [(T0 + 12 * H) / 1000]
        self.journal = FakeJournal(events())
        self.table = FakeTable(records())
        self.reader = panel.Upkeep(FakeProjects(self.table), FakeReports(self.journal),
                                   wall=lambda: self.clock[0])

    def test_reads_once_per_ttl(self):
        found = self.reader.get(overview())
        self.assertEqual(found.error, "")
        totals = found.items[0][0]
        self.assertEqual((totals.patrolled_posts, totals.control_tagged), (3, 1))
        self.assertNotIn("父记录", self.table.asked[0])
        self.reader.get(overview())
        self.assertEqual((self.journal.reads, len(self.table.asked)), (1, 1))
        self.clock[0] += panel.Upkeep.TTL_SECONDS + 1
        self.reader.get(overview())
        self.assertEqual((self.journal.reads, len(self.table.asked)), (2, 2))

    def test_table_read_failure_is_a_note_not_zero(self):
        self.table.fail = True
        totals = self.reader.get(overview()).items[0][0]
        self.assertIsNone(totals.table_posts)
        self.assertEqual(totals.patrolled_posts, 3)
        self.assertTrue(any("业务表读不到" in n for n in totals.notes))

    def test_snapshot_without_columns_skips_the_read(self):
        totals = self.reader.get(overview(columns=None)).items[0][0]
        self.assertIsNone(totals.table_posts)
        self.assertEqual(self.table.asked, [])

    def test_journal_failure_gives_no_numbers(self):
        self.journal.read_scans = mock.Mock(side_effect=RuntimeError("飞书 500"))
        found = self.reader.get(overview())
        self.assertIn("飞书 500", found.error)
        self.assertEqual(found.items, [])

    def test_unknown_project(self):
        with self.assertRaises(ValueError):
            self.reader.get(overview(), table_id="nope")


class StubUpkeep:
    def __init__(self):
        self.calls = []

    def get(self, ov, *, table_id="", since_ms=None, until_ms=None):
        self.calls.append((table_id, since_ms, until_ms))
        return upkeep.Found(items=[upkeep.summarize(
            "SPX", "t1", events(), facts=upkeep.table_facts(records(), KNOWN, S))], as_of=T0 / 1000)


class TestRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        quiet = mock.patch.object(panel.PanelHandler, "log_message", lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)
        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0, cache_seconds=999)
        cls.cache = panel.Cache(overview, ttl=999)
        cls.cache.refresh()
        cls.stub = StubUpkeep()
        cls.server = panel.build_server(cls.config, cls.cache, settings=Settings(), upkeep=cls.stub,
                                        host="localhost")
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.cache.stop()

    def _call(self, path, *, data=None, headers=None):
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(_NoRedirect)
        request = urllib.request.Request(f"http://localhost:{self.port}{path}", data=data,
                                         headers=headers or {})
        try:
            resp = opener.open(request, timeout=5)
            return resp.status, resp.read().decode("utf-8", "replace"), resp.headers
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace"), exc.headers

    def _auth(self):
        _s, _b, headers = self._call("/login", data=b"password=" + GOOD_PASSWORD.encode())
        token = (headers.get("Set-Cookie") or "").split("=", 1)[1].split(";")[0]
        return {"Cookie": f"{panel.COOKIE_NAME}={token}"}

    def test_needs_login(self):
        status, body, _ = self._call("/upkeep")
        self.assertEqual(status, 200)
        self.assertIn("name=next value='/upkeep'", body)
        for path in ("/upkeep.csv", "/upkeep-posts.csv"):
            self.assertEqual(self._call(path)[0], 401, path)
        _s, _b, headers = self._call("/login", data=b"password=" + GOOD_PASSWORD.encode() + b"&next=/upkeep")
        self.assertEqual(headers.get("Location"), "/upkeep")

    def test_page_and_csv(self):
        auth = self._auth()
        status, body, headers = self._call("/upkeep?t=t1&from=2025-12-06&to=2025-12-07", headers=auth)
        self.assertEqual((status, headers.get("Cache-Control")), (200, "no-store"))
        self.assertIn("评论维护汇总", body)
        table_id, since, until = self.stub.calls[-1]
        self.assertEqual(table_id, "t1")
        self.assertEqual(until - since, 2 * upkeep.DAY_MS)
        for path, prefix in (("/upkeep.csv?t=t1", "upkeep-"), ("/upkeep-posts.csv", "upkeep-posts-")):
            status, body, headers = self._call(path, headers=auth)
            self.assertEqual(status, 200, path)
            self.assertEqual(headers.get("Content-Type"), "text/csv; charset=utf-8")
            self.assertIn(f'filename="{prefix}', headers.get("Content-Disposition"))
            self.assertTrue(body.startswith("\ufeff"))
            self.assertNotIn(SECRET_TEXT, body)

    def test_bad_date_and_unknown_project(self):
        auth = self._auth()
        calls = len(self.stub.calls)
        status, body, _ = self._call("/upkeep?from=12-01", headers=auth)
        self.assertEqual(status, 200)
        self.assertIn("开始日期要写成", body)
        self.assertEqual(self._call("/upkeep.csv?from=12-01", headers=auth)[0], 400)
        self.assertEqual(len(self.stub.calls), calls)            # 日期错了不去读
        body = self._call("/upkeep?t=nope", headers=auth)[1]
        self.assertIn("不在当前监控清单里", body)
        self.assertEqual(self.stub.calls[-1][0], "")

    def test_linked_from_the_monitor_side(self):
        auth = self._auth()
        for path in ("/monitor", "/board", "/data", "/people"):
            self.assertIn("href='/upkeep'", self._call(path, headers=auth)[1], path)
        self.assertNotIn("href='/upkeep'", self._call("/strategy", headers=auth)[1])


class TestNotLinked(unittest.TestCase):
    def test_without_registry_says_so(self):
        quiet = mock.patch.object(panel.PanelHandler, "log_message", lambda self, fmt, *args: None)
        quiet.start()
        self.addCleanup(quiet.stop)
        config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0, cache_seconds=999)
        cache = panel.Cache(overview, ttl=999)
        cache.refresh()
        server = panel.build_server(config, cache, settings=Settings(), host="localhost")
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(cache.stop)
        login = urllib.request.Request(f"http://localhost:{port}/login",
                                       data=b"password=" + GOOD_PASSWORD.encode())

        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            resp = opener.open(login, timeout=5)
            cookie = resp.headers.get("Set-Cookie")
        except urllib.error.HTTPError as exc:
            cookie = exc.headers.get("Set-Cookie")
        token = cookie.split("=", 1)[1].split(";")[0]
        page = urllib.request.Request(f"http://localhost:{port}/upkeep",
                                      headers={"Cookie": f"{panel.COOKIE_NAME}={token}"})
        body = opener.open(page, timeout=5).read().decode("utf-8")
        self.assertIn("没接登记表", body)


if __name__ == "__main__":
    unittest.main()
