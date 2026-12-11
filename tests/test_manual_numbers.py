"""搜索指数（每周一贴）：建表按钮背后的 create、后台读表的 Feed。全部离线，飞书全是假的。

钉的是这几件：只有点按钮才建、点几次都只有一个 base 一张表、半路失败下一次在同一个 base 里接着建、
权限只开一次、从不删表；读表翻页翻到底、缺列点名、读挂了留着上一份只记类名、页面从不等飞书。
"""

import json
import threading
import unittest
from unittest import mock

from xhsearch import board, feishu, manual_numbers as mn, panel_settings, period_view, provision, transport

CHAT = "oc_demo_ops"
PLAN = provision.SharePlan(editor_chats=(CHAT,), labels={CHAT: "示例运营群"})


class MemoryStore:
    """只实现 manual_numbers 会调的两个方法：read_one、update_json（和 SettingsStore 一样的签名）。
    set_json 不给用：它把整格打进日志，里面有完整的 app_token 和链接。"""

    def __init__(self, values=None, events=None):
        self.values = dict(values or {})
        self.app_token = "bascnREGDEMO"
        self.writes = []
        self.reads = []
        self.fail_sets = 0
        self.events = events if events is not None else []

    def read_one(self, key):
        self.reads.append(key)
        return self.values.get(key)

    def update_json(self, key, change, default):
        text = self.values.get(key)
        value = change(json.loads(text) if text else default)
        if self.fail_sets:
            self.fail_sets -= 1
            raise feishu.FeishuError(1254290, "TooManyRequest")
        self.events.append(("save", key, value.get("table_id")))
        self.writes.append((key, dict(value)))
        self.values[key] = json.dumps(value, ensure_ascii=False)
        return value

    def set_json(self, key, value):
        raise AssertionError("set_json 会把整格（完整 app_token、链接）打进日志：用 update_json")


class FailingNth(MemoryStore):
    """第 n 次写「面板设置」报错（飞书 Write conflict 这种）：飞书那边其实可能已经做完了前面的事。"""

    def __init__(self, n, **kwargs):
        super().__init__(**kwargs)
        self.n = n
        self.count = 0

    def update_json(self, key, change, default):
        self.count += 1
        if self.count == self.n:
            raise feishu.FeishuError(1254291, "Write conflict")
        return super().update_json(key, change, default)


class FakeTable:
    def __init__(self, rows=(), meta=None):
        self.rows = list(rows)
        self.meta = meta if meta is not None else {name: {"type": 1} for name in mn.READ_COLUMNS}
        self.fail = None
        self.searches = []

    def fields_meta(self):
        return self.meta

    def search(self, names, **kwargs):
        self.searches.append((list(names), kwargs))
        if self.fail is not None:
            raise self.fail
        return [{"record_id": r.get("record_id", ""),
                 "fields": {k: v for k, v in r.items() if k != "record_id" and k in names}}
                for r in self.rows]


class FakeWorkspace:
    def __init__(self, events=None):
        self.events = events if events is not None else []
        self.bases = []
        self.tables = {}
        self.members = []
        self.fail_create_table = 0
        self.fail_members = set()
        self.bitables = {}
        self.slow = None                   # 测并发：create_base 停在这里等

    def create_base(self, name):
        self.events.append(("create_base", name))
        if self.slow is not None:
            self.slow.wait(1)
        token = f"bascnDEMO{len(self.bases) + 1}"
        self.bases.append(token)
        self.tables[token] = [{"name": "数据表", "table_id": "tblDEFAULT"}]
        return {"app_token": token, "url": f"https://demo.example.cn/base/{token}",
                "default_table_id": "tblDEFAULT"}

    def create_table(self, app, name, fields, *, default_view_name=""):
        self.events.append(("create_table", app, name,
                            tuple(f["field_name"] for f in fields), default_view_name))
        if self.fail_create_table:
            self.fail_create_table -= 1
            raise feishu.FeishuError(1254000, "WrongRequestBody")
        table_id = f"tblIDX{len(self.tables[app])}"
        self.tables[app].append({"name": name, "table_id": table_id})
        return table_id

    def list_tables(self, app):
        self.events.append(("list_tables", app))
        return [dict(t) for t in self.tables.get(app, [])]

    def delete_table(self, *args, **kwargs):
        raise AssertionError("从不删表")

    def add_member(self, app, kind, member_id, perm, **kwargs):
        self.events.append(("add_member", app, kind, member_id, perm))
        if member_id in self.fail_members:
            raise feishu.FeishuError(1063002, "Permission denied")
        self.members.append((app, kind, member_id, perm))

    def table(self, app, table_id):
        return self.bitables.setdefault((app, table_id), FakeTable())


