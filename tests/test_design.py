"""面板视觉的机器闸（BYWOOD 设计系统 v6.3 · 色板 v5.1 · 界面轨「管理后台」）。

设计系统自己带一个 `tools/check-design.py`（v4.2），但那个工具在**设计系统包里**，
不在这个仓库——CI 上跑不到。所以把它管的那几条里**最容易在改样式时踩回去**
的，在这里用离线测试钉一遍：色板外色值、标志青只做底、圆角两档、阴影、渐变、
毛玻璃、动效写法、emoji 当图标。

这不是复述整份规范（那会变成维护两份），只钉**不需要看上下文就能判**的硬规则 +
这一轨特有的几条构件约束。品牌跑偏在这个体系里算构建错误，不是审美分歧——
那就得有个东西在构建时会红。

v6.3（2026-11-20）线上载体的容器改圆角：容器 12、控件 8、嵌一层减 4，表格与顶栏仍直角。
v6.1（2026-11-19）相对 v5.4 改了的规则，这里跟着改了：控件圆角 8px 与内件 4px
（v5.9 起）、文字链由赭石改为墨字 + 青下划线、标志青面除登录页外还给「待办清零」
那一刻、标志青 token 改名 --color-field-brand（v4.1 闸只认这个名字）、
新增 [MOTION] 与字号档位两条。
"""

import re
import unittest

from xhsearch import balance, panel, panel_view, summary
from xhsearch.config import Settings


class FakeTableRun:
    label = "项目甲"
    breaker_tripped = False
    failovers = 0


class FakeRun:
    """运行历史那一行。**fixture 必须带上它**——`_run_row` 里有两个金额单元格，
    render() 不给 runs 的话它们永远不会被任何测试看到。"""

    run_id, mode = "r1", "sweep"
    started_at, ended_at = 1756209000.0, 1756209300.0
    exit_code, error, rows = 0, "", 42
    cost_yuan, points_balance, points_yuan = 3.16, 4200, 42.0
    channels_dead = stopped = False
    budget_stopped = ""
    finished = True
    breaker_tripped = False
    failovers = 1
    tables = [FakeTableRun()]


def render() -> str:
    cfg = panel.PanelConfig.from_env({
        "PANEL_PASSWORD": "a-long-enough-password",
        "FEISHU_DOMAIN": "https://x.feishu.cn"})
    cfg.api_keys = {"tikhub": "k"}
    ov = summary.Overview(projects=[summary.ProjectSnapshot(
        label="项目甲", app_token="bascnA", table_id="tbl1",
        table_url="https://x.feishu.cn/base/bascnA?table=tbl1")])
    bal = [balance.Balance(channel="tikhub", label="TikHub", amount=12.5,
                           unit="USD", yuan=90.0, rate=7.2)]
    rw = panel.Runway(days=9.0, yuan_per_day=14.6, yuan_left=132.0,
                      runs_used=12, hours_covered=24.0)
    # 备用通道开关卡和「全部刷新失败」那条带子也进 fixture：金额带 num、数字和量词之间
    # 留空格、不许 emoji 这几条，新加的文案一样要守。
    from xhsearch import channels, standby
    switch = standby.View(state=standby.State(enabled=False), platforms=("xhs", "douyin"))
    streak = channels.FailingStreak(runs=3, rows=12, since=1756200000.0)
    # 「巡查卡住了」那条（2026-12-11 加）也进来，守同样几条。
    trouble = channels.Trouble(cause=channels.CAUSE_QUOTA, channel="tikhub", platforms=("xhs",),
                               detail="[quota/402] 余额不足", runs=3, since=1756200000.0, rows=12)
    # 「搜索可见试跑」上面那一小段「今天的日检拿没拿到页」（2026-12-13 加）也进来：整段 400 那种红的，
    # 带不扣费的次数，守同样几条。
    from xhsearch import search_daily, search_daily_view
    daily = search_daily_view.monitor_brief(search_daily.view(
        '{"v": 1, "at": 1756209600, "month": {"month": "2025-08"}, "today": {"day": "2025-08-26", '
        '"started_at": 1756209000, "free_today": 3, "tables": [{"words": ['
        '{"k": "K01", "pages": 0}, {"k": "K02", "pages": 0}]}]}}',
        cap=100.0, problem="", feishu_base="https://x.feishu.cn", now=1756209600.0))
    return panel_view.overview_page(
        overview=ov, error="", fetched_at=1756209600.0, config=cfg,
        balances=bal, runway=rw, runs=[FakeRun()], standby=switch, streak=streak,
        trouble=trouble, search_daily_html=daily)


# tokens/palette.json v5.1 的 screen 节（light + dark）+ brand 节 + 中性值。
# 唯一事实源在设计系统包里；这里是它的一份副本，改色板要两边同改。
# v5 品牌换届「青赭双色制」：旧的藏蓝×正红（#235E8E/#D9232B/#E5262B 一族）
# 整体退役，不在此列——它们再出现就是回退，理应红。
# v5.1「标志青回归」：主色由 #1C4F62（H196°）收回到标志色相 #1E5754（H177°），
# 深色主色由渐变冷端 #3CAAD2 改暖端 #6AC1BD；v5.0 那五个值同样退役。
PALETTE = {
    # light
    "#1E5754", "#16413F", "#B8502F", "#E3EFEF", "#F8EAE2",
    "#00B578", "#FF8F1F", "#D92B3C",
    "#B02330", "#006B4A", "#995400",
    "#F3F4F6", "#EAECEF", "#FFFFFF", "#E5E6EB",
    # dark
    "#6AC1BD", "#48A8A3", "#D97E55", "#A84528", "#163B39", "#3D291F",
    "#21B183", "#FFA24D", "#E8575C", "#C64449", "#7FE0BD", "#FFC38A",
    "#FF9A9E", "#0F1318", "#151A20", "#1B222B", "#2B3440",
    # brand（标志主青：标志图形 + 品牌面色，做底不做字；深赭石是浅底文字的加深档）
    "#7ED1CD", "#8A3A20",
    "#FFF", "#000", "#000000",
}

# 标志青 #7ED1CD 在标志图形之外唯一合法的写法：做底（v5.1 品牌面色）。
# 与设计系统 tools/check-design.py v4.1 的 RE_TEAL_FIELD 同一条判据：整段
# background 声明，或 token 定义 --color-field-brand。
RE_TEAL_FIELD = re.compile(
    r"(?i)(background(?:-color)?\s*:[^;{}]*|--color-field-brand\s*:[^;{}]*)")


class TestPalette(unittest.TestCase):
    def test_every_hex_in_the_page_is_from_the_palette(self):
        """业务代码里禁止裸 hex；这里连渲染出来的页面一起查。

        标志主青 `#7ED1CD` 只允许出现在标志图形本身（BRAND.md §2），
        下面单独有一条钉它。
        """
        html = render() + panel_view.login_page("x")
        bad = {h.upper() for h in re.findall(r"#[0-9a-fA-F]{3,8}\b", html)
               if h.upper() not in PALETTE}
        self.assertEqual(bad, set(), f"页面上出现了色板外的色值：{sorted(bad)}")

    def test_the_retired_duo_does_not_come_back(self):
        """v5 换届：藏蓝×正红双色制连同双箭图形一起退役（BRAND.md §1）。
        已交付旧件不追溯回刷，但**这个面板跟着设计系统走**——旧色一露头
        就是有人从旧代码里抄了样式。"""
        html = render() + panel_view.login_page("x")
        for old in ("#235E8E", "#1B4A72", "#D9232B", "#E5262B",
                    "#3F7FB2", "#346892", "#C22329", "#1E3B54", "#442228"):
            self.assertNotIn(old, html.upper(),
                             f"退役的旧品牌色 {old} 又出现了")

    def test_the_v50_teal_blue_does_not_come_back_either(self):
        """v5.1「标志青回归」：v5.0 的主色取自渐变冷端（H196°），比标志偏蓝
        19°，整套读成深湖蓝。那五个值退役，再出现就是从上一版抄了样式。"""
        html = render() + panel_view.login_page("x")
        for old in ("#1C4F62", "#123A48", "#3CAAD2", "#2E88AB", "#16323C"):
            self.assertNotIn(old, html.upper(),
                             f"v5.0 的偏蓝主色 {old} 又出现了")

    def test_the_logo_teal_is_a_field_never_a_foreground(self):
        """标志主青（v5.1）：标志图形 + 品牌面色，**做底不做字**。

        白底 1.77:1 管的是「青作前景」——文字、线条、描边、独立山形都不用。
        所以它在页面字节里只许两种落点：<svg …aria-label="BYWOOD"> 里，
        或写在 background / --field-brand 里。写进 color / border / stroke /
        fill 就是当前景用，判据与设计系统 check-design.py 的 RE_TEAL_FIELD 同。
        本面板的山形走 currentColor，所以前一种落点通常一处都没有。
        """
        html = render() + panel_view.login_page("x")
        marks = re.compile(r"<svg[^>]*aria-label=\"BYWOOD\".*?</svg>", re.S)
        rest = RE_TEAL_FIELD.sub("", marks.sub("", html))
        self.assertNotIn("#7ED1CD", rest.upper(),
                         "标志主青当前景用了（color / border / stroke / fill）")


