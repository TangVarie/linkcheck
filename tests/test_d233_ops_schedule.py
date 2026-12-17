"""D-233 U2 运营页日程、状态与幂等刷新（验收 O1、O2）。

覆盖：
* 记录行和项目头带结构化 data 属性（不解析 .mn-line 文案猜状态）；
* applyRegions 整包校验（项目 / 响应版本）→ 全部有效区域替换后每轮只调一次 window.bwRefreshOpsSchedule()；
* 双周网格（>900px 七列两行零间距共享细线）、紧凑日期清单、另 N 项展开收起回焦点、
  弹层锚点（event.currentTarget + data-day、距按钮 ≤12px、视口内距 8px）、Enter/空格/Esc；
* 月历补位 .is-pad 透明不可聚焦、真实空日 .is-quiet 留线/日期/新增；
* 同一批数据重画日程与 #opsStatusTable，保留 viewMode / rangeStart / monthAnchor / 展开日 / 折叠 / 草稿 / 焦点；
* 已保存但重绘失败 → 「已保存，日程未更新」+ 只给「重新读取」，零写请求。

浏览器断言依赖 Playwright + Chromium，缺失时跳过。
"""
from __future__ import annotations

import datetime
import json
import shutil
import unittest
from urllib.parse import urlsplit

from xhsearch import ops_view, panel_view

try:
    from playwright.sync_api import sync_playwright
    HAVE_PLAYWRIGHT = True
except Exception:  # noqa: BLE001
    HAVE_PLAYWRIGHT = False


def _sched_fn() -> str:
    start = panel_view._TIP_SCRIPT.index("function bwEnhanceOpsSchedule(")
    end = panel_view._TIP_SCRIPT.index("function bwEnhanceOps(", start)
    return panel_view._TIP_SCRIPT[start:end]


def _regions_fn() -> str:
    script = ops_view._OPS_SCRIPT
    start = script.index("function applyRegions(")
    end = script.index("function setBusy(", start)
    return script[start:end]


class TestStructuredAttributes(unittest.TestCase):
    """U2 第 5 条：缺字段就在原局部模板补转义后的 data 属性。"""

    def test_rows_carry_structured_day_text_and_record(self):
        from tests.test_ops import NOW_MS, ROWS, TODAY, page
        html = page()
        self.assertIn("data-ops-row=node data-ops-record='recN1' data-ops-day='2026-12-13' "
                      "data-ops-text='示例节点一'", html)
        self.assertIn("data-ops-row=metric", html)
        self.assertIn("data-ops-day='2026-12-31'", html)
        self.assertIn("data-ops-target='10篇'", html)
        self.assertIn("data-ops-row=files", html)
        self.assertIn("data-ops-kind='方向'", html)
        # 局部刷新用的同一套模板也带这些属性
        from xhsearch import project_notes as pn
        from tests.test_ops import snap
        notes = pn.sheet(snap(ROWS).rows, ["DEMO_phase1", "DEMO_phase2", "DEMO2-a"], TODAY).notes
        part = ops_view.rows_html("DEMO", "node", notes, TODAY)
        self.assertIn("data-ops-row=node", part)
        self.assertIn("data-ops-day='2026-12-13'", part)
        self.assertEqual(NOW_MS > 0, True)

    def test_project_head_carries_structured_card_state(self):
        from tests.test_ops import READY, page
        html = page(desk={"DEMO": READY, "DEMO2": READY})
        self.assertIn("data-ops-state data-ops-linked='1' data-card-status='ready' data-card-version='3'", html)
        # 没对上写作台代号的项目：结构化地写着 unlinked
        from tests.test_ops import ops_desk
        off = page(desk={"DEMO": READY, "DEMO2": ops_desk.DeskStatus(ok=True, in_brief=True, projects=())})
        self.assertIn("data-card-status='none'", off)

    def test_schedule_reads_structured_data_not_mn_line_text(self):
        fn = _sched_fn()
        for bad in ('querySelectorAll(".mn-line")', "querySelector(\".mn-line\")", "还没对上", "没对上写作台"):
            self.assertNotIn(bad, fn, "日程面板不得再解析 .mn-line 文案猜状态")
        for need in ("data-ops-row", "data-ops-state", "data-card-status", "data-card-version",
                     "data-ops-kind", "bwRefreshOpsSchedule"):
            self.assertIn(need, fn)
        # 纯前端：不发请求
        self.assertNotIn("fetch(", fn)

    def test_cols_scoped_narrow_fix(self):
        css = panel_view._STYLE
        self.assertIn(".ops-cols .tablewrap table{min-width:0}", css)
        self.assertIn("@container (max-width:720px)", css)
        self.assertIn("content:attr(data-label)", css)
        self.assertIn(".ops-col>.share:first-child,.ops-col>.fold.plain:first-child{margin-top:0}", css)
        self.assertIn("align-items:start", css)


