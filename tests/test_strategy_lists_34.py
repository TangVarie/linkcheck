"""策略面板清单③「评论区要动的」、清单④「掉了的帖」的单测（计划 1d）。

全是编的数据：项目A / 项目B，素人编号 S-1001 这种，表 tblA / tblB。辅助函数和时钟（NOW = 北京时间
12-08 14:00）借 tests/test_strategy.py 的，上一次结算的名单借 tests/test_no_pin.py 的。

钉的几件事：
* ③ 范围：勾了巡查、归档线以内（「老帖继续查」名单上的算线内），负面状态是「有负面」（日报「仍有负面」同一个
  判法），或评论状态**精确**是机器写的「没有显示」（和清单②「评论没显示」同一个判法）；两个平台都在；
  已归档的只数不列；
* ③ 下一步：有负面 → 转交评论区；评论没显示 → 补评或改评；两样都有两个都写；挂着链接失效的只写「链接失效，
  见掉了的帖」、排最后（评论状态停在失效之前）；表头那句的数缺列写待核实，不写 0；
* ③ 本周方向不写占位的话（12-10 改版删掉了「还没有地方登记」那一句），没有输入框；
* ④ 范围：链接失效、风控中（日报那两样，全表）、疑似限流（流量状态里的标签）；两个平台都在；归档线以内的
  按项目分块、每个项目先显示 5 行、其余收进 <details>；已归档的整块收起来；两块加起来就是日报的数；
* ④ 「上次结算后新出现」：只比失效、风控，和项目条、日报同一份名单（daily_report.new_ids / new_flags）；
  没有名单写待核实、刚结算写还在记，不写 0；疑似限流比不了；
* 缺列写「待核实」，空着写「没判」，从不写 0；评论数后面写那个数量到的时刻（评论数观测时间），没有就写检查时刻
  加「或更早」，不给旧数盖新时间；
* 「链接失效」按巡查状态判、又没有「流量状态」那一列时不炸（疑似限流判不了，line.throttled 留 None）；
* 页面还是只读：不多按钮、表单、fetch，不多读飞书；第一屏那句话多两个跳转链接。
"""

import json
import re
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from xhsearch import daily_report, keep, panel, panel_view, strategy, summary
from xhsearch.config import Settings

from tests.test_no_pin import CLOSE_MS, stored
from tests.test_panel import GOOD_PASSWORD
from datetime import timedelta

from tests.test_strategy import (F, NOW, NOW_MS, PERSONA, FrozenDatetime, SpyTable, build, dy, ms,
                                 rec, snap, visible_text, xhs)

NEG = {F.negative_status: "有负面"}
HIDDEN = {F.comment_status: "没有显示"}


def page(board, settings=None) -> str:
    return panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp(),
                                    settings=settings)


def section(html: str, anchor: str) -> str:
    """一张清单那一块：从它的 <h2> 到下一个 <h2>（或页面脚本之前）。"""
    start = html.index(f"<h2 id={anchor}>")
    ends = [i for i in (html.find("<h2 ", start + 1), html.find("<script>", start)) if i > 0]
    return html[start:min(ends) if ends else len(html)]


def with_close(*snaps, base=None, settling=False):
    """接了结算记录的面板：base = {table_id: 那一次记下的 ids}。"""
    records = {tid: stored(ids) for tid, ids in (base or {}).items()}
    overview = summary.Overview(projects=list(snaps), generated_at=NOW)
    return strategy.build(overview, Settings(), now=NOW,
                          last_close=strategy.LastClose(CLOSE_MS, records, settling=settling))


# ---------------------------------------------------------------- 清单③：范围和下一步

