"""策略面板块①「近 3 天有没有冒头的帖？」的纯函数（rising，2026-12 策略面板改版第 2 步 2c）。

全是编的数据：项目叫 DEMO_phase2 / ZETA，表是 tblP2 / tblZ，方向值是「流量-话题甲」「流量-话题丙」「产品-话题乙」，
素人编号 S-1001 这种。时钟钉死（NOW = 北京时间 12-08 14:00，借 tests/test_strategy.py 的），不用真时钟。
清单②的行大多直接拼 strategy.NewRow（「为什么在这」照 strategy.new_reasons 算，和清单②同一个函数）；
「和页首那一句数一样」那一组用 strategy.build 从表行现算。

钉的几件事：
* 第一条满足的生效：没读全 → 1 近 3 天 0 篇 → 2 有在冒头的 → 3 表里没有「起量时间」→ 4 只有快到线的 → 5 其余 → 6；
* 在冒头 / 快到线和清单②、页首「今天要你定的」同一个判法，同一个 board 上数一样；
* 在冒头句：挑评论最多的一篇（并列取起量时间近的、再按 record_id），带它的素人编号（空着写「没填素人编号」）；
  方向一个 / 几个 / 空着 / 没这一列；
  第几天两头不一样写范围；评论数还没有；比上次可以是 0、负数（真减号）；块④的数（有 / 没算出来 / 数不全）；
* 判不全说出来（还没有评论数、数是旧的），缺「起量时间」那一种不重复；建议只在有在冒头、快到线的时候出；
* 句子里只有固定的判断词，没有因果词；句子里的每个数卡片上都有；「近 3 天」跟着 NEW_POST_HOURS 走；
* 摆哪几个项目和块④一样（项目条、项目条的顺序、同一个代号的老表不单独摆）；
* /api/strategy 的 rising：每篇在冒头的帖只给清单② JSON 里本来就有的键；
* 投流记录（第 4 步 4a）：句子后面接半句（有记录 / 没记录 / 没有投流列三种，没读全的不接、不知道的不接），不写「没投」；
  投流记录卡跟着原来的卡片出（不新加出卡的条件），最近 5 条新的在前、行链接和清单②一个拼法；JSON 只给数和日子；
* 只 import strategy、directions、period_check、boosts、config。
"""

import ast
import itertools
import json
import pathlib
import re
import unittest
from datetime import date
from unittest import mock

from xhsearch import board, boosts, directions as d, panel_view, period_check as pc, rising, strategy, summary
from xhsearch.config import Settings

from tests.test_strategy import F, NOW, NOW_MS, build, snap, xhs
from tests.test_strategy_new_posts import ago, full

HOUR = 3_600_000
NUM = re.compile(r"[0-9]{2}-[0-9]{2}|[0-9]+")
A = "流量-话题甲"
C = "流量-话题丙"
B = "产品-话题乙"
LABEL = "DEMO_phase2"
TABLE = "tblP2"
MINUS = "−"
SUGGESTION = ("策略定：投不投（投了请执行在表里填投流平台、开投时间、投流结果）；"
              "要搜索就同步发产品帖或投聚光搜索（花钱）。")
DIRECTION = summary.DIRECTION_COLUMN

_ids = itertools.count(1)


def row(*, comments=60, previous=None, surge_hours=None, dirs=(A,), missing=frozenset(), age_hours=30,
        hot=False, hot_line=50, persona="S-1001", table=TABLE, label=LABEL, record_id=None,
        inferred=False, line_age_hours=None, record_url=None, post_url=None):
    """清单②的一行（strategy.NewRow）。surge_hours = 起量时间在几小时前（None = 没起量）；
    inferred + line_age_hours = 没填发布时间、按链接 ID 推的（第几天是个范围）。"""
    n = next(_ids)
    record_id = record_id or f"rec{n:04d}"
    item = strategy.NewRow(
        project=label, table_id=table, record_id=record_id,
        record_url=(f"https://example.invalid/base/bascDEMO?table={table}&record={record_id}"
                    if record_url is None else record_url),
        persona=persona, writer="", platform="xhs", post_url=xhs(n) if post_url is None else post_url,
        publish_ms=NOW_MS - int(age_hours * HOUR), publish_inferred=inferred,
        line_publish_ms=None if line_age_hours is None else NOW_MS - int(line_age_hours * HOUR),
        comment_count=comments, previous_count=previous, observed_ms=None, checked_ms=None,
        surge_ms=None if surge_hours is None else NOW_MS - int(surge_hours * HOUR), tier="", hot=hot,
        hot_line=hot_line, comment_status="", negative_status="", exposure=None, screenshot=False,
        archived=False, kept=False, overdue=False, missing=frozenset(missing), directions=tuple(dirs))
    item.reasons = strategy.new_reasons(item, Settings())
    return item


def surging(comments=85, **kw):
    kw.setdefault("surge_hours", 8)
    return row(comments=comments, **kw)


def near(comments=40, **kw):
    return row(comments=comments, **kw)


def line(label=LABEL, table=TABLE, **kw):
    return strategy.ProjectLine(label=label, table_id=table, **kw)


def board_of(rows=(), lines=None, others=()):
    b = strategy.Board(as_of_ms=NOW_MS)
    b.projects = list(lines) if lines is not None else [line()]
    b.others = list(others)
    b.new_posts = list(rows)
    return b


def block4(*tallies, label=LABEL, table=TABLE, mode=d.MODE_BY_KIND):
    """块④那一份：这个项目每个方向 (名字, 本期篇数, 爆)。"""
    project = d.Project(table_id=table, label=label, name=pc.period_name(label), mode=mode,
                        tallies=[d.Tally(name=n, kind=d.kind_of(n), posts=p, hot=h) for n, p, h in tallies])
    return d.Result(now_ms=NOW_MS, today=pc.beijing_today(NOW_MS), projects=[project])


