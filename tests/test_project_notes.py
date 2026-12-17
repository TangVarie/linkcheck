"""「项目要事」表（飞轮更新第 1 步）：读格子的纯函数（project_notes）、建表（manual_numbers.create_notes）、
和搜索指数同一趟的后台读（manual_numbers.Feed.notes_view）、监控面板那一小块（period_view.notes_section）。

全部离线，飞书全是假的（tests/test_manual_numbers.py 那几个）。表里的字都是编的（DEMO、「示例节点一」这种）。
钉的是：每种写法怎么读、每种读不懂怎么点名（从不照抄「内容」）、给策略页的几个小查询的边界；
建表只在搜索指数那个 base 里、正好 7 列（6 列 + 附件）5 个选项、不建 base、不开权限、从不删表；
表没建时后台一个请求都不多发；读挂了、缺列、被删了各说各的，不连累搜索指数那一份。
"""

import ast
import json
import pathlib
import unittest
from datetime import date, datetime, timedelta, timezone

from xhsearch import board, feishu, manual_numbers as mn, panel_settings, period_view
from xhsearch import project_notes as pn
from tests.test_manual_numbers import LOC, PLAN, Clock, FakeTable, FakeWorkspace, MemoryStore, quiet

TODAY = date(2026, 12, 11)
# 北京时间 2026-12-11 14:00。
NOW_MS = int(datetime(2026, 12, 11, 6, 0, tzinfo=timezone.utc).timestamp() * 1000)
LABELS = ["DEMO_phase2", "DEMO2-1"]
BASE = "https://demo.example.cn"


def row(n=1, **cells):
    """一行（默认是一条读得懂的节点）。传 None 的列就是那一格空着。"""
    found = {"record_id": f"rec{n}", "日期": "2026-12-20", "项目代号": "DEMO", "类别": "节点",
             "内容": "示例节点一", "目标": "", "链接": ""}
    found.update(cells)
    return {k: ("" if v is None else v) for k, v in found.items()}


def note(day, kind="节点", code="DEMO", n=1, text="示例内容", target=None):
    return pn.Note(row=n, record_id=f"rec{n}", day=day, code=code, kind=kind, text=text, target=target)


# ---------- 一格一格读 ----------


class TestParseDay(unittest.TestCase):
    def test_full_dates_take_the_same_shapes_as_the_search_index_table(self):
        for text in ("2026-12-20", "2026/12/20", "2026.12.20", "2026年12月20日", "20261220",
                     "２０２６－１２－２０", " 2026-12-20 ", "2026-12-20\n"):
            with self.subTest(text=text):
                self.assertEqual(pn.parse_day(text, TODAY), date(2026, 12, 20))

    def test_a_date_column_gives_milliseconds_read_in_beijing_time(self):
        # 2026-12-19 16:30 UTC = 北京时间 12-20 00:30。
        ms = int(datetime(2026, 12, 19, 16, 30, tzinfo=timezone.utc).timestamp() * 1000)
        self.assertEqual(pn.parse_day(ms, TODAY), date(2026, 12, 20))

    def test_month_day_for_nodes_and_metrics_is_the_nearest_year(self):
        for kind in ("节点", "指标", ""):
            with self.subTest(kind=kind):
                self.assertEqual(pn.parse_day("12-20", TODAY, kind), date(2026, 12, 20))
                self.assertEqual(pn.parse_day("01-05", TODAY, kind), date(2027, 1, 5), "跨年的节点算明年")
                self.assertEqual(pn.parse_day("12/01", TODAY, kind), date(2026, 12, 1), "刚过去的截止日")
                self.assertEqual(pn.parse_day("12月20日", TODAY, kind), date(2026, 12, 20))
                self.assertEqual(pn.parse_day("12.20", TODAY, kind), date(2026, 12, 20))

    def test_month_day_for_logged_kinds_is_today_or_before(self):
        for kind in ("方向", "知识", "发现"):
            with self.subTest(kind=kind):
                self.assertEqual(pn.parse_day("12-11", TODAY, kind), TODAY)
                self.assertEqual(pn.parse_day("12-10", TODAY, kind), date(2026, 12, 10))
                self.assertEqual(pn.parse_day("12-20", TODAY, kind), date(2025, 12, 20),
                                 "记下那天不会在今天以后")
                self.assertEqual(pn.parse_day("01-05", TODAY, kind), date(2026, 1, 5))

    def test_what_is_not_read(self):
        for cell in ("", None, "明天", "下周一", "13-01", "12-32", "2026-02-30", "02-30", "1220",
                     "2026-12", True, False, 5):
            with self.subTest(cell=cell):
                self.assertIsNone(pn.parse_day(cell, TODAY, "节点"))


class TestParseTarget(unittest.TestCase):
    def test_numbers(self):
        for text, want in (("10", 10), ("1,200", 1200), ("2.5", 2.5), ("1.2万", 12000), ("10篇", 10),
                           ("１０", 10), (" 10 ", 10), ("0", 0), ("120 篇", 120), ("5%", 5), ("3个", 3)):
            with self.subTest(text=text):
                found = pn.parse_target(text)
                self.assertEqual(found, want)
                self.assertIs(type(found), type(want))

    def test_not_numbers(self):
        for text in ("", None, "十篇", "-5", "1.2.3", "10 12", "10\n12", "爆贴", "进入搜索前三", "前三",
                     "10-", "-10", "约", "以上", "180篇-200个", "200-180", "2万-1万", "1.2万-2", ">180",
                     "10～12～14", "180+200", "约180左右"):
            with self.subTest(text=text):
                self.assertIsNone(pn.parse_target(text))

    def test_ranges_take_the_lower_end(self):
        # 范围取下限：做到 180 就算做到。分隔符、单位、万写在哪一边都行；全角、空格不碍事。
        for text, want in (("180-200", 180), ("180–200", 180), ("180~200", 180), ("180～200", 180),
                           ("180到200", 180), ("180至200", 180), ("180 - 200", 180), ("１８０－２００", 180),
                           ("180-200篇", 180), ("180篇-200篇", 180), ("180篇-200", 180), ("10%-20%", 10),
                           ("1.2万-1.5万", 12000), ("1万-15000", 10000), ("1-2万", 10000), ("1.5-2万", 15000),
                           ("5000-1万", 5000), ("1,200-1,500", 1200), ("2.5-3", 2.5), ("180-180", 180)):
            with self.subTest(text=text):
                found = pn.parse_target(text)
                self.assertEqual(found, want)
                self.assertIs(type(found), type(want))

    def test_at_least_and_about(self):
        for text in ("≥180", ">=180", "＞＝180", "180+", "180以上", "180 以上", "至少180", "不少于180", "180起",
                     "≥180篇", "180篇以上", "至少 180 篇", "180左右", "约180", "180上下", "约180篇", "180篇左右"):
            with self.subTest(text=text):
                self.assertEqual(pn.parse_target(text), 180)
        self.assertEqual(pn.parse_target("1.2万以上"), 12000)
        self.assertEqual(pn.parse_target("约1.5万"), 15000)


