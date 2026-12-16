"""块②图上标搜索指数异动、页头一句只摆数（飞轮更新第 7 步，index_marks）的单测。全是编的数，代号 DEMO / DEMO2。

钉的几件事：
* 高点：正好 1.5 倍算、1.49 倍不算；前 14 天不到 7 天有数不比；「-」「<N」从不算高点、也不进中位数；双数个取中间两个的
  平均（分数）；截图读数照算；中位数是 0 不比；只在图上那几天里找。
* 走低：正好低 15% 算、低 14.9% 不算；哪一段不到 5 天有数不比；只看最近 14 天；近 7 天有一天在图外不算。
* 图：圈在那天线上的点上、细横线在那 7 天下面，各带 <title>（转义），叠在逐日的线上面、小三角下面；图例多一行，原来那一行
  一字不变；没有异动一样都不画。
* 页头一句：前后 1 天（d−1…d+1）数起量组和投流记录；投流记录不知道写「投流记录待核实」；只说最近 7 天的高点；倍数一位小数、
  百分比照 pct_text；不用因果词；几个项目用「；」连；放在小标那一行下面，不进「复制小结」。
* 没有异动（或没贴数）：/strategy、/api/strategy、复制小结和把异动关掉时逐字节一样；有异动时，把新加的几样拿掉也和关掉时一样
  （块②的判词、两道线、卡片、注、底色、4c 的记号一个不动）。
"""

import ast
import json
import pathlib
import re
import unittest
from datetime import date, timedelta
from fractions import Fraction
from types import SimpleNamespace
from unittest import mock

from xhsearch import index_marks as im
from xhsearch import manual_numbers, panel, panel_view, period_check as pc, period_view as pv

from tests import test_period_check as pcs
from tests import test_strategy_summary as sts
from tests.test_manual_panel import StubFeed

E = panel_view._e


def series(start, values, code="DEMO", source=""):
    """从 start 起一天一个原值（数或「-」「<100」这种字）；None 那天不贴。"""
    rows = [pcs.row((start + timedelta(days=i)).isoformat(), str(v), code=code, source=source)
            for i, v in enumerate(values) if v is not None]
    return pc.sheet(rows, [code], date(2027, 6, 1)).series[0]


D0 = date(2026, 11, 1)
DAY = D0 + timedelta(days=14)          # 前 14 天是 D0…D0+13


def spike_days(values_before, value, source=""):
    """前 14 天 values_before（14 个），第 15 天 value；回第 15 天那一段里找到的高点。"""
    s = series(D0, list(values_before) + [value], source=source)
    return im.spikes(s, DAY, DAY)


class TestSpikes(unittest.TestCase):
    def test_exactly_one_and_a_half_counts_and_just_under_does_not(self):
        found = spike_days([100] * 14, 150)
        self.assertEqual([(s.day, s.value, s.median, s.ratio) for s in found], [(DAY, 150, 100, Fraction(3, 2))])
        self.assertEqual(spike_days([100] * 14, 149), [], "1.49 倍不算")
        self.assertEqual(spike_days([1000] * 14, 1499), [], "1.499 倍也不算：分数比，不经浮点")

    def test_the_median_of_an_even_count_is_the_mean_of_the_middle_two(self):
        # 前 14 天只有 8 天有数：100 ×4、120 ×4 → 中位数 (100 + 120) / 2 = 110 → 1.5 倍是 165。
        before = [100, None, 120, 100, None, 120, None, 100, 120, None, None, 100, 120, None]
        self.assertEqual([s.median for s in spike_days(before, 165)], [Fraction(110)])
        self.assertEqual(spike_days(before, 164), [])
        self.assertEqual(im.median([100, 100, 120, 120]), 110)
        self.assertEqual(im.median([100, 101]), Fraction(201, 2), "分数，不取整")
        self.assertEqual(im.median([200, 100, 130, 100, 130, 130, 100]), 130, "单数个取中间那个")

    def test_fewer_than_seven_numeric_days_before_is_no_spike(self):
        six = [100] * 6 + [None] * 4 + ["-"] * 4
        self.assertEqual(spike_days(six, 900), [], "前 14 天只有 6 天有数")
        seven = [100] * 7 + [None] * 3 + ["-"] * 4
        self.assertEqual(len(spike_days(seven, 900)), 1)
        self.assertEqual(im.SPIKE_MIN, pc.MIN_DAYS)

    def test_a_censored_day_is_never_a_spike_and_never_in_the_median(self):
        self.assertEqual(spike_days([100] * 14, "<1000"), [], "「<N」不是个数，不算高点")
        self.assertEqual(spike_days([0] * 14, "-"), [])
        # 7 天 100、7 天「-」：中位数只看那 7 个数 = 100（把「-」当 0 就成了 50，75 就会算高点）。
        mixed = [100, "-"] * 7
        self.assertEqual([s.median for s in spike_days(mixed, 150)], [100])
        self.assertEqual(spike_days(mixed, 75), [])
        mixed_lt = [100, "<100"] * 7
        self.assertEqual(spike_days(mixed_lt, 75), [])

    def test_screenshot_days_count_as_numbers(self):
        self.assertEqual(len(spike_days([100] * 14, 150, source="截图读数")), 1)

    def test_a_zero_median_is_no_spike(self):
        self.assertEqual(spike_days([0] * 14, 5), [], "中位数是 0，说不出是几倍")

    def test_only_the_days_asked_for(self):
        s = series(D0, [100] * 14 + [200, 100, 100, 210])
        self.assertEqual([x.day for x in im.spikes(s, D0, D0 + timedelta(days=30))],
                         [DAY, DAY + timedelta(days=3)])
        self.assertEqual([x.day for x in im.spikes(s, DAY + timedelta(days=1), DAY + timedelta(days=30))],
                         [DAY + timedelta(days=3)])
        self.assertEqual(im.spikes(None, D0, DAY), [])


