"""日报和结算的第六样「爆了没置顶」，策略面板项目条「比上次结算新出现」（策略面板 1b）。

全是编的数据：项目A、素人编号 S-1001、表 tblA，帖子链接按序号拼。钉的几件事：

* 「爆了没置顶」= 小红书、勾了巡查、流量状态有「爆贴」或「大爆」（精确的选项名）、置顶状态
  「无置顶」；归档线以内和已归档分开数，归档线和策略面板一个判法（「老帖继续查」名单上的算线内）。
  和第五样「置顶掉了」不重叠；置顶状态空着的、抖音行、「爆贴预备」都不算。
* 策略面板、日报、结算是同一个函数、同一套数：项目条的数 = 清单①「安排置顶」的行数 = 日报的数；
  三处的「新出现」都是 daily_report.new_flags 算的。
* 缺「流量状态」或「置顶状态」那一列写待核实，不写 0。
* 第六样上线之前记的结算没有这两个键：读的时候不崩，新出现写待核实，不把挂着的全报成新的。
"""

import json
import unittest
from datetime import timedelta
from unittest import mock

from xhsearch import daily_report, keep, panel, panel_settings, panel_view, strategy, summary
from xhsearch.config import Settings

from tests.test_period_closes import FakeCache, FakeStore
from tests.test_strategy import NOW, NOW_MS, dy, rec, snap, xhs

DAY_MS = 86_400_000
# NOW 是北京时间 12-08 14:00：上一次结算是 12-07 16:00，这一期是 12-07 16:00—12-08 16:00。
CLOSE_MS = daily_report.last_close_ms(NOW_MS)
START, END = daily_report.window_for_date("2026-12-08")
FIVE = ("link_dead", "risk", "hot", "super_hot", "pin_lost")


def rows():
    """项目A 的一张表：每一种该算、不该算的都有一行。"""
    return [
        rec("in1", xhs(1), tags=["爆贴"], pin="无置顶", days=3, persona="S-1001"),
        rec("in2", xhs(2), tags=["大爆"], pin="无置顶", days=30, persona="S-1002"),  # 满 30 天整还在线内
        rec("old", xhs(3), tags=["爆贴"], pin="无置顶", days=40, checked_hours=900),
        rec("lost", xhs(4), tags=["爆贴"], pin="置顶掉了", days=5),      # 只算置顶掉了
        rec("ok", xhs(5), tags=["爆贴"], pin="置顶成功", days=5),
        rec("blank", xhs(6), tags=["爆贴"], days=2),                       # 机器还没判过：哪样都不算
        rec("ready", xhs(7), tags=["爆贴预备"], pin="无置顶", days=2),     # 不是精确的选项名
        rec("cold", xhs(8), tags=["评估中"], pin="无置顶", days=2),        # 没爆
        rec("dy", dy(9), tags=["爆贴"], pin="无置顶", days=2),             # 抖音不判置顶（手填的也不算）
    ]


def overview(records=None, **kwargs):
    return summary.Overview(projects=[snap(records or rows(), **kwargs)], generated_at=NOW)


def item_of(view):
    return summary.snapshot_report(view, {}, Settings(), START, END, NOW_MS)[0]


def stored(ids, at=CLOSE_MS):
    """PeriodCloses 存的那一格里一个项目一次结算的样子。"""
    return {"at": at + 1, "n": {k: len(v) for k, v in ids.items()}, "new": None, "ids": ids}