# ---------- 整张表 ----------


class TestSheet(unittest.TestCase):
    def read(self, rows, labels=LABELS, closed=()):
        return pn.sheet(rows, labels, TODAY, closed=closed)

    def test_a_good_row_of_each_kind(self):
        rows = [row(1), row(2, 类别="指标", 内容="爆贴", 目标="10", 日期="12-31"),
                row(3, 类别="方向", 内容="示例方向甲", 日期="12-08"),
                row(4, 类别="知识", 内容="示例知识一", 链接="https://demo.example.cn/doc"),
                row(5, 类别="发现", 内容="示例发现一", 日期="2026-12-01", 项目代号="demo2")]
        found = self.read(rows)
        self.assertEqual(found.problems, ())
        self.assertEqual((found.rows, found.blank), (5, 0))
        self.assertEqual([n.kind for n in found.notes], ["节点", "指标", "方向", "知识", "发现"])
        metric = found.notes[1]
        self.assertEqual((metric.day, metric.target, metric.text), (date(2026, 12, 31), 10, "爆贴"))
        self.assertEqual(found.notes[2].day, date(2026, 12, 8))
        self.assertEqual(found.notes[3].link, "https://demo.example.cn/doc")
        self.assertEqual(found.notes[4].code, "DEMO2", "大小写不算，和搜索指数表一个认法")
        self.assertIsNone(found.notes[0].target, "目标只看指标行")

    def test_each_problem_is_named(self):
        cases = {
            "date_bad": row(日期="下周"),
            "code_empty": row(项目代号=None),
            "code_unknown": row(项目代号="ZETA"),
            "kind_empty": row(类别=None),
            "kind_bad": row(类别="其他"),
            "text_empty": row(内容="  "),
            "target_empty": row(类别="指标", 目标=None),
        }
        for key, bad in cases.items():
            with self.subTest(key=key):
                found = self.read([bad])
                self.assertEqual(found.notes, ())
                self.assertEqual(len(found.problems), 1)
                self.assertEqual(found.problems[0].keys, (key,))
                self.assertEqual(found.problems[0].row, 1)
        self.assertEqual(self.read([cases["code_unknown"]]).problems[0].texts,
                         ("项目代号对不上：「ZETA」面板上没有",))
        self.assertEqual(self.read([cases["kind_empty"]]).problems[0].texts,
                         ("类别空着：选 节点 / 指标 / 方向 / 知识 / 发现",))
        self.assertEqual(self.read([cases["date_bad"]]).problems[0].texts,
                         ("日期读不懂：写成 2026-12-20 或 12-20",))
        self.assertEqual(self.read([cases["target_empty"]]).problems[0].texts,
                         ("指标行没写目标：写一个数、一个范围（180-200）或「180 以上」都行",))
        self.assertNotIn("target_bad", pn.REASONS, "读不出数的目标不再算要改")

    def test_targets_keep_what_was_written_and_a_bar_when_there_is_one(self):
        rows = [row(1, 类别="指标", 内容="爆贴", 目标=" 180-200 ", 日期="12-31"),
                row(2, 类别="指标", 内容="搜索", 目标="进入搜索前三", 日期="12-31"),
                row(3, 类别="指标", 内容="篇数", 目标="120篇", 日期="12-31"),
                row(4, 类别="指标", 内容="篇数", 目标="   ", 日期="12-31")]
        found = self.read(rows)
        self.assertEqual([(n.target_text, n.target) for n in found.notes],
                         [("180-200", 180), ("进入搜索前三", None), ("120篇", 120)])
        self.assertEqual([p.keys for p in found.problems], [("target_empty",)], "空着的还是要改")
        self.assertEqual(self.read([row(1)]).notes[0].target_text, "", "只有指标行有目标")

    def test_a_row_lists_every_problem_and_carries_its_date_when_readable(self):
        found = self.read([row(1, 类别=None, 内容=None)])
        problem = found.problems[0]
        self.assertEqual(problem.keys, ("kind_empty", "text_empty"))
        self.assertEqual(problem.day, date(2026, 12, 20))
        self.assertEqual(problem.record_id, "rec1")
        bad_date = self.read([row(1, 日期="下周", 项目代号="ZETA")]).problems[0]
        self.assertEqual(bad_date.keys, ("date_bad", "code_unknown"))
        self.assertIsNone(bad_date.day)

    def test_content_is_never_quoted(self):
        secret = "示例不该出现的原文"
        bad = [row(1, 内容=secret, 类别="其他"), row(2, 内容=secret, 项目代号="ZETA"),
               row(3, 内容=secret, 日期="下周"), row(4, 内容=secret, 类别="指标", 目标="")]
        found = self.read(bad)
        self.assertEqual(len(found.problems), 4)
        for problem in found.problems:
            self.assertFalse(any(secret in text for text in problem.texts))

    def test_code_matching_follows_the_search_index_table(self):
        found = self.read([row(1, 项目代号=" demo "), row(2, 项目代号="ＤＥＭＯ"),
                           row(3, 项目代号="DEMO_phase2"), row(4, 项目代号="DEMO2")])
        self.assertEqual([n.code for n in found.notes], ["DEMO", "DEMO", "DEMO2"])
        self.assertEqual(found.problems[0].row, 3, "写成整个项目名的对不上：只写代号")

    def test_a_closed_code_is_history_not_a_problem(self):
        rows = [row(1, 项目代号="OLD")]
        self.assertEqual(self.read(rows).problems[0].keys, ("code_unknown",))
        found = self.read(rows, closed=["OLD_phase1"])
        self.assertEqual(found.problems, ())
        self.assertEqual(found.notes[0].code, "OLD")

    def test_blank_rows_are_skipped_but_still_counted_for_row_numbers(self):
        blank = {"record_id": "rec9", "日期": "", "项目代号": None, "类别": "", "内容": " ", "目标": "", "链接": ""}
        found = self.read([blank, row(2, 类别=None)])
        self.assertEqual((found.rows, found.blank), (2, 1))
        self.assertEqual(found.problems[0].row, 2, "第几行照表里数，空行也算")

    def test_no_labels_means_every_code_is_unknown(self):
        self.assertEqual(self.read([row()], labels=[]).problems[0].keys, ("code_unknown",))


