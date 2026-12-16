"""监控面板（/monitor）第二轮收拾（2026-12-13）钉住的新样子。

- 三条告警带（连续刷新失败、巡查卡住了、余额没了）不放备用通道按钮、不叫人先开它或去后台充值，
  只说一句「备用通道开不开由 owner 定（另外计费），先截图发 owner」；钱和钥匙的事一律截图发 owner。
- 「诊断信息」空着时是灰字「—」。
- 「要人管的行」每种标签谁管、做什么：说明里一张表，和手册 §3.2 一字不差；标签 chip 的 title 同一句。
- 导语下一句「会花钱的」；每日汇报有直达入口、「复制汇报」在折叠外面。
- 「加表 / 改配置」一个名字：h2、项目卡、体检那几句都这么叫；成员只点「启用」，其余收进默认关着的折叠。
- 「最急」：下拉和数字卡一个说法；首屏服务端也不把通道整片报错那段的「刷新失败」算进去。
"""

import pathlib
import re
import shutil
import unittest

from xhsearch import balance, channels, panel, panel_fonts, panel_view, schema, standby, summary

from tests import test_panel_keep as keep_tests
from tests.test_monitor_first_screen import _config, _kpi, _nav, _page, _snap, _todo

ROOT = pathlib.Path(panel_view.__file__).resolve().parent.parent
QUOTA_402 = "[quota/402] 余额不足"
# 不该再出现在页面上的说法（告警带那一条的验收句）。
OPEN_IT = ("先打开它", "充值即可恢复", "可以先打开", "打开它顶上")
GO_TOP_UP = re.compile(r"去\s*\S{0,12}\s*充值")
# 叫人找技术 / 工程的那几种说法（common2：页面上一律「截图发 owner」）。
ASK_TECH = ("找技术", "告诉工程", "截图给技术", "技术配", "找工程", "找负责人")


def _off():
    return standby.View(state=standby.State(enabled=False, source=standby.SOURCE_DEFAULT),
                        platforms=("xhs", "douyin"))


def _stopped_outage():
    return channels.Outage(channel="tikhub", label="TikHub", yuan_left=0.0, one_call_yuan=0.007,
                           platforms=["小红书"])


def _quota_trouble():
    return channels.Trouble(cause=channels.CAUSE_QUOTA, channel="tikhub",
                            detail=QUOTA_402, platforms=("xhs",), runs=2, rows=40,
                            since=1796980020.0)


def _streak():
    return channels.FailingStreak(runs=3, rows=10, since=1795822000.0, kinds={"transport": 10},
                                  platform="xhs")


def _visible(html: str) -> str:
    """页面上看得见的字：去掉 <script>/<style> 和标签。"""
    html = re.sub(r"<script.*?</script>|<style.*?</style>", "", html, flags=re.S)
    return re.sub(r"<[^>]+>", "", html)


