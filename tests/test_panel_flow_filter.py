"""待办工作台按「流量状态」筛（2026-12-10 运营加：「筛各个项目有负面评论的爆贴」）。

服务端每一行带上 data-flow（TodoRow.traffic_tags），「帖子 / 素人」下面写一小截流量状态；
工作台多一个「流量状态」筛选框，「问题」里可以只看某一个原因（reason:有负面）。脚本里
reasonHit / flowHit 决定一行显不显示，各项目里几条照搜索那一行（renderFindResult）说。
"""

from __future__ import annotations

import html
import json
import re
import shutil
import unittest

from xhsearch import panel, panel_view
from xhsearch.summary import TodoRow

from tests.test_panel_keep import run_node, script_function


def todo(record_id="rec1", *, reasons=("有负面",), tags=("爆贴",), project="TUGE"):
    return TodoRow(record_id=record_id, project=project,
                   record_url=f"https://feishu.cn/base/app?table=tblA&record={record_id}",
                   link_cell="", label="标题", app_token="app", table_id="tblA",
                   reasons=list(reasons), traffic_tags=list(tags))


def data_attr(markup: str, name: str) -> str:
    found = re.search(rf"data-{name}=(['\"])(.*?)\1", markup)
    return html.unescape(found.group(2)) if found else ""


def options(markup: str, select_id: str) -> list[tuple[str, str]]:
    block = markup[markup.index(f"id={select_id}"):]
    block = block[:block.index("</select>")]
    return [(html.unescape(quoted or bare), html.unescape(label)) for quoted, bare, label in
            re.findall(r"<option value=(?:'([^']*)'|([^\s>']+))>([^<]*)</option>", block)]


class TestServerRows(unittest.TestCase):
    def test_a_row_carries_its_traffic_tags(self):
        row = panel_view._todo_row(todo(tags=("爆贴", "建议投流")), 8.0, False, main=True,
                                   resolvable=True)
        self.assertEqual(json.loads(data_attr(row, "flow")), ["爆贴", "建议投流"])
        self.assertIn("<span class=flow title='流量状态'>爆贴 · 建议投流</span>", row)

    def test_tags_already_shown_as_a_reason_are_not_repeated(self):
        row = panel_view._todo_row(todo(reasons=("风控中",), tags=("风控中",)), 8.0, False,
                                   main=True, resolvable=True)
        self.assertEqual(json.loads(data_attr(row, "flow")), ["风控中"])
        self.assertNotIn("class=flow", row)

    def test_resolved_rows_carry_them_too(self):
        listing = panel_view._resolved_list([todo(tags=("大爆",))], 8.0)
        self.assertEqual(json.loads(data_attr(listing, "flow")), ["大爆"])

    def test_server_and_script_rows_agree(self):
        """后台同步时脚本拼的行（rowHtml，吃 /api/overview 的 _todo_json）和服务端的一样带 data-flow。"""
        if not shutil.which("node"):
            self.skipTest("需要 Node")
        t = todo(tags=("爆贴", "无水花"))
        program = """
function attr(v){ return String(v).replace(/&/g, "&amp;").replace(/"/g, "&quot;"); }
function esc(v){ return String(v); }
function safeUrl(v){ return v || ""; }
function findText(t){ return ""; }
function reasonChip(r){ return r; }
function outageFor(t){ return null; }
function reasonChips(t){ return (t.reasons || []).map(reasonChip).join(""); }
function chinaTime(){ return ""; }
var workbench = null, KEPT_CHIP = "", HANDOFF_CHIP = "", EXEC_CHIP = "";
FLOWMETA
ROWHTML
process.stdout.write(JSON.stringify(rowHtml(TODO, true)));
""".replace("FLOWMETA", script_function("flowMeta")).replace(
            "ROWHTML", script_function("rowHtml")).replace(
            "TODO", json.dumps(panel._todo_json(t), ensure_ascii=False))
        script_row = run_node(program)
        server_row = panel_view._todo_row(t, 8.0, False, main=True, resolvable=True)
        self.assertEqual(json.loads(data_attr(script_row, "flow")),
                         json.loads(data_attr(server_row, "flow")))
        self.assertIn('<span class="flow" title="流量状态">爆贴 · 无水花</span>', script_row)


