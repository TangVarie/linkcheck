"""策略面板块①「近 3 天有没有冒头的帖？」的 HTML（rising_view）和接到 /strategy、/api/strategy 上（2026-12 策略
面板改版第 2 步 2c）。数全是编的：项目 DEMO_phase2 / DEMO，方向「流量-话题甲」「产品-话题乙」，素人编号 S-1001 这种。
纯渲染那几组借 tests/test_rising.py 的场景，路由那一组借 tests/test_directions_view.py 的写法；时钟都钉死在
北京时间 12-08 14:00（tests/test_strategy.py 的 NOW，路由里用 FrozenDatetime），不用真时钟。

钉的几件事：
* 整块的顺序：标题（带「每轮巡查后更新」）→ 一句说明 → 每个项目（项目名 → 一句 + 灰字的判不全 → 建议 → 卡片）；
  明细（清单②，#s-new）是紧跟在这一块下面的折叠（PR-5a），这一块里不再放跳过去的链接；
* 放在所有块的最前面：清单②那个折叠、块②（s-period）之前；`rising_html` 空着时整页和以前一字不差；
* 表里来的字（项目名、方向、素人编号）一律转义；链接只放行 http(s)；没有按钮、表单、脚本；
* 出错只这一块说一句类名；路由上算出错时整页照出、日志只记类名；
* 块④的结果只算一次，块①、块④两处都用它；/api/strategy 多一个 rising。
"""

import html as html_mod
import json
import re
import threading
import unicodedata
import unittest
import urllib.error
import urllib.request
from datetime import timedelta
from unittest import mock

from xhsearch import boosts, directions, panel, panel_view, rising, rising_view as rv, strategy
from xhsearch.config import Settings

from tests import test_rising as rt
from tests.test_panel import GOOD_PASSWORD
from tests.test_strategy import F, NOW, FrozenDatetime, SpyTable, build, ms, rec, snap, xhs
from tests.test_strategy_directions import DIRECTION, TOPIC_A, TOPIC_B

HEAD = "<h2 id=s-rising>近 3 天有没有冒头的帖？ <span class=n>每轮巡查后更新</span></h2>"


def e(text: str) -> str:
    return panel_view._e(text)


def result_of(*projects) -> rising.Result:
    return rising.Result(now_ms=rt.NOW_MS, projects=list(projects))


def hrefs(html: str) -> list:
    return [html_mod.unescape(h) for h in re.findall(r"href='([^']*)'", html)]


def golden():
    """一个在冒头（块④有数）、一个快到线、一篇还没有评论数。"""
    return rt.one(rt.surging(previous=55, record_id="recTop"), rt.near(persona="S-1002"), rt.row(comments=None),
                  by_direction=rt.block4((rt.A, 9, 2)))


