"""策略面板块④「各方向这一期怎么样？」的纯函数（directions，2026-12 策略面板改版第 2 步 2b）。

全是编的数据：项目叫 DEMO / ZETA，表是 tblP1 / tblP2 / tblZ，方向值是「流量-话题甲」「流量-话题丙」「产品-话题乙」
「贴型A」「款式B」「款式C」。时钟 NOW = 北京时间 2026-12-14（周一）15:00；本期（DEMO_phase2）执行期 12-01～12-20，
上期（DEMO_phase1）11-01～11-30。帖子、表的写法借 tests/test_period_check.py 的。

钉的几件事：
* 第一条满足的生效：读不到 → 1 没「方向」这一列 → 2 本期 0 篇 → 3 方向都空着 → 4 只填了贴型 →
  没「流量状态」 → 5 有值带流量 / 产品开头（分类模式）→ 6 其余（不分类模式）；
* 每种一句、逐字；句子里的每个数卡片上都有；不用因果词；建议固定一句、只在摆数的两种出；
* 一篇填了几个方向每个各算一次；流量 / 产品 / 总数按篇，一篇只算一次；
* 爆率到 20 篇才写（19 篇不写）、四舍五入；产品方向永远不写爆、不算爆率；
* 上期：同一个代号的上一张表、按它自己的执行期数；有 / 没有 / 上期没这个方向 / 上期读不全；
* 明细按发布周（北京时间周一到周日）；/api/strategy 的 by_direction 是 JSON。
"""

import ast
import itertools
import json
import pathlib
import re
import unittest
from datetime import date, datetime, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode

from xhsearch import board, summary
from xhsearch import directions as d
from xhsearch import period_check as pc
from xhsearch.config import Settings

from tests import test_period_check as pcs

NOW = pcs.ms(2026, 12, 14, 15)              # 北京时间周一 15:00
TODAY = date(2026, 12, 14)
NUM = re.compile(r"[0-9]{2}-[0-9]{2}|[0-9]+")

A = "流量-话题甲"
C = "流量-话题丙"
B = "产品-话题乙"
KIND = "贴型A"
STYLE = "款式B"
STYLE_C = "款式C"
HOT = "爆贴"
SUPER = "大爆"
RISK = "风控中"
DEAD = "待确认"
P1 = ("2026-11-01", "2026-11-30")
P2 = ("2026-12-01", "2026-12-20")

_ids = itertools.count(1)


def post(day: date, *dirs, tags=(), hour=12, minute=0):
    n = next(_ids)
    return summary.ReportRow(
        record_id=f"recD{n}", post_key=f"xhs:d{n}", last_checked_ms=NOW - 3_600_000,
        successfully_checked=True, negative_found=False, negative_digest_count=None,
        negative_count_lower_bound=False, tags=list(tags), refresh_status="正常", platform="xhs",
        publish_ms=pcs.ms(day.year, day.month, day.day, hour, minute), directions=tuple(dirs))


def many(n, *dirs, hot=0, day=date(2026, 12, 2), tag=HOT):
    """n 篇同一个方向的帖，前 hot 篇打上 tag。"""
    return [post(day, *dirs, tags=(tag,) if i < hot else ()) for i in range(n)]


def periods_of(raw):
    return None if raw is None else {t: board.Period(*span) for t, span in raw.items()}


def scene(*tables, periods, shown=None, now=NOW):
    """一个面板：tables 是面板上的表；shown 是策略面板项目条上的（项目条的顺序；不给 = 全部）。
    periods = {table_id: (开始, 结束)}；None = 执行期还没读到。"""
    ov = summary.Overview(projects=list(tables))
    by_id = {t.table_id: t for t in tables}
    ids = shown if shown is not None else list(by_id)
    strip = [SimpleNamespace(table_id=i, label=by_id[i].label) for i in ids]
    return d.build(ov, Settings(), strip, periods_of(periods), now_ms=now)


def current(posts=(), **flags):
    return pcs.table("DEMO_phase2", "tblP2", posts, **flags)


def before(posts=(), **flags):
    return pcs.table("DEMO_phase1", "tblP1", posts, **flags)


UNSET = object()


def one(posts=(), *, previous=None, periods=UNSET, prev_flags=None, **flags) -> d.Project:
    """本期这张表（DEMO_phase2，项目条上只有它）；previous 给了 = 面板上还有上一张 DEMO_phase1。"""
    tables = [current(posts, **flags)]
    if previous is not None:
        tables.insert(0, before(previous, **(prev_flags or {})))
    if periods is UNSET:
        periods = {"tblP2": P2, **({"tblP1": P1} if previous is not None else {})}
    (project,) = scene(*tables, periods=periods, shown=["tblP2"]).projects
    return project


