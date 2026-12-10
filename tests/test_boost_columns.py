"""投流记录八列 + 封面文案：新建表带上，老表缺了体检说、「补齐缺的列」能建。全部离线。

2026-12-07 负责人定（G-26）：这九列和投流维护三列、标准业务列一个待遇——

* 每张表都该有：新建表的模板带上，缺了体检提醒，面板一键补；
* 人工列，机器不写、巡查不读（策略面板只读其中几列）：体检只看在不在，不看类型和选项，巡查不受影响；
* 建出来的类型、选项照负责人定的（金额两位小数，开投时间到分钟）；
* 表里一列「备注」「预算」「封面」这种通用名字，不拿去改名成投流那几列。
"""

import unittest
from unittest import mock

from tests.test_provision import FakeTable, full_meta
from xhsearch import panel, provision, schema
from xhsearch.config import Settings

NAMES = ("投流预算", "投流人群", "投流平台", "开投时间", "开投时评论", "投流消耗",
         "投流结果", "投流备注", "封面文案")


def text_column():
    return {"type": 1, "ui_type": "", "options": None}


class TestTheGroup(unittest.TestCase):
    def test_the_names_are_exactly_the_nine(self):
        self.assertEqual(schema.BOOST_NAMES, NAMES)
        for column in schema.BOOST_COLUMNS:
            self.assertEqual(column.aliases, (), column.name)

    def test_they_do_not_collide_with_any_other_standard_column(self):
        """「平台」是巡查列（小红书 / 抖音），不是「投流平台」；别的组里也没有同名的。"""
        settings = Settings()
        others = {row[0] for row in schema.expected_schema(settings)}
        others.update(name for name, _hint in schema.MAINTENANCE_COLUMNS)
        for column in (*schema.BUSINESS_COLUMNS, *schema.TEMPLATE_ONLY_COLUMNS):
            others.add(column.name)
            others.update(column.aliases)
        self.assertIn(settings.fields.platform, others)
        self.assertEqual(set(NAMES) & others, set())
        self.assertTrue(set(NAMES) <= schema.standard_names(settings))


