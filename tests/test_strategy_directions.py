"""策略面板：清单②多一列「方向」、「自己查（数据大库）」那一块——2026-12 策略面板改版第 2 步 2a。

全是编的数据：项目叫 DEMO / ZETA，表是 tblDEMO / tblZETA，方向值是「流量-话题甲」「产品-话题乙」「贴型A」「款式B」，
素人编号 S-1001 这种。辅助函数和时钟（NOW = 北京时间 12-08 14:00）借 tests/test_strategy.py 的。

钉的几件事：
* 清单②「方向」一格：原值照列，几个值用「、」连；空着写「—」；表里没有这一列的也写「—」、title 说明，
  并记在这一行的 missing 里（和「撰稿人」一个做法：这几行的表都没有时整列不显示）；/api/strategy 每行带 directions；
* 「自己查（数据大库）」：项目条上每个项目一行四个链接（本期爆贴按方向 · 差一点到线的 · 近 7 天按方向 ·
  本期掉了的），「本期」= 流量看板存着的这张表的执行期，没设的按最近 30 天并小字说一句；执行期还没读到也说；
* 链接点过去，数据大库读回来的条件就是那几样，没有看不懂的；
* 放在「这一期做出来没有」后面（PR-5a 起在搜索可见下面、项目条上面）、默认展开；只是普通链接：不多读飞书、不多按钮表单。
"""

import json
import re
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock
from urllib.parse import parse_qs, urlencode, urlparse

from xhsearch import board, manual_numbers, panel, panel_view, strategy, summary
from xhsearch.config import Settings

from tests.test_manual_numbers import MemoryStore
from tests.test_panel import GOOD_PASSWORD
from tests.test_strategy import (F, NOW, NOW_MS, PERSONA, FrozenDatetime, SpyTable, build, rec,
                                 snap, visible_text, xhs)

TOPIC_A = "流量-话题甲"
TOPIC_B = "产品-话题乙"
KIND = "贴型A"
STYLE = "款式B"
DIRECTION = summary.DIRECTION_COLUMN
NO_COLUMN = "<span class=muted title='这张表没有「方向」这一列'>—</span>"
PERIOD = board.Period("2026-12-01", "2026-12-20")


def page(board_, **kw) -> str:
    return panel_view.strategy_page(board=board_, error="", fetched_at=NOW.timestamp(), **kw)


def new_section(html: str) -> str:
    start = html.index("<h2 id=s-new>")
    return html[start:html.index("</table>", start)]


def self_section(html: str) -> str:
    start = html.index("<h2 id=s-self>")
    end = html.index("</p>", html.index("<p class=strat-self>", start))
    return html[start:end + len("</p>")]


def demo(**kw):
    return snap([rec("a", xhs(1), days=1, comments=35, **{DIRECTION: [TOPIC_A, STYLE, TOPIC_A]}),
                 rec("b", xhs(2), days=1, comments=20, **{"笔记方向": f" {TOPIC_B} "}),
                 rec("c", xhs(3), days=1, comments=10)], label="DEMO", table_id="tblDEMO", **kw)


def zeta():
    """这张表没有「方向」那一列。"""
    project = snap([rec("z", xhs(9), days=1, comments=5)], label="ZETA", table_id="tblZETA")
    project.columns = frozenset({F.link, F.publish_time, F.comment_count, F.last_updated, PERSONA,
                                 summary.WRITER_COLUMN})
    return project


# ---------------------------------------------------------------- 清单② 方向一格

