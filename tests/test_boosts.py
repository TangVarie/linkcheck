"""策略面板的投流记录（xhsearch/boosts.py，2026-12 策略面板改版第 4 步 4a）。

全是编的数据：record_id 是 recB01 这种，平台、结果用表模板里的选项名，帖子链接按序号拼。时钟钉死
（NOW = 北京时间 2026-12-08 14:00，借 tests/test_strategy.py 的），不用真时钟。

🍟 的正反例照 truth-vault 那边认 🍟 的规则（scripts/_common.py 的 PAID_DATED_RE / PAID_MARKER_LIKE_RE /
paid_cell_elements，正反例见 scripts/check_paid_boost.py），值是编的：
* 正例：「9/15🍟」「08/27🍟」前面带空格的「 9/16🍟」、🍟 前面带空格的「9/16 🍟」、富文本分段「9/16」+「🍟」、多选里夹着别的选项；
* 反例（沾着投流、认不出 → 记一格认不出）：「准备投流」「不投流」「已投流，等回收数据」「Sep15🍟」「2/30🍟」、贴进来的评论里带 🍟；
* 跟投流无关的值（不算也不记）：「关注」「✅」「控评&置顶」「重点关注⭐️」「20条评论」「一轮维护」。

钉的几件事：
* 一条 = 一行 × 一个日子；「开投时间」有值就是一条（显示时区那天），带上同一行的平台、结果；
* 「维护时间」日期列的值、文字里认得出的日子各一条；「维护情况」只认「月/日🍟」，一格几个各一条；
* 没年的「月/日」：离发布日最近、不早于发布日前 7 天的那一年（12 月发的帖写 1/3 是下一年）；没发布时间取不在今天以后的最近一年；
* 今天以后的日子不算，记认不出；同一行同一天只算一条，来源记第一个（开投时间 → 维护时间 → 维护情况）；
* 只数「写了字但认不出」的格子；三列一列都没有 → columns_missing；
* 面板读表那一趟只请求表里有的那几列、不另读、不写，结果挂在项目快照上；
* /api/strategy 那一份只有数和日子；只 import config、feishu。
"""

import ast
import json
import pathlib
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from xhsearch import boosts, panel, schema, strategy, summary
from xhsearch.config import Settings

from tests.test_panel import healthy_meta
from tests.test_strategy import F, NOW, PERSONA, SpyTable, rec, xhs

BJ = timezone(timedelta(hours=8))
ALL = frozenset(boosts.COLUMNS)


def at(y, m, d, hour=12, minute=0, tz=BJ) -> int:
    """那一刻的毫秒时间戳（飞书日期列读回来的样子）。"""
    return int(datetime(y, m, d, hour, minute, tzinfo=tz).timestamp() * 1000)


def row(record_id, *, published=None, **cells):
    """表里一行：published = (年, 月, 日)（北京时间中午），不给 = 发布时间那一格空着。"""
    fields = dict(cells)
    if published is not None:
        fields[F.publish_time] = at(*published)
    return {"record_id": record_id, "fields": fields}


def log_of(*rows, columns=ALL, settings=None, now=NOW, clean=None):
    return boosts.build(list(rows), settings, columns=columns, now=now, clean=clean)


def found(log) -> list:
    return [(r.record_id, r.day.isoformat(), r.source) for r in log.records]


def start(**cells):
    return {boosts.START: cells.pop("when"), **cells}


# ---------------------------------------------------------------- 列名和表模板一致

class TestColumnNames(unittest.TestCase):
    def test_the_boost_columns_are_the_ones_in_the_table_template(self):
        by_name = {c.name: c for c in schema.BOOST_COLUMNS}
        self.assertEqual(by_name[boosts.START].type_code, 5, "开投时间是日期列")
        self.assertIn(boosts.PLATFORM, schema.BOOST_NAMES)
        self.assertIn(boosts.NOT_PLACED, by_name[boosts.RESULT].options)
        self.assertEqual(by_name[boosts.RESULT].options, ("跑完了", "没花完就停了", "没投上"))

    def test_the_maintenance_columns_are_the_ones_in_the_schema(self):
        self.assertEqual({name for name, _hint in schema.MAINTENANCE_COLUMNS} & {boosts.OPS_TIME, boosts.OPS_MARK},
                         {"维护时间", "维护情况"})

    def test_the_five_columns_requested_and_the_three_sources_in_order(self):
        self.assertEqual(boosts.COLUMNS, ("开投时间", "投流结果", "投流平台", "维护时间", "维护情况"))
        self.assertEqual(boosts.SOURCES, ("开投时间", "维护时间", "维护情况"))


