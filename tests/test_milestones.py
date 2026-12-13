"""策略面板「项目要事」的节点和指标（飞轮更新第 2 步）：milestones（纯函数）、milestones_view（HTML）、
panel_view.strategy_page 里那几处位置。全部离线，数全是编的（DEMO、DEMO2、「示例节点一」这种）。

钉的是：
* 页头「14 天内要到的」：节点行、执行期结束日（没人写节点也算）、截止日在 14 天里的指标；3 天、14 天的分界；
  过了截止日还没做到的系统数的指标标红「过了 N 天」、挂 14 天；自己核的指标过了截止日不标红；按还剩几天排。
* 项目条进度那一行：数就是流量看板这个执行期那几格（爆贴含大爆、注「含铺评」，置顶是「置顶成功」的篇数）；
  同一个代号几张表按当前那张的执行期；同名指标后写的算数（爆帖也算爆贴）；比时间慢正好 15 个点不标、16 个点标；
  没设执行期写一句、不写 0；一个代号一行都没写的不摆。
* 表的几种状态：没建 / 没接登记表 / 第一趟没读完一个字不多；空着只多一句灰字；读挂了只多一句灰字。
* 内容转义、`javascript:` 链接不放行；不加新样式。「复制小结」那两句是第 3 步加的（notes_summary，
  tests/test_direction_notes.py），这几样本身不进小结。
"""

import re
import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from xhsearch import board, manual_numbers, milestones as ms, milestones_view as mv, panel_view
from xhsearch import project_notes as pn
from xhsearch import strategy, summary
from xhsearch.config import Settings

from tests.test_project_notes import row

BJ = timezone(timedelta(hours=8))
TODAY = date(2026, 12, 11)


def bj(y, m, d, h=12) -> int:
    return int(datetime(y, m, d, h, tzinfo=BJ).timestamp() * 1000)


NOW = bj(2026, 12, 11, 14)                  # 北京时间 2026-12-11 14:00
LOC = {"app_token": "bascnDEMO1", "table_id": "tblNOTES", "url": "https://demo.example.cn/base/bascnDEMO1"}


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


def post(n, when: date, *, tags=(), pin=""):
    return summary.ReportRow(
        record_id=f"recP{n}", post_key=f"xhs:{n}", last_checked_ms=NOW - 3_600_000,
        successfully_checked=True, negative_found=False, negative_digest_count=None,
        negative_count_lower_bound=False, tags=list(tags), refresh_status="正常", platform="xhs",
        publish_ms=bj(when.year, when.month, when.day), pin_status=pin)


def posts(n, when: date, start=1, **kw):
    return [post(start + i, when, **kw) for i in range(n)]


def table(label, table_id, rows=(), **flags):
    snap = summary.ProjectSnapshot(label=label, app_token="bascDEMO", table_id=table_id,
                                   table_url=f"https://demo.example.cn/base/bascDEMO?table={table_id}",
                                   report_rows=list(rows))
    for name, value in flags.items():
        setattr(snap, name, value)
    return snap


def notes(rows, state="ready", **kw):
    rows = tuple(rows)
    values = dict(state=state, location=dict(LOC), rows=rows, read_at=1_796_000_000.0, row_count=len(rows))
    values.update(kw)
    return manual_numbers.NotesSnapshot(**values)


def periods(**spans):
    return board.stored_periods({"periods": {t: {"from": a, "to": b} for t, (a, b) in spans.items()}})


def strip_of(overview, ids=None):
    return [SimpleNamespace(table_id=p.table_id, label=p.label) for p in overview.projects
            if ids is None or p.table_id in ids]


def build(rows, tables, spans=None, *, strip=None, now=NOW, read=True, **kw):
    overview = summary.Overview(projects=list(tables))
    found = periods(**(spans or {})) if read else None
    return ms.build(notes(rows, **kw), overview, Settings(), strip if strip is not None else strip_of(overview),
                    found, now_ms=now)


def text(html: str) -> str:
    return re.sub(r"<[^>]+>", "", html)


DEMO = table("DEMO_phase2", "tblD")
DEMO2 = table("DEMO2", "tblE")


def head_items(result):
    return [(i.code, i.day.isoformat(), i.kind, i.days, i.red) for i in result.head]


# ---------- 页头「14 天内要到的」----------