class TestNewPostsColumn(unittest.TestCase):
    def test_rows_carry_the_values(self):
        rows = {r.record_id: r for r in build(demo(), zeta()).new_posts}
        self.assertEqual(rows["a"].directions, (TOPIC_A, STYLE))
        self.assertEqual(rows["b"].directions, (TOPIC_B,))
        self.assertEqual(rows["c"].directions, ())
        self.assertNotIn(DIRECTION, rows["a"].missing)
        self.assertIn(DIRECTION, rows["z"].missing)

    def test_the_cells(self):
        html = new_section(page(build(demo(), zeta())))
        self.assertIn("<th>为什么在这</th><th>方向</th><th>发布第几天</th>", html)
        self.assertIn(f"<td class=c-dir>{TOPIC_A}、{STYLE}</td>", html)
        self.assertIn(f"<td class=c-dir>{TOPIC_B}</td>", html)
        self.assertIn("<td class=c-dir><span class=muted>—</span></td>", html)
        self.assertIn(f"<td class=c-dir>{NO_COLUMN}</td>", html)
        self.assertEqual(html.count("<td class=c-dir>"), 4)
        self.assertNotIn("<td class=c-dir><span class=muted title='这张表没有「方向」这一列'>待核实", html)

    def test_hidden_when_no_table_has_it(self):
        board_ = build(zeta())
        self.assertFalse(board_.direction_column)
        html = new_section(page(board_))
        self.assertNotIn("<th>方向</th>", html)
        self.assertNotIn("c-dir", html)
        self.assertTrue(build(demo()).direction_column)

    def test_escaped(self):
        bad = "<img src=x onerror=alert(1)>"
        html = page(build(snap([rec("a", xhs(1), days=1, **{DIRECTION: bad})])))
        self.assertNotIn(bad, html)
        self.assertIn("&lt;img src=x", new_section(html))

    def test_json(self):
        payload = json.loads(json.dumps(strategy.board_json(build(demo(), zeta()))))
        rows = {r["record_id"]: r for r in payload["new_posts"]}
        self.assertEqual(rows["a"]["directions"], [TOPIC_A, STYLE])
        self.assertEqual(rows["c"]["directions"], [])
        self.assertEqual(rows["z"]["directions"], [])
        self.assertIn(DIRECTION, rows["z"]["missing_columns"])
        self.assertNotIn(DIRECTION, rows["a"]["missing_columns"])

    def test_phone_card(self):
        style = panel_view._STYLE
        phone = style[style.index(".tablewrap.strat-wrap{overflow-x:visible}"):]
        self.assertIn('.strat-new td.c-dir::before{content:"· 方向 "', phone)


# ---------------------------------------------------------------- 自己查：四个链接

def parsed(params):
    return board.parse_query(parse_qs(urlparse("/data?" + urlencode(params)).query))


