"""策略面板块③「爆帖之后搜索动没动？」的纯函数（after_burst，2026-12 策略面板改版第 4 步 4b）。

全是编的数据：项目叫 DEMO / ZETA，表是 tblP2 / tblZ，方向值是「流量-话题甲」「产品-话题乙」「款式B」。时钟 NOW = 北京时间
2026-12-14（周一）15:00；本期（DEMO_phase2）执行期 12-01～12-20；搜索指数（编的数，不是哪个客户的）从 11-20 贴到 12-13。
帖子、表、搜索指数的写法借 tests/test_period_check.py、tests/test_directions.py 的。

钉的几件事：
* 分组：起量日相隔不超过 1 天的连着并（d、d+2 分开）；组名同月「12-03/04」、跨月「11-30/12-01」、三天及以上「～」；
* 起量后 3 天比前 7 天：三天都要有数，前 7 天至少 4 天有数（中位数，双数个取中间两个的平均）；分数精确、四舍五入显示；
  没填到 a+2 是 wait，填到了缺数是 gap；正负号照块①（真减号）；
* 排名：本期里到填到那天往前 2 天为止能算的每一天，一样高的并列取靠前的；不到 7 天不排；
* 投流记录：a−1～a+2 含头含尾，整张表都算；其中这组爆帖自己的按 record_id 对到帖（同一篇几行都算）；不知道的照块②说；
* 产品帖：发布日在 a～a+2；块④那一行是几组合起来、一篇只算一次；分不出产品帖的项目说一句；
* 每一道闸一句、逐字；句子里的每个数卡片上都有；不用因果词和那几个禁用说法；
* 爆帖数和块④那一句里的爆一样（同一份 directions.hot_posts）；块④产品方向那张卡的那一行只在块③算得出时有。
"""

import ast
import itertools
import pathlib
import re
import unittest
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from types import SimpleNamespace

from xhsearch import after_burst as ab
from xhsearch import boosts, directions as d, period_check as pc, rising, summary
from xhsearch.config import Settings

from tests import test_period_check as pcs

NOW = pcs.ms(2026, 12, 14, 15)              # 北京时间周一 15:00
TODAY = date(2026, 12, 14)
NUM = re.compile(r"[0-9]{2}-[0-9]{2}|[0-9]+")
A = "流量-话题甲"
B = "产品-话题乙"
STYLE = "款式B"
HOT = "爆贴"
P2 = ("2026-12-01", "2026-12-20")
FORBIDDEN = (*pc.CAUSAL, "能拉搜索", "曝光为主", "会爆", "该投")

_ids = itertools.count(1)


def day(month, dd):
    return date(2026, month, dd)


def post(published: date, *dirs, hot=False, surge=None, rid=None, key=None):
    """一篇帖：surge = (日子, 几点) 或日子（北京时间 15:00）；不给 = 表里没有起量时间。"""
    n = next(_ids)
    surge_ms = None
    if surge is not None:
        when, hour = surge if isinstance(surge, tuple) else (surge, 15)
        surge_ms = pcs.ms(when.year, when.month, when.day, hour)
    return summary.ReportRow(
        record_id=rid or f"recB{n}", post_key=key or f"xhs:b{n}", last_checked_ms=NOW - 3_600_000,
        successfully_checked=True, negative_found=False, negative_digest_count=None,
        negative_count_lower_bound=False, tags=[HOT] if hot else [], refresh_status="正常", platform="xhs",
        publish_ms=pcs.ms(published.year, published.month, published.day, 12), directions=tuple(dirs),
        surge_ms=surge_ms)


def log(*records, missing=False):
    return boosts.BoostLog(today=TODAY, records=tuple(sorted(records, key=lambda r: (r.day, r.record_id))),
                           columns_missing=missing)


def boost(rid, when):
    return boosts.Record(record_id=rid, day=when, source=boosts.START)


def values(**changes):
    """11-20～12-13 每天 100（DEMO 的品牌词合计），changes 里 m12_03=130 这样改某一天；值是 None 的那天不贴。"""
    out = {}
    current = day(11, 20)
    while current <= day(12, 13):
        out[current] = 100
        current += timedelta(days=1)
    for name, value in changes.items():
        month, dd = (int(x) for x in name[1:].split("_"))
        out[day(month, dd)] = value
    return out


def index_rows(daily: dict, code="DEMO"):
    return [pcs.row(when.isoformat(), str(raw), code=code) for when, raw in daily.items() if raw is not None]


def table(posts=(), label="DEMO_phase2", table_id="tblP2", **flags):
    flags.setdefault("boosts", log())
    return pcs.table(label, table_id, posts, **flags)


def scene(*tables, daily=None, periods=None, by_direction=True):
    """一个面板：tables 都在项目条上；daily 是 DEMO 的搜索指数（不给 = values()）。块②、块④照面板那样先算好，再给块③。"""
    ov = summary.Overview(projects=list(tables))
    strip = [SimpleNamespace(table_id=t.table_id, label=t.label) for t in tables]
    periods = periods if periods is not None else {"tblP2": P2}
    this = pc.build(ov, Settings(), strip, pcs.snapshot(index_rows(values() if daily is None else daily), periods),
                    now_ms=NOW)
    found = d.build(ov, Settings(), strip, this.periods, now_ms=NOW) if by_direction else None
    return ab.build(this, found, ov, Settings()), found


