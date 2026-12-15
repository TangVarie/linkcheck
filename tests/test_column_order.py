"""建表和补列按面板上存的默认列顺序来（2026-12-08 起）。全部离线，不发任何请求。

2026-12-08 在真飞书上验过：建表时一次带上的列，表里就是发出去的先后；建完再补的
5 列落在最后；新建的视图按建表时的先后。这个文件盯这几件事：

* 没存过 = 和以前发的一模一样；存的顺序认不出的名字跳过、缺的按标准顺序补在后面、
  建完再补的 5 列永远在最后、第一列只能是文本 / 数字 / 日期；
* 存的时候带 base：两个人同时存，后存的那个被拦下（「刚有人改过，刷新再改」），
  上一份留着能恢复；
* 读不到、存坏了不挡建表，按标准顺序建，结果里说一句；
* 补列也按这个先后建，公式要引用的列照样先建，补完逐列说拖到哪一列后面；
* 「叫法相近的列」认哪一列不受存的顺序影响。
"""

import json
import random
import re
import shutil
import subprocess
import unittest
from unittest import mock

from tests import test_panel as panel_tests
from tests.test_business_columns import RenamingTable, text_column
from tests.test_provision import FakeTable, fake_workspace, full_meta
from xhsearch import feishu, panel, panel_settings, panel_view, provision, readout, schema
from xhsearch.config import Settings

TAIL = ("曝光量", "阅读量", "互动数", "父记录", "下次检查时间")


def quiet(*_a):
    return None


def standard_names(settings=None):
    fields, _deferred, _skipped = provision.template_fields(settings or Settings())
    return [body["field_name"] for body in fields]


def stored_with(*first, settings=None):
    """把这几列挪到最前面，其余照标准顺序。"""
    rest = [n for n in standard_names(settings) if n not in first]
    return list(first) + rest


def fresh_base_tables():
    """刚建好的 base 里只有飞书自带的那张默认表（id 和 fake_workspace 的 default_table_id 一样）。"""
    return [{"table_id": "t0", "name": "数据表"}]


def subjects(lines):
    """每一句拖列提示说的是哪几列（不算「拖到「X」后面」里的 X）。"""
    out = []
    for line in lines:
        if "按默认顺序就排在最后" in line:
            out += re.findall(r"「(.+?)」", line)
        else:
            out.append(re.match(r"「(.+?)」", line).group(1))
    return out


