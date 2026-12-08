"""流量看板（/board）和数据大库（/data）：xhsearch/board.py + panel_view.board_page / data_page。

全是编的数据：项目叫「项目A / 项目B」，素人编号是 S-1001 这种，表是 tblA / tblB。不起真的飞书。

钉的几件事（口径见 board.py 开头，2026-12-08 运营定）：
* 按帖子数：同一张表里同一篇几行只算一篇；链接空着的行不算；
* 疑似受限 / 已失效 / 刷新失败一篇只算一次，带「风控中」的不算进去（另说一句几篇）；
* 爆贴、大爆只认精确的选项名，一篇只算一档；
* 没勾巡查的行也算，标成状态停在最后一次检查；同一篇有在管的行就只看在管的；
* 执行期按发布时间、北京时间日期含头含尾；算不出发布时间的设了执行期就不算，单说几篇；
* 看板上一格的数字点过去，数据大库筛出来的正好是那几篇；
* 执行期存「面板设置」，别人刚改过就拦下；路由都要登录，写要 CSRF 头；不写业务表、不多读。
"""

import json
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from unittest import mock
from urllib.parse import parse_qs, urlencode, urlparse

from xhsearch import board, feishu, panel, panel_view, summary
from xhsearch.config import Settings

from tests.test_design import _raw_newline_in_js_string
from tests.test_panel import GOOD_PASSWORD, _called_names, _imported_modules
from tests.test_strategy import F, NOW, FrozenDatetime, SpyTable, rec, visible_text, xhs

BJ = timezone(timedelta(hours=8))
NOW_MS = int(NOW.timestamp() * 1000)          # 北京时间 2026-12-08 14:00


def bj(month, day, hour=12, minute=0, year=2026) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=BJ).timestamp() * 1000)


def row(record_id, n=None, *, status="正常", tags=(), comments=10, publish=None,
        inferred=False, checked=None, adhoc=False, persona="S-1001", platform="xhs",
        key=None, pin="", label="", writer=""):
    """一行 ReportRow。n = 第几篇（同一个 n 就是同一篇）；key 直接给帖子键。"""
    n = record_id if n is None else n
    return summary.ReportRow(
        record_id=record_id, post_key=key if key is not None else f"{platform}:{n}",
        last_checked_ms=checked if checked is not None else bj(12, 8, 10),
        successfully_checked=status == "正常", negative_found=False,
        negative_digest_count=None, negative_count_lower_bound=False, adhoc=adhoc,
        tags=list(tags), refresh_status=status, platform=platform, persona=persona,
        post_url=xhs(abs(hash(str(n))) % 10**9), publish_ms=publish if publish is not None else bj(12, 1),
        publish_inferred=inferred, comment_count=comments, pin_status=pin, label=label,
        writer=writer)


def project(rows, *, unmonitored=None, label="项目A", table_id="tblA", **flags):
    snap = summary.ProjectSnapshot(
        label=label, app_token="bascA", table_id=table_id,
        table_url=f"https://x.feishu.cn/base/bascA?table={table_id}",
        report_rows=list(rows), unmonitored_rows=unmonitored)
    for name, value in flags.items():
        setattr(snap, name, value)
    return snap


def overview(*projects):
    return summary.Overview(projects=list(projects), generated_at=NOW)


def build(*projects, columns=None, settings=None):
    raw = {"at": 1, "columns": columns} if columns is not None else {}
    return board.build(overview(*projects), settings or Settings(), raw, now_ms=NOW_MS)


def counts(col):
    return {cat: col.cells[cat].count for cat in col.cells}


# ---------------------------------------------------------------- 按帖子数