@unittest.skipUnless(shutil.which("node"), "没装 node")
class TestApplyRegionsPackage(unittest.TestCase):
    """U2 第 5 条：先整包校验项目和响应版本，全部有效替换后每轮只调一次刷新。"""

    HARNESS = r"""
    function El(tag, cls){ this.tagName = String(tag).toUpperCase(); this.className = cls || "";
      this.children = []; this.parentNode = null; this.attrs = {}; this.innerHTML = ""; }
    El.prototype.appendChild = function(c){ if (c.parentNode) c.parentNode.removeChild(c);
      c.parentNode = this; this.children.push(c); return c; };
    El.prototype.removeChild = function(c){ var i = this.children.indexOf(c);
      if (i >= 0) { this.children.splice(i, 1); c.parentNode = null; } return c; };
    El.prototype.insertBefore = function(c, ref){ if (c.parentNode) c.parentNode.removeChild(c);
      var i = this.children.indexOf(ref); if (i < 0) i = this.children.length;
      c.parentNode = this; this.children.splice(i, 0, c); return c; };
    Object.defineProperty(El.prototype, "nextSibling", {get: function(){
      if (!this.parentNode) return null; var a = this.parentNode.children; return a[a.indexOf(this) + 1] || null; }});
    Object.defineProperty(El.prototype, "firstChild", {get: function(){ return this.children[0] || null; }});
    El.prototype.setAttribute = function(k, v){ this.attrs[k] = String(v); };
    El.prototype.getAttribute = function(k){ return k in this.attrs ? this.attrs[k] : null; };
    El.prototype.querySelector = function(sel){ return (this.holders && this.holders[sel]) || null; };
    var say = new El("p", "out"); say.id = "say-DEMO";
    var oldHead = new El("div", "head old-head"); oldHead.textContent = "旧头";
    var share = new El("div", "share"); share.textContent = "节点";
    var box = new El("div", "addbox");
    box.appendChild(say); box.appendChild(oldHead); box.appendChild(share);
    var nodeHolder = new El("div"); nodeHolder.innerHTML = "旧节点";
    var metricHolder = new El("div"); metricHolder.innerHTML = "旧指标";
    box.holders = {"[data-ops-rows=node]": nodeHolder, "[data-ops-rows=metric]": metricHolder};
    box._versions = {"DEMO_示例项目": 3};
    var unlinked = new El("div"); unlinked.innerHTML = "旧提示";
    var document = { createElement: function(){ var n = new El("div");
      Object.defineProperty(n, "innerHTML", {set: function(v){ this.children = [];
        var c = new El("p", "new-head"); c.textContent = String(v); this.appendChild(c); }});
      return n; } };
    function byId(id){ if (id === "opsUnlinked") return unlinked;
      if (id === "say-DEMO") return say; return null; }
    function boxByCode(code){ return code === "DEMO" ? box : null; }
    function boxVersions(b){ return b._versions || {}; }
    function bindRoot(){}
    function snapshotEditStates(){ return {}; }
    function restoreEditStates(){}
    var refreshCalls = 0;
    var window = {bwRefreshOpsSchedule: function(){ refreshCalls += 1; return true; }};
    __FN__
    function canApplySlot(target, rev, seq, instance){
      if (!slotAccepts(target, rev, seq, instance)) return false;
      instance = instance || "";
      if ((target._opsInstance || "") !== instance) { target._opsInstance = instance; target._opsRev = undefined; }
      if (typeof rev === "number") target._opsRev = rev;
      if (typeof seq === "number" && (typeof target._opsSeq !== "number" || seq > target._opsSeq)) target._opsSeq = seq;
      return true;
    }
    function canApplyHead(b, regions, rev, seq, meta){
      if (!headAccepts(b, regions, rev, seq, meta)) return false;
      b._headSlot = b._headSlot || {};
      canApplySlot(b._headSlot, rev, seq, regions.instance);
      b._headApplied = (b._headApplied || 0) + 1;
      var incoming = regions.desk_versions || {};
      for (var k in incoming) b._versions[k] = Math.max(b._versions[k] || 0, incoming[k]);
      return true;
    }
    var out = {};
    out.ok1 = applyRegions({code: "DEMO", revision: 5, instance: "a",
      rows: {node: "新节点", metric: "新指标"}, head: "新头"}, null, 1, {});
    out.after1 = {node: nodeHolder.innerHTML, metric: metricHolder.innerHTML, refresh: refreshCalls,
      head: box.children.map(function(c){ return c.className || c.tagName; }).join("|")};
    // 旧响应（revision 回退）晚到：整包一个格子都不落地，也不重画
    out.ok2 = applyRegions({code: "DEMO", revision: 3, instance: "a",
      rows: {node: "过期节点", metric: "过期指标"}, head: "过期头"}, null, 2, {});
    out.after2 = {node: nodeHolder.innerHTML, metric: metricHolder.innerHTML, refresh: refreshCalls,
      head: box.children.map(function(c){ return c.className || c.tagName; }).join("|")};
    // 项目不在（换了代号 / 切了范围）：整包不落地
    out.ok3 = applyRegions({code: "GONE", revision: 9, instance: "a", rows: {node: "别人的"}}, null, 3, {});
    // 目标区域不在（这一包带了一个页面没有的小节）：整包不落地
    out.ok4 = applyRegions({code: "DEMO", revision: 9, instance: "a",
      rows: {node: "新节点二", finding: "没有这个小节"}}, null, 4, {});
    out.after4 = {node: nodeHolder.innerHTML, metric: metricHolder.innerHTML, refresh: refreshCalls};
    // 内容版本回退只拦头：行的正常局部刷新照常生效，日程照样只重画一次
    out.ok5 = applyRegions({code: "DEMO", revision: 10, instance: "a",
      desk_versions: {"DEMO_示例项目": 1}, head: "旧版头",
      rows: {node: "新节点三"}}, null, 5, {});
    out.after5 = {node: nodeHolder.innerHTML, refresh: refreshCalls,
      head: box.children.map(function(c){ return c.className || c.tagName; }).join("|")};
    out.final = refreshCalls;
    console.log(JSON.stringify(out));
    """

    def _run(self):
        from tests import run_node_program
        program = self.HARNESS.replace("__FN__", _regions_fn())
        return json.loads(run_node_program(program).stdout)

    def test_whole_package_validation_then_single_idempotent_refresh(self):
        got = self._run()
        self.assertTrue(got["ok1"], got)
        self.assertEqual(got["after1"]["node"], "新节点")
        self.assertEqual(got["after1"]["metric"], "新指标")
        self.assertEqual(got["after1"]["refresh"], 1, "每轮只调一次 window.bwRefreshOpsSchedule()")
        self.assertIn("new-head", got["after1"]["head"])
        # 旧响应不覆盖
        self.assertFalse(got["ok2"], got)
        self.assertEqual(got["after2"]["node"], "新节点")
        self.assertEqual(got["after2"]["metric"], "新指标")
        self.assertEqual(got["after2"]["refresh"], 1, "被拦下的旧包不重画日程")
        self.assertNotIn("过期头", got["after2"]["head"])
        # 项目不在 / 区域不在：整包不落地
        self.assertFalse(got["ok3"], got)
        self.assertFalse(got["ok4"], got)
        self.assertEqual(got["after4"]["node"], "新节点")
        self.assertEqual(got["after4"]["metric"], "新指标")
        self.assertEqual(got["after4"]["refresh"], 1)
        # 内容版本回退只拦头，行照常生效，仍然只重画一次
        self.assertTrue(got["ok5"], got)
        self.assertEqual(got["after5"]["node"], "新节点三")
        self.assertEqual(got["after5"]["refresh"], 2)
        self.assertNotIn("旧版头", got["after5"]["head"])
        self.assertEqual(got["final"], 2)

    def test_regions_source_keeps_pure_checks_and_single_call(self):
        fn = _regions_fn()
        self.assertIn("function slotAccepts(", fn)
        self.assertIn("function headAccepts(", fn)
        self.assertIn("function scheduleRefreshOnce(", fn)
        self.assertIn("window.bwRefreshOpsSchedule", fn)
        self.assertIn('cls.indexOf(" fold ") >= 0', fn)


