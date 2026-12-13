"""策略面板块③「爆贴之后搜索动没动？」的 HTML（after_burst_view）和接到 /strategy、/api/strategy 上（2026-12 策略
面板改版第 4 步 4b）。数全是编的：项目 DEMO，方向「流量-话题甲」「产品-话题乙」；纯渲染那几组借 tests/test_after_burst.py
的场景（NOW = 北京时间 12-14 15:00），路由那一组借 tests/test_directions_view.py 的写法（NOW = 北京时间 12-08 14:00）。

钉的几件事：
* 整块的顺序：标题（`s-after`）→ 一句说明 → 每个项目（哪张表、数的哪一段、搜索指数填到哪天 → 一句 → 卡片）→
  建议一句（整块一次，分了组的才有）→「怎么算的」三条；
* 页面上块的顺序：① → ② → ③ → ④ → 自己查；没给这一块时整页和加它以前一样；
* 表里来的字（项目名）一律转义；没有链接、按钮、表单、脚本；不加新样式；
* 块②没有搜索指数时整块一句；出错只这一块说一句类名；
* 块④产品方向那张卡多一行，数是块③的；/api/strategy 多一个 after_burst（只有数和日子），算不出来是 null；
* 块②的图上画块③的组（第 4 步 4c）：块②的页面等块③算完再拼，块③出错时块②照常、图上只有投流记录的竖线。
"""

import json
import re
import threading
import unicodedata
import unittest
import urllib.error
import urllib.request
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from xhsearch import after_burst as ab
from xhsearch import after_burst_view as av
from xhsearch import boosts, directions as d, directions_view as dv, manual_numbers, panel, panel_view, period_view
from xhsearch.config import Settings

from tests import test_after_burst as at
from tests.test_manual_panel import StubFeed
from tests.test_panel import GOOD_PASSWORD
from tests.test_strategy import F, NOW, FrozenDatetime, SpyTable, build, ms, rec, snap, xhs
from tests.test_strategy_directions import DIRECTION, TOPIC_A, TOPIC_B

HEAD = "<h2 id=s-after>爆贴之后搜索动没动？</h2>"


def e(text: str) -> str:
    return panel_view._e(text)


def result_of(*projects) -> ab.Result:
    return ab.Result(projects=list(projects))


class TestBlock(unittest.TestCase):
    def test_the_block_in_order(self):
        project, _ = at.golden()
        html = av.section(result_of(project))
        self.assertTrue(html.startswith(HEAD + "<p class=sub>系统给数、策略判："), html[:200])
        marks = [HEAD, "<div class=pc><p class=pc-h><b>DEMO_phase2</b> · 执行期 12-01～12-20 · 搜索指数填到 12-13</p>",
                 f"<p class=pc-say>{e(at.GOLDEN_SENTENCE)}</p>",
                 "<div class=pc-cards><div class=pc-card><p class=pc-ct>每组搜索指数</p>",
                 "<p class=pc-ct>起量当天到第 2 天的产品帖</p>", "<p class=pc-ct>起量前 1 天到后 2 天的投流记录</p>",
                 f"<p class=pc-do>{e(ab.SUGGESTION)}</p>", "怎么算的"]
        at_ = [html.index(mark) for mark in marks]
        self.assertEqual(at_, sorted(at_))
        self.assertIn("<li><span class=pc-m>12-03/04：起量后 3 天均 128，前 7 天中位 100，+28</span>"
                      "<span class=pc-s>第二期能算的 11 天里第 3 高</span></li>", html)
        self.assertIn("<li><span class=pc-m>12-07：0 次</span></li>", html)

    def test_suggestion_once_and_only_with_groups(self):
        grouped, _ = at.golden()
        html = av.section(result_of(grouped, at.golden()[0]))
        self.assertEqual(html.count("<p class=pc-do>"), 1, "一块一次，不是一个项目一次")
        self.assertEqual(ab.SUGGESTION, "策略定：这类爆贴下次起量，要不要在 1～2 天里同步发产品帖或投聚光搜索（花钱）。")
        quiet, _ = at.one([])
        html = av.section(result_of(quiet))
        self.assertNotIn("pc-do", html)
        self.assertNotIn("pc-cards", html)
        self.assertIn("<p class=pc-say>第二期还没有爆贴。</p>", html)

    def test_no_index(self):
        want = HEAD + f"<p class=sub>{e(av.BLOCK_SUB)}</p>"
        for result in (None, ab.Result(no_index=True)):
            html = av.section(result)
            self.assertTrue(html.startswith(want))
            self.assertIn("上面「这一期做出来没有」那一块有了搜索指数，这里才有数。", html)
            self.assertIsNone(re.search("[①-⑥]", html), "不写「②」这种编号代称（12-13 复核）")
            self.assertNotIn("怎么算的", html)

    def test_the_how_to(self):
        html = av.section(result_of(at.golden()[0]))
        how = html[html.index("怎么算的"):]
        self.assertEqual(how.count("<li>"), 3)
        self.assertIn("0～2 天的帖 8 小时，3～7 天的帖 24 小时，8～30 天的帖 72 小时", how)
        self.assertIn("投别的帖也算进前后的投流记录", how)
        self.assertIn("规则版本 1", how)

    def test_the_last_30_days_when_no_period(self):
        result, _ = at.scene(at.table([at.post(at.day(12, 2), at.A)]), periods={})
        html = av.section(result)
        self.assertIn("<p class=pc-h><b>DEMO_phase2</b> · 看最近 30 天（11-15～12-14） · 搜索指数填到 12-13</p>", html)

    def test_a_crash_only_costs_this_block_and_names_the_class(self):
        with mock.patch.object(av.after_burst, "cards", side_effect=KeyError("secret 3,420")):
            html = av.section(result_of(at.golden()[0]))
        # 类名不上页面字，只在悬停提示里（12-14 前界面小改）。
        self.assertEqual(html, HEAD + "<p class=strat-flag title='KeyError'>这一块这次没算出来，别的块不受影响；刷新一次还这样就截图发 owner。</p>")
        self.assertEqual(av.failed("ValueError"), HEAD + "<p class=strat-flag title='ValueError'>这一块这次没算出来，别的块不受影响；刷新一次还这样就截图发 owner。</p>")


