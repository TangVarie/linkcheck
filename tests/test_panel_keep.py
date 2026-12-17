"""面板上的「老帖继续查」（需求方 2026-12-07 提的）：POST /api/keep、名单那一栏、待办上的标记。

起一个真的面板服务（和 test_panel.TestQueueRoute 同一套），名单存在内存里（MemoryStore，
和 test_panel_workflow 同一个样子）。全是编的数据：作品 ID 是 'a'*24 这种，表是 tblA。
"""

from tests import run_node_program
import copy
import json
import re
import shutil
import subprocess
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import timedelta
from unittest import mock

from xhsearch import keep, panel, panel_view, rows, summary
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
        self.assertIn("截图发 owner", body["error"])
        self.assertNotIn("技术", body["error"])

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

    def test_the_drawer_request_previews_then_adds_by_row(self):
        """详情抽屉里「继续查这一篇」发的就是这两次：先 preview（什么都不写），确认了再加。
        没勾巡查的行抽屉里不给按钮；真发过来也加不进去。"""
        code, body = self._post({"table_id": "tblA", "record_id": "recA", "preview": True})
        self.assertEqual(code, 200)
        self.assertIn("每 72 小时", body["confirm"])
        self.assertEqual(self.store.writes, 0)
        code, body = self._post({"table_id": "tblA", "record_id": "recA"})
        self.assertEqual((code, body.get("added")), (200, True))
        self.assertEqual(list(self.store.value), ["xhs:" + "a" * 24])
        writes = self.store.writes
        code, _ = self._post({"table_id": "tblA", "record_id": "recU", "preview": True})
        self.assertNotEqual(code, 200)
        self.assertEqual(self.store.writes, writes)

    def test_a_row_the_panel_cannot_name_gets_its_own_answer(self):
        """链接那一格空着、或者不是小红书 / 抖音的行：抽屉里不给「继续查这一篇」，真按行发过来
        也加不进去，回的是这一行的链接认不出，不是叫人去贴链接的那句。贴链接那条路的话不变。"""
        f = Settings().fields
        odd = [rec("recE", "d", **{f.link: ""}),
               rec("recX", "d", **{f.link: "https://example.com/p/1"})]
        self.table_a._records.extend(odd)
        try:
            self.cache.refresh()
            for record_id in ("recE", "recX"):
                for preview in (True, False):
                    code, body = self._post({"table_id": "tblA", "record_id": record_id,
                                             "preview": preview})
                    self.assertEqual((code, body.get("error")),
                                     (404, "这一行的链接认不出是小红书或抖音的哪一篇，加不了"))
            code, body = self._post({"table_id": "tblA", "record_id": "recNope"})
            self.assertEqual(code, 404)
            self.assertTrue(body["error"].startswith("面板在管的表里没有这条链接。"))
            code, body = self._post({"link": "https://example.com/p/1"})
            self.assertEqual((code, body["error"]), (400, "认不出是小红书或抖音的链接"))
            code, body = self._post({"link": link("d")})
            self.assertEqual(code, 404)
            self.assertTrue(body["error"].startswith("面板在管的表里没有这条链接。短链请贴"))
        finally:
            for row in odd:
                self.table_a._records.remove(row)
            self.cache.refresh()
        self.assertEqual(self.store.writes, 0)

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
        """GET /monitor（监控面板）走的是 handler 自己出页面那条路（keep_enabled 由它按 keeping 填）。"""
        cookie = {"Cookie": self._auth()["Cookie"]}
        req = urllib.request.Request(f"http://localhost:{self.port}/monitor", headers=cookie)
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            page = resp.read().decode()
        self.assertIn("id=s-keep", page)
        self.assertIn("id=keepLink", page)
        self.assertNotIn("要先配 FEISHU_REGISTRY", page)

    def _overview(self):
        req = urllib.request.Request(f"http://localhost:{self.port}/api/overview",
                                     headers={"Cookie": self._auth()["Cookie"]})
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode())

    def test_the_overview_says_whether_the_drawer_may_offer_the_buttons(self):
        """后台同步（/api/overview）带 keep_on：抽屉里那两个按钮跟着它，名单读不到时收起来。
        待办上带 kept / kept_key（「停止继续查」要）和 keep_ok（认得出是哪一篇，「继续查这一篇」要）。"""
        overview = self._overview
        settings = Settings()
        found = {settings.fields.negative_status: settings.negative_status.found}
        extra = [rec("recK", "c", **found),                                  # 有负面、在名单上
                 rec("recO", "d", **found),                                  # 有负面、不在名单上
                 rec("recE", "d", **{settings.fields.link: ""}, **found)]    # 有负面、链接空着
        self.table_a._records.extend(extra)
        self.store.value = {"xhs:" + "c" * 24: {"at": NOW_MS, "aka": []}}
        try:
            self.cache.refresh()
            body = overview()
        finally:
            for row in extra:
                self.table_a._records.remove(row)
            self.store.value = {}
            self.cache.refresh()
        self.assertIs(body["keep_on"], True)
        todos = {t["record_id"]: t for t in body["todos"] + body["archived_todos"]}
        self.assertEqual(sorted(todos), ["recE", "recK", "recO"])
        pick = lambda t: (t["kept"], t["archived"], t["kept_key"], t["keep_ok"])
        self.assertEqual(pick(todos["recK"]), (True, False, "xhs:" + "c" * 24, True))
        self.assertEqual(pick(todos["recO"]), (False, True, "", True))
        self.assertEqual(pick(todos["recE"]), (False, True, "", False))
        broken = mock.patch.object(keep, "parse_value",
                                   return_value=keep.unreadable("网络挂了"))
        with broken:
            self.cache.refresh()
            self.assertIs(overview()["keep_on"], False)
        self.cache.refresh()
        self.assertIs(overview()["keep_on"], True)

    def test_the_overview_says_off_without_the_registry(self):
        """没接注册表：handler 上没有 Keeping（keeping=None），或者有、但没配 FEISHU_REGISTRY
        （Keeping.enabled 是 False）。名单读得到也不给按钮，keep_on 是 False。"""
        bare = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0)
        unconfigured = panel.Keeping(panel.Projects(bare, Settings(), log=lambda *a: None),
                                     log=lambda *a: None)
        self.assertFalse(unconfigured.enabled)
        for keeping in (None, unconfigured):
            with mock.patch.object(self.server.deps, "keeping", keeping):
                self.assertIs(self._overview()["keep_on"], False, keeping)
        self.assertIs(self._overview()["keep_on"], True)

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