def drop_of(before, last, first=None):
    return im.drop(series(D0, list(before) + list(last)), first)


class TestDrop(unittest.TestCase):
    def test_exactly_fifteen_percent_lower_counts_and_just_under_does_not(self):
        found = drop_of([100] * 7, [85] * 7)
        self.assertEqual((found.start, found.end), (D0 + timedelta(days=7), D0 + timedelta(days=13)))
        self.assertEqual((found.last, found.before, found.ratio), (85, 100, Fraction(17, 20)))
        self.assertEqual(found.pct, "15%")
        self.assertEqual(found.title, "近 7 天日均比再往前 7 天低 15%")
        self.assertIsNone(drop_of([1000] * 7, [851] * 7), "低 14.9% 不算")
        self.assertIsNotNone(drop_of([1000] * 7, [850] * 7))

    def test_each_week_needs_five_numeric_days(self):
        self.assertIsNone(drop_of([100] * 7, [50] * 4 + ["-"] * 3), "近 7 天只有 4 天有数")
        self.assertIsNone(drop_of([100] * 4 + [None] * 3, [50] * 7), "再往前 7 天只有 4 天有数")
        found = drop_of([100] * 5 + ["-", None], [50] * 5 + ["<100", "-"])
        self.assertEqual((found.last, found.before), (50, 100), "日均只算有数的天，「-」「<N」不算")

    def test_only_the_latest_fourteen_days(self):
        # 前两周掉过，最近两周平的：不算。
        self.assertIsNone(drop_of([100] * 7 + [50] * 7, [50] * 14))
        self.assertIsNone(im.drop(None))

    def test_a_zero_week_before_is_not_compared(self):
        self.assertIsNone(drop_of([0] * 7, [0] * 7))

    def test_the_last_week_must_be_on_the_chart(self):
        first = D0 + timedelta(days=8)
        self.assertIsNone(drop_of([100] * 7, [50] * 7, first), "近 7 天第一天在图外")
        self.assertIsNotNone(drop_of([100] * 7, [50] * 7, D0 + timedelta(days=7)))

    def test_percent_and_ratio_text(self):
        self.assertEqual(drop_of([200] * 7, [165] * 7).pct, "18%", "低 17.5% 四舍五入")
        self.assertEqual(drop_of([200] * 7, [165] * 7).title, "近 7 天日均比再往前 7 天" + pc.pct_text(Fraction(165, 200)))
        for ratio, text in ((Fraction(3, 2), "1.5"), (Fraction(7, 4), "1.8"), (Fraction(37, 20), "1.9"),
                            (Fraction(1849, 1000), "1.8"), (2, "2.0"), (Fraction(321, 180), "1.8"), (10, "10.0")):
            with self.subTest(ratio=ratio):
                self.assertEqual(im.ratio_text(ratio), text)


# ---------------------------------------------------------------- 一张图（块②那一行）