class TestSameSentence(unittest.TestCase):
    """各项目那一句都一样（12-13 交接前，和块④同一套 directions_view.same_block）：只说一次，逐项目那几段收进折叠。"""

    def test_the_same_sentence_is_said_once(self):
        quiet, _ = at.one([])
        html = av.section(result_of(quiet, quiet))
        self.assertIn(f"<p class=pc-say>2 个项目一样：{e(quiet.sentence)}</p>"
                      f"<details class=pc-same><summary>展开看各项目</summary>{av._project(quiet)}{av._project(quiet)}"
                      "</details>", html)
        self.assertEqual(av.summary_lines(result_of(quiet, quiet)), [("", "2 个项目一样：" + quiet.sentence)])

    def test_different_sentences_stay_one_paragraph_each(self):
        quiet, _ = at.one([])
        grouped, _ = at.golden()
        html = av.section(result_of(quiet, grouped))
        self.assertNotIn("pc-same", html)
        self.assertEqual(av.summary_lines(result_of(quiet, grouped)),
                         [(quiet.label, quiet.sentence), (grouped.label, grouped.sentence)])


class TestEscaping(unittest.TestCase):
    def test_label_is_escaped(self):
        result, _ = at.scene(at.table([at.post(at.day(12, 2), at.A, hot=True, surge=at.day(12, 3))],
                                      label="DEMO_<i>x</i>'\"&", table_id="tblX"),
                             periods={"tblX": at.P2})
        html = av.section(result)
        self.assertNotIn("<i>x", html)
        self.assertIn("DEMO_&lt;i&gt;x&lt;/i&gt;", html)


class TestDesignRules(unittest.TestCase):
    def pages(self):
        return (av.section(result_of(*at.every_project())) + av.section(None) + av.failed("KeyError"))

    def test_no_link_form_button_script(self):
        html = self.pages()
        for bad in ("<a ", "href=", "<form", "<button", "<script", "<input"):
            self.assertNotIn(bad, html)

    def test_no_inline_style_no_hex_no_emoji(self):
        html = self.pages()
        self.assertNotIn("style=", html)
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b", html), [])
        bad = {ch for ch in html if ord(ch) > 0x2100 and unicodedata.category(ch) == "So"}
        self.assertEqual(bad, set())

    def test_a_space_between_a_number_and_a_chinese_unit(self):
        text = re.sub(r"<[^>]+>", "", self.pages())
        self.assertEqual(re.findall(r"\d(天|行|个|条|次|张|轮|篇|处|段|组)", text), [])

    def test_no_causal_or_forbidden_words(self):
        text = re.sub(r"<[^>]+>", "", self.pages())
        for word in at.FORBIDDEN:
            self.assertNotIn(word, text, word)
        self.assertNotIn("拉动", text.replace("拉没拉动", ""))

    def test_only_existing_classes(self):
        css = re.sub(r"/\*.*?\*/", "", panel_view._STYLE, flags=re.S)

        def classes(html):
            found = set()
            for value in re.findall(r"class=('[^']*'|[\w-]+)", html):
                found.update(value.strip("'").split())
            return found

        helpers = classes(panel_view._strat_fold("t", "b") + panel_view._strat_how("b"))
        used = classes(self.pages()) - helpers
        self.assertTrue(used)
        for name in sorted(used):
            with self.subTest(cls=name):
                self.assertRegex(css, r"\." + re.escape(name) + r"(?![\w-])")


