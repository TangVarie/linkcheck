"""面板上的「老帖继续查」（需求方 2026-12-07 提的）：POST /api/keep、名单那一栏、待办上的标记。

起一个真的面板服务（和 test_panel.TestQueueRoute 同一套），名单存在内存里（MemoryStore，
和 test_panel_workflow 同一个样子）。全是编的数据：作品 ID 是 'a'*24 这种，表是 tblA。
"""

import copy
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import timedelta
from unittest import mock

from xhsearch import keep, panel, panel_view, summary
from xhsearch.config import Settings

from tests.test_panel import GOOD_PASSWORD, NOW, FakeTable, healthy_meta

DAY_MS = 86_400_000
NOW_MS = int(NOW.timestamp() * 1000)


def link(char):
    return "https://www.xiaohongshu.com/explore/" + char * 24


def rec(record_id, char, *, days=40, checked_hours=80, monitoring=None, **cells):
    f = Settings().fields
    fields = {f.link: link(char), f.publish_time: NOW_MS - days * DAY_MS,
              f.last_updated: NOW_MS - checked_hours * 3_600_000}
    if monitoring is not None:
        fields[f.monitoring] = monitoring
    fields.update(cells)
    return {"record_id": record_id, "fields": fields}


class MemoryStore:
    """「面板设置」那一格。和真的 SettingsStore 一样，读-改-写整段在一把锁里。"""

    def __init__(self):
        self.value = {}
        self.writes = 0
        self._lock = threading.Lock()

    def update_json(self, key, change, default):
        with self._lock:
            current = copy.deepcopy(self.value) if self.value else default
            time.sleep(0.01)                 # 把「两个人同时点」的窗口撑大一点
            self.value = change(current)
            self.writes += 1
            return copy.deepcopy(self.value)


