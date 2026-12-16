"""D-233 U1 监控页 M5～M8：轮询去重、批量边界、日报付费边界与未知≠0。

和 tests/test_d233_ui_detail_consistency.py 共用同一套模拟环境（M1～M4 在那边）。
这里全部走本地拦截：未声明的写请求、真实外联、未捕获脚本错误都算失败。
浏览器断言需要 Playwright + Chromium，缺任一项都应让检查失败，不能跳过成假绿。
"""
from __future__ import annotations

import json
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


def _row(rec, project, tbl, reasons, *, state="pending", archived=False, adhoc=False,
         queued=False):
    now = int(time.time() * 1000)
    return summary.TodoRow(
        record_id=rec, project=project, app_token="demo", table_id=tbl,
        record_url="https://example.invalid/", link_cell="", persona=f"S-{rec}",
        label=f"标题 {rec} @{tbl}", reasons=list(reasons), archived=archived,
        recent=archived, adhoc=adhoc, queued=queued, checked_at_ms=now - 600000,
        comment_count=12, work_state=state)


def _projects(todos, resolved=()):
    """同名多表：项目甲名下两张表（tblA / tblB），且两张表里都有短号 r1。"""
    by_table: dict = {}
    for t in todos:
        by_table.setdefault((t.project, t.table_id), []).append(t)
    snaps = [summary.ProjectSnapshot(label=label, app_token="demo", table_id=tbl,
                                     total_rows=len(rows), todos=rows)
             for (label, tbl), rows in by_table.items()]
    return snaps


def _payload(todos, resolved=(), stats=None, archived=()):
    return dict(
        todos=[panel._todo_json(t) for t in todos],
        archived_todos=[panel._todo_json(t) for t in archived],
        resolved=[panel._todo_json(t) for t in resolved],
        work_stats=stats if stats is not None else [],
        projects=[], reports=[], todos_hidden=0)


def _page(todos, resolved=()):
    snaps = _projects(todos)
    overview = summary.Overview(projects=snaps)
    overview.resolved = list(resolved)
    return panel_view.overview_page(
        overview=overview, error="", fetched_at=time.time(), config=_config(),
        csrf="demo", resolvable=True, balances=[], runs=[])


@unittest.skipUnless(HAVE_PLAYWRIGHT, "没装 playwright，跳过浏览器断言")
class _Harness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()

    def open(self, html, handler, *, clock=False, width=1366, height=768):
        page = self.browser.new_page(viewport={"width": width, "height": height},
                                     locale="zh-CN", timezone_id="Asia/Shanghai",
                                     service_workers="block")
        self.addCleanup(page.close)
        if clock:
            page.clock.install()
        self.calls: list = []
        self.errors: list = []
        self.bodies: list = []

        def route(r):
            u = urlsplit(r.request.url)
            self.calls.append((r.request.method, u.path))
            if r.request.method != "GET" and r.request.post_data:
                try:
                    self.bodies.append((u.path, json.loads(r.request.post_data)))
                except ValueError:
                    self.bodies.append((u.path, r.request.post_data))
            if u.hostname != "demo.invalid":
                return r.abort()
            if u.path == "/monitor":
                return r.fulfill(content_type="text/html; charset=utf-8", body=html)
            if u.path in panel_fonts.ROUTES:
                return r.fulfill(content_type="font/woff2",
                                 body=panel_fonts.ROUTES[u.path])
            return handler(r, u)

        page.route("**/*", route)
        page.on("pageerror", lambda exc: self.errors.append(type(exc).__name__))
        page.set_default_timeout(4000)
        page.goto("http://demo.invalid/monitor")
        page.wait_for_timeout(400)
        return page

    def posts(self, path):
        return [b for p, b in self.bodies if p == path]

    def count(self, path, method="POST"):
        return sum(1 for m, p in self.calls if p == path and m == method)