def one(posts=(), **kw):
    daily = kw.pop("daily", None)
    result, found = scene(table(posts, **kw), daily=daily)
    (project,) = result.projects
    return project, (found.projects[0] if found is not None else None)


def golden_posts():
    """6 篇爆帖（流量-话题甲）：起量 12-03、12-04（一组），12-07，12-11、12-12（一组），1 篇没有起量时间；
    产品帖 12-03、12-05、12-08、12-12 各一篇；另两篇没爆的流量帖。"""
    return [post(day(12, 2), A, hot=True, surge=day(12, 3), rid="recH1", key="xhs:h1"),
            post(day(12, 3), A, hot=True, surge=day(12, 4), rid="recH2", key="xhs:h2"),
            post(day(12, 5), A, hot=True, surge=day(12, 7), rid="recH3", key="xhs:h3"),
            post(day(12, 9), A, hot=True, surge=day(12, 11), rid="recH4", key="xhs:h4"),
            post(day(12, 10), A, hot=True, surge=day(12, 12), rid="recH5", key="xhs:h5"),
            post(day(12, 10), A, hot=True, rid="recH6", key="xhs:h6"),
            post(day(12, 3), B), post(day(12, 5), B), post(day(12, 8), B), post(day(12, 12), B),
            post(day(12, 4), A), post(day(12, 6), A)]


# 12-03～05 涨到 130/128/126，12-07～09 掉到 78，12-11～13 到 176：三组 +28、−22、+76。
GOLDEN = dict(m12_3=130, m12_4=128, m12_5=126, m12_7=78, m12_8=78, m12_9=78, m12_11=176, m12_12=176, m12_13=176)
GOLDEN_SENTENCE = ("第二期 6 篇爆帖按起量日分 3 组，起量后 3 天比前 7 天：12-03/04 组 +28，12-07 组 −22，"
                   "12-11/12 组 +76。3 组前后表里都没有投流记录。另 1 篇表里没有起量时间，没分组。数在这，拉没拉动，策略判。")


def golden(**kw):
    return one(golden_posts(), daily=values(**GOLDEN), **kw)


def card_text(project) -> str:
    return " ".join(f"{card.title} {cl.main} {cl.small}" for card in ab.cards(project) for cl in card.lines)


def lines_of(project, title):
    return [(cl.main, cl.small) for card in ab.cards(project) if card.title == title for cl in card.lines]


def series_of(daily: dict):
    return pc.sheet(index_rows(daily), ["DEMO"], date(2027, 6, 1)).series[0]


def every_project():
    """每一种都来一个（给扫字用）。"""
    out = [golden()[0], one([])[0], one([post(day(12, 2), A, hot=True)])[0],
           one([post(day(12, 2), A, hot=True, surge=day(12, 3))], columns=frozenset({"链接"}))[0],
           one([post(day(12, 2), A, hot=True, surge=day(12, 3))], error="x")[0],
           one([post(day(12, 9), A, hot=True, surge=day(12, 12))])[0],
           one([post(day(12, 2), A, hot=True, surge=day(12, 3))], boosts=None)[0],
           one([post(day(12, 2), A, hot=True, surge=day(12, 3))], boosts=log(missing=True))[0],
           one([post(day(12, 2), A, hot=True, surge=day(12, 3))], boosts=log(boost("recX", day(12, 3))))[0],
           one([post(day(12, 2), STYLE, hot=True, surge=day(12, 3))])[0]]
    return out


# ---------------------------------------------------------------- 分组

class TestGrouping(unittest.TestCase):
    def test_chain_merge(self):
        self.assertEqual(ab.group_days([day(11, 21), day(11, 19), day(11, 20), day(11, 20)]),
                         [(day(11, 19), day(11, 20), day(11, 21))], "连着的一天一天并进来，重复的只算一次")
        self.assertEqual(ab.group_days([day(11, 19), day(11, 21)]), [(day(11, 19),), (day(11, 21),)], "隔 2 天分开")
        self.assertEqual(ab.group_days([day(11, 19), day(11, 20), day(11, 22), day(11, 23), day(11, 27)]),
                         [(day(11, 19), day(11, 20)), (day(11, 22), day(11, 23)), (day(11, 27),)])
        self.assertEqual(ab.group_days([]), [])

    def test_labels(self):
        self.assertEqual(ab.group_label((day(11, 19),)), "11-19")
        self.assertEqual(ab.group_label((day(11, 19), day(11, 20))), "11-19/20")
        self.assertEqual(ab.group_label((day(11, 30), day(12, 1))), "11-30/12-01")
        self.assertEqual(ab.group_label((day(11, 19), day(11, 20), day(11, 21))), "11-19～11-21")
        self.assertEqual(ab.group_label((day(11, 30), day(12, 1), day(12, 2))), "11-30～12-02")

    def test_surge_day_is_the_beijing_day(self):
        """北京时间 12-03 23:30 是 12-03；UTC 12-03 16:30 已经是北京 12-04。"""
        late = post(day(12, 2), A, hot=True, surge=(day(12, 3), 23))
        utc = post(day(12, 2), A, hot=True)
        utc.surge_ms = int(datetime(2026, 12, 3, 16, 30, tzinfo=timezone.utc).timestamp() * 1000)
        project, _ = one([late, utc])
        (group,) = project.groups
        self.assertEqual(group.days, (day(12, 3), day(12, 4)))

    def test_the_earliest_row_of_a_post_is_its_surge(self):
        """同一篇两行：起量时间取早的那一行（board.Post.surge_ms）。"""
        first = post(day(12, 2), A, hot=True, surge=day(12, 5), key="xhs:same")
        second = post(day(12, 2), A, hot=True, surge=day(12, 3), key="xhs:same")
        project, _ = one([first, second])
        self.assertEqual(project.bursts, 1)
        self.assertEqual([g.days for g in project.groups], [(day(12, 3),)])