class BusinessTable(FakeTable):
    """业务表：面板在这条路上一个格子都不能写。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.writes = []

    def batch_update(self, *args, **kwargs):
        self.writes.append("batch_update")

    def create_field(self, *args, **kwargs):
        self.writes.append("create_field")


class KeepServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        quiet = mock.patch.object(panel.PanelHandler, "log_message",
                                  lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)
        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32,
                                       port=0, cache_seconds=999,
                                       registry_target="bascnREG:tblREG")
        cls.config.app_id, cls.config.app_secret = "cli_x", "s"
        cls.store = MemoryStore()
        cls.projects = panel.Projects(cls.config, Settings(), log=lambda *a: None)
        cls.projects._settings_store = cls.store
        cls.table_a = BusinessTable(healthy_meta(), [
            rec("recA", "a"),
            rec("recW", "b", days=10, checked_hours=1),
            rec("recU", "e", monitoring=False),
        ], app_token="bascnA", table_id="tblA")
        cls.table_b = BusinessTable(healthy_meta(), [rec("recB", "a")],
                                    app_token="bascnB", table_id="tblB")

        def produce():
            # 和 cli 的 produce 一样：每次取数现读一遍那一格。
            return panel.collect([("项目甲", cls.table_a), ("项目乙", cls.table_b)],
                                 Settings(), {"tikhub": "k"}, now=NOW,
                                 kept=keep.parse_value(cls.store.value))

        cls.cache = panel.Cache(produce, ttl=999)
        cls.cache.refresh()
        cls.clock = [1_800_000_000.0]
        cls.keeping = panel.Keeping(cls.projects, log=lambda *a: None,
                                    wall=lambda: cls.clock[0])
        cls.server = panel.build_server(cls.config, cls.cache, projects=cls.projects,
                                        keeping=cls.keeping, host="127.0.0.1")
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.cache.stop()

    def setUp(self):
        self.store.value = {}
        self.store.writes = 0
        self.cache.refresh()

    def _call(self, payload, headers=None, path="/api/keep"):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        req = urllib.request.Request(f"http://localhost:{self.port}{path}", data=data,
                                     headers=headers or {}, method="POST")
        try:
            resp = urllib.request.urlopen(req, timeout=5)
            return resp.status, json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode() or "{}")

    def _auth(self):
        class _NR(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(_NR)
        req = urllib.request.Request(f"http://localhost:{self.port}/login",
                                     data=b"password=" + GOOD_PASSWORD.encode())
        try:
            cookie = opener.open(req, timeout=5).headers.get("Set-Cookie")
        except urllib.error.HTTPError as exc:
            cookie = exc.headers.get("Set-Cookie")
        token = cookie.split("=", 1)[1].split(";")[0]
        return {"Cookie": f"{panel.COOKIE_NAME}={token}",
                panel.CSRF_HEADER: panel.csrf_token(self.config, token)}

    def _post(self, payload):
        return self._call(payload, self._auth())


class TestGuards(KeepServerTest):
    def test_login_and_csrf_come_first(self):
        self.assertEqual(self._call({"link": link("a")})[0], 401)
        cookie = {"Cookie": self._auth()["Cookie"]}
        self.assertEqual(self._call({"link": link("a")}, cookie)[0], 403)
        self.assertEqual(self.store.writes, 0)

    def test_no_registry_means_no_list(self):
        saved = self.config.registry_target
        self.config.registry_target = ""
        try:
            code, body = self._post({"link": link("a")})
        finally:
            self.config.registry_target = saved
        self.assertEqual(code, 400)
        self.assertIn("FEISHU_REGISTRY", body["error"])

    def test_not_ready_yet(self):
        with mock.patch.object(self.cache, "view", return_value=(None, "", 0.0)):
            code, body = self._post({"link": link("a")})
        self.assertEqual((code, body["error"]), (409, "监控数据还未就绪"))


class TestAdd(KeepServerTest):
    def test_preview_writes_nothing(self):
        code, body = self._post({"link": link("a"), "preview": True})
        self.assertEqual(code, 200)
        self.assertEqual(sorted(m["project"] for m in body["matches"]), ["项目乙", "项目甲"])
        self.assertTrue(all(m["past_line"] for m in body["matches"]))
        self.assertIn("每 72 小时", body["confirm"])
        self.assertEqual(self.store.writes, 0)

    def test_add_by_link_then_again(self):
        code, body = self._post({"link": link("a")})
        self.assertEqual(code, 200)
        self.assertTrue(body["added"])
        self.assertEqual((body["total"], body["max"]), (1, keep.MAX_POSTS))
        self.assertEqual(self.store.value, {"xhs:" + "a" * 24: {"at": 1_800_000_000_000,
                                                                 "aka": []}})
        self.clock[0] += 3600
        code, body = self._post({"link": "看看这篇 " + link("a")})
        self.assertEqual(code, 200)
        self.assertTrue(body["already"])
        self.assertEqual(body["at_ms"], 1_800_000_000_000)
        self.assertEqual(len(self.store.value), 1)

    def test_a_short_link_row_is_stored_with_its_other_key(self):
        """表里那一格是短链、巡检已经展开过（「作品ID」记着）：名单按作品 ID 记，短链的摘要
        进 aka。删了重新登记成只有那条短链、还没展开的一行，名单照样认得它。"""
        from xhsearch import rows, runner
        f = Settings().fields
        short = "http://xhslink.com/a/KeEpF1"
        row = rec("recS", "f", **{f.link: short,
                                  f.resolved_id: rows.format_resolved_id("f" * 24, short)})
        self.table_b._records.append(row)
        try:
            self.cache.refresh()
            code, body = self._post({"link": short})
        finally:
            self.table_b._records.remove(row)
        self.assertEqual(code, 200, body)
        url_key = next(k for k in rows.post_aliases(rows.Row(record_id="", link_cell=short))
                       if ":url:" in k)
        self.assertEqual(list(self.store.value), ["xhs:" + "f" * 24])
        self.assertEqual(self.store.value["xhs:" + "f" * 24]["aka"], [url_key])
        again = runner.row_from_record({"record_id": "recNew", "fields": {f.link: short}},
                                       Settings())
        rows.mark_kept(again, keep.parse_value(self.store.value))
        self.assertTrue(again.keep_watching)

    def test_add_by_row_from_the_snapshot(self):
        code, body = self._post({"table_id": "tblA", "record_id": "recW"})
        self.assertEqual(code, 200)
        self.assertIn("xhs:" + "b" * 24, self.store.value)

    def test_bad_input_is_refused(self):
        for payload in ({"table_id": "tbl/A", "record_id": "recA"},
                        {"table_id": "tblA"},
                        {"link": "x" * 2001},
                        {"link": "随便一段字"},
                        {"link": ""},
                        b"not json"):
            code, _body = self._post(payload)
            self.assertEqual(code, 400, payload)
        self.assertEqual(self.store.writes, 0)

    def test_unknown_link_and_unticked_rows(self):
        code, body = self._post({"link": link("9")})
        self.assertEqual(code, 404)
        self.assertIn("短链请贴表里那一格原样的链接", body["error"])
        code, body = self._post({"link": link("e")})
        self.assertEqual(code, 409)
        self.assertIn("「项目甲」", body["error"])
        self.assertIn("没勾「是否巡查」", body["error"])
        self.assertEqual(self.store.writes, 0)

    def test_add_refreshes_the_cache_and_the_page_follows(self):
        with mock.patch.object(self.cache, "refresh", wraps=self.cache.refresh) as spy:
            self.assertEqual(self._post({"link": link("a")})[0], 200)
        spy.assert_called_once()
        overview, _, _ = self.cache.view()
        self.assertEqual([p.state for p in overview.keep], [summary.KEEP_ON])
        todo_rows = [r for p in overview.projects for r in p.kept]
        self.assertEqual(sorted(r.project for r in todo_rows), ["项目乙", "项目甲"])


class TestCap(KeepServerTest):
    def fill(self, count):
        self.store.value = {f"xhs:{i:024d}": {"at": i, "aka": []} for i in range(count)}

    def test_the_twenty_first_is_refused(self):
        self.fill(keep.MAX_POSTS)
        code, body = self._post({"link": link("a")})
        self.assertEqual(code, 409)
        self.assertIn("最多继续查 20 篇（现在 20 篇），先停掉不用再查的", body["error"])
        self.assertEqual(len(self.store.value), keep.MAX_POSTS)

    def test_two_clicks_at_nineteen_only_one_gets_in(self):
        self.fill(keep.MAX_POSTS - 1)
        results = []

        def click(key):
            try:
                self.keeping.add(key, [])
                results.append("ok")
            except keep.Full:
                results.append("full")
        threads = [threading.Thread(target=click, args=("xhs:" + c * 24,)) for c in "ab"]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results), ["full", "ok"])
        self.assertEqual(len(self.store.value), keep.MAX_POSTS)


class TestStop(KeepServerTest):
    def test_stop_removes_even_orphans_and_over_cap(self):
        self.store.value = {f"xhs:{i:024d}": {"at": i, "aka": []} for i in range(22)}
        self.store.value["xhs:" + "a" * 24] = {"at": 100, "aka": []}
        with mock.patch.object(self.cache, "refresh", wraps=self.cache.refresh) as spy:
            for key in ("xhs:" + "a" * 24, f"xhs:{21:024d}", f"xhs:{0:024d}"):
                code, body = self._post({"stop": key})
                self.assertEqual((code, body["stopped"]), (200, key))
        self.assertEqual(spy.call_count, 3)
        self.assertEqual(len(self.store.value), 20)
        self.assertEqual(body["total"], 20)

    def test_bad_key_is_refused(self):
        for key in ("row:recA", "", None, 5, "xhs:" + "a" * 65):
            self.assertEqual(self._post({"stop": key})[0], 400, key)
        self.assertEqual(self.store.writes, 0)


class TestNoBusinessWrites(KeepServerTest):
    def test_add_and_stop_never_touch_the_business_tables(self):
        self.assertEqual(self._post({"link": link("a")})[0], 200)
        self.assertEqual(self._post({"stop": "xhs:" + "a" * 24})[0], 200)
        self.assertEqual(self.table_a.writes + self.table_b.writes, [])
        self.assertEqual(panel.BUSINESS_WRITE_WHITELIST, ("排队刷新",))

    def test_collect_still_reads_each_table_once(self):
        self.store.value = {"xhs:" + "a" * 24: {"at": 1, "aka": []}}
        table = FakeTable(healthy_meta(), [rec("recA", "a")])
        with mock.patch.object(FakeTable, "search", side_effect=FakeTable.search,
                               autospec=True) as spy:
            overview = panel.collect([("A", table)], Settings(), {"tikhub": "k"}, now=NOW,
                                     kept=keep.parse_value(self.store.value))
        self.assertEqual(spy.call_count, 1)
        self.assertEqual(overview.projects[0].kept_rows, 1)

    def test_an_unreadable_list_shows_up_on_the_overview(self):
        overview = panel.collect([("A", FakeTable(healthy_meta(), [rec("recA", "a")]))],
                                 Settings(), {"tikhub": "k"}, now=NOW,
                                 kept=keep.unreadable("网络挂了"))
        self.assertEqual(overview.keep_error, "网络挂了")
        self.assertEqual(overview.keep, [])
        self.assertEqual(overview.projects[0].archived_rows, 1)


class TestWiring(KeepServerTest):
    """真正起面板的那两处接线：少了哪一处，测试都得红（以前全绿）。"""

    def test_the_page_carries_the_box(self):
        """GET / 走的是 handler 自己出页面那条路（keep_enabled 由它按 keeping 填）。"""
        cookie = {"Cookie": self._auth()["Cookie"]}
        req = urllib.request.Request(f"http://localhost:{self.port}/", headers=cookie)
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            page = resp.read().decode()
        self.assertIn("id=s-keep", page)
        self.assertIn("id=keepLink", page)
        self.assertNotIn("要先配 FEISHU_REGISTRY", page)

    def test_serve_hands_a_keeping_to_the_server(self):
        """serve() 得把 Keeping 交给 build_server，不然 /api/keep 一律「面板没接上」。"""
        server = mock.Mock()
        server.serve_forever.side_effect = KeyboardInterrupt
        cfg = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0)
        with mock.patch.object(panel, "Cache"), \
                mock.patch.object(panel, "build_server", return_value=server) as build, \
                mock.patch("builtins.print"):
            panel.serve(cfg, lambda: summary.Overview(projects=[]), Settings())
        keeping = build.call_args.kwargs.get("keeping")
        self.assertIsInstance(keeping, panel.Keeping)
        self.assertIs(keeping.projects, build.call_args.kwargs["projects"])


class TestJson(unittest.TestCase):
    def test_todo_and_project_json_carry_the_mark(self):
        settings = Settings()
        f = settings.fields
        book = keep.parse(json.dumps({"xhs:" + "a" * 24: {"at": 1, "aka": []}}))
        overview = panel.collect(
            [("A", FakeTable(healthy_meta(), [rec("recA", "a", **{
                f.negative_status: settings.negative_status.found})]))],
            settings, {"tikhub": "k"}, now=NOW, kept=book)
        project = overview.projects[0]
        self.assertEqual(panel._project_json(project)["kept_rows"], 1)
        todo = panel._todo_json(project.todos[0])
        self.assertTrue(todo["kept"])
        self.assertFalse(todo["archived"])


class TestView(unittest.TestCase):
    def overview(self, book, records=None, error=""):
        settings = Settings()
        f = settings.fields
        records = records or [
            rec("recA", "a", **{f.negative_status: settings.negative_status.found}),
            rec("recW", "b", days=10, checked_hours=1),
            rec("recG", "c", **{f.refresh_status: "已失效", f.consecutive_failures: 3}),
            {"record_id": "recS", "fields": {f.link: "http://xhslink.com/a/KeEp01"}},
            rec("recU", "e", monitoring=False),
        ]
        overview = panel.collect([("项目甲", FakeTable(healthy_meta(), records))],
                                 settings, {"tikhub": "k"}, now=NOW, kept=book)
        overview.keep_error = error
        return overview

    def book(self):
        from xhsearch import rows
        short = next(k for k in rows.post_aliases(rows.Row(
            record_id="", link_cell="http://xhslink.com/a/KeEp01")) if ":url:" in k)
        value = {"xhs:" + c * 24: {"at": NOW_MS - i * DAY_MS, "aka": []}
                 for i, c in enumerate("abcef")}
        value[short] = {"at": NOW_MS, "aka": []}
        value.update({f"xhs:{i:024d}": {"at": NOW_MS + i, "aka": []} for i in range(15)})
        return keep.parse(json.dumps(value))

    def test_scope_chip_for_a_kept_row(self):
        overview = self.overview(self.book())
        todo = next(t for t in overview.todos() if t.record_id == "recA")
        self.assertTrue(todo.kept)
        chip = panel_view._scope_chip(todo)
        self.assertIn("老帖·继续查", chip)
        self.assertIn("照这个项目最后一档自动查", chip)
        row = panel_view._todo_row(todo, 8.0, False, main=True, resolvable=True)
        self.assertNotIn("solo", row)
        self.assertIn("老帖·继续查", row)

    def test_the_script_draws_the_same_chip(self):
        script = panel_view._SCRIPT
        self.assertIn("var KEPT_CHIP", script)
        self.assertIn("老帖·继续查", script)
        self.assertEqual(script.count("(t.kept ? KEPT_CHIP : '')"), 2,
                         "rowHtml 和 upsertTodo 都要画")
        self.assertIn('fetch("/api/keep"', script)

    def test_the_section_lists_every_state(self):
        overview = self.overview(self.book())
        html = panel_view._keep_section(overview, 8.0, True)
        self.assertIn("<h2 id=s-keep>老帖继续查", html)
        self.assertIn("20/20", html)
        for text in ("在查 · 每 72 小时", "还没满 30 天 · 照常查，满了接着查",
                     "已失效 · 越查越慢（现在每 144 小时）",
                     "发布时间空着，算不出帖龄 · 不查", "没勾「是否巡查」· 不查（项目甲）",
                     "在管的表里找不到了 · 不查", "超出上限 · 不查"):
            self.assertIn(text, html)
        self.assertIn("data-keep-stop='xhs:" + "a" * 24 + "'", html)
        self.assertIn("有负面", html)
        self.assertIn("名单上 20 篇 / 上限 20 · 接下来 30 天约多花 ¥", html)
        self.assertIn("id=keepLink", html)
        self.assertNotIn("名单读不到", html)

    def test_empty_error_and_no_registry(self):
        empty = self.overview(keep.Book(), records=[rec("recA", "a")])
        html = panel_view._keep_section(empty, 8.0, True)
        self.assertIn("id=keepLink", html)
        self.assertIn("最后一档", html)
        self.assertNotIn("<table>", html)
        self.assertNotIn("名单上 0 篇", html)
        self.assertIn("名单是空的", html)
        self.assertIn("0/20", html)
        broken = self.overview(keep.unreadable("x"), records=[rec("recA", "a")], error="x")
        unknown = panel_view._keep_section(broken, 8.0, True)
        self.assertIn("名单读不到，这会儿页面按老帖显示；cron 读不到时满归档天数的帖子一篇都不多查", unknown)
        # 读不到 ≠ 空的：不说「名单是空的」，数也不写成 0/20。
        self.assertNotIn("名单是空的", unknown)
        self.assertNotIn("0/20", unknown)
        self.assertIn("?/20", unknown)
        self.assertIn("id=keepLink", unknown)
        self.assertEqual(panel_view._keep_count(broken), "?/20")
        off = panel_view._keep_section(empty, 8.0, False)
        self.assertIn("要先配 FEISHU_REGISTRY", off)
        self.assertNotIn("keepLink", off)

    def test_sidebar_and_page(self):
        overview = self.overview(self.book())
        cfg = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32)
        page = panel_view.overview_page(overview=overview, error="", fetched_at=0.0,
                                        config=cfg, keep_enabled=True)
        self.assertIn("href='#s-keep'", page)
        self.assertRegex(page, r"老帖继续查</span><span class=cnt>20/20</span>")
        self.assertLess(page.index("id=s-todo"), page.index("id=s-keep"))
        self.assertLess(page.index("id=s-keep"), page.index("id=s-proj"))


if __name__ == "__main__":
    unittest.main()