class TestPosts(unittest.TestCase):
    def test_same_post_in_two_rows_counts_once(self):
        col = build(project([row("r1", 1), row("r2", 1), row("r3", 2)])).columns[0]
        self.assertEqual(col.cells[board.CAT_ALL].count, 2)
        post = next(p for p in col.posts if p.post_key == "xhs:1")
        self.assertEqual(post.rows, 2)

    def test_blank_link_rows_are_not_posts(self):
        col = build(project([row("r1", 1), row("r2", key="row:r2"), row("r3", key="")])).columns[0]
        self.assertEqual(col.cells[board.CAT_ALL].count, 1)

    def test_the_three_statuses_count_a_post_once(self):
        """同一篇两行，一行疑似受限、一行已失效：失效类只算一篇，细分归已失效。"""
        col = build(project([row("r1", 1, status="疑似受限"), row("r2", 1, status="已失效"),
                             row("r3", 2, status="刷新失败"), row("r4", 3)])).columns[0]
        got = counts(col)
        self.assertEqual(got[board.CAT_DEAD], 2)
        self.assertEqual((got[board.CAT_GONE], got[board.CAT_SUSPECT], got[board.CAT_FAILED]),
                         (1, 0, 1))

    def test_a_normal_duplicate_does_not_hide_a_dead_one(self):
        col = build(project([row("r1", 1, status="正常", checked=bj(12, 8, 13)),
                             row("r2", 1, status="已失效", checked=bj(12, 8, 9))])).columns[0]
        self.assertEqual(col.cells[board.CAT_DEAD].count, 1)
        # 显示的值取最近检查的那一行
        self.assertEqual(col.posts[0].record_id, "r1")
        self.assertEqual(col.posts[0].refresh_status, "正常")

    def test_link_dead_tag_counts_as_gone(self):
        col = build(project([row("r1", 1, status="正常", tags=["链接失效"])])).columns[0]
        self.assertEqual((col.cells[board.CAT_DEAD].count, col.cells[board.CAT_GONE].count), (1, 1))

    def test_risk_is_excluded_from_dead_and_counted_once_in_risk(self):
        col = build(project([row("r1", 1, status="疑似受限", tags=["风控中"]),
                             row("r2", 2, status="已失效")])).columns[0]
        self.assertEqual(col.cells[board.CAT_DEAD].count, 1)
        self.assertEqual(col.cells[board.CAT_RISK].count, 1)
        self.assertEqual(col.dead_but_risk, 1)
        html = panel_view.board_page(board=build(project([row("r1", 1, status="疑似受限",
                                                                  tags=["风控中"])])),
                                     error="", fetched_at=NOW_MS / 1000)
        self.assertIn("另有 1 篇也是疑似受限 / 已失效 / 刷新失败", visible_text(html))

    def test_hot_and_super_are_exact_names_and_one_tier_per_post(self):
        col = build(project([
            row("r1", 1, tags=["爆贴"]), row("r2", 1, tags=["大爆"]),   # 同一篇两档：算大爆
            row("r3", 2, tags=["爆贴"]),
            row("r4", 3, tags=["爆帖预备"]), row("r5", 4, tags=["爆贴预备"]), row("r6", 5, tags=["伪爆贴"]),
        ])).columns[0]
        self.assertEqual((col.cells[board.CAT_HOT].count, col.cells[board.CAT_SUPER].count), (1, 1))

    def test_prep_and_boost_are_human_tags_counted_as_they_are(self):
        """爆贴预备、建议投流是人打的：流量状态里有就算（两种写法都认），不管爆没爆，和别的几样不互斥。"""
        col = build(project([
            row("r1", 1, tags=["爆帖预备"]), row("r2", 2, tags=["爆贴预备", "爆贴"]),
            row("r3", 3, tags=["建议投流", "大爆"]), row("r4", 3, tags=["建议投流"]),
            row("r5", 4, tags=["建议投流 "]), row("r6", 5, tags=["投流"]),
        ])).columns[0]
        got = counts(col)
        self.assertEqual((got[board.CAT_PREP], got[board.CAT_BOOST]), (2, 1))
        self.assertEqual((got[board.CAT_HOT], got[board.CAT_SUPER]), (1, 1))
        missing = counts(build(project([row("r1", 1, tags=["建议投流"])],
                                       report_tags_available=False)).columns[0])
        self.assertIsNone(missing[board.CAT_BOOST])
        self.assertEqual(board.board_rows(Settings())[-2:],
                         [("prep", "爆贴预备", False), ("boost", "建议投流", False)])

    def test_gone_row_reads_as_deleted_or_hidden(self):
        self.assertIn(("gone", "已失效（帖子被删除 / 隐藏）", True), board.board_rows(Settings()))

    def test_renamed_tags_follow_settings(self):
        settings = Settings()
        settings.tags.hot = "小爆"
        col = build(project([row("r1", 1, tags=["小爆"]), row("r2", 2, tags=["爆贴"])]),
                    settings=settings).columns[0]
        self.assertEqual(col.cells[board.CAT_HOT].count, 1)
        self.assertIn(("hot", "小爆", False), board.board_rows(settings))


class TestUnwatched(unittest.TestCase):
    def test_unwatched_rows_count_and_are_marked_frozen(self):
        col = build(project([row("r1", 1, status="已失效")],
                            unmonitored=[row("u1", 2, status="已失效", adhoc=True,
                                             checked=bj(11, 1))])).columns[0]
        self.assertEqual(col.cells[board.CAT_DEAD].count, 2)
        self.assertEqual(col.cells[board.CAT_DEAD].frozen, 1)
        frozen = next(p for p in col.posts if not p.watched)
        self.assertEqual(frozen.record_id, "u1")

    def test_a_watched_row_wins_over_an_unwatched_one_of_the_same_post(self):
        """同一篇在管的那一行是此刻的状态，没勾那一行停在旧的：只看在管的。"""
        col = build(project([row("r1", 1, status="正常")],
                            unmonitored=[row("u1", 1, status="已失效", adhoc=True,
                                             checked=bj(12, 8, 13))])).columns[0]
        self.assertEqual(col.cells[board.CAT_ALL].count, 1)
        self.assertEqual(col.cells[board.CAT_DEAD].count, 0)
        self.assertTrue(col.posts[0].watched)
        self.assertEqual(col.posts[0].rows, 2)

    def test_without_unmonitored_rows_falls_back_to_the_recent_adhoc_ones(self):
        col = build(project([row("r1", 1), row("u1", 2, adhoc=True, status="已失效")])).columns[0]
        self.assertEqual((col.cells[board.CAT_ALL].count, col.cells[board.CAT_DEAD].frozen), (2, 1))