class TestHead(unittest.TestCase):
    def test_a_period_end_is_an_upcoming_item_even_without_a_node_row(self):
        result = build([row(1, 日期=day(9))], [DEMO, DEMO2], {"tblE": ("2026-12-01", day(5))})
        self.assertIn(("DEMO2", day(5), ms.PERIOD_END, 5, False), head_items(result))
        html = mv.head(result)
        # 12-13 夜：一项一行，日期 · 项目 · 节点 / 指标（日期打头）。
        self.assertEqual(html, "<div class=strat-answer>14 天内要到的：<ul class=strat-due>"
                               "<li>12-16 · DEMO2 · 执行期结束 · 剩 5 天</li>"
                               "<li>12-20 · DEMO · 示例节点一 · 剩 9 天</li></ul></div>")
        self.assertEqual(mv.head_text(result),
                         "14 天内要到的：12-16 · DEMO2 · 执行期结束 · 剩 5 天；12-20 · DEMO · 示例节点一 · 剩 9 天")
        self.assertNotIn("tblE", mv.progress_rows(result), "DEMO2 一行没写：项目条上不摆进度")

    def test_three_and_fourteen_day_edges(self):
        rows = [row(n, 日期=day(offset), 内容=f"示例节点{offset}")
                for n, offset in enumerate((-1, 0, 3, 4, 14, 15), start=1)]
        result = build(rows, [DEMO, DEMO2], {"tblE": ("2026-12-01", day(3)), "tblD": ("2026-12-01", day(15))})
        self.assertEqual(head_items(result), [
            ("DEMO", day(0), ms.NODE, 0, True),
            ("DEMO", day(3), ms.NODE, 3, True),
            ("DEMO2", day(3), ms.PERIOD_END, 3, True),
            ("DEMO", day(4), ms.NODE, 4, False),
            ("DEMO", day(14), ms.NODE, 14, False),
        ])
        html = mv.head(result)
        self.assertIn("<li><span class=bad>12-11 · DEMO · 示例节点0 · 今天</span></li>", html)
        self.assertIn("<li><span class=bad>12-14 · DEMO · 示例节点3 · 剩 3 天</span></li>", html)
        self.assertIn("<li>12-15 · DEMO · 示例节点4 · 剩 4 天</li>", html, "第 4 天不标红")
        self.assertEqual(html.count("<li>"), 5, "一项一行")
        self.assertNotIn("示例节点-1", html, "节点过了那天就不列了")
        self.assertNotIn("示例节点15", html)

    def test_overdue_auto_metric_not_reached_is_red_and_stays_14_days(self):
        tables = [table("DEMO_phase2", "tblD", posts(2, date(2026, 12, 2)))]
        spans = {"tblD": ("2026-11-20", "2026-12-31")}
        for offset, listed in ((-3, True), (-14, True), (-15, False)):
            with self.subTest(offset=offset):
                result = build([row(1, 类别="指标", 内容="篇数", 目标="10", 日期=day(offset))], tables, spans)
                html = mv.head(result)
                if listed:
                    self.assertEqual(head_items(result), [("DEMO", day(offset), ms.METRIC, offset, True)])
                    self.assertIn(f"<span class=bad>{day(offset)[5:]} · DEMO · 篇数截止 2/10 · 过了 {-offset} 天"
                                  "</span>", html)
                else:
                    self.assertEqual(html, "<p class=strat-answer>14 天内要到的：没有</p>")

    def test_overdue_auto_metric_already_reached_drops_off(self):
        tables = [table("DEMO_phase2", "tblD", posts(3, date(2026, 12, 2)))]
        result = build([row(1, 类别="指标", 内容="篇数", 目标="3", 日期=day(-2))], tables,
                       {"tblD": ("2026-11-20", "2026-12-31")})
        self.assertEqual(result.head, [])

    def test_overdue_self_check_metric_is_not_red(self):
        for offset, listed in ((-2, True), (-14, True), (-15, False)):
            with self.subTest(offset=offset):
                result = build([row(1, 类别="指标", 内容="曝光量", 目标="1.2万", 日期=day(offset))], [DEMO],
                               {"tblD": ("2026-11-20", "2026-12-31")})
                html = mv.head(result)
                if listed:
                    self.assertEqual(head_items(result), [("DEMO", day(offset), ms.METRIC, offset, False)])
                    # 目标照人写的原话摆（12-11 晚起）：写的是「1.2万」就摆「1.2万」。
                    self.assertIn(f"{day(offset)[5:]} · DEMO · 曝光量截止 目标 1.2万 · 过了 {-offset} 天 · 自己核",
                                  html)
                    self.assertNotIn("class=bad", html)
                else:
                    self.assertEqual(result.head, [])

    def test_overdue_auto_metric_without_a_period_is_self_check(self):
        result = build([row(1, 类别="指标", 内容="爆贴", 目标="10", 日期=day(-1))], [DEMO])
        self.assertIn("爆贴截止 目标 10 · 过了 1 天 · 自己核", mv.head(result))
        self.assertNotIn("class=bad", mv.head(result))

    def test_upcoming_metric_in_three_days_is_red_unless_reached(self):
        tables = [table("DEMO_phase2", "tblD", posts(5, date(2026, 12, 2)))]
        spans = {"tblD": ("2026-11-20", "2026-12-31")}
        result = build([row(1, 类别="指标", 内容="篇数", 目标="5", 日期=day(2)),
                        row(2, 类别="指标", 内容="大爆", 目标="1", 日期=day(2)),
                        row(3, 类别="指标", 内容="曝光量", 目标="100", 日期=day(2))], tables, spans)
        reds = {i.text: i.red for i in result.head}
        self.assertEqual(reds, {"篇数": False, "大爆": True, "曝光量": True},
                         "做到了的不标红；没做到、自己核的 3 天内标红")

    def test_sorted_by_days_left_overdue_first(self):
        tables = [table("DEMO_phase2", "tblD"), table("DEMO2", "tblE")]
        rows = [row(1, 日期=day(6)), row(2, 项目代号="DEMO2", 日期=day(1)),
                row(3, 类别="指标", 内容="篇数", 目标="10", 日期=day(-4)),
                row(4, 项目代号="DEMO2", 日期=day(6))]
        result = build(rows, tables, {"tblD": ("2026-11-20", day(6))})
        self.assertEqual([(i.code, i.days, i.kind) for i in result.head],
                         [("DEMO", -4, ms.METRIC), ("DEMO2", 1, ms.NODE), ("DEMO", 6, ms.NODE),
                          ("DEMO", 6, ms.PERIOD_END), ("DEMO2", 6, ms.NODE)])

    def test_period_end_names_the_table_when_a_code_has_several(self):
        tables = [table("DEMO_phase1", "tblP1"), table("DEMO_phase2", "tblP2")]
        result = build([row(1, 日期=day(20))], tables, {"tblP1": ("2026-11-01", day(2)),
                                                       "tblP2": (day(3), "2027-01-31")})
        self.assertIn("12-13 · DEMO · 执行期结束（DEMO_phase1） · 剩 2 天", mv.head(result))

    def test_nothing_to_list(self):
        result = build([row(1, 类别="方向", 内容="示例方向甲", 日期=day(-2))], [DEMO])
        self.assertEqual(mv.head(result), "<p class=strat-answer>14 天内要到的：没有</p>")
        self.assertEqual(mv.head_text(result), "14 天内要到的：没有")

    def test_rows_of_a_closed_code_are_left_out(self):
        overview = summary.Overview(projects=[DEMO], disabled_tables=["OLDDEMO_phase1"])
        result = ms.build(notes([row(1, 项目代号="OLDDEMO", 日期=day(2)), row(2, 日期=day(5))]), overview,
                          Settings(), strip_of(overview), {}, now_ms=NOW)
        self.assertEqual([i.code for i in result.head], ["DEMO"])