class TestSelfQueries(unittest.TestCase):
    def test_with_a_period(self):
        got = strategy.self_queries("tblDEMO", PERIOD, Settings())
        self.assertEqual([name for name, _ in got],
                         ["本期爆贴按方向", "差一点到线的", "近 7 天按方向", "本期掉了的", "近 3 天高曝光低评论"])
        span = [("from", "2026-12-01"), ("to", "2026-12-20")]
        # 末尾都带 via=strategy（2026-12-13）：点过去的数据大库顶栏是「回策略面板」那一套。
        via = ("via", "strategy")
        self.assertEqual([params for _, params in got], [
            [("t", "tblDEMO"), *span, ("tag", "爆贴"), ("tag", "大爆"), ("sort", "direction"), via],
            [("t", "tblDEMO"), *span, ("cmin", "29"), ("cmax", "50"), via],
            [("t", "tblDEMO"), ("days", "7"), ("sort", "direction"), via],
            [("t", "tblDEMO"), *span, ("cat", "drop"), via],
            [("t", "tblDEMO"), ("days", "3"), ("cmax", "19"), ("emin", "1000"), ("sort", "exposure"), via],
        ])

    def test_without_a_period_is_the_last_30_days(self):
        for period in (None, board.Period()):
            got = dict(strategy.self_queries("tblZETA", period, Settings()))
            self.assertEqual(got["本期掉了的"], [("t", "tblZETA"), ("days", "30"), ("cat", "drop"),
                                            ("via", "strategy")])
            self.assertEqual(got["差一点到线的"][1], ("days", "30"))
            self.assertEqual(got["近 7 天按方向"], [("t", "tblZETA"), ("days", "7"), ("sort", "direction"),
                                              ("via", "strategy")])

    def test_one_open_end(self):
        got = dict(strategy.self_queries("tblDEMO", board.Period(start="2026-12-01"), Settings()))
        self.assertEqual(got["本期掉了的"], [("t", "tblDEMO"), ("from", "2026-12-01"), ("cat", "drop"),
                                        ("via", "strategy")])

    def test_tag_names_follow_settings(self):
        settings = Settings()
        settings.tags.hot, settings.tags.super_hot = "小爆", "特大爆"
        got = dict(strategy.self_queries("tblDEMO", PERIOD, settings))
        self.assertIn(("tag", "小爆"), got["本期爆贴按方向"])
        self.assertIn(("tag", "特大爆"), got["本期爆贴按方向"])

    def test_the_data_library_reads_them_back_exactly(self):
        for period in (PERIOD, None):
            for _name, params in strategy.self_queries("tblDEMO", period, Settings()):
                query, problems = parsed(params)
                self.assertEqual(problems, [], params)
                # 筛选条件读回来一字不差；末尾那个来源（via=strategy）数据大库认得，不算看不懂的条件。
                self.assertEqual(board.query_params(query) + [("via", "strategy")], params)
                self.assertEqual(board.parse_via(parse_qs(urlencode(params))), board.VIA_STRATEGY)
                self.assertEqual(query.tables, ("tblDEMO",))

    def test_they_find_the_right_posts(self):
        """点过去筛出来的就是那几篇：本期爆贴、30～49 条、近 7 天、掉了的（失效类或风控中）。"""
        project = snap([
            rec("hot", xhs(1), days=3, comments=80, tags=["爆贴"], **{DIRECTION: TOPIC_A}),
            rec("top", xhs(2), days=4, comments=300, tags=["大爆"], **{DIRECTION: KIND}),
            rec("near", xhs(3), days=2, comments=30),
            rec("near2", xhs(4), days=2, comments=49),
            rec("far", xhs(5), days=2, comments=50),
            rec("old", xhs(6), days=20, comments=40, tags=["爆贴"]),
            rec("gone", xhs(7), days=5, comments=5, **{F.refresh_status: "已失效"}),
            rec("risk", xhs(8), days=5, comments=5, tags=["风控中"]),
        ], label="DEMO", table_id="tblDEMO")
        ov = summary.Overview(projects=[project], generated_at=NOW)
        period = board.Period("2026-11-30", "2026-12-20")      # 「old」是 11-18 发的，不在本期里
        found = {}
        for name, params in strategy.self_queries("tblDEMO", period, Settings()):
            query, _ = parsed(params)
            found[name] = [p.record_id for p in board.search(ov, Settings(), query, now_ms=NOW_MS).posts]
        self.assertEqual(found["本期爆贴按方向"], ["hot", "top"])      # 按第一个方向值的字面排
        self.assertEqual(sorted(found["差一点到线的"]), ["near", "near2"])
        self.assertNotIn("old", found["近 7 天按方向"])
        self.assertEqual(len(found["近 7 天按方向"]), 7)
        self.assertEqual(sorted(found["本期掉了的"]), ["gone", "risk"])


# ---------------------------------------------------------------- 自己查：页面

