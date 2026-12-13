"""监控面板（/monitor）第一屏和侧栏的几处收拾（2026-12-13，交接前给第一次用的人）。

钉住的是新的样子：数字卡第二格是「最急」，下一轮预计花费挪进「余额」；侧栏按多久用一次分五组、
高亮按页面上的位置算；侧栏底下只留版本号；「搜索可见试跑」写明 owner 用、排在最底下；
项目卡上不影响巡查的体检收成一行灰字；「待办」不再叫「待办工作台」。
"""

import re
import unittest

from xhsearch import balance, panel, panel_view, summary


def _config(commit: str = ""):
    cfg = panel.PanelConfig.from_env({"PANEL_PASSWORD": "a-long-enough-password",
                                      "FEISHU_DOMAIN": "https://x.feishu.cn"})
    cfg.api_keys = {"tikhub": "k"}
    cfg.commit = commit
    return cfg


def _todo(rid: str, *reasons: str, project: str = "DEMO_phase1",
          table_id: str = "tbl1") -> summary.TodoRow:
    return summary.TodoRow(record_id=rid, project=project, record_url=f"https://x/{rid}",
                           link_cell="https://www.xiaohongshu.com/explore/abc", label=f"帖子{rid}",
                           table_id=table_id, reasons=list(reasons))


def _rows(n: int, reason: str, project: str, table_id: str) -> list:
    return [_todo(f"{project}-{i:04d}", reason, project=project, table_id=table_id)
            for i in range(n)]


def _snap(todos=(), health=(), label="DEMO_phase1", table_id="tbl1", **kw):
    snap = summary.ProjectSnapshot(label=label, app_token="bascnA", table_id=table_id,
                                   table_url=f"https://x.feishu.cn/base/bascnA?table={table_id}", **kw)
    snap.todos = list(todos)
    snap.health = list(health)
    return snap


def _page(projects, *, balances=None, commit: str = "", **kw):
    if balances is None:
        balances = [balance.Balance(channel="tikhub", label="TikHub", amount=12.5,
                                    unit="USD", yuan=90.0, rate=7.2)]
    return panel_view.overview_page(
        overview=summary.Overview(projects=list(projects)), error="", fetched_at=1756209600.0,
        config=_config(commit), balances=balances, runs=[], **kw)


def _kpi(html: str) -> str:
    return re.search(r"<div class='kpi stagger-in'>(.*?)</div>\s*\n", html, re.S).group(1)


def _nav(html: str) -> str:
    return re.search(r"<nav>.*?</nav>", html, re.S).group(0)


