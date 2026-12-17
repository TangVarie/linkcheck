"""D-234 ROC1.0 审查修复：面板 UI 的几处小问题（减少动效、驾驶舱兜底、确认气泡焦点、监控骨架页、
折叠包装、侧栏图标、清零页签、详情抽屉）。

Python 部分只查样式 / 脚本里那几句在不在、服务端出的标记；行为断言跑在真实 Chromium（Playwright）里，
没装 playwright / chromium 的环境自动跳过浏览器部分（CI 的纯标准库任务）。
"""
from __future__ import annotations

import re
import time
import unittest
from urllib.parse import urlsplit

from xhsearch import ops_view, panel, panel_view, summary

from tests.test_d231_workbench_efficiency import _config

try:
    from playwright.sync_api import sync_playwright
    HAVE_PLAYWRIGHT = True
except Exception:  # noqa: BLE001
    HAVE_PLAYWRIGHT = False


def _func(js: str, name: str) -> str:
    """脚本里一个两格缩进的顶层函数（`  function name(` 到下一个 `\\n  function `）。"""
    start = js.index(f"  function {name}(")
    end = js.find("\n  function ", start + 1)
    return js[start:end if end >= 0 else len(js)]


def _reduce_block_d229() -> str:
    """D-229 那一块减少动效（带 .fold-anim 的那个 @media）。"""
    css = panel_view._STYLE
    at = css.index(".fold-anim,.fold-inner{transition:none!important")
    start = css.rindex("@media (prefers-reduced-motion:reduce){", 0, at)
    return css[start:css.index("\n}\n", at)]


def _monitor_rows():
    """一个项目三行待办，给详情抽屉用。"""
    now = time.time()
    rows = [summary.TodoRow(
        record_id=f"r{i}", project="项目甲", app_token="demo", table_id="tbl0",
        record_url="https://example.invalid/", link_cell="", persona=f"S-{i:02}",
        label=f"第 {i} 篇", reasons=["有负面"], checked_at_ms=int(now * 1000) - 600000,
        comment_count=9, diagnosis="评论里有负面") for i in range(3)]
    return [summary.ProjectSnapshot(label="项目甲", app_token="demo", table_id="tbl0",
                                    total_rows=len(rows), todos=rows)]


def _monitor_page(projects):
    overview = summary.Overview(projects=projects)
    payload = dict(
        todos=[panel._todo_json(t) for t in overview.todos()],
        archived_todos=[panel._todo_json(t) for t in overview.archived_todos()],
        work_stats=[], reports=[], resolved=[], todos_hidden=0,
        projects=[dict(table_id=p.table_id, label=p.label, total_rows=p.total_rows) for p in projects])
    html = panel_view.overview_page(overview=overview, error="", fetched_at=time.time(),
                                    config=_config(), csrf="demo", resolvable=True,
                                    balances=[], runs=[])
    return html, payload


def _strategy_page(hand_body: str = "") -> str:
    """test_strategy_workbench 的合成策略页；hand_body 塞进「交给执行的」折叠里（summary 后面）。"""
    from tests.test_strategy_workbench import synthetic_page
    html = synthetic_page()
    if hand_body:
        tail = "</span></summary></details>"
        assert html.count(tail) == 1
        html = html.replace(tail, "</span></summary>" + hand_body + "</details>")
    return html