class TestFields(unittest.TestCase):
    def test_seven_columns_one_single_select_with_the_five_options_and_one_attachment(self):
        self.assertEqual([f["field_name"] for f in pn.FIELDS], list(pn.COLUMNS))
        self.assertEqual(pn.COLUMNS, ("日期", "项目代号", "类别", "内容", "目标", "链接", "附件"))
        self.assertEqual(pn.TEXT_COLUMNS, pn.COLUMNS[:6])
        kinds = [f for f in pn.FIELDS if f["field_name"] == "类别"][0]
        self.assertEqual(kinds["type"], 3)
        self.assertEqual([o["name"] for o in kinds["property"]["options"]], ["节点", "指标", "方向", "知识", "发现"])
        files = [f for f in pn.FIELDS if f["field_name"] == "附件"][0]
        self.assertEqual(files, {"field_name": "附件", "type": 17})
        self.assertTrue(all(f["type"] == 1 for f in pn.FIELDS if f["field_name"] not in ("类别", "附件")))


# ---------- 给策略页的几个小查询 ----------


class TestQueries(unittest.TestCase):
    def test_upcoming_nodes_window_edges(self):
        notes = [note(TODAY - timedelta(days=1), n=1), note(TODAY, n=2), note(TODAY + timedelta(days=14), n=3),
                 note(TODAY + timedelta(days=15), n=4), note(TODAY + timedelta(days=3), n=5),
                 note(TODAY + timedelta(days=3), kind="指标", n=6, target=10),
                 note(TODAY + timedelta(days=3), code="DEMO2", n=7)]
        self.assertEqual([n.row for n in pn.upcoming(notes, "DEMO", TODAY)], [2, 5, 3])
        self.assertEqual([n.row for n in pn.upcoming(notes, "demo", TODAY, days=3)], [2, 5])
        self.assertEqual([n.row for n in pn.upcoming(notes, "DEMO2", TODAY)], [7])
        self.assertEqual(pn.upcoming(notes, "ZETA", TODAY), [])

    def test_metrics_keep_the_last_row_of_each_name_sorted_by_deadline(self):
        notes = [note(date(2026, 12, 31), "指标", n=1, text="爆贴", target=10),
                 note(date(2026, 12, 25), "指标", n=2, text="篇数", target=120),
                 note(date(2027, 1, 10), "指标", n=3, text=" 爆 贴 ", target=12),
                 note(date(2026, 12, 20), "节点", n=4)]
        found = pn.metrics(notes, "DEMO")
        self.assertEqual([(n.text, n.target) for n in found], [("篇数", 120), (" 爆 贴 ", 12)])
        self.assertEqual(pn.metrics(notes, "DEMO2"), [])

    def test_latest_direction_and_the_one_before(self):
        self.assertEqual(pn.directions([], "DEMO"), (None, None))
        one = [note(date(2026, 12, 1), "方向", n=1)]
        self.assertEqual(pn.directions(one, "DEMO"), (one[0], None))
        notes = [note(date(2026, 12, 8), "方向", n=1, text="示例方向乙"),
                 note(date(2026, 12, 1), "方向", n=2, text="示例方向甲"),
                 note(date(2026, 12, 8), "方向", n=3, text="示例方向丙"),
                 note(date(2026, 12, 9), "知识", n=4)]
        latest, previous = pn.directions(notes, "DEMO")
        self.assertEqual((latest.row, previous.row), (3, 1), "同一天后写的算新")

    def test_stale_knowledge_and_direction(self):
        notes = [note(TODAY - timedelta(days=30), "知识", n=1), note(TODAY - timedelta(days=45), "知识", n=2),
                 note(TODAY - timedelta(days=8), "方向", n=3)]
        self.assertEqual(pn.last_day(notes, "DEMO", "知识"), TODAY - timedelta(days=30))
        self.assertEqual(pn.days_since(notes, "DEMO", "知识", TODAY), 30)
        self.assertIs(pn.stale(notes, "DEMO", "知识", TODAY), False, "正好 30 天还不算")
        self.assertIs(pn.stale(notes, "DEMO", "知识", TODAY + timedelta(days=1)), True)
        self.assertIs(pn.stale(notes, "DEMO", "方向", TODAY), True, "8 天没有新方向")
        self.assertIs(pn.stale(notes, "DEMO", "方向", TODAY - timedelta(days=1)), False)
        self.assertIsNone(pn.stale(notes, "DEMO2", "知识", TODAY), "没写过：页面写「没写过」")
        self.assertIsNone(pn.days_since(notes, "DEMO2", "方向", TODAY))

    def test_recent_findings_and_knowledge(self):
        notes = [note(TODAY - timedelta(days=14), "发现", n=1), note(TODAY - timedelta(days=15), "发现", n=2),
                 note(TODAY, "知识", n=3), note(TODAY + timedelta(days=1), "发现", n=4),
                 note(TODAY - timedelta(days=2), "方向", n=5), note(TODAY, "发现", n=6),
                 note(TODAY - timedelta(days=1), "发现", code="DEMO2", n=7)]
        self.assertEqual([n.row for n in pn.recent(notes, "DEMO", TODAY)], [6, 3, 1],
                         "新的在前；正好 14 天前的在，15 天前的、今天以后的不在")
        self.assertEqual([n.row for n in pn.recent(notes, "DEMO", TODAY, kinds=("知识",))], [3])


