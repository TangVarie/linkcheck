"""策略面板块④「各方向这一期怎么样？」的 HTML（directions_view）和接到 /strategy、/api/strategy 上（2026-12 策略
面板改版第 2 步 2b）。数全是编的：项目 DEMO / ZETA，方向「流量-话题甲」「产品-话题乙」「贴型A」「款式B」；
纯渲染那几组借 tests/test_directions.py 的场景（NOW = 北京时间 12-14 15:00），路由那一组借
tests/test_strategy_directions.py 的写法（NOW = 北京时间 12-08 14:00）。

钉的几件事：
* 整块的顺序：标题（带「每轮巡查后更新」）→ 一句说明 → 每个项目（哪张表、数的哪一段 → 一句 → 建议 → 卡片 →
  折起来的明细）→「怎么算的」三条（带规则版本）；
* 放在「这一期做出来没有」后面、「自己查（数据大库）」前面；
* 表里来的字（项目名、方向名）一律转义；链接只有去数据大库的 `/data?`，读回来就是这张表、本期、这个方向；
  没有按钮、表单、脚本；
* 出错只这一块说一句类名；执行期还没读到也说一句；
* 页面上的数跟着 Feed 内存里那一份执行期走，打开页面不另读飞书。
"""

import html as html_mod
import json
import re
import threading
import unicodedata
import unittest
import urllib.error
import urllib.request
from unittest import mock
from urllib.parse import parse_qs, quote, urlparse

from xhsearch import board, directions as d, directions_view as dv, manual_numbers, panel, panel_view
from xhsearch.config import Settings

from tests import test_directions as dt
from tests import test_period_check as pcs
from tests.test_manual_numbers import MemoryStore
from tests.test_panel import GOOD_PASSWORD
from tests.test_strategy import NOW, FrozenDatetime, SpyTable, build, rec, snap, xhs
from tests.test_strategy_directions import DIRECTION, KIND, TOPIC_A, TOPIC_B

HEAD = "<h2 id=s-direction>各方向这一期怎么样？ <span class=n>每轮巡查后更新</span></h2>"


def e(text: str) -> str:
    return panel_view._e(text)


def result_of(*projects, read=True) -> d.Result:
    return d.Result(now_ms=dt.NOW, today=dt.TODAY, periods_read=read, projects=list(projects))


def compared():
    return dt.TestPrevious().compared()


def hrefs(html: str) -> list:
    return [html_mod.unescape(h) for h in re.findall(r"href='([^']*)'", html)]


def read_back(href: str):
    return board.parse_query(parse_qs(urlparse(href).query))


