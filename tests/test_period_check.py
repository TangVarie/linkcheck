"""搜索指数（每周一贴）读格子的纯函数和「这一期做出来没有」的判词（period_check，2026-12 加）。
全是编的数，项目代号用 DEMO / ZETA。"""

import ast
import pathlib
import re
import unittest
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from types import SimpleNamespace

from xhsearch import board, boosts, manual_numbers, summary
from xhsearch import period_check as pc
from xhsearch.config import Settings

BJ = timezone(timedelta(hours=8))
TODAY = date(2026, 12, 14)
LABELS = ["DEMO_phase1", "DEMO_phase2", "ZETA"]


def ms(year, month, day, hour=0, minute=0, tz=BJ) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=tz).timestamp() * 1000)


def row(day, raw, code="DEMO", metric="品牌词合计", source="", rid=None):
    return {"record_id": rid or f"rec{day}{raw}{code}{metric}{source}", pc.COL_DATE: day,
            pc.COL_RAW: raw, pc.COL_CODE: code, pc.COL_METRIC: metric, pc.COL_SOURCE: source}


def days(start: date, n: int):
    return [start + timedelta(days=i) for i in range(n)]


class TestValues(unittest.TestCase):
    def test_numbers(self):
        for text, number in (("1234", 1234), ("1,234", 1234), ("１２３４", 1234), ("1.2万", 12000),
                             ("1.25万", 12500), ("0", 0), (" 987 ", 987), ("１，２３４", 1234)):
            value = pc.parse_value(text)
            self.assertIsInstance(value, pc.Value, text)
            self.assertEqual((value.kind, value.value, value.hi), ("num", number, number), text)
            self.assertEqual(value.raw, text, "原文一字不改")

    def test_a_literal_zero_stays_zero(self):
        value = pc.parse_value("0")
        self.assertEqual((value.kind, value.value), ("num", 0))
        self.assertFalse(value.censored)

    def test_dashes_are_zero_to_99_not_zero(self):
        for text in ("-", "—", "－", "--", "–"):
            value = pc.parse_value(text)
            self.assertIsInstance(value, pc.Value, text)
            self.assertEqual((value.kind, value.value, value.hi), ("dash", None, 99), text)
            self.assertTrue(value.censored)
            self.assertEqual(value.raw, text)

    def test_less_than(self):
        for text in ("<100", "＜100", "< 100"):
            value = pc.parse_value(text)
            self.assertEqual((value.kind, value.value, value.hi), ("lt", None, 99), text)
            self.assertEqual(value.raw, text)
        self.assertEqual(pc.parse_value("<1").hi, 0)
        self.assertEqual(pc.parse_value("<0"), pc.Problem("raw_bad", pc.REASONS["raw_bad"]))

    def test_unreadable_values_are_problems_with_the_exact_text(self):
        self.assertEqual(pc.parse_value(""), pc.Problem("raw_empty", "原值空着：聚光显示什么贴什么，显示「-」就贴「-」"))
        self.assertEqual(pc.parse_value(None).key, "raw_empty")
        self.assertEqual(pc.parse_value("  ").key, "raw_empty")
        for text in ("约1200", "1200+", "-5", "12.5", "1.234万", "1,23", "abc"):
            self.assertEqual(pc.parse_value(text),
                             pc.Problem("raw_bad", "原值看不懂：只要数字、「-」或「<100」"), text)

    def test_several_values_in_one_cell_are_not_glued_into_one_number(self):
        """一整列贴进了一格（格子在编辑状态时粘贴）：不拼成 312298 这种大数，列成要改。"""
        for text in ("312\n298", "1234\t1250", "312\r\n298\r\n301", "312 298", "3 1 2",
                     "1,234\n1,250", "312\u2028298", "312\u3000298", "-\n-"):
            self.assertEqual(pc.parse_value(text),
                             pc.Problem("raw_bad", "原值看不懂：只要数字、「-」或「<100」"), repr(text))
        # 前后的空白、单位和符号旁边的空格照旧不碍事。
        for text, hi in (("\n987\n", 987), (" 987\t", 987), ("< 100", 99), ("1.2 万", 12000)):
            value = pc.parse_value(text)
            self.assertIsInstance(value, pc.Value, repr(text))
            self.assertEqual(value.hi, hi, repr(text))
            self.assertEqual(value.raw, text, "原文一字不改")

    def test_a_glued_cell_is_listed_and_not_used(self):
        rows = [row("2026-12-01", "312\n298\n305\n290\n301\n288\n310", rid="recCOL"),
                row("2026-12-02", "120")]
        sheet = pc.sheet(rows, LABELS, TODAY)
        self.assertEqual([(i.key, i.count, i.where, i.record_ids) for i in sheet.problems],
                         [("raw_bad", 1, ["12-01"], ["recCOL"])])
        self.assertEqual(list(sheet.series[0].days), [date(2026, 12, 2)])