def card_text(project) -> str:
    return " ".join(f"{cl.main} {cl.small}" for card in d.cards(project) for cl in card.lines)


def lines_of(project, title):
    return next(card.lines for card in d.cards(project) if card.title == title)


def linked(lines):
    return [cl for cl in lines if cl.link]


def tallies(project):
    return {t.name: t for t in project.tallies}


# ---------------------------------------------------------------- 方向的分类

class TestKinds(unittest.TestCase):
    def test_only_the_first_two_characters(self):
        self.assertEqual(d.kind_of(A), d.TRAFFIC)
        self.assertEqual(d.kind_of(B), d.PRODUCT)
        self.assertEqual(d.kind_of("流量贴"), d.TRAFFIC)
        for value in (KIND, STYLE, "话题-流量", " 流量-话题甲", "产"):
            self.assertEqual(d.kind_of(value), d.OTHER, value)

    def test_names_are_shown_as_they_are(self):
        project = one(many(1, A) + many(1, "流量-话题甲 ") + many(1, B))
        self.assertEqual({t.name for t in project.tallies}, {A, "流量-话题甲 ", B}, "不拆前缀、不归并")

    def test_week_of_is_the_beijing_monday(self):
        self.assertEqual(d.week_of(pcs.ms(2026, 12, 13, 23, 30)), date(2026, 12, 7), "周日深夜还是上一周")
        self.assertEqual(d.week_of(pcs.ms(2026, 12, 14, 0, 30)), date(2026, 12, 14))
        utc = int(datetime(2026, 12, 13, 16, 30, tzinfo=timezone.utc).timestamp() * 1000)
        self.assertEqual(d.week_of(utc), date(2026, 12, 14), "UTC 还是周日，北京已经周一")

    def test_hot_and_risk_dead_are_counted_once_per_post(self):
        project = one([post(date(2026, 12, 2), A, tags=(HOT, SUPER)),
                       post(date(2026, 12, 2), A, tags=(RISK, DEAD))])
        t = tallies(project)[A]
        self.assertEqual((t.posts, t.hot, t.risk_dead), (2, 1, 1))


# ---------------------------------------------------------------- 属于哪种：第一条满足的生效

class TestModes(unittest.TestCase):
    def test_unread(self):
        project = one(many(2, A), error="读表失败")
        self.assertEqual((project.mode, project.sentence), (d.MODE_UNREAD, d.UNREAD))
        self.assertEqual((project.posts, project.blank, project.suggestion), (0, None, ""))

    def test_1_no_direction_column(self):
        project = one(many(2, A, hot=1), columns=frozenset({"链接"}))
        self.assertEqual((project.mode, project.sentence),
                         (d.MODE_NO_COLUMN, "这张表没有「方向」这一列，按方向看不了。"))
        self.assertIsNone(project.blank, "没这一列不写「空」")

    def test_2_no_posts_this_period(self):
        project = one([post(date(2026, 11, 20), A), post(date(2026, 12, 21), A)])
        self.assertEqual((project.mode, project.sentence), (d.MODE_NO_POSTS, "第二期还没有帖。"))

    def test_3_every_direction_blank(self):
        project = one([post(date(2026, 12, 2)), post(date(2026, 12, 9), tags=(HOT,))])
        self.assertEqual((project.mode, project.sentence),
                         (d.MODE_ALL_BLANK, "第二期 2 篇，「方向」都空着，按方向看不了。"))
        self.assertEqual(project.blank, 2)

    def test_4_only_post_types(self):
        project = one(many(2, "流量贴", hot=1) + many(1, "产品贴") + many(1))
        self.assertEqual((project.mode, project.sentence),
                         (d.MODE_TYPES_ONLY, "方向只填了贴型（流量贴 / 产品贴），按方向看不了。"))
        self.assertEqual(one(many(1, "流量贴")).mode, d.MODE_TYPES_ONLY)

    def test_no_traffic_status_column(self):
        project = one(many(2, A), report_tags_available=False)
        self.assertEqual((project.mode, project.sentence),
                         (d.MODE_NO_TAGS, "这张表没有「流量状态」这一列，爆和风控·失效数不了，按方向看不了。"))

    def test_5_by_kind(self):
        self.assertEqual(one(many(1, A) + many(1, KIND)).mode, d.MODE_BY_KIND)
        self.assertEqual(one(many(1, B)).mode, d.MODE_BY_KIND, "只有产品也是分类模式")
        self.assertEqual(one(many(1, "流量贴") + many(1, KIND)).mode, d.MODE_BY_KIND,
                         "贴型和别的值混着：「流量贴」照流量开头算")

    def test_6_plain(self):
        self.assertEqual(one(many(1, KIND) + many(1, STYLE) + many(1)).mode, d.MODE_PLAIN)

    def test_the_first_match_wins(self):
        self.assertEqual(one(many(1, A), error="x", columns=frozenset({"链接"})).mode, d.MODE_UNREAD)
        self.assertEqual(one([], columns=frozenset({"链接"})).mode, d.MODE_NO_COLUMN, "1 在 2 前面")
        self.assertEqual(one(many(2), report_tags_available=False).mode, d.MODE_ALL_BLANK, "3 在没标签前面")
        self.assertEqual(one(many(1, "产品贴"), report_tags_available=False).mode, d.MODE_TYPES_ONLY)
        self.assertEqual(one(many(1, KIND), report_tags_available=False).mode, d.MODE_NO_TAGS)

    def test_only_the_two_counted_modes_get_the_suggestion_cards_and_detail(self):
        for project in every_project():
            with self.subTest(mode=project.mode, sentence=project.sentence):
                counted = project.mode in d.COUNTED
                self.assertEqual(project.suggestion, d.SUGGESTION if counted else "")
                self.assertEqual(bool(d.detail(project)), counted)
                if not counted and project.mode != d.MODE_ALL_BLANK:
                    self.assertEqual(d.cards(project), [])