# ---------------------------------------------------------------- 执行期

class TestPeriods(unittest.TestCase):
    def test_days_are_beijing_and_inclusive_at_both_ends(self):
        p = project([row("a", 1, publish=bj(11, 13, 0, 0)),     # 开始那天 0 点：算
                     row("b", 2, publish=bj(11, 12, 23, 59)),   # 前一天：不算
                     row("c", 3, publish=bj(12, 8, 23, 59)),    # 结束那天最后一分钟：算
                     row("d", 4, publish=bj(12, 9, 0, 0))])     # 结束后一天 0 点：不算
        col = build(p, columns=[{"table_id": "tblA", "name": "期", "from": "2026-11-13",
                                 "to": "2026-12-08", "group": "current"}]).columns[0]
        self.assertEqual(sorted(x.record_id for x in col.posts), ["a", "c"])

    def test_open_ended_periods(self):
        p = project([row("a", 1, publish=bj(11, 1)), row("b", 2, publish=bj(12, 1))])
        cols = build(p, columns=[
            {"table_id": "tblA", "name": "前", "from": "", "to": "2026-11-15", "group": "ended"},
            {"table_id": "tblA", "name": "后", "from": "2026-11-13", "to": "", "group": "current"},
        ]).columns
        self.assertEqual([[x.record_id for x in c.posts] for c in cols], [["a"], ["b"]])

    def test_inferred_publish_time_is_used_and_unknown_is_left_out_and_said(self):
        p = project([row("a", 1, publish=bj(12, 1), inferred=True),
                     row("b", 2, publish=None)])
        p.report_rows[1].publish_ms = None
        limited = build(p, columns=[{"table_id": "tblA", "name": "期", "from": "2026-11-13",
                                     "to": "", "group": "current"}]).columns[0]
        self.assertEqual([x.record_id for x in limited.posts], ["a"])
        self.assertEqual(limited.no_time, 1)
        html = visible_text(panel_view.board_page(board=build(p, columns=[
            {"table_id": "tblA", "name": "期", "from": "2026-11-13", "to": "", "group": "current"}]),
            error="", fetched_at=1.0))
        self.assertIn("1 篇算不出发布时间", html)
        unlimited = build(p).columns[0]
        self.assertEqual((len(unlimited.posts), unlimited.no_time), (2, 0))

    def test_two_periods_of_one_table_and_groups_left_to_right(self):
        a = project([row("a1", 1, publish=bj(11, 5)), row("a2", 2, publish=bj(11, 25))])
        b = project([row("b1", 1)], label="项目B", table_id="tblB")
        result = build(a, b, columns=[
            {"table_id": "tblA", "name": "A 第2期", "from": "2026-11-21", "to": "", "group": "current"},
            {"table_id": "tblA", "name": "A 第1期", "from": "2026-11-01", "to": "2026-11-20",
             "group": "ended"},
        ])
        self.assertEqual([c.column.name for c in result.columns], ["A 第1期", "A 第2期", "项目B"])
        self.assertEqual([c.column.group for c in result.columns], ["ended", "current", "current"])
        self.assertFalse(result.columns[2].column.stored)    # 设置里没有的表按默认补上

    def test_hidden_and_missing_tables(self):
        result = build(project([row("r1", 1)]), columns=[
            {"table_id": "tblA", "name": "A", "from": "", "to": "", "group": "hidden"},
            {"table_id": "tblGone", "name": "停用的", "from": "", "to": "", "group": "ended"},
        ])
        self.assertEqual(result.columns, [])
        self.assertEqual([c.name for c in result.hidden], ["A"])
        self.assertEqual([c.name for c in result.missing], ["停用的"])
        self.assertEqual(len(result.editable), 2)

    def test_period_text(self):
        col = board.Column("tblA", start="2026-11-13", end="2026-12-08")
        self.assertEqual(col.period_text(2026), "11.13-12.8")
        self.assertEqual(board.Column("tblA", start="2026-11-13").period_text(2026), "11.13-")
        self.assertEqual(board.Column("tblA", end="2025-12-08").period_text(2026), "-2025.12.8")
        self.assertEqual(board.Column("tblA").period_text(2026), "")


class TestUnknownColumns(unittest.TestCase):
    def test_missing_columns_are_pending_not_zero(self):
        p = project([row("r1", 1, tags=["爆贴"], status="已失效")],
                    report_tags_available=False, report_checked_available=False)
        got = counts(build(p).columns[0])
        self.assertEqual(got[board.CAT_ALL], 1)
        for cat in (board.CAT_DEAD, board.CAT_RISK, board.CAT_HOT, board.CAT_SUPER):
            self.assertIsNone(got[cat], cat)
        html = panel_view.board_page(board=build(p), error="", fetched_at=1.0)
        self.assertIn("待核实", html)

    def test_a_failed_table_says_so(self):
        p = project([], error="读记录失败：x")
        p.report_rows = None
        result = build(p)
        self.assertEqual(result.columns[0].error, "读记录失败：x")
        self.assertIn("读表失败", panel_view.board_page(board=result, error="", fetched_at=1.0))
        self.assertIn("读表失败", board.board_tsv(result, Settings()))