UNSET = object()


def one(*rows, by_direction=UNSET, the_line=None) -> rising.ProjectRising:
    """项目条上只有 DEMO_phase2 一个项目；by_direction 不给 = 块④有这个项目、没有方向（数全、空着）。"""
    if by_direction is UNSET:
        by_direction = block4()
    result = rising.build(board_of(rows, [the_line or line()]), Settings(), by_direction, now_ms=NOW_MS)
    (project,) = result.projects
    return project


def card_text(project) -> str:
    return " ".join(f"{c.title} " + " ".join(f"{cl.main} {cl.small}" for cl in c.lines)
                    for c in rising.cards(project, NOW_MS))


def titles(project) -> list:
    return [c.title for c in rising.cards(project, NOW_MS)]


# ---------------------------------------------------------------- 判法：和清单②、页首那一句同一个

class TestSameJudgement(unittest.TestCase):
    def test_a_post_with_both_reasons_is_only_rising(self):
        both = surging(comments=40)
        self.assertEqual(both.reasons, [strategy.REASON_SURGE, strategy.REASON_NEAR])
        self.assertTrue(rising.is_rising(both))
        self.assertFalse(rising.is_near(both))
        only_near = near()
        self.assertTrue(rising.is_near(only_near))
        self.assertFalse(rising.is_rising(only_near))
        for quiet in (row(comments=10), row(comments=50), row(comments=None), row(hot=True, comments=10)):
            self.assertFalse(rising.is_rising(quiet) or rising.is_near(quiet), quiet.reasons)

    def test_the_counts_are_the_ones_in_the_first_sentence(self):
        """同一个 board：块①各项目在冒头 / 快到线加起来 == 页首「今天要你定的」那两个数。"""
        no_surge = {F.surge_time: None}
        board_ = build(
            snap([full("a1", xhs(1), comments=85), full("a2", xhs(2), comments=40),
                  full("a3", xhs(3), comments=35, cells=no_surge), full("a4", xhs(4), comments=10, cells=no_surge),
                  full("a5", xhs(5), comments=45, cells=no_surge)], label="DEMO_phase2", table_id="tblP2"),
            snap([full("z1", xhs(11), comments=120, tags=["爆贴"]), full("z2", xhs(12), comments=49, cells=no_surge),
                  full("z3", xhs(13), comments=None, cells=no_surge)], label="ZETA", table_id="tblZ"))
        result = rising.build(board_, Settings(), None, now_ms=board_.as_of_ms)
        found = (sum(len(p.rising) for p in result.projects), sum(len(p.near) for p in result.projects))
        decide = panel_view._strat_decide(board_, Settings())
        numbers = re.findall(r"<b class=num>(\d+)</b> 篇", decide)
        self.assertEqual(found, (3, 3))
        self.assertEqual([int(x) for x in numbers], list(found), decide)
        self.assertEqual([p.label for p in result.projects], ["DEMO_phase2", "ZETA"])


# ---------------------------------------------------------------- 第一条满足的生效

class TestModes(unittest.TestCase):
    def test_1_not_read_fully(self):
        project = one(surging(), the_line=line(error="这张表这一趟没读全，数字待核实", overdue_rows=2))
        self.assertEqual((project.mode, project.sentence), (rising.MODE_UNREAD, "这一趟没读全，答不了。"))
        self.assertEqual((project.caveats, project.suggestion, project.rising, project.new_count), ([], "", [], 0))
        self.assertEqual(rising.cards(project, NOW_MS), [])

    def test_2_no_new_posts(self):
        project = one()
        self.assertEqual((project.mode, project.sentence), (rising.MODE_NO_NEW, "近 3 天没有新帖。"))
        self.assertEqual((project.caveats, project.suggestion), ([], ""))
        self.assertEqual(one(the_line=line(overdue_rows=1)).caveats, ["数是旧的"], "「没有」也是判断，数旧了要说")

    def test_3_rising(self):
        project = one(surging(previous=55), row(comments=10))
        self.assertEqual(project.mode, rising.MODE_RISING)
        self.assertEqual(project.sentence, "近 3 天 1 篇在冒头：S-1001（「流量-话题甲」），第 1 天 85 条评论（比上次 +30）。")
        self.assertEqual(project.suggestion, SUGGESTION)

    def test_4_no_surge_column(self):
        lacking = frozenset({F.surge_time})
        project = one(row(comments=10, missing=lacking), row(comments=None, missing=lacking))
        self.assertEqual(project.mode, rising.MODE_NO_SURGE_COLUMN)
        self.assertEqual(project.sentence, "近 3 天 2 篇新帖；这张表没有「起量时间」这一列，在冒头判不出。")
        self.assertEqual(project.suggestion, "")
        self.assertEqual(project.caveats, ["1 篇新帖还没有评论数"], "缺列那一句不重复")

    def test_4_with_near_ones(self):
        lacking = frozenset({F.surge_time})
        project = one(near(missing=lacking), near(comments=45, missing=lacking), row(comments=3, missing=lacking))
        self.assertEqual(project.mode, rising.MODE_NO_SURGE_COLUMN, "缺列先于只有快到线的")
        self.assertEqual(project.sentence, "近 3 天 3 篇新帖；这张表没有「起量时间」这一列，在冒头判不出。"
                                           "2 篇快到线（离爆贴线不到 20 条）。")
        self.assertEqual(project.suggestion, SUGGESTION)

    def test_the_column_name_follows_the_settings(self):
        settings = Settings()
        settings.fields.surge_time = "起量时刻"
        result = rising.build(board_of([row(missing={"起量时刻"})]), settings, None, now_ms=NOW_MS)
        self.assertIn("这张表没有「起量时刻」这一列", result.projects[0].sentence)

    def test_5_only_near(self):
        project = one(near(), row(comments=5), row(comments=1))
        self.assertEqual(project.mode, rising.MODE_NEAR)
        self.assertEqual(project.sentence, "近 3 天 3 篇新帖，没有在冒头的；1 篇快到线（离爆贴线不到 20 条）。")
        self.assertEqual(project.suggestion, SUGGESTION)

    def test_6_none(self):
        project = one(row(comments=5), row(comments=50, hot=True))
        self.assertEqual(project.mode, rising.MODE_NONE)
        self.assertEqual(project.sentence, "近 3 天 2 篇新帖，没有冒头的。")
        self.assertEqual((project.suggestion, project.caveats), ("", []))
        self.assertEqual(rising.cards(project, NOW_MS), [])


