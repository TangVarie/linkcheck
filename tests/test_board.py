"""流量看板（/board）和数据大库（/data）：xhsearch/board.py + panel_view.board_page / data_page。

全是编的数据：项目叫「项目A / 项目B」，素人编号是 S-1001 这种，表是 tblA / tblB。不起真的飞书。

钉的几件事（口径见 board.py 开头，2026-12-08 运营定）：
* 按帖子数：同一张表里同一篇几行只算一篇；链接空着的行不算；
* 疑似受限 / 已失效 / 刷新失败一篇只算一次，带「风控中」的不算进去（另说一句几篇）；
* 爆贴、大爆只认精确的选项名，一篇只算一档；
* 没勾巡查的行也算，标成状态停在最后一次检查；同一篇有在管的行就只看在管的；
* 看板是一个筛选（2026-12-08 运营定）：时间范围按发布时间，可以选最近几天、不限（days=all）、
  或者从哪天到哪天（北京时间日期含头含尾，填了日期就不看最近几天）；限了时间又算不出发布时间的不算，
  单说几篇。查询串里什么时间都没写 = 按各项目执行期（2026-12-10 起，见 test_board_periods.py），
  没填执行期的项目算已结束、不限时间（2026-12-11 起）；
* 一列一个项目；没勾项目时这段时间一篇都没有的不摆，页面下面点名；勾了的照摆；
* 看板上一格的数字点过去，数据大库筛出来的正好是那几篇（时间、项目、分类同一套查询串）；
* 唯一存的是各项目执行期（「面板设置」board.periods，见 test_board_periods.py）；路由都要登录；
  不写业务表、不多读。
"""

import json
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from unittest import mock
from urllib.parse import parse_qs, urlencode, urlparse

from xhsearch import board, panel, panel_view, summary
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


def build(*projects, query=None, settings=None):
    """query 不给 = 看板默认（最近 30 天、所有这段时间有帖子的项目）。"""
    return board.build(overview(*projects), settings or Settings(), query, now_ms=NOW_MS)


ALL_TIME = board.BoardQuery(days=None)      # 不限时间


def page(result, *, error="", problems=(), fetched_at=1.0, **kw):
    return panel_view.board_page(query=result.query, problems=list(problems), board=result,
                                 error=error, fetched_at=fetched_at, **kw)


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
        html = page(build(project([row("r1", 1, status="疑似受限", tags=["风控中"])])),
                    fetched_at=NOW_MS / 1000)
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


# ---------------------------------------------------------------- 时间范围、项目