# ---------------------------------------------------------------- 执行期设置

class TestStoredColumns(unittest.TestCase):
    KNOWN = {"tblA": "项目A", "tblB": "项目B"}

    def test_junk_in_the_cell_is_skipped(self):
        raw = {"at": 5, "columns": [
            "x", {"table_id": "bad id"}, {"table_id": "tblA", "from": "11-13", "group": "zzz"},
            {"table_id": "tblB", "name": "B" * 99, "from": "2026-11-01", "to": "2026-11-30",
             "group": "ended"}]}
        cols = board.stored_columns(raw)
        self.assertEqual([c.table_id for c in cols], ["tblA", "tblB"])
        self.assertEqual((cols[0].start, cols[0].group), ("", "current"))
        self.assertEqual(len(cols[1].name), board.MAX_NAME)
        self.assertEqual(board.stored_at(raw), 5)
        self.assertIsNone(board.stored_at({"at": True}))
        self.assertEqual(board.stored_columns("nonsense"), [])

    def test_clean_columns(self):
        out = board.clean_columns([{"table_id": "tblA", "name": "  途鸽  ", "from": "2026-11-13",
                                    "to": "", "group": "current"},
                                   {"table_id": "tblB", "name": "", "group": "ended"}], self.KNOWN)
        self.assertEqual(out, [
            {"table_id": "tblA", "name": "途鸽", "from": "2026-11-13", "to": "", "group": "current"},
            {"table_id": "tblB", "name": "项目B", "from": "", "to": "", "group": "ended"}])
        bad = [
            ([{"table_id": "tblX"}], "面板上没有"),
            ([{"table_id": "tblA", "from": "2026/11/13"}], "YYYY-MM-DD"),
            ([{"table_id": "tblA", "from": "2026-12-01", "to": "2026-11-01"}], "晚于"),
            ([{"table_id": "tblA", "name": "x" * 41}], "超过"),
            ([{"table_id": "tblA", "group": "nope"}], "分组"),
            ("nope", "一串列"),
            ([{"table_id": "tblA"}] * (board.MAX_COLUMNS + 1), "最多"),
        ]
        for entries, word in bad:
            with self.assertRaises(ValueError) as caught:
                board.clean_columns(entries, self.KNOWN)
            self.assertIn(word, str(caught.exception))

    def test_save_needs_the_base_it_read(self):
        first = board.save_value({}, {"base": None, "columns": [{"table_id": "tblA"}]},
                                 self.KNOWN, 100)
        self.assertEqual(first["at"], 100)
        with self.assertRaises(board.Conflict):
            board.save_value(first, {"base": None, "columns": []}, self.KNOWN, 200)
        with self.assertRaises(board.Conflict):
            board.save_value(first, {"base": 99, "columns": []}, self.KNOWN, 200)
        again = board.save_value(first, {"base": 100, "columns": []}, self.KNOWN, 100)
        self.assertEqual(again, {"at": 101, "columns": []})   # 同一毫秒再存也往前走

    def test_known_tables_keep_the_ones_that_went_away(self):
        raw = {"columns": [{"table_id": "tblGone", "name": "停用的"}]}
        known = board.known_tables(overview(project([], label="项目A")), raw)
        self.assertEqual(known, {"tblGone": "停用的", "tblA": "项目A"})


# ---------------------------------------------------------------- 数据大库

def two_projects():
    a = project([
        row("a1", 1, comments=30, publish=bj(12, 2), status="正常", tags=["评估中"]),
        row("a2", 2, comments=31, publish=bj(12, 8, 9), status="已失效", tags=["链接失效"]),
        row("a3", 3, comments=120, publish=bj(11, 1), tags=["大爆"], persona="S-2001", writer="小王"),
        row("a4", 4, comments=None, publish=bj(12, 5), status="", platform="douyin"),
    ], unmonitored=[row("u1", 5, comments=80, publish=bj(12, 6), adhoc=True, tags=["爆贴"])])
    b = project([row("b1", 1, comments=55, publish=bj(12, 3), tags=["爆贴"], status="疑似受限")],
                label="项目B", table_id="tblB")
    return overview(a, b)


def search(**params):
    query, problems = board.parse_query({k: v if isinstance(v, list) else [v]
                                         for k, v in params.items()})
    found = board.search(two_projects(), Settings(), query, now_ms=NOW_MS)
    return [p.record_id for p in found.posts], found, problems