class TestSelfSection(unittest.TestCase):
    def test_one_select_and_one_row_of_links(self):
        """12-13 交接前：一个下拉框选项目 + 一排四个链接（原来一个项目一行，项目多就是一大片）。
        每个项目的四条链接、「没设执行期」那句灰字在 <option> 的 data- 上；默认是项目条第一个项目的。"""
        page_html = page(build(demo(), zeta()), periods={"tblDEMO": PERIOD})
        html = self_section(page_html)
        self.assertIn("<h2 id=s-self>自己查（数据大库）</h2>", html)
        self.assertNotIn("<li>", html)
        options = re.findall(r"<option value=(\d+)([^>]*)>(.*?)</option>", html)
        self.assertEqual([(v, name) for v, _attrs, name in options], [("0", "DEMO"), ("1", "ZETA")])
        self.assertIn("<label for=selfPick>项目</label><select id=selfPick>", html)
        # 四个链接只摆一排，字只出现一次。
        text = visible_text(html)
        self.assertEqual(text.count("本期爆贴按方向 · 差一点到线的 · 近 7 天按方向 · 本期掉了的"), 1)
        # 12-13 夜：页面字统一写「爆贴」（标签名照设置，不改）。复核后：「爆贴 = 爆贴、大爆」等号两边同一个词，
        # 改成说流量状态是哪两个值。
        self.assertIn("爆贴 = 流量状态是「爆贴」或「大爆」；", text)
        self.assertNotIn("爆贴 = 爆贴", text)
        self.assertNotIn("爆帖", text)
        # 默认的链接是第一个项目（DEMO，设了执行期）的。
        self.assertIn("<a data-self=3 href='/data?t=tblDEMO&amp;from=2026-12-01&amp;to=2026-12-20&amp;cat=drop&amp;via=strategy'>"
                      "本期掉了的</a>", html)
        self.assertIn("<a data-self=1 href='/data?t=tblDEMO&amp;from=2026-12-01&amp;to=2026-12-20&amp;cmin=29"
                      "&amp;cmax=50&amp;via=strategy'>差一点到线的</a>", html)
        self.assertIn("<a data-self=2 href='/data?t=tblDEMO&amp;days=7&amp;sort=direction&amp;via=strategy'>近 7 天按方向</a>", html)
        hot = urlencode([("t", "tblDEMO"), ("from", "2026-12-01"), ("to", "2026-12-20"),
                         ("tag", "爆贴"), ("tag", "大爆"), ("sort", "direction"),
                         ("via", "strategy")]).replace("&", "&amp;")
        self.assertIn(f"<a data-self=0 href='/data?{hot}'>本期爆贴按方向</a>", html)
        self.assertIn("<span class=muted id=selfNote></span>", html)
        # 每个项目的四条链接都在它那个 <option> 上（脚本按选中的换）。
        demo_attrs, zeta_attrs = options[0][1], options[1][1]
        self.assertIn(f" data-href0='/data?{hot}'", demo_attrs)
        self.assertIn(" data-note=''", demo_attrs)
        self.assertIn(" data-href3='/data?t=tblZETA&amp;days=30&amp;cat=drop&amp;via=strategy'", zeta_attrs)
        self.assertIn(" data-href2='/data?t=tblZETA&amp;days=7&amp;sort=direction&amp;via=strategy'", zeta_attrs)
        self.assertIn(" data-note='没设执行期，按最近 30 天'", zeta_attrs)
        # 换链接的脚本在这一页上：认 #selfPick、a[data-self]、data-href0～3、data-note。
        script = panel_view._STRATEGY_SCRIPT
        for piece in ('getElementById("selfPick")', 'querySelectorAll("a[data-self]")',
                      '"data-href" + a.getAttribute("data-self")', 'getAttribute("data-note")'):
            self.assertIn(piece, script)

    def test_the_default_note_follows_the_first_project(self):
        html = self_section(page(build(zeta(), demo()), periods={"tblDEMO": PERIOD}))
        self.assertIn("<span class=muted id=selfNote>没设执行期，按最近 30 天</span>", html)
        self.assertIn("<a data-self=3 href='/data?t=tblZETA&amp;days=30&amp;cat=drop&amp;via=strategy'>本期掉了的</a>", html)

    def test_periods_not_read_yet(self):
        html = self_section(page(build(demo())))
        self.assertIn("执行期这一趟还没读到（没接登记表，或者还在读），「本期」先都按最近 30 天。", html)
        self.assertNotIn("没设执行期", html)
        self.assertIn("/data?t=tblDEMO&amp;days=30&amp;cat=drop", html)

    def test_place_and_no_fold(self):
        html = page(build(demo()), period_html="<h2 id=s-period>这一期做出来没有</h2>",
                    search_daily_html="<h2 id=s-search>搜索可见</h2>", periods={})
        # PR-5a 起搜索可见跟在块④后面，「自己查」在它下面、项目条上面。
        order = ["<h2 id=s-new>", "<h2 id=s-period>", "<h2 id=s-search>", "<h2 id=s-self>", "<h2 id=s-proj>",
                 "id=s-hand"]
        at = [html.index(x) for x in order]
        self.assertEqual(at, sorted(at))
        block = html[html.index("<h2 id=s-self>"):html.index("<h2 id=s-proj>")]
        self.assertNotIn("<details", block)
        self.assertNotIn("<form", block)
        self.assertNotIn("<button", block)

    def test_only_the_projects_on_the_strip(self):
        board_ = build(demo(), zeta())
        board_.projects = [p for p in board_.projects if p.table_id == "tblZETA"]
        html = self_section(page(board_, periods={}))
        self.assertNotIn("DEMO", html)
        board_.projects = []
        self.assertNotIn("s-self", page(board_, periods={}))

    def test_project_name_escaped(self):
        project = snap([rec("a", xhs(1), days=1)], label="<b>ZETA</b>", table_id="tblZETA")
        html = self_section(page(build(project), periods={}))
        self.assertIn(">&lt;b&gt;ZETA&lt;/b&gt;</option>", html)
        self.assertNotIn("<b>ZETA", html)

    def test_units_spaced(self):
        import re
        text = re.sub(r"<[^>]+>", "", self_section(page(build(demo(), zeta()), periods={})))
        self.assertEqual(re.findall(r"\d(天|行|个|条|次|张|轮|篇)", text), [])

    def test_not_before_the_board_is_read(self):
        html = panel_view.strategy_page(board=None, error="", fetched_at=0, periods={"tblDEMO": PERIOD})
        self.assertNotIn("s-self", html)