class TestBlockFourLine(unittest.TestCase):
    def test_the_product_card_carries_block_three(self):
        project, dproject = at.golden()
        found = d.Result(now_ms=at.NOW, today=at.TODAY, projects=[dproject])
        html = dv.section(found, ab.products_by_table(result_of(project)))
        self.assertIn("<li><span class=pc-m>发在爆贴起量后 2 天内的 4 篇（和「爆贴之后搜索动没动」同一批）</span></li>", html)
        self.assertNotIn("起量后", dv.section(found))
        self.assertNotIn("起量后", dv.section(found, {}))


class TestOnThePage(unittest.TestCase):
    def test_between_this_period_and_by_direction(self):
        board_ = build(snap([rec("a", xhs(1), days=1)], label="DEMO", table_id="tblDEMO"))
        html = panel_view.strategy_page(board=board_, error="", fetched_at=NOW.timestamp(),
                                        rising_html="<h2 id=s-rising>近 3 天</h2>",
                                        period_html="<h2 id=s-period>这一期做出来没有</h2>",
                                        after_html=av.section(result_of(at.golden()[0])),
                                        direction_html="<h2 id=s-direction>各方向</h2>", periods={})
        order = ["<h2 id=s-rising>", "<h2 id=s-period>", HEAD, "<h2 id=s-direction>", "<h2 id=s-self>"]
        found = [html.index(mark) for mark in order]
        self.assertEqual(found, sorted(found))
        self.assertNotIn("s-after", panel_view.strategy_page(board=board_, error="", fetched_at=NOW.timestamp()))


