"""素人发帖明细（/people）：xhsearch/people.py + panel_view.people_page。

全是编的数据：品牌叫「品牌A / 品牌B」，素人编号是 S-1001、757 这种，表是 tblA / tblB。不起真的飞书。

钉的几件事（口径见 people.py 开头，2026-12-08 运营要的）：
* 一行明细 = 一张表里的一篇：同一篇几行只算一篇，链接空着的不算，没勾巡查的也算；
* 编号 = 素人编号 + 品牌 + 空格 + 发帖日期 YYMMDD（北京日期），和运营那张素人总表一个拼法；
* 素人编号空着的不进明细，页面上说几篇；全角、多余空格不当成另一个人；
* 按人合：「至少 N 天没发」「最近一次发帖早于某天」都按所有品牌里最近那一篇算；
* 纯素人 / 粉丝团：编号纯数字是纯素人，带前缀（YR12、小鱼干3）是粉丝团，两样都能筛，认不出的单列；
* 导出 CSV、复制四列都防公式；路由都要登录；不另读、不写业务表。
"""

import json
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from xhsearch import panel, panel_view, people
from xhsearch.config import Settings

from tests.test_board import NOW_MS, bj, overview, project, row
from tests.test_panel import GOOD_PASSWORD, _called_names, _imported_modules
from tests.test_strategy import F, NOW, FrozenDatetime, SpyTable, rec, visible_text, xhs


def two_brands():
    """品牌A：S-1001 发了 3 篇（12-01、11-20，另有一篇两行），S-1002 一篇 11-10；
    品牌B：S-1001 一篇 11-25，S-1003 一篇 12-05，还有一篇素人编号空着。"""
    a = project([row("a1", 1, persona="S-1001", publish=bj(12, 1)),
                 row("a2", 2, persona="S-1001", publish=bj(11, 20)),
                 row("a3", 3, persona="S-1001", publish=bj(11, 18)),
                 row("a4", 3, persona="S-1001", publish=bj(11, 18)),
                 row("a5", 4, persona="S-1002", publish=bj(11, 10))],
                label="品牌A", table_id="tblA")
    b = project([row("b1", 11, persona="S-1001", publish=bj(11, 25)),
                 row("b2", 12, persona="S-1003", publish=bj(12, 5)),
                 row("b3", 13, persona="", publish=bj(12, 2))],
                label="品牌B", table_id="tblB")
    return overview(a, b)


def search(ov=None, **params):
    query, problems = people.parse_query({k: v if isinstance(v, list) else [v]
                                          for k, v in params.items()})
    found = people.search(ov or two_brands(), Settings(), query, now_ms=NOW_MS)
    return query, problems, found


# ---------------------------------------------------------------- 明细