# ---------------------------------------------------------------- 起量后 3 天比前 7 天

class TestLift(unittest.TestCase):
    def test_exact_values(self):
        daily = values(m12_3=130, m12_4=128, m12_5=129)
        daily.update({day(11, 26): 90, day(11, 27): 110, day(11, 28): 95, day(11, 29): 105, day(11, 30): 120,
                      day(12, 1): 80, day(12, 2): 100})
        lf = ab.lift(series_of(daily), day(12, 3))
        self.assertEqual((lf.after_mean, lf.before_median, lf.value, lf.shown), (129, 100, 29, 29))
        self.assertIsNone(lf.why)

    def test_median_of_an_even_count(self):
        """前 7 天有一天「-」：6 个数取中间两个的平均（100、105 → 102.5）。"""
        daily = values(m12_3=130, m12_4=130, m12_5=131)
        daily.update({day(11, 26): 90, day(11, 27): 110, day(11, 28): 95, day(11, 29): 105, day(11, 30): "-",
                      day(12, 1): 120, day(12, 2): 100})
        lf = ab.lift(series_of(daily), day(12, 3))
        self.assertEqual(lf.before_median, Fraction(205, 2))
        self.assertEqual(lf.after_mean, Fraction(391, 3))
        self.assertEqual(lf.value, Fraction(167, 6))
        self.assertEqual(lf.shown, 28)
        self.assertEqual(ab.median([3, 1, 2]), 2)
        self.assertEqual(ab.median([4, 1, 2, 3]), Fraction(5, 2))

    def test_half_up_and_the_real_minus(self):
        """前 7 天 11-26 是「-」，剩下 100、100、100、101、101、101，中位数 100.5。"""
        before = dict(m11_26="-", m12_2=101, m12_1=101, m11_30=101)
        up = ab.lift(series_of(values(m12_3=100, m12_4=101, m12_5=102, **before)), day(12, 3))
        self.assertEqual((up.value, up.shown), (Fraction(1, 2), 1))
        self.assertEqual(rising.signed(up.shown), "+1")
        down = ab.lift(series_of(values(m12_3=100, m12_4=99, m12_5=98, **before)), day(12, 3))
        self.assertEqual((down.value, down.shown), (Fraction(-3, 2), -2), "−1.5 四舍五入是 −2")
        self.assertEqual(rising.signed(down.shown), "−2")
        flat = ab.lift(series_of(values()), day(12, 3))
        self.assertEqual(rising.signed(flat.shown), "+0")

    def test_an_after_day_censored_is_a_gap(self):
        for raw in ("-", "<100", None):
            with self.subTest(raw=raw):
                lf = ab.lift(series_of(values(m12_4=raw)), day(12, 3))
                self.assertEqual((lf.value, lf.why, lf.missing), (None, ab.GAP, (day(12, 4),)))

    def test_only_three_numeric_days_before_is_a_gap(self):
        daily = values(m11_26="-", m11_27="<100", m11_28=None, m11_30="-")
        lf = ab.lift(series_of(daily), day(12, 3))
        self.assertEqual(lf.why, ab.GAP)
        self.assertEqual(lf.missing, (day(11, 26), day(11, 27), day(11, 28), day(11, 30)))
        enough = ab.lift(series_of(values(m11_26="-", m11_27="<100", m11_28=None)), day(12, 3))
        self.assertEqual(enough.value, 0, "4 天有数就够")

    def test_not_filled_to_a_plus_2_is_wait(self):
        lf = ab.lift(series_of(values()), day(12, 12))
        self.assertEqual((lf.value, lf.why, lf.need, lf.filled_to), (None, ab.WAIT, day(12, 14), day(12, 13)))
        self.assertIsNotNone(ab.lift(series_of(values()), day(12, 11)).value, "填到 a+2 那天就能算")

    def test_wait_and_gap_texts(self):
        project, _ = one([post(day(12, 9), A, hot=True, surge=day(12, 12))])
        (group,) = project.groups
        self.assertEqual(ab.wait_text(group), "搜索指数填到 12-13，要填到 12-14 才有")
        gap, _ = one([post(day(12, 2), A, hot=True, surge=day(12, 3))],
                     daily=values(m11_26="-", m11_27="-", m11_28="-", m11_29="-"))
        self.assertEqual(ab.wait_text(gap.groups[0]), "缺 4 天的数（11-26、11-27、11-28 等）")
        three, _ = one([post(day(12, 2), A, hot=True, surge=day(12, 3))], daily=values(m12_4="-"))
        self.assertEqual(ab.wait_text(three.groups[0]), "缺 1 天的数（12-04）")