class TestDefinition(unittest.TestCase):
    def test_which_rows_count(self):
        flags = summary.report_flags(overview().projects[0], Settings())
        self.assertEqual(sorted(flags["ids"]["no_pin"]), ["in1", "in2"])
        self.assertEqual(flags["ids"]["no_pin_archived"], ["old"])
        self.assertEqual(flags["ids"]["pin_lost"], ["lost"])
        self.assertEqual((flags["counts"]["no_pin"], flags["counts"]["no_pin_archived"]), (2, 1))

    def test_never_double_counted_with_pin_lost(self):
        flags = summary.report_flags(overview().projects[0], Settings())["ids"]
        both = set(flags["pin_lost"]) & (set(flags["no_pin"]) | set(flags["no_pin_archived"]))
        self.assertEqual(both, set())
        self.assertEqual(set(flags["no_pin"]) & set(flags["no_pin_archived"]), set())

    def test_kept_old_posts_count_inside_the_line(self):
        """「老帖继续查」名单上的老帖照常在查，和策略面板一样算线内。"""
        book = keep.parse_value({"xhs:" + f"{3:024x}": {"at": NOW_MS - 1000, "aka": []}})
        flags = summary.report_flags(overview(kept=book).projects[0], Settings())["ids"]
        self.assertIn("old", flags["no_pin"])
        self.assertEqual(flags["no_pin_archived"], [])

    def test_each_table_uses_its_own_archive_days(self):
        short = Settings()
        short.refresh.archive_after_days = 10
        project = snap([rec("d10", xhs(1), tags=["爆贴"], pin="无置顶", days=10.9),
                        rec("d11", xhs(2), tags=["爆贴"], pin="无置顶", days=11)],
                       settings=short)
        flags = summary.report_flags(project, short)["ids"]
        self.assertEqual((flags["no_pin"], flags["no_pin_archived"]), (["d10"], ["d11"]))

    def test_unchecked_rows_do_not_count(self):
        project = snap([rec("in1", xhs(1), tags=["爆贴"], pin="无置顶")])
        project.report_rows.extend(summary.build_report_rows(
            [rec("adhoc", xhs(2), tags=["爆贴"], pin="无置顶", checked_hours=1)],
            Settings(), now=NOW, adhoc=True))
        self.assertEqual(summary.report_flags(project, Settings())["ids"]["no_pin"], ["in1"])

    def test_a_missing_column_is_unknown_not_zero(self):
        for missing in ("report_tags_available", "report_pin_available"):
            project = overview().projects[0]
            setattr(project, missing, False)
            flags = summary.report_flags(project, Settings())
            self.assertIsNone(flags["counts"]["no_pin"], missing)
            self.assertIsNone(flags["counts"]["no_pin_archived"], missing)
            self.assertIsNone(flags["ids"]["no_pin"], missing)

    def test_both_modules_have_the_same_keys(self):
        self.assertEqual(summary.FLAG_KEYS, daily_report.FLAG_KEYS)
        self.assertEqual(set(summary.flag_tests(Settings())), set(daily_report.FLAG_KEYS))


class TestOneSetOfNumbers(unittest.TestCase):
    """策略面板、日报、结算：同一个函数、同一套数。"""

    def setUp(self):
        self.view = overview()
        # 上一次结算时：in1 已经挂着，in2 还没爆，old 那时还在线内（之后过了线），
        # 失效有一行 dead0（现在摘掉了）。
        self.base = stored({"link_dead": ["dead0"], "risk": [], "hot": ["in1", "lost", "ok"],
                            "super_hot": [], "pin_lost": ["lost"], "no_pin": ["in1", "old"],
                            "no_pin_archived": []})

    def test_strategy_numbers_are_the_list_and_the_report(self):
        board = strategy.build(self.view, Settings(), now=NOW)
        line = board.projects[0]
        counts = item_of(self.view)["flags"]
        pin_live = [r.record_id for r in board.live if r.next_step == strategy.NEXT_PIN]
        pin_old = [r.record_id for r in board.archived if r.next_step == strategy.NEXT_PIN]
        self.assertEqual(sorted(pin_live), ["in1", "in2"])
        self.assertEqual(pin_old, ["old"])
        self.assertEqual((line.no_pin, line.no_pin_archived), (len(pin_live), len(pin_old)))
        self.assertEqual((line.no_pin, line.no_pin_archived),
                         (counts["no_pin"], counts["no_pin_archived"]))

    def test_new_since_the_close_is_the_same_everywhere(self):
        item = item_of(self.view)
        # 日报（当期预览）：和本期开始那次结算比。
        report = daily_report.aggregate([], START, END, "tblA", "项目A", as_of_ms=NOW_MS)
        shown = daily_report.present_report(report, item, NOW_MS,
                                            close_flags={"start": self.base, "end": None})
        in_report = shown["flags"]["new"]
        # 策略面板：同一次结算。
        board = strategy.build(self.view, Settings(), now=NOW,
                               last_close=strategy.LastClose(CLOSE_MS, {"tblA": self.base}))
        self.assertEqual(board.close_ms, CLOSE_MS)
        in_strategy = board.projects[0].new
        # 结算：下一次 16:00 结算时记下的 new（上一次就是 self.base）。
        closes, cache = self._closes(at=CLOSE_MS + DAY_MS, before={"tblA": {str(CLOSE_MS): self.base}})
        with mock.patch.object(panel.summary, "snapshot_report", return_value=[item]):
            self.assertTrue(closes.tick(cache))
        in_close = closes.get_flags("tblA", CLOSE_MS + DAY_MS)["new"]
        self.assertEqual(in_report, in_strategy)
        self.assertEqual(in_report, in_close)
        # dead0 摘掉了不算负的；old 结算时在线内、现在过了线，不算新出现；in2 是新的。
        self.assertEqual(in_report, {"link_dead": 0, "risk": 0, "hot": 3, "super_hot": 1,
                                     "pin_lost": 0, "no_pin": 1, "no_pin_archived": 0})

    def _closes(self, *, at, before):
        store = FakeStore({panel_settings.KEY_CLOSE_FLAGS: before})
        projects = mock.Mock()
        projects._store.return_value = store
        projects.settings = Settings()
        self.store = store
        return (panel.PeriodCloses(projects, mock.Mock(snapshot=lambda: {}),
                                   wall=lambda: (at + 60_000) / 1000, log=lambda _: None),
                FakeCache())