class TestEntries(unittest.TestCase):
    def test_one_line_per_post_per_table(self):
        got = people.collect(two_brands(), Settings())
        self.assertEqual(len(got.entries), 6)       # A 4 篇（a3、a4 是同一篇）+ B 2 篇
        self.assertEqual(got.blank_persona, 1)
        self.assertEqual([e.brand for e in got.entries if e.persona == "S-1001"],
                         ["品牌A", "品牌B", "品牌A", "品牌A"])
        # 发帖日期新的在前
        days = [e.day for e in got.entries]
        self.assertEqual(days, sorted(days, reverse=True))

    def test_code_matches_the_ops_sheet(self):
        """「757XIWU第1期型号A 260804」：素人编号 + 品牌 + 空格 + YYMMDD。"""
        p = project([row("r1", 1, persona="757", publish=bj(8, 4, 23, 30))], label="XIWU第1期型号A")
        entry = people.collect(overview(p), Settings()).entries[0]
        self.assertEqual(entry.code, "757XIWU第1期型号A 260804")
        self.assertEqual(people.slash(entry.day), "2026/08/04")

    def test_day_is_the_beijing_date(self):
        # 北京 8-05 00:30 = UTC 8-04 16:30：算 8-05
        p = project([row("r1", 1, persona="757", publish=bj(8, 5, 0, 30))], label="X")
        self.assertEqual(people.collect(overview(p), Settings()).entries[0].code, "757X 260805")

    def test_inferred_and_missing_publish_time(self):
        rows = [row("r1", 1, persona="S-1", publish=bj(11, 1), inferred=True),
                row("r2", 2, persona="S-2")]
        rows[1].publish_ms = None
        got = people.collect(overview(project(rows, label="品牌A")), Settings()).entries
        by = {e.persona: e for e in got}
        self.assertTrue(by["S-1"].inferred)
        self.assertIsNone(by["S-2"].day)
        self.assertEqual(by["S-2"].code, "S-2品牌A")
        self.assertEqual(got[-1].persona, "S-2")        # 没有日期的排最后

    def test_unwatched_rows_count_and_blank_links_do_not(self):
        p = project([row("r1", 1, persona="S-1")],
                    unmonitored=[row("u1", 2, persona="S-2", adhoc=True),
                                 row("u2", key="row:u2", persona="S-3", adhoc=True)])
        got = people.collect(overview(p), Settings()).entries
        self.assertEqual(sorted(e.persona for e in got), ["S-1", "S-2"])
        self.assertFalse(next(e for e in got if e.persona == "S-2").watched)

    def test_persona_is_normalised_not_split(self):
        p = project([row("r1", 1, persona=" S-1001 "), row("r2", 2, persona="Ｓ－１００１"),
                     row("r3", 3, persona="S-2\r\n\t S-2b")])
        got = people.collect(overview(p), Settings()).entries
        self.assertEqual(sorted({e.persona for e in got}), ["S-1001", "S-2 S-2b"])

    def test_failed_tables_and_missing_column_are_named(self):
        ok = project([row("r1", 1)], label="品牌A", columns=frozenset({"发布时间"}))
        bad = project([], label="品牌B", table_id="tblB", error="读记录失败：x")
        got = people.collect(overview(ok, bad), Settings())
        self.assertEqual((got.failed, got.no_column), (["品牌B"], ["品牌A"]))
        self.assertEqual((got.entries, got.blank_persona), ([], 0))


# ---------------------------------------------------------------- 按人

class TestPeople(unittest.TestCase):
    def test_group_by_persona_across_brands(self):
        got = {p.persona: p for p in people.group(people.collect(two_brands(), Settings()).entries)}
        one = got["S-1001"]
        self.assertEqual((one.posts, people.slash(one.last_day), people.slash(one.first_day)),
                         (4, "2026/12/01", "2026/11/18"))
        self.assertEqual(one.brands, [("品牌A", 3), ("品牌B", 1)])
        self.assertEqual(one.idle_days(people.board.today(NOW_MS)), 7)
        # 最久没发的在前
        self.assertEqual([p.persona for p in people.group(
            people.collect(two_brands(), Settings()).entries)], ["S-1002", "S-1001", "S-1003"])

    def test_idle_days_use_the_latest_post_in_any_brand(self):
        """今天 12-08。S-1002 最近 11-10（28 天）；S-1001 最近 12-01（7 天）；S-1003 12-05（3 天）。"""
        cases = {"7": ["S-1002", "S-1001"], "8": ["S-1002"], "28": ["S-1002"], "29": [],
                 "3": ["S-1002", "S-1001", "S-1003"]}
        for idle, want in cases.items():
            _q, _p, found = search(view="people", idle=idle)
            self.assertEqual([p.persona for p in found.people], want, idle)

    def test_before_a_day_is_exclusive(self):
        _q, _p, found = search(view="people", before="2026-12-01")
        self.assertEqual([p.persona for p in found.people], ["S-1002"])
        _q, _p, found = search(view="people", before="2026-12-02")
        self.assertEqual([p.persona for p in found.people], ["S-1002", "S-1001"])
        # 「至少几天没发」填了就不看 before
        _q, _p, found = search(view="people", before="2026-12-02", idle="28")
        self.assertEqual([p.persona for p in found.people], ["S-1002"])
        query, _p, _f = search(view="people", idle="15")
        self.assertEqual(people.cutoff(query, NOW_MS).isoformat(), "2026-11-24")

    def test_brand_filter_picks_people_but_keeps_their_whole_history(self):
        """勾品牌B：只要在 B 发过的人；S-1001 在 B 最近是 11-25，但 A 12-01 发过，最近一次算 12-01。"""
        _q, _p, found = search(view="people", t="tblB", idle="10")
        self.assertEqual([p.persona for p in found.people], [])
        _q, _p, found = search(view="people", t="tblB")
        self.assertEqual([p.persona for p in found.people], ["S-1001", "S-1003"])
        self.assertEqual(people.slash(found.people[0].last_day), "2026/12/01")

    def test_min_brands_and_sorts(self):
        _q, _p, found = search(view="people", min_brands="2")
        self.assertEqual([p.persona for p in found.people], ["S-1001"])
        _q, _p, found = search(view="people", sort="posts")
        self.assertEqual([p.persona for p in found.people][0], "S-1001")
        _q, _p, found = search(view="people", sort="brands")
        self.assertEqual([p.persona for p in found.people][0], "S-1001")

    def test_people_with_no_dated_post_are_left_out_of_date_filters_and_counted(self):
        p = project([row("r1", 1, persona="S-9")], label="品牌C", table_id="tblC")
        p.report_rows[0].publish_ms = None
        ov = two_brands()
        ov.projects.append(p)
        _q, _p, found = search(ov, view="people", idle="1")
        self.assertNotIn("S-9", [x.persona for x in found.people])
        self.assertEqual(found.undated_people, 1)
        _q, _p, found = search(ov, view="people")
        self.assertEqual(found.people[-1].persona, "S-9")