# ---------- 项目条进度那一行 ----------


def golden_tables():
    """DEMO_phase2 执行期 11-25～12-31：执行期里 8 篇（2 篇爆贴、2 篇大爆、1 篇置顶成功），执行期以前 2 篇不算。"""
    inside = (posts(4, date(2026, 12, 2), start=1)
              + posts(2, date(2026, 12, 3), start=5, tags=["爆贴"])
              + [post(7, date(2026, 12, 4), tags=["大爆"], pin="置顶成功"), post(8, date(2026, 12, 5), tags=["大爆"])])
    before = posts(2, date(2026, 11, 10), start=20, tags=["爆贴"])
    return [table("DEMO_phase2", "tblD", inside + before)]


GOLDEN_SPANS = {"tblD": ("2026-11-25", "2026-12-31")}


def golden_rows():
    return [row(1, 日期="12-20", 内容="中期汇报"),
            row(2, 类别="指标", 内容="爆贴", 目标="6", 日期="12-21"),
            row(3, 类别="指标", 内容="篇数", 目标="12", 日期="12-21")]


class TestProgress(unittest.TestCase):
    def line(self, result, table_id="tblD"):
        return text(mv.progress_rows(result)[table_id])

    def test_golden_line(self):
        result = build(golden_rows(), golden_tables(), GOLDEN_SPANS)
        # 时间：(12-11 − 11-25) / (12-21 − 11-25) = 16 / 26 ≈ 0.62 → 6 成。
        self.assertEqual(self.line(result),
                         "下个节点 12-20 中期汇报（剩 9 天） · 爆贴 4/6（含铺评） · 篇数 8/12 · 时间过了 6 成")
        self.assertEqual(mv.progress_rows(result)["tblD"][:20], "<tr><td colspan=8>下个")

    def test_numbers_are_the_traffic_board_cells(self):
        overview = summary.Overview(projects=golden_tables())
        found = periods(**GOLDEN_SPANS)
        col = board.build(overview, Settings(), board.BoardQuery(per_project=True), now_ms=NOW,
                          periods=found).columns[0]
        numbers = ms.counts(overview, Settings(), ["tblD"], found, NOW)["tblD"]
        self.assertEqual(numbers[ms.POSTS], col.cells[board.CAT_ALL].count)
        self.assertEqual(numbers[ms.HOT], col.cells[board.CAT_HOT].count + col.cells[board.CAT_SUPER].count)
        self.assertEqual(numbers[ms.SUPER], col.cells[board.CAT_SUPER].count)
        self.assertEqual(numbers, {ms.POSTS: 8, ms.HOT: 4, ms.SUPER: 2, ms.PINNED: 1})

    def test_unknown_columns_are_to_be_checked_not_zero(self):
        tables = [table("DEMO_phase2", "tblD", posts(3, date(2026, 12, 2)), report_tags_available=False,
                        report_pin_available=False)]
        result = build([row(1, 类别="指标", 内容="爆贴", 目标="10", 日期="12-21"),
                        row(2, 类别="指标", 内容="置顶", 目标="5", 日期="12-21"),
                        row(3, 类别="指标", 内容="篇数", 目标="5", 日期="12-21")], tables, GOLDEN_SPANS)
        line = self.line(result)
        self.assertIn("爆贴 待核实/10（含铺评）", line)
        self.assertIn("置顶 待核实/5", line)
        self.assertIn("篇数 3/5", line)

    def test_same_code_several_tables_uses_the_current_one(self):
        tables = [table("DEMO_phase1", "tblP1", posts(5, date(2026, 11, 20), start=1)),
                  table("DEMO_phase2", "tblP2", posts(2, date(2026, 12, 5), start=10))]
        spans = {"tblP1": ("2026-11-01", "2026-11-30"), "tblP2": ("2026-12-01", "2026-12-21")}
        result = build([row(1, 类别="指标", 内容="篇数", 目标="10", 日期="12-21")], tables, spans)
        rows = mv.progress_rows(result)
        self.assertEqual(list(rows), ["tblP2"], "老表那一行下面不摆")
        # 只数第二张表执行期里的 2 篇；时间按 12-01 起算：10 / 20 = 5 成。
        self.assertEqual(text(rows["tblP2"]), "下个节点 12-21 执行期结束（剩 10 天） · 篇数 2/10 · 时间过了 5 成 比时间慢")
        self.assertEqual(result.progress["tblP2"].table_id, "tblP2")

    def test_current_table_not_on_the_strip_is_named(self):
        """新开的表还没发帖（不在项目条上）：进度按它数，摆在这个代号的老表那一行下面，开头写明是哪张表。"""
        tables = [table("DEMO_phase1", "tblP1", posts(5, date(2026, 11, 20))), table("DEMO_phase2", "tblP2")]
        spans = {"tblP1": ("2026-11-01", "2026-11-30"), "tblP2": ("2026-12-10", "2027-01-09")}
        result = build([row(1, 类别="指标", 内容="篇数", 目标="10", 日期="2027-01-09")], tables, spans,
                       strip=[SimpleNamespace(table_id="tblP1", label="DEMO_phase1")])
        self.assertEqual(text(mv.progress_rows(result)["tblP1"]),
                         "DEMO_phase2：下个节点 01-09 执行期结束（剩 29 天） · 篇数 0/10 · 时间过了 0 成")

    def test_same_name_rows_the_latest_wins(self):
        tables = [table("DEMO_phase2", "tblD", posts(3, date(2026, 12, 2)))]
        rows = [row(1, 类别="指标", 内容="爆贴", 目标="10", 日期="12-21"),
                row(2, 类别="指标", 内容="篇数", 目标="30", 日期="12-31"),
                row(3, 类别="指标", 内容="篇 数", 目标="20", 日期="12-21"),
                row(4, 类别="指标", 内容="爆帖", 目标="6", 日期="12-25")]
        result = build(rows, tables, GOLDEN_SPANS)
        metrics = [(m.name, m.target, m.day.isoformat()) for m in result.progress["tblD"].metrics]
        self.assertEqual(metrics, [("篇 数", 20, "2026-12-21"), ("爆帖", 6, "2026-12-25")])
        self.assertIn("爆帖 0/6（含铺评）", self.line(result))

    def test_slower_than_time_at_exactly_15_points_is_not_marked_but_16_is(self):
        # 执行期 12-01 起、截止 12-21、今天 12-11：时间过了 5 成。目标 100 篇：35 篇差 15 个点，34 篇差 16 个点。
        spans = {"tblD": ("2026-12-01", "2026-12-31")}
        rows = [row(1, 类别="指标", 内容="篇数", 目标="100", 日期="12-21")]
        for count, slow in ((35, False), (34, True)):
            with self.subTest(count=count):
                result = build(rows, [table("DEMO_phase2", "tblD", posts(count, date(2026, 12, 2)))], spans)
                html = mv.progress_rows(result)["tblD"]
                self.assertIn(f"篇数 {count}/100 · 时间过了 5 成", html)
                self.assertEqual("<span class='chip a'>比时间慢</span>" in html, slow)
                self.assertEqual(result.progress["tblD"].slow, slow)

    def test_slow_is_only_for_auto_metrics(self):
        result = build([row(1, 类别="指标", 内容="曝光量", 目标="100", 日期="12-12")], [DEMO],
                       {"tblD": ("2026-12-01", "2026-12-31")})
        self.assertNotIn("比时间慢", mv.progress_rows(result)["tblD"])

    def test_range_and_at_least_targets_count_from_the_lower_end(self):
        """12-11 晚起目标能写范围、「以上」：进度、比时间慢都按下限算，页面照原话摆。"""
        spans = {"tblD": ("2026-12-01", "2026-12-31")}
        for target in ("100-120", "100～120篇", "100 以上", "≥100", "100 左右"):
            for count, slow in ((35, False), (34, True)):
                with self.subTest(target=target, count=count):
                    rows = [row(1, 类别="指标", 内容="篇数", 目标=target, 日期="12-21")]
                    result = build(rows, [table("DEMO_phase2", "tblD", posts(count, date(2026, 12, 2)))], spans)
                    metric = result.progress["tblD"].metrics[0]
                    self.assertEqual((metric.key, metric.target, metric.target_text), (ms.POSTS, 100, target))
                    self.assertEqual(result.progress["tblD"].slow, slow)
                    self.assertIn(f"篇数 {count}/{target} · 时间过了 5 成", self.line(result))

    def test_a_range_is_done_at_its_lower_end(self):
        spans = {"tblD": ("2026-11-20", "2026-12-31")}
        for count, listed in ((3, False), (2, True)):
            with self.subTest(count=count):
                tables = [table("DEMO_phase2", "tblD", posts(count, date(2026, 12, 2)))]
                result = build([row(1, 类别="指标", 内容="篇数", 目标="3-5", 日期=day(-2))], tables, spans)
                self.assertEqual(bool(result.head), listed)
                if listed:
                    self.assertIn("篇数截止 2/3-5 · 过了 2 天", mv.head(result))

    def test_a_text_target_is_self_check_even_for_a_counted_name(self):
        result = build([row(1, 类别="指标", 内容="篇数", 目标="进入搜索前三", 日期="12-21")],
                       [table("DEMO_phase2", "tblD", posts(3, date(2026, 12, 2)))], {"tblD": ("2026-12-01", "2026-12-31")})
        metric = result.progress["tblD"].metrics[0]
        self.assertEqual((metric.key, metric.target, metric.target_text), ("", None, "进入搜索前三"))
        self.assertIn("篇数 目标 进入搜索前三 · 自己核", self.line(result))
        self.assertFalse(result.progress["tblD"].slow)
        got = ms.progress_json(result.progress["tblD"])["metrics"][0]
        self.assertEqual((got["auto"], got["target"], got["target_text"]), ("", None, "进入搜索前三"))

    def test_no_period_says_so_and_never_writes_zero(self):
        tables = [table("DEMO_phase2", "tblD", posts(3, date(2026, 12, 2)))]
        rows = golden_rows() + [row(4, 类别="指标", 内容="曝光量", 目标="100", 日期="12-21")]
        line = self.line(build(rows, tables))
        self.assertEqual(line, "下个节点 12-20 中期汇报（剩 9 天） · 没设执行期，进度算不了 · 曝光量 目标 100 · 自己核")
        self.assertNotIn("/", line)
        self.assertNotIn("比时间慢", line)

    def test_the_no_period_decision_is_one_helper(self):
        self.assertEqual(ms.period_problem(None), ms.NO_PERIOD)
        self.assertEqual(ms.period_problem(board.Period()), ms.NO_PERIOD)
        self.assertEqual(ms.period_problem(board.Period(end="2026-12-31")), ms.NO_START)
        self.assertEqual(ms.period_problem(board.Period(start="2026-12-01")), "")
        self.assertEqual(ms.period_problem(board.Period(start="2026-12-01"), read=False), ms.NOT_READ)
        line = self.line(build(golden_rows(), golden_tables(), {"tblD": ("", "2026-12-31")}))
        self.assertIn("执行期没填开始日期，进度算不了", line)
        line = self.line(build(golden_rows(), golden_tables(), read=False))
        self.assertIn("执行期还没读到，进度算不了", line)

    def test_a_code_without_rows_gets_no_line_but_its_period_end_is_in_the_head(self):
        result = build([row(1, 日期="12-20")], [DEMO, table("DEMO2", "tblE", posts(2, date(2026, 12, 2)))],
                       {"tblE": ("2026-12-01", day(4))})
        self.assertEqual(list(mv.progress_rows(result)), ["tblD"])
        self.assertIn("12-15 · DEMO2 · 执行期结束 · 剩 4 天", mv.head(result))

    def test_rows_of_any_kind_give_a_line(self):
        result = build([row(1, 类别="方向", 内容="示例方向甲", 日期="12-08")], golden_tables(), GOLDEN_SPANS)
        # 没有指标：时间按执行期从头到尾，(12-11 − 11-25) / (12-31 − 11-25) = 16 / 36 → 4 成。
        self.assertEqual(self.line(result), "下个节点 12-31 执行期结束（剩 20 天） · 时间过了 4 成")

    def test_next_node_is_the_nearest_of_a_node_and_the_period_end(self):
        for node_day, expected in (("12-12", "下个节点 12-12 示例节点一（剩 1 天）"),
                                   ("12-31", "下个节点 12-15 执行期结束（剩 4 天）"),
                                   ("12-15", "下个节点 12-15 示例节点一（剩 4 天）"),
                                   ("12-10", "下个节点 12-15 执行期结束（剩 4 天）")):
            with self.subTest(node_day=node_day):
                result = build([row(1, 日期=node_day)], golden_tables(), {"tblD": ("2026-11-25", "2026-12-15")})
                self.assertTrue(self.line(result).startswith(expected), self.line(result))
        result = build([row(1, 日期="12-12")], golden_tables(), GOLDEN_SPANS)
        self.assertIn("<span class=bad>下个节点 12-12", mv.progress_rows(result)["tblD"], "3 天以内标红")

    def test_time_uses_the_period_end_when_the_deadline_is_not_after_the_start(self):
        result = build([row(1, 类别="指标", 内容="篇数", 目标="100", 日期="11-20")], golden_tables(),
                       GOLDEN_SPANS)
        self.assertEqual(result.progress["tblD"].share, pn.time_share(TODAY, date(2026, 11, 25), date(2026, 12, 31)))

    def test_old_metrics_past_14_days_leave_the_line(self):
        rows = [row(1, 类别="指标", 内容="篇数", 目标="10", 日期=day(-15)),
                row(2, 类别="指标", 内容="大爆", 目标="2", 日期=day(-14))]
        line = self.line(build(rows, golden_tables(), GOLDEN_SPANS))
        self.assertNotIn("篇数", line)
        self.assertIn("大爆 2/2", line)

    def test_time_all_gone(self):
        result = build([row(1, 类别="指标", 内容="篇数", 目标="8", 日期="12-05")], golden_tables(), GOLDEN_SPANS)
        self.assertEqual(self.line(result), "下个节点 12-31 执行期结束（剩 20 天） · 篇数 8/8 · 时间过完了")