class TestBlock(unittest.TestCase):
    def test_the_block_in_order(self):
        project = golden()
        html = rv.section(result_of(project))
        self.assertTrue(html.startswith(HEAD + "<p class=sub>在冒头 = "), html[:200])
        self.assertTrue(html.endswith("</div></div></div>"), html[-200:])
        marks = [HEAD, "<div class=pc><p class=pc-h><b>DEMO_phase2</b></p>",
                 "<p class=pc-say>近 3 天 1 篇在冒头：S-1001（「流量-话题甲」），第 1 天 85 条评论（比上次 +30）。"
                 "这个方向第二期已出 2 篇爆（共 9 篇）。另 1 篇快到线。<span class=muted>（1 篇新帖还没有评论数）</span></p>",
                 f"<p class=pc-do>{e(rising.SUGGESTION)}</p>",
                 "<div class=pc-cards><div class=pc-card><p class=pc-ct>在冒头的帖（近 3 天 3 篇新帖里 1 篇）</p>",
                 "<p class=pc-ct>这个方向第二期</p>",
                 "<p class=pc-ct>快到线的帖（近 3 天 3 篇新帖里 1 篇，离爆贴线不到 20 条）</p>"]
        at = [html.index(mark) for mark in marks]
        self.assertEqual(at, sorted(at))
        self.assertNotIn("#s-new", html, "明细是紧跟在下面的那个折叠（PR-5a），这一块不再放跳过去的链接")

    def test_a_rising_line_with_both_links(self):
        project = golden()
        top = project.rising[0]
        html = rv.section(result_of(project))
        self.assertIn(
            "<li><span class=pc-m>S-1001 · 「流量-话题甲」 · 第 1 天 · 85 条评论 · 比上次 +30</span>"
            "<span class=pc-s>起量 12-08 06:00（北京时间） · 已到线 · "
            f"<a href='{e(top.record_url)}' target=_blank rel='noopener noreferrer'>表里这一行</a> · "
            f"<a class='act see-post' href='{e(top.post_url)}' title='{e(top.post_url)}' target=_blank "
            "rel='noopener noreferrer'>看帖子</a></span></li>", html)
        self.assertIn("<li><span class=pc-m>「流量-话题甲」第二期 9 篇 2 爆</span></li>", html)
        self.assertIn("<li><span class=pc-m>S-1002 · 40 条评论 · 差 10 条 · 「流量-话题甲」</span></li>", html)

    def test_more_near_posts_point_to_the_detail(self):
        html = rv.section(result_of(rt.one(*[rt.near(comments=31 + i) for i in range(7)])))
        self.assertIn("<li><span class=pc-s>另 2 篇见明细</span></li>", html)

    def test_one_sentence_only_where_nothing_is_rising_or_near(self):
        for project in (rt.one(), rt.one(rt.row(comments=1)), rt.one(rt.surging(), the_line=rt.line(error="x")),
                        rt.one(rt.row(comments=1, missing={F.surge_time}))):
            with self.subTest(mode=project.mode):
                block = rv._project(project, rt.NOW_MS)
                self.assertIn(f"<p class=pc-say>{e(project.sentence)}</p>", block)
                for bad in ("pc-do", "pc-cards", "muted"):
                    self.assertNotIn(bad, block)

    def test_caveats_follow_the_sentence_in_grey(self):
        block = rv._project(rt.one(rt.row(comments=None), the_line=rt.line(overdue_rows=1)), rt.NOW_MS)
        self.assertIn("<p class=pc-say>近 3 天 1 篇新帖，没有冒头的。<span class=muted>（1 篇新帖还没有评论数；数是旧的）"
                      "</span></p>", block)

    def test_the_block_four_failure_line(self):
        html = rv.section(result_of(rt.one(rt.surging(), by_direction=None)))
        self.assertIn("<p class=pc-ct>这个方向第二期</p><ul><li><span class=pc-m>各方向第二期的数这一趟没算出来</span></li>",
                      html)

    def test_nothing_to_show(self):
        self.assertEqual(rv.section(None), "")
        self.assertEqual(rv.section(result_of()), "")

    def test_a_crash_only_costs_this_block_and_names_the_class(self):
        with mock.patch.object(rv.rising, "cards", side_effect=KeyError("secret 3,420")):
            html = rv.section(result_of(golden()))
        # 类名不上页面字，只在悬停提示里（12-14 前界面小改）。
        self.assertEqual(html, HEAD + "<p class=strat-flag title='KeyError'>这一块这次没算出来，别的块不受影响；刷新一次还这样就截图发 owner。</p>")
        self.assertEqual(rv.failed("ValueError"), HEAD + "<p class=strat-flag title='ValueError'>这一块这次没算出来，别的块不受影响；刷新一次还这样就截图发 owner。</p>")

    def test_the_window_follows_new_post_hours(self):
        with mock.patch.object(strategy, "NEW_POST_HOURS", 48):
            html = rv.section(result_of(rt.one(rt.surging())))
            self.assertTrue(html.startswith("<h2 id=s-rising>近 2 天有没有冒头的帖？ "), html[:80])
            self.assertIn("近 2 天 1 篇在冒头", html)
            self.assertIn("近 2 天有没有冒头的帖？", rv.failed("KeyError"))


class TestLinksAndEscaping(unittest.TestCase):
    def test_only_http_links(self):
        bad = rt.one(rt.surging(record_url="javascript:alert(1)", post_url="ftp://example.invalid/x"),
                     rt.surging(comments=60, record_url="", post_url=" javascript:alert(2)"),
                     rt.surging(comments=50, record_url="data:text/html,x", post_url="//example.invalid/x"))
        html = rv.section(result_of(bad))
        self.assertEqual(hrefs(html), [])
        for text in ("javascript", "ftp:", "data:text", "表里这一行", "打开"):
            self.assertNotIn(text, html)
        good = rv.section(result_of(rt.one(rt.surging(record_url="HTTPS://example.invalid/r?a=1&b=2",
                                                      post_url="http://example.invalid/p"))))
        self.assertEqual(hrefs(good), ["HTTPS://example.invalid/r?a=1&b=2", "http://example.invalid/p"])
        self.assertIn("a=1&amp;b=2", good)

    def test_everything_from_the_table_is_escaped(self):
        direction = "<script>alert(1)</script>"
        persona = "S-<b>1</b>'\""
        label = "DEMO_<i>x</i>"
        rows = [rt.surging(dirs=(direction,), persona=persona, table="tblX", label=label),
                rt.near(dirs=(direction, rt.A), persona=persona, table="tblX", label=label)]
        by_direction = rt.block4((direction, 3, 1), label=label, table="tblX")
        result = rising.build(rt.board_of(rows, [rt.line(label, "tblX")]), Settings(), by_direction,
                              now_ms=rt.NOW_MS)
        html = rv.section(result)
        for raw in ("<script>", "<b>1", "<i>x", "'\""):
            self.assertNotIn(raw, html)
        self.assertIn("DEMO_&lt;i&gt;x&lt;/i&gt;", html)
        self.assertIn(e(f"「{direction}」"), html)
        self.assertIn(e(persona), html)
        self.assertIn(e(f"「{direction}」本期 3 篇 1 爆"), html)

    def test_no_form_button_or_script(self):
        html = rv.section(result_of(*rt.every_project()))
        for bad in ("<form", "<button", "<script", "method=post", "<input"):
            self.assertNotIn(bad, html)