class TestKpi(unittest.TestCase):
    def test_the_second_card_is_the_most_urgent_rows(self):
        """第二格从「下一轮预计花费」换成「最急」：带风控 / 失效 / 刷新失败的行数。"""
        todos = [_todo("a", "风控中"), _todo("b", "已失效", "有负面"), _todo("c", "有负面"),
                 _todo("d", "刷新失败"), _todo("e", "疑似限流")]
        html = _page([_snap(todos)])
        kpi = _kpi(html)
        self.assertIn("<div class=k>最急</div><div class='n num'>3</div>"
                      "<div class='s'>风控 / 失效 / 刷新失败</div>", kpi)
        self.assertNotIn("预计花费", kpi)

    def test_the_count_carries_a_plus_when_told_more_could_be_hidden(self):
        self.assertEqual(panel_view._worst_count([_todo("a", "风控中"), _todo("b", "已失效")], True), "2+")
        self.assertEqual(panel_view._worst_count([_todo("a", "风控中"), _todo("b", "有负面")]), "1")
        self.assertEqual(panel_view._worst_count([], False), "0")

    @staticmethod
    def _shown(*snaps):
        return summary.for_display(summary.Overview(projects=list(snaps)), {}, summary.Settings())

    def test_a_table_cut_at_its_own_cap_can_hide_urgent_rows(self):
        """每张表先在自己里面截到 200 行：一张表 201 行已失效截掉 1 行、另一张表 1 行有负面，
        列出来的不全是红档，没列出来的那行却是已失效——「最急」要带 +，不能少报。"""
        shown = self._shown(_snap(_rows(201, "已失效", "DEMO_A", "tblA"), label="DEMO_A", table_id="tblA"),
                            _snap(_rows(1, "有负面", "DEMO_B", "tblB"), label="DEMO_B", table_id="tblB"))
        self.assertTrue(panel_view.worst_more(shown))
        html = panel_view.overview_page(overview=shown, error="", fetched_at=1756209600.0,
                                        config=_config(), balances=[], runs=[])
        kpi = _kpi(html)
        self.assertIn("<div class=k>要人管</div><div class='n num'>201+</div>"
                      "<div class=s>另有 1 行未显示</div>", kpi)
        self.assertIn("<div class=k>最急</div><div class='n num'>200+</div>", kpi)

    def test_no_plus_when_what_was_cut_is_not_urgent(self):
        shown = self._shown(_snap(_rows(201, "有负面", "DEMO_A", "tblA"), label="DEMO_A", table_id="tblA"),
                            _snap(_rows(1, "已失效", "DEMO_B", "tblB"), label="DEMO_B", table_id="tblB"))
        self.assertFalse(panel_view.worst_more(shown), "截掉的是有负面那张表的尾巴，红档都列出来了")
        html = panel_view.overview_page(overview=shown, error="", fetched_at=1756209600.0,
                                        config=_config(), balances=[], runs=[])
        self.assertIn("<div class=k>最急</div><div class='n num'>1</div>", _kpi(html))

    def test_the_cut_across_tables_counts_too(self):
        """每张表都没截（各 200 行），拉平之后按 500 行再截一次：截掉的那 100 行同样可能是红档。"""
        red = [_snap(_rows(200, "风控中", f"DEMO_{k}", f"tbl{k}"), label=f"DEMO_{k}", table_id=f"tbl{k}")
               for k in "ABC"]
        self.assertTrue(panel_view.worst_more(self._shown(*red)))
        mixed = [_snap(_rows(200, "有负面", f"DEMO_{k}", f"tbl{k}"), label=f"DEMO_{k}", table_id=f"tbl{k}")
                 for k in "ABC"]
        mixed.append(_snap(_rows(1, "风控中", "DEMO_D", "tblD"), label="DEMO_D", table_id="tblD"))
        self.assertFalse(panel_view.worst_more(self._shown(*mixed)))
        self.assertFalse(panel_view.worst_more(self._shown(_snap(_rows(3, "已失效", "DEMO_A", "tblA")))),
                         "一行没截就不带 +")

    def test_the_api_says_whether_to_add_the_plus(self):
        """前端每 15 秒重算「最急」，「+」照 /api/overview 的 worst_more 加，不自己猜。"""
        import json
        import threading
        from unittest import mock
        from tests.test_panel import GOOD_PASSWORD, TestQueueRoute, TestResolveRoute
        snaps = [_snap(_rows(201, "已失效", "DEMO_A", "tblA"), label="DEMO_A", table_id="tblA"),
                 _snap(_rows(1, "有负面", "DEMO_B", "tblB"), label="DEMO_B", table_id="tblB")]
        cfg = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0, cache_seconds=999)
        cache = panel.Cache(lambda: summary.Overview(projects=snaps), ttl=999)
        cache.refresh()
        self.addCleanup(cache.stop)
        quiet = mock.patch.object(panel.PanelHandler, "log_message", lambda self, fmt, *args: None)
        quiet.start()
        self.addCleanup(quiet.stop)
        server = panel.build_server(cfg, cache, host="127.0.0.1")
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(server.shutdown)
        holder = type("H", (), {"port": server.server_address[1], "config": cfg})()
        auth = TestQueueRoute._auth(holder)
        _, api = TestResolveRoute._req(holder, "/api/overview", headers={"Cookie": auth["Cookie"]})
        body = json.loads(api)
        self.assertEqual(body["todos_hidden"], 1)
        self.assertIs(body["worst_more"], True)

    def test_the_cost_moved_into_the_balance_section(self):
        snap = _snap()
        snap.due_rows, snap.due_yuan = 7, 1.25
        html = _page([snap])
        balance_part = html[html.index("<h2 id=s-balance>"):html.index("<h2 id=s-runs>")]
        self.assertIn("下一轮预计花费 <b class=num id=dueCost>¥1.25</b>（<span id=dueSub>7 行到期</span>）",
                      balance_part)
        self.assertEqual(html.count("下一轮预计花费"), 1)

    def test_an_unestimatable_table_is_a_lower_bound_not_zero(self):
        line = panel_view._due_line((0.5, 3, 2))
        self.assertIn("¥0.50+", line)
        self.assertIn("2 张表算不出，这是下界", line)
        self.assertEqual(panel_view._due_line(None), "")

    def test_the_script_keeps_both_in_step(self):
        script = panel_view._SCRIPT
        self.assertNotIn('updateKpi("下一轮预计花费"', script)
        self.assertIn('setText("dueCost"', script)
        self.assertIn('setText("dueSub"', script)
        self.assertIn('updateKpi("最急"', script)
        # 「+」照服务端的 worst_more，不再按「列出来的全是红档」自己猜（每张表各自截断时会少报）。
        self.assertIn('String(worst) + (j.worst_more === true ? "+" : "")', script)
        self.assertNotIn("worst === listed.length", script)
        # 通道整片报错时的「刷新失败」不算急（和待办里「刷新失败 · 通道故障」同一个判法）。
        self.assertIn('reasonClass(r) === "r" && !(r === "刷新失败" && o)', script)

    def test_stuck_rows_stay_red(self):
        snap = _snap()
        snap.stale_rows = 2
        kpi = _kpi(_page([snap]))
        self.assertIn("<div class='box danger'><div class=k>卡住了</div>", kpi)
        self.assertIn('stale > 0 ? "danger" : ""', panel_view._SCRIPT)