PERIOD = {"tblP2": ("2026-11-10", "2026-12-20")}
NOW = pcs.ms(2026, 12, 16, 15)          # 北京时间周三：数到 12-15 都算


def demo_values(**changes):
    """DEMO 品牌词合计：10-13～12-15 每天 100；changes 里 m12_14=3210 这样改某一天，None = 不贴。"""
    out = {}
    day = date(2026, 10, 13)
    while day <= date(2026, 12, 15):
        out[day] = 100
        day += timedelta(days=1)
    for name, value in changes.items():
        month, dd = (int(x) for x in name[1:].split("_"))
        out[date(2026, month, dd)] = value
    return out


def rows_of(values, code="DEMO"):
    return [pcs.row(day.isoformat(), str(v), code=code) for day, v in values.items() if v is not None]


def scene(values=None, *, periods=PERIOD, tables=(("DEMO_phase2", "tblP2"),), rows=None, now=NOW):
    return pcs.scene(rows if rows is not None else rows_of(values or demo_values()), periods, tables=tables, now=now)


def line_of(values=None, **kw):
    return pcs.only(scene(values, **kw))


def x_at(line, day):
    first, last = pc.chart_span(line)
    slot = (pv.PLOT_RIGHT - pv.PLOT_LEFT) / ((last - first).days + 1)
    return pv._num(pv.PLOT_LEFT + ((day - first).days + 0.5) * slot)


RING = re.compile(r"<circle class=pc-line cx='([\d.]+)' cy='([\d.]+)' r='5'><title>([^<]*)</title></circle>")
BRACKET = re.compile(r"<g class=pc-low><title>([^<]*)</title><line x1='([\d.]+)' y1='145' x2='\2' y2='149'/>"
                     r"<line x1='\2' y1='149' x2='([\d.]+)' y2='149'/><line x1='\3' y1='149' x2='\3' y2='145'/></g>")
LEGEND = f"<p class=foot-note>{E(im.LEGEND)}</p>"
OLD_LEGEND = f"<p class=foot-note>{E(pv.MARKS_LEGEND)}</p>"