class TestBrandField(unittest.TestCase):
    """标志青面（DESIGN.md §二「承诺与识别」）：青面三件套——青底 · 墨字 · 墨版标志；
    不放白字（1.77）、不放赭石（2.81）、不放青色山形。"""

    def test_the_login_page_has_exactly_one_field(self):
        """登录页是品牌时刻（识别），青面的主场；一块，不多。"""
        html = panel_view.login_page("")
        self.assertEqual(html.count("class=field>"), 1)

    def test_the_dashboard_uses_the_field_only_for_the_all_clear(self):
        """后台用画布 + 白表面组织界面，四种底以块出现（scenarios/03 v6 适配）。
        标志青只给「值得庆祝的那一刻」（CRAFT §一）：待办清零。不给装饰，不给任何
        天天出现的东西——除了文字选中色（ui.css 原样）和登录页，样式里只有它一处。"""
        css = css_without_comments()
        body = css.split("*{box-sizing", 1)[1]
        owners = set()
        for selector, decls in re.findall(r"([^{}]+)\{([^{}]*)\}", body):
            if re.search(r"background(?:-color)?:var\(--field\)", decls):
                owners.add(selector.strip())
        self.assertEqual(owners, {"::selection", ".login .field", "#todoEmpty"})
        self.assertNotIn("class=field>", render(), "后台那一屏不开登录页那块青面")
        self.assertIn("id=todoEmpty", render(), "fixture 没有待办时应该出现清零那一块")

    def test_ink_on_teal_and_the_mono_mark(self):
        """三件套固定不拆：青底 · 墨字 · 墨版标志。块的文字色是墨（rgba 黑 .9）；
        标志用 logo/horizontal/bywood-horizontal-black 原件——青山形在青面上会消失。"""
        css = css_without_comments()
        rule = re.search(r"\.login \.field\{([^}]+)\}", css)
        self.assertIsNotNone(rule, "登录页没有品牌面色块的样式")
        self.assertIn("background:var(--field)", rule.group(1))
        self.assertIn("color:var(--ink-on-field)", rule.group(1))
        root = re.search(r":root\{([^}]+)\}", css).group(1)
        self.assertRegex(root, r"--ink-on-field:rgba\(0,0,0,\.9\d*\)")
        self.assertIn("--field:var(--color-field-brand)", root)
        brand = re.search(r"\.login \.field \.brand\{([^}]+)\}", css)
        self.assertIsNotNone(brand)
        self.assertIn("color:inherit", brand.group(1))
        html = panel_view.login_page("")
        field = re.search(r"<div class=field>(.*?)</div>\s*<div class=body>", html, re.S).group(1)
        self.assertIn(panel_view._LOGO_INK, field)
        self.assertNotIn("#7ED1CD", panel_view._LOGO_INK.upper(), "青面上的标志必须是墨版")

    def test_nothing_white_or_ochre_inside_the_field(self):
        """白字压青 1.77、赭石压青 2.81，都不过。块内不放链接（赭）、
        不放按钮（主色底白字）、不放任何自带颜色的东西。"""
        html = panel_view.login_page("x")
        field = re.search(r"<div class=field>(.*?)</div>\s*<div class=body>",
                          html, re.S)
        self.assertIsNotNone(field, "登录页的青面块结构变了")
        inner = field.group(1)
        for banned in ("<a ", "<button", "class=primary", "class=chip",
                       "class=muted", "style="):
            self.assertNotIn(banned, inner, f"青面块里出现了 {banned}")

    def test_the_field_is_the_same_teal_in_both_modes(self):
        """palette.json：fieldBrand 两模式同值，块内墨字——深色模式不翻它。
        名字照 tokens/ui.css 写 --color-field-brand：check-design.py v4.1 的
        [LOGO] 围栏只认这个名字，写成别的名字会被当成「标志青当前景用」。"""
        css = css_without_comments()
        self.assertEqual(css.count("--color-field-brand:#7ED1CD"), 1,
                         "品牌面色只在 :root 定一次，深色块不该再写一遍")

    def test_the_field_carries_one_judgement_not_a_slogan(self):
        """语法「判断先行」：青面上是一句 ≤14 字、能被复述的判断。登录页是三个面板共用的入口
        （owner 12-11），那一句说的是三个面板各管各的；「面板负责发现」是监控面板自己的话，不放这里。"""
        html = panel_view.login_page("")
        say = re.search(r"<p class=say>(.*?)</p>", html)
        self.assertIsNotNone(say, "青面块里没有那一句")
        # 按逗号分两行排（2026-12-13，每行一个 <span>，CSS 让它独占一行），字还是那一句。
        self.assertEqual(say.group(1), "".join(f"<span>{line}</span>" for line in panel_view.LOGIN_SAY_LINES))
        self.assertEqual(panel_view.LOGIN_SAY_LINES, ("三个面板各管各的，", "从这里进。"))
        self.assertIn(".login .field .say span{display:block}", css_without_comments())
        text = re.sub(r"<[^>]+>", "", say.group(1)).rstrip("。")
        self.assertLessEqual(len(text), 14, f"那一句太长了：{text}")
        self.assertIn("各管各的", text)
        self.assertNotIn("面板负责发现", html)