class TestAlertBands(unittest.TestCase):
    def bands(self):
        return {
            "outage": panel_view._outage_note([_stopped_outage()], _off()),
            "trouble": panel_view._trouble_note(_quota_trouble(), [], _off()),
            "streak": panel_view._streak_note(_streak(), _off()),
        }

    def test_no_switch_and_no_open_it_first_in_any_band(self):
        for name, html in self.bands().items():
            with self.subTest(band=name):
                self.assertTrue(html)
                self.assertNotIn("data-standby", html)
                self.assertNotIn("<button", html)
                for phrase in OPEN_IT:
                    self.assertNotIn(phrase, html)
                self.assertIsNone(GO_TOP_UP.search(_visible(html)), _visible(html))
                text = _visible(html)
                self.assertIn("备用通道", text)
                self.assertIn("由 owner 定", text)
                self.assertIn("另外计费", text)
                # 同一条带子里「截图发 owner」只说一次：充值、备用通道并成一句（复核 nit）。
                self.assertEqual(text.count("截图发 owner"), 1, text)

    def test_outage_merges_top_up_and_standby_into_one_ask(self):
        html = panel_view._outage_note([_stopped_outage()], _off())
        self.assertIn(panel_view.OUTAGE_BOTH_ASK, html)
        self.assertNotIn(channels.QUOTA_ASK, html)
        self.assertNotIn(panel_view.STANDBY_ASK, html)
        # 备用通道开着、或者跟它无关时，照旧只说充值那一句。
        self.assertIn(channels.QUOTA_ASK, panel_view._outage_note([_stopped_outage()], None))

    def test_trouble_says_the_standby_part_without_a_second_ask(self):
        html = panel_view._trouble_note(_quota_trouble(), [], _off())
        self.assertIn(channels.QUOTA_ASK, html)
        self.assertIn(panel_view.STANDBY_ALSO, html)
        self.assertNotIn(panel_view.STANDBY_ASK, html)
        self.assertEqual(channels.standby_ask("看下面的原话。"), panel_view.STANDBY_ASK)
        self.assertEqual(channels.standby_ask("钥匙失效或没配：截图发 owner。"), panel_view.STANDBY_ALSO)

    def test_the_ask_is_the_agreed_sentence(self):
        self.assertEqual(panel_view.STANDBY_ASK, "备用通道开不开由 owner 定（另外计费），先截图发 owner。")
        self.assertEqual(panel_view.STANDBY_HINT, "<b>平时不用点</b>：开不开由 owner 定（另外计费）。")

    def test_the_page_with_all_three_bands(self):
        html = _page([_snap([_todo("a", "刷新失败")])], outages=[_stopped_outage()],
                     trouble=channels.Trouble(cause=channels.CAUSE_AUTH, channel="socialdatax",
                                              detail="[auth/1401] 无效", platforms=("douyin",)),
                     streak=_streak(), standby=_off())
        alerts = html[:html.index("<h2")]
        self.assertNotIn("data-standby", alerts)
        text = _visible(html)
        for phrase in OPEN_IT:
            self.assertNotIn(phrase, text)
        self.assertIsNone(GO_TOP_UP.search(text))
        self.assertIn("钥匙失效或没配：截图发 owner", text)
        # 开关卡本身还在（余额区那张），只是告警带里不放。
        self.assertIn("id=standbyBox", html)

    def test_still_on_but_stopped_is_unchanged(self):
        on = standby.View(state=standby.State(enabled=True, source=standby.SOURCE_PANEL),
                          platforms=("xhs",))
        html = panel_view._streak_note(_streak(), on)
        self.assertIn("SocialDataX 备用通道<b>已经开着</b>，还是全部失败", html)


class TestChannelAdvice(unittest.TestCase):
    def test_money_and_key_asks(self):
        self.assertEqual(channels.QUOTA_ASK, "余额用完了：截图发 owner 充值")
        self.assertEqual(channels.AUTH_ASK, "钥匙失效或没配：截图发 owner")
        quota = channels.Trouble(cause=channels.CAUSE_QUOTA, channel="tikhub")
        self.assertEqual(quota.advice, "余额用完了：截图发 owner 充值，到账后下一轮自己接着刷。")
        auth = channels.Trouble(cause=channels.CAUSE_AUTH, channel="tikhub")
        self.assertEqual(auth.advice, "钥匙失效或没配：截图发 owner。")
        self.assertEqual(auth.title, "TikHub 的钥匙失效或没配")

    def test_no_link_no_key_word_no_tech_in_any_advice(self):
        for cause in (channels.CAUSE_QUOTA, channels.CAUSE_AUTH, channels.CAUSE_RATE,
                      channels.CAUSE_TRANSPORT, channels.CAUSE_CHANNEL, channels.CAUSE_ERROR,
                      channels.CAUSE_EXIT):
            for channel in ("tikhub", "socialdatax", ""):
                for covered in (False, True):
                    with self.subTest(cause=cause, channel=channel, covered=covered):
                        t = channels.Trouble(cause=cause, channel=channel, covered=covered)
                        for text in (t.advice, t.title):
                            self.assertNotIn("http", text)
                            self.assertNotIn("Key", text)
                            self.assertNotIn("技术", text)
                            self.assertNotIn("先开备用通道", text)


class TestEmptyDiagnosis(unittest.TestCase):
    def test_server_row_shows_a_grey_dash(self):
        bare = panel_view._todo_row(_todo("a", "刷新失败"), 8.0, False, main=True, resolvable=True)
        self.assertIn("<span class='diagnostic-summary muted'>—</span>", bare)
        self.assertIn(">详情</button>", bare)
        self.assertNotIn("诊断与评论摘要", bare)
        todo = _todo("b", "刷新失败")
        todo.diagnosis = "连不上数据通道"
        row = panel_view._todo_row(todo, 8.0, False, main=True, resolvable=True)
        self.assertIn("<span class='diagnostic-summary'>连不上数据通道</span>", row)

    def test_script_does_the_same_in_both_places(self):
        script = panel_view._SCRIPT
        self.assertIn("(diagnostic ? esc(diagnostic.slice(0, 48)) : '—')", script)
        self.assertIn('summary.textContent = detail ? detail.slice(0, 48) : "—"; '
                      'summary.classList.toggle("muted", !detail);', script)
        self.assertNotIn("诊断与评论摘要", script)


