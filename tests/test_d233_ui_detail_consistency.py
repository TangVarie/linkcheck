"""D-233 监控页计数、勾选与首屏位置一致性（M1～M4）。

固定复现数据与交接单一致：主表 38 行、待处理 37、正在处理 1，另有一行刚查过的
归档帖作为单独确认项；已载入折叠老帖 200 行。浏览器断言需要 Playwright + Chromium，
缺任一项都应让检查失败，不能跳过成假绿。
"""
from __future__ import annotations

import time
import unittest
from urllib.parse import urlsplit

try:
    from playwright.sync_api import sync_playwright
    HAVE_PLAYWRIGHT = True
except Exception:  # noqa: BLE001
    HAVE_PLAYWRIGHT = False

from xhsearch import panel, panel_fonts, panel_view, summary
from tests.test_d231_workbench_efficiency import _config


def _fixture():
    projects, stats = [], []
    now = time.time()
    for j, n in enumerate([4, 9, 7, 5, 4, 3, 3, 2, 1]):
        name, tbl = "项目 " + chr(65 + j), f"tbl{j}"
        extra = [190, 8, 4, 0, 0, 0, 0, 0, 0][j]
        rows = []
        for i in range(n + extra):
            recent = j == 0 and i == 2
            why = ["风控中", "有负面", "限流", "有负面"][i % 4]
            title = ["周末短途出发前的准备", "我的通勤包里装了什么",
                     "换季衣橱整理小记", "读书笔记与摘录"][i % 4]
            rows.append(summary.TodoRow(
                record_id=f"r{j}_{i}", project=name, app_token="demo", table_id=tbl,
                record_url="https://example.invalid/", link_cell="", persona=f"S-{j}{i:02}",
                label=f"旧稿安排{i}" if i >= n else title, reasons=[why],
                archived=i >= n or recent, recent=recent,
                checked_at_ms=int(now * 1000) - 600000,
                comment_count=[128, 36, 9, 1024][i % 4],
                work_state="processing" if j == 0 and i == 1 else "pending"))
        projects.append(summary.ProjectSnapshot(
            label=name, app_token="demo", table_id=tbl, total_rows=len(rows), todos=rows))
        stats.append(dict(label=name, table_id=tbl, pending=len(rows) - int(j == 0),
                          processing=int(j == 0), resolved=0, old=extra + int(j == 0)))
    overview = summary.Overview(projects=projects)
    payload = dict(
        todos=[panel._todo_json(t) for t in overview.todos()],
        archived_todos=[panel._todo_json(t) for t in overview.archived_todos()],
        work_stats=stats,
        projects=[dict(table_id=p.table_id, label=p.label, total_rows=p.total_rows)
                  for p in projects],
        reports=[], resolved=[], todos_hidden=0)
    html = panel_view.overview_page(
        overview=overview, error="", fetched_at=now, config=_config(),
        csrf="demo", resolvable=True, balances=[], runs=[])
    return html, payload


