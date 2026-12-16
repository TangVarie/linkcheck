"""D-231 工作台首屏效率与跨项目视图专项单测。

覆盖监控跨项目同表/首屏高度/401 熔断/日报按需合并、策略项目总表与详情、
运营双周日程与三列状态表。浏览器断言依赖 Playwright + Chromium，缺失时跳过。
"""
from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from urllib.parse import urlsplit

from xhsearch import ops_view, panel, panel_view, summary

try:
    from playwright.sync_api import sync_playwright
    HAVE_PLAYWRIGHT = True
except Exception:  # noqa: BLE001
    HAVE_PLAYWRIGHT = False


def _config():
    cfg = panel.PanelConfig.from_env({
        "PANEL_PASSWORD": "a-long-enough-password",
        "FEISHU_DOMAIN": "https://x.feishu.cn"})
    cfg.api_keys = {"tikhub": "k"}
    cfg.commit = "abc1234"
    return cfg


def _risk_page(projects=6):
    pros = []
    for i in range(projects):
        reasons = ["风控中"] if i < projects - 1 else ["有负面"]
        todos = [summary.TodoRow(record_id=f"r{i}", project=f"DEMO{i}",
                                 record_url=f"https://x/r{i}", label=f"帖子{i}",
                                 persona=f"S-{i}", table_id=f"tbl{i}",
                                 reasons=reasons, link_cell="")]
        pros.append(summary.ProjectSnapshot(label=f"DEMO{i}", app_token="bascnA",
                                            table_id=f"tbl{i}", total_rows=1, todos=todos))
    return panel_view.overview_page(overview=summary.Overview(projects=pros),
                                    error="", fetched_at=100.0, config=_config(),
                                    csrf="tok", resolvable=True, balances=[], runs=[])


class TestSsrAndScriptGuards(unittest.TestCase):
    def test_monitor_help_moved_below_todo_list_and_cost_line_kept(self):
        html = _risk_page(2)
        self.assertLess(html.index("id=todoList"), html.index("<details class=monitor-help open>"))
        self.assertIn(f"<p class=lede-cost>{panel_view._e(panel_view.COST_LINE)}</p>", html)
        self.assertIn("daily-cost-tip", html)
        # D-233 U1：付费提示只出现在真正的付费入口上，展开不再触发 AI。
        self.assertIn("AI 归纳（按次计费）", html)
        self.assertNotIn("（选单项目展开可能触发付费 AI）", html)
        self.assertIn("function activateReports(", panel_view._SCRIPT)
        self.assertIn("function stopPollingOn401(", panel_view._SCRIPT)

    def test_d231_scripts_do_not_leak_banned_literals(self):
        for bad in ("逾期", "超期"):
            self.assertNotIn(bad, panel_view._TIP_SCRIPT)
        for bad in ("s-period", "s-direction", "s-after", "s-rising",
                    "指数异动", "搜索指数填到"):
            self.assertNotIn(bad, panel_view._TIP_SCRIPT)
        self.assertIn("function bwEnhanceStrategyMatrix(", panel_view._TIP_SCRIPT)
        self.assertIn("function bwEnhanceOpsSchedule(", panel_view._TIP_SCRIPT)
        self.assertIn("bwStrategyMatrixFilter", panel_view._TIP_SCRIPT)
        # 运营排程纯前端，不发请求
        start = panel_view._TIP_SCRIPT.index("function bwEnhanceOpsSchedule(")
        end = panel_view._TIP_SCRIPT.index("function bwEnhanceOps(", start)
        self.assertNotIn("fetch(", panel_view._TIP_SCRIPT[start:end])

    @unittest.skipUnless(shutil.which("node"), "没装 node")
    def test_scripts_parse_with_node(self):
        for name, js in (("tip", panel_view._TIP_SCRIPT), ("monitor", panel_view._SCRIPT),
                         ("strategy", panel_view._STRATEGY_SCRIPT), ("ops", ops_view._OPS_SCRIPT)):
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
                fh.write(js); path = fh.name
            try:
                r = subprocess.run(["node", "--check", path], capture_output=True, text=True, timeout=30)
            finally:
                os.unlink(path)
            self.assertEqual(r.returncode, 0, f"{name}: {r.stderr[:300]}")