class TestReasonHelp(unittest.TestCase):
    def manual_rows(self):
        text = (ROOT / "docs" / "运营手册.md").read_text(encoding="utf-8")
        part = text[text.index("### 3.2 要人管的行"):text.index("### 3.3")]
        rows = []
        for line in part.splitlines():
            if line.startswith("| ") and not line.startswith("| 标签 "):
                rows.append(tuple(c.strip() for c in line.strip().strip("|").split("|")))
        return rows

    def test_the_handbook_table_is_the_page_table_word_for_word(self):
        self.assertEqual(self.manual_rows(), [tuple(r) for r in panel_view.REASON_HELP])

    def test_every_tag_has_a_row(self):
        tags = [r[0] for r in panel_view.REASON_HELP]
        self.assertEqual(sorted(tags), sorted(panel_view._REASON_CLASS))
        whos = dict((r[0], r[1]) for r in panel_view.REASON_HELP)
        for tag in ("风控中", "已失效", "置顶掉了"):
            self.assertEqual(whos[tag], "执行（监控投流转过去）")
        for tag in ("刷新失败", "需重新整理", "卡住了"):
            self.assertEqual(whos[tag], "监控投流")
        self.assertEqual(whos["有负面"], "监控投流（策略定怎么回）")
        stuck = dict((r[0], r[2]) for r in panel_view.REASON_HELP)["卡住了"]
        self.assertIn("截图发 owner", stuck)

    def test_the_table_sits_open_in_the_help(self):
        html = _page([_snap([_todo("a", "风控中")])])
        help_box = re.search(r"<details class=monitor-help open>.*?</details>", html, re.S).group(0)
        self.assertIn("<table class=reason-help>", help_box)
        for tag, who, what, done in panel_view.REASON_HELP:
            self.assertIn(f"<td data-k='做什么'>{panel_view._e(what)}</td>", help_box)
            self.assertIn(f"<td data-k='谁'>{panel_view._e(who)}</td>", help_box)
            self.assertIn(f"<td data-k='做完'>{panel_view._e(done)}</td>", help_box)

    def test_the_table_does_not_scroll_sideways_on_phones(self):
        """390px 上 640px 宽的表会把「做完」挤到屏外：≤700px 一行拆开，去掉最小宽度（复核）。"""
        style = panel_view._STYLE
        at = style.index("table.reason-help thead{display:none}")
        self.assertIn("@media (max-width:700px)", style[at - 300:at])
        block = style[at:style.index("}\n}", at)]
        self.assertIn("table.reason-help tr{display:grid", block)
        self.assertIn("table.reason-help td[data-k]::before", block)
        self.assertIn(".tablewrap table.reason-help{min-width:0", style[at - 300:at])

    def test_chips_carry_the_same_sentence(self):
        title = panel_view.reason_title("风控中")
        self.assertTrue(title.startswith("执行（监控投流转过去）：平台打了审核 / 受限标记。"))
        self.assertTrue(title.endswith("。做完：点「已处理」"))
        row = panel_view._todo_row(_todo("a", "风控中"), 8.0, False, main=True, resolvable=True)
        self.assertIn(f"title='{panel_view._e(title)}'>风控中</span>", row)
        self.assertEqual(panel_view.reason_title("不认得的"), "")
        # 前端画的 chip 用同一份（.todo-panel 上的 data-reason-help）。
        html = _page([_snap([_todo("a", "风控中")])])
        self.assertIn("data-reason-help='", html)
        self.assertIn("reasonHelp[r] ? ' title=\"' + attr(reasonHelp[r])", panel_view._SCRIPT)

    def test_yellow_balance_adds_the_half_sentence(self):
        cfg = _config()
        warn = panel.Runway(days=10.0, yuan_per_day=9.0, yuan_left=90.0)
        box = "".join(panel_view._runway_box(warn, cfg))
        self.assertIn(panel_view.RUNWAY_ASK, box)
        self.assertEqual(panel_view.RUNWAY_ASK, "截图发 owner 充值")
        fine = panel.Runway(days=40.0, yuan_per_day=2.0, yuan_left=80.0)
        self.assertNotIn(panel_view.RUNWAY_ASK, "".join(panel_view._runway_box(fine, cfg)))