def _today():
    return (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=8)).date()


def _ops_html(rows):
    from tests.test_ops import READY, FakeFeed, LABELS, NOW_MS, snap
    feed = FakeFeed(snap(rows), base=True)
    return ops_view.page(notes=feed.notes_view(), manual=feed.view(), labels=LABELS,
                         closed=[], now_ms=NOW_MS, desk={"DEMO": READY, "DEMO2": READY}, csrf="tok")


def _fixture_rows(today):
    from tests.test_ops import row
    tp1 = (today + datetime.timedelta(days=1)).isoformat()
    tm1 = (today - datetime.timedelta(days=1)).isoformat()
    tp3 = (today + datetime.timedelta(days=3)).isoformat()
    rows = [
        row("recN1", tp1, "DEMO", "节点", "今天加一节点"),
        row("recN2", tm1, "DEMO", "节点", "往期节点"),
        row("recM1", tp3, "DEMO", "指标", "爆贴", target="10篇"),
        row("recM2", tp1, "DEMO2", "指标", "篇数", target="5篇"),
        row("recF1", tp1, "DEMO", "方向", "主推方向", files=[]),
        row("recK1", tm1, "DEMO2", "方向", "旧方向", files=[]),
    ]
    # 单日 5 项（另 3 项）
    for i in range(3):
        rows.append(row(f"recX{i}", tp1, "DEMO", "节点", f"同日第 {i} 项"))
    return rows, tp1, tm1, tp3


def _side_warn_fn() -> str:
    script = ops_view._OPS_SCRIPT
    start = script.index("var OPS_SIDE_WARN")
    end = script.index("function opsSideIcon(", start)
    return script[start:end]