@unittest.skipUnless(HAVE_PLAYWRIGHT, "没装 playwright，跳过浏览器断言")
class TestMonitorEfficiencyBrowser(unittest.TestCase):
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

    def _open(self, html, *, overview_status=401, daily_delay=False, exec_handler=None,
              clock=False, width=1366, height=768, permissions=()):
        page = self.browser.new_page(viewport={"width": width, "height": height},
                                     permissions=list(permissions))
        if clock:
            page.clock.install()
        calls = []
        errors = []

        def route(r):
            u = urlsplit(r.request.url)
            calls.append((r.request.method, u.path))
            if u.hostname != "demo.invalid":
                return r.abort()
            if u.path == "/monitor":
                return r.fulfill(content_type="text/html; charset=utf-8", body=html)
            if u.path == "/api/overview":
                if overview_status == 401:
                    return r.fulfill(status=401, json={"error": "expired"})
                return r.fulfill(json={"reports": [], "todos": [], "archived_todos": [],
                                       "resolved": [], "projects": [], "work_stats": []})
            if u.path == "/api/daily-report":
                return r.fulfill(json={"reports": [{"display_mode": "snapshot", "text": "日报正文"}]})
            if u.path == "/api/handoff-exec" and exec_handler:
                return r.fulfill(json=exec_handler(json.loads(r.request.post_data or "{}")))
            if u.path == "/api/trend":
                return r.fulfill(json={"periods": []})
            return r.fulfill(json={})

        page.route("**/*", route)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto("http://demo.invalid/monitor", wait_until="load")
        page.wait_for_timeout(350)
        return page, calls, errors

    def test_first_screen_cross_project_table_and_filters(self):
        page, calls, errors = self._open(_risk_page(6))
        self.addCleanup(page.close)
        self.assertEqual(errors, [])
        first = page.locator("#todos table.todos:not(.fold-t) tbody tr[data-rec]:visible").first
        self.assertLessEqual(first.bounding_box()["y"], 580)
        self.assertEqual(page.locator(".tabpanel:visible").count(), 6)
        self.assertEqual(page.evaluate(
            "Array.from(document.querySelectorAll('#todos table.todos:not(.fold-t) tbody tr[data-rec]'))"
            ".filter(r=>r.getClientRects().length).length"), 6)
        self.assertEqual(page.locator("#todos .tab[data-tab='__all__']").get_attribute("class"), "tab on")
        self.assertGreaterEqual(page.locator(".proj-tag:visible").count(), 6)
        self.assertEqual(page.locator(".lede-cost.is-folded").count(), 1)
        self.assertIn("展开全部", page.locator(".lede-cost-toggle").inner_text())
        # 最急 / 有负面
        page.locator(".cross-pills button[data-cross-view=r]").click()
        self.assertEqual(page.locator("#todos tr[data-rec]:visible").count(), 5)
        page.locator(".cross-pills button[data-cross-view='reason:有负面']").click()
        self.assertEqual(page.locator("#todos tr[data-rec]:visible").count(), 1)
        self.assertIn("转交评论区", page.locator(".cross-hint").inner_text())
        # 勾选后改筛选把隐藏行勾掉
        page.locator("#todos tr[data-rec]:visible .todoPick").first.check()
        page.locator(".cross-pills button[data-cross-view=r]").click()
        self.assertEqual(page.locator("#pickN").inner_text(), "0")

    def test_401_stops_polling_and_daily_report_loads_on_demand(self):
        page, calls, errors = self._open(_risk_page(3), clock=True)
        self.addCleanup(page.close)
        self.assertEqual(errors, [])
        self.assertIn("登录已过期", page.locator("#refreshStatus").inner_text())
        ov = sum(1 for m, p in calls if p == "/api/overview")
        self.assertEqual(ov, 1)
        page.clock.run_for(17000)
        page.clock.run_for(65000)
        self.assertEqual(sum(1 for m, p in calls if p == "/api/overview"), 1)
        self.assertEqual(sum(1 for m, p in calls if p == "/api/daily-report"), 0)
        # 复制汇报按需激活，连点两次合并为一次请求
        page.evaluate("() => { const b=document.getElementById('copyReport'); b.click(); b.click(); }")
        page.wait_for_timeout(300)
        self.assertEqual(sum(1 for m, p in calls if p == "/api/daily-report"), 1)
        self.assertEqual(page.locator("#reportText").input_value(), "日报正文")

    def test_exec_splits_by_project_when_cross_project_rows_checked(self):
        page, calls, errors = self._open(_risk_page(3), overview_status=401,
                                         exec_handler=lambda body: {
                                             "records": [r["record_id"] for r in body.get("rows", [])],
                                             "exec_handoff_at_ms": {r["record_id"]: 1 for r in body.get("rows", [])},
                                             "text": "【转交执行】" + body.get("table_id", ""),
                                             "skipped": [], "other": 0, "repeat": [], "work_stats": []})
        self.addCleanup(page.close)
        # 把三个项目都改成可转交的已失效，验证跨项目逐组拆单
        page.evaluate("""() => document.querySelectorAll('#todos tr[data-rec]').forEach(r => {
          r.dataset.reasons = JSON.stringify(['已失效']); })""")
        # 刷新选态按钮的可用性
        page.evaluate("""() => { const b=document.getElementById('btnExec'); if (b) b.disabled=false; }""")
        picks = page.locator("#todos tr[data-rec]:visible .todoPick:not(.solo)")
        for i in range(picks.count()):
            picks.nth(i).check()
        page.wait_for_timeout(80)
        self.assertEqual(page.locator("#execN").inner_text(), "3")
        page.locator("#btnExec").click()
        page.wait_for_timeout(120)
        # D-233 U1：批量动作先确认范围和费用；取消零请求。
        self.assertEqual(sum(1 for c in calls if c[1] == "/api/handoff-exec"), 0)
        page.locator("dialog.bw-dialog[open] [data-bw-ok]").click()
        page.wait_for_timeout(500)
        posts = [c for c in calls if c[1] == "/api/handoff-exec"]
        self.assertEqual(len(posts), 3)
        self.assertIn("已按项目拆为 3 单", page.locator("#queueOut").inner_text())
        self.assertEqual(errors, [])