def quiet(*_args):
    pass


class CreateCase(unittest.TestCase):
    def setUp(self):
        mn._PENDING.clear()
        self.addCleanup(mn._PENDING.clear)
        self.events = []
        self.store = MemoryStore(events=self.events)
        self.workspace = FakeWorkspace(events=self.events)

    def create(self, plan=PLAN):
        return mn.create(self.workspace, self.store, plan, log=quiet)

    def calls(self, name):
        return [e for e in self.events if e[0] == name]

    def saved(self):
        return json.loads(self.store.values[mn.KEY])


class TestFirstClick(CreateCase):
    def test_builds_one_base_and_one_table_then_shares_once(self):
        result = self.create()
        self.assertEqual(result["state"], "created")
        self.assertEqual(self.calls("create_base"), [("create_base", "linkcheck · 人工填的数")])
        app = self.workspace.bases[0]
        self.assertEqual(self.calls("create_table"), [
            ("create_table", app, "搜索指数", ("日期", "原值", "项目代号", "指标", "来源", "备注"), "全部")])
        self.assertTrue(all(f["type"] == 1 for f in mn.FIELDS), "六列全是文本列")
        # 权限只开一次，开的是「新建的表给谁开权限」那一份。
        self.assertEqual(self.workspace.members, [(app, "openchat", CHAT, "edit")])
        self.assertEqual(result["shared"], ["群 示例运营群 可编辑"])
        self.assertEqual(result["share_failures"], [])
        self.assertEqual(result["note"], mn.NOTE)
        self.assertIn("?table=tblIDX1", result["url"])
        saved = self.saved()
        self.assertEqual((saved["app_token"], saved["table_id"], saved["shared"]),
                         (app, "tblIDX1", True))
        self.assertIn("?table=tblIDX1", saved["url"])
        # 飞书自带的默认表还在。
        self.assertIn({"name": "数据表", "table_id": "tblDEFAULT"}, self.workspace.tables[app])

    def test_the_base_is_written_down_before_the_table_is_built(self):
        self.create()
        order = [e[0] for e in self.events if e[0] in ("create_base", "save", "create_table")]
        self.assertEqual(order[:3], ["create_base", "save", "create_table"])
        first = self.store.writes[0][1]
        self.assertEqual((first["app_token"], first["table_id"], first["shared"]),
                         (self.workspace.bases[0], "", False))
        self.assertTrue(all(key == panel_settings.KEY_MANUAL for key, _ in self.store.writes))

    def test_second_click_answers_exists_and_touches_nothing(self):
        first = self.create()
        self.assertIs(first["shared_now"], True)
        before = len(self.events)
        second = self.create()
        self.assertEqual(second["state"], "exists")
        self.assertEqual(second["url"], first["url"])
        self.assertEqual(second["note"], "")
        self.assertEqual((second["shared"], second["share_failures"]), ([], []))
        self.assertIs(second["shared_now"], False)
        later = [e[0] for e in self.events[before:]]
        self.assertEqual(later, ["list_tables"], "只看一眼表还在不在")

    def test_share_plan_is_only_worked_out_when_sharing(self):
        plan = mock.Mock(return_value=PLAN)
        self.create(plan)
        self.create(plan)
        plan.assert_called_once_with()

    def test_share_plan_failing_builds_nothing(self):
        """给谁开要读「面板设置」：读不到就整个不建，不留下一张建好了、权限却没开的表。"""
        plan = mock.Mock(side_effect=feishu.FeishuError(1254290, "TooManyRequest"))
        with self.assertRaises(feishu.FeishuError):
            self.create(plan)
        self.assertEqual((self.workspace.bases, self.calls("create_table"), self.store.writes), ([], [], []))
        result = self.create()
        self.assertEqual(result["state"], "created")
        self.assertEqual(len(self.workspace.bases), 1)
        self.assertEqual(len(self.workspace.members), 1)

    def test_the_shared_mark_is_written_before_anyone_is_added(self):
        seen = []
        add = self.workspace.add_member

        def watching(*args, **kwargs):
            seen.append(self.saved()["shared"])
            return add(*args, **kwargs)

        self.workspace.add_member = watching
        self.create()
        self.assertEqual(seen, [True], "先记上「开过」再开")
        self.assertEqual(self.store.writes[-1][1]["shared"], True)
        self.assertEqual(self.calls("save")[-1], ("save", mn.KEY, "tblIDX1"))
        self.assertEqual(self.events[-1][0], "add_member", "开完之后不再写：写不上也不会害得下次再开一遍")

    def test_two_people_clicking_together_get_one_base(self):
        self.workspace.slow = threading.Event()
        results = []

        def click():
            results.append(self.create()["state"])

        threads = [threading.Thread(target=click) for _ in range(2)]
        for thread in threads:
            thread.start()
        self.workspace.slow.set()
        for thread in threads:
            thread.join(5)
        self.assertEqual(sorted(results), ["created", "exists"])
        self.assertEqual(len(self.workspace.bases), 1)
        self.assertEqual(len(self.calls("create_table")), 1)
        self.assertEqual(len(self.workspace.members), 1)

    def test_never_deletes_a_table(self):
        self.create()
        self.workspace.tables[self.workspace.bases[0]].pop()
        self.create()
        self.assertFalse(self.calls("delete_table"))