class TestLearnResolvedIds(unittest.TestCase):
    """Codex 的意见（PR #103）：短链加进名单时还没展开，名单上只有链接摘要；巡检后来把
    「作品ID」记进表。面板读完表要把这个 ID 并进名单，不然那一行换成完整链接、删了按 ID
    重新登记、别的表按 ID 登记的同一篇都对不上名单，悄悄就不查了。cron 不写名单；面板只写
    「面板设置」这一格，不写业务表、不发请求。全是编的数据。"""

    SHORT = "http://xhslink.com/a/LeArN2"
    NOTE = "f" * 24

    def setUp(self):
        from xhsearch import rows
        config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0,
                                   registry_target="bascnREG:tblREG")
        config.app_id, config.app_secret = "cli_x", "s"
        self.store = MemoryStore()
        projects = panel.Projects(config, Settings(), log=lambda *a: None)
        projects._settings_store = self.store
        self.lines = []
        self.keeping = panel.Keeping(projects, log=self.lines.append,
                                     wall=lambda: 1_800_000_000.0)
        self.url_key = next(k for k in rows.post_aliases(rows.Row(record_id="",
                                                                  link_cell=self.SHORT))
                            if ":url:" in k)
        # 加的时候那一行还没展开：名单上只有链接摘要。
        self.store.value = {self.url_key: {"at": 123, "aka": []}}
        f = Settings().fields
        self.table = BusinessTable(healthy_meta(), [rec("recS", "0", **{
            f.link: self.SHORT,
            f.resolved_id: rows.format_resolved_id(self.NOTE, self.SHORT)})],
            app_token="bascnA", table_id="tblA")

    def collect(self, *tables):
        return panel.collect(list(tables) or [("项目甲", self.table)], Settings(),
                             {"tikhub": "k"}, now=NOW, kept=keep.parse_value(self.store.value))

    def test_the_resolved_id_is_merged_into_the_entry(self):
        self.assertEqual(self.keeping.reconcile(self.collect()), 1)
        self.assertEqual(self.store.value,
                         {self.url_key: {"at": 123, "aka": ["xhs:" + self.NOTE]}},
                         "键和「哪天点的」都不变，只多一个认法")
        self.assertEqual(self.store.writes, 1)
        self.assertEqual(self.table.writes, [], "业务表一格都不写")
        self.assertEqual(len(self.lines), 1)
        self.assertIn("1 篇", self.lines[0])
        self.assertNotIn(self.NOTE, self.lines[0], "作品 ID 不进日志")

    def test_afterwards_the_full_link_and_the_id_still_match(self):
        from xhsearch import rows, runner
        full = BusinessTable(healthy_meta(), [rec("recS", "f")],       # 换成了完整链接
                             app_token="bascnA", table_id="tblA")
        copy_b = BusinessTable(healthy_meta(), [rec("recB", "f")],     # 别的表按 ID 登记的同一篇
                               app_token="bascnB", table_id="tblB")
        before = self.collect(("项目甲", full), ("项目乙", copy_b))
        self.assertEqual([p.state for p in before.keep], [summary.KEEP_MISSING],
                         "没并之前：换了链接就对不上（Codex 说的那个洞）")

        self.keeping.reconcile(self.collect())
        after = self.collect(("项目甲", full), ("项目乙", copy_b))
        [post] = after.keep
        self.assertEqual(post.key, self.url_key)
        self.assertEqual(post.state, summary.KEEP_ON)
        self.assertEqual(sorted(r.record_id for r in post.rows), ["recB", "recS"])
        bare = runner.row_from_record({"record_id": "recN",
                                       "fields": {Settings().fields.link: self.NOTE}}, Settings())
        rows.mark_kept(bare, keep.parse_value(self.store.value))
        self.assertTrue(bare.keep_watching, "删了按作品 ID 重新登记也认得")
        unresolved = runner.row_from_record({"record_id": "recU",
                                             "fields": {Settings().fields.link: self.SHORT}},
                                            Settings())
        rows.mark_kept(unresolved, keep.parse_value(self.store.value))
        self.assertTrue(unresolved.keep_watching, "原来那条短链照样认得")

    def test_no_write_when_nothing_is_missing(self):
        self.keeping.reconcile(self.collect())
        self.assertEqual(self.store.writes, 1)
        self.assertEqual(self.keeping.reconcile(self.collect()), 0, "已经并过：幂等")
        unresolved = BusinessTable(healthy_meta(), [rec("recU", "0", **{
            Settings().fields.link: self.SHORT})], app_token="bascnA", table_id="tblA")
        self.store.value = {self.url_key: {"at": 123, "aka": []}}
        self.assertEqual(self.keeping.reconcile(self.collect(("项目甲", unresolved))), 0,
                         "还没展开")
        self.store.value = {"xhs:" + self.NOTE: {"at": 123, "aka": [self.url_key]}}
        self.assertEqual(self.keeping.reconcile(self.collect()), 0, "名单本来就按作品 ID 记")
        self.store.value = {}
        self.assertEqual(self.keeping.reconcile(self.collect()), 0, "空名单")
        self.assertEqual(self.store.writes, 1)

    def test_stopped_meanwhile_writes_nothing(self):
        overview = self.collect()
        self.store.value = {}                       # 取数之后、写之前有人点了「停止」
        self.assertEqual(self.keeping.reconcile(overview), 0)
        self.assertEqual((self.store.value, self.store.writes), ({}, 0), "不会把它加回来")

    def test_no_registry_writes_nothing(self):
        overview = self.collect()
        self.keeping.projects.config.registry_target = ""
        self.assertEqual(self.keeping.reconcile(overview), 0)
        self.assertEqual(self.store.writes, 0)

    def test_a_write_failure_never_breaks_the_refresh(self):
        overview = self.collect()

        def broken(key, change, default):
            raise RuntimeError("飞书挂了")
        self.store.update_json = broken
        res = mock.Mock(spec=panel.Resolutions)
        res.enabled = True
        res.reconcile.side_effect = RuntimeError("也挂了")
        lines = []
        run = panel.reconciling(lambda: overview, res, log=lines.append, keeping=self.keeping)
        self.assertIs(run(), overview)
        self.assertEqual(len(lines), 2, "各记一句，谁也不拦谁")
        self.assertIn("「老帖继续查」名单记作品 ID 失败", lines[1])
        self.assertIn("下一轮再试", lines[1])
        self.assertEqual(self.store.value, {self.url_key: {"at": 123, "aka": []}})

    def test_a_foreign_id_is_never_merged(self):
        other = "xhs:" + "b" * 24
        self.store.value = {self.url_key: {"at": 123, "aka": [other]}}
        self.assertEqual(self.keeping.reconcile(self.collect()), 0)
        self.assertEqual(self.store.writes, 0)
        # 取数时名单上还没有作品 ID，写之前别人把另一个 ID 并进去了：锁里核一遍，也不并。
        self.store.value = {self.url_key: {"at": 123, "aka": []}}
        overview = self.collect()
        self.store.value = {self.url_key: {"at": 123, "aka": [other]}}
        self.assertEqual(self.keeping.reconcile(overview), 0)
        self.assertEqual(self.store.value, {self.url_key: {"at": 123, "aka": [other]}})
        self.assertEqual(self.store.writes, 0)

    def test_serve_reconciles_after_every_collect(self):
        """serve() 交给 Cache 的取数函数，读完表要走一遍 Keeping.reconcile（交给 build_server
        的同一个 Keeping）。"""
        server = mock.Mock()
        server.serve_forever.side_effect = KeyboardInterrupt
        cfg = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0)
        overview = summary.Overview(projects=[])
        with mock.patch.object(panel, "Cache") as cache, \
                mock.patch.object(panel, "build_server", return_value=server) as build, \
                mock.patch.object(panel.Keeping, "enabled", new_callable=mock.PropertyMock,
                                  return_value=True), \
                mock.patch.object(panel.Keeping, "reconcile", autospec=True,
                                  return_value=0) as reconcile, \
                mock.patch("builtins.print"):
            panel.serve(cfg, lambda: overview, Settings())
            produce = cache.call_args.args[0]
            self.assertIs(produce(), overview)
        reconcile.assert_called_once_with(build.call_args.kwargs["keeping"], overview)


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
        self.assertEqual(todo["kept_key"], "xhs:" + "a" * 24)
        self.assertIs(todo["keep_ok"], True)
        plain = panel.collect(
            [("A", FakeTable(healthy_meta(), [rec("recA", "a", **{
                f.negative_status: settings.negative_status.found})]))],
            settings, {"tikhub": "k"}, now=NOW, kept=keep.Book())
        old = panel._todo_json(plain.projects[0].todos[0])
        self.assertEqual((old["archived"], old["kept_key"]), (True, ""))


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
        self.assertIn("名单读不到，这会儿页面按老帖显示；机器读不到时，满归档天数的帖子也一篇都不多查", unknown)
        # 读不到 ≠ 空的：不说「名单是空的」，数也不写成 0/20。
        self.assertNotIn("名单是空的", unknown)
        self.assertNotIn("0/20", unknown)
        self.assertIn("?/20", unknown)
        self.assertIn("id=keepLink", unknown)
        self.assertEqual(panel_view._keep_count(broken), "?/20")
        off = panel_view._keep_section(empty, 8.0, False)
        self.assertIn("名单还没地方存：要先有一张存面板设置的飞书表。截图发 owner。", off)
        self.assertNotIn("FEISHU_REGISTRY", off)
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