# ---------------------------------------------------------------- 排名

class TestRank(unittest.TestCase):
    def test_golden_ranks(self):
        project, _ = golden()
        self.assertEqual([(g.lift.shown, g.rank, g.ranked_days) for g in project.groups],
                         [(28, 3, 11), (-22, 11, 11), (76, 1, 11)])
        lines = lines_of(project, ab.CARD_INDEX)
        self.assertEqual(lines[1], ("12-03/04：起量后 3 天均 128，前 7 天中位 100，+28", "第二期能算的 11 天里第 3 高"))
        self.assertEqual(lines[2], ("12-07：起量后 3 天均 78，前 7 天中位 100，−22", "第二期能算的 11 天里第 11 高"))

    def test_ties_share_the_better_rank(self):
        values_ = [Fraction(5), Fraction(3), Fraction(3), Fraction(1)]
        self.assertEqual([ab.rank_of(v, values_) for v in values_], [1, 2, 2, 4])

    def test_only_days_up_to_filled_minus_two(self):
        series = series_of(values())
        self.assertEqual(len(ab.ranked(series, day(12, 1), day(12, 20))), 11, "12-01～12-11")
        self.assertEqual(len(ab.ranked(series, day(12, 1), day(12, 5))), 5, "执行期先到头")
        self.assertEqual(len(ab.ranked(series, None, None)), 18, "11-24（前 7 天里 11-20～11-23 四天有数）起到 12-11")

    def test_fewer_than_seven_days_no_rank(self):
        """搜索指数 12-02 才开始贴：12-06（前 7 天里 12-02～12-05 四天有数）到 12-11 能算，6 天。"""
        project, _ = one([post(day(12, 7), A, hot=True, surge=day(12, 8))],
                         daily={k: v for k, v in values().items() if k >= day(12, 2)})
        (group,) = project.groups
        self.assertEqual((group.rank, group.ranked_days), (None, 6))
        self.assertEqual(lines_of(project, ab.CARD_INDEX)[1][1], "第二期能算的天数不到 7 天，不排")

    def test_surge_after_the_period_is_not_ranked(self):
        """本期（12-01～12-07）发的帖 12-09 才起量：lift 照算，但 12-09 不在本期能排的 7 天里，不排第几
        （不然 12-09～12-11 比本期哪天都低时会写成「7 天里第 8 高」）。"""
        result, _ = scene(table([post(day(12, 6), A, hot=True, surge=day(12, 9))]),
                          daily=values(m12_09=50, m12_10=50, m12_11=50),
                          periods={"tblP2": ("2026-12-01", "2026-12-07")})
        (project,) = result.projects
        (group,) = project.groups
        self.assertIsNotNone(group.lift.value)
        self.assertTrue(group.outside)
        self.assertEqual((group.rank, group.ranked_days), (None, None))
        self.assertEqual(lines_of(project, ab.CARD_INDEX)[1][1], "起量日不在第二期能算的日子里，不排")
        (entry,) = ab.as_json(result)
        self.assertEqual((entry["groups"][0]["rank"], entry["groups"][0]["ranked_days"]), (None, None))

    def test_ranked_by_day_matches_ranked(self):
        series = series_of(values(m12_05=140))
        by_day = ab.ranked_by_day(series, day(12, 1), day(12, 20))
        self.assertEqual(list(by_day.values()), ab.ranked(series, day(12, 1), day(12, 20)))
        self.assertEqual(min(by_day), day(12, 1))
        self.assertEqual(max(by_day), day(12, 11))


# ---------------------------------------------------------------- 投流记录

