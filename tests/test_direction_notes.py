"""策略面板「项目要事」的方向、知识、发现（飞轮更新第 3 步）：direction_notes（纯函数）、direction_notes_view（HTML）、
块④（directions_view 的 `notes`）、清单③、「复制小结」里的位置。全部离线，数全是编的（DEMO、DEMO2、「示例方向甲」这种）。

钉的是：
* 项目条「方向 N 天前 · 知识 N 天前」：方向 7 天不红、8 天红；知识 30 天不红、31 天红；从没写过红字「没写过」；
  和进度那一行在同一格；表空着不逐个项目标红；日期在今天以后的不算。
* 块④：最近一条方向和上一条（同一天后写的算新）；方向值在最近那条原文里原样出现的挂「本周定的」，差一个字的不挂；
  不给 notes 一字不差。块④下面的折叠：14 天的边、最多 10 条、「还有 N 条」、一条没有不放。
* 清单③标题下面每个项目一句本周方向，超过 7 天写「可能过期」。
* 「复制小结」：「今天要你定的」后面紧跟「14 天内要到的」「本周方向」；表没建一字不差。
* `<script>` 内容转义、`javascript:` 链接不放行。
"""

import ast
import pathlib
import re
import unittest

from xhsearch import direction_notes as dn, direction_notes_view as dnv, directions_view as dv
from xhsearch import milestones as ms, milestones_view as mv, panel_view
from xhsearch import project_notes as pn
from xhsearch import summary
from xhsearch.config import Settings

from tests import test_directions as dt
from tests.test_milestones import (DEMO, DEMO2, GOLDEN_SPANS, NOW, TODAY, build, day, golden_rows, golden_tables,
                                   notes, page, strip_of, table, text)
from tests.test_project_notes import row


def direction(n, offset, content="示例方向甲", code="DEMO", link=""):
    return row(n, 类别="方向", 内容=content, 日期=day(offset), 项目代号=code, 链接=link)


def knowledge(n, offset, content="示例知识一", code="DEMO", link=""):
    return row(n, 类别="知识", 内容=content, 日期=day(offset), 项目代号=code, 链接=link)


def finding(n, offset, content="示例发现一", code="DEMO", link=""):
    return row(n, 类别="发现", 内容=content, 日期=day(offset), 项目代号=code, 链接=link)


def both(rows, tables=None, spans=None, **kw):
    found = build(rows, tables if tables is not None else [DEMO, DEMO2], spans, **kw)
    return found, dn.build(found)


def mmdd(offset: int) -> str:
    return day(offset)[5:]


# ---------- 项目条「方向 N 天前 · 知识 N 天前」----------