# ---------- 表的几种状态 ----------


class TestStates(unittest.TestCase):
    def views(self, result, failed=False):
        return mv.head(result, failed), mv.strip_note(result), mv.progress_rows(result)

    def test_not_created_not_wired_or_still_loading_adds_nothing(self):
        for snapshot in (None, notes((), "missing", location=None), notes((), "loading", location=None),
                         notes((), "error", location=None, read_at=None, error="FeishuError")):
            with self.subTest(state=getattr(snapshot, "state", None)):
                self.assertEqual(ms.state_of(snapshot), ms.OFF)
                result = ms.build(snapshot, summary.Overview(projects=[DEMO]), Settings(), [], {}, now_ms=NOW)
                self.assertEqual(self.views(result), ("", "", {}))
        self.assertEqual(self.views(None), ("", "", {}))

    def test_read_errors_are_one_grey_line(self):
        grey = "<p class=strat-answer><span class=muted>项目要事这次没读到</span></p>"
        for snapshot in (notes((), "error", read_at=None, error="FeishuError"), notes((), "broken", location=None),
                         notes((), "deleted"), notes([row(1)], error="FeishuError"),
                         notes((), missing=("目标",))):
            with self.subTest(state=snapshot.state, error=snapshot.error, missing=snapshot.missing):
                result = ms.build(snapshot, summary.Overview(projects=[DEMO]), Settings(),
                                  [SimpleNamespace(table_id="tblD", label="DEMO_phase2")], {}, now_ms=NOW)
                self.assertEqual(result.state, ms.ERROR)
                self.assertEqual(self.views(result), (grey, "", {}))

    def test_an_empty_table_is_one_grey_line_above_the_strip(self):
        blank = {"record_id": "rec9", "日期": "", "项目代号": "", "类别": "", "内容": "", "目标": "", "链接": ""}
        for rows in ((), (blank,)):
            with self.subTest(rows=len(rows)):
                result = build(rows, [DEMO, DEMO2], {"tblE": ("2026-12-01", day(2))})
                self.assertEqual(result.state, ms.EMPTY)
                self.assertEqual(self.views(result), ("", "<p class=sub>项目要事表还空着</p>", {}))

    def test_a_failure_is_one_grey_line(self):
        self.assertEqual(self.views(None, failed=True),
                         ("<p class=strat-answer><span class=muted>项目要事这次没算出来</span></p>", "", {}))

    def test_only_unreadable_rows_is_not_empty(self):
        result = build([row(1, 类别=None)], [DEMO])
        self.assertEqual(result.state, ms.READY)
        self.assertEqual(self.views(result), ("<p class=strat-answer>14 天内要到的：没有</p>", "", {}))