# ---------------------------------------------------------------- 路由：执行期用 Feed 那一份，页面不等飞书

class TestRoute(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        quiet = mock.patch.object(panel.PanelHandler, "log_message",
                                  lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)
        frozen = mock.patch.object(panel, "datetime", FrozenDatetime)
        frozen.start()
        cls.addClassCleanup(frozen.stop)
        cls.table = SpyTable([rec("r1", xhs(1), days=1, comments=35, **{DIRECTION: TOPIC_A})],
                             table_id="tblDEMO")
        meta = cls.table.fields_meta.return_value
        meta[DIRECTION] = {"type": 3, "ui_type": "", "options": None}
        cls.cache = panel.Cache(
            lambda: panel.collect([("DEMO", cls.table)], Settings(), {}, now=NOW), ttl=999)
        cls.cache.refresh()
        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0,
                                       cache_seconds=999)
        cls.server = panel.build_server(cls.config, cls.cache, settings=Settings(), host="localhost")
        threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()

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
        """「搜索指数」表还没建、执行期那一格存着 periods：后台读一趟（这里手动跑），页面只拿内存里那一份。"""
        store = MemoryStore({board.KEY: json.dumps({"at": 1, "periods": periods})})
        jobs = []
        feed = manual_numbers.Feed(lambda: store, lambda: None, spawn=jobs.append, log=lambda *_: None)
        feed.view()
        while jobs:
            jobs.pop(0)()
        return feed, store, jobs

    def test_the_period_comes_from_the_feed(self):
        feed, store, jobs = self.feed({"tblDEMO": {"from": "2026-12-01", "to": "2026-12-20"}})
        old, self.server.deps.manual = getattr(self.server.deps, "manual", None), feed
        self.addCleanup(setattr, self.server.deps, "manual", old)
        before, reads = list(self.table.method_calls), list(store.reads)
        html = self._get("/strategy")
        block = self_section(html)
        self.assertIn("/data?t=tblDEMO&amp;from=2026-12-01&amp;to=2026-12-20&amp;cat=drop", block)
        self.assertNotIn("没设执行期", block)
        self.assertIn(f"<td class=c-dir>{TOPIC_A}</td>", html)
        payload = json.loads(self._get("/api/strategy"))
        self.assertEqual(payload["new_posts"][0]["directions"], [TOPIC_A])
        self.assertEqual(self.table.method_calls, before, "不另读、不写业务表")
        self.assertEqual(store.reads, reads, "页面这一刻不读「面板设置」")
        self.assertEqual(jobs, [], "页面没等后台那一趟")

    def test_without_the_feed_every_project_is_30_days(self):
        old, self.server.deps.manual = getattr(self.server.deps, "manual", None), None
        self.addCleanup(setattr, self.server.deps, "manual", old)
        block = self_section(self._get("/strategy"))
        self.assertIn("执行期这一趟还没读到", block)
        self.assertIn("/data?t=tblDEMO&amp;days=30&amp;cat=drop", block)


if __name__ == "__main__":
    unittest.main()