class TestCommentScope(unittest.TestCase):
    def ids(self, *records, **kw):
        return [r.record_id for r in build(snap(list(records), **kw)).comments]

    def test_negative_or_not_shown_only(self):
        board = build(snap([
            rec("neg", xhs(1), days=2, **NEG),
            rec("hid", xhs(2), days=3, **HIDDEN),
            rec("shown", xhs(3), days=4, **{F.comment_status: "显示评论",
                                            F.negative_status: "无负面"}),
            rec("manual", xhs(4), days=5, **{F.comment_status: "改评发布"}),
            rec("blank", xhs(5), days=6),
        ]))
        self.assertEqual(sorted(r.record_id for r in board.comments), ["hid", "neg"])

    def test_not_shown_is_the_exact_machine_value_shared_with_list_two(self):
        settings = Settings()
        for value, want in (("没有显示", True), ("没有显示 ", False), ("显示评论", False),
                            ("改评发布", False), ("", False)):
            row = summary.ReportRow(record_id="r", post_key="k", last_checked_ms=None,
                                    successfully_checked=True, negative_found=False,
                                    negative_digest_count=None, negative_count_lower_bound=False,
                                    comment_status=value)
            self.assertEqual(strategy.comment_hidden(row, settings), want, repr(value))
        # 清单②「评论没显示」用的是同一个判法：同一行在两张清单里说法一致。
        board = build(snap([rec("r", xhs(1), days=1, comments=5, **HIDDEN)]))
        self.assertEqual(board.new_posts[0].reasons, [strategy.REASON_HIDDEN])
        self.assertTrue(board.comments[0].hidden)

    def test_negative_is_the_daily_report_flag(self):
        """有负面 = ReportRow.negative_found（日报「仍有负面的帖子」数的就是它）。"""
        project = snap([rec("n", xhs(1), **NEG), rec("x", xhs(2), **{F.negative_status: "无负面"})])
        flagged = [r.record_id for r in project.report_rows if r.negative_found]
        self.assertEqual([r.record_id for r in build(project).comments if r.negative], flagged)

    def test_both_platforms_monitored_only(self):
        project = snap([rec("x", xhs(1), days=2, **NEG), rec("d", dy(2), days=1, **HIDDEN)])
        project.report_rows.extend(summary.build_report_rows(
            [rec("adhoc", xhs(3), days=1, checked_hours=1, **NEG)], Settings(), now=NOW,
            adhoc=True))
        board = build(project)
        self.assertEqual(sorted((r.record_id, r.platform) for r in board.comments),
                         [("d", "douyin"), ("x", "xhs")])
        self.assertIn("看帖子</a> <span class=chip>抖音</span>", section(page(board), "s-cmt"))

    def test_archived_rows_are_only_counted(self):
        board = build(snap([rec("in", xhs(1), days=30, **NEG),
                            rec("old", xhs(2), days=31, **NEG),
                            rec("old2", xhs(3), days=50, **HIDDEN)]))
        self.assertEqual([r.record_id for r in board.comments], ["in"])
        self.assertEqual(board.comment_archived, 2)
        self.assertIn("已归档的另有 2 篇有负面或评论没显示，机器不再自动查",
                      visible_text(section(page(board), "s-cmt")))

    def test_kept_old_posts_stay_inside(self):
        book = keep.parse_value({"xhs:" + f"{2:024x}": {"at": NOW_MS - 1000, "aka": []}})
        board = build(snap([rec("old", xhs(2), days=40, **NEG)], kept=book))
        self.assertEqual([r.record_id for r in board.comments], ["old"])
        self.assertTrue(board.comments[0].kept)
        self.assertIn("老帖·继续查", section(page(board), "s-cmt"))

    def test_next_steps(self):
        self.assertEqual(strategy.comment_steps(True, False), ["转交评论区"])
        self.assertEqual(strategy.comment_steps(False, True), ["补评或改评"])
        self.assertEqual(strategy.comment_steps(True, True), ["转交评论区", "补评或改评"])
        self.assertEqual(strategy.comment_steps(False, False), [])
        board = build(snap([rec("both", xhs(1), days=1, **NEG, **HIDDEN)]))
        self.assertIn("<td class='nowrap c-next'><b>转交评论区、补评或改评</b></td>",
                      section(page(board), "s-cmt"))

    def test_negative_first_then_newest(self):
        board = build(snap([rec("h-new", xhs(1), days=1, **HIDDEN),
                            rec("n-old", xhs(2), days=9, **NEG),
                            rec("both", xhs(3), days=5, **NEG, **HIDDEN),
                            rec("h-old", xhs(4), days=7, **HIDDEN)]),
                      snap([rec("b-neg", xhs(5), days=2, **NEG)], label="项目B",
                           table_id="tblB"))
        self.assertEqual([r.record_id for r in board.comments],
                         ["b-neg", "both", "n-old", "h-new", "h-old"])

    def test_dead_posts_stay_counted_but_get_no_comment_work(self):
        """失效那一趟取不到评论页，评论状态、负面停在失效之前：照样列、照样算进有负面（和日报对得上），
        下一步换成「已失效，见掉了的帖」，排最后；同时挂着风控中的标出来，下一步照常。"""
        board = build(snap([rec("dead", xhs(1), days=1, tags=["链接失效", "风控中"], **NEG, **HIDDEN),
                            rec("risk", xhs(2), days=6, tags=["风控中"], **NEG),
                            rec("ok", xhs(3), days=9, **HIDDEN)]))
        self.assertEqual([r.record_id for r in board.comments], ["risk", "ok", "dead"])
        rows = {r.record_id: r for r in board.comments}
        self.assertEqual((rows["dead"].drops, rows["dead"].next_steps),
                         (["link_dead", "risk"], ["已失效，见掉了的帖"]))
        self.assertEqual((rows["risk"].drops, rows["risk"].next_steps), (["risk"], ["转交评论区"]))
        self.assertEqual(rows["ok"].drops, [])
        self.assertEqual(strategy.comment_steps(True, True, dead=True), ["已失效，见掉了的帖"])
        html = section(page(board), "s-cmt")
        self.assertIn("<td class='nowrap c-next'><b>已失效，见掉了的帖</b> "
                      "<span class=chip>风控中</span></td>", html)
        self.assertIn("<td class='nowrap c-next'><b>转交评论区</b> <span class=chip>风控中</span></td>",
                      html)
        text = visible_text(html)
        self.assertIn("（有负面 2 篇、评论没显示 2 篇，其中 1 篇已失效，一篇可以两样都有）", text)
        self.assertNotIn("补评或改评</b> <span class=chip>已失效", html)
        payload = strategy.board_json(board)
        self.assertEqual(payload["comments"][-1]["drops"], ["link_dead", "risk"])
        self.assertEqual(payload["comments"][-1]["next_steps"], ["已失效，见掉了的帖"])


# ---------------------------------------------------------------- 清单③：格子和页面