class TestBoostCard(unittest.TestCase):
    """投流记录卡（第 4 步 4a）：同一套类、同一个「表里这一行」链接、表里来的字一律转义。"""

    def test_the_card_on_the_page(self):
        html = rv.section(result_of(rt.one(rt.surging(), the_line=rt.boosted())))
        self.assertIn("<p class=pc-say>近 3 天 1 篇在冒头：S-1001（「流量-话题甲」），第 1 天 85 条评论。"
                      "本项目最近一次投流记录：12-05。</p>", html)
        self.assertIn("<div class=pc-card><p class=pc-ct>投流记录</p><ul>"
                      "<li><span class=pc-m>近 30 天 6 次 · 最近一次 12-05 · 其中「没投上」2 次</span></li>"
                      "<li><span class=pc-m>12-05 · 开投时间 · 跑完了</span><span class=pc-s>"
                      f"<a href='{e(rt.TABLE_URL)}&amp;record=recB07' target=_blank rel='noopener noreferrer'>"
                      "表里这一行</a></span></li>", html)
        self.assertIn("<li><span class=pc-s>另 2 格写了字但认不出日子</span></li>"
                      "</ul></div></div>", html)
        # 「不等于实际投没投」只在这一块的说明里写一次，卡里不再每个项目各写一遍。
        self.assertNotIn("不等于实际投没投", html[html.index("<div class=pc>"):])
        self.assertEqual(html.count(rising.BOOST_NOTE), 1)

    def test_only_http_row_links(self):
        bad = rt.one(rt.surging(record_url="", post_url=""),
                     the_line=rt.line(boosts=rt.LOG, table_url="javascript:alert(1)?table=tblP2"))
        html = rv.section(result_of(bad))
        self.assertEqual(hrefs(html), [])
        self.assertNotIn("javascript", html)

    def test_platform_and_result_from_the_table_are_escaped(self):
        log = rt.boosts.BoostLog(today=rt.TODAY, records=(rt.record("recB01", 12, 5, platform="<b>x</b>",
                                                                    result="'\"<i>"),))
        html = rv.section(result_of(rt.one(rt.surging(), the_line=rt.boosted(log))))
        for raw in ("<b>x", "<i>", "'\""):
            self.assertNotIn(raw, html)
        self.assertIn(e("12-05 · 开投时间 · <b>x</b> · '\"<i>"), html)

    def test_no_card_but_the_half_where_nothing_is_rising_or_near(self):
        block = rv._project(rt.one(the_line=rt.boosted()), rt.NOW_MS)
        self.assertIn("<p class=pc-say>近 3 天没有新帖。本项目最近一次投流记录：12-05。</p>", block)
        self.assertNotIn("pc-cards", block)


class TestDesignRules(unittest.TestCase):
    def pages(self):
        return rv.section(result_of(*rt.every_project())) + rv.failed("KeyError")

    def test_no_inline_style_no_hex_no_emoji(self):
        html = self.pages()
        self.assertNotIn("style=", html)
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b", html), [])
        bad = {ch for ch in html if ord(ch) > 0x2100 and unicodedata.category(ch) == "So"}
        self.assertEqual(bad, set())

    def test_a_space_between_a_number_and_a_chinese_unit(self):
        text = re.sub(r"<[^>]+>", "", self.pages())
        self.assertEqual(re.findall(r"\d(天|行|个|条|次|张|轮|篇|处|段|小时)", text), [])

    def test_no_causal_words_in_the_block(self):
        text = re.sub(r"<[^>]+>", "", self.pages())
        for word in (*rt.pc.CAUSAL, *rt.NOT_OURS):
            self.assertNotIn(word, text, word)

    def test_only_existing_classes(self):
        """这一块不加新样式：用到的类都是块②、块④和页面本来就有的。"""
        css = re.sub(r"/\*.*?\*/", "", panel_view._STYLE, flags=re.S)
        found = set()
        for value in re.findall(r"class=('[^']*'|[\w-]+)", self.pages()):
            found.update(value.strip("'").split())
        self.assertTrue(found)
        for name in sorted(found):
            with self.subTest(cls=name):
                self.assertRegex(css, r"\." + re.escape(name) + r"(?![\w-])")