class TestNearNodesLine(unittest.TestCase):
    """「复制汇报」里每个项目那一行（飞轮更新第 8 步）：7 天内要到的节点，只有日子和事项，最多 5 条。"""

    def test_the_window_is_today_to_day_seven_both_ends(self):
        notes = [note(TODAY - timedelta(days=1), n=1, text="过去的"), note(TODAY, n=2, text="今天的"),
                 note(TODAY + timedelta(days=7), n=3, text="第七天"), note(TODAY + timedelta(days=8), n=4, text="第八天"),
                 note(TODAY + timedelta(days=3), n=5, text="阶段汇报")]
        self.assertEqual(pn.near_nodes_line(notes, "DEMO", TODAY),
                         "7 天内要到的节点：12-11 今天的；12-14 阶段汇报；12-18 第七天")

    def test_at_most_five_in_day_order(self):
        notes = [note(TODAY + timedelta(days=d), n=10 - d, text=f"节点{d}") for d in range(6, -1, -1)]
        line = pn.near_nodes_line(notes, "DEMO", TODAY)
        self.assertEqual(line, "7 天内要到的节点：12-11 节点0；12-12 节点1；12-13 节点2；12-14 节点3；12-15 节点4")
        self.assertEqual(pn.NEAR_MAX, 5)

    def test_other_kinds_other_codes_and_the_past_are_left_out(self):
        notes = [note(TODAY + timedelta(days=2), "指标", n=1, text="爆贴", target=10),
                 note(TODAY - timedelta(days=1), "方向", n=2), note(TODAY, "知识", n=3), note(TODAY, "发现", n=4),
                 note(TODAY + timedelta(days=2), code="DEMO2", n=5, text="别的项目"),
                 note(TODAY - timedelta(days=2), n=6, text="过了的节点")]
        self.assertEqual(pn.near_nodes_line(notes, "DEMO", TODAY), "")
        self.assertEqual(pn.near_nodes_line(notes, "demo2", TODAY), "7 天内要到的节点：12-13 别的项目",
                         "代号照表里的认法（大小写不算）")

    def test_no_target_no_number_only_day_and_text(self):
        notes = [note(TODAY + timedelta(days=1), n=1, text="交付", target=10)]
        self.assertEqual(pn.near_nodes_line(notes, "DEMO", TODAY), "7 天内要到的节点：12-12 交付")

    def test_long_text_is_cut_at_sixteen_and_blanks_are_squeezed(self):
        long = "示例" * 10                                     # 20 个字
        notes = [note(TODAY + timedelta(days=1), n=1, text=long),
                 note(TODAY + timedelta(days=2), n=2, text="  阶段\n汇报   第一轮 "),
                 note(TODAY + timedelta(days=3), n=3, text="一二三四五六七八九十一二三四五六")]
        self.assertEqual(pn.near_nodes_line(notes, "DEMO", TODAY),
                         f"7 天内要到的节点：12-12 {long[:16]}…；12-13 阶段 汇报 第一轮；12-14 一二三四五六七八九十一二三四五六",
                         "正好 16 个字不截")

    def test_nothing_within_seven_days_is_an_empty_line(self):
        self.assertEqual(pn.near_nodes_line([], "DEMO", TODAY), "")
        self.assertEqual(pn.near_nodes_line([note(TODAY + timedelta(days=8), n=1)], "DEMO", TODAY), "")


class TestPurity(unittest.TestCase):
    def test_no_feishu_or_panel_imports(self):
        tree = ast.parse(pathlib.Path(pn.__file__).read_text(encoding="utf-8"))
        local, modules = set(), set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    local.update([node.module] if node.module else [a.name for a in node.names])
                else:
                    modules.add(node.module)
        self.assertEqual(local, {"period_check"})
        self.assertLessEqual(modules, {"__future__", "re", "dataclasses", "datetime", "decimal", "fractions",
                                       "typing"})


# ---------- 建表 ----------


class NotesWorkspace(FakeWorkspace):
    """多记一份建表时带的整列定义（类别的选项要看）。"""

    def __init__(self, events=None):
        super().__init__(events)
        self.fields = {}

    def create_table(self, app, name, fields, *, default_view_name=""):
        table_id = super().create_table(app, name, fields, default_view_name=default_view_name)
        self.fields[table_id] = [dict(f) for f in fields]
        return table_id


class CreateNotesCase(unittest.TestCase):
    def setUp(self):
        mn._PENDING.clear()
        self.addCleanup(mn._PENDING.clear)
        self.events = []
        self.logs = []
        self.store = MemoryStore(events=self.events)
        self.workspace = NotesWorkspace(events=self.events)

    def build_index(self):
        """先照真的那样点一次「建「搜索指数」表」：base 和搜索指数表都有了，权限开过一次。"""
        return mn.create(self.workspace, self.store, PLAN, log=quiet)

    def create(self):
        return mn.create_notes(self.workspace, self.store, log=self.logs.append)

    def calls(self, name):
        return [e for e in self.events if e[0] == name]


