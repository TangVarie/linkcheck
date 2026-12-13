"""策略面板清单②「近 72 小时的新帖（投流、加评论用）」的单测（计划 1c）。

全是编的数据：项目A / 项目B，素人编号 S-1001 这种，表 tblA / tblB，撰稿人「写手甲」。
辅助函数和时钟（NOW = 北京时间 12-08 14:00）借 tests/test_strategy.py 的。

钉的几件事：
* 窗口：勾了巡查、发布不满 72 小时（满 72 小时整就不算）；没填发布时间的按链接 ID 的时刻（最早可能的
  发布时刻）算，只收确定在窗口里的；发布时间只填了日期（北京 0 点）的，链接 ID 的时刻落在那一天里就按它判；
  小红书、抖音都算，认不出平台的、读不全的表不算；
* 评论数从高到低，没有评论数的排最后；
* 「为什么在这」三样：起量（起量时间有值）、离线不到 20 条（还没爆、离这张表自己的爆贴线差 1～19 条）、
  评论没显示（只认机器写的「没有显示」）；一样都没有的照样列着，写「—」；表里缺「起量时间」「评论状态」
  判不全的写「待核实」；
* 表里没有的列写「待核实」，空着的格子写没记 / 没判 / 没截图 / —，从不写 0；
* 多读的列跟着同一趟 search（表里没有就不请求），曝光从「数据整理」按「曝光量」公式的算法拆；
* 页面还是只读：不多按钮、不多表单、不多读飞书。
"""

import json
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from unittest import mock

from xhsearch import panel, panel_view, readout, strategy, summary
from xhsearch.config import Settings

from tests.test_panel import GOOD_PASSWORD, healthy_meta
from tests.test_provision import OPERATOR_FORMULAS, _evaluate
from tests.test_strategy import (F, NOW, NOW_MS, PERSONA, FrozenDatetime, SpyTable, build, dy,
                                 id_link, ms, rec, snap, visible_text, xhs)

WRITER = "撰稿人"   # 写作台导出时建的那一列（summary.WRITER_COLUMN）
HOUR = timedelta(hours=1)
BEIJING = timezone(timedelta(hours=8))


def midnight(day: int) -> int:
    """北京时间 12 月 day 日 0 点（运营只填日期时，「发布时间」那一格就是这个）。"""
    return ms(datetime(2026, 12, day, tzinfo=BEIJING))


def ago(hours: float) -> int:
    return ms(NOW - hours * HOUR)


def page(board, settings=None) -> str:
    return panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp(),
                                    settings=settings)


def section(html: str) -> str:
    """清单②那一块（到「其他项目」或页尾为止）。"""
    start = html.index("<h2 id=s-new>")
    end = html.find("<h2 id=s-other>", start)
    return html[start:end if end > 0 else len(html)]


def full(record_id, link, **kw):
    """清单②要的列都填上的一行。"""
    cells = {F.previous_comment_count: 40, F.count_observed_at: ago(2), F.surge_time: ago(10),
             F.comment_status: "显示评论", F.negative_status: "无负面", WRITER: "写手甲",
             readout.DATA_COLUMN: "曝光量：600；阅读量：43；互动量：2"}
    cells.update(kw.pop("cells", {}))
    kw.setdefault("days", 1.5)
    return rec(record_id, link, **kw, **cells)


# ---------------------------------------------------------------- 曝光：和「曝光量」那条公式同一个拆法

class TestExposure(unittest.TestCase):
    def test_same_number_as_the_formula_column(self):
        formula = OPERATOR_FORMULAS["曝光量"]
        cases = ["曝光量：600；阅读量：43；互动量：2", "曝光量：15；阅读量：11；互动量：1",
                 "曝光量：/；阅读量：/；互动量：23", "曝光量：1.2万；阅读量：1；互动量：1",
                 "曝光量： 600 ；阅读量：1；互动量：1", "曝光量:600;阅读量:43;互动量:2",
                 "曝光量：1.5；阅读量：1；互动量：1", "曝光量：；阅读量：；互动量：", "；", "", "abc；"]
        for cell in cases:
            want = _evaluate(formula, cell)
            self.assertEqual(readout.exposure(cell), None if want == "" else want, cell)

    def test_not_text_is_none(self):
        for value in (None, 600, [{"text": "曝光量：600；"}]):
            self.assertIsNone(readout.exposure(value))