class TestOrderedFields(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()
        self.fields, deferred, _ = provision.template_fields(self.settings)
        self.tail = tuple(c.name for c in deferred)
        self.names = [b["field_name"] for b in self.fields]

    def order(self, stored):
        out, notes = provision.ordered_fields(self.fields, stored, tail=self.tail)
        return [b["field_name"] for b in out], notes

    def test_nothing_stored_keeps_the_template_exactly(self):
        out, notes = provision.ordered_fields(self.fields, None, tail=self.tail)
        self.assertEqual(notes, [])
        self.assertEqual(len(out), len(self.fields))
        for got, sent_before in zip(out, self.fields):
            self.assertIs(got, sent_before)

    def test_empty_list_counts_as_nothing_stored(self):
        self.assertEqual(self.order([]), (self.names, []))

    def test_a_stored_order_is_followed(self):
        stored = [self.names[0]] + list(reversed(self.names[1:]))
        names, notes = self.order(stored)
        self.assertEqual(names, stored)
        self.assertEqual(notes, [])
        out, _ = provision.ordered_fields(self.fields, stored, tail=self.tail)
        by_name = {b["field_name"]: b for b in self.fields}
        for body in out:
            self.assertIs(body, by_name[body["field_name"]])

    def test_unknown_names_are_dropped_and_named(self):
        names, notes = self.order(["没有这列甲", *self.names, "没有这列乙"])
        self.assertEqual(names, self.names)
        self.assertEqual(len(notes), 1)
        self.assertIn("2 列", notes[0])
        self.assertIn("「没有这列甲」", notes[0])
        self.assertIn("「没有这列乙」", notes[0])

    def test_a_long_unknown_list_is_cut_short(self):
        junk = [f"没有这列{i}" for i in range(12)]
        _names, notes = self.order([*junk, *self.names])
        self.assertIn("12 列", notes[0])
        self.assertTrue(notes[0].endswith("等"))
        self.assertNotIn("没有这列11", notes[0])

    def test_duplicates_are_dropped(self):
        names, notes = self.order(self.names + self.names[:5] + [" " + self.names[3] + " "])
        self.assertEqual(names, self.names)
        self.assertEqual(notes, [])

    def test_missing_template_columns_are_appended_in_standard_order(self):
        head = [self.names[0], self.names[5], self.names[2]]
        names, notes = self.order(head)
        self.assertEqual(names[:3], head)
        self.assertEqual(names[3:], [n for n in self.names if n not in head])
        self.assertEqual(len(notes), 1)
        self.assertIn(f"{len(self.names) - 3} 列", notes[0])
        self.assertIn("排在了最后", notes[0])

    def test_tail_names_in_a_stored_order_are_ignored(self):
        names, notes = self.order(["曝光量", *self.names, "父记录", "下次检查时间"])
        self.assertEqual(names, self.names)
        self.assertEqual(notes, [], "建完再补的列不算「认不出」")

    def test_a_first_column_that_cannot_be_primary_falls_back(self):
        names, notes = self.order(stored_with("内容配图"))
        self.assertEqual(names[:2], ["素人编号", "内容配图"])
        self.assertEqual(sorted(names), sorted(self.names))
        self.assertEqual(len(notes), 1)
        self.assertIn("文本、数字或日期", notes[0])
        self.assertIn("「内容配图」（附件）", notes[0])
        self.assertIn("「素人编号」", notes[0])

    def test_number_and_date_can_be_first(self):
        for first in ("发布时间", "投流预算"):
            with self.subTest(first):
                names, notes = self.order(stored_with(first))
                self.assertEqual(names[0], first)
                self.assertEqual(notes, [])

    def test_corrupt_shapes_fall_back_to_standard(self):
        for bad in ("abc", {}, [1], [None], 7):
            with self.subTest(bad):
                self.assertEqual(self.order(bad), (self.names, [provision.ORDER_BAD_SHAPE]))

    def test_nothing_known_left_falls_back_to_standard(self):
        names, notes = self.order(["没有这列甲", "曝光量"])
        self.assertEqual(names, self.names)
        self.assertEqual(len(notes), 1)
        self.assertIn("没有这列甲", notes[0])

    def test_standard_first_column_is_a_primary_type(self):
        self.assertEqual(self.names[0], "素人编号")
        self.assertIn(self.fields[0]["type"], provision.PRIMARY_TYPES)

    def test_every_column_kept_exactly_once(self):
        rng = random.Random(20261208)
        for _ in range(50):
            stored = list(self.names)
            rng.shuffle(stored)
            stored = stored[:rng.randint(0, len(stored))]
            stored += rng.sample(["没有这列", "曝光量", " ", "", stored[0] if stored else "x"], 3)
            rng.shuffle(stored)
            names, _notes = self.order(stored)
            self.assertEqual(sorted(names), sorted(self.names))
            self.assertEqual(len(names), len(set(names)))
            types = {b["field_name"]: b["type"] for b in self.fields}
            self.assertIn(types[names[0]], provision.PRIMARY_TYPES)


class TestEffectiveOrder(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()

    def test_standard_is_create_order_plus_the_five_tail_columns(self):
        order = provision.effective_order(self.settings)
        self.assertEqual(list(order.names), standard_names())
        self.assertEqual(len(order.names), 65)
        self.assertEqual(order.tail, TAIL)
        self.assertEqual(len(order.full()), 70)
        self.assertEqual(order.source, "standard")
        self.assertEqual(order.notes, ())

    def test_tail_is_fixed_whatever_is_stored(self):
        stored = ["下次检查时间", "父记录", *reversed(standard_names()), "曝光量"]
        stored.remove("素人编号")
        stored.insert(2, "素人编号")
        order = provision.effective_order(self.settings, stored)
        self.assertEqual(order.tail, TAIL)
        self.assertEqual(order.full()[-5:], TAIL)
        self.assertEqual(order.names[0], "素人编号")

    def test_source_is_stored_only_when_it_differs(self):
        self.assertEqual(provision.effective_order(self.settings, standard_names()).source,
                         "standard")
        self.assertEqual(provision.effective_order(self.settings, stored_with("发布时间")).source,
                         "stored")

    def test_order_json_marks_tail_and_first_column_types(self):
        rows = provision.order_json(provision.effective_order(self.settings))
        self.assertEqual(len(rows), 70)
        self.assertEqual(rows[0], {"name": "素人编号", "type": "文本", "tail": False,
                                   "can_be_first": True})
        by_name = {r["name"]: r for r in rows}
        self.assertTrue(by_name["发布时间"]["can_be_first"])
        self.assertTrue(by_name["投流预算"]["can_be_first"])
        self.assertFalse(by_name["内容配图"]["can_be_first"])
        self.assertEqual([r["name"] for r in rows[-5:]], list(TAIL))
        for row in rows[-5:]:
            self.assertTrue(row["tail"])
            self.assertFalse(row["can_be_first"])
        self.assertEqual(by_name["曝光量"]["type"], "公式")
        json.dumps(rows, ensure_ascii=False)


class TestStoredValue(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()
        self.names = standard_names()
        self.a = stored_with("发布时间")
        self.b = stored_with("投流预算")

    def save(self, current, payload, now=1_000):
        return provision.save_order(current, payload, self.settings, now)

    def test_reads_the_list(self):
        self.assertEqual(provision.stored_order({"at": 1, "order": ["甲", "乙"]}),
                         (["甲", "乙"], ""))

    def test_null_order_means_standard(self):
        self.assertEqual(provision.stored_order({"at": 1, "order": None}), (None, ""))

    def test_never_stored(self):
        self.assertEqual(provision.stored_order(None), (None, ""))
        self.assertEqual(provision.stored_order({}), (None, ""))
        self.assertIsNone(provision.order_at(None))
        self.assertIsNone(provision.order_at({}))

    def test_bad_shapes_give_a_note(self):
        for bad in ("x", [1], {"order": "abc"}, {"order": [1]}):
            with self.subTest(bad):
                self.assertEqual(provision.stored_order(bad), (None, provision.ORDER_BAD_SHAPE))

    def test_save_needs_the_current_base(self):
        with self.assertRaises(provision.OrderConflict) as caught:
            self.save({"at": 5, "order": None}, {"base": 4, "order": self.a})
        self.assertIn("刚有人改过，刷新再改", str(caught.exception))
        with self.assertRaises(provision.OrderConflict):
            self.save({"at": 5, "order": None}, {"base": None, "order": self.a})

    def test_first_save_needs_a_null_base(self):
        with self.assertRaises(provision.OrderConflict):
            self.save({}, {"base": 5, "order": self.a})
        value, _ = self.save({}, {"base": None, "order": self.a})
        self.assertEqual(value["order"], self.a)

    def test_save_stores_the_normalized_order_and_keeps_previous(self):
        value, notes = self.save({"at": 5, "order": None},
                                 {"base": 5, "order": ["发布时间", " 素人编号", "没有这列", "曝光量"]})
        self.assertEqual(value["at"], 1_000)
        self.assertEqual(value["order"][:2], ["发布时间", "素人编号"])
        self.assertEqual(sorted(value["order"]), sorted(self.names))
        self.assertNotIn("曝光量", value["order"])
        self.assertEqual(value["previous"], {"at": 5, "order": None})
        self.assertTrue(any("没有这列" in n for n in notes))
        self.assertTrue(any("排在了最后" in n for n in notes))

    def test_saving_the_standard_order_stores_null(self):
        value, _ = self.save({"at": 5, "order": self.a}, {"base": 5, "order": self.names})
        self.assertIsNone(value["order"])
        self.assertEqual(value["previous"], {"at": 5, "order": self.a})

    def test_save_refuses_a_first_column_that_cannot_be_primary(self):
        for order in (stored_with("内容配图"), ["没有这列", "曝光量", *stored_with("评论配图")]):
            with self.subTest(order[:3]), self.assertRaises(ValueError) as caught:
                self.save({}, {"base": None, "order": order})
            self.assertIn("第一列只能放文本、数字或日期", str(caught.exception))
            self.assertNotIsInstance(caught.exception, provision.OrderConflict)

    def test_save_refuses_a_non_list_or_too_long_order(self):
        for order in ("素人编号", None, [1], ["素人编号", "长" * 65], ["素人编号"] * 201):
            with self.subTest(str(order)[:20]), self.assertRaises(ValueError) as caught:
                self.save({}, {"base": None, "order": order})
            self.assertEqual(str(caught.exception), provision.SAVE_BAD_ORDER)

    def test_standard_action_clears_and_keeps_previous(self):
        value, _ = self.save({"at": 5, "order": self.a}, {"base": 5, "action": "standard"})
        self.assertEqual(value, {"at": 1_000, "order": None,
                                 "previous": {"at": 5, "order": self.a}})

    def test_previous_action_swaps_and_swaps_back(self):
        current = {"at": 5, "order": self.a, "previous": {"at": 3, "order": self.b}}
        once, _ = self.save(current, {"base": 5, "action": "previous"})
        self.assertEqual(once, {"at": 1_000, "order": self.b,
                                "previous": {"at": 5, "order": self.a}})
        twice, _ = self.save(once, {"base": 1_000, "action": "previous"})
        self.assertEqual(twice, {"at": 1_001, "order": self.a,
                                 "previous": {"at": 1_000, "order": self.b}})

    def test_previous_without_one_is_refused(self):
        for current in ({}, {"at": 5, "order": self.a}):
            with self.subTest(current), self.assertRaises(ValueError) as caught:
                self.save(current, {"base": provision.order_at(current), "action": "previous"})
            self.assertEqual(str(caught.exception), provision.SAVE_NO_PREVIOUS)

    def test_unchanged_save_keeps_the_version(self):
        current = {"at": 5, "order": self.a, "previous": {"at": 3, "order": None}}
        value, notes = self.save(current, {"base": 5, "order": self.a})
        self.assertIs(value, current)
        self.assertEqual(notes, [])

    def test_a_bad_shape_is_replaced_even_by_the_standard_order(self):
        value, _ = self.save({"at": 5, "order": "abc"}, {"base": 5, "action": "standard"})
        self.assertEqual(value["order"], None)
        self.assertEqual(value["at"], 1_000)

    def test_at_is_monotonic(self):
        value, _ = self.save({"at": 5_000, "order": None}, {"base": 5_000, "order": self.a},
                             now=1_000)
        self.assertEqual(value["at"], 5_001)

    def test_unknown_action_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            self.save({}, {"base": None, "action": "delete"})
        self.assertEqual(str(caught.exception), provision.SAVE_BAD_ACTION)
        for body in ("x", ["base"], None):
            with self.subTest(body), self.assertRaises(ValueError) as caught:
                self.save({}, body)
            self.assertEqual(str(caught.exception), provision.SAVE_BAD_BODY)

    def test_shape_is_checked_before_the_base(self):
        """形状不对是 400，不是「刚有人改过」：请求本身不对，刷新也没用。"""
        with self.assertRaises(ValueError) as caught:
            self.save({"at": 5, "order": None}, {"base": 4, "order": "素人编号"})
        self.assertNotIsInstance(caught.exception, provision.OrderConflict)
        self.assertEqual(str(caught.exception), provision.SAVE_BAD_ORDER)

    def test_check_save_request_needs_no_current_value(self):
        settings = Settings()
        self.assertEqual(provision.check_save_request({"order": self.a}, settings), "save")
        self.assertEqual(provision.check_save_request({"action": "previous"}, settings), "previous")
        for body, why in (("x", provision.SAVE_BAD_BODY), ({"action": "nope"}, provision.SAVE_BAD_ACTION),
                          ({"order": "x"}, provision.SAVE_BAD_ORDER)):
            with self.subTest(body), self.assertRaises(ValueError) as caught:
                provision.check_save_request(body, settings)
            self.assertEqual(str(caught.exception), why)
        with self.assertRaises(ValueError) as caught:
            provision.check_save_request({"order": stored_with("内容配图")}, settings)
        self.assertIn("第一列只能放", str(caught.exception))

    def test_bool_base_is_a_conflict(self):
        with self.assertRaises(provision.OrderConflict):
            self.save({"at": 1, "order": None}, {"base": True, "order": self.a})
        self.assertIsNone(provision.order_at({"at": True}))


class TestCreateUsesTheOrder(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()
        self.standard, deferred, _ = provision.template_fields(self.settings)
        self.tail = [c.name for c in deferred]

    def make(self, order=None, notes=(), workspace=None, **kwargs):
        workspace = workspace or fake_workspace()
        made = provision.create_monitored_table(
            workspace, self.settings, "甲", order=order, order_notes=notes,
            log=quiet, **kwargs)
        return workspace, made

    def test_nothing_stored_sends_exactly_what_it_sent_before(self):
        for order in (None, provision.effective_order(self.settings)):
            with self.subTest(order is None):
                workspace, made = self.make(order)
                args, kwargs = workspace.create_table.call_args
                self.assertEqual(args[2], self.standard)
                self.assertEqual(kwargs, {"default_view_name": "全部"})
                self.assertEqual(made["view_name"], "全部")
                self.assertEqual(made["order_source"], "standard")

    def test_a_stored_order_is_what_create_table_receives(self):
        order = provision.effective_order(
            self.settings, ["发布时间", "素人编号", *reversed(standard_names())])
        workspace, made = self.make(order)
        sent = workspace.create_table.call_args[0][2]
        self.assertEqual([b["field_name"] for b in sent], list(order.names))
        by_name = {b["field_name"]: b for b in self.standard}
        for body in sent:
            self.assertEqual(body, by_name[body["field_name"]])
        self.assertEqual(made["order_source"], "stored")

    def test_tail_columns_still_added_after_in_fixed_order(self):
        order = provision.effective_order(self.settings, stored_with("投流预算"))
        workspace, made = self.make(order)
        added = []
        for call in workspace.method_calls:
            if call[0] == "create_field":
                added.append(call[1][2]["field_name"])
            elif call[0] == "create_formula_field":
                added.append(call[1][2])
        self.assertEqual(added, self.tail)
        self.assertEqual(made["built"][:65], list(order.names))
        self.assertEqual(made["built"][-5:], self.tail)
        self.assertEqual(made["columns"], 70)

    def test_result_has_source_notes_and_tail_line(self):
        order = provision.effective_order(self.settings, stored_with("发布时间"))
        _workspace, made = self.make(order)
        notes = made["order_notes"]
        self.assertEqual(notes[0], provision.SRC_STORED.format(x="发布时间"))
        self.assertIn("排在最后", notes[-1])
        for name in self.tail:
            self.assertIn(f"「{name}」", notes[-1])
        _workspace, made = self.make()
        self.assertEqual(made["order_notes"][0], provision.SRC_STANDARD)

    def test_read_notes_come_first_in_the_result(self):
        order = provision.effective_order(self.settings, stored_with("内容配图"))
        _workspace, made = self.make(order, notes=["读的时候出的问题"])
        notes = made["order_notes"]
        self.assertEqual(notes[1], "读的时候出的问题")
        self.assertIn("文本、数字或日期", notes[2])
        self.assertIn("排在最后", notes[-1])

    def test_a_rejected_first_request_is_retried_once_the_old_way(self):
        """飞书明确拒了（参数类的错误码），新 base 里也确实没有这张表：照以前的请求再建一次。"""
        workspace = fake_workspace()
        workspace.create_table.side_effect = [feishu.FeishuError(1254001, "参数不对"), "tblNEW"]
        workspace.list_tables.return_value = [{"table_id": "t0", "name": "数据表"}]
        order = provision.effective_order(self.settings, stored_with("发布时间"))
        _workspace, made = self.make(order, workspace=workspace)
        self.assertEqual(workspace.create_table.call_count, 2)
        # 先查、再重发：查的是刚建的那个 base。
        self.assertEqual([c[0] for c in workspace.method_calls][:4],
                         ["create_base", "create_table", "list_tables", "create_table"])
        workspace.list_tables.assert_called_once_with("bascnNEW")
        args, kwargs = workspace.create_table.call_args_list[1]
        self.assertEqual(args[2], self.standard)
        self.assertEqual(kwargs, {})
        self.assertTrue(any(n.startswith("飞书没收第一次的建表请求") and "参数不对" in n
                            for n in made["order_notes"]))
        self.assertEqual(made["view_name"], "")
        self.assertEqual(made["order_source"], "standard")
        self.assertEqual(made["order_notes"][0], provision.SRC_STANDARD)
        self.assertEqual(made["built"][:65], standard_names())

    def test_a_network_error_is_not_retried(self):
        """不知道建没建上（网络断了、回包不是 JSON），重发可能多出一张表。"""
        workspace = fake_workspace()
        workspace.create_table.side_effect = feishu.FeishuError(-1, "响应不是 JSON")
        workspace.list_tables.return_value = fresh_base_tables()
        with self.assertRaises(feishu.FeishuError):
            self.make(provision.effective_order(self.settings, stored_with("发布时间")),
                      workspace=workspace)
        self.assertEqual(workspace.create_table.call_count, 1)
        workspace.list_tables.assert_not_called()

    def test_an_inconclusive_code_is_never_resent(self):
        """飞书回的是「忙 / 自己出错 / 超时」这类码：说明不了请求本身不对，第一张表
        还可能其实建上了。不重发、不查，原样报出去（和网络断了一样）。"""
        order = provision.effective_order(self.settings, stored_with("发布时间"))
        for code in (1254002, 1255001, 1254290, 1254291, 1254607, 1255040):
            with self.subTest(code=code):
                workspace = fake_workspace()
                workspace.create_table.side_effect = [feishu.FeishuError(code, "甲"), "tblNEW"]
                workspace.list_tables.return_value = fresh_base_tables()
                with self.assertRaises(feishu.FeishuError) as caught:
                    self.make(order, workspace=workspace)
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(workspace.create_table.call_count, 1)
                workspace.list_tables.assert_not_called()
                workspace.create_field.assert_not_called()

    def test_a_same_named_table_in_the_new_base_is_not_built_again(self):
        """明确拒了，可新 base 里已经有同名的表：第一次可能其实建上了，不重发，报错点名 base。
        面板只显示 `msg`，所以第一次的错误码要在 msg 里；错误码、提示原样留着，链上第一次的错。"""
        workspace = fake_workspace()
        first = feishu.FeishuError(1254001, "参数不对", "先看这条提示")
        workspace.create_table.side_effect = [first, "tblNEW"]
        workspace.list_tables.return_value = [{"table_id": "t0", "name": "数据表"},
                                              {"table_id": "tblOLD", "name": "甲"}]
        with self.assertRaises(feishu.FeishuError) as caught:
            self.make(provision.effective_order(self.settings, stored_with("发布时间")),
                      workspace=workspace)
        self.assertEqual(workspace.create_table.call_count, 1)
        workspace.create_field.assert_not_called()
        self.assertEqual(caught.exception.code, 1254001)
        self.assertEqual(caught.exception.hint, "先看这条提示")
        self.assertIs(caught.exception.__cause__, first)
        text = caught.exception.msg
        self.assertTrue(text.startswith("表没建成"), text)
        self.assertIn("[1254001] 参数不对", text)
        self.assertIn("scnNEW", text)
        self.assertIn("「甲」", text)
        self.assertIn("可能", text)
        # base 这时还没给任何人开权限（表建好才开）：别叫人自己去看，截图发 owner（团队里没有工程，12-13 夜）。
        self.assertNotIn("看一眼", text)
        self.assertIn("开权限", text)
        self.assertIn("截图发 owner", text)
        self.assertNotIn("工程", text)

    def test_any_table_besides_the_default_one_is_not_built_again(self):
        """base 是刚建的：除了飞书自带的那张默认表，别的表不管叫什么都可能是第一次建上的
        （名字飞书可能改过）。不重发，报错里说出那张表的名字。"""
        workspace = fake_workspace()
        workspace.create_table.side_effect = [feishu.FeishuError(1254001, "参数不对"), "tblNEW"]
        workspace.list_tables.return_value = fresh_base_tables() + [
            {"table_id": "tblOLD", "name": "甲 (1)"}]
        with self.assertRaises(feishu.FeishuError) as caught:
            self.make(provision.effective_order(self.settings, stored_with("发布时间")),
                      workspace=workspace)
        self.assertEqual(workspace.create_table.call_count, 1)
        workspace.create_field.assert_not_called()
        text = str(caught.exception)
        self.assertIn("scnNEW", text)
        self.assertIn("「甲 (1)」", text)
        self.assertIn("可能", text)

    def test_a_listing_without_the_default_table_is_not_trusted(self):
        """读到的列表里连飞书自带的那张默认表都没有，这份列表就说明不了「表没建上」：
        回包没带错误码也没带数据时 `_check` 当成功、`list_tables` 读出空列表。不重发。"""
        order = provision.effective_order(self.settings, stored_with("发布时间"))
        cases = {
            "empty listing": ("t0", []),
            "default table missing": ("t0", [{"table_id": "t9", "name": "数据表"}]),
            "base came back without a default table id": ("", fresh_base_tables()),
        }
        for label, (default_id, listing) in cases.items():
            with self.subTest(label):
                workspace = fake_workspace()
                workspace.create_base.return_value = {
                    "app_token": "bascnNEW", "url": "https://x", "default_table_id": default_id}
                workspace.create_table.side_effect = [feishu.FeishuError(1254001, "参数不对"),
                                                      "tblNEW"]
                workspace.list_tables.return_value = listing
                with self.assertRaises(feishu.FeishuError) as caught:
                    self.make(order, workspace=workspace)
                self.assertEqual(workspace.create_table.call_count, 1)
                workspace.create_field.assert_not_called()
                text = str(caught.exception)
                self.assertIn("scnNEW", text)
                self.assertIn(provision.HELD_NO_DEFAULT, text)
                self.assertIn("可能", text)

    def test_a_project_named_like_the_default_table_is_still_retried(self):
        """项目名碰巧和飞书默认表同名：base 里只有那张默认表，照样重发，不说「可能建上了」。"""
        workspace = fake_workspace()
        workspace.create_table.side_effect = [feishu.FeishuError(1254001, "参数不对"), "tblNEW"]
        workspace.list_tables.return_value = fresh_base_tables()
        made = provision.create_monitored_table(
            workspace, self.settings, "数据表",
            order=provision.effective_order(self.settings, stored_with("发布时间")),
            log=quiet)
        self.assertEqual(workspace.create_table.call_count, 2)
        self.assertEqual(made["table_id"], "tblNEW")
        self.assertEqual(made["order_source"], "standard")

    def test_an_unreadable_new_base_is_not_built_again(self):
        """明确拒了，但查不了新 base 里有没有这张表：拿不准就不重发，报错点名 base。"""
        order = provision.effective_order(self.settings, stored_with("发布时间"))
        failures = {
            "[-1] 响应不是 JSON": feishu.FeishuError(-1, "响应不是 JSON"),
            "[1254002] Fail": feishu.FeishuError(1254002, "Fail"),
            "[91403] Forbidden": feishu.FeishuError(91403, "Forbidden", "多行的\n提示"),
            "OSError: 断了": OSError("断了"),
        }
        for detail, failure in failures.items():
            with self.subTest(detail):
                workspace = fake_workspace()
                first = feishu.FeishuError(1254001, "参数不对")
                workspace.create_table.side_effect = [first, "tblNEW"]
                workspace.list_tables.side_effect = failure
                with self.assertRaises(feishu.FeishuError) as caught:
                    self.make(order, workspace=workspace)
                self.assertEqual(workspace.create_table.call_count, 1)
                workspace.create_field.assert_not_called()
                self.assertEqual(caught.exception.code, 1254001)
                self.assertIs(caught.exception.__cause__, first)
                text = caught.exception.msg
                self.assertIn("scnNEW", text)
                self.assertIn("可能", text)
                self.assertIn("[1254001] 参数不对", text)
                # 读的那次错只放一行「[码] 原文」：不套「飞书接口报错」、不带换行的提示。
                self.assertIn(f"（{detail}）", text)
                self.assertNotIn("飞书接口报错", text)
                self.assertNotIn("\n", text)

    def test_a_second_rejection_raises(self):
        workspace = fake_workspace()
        workspace.create_table.side_effect = [feishu.FeishuError(1254001, "甲"),
                                              feishu.FeishuError(1254002, "乙")]
        workspace.list_tables.return_value = fresh_base_tables()
        with self.assertRaises(feishu.FeishuError) as caught:
            self.make(workspace=workspace)
        self.assertEqual(caught.exception.code, 1254002)
        self.assertEqual(workspace.create_table.call_count, 2)

    def test_the_old_request_is_not_sent_twice(self):
        """第一次发的就是以前的请求（标准顺序、不起名）：没什么可退的，照旧报错。"""
        workspace = fake_workspace()
        workspace.create_table.side_effect = feishu.FeishuError(1254001, "甲")
        workspace.list_tables.return_value = fresh_base_tables()
        with self.assertRaises(feishu.FeishuError):
            self.make(workspace=workspace, view_name="")
        self.assertEqual(workspace.create_table.call_count, 1)
        workspace.list_tables.assert_not_called()


class TestFillUsesTheOrder(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()
        self.f = self.settings.fields

    def names(self, diff):
        return [c.name for c in diff.missing_columns]

    def build(self, meta, order=None, table=None, **kwargs):
        order = order or provision.effective_order(self.settings)
        table = table or RenamingTable(meta)
        diff = provision.plan(self.settings, meta, order=order)
        result = provision.build_missing(table, diff, meta=meta, order=order, log=quiet,
                                         **kwargs)
        return table, result

    def test_plan_without_an_order_builds_the_same_set_of_columns(self):
        drop = ("文案", "投流预算", "随贴评论", provision.NEXT_CHECK_COLUMN, *readout.NAMES,
                self.f.negative_status, "维护效果")
        meta = full_meta(self.settings, drop=drop)
        meta["正文"] = text_column()
        got = provision.plan(self.settings, meta)
        old = schema.diff(self.settings, meta)
        layout = {n: i for i, n in enumerate(provision._layout_names(self.settings))}
        old.missing_columns.sort(key=lambda c: layout.get(c.name, len(layout)))
        old.missing_columns.append(got.missing_columns[-1])
        before = [c.name for c in old.missing_columns]
        self.assertEqual(sorted(self.names(got)), sorted(before))
        self.assertEqual(got.similar, schema.similar_columns(
            old.missing_columns, meta, schema.standard_names(self.settings)))
        self.assertEqual(got.similar, {"文案": "正文"})
        self.assertEqual([n for n in self.names(got) if n not in TAIL],
                         [n for n in before if n not in TAIL])
        self.assertEqual(self.names(got)[-4:], ["曝光量", "阅读量", "互动数", "下次检查时间"])

    def test_missing_columns_follow_the_stored_order(self):
        wanted = ["投流预算", "方向", "文案", "素人编号"]
        meta = full_meta(self.settings, drop=wanted)
        order = provision.effective_order(self.settings, stored_with(*wanted))
        self.assertEqual(self.names(provision.plan(self.settings, meta, order=order)), wanted)
        table, result = self.build(meta, order)
        self.assertEqual([b["field_name"] for b in table.created], wanted)
        self.assertEqual(result.created, wanted)

    def test_columns_a_formula_needs_still_come_first(self):
        f = self.f
        drop = (f.publish_time, f.last_updated, f.refresh_status, f.consecutive_failures,
                *readout.NAMES, provision.NEXT_CHECK_COLUMN, "文案")
        meta = full_meta(self.settings, drop=drop)
        rng = random.Random(1208)
        for _ in range(20):
            shuffled = standard_names()
            rng.shuffle(shuffled)
            order = provision.effective_order(self.settings, ["素人编号", *shuffled])
            names = self.names(provision.plan(self.settings, meta, order=order))
            for column in provision.plan(self.settings, meta, order=order).missing_columns:
                for need in column.needs:
                    if need in names:
                        self.assertLess(names.index(need), names.index(column.name))
            self.assertEqual(names[-1], provision.NEXT_CHECK_COLUMN)
            table, result = self.build(meta, order)
            self.assertTrue(result.ok, result.failures)

    def test_similar_names_do_not_depend_on_the_stored_order(self):
        meta = full_meta(self.settings, drop=("随贴评论", "评论配图"))
        meta["评论"] = text_column()
        standard = provision.plan(self.settings, meta)
        self.assertEqual(standard.similar, {"随贴评论": "评论"})
        order = provision.effective_order(self.settings,
                                          ["素人编号", "评论配图", "随贴评论"])
        stored = provision.plan(self.settings, meta, order=order)
        self.assertEqual(self.names(stored), ["评论配图", "随贴评论"])
        self.assertEqual(stored.similar, {"随贴评论": "评论"})

    def test_columns_outside_the_order_go_before_the_tail(self):
        self.settings.search_check = True
        meta = full_meta(self.settings, drop=readout.NAMES)
        names = self.names(provision.plan(self.settings, meta))
        keywords = self.f.search_keywords
        self.assertIn(keywords, names)
        self.assertLess(names.index("数据整理"), names.index(keywords))
        self.assertLess(names.index(keywords), names.index("曝光量"))

    def test_placement_says_where_to_drag_each_column(self):
        meta = full_meta(self.settings, drop=("投流预算", "投流人群"))
        _table, result = self.build(meta)
        self.assertEqual(result.placement, ["「投流预算」拖到「维护效果」后面",
                                            "「投流人群」拖到「投流预算」后面"])

    def test_placement_follows_the_stored_order(self):
        meta = full_meta(self.settings, drop=("投流预算",))
        order = provision.effective_order(self.settings, stored_with("发布时间", "投流预算"))
        _table, result = self.build(meta, order)
        self.assertEqual(result.placement, ["「投流预算」拖到「发布时间」后面"])

    def test_placement_uses_the_tables_own_name_for_the_anchor(self):
        meta = full_meta(self.settings, drop=("文案", "封面文案"))
        meta["笔记内容"] = text_column()
        _table, result = self.build(meta)
        self.assertEqual(result.created, ["封面文案"])
        self.assertEqual(result.placement, ["「封面文案」拖到「笔记内容」后面"])

    def test_placement_skips_absent_columns(self):
        meta = full_meta(self.settings, drop=("内容配图",))
        self.assertNotIn("找人备注", meta)
        _table, result = self.build(meta)
        self.assertEqual(result.placement, ["「内容配图」拖到「方向」后面"])

    def test_placement_for_a_new_first_column(self):
        meta = full_meta(self.settings, drop=("素人编号",))
        _table, result = self.build(meta)
        self.assertEqual(result.placement, [provision.HINT_FIRST.format(c="素人编号")])
        self.assertIn("拖到最前面", result.placement[0])

    def test_renamed_columns_are_anchors_under_their_new_name(self):
        meta = full_meta(self.settings, drop=("文案", "封面文案"))
        meta["正文"] = text_column()
        _table, result = self.build(meta, decisions={"文案": {"action": "rename", "from": "正文"}})
        self.assertEqual(result.renamed, [("正文", "文案")])
        self.assertEqual(result.placement, ["「封面文案」拖到「文案」后面"])

    def test_tail_columns_get_one_line(self):
        meta = full_meta(self.settings, drop=(*readout.NAMES, provision.NEXT_CHECK_COLUMN))
        _table, result = self.build(meta)
        self.assertEqual(result.placement, [
            "「数据整理」拖到「相关截图」后面",
            "「曝光量」「阅读量」「互动数」「下次检查时间」按默认顺序就排在最后，不用拖"])

    def test_a_tail_column_before_existing_ones_is_dragged(self):
        # Codex 审查 2026-12-09：表里已经有「阅读量」「互动数」「下次检查时间」，只补「曝光量」——
        # 补出来的在表尾，排在它们后面，不能说「不用拖」。
        meta = full_meta(self.settings, drop=("曝光量",))
        _table, result = self.build(meta)
        self.assertEqual(result.created, ["曝光量"])
        self.assertEqual(result.placement, ["「曝光量」拖到「限流前评论数」后面"])
        self.assertFalse(any("不用拖" in line for line in result.placement))

    def test_tail_columns_between_existing_ones_each_get_an_anchor(self):
        meta = full_meta(self.settings, drop=("曝光量", "互动数"))
        _table, result = self.build(meta)
        self.assertEqual(result.placement, ["「曝光量」拖到「限流前评论数」后面",
                                            "「互动数」拖到「阅读量」后面"])
        self.assertEqual(sorted(subjects(result.placement)), sorted(result.created))

    def test_only_the_last_tail_column_missing_needs_no_drag(self):
        meta = full_meta(self.settings, drop=(provision.NEXT_CHECK_COLUMN,))
        _table, result = self.build(meta)
        self.assertEqual(result.placement, ["「下次检查时间」按默认顺序就排在最后，不用拖"])

    def test_a_later_tail_column_under_its_other_name_counts(self):
        meta = full_meta(self.settings, drop=("互动数", provision.NEXT_CHECK_COLUMN))
        meta["下次巡查时间"] = meta["阅读量"]
        _table, result = self.build(meta)
        self.assertEqual(result.created, ["互动数"])
        self.assertEqual(result.placement, ["「互动数」拖到「阅读量」后面"])

    def test_tail_columns_added_by_an_earlier_fill_sit_before_this_ones(self):
        order = provision.effective_order(self.settings)
        tail = ("曝光量", "阅读量", "互动数", provision.NEXT_CHECK_COLUMN)
        meta = full_meta(self.settings, drop=tail)
        meta["阅读量"] = meta["限流前评论数"]          # 上一次补列补上的，已经在表尾
        lines = provision.placement_hints(
            order, meta, ["阅读量", "曝光量", "互动数", provision.NEXT_CHECK_COLUMN])
        self.assertEqual(lines, [
            "「曝光量」拖到「限流前评论数」后面",
            "「阅读量」「互动数」「下次检查时间」按默认顺序就排在最后，不用拖"])
        meta = full_meta(self.settings, drop=tail)
        meta["曝光量"] = meta["限流前评论数"]
        lines = provision.placement_hints(order, meta, ["曝光量", "阅读量", "互动数"])
        self.assertEqual(lines, ["「曝光量」「阅读量」「互动数」按默认顺序就排在最后，不用拖"])

    def test_every_created_column_is_named_once(self):
        self.settings.search_check = True
        drop = ("素人编号", "文案", "投流预算", "投流人群", "投流备注", "封面文案",
                self.f.negative_status, *readout.NAMES, provision.NEXT_CHECK_COLUMN)
        meta = full_meta(self.settings, drop=drop)
        order = provision.effective_order(self.settings, stored_with("投流预算", "文案"))
        _table, result = self.build(meta, order)
        self.assertTrue(result.ok, result.failures)
        self.assertIn(self.f.search_keywords, result.created)
        self.assertEqual(sorted(subjects(result.placement)), sorted(result.created))
        self.assertIn(provision.HINT_ANY.format(c=self.f.search_keywords), result.placement)

    def test_failed_and_pending_columns_get_no_hint(self):
        class Flaky(RenamingTable):
            def create_field(self, body):
                if body["field_name"] == "投流预算":
                    raise feishu.FeishuError(-1, "建不了")
                return super().create_field(body)
        meta = full_meta(self.settings, drop=("投流预算", "投流人群", "文案"))
        meta["正文"] = text_column()
        _table, result = self.build(meta, table=Flaky(meta))
        self.assertEqual([c.column for c in result.pending], ["文案"])
        self.assertEqual(result.created, ["投流人群"])
        self.assertEqual(result.placement, ["「投流人群」拖到「维护效果」后面"])

    def test_a_similar_column_still_waiting_is_the_anchor(self):
        """缺「文案」和「封面文案」、表里有「正文」：「文案」等人选，「正文」还在原地。"""
        meta = full_meta(self.settings, drop=("文案", "封面文案"))
        meta["正文"] = text_column()
        _table, result = self.build(meta)
        self.assertEqual([c.column for c in result.pending], ["文案"])
        self.assertEqual(result.created, ["封面文案"])
        self.assertEqual(result.placement, ["「封面文案」拖到「正文」后面"])
        _table, result = self.build(meta, decisions={"文案": {"action": "skip"}})
        self.assertEqual(result.left_alone, ["文案"])
        self.assertEqual(result.placement, ["「封面文案」拖到「正文」后面"])

    def test_a_failed_rename_leaves_the_old_name_as_the_anchor(self):
        meta = full_meta(self.settings, drop=("文案", "封面文案"))
        meta["正文"] = text_column()
        table = RenamingTable(meta)
        table.rename_error = "改不了"
        _table, result = self.build(meta, table=table,
                                    decisions={"文案": {"action": "rename", "from": "正文"}})
        self.assertEqual(len(result.failures), 1)
        self.assertEqual(result.placement, ["「封面文案」拖到「正文」后面"])

    def second_pass(self, decision):
        """第一次：建了「封面文案」，「文案」等人选。第二次带着选择和第一次建的列再点。"""
        meta = full_meta(self.settings, drop=("文案", "封面文案"))
        meta["正文"] = text_column()
        _table, first = self.build(meta)
        self.assertEqual(first.created, ["封面文案"])
        after = dict(meta, 封面文案=text_column())
        _table, second = self.build(after, decisions={"文案": decision}, placed=first.created)
        return second

    def test_after_a_rename_the_carried_column_points_at_the_new_name(self):
        result = self.second_pass({"action": "rename", "from": "正文"})
        self.assertEqual(result.created, [])
        self.assertEqual(result.renamed, [("正文", "文案")])
        self.assertEqual(result.placement, ["「封面文案」拖到「文案」后面"])

    def test_after_create_both_columns_are_placed_in_order(self):
        result = self.second_pass({"action": "create"})
        self.assertEqual(result.created, ["文案"])
        self.assertEqual(result.placement, ["「文案」拖到「内容配图」后面",
                                            "「封面文案」拖到「文案」后面"])

    def test_after_skip_the_carried_column_keeps_the_similar_anchor(self):
        result = self.second_pass({"action": "skip"})
        self.assertEqual(result.placement, ["「封面文案」拖到「正文」后面"])

    def test_carried_columns_must_be_in_the_table_and_are_named_once(self):
        meta = full_meta(self.settings, drop=("投流预算",))
        _table, result = self.build(
            meta, placed=["投流人群", "没有这列", "投流人群", "投流预算", 3])
        self.assertEqual(result.created, ["投流预算"])
        self.assertEqual(result.placement, ["「投流预算」拖到「维护效果」后面",
                                            "「投流人群」拖到「投流预算」后面"])

    def test_build_without_an_order_has_no_placement(self):
        meta = full_meta(self.settings, drop=("投流预算",))
        result = provision.build_missing(FakeTable(meta), provision.plan(self.settings, meta),
                                         meta=meta, log=quiet)
        self.assertEqual(result.created, ["投流预算"])
        self.assertEqual(result.placement, [])
        self.assertEqual(result.order_notes, [])

    def test_nothing_created_nothing_to_say(self):
        meta = full_meta(self.settings)
        _table, result = self.build(meta)
        self.assertEqual(result.created, [])
        self.assertEqual(result.placement, [])


class FakeStore:
    """内存版「面板设置」：只管列顺序那一格。"""

    def __init__(self, text=None, error=None):
        self.text, self.error = text, error
        self.writes = []

    def get_text(self, key):
        if self.error:
            raise self.error
        return self.text

    def get_json(self, key, default):
        return default

    def update_json(self, key, change, default):
        if self.error:
            raise self.error
        try:
            current = json.loads(self.text) if self.text else default
        except ValueError:
            current = default
        value = change(current)
        self.text = json.dumps(value, ensure_ascii=False)
        self.writes.append((key, value))
        return value


def stored_text(order, at=5, previous=None):
    value = {"at": at, "order": order}
    if previous is not None:
        value["previous"] = previous
    return json.dumps(value, ensure_ascii=False)


class TestProjectsColumnOrder(unittest.TestCase):
    def projects(self, store):
        cfg = panel.PanelConfig(password="p" * 12, secret=b"s" * 32)
        cfg.registry_target = "bascnREG:tblREG"
        cfg.app_id, cfg.app_secret = "cli_x", "s"
        self.lines = []
        projects = panel.Projects(cfg, Settings(), log=self.lines.append)
        projects._settings_store = store
        return projects

    def create(self, store):
        projects = self.projects(store)
        made = {"columns": 70, "app_token": "bascnNEW", "table_id": "tblNEW",
                "order_source": "stored"}
        with mock.patch.object(provision, "create_monitored_table", return_value=made) as created:
            self.assertIs(projects.create("甲"), made)
        return created.call_args.kwargs

    def test_create_reads_the_stored_order(self):
        kwargs = self.create(FakeStore(stored_text(stored_with("发布时间"))))
        self.assertEqual(kwargs["order"].names[0], "发布时间")
        self.assertEqual(kwargs["order"].source, "stored")
        self.assertEqual(kwargs["order_notes"], [])
        self.assertTrue(any("存的默认顺序" in line for line in self.lines))

    def test_an_unreadable_store_does_not_block_create(self):
        kwargs = self.create(FakeStore(error=RuntimeError("飞书挂了")))
        self.assertEqual(kwargs["order"].source, "standard")
        self.assertEqual(len(kwargs["order_notes"]), 1)
        self.assertTrue(kwargs["order_notes"][0].startswith("读不到存的列顺序"))
        self.assertIn("飞书挂了", kwargs["order_notes"][0])

    def test_corrupt_json_does_not_block_create(self):
        kwargs = self.create(FakeStore("{坏了"))
        self.assertEqual(kwargs["order"].source, "standard")
        self.assertEqual(kwargs["order_notes"], [provision.ORDER_BAD_JSON])
        kwargs = self.create(FakeStore(json.dumps({"at": 1, "order": "abc"})))
        self.assertEqual(kwargs["order_notes"], [provision.ORDER_BAD_SHAPE])

    def build(self, projects, meta):
        table = RenamingTable(meta)
        projects._bitable = lambda *a: table
        projects._settings_for_table = lambda _tid: projects.settings
        return table, panel.Projects.build(projects, "bascnA", "tblB")

    def test_build_passes_the_order_and_notes(self):
        wanted = ["投流预算", "方向"]
        meta = full_meta(Settings(), drop=wanted)
        projects = self.projects(FakeStore(stored_text(stored_with(*wanted, "没有这列"))))
        table, result = self.build(projects, meta)
        self.assertEqual([b["field_name"] for b in table.created], wanted)
        self.assertEqual(result.placement, [provision.HINT_FIRST.format(c="投流预算"),
                                            "「方向」拖到「投流预算」后面"])
        self.assertEqual(len(result.order_notes), 1)
        self.assertIn("没有这列", result.order_notes[0])
        projects = self.projects(FakeStore("{坏了"))
        _table, result = self.build(projects, meta)
        self.assertEqual(result.created, ["方向", "投流预算"])
        self.assertEqual(result.order_notes, [provision.ORDER_BAD_JSON])

    def check(self, projects, meta):
        table = RenamingTable(meta)
        projects._bitable = lambda *a: table
        projects.list = lambda: []
        return panel.Projects.check(projects, "甲", "bascnA:tblB")

    def test_check_lists_missing_columns_in_the_order_build_uses(self):
        """体检的「缺 N 列」就是补齐时建的先后（同一份存的顺序、同一个 plan）。"""
        wanted = ["投流预算", "方向", "文案", "素人编号"]
        meta = full_meta(Settings(), drop=wanted)
        stored = stored_with(*wanted)
        checkup = self.check(self.projects(FakeStore(stored_text(stored))), meta)
        self.assertEqual([c.name for c in checkup.buildable], wanted)
        self.assertEqual(checkup.order_notes, [])
        table, result = self.build(self.projects(FakeStore(stored_text(stored))), meta)
        self.assertEqual([b["field_name"] for b in table.created],
                         [c.name for c in checkup.buildable])
        self.assertEqual(panel._checkup_json(checkup)["order_notes"], [])

    def test_check_without_a_stored_order_keeps_the_standard_list(self):
        wanted = ["投流预算", "方向", "文案", "素人编号"]
        meta = full_meta(Settings(), drop=wanted)
        checkup = self.check(self.projects(FakeStore()), meta)
        standard = provision.plan(Settings(), meta)
        self.assertEqual([c.name for c in checkup.buildable],
                         [c.name for c in standard.missing_columns])
        self.assertEqual(checkup.order_notes, [])

    def test_an_unreadable_or_broken_store_does_not_block_check(self):
        wanted = ["投流预算", "方向"]
        meta = full_meta(Settings(), drop=wanted)
        down = self.check(self.projects(FakeStore(error=RuntimeError("飞书挂了"))), meta)
        self.assertTrue(down.reachable)
        self.assertEqual(sorted(c.name for c in down.buildable), sorted(wanted))
        self.assertEqual(len(down.order_notes), 1)
        self.assertTrue(down.order_notes[0].startswith("读不到存的列顺序"))
        broken = self.check(self.projects(FakeStore("{坏了")), meta)
        self.assertEqual(broken.order_notes, [provision.ORDER_BAD_JSON])
        self.assertEqual(panel._checkup_json(broken)["order_notes"], [provision.ORDER_BAD_JSON])

    def test_nothing_missing_no_order_notes_in_check(self):
        checkup = self.check(self.projects(FakeStore("{坏了")), full_meta(Settings()))
        self.assertEqual(checkup.buildable, [])
        self.assertEqual(checkup.order_notes, [])

    def test_check_order_defaults_to_standard_outside_the_panel(self):
        """provision.check 不给 order（命令行体检）= 标准顺序，和以前一样。"""
        wanted = ["投流预算", "方向", "文案", "素人编号"]
        meta = full_meta(Settings(), drop=wanted)
        got = provision.check(RenamingTable(meta), Settings())
        self.assertEqual([c.name for c in got.buildable],
                         [c.name for c in provision.plan(Settings(), meta).missing_columns])
        self.assertEqual(got.order_notes, [])

    def test_nothing_built_no_order_notes(self):
        projects = self.projects(FakeStore("{坏了"))
        _table, result = self.build(projects, full_meta(Settings()))
        self.assertEqual(result.order_notes, [])

    def test_build_works_on_a_projects_without_a_store(self):
        projects = panel.Projects.__new__(panel.Projects)
        projects.settings = Settings()
        projects.config = mock.Mock(allow_option_patch=False, label_column="笔记内容")
        projects.log = quiet
        _table, result = self.build(projects, full_meta(Settings(), drop=("投流预算",)))
        self.assertEqual(result.created, ["投流预算"])
        self.assertTrue(result.order_notes[0].startswith("读不到存的列顺序"))
        self.assertEqual(result.placement, ["「投流预算」拖到「维护效果」后面"])

    def test_state_marks_the_tail_and_gives_the_base(self):
        state = self.projects(FakeStore(stored_text(
            stored_with("发布时间"), at=5, previous={"at": 3, "order": None}))).column_order_state()
        self.assertEqual(len(state["columns"]), 70)
        self.assertEqual([c["name"] for c in state["columns"] if c["tail"]], list(TAIL))
        self.assertEqual(state["columns"][0]["name"], "发布时间")
        self.assertEqual((state["source"], state["base"], state["has_previous"],
                          state["readable"], state["default_view_name"]),
                         ("stored", 5, True, True, "全部"))
        self.assertEqual(state["notes"], [])
        json.dumps(state, ensure_ascii=False)

        empty = self.projects(FakeStore()).column_order_state()
        self.assertEqual((empty["source"], empty["base"], empty["has_previous"], empty["readable"]),
                         ("standard", None, False, True))
        broken = self.projects(FakeStore("{坏了")).column_order_state()
        self.assertEqual((broken["base"], broken["notes"]), (None, [provision.ORDER_BAD_JSON]))
        down = self.projects(FakeStore(error=RuntimeError("飞书挂了"))).column_order_state()
        self.assertFalse(down["readable"])
        self.assertEqual(down["source"], "standard")

    def test_save_goes_through_update_json_and_returns_the_new_base(self):
        store = FakeStore()
        projects = self.projects(store)
        state = projects.save_column_order(
            {"base": None, "order": stored_with("发布时间")}, now_ms=1_000)
        self.assertEqual((state["base"], state["source"], state["has_previous"]),
                         (1_000, "stored", True))
        self.assertEqual(store.writes[0][0], panel_settings.KEY_COLUMN_ORDER)
        self.assertEqual(projects.column_order_state()["base"], 1_000)
        with self.assertRaises(provision.OrderConflict):
            projects.save_column_order({"base": None, "order": stored_with("投流预算")})
        self.assertEqual(len(store.writes), 1)
        log = "\n".join(self.lines)
        self.assertIn("发布时间", log)
        self.assertNotIn("投流预算", log, "日志里只打第一列，不打整串列名")
        state = projects.save_column_order({"base": 1_000, "action": "standard"}, now_ms=2_000)
        self.assertEqual((state["base"], state["source"]), (2_000, "standard"))


    def test_a_bad_request_never_touches_the_store(self):
        """请求不对在进「面板设置」之前就拦下：不读、不建那张表。"""
        store = mock.Mock(spec=FakeStore)
        projects = self.projects(store)
        for body in ("abc", {"action": "nope"}, {"order": "x"}, {"base": None, "order": [1]},
                     {"base": None, "order": stored_with("内容配图")}):
            with self.subTest(body), self.assertRaises(ValueError):
                projects.save_column_order(body)
        self.assertEqual(store.mock_calls, [])

    def test_build_passes_the_carried_columns(self):
        meta = full_meta(Settings(), drop=("投流人群",))
        projects = self.projects(FakeStore())
        table = RenamingTable(meta)
        projects._bitable = lambda *a: table
        projects._settings_for_table = lambda _tid: projects.settings
        result = projects.build("bascnA", "tblB", placed=["投流预算"])
        self.assertEqual(result.created, ["投流人群"])
        self.assertEqual(result.placement, ["「投流预算」拖到「维护效果」后面",
                                            "「投流人群」拖到「投流预算」后面"])

    def test_carried_columns_alone_still_get_hints_and_notes(self):
        meta = full_meta(Settings())
        projects = self.projects(FakeStore("{坏了"))
        table = RenamingTable(meta)
        projects._bitable = lambda *a: table
        projects._settings_for_table = lambda _tid: projects.settings
        result = projects.build("bascnA", "tblB", placed=["投流预算"])
        self.assertEqual(result.created, [])
        self.assertEqual(result.placement, ["「投流预算」拖到「维护效果」后面"])
        self.assertEqual(result.order_notes, [provision.ORDER_BAD_JSON])


class TestColumnOrderRoutes(unittest.TestCase):
    """GET / POST /api/column-order：鉴权、CSRF、错误翻译。"""

    _call = panel_tests.TestProjectRoutesOverHttp._call
    _login = panel_tests.TestProjectRoutesOverHttp._login

    @classmethod
    def setUpClass(cls):
        silent = mock.patch.object(panel.PanelHandler, "log_message",
                                   lambda self, fmt, *args: None)
        silent.start()
        cls.addClassCleanup(silent.stop)
        cls.config = panel.PanelConfig(password=panel_tests.GOOD_PASSWORD, secret=b"s" * 32,
                                       port=0, cache_seconds=999)
        cls.config.registry_target = "bascnREG:tblREG"
        cls.config.app_id = "cli_x"
        cls.config.app_secret = "s"
        cls.actions = mock.Mock(spec=panel.Projects)
        cls.actions.enabled = True
        cls.actions.list.return_value = []
        cache = panel.Cache(lambda: panel.summary.Overview(projects=[]), ttl=999)
        cache.refresh()
        cls.cache = cache
        cls.server = panel.build_server(cls.config, cache, projects=cls.actions,
                                        host="127.0.0.1")
        cls.port = cls.server.server_address[1]
        __import__("threading").Thread(target=cls.server.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.cache.stop()

    def setUp(self):
        self.actions.reset_mock(return_value=True, side_effect=True)
        self.actions.enabled = True
        self.actions.list.return_value = []

    def post(self, payload, headers=None):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        status, body = self._call("/api/column-order", data=data,
                                  headers=headers or self._login(), method="POST")
        return status, json.loads(body)

    def test_reading_needs_a_session(self):
        self.assertEqual(self._call("/api/column-order")[0], 401)
        self.actions.column_order_state.assert_not_called()

    def test_reading_passes_the_state_through(self):
        state = {"columns": [{"name": "素人编号", "type": "文本", "tail": False,
                              "can_be_first": True}],
                 "source": "standard", "base": None, "has_previous": False,
                 "readable": True, "notes": [], "default_view_name": "全部"}
        self.actions.column_order_state.return_value = state
        status, body = self._call("/api/column-order", headers=self._login())
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), state)

    def test_saving_passes_the_body_through(self):
        self.actions.save_column_order.return_value = {"base": 1_000, "source": "stored"}
        payload = {"base": None, "action": "save", "order": ["发布时间", "素人编号"]}
        status, body = self.post(payload)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ok": True, "base": 1_000, "source": "stored"})
        self.actions.save_column_order.assert_called_once_with(payload)

    def test_saving_needs_a_session(self):
        status, _ = self._call("/api/column-order", data=b"{}", method="POST")
        self.assertEqual(status, 401)

    def test_saving_needs_the_csrf_header(self):
        headers = self._login()
        headers.pop(panel.CSRF_HEADER)
        status, _ = self.post({"base": None, "action": "standard"}, headers=headers)
        self.assertEqual(status, 403)
        self.actions.save_column_order.assert_not_called()

    def test_a_stale_base_is_a_409(self):
        self.actions.save_column_order.side_effect = provision.OrderConflict(
            provision.ORDER_CONFLICT)
        status, body = self.post({"base": 1, "action": "standard"})
        self.assertEqual(status, 409)
        self.assertIn("刚有人改过，刷新再改", body["error"])

    def test_a_bad_order_is_a_400(self):
        self.actions.save_column_order.side_effect = ValueError(provision.SAVE_BAD_ORDER)
        status, body = self.post({"base": None, "order": "素人编号"})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], provision.SAVE_BAD_ORDER)

    def test_not_json_is_a_400(self):
        status, body = self.post(b"{bad")
        self.assertEqual(status, 400)
        self.assertIn("请求体不是 JSON", body["error"])
        self.actions.save_column_order.assert_not_called()

    def test_a_failed_write_is_a_502(self):
        self.actions.save_column_order.side_effect = feishu.FeishuError(1254291, "写冲突")
        status, body = self.post({"base": None, "action": "standard"})
        self.assertEqual(status, 502)
        self.assertIn("列顺序没改", body["error"])

    def test_disabled_projects_is_a_400(self):
        self.actions.enabled = False
        self.actions.why_disabled.return_value = "还没配 FEISHU_REGISTRY"
        status, body = self._call("/api/column-order", headers=self._login())
        self.assertEqual(status, 400)
        self.assertIn("FEISHU_REGISTRY", json.loads(body)["error"])
        status, body = self.post({"base": None, "action": "standard"})
        self.assertEqual(status, 400)
        self.actions.save_column_order.assert_not_called()

    def test_build_hands_the_carried_columns_to_build(self):
        self.actions.build.return_value = provision.BuildResult()
        payload = {"app_token": "bascnA", "table_id": "tblB",
                   "decisions": {"文案": {"action": "rename", "from": "正文"}},
                   "placed": ["封面文案"]}
        status, _body = self._call(
            "/api/projects/build", data=json.dumps(payload, ensure_ascii=False).encode(),
            headers=self._login(), method="POST")
        self.assertEqual(status, 200)
        self.actions.build.assert_called_with(
            "bascnA", "tblB", decisions=payload["decisions"], placed=["封面文案"])

    def test_build_refuses_a_bad_placed(self):
        for placed in ("封面文案", [1], ["长" * 65]):
            with self.subTest(placed):
                status, body = self._call(
                    "/api/projects/build",
                    data=json.dumps({"app_token": "bascnA", "table_id": "tblB",
                                     "placed": placed}).encode(),
                    headers=self._login(), method="POST")
                self.assertEqual(status, 400)
                self.assertIn("placed", json.loads(body)["error"])
        self.actions.build.assert_not_called()

    def test_build_response_carries_placement_and_order_notes(self):
        self.actions.build.return_value = provision.BuildResult(
            created=["投流预算"], placement=["「投流预算」拖到「维护效果」后面"],
            order_notes=["读的时候出的问题"])
        status, body = self._call(
            "/api/projects/build",
            data=json.dumps({"app_token": "bascnA", "table_id": "tblB"}).encode(),
            headers=self._login(), method="POST")
        self.assertEqual(status, 200)
        body = json.loads(body)
        self.assertEqual(body["placement"], ["「投流预算」拖到「维护效果」后面"])
        self.assertEqual(body["order_notes"], ["读的时候出的问题"])


class TestResultRendering(unittest.TestCase):
    def test_create_result_shows_order_notes(self):
        self.assertIn("c.order_notes", panel_view._SCRIPT)

    def test_build_result_shows_and_carries_placement(self):
        self.assertIn("j.placement", panel_view._SCRIPT)
        self.assertIn("carriedPlaced", panel_view._SCRIPT)
        self.assertIn("body.placed", panel_view._SCRIPT)
        self.assertNotIn("carriedPlacement", panel_view._SCRIPT,
                         "拖列提示不在页面上拼：带回建过的列，服务端重新算")
        self.assertIn("j.order_notes", panel_view._SCRIPT)

    def test_projects_section_mounts_column_order_editor(self):
        cfg = panel.PanelConfig(password="long-enough-password", secret=b"s" * 32)
        html = panel_view._projects_section(cfg)
        self.assertIn("id=colOrder", html)
        self.assertIn(".col-order-panel", panel_view._STYLE)


def _run_node(program: str):
    result = subprocess.run([shutil.which("node"), "-e", program], capture_output=True,
                            text=True, check=True)
    return json.loads(result.stdout)


def _col_order_slice() -> str:
    script = panel_view._SCRIPT
    start = script.index("  // ---- 新建表 / 补列的默认列顺序 ----")
    end = script.index("  // ---- 搜索可见试跑 ----", start)
    return script[start:end]


def _sample_state(*, source="standard", base=None, has_previous=False,
                  readable=True, notes=()):
    return {
        "columns": [
            {"name": "素人编号", "type": "文本", "tail": False, "can_be_first": True},
            {"name": "发布链接", "type": "超链接", "tail": False, "can_be_first": False},
            {"name": "发布时间", "type": "日期", "tail": False, "can_be_first": True},
            {"name": "文案", "type": "文本", "tail": False, "can_be_first": True},
            {"name": "曝光量", "type": "数字", "tail": True, "can_be_first": False},
            {"name": "下次检查时间", "type": "公式", "tail": True, "can_be_first": False},
        ],
        "source": source,
        "base": base,
        "has_previous": has_previous,
        "readable": readable,
        "notes": list(notes),
        "default_view_name": "全部",
    }


@unittest.skipUnless(shutil.which("node"), "浏览器脚本行为检查需要 Node")
class TestColumnOrderEditorScript(unittest.TestCase):
    """直接执行 panel_view._SCRIPT 里默认列顺序的纯函数与渲染拼装。"""

    def _eval(self, body: str):
        program = (
            "function esc(s){ return String(s==null?'':s).replace(/&/g,'&amp;')"
            ".replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/\"/g,'&quot;'); }\n"
            "function attr(s){ return esc(s).replace(/'/g,'&#39;'); }\n"
            "function errText(e){ return String((e&&e.message)||e||''); }\n"
            "var token = 'csrf-tok';\n"
            "var document = {getElementById: function(){ return null; }};\n"
            + _col_order_slice() + "\n" + body
        )
        return _run_node(program)

    def test_split_and_move_handle_bounds_nan_and_immutability(self):
        out = self._eval("""
var state = STATE;
var split = colOrderSplit(state.columns);
var names = function(arr){ return arr.map(function(c){ return c.name; }); };
var down = colOrderMove(split.movable, 0, 2);
var up = colOrderMove(split.movable, 3, 1);
var same = colOrderMove(split.movable, 1, 1);
var oob = colOrderMove(split.movable, -1, 2);
var nanMove = colOrderMove(split.movable, NaN, 1);
var floatMove = colOrderMove(split.movable, 1.5, 2);
process.stdout.write(JSON.stringify({
  orig: names(split.movable),
  tail: names(split.tail),
  down: names(down),
  up: names(up),
  same: names(same),
  oob: names(oob),
  nanMove: names(nanMove),
  floatMove: names(floatMove)
}));
""".replace("STATE", json.dumps(_sample_state(), ensure_ascii=False)))
        self.assertEqual(out["orig"], ["素人编号", "发布链接", "发布时间", "文案"])
        self.assertEqual(out["tail"], ["曝光量", "下次检查时间"])
        self.assertEqual(out["down"], ["发布链接", "发布时间", "素人编号", "文案"])
        self.assertEqual(out["up"], ["素人编号", "文案", "发布链接", "发布时间"])
        self.assertEqual(out["same"], out["orig"])
        self.assertEqual(out["oob"], out["orig"])
        self.assertEqual(out["nanMove"], out["orig"])
        self.assertEqual(out["floatMove"], out["orig"])

    def test_buttons_matrix_guards_first_column_unreadable_and_busy(self):
        out = self._eval("""
var s = STATE;
var split = colOrderSplit(s.columns).movable;
var validMoved = colOrderMove(split, 2, 0);   // 发布时间（日期）放第 1 列
var badFirst = colOrderMove(split, 1, 0);     // 发布链接（超链接）放第 1 列
process.stdout.write(JSON.stringify({
  cleanStandard: colOrderButtons(s, split, false),
  dirtyValid: colOrderButtons(s, validMoved, false),
  dirtyBadFirst: colOrderButtons(s, badFirst, false),
  dirtyBusy: colOrderButtons(s, validMoved, true),
  unreadable: colOrderButtons(Object.assign({}, s, {readable: false, source: "stored", has_previous: true}), validMoved, false),
  corruptStandard: colOrderButtons(Object.assign({}, s, {notes: ["存的列顺序坏了"]}), split, false),
  storedPrev: colOrderButtons(Object.assign({}, s, {source: "stored", has_previous: true}), split, false)
}));
""".replace("STATE", json.dumps(_sample_state(), ensure_ascii=False)))
        self.assertFalse(out["cleanStandard"]["canSave"])
        self.assertFalse(out["cleanStandard"]["canDiscard"])
        self.assertFalse(out["cleanStandard"]["canStandard"])
        self.assertFalse(out["cleanStandard"]["canPrevious"])
        self.assertTrue(out["cleanStandard"]["canEdit"])

        self.assertTrue(out["dirtyValid"]["canSave"])
        self.assertTrue(out["dirtyValid"]["canDiscard"])
        self.assertEqual(out["dirtyValid"]["firstProblem"], "")

        self.assertFalse(out["dirtyBadFirst"]["canSave"], "第 1 列不是文本/数字/日期时禁止保存")
        self.assertIn("发布链接", out["dirtyBadFirst"]["firstProblem"])
        self.assertIn("超链接", out["dirtyBadFirst"]["firstProblem"])

        self.assertFalse(out["dirtyBusy"]["canSave"])
        self.assertFalse(out["dirtyBusy"]["canEdit"])
        self.assertFalse(out["dirtyBusy"]["canReload"])

        self.assertFalse(out["unreadable"]["canSave"])
        self.assertFalse(out["unreadable"]["canEdit"])
        self.assertFalse(out["unreadable"]["canStandard"])
        self.assertFalse(out["unreadable"]["canPrevious"])
        self.assertTrue(out["unreadable"]["canReload"])

        self.assertTrue(out["corruptStandard"]["canStandard"],
                        "存坏的顺序即使回退成标准顺序，也允许点恢复标准顺序把坏数据清掉")
        self.assertTrue(out["storedPrev"]["canStandard"])
        self.assertTrue(out["storedPrev"]["canPrevious"])

    def test_filter_matches_name_or_type_and_row_html_escapes_names(self):
        out = self._eval(r"""
var cols = [
  {name: "素人编号", type: "文本", tail: false, can_be_first: true},
  {name: "bad'\"<img src=x>", type: "超链接", tail: false, can_be_first: false},
  {name: "发布时间", type: "日期", tail: false, can_be_first: true}
];
var byName = colOrderFilterRows(cols, "发布");
var byType = colOrderFilterRows(cols, "超链接");
var htmlBadFirst = colOrderRowHtml({col: cols[1], idx: 0}, 3, true, true);
process.stdout.write(JSON.stringify({
  byName: byName.map(function(x){ return x.idx; }),
  byType: byType.map(function(x){ return x.idx; }),
  htmlBadFirst: htmlBadFirst
}));
""")
        self.assertEqual(out["byName"], [2])
        self.assertEqual(out["byType"], [1])
        self.assertIn("bad-first", out["htmlBadFirst"])
        self.assertIn("不能放第 1 列", out["htmlBadFirst"])
        self.assertNotIn("<img", out["htmlBadFirst"])
        self.assertIn("&#39;", out["htmlBadFirst"])


@unittest.skipUnless(shutil.which("node"), "浏览器脚本行为检查需要 Node")
class TestColumnOrderEditorFlow(unittest.TestCase):
    """用模拟 DOM + fetch 跑整段列顺序编辑交互（拖动、上下移、筛选、保存、409、撤销、竞态）。"""

    def _run_flow(self, scenario: str):
        harness = r"""
function esc(s){ return String(s==null?'':s).replace(/&/g,'&amp;')
  .replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }
function attr(s){ return esc(s).replace(/'/g,'&#39;'); }
function errText(e){ return String((e&&e.message)||e||''); }
var token = "csrf-123";
var listeners = {};
var byId = {};
var buttons = {};
var draggedRows = [];
function makeBtn(act){
  return {disabled: false, dataset: {co: act}, closest: function(sel){
    return sel === "button[data-co]" ? this : null; }};
}
function makeBox(){
  var box = {
    _html: "",
    addEventListener: function(t, fn){ (listeners[t] = listeners[t] || []).push(fn); },
    querySelector: function(sel){
      var m = sel.match(/button\[data-co='([^']+)'\]/);
      return m ? (buttons[m[1]] = buttons[m[1]] || makeBtn(m[1])) : null;
    },
    querySelectorAll: function(){ return draggedRows; }
  };
  Object.defineProperty(box, "innerHTML", {
    get: function(){ return box._html; },
    set: function(v){
      box._html = v;
      byId.colOrderDirtyChip = v.indexOf("id=colOrderDirtyChip") !== -1 ? {hidden: v.indexOf("id=colOrderDirtyChip class='chip a' hidden") !== -1} : null;
      byId.colOrderFirstWarn = v.indexOf("id=colOrderFirstWarn") !== -1 ? {hidden: true, textContent: ""} : null;
      byId.colOrderList = v.indexOf("id=colOrderList") !== -1 ? {innerHTML: "", scrollTop: 0} : null;
      byId.colOrderMatch = v.indexOf("id=colOrderMatch") !== -1 ? {textContent: ""} : null;
      var outM = v.match(/<div id=colOrderOut class=out>([\s\S]*?)<\/div>$/);
      byId.colOrderOut = outM ? {innerHTML: outM[1]} : null;
    }
  });
  return box;
}
var colOrderEl = makeBox();
var document = {
  getElementById: function(id){
    if (id === "colOrder") return colOrderEl;
    return byId[id] || null;
  }
};
function emit(type, ev){
  (listeners[type] || []).forEach(function(fn){ fn(ev); });
}
function clickCo(act){
  var b = {dataset: {co: act}, closest: function(sel){ return sel === "button[data-co]" ? b : null; }};
  emit("click", {target: b});
}
function clickMove(idx, dir){
  var b = {dataset: {idx: String(idx), coMove: dir}, closest: function(sel){ return sel === "button[data-co-move]" ? b : null; }};
  emit("click", {target: b});
}
function makeRow(idx){
  var classes = {};
  var r = {
    dataset: {idx: String(idx)},
    classList: {
      add: function(c){ classes[c] = true; },
      remove: function(){ for (var i=0; i<arguments.length; i++) delete classes[arguments[i]]; },
      toggle: function(c, on){ if (on) classes[c] = true; else delete classes[c]; },
      has: function(c){ return !!classes[c]; }
    },
    closest: function(sel){ return sel.indexOf("col-order-row") !== -1 ? r : null; }
  };
  draggedRows.push(r);
  return r;
}
var requests = [];
var responses = [];
var confirmAnswer = true;
var confirmPrompts = [];
function confirm(msg){ confirmPrompts.push(msg); return confirmAnswer; }
function fetch(url, opts){
  requests.push({url: url, method: (opts && opts.method) || "GET",
                 headers: (opts && opts.headers) || {},
                 body: opts && opts.body ? JSON.parse(opts.body) : null});
  var next = responses.shift();
  if (typeof next === "function") return next();
  return Promise.resolve({
    ok: next.status >= 200 && next.status < 300,
    status: next.status,
    json: function(){ return Promise.resolve(next.body); }
  });
}
function flush(){ return new Promise(function(r){ setTimeout(r, 0); }); }
"""
        program = harness + "\n" + scenario
        return _run_node(program)

    def test_drag_validate_save_conflict_and_revert_end_to_end(self):
        state0 = _sample_state(source="standard", base=None, has_previous=False)
        saved_cols = [state0["columns"][2], state0["columns"][0], state0["columns"][1],
                      state0["columns"][3], state0["columns"][4], state0["columns"][5]]
        state1 = {**state0, "columns": saved_cols, "source": "stored", "base": 1000, "has_previous": True}
        scenario = """
responses.push({status: 200, body: STATE0});
responses.push({status: 200, body: STATE1});
responses.push({status: 409, body: {error: "列顺序刚有人改过，刷新再改"}});
responses.push({status: 200, body: STATE0});
SLICE
flush().then(function(){
  clickCo("toggle");                                // 展开
  // 1) 拖动第 2 行（发布链接，超链接）到第 1 行，且从文本节点起拖（Safari 形态）
  var rowFrom = makeRow(1), rowTo = makeRow(0);
  var textChild = {nodeType: 3, parentNode: rowFrom};
  emit("dragstart", {target: textChild, preventDefault: function(){}, dataTransfer: {setData: function(){}}});
  emit("dragover", {target: rowTo, preventDefault: function(){}, dataTransfer: {}});
  var overTop = rowTo.classList.has("drag-over");
  emit("drop", {target: rowTo, preventDefault: function(){}});
  var afterBadFirst = {
    saveDisabled: buttons.save.disabled,
    warnHidden: byId.colOrderFirstWarn.hidden,
    warnText: byId.colOrderFirstWarn.textContent,
    dirty: !byId.colOrderDirtyChip.hidden
  };
  // 2) 把「发布时间」（日期，此时在索引 2）点两次上移到第 1 位，解除报错
  clickMove(2, "up");
  clickMove(1, "up");
  // 再把「素人编号」（现在在索引 2）上移到索引 1，得到 [发布时间, 素人编号, 发布链接, 文案]
  clickMove(2, "up");
  var beforeSave = {
    saveDisabled: buttons.save.disabled,
    warnHidden: byId.colOrderFirstWarn.hidden
  };
  // 3) 筛选时拖动和上移被拦住，列表文案说清原因
  emit("input", {target: {id: "colOrderFilter", value: "发布"}});
  var filteredMatch = byId.colOrderMatch.textContent;
  clickMove(1, "up");                               // 筛选中无效
  emit("input", {target: {id: "colOrderFilter", value: ""}});
  // 4) 保存：只发非 tail 列名、带 X-Panel-Token 和 base
  clickCo("save");
  return flush().then(function(){
    var afterSave = {
      out: byId.colOrderOut.innerHTML,
      saveDisabled: buttons.save.disabled,
      previousDisabled: buttons.previous.disabled,
      standardDisabled: buttons.standard.disabled
    };
    // 5) 再次改动并碰到 409：不丢草稿、旧 ok 横幅已被清除
    clickMove(1, "down");
    var okCleared = byId.colOrderOut.innerHTML === "";
    clickCo("save");
    return flush().then(function(){
      var after409 = {
        out: byId.colOrderOut.innerHTML,
        dirtyStill: !byId.colOrderDirtyChip.hidden
      };
      // 6) 有未保存改动时点恢复标准顺序：先 confirm；点取消不发请求，点确定才发
      confirmAnswer = false;
      clickCo("standard");
      var reqCountAfterCancel = requests.length;
      confirmAnswer = true;
      clickCo("standard");
      return flush().then(function(){
        process.stdout.write(JSON.stringify({
          overTop: overTop,
          afterBadFirst: afterBadFirst,
          beforeSave: beforeSave,
          filteredMatch: filteredMatch,
          afterSave: afterSave,
          okCleared: okCleared,
          after409: after409,
          reqCountAfterCancel: reqCountAfterCancel,
          confirmPrompts: confirmPrompts,
          requests: requests
        }));
      });
    });
  });
});
""".replace("STATE0", json.dumps(state0, ensure_ascii=False)).replace(
            "STATE1", json.dumps(state1, ensure_ascii=False)).replace(
            "SLICE", _col_order_slice())
        out = self._run_flow(scenario)
        self.assertTrue(out["overTop"])
        self.assertTrue(out["afterBadFirst"]["saveDisabled"])
        self.assertFalse(out["afterBadFirst"]["warnHidden"])
        self.assertIn("发布链接", out["afterBadFirst"]["warnText"])
        self.assertTrue(out["afterBadFirst"]["dirty"])

        self.assertFalse(out["beforeSave"]["saveDisabled"])
        self.assertTrue(out["beforeSave"]["warnHidden"])
        self.assertIn("找到 2 列", out["filteredMatch"])
        self.assertIn("清空筛选后可拖动或上下移", out["filteredMatch"])

        # 保存请求的 order 不包含 tail 列（曝光量、下次检查时间）
        save_req = out["requests"][1]
        self.assertEqual(save_req["method"], "POST")
        self.assertEqual(save_req["headers"]["X-Panel-Token"], "csrf-123")
        self.assertEqual(save_req["body"], {
            "base": None, "action": "save",
            "order": ["发布时间", "素人编号", "发布链接", "文案"],
        })
        self.assertIn("存好了", out["afterSave"]["out"])
        self.assertTrue(out["afterSave"]["saveDisabled"])
        self.assertFalse(out["afterSave"]["previousDisabled"])
        self.assertFalse(out["afterSave"]["standardDisabled"])

        self.assertTrue(out["okCleared"], "继续拖动后清掉旧的绿色「存好了」提示")
        self.assertIn("列顺序刚有人改过", out["after409"]["out"])
        self.assertIn("你的调整还在下面", out["after409"]["out"])
        self.assertTrue(out["after409"]["dirtyStill"], "409 冲突不能冲掉用户未保存的调整")

        self.assertEqual(out["reqCountAfterCancel"], 3, "confirm 点取消不发请求")
        self.assertEqual(out["requests"][3]["body"], {"base": 1000, "action": "standard"})

    def test_unreadable_discard_and_initial_load_retry(self):
        unreadable = _sample_state(source="standard", readable=False,
                                   notes=["读不到存的列顺序（FeishuError），这次按标准顺序"])
        ok_state = _sample_state(source="stored", base=500, has_previous=True)
        scenario = """
responses.push({status: 500, body: {error: "暂时读不到"}});
responses.push({status: 200, body: UNREADABLE});
responses.push({status: 200, body: OK_STATE});
SLICE
flush().then(function(){
  var hasRetry = colOrderEl.innerHTML.indexOf("data-co=reload") !== -1;
  clickCo("reload");
  return flush().then(function(){
    clickCo("toggle");
    var unreadableSnapshot = {
      hasNote: colOrderEl.innerHTML.indexOf("读不到存的列顺序") !== -1,
      saveDisabled: buttons.save.disabled,
      reloadDisabled: buttons.reload.disabled,
      draggableInList: byId.colOrderList.innerHTML.indexOf("draggable=true") !== -1
    };
    clickCo("reload");
    return flush().then(function(){
      clickMove(0, "down");
      var dirtyBeforeDiscard = !byId.colOrderDirtyChip.hidden;
      clickCo("discard");
      var dirtyAfterDiscard = !byId.colOrderDirtyChip.hidden;
      process.stdout.write(JSON.stringify({
        hasRetry: hasRetry,
        unreadableSnapshot: unreadableSnapshot,
        dirtyBeforeDiscard: dirtyBeforeDiscard,
        dirtyAfterDiscard: dirtyAfterDiscard,
        discardOut: byId.colOrderOut.innerHTML,
        draftFirst: colOrderDraft[0].name
      }));
    });
  });
});
""".replace("UNREADABLE", json.dumps(unreadable, ensure_ascii=False)).replace(
            "OK_STATE", json.dumps(ok_state, ensure_ascii=False)).replace(
            "SLICE", _col_order_slice())
        out = self._run_flow(scenario)
        self.assertTrue(out["hasRetry"], "首次 500 给重试按钮")
        self.assertTrue(out["unreadableSnapshot"]["hasNote"])
        self.assertTrue(out["unreadableSnapshot"]["saveDisabled"])
        self.assertFalse(out["unreadableSnapshot"]["reloadDisabled"])
        self.assertFalse(out["unreadableSnapshot"]["draggableInList"], "读不到设置表时禁止拖动")
        self.assertTrue(out["dirtyBeforeDiscard"])
        self.assertFalse(out["dirtyAfterDiscard"])
        self.assertIn("已撤销", out["discardOut"])
        self.assertEqual(out["draftFirst"], "素人编号")

    def test_stale_get_never_overwrites_newer_reload(self):
        state_old = _sample_state(source="standard", base=None)
        state_new = _sample_state(source="stored", base=2000, has_previous=True)
        scenario = """
var resolveFirst;
responses.push(function(){
  return new Promise(function(resolve){ resolveFirst = resolve; });
});
responses.push({status: 200, body: STATE_NEW});
SLICE
// 第一次自动 loadColumnOrder 还在路上；手动触发第二次读取且先回来
colOrderBusy = false;
clickCo("reload");
flush().then(function(){
  // 现在让旧的那一次 GET 晚到
  resolveFirst({ok: true, status: 200, json: function(){ return Promise.resolve(STATE_OLD); }});
  return flush().then(function(){
    process.stdout.write(JSON.stringify({
      base: colOrderState.base,
      source: colOrderState.source,
      htmlHasStored: colOrderEl.innerHTML.indexOf("存的默认顺序") !== -1
    }));
  });
});
""".replace("STATE_OLD", json.dumps(state_old, ensure_ascii=False)).replace(
            "STATE_NEW", json.dumps(state_new, ensure_ascii=False)).replace(
            "SLICE", _col_order_slice())
        out = self._run_flow(scenario)
        self.assertEqual(out["base"], 2000)
        self.assertEqual(out["source"], "stored")
        self.assertTrue(out["htmlHasStored"])


if __name__ == "__main__":
    unittest.main()
