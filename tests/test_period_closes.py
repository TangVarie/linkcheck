"""每期日报结算时记一笔各项目的负面处置数，工作台指标卡的「比上一期」靠它（2026-11-11）。"""

from tests import run_node_program
import json
import shutil
import subprocess
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from xhsearch import daily_report, panel, panel_settings, panel_view
from xhsearch.config import Settings

TZ = timezone(timedelta(hours=8))
CLOSE = datetime(2026, 11, 10, 16, tzinfo=TZ)
CLOSE_MS = int(CLOSE.timestamp() * 1000)
DAY_MS = 86_400_000


class FakeStore:
    def __init__(self, data=None):
        self.data = {} if data is None else data
        self.reads = self.writes = 0

    def get_json(self, key, default):
        self.reads += 1
        return json.loads(json.dumps(self.data.get(key, default)))

    def update_json(self, key, change, default):
        self.writes += 1
        self.data[key] = change(json.loads(json.dumps(self.data.get(key, default))))
        return self.data[key]


class FakeCache:
    def __init__(self, error=""):
        self.refreshes = 0
        self.error = error

    def refresh(self):
        self.refreshes += 1

    def snapshot(self):
        return object(), self.error, 0.0


def item(table_id, *, available=True, checked=62, negative=10, pending=0, processing=3,
         resolved=7):
    return {"table_id": table_id, "available": available, "window_checked_posts": checked,
            "negative_posts": negative,
            "post_states": {"pending": pending, "processing": processing, "resolved": resolved}}


class TestLastClose(unittest.TestCase):
    def test_the_boundary_is_1600_beijing(self):
        at = lambda *a: int(datetime(*a, tzinfo=TZ).timestamp() * 1000)   # noqa: E731
        self.assertEqual(daily_report.last_close_ms(at(2026, 11, 10, 15, 59)), CLOSE_MS - DAY_MS)
        self.assertEqual(daily_report.last_close_ms(at(2026, 11, 10, 16, 0)), CLOSE_MS)
        self.assertEqual(daily_report.last_close_ms(at(2026, 11, 11, 0, 5)), CLOSE_MS)