class TestCostLine(unittest.TestCase):
    def test_one_sentence_under_the_lede(self):
        html = _page([_snap()])
        self.assertIn(f"<p class=lede-cost>{panel_view._e(panel_view.COST_LINE)}</p>", html)
        for thing in ("排队刷新", "老帖继续查", "「启用」一张表", "「参数」", "AI 归纳",
                      "备用通道", "搜索可见试跑"):
            self.assertIn(thing, panel_view.COST_LINE)
        # D-233：只有点「AI 归纳（按次计费）」才请求；展开、切项目、换日期、复制都不花钱。
        self.assertIn("每日汇报里点「AI 归纳（按次计费）」——只有点它才请求，展开、切项目、换日期、复制都不花钱",
                      panel_view.COST_LINE)
        self.assertTrue(panel_view.COST_LINE.startswith("会花钱的："))
        self.assertIsNone(re.search(r"¥\s*\d", panel_view.COST_LINE), "不写单价")
        manual = (ROOT / "docs" / "运营手册.md").read_text(encoding="utf-8")
        self.assertIn(panel_view.COST_LINE, manual)
        self.assertIn(panel_view.STANDBY_ASK, manual)


class TestDailyShortcut(unittest.TestCase):
    def test_the_row_and_the_copy_button_are_outside_the_folds(self):
        html = _page([_snap([_todo("a", "风控中")])])
        at = html.index("<div class=daily-quick id=s-daily>")
        before = html[:at]
        self.assertEqual(before.count("<details"), before.count("</details>"),
                         "每日汇报那一行不在任何折叠里面")
        row = html[at:html.index("</div>", at)]
        self.assertIn("id=copyReport", row)
        self.assertIn("id=openReport", row)
        self.assertEqual(html.count("id=copyReport"), 1)
        # 复制不用展开，但内容特征、竞品、注意点在折叠里：按钮旁边一行小字说一声（复核）。
        self.assertIn(f"<span class='muted daily-quick-hint'>{panel_view._e(panel_view.DAILY_COPY_HINT)}</span>", row)
        self.assertIn("「展开看」", panel_view.DAILY_COPY_HINT)
        for part in ("内容特征", "竞品", "注意点"):
            self.assertIn(part, panel_view.DAILY_COPY_HINT)

    def test_the_sidebar_links_to_it_and_the_script_opens_the_folds(self):
        nav = _nav(_page([_snap()]))
        self.assertIn("href='#s-daily'", nav)
        self.assertIn("每日汇报（16:00）", nav)
        self.assertLess(nav.index("href='#s-work'"), nav.index("href='#s-daily'"))
        script = panel_view._SCRIPT
        self.assertIn("function openDaily(scroll)", script)
        self.assertIn("document.querySelectorAll(\"a[href='#s-daily'],#openReport\")", script)

    def test_the_daily_report_says_what_was_done(self):
        from tests import test_daily_report as dr
        r = dr.report([dr.status("resolved", dr.START + 3, "old")])
        self.assertIn("本期做了什么（含存量问题）：已处理 1 行", r["text"])
        self.assertNotIn("本期运营操作", r["text"])
        self.assertIn("本期做了什么（含存量）", panel_view._SCRIPT)
        self.assertNotIn("本期运营操作", panel_view._SCRIPT)


class TestPhoneHeadings(unittest.TestCase):
    def test_the_long_heading_wraps_as_a_whole_on_phones(self):
        """390px 上「加表 / 改配置」后半句太长会把标题挤断成「加表 / 改配」+「置」：
        ≤700px 让 h2 换行，后半句整句落到下一行（复核）。"""
        style = panel_view._STYLE
        at = style.index(".content>h2{flex-wrap:wrap")
        self.assertIn("@media (max-width:700px){", style[at - 40:at])
        self.assertLess(style.index("h2 .h2-who{"), at)


