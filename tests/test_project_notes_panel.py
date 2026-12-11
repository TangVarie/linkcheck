"""「项目要事」表接进面板服务（飞轮更新第 1 步）：建表那条路（POST /api/projects/notes_table）、监控面板
「搜索指数」那一块下面的那一小块，和策略面板**一个字不变**（表在不在、填没填，/strategy 逐字节一样）。

和 tests/test_manual_panel.py 一个做法：真起一个本机 HTTP 服务，Projects 用真的那个类，只把飞书换成假的；
transport._perform 换成一调就报错的，哪一步漏了假的就在这里炸，不会真去连飞书。
"""

import json
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from xhsearch import manual_numbers, panel, panel_view, summary, transport
from tests.test_manual_numbers import CHAT, Clock, FakeWorkspace
from tests.test_manual_panel import GOOD_PASSWORD, SettingsMemory, no_network
from tests.test_project_notes import row
from tests.test_strategy import FrozenDatetime

NOTES_BUTTON = "<button type=button class=sm data-notes-create>建「项目要事」表</button>"
DISABLED = "<button type=button class=sm disabled>建「项目要事」表</button>"


class TestNotesTableOverHttp(unittest.TestCase):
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
        self.jobs = []
        # 钟停着：到点重读不会在两次打开页面之间插进来，读到的时刻也一样（策略页要逐字节比）。
        self.feed = manual_numbers.Feed(lambda: self.projects._store(),
                                        lambda: self.projects._workspace(),
                                        clock=Clock(), wall=lambda: 1796600000.0,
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

    def _post(self, action, headers):
        return self._call(f"/api/projects/{action}", data=b"{}", headers=headers, method="POST")

    def _run_jobs(self):
        while self.jobs:
            self.jobs.pop(0)()

    def _page(self, headers, path="/"):
        status, html = self._call(path, headers={"Cookie": headers["Cookie"]})
        self.assertEqual(status, 200)
        return html

    def _block(self, html):
        start = html.index("<div class=share id=s-notes>")
        return html[start:html.index("<h2 id=s-trial>", start)] if "<h2 id=s-trial>" in html[start:] else html[start:]

    def test_needs_a_session_and_the_csrf_header(self):
        self.assertEqual(self._post("notes_table", {})[0], 401)
        headers = self._login()
        headers.pop(panel.CSRF_HEADER)
        self.assertEqual(self._post("notes_table", headers)[0], 403)
        self.assertEqual(self.workspace.events, [])

    def test_without_the_search_index_base_it_is_a_400_and_builds_nothing(self):
        headers = self._login()
        status, body = self._post("notes_table", headers)
        self.assertEqual(status, 400)
        self.assertIn("先建搜索指数表", json.loads(body)["error"])
        self.assertEqual(self.workspace.events, [])
        self._page(headers)
        self._run_jobs()
        block = self._block(self._page(headers))
        self.assertIn(DISABLED, block, "按钮不能点")
        self.assertIn("先建搜索指数表", block)
        self.assertNotIn("data-notes-create", block)

    def test_builds_once_in_the_index_base_without_sharing_again(self):
        headers = self._login()
        self.assertEqual(self._post("manual_table", headers)[0], 200)
        self._run_jobs()
        block = self._block(self._page(headers))
        self.assertIn(NOTES_BUTTON, block, "base 有了：给按钮")
        members = list(self.workspace.members)
        status, body = self._post("notes_table", headers)
        self.assertEqual(status, 200, body)
        result = json.loads(body)
        self.assertEqual(result["state"], "created")
        self.assertNotIn("location", result, "app_token 不进浏览器")
        self.assertEqual(len(self.workspace.bases), 1)
        self.assertEqual(self.workspace.members, members, "不再开权限、不发通知")
        names = [t["name"] for t in self.workspace.tables[self.workspace.bases[0]]]
        self.assertEqual(names, ["数据表", "搜索指数", "项目要事"])
        self.assertTrue(self.jobs, "建完立刻在后台重读")
        status, body = self._post("notes_table", headers)
        self.assertEqual((status, json.loads(body)["state"]), (200, "exists"))
        self._run_jobs()
        block = self._block(self._page(headers))
        self.assertIn("建好了：", block)
        self.assertIn("表建好了，还没填", block)
        self.assertNotIn("data-notes-create", block)

    def test_the_monitor_page_names_rows_to_fix(self):
        headers = self._login()
        self._post("manual_table", headers)
        self._post("notes_table", headers)
        app = self.workspace.bases[0]
        table_id = json.loads(self.store.values[manual_numbers.NOTES_KEY])["table_id"]
        self.workspace.table(app, table_id).rows = [row(1), row(2, 类别=None)]
        self._run_jobs()
        html = self._page(headers)
        block = self._block(html)
        self.assertIn("共 2 行", block)
        self.assertIn("有 <b>1</b> 行要改", block)
        self.assertIn("第 2 行 · 12-20 · 类别空着", block)
        self.assertNotIn("示例节点一", html, "内容不上页面")
        # 侧栏「搜索指数」的数只数搜索指数那一块。
        self.assertNotIn("<span class=cnt>1</span></a>", html.split("data-sec='s-index'", 1)[1].split("</a>", 1)[0] + "</a>")

    def test_the_strategy_page_is_byte_identical_with_or_without_the_table(self):
        headers = self._login()
        cookie = {"Cookie": headers["Cookie"]}
        self._post("manual_table", headers)
        self._run_jobs()
        with mock.patch.object(panel, "datetime", FrozenDatetime):
            before = self._call("/strategy", headers=cookie)
            before_api = self._call("/api/strategy", headers=cookie)
        self.assertEqual(before[0], 200)
        self._post("notes_table", headers)
        app = self.workspace.bases[0]
        table_id = json.loads(self.store.values[manual_numbers.NOTES_KEY])["table_id"]
        self.workspace.table(app, table_id).rows = [
            row(1), row(2, 类别="指标", 内容="爆贴", 目标="10", 日期="12-31"),
            row(3, 类别="方向", 内容="示例方向甲", 日期="12-08"), row(4, 类别=None)]
        self._run_jobs()
        self.assertEqual(self.feed.notes_view().row_count, 4)
        with mock.patch.object(panel, "datetime", FrozenDatetime):
            after = self._call("/strategy", headers=cookie)
            after_api = self._call("/api/strategy", headers=cookie)
        self.assertEqual(after, before)
        self.assertEqual(after_api, before_api)
        self.assertNotIn("项目要事", after[1])


class TestScript(unittest.TestCase):
    def test_the_button_posts_to_notes_table_and_never_promises_a_notice(self):
        script = panel_view._SCRIPT
        self.assertIn('document.querySelectorAll("button[data-notes-create]")', script)
        self.assertIn('post("notes_table", {})', script)
        start = script.index("var notesAsk")
        asks = script[start:script.index("};", start)]
        self.assertIn("不另建 base", asks)
        self.assertIn("群里不会收到通知", asks)
        self.assertNotIn("会收到一条飞书通知", asks)


if __name__ == "__main__":
    unittest.main()