class TestFresh(unittest.TestCase):
    def line(self, rows, table_id="tblD", **kw):
        return dnv.strip_lines(both(rows, **kw)[1])[table_id]

    def test_direction_seven_days_is_not_red_eight_is(self):
        for offset, red in ((-7, False), (-8, True)):
            with self.subTest(offset=offset):
                line = self.line([direction(1, offset), knowledge(2, -1)])
                part = f"方向 {-offset} 天前"
                self.assertEqual(line, (f"<span class=bad>{part}</span>" if red else part) + " · 知识 1 天前")

    def test_knowledge_thirty_days_is_not_red_thirty_one_is(self):
        for offset, red in ((-30, False), (-31, True)):
            with self.subTest(offset=offset):
                line = self.line([direction(1, -1), knowledge(2, offset)])
                part = f"知识 {-offset} 天前"
                self.assertEqual(line, "方向 1 天前 · " + (f"<span class=bad>{part}</span>" if red else part))

    def test_never_written_is_red(self):
        result = both([row(1)])[1]                              # DEMO 只写了一个节点，DEMO2 一行都没写
        never = "<span class=bad>方向 没写过</span> · <span class=bad>知识 没写过</span>"
        self.assertEqual(dnv.strip_lines(result), {"tblD": never, "tblE": never})

    def test_today_and_the_newest_row_counts(self):
        line = self.line([direction(1, -20), direction(2, 0), knowledge(3, -40), knowledge(4, -2)])
        self.assertEqual(line, "方向 今天 · 知识 2 天前")

    def test_rows_dated_after_today_do_not_count(self):
        result = both([direction(1, 3), knowledge(2, 1)])[1]
        self.assertEqual(text(dnv.strip_lines(result)["tblD"]), "方向 没写过 · 知识 没写过")
        self.assertEqual(result.steer, {}, "还没到那天的方向不算本周方向")

    def test_same_cell_as_the_progress_line(self):
        found, result = both(golden_rows() + [direction(4, -2)], golden_tables() + [DEMO2], GOLDEN_SPANS)
        rows = mv.progress_rows(found, dnv.strip_lines(result))
        self.assertEqual(rows["tblD"], "<tr><td colspan=8>下个节点 12-20 中期汇报（剩 9 天） · 爆贴 4/6（含铺评） · "
                                       "篇数 8/12 · 时间过了 6 成<br>方向 2 天前 · <span class=bad>知识 没写过</span>"
                                       "</td></tr>")
        self.assertEqual(rows["tblE"], "<tr><td colspan=8><span class=bad>方向 没写过</span> · "
                                       "<span class=bad>知识 没写过</span></td></tr>",
                         "这个代号没有进度那一行：只有这一行")
        self.assertEqual(mv.progress_rows(found), mv.progress_rows(found, {}), "不给 extra 和第 2 步一样")

    def test_one_line_per_code_where_the_progress_line_goes(self):
        tables = [table("DEMO_phase1", "tblP1"), table("DEMO_phase2", "tblP2"), DEMO2]
        spans = {"tblP1": ("2026-11-01", "2026-11-30"), "tblP2": ("2026-12-01", "2026-12-31")}
        found, result = both([direction(1, -1)], tables, spans)
        self.assertEqual(set(dnv.strip_lines(result)), {"tblP2", "tblE"}, "老表那一行下面不摆")
        self.assertEqual(found.placed, {"DEMO": "tblP2", "DEMO2": "tblE"})
        self.assertEqual(list(mv.progress_rows(found)), ["tblP2"])
        only = [SimpleStrip("tblP1", "DEMO_phase1")]
        _, result = both([direction(1, -1)], tables, spans, strip=only)
        self.assertEqual(list(dnv.strip_lines(result)), ["tblP1"], "当前那张不在项目条上：摆在老表下面")

    def test_codes_not_on_the_strip_get_no_line(self):
        _, result = both([direction(1, -1)], strip=[SimpleStrip("tblD", "DEMO_phase2")])
        self.assertEqual(list(dnv.strip_lines(result)), ["tblD"])

    def test_an_empty_table_stays_one_grey_line(self):
        found, result = both(())
        self.assertEqual(result.state, ms.EMPTY)
        self.assertEqual(dnv.strip_lines(result), {})
        self.assertEqual(mv.progress_rows(found, dnv.strip_lines(result)), {})
        html = page(notes_note=mv.strip_note(found), notes_rows=mv.progress_rows(found, dnv.strip_lines(result)))
        self.assertEqual(html.count("没写过"), 0, "表空着：不逐个项目标红")
        self.assertIn("<p class=sub>项目要事表还空着</p>", html)

    def test_not_created_read_errors_and_no_registry_add_nothing(self):
        for snapshot in (None, notes((), "missing", location=None), notes((), "deleted"),
                         notes([row(1)], error="FeishuError")):
            with self.subTest(state=getattr(snapshot, "state", None)):
                found = ms.build(snapshot, summary.Overview(projects=[DEMO]), Settings(),
                                 strip_of(summary.Overview(projects=[DEMO])), {}, now_ms=NOW)
                result = dn.build(found)
                self.assertEqual((dnv.strip_lines(result), dnv.comment_lines(result), dnv.recent_fold(result)),
                                 ({}, "", ""))
        self.assertIsNone(dn.build(None))
        self.assertEqual((dnv.strip_lines(None), dnv.comment_lines(None), dnv.recent_fold(None)), ({}, "", ""))


