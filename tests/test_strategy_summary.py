"""策略面板页头「复制小结」（收尾第 2 步 PR-5b）的单测。

数全是编的：项目 DEMO_phase2 / DEMO，方向「流量-话题甲」「产品-话题乙」，素人编号 S-1001 这种。块①～④借各自测试里的
那份场景（tests/test_rising_view.golden、tests/test_period_check.golden、tests/test_after_burst.golden、
tests/test_directions_view.compared），路由那一组照 tests/test_after_burst_view.TestRoute 的写法真起一个面板服务。

钉的几件事：
* 那段字一行一句、顺序固定：页头那一行（时刻 + 「搜索指数填到 …」那一小段）→「今天要你定的」→ 块①～④页面上有的
  （问题一行，一个项目一行「项目名：那一句」）；搜索可见、名单、卡片、链接都不进来；纯文本（没有 <，转义只还原一次）；
* 每块的 summary_lines 和页面上 pc-say 那一句一字不差（路由上整段字也是照页面上那几块拼出来的）；
* 不在页面上、或者只有一句说明没有项目那一句的块不写；页面上是「没算出来」那一句的块写一行「（这一块这次没算出来）」；
* 按钮用这一页现成的 data-copy 脚本，复制的是页头一个只读、藏着的 textarea（和「复制这几条」一样）；
  读表之前（board 是 None）没有按钮；/api/strategy 不变。
"""

import html as html_mod
import json
import re
import threading
import unicodedata
import unittest
import urllib.error
import urllib.request
from datetime import date, timedelta
from unittest import mock

from xhsearch import after_burst as ab
from xhsearch import after_burst_view as av, directions_view as dv, manual_numbers, panel, panel_view
from xhsearch import period_view as pv, rising_view as rv
from xhsearch.config import Settings

from tests import test_after_burst as at
from tests import test_directions_view as dvt
from tests import test_period_check as pcs
from tests import test_rising as rt
from tests import test_rising_view as rvt
from tests.test_manual_panel import StubFeed
from tests.test_panel import GOOD_PASSWORD
from tests.test_strategy import F, NOW, FrozenDatetime, SpyTable, build, ms, rec, snap, xhs
from tests.test_strategy_directions import DIRECTION, TOPIC_A, TOPIC_B

BUTTON = "<button type=button class=sm data-copy=copySummary>复制小结</button>"
TEXTAREA = "<textarea id=copySummary class=daily-text readonly hidden>"
BLOCKS = (("s-rising", rv), ("s-period", pv), ("s-after", av), ("s-direction", dv))


def plain(text_html: str) -> str:
    return html_mod.unescape(re.sub(r"<[^>]+>", "", text_html))


def said(block_html: str) -> list:
    """页面上一块里每个项目的 (项目名, pc-say 那一句的纯文本)。"""
    labels = re.findall(r"<p class=pc-h><b>(.*?)</b>", block_html)
    says = re.findall(r"<p class=pc-say>(.*?)</p>", block_html)
    return [(plain(label), plain(say)) for label, say in zip(labels, says, strict=True)]


def copied(page: str) -> list:
    """「复制小结」复制的那段字（textarea 里的字，转义还原一次），一行一个。"""
    raw = re.search(TEXTAREA + r"(.*?)</textarea>", page, re.S).group(1)
    return html_mod.unescape(raw).split("\n")


def four():
    """块①～④各一份结果（都是 DEMO_phase2；块①另有一个只有一句、带灰字的项目 DEMO）。"""
    quiet = rt.one(rt.row(comments=None, label="DEMO", table="tblD"),
                   the_line=rt.line(label="DEMO", table="tblD", overdue_rows=1))
    return (rvt.result_of(rvt.golden(), quiet), pcs.golden(), ab.Result(projects=[at.golden()[0]]),
            dvt.result_of(dvt.compared()))


def blocks_of(rising, period, after, direction):
    return [(rv.title(), rv.summary_lines(rising)), (pv.BLOCK_TITLE, pv.summary_lines(period)),
            (av.BLOCK_TITLE, av.summary_lines(after)), (dv.BLOCK_TITLE, dv.summary_lines(direction))]


def board():
    return build(snap([rec("a", xhs(1), days=1, comments=35), rec("b", xhs(2), tags=["爆贴"], pin="无置顶", days=2)],
                      label="DEMO_phase2", table_id="tblP2"))