class TestBlock(unittest.TestCase):
    def test_the_block_in_order(self):
        project = compared()
        html = dv.section(result_of(project))
        self.assertTrue(html.startswith(HEAD + "<p class=sub>系统给数、策略判："), html[:200])
        marks = [HEAD, "<div class=pc><p class=pc-h><b>DEMO_phase2</b> · 执行期 12-01～12-20 · 上期 DEMO_phase1"
                       "（11-01～11-30）</p>",
                 f"<p class=pc-say>{e(project.sentence)}</p>",
                 "<p class=pc-do>策略定：本周主推哪个方向、停哪个。</p>",
                 "<div class=pc-cards><div class=pc-card><p class=pc-ct>篇数最多的流量方向</p>",
                 "<p class=pc-ct>风控·失效最多的流量方向</p>", "<p class=pc-ct>产品方向</p>",
                 "明细：按发布周（3 行）", "怎么算的"]
        at = [html.index(mark) for mark in marks]
        self.assertEqual(at, sorted(at))

    def test_a_card_line(self):
        html = dv.section(result_of(compared()))
        href = e("/data?t=tblP2&from=2026-12-01&to=2026-12-20&dir=" + quote(dt.A) + "&via=strategy")
        self.assertIn(f"<li><span class=pc-m><a href='{href}'>「流量-话题甲」</a>本期 3 篇、爆 1、风控·失效 0</span>"
                      "<span class=pc-s>上期 2 篇、爆 1</span></li>", html)
        self.assertIn("<li><span class=pc-m>流量 4 篇 · 爆 1</span>", html)

    def test_the_detail_table(self):
        html = dv.section(result_of(compared()))
        self.assertIn("<table class=pc-days><thead><tr><th>方向</th><th>11-30 起</th><th>本期合计</th></tr></thead>",
                      html)
        self.assertIn(f"<tr><td>{dt.A}</td><td class=nowrap>3 篇 1 爆</td>"
                      "<td class=nowrap>3 篇 · 爆 1 · 风控·失效 0</td></tr>", html)
        self.assertIn("<p class=fold-why>一行一个方向", html)

    def test_which_stretch(self):
        cases = ((dt.one(dt.many(1, dt.A), periods={}), True, "没设执行期，看最近 30 天（11-15～12-14）"),
                 (dt.one(dt.many(1, dt.A), periods={"tblP2": ("2026-12-01", "")}), True, "执行期 12-01 起"),
                 (dt.one(dt.many(1, dt.A), periods={}), False, "看最近 30 天（11-15～12-14）"))
        for project, read, want in cases:
            with self.subTest(want=want):
                html = dv.section(result_of(project, read=read))
                self.assertIn(f"<p class=pc-h><b>DEMO_phase2</b> · {want}</p>", html)

    def test_periods_not_read_yet_says_so(self):
        html = dv.section(result_of(dt.one(dt.many(1, dt.A), periods={}), read=False))
        self.assertIn("执行期这一趟还没读到（没接登记表，或者还在读），「本期」先都按最近 30 天，也没有上期可比。", html)
        self.assertNotIn("执行期这一趟还没读到", dv.section(result_of(dt.one(dt.many(1, dt.A)))))

    def test_one_sentence_only_where_nothing_is_counted(self):
        for project in (dt.one(dt.many(1, dt.A), columns=frozenset({"链接"})), dt.one([]),
                        dt.one(dt.many(1, "流量贴")), dt.one(dt.many(1, dt.A), error="x"),
                        dt.one(dt.many(1, dt.A), report_tags_available=False)):
            with self.subTest(mode=project.mode):
                block = dv._project(project, True)
                self.assertIn(f"<p class=pc-say>{e(project.sentence)}</p>", block)
                for bad in ("pc-do", "pc-cards", "明细"):
                    self.assertNotIn(bad, block)

    def test_every_blank_is_one_card_and_no_suggestion(self):
        block = dv._project(dt.one(dt.many(2)), True)
        self.assertNotIn("pc-do", block)
        self.assertEqual(block.count("<div class=pc-card>"), 1)
        self.assertIn("<p class=pc-ct>方向空着的帖</p>", block)
        (href,) = hrefs(block)
        self.assertEqual(read_back(href)[0].dirs, (board.BLANK_DIRECTION,))

    def test_the_how_to_has_three_bullets_and_the_rules_version(self):
        html = dv.section(result_of(compared()))
        how = html[html.index("怎么算的"):]
        self.assertEqual(how.count("<li>"), 3)
        self.assertIn("规则版本 1", how)
        self.assertEqual(html.count("怎么算的"), 1, "一块一个，不是一个项目一个")

    def test_nothing_to_show(self):
        self.assertEqual(dv.section(None), "")
        self.assertEqual(dv.section(result_of()), "")

    def test_only_data_links_no_form_no_button(self):
        html = dv.section(result_of(*dt.every_project()))
        for bad in ("<form", "<button", "<script", "method=post", "<input"):
            self.assertNotIn(bad, html)
        found = hrefs(html)
        self.assertTrue(found)
        for href in found:
            with self.subTest(href=href):
                self.assertTrue(href.startswith("/data?t="), href)
                query, unknown = read_back(href)
                self.assertEqual(unknown, [])
                self.assertEqual(len(query.dirs), 1)

    def test_only_local_data_links_pass(self):
        self.assertEqual(dv._local_href("/data?t=tblP2&dir=x"), "/data?t=tblP2&dir=x")
        for bad in ("https://example.invalid/data?t=1", "/strategy?t=1", "/data?t=1'><b", "/data?t=1 x",
                    "javascript:alert(1)", "", None):
            self.assertEqual(dv._local_href(bad), "", bad)

    def test_a_crash_only_costs_this_block_and_names_the_class(self):
        with mock.patch.object(dv.directions, "cards", side_effect=KeyError("secret 3,420")):
            html = dv.section(result_of(compared()))
        # 类名不上页面字，只在悬停提示里（12-14 前界面小改）。
        self.assertEqual(html, HEAD + "<p class=strat-flag title='KeyError'>这一块这次没算出来，别的块不受影响；刷新一次还这样就截图发 owner。</p>")
        self.assertEqual(dv.failed("ValueError"), HEAD + "<p class=strat-flag title='ValueError'>这一块这次没算出来，别的块不受影响；刷新一次还这样就截图发 owner。</p>")