class TestRoute(unittest.TestCase):
    """真起一个面板服务：块③用块②那一份搜索指数（Feed 内存里那一份）、块④那一份帖子，打开页面不另读飞书。"""

    @classmethod
    def setUpClass(cls):
        quiet = mock.patch.object(panel.PanelHandler, "log_message", lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)
        frozen = mock.patch.object(panel, "datetime", FrozenDatetime)
        frozen.start()
        cls.addClassCleanup(frozen.stop)
        # NOW = 北京时间 12-08 14:00：r1 11-28 发、11-30 起量；r2 是 12-01 发的产品帖，表里记了 12-05 一次投流
        # （在 11-30 那组前后那几天以外，块③那一组照样不算分不开；块②图上画一条竖线）。
        cls.table = SpyTable([
            rec("r1", xhs(1), days=10, tags=("爆贴",), **{DIRECTION: TOPIC_A, F.surge_time: ms(NOW - timedelta(days=8))}),
            rec("r2", xhs(2), days=7, **{DIRECTION: TOPIC_B, boosts.OPS_MARK: "12/5🍟"}),
            rec("r3", xhs(3), days=5, tags=("爆贴",), **{DIRECTION: TOPIC_A})], table_id="tblDEMO")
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

    def ready(self):
        """DEMO 的品牌词（编的数）11-10～12-07 每天 100，11-30～12-02 是 150；执行期 11-20～12-20。"""
        days = [(11, dd) for dd in range(10, 31)] + [(12, dd) for dd in range(1, 8)]
        rows = tuple({"record_id": f"rec{m}{dd}", "日期": f"2026-{m:02d}-{dd:02d}",
                      "原值": "150" if (m, dd) in ((11, 30), (12, 1), (12, 2)) else "100",
                      "项目代号": "DEMO", "指标": "品牌词合计", "来源": ""} for m, dd in days)
        return StubFeed(manual_numbers.Snapshot(
            state="ready", location={"app_token": "bascnDEMO1", "table_id": "tblIDX1", "url": "", "shared": True,
                                     "at": 1},
            rows=rows, read_at=1.0, row_count=len(rows),
            periods_raw={"at": 1, "periods": {"tblDEMO": {"from": "2026-11-20", "to": "2026-12-20"}}}))

    def use(self, feed):
        old, self.server.deps.manual = getattr(self.server.deps, "manual", None), feed
        self.addCleanup(setattr, self.server.deps, "manual", old)

    def block(self, html):
        start = html.index(HEAD)
        return html[start:html.index("<h2 id=s-direction>", start)]

    def test_the_block_and_the_json(self):
        self.use(self.ready())
        before = list(self.table.method_calls)
        html = self._get("/strategy")
        self.assertLess(html.index("<h2 id=s-period>"), html.index(HEAD))
        block = self.block(html)
        self.assertIn("<p class=pc-say>本期 2 篇爆贴按起量日分 1 组，起量后 3 天比前 7 天：11-30 组 +50。"
                      "1 组前后表里都没有投流记录。另 1 篇表里没有起量时间，没分组。数在这，拉没拉动，策略判。</p>", block)
        direction = html[html.index("<h2 id=s-direction>"):html.index("<h2 id=s-self>")]
        self.assertIn("发在爆贴起量后 2 天内的 1 篇（和「爆贴之后搜索动没动」同一批）", direction)
        payload = json.loads(self._get("/api/strategy"))
        (item,) = payload["after_burst"]
        self.assertEqual(set(item), at.TestJson.KEYS)
        self.assertEqual((item["table_id"], item["mode"], item["bursts"], item["no_surge"], item["products_union"]),
                         ("tblDEMO", "grouped", 2, 1, 1))
        (group,) = item["groups"]
        self.assertEqual(set(group), at.TestJson.GROUP_KEYS)
        self.assertEqual((group["days"], group["lift"], group["boosts"], group["products"]),
                         (["2026-11-30"], 50, 0, 1))
        text = json.dumps(payload["after_burst"], ensure_ascii=False)
        for bad in ("r1", "r2", "xiaohongshu", TOPIC_A, TOPIC_B, "http"):
            self.assertNotIn(bad, text)
        self.assertEqual(self.table.method_calls, before, "不另读、不写业务表")

    def period_block(self, html):
        start = html.index("<h2 id=s-period>")
        return html[start:html.index(HEAD, start)]

    def test_block_two_draws_the_boost_line_and_the_group(self):
        self.use(self.ready())
        block = self.period_block(self._get("/strategy"))
        self.assertIn("<title>12-05 投流记录 1 次</title></line>", block)
        self.assertEqual(block.count("<line class=pc-boost "), 1)
        self.assertIn("<title>11-30 组爆贴起量（1 篇）</title></polygon>", block)
        self.assertEqual(block.count("<polygon class=pc-surge "), 1)
        self.assertIn("</svg></div><p class=foot-note>竖虚线 = 表里的投流记录；顶上的小三角 = 「爆贴之后搜索动没动」里的爆贴起量组</p>",
                      block)
        (project,) = json.loads(self._get("/api/strategy"))["this_period"]["projects"]
        self.assertEqual(project["boost_days"], [{"day": "2026-12-05", "k": 1}])
        self.assertEqual(project["boost"], 1)

    def test_block_two_still_renders_when_block_three_fails(self):
        self.use(self.ready())
        with mock.patch.object(panel.after_burst, "build", side_effect=KeyError("secret")):
            html = self._get("/strategy")
        self.assertIn(av.failed("KeyError"), html)
        block = self.period_block(html)
        self.assertIn("<svg class=pc-svg", block)
        self.assertIn("<title>12-05 投流记录 1 次</title></line>", block)
        self.assertNotIn("pc-surge", block, "块③没算出来，图上只有竖线")
        self.assertNotIn("这一块出错了", block)

    def test_without_the_feed_one_line(self):
        self.use(None)
        block = self.block(self._get("/strategy"))
        self.assertIn("上面「这一期做出来没有」那一块有了搜索指数，这里才有数。", block)
        self.assertEqual(json.loads(self._get("/api/strategy"))["after_burst"], [])

    def test_a_crash_only_costs_this_block(self):
        self.use(self.ready())
        with mock.patch.object(panel.after_burst, "build", side_effect=KeyError("secret")):
            html = self._get("/strategy")
            payload = json.loads(self._get("/api/strategy"))
        self.assertIn(av.failed("KeyError"), html)
        self.assertIn("<h2 id=s-direction>", html)
        self.assertNotIn("secret", html)
        self.assertNotIn("起量后 2 天内", html, "块③没算出来，块④那一行不写")
        self.assertIsNone(payload["after_burst"])
        self.assertIsNotNone(payload["by_direction"])