def page(blocks=(), **kw) -> str:
    return panel_view.strategy_page(board=kw.pop("board_", None) or board(), error="", fetched_at=NOW.timestamp(),
                                    summary_blocks=blocks, **kw)


class TestSummaryLines(unittest.TestCase):
    """每块的 summary_lines 就是页面上那几句：同一批项目、同一句，一字不差。"""

    def test_each_block_says_what_its_page_says(self):
        rising, period, after, direction = four()
        sections = {"s-rising": rv.section(rising), "s-period": pv.section(period),
                    "s-after": av.section(after), "s-direction": dv.section(direction)}
        results = {"s-rising": rising, "s-period": period, "s-after": after, "s-direction": direction}
        for anchor, module in BLOCKS:
            with self.subTest(block=anchor):
                lines = module.summary_lines(results[anchor])
                self.assertTrue(lines)
                self.assertEqual(lines, said(sections[anchor]))

    def test_the_grey_caveats_follow_the_sentence_as_on_the_page(self):
        rising = four()[0]
        self.assertEqual(rv.summary_lines(rising)[1],
                         ("DEMO", "近 3 天 1 篇新帖，没有冒头的。（1 篇新帖还没有评论数；数是旧的）"))

    def test_blocks_that_are_not_on_the_page_or_have_no_sentence_give_nothing(self):
        self.assertEqual(rv.summary_lines(None), [])
        self.assertEqual(rv.summary_lines(rvt.result_of()), [])
        self.assertEqual(dv.summary_lines(None), [])
        self.assertEqual(dv.summary_lines(dvt.result_of()), [])
        # 块②、块③在页面上，但只有一句说明（没接登记表、表还没建、没有搜索指数），没有项目那一句。
        self.assertEqual(pv.summary_lines(None), [])
        self.assertEqual(pv.summary_lines(pcs.scene([], {"tblP2": ("2026-11-10", "2026-12-09")}, state="missing")), [])
        self.assertEqual(pv.summary_lines(pcs.scene([], {}, tables=())), [])
        self.assertEqual(av.summary_lines(None), [])
        self.assertEqual(av.summary_lines(ab.Result(no_index=True)), [])