# ---------------------------------------------------------------- 来源 1：开投时间

class TestStartTime(unittest.TestCase):
    def test_any_value_is_one_record_on_its_day_in_the_display_zone(self):
        # UTC 12-01 17:30 = 北京时间 12-02 01:30。
        log = log_of(row("recB01", **{boosts.START: at(2026, 12, 1, 17, 30, tz=timezone.utc)}))
        self.assertEqual(found(log), [("recB01", "2026-12-02", "开投时间")])

    def test_the_day_follows_the_display_offset_setting(self):
        settings = Settings()
        settings.display.utc_offset_hours = 0
        log = log_of(row("recB01", **{boosts.START: at(2026, 12, 1, 17, 30, tz=timezone.utc)}), settings=settings)
        self.assertEqual(found(log), [("recB01", "2026-12-01", "开投时间")])

    def test_platform_and_result_ride_on_the_record(self):
        log = log_of(row("recB01", **{boosts.START: at(2026, 12, 3), boosts.PLATFORM: "聚光",
                                      boosts.RESULT: "没投上"}))
        (record,) = log.records
        self.assertEqual((record.platform, record.result), ("聚光", "没投上"))

    def test_the_split_juguang_choices_ride_on_the_record_as_written(self):
        """12-10 加的「聚光-信息流」「聚光-搜索」：读到什么带什么，不归并成「聚光」。"""
        for platform in ("聚光-信息流", "聚光-搜索", "聚光"):
            with self.subTest(platform=platform):
                log = log_of(row("recB01", **{boosts.START: at(2026, 12, 3), boosts.PLATFORM: platform}))
                self.assertEqual(log.records[0].platform, platform)

    def test_platform_and_result_go_only_on_start_time_records(self):
        log = log_of(row("recB01", published=(2026, 11, 20), **{boosts.OPS_MARK: "11/25🍟", boosts.PLATFORM: "聚光",
                                                                boosts.RESULT: "跑完了"}))
        (record,) = log.records
        self.assertEqual((record.source, record.platform, record.result), ("维护情况", "", ""))

    def test_platform_and_result_alone_are_not_a_record(self):
        log = log_of(row("recB01", **{boosts.PLATFORM: "聚光", boosts.RESULT: "没投上"}))
        self.assertEqual((log.records, log.unreadable), ((), 0))

    def test_a_start_time_written_as_text_is_read_too(self):
        log = log_of(row("recB01", **{boosts.START: "2026/11/20"}))
        self.assertEqual(found(log), [("recB01", "2026-11-20", "开投时间")])

    def test_platform_and_result_go_through_clean_before_shown(self):
        log = log_of(row("recB01", **{boosts.START: at(2026, 12, 3), boosts.PLATFORM: "PC 薯条",
                                      boosts.RESULT: "没投上"}), clean=lambda text: text.replace("PC", "**"))
        self.assertEqual(log.records[0].platform, "** 薯条")


# ---------------------------------------------------------------- 来源 2：维护时间