class SimpleStrip:
    def __init__(self, table_id, label):
        self.table_id, self.label = table_id, label


# ---------- 块④上面的方向、「本周定的」----------


class TestSteer(unittest.TestCase):
    def test_latest_and_previous_same_day_later_row_wins(self):
        rows = [direction(1, -2, "示例方向甲"), direction(2, -9, "示例方向乙"), direction(3, -2, "示例方向丙"),
                knowledge(4, -1)]
        steer = both(rows)[1].steer["DEMO"]
        self.assertEqual((steer.latest.text, steer.previous.text, steer.days), ("示例方向丙", "示例方向甲", 2))
        self.assertEqual(dnv.block_line(steer),
                         f"<p class=pc-do>本周方向（{mmdd(-2)}）：示例方向丙"
                         f"<span class=pc-s>上一条（{mmdd(-2)}）：示例方向甲</span></p>")

    def test_only_one_direction_has_no_previous_line(self):
        steer = both([direction(1, -1)])[1].steer["DEMO"]
        self.assertIsNone(steer.previous)
        self.assertEqual(dnv.block_line(steer), f"<p class=pc-do>本周方向（{mmdd(-1)}）：示例方向甲</p>")

    def test_older_than_seven_days_may_be_out_of_date(self):
        for offset, late in ((-7, ""), (-8, "（8 天前，可能过期）")):
            with self.subTest(offset=offset):
                steer = both([direction(1, offset)])[1].steer["DEMO"]
                self.assertEqual(dnv.block_line(steer), f"<p class=pc-do>本周方向（{mmdd(offset)}）：示例方向甲{late}</p>")

    def test_codes_without_a_direction_have_no_steer(self):
        self.assertEqual(list(both([direction(1, -1, code="DEMO2"), knowledge(2, -1)])[1].steer), ["DEMO2"])


def block_project():
    """块④ DEMO_phase2：流量-话题甲（3 篇 1 爆）、流量-话题丙（1 篇）、产品-话题乙（1 篇），有上期。"""
    return dt.TestPrevious().compared()


def block(project, steer=None):
    result = dt.d.Result(now_ms=dt.NOW, today=dt.TODAY, projects=[project])
    return dv.section(result, notes={"DEMO": steer} if steer is not None else None)


def steer_of(content, offset=-1):
    return both([direction(1, offset, content)])[1].steer["DEMO"]


class TestThisWeekTag(unittest.TestCase):
    def test_without_notes_block_four_is_what_it_was(self):
        project = block_project()
        result = dt.d.Result(now_ms=dt.NOW, today=dt.TODAY, projects=[project])
        self.assertEqual(dv.section(result), dv.section(result, notes={}))
        self.assertEqual(dv.section(result), dv.section(result, notes=None))
        self.assertEqual(dv.section(result), dv.section(result, notes={"DEMO2": steer_of(dt.A)}),
                         "别的代号的方向不进来")

    def test_the_line_sits_under_the_suggestion_above_the_cards(self):
        html = block(block_project(), steer_of(f"主推 {dt.A}"))
        marks = ["<p class=pc-say>", "<p class=pc-do>策略定：本周主推哪个方向、停哪个。</p>",
                 f"<p class=pc-do>本周方向（{mmdd(-1)}）：主推 {dt.A}</p>", "<div class=pc-cards>"]
        at = [html.index(mark) for mark in marks]
        self.assertEqual(at, sorted(at))

    def test_exact_substring_gets_the_tag_near_misses_do_not(self):
        # 「流量-话题甲」原样出现；「流量话题丙」少一个「-」：丙不挂；「产品-话题乙」没出现。
        html = block(block_project(), steer_of(f"主推 {dt.A}、停 流量话题丙"))
        tag = "<span class=chip>本周定的</span>"
        self.assertEqual(html.count(tag), 2, "卡片一处、明细一处")
        self.assertRegex(html, rf"「{dt.A}」</a>本期 3 篇[^<]* {re.escape(tag)}</span>")
        self.assertIn(f"<td>{dt.A} {tag}</td>", html)
        self.assertIn(f"<td>{dt.C}</td>", html)
        self.assertIn(f"<td>{dt.B}</td>", html)
        self.assertNotRegex(html, rf"「{dt.C}」</a>[^<]*<span class=chip>")

    def test_picked_rules(self):
        self.assertTrue(dn.picked(f"  {dt.A} ", f"主推{dt.A}"), "值去掉前后空白再找")
        self.assertFalse(dn.picked("ab", "主推 AB"), "大小写不一样不算")
        self.assertFalse(dn.picked("ＡＢ", "主推 AB"), "全角半角不一样不算")
        self.assertFalse(dn.picked("", "主推 甲"))
        self.assertFalse(dn.picked("   ", "主推 甲"))
        self.assertFalse(dn.picked("（空）", "方向（空）着的不管"), "方向空着那一行不挂")
        self.assertFalse(dn.picked("示例方向甲乙", "主推 示例方向甲"), "比原文长的不算")

    def test_tag_follows_the_latest_direction_only(self):
        rows = [direction(1, -1, "主推 示例方向丁"), direction(2, -8, f"主推 {dt.A}")]
        steer = both(rows)[1].steer["DEMO"]
        self.assertNotIn("本周定的", block(block_project(), steer), "上一条里有的不算")