# ---------------------------------------------------------------- 在冒头句

class TestRisingSentence(unittest.TestCase):
    def test_one_direction_with_hot_posts_this_period(self):
        project = one(surging(previous=55), by_direction=block4((A, 9, 2)))
        self.assertEqual(project.sentence, "近 3 天 1 篇在冒头：S-1001（「流量-话题甲」），第 1 天 85 条评论（比上次 +30）。"
                                           "这个方向第二期已出 2 篇爆（共 9 篇）。")

    def test_one_direction_without_hot_posts_this_period(self):
        project = one(surging(previous=55), by_direction=block4((A, 3, 0)))
        self.assertTrue(project.sentence.endswith("这个方向第二期 3 篇，还没有爆。"), project.sentence)

    def test_this_period_is_called_what_block_four_calls_it(self):
        by_direction = block4((A, 3, 1), label="ZETA", table="tblZ")
        result = rising.build(board_of([surging(table="tblZ", label="ZETA")], [line("ZETA", "tblZ")]),
                              Settings(), by_direction, now_ms=NOW_MS)
        self.assertTrue(result.projects[0].sentence.endswith("这个方向本期已出 1 篇爆（共 3 篇）。"))

    def test_several_rising_the_most_comments_is_named(self):
        project = one(surging(comments=60, dirs=(C,)), surging(comments=85, previous=90), near(),
                      by_direction=block4((A, 9, 2), (C, 4, 0)))
        self.assertEqual(project.sentence, f"近 3 天 2 篇在冒头，评论最多的是 S-1001（「流量-话题甲」那篇）：第 1 天 85 条评论"
                                           f"（比上次 {MINUS}5）。这个方向第二期已出 2 篇爆（共 9 篇）。另 1 篇快到线。")
        self.assertEqual([r.comment_count for r in project.rising], [85, 60])

    def test_ties_go_to_the_latest_surge_then_the_record_id(self):
        early = surging(comments=70, surge_hours=20, record_id="rec9001", persona="S-2001")
        late = surging(comments=70, surge_hours=2, record_id="rec9002", persona="S-2002")
        self.assertEqual([r.persona for r in one(early, late).rising], ["S-2002", "S-2001"])
        same_a = surging(comments=70, surge_hours=5, record_id="rec9004", persona="S-2004")
        same_b = surging(comments=70, surge_hours=5, record_id="rec9003", persona="S-2003")
        self.assertEqual([r.persona for r in one(same_a, same_b).rising], ["S-2003", "S-2004"])
        none_yet = surging(comments=None, surge_hours=1, persona="S-2005")
        self.assertEqual([r.persona for r in one(none_yet, early).rising], ["S-2001", "S-2005"],
                         "没有评论数的排最后")

    def test_several_directions(self):
        project = one(surging(dirs=(A, B, A)), surging(comments=20, dirs=(C,)),
                      by_direction=block4((A, 9, 2), (B, 2, 0)))
        self.assertEqual(project.sentence, "近 3 天 2 篇在冒头，评论最多的是 S-1001（「流量-话题甲」「产品-话题乙」那篇）："
                                           "第 1 天 85 条评论。它填了 2 个方向，各方向第二期的数见下面。")
        single = one(surging(dirs=(A, B)), by_direction=block4((A, 9, 2)))
        self.assertEqual(single.sentence, "近 3 天 1 篇在冒头：S-1001（「流量-话题甲」「产品-话题乙」），第 1 天 85 条评论。"
                                          "它填了 2 个方向，各方向第二期的数见下面。")

    def test_blank_direction(self):
        self.assertEqual(one(surging(dirs=()), by_direction=block4((A, 9, 2))).sentence,
                         "近 3 天 1 篇在冒头：S-1001（方向空着），第 1 天 85 条评论。")
        self.assertEqual(one(surging(dirs=()), surging(comments=9), by_direction=block4((A, 9, 2))).sentence,
                         "近 3 天 2 篇在冒头，评论最多的是 S-1001（方向空着那篇）：第 1 天 85 条评论。")

    def test_no_direction_column(self):
        gone = frozenset({DIRECTION})
        self.assertEqual(one(surging(dirs=(), missing=gone), by_direction=block4((A, 9, 2))).sentence,
                         "近 3 天 1 篇在冒头：S-1001，第 1 天 85 条评论。")
        self.assertEqual(one(surging(dirs=(), missing=gone), surging(comments=9, dirs=(), missing=gone)).sentence,
                         "近 3 天 2 篇在冒头，评论最多的是 S-1001：第 1 天 85 条评论。")

    def test_the_persona_is_named_so_the_copied_summary_says_which_post(self):
        """12-13 交接前：句子里带那一篇的素人编号（「复制小结」发到群里，执行看编号才知道是哪篇）；
        编号空着写「没填素人编号」，不留空括号、不套两层括号。
        12-13 夜：空着时不当名字塞进「是 ___」（「评论最多的是 没填素人编号」读不通），和方向一起放进括号。"""
        self.assertEqual(one(surging(persona="S-2001")).sentence,
                         "近 3 天 1 篇在冒头：S-2001（「流量-话题甲」），第 1 天 85 条评论。")
        blank = one(surging(persona=""))
        self.assertEqual(blank.sentence, "近 3 天 1 篇在冒头（没填素人编号，「流量-话题甲」），第 1 天 85 条评论。")
        self.assertNotIn("（）", blank.sentence)
        self.assertNotIn("（（", blank.sentence)
        self.assertEqual(rising.WHO_BLANK, "没填素人编号")
        several = one(surging(persona="", comments=90), surging(persona="S-2002")).sentence
        self.assertEqual(several, "近 3 天 2 篇在冒头，评论最多的那篇（没填素人编号，「流量-话题甲」）：第 1 天 90 条评论。")
        self.assertNotIn("评论最多的是 没填素人编号", several)
        gone = frozenset({DIRECTION})
        self.assertEqual(one(surging(persona="", dirs=(), missing=gone)).sentence,
                         "近 3 天 1 篇在冒头（没填素人编号），第 1 天 85 条评论。")
        self.assertEqual(one(surging(persona="", comments=90, dirs=(), missing=gone),
                             surging(persona="S-2002", dirs=(), missing=gone)).sentence,
                         "近 3 天 2 篇在冒头，评论最多的那篇（没填素人编号）：第 1 天 90 条评论。")

    def test_no_comment_count_yet(self):
        self.assertEqual(one(surging(comments=None)).sentence, "近 3 天 1 篇在冒头：S-1001（「流量-话题甲」），第 1 天，评论数还没有。")

    def test_the_change_since_last_time(self):
        cases = ((55, "（比上次 +30）"), (85, "（比上次 +0）"), (88, f"（比上次 {MINUS}3）"), (None, ""))
        for previous, want in cases:
            with self.subTest(previous=previous):
                text = one(surging(previous=previous)).sentence
                self.assertEqual(text, f"近 3 天 1 篇在冒头：S-1001（「流量-话题甲」），第 1 天 85 条评论{want}。")
                self.assertNotIn("-", text.replace("流量-话题甲", "").replace("S-1001", ""), "负数用真减号")
        self.assertNotIn("小时 +", one(surging(previous=55)).sentence, "不写「8 小时 +30」")

    def test_a_day_range_when_the_publish_time_is_inferred(self):
        text = one(surging(inferred=True, age_hours=60, line_age_hours=20)).sentence
        self.assertEqual(text, "近 3 天 1 篇在冒头：S-1001（「流量-话题甲」），第 0～2 天 85 条评论。")

    def test_no_day_when_it_cannot_be_worked_out(self):
        future = surging(age_hours=-5)
        self.assertIsNone(future.age_span(NOW_MS))
        self.assertEqual(one(future).sentence, "近 3 天 1 篇在冒头：S-1001（「流量-话题甲」），85 条评论。")
        self.assertEqual(one(surging(age_hours=-5, comments=None)).sentence, "近 3 天 1 篇在冒头：S-1001（「流量-话题甲」），评论数还没有。")

    def test_block_four_not_worked_out(self):
        project = one(surging(), by_direction=None)
        self.assertEqual(project.sentence, "近 3 天 1 篇在冒头：S-1001（「流量-话题甲」），第 1 天 85 条评论。")
        self.assertTrue(project.directions_failed)
        self.assertEqual(titles(project)[1], "这个方向第二期")
        self.assertIn("各方向第二期的数这一趟没算出来", card_text(project))
        plain = rising.build(board_of([surging(table="tblZ", label="ZETA")], [line("ZETA", "tblZ")]),
                             Settings(), None, now_ms=NOW_MS).projects[0]
        self.assertIn("各方向本期的数这一趟没算出来", card_text(plain))
        self.assertFalse(one(surging(dirs=()), by_direction=None).directions_failed, "方向空着的不说")

    def test_block_four_without_full_numbers_says_nothing(self):
        for mode in (d.MODE_NO_TAGS, d.MODE_UNREAD, d.MODE_NO_COLUMN):
            with self.subTest(mode=mode):
                project = one(surging(), by_direction=block4((A, 9, 2), mode=mode))
                self.assertEqual(project.sentence, "近 3 天 1 篇在冒头：S-1001（「流量-话题甲」），第 1 天 85 条评论。")
                self.assertEqual(len(titles(project)), 1)

    def test_block_four_without_this_direction_or_project_says_nothing(self):
        self.assertEqual(one(surging(), by_direction=block4((C, 9, 2))).sentence,
                         "近 3 天 1 篇在冒头：S-1001（「流量-话题甲」），第 1 天 85 条评论。")
        self.assertEqual(one(surging(dirs=(A, B)), by_direction=block4((C, 9, 2))).sentence,
                         "近 3 天 1 篇在冒头：S-1001（「流量-话题甲」「产品-话题乙」），第 1 天 85 条评论。")
        other = block4((A, 9, 2), label="ZETA", table="tblZ")
        project = one(surging(), by_direction=other)
        self.assertEqual(project.sentence, "近 3 天 1 篇在冒头：S-1001（「流量-话题甲」），第 1 天 85 条评论。")
        self.assertFalse(project.directions_failed)


