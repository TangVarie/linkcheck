"""监控面板 /monitor 负面待办同屏项目背景（2026-12-15 加）：direction_notes.monitor_context + 页面提示条 + API 字段。

全是编的数据：项目 DEMO_phase1 / ZETA_phase1，代号 DEMO / ZETA，方向/知识内容「方向原文甲」这种，日期钉死在北京时间 2026-12-15。
钉的几件事：
* 每个项目取最新一条有效「方向」与「知识」（未来日期不算），展示截取首行前 80 字 + MM-DD，完整原文进 title；
* 表没建 / 状态不是 ready / 缺列 / 空表 → 安静退化为 {}，页面逐字节不变；
* 只有存在「有负面」待办行的项目分组头部才出现浅灰只读提示条；纯文本、零 /ops 或 /strategy 链接、不进「复制汇报」；
* /api/overview 的每个项目摘要对象带 context_hint（无项目背景时为 None）；
* 新增字符串不触犯 test_owner_words_guard。
"""

import re
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from xhsearch import direction_notes as dn, manual_numbers, panel, panel_view, summary

from tests import test_owner_words_guard as owg

BJ = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=BJ)
NOW_MS = int(NOW.timestamp() * 1000)


def note(rid, day, code, kind, text):
    return {"record_id": rid, "日期": day, "项目代号": code, "类别": kind,
            "内容": text, "目标": "", "链接": ""}


def snapshot(rows):
    return manual_numbers.NotesSnapshot(state="ready", rows=tuple(rows))


ROWS = [
    note("r1", "2026-12-13", "DEMO", "方向", "旧方向原文"),
    note("r2", "2026-12-14", "DEMO", "方向", "新方向第一行" + "甲" * 90 + "\n第二行完整原文尾巴"),
    note("r3", "2026-12-11", "DEMO", "知识", "知识原文一\n知识原文二"),
    note("r4", "2026-12-20", "DEMO", "方向", "未来日期不算的方向"),
    note("r5", "2026-12-14", "ZETA", "方向", "ZETA 方向"),
    note("r6", "2026-12-20", "ZETA", "知识", "ZETA 未来知识不算"),
]


class TestMonitorContextPure(unittest.TestCase):
    def test_latest_direction_and_knowledge_per_project_future_ignored(self):
        got = dn.monitor_context(snapshot(ROWS), ["DEMO_phase1", "ZETA_phase1"], NOW_MS)
        self.assertEqual(set(got), {"DEMO_phase1", "ZETA_phase1"})
        ctx = got["DEMO_phase1"]
        self.assertEqual(ctx.direction.date, "12-14")
        self.assertTrue(ctx.direction.brief.startswith("新方向第一行"))
        self.assertTrue(ctx.direction.brief.endswith("…"))
        self.assertLessEqual(len(ctx.direction.brief), 81)
        self.assertIn("第二行完整原文尾巴", ctx.direction.full)
        self.assertEqual(ctx.knowledge.date, "12-11")
        self.assertEqual(ctx.knowledge.brief, "知识原文一")
        self.assertIn("知识原文二", ctx.knowledge.full)
        text = ctx.text
        self.assertEqual(text, "项目背景（核对负面用） · 方向（12-14）：" + ctx.direction.brief
                         + " · 知识（12-11）：知识原文一")
        self.assertIn("方向（12-14）：新方向第一行", ctx.title())
        self.assertIn("知识原文二", ctx.title())
        # ZETA 只有 12-14 方向，未来（12-20）知识不算
        zeta = got["ZETA_phase1"]
        self.assertEqual(zeta.direction.date, "12-14")
        self.assertIsNone(zeta.knowledge)

    def test_short_text_not_truncated(self):
        ctx = dn.monitor_context(snapshot([note("r", "2026-12-14", "DEMO", "知识", "短知识")]),
                                  ["DEMO_phase1"], NOW_MS)["DEMO_phase1"]
        self.assertEqual(ctx.knowledge.brief, "短知识")
        self.assertNotIn("…", ctx.text)
        self.assertIsNone(ctx.direction)

    def test_empty_or_unavailable_snapshots_degrade_to_empty_dict(self):
        cases = [None,
                 manual_numbers.NotesSnapshot(state="missing"),
                 manual_numbers.NotesSnapshot(state="error", rows=tuple(ROWS)),
                 manual_numbers.NotesSnapshot(state="loading", rows=tuple(ROWS)),
                 manual_numbers.NotesSnapshot(state="ready", rows=()),
                 manual_numbers.NotesSnapshot(state="ready", rows=tuple(ROWS), missing=("日期",)),
                 snapshot([note("r", "2026-12-20", "DEMO", "方向", "只有未来")]),
                 snapshot([{"record_id": "bad", "日期": "??", "项目代号": "DEMO", "类别": "方向", "内容": "坏行"}])]
        for snap in cases:
            with self.subTest(snap=getattr(snap, "state", snap)):
                self.assertEqual(dn.monitor_context(snap, ["DEMO_phase1"], NOW_MS), {})


def _todo(rid, *reasons, project="DEMO_phase1", table_id="tbl1"):
    return summary.TodoRow(record_id=rid, project=project, record_url=f"https://x/{rid}",
                           link_cell="https://www.xiaohongshu.com/explore/abc", label=f"帖子{rid}",
                           table_id=table_id, reasons=list(reasons))


def _snap(todos=(), label="DEMO_phase1", table_id="tbl1"):
    snap = summary.ProjectSnapshot(label=label, app_token="bascnA", table_id=table_id,
                                   table_url=f"https://x.feishu.cn/base/bascnA?table={table_id}")
    snap.todos = list(todos)
    snap.health = []
    return snap