class TestDates(unittest.TestCase):
    def test_the_five_formats(self):
        for text in ("2026-12-07", "2026/12/7", "2026.12.7", "2026年12月7日", "20261207",
                     "２０２６－１２－０７", " 2026-12-07 "):
            self.assertEqual(pc.parse_date(text, TODAY), date(2026, 12, 7), text)

    def test_a_timestamp_date_is_shown_as_a_date_in_the_problem_list(self):
        """日期列被改成了日期类型：要改的那几组指的是北京时间的那一天，不是截断的毫秒数。"""
        today = date(2026, 12, 16)
        sheet = pc.sheet([row(ms(2026, 12, 16), "120", rid="recF"), row(ms(2026, 4, 1), "120", rid="recE"),
                          row(5, "120", rid="recB")], LABELS, today)
        where = {i.key: i.where for i in sheet.problems}
        self.assertEqual(where, {"date_future": ["2026-12-16"], "date_early": ["2026-04-01"],
                                 "date_bad": ["5"]})

    def test_a_date_column_gives_a_millisecond_timestamp(self):
        # 列被人改成了日期类型：飞书给的是北京时间那一天 00:00 的毫秒时间戳。
        self.assertEqual(pc.parse_date(ms(2026, 12, 7), TODAY), date(2026, 12, 7))
        self.assertEqual(pc.parse_date(float(ms(2026, 12, 7)), TODAY), date(2026, 12, 7))
        self.assertEqual(pc.parse_date(ms(2026, 12, 7) // 1000, TODAY), date(2026, 12, 7), "存成秒的也认")
        self.assertEqual(pc.parse_date(5, TODAY).key, "date_bad")
        self.assertEqual(pc.parse_date(True, TODAY).key, "date_bad")

    def test_no_year_and_impossible_dates_are_refused(self):
        for text in ("12-07", "12月7日", "2026-02-30", "2026-13-01", "", "昨天", "2026-12"):
            self.assertEqual(pc.parse_date(text, TODAY),
                             pc.Problem("date_bad", "日期看不懂：写成 2026-12-07"), text)

    def test_today_and_later_are_refused_in_beijing_time(self):
        """北京时间 12-14 00:30 = UTC 12-13 16:30：UTC 还是 13 号，可「今天」是北京的 14 号。"""
        now = int(datetime(2026, 12, 13, 16, 30, tzinfo=timezone.utc).timestamp() * 1000)
        today = pc.beijing_today(now)
        self.assertEqual(today, date(2026, 12, 14))
        self.assertEqual(pc.parse_date("2026-12-13", today), date(2026, 12, 13))
        for text in ("2026-12-14", "2026-12-15", "2027-01-02"):
            self.assertEqual(pc.parse_date(text, today),
                             pc.Problem("date_future", "日期是今天或以后：聚光的数是前一天的"), text)

    def test_before_the_algorithm_change_is_refused(self):
        self.assertEqual(pc.parse_date("2026-05-13", TODAY),
                         pc.Problem("date_early", "日期在 2026-05-14 以前：聚光那天改过算法，不用"))
        self.assertEqual(pc.parse_date("2026-05-14", TODAY), date(2026, 5, 14))
        self.assertIn(pc.FIRST_DAY.isoformat(), pc.REASONS["date_early"])


class TestCodesAndMetrics(unittest.TestCase):
    def test_project_code(self):
        for label, code in (("DEMO_phase2", "DEMO"), ("demo-3", "DEMO"), ("DEMO", "DEMO"),
                            ("DEMO 第二期", "DEMO"), ("zeta·phase1", "ZETA"), ("ＤＥＭＯ_x", "DEMO"),
                            ("", "")):
            self.assertEqual(pc.project_code(label), code, label)

    def test_codes_keep_the_panel_order_and_who_shares_them(self):
        self.assertEqual(pc.codes_of(LABELS), {"DEMO": ["DEMO_phase1", "DEMO_phase2"], "ZETA": ["ZETA"]})

    def test_typed_codes(self):
        sheet = pc.sheet([row("2026-12-01", "120", code=" demo "), row("2026-12-02", "121", code="ｄｅｍｏ"),
                          row("2026-12-03", "122", code="DEMOX"), row("2026-12-04", "123", code="DEMOX"),
                          row("2026-12-05", "124", code="QQ"), row("2026-12-06", "125", code="")],
                         LABELS, TODAY)
        self.assertEqual(sorted(sheet.series[0].days), [date(2026, 12, 1), date(2026, 12, 2)])
        texts = {issue.text: issue.count for issue in sheet.problems}
        self.assertEqual(texts, {"项目代号「DEMOX」面板上没有：写上面列出的代号": 2,
                                 "项目代号「QQ」面板上没有：写上面列出的代号": 1,
                                 "项目代号空着": 1})
        self.assertEqual(sheet.problem_count, 4)

    def test_metric_variants(self):
        for text in ("品牌词合计", " 品牌词合计 ", "品牌词 合计"):
            self.assertEqual(pc.parse_metric(text), ("brand", "品牌词合计"), text)
        for text in ("品类：词甲", "品类:词甲", "品类 词甲", "品类：  词甲", "品类 : 词甲"):
            self.assertEqual(pc.parse_metric(text), ("category", "词甲"), text)
        self.assertEqual(pc.parse_metric("广告曝光"), ("other", "广告曝光"))
        self.assertEqual(pc.parse_metric("品类：" + "长" * 21)[0], "other")
        self.assertEqual(pc.parse_metric("品类：")[0], "other")
        self.assertEqual(pc.metric_key("category", "词甲"), "品类：词甲")

    def test_unknown_metric_is_only_a_reminder(self):
        sheet = pc.sheet([row("2026-12-01", "120"), row("2026-12-01", "9", metric="广告曝光"),
                          row("2026-12-02", "9", metric="广告曝光"), row("2026-12-03", "9", metric="")],
                         LABELS, TODAY)
        self.assertEqual(sheet.problems, [])
        self.assertEqual(sheet.problem_count, 0)
        texts = {issue.text: issue.count for issue in sheet.infos}
        self.assertEqual(texts["指标写成了「广告曝光」：只认「品牌词合计」和「品类：词」（这几行留着，不算错）"], 2)
        self.assertIn("指标写成了「（空）」：只认「品牌词合计」和「品类：词」（这几行留着，不算错）", texts)
        self.assertFalse(any(issue.counted for issue in sheet.infos))

    def test_a_sixth_category_word_is_not_used(self):
        rows = [row("2026-12-01", "50", metric=f"品类：词{i}") for i in range(1, 8)]
        sheet = pc.sheet(rows, LABELS, TODAY)
        self.assertEqual([s.metric for s in sheet.series], [f"品类：词{i}" for i in range(1, 6)])
        self.assertEqual([i.text for i in sheet.infos],
                         ["品类词超过 5 个，只用最近还在贴的 5 个，这几个没用上：词6、词7"])
        self.assertEqual(sheet.problems, [])

    def test_a_word_no_longer_pasted_does_not_block_a_new_one(self):
        """5 个词贴到 11-20，之后「词1」换成了「词6」：用的是最近还在贴的 5 个（词2～词6），
        旧的「词1」让出名额、提醒一句；「该贴到」也不再拖着它。"""
        old = [row(d.isoformat(), "50", metric=f"品类：词{i}")
               for d in days(date(2026, 11, 1), 20) for i in range(1, 6)]
        new = [row(d.isoformat(), "60", metric=f"品类：词{i}")
               for d in days(date(2026, 11, 21), 17) for i in range(2, 7)]
        sheet = pc.sheet(old + new, LABELS, TODAY)
        self.assertEqual([s.metric for s in sheet.series], [f"品类：词{i}" for i in range(2, 7)])
        self.assertEqual([i.text for i in sheet.infos],
                         ["品类词超过 5 个，只用最近还在贴的 5 个，这几个没用上：词1"])
        self.assertEqual(sheet.infos[0].count, 20, "旧词那 20 行都算在这一句里")
        self.assertEqual(sheet.problems, [])
        self.assertEqual(sheet.behind(date(2026, 12, 7)), [])
        self.assertEqual(sheet.behind(date(2026, 12, 13)), [("DEMO", date(2026, 12, 7))])

    def test_spaces_and_letter_case_do_not_make_another_word(self):
        """第二周把「示例丁」打成「示例 丁」、把「AB示例词」打成「ab示例词」：还是那个词，不占第 6 个、不被扔掉，
        也不说「超过 5 个」。页面上按第一次贴的写法列。"""
        first = ["示例甲", "示例乙", "示例丙", "示例丁", "AB示例词"]
        second = ["示例甲", "示例乙", "示例丙", "示例 丁", "ab示例词"]
        rows = ([row(f"2026-12-0{d}", "50", metric=f"品类：{w}") for d in range(1, 4) for w in first]
                + [row(f"2026-12-0{d}", "60", metric=f"品类：{w}") for d in range(4, 8) for w in second])
        sheet = pc.sheet(rows, LABELS, TODAY)
        self.assertEqual(sheet.infos, [])
        self.assertEqual([s.metric for s in sheet.series], [f"品类：{w}" for w in first])
        for s in sheet.series:
            self.assertEqual(s.filled_to, date(2026, 12, 7), s.metric)
        self.assertEqual(sheet.behind(date(2026, 12, 13)), [("DEMO", date(2026, 12, 7))])
        self.assertEqual(pc.word_key("Ab 示例词"), pc.word_key("AB示例词"))
        self.assertNotEqual(pc.word_key("示例丁"), pc.word_key("示例丁戊"))

    def test_the_same_word_twice_on_a_day_in_two_spellings_is_one_day(self):
        sheet = pc.sheet([row("2026-12-01", "50", metric="品类：AB示例词", rid="recA"),
                          row("2026-12-01", "50", metric="品类：ab 示例词", rid="recB")], LABELS, TODAY)
        self.assertEqual([s.metric for s in sheet.series], ["品类：AB示例词"])
        self.assertEqual([i.key for i in sheet.infos], ["dup_same"])

    def test_words_are_counted_per_code(self):
        rows = ([row("2026-12-01", "50", metric=f"品类：词{i}") for i in range(1, 6)]
                + [row("2026-12-01", "50", code="ZETA", metric=f"品类：词{i}") for i in range(6, 11)])
        sheet = pc.sheet(rows, LABELS, TODAY)
        self.assertEqual(len(sheet.series), 10)
        self.assertEqual(sheet.infos, [])

    def test_period_name(self):
        for label, name in (("DEMO_phase2", "第二期"), ("DEMO-phase 02", "第二期"), ("demo phase1", "第一期"),
                            ("DEMO_PHASE10", "第十期"), ("DEMO_phase12", "第十二期"), ("DEMO_phase20", "第二十期"),
                            ("DEMO_phase21", "本期"), ("DEMO_phase0", "本期"), ("DEMO", "本期"),
                            ("DEMO_phase2_x", "本期")):
            self.assertEqual(pc.period_name(label), name, label)


class TestDuplicates(unittest.TestCase):
    def test_same_value_twice_uses_one_and_says_so(self):
        sheet = pc.sheet([row("2026-12-07", "1,234", rid="recA"), row("2026-12-07", "1234", rid="recB")],
                         LABELS, TODAY)
        self.assertEqual(sheet.series[0].days[date(2026, 12, 7)].value.value, 1234)
        self.assertEqual(sheet.problems, [])
        self.assertEqual([i.text for i in sheet.infos], ["1 处同一天两行、数一样，可以删掉一行"])

    def test_different_values_mean_the_day_is_not_counted(self):
        sheet = pc.sheet([row("2026-12-06", "120"),
                          row("2026-12-07", "1,234", rid="recA"), row("2026-12-07", "1,250", rid="recB")],
                         LABELS, TODAY)
        self.assertEqual(list(sheet.series[0].days), [date(2026, 12, 6)])
        self.assertEqual(len(sheet.problems), 1)
        problem = sheet.problems[0]
        self.assertEqual(problem.text, "12-07 品牌词合计 有 2 行：1,234 / 1,250，对不上，没算；删掉错的那行")
        self.assertEqual(problem.record_ids, ["recA", "recB"])
        self.assertEqual(sheet.problem_count, 2)

    def test_a_dash_and_less_than_100_read_the_same(self):
        """「-」和「<100」都是 0～99（docs/表结构.md §七）：算同一天两行一样，用一行。"""
        sheet = pc.sheet([row("2026-12-07", "-", rid="recA"), row("2026-12-07", "<100", rid="recB")],
                         LABELS, TODAY)
        day = sheet.series[0].days[date(2026, 12, 7)]
        self.assertEqual((day.value.value, day.value.hi, day.record_id), (None, 99, "recA"))
        self.assertEqual(sheet.problems, [])
        self.assertEqual([i.text for i in sheet.infos], ["1 处同一天两行、数一样，可以删掉一行"])

    def test_a_dash_and_a_smaller_bound_disagree(self):
        sheet = pc.sheet([row("2026-12-07", "-", rid="recA"), row("2026-12-07", "<50", rid="recB")],
                         LABELS, TODAY)
        self.assertEqual(sheet.series, [])
        self.assertIn("有 2 行：- / <50，对不上", sheet.problems[0].text)

    def test_a_dash_and_a_number_disagree(self):
        for number in ("99", "0"):
            with self.subTest(number=number):
                sheet = pc.sheet([row("2026-12-07", number, rid="recA"), row("2026-12-07", "-", rid="recB")],
                                 LABELS, TODAY)
                self.assertEqual(sheet.series, [])
                self.assertIn(f"有 2 行：{number} / -，对不上", sheet.problems[0].text)

    def test_a_screenshot_dash_yields_to_a_back_office_number(self):
        sheet = pc.sheet([row("2026-12-07", "-", source="截图读数", rid="recS"),
                          row("2026-12-07", "120", rid="recA")], LABELS, TODAY)
        self.assertEqual(sheet.series[0].days[date(2026, 12, 7)].record_id, "recA")
        self.assertEqual([i.text for i in sheet.infos], ["1 天截图读数让位给后台原数"])

    def test_the_back_office_value_beats_a_screenshot_reading(self):
        sheet = pc.sheet([row("2026-12-07", "118", source="截图读数", rid="recS"),
                          row("2026-12-07", "1,234", rid="recA"),
                          row("2026-12-08", "90", source="截图", rid="recS2"),
                          row("2026-12-08", "88", source="", rid="recB")], LABELS, TODAY)
        series = sheet.series[0]
        self.assertEqual(series.days[date(2026, 12, 7)].value.value, 1234)
        self.assertFalse(series.days[date(2026, 12, 7)].screenshot)
        self.assertEqual(series.days[date(2026, 12, 8)].record_id, "recB")
        self.assertEqual(sheet.problems, [])
        self.assertEqual([i.text for i in sheet.infos], ["2 天截图读数让位给后台原数"])

    def test_two_back_office_values_that_disagree_are_a_problem_even_with_a_screenshot(self):
        sheet = pc.sheet([row("2026-12-07", "118", source="截图读数"), row("2026-12-07", "120"),
                          row("2026-12-07", "121")], LABELS, TODAY)
        self.assertEqual(sheet.series, [])
        self.assertEqual(sheet.problems[0].text,
                         "12-07 品牌词合计 有 3 行：118 / 120 / 121，对不上，没算；删掉错的那行")

    def test_only_screenshot_readings_that_disagree_are_a_problem(self):
        sheet = pc.sheet([row("2026-12-07", "118", source="截图读数"),
                          row("2026-12-07", "120", source="截图读数")], LABELS, TODAY)
        self.assertEqual(sheet.series, [])
        self.assertEqual(len(sheet.problems), 1)

    def test_the_result_does_not_depend_on_row_order(self):
        rows = [row("2026-12-07", "118", source="截图读数", rid="recS"), row("2026-12-07", "120", rid="recA")]
        one = pc.sheet(rows, LABELS, TODAY).series[0].days[date(2026, 12, 7)]
        two = pc.sheet(list(reversed(rows)), LABELS, TODAY).series[0].days[date(2026, 12, 7)]
        self.assertEqual(one, two)


class TestSheet(unittest.TestCase):
    def test_rows_that_cannot_be_used_are_listed_once_each(self):
        rows = [row("12-07", "120", rid="r1"), row("2026-12-14", "120", rid="r2"),
                row("2026-05-01", "120", rid="r3"), row("2026-12-01", "", rid="r4"),
                row("2026-12-02", "约120", rid="r5"), row("2026-12-03", "120", code="", rid="r6"),
                row("2026-12-04", "120", rid="ok")]
        sheet = pc.sheet(rows, LABELS, TODAY)
        self.assertEqual([i.key for i in sheet.problems],
                         ["date_bad", "date_future", "date_early", "raw_empty", "raw_bad", "code_empty"])
        self.assertEqual(sheet.problems[0].where, ["12-07"], "看不懂的日期照原文指出来")
        self.assertEqual(sheet.problems[3].where, ["12-01"])
        self.assertEqual(sheet.problem_count, 6)
        self.assertEqual(list(sheet.series[0].days), [date(2026, 12, 4)])

    def test_blank_rows_are_ignored_silently(self):
        sheet = pc.sheet([row("", "", code="", metric=""), {"record_id": "recE"},
                          row(" ", " ", code=" ", metric=" ", source="截图读数"),
                          row("2026-12-04", "120")], LABELS, TODAY)
        self.assertEqual((sheet.rows, sheet.blank), (4, 3))
        self.assertEqual(sheet.problems, [])
        self.assertEqual(len(sheet.series), 1)

    def test_problem_groups_keep_three_dates_and_three_links(self):
        rows = [row(f"2026-12-0{i}", "?", rid=f"rec{i}") for i in range(1, 6)]
        problem = pc.sheet(rows, LABELS, TODAY).problems[0]
        self.assertEqual(problem.count, 5)
        self.assertEqual(problem.where, ["12-01", "12-02", "12-03"])
        self.assertEqual(problem.record_ids, ["rec1", "rec2", "rec3"])

    def test_filled_to_gaps_and_screenshots(self):
        present = [d for d in days(date(2026, 11, 1), 43)
                   if d not in {date(2026, 11, 3), date(2026, 11, 10), date(2026, 11, 11),
                                date(2026, 11, 20), date(2026, 12, 1), date(2026, 12, 2),
                                date(2026, 12, 3), date(2026, 12, 4), date(2026, 12, 5),
                                date(2026, 12, 6)}]
        rows = [row(d.isoformat(), "95", source="截图读数" if d.month == 11 else "") for d in present]
        rows += [row(d.isoformat(), "40", metric="品类：词甲") for d in days(date(2026, 12, 7), 7)]
        sheet = pc.sheet(rows, LABELS, TODAY)
        brand, word = sheet.series
        self.assertEqual((brand.metric, word.metric), ("品牌词合计", "品类：词甲"))
        self.assertEqual(sheet.filled_to(), {"DEMO": {"品牌词合计": date(2026, 12, 13),
                                                     "品类：词甲": date(2026, 12, 13)}})
        self.assertEqual(brand.gaps()[0], (date(2026, 12, 1), date(2026, 12, 6)))
        self.assertEqual(pc.gap_text(brand), "12-01～12-06（6 天）、11-20、11-10～11-11（2 天）…共 10 天")
        self.assertEqual(pc.gap_text(word), "没有")
        self.assertEqual(pc.screenshot_text(brand), f"{len(present)} 天里 {len(present) - 7} 天")
        self.assertEqual(pc.screenshot_text(word), "没有")

    def test_the_first_paste_in_two_pulls_reads_as_one_stretch(self):
        """聚光一次最多拉 90 天：第一次 2026-09-01～12-13（104 天）分两次拉（09-01～11-29、11-30～12-13），
        贴进同一张表。就是多几行：哪一次先贴都一样，填到 12-13、一天不缺、没有要改的。两次拉重了一天
        （同一个数）也只是提醒，不算要改。"""
        first = [row(d.isoformat(), "95") for d in days(date(2026, 9, 1), 90)]
        second = [row(d.isoformat(), "95") for d in days(date(2026, 11, 30), 14)]
        self.assertEqual((first[-1][pc.COL_DATE], second[0][pc.COL_DATE]), ("2026-11-29", "2026-11-30"))
        for rows in (first + second, second + first):
            sheet = pc.sheet(rows, LABELS, TODAY)
            brand = sheet.series[0]
            self.assertEqual(sheet.problems, [])
            self.assertEqual((brand.first, brand.filled_to, len(brand.days)),
                             (date(2026, 9, 1), date(2026, 12, 13), 104))
            self.assertEqual(brand.gaps(), [])
        again = [row("2026-11-29", "95", rid="recAGAIN")]
        sheet = pc.sheet(first + again + second, LABELS, TODAY)
        self.assertEqual((sheet.problems, len(sheet.series[0].days)), ([], 104))
        self.assertEqual([i.key for i in sheet.infos], ["dup_same"])

    def test_three_ranges_are_not_cut(self):
        rows = [row(d.isoformat(), "95") for d in days(date(2026, 12, 1), 13)
                if d.day not in (3, 6, 7)]
        self.assertEqual(pc.gap_text(pc.sheet(rows, LABELS, TODAY).series[0]),
                         "12-06～12-07（2 天）、12-03")

    def test_series_follow_the_panel_order_brand_first(self):
        rows = [row("2026-12-01", "9", code="ZETA"), row("2026-12-01", "9", metric="品类：词乙"),
                row("2026-12-01", "9"), row("2026-12-01", "9", metric="品类：词甲")]
        sheet = pc.sheet(rows, LABELS, TODAY)
        self.assertEqual([(s.code, s.metric) for s in sheet.series],
                         [("DEMO", "品牌词合计"), ("DEMO", "品类：词乙"), ("DEMO", "品类：词甲"),
                          ("ZETA", "品牌词合计")])

    def test_behind(self):
        rows = ([row(d.isoformat(), "9") for d in days(date(2026, 12, 1), 13)]
                + [row(d.isoformat(), "9", code="ZETA") for d in days(date(2026, 12, 1), 6)])
        sheet = pc.sheet(rows, LABELS, TODAY)
        self.assertEqual(sheet.behind(date(2026, 12, 13)), [("ZETA", date(2026, 12, 6))])
        self.assertEqual(sheet.behind(date(2026, 12, 6)), [])


class TestBehindWithWordsThatStopped(unittest.TestCase):
    """品类词换了（策略后来点名了别的词、改了写法）：旧词那几行留着，不再拖着「该贴到」那句。"""

    def rows(self, brand_to=date(2026, 12, 13), word_to=date(2026, 12, 13)):
        start = date(2026, 11, 9)
        out = [row(d.isoformat(), "120") for d in days(start, (brand_to - start).days + 1)]
        out += [row(d.isoformat(), "40", metric="品类：词甲")
                for d in days(start, (word_to - start).days + 1)]
        out += [row(d.isoformat(), "30", metric="品类：词丙") for d in days(start, 14)]  # 到 11-22 就不贴了
        out += [row(d.isoformat(), "35", metric="品类：词丁")
                for d in days(date(2026, 11, 23), (word_to - date(2026, 11, 23)).days + 1)]
        return out

    def test_a_word_no_longer_pasted_does_not_make_the_code_late(self):
        sheet = pc.sheet(self.rows(), LABELS, TODAY)
        self.assertEqual(sheet.filled_to()["DEMO"]["品类：词丙"], date(2026, 11, 22), "旧词照旧列着")
        self.assertEqual(sheet.behind(date(2026, 12, 13)), [])

    def test_the_brand_total_one_week_short_is_still_late(self):
        sheet = pc.sheet(self.rows(brand_to=date(2026, 12, 6)), LABELS, TODAY)
        self.assertEqual(sheet.behind(date(2026, 12, 13)), [("DEMO", date(2026, 12, 6))])

    def test_a_word_missing_only_this_week_is_still_late(self):
        sheet = pc.sheet(self.rows(word_to=date(2026, 12, 6)), LABELS, TODAY)
        self.assertEqual(sheet.behind(date(2026, 12, 13)), [("DEMO", date(2026, 12, 6))])

    def test_without_a_brand_total_the_newest_word_sets_the_mark(self):
        rows = ([row(d.isoformat(), "40", code="ZETA", metric="品类：词甲") for d in days(date(2026, 11, 9), 35)]
                + [row(d.isoformat(), "30", code="ZETA", metric="品类：词丙") for d in days(date(2026, 11, 9), 14)])
        sheet = pc.sheet(rows, LABELS, TODAY)
        self.assertEqual(sheet.behind(date(2026, 12, 13)), [])
        self.assertEqual(sheet.behind(date(2026, 12, 20)), [("ZETA", date(2026, 12, 13))])


class TestClosedCodes(unittest.TestCase):
    """整个项目结案、表在面板上停用了：那个代号的行是对的历史，不算要改。"""

    def test_rows_of_a_code_whose_tables_are_all_closed_are_kept_quietly(self):
        rows = ([row(d.isoformat(), "120") for d in days(date(2026, 12, 1), 6)]
                + [row("12-07", "很多", rid="recOLD")]
                + [row(d.isoformat(), "90", code="ZETA") for d in days(date(2026, 12, 1), 6)])
        sheet = pc.sheet(rows, ["ZETA_phase1"], TODAY, closed=["DEMO_phase2", "DEMO_phase1"])
        self.assertEqual(sheet.problems, [])
        self.assertEqual(sheet.problem_count, 0)
        self.assertEqual([(i.text, i.count, i.where, i.record_ids, i.counted) for i in sheet.infos],
                         [("项目代号「DEMO」的表都停用了（结案）：这几行留着，不用、不算错", 7, [], [], False)])
        self.assertEqual([s.code for s in sheet.series], ["ZETA"])
        self.assertEqual(list(sheet.codes), ["ZETA"], "停用的代号不列进「项目代号写」")
        self.assertEqual(sheet.behind(date(2026, 12, 6)), [])

    def test_a_code_with_one_table_still_on_is_an_ordinary_code(self):
        rows = [row("2026-12-01", "120")]
        sheet = pc.sheet(rows, ["DEMO_phase3"], TODAY, closed=["DEMO_phase2"])
        self.assertEqual(sheet.infos, [])
        self.assertEqual([s.code for s in sheet.series], ["DEMO"])

    def test_an_unknown_code_is_still_a_problem(self):
        sheet = pc.sheet([row("2026-12-01", "120", code="QQ")], ["ZETA"], TODAY, closed=["DEMO_phase2"])
        self.assertEqual([i.text for i in sheet.problems], ["项目代号「QQ」面板上没有：写上面列出的代号"])


class TestExpectedTo(unittest.TestCase):
    def test_monday_before_noon_is_the_sunday_eight_days_back(self):
        self.assertEqual(pc.expected_to(ms(2026, 12, 14, 11, 59)), date(2026, 12, 6))
        self.assertFalse(pc.monday_after_noon(ms(2026, 12, 14, 11, 59)))

    def test_monday_noon_is_yesterday(self):
        self.assertEqual(pc.expected_to(ms(2026, 12, 14, 12, 0)), date(2026, 12, 13))
        self.assertTrue(pc.monday_after_noon(ms(2026, 12, 14, 12, 0)))

    def test_midweek_and_sunday(self):
        self.assertEqual(pc.expected_to(ms(2026, 12, 16, 9, 0)), date(2026, 12, 13))
        self.assertEqual(pc.expected_to(ms(2026, 12, 20, 23, 0)), date(2026, 12, 13))
        self.assertFalse(pc.monday_after_noon(ms(2026, 12, 16, 13, 0)))

    def test_it_is_beijing_time(self):
        # UTC 周一 03:30 = 北京周一 11:30：还没到中午。
        now = int(datetime(2026, 12, 14, 3, 30, tzinfo=timezone.utc).timestamp() * 1000)
        self.assertEqual(pc.expected_to(now), date(2026, 12, 6))
        now = int(datetime(2026, 12, 14, 4, 0, tzinfo=timezone.utc).timestamp() * 1000)
        self.assertEqual(pc.expected_to(now), date(2026, 12, 13))


# ---------------------------------------------------------------- 这一期做出来没有（PR-3b）

NOW = ms(2026, 12, 14, 15)                   # 北京时间周一 15:00：该贴到 12-13
NUM = re.compile(r"[0-9]{2}-[0-9]{2}|[0-9]+")

# 编的金样例（不是哪个客户的数）：DEMO_phase2 执行期 11-10～12-09，三个 10 天合计 1150 / 1105 / 1060；
# 开始前 7 天 11-03～11-09 合计 887；DEMO_phase1 执行期 09-01～10-31 每天都有，合计 9200。
PHASE1 = [150] * 60 + [200]
BASE7 = [127] * 6 + [125]
PERIOD = [115] * 10 + [110] * 9 + [115] + [106] * 10
AFTER = [120, 118, 119, 121]                 # 12-10～12-13：执行期以后，不算
GOLDEN = "没拉起来：第二期日均 111，比开始前 7 天（127）低 13%，比第一期（151）低 27%。"


def series_rows(start: date, values, code="DEMO", metric="品牌词合计", source=""):
    return [row((start + timedelta(days=i)).isoformat(), str(v), code=code, metric=metric, source=source)
            for i, v in enumerate(values)]


def golden_rows():
    return (series_rows(date(2026, 9, 1), PHASE1) + series_rows(date(2026, 11, 3), BASE7)
            + series_rows(date(2026, 11, 10), PERIOD) + series_rows(date(2026, 12, 10), AFTER))


def snapshot(rows, periods, *, state="ready", **kw):
    raw = {"at": 1, "periods": {t: {"from": a, "to": b} for t, (a, b) in periods.items()}}
    return manual_numbers.Snapshot(state=state, rows=tuple(rows), periods_raw=raw,
                                   read_at=kw.pop("read_at", 1_796_000_000.5), row_count=len(rows), **kw)


def post(n, day: date, *, tags=()):
    return summary.ReportRow(
        record_id=f"recP{n}", post_key=f"xhs:{n}", last_checked_ms=NOW - 3_600_000,
        successfully_checked=True, negative_found=False, negative_digest_count=None,
        negative_count_lower_bound=False, tags=list(tags), refresh_status="正常", platform="xhs",
        publish_ms=ms(day.year, day.month, day.day, 12))


def table(label, table_id, posts=(), **flags):
    snap = summary.ProjectSnapshot(label=label, app_token="bascDEMO", table_id=table_id,
                                   table_url=f"https://example.invalid/base/bascDEMO?table={table_id}",
                                   report_rows=list(posts))
    for name, value in flags.items():
        setattr(snap, name, value)
    return snap


def scene(rows, periods, *, tables=(("DEMO_phase2", "tblP2"),), shown=None, vs=None, now=NOW,
          state="ready", **kw):
    """一个面板：tables 是面板上的表（面板顺序）；shown 是策略面板项目条上的（不给 = 全部）。"""
    ov = summary.Overview(projects=[t if isinstance(t, summary.ProjectSnapshot) else table(*t)
                                    for t in tables])
    ids = shown if shown is not None else [p.table_id for p in ov.projects]
    strip = [SimpleNamespace(table_id=p.table_id, label=p.label) for p in ov.projects if p.table_id in ids]
    return pc.build(ov, Settings(), strip, snapshot(rows, periods, state=state, **kw), vs, now_ms=now)


def golden(**kw):
    return scene(golden_rows(), {"tblP1": ("2026-09-01", "2026-10-31"), "tblP2": ("2026-11-10", "2026-12-09")},
                 tables=(("DEMO_phase1", "tblP1"), ("DEMO_phase2", "tblP2")), shown=["tblP2"], **kw)


def only(result, table_id="tblP2"):
    return next(line for line in result.lines if line.table_id == table_id)


def card_text(line) -> str:
    return " ".join(f"{cl.main} {cl.small}" for card in pc.cards(line) for cl in card.lines)


def brand_series(values, start=date(2026, 11, 10)):
    rows = series_rows(start, values)
    return pc.sheet(rows, ["DEMO"], TODAY + timedelta(days=400)).series[0]


def part(values, start=date(2026, 11, 10), name="第二期"):
    series = brand_series(values, start)
    return pc.stretch(series, start, start + timedelta(days=len(values) - 1), name=name)


CONTROL = [100] * 7


def half_up_of(total, n):
    return pc.half_up(Fraction(total, n))


class TestPercentAndVerdict(unittest.TestCase):
    def check(self, values, word, pct):
        judged = pc.judge(part(values), part(CONTROL, date(2026, 11, 3), "开始前 7 天"))
        self.assertIsNone(judged.gate)
        self.assertEqual((judged.verdict, judged.pct), (word, pct), judged.ratio)
        self.assertIn(judged.verdict, pc.WORDS)
        return judged

    def test_boundaries_against_seven_days_of_100(self):
        self.assertEqual(self.check([110] * 10, "略有起色", "高 10%").ratio, Fraction(11, 10))
        self.assertEqual(self.check([110] * 99 + [109], "没拉起来", "高 9%").ratio, Fraction(10999, 10000))
        self.assertEqual(self.check([130] * 10, "拉起来了", "高 30%").ratio, Fraction(13, 10))
        self.assertEqual(self.check([130] * 99 + [129], "略有起色", "高 29%").ratio, Fraction(12999, 10000))
        self.assertEqual(self.check([100] * 10, "没拉起来", "持平").ratio, 1)
        self.assertEqual(self.check([99] * 5 + [100] * 5, "没拉起来", "低 1%").ratio, Fraction(199, 200))
        self.assertEqual(self.check([99] * 4 + [100] * 6, "没拉起来", "持平").ratio, Fraction(249, 250))

    def test_pct_text_floors_the_high_side_and_rounds_the_low_side(self):
        self.assertEqual(pc.pct_text(Fraction(23205, 26610)), "低 13%", "12.80 四舍五入是 13，截断会写 12")
        self.assertEqual(pc.pct_text(Fraction(3315 * 61, 30 * 9200)), "低 27%", "26.73 → 27")
        self.assertEqual(pc.pct_text(Fraction(1199, 1000)), "高 19%", "19.9 往下取整")
        self.assertEqual(pc.pct_text(Fraction(2, 1)), "高 100%")
        self.assertEqual(pc.pct_text(0), "低 100%")
        self.assertEqual(pc.pct_text(Fraction(1001, 1000)), "持平")

    def test_verdict_lines(self):
        self.assertEqual(pc.verdict(Fraction(109, 100)), "没拉起来")
        self.assertEqual(pc.verdict(Fraction(11, 10)), "略有起色")
        self.assertEqual(pc.verdict(Fraction(13, 10)), "拉起来了")
        self.assertEqual(pc.WORDS, ("没拉起来", "略有起色", "拉起来了"))

    def test_means_are_half_up(self):
        for value, shown in ((Fraction(221, 2), 111), (Fraction(887, 7), 127), (Fraction(9200, 61), 151),
                             (Fraction(5, 2), 3), (Fraction(349, 100), 3), (Fraction(7, 2), 4),
                             (Fraction(-5, 2), -3), (0, 0)):
            self.assertEqual(pc.half_up(value), shown, value)
        self.assertEqual(part([110, 111]).shown, 111, "110.5 → 111")

    def test_censored_days_never_enter_a_mean(self):
        piece = part([120, "-", "<100", 0, 140])
        self.assertEqual((piece.filled, piece.numeric, piece.censored), (5, 3, 2))
        self.assertEqual(piece.mean, Fraction(260, 3))
        self.assertEqual((piece.lo_mean, piece.hi_mean), (Fraction(260, 5), Fraction(260 + 99 + 99, 5)))
        self.assertTrue(piece.hi_is_99)
        self.assertFalse(part([120, "<50"]).hi_is_99)


class TestGolden(unittest.TestCase):
    def test_the_golden_sentence(self):
        result = golden()
        line = only(result)
        self.assertEqual(line.sentence, GOLDEN)
        self.assertEqual(line.verdict, "没拉起来")
        self.assertEqual(line.judgement.ratio, Fraction(3315 * 7, 887 * 30))
        self.assertEqual([s.mean for s in pc.segments(line)], [115, 111, 106])
        self.assertEqual(pc.segments_text(line), "第二期每 10 天：115、111、106")
        self.assertEqual(line.notes, [])
        self.assertEqual(line.suggestion, pc.SUGGESTION)

    def test_the_ended_first_phase_is_a_comparison_not_a_block(self):
        result = golden()
        self.assertEqual([line.table_id for line in result.lines], ["tblP2"])
        comp = only(result).comparisons[0]
        self.assertEqual((comp.source, comp.table_id, comp.stretch.name, comp.stretch.shown, comp.pct,
                          comp.in_sentence), ("table", "tblP1", "第一期", 151, "低 27%", True))

    def test_the_cards(self):
        line = only(golden())
        index, posts = pc.cards(line)
        self.assertEqual(index.title, "搜索指数日均")
        self.assertEqual([(cl.main, cl.small) for cl in index.lines], [
            ("第二期 111", "11-10～12-09 · 30 天有数"),
            ("开始前 7 天 127", "11-03～11-09 · 第二期低 13%"),
            ("第一期 151", "09-01～10-31 · 第二期低 27%"),
            ("第二期每 10 天：115、111、106", ""),
        ])
        self.assertEqual(posts.title, "本期帖子")
        self.assertEqual([(cl.main, cl.small) for cl in posts.lines],
                         [("发 0 篇 · 爆 0 篇", "和流量看板这一期那一格同一个数"), ("投流记录待核实", "")])

    def test_the_period_stops_at_its_end_even_when_filled_further(self):
        line = only(golden())
        self.assertEqual((line.stretch.start, line.stretch.end), (date(2026, 11, 10), date(2026, 12, 9)))
        self.assertEqual(line.filled_to, date(2026, 12, 13))
        self.assertTrue(line.ended)
        self.assertIsNone(line.running_day)
        self.assertEqual(pc.chart_span(line), (date(2026, 9, 1), date(2026, 12, 13)))

    def test_day_rows_say_where_each_day_counts(self):
        rows = {d.day: d for d in pc.day_rows(only(golden()))}
        self.assertEqual(len(rows), 61 + 7 + 30 + 4)
        self.assertEqual((rows[date(2026, 9, 1)].where, rows[date(2026, 9, 1)].where_name), ("comparison", "第一期"))
        self.assertEqual((rows[date(2026, 11, 9)].where, rows[date(2026, 11, 9)].raw), ("baseline", "125"))
        self.assertEqual(rows[date(2026, 11, 10)].where_name, "第二期")
        self.assertEqual(rows[date(2026, 12, 10)].where, "")

    def test_bands(self):
        kinds = [(kind, piece.name) for kind, piece in pc.bands(only(golden()))]
        self.assertEqual(kinds, [("ctl", "第一期"), ("ctl", "开始前 7 天"), ("per", "第二期")])


def gate_line(rows, period=("2026-11-10", "2026-12-09"), **kw):
    return only(scene(rows, {"tblP2": period}, **kw))


def base_rows(values=BASE7, start=date(2026, 11, 3)):
    return series_rows(start, values)


class TestGates(unittest.TestCase):
    def test_g1_with_a_period_only_counts_posts(self):
        posts = [post(1, date(2026, 11, 12), tags=["爆贴"]), post(2, date(2026, 11, 20), tags=["大爆"]),
                 post(3, date(2026, 12, 1)), post(4, date(2026, 10, 1))]
        line = gate_line(series_rows(date(2026, 11, 10), [50] * 10, code="ZETA"),
                         tables=(table("DEMO_phase2", "tblP2", posts), ("ZETA", "tblZ")), shown=["tblP2"])
        self.assertEqual(line.gate, "G1")
        self.assertEqual(line.sentence, "搜索指数没贴，只看帖：第二期 3 篇、爆 2 篇。")
        self.assertIsNone(line.verdict)
        self.assertEqual(line.suggestion, "")

    def test_g1_without_a_period(self):
        posts = [post(1, date(2026, 12, 1), tags=["爆贴"]), post(2, date(2026, 12, 2)), post(3, date(2026, 10, 1))]
        result = scene([], {}, tables=(table("DEMO_phase2", "tblP2", posts),))
        line = only(result)
        self.assertEqual(line.sentence, "搜索指数没贴，只看帖：最近 30 天 2 篇、爆 1 篇；执行期没设。")
        self.assertIn("最近 30 天", card_text(line))

    def test_g1_unknown_tags_and_unread_tables(self):
        posts = [post(1, date(2026, 11, 12), tags=["爆贴"])]
        line = gate_line([], tables=(table("DEMO_phase2", "tblP2", posts, report_tags_available=False),))
        self.assertEqual(line.sentence, "搜索指数没贴，只看帖：第二期 1 篇、爆几篇待核实。")
        self.assertIn("发 1 篇 · 爆几篇待核实", card_text(line))
        line = gate_line([], tables=(table("DEMO_phase2", "tblP2", posts, error="读表失败"),))
        self.assertEqual(line.sentence, "搜索指数没贴，只看帖：第二期的帖子数待核实。")
        self.assertIsNone(line.posts)

    def test_g2_no_start_date(self):
        rows = series_rows(date(2026, 12, 1), [100] * 13)
        for periods in ({}, {"tblP2": ("", "2026-12-31")}):
            with self.subTest(periods=periods):
                line = only(scene(rows, periods))
                self.assertEqual(line.gate, "G2")
                # 12-13 夜（按建议）：执行期由监控投流填，策略这边只说告诉谁。
                self.assertEqual(line.sentence, "执行期没设开始日期，判不了：告诉监控投流去流量看板填。"
                                                 "搜索指数填到 12-13。")
                self.assertEqual(pc.chart_span(line), (date(2026, 12, 1), date(2026, 12, 13)))

    def test_g3_baseline_short(self):
        line = gate_line(base_rows([127] * 6) + series_rows(date(2026, 11, 10), PERIOD))
        self.assertEqual(line.gate, "G3")
        self.assertEqual(line.sentence, "不下判断：开始前 7 天（11-03～11-09）只有 6 天有数（要 7 天）。"
                                         "第二期日均 111，开始前 7 天那 6 天日均 127。")

    def test_g3_baseline_empty(self):
        line = gate_line(series_rows(date(2026, 11, 10), PERIOD))
        self.assertEqual(line.sentence, "不下判断：开始前 7 天（11-03～11-09）没贴数。第二期日均 111。")

    def test_g4_period_short_while_running(self):
        rows = series_rows(date(2026, 12, 1), [127] * 7) + series_rows(date(2026, 12, 8), [111] * 6)
        line = gate_line(rows, ("2026-12-08", ""))
        self.assertEqual(line.gate, "G4")
        self.assertEqual(line.running_day, 7)
        self.assertEqual(line.sentence, "第 7 天，搜索指数填到 12-13，不下判断：第二期才 6 天有数（要 7 天）。"
                                         "日均 111，开始前 7 天日均 127。")

    def test_g5_not_robust_gives_no_verdict(self):
        rows = (base_rows([100] * 5 + ["-", "-"])
                + series_rows(date(2026, 11, 10), [112] * 8 + ["<100", "<100"]))
        line = gate_line(rows, ("2026-11-10", "2026-11-19"))
        self.assertEqual((line.gate, line.judgement.why, line.verdict), ("G5", "split", None))
        self.assertEqual(line.sentence, "不下判断：有 4 天聚光只显示「<100」「-」，这几天按 0 算和按 99 算结论不一样。"
                                         "第二期日均 112（没算这 2 天），开始前 7 天日均 100（没算这 2 天）。")
        self.assertEqual(line.notes, [])
        self.assertEqual(line.suggestion, "")
        self.assertIn("把「<100」「-」那 4 天按 0～99 算：第二期日均 90～109，开始前 7 天日均 71～100",
                      card_text(line))

    def test_g5_with_a_bound_other_than_99_says_the_shown_bound(self):
        # 「<50」的上限是 49：句子、卡片都写「显示的上限」，汉字连着写（不像「按 99 算」那样两边空格）。
        rows = (base_rows([100] * 5 + ["<50", "<50"])
                + series_rows(date(2026, 11, 10), [112] * 8 + ["<50", "<50"]))
        line = gate_line(rows, ("2026-11-10", "2026-11-19"))
        self.assertEqual((line.gate, line.judgement.why), ("G5", "split"))
        self.assertEqual(line.sentence, "不下判断：有 4 天聚光只显示「<100」「-」，这几天按 0 算和按显示的上限算结论不一样。"
                                         "第二期日均 112（没算这 2 天），开始前 7 天日均 100（没算这 2 天）。")
        self.assertIn("把「<100」「-」那 4 天按 0 到显示的上限算：第二期日均 90～99，开始前 7 天日均 71～85",
                      card_text(line))

    def test_g5_robust_censored_days_give_a_verdict_and_the_note(self):
        rows = base_rows(CONTROL) + series_rows(date(2026, 11, 10), [300] * 28 + ["-", "<100"])
        line = gate_line(rows)
        self.assertIsNone(line.gate)
        self.assertEqual(line.sentence, "拉起来了：第二期日均 300，比开始前 7 天（100）高 200%。")
        self.assertEqual(line.notes, ["另有 2 天聚光只显示「<100」「-」，没算进日均，日均偏高。"])
        self.assertIn("把「<100」「-」那 2 天按 0～99 算：第二期日均 280～287", card_text(line))

    def test_g5_a_stretch_with_no_number(self):
        line = gate_line(base_rows(["-"] * 7) + series_rows(date(2026, 11, 10), PERIOD))
        self.assertEqual((line.gate, line.judgement.why), ("G5", "zero"))
        self.assertEqual(line.sentence, "不下判断：开始前 7 天聚光都只显示「<100」「-」，算不出日均。第二期日均 111。")
        line = gate_line(base_rows() + series_rows(date(2026, 11, 10), ["<100"] * 30))
        self.assertEqual(line.sentence, "不下判断：第二期聚光都只显示「<100」「-」，算不出日均。开始前 7 天日均 127。")

    def test_g6_baseline_zero_does_not_divide_by_zero(self):
        line = gate_line(base_rows([0] * 7) + series_rows(date(2026, 11, 10), [12] * 30))
        self.assertEqual(line.gate, "G6")
        self.assertEqual(line.sentence, "不下判断：开始前 7 天日均是 0，没法比。第二期日均 12。")
        self.assertIsNone(line.judgement.ratio)

    def test_gates_go_in_order(self):
        # 开始前 7 天也不够、本期也不够：先说开始前 7 天（G3）。
        line = gate_line(base_rows([127] * 3) + series_rows(date(2026, 11, 10), [111] * 3))
        self.assertEqual(line.gate, "G3")
        self.assertEqual(pc.judge(None, None, pasted=False).gate, "G1")
        self.assertEqual(pc.judge(None, None).gate, "G2")


class TestPrefixes(unittest.TestCase):
    ROWS = series_rows(date(2026, 11, 19), [90] * 7, code="ZETA") + series_rows(date(2026, 11, 26), [108] * 18,
                                                                               code="ZETA")

    def running(self, end):
        return only(scene(self.ROWS, {"tblZ": ("2026-11-26", end)}, tables=(("ZETA_phase3", "tblZ"),)), "tblZ")

    def test_running_without_an_end(self):
        line = self.running("")
        self.assertEqual(line.sentence, "第 19 天，搜索指数填到 12-13，略有起色：第三期日均 108，比开始前 7 天（90）高 20%。")
        self.assertFalse(line.ended)
        self.assertEqual(line.running_day, 19)
        self.assertIn("今天第 19 天", card_text(line))

    def test_running_until_an_end_not_yet_reached(self):
        for end in ("2026-12-31", "2026-12-14"):
            with self.subTest(end=end):
                line = self.running(end)
                self.assertTrue(line.sentence.startswith("第 19 天，搜索指数填到 12-13，略有起色："), line.sentence)
                self.assertIn(f"执行期到 {end[5:]}", card_text(line))

    def test_ended_with_nothing_in_the_period(self):
        line = gate_line(series_rows(date(2026, 10, 27), [127] * 10))
        self.assertEqual(line.sentence, "已结束（12-09），搜索指数填到 11-05，先按填到的算，"
                                         "不下判断：开始前 7 天（11-03～11-09）只有 3 天有数（要 7 天）。"
                                         "第二期没贴数，开始前 7 天那 3 天日均 127。")
        self.assertIn("11-10 开始 · 搜索指数填到 11-05 · 执行期到 12-09", card_text(line))

    def test_ended_but_filled_short(self):
        rows = base_rows() + series_rows(date(2026, 11, 10), PERIOD[:26])
        line = gate_line(rows)
        self.assertEqual(line.sentence, "已结束（12-09），搜索指数填到 12-05，先按填到的算，"
                                         "没拉起来：第二期日均 111，比开始前 7 天（127）低 12%。")

    def test_not_started_yet(self):
        rows = series_rows(date(2026, 12, 6), [127] * 8)
        line = gate_line(rows, ("2026-12-20", ""))
        self.assertIsNone(line.running_day)
        self.assertTrue(line.sentence.startswith("12-20 才开始，不下判断："), line.sentence)
        self.assertEqual(pc.chart_span(line)[1], date(2026, 12, 20))


class TestComparisons(unittest.TestCase):
    def test_the_latest_previous_table_of_the_same_code(self):
        rows = (series_rows(date(2026, 8, 1), [80] * 31) + series_rows(date(2026, 9, 10), [140] * 52)
                + base_rows() + series_rows(date(2026, 11, 10), PERIOD))
        periods = {"tbl1": ("2026-08-01", "2026-08-31"), "tbl2": ("2026-09-10", "2026-10-31"),
                   "tblX": ("2026-10-01", ""), "tbl3": ("2026-11-10", "2026-12-09")}
        result = scene(rows, periods, tables=(("DEMO_phase1", "tbl1"), ("DEMO_phase2", "tbl2"),
                                              ("DEMO-x", "tblX"), ("DEMO_phase3", "tbl3")),
                       shown=["tbl3"])
        self.assertEqual([line.table_id for line in result.lines], ["tblX", "tbl3"],
                         "结束了、下一张已经开始的不单独摆；没填结束日期的照摆")
        line = only(result, "tbl3")
        self.assertEqual([(c.table_id, c.stretch.name) for c in line.comparisons], [("tbl2", "第二期")])
        self.assertEqual(line.sentence, "没拉起来：第三期日均 111，比开始前 7 天（127）低 13%，比第二期（140）低 21%。")

    def test_the_baseline_overlapping_the_previous_phase_is_its_tail(self):
        # 第二期 09-10～11-05：09-10～11-02 每天 140，11-03～11-05 就是开始前 7 天的头 3 天（127）。
        rows = series_rows(date(2026, 9, 10), [140] * 54) + base_rows() + series_rows(date(2026, 11, 10), PERIOD)
        result = scene(rows, {"tbl2": ("2026-09-10", "2026-11-05"), "tbl3": ("2026-11-10", "2026-12-09")},
                       tables=(("DEMO_phase2", "tbl2"), ("DEMO_phase3", "tbl3")))
        line = only(result, "tbl3")
        self.assertEqual(line.tail, "第二期")
        self.assertEqual(line.baseline.name, "开始前 7 天（第二期的尾巴）")
        self.assertEqual(line.comparisons[0].stretch.shown, half_up_of(54 * 140 + 3 * 127, 57))
        self.assertEqual(line.sentence, "没拉起来：第三期日均 111，比开始前 7 天（第二期的尾巴，127）低 13%，"
                                         "比第二期（139）低 21%。")
        short = only(scene([r for r in rows if r[pc.COL_DATE] != "2026-11-09"],
                           {"tbl2": ("2026-09-10", "2026-11-05"), "tbl3": ("2026-11-10", "2026-12-09")},
                           tables=(("DEMO_phase2", "tbl2"), ("DEMO_phase3", "tbl3"))), "tbl3")
        self.assertTrue(short.sentence.startswith(
            "不下判断：开始前 7 天（第二期的尾巴，11-03～11-09）只有 6 天有数（要 7 天）。"), short.sentence)

    def test_no_tail_when_there_is_a_gap(self):
        line = only(golden())
        self.assertEqual((line.tail, line.baseline.name), ("", "开始前 7 天"))

    def test_a_shared_boundary_day_still_names_the_tail(self):
        # 第一期 09-01～11-10、第二期 11-10～12-09（共用 11-10 那天）：开始前 7 天整段在第一期里。
        rows = series_rows(date(2026, 9, 1), [150] * 63) + base_rows() + series_rows(date(2026, 11, 10), PERIOD)
        result = scene(rows, {"tblP1": ("2026-09-01", "2026-11-10"), "tblP2": ("2026-11-10", "2026-12-09")},
                       tables=(("DEMO_phase1", "tblP1"), ("DEMO_phase2", "tblP2")))
        line = only(result)
        self.assertEqual(line.baseline.name, "开始前 7 天（第一期的尾巴）")
        self.assertTrue(line.sentence.startswith(
            "没拉起来：第二期日均 111，比开始前 7 天（第一期的尾巴，127）低 13%"), line.sentence)

    def test_screenshot_days_are_counted_once_when_stretches_overlap(self):
        # 第二期 09-10～11-05 和开始前 7 天（11-03～11-09）重叠 3 天，两段全是截图读数：61 天，不是 57 + 7。
        rows = (series_rows(date(2026, 9, 10), [140] * 54, source="截图读数")
                + series_rows(date(2026, 11, 3), BASE7, source="截图读数")
                + series_rows(date(2026, 11, 10), PERIOD))
        result = scene(rows, {"tbl2": ("2026-09-10", "2026-11-05"), "tbl3": ("2026-11-10", "2026-12-09")},
                       tables=(("DEMO_phase2", "tbl2"), ("DEMO_phase3", "tbl3")))
        line = only(result, "tbl3")
        self.assertTrue(line.comparisons[0].in_sentence)
        self.assertEqual(line.notes, ["其中 61 天是截图读数，误差可能不小。"])

    def test_a_censored_comparison_moves_to_the_card(self):
        old = [150] * 45 + ["<100"] * 5
        rows = series_rows(date(2026, 9, 1), old) + base_rows() + series_rows(date(2026, 11, 10), PERIOD)
        result = scene(rows, {"tblP1": ("2026-09-01", "2026-10-20"), "tblP2": ("2026-11-10", "2026-12-09")},
                       tables=(("DEMO_phase1", "tblP1"), ("DEMO_phase2", "tblP2")))
        line = only(result)
        self.assertEqual(line.sentence, "没拉起来：第二期日均 111，比开始前 7 天（127）低 13%。")
        self.assertFalse(line.comparisons[0].in_sentence)
        self.assertIn("第一期 09-01～10-20：50 天里 5 天聚光只显示「<100」「-」，日均算不准，不比", card_text(line))

    def test_a_short_comparison_moves_to_the_card(self):
        rows = series_rows(date(2026, 10, 1), [150] * 4) + base_rows() + series_rows(date(2026, 11, 10), PERIOD)
        result = scene(rows, {"tblP1": ("2026-10-01", "2026-10-31"), "tblP2": ("2026-11-10", "2026-12-09")},
                       tables=(("DEMO_phase1", "tblP1"), ("DEMO_phase2", "tblP2")))
        self.assertIn("第一期 10-01～10-31：只有 4 天有数，不比", card_text(only(result)))
        self.assertNotIn("第一期", only(result).sentence)

    def test_comparisons_give_numbers_but_never_a_word_under_a_gate(self):
        rows = series_rows(date(2026, 9, 1), PHASE1) + base_rows([127] * 6) + series_rows(date(2026, 11, 10), PERIOD)
        result = scene(rows, {"tblP1": ("2026-09-01", "2026-10-31"), "tblP2": ("2026-11-10", "2026-12-09")},
                       tables=(("DEMO_phase1", "tblP1"), ("DEMO_phase2", "tblP2")))
        line = only(result)
        self.assertEqual(line.gate, "G3")
        self.assertNotIn("第一期", line.sentence)
        self.assertEqual(line.comparisons[0].pct, "低 27%", "数照算（/api 里有）")
        self.assertIn(("第一期 151", "09-01～10-31"),
                      [(cl.main, cl.small) for cl in pc.cards(line)[0].lines], "卡片上只给数，不比")


class TestVs(unittest.TestCase):
    PERIODS = {"tblP2": ("2026-11-10", "2026-12-09")}

    def run_vs(self, values, **kw):
        rows = series_rows(date(2026, 9, 1), PHASE1) + base_rows() + series_rows(date(2026, 11, 10), PERIOD)
        return scene(rows, self.PERIODS, vs={"vs": list(values)}, **kw)

    def test_a_valid_entry_with_a_name(self):
        result = self.run_vs(["tblP2:2026-10-01:2026-10-30:十月"])
        self.assertEqual(result.vs_problems, [])
        line = only(result)
        comp = line.comparisons[0]
        self.assertEqual((comp.source, comp.table_id, comp.stretch.name, comp.in_sentence),
                         ("url", "tblP2", "十月", True))
        self.assertEqual(line.sentence, "没拉起来：第二期日均 111，比开始前 7 天（127）低 13%，比十月（150）低 26%。")
        self.assertEqual(result.vs[0].text, "tblP2:2026-10-01:2026-10-30:十月")

    def test_a_valid_entry_without_a_name(self):
        line = only(self.run_vs(["tblP2：2026-10-01：2026-10-30"]))
        self.assertEqual(line.comparisons[0].stretch.name, "10-01～10-30")
        self.assertTrue(line.sentence.endswith("，比 10-01～10-30（150）低 26%。"), line.sentence)

    def test_entries_that_cannot_be_used(self):
        cases = {
            "tblP2:2026-10-01": "要写成 表ID:开始:结束[:名字]",
            "tblP2:2026-13-01:2026-10-30": "日期要写成 YYYY-MM-DD",
            "tblP2:2026-10-30:2026-10-01": "开始晚于结束",
            "tblP2:2026-11-20:2026-11-25": "和本期重叠",
            "tblP2:2026-12-01:2026-12-20": "和本期重叠",
            "tblNONE:2026-10-01:2026-10-30": "这一块没有这张表",
            "tblP2:2026-10-01:2026-10-30:一二三四五六七八九": "名字最多 8 个字",
        }
        for value, why in cases.items():
            with self.subTest(value=value):
                result = self.run_vs([value])
                self.assertEqual(result.vs_problems, [f"网址里的对照段用不了（第 1 段：{why}），没算"])
                self.assertEqual(only(result).comparisons, [])

    def test_at_most_three(self):
        values = [f"tblP2:2026-10-0{d}:2026-10-2{d}" for d in range(1, 5)]
        result = self.run_vs(values)
        self.assertEqual(len(only(result).comparisons), 3)
        self.assertEqual(result.vs_problems, ["网址里的对照段用不了（第 4 段：最多 3 段），没算"])
        self.assertEqual(pc.vs_links(result, only(result)), [], "3 段满了不再给「加」")

    def test_a_repeat_is_listed(self):
        result = self.run_vs(["tblP2:2026-10-01:2026-10-30", "tblP2:2026-10-01:2026-10-30:又一段"])
        self.assertEqual(result.vs_problems, ["网址里的对照段用不了（第 2 段：和前面一段重复），没算"])

    def test_another_tables_entry_does_not_leak(self):
        rows = (series_rows(date(2026, 9, 1), PHASE1) + base_rows() + series_rows(date(2026, 11, 10), PERIOD)
                + series_rows(date(2026, 10, 1), [60] * 70, code="ZETA"))
        result = scene(rows, {"tblP2": ("2026-11-10", "2026-12-09"), "tblZ": ("2026-11-10", "2026-12-09")},
                       tables=(("DEMO_phase2", "tblP2"), ("ZETA", "tblZ")),
                       vs={"vs": ["tblZ:2026-10-01:2026-10-30:十月"]})
        self.assertEqual(only(result).comparisons, [])
        self.assertEqual([c.stretch.name for c in only(result, "tblZ").comparisons], ["十月"])

    def test_parse_vs_takes_a_list_too(self):
        found, problems = pc.parse_vs(["tblA:2026-10-01:2026-10-30", " "], ["tblA"])
        self.assertEqual(problems, [])
        self.assertEqual([(e.start, e.end, e.index) for e in found["tblA"]],
                         [(date(2026, 10, 1), date(2026, 10, 30), 1)])
        self.assertEqual(pc.parse_vs(None, ["tblA"]), ({}, []))

    def test_the_add_links_keep_what_is_there(self):
        result = golden()
        self.assertEqual(pc.vs_links(result, only(result)), [
            ("加：开始前 30 天", "/strategy?vs=tblP2%3A2026-10-11%3A2026-11-09%3A%E5%BC%80%E5%A7%8B%E5%89%8D+30+%E5%A4%A9")])
        result = self.run_vs(["tblP2:2026-10-01:2026-10-30:十月"],
                             tables=(("DEMO_phase2", "tblP2"),))
        links = pc.vs_links(result, only(result))
        self.assertEqual(len(links), 1)
        self.assertTrue(links[0][1].startswith("/strategy?vs=tblP2%3A2026-10-01%3A2026-10-30%3A%E5%8D%81%E6%9C%88&vs="),
                        links[0][1])

    def test_no_same_length_link_when_it_is_the_baseline(self):
        # 本期 7 天：「开始前同样长 7 天」就是开始前 7 天，不给；手敲进网址的也不重复比。
        rows = series_rows(date(2026, 11, 1), [100] * 9) + series_rows(date(2026, 11, 10), [120] * 7)
        result = scene(rows, {"tblP2": ("2026-11-10", "2026-11-16")})
        self.assertEqual([text for text, _href in pc.vs_links(result, only(result))], ["加：开始前 30 天"])
        typed = scene(rows, {"tblP2": ("2026-11-10", "2026-11-16")},
                      vs={"vs": ["tblP2:2026-11-03:2026-11-09:开始前 7 天"]})
        self.assertEqual(only(typed).comparisons, [])
        self.assertEqual(only(typed).sentence.count("开始前 7 天"), 1, only(typed).sentence)

    def test_the_same_length_link(self):
        rows = series_rows(date(2026, 11, 1), [100] * 9) + series_rows(date(2026, 11, 10), [120] * 20)
        result = scene(rows, {"tblP2": ("2026-11-10", "2026-11-29")})
        texts = [text for text, _href in pc.vs_links(result, only(result))]
        self.assertEqual(texts, ["加：开始前 30 天", "加：开始前同样长 20 天"])
        added = scene(rows, {"tblP2": ("2026-11-10", "2026-11-29")},
                      vs={"vs": ["tblP2:2026-10-21:2026-11-09:开始前 20 天"]})
        self.assertEqual(only(added).comparisons[0].stretch.name, "开始前 20 天")


class TestPosts(unittest.TestCase):
    def overview(self, posts, **flags):
        return summary.Overview(projects=[table("DEMO_phase2", "tblP2", posts, **flags)])

    def test_posts_are_the_board_cells_for_that_period(self):
        posts = [post(1, date(2026, 11, 12), tags=["爆贴"]), post(2, date(2026, 11, 20), tags=["大爆", "爆贴"]),
                 post(3, date(2026, 12, 1), tags=["风控中"]), post(4, date(2026, 12, 9)),
                 post(5, date(2026, 12, 10), tags=["爆贴"])]
        periods = {"tblP2": ("2026-11-10", "2026-12-09")}
        ov = self.overview(posts)
        result = pc.build(ov, Settings(), ov.projects, snapshot([], periods), now_ms=NOW)
        cells = board.build(ov, Settings(), board.BoardQuery(per_project=True), now_ms=NOW,
                            periods=board.stored_periods(snapshot([], periods).periods_raw)).columns[0].cells
        line = only(result)
        self.assertEqual(line.posts, cells[board.CAT_ALL].count)
        self.assertEqual(line.hot, cells[board.CAT_HOT].count + cells[board.CAT_SUPER].count)
        self.assertEqual((line.posts, line.hot), (4, 2))

    def test_not_the_default_last_30_days(self):
        """BoardQuery() 是统一的最近 30 天：执行期以前发的帖也会算进来。这里只算执行期里的。"""
        start = date(2026, 12, 1)
        posts = [post(1, start - timedelta(days=40)), post(2, date(2026, 11, 20), tags=["爆贴"]),
                 post(3, date(2026, 12, 5), tags=["爆贴"])]
        ov = self.overview(posts)
        periods = {"tblP2": ("2026-12-01", "2026-12-13")}
        line = only(pc.build(ov, Settings(), ov.projects, snapshot([], periods), now_ms=NOW))
        self.assertEqual((line.posts, line.hot), (1, 1))
        default = board.build(ov, Settings(), board.BoardQuery(), now_ms=NOW).columns[0].cells
        self.assertEqual((default[board.CAT_ALL].count, default[board.CAT_HOT].count), (2, 2),
                         "最近 30 天会把执行期以前那篇也数进去")

    def test_an_unknown_tags_column_is_to_be_checked(self):
        ov = self.overview([post(1, date(2026, 12, 2), tags=["爆贴"])], report_tags_available=False)
        line = only(pc.build(ov, Settings(), ov.projects, snapshot([], {"tblP2": ("2026-12-01", "")}),
                             now_ms=NOW))
        self.assertEqual((line.posts, line.hot), (1, None))
        self.assertEqual(pc.cards(line)[-1].lines[0].main, "发 1 篇 · 爆几篇待核实")


def boost_log(*dates, missing=False):
    """读表时挂在项目快照上的那一份投流记录（boosts.BoostLog）：每个日子一条，今天 = TODAY。"""
    records = tuple(boosts.Record(record_id=f"recB{i}", day=d, source=boosts.START) for i, d in enumerate(dates))
    return boosts.BoostLog(today=TODAY, records=records, columns_missing=missing)


def with_boosts(log, periods=None, **kw):
    """金样例那一套，只是 DEMO_phase2 那张表带着投流记录。"""
    tables = (table("DEMO_phase1", "tblP1"), table("DEMO_phase2", "tblP2", boosts=log))
    periods = periods or {"tblP1": ("2026-09-01", "2026-10-31"), "tblP2": ("2026-11-10", "2026-12-09")}
    return only(scene(golden_rows(), periods, tables=tables, shown=["tblP2"], **kw))


class TestBoostsOnThePostsCard(unittest.TestCase):
    """「本期帖子」卡片第二行（第 4 步 4a）：帖子数那一段里的投流记录条数；判词、句子不看它。"""

    def test_counts_the_records_inside_the_period_and_changes_nothing_else(self):
        log = boost_log(date(2026, 11, 9), date(2026, 11, 10), date(2026, 11, 30), date(2026, 11, 30),
                        date(2026, 12, 9), date(2026, 12, 10))
        line, plain = with_boosts(log), only(golden())
        index, posts = pc.cards(line)
        self.assertEqual([(cl.main, cl.small) for cl in posts.lines],
                         [("发 0 篇 · 爆 0 篇", "和流量看板这一期那一格同一个数"), ("投流记录 4 次", "")])
        self.assertEqual((line.sentence, line.verdict, line.suggestion, line.notes),
                         (GOLDEN, "没拉起来", pc.SUGGESTION, []))
        self.assertEqual((line.sentence, line.verdict, line.suggestion, line.notes),
                         (plain.sentence, plain.verdict, plain.suggestion, plain.notes))
        self.assertEqual(index, pc.cards(plain)[0], "搜索指数那张卡一字不动")
        self.assertEqual(pc._line_json(line)["boost"], 4)

    def test_no_record_in_the_period_is_zero(self):
        line = with_boosts(boost_log(date(2026, 11, 1)))
        self.assertEqual(pc.cards(line)[1].lines[1].main, "投流记录 0 次")
        self.assertEqual(pc._line_json(line)["boost"], 0)

    def test_no_boost_column_says_so(self):
        line = with_boosts(boost_log(missing=True))
        self.assertEqual(pc.cards(line)[1].lines[1].main, "表里没有投流列")
        self.assertIsNone(pc._line_json(line)["boost"])
        self.assertEqual(line.sentence, GOLDEN)

    def test_unknown_is_to_be_checked(self):
        self.assertEqual(pc.cards(only(golden()))[1].lines[1].main, "投流记录待核实")
        self.assertIsNone(pc._line_json(only(golden()))["boost"])

    def test_a_table_that_failed_to_read_is_to_be_checked(self):
        tables = (table("DEMO_phase2", "tblP2", boosts=boost_log(date(2026, 12, 1)), error="读表失败"),)
        line = only(scene([], {"tblP2": ("2026-11-10", "2026-12-09")}, tables=tables))
        self.assertEqual(pc.boost_text(line), "投流记录待核实")

    def test_without_a_period_it_counts_the_same_last_30_days_as_the_posts(self):
        # 今天 12-14：最近 30 天 = 11-15～12-14。
        tables = (table("DEMO_phase2", "tblP2", boosts=boost_log(date(2026, 11, 14), date(2026, 11, 15),
                                                                   date(2026, 12, 14))),)
        line = only(scene([], {}, tables=tables))
        self.assertEqual(line.posts_span, pc.RECENT)
        self.assertEqual(pc.cards(line)[-1].lines[1].main, "投流记录 2 次")

    def test_a_period_without_an_end_counts_up_to_today(self):
        tables = (table("DEMO_phase2", "tblP2", boosts=boost_log(date(2026, 11, 30), date(2026, 12, 1),
                                                                   date(2026, 12, 14))),)
        line = only(scene([], {"tblP2": ("2026-12-01", "")}, tables=tables))
        self.assertEqual(pc.cards(line)[-1].lines[1].main, "投流记录 2 次")


class TestBoostDays(unittest.TestCase):
    """图上投流记录的竖线（第 4 步 4c）：同一份投流记录按日子数，只要图上那几天；和卡片上的次数同一份。"""

    def test_same_day_merges_and_days_outside_the_chart_are_skipped(self):
        # 金样例的图画 09-01～12-13；08-31 和 12-14 在图外。
        log = boost_log(date(2026, 8, 31), date(2026, 9, 1), date(2026, 11, 30), date(2026, 11, 30),
                        date(2026, 11, 30), date(2026, 12, 13), date(2026, 12, 14))
        line = with_boosts(log)
        self.assertEqual(pc.chart_span(line), (date(2026, 9, 1), date(2026, 12, 13)))
        self.assertEqual(pc.boost_days(line), [(date(2026, 9, 1), 1), (date(2026, 11, 30), 3),
                                               (date(2026, 12, 13), 1)])
        self.assertEqual(pc._line_json(line)["boost_days"],
                         [{"day": "2026-09-01", "k": 1}, {"day": "2026-11-30", "k": 3}, {"day": "2026-12-13", "k": 1}])

    def test_the_card_number_is_the_sum_over_its_own_window(self):
        # 卡片数执行期 11-10～12-09；图更宽（09-01～12-13），竖线照画，卡片上的数不变。
        log = boost_log(date(2026, 9, 5), date(2026, 11, 9), date(2026, 11, 10), date(2026, 11, 30),
                        date(2026, 11, 30), date(2026, 12, 9), date(2026, 12, 10))
        line = with_boosts(log)
        self.assertEqual(line.boosts, 4)
        self.assertEqual(pc.cards(line)[1].lines[1].main, "投流记录 4 次")
        inside = [k for day, k in pc.boost_days(line) if date(2026, 11, 10) <= day <= date(2026, 12, 9)]
        self.assertEqual(sum(inside), line.boosts)
        self.assertEqual(sum(k for _day, k in pc.boost_days(line)), 7)
        self.assertEqual((line.sentence, line.verdict), (GOLDEN, "没拉起来"), "判词、句子不看它")

    def test_a_card_window_past_the_chart_still_counts_its_own_days(self):
        # 执行期没填结束：卡片数到今天（12-14），图只画到填到那天（12-13），12-14 那条不画。
        rows = base_rows() + series_rows(date(2026, 11, 10), PERIOD) + series_rows(date(2026, 12, 10), AFTER)
        tables = (table("DEMO_phase2", "tblP2", boosts=boost_log(date(2026, 12, 1), date(2026, 12, 14))),)
        line = only(scene(rows, {"tblP2": ("2026-11-10", "")}, tables=tables))
        self.assertEqual(pc.chart_span(line)[1], date(2026, 12, 13))
        self.assertEqual(line.boosts, 2)
        self.assertEqual(pc.boost_days(line), [(date(2026, 12, 1), 1)])

    def test_unknown_and_no_columns_are_none(self):
        self.assertIsNone(pc.boost_days(only(golden())))
        self.assertIsNone(pc._line_json(only(golden()))["boost_days"])
        missing = with_boosts(boost_log(missing=True))
        self.assertIsNone(pc.boost_days(missing))
        self.assertIsNone(pc._line_json(missing)["boost_days"])
        tables = (table("DEMO_phase2", "tblP2", boosts=boost_log(date(2026, 12, 1)), error="读表失败"),)
        failed = only(scene(golden_rows(), {"tblP2": ("2026-11-10", "2026-12-09")}, tables=tables))
        self.assertIsNone(pc.boost_days(failed))

    def test_known_but_nothing_on_the_chart(self):
        self.assertEqual(pc._line_json(with_boosts(boost_log()))["boost_days"], [])
        # 没贴搜索指数（没有图）：知道投流记录也是空的
        tables = (table("DEMO_phase2", "tblP2", boosts=boost_log(date(2026, 12, 1))),)
        line = only(scene([], {"tblP2": ("2026-11-10", "2026-12-09")}, tables=tables))
        self.assertEqual((line.boosts, pc.boost_days(line)), (1, []))


class TestWhichTables(unittest.TestCase):
    def test_strip_projects_plus_pasted_tables_with_a_period_in_panel_order(self):
        rows = base_rows() + series_rows(date(2026, 11, 10), PERIOD)
        periods = {"tblP2": ("2026-11-10", "2026-12-09"), "tblQ": ("2026-11-01", "")}
        result = scene(rows, periods, tables=(("ZETA", "tblZ"), ("QQ_phase1", "tblQ"),
                                              ("DEMO_phase2", "tblP2"), ("ZETA_old", "tblZ2")),
                       shown=["tblZ"])
        self.assertEqual([line.table_id for line in result.lines], ["tblZ", "tblP2"],
                         "项目条上的照摆；不在项目条上的，要贴了品牌词合计又设了执行期")
        self.assertEqual(only(result, "tblZ").gate, "G1")

    def test_a_successor_not_started_yet_does_not_hide_the_ended_phase(self):
        rows = base_rows() + series_rows(date(2026, 11, 10), PERIOD)
        result = scene(rows, {"tblP2": ("2026-11-10", "2026-12-09"), "tblP3": ("2026-12-20", "")},
                       tables=(("DEMO_phase2", "tblP2"), ("DEMO_phase3", "tblP3")))
        self.assertEqual([line.table_id for line in result.lines], ["tblP2", "tblP3"])


class TestEndedRecently(unittest.TestCase):
    def strip(self, *pairs):
        return [SimpleNamespace(table_id=t, label=l) for t, l in pairs]

    def periods(self, **ends):
        return {t: board.Period(start="2026-10-01", end=e) for t, e in ends.items()}

    def test_the_window_is_today_minus_14_to_yesterday(self):
        strip = self.strip(("tA", "DEMO_phase2"), ("tB", "ZETA"), ("tC", "QQ"), ("tD", "XX"), ("tE", "YY"))
        periods = self.periods(tA="2026-12-13", tB="2026-11-30", tC="2026-11-29", tD="2026-12-14", tE="")
        self.assertEqual(pc.ended_recently(strip, periods, NOW),
                         [("DEMO_phase2", date(2026, 12, 13)), ("ZETA", date(2026, 11, 30))])
        self.assertEqual(pc.ended_recently(strip, None, NOW), [])

    def test_a_started_successor_means_it_was_decided(self):
        strip = self.strip(("tA", "DEMO_phase2"))
        periods = {"tA": board.Period("2026-11-10", "2026-12-09"), "tB": board.Period("2026-12-11", "")}
        self.assertEqual(pc.ended_recently(strip, periods, NOW, tables=[("tA", "DEMO_phase2"), ("tB", "DEMO_phase3")]),
                         [])
        periods["tB"] = board.Period("2026-12-20", "")
        self.assertEqual(pc.ended_recently(strip, periods, NOW, tables=[("tA", "DEMO_phase2"), ("tB", "DEMO_phase3")]),
                         [("DEMO_phase2", date(2026, 12, 9))])


class TestStates(unittest.TestCase):
    def test_no_feed_is_none(self):
        self.assertIsNone(pc.build(None, Settings(), [], None, now_ms=NOW))
        self.assertIsNone(pc.as_json(None))
        self.assertEqual(pc.NOTICES["none"], "没开：面板还没接上飞书里的登记表，截图发 owner。")

    def test_each_state_is_one_sentence(self):
        expected = {
            "missing": "搜索指数表还没建：监控投流在监控面板「搜索指数（每周一贴）」点「建表」。",
            "loading": "搜索指数在读，几秒后刷新。",
            "error": "搜索指数这一趟没读到（FeishuError），1 分钟后再读。",
            "deleted": "搜索指数表在飞书里找不到了：监控投流在监控面板「搜索指数（每周一贴）」点「重新建一张」。",
            "broken": "搜索指数表的位置那一格读不懂：监控面板「搜索指数（每周一贴）」那一块有说明。",
        }
        for state, text in expected.items():
            with self.subTest(state=state):
                result = scene([], {"tblP2": ("2026-11-10", "")}, state=state, error="FeishuError")
                self.assertEqual((result.notice, result.lines), (text, []))
                self.assertEqual(pc.as_json(result)["table"], state)
                self.assertNotIn("href", text)

    def test_a_missing_column(self):
        result = scene([], {}, missing=("原值",))
        self.assertEqual(result.notice, "搜索指数表里找不到「原值」这一列，这一块先不算：监控面板「搜索指数（每周一贴）」那一块有说明。")
        self.assertEqual(result.lines, [])

    def test_ready_with_nothing_pasted(self):
        result = scene([], {"tblP2": ("2026-11-10", "")})
        self.assertEqual((result.notice, result.heads), ("", []))
        self.assertEqual(only(result).gate, "G1")


class TestHeads(unittest.TestCase):
    def test_one_code(self):
        result = golden()
        self.assertEqual(result.heads, [pc.Head("DEMO", date(2026, 12, 13), 0, False)])
        self.assertEqual(result.expected, date(2026, 12, 13))
        self.assertTrue(result.monday)

    def test_late_and_screenshots(self):
        rows = (series_rows(date(2026, 11, 3), [127] * 7, source="截图读数")
                + series_rows(date(2026, 11, 10), [111] * 27)
                + series_rows(date(2026, 12, 1), [40] * 13, code="ZETA"))
        result = scene(rows, {"tblP2": ("2026-11-10", ""), "tblZ": ("2026-12-01", "")},
                       tables=(("DEMO_phase2", "tblP2"), ("ZETA", "tblZ")))
        self.assertEqual(result.heads, [pc.Head("DEMO", date(2026, 12, 6), 7, True),
                                        pc.Head("ZETA", date(2026, 12, 13), 0, False)])
        line = only(result)
        self.assertEqual(line.notes, ["其中 7 天是截图读数，误差可能不小。"])
        self.assertIn("其中 7 天截图读数", card_text(line))


class TestCategoryWords(unittest.TestCase):
    def test_words_give_numbers_or_not_enough_never_a_word(self):
        rows = (base_rows() + series_rows(date(2026, 11, 10), PERIOD)
                + series_rows(date(2026, 11, 3), [70] * 7 + [60] * 30, metric="品类：词甲")
                + series_rows(date(2026, 11, 7), [30] * 33, metric="品类：词乙"))
        line = gate_line(rows)
        self.assertEqual([c.text() for c in line.category],
                         ["词甲：第二期 60 / 开始前 7 天 70（低 14%）", "词乙：数不够"])
        words = pc.cards(line)[-1]
        self.assertEqual(words.title, "品类对照词")
        for cl in words.lines:
            for word in pc.WORDS:
                self.assertNotIn(word, cl.main)

    def test_at_most_five_words(self):
        rows = base_rows() + series_rows(date(2026, 11, 10), PERIOD)
        for i in range(1, 8):
            rows += series_rows(date(2026, 11, 3), [50 + i] * 37, metric=f"品类：词{i}")
        self.assertEqual(len(gate_line(rows).category), pc.MAX_WORDS)


class TestJson(unittest.TestCase):
    def test_the_shape(self):
        data = pc.as_json(golden())
        self.assertEqual(set(data), {"rules", "table", "read_at", "read_error", "rows", "problems", "filled_to",
                                     "vs_problems", "projects"})
        self.assertEqual((data["rules"], data["table"], data["read_at"], data["problems"]),
                         ("1", "ready", 1_796_000_000_500, 0))
        self.assertEqual(data["filled_to"], {"DEMO": {"品牌词合计": "2026-12-13"}})
        project = data["projects"][0]
        self.assertEqual(set(project), {
            "table_id", "label", "code", "name", "period", "ended", "running_day", "stretch", "baseline",
            "comparisons", "verdict", "gate", "ratio", "pct_text", "sentence", "notes", "segments", "posts",
            "hot", "boost", "boost_days", "category", "days"})
        self.assertEqual(set(project["stretch"]),
                         {"from", "to", "filled", "numeric", "censored", "screenshot", "mean"})
        self.assertEqual(set(project["baseline"]), set(project["stretch"]) | {"name"})
        self.assertEqual(set(project["comparisons"][0]), {"name", "source", "from", "to", "filled", "numeric",
                                                          "censored", "mean", "pct_text", "in_sentence"})
        self.assertEqual(set(project["days"][0]), {"date", "raw", "value", "kind", "screenshot", "in"})
        self.assertEqual((project["verdict"], project["gate"], project["ratio"], project["pct_text"]),
                         ("没拉起来", None, "0.8720", "低 13%"))
        self.assertEqual(project["sentence"], GOLDEN)
        self.assertEqual(project["segments"], [115, 111, 106])
        self.assertEqual(project["period"], {"from": "2026-11-10", "to": "2026-12-09"})
        self.assertEqual(project["stretch"]["mean"], 111)
        self.assertEqual(project["baseline"]["mean"], 127)
        self.assertIsNone(project["boost"])
        self.assertIsNone(project["boost_days"])

    def test_a_gate_and_the_category_shape(self):
        rows = base_rows([127] * 6) + series_rows(date(2026, 11, 3), [70] * 37, metric="品类：词甲")
        project = pc.as_json(scene(rows, {"tblP2": ("2026-11-10", "")}))["projects"][0]
        self.assertEqual((project["verdict"], project["gate"], project["ratio"], project["pct_text"]),
                         (None, "G3", None, None))
        self.assertEqual(set(project["category"][0]),
                         {"word", "period_mean", "baseline_mean", "pct_text", "enough"})


def every_line():
    """各种情况的行：金样例、每一道闸、两种句首、对照进卡片、网址里的对照段。"""
    out = [only(golden())]
    out += [only(TestVs().run_vs(["tblP2:2026-10-01:2026-10-30:十月"]))]
    out += [gate_line(base_rows([127] * 6) + series_rows(date(2026, 11, 10), PERIOD)),
            gate_line(series_rows(date(2026, 11, 10), PERIOD)),
            gate_line(series_rows(date(2026, 12, 1), [127] * 7) + series_rows(date(2026, 12, 8), [111] * 6),
                      ("2026-12-08", "")),
            gate_line(base_rows([100] * 5 + ["-", "-"]) + series_rows(date(2026, 11, 10), [112] * 8 + ["<100"] * 2),
                      ("2026-11-10", "2026-11-19")),
            gate_line(base_rows(CONTROL) + series_rows(date(2026, 11, 10), [300] * 28 + ["-", "<100"])),
            gate_line(base_rows(["-"] * 7) + series_rows(date(2026, 11, 10), PERIOD)),
            gate_line(base_rows([0] * 7) + series_rows(date(2026, 11, 10), [12] * 30)),
            gate_line(base_rows() + series_rows(date(2026, 11, 10), PERIOD[:26])),
            gate_line(series_rows(date(2026, 12, 6), [127] * 8), ("2026-12-20", "")),
            gate_line(base_rows(CONTROL) + series_rows(date(2026, 11, 10), [100] * 30)),
            gate_line([], tables=(table("DEMO_phase2", "tblP2", [post(1, date(2026, 11, 12), tags=["爆贴"])]),)),
            only(scene([], {}, tables=(table("DEMO_phase2", "tblP2", [post(1, date(2026, 12, 2))]),))),
            only(scene(series_rows(date(2026, 12, 1), [100] * 13), {}))]
    out += [TestPrefixes().running(""), TestPrefixes().running("2026-12-31"),
            gate_line(series_rows(date(2026, 10, 27), [127] * 10)),
            only(TestVs().run_vs(["tblP2:2026-10-01:2026-10-30"]))]
    tail = series_rows(date(2026, 9, 10), [140] * 54) + base_rows() + series_rows(date(2026, 11, 10), PERIOD)
    tail_periods = {"tbl2": ("2026-09-10", "2026-11-05"), "tbl3": ("2026-11-10", "2026-12-09")}
    tables = (("DEMO_phase2", "tbl2"), ("DEMO_phase3", "tbl3"))
    out += [only(scene(tail, tail_periods, tables=tables), "tbl3"),
            only(scene([r for r in tail if r[pc.COL_DATE] != "2026-11-09"], tail_periods, tables=tables), "tbl3")]
    old = (series_rows(date(2026, 9, 1), [150] * 45 + ["<100"] * 5) + base_rows()
           + series_rows(date(2026, 11, 10), PERIOD))
    out += [only(scene(old, {"tblP1": ("2026-09-01", "2026-10-20"), "tblP2": ("2026-11-10", "2026-12-09")},
                       tables=(("DEMO_phase1", "tblP1"), ("DEMO_phase2", "tblP2"))))]
    return out


class TestSentenceRules(unittest.TestCase):
    def test_every_number_in_the_sentence_is_on_a_card(self):
        for line in every_line():
            with self.subTest(sentence=line.sentence):
                have = set(NUM.findall(card_text(line)))
                for token in NUM.findall(line.sentence):
                    self.assertIn(token, have, card_text(line))

    def test_no_causal_words_and_only_the_fixed_verdict_words(self):
        seen = set()
        for line in every_line():
            texts = [line.sentence, line.suggestion, *line.notes, card_text(line)]
            for text in texts:
                for word in pc.CAUSAL:
                    self.assertNotIn(word, text, text)
            if line.verdict is None:
                for word in pc.WORDS:
                    self.assertNotIn(word, line.sentence, "过不了闸就不给判词")
            else:
                self.assertIn(line.verdict, pc.WORDS)
                self.assertTrue(line.sentence.split("：", 1)[0].endswith(line.verdict))
                seen.add(line.verdict)
        self.assertEqual(seen, set(pc.WORDS), "三个判词都有用例")
        self.assertEqual({line.gate for line in every_line()} - {None}, {"G1", "G2", "G3", "G4", "G5", "G6"})

    def test_the_flat_sentence_says_he(self):
        line = gate_line(base_rows(CONTROL) + series_rows(date(2026, 11, 10), [100] * 30))
        self.assertEqual(line.sentence, "没拉起来：第二期日均 100，和开始前 7 天（100）持平。")


class TestPurity(unittest.TestCase):
    def imports(self):
        tree = ast.parse(pathlib.Path(pc.__file__).read_text(encoding="utf-8"))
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
        """读格子、下判词的那一层不碰飞书、面板、供应商，也不碰搜索可见那三个模块和读表的那一层。"""
        names, _local, _modules = self.imports()
        for banned in ("feishu", "transport", "panel", "panel_view", "providers", "search_daily",
                       "trial", "visibility", "manual_numbers", "panel_settings", "period_view", "strategy",
                       "summary", "runner", "requests", "request", "socket", "threading", "time"):
            self.assertNotIn(banned, names)

    def test_only_board_and_config_from_the_package(self):
        _names, local, modules = self.imports()
        self.assertEqual(local, {"board", "config"})
        self.assertLessEqual(modules, {"__future__", "math", "re", "unicodedata", "dataclasses", "datetime",
                                       "decimal", "fractions", "typing", "urllib.parse"})


if __name__ == "__main__":
    unittest.main()