class TestOpsTime(unittest.TestCase):
    def test_a_date_column_value_is_one_record(self):
        log = log_of(row("recB01", **{boosts.OPS_TIME: at(2026, 10, 9, 9)}))
        self.assertEqual(found(log), [("recB01", "2026-10-09", "维护时间")])

    def test_the_written_forms_it_reads(self):
        cases = {"2026/10/9": "2026-10-09", "2026-10-9": "2026-10-09", "2026.10.09": "2026-10-09",
                 "2026年10月9日": "2026-10-09", "10月13日": "2026-10-13", "10月13": "2026-10-13",
                 "10/26": "2026-10-26", "9/16🍟": "2026-09-16", "9/16 🍟": "2026-09-16"}
        for text, want in cases.items():
            with self.subTest(text=text):
                log = log_of(row("recB01", published=(2026, 9, 10), **{boosts.OPS_TIME: text}))
                self.assertEqual((found(log), log.unreadable), ([("recB01", want, "维护时间")], 0))

    def test_a_clock_after_the_date_is_skipped_not_unreadable(self):
        log = log_of(row("recB01", **{boosts.OPS_TIME: "2026/10/9 14:30"}))
        self.assertEqual((found(log), log.unreadable), ([("recB01", "2026-10-09", "维护时间")], 0))

    def test_text_that_is_not_a_day_is_one_unreadable_cell(self):
        log = log_of(row("recB01", **{boosts.OPS_TIME: "下周补"}), row("recB02", **{boosts.OPS_TIME: "2026/13/40"}))
        self.assertEqual((log.records, log.unreadable), ((), 2))

    def test_several_days_in_one_cell_each_count(self):
        log = log_of(row("recB01", published=(2026, 10, 1), **{boosts.OPS_TIME: "10/9、10/12，10/20; 10/22"}))
        self.assertEqual([d for _r, d, _s in found(log)], ["2026-10-09", "2026-10-12", "2026-10-20", "2026-10-22"])

    def test_a_multi_select_ops_time_reads_each_option(self):
        log = log_of(row("recB01", published=(2026, 10, 1), **{boosts.OPS_TIME: ["10/9", "10/12"]}))
        self.assertEqual([d for _r, d, _s in found(log)], ["2026-10-09", "2026-10-12"])


# ---------------------------------------------------------------- 来源 3：维护情况「月/日🍟」

class TestFries(unittest.TestCase):
    def test_truth_vault_positive_examples_each_count(self):
        rich = [{"text": "9/16", "type": "text"}, {"text": "🍟", "type": "text"}]
        cases = [("9/15🍟", "2026-09-15"), ("08/27🍟", "2026-08-27"), (" 9/16🍟", "2026-09-16"),
                 ("9/16 🍟", "2026-09-16"), (rich, "2026-09-16"), (["关注", "✅", "9/15🍟"], "2026-09-15")]
        for cell, want in cases:
            with self.subTest(cell=cell):
                log = log_of(row("recB01", published=(2026, 8, 20), **{boosts.OPS_MARK: cell}))
                self.assertEqual((found(log), log.unreadable), ([("recB01", want, "维护情况")], 0))

    def test_truth_vault_negative_examples_are_not_records_but_unreadable(self):
        cells = ["准备投流", "不投流", "已投流，等回收数据", "Sep15🍟", "2/30🍟", "评论区有人问🍟在哪买", "关注后续流量"]
        log = log_of(*[row(f"recN{i}", published=(2026, 8, 20), **{boosts.OPS_MARK: c}) for i, c in enumerate(cells)])
        self.assertEqual((log.records, log.unreadable), ((), 7))

    def test_values_unrelated_to_boosts_are_ignored_and_not_counted(self):
        unrelated = ["关注", "✅", "控评&置顶", "重点关注⭐️", "20条评论", "一轮维护"]
        log = log_of(row("recB01", **{boosts.OPS_MARK: unrelated}), row("recB02", **{boosts.OPS_MARK: "一轮维护"}))
        self.assertEqual((log.records, log.unreadable), ((), 0))

    def test_a_month_day_without_fries_is_not_a_record_in_this_column(self):
        log = log_of(row("recB01", published=(2026, 8, 20), **{boosts.OPS_MARK: "9/16"}))
        self.assertEqual((log.records, log.unreadable), ((), 0))

    def test_a_date_number_in_this_column_is_not_a_record(self):
        log = log_of(row("recB01", **{boosts.OPS_MARK: at(2026, 9, 16)}))
        self.assertEqual((log.records, log.unreadable), ((), 0))

    def test_several_fries_in_one_cell_each_count(self):
        log = log_of(row("recB01", published=(2026, 9, 1), **{boosts.OPS_MARK: "9/16🍟 9/18🍟"}),
                     row("recB02", published=(2026, 9, 1), **{boosts.OPS_MARK: ["9/20🍟", "9/22🍟", "关注"]}))
        self.assertEqual(found(log), [("recB01", "2026-09-16", "维护情况"), ("recB01", "2026-09-18", "维护情况"),
                                      ("recB02", "2026-09-20", "维护情况"), ("recB02", "2026-09-22", "维护情况")])

    def test_one_good_and_one_bad_value_in_a_cell(self):
        log = log_of(row("recB01", published=(2026, 9, 1), **{boosts.OPS_MARK: ["9/16🍟", "准备投流"]}))
        self.assertEqual((found(log), log.unreadable), ([("recB01", "2026-09-16", "维护情况")], 1))