class TestOnTheChart(unittest.TestCase):
    def test_marks_outside_the_chart_are_not_found_or_drawn(self):
        # 图从开始前 7 天（11-03）画起：10-30 那个高点在图外，11-20 那个在图上。
        line = line_of(demo_values(m10_30=300, m11_20=300))
        self.assertEqual(pc.chart_span(line), (date(2026, 11, 3), date(2026, 12, 20)))
        self.assertEqual([s.day for s in im.spikes(line.series, date(2026, 10, 1), date(2026, 12, 31))],
                         [date(2026, 10, 30), date(2026, 11, 20)])
        self.assertEqual([s.day for s in im.of_line(line).spikes], [date(2026, 11, 20)])
        svg = pv.chart_svg(line)
        self.assertEqual([(cx, title) for cx, _cy, title in RING.findall(svg)],
                         [(x_at(line, date(2026, 11, 20)), "11-20 搜索指数 300，是前 14 天中位数的 3.0 倍")])

    def test_a_drop_whose_week_starts_before_the_chart_is_not_drawn(self):
        # 执行期 12-20 才开始：图从 12-13 画起，近 7 天（12-09～12-15）有几天在图外。
        values = demo_values(**{f"m12_{d}": 50 for d in range(9, 16)})
        line = line_of(values, periods={"tblP2": ("2026-12-20", "2026-12-31")})
        self.assertEqual(pc.chart_span(line)[0], date(2026, 12, 13))
        self.assertIsNotNone(im.drop(line.series))
        self.assertIsNone(im.of_line(line).drop)
        self.assertNotIn("<g class=pc-low>", pv.chart_svg(line))

    def test_the_ring_sits_on_the_point_and_the_bracket_under_the_week(self):
        values = demo_values(m12_10=180, **{f"m12_{d}": 60 for d in (9, 11, 12, 13, 14, 15)})
        line = line_of(values)
        found = im.of_line(line)
        self.assertEqual([(s.day, s.value) for s in found.spikes], [(date(2026, 12, 10), 180)])
        # 近 7 天 (60 × 6 + 180) / 7，再往前 7 天 100：低 22.9%，写 23%。
        self.assertEqual((found.drop.start, found.drop.end, found.drop.pct),
                         (date(2026, 12, 9), date(2026, 12, 15), "23%"))
        svg = pv.chart_svg(line)
        (cx, cy, title), = RING.findall(svg)
        self.assertEqual(cx, x_at(line, date(2026, 12, 10)))
        self.assertIn(f"L{cx} {cy}", svg, "圈的圆心就是线上那一天的点")
        self.assertEqual(title, "12-10 搜索指数 180，是前 14 天中位数的 1.8 倍")
        (bracket_title, x0, x1), = BRACKET.findall(svg)
        self.assertEqual((x0, x1), (x_at(line, date(2026, 12, 9)), x_at(line, date(2026, 12, 15))))
        self.assertEqual(bracket_title, "近 7 天日均比再往前 7 天低 23%")

    def test_layers_line_then_marks_then_triangles(self):
        values = demo_values(m12_10=180, **{f"m12_{d}": 60 for d in (9, 11, 12, 13, 14, 15)})
        line = line_of(values)
        svg = pv.chart_svg(line, [(date(2026, 12, 10), 1)], [(date(2026, 12, 10), "12-10", 2)])
        spots = [svg.index(x) for x in ("<line class=pc-boost", "<path class=pc-line", "<g class=pc-low>",
                                         "<circle class=pc-line", "<polygon class=pc-surge")]
        self.assertEqual(spots, sorted(spots))

    def test_nothing_drawn_without_an_anomaly(self):
        line = line_of()
        self.assertFalse(im.of_line(line).any)
        svg = pv.chart_svg(line)
        self.assertNotIn("<circle class=pc-line", svg)
        self.assertNotIn("<g class=pc-low>", svg)
        with mock.patch.object(pv.index_marks, "of_line",
                               return_value=im.Marks(table_id="tblP2", code="DEMO")):
            self.assertEqual(pv.chart_svg(line), svg)

    def test_design_rules(self):
        values = demo_values(m12_10=180, **{f"m12_{d}": 60 for d in (9, 11, 12, 13, 14, 15)})
        html = pv.section(scene(values))
        svg = re.search(r"<svg class=pc-svg.*?</svg>", html, re.S).group(0)
        for bad in ("style=", "<script", "fill='", "stroke='", "#", "gradient", "shadow", "fill=", "stroke="):
            self.assertNotIn(bad, svg, bad)
        text = re.sub(r"<(?!/?title)[^>]+>", "", html)
        self.assertEqual(re.findall(r"\d(天|行|个|条|次|张|轮|篇|处|段|组|倍)", text), [])
        for word in pc.CAUSAL:
            self.assertNotIn(word, re.sub(r"<[^>]+>", "", html).replace("带的", ""), word)
        css = re.sub(r"/\*.*?\*/", "", panel_view._STYLE, flags=re.S)
        self.assertIn(".pc-line{fill:none;", css, "圈借逐日那条线的样式：不填色")

    def test_titles_are_escaped(self):
        values = demo_values(m12_10=180, **{f"m12_{d}": 60 for d in (9, 11, 12, 13, 14, 15)})
        line = line_of(values)
        evil = "<b>'甲\""
        with mock.patch.object(im, "SPIKE_TITLE", evil + "{day}"), mock.patch.object(im, "DROP_TITLE", evil + "{pct}"):
            svg = pv.chart_svg(line)
        self.assertNotIn("<b>", svg)
        self.assertIn(f"<title>{E(evil)}12-10</title></circle>", svg)
        self.assertIn(f"<title>{E(evil)}低 23%</title><line", svg)

    def test_the_legend_gets_one_more_line_only_with_a_mark(self):
        self.assertEqual(im.LEGEND, "圈 = 比前 14 天中位数高 1.5 倍以上的那天；底下的横线 = 近 7 天日均比再往前 7 天低 15% 以上")
        plain = pv.section(scene())
        self.assertNotIn(LEGEND, plain)
        spiky = scene(demo_values(m12_10=180))
        html = pv.section(spiky)
        self.assertEqual(html.count(LEGEND), 1)
        self.assertIn("</svg></div>" + LEGEND, html, "只有圈：图例只有新的那一行")
        self.assertNotIn(OLD_LEGEND, html)
        html = pv.section(spiky, surges={"tblP2": [(date(2026, 12, 9), "12-09", 1)]})
        self.assertIn("</svg></div>" + OLD_LEGEND + LEGEND, html, "原来那一行一字不变，新的一行跟在后面")
        dropping = scene(demo_values(**{f"m12_{d}": 60 for d in range(9, 16)}))
        self.assertIn("</svg></div>" + LEGEND, pv.section(dropping), "只有横线也写")

    def test_a_crash_in_the_marks_costs_nothing_on_block_two(self):
        result = scene(demo_values(m12_10=180))
        with mock.patch.object(pv.index_marks, "of_line", return_value=im.Marks(table_id="tblP2", code="DEMO")):
            quiet = pv.section(result)
        with mock.patch.object(pv.index_marks, "of_line", side_effect=KeyError("secret")):
            self.assertEqual(pv.section(result), quiet)
        with mock.patch.object(pv.index_marks, "head_text", side_effect=KeyError("secret")):
            self.assertEqual(pv.index_head(result), "")