def page(board_, **kw) -> str:
    return panel_view.strategy_page(board=board_, error="", fetched_at=NOW.timestamp(), **kw)


class TestOnThePage(unittest.TestCase):
    def setUp(self):
        self.board = build(snap([rec("a", xhs(1), days=1)], label="DEMO", table_id="tblDEMO"))

    def test_empty_means_the_page_is_unchanged(self):
        before = page(self.board, period_html="<h2 id=s-period>这一期做出来没有</h2>", periods={})
        self.assertEqual(page(self.board, period_html="<h2 id=s-period>这一期做出来没有</h2>", periods={},
                              rising_html=""), before)
        self.assertNotIn("s-rising", before)
        self.assertEqual(panel_view.strategy_page(board=None, error="", fetched_at=0, rising_html=""),
                         panel_view.strategy_page(board=None, error="", fetched_at=0))

    def test_before_every_other_block(self):
        html = page(self.board, period_html="<h2 id=s-period>这一期做出来没有</h2>",
                    direction_html="<h2 id=s-direction>各方向这一期怎么样？</h2>", periods={},
                    rising_html=rv.section(result_of(golden())))
        # PR-5a：清单②收进紧跟块①的折叠，项目条挪到「自己查」下面。
        at = [html.index(mark) for mark in ("<header class=ph>", "<h2 id=s-rising>", "<h2 id=s-new>",
                                            "<h2 id=s-period>", "<h2 id=s-direction>", "<h2 id=s-self>",
                                            "<h2 id=s-proj>")]
        self.assertEqual(at, sorted(at))
        self.assertEqual(html.count("<h2 id=s-new>"), 1, "页头链接跳过去的地方在")

    def test_after_the_stale_banner_and_the_read_error(self):
        board_ = build(snap([rec("a", xhs(1), days=1, checked_hours=200)], label="DEMO", table_id="tblDEMO"))
        html = panel_view.strategy_page(board=board_, error="超时", fetched_at=NOW.timestamp(),
                                        rising_html=rv.section(result_of(golden())))
        self.assertLess(html.index("这些项目的数是旧的"), html.index("<h2 id=s-rising>"))
        self.assertLess(html.index("上一次读飞书没读成"), html.index("<h2 id=s-rising>"))