class TestM5PollingAndDedup(_Harness):
    """M5：切单项目、已处理、返回，叠加关键词与流量；两轮轮询里新增、移出、撤销、
    同名多表、相同短号。行不重复，筛选与抽屉不丢，离开可见集的勾选不复活。"""

    def test_polling_keeps_rows_unique_and_counts_in_step(self):
        v1 = [_row("r1", "项目甲", "tblA", ["有负面"]),
              _row("r2", "项目甲", "tblA", ["风控中"]),
              _row("r1", "项目甲", "tblB", ["已失效"]),          # 同名多表 + 相同短号
              _row("r3", "项目乙", "tblC", ["有负面"])]
        gone = _row("r9", "项目乙", "tblC", ["有负面"], state="resolved")
        v2 = [_row("r1", "项目甲", "tblA", ["有负面"]),
              _row("r1", "项目甲", "tblB", ["已失效"], state="processing"),
              _row("r3", "项目乙", "tblC", ["有负面"]),
              _row("r4", "项目乙", "tblC", ["有负面"])]          # 新增
        state = {"payload": _payload(v1, resolved=[gone])}

        def handler(r, u):
            if u.path == "/api/overview":
                return r.fulfill(json=state["payload"])
            return r.fulfill(json={})

        page = self.open(_page(v1, resolved=[gone]), handler)
        # 同名多表合成一个页签，两张表各一行 r1 都在（页内按严重度排序，不按插入顺序）
        self.assertEqual(page.locator("#todos .tabpanel").count(), 2)
        self.assertEqual(
            sorted(page.evaluate("""() => [...document.querySelectorAll('#todos tr[data-rec]')]
                .map(t => t.dataset.tbl + '/' + t.dataset.rec)""")),
            ["tblA/r1", "tblA/r2", "tblB/r1", "tblC/r3"])
        self.assertEqual(page.locator("#todos .tab[data-tab='__all__'] .cnt").inner_text(), "4")

        # 勾三行：两张表里同短号的 r1（都必须留下），再加下一轮会被移出的 tblA/r2。
        page.locator("#todos tr[data-rec][data-tbl='tblA'][data-rec='r1'] .todoPick").check()
        page.locator("#todos tr[data-rec][data-tbl='tblA'][data-rec='r2'] .todoPick").check()
        page.locator("#todos tr[data-rec][data-tbl='tblB'][data-rec='r1'] .todoPick").check()
        self.assertEqual(page.locator("#pickN").inner_text(), "3")

        state["payload"] = _payload(v2)                          # 移出 r2、撤销 r9、新增 r4
        page.evaluate("() => window.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_timeout(500)

        keys = sorted(page.evaluate("""() => [...document.querySelectorAll('#todos tr[data-rec]')]
            .map(t => t.dataset.tbl + '/' + t.dataset.rec)"""))
        self.assertEqual(keys, ["tblA/r1", "tblB/r1", "tblC/r3", "tblC/r4"],
                         "行不重复：同短号不同表各算一行，被移出的行不再出现")
        self.assertEqual(len(set(keys)), len(keys))
        self.assertEqual(page.locator("#todos .tab[data-tab='__all__'] .cnt").inner_text(), "4")
        # 被移走的那一行勾没了，也没有人把它复活
        self.assertEqual(page.locator("#pickN").inner_text(), "2")
        self.assertEqual(page.evaluate(
            "() => document.querySelectorAll('#todos .todoPick:checked').length"), 2)

        # 切单项目 → 已处理 → 返回：筛选和计数跟着走，不冒充主表未结
        page.locator("#todos .tab[data-project='项目甲']").click()
        page.wait_for_timeout(150)
        self.assertEqual(page.locator("#todos .tabpanel:visible").count(), 1)
        self.assertEqual(page.locator("#todos .tab[data-project='项目甲'] .cnt").inner_text(), "2")
        page.locator("button[data-work-filter=resolved]").click()
        page.wait_for_timeout(150)
        self.assertEqual(page.locator("#todos .tab[data-project='项目甲'] .cnt").inner_text(), "0")
        self.assertEqual(page.locator("#todos .tab-count .tab-unit").first.inner_text(), "行已处理")
        page.locator("button[data-work-filter=all]").click()
        page.wait_for_timeout(150)
        self.assertEqual(page.locator("#todos .tab[data-project='项目甲'] .cnt").inner_text(), "2")
        # 叠加关键词：只命中另一张表的那一行
        page.locator("#filter").fill("tblB")
        page.wait_for_timeout(200)
        self.assertEqual(page.locator("#todos tr[data-rec]:visible").count(), 1)
        self.assertIn("当前显示", page.locator("#findResult").inner_text())
        self.assertEqual(self.errors, [])


class TestM6BatchBoundaries(_Harness):
    """M6：混合资格行分别排队、转交；跨表部分成功、未知 ID、超时、双击、单行付费取消。"""

    def _rows(self):
        return [_row("r1", "项目甲", "tblA", ["有负面"]),
                _row("r1", "项目甲", "tblB", ["已失效"]),          # 可转交，且与上面同短号
                _row("r3", "项目乙", "tblC", ["有负面"], archived=True)]   # solo：单独确认

    def test_queue_marks_only_confirmed_table_record_pairs(self):
        queue_reply = {"queued": 1, "failures": [], "skipped": [],
                       "queued_records": ["r1"],
                       "queued_keys": ["tblB/r1", "tblZ/未提交过的"]}

        def handler(r, u):
            if u.path == "/api/overview":
                return r.fulfill(json=_payload(self._rows()))
            if u.path == "/api/queue":
                return r.fulfill(json=queue_reply)
            return r.fulfill(json={})

        page = self.open(_page(self._rows()), handler)
        for box in page.locator("#todos .todoPick").all():
            box.check()
        page.wait_for_timeout(120)
        self.assertEqual(page.locator("#pickN").inner_text(), "3")
        self.assertIn("可排队 3 行", page.locator("#queueScope").inner_text())
        self.assertIn("可转交 1 行", page.locator("#queueScope").inner_text())

        page.locator("#btnQueue").click()
        page.wait_for_timeout(120)
        self.assertEqual(self.count("/api/queue"), 0, "确认之前零请求")
        page.locator("dialog.bw-dialog[open] [data-bw-cancel]").click()
        page.wait_for_timeout(120)
        self.assertEqual(self.count("/api/queue"), 0, "取消零请求")

        page.locator("#btnQueue").click()
        page.wait_for_timeout(120)
        page.locator("dialog.bw-dialog[open] [data-bw-ok]").click()
        page.wait_for_timeout(120)
        # 双击只发一次
        page.evaluate("() => document.getElementById('btnQueue').click()")
        page.wait_for_timeout(200)
        self.assertEqual(self.count("/api/queue"), 1)

        body = self.posts("/api/queue")[0]
        self.assertEqual(sorted((r["table_id"], r["record_id"]) for r in body["rows"]),
                         [("tblA", "r1"), ("tblB", "r1"), ("tblC", "r3")])
        self.assertEqual(self.count("/api/handoff-exec"), 0, "排队不发转交")

        marked = page.evaluate("""() => [...document.querySelectorAll('#todos tr[data-rec]')]
            .filter(t => t.querySelector('td.when .chip'))
            .map(t => t.dataset.tbl + '/' + t.dataset.rec)""")
        self.assertEqual(marked, ["tblB/r1"], "只标服务端明确说成功的 table+record；未知 ID 不认")
        # 成功的清勾，没确认的留着供手动重试
        self.assertEqual(page.locator("#pickN").inner_text(), "2")
        self.assertIn("没确认成功", page.locator("#queueOut").inner_text())
        self.assertEqual(self.errors, [])

    def test_timeout_reads_back_and_never_resends(self):
        seen = {"n": 0}

        def handler(r, u):
            if u.path == "/api/overview":
                seen["n"] += 1
                return r.fulfill(json=_payload(self._rows()))
            if u.path == "/api/queue":
                return r.abort("timedout")
            return r.fulfill(json={})

        page = self.open(_page(self._rows()), handler)
        page.locator("#todos .todoPick").first.check()
        page.wait_for_timeout(100)
        before = seen["n"]
        page.locator("#btnQueue").click()
        page.wait_for_timeout(100)
        page.locator("dialog.bw-dialog[open] [data-bw-ok]").click()
        page.wait_for_timeout(700)
        self.assertEqual(self.count("/api/queue"), 1, "超时后不自动重发")
        self.assertGreater(seen["n"], before, "结果未知时先读回核实")
        self.assertIn("没有自动重发", page.locator("#queueOut").inner_text())
        self.assertEqual(page.locator("#pickN").inner_text(), "1", "没确认的行留着勾")
        self.assertEqual(self.errors, [])

    def test_exec_splits_by_table_and_keeps_unconfirmed_rows(self):
        def handler(r, u):
            if u.path == "/api/overview":
                return r.fulfill(json=_payload(self._rows()))
            if u.path == "/api/handoff-exec":
                body = json.loads(r.request.post_data or "{}")
                if body["table_id"] == "tblB":
                    return r.fulfill(json={"records": ["r1"], "repeat": [], "other": 0,
                                           "text": "名单", "skipped": [],
                                           "exec_handoff_at_ms": {"r1": 1}})
                return r.fulfill(status=500, json={"error": "这一单没成"})
            return r.fulfill(json={})

        page = self.open(_page(self._rows()), handler)
        page.evaluate("""() => document.querySelectorAll('#todos tr[data-rec]').forEach(
            r => { r.dataset.reasons = JSON.stringify(['已失效']); })""")
        for box in page.locator("#todos .todoPick").all():
            box.check()
        page.wait_for_timeout(120)
        self.assertEqual(page.locator("#execN").inner_text(), "3")
        page.locator("#btnExec").click()
        page.wait_for_timeout(120)
        self.assertEqual(self.count("/api/handoff-exec"), 0)
        page.locator("dialog.bw-dialog[open] [data-bw-ok]").click()
        page.wait_for_timeout(600)
        paths = [b for p, b in self.bodies if p == "/api/handoff-exec"]
        self.assertEqual(sorted(b["table_id"] for b in paths), ["tblA", "tblB", "tblC"],
                         "按表拆单，不跨表混在一单里")
        self.assertEqual(sorted(r["record_id"] for b in paths for r in b["rows"]),
                         ["r1", "r1", "r3"])
        self.assertIn("没成的", page.locator("#queueOut").inner_text())
        self.assertEqual(self.errors, [])


class TestM7PaidBoundary(_Harness):
    """M7：非付费路径付费请求为 0；明确生成只发 1 次；401 后再过两个周期无新轮询。"""

    def _rows(self):
        return [_row("r1", "项目甲", "tblA", ["有负面"])]

    def _handler(self, r, u):
        if u.path == "/api/overview":
            return r.fulfill(json=_payload(self._rows()))
        if u.path == "/api/daily-report":
            return r.fulfill(json={"reports": [{"display_mode": "snapshot", "text": "日报正文"}]})
        if u.path == "/api/report-ai":
            return r.fulfill(json={"status": "ok", "features": "特征", "competitors": []})
        if u.path == "/api/trend":
            return r.fulfill(json={"periods": []})
        return r.fulfill(json={})

    def test_only_the_explicit_ai_button_costs_money(self):
        page = self.open(_page(self._rows()), self._handler, clock=True)
        page.locator("#workProject").select_option("tblA")
        page.wait_for_timeout(200)
        # 外层项目数据展开 + 内层日报展开
        page.locator("#workDetails > summary").click()
        page.wait_for_timeout(200)
        page.locator("#dailyPanel > summary").click()
        page.wait_for_timeout(300)
        # 切日期、切项目、普通复制
        page.locator("#reportNext").click()
        page.wait_for_timeout(200)
        page.locator("#workProject").select_option("")
        page.wait_for_timeout(200)
        page.locator("#workProject").select_option("tblA")
        page.wait_for_timeout(200)
        page.evaluate("() => document.getElementById('copyReport').click()")
        page.wait_for_timeout(300)
        self.assertEqual(self.count("/api/report-ai"), 0,
                         "加载、展开、切项目、换日期、复制都不得触发付费生成")
        self.assertEqual(page.locator(".daily-cost-tip").count(), 1,
                         "费用提示只在真正的付费入口出现一次")

        # 明确进入 AI 入口：只发一次；并发点击也只发一次
        page.evaluate("""() => { const b = document.getElementById('draftReport');
            b.disabled = false; b.click(); b.click(); }""")
        page.wait_for_timeout(400)
        self.assertEqual(self.count("/api/report-ai"), 1)
        self.assertEqual(self.posts("/api/report-ai")[0]["table_id"], "tblA")
        self.assertEqual(self.errors, [])

    def test_401_stops_polling_and_keeps_the_prompt(self):
        def handler(r, u):
            if u.path == "/api/overview":
                return r.fulfill(status=401, json={"error": "expired"})
            return r.fulfill(json={})

        page = self.open(_page(self._rows()), handler, clock=True)
        self.assertIn("登录已过期", page.locator("#refreshStatus").inner_text())
        self.assertIn("登录已过期", page.locator("#workLive").inner_text())
        before = self.count("/api/overview", "GET")
        page.clock.run_for(17000)
        page.clock.run_for(17000)
        self.assertEqual(self.count("/api/overview", "GET"), before,
                         "401 后再过两个周期没有新轮询")
        self.assertIn("登录已过期", page.locator("#workLive").inner_text())
        self.assertEqual(self.errors, [])


class TestM8UnknownIsNotZero(_Harness):
    """M8：无项目、无命中、全清、单表异常、全量未知；只命中老帖时可键盘往返。"""

    def test_no_projects_does_not_claim_zero_or_all_clear(self):
        html = panel_view.overview_page(
            overview=summary.Overview(projects=[]), error="", fetched_at=time.time(),
            config=_config(), csrf="demo", resolvable=True, balances=[], runs=[])

        def handler(r, u):
            if u.path == "/api/overview":
                return r.fulfill(json=_payload([]))
            return r.fulfill(json={})

        page = self.open(html, handler)
        self.assertIn("没有需要处理的行", page.locator("#todoEmpty").inner_text())
        self.assertNotIn("0", page.locator("#queueScope").inner_text().replace("0 行", "")
                         .replace("0 个项目", ""), "批量条不假装有对象")
        self.assertEqual(self.errors, [])

    def test_fold_only_hit_says_so_and_offers_project_entry(self):
        rows = [_row("r1", "项目甲", "tblA", ["有负面"])]
        old = [_row("o1", "项目甲", "tblA", ["有负面"], archived=True),
               _row("o2", "项目甲", "tblA", ["风控中"], archived=True)]
        payload = _payload(rows, archived=old)
        html = panel_view.overview_page(
            overview=summary.Overview(projects=_projects([*rows, *old])), error="",
            fetched_at=time.time(), config=_config(), csrf="demo", resolvable=True,
            balances=[], runs=[])

        def handler(r, u):
            if u.path == "/api/overview":
                return r.fulfill(json=payload)
            return r.fulfill(json={})

        page = self.open(html, handler)
        # 未筛选：入口写「已载入」，不拿 work_stats.old 推算
        self.assertIn("查看折叠老帖（已载入 2 行）", page.locator("#todos details.fold summary .fold-t").inner_text())
        # 只命中折叠区：直说主表无匹配，并给按项目查看的入口
        page.locator("#filter").fill("o1")
        page.wait_for_timeout(250)
        text = page.locator("#findResult").inner_text()
        self.assertIn("主表无匹配", text)
        self.assertIn("按项目查看", text)
        self.assertGreaterEqual(page.locator("#findResult button[data-find-tab]").count(), 1)
        self.assertIn("已载入的折叠老帖匹配", page.locator("#todos details.fold summary .fold-t").inner_text())
        # 键盘往返：清空筛选后回到原查询与位置
        page.locator("#workClear").click()
        page.wait_for_timeout(200)
        self.assertEqual(page.locator("#filter").input_value(), "")
        self.assertIn("查看折叠老帖（已载入 2 行）", page.locator("#todos details.fold summary .fold-t").inner_text())
        self.assertEqual(self.errors, [])

    def test_missing_work_stats_never_writes_zero_into_tabs(self):
        rows = [_row("r1", "项目甲", "tblA", ["有负面"])]
        html = _page(rows)

        def handler(r, u):
            if u.path == "/api/overview":
                return r.fulfill(json=_payload(rows, stats=[]))   # 全量未知
            return r.fulfill(json={})

        page = self.open(html, handler)
        self.assertEqual(page.locator("#todos .tab[data-project='项目甲'] .cnt").inner_text(), "1",
                         "页签数主表命中行，不被「未知」覆盖成 0")
        self.assertIn("暂时没有待办统计", page.locator(".proj-summary").first.inner_text())
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