# ---------------------------------------------------------------- 发帖明细的筛选

class TestPostFilters(unittest.TestCase):
    def test_brand_date_and_text(self):
        _q, _p, found = search(t="tblA", **{"from": "2026-11-15", "to": "2026-11-30"})
        self.assertEqual([(e.persona, people.slash(e.day)) for e in found.entries],
                         [("S-1001", "2026/11/20"), ("S-1001", "2026/11/18")])
        _q, _p, found = search(q="1003")
        self.assertEqual([e.brand for e in found.entries], ["品牌B"])

    def test_who_is_an_exact_persona(self):
        p = project([row("r1", 1, persona="S-1"), row("r2", 2, persona="S-10")])
        _q, _p, found = search(overview(p), who="S-1")
        self.assertEqual([e.persona for e in found.entries], ["S-1"])
        _q, _p, found = search(overview(p), q="S-1")
        self.assertEqual(len(found.entries), 2)

    def test_bad_input_is_named_and_ignored(self):
        query, problems, _f = search(view="people", before="12/01", idle="0", min_brands="x")
        self.assertEqual((query.before, query.idle, query.min_brands), ("", None, None))
        self.assertEqual(len(problems), 3)
        query, problems, _f = search(**{"from": "2026-12-05", "to": "2026-12-01"})
        self.assertEqual((query.start, query.end), ("2026-12-01", "2026-12-05"))
        self.assertIn("对调", problems[0])
        query, _p, _f = search(view="nope", sort="nope")
        self.assertEqual((query.view, query.sort), (people.VIEW_POSTS, people.SORT_LAST))

    def test_query_round_trips(self):
        query, _p, _f = search(view="people", t=["tblA", "tblB"], idle="15", min_brands="2",
                               q="S", sort="brands", who="S-1001")
        params = {}
        for key, value in people.query_params(query):
            params.setdefault(key, []).append(value)
        again, problems = people.parse_query(params)
        self.assertEqual((again, problems), (query, []))


# ---------------------------------------------------------------- 纯素人 / 粉丝团

def mixed():
    """纯素人 757、0812；粉丝团 YR12、yr 7（也算 YR）、小鱼干3、卷卷12、XY5（名单外）；认不出的「王小明」。"""
    a = project([row("a1", 1, persona="757", publish=bj(12, 1)),
                 row("a2", 2, persona="YR12", publish=bj(11, 1)),
                 row("a3", 3, persona="小鱼干3", publish=bj(12, 6)),
                 row("a4", 4, persona="王小明", publish=bj(12, 2))],
                label="品牌A", table_id="tblA")
    b = project([row("b1", 11, persona="757", publish=bj(11, 20)),
                 row("b2", 12, persona="0812", publish=bj(10, 1)),
                 row("b3", 13, persona="yr 7", publish=bj(12, 7)),
                 row("b4", 14, persona="卷卷12", publish=bj(11, 2)),
                 row("b5", 15, persona="XY5", publish=bj(12, 3))],
                label="品牌B", table_id="tblB")
    return overview(a, b)


