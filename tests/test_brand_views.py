"""品牌对外视图的小保护（xhsearch/brand_views.py + feishu.Bitable 的视图方法）。
全部离线，不发任何请求。

这个文件盯的是：
* 只认「帖子清单」开头的视图；别的视图一个都不碰
* 只往「隐藏的列」里**加**：现在藏着的原样带回去，筛选原样带回去，写完再读一遍核
* 名单是精确匹配：「投流平台」不因为含「平台」就算能露
* 索引列（第一列）藏不掉：不报、不藏
* 补列时藏不成**不抛**，变成「没成的」里一句人话；补列本身照样算建好了
* 每天看一眼：干净的表一天一次，露了列 / 没查成的一小时再查
* 露列的提示只进监控面板卡片（PanelHandler._view），日报、策略面板那份快照里没有
* 日志只有个数和异常类名：不打表名、视图名、列名、任何 id
"""

import json
import unittest
from dataclasses import dataclass
from unittest import mock

from tests.test_feishu_provision import Captured, ok, table as http_table
from xhsearch import brand_views, feishu, panel, provision, summary, transport
from xhsearch.config import Settings

F = Settings().fields

BRAND = {"view_id": "vewBrand", "view_name": "帖子清单", "view_type": "grid"}
BRAND_DEC = {"view_id": "vewDec", "view_name": " 帖子清单 12 月", "view_type": "grid"}
ALL = {"view_id": "vewAll", "view_name": "全部", "view_type": "grid"}


def field(fid, *, primary=False):
    return {"field_id": fid, "is_primary": primary}


class FakeViewTable:
    """够 brand_views 用的那几个方法：列视图、原样的字段、读 / 加某个视图藏的列。"""

    def __init__(self, raw, views, hidden=None, *, list_error=None, hide_error=None,
                 table_id="tblA"):
        self.raw = raw
        self.views = views
        self.hidden = {k: list(v) for k, v in (hidden or {}).items()}
        self.list_error = list_error
        self.hide_error = hide_error or {}
        self.table_id = table_id
        self.hide_calls = []

    def list_views(self):
        if self.list_error:
            raise self.list_error
        return list(self.views)

    def fields_meta_raw(self):
        return self.raw

    def view_hidden_fields(self, view_id):
        return list(self.hidden.get(view_id, []))

    def hide_fields_in_view(self, view_id, field_ids):
        self.hide_calls.append((view_id, list(field_ids)))
        if view_id in self.hide_error:
            raise self.hide_error[view_id]
        now = self.hidden.setdefault(view_id, [])
        added = [i for i in field_ids if i not in now]
        now.extend(added)
        return added


def standard_raw():
    """一张标准表的样子：第一列是索引列，名单里的五列，再加几列内部的。"""
    return {
        "素人编号": field("fldPersona", primary=True),
        F.link: field("fldLink"),
        F.platform: field("fldPlat"),
        F.publish_time: field("fldTime"),
        F.comment_count: field("fldCount"),
        F.count_observed_at: field("fldSeen"),
        "投流平台": field("fldBoostPlat"),
        "流量状态": field("fldTraffic"),
        "评论区明细": field("fldDetail"),
    }


INTERNAL = ["fldBoostPlat", "fldTraffic", "fldDetail"]


class TestWhichViews(unittest.TestCase):
    def test_only_names_starting_with_the_prefix(self):
        self.assertTrue(brand_views.is_brand_view(BRAND))
        self.assertTrue(brand_views.is_brand_view(BRAND_DEC), "前后空白不算")
        self.assertFalse(brand_views.is_brand_view(ALL))
        self.assertFalse(brand_views.is_brand_view(
            {"view_id": "v", "view_name": "对外帖子清单", "view_type": "grid"}),
            "认的是开头，不是包含")

    def test_form_views_are_not_brand_views(self):
        self.assertFalse(brand_views.is_brand_view(
            {"view_id": "v", "view_name": "帖子清单", "view_type": "form"}))


