"""全站导航和几处小字（2026-12-13 交接前一晚）：只测渲染，不起服务（走 HTTP 的几条在 tests/test_portal.py）。

* 各页顶栏左边只写在哪：「监控面板」「策略面板」「运营面板」「监控面板 › 流量看板」……；不再写「只读表，不花钱」
  「只看不改」「写进「项目要事」表」「数据于 … 取得」。监控面板读飞书的时刻挪进页头小标「内部，勿外发 · 飞书 HH:MM 读的」。
* 从策略面板点进流量看板 / 数据大库（via=strategy）：顶栏是「工作台 · 回策略面板 · 流量看板 · 数据大库」，不挂
  监控面板、素人发帖；数字链接、筛选表单、「清空」「常用」都带着 via。不叫 from：那是两页的「开始日期」。
* 数据大库、素人发帖：常用 → 共 N … → 「改条件」折叠（没带条件时展开）→ 结果表；素人发帖的复制按钮填色、
  跟在「共 N …」那一行；「导出 CSV」也在那一行（不在收起来的「改条件」里）。素人发帖页上「品牌」一律叫「项目」，标题叫「素人发帖」。
* 登录页：口令框上面有看得见的「口令」；输错、连错的那两句说清还能怎样。
* 深浅开关：浅色露月亮、深色露太阳。
"""

import re
import unittest
from urllib.parse import parse_qs

from xhsearch import board, ops_view, panel, panel_view, people
from xhsearch.config import Settings

from tests import test_board as tb
from tests import test_people as tp
from tests.test_design import css_without_comments, render
from tests.test_ops import page as ops_page
from tests.test_strategy import visible_text


def top_bar(html: str) -> str:
    start = html.index("<div class=top>")
    return html[start:html.index("<div class=content", start)]


def when(html: str) -> str:
    return re.search(r"<div class=top>\s*<span class=(?:when|'when where')>([^<]*)</span>", html).group(1)


def when_tag(html: str) -> str:
    """顶栏左边那个 <span …>（带类名），看它挂没挂 where。"""
    return re.search(r"<div class=top>\s*(<span class=[^>]*>)", html).group(1)


def board_page(**kw):
    return tb.page(tb.build(tb.project([tb.row("a1", 1, tags=["爆贴"])])), **kw)


def people_page(ov=None, **params):
    query, problems, found = tp.search(ov, **params)
    return panel_view.people_page(query=query, problems=problems, found=found, error="",
                                  fetched_at=tb.NOW_MS / 1000, now_ms=tb.NOW_MS)


def data_page(params=None, **kw):
    query, problems = board.parse_query(params or {})
    found = board.search(tb.two_projects(), Settings(), query, now_ms=tb.NOW_MS)
    return panel_view.data_page(query=query, problems=problems, found=found, error="",
                                fetched_at=tb.NOW_MS / 1000, **kw)


class TestTopBarSaysWhereYouAre(unittest.TestCase):
    """UI-10：顶栏左边统一写「在哪个面板（› 哪一页）」。"""

    def test_monitor(self):
        html = render()
        self.assertEqual(when(html), "监控面板")
        self.assertNotIn("数据于", html)
        # 读飞书的时刻在页头小标里（id=ebWhen，15 秒一次的后台同步改的也是它），顶栏不再写。
        self.assertRegex(html, r"<p class=eb>内部，勿外发 · 飞书 <span id=ebWhen>[^<]+</span> 读的</p>")
        self.assertEqual(html.count("id=ebWhen"), 1)
        self.assertNotIn("id=ebWhen", top_bar(html))
        self.assertNotIn("dataWhen", html)
        self.assertNotIn("dataWhen", panel_view._SCRIPT)
        cfg = panel.PanelConfig.from_env({"PANEL_PASSWORD": "a-long-enough-password"})
        skeleton = panel_view.overview_page(overview=None, error="", fetched_at=0.0, config=cfg)
        self.assertEqual(when(skeleton), "监控面板")

    def test_strategy(self):
        html = panel_view.strategy_page(board=None, error="", fetched_at=0)
        self.assertEqual(when(html), "策略面板")
        self.assertNotIn("只看不改</span>", html)

    def test_monitor_sub_pages(self):
        query, _ = people.parse_query({})
        pages = {"流量看板": board_page(), "数据大库": data_page(),
                 "素人发帖": panel_view.people_page(query=query, problems=[], found=None, error="",
                                                fetched_at=0)}
        for name, html in pages.items():
            self.assertEqual(when(html), f"监控面板 › {name}", name)
            self.assertNotIn("只读表，不花钱", html, name)

    def test_ops(self):
        self.assertEqual(ops_view.WHEN, "运营面板")
        html = ops_page()
        self.assertEqual(when(html), "运营面板")
        self.assertNotIn("写进「项目要事」表</span>", top_bar(html))