# ---------------------------------------------------------------- 句子，逐字

class TestSentences(unittest.TestCase):
    def test_hot_all_in_one_direction(self):
        project = one(many(3, A, hot=2) + many(1, C))
        self.assertEqual(project.sentence,
                         "第二期流量 4 篇出 2 爆，全在「流量-话题甲」（3 篇）；另 1 个流量方向 1 篇 0 爆。")

    def test_hot_all_with_a_single_direction(self):
        self.assertEqual(one(many(3, A, hot=1)).sentence, "第二期流量 3 篇出 1 爆，全在「流量-话题甲」（3 篇）。")

    def test_hot_most_and_products(self):
        project = one(many(3, A, hot=1) + many(1, C, hot=1, tag=SUPER) + many(1, B, hot=1))
        self.assertEqual(project.sentence,
                         "第二期流量 4 篇出 2 爆，最多的是「流量-话题甲」（3 篇出 1 爆）；另 1 个流量方向 1 篇 1 爆。"
                         "产品 1 篇是承接帖，不按爆算。")

    def test_cold(self):
        self.assertEqual(one(many(2, A) + many(1, C) + many(2, B)).sentence,
                         "第二期流量 3 篇，0 爆，分 2 个方向；篇数最多的是「流量-话题甲」（2 篇）。"
                         "产品 2 篇是承接帖，不按爆算。")

    def test_no_traffic(self):
        self.assertEqual(one(many(2, B, hot=1) + many(1, KIND)).sentence,
                         "第二期流量帖 0 篇。产品 2 篇是承接帖，不按爆算。")

    def test_plain_hot(self):
        self.assertEqual(one(many(3, KIND, hot=2) + many(2, STYLE, hot=1)).sentence,
                         "第二期 5 篇分 2 个方向，出 3 爆：「贴型A」2、「款式B」1；篇数最多的是「贴型A」（3 篇）。")

    def test_plain_hot_lists_two_and_says_and_more(self):
        project = one(many(3, KIND, hot=1) + many(2, STYLE, hot=2) + many(1, STYLE_C, hot=1))
        self.assertEqual(project.sentence,
                         "第二期 6 篇分 3 个方向，出 4 爆：「款式B」2、「贴型A」1 等；篇数最多的是「贴型A」（3 篇）。")

    def test_plain_cold(self):
        self.assertEqual(one(many(2, KIND) + many(1, STYLE) + many(1)).sentence,
                         "第二期 3 篇分 2 个方向，0 爆；篇数最多的是「贴型A」（2 篇）。")

    def test_ties_go_to_more_posts_then_the_name(self):
        project = one(many(1, C, hot=1) + many(2, A, hot=1))
        self.assertIn("最多的是「流量-话题甲」（2 篇出 1 爆）", project.sentence)
        self.assertEqual(one(many(1, KIND) + many(1, STYLE)).sentence,
                         "第二期 2 篇分 2 个方向，0 爆；篇数最多的是「款式B」（1 篇）。", "并列按名字")

    def test_the_period_name_follows_the_label(self):
        zeta = pcs.table("ZETA", "tblZ", many(1, A))
        (project,) = scene(zeta, periods={}).projects
        self.assertEqual(project.sentence, "本期流量 1 篇，0 爆，分 1 个方向；篇数最多的是「流量-话题甲」（1 篇）。")