class TestOneNameForTheSection(unittest.TestCase):
    NAME = "下面「加表 / 改配置」那一节"

    def test_h2_and_member_line(self):
        html = panel_view._projects_section(_config())
        self.assertTrue(html.startswith("<h2 id=s-manage>加表 / 改配置"
                                        "<span class=h2-who>（owner 用；成员只点「启用」）</span></h2>"))
        self.assertIn("加表 / 改配置", panel_fonts.DISPLAY_TEXT)
        chars = (ROOT / "xhsearch" / "fonts" / "display.chars.txt").read_text(encoding="utf-8")
        for ch in "加表改配置":
            self.assertIn(ch, chars)

    def test_owner_tools_sit_in_a_closed_fold(self):
        html = panel_view._projects_section(_config())
        fold = html.index("<details class=owner-set id=ownerSet>")
        self.assertNotIn("<details class=owner-set id=ownerSet open", html)
        outside = html[:fold]
        for marker in ("id=btnCreate", "id=addLabel", "id=projectsOwner", "id=share", "id=colOrder"):
            self.assertNotIn(marker, outside)
            self.assertIn(marker, html[fold:])
        self.assertIn("<summary>owner 用的设置</summary>", html)
        self.assertIn("id=projects>", outside)
        self.assertNotIn("FEISHU", html)
        self.assertNotIn("PANEL_", html)
        self.assertIn("要打开，截图发 owner", html)

    @unittest.skipUnless(shutil.which("node"), "浏览器脚本行为检查需要 Node")
    def test_member_list_only_offers_enable(self):
        """真跑一遍画清单的两个函数：外面成员那份只有「启用」（而且只给停用的表），没有补列 / 参数 /
        移除，也不露飞书表的链接；折叠里 owner 那份才有这些。"""
        funcs = "".join(keep_tests.script_function(name)
                        for name in ("projChip", "memberRow", "ownerRow"))
        program = (
            "function esc(s){ return String(s); } function attr(s){ return String(s); }\n"
            "function thresholdForm(e){ return '<div class=thr></div>'; }\n" + funcs +
            "var on = {label: 'DEMO_on', enabled: true, record_id: 'recA', target: 'https://x.feishu.cn/base/BASE?table=TBL',"
            " app_token: 'BASE', table_id: 'TBL'};\n"
            "var off = {label: 'DEMO_off', enabled: false, record_id: 'recB', target: 'https://x.feishu.cn/base/BASE?table=TB2',"
            " app_token: 'BASE', table_id: 'TB2'};\n"
            "process.stdout.write(JSON.stringify({member_on: memberRow(on), member_off: memberRow(off),"
            " owner_on: ownerRow(on), owner_off: ownerRow(off)}));")
        out = keep_tests.run_node(program)
        for key in ("member_on", "member_off"):
            for act in ("build", "remove", "thresholds"):
                self.assertNotIn(f"data-act={act}", out[key])
            self.assertNotIn("feishu.cn", out[key])
            self.assertNotIn("TBL", out[key])
        self.assertNotIn("data-act=enable", out["member_on"])
        self.assertIn("data-act=enable data-rec='recB' data-on='1'>启用</button>", out["member_off"])
        for key in ("owner_on", "owner_off"):
            for act in ("build", "remove", "thresholds"):
                self.assertIn(f"data-act={act}", out[key])
            self.assertIn("feishu.cn", out[key])
        self.assertIn("data-on='0'>停用</button>", out["owner_on"])
        self.assertNotIn("data-on='1'", out["owner_off"])
        script = panel_view._SCRIPT
        self.assertIn("list.innerHTML = j.entries.map(memberRow).join(\"\");", script)
        self.assertIn("ownerList.innerHTML = j.entries.map(ownerRow).join(\"\");", script)

    def test_every_sentence_that_points_there_uses_the_name(self):
        self.assertIn(self.NAME, panel_view.CHECK_NOTE)

        def page(projects, disabled):
            overview = summary.Overview(projects=list(projects))
            overview.disabled_tables = list(disabled)
            return panel_view.overview_page(overview=overview, error="", fetched_at=1756209600.0,
                                            config=_config(), runs=[],
                                            balances=[balance.Balance(channel="tikhub", label="TikHub",
                                                                      amount=12.5, unit="USD",
                                                                      yuan=90.0, rate=7.2)])
        some_off = page([_snap()], ["DEMO_phase2"])
        self.assertIn("要恢复，去下面「加表 / 改配置」那一节点「启用」。", some_off)
        all_off = page([], ["DEMO_phase2"])
        self.assertIn("要恢复，去下面「加表 / 改配置」那一节点「启用」。", all_off)
        none = page([], [])
        self.assertIn("在下面「加表 / 改配置」那一节加第一张。", none)
        for html in (some_off, all_off, none):
            self.assertNotIn("下面「项目」里", html)
            self.assertNotIn("面板「项目」里", html)
        page = some_off
        source = pathlib.Path(schema.__file__).read_text(encoding="utf-8")
        self.assertNotIn("在面板「项目」里", source)
        self.assertIn("在面板下面「加表 / 改配置」那一节的「owner 用的设置」里点这张表的", source)
        nav = _nav(page)
        self.assertIn("加表 / 改配置", nav)