class TestFromStrategy(unittest.TestCase):
    """UI-34 / U-08：从策略面板进看板、大库，顶栏有「回策略面板」，点不进监控面板；链接一路带着 via。"""

    def test_parse_and_params(self):
        self.assertEqual(board.parse_via({"via": ["strategy"]}), board.VIA_STRATEGY)
        self.assertEqual(board.parse_via({"via": [" strategy "]}), board.VIA_STRATEGY)
        for junk in ({}, {"via": [""]}, {"via": ["monitor"]}, {"via": ["/strategy"]}):
            self.assertEqual(board.parse_via(junk), "", junk)
        self.assertEqual(board.via_params(board.VIA_STRATEGY), [("via", "strategy")])
        self.assertEqual(board.via_params(""), [])
        self.assertNotEqual(board.VIA, "from", "from 是两页的「开始日期」，不能拿来当来源")

    def test_data_link_carries_it(self):
        q = board.BoardQuery(days=7)
        plain = board.data_link("tblA", q, board.CAT_HOT)
        self.assertEqual(plain, "/data?t=tblA&days=7&cat=hot")
        self.assertEqual(board.data_link("tblA", q, board.CAT_HOT, via=board.VIA_STRATEGY),
                         plain + "&via=strategy")
        # 数据大库读回来，筛选条件一样，没有「看不懂」的
        query, problems = board.parse_query(parse_qs(plain.split("?", 1)[1] + "&via=strategy"))
        self.assertEqual(problems, [])
        self.assertEqual(board.query_params(query), [("t", "tblA"), ("days", "7"), ("cat", "hot")])

    def test_strategy_top_bar_links_carry_it(self):
        html = panel_view.strategy_page(board=None, error="", fetched_at=0)
        top = top_bar(html)
        self.assertIn("<a href='/board?via=strategy'>流量看板</a><a href='/data?via=strategy'>数据大库</a>", top)
        self.assertEqual(panel_view.STRATEGY_BOARD, "/board?via=strategy")
        self.assertEqual(panel_view.STRATEGY_DATA, "/data?via=strategy")

    def test_board_from_strategy(self):
        html = board_page(via=board.VIA_STRATEGY)
        top = top_bar(html)
        self.assertEqual(when(html), "策略面板 › 流量看板")
        self.assertIn("<a href='/'>工作台</a><a href='/strategy'>回策略面板</a>"
                      "<a class=on aria-current=page>流量看板</a><a href='/data?via=strategy'>数据大库</a>", top)
        for banned in ("/monitor", "/people", "/ops"):
            self.assertNotIn(f"href='{banned}", top, banned)
            self.assertNotIn(f"href='{banned}", html.split("<div class=content>", 1)[1], banned)
        # 格子里的数字点过去还是策略那一套；筛选表单、「按各项目执行期」「清空」也带着。
        cells = re.findall(r"<td><a href='(/data\?[^']+)'", html)
        self.assertTrue(cells)
        self.assertTrue(all(c.endswith("&amp;via=strategy") for c in cells), cells)
        self.assertIn("<form class=dl-form method=get action=/board><input type=hidden name=via value='strategy'>",
                      html)
        self.assertIn("<a href='/board?via=strategy'>清空（回到各项目执行期）</a>", html)
        # 选了别的时间以后的「按各项目执行期」也带着（不然点一下顶栏就变回监控那一套）。
        rows = tb.project([tb.row("a1", 1, tags=["爆贴"])])
        week = tb.page(tb.build(rows, query=board.BoardQuery(days=7)), via=board.VIA_STRATEGY)
        self.assertIn("<a class=act href='/board?via=strategy'>按各项目执行期</a>", week)
        picked = tb.page(tb.build(rows, query=board.BoardQuery(days=7, tables=("tblA",))),
                         via=board.VIA_STRATEGY)
        self.assertIn("<a class=act href='/board?t=tblA&amp;via=strategy'>按各项目执行期</a>", picked)
        self.assertNotIn("<a class=act href='/board'>按各项目执行期</a>", week)

    def test_board_without_it_is_unchanged(self):
        html = board_page()
        top = top_bar(html)
        self.assertIn("<a href='/monitor'>监控面板</a>", top)
        self.assertIn("<a href='/people'>素人发帖</a>", top)
        self.assertNotIn("回策略面板", html)
        self.assertNotIn("via=", html)
        self.assertNotIn("name=via", html)

    def test_data_from_strategy(self):
        html = data_page({"t": ["tblA"], "via": ["strategy"]}, via=board.VIA_STRATEGY)
        top = top_bar(html)
        self.assertEqual(when(html), "策略面板 › 数据大库")
        self.assertIn("<a href='/strategy'>回策略面板</a><a href='/board?via=strategy'>流量看板</a>"
                      "<a class=on aria-current=page>数据大库</a>", top)
        self.assertNotIn("href='/monitor'", html)
        self.assertNotIn("href='/people'", html)
        self.assertIn("<form class=dl-form method=get action=/data><input type=hidden name=via value='strategy'>",
                      html)
        self.assertIn("<a href='/data?via=strategy'>清空</a>", html)
        quick = re.search(r"<p class=dl-quick>(.*?)</p>", html).group(1)
        links = re.findall(r"href='([^']+)'", quick)
        self.assertEqual(len(links), 7)
        self.assertTrue(all(link.endswith("via=strategy") for link in links), links)
        self.assertIn("href='/data?days=7&amp;sort=publish&amp;via=strategy'", quick)
        self.assertIn("href='/data?days=3&amp;emin=1000&amp;cmax=19&amp;sort=exposure&amp;via=strategy'",
                      quick)

    def test_data_without_it_keeps_the_old_links(self):
        html = data_page()
        self.assertIn("<a href='/data?days=7&amp;sort=publish'>所有项目最近 7 天发的</a>", html)
        self.assertIn("<a href='/data?cmin=30'>评论数大于 30</a>", html)
        self.assertIn("<a href='/data'>清空</a>", html)
        self.assertNotIn("via=", html)