class TestCreateNotes(CreateNotesCase):
    def test_refuses_without_the_search_index_base_and_builds_nothing(self):
        with self.assertRaises(ValueError) as caught:
            self.create()
        self.assertIn("先建搜索指数表", str(caught.exception))
        self.assertEqual(self.events, [])
        self.assertNotIn(mn.NOTES_KEY, self.store.values)

    def test_an_unreadable_index_location_is_refused_too(self):
        self.store.values[mn.KEY] = "{坏了"
        with self.assertRaises(mn.BrokenLocation):
            self.create()
        self.assertEqual(self.events, [])

    def test_builds_six_columns_with_five_options_in_the_existing_base(self):
        self.build_index()
        app = self.workspace.bases[0]
        members = list(self.workspace.members)
        before = len(self.events)
        result = self.create()
        self.assertEqual(result["state"], "created")
        later = self.events[before:]
        self.assertEqual([e[0] for e in later], ["list_tables", "create_table", "save"])
        self.assertEqual(later[1], ("create_table", app, "项目要事",
                                    ("日期", "项目代号", "类别", "内容", "目标", "链接", "附件"), "全部"))
        fields = self.workspace.fields[result["location"]["table_id"]]
        self.assertEqual(fields, pn.FIELDS)
        kinds = [f for f in fields if f["field_name"] == "类别"][0]
        self.assertEqual([o["name"] for o in kinds["property"]["options"]], list(pn.KINDS))
        self.assertEqual(len(self.workspace.bases), 1, "不建 base")
        self.assertEqual(self.workspace.members, members, "不开权限、不发通知")
        saved = json.loads(self.store.values[mn.NOTES_KEY])
        self.assertEqual(set(saved), {"app_token", "table_id", "url", "at"})
        self.assertEqual((saved["app_token"], saved["table_id"]), (app, result["location"]["table_id"]))
        self.assertIn(f"?table={saved['table_id']}", saved["url"])
        self.assertEqual(result["url"], saved["url"])
        self.assertEqual(json.loads(self.store.values[mn.KEY])["table_id"], "tblIDX1", "搜索指数那一格不动")
        self.assertEqual(mn.NOTES_KEY, panel_settings.KEY_NOTES)
        self.assertEqual(mn.NOTES_KEY, "manual.project_notes")
        for line in self.logs:
            self.assertNotIn(app, line)
            self.assertNotIn("https://", line)

    def test_a_base_without_the_index_table_is_enough(self):
        """base 建了、搜索指数表那一步没成（table_id 还空着）：base 是有的，照样建在里面。"""
        self.workspace.bases.append("bascnDEMO1")
        self.workspace.tables["bascnDEMO1"] = [{"name": "数据表", "table_id": "tblDEFAULT"}]
        self.store.values[mn.KEY] = json.dumps(dict(LOC, table_id="", url="https://demo.example.cn/base/bascnDEMO1"))
        result = self.create()
        self.assertEqual(result["state"], "created")
        self.assertEqual(result["location"]["app_token"], "bascnDEMO1")
        self.assertEqual(self.calls("create_base"), [])

    def test_second_click_answers_exists_and_touches_nothing(self):
        self.build_index()
        first = self.create()
        before = len(self.events)
        second = self.create()
        self.assertEqual(second["state"], "exists")
        self.assertEqual(second["url"], first["url"])
        self.assertEqual([e[0] for e in self.events[before:]], ["list_tables"])

    def test_a_table_of_the_same_name_is_adopted_not_doubled(self):
        """上一次其实建上了、记位置那一步没成：认回同名的那一张，不再建一张同名的。"""
        self.build_index()
        app = self.workspace.bases[0]
        self.workspace.tables[app].append({"name": "项目要事", "table_id": "tblNOTES"})
        result = self.create()
        self.assertEqual((result["state"], result["location"]["table_id"]), ("created", "tblNOTES"))
        self.assertEqual(self.calls("create_table")[1:], [])
        self.assertIn("认回了同名的那一张", self.logs[-1])

    def test_a_deleted_table_is_rebuilt_in_the_same_base_and_nothing_is_deleted(self):
        self.build_index()
        app = self.workspace.bases[0]
        first = self.create()
        gone = first["location"]["table_id"]
        self.workspace.tables[app] = [t for t in self.workspace.tables[app] if t["table_id"] != gone]
        again = self.create()
        self.assertEqual(again["state"], "recreated")
        self.assertEqual([e[2] for e in self.calls("create_table")], ["搜索指数", "项目要事", "项目要事"])
        self.assertEqual(again["location"]["app_token"], app)
        self.assertEqual(json.loads(self.store.values[mn.NOTES_KEY])["table_id"], again["location"]["table_id"])
        self.assertEqual(len(self.workspace.bases), 1)
        names = [t["name"] for t in self.workspace.tables[app]]
        self.assertIn("数据表", names, "飞书自带的默认表还在")
        self.assertIn("搜索指数", names)

    def test_an_unreadable_notes_location_is_refused(self):
        self.build_index()
        self.store.values[mn.NOTES_KEY] = "[1, 2]"
        with self.assertRaises(mn.BrokenLocation) as caught:
            self.create()
        self.assertIn("manual.project_notes", str(caught.exception))
        self.assertEqual(len(self.calls("create_table")), 1, "只有搜索指数那一张")

    def test_a_feishu_error_while_building_is_raised_and_nothing_is_saved(self):
        self.build_index()
        self.workspace.fail_create_table = 1
        with self.assertRaises(feishu.FeishuError):
            self.create()
        self.assertNotIn(mn.NOTES_KEY, self.store.values)


# ---------- 后台读 ----------


NOTES_LOC = {"app_token": "bascnDEMO1", "table_id": "tblNOTES",
             "url": "https://demo.example.cn/base/bascnDEMO1?table=tblNOTES", "at": 1}


class MissingFieldTable(FakeTable):
    """飞书的样子：要的列有一个不在，读行就报错。"""

    def search(self, names, **kwargs):
        missing = [name for name in names if name not in self.meta]
        if missing:
            self.searches.append((list(names), kwargs))
            raise feishu.FeishuError(1254045, "FieldNameNotFound")
        return super().search(names, **kwargs)