@unittest.skipUnless(HAVE_PLAYWRIGHT, "没装 playwright，跳过浏览器断言")
class TestStrategyMatrixBrowser(unittest.TestCase):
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

    def test_matrix_default_height_detail_and_spark_discontinuity(self):
        from tests.test_strategy_workbench import synthetic_page
        html = synthetic_page()
        # 给 DEMO2 的「这一期」卡片塞一张缺数断线的服务端 SVG 图和截止日
        old = "<div class=pc-cards><div class=pc-card>卡一</div></div>"
        new = (old + "<div class=pc-chart><svg class=pc-svg viewBox='0 0 560 180'>"
               "<path class=pc-line d='M10 20 L20 30 M40 50 L50 60'/>"
               "<circle class=pc-dot cx='70' cy='70' r='2.5'/></svg></div>")
        self.assertIn(old, html)
        html = html.replace(old, new, 1).replace("<p class=eb>搜索指数还没贴</p>",
                                                 "<p class=eb>搜索指数填到 <span class=bad>12-15</span></p>", 1)
        page = self.browser.new_page(viewport={"width": 1366, "height": 768})
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_content(html)
        page.wait_for_timeout(250)
        self.assertEqual(errors, [])
        self.assertLessEqual(page.evaluate("document.documentElement.scrollHeight"), 1800)
        self.assertEqual(page.locator("#stratMatrix tbody tr").count(), 5)
        self.assertTrue(page.locator("#stratProjectDetail").is_hidden())
        demo2 = page.locator("#stratMatrix tbody tr[data-proj='DEMO2']")
        self.assertIn("冷方向 2", demo2.inner_text())
        self.assertIn("填到 12-15", demo2.inner_text())
        d = demo2.locator(".strat-spark .pc-line").get_attribute("d")
        self.assertEqual(d, "M10 20 L20 30 M40 50 L50 60", "缺数处必须断开，不能连假线")
        # 点行展开详情，只含该项目有效卡片
        demo2.click()
        page.wait_for_timeout(100)
        detail = page.locator("#stratProjectDetail")
        self.assertFalse(detail.is_hidden())
        self.assertIn("项目详情 · DEMO2", detail.inner_text())
        self.assertGreaterEqual(detail.locator(".pc").count(), 1)
        self.assertNotIn("DEMO1", detail.inner_text())
        # 展开全文恢复原页、复制小结按钮仍在
        page.locator(".strat-view-tabs button[data-view=full]").click()
        page.wait_for_timeout(100)
        self.assertTrue(page.locator("#stratMatrix").is_hidden())
        self.assertEqual(page.locator(".strat-copy-btn").count(), 1)
        # 按专题看 + 点击侧栏切章节
        page.locator(".strat-view-tabs button[data-view=topics]").click()
        page.wait_for_timeout(100)
        self.assertTrue(page.locator("#s-rising").is_visible())
        page.locator("#strategyJump a[href='#s-period']").click()
        page.wait_for_timeout(100)
        self.assertTrue(page.locator("#s-period").is_visible())
        self.assertFalse(page.locator("#s-rising").is_visible())