class TestTimeRange(unittest.TestCase):
    def test_last_30_days_including_today(self):
        # 今天 12-08：最近 30 天 = 11-09 0 点到 12-08 23:59（北京时间）。BoardQuery() 就是统一的最近 30 天
        p = project([row("a", 1, publish=bj(11, 9, 0, 0)),      # 第一天 0 点：算
                     row("b", 2, publish=bj(11, 8, 23, 59)),    # 前一天：不算
                     row("c", 3, publish=bj(12, 8, 23, 59))])   # 今天最后一分钟：算
        self.assertEqual(sorted(x.record_id for x in build(p).columns[0].posts), ["a", "c"])
        # 查询串里什么时间都没写 = 按各项目执行期；没填执行期的项目（已结束）不限时间
        query, problems = board.parse_board_query({})
        self.assertEqual((query, problems), (board.BoardQuery(per_project=True, unset_all=True), []))
        self.assertEqual((query.limited, query.window(NOW_MS), query.time_params()), (False, (None, None), []))
        self.assertEqual(query.range_text(NOW_MS), "不限时间")
        # 策略面板直接拼的 BoardQuery(per_project=True)（不带 unset_all）：没设的照旧最近 30 天
        strategy = board.BoardQuery(per_project=True)
        self.assertEqual((strategy.limited, strategy.time_params(), strategy.range_text(NOW_MS)),
                         (True, [("days", "30")], "最近 30 天（11.9-12.8）"))
        self.assertEqual(board.DEFAULT_DAYS, 30)
        self.assertEqual(board.parse_board_query({"days": ["7"]})[0].range_text(NOW_MS),
                         "最近 7 天（12.2-12.8）")

    def test_days_all_is_every_post(self):
        query, problems = board.parse_board_query({"days": ["all"]})
        self.assertEqual((query, problems), (ALL_TIME, []))
        self.assertFalse(query.limited)
        p = project([row("a", 1, publish=bj(1, 1, year=2025)), row("b", 2)])
        self.assertEqual(len(build(p, query=query).columns[0].posts), 2)
        self.assertEqual(len(build(p).columns[0].posts), 1)
        self.assertEqual(query.range_text(NOW_MS), "不限时间")
        self.assertEqual(board.board_params(query), [("days", "all")])

    def test_dates_are_beijing_and_inclusive_and_win_over_days(self):
        p = project([row("a", 1, publish=bj(11, 13, 0, 0)),     # 开始那天 0 点：算
                     row("b", 2, publish=bj(11, 12, 23, 59)),   # 前一天：不算
                     row("c", 3, publish=bj(12, 8, 23, 59)),    # 结束那天最后一分钟：算
                     row("d", 4, publish=bj(12, 9, 0, 0))])     # 结束后一天 0 点：不算
        query, problems = board.parse_board_query(
            {"days": ["7"], "from": ["2026-11-13"], "to": ["2026-12-08"]})
        self.assertEqual((query.days, query.start, query.end, problems),
                         (None, "2026-11-13", "2026-12-08", []))
        self.assertEqual(sorted(x.record_id for x in build(p, query=query).columns[0].posts),
                         ["a", "c"])
        self.assertEqual(query.range_text(NOW_MS), "11.13-12.8")

    def test_open_ended_dates(self):
        p = project([row("a", 1, publish=bj(11, 1)), row("b", 2, publish=bj(12, 1))])
        before = board.BoardQuery(days=None, end="2026-11-15")
        after = board.BoardQuery(days=None, start="2026-11-13")
        self.assertEqual([x.record_id for x in build(p, query=before).columns[0].posts], ["a"])
        self.assertEqual([x.record_id for x in build(p, query=after).columns[0].posts], ["b"])
        self.assertEqual(before.range_text(NOW_MS), "11.15 以前")
        self.assertEqual(after.range_text(NOW_MS), "11.13 以后")
        self.assertEqual(board.BoardQuery(days=None, start="2025-12-01", end="2026-01-31")
                         .range_text(NOW_MS), "2025.12.1-1.31")

    def test_bad_input_is_said_and_falls_back_to_30_days(self):
        query, problems = board.parse_board_query({"days": ["abc"]})
        self.assertEqual(query, board.BoardQuery())
        self.assertIn("最近 30 天", problems[0])
        query, problems = board.parse_board_query({"from": ["12/01"]})
        self.assertEqual((query.start, query.days), ("", 30))
        self.assertIn("YYYY-MM-DD", problems[0])
        query, problems = board.parse_board_query({"from": ["2026-12-05"], "to": ["2026-12-03"]})
        self.assertEqual((query.start, query.end), ("2026-12-03", "2026-12-05"))
        self.assertIn("对调", problems[0])

    def test_query_string_round_trips(self):
        for params in ({}, {"days": ["7"]}, {"days": ["all"]}, {"from": ["2026-11-13"]},
                       {"t": ["tblA", "tblB"], "from": ["2026-11-13"], "to": ["2026-12-08"]}):
            query, _ = board.parse_board_query(params)
            again, problems = board.parse_board_query(parse_qs(urlparse(
                "/board?" + urlencode(board.board_params(query))).query))
            self.assertEqual((again, problems), (query, []), params)

    def test_inferred_publish_time_is_used_and_unknown_is_left_out_and_said(self):
        p = project([row("a", 1, publish=bj(12, 1), inferred=True), row("b", 2)])
        p.report_rows[1].publish_ms = None
        limited = build(p).columns[0]
        self.assertEqual([x.record_id for x in limited.posts], ["a"])
        self.assertEqual(limited.no_time, 1)
        self.assertIn("1 篇算不出发布时间", visible_text(page(build(p))))
        unlimited = build(p, query=ALL_TIME).columns[0]
        self.assertEqual((len(unlimited.posts), unlimited.no_time), (2, 0))

    def test_a_project_with_only_undated_posts_still_shows(self):
        p = project([row("b", 2)])
        p.report_rows[0].publish_ms = None
        result = build(p)
        self.assertEqual(([c.label for c in result.columns], result.empty), (["项目A"], []))
        self.assertEqual((result.columns[0].cells[board.CAT_ALL].count, result.columns[0].no_time),
                         (0, 1))