class TestCommentCells(unittest.TestCase):
    def test_row_cells(self):
        board = build(snap([rec("r", xhs(1), days=2, persona="S-1001", comments=40,
                                checked_hours=2, **NEG, **{F.comment_status: "显示评论"},
                                **{F.count_observed_at: ms(NOW - timedelta(hours=2))})]))
        html = section(page(board), "s-cmt")
        self.assertIn("<th>项目</th><th>素人编号</th><th>帖子</th><th>发布第几天</th>"
                      "<th>评论数（几点查的）</th><th>评论显示了没有</th><th>负面</th><th>下一步</th>",
                      html)
        body = visible_text(html[html.index("<tbody>"):html.index("</tbody>")])
        for piece in ("项目A", "表里这一行", "S-1001", "看帖子", "第 2 天", "40（12:00）", "显示评论",
                      "有负面", "转交评论区"):
            self.assertIn(piece, body)
        self.assertIn("<span class=bad>有负面</span>", html)
        self.assertIn(f"href='{xhs(1)}'", html)

    def test_blank_cell_is_not_judged_and_missing_column_is_unknown(self):
        blank = section(page(build(snap([rec("r", xhs(1), days=1, **HIDDEN)]))), "s-cmt")
        self.assertIn("<td class='nowrap c-neg'><span class=muted>没判</span></td>", blank)
        project = snap([rec("r", xhs(1), days=1, **HIDDEN)])
        project.columns = frozenset({F.link, F.publish_time, F.comment_count, F.last_updated,
                                     F.comment_status, PERSONA})
        board = build(project)
        self.assertEqual(board.comments[0].missing, frozenset({F.negative_status}))
        self.assertEqual(board.comment_gaps, [("项目A", "表里没有「负面状态」那一列，判不全")])
        html = section(page(board), "s-cmt")
        self.assertIn("<td class='nowrap c-neg'><span class=muted title='这张表里没有这一列'>待核实"
                      "</span></td>", html)
        self.assertIn("名单可能不全，项目A表里没有「负面状态」那一列，判不全。", visible_text(html))
        self.assertNotIn(">0<", html)
        # 表头那句：唯一一张表没有「负面状态」→ 有负面整个待核实，不写「有负面 0 篇」。
        self.assertIn("（有负面待核实、评论没显示 1 篇，", visible_text(html))
        self.assertNotIn("有负面 0 篇", visible_text(html))
        # 两张表一张缺：只数有那一列的，缺的那个项目写出来。
        other = snap([rec("b", xhs(2), days=1, **NEG)], label="项目B", table_id="tblB")
        text = visible_text(section(page(build(project, other)), "s-cmt"))
        self.assertIn("（有负面 1 篇（项目A待核实）、评论没显示 1 篇，", text)

    def test_empty_list_is_only_a_conclusion_with_complete_data(self):
        clean = visible_text(section(page(build(snap([rec("r", xhs(1))]))), "s-cmt"))
        self.assertIn("归档线以内没有有负面或评论没显示的帖子。", clean)
        broken = summary.ProjectSnapshot(label="项目B", app_token="bascB", table_id="tblB",
                                         error="读记录失败：超时")
        text = visible_text(section(page(build(snap([rec("r", xhs(1))]), broken)), "s-cmt"))
        self.assertIn("暂时没查到有负面或评论没显示的帖子，但这不是结论："
                      "1 个项目这一趟没读全，它们的帖子不在这里：项目B。", text)

    def test_heading_count_is_unknown_when_tables_were_not_read(self):
        """表头那句：一张表都没读全 → 两个数都待核实，不写「有负面 0 篇」；读全一部分 → 数后面点名没读全的项目。"""
        broken = summary.ProjectSnapshot(label="项目B", app_token="bascB", table_id="tblB",
                                         error="读记录失败：超时")
        text = visible_text(section(page(build(broken)), "s-cmt"))
        self.assertIn("（有负面待核实、评论没显示待核实，", text)
        self.assertNotIn(" 0 篇", text)
        text = visible_text(section(page(build(snap([rec("r", xhs(1), **NEG)]), broken)), "s-cmt"))
        self.assertIn("（有负面 1 篇（项目B待核实）、评论没显示 0 篇（项目B待核实），", text)

    def test_weekly_direction_has_no_placeholder(self):
        """本周方向等策略版本页做出来再显示：12-10 改版删掉了占位的那一句，也不放输入框、不编一个来源。"""
        html = section(page(build(snap([rec("r", xhs(1), **NEG)]))), "s-cmt")
        self.assertNotIn("本周方向", html)
        for tag in ("<input", "<form"):
            self.assertNotIn(tag, html)
        # 12-13 夜（S-3 按建议）：唯一的按钮和 textarea 是「复制要转交的」（只读、藏着，复制素人编号和链接）。
        self.assertEqual(re.findall(r"<button\b[^>]*>", html), ["<button type=button class=sm data-copy=copyComments>"])
        self.assertEqual(re.findall(r"<textarea\b[^>]*>", html),
                         ["<textarea id=copyComments class=daily-text readonly hidden>"])

    def test_says_what_the_next_steps_mean(self):
        text = visible_text(section(page(build(snap([rec("r", xhs(1), **NEG)]))), "s-cmt"))
        self.assertIn("下一步：有负面的转交评论区，我们铺的评论没显示的补评或改评，两样都有的两样都写；"
                      "已失效的不动评论区。", text)
        self.assertIn("这一页不读转交记录：已经转交过、还在等评论区处理的照样列着", text)
        # 12-13 夜（S-3 按建议）：转交归监控投流，策略把要转交的行复制发给他；不再教策略去监控面板点。
        # 复核后：按钮叫「复制要转交的」、只复制要转交的行；说法只在小标里说一次，说明里不重复。
        self.assertIn("「转交评论区」由监控投流在监控面板上转交。「补评或改评」", text)
        self.assertIn("要转交的行：点「复制要转交的」发给监控投流。", text)
        self.assertEqual(text.count("发给监控投流"), 2, "小标一次 + 刷新那句一次")
        self.assertNotIn("复制这几条", text)
        self.assertNotIn("拼好转交单", text)

    def test_copy_takes_only_the_rows_to_hand_off(self):
        """12-13 夜复核：「复制要转交的」只复制有负面、没失效的行（下一步里有「转交评论区」）；只补评或改评的、
        已失效的不进，免得监控投流把它们也当成要转交的。按钮旁边写明复制几条。"""
        board = build(snap([rec("neg", xhs(1), days=1, persona="S-1041", **NEG),
                            rec("both", xhs(2), days=2, persona="S-1042", **NEG, **HIDDEN),
                            rec("hid", xhs(3), days=3, persona="S-1043", **HIDDEN),
                            rec("dead", xhs(4), days=4, persona="S-1044", tags=["链接失效"], **NEG)]))
        self.assertEqual(len(board.comments), 4)
        self.assertEqual([r.record_id for r in strategy.handoff_rows(board.comments)], ["neg", "both"])
        html = section(page(board), "s-cmt")
        copied = re.search(r"<textarea id=copyComments[^>]*>(.*?)</textarea>", html, re.S).group(1)
        self.assertEqual(copied, f"S-1041 {xhs(1)}\nS-1042 {xhs(2)}")
        for persona in ("S-1043", "S-1044"):
            self.assertNotIn(persona, copied)
        self.assertIn("<button type=button class=sm data-copy=copyComments>复制要转交的</button>", html)
        self.assertIn("只复制要转交评论区的 2 条（有负面、没失效）", visible_text(html))

    def test_no_copy_button_when_nothing_to_hand_off(self):
        """名单里只有补评或改评的、已失效的：没有要转交的，不放按钮、不说「要转交的行」。"""
        board = build(snap([rec("hid", xhs(3), days=3, **HIDDEN),
                            rec("dead", xhs(4), days=4, tags=["链接失效"], **NEG)]))
        html = section(page(board), "s-cmt")
        self.assertNotIn("data-copy=copyComments", html)
        self.assertNotIn("<textarea", html)
        self.assertNotIn("要转交的行", visible_text(html))

    def test_escaped(self):
        html = section(page(build(snap([rec("r", xhs(1), persona="<b>S</b>", **NEG,
                                            **{F.comment_status: "<i>改评</i>"})]))), "s-cmt")
        self.assertNotIn("<b>S</b>", html)
        self.assertNotIn("<i>改评", html)
        self.assertIn("&lt;b&gt;S&lt;/b&gt;", html)