class NotesFeedCase(unittest.TestCase):
    def setUp(self):
        self.clock, self.wall = Clock(), Clock()
        self.wall.now = 1796600000.0
        self.jobs = []
        self.logs = []
        self.store = MemoryStore({mn.KEY: json.dumps(LOC), board.KEY: json.dumps({})})
        self.workspace = FakeWorkspace()
        self.workspace.tables["bascnDEMO1"] = [{"name": "搜索指数", "table_id": "tblIDX1"},
                                               {"name": "项目要事", "table_id": "tblNOTES"}]
        self.index = self.workspace.table("bascnDEMO1", "tblIDX1")
        self.index.rows = [{"record_id": "rec1", "日期": "2026-12-07", "原值": "3,420",
                            "项目代号": "DEMO", "指标": "品牌词合计", "来源": ""}]
        self.notes = FakeTable(meta={name: {"type": 1} for name in pn.COLUMNS})
        self.workspace.bitables[("bascnDEMO1", "tblNOTES")] = self.notes
        self.made = []
        self.feed = mn.Feed(lambda: self.store, self.get_workspace, clock=self.clock,
                            wall=self.wall, spawn=self.jobs.append, log=self.logs.append)

    def get_workspace(self):
        self.made.append(1)
        return self.workspace

    def run_jobs(self):
        while self.jobs:
            self.jobs.pop(0)()

    def tick(self):
        self.clock.now += mn.FEED_TTL + 1
        self.feed.view()
        self.run_jobs()

    def with_table(self, rows=()):
        self.store.values[mn.NOTES_KEY] = json.dumps(NOTES_LOC)
        self.notes.rows = list(rows)