class TestResultsFirst(unittest.TestCase):
    """UI-30：数据大库、素人发帖第一屏先是结果，筛选收进「改条件」。"""

    def test_data_order_and_fold(self):
        html = data_page()
        order = [html.index(mark) for mark in ("<p class=dl-quick>", "<p class=dl-sum>",
                                               "<details class=dl-cond open><summary>改条件</summary>"
                                               "<form class=dl-form", "<table class='dl'>")]
        self.assertEqual(order, sorted(order), "常用 → 共 N 篇 → 改条件 → 表")
        # 带了条件（点链接过来、筛过了）：收起来，先看结果。
        # 收起来以后折叠上写带了几个条件（12-13 夜：以前收着时看不出筛过）。
        narrowed = data_page({"cmin": ["30"]})
        self.assertIn("<details class=dl-cond><summary>改条件（已带 1 个条件）</summary><form class=dl-form", narrowed)
        self.assertNotIn("dl-cond open", narrowed)
        self.assertIn("<summary>改条件</summary>", html, "没带条件：还是光写「改条件」")
        css = css_without_comments()
        self.assertIn(".dl-cond>summary{cursor:pointer;", css)

    def test_data_export_sits_after_the_count(self):
        # 「导出 CSV」跟在「共 N 篇」后面，不在收起来的「改条件」里：带了条件也在第一屏。
        narrowed = data_page({"cmin": ["30"]}).split("<div class=content>", 1)[1]   # 样式表注释里也有这几个字
        fold = narrowed.index("<details class=dl-cond>")
        self.assertRegex(narrowed, r"<div class=dl-sumrow><p class=dl-sum>共 <b>\d+</b> 篇[^<]*(<[^d][^>]*>[^<]*)*"
                                   r"</p><a class=act href='/data\.csv\?cmin=30'>导出 CSV（\d+ 篇）</a></div>")
        self.assertLess(narrowed.index("导出 CSV"), fold)
        self.assertEqual(narrowed.count("导出 CSV（"), 1)
        self.assertNotIn("导出 CSV", narrowed[fold:])
        self.assertIn("<a class=act href='/data.csv'>导出 CSV（", data_page())
        # 一篇都没有：不摆
        empty = data_page({"q": ["没有这一篇"]}).split("<div class=content>", 1)[1]
        self.assertIn("没有符合条件的帖子", empty)
        self.assertNotIn("导出 CSV", empty)
        self.assertIn(".dl-sumrow a.act{", css_without_comments())

    def test_people_order_fold_and_copy_button(self):
        html = people_page(view="people")
        body = html.split("<div class=content>", 1)[1]
        marks = ("<nav class='seg pp-views'", "<p class=dl-quick>", "<div class=dl-sumrow><p class=dl-sum>",
                 "<button type=button class='sm primary' data-copy=ppTsv>复制名单</button>",
                 "<details class=dl-cond open><summary>改条件</summary><form class=dl-form", "<table class=dl>")
        order = [body.index(m) for m in marks]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("<div class=bd-tools><button type=button class=sm data-copy=ppTsv>", body)
        posts = people_page()
        self.assertIn("<button type=button class='sm primary' data-copy=ppTsv>复制四列</button>", posts)
        # 带了条件：收起来
        narrowed = people_page(view="people", idle="7")
        self.assertIn("<details class=dl-cond><summary>改条件（已带 1 个条件）</summary>", narrowed)
        self.assertNotIn("dl-cond open", narrowed)
        # 点人进来（who）：收起来先看这个人的；who 在「改条件」里没有这一格，不算条件，光写「改条件」
        # （页面上「某某 发的：」已经写着）。
        who = people_page(who="S-1001")
        self.assertNotIn("dl-cond open", who)
        self.assertIn("<details class=dl-cond><summary>改条件</summary>", who)
        self.assertNotIn("已带", who)
        # 看法（view）不算条件：切到「按素人」、别的什么都没带，还是展开、光写「改条件」。
        self.assertIn("<details class=dl-cond open><summary>改条件</summary>", html)

    def test_people_export_sits_after_the_copy_button(self):
        # 「导出 CSV」跟在复制按钮后面（同一行），不在收起来的「改条件」里。
        for html, export, unit in ((people_page(view="people", idle="7"), "/people.csv?view=people&amp;idle=7", "人"),
                                   (people_page(), "/people.csv?view=posts", "篇")):
            html = html.split("<div class=content>", 1)[1]          # 样式表注释里也有这几个字
            self.assertEqual(html.count("导出 CSV（"), 1)
            row = re.search(r"<div class=dl-sumrow>.*?</div>", html, re.S).group(0)
            self.assertLess(row.index("data-copy=ppTsv"), row.index("导出 CSV"))
            self.assertRegex(row, rf"<a class=act href='{re.escape(export)}'>导出 CSV（\d+ {unit}）</a></div>$")
            fold = html.index("<details class=dl-cond")
            self.assertLess(html.index("导出 CSV"), fold)
            self.assertNotIn("导出 CSV", html[fold:])

    def test_no_results_no_copy_button(self):
        html = people_page(q="没有这个人")
        self.assertIn("没有符合条件的帖子", html)
        self.assertNotIn("data-copy=ppTsv", html)
        self.assertNotIn("导出 CSV", html.split("<div class=content>", 1)[1])