# ---------- 块④下面的折叠「最近 14 天的发现和知识」----------


class TestRecentFold(unittest.TestCase):
    def items(self, html):
        return re.findall(r"<li>(.*?)</li>", html)

    def test_window_edges_and_order(self):
        rows = [finding(1, -14, "示例发现边"), finding(2, -15, "示例发现旧"), knowledge(3, 0, "示例知识今"),
                finding(4, 2, "示例发现后"), direction(5, -1), finding(6, -3, "示例发现乙", code="DEMO2"),
                finding(7, 0, "示例发现今"), row(8, 日期=day(-1))]
        html = dnv.recent_fold(both(rows)[1])
        self.assertTrue(html.startswith("<details class=fold><summary>"))
        self.assertIn("<ul class=strat-others><li>", html)
        self.assertIn("<span class=fold-t>最近 14 天的发现和知识 <b>4</b> 条</span>", html)
        # 12-13 夜：标题下面第一行灰字说新发现记在哪（运营面板那一节的真名、实际多久能看到），不放链接。
        self.assertIn("</summary><p class=fold-why>有新发现：发给运营，在运营面板这个项目的「策略记的发现」里加；"
                      "加完过一两分钟刷新这一页就能看到。</p><p class=fold-why>「项目要事」表里", html)
        self.assertNotIn("第二天", html)
        self.assertNotIn("<a href='/ops", html)
        self.assertEqual([text(i) for i in self.items(html)], [
            f"{mmdd(0)} · DEMO · 发现 · 示例发现今", f"{mmdd(0)} · DEMO · 知识 · 示例知识今",
            f"{mmdd(-3)} · DEMO2 · 发现 · 示例发现乙", f"{mmdd(-14)} · DEMO · 发现 · 示例发现边"])
        self.assertNotIn("还有", html)

    def test_at_most_ten_then_how_many_more(self):
        rows = [finding(n, -(n % 14), f"示例发现{n}") for n in range(1, 13)]
        html = dnv.recent_fold(both(rows)[1])
        self.assertEqual(len(self.items(html)), 10)
        self.assertIn("<b>12</b> 条", html)
        self.assertIn("<p class=fold-why>还有 2 条</p>", html)
        rows = [finding(n, -1, f"示例发现{n}") for n in range(1, 11)]
        self.assertNotIn("还有", dnv.recent_fold(both(rows)[1]), "正好 10 条不写")

    def test_nothing_recent_no_fold(self):
        """14 天里没人记过发现和知识：不放空折叠，但那句「新发现记在哪」照样在（12-13 夜复核）。"""
        html = dnv.recent_fold(both([finding(1, -15), direction(2, -1), row(3)])[1])
        self.assertNotIn("<details", html)
        self.assertEqual(html, "<p class=foot-note>最近 14 天的发现和知识：还没有。有新发现：发给运营，"
                               "在运营面板这个项目的「策略记的发现」里加；加完过一两分钟刷新这一页就能看到。</p>")

    def test_empty_table_still_says_where_to_add(self):
        """表建好了、一行都没填（第一次用）：块④下面也有那句「有新发现：…」，不放折叠、不放链接。"""
        _, result = both(())
        self.assertEqual(result.state, ms.EMPTY)
        html = dnv.recent_fold(result)
        self.assertIn("有新发现：发给运营，在运营面板这个项目的「策略记的发现」里加", html)
        self.assertNotIn("<details", html)
        self.assertNotIn("<a ", html)

    def test_link_opens_only_http(self):
        rows = [finding(1, -1, "示例发现一", link="https://demo.example.cn/a"),
                finding(2, -2, "示例发现二", link="javascript:alert(1)")]
        items = self.items(dnv.recent_fold(both(rows)[1]))
        self.assertEqual(items[0], f"{mmdd(-1)} · DEMO · 发现 · 示例发现一 · <a href='https://demo.example.cn/a' "
                                   "target=_blank rel='noopener noreferrer'>打开</a>")
        self.assertEqual(items[1], f"{mmdd(-2)} · DEMO · 发现 · 示例发现二")

    def test_on_the_page_right_under_block_four(self):
        html = page(direction_html="<h2 id=s-direction>块四</h2>", notes_fold="<details class=fold>示例</details>",
                    search_daily_html="<h2 id=s-search>搜索可见</h2>")
        self.assertIn("<h2 id=s-direction>块四</h2><details class=fold>示例</details><h2 id=s-search>", html)