# ---------------------------------------------------------------- 一篇几个方向

class TestMultiSelect(unittest.TestCase):
    def test_each_value_counts_once_more(self):
        project = one([post(date(2026, 12, 2), A, STYLE, tags=(HOT,)), post(date(2026, 12, 3), A)])
        t = tallies(project)
        self.assertEqual((t[A].posts, t[A].hot, t[STYLE].posts, t[STYLE].hot), (2, 1, 1, 1))
        self.assertEqual(sum(x.posts for x in project.tallies), 3, "加起来比总篇数多")
        self.assertEqual((project.posts, project.with_direction, project.traffic, project.other), (2, 2, 2, 1))
        totals = [row.total for row in d.detail(project)]
        self.assertEqual(totals, ["2 篇 · 爆 1 · 风控·失效 0", "1 篇 · 爆 1 · 风控·失效 0"])

    def test_two_traffic_values_on_one_post_count_once_in_the_traffic_total(self):
        project = one([post(date(2026, 12, 2), A, C, tags=(HOT,)), post(date(2026, 12, 3), A)])
        self.assertEqual((project.traffic, project.traffic_hot), (2, 1))
        self.assertEqual(project.sentence,
                         "第二期流量 2 篇出 1 爆，全在「流量-话题甲」（2 篇）；另 1 个流量方向 0 篇 0 爆。")

    def test_the_same_value_twice_in_one_cell_counts_once(self):
        project = one([post(date(2026, 12, 2), A, A)])
        self.assertEqual(tallies(project)[A].posts, 1)


# ---------------------------------------------------------------- 爆率

class TestRate(unittest.TestCase):
    def top_line(self, project):
        return linked(lines_of(project, d.CARD_TOP_TRAFFIC))[0]

    def test_19_posts_get_no_rate(self):
        project = one(many(19, A, hot=5))
        self.assertIsNone(tallies(project)[A].rate)
        self.assertEqual(self.top_line(project).main, "「流量-话题甲」本期 19 篇、爆 5、风控·失效 0")

    def test_20_posts_get_a_rate(self):
        project = one(many(20, A, hot=5))
        self.assertEqual(tallies(project)[A].rate, 25)
        self.assertEqual(self.top_line(project).main, "「流量-话题甲」本期 20 篇、爆 5、爆率 25%、风控·失效 0")

    def test_half_up(self):
        self.assertEqual(d.Tally(A, d.TRAFFIC, posts=40, hot=1).rate, 3, "2.5 → 3")
        self.assertEqual(d.Tally(A, d.TRAFFIC, posts=40, hot=3).rate, 8, "7.5 → 8")
        self.assertEqual(d.Tally(KIND, d.OTHER, posts=21, hot=1).rate, 5)

    def test_products_never_get_a_rate_or_a_hot_count(self):
        self.assertIsNone(d.Tally(B, d.PRODUCT, posts=100, hot=50).rate)
        project = one(many(25, B, hot=10))
        (line,) = linked(lines_of(project, d.CARD_PRODUCT))
        self.assertEqual(line.main, "「产品-话题乙」本期 25 篇、风控·失效 0")
        self.assertNotIn("爆", card_text(project).replace("不按爆算", "").replace("流量 0 篇", ""))


# ---------------------------------------------------------------- 上期

