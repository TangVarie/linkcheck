"""「项目要事」表接进面板服务（飞轮更新第 1 步）：建表那条路（POST /api/projects/notes_table）、监控面板
「搜索指数」那一块下面的那一小块；第 2、3 步起策略面板读它：表没建时 /strategy、/api/strategy 和加它以前逐字节一样，
填了只多页头那一句、项目条下面那一格（进度、方向和知识几天前）、块④上面的方向、块④下面的折叠、清单③的本周方向、
「复制小结」那两句和几个 JSON 键；空着、读挂了、算挂了各只多一句灰字（页面上一句、小结里一句）。

和 tests/test_manual_panel.py 一个做法：真起一个本机 HTTP 服务，Projects 用真的那个类，只把飞书换成假的；
transport._perform 换成一调就报错的，哪一步漏了假的就在这里炸，不会真去连飞书。
"""

import json
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from xhsearch import feishu, manual_numbers, milestones, panel, panel_view, summary, transport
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

    def _page(self, headers, path="/monitor"):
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
        self.assertIn("先建上面的「搜索指数」表，这张才能建。", block)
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

    def _post_ops(self, action, headers):
        return self._call(f"/api/ops/{action}", data=b"{}", headers=headers, method="POST")

    def test_ops_builds_both_tables_with_one_button(self):
        """运营面板「两张表一起建」（12-13 夜，UI-36）：POST /api/ops/tables_create 先照监控面板建「搜索指数」表、
        按「新建的表给谁开权限」开一次权限，再在同一个多维表格里建「项目要事」，不再开权限；再点一次什么都不多建。"""
        self.assertEqual(self._post_ops("tables_create", {})[0], 401)
        headers = self._login()
        no_csrf = {k: v for k, v in headers.items() if k != panel.CSRF_HEADER}
        self.assertEqual(self._post_ops("tables_create", no_csrf)[0], 403)
        self.assertEqual(self.workspace.events, [])
        status, body = self._post_ops("tables_create", headers)
        self.assertEqual(status, 200, body)
        result = json.loads(body)
        self.assertEqual(result["message"], "两张表建好了。")
        self.assertIs(result["stay"], False)
        self.assertEqual((result["index"]["state"], result["notes"]["state"]), ("created", "created"))
        self.assertNotIn("location", result["index"], "app_token 不进浏览器")
        self.assertNotIn("location", result["notes"])
        self.assertEqual(len(self.workspace.bases), 1)
        app = self.workspace.bases[0]
        self.assertEqual([t["name"] for t in self.workspace.tables[app]], ["数据表", "搜索指数", "项目要事"])
        self.assertEqual(self.workspace.members, [(app, "openchat", CHAT, "edit")], "只按设置开了一次")
        status, body = self._post_ops("tables_create", headers)
        result = json.loads(body)
        self.assertEqual((status, result["index"]["state"], result["notes"]["state"]), (200, "exists", "exists"))
        self.assertEqual(len(self.workspace.bases), 1)
        self.assertEqual(len(self.workspace.tables[app]), 3)
        self.assertEqual(len(self.workspace.members), 1, "再点不再开权限、不再发通知")

    def test_ops_both_tables_reply_names_permissions_that_did_not_open(self):
        self.workspace.fail_members = {CHAT}
        headers = self._login()
        status, body = self._post_ops("tables_create", headers)
        self.assertEqual(status, 200, body)
        message = json.loads(body)["message"]
        self.assertIs(json.loads(body)["stay"], True, "没开成的那句不淡出")
        self.assertTrue(message.startswith("两张表建好了。这几处权限没开成，去飞书这个多维表格的「分享」里手动加："),
                        message)
        names = [t["name"] for t in self.workspace.tables[self.workspace.bases[0]]]
        self.assertEqual(names, ["数据表", "搜索指数", "项目要事"], "权限没开成也照样建「项目要事」")

    def test_ops_both_tables_half_built_still_names_permissions(self):
        """第二步（「项目要事」）没成：回的错误前面接上第一步的结果，没开成的权限照样点名（那个多维表格记上「开过」以后
        不会再开、不会再说）；再点一次只补建「项目要事」，不再开权限。"""
        self.workspace.fail_members = {CHAT}
        real = self.workspace.create_table

        def create_table(app, name, fields, **kwargs):
            if name == manual_numbers.NOTES_TABLE:
                raise feishu.FeishuError(1254290, "TooManyRequest")
            return real(app, name, fields, **kwargs)

        self.workspace.create_table = create_table
        headers = self._login()
        status, body = self._post_ops("tables_create", headers)
        self.assertEqual(status, 400, body)
        result = json.loads(body)
        self.assertEqual(result["error"],
                         "「搜索指数」表建好了。这几处权限没开成，去飞书这个多维表格的「分享」里手动加："
                         + result["share_failures"][0] + "。「项目要事」表没建成：TooManyRequest。"
                         "再点一次「两张表一起建」只补建这一张，不再开权限、不再发通知。")
        self.assertIn(CHAT, result["share_failures"][0])
        self.assertEqual((result["stay"], result["code"]), (True, 1254290))
        app = self.workspace.bases[0]
        self.assertEqual([t["name"] for t in self.workspace.tables[app]], ["数据表", "搜索指数"])
        tries = len([e for e in self.workspace.events if e[0] == "add_member"])
        self.workspace.create_table = real
        status, body = self._post_ops("tables_create", headers)
        result = json.loads(body)
        self.assertEqual((status, result["index"]["state"], result["notes"]["state"]), (200, "exists", "created"))
        self.assertEqual(result["message"], "「项目要事」表建好了（「搜索指数」表之前已经有了）。",
                         "第二次只建了「项目要事」：不说两张都建好了")
        self.assertEqual(len([e for e in self.workspace.events if e[0] == "add_member"]), tries, "再点不再开权限")

    def test_ops_both_tables_half_built_without_permission_trouble(self):
        real = self.workspace.create_table

        def create_table(app, name, fields, **kwargs):
            if name == manual_numbers.NOTES_TABLE:
                raise RuntimeError("连接断了")
            return real(app, name, fields, **kwargs)

        self.workspace.create_table = create_table
        status, body = self._post_ops("tables_create", self._login())
        result = json.loads(body)
        self.assertEqual(status, 500, "状态码照第二步原来的翻")
        self.assertEqual(result["error"], "「搜索指数」表建好了。「项目要事」表没建成：RuntimeError: 连接断了。"
                                          "再点一次「两张表一起建」只补建这一张，不再开权限、不再发通知。")
        self.assertEqual(result["share_failures"], [])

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

    def _strategy(self, cookie):
        with mock.patch.object(panel, "datetime", FrozenDatetime):
            return self._call("/strategy", headers=cookie), self._call("/api/strategy", headers=cookie)

    def _before_notes(self, cookie):
        """加「项目要事」以前的样子：Feed 没有 notes_view（第 1 步以前的 Feed、测试里只带 view() 的假 Feed 都这样）。"""
        with mock.patch.object(manual_numbers.Feed, "notes_view", None):
            return self._strategy(cookie)

    def _with_rows(self, headers, rows):
        self._post("manual_table", headers)
        self._run_jobs()
        self._post("notes_table", headers)
        app = self.workspace.bases[0]
        table_id = json.loads(self.store.values[manual_numbers.NOTES_KEY])["table_id"]
        table = self.workspace.table(app, table_id)
        table.rows = rows
        self._run_jobs()
        return table

    def test_the_strategy_page_is_byte_identical_while_the_table_is_missing(self):
        headers = self._login()
        cookie = {"Cookie": headers["Cookie"]}
        self._post("manual_table", headers)
        self._run_jobs()
        page, api = self._strategy(cookie)
        self.assertEqual(page[0], 200)
        self.assertEqual(api[0], 200)
        self.assertEqual(self.feed.notes_view().state, "missing")
        self.assertEqual((page, api), self._before_notes(cookie), "/strategy、/api/strategy 逐字节一样")
        self.assertNotIn("项目要事", page[1])
        self.assertNotIn("14 天内要到的", page[1])
        self.assertNotIn("本周方向", page[1])
        self.assertNotIn("最近 14 天的发现和知识", page[1])
        out = json.loads(api[1])
        for key in ("notes_head", "notes_directions", "notes_recent"):
            self.assertNotIn(key, out)

    def test_rows_add_the_lines_and_json_keys_only(self):
        headers = self._login()
        cookie = {"Cookie": headers["Cookie"]}
        self._with_rows(headers, [
            row(1), row(2, 类别="指标", 内容="爆贴", 目标="10", 日期="12-31"),
            row(3, 类别="方向", 内容="示例方向甲", 日期="12-08"), row(4, 类别=None),
            row(5, 类别="发现", 内容="示例发现一", 日期="12-07", 链接="https://demo.example.cn/a")])
        self.assertEqual(self.feed.notes_view().row_count, 5)
        (status, html), (_, body) = self._strategy(cookie)
        (_, before_html), (_, before_body) = self._before_notes(cookie)
        self.assertEqual(status, 200)
        # 「复制小结」：「今天要你定的」后面紧跟两句（这一刻是北京时间 12-08）。
        summary_text = "\n14 天内要到的：12-20 · DEMO · 示例节点一 · 剩 12 天\n本周方向：DEMO 示例方向甲"
        head = ("<div class=strat-answer>14 天内要到的：<ul class=strat-due><li>12-20 · DEMO · 示例节点一 · 剩 12 天"
                "</li></ul></div>")
        # 项目条 DEMO_phase1 那一行下面多一格：进度（假的登记表里没设执行期，只说一句、不写 0），再起一行方向、知识。
        progress = ("<tr><td colspan=8>下个节点 12-20 示例节点一（剩 12 天） · 没设执行期，进度算不了"
                    "<br>方向 今天 · <span class=bad>知识 没写过</span></td></tr>")
        block = "<p class=pc-do>本周方向（12-08）：示例方向甲</p>"
        comment = "<p class=strat-dy><b>DEMO</b> 本周方向（12-08）：示例方向甲</p>"
        for piece in (summary_text, head, progress, block, comment):
            self.assertEqual(html.count(piece), 1, piece)
        self.assertLess(html.index("<h2 id=s-direction>"), html.index(block))
        self.assertLess(html.index("<h2 id=s-cmt>"), html.index(comment))
        title = "<span class=fold-t>最近 14 天的发现和知识 <b>1</b> 条</span>"
        start = html.rindex("<details class=fold>", 0, html.index(title))
        end = html.index("</details>", start) + len("</details>")
        fold = html[start:end]
        self.assertIn("<li>12-07 · DEMO · 发现 · 示例发现一 · <a href='https://demo.example.cn/a' target=_blank "
                      "rel='noopener noreferrer'>打开</a></li>", fold)
        self.assertLess(html.index("<h2 id=s-direction>"), start)
        self.assertLess(end, html.index("<h2 id=s-self>"))
        rest = html[:start] + html[end:]
        for piece in (summary_text, head, progress, block, comment):
            rest = rest.replace(piece, "")
        self.assertEqual(rest, before_html, "除了这几处，页面一个字不变")
        out, before = json.loads(body), json.loads(before_body)
        notes_head = out.pop("notes_head")
        self.assertEqual((notes_head["state"], notes_head["days"]), ("ready", 14))
        self.assertEqual([(i["code"], i["date"], i["kind"], i["days_left"]) for i in notes_head["items"]],
                         [("DEMO", "2026-12-20", "node", 12)])
        self.assertEqual(out.pop("notes_directions"), [
            {"code": "DEMO", "direction": {"date": "2026-12-08", "text": "示例方向甲", "link": ""}, "previous": None,
             "direction_days": 0, "direction_stale": False, "knowledge_days": None, "knowledge_stale": True}])
        self.assertEqual(out.pop("notes_recent"), {"days": 14, "items": [
            {"date": "2026-12-07", "code": "DEMO", "kind": "发现", "text": "示例发现一",
             "link": "https://demo.example.cn/a"}]})
        for line in out["projects"]:
            self.assertIn("progress", line)
            line.pop("progress")
        self.assertEqual(out, before, "别的键一个不动")

    def test_an_empty_table_is_one_grey_line(self):
        headers = self._login()
        cookie = {"Cookie": headers["Cookie"]}
        self._with_rows(headers, [])
        (_, html), (_, body) = self._strategy(cookie)
        (_, before_html), _ = self._before_notes(cookie)
        self.assertEqual(html.count("项目要事"), 2, "页面上一句，「复制小结」里一句")
        self.assertNotIn("14 天内要到的", html)
        self.assertNotIn("没写过", html, "表空着不逐个项目标红")
        out = json.loads(body)
        self.assertEqual(out["notes_head"], {"state": "empty", "days": 14, "items": []})
        self.assertEqual((out["notes_directions"], out["notes_recent"]), ([], {"days": 14, "items": []}))
        self.assertIn("<p class=sub>项目要事表还空着</p><div class='tablewrap strat-wrap'>", html, "项目条正上面")
        # 12-13 夜复核：表建好了、一行没填（第一次用）时块④下面多一行灰字说新发现记在哪（没有折叠）。
        where = ("<p class=foot-note>最近 14 天的发现和知识：还没有。有新发现：发给运营，在运营面板这个项目的"
                 "「策略记的发现」里加；加完过一两分钟刷新这一页就能看到。</p>")
        self.assertEqual(html.count(where), 1)
        self.assertEqual(html.replace("<p class=sub>项目要事表还空着</p>", "").replace("\n项目要事表还空着", "")
                         .replace(where, ""), before_html)

    def test_a_read_error_is_one_grey_line(self):
        headers = self._login()
        cookie = {"Cookie": headers["Cookie"]}
        table = self._with_rows(headers, [row(1)])
        table.fail = feishu.FeishuError(1254000, "WrongRequestBody")
        table.meta = None                  # 列读不到 = 当没缺：照原来的错报（不是「缺了列」那一种）
        self.feed.prime(force=True)
        self._run_jobs()
        self.assertTrue(self.feed.notes_view().error)
        (_, html), (_, body) = self._strategy(cookie)
        (_, before_html), _ = self._before_notes(cookie)
        grey = "<p class=strat-answer><span class=muted>项目要事这次没读到</span></p>"
        self.assertEqual(html.replace(grey, "").replace("\n项目要事这次没读到", ""), before_html,
                         "页面上一句灰字，「复制小结」里同一句")
        self.assertNotIn("示例节点一", html, "读挂了不摆上一趟的行")
        out = json.loads(body)
        self.assertEqual(out["notes_head"], {"state": "error", "days": 14, "items": []})
        self.assertEqual((out["notes_directions"], out["notes_recent"]), ([], {"days": 14, "items": []}))

    def test_a_failure_logs_only_the_class_name(self):
        headers = self._login()
        cookie = {"Cookie": headers["Cookie"]}
        self._with_rows(headers, [row(1)])
        logged = []
        with mock.patch.object(panel.PanelHandler, "log_message",
                               lambda self, fmt, *args: logged.append(fmt % args)), \
                mock.patch.object(milestones, "build", side_effect=ValueError("示例节点一")):
            (_, html), (_, body) = self._strategy(cookie)
        self.assertIn("<p class=strat-answer><span class=muted>项目要事这次没算出来</span></p>", html)
        self.assertIn("\n项目要事这次没算出来\n", html, "「复制小结」里同一句")
        out = json.loads(body)
        self.assertEqual(out["notes_head"], {"state": "failed", "days": 14, "items": []})
        self.assertEqual((out["notes_directions"], out["notes_recent"]), ([], {"days": 14, "items": []}))
        notes_logs = [line for line in logged if "项目要事" in line]
        self.assertEqual(len(notes_logs), 2, logged)
        self.assertTrue(all(line.endswith("ValueError") for line in notes_logs), notes_logs)
        self.assertFalse(any("示例节点一" in line for line in logged))


class TestScript(unittest.TestCase):
    def test_the_button_posts_to_notes_table_and_never_promises_a_notice(self):
        script = panel_view._SCRIPT
        self.assertIn('document.querySelectorAll("button[data-notes-create]")', script)
        self.assertIn('post("notes_table", {})', script)
        start = script.index("var notesAsk")
        asks = script[start:script.index("};", start)]
        self.assertIn("不另建一个", asks)
        self.assertNotIn("base", asks, "确认框里不露 base（12-12 界面小改）")
        self.assertIn("群里不会收到通知", asks)
        self.assertNotIn("会收到一条飞书通知", asks)


if __name__ == "__main__":
    unittest.main()