# ---------------------------------------------------------------- 没年的「月/日」是哪年

class TestYear(unittest.TestCase):
    def test_a_december_post_boosted_on_january_3_is_the_next_year(self):
        log = log_of(row("recB01", published=(2025, 12, 20), **{boosts.OPS_MARK: "1/3🍟 12/22🍟"}))
        self.assertEqual([d for _r, d, _s in found(log)], ["2025-12-22", "2026-01-03"])

    def test_up_to_seven_days_before_publish_stays_in_the_publish_year(self):
        self.assertEqual(boosts.resolve_year(6, 13, date(2026, 6, 20), date(2026, 12, 8)), date(2026, 6, 13))
        self.assertEqual(boosts.resolve_year(6, 12, date(2026, 6, 20), date(2026, 12, 8)), date(2027, 6, 12))

    def test_more_than_seven_days_before_publish_goes_to_the_next_year(self):
        log = log_of(row("recB01", published=(2025, 6, 20), **{boosts.OPS_MARK: "6/1🍟"}))
        self.assertEqual(found(log), [("recB01", "2026-06-01", "维护情况")])

    def test_without_a_publish_time_the_nearest_year_not_in_the_future(self):
        log = log_of(row("recB01", **{boosts.OPS_MARK: "12/1🍟 12/20🍟 1/3🍟"}))
        self.assertEqual([d for _r, d, _s in found(log)], ["2025-12-20", "2026-01-03", "2026-12-01"])

    def test_february_29_finds_a_leap_year_and_february_30_finds_none(self):
        self.assertEqual(boosts.resolve_year(2, 29, date(2027, 2, 1), date(2028, 12, 1)), date(2028, 2, 29))
        self.assertEqual(boosts.resolve_year(2, 29, None, date(2026, 12, 8)), date(2024, 2, 29))
        self.assertIsNone(boosts.resolve_year(2, 30, None, date(2026, 12, 8)))
        self.assertIsNone(boosts.resolve_year(13, 1, date(2026, 1, 1), date(2026, 12, 8)))


# ---------------------------------------------------------------- 今天以后的不算

class TestFuture(unittest.TestCase):
    def test_a_day_after_today_is_unreadable_not_a_record(self):
        log = log_of(row("recB01", **{boosts.START: at(2026, 12, 9, 9)}),
                     row("recB02", **{boosts.OPS_TIME: "2026/12/25"}),
                     row("recB03", published=(2026, 12, 1), **{boosts.OPS_MARK: "12/20🍟"}))
        self.assertEqual((log.records, log.unreadable), ((), 3))

    def test_today_itself_counts(self):
        log = log_of(row("recB01", **{boosts.START: at(2026, 12, 8, 9)}))
        self.assertEqual(found(log), [("recB01", "2026-12-08", "开投时间")])


# ---------------------------------------------------------------- 同一行同一天只算一条

