"""工作台首页（/，owner 2026-12-11）：三个面板分开、不互相跳，统一从这一页进。

* 路径：/ 是首页，监控面板挪到 /monitor（`_page()` 原样），/ops、/strategy 不变；没登录都给登录页，
  `next` 只认 LOGIN_TARGETS 里的常量，乱写的回 /。
* 首页：三张卡、三个链接各一个，卡下面一行「常用页：流量看板 · 数据大库 · 素人发帖」（owner 12-13 批的放宽）；
  不读飞书、不读写作台、不摆数（假 deps 一个都没被调）。
* 标题：PANEL_PORTAL_TITLE 没设是「系统工作台」，设了就用它（转义、最多 30 个字）；登录页的大标题也是它。
* 不互通：监控、策略、运营三页各自只有一个回 / 的「工作台」，没有指向另外两个面板的链接。从策略面板点进
  流量看板 / 数据大库（via=strategy）时，那两页顶栏是「工作台 · 回策略面板 · 流量看板 · 数据大库」，点不进监控面板。

真起一个本机 HTTP 服务；「项目要事」表、写作台都是 tests/test_ops.py 里的假的。不连任何网络。
"""

import re
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from xhsearch import ops, panel, panel_view, summary, transport
from tests.test_ops import ROWS, FakeDesk, FakeFeed, FakeTable, FakeWorkspace, snap

GOOD_PASSWORD = "correct horse battery staple"
TITLE_HTML = "<b>测试台</b>"


def no_network(*_args, **_kwargs):
    raise AssertionError("测试不连网络：哪里漏了假的")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def top_bar(html: str) -> str:
    start = html.index("<div class=top>")
    return html[start:html.index("<div class=content", start)]


class TestPortalTitle(unittest.TestCase):
    def test_default_trim_and_cut(self):
        self.assertEqual(panel_view.portal_title(None), "系统工作台")
        self.assertEqual(panel_view.portal_title("   "), "系统工作台")
        self.assertEqual(panel_view.portal_title("  DEMO  工作台 \n"), "DEMO 工作台")
        long = "台" * 40
        self.assertEqual(panel_view.portal_title(long), "台" * panel_view.PORTAL_TITLE_MAX)
        self.assertEqual(panel_view.PORTAL_TITLE_MAX, 30)

    def test_config_reads_the_optional_variable(self):
        base = {"PANEL_PASSWORD": "a-long-enough-password"}
        self.assertEqual(panel.PanelConfig.from_env(base).portal_title, "系统工作台")
        self.assertEqual(panel.PanelConfig.from_env({**base, "PANEL_PORTAL_TITLE": ""}).portal_title, "系统工作台")
        got = panel.PanelConfig.from_env({**base, "PANEL_PORTAL_TITLE": f" {TITLE_HTML} "}).portal_title
        self.assertEqual(got, TITLE_HTML)
        cut = panel.PanelConfig.from_env({**base, "PANEL_PORTAL_TITLE": "测" * 31}).portal_title
        self.assertEqual(cut, "测" * 30)

    def test_card_paths_are_the_panel_constants(self):
        self.assertEqual([c[0] for c in panel_view.PORTAL_CARDS],
                         [panel.MONITOR_PATH, panel.OPS_PATH, panel.STRATEGY_PATH])
        self.assertEqual([c[1] for c in panel_view.PORTAL_CARDS], ["监控面板", "运营面板", "策略面板"])
        self.assertEqual(panel.MONITOR_PATH, "/monitor")
        self.assertIn(panel.MONITOR_PATH, panel.LOGIN_TARGETS)
        self.assertIn(panel.OPS_PATH, panel.LOGIN_TARGETS)