class TestKinds(unittest.TestCase):
    def test_kind_of(self):
        cases = {
            "757": ("plain", ""), "0812": ("plain", ""), "７５７": ("plain", ""),
            "YR12": ("fan", "YR"), "yr12": ("fan", "YR"), "YR-12": ("fan", "YR"),
            "YR 12": ("fan", "YR"), "小鱼干3": ("fan", "小鱼干"), "卷卷12": ("fan", "卷卷"),
            "卷丝3": ("fan", "卷丝"), "祁煜1": ("fan", "祁煜"), "IK007": ("fan", "IK"),
            "桃妹": ("fan", "桃妹"),                 # 名单上的前缀单写也算
            "XY5": ("fan", "XY"), "YRA12": ("fan", "YRA"),   # 名单外的前缀也是粉丝团
            "王小明": ("other", ""), "757a": ("other", ""), "12YR": ("other", ""),
            "PAUL": ("other", ""), "": ("other", ""),
        }
        for persona, want in cases.items():
            self.assertEqual(people.kind_of(persona), want, persona)
        self.assertEqual(len(people.FAN_GROUPS), 16)

    def test_counts_are_people_not_posts(self):
        _q, _p, found = search(mixed())
        self.assertEqual(found.kinds.people, {"plain": 2, "fan": 5, "other": 1})
        self.assertEqual(dict(found.kinds.groups),
                         {"YR": 2, "小鱼干": 1, "卷卷": 1, "XY": 1})
        self.assertEqual(found.kinds.off_list, [("XY", 1)])

    def test_filter_posts_and_people_by_kind(self):
        _q, _p, found = search(mixed(), kind="plain")
        self.assertEqual(sorted({e.persona for e in found.entries}), ["0812", "757"])
        self.assertEqual(len(found.entries), 3)
        _q, _p, found = search(mixed(), view="people", kind="fan")
        self.assertEqual(sorted(p.persona for p in found.people),
                         ["XY5", "YR12", "yr 7", "卷卷12", "小鱼干3"])
        _q, _p, found = search(mixed(), view="people", kind="other")
        self.assertEqual([p.persona for p in found.people], ["王小明"])
        # 和别的条件一起用：纯素人里 7 天以上没发的（757 最近 12-01，0812 最近 10-01）
        _q, _p, found = search(mixed(), view="people", kind="plain", idle="7")
        self.assertEqual([p.persona for p in found.people], ["0812", "757"])

    def test_groups_imply_fan(self):
        query, problems, found = search(mixed(), view="people", g=["YR", "卷卷"])
        self.assertEqual((query.kind, problems), ("fan", []))
        self.assertEqual(sorted(p.persona for p in found.people), ["YR12", "yr 7", "卷卷12"])
        query, problems, found = search(mixed(), view="people", kind="plain", g="YR")
        self.assertEqual(query.kind, "fan")
        self.assertIn("按「粉丝团」看", problems[0])
        query, problems, _f = search(mixed(), kind="nope")
        self.assertEqual(query.kind, "")
        self.assertIn("看不懂", problems[0])

    def test_kind_round_trips(self):
        query, _p, _f = search(view="people", kind="fan", g=["YR", "小鱼干"], idle="15")
        params = {}
        for key, value in people.query_params(query):
            params.setdefault(key, []).append(value)
        self.assertEqual(people.parse_query(params), (query, []))


# ---------------------------------------------------------------- 导出