# ---------- 转义、链接 ----------


class TestEscaping(unittest.TestCase):
    def test_script_text_and_javascript_links(self):
        rows = [row(1, 日期="12-12", 内容="<script>alert(1)</script>", 链接="javascript:alert(1)"),
                row(2, 类别="指标", 内容="<b>示例</b>", 目标="5", 日期="12-13", 链接=" JavaScript:alert(2)"),
                row(3, 日期="12-14", 内容="示例'节点", 链接="https://demo.example.cn/doc?a=1&b='2'")]
        result = build(rows, golden_tables(), GOLDEN_SPANS)
        html = mv.head(result) + "".join(mv.progress_rows(result).values())
        self.assertNotIn("<script>", html)
        self.assertNotIn("<b>示例", html)
        self.assertIn("&lt;script&gt;alert(1)", html)
        self.assertIn("&lt;b&gt;示例&lt;/b&gt;", html)
        self.assertNotIn("javascript:", html.lower())
        self.assertIn("<a href='https://demo.example.cn/doc?a=1&amp;b=&#x27;2&#x27;' target=_blank "
                      "rel='noopener noreferrer'>示例&#x27;节点</a>", html)

    def test_long_text_is_cut_with_the_whole_text_in_the_title(self):
        long = "示例节点" * 6
        html = mv.head(build([row(1, 日期="12-12", 内容=long)], [DEMO]))
        self.assertIn(f"<span title='{long}'>{long[:mv.SHORT]}…</span>", html)

    def test_json_only_carries_http_links(self):
        result = build([row(1, 日期="12-12", 链接="javascript:alert(1)"),
                        row(2, 日期="12-13", 链接="https://demo.example.cn/a")], [DEMO])
        links = [i["link"] for i in ms.head_json(result)["items"]]
        self.assertEqual(links, ["", "https://demo.example.cn/a"])