class TestSameSentence(unittest.TestCase):
    """各项目那一句都一样（12-13 交接前）：页面上只说一次「N 个项目一样：…」，逐项目那几段一字不差收进「展开看各项目」；
    「复制小结」那几行也收成一行。有一句不同、只有一个项目，照旧一个项目一段。"""

    def same(self):
        return dt.one(dt.many(1, "流量贴")), dt.one(dt.many(2, "流量贴"))

    def test_the_same_sentence_is_said_once_and_the_projects_fold(self):
        a, b = self.same()
        self.assertEqual(a.sentence, b.sentence)
        html = dv.section(result_of(a, b))
        inner = dv._project(a, True) + dv._project(b, True)
        self.assertIn(f"<p class=pc-say>{e('2 个项目一样：' + a.sentence)}</p>"
                      f"<details class=pc-same><summary>展开看各项目</summary>{inner}</details>", html)
        self.assertEqual(dv.summary_lines(result_of(a, b)), [("", "2 个项目一样：" + a.sentence)])

    def test_sentences_that_start_with_this_table_still_read(self):
        # 12-13 复核：原来硬拼「N 个项目都」+ 那一句，碰上「这张表…」开头的就成了「2 个项目都这张表没有…」。
        for flags in ({"columns": frozenset({"链接"})}, {"error": "读表失败"}):
            with self.subTest(**{k: str(v) for k, v in flags.items()}):
                a, b = dt.one(dt.many(2, "流量-话题甲"), **flags), dt.one(dt.many(1, "流量-话题甲"), **flags)
                self.assertTrue(a.sentence.startswith("这张表"), a.sentence)
                html = dv.section(result_of(a, b))
                self.assertIn(f"<p class=pc-say>{e('2 个项目一样：' + a.sentence)}</p>", html)
                self.assertNotIn("个项目都这张表", html)
                self.assertEqual(dv.summary_lines(result_of(a, b)), [("", "2 个项目一样：" + a.sentence)])

    def test_different_sentences_or_one_project_stay_one_paragraph_each(self):
        a, _ = self.same()
        for result in (result_of(a, compared()), result_of(a)):
            with self.subTest(n=len(result.projects)):
                html = dv.section(result)
                self.assertNotIn("pc-same", html)
                self.assertNotIn("个项目一样：", html)
                self.assertEqual(dv.summary_lines(result),
                                 [(project.label, project.sentence) for project in result.projects])


class TestEscaping(unittest.TestCase):
    def test_label_and_direction_names_are_escaped_everywhere(self):
        name = "流量-<b>甲</b>'\"&"
        table = pcs.table("DEMO_<i>x</i>", "tblX", dt.many(2, name, hot=1) + dt.many(1, "<s>款式</s>"))
        (project,) = dt.scene(table, periods={"tblX": dt.P2}).projects
        html = dv.section(result_of(project))
        for raw in ("<b>甲", "<i>x", "<s>款式"):
            self.assertNotIn(raw, html)
        self.assertIn("DEMO_&lt;i&gt;x&lt;/i&gt;", html)
        self.assertIn(e(f"「{name}」"), html)
        self.assertIn(f"<td>{e(name)}</td>", html)
        for href in hrefs(html):
            self.assertIn(read_back(href)[0].dirs[0], (name, "<s>款式</s>"), "链接读回来是原样的方向名")