class TestProjects(unittest.TestCase):
    def test_one_column_per_project_in_panel_order(self):
        result = build(project([row("a1", 1)]),
                       project([row("b1", 1)], label="项目B", table_id="tblB"))
        self.assertEqual([c.label for c in result.columns], ["项目A", "项目B"])
        self.assertEqual(result.tables, [("tblA", "项目A"), ("tblB", "项目B")])

    def test_projects_with_nothing_in_the_window_are_left_out_and_named(self):
        a = project([row("a1", 1)])
        old = project([row("b1", 1, publish=bj(9, 1))], label="项目B", table_id="tblB")
        none = project([], label="项目C", table_id="tblC")
        failed = project([], label="项目D", table_id="tblD", error="读记录失败：x")
        failed.report_rows = None
        result = build(a, old, none, failed)
        self.assertEqual([c.label for c in result.columns], ["项目A", "项目D"])   # 读表失败的照摆
        self.assertEqual(result.empty, ["项目B", "项目C"])
        self.assertIn("这段时间一篇都没有、没摆出来的项目：项目B、项目C", visible_text(page(result)))
        # 放宽到不限，项目B 就上来了
        self.assertEqual([c.label for c in build(a, old, none, query=ALL_TIME).columns],
                         ["项目A", "项目B"])

    def test_picked_projects_show_even_when_empty(self):
        a = project([row("a1", 1)])
        old = project([row("b1", 1, publish=bj(9, 1))], label="项目B", table_id="tblB")
        result = build(a, old, query=board.BoardQuery(tables=("tblB", "tblGone")))
        self.assertEqual([c.label for c in result.columns], ["项目B"])
        self.assertEqual(result.columns[0].cells[board.CAT_ALL].count, 0)
        self.assertEqual((result.empty, result.unknown_tables), ([], 1))
        self.assertIn("面板上没有了", visible_text(page(result)))

    def test_nothing_at_all(self):
        result = build(project([row("a1", 1, publish=bj(9, 1))]))
        self.assertEqual((result.columns, result.empty), ([], ["项目A"]))
        html = page(result)
        self.assertIn("这段时间一篇帖子都没有", html)
        self.assertNotIn("data-copy=bdTsv", html)