class TestQueueingIsHonest(unittest.TestCase):
    """勾「排队刷新」是面板唯一会花钱的动作，它的交互不能骗人。

    这几条钉的是 `_SCRIPT` 的源码。JS 行为最终要靠真浏览器验（这个仓库
    吃过亏：CSP 和内联 JS 语法错误都是离线测试原理上看不见的），
    但「有没有写这段逻辑」用源码判得住，而且改坏了会红。
    """

    def setUp(self):
        self.js = panel_view._SCRIPT

    def test_only_visible_rows_are_submitted(self):
        """**踩过的坑**：`selected()` 只看 `.checked`，不看行有没有被筛掉。
        筛「风控」勾 20 行 → 改筛词成「负面」再勾 15 行 → 提交 35 行，
        而屏幕上只看得见 15 行。这是实打实多花钱。
        """
        body = self.js[self.js.index("function selected()"):]
        body = body[:body.index("\n  }")]
        self.assertRegex(
            body, r"offsetParent|display|hidden|visible",
            "selected() 没有任何可见性判断——被筛掉的勾会一起提交")

    def test_the_ticks_are_cleared_after_a_successful_submit(self):
        """提交成功之后勾还在、按钮还可点、数字不变，看着像没成功，
        运营会再点一次（不翻倍花钱，但会白白再触发一次全量取数）。"""
        self.assertRegex(
            self.js, r"checked\s*=\s*false",
            "提交成功后没有取消勾选")

    def test_disabling_or_removing_a_table_reloads_the_page(self):
        """停用/移除改的是表清单，而这一页是按旧清单渲染的：不重载，
        运营会对着一张已经不在监控中的表勾「排队刷新」。"""
        branch = self.js[self.js.index('act === "enable" || act === "remove"'):]
        branch = branch[:branch.index("return;")]
        self.assertIn("location.reload()", branch)

    def test_only_rows_the_server_says_it_queued_get_the_marker(self):
        """勾成功的行就地标「排队中」——面板上分开「同样的错」和「还没刷回来」
        的唯一信号。判据必须是服务端回的真勾上了的行，而且要按 table_id + record_id 认：
        只给 record_id 的话，同名短号跨表会把别的表的行标错（D-233 U1）。
        被拒的表、整表写炸的、逐行失败的行都在勾选里，却一个都没进飞书，标了就是假的。"""
        success = self.js[self.js.index("queued_keys"):]
        success = success[:success.index("sync();")]
        self.assertIn("排队中", success)
        self.assertIn('r.table_id + "/" + r.record_id', success)
        self.assertIn("if (wanted[k]) okKeys[k] = true;", success,
                      "服务端回的键必须是本次提交过的，不认没提交过的 ID")
        self.assertIn("seen[rec] !== 1", success,
                      "老服务端只给 record_id 时，同名短号在本次提交里不唯一就不许标")
        self.assertNotIn("skipped_tables", self.js,
                         "标记判据退回到了「按被拒的表排除」——那漏掉写失败的行")

    def test_rows_on_a_hidden_project_page_do_not_count_as_visible(self):
        """待办按项目分页之后「看得见」多了一层：这一行所在的 tab 页得是
        当前这一页。别页的行 `display` 不是 none（它们只是整页 hidden），
        只看 `style.display` 会把别页勾过的行一起提交。"""
        body = self.js[self.js.index("function visible("):]
        body = body[:body.index("\n  }")]
        self.assertRegex(body, r"tabpanel|panelOf",
                         "visible() 不看所在 tab 页——别页的勾会一起提交")
        self.assertIn("hidden", body)

    def test_switching_project_page_clears_the_ticks_left_behind(self):
        """留着别页的勾，下次切回去一点就提交，而你早忘了勾过。
        勾「排队刷新」是要花钱的，不留这种潜伏状态。"""
        body = self.js[self.js.index("function showTab("):]
        body = body[:body.index("\n  }")]
        self.assertIn(".todoPick", body)
        self.assertIn(".todoAll", body)
        self.assertRegex(body, r"checked\s*=\s*false")

    def test_select_all_is_per_page(self):
        """一个全局「全选」会把别的项目页里的行也勾上——正好是上一条要防的事。
        所以每页表头一个，只管自己那张表（跨项目视角下点一个表头，等于把当前看得见的
        几张表一起勾上，但每张表仍只管自己的行）。"""
        self.assertNotIn('getElementById("todoAll")', self.js)
        handler = self.js[self.js.index('querySelectorAll("#todos .todoAll")'):]
        handler = handler[:handler.index("\n  });")]
        self.assertIn('head.closest("table")', handler)
        self.assertIn('table.querySelector(".todoAll")', handler)

    def test_the_last_project_page_is_remembered_locally(self):
        """重载后回到同一页。存本地：这是每个人自己的阅读位置，不是共享状态。"""
        self.assertIn('"linkcheck.tab"', self.js)
        self.assertIn("localStorage.getItem(TAB)", self.js)
        self.assertIn("localStorage.setItem(TAB", self.js)
        # 加载时的兜底（记住的项目这一轮没待办 → 退回第一页）不是「选」，
        # 不能覆盖记住的那个：一张表停用又启用，位置不该丢。
        self.assertIn("showTab(pick.dataset.tab, false)", self.js)
        self.assertIn("showTab(t.dataset.tab, true)", self.js)

    def test_filtering_updates_the_count_on_every_tab(self):
        """筛「风控」时别的项目命中了几行，得在各自 tab 上就看得见，
        不然分页反而把跨表视角弄丢了。"""
        handler = self.js[self.js.index('getElementById("filter")'):]
        handler = handler[:handler.index("\n  });")]
        self.assertIn("recount()", handler)

    def test_find_matches_pasted_links_by_their_content_id(self):
        """粘贴的链接带每次分享都不一样的 xsec_token；表里登记的可能是短链。
        去掉问号后面那串，再把作品 ID 单独拿出来也能命中。"""
        terms = self.js[self.js.index("function searchTerms("):]
        terms = terms[:terms.index("\n  }")]
        self.assertIn('split(/[?#]/)[0]', terms)
        self.assertIn("[0-9a-f]{24}", terms)
        match = self.js[self.js.index("function rowMatches("):]
        match = match[:match.index("\n  }")]
        self.assertIn("tr.dataset.find", match)
        self.assertIn("terms.every", match)

    def test_find_tells_where_the_matches_are_and_enter_jumps(self):
        self.assertIn("renderFindResult(terms)", self.js)
        self.assertIn("当前显示", self.js, "「当前显示」的数字只出现一次")
        self.assertNotIn("在其他项目里", self.js,
                         "D-233 U1：查找结果不再追加一排重复的项目按钮")
        self.assertIn("按项目查看", self.js, "只命中折叠老帖时给按项目查看的入口")
        self.assertIn('e.key === "Enter"', self.js)
        self.assertIn("jumpToFound()", self.js)
        self.assertIn("tr.dataset.find = findText(t)", self.js)

    def test_the_active_tab_uses_the_primary_colour(self):
        """设计系统对 tab 只定了一条：激活 Tab 用主色。"""
        rule = re.search(r"\.tabs \.tab\.on\{([^}]*)\}", css_without_comments())
        self.assertIsNotNone(rule, "没有激活 tab 的样式")
        self.assertIn("var(--primary)", rule.group(1))

    def test_refresh_failure_is_visible_and_keeps_the_current_snapshot(self):
        self.assertIn('refreshSay("没更新成："', self.js)
        self.assertIn("下面还是刚才那份数", self.js)
        self.assertIn('role=status aria-live=polite', render())

    def test_editing_thresholds_after_preview_requires_another_preview(self):
        self.assertIn('ev.target.matches(".thr input[data-col]")', self.js)
        self.assertIn('saveBtn.disabled = true', self.js)
        self.assertIn("值已变化，请重新点", self.js)

    def test_dynamic_single_quoted_attributes_use_attribute_escaping(self):
        """文本转义不含单引号；持久化项目名和飞书群名必须走 attr()。"""
        for fragment in ("data-label='\" + attr(e.label)",
                         "data-name='\" + attr(c.name)",
                         "data-rec='\" + attr(e.record_id)"):
            self.assertIn(fragment, self.js)

    def test_a_dynamically_restored_checkbox_keeps_its_name_and_solo_hint(self):
        """归档 → 主列表会新建复选框，不能丢掉名称与「全选不带」提示。"""
        self.assertIn('pickBox.setAttribute("aria-label"', self.js)
        self.assertIn('pickBox.setAttribute("title", "「全选」不会带上它', self.js)
        self.assertIn('pickBox.removeAttribute("title")', self.js)


class TestReportDraftIsExplicitAndHarmless(unittest.TestCase):
    """AI 草稿是「点了才生成、人工改」，硬约束：只有那个按钮发付费请求、不覆盖人写的东西。
    （D-233 U1：原来展开日报 / 切项目会自动归纳，那条路径已经取消。）"""

    def setUp(self):
        self.js = panel_view._SCRIPT

    def test_the_model_is_only_called_from_the_explicit_button(self):
        """付费请求只能挂在 requestDraft 里，而 requestDraft 只能由那个按钮触发。"""
        body = self.js[self.js.index("function requestDraft("):]
        body = body[:body.index("\n  }")]
        self.assertIn("/api/report-ai", body)
        self.assertNotIn("/api/report-ai", self.js[:self.js.index("function requestDraft(")])
        self.assertNotIn("maybeDraft", self.js, "自动归纳的钩子已经取消，展开/切项目不再花钱")
        self.assertEqual(self.js.count("requestDraft(true)"), 2,
                         "只有按钮那两处（确认后 / 无需确认）会发付费请求")

    def test_only_one_project_can_be_drafted(self):
        body = self.js[self.js.index("function requestDraft("):]
        body = body[:body.index("\n  }")]
        self.assertIn("workProject.value", body)
        self.assertIn("draftState", body)

    def test_existing_human_text_is_never_overwritten(self):
        body = self.js[self.js.index("function applyDraft("):]
        body = body[:body.index("\n  }")]
        self.assertIn("replace || !reportFeatures.value.trim()", body)
        self.assertIn("replace || !reportCompetitors.value.trim()", body)
        # 竞品为空时不许把人工写的清掉
        self.assertNotIn("reportCompetitors.value = \"\"", body)

    def test_a_response_for_another_window_is_kept_for_that_window(self):
        """切到别的项目/日期时还在路上的草稿：不填进眼前这一期，但记在它自己那一期，
        回去时再填——扔掉等于白花一次钱，那一期还会一直停在「正在归纳」。"""
        body = self.js[self.js.index("function requestDraft("):]
        body = body[:body.index("\n  }\n") + 4]
        self.assertIn("if (draftSeq[key] !== seq) return;", body)
        self.assertIn("draftState[key] = j;", body)
        self.assertIn("if (key !== reportKey()) { j.unapplied", body)
        notes = self.js[self.js.index("function loadNotes("):]
        notes = notes[:notes.index("\n  }")]
        self.assertIn("known.unapplied", notes)

    def test_opening_the_report_costs_nothing(self):
        """展开外层「项目数据与每日汇报」和内层「每日汇报」只读普通日报和趋势，不发付费请求。"""
        self.assertNotIn("maybeDraft", self.js)
        toggle = self.js[self.js.index('["workDetails", "dailyPanel"].forEach'):]
        toggle = toggle[:toggle.index("});\n    }")]
        self.assertIn("activateReports()", toggle)
        self.assertNotIn("requestDraft", toggle)

    def test_a_field_the_operator_cleared_is_not_refilled_after_reload(self):
        notes = self.js[self.js.index("function loadNotes("):]
        notes = notes[:notes.index("\n  }")]
        self.assertIn("notes.drafted", notes)
        apply = self.js[self.js.index("function applyDraft("):]
        apply = apply[:apply.index("\n  }")]
        self.assertIn("saveNotes(true)", apply)

    def test_a_cooled_down_regenerate_does_not_replace_edits(self):
        body = self.js[self.js.index("function presentDraft("):]
        body = body[:body.index("\n  }")]
        self.assertIn("j.forced && j.cached", body)
        self.assertIn("applyDraft(j, false)", body)

    def test_a_failed_draft_is_not_retried_by_polling(self):
        """**踩过的坑**：失败只记成 undefined，60 秒轮询会每分钟再打一次付费接口。
        现在没有自动路径，重试只能靠再点那个按钮。"""
        retry = self.js[self.js.index("function requestDraft("):]
        retry = retry[:retry.index("var seq = draftSeq[key]")]
        self.assertIn("if (!force && known) return;", retry)
        self.assertIn('known.status === "loading"', retry, "并发点击只发一次")

    def test_failure_keeps_the_fields_editable_and_says_what_happened(self):
        self.assertIn("可人工填写，或再点一次按钮重试", self.js)
        self.assertIn("AI 草稿没生成出来", self.js)

    def test_the_status_line_reflects_the_current_window_only(self):
        """切项目/切日期要换文案，别把上一期的话留着。"""
        body = self.js[self.js.index("function syncDraftState("):]
        body = body[:body.index("\n  }")]
        self.assertIn("draftState[reportKey()]", body)
        load = self.js[self.js.index("function loadNotes("):]
        load = load[:load.index("\n  }")]
        self.assertIn("syncDraftState()", load)

    def test_the_draft_message_admits_when_it_kept_human_text(self):
        body = self.js[self.js.index("function draftMessage("):]
        body = body[:body.index("\n  }")]
        self.assertIn("保留原样", body)
        self.assertNotIn("留空", body, "人写的竞品不会被清掉，说「留空」是假的")

    def test_the_old_placeholder_does_not_survive_next_to_the_draft(self):
        """日报正文曾是「待人工复核填写」，和 AI 草稿同时出现会自相矛盾。"""
        from xhsearch import daily_report as d
        events = [{"type": "scan", "at": 1, "table_id": "tbl1", "record_id": "r1",
                   "post_key": "xhs:one", "negative_checked": True,
                   "hits": [{"id": "c1", "content": "x", "keywords": ["踩雷"]}]}]
        start, end = d.window_for_date("2026-10-28")
        report = d.aggregate([{**events[0], "at": start + 1000}], start, end,
                             "tbl1", "TUGE", as_of_ms=end)
        self.assertNotIn("待人工复核填写", report["text"])
        self.assertIn("主要命中词", report["text"])

    def test_the_ai_block_is_visible_and_has_a_retry(self):
        html = render()
        self.assertIn("id=draftState", html)
        self.assertIn("id=draftReport", html)
        self.assertIn("AI 归纳，可改", html)