class TestDedupe(unittest.TestCase):
    def test_same_row_same_day_counts_once_and_keeps_the_first_source(self):
        log = log_of(row("recB01", published=(2026, 12, 1),
                         **{boosts.START: at(2026, 12, 5, 10), boosts.OPS_TIME: "12/5", boosts.OPS_MARK: "12/5🍟",
                            boosts.PLATFORM: "聚光", boosts.RESULT: "跑完了"}))
        self.assertEqual(found(log), [("recB01", "2026-12-05", "开投时间")])
        self.assertEqual((log.records[0].platform, log.records[0].result), ("聚光", "跑完了"))

    def test_ops_time_comes_before_the_mark_column(self):
        log = log_of(row("recB01", published=(2026, 12, 1), **{boosts.OPS_TIME: "12/5", boosts.OPS_MARK: "12/5🍟"}))
        self.assertEqual(found(log), [("recB01", "2026-12-05", "维护时间")])

    def test_the_same_day_twice_in_one_cell_is_one(self):
        log = log_of(row("recB01", published=(2026, 12, 1), **{boosts.OPS_MARK: "12/5🍟、12/5🍟"}))
        self.assertEqual(len(log.records), 1)

    def test_two_rows_on_the_same_day_are_two_records(self):
        log = log_of(row("recB02", **{boosts.START: at(2026, 12, 5)}), row("recB01", **{boosts.START: at(2026, 12, 5)}))
        self.assertEqual(found(log), [("recB01", "2026-12-05", "开投时间"), ("recB02", "2026-12-05", "开投时间")])

    def test_a_row_on_two_days_is_two_records(self):
        log = log_of(row("recB01", published=(2026, 12, 1), **{boosts.START: at(2026, 12, 5), boosts.OPS_MARK: "12/6🍟"}))
        self.assertEqual(found(log), [("recB01", "2026-12-05", "开投时间"), ("recB01", "2026-12-06", "维护情况")])


# ---------------------------------------------------------------- 认不出的只数格子

class TestUnreadable(unittest.TestCase):
    def test_a_cell_with_several_bad_values_is_one(self):
        log = log_of(row("recB01", **{boosts.OPS_MARK: "准备投流 不投流"}))
        self.assertEqual(log.unreadable, 1)

    def test_bad_cells_in_different_columns_each_count(self):
        log = log_of(row("recB01", **{boosts.OPS_MARK: "准备投流", boosts.OPS_TIME: "看情况", boosts.START: "下周"}))
        self.assertEqual(log.unreadable, 3)

    def test_empty_cells_are_not_unreadable(self):
        log = log_of(row("recB01", **{boosts.OPS_MARK: "", boosts.OPS_TIME: "   ", boosts.START: None}),
                     row("recB02", **{boosts.OPS_MARK: [], boosts.OPS_TIME: [{"text": " ", "type": "text"}]}))
        self.assertEqual((log.records, log.unreadable), ((), 0))

    def test_odd_cell_shapes_do_not_raise(self):
        log = log_of(row("recB01", **{boosts.OPS_MARK: True, boosts.OPS_TIME: {"x": 1}, boosts.START: [[1]]}),
                     row("recB02", **{boosts.OPS_TIME: 7}),
                     {"fields": None}, {})
        self.assertEqual((log.records, log.unreadable), ((), 1), "只有「7」那一格是写了东西又认不出日子")

    def test_no_records_at_all(self):
        self.assertEqual((log_of().records, log_of().unreadable, log_of().last_day), ((), 0, None))
        self.assertEqual(boosts.build(None, now=NOW).records, ())


# ---------------------------------------------------------------- 三列都没有

class TestColumnsMissing(unittest.TestCase):
    def test_none_of_the_three_source_columns_means_columns_missing(self):
        log = log_of(columns={F.link, F.publish_time, boosts.PLATFORM, boosts.RESULT})
        self.assertTrue(log.columns_missing)

    def test_any_one_of_the_three_is_enough(self):
        for name in boosts.SOURCES:
            with self.subTest(name=name):
                self.assertFalse(log_of(columns={F.link, name}).columns_missing)

    def test_unknown_columns_are_taken_as_present(self):
        self.assertFalse(log_of(columns=None).columns_missing)


# ---------------------------------------------------------------- 一个项目的结果