class TestRunwayLevels(unittest.TestCase):
    """余额天数分档拿**显示出来的整数**比：同一个「5 天」不能一会儿黄一会儿红。"""

    @staticmethod
    def _runway(days):
        return panel.Runway(days=days, yuan_per_day=1.0, yuan_left=days, runs_used=4,
                            hours_covered=24.0)

    def _box(self, days):
        return panel_view._runway_box(self._runway(days), _config(), [])[0]

    def test_the_colour_follows_the_number_shown(self):
        for days in (5.4, 4.6, 5.0):
            box = self._box(days)
            self.assertIn("class='box danger'", box, days)
            self.assertIn("<div class='n num'>5<small> 天</small></div>", box, days)
        self.assertIn("class='box warn'", self._box(14.4))
        self.assertIn("<div class='n num'>14<small> 天</small></div>", self._box(14.4))
        self.assertIn("class='box warn'", self._box(5.6))
        self.assertIn("<div class='n num'>6<small> 天</small></div>", self._box(5.6))
        self.assertIn("class='box'", self._box(14.6))
        self.assertIn("<div class='n num'>15<small> 天</small></div>", self._box(14.6))

    def test_the_balance_line_uses_the_same_level(self):
        balances = [balance.Balance(channel="tikhub", label="TikHub", amount=12.5,
                                    unit="USD", yuan=90.0, rate=7.2)]

        def line(days):
            html = panel_view._balance_section(balances, "", self._runway(days), _config())
            return re.search(r"<div class='([^']+)'>按最近 4 轮.*?</div>", html).group(0)
        self.assertIn("<div class='problem'>", line(5.4))
        self.assertIn("<b class=num>5 天</b>", line(5.4))
        self.assertIn("<div class='note'>", line(14.4))
        self.assertIn("<b class=num>14 天</b>", line(14.4))
        self.assertIn("<div class='muted lead-in'>", line(14.6))