class TestBoosts(unittest.TestCase):
    def test_window_edges(self):
        records = [boost("recO1", day(12, 4)), boost("recO2", day(12, 5)), boost("recO3", day(12, 8)),
                   boost("recO4", day(12, 9))]
        project, _ = one([post(day(12, 5), A, hot=True, surge=day(12, 6))], boosts=log(*records))
        (group,) = project.groups
        self.assertEqual((group.boosts, group.own_boosts), (2, 0), "a−1、a+2 算，a−2、a+3 不算")
        self.assertEqual(group.label, ab.LABEL_MIXED)

    def test_own_count_matches_every_row_of_the_post(self):
        hot = post(day(12, 2), A, hot=True, surge=day(12, 3), rid="recH1", key="xhs:h1")
        again = post(day(12, 2), A, hot=True, rid="recH1b", key="xhs:h1")       # 同一篇的第二行
        other = post(day(12, 2), A, rid="recN1", key="xhs:n1")
        project, _ = one([hot, again, other], boosts=log(boost("recH1", day(12, 2)), boost("recH1b", day(12, 3)),
                                                         boost("recN1", day(12, 4))))
        (group,) = project.groups
        self.assertEqual((group.boosts, group.own_boosts), (3, 2))
        self.assertEqual(lines_of(project, ab.CARD_BOOSTS), [("12-03：3 次，其中这组爆帖自己的 2 次", "")])
        self.assertIn("12-03 组分不开（前后有 3 次投流记录）", project.sentence)
        self.assertNotIn("前后表里都没有投流记录", project.sentence)

    def test_a_record_on_an_unmonitored_row_still_matches(self):
        hot = post(day(12, 2), A, hot=True, surge=day(12, 3), rid="recH1", key="xhs:h1")
        loose = post(day(12, 2), A, rid="recU1", key="xhs:h1")
        loose.adhoc = True
        project, _ = one([hot], unmonitored_rows=[loose], boosts=log(boost("recU1", day(12, 3))))
        self.assertEqual(project.groups[0].own_boosts, 1)

    def test_unknown_state(self):
        hot = [post(day(12, 2), A, hot=True, surge=day(12, 3))]
        for kw, text in (({"boosts": None}, "投流记录待核实"), ({"boosts": log(missing=True)}, "表里没有投流列")):
            with self.subTest(text=text):
                project, _ = one(hot, **kw)
                (group,) = project.groups
                self.assertEqual((group.boosts, group.own_boosts, group.label), (None, None, None))
                self.assertEqual(lines_of(project, ab.CARD_BOOSTS), [(text, "")])
                self.assertIn(text + "。", project.sentence)
                self.assertNotIn("分不开", project.sentence)
        self.assertEqual((pc.BOOST_UNKNOWN, pc.BOOST_NO_COLUMNS), ("投流记录待核实", "表里没有投流列"),
                         "和块②那张卡同一个说法")

    def test_a_failed_table_read_is_unknown(self):
        project, _ = one([post(day(12, 2), A, hot=True, surge=day(12, 3))], boosts=log(boost("r", day(12, 3))))
        self.assertEqual(project.boost_state, ab.BOOSTS_KNOWN)
        self.assertEqual(ab._boost_log(SimpleNamespace(boosts=log(), error="x")), (None, ab.BOOSTS_UNKNOWN))

    def test_wait_beats_mixed(self):
        project, _ = one([post(day(12, 9), A, hot=True, surge=day(12, 12))], boosts=log(boost("r", day(12, 12))))
        (group,) = project.groups
        self.assertEqual((group.boosts, group.label), (1, ab.LABEL_WAIT))
        self.assertIn("12-12 组等数", project.sentence)
        self.assertTrue(project.sentence.endswith("等搜索指数填上再看。"))


# ---------------------------------------------------------------- 产品帖

class TestProducts(unittest.TestCase):
    def test_window_edges(self):
        posts = [post(day(12, 4), A, hot=True, surge=day(12, 6)),
                 post(day(12, 5), B), post(day(12, 6), B), post(day(12, 8), B), post(day(12, 9), B)]
        project, dproject = one(posts)
        (group,) = project.groups
        self.assertEqual(group.products, 2, "a、a+2 算，a−1、a+3 不算")
        self.assertEqual(project.products_union, 2)
        self.assertEqual(lines_of(project, ab.CARD_PRODUCTS), [("12-06：2 篇", "")])

    def test_union_across_overlapping_windows(self):
        """12-03 组（12-03～05）和 12-05 组（12-05～07）都含 12-05：那一篇两组各算一次，合起来只算一次。"""
        posts = [post(day(12, 2), A, hot=True, surge=day(12, 3)), post(day(12, 4), A, hot=True, surge=day(12, 5)),
                 post(day(12, 3), B), post(day(12, 5), B), post(day(12, 7), B)]
        project, _ = one(posts)
        self.assertEqual([g.products for g in project.groups], [2, 2])
        self.assertEqual(project.products_union, 3)
        self.assertEqual(ab.products_by_table(SimpleNamespace(projects=[project])), {"tblP2": 3})

    def test_unknown_kinds(self):
        project, dproject = one([post(day(12, 2), STYLE, hot=True, surge=day(12, 3)), post(day(12, 3), STYLE)])
        self.assertEqual(dproject.mode, d.MODE_PLAIN)
        self.assertEqual((project.products_union, project.groups[0].products), (None, None))
        self.assertEqual(lines_of(project, ab.CARD_PRODUCTS), [("这个项目分不出产品帖", "")])
        self.assertEqual(ab.products_by_table(SimpleNamespace(projects=[project])), {})


# ---------------------------------------------------------------- 句子