# ---------------------------------------------------------------- 多读的列：同一趟 search

class TestColumnsRead(unittest.TestCase):
    def test_writer_column_name(self):
        self.assertEqual(summary.WRITER_COLUMN, WRITER)

    def test_panel_fields_has_the_new_columns(self):
        wanted = summary.panel_fields(Settings())
        # 「数据整理」「撰稿人」不在这里：它们跟着 _collect_one 的 extra 走（表里有才请求），见下面。
        for column in (F.previous_comment_count, F.count_observed_at, F.surge_time,
                       F.comment_status, F.negative_status, F.traffic_status):
            self.assertIn(column, wanted)

    def _collect(self, meta_extra=(), drop=()):
        table = SpyTable([full("r1", xhs(1), persona="S-1001")])
        meta = healthy_meta()
        meta[PERSONA] = {"type": 1, "ui_type": "", "options": None}
        for name in meta_extra:
            meta[name] = {"type": 1, "ui_type": "", "options": None}
        for name in drop:
            meta.pop(name, None)
        table.fields_meta.return_value = meta
        overview = panel.collect([("项目A", table)], Settings(), {}, now=NOW)
        return table, overview.projects[0], meta

    def test_writer_rides_the_same_search_when_the_table_has_it(self):
        table, project, meta = self._collect(meta_extra=(WRITER,))
        self.assertEqual([c[0] for c in table.method_calls], ["fields_meta", "search"])
        requested = table.search.call_args[0][0]
        for column in (WRITER, F.previous_comment_count, F.count_observed_at, F.surge_time,
                       readout.DATA_COLUMN):
            self.assertIn(column, requested)
        self.assertEqual(project.columns, frozenset(meta))
        row = project.report_rows[0]
        self.assertEqual((row.writer, row.previous_count, row.observed_ms, row.surge_ms,
                          row.comment_status, row.negative_status, row.exposure, row.screenshot),
                         ("写手甲", 40, ago(2), ago(10), "显示评论", "无负面", 600, True))

    def test_a_column_the_table_lacks_is_never_requested(self):
        """按名字请求表里没有的列，整个 search 会报错、一行都读不回来。"""
        table, project, _meta = self._collect(drop=(F.count_observed_at, F.surge_time))
        requested = table.search.call_args[0][0]
        for column in (WRITER, F.count_observed_at, F.surge_time):
            self.assertNotIn(column, requested)
        self.assertNotIn(WRITER, project.columns)
        line = strategy.build(summary.Overview(projects=[project], generated_at=NOW),
                              Settings(), now=NOW)
        # 「方向」也是表里有才请求（这张表没有）：和撰稿人一样记进 missing，整列不显示。
        self.assertEqual(line.new_posts[0].missing,
                         frozenset({WRITER, F.count_observed_at, F.surge_time,
                                    summary.DIRECTION_COLUMN}))
        self.assertFalse(line.writer_column)
        self.assertFalse(line.direction_column)

    def test_hot_line_is_each_tables_own(self):
        """爆贴线 = 这张表的「爆贴门槛」（登记表逐表改的，和机器打「爆贴」同一个数）。"""
        own = Settings()
        own.thresholds.tier_hot = 30
        self.assertEqual(snap([], settings=own).hot_line, 30)
        table = SpyTable([full("r1", xhs(1), comments=12)])
        overview = panel.collect([("项目A", table)], Settings(), {}, now=NOW,
                                 settings_for=lambda _tid: own)
        board = strategy.build(overview, Settings(), now=NOW)
        self.assertEqual((board.new_posts[0].hot_line, board.new_posts[0].to_line), (30, 18))
        self.assertEqual(board.new_posts[0].reasons, ["起量", "离线不到 20 条"])


# ---------------------------------------------------------------- 窗口