class TestNewFlags(unittest.TestCase):
    def test_no_earlier_names_means_unknown(self):
        self.assertIsNone(daily_report.new_flags({"hot": ["a"]}, None))

    def test_moving_past_the_line_is_not_new(self):
        """上次结算时还在线内，之后过了归档线：还是那一笔老账，两边都不算新出现。"""
        base = {"no_pin": ["a", "b"], "no_pin_archived": ["c"]}
        now = {"no_pin": ["b", "d"], "no_pin_archived": ["a", "c", "e"]}
        new = daily_report.new_flags(now, base)
        self.assertEqual((new["no_pin"], new["no_pin_archived"]), (1, 1), "d、e 才是新的")

    def test_a_close_from_before_the_sixth_flag(self):
        """第六样上线之前记的结算只有五个键：那五样照算，第六样写待核实，不当成全是新的。"""
        base = {k: [] for k in FIVE}
        now = {**{k: [] for k in FIVE}, "hot": ["a"], "no_pin": ["a", "b"], "no_pin_archived": ["c"]}
        new = daily_report.new_flags(now, base)
        self.assertEqual(new["hot"], 1)
        self.assertIsNone(new["no_pin"])
        self.assertIsNone(new["no_pin_archived"])

    def test_a_missing_column_now_or_then_is_unknown(self):
        self.assertIsNone(daily_report.new_flags({"no_pin": None, "no_pin_archived": None},
                                                 {"no_pin": [], "no_pin_archived": []})["no_pin"])
        self.assertIsNone(daily_report.new_flags({"no_pin": ["a"], "no_pin_archived": []},
                                                 {"no_pin": None, "no_pin_archived": []})["no_pin"])