def css_without_comments() -> str:
    """去掉 CSS 注释再查。注释里本来就写着「border-radius: 0」这种句子
    ——那是在说明规则，不是在违反它，扫源码文本会把它当成命中。"""
    return re.sub(r"/\*.*?\*/", "", panel_view._STYLE, flags=re.S)


class TestFlatRules(unittest.TestCase):
    """圆角两档（v6.3）/ 零阴影 / 零渐变 / 零毛玻璃。"""

    # 写整值 var(--radius-control) 的只许是控件：按钮、输入类、分段的轨、侧栏导航项（v6.3 起算控件）。
    CONTROL = re.compile(r"(?:^|[\s>+~])(?:button|input|select|textarea)(?:[.:\[][^\s]*)?$"
                         r"|(?:^|\s)\.seg$|^\.side nav a$")
    ONE = ("0", "var(--radius-container)", "var(--radius-control)",
           "calc(var(--radius-container) - 4px)", "calc(var(--radius-control) - 4px)")

    def setUp(self):
        self.css = css_without_comments()

    def rules(self, *, media: bool = True):
        body = self.css.split("*{box-sizing", 1)[1]
        if not media:     # 只看默认（桌面）那一套，不看窄屏覆盖
            body = re.sub(r"@media[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", body)
        return re.findall(r"([^{}]+)\{([^{}]*)\}", body)

    def test_corners_use_only_the_two_tokens_and_their_nested_step(self):
        """线上载体（DESIGN.md §六 v6.3）：容器 var(--radius-container)（12），控件
        var(--radius-control)（8），嵌一层写 calc(… - 4px)；贴边的只圆一侧，用这几个值的
        分角写法。字面量（含 12px、8px 本身）不放行：圆角只有这两个 token。"""
        for value in re.findall(r"border-radius\s*:\s*([^;}]+)", self.css):
            value = value.strip()
            if value == "50%":
                continue                      # 本体是圆的东西
            parts = re.findall(r"calc\(var\([^)]*\)\s*-\s*4px\)|var\([^)]*\)|\S+", value)
            self.assertTrue(1 <= len(parts) <= 4, value)
            for part in parts:
                self.assertIn(part, self.ONE, f"border-radius: {value}")
        tokens = dict(re.findall(r"(--radius-[\w-]+)\s*:\s*([^;}]+)", self.css))
        self.assertEqual(tokens, {"--radius-control": "8px", "--radius-container": "12px"},
                         "圆角只有两个 token：容器 12、控件 8")

    def test_control_radius_never_lands_on_a_container(self):
        """整值的控件圆角（8）落在卡、块、面板上就错了一档：容器写 --radius-container。"""
        for selector, decls in self.rules():
            if not re.search(r"border-radius:var\(--radius-control\)(?:[;}]|$)", decls):
                continue
            for part in selector.split(","):
                self.assertRegex(part.strip(), self.CONTROL,
                                 f"控件圆角写在了不是控件的东西上：{part.strip()}")

    def test_containers_are_rounded_and_full_bleed_things_stay_square(self):
        """容器 12：KPI 块、白表面、卡、登录卡、浮层；嵌一层 8。顶栏、表格、项目行表、
        进度条铺满宽度，没有角可圆（DESIGN.md §六「仍然直角」）。"""
        radius = {}
        for selector, decls in self.rules(media=False):
            m = re.search(r"border-radius:([^;}]+)", decls)
            if m:
                for part in selector.split(","):
                    radius.setdefault(part.strip(), m.group(1).strip())
        for container in (".kpi>*", ".workbench", ".todo-panel", ".card", ".login",
                          ".top-status", ".problem"):
            self.assertEqual(radius.get(container), "var(--radius-container)", container)
        for nested in (".card .problem", ".draft-bar", ".todo-panel #todoEmpty"):
            self.assertEqual(radius.get(nested), "calc(var(--radius-container) - 4px)", nested)
        self.assertEqual(radius.get(".chip"), "calc(var(--radius-control) - 4px)")
        self.assertEqual(radius.get(".drawer"),
                         "var(--radius-container) 0 0 var(--radius-container)",
                         "抽屉贴着右边：只圆靠内容的两个角")
        for square in (".top", "table", ".tabs .tab", ".pbar", ".side"):
            self.assertIn(radius.get(square, "0"), ("0",), f"{square} 应该是直角")
        # 圆角容器里贴边的段落不另写圆角，由外层裁
        self.assertRegex(self.css, r"\.workbench,\.login,\.top-status\{overflow:clip\}")

    def test_no_shadows(self):
        """零阴影（D-233）：整份样式里只许抽屉那一条 `var(--shadow-sheet)`。

        D-229 那套受控阴影 Token 白名单（键面、卡片、浮层、凹槽）整套退场——静止态只用平面、
        字重、留白和分隔线组织信息。骨架亮带与真实抽屉原有的分层例外独立保留，所以这里只放行
        抽屉这一个 Token，别的 `box-shadow` 一律不行，`none` / `inherit` 除外。"""
        found = []
        for v in re.findall(r"box-shadow\s*:\s*([^;}]+)", self.css):
            val = v.strip()
            if val in ("none", "inherit") or val == "var(--shadow-sheet)":
                continue
            found.append(val)
        self.assertEqual(found, [], f"除抽屉 --shadow-sheet 外不许有阴影：{found}")
        # 白名单本身也得跟着退场：Token 还在，别的规则迟早会再引用它。
        tokens = set(re.findall(r"(--shadow-[\w-]+)\s*:", self.css))
        self.assertEqual(tokens, {"--shadow-sheet"},
                         f"阴影 Token 只该剩抽屉那一个：{sorted(tokens)}")

    def test_no_backdrop_filter(self):
        self.assertNotIn("backdrop-filter", self.css, "毛玻璃零豁免")

    def test_static_workspaces_never_lift_on_hover(self):
        """D-233：静态工作区没有 hover 位移，也没有卡片投影。

        `.pc` / `.addbox` / `a.card` / 分段轨与滑块都只靠底色、字重和分隔线组织信息；
        可点击的首页卡片用底色和箭头提示，整卡不抬升。"""
        for selector in (".pc", ".addbox", "a.card"):
            for part in re.findall(r"([^{}]+)\{([^{}]*)\}", self.css):
                if part[0].strip() != selector:
                    continue
                self.assertNotIn("box-shadow", part[1], f"{selector} 还有投影")
                self.assertNotRegex(part[1], r"transition:[^;}]*transform",
                                    f"{selector} 还在为抬升做 transform 过渡")
        # 整份样式里不许再有「悬停抬升」这个动作
        for sel, decls in re.findall(r"([^{}]+)\{([^{}]*)\}", self.css):
            if ":hover" not in sel:
                continue
            self.assertNotRegex(decls, r"translateY\(-\d",
                                f"悬停时往上抬：{sel.strip()}")
        # 箭头提示保留（可点击卡片靠它说明「能点进去」）
        self.assertIn(".portal-cards .card:hover .go,a.act:hover .go{transform:translateX(3px)}", self.css)
        self.assertIn("a.card:hover{background:var(--fill)}", self.css,
                      "可点击的首页卡片悬停要换底色")

    def test_opening_a_drawer_or_dialog_never_scales_the_main_column(self):
        """D-233：弹窗和抽屉打开时 `.main` 不缩放。

        抽屉连切时主表像素位置、吸顶和滚动都要稳——背景整体缩一下正好把这三样都挪了。"""
        self.assertNotIn('body[data-modal-open="1"] .main', self.css,
                         "弹窗 / 抽屉打开时还在动 .main")
        self.assertNotRegex(self.css, r"\.main\{[^}]*transform", "`.main` 上还有 transform")

    def test_the_only_gradient_is_the_skeleton_shimmer(self):
        """渐变的唯一豁免是骨架屏微光——判据和设计系统那个机器闸一致：
        看命中行前后有没有 skeleton / shimmer / 骨架 的标记。
        D-226 另允许横向滚动边缘遮罩（mask-image / -webkit-mask-image 的透明度渐变，
        不是色板背景渐变）：声明属性名必须是 mask-image / -webkit-mask-image。
        D-233 起 D-229 的 tactile-btn 触感键面微顶光豁免退场：按钮常态 / 悬停 / 按下都不许有渐变。"""
        lines = panel_view._STYLE.splitlines()
        for i, line in enumerate(lines):
            if "gradient(" not in line:
                continue
            if re.search(r"^\s*-?(?:webkit-)?mask-image\s*:.*gradient\(", line):
                continue
            ctx = "\n".join(lines[max(0, i - 3):i + 1]).lower()
            self.assertTrue("骨架" in ctx or "shimmer" in ctx or "skeleton" in ctx,
                            f"非骨架屏的渐变：{line.strip()}")


