"""搜索指数（每周一贴）读格子的纯函数（period_check，2026-12 加）。全是编的数，项目代号用 DEMO / ZETA。"""

import ast
import pathlib
import unittest
from datetime import date, datetime, timedelta, timezone

from xhsearch import period_check as pc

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


class TestPurity(unittest.TestCase):
    def test_no_io_imports(self):
        """读格子的那一层不碰飞书、面板、供应商，也不碰搜索可见那三个模块。"""
        path = pathlib.Path(pc.__file__)
        names = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names.update(a.name.split(".")[-1] for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.update(a.name for a in node.names)
                if node.module:
                    names.add(node.module.split(".")[-1])
        for banned in ("feishu", "transport", "panel", "panel_view", "providers", "search_daily",
                       "trial", "visibility", "manual_numbers", "panel_settings"):
            self.assertNotIn(banned, names)


if __name__ == "__main__":
    unittest.main()