class TestNotesFeed(NotesFeedCase):
    def test_no_table_is_a_no_op_after_the_first_look(self):
        self.feed.view()
        self.run_jobs()
        snap = self.feed.notes_view()
        self.assertEqual((snap.state, snap.error, snap.rows), ("missing", "", ()))
        self.assertEqual(self.store.reads, [mn.KEY, board.KEY, mn.NOTES_KEY])
        self.assertEqual(self.notes.searches, [])
        self.assertEqual(self.logs, [], "表没建：日志里一句不多打")
        for _ in range(3):
            self.tick()
        self.assertEqual(self.store.reads[3:], [mn.KEY, board.KEY] * 3, "之后每一趟一个请求都不多发")
        self.assertEqual(self.feed.notes_view().state, "missing")
        self.assertEqual(self.logs, [])

    def test_never_read_until_someone_opens_the_page(self):
        snap = self.feed.notes_view()
        self.assertEqual(snap.state, "loading")
        self.assertEqual(self.store.reads, [], "页面这一刻一行飞书都没读")
        self.assertEqual(len(self.jobs), 1)

    def test_one_list_call_per_cycle_when_the_table_exists(self):
        self.with_table([{"record_id": "recA", "日期": 1797696000000.0, "项目代号": "DEMO",
                          "类别": "指标", "内容": [{"type": "text", "text": "爆贴"}], "目标": 10.0,
                          "链接": {"link": "https://demo.example.cn/doc", "text": "brief"}}])
        self.feed.view()
        self.run_jobs()
        snap = self.feed.notes_view()
        self.assertEqual(snap.state, "ready")
        self.assertEqual(snap.row_count, 1)
        self.assertEqual(snap.rows[0], {"record_id": "recA", "日期": 1797696000000, "项目代号": "DEMO",
                                        "类别": "指标", "内容": "爆贴", "目标": "10",
                                        "链接": "https://demo.example.cn/doc", "附件": ()})
        self.assertEqual(snap.location, NOTES_LOC)
        self.assertEqual(self.notes.searches, [(list(pn.COLUMNS), {"page_size": 500})])
        self.tick()
        self.assertEqual(len(self.notes.searches), 2, "每一趟就读行那一个请求")
        self.assertEqual(self.store.reads.count(mn.NOTES_KEY), 1, "位置那一格不是每一趟都读")
        events = [e[0] for e in self.workspace.events]
        self.assertNotIn("list_tables", events)

    def test_the_index_snapshot_is_the_same_with_or_without_the_notes_table(self):
        self.feed.view()
        self.run_jobs()
        without = self.feed.view()
        other = mn.Feed(lambda: self.store, self.get_workspace, clock=self.clock, wall=self.wall,
                        spawn=self.jobs.append, log=self.logs.append)
        self.with_table([row(1)])
        other.view()
        self.run_jobs()
        self.assertEqual(other.view(), without)

    def test_a_failing_notes_read_leaves_the_index_alone_and_the_other_way(self):
        self.with_table([row(1)])
        self.feed.view()
        self.run_jobs()
        self.notes.fail = feishu.FeishuError(1254290, "格子里的示例节点一")
        self.tick()
        index, notes = self.feed.view(), self.feed.notes_view()
        self.assertEqual((index.state, index.error, index.row_count), ("ready", "", 1))
        self.assertEqual((notes.state, notes.error, notes.row_count), ("ready", "FeishuError", 1), "留着上一份")
        self.assertTrue(any("项目要事" in line for line in self.logs))
        self.assertFalse(any("示例节点一" in line for line in self.logs), "日志里只打类名")
        self.assertEqual(sum(e[0] == "list_tables" for e in self.workspace.events), 1,
                         "读挂了看一眼表还在不在")
        self.notes.fail = None
        self.index.fail = feishu.FeishuError(1254290, "TooManyRequest")
        self.tick()
        index, notes = self.feed.view(), self.feed.notes_view()
        self.assertEqual((index.error, notes.error, notes.row_count), ("FeishuError", "", 1))

    def test_first_read_failing_is_an_error_state(self):
        self.with_table()
        self.notes.fail = feishu.FeishuError(1254290, "x")
        self.feed.view()
        self.run_jobs()
        self.assertEqual((self.feed.notes_view().state, self.feed.notes_view().error), ("error", "FeishuError"))

    def test_a_table_gone_from_the_base_reads_as_deleted(self):
        self.with_table()
        self.notes.fail = feishu.FeishuError(1254004, "TableIdNotFound")
        self.workspace.tables["bascnDEMO1"] = [{"name": "搜索指数", "table_id": "tblIDX1"}]
        self.feed.view()
        self.run_jobs()
        snap = self.feed.notes_view()
        self.assertEqual((snap.state, snap.error), ("deleted", ""))
        self.assertEqual(self.feed.view().state, "ready", "搜索指数那一份照旧")

    def test_a_missing_column_is_named(self):
        self.store.values[mn.NOTES_KEY] = json.dumps(NOTES_LOC)
        table = MissingFieldTable(rows=[row(1)], meta={name: {"type": 1} for name in pn.COLUMNS if name != "类别"})
        self.workspace.bitables[("bascnDEMO1", "tblNOTES")] = table
        self.feed.view()
        self.run_jobs()
        snap = self.feed.notes_view()
        self.assertEqual((snap.state, snap.missing, snap.rows, snap.error), ("ready", ("类别",), (), ""))

    def test_an_old_table_without_the_files_column_still_reads(self):
        """「附件」（12-12 加，运营面板传文件用）缺了不算错：只带前 6 列再读，之后每一趟直接这样读，
        运营面板补上这一列（notes_reload(files=True)）以后再带着它读。"""
        self.store.values[mn.NOTES_KEY] = json.dumps(NOTES_LOC)
        table = MissingFieldTable(rows=[row(1)], meta={name: {"type": 1} for name in pn.TEXT_COLUMNS})
        self.workspace.bitables[("bascnDEMO1", "tblNOTES")] = table
        self.feed.view()
        self.run_jobs()
        snap = self.feed.notes_view()
        self.assertEqual((snap.state, snap.missing, snap.files_missing, snap.row_count, snap.error),
                         ("ready", (), True, 1, ""))
        self.assertEqual([names for names, _ in table.searches], [list(pn.COLUMNS), list(pn.TEXT_COLUMNS)])
        self.tick()
        self.assertEqual([names for names, _ in table.searches][2:], [list(pn.TEXT_COLUMNS)],
                         "之后每一趟就读行那一个请求")
        table.meta["附件"] = {"type": 17}
        table.rows[0]["附件"] = [{"file_token": "boxDEMO1", "name": "示例.md", "tmp_url": ""}]
        self.feed.notes_reload(files=True)
        snap = self.feed.notes_view()
        self.assertFalse(snap.files_missing)
        self.assertEqual(table.searches[-1][0], list(pn.COLUMNS))
        self.assertEqual(snap.rows[0]["附件"], (pn.Attachment("示例.md", "boxDEMO1"),))

    def test_notes_reload_reads_now_and_keeps_the_last_rows_when_it_fails(self):
        self.with_table([row(1)])
        self.feed.view()
        self.run_jobs()
        self.notes.rows.append(row(2, 内容="示例节点二"))
        self.feed.view()                         # 还没到点：不读
        self.feed.notes_reload()
        self.assertEqual(self.feed.notes_view().row_count, 2, "写完当场重读，不等后台")
        self.notes.fail = feishu.FeishuError(1255001, "InternalError")
        self.feed.notes_reload()
        snap = self.feed.notes_view()
        self.assertEqual((snap.row_count, snap.error), (2, "FeishuError"), "读挂了留着上一份，只记类名")

    def test_a_broken_location_reads_as_broken_and_is_read_again(self):
        self.store.values[mn.NOTES_KEY] = "{坏了"
        self.feed.view()
        self.run_jobs()
        self.assertEqual(self.feed.notes_view().state, "broken")
        self.with_table([row(1)])
        self.tick()
        self.assertEqual(self.feed.notes_view().state, "ready", "改回来下一趟就跟上")

    def test_refresh_reads_the_location_again(self):
        self.feed.view()
        self.run_jobs()
        self.assertEqual(self.feed.notes_view().state, "missing")
        self.with_table([row(1)])
        self.tick()
        self.assertEqual(self.feed.notes_view().state, "missing", "到点重读不再看那一格")
        self.feed.prime(force=True)                     # 点「重新取数」
        self.run_jobs()
        self.assertEqual(self.feed.notes_view().state, "ready")

    def test_a_click_shows_a_receipt_and_reads_at_once(self):
        self.feed.view()
        self.run_jobs()
        self.feed.notes_created({"state": "created", "url": NOTES_LOC["url"], "location": dict(NOTES_LOC)})
        snap = self.feed.notes_view()
        self.assertEqual((snap.state, snap.created["state"], snap.location), ("ready", "created", NOTES_LOC))
        self.assertTrue(snap.refreshing)
        self.store.values[mn.NOTES_KEY] = json.dumps(NOTES_LOC)
        self.notes.rows = [row(1)]
        self.run_jobs()
        snap = self.feed.notes_view()
        self.assertEqual((snap.state, snap.row_count, snap.refreshing), ("ready", 1, False))
        self.wall.now += mn.CREATED_SHOWN_SECONDS + 1
        self.assertIsNone(self.feed.notes_view().created)

    def test_exists_is_not_a_receipt(self):
        self.feed.notes_created({"state": "exists", "url": "", "location": dict(NOTES_LOC)})
        self.assertIsNone(self.feed.notes_view().created)

    def test_a_read_started_before_the_click_does_not_undo_it(self):
        original = self.store.read_one
        clicked = []

        def read_one(key):
            value = original(key)
            if key == mn.NOTES_KEY and not clicked:
                clicked.append(1)
                self.feed.notes_created({"state": "created", "url": NOTES_LOC["url"],
                                         "location": dict(NOTES_LOC)})
            return value

        self.store.read_one = read_one
        self.feed.view()
        self.jobs.pop(0)()                              # 这一趟读到的是点以前的「没有」
        snap = self.feed.notes_view()
        self.assertEqual((snap.state, snap.location), ("ready", NOTES_LOC))
        self.assertEqual(len(self.jobs), 1, "点完要的那一趟还在后面")


# ---------- 监控面板那一小块 ----------


def notes_snapshot(state="ready", rows=(), **kw):
    kw.setdefault("location", dict(NOTES_LOC) if state != "missing" else None)
    kw.setdefault("read_at", NOW_MS / 1000 - 30)
    return mn.NotesSnapshot(state=state, rows=tuple(rows), row_count=len(rows), **kw)


INDEX = mn.Snapshot(state="ready", location=dict(LOC), read_at=1.0)
NO_INDEX = mn.Snapshot(state="missing")