class TestNoEmojiIcons(unittest.TestCase):
    def test_the_page_uses_line_icons_not_emoji(self):
        """负面清单 #1：用 emoji 当图标。图标一律 lucide 线性内联 SVG。

        只查**渲染出来的页面**——服务端日志里的 emoji 是运维文本，
        不是界面，不在这一轨的管辖范围。
        """
        import unicodedata
        html = render() + panel_view.login_page("x")
        bad = {ch for ch in html
               if ord(ch) > 0x2100 and unicodedata.category(ch) == "So"}
        self.assertEqual(bad, set(), f"页面上有 emoji 当图标：{bad}")

    def test_icons_are_inlined_not_fetched(self):
        """CSP 是 default-src 'none'，而且这个项目零依赖——
        图标只能内联，不能是外链或字体图标。字体只有面板自带的两份，
        从自己的 /fonts/ 路由来（panel_fonts）。"""
        from xhsearch import panel_fonts
        html = render()
        self.assertIn("<svg class=\"icon\"", html)
        for pattern in ("<link", "cdn.", "unpkg", "googleapis", "@import"):
            self.assertNotIn(pattern, html, f"页面引了外部资源：{pattern}")
        faces = re.findall(r"@font-face\{([^}]*)\}", html)
        self.assertEqual(len(faces), 2)
        for face in faces:
            for url in re.findall(r"url\(([^)]*)\)", face):
                self.assertIn(url, panel_fonts.ROUTES, f"字体不是面板自带的那两份：{url}")


class TestDashboardComponents(unittest.TestCase):
    """scenarios/03 点名的两条高发 bug。"""

    def test_one_deep_block_and_at_most_three_white_cards(self):
        """负面清单 #9：同色同规格统计盒子排排坐。
        后台轨的上限是 1 个深青主块 + 最多 3 张白卡。"""
        html = render()
        kpi = re.search(r"<div class='kpi[^']*'>(.*?)</div>\s*\n", html, re.S)
        self.assertIsNotNone(kpi, "找不到 KPI 行")
        block = kpi.group(1)
        self.assertEqual(block.count("<div class=lead>"), 1,
                         "深青主块必须恰好一个")
        self.assertLessEqual(len(re.findall(r"<div class='box", block)), 3,
                             "白底 KPI 卡最多 3 张")

    def test_sidebar_active_is_tint_not_deep_block(self):
        """03 场景明文点名的 bug：侧栏激活态用了深底白字。
        应该是主浅调底 + 主色字。"""
        css = css_without_comments()
        rule = re.search(r"\.side nav a\.on\{([^}]+)\}", css)
        self.assertIsNotNone(rule)
        self.assertIn("var(--tint-primary)", rule.group(1))
        self.assertIn("var(--primary)", rule.group(1))

    def test_tables_have_no_zebra_stripes(self):
        css = css_without_comments()
        self.assertNotIn("nth-child(even)", css)
        self.assertNotIn("nth-child(odd)", css)

    def test_the_double_chevron_is_fully_retired(self):
        """v5 换标后双箭图形语言整体退役（BRAND.md §4）：区块前标、
        链接尾标、加载动画，全部没有对应物。链接可辨识性交给赭石色 +
        下划线悬停态；区块层级交给字重与深青字色。

        这条查的是**页面字节**，CSS/JS 注释也算——和 emoji 那条一个道理，
        最严也最省事。
        """
        css = css_without_comments()
        self.assertNotIn("h2::before", css, "h2 不该带前标")
        html = render() + panel_view.login_page("x")
        self.assertNotIn("»", html, "双箭已随 v5 换标退役，页面上不该再出现")

    def test_links_are_ink_with_a_teal_underline(self):
        """v6 的文字链（CRAFT §二、components/ui.css 的 .lnk）：墨字 + 60% 青的下划线，
        悬停下划线变实。v5 那套「链接一律赭石」退了——赭石一屏只给一个焦点
        （DESIGN.md §二），满页的链接把它用光了。行操作跟着全站链接走，字号进档位（sm 14）。"""
        css = css_without_comments()
        link = re.search(r"(?m)^a\{([^}]+)\}", css)
        self.assertIsNotNone(link)
        self.assertIn("color:var(--t1)", link.group(1))
        self.assertIn("text-decoration-color:var(--hl2)", link.group(1))
        self.assertNotIn("var(--accent)", link.group(1))
        self.assertIn("a:hover{text-decoration-color:currentColor}", css)
        rule = re.search(r"td a\.act\{([^}]+)\}", css)
        self.assertIsNotNone(rule, "行操作链接没有单独的样式")
        self.assertIn("var(--sm)", rule.group(1))
        self.assertIn("class=act", render())

    def test_a_space_between_a_number_and_a_chinese_unit(self):
        """模板里一律 `3 天` / `20 条` / `6 个`。

        **先把标签剥掉再查**：`9<small>天</small>` 在源码里数字和量词之间
        隔着一个标签，但渲染出来是紧挨着的——按源码查会漏掉这一类。
        """
        text = re.sub(r"<[^>]+>", "", render())
        bad = re.findall(r"\d(天|行|个|条|次|张|轮)", text)
        self.assertEqual(bad, [], f"数字和中文量词之间少了空格：{bad}")

    def test_money_numbers_carry_the_num_class(self):
        """负面清单 #12：不带 `num` 类的金额/积分数字。

        **逐个元素判。** 上一版是「页面上存在某个 num 元素」+「页面上存在 ¥」
        两个互不相干的断言——只要任意一处有 num、任意一处有 ¥ 就绿，
        而当时渲染出来的页面里有三处金额压根不带 num。那种测试比没有更糟：
        它让人以为这条规则被守着。
        """
        html = render()
        # 取每一个直接包含 ¥ 的元素，连同它的开标签
        holders = re.findall(r"<([a-z]+)([^>]*)>([^<]*¥[^<]*)</\1>", html)
        self.assertTrue(holders, "fixture 里一处金额都没有，这条测试就白写了")
        naked = [f"<{tag}{attrs}>{text.strip()}"
                 for tag, attrs, text in holders if "num" not in attrs]
        self.assertEqual(naked, [], "这些金额不带 num：\n" + "\n".join(naked))

    def test_every_money_value_has_two_decimals(self):
        """¥ 必须两位小数（负面清单 #12 的后半句）。"""
        # 标签换成**空格**不是空串：相邻元素的文字会被粘起来，
        # `¥0.00` 后面紧跟一个以 0 开头的说明句就成了假的「¥0.000」。
        text = re.sub(r"<[^>]+>", " ", render())
        bad = [m for m in re.findall(r"¥[\d,]+(?:\.\d+)?", text)
               if not re.fullmatch(r"¥[\d,]+\.\d{2}", m)]
        self.assertEqual(bad, [], f"这些金额不是两位小数：{bad}")