# ---------------------------------------------------------------- 清单④：范围

def dropping():
    """项目A：线内失效 6 行（d1 是上一次结算之后才挂上的）、风控 2 行（一行同时失效）、疑似限流 1 行（抖音），
    已归档的失效 1 行；还有一行巡查状态「疑似受限」、一行没事的。"""
    return snap([
        rec("d1", xhs(1), days=3, persona="S-1001", tags=["链接失效"]),
        rec("d2", xhs(2), days=6, persona="S-1002", tags=["风控中"]),
        rec("d3", dy(3), days=2, persona="S-1003", tags=["疑似限流", "评估中"]),
        rec("d4", xhs(4), days=8, persona="S-1004", tags=["链接失效", "风控中"]),
        rec("d5", xhs(5), days=9, persona="S-1005", tags=["链接失效"]),
        rec("d6", xhs(6), days=10, persona="S-1006", tags=["链接失效"]),
        rec("d7", xhs(7), days=12, persona="S-1007", tags=["链接失效"]),
        rec("d8", xhs(8), days=13, persona="S-1008", tags=["链接失效"]),
        rec("old", xhs(9), days=45, persona="S-1009", tags=["链接失效"], checked_hours=600),
        rec("suspect", xhs(10), days=2, **{F.refresh_status: "疑似受限"}),
        rec("ok", xhs(11), days=2, tags=["爆贴"]),
    ])


def base_without(project, *gone):
    """上一次结算的名单：此刻的名单拿掉 gone 那几行（它们就是结算之后新挂上的）。"""
    ids = summary.report_flags(project, Settings())["ids"]
    return {k: [i for i in v if i not in gone] if isinstance(v, list) else v
            for k, v in ids.items()}