class TestStaticGuards(unittest.TestCase):
    def test_reduced_motion_ok_toast_still_fades_out(self):
        block = _reduce_block_d229()
        rule = (".top-status[data-state=ok]:not(:empty){animation-name:fade-in,fade-out!important;"
                "animation-duration:1ms,150ms!important}")
        self.assertIn(rule, block, "减少动效时「已更新」要能自己退场")
        self.assertLess(block.index("animation-name:fade-in!important"), block.index(rule))

    def test_strategy_originals_hidden_only_after_cockpit_is_built(self):
        body = _func(panel_view._TIP_SCRIPT, "bwEnhanceStrategyPanels")
        hide = ('    decide.hidden = true;\n'
                '    for (var hi = 0; hi < answers.length; hi++) answers[hi].hidden = true;\n'
                '    for (var hi2 = 0; hi2 < ebs.length; hi2++) ebs[hi2].hidden = true;\n'
                '    header.setAttribute("data-craft", "1");\n')
        self.assertEqual(body.count("decide.hidden = true"), 1)
        self.assertIn(hide, body, "三处藏原文紧挨着 data-craft，在驾驶舱全建好之后")
        self.assertGreater(body.index("decide.hidden = true"), body.index("updateSpy();\n    }"))

    def test_boot_craft_failures_leave_a_trace(self):
        boot = _func(panel_view._TIP_SCRIPT, "bwBootCraft")
        for name in ("bwEnhanceStrategyPanels", "bwEnhanceStrategyMatrix", "bwEnhanceOps",
                     "bwEnhanceOpsSchedule", "bwInitFolds", "bwApplyEntrance",
                     "bwInitViewTransitions", "bwInitTuner", "bwSyncAnchorOffsets"):
            self.assertIn(f'try {{ {name}(); }} catch (e) {{ bwCraftFailed("{name}", e); }}', boot)
        failed = _func(panel_view._TIP_SCRIPT, "bwCraftFailed")
        self.assertIn('console.warn("[craft]", name, e)', failed)
        self.assertIn('setAttribute("data-craft-error", "1")', failed)

    def test_danger_popconfirm_focuses_cancel(self):
        pop = _func(panel_view._TIP_SCRIPT, "bwPop")
        self.assertIn("bwSafeFocus(opts.danger ? cancel : ok);", pop)
        self.assertNotIn("bwSafeFocus(ok);", pop)

    def test_monitor_skeleton_reloads_while_reading(self):
        page = panel_view.overview_page(overview=None, error="", fetched_at=0.0, config=_config())
        self.assertIn(f"setTimeout(function(){{location.reload()}},{panel_view.FIRST_READ_RELOAD_MS})", page)
        self.assertIn("aria-busy=true", page)
        self.assertIn("class='sk tall'", page)

    def test_monitor_first_read_failure_is_not_a_busy_skeleton(self):
        page = panel_view.overview_page(overview=None, error="FeishuError: 权限被收回",
                                        fetched_at=0.0, config=_config())
        self.assertNotIn("setTimeout(function(){location.reload()}", page, "重开拿到的还是同一个错，不重开")
        self.assertNotIn("aria-busy", page)
        self.assertNotIn("class='sk tall'", page)
        self.assertIn(panel_view.FIRST_READ_FAILED, page)
        self.assertIn("刷新再试", page)
        self.assertIn("title='FeishuError: 权限被收回'", page)
        self.assertNotIn(">FeishuError", page, "错误原话只在悬停提示里")
        self.assertIn("<h1>监控面板</h1>", page)

    def test_folds_with_child_selectors_are_not_wrapped(self):
        folds = _func(panel_view._TIP_SCRIPT, "bwInitFolds")
        self.assertIn("strat-(hand|detail)|owner-set|pc-same", folds)
        css = panel_view._STYLE
        self.assertIn("details[open]>:not(summary):not(.fold-anim){animation:detail-in", css)
        self.assertNotIn("details[open]>:not(summary){", css)

    def test_script_drawn_icons_have_a_stroke_rule(self):
        self.assertIn(".icon[stroke]{stroke:currentColor}", panel_view._STYLE)
        for name, js in (("tip", panel_view._TIP_SCRIPT), ("ops", ops_view._OPS_SCRIPT)):
            svgs = re.findall(r"<svg class=\"icon\"[^>]*>", js)
            self.assertTrue(svgs, name)
            for svg in svgs:
                self.assertIn('stroke="currentColor"', svg, f"{name}: 描线图标靠 stroke 属性 + .icon[stroke] 上色")
        # 服务端的双色图标不带 stroke 属性，那条规则碰不到它们
        for icon in ("alert-circle", "check-circle", "sync", "list-todo"):
            svg = panel_view._icon(icon)
            self.assertNotRegex(svg.split(">", 1)[0], r"\sstroke=", icon)

    def test_lone_all_projects_tab_is_hidden(self):
        self.assertIn("#todos .tabs>.tab[data-tab='__all__']:only-child{display:none}", panel_view._STYLE)

    def test_tooltip_points_its_trigger_at_bwtip(self):
        js = panel_view._TIP_SCRIPT
        self.assertIn('el.setAttribute("aria-describedby", ids ? ids + " bwTip" : "bwTip")', _func(js, "describe"))
        undescribe = _func(js, "undescribe")
        self.assertIn('return id !== "bwTip"', undescribe, "只拿掉 bwTip，原有的描述留着")
        self.assertIn('el.removeAttribute("aria-describedby")', undescribe)
        self.assertIn("describe(el);", _func(js, "show"))
        self.assertIn("undescribe(el);", _func(js, "restoreTitle"), "hideNow / 换目标都经过 restoreTitle")

    def test_detail_button_controls_the_drawer(self):
        todo = _monitor_rows()[0].todos[0]
        row = panel_view._todo_row(todo, 8, False, main=True, resolvable=True)
        self.assertIn("<button type=button class='link detail' aria-controls=rowDrawer aria-expanded=false ",
                      row)
        self.assertIn('class="link detail" aria-controls="rowDrawer" aria-expanded="false"',
                      panel_view._SCRIPT, "后台同步新建的行（rowHtml）和服务端一样")
        self.assertIn("<aside class=drawer id=rowDrawer hidden aria-label=帖子详情>", panel_view._DRAWER,
                      "抽屉保持非模态 aside")


