"""数据大库按「方向」筛、排、导出，和「掉了的」（cat=drop）——2026-12 策略面板改版第 2 步 2a。

全是编的数据：项目叫 DEMO / ZETA，表是 tblDEMO / tblZETA，方向值是「流量-话题甲」「产品-话题乙」「贴型A」「款式B」，
素人编号 S-1001 这种。不起真的飞书。

钉的几件事（口径见 board.py 开头）：
* 「方向」面板只读：表里有这一列（或它的别名）才请求，同一趟 search，不多发请求；
* 一篇几行时方向取并集，显示的那一行在前、按行的顺序去重；起量时间取这几行里最早的；
* dir= 可以几个，任一命中；「（空）」= 表里有这一列、这一篇空着，表里没有这一列的帖不算空着；
* 筛选框里的方向按篇数从多到少、同数按名字，末尾「（空）」；
* sort=direction：按第一个方向值的字面排，空着的排最后，同方向评论数从高到低；
* parse_query / query_params 互逆（带 dir、sort=direction、cat=drop）；
* cat=drop = 失效类或风控中（看板本身没有这一行）；
* 导出 CSV 只在末尾追加「方向」「起量时间」两列，照旧防公式；/api/data 也带这两样。
"""

import json
import unittest
from urllib.parse import parse_qs, urlencode, urlparse

from xhsearch import board, panel, panel_view, summary
from xhsearch.config import Settings

from tests.test_board import NOW_MS, bj, overview, project, row
from tests.test_panel import healthy_meta
from tests.test_strategy import NOW, PERSONA, SpyTable, rec, visible_text, xhs

TOPIC_A = "流量-话题甲"
TOPIC_B = "产品-话题乙"
KIND = "贴型A"
STYLE = "款式B"
OLD_HEAD = ("项目", "素人编号", "撰稿人", "内容", "平台", "帖子链接", "发布时间", "发布时间来源",
            "评论数", "巡查状态", "流量状态", "置顶状态", "是否巡查", "最近检查时间", "表里几行",
            "表里这一行")


def drow(record_id, n=None, *, dirs=(), surge=None, **kw):
    """一行 ReportRow，带「方向」和「起量时间」。"""
    r = row(record_id, n, **kw)
    r.directions = tuple(dirs)
    r.surge_ms = surge
    return r


def demo_and_zeta():
    """DEMO 有「方向」那一列；ZETA 的表没有这一列（columns 里没有任何一个名字）。"""
    demo = project([
        drow("d1", 1, dirs=(TOPIC_A,), comments=40, checked=bj(12, 8, 11)),
        drow("d2", 1, dirs=(STYLE, TOPIC_A), comments=41, checked=bj(12, 8, 9), surge=bj(12, 3)),
        drow("d3", 2, dirs=(TOPIC_B,), comments=90, surge=bj(12, 6)),
        drow("d4", 3, dirs=(TOPIC_A,), comments=12, status="已失效"),
        drow("d5", 4, comments=55, tags=["风控中"]),                    # 方向空着
        drow("d6", 5, dirs=(KIND,), comments=33, tags=["风控中"], status="疑似受限"),
    ], label="DEMO", table_id="tblDEMO")
    demo.columns = frozenset({"反馈链接", "方向"})
    zeta = project([drow("z1", 1, comments=70, status="刷新失败")], label="ZETA", table_id="tblZETA")
    zeta.columns = frozenset({"反馈链接"})
    return overview(demo, zeta)


def search(ov=None, **params):
    query, problems = board.parse_query({k: v if isinstance(v, list) else [v]
                                         for k, v in params.items()})
    found = board.search(ov or demo_and_zeta(), Settings(), query, now_ms=NOW_MS)
    return [p.record_id for p in found.posts], found, problems


# ---------------------------------------------------------------- 一篇的方向

class TestPostDirections(unittest.TestCase):
    def posts(self):
        return {p.record_id: p for p in board.posts_of(demo_and_zeta().projects[0], Settings())}

    def test_union_of_the_rows_shown_row_first(self):
        post = self.posts()["d1"]            # d1 最近查过，是显示的那一行
        self.assertEqual(post.rows, 2)
        self.assertEqual(post.directions, (TOPIC_A, STYLE))

    def test_earliest_surge_of_the_rows(self):
        posts = self.posts()
        self.assertEqual(posts["d1"].surge_ms, bj(12, 3))
        self.assertIsNone(posts["d4"].surge_ms)

    def test_a_table_without_the_column_is_not_blank(self):
        demo = self.posts()
        self.assertTrue(demo["d5"].directions_known)
        self.assertEqual(demo["d5"].directions, ())
        zeta = board.posts_of(demo_and_zeta().projects[1], Settings())[0]
        self.assertFalse(zeta.directions_known)
        self.assertEqual(board.direction_values(zeta), ())
        self.assertEqual(board.direction_values(demo["d5"]), (board.BLANK_DIRECTION,))

    def test_only_the_rows_that_count(self):
        """同一篇有在管的行，就只看在管的那几行（和流量状态一个口径）：没勾巡查那一行的方向不并进来。"""
        snap = project([drow("w1", 1, dirs=(TOPIC_A,))],
                       unmonitored=[drow("u1", 1, dirs=(TOPIC_B,), adhoc=True, surge=bj(12, 1))])
        post = board.posts_of(snap, Settings())[0]
        self.assertEqual((post.directions, post.surge_ms), ((TOPIC_A,), None))


