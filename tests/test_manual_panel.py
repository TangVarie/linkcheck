"""「搜索指数（每周一贴）」接进面板服务：建表那条路（POST /api/projects/manual_table）、监控面板那一块，
和策略面板「这一期做出来没有」（/strategy 那一块、/api/strategy 的 this_period，网址里的 vs）。

真起一个本机 HTTP 服务，Projects 用真的那个类，只把飞书那两样换成假的（tests/test_manual_numbers.py
里的 FakeWorkspace / MemoryStore）。不连任何网络：transport._perform 换成一调就报错的，哪一步漏了假的
就在这里炸，不会真去连飞书。每个用例一个新的 Feed（上一个用例留下的「正在读」不串过来）。
"""

import json
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from xhsearch import feishu, manual_numbers, panel, panel_view, period_view, summary, transport
from tests.test_manual_numbers import CHAT, FakeWorkspace, MemoryStore
from tests.test_strategy import FrozenDatetime

GOOD_PASSWORD = "correct horse battery staple"
BUTTON = "<button type=button class=sm data-manual-create>"


def no_network(*_args, **_kwargs):
    raise AssertionError("测试不连网络：哪里漏了假的飞书")


class SettingsMemory(MemoryStore):
    """share_plan 还要读「面板设置」里选的群（get_json）。"""

    def get_json(self, key, default):
        text = self.values.get(key)
        return json.loads(text) if text else default


class TestManualTableOverHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        quiet = mock.patch.object(panel.PanelHandler, "log_message", lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)
        offline = mock.patch.object(transport, "_perform", no_network)
        offline.start()
        cls.addClassCleanup(offline.stop)
        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0,
                                       cache_seconds=999)
        cls.config.registry_target = "bascnREGDEMO:tblREG"
        cls.config.app_id = "cli_demo"
        cls.config.app_secret = "s"
        cls.config.table_editor_chats = (CHAT,)
        cls.projects = panel.Projects(cls.config, panel.Settings(), log=lambda *_: None)
        cls.cache = panel.Cache(lambda: summary.Overview(projects=[
            summary.ProjectSnapshot(label="DEMO_phase1", app_token="bascnA", table_id="tbl1",
                                    table_url="https://demo.example.cn/base/bascnA?table=tbl1")]),
            ttl=999)
        cls.cache.refresh()
        cls.server = panel.build_server(cls.config, cls.cache, projects=cls.projects,
                                        manual=None, host="127.0.0.1")
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.cache.stop()

    def setUp(self):
        manual_numbers._PENDING.clear()
        self.addCleanup(manual_numbers._PENDING.clear)
        self.workspace = FakeWorkspace()
        self.store = SettingsMemory()
        self.projects._settings_store = self.store
        self.projects._workspace = lambda: self.workspace
        # 每个用例一个新的 Feed，拿的是这个用例的假飞书（取的时候才取，不是建 Feed 那一刻的）。
        self.jobs = []
        self.feed = manual_numbers.Feed(lambda: self.projects._store(),
                                        lambda: self.projects._workspace(),
                                        spawn=self.jobs.append, log=lambda *_: None)
        self.server.deps.manual = self.feed

    def _call(self, path, *, data=None, headers=None, method=None):
        req = urllib.request.Request(f"http://localhost:{self.port}{path}", data=data,
                                     headers=headers or {}, method=method)
        try:
            resp = urllib.request.urlopen(req, timeout=5)
            return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")

    def _login(self):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None

        opener = urllib.request.build_opener(NoRedirect)
        req = urllib.request.Request(f"http://localhost:{self.port}/login",
                                     data=b"password=" + GOOD_PASSWORD.replace(" ", "+").encode())
        try:
            cookie = opener.open(req, timeout=5).headers.get("Set-Cookie") or ""
        except urllib.error.HTTPError as exc:
            cookie = exc.headers.get("Set-Cookie") or ""
        token = cookie.split("=", 1)[1].split(";")[0]
        return {"Cookie": f"{panel.COOKIE_NAME}={token}",
                panel.CSRF_HEADER: panel.csrf_token(self.config, token),
                "Content-Type": "application/json"}

    def _create(self, headers):
        return self._call("/api/projects/manual_table", data=b"{}", headers=headers, method="POST")

    def _run_jobs(self):
        while self.jobs:
            self.jobs.pop(0)()

    def _page(self, headers):
        status, html = self._call("/monitor", headers={"Cookie": headers["Cookie"]})
        self.assertEqual(status, 200)
        return html

    def test_needs_a_session_and_the_csrf_header(self):
        self.assertEqual(self._create({})[0], 401)
        headers = self._login()
        headers.pop(panel.CSRF_HEADER)
        self.assertEqual(self._create(headers)[0], 403)
        self.assertEqual(self.workspace.bases, [])

    def test_builds_once_then_says_it_exists(self):
        headers = self._login()
        status, body = self._create(headers)
        self.assertEqual(status, 200, body)
        result = json.loads(body)
        self.assertEqual(result["state"], "created")
        self.assertEqual(result["shared"], [f"群 {CHAT} 可编辑"])
        self.assertNotIn("location", result, "app_token 不进浏览器")
        self.assertEqual(len(self.workspace.bases), 1)
        self.assertEqual(self.workspace.members, [(self.workspace.bases[0], "openchat", CHAT, "edit")])
        self.assertTrue(self.jobs, "建完立刻在后台重读")
        status, body = self._create(headers)
        self.assertEqual((status, json.loads(body)["state"]), (200, "exists"))
        self.assertEqual(len(self.workspace.bases), 1)
        self._run_jobs()
        self.assertIs(self.feed._workspace, self.workspace, "后台读用的是这个用例的假飞书")
        self.assertEqual(self.feed.view().state, "ready")

    def test_a_rebuilt_table_says_access_was_kept_not_that_nobody_has_it(self):
        headers = self._login()
        self.assertEqual(self._create(headers)[0], 200)
        app = self.workspace.bases[0]
        gone = next(t["table_id"] for t in self.workspace.tables[app] if t["name"] == "搜索指数")
        self.workspace.tables[app] = [t for t in self.workspace.tables[app] if t["name"] != "搜索指数"]
        self.workspace.table(app, gone).fail = feishu.FeishuError(1254004, "TableIdNotFound")
        self.feed.prime(force=True)
        self._run_jobs()
        html = self._page(headers)
        self.assertIn("<button type=button class=sm data-manual-create=again>重新建一张</button>", html)
        status, body = self._create(headers)
        self.assertEqual((status, json.loads(body)["state"]), (200, "recreated"))
        self._run_jobs()
        html = self._page(headers)
        self.assertIn(period_view.KEPT, html)
        self.assertNotIn(period_view.NOBODY, html)
        self.assertEqual(len(self.workspace.members), 1, "重建不再开权限")

    def test_a_table_left_unshared_offers_to_share_and_shows_what_failed(self):
        """表建好了、权限没开（记「开过」那一笔没写上）：页面说出来、给按钮；点了没开成的要在页面上说。"""
        self.store.values[manual_numbers.KEY] = json.dumps(
            {"app_token": "bascnDEMO9", "table_id": "tblKEPT",
             "url": "https://demo.example.cn/base/bascnDEMO9?table=tblKEPT", "shared": False, "at": 1})
        self.workspace.tables["bascnDEMO9"] = [{"name": "搜索指数", "table_id": "tblKEPT"}]
        self.workspace.fail_members = {CHAT}
        headers = self._login()
        self._page(headers)
        self._run_jobs()
        html = self._page(headers)
        self.assertIn(panel_view._e(period_view.NOT_SHARED), html)
        self.assertIn("<button type=button class=sm data-manual-create=share>开权限</button>", html)
        status, body = self._create(headers)
        self.assertEqual(status, 200, body)
        result = json.loads(body)
        self.assertEqual((result["state"], result["shared_now"]), ("exists", True))
        html = self._page(headers)
        self.assertIn("表建好了，但有 1 处权限没开成", html)
        self.assertNotIn("data-manual-create=share", html, "开过了，不再给按钮")
        # 没有再点的地方：不叫人「再来一次」，只说去飞书「分享」里手动加。
        self.assertNotIn("再来一次", html)
        self.assertIn("Permission denied。去飞书「分享」里手动加。", html)
        self._run_jobs()
        html = self._page(headers)
        self.assertIn("表建好了，但有 1 处权限没开成", html, "重读之后也还在说")
        self.assertEqual(len([e for e in self.workspace.events if e[0] == "add_member"]), 1)

    def test_a_feishu_error_is_a_400_with_its_message(self):
        self.workspace.fail_create_table = 1
        status, body = self._create(self._login())
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"], "WrongRequestBody")

    def test_an_unreadable_location_is_a_400(self):
        self.store.values[manual_numbers.KEY] = "{坏了"
        status, body = self._create(self._login())
        self.assertEqual(status, 400)
        self.assertIn("manual.numbers", json.loads(body)["error"])
        self.assertEqual(self.workspace.bases, [])

    def test_the_monitor_page_carries_the_block_without_waiting(self):
        status, html = self._call("/monitor", headers={"Cookie": self._login()["Cookie"]})
        self.assertEqual(status, 200)
        self.assertIn("<h2 id=s-index>搜索指数（每周一贴）</h2>", html)
        self.assertIn("href='#s-index'", html)
        self.assertNotIn("href='/strategy'", html)
        self.assertEqual(self.store.reads, [], "页面这一刻不读飞书")
        self.assertNotIn(BUTTON, html, "还没读完：不给按钮")
        self._run_jobs()
        status, html = self._call("/monitor", headers={"Cookie": self._login()["Cookie"]})
        # 查按钮本身，不查选择器那几个字（页面脚本里一直有 button[data-manual-create]）。
        self.assertIn(f"{BUTTON}建「搜索指数」表</button>", html, "还没建：给按钮")

    THIS_PERIOD = {"rules", "table", "read_at", "read_error", "rows", "problems", "filled_to",
                   "vs_problems", "projects"}

    def test_the_strategy_page_and_api_carry_this_period_without_waiting(self):
        cookie = {"Cookie": self._login()["Cookie"]}
        status, html = self._call("/strategy", headers=cookie)
        self.assertEqual(status, 200)
        self.assertIn("<h2 id=s-period>这一期做出来没有</h2>", html)
        self.assertEqual(self.store.reads, [], "页面这一刻不读飞书")
        status, body = self._call("/api/strategy", headers=cookie)
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(set(payload["this_period"]), self.THIS_PERIOD)
        self.assertEqual(payload["this_period"]["table"], "loading")
        self.assertEqual(self.store.reads, [])
        self._run_jobs()                                   # 后台那一趟：表还没建
        html = self._call("/strategy", headers=cookie)[1]
        self.assertIn("搜索指数表还没建：监控投流在监控面板「搜索指数（每周一贴）」点「建表」。", html)
        # 「搜索指数表还没建」在标题和第一句下面单占一行（12-14 前界面小改），不在小标里。
        self.assertIn("<p class=eb>搜索指数表还没建</p>", html)
        self.assertRegex(html, r"<p class=eb>策略 · 内部，勿外发 · 飞书 [^<]* 读的 "
                         r"<button type=button class=sm data-copy=copySummary>复制小结</button></p>")
        self.assertNotIn(BUTTON, html, "策略面板不建表")
        this = json.loads(self._call("/api/strategy", headers=cookie)[1])["this_period"]
        self.assertEqual((this["table"], this["projects"]), ("missing", []))

    def ready(self):
        """表里贴了 DEMO 的品牌词（编的数），执行期 11-10～11-30，开始前 7 天 11-03～11-09。"""
        rows = tuple({"record_id": f"rec{m}{d}", "日期": f"2026-{m:02d}-{d:02d}", "原值": str(v),
                      "项目代号": "DEMO", "指标": "品牌词合计", "来源": ""}
                     for m, d, v in ([(10, d, 90) for d in range(1, 31)] + [(11, d, 100) for d in range(3, 10)]
                                     + [(11, d, 140) for d in range(10, 31)]))
        return StubFeed(manual_numbers.Snapshot(
            state="ready", location={"app_token": "bascnDEMO1", "table_id": "tblIDX1", "url": "",
                                     "shared": True, "at": 1},
            rows=rows, read_at=1.0, row_count=len(rows),
            periods_raw={"at": 1, "periods": {"tbl1": {"from": "2026-11-10", "to": "2026-11-30"}}}))

    def test_vs_in_the_url_is_read_and_not_stored(self):
        self.server.deps.manual = self.ready()
        cookie = {"Cookie": self._login()["Cookie"]}
        with mock.patch.object(panel, "datetime", FrozenDatetime):          # 北京时间 12-08 14:00
            status, html = self._call("/strategy", headers=cookie)
            self.assertEqual(status, 200)
            self.assertIn("拉起来了：第一期日均 140，比开始前 7 天（100）高 40%。", html)
            status, html = self._call("/strategy?vs=tbl1:2026-10-01:2026-10-30:%E5%8D%81%E6%9C%88"
                                      "&vs=tbl1:2026-10-01", headers=cookie)
            self.assertEqual(status, 200)
            self.assertIn("拉起来了：第一期日均 140，比开始前 7 天（100）高 40%，比十月（90）高 55%。", html)
            self.assertIn("网址里的对照段用不了（第 2 段：要写成 表ID:开始:结束[:名字]），没算", html)
            self.assertIn("&amp;vs=", html)
            status, body = self._call("/api/strategy?vs=tbl1:2026-10-01:2026-10-30", headers=cookie)
            self.assertEqual(status, 200)
            project = json.loads(body)["this_period"]["projects"][0]
            self.assertEqual([(c["source"], c["from"], c["to"]) for c in project["comparisons"]],
                             [("url", "2026-10-01", "2026-10-30")])
            # 看不懂的段：一行说明（转义过），页面照常 200。
            for bad in ("%3Cscript%3Ealert(1)%3C/script%3E", "", "tbl1:2026-10-01:2026-10-30:" + "%E5%8D%81" * 20):
                with self.subTest(vs=bad):
                    status, html = self._call(f"/strategy?vs={bad}", headers=cookie)
                    self.assertEqual(status, 200)
                    self.assertNotIn("<script>alert", html)
                    self.assertIn("拉起来了：第一期日均 140，比开始前 7 天（100）高 40%。", html)
        self.assertEqual((self.store.reads, self.store.writes), ([], []), "加了不存")
        self.assertEqual(self.workspace.bases, [], "看策略面板不建表")

    def test_refresh_primes_the_feed(self):
        headers = self._login()
        with mock.patch.object(self.feed, "prime") as prime:
            status, _ = self._call("/api/refresh", data=b"{}", headers=headers, method="POST")
        self.assertEqual(status, 200)
        prime.assert_called_with(force=True)