class TestSearch(unittest.TestCase):
    def test_no_filter_is_every_post_sorted_by_comments(self):
        ids, found, problems = search()
        self.assertEqual(ids, ["a3", "u1", "b1", "a2", "a1", "a4"])
        self.assertEqual(problems, [])
        self.assertEqual([t for t, _ in found.projects], ["tblA", "tblB"])

    def test_comments_greater_than_is_strict(self):
        self.assertEqual(search(cmin="30")[0], ["a3", "u1", "b1", "a2"])
        self.assertEqual(search(cmin="30", cmax="100")[0], ["u1", "b1", "a2"])

    def test_projects_one_or_two(self):
        self.assertEqual(search(t="tblB")[0], ["b1"])
        self.assertEqual(len(search(t=["tblA", "tblB"])[0]), 6)
        ids, found, _ = search(t="tblNope")
        self.assertEqual((ids, found.unknown_tables), ([], 1))

    def test_last_seven_days_includes_today(self):
        # 今天 12-08；最近 7 天 = 12-02 0 点起
        self.assertEqual(sorted(search(days="7")[0]), ["a1", "a2", "a4", "b1", "u1"])
        self.assertEqual(search(days="1")[0], ["a2"])

    def test_date_range(self):
        self.assertEqual(sorted(search(**{"from": "2026-12-03", "to": "2026-12-05"})[0]),
                         ["a4", "b1"])

    def test_statuses_tags_and_categories(self):
        self.assertEqual(sorted(search(st=["已失效", "疑似受限"])[0]), ["a2", "b1"])
        self.assertEqual(search(st=board.BLANK_STATUS)[0], ["a4"])
        self.assertEqual(sorted(search(tag=["爆贴", "大爆"])[0]), ["a3", "b1", "u1"])
        self.assertEqual(sorted(search(cat="dead")[0]), ["a2", "b1"])
        self.assertEqual(search(cat="hot", t="tblA")[0], ["u1"])

    def test_platform_watched_and_text(self):
        self.assertEqual(search(pf="douyin")[0], ["a4"])
        self.assertEqual(search(w="0")[0], ["u1"])
        self.assertNotIn("u1", search(w="1")[0])
        self.assertEqual(search(q="s-2001")[0], ["a3"])
        self.assertEqual(search(q="小王")[0], ["a3"])

    def test_sorts(self):
        self.assertEqual(search(sort="publish")[0][:2], ["a2", "u1"])
        self.assertEqual(search(sort="publish")[0][-1], "a3")

    def test_bad_input_is_said_not_guessed(self):
        ids, _found, problems = search(**{"from": "12/01", "cmin": "abc", "days": "999",
                                          "cat": "boom", "pf": "weibo", "sort": "x"})
        self.assertEqual(len(ids), 6)
        self.assertEqual(len(problems), 4)

    def test_swapped_dates_are_swapped_back_and_said(self):
        ids, _found, problems = search(**{"from": "2026-12-05", "to": "2026-12-03"})
        self.assertEqual(sorted(ids), ["a4", "b1"])
        self.assertIn("对调", problems[0])

    def test_query_string_round_trips(self):
        query, _ = board.parse_query({"t": ["tblA", "tblB"], "days": ["7"], "st": ["已失效"],
                                      "tag": ["爆贴"], "cat": ["dead"], "cmin": ["30"],
                                      "cmax": ["100"], "pf": ["xhs"], "w": ["1"], "q": ["S-1"],
                                      "sort": ["publish"]})
        again, problems = board.parse_query(parse_qs(urlparse(
            "/data?" + urlencode(board.query_params(query))).query))
        self.assertEqual((again, problems), (query, []))

    def test_a_board_number_links_to_exactly_its_posts(self):
        """看板上每一格的数字点过去，数据大库筛出来的就是那几篇（同一套口径）。"""
        ov = two_projects()
        result = board.build(ov, Settings(), {"at": 1, "columns": [
            {"table_id": "tblA", "name": "A", "from": "2026-12-02", "to": "2026-12-08",
             "group": "current"}]}, now_ms=NOW_MS)
        for col in result.columns:
            for cat, _label, _sub in board.board_rows(Settings()):
                link = board.data_link(col.column, cat)
                query, problems = board.parse_query(parse_qs(urlparse(link).query))
                found = board.search(ov, Settings(), query, now_ms=NOW_MS)
                want = sorted(p.record_id for p in col.posts if p.has(cat))
                self.assertEqual(sorted(p.record_id for p in found.posts), want, (col.label, cat))
                self.assertEqual(problems, [])
                self.assertEqual(col.cells[cat].count, len(want))


# ---------------------------------------------------------------- 导出