class TestConditionsAreSaid(unittest.TestCase):
    """12-13 夜第一轮复核：数据大库、素人发帖带着条件进来时「改条件」收着，页面上看不出筛过——
    折叠上写「已带 N 个条件」；带着条件一个都没筛到时，空状态后面接一句「点「改条件」放宽。」。"""

    def test_count_is_by_form_field(self):
        count = panel_view._cond_count
        self.assertEqual(count([]), 0)
        # 同一栏勾了几个只算一个；「从 / 到」「大于 / 小于」两格都填也只算一个。
        self.assertEqual(count([("tag", "爆贴"), ("tag", "大爆")]), 1)
        self.assertEqual(count([("from", "2026-12-01"), ("to", "2026-12-07")]), 1)
        self.assertEqual(count([("cmin", "29"), ("cmax", "50")]), 1)
        self.assertEqual(count([("to", "2026-12-07")]), 1)
        # 排序不算条件（12-13 夜复核：一篇都不筛掉，也放宽不了）
        self.assertEqual(count([("t", "tblA"), ("t", "tblB"), ("days", "7"), ("sort", "publish")]), 2)
        self.assertEqual(count([("sort", "publish")]), 0)
        # 素人发帖的看法不是条件；who（点人进来的，「改条件」里改不了）也不算
        self.assertEqual(count([("view", "people")], skip=("view",)), 0)
        self.assertEqual(count([("view", "posts"), ("who", "S-1"), ("q", "S")], skip=("view",)), 1)
        self.assertEqual(count([("who", "S-1")]), 0)
        # 「最近一次发帖在这一天之前」和「或者：至少几天没发」是同一个条件（填了天数就不看日期）
        self.assertEqual(count([("before", "2026-12-01"), ("idle", "15")]), 1)
        self.assertEqual(count([("before", "2026-12-01"), ("idle", "15"), ("sort", "posts")]), 1)

    def test_data_page(self):
        html = data_page({"tag": ["爆贴", "大爆"], "cmin": ["29"], "cmax": ["50"], "sort": ["publish"]})
        self.assertIn("<summary>改条件（已带 2 个条件）</summary>", html)
        # 常用「所有项目最近 7 天发的」（days=7&sort=publish）只筛了一样
        week = data_page({"days": ["7"], "sort": ["publish"]})
        self.assertIn("<details class=dl-cond><summary>改条件（已带 1 个条件）</summary>", week)
        # 带着条件、一篇都没筛到：说一句怎么放宽
        empty = data_page({"q": ["没有这一篇"]}).split("<div class=content>", 1)[1]
        self.assertIn("没有符合条件的帖子。点「改条件」放宽。</div>", empty)
        self.assertIn("<summary>改条件（已带 1 个条件）</summary>", empty)

    def test_data_page_without_conditions_does_not_say_loosen(self):
        # 表里一篇帖子都没有、什么条件都没带：放宽不了，不说那一句。
        query, problems = board.parse_query({})
        found = board.search(tb.overview(tb.project([])), Settings(), query, now_ms=tb.NOW_MS)
        self.assertEqual(found.posts, [])
        html = panel_view.data_page(query=query, problems=problems, found=found, error="",
                                    fetched_at=tb.NOW_MS / 1000).split("<div class=content>", 1)[1]
        self.assertIn("没有符合条件的帖子。</div>", html)
        self.assertNotIn(panel_view.DL_LOOSEN, html)
        self.assertIn("<details class=dl-cond open><summary>改条件</summary>", html)

    def test_sort_only_is_not_a_condition(self):
        # 只改了排序、表里一篇都没有：排序放宽不了，不说「点「改条件」放宽」，也不写「已带 1 个条件」；
        # 折叠照旧收着（带了参数就收）。
        query, problems = board.parse_query({"sort": ["publish"]})
        found = board.search(tb.overview(tb.project([])), Settings(), query, now_ms=tb.NOW_MS)
        self.assertEqual(found.posts, [])
        html = panel_view.data_page(query=query, problems=problems, found=found, error="",
                                    fetched_at=tb.NOW_MS / 1000).split("<div class=content>", 1)[1]
        self.assertIn("没有符合条件的帖子。</div>", html)
        self.assertNotIn(panel_view.DL_LOOSEN, html)
        self.assertIn("<details class=dl-cond><summary>改条件</summary>", html)
        self.assertNotIn("已带", html)
        # 素人发帖「按素人」只改了排序：同样不算条件
        people_sorted = people_page(view="people", sort="posts")
        self.assertIn("<details class=dl-cond><summary>改条件</summary>", people_sorted)
        self.assertNotIn("已带", people_sorted)

    def test_people_page(self):
        empty = people_page(q="没有这个人")
        self.assertIn("没有符合条件的帖子。点「改条件」放宽。</div>", empty)
        nobody = people_page(view="people", q="没有这个人")
        self.assertIn("没有符合条件的人。点「改条件」放宽。</div>", nobody)
        self.assertIn("<summary>改条件（已带 1 个条件）</summary>", nobody)
        # 日期、天数两格都填：表单上是同一个条件
        both = people_page(view="people", before="2026-12-01", idle="15")
        self.assertIn("<summary>改条件（已带 1 个条件）</summary>", both)