class TestReportLine(unittest.TestCase):
    """日报正文第四句：爆了没置顶，归档线以内和已归档分开写。"""

    def present(self, flags, ids=None, base=None, live=True, end=None):
        snap_item = {"available": True, "monitoring_posts": 10, "window_checked_posts": 5,
                     "as_of_ms": NOW_MS, "window_negative_posts": 0, "negative_posts": 0,
                     "post_states": dict.fromkeys(daily_report.STATES, 0),
                     "flags": {**{k: 0 for k in FIVE}, **flags}, "flag_ids": ids}
        # 往期走巡检留痕：留痕启用了、这一期有一次扫描（不然那一期是「没有完整记录」，不出正文）。
        events = [] if live else [
            {"type": "coverage", "at": START - DAY_MS, "table_id": "tblA"},
            {"type": "scan", "at": START + 1000, "table_id": "tblA", "record_id": "in1",
             "post_key": "xhs:one", "negative_checked": True, "hits": []}]
        now = NOW_MS if live else END + DAY_MS // 2
        report = daily_report.aggregate(events, START, END, "tblA", "项目A", as_of_ms=min(now, END))
        return daily_report.present_report(report, snap_item, now,
                                            close_flags={"start": base, "end": end})["text"]

    def test_counts_and_new(self):
        ids = {**{k: [] for k in FIVE}, "no_pin": ["a", "b"], "no_pin_archived": ["c"]}
        base = {"ids": {**{k: [] for k in FIVE}, "no_pin": ["a"], "no_pin_archived": ["c"]}}
        text = self.present({"no_pin": 2, "no_pin_archived": 1}, ids, base)
        self.assertIn("\n置顶掉了 0 条，新出现 0 条。\n"
                      "爆了没置顶（只算小红书）：归档线内 2 条，新出现 1 条；已归档 1 条，新出现 0 条。\n",
                      text)

    def test_missing_column_is_unknown(self):
        text = self.present({"no_pin": None, "no_pin_archived": None})
        self.assertIn("\n爆了没置顶（只算小红书）的条数待核实。\n", text)
        self.assertNotIn("爆了没置顶（只算小红书）：", text)

    def test_first_comparison_after_the_sixth_flag_ships(self):
        """上一次结算是第六样上线之前记的：前五样照常比，第六样新出现写待核实，不报一个跳变。"""
        ids = {**{k: [] for k in FIVE}, "hot": ["a"], "no_pin": ["a", "b"], "no_pin_archived": []}
        base = {"ids": {k: [] for k in FIVE}}
        text = self.present({"hot": 1, "no_pin": 2, "no_pin_archived": 0}, ids, base)
        self.assertIn("爆贴 1 条、大爆 0 条；新出现爆贴 1 条、大爆 0 条。", text)
        self.assertIn("爆了没置顶（只算小红书）：归档线内 2 条，新出现的待核实；"
                      "已归档 0 条，新出现的待核实。", text)

    def test_a_settled_period_recorded_before_the_sixth_flag(self):
        """往期是第六样上线之前结算的：读得出来、不崩，第六样写待核实。"""
        old = {"at": END + 1, "n": {k: 1 for k in FIVE}, "new": {k: 0 for k in FIVE}}
        text = self.present({}, live=False, end=old)
        self.assertIn("\n置顶掉了 1 条，新出现 0 条。\n这一期结算时还没记爆了没置顶。\n", text)
        self.assertNotIn("爆了没置顶（只算小红书）", text, "不是缺列，不写成待核实")


class TestBlankPinState(unittest.TestCase):
    """爆贴的置顶状态还空着（机器还没判过）：爆了没置顶算不进，当期预览单说一句待核实，不让 0 像全清了。"""

    def test_same_number_as_the_strategy_strip(self):
        view = overview()
        line = strategy.build(view, Settings(), now=NOW).projects[0]
        self.assertEqual(summary.report_flags(view.projects[0], Settings())["pin_blank"], 1)
        self.assertEqual(item_of(view)["pin_blank_rows"], line.pin_blank)

    def test_unknown_when_a_column_is_missing(self):
        project = overview().projects[0]
        project.report_pin_available = False
        self.assertIsNone(summary.report_flags(project, Settings())["pin_blank"])

    def test_the_live_report_says_so(self):
        records = [rec("b1", xhs(1), tags=["爆贴"], days=2), rec("b2", xhs(2), tags=["大爆"], days=3),
                   rec("b3", xhs(3), tags=["爆贴"], days=40)]   # 已归档的不算在这一句里
        item = item_of(overview(records))
        report = daily_report.aggregate([], START, END, "tblA", "项目A", as_of_ms=NOW_MS)
        text = daily_report.present_report(report, item, NOW_MS, close_flags={})["text"]
        self.assertIn("爆了没置顶（只算小红书）：归档线内 0 条（另有 2 条置顶状态还空着，待核实）；"
                      "已归档 0 条。", text)
        clean = item_of(overview([rec("p1", xhs(1), tags=["爆贴"], pin="置顶成功", days=2)]))
        text = daily_report.present_report(report, clean, NOW_MS, close_flags={})["text"]
        self.assertIn("爆了没置顶（只算小红书）：归档线内 0 条；已归档 0 条。", text)