class TestNavigationEdges(unittest.TestCase):
    """侧栏导航的三处边界。都是「主路径没问题、边界没做」那一类。"""

    def test_anchors_clear_the_sticky_top_bar(self):
        """侧栏走原生 hash 跳转，目标会被顶到视口最上沿——而 .top 是
        56px 的 sticky，正好盖在那儿。"""
        css = css_without_comments()
        top = re.search(r"\.top\{[^}]*height:(\d+)px", css)
        self.assertIsNotNone(top)
        margin = re.search(r"h2\[id\]\{[^}]*scroll-margin-top:(\d+)px", css)
        self.assertIsNotNone(margin, "锚点没有 scroll-margin-top，会被顶栏盖住")
        self.assertGreaterEqual(int(margin.group(1)), int(top.group(1)),
                                "scroll-margin-top 小于顶栏高度，还是会被盖")

    def test_the_spy_does_not_rely_on_isintersecting_alone(self):
        """标题只有 24px 高，滚过顶部那条带子就不再相交——只看
        isIntersecting 的话，长区块的绝大部分时间侧栏没有高亮。"""
        script = panel_view._SCRIPT
        self.assertIn("getBoundingClientRect", script,
                      "spy 没有按几何位置重算，两个标题之间会没有高亮")
        self.assertNotIn("e.isIntersecting", script,
                         "还在拿 isIntersecting 当唯一判据")

    def test_wide_tables_scroll_inside_their_own_container(self):
        """页面**永远不能**整体横向滚动。七列的待办表在窄视口上放不下是必然的，
        让页面横滚会把侧栏和顶栏一起推走。

        量过：去掉 `.tablewrap` 的 overflow，485px 视口下 `scrollWidth`
        是 736；加上之后回到 485。所以这条不是洁癖，是真的。
        """
        html = render()
        for m in re.finditer(r"<table", html):
            before = html[max(0, m.start() - 220):m.start()]
            self.assertIn("tablewrap", before,
                          "有一张表没放进 .tablewrap，窄屏会把整页撑横滚")
        css = css_without_comments()
        self.assertIn("overflow-x:auto", css)

    def test_the_narrow_grid_is_not_min_content_bound(self):
        """`1fr` 等于 `minmax(auto,1fr)`，auto 的最小值是 min-content——
        里面任何一个宽东西都会把整个网格撑过视口。桌面那档写的是
        `minmax(0,1fr)`，窄屏这档漏了同一个保险。"""
        css = css_without_comments()
        # 侧栏收起、网格变单列的那一档（v6.1 起是 1100，黄金样张的断点）
        narrow = next(m.group(1) for m in re.finditer(r"@media \(max-width:\d+px\)\{(.*?)\n\}", css, re.S)
                      if ".side{position:static" in m.group(1))
        app = re.search(r"\.app\{grid-template-columns:([^}]+)\}", narrow)
        self.assertIsNotNone(app)
        self.assertIn("minmax(0,", app.group(1),
                      "窄屏 .app 的列没有 minmax(0,…)，会被 min-content 撑宽")

    def test_the_top_bar_adapts_to_phone_widths(self):
        """窄屏断点原来只收了侧栏和 KPI 网格，没管顶栏那一行：
        固定 220px 的搜索框 + 按钮 + 时间戳 + 退出，375px 排不下。"""
        css = css_without_comments()
        narrow = re.search(r"@media \(max-width:900px\)\{(.*?)\n\}",
                           css, re.S)
        self.assertIsNotNone(narrow)
        block = narrow.group(1)
        self.assertIn(".top", block, "窄屏断点里没管顶栏")
        self.assertIn(".work-find", block, "窄屏断点里没管搜索框")
        self.assertNotIn("width:220px", block,
                         "搜索框在窄屏还是固定宽度")


class TestTruncationAndFailureStates(unittest.TestCase):
    """截断和失败态的一致性。两条都是「一处说了、另一处没说」。"""

    def page(self, *, dropped: int = 0, balances=None, balance_error: str = ""):
        cfg = panel.PanelConfig.from_env({
            "PANEL_PASSWORD": "a-long-enough-password",
            "FEISHU_DOMAIN": "https://x.feishu.cn"})
        cfg.api_keys = {"tikhub": "k"}
        snap = summary.ProjectSnapshot(
            label="项目甲", app_token="bascnA", table_id="tbl1",
            table_url="https://x.feishu.cn/base/bascnA?table=tbl1")
        snap.todos_dropped = dropped
        ov = summary.Overview(projects=[snap])
        return panel_view.overview_page(
            overview=ov, error="", fetched_at=1756209600.0, config=cfg,
            balances=balances, balance_error=balance_error, runs=[])

    def test_the_lede_does_not_repeat_the_todo_count(self):
        """「要人管 N」只在深青主块上说一次（2026-12-13）：导语不再报这个数，也就谈不上在导语里少报。
        截断时主块带 `+`、下面一行写「另有 N 行未显示」——大面积事故时最显眼的那一格不少报。"""
        html = self.page(dropped=50)
        lede = re.search(r"<p class=lede>(.*?)</p>", html, re.S).group(1)
        self.assertNotIn("需要人看一眼", lede)
        self.assertNotIn("todoLede", html)
        self.assertIn("行已排队", lede)
        lead = re.search(r"<div class=lead>(.*?)</div></div>", html, re.S).group(1)
        self.assertIn("+", lead)
        self.assertIn("另有 50 行未显示", lead)
        self.assertIn("<h2 id=s-todo>要人管的行</h2>", html, "标题旁不再挂同一个数")

    def test_the_sidebar_count_carries_the_marker(self):
        html = self.page(dropped=50)
        nav = re.search(r"<nav>(.*?)</nav>", html, re.S).group(1)
        todo_link = re.search(r"data-sec='s-todo'.*?</a>", nav, re.S).group(0)
        self.assertIn("+", todo_link, "侧栏计数把截断值当成了精确值")

    def test_an_exact_count_has_no_marker(self):
        html = self.page(dropped=0)
        nav = re.search(r"<nav>(.*?)</nav>", html, re.S).group(1)
        todo_link = re.search(r"data-sec='s-todo'.*?</a>", nav, re.S).group(0)
        self.assertNotIn("+", todo_link)

    def test_a_balance_read_failure_still_gets_a_sidebar_entry(self):
        """整块读失败时 `_balance_section` 仍渲染 id=s-balance 的错误区块。
        侧栏没有对应入口的话，「余额出事了」恰好在它最该出现的时候消失。"""
        html = self.page(balances=[], balance_error="HTTP 401：Key 不对")
        self.assertIn("id=s-balance", html)
        self.assertIn("data-sec='s-balance'", html,
                      "余额区块渲染了，侧栏却没有入口")

    def test_no_balance_and_no_error_still_shows_the_due_line(self):
        """没接余额、也没有备用通道卡：这一节原来整节不出、侧栏也没入口，「下一轮预计花费」
        跟着没了（它 12-13 从第一屏挪进这一节）。2026-12-13 第二轮起只剩这一行也出标题、侧栏有入口，
        但不出空的余额卡。"""
        html = self.page(balances=[], balance_error="")
        self.assertIn("data-sec='s-balance'", html)
        section = html[html.index("<h2 id=s-balance>余额</h2>"):]
        section = section[:section.index("<h2", 4)]
        self.assertIn("下一轮预计花费 <b class=num id=dueCost>", section)
        self.assertNotIn("class=card", section)
        self.assertNotIn("class=empty", section)


def _raw_newline_in_js_string(js: str):
    """扫一遍 JS，找出**字符串字面量里的裸换行**。返回出错的行号。

    这个仓库的 JS 全是内联单文件、不用模板字符串，所以「字符串里出现换行」
    一定是 bug。写成扫描器而不是「每行数引号」：注释和中文标点里都可能出现
    引号，数引号会误报。
    """
    bad, i, n = [], 0, len(js)
    quote, line, opened_at = None, 1, 0
    while i < n:
        c = js[i]
        if c == "\n":
            line += 1
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == quote:
                quote = None
            elif c == "\n":
                bad.append(opened_at)
        elif c in "\"'":
            quote, opened_at = c, line
        elif c == "/" and i + 1 < n and js[i + 1] == "/":
            while i < n and js[i] != "\n":
                i += 1
            continue
        i += 1
    return bad


class TestScriptParses(unittest.TestCase):
    """内联 JS 的语法闸。

    ⚠️ 这一条是补的，因为**上一版真的坏过**：`_SCRIPT` 是普通三引号字符串，
    里面写的 `\n`（想给 JS 的换行转义）被 Python 直接吃成了真换行，
    于是 11 处 `confirm("…？\n\n…")` 变成跨行字符串，整段脚本
    `Uncaught SyntaxError` —— 面板上**所有**交互（勾选计数、项目列表、
    重新取数、筛选、加表）全部失效，而当时的测试一条都没红：
    它们全是拿正则解析 HTML，看不见 JS 语法错误。

    修法是把 `_SCRIPT` 改成 raw string。这条测试钉住它别再退回去。
    """

    def test_no_raw_newline_inside_a_js_string_literal(self):
        bad = _raw_newline_in_js_string(panel_view._SCRIPT)
        self.assertEqual(
            bad, [],
            "JS 字符串字面量里有裸换行（第 %s 行附近），整段脚本会解析失败。"
            "多半是 `_SCRIPT` 不是 raw string，Python 把 `\\n` 吃成了真换行。"
            % bad)

    def test_the_script_is_a_raw_string(self):
        """直接钉住写法本身——比只查结果更早暴露问题。"""
        import inspect
        source = inspect.getsource(panel_view)
        self.assertIn('_SCRIPT = r"""', source,
                      "_SCRIPT 必须是 raw string，否则 JS 里的 \\n 会被 Python 吃掉")

    def test_escapes_survive_into_the_javascript(self):
        """`\n` 要以**两个字符**（反斜杠 + n）的形式到达浏览器。"""
        self.assertIn("\\n", panel_view._SCRIPT,
                      "JS 里一个 \\n 转义都没有了？那多半是又被吃掉了")