# ---------------------------------------------------------------- 页头一句

class TestHead(unittest.TestCase):
    def test_the_sample_sentence(self):
        values = demo_values()
        for i in range(16):
            values[date(2026, 11, 30) + timedelta(days=i)] = 1800       # 11-30～12-15 每天 1800
        values[date(2026, 12, 14)] = 3210                                # 前 14 天中位数 1800：3210 是 1.78 倍
        result = scene(values)
        line = pcs.only(result)
        line.boost_by_day = {date(2026, 12, 13): 1, date(2026, 12, 15): 1, date(2026, 12, 16): 4}
        surges = {"tblP2": [(date(2026, 12, 13), "12-13", 2), (date(2026, 12, 11), "12-11", 1)]}
        self.assertEqual(im.head_text(result, surges),
                         "指数异动：DEMO 12-14 搜索指数 3210，是前 14 天中位数的 1.8 倍；前后 1 天起量 1 组、投流记录 2 次")

    def test_one_day_either_side_for_groups_and_boosts(self):
        result = scene(demo_values(m12_12=200))
        line = pcs.only(result)
        d = date(2026, 12, 12)
        line.boost_by_day = {d - timedelta(days=2): 1, d - timedelta(days=1): 1, d: 2, d + timedelta(days=1): 1,
                             d + timedelta(days=2): 5}
        surges = {"tblP2": [(d + timedelta(days=i), "组", 1) for i in (-2, -1, 0, 1, 2)],
                  "tblOTHER": [(d, "别的表", 1)]}
        self.assertEqual(im.head_items(result, surges),
                         ["DEMO 12-12 搜索指数 200，是前 14 天中位数的 2.0 倍；前后 1 天起量 3 组、投流记录 4 次"])
        self.assertTrue(im.head_text(result, {"tblOTHER": [(d, "别的表", 1)]}).endswith("前后 1 天起量 0 组、投流记录 4 次"),
                        "只数这张表的组")

    def test_unknown_boosts_and_groups_are_not_zero(self):
        result = scene(demo_values(m12_12=200))
        line = pcs.only(result)
        self.assertIsNone(line.boost_by_day)
        self.assertTrue(im.head_text(result, {}).endswith("前后 1 天起量 0 组、投流记录待核实"))
        self.assertTrue(im.head_text(result, None).endswith("前后 1 天起量组待核实、投流记录待核实"))
        line.boosts_missing = True
        self.assertTrue(im.head_text(result, {}).endswith("前后 1 天起量 0 组、表里没有投流列"))

    def test_groups_unknown_when_block3_cannot_group_this_table(self):
        # 块③这张表帖子没读全、表里没有起量时间、爆帖都没有起量时间：surges_by_table 里没有它，但不是 0 组。
        result = scene(demo_values(m12_12=200))
        self.assertTrue(im.head_text(result, {}, set()).endswith("前后 1 天起量组待核实、投流记录待核实"))
        self.assertTrue(im.head_text(result, {}, {"tblOTHER"}).endswith("前后 1 天起量组待核实、投流记录待核实"))
        self.assertTrue(im.head_text(result, {}, {"tblP2"}).endswith("前后 1 天起量 0 组、投流记录待核实"))
        self.assertTrue(im.head_text(result, None, {"tblP2"}).endswith("前后 1 天起量组待核实、投流记录待核实"),
                        "块③没算出来照旧待核实")

    def test_grouped_tables_only_has_tables_whose_group_count_is_known(self):
        from xhsearch import after_burst as ab
        result = ab.Result(projects=[ab.Project(table_id=t, label="", name="", mode=m) for t, m in (
            ("tG", ab.MODE_GROUPED), ("tN", ab.MODE_NO_BURSTS), ("tU", ab.MODE_UNREAD),
            ("tC", ab.MODE_NO_SURGE_COLUMN), ("tS", ab.MODE_NO_SURGE))])
        self.assertEqual(ab.grouped_tables(result), {"tG", "tN"})
        self.assertEqual(ab.grouped_tables(None), set())

    def test_only_a_spike_in_the_last_seven_days(self):
        # 填到 12-15，最近 7 天是 12-09～12-15：12-08 的高点不说（图上照画）；12-09 说；最近 7 天里有两个，
        # 说最近的那个。
        self.assertEqual(im.head_text(scene(demo_values(m12_8=200)), {}), "")
        self.assertTrue(im.head_text(scene(demo_values(m12_9=200)), {}).startswith("指数异动：DEMO 12-09 "))
        both = scene(demo_values(m12_9=200, m12_11=210))
        self.assertTrue(im.head_text(both, {}).startswith("指数异动：DEMO 12-11 搜索指数 210，是前 14 天中位数的 2.1 倍；"))
        self.assertEqual(im.head_text(both, {}).count("搜索指数"), 1, "一个项目只说一个高点")
        self.assertEqual(len(im.of_line(pcs.only(scene(demo_values(m12_8=200)))).spikes), 1, "图上照画")

    def test_a_drop_and_a_spike_in_one_project(self):
        values = demo_values(m12_10=180, **{f"m12_{d}": 60 for d in (9, 11, 12, 13, 14, 15)})
        self.assertEqual(im.head_text(scene(values), {}),
                         "指数异动：DEMO 12-10 搜索指数 180，是前 14 天中位数的 1.8 倍；前后 1 天起量 0 组、投流记录待核实；"
                         "DEMO 近 7 天日均比再往前 7 天低 23%")
        drop_only = scene(demo_values(**{f"m12_{d}": 82 for d in range(9, 16)}))
        self.assertEqual(im.head_text(drop_only, {}), "指数异动：DEMO 近 7 天日均比再往前 7 天低 18%")

    def test_several_projects_are_joined_and_one_code_is_said_once(self):
        rows = rows_of(demo_values(m12_12=200)) + rows_of(demo_values(m12_13=300), code="DEMO2")
        periods = {"tblP2": PERIOD["tblP2"], "tblQ": ("2026-11-10", "2026-12-20"), "tblP3": ("2026-11-12", "")}
        result = scene(rows=rows, periods=periods,
                       tables=(("DEMO_phase2", "tblP2"), ("DEMO2", "tblQ"), ("DEMO_extra", "tblP3"), ("ZETA", "tblZ")))
        self.assertEqual([line.code for line in result.lines], ["DEMO", "DEMO2", "DEMO", "ZETA"])
        self.assertEqual(im.head_text(result, {}),
                         "指数异动：DEMO 12-12 搜索指数 200，是前 14 天中位数的 2.0 倍；前后 1 天起量 0 组、投流记录待核实；"
                         "DEMO2 12-13 搜索指数 300，是前 14 天中位数的 3.0 倍；前后 1 天起量 0 组、投流记录待核实")
        marks = im.as_json(result)
        self.assertEqual(sorted(marks), ["tblP2", "tblP3", "tblQ"], "JSON 按表给；没贴的 ZETA 不在里面")

    def test_no_causal_words(self):
        values = demo_values(m12_10=180, **{f"m12_{d}": 60 for d in (9, 11, 12, 13, 14, 15)})
        texts = [im.head_text(scene(values), None), im.LEGEND, *(s.title for s in im.of_line(line_of(values)).spikes),
                 im.of_line(line_of(values)).drop.title, im.HEAD, im.HEAD_SPIKE, im.HEAD_DROP]
        for text in texts:
            for word in pc.CAUSAL:
                self.assertNotIn(word, text)

    def test_nothing_to_say(self):
        self.assertEqual(im.head_text(None), "")
        self.assertEqual(im.head_text(scene()), "")
        self.assertEqual(im.head_text(pcs.scene([], PERIOD, state="missing")), "")
        self.assertEqual(im.head_text(scene(rows=[])), "", "没贴数")
        self.assertEqual(pv.index_head(scene()), "")

    def test_the_html_escapes_the_code(self):
        rows = rows_of(demo_values(m12_12=200), code="DE<MO")
        result = scene(rows=rows, tables=(("DE<MO_phase2", "tblP2"),))
        head = pv.index_head(result, {})
        self.assertTrue(head.startswith("<p class=eb>指数异动：DE&lt;MO 12-12 "), head)
        self.assertTrue(head.endswith("</p>"))
        self.assertNotIn("<MO", head)