# ---------------------------------------------------------------- 筛

class TestFilter(unittest.TestCase):
    def test_any_of_the_picked_values(self):
        self.assertEqual(sorted(search(dir=TOPIC_A)[0]), ["d1", "d4"])
        self.assertEqual(sorted(search(dir=[STYLE, KIND])[0]), ["d1", "d6"])
        self.assertEqual(search(dir="没有这个方向")[0], [])

    def test_blank_is_only_tables_that_have_the_column(self):
        self.assertEqual(search(dir=board.BLANK_DIRECTION)[0], ["d5"])
        self.assertEqual(sorted(search(dir=[board.BLANK_DIRECTION, TOPIC_B])[0]), ["d3", "d5"])
        self.assertNotIn("z1", search(dir=board.BLANK_DIRECTION, t="tblZETA")[0])

    def test_with_other_filters(self):
        self.assertEqual(search(dir=TOPIC_A, cmin="20")[0], ["d1"])
        self.assertEqual(search(dir=TOPIC_A, t="tblZETA")[0], [])

    def test_options_by_count_then_name_blank_last(self):
        _ids, found, _ = search(t="tblZETA")        # 选项看这一趟所有帖子，不看筛了哪个项目
        # 按篇数：话题甲 2 篇（d1 那一篇两行只算一篇，d4 一篇），别的各 1 篇
        counts = {TOPIC_A: 2, TOPIC_B: 1, STYLE: 1, KIND: 1}
        want = sorted(counts, key=lambda d: (-counts[d], d)) + [board.BLANK_DIRECTION]
        self.assertEqual(found.directions, want)
        self.assertEqual(found.directions[0], TOPIC_A)

    def test_no_blank_option_when_no_table_has_the_column(self):
        zeta = demo_and_zeta().projects[1]
        _ids, found, _ = search(overview(zeta))
        self.assertEqual(found.directions, [])


# ---------------------------------------------------------------- 排

class TestSort(unittest.TestCase):
    def test_by_first_value_then_comments_blank_last(self):
        ids, _found, _ = search(sort="direction")
        firsts = {"d1": TOPIC_A, "d3": TOPIC_B, "d4": TOPIC_A, "d6": KIND}
        named = [i for i in ids if i in firsts]
        self.assertEqual(named, sorted(firsts, key=lambda i: (firsts[i],
                                                              -{"d1": 40, "d3": 90, "d4": 12, "d6": 33}[i])))
        # 空着的（含表里没有这一列的）排最后，彼此按评论数
        self.assertEqual(ids[-2:], ["z1", "d5"])
        self.assertEqual(ids.index("d1") + 1, ids.index("d4"), "同方向评论数从高到低")

    def test_listed_in_the_sort_box(self):
        self.assertEqual(board.SORTS[board.SORT_DIRECTION], "方向（同方向评论数从高到低）")


# ---------------------------------------------------------------- 查询串

class TestQueryString(unittest.TestCase):
    def test_round_trip(self):
        query, problems = board.parse_query({
            "t": ["tblDEMO"], "from": ["2026-12-01"], "to": ["2026-12-08"],
            "tag": ["爆贴", "大爆"], "dir": [TOPIC_A, board.BLANK_DIRECTION, TOPIC_A],
            "cat": ["drop"], "cmin": ["29"], "cmax": ["50"], "sort": ["direction"]})
        self.assertEqual(problems, [])
        self.assertEqual(query.dirs, (TOPIC_A, board.BLANK_DIRECTION))
        self.assertEqual((query.cat, query.sort), (board.CAT_DROP, board.SORT_DIRECTION))
        params = board.query_params(query)
        self.assertIn(("dir", TOPIC_A), params)
        again, problems = board.parse_query(parse_qs(urlparse("/data?" + urlencode(params)).query))
        self.assertEqual((again, problems), (query, []))

    def test_a_long_direction_is_kept_whole(self):
        long_dir = "流量-" + "话题甲" * 21                    # 63 个字，长过别的筛选框的 60 字
        demo = project([drow("d1", 1, dirs=(long_dir,), comments=40)], label="DEMO",
                       table_id="tblDEMO")
        demo.columns = frozenset({"反馈链接", "方向"})
        ids, found, problems = search(overview(demo), dir=long_dir)
        self.assertEqual((ids, problems), (["d1"], []))
        self.assertEqual(found.directions[0], long_dir)
        query, _ = board.parse_query({"dir": [long_dir]})
        self.assertEqual(query.dirs, (long_dir,))
        self.assertIn(("dir", long_dir), board.query_params(query))

    def test_no_dir_means_every_post(self):
        self.assertEqual(len(search()[0]), 6)
        self.assertEqual(board.query_params(board.parse_query({})[0]), [])