class TestUnknownColumns(unittest.TestCase):
    def test_missing_columns_are_pending_not_zero(self):
        p = project([row("r1", 1, tags=["爆贴"], status="已失效")],
                    report_tags_available=False, report_checked_available=False)
        got = counts(build(p).columns[0])
        self.assertEqual(got[board.CAT_ALL], 1)
        for cat in (board.CAT_DEAD, board.CAT_RISK, board.CAT_HOT, board.CAT_SUPER):
            self.assertIsNone(got[cat], cat)
        self.assertIn("待核实", page(build(p)))

    def test_a_failed_table_says_so(self):
        p = project([], error="读记录失败：x")
        p.report_rows = None
        result = build(p)
        self.assertEqual(result.columns[0].error, "读记录失败：x")
        self.assertIn("读表失败", page(result))
        self.assertIn("读表失败", board.board_tsv(result, Settings()))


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
        """看板上每一格的数字点过去，数据大库筛出来的就是那几篇（同一套口径、同一段时间）。"""
        ov = two_projects()
        for query in (board.BoardQuery(), board.BoardQuery(days=7), ALL_TIME,
                      board.BoardQuery(days=None, start="2026-12-02", end="2026-12-05"),
                      board.BoardQuery(days=None, start="2026-12-03"),
                      board.BoardQuery(days=None, end="2026-11-30")):
            result = board.build(ov, Settings(), query, now_ms=NOW_MS)
            self.assertTrue(result.columns, query)
            for col in result.columns:
                for cat, _label, _sub in board.board_rows(Settings()):
                    link = board.data_link(col.table_id, query, cat)
                    got, problems = board.parse_query(parse_qs(urlparse(link).query))
                    found = board.search(ov, Settings(), got, now_ms=NOW_MS)
                    want = sorted(p.record_id for p in col.posts if p.has(cat))
                    self.assertEqual(sorted(p.record_id for p in found.posts), want,
                                     (query, col.label, cat))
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
        result = board.build(two_projects(), Settings(), ALL_TIME, now_ms=NOW_MS)
        lines = board.board_csv(result, Settings()).splitlines()
        self.assertTrue(lines[0].startswith("\ufeff时间范围,分类,项目,素人编号"))
        dead = [line for line in lines if ",疑似受限 / 已失效 / 刷新失败," in line]
        self.assertEqual(len(dead), 2)
        self.assertTrue(all(line.startswith("不限时间,") for line in lines[1:]))
        self.assertFalse(any(",这段时间发的帖子," in line for line in lines))

    def test_tsv_for_pasting(self):
        result = board.build(two_projects(), Settings(), board.BoardQuery(), now_ms=NOW_MS)
        lines = board.board_tsv(result, Settings()).split("\n")
        # 第一行：都没填执行期 = 都是已结束；下面左上角是时间范围（项目A 的 a3 是 11-01 发的，不在最近 30 天里）
        self.assertEqual(lines.pop(0).split("\t"), ["项目状态", "已结束", "已结束"])
        self.assertEqual(lines[0].split("\t"), ["最近 30 天（11.9-12.8）", "项目A", "项目B"])
        self.assertEqual(lines[1].split("\t"), ["这段时间发的帖子", "4", "1"])
        self.assertEqual(lines[3].split("\t")[0], "其中 已失效（帖子被删除 / 隐藏）")
        self.assertEqual([line.split("\t")[0] for line in lines[-2:]], ["爆贴预备", "建议投流"])

    def test_tsv_defuses_formulas_in_names(self):
        """项目名是人填的：「=1+1」「@x」复制出去前面加 '，粘进 Excel 不当公式算（和 CSV 一样）。"""
        result = build(project([row("r1", 1)], label="=1+1"),
                       project([row("r2", 1)], label="@项目", table_id="tblB"))
        lines = board.board_tsv(result, Settings()).split("\n")
        self.assertEqual(lines[1].split("\t")[1:], ["'=1+1", "'@项目"])
        for line in lines:
            for cell in line.split("\t"):
                self.assertFalse(cell.startswith(board._FORMULA_LEAD), cell)


# ---------------------------------------------------------------- 页面