class TestDarkMode(unittest.TestCase):
    def test_dark_is_a_token_flip_only(self):
        """负面清单 #17：深色模式下写第二套组件颜色。
        深色块只应该出现在 :root / [data-theme] / prefers-color-scheme 里。"""
        css = css_without_comments()
        dark = re.findall(r"\[data-theme=dark\]\{|prefers-color-scheme:dark", css)
        self.assertEqual(len(dark), 2, "深色模式应该只有手动和跟随系统两处")
        # 组件规则里不许再出现深色专属色值
        body = css.split("*{box-sizing", 1)[1]
        for token in ("#0F1318", "#1B222B", "#6AC1BD", "#48A8A3", "#163B39"):
            self.assertNotIn(token, body,
                             f"组件区出现了深色专属色值 {token}")

    def test_the_toggle_is_on_every_page(self):
        """深浅开关登录页和骨架页也要有，不能只有取到数的那一屏。有顶栏的页面放在
        顶栏工具区（templates/dashboard.html 的位置），登录页没顶栏，右下角悬浮。"""
        skeleton = panel_view.overview_page(
            overview=None, error="", fetched_at=0.0,
            config=panel.PanelConfig.from_env({
                "PANEL_PASSWORD": "a-long-enough-password"}))
        for html in (render(), panel_view.login_page("x"), skeleton):
            self.assertIn("id=themeBtn", html)
            self.assertIn("aria-label='切换深浅模式'", html)
            self.assertEqual(html.count("id=themeBtn"), 1)
        for html in (render(), skeleton):
            top = re.search(r"<div class=top>(.*?)</div>", html, re.S).group(1)
            self.assertIn("id=themeBtn", top, "有顶栏的页面，开关在顶栏里")

    def test_the_choice_is_restored_and_falls_back_to_the_system(self):
        """开关的两半，各钉一条：存过的选择要在下次打开时生效；没存过时
        第一下必须从「当前生效的」翻走——不看 prefers-color-scheme 的话，
        深色系统的用户第一下会被翻到深色，等于按了没反应。"""
        js = panel_view._SCRIPT
        self.assertIn("linkcheck.theme", js, "偏好没有存进 localStorage")
        self.assertIn("prefers-color-scheme", js,
                      "没存过偏好时不看系统状态，第一下会翻错方向")
        self.assertIn("dataset.theme", js,
                      "开关必须只翻 <html data-theme>，不许改组件样式")



class TestV61Grammar(unittest.TestCase):
    """v6.1 新加的几条：动效写法（闸 [MOTION]）、字号档位、粗细两端、界面轨标记。"""

    def setUp(self):
        self.css = css_without_comments()

    def test_motion_uses_role_curves_and_only_moves_transform_and_opacity(self):
        """CRAFT §一：CSS 默认 ease 不是选择；transition: all 不许；不动布局属性。
        判据与 check-design.py v4.1 的 [MOTION] 同。"""
        layout = re.compile(r"^(?:width|height|min-width|min-height|max-width|max-height|top|left|"
                            r"right|bottom|inset(?:-[a-z-]+)?|margin(?:-[a-z-]+)?|padding(?:-[a-z-]+)?)$")
        decls = re.findall(r"(?<![-\w])(transition|animation)(-property|-timing-function)?\s*:\s*([^;{}]+)",
                           self.css)
        self.assertTrue(decls)
        for prop, sub, value in decls:
            self.assertNotRegex(value, r"(?<![-\w])ease(?![-\w])", f"{prop}{sub}: {value} 用了默认 ease")
            if prop == "transition" and sub in ("", "-property"):
                for seg in value.split(","):
                    first = seg.strip().split()[0]
                    self.assertNotEqual(first, "all", "transition: all")
                    self.assertNotRegex(first, layout, f"transition 动了布局属性 {first}")
        for name, body in re.findall(r"@keyframes\s+([\w-]+)\s*\{((?:[^{}]*\{[^{}]*\})*)[^{}]*\}", self.css):
            self.assertNotRegex(body, r"(?<![-\w])(width|height|top|left|right|bottom|margin|padding|inset)\s*:",
                                f"@keyframes {name} 动了布局属性")

    def test_type_sizes_stay_on_the_scale(self):
        """后台档：12 / 14 / 16 / 24 / 32 / 40 / 48（DESIGN.md §三、tokens/ui.css）。
        v5 留下的 11 / 13 / 15 / 17 / 30px 一个都不该再出现。"""
        sizes = {int(v) for v in re.findall(r"font-size:\s*(\d+)px", self.css)}
        sizes |= {int(v) for v in re.findall(r"--(?:d1|d2|d3|lede|body|sm|mi|n1|n2):(\d+)px", self.css)}
        self.assertLessEqual(sizes, {12, 14, 16, 24, 32, 40, 48}, f"档位外的字号：{sorted(sizes)}")

    def test_weights_use_the_two_ends(self):
        """粗细只用两端：显示字 900 / 800，标签 600–700，正文 400。500 对 600 这种看不出差别的组合不出现。"""
        weights = set(re.findall(r"font-weight:\s*(\d+)", self.css))
        weights |= set(re.findall(r"font:\s*(\d00)\s", self.css))
        self.assertLessEqual(weights, {"400", "600", "700", "800", "900"}, f"粗细：{sorted(weights)}")

    def test_buttons_press_with_scale_and_a_darker_fill_together(self):
        """D-233：按下是「看得见的按压反馈」，不再是物理下沉 1px。

        主动作（.primary）按下时底色换成 --primary-dark、同时短促缩到 scale(.97)——transform
        不动布局，松开复原；次操作只换底色、不缩放。两种都不带阴影、内阴影和上下位移。"""
        css = self.css
        self.assertNotIn("translateY(1px)", css, "按钮还在往下沉 1px（位移不是平面反馈）")
        primary = re.search(r"(?m)^button\.primary:active:not\(:disabled\)\{([^}]+)\}", css)
        self.assertIsNotNone(primary, "主动作没有按压态")
        body = primary.group(1)
        self.assertIn("transform:scale(.97)", body, "主动作按下没有短促缩放")
        self.assertIn("background:var(--primary-dark)", body, "主动作按下没有换更深的底色")
        self.assertNotIn("box-shadow", body, "按压态还有阴影")
        plain = re.search(r"(?m)^button:active:not\(:disabled\)\{([^}]+)\}", css)
        self.assertIsNotNone(plain, "次操作没有按压态")
        self.assertIn("background:", plain.group(1), "次操作按下不换底色，等于没反馈")
        self.assertNotIn("transform", plain.group(1), "次操作按下不该缩放——只有主动作缩")
        for name in ("danger",):
            rule = re.search(rf"(?m)^button\.{name}:active:not\(:disabled\)\{{([^}}]+)\}}", css)
            self.assertIsNotNone(rule, f"button.{name} 没有按压态")
            self.assertNotIn("box-shadow", rule.group(1))
        # 减少动效时按压缩放要去掉（去位移、缩放、弹性）
        reduce = re.search(r"@media \(prefers-reduced-motion:reduce\)\{(.*?)\n\}", css, re.S)
        self.assertIsNotNone(reduce)
        self.assertIn("button:active:not(:disabled){transform:none}", reduce.group(1))

    def test_buttons_have_no_face_or_press_tokens_left(self):
        """D-229 的拟物键面 Token 整套退场：规则里不许再引用它们（不留半截退路）。"""
        for token in ("--btn-face-primary", "--btn-face-primary-hover", "--btn-face-primary-press",
                      "--btn-face-sec", "--btn-face-sec-hover", "--btn-face-sec-press", "--btn-face-ter",
                      "--shadow-btn-primary", "--shadow-btn-primary-hover", "--shadow-btn-press",
                      "--shadow-btn-sec", "--shadow-btn-sec-hover", "--shadow-btn-sec-press",
                      "--shadow-well", "--shadow-card", "--shadow-card-hover", "--shadow-float"):
            self.assertNotIn(token, self.css, f"拟物 Token {token} 还在样式里")

    def test_filled_buttons_never_hard_code_white_text(self):
        """[ONFILL]：主色 / 危险色填充上的字走 --on-primary / --on-danger——深色模式下亮青上
        白字只有 2.11:1。"""
        for _sel, decls in re.findall(r"([^{}]+)\{([^{}]*)\}", self.css):
            if re.search(r"background(?:-color)?:var\(--(?:primary|danger)\)", decls):
                self.assertNotRegex(decls, r"(?<![-\w])color:\s*(?:#fff(?:fff)?|white)\b")

    def test_the_page_declares_the_ui_track(self):
        """<html data-bw-track="ui">：设计系统 audit.py 据此按界面轨量（不查章节换底）。"""
        for html in (render(), panel_view.login_page("")):
            self.assertIn("<html lang=zh-CN data-bw-track=ui>", html)

    def test_the_sidebar_uses_the_horizontal_logo_originals(self):
        """侧栏是浅底默认：teal-on-light；深色模式换 teal-on-dark（只差词标那一笔的颜色），
        由 token 切换显示，不写第二套组件样式。"""
        html = render()
        side = re.search(r"<aside class=side>(.*?)</aside>", html, re.S).group(1)
        self.assertIn(panel_view._LOGO, side)
        self.assertIn('class="logo-l"', panel_view._LOGO)
        self.assertIn('class="logo-d"', panel_view._LOGO)
        self.assertIn(".logo-l{display:var(--logo-l)}", self.css)