class TestExports(unittest.TestCase):
    def test_posts_csv(self):
        _q, _p, found = search()
        text = people.found_csv(found, NOW_MS)
        self.assertTrue(text.startswith("﻿编号,品牌,素人编号,发帖日期,"))
        self.assertIn("S-1003品牌B 261205,品牌B,S-1003,2026/12/05,小红书,", text)

    def test_people_csv(self):
        _q, _p, found = search(view="people")
        lines = people.found_csv(found, NOW_MS).splitlines()
        self.assertEqual(lines[0], "﻿" + ",".join(people.PEOPLE_HEAD))
        self.assertEqual(lines[2], "S-1001,2026/12/01,7,4,2,品牌A(3)、品牌B(1),2026/11/18,,粉丝团,S")

    def test_kind_columns_go_last_and_the_copy_does_not_change(self):
        self.assertEqual(people.POSTS_HEAD[-2:], ("类型", "粉丝团"))
        self.assertEqual(people.PEOPLE_HEAD[-2:], ("类型", "粉丝团"))
        _q, _p, found = search(mixed(), kind="plain")
        lines = people.found_csv(found, NOW_MS).splitlines()[1:]
        self.assertEqual(len(lines), 3)
        self.assertTrue(all(line.endswith(",纯素人,") for line in lines), lines)
        for line in people.found_tsv(found, NOW_MS).splitlines():
            self.assertEqual(len(line.split("\t")), 4)
        payload = people.found_json(search(mixed(), view="people")[2], NOW_MS)
        self.assertEqual({p["persona"]: (p["kind"], p["group"]) for p in payload["people"]}["yr 7"],
                         ("fan", "YR"))
        self.assertEqual(payload["kinds"]["people"], {"plain": 2, "fan": 5, "other": 1})

    def test_formulas_are_defused_in_csv_and_copy(self):
        p = project([row("r1", 1, persona="=1+1"), row("r2", 2, persona="@x")], label="-品牌")
        _q, _p, found = search(overview(p))
        csv_text = people.found_csv(found, NOW_MS)
        self.assertNotIn(",=1+1", csv_text)
        self.assertIn(",'=1+1,", csv_text)
        tsv = people.found_tsv(found, NOW_MS)
        for line in tsv.splitlines():
            for cell in line.split("\t"):
                self.assertFalse(cell.startswith(("=", "+", "-", "@")), cell)

    def test_copy_is_the_four_ops_columns_without_header(self):
        _q, _p, found = search(t="tblB")
        self.assertEqual(people.found_tsv(found, NOW_MS),
                         "S-1003品牌B 261205\t品牌B\tS-1003\t2026/12/05\n"
                         "S-1001品牌B 261125\t品牌B\tS-1001\t2026/11/25")

    def test_json(self):
        _q, _p, found = search(view="people", idle="7")
        payload = people.found_json(found, NOW_MS)
        self.assertEqual([p["persona"] for p in payload["people"]], ["S-1002", "S-1001"])
        self.assertEqual(payload["people"][1]["brands"][0], {"brand": "品牌A", "posts": 3})
        self.assertEqual(payload["blank_persona"], 1)


# ---------------------------------------------------------------- 页面