KEY_A, KEY_C = "xhs:" + "a" * 24, "xhs:" + "c" * 24
# 贴短链加进名单的那一篇：名单上记的是链接摘要（加的时候还没展开），这一行后来「作品ID」记上了，
# 帖子键成了 'xhs:' + 'f'*24。「停止继续查」要发名单上那个键，不是这一行自己的帖子键。
SHORT = "http://xhslink.com/a/DrAwEr"
KEY_S = next(k for k in rows.post_aliases(rows.Row(record_id="", link_cell=SHORT)) if ":url:" in k)


def drawer_overview(book, *, error=""):
    """详情抽屉那几处用的一张表：每种行各一行（全是编的）。"""
    settings = Settings()
    f = settings.fields
    found = {f.negative_status: settings.negative_status.found}
    records = [
        rec("recA", "a", **found),                                      # 名单上、过了线
        rec("recO", "b", **found),                                      # 老帖、不在名单上
        rec("recU", "e", monitoring=False, checked_hours=1, **found),   # 没勾巡查、刚查过
        rec("recY", "c", days=10, checked_hours=1, **found),            # 名单上、还没满 30 天
        rec("recE", "d", **{f.link: ""}, **found),                      # 老帖、链接那一格空着
        rec("recX", "d", **{f.link: "https://example.com/p/1"}, **found),  # 老帖、不是小红书 / 抖音
        rec("recS", "f", **{f.link: SHORT, f.resolved_id: rows.format_resolved_id("f" * 24, SHORT)},
            **found),                                                   # 名单上（短链摘要）、过了线
    ]
    overview = panel.collect([("项目甲", FakeTable(healthy_meta(), records))],
                             settings, {"tikhub": "k"}, now=NOW, kept=book)
    overview.keep_error = error
    return overview