class TestRoute(unittest.TestCase):
    """真起一个面板服务：/strategy 和 /api/strategy 的块①用清单②那一份帖子、块④那一份数（只算一次）。"""

    @classmethod
    def setUpClass(cls):
        quiet = mock.patch.object(panel.PanelHandler, "log_message", lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)
        frozen = mock.patch.object(panel, "datetime", FrozenDatetime)
        frozen.start()
        cls.addClassCleanup(frozen.stop)
        surge = ms(NOW - timedelta(hours=8))
        cls.table = SpyTable([
            rec("r1", xhs(1), days=1, comments=85, persona="S-1001",
                **{DIRECTION: TOPIC_A, F.surge_time: surge, F.previous_comment_count: 55}),
            rec("r2", xhs(2), days=1, comments=40, persona="S-1002", **{DIRECTION: TOPIC_B, boosts.OPS_MARK: "准备投流"}),
            rec("r3", xhs(3), days=10, tags=("爆贴",),
                **{DIRECTION: TOPIC_A, boosts.START: ms(NOW - timedelta(days=9)), boosts.PLATFORM: "聚光"})],
            table_id="tblDEMO")
        meta = cls.table.fields_meta.return_value
        meta[DIRECTION] = {"type": 3, "ui_type": "", "options": None}
        meta[boosts.START] = {"type": 5, "ui_type": "", "options": None}
        meta[boosts.PLATFORM] = {"type": 3, "ui_type": "", "options": ["聚光"]}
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

    def block(self, html):
        start = html.index("<h2 id=s-rising>")
        return html[start:html.index("<details class='fold strat-detail'>", start)]

    def test_the_block_on_the_page(self):
        before = list(self.table.method_calls)
        with mock.patch.object(panel.directions, "build", wraps=directions.build) as spy:
            html = self._get("/strategy")
        self.assertEqual(spy.call_count, 1, "块④只算一次，块①用同一份")
        block = self.block(html)
        self.assertIn("<p class=pc-h><b>DEMO</b></p>", block)
        self.assertIn("<p class=pc-say>近 3 天 1 篇在冒头：S-1001（「流量-话题甲」），第 1 天 85 条评论（比上次 +30）。"
                      "这个方向本期已出 1 篇爆（共 2 篇）。另 1 篇快到线。本项目最近一次投流记录：11-29。</p>", block)
        self.assertIn("<p class=pc-ct>这个方向本期</p>", block)
        self.assertIn("<p class=pc-ct>投流记录</p><ul><li><span class=pc-m>近 30 天 1 次 · 最近一次 11-29 · "
                      "其中「没投上」0 次</span></li><li><span class=pc-m>11-29 · 开投时间 · 聚光</span>", block)
        self.assertIn("<li><span class=pc-s>另 1 格写了字但认不出日子</span></li>", block)
        self.assertLess(html.index("<h2 id=s-rising>"), html.index("<h2 id=s-new>"))
        self.assertLess(html.index("<h2 id=s-new>"), html.index("<h2 id=s-direction>"))
        self.assertEqual(self.table.method_calls, before, "不另读、不写业务表")

    def test_the_json(self):
        with mock.patch.object(panel.directions, "build", wraps=directions.build) as spy:
            payload = json.loads(self._get("/api/strategy"))
        self.assertEqual(spy.call_count, 1, "块④只算一次，by_direction 和 rising 用同一份")
        (item,) = payload["rising"]
        self.assertEqual((item["project"], item["table_id"], item["mode"]), ("DEMO", "tblDEMO", rising.MODE_RISING))
        self.assertEqual((item["rising_count"], item["near_count"], item["new_count"]), (1, 1, 2))
        self.assertEqual([p["record_id"] for p in item["posts"]], ["r1"])
        listed = {p["record_id"]: p for p in payload["new_posts"]}
        for post in item["posts"]:
            self.assertEqual(post, {k: listed[post["record_id"]][k] for k in post}, "和清单② JSON 同样的键、同样的值")
        self.assertIn("by_direction", payload)
        self.assertTrue(payload["by_direction"])
        self.assertEqual(item["boosts"], {"last_day": "11-29", "count_30d": 1, "not_placed_30d": 0, "unreadable": 1,
                                          "columns_missing": False})
        text = json.dumps(item["boosts"], ensure_ascii=False)
        for raw in ("聚光", "准备投流", "r3", "开投时间"):
            self.assertNotIn(raw, text)

    def test_a_crash_only_costs_this_block_and_logs_only_the_class(self):
        logs = []
        with mock.patch.object(panel.PanelHandler, "log_message",
                               lambda self, fmt, *args: logs.append(fmt % args)), \
                mock.patch.object(panel.rising, "build", side_effect=KeyError("secret S-1001")):
            html = self._get("/strategy")
            payload = json.loads(self._get("/api/strategy"))
        self.assertIn(rv.failed("KeyError"), html)
        for mark in ("<h2 id=s-proj>", "<h2 id=s-new>", "<h2 id=s-direction>", "<h2 id=s-self>"):
            self.assertIn(mark, html)
        self.assertNotIn("secret", html)
        self.assertIsNone(payload["rising"])
        self.assertTrue(payload["by_direction"], "块④照常")
        self.assertIn("new_posts", payload)
        ours = [line for line in logs if "冒头" in line]
        self.assertEqual(ours, ["「近 3 天有没有冒头的帖」算不出来：KeyError"] * 2)
        self.assertFalse([line for line in logs if "secret" in line])

    def test_block_four_failing_still_shows_block_one(self):
        with mock.patch.object(panel.directions, "build", side_effect=KeyError("secret")):
            html = self._get("/strategy")
            payload = json.loads(self._get("/api/strategy"))
        block = self.block(html)
        self.assertIn("<p class=pc-say>近 3 天 1 篇在冒头：S-1001（「流量-话题甲」），第 1 天 85 条评论（比上次 +30）。"
                      "另 1 篇快到线。本项目最近一次投流记录：11-29。</p>", block)
        self.assertIn("各方向本期的数这一趟没算出来", block)
        self.assertIsNone(payload["by_direction"])
        self.assertEqual(payload["rising"][0]["mode"], rising.MODE_RISING)


if __name__ == "__main__":
    unittest.main()