# ---------------------------------------------------------------- /api/strategy

class TestJson(unittest.TestCase):
    def test_keys_and_values(self):
        values = demo_values(m12_10=180, **{f"m12_{d}": 60 for d in (9, 11, 12, 13, 14, 15)})
        self.assertEqual(im.as_json(scene(values)), {"tblP2": {
            "spikes": [{"day": "2026-12-10", "value": 180, "ratio": "1.8"}],
            "drop": {"from": "2026-12-09", "to": "2026-12-15", "pct": "23%"}}})
        spiky = im.as_json(scene(demo_values(m12_10=180)))
        self.assertIsNone(spiky["tblP2"]["drop"])
        json.dumps(spiky)

    def test_none_when_nothing_anywhere(self):
        self.assertIsNone(im.as_json(None))
        self.assertIsNone(im.as_json(scene()))
        self.assertIsNone(im.as_json(scene(rows=[])))


# ---------------------------------------------------------------- 整页：放在哪、不进复制小结

class TestPage(unittest.TestCase):
    HEAD = "<p class=eb>指数异动：DEMO 12-12 搜索指数 200</p>"

    def test_right_under_the_top_line_and_not_in_the_summary(self):
        html = sts.page(period_head=" · 搜索指数填到 12-15", index_head=self.HEAD)
        header = html[html.index("<header class=ph>"):html.index("</header>")]
        # 12-14 前界面小改：「指数异动」挪到标题和第一句下面，紧跟「搜索指数填到 …」那一行；小标只剩一行。
        self.assertRegex(header, r"^<header class=ph><p class=eb>[^\n]*?复制小结</button></p>"
                         r"<label class=sr-only")
        self.assertIn("<p class=eb>搜索指数填到 12-15</p>" + self.HEAD, header)
        self.assertLess(header.index("<h1 class=dsp>策略面板</h1>"), header.index(self.HEAD))
        self.assertLess(header.index("<p class=strat-decide>"), header.index(self.HEAD))
        self.assertTrue(header.endswith(self.HEAD), header[-200:])
        self.assertNotIn("指数异动", "\n".join(sts.copied(html)))
        self.assertEqual(html.count("指数异动"), 1)

    def test_empty_is_the_page_as_before_and_nothing_before_the_board_is_read(self):
        self.assertEqual(sts.page(period_head=" · 搜索指数填到 12-15", index_head=""),
                         sts.page(period_head=" · 搜索指数填到 12-15"))
        before = panel_view.strategy_page(board=None, error="", fetched_at=0, index_head=self.HEAD)
        self.assertNotIn("指数异动", before)