# ---------------------------------------------------------------- 判不全、建议

class TestCaveats(unittest.TestCase):
    def test_posts_without_a_comment_count(self):
        project = one(surging(comments=None), row(comments=None), row(comments=None), row(comments=5))
        self.assertEqual(project.caveats, ["2 篇新帖还没有评论数"], "已经在冒头的不算")

    def test_stale_numbers(self):
        project = one(row(comments=None), the_line=line(overdue_rows=3))
        self.assertEqual(project.caveats, ["1 篇新帖还没有评论数", "数是旧的"])
        self.assertEqual(project.sentence, "近 3 天 1 篇新帖，没有冒头的。")

    def test_the_suggestion_only_with_rising_or_near_posts(self):
        self.assertEqual(rising.SUGGESTION, SUGGESTION)
        self.assertEqual(one(surging()).suggestion, SUGGESTION)
        self.assertEqual(one(near()).suggestion, SUGGESTION)
        self.assertEqual(one(row(comments=1)).suggestion, "")


# ---------------------------------------------------------------- 卡片

class TestCards(unittest.TestCase):
    def test_the_rising_card(self):
        top = surging(previous=55, persona="S-1001", record_id="recTop")
        project = one(top, surging(comments=48, dirs=(), surge_hours=30, persona=""),
                      surging(comments=None, dirs=(A, C), persona="S-1003"), row(comments=1))
        (card,) = rising.cards(project, NOW_MS)[:1]
        self.assertEqual(card.title, "在冒头的帖（近 3 天 4 篇新帖里 3 篇）")
        first, second, third = card.lines
        self.assertEqual(first.main, "S-1001 · 「流量-话题甲」 · 第 1 天 · 85 条评论 · 比上次 +30")
        self.assertEqual(first.small, "起量 12-08 06:00（北京时间） · 已到线")
        self.assertEqual((first.record_url, first.post_url), (top.record_url, top.post_url))
        self.assertEqual(second.main, "（没填素人编号） · 方向空着 · 第 1 天 · 48 条评论")
        self.assertEqual(second.small, "起量 12-07 08:00（北京时间） · 离爆贴线差 2 条")
        self.assertEqual(third.main, "S-1003 · 「流量-话题甲」「流量-话题丙」（2 个方向） · 第 1 天 · 评论数还没有")
        self.assertEqual(third.small, "起量 12-08 06:00（北京时间）")

    def test_the_direction_card(self):
        project = one(surging(dirs=(A, B)), surging(comments=60, dirs=(C, A)), surging(comments=50, dirs=()),
                      by_direction=block4((A, 9, 2), (B, 2, 0), (C, 1, 1)))
        cards = rising.cards(project, NOW_MS)
        self.assertEqual(cards[1].title, "这几个方向第二期")
        self.assertEqual([cl.main for cl in cards[1].lines],
                         ["「流量-话题甲」第二期 9 篇 2 爆", "「产品-话题乙」第二期 2 篇 0 爆", "「流量-话题丙」第二期 1 篇 1 爆"])
        self.assertEqual(rising.cards(one(surging(), by_direction=block4((A, 9, 2))), NOW_MS)[1].title,
                         "这个方向第二期")
        self.assertEqual(titles(one(surging(), by_direction=block4())), ["在冒头的帖（近 3 天 1 篇新帖里 1 篇）"],
                         "块④没有这个方向的数就不出这张卡")

    def test_the_near_card_lists_five(self):
        rows = [near(comments=31 + i, persona=f"S-30{i:02d}") for i in range(7)]
        project = one(*rows)
        (card,) = rising.cards(project, NOW_MS)
        self.assertEqual(card.title, "快到线的帖（近 3 天 7 篇新帖里 7 篇，离爆贴线不到 20 条）")
        self.assertEqual(len(card.lines), 6)
        self.assertEqual(card.lines[0].main, "S-3006 · 37 条评论 · 差 13 条 · 「流量-话题甲」")
        self.assertEqual((card.lines[-1].main, card.lines[-1].small), ("", "另 2 篇见明细"))
        self.assertEqual((card.lines[0].record_url, card.lines[0].post_url), ("", ""))
        self.assertEqual(len(rising.cards(one(*rows[:5]), NOW_MS)[0].lines), 5)

    def test_near_card_with_blank_or_no_direction(self):
        (card,) = rising.cards(one(near(dirs=()), near(comments=35, dirs=(), missing={DIRECTION})), NOW_MS)
        self.assertEqual([cl.main for cl in card.lines], ["S-1001 · 40 条评论 · 差 10 条 · 方向空着",
                                                          "S-1001 · 35 条评论 · 差 15 条"])

    def test_no_cards_without_rising_or_near(self):
        lacking = frozenset({F.surge_time})
        for project in (one(), one(row(comments=1)), one(row(comments=1, missing=lacking)),
                        one(surging(), the_line=line(error="x"))):
            with self.subTest(mode=project.mode):
                self.assertEqual(rising.cards(project, NOW_MS), [])