# ---------------------------------------------------------------- 掉了的

class TestDrop(unittest.TestCase):
    def test_dead_or_risk(self):
        # d4 已失效；d5 风控中；d6 疑似受限 + 风控中（失效类不算它，风控中算）；z1 刷新失败
        self.assertEqual(sorted(search(cat="drop")[0]), ["d4", "d5", "d6", "z1"])
        dead = set(search(cat="dead")[0])
        risk = set(search(cat="risk")[0])
        self.assertEqual(set(search(cat="drop")[0]), dead | risk)

    def test_only_in_the_data_library(self):
        self.assertIn(board.CAT_DROP, board.CATS)
        self.assertNotIn(board.CAT_DROP, [c for c, _l, _s in board.board_rows(Settings())])
        col = board.build(demo_and_zeta(), Settings(), board.BoardQuery(days=None),
                          now_ms=NOW_MS).columns[0]
        self.assertNotIn(board.CAT_DROP, col.cells)


# ---------------------------------------------------------------- 导出

class TestExport(unittest.TestCase):
    def test_three_columns_at_the_end(self):
        self.assertEqual(board.CSV_HEAD[:len(OLD_HEAD)], OLD_HEAD, "原来的列一个都不挪")
        self.assertEqual(board.CSV_HEAD[len(OLD_HEAD):], ("方向", "起量时间", "曝光量"))
        _ids, found, _ = search(sort="direction")
        lines = board.data_csv(found.posts).splitlines()
        self.assertTrue(lines[0].endswith(",表里这一行,方向,起量时间,曝光量"))
        two_rows = [line for line in lines if "record=d1" in line][0].split(",")
        self.assertEqual(two_rows[-3:], [f"{TOPIC_A}、{STYLE}", "2026-12-03 12:00", ""])
        blank = [line for line in lines if "record=z1" in line][0]
        self.assertTrue(blank.endswith(",,,"), "表里没有这一列、没起量、没曝光读数：三格空着")

    def test_formulas_are_defused(self):
        ov = demo_and_zeta()
        ov.projects[0].report_rows[2].directions = ("=1+1", "-话题", "@款式")
        _ids, found, _ = search(ov, t="tblDEMO", dir="=1+1")
        text = board.data_csv(found.posts)
        self.assertIn(",'=1+1、-话题、@款式,", text)

    def test_board_csv_has_them_too(self):
        result = board.build(demo_and_zeta(), Settings(), board.BoardQuery(days=None), now_ms=NOW_MS)
        lines = board.board_csv(result, Settings()).splitlines()
        self.assertTrue(lines[0].endswith(",方向,起量时间,曝光量"))

    def test_json_has_them(self):
        _ids, found, _ = search(t="tblDEMO", dir=STYLE)
        payload = json.loads(json.dumps(board.post_json(found.posts[0])))
        self.assertEqual((payload["directions"], payload["directions_known"], payload["surge_ms"]),
                         ([TOPIC_A, STYLE], True, bj(12, 3)))
        _ids, found, _ = search(t="tblZETA")
        self.assertFalse(board.post_json(found.posts[0])["directions_known"])


# ---------------------------------------------------------------- 页面

def data_page(**params):
    ids, found, problems = search(**params)
    query, _ = board.parse_query({k: v if isinstance(v, list) else [v] for k, v in params.items()})
    return panel_view.data_page(query=query, problems=problems, found=found, error="",
                                fetched_at=NOW_MS / 1000)