class TestExports(unittest.TestCase):
    def test_csv_has_a_bom_and_formulas_are_defused(self):
        ov = two_projects()
        ov.projects[0].report_rows[0].persona = "=HYPERLINK(\"http://x\")"
        ov.projects[0].report_rows[0].label = "+1 @x"
        query, _ = board.parse_query({})
        text = board.data_csv(board.search(ov, Settings(), query, now_ms=NOW_MS).posts)
        self.assertTrue(text.startswith("﻿项目,素人编号"))
        self.assertIn("'=HYPERLINK", text)
        self.assertIn("'+1 @x", text)
        self.assertIn("否（状态停在最后一次检查）", text)
        self.assertIn("2026-12-08 09:00", text)

    def test_board_csv_lists_each_category(self):
        result = board.build(two_projects(), Settings(), {}, now_ms=NOW_MS)
        lines = board.board_csv(result, Settings()).splitlines()
        self.assertTrue(lines[0].startswith("﻿看板列,分组,执行期,分类,项目"))
        dead = [line for line in lines if ",疑似受限 / 已失效 / 刷新失败," in line]
        self.assertEqual(len(dead), 2)
        self.assertFalse(any(",执行期内帖子," in line for line in lines))

    def test_tsv_for_pasting(self):
        result = board.build(two_projects(), Settings(), {"at": 1, "columns": [
            {"table_id": "tblA", "name": "A", "from": "2026-11-13", "to": "", "group": "ended"},
            {"table_id": "tblB", "name": "B", "from": "", "to": "", "group": "current"}]},
            now_ms=NOW_MS)
        lines = board.board_tsv(result, Settings()).split("\n")
        self.assertEqual(lines[0].split("\t"), ["", "已结束项目", "当前执行期项目"])
        self.assertEqual(lines[1].split("\t"), ["", "A(11.13-)", "B"])
        self.assertEqual(lines[2].split("\t"), ["执行期内帖子", "4", "1"])
        self.assertEqual(lines[4].split("\t")[0], "其中 已失效（帖子被删除 / 隐藏）")
        self.assertEqual([line.split("\t")[0] for line in lines[-2:]], ["爆贴预备", "建议投流"])

    def test_tsv_defuses_formulas_in_names(self):
        """列名、项目名是人填的：「=1+1」「@x」复制出去前面加 '，粘进 Excel 不当公式算（和 CSV 一样）。"""
        result = board.build(overview(project([row("r1", 1)], label="@项目")), Settings(),
                             {"at": 1, "columns": [
                                 {"table_id": "tblA", "name": "=1+1", "from": "", "to": "",
                                  "group": "current"}]}, now_ms=NOW_MS)
        lines = board.board_tsv(result, Settings()).split("\n")
        self.assertEqual(lines[1].split("\t"), ["", "'=1+1"])
        for line in lines:
            for cell in line.split("\t"):
                self.assertFalse(cell.startswith(board._FORMULA_LEAD), cell)


# ---------------------------------------------------------------- 页面

class TestPages(unittest.TestCase):
    def test_feishu_text_is_escaped(self):
        bad = "<img src=x onerror=alert(1)>"
        p = project([row("r1", 1, persona=bad, label=bad, tags=[bad], status="已失效")],
                    label=bad)
        html = panel_view.board_page(board=build(p, columns=[
            {"table_id": "tblA", "name": bad, "from": "", "to": "", "group": "current"}]),
            error=bad, fetched_at=1.0, editable=True)
        self.assertNotIn(bad, html)
        query, _ = board.parse_query({})
        found = board.search(overview(p), Settings(), query, now_ms=NOW_MS)
        html = panel_view.data_page(query=query, problems=[bad], found=found, error=bad,
                                    fetched_at=1.0)
        self.assertNotIn(bad, html)

    def test_tables_scroll_in_their_own_box_and_units_are_spaced(self):
        import re
        p = two_projects().projects
        pages = [panel_view.board_page(board=build(*p), error="", fetched_at=1.0, editable=True)]
        query, _ = board.parse_query({})
        pages.append(panel_view.data_page(query=query, problems=[], found=board.search(
            overview(*p), Settings(), query, now_ms=NOW_MS), error="", fetched_at=1.0))
        for html in pages:
            for m in re.finditer(r"<table", html):
                self.assertIn("tablewrap", html[max(0, m.start() - 120):m.start()])
            text = re.sub(r"<[^>]+>", "", html)
            self.assertEqual(re.findall(r"\d(天|行|个|条|次|张|轮|篇)", text), [])

    def test_editor_only_when_editable(self):
        result = build(project([row("r1", 1)]))
        self.assertIn("id=bdSave", panel_view.board_page(board=result, error="", fetched_at=1.0,
                                                         editable=True))
        html = panel_view.board_page(board=result, error="", fetched_at=1.0, editable=False,
                                     settings_error="读执行期设置失败：x")
        self.assertNotIn("id=bdSave", html)
        self.assertIn("读执行期设置失败", html)

    def test_still_loading(self):
        self.assertIn("第一次读表", panel_view.board_page(board=None, error="", fetched_at=0))
        query, _ = board.parse_query({})
        self.assertIn("第一次读表", panel_view.data_page(query=query, problems=[], found=None,
                                                    error="", fetched_at=0))

    def test_page_limit_and_export_link(self):
        rows = [row(f"r{i}", i, comments=i) for i in range(board.DISPLAY_LIMIT + 3)]
        query, _ = board.parse_query({"cmin": ["0"]})
        found = board.search(overview(project(rows)), Settings(), query, now_ms=NOW_MS)
        html = panel_view.data_page(query=query, problems=[], found=found, error="", fetched_at=1.0)
        self.assertEqual(html.count(">表里这一行</a>"), board.DISPLAY_LIMIT)
        self.assertIn(f"只摆前 {board.DISPLAY_LIMIT} 篇", html)
        self.assertIn("href='/data.csv?cmin=0'", html)

    def test_script(self):
        script = panel_view._BOARD_SCRIPT
        self.assertEqual(_raw_newline_in_js_string(script), [])
        self.assertIn('"X-Panel-Token"', script)
        self.assertEqual(panel.CSRF_HEADER, "X-Panel-Token")
        self.assertIn("/api/board/columns", script)