# ---------------------------------------------------------------- 摆哪几个项目

class TestWhichProjects(unittest.TestCase):
    def test_the_strip_in_its_order(self):
        lines = [line("ZETA", "tblZ"), line()]
        rows = [surging(table="tblZ", label="ZETA"), row(comments=1), surging(table="tblQ", label="QUIET")]
        result = rising.build(board_of(rows, lines, others=[line("QUIET", "tblQ")]), Settings(), None,
                              now_ms=NOW_MS)
        self.assertEqual([(p.label, p.new_count) for p in result.projects], [("ZETA", 1), (LABEL, 1)])

    def test_an_old_table_whose_next_one_started_is_not_shown(self):
        lines = [line("DEMO_phase1", "tblP1"), line()]
        periods = {"tblP1": board.Period("2026-11-01", "2026-11-30"), TABLE: board.Period("2026-12-01", "2026-12-20")}
        result = rising.build(board_of([], lines), Settings(), None, now_ms=NOW_MS, periods=periods)
        self.assertEqual([p.label for p in result.projects], [LABEL])
        everything = rising.build(board_of([], lines), Settings(), None, now_ms=NOW_MS)
        self.assertEqual([p.label for p in everything.projects], ["DEMO_phase1", LABEL], "执行期没给 = 都摆")

    def test_the_next_table_can_be_outside_the_strip(self):
        lines = [line("DEMO_phase1", "tblP1")]
        quiet = [line()]
        b = board_of([], lines)
        b.quiet_lines = quiet
        periods = {"tblP1": board.Period("2026-11-01", "2026-11-30"), TABLE: board.Period("2026-12-01", "")}
        self.assertEqual(rising.build(b, Settings(), None, now_ms=NOW_MS, periods=periods).projects, [])

    def test_nothing(self):
        self.assertEqual(rising.build(None, Settings(), None, now_ms=NOW_MS).projects, [])
        self.assertEqual(rising.build(board_of([], []), None, None, now_ms=NOW_MS).projects, [])
        self.assertEqual(rising.as_json(None), [])


