"""D-230 策略/运营工作台重构（W1～W6）专项单测。

Python 部分检查两页 App Shell 的 SSR 骨架与脚本守卫；Playwright 部分在真实 Chromium 里
用与线上截图同构的合成数据跑 D-230 的 6 条版面/交互断言。没有装 playwright / chromium
的环境（如 CI 的纯标准库任务）自动跳过浏览器部分；Node 语法检查始终运行。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest

from xhsearch import ops_desk, ops_view, panel_view

try:  # 浏览器断言只在装了 playwright 的本机环境跑
    from playwright.sync_api import sync_playwright
    HAVE_PLAYWRIGHT = True
except Exception:  # noqa: BLE001
    HAVE_PLAYWRIGHT = False

HTML = None


def synthetic_page() -> str:
    """与 D-230 方案描述同构的合成策略页：1 个结期 + 13 篇无冒头新帖 + 1 篇高曝光低评
    + 5 个项目 7 条冷方向 + 6 个 14 天内到期项 + 4 个未设执行期项目 + 静默项目。"""
    decide = (
        "<p class=strat-decide>今天要你定的：DEMO1 执行期 12-13 结束了 → 定下一期拿什么接搜索 "
        "<a href='#s-period'>看这一期 ↓</a>；近 72 小时 13 篇新帖，没有在冒头或离线不到 20 条的；"
        "近 3 天有 1 篇曝光过千但评论偏少 → 定加不加评论或二次投流；"
        "DEMO2 方向「口气·社交焦虑」本期已发 10 篇 0 爆 → 定换切口或停发；"
        "DEMO2 方向「牙龈敏感」本期已发 12 篇 0 爆 → 定换切口或停发；"
        "DEMO3 方向「运动恢复」本期已发 8 篇 0 爆 → 定换切口或停发；"
        "DEMO3 方向「关节养护」本期已发 15 篇 0 爆 → 定换切口或停发；"
        "DEMO4 方向「日常补充」本期已发 6 篇 0 爆 → 定换切口或停发；"
        "DEMO5 方向「护肤入门」本期已发 21 篇 0 爆 → 定换切口或停发；"
        "DEMO6 方向「求职简历」本期已发 24 篇 0 爆 → 定换切口或停发。</p>")
    due = (
        "<div class=strat-answer>14 天内要到的：<ul class=strat-due>"
        "<li>12-21 · DEMO7 · 曝光目标截止 目标 80 万（保底 45 万） · 剩 6 天</li>"
        "<li>12-22 · DEMO1 · 中期汇报 · 剩 7 天</li>"
        "<li>12-23 · DEMO2 · 节点一 · 剩 8 天</li>"
        "<li>12-24 · DEMO3 · 节点二 · 剩 9 天</li>"
        "<li>12-25 · DEMO4 · 节点三 · 剩 10 天</li>"
        "<li><span class=bad>12-15 · DEMO5 · 节点四 · 过了 1 天</span></li></ul></div>")
    unset = (
        "<p class=strat-answer>没设执行期的项目：DEMO1、DEMO2、DEMO3、DEMO4。"
        "这一页按最近 30 天数；流量看板把没设执行期的算作已结束、数全部帖子，所以两边的数不一样。"
        " <a class=sm href='/board?via=strategy#bdPeriods'>去流量看板填执行期</a></p>")
    header = (
        "<header class=ph><p class=eb>策略 · 内部，勿外发 · 飞书 14:00 读的 "
        "<button type=button class=sm data-copy=copySummary>复制小结</button></p><h1>策略面板</h1>"
        + decide + due + "<p class=eb>搜索指数还没贴</p>" + unset + "</header>")

    def pc(name: str, say: str, extra: str = "") -> str:
        return (f"<div class=pc><p class=pc-h><b>{name}</b> · 看最近 30 天</p>"
                f"<p class=pc-say>{say}</p>{extra}</div>")

    rising = ("<h2 id=s-rising>近 3 天有没有冒头的帖？</h2><p class=sub>口径说明文字</p>"
              + pc("DEMO1", "近 3 天没有新帖。本项目最近一次投流记录：10-23。")
              + pc("DEMO7", "近 3 天没有新帖。上次投流记录 11-02，目标 180-200，高 +120，低 -15%。")
              + pc("DEMO3", "近 3 天 0 篇新帖，等搜索指数填上再看。")
              + pc("DEMO4", "近 3 天还没有帖子。"))
    period = ("<h2 id=s-period>这一期做出来没有</h2><p class=sub>这一期的口径说明</p>"
              + pc("DEMO2", "本期流量 2 篇出 1 爆，高 +120。",
                   "<div class=pc-cards><div class=pc-card>卡一</div></div>"))
    direction = "<h2 id=s-direction>各方向这一期怎么样？</h2><p class=sub>方向口径</p>"
    selfp = ("<h2 id=s-self>自己查（数据大库）</h2><p class=strat-self><select id=selfPick>"
             "<option value=0>DEMO2</option><option value=1>DEMO1</option></select></p>")
    proj = ("<h2 id=s-proj>项目 <span class=n>2</span></h2><table class='strat strat-strip'><tbody>"
            "<tr><td class=which><b>DEMO2</b></td></tr><tr><td class=which><b>DEMO1</b></td></tr></tbody></table>")
    hand = ("<details class='fold strat-hand' id=s-hand><summary><span class=fold-t>交给执行的：爆了没置顶 "
            "<b>2</b> 篇 · 评论区要动的 <b>1</b> 篇</span></summary></details>")
    inner = (
        f"<div class='app strat-app'><aside class=side><div class=brand>{panel_view._LOGO}<span>策略</span></div>"
        f"<div id=stratSideMount></div></aside><div class='main strat-page'><div class=top><span class=when>策略面板</span></div>"
        f"<div class=content>{header}{rising}{period}{direction}{selfp}{proj}{hand}</div></div></div>")
    return panel_view._shell("策略面板", inner, theme_in_body=False, script=panel_view._STRATEGY_SCRIPT)


class TestAppShellSSR(unittest.TestCase):
    def test_strategy_and_ops_have_side_mounts(self):
        html = synthetic_page()
        self.assertIn("<div class='app strat-app'>", html)
        self.assertIn("<aside class=side>", html)
        self.assertIn('id=stratSideMount', html)
        ops_html = ops_view.page(
            notes=None, manual=None, labels=[], now_ms=0, desk=None)
        self.assertIn("<div class='app ops-app'>", ops_html)
        self.assertIn('id=opsSideMount', ops_html)

    def test_strategy_empty_board_has_no_section_ids(self):
        html = panel_view.strategy_page(board=None, error="", fetched_at=0)
        for sid in ("s-period", "s-direction", "s-after", "s-rising"):
            self.assertNotIn(sid, html)

    @unittest.skipUnless(shutil.which("node"), "没装 node")
    def test_scripts_parse_with_node_and_keep_guards(self):
        for name, js in (("tip", panel_view._TIP_SCRIPT), ("strategy", panel_view._STRATEGY_SCRIPT),
                         ("ops", ops_view._OPS_SCRIPT)):
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
                fh.write(js)
                path = fh.name
            try:
                r = subprocess.run(["node", "--check", path], capture_output=True, text=True, timeout=30)
            finally:
                os.unlink(path)
            self.assertEqual(r.returncode, 0, f"{name}: {r.stderr[:300]}")
        self.assertNotIn("fetch(", panel_view._STRATEGY_SCRIPT)
        self.assertNotIn("XMLHttpRequest", panel_view._STRATEGY_SCRIPT)
        for sid in ("s-period", "s-direction", "s-after", "s-rising"):
            self.assertNotIn(sid, panel_view._TIP_SCRIPT)


@unittest.skipUnless(HAVE_PLAYWRIGHT, "没装 playwright，跳过浏览器版面断言（本机截图核验见 check_panel_interactions）")
class TestStrategyWorkbenchBrowser(unittest.TestCase):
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

    def setUp(self):
        self.page = self.browser.new_page(viewport={"width": 1440, "height": 900})
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.set_content(synthetic_page())
        self.page.wait_for_timeout(120)
        self.addCleanup(self.page.close)

    def q(self, selector):
        return self.page.locator(selector)

    def test_decide_items_are_structured_and_cold_directions_grouped(self):
        self.assertEqual(self.errors, [])
        # 1 个结期 + 1 个高曝低评 + 5 个冷方向项目组 = 7 个清晰分组行
        self.assertEqual(self.q(".decide-list > *").count(), 7)
        self.assertEqual(self.q(".decide-row").count(), 2)
        self.assertEqual(self.q(".decide-proj-group").count(), 5)
        self.assertEqual(self.q(".decide-proj-group .decide-dir-row").count(), 7)
        demo2 = self.q(".decide-proj-group[data-proj='DEMO2']")
        self.assertEqual(demo2.locator(".decide-dir-row").count(), 2, "同项目 2 条冷方向合并成 1 组")
        self.assertIn("10 篇 0 爆", demo2.inner_text())
        self.assertIn("结期接棒", self.q(".decide-row").first.inner_text())

    def test_dates_and_ranges_are_not_split_into_signed_pills(self):
        pcs = self.page.locator(".pc-say")
        texts = [pcs.nth(i).inner_text() for i in range(pcs.count())]
        joined = "\n".join(texts)
        self.assertIn("10-23", joined)
        self.assertIn("11-02", joined)
        self.assertIn("180-200", joined)
        pills = [self.page.locator(".pc-say .stat-pill").nth(i).inner_text()
                 for i in range(self.page.locator(".pc-say .stat-pill").count())]
        for bad in ("-23", "-02", "-200"):
            self.assertNotIn(bad, pills, f"日期/范围被劈成负号胶囊：{pills}")
        self.assertIn("+120", pills)
        self.assertIn("-15", pills)

    def test_four_kpi_numbers(self):
        nums = [self.page.locator(".strat-kpi .n").nth(i).inner_text().strip()
                for i in range(self.page.locator(".strat-kpi .n").count())]
        self.assertEqual(nums, ["9 项", "0 / 13 篇新帖", "6 项", "5 项待补"])
        self.assertEqual(self.q(".strat-kpi .lead .n").inner_text().strip(), "9 项")

    def test_rising_nav_badge_matches_the_kpi_hot_count(self):
        """侧栏「近 3 天冒头」的角标是冒头 + 临线（KPI 那张卡的大数），不是新帖总数。"""
        hot = self.page.evaluate("document.querySelectorAll('.strat-kpi .n')[1].firstChild.textContent")
        badge = self.q("#strategyJump a[data-sec='s-rising'] .cnt").inner_text().strip()
        self.assertEqual((hot, badge), ("0", "0"), "合成页 13 篇新帖、0 篇冒头，角标不能写 13")

    def test_due_rows_are_three_column_aligned(self):
        rows = self.q(".due-row")
        self.assertEqual(rows.count(), 6)
        first = rows.first
        self.assertEqual(first.locator("> *").count(), 3)
        self.assertEqual(first.locator(".due-date").inner_text().strip(), "12-21")
        self.assertIn("DEMO7", first.locator(".due-proj").inner_text())
        self.assertEqual(first.locator(".due-days").inner_text().strip(), "剩 6 天")
        last_row = rows.last
        self.assertIn("bad", (last_row.locator(".due-days").get_attribute("class") or ""))

    def test_quiet_projects_collapse_to_compact_grid(self):
        grid = self.q(".pc-quiet-grid")
        self.assertEqual(grid.count(), 1)
        self.assertEqual(self.q(".pc-quiet-grid .pc.is-quiet").count(), 4)
        cols = self.page.evaluate(
            "getComputedStyle(document.querySelector('.pc-quiet-grid')).gridTemplateColumns.split(' ').length")
        self.assertGreaterEqual(cols, 2, "静默项目应按紧凑多列网格排，而不是一人一条全宽白带")
        # 静默项目不删节点，只是移入网格
        self.assertEqual(self.q(".pc-quiet-grid .pc-say").count(), 4)

    def test_sidebar_project_filter(self):
        self.assertEqual(self.q("#stratSideMount #stratProjFilter").count(), 1)
        self.q("#stratProjFilter").select_option(label="DEMO2")
        self.page.wait_for_timeout(80)
        visible = self.page.evaluate("""() => Array.from(document.querySelectorAll('.pc'))
            .filter(p => !p.hidden).map(p => p.querySelector('.pc-h b').textContent)""")
        self.assertEqual(visible, ["DEMO2"])
        note = self.q("#stratFilterNote")
        self.assertFalse(note.is_hidden())
        self.assertIn("正在看：DEMO2", note.inner_text())
        self.q("#stratFilterNote button").click()
        self.page.wait_for_timeout(60)
        self.assertTrue(self.q("#stratFilterNote").is_hidden())
        self.assertEqual(self.page.evaluate("Array.from(document.querySelectorAll('.pc')).filter(p => !p.hidden).length"), 5)

    def test_sub_caliber_toggle_is_in_heading(self):
        self.assertEqual(self.q("h2 .sub-toggle").count(), 3)
        drawers = self.q(".sub-drawer")
        self.assertEqual(drawers.count(), 3)
        self.assertTrue(drawers.first.is_hidden())
        self.q("h2 .sub-toggle").first.click()
        self.assertFalse(drawers.first.is_hidden())
        self.assertEqual(self.q("h2 .sub-toggle").first.get_attribute("aria-expanded"), "true")


if __name__ == "__main__":
    unittest.main()