# ---------------------------------------------------------------- 真起一个面板服务

def feed(values, period=("2026-11-20", "2026-12-20")):
    rows = tuple({"record_id": f"rec{day.isoformat()}", "日期": day.isoformat(), "原值": str(v), "项目代号": "DEMO",
                  "指标": "品牌词合计", "来源": ""} for day, v in values.items() if v is not None)
    return StubFeed(manual_numbers.Snapshot(
        state="ready", location={"app_token": "bascnDEMO1", "table_id": "tblIDX1", "url": "", "shared": True,
                                 "at": 1},
        rows=rows, read_at=1.0, row_count=len(rows),
        periods_raw={"at": 1, "periods": {"tblDEMO": {"from": period[0], "to": period[1]}}}))


def route_values(**changes):
    """路由那一套（tests/test_strategy_summary.TestRoute，今天 12-08）：DEMO 11-10～12-07 每天 100，changes 改某几天。"""
    out = {}
    day = date(2026, 11, 10)
    while day <= date(2026, 12, 7):
        out[day] = 100
        day += timedelta(days=1)
    for name, value in changes.items():
        month, dd = (int(x) for x in name[1:].split("_"))
        out[date(2026, month, dd)] = value
    return out


QUIET = im.Marks(table_id="", code="")
NEW_BITS = re.compile(r"<p class=eb>指数异动：[^<]*</p>|<circle class=pc-line [^>]*><title>[^<]*</title></circle>"
                      r"|<g class=pc-low>.*?</g>|<p class=foot-note>圈 = [^<]*</p>")