class TestRecovery(CreateCase):
    def test_table_deleted_in_feishu_is_rebuilt_in_the_same_base_without_sharing_again(self):
        self.create()
        app = self.workspace.bases[0]
        self.workspace.tables[app] = [t for t in self.workspace.tables[app]
                                      if t["name"] != "搜索指数"]
        result = self.create()
        self.assertEqual(result["state"], "recreated")
        self.assertIs(result["shared_now"], False, "回执要分得清「这次没开」和「开了但没配人」")
        self.assertEqual(len(self.workspace.bases), 1)
        self.assertEqual([e[1] for e in self.calls("create_table")], [app, app])
        self.assertEqual(len(self.workspace.members), 1, "已经开过权限，不再给群发通知")
        self.assertEqual(result["note"], mn.NOTE)
        new_id = self.workspace.tables[app][-1]["table_id"]
        self.assertEqual(self.saved()["table_id"], new_id)
        self.assertIn(f"?table={new_id}", result["url"])

    def test_table_failing_after_the_base_was_built_continues_in_that_base(self):
        self.workspace.fail_create_table = 1
        with self.assertRaises(feishu.FeishuError):
            self.create()
        app = self.workspace.bases[0]
        self.assertEqual((self.saved()["app_token"], self.saved()["table_id"]), (app, ""))
        self.assertEqual(self.workspace.members, [], "表没建成，先不开权限")
        result = self.create()
        self.assertEqual(result["state"], "recreated")
        self.assertEqual(len(self.workspace.bases), 1, "不再建第二个 base")
        self.assertEqual(self.saved()["table_id"], "tblIDX1")
        self.assertEqual(self.workspace.members, [(app, "openchat", CHAT, "edit")])
        self.assertTrue(self.saved()["shared"])
        self.assertIs(result["shared_now"], True)

    def test_first_save_failing_reuses_the_base_held_in_memory(self):
        self.store.fail_sets = 1
        with self.assertRaises(feishu.FeishuError):
            self.create()
        self.assertNotIn(mn.KEY, self.store.values)
        self.assertEqual(len(self.workspace.bases), 1)
        result = self.create()
        self.assertEqual(len(self.workspace.bases), 1, "记位置那一步没成，下一次也不再建 base")
        self.assertEqual(self.saved()["app_token"], self.workspace.bases[0])
        self.assertEqual(result["state"], "recreated")
        self.assertEqual(mn._PENDING, {})

    def test_a_table_of_that_name_already_in_the_base_is_adopted(self):
        self.workspace.tables["bascnDEMO9"] = [{"name": "数据表", "table_id": "tblDEFAULT"},
                                               {"name": "搜索指数", "table_id": "tblKEPT"}]
        self.store.values[mn.KEY] = json.dumps(
            {"app_token": "bascnDEMO9", "table_id": "", "url": "https://demo.example.cn/base/x",
             "shared": True, "at": 1})
        result = self.create()
        self.assertEqual(result["state"], "recreated")
        self.assertEqual(self.calls("create_table"), [])
        self.assertEqual(self.saved()["table_id"], "tblKEPT")
        self.assertEqual(self.workspace.members, [])

    def test_a_failed_write_after_sharing_never_shares_twice(self):
        """开权限前后哪一笔「面板设置」写不上，点几次都只给群发一条通知。"""
        for failing in (1, 2, 3):
            with self.subTest(failing_write=failing):
                mn._PENDING.clear()
                self.events.clear()
                self.store = FailingNth(failing, events=self.events)
                self.workspace = FakeWorkspace(events=self.events)
                results = []
                for _ in range(3):
                    try:
                        results.append(self.create()["state"])
                    except feishu.FeishuError:
                        results.append("400")
                self.assertEqual(results[0], "400")
                self.assertEqual(len(self.calls("add_member")), 1, results)
                self.assertEqual(len(self.workspace.bases), 1)
                self.assertTrue(self.saved()["shared"])

    def test_a_table_left_unshared_is_shared_once_on_the_next_click(self):
        """表建好了、记「开过」那一笔没写上（shared 还是 false）：下一次点表在，只补开权限，回执说这一次开了。"""
        self.store.values[mn.KEY] = json.dumps(
            {"app_token": "bascnDEMO9", "table_id": "tblKEPT", "url": "https://demo.example.cn/base/x",
             "shared": False, "at": 1})
        self.workspace.tables["bascnDEMO9"] = [{"name": "搜索指数", "table_id": "tblKEPT"}]
        self.workspace.fail_members = {CHAT}
        result = self.create()
        self.assertEqual(result["state"], "exists")
        self.assertIs(result["shared_now"], True)
        self.assertEqual(len(result["share_failures"]), 1)
        self.assertEqual(self.calls("create_table"), [])
        again = self.create()
        self.assertEqual((again["state"], again["shared_now"]), ("exists", False))
        self.assertEqual(len(self.calls("add_member")), 1, "不自动重试")

    def test_share_failures_are_listed_and_not_retried(self):
        self.workspace.fail_members = {CHAT}
        result = self.create()
        self.assertEqual(result["state"], "created")
        self.assertEqual(result["shared"], [])
        self.assertEqual(len(result["share_failures"]), 1)
        self.assertIn("示例运营群", result["share_failures"][0])
        # 「直接新建一张」那边叫人把应用拉进群「再来一次」：这张表开过就不再开、没有再点的按钮，不这么说。
        self.assertEqual(result["share_failures"][0],
                         "给群「示例运营群」开可编辑失败：飞书接口报错 [1063002] Permission denied")
        self.assertTrue(self.saved()["shared"], "开过一次就记上")
        self.create()
        self.assertEqual(len(self.calls("add_member")), 1, "不自动重试：每加一次群就发一条通知")

    def test_an_unreadable_location_refuses_instead_of_building_another_base(self):
        for text in ("不是 JSON", "[]", json.dumps({"app_token": "../x", "table_id": ""}),
                     json.dumps({"app_token": "bascnOK", "table_id": "tbl?x"})):
            with self.subTest(text=text):
                self.store.values[mn.KEY] = text
                with self.assertRaises(mn.BrokenLocation) as caught:
                    self.create()
                self.assertIsInstance(caught.exception, ValueError, "面板翻成 400")
        self.assertEqual(self.workspace.bases, [])