class TestCloseRecords(unittest.TestCase):
    """结算那一格：多了两个键；上线后第一次结算不报跳变。"""

    def tick(self, items, *, at, before):
        store = FakeStore({panel_settings.KEY_CLOSE_FLAGS: before})
        projects = mock.Mock()
        projects._store.return_value = store
        projects.settings = Settings()
        closes = panel.PeriodCloses(projects, mock.Mock(snapshot=lambda: {}),
                                    wall=lambda: (at + 60_000) / 1000, log=lambda _: None)
        with mock.patch.object(panel.summary, "snapshot_report", return_value=items):
            self.assertTrue(closes.tick(FakeCache()))
        return closes.get_flags("tblA", at), store

    def test_first_close_after_deploy_then_the_next(self):
        item = item_of(overview())
        before = {"tblA": {str(CLOSE_MS): stored({k: [] for k in FIVE})}}
        first, store = self.tick([item], at=CLOSE_MS + DAY_MS, before=before)
        self.assertEqual(first["n"]["no_pin"], 2)
        self.assertEqual(first["n"]["no_pin_archived"], 1)
        self.assertEqual(sorted(first["ids"]["no_pin"]), ["in1", "in2"])
        self.assertIsNone(first["new"]["no_pin"], "上一次没记这一样：待核实，不报 2 条新出现")
        self.assertIsNone(first["new"]["no_pin_archived"])
        self.assertEqual(first["new"]["hot"], len(item["flag_ids"]["hot"]), "前五样照常比")
        # 再下一次结算：两次都有这一样了，照常比。
        after = store.data[panel_settings.KEY_CLOSE_FLAGS]
        second, _ = self.tick([item], at=CLOSE_MS + 2 * DAY_MS, before=after)
        self.assertEqual((second["new"]["no_pin"], second["new"]["no_pin_archived"]), (0, 0))


class TestStrategyStrip(unittest.TestCase):
    def board(self, base=None, *, settling=False, records=None):
        last = strategy.LastClose(CLOSE_MS, {"tblA": base} if base else {}, settling=settling)
        return strategy.build(overview(records), Settings(), now=NOW, last_close=last)

    def page(self, board):
        return panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())

    def cell(self, html):
        start = html.index("<td class=c-new>") + len("<td class=c-new>")
        return html[start:html.index("</td>", start)]

    def test_only_what_is_new_is_written(self):
        ids = summary.report_flags(overview().projects[0], Settings())["ids"]
        base = stored({**ids, "link_dead": [], "no_pin": ["in1"]})
        board = self.board(base, records=[*rows(), rec("gone", xhs(20), tags=["链接失效"])])
        self.assertEqual(board.projects[0].new["link_dead"], 1)
        html = self.page(board)
        self.assertEqual(self.cell(html), "<span class=bad>失效 1</span>、爆了没置顶（线内） 1")
        self.assertIn("<th>比上次结算新出现</th>", html)
        self.assertNotIn("同日报）</th><th>最近查到", html)
        self.assertIn("和日报当期预览（还没结算的那一期）里「上一期结算后新出现」是同一个数", html)
        self.assertIn("12-07 16:00 结算那一刻没挂着的行", html)

    def test_the_sixth_flag_and_the_list_are_worded_apart(self):
        """第六样只是「无置顶」；项目条上清单①两样合起来（无置顶 + 置顶掉了）的那几处写明「或掉了」，
        同一行里不出现两个意思不一样的「已归档没置顶」。"""
        records = [*rows(), rec("old2", xhs(21), tags=["爆贴"], pin="置顶掉了", days=40),
                   rec("old3", xhs(22), tags=["大爆"], pin="置顶掉了", days=45)]
        ids = summary.report_flags(overview(records).projects[0], Settings())["ids"]
        base = stored({**ids, "no_pin": ["in1", "in2"], "no_pin_archived": []})
        html = self.page(self.board(base, records=records))
        self.assertEqual(self.cell(html), "爆了没置顶（已归档） 1")
        self.assertIn("<span class=strat-also>已归档没置顶或掉了 3</span>", html)
        self.assertNotIn("已归档没置顶 ", html)
        self.assertIn("<b>红字</b>：归档线内有爆了没置顶或置顶掉了的。", html)

    def test_nothing_new_says_so(self):
        ids = summary.report_flags(overview().projects[0], Settings())["ids"]
        self.assertEqual(self.cell(self.page(self.board(stored(ids)))), "没有")

    def test_no_close_is_unknown_not_zero(self):
        html = self.page(self.board(None))
        self.assertEqual(self.cell(html), "<span class=muted>待核实</span>")
        self.assertEqual(self.cell(self.page(self.board(None, settling=True))),
                         "<span class=muted>还在记，稍后再看</span>")
        unwired = strategy.build(overview(), Settings(), now=NOW)
        html = self.page(unwired)
        self.assertEqual(self.cell(html), "<span class=muted>待核实</span>")
        self.assertIn("这个面板没接结算记录", html)

    def test_a_close_from_before_the_sixth_flag(self):
        ids = summary.report_flags(overview().projects[0], Settings())["ids"]
        base = stored({k: ids[k] for k in FIVE})
        self.assertEqual(self.cell(self.page(self.board(base))),
                         "<span class=muted>爆了没置顶待核实</span>")

    def test_json_carries_the_numbers(self):
        ids = summary.report_flags(overview().projects[0], Settings())["ids"]
        payload = json.loads(json.dumps(strategy.board_json(self.board(stored(ids)))))
        self.assertEqual((payload["close_ms"], payload["close_settling"]), (CLOSE_MS, False))
        line = payload["projects"][0]
        self.assertEqual((line["no_pin"], line["no_pin_archived"]), (2, 1))
        self.assertEqual(line["new_since_close"]["no_pin"], 0)
        self.assertNotIn("in1", json.dumps(payload["projects"]), "逐行名单不进 API")


