"""「补齐缺的列」也补标准业务列，表里有叫法相近的列时先问人。全部离线。

2026-12-01 负责人定：表要求统一，新建能建齐的，补齐也要补得齐。盯四件事：

* 业务列（素人编号、文案、随贴评论……）缺了体检要说、补齐要建，定义只有一份；
* 「标准」是线上在跑的表都有的那几列，不是XIWU模板的全部；线上两套叫法
  （文案 / 笔记内容……）都算有——第一版照XIWU模板报，把TUGE、SPX、BJS
  这些一直正常跑的表全报成了缺列；
* 缺「文案」、表里有「正文」这种，**不直接建**（照建就成了两列），交回去问人：
  改名、另建、先不动；没人选就一个字不碰；
* 改名只改名字：类型、选项、ui_type 原样发回去；选项列和关联列不代劳。
"""

import json
import unittest
from unittest import mock

from tests.test_feishu_provision import Captured, ok, option
from tests.test_feishu_provision import table as feishu_table
from tests.test_provision import FakeTable, full_meta
from xhsearch import feishu, provision, readout, schema, transport
from xhsearch.config import Settings


def text_column():
    return {"type": 1, "ui_type": "", "options": None}


class RenamingTable(FakeTable):
    """FakeTable + 改名 + 建公式列，都只记账。"""

    def __init__(self, meta, **kwargs):
        super().__init__(meta, **kwargs)
        self.renames = []
        self.formulas = []
        self.rename_error = None

    def rename_field(self, column, new_name, *, allow_select=False):
        if self.rename_error:
            raise feishu.FeishuError(-1, self.rename_error)
        self.renames.append((column, new_name, allow_select))

    def create_formula_field(self, column, expression, *, result_type=None):
        self.formulas.append((column, expression, result_type))
        return True