def _config():
    cfg = panel.PanelConfig.from_env({"PANEL_PASSWORD": "a-long-enough-password",
                                      "FEISHU_DOMAIN": "https://x.feishu.cn"})
    cfg.api_keys = {"tikhub": "k"}
    return cfg


def page(projects, **kw):
    return panel_view.overview_page(
        overview=summary.Overview(projects=list(projects)), error="", fetched_at=NOW_MS / 1000,
        config=_config(), balances=[], runs=[], **kw)


class TestMonitorPageHint(unittest.TestCase):
    def ctx(self):
        return dn.monitor_context(snapshot(ROWS), ["DEMO_phase1", "ZETA_phase1"], NOW_MS)

    def test_hint_only_on_negative_groups_and_is_plain_readonly_text(self):
        projects = [_snap([_todo("a", "有负面", "置顶掉了")]),
                    _snap([_todo("b", "已失效")], label="ZETA_phase1", table_id="tbl2")]
        html = page(projects, project_context=self.ctx())
        hints = re.findall(r"<div class=todo-ctx[^>]*>.*?</div>", html, re.S)
        self.assertEqual(len(hints), 1)
        hint = hints[0]
        self.assertIn("项目背景（核对负面用）", hint)
        self.assertIn("方向（12-14）：", hint)
        self.assertIn("知识（12-11）：知识原文一", hint)
        self.assertNotIn("<a ", hint)
        self.assertNotIn("/ops", hint)
        self.assertNotIn("/strategy", hint)
        # 完整原文在 title 悬停提示里，展示句截到 80 字
        title = re.search(r"title='([^']*)'", hint).group(1)
        self.assertIn("第二行完整原文尾巴", title)
        self.assertIn("知识原文二", title)
        visible = re.sub(r"<[^>]+>", "", hint)
        self.assertNotIn("第二行完整原文尾巴", visible)

    def test_no_hint_for_projects_without_negative_rows(self):
        projects = [_snap([_todo("b", "已失效")])]
        html = page(projects, project_context=self.ctx())
        self.assertNotIn("<div class=todo-ctx", html)
        self.assertNotIn("项目背景（核对负面用）", html)

    def test_missing_notes_degrades_page_byte_identically(self):
        projects = [_snap([_todo("a", "有负面")])]
        before = page(projects)
        self.assertEqual(page(projects, project_context={}), before)
        with_ctx = page(projects, project_context=self.ctx())
        hint = re.search(r"<div class=todo-ctx.*?</div>", with_ctx, re.S).group(0)
        self.assertEqual(with_ctx.replace(hint, ""), before)

    def test_no_links_to_other_panels_anywhere_in_hint(self):
        projects = [_snap([_todo("a", "有负面")])]
        html = page(projects, project_context=self.ctx())
        hint = re.search(r"<div class=todo-ctx.*?</div>", html, re.S).group(0)
        for bad in ("<a", "href", "/ops", "/strategy", "/monitor"):
            self.assertNotIn(bad, hint)

    def test_copy_report_text_does_not_include_hint(self):
        projects = [_snap([_todo("a", "有负面")])]
        html = page(projects, project_context=self.ctx())
        # 提示条只在待办分组里；「复制汇报」的 data / textarea 里不带它
        for m in re.finditer(r"data-reports='([^']*)'", html):
            self.assertNotIn("项目背景（核对负面用）", m.group(1))
        workbench = html[html.index("class=workbench"):html.index("id=s-todo")]
        self.assertNotIn("项目背景（核对负面用）", workbench)

    def test_owner_words_guard_has_no_new_hits(self):
        hits = [h for h in owg.hits(owg.package_strings(), owg.ASK_FOR_HELP)
                if "project_context" in h or "direction_notes" in h or "panel_view" in h or "panel.py" in h]
        self.assertEqual(hits, [])


class TestMonitorApiField(unittest.TestCase):
    def test_project_json_has_context_hint_readonly_field(self):
        snap = _snap([])
        self.assertIsNone(panel._project_json(snap)["context_hint"])
        ctx = dn.monitor_context(snapshot(ROWS), ["DEMO_phase1"], NOW_MS)["DEMO_phase1"]
        self.assertEqual(panel._project_json(snap, ctx.text)["context_hint"], ctx.text)

    def test_handler_monitor_context_reads_in_memory_snapshot(self):
        calls = []

        class Feed:
            def notes_view(self):
                calls.append(1)
                return snapshot(ROWS)

        dummy = SimpleNamespace(deps=SimpleNamespace(manual=Feed()),
                                log_message=lambda *a, **k: None)
        ov = summary.Overview(projects=[_snap([])])
        got = panel.PanelHandler._monitor_context(dummy, ov)
        self.assertEqual(calls, [1])
        self.assertIn("DEMO_phase1", got)

    def test_handler_monitor_context_swallows_feed_errors(self):
        logs = []

        class BadFeed:
            def notes_view(self):
                raise RuntimeError("boom")

        dummy = SimpleNamespace(deps=SimpleNamespace(manual=BadFeed()),
                                log_message=lambda fmt, *a: logs.append(fmt % a))
        ov = summary.Overview(projects=[_snap([])])
        self.assertEqual(panel.PanelHandler._monitor_context(dummy, ov), {})
        self.assertTrue(any("项目背景" in x for x in logs))


if __name__ == "__main__":
    unittest.main()