class TestStrategyRoute(unittest.TestCase):
    """真起面板：/api/strategy 用 PeriodCloses 内存里那份上一次结算的名单，不另读飞书、不写。"""

    def test_route_uses_the_last_close_from_memory(self):
        import threading
        import time
        import urllib.error
        import urllib.request

        from tests.test_panel import GOOD_PASSWORD
        from tests.test_strategy import READS, FrozenDatetime, SpyTable

        table = SpyTable(rows())
        cache = panel.Cache(lambda: panel.collect([("项目A", table)], Settings(), {}, now=NOW),
                            ttl=999)
        cache.refresh()
        self.addCleanup(cache.stop)
        # 面板的时钟钉在 NOW：行的日期都按 NOW 造，测试不随真实日期过期。
        frozen = mock.patch.object(panel, "datetime", FrozenDatetime)
        frozen.start()
        self.addCleanup(frozen.stop)
        at = daily_report.last_close_ms(NOW_MS)
        base = stored({k: [] for k in FIVE} | {"no_pin": ["in1"], "no_pin_archived": []})
        # 正好跨过 16:00 也不会挂：两次结算都放同一份。
        store = FakeStore({panel_settings.KEY_CLOSE_FLAGS: {
            "tblA": {str(at): base, str(at + DAY_MS): base}}})
        projects = mock.Mock()
        projects._store.return_value = store
        projects.settings = Settings()
        closes = panel.PeriodCloses(projects)
        closes.load()
        reads = store.reads
        config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0,
                                   cache_seconds=999)
        with mock.patch.object(panel.PanelHandler, "log_message", lambda *a: None):
            server = panel.build_server(config, cache, settings=Settings(),
                                        reports=mock.Mock(closes=closes), host="localhost")
            self.addCleanup(server.server_close)
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                             daemon=True).start()
            self.addCleanup(server.shutdown)
            port = server.server_address[1]
            login = urllib.request.Request(f"http://localhost:{port}/login",
                                           data=b"password=" + GOOD_PASSWORD.encode())

            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *a, **k):
                    return None

            opener = urllib.request.build_opener(NoRedirect)
            with self.assertRaises(urllib.error.HTTPError) as caught:   # 303，不跟过去
                opener.open(login, timeout=5)
            cookie = caught.exception.headers.get("Set-Cookie").split(";")[0]
            before = list(table.method_calls)
            api = urllib.request.Request(f"http://localhost:{port}/api/strategy",
                                         headers={"Cookie": cookie})
            payload = json.loads(opener.open(api, timeout=5).read())
            page = opener.open(urllib.request.Request(
                f"http://localhost:{port}/strategy", headers={"Cookie": cookie}),
                timeout=5).read().decode()
        self.assertIn(payload["close_ms"], (at, at + DAY_MS))
        new = payload["projects"][0]["new_since_close"]
        self.assertEqual((new["no_pin"], new["no_pin_archived"], new["hot"]), (1, 1, 6))
        self.assertIn("<th>比上次结算新出现</th>", page)
        self.assertEqual(table.method_calls, before, "不另读飞书")
        self.assertEqual({c[0] for c in before}, READS)
        self.assertEqual((store.reads, store.writes), (reads, 0), "只看内存，不读不写面板设置")


if __name__ == "__main__":
    unittest.main()