# ---------------------------------------------------------------- 投流记录（第 4 步 4a）

TABLE_URL = "https://example.invalid/base/bascDEMO?table=tblP2"
TODAY = date(2026, 12, 8)


def record(rid, month, day, source=boosts.START, platform="", result=""):
    return boosts.Record(record_id=rid, day=date(2026, month, day), source=source, platform=platform, result=result)


# 近 30 天 = 11-09～12-08：recB01 在外面；里面 6 条，「没投上」2 条；还有 2 格认不出。
LOG = boosts.BoostLog(today=TODAY, unreadable=2, records=(
    record("recB01", 11, 2, platform="聚光", result="没投上"),
    record("recB02", 11, 20, source=boosts.OPS_MARK),
    record("recB03", 11, 25, platform="聚光", result="没投上"),
    record("recB04", 11, 28, source=boosts.OPS_TIME),
    record("recB05", 12, 1, platform="App 薯条", result="没投上"),
    record("recB06", 12, 3, source=boosts.OPS_MARK),
    record("recB07", 12, 5, result="跑完了")))
EMPTY = boosts.BoostLog(today=TODAY)
NO_COLUMNS = boosts.BoostLog(today=TODAY, columns_missing=True)
OLD_ONLY = boosts.BoostLog(today=TODAY, records=(record("recB01", 10, 1, source=boosts.OPS_MARK),))


def boosted(log=LOG, **kw):
    return line(boosts=log, table_url=TABLE_URL, **kw)


def boost_card(project):
    (card,) = [c for c in rising.cards(project, NOW_MS) if c.title == rising.CARD_BOOST]
    return card


class TestBoostHalfSentence(unittest.TestCase):
    def test_with_records_says_the_last_day(self):
        project = one(surging(previous=55), the_line=boosted())
        self.assertEqual(project.sentence, "近 3 天 1 篇在冒头：S-1001（「流量-话题甲」），第 1 天 85 条评论（比上次 +30）。"
                                           "本项目最近一次投流记录：12-05。")

    def test_with_the_columns_but_no_record(self):
        self.assertEqual(one(near(), the_line=boosted(EMPTY)).sentence,
                         "近 3 天 1 篇新帖，没有在冒头的；1 篇快到线（离爆贴线不到 20 条）。本项目表里没有投流记录。")

    def test_without_any_boost_column(self):
        self.assertEqual(one(row(comments=5), the_line=boosted(NO_COLUMNS)).sentence,
                         "近 3 天 1 篇新帖，没有冒头的。本项目表里没有投流列。")

    def test_no_new_posts_still_gets_the_half(self):
        self.assertEqual(one(the_line=boosted()).sentence, "近 3 天没有新帖。本项目最近一次投流记录：12-05。")

    def test_a_record_older_than_30_days_is_still_the_last_one(self):
        self.assertEqual(one(the_line=boosted(OLD_ONLY)).sentence, "近 3 天没有新帖。本项目最近一次投流记录：10-01。")

    def test_not_read_fully_gets_no_half_and_no_card(self):
        project = one(surging(), the_line=boosted(error="这张表这一趟没读全，数字待核实"))
        self.assertEqual((project.sentence, project.boosts), ("这一趟没读全，答不了。", None))
        self.assertEqual(rising.cards(project, NOW_MS), [])
        self.assertIsNone(rising.project_json(project, NOW_MS)["boosts"])

    def test_unknown_gets_no_half(self):
        self.assertEqual(one(the_line=boosted(None)).sentence, "近 3 天没有新帖。")

    def test_never_says_did_not_boost(self):
        for log in (LOG, EMPTY, NO_COLUMNS, OLD_ONLY):
            for project in (one(the_line=boosted(log)), one(near(), the_line=boosted(log))):
                with self.subTest(sentence=project.sentence):
                    self.assertNotIn("没投", project.sentence)
                    rest = card_text(project).replace(rising.BOOST_NOTE, "").replace(boosts.NOT_PLACED, "")
                    self.assertNotIn("没投", rest)