class TestPrevious(unittest.TestCase):
    def compared(self, **kw):
        last = (many(2, A, hot=1, day=date(2026, 11, 5)) + many(1, B, day=date(2026, 11, 6))
                + many(4, C, day=date(2026, 10, 15)))           # 10-15 在上期执行期以前，不算
        return one(many(3, A, hot=1) + many(1, C) + many(1, B), previous=last, **kw)

    def test_the_previous_table_is_counted_over_its_own_period(self):
        project = self.compared()
        self.assertEqual((project.previous, project.previous_id), ("DEMO_phase1", "tblP1"))
        self.assertEqual((project.previous_start, project.previous_end), (date(2026, 11, 1), date(2026, 11, 30)))
        t = tallies(project)
        self.assertEqual((t[A].prev_posts, t[A].prev_hot, t[B].prev_posts), (2, 1, 1))
        self.assertEqual((t[C].prev_posts, t[C].prev_hot), (0, 0), "上期没有这个方向 = 0，10-15 那几篇不算")
        smalls = {cl.main.split("」")[0] + "」": cl.small for card in d.cards(project) for cl in linked(card.lines)}
        self.assertEqual(smalls[f"「{A}」"], "上期 2 篇、爆 1")
        self.assertEqual(smalls[f"「{C}」"], "上期没有这个方向")
        self.assertEqual(smalls[f"「{B}」"], "上期 1 篇", "产品不写爆")
        self.assertNotIn(d.NO_PREVIOUS, card_text(project))

    def test_no_previous_table(self):
        project = one(many(3, A, hot=1))
        self.assertEqual(project.previous, "")
        self.assertIsNone(tallies(project)[A].prev_posts)
        self.assertEqual(lines_of(project, d.CARD_TOP_TRAFFIC)[-1], d.CardLine(small="没有上一期可比"))
        self.assertEqual(linked(lines_of(project, d.CARD_TOP_TRAFFIC))[0].small, "")

    def test_no_start_date_means_no_previous(self):
        project = self.compared(periods={"tblP1": P1})
        self.assertEqual(project.previous, "")
        self.assertIn(d.NO_PREVIOUS, card_text(project))

    def test_another_code_is_not_the_previous(self):
        zeta = pcs.table("ZETA", "tblZ", many(2, A, day=date(2026, 11, 5)))
        (project,) = scene(zeta, current(many(1, A)), periods={"tblZ": P1, "tblP2": P2},
                           shown=["tblP2"]).projects
        self.assertEqual(project.previous, "")

    def test_a_previous_table_that_cannot_be_read_fully_is_not_compared(self):
        for flags, note in (({"error": "读表失败"}, "上期 DEMO_phase1 这一趟没读到，不比"),
                            ({"report_tags_available": False}, "上期 DEMO_phase1 没有「流量状态」这一列，不比"),
                            ({"columns": frozenset({"链接"})}, "上期 DEMO_phase1 没有「方向」这一列，不比")):
            with self.subTest(note=note):
                project = self.compared(prev_flags=flags)
                self.assertEqual(project.previous, "DEMO_phase1")
                self.assertEqual(project.previous_note, note)
                self.assertFalse(project.compared)
                self.assertTrue(all(t.prev_posts is None for t in project.tallies))
                self.assertEqual(lines_of(project, d.CARD_TOP_TRAFFIC)[-1], d.CardLine(small=note))
                self.assertTrue(all(cl.small == "" for cl in linked(lines_of(project, d.CARD_TOP_TRAFFIC))))

    def test_an_old_table_whose_next_one_started_is_not_shown_on_its_own(self):
        result = scene(before(many(2, A, day=date(2026, 11, 5))), current(many(1, A)),
                       periods={"tblP1": P1, "tblP2": P2})
        self.assertEqual([p.table_id for p in result.projects], ["tblP2"])
        later = scene(before(many(2, A, day=date(2026, 11, 5))), current(many(1, A)),
                      periods={"tblP1": P1, "tblP2": ("2026-12-20", "")})
        self.assertEqual([p.table_id for p in later.projects], ["tblP1", "tblP2"], "下一张还没开始")
        self.assertEqual(later.projects[1].previous, "DEMO_phase1")

    def test_projects_follow_the_strip_and_need_a_table(self):
        zeta = pcs.table("ZETA", "tblZ", many(1, KIND))
        result = scene(current(many(1, A)), zeta, periods={}, shown=["tblZ", "tblP2"])
        self.assertEqual([p.label for p in result.projects], ["ZETA", "DEMO_phase2"])
        ov = summary.Overview(projects=[current(many(1, A))])
        strip = [SimpleNamespace(table_id="tblGONE", label="DEMO_phase9"),
                 SimpleNamespace(table_id="tblP2", label="DEMO_phase2")]
        self.assertEqual([p.table_id for p in d.build(ov, Settings(), strip, {}, now_ms=NOW).projects], ["tblP2"])
        self.assertEqual(d.build(ov, Settings(), [], {}, now_ms=NOW).projects, [])


# ---------------------------------------------------------------- 本期是哪一段

class TestPeriod(unittest.TestCase):
    def test_own_period(self):
        project = one(many(1, A))
        self.assertTrue(project.own)
        self.assertEqual((project.start, project.end), (date(2026, 12, 1), date(2026, 12, 20)))

    def test_an_open_end(self):
        project = one(many(1, A), periods={"tblP2": ("2026-12-01", "")})
        self.assertEqual((project.start, project.end, project.own), (date(2026, 12, 1), None, True))

    def test_no_period_is_the_last_30_days(self):
        project = one([post(date(2026, 11, 15), A), post(date(2026, 11, 14), A)], periods={})
        self.assertFalse(project.own)
        self.assertEqual((project.start, project.end), (date(2026, 11, 15), TODAY))
        self.assertEqual(project.posts, 1, "11-14 在 30 天以外")

    def test_periods_not_read_yet(self):
        result = scene(before(many(1, A, day=date(2026, 11, 5))), current(many(1, A)), periods=None,
                       shown=["tblP2"])
        self.assertFalse(result.periods_read)
        (project,) = result.projects
        self.assertEqual((project.own, project.previous), (False, ""))
        self.assertEqual(project.start, date(2026, 11, 15))