class TestReadOnlyModule(unittest.TestCase):
    def test_board_module_never_reaches_feishu_or_providers(self):
        imported = _imported_modules(board)
        for name in ("feishu", "providers", "runner", "transport", "panel"):
            self.assertNotIn(name, imported)
        for name in _called_names(board):
            self.assertFalse(name.startswith(("feishu.", "providers.", "runner.", "transport.")),
                             name)


# ---------------------------------------------------------------- 路由

class FakeHolder:
    """「面板设置」那一格的替身：走真的 save_value，只是不写飞书。"""

    def __init__(self):
        self.value = {}
        self.projects = mock.Mock(enabled=True)
        self.saves = 0

    def raw(self):
        return self.value, ""

    def save(self, payload, overview):
        self.value = board.save_value(self.value, payload,
                                      board.known_tables(overview, self.value), 1000 + self.saves)
        self.saves += 1
        return self.value


class TestRoutes(unittest.TestCase):
    PAGES = ("/board", "/data")
    READS_ONLY = ("/api/board", "/api/data", "/board.csv", "/data.csv")

    @classmethod
    def setUpClass(cls):
        quiet = mock.patch.object(panel.PanelHandler, "log_message",
                                  lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)
        frozen = mock.patch.object(panel, "datetime", FrozenDatetime)
        frozen.start()
        cls.addClassCleanup(frozen.stop)
        cls.table = SpyTable([
            rec("r1", xhs(1), tags=["爆贴"], persona="S-1001", comments=60),
            rec("r2", xhs(2), persona="S-1002", **{F.refresh_status: "已失效"}),
            # 没勾巡查、三天前查过（不在日报那 24 小时里）：看板照样算
            rec("r3", xhs(3), persona="S-1003", checked_hours=72, **{F.monitoring: False,
                                                                     F.refresh_status: "疑似受限"}),
        ])
        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0,
                                       cache_seconds=999)
        cls.cache = panel.Cache(
            lambda: panel.collect([("项目A", cls.table)], Settings(), {}, now=NOW), ttl=999)
        cls.cache.refresh()
        cls.holder = FakeHolder()
        cls.server = panel.build_server(cls.config, cls.cache, settings=Settings(),
                                        board_columns=cls.holder, host="localhost")
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()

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

    def _login(self, extra=b""):
        status, _body, headers = self._call(
            "/login", data=b"password=" + GOOD_PASSWORD.encode() + extra)
        cookie = headers.get("Set-Cookie") or ""
        token = cookie.split("=", 1)[1].split(";")[0] if "=" in cookie else ""
        return status, headers.get("Location"), {"Cookie": f"{panel.COOKIE_NAME}={token}"}, token

    def test_everything_needs_login(self):
        for path in self.PAGES:
            status, body, _ = self._call(path)
            self.assertEqual(status, 200)
            self.assertIn(f"name=next value='{path}'", body)
            self.assertNotIn("S-1001", body)
        for path in self.READS_ONLY:
            status, body, _ = self._call(path)
            self.assertEqual(status, 401, path)
            self.assertNotIn("S-1001", body)
        status, _body, _ = self._call("/api/board/columns", data=b"{}")
        self.assertEqual(status, 401)

    def test_login_comes_back(self):
        for path in self.PAGES:
            status, location, _auth, _token = self._login(b"&next=" + path.encode())
            self.assertEqual((status, location), (303, path))

    def test_pages_and_unwatched_rows(self):
        _s, _l, auth, token = self._login()
        status, body, headers = self._call("/board", headers=auth)
        self.assertEqual((status, headers.get("Cache-Control")), (200, "no-store"))
        # 看板要存执行期：页面带 CSRF 令牌
        self.assertIn(f'<body data-csrf="{panel.csrf_token(self.config, token)}">', body)
        payload = json.loads(self._call("/api/board", headers=auth)[1])
        cells = payload["columns"][0]["cells"]
        self.assertEqual(cells["all"], {"count": 3, "frozen": 1})
        self.assertEqual(cells["dead"], {"count": 2, "frozen": 1})
        self.assertEqual(cells["hot"]["count"], 1)
        # 日报那边照旧：没勾巡查、24 小时外的那一行不进 report_rows
        overview, _err, _at = self.cache.view()
        snap = overview.projects[0]
        self.assertEqual([r.record_id for r in snap.report_rows], ["r1", "r2"])
        self.assertEqual([r.record_id for r in snap.unmonitored_rows], ["r3"])
        status, body, _ = self._call("/data?cat=dead", headers=auth)
        self.assertEqual(status, 200)
        self.assertIn("S-1003", body)
        self.assertIn("状态停在这一刻", body)
        self.assertNotIn("S-1001", visible_text(body).split("共")[1])

    def test_csv_downloads(self):
        _s, _l, auth, _t = self._login()
        for path, name in (("/board.csv", "board-20261208.csv"), ("/data.csv?cmin=30", "data-20261208.csv")):
            status, body, headers = self._call(path, headers=auth)
            self.assertEqual(status, 200, path)
            self.assertEqual(headers.get("Content-Type"), "text/csv; charset=utf-8")
            self.assertEqual(headers.get("Content-Disposition"), f'attachment; filename="{name}"')
            self.assertTrue(body.startswith("﻿"))
        # 评论数：r1 60，r2 / r3 80（rec 的默认值）
        body = self._call("/data.csv?cmin=70", headers=auth)[1]
        self.assertIn("S-1002", body)
        self.assertNotIn("S-1001", body)

    def test_saving_periods(self):
        _s, _l, auth, token = self._login()
        csrf = {**auth, panel.CSRF_HEADER: panel.csrf_token(self.config, token),
                "Content-Type": "application/json"}
        body = json.dumps({"base": None, "columns": [
            {"table_id": "tblA", "name": "A 第2期", "from": "2026-12-01", "to": "", "group": "current"}]})
        # 没有 CSRF 头：拒
        self.assertEqual(self._call("/api/board/columns", data=body.encode(), headers=auth)[0], 403)
        self.holder.value, saves = {}, self.holder.saves
        status, reply, _ = self._call("/api/board/columns", data=body.encode(), headers=csrf)
        self.assertEqual(status, 200, reply)
        self.assertEqual(self.holder.saves, saves + 1)
        stored = json.loads(reply)["stored_at"]
        payload = json.loads(self._call("/api/board", headers=auth)[1])
        self.assertEqual(payload["stored_at"], stored)
        self.assertEqual(payload["columns"][0]["column"]["name"], "A 第2期")
        # 拿旧的 base 再存：别人刚改过，拦下
        status, reply, _ = self._call("/api/board/columns", data=body.encode(), headers=csrf)
        self.assertEqual(status, 409)
        self.assertIn("刷新", json.loads(reply)["error"])
        # 格式不对
        bad = json.dumps({"base": stored, "columns": [{"table_id": "tblNope"}]})
        status, reply, _ = self._call("/api/board/columns", data=bad.encode(), headers=csrf)
        self.assertEqual(status, 400)
        self.assertEqual(self._call("/api/board/columns", data=b"{nope", headers=csrf)[0], 400)

    def test_main_page_links_to_both(self):
        _s, _l, auth, _t = self._login()
        body = self._call("/", headers=auth)[1]
        self.assertIn("<a href='/board'>", body)
        self.assertIn("<a href='/data'>", body)

    def test_no_business_table_write_and_no_extra_read(self):
        before = list(self.table.method_calls)
        self.assertEqual({c[0] for c in before}, {"fields_meta", "search"})
        _s, _l, auth, _t = self._login()
        for path in (*self.PAGES, *self.READS_ONLY, "/data?days=7&cmin=30"):
            self.assertEqual(self._call(path, headers=auth)[0], 200, path)
        self.assertEqual(self.table.method_calls, before, "看板和数据大库不该另读或写业务表")