class TestBoostLog(unittest.TestCase):
    def setUp(self):
        # 今天 12-08；近 30 天 = 11-09～12-08。
        self.log = log_of(
            row("recB01", **{boosts.START: at(2026, 11, 8), boosts.RESULT: "没投上"}),
            row("recB02", **{boosts.START: at(2026, 11, 9), boosts.RESULT: "没投上"}),
            row("recB03", **{boosts.START: at(2026, 11, 20), boosts.RESULT: "跑完了"}),
            row("recB04", **{boosts.START: at(2026, 12, 1), boosts.RESULT: "没投上", boosts.PLATFORM: "聚光"}),
            row("recB05", published=(2026, 11, 25), **{boosts.OPS_MARK: "12/2🍟 12/4🍟"}),
            row("recB06", **{boosts.OPS_TIME: "2026/12/7"}))

    def test_records_are_sorted_by_day(self):
        self.assertEqual([d for _r, d, _s in found(self.log)],
                         ["2026-11-08", "2026-11-09", "2026-11-20", "2026-12-01", "2026-12-02", "2026-12-04",
                          "2026-12-07"])

    def test_last_day_count_in_30_days_and_not_placed(self):
        self.assertEqual((self.log.today, self.log.last_day), (date(2026, 12, 8), date(2026, 12, 7)))
        self.assertEqual((self.log.count_30d, self.log.not_placed_30d), (6, 2))

    def test_latest_five_newest_first(self):
        self.assertEqual([r.record_id for r in self.log.latest()], ["recB06", "recB05", "recB05", "recB04", "recB03"])
        self.assertEqual(self.log.latest(0), ())

    def test_count_between_two_days(self):
        self.assertEqual(self.log.count_between(date(2026, 12, 1), date(2026, 12, 4)), 3)
        self.assertEqual(self.log.count_between(None, date(2026, 11, 9)), 2)
        self.assertEqual(self.log.count_between(date(2026, 12, 5), None), 1)

    def test_the_day_is_written_month_dash_day(self):
        self.assertEqual(boosts.mmdd(date(2026, 1, 3)), "01-03")


# ---------------------------------------------------------------- /api/strategy 那一份

class TestJson(unittest.TestCase):
    def test_only_numbers_and_the_day_no_table_text(self):
        log = log_of(row("recSECRET1", published=(2026, 12, 1),
                         **{boosts.START: at(2026, 12, 5), boosts.PLATFORM: "聚光", boosts.RESULT: "没投上",
                            boosts.OPS_MARK: "准备投流"}))
        payload = boosts.as_json(log)
        self.assertEqual(payload, {"last_day": "12-05", "count_30d": 1, "not_placed_30d": 1, "unreadable": 1,
                                   "columns_missing": False})
        text = json.dumps(payload, ensure_ascii=False)
        for raw in ("recSECRET1", "聚光", "没投上", "准备投流", "开投时间"):
            self.assertNotIn(raw, text)

    def test_empty_missing_and_unknown(self):
        self.assertEqual(boosts.as_json(log_of()), {"last_day": None, "count_30d": 0, "not_placed_30d": 0,
                                                    "unreadable": 0, "columns_missing": False})
        self.assertTrue(boosts.as_json(log_of(columns=set()))["columns_missing"])
        self.assertIsNone(boosts.as_json(None))


# ---------------------------------------------------------------- 只 import config、feishu

class TestPurity(unittest.TestCase):
    def test_only_config_and_feishu_from_the_package(self):
        tree = ast.parse(pathlib.Path(boosts.__file__).read_text(encoding="utf-8"))
        local, modules = set(), set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    local.update([node.module] if node.module else [a.name for a in node.names])
                else:
                    modules.add(node.module)
        self.assertEqual(local, {"config", "feishu"})
        self.assertLessEqual(modules, {"__future__", "re", "dataclasses", "datetime", "typing"})

    def test_no_feishu_calls_other_than_the_two_cell_readers(self):
        tree = ast.parse(pathlib.Path(boosts.__file__).read_text(encoding="utf-8"))
        used = {node.attr for node in ast.walk(tree)
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "feishu"}
        self.assertEqual(used, {"read_timestamp_ms", "read_text"})


# ---------------------------------------------------------------- 面板读表那一趟