class TestSideWarnStatic(unittest.TestCase):
    """D-234：侧栏「!」只读项目头的 data-ops-link，不再扫 .ops-project 的文案；「!」带读屏能念的说明。"""

    def test_side_warn_reads_the_attribute_not_the_text(self):
        fn = _side_warn_fn()
        self.assertIn('getAttribute("data-ops-link")', fn)
        self.assertIn('querySelector("[data-ops-state]")', fn)
        for bad in ("textContent ||", ".ops-project", '"还没对上" +'):
            self.assertNotIn(bad, fn)
        self.assertNotIn("opsIsUnlinked", ops_view._OPS_SCRIPT)

    def test_warn_and_draft_sit_together_on_the_right(self):
        """buildOpsSide 先放「!」再放「未存」：相邻选择器照这个顺序写，两个都在时挨着靠右，不各占一个 auto 外边距；
        空着的那个不占位（不然只有一个时也离右边一截）。"""
        css = panel_view._STYLE
        self.assertIn(".side-warn:not(:empty) + .side-draft{margin-left:4px}", css)
        self.assertIn(".side-warn:empty,.side-draft:empty{display:none}", css)
        self.assertNotIn(".side-draft + .side-warn", css)
        script = ops_view._OPS_SCRIPT
        self.assertLess(script.index('w.className = "side-warn"'), script.index('d.className = "side-draft"'))