class TestSummaryText(unittest.TestCase):
    def test_the_whole_text_with_all_four_blocks(self):
        rising, period, after, direction = four()
        html = page(blocks_of(rising, period, after, direction), period_head=pv.head_bit(period),
                    rising_html=rv.section(rising), period_html=pv.section(period), after_html=av.section(after),
                    direction_html=dv.section(direction), search_daily_html="<h2 id=s-search>搜索可见</h2>", periods={})
        self.assertEqual(copied(html), [
            "策略面板小结（内部，勿外发）· 面板 14:00 读的飞书 · 搜索指数填到 12-13",
            "今天要你定的：近 72 小时的新帖里 1 篇离线不到 20 条，投流 / 加评论 / 不动",
            "近 3 天有没有冒头的帖？",
            "DEMO_phase2：近 3 天 1 篇在冒头：S-1001（「流量-话题甲」），第 1 天 85 条评论（比上次 +30）。"
            "这个方向第二期已出 2 篇爆（共 9 篇）。另 1 篇快到线。（1 篇新帖还没有评论数）",
            "DEMO：近 3 天 1 篇新帖，没有冒头的。（1 篇新帖还没有评论数；数是旧的）",
            "这一期做出来没有",
            "DEMO_phase2：没拉起来：第二期日均 111，比开始前 7 天（127）低 13%，比第一期（151）低 27%。",
            "爆贴之后搜索动没动？",
            "DEMO_phase2：第二期 6 篇爆贴按起量日分 3 组，起量后 3 天比前 7 天：12-03/04 组 +28，12-07 组 −22，"
            "12-11/12 组 +76。3 组前后表里都没有投流记录。另 1 篇表里没有起量时间，没分组。数在这，拉没拉动，策略判。",
            "各方向这一期怎么样？",
            "DEMO_phase2：第二期流量 4 篇出 1 爆，全在「流量-话题甲」（3 篇）；另 1 个流量方向 1 篇 0 爆。"
            "产品 1 篇是承接帖，不按爆算。",
        ])
        text = "\n".join(copied(html))
        # 页面上有、但不是答案的都不进来：名单（链接、表里这一行）、卡片、搜索可见、「↓」链接。
        # 在冒头那一篇的素人编号在块①那一句里（12-13 交接前加：发到群里执行才知道是哪篇），别的编号不进来。
        self.assertEqual(text.count("S-1001"), 1)
        for bad in ("<", "http", "xiaohongshu", "S-1002", "rec", "tbl", "↓", "表里这一行", "打开",
                    "搜索可见", "要交给执行的", "在冒头的帖（", "每组搜索指数", "&lt;", "&amp;"):
            self.assertNotIn(bad, text)
        # 每一行都是页面上的字：小标那一行、第一句、各块的问题和那几句。
        self.assertIn("面板 14:00 读的飞书", plain(html))
        for _anchor, module in BLOCKS:
            self.assertIn(module.BLOCK_TITLE if module is not rv else rv.title(), text)

    def test_the_head_bit_and_the_first_sentence_are_the_pages(self):
        ended = (("DEMO_phase1", date(2026, 12, 7)),)
        html = page(period_head=" · 搜索指数填到 <span class=bad>12-06</span>（有 2 天是截图读数）", ended=ended)
        first, decide = copied(html)
        self.assertEqual(first, "策略面板小结（内部，勿外发）· 面板 14:00 读的飞书 · 搜索指数填到 12-06（有 2 天是截图读数）")
        # 「看这一期 ↓」「看是哪几篇 ↓」两个跳转链接连同前面的空格拿掉，句子里别的字一个不少。
        self.assertEqual(decide, "今天要你定的：DEMO_phase1 执行期 12-07 结束了 → 定下一期拿什么接搜索；"
                                 "近 72 小时的新帖里 1 篇离线不到 20 条，投流 / 加评论 / 不动")
        page_decide = re.search(r"<p class=strat-decide>(.*?)</p>", html).group(1)
        self.assertIn("看这一期 ↓</a>", page_decide)
        # 只有执行期结束了那半句时，句号紧接着。
        quiet = build(snap([rec("a", xhs(1), days=1, comments=5)], label="DEMO_phase2", table_id="tblP2"))
        self.assertEqual(copied(page(board_=quiet, ended=ended))[1],
                         "今天要你定的：DEMO_phase1 执行期 12-07 结束了 → 定下一期拿什么接搜索。"
                         "近 72 小时 1 篇新帖，没有在冒头或离线不到 20 条的。")

    def test_without_the_search_index_only_the_time(self):
        self.assertEqual(copied(page())[0], "策略面板小结（内部，勿外发）· 面板 14:00 读的飞书")
        self.assertEqual(copied(page(period_head=" · 搜索指数表还没建"))[0],
                         "策略面板小结（内部，勿外发）· 面板 14:00 读的飞书 · 搜索指数表还没建")

    def test_grey_text_in_the_first_sentence_stays(self):
        broken = panel_view.summary.ProjectSnapshot(label="项目E", app_token="bascE", table_id="tblE",
                                                    error="读记录失败：超时")
        quiet = build(snap([rec("a", xhs(1), days=1, comments=35)], label="DEMO_phase2", table_id="tblP2"), broken)
        self.assertEqual(copied(page(board_=quiet))[1],
                         "今天要你定的：近 72 小时的新帖里 1 篇离线不到 20 条，投流 / 加评论 / 不动"
                         "（1 个项目这一趟没读全，可能不止这些）")

    def test_unescaped_once(self):
        # 表里来的字带 & < 引号：页面上转义一次，textarea 里再转义一次；复制出来的是原样，不是 &amp; 也不是 <b>。
        ended = (("DEMO&<甲>", date(2026, 12, 7)),)
        blocks = [(rv.title(), [("项目\"甲\"&乙", "一句「A&B」<没有标签>。")])]
        html = page(blocks, ended=ended)
        raw = re.search(TEXTAREA + r"(.*?)</textarea>", html, re.S).group(1)
        self.assertIn("项目&quot;甲&quot;&amp;乙：一句「A&amp;B」&lt;没有标签&gt;。", raw)
        self.assertNotIn("&amp;amp;", raw)
        lines = copied(html)
        self.assertTrue(lines[1].startswith("今天要你定的：DEMO&<甲> 执行期 12-07 结束了"), lines[1])
        self.assertEqual(lines[3], "项目\"甲\"&乙：一句「A&B」<没有标签>。")