# ---------------------------------------------------------------- 卡片

class TestCards(unittest.TestCase):
    def test_by_kind_has_three_cards(self):
        project = one(many(3, A, hot=1) + many(1, C) + many(1, B) + many(1, KIND) + many(1))
        self.assertEqual([c.title for c in d.cards(project)],
                         ["篇数最多的流量方向", "风控·失效最多的流量方向", "产品方向"])
        top = lines_of(project, d.CARD_TOP_TRAFFIC)
        self.assertEqual((top[0].main, top[0].small),
                         ("流量 4 篇 · 爆 1", "爆最多的「流量-话题甲」3 篇、爆 1 · 另 1 个方向 1 篇、爆 0"))
        product = lines_of(project, d.CARD_PRODUCT)
        self.assertEqual([(cl.main, cl.small) for cl in product],
                         [("产品 1 篇", "承接帖，不按爆算"), ("「产品-话题乙」本期 1 篇、风控·失效 0", ""),
                          ("不分类的方向 1 篇", "「贴型A」1 篇 · 不带流量 / 产品开头，不进上面那句"),
                          ("方向空着的 1 篇", "表里有「方向」这一列、没填")])

    def test_at_most_three_directions_on_a_card(self):
        names = ["流量-话题甲", "流量-话题丙", "流量-话题丁", "流量-话题戊"]
        posts = [p for i, name in enumerate(names) for p in many(4 - i, name)]
        found = linked(lines_of(one(posts), d.CARD_TOP_TRAFFIC))
        self.assertEqual([cl.link[0] for cl in found], [f"「{n}」" for n in names[:3]])

    def test_the_risk_card(self):
        project = one(many(3, A, hot=1, tag=RISK) + many(2, C, hot=2, tag=DEAD))
        (line,) = lines_of(project, d.CARD_RISK_TRAFFIC)
        self.assertEqual(line.main, "「流量-话题丙」2 篇里风控·失效 2 篇、爆 0")
        self.assertEqual(lines_of(one(many(2, A)), d.CARD_RISK_TRAFFIC), (d.CardLine("本期没有风控·失效的帖"),))

    def test_no_products(self):
        self.assertEqual(lines_of(one(many(2, A)), d.CARD_PRODUCT), (d.CardLine("本期没有产品方向的帖"),))

    def test_plain_has_two_cards_and_the_blank_card_when_there_are_blanks(self):
        project = one(many(3, KIND, hot=2) + many(2, STYLE, hot=1))
        self.assertEqual([c.title for c in d.cards(project)], ["篇数最多的方向", "风控·失效最多的方向"])
        self.assertEqual(lines_of(project, d.CARD_TOP)[0],
                         d.CardLine("有方向的 5 篇 · 爆 3", "分 2 个方向 · 出爆的：「贴型A」2、「款式B」1"))
        with_blank = one(many(3, KIND) + many(2))
        self.assertEqual([c.title for c in d.cards(with_blank)], ["篇数最多的方向", "风控·失效最多的方向", "方向空着的帖"])
        (line,) = lines_of(with_blank, d.CARD_BLANK)
        self.assertEqual((line.main, line.small), ("2 篇", "表里有「方向」这一列、没填"))

    def test_every_blank_is_one_card_linking_to_the_blank_filter(self):
        project = one(many(2))
        (card,) = d.cards(project)
        self.assertEqual(card.title, "方向空着的帖")
        (line,) = card.lines
        self.assertEqual(line.link[0], "2 篇")
        self.assertEqual(dict(line.link[1])["dir"], board.BLANK_DIRECTION)

    def test_links_read_back_as_this_table_this_period_this_direction(self):
        def read(params):
            return board.parse_query(parse_qs(urlencode(params)))

        project = one(many(2, A))
        query, unknown = read(d.data_params(project, A))
        self.assertEqual(unknown, [])
        self.assertEqual((query.tables, query.start, query.end, query.days, query.dirs),
                         (("tblP2",), "2026-12-01", "2026-12-20", None, (A,)))
        # 末尾带 via=strategy（2026-12-13）：这一块只在策略面板上，点过去的数据大库顶栏是「回策略面板」那一套。
        self.assertEqual(d.data_params(project, A),
                         [("t", "tblP2"), ("from", "2026-12-01"), ("to", "2026-12-20"), ("dir", A),
                          ("via", "strategy")])
        open_end = one(many(2, A), periods={"tblP2": ("2026-12-01", "")})
        self.assertEqual(d.data_params(open_end, A), [("t", "tblP2"), ("from", "2026-12-01"), ("dir", A),
                                                      ("via", "strategy")])
        self.assertEqual(board.parse_via(parse_qs(urlencode(d.data_params(project, A)))), board.VIA_STRATEGY)
        last30 = one(many(2, A), periods={})
        query, _ = read(d.data_params(last30, board.BLANK_DIRECTION))
        self.assertEqual((query.days, query.dirs), (30, (board.BLANK_DIRECTION,)))
        for cl in linked([cl for card in d.cards(project) for cl in card.lines]):
            self.assertTrue(cl.main.startswith(cl.link[0]))