class TestTheSelects(unittest.TestCase):
    def test_flow_options(self):
        markup = panel_view._workbench([], resolvable=True,
                                       todos=[todo(tags=("爆贴",)), todo("rec2", tags=("自建的选项",))])
        picked = dict((label, json.loads(value) if value else []) for value, label in
                      options(markup, "flowFilter"))
        self.assertEqual(picked["全部流量状态"], [])
        self.assertEqual(picked["爆贴或大爆"], ["爆贴", "大爆"])
        self.assertEqual(picked["爆贴"], ["爆贴"])
        self.assertEqual(picked["待确认"], ["待确认", "链接失效"],
                         "改名前的「链接失效」也算待确认")
        self.assertEqual(picked["爆贴预备"], ["爆帖预备", "爆贴预备"],
                         "页面上写「爆贴预备」，表里两种写法都认")
        self.assertNotIn("爆帖预备", picked)
        self.assertEqual(picked["自建的选项"], ["自建的选项"], "表里别的选项跟在后面")
        labels = [label for _, label in options(markup, "flowFilter")]
        self.assertEqual(labels[:3], ["全部流量状态", "爆贴或大爆", "爆贴"])
        self.assertEqual(labels[-1], "自建的选项")

    def test_one_reason_at_a_time(self):
        markup = panel_view._workbench([], resolvable=True)
        values = [value for value, _ in options(markup, "reasonFilter")]
        self.assertEqual(values[:4], ["all", "r", "a", "other"], "原来的几档照旧")
        self.assertIn("reason:有负面", values)
        self.assertIn("reason:风控中", values)

    def test_the_page_lists_tags_from_every_row(self):
        """监控面板上的筛选框：主列表、老帖折叠区、已处理记录里出现过的选项都列得出来。"""
        markup = panel_view._workbench([], resolvable=True, todos=[todo(tags=("只在老帖上",))])
        self.assertIn("只在老帖上", [label for _, label in options(markup, "flowFilter")])


@unittest.skipUnless(shutil.which("node"), "浏览器脚本行为检查需要 Node")
class TestTheFilterInTheScript(unittest.TestCase):
    """reasonHit / flowHit / filtersOn 原样拿来跑。"""

    def run_filters(self, reason, flow, rows):
        program = """
var reasonFilter = {value: REASON}, flowFilter = {value: FLOW};
REASONCLASS
LIVEREASONS
ROWSEVERITY
LISTOF
REASONHITFOR
REASONHIT
FLOWHIT
FILTERSON
var rows = ROWS;
process.stdout.write(JSON.stringify({
  shown: rows.map(function(d){ var tr = {dataset: d}; return reasonHit(tr) && flowHit(tr); }),
  on: filtersOn()}));
""".replace("REASONCLASS", script_function("reasonClass")).replace(
            "LIVEREASONS", script_function("liveReasons")).replace(
            "ROWSEVERITY", script_function("rowSeverity")).replace(
            "LISTOF", script_function("listOf")).replace(
            "REASONHITFOR", script_function("reasonHitFor")).replace(
            "REASONHIT", script_function("reasonHit")).replace(
            "FLOWHIT", script_function("flowHit")).replace(
            "FILTERSON", script_function("filtersOn")).replace(
            "REASON", json.dumps(reason)).replace("FLOW", json.dumps(flow)).replace(
            "ROWS", json.dumps([{"reasons": json.dumps(r, ensure_ascii=False),
                                 "flow": json.dumps(f, ensure_ascii=False)} for r, f in rows],
                               ensure_ascii=False))
        return run_node(program)

    ROWS = [
        (["有负面"], ["爆贴"]),             # 有负面的爆贴
        (["有负面"], ["大爆"]),             # 有负面的大爆
        (["有负面"], ["无水花"]),           # 有负面、没爆
        (["疑似限流"], ["爆贴"]),           # 爆贴，但问题是限流
        (["风控中"], ["风控中", "爆贴"]),   # 爆过、现在风控
        (["已失效"], ["链接失效"]),         # 改名前的老标签
    ]

    def test_negative_hot_posts(self):
        out = self.run_filters("reason:有负面", json.dumps(["爆贴", "大爆"]), self.ROWS)
        self.assertEqual(out["shown"], [True, True, False, False, False, False])
        self.assertTrue(out["on"])

    def test_one_flow_tag(self):
        out = self.run_filters("all", json.dumps(["爆贴"]), self.ROWS)
        self.assertEqual(out["shown"], [True, False, False, True, True, False])

    def test_the_old_dead_tag_counts_as_pending_confirmation(self):
        out = self.run_filters("all", json.dumps(["待确认", "链接失效"]), self.ROWS)
        self.assertEqual(out["shown"], [False, False, False, False, False, True])

    def test_the_severity_bands_still_work(self):
        self.assertEqual(self.run_filters("a", "", self.ROWS)["shown"],
                         [True, True, True, True, False, False])
        self.assertEqual(self.run_filters("r", "", self.ROWS)["shown"],
                         [False, False, False, False, True, True])

    def test_no_filter(self):
        out = self.run_filters("all", "", self.ROWS)
        self.assertEqual(out["shown"], [True] * len(self.ROWS))
        self.assertFalse(out["on"], "什么都没筛：搜索结果那一行不出来")


if __name__ == "__main__":
    unittest.main()