class TestDesignRules(unittest.TestCase):
    def pages(self):
        return (dv.section(result_of(*dt.every_project())) + dv.section(result_of(compared(), read=False))
                + dv.failed("KeyError"))

    def test_no_inline_style_no_hex_no_emoji(self):
        html = self.pages()
        self.assertNotIn("style=", html)
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b", html), [])
        bad = {ch for ch in html if ord(ch) > 0x2100 and unicodedata.category(ch) == "So"}
        self.assertEqual(bad, set())

    def test_a_space_between_a_number_and_a_chinese_unit(self):
        text = re.sub(r"<[^>]+>", "", self.pages())
        self.assertEqual(re.findall(r"\d(天|行|个|条|次|张|轮|篇|处|段)", text), [])

    def test_no_causal_words_in_the_block(self):
        text = re.sub(r"<[^>]+>", "", self.pages())
        for word in ("因为", "带来", "导致", "靠", "拉出", "会爆", "该投"):
            self.assertNotIn(word, text, word)

    def test_only_existing_classes(self):
        """这一块不加新样式：用到的类都是块②和页面本来就有的。"""
        css = re.sub(r"/\*.*?\*/", "", panel_view._STYLE, flags=re.S)

        def classes(html):
            found = set()
            for value in re.findall(r"class=('[^']*'|[\w-]+)", html):
                found.update(value.strip("'").split())
            return found

        # 折叠（「明细」「怎么算的」）是页面本来的两个小函数拼的，它们自己的类不归这一块管。
        helpers = classes(panel_view._strat_fold("t", "b") + panel_view._strat_how("b"))
        used = classes(self.pages()) - helpers
        self.assertTrue(used)
        for name in sorted(used):
            with self.subTest(cls=name):
                self.assertRegex(css, r"\." + re.escape(name) + r"(?![\w-])")


class TestOnThePage(unittest.TestCase):
    def test_between_this_period_and_look_it_up_yourself(self):
        board_ = build(snap([rec("a", xhs(1), days=1)], label="DEMO", table_id="tblDEMO"))
        html = panel_view.strategy_page(board=board_, error="", fetched_at=NOW.timestamp(),
                                        period_html="<h2 id=s-period>这一期做出来没有</h2>",
                                        direction_html=dv.section(result_of(compared())), periods={})
        at = [html.index(mark) for mark in ("<h2 id=s-period>", "<h2 id=s-direction>", "<h2 id=s-self>")]
        self.assertEqual(at, sorted(at))
        self.assertNotIn("s-direction", panel_view.strategy_page(board=board_, error="",
                                                                fetched_at=NOW.timestamp()))