class TestScript(unittest.TestCase):
    def test_the_confirm_text_follows_the_button(self):
        script = panel_view._SCRIPT
        self.assertIn('b.getAttribute("data-manual-create")', script)
        for mode in ("again", "again-share", "share"):
            self.assertIn(f'"{mode}": "', script)
        self.assertIn("权限沿用原来的，不再发通知", script, "重建不说会发通知、不说建 base")
        self.assertEqual((period_view.MODE_AGAIN, period_view.MODE_AGAIN_SHARE, period_view.MODE_SHARE),
                         ("again", "again-share", "share"))


class StubFeed:
    def __init__(self, snapshot):
        self.snapshot = snapshot

    def view(self):
        return self.snapshot


class TestClosedProjects(unittest.TestCase):
    """整个项目结案、表停用了：那个代号贴过的行不算要改，侧栏不出数。"""

    def section(self, disabled):
        rows = tuple({"record_id": f"rec{d}", "日期": f"2026-12-{d:02d}", "原值": str(100 + d),
                      "项目代号": "DEMO", "指标": "品牌词合计", "来源": ""} for d in range(1, 7))
        snapshot = manual_numbers.Snapshot(state="ready", location={"app_token": "bascnDEMO1",
                                                                   "table_id": "tblIDX1", "url": "",
                                                                   "shared": True, "at": 1},
                                           rows=rows, read_at=1.0, row_count=len(rows))
        config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0, cache_seconds=999)
        handler = mock.Mock()
        handler.deps = panel._Deps(config=config, cache=mock.Mock(),
                                   projects=mock.Mock(enabled=True), manual=StubFeed(snapshot))
        overview = summary.Overview(projects=[summary.ProjectSnapshot(
            label="ZETA_phase1", app_token="bascnZ", table_id="tblZ", table_url="")],
            disabled_tables=disabled)
        return panel.PanelHandler._manual_section(handler, overview)

    def test_a_closed_code_is_not_a_problem(self):
        found = self.section(["DEMO_phase2"])
        self.assertEqual(found["manual_count"], "")
        self.assertIn("项目代号「DEMO」的表都停用了（结案）", found["manual_html"])
        self.assertNotIn("面板上没有", found["manual_html"])

    def test_without_the_closed_table_it_would_be(self):
        found = self.section([])
        self.assertEqual(found["manual_count"], "6")


class TestWithoutRegistry(unittest.TestCase):
    def test_the_block_says_it_is_off(self):
        config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0, cache_seconds=999)
        projects = panel.Projects(config, panel.Settings(), log=lambda *_: None)
        cache = panel.Cache(lambda: summary.Overview(projects=[]), ttl=999)
        cache.refresh()
        handler = mock.Mock()
        handler.deps = panel._Deps(config=config, cache=cache, projects=projects)
        found = panel.PanelHandler._manual_section(handler, summary.Overview(projects=[]))
        self.assertIn("没开：要先配 FEISHU_REGISTRY", found["manual_html"])
        self.assertEqual(found["manual_count"], "")
        self.assertEqual(panel.PanelHandler._manual_section(handler, None), {})
        # 登记表配了、却没给 Feed（只测别的东西的用例）：不摆这一块，也不说「没开」。
        config.registry_target, config.app_id = "bascnREGDEMO:tblREG", "cli_demo"
        self.assertEqual(panel.PanelHandler._manual_section(handler, summary.Overview(projects=[])), {})
        cache.stop()


if __name__ == "__main__":
    unittest.main()