class TestPage(unittest.TestCase):
    def page(self, ov=None, **params):
        query, problems, found = search(ov, **params)
        return panel_view.people_page(query=query, problems=problems, found=found, error="",
                                      fetched_at=NOW_MS / 1000, now_ms=NOW_MS)

    def test_feishu_text_is_escaped(self):
        bad = "<img src=x onerror=alert(1)>"
        p = project([row("r1", 1, persona=bad)], label=bad)
        for view in ("posts", "people"):
            query, _p, found = search(overview(p), view=view)
            html = panel_view.people_page(query=query, problems=[bad], found=found, error=bad,
                                          fetched_at=1.0, now_ms=NOW_MS)
            self.assertNotIn(bad, html)

    def test_posts_view(self):
        html = self.page()
        text = visible_text(html)
        self.assertIn("共 6 篇，2 个项目，3 个素人", text)
        self.assertIn("另有 1 篇素人编号空着", text)
        self.assertIn("S-1001品牌A 261201", text)
        self.assertIn("href='/people.csv?view=posts'", html)
        self.assertIn("复制四列", text)

    def test_people_view_links_each_person_to_their_posts(self):
        html = self.page(view="people", idle="7")
        text = visible_text(html)
        self.assertIn("共 2 人，至少 7 天没发（最近一次发帖在 2026-12-02 之前）", text)
        text = visible_text(self.page(view="people", before="2026-12-02"))
        self.assertIn("共 2 人，最近一次发帖在 2026-12-02 之前。", text)
        self.assertIn("href='/people?view=posts&amp;who=S-1001'", html)
        self.assertIn("href='/people.csv?view=people&amp;idle=7'", html)
        self.assertIn("品牌A（3）、品牌B（1）", text)

    def test_kind_filter_on_both_views(self):
        for view in ("posts", "people"):
            html = self.page(mixed(), view=view, kind="fan", g="YR")
            self.assertIn("<option value='fan' selected>粉丝团（5 人）</option>", html)
            self.assertIn("<option value='plain'>纯素人（2 人）</option>", html)
            self.assertIn("<option value='other'>认不出（1 人）</option>", html)
            self.assertIn("name=g value='YR' checked>YR（2 人）</label>", html)
            self.assertIn("name=g value='小鱼干'>小鱼干（1 人）</label>", html)
            self.assertIn("<th>类型</th>", html)
            text = visible_text(html)
            self.assertIn("粉丝团 YR", text)
            self.assertNotIn("小鱼干3", text.split("名单上")[-1])
            # 「运营」在团队里另有所指（运营面板那个岗位），这份名单是给定的（12-13 夜）。
            self.assertIn("这些粉丝团前缀不在给定的名单上（也算粉丝团）：XY（1 人）", text)
            self.assertNotIn("运营给的", text)
            self.assertIn(f"href='/people.csv?view={view}&amp;kind=fan&amp;g=YR'", html)
        # 没有认不出的人就不摆那一项
        self.assertNotIn("value='other'", self.page(view="people"))
        # 按人那一页点进某个人的明细：类型、粉丝团不带过去
        html = self.page(mixed(), view="people", kind="plain")
        self.assertIn("href='/people?view=posts&amp;who=757'", html)

    def test_tables_scroll_in_their_own_box_and_units_are_spaced(self):
        import re
        for view in ("posts", "people"):
            html = self.page(mixed(), view=view)
            for m in re.finditer(r"<table", html):
                self.assertIn("tablewrap", html[max(0, m.start() - 120):m.start()])
            text = re.sub(r"<[^>]+>", "", html)
            self.assertEqual(re.findall(r"\d(天|行|个|条|次|张|轮|篇|人)", text), [], view)

    def test_display_limit(self):
        rows = [row(f"r{i}", i, persona=f"S-{i}") for i in range(people.DISPLAY_LIMIT + 2)]
        html = self.page(overview(project(rows)))
        self.assertEqual(html.count(">表里这一行</a>"), people.DISPLAY_LIMIT)
        self.assertIn(f"只摆前 {people.DISPLAY_LIMIT} 篇", html)

    def test_notes_and_loading(self):
        ok = project([row("r1", 1)], label="品牌A", columns=frozenset({"发布时间"}))
        bad = project([], label="品牌B", table_id="tblB", error="x")
        text = visible_text(self.page(overview(ok, bad)))
        self.assertIn("没有「素人编号」这一列", text)
        self.assertIn("读表失败，不在结果里：品牌B", text)
        query, _ = people.parse_query({})
        loading = panel_view.people_page(query=query, problems=[], found=None, error="", fetched_at=0)
        self.assertIn("正在读飞书，第一次要几秒，好了自动出来。", loading)
        self.assertIn("<script>setTimeout(function(){location.reload()},4000)</script>", loading)
        self.assertNotIn("几秒钟后刷新这一页", loading)
        # 第一次就没读成：不重开、不说「下面还是之前读到的数」，换一句。
        failed = panel_view.people_page(query=query, problems=[], found=None,
                                        error="读登记表失败：TimeoutError", fetched_at=0)
        self.assertNotIn("setTimeout(function(){location.reload()}", failed)
        self.assertNotIn(panel_view.READ_FAILED, failed)
        self.assertIn(panel_view.FIRST_READ_FAILED, failed)


class TestReadOnlyModule(unittest.TestCase):
    def test_people_module_never_reaches_feishu_or_providers(self):
        imported = _imported_modules(people)
        for name in ("feishu", "providers", "runner", "transport", "panel"):
            self.assertNotIn(name, imported)
        for name in _called_names(people):
            self.assertFalse(name.startswith(("feishu.", "providers.", "runner.", "transport.")),
                             name)


# ---------------------------------------------------------------- 路由