class TestPortalPage(unittest.TestCase):
    """只测渲染：panel_view.portal_page / login_page。"""

    def test_three_cards_in_order_and_nothing_else_to_click(self):
        html = panel_view.portal_page()
        self.assertIn("<title>系统工作台</title>", html)
        self.assertIn("<p class=eb>内部，勿外发</p><h1>系统工作台</h1>", html)
        cards = re.findall(r"<a class=card href='([^']+)'><h3>([^<]+)<span class=go aria-hidden=true>→</span></h3>"
                           r"<p class=who>([^<]+)</p><p>([^<]+)</p></a>", html)
        # 12-14 前界面小改：每张卡写「给谁 + 来做什么」，不写功能清单，也不写「交给后台 AI」。
        # 12-13 夜：监控卡「给谁」带上执行（按建议，执行看监控面板「要人管的行」里标着「已转交执行」的行），不加第四张卡；
        # 策略卡写「在冒头」（和策略面板块①一个说法，「在起量」不再出现）。
        self.assertEqual(cards, [
            ("/monitor", "监控面板", "给监控投流、执行",
             "看哪些帖子出了问题要人管、排队刷新；每周一贴搜索指数；看余额还够跑几天。"),
            ("/ops", "运营面板", "给运营",
             "记甲方给的节点和指标；传会上定的方向、甲方给的资料，写作台把它们整理成写手用的背景卡。"),
            ("/strategy", "策略面板", "给策略",
             "看这一期做出来没有、哪个方向在冒头、爆贴之后搜索动没动。只看，不改。"),
        ])
        self.assertNotIn("在起量", html)
        for word in ("后台", "AI", "要人管的行"):
            self.assertNotIn(word, "".join(c[3] for c in cards))
        # 三张卡，再加卡下面一行「常用页」三个子页（owner 12-13 批的放宽），别的没有链接。
        self.assertEqual(len(re.findall(r"<a\b", html)), 6, "三张卡 + 常用页三个")
        # 流量看板最下面能填执行期，所以不能说「不改东西」（12-13 夜）。
        self.assertIn("<p class=portal-more>常用页：<a href='/board'>流量看板</a> · <a href='/data'>数据大库</a>"
                      " · <a href='/people'>素人发帖</a><span class=muted>（只看数；流量看板最下面能填执行期）</span></p>",
                      html)
        self.assertNotIn("不改东西", html)
        self.assertLess(html.index("<div class='grid portal-cards'>"), html.index("<p class=portal-more>"),
                        "常用页在三张卡下面")
        top = top_bar(html)
        self.assertIn("id=themeBtn", top)
        self.assertIn("<form method=post action=/logout><button type=submit class='sm ghost'>退出</button></form>",
                      top)
        self.assertEqual(html.count("id=themeBtn"), 1)
        self.assertIn('<body data-csrf="">', html, "这一页没有要 CSRF 的请求")
        # 脚本借流量看板那几页的（深浅开关；改执行期那一段只认 #bdPeriods，这一页没有它，不发请求）。
        self.assertNotIn("id=bdPeriods", html)
        self.assertNotIn("<form method=post action=/api", html)

    def test_cards_stack_on_phones_and_use_the_existing_palette(self):
        html = panel_view.portal_page()
        self.assertIn("<div class='grid portal-cards'>", html)
        self.assertIn("<div class='main portal'>", html)
        self.assertIn(".portal h1{font-family:var(--f-sans)}", panel_view._STYLE,
                      "标题用系统黑体（变量里的字不一定在显示字体子集里）")
        css = re.sub(r"/\*.*?\*/", "", panel_view._STYLE, flags=re.S)
        narrow = re.search(r"@media \(max-width:900px\)\{(.*?)\n\}", css, re.S).group(1)
        self.assertIn(".grid{grid-template-columns:minmax(0,1fr)}", narrow, "窄屏一列：三张卡竖排")
        rules = "".join(decls for sel, decls in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
                        if "a.card" in sel or "portal-cards" in sel)
        self.assertTrue(rules)
        self.assertNotRegex(rules, r"#[0-9A-Fa-f]{3,8}\b", "不新造颜色，只用现有变量")
        # 宽屏三张卡等分一整行；窄屏这一条要被压回一列（.portal-cards 写在 .grid 那条窄屏规则后面，得自己再压一次）。
        self.assertIn(".portal-cards{grid-template-columns:repeat(3,minmax(0,1fr));", css)
        self.assertRegex(css, r"@media \(max-width:900px\)\{\s*\.portal-cards\{grid-template-columns:minmax\(0,1fr\)\}")
        self.assertLess(css.index(".portal-cards{grid-template-columns:repeat(3"),
                        css.index(".portal-cards{grid-template-columns:minmax(0,1fr)}"))
        # 卡名不画下划线（整张卡都能点，不该像一条普通文字链），后面跟一个「→」。
        self.assertNotIn("text-decoration:underline", rules)

    def test_title_is_escaped_and_cut(self):
        html = panel_view.portal_page(title=TITLE_HTML)
        self.assertIn("<h1>&lt;b&gt;测试台&lt;/b&gt;</h1>", html)
        self.assertIn("<title>&lt;b&gt;测试台&lt;/b&gt;</title>", html)
        self.assertNotIn(TITLE_HTML, html)
        long = panel_view.portal_page(title="长" * 45)
        self.assertIn(f"<h1>{'长' * 30}</h1>", long)
        self.assertNotIn("长" * 31, long)

    def test_login_page_uses_the_portal_title(self):
        html = panel_view.login_page("")
        self.assertIn("<h1>系统工作台</h1>", html)
        self.assertIn("<title>系统工作台</title>", html)
        self.assertIn("<p class=muted>监控 · 运营 · 策略</p>", html)
        self.assertIn("<p class=say><span>三个面板各管各的，</span><span>从这里进。</span></p>", html)
        # 口令框上面有看得见的「口令」（2026-12-13，以前只给读屏）。
        self.assertIn("<label class=login-lbl for=loginPassword>口令</label>", html)
        self.assertNotIn("class=sr-only for=loginPassword", html)
        self.assertNotIn("面板负责发现", html)
        self.assertNotIn("内容监控面板", html)
        mine = panel_view.login_page("", next_path="/monitor", title=TITLE_HTML)
        self.assertIn("<h1>&lt;b&gt;测试台&lt;/b&gt;</h1>", mine)
        self.assertNotIn(TITLE_HTML, mine)
        self.assertIn("name=next value='/monitor'", mine)