def drawer_book():
    return keep.parse(json.dumps({KEY_A: {"at": NOW_MS, "aka": []},
                                  KEY_C: {"at": NOW_MS, "aka": []},
                                  KEY_S: {"at": NOW_MS, "aka": []}}))


def drawer_todo(overview, record_id):
    project = overview.projects[0]
    return next(t for t in (*project.todos, *project.adhoc_todos) if t.record_id == record_id)


# 每种行在抽屉里该带的标记（data-old / data-keep-ok / data-keep-key）和该给的按钮。
DRAWER_ROWS = {
    "recA": ({"keep-ok": "1", "keep-key": KEY_A}, "停止继续查"),
    "recO": ({"old": "1", "keep-ok": "1"}, "继续查这一篇"),
    "recU": ({"keep-ok": "1"}, ""),
    "recY": ({"keep-ok": "1"}, ""),         # 还没满 30 天：抽屉里不给「停止继续查」
    "recE": ({"old": "1"}, ""),             # 认不出是哪一篇：不给「继续查这一篇」
    "recX": ({"old": "1"}, ""),
    "recS": ({"keep-ok": "1", "keep-key": KEY_S}, "停止继续查"),   # 名单上的键，不是帖子键
}


def keep_marks(html):
    """一行 <tr> 上「老帖继续查」看的那几个属性（服务端出的和脚本拼的引号不一样，都认）。"""
    head = html[:html.index(">")]
    return {m.group(1): next(v for v in m.groups()[1:] if v is not None)
            for m in re.finditer(r"data-(old|keep-ok|keep-key)=(?:'([^']*)'|\"([^\"]*)\"|([^\s>]*))",
                                 head)}