class TestSubPageEyebrow(unittest.TestCase):
    """页头小标还没读到飞书时以前拼成「面板 还没 读的飞书」，读不通（12-13 夜）。"""

    def test_not_read_yet(self):
        query, _ = people.parse_query({})
        dquery, _ = board.parse_query({})
        pages = (panel_view.board_page(query=board.BoardQuery(), problems=[], board=None, error="", fetched_at=0),
                 panel_view.data_page(query=dquery, problems=[], found=None, error="", fetched_at=0),
                 panel_view.people_page(query=query, problems=[], found=None, error="", fetched_at=0))
        for html in pages:
            self.assertIn("<p class=eb>内部，勿外发 · 飞书还没读到</p>", html)
            self.assertNotIn("还没 读", html)

    def test_read(self):
        for html in (board_page(), data_page(), people_page()):
            self.assertRegex(html, r"<p class=eb>内部，勿外发 · 面板 [0-9:\- ]+ 读的飞书</p>")
            self.assertNotIn("飞书还没读到", html)


class TestWhereOnPhones(unittest.TestCase):
    """顶栏左边的「在哪」（「策略面板 › 流量看板」）手机上也要看得到（12-13 夜第一轮复核）：
    全局那条窄屏规则把 .top .when 藏了（监控、策略面板窄屏上让给按钮），流量看板那几页压回来、不被挤扁。"""

    def test_sub_pages_show_it_below_900px(self):
        css = css_without_comments()
        self.assertIn("@media (max-width:900px){.bd-page .top .when.where{display:inline;flex:none}}", css)
        # 只放开挂了 where 的：不能是整个 .bd-page（运营面板也借 .bd-page）
        self.assertNotIn(".bd-page .top .when{display:inline", css)
        # 选择器比全局那条 .top .when{display:none} 多一级，谁先谁后都压得住
        narrow = re.search(r"@media \(max-width:900px\)\{(.*?)\n\}", css, re.S).group(1)
        self.assertIn(".top .when{display:none}", narrow)
        # 注释说的是现在的意思（「在哪」），不再说「时间戳藏起来」
        self.assertNotIn("时间戳藏起来", panel_view._STYLE)

    def test_only_sub_pages_carry_where(self):
        """流量看板、数据大库、素人发帖（含从策略面板进的）挂 where；运营面板借 .bd-page 和 _bd_top，
        可那里只写「运营面板」、和 h1 同字，不挂（窄屏照全局那条藏着）。"""
        for name, html in (("流量看板", board_page()), ("数据大库", data_page()), ("素人发帖", people_page()),
                           ("策略 › 流量看板", board_page(via=board.VIA_STRATEGY)),
                           ("策略 › 数据大库", data_page(via=board.VIA_STRATEGY))):
            self.assertEqual(when_tag(html), "<span class='when where'>", name)
        for name, html in (("运营面板", ops_page()), ("运营面板 · 原文件打不开", ops_view.file_error_page())):
            self.assertEqual(when_tag(html), "<span class=when>", name)
            self.assertIn("运营面板", when(html))