@unittest.skipUnless(shutil.which("node"), "没装 node")
class TestSideWarnScript(unittest.TestCase):
    """真跑 setSideWarn（假 DOM，页面是真渲染出来的）：四种 data-ops-link 各亮不亮，和页头提示卡一个口径。"""

    def _run(self, html):
        from tests import run_node_program
        from tests.test_ops_ai import DOM, tree_of
        script = (_side_warn_fn()
                  + "\nfunction boxByCode(code){ return qa(\"[data-code]\").filter(function(b){"
                    " return b.getAttribute(\"data-code\") === code; })[0] || null; }\n")
        steps = """
        report.side = {};
        qa("[data-code]").forEach(function(b){
          var code = b.getAttribute("data-code"), w = document.createElement("span");
          setSideWarn(w, code);
          var first = {text: w.textContent, title: w.getAttribute("title"), label: w.getAttribute("aria-label")};
          // 同一个元素再刷一次成「对上了」：说明一起摘掉。
          var st = q("[data-ops-state]", b); st.setAttribute("data-ops-link", "ok");
          setSideWarn(w, code);
          report.side[code] = {first: first, cleared: [w.textContent, w.getAttribute("title"), w.getAttribute("aria-label")]};
        });
        """
        program = (DOM.replace("__SCRIPT__", script).replace("__STEPS__", steps)
                   .replace("__REPLIES__", "[]").replace("__STORED__", "{}")
                   .replace("__TREE__", json.dumps(tree_of(html), ensure_ascii=False)))
        got = json.loads(run_node_program(program).stdout.strip().splitlines()[-1])
        self.assertNotIn("crash", got, got.get("crash"))
        return got["side"]

    def test_each_link_state(self):
        from tests.test_ops import CN_ROWS, cn_page, row
        # DEMO 对上了，可它的文件说明里正好写着「还没对上写作台代号」：老的扫文案会误亮「!」。
        rows = CN_ROWS + [row("recC9", "2026-12-08", "DEMO", "知识", "还没对上写作台代号那会儿的旧资料")]
        html = cn_page(mapping={"示例乐园第一期": "SLLY", "DEMOX第二期": "GONE"}, rows=rows)
        self.assertIn("还没对上写作台代号那会儿的旧资料", html)
        side = self._run(html)
        self.assertEqual(side["DEMO"]["first"], {"text": "", "title": None, "label": None}, "ok：不亮")
        self.assertEqual(side["示例乐园第一期"]["first"]["text"], "")
        self.assertEqual(side["DEMOX第二期"]["first"],
                         {"text": "!", "title": "写作台的代号表里没有对上的那个代号",
                          "label": "写作台的代号表里没有对上的那个代号"}, "unlisted：提示卡算它，侧栏也亮")
        self.assertEqual(side["样例山庄"]["first"],
                         {"text": "!", "title": "还没对上写作台代号", "label": "还没对上写作台代号"})
        for code in ("DEMOX第二期", "样例山庄"):
            self.assertEqual(side[code]["cleared"], ["", None, None], "对上以后「!」和说明一起摘掉")

    def test_unread_code_list_keeps_the_old_rule(self):
        """这次没读到代号表（unread）：照旧，只有压根没对上的才亮。"""
        from tests.test_ops import cn_page
        side = self._run(cn_page(mapping={"示例乐园第一期": "SLLY"}, listed=None))
        self.assertEqual(side["示例乐园第一期"]["first"]["text"], "")
        self.assertEqual(side["DEMO"]["first"]["text"], "", "DEMO 本身是写作台那种代号，算对上")
        self.assertEqual(side["样例山庄"]["first"]["text"], "!")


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

    def _open(self, html, *, width=1366, height=768, add_reply=None):
        page = self.browser.new_page(viewport={"width": width, "height": height})
        calls = []
        errors = []

        def route(r):
            u = urlsplit(r.request.url)
            calls.append((r.request.method, u.path))
            if u.hostname != "demo.invalid":
                return r.abort()
            if u.path == "/ops":
                return r.fulfill(content_type="text/html; charset=utf-8", body=html)
            if u.path.startswith("/api/ops/"):
                body = add_reply(r.request) if add_reply else {"ok": True, "message": "记下了"}
                return r.fulfill(json=body)
            return r.fulfill(json={})

        page.route("**/*", route)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto("http://demo.invalid/ops", wait_until="load")
        page.wait_for_timeout(300)
        return page, calls, errors

    # ---------------- O1 ----------------

    def test_o1_grid_layout_and_items(self):
        today = _today()
        rows, tp1, tm1, tp3 = _fixture_rows(today)
        page, calls, errors = self._open(_ops_html(rows))
        self.addCleanup(page.close)
        self.assertEqual(errors, [])
        grid = page.locator("#opsSchedGrid")
        self.assertEqual(page.locator("#opsSchedGrid .ops-sched-day").count(), 14)
        self.assertEqual(page.locator(".ops-sched-day.past").count(), 2)
        self.assertEqual(page.locator(".ops-sched-day.today").count(), 1)
        self.assertGreaterEqual(page.locator(".ops-sched-day.soon").count(), 1)
        self.assertNotIn("逾期", page.locator("#opsSchedulePanel").inner_text())
        self.assertNotIn("超期", page.locator("#opsSchedulePanel").inner_text())
        # >900px：七列两行、零间距、不横滚
        self.assertEqual(page.evaluate(
            "getComputedStyle(document.getElementById('opsSchedGrid')).gridTemplateColumns.split(' ').length"), 7)
        self.assertEqual(page.evaluate(
            "getComputedStyle(document.getElementById('opsSchedGrid')).columnGap"), "0px")
        tops = page.evaluate(
            "Array.from(document.querySelectorAll('#opsSchedGrid .ops-sched-day'))"
            ".map(function(d){ return Math.round(d.getBoundingClientRect().top); })")
        self.assertEqual(len(set(tops[:7])), 1, tops)
        self.assertEqual(len(set(tops[7:])), 1, tops)
        self.assertGreater(tops[7], tops[0])
        self.assertLessEqual(page.evaluate(
            "document.getElementById('opsSchedGrid').scrollWidth - document.getElementById('opsSchedGrid').clientWidth"), 0)
        # 单元：最小宽 0、高 68、内距 8；新增按钮 28×28；没有整格淡化
        box = page.evaluate("""() => { const d = document.querySelector('#opsSchedGrid .ops-sched-day');
          const cs = getComputedStyle(d);
          return {minWidth: cs.minWidth, minHeight: cs.minHeight, padding: cs.paddingTop, opacity: cs.opacity,
                  today: getComputedStyle(document.querySelector('.ops-sched-day.today')).backgroundColor}; }""")
        self.assertEqual(box["minWidth"], "0px")
        self.assertEqual(box["minHeight"], "68px")
        self.assertEqual(box["padding"], "8px")
        self.assertEqual(box["opacity"], "1")
        self.assertNotEqual(box["today"], "rgba(0, 0, 0, 0)", "今天浅青底")
        add = page.locator("#opsSchedGrid .ops-sched-add").first.bounding_box()
        self.assertGreaterEqual(add["width"], 28)
        self.assertGreaterEqual(add["height"], 28)
        # 日期头子元素不出格、不重叠
        overlap = page.evaluate("""() => Array.from(document.querySelectorAll('#opsSchedGrid .ops-sched-day'))
          .map(function(d){ const c = d.getBoundingClientRect();
            const parts = Array.from(d.querySelectorAll('.ops-sched-day-head > *')).map(function(p){
              const r = p.getBoundingClientRect();
              return r.left >= c.left - 0.5 && r.right <= c.right + 0.5 && r.top >= c.top - 0.5 && r.bottom <= c.bottom + 0.5; });
            return parts.every(Boolean); })""")
        self.assertTrue(all(overlap), overlap)
        # 事项名在上、项目和类型在下
        order = page.evaluate("""() => { const b = document.querySelector('#opsSchedGrid .ops-sched-item');
          const kids = Array.from(b.children).map(function(c){ return c.className; });
          return kids; }""")
        self.assertEqual(order, ["ttl", "kind"], "事项名在上、项目类型在下")

    def test_o1_more_than_two_items_expands_and_returns_focus(self):
        today = _today()
        rows, tp1, tm1, tp3 = _fixture_rows(today)
        page, calls, errors = self._open(_ops_html(rows))
        self.addCleanup(page.close)
        self.assertEqual(errors, [])
        day = page.locator(f"#opsSchedGrid .ops-sched-day[data-day='{tp1}']")
        self.assertEqual(day.locator(".ops-sched-item").count(), 2)
        more = day.locator(".ops-sched-more")
        self.assertEqual(more.inner_text().strip(), "另 3 项")
        self.assertEqual(more.get_attribute("aria-expanded"), "false")
        more.click()
        page.wait_for_timeout(60)
        self.assertEqual(page.locator(f"#opsSchedGrid .ops-sched-day[data-day='{tp1}'] .ops-sched-item").count(), 5)
        self.assertEqual(page.locator(f"#opsSchedGrid .ops-sched-day[data-day='{tp1}'] .ops-sched-more")
                         .get_attribute("aria-expanded"), "true")
        # 展开后每项可定位
        page.locator(f"#opsSchedGrid .ops-sched-day[data-day='{tp1}'] .ops-sched-item").nth(4).click()
        page.wait_for_timeout(120)
        self.assertGreaterEqual(page.locator(".ops-sched-hit").count(), 1)
        # 收起回到触发处
        page.locator(f"#opsSchedGrid .ops-sched-day[data-day='{tp1}'] .ops-sched-more").click()
        page.wait_for_timeout(60)
        self.assertEqual(page.locator(f"#opsSchedGrid .ops-sched-day[data-day='{tp1}'] .ops-sched-item").count(), 2)
        focused = page.evaluate("""() => { const a = document.activeElement;
          return a ? (a.getAttribute('data-sched-more') || a.className) : ''; }""")
        self.assertEqual(focused, tp1, "收起后焦点回到「另 N 项」")

    def test_o1_picker_anchor_uses_the_clicked_button(self):
        today = _today()
        rows, tp1, tm1, tp3 = _fixture_rows(today)
        page, calls, errors = self._open(_ops_html(rows))
        self.addCleanup(page.close)
        self.assertEqual(errors, [])
        days = page.evaluate("Array.from(document.querySelectorAll('#opsSchedGrid .ops-sched-day'))"
                             ".map(function(d){ return d.getAttribute('data-day'); })")
        for pick in (days[0], days[7], days[13]):
            btn = page.locator(f"#opsSchedGrid .ops-sched-add[data-day='{pick}']")
            btn.click()
            page.wait_for_timeout(80)
            picker = page.locator(".ops-sched-picker")
            self.assertEqual(picker.count(), 1)
            self.assertIn(pick, picker.inner_text())
            got = page.evaluate("""() => { const b = document.querySelector('#opsSchedGrid .ops-sched-add[data-day="%s"]');
              const p = document.querySelector('.ops-sched-picker');
              const br = b.getBoundingClientRect(), pr = p.getBoundingClientRect();
              return {gap: Math.max(pr.top - br.bottom, br.top - pr.bottom), left: pr.left, right: pr.right,
                      vw: window.innerWidth, vh: window.innerHeight, top: pr.top, bottom: pr.bottom}; }""" % pick)
            self.assertLessEqual(got["gap"], 12, got)
            self.assertGreaterEqual(got["left"], 8)
            self.assertLessEqual(got["right"], got["vw"] - 8)
            self.assertGreaterEqual(got["top"], 8)
            self.assertLessEqual(got["bottom"], got["vh"] - 8)
            page.keyboard.press("Escape")
            page.wait_for_timeout(60)
            self.assertEqual(page.locator(".ops-sched-picker").count(), 0)
            self.assertEqual(page.evaluate("document.activeElement.getAttribute('data-day')"), pick,
                             "Esc 关闭后焦点回原按钮")

    def test_o1_keyboard_opens_picker_and_adds_the_clicked_day(self):
        today = _today()
        rows, tp1, tm1, tp3 = _fixture_rows(today)
        page, calls, errors = self._open(_ops_html(rows))
        self.addCleanup(page.close)
        self.assertEqual(errors, [])
        btn = page.locator(f"#opsSchedGrid .ops-sched-add[data-day='{tp3}']")
        btn.focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(80)
        self.assertEqual(page.locator(".ops-sched-picker").count(), 1)
        page.keyboard.press("Escape")
        page.wait_for_timeout(60)
        self.assertEqual(page.locator(".ops-sched-picker").count(), 0)
        btn.focus()
        page.keyboard.press("Space")
        page.wait_for_timeout(80)
        picker = page.locator(".ops-sched-picker")
        self.assertEqual(picker.count(), 1)
        picker.locator("select").nth(1).select_option("指标")
        picker.locator(".pick-acts button", has_text="确定").click()
        page.wait_for_timeout(150)
        day_val = page.evaluate("""() => { const f = Array.from(document.querySelectorAll(
            '.ops-project:not([hidden]) form[data-ops=add]')).find(
            f => f.querySelector('input[name=kind]') && f.querySelector('input[name=kind]').value === '指标');
            return f.querySelector('input[name=day]').value; }""")
        self.assertEqual(day_val, tp3, "带入所点日期")

    def test_o1_month_pad_and_quiet_cells(self):
        today = _today()
        rows, tp1, tm1, tp3 = _fixture_rows(today)
        page, calls, errors = self._open(_ops_html(rows))
        self.addCleanup(page.close)
        self.assertEqual(errors, [])
        page.locator("button[data-sched-view=month]").click()
        page.wait_for_timeout(100)
        pads = page.locator("#opsSchedMonth .m-cell.is-pad")
        self.assertGreaterEqual(pads.count(), 1)
        pad_info = page.evaluate("""() => { const c = document.querySelector('#opsSchedMonth .m-cell.is-pad');
          return {bg: getComputedStyle(c).backgroundColor, focusable: c.querySelectorAll('button,a,input,select,textarea').length,
                  day: c.getAttribute('data-day')}; }""")
        self.assertEqual(pad_info["bg"], "rgba(0, 0, 0, 0)", "只有占位格透明")
        self.assertEqual(pad_info["focusable"], 0, "占位格不可聚焦")
        self.assertIsNone(pad_info["day"])
        quiet = page.locator("#opsSchedMonth .m-cell.is-quiet")
        self.assertGreaterEqual(quiet.count(), 1)
        quiet_info = page.evaluate("""() => { const c = document.querySelector('#opsSchedMonth .m-cell.is-quiet');
          const cs = getComputedStyle(c);
          return {border: cs.borderBottomWidth, bg: cs.backgroundColor,
                  day: !!c.querySelector('.ops-sched-day-btn'), add: !!c.querySelector('.ops-sched-add')}; }""")
        self.assertNotEqual(quiet_info["border"], "0px", "真实空日留线")
        self.assertNotEqual(quiet_info["bg"], "rgba(0, 0, 0, 0)")
        self.assertTrue(quiet_info["day"] and quiet_info["add"], "真实空日留日期和新增")

    def test_u2_narrow_ops_col_splits_record_into_two_rows(self):
        """U2 第 7 条：.ops-cols 内不再强制 720px 最小宽度；栏宽不足 720px 时一条记录拆两行，
        第二行带表头名，不隐藏字段、不靠裁切掩盖横滚。"""
        today = _today()
        rows, tp1, tm1, tp3 = _fixture_rows(today)
        page, calls, errors = self._open(_ops_html(rows))
        self.addCleanup(page.close)
        self.assertEqual(errors, [])
        got = page.evaluate("""() => {
          const col = document.querySelector('.ops-cols .ops-col');
          const table = col.querySelector('table.ops-rows');
          const wrap = table.closest('.tablewrap');
          const tr = table.querySelector('tbody tr');
          const tds = Array.from(tr.children).filter(function(c){ return c.tagName === 'TD'; });
          return {
            colWidth: Math.round(col.getBoundingClientRect().width),
            thead: getComputedStyle(table.querySelector('thead')).display,
            tr: getComputedStyle(tr).display,
            overflow: wrap.scrollWidth - wrap.clientWidth,
            visible: tds.every(function(td){ return td.getClientRects().length > 0; }),
            rows: new Set(tds.map(function(td){ return Math.round(td.getBoundingClientRect().top); })).size,
            labels: tds.map(function(td){ return td.getAttribute('data-label') || ''; }),
            before: tds.map(function(td){ return getComputedStyle(td, '::before').content; }),
            tops: tds.map(function(td){ return Math.round(td.getBoundingClientRect().top); })
          };
        }""")
        self.assertLess(got["colWidth"], 720, got)
        self.assertEqual(got["thead"], "none")
        self.assertEqual(got["tr"], "grid")
        self.assertLessEqual(got["overflow"], 0, "栏内不横滑、不裁切")
        self.assertTrue(got["visible"], "不隐藏字段")
        self.assertGreaterEqual(got["rows"], 2, "一条记录拆成两行")
        self.assertTrue(all(lbl for lbl in got["labels"][:-1]), got["labels"])
        self.assertTrue(any(c not in ("none", "normal") for c in got["before"]),
                        "第二行字段带表头名")
        # 左右栏顶齐、栏内 gap 16、首个 .share / .fold.plain 不再多带外距
        align = page.evaluate("""() => { const cols = document.querySelector('.ops-cols');
          const left = cols.children[0].getBoundingClientRect(), right = cols.children[1].getBoundingClientRect();
          const first = cols.children[0].firstElementChild;
          return {top: Math.round(left.top) - Math.round(right.top), gap: getComputedStyle(cols.children[0]).rowGap,
                  marginTop: getComputedStyle(first).marginTop}; }""")
        self.assertEqual(align["top"], 0, "左右栏顶齐")
        self.assertEqual(align["gap"], "16px")
        self.assertEqual(align["marginTop"], "0px")

    def test_o1_narrow_widths_stay_inside_the_page(self):
        today = _today()
        rows, tp1, tm1, tp3 = _fixture_rows(today)
        for width in (900, 520, 390):
            page, calls, errors = self._open(_ops_html(rows), width=width, height=844)
            self.addCleanup(page.close)
            self.assertEqual(errors, [])
            self.assertEqual(page.locator("#opsSchedGrid .ops-sched-day").count(), 14)
            self.assertLessEqual(page.evaluate(
                "document.getElementById('opsSchedGrid').scrollWidth - document.getElementById('opsSchedGrid').clientWidth"), 0)
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - window.innerWidth"), 0)
            # 空日只占一个日期行，仍可新增
            empty = page.locator("#opsSchedGrid .ops-sched-day:not(:has(.ops-sched-item))").first
            self.assertEqual(empty.locator(".ops-sched-add").count(), 1)
            page.close()

    # ---------------- O2 ----------------

    def test_o2_refresh_redraws_schedule_and_status_and_keeps_state(self):
        today = _today()
        rows, tp1, tm1, tp3 = _fixture_rows(today)
        page, calls, errors = self._open(_ops_html(rows))
        self.addCleanup(page.close)
        self.assertEqual(errors, [])
        status_before = page.locator("#opsStatusTable tbody tr[data-proj='DEMO']").inner_text()
        self.assertIn("最近方向确定日", page.locator("#opsStatusTable thead").inner_text())
        self.assertIn(tp1, status_before)
        self.assertIn("整理好了", status_before)
        self.assertIn("第 3 版", status_before)
        # 切到月历、展开一天、收起日程，再让同一批数据重画
        page.locator("button[data-sched-view=month]").click()
        page.wait_for_timeout(60)
        page.locator(f"#opsSchedMonth .ops-sched-day-btn[data-sched-day='{tp1}']").click()
        page.wait_for_timeout(60)
        # 模拟局部刷新落地了一条新节点（同一批数据重画）
        page.evaluate("""(day) => { const holder = document.querySelector('[data-code=DEMO] [data-ops-rows=node]');
          const tr = document.createElement('tr');
          tr.setAttribute('data-ops-row', 'node'); tr.setAttribute('data-ops-record', 'recNEW');
          tr.setAttribute('data-ops-day', day); tr.setAttribute('data-ops-text', '刚记的新节点');
          tr.innerHTML = '<td>' + day + '</td><td>刚记的新节点</td><td></td><td></td>';
          holder.querySelector('tbody').appendChild(tr); }""", tp3)
        ok = page.evaluate("window.bwRefreshOpsSchedule()")
        self.assertTrue(ok)
        page.wait_for_timeout(80)
        self.assertEqual(page.locator("#opsSchedMonth").count(), 1, "viewMode 保留")
        self.assertEqual(page.locator(f"#opsSchedMonth .m-cell[data-day='{tp3}'] .ops-sched-item").count(), 2)
        self.assertIn("刚记的新节点", page.locator(f"#opsSchedMonth .m-cell[data-day='{tp3}']").inner_text())
        self.assertEqual(page.locator(f"#opsSchedMonth .m-cell[data-day='{tp1}']").get_attribute("data-expanded"),
                         "1", "已展开的日期保留")
        after = page.locator("#opsStatusTable tbody tr[data-proj='DEMO']").inner_text()
        self.assertNotEqual(after, status_before)
        # 纯前端重画：不发任何请求
        self.assertEqual([c for c in calls if c[0] == "POST"], [])

    def test_o2_saved_but_redraw_failed_only_offers_reread(self):
        today = _today()
        rows, tp1, tm1, tp3 = _fixture_rows(today)

        def reply(request):
            return {"ok": True, "message": "记下了",
                    "receipt": {"code": "DEMO", "record_id": "recNEW2", "row_saved": True, "unfinished": []},
                    "regions": {"code": "DEMO", "revision": 1, "instance": "a",
                                "rows": {"node": "<table><tbody><tr data-ops-row=node data-ops-record='recNEW2' "
                                                 f"data-ops-day='{tp3}' data-ops-text='重绘失败的节点'>"
                                                 "<td>x</td><td>y</td><td>z</td><td></td></tr></tbody></table>"}}}

        page, calls, errors = self._open(_ops_html(rows), add_reply=reply)
        self.addCleanup(page.close)
        self.assertEqual(errors, [])
        page.evaluate("window.bwRefreshOpsSchedule = function(){ return false; }")
        page.evaluate("""() => { const f = Array.from(document.querySelectorAll(
            '.ops-project:not([hidden]) form[data-ops=add]')).find(
            f => f.querySelector('input[name=kind]') && f.querySelector('input[name=kind]').value === '节点');
            f.querySelector('input[name=text]').value = '重绘失败的节点';
            f.querySelector('input[name=day]').value = '""" + tp3 + """';
            f.dispatchEvent(new Event('submit', {cancelable: true, bubbles: true})); }""")
        page.wait_for_timeout(400)
        toast = page.locator("#opsToast").inner_text()
        self.assertIn("已保存，日程未更新", toast)
        reread = page.locator("button[data-ops-reread]")
        self.assertEqual(reread.count(), 1, "只给「重新读取」")
        self.assertEqual(reread.inner_text().strip(), "重新读取")
        before = len([c for c in calls if c[0] == "POST"])
        reread.click()
        page.wait_for_timeout(200)
        after = len([c for c in calls if c[0] == "POST"])
        self.assertEqual(after, before, "重新读取零写请求")
        self.assertEqual([c for c in calls if c[0] == "POST"], [("POST", "/api/ops/add")],
                         "整轮只有那一次写请求，重试读取不再写")
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