class TestLocation(unittest.TestCase):
    def test_empty_is_none(self):
        for text in (None, "", "  "):
            self.assertIsNone(mn.location(text))

    def test_reads_the_shape_it_writes(self):
        loc = mn.location(json.dumps({"app_token": "bascnDEMO1", "table_id": "tblIDX1",
                                      "url": "https://demo.example.cn/base/bascnDEMO1?table=tblIDX1",
                                      "shared": True, "at": 1700000000000}))
        self.assertEqual(loc["app_token"], "bascnDEMO1")
        self.assertEqual(loc["table_id"], "tblIDX1")
        self.assertIs(loc["shared"], True)
        self.assertEqual(loc["at"], 1700000000000)

    def test_odd_extras_are_dropped_not_trusted(self):
        loc = mn.location(json.dumps({"app_token": "bascnDEMO1", "table_id": "",
                                      "url": 5, "shared": "yes", "at": True}))
        self.assertEqual((loc["url"], loc["shared"], loc["at"]), ("", False, None))


# ---------- 读表 ----------


def ok(payload):
    return transport.Response(200, "application/json",
                              json.dumps({"code": 0, "data": payload}, ensure_ascii=False), "req")


class TestRead(unittest.TestCase):
    def test_a_missing_required_column_is_named_and_no_rows_are_read(self):
        table = FakeTable(meta={"日期": {}, "项目代号": {}, "指标": {}, "来源": {}})
        self.assertEqual(mn.read(table), {"rows": [], "missing": ["原值"]})
        self.assertEqual(table.searches, [])

    def test_source_and_note_may_be_missing(self):
        table = FakeTable(rows=[{"record_id": "rec1", "日期": "2026-12-07", "原值": "-",
                                 "项目代号": "DEMO", "指标": "品牌词合计"}],
                          meta={"日期": {}, "原值": {}, "项目代号": {}, "指标": {}})
        found = mn.read(table)
        self.assertEqual(found["missing"], [])
        self.assertEqual(found["rows"], [{"record_id": "rec1", "日期": "2026-12-07", "原值": "-",
                                          "项目代号": "DEMO", "指标": "品牌词合计"}])
        self.assertEqual(table.searches[0][0], ["日期", "原值", "项目代号", "指标"])
        self.assertEqual(table.searches[0][1], {"page_size": 500})

    def test_unreadable_columns_raise(self):
        table = FakeTable(meta=None)
        table.meta = None
        with self.assertRaises(feishu.FeishuError):
            mn.read(table)

    def test_cells_come_back_as_typed(self):
        table = FakeTable(rows=[{"record_id": "rec1", "日期": 1796572800000.0, "原值": 3420.0,
                                 "项目代号": [{"type": "text", "text": "DEMO"}],
                                 "指标": "品类：示例词", "来源": None}])
        row = mn.read(table)["rows"][0]
        self.assertEqual(row["日期"], 1796572800000, "日期列被改成了日期类型：毫秒原样交给 period_check")
        self.assertEqual(row["原值"], "3420", "数字列里的整数不带 .0")
        self.assertEqual(row["项目代号"], "DEMO")
        self.assertEqual(row["来源"], "")

    def test_reads_every_page_of_500(self):
        total = 1203
        records = [{"record_id": f"rec{i}", "fields": {"日期": "2026-12-07", "原值": str(i),
                                                       "项目代号": "DEMO", "指标": "品牌词合计"}}
                   for i in range(total)]
        pages = [records[i:i + 500] for i in range(0, total, 500)]
        urls = []

        def fake_post(url, headers, body, timeout=30.0):
            urls.append(url)
            index = len(urls) - 1
            more = index + 1 < len(pages)
            payload = {"items": pages[index], "has_more": more}
            if more:
                payload["page_token"] = f"p{index + 1}"
            return ok(payload)

        table = feishu.Bitable("app-id", "app-secret", "bascnDEMO1", "tblIDX1")
        table._token = feishu._Token("test-token", float("inf"))
        meta = {f["field_name"]: {"type": 1, "ui_type": "Text", "options": None} for f in mn.FIELDS}
        with mock.patch.object(table, "fields_meta", return_value=meta), \
             mock.patch.object(transport, "post", side_effect=fake_post), \
             mock.patch("time.sleep"):
            found = mn.read(table)
        self.assertEqual(len(found["rows"]), total)
        self.assertEqual(len(urls), 3)
        self.assertTrue(all("page_size=500" in url for url in urls))
        self.assertEqual(found["rows"][-1]["原值"], str(total - 1))