# ---------------------------------------------------------------- 监控面板：起量后补贴哪几天的指数（飞轮更新第 9 步）

# 今天 12-14：ZETA 该补的那天（12-06）已经过了 → 「早该补」那一行（提示样式，写过了几天）；DEMO 12-15 才该补 →
# 「之后要补」那一行（普通灰字）。原来两件挤在一句「监控投流：…」里、同一个颜色（2026-12-13 拆开）；
# 早过了的原来也写「今天该补」（第二轮改成「早该补」）。
PASTE_NOW = "早该补：ZETA 12-06 中午后补贴 12-03～12-05 的指数（已过期 8 天）"
PASTE_LATER = "之后要补：DEMO 12-15 中午后补贴 12-12～12-14 的指数"


def due_result(label="DEMO_phase2", *, unpasted=True):
    """两个项目各一组：DEMO 12-12 起量（12-14 还没贴），ZETA 12-03 起量（12-04 没贴；unpasted=False 就都贴了）。"""
    def project(name, a, missing):
        group = ab.Group(days=(a,), posts=[], lift=ab.Lift(anchor=a, need=a + timedelta(days=2), filled_to=None,
                                                          why=ab.WAIT), unpasted=missing if unpasted else ())
        return ab.Project(table_id=f"tbl{name[:4]}", label=name, name="本期", mode=ab.MODE_GROUPED, groups=[group])
    return result_of(project("ZETA_phase1", at.day(12, 3), (at.day(12, 4),)),
                     project(label, at.day(12, 12), (at.day(12, 14),)))


class TestPasteNote(unittest.TestCase):
    def test_the_words_in_the_existing_note_style(self):
        html = period_view.paste_note(due_result(), at.TODAY)
        self.assertEqual(html, f"<div class='note'>{panel_view._icon('alert-triangle')}<span>{e(PASTE_NOW)}</span></div>"
                               f"<p class='mn-line'>{e(PASTE_LATER)}</p>")
        self.assertNotIn("监控投流：", html)
        css = re.sub(r"/\*.*?\*/", "", panel_view._STYLE, flags=re.S)
        self.assertRegex(css, r"\.note(?![\w-])", "现有的提示样式，不加新样式类")
        self.assertRegex(css, r"\.mn-line(?![\w-])", "之后要补那一行也用现有的样式")
        text = re.sub(r"<[^>]+>", "", html)
        for word in at.FORBIDDEN:
            self.assertNotIn(word, text, word)

    def test_escaped(self):
        html = period_view.paste_note(due_result(label="D<i>&'x_phase2"), at.TODAY)
        self.assertNotIn("<i>", html)
        self.assertIn("D&lt;I&gt;&amp;&#x27;X 12-15 中午后补贴", html)

    def test_only_one_kind_only_one_line(self):
        """只有以后才该补的：没有提示框，只有一行灰字；该补的那天就是今天：算「今天该补」。"""
        later = period_view.paste_note(due_result(), at.day(12, 5))
        self.assertNotIn("class='note'", later)
        self.assertNotIn("今天该补", later)
        self.assertTrue(later.startswith("<p class='mn-line'>之后要补：DEMO 12-15 中午后补贴"), later)
        self.assertIn("；ZETA 12-06 中午后补贴", later)
        today = period_view.paste_note(due_result(), at.day(12, 15))
        self.assertIn("今天该补：DEMO 12-15 中午后补贴 12-12～12-14 的指数</span>", today)
        self.assertIn("早该补：ZETA 12-06 中午后补贴 12-03～12-05 的指数（已过期 9 天）</span>", today)
        self.assertLess(today.index("早该补"), today.index("今天该补"), "早过了的排在今天的前面")
        self.assertEqual(today.count("class='note'"), 2)
        self.assertNotIn("之后要补", today)

    def test_overdue_never_says_today(self):
        """早过了的不写「今天该补」：只在该补的那天就是今天时才这么写（2026-12-13 第二轮）。"""
        html = period_view.paste_note(due_result(), at.TODAY)
        self.assertNotIn("今天该补", html)
        self.assertIn("（已过期 8 天）", html)
        self.assertNotIn("DEMO 12-15 中午后补贴 12-12～12-14 的指数（已过期", html, "还没到的不写过期")

    def test_nothing_to_say_is_empty(self):
        for found in (None, ab.Result(no_index=True), due_result(unpasted=False), result_of(at.golden()[0])):
            self.assertEqual(period_view.paste_note(found, at.TODAY), "")
        self.assertEqual(period_view.paste_note(due_result(), at.day(12, 29)), "", "该补的那天早过了 14 天")

    def test_a_crash_is_empty(self):
        with mock.patch.object(period_view.after_burst, "paste_due", side_effect=KeyError("secret")):
            self.assertEqual(period_view.paste_note(due_result(), at.TODAY), "")

    def test_it_sits_under_the_title_of_the_monitor_block(self):
        snapshot = manual_numbers.Snapshot(state="loading")
        note = period_view.paste_note(due_result(), at.TODAY)
        html, _ = period_view.monitor_section(snapshot, None, ["DEMO_phase2"], feishu_base="", now_ms=at.NOW,
                                              paste=note)
        plain, _ = period_view.monitor_section(snapshot, None, ["DEMO_phase2"], feishu_base="", now_ms=at.NOW)
        head = f"{period_view.HEAD}<p class=sub>{e(period_view.SUB)}</p>"
        self.assertTrue(html.startswith(head + note), html[:300])
        self.assertEqual(html.replace(note, ""), plain, "不给就和以前一字不差")