# ---------- 清单③ ----------


class TestCommentList(unittest.TestCase):
    def test_one_line_per_project_with_a_direction(self):
        rows = [direction(1, -2, "主推 示例方向甲"), direction(2, -10, "主推 示例方向乙", code="DEMO2"),
                knowledge(3, -1, code="DEMO2")]
        self.assertEqual(dnv.comment_lines(both(rows)[1]),
                         f"<p class=strat-dy><b>DEMO</b> 本周方向（{mmdd(-2)}）：主推 示例方向甲</p>"
                         f"<p class=strat-dy><b>DEMO2</b> 本周方向（{mmdd(-10)}）：主推 示例方向乙"
                         "（10 天前，可能过期）</p>")
        self.assertIn("（8 天前，可能过期）", dnv.comment_lines(both([direction(1, -8)])[1]))
        self.assertNotIn("可能过期", dnv.comment_lines(both([direction(1, -7)])[1]))
        self.assertEqual(dnv.comment_lines(both([knowledge(1, -1)])[1]), "", "没人写过方向：不写")

    def test_it_sits_under_the_heading_paragraph(self):
        line = "<p class=strat-dy><b>DEMO</b> 本周方向（12-10）：示例方向甲</p>"
        html = page(notes_comment=line)
        start = html.index("<h2 id=s-cmt>")
        sub_end = html.index("不设行数上限。</p>", start) + len("不设行数上限。</p>")
        self.assertEqual(html[sub_end:sub_end + len(line)], line)
        self.assertEqual(html.replace(line, ""), page())


# ---------- 「复制小结」----------


def summary_text(html: str) -> str:
    found = re.search(r"<textarea id=copySummary[^>]*>(.*?)</textarea>", html, re.S).group(1)
    return panel_view.html.unescape(found)