class TestDropScope(unittest.TestCase):
    def test_three_states_both_platforms_archived_apart(self):
        board = build(dropping())
        self.assertEqual(sorted(r.record_id for r in board.dropped),
                         ["d1", "d2", "d3", "d4", "d5", "d6", "d7", "d8"])
        self.assertEqual([r.record_id for r in board.dropped_archived], ["old"])
        rows = {r.record_id: r for r in (*board.dropped, *board.dropped_archived)}
        self.assertEqual(rows["d4"].states, ["link_dead", "risk"])
        self.assertEqual(rows["d4"].names, ["待确认", "风控中"])
        self.assertEqual((rows["d3"].states, rows["d3"].platform), (["throttled"], "douyin"))
        self.assertTrue(rows["old"].archived)
        self.assertNotIn("suspect", rows, "巡查状态「疑似受限」是机器还没下结论，不算掉了")

    def test_adds_up_to_the_daily_report_numbers(self):
        """线内 + 已归档 = 项目条（日报）的失效、风控数。"""
        project = dropping()
        board = build(project)
        counts = summary.report_flags(project, Settings())["counts"]
        line = board.projects[0]
        every = [*board.dropped, *board.dropped_archived]
        for key in ("link_dead", "risk"):
            self.assertEqual(sum(key in r.states for r in every), counts[key], key)
        self.assertEqual((line.link_dead, line.risk, line.throttled), (7, 2, 1))

    def test_exact_tag_names_only_and_renamed_tags_follow_settings(self):
        board = build(snap([rec("a", xhs(1), tags=["链接失效?"]), rec("b", xhs(2), tags=["风控"]),
                            rec("c", xhs(3), tags=["限流"])]))
        self.assertEqual(board.dropped, [])
        settings = Settings()
        settings.tags.throttled = "限流了"
        board = build(snap([rec("c", xhs(3), tags=["限流了"])], settings=settings),
                      settings=settings)
        self.assertEqual(board.dropped[0].names, ["限流了"])

    def test_dead_by_status_when_the_tag_is_off(self):
        """「链接失效」标签配成空串时，失效按巡查状态「已失效」数（flag_tests 那个判法），名字也这么写。"""
        settings = Settings()
        settings.tags.link_dead = ""
        board = build(snap([rec("g", xhs(1), **{F.refresh_status: "已失效"})], settings=settings),
                      settings=settings)
        self.assertEqual(board.dropped[0].names, ["已失效（巡查状态）"])

    def test_dead_by_status_without_the_tag_column_does_not_crash(self):
        """失效按巡查状态判（读得到）、表里又没有「流量状态」（疑似限流判不了）：失效照列，疑似限流的数留
        None（待核实），不拿 None 去加。"""
        settings = Settings()
        settings.tags.link_dead = ""
        project = snap([rec("g", xhs(1), **{F.refresh_status: "已失效"})], settings=settings)
        project.report_tags_available = False
        board = build(project, settings=settings)
        self.assertEqual([(r.record_id, r.states) for r in board.dropped], [("g", ["link_dead"])])
        self.assertIsNone(board.projects[0].throttled)
        self.assertEqual(board.projects[0].link_dead, 1)
        self.assertIn("已失效（巡查状态）", section(page(board, settings), "s-drop"))
        json.dumps(strategy.board_json(board))

    def test_monitored_only(self):
        project = snap([rec("a", xhs(1), tags=["链接失效"])])
        project.report_rows.extend(summary.build_report_rows(
            [rec("b", xhs(2), tags=["链接失效"], checked_hours=1)], Settings(), now=NOW,
            adhoc=True))
        self.assertEqual([r.record_id for r in build(project).dropped], ["a"])

    def test_missing_tag_column_is_unknown(self):
        project = snap([rec("a", xhs(1), tags=["链接失效"])])
        project.report_tags_available = False
        board = build(project)
        self.assertEqual(board.dropped, [])
        self.assertIsNone(board.projects[0].throttled)
        self.assertEqual(board.drop_gaps,
                         [("项目A", "待确认、风控中、疑似限流待核实（表里没有「流量状态」那一列）")])
        text = visible_text(section(page(board), "s-drop"))
        self.assertIn("暂时没查到掉了的帖，但这不是结论：项目A待确认、风控中、疑似限流待核实", text)

    def test_throttled_only_project_is_not_quiet(self):
        """近 30 天没发帖、只挂着疑似限流的项目：清单④里有它的行，就不能进「什么都没有」那一行。"""
        board = build(snap([rec("t", xhs(1), days=40, tags=["疑似限流"])]))
        self.assertEqual([p.label for p in board.others], ["项目A"])
        self.assertEqual(board.quiet, [])
        self.assertIn("疑似限流 1", visible_text(page(board)))


# ---------------------------------------------------------------- 清单④：上次结算后新出现