class TestFollowUps(unittest.TestCase):
    """老帖继续查的几处小跟进：详情抽屉里的两个按钮、老帖折叠区的提示、项目卡上的行数。"""

    def page(self, overview, keep_enabled=True):
        cfg = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32)
        return panel_view.overview_page(overview=overview, error="", fetched_at=0.0,
                                        config=cfg, resolvable=True, keep_enabled=keep_enabled)

    # —— 抽屉：哪一行带什么 ——

    def test_rows_carry_what_the_drawer_needs(self):
        overview = drawer_overview(drawer_book())
        kept, old, adhoc, young, empty, other = (
            drawer_todo(overview, r) for r in ("recA", "recO", "recU", "recY", "recE", "recX"))
        self.assertEqual((kept.kept, kept.archived, kept.kept_key), (True, False, KEY_A))
        self.assertEqual((old.archived, old.kept_key), (True, ""))
        self.assertEqual((adhoc.adhoc, adhoc.archived, adhoc.kept_key), (True, False, ""))
        self.assertEqual((young.kept, young.archived, young.kept_key), (False, False, KEY_C))
        self.assertEqual((empty.archived, empty.post_key), (True, "row:recE"))
        self.assertTrue(other.archived and other.post_key.startswith("None:url:"))
        self.assertEqual([t.keepable for t in (kept, old, adhoc, young, empty, other)],
                         [True, True, True, True, False, False])
        short = drawer_todo(overview, "recS")
        self.assertEqual((short.kept, short.archived, short.keepable), (True, False, True))
        self.assertEqual((short.kept_key, short.post_key), (KEY_S, "xhs:" + "f" * 24))
        for record_id, (marks, _) in DRAWER_ROWS.items():
            todo = drawer_todo(overview, record_id)
            html = panel_view._todo_row(todo, 8.0, False, main=not todo.archived, resolvable=True)
            self.assertEqual(keep_marks(html), marks, record_id)

    def test_the_drawer_is_on_only_when_the_list_is_usable(self):
        overview = drawer_overview(drawer_book())
        self.assertTrue(panel_view.keep_usable(overview, True))
        self.assertFalse(panel_view.keep_usable(overview, False))
        self.assertFalse(panel_view.keep_usable(None, True))
        on = "id=rowDrawer data-keep=on"
        self.assertIn(on, self.page(overview))
        self.assertNotIn(on, self.page(overview, keep_enabled=False))
        broken = drawer_overview(keep.unreadable("x"), error="x")
        self.assertFalse(panel_view.keep_usable(broken, True))
        self.assertNotIn(on, self.page(broken))
        self.assertEqual(panel_view._drawer(False), panel_view._DRAWER)

    def test_the_script_draws_the_rows_the_same_way(self):
        """没有 Node 时的兜底（有 Node 的话 TestDrawerButtonsInTheScript 真跑这几段）。"""
        script = panel_view._SCRIPT
        self.assertIn("(t.keep_ok ? ' data-keep-ok=\"1\"' : '')", script)
        self.assertIn("(t.kept && t.kept_key ? ' data-keep-key=\"' + attr(t.kept_key)", script)
        self.assertIn("if (t.keep_ok) tr.dataset.keepOk = \"1\"; else delete tr.dataset.keepOk;", script)
        self.assertIn("if (t.kept && t.kept_key) tr.dataset.keepKey = t.kept_key; "
                      "else delete tr.dataset.keepKey;", script)
        self.assertIn("if (t.archived) tr.dataset.old = \"1\"; else delete tr.dataset.old;", script)
        self.assertIn("if (tr.dataset.old && tr.dataset.keepOk) return", script)
        self.assertIn("keepButton(tr));", script)
        self.assertIn('if (j.keep_on) drawer.dataset.keep = "on"; else delete drawer.dataset.keep;',
                      script)
        self.assertIn('document.querySelectorAll(".keep-hint").forEach(function(p){ '
                      'p.hidden = !j.keep_on; });', script)

    # —— 老帖折叠区的提示 ——

    HINT = ("还在进负面、要接着盯的，可以放进<a href='#s-keep'>「老帖继续查」</a>："
            "点开那一行的「详情」，再点「继续查这一篇」；或者把链接贴到那一栏。")

    def test_the_fold_points_to_the_list_and_follows_whether_it_is_usable(self):
        overview = drawer_overview(drawer_book())
        folded = overview.archived_todos()
        self.assertEqual(sorted(t.record_id for t in folded), ["recE", "recO", "recX"])
        fold = lambda keep=None: panel_view._fold(folded, 8.0, False, resolvable=True, keep=keep)
        self.assertIn("<p class='fold-why keep-hint'>" + self.HINT + "</p>", fold(True))
        self.assertIn("<p class='fold-why keep-hint' hidden>" + self.HINT + "</p>", fold(False))
        self.assertNotIn("keep-hint", fold())
        self.assertNotIn("继续查这一篇", fold())
        # 整页：名单读得到 → 摆出来；读不到 → 画了但藏着（后台同步按 keep_on 打开）；没接注册表 → 不画。
        self.assertIn("<p class='fold-why keep-hint'>" + self.HINT, self.page(overview))
        broken = self.page(drawer_overview(keep.unreadable("x"), error="x"))
        self.assertIn("<p class='fold-why keep-hint' hidden>" + self.HINT, broken)
        self.assertNotIn("<p class='fold-why keep-hint'>", broken)
        self.assertNotIn("fold-why keep-hint", self.page(overview, keep_enabled=False))

    # —— 项目卡 ——

    def test_the_project_card_counts_the_kept_rows(self):
        project = drawer_overview(drawer_book()).projects[0]
        self.assertEqual((project.archived_rows, project.kept_rows), (3, 2))
        card = panel_view._project_card(project, 8.0)
        self.assertIn("其中老帖 3 行（不再自动查），另有老帖 2 行在继续查</span>", card)
        plain = drawer_overview(keep.Book()).projects[0]
        self.assertEqual((plain.archived_rows, plain.kept_rows), (5, 0))
        card = panel_view._project_card(plain, 8.0)
        self.assertIn("其中老帖 5 行（不再自动查）</span>", card)
        self.assertNotIn("继续查", card)