class TestRoute(unittest.TestCase):
    setUpClass = classmethod(sts.TestRoute.setUpClass.__func__)
    tearDownClass = classmethod(sts.TestRoute.tearDownClass.__func__)
    _get = sts.TestRoute._get
    use = sts.TestRoute.use

    def both(self, path):
        """(异动照算, 异动关掉) 两份；/api/strategy 去掉每次读表的时刻（fetched_at）再比。"""
        def get():
            body = self._get(path)
            if path.startswith("/api/"):
                data = json.loads(body)
                data.pop("fetched_at")
                return data
            return body
        on = get()
        with mock.patch.object(im, "of_line", return_value=QUIET):
            off = get()
        return on, off

    def test_no_anomaly_is_byte_for_byte_the_page_without_marks(self):
        for values in (route_values(), route_values(m12_1="-", m11_25="<100", m12_3=140), None):
            with self.subTest(values=values is not None and len(values)):
                self.use(feed(values) if values is not None else None)
                page, page_off = self.both("/strategy")
                self.assertEqual(page, page_off)
                self.assertEqual(sts.copied(page), sts.copied(page_off))
                self.assertNotIn("指数异动", page)
                api, api_off = self.both("/api/strategy")
                self.assertEqual(json.dumps(api, ensure_ascii=False), json.dumps(api_off, ensure_ascii=False))
                self.assertNotIn("index_marks", api)

    def test_head_says_unknown_when_block3_cannot_group_the_table(self):
        # 面板把块③知道有几组的表（grouped_tables）一起给页头：这张表不在里面就写「起量组待核实」，不写 0 组。
        self.use(feed(route_values(m11_30=150, m12_1=150, m12_2=150, m12_3=40, m12_4=40, m12_5=40, m12_6=40,
                                   m12_7=40)))
        with mock.patch.object(panel.after_burst, "grouped_tables", return_value=set()):
            page, _ = self.both("/strategy")
        head = re.search(r"<p class=eb>(指数异动：[^<]*)</p>", page).group(1)
        self.assertIn("前后 1 天起量组待核实、投流记录 0 次", head)
        self.assertNotIn("起量 0 组", head)

    def test_with_anomalies_only_the_new_bits_are_added(self):
        self.use(feed(route_values(m11_30=150, m12_1=150, m12_2=150, m12_3=40, m12_4=40, m12_5=40, m12_6=40,
                                   m12_7=40)))
        page, page_off = self.both("/strategy")
        self.assertEqual(NEW_BITS.sub("", page), page_off, "块②的判词、卡片、底色、4c 记号一个不动；别的块也不动")
        self.assertEqual(sts.copied(page), sts.copied(page_off), "复制小结不带这一句")
        head = re.search(r"<p class=eb>(指数异动：[^<]*)</p>", page).group(1)
        # 12-02 前后 1 天没有起量组（块③那一组起量在 11-30），表里投流记录一条都没有；
        # 近 7 天 (150 × 2 + 40 × 5) / 7 比再往前 7 天 (100 × 6 + 150) / 7：低 33.3%。
        self.assertEqual(head, "指数异动：DEMO 12-02 搜索指数 150，是前 14 天中位数的 1.5 倍；前后 1 天起量 0 组、"
                               "投流记录 0 次；DEMO 近 7 天日均比再往前 7 天低 33%")
        self.assertEqual(page.count("<circle class=pc-line"), 3)
        self.assertEqual(page.count("<g class=pc-low>"), 1)
        api, api_off = self.both("/api/strategy")
        marks = api.pop("index_marks")
        self.assertEqual(api, api_off)
        self.assertEqual(marks, {"tblDEMO": {
            "spikes": [{"day": f"2026-{m:02d}-{d:02d}", "value": 150, "ratio": "1.5"}
                       for m, d in ((11, 30), (12, 1), (12, 2))],
            "drop": {"from": "2026-12-01", "to": "2026-12-07", "pct": "33%"}}})
        monitor = self._get("/monitor")
        self.assertNotIn("指数异动", monitor, "监控面板不放")
        self.assertNotIn("圈 = ", monitor)


# ---------------------------------------------------------------- 只 import after_burst、period_check

class TestPurity(unittest.TestCase):
    def test_imports(self):
        tree = ast.parse(pathlib.Path(im.__file__).read_text(encoding="utf-8"))
        local, modules = set(), set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    local.update([node.module] if node.module else [a.name for a in node.names])
                else:
                    modules.add(node.module)
        self.assertEqual(local, {"after_burst", "period_check"})
        self.assertLessEqual(modules, {"__future__", "dataclasses", "datetime", "fractions", "typing"})


if __name__ == "__main__":
    unittest.main()