class TestDropNew(unittest.TestCase):
    def test_row_marks_are_the_report_numbers(self):
        project = dropping()
        board = with_close(project, base={"tblA": base_without(project, "d1", "d4")})
        marks = {r.record_id: r.new for r in (*board.dropped, *board.dropped_archived)}
        self.assertEqual((marks["d1"], marks["d4"], marks["d2"], marks["old"]), (True, True, False,
                                                                                  False))
        self.assertIsNone(marks["d3"], "只挂着疑似限流：结算不记它，比不了")
        line = board.projects[0]
        self.assertEqual((line.new["link_dead"], line.new["risk"]), (2, 1))
        every = [*board.dropped, *board.dropped_archived]
        for key in ("link_dead", "risk"):
            self.assertEqual(sum(r.new is True and key in r.states for r in every),
                             line.new[key], key)

    def test_new_ids_is_what_new_flags_counts(self):
        now = {"link_dead": ["a", "b", "c"], "risk": ["b"], "no_pin": ["x"]}
        base = {"link_dead": ["a"], "risk": ["b"], "no_pin": [], "no_pin_archived": ["x"]}
        fresh = daily_report.new_ids(now, base)
        self.assertEqual(fresh["link_dead"], {"b", "c"})
        self.assertEqual(fresh["no_pin"], set(), "线内和已归档合起来比")
        self.assertIsNone(fresh["hot"])
        self.assertEqual(daily_report.new_flags(now, base),
                         {k: None if v is None else len(v) for k, v in fresh.items()})
        self.assertIsNone(daily_report.new_ids(now, None))

    def test_new_first_then_newest_and_marked_red(self):
        project = dropping()
        board = with_close(project, base={"tblA": base_without(project, "d7")})
        self.assertEqual([r.record_id for r in board.dropped][:3], ["d7", "d3", "d1"])
        html = section(page(board), "s-drop")
        self.assertEqual(html.count("<span class=bad>上次结算后新出现</span>"), 1)
        self.assertIn("项目A：8 条（待确认 6、风控中 2、疑似限流 1），其中 1 条上次结算后新出现",
                      visible_text(html))

    def test_top_sentence(self):
        project = dropping()
        board = with_close(project, base={"tblA": base_without(project, "d1")})
        text = visible_text(section(page(board), "s-drop"))
        self.assertIn("比 12-07 16:00 结算新出现：失效 1 条、风控 0 条。疑似限流结算时不记，新出现几条比不了。",
                      text)

    def test_first_comparison_after_deploy_is_unknown_not_zero(self):
        """上线后第一次比（那一次结算没记下名单）：待核实；刚结算、还在记：还在记；没接结算记录：说没接。
        某一样那一次没记：那个项目待核实，不算进合计。"""
        project = dropping()
        unknown = with_close(project)
        self.assertTrue(all(r.new is None for r in unknown.dropped))
        text = visible_text(section(page(unknown), "s-drop"))
        self.assertIn("比 12-07 16:00 结算新出现几条待核实。", text)
        self.assertNotIn("失效 0 条", text)
        self.assertNotIn("上次结算后新出现</span>", section(page(unknown), "s-drop"))
        settling = visible_text(section(page(with_close(project, settling=True)), "s-drop"))
        self.assertIn("比 12-07 16:00 结算新出现几条还在记，稍后再看。", settling)
        unwired = visible_text(section(page(build(project)), "s-drop"))
        self.assertIn("比上次结算新出现几条待核实：这个面板没接结算记录。", unwired)
        other = snap([rec("b1", xhs(21), tags=["风控中"])], label="项目B", table_id="tblB")
        half = with_close(project, other, base={"tblA": base_without(project, "d1")})
        self.assertIn("比 12-07 16:00 结算新出现：失效 1 条、风控 0 条（项目B待核实，没算进来）。",
                      visible_text(section(page(half), "s-drop")))
        partial = base_without(project, "d1")
        partial.pop("risk")
        board = with_close(project, other, base={"tblA": partial, "tblB": base_without(other, "b1")})
        rows = {r.record_id: r.new for r in board.dropped}
        self.assertEqual((rows["d1"], rows["d2"], rows["d4"]), (True, None, None))
        # 项目A知道新失效 1 条、不知道风控：整个项目不算进合计，免得一边算进、一边写待核实。
        text = visible_text(section(page(board), "s-drop"))
        self.assertIn("比 12-07 16:00 结算新出现：失效 0 条、风控 1 条（项目A待核实，没算进来）。", text)

    def test_unread_projects_are_named_not_silently_dropped(self):
        project = dropping()
        broken = summary.ProjectSnapshot(label="项目B", app_token="bascB", table_id="tblB",
                                         error="读记录失败：超时")
        board = with_close(project, broken, base={"tblA": base_without(project, "d1")})
        text = visible_text(section(page(board), "s-drop"))
        self.assertIn("比 12-07 16:00 结算新出现：失效 1 条、风控 0 条（项目B这一趟没读全，没算进来）。", text)
        alone = visible_text(section(page(with_close(broken)), "s-drop"))
        self.assertIn("比 12-07 16:00 结算新出现几条待核实（项目B这一趟没读全）。", alone)

    def test_quiet_projects_are_compared_not_unknown(self):
        """项目都进了「什么都没有」那一行（只剩名字）：比过了就是 0，不写待核实；那个项目那一次没名单才待核实。"""
        calm = snap([rec("c1", xhs(1), days=40)])
        board = with_close(calm, base={"tblA": base_without(calm)})
        self.assertEqual(board.quiet, ["项目A"])
        text = visible_text(section(page(board), "s-drop"))
        self.assertIn("比 12-07 16:00 结算新出现：失效 0 条、风控 0 条。", text)
        self.assertNotIn("待核实", text.split("疑似限流结算时不记")[0])
        # 有挂着的项目 + 一个 quiet 项目：quiet 的那个没名单 → 点名待核实，不悄悄当 0。
        project = dropping()
        quiet_b = snap([rec("c2", xhs(30), days=40)], label="项目B", table_id="tblB")
        mixed = with_close(project, quiet_b, base={"tblA": base_without(project, "d1")})
        self.assertEqual(mixed.quiet, ["项目B"])
        self.assertIn("比 12-07 16:00 结算新出现：失效 1 条、风控 0 条（项目B待核实，没算进来）。",
                      visible_text(section(page(mixed), "s-drop")))
        # 只有 quiet 项目、那一次没名单：整句待核实（和别的项目一样）。
        self.assertIn("比 12-07 16:00 结算新出现几条待核实。",
                      visible_text(section(page(with_close(calm)), "s-drop")))

    def test_only_nonzero_parts_are_red(self):
        project = dropping()
        html = section(page(with_close(project, base={"tblA": base_without(project, "d1")})), "s-drop")
        self.assertIn("结算新出现：<span class=bad>失效 1 条</span>、风控 0 条。", html)