@unittest.skipUnless(HAVE_PLAYWRIGHT, "没装 playwright，跳过浏览器断言")
class _BrowserBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._pw = sync_playwright().start()
        try:
            cls.browser = cls._pw.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            cls._pw.stop()
            raise unittest.SkipTest(f"chromium 起不来：{exc}")

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()

    def _open(self, html: str, *, path: str = "/x", payload=None, reduced: bool = False,
              init_script: str = "", width: int = 1366, height: int = 768):
        page = self.browser.new_page(viewport={"width": width, "height": height},
                                     reduced_motion="reduce" if reduced else "no-preference")
        self.addCleanup(page.close)
        page.set_default_timeout(4000)
        errors, console = [], []

        def route(r):
            u = urlsplit(r.request.url)
            if u.hostname != "demo.invalid":
                return r.abort()
            if r.request.method != "GET":
                errors.append("write " + u.path)
                return r.abort()
            if u.path == path:
                return r.fulfill(content_type="text/html; charset=utf-8", body=html)
            return r.fulfill(json=payload if (payload is not None and u.path == "/api/overview") else {})

        page.route("**/*", route)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: console.append(m.text))
        if init_script:
            page.add_init_script(init_script)
        page.goto("http://demo.invalid" + path, wait_until="load")
        page.wait_for_timeout(200)
        return page, errors, console


class TestToastBrowser(_BrowserBase):
    def _toast(self, page, state):
        page.evaluate("""(state) => {
            const el = document.getElementById('refreshStatus');
            el.removeAttribute('data-state'); el.textContent = '';
            void el.offsetWidth;
            el.textContent = state === 'ok' ? '已更新' : '刷新没成';
            el.dataset.state = state;
        }""", state)

    def test_ok_toast_leaves_under_reduced_motion_but_errors_stay(self):
        html, payload = _monitor_page(_monitor_rows())
        self.assertIn("id=refreshStatus", html)
        for reduced in (False, True):
            with self.subTest(reduced=reduced):
                page, _, _ = self._open(html, path="/monitor", payload=payload, reduced=reduced)
                self._toast(page, "ok")
                page.wait_for_timeout(3600)
                st = page.evaluate("getComputedStyle(document.getElementById('refreshStatus')).visibility")
                self.assertEqual(st, "hidden", "「已更新」3 秒后退场，退场后不挡点击")
                self._toast(page, "error")
                page.wait_for_timeout(3600)
                info = page.evaluate("""() => { const s = getComputedStyle(document.getElementById('refreshStatus'));
                    return {v: s.visibility, o: s.opacity}; }""")
                self.assertEqual(info, {"v": "visible", "o": "1"}, "失败照旧留着")