class TestPage(unittest.TestCase):
    def test_filter_box_keeps_what_was_picked(self):
        html = data_page(dir=[TOPIC_A, board.BLANK_DIRECTION])
        self.assertIn(f"name=dir value='{TOPIC_A}' checked>", html)
        self.assertIn(f"name=dir value='{board.BLANK_DIRECTION}' checked>", html)
        self.assertIn(f"name=dir value='{TOPIC_B}'>", html)
        picks = html[html.index("方向（任一"):]
        picks = picks[:picks.index("</div></div>")]
        self.assertLess(picks.index(TOPIC_A), picks.index(KIND))
        self.assertTrue(picks.rstrip().endswith(f"{board.BLANK_DIRECTION}</label>"))
        self.assertIn("href='/data.csv?dir=", html)

    def test_sort_and_drop_are_in_the_dropdowns(self):
        html = data_page(sort="direction", cat="drop")
        self.assertIn("<option value='direction' selected>方向（同方向评论数从高到低）</option>", html)
        self.assertIn("<option value='drop' selected>掉了的（失效类或风控中）</option>", html)

    def test_the_column(self):
        html = data_page(sort="direction")
        self.assertIn("<th>流量状态</th><th class='sorted' aria-sort=descending>方向", html)
        self.assertIn("</span></th><th>置顶状态</th>", html, "实际排序列加重、标方向，其余列照旧")
        self.assertIn(f"<td class=c-dir>{TOPIC_A}、{STYLE}</td>", html)
        self.assertIn("<td class=c-dir><span class=muted title='这张表没有「方向」这一列'>—</span></td>", html)
        self.assertIn("<td class=c-dir><span class=muted>—</span></td>", html)
        self.assertNotIn("<td class=c-dir>空", html)

    def test_two_new_quick_links(self):
        html = data_page()
        quick = html[html.index("<p class=dl-quick>"):]
        quick = quick[:quick.index("</p>")]
        self.assertIn("<a href='/data?cmin=29&amp;cmax=50'>差一点到线的（评论 30～49 条）</a>", quick)
        hot = urlencode([("tag", "爆贴"), ("tag", "大爆"), ("sort", "direction")]).replace("&", "&amp;")
        self.assertIn(f"<a href='/data?{hot}'>所有项目的爆贴、大爆，按方向排</a>", quick)
        # 两个链接点过去：差一点到线 = 评论 30～49 条
        ids, _found, _ = search(cmin="29", cmax="50")
        self.assertEqual(sorted(ids), ["d1", "d6"])

    def test_values_are_escaped(self):
        bad = "<img src=x onerror=alert(1)>"
        ov = demo_and_zeta()
        ov.projects[0].report_rows[0].directions = (bad,)
        query, _ = board.parse_query({})
        found = board.search(ov, Settings(), query, now_ms=NOW_MS)
        html = panel_view.data_page(query=query, problems=[], found=found, error="", fetched_at=1.0)
        self.assertNotIn(bad, html)
        self.assertIn("&lt;img src=x", html)

    def test_units_spaced(self):
        import re
        text = re.sub(r"<[^>]+>", "", data_page())
        self.assertEqual(re.findall(r"\d(天|行|个|条|次|张|轮|篇)", text), [])
        self.assertIn("差一点到线的（评论 30～49 条）", visible_text(data_page()))


# ---------------------------------------------------------------- 读表：同一趟 search，表里有才请求

class TestPanelReads(unittest.TestCase):
    def collect(self, names, cells):
        table = SpyTable([rec("r1", xhs(1), persona="S-1001", **cells)])
        meta = healthy_meta()
        meta[PERSONA] = {"type": 1, "ui_type": "", "options": None}
        for name in names:
            meta[name] = {"type": 3, "ui_type": "", "options": None}
        table.fields_meta.return_value = meta
        ov = panel.collect([("DEMO", table)], Settings(), {}, now=NOW)
        return table, ov.projects[0]

    def test_the_first_name_the_table_has_rides_the_same_search(self):
        table, snap = self.collect(("笔记方向", "帖子方向"), {"笔记方向": [TOPIC_A, STYLE]})
        self.assertEqual([c[0] for c in table.method_calls], ["fields_meta", "search"])
        requested = table.search.call_args[0][0]
        self.assertIn("笔记方向", requested)
        for name in ("方向", "内容方向", "帖子方向"):
            self.assertNotIn(name, requested)
        self.assertEqual(snap.report_rows[0].directions, (TOPIC_A, STYLE))
        self.assertTrue(summary.has_direction_column(snap))

    def test_the_standard_name_wins(self):
        table, snap = self.collect(("方向", "内容方向"), {"方向": "流量贴"})
        requested = table.search.call_args[0][0]
        self.assertIn("方向", requested)
        self.assertNotIn("内容方向", requested)
        self.assertEqual(snap.report_rows[0].directions, ("流量贴",))

    def test_never_requested_when_the_table_lacks_it(self):
        """按名字请求表里没有的列，整个 search 会报错、一行都读不回来。"""
        table, snap = self.collect((), {})
        requested = table.search.call_args[0][0]
        for name in summary.DIRECTION_NAMES:
            self.assertNotIn(name, requested)
        self.assertFalse(summary.has_direction_column(snap))
        post = board.posts_of(snap, Settings())[0]
        self.assertFalse(post.directions_known)

    def test_never_written(self):
        table, _snap = self.collect(("方向",), {"方向": TOPIC_A})
        self.assertEqual({c[0] for c in table.method_calls}, {"fields_meta", "search"})


if __name__ == "__main__":
    unittest.main()