class TestBusinessColumnsAreStandard(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()

    def test_one_definition_for_the_template_and_the_checkup(self):
        """建表模板按名字引用 schema 那一份：新建和补齐建出来的是同一个样子。"""
        layout = [item for item in provision.FULL_LAYOUT if not isinstance(item, str)]
        for column in (*schema.BUSINESS_COLUMNS, *schema.TEMPLATE_ONLY_COLUMNS):
            with self.subTest(column.name):
                self.assertEqual(sum(1 for item in layout if item is column), 1)

    def test_the_screenshot_column_is_one_of_them(self):
        """「数据整理」上的 AI 捷径读的就是它。以前补齐只建「数据整理」不建它。"""
        self.assertIn(readout.SCREENSHOT_COLUMN, schema.BUSINESS_NAMES)

    def test_missing_ones_are_told_once_and_buildable(self):
        meta = full_meta(self.settings, drop=("文案", "素人编号"))
        problems = schema.schema_problems(self.settings, meta)
        self.assertEqual(len(problems), 1)
        self.assertIn("文案", problems[0])
        self.assertIn("素人编号", problems[0])
        self.assertIn("巡查不受影响", problems[0])
        self.assertIn("补齐缺的列", problems[0])
        names = [c.name for c in schema.diff(self.settings, meta).missing_columns]
        self.assertEqual(sorted(names), ["文案", "素人编号"])

    def test_only_presence_is_checked(self):
        """人工列：机器不读，类型是运营的事。「方向」改成文本不算问题。"""
        meta = full_meta(self.settings)
        meta["方向"] = text_column()
        self.assertEqual(schema.schema_problems(self.settings, meta), [])
        self.assertTrue(schema.diff(self.settings, meta).clean)

    def test_choice_columns_come_with_their_options(self):
        """新建的列没有存量数据，带着选项一次建完是纯追加。"""
        meta = full_meta(self.settings, drop=("笔记状态", "方向"))
        bodies = {c.name: c.body() for c in schema.diff(self.settings, meta).missing_columns}
        self.assertEqual([o["name"] for o in bodies["方向"]["property"]["options"]],
                         ["流量贴", "产品贴"])
        self.assertIn("重点关注⭐️",
                      [o["name"] for o in bodies["笔记状态"]["property"]["options"]])

    def test_note_status_counts_and_parent_record_does_not(self):
        """负责人定的（2026-12-01）：笔记状态算标准（11 张里 10 张有），父记录不算。"""
        self.assertIn("笔记状态", schema.BUSINESS_NAMES)
        self.assertNotIn("父记录", schema.BUSINESS_NAMES)
        self.assertIn("父记录", [c.name for c in schema.TEMPLATE_ONLY_COLUMNS])

    def test_the_other_naming_family_counts_as_present(self):
        """线上两套叫法并存（truth-vault 映射，2026-12-01）：ANSHEN、BJS、HATHERINE、
        SPX、TUGE用「笔记内容」「笔记配图」「随贴评论配图」。不缺、不建、不问改名
        ——改了名 truth-vault 的夜里同步就对不上了。"""
        meta = full_meta(self.settings, drop=("文案", "内容配图", "评论配图"))
        for name in ("笔记内容", "笔记配图", "随贴评论配图"):
            meta[name] = text_column()
        self.assertEqual(schema.schema_problems(self.settings, meta), [])
        plan = provision.plan(self.settings, meta)
        self.assertEqual(plan.missing_columns, [])
        self.assertEqual(plan.similar, {})

    def test_the_tables_that_were_flagged_by_mistake_are_clean(self):
        """TUGE_phase1、SPX、BJS-成人款：第一版把它们报成缺八列。照 truth-vault
        映射里它们的业务列搭一张表，体检一条都不该报。"""
        meta = full_meta(self.settings)
        for column in schema.BUSINESS_COLUMNS:
            meta.pop(column.name, None)
        for name in ("素人编号", "笔记内容", "方向", "随贴评论", "笔记状态", "相关截图",
                     "父记录", "笔记配图", "随贴评论配图", "观众分析"):
            meta[name] = text_column()
        self.assertEqual(schema.schema_problems(self.settings, meta), [])
        self.assertEqual(provision.plan(self.settings, meta).missing_columns, [])

    def test_template_only_columns_are_neither_checked_nor_built(self):
        """线上不是每张表都有的（笔记状态、父记录、作者……）只在新建表的模板里。"""
        meta = full_meta(self.settings)
        names = [c.name for c in provision.plan(self.settings, meta).missing_columns]
        for column in schema.TEMPLATE_ONLY_COLUMNS:
            self.assertNotIn(column.name, meta)
            self.assertNotIn(column.name, names)
        template = [item.name for item in provision.FULL_LAYOUT if not isinstance(item, str)]
        for column in schema.TEMPLATE_ONLY_COLUMNS:
            self.assertIn(column.name, template)

    def test_the_parent_record_links_to_its_own_table(self):
        column = schema.MissingColumn(name="父记录", type_code=18, type_label="单向关联",
                                      self_link=True)
        self.assertEqual(column.body(table_id="tblB"),
                         {"field_name": "父记录", "type": 18,
                          "property": {"table_id": "tblB", "multiple": False}})
        with self.assertRaises(ValueError):
            column.body()

    def test_a_new_table_passes_the_full_plan(self):
        """新建的表喂回 plan（体检 + 补齐用的那份），什么都不缺。"""
        workspace = mock.Mock()
        workspace.create_base.return_value = {"app_token": "bascnNEW", "url": "https://x"}
        workspace.create_table.return_value = "tblNEW"
        workspace.create_formula_field.return_value = True
        provision.create_monitored_table(workspace, self.settings, "甲", log=lambda *a: None)
        bodies = list(workspace.create_table.call_args[0][2]) + [
            c[0][2] for c in workspace.create_field.call_args_list]
        meta = {b["field_name"]: {"type": b["type"], "ui_type": "", "options": None}
                for b in bodies}
        for call in workspace.create_formula_field.call_args_list:
            meta[call[0][2]] = {"type": 20, "ui_type": "", "options": None}
        plan = provision.plan(self.settings, meta)
        self.assertEqual(plan.missing_columns, [])
        self.assertEqual(plan.similar, {})


class TestSimilarNames(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()

    def similar(self, drop, extra):
        meta = full_meta(self.settings, drop=drop)
        for name in extra:
            meta[name] = text_column()
        return provision.plan(self.settings, meta).similar

    def test_the_usual_other_names_are_recognised(self):
        cases = {
            ("文案", "正文"), ("方向", "内容方向"), ("随贴评论", "跟评"),
            ("随贴评论", "随帖评论"),       # 帖 / 贴
            ("文案", "文案（终稿）"),       # 多了个括号注
            ("素人编号", "素人 ID"),         # 空格、大小写
        }
        for wanted, existing in cases:
            with self.subTest(existing):
                self.assertEqual(self.similar((wanted,), (existing,)), {wanted: existing})

    def test_a_typo_in_a_machine_column_is_recognised_too(self):
        f = self.settings.fields
        self.assertEqual(self.similar((f.seed_keywords,), ("评论关健词",)),
                         {f.seed_keywords: "评论关健词"})

    def test_standard_columns_are_never_candidates(self):
        """表里有「评论配图」没有「内容配图」：「评论配图」自己就是标准列，不能拿去顶。
        模板里的列（「评论的素人编号」之于「素人编号」）也一样。"""
        self.assertEqual(self.similar(("内容配图",), ()), {})
        self.assertEqual(self.similar(("素人编号",), ("评论的素人编号",)), {})

    def test_one_existing_column_is_offered_once_to_the_best_fit(self):
        """「内容」既像「文案」（别名）又被「内容配图」包含：给更像的那个。"""
        self.assertEqual(self.similar(("文案", "内容配图"), ("内容",)), {"文案": "内容"})
        f = self.settings.fields
        self.assertEqual(self.similar(("相关截图", f.blue_word_shot), ("截图",)),
                         {"相关截图": "截图"})

    def test_unrelated_columns_are_left_alone(self):
        self.assertEqual(self.similar(("文案",), ("备用列1", "合作价格")), {})

    def test_the_old_next_check_name_is_not_a_candidate(self):
        """「下次巡查时间」是「下次检查时间」认的老叫法，不缺，也不拿去顶别的。"""
        meta = full_meta(self.settings, drop=(provision.NEXT_CHECK_COLUMN,))
        meta["下次巡查时间"] = {"type": 20, "ui_type": "", "options": None}
        plan = provision.plan(self.settings, meta)
        self.assertEqual(plan.missing_columns, [])
        self.assertEqual(plan.similar, {})


class TestConflicts(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()

    def conflict(self, wanted, existing, info, **kwargs):
        meta = full_meta(self.settings, drop=(wanted,))
        meta[existing] = info
        diff = provision.plan(self.settings, meta)
        found = provision.conflicts(diff, meta, **kwargs)
        self.assertEqual(len(found), 1)
        return found[0]

    def test_text_to_text_can_be_renamed(self):
        c = self.conflict("文案", "正文", text_column())
        self.assertTrue(c.can_rename)
        self.assertEqual((c.column, c.existing), ("文案", "正文"))
        self.assertIn("正文", c.describe())

    def test_a_choice_column_waits_for_the_option_patch_switch(self):
        """选项带 id 回填能不能保住值没验过，和补选项跟同一个开关。"""
        info = {"type": 3, "ui_type": "", "options": ["产品贴"]}
        c = self.conflict("方向", "内容方向", info)
        self.assertFalse(c.can_rename)
        self.assertIn("没在真表上验过", c.why_not)
        self.assertTrue(self.conflict("方向", "内容方向", info, allow_select_rename=True).can_rename)

    def test_a_machine_column_needs_the_right_type(self):
        """改过来机器还是读不到，改了也白改。"""
        f = self.settings.fields
        c = self.conflict(f.link, "笔记链接", {"type": 15, "ui_type": "", "options": None})
        self.assertFalse(c.can_rename)
        self.assertIn("超链接", c.why_not)

    def test_a_machine_column_says_the_machine_takes_it_over(self):
        """手记的「评论数」改成「实时数据.评论数」，之后那一格归机器写。先说清。"""
        f = self.settings.fields
        c = self.conflict(f.comment_count, "评论数", {"type": 2, "ui_type": "", "options": None})
        self.assertTrue(c.can_rename)
        self.assertIn("覆盖", c.note)

    def test_a_machine_column_candidate_of_an_exotic_subtype_is_not_renamed(self):
        """「评论数」是评分字段：类型码是数字，可评分封顶 5 星。改了名体检照样报它，
        机器写评论数也会被截——不能当普通数字放行（Codex 在 #98 上报的）。"""
        f = self.settings.fields
        c = self.conflict(f.comment_count, "评论数", {"type": 2, "ui_type": "Rating", "options": None})
        self.assertFalse(c.can_rename)
        self.assertEqual(c.existing_type, "评分")
        self.assertIn("评分", c.why_not)

    def test_an_exotic_subtype_is_fine_for_a_human_column(self):
        """人工列机器不写，子类型是运营的事：照样能改名，只提醒一句类型不一样。"""
        c = self.conflict("素人编号", "编号", {"type": 1, "ui_type": "Barcode", "options": None})
        self.assertTrue(c.can_rename)

    def test_the_panels_label_column_is_protected(self):
        c = self.conflict("文案", "正文", text_column(), protected=("正文",))
        self.assertFalse(c.can_rename)
        # 设置名不上页面（12-14 前界面小改）：说是哪一栏会空、截图发 owner（团队里没有技术，12-13 夜）。
        self.assertIn("面板「哪一条」那一栏读的就是「正文」这一列", c.why_not)
        self.assertIn("截图发 owner", c.why_not)
        self.assertNotIn("技术", c.why_not)
        self.assertNotIn("PANEL_LABEL_COLUMN", c.why_not)

    def test_a_human_column_of_another_type_can_be_renamed_with_a_note(self):
        c = self.conflict("文案", "正文", {"type": 17, "ui_type": "", "options": None})
        self.assertTrue(c.can_rename)
        self.assertIn("附件", c.note)

    def test_the_checkup_lists_them_apart_from_what_is_built_directly(self):
        meta = full_meta(self.settings, drop=("文案", "素人编号"))
        meta["正文"] = text_column()
        result = provision.check(FakeTable(meta), self.settings)
        self.assertEqual([c.name for c in result.buildable], ["素人编号"])
        self.assertEqual([c.existing for c in result.conflicts], ["正文"])
        self.assertFalse(result.ready)


class TestBuildWithConflicts(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()
        self.meta = full_meta(self.settings, drop=("文案", "素人编号"))
        self.meta["正文"] = text_column()
        self.table = RenamingTable(self.meta)

    def build(self, decisions=None, **kwargs):
        return provision.build_missing(
            self.table, provision.plan(self.settings, self.meta), meta=self.meta,
            decisions=decisions, log=lambda *a: None, **kwargs)

    def test_nothing_is_done_to_a_similar_column_until_someone_chooses(self):
        result = self.build()
        self.assertEqual([b["field_name"] for b in self.table.created], ["素人编号"])
        self.assertEqual(self.table.renames, [])
        self.assertEqual([c.column for c in result.pending], ["文案"])
        self.assertIn("等你选", result.summary())
        self.assertTrue(result.ok)

    def test_rename_renames_instead_of_building(self):
        result = self.build({"文案": {"action": "rename", "from": "正文"}})
        self.assertEqual(self.table.renames, [("正文", "文案", False)])
        self.assertEqual([b["field_name"] for b in self.table.created], ["素人编号"])
        self.assertEqual(result.renamed, [("正文", "文案")])
        self.assertEqual(result.pending, [])
        self.assertIn("正文 → 文案", result.summary())

    def test_a_rename_of_some_other_column_is_asked_again(self):
        """页面上选的时候认的是「正文」，提交时表变了：不照着一个旧选择去改名。"""
        result = self.build({"文案": {"action": "rename", "from": "别的列"}})
        self.assertEqual(self.table.renames, [])
        self.assertEqual([c.column for c in result.pending], ["文案"])

    def test_create_builds_it_next_to_the_old_one(self):
        result = self.build({"文案": {"action": "create"}})
        self.assertIn("文案", result.created)
        self.assertEqual(self.table.renames, [])

    def test_skip_leaves_it_alone(self):
        result = self.build({"文案": {"action": "skip"}})
        self.assertEqual(result.left_alone, ["文案"])
        self.assertNotIn("文案", result.created)
        self.assertEqual(result.pending, [])

    def test_a_rename_that_cannot_be_done_is_a_failure_not_a_call(self):
        self.meta["正文"] = {"type": 3, "ui_type": "", "options": []}
        result = self.build({"文案": {"action": "rename", "from": "正文"}})
        self.assertEqual(self.table.renames, [])
        self.assertFalse(result.ok)
        self.assertIn("没在真表上验过", result.failures[0])

    def test_the_option_patch_switch_lets_choice_columns_be_renamed(self):
        self.meta["正文"] = {"type": 3, "ui_type": "", "options": []}
        self.build({"文案": {"action": "rename", "from": "正文"}}, allow_option_patch=True)
        self.assertEqual(self.table.renames, [("正文", "文案", True)])

    def test_a_failed_rename_is_reported(self):
        self.table.rename_error = "1254xxx 什么都没改"
        result = self.build({"文案": {"action": "rename", "from": "正文"}})
        self.assertFalse(result.ok)
        self.assertIn("改名成「文案」失败", result.failures[0])

    def test_formulas_wait_for_a_data_column_that_is_still_being_decided(self):
        """「数据整理」在等人选：三个公式不硬建，也不算失败——定了再点一次就补上。"""
        meta = full_meta(self.settings, drop=readout.NAMES)
        meta["数据整理（AI）"] = text_column()
        table = RenamingTable(meta)
        result = provision.build_missing(table, provision.plan(self.settings, meta),
                                         meta=meta, log=lambda *a: None)
        self.assertEqual(table.created, [])
        self.assertEqual(result.failures, [])
        self.assertEqual(len(result.waiting), 3)
        self.assertEqual([c.column for c in result.pending], [readout.DATA_COLUMN])

    def test_formulas_follow_a_renamed_data_column(self):
        meta = full_meta(self.settings, drop=readout.NAMES)
        meta["数据整理（AI）"] = text_column()
        table = RenamingTable(meta)
        result = provision.build_missing(
            table, provision.plan(self.settings, meta), meta=meta, log=lambda *a: None,
            decisions={readout.DATA_COLUMN: {"action": "rename", "from": "数据整理（AI）"}})
        self.assertEqual(result.renamed, [("数据整理（AI）", readout.DATA_COLUMN)])
        self.assertEqual([b["field_name"] for b in table.created], ["曝光量", "阅读量", "互动数"])
        # 改名过来的「数据整理」原来就挂着捷径，不再叫人去挂一次。
        self.assertEqual(result.manual_steps, [])

    def test_meta_is_read_when_the_caller_did_not_pass_it(self):
        result = provision.build_missing(self.table, provision.plan(self.settings, self.meta),
                                         log=lambda *a: None)
        self.assertEqual([c.column for c in result.pending], ["文案"])


class TestBuildEverythingTheTemplateHas(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()

    def test_business_columns_follow_the_template_order(self):
        meta = full_meta(self.settings, drop=("随贴评论", "素人编号", "文案"))
        table = RenamingTable(meta)
        provision.build_missing(table, provision.plan(self.settings, meta), meta=meta,
                                log=lambda *a: None)
        self.assertEqual([b["field_name"] for b in table.created], ["素人编号", "文案", "随贴评论"])

    def test_a_self_link_is_built_against_this_table(self):
        meta = full_meta(self.settings)
        table = RenamingTable(meta, table_id="tblSELF")
        diff = schema.SchemaDiff(missing_columns=[schema.MissingColumn(
            name="父记录", type_code=18, type_label="单向关联", self_link=True)])
        provision.build_missing(table, diff, meta=meta, log=lambda *a: None)
        self.assertEqual(table.created, [{"field_name": "父记录", "type": 18,
                                          "property": {"table_id": "tblSELF",
                                                       "multiple": False}}])

    def test_the_next_check_column_is_built_last_as_a_date_formula(self):
        f = self.settings.fields
        meta = full_meta(self.settings, drop=(provision.NEXT_CHECK_COLUMN, f.consecutive_failures))
        table = RenamingTable(meta)
        result = provision.build_missing(table, provision.plan(self.settings, meta), meta=meta,
                                         log=lambda *a: None)
        self.assertEqual([b["field_name"] for b in table.created], [f.consecutive_failures])
        self.assertEqual(table.formulas, [(provision.NEXT_CHECK_COLUMN,
                                           provision.next_check_formula(self.settings),
                                           feishu.DATE_RESULT)])
        self.assertEqual(result.created, [f.consecutive_failures, provision.NEXT_CHECK_COLUMN])

    def test_nothing_to_do_names_the_business_columns_too(self):
        text = provision.BuildResult().summary()
        self.assertIn("标准业务列", text)


class TestFeishuRename(unittest.TestCase):
    """改名是 `PUT fields`：整体覆盖。只能换名字，别的原样发回去。"""

    def rename(self, raw, column="正文", new="文案", **kwargs):
        cap = Captured(ok())
        with mock.patch.object(feishu.Bitable, "token", return_value="t"), \
             mock.patch.object(feishu.Bitable, "fields_meta_raw", return_value=raw), \
             mock.patch.object(transport, "request_with_retry", cap):
            feishu_table().rename_field(column, new, **kwargs)
        return cap.calls

    def test_only_the_name_changes(self):
        raw = {"正文": {"field_id": "fld9", "field_name": "正文", "type": 2,
                        "ui_type": "Currency",
                        "property": {"formatter": "0.00", "currency_code": "CNY"}}}
        calls = self.rename(raw)
        self.assertEqual(calls[0]["method"], "PUT")
        self.assertTrue(calls[0]["url"].endswith("/fields/fld9"))
        self.assertEqual(calls[0]["body"], {
            "field_name": "文案", "type": 2, "ui_type": "Currency",
            "property": {"formatter": "0.00", "currency_code": "CNY"}})

    def test_choice_columns_send_their_options_back_with_ids_once_allowed(self):
        raw = {"达人": {"field_id": "fld1", "field_name": "达人", "type": 3,
                        "property": {"options": [option("小明", "optA", 2)]}}}
        with self.assertRaises(feishu.FeishuError):
            self.rename(raw, "达人", "作者")
        calls = self.rename(raw, "达人", "作者", allow_select=True)
        self.assertEqual(calls[0]["body"]["property"]["options"],
                         [{"id": "optA", "name": "小明", "color": 2}])

    def test_link_columns_are_refused(self):
        raw = {"上级": {"field_id": "fld1", "field_name": "上级", "type": 18,
                        "property": {"table_id": "tblB"}}}
        with self.assertRaises(feishu.FeishuError):
            self.rename(raw, "上级", "父记录", allow_select=True)

    def test_an_existing_target_name_is_refused(self):
        raw = {"正文": {"field_id": "fld1", "field_name": "正文", "type": 1},
               "文案": {"field_id": "fld2", "field_name": "文案", "type": 1}}
        with self.assertRaises(feishu.FeishuError):
            self.rename(raw)

    def test_a_missing_column_is_refused(self):
        with self.assertRaises(feishu.FeishuError):
            self.rename({})


class TestPanelHandsTheChoicesThrough(unittest.TestCase):
    def test_decisions_reach_the_build_and_pending_comes_back(self):
        from xhsearch import panel
        projects = panel.Projects.__new__(panel.Projects)
        projects.settings = Settings()
        projects.config = mock.Mock(allow_option_patch=False, label_column="笔记内容")
        projects.log = lambda *a: None
        meta = full_meta(projects.settings, drop=("文案",))
        meta["正文"] = text_column()
        table = RenamingTable(meta)
        projects._bitable = lambda *a: table
        projects._settings_for_table = lambda _tid: projects.settings
        result = panel.Projects.build(projects, "bascnA", "tblB")
        self.assertEqual([c.column for c in result.pending], ["文案"])
        result = panel.Projects.build(projects, "bascnA", "tblB",
                                      decisions={"文案": {"action": "rename", "from": "正文"}})
        self.assertEqual(table.renames, [("正文", "文案", False)])
        json.dumps(panel._conflict_json(provision.Conflict("文案", "文本", "正文", "文本")),
                   ensure_ascii=False)


if __name__ == "__main__":
    unittest.main()