class TestEmbeddedFonts(unittest.TestCase):
    """面板自带的两份字体（xhsearch/fonts/，见 panel_fonts 与那个目录的 README）。"""

    def _display_texts(self):
        """页面上用显示字体（--f-dsp）排的字：页面标题、章节标题、登录页那一句、
        大数字后面的单位。和 _STYLE 里用 var(--f-dsp) 的那几条规则一一对应。"""
        cfg = panel.PanelConfig.from_env({"PANEL_PASSWORD": "a-long-enough-password"})
        skeleton = panel_view.overview_page(overview=None, error="", fetched_at=0.0, config=cfg)
        points = panel_view._balance_section(
            [balance.Balance(channel="socialdatax", label="SocialDataX", amount=8520,
                             unit="POINT", yuan=85.2)], "", None, cfg, [])
        pages = [render(), skeleton, panel_view.login_page(""), points]
        texts = []
        for html in pages:
            if "<div class=login>" not in html:
                texts += re.findall(r"<h1>([^<]+)</h1>", html)
            texts += [t.strip() for t in re.findall(r"<h2 id=s-[\w-]+>([^<]+)", html)]
            texts += [re.sub(r"<[^>]+>", "", t) for t in re.findall(r"<p class=say>(.*?)</p>", html)]
            texts += [t.strip() for t in re.findall(
                r"class='(?:n|big) num'>[^<]*<small>([^<]+)</small>", html)]
        return texts

    def _dsp_title_pages(self):
        """D-233 起大标题也用显示字体排的那几页：{页名: (h1 开标签上的属性, h1 的字, 整页 HTML)}。"""
        from xhsearch import board as board_mod, ops_view, people as people_mod
        pages = {
            "strategy": panel_view.strategy_page(board=None, error="", fetched_at=0.0),
            "data": panel_view.data_page(query=board_mod.Query(), problems=[], found=None,
                                         error="", fetched_at=0.0),
            "people": panel_view.people_page(query=people_mod.Query(), problems=[], found=None,
                                             error="", fetched_at=0.0),
            "ops": ops_view.page(notes=None, manual=None, labels=[], closed=(), now_ms=0, desk=None),
        }
        out = {}
        for name, html in pages.items():
            m = re.search(r"<h1([^>]*)>([^<]+)</h1>", html)
            out[name] = (m.group(1) if m else "", m.group(2) if m else "", html)
        return out

    def test_the_login_title_is_not_a_display_text(self):
        """登录页的大标题是工作台首页的标题（PANEL_PORTAL_TITLE，变量里的字，子集收不全），
        用系统黑体排（.login h1），所以上面那条不收它；这条钉住它确实不走显示字体。"""
        css = css_without_comments()
        rule = re.search(r"\.login h1\{([^}]+)\}", css)
        self.assertIsNotNone(rule)
        self.assertIn("font-family:var(--f-sans)", rule.group(1))

    def test_every_display_glyph_is_in_the_subset(self):
        """BW Display 只收了标题里用到的字。改了标题文案、字不在子集里，那几个字会
        退回系统字、粗细对不上——这时跑 tools/build_panel_fonts.py 重出子集。"""
        from xhsearch import panel_fonts
        covered = set(panel_fonts.covered_chars())
        self.assertTrue(covered, "xhsearch/fonts/display.chars.txt 读不到")
        texts = self._display_texts()
        self.assertIn(panel_view.LOGIN_SAY, texts)
        self.assertIn("积分", texts)
        texts += [t for _attrs, t, _html in self._dsp_title_pages().values()]
        missing = {c for t in texts for c in t if not c.isspace()} - covered
        self.assertEqual(missing, set(), "这些字不在 BW Display 子集里，"
                         "把它们写进 panel_fonts.DISPLAY_TEXT 再跑 tools/build_panel_fonts.py")
        self.assertLessEqual(set(panel_fonts.DISPLAY_TEXT) - {" "}, covered)

    def test_the_subset_is_exactly_what_the_source_asks_for(self):
        """子集要能按源码复现：display.chars.txt 不多也不少，正好是 build_panel_fonts.py
        要的那些字（DISPLAY_TEXT + ALWAYS + LEGACY_EXTRA）。多出来的字下次重出就会悄悄掉回系统字。"""
        from xhsearch import panel_fonts
        wanted = set(panel_fonts.DISPLAY_TEXT + panel_fonts.ALWAYS + panel_fonts.LEGACY_EXTRA)
        self.assertEqual(set(panel_fonts.covered_chars()), wanted)
        from pathlib import Path
        build = (Path(__file__).resolve().parent.parent / "tools" / "build_panel_fonts.py").read_text(
            encoding="utf-8")
        self.assertIn("panel_fonts.DISPLAY_TEXT + panel_fonts.ALWAYS + panel_fonts.LEGACY_EXTRA", build)

    def test_only_covered_page_titles_use_the_display_font(self):
        """D-233：只有字已补进子集的那几页大标题才收回系统字体覆盖。

        样式里 `.bd-page h1:not(.dsp)` / `.strat-page h1:not(.dsp)` 走系统黑体，
        挂了 .dsp 的 h1 走 BW Display；运营面板靠 `.ops-app` 外壳走显示字体（不改那一页的字节）；
        流量看板的「流量看板」不在子集里，那一页不挂，否则三个字会退回系统字、一个标题两种粗细。"""
        from xhsearch import board as board_mod, panel_fonts
        css = css_without_comments()
        self.assertIn(".strat-page h1:not(.dsp),.strat-page .content>h2{font-family:var(--f-sans)}", css)
        self.assertIn(".bd-page h1:not(.dsp),.bd-page .content>h2{font-family:var(--f-sans)}", css)
        self.assertIn(".ops-app .bd-page h1{font-family:var(--f-dsp)}", css)
        covered = set(panel_fonts.covered_chars())
        for name, (attrs, text, html) in self._dsp_title_pages().items():
            self.assertTrue(text, f"{name} 页没有 h1")
            self.assertLessEqual({c for c in text if not c.isspace()}, covered,
                                 f"{name} 页大标题有字不在子集里")
            if name == "ops":
                # 运营面板靠外壳那一条，不在 h1 上挂类（那一页的字节由上传那条线管）
                self.assertNotIn("class=dsp", attrs)
                self.assertIn("class='app ops-app'", html, "运营面板的外壳类没了")
            else:
                self.assertIn("class=dsp", attrs, f"{name} 页的大标题没挂 .dsp")
        board = panel_view.board_page(query=board_mod.BoardQuery(), problems=[], board=None,
                                      error="", fetched_at=0.0)
        m = re.search(r"<h1([^>]*)>([^<]+)</h1>", board)
        self.assertIsNotNone(m)
        self.assertNotIn("class=dsp", m.group(1), "流量看板的大标题不该走显示字体")
        self.assertFalse({c for c in m.group(2) if not c.isspace()} <= covered,
                         "流量看板的字已经补进子集了——那就把 .dsp 挂上，别让这条测试挡着")

    def test_script_built_kpi_units_use_the_system_font(self):
        """策略页四张 KPI 卡是 _TIP_SCRIPT 的 kpiCard 拼的，单位（「 / 30 篇新帖」「 项待补」）是动态拼接的，
        上面那条只扫服务端出的 <small> 看不到；它们不进子集，走系统黑体，免得一个单位里两种字形。"""
        css = css_without_comments()
        rule = ".strat-kpi .n small{font-family:var(--f-sans)}"
        self.assertIn(rule, css)
        self.assertLess(css.index(".kpi .n small{"), css.index(rule), "两条一样具体，后写的才赢")
        self.assertIn('bwMake("div", "kpi strat-kpi stagger-group")', panel_view._TIP_SCRIPT)
        self.assertIn('bwMake("small", "", unit)', panel_view._TIP_SCRIPT)

    def test_display_font_rules_match_the_text_the_test_collects(self):
        """上一条只查它认得的那几种元素；样式里新加一条用显示字体的规则而没在这里登记，
        它就漏查了。所以把「哪些规则用 --f-dsp」也钉住。"""
        css = css_without_comments()
        users = {sel.strip() for sel, decls in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
                 if "var(--f-dsp)" in decls}
        self.assertEqual(users, {"h1", ".content>h2", ".kpi .n small", ".login .field .say",
                                 ".card .big small", ".ops-app .bd-page h1"})

    def test_the_fonts_ship_with_their_licence(self):
        from xhsearch import panel_fonts
        licence = (panel_fonts.FONT_DIR / "OFL.txt").read_text(encoding="utf-8")
        self.assertIn("SIL Open Font License, Version 1.1", licence)
        self.assertIn("The Archivo Project Authors", licence)
        self.assertIn("Adobe", licence)
        for name in ("display", "archivo"):
            data = (panel_fonts.FONT_DIR / f"{name}.woff2").read_bytes()
            self.assertEqual(data[:4], b"wOF2")
            self.assertLess(len(data), 64 * 1024, f"{name}.woff2 超过 64KB，子集多半没裁")


if __name__ == "__main__":
    unittest.main()