class TestSentence(unittest.TestCase):
    def test_main_form(self):
        project, _ = golden()
        self.assertEqual(project.mode, ab.MODE_GROUPED)
        self.assertEqual(project.sentence, GOLDEN_SENTENCE)
        self.assertEqual((project.bursts, project.no_surge, project.products_union), (6, 1, 4))
        self.assertEqual([g.products for g in project.groups], [2, 1, 1])

    def test_no_index_at_all(self):
        result, _ = scene(table([post(day(12, 2), A, hot=True, surge=day(12, 3))]), daily={})
        self.assertEqual((result.no_index, result.projects), (True, []))
        self.assertEqual(ab.build(None, None, None).no_index, True)
        self.assertEqual(ab.NO_INDEX, "上面「这一期做出来没有」那一块有了搜索指数，这里才有数。")

    def test_a_project_without_an_index_line_is_left_out(self):
        zeta = table([post(day(12, 2), A, hot=True, surge=day(12, 3))], label="ZETA", table_id="tblZ")
        result, _ = scene(table(golden_posts()), zeta, daily=values(**GOLDEN))
        self.assertEqual([p.table_id for p in result.projects], ["tblP2"], "块②那条没贴搜索指数的不摆")

    def test_posts_not_read(self):
        for kw in ({"error": "读记录失败"}, {"report_tags_available": False}):
            with self.subTest(kw=kw):
                project, _ = one([post(day(12, 2), A, hot=True, surge=day(12, 3))], **kw)
                self.assertEqual((project.mode, project.sentence, project.bursts),
                                 (ab.MODE_UNREAD, "帖子没读全，这一块先不算。", None))
        result, _ = scene(table([post(day(12, 2), A, hot=True, surge=day(12, 3))]), by_direction=False)
        self.assertEqual(result.projects[0].sentence, "帖子没读全，这一块先不算。", "块④没算出来")

    def test_no_bursts(self):
        project, _ = one([post(day(12, 2), A), post(day(12, 3), B, hot=True, surge=day(12, 4))])
        self.assertEqual((project.mode, project.sentence), (ab.MODE_NO_BURSTS, "第二期还没有爆帖。"),
                         "产品帖爆了不算（块④也不按爆算）")
        self.assertEqual(ab.cards(project), [])

    def test_all_bursts_lack_a_surge_time(self):
        project, _ = one([post(day(12, 2), A, hot=True), post(day(12, 3), A, hot=True)])
        self.assertEqual(project.sentence, "第二期 2 篇爆帖，表里都没有起量时间，分不了组。")
        self.assertEqual(ab.cards(project), [])

    def test_no_surge_column(self):
        project, _ = one([post(day(12, 2), A, hot=True)], columns=frozenset({"链接", "流量状态", "方向"}))
        self.assertEqual((project.mode, project.sentence),
                         (ab.MODE_NO_SURGE_COLUMN, "第二期 1 篇爆帖，表里没有「起量时间」这一列，分不了组。"))

    def test_every_group_waiting(self):
        project, _ = one([post(day(12, 9), A, hot=True, surge=day(12, 12))])
        self.assertEqual(project.sentence, "第二期 1 篇爆帖按起量日分 1 组，起量后 3 天比前 7 天：12-12 组等数。"
                                           "1 组前后表里都没有投流记录。等搜索指数填上再看。")

    def test_period_name_without_phase(self):
        project, _ = one([post(day(12, 2), A)], label="DEMO", table_id="tblP2")
        self.assertEqual(project.sentence, "本期还没有爆帖。")

    def test_no_forbidden_words(self):
        for project in every_project():
            with self.subTest(sentence=project.sentence):
                text = project.sentence + " " + card_text(project) + ab.SUGGESTION
                for word in FORBIDDEN:
                    self.assertNotIn(word, text, word)
                self.assertNotIn("拉动", text.replace("拉没拉动", ""), "「拉没拉动」是唯一的写法")

    def test_every_number_in_the_sentence_is_on_a_card(self):
        checked = 0
        for project in every_project():
            if not project.groups:
                continue
            with self.subTest(sentence=project.sentence):
                have = set(NUM.findall(card_text(project)))
                for token in NUM.findall(project.sentence):
                    self.assertIn(token, have, token)
                checked += 1
        self.assertGreaterEqual(checked, 5)


# ---------------------------------------------------------------- 和块④对得上