# ---------------------------------------------------------------- 明细

class TestDetail(unittest.TestCase):
    def test_by_publish_week(self):
        project = one([post(date(2026, 12, 2), A, tags=(HOT,)), post(date(2026, 12, 6), A, hour=23, minute=30),
                       post(date(2026, 12, 14), A, hour=0, minute=30), post(date(2026, 12, 3), KIND),
                       post(date(2026, 12, 14))])
        self.assertEqual(d.detail_heads(project), ("11-30 起", "12-07 起", "12-14 起", "本期合计"))
        rows = d.detail(project)
        self.assertEqual([(r.name, r.cells, r.total) for r in rows],
                         [(A, ("2 篇 1 爆", "", "1 篇 0 爆"), "3 篇 · 爆 1 · 风控·失效 0"),
                          (KIND, ("1 篇 0 爆", "", ""), "1 篇 · 爆 0 · 风控·失效 0"),
                          ("（空）", ("", "", "1 篇 0 爆"), "1 篇 · 爆 0 · 风控·失效 0")])
        self.assertEqual(rows[-1].kind, d.BLANK)

    def test_only_the_counted_modes(self):
        self.assertEqual(d.detail(one(many(2))), [])
        self.assertEqual(d.detail(one(many(2, A), columns=frozenset({"链接"}))), [])


# ---------------------------------------------------------------- /api/strategy 的 by_direction

class TestJson(unittest.TestCase):
    def test_shape(self):
        last = many(1, A, day=date(2026, 11, 5))
        result = scene(before(last), current(many(2, A, hot=1) + many(1, B) + many(1)),
                       periods={"tblP1": P1, "tblP2": P2}, shown=["tblP2"])
        (item,) = json.loads(json.dumps(d.as_json(result), ensure_ascii=False))
        self.assertEqual(set(item), {"table_id", "label", "mode", "sentence", "period", "previous", "posts",
                                     "directions", "blank"})
        self.assertEqual((item["table_id"], item["label"], item["mode"], item["previous"], item["posts"],
                          item["blank"]), ("tblP2", "DEMO_phase2", "by_kind", "DEMO_phase1", 4, 1))
        self.assertEqual(item["period"], {"from": "2026-12-01", "to": "2026-12-20", "own": True})
        self.assertEqual(item["sentence"], result.projects[0].sentence)
        self.assertEqual(item["directions"],
                         [{"name": A, "kind": "traffic", "posts": 2, "hot": 1, "risk_dead": 0,
                           "prev_posts": 1, "prev_hot": 0},
                          {"name": B, "kind": "product", "posts": 1, "hot": 0, "risk_dead": 0,
                           "prev_posts": 0, "prev_hot": 0}])

    def test_without_a_period_previous_or_column(self):
        (item,) = d.as_json(scene(current(many(1, KIND), columns=frozenset({"链接"})), periods={}))
        self.assertEqual(item["period"], {"from": "2026-11-15", "to": "2026-12-14", "own": False})
        self.assertEqual((item["mode"], item["previous"], item["blank"], item["directions"]),
                         ("no_column", None, None, []))
        (item,) = d.as_json(scene(current(many(1, A, hot=1), report_tags_available=False), periods={}))
        self.assertEqual((item["mode"], item["posts"], item["blank"], item["directions"]),
                         ("no_tags", 1, 0, []), "数不全的几种不给方向的数")
        (item,) = d.as_json(scene(current(many(1, A)), periods={"tblP2": ("2026-12-01", "")}))
        self.assertEqual(item["period"], {"from": "2026-12-01", "to": None, "own": True})
        self.assertIsNone(item["directions"][0]["prev_posts"])

    def test_nothing(self):
        self.assertEqual(d.as_json(None), [])
        self.assertEqual(d.as_json(scene(periods={})), [])