# ---------- 后台读（Feed）----------


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


LOC = {"app_token": "bascnDEMO1", "table_id": "tblIDX1",
       "url": "https://demo.example.cn/base/bascnDEMO1?table=tblIDX1", "shared": True, "at": 1}


class FeedCase(unittest.TestCase):
    def setUp(self):
        self.clock, self.wall = Clock(), Clock()
        self.wall.now = 1796600000.0
        self.jobs = []
        self.logs = []
        self.store = MemoryStore({mn.KEY: json.dumps(LOC),
                                  board.KEY: json.dumps({"DEMO_phase1": {"start": "2026-11-02"}})})
        self.workspace = FakeWorkspace()
        self.workspace.tables["bascnDEMO1"] = [{"name": "搜索指数", "table_id": "tblIDX1"}]
        self.table = self.workspace.table("bascnDEMO1", "tblIDX1")
        self.table.rows = [{"record_id": "rec1", "日期": "2026-12-07", "原值": "3,420",
                            "项目代号": "DEMO", "指标": "品牌词合计", "来源": "后台"}]
        self.made = []
        self.feed = mn.Feed(lambda: self.store, self.get_workspace, clock=self.clock,
                            wall=self.wall, spawn=self.jobs.append, log=self.logs.append)

    def get_workspace(self):
        self.made.append(1)
        return self.workspace

    def run_jobs(self):
        while self.jobs:
            self.jobs.pop(0)()