class TestPeopleSayProject(unittest.TestCase):
    """UI-31：素人发帖页上「品牌」其实是项目，一律叫「项目」；标题叫「素人发帖」。"""

    def test_posts_view(self):
        html = people_page()
        self.assertIn("<title>素人发帖</title>", html)
        self.assertIn("<h1>素人发帖</h1>", html)
        self.assertNotIn("素人发帖明细", html)
        self.assertIn("所有项目的执行单汇成一张", html)
        self.assertNotIn("所有品牌", html)
        self.assertIn("<th>编号</th><th>项目</th><th>素人编号</th>", html)
        self.assertNotIn("<th>品牌</th>", html)
        self.assertIn("<span class=lbl>项目（都不勾 = 所有项目）</span>", html)
        self.assertIn("编号、项目、素人编号、发帖日期，不带表头", html)

    def test_people_view(self):
        html = people_page(view="people")
        self.assertIn("<th class=right>项目数</th><th>发过的项目（篇数）</th>", html)
        self.assertIn("<span class=lbl>至少发过几个项目</span>", html)
        self.assertIn("aria-label=至少发过几个项目", html)
        self.assertIn("在这些项目发过帖的人（都不勾 = 所有人；最近一次发帖仍按所有项目算）", html)
        self.assertIn("<option value='brands'>发过的项目从多到少</option>", html)
        self.assertIn("15 天以上没发，发过的项目多的在前", html)
        self.assertIn("项目数、项目，不带表头", html)
        for old in ("品牌数", "发过的品牌", "至少发过几个品牌"):
            self.assertNotIn(old, html, old)

    def test_problem_wording(self):
        _query, problems = people.parse_query({"min_brands": ["abc"]})
        self.assertEqual(problems, ["「至少发过几个项目」要填 1～999 的整数，没用上"])