class TestStrategyBrowser(_BrowserBase):
    def test_cockpit_failure_keeps_the_original_decide_line(self):
        # 驾驶舱建到最后一步（侧栏滚动高亮要 requestAnimationFrame）时抛错：原来的决策句不能已经藏掉。
        boom = "window.requestAnimationFrame = function(){ throw new Error('craft-test'); };"
        page, _, console = self._open(_strategy_page(), path="/strategy", init_script=boom)
        self.assertEqual(page.locator(".strat-kpi").count(), 1, "驾驶舱前面几步确实建了")
        self.assertTrue(page.locator("p.strat-decide").is_visible(), "原文还在")
        self.assertNotEqual(page.locator(".content header.ph").get_attribute("data-craft"), "1")
        self.assertEqual(page.locator("body").get_attribute("data-craft-error"), "1")
        self.assertTrue(any("[craft]" in m and "bwEnhanceStrategyPanels" in m for m in console), console)

    def test_cockpit_success_hides_the_originals(self):
        page, errors, _ = self._open(_strategy_page(), path="/strategy")
        self.assertEqual(errors, [])
        self.assertEqual(page.locator(".content header.ph").get_attribute("data-craft"), "1")
        self.assertFalse(page.locator("p.strat-decide").is_visible())
        self.assertIsNone(page.locator("body").get_attribute("data-craft-error"))

    def test_hand_fold_headings_look_the_same_with_and_without_reduced_motion(self):
        html = _strategy_page("<p class=lede>导语</p><h2 id=s-pin>爆了没置顶</h2><p>一段</p>"
                              "<h2 id=s-two>第二节</h2>")
        seen = {}
        for reduced in (False, True):
            page, errors, _ = self._open(html, path="/strategy", reduced=reduced)
            page.locator("button[data-view='full']").click()      # 默认矩阵视图不摆这个折叠
            page.locator("#s-hand > summary").click()
            page.wait_for_timeout(500)
            self.assertTrue(page.evaluate("document.getElementById('s-hand').open"))
            seen[reduced] = page.evaluate("""() => {
                const pick = id => { const s = getComputedStyle(document.getElementById(id));
                    return [s.fontSize, s.fontWeight, s.marginTop]; };
                return {pin: pick('s-pin'), two: pick('s-two'),
                        parent: document.getElementById('s-pin').parentElement.id};
            }""")
            self.assertEqual(errors, [])
        self.assertEqual(seen[False], seen[True])
        self.assertEqual(seen[False]["parent"], "s-hand", "不包 .fold-anim，子选择器照样命中")
        self.assertEqual(seen[False]["pin"][1], "900")
        self.assertEqual(seen[False]["two"][2], "48px")

    def test_side_nav_icons_are_drawn(self):
        page, errors, _ = self._open(_strategy_page(), path="/strategy")
        strokes = page.evaluate("""() => Array.from(document.querySelectorAll('#stratSideMount svg.icon'))
            .map(s => getComputedStyle(s).stroke)""")
        self.assertTrue(strokes)
        for stroke in strokes:
            self.assertNotEqual(stroke, "none")
        self.assertEqual(errors, [])


class TestAskBrowser(_BrowserBase):
    def test_danger_popconfirm_focuses_cancel_plain_one_focuses_ok(self):
        html = panel_view._shell("x", "<main><button type=button id=t>删</button></main>",
                                 theme_in_body=False, script="")
        page, errors, _ = self._open(html)
        for danger, want in ((True, "取消"), (False, "继续")):
            got = page.evaluate("""(danger) => {
                const t = document.getElementById('t');
                window.bwAsk(t, {text: '删掉这一行？', danger: danger, pop: true}, function(){}, function(){});
                const a = document.activeElement;
                const text = a ? a.textContent : '';
                document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}));
                return text;
            }""", danger)
            self.assertEqual(got, want)
        self.assertEqual(errors, [])