class TestAgreesWithBlockFour(unittest.TestCase):
    def test_same_number_of_bursts(self):
        cases = (golden_posts(),
                 [post(day(12, 2), STYLE, hot=True, surge=day(12, 3)), post(day(12, 3), hot=True, surge=day(12, 4))],
                 [post(day(12, 2), hot=True, surge=day(12, 3)), post(day(12, 4), hot=True)])
        for posts in cases:
            project, dproject = one(posts)
            with self.subTest(mode=dproject.mode):
                counted = {d.MODE_BY_KIND: dproject.traffic_hot, d.MODE_PLAIN: dproject.hot_with_direction}
                want = counted.get(dproject.mode, sum(d.is_hot(p) for p in dproject.items))
                self.assertEqual(project.bursts, want)
                self.assertEqual(len(d.hot_posts(dproject)), want)
                if dproject.mode in d.COUNTED:
                    self.assertIn(f" {want} 爆", dproject.sentence)

    def test_the_product_card_line(self):
        project, dproject = golden()
        lines = [cl.main for card in d.cards(dproject, ab.products_by_table(SimpleNamespace(projects=[project]))
                                             .get("tblP2")) if card.title == d.CARD_PRODUCT for cl in card.lines]
        self.assertEqual(lines[:2], ["产品 4 篇", "发在爆帖起量后 2 天内的 4 篇（和「爆帖之后搜索动没动」同一批）"])
        without = [cl.main for card in d.cards(dproject) for cl in card.lines]
        self.assertFalse(any("起量后" in text for text in without), "块③算不出来不写，也不写 0")
        self.assertEqual(d.AFTER_BURST.format(k=1), f"发在爆帖起量后 {ab.AFTER_DAYS - 1} 天内的 1 篇（和「爆帖之后搜索动没动」同一批）")

    def test_no_line_when_block_three_cannot_count(self):
        for posts, kw in (([post(day(12, 2), A, hot=True), post(day(12, 3), B)], {}),
                          ([post(day(12, 2), A, hot=True, surge=day(12, 3)), post(day(12, 3), B)], {"error": "x"})):
            project, _ = one(posts, **kw)
            self.assertEqual(ab.products_by_table(SimpleNamespace(projects=[project])), {})


# ---------------------------------------------------------------- /api/strategy 的 after_burst

class TestJson(unittest.TestCase):
    KEYS = {"table_id", "label", "mode", "bursts", "no_surge", "groups", "products_union"}
    GROUP_KEYS = {"days", "anchor", "lift", "after_mean", "before_median", "rank", "ranked_days", "label", "why",
                  "boosts", "own_boosts", "products"}

    def test_keys_and_values(self):
        project, _ = golden(boosts=log(boost("recH3", day(12, 6))))
        (item,) = ab.as_json(SimpleNamespace(projects=[project]))
        self.assertEqual(set(item), self.KEYS)
        self.assertEqual((item["table_id"], item["label"], item["mode"], item["bursts"], item["no_surge"],
                          item["products_union"]), ("tblP2", "DEMO_phase2", "grouped", 6, 1, 4))
        first, second, third = item["groups"]
        for group in item["groups"]:
            self.assertEqual(set(group), self.GROUP_KEYS)
        self.assertEqual(first, {"days": ["2026-12-03", "2026-12-04"], "anchor": "2026-12-03", "lift": 28,
                                 "after_mean": "128.0000", "before_median": "100.0000", "rank": 3, "ranked_days": 11,
                                 "label": None, "why": None, "boosts": 0, "own_boosts": 0, "products": 2})
        self.assertEqual((second["lift"], second["label"], second["boosts"], second["own_boosts"]),
                         (-22, "分不开", 1, 1))
        self.assertEqual(third["rank"], 1)

    def test_waiting_group(self):
        project, _ = one([post(day(12, 9), A, hot=True, surge=day(12, 12))])
        (group,) = ab.as_json(SimpleNamespace(projects=[project]))[0]["groups"]
        self.assertEqual((group["lift"], group["after_mean"], group["rank"], group["ranked_days"], group["label"],
                          group["why"]), (None, None, None, None, "等数", "wait"))

    def test_no_ids_no_text(self):
        project, _ = golden(boosts=log(boost("recH3", day(12, 6))))
        text = repr(ab.as_json(SimpleNamespace(projects=[project])))
        for bad in ("rec", "xhs:", "http", A, B):
            self.assertNotIn(bad, text)
        self.assertEqual(ab.as_json(None), [])


# ---------------------------------------------------------------- 监控面板：起量后补贴哪几天的指数（飞轮更新第 9 步）

def scene_rows(rows, *tables, periods=None):
    """和 scene 一样，只是搜索指数表的行自己给（同一天写两行这种）。"""
    ov = summary.Overview(projects=list(tables))
    strip = [SimpleNamespace(table_id=t.table_id, label=t.label) for t in tables]
    this = pc.build(ov, Settings(), strip, pcs.snapshot(rows, periods if periods is not None else {"tblP2": P2}),
                    now_ms=NOW)
    found = d.build(ov, Settings(), strip, this.periods, now_ms=NOW)
    return ab.build(this, found, ov, Settings())


def burst(surge, n=0):
    return post(day(12, 2), A, hot=True, surge=surge, rid=f"recU{n}", key=f"xhs:u{n}")