class TestWindow(unittest.TestCase):
    def ids(self, *records, **kw):
        return [r.record_id for r in build(snap(list(records), **kw)).new_posts]

    def test_under_72_hours_only(self):
        self.assertEqual(self.ids(rec("in", xhs(1), days=71.9 / 24),
                                  rec("edge", xhs(2), days=3.0),
                                  rec("old", xhs(3), days=5),
                                  rec("future", xhs(4), days=-0.5)), ["in"])

    def test_inferred_rows_only_when_surely_inside(self):
        """链接 ID 的时刻是最早可能的发布时刻：2 天前的一定在 72 小时里；4 天前的可能是定时发布、
        也可能早就发了，不收。"""
        board = build(snap([rec("id2", id_link(2, 1), published=False),
                            rec("id4", id_link(4, 2), published=False)]))
        self.assertEqual([r.record_id for r in board.new_posts], ["id2"])
        row = board.new_posts[0]
        self.assertTrue(row.publish_inferred)
        self.assertEqual(row.age_span(NOW_MS), (0, 2))
        self.assertIn("约第 0～2 天", section(page(board)))

    def test_date_only_rows_use_the_link_id_time_of_that_day(self):
        """发布时间只填了日期（北京 0 点）：只按 0 点算，窗口只剩三个日子（NOW 是 12-08 14:00，12-05 发的
        全不在）。链接 ID 的时刻落在那一天里就按它判——它是最早可能的发布时刻，按它收的一定不满 72 小时。"""
        on_day = {F.publish_time: midnight(5)}
        board = build(snap([
            rec("id71", id_link(71 / 24, 1), **on_day),            # 12-05 15:00 建的 ID：71 小时
            rec("id73", id_link(73 / 24, 2), **on_day),            # 12-05 13:00：73 小时，不收
            rec("before", id_link(90 / 24, 3), **on_day),          # ID 在 12-04：不是这一天的，按 0 点
            rec("no-id", xhs(4), **on_day),                        # 链接里解不出时刻：按 0 点
            rec("timed", id_link(71 / 24, 5),                      # 填了时分的不换（12-05 13:00）
                **{F.publish_time: midnight(5) + 13 * 3_600_000}),
            rec("today", xhs(6), **{F.publish_time: midnight(8)}),
        ]))
        self.assertEqual(sorted(r.record_id for r in board.new_posts), ["id71", "today"])
        row = next(r for r in board.new_posts if r.record_id == "id71")
        self.assertEqual((row.publish_ms, row.publish_inferred), (midnight(5), False))
        # 发布第几天照旧按表里的日期，和清单①同一个数。
        self.assertEqual(row.age_span(NOW_MS), (3, 3))
        text = visible_text(section(page(board)))
        self.assertIn("第 3 天", text)
        self.assertIn("只填了日期的（格子里是当天 0 点），链接 ID 的时刻落在那一天里", text)

    def test_both_platforms_but_not_unknown_links(self):
        board = build(snap([rec("x", xhs(1), days=1, comments=5),
                            rec("d", dy(2), days=1, comments=9),
                            rec("u", "https://example.com/post/1", days=1, comments=99)]))
        self.assertEqual([(r.record_id, r.platform) for r in board.new_posts],
                         [("d", "douyin"), ("x", "xhs")])
        self.assertIn("看帖子</a> <span class=chip>抖音</span>", section(page(board)))

    def test_only_monitored_rows(self):
        project = snap([rec("a", xhs(1), days=1)])
        project.report_rows.extend(summary.build_report_rows(
            [rec("b", xhs(2), days=1, checked_hours=1)], Settings(), now=NOW, adhoc=True))
        self.assertEqual([r.record_id for r in build(project).new_posts], ["a"])

    def test_a_table_that_failed_to_read_is_named(self):
        broken = summary.ProjectSnapshot(label="项目B", app_token="bascB", table_id="tblB",
                                         error="读记录失败：超时")
        html = section(page(build(snap([rec("a", xhs(1), days=1)]), broken)))
        self.assertIn("1 个项目这一趟没读全，它们的新帖不在这里：项目B", visible_text(html))
        empty = section(page(build(broken)))
        self.assertIn("近 72 小时暂时没查到新帖，但这不是结论", visible_text(empty))
        self.assertIn("近 72 小时没有新帖。", visible_text(section(page(build(snap([]))))))


