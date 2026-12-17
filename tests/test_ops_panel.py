"""运营面板接进面板服务（panel.py）：/ops 要登录、写要 CSRF 头、只有上传那一个路由的请求体上限放宽、
/ops/file 302 到飞书的临时地址、表单不对 400 / 飞书没成 502。

真起一个本机 HTTP 服务；「项目要事」表、写作台都是 tests/test_ops.py 里的假的。不连任何网络：
transport._perform 换成一调就报错的。
"""

import base64
import json
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from xhsearch import ops, ops_ai, ops_view, panel, summary, transport
from tests.test_ops import DOWNLOAD, ROWS, FakeDesk, FakeFeed, FakeTable, FakeWorkspace, snap

GOOD_PASSWORD = "correct horse battery staple"


def no_network(*_args, **_kwargs):
    raise AssertionError("测试不连网络：哪里漏了假的")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class TestOpsOverHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        quiet = mock.patch.object(panel.PanelHandler, "log_message", lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)
        offline = mock.patch.object(transport, "_perform", no_network)
        offline.start()
        cls.addClassCleanup(offline.stop)
        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0, cache_seconds=999)
        cls.cache = panel.Cache(lambda: summary.Overview(projects=[
            summary.ProjectSnapshot(label=label, app_token="bascnA", table_id=f"tbl{i}",
                                    table_url=f"https://demo.example.cn/base/bascnA?table=tbl{i}")
            for i, label in enumerate(("DEMO_phase1", "DEMO2-a"))]), ttl=999)
        cls.cache.refresh()
        cls.server = panel.build_server(cls.config, cls.cache, host="127.0.0.1")
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05},
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.cache.stop()

    def setUp(self):
        self.table = FakeTable()
        self.feed = FakeFeed(snap(ROWS))
        self.desk = FakeDesk()
        self.server.deps.manual = self.feed
        self.server.deps.ops = ops.Ops(self.feed, lambda: FakeWorkspace(self.table), self.desk, log=lambda *_: None)

    def _call(self, path, *, data=None, headers=None, method=None, follow=True):
        req = urllib.request.Request(f"http://localhost:{self.port}{path}", data=data,
                                     headers=headers or {}, method=method)
        opener = urllib.request.build_opener() if follow else urllib.request.build_opener(NoRedirect)
        try:
            resp = opener.open(req, timeout=5)
            return resp.status, resp.read().decode("utf-8", "replace"), resp.headers
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace"), exc.headers

    def _login(self, next_path=""):
        data = b"password=" + GOOD_PASSWORD.replace(" ", "+").encode()
        if next_path:
            data += b"&next=" + next_path.encode()
        status, _, headers = self._call("/login", data=data, follow=False)
        cookie = headers.get("Set-Cookie") or ""
        token = cookie.split("=", 1)[1].split(";")[0]
        return status, headers.get("Location"), {
            "Cookie": f"{panel.COOKIE_NAME}={token}", panel.CSRF_HEADER: panel.csrf_token(self.config, token),
            "Content-Type": "application/json"}

    def _post(self, action, payload, headers):
        body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode()
        status, text, _ = self._call(f"/api/ops/{action}", data=body, headers=headers, method="POST")
        return status, (json.loads(text) if text.startswith("{") else text)

    def test_page_needs_login_and_comes_back_after(self):
        for path in ("/ops", "/ops/file?record=recF1&i=0"):
            status, html, _ = self._call(path)
            self.assertEqual(status, 200)
            self.assertIn("name=next value='/ops'", html)
            self.assertNotIn("示例节点", html)
        status, location, headers = self._login("/ops")
        self.assertEqual((status, location), (303, "/ops"))
        status, html, _ = self._call("/ops", headers={"Cookie": headers["Cookie"]})
        self.assertEqual(status, 200)
        self.assertIn("<h1>运营面板</h1>", html)
        self.assertIn("示例节点一", html)
        self.assertIn(f'data-csrf="{headers[panel.CSRF_HEADER]}"', html)

    def test_cold_start_says_refresh_instead_of_no_projects(self):
        """D-234：刚部署 / 重启、面板还没读出概览时，/ops 不说「面板上还没有项目」，说过几秒刷新（和写动作回的
        「面板还没读到项目列表」一个意思）；读不懂的行也先不列（那时每一行都会算代号对不上）。"""
        _, _, headers = self._login()
        with mock.patch.object(panel.PanelHandler, "_cached_view", lambda handler: (None, "", 0)):
            status, html, _ = self._call("/ops", headers={"Cookie": headers["Cookie"]})
            post_status, body = self._post("add", {"code": "DEMO", "kind": "节点", "day": "2026-12-20",
                                                   "text": "示例节点"}, headers)
        self.assertEqual(status, 200)
        self.assertIn(ops_view.LABELS_UNREAD, html)
        self.assertNotIn(ops_view.NO_CODES, html)
        self.assertNotIn("行读不懂", html)
        self.assertEqual((post_status, body), (400, {"error": ops.NO_PROJECTS}), "写动作照旧：项目列表没读到就不写")
        self.assertEqual(self.table.created, [], "一行都没写")
        status, html, _ = self._call("/ops", headers={"Cookie": headers["Cookie"]})
        self.assertNotIn(ops_view.LABELS_UNREAD, html, "读到了就是平常那一页")

    def test_unreadable_row_links_to_the_configured_feishu_base(self):
        """表里有一行读不懂（ROWS 里 DEMO2 那条指标没写目标）：GET /ops 这一页就列出来，「去飞书这一行」的链接拼在
        面板配置的飞书地址上（12-13 夜起不叫人去监控面板看）。"""
        config = self.server.deps.config
        self.addCleanup(setattr, config, "feishu_base", config.feishu_base)
        config.feishu_base = "https://demo.feishu.cn"
        _, _, headers = self._login()
        status, html, _ = self._call("/ops", headers={"Cookie": headers["Cookie"]})
        self.assertEqual(status, 200)
        self.assertIn(ops_view.PROBLEM_ROWS.format(n=1), html)
        loc = self.feed.notes_view().location
        url = summary.record_url("https://demo.feishu.cn", loc["app_token"], loc["table_id"], "recX1")
        self.assertTrue(url.startswith("https://demo.feishu.cn/base/"), url)
        self.assertIn(f"<a href='{ops_view._e(url)}' target=_blank rel='noopener noreferrer'>去飞书这一行</a>", html)

    def test_writes_need_a_session_and_the_csrf_header(self):
        payload = {"kind": "节点", "code": "DEMO", "day": "2026-12-20", "text": "示例节点"}
        self.assertEqual(self._post("add", payload, {"Content-Type": "application/json"})[0], 401)
        _, _, headers = self._login()
        no_csrf = dict(headers)
        no_csrf.pop(panel.CSRF_HEADER)
        self.assertEqual(self._post("add", payload, no_csrf)[0], 403)
        self.assertEqual(self._post("upload", {"kind": "方向"}, no_csrf)[0], 403)
        self.assertEqual(self._post("delete", {"record_id": "recN1"}, no_csrf)[0], 403)
        self.assertEqual((self.table.created, self.table.deleted), ([], []))
        status, body = self._post("add", payload, headers)
        self.assertEqual((status, body["ok"]), (200, True))
        self.assertEqual(len(self.table.created), 1)

    def test_bad_form_is_400_with_a_sentence(self):
        _, _, headers = self._login()
        status, body = self._post("add", {"kind": "节点", "code": "NOPE", "day": "2026-12-20", "text": "x"}, headers)
        self.assertEqual(status, 400)
        self.assertIn("面板上没有", body["error"])
        self.assertEqual(self._post("add", b"[1]", headers)[0], 400)
        self.assertEqual(self._post("add", b"not json", headers)[0], 400)

    def test_only_upload_gets_the_big_body(self):
        _, _, headers = self._login()
        data = base64.b64encode(b"x" * 200_000).decode()
        status, body = self._post("upload", {"kind": "知识", "code": "DEMO", "day": "2026-12-11", "note": "",
                                             "filename": "资料.md", "content_b64": data}, headers)
        self.assertEqual(status, 200, body)
        self.assertEqual(len(self.desk.calls), 1)
        status, _ = self._post("add", {"kind": "节点", "code": "DEMO", "day": "2026-12-20", "text": "x" * 100_000},
                               headers)
        self.assertEqual(status, 413)

    def test_row_failure_is_502_and_the_desk_is_not_called(self):
        from xhsearch import feishu
        _, _, headers = self._login()
        self.table.fail["batch_create"] = feishu.FeishuError(91403, "Forbidden")
        status, body = self._post("upload", {"kind": "方向", "code": "DEMO", "day": "2026-12-11", "note": "说明",
                                             "paste": "粘贴的字"}, headers)
        self.assertEqual(status, 502)
        self.assertIn("没写进", body["error"])
        self.assertEqual(self.desk.calls, [])

    def test_file_redirects_to_feishu_or_says_it_cannot(self):
        _, _, headers = self._login()
        cookie = {"Cookie": headers["Cookie"]}
        status, _, got = self._call("/ops/file?record=recF1&i=0", headers=cookie, follow=False)
        self.assertEqual((status, got.get("Location")), (302, DOWNLOAD))
        for path in ("/ops/file?record=recNOPE&i=0", "/ops/file?record=recF1&i=9", "/ops/file?record=recF1&i=x"):
            status, html, _ = self._call(path, headers=cookie, follow=False)
            self.assertEqual(status, 404)
            self.assertIn("原文件暂时打不开，去飞书表里看", html)
        self.table.url = "https://evil.example.com/x"
        status, _, got = self._call("/ops/file?record=recF1&i=0", headers=cookie, follow=False)
        self.assertEqual((status, got.get("Location")), (404, None))

    def test_without_a_registry_the_page_says_so_and_writes_are_refused(self):
        self.server.deps.manual = None
        self.server.deps.ops = None
        _, _, headers = self._login()
        status, html, _ = self._call("/ops", headers={"Cookie": headers["Cookie"]})
        self.assertEqual(status, 200)
        self.assertIn("没开：面板还没接上飞书里的登记表", html)
        self.assertNotIn("FEISHU_REGISTRY", html, "页面上不写程序变量名，只说找技术配")
        status, body = self._post("add", {"kind": "节点"}, headers)
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "运营面板没开：面板还没接上飞书里的登记表，截图发 owner")
        self.assertNotIn("FEISHU_REGISTRY", body["error"], "回给页面的那句也不写程序变量名")

    def test_desk_code_route_needs_a_session_and_csrf_and_is_remembered(self):
        payload = {"code": "DEMO2", "desk_code": "DEMO"}
        self.assertEqual(self._post("desk_code", payload, {"Content-Type": "application/json"})[0], 401)
        _, _, headers = self._login()
        no_csrf = dict(headers)
        no_csrf.pop(panel.CSRF_HEADER)
        self.assertEqual(self._post("desk_code", payload, no_csrf)[0], 403)
        self.assertEqual(self.feed.settings.writes, [])
        status, body = self._post("desk_code", {"code": "DEMO2", "desk_code": "NOPE"}, headers)
        self.assertEqual(status, 400)
        self.assertIn("写作台的代号表里没有「NOPE」", body["error"])
        status, body = self._post("desk_code", payload, headers)
        self.assertEqual((status, body), (200, {"ok": True, "message": "对上了：DEMO"}))
        self.assertEqual(self.feed.settings.value, {"DEMO2": "DEMO"})
        status, html, _ = self._call("/ops", headers={"Cookie": headers["Cookie"]})
        self.assertEqual(status, 200)
        demo2 = html[html.index("<h2 id='p-DEMO2'>"):]
        self.assertIn("<p class='mn-line'>写作台：DEMO · 背景卡给写作台里的「DEMO_示例项目」整理</p>", demo2)
        self.assertIn(">解除</button>", demo2)

    # —— AI 找节点和指标（POST /api/ops/draft、/api/ops/add_many）——

    def _with_ai(self, *replies):
        from tests.test_ops_ai import DOCX, Clock, FakeAI
        self.table.files["boxOLD1"] = DOCX
        self.ai = FakeAI(*replies)
        self.ai_logs = []
        drafts = ops_ai.Drafts("sk-demo", opener=self.ai, wall=Clock())
        self.server.deps.ops = ops.Ops(self.feed, lambda: FakeWorkspace(self.table), self.desk,
                                       log=self.ai_logs.append, ai=drafts)

    def test_draft_and_add_many_need_a_session_and_the_csrf_header(self):
        self._with_ai()
        draft = {"record": "recF1", "i": 0}
        many = {"code": "DEMO", "items": [{"kind": "节点", "day": "2026-12-20", "text": "示例节点"}]}
        for action, payload in (("draft", draft), ("add_many", many)):
            with self.subTest(action=action):
                self.assertEqual(self._post(action, payload, {"Content-Type": "application/json"})[0], 401)
                _, _, headers = self._login()
                no_csrf = dict(headers)
                no_csrf.pop(panel.CSRF_HEADER)
                self.assertEqual(self._post(action, payload, no_csrf)[0], 403)
        self.assertEqual((self.ai.requests, self.table.downloads, self.table.created), ([], [], []))

    def test_draft_over_http(self):
        self._with_ai()
        _, _, headers = self._login()
        status, body = self._post("draft", {"record": "recF1", "i": 0}, headers)
        self.assertEqual((status, body["status"]), (200, "ok"), body)
        self.assertEqual(set(body), {"status", "nodes", "metrics", "dropped", "truncated", "cached", "message"})
        self.assertEqual(len(self.ai.requests), 1)
        self.assertEqual(self.table.created, [], "读草稿不写表")
        status, body = self._post("draft", {"record": "recN1", "i": 0}, headers)
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], ops.DRAFT_NOT_FILE)

    def test_draft_model_failure_is_200_with_a_sentence(self):
        from tests.test_ops_ai import http_error
        self._with_ai(http_error(500))
        _, _, headers = self._login()
        status, body = self._post("draft", {"record": "recF1", "i": 0}, headers)
        self.assertEqual((status, body), (200, {"status": "error", "message": "AI 那边这次出错了（500）：过一会儿再试一次"}))
        self._with_ai(b"not json")
        status, body = self._post("draft", {"record": "recF1", "i": 0}, headers)
        self.assertEqual((status, body["status"]), (200, "error"))

    def test_draft_without_a_key_is_unavailable(self):
        _, _, headers = self._login()
        status, body = self._post("draft", {"record": "recF1", "i": 0}, headers)
        self.assertEqual((status, body), (200, {"status": "unavailable", "message": ops_ai.AI_OFF}))
        self.assertEqual(self.table.downloads, [])

    def test_add_many_over_http(self):
        self._with_ai()
        _, _, headers = self._login()
        node = {"kind": "节点", "day": "2026-12-20", "text": "示例节点"}
        metric = {"kind": "指标", "day": "2026-12-31", "text": "爆贴（原话：爆文）", "target": "10 篇"}
        status, body = self._post("add_many", {"code": "DEMO", "items": [node, metric]}, headers)
        self.assertEqual((status, body["ok"], body["saved"]), (200, True, 2), body)
        self.assertEqual(len(self.table.created), 2)
        self.assertEqual(self.feed.reloads, [False], "存完重读一次表")
        status, body = self._post("add_many", {"code": "DEMO", "items": [node] * 31}, headers)
        self.assertEqual(status, 400)
        self.assertNotIn("results", body)
        status, body = self._post("add_many", {"code": "DEMO", "items": [node, dict(metric, day="")]}, headers)
        self.assertEqual(status, 400)
        self.assertEqual(body["results"], [{"saved": False}, {"saved": False, "error": ops.BATCH_NO_DEADLINE}])
        self.assertEqual(len(self.table.created), 2, "有一条不对：一条都不写")

    def test_add_many_partial_failure_is_200_not_ok(self):
        from tests.test_ops_ai import FlakyTable
        self.table = FlakyTable(fail_from=2)
        self._with_ai()
        _, _, headers = self._login()
        node = {"kind": "节点", "day": "2026-12-20", "text": "示例节点"}
        status, body = self._post("add_many", {"code": "DEMO", "items": [node, dict(node, text="示例节点二")]}, headers)
        self.assertEqual((status, body["ok"], body["saved"]), (200, False, 1))
        self.assertEqual(body["results"][0], {"saved": True})
        self.assertFalse(body["results"][1]["saved"])

    def test_upload_offers_the_draft_and_the_page_has_the_button_only_with_ai(self):
        _, _, headers = self._login()
        cookie = {"Cookie": headers["Cookie"]}
        status, html, _ = self._call("/ops", headers=cookie)
        self.assertNotIn("<template id=opsDraftTpl>", html)
        payload = {"kind": "知识", "code": "DEMO", "day": "2026-12-11", "note": "", "filename": "资料.md",
                   "content_b64": base64.b64encode(b"# a").decode()}
        status, body = self._post("upload", payload, headers)
        self.assertEqual(status, 200)
        self.assertNotIn("draft", body)
        self._with_ai()
        status, html, _ = self._call("/ops", headers=cookie)
        self.assertIn("<template id=opsDraftTpl>", html)
        self.assertIn(f"data-ops-draft='recF1' data-i=0 title='{ops_view.DRAFT_WHAT}'>AI 找节点和指标</button>", html)
        status, body = self._post("upload", payload, headers)
        self.assertEqual((status, body["draft"]), (200, {"record": "recNEW", "i": 0}))
        self.assertEqual(self.ai.requests, [], "传完不自动读：人点了才调")

    def test_desk_token_is_a_secret(self):
        found = panel._secrets({"OPS_DESK_TOKEN": "desk-token-demo-0000000000000000"})
        self.assertIn("desk-token-demo-0000000000000000", found)

    def test_login_targets_include_ops_only_as_a_constant(self):
        self.assertIn("/ops", panel.LOGIN_TARGETS)
        status, location, _ = self._login("/ops/file?record=x")
        self.assertEqual((status, location), (303, "/"))


if __name__ == "__main__":
    unittest.main()