# ---------- /api/strategy 那两样 ----------


class TestJson(unittest.TestCase):
    def test_head_and_progress(self):
        result = build(golden_rows(), golden_tables(), GOLDEN_SPANS)
        head = ms.head_json(result)
        self.assertEqual(head["state"], "ready")
        self.assertEqual(head["days"], 14)
        self.assertEqual(head["items"][0], {
            "code": "DEMO", "date": "2026-12-20", "kind": "node", "days_left": 9, "red": False,
            "text": "中期汇报", "link": "", "table_label": "", "self_check": False, "metric": None})
        self.assertEqual([(i["kind"], i["text"], i["metric"]["actual"], i["metric"]["target"])
                          for i in head["items"][1:]], [("metric", "爆贴", 4, 6), ("metric", "篇数", 8, 12)])
        progress = ms.progress_json(result.progress["tblD"])
        self.assertEqual(progress["period"], {"from": "2026-11-25", "to": "2026-12-31"})
        self.assertEqual(progress["time_tenths"], 6)
        self.assertEqual(progress["next"]["text"], "中期汇报")
        self.assertEqual([(m["name"], m["actual"], m["target"], m["auto"]) for m in progress["metrics"]],
                         [("爆贴", 4, 6, "爆贴"), ("篇数", 8, 12, "篇数")])
        self.assertEqual([m["target_text"] for m in progress["metrics"]], ["6", "12"], "12-11 晚多的原话")
        self.assertFalse(progress["slow"])
        self.assertIsNone(ms.progress_json(None))

    def test_states(self):
        self.assertIsNone(ms.head_json(None))
        self.assertIsNone(ms.head_json(ms.Result(state=ms.OFF)))
        self.assertEqual(ms.head_json(ms.Result(state=ms.EMPTY)), {"state": "empty", "days": 14, "items": []})
        self.assertEqual(ms.head_json(ms.Result(state=ms.ERROR)), {"state": "error", "days": 14, "items": []})
        self.assertEqual(ms.head_json(None, failed=True), {"state": "failed", "days": 14, "items": []})