# ---------------------------------------------------------------- 排序和「为什么在这」

class TestSortAndReasons(unittest.TestCase):
    def test_comments_high_to_low_unknown_last_ties_newest_first(self):
        board = build(snap([rec("a", xhs(1), days=2, comments=10),
                            rec("b", xhs(2), days=1, comments=90),
                            rec("c", xhs(3), days=0.5, comments=None),
                            rec("d", xhs(4), days=0.2, comments=10)]),
                      snap([rec("e", xhs(5), days=1, comments=40)], label="项目B",
                           table_id="tblB"))
        self.assertEqual([r.record_id for r in board.new_posts], ["b", "e", "d", "a", "c"])

    def reasons(self, **kw):
        cells = kw.pop("cells", {})
        board = build(snap([rec("r", xhs(1), days=1, **kw, **cells)]))
        return board.new_posts[0].reasons

    def test_surge(self):
        self.assertEqual(self.reasons(comments=5, cells={F.surge_time: ago(3)}), ["起量"])
        self.assertEqual(self.reasons(comments=5), [])

    def test_near_the_line(self):
        self.assertEqual(self.reasons(comments=31), ["离线不到 20 条"])   # 差 19
        self.assertEqual(self.reasons(comments=49), ["离线不到 20 条"])   # 差 1
        self.assertEqual(self.reasons(comments=30), [])                    # 差 20
        self.assertEqual(self.reasons(comments=50), [])                    # 到线了
        self.assertEqual(self.reasons(comments=45, tags=["爆贴"]), [])     # 已经爆了（只升不降）
        self.assertEqual(self.reasons(comments=None), [])

    def test_comment_not_shown_only_the_machine_value(self):
        self.assertEqual(self.reasons(comments=5, cells={F.comment_status: "没有显示"}),
                         ["评论没显示"])
        for value in ("显示评论", "改评发布", ""):
            self.assertEqual(self.reasons(comments=5, cells={F.comment_status: value}), [], value)

    def test_all_three_and_none(self):
        self.assertEqual(self.reasons(comments=35, cells={F.surge_time: ago(3),
                                                          F.comment_status: "没有显示"}),
                         ["起量", "离线不到 20 条", "评论没显示"])
        html = section(page(build(snap([rec("r", xhs(1), days=1, comments=5)]))))
        self.assertIn("<td class=c-why><span class=muted>—</span></td>", html)
        self.assertIn("起量 0 篇、离线不到 20 条 0 篇、评论没显示 0 篇；写「—」的三样都没见到，只是新帖。",
                      visible_text(html))
        self.assertNotIn("判不全", visible_text(html))

    def test_hot_flag_is_the_report_definition(self):
        """「已经爆了」和清单①、日报一个判法：只认精确的「爆贴」「大爆」。"""
        board = build(snap([rec("a", xhs(1), days=1, comments=45, tags=["爆贴预备"]),
                            rec("b", xhs(2), days=1, comments=45, tags=["大爆"])]))
        rows = {r.record_id: r for r in board.new_posts}
        self.assertEqual((rows["a"].to_line, rows["a"].reasons), (5, ["离线不到 20 条"]))
        self.assertEqual((rows["b"].to_line, rows["b"].reasons), (0, []))
        self.assertEqual((rows["a"].tier, rows["b"].tier), ("", "大爆"))


# ---------------------------------------------------------------- 格子