# ---------------------------------------------------------------- 句子的规矩

def every_project():
    """每一种、每一个句式各一个（分类模式带上期、不带上期都有）。"""
    out = [one(many(2, A), error="x"), one(many(1, A), columns=frozenset({"链接"})), one([]),
           one(many(2)), one(many(2, "流量贴")), one(many(2, A), report_tags_available=False)]
    out += [one(many(3, A, hot=2) + many(1, C)), one(many(3, A, hot=1)),
            one(many(3, A, hot=1) + many(1, C, hot=1, tag=SUPER) + many(1, B, hot=1) + many(1, KIND) + many(1)),
            one(many(2, A) + many(1, C) + many(2, B)), one(many(2, B, hot=1) + many(1, KIND)),
            one(many(20, A, hot=5) + many(19, C, hot=3, tag=RISK)),
            TestPrevious().compared(), TestPrevious().compared(prev_flags={"error": "x"})]
    out += [one(many(3, KIND, hot=2) + many(2, STYLE, hot=1)),
            one(many(3, KIND, hot=1) + many(2, STYLE, hot=2) + many(1, STYLE_C, hot=1) + many(2)),
            one(many(2, KIND) + many(1, STYLE) + many(1)), one(many(2, KIND), periods={})]
    return out


class TestSentenceRules(unittest.TestCase):
    def test_every_mode_is_covered(self):
        self.assertEqual({p.mode for p in every_project()},
                         {d.MODE_UNREAD, d.MODE_NO_COLUMN, d.MODE_NO_POSTS, d.MODE_ALL_BLANK, d.MODE_TYPES_ONLY,
                          d.MODE_NO_TAGS, d.MODE_BY_KIND, d.MODE_PLAIN})

    def test_every_number_in_the_sentence_is_on_a_card(self):
        for project in every_project():
            with self.subTest(sentence=project.sentence):
                have = set(NUM.findall(card_text(project)))
                for token in NUM.findall(project.sentence):
                    self.assertIn(token, have, card_text(project))

    def test_no_causal_words(self):
        for project in every_project():
            rows = d.detail(project)
            texts = [project.sentence, project.suggestion, card_text(project),
                     *(c.title for c in d.cards(project)), *(" ".join(r.cells) + r.total for r in rows)]
            for text in texts:
                for word in pc.CAUSAL:
                    self.assertNotIn(word, text, text)

    def test_the_suggestion_is_the_fixed_one(self):
        self.assertEqual(d.SUGGESTION, "策略定：本周主推哪个方向、停哪个。")


# ---------------------------------------------------------------- 只 import board、config、period_check

class TestPurity(unittest.TestCase):
    def imports(self):
        tree = ast.parse(pathlib.Path(d.__file__).read_text(encoding="utf-8"))
        names, local, modules = set(), set(), set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(a.name.split(".")[-1] for a in node.names)
                modules.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.update(a.name for a in node.names)
                if node.module:
                    names.add(node.module.split(".")[-1])
                if node.level:
                    local.update([node.module] if node.module else [a.name for a in node.names])
                else:
                    modules.add(node.module)
        return names, local, modules

    def test_no_io_imports(self):
        names, _local, _modules = self.imports()
        for banned in ("feishu", "transport", "panel", "panel_view", "providers", "search_daily",
                       "trial", "visibility", "manual_numbers", "panel_settings", "period_view", "strategy",
                       "summary", "runner", "directions_view", "requests", "request", "socket", "threading",
                       "time"):
            self.assertNotIn(banned, names)

    def test_only_board_config_and_period_check_from_the_package(self):
        _names, local, modules = self.imports()
        self.assertEqual(local, {"board", "config", "period_check"})
        self.assertLessEqual(modules, {"__future__", "dataclasses", "datetime", "fractions", "typing"})

    def test_the_old_period_check_names_still_work(self):
        self.assertIs(pc._pairs, pc.pairs)
        self.assertIs(pc._superseded, pc.superseded)
        self.assertIs(pc._previous, pc.previous_table)

    def test_direction_column(self):
        snap = current()
        self.assertTrue(board.direction_column(snap), "不知道有哪些列 = 按有算")
        snap.columns = frozenset({"链接"})
        self.assertFalse(board.direction_column(snap))
        snap.columns = frozenset({"链接", summary.DIRECTION_COLUMN})
        self.assertTrue(board.direction_column(snap))


if __name__ == "__main__":
    unittest.main()