@unittest.skipUnless(HAVE_PLAYWRIGHT, "没装 playwright，跳过浏览器断言")
class TestMonitorDetailConsistency(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()

    def test_m1_to_m4_counts_selection_position_and_flat_controls(self):
        html, payload = _fixture()
        groups = [payload["todos"], payload["archived_todos"]]
        counts = [len(g) for g in groups] + [
            sum("有负面" in t["reasons"] for t in g) for g in groups]
        self.assertEqual(counts, [38, 200, 16, 101], "固定复现数据变了")

        errors = []

        def handle(route):
            path = urlsplit(route.request.url)
            if path.hostname != "demo.invalid":
                return route.abort()
            if route.request.method != "GET":
                errors.append("unexpected write attempt")
                return route.abort()
            if path.path == "/monitor":
                return route.fulfill(content_type="text/html; charset=utf-8", body=html)
            if path.path in panel_fonts.ROUTES:
                return route.fulfill(content_type="font/woff2",
                                     body=panel_fonts.ROUTES[path.path])
            return route.fulfill(json=payload if path.path == "/api/overview" else {})

        page = self.browser.new_page(
            viewport={"width": 1366, "height": 768}, locale="zh-CN",
            timezone_id="Asia/Shanghai", service_workers="block")
        self.addCleanup(page.close)
        page.route("**/*", handle)
        page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
        page.set_default_timeout(4000)
        with page.expect_response("**/api/overview"):
            page.goto("http://demo.invalid/monitor")
        page.evaluate("document.fonts.ready")

        def snapshot():
            page.wait_for_timeout(400)
            return page.evaluate("""()=>{
                const visible=e=>e.getClientRects().length>0;
                const all=s=>[...document.querySelectorAll(s)];
                const rows=all('#todos table.todos:not(.fold-t) tbody tr[data-rec]').filter(visible);
                const boxes=rows.map(t=>t.querySelector('.todoPick')).filter(Boolean);
                const header=all('.todoAll').find(visible);
                const count=e=>Number(e.querySelector('.cnt')?.textContent.trim());
                const tabs=all('#todos .tabs .tab');
                const active=tabs.find(e=>e.dataset.tab==='__all__');
                const flat=all('button,.seg,.seg-slide').filter(visible).filter(e=>{
                    const s=getComputedStyle(e);
                    return s.boxShadow!=='none'||s.backgroundImage.includes('gradient(');
                });
                return {rows:rows.length,selected:boxes.filter(x=>x.checked).length,
                    eligible:boxes.filter(x=>!x.classList.contains('solo')&&!x.disabled).length,
                    checked:header?.checked,partial:header?.indeterminate,
                    total:active?count(active):null,split:tabs.filter(e=>e!==active).map(count),
                    firstY:rows[0]?.getBoundingClientRect().top,
                    full:rows.filter(e=>{const r=e.getBoundingClientRect();return r.top>=0&&r.bottom<=innerHeight}).length,
                    raised:flat.length,pickN:Number(document.getElementById('pickN')?.innerText)};
            }""")

        m1 = snapshot()
        page.locator(".todoAll:visible").first.check()
        m2 = snapshot()
        page.locator('[data-cross-view="reason:有负面"]').click()
        m3 = snapshot()
        page.locator('[data-cross-view="all"]').click()
        m4 = snapshot()

        expected_split = [4, 9, 7, 5, 4, 3, 3, 2, 1]
        self.assertEqual(
            (m1["rows"], m1["total"], m1["selected"], m1["eligible"],
             m1["checked"], m1["partial"], m1["split"], m1["pickN"]),
            (38, 38, 0, 37, False, False, expected_split, 0), m1)
        self.assertEqual(
            (m2["rows"], m2["total"], m2["selected"], m2["eligible"],
             m2["checked"], m2["partial"], m2["split"], m2["pickN"]),
            (38, 38, 37, 37, True, False, expected_split, 37), m2)
        self.assertEqual(
            (m3["rows"], m3["total"], m3["selected"], m3["eligible"],
             m3["checked"], m3["partial"], m3["split"], m3["pickN"]),
            (16, 16, 16, 16, True, False, [2, 4, 3, 2, 2, 1, 1, 1, 0], 16), m3)
        self.assertEqual(
            (m4["rows"], m4["total"], m4["selected"], m4["eligible"],
             m4["checked"], m4["partial"], m4["split"], m4["pickN"]),
            (38, 38, 16, 37, False, True, expected_split, 16), m4)

        states = [m1, m2, m3, m4]
        self.assertTrue(all(s["firstY"] is not None and s["firstY"] <= 580 for s in states), states)
        self.assertTrue(all(s["full"] >= 3 for s in states), states)
        self.assertLessEqual(max(s["firstY"] for s in states) - min(s["firstY"] for s in states), 8)
        self.assertTrue(all(s["raised"] == 0 for s in states), states)
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