class TestCells(unittest.TestCase):
    def row_html(self, record, columns=None):
        project = snap([record])
        project.columns = columns
        html = section(page(build(project)))
        return html[html.index("<tbody>"):html.index("</tbody>")]

    def test_full_row(self):
        html = self.row_html(full("r", xhs(1), comments=88, tags=["爆贴"], persona="S-1001"))
        text = visible_text(html)
        for piece in ("S-1001", "写手甲", "第 1 天", "88（12:00）上次 40 · 增量 +48", "04:00",
                      "爆贴", "已过线", "显示评论", "无负面", "600", "起量"):
            self.assertIn(piece, text)
        # 「下一步」那一列每行都一样，12-13 删了：行里不再有那一格（表上面那句说一次）。
        self.assertNotIn("策略定：投流 / 加评论 / 不动", text)
        self.assertNotIn("c-next", html)
        self.assertIn(f"href='{xhs(1)}'", html)
        self.assertIn("&amp;record=r", html)

    def test_missing_columns_say_unknown_never_zero(self):
        columns = frozenset({F.link, F.publish_time, F.comment_count, F.last_updated, PERSONA})
        html = self.row_html(rec("r", xhs(1), days=1, comments=7), columns=columns)
        text = visible_text(html)
        self.assertEqual(text.count("待核实"), 7)  # 上次、起量、档位、评论显示、负面、曝光、为什么在这
        self.assertIn("上次 待核实", text)
        self.assertNotIn("增量", text)
        self.assertNotIn(">0<", html)
        self.assertIn("<td class=c-why><span class=muted title='这张表缺「起量时间」「评论状态」，判不全'>"
                      "待核实</span></td>", html)

    def test_why_is_unknown_only_when_nothing_fired_and_a_column_is_missing(self):
        """缺「起量时间」或「评论状态」那一列，三样判不全：一样都没判出来的写「待核实」，不写「—」（那是
        「都没有」）；判出来的照写。页头另数一句判不全的有几篇。"""
        columns = frozenset({F.link, F.publish_time, F.comment_count, F.last_updated, PERSONA,
                             F.traffic_status, F.comment_status})
        project = snap([rec("near", xhs(1), days=1, comments=40),
                        rec("far", xhs(2), days=1, comments=3)])
        project.columns = columns
        html = section(page(build(project)))
        self.assertIn("<td class=c-why><span class=chip>离线不到 20 条</span></td>", html)
        self.assertIn("<td class=c-why><span class=muted title='这张表缺「起量时间」，判不全'>待核实</span>"
                      "</td>", html)
        self.assertNotIn("<td class=c-why><span class=muted>—</span>", html)
        self.assertIn("2 篇的表缺「起量时间」或「评论状态」那一列，判不全（一样都没判出来的写「待核实」）",
                      visible_text(html))

    def test_blank_cells_have_their_own_words(self):
        text = visible_text(self.row_html(rec("r", xhs(1), days=1, comments=7)))
        self.assertIn("上次 没记", text)
        self.assertEqual(text.count("没判"), 2)
        self.assertIn("没截图", text)
        self.assertIn("没记", text)          # 撰稿人
        self.assertNotIn("待核实", text)

    def test_observed_time_or_last_check_or_earlier(self):
        observed = visible_text(self.row_html(full("r", xhs(1), comments=9, checked_hours=1)))
        self.assertIn("9（12:00）", observed)
        fallback = visible_text(self.row_html(rec("r", xhs(1), days=1, comments=9,
                                                  checked_hours=3)))
        self.assertIn("9（11:00 或更早）", fallback)

    def test_delta_can_go_down(self):
        text = visible_text(self.row_html(full("r", xhs(1), comments=30,
                                               cells={F.previous_comment_count: 34})))
        self.assertIn("上次 34 · 增量 -4", text)

    def test_overdue_is_red(self):
        html = self.row_html(rec("r", xhs(1), days=1, comments=9, checked_hours=30))
        self.assertIn("<span class=bad>（12-07 08:00 或更早，该查没查）</span>", html)

    def test_exposure_states(self):
        no_number = full("r", xhs(1), cells={readout.DATA_COLUMN: "曝光量：/；阅读量：/；互动量：3"})
        self.assertIn("截图没读出", visible_text(self.row_html(no_number)))
        shot_only = rec("r", xhs(1), days=1, **{readout.SCREENSHOT_COLUMN: [{"file_token": "x"}]})
        self.assertIn("截图没读出", visible_text(self.row_html(shot_only)))
        self.assertIn("没截图", visible_text(self.row_html(rec("r", xhs(1), days=1))))

    def test_writer_column_only_when_some_table_has_it(self):
        with_col = snap([rec("a", xhs(1), days=1, **{WRITER: "写手甲"})])
        without = snap([rec("b", xhs(2), days=1)], label="项目B", table_id="tblB")
        without.columns = frozenset({F.link, F.publish_time, F.comment_count})
        both = section(page(build(with_col, without)))
        self.assertIn("<th>撰稿人</th>", both)
        self.assertIn("title='这张表里没有「撰稿人」这一列'>没记</span>", both)
        only_without = section(page(build(without)))
        self.assertNotIn("撰稿人</th>", only_without)
        self.assertNotIn("c-writer", only_without)

    def test_feishu_text_is_escaped(self):
        html = self.row_html(full("r", xhs(1), persona="<b>S</b>",
                                  cells={WRITER: "<script>x</script>",
                                         F.comment_status: "<i>改评</i>"}))
        self.assertNotIn("<script>x", html)
        self.assertNotIn("<i>改评", html)
        self.assertIn("&lt;script&gt;", html)

    def test_header_and_fixed_sentences(self):
        html = section(page(build(snap([full("r", xhs(1))]))))
        # 「下一步」那一列 12-13 删了（每行都是「策略定：投流 / 加评论 / 不动」），表上面那句说一次。
        self.assertIn("<th>项目</th><th>素人编号</th><th>撰稿人</th><th>帖子</th><th>为什么在这</th>"
                      "<th>方向</th><th>发布第几天</th><th>评论数、上次评论数、增量（几点查的）</th><th>起量时间</th>"
                      "<th>档位</th><th>离爆贴线还差几条</th><th>评论显示了没有</th><th>负面</th>"
                      "<th>曝光</th></tr>", html)
        self.assertNotIn("<th>下一步</th>", html)
        self.assertNotIn("<td class=c-next>", html)
        # 表上面那句只说一次、不加粗（整句不加粗，只留判词和数字）。
        self.assertEqual(html.count("下一步由策略定：投流 / 加评论 / 不动。"), 1)
        self.assertIn("<p class=sub>下一步由策略定：投流 / 加评论 / 不动。", html)
        # 固定的话不用 .sub（那个上边距是负的，会压到表的下边框）；整句不加粗。
        self.assertIn("<p class=strat-fixed>评论数里有我们铺的，进这张表不等于会爆。</p>", html)
        text = visible_text(html)
        self.assertIn("近 72 小时的新帖（投流、加评论用）", text)
        self.assertIn("评论数里有我们铺的，进这张表不等于会爆。", text)
        # 「要更新的数：…勾排队刷新，每行约 ¥… 起」那句 12-13 删了：不教策略去飞书勾、不报价。
        # 12-13 夜（S-3 按建议）起，清单①下面那句说「要更新的数：点「复制这几条」发给监控投流」，不在这张表上面。
        self.assertNotIn("<p class=strat-fixed>要更新的数", html)
        self.assertNotIn("勾排队刷新", text)
        self.assertNotIn("至少约", text)
        self.assertNotIn("监控面板勾排队刷新", text)

    def test_still_read_only(self):
        html = page(build(snap([full("r", xhs(1))])))
        self.assertEqual(html.count("<form "), 1)          # 只有「退出」
        self.assertNotIn("<button", section(html))
        self.assertNotIn("fetch(", html)

    def test_phone_cards(self):
        style = panel_view._STYLE
        phone = style[style.index(".tablewrap.strat-wrap{overflow-x:visible}"):]
        phone = phone[:phone.index("@media print")]
        self.assertNotIn(".strat-new td.c-next", phone)     # 「下一步」那一列删了，手机卡片上也没有
        for rule in (".strat-new td.c-proj .todo-meta{display:none}",
                     ".strat-new td.c-count::before", '.strat-new td.c-tier::before{content:"· 档位 "',
                     '.strat-new td.c-line::before{content:"· 离爆贴线 "',
                     '.strat-new td.c-why::before{content:"为什么在这 "'):
            self.assertIn(rule, phone)

    def test_laptop_width(self):
        """列多：表头可以折行、项目那一格不占 190px，素人编号和撰稿人不拆行。「下一步」那一列 12-13 删了。"""
        desktop = panel_view._STYLE[:panel_view._STYLE.index(".tablewrap.strat-wrap{overflow-x:visible}")]
        for rule in (".strat-new th{white-space:normal}", ".strat-new td.which{min-width:0}",
                     ".strat-new td.c-persona,.strat-new td.c-writer{white-space:nowrap}"):
            self.assertIn(rule, desktop)
        self.assertNotIn(".strat-new td.c-next", desktop)

    def test_no_jump_line_under_the_title(self):
        # 页头那句「要交给执行的：… 近 72 小时新帖 N 篇 ↓」删了（12-14 前界面小改）：篇数在清单②自己的标题上。
        board = build(snap([full("r", xhs(1)), full("s", xhs(2))]))
        html = page(board)
        header = html[html.index("<header class=ph>"):html.index("</header>")]
        self.assertNotIn("近 72 小时新帖 2 篇", header)
        self.assertIn("<span class=n>2</span></h2>", section(html))