class TestPasteRoute(unittest.TestCase):
    """真起一个面板服务（TestRoute 那一套，今天 12-08）：块③那一组 11-30 起量。监控面板（/monitor）「搜索指数（每周一贴）」
    那一块标题下面出这一句；策略页没有，工作台首页（/）也没有；补上了就没有；不另读飞书。"""

    setUpClass = classmethod(TestRoute.setUpClass.__func__)
    tearDownClass = classmethod(TestRoute.tearDownClass.__func__)
    _get = TestRoute._get
    use = TestRoute.use
    ready = TestRoute.ready

    def missing(self, *skip):
        """ready() 那份去掉 skip 那几天（(月, 日)）。"""
        feed = self.ready()
        rows = tuple(r for r in feed.snapshot.rows
                     if tuple(int(x) for x in r["日期"].split("-")[1:]) not in skip)
        return StubFeed(manual_numbers.Snapshot(
            state="ready", location=feed.snapshot.location, rows=rows, read_at=1.0, row_count=len(rows),
            periods_raw=feed.snapshot.periods_raw))

    def test_on_the_monitor_panel_not_on_the_strategy_page(self):
        self.use(self.missing((11, 30), (12, 1)))
        before = list(self.table.method_calls)
        monitor = self._get("/monitor")
        want = f"<div class='note'>{panel_view._icon('alert-triangle')}<span>" \
               f"{e('早该补：DEMO 12-03 中午后补贴 11-30～12-02 的指数（已过期 5 天）')}</span></div>"
        self.assertIn(want, monitor)
        self.assertEqual(monitor.count("中午后补贴"), 1)
        self.assertLess(monitor.index(period_view.HEAD), monitor.index(want))
        self.assertLess(monitor.index(want), monitor.index("表在这里"), "标题和说明下面、表的链接上面")
        strategy = self._get("/strategy")
        self.assertIn(HEAD, strategy, "块③照常在策略页")
        self.assertNotIn("中午后补贴", strategy, "策略页不放这一句")
        self.assertNotIn("中午后补贴", self._get("/api/strategy"))
        self.assertNotIn("中午后补贴", self._get("/"), "工作台首页不摆任何数")
        self.assertEqual(self.table.method_calls, before, "不另读、不写业务表")

    def test_pasted_means_no_line(self):
        self.use(self.ready())
        self.assertNotIn("中午后补贴", self._get("/monitor"))

    def test_without_the_feed_or_when_block_three_fails_no_line(self):
        self.use(self.missing((11, 30),))
        with mock.patch.object(panel.after_burst, "build", side_effect=KeyError("secret")):
            monitor = self._get("/monitor")
        self.assertIn(period_view.HEAD, monitor, "那一块照常")
        self.assertNotIn("中午后补贴", monitor)
        self.assertNotIn("secret", monitor)
        with mock.patch.object(panel.period_check, "build", side_effect=KeyError("secret")):
            self.assertNotIn("中午后补贴", self._get("/monitor"))


if __name__ == "__main__":
    unittest.main()