class TestRoute(unittest.TestCase):
    """真起一个面板服务：/strategy 和 /api/strategy 的块④拿 Feed 内存里那一份执行期，打开页面不另读飞书。"""

    @classmethod
    def setUpClass(cls):
        quiet = mock.patch.object(panel.PanelHandler, "log_message", lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)
        frozen = mock.patch.object(panel, "datetime", FrozenDatetime)
        frozen.start()
        cls.addClassCleanup(frozen.stop)
        cls.table = SpyTable([rec("r1", xhs(1), days=1, tags=("爆贴",), **{DIRECTION: TOPIC_A}),
                              rec("r2", xhs(2), days=2, **{DIRECTION: TOPIC_A}),
                              rec("r3", xhs(3), days=2, **{DIRECTION: TOPIC_B}),
                              rec("r4", xhs(4), days=3, **{DIRECTION: KIND}),
                              rec("r5", xhs(5), days=40, **{DIRECTION: TOPIC_A})], table_id="tblDEMO")
        meta = cls.table.fields_meta.return_value
        meta[DIRECTION] = {"type": 3, "ui_type": "", "options": None}
        cls.cache = panel.Cache(lambda: panel.collect([("DEMO", cls.table)], Settings(), {}, now=NOW), ttl=999)
        cls.cache.refresh()
        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0, cache_seconds=999)
        cls.server = panel.build_server(cls.config, cls.cache, settings=Settings(), host="localhost")
        threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.cache.stop()

    def _get(self, path):
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(_NoRedirect)
        port = self.server.server_address[1]
        cookie = ""
        try:
            opener.open(urllib.request.Request(f"http://localhost:{port}/login",
                                               data=b"password=" + GOOD_PASSWORD.encode()), timeout=5)
        except urllib.error.HTTPError as exc:
            cookie = exc.headers.get("Set-Cookie") or ""
        token = cookie.split("=", 1)[1].split(";")[0]
        request = urllib.request.Request(f"http://localhost:{port}{path}",
                                         headers={"Cookie": f"{panel.COOKIE_NAME}={token}"})
        with urllib.request.urlopen(request, timeout=5) as resp:
            return resp.read().decode("utf-8")

    def feed(self, periods):
        store = MemoryStore({board.KEY: json.dumps({"at": 1, "periods": periods})})
        jobs = []
        feed = manual_numbers.Feed(lambda: store, lambda: None, spawn=jobs.append, log=lambda *_: None)
        feed.view()
        while jobs:
            jobs.pop(0)()
        return feed, store, jobs

    def use(self, feed):
        old, self.server.deps.manual = getattr(self.server.deps, "manual", None), feed
        self.addCleanup(setattr, self.server.deps, "manual", old)

    def block(self, html):
        start = html.index("<h2 id=s-direction>")
        return html[start:html.index("<h2 id=s-self>", start)]

    def test_the_period_comes_from_the_feed(self):
        feed, store, jobs = self.feed({"tblDEMO": {"from": "2026-12-01", "to": "2026-12-20"}})
        self.use(feed)
        before, reads = list(self.table.method_calls), list(store.reads)
        html = self._get("/strategy")
        block = self.block(html)
        self.assertIn("<p class=pc-h><b>DEMO</b> · 执行期 12-01～12-20</p>", block)
        self.assertIn("<p class=pc-say>本期流量 2 篇出 1 爆，全在「流量-话题甲」（2 篇）。"
                      "产品 1 篇是承接帖，不按爆算。</p>", block, "40 天前那篇不在本期")
        self.assertIn(e("/data?t=tblDEMO&from=2026-12-01&to=2026-12-20&dir=" + quote(TOPIC_A) + "&via=strategy"), block)
        self.assertLess(html.index("<h2 id=s-direction>"), html.index("<h2 id=s-self>"))
        payload = json.loads(self._get("/api/strategy"))
        (item,) = payload["by_direction"]
        self.assertEqual((item["table_id"], item["mode"], item["period"], item["posts"]),
                         ("tblDEMO", "by_kind", {"from": "2026-12-01", "to": "2026-12-20", "own": True}, 4))
        self.assertEqual([(x["name"], x["posts"], x["hot"]) for x in item["directions"]],
                         [(TOPIC_A, 2, 1), (TOPIC_B, 1, 0), (KIND, 1, 0)])
        self.assertEqual(self.table.method_calls, before, "不另读、不写业务表")
        self.assertEqual(store.reads, reads, "页面这一刻不读「面板设置」")
        self.assertEqual(jobs, [], "页面没等后台那一趟")

    def test_without_the_feed_every_project_is_the_last_30_days(self):
        self.use(None)
        block = self.block(self._get("/strategy"))
        self.assertIn("执行期这一趟还没读到", block)
        self.assertIn("<p class=pc-h><b>DEMO</b> · 看最近 30 天（11-09～12-08）</p>", block)
        self.assertIn(e("/data?t=tblDEMO&days=30&dir=" + quote(TOPIC_A) + "&via=strategy"), block)
        (item,) = json.loads(self._get("/api/strategy"))["by_direction"]
        self.assertEqual(item["period"], {"from": "2026-11-09", "to": "2026-12-08", "own": False})

    def test_a_crash_only_costs_this_block(self):
        self.use(None)
        with mock.patch.object(panel.directions, "build", side_effect=KeyError("secret")):
            html = self._get("/strategy")
            payload = json.loads(self._get("/api/strategy"))
        self.assertIn(dv.failed("KeyError"), html)
        self.assertIn("<h2 id=s-self>", html)
        self.assertNotIn("secret", html)
        self.assertIsNone(payload["by_direction"])
        self.assertIn("new_posts", payload)


if __name__ == "__main__":
    unittest.main()