class TestPortalOverHttp(unittest.TestCase):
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
        self.config.portal_title = panel_view.PORTAL_TITLE
        self.feed = FakeFeed(snap(ROWS))
        self.server.deps.manual = self.feed
        self.server.deps.ops = ops.Ops(self.feed, lambda: FakeWorkspace(FakeTable()), FakeDesk(),
                                       log=lambda *_: None)

    def _call(self, path, *, data=None, headers=None, follow=True):
        req = urllib.request.Request(f"http://localhost:{self.port}{path}", data=data, headers=headers or {})
        opener = urllib.request.build_opener() if follow else urllib.request.build_opener(NoRedirect)
        try:
            resp = opener.open(req, timeout=5)
            return resp.status, resp.read().decode("utf-8", "replace"), resp.headers
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace"), exc.headers

    def _login(self, next_path=b""):
        data = b"password=" + GOOD_PASSWORD.replace(" ", "+").encode()
        if next_path:
            data += b"&next=" + next_path
        status, _, headers = self._call("/login", data=data, follow=False)
        cookie = headers.get("Set-Cookie") or ""
        token = cookie.split("=", 1)[1].split(";")[0]
        return status, headers.get("Location"), {"Cookie": f"{panel.COOKIE_NAME}={token}"}

    # —— 没登录 ——

    def test_root_without_a_session_is_the_login_page(self):
        status, html, _ = self._call("/")
        self.assertEqual(status, 200)
        self.assertIn("<form method=post action=/login>", html)
        self.assertNotIn("name=next", html, "回首页不用带 next")
        self.assertNotIn("<a class=card", html)
        self.assertIn("<h1>系统工作台</h1>", html)

    def test_panels_without_a_session_carry_their_next(self):
        for path in ("/monitor", "/ops", "/strategy"):
            status, html, _ = self._call(path)
            self.assertEqual(status, 200, path)
            self.assertIn(f"name=next value='{path}'", html, path)
            self.assertNotIn("要人管的行 <span", html, path)

    def test_login_goes_back_to_the_monitor_or_home(self):
        self.assertEqual(self._login(b"%2Fmonitor")[:2], (303, "/monitor"))
        self.assertEqual(self._login(b"%2Fops")[:2], (303, "/ops"))
        self.assertEqual(self._login()[:2], (303, "/"))
        for junk in (b"https%3A%2F%2Fexample.com", b"%2F%2Fexample.com", b"%2Fmonitor%2F..",
                     b"%2Fmonitor%0d%0aX-Evil%3A1", b"monitor", b"%2Fapi%2Foverview"):
            self.assertEqual(self._login(junk)[:2], (303, "/"), junk)

    def test_logout_goes_home(self):
        _s, _l, auth = self._login()
        status, _body, headers = self._call("/logout", data=b"", headers=auth, follow=False)
        self.assertEqual((status, headers.get("Location")), (303, "/"))

    def test_healthz_is_untouched(self):
        self.assertEqual(self._call("/healthz")[:2], (200, "ok"))

    # —— 登录后 ——

    def test_home_has_three_cards_and_reads_nothing(self):
        _s, _l, auth = self._login()
        deps = self.server.deps
        names = ("logs", "balances", "projects", "queueing", "resolutions", "reports", "report_drafts", "trial",
                 "search_daily", "standby", "keeping", "board_periods", "brand_views", "manual", "ops")
        fakes = {name: mock.MagicMock(name=name) for name in names}
        cache = mock.MagicMock(name="cache", wraps=self.cache)
        boom = mock.Mock(side_effect=AssertionError("首页不该出面板的页"))
        with mock.patch.multiple(deps, cache=cache, **fakes), \
                mock.patch.multiple(panel.PanelHandler, _page=boom, _view=boom, _cached_view=boom,
                                    _strategy_page=boom, _ops_page=boom):
            status, html, headers = self._call("/", headers=auth)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        for path in ("/monitor", "/ops", "/strategy"):
            self.assertEqual(html.count(f"href='{path}'"), 1, path)
        self.assertEqual(html.count("<a class=card"), 3)
        for name, fake in fakes.items():
            self.assertEqual(fake.mock_calls, [], f"首页调了 {name}")
        boom.assert_not_called()
        # 登录后的请求都记一次「有人在看」（只记时间），首页不取快照、不刷新。
        self.assertEqual([c[0] for c in cache.mock_calls], ["touch"])
        for word in ("DEMO_phase1", "DEMO2-a", "示例节点", "class=num", "id=s-todo"):
            self.assertFalse(word in html, f"首页上出现了面板里的东西：{word}")

    def test_home_title_comes_from_the_config_and_is_escaped(self):
        self.config.portal_title = panel_view.portal_title(TITLE_HTML)
        _s, _l, auth = self._login()
        html = self._call("/", headers=auth)[1]
        self.assertIn("<h1>&lt;b&gt;测试台&lt;/b&gt;</h1>", html)
        self.assertNotIn(TITLE_HTML, html)
        login = self._call("/")[1]
        self.assertIn("<h1>&lt;b&gt;测试台&lt;/b&gt;</h1>", login, "登录页的大标题也用它")
        self.assertNotIn(TITLE_HTML, login)

    def test_monitor_is_the_old_main_page(self):
        _s, _l, auth = self._login()
        status, html, _ = self._call("/monitor", headers=auth)
        self.assertEqual(status, 200)
        # 叫法统一（2026-12-13）：标题就叫「监控面板」，不再是「内容监控面板 / 笔记巡检」。
        self.assertIn("<h1>监控面板</h1>", html)
        self.assertNotIn("内容监控面板", html)
        self.assertNotIn("笔记巡检", html)
        self.assertIn("<p class=eb>内部，勿外发 · 飞书 <span id=ebWhen>", html)
        self.assertIn("id=s-todo", html)
        # 侧栏按多久用一次分组；不叫「运营」，不和运营面板撞名。
        groups = re.findall(r"<div class=grp>([^<]+)</div>", html)
        self.assertEqual([g for g in groups if g != "每周"], ["每天", "设置", "查数", "owner 用"])
        self.assertNotIn("<div class=grp>运营</div>", html)
        self.assertNotIn("系统与配置", html)

    # —— 三个面板不互相跳 ——

    def test_the_three_panels_only_link_home(self):
        _s, _l, auth = self._login()
        pages = {path: self._call(path, headers=auth)[1] for path in ("/monitor", "/strategy", "/ops")}
        banned = {"/monitor": ("/strategy", "/ops"), "/strategy": ("/monitor", "/ops"),
                  "/ops": ("/monitor", "/strategy")}
        for path, html in pages.items():
            self.assertIn("<a href='/'>工作台</a>", top_bar(html), path)
            for other in banned[path]:
                self.assertNotIn(f"href='{other}'", html, f"{path} 里有去 {other} 的链接")
                self.assertNotIn(f'href="{other}"', html, f"{path} 里有去 {other} 的链接")
        self.assertIn("以后在运营面板上填，不用打开这张表。", pages["/monitor"], "留字去链接")
        # 运营面板顶栏：「工作台」+ 自己面板里的两页（运营面板、行业知识，12-18 加），别的面板一个不链。
        ops_links = re.findall(r"<a href='([^']*)'", top_bar(pages["/ops"]))
        self.assertEqual(ops_links, ["/", "/ops/knowledge"], "运营面板顶栏只有「工作台」和自己面板里的页")
        self.assertEqual(top_bar(pages["/ops"]).count("<a "), 3)

    def test_monitor_sub_pages_keep_their_links_but_not_the_ops_one(self):
        _s, _l, auth = self._login()
        for path in ("/board", "/data", "/people", "/upkeep"):
            top = top_bar(self._call(path, headers=auth)[1])
            self.assertIn("<a href='/'>工作台</a>", top, path)
            self.assertIn("监控面板", top, path)
            self.assertNotIn("href='/'>监控面板", top, path)
            self.assertNotIn("href='/ops'", top, path)
            self.assertNotIn("href='/strategy'", top, path)
            self.assertNotIn(">运营<", top, path)
            self.assertIn("<a href='/monitor'>监控面板</a>", top, path)
            for sub in ("/board", "/data", "/people", "/upkeep"):
                if sub != path:
                    self.assertIn(f"href='{sub}'", top, path)
            self.assertEqual(top.count("<a "), 6, path)

    def test_board_and_data_from_strategy_go_back_to_strategy(self):
        """UI-34：带 via=strategy 进来的看板、大库，顶栏是「回策略面板」，不出去监控面板的链接。"""
        _s, _l, auth = self._login()
        for path in ("/board", "/data"):
            status, html, _ = self._call(f"{path}?via=strategy", headers=auth)
            self.assertEqual(status, 200, path)
            top = top_bar(html)
            self.assertIn("<a href='/strategy'>回策略面板</a>", top, path)
            self.assertIn("策略面板 › ", top, path)
            self.assertNotIn("href='/monitor'", html, path)
            self.assertNotIn("href='/people", top, path)
            self.assertNotIn("href='/upkeep", top, path)
            other = "/data" if path == "/board" else "/board"
            self.assertIn(f"href='{other}?via=strategy'", top, path)
            # 认不出来的 via 当没带：还是监控面板的顶栏。
            junk = top_bar(self._call(f"{path}?via=evil", headers=auth)[1])
            self.assertIn("<a href='/monitor'>监控面板</a>", junk, path)
            self.assertNotIn("回策略面板", junk, path)

    def test_login_errors_say_what_to_do(self):
        """UI-37：口令错了说「再输一次」和连错的后果；被限速时说几分钟后再试。"""
        status, html, _ = self._call("/login", data=b"password=wrong")
        self.assertEqual(status, 401)
        self.assertIn(panel.LOGIN_WRONG, html)
        self.assertIn("口令不对，再输一次。", html)
        deps = self.server.deps
        with mock.patch.object(deps, "throttle", panel.LoginThrottle(max_failures=1)):
            self.assertEqual(self._call("/login", data=b"password=wrong")[0], 401)
            status, html, _ = self._call("/login", data=b"")
        self.assertEqual(status, 429)
        self.assertIn(panel.LOGIN_BLOCKED, html)
        self.assertIn("分钟后再试", html)


if __name__ == "__main__":
    unittest.main()