class TestPeriodCloses(unittest.TestCase):
    def make(self, minutes_after_close, stored=None):
        self.store = FakeStore({panel_settings.KEY_CLOSES: stored} if stored else None)
        projects = mock.Mock()
        projects._store.return_value = self.store
        projects.settings = Settings()
        self.clock = [(CLOSE + timedelta(minutes=minutes_after_close)).timestamp()]
        self.logs = []
        return panel.PeriodCloses(projects, mock.Mock(snapshot=lambda: {}),
                                  wall=lambda: self.clock[0], log=self.logs.append)

    def tick(self, closes, cache, items):
        with mock.patch.object(panel.summary, "snapshot_report", return_value=items) as report:
            done = closes.tick(cache)
        return done, report

    def test_records_once_right_after_the_close_without_anyone_watching(self):
        closes, cache = self.make(1), FakeCache()
        done, report = self.tick(closes, cache, [item("tblA"), item("tblB", available=False)])
        self.assertTrue(done)
        self.assertEqual(cache.refreshes, 1, "没人开着面板也要自己取一趟数")
        self.assertEqual(report.call_args.args[3:5], (CLOSE_MS - DAY_MS, CLOSE_MS),
                         "「已检查」数的是刚结算的这一期")
        record = closes.get("tblA", CLOSE_MS)
        self.assertEqual({k: record[k] for k in ("checked", "negative", "pending",
                                                 "processing", "resolved")},
                         {"checked": 62, "negative": 10, "pending": 0, "processing": 3,
                          "resolved": 7})
        self.assertIsNone(closes.get("tblB", CLOSE_MS), "读不出来的表不记，不拿空数冒充")
        self.assertTrue(closes.settling(CLOSE_MS, int(self.clock[0] * 1000)), "有表没读成，还没记完")
        self.clock[0] += 60
        done, _ = self.tick(closes, cache, [item("tblA", pending=9), item("tblB", negative=4)])
        self.assertTrue(done, "上一分钟没读成的表这一分钟读得到了：补记")
        self.assertEqual(closes.get("tblA", CLOSE_MS)["pending"], 0, "已记的表不重写")
        self.assertEqual(closes.get("tblB", CLOSE_MS)["negative"], 4)
        self.assertEqual((cache.refreshes, self.store.writes), (2, 2))
        self.clock[0] += 60
        self.assertFalse(self.tick(closes, cache, [item("tblA"), item("tblB")])[0])
        self.assertEqual((cache.refreshes, self.store.writes), (2, 2), "每张表一期只记一次，记全了不再取数")

    def test_too_late_is_not_the_closing_number(self):
        closes, cache = self.make(panel.PeriodCloses.GRACE_SECONDS // 60 + 1), FakeCache()
        done, _ = self.tick(closes, cache, [item("tblA")])
        self.assertFalse(done)
        self.assertEqual(cache.refreshes, 0, "面板停过、晚了一个多小时：这一期宁可没有基准")
        self.assertIsNone(closes.get("tblA", CLOSE_MS))

    def test_a_restart_does_not_record_the_same_close_twice(self):
        stored = {"tblA": {str(CLOSE_MS): {"at": CLOSE_MS + 1, "negative": 10, "pending": 0,
                                           "processing": 3, "resolved": 7, "checked": 62}}}
        closes, cache = self.make(5, stored), FakeCache()
        self.store.data[panel_settings.KEY_CLOSE_FLAGS] = {
            "tblA": {str(CLOSE_MS): {"at": CLOSE_MS + 1, "n": {}, "new": None}}}
        done, _ = self.tick(closes, cache, [item("tblA", pending=9)])
        self.assertFalse(done)
        self.assertEqual((cache.refreshes, self.store.writes), (1, 0),
                         "重启后不知道上一个进程记全了没有：读一趟，记过的表不重写")
        self.assertEqual(closes.get("tblA", CLOSE_MS)["pending"], 0)
        self.clock[0] += 60
        self.assertFalse(self.tick(closes, cache, [item("tblA", pending=9)])[0])
        self.assertEqual((cache.refreshes, self.store.writes), (1, 0), "看过一趟都记全了就停")

    def test_a_restart_after_a_partial_read_fills_in_the_missing_table(self):
        """上一个进程只记下了一部分表就重启了：剩下的表宽限内照样补上。"""
        stored = {"tblA": {str(CLOSE_MS): {"at": CLOSE_MS + 1, "negative": 10, "pending": 0,
                                           "processing": 3, "resolved": 7, "checked": 62}}}
        closes, cache = self.make(5, stored), FakeCache()
        done, _ = self.tick(closes, cache, [item("tblA", pending=9), item("tblB", negative=4)])
        self.assertTrue(done)
        self.assertEqual(closes.get("tblA", CLOSE_MS)["pending"], 0, "已记的表不重写")
        self.assertEqual(closes.get("tblB", CLOSE_MS)["negative"], 4)

    def test_a_table_that_never_reads_stops_after_a_few_tries(self):
        """某张表一直读不到（权限掉了之类）：不能宽限内每分钟整表重读一趟，读满几趟就停。"""
        closes, cache = self.make(1), FakeCache()
        self.assertTrue(self.tick(closes, cache, [item("tblA"), item("tblB", available=False)])[0])
        for _ in range(panel.PeriodCloses.MAX_PARTIAL_READS - 1):
            self.clock[0] += 60
            self.assertFalse(self.tick(closes, cache, [item("tblA"),
                                                       item("tblB", available=False)])[0])
        self.assertEqual(cache.refreshes, panel.PeriodCloses.MAX_PARTIAL_READS)
        self.assertFalse(closes.settling(CLOSE_MS, int(self.clock[0] * 1000)), "停了就算记完")
        self.assertTrue(any("不再重试" in line for line in self.logs))
        self.clock[0] += 60
        self.tick(closes, cache, [item("tblA"), item("tblB")])
        self.assertEqual(cache.refreshes, panel.PeriodCloses.MAX_PARTIAL_READS, "停了就不再取数")
        self.assertIsNone(closes.get("tblB", CLOSE_MS))
        self.assertEqual(self.store.writes, 1)

    def test_whole_read_failures_do_not_use_up_the_partial_tries(self):
        """整趟读失败（cache 报错）照旧宽限内每分钟重试，不算进「有表没读成」的次数。"""
        closes, cache = self.make(1), FakeCache(error="FeishuError: boom")
        for _ in range(panel.PeriodCloses.MAX_PARTIAL_READS + 1):
            self.assertFalse(self.tick(closes, cache, [item("tblA")])[0])
            self.clock[0] += 60
        cache.error = ""
        self.assertTrue(self.tick(closes, cache, [item("tblA")])[0])
        self.assertIsNotNone(closes.get("tblA", CLOSE_MS))

    def test_a_failed_read_is_retried_next_minute(self):
        closes, cache = self.make(1), FakeCache(error="FeishuError: boom")
        self.assertFalse(self.tick(closes, cache, [item("tblA")])[0])
        self.assertEqual(self.store.writes, 0, "读表失败时手上是上一份旧快照，不记")
        cache.error = ""
        self.clock[0] += 60
        self.assertTrue(self.tick(closes, cache, [item("tblA")])[0])

    def test_old_closes_are_dropped_and_others_kept(self):
        old = CLOSE_MS - (panel.PeriodCloses.KEEP_DAYS + 1) * DAY_MS
        stored = {"tblA": {str(old): {"negative": 1}, str(CLOSE_MS - DAY_MS): {"negative": 2}},
                  "tblGone": {str(old): {"negative": 3}}}
        closes, cache = self.make(1, stored), FakeCache()
        self.assertTrue(self.tick(closes, cache, [item("tblA")])[0])
        saved = self.store.data[panel_settings.KEY_CLOSES]
        self.assertEqual(sorted(saved), ["tblA"])
        self.assertEqual(sorted(saved["tblA"]), [str(CLOSE_MS - DAY_MS), str(CLOSE_MS)])

    def test_a_full_cell_drops_the_oldest_closes_not_the_new_one(self):
        """二十几个项目 × 35 天会超过飞书一格 10 万字：超了整笔写不进去，基准从此断掉。"""
        stored = {f"tbl{i}": {str(CLOSE_MS - d * DAY_MS): {"negative": d, "pending": 0,
                                                           "processing": 0, "resolved": d}
                              for d in range(1, 6)} for i in range(4)}
        closes, cache = self.make(1, stored), FakeCache()
        with mock.patch.object(panel.PeriodCloses, "MAX_CHARS", 900):
            self.assertTrue(self.tick(closes, cache, [item(f"tbl{i}") for i in range(4)])[0])
        saved = self.store.data[panel_settings.KEY_CLOSES]
        self.assertLessEqual(len(json.dumps(saved, ensure_ascii=False)), 900)
        for per in saved.values():
            self.assertIn(str(CLOSE_MS), per, "刚记的这一期不丢")
            self.assertNotIn(str(CLOSE_MS - 5 * DAY_MS), per, "从最早的一期丢起")
        self.assertIsNotNone(closes.get("tbl0", CLOSE_MS))

    def test_settling_until_loaded_and_recorded_or_past_the_grace(self):
        """日报靠它分「还在记」和「没记下」：面板刚起来没读进来、刚结算还没记好，都不算没记下。"""
        closes, cache = self.make(1), FakeCache()
        now = int(self.clock[0] * 1000)
        self.assertTrue(closes.settling(CLOSE_MS - DAY_MS, now), "还没读进来，哪一期都说不准")
        closes.load()
        self.assertTrue(closes.settling(CLOSE_MS, now), "刚结算、这一期还没记")
        self.assertFalse(closes.settling(CLOSE_MS - DAY_MS, now), "上一期早过了宽限：没有就是没记下")
        self.assertTrue(self.tick(closes, cache, [item("tblA")])[0])
        self.assertFalse(closes.settling(CLOSE_MS, now), "记好了")
        self.assertEqual(self.store.reads, 2, "只在 load 读一次，不为它等飞书")

    def test_get_never_reads_feishu(self):
        closes = self.make(1)
        self.assertIsNone(closes.get("tblA", CLOSE_MS))
        self.assertEqual(self.store.reads, 0, "出页面的请求不为它等飞书")

    def test_a_failing_tick_does_not_kill_the_thread(self):
        closes = self.make(1)
        stop = mock.Mock()
        stop.is_set.side_effect = [False, True]
        with mock.patch.object(closes, "tick", side_effect=RuntimeError("boom")):
            closes.run(FakeCache(), stop)
        self.assertIn("boom", self.logs[0])


def flagged(table_id, ids=None, *, negative=True):
    """snapshot_report 的一项，带着待确认、风控中、爆贴、大爆、置顶掉了的名单。"""
    ids = {"link_dead": [], "risk": [], "hot": [], "super_hot": [], "pin_lost": [],
           **(ids or {})}
    out = item(table_id)
    if not negative:
        out["negative_posts"] = None
    out.update(flag_ids=ids, flags={k: None if v is None else len(v) for k, v in ids.items()})
    return out


class TestCloseFlags(unittest.TestCase):
    """每期结算时也记五样的数和名单，日报正文「上一期结算后新出现几条」靠它（2026-12-07）。"""

    make = TestPeriodCloses.make
    tick = TestPeriodCloses.tick

    def saved(self):
        return self.store.data[panel_settings.KEY_CLOSE_FLAGS]

    def test_counts_and_names_are_kept_and_the_first_close_has_no_new(self):
        closes, cache = self.make(1), FakeCache()
        self.assertTrue(self.tick(closes, cache, [flagged("tblA", {"hot": ["r1", "r2"]})])[0])
        record = closes.get_flags("tblA", CLOSE_MS)
        self.assertEqual(record["n"]["hot"], 2)
        self.assertEqual(record["ids"]["hot"], ["r1", "r2"])
        self.assertIsNone(record["new"], "上一次结算没记下名单：新出现待核实，不当成全是新的")
        self.assertEqual(self.store.writes, 2, "处置数和五样各一格")

    def test_new_is_this_close_minus_the_previous_close(self):
        before = {"tblA": {str(CLOSE_MS - DAY_MS): {
            "at": 1, "n": {}, "new": None,
            "ids": {"link_dead": ["r1"], "risk": [], "hot": ["r2"], "super_hot": [],
                    "pin_lost": None}}}}
        closes, cache = self.make(1), FakeCache()
        self.store.data[panel_settings.KEY_CLOSE_FLAGS] = before
        self.tick(closes, cache, [flagged("tblA", {"link_dead": ["r1", "r3", "r4"],
                                                   "hot": [], "pin_lost": ["r5"]})])
        new = closes.get_flags("tblA", CLOSE_MS)["new"]
        self.assertEqual(new["link_dead"], 2, "r3、r4 是新出现的，r1 上一期就在")
        self.assertEqual(new["hot"], 0, "摘掉了的不算负的")
        self.assertIsNone(new["pin_lost"], "上一次那一列读不到：这一样待核实")

    def test_names_are_kept_for_the_last_two_closes_only(self):
        older = CLOSE_MS - 2 * DAY_MS
        stored = {"tblA": {str(older): {"at": 1, "n": {"hot": 1}, "new": None,
                                        "ids": {"hot": ["r1"]}},
                           str(CLOSE_MS - DAY_MS): {"at": 2, "n": {"hot": 1}, "new": None,
                                                    "ids": {"hot": ["r1"]}}}}
        closes, cache = self.make(1), FakeCache()
        self.store.data[panel_settings.KEY_CLOSE_FLAGS] = stored
        self.tick(closes, cache, [flagged("tblA", {"hot": ["r1"]})])
        per = self.saved()["tblA"]
        self.assertNotIn("ids", per[str(older)])
        self.assertEqual(per[str(older)]["n"], {"hot": 1}, "更早的只留数")
        self.assertIn("ids", per[str(CLOSE_MS - DAY_MS)])
        self.assertIn("ids", per[str(CLOSE_MS)])

    def test_a_failed_second_write_is_retried_alone_next_minute(self):
        """负面数那一格写成了、五样那一格飞书报错：不能当这一期记过了。下一分钟只补五样，
        不然这一期日报写「没记下」，下一期的新出现也跟着待核实。"""
        closes, cache = self.make(1), FakeCache()
        update, failures = self.store.update_json, [RuntimeError("飞书限流")]

        def flaky(key, change, default):
            if key == panel_settings.KEY_CLOSE_FLAGS and failures:
                raise failures.pop()
            return update(key, change, default)

        self.store.update_json = flaky
        with self.assertRaises(RuntimeError):
            self.tick(closes, cache, [flagged("tblA", {"link_dead": ["r1"]})])
        self.assertIsNotNone(closes.get("tblA", CLOSE_MS))
        self.assertIsNone(closes.get_flags("tblA", CLOSE_MS))
        self.clock[0] += 60
        again = flagged("tblA", {"link_dead": ["r1"]})
        again["post_states"]["pending"] = 9
        self.assertTrue(self.tick(closes, cache, [again])[0])
        self.assertEqual(closes.get_flags("tblA", CLOSE_MS)["ids"]["link_dead"], ["r1"])
        self.assertEqual(closes.get("tblA", CLOSE_MS)["pending"], 0, "写成了的那一格不重写")
        self.assertEqual(self.store.writes, 2)
        self.clock[0] += 60
        self.assertFalse(self.tick(closes, cache, [again])[0])
        self.assertEqual(cache.refreshes, 2, "两格都在了，不再取数")

    def test_a_table_read_failure_on_the_retry_minute_keeps_retrying(self):
        """五样那一格写失败，下一分钟又读不到表（限流时写失败和读失败常一起来）：那一格空着
        不等于没有可记的，不能停；再下一分钟表读得到了就补上。"""
        closes, cache = self.make(1), FakeCache()
        update, failures = self.store.update_json, [RuntimeError("飞书限流")]

        def flaky(key, change, default):
            if key == panel_settings.KEY_CLOSE_FLAGS and failures:
                raise failures.pop()
            return update(key, change, default)

        self.store.update_json = flaky
        with self.assertRaises(RuntimeError):
            self.tick(closes, cache, [flagged("tblA", {"link_dead": ["r1"]})])
        self.clock[0] += 60
        self.assertFalse(self.tick(closes, cache, [item("tblA", available=False)])[0])
        self.assertNotEqual(closes._recorded, CLOSE_MS, "表没读成，不算记完")
        self.assertTrue(closes.settling(CLOSE_MS, int(self.clock[0] * 1000)))
        self.clock[0] += 60
        self.assertTrue(self.tick(closes, cache, [flagged("tblA", {"link_dead": ["r1"]})])[0])
        self.assertEqual(closes.get_flags("tblA", CLOSE_MS)["ids"]["link_dead"], ["r1"])

    def test_a_partial_read_is_filled_in_next_minute_for_both_cells(self):
        """16:00 刚过，一张表读成了、另一张飞书限流没读成：读成的先记，下一分钟只给没读成的
        那张补记两格；读成的那张不重写，它的「新出现」也不重算。"""
        closes, cache = self.make(1), FakeCache()
        first = [flagged("tblA", {"hot": ["r1"]}), flagged("tblB", {"hot": ["r2"]})]
        first[1]["available"] = False
        self.assertTrue(self.tick(closes, cache, first)[0])
        self.assertIsNotNone(closes.get_flags("tblA", CLOSE_MS))
        self.assertIsNone(closes.get("tblB", CLOSE_MS))
        self.assertIsNone(closes.get_flags("tblB", CLOSE_MS))
        self.assertNotEqual(closes._recorded, CLOSE_MS, "有表没读成，不算记完")
        self.clock[0] += 60
        again = [flagged("tblA", {"hot": ["r1", "r9"]}), flagged("tblB", {"hot": ["r2"]})]
        self.assertTrue(self.tick(closes, cache, again)[0])
        self.assertEqual(closes.get_flags("tblA", CLOSE_MS)["ids"]["hot"], ["r1"], "已记的表不重写")
        self.assertEqual(closes.get_flags("tblB", CLOSE_MS)["ids"]["hot"], ["r2"])
        self.assertIsNotNone(closes.get("tblB", CLOSE_MS))
        self.assertEqual(closes._recorded, CLOSE_MS)
        self.assertEqual(self.store.writes, 4)

    def test_one_cell_kept_and_nothing_for_the_other_stops_retrying(self):
        stored = {"tblA": {str(CLOSE_MS): {"at": CLOSE_MS + 1, "negative": 10, "pending": 0,
                                           "processing": 3, "resolved": 7, "checked": 62}}}
        closes, cache = self.make(5, stored), FakeCache()
        self.assertFalse(self.tick(closes, cache, [item("tblA")])[0], "表里没有五样的列")
        self.clock[0] += 60
        self.assertFalse(self.tick(closes, cache, [item("tblA")])[0])
        self.assertEqual((cache.refreshes, self.store.writes), (1, 0), "看过一次没有可记的就停")

    def test_recorded_even_without_the_negative_column(self):
        closes, cache = self.make(1), FakeCache()
        self.assertTrue(self.tick(closes, cache, [flagged("tblA", negative=False)])[0])
        self.assertIsNone(closes.get("tblA", CLOSE_MS), "负面数读不到不记")
        self.assertIsNotNone(closes.get_flags("tblA", CLOSE_MS), "五样分开判，「流量状态」在就记")

    def test_a_full_cell_drops_old_closes_then_the_longest_names(self):
        stored = {f"tbl{i}": {str(CLOSE_MS - d * DAY_MS): {"at": d, "n": {"hot": d}, "new": None}
                              for d in range(1, 4)} for i in range(2)}
        closes, cache = self.make(1), FakeCache()
        self.store.data[panel_settings.KEY_CLOSE_FLAGS] = stored
        big = flagged("tbl0", {"hot": [f"rec{n:05d}" for n in range(60)]})
        with mock.patch.object(panel.PeriodCloses, "MAX_CHARS", 900):
            self.tick(closes, cache, [big, flagged("tbl1", {"hot": ["r1"]})])
        saved = self.saved()
        self.assertLessEqual(len(json.dumps(saved, ensure_ascii=False)), 900)
        self.assertEqual(sorted(saved["tbl0"]), [str(CLOSE_MS)], "先从最早的期丢起")
        self.assertIsNone(saved["tbl0"][str(CLOSE_MS)]["ids"], "还超：丢名单最长的那个项目的名单")
        self.assertEqual(saved["tbl0"][str(CLOSE_MS)]["n"]["hot"], 60, "数还在")
        self.assertEqual(saved["tbl1"][str(CLOSE_MS)]["ids"]["hot"], ["r1"])
        # 下一期它的「新出现」只能待核实，不拿空名单当基准报成全是新的。
        self.clock[0] += DAY_MS / 1000
        self.tick(closes, cache, [big])
        self.assertIsNone(closes.get_flags("tbl0", CLOSE_MS + DAY_MS)["new"])


class TestReportCarriesTheCloses(unittest.TestCase):
    def test_each_report_gets_the_close_it_started_from(self):
        from tests.test_panel_workflow import NOW, overview, todo
        projects = mock.Mock()
        projects.settings = Settings()
        reports = panel.DailyReports(projects, journal=mock.Mock(read_window=lambda *a: []),
                                     wall=lambda: NOW.timestamp())
        self.assertNotIn("closes", reports.get(overview(todo()))["reports"][0], "没接就不带")
        reports.closes = mock.Mock()
        reports.closes.get.side_effect = lambda table_id, ms: {"at": ms, "pending": 1}
        shown = reports.get(overview(todo()))["reports"][0]
        window = shown["window"]
        self.assertEqual(shown["closes"]["start"]["at"], window["start_ms"])
        self.assertTrue(shown["closes"]["latest"])

    def test_the_just_settled_period_still_counts_as_the_latest(self):
        """16 点到零点之间默认打开的是刚结算的那一期（运营正是这会儿来看）：present_report
        已经把它标成「不是当前窗口」了，处置数的变化却还得显示。再早一期就不比了。"""
        from tests.test_panel_workflow import overview, todo
        projects = mock.Mock()
        projects.settings = Settings()
        clock = [datetime(2026, 11, 10, 16, 58, tzinfo=TZ).timestamp()]
        reports = panel.DailyReports(projects, journal=mock.Mock(read_window=lambda *a: []),
                                     wall=lambda: clock[0])
        reports.closes = mock.Mock()
        reports.closes.get.return_value = None
        settled = reports.get(overview(todo()), date="2026-11-10")["reports"][0]
        self.assertTrue(settled["window"]["complete"])
        self.assertFalse(settled["current_snapshot"]["window_is_current"])
        self.assertTrue(settled["closes"]["latest"])
        older = reports.get(overview(todo()), date="2026-11-09")["reports"][0]
        self.assertFalse(older["closes"]["latest"])


class TestReportTextUsesTheCloseFlags(unittest.TestCase):
    """日报正文的「上一期结算后新出现几条」：当期拿此刻的名单减本期开始那次结算的名单，
    已结算的期用本期截止那次结算记下的数。逐行名单不进 API 响应。"""

    def setUp(self):
        from tests.test_panel_workflow import NOW
        self.now = NOW
        self.start, self.end = daily_report.window_for_date(NOW.date())
        projects = mock.Mock()
        projects.settings = Settings()
        projects._store.return_value = FakeStore({panel_settings.KEY_CLOSE_FLAGS: {"tblA": {
            str(self.start): {"at": self.start, "n": {"link_dead": 1, "risk": 0, "hot": 1,
                                                      "super_hot": 0, "pin_lost": 0},
                              "new": {"link_dead": 1, "risk": 0, "hot": 0, "super_hot": 0,
                                      "pin_lost": 0},
                              "ids": {"link_dead": ["gone"], "risk": [], "hot": ["r1"],
                                      "super_hot": [], "pin_lost": []}}}}})
        self.journal = mock.Mock(read_window=lambda *a: [])
        self.reports = panel.DailyReports(projects, journal=self.journal,
                                          wall=lambda: NOW.timestamp())
        self.reports.closes = panel.PeriodCloses(projects)
        self.reports.closes.load()

    def overview(self):
        from xhsearch import summary
        rows = [summary.ReportRow(record_id=r, post_key=f"xhs:{r}", last_checked_ms=None,
                                  successfully_checked=False, negative_found=False,
                                  negative_digest_count=0, negative_count_lower_bound=False,
                                  tags=list(tags))
                for r, tags in (("r1", ["爆贴"]), ("r2", ["爆贴"]), ("r3", ["大爆"]))]
        return summary.Overview(projects=[summary.ProjectSnapshot(
            label="项目甲", app_token="baseA", table_id="tblA", report_rows=rows)])

    def test_the_live_period_counts_what_appeared_since_the_last_close(self):
        payload = self.reports.get(self.overview())
        text = payload["reports"][0]["text"].split("\n")
        self.assertEqual(text[1], "此刻待确认 0 条、风控中 0 条；上一期结算后新出现失效 0 条、风控 0 条。")
        self.assertEqual(text[2], "爆贴 2 条、大爆 1 条；新出现爆贴 1 条、大爆 1 条。")
        self.assertEqual(text[3], "置顶掉了 0 条，新出现 0 条。")
        serialized = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("flag_ids", serialized, "逐行名单只在服务端用")
        self.assertNotIn('"ids"', serialized)

    def test_before_the_closes_are_read_it_says_still_recording(self):
        """面板刚起来，记下的还没读进内存：不能说上一期结算时没记下。"""
        self.reports.closes = panel.PeriodCloses(self.reports.projects)
        text = self.reports.get(self.overview())["reports"][0]["text"]
        self.assertIn("面板还在记上一期结算时的名单，新出现几条稍后再看。", text)
        self.assertNotIn("没记下", text)

    def test_a_settled_period_uses_the_numbers_kept_at_its_close(self):
        old_start, _ = daily_report.window_for_date("2026-10-27")
        self.journal.read_window = lambda *a: [
            {"type": "coverage", "at": old_start - 3 * DAY_MS, "table_id": "tblA"},
            *({"type": "scan", "at": at, "table_id": "tblA", "record_id": "r1",
               "post_key": "xhs:r1", "negative_checked": True, "hits": []}
              for at in (old_start + 1000, old_start - DAY_MS + 1000))]
        shown = self.reports.get(self.overview(), date="2026-10-27")["reports"][0]
        self.assertEqual(shown["display_mode"], "journal")
        lines = shown["text"].split("\n")
        self.assertEqual(lines[1], "结算时待确认 1 条、风控中 0 条；上一期结算后新出现失效 1 条、风控 0 条。")
        self.assertEqual(lines[2], "爆贴 1 条、大爆 0 条；新出现爆贴 0 条、大爆 0 条。",
                         "不拿此刻的 2 条爆贴冒充结算时的数")
        older = self.reports.get(self.overview(), date="2026-10-26")["reports"][0]
        self.assertEqual(older["display_mode"], "journal")
        self.assertEqual(older["text"].split("\n")[1],
                         "这一期结算时面板没记下失效、爆贴、置顶掉了、爆了没置顶的数。")


@unittest.skipUnless(shutil.which("node"), "浏览器脚本行为检查需要 Node")
class TestDeltaChips(unittest.TestCase):
    def render(self, reports):
        start = panel_view._SCRIPT.index("  function renderReports(){")
        end = panel_view._SCRIPT.index("  function loadReports(poll){", start)
        script = """
var values = {}, nodes = {};
var document = {
  getElementById:function(id){ return nodes[id] || (nodes[id] = {
    textContent:'', appendChild:function(child){} }); },
  createElement:function(){ return {textContent:''}; }
};
var reportLoaded = true;
function setText(id, value){ values[id] = String(value); }
function chinaTime(){ return '11/09 16:00'; }
function composeReport(){}
var currentReports = REPORT;
FUNCTION
renderReports();
var classes = {};
Object.keys(nodes).forEach(function(k){ if (nodes[k].className) classes[k] = nodes[k].className; });
process.stdout.write(JSON.stringify({values: values, classes: classes}));
""".replace("REPORT", json.dumps(reports, ensure_ascii=False)).replace(
            "FUNCTION", panel_view._SCRIPT[start:end])
        result = run_node_program(script)
        return json.loads(result.stdout)

    def report(self, *, states, before=None, complete=False, current=True,
               latest=True, checked=62):
        # 后端给的形状：结算了的期 complete=True 而 window_is_current=False，两个不会同时为真。
        closes = {"start": before, "latest": latest}
        return {"label": "TUGE", "display_mode": "snapshot", "scanned_posts": 0,
                "closes": closes,
                "window": {"start_ms": 1, "end_ms": 2, "complete": complete,
                           "coverage_started_at_ms": None, "coverage_complete": False},
                "current_snapshot": {"available": True, "window_is_current": current,
                                     "window_checked_posts": checked,
                                     "negative_posts": sum(states.values()),
                                     "negative_comments": None, "post_states": states}}

    BEFORE = {"checked": 54, "negative": 10, "pending": 1, "processing": 4, "resolved": 5}

    def test_changes_since_the_previous_close(self):
        out = self.render([self.report(states={"pending": 0, "processing": 3, "resolved": 7},
                                       before=self.BEFORE)])
        values, classes = out["values"], out["classes"]
        self.assertEqual(values["metricNegativeDelta"], "↓ 比上一期少 2")
        self.assertEqual(classes["metricNegativeDelta"], "metric-delta good")
        self.assertEqual(values["metricPendingDelta"], "↓ 少 1")
        self.assertEqual(values["metricProcessingDelta"], "↓ 少 1")
        self.assertEqual(classes["metricProcessingDelta"], "metric-delta",
                         "正在处理变少不说明好坏：可能处理完了，也可能退回待处理")
        self.assertEqual(values["metricResolvedDelta"], "↑ 多 2")
        self.assertEqual(classes["metricResolvedDelta"], "metric-delta good")
        self.assertNotIn("metricCheckedDelta", values, "「已检查」不比：页面上的数和结算时记的不是一个口径")
        self.assertIn("数字后面的变化是和上一期结算时（11/09 16:00）比", values["workSummary"])

    def test_getting_worse_is_red_and_no_change_says_so(self):
        out = self.render([self.report(states={"pending": 3, "processing": 4, "resolved": 5},
                                       before=self.BEFORE)])
        self.assertEqual(out["values"]["metricNegativeDelta"], "↑ 比上一期多 2")
        self.assertEqual(out["classes"]["metricNegativeDelta"], "metric-delta bad")
        self.assertEqual(out["values"]["metricProcessingDelta"], "持平")
        self.assertEqual(out["values"]["metricResolvedDelta"], "持平")

    def test_the_just_settled_period_is_compared_and_older_ones_are_not(self):
        states = {"pending": 0, "processing": 3, "resolved": 7}
        out = self.render([self.report(states=states, before=self.BEFORE,
                                       complete=True, current=False)])
        self.assertEqual(out["values"]["metricNegativeDelta"], "↓ 比上一期少 2",
                         "刚结算的这一期（16 点后来看）处置数照样和上一期比")
        older = self.render([self.report(states=states, before=self.BEFORE,
                                         complete=True, current=False, latest=False)])["values"]
        self.assertEqual(older["metricNegativeDelta"], "", "更早的期：此刻的处置数不和当时比")

    def test_no_baseline_means_no_chip(self):
        states = {"pending": 0, "processing": 3, "resolved": 7}
        for reports in (
                [self.report(states=states)],                                  # 没记过
                [self.report(states=states, before=self.BEFORE),               # 两个项目缺一个
                 self.report(states=states)],
                [self.report(states=states, before=self.BEFORE, current=False,     # 历史时段
                             latest=False)]):
            values = self.render(reports)["values"]
            for name in ("metricNegativeDelta", "metricPendingDelta", "metricProcessingDelta",
                         "metricResolvedDelta"):
                self.assertEqual(values[name], "", name)
            self.assertNotIn("和上一期结算时", values["workSummary"])


if __name__ == "__main__":
    unittest.main()