def section(notes, index=INDEX, labels=LABELS, closed=()):
    return period_view.notes_section(index, notes, labels, feishu_base=BASE, now_ms=NOW_MS, closed=closed)


class TestNotesSection(unittest.TestCase):
    def test_not_created_offers_the_button_when_the_base_exists(self):
        html = section(notes_snapshot("missing"))
        self.assertIn("<div class=share id=s-notes><p class=addbox-t>项目要事</p>", html)
        self.assertIn("<button type=button class=sm data-notes-create>建「项目要事」表</button>", html)
        self.assertIn("id=notesOut", html)
        self.assertIn("<p class=why><button type=button class=sm data-notes-create>建「项目要事」表</button>"
                      "<span>点了会建在「搜索指数」表旁边，权限跟着那张表，不另开，群里不会收到通知。</span></p>", html,
                      "点了会怎样在点之前就写在按钮旁边")
        self.assertNotIn("base", html.replace("/base/", ""))

    def test_without_the_base_the_button_does_nothing(self):
        for index in (NO_INDEX, mn.Snapshot(state="missing", location=None)):
            html = section(notes_snapshot("missing"), index=index)
            self.assertIn("它要和「搜索指数」表放在一起，那张表还没建", html)
            self.assertIn("<p class=why><button type=button class=sm disabled>建「项目要事」表</button>"
                          "<span>先建上面的「搜索指数」表，这张才能建。</span></p>", html, "灰按钮旁边写为什么点不了")
            self.assertNotIn("data-notes-create", html)
        html = section(notes_snapshot("missing"), index=mn.Snapshot(state="loading"))
        self.assertIn("「搜索指数」表那一块还没读到", html)
        self.assertIn("读到「搜索指数」表以后才能点", html)
        html = section(notes_snapshot("missing"), index=mn.Snapshot(state="broken"))
        self.assertIn("上面「搜索指数」表那一块先修好，这张才能建。", html)
        self.assertNotIn("data-notes-create", html)
        base_only = mn.Snapshot(state="missing", location=dict(LOC, table_id=""))
        self.assertIn("data-notes-create>", section(notes_snapshot("missing"), index=base_only))

    def test_states(self):
        self.assertIn("正在读表", section(notes_snapshot("loading", read_at=None, location=None)))
        failed = section(notes_snapshot("error", error="FeishuError", read_at=None, location=None))
        self.assertIn("这一趟没读到表；1 分钟后再读。", failed)
        self.assertNotIn("FeishuError", failed, "不露错误名")
        self.assertIn("manual.project_notes", section(notes_snapshot("broken", location=None)))
        deleted = section(notes_snapshot("deleted"))
        self.assertIn("表找不到了", deleted)
        self.assertIn("<button type=button class=sm data-notes-create=again>重新建一张</button>", deleted)
        self.assertIn("点了会在「搜索指数」表旁边再建一张空表", deleted)
        self.assertEqual(section(None), "", "没接登记表：不摆")

    def test_empty_table(self):
        html = section(notes_snapshot("ready"))
        self.assertIn("表建好了，还没填", html)
        self.assertIn("共 0 行", html)
        self.assertNotIn("data-notes-create", html)

    def test_rows_and_problems_are_counted_and_listed_without_content(self):
        secret = "示例不该出现的原文"
        rows = [row(1), row(2, 类别=None, 内容=secret), row(3, 项目代号="ZETA", 内容=secret, 日期="下周")]
        html = section(notes_snapshot("ready", rows))
        self.assertIn("共 3 行", html)
        self.assertIn("有 <b>2</b> 行要改", html)
        self.assertIn("<li>第 2 行 · 12-20 · 类别空着：选 节点 / 指标 / 方向 / 知识 / 发现 · "
                      "<a href='https://demo.example.cn/base/bascnDEMO1?table=tblNOTES&amp;record=rec2'", html)
        self.assertIn("<li>第 3 行 · 日期读不懂：写成 2026-12-20 或 12-20；项目代号对不上：「ZETA」面板上没有 · ", html)
        self.assertNotIn(secret, html)
        self.assertNotIn("示例节点一", html, "读得懂的行也不照抄")

    def test_at_most_ten_problems_then_how_many_more(self):
        rows = [row(n, 类别=None) for n in range(1, 14)]
        html = section(notes_snapshot("ready", rows))
        self.assertEqual(html.count("<li>第 "), 10)
        self.assertIn("<li class=muted>还有 3 条</li>", html)
        self.assertIn("有 <b>13</b> 行要改", html)

    def test_no_problems_means_no_list(self):
        html = section(notes_snapshot("ready", [row(1), row(2, 类别="方向", 日期="12-08")]))
        self.assertIn("共 2 行", html)
        self.assertNotIn("行要改", html)

    def test_a_missing_column_is_named_and_rows_are_not_counted(self):
        html = section(notes_snapshot("ready", missing=("类别",)))
        self.assertIn("表里找不到「类别」这一列", html)
        self.assertNotIn("共 0 行", html)

    def test_a_click_receipt_until_something_is_written(self):
        created = {"state": "created", "url": NOTES_LOC["url"], "at": 1}
        html = section(notes_snapshot("ready", created=created))
        self.assertIn("建好了：<a href='https://demo.example.cn/base/bascnDEMO1?table=tblNOTES'", html)
        self.assertIn("这次没再开、没发通知", html)
        self.assertNotIn("建好了", section(notes_snapshot("ready", [row(1)], created=created)))

    def test_a_read_error_after_data_keeps_the_rows(self):
        html = section(notes_snapshot("ready", [row(1)], error="FeishuError"))
        self.assertIn("这一趟没读到表，下面是 ", html)
        self.assertNotIn("FeishuError", html)
        self.assertIn("共 1 行", html)

    def test_a_broken_render_only_breaks_this_block(self):
        html = section(notes_snapshot("ready", rows=[None]))
        self.assertIn("<div class='note' title='AttributeError'>", html)
        self.assertIn("这一块这次没算出来，别的块不受影响", html)
        self.assertNotIn("（AttributeError）", html)


if __name__ == "__main__":
    unittest.main()