class TestSidebar(unittest.TestCase):
    def test_five_groups_by_how_often(self):
        nav = _nav(_page([_snap()], manual_html="<h2 id=s-index>搜索指数（每周一贴）</h2>",
                         manual_count=""))
        groups = re.findall(r"<div class=grp>([^<]+)</div>", nav)
        self.assertEqual(groups, ["每天", "每周", "设置", "查数", "owner 用"])
        anchors = re.findall(r"href='#(s-[\w-]+)'", nav)
        self.assertEqual(anchors, ["s-work", "s-daily", "s-todo", "s-keep", "s-balance", "s-runs",
                                   "s-index", "s-proj", "s-manage", "s-trial"])
        owner = nav[nav.index("<div class=grp>owner 用</div>"):]
        self.assertIn("<span>搜索可见试跑</span>", owner)
        lookup = nav[nav.index("<div class=grp>查数</div>"):nav.index("<div class=grp>owner 用</div>")]
        for path in ("/board", "/data", "/people"):
            self.assertIn(f"href='{path}'", lookup)
        self.assertIn("<span>待办</span>", nav)
        self.assertNotIn("待办工作台", nav)
        self.assertNotIn("系统与配置", nav)

    def test_highlight_follows_the_page_not_the_sidebar_order(self):
        """侧栏顺序和页面上各节不一样：按标题在页面上的位置取越过顶线的最靠下那个；
        点了哪项立刻亮哪项、亮到自己再滚；滚到页底亮页面上最后一节。"""
        script = panel_view._SCRIPT
        paint = script[script.index("    function paint(){"):script.index("    var spy = new IntersectionObserver")]
        self.assertIn("if (top <= TOP && top > activeTop)", paint)
        self.assertIn("if (last && atBottom()) active = last;", paint)
        self.assertIn("if (pinned) { light(pinned); return; }", paint)
        self.assertIn('a.addEventListener("click", function(){ pinned = a.dataset.sec; light(pinned); });', paint)
        self.assertIn('["wheel", "touchstart", "keydown"]', paint)
        self.assertIn("window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 4",
                      script)
        self.assertIn('window.addEventListener("scroll", function(){', script)

    def test_the_foot_is_only_the_version(self):
        html = _page([_snap()], commit="abc1234")
        aside = html[html.index("<aside class=side>"):html.index("</aside>")]
        self.assertIn("<div class=foot><span class=muted>版本 abc1234</span></div>", aside)
        for gone in ("不发巡查的付费请求", "机器五分钟内接手", "会花钱的只有"):
            self.assertNotIn(gone, aside)
        plain = _page([_snap()])
        self.assertNotIn("<div class=foot>", plain[plain.index("<aside class=side>"):plain.index("</aside>")],
                         "读不到版本号就不留一条空的分隔线")


class TestTrialAtTheBottom(unittest.TestCase):
    def test_trial_is_the_last_section_and_says_who_it_is_for(self):
        html = _page([_snap()])
        self.assertLess(html.index("<h2 id=s-balance>"), html.index("<h2 id=s-runs>"))
        self.assertLess(html.index("<h2 id=s-runs>"), html.index("<h2 id=s-trial>"))
        self.assertIn("<h2 id=s-trial>搜索可见试跑<span class=h2-who>（owner 用）</span></h2>", html)
        css = panel_view._STYLE
        rule = re.search(r"h2 \.h2-who\{([^}]+)\}", css).group(1)
        self.assertIn("font-family:var(--f-sans)", rule, "「（owner 用）」不走显示字体（子集只收了标题字），单走正文字体")


class TestNames(unittest.TestCase):
    def test_title_eyebrow_and_the_todo_block(self):
        html = _page([_snap()])
        self.assertIn("<h1>监控面板</h1>", html)
        self.assertIn("<p class=eb>内部，勿外发 · 飞书 <span id=ebWhen>", html)
        self.assertIn("</span> 读的</p>", html)
        self.assertIn("<h2>待办</h2>", html)
        for gone in ("内容监控面板", "笔记巡检", "待办工作台"):
            self.assertNotIn(gone, html)
        self.assertIn('setText("ebWhen", chinaTime(j.fetched_at * 1000, true));', panel_view._SCRIPT)
        skeleton = panel_view.overview_page(overview=None, error="", fetched_at=0.0, config=_config())
        self.assertIn("<p class=eb>内部，勿外发</p>", skeleton)
        self.assertIn("<h1>监控面板</h1>", skeleton)

    def test_resolved_is_called_processed_everywhere_on_the_page(self):
        html = _page([_snap([_todo("a", "有负面")])], resolvable=True)
        self.assertIn("处理完了点「已处理」先收起来", html)
        self.assertNotIn("已解决", html)