@unittest.skipUnless(HAVE_PLAYWRIGHT, "没装 playwright，跳过浏览器断言")
class TestOpsScheduleBrowser(unittest.TestCase):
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

    def test_schedule_status_dirty_draft_and_picker(self):
        from tests.test_ops import READY, FakeFeed, snap, row, LABELS, NOW_MS
        today = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=8)).date()
        tm1 = (today - datetime.timedelta(days=1)).isoformat()
        tp1 = (today + datetime.timedelta(days=1)).isoformat()
        tp3 = (today + datetime.timedelta(days=3)).isoformat()
        rows = [
            row("recN1", tp1, "DEMO", "节点", "今天加一节点"),
            row("recN2", tm1, "DEMO", "节点", "往期节点"),
            row("recM1", tp3, "DEMO", "指标", "爆贴", target="10篇"),
            row("recM2", tp1, "DEMO2", "指标", "篇数", target="5篇"),
            row("recF1", tp1, "DEMO", "方向", "主推方向", files=[]),
            row("recK1", tm1, "DEMO2", "方向", "旧方向", files=[]),
        ]
        feed = FakeFeed(snap(rows), base=True)
        html = ops_view.page(notes=feed.notes_view(), manual=feed.view(), labels=LABELS,
                             closed=[], now_ms=NOW_MS, desk={"DEMO": READY, "DEMO2": READY}, csrf="tok")
        page = self.browser.new_page(viewport={"width": 1366, "height": 768})
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_content(html)
        page.wait_for_timeout(300)
        self.assertEqual(errors, [])
        panel = page.locator("#opsSchedulePanel")
        self.assertEqual(panel.count(), 1)
        self.assertEqual(page.locator("#opsSchedGrid .ops-sched-day").count(), 14)
        self.assertEqual(page.locator(".ops-sched-item").count(), 4)
        self.assertNotIn("逾期", panel.inner_text())
        self.assertNotIn("超期", panel.inner_text())
        self.assertGreaterEqual(page.locator(".ops-sched-day.past").count(), 1)
        self.assertGreaterEqual(page.locator(".ops-sched-day.soon").count(), 1)
        # 状态表（D-233 U2：节点 · 最近方向确定日 · 背景卡状态 · 可用版本）
        head = page.locator("#opsStatusTable thead").inner_text()
        for name in ("项目代号", "节点", "最近方向确定日", "背景卡状态", "可用版本"):
            self.assertIn(name, head)
        status = page.locator("#opsStatusTable tbody tr[data-proj='DEMO']").inner_text()
        self.assertIn("DEMO\t2 个 · 最近 " + tp1 + "\t" + tp1 + "\t整理好了\t第 3 版", status)
        status2 = page.locator("#opsStatusTable tbody tr[data-proj='DEMO2']").inner_text()
        self.assertIn("DEMO2\t0 个\t" + tm1 + "\t整理好了\t第 3 版", status2)
        # 月历切换
        page.locator("button[data-sched-view=month]").click()
        page.wait_for_timeout(80)
        self.assertGreater(page.locator("#opsSchedMonth .m-cell").count(), 27)
        page.locator("button[data-sched-view=biweekly]").click()
        page.wait_for_timeout(80)
        # 未保存草稿：点其他项目状态行先确认，取消后不丢草稿
        first_text = page.locator(".ops-project:not([hidden]) input[name=text][value='']").first
        first_text.fill("我的未存草稿")
        page.locator("#opsStatusTable tbody tr[data-proj='DEMO2']").click()
        page.wait_for_timeout(100)
        self.assertEqual(page.locator("dialog.bw-dialog[open]").count(), 1)
        page.locator("dialog.bw-dialog[open] [data-bw-cancel]").click()
        page.wait_for_timeout(100)
        self.assertEqual(page.locator("#opsProject").input_value(), "DEMO")
        kept = page.evaluate("""() => { const f=Array.from(document.querySelectorAll(
            '.ops-project:not([hidden]) form[data-ops=add]')).find(
            f=>f.querySelector('input[name=kind]') && f.querySelector('input[name=kind]').value==='节点');
            return f.querySelector('input[name=text]').value; }""")
        self.assertEqual(kept, "我的未存草稿")
        # 从日程点 + 选择当前项目与指标：已有指标草稿时只提示，不覆盖日期/内容
        page.evaluate("""() => { const f=Array.from(document.querySelectorAll(
            '.ops-project:not([hidden]) form[data-ops=add]')).find(
            f=>f.querySelector('input[name=kind]') && f.querySelector('input[name=kind]').value==='指标');
            f.querySelector('input[name=text]').value='指标草稿'; f.querySelector('input[name=day]').value='2026-12-01'; }""")
        page.locator(f".ops-sched-day[data-day='{tp3}'] .ops-sched-add").click()
        page.wait_for_timeout(60)
        picker = page.locator(".ops-sched-picker")
        self.assertEqual(picker.locator("select").first.input_value(), "DEMO")
        picker.locator("select").nth(1).select_option("指标")
        picker.locator(".pick-acts button", has_text="确定").click()
        page.wait_for_timeout(120)
        self.assertIn("该表单已有未保存草稿，未覆盖原日期/内容", page.locator("#opsToast").inner_text())
        vals = page.evaluate("""() => { const f=Array.from(document.querySelectorAll(
            '.ops-project:not([hidden]) form[data-ops=add]')).find(
            f=>f.querySelector('input[name=kind]') && f.querySelector('input[name=kind]').value==='指标');
            return [f.querySelector('input[name=text]').value, f.querySelector('input[name=day]').value]; }""")
        self.assertEqual(vals, ["指标草稿", "2026-12-01"])
        # 清空后同流程填入所点日期
        page.evaluate("""() => { const f=Array.from(document.querySelectorAll(
            '.ops-project:not([hidden]) form[data-ops=add]')).find(
            f=>f.querySelector('input[name=kind]') && f.querySelector('input[name=kind]').value==='指标');
            f.querySelector('input[name=text]').value=''; f.querySelector('input[name=day]').value=''; }""")
        page.locator(f".ops-sched-day[data-day='{tp3}'] .ops-sched-add").click()
        page.wait_for_timeout(60)
        page.locator(".ops-sched-picker select").nth(1).select_option("指标")
        page.locator(".ops-sched-picker .pick-acts button", has_text="确定").click()
        page.wait_for_timeout(120)
        day_val = page.evaluate("""() => { const f=Array.from(document.querySelectorAll(
            '.ops-project:not([hidden]) form[data-ops=add]')).find(
            f=>f.querySelector('input[name=kind]') && f.querySelector('input[name=kind]').value==='指标');
            return f.querySelector('input[name=day]').value; }""")
        self.assertEqual(day_val, tp3)


if __name__ == "__main__":
    unittest.main()