class TestBoostCard(unittest.TestCase):
    def test_the_card_counts_lists_five_newest_first_and_notes(self):
        project = one(surging(previous=55), near(), the_line=boosted())
        self.assertEqual(titles(project)[-1], "投流记录", "放在最后")
        card = boost_card(project)
        self.assertEqual([(cl.main, cl.small) for cl in card.lines], [
            ("近 30 天 6 次 · 最近一次 12-05 · 其中「没投上」2 次", ""),
            ("12-05 · 开投时间 · 跑完了", ""),
            ("12-03 · 维护情况", ""),
            ("12-01 · 开投时间 · App 薯条 · 没投上", ""),
            ("11-28 · 维护时间", ""),
            ("11-25 · 开投时间 · 聚光 · 没投上", ""),
            ("", "另 2 格写了字但认不出日子")])
        # 「不等于实际投没投」那句不再每张卡各说一遍（12-13 交接前），在块①标题下面说一次（rising_view.SUB）。
        self.assertNotIn(rising.BOOST_NOTE, card_text(project))

    def test_each_record_links_to_its_row_like_the_new_posts_list(self):
        card = boost_card(one(surging(), the_line=boosted()))
        self.assertEqual([cl.record_url for cl in card.lines[1:6]],
                         [f"{TABLE_URL}&record=recB0{n}" for n in (7, 6, 5, 4, 3)])
        self.assertEqual({cl.post_url for cl in card.lines}, {""})
        bare = boost_card(one(surging(), the_line=line(boosts=LOG)))
        self.assertEqual({cl.record_url for cl in bare.lines}, {""}, "没有表链接就不给行链接")

    def test_no_record_in_the_table(self):
        card = boost_card(one(surging(), the_line=boosted(EMPTY)))
        self.assertEqual([(cl.main, cl.small) for cl in card.lines],
                         [("近 30 天 0 次 · 表里没有投流记录", "")])

    def test_only_old_records(self):
        card = boost_card(one(surging(), the_line=boosted(OLD_ONLY)))
        self.assertEqual([cl.main for cl in card.lines],
                         ["近 30 天 0 次 · 最近一次 10-01 · 其中「没投上」0 次", "10-01 · 维护情况"])

    def test_no_boost_column(self):
        card = boost_card(one(surging(), the_line=boosted(NO_COLUMNS)))
        self.assertEqual([(cl.main, cl.small) for cl in card.lines],
                         [("表里没有投流列", "")])

    def test_unreadable_cells_alone_still_show(self):
        log = boosts.BoostLog(today=TODAY, unreadable=1)
        card = boost_card(one(surging(), the_line=boosted(log)))
        self.assertEqual([(cl.main, cl.small) for cl in card.lines],
                         [("近 30 天 0 次 · 表里没有投流记录", ""), ("", "另 1 格写了字但认不出日子")])

    def test_the_card_only_comes_with_rising_or_near_posts(self):
        self.assertEqual(titles(one(near(), the_line=boosted())), ["快到线的帖（近 3 天 1 篇新帖里 1 篇，离爆贴线不到 20 条）",
                                                                   "投流记录"])
        for project in (one(the_line=boosted()), one(row(comments=5), the_line=boosted()),
                        one(row(comments=5, missing=frozenset({F.surge_time})), the_line=boosted())):
            with self.subTest(mode=project.mode):
                self.assertEqual(rising.cards(project, NOW_MS), [])

    def test_no_card_when_unknown(self):
        self.assertNotIn("投流记录", titles(one(surging(), the_line=line(boosts=None))))

    def test_the_card_numbers_match_the_sentence(self):
        project = one(surging(), the_line=boosted())
        self.assertIn("12-05", NUM.findall(project.sentence))
        self.assertIn("最近一次 12-05", boost_card(project).lines[0].main)


class TestBoostJson(unittest.TestCase):
    def test_numbers_and_the_day_only(self):
        item = rising.project_json(one(surging(), the_line=boosted()), NOW_MS)
        self.assertEqual(item["boosts"], {"last_day": "12-05", "count_30d": 6, "not_placed_30d": 2, "unreadable": 2,
                                          "columns_missing": False})
        self.assertEqual(rising.project_json(one(the_line=boosted(NO_COLUMNS)), NOW_MS)["boosts"],
                         {"last_day": None, "count_30d": 0, "not_placed_30d": 0, "unreadable": 0,
                          "columns_missing": True})

    def test_no_table_text_in_the_json(self):
        text = json.dumps(rising.project_json(one(surging(), the_line=boosted()), NOW_MS)["boosts"], ensure_ascii=False)
        for raw in ("recB0", "聚光", "薯条", "没投上", "跑完了", "开投时间", "维护情况", TABLE_URL):
            self.assertNotIn(raw, text)


# ---------------------------------------------------------------- 句子的规矩

def every_project():
    lacking = frozenset({F.surge_time})
    gone = frozenset({DIRECTION})
    four = block4((A, 9, 2), (B, 2, 0), (C, 3, 0))
    return [
        one(surging(), the_line=line(error="x")), one(), one(the_line=line(overdue_rows=1)),
        one(surging(previous=55), by_direction=four), one(surging(previous=88), near(), by_direction=four),
        one(surging(dirs=(C,), previous=85), by_direction=four),
        one(surging(dirs=(A, B)), surging(comments=20), near(), near(comments=45), by_direction=four),
        one(surging(dirs=()), surging(comments=10)), one(surging(dirs=(), missing=gone), surging(comments=5)),
        one(surging(comments=None), row(comments=None)), one(surging(inferred=True, age_hours=60, line_age_hours=20)),
        one(surging(), by_direction=None), one(surging(dirs=(A, C)), by_direction=None),
        one(row(comments=1, missing=lacking)), one(near(missing=lacking), row(comments=2, missing=lacking)),
        one(near(), row(comments=3)), one(*[near(comments=31 + i) for i in range(7)]),
        one(row(comments=1), row(comments=None), the_line=line(overdue_rows=2)),
        # 投流记录那半句和那张卡（三种说法 × 有卡 / 没卡，没读全的不接）。
        one(surging(previous=55), near(), the_line=boosted()), one(the_line=boosted()),
        one(near(), the_line=boosted(EMPTY)), one(row(comments=5), the_line=boosted(NO_COLUMNS)),
        one(surging(), the_line=boosted(NO_COLUMNS)), one(the_line=boosted(OLD_ONLY)),
        one(surging(), the_line=boosted(error="x")),
    ]


# 不该出现的判断（页首那一句说「在起量」，块①只说「在冒头」）。
NOT_OURS = ("会爆", "该投", "要爆", "爆款", "潜力", "值得", "必须", "一定", "在起量", "起量了", "建议投")