class TestAllowList(unittest.TestCase):
    def test_the_five_columns_and_their_old_names(self):
        allowed = brand_views.allowed_columns(Settings())
        for name in (F.link, F.platform, F.publish_time, F.comment_count,
                     F.count_observed_at, "笔记链接", "发帖时间"):
            self.assertIn(name, allowed)

    def test_exact_match_only(self):
        """「投流平台」含「平台」、「评论区明细」含「评论」，都不能露。"""
        allowed = brand_views.allowed_columns(Settings())
        for name in ("投流平台", "评论区明细", "开投时评论", "流量状态", "最近检查时间"):
            self.assertNotIn(name, allowed)


class TestHideNewColumns(unittest.TestCase):
    def setUp(self):
        self.lines = []

    def hide(self, table, names):
        return brand_views.hide_new_columns(table, names, log=self.lines.append)

    def test_hides_new_columns_in_every_brand_view_and_nowhere_else(self):
        table = FakeViewTable(standard_raw(), [ALL, BRAND, BRAND_DEC])
        done, problems = self.hide(table, ["投流平台", "流量状态"])
        self.assertEqual(problems, [])
        self.assertEqual(table.hide_calls, [("vewBrand", ["fldBoostPlat", "fldTraffic"]),
                                            ("vewDec", ["fldBoostPlat", "fldTraffic"])])
        self.assertEqual(len(done), 2)
        self.assertIn("「帖子清单」", done[0])

    def test_no_brand_view_means_nothing_to_do(self):
        table = FakeViewTable(standard_raw(), [ALL])
        self.assertEqual(self.hide(table, ["投流平台"]), ([], []))
        self.assertEqual(table.hide_calls, [])

    def test_the_index_column_is_never_sent(self):
        table = FakeViewTable(standard_raw(), [BRAND])
        self.hide(table, ["素人编号", "投流平台"])
        self.assertEqual(table.hide_calls, [("vewBrand", ["fldBoostPlat"])])

    def test_nothing_created_reads_nothing(self):
        table = FakeViewTable(standard_raw(), [BRAND], list_error=AssertionError("不该读"))
        self.assertEqual(self.hide(table, []), ([], []))

    def test_cannot_list_views_becomes_a_manual_step_not_an_exception(self):
        table = FakeViewTable(standard_raw(), [BRAND],
                              list_error=feishu.FeishuError(91403, "Forbidden"))
        done, problems = self.hide(table, ["投流平台"])
        self.assertEqual(done, [])
        self.assertEqual(len(problems), 1)
        self.assertIn("投流平台", problems[0])
        self.assertIn("去飞书", problems[0])

    def test_one_view_failing_does_not_stop_the_others(self):
        table = FakeViewTable(standard_raw(), [BRAND, BRAND_DEC],
                              hide_error={"vewBrand": feishu.FeishuError(1254291, "conflict")})
        done, problems = self.hide(table, ["投流平台"])
        self.assertEqual(len(done), 1)
        self.assertEqual(len(problems), 1)
        self.assertIn("「帖子清单」", problems[0])
        self.assertIn("筛选", problems[0], "没藏成时要提醒去看一眼筛选")

    def test_unreadable_fields_is_a_problem(self):
        table = FakeViewTable(None, [BRAND])
        done, problems = self.hide(table, ["投流平台"])
        self.assertEqual(done, [])
        self.assertEqual(len(problems), 1)

    def test_log_has_counts_only(self):
        table = FakeViewTable(standard_raw(), [BRAND],
                              hide_error={"vewBrand": feishu.FeishuError(1, "boom")})
        self.hide(table, ["投流平台"])
        text = "\n".join(self.lines)
        for secret in ("帖子清单", "投流平台", "vewBrand", "fldBoostPlat", "tblA"):
            self.assertNotIn(secret, text)

    def test_unresolved_columns_are_reported_not_silently_skipped(self):
        raw = standard_raw()
        raw["无编号列"] = {"field_id": "", "is_primary": False}
        table = FakeViewTable(raw, [BRAND])
        done, problems = self.hide(table, ["缺失新列", "无编号列"])
        self.assertEqual(done, [])
        self.assertEqual(table.hide_calls, [])
        self.assertEqual(len(problems), 1)
        self.assertIn("缺失新列", problems[0])
        self.assertIn("无编号列", problems[0])
        self.assertIn("去飞书", problems[0])
        text = "\n".join(self.lines)
        for secret in ("缺失新列", "无编号列", "帖子清单"):
            self.assertNotIn(secret, text)

    def test_partial_unresolved_still_hides_resolved_and_reports_missing(self):
        table = FakeViewTable(standard_raw(), [BRAND])
        done, problems = self.hide(table, ["投流平台", "缺失新列", "素人编号"])
        self.assertEqual(table.hide_calls, [("vewBrand", ["fldBoostPlat"])])
        self.assertEqual(len(done), 1)
        self.assertEqual(len(problems), 1)
        self.assertIn("缺失新列", problems[0])
        self.assertNotIn("素人编号", problems[0])
        self.assertNotIn("投流平台", problems[0])

    def test_primary_column_only_is_still_exempt(self):
        table = FakeViewTable(standard_raw(), [BRAND])
        self.assertEqual(self.hide(table, ["素人编号"]), ([], []))
        self.assertEqual(table.hide_calls, [])