class TestUnpasted(unittest.TestCase):
    def test_nothing_pasted_is_all_three_days(self):
        project, _ = one([burst(day(12, 3))], daily=values(m12_3=None, m12_4=None, m12_5=None))
        (group,) = project.groups
        self.assertEqual(group.unpasted, (day(12, 3), day(12, 4), day(12, 5)))
        project, _ = one([burst(day(12, 15))])
        self.assertEqual(project.groups[0].unpasted, (day(12, 15), day(12, 16), day(12, 17)),
                         "起量在填到那天以后：三天都还没贴")

    def test_partly_pasted(self):
        project, _ = one([burst(day(12, 12))])
        self.assertEqual(project.groups[0].unpasted, (day(12, 14),), "填到 12-13：只差 12-14")
        project, _ = one([burst(day(12, 3))], daily=values(m12_4=None))
        self.assertEqual(project.groups[0].unpasted, (day(12, 4),))

    def test_all_pasted_is_empty(self):
        project, _ = golden()
        self.assertEqual([g.unpasted for g in project.groups], [(), (), ()])
        self.assertEqual(ab.paste_due(SimpleNamespace(projects=[project]), TODAY), [])

    def test_a_dash_or_below_threshold_counts_as_pasted(self):
        project, _ = one([burst(day(12, 3))], daily=values(m12_3="-", m12_4="<100"))
        (group,) = project.groups
        self.assertEqual(group.unpasted, (), "「-」「<100」照原样贴了就算贴了")
        self.assertEqual(group.lift.why, ab.GAP, "块③那边照旧算缺数（等数）")

    def test_a_day_with_conflicting_rows_counts_as_not_pasted(self):
        rows = index_rows(values()) + [pcs.row("2026-12-04", "150")]
        result = scene_rows(rows, table([burst(day(12, 3))]))
        (group,) = result.projects[0].groups
        self.assertEqual(group.unpasted, (day(12, 4),), "同一天两行对不上：块②没算那一天，算没贴")
        same = scene_rows(index_rows(values()) + [pcs.row("2026-12-04", "100")], table([burst(day(12, 3))]))
        self.assertEqual(same.projects[0].groups[0].unpasted, (), "两行一样的照常算贴了")


class TestPasteDue(unittest.TestCase):
    def test_one_entry_per_group_with_a_to_a_plus_two_and_due_a_plus_three(self):
        project, _ = one([burst(day(12, 3), 1), burst(day(12, 4), 2), burst(day(12, 12), 3)],
                         daily=values(m12_5=None))
        self.assertEqual(ab.paste_due(SimpleNamespace(projects=[project]), TODAY),
                         [("DEMO", day(12, 3), day(12, 5), day(12, 6)),
                          ("DEMO", day(12, 12), day(12, 14), day(12, 15))])

    def test_several_tables_of_one_code_once_sorted_by_code_then_day(self):
        rows = index_rows(values(m12_12=None)) + index_rows(values(m12_4=None), code="ZETA")
        result = scene_rows(rows,
                            table([burst(day(12, 11), 1)], label="DEMO_phase1", table_id="tblP1"),
                            table([burst(day(12, 11), 2), burst(day(12, 7), 3)]),
                            table([burst(day(12, 3), 4)], label="ZETA_phase1", table_id="tblZ"),
                            periods={"tblP1": P2, "tblP2": P2, "tblZ": P2})
        self.assertEqual(ab.paste_due(result, TODAY),
                         [("DEMO", day(12, 11), day(12, 13), day(12, 14)),
                          ("ZETA", day(12, 3), day(12, 5), day(12, 6))])

    def test_fourteen_days_after_due_it_stops(self):
        project, _ = one([burst(day(12, 3))], daily=values(m12_3=None))
        result = SimpleNamespace(projects=[project])
        due = day(12, 6)
        self.assertEqual(len(ab.paste_due(result, due + timedelta(days=13))), 1)
        self.assertEqual(ab.paste_due(result, due + timedelta(days=14)), [], "正好 14 天也不再提")
        self.assertEqual(len(ab.paste_due(result, day(12, 1))), 1, "还没到该补的那天也先说")
        self.assertEqual(ab.PASTE_STALE_DAYS, 14)

    def test_nothing_to_say(self):
        self.assertEqual(ab.paste_due(None, TODAY), [])
        self.assertEqual(ab.paste_due(ab.Result(no_index=True), TODAY), [])
        for project in every_project():
            with self.subTest(mode=project.mode):
                found = ab.paste_due(SimpleNamespace(projects=[project]), TODAY)
                self.assertEqual(bool(found), any(g.unpasted for g in project.groups))


# ---------------------------------------------------------------- 只 import config、directions、period_check、rising

class TestPurity(unittest.TestCase):
    def imports(self):
        tree = ast.parse(pathlib.Path(ab.__file__).read_text(encoding="utf-8"))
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
                       "boosts", "strategy", "directions_view", "after_burst_view", "requests", "socket",
                       "threading", "time"):
            self.assertNotIn(banned, names)

    def test_only_config_directions_period_check_and_rising_from_the_package(self):
        _names, local, modules = self.imports()
        self.assertEqual(local, {"config", "directions", "period_check", "rising"})
        self.assertLessEqual(modules, {"__future__", "dataclasses", "datetime", "fractions", "typing"})

    def test_the_check_intervals_in_the_how_to_follow_the_code(self):
        from xhsearch import after_burst_view, config
        self.assertEqual(config.RefreshTiers().tiers, [(2, 8), (7, 24), (30, 72)])
        self.assertIn("0～2 天的帖 8 小时，3～7 天的帖 24 小时，8～30 天的帖 72 小时", after_burst_view.HOW[1])


if __name__ == "__main__":
    unittest.main()