class TestSentenceRules(unittest.TestCase):
    def test_every_mode_is_covered(self):
        self.assertEqual({p.mode for p in every_project()},
                         {rising.MODE_UNREAD, rising.MODE_NO_NEW, rising.MODE_RISING, rising.MODE_NO_SURGE_COLUMN,
                          rising.MODE_NEAR, rising.MODE_NONE})

    def test_every_number_in_the_sentence_is_on_a_card(self):
        for project in every_project():
            with self.subTest(sentence=project.sentence):
                tokens = NUM.findall(project.sentence)
                if not rising.cards(project, NOW_MS):
                    # 没有卡片的几种只说窗口和新帖篇数；投流记录那半句每次都接，卡片却跟着原来的条件出（不新加出卡的
                    # 条件），所以这几种多一个「最近一次」的日子——就是表里最近那一条的日子，别的数没有。
                    allowed = {str(rising.window_days()), str(project.new_count)}
                    if project.boosts is not None and project.boosts.last_day is not None:
                        allowed.add(boosts.mmdd(project.boosts.last_day))
                    self.assertLessEqual(set(tokens), allowed)
                    continue
                have = set(NUM.findall(card_text(project)))
                for token in tokens:
                    self.assertIn(token, have, card_text(project))

    def test_only_the_fixed_judgement_words(self):
        want = {rising.MODE_RISING: rising.WORD_RISING, rising.MODE_NO_SURGE_COLUMN: rising.WORD_RISING,
                rising.MODE_NEAR: rising.WORD_NEAR, rising.MODE_NONE: rising.WORD_NONE}
        self.assertEqual(rising.WORDS, ("在冒头", "快到线", "没有冒头"))
        for project in every_project():
            with self.subTest(sentence=project.sentence):
                if project.mode in want:
                    self.assertIn(want[project.mode], project.sentence)
                texts = (project.sentence, project.suggestion, card_text(project), *project.caveats)
                for text in texts:
                    for word in (*pc.CAUSAL, *NOT_OURS):
                        self.assertNotIn(word, text, text)

    def test_near_is_said_only_with_the_fixed_word(self):
        for project in every_project():
            if project.near:
                self.assertIn(rising.WORD_NEAR, project.sentence)
            if project.rising:
                self.assertIn(rising.WORD_RISING, project.sentence)

    def test_the_window_follows_new_post_hours(self):
        with mock.patch.object(strategy, "NEW_POST_HOURS", 48):
            self.assertEqual(rising.window_days(), 2)
            self.assertEqual(one().sentence, "近 2 天没有新帖。")
            project = one(surging(), near())
            self.assertTrue(project.sentence.startswith("近 2 天 1 篇在冒头："), project.sentence)
            self.assertEqual(titles(project)[0], "在冒头的帖（近 2 天 2 篇新帖里 1 篇）")
            self.assertEqual(one(row(comments=1)).sentence, "近 2 天 1 篇新帖，没有冒头的。")
        self.assertEqual(rising.window_days(), 3)


# ---------------------------------------------------------------- /api/strategy 的 rising

class TestJson(unittest.TestCase):
    def test_shape(self):
        top = surging(previous=55)
        result = rising.build(board_of([top, near(), row(comments=None)]), Settings(), block4((A, 9, 2)),
                              now_ms=NOW_MS)
        (item,) = rising.as_json(result)
        self.assertEqual(set(item), {"project", "table_id", "mode", "sentence", "rising_count", "near_count",
                                     "new_count", "high_exposure_count", "caveats", "posts", "boosts"})
        self.assertEqual(item["high_exposure_count"], 0)
        self.assertEqual((item["project"], item["table_id"], item["mode"]), (LABEL, TABLE, rising.MODE_RISING))
        self.assertEqual((item["rising_count"], item["near_count"], item["new_count"]), (1, 1, 3))
        self.assertEqual(item["sentence"], result.projects[0].sentence)
        self.assertEqual(item["caveats"], ["1 篇新帖还没有评论数"])
        (post,) = item["posts"]
        listed = strategy._new_row_json(top, NOW_MS)
        self.assertLessEqual(set(post), set(listed), "只给清单② JSON 里本来就有的键")
        self.assertEqual(post, {k: listed[k] for k in post})
        self.assertEqual((post["record_id"], post["comment_count"], post["delta"], post["age_days"]),
                         (top.record_id, 85, 30, 1))

    def test_every_project_is_one_entry(self):
        lines = [line("ZETA", "tblZ"), line(error="x")]
        items = rising.as_json(rising.build(board_of([], lines), Settings(), None, now_ms=NOW_MS))
        self.assertEqual([(i["project"], i["mode"], i["posts"]) for i in items],
                         [("ZETA", rising.MODE_NO_NEW, []), (LABEL, rising.MODE_UNREAD, [])])


# ---------------------------------------------------------------- 只 import strategy、directions、period_check、boosts、config

class TestPurity(unittest.TestCase):
    def imports(self):
        tree = ast.parse(pathlib.Path(rising.__file__).read_text(encoding="utf-8"))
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
        for banned in ("feishu", "transport", "panel", "panel_view", "providers", "search_daily", "trial",
                       "visibility", "manual_numbers", "panel_settings", "period_view", "summary", "runner",
                       "board", "directions_view", "rising_view", "requests", "request", "socket", "threading",
                       "time", "datetime"):
            self.assertNotIn(banned, names)

    def test_only_strategy_directions_period_check_boosts_and_config_from_the_package(self):
        _names, local, modules = self.imports()
        self.assertEqual(local, {"strategy", "directions", "period_check", "boosts", "config"})
        self.assertLessEqual(modules, {"__future__", "dataclasses", "typing"})

    def test_the_direction_column_flag_on_a_new_post(self):
        self.assertTrue(row().direction_known)
        self.assertFalse(row(missing={DIRECTION}).direction_known)


if __name__ == "__main__":
    unittest.main()