# ---------------------------------------------------------------- 清单④：页面

class TestDropPage(unittest.TestCase):
    def test_five_rows_then_a_plain_fold_per_project(self):
        board = build(dropping(), snap([rec("b1", xhs(21), days=4, persona="S-2001",
                                            tags=["风控中"])], label="项目B", table_id="tblB"))
        html = section(page(board), "s-drop")
        a_block = html[html.index("<b>项目A</b>"):html.index("<b>项目B</b>")]
        first_table = a_block[:a_block.index("<details")]
        self.assertEqual(first_table.count("<tr><td class='which c-proj'>"), 5)
        fold = a_block[a_block.index("<details class=fold>"):a_block.index("</details>")]
        self.assertIn("项目A还有 <b>3</b> 条", fold)
        self.assertEqual(fold.count("<tr><td class='which c-proj'>"), 3)
        b_block = html[html.index("<b>项目B</b>"):]
        b_block = b_block[:b_block.index("已归档，状态停在最后一次检查")]
        self.assertNotIn("还有", b_block, "不到 5 行的项目不收")
        self.assertIn("已归档，状态停在最后一次检查，<b>1</b> 条", html)
        self.assertIn("S-1009", html[html.index("已归档，状态停在最后一次检查"):])

    def test_columns_and_cells(self):
        board = build(snap([rec("r", dy(1), days=3, persona="S-1001", comments=7,
                                tags=["链接失效", "风控中"], checked_hours=30)]))
        html = section(page(board), "s-drop")
        self.assertIn("<th>项目</th><th>素人编号</th><th>帖子</th><th>掉了哪样</th>"
                      "<th>发布第几天</th><th>评论数（几点查的）</th>", html)
        self.assertIn("<td class=c-state><span class=chip>待确认</span><span class=chip>风控中</span>"
                      "</td>", html)
        self.assertIn("看帖子</a> <span class=chip>抖音</span>", html)
        self.assertIn("<span class=bad>（12-07 08:00 或更早，该查没查）</span>", html)
        self.assertIn("第 3 天", visible_text(html))

    def test_count_time_is_when_the_count_was_read(self):
        """失效的帖子每一趟都取不到，检查时刻往前走、评论数不动：时刻写「评论数观测时间」，没有那一格写检查时刻
        加「或更早」，不给旧数盖新时间（和清单②同一个写法）。"""
        stale = rec("r", xhs(1), days=5, comments=80, checked_hours=1, tags=["链接失效"],
                    **{F.count_observed_at: ms(NOW - timedelta(days=2))})
        html = section(page(build(snap([stale]))), "s-drop")
        self.assertIn("<span class=num>80</span><span class=muted>（12-06 14:00）</span>", html)
        self.assertNotIn("（13:00）", html)
        blank = section(page(build(snap([rec("r", xhs(1), comments=80, checked_hours=1,
                                             tags=["链接失效"])]))), "s-drop")
        self.assertIn("<span class=num>80</span><span class=muted>（13:00 或更早）</span>", blank)
        cmt = section(page(build(snap([rec("r", xhs(1), comments=80, checked_hours=1, **NEG,
                                           **{F.count_observed_at: ms(NOW - timedelta(days=2))})]))),
                      "s-cmt")
        self.assertIn("<span class=num>80</span><span class=muted>（12-06 14:00）</span>", cmt)
        payload = strategy.board_json(build(snap([stale])))
        self.assertEqual(payload["dropped"][0]["observed_ms"], ms(NOW - timedelta(days=2)))

    def test_read_only_said_once(self):
        html = page(build(dropping()))
        self.assertEqual(visible_text(html).count("只看不处理，处理归执行"), 1)
        drop = section(html, "s-drop")
        for tag in ("<input", "<textarea", "<form", "<button", "<script"):
            self.assertNotIn(tag, drop)
        self.assertNotIn("fetch(", html)

    def test_empty_when_nothing_dropped(self):
        text = visible_text(section(page(build(snap([rec("r", xhs(1))]))), "s-drop"))
        self.assertIn("归档线以内没有掉了的帖。", text)


# ---------------------------------------------------------------- 第一屏的跳转链接、样式、JSON