class TestMissingAndFailed(unittest.TestCase):
    def test_empty_blocks_are_skipped_and_failed_blocks_say_so(self):
        rising, period, after, direction = four()
        blocks = [(rv.title(), []), (pv.BLOCK_TITLE, None), (av.BLOCK_TITLE, av.summary_lines(after)),
                  (dv.BLOCK_TITLE, [])]
        lines = copied(page(blocks))
        self.assertEqual(lines[2:], ["这一期做出来没有", "（这一块这次没算出来）", "爆贴之后搜索动没动？",
                                     "DEMO_phase2：" + at.GOLDEN_SENTENCE])
        self.assertNotIn(rv.title(), lines)
        self.assertNotIn(dv.BLOCK_TITLE, lines)

    def test_the_same_sentence_in_every_project_is_one_line(self):
        # 块③④各项目那一句都一样时，summary_lines 给 [("", 「N 个项目一样：…」)]：小结里那一行不带项目名、不带「：」。
        quiet, _ = at.one([])
        lines = copied(page([(av.BLOCK_TITLE, av.summary_lines(ab.Result(projects=[quiet, quiet])))]))
        self.assertEqual(lines[2:], ["爆贴之后搜索动没动？", "2 个项目一样：" + quiet.sentence])

    def test_no_blocks_still_gives_the_two_lines(self):
        self.assertEqual(len(copied(page())), 2)

    def test_no_button_before_the_first_read(self):
        html = panel_view.strategy_page(board=None, error="", fetched_at=0, summary_blocks=[(rv.title(), None)])
        for bad in ("copySummary", "复制小结", "<textarea"):
            self.assertNotIn(bad, html)
        self.assertIn("<header class=ph><p class=eb>策略 · 内部，勿外发 · 飞书还没读到</p><h1 class=dsp>策略面板</h1>"
                      "<p class=lede>这一页只看不改、不花钱。</p></header>", html)


class TestButton(unittest.TestCase):
    def test_at_the_end_of_the_eyebrow_with_a_hidden_readonly_target(self):
        html = page(period_head=" · 搜索指数填到 12-13")
        header = html[html.index("<header class=ph>"):html.index("</header>")]
        self.assertRegex(header, r"^<header class=ph><p class=eb>策略 · 内部，勿外发 · 飞书 \d\d:\d\d 读的 "
                         + re.escape(f"{BUTTON}</p><label class=sr-only for=copySummary>策略面板小结</label>{TEXTAREA}"))
        # 「搜索指数填到 …」不在小标里了（12-14 前界面小改）：在标题和第一句下面单占一行。
        self.assertIn("<p class=eb>搜索指数填到 12-13</p>", header)
        self.assertLess(header.index("<p class=strat-decide>"), header.index("<p class=eb>搜索指数填到 12-13</p>"))
        # 不在标题和第一句中间另占一行：按钮在小标那一行里，textarea 藏着，h1 后面紧跟第一句。
        self.assertLess(header.index(BUTTON), header.index("<h1"))
        self.assertIn("<h1 class=dsp>策略面板</h1><p class=strat-decide>", header)
        self.assertEqual(html.count("data-copy=copySummary"), 1)
        self.assertEqual(html.count("id=copySummary"), 1)

    def test_same_copy_target_as_the_pin_tables(self):
        # 「复制这几条」那几个 textarea 也是 class=daily-text readonly hidden：同一个脚本、同一个退路。
        html = page()
        self.assertIn("<textarea id=copyLive class=daily-text readonly hidden>", html)
        script = panel_view._STRATEGY_SCRIPT
        self.assertIn('document.querySelectorAll("button[data-copy]")', script)
        self.assertIn("document.getElementById(b.dataset.copy)", script)
        self.assertIn("navigator.clipboard.writeText(src.value)", script)
        # 浏览器不让自动复制时：把藏着的 textarea 摊开、选中，自己复制。
        self.assertIn("function manual(){ src.hidden = false; src.focus(); src.select(); }", script)
        self.assertNotIn("fetch", script)

    def test_reuses_existing_styles_only(self):
        html = page()
        style = html[html.index("<style>"):html.index("</style>")]
        self.assertNotIn("copySummary", style)
        self.assertNotIn("summary-", style)
        bad = {ch for ch in html if ord(ch) > 0x2100 and unicodedata.category(ch) == "So"}
        self.assertEqual(bad, set())