class TestPages(unittest.TestCase):
    def test_feishu_text_is_escaped(self):
        bad = "<img src=x onerror=alert(1)>"
        p = project([row("r1", 1, persona=bad, label=bad, tags=[bad], status="已失效")],
                    label=bad)
        html = page(build(p, query=board.BoardQuery(tables=("tblA", bad))), error=bad,
                    problems=[bad])
        self.assertNotIn(bad, html)
        query, _ = board.parse_query({})
        found = board.search(overview(p), Settings(), query, now_ms=NOW_MS)
        html = panel_view.data_page(query=query, problems=[bad], found=found, error=bad,
                                    fetched_at=1.0)
        self.assertNotIn(bad, html)

    def test_tables_scroll_in_their_own_box_and_units_are_spaced(self):
        import re
        p = two_projects().projects
        pages = [page(build(*p)), page(build(*p, query=board.BoardQuery(tables=("tblNope",))))]
        query, _ = board.parse_query({})
        pages.append(panel_view.data_page(query=query, problems=[], found=board.search(
            overview(*p), Settings(), query, now_ms=NOW_MS), error="", fetched_at=1.0))
        for html in pages:
            for m in re.finditer(r"<table", html):
                self.assertIn("tablewrap", html[max(0, m.start() - 120):m.start()])
            text = re.sub(r"<[^>]+>", "", html)
            self.assertEqual(re.findall(r"\d(天|行|个|条|次|张|轮|篇)", text), [])

    def test_filter_form_keeps_what_was_picked(self):
        p = two_projects().projects
        html = page(build(*p, query=board.BoardQuery(days=7, tables=("tblB",))))
        self.assertIn("<form class=dl-form method=get action=/board>", html)
        self.assertIn("<option value='7' selected>最近 7 天</option>", html)
        self.assertIn("<option value='all'>不限</option>", html)
        self.assertIn("name=t value='tblB' checked>", html)
        self.assertIn("href='/board.csv?t=tblB&amp;days=7'", html)
        self.assertIn("清空（回到各项目执行期）", html)
        self.assertIn("<a class=act href='/board?t=tblB'>按各项目执行期</a>", html)  # 回到默认，项目照留
        self.assertIn("<body data-csrf=\"\">", html)  # 没接上执行期：不带 CSRF 令牌，也没有保存按钮
        self.assertNotIn("<form id=bdPeriods", html)
        html = page(build(*p, query=board.BoardQuery(days=None, start="2026-11-13")))
        self.assertIn("name=from value='2026-11-13'", html)
        self.assertIn("<option value='' selected>按右边的日期</option>", html)
        self.assertIn("href='/board.csv?from=2026-11-13'", html)
        html = page(build(*p, query=ALL_TIME))
        self.assertIn("<option value='all' selected>不限</option>", html)
        self.assertIn("href='/board.csv?days=all'", html)
        self.assertIn("不限时间", visible_text(html))
        # 数字的链接带着同一段时间
        self.assertIn("href='/data?t=tblA&amp;days=30&amp;cat=dead'", page(build(*p)))

    def test_still_loading(self):
        # 2026-12-13：不再叫人「几秒钟后刷新这一页」，页面隔几秒自己重开（_first_read_empty）。
        query, _ = board.parse_query({})
        for html in (panel_view.board_page(query=board.BoardQuery(), problems=[], board=None, error="",
                                           fetched_at=0),
                     panel_view.data_page(query=query, problems=[], found=None, error="", fetched_at=0)):
            self.assertIn("正在读飞书，第一次要几秒，好了自动出来。", html)
            self.assertIn("<script>setTimeout(function(){location.reload()},4000)</script>", html)
            self.assertNotIn("几秒钟后刷新这一页", html)

    def test_first_read_failed_does_not_keep_reloading(self):
        # 第一次就没读成（一份数都没有）：不重开（重开拿到的还是同一个错，页面一直闪），也不说「下面还是之前读到的数」。
        query, _ = board.parse_query({})
        err = "读登记表失败：TimeoutError"
        for html in (panel_view.board_page(query=board.BoardQuery(), problems=[], board=None, error=err,
                                           fetched_at=0),
                     panel_view.data_page(query=query, problems=[], found=None, error=err, fetched_at=0)):
            # 页面脚本里存执行期成功后也有一句 location.reload()，所以钉的是到点重开的那一段
            self.assertNotIn("setTimeout(function(){location.reload()}", html)
            self.assertNotIn(panel_view.FIRST_READ, html)
            self.assertNotIn(panel_view.READ_FAILED, html)
            self.assertIn(panel_view.FIRST_READ_FAILED, html)
            # 团队里没有技术，叫人求助一律「截图发 owner」（12-13 夜）。
            self.assertEqual(panel_view.FIRST_READ_FAILED,
                             "第一次读飞书没读成，过几分钟再开这一页；还这样截图发 owner。")
            self.assertNotIn("截图给技术", html)
            self.assertIn(f"<div class=empty title='{err}'>", html, "错误原话只在悬停提示里")
        # 看不懂的筛选条件照旧说
        bad_query, problems = board.parse_query({"cmin": ["abc"]})
        self.assertTrue(problems)
        html = panel_view.data_page(query=bad_query, problems=problems, found=None, error=err, fetched_at=0)
        self.assertIn(problems[0], html)
        # 手里有一份旧数、这一趟没读成：还是 READ_FAILED，不是空状态
        html = page(build(project([row("a1", 1)])), error=err)
        self.assertIn(panel_view.READ_FAILED, html)
        self.assertNotIn(panel_view.FIRST_READ_FAILED, html)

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
        # 换主题、「复制数字」，和唯一一个写请求：存各项目执行期（带 CSRF 头）
        self.assertEqual(script.count("fetch("), 1)
        self.assertIn('fetch("/api/board/periods"', script)
        self.assertIn('"X-Panel-Token"', script)
        for word in ("XMLHttpRequest", "/api/board/columns"):
            self.assertNotIn(word, script)