class TestFeed(FeedCase):
    def test_view_never_waits_for_feishu(self):
        snap = self.feed.view()
        self.assertEqual(snap.state, "loading")
        self.assertEqual(len(self.jobs), 1, "读放到后台")
        self.assertEqual(self.store.reads, [], "页面这一刻一行飞书都没读")
        self.run_jobs()
        snap = self.feed.view()
        self.assertEqual(snap.state, "ready")
        self.assertEqual(snap.rows[0]["原值"], "3,420")
        self.assertEqual(snap.row_count, 1)
        self.assertEqual(snap.periods_raw, {"DEMO_phase1": {"start": "2026-11-02"}})
        self.assertEqual(snap.read_at, self.wall.now)
        self.assertEqual(snap.location["table_id"], "tblIDX1")

    def test_reads_again_only_after_a_minute(self):
        self.feed.view()
        self.run_jobs()
        self.clock.now += 59
        self.feed.view()
        self.assertEqual(self.jobs, [])
        self.clock.now += 2
        self.feed.view()
        self.assertEqual(len(self.jobs), 1)

    def test_forced_prime_reads_now_and_again_after_a_running_read(self):
        self.feed.view()
        self.run_jobs()
        self.feed.prime(force=True)
        self.assertEqual(len(self.jobs), 1, "点「重新取数」立刻读，不等那 1 分钟")
        self.feed.prime(force=True)
        self.assertEqual(len(self.jobs), 1, "正在读：记着读完再读一遍")
        self.jobs.pop(0)()
        self.assertEqual(len(self.jobs), 1)
        self.jobs.pop(0)()
        self.assertEqual(self.jobs, [])

    def test_a_failed_read_keeps_the_last_rows_and_logs_only_the_class_name(self):
        self.feed.view()
        self.run_jobs()
        self.table.fail = feishu.FeishuError(1254045, "格子里的原值 3,420 和链接")
        self.clock.now += 61
        self.feed.view()
        self.run_jobs()
        snap = self.feed.view()
        self.assertEqual(snap.state, "ready")
        self.assertEqual(snap.error, "FeishuError")
        self.assertEqual(snap.rows[0]["原值"], "3,420", "留着上一份")
        self.assertTrue(self.logs)
        self.assertFalse(any("3,420" in line or "链接" in line for line in self.logs))
        # 1 分钟后再试，读成了 error 就清掉。
        self.table.fail = None
        self.clock.now += 59
        self.feed.view()
        self.assertEqual(self.jobs, [])
        self.clock.now += 2
        self.feed.view()
        self.run_jobs()
        self.assertEqual(self.feed.view().error, "")

    def test_first_read_failing_is_an_error_state(self):
        self.table.fail = feishu.FeishuError(1254045, "x")
        self.feed.view()
        self.run_jobs()
        snap = self.feed.view()
        self.assertEqual((snap.state, snap.error, snap.rows), ("error", "FeishuError", ()))

    def test_a_table_gone_from_the_base_reads_as_deleted(self):
        self.table.fail = feishu.FeishuError(1254004, "TableIdNotFound")
        self.workspace.tables["bascnDEMO1"] = []
        self.feed.view()
        self.run_jobs()
        snap = self.feed.view()
        self.assertEqual(snap.state, "deleted")
        self.assertEqual(snap.error, "")

    def test_no_location_reads_as_missing_and_builds_nothing(self):
        self.store.values.pop(mn.KEY)
        self.feed.view()
        self.run_jobs()
        self.assertEqual(self.feed.view().state, "missing")
        self.assertEqual(self.workspace.bases, [])
        self.assertEqual(self.made, [], "表都没有，连飞书客户端都不用拿")

    def test_a_base_without_a_table_yet_reads_as_missing(self):
        self.store.values[mn.KEY] = json.dumps(dict(LOC, table_id=""))
        self.feed.view()
        self.run_jobs()
        self.assertEqual(self.feed.view().state, "missing")

    def test_an_unreadable_location_reads_as_broken(self):
        self.store.values[mn.KEY] = "{坏了"
        self.feed.view()
        self.run_jobs()
        self.assertEqual(self.feed.view().state, "broken")

    def test_the_workspace_is_fetched_once(self):
        for _ in range(3):
            self.feed.prime(force=True)
            self.run_jobs()
        self.assertEqual(len(self.made), 1)

    def test_a_click_receipt_shows_then_expires_after_a_day(self):
        self.feed.view()
        self.run_jobs()
        self.feed.created({"state": "created", "url": LOC["url"], "shared": ["群 示例运营群 可编辑"],
                           "share_failures": [], "location": dict(LOC)})
        self.assertEqual(len(self.jobs), 1, "建完立刻重读")
        snap = self.feed.view()
        self.assertEqual(snap.created["shared"], ["群 示例运营群 可编辑"])
        self.wall.now += mn.CREATED_SHOWN_SECONDS + 1
        self.assertIsNone(self.feed.view().created)

    def test_exists_is_not_a_receipt(self):
        self.feed.created({"state": "exists", "url": "", "shared": [], "share_failures": [],
                           "shared_now": False, "location": dict(LOC)})
        self.assertIsNone(self.feed.view().created)

    def click_while_reading(self):
        """后台那一趟读到一半（表的位置已经读过了）时，有人点了按钮、建完了（panel.py 那条路：create 再 created）。"""
        mn._PENDING.clear()
        self.addCleanup(mn._PENDING.clear)
        original = self.store.read_one
        clicked = []

        def read_one(key):
            value = original(key)
            if key == board.KEY and not clicked:
                clicked.append(mn.create(self.workspace, self.store, PLAN, log=quiet))
                self.feed.created(clicked[0])
            return value

        self.store.read_one = read_one
        return clicked

    def test_a_read_started_before_the_click_does_not_undo_it(self):
        """点之前就在读的那一趟读到「还没建」「被删了」：读完不能盖掉刚建好的，不然按钮刷新出来的页面
        一边说「建好了」、一边又说表还没建、又给一个建表按钮。"""
        for setup, before in (("missing", "created"), ("deleted", "recreated")):
            with self.subTest(setup=setup):
                self.setUp()
                if setup == "missing":
                    self.store.values.pop(mn.KEY)
                else:
                    self.workspace.tables["bascnDEMO1"] = []
                    self.table.fail = feishu.FeishuError(1254004, "TableIdNotFound")
                self.feed.view()
                clicked = self.click_while_reading()
                self.jobs.pop(0)()                  # 这一趟读到的是点以前的样子
                self.assertEqual(clicked[0]["state"], before)
                snap = self.feed.view()
                self.assertEqual(snap.state, "ready")
                self.assertEqual(snap.location["table_id"], clicked[0]["location"]["table_id"])
                self.assertTrue(snap.refreshing, "点完要的那一趟重读还在后面")
                html, _ = period_view.monitor_section(snap, None, ["DEMO_phase1"],
                                                      feishu_base="https://demo.example.cn",
                                                      now_ms=int(self.wall.now * 1000))
                self.assertIn("建好了：", html)
                self.assertNotIn("data-manual-create", html)
                self.assertEqual(len(self.jobs), 1)
                self.run_jobs()                      # 点完要的那一趟：读到的是新表
                snap = self.feed.view()
                self.assertEqual((snap.state, snap.refreshing), ("ready", False))
                self.assertEqual(snap.location["table_id"], clicked[0]["location"]["table_id"])

    def test_a_click_clears_the_note_of_a_read_that_failed_before_it(self):
        """上一趟没读成（飞书抖了一下），接着点按钮建成了：刷新出来不能一边说「建好了」、一边说「没读到表，
        下面是 … 读的那份；1 分钟后再读」（点完马上就重读，「正在重读」那句也要能出来）。"""
        mn._PENDING.clear()
        self.addCleanup(mn._PENDING.clear)
        self.store.values.pop(mn.KEY)
        self.feed.view()
        self.run_jobs()
        self.assertEqual(self.feed.view().state, "missing")
        self.store.read_one = mock.Mock(side_effect=feishu.FeishuError(1254290, "TooManyRequest"))
        self.feed.prime(force=True)
        self.run_jobs()
        self.assertEqual(self.feed.view().error, "FeishuError")
        del self.store.read_one
        self.feed.created(mn.create(self.workspace, self.store, PLAN, log=quiet))
        snap = self.feed.view()
        self.assertEqual((snap.state, snap.error, snap.refreshing), ("ready", "", True))

    def test_a_click_after_a_first_read_that_failed_reads_as_loading(self):
        """一遍都没读成过（state=error）时点了「开权限」（重新部署前打开的页面）：清掉没读成那句以后不能
        剩一个没有类名的 error，页面说正在读表。"""
        self.table.fail = feishu.FeishuError(1254045, "x")
        self.feed.view()
        self.run_jobs()
        self.assertEqual(self.feed.view().state, "error")
        self.feed.created({"state": "exists", "url": LOC["url"], "shared": ["群 示例运营群 可编辑"],
                           "share_failures": [], "shared_now": True, "location": dict(LOC)})
        snap = self.feed.view()
        self.assertEqual((snap.state, snap.error), ("loading", ""))
        self.table.fail = None
        self.run_jobs()
        self.assertEqual(self.feed.view().state, "ready")

    def test_exists_that_shared_this_time_is_a_receipt_and_keeps_the_rows(self):
        """表早就有、这一次只补开了权限：没开成的要在页面上说（按钮只刷新页面，不看回包）。"""
        self.feed.view()
        self.run_jobs()
        self.feed.created({"state": "exists", "url": LOC["url"], "shared": [],
                           "share_failures": ["给群「示例运营群」开可编辑失败：x"], "shared_now": True,
                           "location": dict(LOC)})
        snap = self.feed.view()
        self.assertEqual(snap.created["share_failures"], ["给群「示例运营群」开可编辑失败：x"])
        self.assertEqual(snap.row_count, 1, "表早就有：手里读到的行不清掉")

    def test_a_reload_that_starts_a_read_says_it_is_refreshing(self):
        """贴完过 1 分钟刷新：这一次打开才开始读，拿到的还是上一份，要让页面说「正在重读」。"""
        self.feed.view()
        self.run_jobs()
        snap = self.feed.view()
        self.assertFalse(snap.refreshing, "1 分钟内：不读，拿到的就是最新的")
        self.clock.now += mn.FEED_TTL + 1
        snap = self.feed.view()
        self.assertTrue(snap.refreshing)
        self.assertEqual(snap.row_count, 1, "还是上一份")
        self.table.rows.append({"record_id": "rec2", "日期": "2026-12-08", "原值": "3,500",
                                "项目代号": "DEMO", "指标": "品牌词合计", "来源": ""})
        self.run_jobs()
        snap = self.feed.view()
        self.assertFalse(snap.refreshing)
        self.assertEqual(snap.row_count, 2)

    def test_the_settings_log_never_carries_the_token_or_the_link(self):
        """真的 SettingsStore：set_json 会把整格打进日志，manual_numbers 只用 update_json（只打字数）。"""
        rows = {}

        class SettingsTable:
            def search(self, names, **kwargs):
                return [{"record_id": rid, "fields": {panel_settings.COL_KEY: key,
                                                      panel_settings.COL_VALUE: value}}
                        for key, (rid, value) in rows.items()]

            def batch_create(self, records, **kwargs):
                fields = records[0]["fields"]
                rows[fields[panel_settings.COL_KEY]] = (f"rec{len(rows) + 1}", fields[panel_settings.COL_VALUE])
                return [f"rec{len(rows)}"]

            def batch_update(self, records):
                fields = records[0]["fields"]
                rows[fields[panel_settings.COL_KEY]] = (records[0]["record_id"], fields[panel_settings.COL_VALUE])

        registry = mock.Mock()
        registry.list_tables.return_value = [{"name": panel_settings.TABLE_NAME, "table_id": "tblSET"}]
        logs = []
        store = panel_settings.SettingsStore(registry, lambda *_: SettingsTable(), "bascnREGDEMO",
                                             log=logs.append)
        mn._PENDING.clear()
        self.addCleanup(mn._PENDING.clear)
        result = mn.create(FakeWorkspace(), store, PLAN, log=logs.append)
        self.assertEqual(result["state"], "created")
        self.assertEqual(json.loads(rows[mn.KEY][1])["app_token"], "bascnDEMO1")
        store_lines = [line for line in logs if "面板设置" in line]
        self.assertEqual(len(store_lines), 3)
        for line in logs:
            self.assertNotIn("bascnDEMO1", line)
            self.assertNotIn("https://", line)

    def test_view_survives_a_spawn_that_raises(self):
        def broken(_work):
            raise RuntimeError("can't start new thread")

        feed = mn.Feed(lambda: self.store, lambda: self.workspace, clock=self.clock,
                       spawn=broken, log=self.logs.append)
        self.assertEqual(feed.view().state, "loading")
        self.assertEqual(feed.view().state, "loading")