def run_node(program):
    result = run_node_program(program)
    return json.loads(result.stdout)


def script_function(name):
    """_SCRIPT 里的一个顶层函数（两格缩进的 `function name(` 到它的 `  }`）。"""
    script = panel_view._SCRIPT
    start = script.index(f"  function {name}(")
    return script[start:script.index("\n  }\n", start) + 4]


def script_slice(start_marker, end_marker):
    """_SCRIPT 里从 start_marker 那一行起、到 end_marker 之前的一段（原样拿来跑）。"""
    script = panel_view._SCRIPT
    start = script.index(start_marker)
    return script[start:script.index(end_marker, start)]


@unittest.skipUnless(shutil.which("node"), "浏览器脚本行为检查需要 Node")
class TestDrawerButtonsInTheScript(unittest.TestCase):
    """执行抽屉里那两个按钮的实际脚本：画哪个（keepButton），点了发什么、说什么
    （「老帖继续查」那一段，和贴链接那条路同一套 postKeep / 确认的话）。"""

    def button(self, *, keep="on", **dataset):
        program = """
var drawer = {dataset: DRAWER};
function attr(v){ return String(v).replace(/"/g, "&quot;"); }
FUNCTION
process.stdout.write(JSON.stringify(keepButton({dataset: ROW})));
""".replace("DRAWER", json.dumps({"keep": keep} if keep else {})).replace(
            "ROW", json.dumps(dataset)).replace("FUNCTION", script_function("keepButton"))
        return run_node(program)

    def test_which_button(self):
        old = {"old": "1", "keepOk": "1", "tbl": "tblA", "rec": "recO"}
        add = self.button(**old)
        self.assertIn(">继续查这一篇</button>", add)
        self.assertIn('data-keep-add="1" data-tbl="tblA" data-rec="recO"', add)
        stop = self.button(keepKey=KEY_A, keepOk="1", tbl="tblA", rec="recA")
        self.assertIn('data-keep-stop="' + KEY_A + '">停止继续查</button>', stop)
        self.assertEqual(self.button(old="1", tbl="tblA", rec="recE"), "",
                         "认不出是哪一篇的老帖（没有 data-keep-ok）不给「继续查这一篇」")
        self.assertEqual(self.button(keepOk="1", tbl="tblA", rec="recU"), "",
                         "没勾巡查 / 还没满 30 天的行（没有 data-old）什么都不给")
        self.assertEqual(self.button(tbl="tblA", rec="recN"), "")
        for keep_state in ("", "off"):          # 没接注册表 / 名单读不到：抽屉上没有 data-keep=on
            self.assertEqual(self.button(keep=keep_state, **old), "")
            self.assertEqual(self.button(keep=keep_state, keepKey=KEY_A), "")

    def test_server_rows_and_script_rows_get_the_same_buttons(self):
        """同一行，服务端出的（_todo_row）和后台同步时脚本拼的（rowHtml，吃 /api/overview 的
        _todo_json）带一样的标记；抽屉照这些标记给按钮：只有过了线在名单上的给「停止继续查」，
        只有认得出是哪一篇的老帖给「继续查这一篇」。"""
        overview = drawer_overview(drawer_book())
        todos = {r: drawer_todo(overview, r) for r in DRAWER_ROWS}
        program = """
function attr(v){ return String(v).replace(/&/g, "&amp;").replace(/"/g, "&quot;"); }
function esc(v){ return String(v); }
function safeUrl(v){ return v || ""; }
function findText(t){ return ""; }
function reasonChip(r){ return r; }
function outageFor(t){ return null; }
function reasonChips(t){ return (t.reasons || []).map(reasonChip).join(""); }
function flowMeta(t){ return ""; }
function chinaTime(){ return ""; }
var workbench = null, KEPT_CHIP = "", HANDOFF_CHIP = "", drawer = {dataset: {keep: "on"}};
ROWHTML
KEEPBUTTON
var todos = TODOS, out = {};
Object.keys(todos).forEach(function(id){
  var html = rowHtml(todos[id], !todos[id].archived), dataset = {};
  html.slice(0, html.indexOf(">")).replace(/data-([a-z-]+)="([^"]*)"/g, function(_, k, v){
    dataset[k.replace(/-([a-z])/g, function(_, c){ return c.toUpperCase(); })] = v; });
  out[id] = {html: html, button: keepButton({dataset: dataset})};
});
process.stdout.write(JSON.stringify(out));
""".replace("ROWHTML", script_function("rowHtml")).replace(
            "KEEPBUTTON", script_function("keepButton")).replace(
            "TODOS", json.dumps({r: panel._todo_json(t) for r, t in todos.items()},
                                ensure_ascii=False))
        out = run_node(program)
        for record_id, (marks, label) in DRAWER_ROWS.items():
            todo = todos[record_id]
            server = panel_view._todo_row(todo, 8.0, False, main=not todo.archived, resolvable=True)
            self.assertEqual(keep_marks(out[record_id]["html"]), marks, record_id)
            self.assertEqual(keep_marks(server), marks, record_id)
            # 「详情」按钮两边都指着抽屉、初值都是收着（D-234）
            for html in (out[record_id]["html"], server):
                self.assertRegex(html, "class=[\"']link detail[\"'] aria-controls=[\"']?rowDrawer[\"']? "
                                       "aria-expanded=[\"']?false", record_id)
            button = out[record_id]["button"]
            if label:
                self.assertIn(">" + label + "</button>", button, record_id)
            else:
                self.assertEqual(button, "", record_id)

    def test_a_synced_row_follows_the_payload(self):
        """后台同步改一行（upsertTodo 那几句）：过了线、加进或停掉名单、链接改了，标记跟着变。"""
        program = """
var tr = {dataset: {old: "1", keepOk: "1", keepKey: "stale"}}, seen = [];
function apply(t){
SLICE
  seen.push(JSON.parse(JSON.stringify(tr.dataset)));
}
PAYLOADS.forEach(apply);
process.stdout.write(JSON.stringify(seen));
""".replace("SLICE", script_slice("    // 抽屉里「继续查这一篇 / 停止继续查」看这几个",
                                     "    if (t.handoff_at_ms")).replace(
            "PAYLOADS", json.dumps([
                {"archived": False, "kept": False, "kept_key": KEY_C, "keep_ok": True},
                {"archived": False, "kept": True, "kept_key": KEY_C, "keep_ok": True},
                {"archived": True, "kept": False, "kept_key": "", "keep_ok": False},
            ]))
        self.assertEqual(run_node(program), [
            {"keepOk": "1"},                         # 还没满 30 天就在名单上：没有 keepKey
            {"keepOk": "1", "keepKey": KEY_C},       # 过了线：有了
            {"old": "1"},                            # 停掉了、链接认不出：老帖，不给加
        ])

    def test_the_overview_flag_follows_keep_on(self):
        """后台同步（applyOverview 里那一段）：keep_on 变 false，开着的抽屉里那一行不再给按钮，
        老帖折叠区那句提示藏起来；变回 true 都回来；没带 keep_on 不动。"""
        program = """
var drawer = {dataset: {keep: "on"}}, hints = [{hidden: false}, {hidden: false}];
var document = {querySelectorAll: function(sel){ return sel === ".keep-hint" ? hints : []; }};
function attr(v){ return String(v).replace(/"/g, "&quot;"); }
KEEPBUTTON
var open = {dataset: {old: "1", keepOk: "1", tbl: "tblA", rec: "recO"}}, seen = [];
function applyOverview(j){
SLICE
  seen.push({button: keepButton(open), keep: drawer ? (drawer.dataset.keep || "") : null,
             hidden: hints.map(function(h){ return h.hidden; })});
}
[{keep_on: false}, {keep_on: true}, {}].forEach(applyOverview);
drawer = null;
applyOverview({keep_on: false});
process.stdout.write(JSON.stringify(seen));
""".replace("KEEPBUTTON", script_function("keepButton")).replace(
            "SLICE", script_slice("    // 名单这会儿读不读得到", "    (j.projects || [])"))
        off, on, unchanged, no_drawer = run_node(program)
        self.assertEqual(off, {"button": "", "keep": "", "hidden": [True, True]})
        self.assertIn(">继续查这一篇</button>", on["button"])
        self.assertEqual((on["keep"], on["hidden"]), ("on", [False, False]))
        # 没带 keep_on 的那一趟紧跟在「开」后面：还是开着（不当成 false 收起来）。
        self.assertEqual(unchanged, on)
        self.assertEqual((no_drawer["button"], no_drawer["hidden"]), ("", [True, True]))

    def click(self, dataset, responses, *, confirm=True, link=None, in_drawer=True):
        """点一个按钮：in_drawer 是在详情抽屉里点的，否则是在「老帖继续查」那一栏里点的（link 给了
        就是在那一栏贴链接点「继续查」）。返回发出去的请求体、确认框里的话、抽屉里 / 那一栏里写的
        那句、重没重载。"""
        script = panel_view._SCRIPT
        start = script.index("  // ---- 老帖继续查（见 xhsearch/keep.py）----")
        block = script[start:script.index("  // ---- SocialDataX 备用通道开关", start)]
        program = """
var nodes = {keepStatus: {textContent: ""}, drawerError: {textContent: ""}};
var LINK = LINKTEXT, IN_DRAWER = INDRAWER, clicks = [];
if (LINK !== null) {
  nodes.keepLink = {value: LINK, addEventListener: function(){}};
  nodes.btnKeep = {disabled: false, addEventListener: function(type, fn){ clicks.push(fn); }};
}
var handlers = [], sent = [], asked = [], reloaded = false, replies = REPLIES;
var document = {getElementById: function(id){ return nodes[id] || null; },
                addEventListener: function(type, fn){ handlers.push(fn); }};
var location = {reload: function(){ reloaded = true; }};
function confirm(text){ asked.push(text); return CONFIRM; }
function alert(text){ asked.push("alert:" + text); }
var token = "t";
function errText(err){ return String((err && err.message) || err); }
function fetch(url, options){
  sent.push(JSON.parse(options.body));
  var reply = replies.shift();
  return Promise.resolve({ok: reply.status === 200, status: reply.status,
                          json: function(){ return Promise.resolve(reply.body); }});
}
BLOCK
var button = {dataset: DATASET, disabled: false, closest: function(selector){
  if (selector === "#rowDrawer") return IN_DRAWER ? {} : null;
  if (selector === "button[data-keep-add]") return this.dataset.keepAdd ? this : null;
  if (selector === "button[data-keep-stop]") return this.dataset.keepStop ? this : null;
  return null; }};
if (LINK !== null) { clicks.forEach(function(fn){ fn(); }); button = nodes.btnKeep; }
else handlers.forEach(function(fn){ fn({target: button}); });
setTimeout(function(){
  process.stdout.write(JSON.stringify({sent: sent, asked: asked, said: nodes.drawerError.textContent,
    status: nodes.keepStatus.textContent, reloaded: reloaded, disabled: button.disabled}));
}, 20);
""".replace("REPLIES", json.dumps(responses, ensure_ascii=False)).replace(
            "CONFIRM", json.dumps(confirm)).replace("LINKTEXT", json.dumps(link)).replace(
            "INDRAWER", json.dumps(in_drawer)).replace(
            "DATASET", json.dumps(dataset)).replace("BLOCK", block)
        return run_node(program)

    ADD = {"keepAdd": "1", "tbl": "tblA", "rec": "recO"}

    def test_add_previews_confirms_then_adds(self):
        out = self.click(self.ADD, [{"status": 200, "body": {"ok": True, "confirm": "项目甲 · 每 72 小时"}},
                                    {"status": 200, "body": {"ok": True, "added": True}}])
        self.assertEqual(out["sent"], [{"preview": True, "table_id": "tblA", "record_id": "recO"},
                                       {"table_id": "tblA", "record_id": "recO"}])
        self.assertEqual(out["asked"], ["继续查这一篇？\n\n项目甲 · 每 72 小时"])
        self.assertEqual(out["said"], "加上了，页面重载中…")
        self.assertEqual(out["status"], "", "抽屉里点的，话写在抽屉里")
        self.assertTrue(out["reloaded"])

    def test_the_link_box_still_goes_the_same_way(self):
        out = self.click({}, [{"status": 200, "body": {"ok": True, "confirm": "x"}},
                              {"status": 200, "body": {"ok": True, "already": True}}],
                         link=" " + link("a") + " ")
        self.assertEqual(out["sent"], [{"preview": True, "link": link("a")}, {"link": link("a")}])
        self.assertEqual(out["asked"], ["继续查这一篇？\n\nx"])
        self.assertEqual((out["status"], out["said"]), ("早就在名单上了，页面重载中…", ""))
        self.assertTrue(out["reloaded"])

    def test_cancel_writes_nothing(self):
        out = self.click(self.ADD, [{"status": 200, "body": {"ok": True, "confirm": "x"}}],
                         confirm=False)
        self.assertEqual(len(out["sent"]), 1)
        self.assertEqual((out["said"], out["reloaded"], out["disabled"]), ("", False, False))

    def test_a_full_list_says_so_from_the_server(self):
        """名单满了不预先藏按钮：和贴链接一样，加的时候服务端回「最多继续查 20 篇」。"""
        full = "最多继续查 20 篇（现在 20 篇），先停掉不用再查的"
        out = self.click(self.ADD, [{"status": 200, "body": {"ok": True, "confirm": "x"}},
                                    {"status": 409, "body": {"error": full}}])
        self.assertEqual(out["said"], "没加上：" + full)
        self.assertFalse(out["reloaded"])
        self.assertFalse(out["disabled"], "没加上的话按钮还能再点")

    def test_stop_uses_the_same_confirm_as_the_list(self):
        key = "xhs:" + "a" * 24
        out = self.click({"keepStop": key}, [{"status": 200, "body": {"ok": True}}])
        self.assertEqual(out["sent"], [{"stop": key}])
        self.assertEqual(out["asked"], ["停止继续查这一篇？\n\n从下一轮起机器不再查它"
                                        "（已经开跑的那一轮可能还会查一次）。"])
        self.assertEqual(out["said"], "停了，页面重载中…")
        self.assertTrue(out["reloaded"])

    def test_a_stop_from_the_list_answers_in_the_list(self):
        """「老帖继续查」那一栏里点的「停止」（不在抽屉里）：没停成的话写在那一栏的状态行，
        不写到抽屉的报错行；抽屉里点的反过来。"""
        error = "写「面板设置」失败（RuntimeError），名单没改，稍后再试"
        failed = [{"status": 500, "body": {"error": error}}]
        out = self.click({"keepStop": KEY_A}, failed, in_drawer=False)
        self.assertEqual(out["sent"], [{"stop": KEY_A}])
        self.assertEqual((out["status"], out["said"]), ("没停成：" + error, ""))
        self.assertEqual((out["reloaded"], out["disabled"]), (False, False))
        out = self.click({"keepStop": KEY_A}, failed, in_drawer=True)
        self.assertEqual((out["status"], out["said"]), ("", "没停成：" + error))


if __name__ == "__main__":
    unittest.main()