class TestProjectCardCheck(unittest.TestCase):
    MINOR = ("投流和封面文案的列缺了：开投时间。人工列，机器不写、巡查不读（策略面板只读其中几列），"
             "巡查不受影响；在面板「项目」里点这张表的「补齐缺的列」就能建上。")
    SERIOUS = "表里缺必备列：反馈链接——缺「反馈链接」「是否巡查」机器一行都读不出来。"

    def test_harmless_findings_are_one_grey_line(self):
        card = panel_view._project_card(_snap(health=[self.MINOR]), 8.0)
        self.assertNotIn("class=problem", card)
        self.assertNotIn("体检发现", card)
        self.assertIn("<details class=card-check><summary>体检：1 处要补（不影响巡查）</summary>", card)
        self.assertIn("开投时间", card)

    def test_serious_findings_stay_red(self):
        card = panel_view._project_card(_snap(health=[self.SERIOUS, self.MINOR]), 8.0)
        self.assertIn("<div class=problem>", card)
        self.assertIn("体检发现 1 个问题", card)
        self.assertIn("体检：1 处要补（不影响巡查）", card)
        red = card[card.index("<div class=problem>"):card.index("<details class=card-check>")]
        self.assertIn("必备列", red)
        self.assertNotIn("开投时间", red)

    def test_one_line_under_the_section_title(self):
        html = _page([_snap(health=[self.MINOR]),
                      _snap(health=[self.MINOR], label="DEMO_phase2", table_id="tbl2"),
                      _snap(label="DEMO2_phase1", table_id="tbl3")])
        head = html[html.index("<h2 id=s-proj>"):html.index("<div class=grid>", html.index("<h2 id=s-proj>"))]
        self.assertIn("2 个项目的表有几处要补，不影响巡查：点卡片上的「体检」看，"
                      "多数在下面「加表 / 改配置」那一节的「owner 用的设置」里点这张表的「补齐缺的列」就能补上。",
                      head)
        # 那一节的标题和侧栏一样叫「加表 / 改配置」（2026-12-13 第二轮），体检原文、停用那句也这么叫：
        # 不再出「项目」这第二个名字。
        self.assertNotIn("「项目」", head)
        self.assertIn("<h2 id=s-manage>加表 / 改配置<span class=h2-who>（owner 用；成员只点「启用」）</span></h2>",
                      html)
        clean = _page([_snap()])
        self.assertNotIn("个项目的表有几处要补", clean)

    def test_the_split_follows_what_the_checkup_says(self):
        """分法靠体检那句话里的「巡查不受影响」：人工列、截图读数那几种缺了是灰的一行，
        缺巡查要读的列（比如反馈链接）还是红框。"""
        from tests.test_schema import healthy_meta
        from xhsearch import readout, schema
        from xhsearch.config import Settings
        settings = Settings()
        harmless = [schema.MAINTENANCE_COLUMNS[0][0], schema.BUSINESS_COLUMNS[0].name,
                    schema.BOOST_COLUMNS[0].name, readout.COLUMNS[0].name]
        found = schema.schema_problems(settings, healthy_meta(settings, drop=harmless))
        self.assertEqual(len(found), 4, found)
        self.assertTrue(all(panel_view._patrol_unaffected(x) for x in found), found)
        broken = schema.schema_problems(settings, healthy_meta(settings, drop=[settings.fields.link]))
        self.assertTrue(broken)
        self.assertFalse(any(panel_view._patrol_unaffected(x) for x in broken), broken)


if __name__ == "__main__":
    unittest.main()