class TestRoute(unittest.TestCase):
    """真起一个面板服务（数照 tests/test_after_burst_view.TestRoute）：四块都在页面上时，那段字就是页面上那几块的句子。"""

    @classmethod
    def setUpClass(cls):
        quiet = mock.patch.object(panel.PanelHandler, "log_message", lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)
        frozen = mock.patch.object(panel, "datetime", FrozenDatetime)
        frozen.start()
        cls.addClassCleanup(frozen.stop)
        cls.table = SpyTable([
            rec("r1", xhs(1), days=10, tags=("爆贴",), **{DIRECTION: TOPIC_A, F.surge_time: ms(NOW - timedelta(days=8))}),
            rec("r2", xhs(2), days=7, **{DIRECTION: TOPIC_B}),
            rec("r3", xhs(3), days=5, tags=("爆贴",), **{DIRECTION: TOPIC_A}),
            rec("r4", xhs(4), days=1, comments=35, **{DIRECTION: TOPIC_A})], table_id="tblDEMO")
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

    @staticmethod
    def expected(html: str) -> list:
        """照页面上看得见的字拼：小标那一行的时刻和搜索指数那一小段、第一句（去掉「↓」链接）、块①～④每个项目那一句。"""
        eyebrow = re.search(r"<p class=eb>策略 · 内部，勿外发 · (.*?) <button", html).group(1)
        read_at = re.search(r"飞书 (.*?) 读的", eyebrow).group(1)
        # 「搜索指数填到 …」在标题下面单占一行（12-14 前界面小改），小结里还是接在时刻后面。
        period = re.search(r"</h1>.*?<p class=eb>(搜索指数.*?)</p>", html)
        head = f" · {plain(period.group(1))}" if period else ""
        decide = re.search(r"<p class=strat-decide>(.*?)</p>", html).group(1)
        lines = [f"策略面板小结（内部，勿外发）· 面板 {read_at} 读的飞书{head}",
                 plain(re.sub(r" <a href='#[^']*'>[^<]*↓</a>", "", decide))]
        heads = [m.start() for m in re.finditer(r"<h2 id=", html)]
        for anchor, module in BLOCKS:
            start = html.find(f"<h2 id={anchor}>")
            if start < 0:
                continue
            block = html[start:min(h for h in heads + [len(html)] if h > start)]
            question = rv.title() if module is rv else module.BLOCK_TITLE
            if re.search(r"<p class=strat-flag[ >]", block) and "<p class=sub>" not in block:
                lines += [question, "（这一块这次没算出来）"]
            elif said(block):
                lines.append(question)
                lines += [f"{label}：{say}" for label, say in said(block)]
        return lines

    def test_the_text_is_the_pages_sentences(self):
        self.use(self.ready())
        before = list(self.table.method_calls)
        html = self._get("/strategy")
        lines = copied(html)
        self.assertEqual(lines, self.expected(html))
        self.assertEqual([x for x in lines if not x.startswith("DEMO：")][2:],
                         ["近 3 天有没有冒头的帖？", "这一期做出来没有", "爆贴之后搜索动没动？", "各方向这一期怎么样？"])
        self.assertTrue(lines[0].endswith("读的飞书 · 搜索指数填到 12-07"), lines[0])
        self.assertEqual(sum(x.startswith("DEMO：") for x in lines), 4, lines)
        self.assertEqual(self.table.method_calls, before, "不另读、不写业务表")
        # /api/strategy 不变：没有这段字。
        api = self._get("/api/strategy")
        self.assertNotIn("小结", api)
        self.assertNotIn("copySummary", api)
        json.loads(api)

    def test_a_failed_block_is_one_line_like_the_page(self):
        self.use(self.ready())
        with mock.patch.object(panel.after_burst, "build", side_effect=KeyError("secret")):
            html = self._get("/strategy")
        self.assertIn(av.failed("KeyError"), html)
        lines = copied(html)
        self.assertEqual(lines, self.expected(html))
        at_ = lines.index("爆贴之后搜索动没动？")
        self.assertEqual(lines[at_ + 1], "（这一块这次没算出来）")
        self.assertNotIn("secret", "\n".join(lines))
        self.assertNotIn("KeyError", "\n".join(lines))

    def test_without_the_search_index_blocks_two_and_three_are_left_out(self):
        self.use(None)
        html = self._get("/strategy")
        lines = copied(html)
        self.assertEqual(lines, self.expected(html))
        self.assertIn("<h2 id=s-period>", html)
        self.assertNotIn("这一期做出来没有", lines, "页面上只有一句「没开」，没有项目那一句")
        self.assertNotIn("爆贴之后搜索动没动？", lines)
        self.assertIn("近 3 天有没有冒头的帖？", lines)
        self.assertIn("各方向这一期怎么样？", lines)


if __name__ == "__main__":
    unittest.main()