class TestReadOnlyModule(unittest.TestCase):
    def test_board_module_never_reaches_feishu_or_providers(self):
        imported = _imported_modules(board)
        for name in ("feishu", "providers", "runner", "transport", "panel"):
            self.assertNotIn(name, imported)
        for name in _called_names(board):
            self.assertFalse(name.startswith(("feishu.", "providers.", "runner.", "transport.")),
                             name)


# ---------------------------------------------------------------- 路由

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
            # 40 天前发的：默认的最近 30 天里没有，选「不限」才有
            rec("r4", xhs(4), persona="S-1004", days=40, checked_hours=72, **{F.monitoring: False}),
        ])
        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0,
                                       cache_seconds=999)
        cls.cache = panel.Cache(
            lambda: panel.collect([("项目A", cls.table)], Settings(), {}, now=NOW), ttl=999)
        cls.cache.refresh()
        cls.server = panel.build_server(cls.config, cls.cache, settings=Settings(),
                                        host="localhost")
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
        status, _body, _ = self._call("/api/board/periods", data=b"{}")
        self.assertEqual(status, 401)

    def test_login_comes_back(self):
        for path in self.PAGES:
            status, location, _auth, _token = self._login(b"&next=" + path.encode())
            self.assertEqual((status, location), (303, path))

    def test_pages_and_unwatched_rows(self):
        _s, _l, auth, _token = self._login()
        status, body, headers = self._call("/board", headers=auth)
        self.assertEqual((status, headers.get("Cache-Control")), (200, "no-store"))
        self.assertIn("<body data-csrf=\"\">", body)  # 没接执行期：什么都存不了，不带令牌
        self.assertIn("最近 30 天", visible_text(body))
        payload = json.loads(self._call("/api/board", headers=auth)[1])
        # 默认按各项目执行期（查询串什么时间都不带）；一个都没填 = 都是已结束、不限时间
        self.assertEqual((payload["range"], payload["query"], payload["problems"], payload["per_project"]),
                         ("不限时间", [], [], True))
        self.assertEqual((payload["columns"][0]["group"], payload["columns"][0]["cells"]["all"]),
                         ("ended", {"count": 4, "frozen": 2}))
        payload = json.loads(self._call("/api/board?days=30", headers=auth)[1])
        self.assertEqual(payload["range"], "最近 30 天（11.9-12.8）")
        cells = payload["columns"][0]["cells"]
        self.assertEqual(cells["all"], {"count": 3, "frozen": 1})
        self.assertEqual(cells["dead"], {"count": 2, "frozen": 1})
        self.assertEqual(cells["hot"]["count"], 1)
        everything = json.loads(self._call("/api/board?days=all", headers=auth)[1])
        self.assertEqual((everything["range"], everything["columns"][0]["cells"]["all"]),
                         ("不限时间", {"count": 4, "frozen": 2}))
        week = json.loads(self._call("/api/board?days=7&t=tblA", headers=auth)[1])
        self.assertEqual(week["columns"][0]["cells"]["all"]["count"], 3)
        bad = json.loads(self._call("/api/board?days=nope", headers=auth)[1])
        self.assertEqual((bad["range"], len(bad["problems"])), ("最近 30 天（11.9-12.8）", 1))
        # 日报那边照旧：没勾巡查、24 小时外的那一行不进 report_rows
        overview, _err, _at = self.cache.view()
        snap = overview.projects[0]
        self.assertEqual([r.record_id for r in snap.report_rows], ["r1", "r2"])
        self.assertEqual([r.record_id for r in snap.unmonitored_rows], ["r3", "r4"])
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

    def test_the_old_period_api_is_gone(self):
        """以前存执行期的 POST 撤了：登录、带 CSRF 头也是 404，什么都不写。"""
        _s, _l, auth, token = self._login()
        csrf = {**auth, panel.CSRF_HEADER: panel.csrf_token(self.config, token),
                "Content-Type": "application/json"}
        body = json.dumps({"base": None, "columns": [{"table_id": "tblA", "from": "2026-12-01"}]})
        status, _reply, _ = self._call("/api/board/columns", data=body.encode(), headers=csrf)
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(self._call("/api/board", headers=auth)[1])["range"], "不限时间")

    def test_board_csv_follows_the_filter(self):
        _s, _l, auth, _t = self._login()
        recent = self._call("/board.csv?days=30", headers=auth)[1]
        everything = self._call("/board.csv?days=all", headers=auth)[1]
        self.assertTrue(recent.startswith("\ufeff时间范围,分类,"))
        self.assertNotIn("S-1004", recent)
        self.assertIn("不限时间,", everything)

    def test_main_page_links_to_both(self):
        _s, _l, auth, _t = self._login()
        body = self._call("/monitor", headers=auth)[1]
        self.assertIn("<a href='/board'>", body)
        self.assertIn("<a href='/data'>", body)

    def test_no_business_table_write_and_no_extra_read(self):
        before = list(self.table.method_calls)
        self.assertEqual({c[0] for c in before}, {"fields_meta", "search"})
        _s, _l, auth, _t = self._login()
        for path in (*self.PAGES, *self.READS_ONLY, "/data?days=7&cmin=30", "/board?days=all",
                     "/board?from=2026-11-13&to=2026-12-08&t=tblA", "/board.csv?days=7"):
            self.assertEqual(self._call(path, headers=auth)[0], 200, path)
        self.assertEqual(self.table.method_calls, before, "看板和数据大库不该另读或写业务表")


class TestOldStore(unittest.TestCase):
    def test_the_old_column_store_stays_gone(self):
        """12-08 那一版（一个项目好几段、手动分组）撤掉了；12-10 回来的是一个项目一段（board.periods）。"""
        from xhsearch import panel_settings
        self.assertFalse(hasattr(panel, "BoardColumns"))
        self.assertFalse(hasattr(panel_settings, "KEY_BOARD_COLUMNS"))
        for name in ("Column", "stored_columns", "known_tables"):
            self.assertFalse(hasattr(board, name), name)
        self.assertEqual(board.KEY, "board.periods")
        doc = panel_settings.__doc__
        self.assertIn("不再用", doc[doc.index("board.columns"):][:80])


if __name__ == "__main__":
    unittest.main()
