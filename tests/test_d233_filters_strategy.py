"""D-233 U4（/data、/people 长选项工具与条件计数、双提交）与 U7（/strategy 矩阵）专项单测。

Python 部分只查服务端渲染与脚本守卫；行为断言跑在真实 Chromium（Playwright）里，
没装 playwright / chromium 的环境自动跳过浏览器部分（CI 的纯标准库任务）。
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import os
import unittest
from urllib.parse import urlsplit

from xhsearch import board, panel_view, people
from xhsearch.config import Settings

from tests import test_board as tb

try:
    from playwright.sync_api import sync_playwright
    HAVE_PLAYWRIGHT = True
except Exception:  # noqa: BLE001
    HAVE_PLAYWRIGHT = False


PICK_NAMES = {"t": "项目", "st": "状态", "dir": "方向", "tag": "流量状态", "g": "分组"}


def _projects(n: int):
    """n 个项目，每个项目一篇帖子；标签 DEMO0…，表 tbl0…。"""
    return tb.overview(*[
        tb.project([tb.row(f"r{i}", i, persona=f"S-{i}", publish=tb.bj(12, 1))],
                   label=f"DEMO{i}", table_id=f"tbl{i}")
        for i in range(n)])


def data_html(n: int = 20, params=None, via: str = "") -> str:
    query, problems = board.parse_query(params or {})
    found = board.search(_projects(n), Settings(), query, now_ms=tb.NOW_MS)
    return panel_view.data_page(query=query, problems=problems, found=found, error="",
                                fetched_at=tb.NOW_MS / 1000, via=via)


def people_html(n: int = 20, params=None) -> str:
    query, problems = people.parse_query(params or {})
    found = people.search(_projects(n), Settings(), query, now_ms=tb.NOW_MS)
    return panel_view.people_page(query=query, problems=problems, found=found, error="",
                                  fetched_at=tb.NOW_MS / 1000, now_ms=tb.NOW_MS)


class TestScriptGuards(unittest.TestCase):
    """U4/U7 的脚本守卫：禁用字面量、按钮类型、aria。"""

    def test_tip_script_keeps_banned_literals_out(self):
        for bad in ("逾期", "超期", "s-period", "s-direction", "s-after", "s-rising",
                    "指数异动", "搜索指数填到"):
            self.assertNotIn(bad, panel_view._TIP_SCRIPT)

    def test_board_script_has_group_tools_and_dirty_marker(self):
        js = panel_view._BOARD_SCRIPT
        self.assertIn("尚未应用", js)
        self.assertIn("清除本组", js)
        self.assertIn("aria-expanded", js)
        self.assertIn("aria-controls", js)
        # 13 / 15 两个阈值写死在脚本里：0–12 不注入，13–14 全显，15 起折叠
        self.assertIn("13", js)
        self.assertIn("12", js)

    @unittest.skipUnless(shutil.which("node"), "没装 node")
    def test_scripts_parse_with_node(self):
        for name, js in (("tip", panel_view._TIP_SCRIPT), ("board", panel_view._BOARD_SCRIPT),
                         ("strategy", panel_view._STRATEGY_SCRIPT)):
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
                fh.write(js)
                path = fh.name
            try:
                r = subprocess.run(["node", "--check", path], capture_output=True, text=True, timeout=30)
            finally:
                os.unlink(path)
            self.assertEqual(r.returncode, 0, f"{name}: {r.stderr[:300]}")


class TestSsrSubmitAndSort(unittest.TestCase):
    """U4：同一个 GET 表单顶部主提交 + 底部次提交；排序列加重标方向；导出旁常显范围。"""

    def test_top_primary_and_bottom_secondary_submit_same_form(self):
        html = data_html(3)
        start = html.index("<form class=dl-form")
        form = html[start:html.index("</form>", start)]
        self.assertEqual(form.count("type=submit"), 2, "顶部主提交 + 底部次提交")
        self.assertIn("<div class='wide dl-go dl-go-top'><button type=submit class=primary>筛选</button>", form)
        self.assertIn("<button type=submit class=secondary>筛选</button>", form)
        self.assertLess(form.index("dl-go-top"), form.index("dl-go'>"))

    def test_people_form_also_has_two_submits(self):
        html = people_html(3)
        start = html.index("<form class=dl-form")
        form = html[start:html.index("</form>", start)]
        self.assertEqual(form.count("type=submit"), 2)

    def test_sorted_column_is_bold_and_marked(self):
        html = data_html(3, {"sort": ["exposure"]})
        self.assertEqual(html.count("th class='right sorted'"), 0)
        self.assertRegex(html, r"<th class='right nowrap sorted'[^>]*>曝光量<span class=sort-dir[^>]*>↓</span></th>")
        # 默认排序（评论数）也在表头上标出来
        plain = data_html(3)
        self.assertRegex(plain, r"<th class='right nowrap sorted'[^>]*>评论数<span class=sort-dir[^>]*>↓</span></th>")
        self.assertIn("aria-sort=descending", plain)

    def test_export_scope_is_always_visible_next_to_export(self):
        html = data_html(3, {"cmin": ["1"]})
        body = html.split("<div class=content>", 1)[1]
        self.assertEqual(body.count("class=dl-scope"), 1)
        self.assertLess(body.index("class=dl-scope"), body.index("导出 CSV"))
        self.assertRegex(body, r"<a class=act href='/data\.csv\?cmin=1'>导出 CSV（\d+ 篇）</a>")

    def test_applied_count_is_said_once(self):
        html = data_html(3, {"tag": ["爆贴"], "cmin": ["29"]})
        self.assertEqual(html.count("已带 2 个条件"), 1)
        body = html.split("<div class=content>", 1)[1].split("<script>", 1)[0]
        self.assertNotIn("尚未应用", body, "服务端不写「尚未应用」：那是草稿态，脚本里才出现")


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

    def _open(self, pages: dict, path: str = "/data", width: int = 1366, height: int = 768):
        page = self.browser.new_page(viewport={"width": width, "height": height})
        self.addCleanup(page.close)
        page.set_default_timeout(4000)
        errors, calls = [], []

        def route(r):
            u = urlsplit(r.request.url)
            calls.append(r.request.method + " " + u.path + ("?" + u.query if u.query else ""))
            if u.hostname != "demo.invalid":
                errors.append(r.request.url)
                return r.abort()
            if u.path in ("/data.csv", "/people.csv"):
                return r.fulfill(content_type="text/csv", body="a,b\n")
            if u.path[1:] in pages:
                return r.fulfill(content_type="text/html; charset=utf-8", body=pages[u.path[1:]])
            return r.fulfill(json={})

        page.route("**/*", route)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto("http://demo.invalid" + path, wait_until="load")
        page.wait_for_timeout(200)
        return page, calls, errors

    @staticmethod
    def _unfold(page):
        """带着条件进来时「改条件」是收着的：先展开，工具和表单才看得见。"""
        if not page.locator(".dl-cond").first.evaluate("d => d.open"):
            page.locator(".dl-cond > summary").first.click()
            page.wait_for_timeout(80)


class TestPickToolsBrowser(_BrowserBase):
    """U4：0–12 不注入；13–14 全显；≥15 前 12 项 ∪ 已选；搜索与只看已选取交集。"""

    def _tools(self, page):
        return page.locator(".dl-form .pick-tools")


    def _visible(self, page, name="t"):
        return page.locator(f".dl-picks input[name={name}]:visible").count()

    def test_short_groups_get_no_tools(self):
        for n in (0, 6, 9, 12):
            page, _, errors = self._open({"data": data_html(n)})
            self.assertEqual(self._tools(page).count(), 0, f"{n} 项不该注入工具")
            self.assertEqual(errors, [])

    def test_middle_groups_get_tools_and_show_everything(self):
        for n in (13, 14):
            page, _, errors = self._open({"data": data_html(n)})
            self.assertEqual(self._tools(page).count(), 1, f"{n} 项该有工具")
            self.assertEqual(self._visible(page), n, f"{n} 项全显")
            self.assertEqual(errors, [])

    def test_long_group_shows_first_twelve_plus_selected(self):
        for n in (15, 16, 65):
            page, _, errors = self._open({"data": data_html(n)})
            self.assertEqual(self._tools(page).count(), 1)
            self.assertEqual(self._visible(page), 12, f"{n} 项无选时只显前 12 项")
            # 展开全部
            more = page.locator(".pick-tools .pick-more")
            self.assertEqual(more.get_attribute("type"), "button")
            self.assertEqual(more.get_attribute("aria-expanded"), "false")
            self.assertTrue(more.get_attribute("aria-controls"))
            more.click()
            self.assertEqual(self._visible(page), n)
            self.assertEqual(more.get_attribute("aria-expanded"), "true")
            # 选末两项后收起：前 12 项 ∪ 已选 = 14 项
            boxes = page.locator(".dl-picks input[name=t]")
            boxes.nth(n - 2).check()
            boxes.nth(n - 1).check()
            more.click()
            self.assertEqual(self._visible(page), 14, "收起后 = 前 12 项 ∪ 已选")
            self.assertEqual(page.evaluate(
                "new FormData(document.querySelector('.dl-form')).getAll('t').length"), 2)
            self.assertEqual(errors, [])

    def test_search_and_selected_only_intersect_without_clearing_each_other(self):
        page, calls, errors = self._open({"data": data_html(65)})
        self._unfold(page)
        search = page.locator(".pick-tools input").first
        toggle = page.locator(".pick-tools .pick-only")
        more = page.locator(".pick-tools .pick-more")
        more.click()                          # 展开后选末两项
        boxes = page.locator(".dl-picks input[name=t]")
        boxes.nth(63).check()
        boxes.nth(64).check()
        more.click()                          # 收起：前 12 项 ∪ 已选
        self.assertEqual(self._visible(page), 14)
        toggle.click()                        # 只看已选：搜索词不动
        self.assertEqual(search.input_value(), "", "只看已选不能清掉搜索词")
        self.assertEqual(self._visible(page), 2)
        search.fill("demo64")                 # 搜索：和只看已选取交集
        self.assertEqual(self._visible(page), 1)
        toggle.click()                        # 关掉只看已选：搜索词还在
        self.assertEqual(search.input_value(), "demo64")
        self.assertEqual(self._visible(page), 1)
        search.fill("")                       # 两者都清空：恢复先前折叠状态
        self.assertEqual(self._visible(page), 14)
        search.fill("根本没有这一项")          # 零匹配可恢复
        self.assertEqual(self._visible(page), 0)
        self.assertIn("没有匹配项", page.locator(".pick-tools span[role=status]").inner_text())
        search.fill("")
        self.assertEqual(self._visible(page), 14)
        # 搜索不改 GET、不提交
        self.assertEqual([c for c in calls if c.startswith("GET /data?")], [])
        self.assertEqual(errors, [])

    def test_zero_match_is_recoverable(self):
        page, _, errors = self._open({"data": data_html(20)})
        self._unfold(page)
        search = page.locator(".pick-tools input").first
        search.fill("根本没有这一项")
        self.assertEqual(self._visible(page), 0)
        self.assertIn("没有匹配项", page.locator(".pick-tools span[role=status]").inner_text())
        search.fill("")
        self.assertEqual(self._visible(page), 12)
        self.assertEqual(errors, [])

    def test_search_hides_the_expand_button_and_keeps_selected(self):
        page, _, errors = self._open({"data": data_html(20)})
        self._unfold(page)
        more = page.locator(".pick-tools .pick-more")
        self.assertTrue(more.is_visible())
        page.locator(".pick-tools input").first.fill("demo")
        self.assertTrue(more.is_hidden(), "搜索 / 只看已选时隐藏展开切换")
        self.assertEqual(self._visible(page), 20)
        page.locator(".pick-tools input").first.fill("")
        self.assertTrue(more.is_visible())
        self.assertEqual(errors, [])

    def test_clear_group_only_touches_that_group_draft(self):
        page, calls, errors = self._open({"data": data_html(20, {"tag": ["爆贴"]})})
        self._unfold(page)
        groups = page.locator(".dl-form .dl-picks")
        # 第一个组（项目）先勾两个，第二个组（状态）勾一个
        page.locator(".dl-picks input[name=t]").nth(0).check()
        page.locator(".dl-picks input[name=t]").nth(1).check()
        page.locator(".dl-picks input[name=st]").nth(0).check()
        before = page.evaluate(
            "Array.from(document.querySelectorAll('.dl-form .dl-picks')).map("
            "g => Array.from(g.querySelectorAll('input:checked')).map(i => i.value))")
        self.assertEqual([len(x) for x in before][:2], [2, 1])
        page.locator(".pick-tools .pick-clear").first.click()
        after = page.evaluate(
            "Array.from(document.querySelectorAll('.dl-form .dl-picks')).map("
            "g => Array.from(g.querySelectorAll('input:checked')).map(i => i.value))")
        self.assertEqual(after[0], [], "只清本组草稿")
        self.assertEqual(after[1:], before[1:], "别的组不动")
        self.assertEqual([c for c in calls if c.startswith("GET /data?")], [], "清除本组不提交")
        self.assertEqual(errors, [])

    def test_native_checkbox_and_keyboard_kept(self):
        page, _, errors = self._open({"data": data_html(20)})
        self._unfold(page)
        box = page.locator(".dl-picks input[name=t]").first
        self.assertEqual(box.evaluate("e => e.type"), "checkbox")
        box.focus()
        page.keyboard.press("Space")
        self.assertTrue(box.is_checked())
        self.assertEqual(errors, [])


class TestCondCountAndSubmitBrowser(_BrowserBase):
    """U4：唯一计数、未提交提示、双提交与回第一页。"""

    def test_draft_shows_not_applied_and_revert_hides_it(self):
        page, calls, errors = self._open({"data": data_html(20, {"cmin": ["30"]})})
        self._unfold(page)
        summary = page.locator(".dl-cond > summary")
        self.assertIn("已带 1 个条件", summary.inner_text())
        self.assertEqual(page.locator("text=已带 1 个条件").count(), 1)
        dirty = page.locator(".dl-dirty")
        self.assertTrue(dirty.is_hidden())
        page.locator("input[name=cmin]").fill("29")
        self.assertFalse(dirty.is_hidden())
        self.assertIn("尚未应用", dirty.inner_text())
        self.assertEqual(page.locator("text=已带 1 个条件").count(), 1, "计数仍是唯一一处")
        page.locator("input[name=cmin]").fill("30")
        self.assertTrue(dirty.is_hidden(), "还原原值后消失")
        # 收起再展开不自动提交
        page.locator("input[name=cmin]").fill("29")
        summary.click()
        page.wait_for_timeout(600)          # 折叠收拢有动画，等它真的合上
        self.assertTrue(page.locator(".dl-cond").evaluate("d => !d.open"))
        summary.click()
        page.wait_for_timeout(600)
        self.assertEqual([c for c in calls if c.startswith("GET /data?")], [])
        self.assertEqual(errors, [])

    def test_both_submits_send_the_same_get_and_reset_page(self):
        page, calls, errors = self._open({"data": data_html(20, {"sort": ["publish"]}, via="strategy")})
        self._unfold(page)
        page.evaluate("""() => { const f = document.querySelector('.dl-form');
            const i = document.createElement('input'); i.type = 'hidden'; i.name = 'page'; i.value = '3';
            f.appendChild(i); }""")
        page.locator(".dl-picks input[name=t]").nth(0).check()
        page.locator(".dl-go-top button[type=submit]").click()
        page.wait_for_load_state("load")
        self.assertTrue(any(c.startswith("GET /data?") for c in calls), calls)
        last = [c for c in calls if c.startswith("GET /data?")][-1]
        self.assertNotIn("page=", last, "提交回第一页")
        self.assertIn("via=strategy", last)
        self.assertIn("sort=publish", last)
        self.assertIn("t=tbl0", last)

        page, calls, errors = self._open({"data": data_html(20, {"sort": ["publish"]})})
        self._unfold(page)
        page.locator(".dl-go:not(.dl-go-top) button[type=submit]").click()
        page.wait_for_load_state("load")
        self.assertTrue(any(c.startswith("GET /data?") for c in calls), calls)
        self.assertEqual(errors, [])

    def test_people_keeps_view_and_who_on_submit(self):
        page, calls, errors = self._open({"people": people_html(20, {"view": ["posts"], "who": ["S-1"]})},
                                         path="/people")
        self._unfold(page)
        page.locator(".dl-go-top button[type=submit]").click()
        page.wait_for_load_state("load")
        last = [c for c in calls if c.startswith("GET /people?")][-1]
        self.assertIn("view=posts", last)
        self.assertIn("who=S-1", last)
        self.assertEqual(errors, [])

    def test_search_does_not_touch_get_or_submit(self):
        page, calls, errors = self._open({"data": data_html(20)})
        self._unfold(page)
        before = len(calls)
        search = page.locator(".pick-tools input").first
        search.fill("demo1")
        search.press("Enter")
        self.assertEqual(len(calls), before, "搜索不改 GET、不提交")
        self.assertEqual(errors, [])


@unittest.skipUnless(HAVE_PLAYWRIGHT, "没装 playwright，跳过浏览器断言")
class TestStrategyMatrixBrowser(_BrowserBase):
    """U7：空专题隐藏、详情行邻接、真实按钮 + aria、hash / 前进后退恢复后定位、72h pills。"""

    def _page(self, html=None):
        from tests.test_strategy_workbench import synthetic_page
        html = html or synthetic_page()
        return self._open({"strategy": html}, path="/strategy")

    def test_empty_headings_and_closed_drawers_hidden_in_matrix(self):
        page, _, errors = self._page()
        # s-direction 下没有任何卡片：矩阵视图里这个裸标题不出现
        self.assertEqual(page.locator("#s-direction").count(), 1)
        self.assertFalse(page.locator("#s-direction").is_visible())
        # 有内容的专题标题仍然可见
        self.assertTrue(page.locator("#s-rising").is_visible())
        # 未开启的口径抽屉在矩阵视图里不出现
        drawers = page.locator(".sub-drawer")
        self.assertEqual(drawers.count(), 3)
        for i in range(drawers.count()):
            self.assertFalse(drawers.nth(i).is_visible())
        self.assertEqual(errors, [])

    def test_first_column_is_a_real_button_with_arrow_and_aria(self):
        page, _, errors = self._page()
        btn = page.locator("#stratMatrix tbody tr[data-proj='DEMO2'] .matrix-proj-btn")
        self.assertEqual(btn.count(), 1)
        self.assertEqual(btn.get_attribute("type"), "button")
        self.assertEqual(btn.get_attribute("aria-expanded"), "false")
        self.assertEqual(btn.get_attribute("aria-controls"), "stratProjectDetail")
        self.assertIn("DEMO2", btn.inner_text())
        self.assertEqual(btn.locator(".matrix-arrow").count(), 1)
        btn.click()
        self.assertEqual(btn.get_attribute("aria-expanded"), "true")
        rotate = page.evaluate(
            "getComputedStyle(document.querySelector(\".matrix-proj-btn[aria-expanded='true'] .matrix-arrow\")).transform")
        self.assertIn("matrix", rotate, "展开时箭头转 90°")
        self.assertEqual(errors, [])

    def test_detail_row_is_adjacent_and_spans_visible_columns(self):
        page, _, errors = self._page()
        page.locator("#stratMatrix tbody tr[data-proj='DEMO2'] .matrix-proj-btn").click()
        detail = page.locator("#stratProjectDetail")
        self.assertEqual(page.locator("#stratProjectDetail").count(), 1, "ID 唯一")
        self.assertFalse(detail.is_hidden())
        info = page.evaluate("""() => {
            const d = document.getElementById('stratProjectDetail');
            const row = d.closest('tr');
            const prev = row.previousElementSibling;
            const vis = Array.from(document.querySelectorAll('#stratMatrix thead th'))
                .filter(th => th.getClientRects().length).length;
            return {hasProj: row.hasAttribute('data-proj'), prevProj: prev.getAttribute('data-proj'),
                    span: Number(row.firstElementChild.getAttribute('colspan')), vis: vis,
                    parent: d.parentElement.tagName};
        }""")
        self.assertFalse(info["hasProj"], "详情行不带 data-proj")
        self.assertEqual(info["prevProj"], "DEMO2", "详情行紧邻当前行的下一条 tr")
        self.assertEqual(info["span"], info["vis"], "td 跨当前可见列")
        self.assertEqual(info["parent"], "TD")
        # 换行只保留一个展开项
        page.locator("#stratMatrix tbody tr[data-proj='DEMO1'] .matrix-proj-btn").click()
        self.assertEqual(page.locator("#stratProjectDetail").count(), 1)
        self.assertEqual(page.evaluate(
            "document.getElementById('stratProjectDetail').closest('tr').previousElementSibling.dataset.proj"),
            "DEMO1")
        # 再点收起
        page.locator("#stratMatrix tbody tr[data-proj='DEMO1'] .matrix-proj-btn").click()
        self.assertTrue(page.locator("#stratProjectDetail").is_hidden())
        self.assertEqual(errors, [])

    def test_focus_stays_on_trigger_and_links_do_not_bubble(self):
        page, _, errors = self._page()
        btn = page.locator("#stratMatrix tbody tr[data-proj='DEMO2'] .matrix-proj-btn")
        btn.focus()
        page.keyboard.press("Enter")
        self.assertFalse(page.locator("#stratProjectDetail").is_hidden())
        self.assertEqual(page.evaluate("document.activeElement.className"), "matrix-proj-btn")
        # 键盘再收起
        page.keyboard.press("Enter")
        self.assertTrue(page.locator("#stratProjectDetail").is_hidden())
        # 行内链接不冒泡成切换
        page.evaluate("""() => { const td = document.querySelector(
            "#stratMatrix tbody tr[data-proj='DEMO2'] td.m-col-proj");
            const a = document.createElement('a'); a.href = '#x'; a.id = 'probeLink';
            a.textContent = '链接'; td.appendChild(a); }""")
        page.locator("#probeLink").click()
        self.assertTrue(page.locator("#stratProjectDetail").is_hidden(), "点链接不该展开详情")
        # 非交互区域（另一格）也能切换
        page.locator("#stratMatrix tbody tr[data-proj='DEMO2'] td.m-col-hot").click()
        self.assertFalse(page.locator("#stratProjectDetail").is_hidden())
        self.assertEqual(errors, [])

    def test_pills_wrap_with_gap_and_missing_index_is_text(self):
        html = self._page_html()
        page, _, errors = self._page(html)
        pills = page.locator("#stratMatrix .matrix-pills").first
        self.assertEqual(pills.count(), 1)
        style = page.evaluate("""() => { const s = getComputedStyle(
            document.querySelector('#stratMatrix .matrix-pills'));
            return [s.display, s.flexWrap, s.rowGap, s.columnGap]; }""")
        self.assertEqual(style[0], "flex")
        self.assertEqual(style[1], "wrap")
        self.assertEqual(style[2], "4px")
        self.assertEqual(style[3], "4px")
        self.assertEqual(page.evaluate(
            "Array.from(document.querySelectorAll('#stratMatrix .matrix-pills'))"
            ".every(p => Array.from(p.childNodes).every(n => n.nodeType === 1))"), True,
            "去掉占位空格")
        # 缺指数写文字，不写 0
        row = page.locator("#stratMatrix tbody tr[data-proj='DEMO2']")
        self.assertIn("未贴", row.inner_text())
        self.assertNotIn("指数 0", row.inner_text())
        self.assertEqual(errors, [])

    @staticmethod
    def _page_html():
        from tests.test_strategy_workbench import synthetic_page
        return synthetic_page()

    def test_hash_and_history_restore_then_position_below_sticky(self):
        page, _, errors = self._page()
        # 侧栏跳这一期：进 topics，目标可见，且标题在吸顶条下面
        page.locator("#strategyJump a[data-sec='s-period']").click()
        page.wait_for_timeout(120)
        target = page.locator(".strat-page .content h2[id]:visible").first
        top = target.bounding_box()["y"]
        self.assertGreaterEqual(top, 56, "标题避开吸顶条")
        # 带 hash 首次进入
        page2, _, errors2 = self._open({"strategy": self._page_html()}, path="/strategy#s-self")
        self.assertTrue(page2.locator("#s-self").is_visible(), "深链接先恢复目标内容")
        self.assertGreaterEqual(page2.locator("#s-self").bounding_box()["y"], 56)
        # 前进后退
        page2.locator("#strategyJump a[data-sec='s-rising']").click()
        page2.wait_for_timeout(120)
        page2.go_back()
        page2.wait_for_timeout(200)
        self.assertTrue(page2.locator("#s-self").is_visible(), "后退恢复目标内容")
        self.assertEqual(errors + errors2, [])

    def test_default_height_still_compact(self):
        page, _, errors = self._page()
        self.assertLessEqual(page.evaluate("document.documentElement.scrollHeight"), 1800)
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