class TestKeepTableOnPhones(unittest.TestCase):
    def test_cells_are_labelled_and_the_css_regrids_them(self):
        view = keep_tests.TestView("test_the_section_lists_every_state")
        html = panel_view._keep_section(view.overview(view.book()), 8.0, True)
        self.assertIn("<table class=keep-rows>", html)
        for label in ("哪天点的", "状态", "上次检查", "下次检查", "负面", "30 天多花"):
            self.assertIn(f"data-k='{label}'", html)
        style = panel_view._STYLE
        block = style[style.index("table.keep-rows thead{display:none}") - 400:]
        self.assertIn("@media (max-width:700px)", block[:400])
        self.assertIn("table.keep-rows tr{display:grid", style)
        self.assertIn("table.keep-rows td[data-k]::before", style)


class TestWorst(unittest.TestCase):
    def test_the_filter_and_the_card_say_the_same(self):
        html = _page([_snap([_todo("a", "风控中")])])
        self.assertIn(f"<option value=r>最急 · {panel_view.WORST_SUB}</option>", html)
        self.assertIn(f"<div class='s'>{panel_view.WORST_SUB}</div>", _kpi(html))

    def test_an_outage_refresh_failure_is_not_urgent_on_first_paint(self):
        swept = _todo("a", "刷新失败")
        swept.post_key = "xhs:" + "a" * 24
        bad_link = _todo("b", "刷新失败")
        bad_link.post_key = "xhs:" + "b" * 24
        bad_link.diagnosis = "认不出这条链接（错误码 bad_link）"
        risk = _todo("c", "风控中")
        todos = [swept, bad_link, risk]
        calm = _kpi(_page([_snap(todos)]))
        self.assertIn("<div class=k>最急</div><div class='n num'>3</div>", calm)
        hit = _kpi(_page([_snap(todos)], streak=_streak()))
        self.assertIn("<div class=k>最急</div><div class='n num'>2</div>", hit)
        # 链接认不出这种串（不是通道的事）不改口径。
        not_channel = channels.FailingStreak(runs=3, rows=10, since=None, kinds={"unknown": 1},
                                             platform="xhs",
                                             groups=({"channel": "", "code": "bad_link", "rows": 10},))
        self.assertEqual(channels.outage_marks(not_channel), [])
        self.assertEqual(channels.outage_marks(None), [])
        self.assertEqual(channels.outage_marks([_streak()]),
                         [{"platform": "xhs", "since_ms": 1795822000000,
                           "who": "数据通道"}])


class TestSmallWords(unittest.TestCase):
    def test_times_read_the_same_everywhere(self):
        script = panel_view._SCRIPT
        china = script[script.index("function chinaTime(ms, withDate)"):]
        china = china[:china.index("\n  }\n")]
        self.assertNotIn('"/"', china)
        self.assertNotIn(".replace(", china)

    def test_no_ask_tech_on_the_monitor_page(self):
        html = _page([_snap([_todo("a", "刷新失败")])], outages=[_stopped_outage()],
                     streak=_streak(), standby=_off())
        text = _visible(html)
        for phrase in ASK_TECH:
            self.assertNotIn(phrase, text)
        self.assertNotIn("爆帖", text)

    def test_index_section_without_a_registry_asks_the_owner(self):
        """没接登记表时「搜索指数（每周一贴）」那一块只说一句：截图发 owner，不叫人找技术（复核）。"""
        from xhsearch import period_view
        html, count = period_view.monitor_section(None, None, [], feishu_base="", now_ms=1756209600000)
        self.assertEqual(count, "")
        self.assertIn(period_view._e(period_view.NO_REGISTRY), html)
        text = _visible(html)
        self.assertIn("截图发 owner", text)
        for phrase in ASK_TECH:
            self.assertNotIn(phrase, text)

    def test_no_model_name_on_the_page(self):
        """每日汇报「正在归纳」那句不写模型名（复核 nit）。"""
        script = panel_view._SCRIPT
        self.assertNotIn("DeepSeek", script)
        self.assertEqual(script.count('"AI 正在归纳本期内容特征…"'), 2)

    def test_runner_line_that_reaches_the_diagnosis(self):
        source = (ROOT / "xhsearch" / "runner.py").read_text(encoding="utf-8")
        self.assertIn("请在表里贴含数字 ID 的完整链接；贴不出来就截图发 owner", source)
        self.assertNotIn("_API_KEY 并在面板", source)


if __name__ == "__main__":
    unittest.main()