class TestPageWide(unittest.TestCase):
    def test_counts_on_the_folded_strip_not_under_the_title(self):
        # 页头那句「要交给执行的：… ↓」删了（12-14 前界面小改）：同样的数只在最下面「交给执行的」折叠条上。
        project = dropping()
        project.report_rows.extend(snap([rec("c", xhs(30), days=1, **NEG)]).report_rows)
        html = page(build(project))
        header = html[html.index("<header class=ph>"):html.index("</header>")]
        self.assertNotIn("<a href='#s-cmt'>", header)
        self.assertNotIn("<a href='#s-drop'>", header)
        fold = html[html.index("<details class='fold strat-hand' id=s-hand>"):]
        strip = visible_text(fold[:fold.index("</summary>")])
        self.assertIn("评论区要动的 1 篇", strip)
        self.assertIn("掉了的帖 8 篇", strip)
        self.assertLess(html.index("id=s-new>"), html.index("id=s-cmt>"))
        self.assertLess(html.index("id=s-cmt>"), html.index("id=s-drop>"))

    def test_phone_cards_and_laptop_alignment(self):
        style = panel_view._STYLE
        phone = style[style.index(".tablewrap.strat-wrap{overflow-x:visible}"):]
        phone = phone[:phone.index("@media print")]
        for rule in (".strat-cmt td.c-next{order:80}", ".strat-drop td.c-state{order:40}",
                     '.strat-cmt td.c-neg::before{content:"· 负面 "',
                     # 项目名长时素人编号整个换行，不缩成「S-」「1001」两截。
                     ".strat-cmt td.c-persona,.strat-drop td.c-persona{order:20;flex:1 0 auto;"
                     "white-space:nowrap}"):
            self.assertIn(rule, phone)
        desktop = style[:style.index(".tablewrap.strat-wrap{overflow-x:visible}")]
        self.assertIn(".strat-drop{table-layout:fixed}", desktop)

    def test_json(self):
        project = dropping()
        project.report_rows.extend(snap([rec("c", xhs(30), days=1, persona="S-3001", **NEG,
                                             **HIDDEN)]).report_rows)
        board = with_close(project, base={"tblA": base_without(project, "d1")})
        payload = json.loads(json.dumps(strategy.board_json(board)))
        comment = payload["comments"][0]
        self.assertEqual((comment["record_id"], comment["persona"], comment["negative"],
                          comment["hidden"], comment["next_steps"], comment["missing_columns"]),
                         ("c", "S-3001", True, True, ["转交评论区", "补评或改评"], []))
        self.assertEqual(payload["comment_archived"], 0)
        first = payload["dropped"][0]
        self.assertEqual((first["record_id"], first["states"], first["names"],
                          first["new_since_close"], first["archived"]),
                         ("d1", ["link_dead"], ["待确认"], True, False))
        self.assertEqual([r["record_id"] for r in payload["dropped_archived"]], ["old"])
        self.assertEqual((payload["drop_preview"], payload["drop_gaps"], payload["comment_gaps"]),
                         (5, [], []))
        self.assertEqual(payload["projects"][0]["throttled"], 1)
        self.assertNotIn("ids", json.dumps(payload["projects"]))


# ---------------------------------------------------------------- 路由：真起服务，时钟钉住

class TestRoute(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        quiet = mock.patch.object(panel.PanelHandler, "log_message",
                                  lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)
        frozen = mock.patch.object(panel, "datetime", FrozenDatetime)
        frozen.start()
        cls.addClassCleanup(frozen.stop)
        cls.table = SpyTable([rec("c1", xhs(1), days=2, persona="S-1001", **NEG),
                              rec("d1", xhs(2), days=3, persona="S-1002", tags=["链接失效"]),
                              rec("d2", xhs(3), days=40, persona="S-1003", tags=["风控中"])])
        cls.cache = panel.Cache(
            lambda: panel.collect([("项目A", cls.table)], Settings(), {}, now=NOW), ttl=999)
        cls.cache.refresh()
        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0,
                                       cache_seconds=999)
        queueing = mock.create_autospec(panel.Queueing, instance=True)
        keeping = mock.create_autospec(panel.Keeping, instance=True)
        keeping.enabled = False
        cls.server = panel.build_server(cls.config, cls.cache, settings=Settings(),
                                        queueing=queueing, keeping=keeping, host="localhost")
        threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.cache.stop()

    def _get(self, path, headers):
        request = urllib.request.Request(
            f"http://localhost:{self.server.server_address[1]}{path}", headers=headers)
        with urllib.request.urlopen(request, timeout=5) as resp:
            return resp.read().decode("utf-8")

    def test_page_and_json_without_another_read(self):
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        cookie = ""
        try:
            urllib.request.build_opener(_NoRedirect).open(urllib.request.Request(
                f"http://localhost:{self.server.server_address[1]}/login",
                data=b"password=" + GOOD_PASSWORD.encode()), timeout=5)
        except urllib.error.HTTPError as exc:
            cookie = exc.headers.get("Set-Cookie") or ""
        auth = {"Cookie": f"{panel.COOKIE_NAME}={cookie.split('=', 1)[1].split(';')[0]}"}
        before = list(self.table.method_calls)
        self.assertEqual([c[0] for c in before], ["fields_meta", "search"])
        html = self._get("/strategy", auth)
        self.assertIn("S-1001", section(html, "s-cmt"))
        drop = section(html, "s-drop")
        self.assertIn("S-1002", drop)
        self.assertIn("S-1003", drop[drop.index("已归档，状态停在最后一次检查"):])
        self.assertIn("这个面板没接结算记录", drop)
        payload = json.loads(self._get("/api/strategy", auth))
        self.assertEqual([r["record_id"] for r in payload["comments"]], ["c1"])
        self.assertEqual([r["record_id"] for r in payload["dropped"]], ["d1"])
        self.assertEqual([r["record_id"] for r in payload["dropped_archived"]], ["d2"])
        self.assertEqual(self.table.method_calls, before, "清单③④不该另读或写飞书")
        self.assertIsNone(re.search(r"<input\b", html))
        # textarea 只有两段藏着的字：页头「复制小结」（PR-5b）、清单③「复制这几条」（12-13 夜），都只读。
        self.assertEqual(re.findall(r"<textarea\b[^>]*>", html),
                         ["<textarea id=copySummary class=daily-text readonly hidden>",
                          "<textarea id=copyComments class=daily-text readonly hidden>"])


if __name__ == "__main__":
    unittest.main()