class TestBoardColumnsHolder(unittest.TestCase):
    def test_reads_and_saves_through_the_settings_store(self):
        store = mock.Mock()
        store.get_json.return_value = {"at": 3, "columns": []}
        store.update_json.side_effect = lambda key, change, default: change({"at": 3, "columns": []})
        projects = mock.Mock(enabled=True)
        projects._store.return_value = store
        holder = panel.BoardColumns(projects, wall=lambda: 10.0)
        self.assertEqual(holder.raw(), ({"at": 3, "columns": []}, ""))
        store.get_json.assert_called_once_with(board.KEY, {})
        value = holder.save({"base": 3, "columns": [{"table_id": "tblA"}]},
                            overview(project([], label="项目A")))
        self.assertEqual(value, {"at": 10000, "columns": [
            {"table_id": "tblA", "name": "项目A", "from": "", "to": "", "group": "current"}]})
        self.assertEqual(store.update_json.call_args[0][0], board.KEY)

    def test_unreadable_store_does_not_break_the_page(self):
        projects = mock.Mock(enabled=True)
        projects._store.return_value.get_json.side_effect = feishu.FeishuError(1, "boom")
        raw, error = panel.BoardColumns(projects).raw()
        self.assertEqual(raw, {})
        self.assertIn("boom", error)

    def test_no_registry_no_saving(self):
        projects = mock.Mock(enabled=False)
        projects.why_disabled.return_value = "没配登记表"
        holder = panel.BoardColumns(projects)
        self.assertEqual(holder.raw(), ({}, "没配登记表"))
        with self.assertRaises(PermissionError):
            holder.save({"base": None, "columns": []}, overview())

    def test_settings_key_is_documented(self):
        from xhsearch import panel_settings
        self.assertEqual(panel_settings.KEY_BOARD_COLUMNS, board.KEY)
        self.assertIn(board.KEY, panel_settings.__doc__)


if __name__ == "__main__":
    unittest.main()