# ---------- 页面上的位置 ----------


def strategy_board():
    return strategy.Board(as_of_ms=NOW, projects=[strategy.ProjectLine(label="DEMO_phase2", table_id="tblD"),
                                                  strategy.ProjectLine(label="DEMO2", table_id="tblE")])


def page(**kw):
    return panel_view.strategy_page(board=strategy_board(), error="", fetched_at=NOW / 1000, **kw)


class TestPage(unittest.TestCase):
    def test_without_notes_the_page_is_what_it_was(self):
        self.assertEqual(page(), page(notes_head="", notes_note="", notes_rows={}))
        self.assertEqual(page(), page(notes_rows=None))

    def test_where_the_lines_go(self):
        result = build(golden_rows(), golden_tables() + [DEMO2], GOLDEN_SPANS)
        html = page(notes_head=mv.head(result), notes_note=mv.strip_note(result),
                    notes_rows=mv.progress_rows(result))
        decide = html.index("<p class=strat-decide>")
        head = html.index("<div class=strat-answer>14 天内要到的：<ul class=strat-due><li>")
        self.assertLess(decide, head)
        # 「要交给执行的：…」那句不在页头了（12-14 前界面小改）：「14 天内要到的」后面不再跟第二个 strat-answer。
        self.assertEqual(html.count("class=strat-answer>"), 1)
        row_d = html.index("<td class=which><b>DEMO_phase2</b>")
        progress = html.index("<tr><td colspan=8>下个节点 12-20")
        row_e = html.index("<td class=which><b>DEMO2</b>")
        self.assertLess(row_d, progress)
        self.assertLess(progress, row_e)
        self.assertEqual(html.count("<td colspan=8>"), 1)
        summary_text = re.search(r"<textarea id=copySummary[^>]*>(.*?)</textarea>", html, re.S).group(1)
        self.assertNotIn("14 天内要到的", summary_text, "复制小结那两句另走 notes_summary（第 3 步），不从这几样里来")
        self.assertNotIn("下个节点", summary_text)

    def test_the_empty_line_sits_right_above_the_strip(self):
        result = build((), [DEMO])
        html = page(notes_head=mv.head(result), notes_note=mv.strip_note(result),
                    notes_rows=mv.progress_rows(result))
        self.assertIn("<p class=sub>项目要事表还空着</p><div class='tablewrap strat-wrap'><table class='strat "
                      "strat-strip'>", html)
        self.assertNotIn("14 天内要到的", html)

    def test_no_new_block_and_no_new_style(self):
        result = build(golden_rows(), golden_tables(), GOLDEN_SPANS)
        before, after = page(), page(notes_head=mv.head(result), notes_rows=mv.progress_rows(result))
        self.assertEqual(before.count("<h2"), after.count("<h2"))
        self.assertEqual(re.search(r"<style>.*?</style>", before, re.S).group(0),
                         re.search(r"<style>.*?</style>", after, re.S).group(0))
        for cls in ("strat-answer", "strat-due", "muted", "sub", "bad", "chip a"):
            with self.subTest(cls=cls):
                self.assertIn(cls.split()[-1], panel_view._STYLE)


if __name__ == "__main__":
    unittest.main()