class TestLogin(unittest.TestCase):
    """UI-37：登录页那句分两行、口令框上有字、输错 / 连错说清楚。"""

    def test_messages(self):
        self.assertEqual(panel.LOGIN_WRONG, "口令不对，再输一次。连错 10 次要等 5 分钟。")
        self.assertEqual(panel.LOGIN_BLOCKED, "连错太多次了，5 分钟后再试。")
        html = panel_view.login_page(panel.LOGIN_WRONG)
        self.assertIn("<p class=err>口令不对，再输一次。连错 10 次要等 5 分钟。</p>", html)

    def test_visible_label_and_two_lines(self):
        html = panel_view.login_page("")
        self.assertIn("<label class=login-lbl for=loginPassword>口令</label>", html)
        self.assertNotIn("placeholder=口令", html, "看得见的字已经在框上面了")
        self.assertIn("<p class=say><span>三个面板各管各的，</span><span>从这里进。</span></p>", html)
        self.assertEqual(panel_view.LOGIN_SAY, "三个面板各管各的，从这里进。", "字不变，显示字体子集不用重出")
        self.assertIn(".login .login-lbl{display:block;", css_without_comments())


class TestThemeToggleShowsTheMode(unittest.TestCase):
    """UI-38：浅色露月亮（点了变深）、深色露太阳（点了变浅）。"""

    def test_both_icons_and_the_switch(self):
        btn = panel_view._THEME_BTN
        self.assertIn('<svg class="icon i-moon"', btn)
        self.assertIn('<svg class="icon i-sun"', btn)
        self.assertIn('<circle cx="12" cy="12" r="4"/>', btn)
        self.assertIn("aria-label='切换深浅模式'", btn)
        css = css_without_comments()
        self.assertIn(".theme-btn .i-moon{display:var(--logo-l)}", css)
        self.assertIn(".theme-btn .i-sun{display:var(--logo-d)}", css)
        # 两个开关 token 浅色、深色（手动 / 跟随系统）各翻一次，月亮和太阳正好一露一藏。
        root = re.search(r":root\{([^}]+)\}", css).group(1)
        self.assertIn("--logo-l:block;--logo-d:none", root)
        self.assertEqual(css.count("--logo-l:none;--logo-d:block"), 2)
        for html in (render(), panel_view.login_page(""), panel_view.portal_page()):
            self.assertEqual(html.count('class="icon i-sun"'), 1)


if __name__ == "__main__":
    unittest.main()