class TestPanelReads(unittest.TestCase):
    def collect(self, records, *, drop=(), add=True):
        """表里有哪些投流列：add = 加上 G-26 那三列（开投时间、投流结果、投流平台）；drop = 去掉的列。"""
        table = SpyTable(records)
        meta = healthy_meta()
        meta[PERSONA] = {"type": 1, "ui_type": "", "options": None}
        if add:
            meta[boosts.START] = {"type": 5, "ui_type": "", "options": None}
            meta[boosts.RESULT] = {"type": 3, "ui_type": "", "options": ["跑完了", "没花完就停了", "没投上"]}
            meta[boosts.PLATFORM] = {"type": 3, "ui_type": "", "options": ["聚光"]}
        for name in drop:
            meta.pop(name, None)
        table.fields_meta.return_value = meta
        overview = panel.collect([("DEMO", table)], Settings(), {}, now=NOW)
        return table, overview.projects[0]

    def test_the_five_columns_ride_the_same_search_and_land_on_the_snapshot(self):
        table, snap = self.collect([rec("r1", xhs(1), **{boosts.START: at(2026, 12, 5), boosts.PLATFORM: "聚光",
                                                         boosts.RESULT: "跑完了", boosts.OPS_MARK: "12/6🍟"})])
        self.assertEqual([c[0] for c in table.method_calls], ["fields_meta", "search"], "不多发请求")
        requested = table.search.call_args[0][0]
        for name in boosts.COLUMNS:
            self.assertIn(name, requested)
        self.assertEqual(found(snap.boosts), [("r1", "2026-12-05", "开投时间"), ("r1", "2026-12-06", "维护情况")])
        self.assertEqual((snap.boosts.records[0].platform, snap.boosts.records[0].result), ("聚光", "跑完了"))

    def test_only_the_columns_the_table_has_are_requested(self):
        """按名字请求表里没有的列，整个 search 会报错、一行都读不回来。"""
        table, snap = self.collect([rec("r1", xhs(1), **{boosts.OPS_MARK: "12/6🍟"})], add=False,
                                   drop=(boosts.OPS_TIME,))
        requested = table.search.call_args[0][0]
        self.assertIn(boosts.OPS_MARK, requested)
        for name in (boosts.START, boosts.RESULT, boosts.PLATFORM, boosts.OPS_TIME):
            self.assertNotIn(name, requested)
        self.assertEqual(found(snap.boosts), [("r1", "2026-12-06", "维护情况")])
        self.assertFalse(snap.boosts.columns_missing)

    def test_a_table_without_any_boost_column_says_so(self):
        table, snap = self.collect([rec("r1", xhs(1))], add=False, drop=(boosts.OPS_TIME, boosts.OPS_MARK))
        requested = table.search.call_args[0][0]
        for name in boosts.COLUMNS:
            self.assertNotIn(name, requested)
        self.assertEqual((snap.boosts.records, snap.boosts.columns_missing), ((), True))

    def test_rows_not_monitored_count_too(self):
        _table, snap = self.collect([rec("r1", xhs(1), **{F.monitoring: False, boosts.START: at(2026, 12, 5)})])
        self.assertEqual(found(snap.boosts), [("r1", "2026-12-05", "开投时间")])

    def test_never_written(self):
        table, _snap = self.collect([rec("r1", xhs(1), **{boosts.START: at(2026, 12, 5)})])
        self.assertEqual({c[0] for c in table.method_calls}, {"fields_meta", "search"})

    def test_a_crash_in_boosts_only_costs_the_boosts(self):
        with mock.patch.object(boosts, "build", side_effect=KeyError("x")):
            _table, snap = self.collect([rec("r1", xhs(1), **{boosts.START: at(2026, 12, 5)})])
        self.assertIsNone(snap.boosts)
        self.assertEqual(snap.error, "")
        self.assertEqual(len(snap.report_rows), 1)

    def test_the_project_strip_carries_the_same_log(self):
        _table, snap = self.collect([rec("r1", xhs(1), **{boosts.START: at(2026, 12, 5)})])
        board = strategy.build(summary.Overview(projects=[snap], generated_at=NOW), Settings(), now=NOW)
        self.assertIs(board.projects[0].boosts, snap.boosts)

    def test_a_table_that_failed_to_read_has_no_log_on_the_strip(self):
        failed = summary.ProjectSnapshot(label="DEMO", app_token="bascA", table_id="tblA", error="读表失败")
        failed.boosts = log_of()
        board = strategy.build(summary.Overview(projects=[failed], generated_at=NOW), Settings(), now=NOW)
        self.assertIsNone(board.projects[0].boosts)

    def test_a_snapshot_built_from_records_directly_does_not_know(self):
        snap = summary.build_snapshot(label="DEMO", app_token="bascA", table_id="tblA", records=[],
                                      settings=Settings(), now=NOW)
        self.assertIsNone(snap.boosts)


if __name__ == "__main__":
    unittest.main()