class TestExposedColumns(unittest.TestCase):
    allowed = brand_views.allowed_columns(Settings())

    def test_reports_visible_columns_outside_the_list_in_table_order(self):
        table = FakeViewTable(standard_raw(), [ALL, BRAND],
                              hidden={"vewBrand": ["fldTraffic"]})
        got = brand_views.exposed_columns(table, self.allowed)
        self.assertEqual(got, [("帖子清单", ["投流平台", "评论区明细"])])

    def test_fully_hidden_view_is_clean(self):
        table = FakeViewTable(standard_raw(), [BRAND], hidden={"vewBrand": INTERNAL})
        self.assertEqual(brand_views.exposed_columns(table, self.allowed), [("帖子清单", [])])

    def test_old_link_name_is_allowed(self):
        raw = standard_raw()
        raw["笔记链接"] = raw.pop(F.link)
        table = FakeViewTable(raw, [BRAND], hidden={"vewBrand": INTERNAL})
        self.assertEqual(brand_views.exposed_columns(table, self.allowed), [("帖子清单", [])])

    def test_unreadable_fields_raise(self):
        with self.assertRaises(feishu.FeishuError):
            brand_views.exposed_columns(FakeViewTable(None, [BRAND]), self.allowed)


@dataclass
class Entry:
    table_id: str
    app_token: str = "bascA"
    usable: bool = True


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class TestWatch(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.lines = []
        self.tables = {
            "tblExposed": FakeViewTable(standard_raw(), [BRAND], hidden={"vewBrand": ["fldTraffic"]}),
            "tblClean": FakeViewTable(standard_raw(), [BRAND], hidden={"vewBrand": INTERNAL}),
            "tblNoView": FakeViewTable(standard_raw(), [ALL]),
        }
        self.entries = [Entry(t) for t in self.tables] + [Entry("tblOff", usable=False)]
        self.opened = []

        def bitable(app_token, table_id):
            self.opened.append(table_id)
            return self.tables[table_id]

        self.watch = brand_views.Watch(lambda: list(self.entries), bitable, Settings(),
                                       log=self.lines.append, clock=self.clock,
                                       sleep=lambda _s: None)

    def test_first_tick_checks_every_usable_table(self):
        self.assertEqual(self.watch.tick(), 3)
        self.assertNotIn("tblOff", self.opened)
        lines = self.watch.lines("tblExposed")
        self.assertEqual(len(lines), 1)
        self.assertIn("「帖子清单」", lines[0])
        self.assertIn("投流平台、评论区明细", lines[0])
        self.assertEqual(self.watch.lines("tblClean"), [])
        self.assertEqual(self.watch.lines("tblNoView"), [])

    def test_clean_tables_daily_exposed_tables_hourly(self):
        self.watch.tick()
        self.opened.clear()
        self.clock.now += 3600
        self.watch.tick()
        self.assertEqual(self.opened, ["tblExposed"], "一小时后只重查露了列的那张")
        self.opened.clear()
        self.clock.now += 24 * 3600
        self.watch.tick()
        self.assertEqual(sorted(self.opened), ["tblClean", "tblExposed", "tblNoView"])

    def test_fixing_it_in_feishu_clears_the_line_within_an_hour(self):
        self.watch.tick()
        self.tables["tblExposed"].hidden["vewBrand"] = list(INTERNAL)
        self.clock.now += 3600
        self.watch.tick()
        self.assertEqual(self.watch.lines("tblExposed"), [])

    def test_unreadable_table_says_so_and_is_retried_hourly(self):
        self.tables["tblClean"].list_error = feishu.FeishuError(91403, "Forbidden")
        self.watch.tick()
        lines = self.watch.lines("tblClean")
        self.assertEqual(len(lines), 1)
        self.assertIn("没查成", lines[0])
        self.tables["tblClean"].list_error = None
        self.clock.now += 3600
        self.watch.tick()
        self.assertEqual(self.watch.lines("tblClean"), [])

    def test_registry_unreadable_never_raises(self):
        watch = brand_views.Watch(mock.Mock(side_effect=RuntimeError("x")), None, Settings(),
                                  log=self.lines.append, clock=self.clock)
        self.assertEqual(watch.tick(), 0)

    def test_removed_tables_are_forgotten(self):
        self.watch.tick()
        self.entries = [Entry("tblClean")]
        self.watch.tick()
        self.assertEqual(self.watch.lines("tblExposed"), [])

    def test_long_lists_are_cut(self):
        raw = standard_raw()
        for i in range(12):
            raw[f"内部{i}"] = field(f"fldX{i}")
        self.tables["tblExposed"] = FakeViewTable(raw, [BRAND])
        self.watch.tick()
        line = self.watch.lines("tblExposed")[0]
        self.assertIn("等 15 列", line)
        self.assertNotIn("内部11", line)

    def test_log_has_counts_only(self):
        self.tables["tblClean"].list_error = feishu.FeishuError(1, "boom")
        self.watch.tick()
        text = "\n".join(self.lines)
        self.assertIn("查了 3 张表", text)
        for secret in ("帖子清单", "投流平台", "tblExposed", "vewBrand", "bascA", "boom"):
            self.assertNotIn(secret, text)

    def test_annotate_adds_to_health_without_touching_the_input(self):
        self.watch.tick()
        overview = summary.Overview(projects=[
            summary.ProjectSnapshot(label="A", app_token="bascA", table_id="tblExposed",
                                    health=["原来的问题"]),
            summary.ProjectSnapshot(label="B", app_token="bascA", table_id="tblClean")])
        shown = self.watch.annotate(overview)
        self.assertEqual(shown.projects[0].health[0], "原来的问题")
        self.assertEqual(len(shown.projects[0].health), 2)
        self.assertEqual(shown.projects[1].health, [])
        self.assertEqual(overview.projects[0].health, ["原来的问题"], "缓存里那份不动")

    def test_annotate_without_anything_to_add_returns_the_same_object(self):
        overview = summary.Overview(projects=[
            summary.ProjectSnapshot(label="B", app_token="bascA", table_id="tblClean")])
        self.assertIs(self.watch.annotate(overview), overview)
        self.assertIsNone(self.watch.annotate(None))


class TestOnlyTheMonitorPanelSeesIt(unittest.TestCase):
    """露列的提示只并进 _view()（监控面板 / 和 /api/overview）；日报、策略面板用
    _cached_view()，那份快照里不能有（交付材料 22 §七：只在内部报）。"""

    def test_view_adds_and_cached_view_does_not(self):
        watch = mock.Mock()
        marked = summary.Overview(projects=[])
        watch.annotate.return_value = marked
        raw = summary.Overview(projects=[])
        handler = mock.Mock()
        handler.deps = panel._Deps(config=mock.Mock(), cache=mock.Mock(),
                                   settings=Settings(), brand_views=watch)
        handler._cached_view.return_value = (raw, "", 0)
        overview, _, _ = panel.PanelHandler._view(handler)
        self.assertIs(overview, marked)
        watch.annotate.assert_called_once()

    def test_daily_report_text_never_reads_health(self):
        """日报正文的输入（snapshot_report / present_report）不读 health——
        露列提示并在 health 里，所以进不了日报。"""
        import ast
        import inspect
        from xhsearch import daily_report
        for fn in (summary.snapshot_report, daily_report.present_report):
            tree = ast.parse(inspect.getsource(fn).lstrip())
            attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
            self.assertNotIn("health", attrs, fn.__name__)


class TestBuildHidesNewColumns(unittest.TestCase):
    """面板「补齐缺的列」：建好的列马上在对外视图里藏；藏不成进「没成的」。"""

    def build(self, table):
        projects = panel.Projects.__new__(panel.Projects)
        projects.log = lambda _line: None
        projects.config = mock.Mock(allow_option_patch=False, label_column="素人编号")
        projects.settings = Settings()
        projects._bitable = lambda *_a: table
        projects.column_order = lambda: (mock.Mock(notes=[]), [])
        projects._settings_for_table = lambda _tid: Settings()
        table.fields_meta = lambda: {"x": {}}
        result = provision.BuildResult(created=["投流平台"])
        with mock.patch.object(provision, "plan"), \
             mock.patch.object(provision, "build_missing", return_value=result):
            return projects.build("bascA", "tblA")

    def test_hidden_and_said_in_the_summary(self):
        table = FakeViewTable(standard_raw(), [ALL, BRAND])
        result = self.build(table)
        self.assertEqual(table.hide_calls, [("vewBrand", ["fldBoostPlat"])])
        self.assertTrue(result.ok)
        self.assertIn("对外视图「帖子清单」里藏好了新列", result.summary())

    def test_not_hidden_is_a_failure_line_but_columns_still_count(self):
        table = FakeViewTable(standard_raw(), [BRAND],
                              hide_error={"vewBrand": feishu.FeishuError(1, "boom")})
        result = self.build(table)
        self.assertEqual(result.created, ["投流平台"])
        self.assertEqual(len(result.failures), 1)
        self.assertIn("没藏成", result.failures[0])


class TestFeishuViewRequests(unittest.TestCase):
    """飞书视图接口在 HTTP 这一层发的是什么。"""

    def run_with(self, cap, fn):
        with mock.patch.object(feishu.Bitable, "token", return_value="t"), \
             mock.patch.object(transport, "request_with_retry", cap):
            return fn(http_table())

    @staticmethod
    def view(hidden, filter_info=None, hierarchy=None):
        return ok({"view": {"view_id": "vewB", "view_name": "帖子清单", "view_type": "grid",
                            "property": {"hidden_fields": hidden, "filter_info": filter_info,
                                         "hierarchy_config": hierarchy}}})

    FILTER = {"conjunction": "and", "conditions": [
        {"condition_id": "c1", "field_id": "fldLink", "operator": "isNotEmpty", "value": None}]}

    def test_list_views_pages_through(self):
        cap = Captured(
            ok({"items": [{"view_id": "v1", "view_name": "全部", "view_type": "grid"}],
                "has_more": True, "page_token": "p2"}),
            ok({"items": [{"view_id": "v2", "view_name": "帖子清单", "view_type": "grid"}],
                "has_more": False}))
        got = self.run_with(cap, lambda t: t.list_views())
        self.assertEqual([v["view_id"] for v in got], ["v1", "v2"])
        self.assertIn("/tables/tblB/views?page_size=100", cap.calls[0]["url"])
        self.assertIn("page_token=p2", cap.calls[1]["url"])
        self.assertEqual({c["method"] for c in cap.calls}, {"GET"})

    def test_list_views_error_raises_instead_of_empty(self):
        bad = transport.Response(status=200, content_type="application/json",
                                 body=json.dumps({"code": 91403, "msg": "Forbidden"}))
        with self.assertRaises(feishu.FeishuError):
            self.run_with(Captured(bad), lambda t: t.list_views())

    def test_view_hidden_fields_null_is_empty(self):
        self.assertEqual(self.run_with(Captured(self.view(None)),
                                       lambda t: t.view_hidden_fields("vewB")), [])

    def test_hide_sends_old_plus_new_and_keeps_the_filter(self):
        cap = Captured(self.view(["fldOld"], self.FILTER),
                       ok({"view": {}}),
                       self.view(["fldOld", "fldNew"], self.FILTER))
        added = self.run_with(cap, lambda t: t.hide_fields_in_view("vewB", ["fldNew", "fldOld"]))
        self.assertEqual(added, ["fldNew"])
        self.assertEqual([c["method"] for c in cap.calls], ["GET", "PATCH", "GET"])
        self.assertTrue(cap.calls[1]["url"].endswith("/tables/tblB/views/vewB"))
        sent = cap.calls[1]["body"]
        self.assertEqual(list(sent), ["property"], "只发 property，不改视图名")
        self.assertEqual(sent["property"]["hidden_fields"], ["fldOld", "fldNew"])
        self.assertEqual(sent["property"]["filter_info"], self.FILTER, "筛选原样带回去")
        self.assertNotIn("hierarchy_config", sent["property"], "null 的不发")

    def test_already_hidden_sends_nothing(self):
        cap = Captured(self.view(["fldNew"]))
        self.assertEqual(self.run_with(cap, lambda t: t.hide_fields_in_view("vewB", ["fldNew"])), [])
        self.assertEqual([c["method"] for c in cap.calls], ["GET"])

    def test_read_back_missing_a_column_raises(self):
        cap = Captured(self.view([]), ok({"view": {}}), self.view([]))
        with self.assertRaises(feishu.FeishuError) as ctx:
            self.run_with(cap, lambda t: t.hide_fields_in_view("vewB", ["fldNew"]))
        self.assertIn("没藏上", ctx.exception.msg)

    def test_read_back_that_dropped_an_already_hidden_column_raises(self):
        """新列藏上了，但原来藏着的那一列被放出来了（接口整体覆盖时会这样）：也要报。"""
        cap = Captured(self.view(["fldOld"]), ok({"view": {}}), self.view(["fldNew"]))
        with self.assertRaises(feishu.FeishuError) as ctx:
            self.run_with(cap, lambda t: t.hide_fields_in_view("vewB", ["fldNew"]))
        self.assertIn("没藏上", ctx.exception.msg)
        self.assertEqual(cap.calls[1]["body"]["property"]["hidden_fields"], ["fldOld", "fldNew"])

    def test_read_back_with_a_lost_filter_raises(self):
        cap = Captured(self.view([], self.FILTER), ok({"view": {}}), self.view(["fldNew"], None))
        with self.assertRaises(feishu.FeishuError) as ctx:
            self.run_with(cap, lambda t: t.hide_fields_in_view("vewB", ["fldNew"]))
        self.assertIn("筛选", ctx.exception.msg)

    def test_new_condition_ids_alone_are_the_same_filter(self):
        renumbered = {"conjunction": "and", "conditions": [
            {"condition_id": "c9", "field_id": "fldLink", "operator": "isNotEmpty", "value": None}]}
        cap = Captured(self.view([], self.FILTER), ok({"view": {}}),
                       self.view(["fldNew"], renumbered))
        self.assertEqual(self.run_with(cap, lambda t: t.hide_fields_in_view("vewB", ["fldNew"])),
                         ["fldNew"])

    def test_over_the_limit_is_refused_before_writing(self):
        cap = Captured(self.view([f"f{i}" for i in range(300)]))
        with self.assertRaises(feishu.FeishuError):
            self.run_with(cap, lambda t: t.hide_fields_in_view("vewB", ["fldNew"]))
        self.assertEqual([c["method"] for c in cap.calls], ["GET"])

    def test_retry_refreshes_property_instead_of_replaying_stale_body(self):
        updated_filter = {"conjunction": "and", "conditions": [
            {"condition_id": "c2", "field_id": "fldPlat", "operator": "isNotEmpty", "value": None}]}
        conflict = transport.Response(status=200, content_type="application/json",
                                      body=json.dumps({"code": 1254291, "msg": "write conflict"}))
        cap = Captured(
            self.view(["fldOld"], self.FILTER),
            conflict,
            self.view(["fldOld", "fldOther"], updated_filter),
            ok({"view": {}}),
            self.view(["fldOld", "fldOther", "fldNew"], updated_filter),
        )
        with mock.patch.object(feishu.time, "sleep"):
            added = self.run_with(cap, lambda t: t.hide_fields_in_view("vewB", ["fldNew"]))
        self.assertEqual(added, ["fldNew"])
        self.assertEqual([c["method"] for c in cap.calls], ["GET", "PATCH", "GET", "PATCH", "GET"])
        second_patch = cap.calls[3]["body"]["property"]
        self.assertEqual(second_patch["hidden_fields"], ["fldOld", "fldOther", "fldNew"])
        self.assertEqual(second_patch["filter_info"], updated_filter)

    def test_transient_http_500_refreshes_property_before_retry(self):
        err500 = transport.Response(status=500, content_type="text/plain", body="boom")
        cap = Captured(
            self.view(["fldOld"], self.FILTER),
            err500,
            self.view(["fldOld", "fldOther"], self.FILTER),
            ok({"view": {}}),
            self.view(["fldOld", "fldOther", "fldNew"], self.FILTER),
        )
        with mock.patch.object(feishu.time, "sleep"):
            added = self.run_with(cap, lambda t: t.hide_fields_in_view("vewB", ["fldNew"]))
        self.assertEqual(added, ["fldNew"])
        self.assertEqual([c["method"] for c in cap.calls], ["GET", "PATCH", "GET", "PATCH", "GET"])
        self.assertEqual(cap.calls[3]["body"]["property"]["hidden_fields"],
                         ["fldOld", "fldOther", "fldNew"])

    def test_concurrent_updates_across_bitable_instances_are_serialized(self):
        import threading
        state = {"hidden": ["fldOld"], "filter": self.FILTER}
        state_lock = threading.Lock()
        first_get_entered = threading.Event()
        release_first = threading.Event()
        order = []

        def fake_req(method, url, headers, body="", **_kw):
            if method == "GET":
                with state_lock:
                    snap = (list(state["hidden"]), state["filter"])
                    idx = len(order)
                    order.append(("GET", idx))
                if idx == 0:
                    first_get_entered.set()
                    release_first.wait(timeout=2.0)
                return self.view(snap[0], snap[1])
            if method == "PATCH":
                payload = json.loads(body)["property"]
                with state_lock:
                    state["hidden"] = list(payload["hidden_fields"])
                    state["filter"] = payload.get("filter_info")
                    order.append(("PATCH", list(state["hidden"])))
                return ok({"view": {}})
            raise AssertionError(method)

        results = {}
        errors = []

        def worker(tag, fid):
            try:
                t = http_table()
                results[tag] = t.hide_fields_in_view("vewConcurrent", [fid])
            except BaseException as exc:
                errors.append(exc)

        with mock.patch.object(feishu.Bitable, "token", return_value="t"), \
             mock.patch.object(transport, "request_with_retry", side_effect=fake_req):
            t1 = threading.Thread(target=worker, args=("a", "fldA"))
            t2 = threading.Thread(target=worker, args=("b", "fldB"))
            t1.start()
            self.assertTrue(first_get_entered.wait(timeout=2.0))
            t2.start()
            # Give t2 time to block on the per-view lock while t1 holds it.
            feishu.time.sleep(0.05)
            self.assertEqual(len(order), 1, "第二个实例必须等第一个实例完成读-改-写再读")
            release_first.set()
            t1.join(timeout=3.0)
            t2.join(timeout=3.0)

        self.assertEqual(errors, [])
        self.assertEqual(state["hidden"], ["fldOld", "fldA", "fldB"])
        self.assertEqual(results, {"a": ["fldA"], "b": ["fldB"]})

    def test_incomplete_fields_pagination_fails_exposure_audit(self):
        cap = Captured(
            ok({"items": [BRAND], "has_more": False}),
            ok({"items": [{"field_id": "fldLink", "field_name": F.link, "type": 15}],
                "has_more": True, "page_token": ""}),
        )
        with self.assertRaises(feishu.FeishuError):
            self.run_with(cap, lambda t: brand_views.exposed_columns(
                t, brand_views.allowed_columns(Settings())))


if __name__ == "__main__":
    unittest.main()