# ---------------------------------------------------------------- JSON

class TestJson(unittest.TestCase):
    def test_new_posts_in_the_payload(self):
        project = snap([full("r1", xhs(1), comments=35, persona="S-1001",
                             cells={F.comment_status: "没有显示"}),
                        rec("r2", xhs(2), days=1, comments=3)])
        project.columns = frozenset(healthy_meta()) | {PERSONA}
        payload = json.loads(json.dumps(strategy.board_json(build(project))))
        self.assertEqual((payload["new_post_hours"], payload["writer_column"]), (72, False))
        first = payload["new_posts"][0]
        self.assertEqual((first["record_id"], first["persona"], first["comment_count"],
                          first["previous_count"], first["delta"], first["observed_ms"],
                          first["surge_ms"], first["hot_line"], first["to_line"],
                          first["exposure"], first["reasons"], first["missing_columns"],
                          first["next_step"]),
                         ("r1", "S-1001", 35, 40, -5, ago(2), ago(10), 50, 15, 600,
                          ["起量", "离线不到 20 条", "评论没显示"],
                          sorted([WRITER, summary.DIRECTION_COLUMN]),
                          "策略定：投流 / 加评论 / 不动"))
        self.assertEqual([r["record_id"] for r in payload["new_posts"]], ["r1", "r2"])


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
        cls.table = SpyTable([full("r1", xhs(1), comments=35, persona="S-1001"),
                              rec("r2", xhs(2), days=4, comments=99, persona="S-1002")])
        meta = cls.table.fields_meta.return_value
        meta[WRITER] = {"type": 1, "ui_type": "", "options": None}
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

    def _get(self, path, cookie):
        request = urllib.request.Request(
            f"http://localhost:{self.server.server_address[1]}{path}", headers=cookie)
        with urllib.request.urlopen(request, timeout=5) as resp:
            return resp.read().decode("utf-8")

    def test_page_and_json_without_another_read(self):
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(_NoRedirect)
        cookie = ""
        try:
            opener.open(urllib.request.Request(
                f"http://localhost:{self.server.server_address[1]}/login",
                data=b"password=" + GOOD_PASSWORD.encode()), timeout=5)
        except urllib.error.HTTPError as exc:
            cookie = exc.headers.get("Set-Cookie") or ""
        token = cookie.split("=", 1)[1].split(";")[0]
        auth = {"Cookie": f"{panel.COOKIE_NAME}={token}"}
        before = list(self.table.method_calls)
        self.assertEqual([c[0] for c in before], ["fields_meta", "search"])
        html = self._get("/strategy", auth)
        self.assertIn("<h2 id=s-new>", html)
        self.assertIn("写手甲", section(html))
        self.assertNotIn("S-1002", section(html))
        payload = json.loads(self._get("/api/strategy", auth))
        self.assertEqual([r["record_id"] for r in payload["new_posts"]], ["r1"])
        self.assertTrue(payload["writer_column"])
        self.assertEqual(self.table.method_calls, before, "清单②不该另读或写飞书")


if __name__ == "__main__":
    unittest.main()