class TestCheckup(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()

    def test_missing_ones_are_told_once(self):
        meta = full_meta(self.settings, drop=NAMES)
        problems = schema.schema_problems(self.settings, meta)
        self.assertEqual(len(problems), 1)
        for name in NAMES:
            self.assertIn(name, problems[0])
        for words in ("人工列", "机器不写", "策略面板只读", "巡查不受影响", "补齐缺的列"):
            self.assertIn(words, problems[0])

    def test_present_ones_are_not_told(self):
        meta = full_meta(self.settings)
        self.assertEqual(schema.schema_problems(self.settings, meta), [])
        self.assertTrue(schema.diff(self.settings, meta).clean)

    def test_only_presence_is_checked(self):
        """老表手工建过这几列、类型或选项不一样：机器不读，不算问题。"""
        meta = full_meta(self.settings)
        for name in ("投流预算", "投流平台", "开投时间", "投流备注"):
            meta[name] = text_column()
        meta["投流结果"] = {"type": 3, "ui_type": "", "options": ["别的"]}
        self.assertEqual(schema.schema_problems(self.settings, meta), [])
        plan = provision.plan(self.settings, meta)
        self.assertEqual(plan.missing_columns, [])
        self.assertTrue(plan.clean)

    def test_an_old_platform_column_without_the_split_choices_is_left_alone(self):
        """12-10 以前建的表：「投流平台」只有聚光 / App 薯条 / PC 薯条。不提醒、也不替人补那两个选项
        （补选项是整列覆盖；执行投流的同事在格子里直接打，飞书自己加）。"""
        meta = full_meta(self.settings)
        meta["投流平台"] = {"type": 3, "ui_type": "", "options": ["聚光", "App 薯条", "PC 薯条"]}
        self.assertEqual(schema.schema_problems(self.settings, meta), [])
        plan = provision.plan(self.settings, meta)
        self.assertEqual(plan.missing_columns, [])
        self.assertEqual(plan.missing_options, [])
        self.assertTrue(plan.clean)

    def test_a_few_missing_are_named_and_only_those(self):
        meta = full_meta(self.settings, drop=("投流消耗", "封面文案"))
        problems = schema.schema_problems(self.settings, meta)
        self.assertEqual(len(problems), 1)
        self.assertIn("投流消耗", problems[0])
        self.assertNotIn("投流预算", problems[0])
        names = [c.name for c in schema.diff(self.settings, meta).missing_columns]
        self.assertEqual(sorted(names), sorted(["投流消耗", "封面文案"]))

    def test_the_panel_checkup_lists_them_as_buildable(self):
        meta = full_meta(self.settings, drop=NAMES)
        shown = panel._checkup_json(provision.check(FakeTable(meta), self.settings))
        self.assertEqual(len(shown["buildable"]), len(NAMES))
        self.assertIn("投流平台 · 单选（选项：聚光-信息流、聚光-搜索、聚光、App 薯条、PC 薯条）", shown["buildable"])
        self.assertEqual(shown["similar"], [])


class TestBodies(unittest.TestCase):
    """建出来的样子：补齐和新建是同一份定义。"""

    def setUp(self):
        self.settings = Settings()
        meta = full_meta(self.settings, drop=NAMES)
        self.bodies = {c.name: c.body()
                       for c in schema.diff(self.settings, meta).missing_columns}

    def options(self, name):
        return [o["name"] for o in self.bodies[name]["property"]["options"]]

    def test_money_has_two_decimals(self):
        for name in ("投流预算", "投流消耗"):
            self.assertEqual(self.bodies[name],
                             {"field_name": name, "type": 2,
                              "property": {"formatter": "0.00"}})

    def test_the_comment_count_is_a_whole_number(self):
        self.assertEqual(self.bodies["开投时评论"]["property"], {"formatter": "0"})

    def test_the_start_time_is_a_date_to_the_minute(self):
        body = self.bodies["开投时间"]
        self.assertEqual(body["type"], 5)
        self.assertIn("HH:mm", body["property"]["date_formatter"])

    def test_choices_come_with_their_options(self):
        self.assertEqual(self.bodies["投流平台"]["type"], 3)
        self.assertEqual(self.options("投流平台"),
                         ["聚光-信息流", "聚光-搜索", "聚光", "App 薯条", "PC 薯条"])
        self.assertEqual(self.bodies["投流结果"]["type"], 3)
        self.assertEqual(self.options("投流结果"), ["跑完了", "没花完就停了", "没投上"])

    def test_texts_are_plain(self):
        for name in ("投流人群", "投流备注", "封面文案"):
            self.assertEqual(self.bodies[name], {"field_name": name, "type": 1})

    def test_one_click_builds_all_nine(self):
        meta = full_meta(self.settings, drop=NAMES)
        table = FakeTable(meta)
        result = provision.build_missing(table, provision.plan(self.settings, meta),
                                         meta=meta, log=lambda *a: None)
        self.assertTrue(result.ok)
        self.assertEqual(result.pending, [])
        self.assertEqual(sorted(result.created), sorted(NAMES))
        self.assertEqual({b["field_name"]: b for b in table.created}, self.bodies)

    def test_nothing_to_do_says_they_were_checked(self):
        text = provision.BuildResult().summary()
        self.assertIn("投流和封面文案", text)


class TestNewTable(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()
        self.workspace = mock.Mock()
        self.workspace.create_base.return_value = {"app_token": "bascnNEW", "url": "https://x"}
        self.workspace.create_table.return_value = "tblNEW"
        self.workspace.create_formula_field.return_value = True
        self.made = provision.create_monitored_table(
            self.workspace, self.settings, "甲", log=lambda *a: None)
        self.fields = self.workspace.create_table.call_args[0][2]

    def test_the_template_has_them_built_the_same_way(self):
        by_name = {f["field_name"]: f for f in self.fields}
        meta = full_meta(self.settings, drop=NAMES)
        for column in schema.diff(self.settings, meta).missing_columns:
            self.assertEqual(by_name[column.name], column.body(), column.name)
        for name in NAMES:
            self.assertIn(name, self.made["built"])

    def test_where_they_sit(self):
        """封面文案挨着文案；投流八列跟在投流维护三列后面。"""
        names = [f["field_name"] for f in self.fields]
        self.assertEqual(names[names.index("文案") + 1], "封面文案")
        start = names.index("维护效果") + 1
        self.assertEqual(tuple(names[start:start + 8]), NAMES[:8])

    def test_each_is_in_the_template_once(self):
        layout = [item for item in provision.FULL_LAYOUT if not isinstance(item, str)]
        for column in schema.BOOST_COLUMNS:
            with self.subTest(column.name):
                self.assertEqual(sum(1 for item in layout if item is column), 1)


class TestSimilarNames(unittest.TestCase):
    """缺的列表里有叫法相近的，补齐会先问人改名还是另建（页面默认选改名）。"""

    def setUp(self):
        self.settings = Settings()

    def plan(self, drop, extra):
        meta = full_meta(self.settings, drop=drop)
        for name in extra:
            meta[name] = text_column()
        return provision.plan(self.settings, meta)

    def test_generic_columns_are_not_offered(self):
        """表里一列「备注」「预算」「封面」多半是别的东西：不问改名，直接另建。"""
        plan = self.plan(NAMES, ("备注", "预算", "人群", "封面", "结果", "消耗"))
        self.assertEqual(plan.similar, {})
        self.assertEqual(sorted(c.name for c in plan.missing_columns), sorted(NAMES))

    def test_the_patrol_platform_column_is_not_offered(self):
        """「平台」是巡查列，表里有它不影响「投流平台」直接建。"""
        plan = self.plan(("投流平台",), ())
        self.assertIn(self.settings.fields.platform, full_meta(self.settings))
        self.assertEqual(plan.similar, {})
        self.assertEqual([c.name for c in plan.missing_columns], ["投流平台"])

    def test_the_same_column_written_a_bit_differently_is_offered(self):
        self.assertEqual(self.plan(("投流预算",), ("投流预算（元）",)).similar,
                         {"投流预算": "投流预算（元）"})
        self.assertEqual(self.plan(("投流平台",), ("投流 平台",)).similar,
                         {"投流平台": "投流 平台"})

    def test_cover_copy_is_never_offered_as_the_copy_column(self):
        """缺「文案」、表里有「封面文案」：那是另一列标准列，不能拿去顶。"""
        self.assertEqual(self.plan(("文案",), ()).similar, {})


if __name__ == "__main__":
    unittest.main()