class TestTooltipBrowser(_BrowserBase):
    def test_title_lifted_into_tip_stays_announced(self):
        html, payload = _monitor_page(_monitor_rows())
        page, errors, _ = self._open(html, path="/monitor", payload=payload)
        page.evaluate("""() => {
            const mk = (id, title) => { const b = document.createElement('button');
                b.type = 'button'; b.id = id; b.title = title; b.textContent = id; return b; };
            const a = mk('tipA', '原话甲'), b = mk('tipB', '原话乙');
            b.setAttribute('aria-describedby', 'ownHelp');
            document.body.prepend(a, b); }""")
        attr = lambda sel, name: page.get_attribute(sel, name)
        page.focus("#tipA")
        self.assertIsNone(attr("#tipA", "title"), "显示时 title 摘掉，免得和原生提示叠着")
        self.assertEqual(attr("#tipA", "aria-describedby"), "bwTip")
        self.assertEqual(page.text_content("#bwTip"), "原话甲")
        # 换一个目标：上一个复原，新的追加在原有描述后面
        page.focus("#tipB")
        self.assertEqual(attr("#tipA", "title"), "原话甲")
        self.assertIsNone(attr("#tipA", "aria-describedby"))
        self.assertEqual(attr("#tipB", "aria-describedby"), "ownHelp bwTip")
        page.keyboard.press("Escape")
        self.assertEqual(attr("#tipB", "aria-describedby"), "ownHelp")
        self.assertEqual(attr("#tipB", "title"), "原话乙")
        self.assertEqual(errors, [])


class TestMonitorBrowser(_BrowserBase):
    def test_all_clear_has_no_lone_all_projects_tab(self):
        html, payload = _monitor_page([summary.ProjectSnapshot(
            label="项目甲", app_token="demo", table_id="tbl0", total_rows=0, todos=[])])
        self.assertIn("id=todoEmpty", html)
        page, errors, _ = self._open(html, path="/monitor", payload=payload)
        tab = page.locator("#todos .tab[data-tab='__all__']")
        self.assertEqual(tab.count(), 1, "老页面补页签那段照旧在")
        self.assertFalse(tab.is_visible())
        # 轮询长出项目页签以后，它就不是唯一一个了
        page.evaluate("""() => { const b = document.createElement('button');
            b.type = 'button'; b.className = 'tab'; b.textContent = '项目乙';
            document.querySelector('#todos .tabs').appendChild(b); }""")
        self.assertTrue(tab.is_visible())
        self.assertEqual(errors, [])

    def test_drawer_trigger_state_and_keyboard_focus(self):
        html, payload = _monitor_page(_monitor_rows())
        page, errors, _ = self._open(html, path="/monitor", payload=payload)
        btns = page.locator("#todos tr[data-rec] button.detail")
        first, second = btns.nth(0), btns.nth(1)
        self.assertEqual(first.get_attribute("aria-controls"), "rowDrawer")
        self.assertEqual(first.get_attribute("aria-expanded"), "false")
        # 键盘：焦点进抽屉（「关闭」），Esc 回到按钮
        first.focus()
        page.keyboard.press("Enter")
        self.assertFalse(page.locator("#rowDrawer").is_hidden())
        self.assertEqual(page.evaluate("document.activeElement.id"), "drawerClose")
        self.assertEqual(first.get_attribute("aria-expanded"), "true")
        page.keyboard.press("Escape")
        self.assertTrue(page.locator("#rowDrawer").is_hidden())
        self.assertEqual(first.get_attribute("aria-expanded"), "false")
        self.assertEqual(page.evaluate("document.activeElement.textContent"), "详情")
        # 鼠标：焦点不被抢进抽屉；换一行时上一行复位
        first.click()
        self.assertNotEqual(page.evaluate("document.activeElement.id"), "drawerClose")
        second.click()
        self.assertEqual(first.get_attribute("aria-expanded"), "false")
        self.assertEqual(second.get_attribute("aria-expanded"), "true")
        page.locator("#drawerClose").click()
        self.assertEqual(second.get_attribute("aria-expanded"), "false")
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