class TestSummary(unittest.TestCase):
    def test_two_sentences_right_after_the_first_one(self):
        rows = golden_rows() + [direction(4, -2, "主推 示例方向甲\n停 示例方向乙"), direction(5, -9, "示例方向丙",
                                                                                     code="DEMO2")]
        found, result = both(rows, golden_tables() + [DEMO2], GOLDEN_SPANS)
        html = page(notes_head=mv.head(found), notes_summary=dnv.summary_lines(found, result),
                    summary_blocks=[("块一的问题", [("DEMO_phase2", "示例一句")])])
        lines = summary_text(html).split("\n")
        self.assertTrue(lines[0].startswith("策略面板小结（内部，勿外发）"))
        self.assertTrue(lines[1].startswith("今天要你定的："))
        self.assertEqual(lines[2], "14 天内要到的：12-20 · DEMO · 中期汇报 · 剩 9 天；"
                                   "12-21 · DEMO · 爆贴截止 4/6（含铺评） · 剩 10 天；12-21 · DEMO · 篇数截止 8/12 · 剩 10 天")
        self.assertEqual(lines[3], "本周方向：DEMO 主推 示例方向甲 停 示例方向乙；DEMO2 示例方向丙（9 天前）")
        self.assertEqual(lines[4:], ["块一的问题", "DEMO_phase2：示例一句"])

    def test_byte_identical_when_the_table_is_missing(self):
        for snapshot in (None, notes((), "missing", location=None), notes((), "loading", location=None)):
            with self.subTest(state=getattr(snapshot, "state", None)):
                found = ms.build(snapshot, summary.Overview(projects=[DEMO]), Settings(), [], {}, now_ms=NOW)
                self.assertEqual(dnv.summary_lines(found, dn.build(found)), [])
        self.assertEqual(dnv.summary_lines(None, None), [])
        self.assertEqual(page(notes_summary=[]), page())
        self.assertEqual(panel_view._strat_summary("12:00", "", "<p>今天要你定的：没有。</p>", []),
                         panel_view._strat_summary("12:00", "", "<p>今天要你定的：没有。</p>", [], ()))

    def test_empty_error_and_failed_are_the_grey_line(self):
        found, result = both(())
        self.assertEqual(dnv.summary_lines(found, result), ["项目要事表还空着"])
        found = ms.build(notes((), "deleted"), summary.Overview(projects=[DEMO]), Settings(), [], {}, now_ms=NOW)
        self.assertEqual(dnv.summary_lines(found, dn.build(found)), ["项目要事这次没读到"])
        self.assertEqual(dnv.summary_lines(None, None, failed=True), ["项目要事这次没算出来"])

    def test_no_direction_anywhere(self):
        found, result = both([row(1, 日期=day(3))])
        self.assertEqual(dnv.summary_lines(found, result),
                         [f"14 天内要到的：{mmdd(3)} · DEMO · 示例节点一 · 剩 3 天", "本周方向：没写过"])
        self.assertIn("（8 天前）", dnv.direction_sentence(both([direction(1, -8)])[1]))
        self.assertNotIn("天前", dnv.direction_sentence(both([direction(1, -7)])[1]))


# ---------- 长的「内容」：只摆一句（显示上限）----------

LONG = "示例纪要" * 20                                          # 80 个字
MINUTES = "\n\n  第一段 示例方向甲   主推  \n" + "示例纪要正文" * 60 + "\n停 示例方向乙"