class TestFeedReadsSettingsOneKeyAtATime(unittest.TestCase):
    """读「面板设置」只带筛选条件读那两格，不把整张设置表拉回来。「项目要事」位置那一格（2026-12-11 加）
    只在第一趟多读一次：读到「没有」就记着，之后每一趟还是那两格。"""

    def test_only_filtered_reads(self):
        searches = []

        class SettingsTable:
            def search(self, names, **kwargs):
                searches.append(kwargs)
                key = kwargs.get("filter_spec", {}).get("conditions", [{}])[0].get("value", [""])[0]
                values = {mn.KEY: json.dumps(LOC), board.KEY: json.dumps({})}
                if key not in values:
                    return []
                return [{"record_id": "rec1", "fields": {panel_settings.COL_KEY: key,
                                                         panel_settings.COL_VALUE: values[key]}}]

        registry = mock.Mock()
        registry.list_tables.return_value = [{"name": panel_settings.TABLE_NAME, "table_id": "tblSET"}]
        store = panel_settings.SettingsStore(registry, lambda *_: SettingsTable(), "bascnREGDEMO",
                                             log=quiet)
        workspace = FakeWorkspace()
        workspace.tables["bascnDEMO1"] = [{"name": "搜索指数", "table_id": "tblIDX1"}]
        jobs = []
        clock = Clock()
        feed = mn.Feed(lambda: store, lambda: workspace, clock=clock, spawn=jobs.append, log=quiet)
        feed.view()
        jobs.pop()()
        self.assertEqual(feed.view().state, "ready")
        self.assertEqual(feed.notes_view().state, "missing")
        self.assertEqual(len(searches), 3, "搜索指数两格 + 项目要事那一格")
        self.assertTrue(all("filter_spec" in kwargs for kwargs in searches))
        self.assertIsNone(store._rows, "没走整张表的缓存读")
        clock.now += mn.FEED_TTL + 1
        feed.view()
        jobs.pop()()
        self.assertEqual(len(searches), 5, "之后每一趟还是那两格：项目要事没建，一个请求都不多发")


if __name__ == "__main__":
    unittest.main()