class TestRoutes(unittest.TestCase):
    READS_ONLY = ("/api/people", "/people.csv", "/people.csv?view=people")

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
            rec("r1", xhs(1), persona="S-1001", days=20),
            rec("r2", xhs(2), persona="S-1002", days=2),
            # 没勾巡查、三天前查过：照样算发过
            rec("r3", xhs(3), persona="S-1003", days=40, checked_hours=72, **{F.monitoring: False}),
        ])
        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0,
                                       cache_seconds=999)
        cls.cache = panel.Cache(
            lambda: panel.collect([("品牌A", cls.table)], Settings(), {}, now=NOW), ttl=999)
        cls.cache.refresh()
        cls.server = panel.build_server(cls.config, cls.cache, settings=Settings(), host="localhost")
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
        return status, headers.get("Location"), {"Cookie": f"{panel.COOKIE_NAME}={token}"}

    def test_everything_needs_login(self):
        status, body, _ = self._call("/people")
        self.assertEqual(status, 200)
        self.assertIn("name=next value='/people'", body)
        self.assertNotIn("S-1001", body)
        for path in self.READS_ONLY:
            status, body, _ = self._call(path)
            self.assertEqual(status, 401, path)
            self.assertNotIn("S-1001", body)

    def test_login_comes_back(self):
        status, location, _auth = self._login(b"&next=/people")
        self.assertEqual((status, location), (303, "/people"))

    def test_pages_api_and_csv(self):
        _s, _l, auth = self._login()
        status, body, headers = self._call("/people?view=people&idle=15", headers=auth)
        self.assertEqual((status, headers.get("Cache-Control")), (200, "no-store"))
        text = visible_text(body)
        self.assertIn("共 2 人", text)          # S-1001（20 天）、S-1003（40 天，没勾巡查）
        self.assertNotIn("S-1002", text.split("共 2 人")[1])
        payload = json.loads(self._call("/api/people?view=people", headers=auth)[1])
        self.assertEqual({p["persona"]: p["idle_days"] for p in payload["people"]},
                         {"S-1003": 40, "S-1001": 20, "S-1002": 2})
        for path, name in (("/people.csv", "posts-20261208.csv"),
                           ("/people.csv?view=people&idle=15", "people-20261208.csv")):
            status, body, headers = self._call(path, headers=auth)
            self.assertEqual(status, 200, path)
            self.assertEqual(headers.get("Content-Type"), "text/csv; charset=utf-8")
            self.assertEqual(headers.get("Content-Disposition"), f'attachment; filename="{name}"')
            self.assertTrue(body.startswith("﻿"))
        body = self._call("/people.csv?view=people&idle=15", headers=auth)[1]
        self.assertIn("S-1003,", body)
        self.assertNotIn("S-1002", body)
        # 测试数据里的编号都是 S-xxxx：全是粉丝团「S」（名单外），筛纯素人就是空的
        plain = json.loads(self._call("/api/people?view=people&kind=plain", headers=auth)[1])
        fan = json.loads(self._call("/api/people?view=people&kind=fan&g=S", headers=auth)[1])
        self.assertEqual((len(plain["people"]), len(fan["people"])), (0, 3))

    def test_links_from_the_other_pages(self):
        _s, _l, auth = self._login()
        for path in ("/monitor", "/board", "/data"):
            self.assertIn("href='/people'", self._call(path, headers=auth)[1], path)
        # 监控和策略分开：策略面板只链看板和数据大库（流量的数），不链素人发帖（派评论任务是执行的活）
        strategy = self._call("/strategy", headers=auth)[1]
        self.assertNotIn("href='/people", strategy)
        # 带 via=strategy（owner 12-13）：点进看板、大库，顶栏是「回策略面板」那一套。
        self.assertIn("href='/board?via=strategy'", strategy)
        self.assertIn("href='/data?via=strategy'", strategy)

    def test_no_business_table_write_and_no_extra_read(self):
        before = list(self.table.method_calls)
        self.assertEqual({c[0] for c in before}, {"fields_meta", "search"})
        _s, _l, auth = self._login()
        for path in ("/people", "/people?view=people&idle=15", *self.READS_ONLY):
            self.assertEqual(self._call(path, headers=auth)[0], 200, path)
        self.assertEqual(self.table.method_calls, before, "素人发帖不该另读或写业务表")


if __name__ == "__main__":
    unittest.main()