class TestLongContent(unittest.TestCase):
    def test_brief_and_whole(self):
        self.assertEqual(dn.brief(LONG), LONG[:60] + "…")
        self.assertEqual(dn.brief("示" * 60), "示" * 60, "正好 60 字不截")
        self.assertEqual(dn.brief(MINUTES), "第一段 示例方向甲 主推", "第一行非空的那一行，空白并成一个")
        self.assertEqual(dn.brief(""), "")
        self.assertEqual(dn.brief(" \n \n"), "")
        self.assertEqual(dn.whole(LONG), LONG)
        full = dn.whole(MINUTES)
        self.assertEqual(len(full), 301)
        self.assertTrue(full.startswith("第一段 示例方向甲 主推 示例纪要正文") and full.endswith("…"))
        self.assertEqual(dn.whole("示" * 300), "示" * 300, "正好 300 字不截")
        self.assertEqual(dn.whole(MINUTES, dn.BRIEF_MAX), full[:60] + "…")

    def test_short_one_liners_are_as_before(self):
        self.assertEqual(dnv._said("  主推  示例方向甲 "), "主推 示例方向甲")

    def test_cut_at_sixty_full_text_in_the_title(self):
        html = dnv._said(LONG)
        self.assertEqual(html, f"<span title='{LONG}'>{LONG[:60]}…</span>")
        html = dnv._said(MINUTES)
        title = re.search(r"title='([^']*)'", html).group(1)
        self.assertEqual(title, dn.whole(MINUTES))
        self.assertLessEqual(len(title) - 1, 300, "title 最多 300 字（加一个「…」）")
        self.assertTrue(html.endswith(">第一段 示例方向甲 主推</span>"))

    def test_the_title_is_escaped(self):
        html = dnv._said("<b>示例</b>\n'第二行'<script>")
        self.assertNotIn("<b>", html)
        self.assertNotIn("<script>", html)
        self.assertEqual(html, "<span title='&lt;b&gt;示例&lt;/b&gt; &#x27;第二行&#x27;&lt;script&gt;'>"
                               "&lt;b&gt;示例&lt;/b&gt;</span>")

    def test_every_place_on_the_page_shows_one_line(self):
        rows = [direction(1, -1, MINUTES, link="https://demo.example.cn/a"), direction(2, -3, LONG),
                finding(3, -1, LONG), knowledge(4, -2, MINUTES)]
        found, result = both(rows)
        steer = result.steer["DEMO"]
        short_title = f"<span title='{e(dn.whole(MINUTES))}'>第一段 示例方向甲 主推</span>"
        long_title = f"<span title='{LONG}'>{LONG[:60]}…</span>"
        self.assertEqual(dnv.block_line(steer),
                         f"<p class=pc-do>本周方向（{mmdd(-1)}）：{short_title} · <a href='https://demo.example.cn/a' "
                         f"target=_blank rel='noopener noreferrer'>打开</a>"
                         f"<span class=pc-s>上一条（{mmdd(-3)}）：{long_title}</span></p>")
        self.assertEqual(dnv.comment_lines(result),
                         f"<p class=strat-dy><b>DEMO</b> 本周方向（{mmdd(-1)}）：{short_title}</p>")
        fold = dnv.recent_fold(result)
        self.assertIn(f"<li>{mmdd(-1)} · DEMO · 发现 · {long_title}</li>", fold)
        self.assertIn(f"<li>{mmdd(-2)} · DEMO · 知识 · {short_title}</li>", fold)
        self.assertNotIn("示例纪要正文", re.sub(r"title='[^']*'", "", block(block_project(), steer) + fold))

    def test_the_copied_summary_is_cut_at_sixty(self):
        found, result = both([direction(1, -1, MINUTES), direction(2, -1, "主推 示例方向丙", code="DEMO2")])
        self.assertEqual(dnv.direction_sentence(result),
                         f"本周方向：DEMO {dn.whole(MINUTES)[:60]}…；DEMO2 主推 示例方向丙")
        self.assertEqual(dnv.summary_lines(found, result)[1], dnv.direction_sentence(result))

    def test_picked_compares_the_short_line_not_the_whole_text(self):
        self.assertFalse(dn.picked("示例方向乙", MINUTES), "只在全文后面出现的不算")
        self.assertTrue(dn.picked("示例方向甲", MINUTES))
        self.assertFalse(dn.picked(dt.A, "示" * 59 + dt.A), "截掉的那一段里的不算")
        steer = steer_of(f"主推 {dt.A}\n" + "示例纪要正文" * 20 + f"\n停 {dt.C}")
        html = block(block_project(), steer)
        self.assertIn(f"<td>{dt.A} <span class=chip>本周定的</span></td>", html)
        self.assertIn(f"<td>{dt.C}</td>", html, "第二行以后的不标")

    def test_the_json_keeps_the_whole_text(self):
        result = both([direction(1, -1, MINUTES), finding(2, -1, LONG)])[1]
        self.assertEqual(dn.directions_json(result)[0]["direction"]["text"], MINUTES.strip())
        self.assertEqual(dn.recent_json(result)["items"][0]["text"], LONG)


def e(text: str) -> str:
    return panel_view._e(text)


# ---------- 转义、链接 ----------


