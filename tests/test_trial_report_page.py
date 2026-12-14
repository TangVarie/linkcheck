"""监控面板「搜索可见试跑」第 4 步（12-14 前界面小改）：报告在页面上不露「#」「**」，
「（给 owner 看）」那几行收进默认关着的一栏，报告后面跟一句下一步；「复制报告」复制的是去掉符号的同一份字。
报告文字本身（命令行也写的 report.md）不改，这里只管页面怎么画。"""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest

from xhsearch import panel_view

# 照 visibility.render_report 的样子手写一份（只有计数，名字都是假的）。
SAMPLE = "\n".join([
    "# 搜索可见试跑报告（2026-12-12 10:00）",
    "",
    "花费：发了 9 次请求，按多了算 ¥0.65（上限 280 次 / ¥20，计划 9 次）。",
    "怎么对：拿这张表的**每一篇**帖子去每一个词的搜索结果里找。",
    "",
    "## 先回答那个问题",
    "",
    "⚠ 有 1 页认不出来。**下面的数不能当成「没搜到」**：是没读懂。",
    "发布 3 天内的帖子 4 篇，综合排序前 3 页里至少在一个词下面搜到 2 篇（50%）。",
    "",
    "## 综合排序前 3 页（first）",
    "",
    "按词（每个词都拿这张表的全部帖子去对）：",
    "- K01：这个词翻了 3 页",
    "  全部：4 篇，搜到 2 篇",
    "",
    "（给 owner 看）结果条目的类型：note 60",
    "（给 owner 看）翻页用的值是在 data.data.meta.paging 那一层找到的。",
    "",
    "## 名次稳不稳（和第一轮比）",
    "",
    "- 隔一小时：没变 2",
]) + "\n"


def _slice() -> str:
    script = panel_view._SCRIPT
    start = script.index("  var TRIAL_TECH_MARK")
    end = script.index("  // 两张清单（2026-11-25 加的）", start)
    return script[start:end]


def _run(expr: str):
    program = ("function esc(t){ return String(t == null ? '' : t).replace(/&/g, '&amp;')"
               ".replace(/</g, '&lt;').replace(/>/g, '&gt;'); }\n" + _slice()
               + "\nprocess.stdout.write(JSON.stringify(" + expr + "));")
    result = subprocess.run([shutil.which("node"), "-e", program], capture_output=True,
                            text=True, check=True)
    return json.loads(result.stdout)


@unittest.skipUnless(shutil.which("node"), "没装 node")
class TestTrialReportOnPage(unittest.TestCase):
    def setUp(self):
        self.sample = json.dumps(SAMPLE, ensure_ascii=False)

    def test_page_shows_headings_and_bold_without_markdown_marks(self):
        html = _run(f"trialReportParts({self.sample}).main.map(trialReportLine).join('\\n')")
        self.assertIn("<b class='trial-h trial-title'>搜索可见试跑报告（2026-12-12 10:00）</b>", html)
        # 类名不能和页面顶栏的 .top 撞上（那是一条白底横条）。
        self.assertNotIn("trial-h top", html)
        self.assertIn("<b class='trial-h'>先回答那个问题</b>", html)
        self.assertIn("<b>每一篇</b>", html)
        self.assertIn("<b>下面的数不能当成「没搜到」</b>", html)
        self.assertNotIn("**", html)
        for line in html.split("\n"):
            self.assertFalse(line.startswith("#"), line)
        self.assertNotIn("给 owner 看", html)
        self.assertNotIn("\n\n\n", html, "排查那几行挪走之后不留两个空行")
        self.assertIn("- K01：这个词翻了 3 页\n  全部：4 篇，搜到 2 篇", html, "列表和缩进照旧")

    def test_tech_lines_go_to_the_fold_under_their_round(self):
        parts = _run(f"trialReportParts({self.sample}).tech")
        self.assertEqual(len(parts), 2)
        text = _run(f"trialTechText(trialReportParts({self.sample}).tech)")
        self.assertEqual(text, "综合排序前 3 页（first）：\n结果条目的类型：note 60\n"
                               "翻页用的值是在 data.data.meta.paging 那一层找到的。")

    def test_copy_has_no_marks_and_keeps_tech_lines_at_the_end(self):
        text = _run(f"trialCopyText({self.sample})")
        self.assertTrue(text.startswith("搜索可见试跑报告（2026-12-12 10:00）\n"))
        self.assertNotIn("**", text)
        self.assertNotIn("#", text)
        self.assertNotIn("给 owner 看", text)
        self.assertIn("拿这张表的每一篇帖子", text)
        head, tech = text.split("排查用的细节（", 1)
        self.assertIn("名次稳不稳", head, "排查那几行接在最后，不夹在中间")
        self.assertIn("翻页用的值是在 data.data.meta.paging 那一层找到的。", tech)

    def test_old_reports_with_the_earlier_mark_still_fold(self):
        # 12-13 夜起报告里写「（给 owner 看）」；之前存下的老报告是旧写法，页面照样收进折叠，不用重出。
        old = json.dumps(SAMPLE.replace("（给 owner 看）", "（给技术看）"), ensure_ascii=False)
        html = _run(f"trialReportParts({old}).main.map(trialReportLine).join('\\n')")
        self.assertNotIn("给技术看", html)
        self.assertNotIn("\n\n\n", html)
        text = _run(f"trialTechText(trialReportParts({old}).tech)")
        self.assertEqual(text, "综合排序前 3 页（first）：\n结果条目的类型：note 60\n"
                               "翻页用的值是在 data.data.meta.paging 那一层找到的。")
        self.assertNotIn("给技术看", _run(f"trialCopyText({old})"))

    def test_report_without_tech_lines_has_no_fold(self):
        plain = json.dumps("# 搜索可见试跑报告（2026-12-12）\n\n## 先回答那个问题\n\n一句话。\n",
                           ensure_ascii=False)
        self.assertEqual(_run(f"trialReportParts({plain}).tech"), [])
        self.assertNotIn("排查用的细节", _run(f"trialCopyText({plain})"))


class TestTrialStepFourWords(unittest.TestCase):
    def test_next_step_follows_the_report(self):
        script = panel_view._SCRIPT
        self.assertIn('var TRIAL_NEXT = "点上面的「复制报告」，把整段发给 owner；'
                      '后面几轮要不要跑、这张表要不要每天查，等 owner 看了回话。";', script)
        render = script[script.index("  function renderTrialReport(){"):script.index("  var TRIAL_TECH_MARK")]
        self.assertLess(render.index("trialReportText"), render.index("下一步："))
        self.assertLess(render.index("下一步："), render.index("trialFoundHtml(j, r)"))
        self.assertIn("<details class=trial-tech><summary>", render, "技术细节那一栏默认关着")
        self.assertNotIn("<details class=trial-tech open", render)

    def test_copy_button_copies_the_cleaned_text(self):
        self.assertIn("trialCopyText(trialState.result.text)", panel_view._SCRIPT)

    def test_trial_steps_do_not_show_setting_names(self):
        start = panel_view._SCRIPT.index("  function renderTrialStatus(){")
        end = panel_view._SCRIPT.index("  function renderTrialJob(job){")
        steps = panel_view._SCRIPT[start:end]
        for word in ("TIKHUB_API_KEY", "Railway", "第 0 步"):
            self.assertNotIn(word, steps)
        self.assertIn("截图发 owner", steps)
        self.assertNotIn("找技术", steps)


if __name__ == "__main__":
    unittest.main()