class TestEscaping(unittest.TestCase):
    def test_script_text_and_javascript_links(self):
        rows = [direction(1, -1, "<script>alert(1)</script>", link="javascript:alert(1)"),
                direction(2, -3, "<b>示例</b>", link=" JavaScript:alert(2)"),
                finding(3, -1, "<script>alert(3)</script>", link="javascript:alert(3)"),
                knowledge(4, -1, "示例'知识", link="https://demo.example.cn/doc?a=1&b='2'")]
        found, result = both(rows)
        html = (dnv.block_line(result.steer["DEMO"]) + dnv.comment_lines(result) + dnv.recent_fold(result)
                + "".join(dnv.strip_lines(result).values()))
        self.assertNotIn("<script>", html)
        self.assertNotIn("<b>示例", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertIn("&lt;b&gt;示例&lt;/b&gt;", html)
        self.assertNotIn("javascript:", html.lower())
        self.assertIn("示例&#x27;知识 · <a href='https://demo.example.cn/doc?a=1&amp;b=&#x27;2&#x27;' target=_blank "
                      "rel='noopener noreferrer'>打开</a>", html)
        page_html = page(notes_summary=dnv.summary_lines(found, result), notes_comment=dnv.comment_lines(result),
                         notes_fold=dnv.recent_fold(result))
        self.assertNotIn("<script>alert", page_html, "小结里也转义")
        self.assertIn("本周方向：DEMO &lt;script&gt;alert(1)&lt;/script&gt;", page_html)

    def test_json_only_carries_http_links(self):
        rows = [direction(1, -1, link="javascript:alert(1)"), direction(2, -2, link="https://demo.example.cn/a"),
                finding(3, -1, link="JAVASCRIPT:alert(2)")]
        result = both(rows)[1]
        out = dn.directions_json(result)[0]
        self.assertEqual((out["direction"]["link"], out["previous"]["link"]), ("", "https://demo.example.cn/a"))
        self.assertEqual(dn.recent_json(result)["items"][0]["link"], "")


# ---------- /api/strategy ----------


class TestJson(unittest.TestCase):
    def test_directions_and_recent(self):
        rows = [direction(1, -9, "示例方向甲"), direction(2, -1, "示例方向乙"), knowledge(3, -31),
                finding(4, -2, "示例发现一", code="DEMO2")]
        result = both(rows)[1]
        self.assertEqual(dn.directions_json(result), [
            {"code": "DEMO", "direction": {"date": day(-1), "text": "示例方向乙", "link": ""},
             "previous": {"date": day(-9), "text": "示例方向甲", "link": ""},
             "direction_days": 1, "direction_stale": False, "knowledge_days": 31, "knowledge_stale": True},
            {"code": "DEMO2", "direction": None, "previous": None, "direction_days": None, "direction_stale": True,
             "knowledge_days": None, "knowledge_stale": True}])
        self.assertEqual(dn.recent_json(result), {"days": 14, "items": [
            {"date": day(-2), "code": "DEMO2", "kind": "发现", "text": "示例发现一", "link": ""}]})

    def test_not_ready_is_empty(self):
        for result in (None, dn.Result(state=ms.EMPTY), dn.Result(state=ms.ERROR)):
            with self.subTest(state=getattr(result, "state", None)):
                self.assertEqual(dn.directions_json(result), [])
                self.assertEqual(dn.recent_json(result), {"days": 14, "items": []})


class TestPurity(unittest.TestCase):
    def test_no_feishu_or_panel_imports(self):
        tree = ast.parse(pathlib.Path(dn.__file__).read_text(encoding="utf-8"))
        local, modules = set(), set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    local.update([node.module] if node.module else [a.name for a in node.names])
                else:
                    modules.add(node.module)
        self.assertEqual(local, {"board", "milestones", "period_check", "project_notes"})
        self.assertLessEqual(modules, {"__future__", "dataclasses", "datetime", "typing"})

    def test_no_new_style(self):
        for cls in ("pc-do", "pc-s", "strat-dy", "chip", "bad", "fold-why", "strat-others"):
            with self.subTest(cls=cls):
                self.assertRegex(panel_view._STYLE, rf"\.{cls}\b")


if __name__ == "__main__":
    unittest.main()
