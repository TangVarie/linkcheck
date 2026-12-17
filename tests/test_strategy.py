"""策略面板（/strategy，xhsearch/strategy.py + panel_view.strategy_page）的单测。

全是编的数据：项目叫「项目A / 项目B」，素人编号是 S-1001 这种，作品 ID 是按序号拼的十六进制，
表是 tblA / tblB。不起真的飞书：读表的那一层要么是 summary.build_snapshot 直接喂 records，
要么是一个照 feishu.Bitable 的样子 autospec 出来的假客户端（数它被调了什么）。

钉的几件事：
* 「爆」只认「爆贴」「大爆」两个精确的选项名，「爆贴预备」「爆帖预备」「伪爆贴」进不来；
* 只有小红书判置顶，抖音只在项目里说一句；
* 归档线按每张表自己的天数，满 N 天整还在线内，「老帖继续查」名单上的不算归档；
* 名单先「置顶掉了」再「无置顶」，同组新发的在前，不设上限；
* 「该查没查」= 比这一行自己的间隔多出 12 小时，红字开关；
* 项目条「置顶掉了」和清单①一个范围（线内小红书爆贴），日报那个全表的数另写；
* 没填发布时间的行写「约第 x～y 天」，小的那头和归档线同一个发布时刻；
* 两个路由都要登录；飞书来的字一律转义；整页不写飞书、不多读一趟；
* 「这一期做出来没有」只拿 manual_numbers.Feed 内存里那一份：开页面、拉 JSON 不碰飞书，只在后台排一趟读；
* 第一句（_strat_decide）没有刚结束的执行期时和加这一段以前一字不差，有的话句首先说它。
"""

import json
import re
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from unittest import mock

from xhsearch import feishu, keep, links, manual_numbers, panel, panel_view, strategy, summary
from xhsearch.config import Settings

from tests.test_design import _raw_newline_in_js_string
from tests.test_panel import GOOD_PASSWORD, _called_names, _imported_modules, healthy_meta

UTC = timezone.utc
# 北京时间 12-08 14:00。
NOW = datetime(2026, 12, 8, 6, 0, tzinfo=UTC)
F = Settings().fields
PERSONA = summary.PERSONA_COLUMN


def ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


NOW_MS = ms(NOW)


class FrozenDatetime(datetime):
    """面板路由里的 datetime.now() 固定成 NOW（其余照常），路由测试不靠真实日期。"""

    @classmethod
    def now(cls, tz=None):
        return NOW if tz is None else NOW.astimezone(tz)


def xhs(n: int) -> str:
    return "https://www.xiaohongshu.com/explore/" + f"{n:024x}"


def dy(n: int) -> str:
    return f"https://www.douyin.com/video/{7300000000000000000 + n}"


def id_link(days: float, n: int = 0) -> str:
    """作品 ID 里编着「days 天前」那一刻的小红书链接（发布时间那一格留空时，机器按它推）。"""
    seconds = int((NOW - timedelta(days=days)).timestamp())
    return "https://www.xiaohongshu.com/explore/" + f"{seconds:08x}" + f"{n:016x}"


def rec(record_id, link, *, days=3.0, checked_hours=2.0, tags=(), pin="",
        persona="S-1001", comments=80, published=True, **cells):
    fields = {F.link: link, F.comment_count: comments, PERSONA: persona}
    if published:
        fields[F.publish_time] = ms(NOW - timedelta(days=days))
    if checked_hours is not None:
        fields[F.last_updated] = ms(NOW - timedelta(hours=checked_hours))
    if tags:
        fields[F.traffic_status] = list(tags)
    if pin:
        fields[F.pinned_status] = pin
    fields.update(cells)
    return {"record_id": record_id, "fields": fields}


def snap(records, *, label="项目A", table_id="tblA", settings=None, kept=None):
    return summary.build_snapshot(
        label=label, app_token="bascA", table_id=table_id, records=records,
        settings=settings or Settings(), now=NOW, kept=kept)


def build(*snaps, settings=None):
    overview = summary.Overview(projects=list(snaps), generated_at=NOW)
    return strategy.build(overview, settings or Settings(), now=NOW)


def visible_text(html: str) -> str:
    """去掉 <style> <script> 和标签，只留页面上看得见的字。"""
    html = re.sub(r"<style>.*?</style>|<script>.*?</script>", "", html, flags=re.S)
    return re.sub(r"<[^>]+>", "", html)


# ---------------------------------------------------------------- 爆：标签口径

class TestHotTags(unittest.TestCase):
    def test_only_the_exact_option_names_count(self):
        settings = Settings()
        cases = {
            "爆贴": "爆贴", "大爆": "大爆",
            "爆贴预备": "", "爆帖预备": "", "伪爆贴": "", "评估中": "", "": "",
        }
        for tag, expected in cases.items():
            row = summary.ReportRow(record_id="r", post_key="k", last_checked_ms=None,
                                    successfully_checked=True, negative_found=False,
                                    negative_digest_count=None,
                                    negative_count_lower_bound=False,
                                    tags=[tag] if tag else [])
            self.assertEqual(strategy.hot_level(row, settings), expected, tag)

    def test_both_tiers_on_one_row_reports_the_higher_one(self):
        row = summary.ReportRow(record_id="r", post_key="k", last_checked_ms=None,
                                successfully_checked=True, negative_found=False,
                                negative_digest_count=None, negative_count_lower_bound=False,
                                tags=["爆贴", "大爆"])
        self.assertEqual(strategy.hot_level(row, Settings()), "大爆")

    def test_lookalike_tags_never_reach_the_list_or_the_count(self):
        board = build(snap([
            rec("r1", xhs(1), tags=["爆贴"], pin="无置顶"),
            rec("r2", xhs(2), tags=["大爆"], pin="置顶掉了"),
            rec("r3", xhs(3), tags=["爆贴预备"], pin="无置顶"),
            rec("r4", xhs(4), tags=["爆帖预备"], pin="置顶掉了"),
            rec("r5", xhs(5), tags=["伪爆贴"], pin="无置顶"),
        ]))
        self.assertEqual(sorted(r.record_id for r in board.live), ["r1", "r2"])
        line = board.projects[0]
        self.assertEqual(line.hot, 2)
        self.assertEqual({r.record_id: r.level for r in board.live}, {"r1": "爆贴", "r2": "大爆"})

    def test_renamed_tag_follows_settings(self):
        """标签名跟着 settings 走（和日报那五样同一个 flag_tests），不在这里写死。"""
        settings = Settings()
        settings.tags.hot = "热帖"
        board = build(snap([rec("r1", xhs(1), tags=["热帖"], pin="无置顶"),
                            rec("r2", xhs(2), tags=["爆贴"], pin="无置顶")],
                           settings=settings), settings=settings)
        self.assertEqual([r.record_id for r in board.live], ["r1"])
        self.assertEqual(board.live[0].level, "热帖")

    def test_flag_tests_cover_exactly_the_report_keys(self):
        self.assertEqual(set(summary.flag_tests(Settings())), set(summary.FLAG_KEYS))

    def test_dead_risk_and_all_pin_lost_are_the_daily_report_numbers(self):
        project = snap([
            rec("r1", xhs(1), tags=["爆贴"], pin="置顶掉了"),
            rec("r2", xhs(2), tags=["风控中"]),
            rec("r3", xhs(3), tags=["链接失效"]),
            rec("r4", xhs(4), tags=["链接失效", "风控中"]),
        ])
        counts = summary.report_flags(project, Settings())["counts"]
        line = build(project).projects[0]
        self.assertEqual((line.pin_lost_all, line.link_dead, line.risk),
                         (counts["pin_lost"], counts["link_dead"], counts["risk"]))
        self.assertEqual((line.pin_lost, line.pin_lost_all, line.link_dead, line.risk),
                         (1, 1, 2, 2))

    def _lost_everywhere(self):
        # 同一个项目四行「置顶掉了」：线内小红书爆贴、已归档的小红书爆贴、没爆的小红书、手填的抖音爆贴。
        return snap([
            rec("in", xhs(1), tags=["爆贴"], pin="置顶掉了", days=5),
            rec("old", xhs(2), tags=["大爆"], pin="置顶掉了", days=50, checked_hours=900),
            rec("cold", xhs(3), tags=["评估中"], pin="置顶掉了", days=6),
            rec("dy", dy(4), tags=["爆贴"], pin="置顶掉了", days=4),
            rec("ok", xhs(5), tags=["爆贴"], pin="置顶成功", days=3),
        ])

    def test_strip_pin_lost_matches_list_one(self):
        """项目条「其中置顶掉了」= 清单①线内这个项目「补置顶」的行数；日报那个全表的数另记。"""
        project = self._lost_everywhere()
        board = build(project)
        line = board.projects[0]
        repin_live = [r.record_id for r in board.live if r.next_step == "补置顶"]
        repin_archived = [r.record_id for r in board.archived if r.next_step == "补置顶"]
        self.assertEqual(repin_live, ["in"])
        self.assertEqual(repin_archived, ["old"])
        self.assertEqual(line.pin_lost, len(repin_live))
        self.assertEqual(line.pin_lost_archived, len(repin_archived))
        self.assertEqual(line.pin_lost_all,
                         summary.report_flags(project, Settings())["counts"]["pin_lost"])
        self.assertEqual((line.pin_lost, line.pin_lost_archived, line.pin_lost_all,
                          line.pin_lost_elsewhere), (1, 1, 4, 2))
        self.assertEqual((line.hot, line.pinned), (2, 1))

    def test_strip_cell_shows_the_report_number_only_when_different(self):
        html = panel_view.strategy_page(board=build(self._lost_everywhere()), error="",
                                        fetched_at=NOW.timestamp())
        self.assertIn("<td class='right num c-lost'>1<span class=strat-also>全表 4，同日报</span>"
                      "</td>", html)
        self.assertIn("<th class=right>其中置顶掉了</th>", html)
        self.assertIn("<th>失效 · 风控（全表，同日报）</th>", html)
        same = build(snap([rec("in", xhs(1), tags=["爆贴"], pin="置顶掉了")]))
        html = panel_view.strategy_page(board=same, error="", fetched_at=NOW.timestamp())
        self.assertIn("<td class='right num c-lost'>1</td>", html)
        self.assertNotIn("同日报</span>", html)

    def test_only_monitored_rows_count(self):
        """没勾「是否巡查」的行（临时查过的 adhoc 行）不进名单、不进数。"""
        table = SpyTable([
            rec("r1", xhs(1), tags=["爆贴"], pin="无置顶"),
            rec("r2", xhs(2), tags=["爆贴"], pin="无置顶", checked_hours=1,
                **{F.monitoring: False}),
        ])
        overview = panel.collect([("项目A", table)], Settings(), {}, now=NOW)
        board = strategy.build(overview, Settings(), now=NOW)
        self.assertEqual([r.record_id for r in board.live], ["r1"])
        self.assertEqual(board.projects[0].rows, 1)
        self.assertEqual(board.projects[0].hot, 1)

    def test_pinned_ok_and_blank_are_not_listed_but_counted(self):
        board = build(snap([
            rec("r1", xhs(1), tags=["爆贴"], pin="置顶成功"),
            rec("r2", xhs(2), tags=["爆贴"]),
            rec("r3", xhs(3), tags=["大爆"], pin="无置顶"),
        ]))
        line = board.projects[0]
        self.assertEqual([r.record_id for r in board.live], ["r3"])
        self.assertEqual((line.pinned, line.hot, line.pin_blank, line.unpinned), (1, 3, 1, 1))
        self.assertEqual([r.next_step for r in board.live], ["安排置顶"])

    def test_missing_columns_are_unknown_not_zero(self):
        project = snap([rec("r1", xhs(1), tags=["爆贴"], pin="无置顶")])
        project.report_pin_available = False
        line = build(project).projects[0]
        self.assertEqual(line.hot, 1)
        self.assertIsNone(line.pinned)
        self.assertIsNone(line.pin_lost)
        project.report_tags_available = False
        line = build(project).projects[0]
        self.assertIsNone(line.hot)
        self.assertIsNone(line.risk)


# ---------------------------------------------------------------- 小红书 / 抖音

class TestPlatforms(unittest.TestCase):
    def test_douyin_is_counted_but_never_listed(self):
        board = build(snap([
            rec("x1", xhs(1), tags=["爆贴"], pin="无置顶"),
            rec("d1", dy(1), tags=["爆贴"]),
            # 抖音那一格就算有人手填了「无置顶」，也不判、不进名单。
            rec("d2", dy(2), tags=["大爆"], pin="无置顶"),
            rec("d3", dy(3), tags=["爆贴"], days=45),
        ]))
        self.assertEqual([r.record_id for r in board.live], ["x1"])
        self.assertEqual(board.archived, [])
        line = board.projects[0]
        self.assertEqual((line.hot, line.pinned), (1, 0))
        self.assertEqual((line.douyin_hot, line.douyin_hot_archived), (2, 1))

    def test_douyin_gets_one_sentence_per_project(self):
        board = build(snap([rec("d1", dy(1), tags=["爆贴"]), rec("d2", dy(2), tags=["大爆"]),
                            rec("d3", dy(3), tags=["爆贴"], days=45)]))
        text = visible_text(panel_view.strategy_page(board=board, error="",
                                                     fetched_at=NOW.timestamp()))
        self.assertIn("项目A：抖音 2 篇爆贴，抖音不判置顶（另有 1 篇已归档）", text)
        self.assertEqual(text.count("抖音不判置顶"), 1)

    def test_no_douyin_no_sentence(self):
        board = build(snap([rec("x1", xhs(1), tags=["爆贴"], pin="无置顶")]))
        text = visible_text(panel_view.strategy_page(board=board, error="",
                                                     fetched_at=NOW.timestamp()))
        self.assertNotIn("抖音不判置顶", text)


# ---------------------------------------------------------------- 归档线

class TestArchiveSplit(unittest.TestCase):
    """走真的 panel.collect（逐表 settings_for），归档线是读表时按每张表自己算的。"""

    def _overview(self, kept=None):
        short = Settings()
        short.refresh.archive_after_days = 10
        table_a = SpyTable([
            rec("a30", xhs(1), tags=["爆贴"], pin="无置顶", days=30),
            rec("a31", xhs(2), tags=["爆贴"], pin="无置顶", days=31),
            rec("a20", xhs(3), tags=["爆贴"], pin="置顶掉了", days=20),
            rec("a40", xhs(4), tags=["大爆"], pin="无置顶", days=40),
        ], table_id="tblA")
        table_b = SpyTable([
            rec("b10", xhs(11), tags=["爆贴"], pin="无置顶", days=10.9),
            rec("b11", xhs(12), tags=["爆贴"], pin="无置顶", days=11),
            rec("b20", xhs(13), tags=["爆贴"], pin="置顶掉了", days=20),
        ], table_id="tblB")
        settings_for = lambda table_id: short if table_id == "tblB" else Settings()  # noqa: E731
        overview = panel.collect([("项目A", table_a), ("项目B", table_b)], Settings(), {},
                                 now=NOW, settings_for=settings_for, kept=kept)
        return strategy.build(overview, Settings(), now=NOW)

    def test_each_table_uses_its_own_line(self):
        board = self._overview()
        self.assertEqual(sorted(r.record_id for r in board.live), ["a20", "a30", "b10"])
        self.assertEqual(sorted(r.record_id for r in board.archived), ["a31", "a40", "b11", "b20"])
        lines = {p.label: p for p in board.projects}
        self.assertEqual((lines["项目A"].archive_days, lines["项目B"].archive_days), (30, 10))
        self.assertEqual((lines["项目A"].unpinned, lines["项目A"].unpinned_archived), (2, 2))
        self.assertEqual((lines["项目B"].unpinned, lines["项目B"].unpinned_archived), (1, 2))
        # 项目条「归档线内爆了」只数线内的。
        self.assertEqual((lines["项目A"].hot, lines["项目B"].hot), (2, 1))

    def test_exactly_on_the_line_is_still_inside(self):
        """满 30 天整（第 30 天）还在 30 天的线内，第 31 天才算归档；10 天的表同理。"""
        board = self._overview()
        inside = {r.record_id: r for r in board.live}
        self.assertEqual(inside["a30"].age_days(NOW_MS), 30)
        self.assertEqual(inside["b10"].age_days(NOW_MS), 10)
        outside = {r.record_id: r for r in board.archived}
        self.assertEqual(outside["a31"].age_days(NOW_MS), 31)
        self.assertEqual(outside["b11"].age_days(NOW_MS), 11)
        self.assertTrue(all(r.archived for r in board.archived))
        self.assertFalse(any(r.archived for r in board.live))

    def test_kept_posts_stay_inside(self):
        """「老帖继续查」名单上的老帖照常在查，和监控面板一样不算已归档。"""
        book = keep.parse_value({"xhs:" + f"{4:024x}": {"at": NOW_MS - 1000, "aka": []}})
        board = self._overview(kept=book)
        inside = {r.record_id: r for r in board.live}
        self.assertIn("a40", inside)
        self.assertTrue(inside["a40"].kept)
        self.assertFalse(inside["a40"].archived)
        self.assertNotIn("a40", [r.record_id for r in board.archived])

    def test_inferred_rows_use_the_lines_publish_time_for_the_day(self):
        """没填发布时间、链接 ID 31～44 天前的行：归档线按最晚可能的发布时刻（ID + 14 天）判，
        还在 30 天的线内；「第几天」小的那头和它同一个时刻，不会写出一个线内的「第 40 天」。"""
        records = [rec(f"id{d}", id_link(d, d), tags=["爆贴"], pin="无置顶", published=False,
                       checked_hours=1) for d in (31, 40, 44, 45)]
        board = build(snap(records))
        inside = {r.record_id: r for r in board.live}
        self.assertEqual(sorted(inside), ["id31", "id40", "id44"])
        self.assertEqual([r.record_id for r in board.archived], ["id45"])
        self.assertEqual(inside["id31"].age_span(NOW_MS), (17, 31))
        self.assertEqual(inside["id40"].age_span(NOW_MS), (26, 40))
        self.assertEqual(inside["id44"].age_span(NOW_MS), (30, 44))  # 正好在线上
        self.assertEqual(board.archived[0].age_span(NOW_MS), (31, 45))
        line = board.projects[0] if board.projects else board.others[0]
        for row in board.live:
            low, _high = row.age_span(NOW_MS)
            self.assertLessEqual(low, line.archive_days, row.record_id)
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        self.assertIn("约第 26～40 天", html)
        self.assertIn("约第 30～44 天", html)
        self.assertNotIn(">约第 40 天<", html)
        self.assertIn("小的那头按最晚可能的发布时刻算，归档线也按它判", visible_text(html))

    def test_archived_rows_render_in_a_collapsed_block(self):
        board = self._overview()
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        fold = re.search(r"<details class=fold>(.*?)</details>", html, re.S)
        self.assertIsNotNone(fold)
        self.assertNotIn("<details class=fold open", html)
        self.assertIn("已归档，状态停在最后一次检查，<b>4</b> 条", fold.group(1))
        for record_id in ("a31", "a40", "b11", "b20"):
            self.assertIn(f"&amp;record={record_id}'", fold.group(1))
        self.assertNotIn("&amp;record=a30'", fold.group(1))
        # 这一块开头写着「补不补置顶，策略定」：下一步是给策略的问句，不是直接交给执行的词。
        self.assertIn("<td class='nowrap c-next'><b>策略定：安排置顶？</b></td>", fold.group(1))
        self.assertIn("<td class='nowrap c-next'><b>策略定：补置顶？</b></td>", fold.group(1))
        self.assertNotIn("<b>安排置顶</b>", fold.group(1))
        live = html[html.index("id=s-pin"):html.index("<details class=fold>")]
        self.assertIn("<td class='nowrap c-next'><b>补置顶</b></td>", live)
        self.assertNotIn("策略定：", live)


# ---------------------------------------------------------------- 排序

class TestSortOrder(unittest.TestCase):
    def test_lost_first_then_never_newest_first(self):
        board = build(snap([
            rec("never-old", xhs(1), tags=["爆贴"], pin="无置顶", days=9),
            rec("lost-old", xhs(2), tags=["爆贴"], pin="置顶掉了", days=20),
            rec("never-new", xhs(3), tags=["大爆"], pin="无置顶", days=1),
            rec("lost-new", xhs(4), tags=["爆贴"], pin="置顶掉了", days=2),
            rec("never-mid", xhs(5), tags=["爆贴"], pin="无置顶", days=4),
        ]))
        self.assertEqual([r.record_id for r in board.live],
                         ["lost-new", "lost-old", "never-new", "never-mid", "never-old"])
        self.assertEqual([r.next_step for r in board.live],
                         ["补置顶", "补置顶", "安排置顶", "安排置顶", "安排置顶"])

    def test_sort_spans_projects_and_unknown_publish_goes_last(self):
        def row(record_id, step, publish_ms, table_id="tblA"):
            return strategy.PinRow(
                project="项目", table_id=table_id, record_id=record_id, record_url="",
                persona="", post_url="", level="爆贴", pin_status="", next_step=step,
                comment_count=None, checked_ms=None, publish_ms=publish_ms,
                publish_inferred=False, archived=False, kept=False)
        rows = [row("n-unknown", "安排置顶", None), row("n-b", "安排置顶", 5, "tblB"),
                row("l-a", "补置顶", 1), row("n-a", "安排置顶", 9)]
        order = {"tblA": 0, "tblB": 1}
        rows.sort(key=lambda r: strategy._sort_key(r, order))
        self.assertEqual([r.record_id for r in rows], ["l-a", "n-a", "n-b", "n-unknown"])

    def test_no_row_cap(self):
        records = [rec(f"r{i}", xhs(100 + i), tags=["爆贴"], pin="无置顶", days=i % 25)
                   for i in range(260)]
        board = build(snap(records))
        self.assertEqual(len(board.live), 260)
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        self.assertEqual(html.count("<b>安排置顶</b>"), 260)


# ---------------------------------------------------------------- 该查没查

class TestStaleFlag(unittest.TestCase):
    """发布 1 天的行间隔 8 小时：多出 12 小时 = 20 小时还没查才标红（正好 20 小时不算）。"""

    def _line(self, *records):
        return build(snap(list(records))).projects[0]

    def test_threshold(self):
        self.assertEqual(self._line(rec("r", xhs(1), days=1, checked_hours=19)).overdue_rows, 0)
        self.assertEqual(self._line(rec("r", xhs(1), days=1, checked_hours=20)).overdue_rows, 0)
        self.assertEqual(self._line(rec("r", xhs(1), days=1, checked_hours=21)).overdue_rows, 1)

    def test_uses_each_rows_own_interval(self):
        """发布 5 天的行是 24 小时档：30 小时没查不算，37 小时算。"""
        self.assertEqual(self._line(rec("r", xhs(1), days=5, checked_hours=30)).overdue_rows, 0)
        self.assertEqual(self._line(rec("r", xhs(1), days=5, checked_hours=37)).overdue_rows, 1)

    def test_table_override_moves_the_threshold(self):
        slow = Settings()
        slow.refresh.tiers = [(2, 48), (7, 48), (30, 72)]
        line = build(snap([rec("r", xhs(1), days=1, checked_hours=40)], settings=slow)).projects[0]
        self.assertEqual(line.overdue_rows, 0)

    def test_never_checked_and_archived_rows_are_not_overdue(self):
        line = self._line(rec("new", xhs(1), days=0.1, checked_hours=None),
                          rec("old", xhs(2), days=45, checked_hours=900))
        self.assertEqual(line.overdue_rows, 0)

    def test_flag_on_and_off_in_the_page(self):
        stale = build(snap([rec("r1", xhs(1), days=1, checked_hours=30),
                            rec("r2", xhs(2), days=1, checked_hours=3)]))
        html = panel_view.strategy_page(board=stale, error="", fetched_at=NOW.timestamp())
        # 「最近一次」是这张表最近查到的那一刻（北京时间，带日期）。
        self.assertIn("<span class=strat-flag>有 1 行该查没查，最近一次是 12-08 11:00，"
                      "先别按这个数下判断</span>", html)
        fresh = build(snap([rec("r1", xhs(1), days=1, checked_hours=3)]))
        html = panel_view.strategy_page(board=fresh, error="", fetched_at=NOW.timestamp())
        self.assertNotIn("该查没查，最近一次是", html)

    def test_stale_project_looks_different_from_unpinned(self):
        """该查没查：页头下面一句、整行浅红、「最近查到」红字；只是有爆了没置顶或置顶掉了的不这样。"""
        stale = build(snap([rec("r1", xhs(1), days=1, checked_hours=30, tags=["爆贴"],
                                pin="无置顶")], label="项目B", table_id="tblB"),
                      snap([rec("r2", xhs(2), days=1, checked_hours=3, tags=["爆贴"],
                                pin="无置顶")], label="项目A", table_id="tblA"))
        html = panel_view.strategy_page(board=stale, error="", fetched_at=NOW.timestamp())
        text = visible_text(html)
        self.assertIn("这些项目的数是旧的，比它们自己的间隔多出 12 小时还没查："
                      "项目B 有 1 行该查没查（最近一次是 12-07 08:00），它的数先别用："
                      "S-1001 表里这一行。", text)
        self.assertNotIn("项目A 有", text)
        self.assertLess(html.index("这些项目的数是旧的"), html.index("id=s-proj"))
        self.assertEqual(html.count("<tr class=strat-stale>"), 1)
        self.assertIn("<td class='nowrap num c-when'><span class=bad>12-07 08:00</span></td>", html)
        self.assertIn("<td class='nowrap num c-when'>11:00</td>", html)

    def test_list_rows_from_overdue_checks_say_so(self):
        board = build(snap([rec("old", xhs(1), days=1, checked_hours=30, tags=["爆贴"],
                                pin="无置顶", comments=55),
                            rec("new", xhs(2), days=1, checked_hours=3, tags=["爆贴"],
                                pin="无置顶", comments=66)]))
        self.assertEqual({r.record_id: r.overdue for r in board.live}, {"old": True, "new": False})
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        self.assertIn("<span class=num>55</span><span class=bad>（12-07 08:00，该查没查）</span>", html)
        self.assertIn("<span class=num>66</span><span class=muted>（11:00）</span>", html)
        self.assertEqual({r["record_id"]: r["overdue"] for r in strategy.board_json(board)["live"]},
                         {"old": True, "new": False})

    def _banner(self, html):
        start = html.index("<div class=problem>")
        return html[start:html.index("</div>", start)]

    def test_banner_links_every_overdue_row_even_when_it_is_not_listed(self):
        """该查没查的行置顶好好的（不在名单里）：页头那块逐行给素人编号和「表里这一行」，
        再说怎么办。只是普通链接，不是按钮、不是表单。"""
        board = build(snap([rec("ok", xhs(1), days=1, checked_hours=30, tags=["爆贴"],
                                pin="置顶成功", persona="S-1007"),
                            rec("fresh", xhs(2), days=1, checked_hours=3, persona="S-1008")]))
        self.assertEqual(board.live, [])
        self.assertEqual([(r.record_id, r.persona) for r in board.projects[0].overdue_list],
                         [("ok", "S-1007")])
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        banner = self._banner(html)
        self.assertIn("&amp;record=ok' target=_blank rel='noopener noreferrer'>表里这一行</a>",
                      banner)
        self.assertNotIn("record=fresh", banner)
        self.assertNotRegex(banner, r"<(button|form|input)\b")
        # 12-14 前界面小改：不教策略去飞书勾「排队刷新」、不写价钱。
        self.assertIn("项目A 有 1 行该查没查（最近一次是 12-08 11:00），它的数先别用：S-1007 表里这一行。"
                      "机器会自己补查；半天后这里还在，截图发 owner（多半是机器没按时跑）。",
                      visible_text(banner))
        self.assertNotIn("¥", banner)
        self.assertNotIn("排队刷新", banner)

    def test_banner_lists_at_most_five_rows_per_project_oldest_first(self):
        records = [rec(f"r{i}", xhs(i), days=1, checked_hours=30 + i, persona=f"S-10{i:02d}")
                   for i in range(7)]
        records[2]["fields"][PERSONA] = ""
        board = build(snap(records))
        self.assertEqual([r.record_id for r in board.projects[0].overdue_list],
                         ["r6", "r5", "r4", "r3", "r2", "r1", "r0"])
        text = visible_text(self._banner(panel_view.strategy_page(
            board=board, error="", fetched_at=NOW.timestamp())))
        self.assertIn("项目A 有 7 行该查没查（最近一次是 12-07 08:00），它的数先别用："
                      "S-1006 表里这一行、S-1005 表里这一行、S-1004 表里这一行、"
                      "S-1003 表里这一行、（没填素人编号） 表里这一行，另有 2 行没列出。", text)

    def test_banner_without_a_table_link_says_where_to_find_the_row(self):
        project = snap([rec("r1", xhs(1), days=1, checked_hours=30)])
        project.table_url = ""
        html = panel_view.strategy_page(board=build(project), error="",
                                        fetched_at=NOW.timestamp())
        banner = self._banner(html)
        self.assertNotIn("<a ", banner)
        self.assertIn("它的数先别用：S-1001。机器会自己补查；半天后这里还在，截图发 owner",
                      visible_text(banner))

    def test_all_clear_answer_says_some_numbers_are_old(self):
        """名单空着、但有项目的数是旧的：标题下面那句不给光秃秃的「没有」。
        12-14 前界面小改：「要交给执行的」那句不在页头了；「今天要你定的」指到下面浅红那块，「数是旧的」只在那块说一次。"""
        board = build(snap([rec("r1", xhs(1), days=1, checked_hours=30, tags=["爆贴"],
                                pin="置顶成功")]))
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        decide = visible_text(re.search(r"<p class=strat-decide>(.*?)</p>", html).group(1))
        self.assertIn("但这不是结论：下面浅红那块里的 1 个项目先别算。", decide)
        self.assertNotIn("没有。", decide)
        first_screen = html[:html.index("<details")]
        self.assertEqual(visible_text(first_screen).count("数是旧的"), 1, "一屏只说一次")

    def test_no_banner_without_stale_rows(self):
        board = build(snap([rec("r1", xhs(1), days=1, checked_hours=3)]))
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        self.assertNotIn("这些项目的数是旧的", html)
        self.assertNotIn("<tr class=strat-stale>", html)


# ---------------------------------------------------------------- 项目条的分组

class TestProjectGroups(unittest.TestCase):
    def test_recent_quiet_with_open_items_and_quiet(self):
        board = build(
            snap([rec("r1", xhs(1), days=2), rec("r2", xhs(2), days=12)], label="项目A",
                 table_id="tblA"),
            snap([rec("r3", xhs(3), days=40, tags=["风控中"])], label="项目B", table_id="tblB"),
            snap([rec("r4", xhs(4), days=40)], label="项目C", table_id="tblC"),
            snap([rec("r5", xhs(5), days=50, tags=["爆贴"], pin="无置顶")], label="项目D",
                 table_id="tblD"),
        )
        self.assertEqual([p.label for p in board.projects], ["项目A"])
        self.assertEqual((board.projects[0].posted_recent,
                          board.projects[0].posted_quiet_window), (1, 2))
        self.assertEqual([p.label for p in board.others], ["项目B", "项目D"])
        self.assertEqual(board.quiet, ["项目C"])
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        self.assertIn("<h2 id=s-other>其他项目", html)
        self.assertLess(html.index("id=s-pin"), html.index("id=s-other"))

    def test_other_projects_are_one_sentence_each(self):
        """「其他项目」不套七列的项目条（那几列在这一块总是 0），一个项目一句话说挂着什么。"""
        records = [rec(f"d{i}", xhs(400 + i), days=50 + i, checked_hours=24 * 20 + 6,
                       tags=["爆贴"], pin="无置顶", persona=f"S-40{i}") for i in range(3)]
        records += [rec(f"x{i}", xhs(450 + i), days=60, checked_hours=24 * 20 + 6,
                        tags=["链接失效"]) for i in range(4)]
        records.append(rec("c", xhs(460), days=40, checked_hours=24 * 20 + 6, tags=["评估中"],
                           pin="置顶掉了"))
        board = build(snap([rec("r1", xhs(1), days=2)], label="项目A", table_id="tblA"),
                      snap(records, label="项目D", table_id="tblD"))
        self.assertEqual([p.label for p in board.others], ["项目D"])
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        other = html[html.index("id=s-other"):]
        self.assertNotIn("<table", other)
        self.assertIn("<li><b>项目D</b>：已归档的小红书爆贴里 3 篇没置顶或置顶掉了、"
                      "另有 1 行标着置顶掉了（不是小红书爆贴，同日报）、失效 4；"
                      "最近查到 11-18 08:00，之后不再自动查，状态停在那时。</li>", other)
        self.assertIn("这一块不写比上次结算新出现，要看就看日报。", other)

    def test_other_project_still_checked_and_stale(self):
        """45 天归档线的表：发了 35 天的爆贴还在线内、还在查，只是没按时查。"""
        long_line = Settings()
        long_line.refresh.archive_after_days = 45
        project = snap([rec("r", xhs(1), days=35, checked_hours=200, tags=["爆贴"],
                            pin="无置顶")], label="项目F", table_id="tblF", settings=long_line)
        board = build(project)
        self.assertEqual([p.label for p in board.others], ["项目F"])
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        self.assertIn("<li><b>项目F</b>：归档线内 1 篇小红书爆贴没置顶或置顶掉了；最近查到 11-30 06:00；"
                      "<span class=bad>有 1 行该查没查，最近一次是 11-30 06:00，"
                      "先别按这个数下判断</span>。</li>", html)

    def _stale_but_nothing_open(self):
        """近 30 天没发帖、什么都没挂着，但有一行该查没查的两种项目：
        项目G 是 45 天归档线的表，发了 35 天的爆贴置顶好好的，100 小时没查（这一档 72 小时）；
        项目H 是默认 30 天的表，发布时间没填、链接 ID 是 35 天前（归档线按最晚可能的那天算，
        还在线内），同样 100 小时没查。"""
        long_line = Settings()
        long_line.refresh.archive_after_days = 45
        return (snap([rec("r", xhs(1), days=35, checked_hours=100, tags=["爆贴"],
                          pin="置顶成功")], label="项目G", table_id="tblG", settings=long_line),
                snap([rec("h", id_link(35, 2), published=False, checked_hours=100)],
                     label="项目H", table_id="tblH"),
                snap([rec("c", xhs(3), days=40)], label="项目C", table_id="tblC"))

    def test_stale_project_never_lands_in_the_quiet_line(self):
        """Codex P2：这种项目以前进了最后那行「什么都没有」的名字里，页头那块「数是旧的」也跟着丢了
        （_stale_banner 只看项目条和「其他项目」）。它的数是旧的，不能说它什么都没有。"""
        board = build(*self._stale_but_nothing_open())
        self.assertEqual(board.quiet, ["项目C"])
        self.assertEqual([p.label for p in board.others], ["项目G", "项目H"])
        for line in board.others:
            self.assertEqual((line.posted_quiet_window, line.open_items, line.overdue_rows),
                             (0, 0, 1), line.label)
        stale_labels = {p.label for p in (*board.projects, *board.others) if p.overdue_rows}
        self.assertEqual(stale_labels & set(board.quiet), set())
        text = visible_text(panel_view.strategy_page(board=board, error="",
                                                     fetched_at=NOW.timestamp()))
        # 它们那一句没有数（什么都没挂着），页头那块不说「数先别用」，说「没有」先别当真；
        # 那一行置顶好好的、不在名单里，页头那块给它的「表里这一行」。
        self.assertIn("项目G 有 1 行该查没查（最近一次是 12-04 10:00），"
                      "它那边「没有要处理的」先别当真：S-1001 表里这一行。", text)
        self.assertIn("项目H 有 1 行该查没查（最近一次是 12-04 10:00），"
                      "它那边「没有要处理的」先别当真：S-1001 表里这一行。", text)
        self.assertIn("近 30 天没有新帖、没有挂着要处理的行、也没有该查没查的行：项目C。", text)

    def test_stale_only_other_line_says_why_it_is_there(self):
        """只因为该查没查才在「其他项目」的：不写「挂着要处理的行」（什么都没挂着），
        写眼下没看到、但这个「没有」不作数，红字写几行该查没查；时刻只写一次。"""
        html = panel_view.strategy_page(board=build(*self._stale_but_nothing_open()), error="",
                                        fetched_at=NOW.timestamp())
        self.assertIn("<li><b>项目G</b>：眼下没看到要处理的行，但这个「没有」不作数："
                      "<span class=bad>有 1 行该查没查，最近一次是 12-04 10:00</span>。</li>", html)
        other = html[html.index("id=s-other"):]
        self.assertNotIn("：挂着要处理的行", other)
        self.assertNotIn("先别按这个数下判断", other)
        self.assertIn("近 30 天没有新帖，但还挂着要处理的行、有爆贴的置顶状态还空着、"
                      "表里少了「流量状态」或「置顶状态」那一列，或者有行该查没查。"
                      "一个项目一句：为什么在这里、最近查到几点。", visible_text(other))

    def test_blank_pin_status_keeps_a_project_out_of_the_quiet_line(self):
        """45 天归档线的表，发了 35 天的爆贴置顶状态还空着（机器还没判过）、刚查过：
        置顶上没上不知道，不能和「什么都没有」的项目放一起。"""
        long_line = Settings()
        long_line.refresh.archive_after_days = 45
        project = snap([rec("k", xhs(9), days=35, checked_hours=2, tags=["爆贴"])],
                       label="项目K", table_id="tblK", settings=long_line)
        board = build(project, snap([rec("c", xhs(3), days=40)], label="项目C", table_id="tblC"))
        self.assertEqual(board.quiet, ["项目C"])
        self.assertEqual([(p.label, p.pin_blank, p.overdue_rows) for p in board.others],
                         [("项目K", 1, 0)])
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        self.assertIn("<li><b>项目K</b>：归档线内 1 篇小红书爆贴置顶状态空着（机器还没判过）；"
                      "最近查到 12-08 12:00。</li>", html)

    def test_strip_says_archived_unpinned(self):
        board = build(snap([rec("r1", xhs(1), tags=["爆贴"], pin="置顶成功", days=2),
                            rec("r2", xhs(2), tags=["爆贴"], pin="无置顶", days=40),
                            rec("r3", xhs(3), tags=["爆贴"], pin="置顶掉了", days=41)]))
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        self.assertIn("<span><span class=num>1/1</span></span>"
                      "<span class=strat-also>已归档没置顶或掉了 2</span>", html)

    def test_strip_meta_only_for_tables_with_their_own_settings(self):
        plain = snap([rec("r1", xhs(1), days=2)], label="项目A", table_id="tblA")
        custom = snap([rec("r2", xhs(2), days=2)], label="项目B", table_id="tblB")
        custom.refresh_custom = True
        custom.archive_days = 45
        custom.refresh_text = "0–2 天每 8 小时 · 3 天起每 72 小时 · 满 45 天不再自动查"
        html = panel_view.strategy_page(board=build(plain, custom), error="",
                                        fetched_at=NOW.timestamp())
        self.assertEqual(html.count("class='todo-meta strat-meta'"), 1)
        self.assertIn("title='本表参数改过：0–2 天每 8 小时 · 3 天起每 72 小时 · 满 45 天不再自动查'",
                      html)
        self.assertNotIn("归档线 30 天", visible_text(html))

    def test_a_table_that_failed_to_read_still_shows_up(self):
        broken = summary.ProjectSnapshot(label="项目E", app_token="bascE", table_id="tblE",
                                         error="读记录失败：超时")
        board = build(broken)
        self.assertEqual([p.label for p in board.projects], ["项目E"])
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        self.assertIn("读不到这张表，下面的数待核实：读记录失败：超时", html)

    def test_pinned_ratio_turns_red_only_with_unpinned_rows(self):
        bad = build(snap([rec("r1", xhs(1), tags=["爆贴"], pin="置顶成功"),
                          rec("r2", xhs(2), tags=["爆贴"], pin="无置顶")]))
        html = panel_view.strategy_page(board=bad, error="", fetched_at=NOW.timestamp())
        self.assertIn("<span class=bad><span class=num>1/2</span></span>", html)
        good = build(snap([rec("r1", xhs(1), tags=["爆贴"], pin="置顶成功")]))
        html = panel_view.strategy_page(board=good, error="", fetched_at=NOW.timestamp())
        self.assertIn("<span><span class=num>1/1</span></span>", html)


# ---------------------------------------------------------------- 页面上的字

class TestPageText(unittest.TestCase):
    def _page(self, **kw):
        board = build(snap([rec("r1", xhs(1), tags=["爆贴"], pin="无置顶", days=31),
                            rec("r2", xhs(2), tags=["大爆"], pin="置顶掉了",
                                persona="S-1002", comments=120, checked_hours=5)]))
        return panel_view.strategy_page(board=board, error=kw.get("error", ""),
                                        fetched_at=(NOW - timedelta(minutes=1)).timestamp())

    def test_header_line(self):
        html = self._page()
        # 12-14 前界面小改：小标收成一行，原来的两句口径挪到页底。
        eyebrow = re.search(r"<p class=eb>(.*?) <button", html).group(1)
        self.assertEqual(eyebrow, "策略 · 内部，勿外发 · 飞书 13:59 读的")
        self.assertIn(f"<p class=foot-note>{panel_view.STRAT_FOOT}</p>", html)
        self.assertLess(html.index("id=s-hand"), html.index(panel_view.STRAT_FOOT))
        # 三个面板不互相跳，统一从工作台进（owner 12-08 / 12-11）：策略顶栏只回工作台（/），不链监控面板、
        # 运营面板；流量看板、数据大库照旧，带 via=strategy（owner 12-13：点进去顶栏有「回策略面板」）。
        self.assertIn("<a href='/'>工作台</a><a href='/board?via=strategy'>流量看板</a>"
                      "<a href='/data?via=strategy'>数据大库</a>", html)
        self.assertNotIn("href='/monitor'", html)
        self.assertNotIn("href='/ops'", html)
        # 顶栏左边只写在哪个面板（2026-12-13 各页统一），不再写「只看不改」。
        self.assertIn("<div class=top><span class=when>策略面板</span>", html)
        self.assertNotIn("策略面板 · 只看不改", html)

    def test_never_says_realtime(self):
        self.assertNotIn("实时", visible_text(self._page()))
        self.assertNotIn("实时", self._page().split("<style>")[0])

    def test_list_columns_and_cells(self):
        html = self._page()
        self.assertIn("<th>项目</th><th>素人编号</th><th>帖子</th><th>发布第几天</th>"
                      "<th>爆贴/大爆</th><th>评论数（几点查的）</th><th>置顶状态</th><th>下一步</th>",
                      html)
        # 评论数旁边写那一行几点查的（北京时间；今天的只写时分）。
        self.assertIn("<span class=num>120</span><span class=muted>（09:00）</span>", html)
        self.assertIn(f"href='{xhs(2)}'", html)
        self.assertIn("<td class='nowrap c-day'>第 3 天</td>", html)

    def test_small_print(self):
        text = visible_text(self._page())
        self.assertIn("「无置顶」是说机器在评论第一页没见过置顶评论。它分不出是没去置顶、置顶没成功，"
                      "还是第一次检查之前就掉了", text)
        self.assertIn("默认发布 0～2 天的 8 小时内，3～7 天的 24 小时内，8 天到归档的 72 小时内", text)
        # 不报每行单价（12-13 交接前，方案 30「不教策略去花钱」）。
        self.assertNotIn("每行约", text)
        self.assertNotIn("¥", text)
        self.assertNotIn("至少约", text)
        self.assertIn("过了归档线的不会自己更新", text)

    def test_answer_line_under_the_title(self):
        """12-14 前界面小改：页头不再有「要交给执行的：…」那句（策略在这页做不了这件事），
        同样的数只在最下面「交给执行的」折叠条上。"""
        board = build(snap([rec("a", xhs(1), tags=["爆贴"], pin="置顶掉了", days=2),
                            rec("b", xhs(2), tags=["爆贴"], pin="无置顶", days=3),
                            rec("c", xhs(3), tags=["大爆"], pin="无置顶", days=4),
                            rec("d", xhs(4), tags=["爆贴"], pin="无置顶", days=40)]))
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        header = html[:html.index("</header>")]
        self.assertNotIn("要交给执行的", html)
        self.assertNotIn("看名单 ↓", header)
        self.assertIn("交给执行的：爆了没置顶、置顶掉了 <b>3</b> 篇", html)
        empty = build(snap([rec("a", xhs(1), tags=["爆贴"], pin="置顶成功")]))
        text = visible_text(panel_view.strategy_page(board=empty, error="",
                                                     fetched_at=NOW.timestamp()))
        self.assertIn("归档线以内没有爆了没置顶、置顶掉了的小红书帖子。", text)
        self.assertNotIn("看名单", text)

    def test_says_who_acts(self):
        """「交给执行的」开头那句：谁动手、这一页只看不改。12-13 交接前起不再教策略去飞书勾「排队刷新」、
        不报每行单价（方案 30：那是监控面板的事）。
        12-13 夜（S-3 按建议）：补置顶、转交、刷新都归监控投流——策略把要处理的行「复制这几条」发给他。
        12-13 夜复核：怎么复制、发给谁只在各块小标里说一次，开头那句不再重复。"""
        html = self._page()
        lede = re.search(r"<p class=lede>(.*?)</p>", html).group(1)
        self.assertEqual(visible_text(lede), "这一页只看不改。")
        # 「点「复制这几条」发给监控投流」整个「交给执行的」折叠里只说一次（清单①小标），说明里不再重复。
        hand = visible_text(html[html.index("id=s-hand"):])
        self.assertEqual(hand.count("点「复制这几条」发给监控投流"), 1)
        self.assertNotIn("点各块的", hand)
        self.assertNotIn("想马上看某一篇的新状态", visible_text(html))
        self.assertIn("下一步：安排置顶 / 补置顶。要补的行：点「复制这几条」发给监控投流，由他转给执行。",
                      visible_text(html))
        self.assertNotIn("交给执行去补置顶", visible_text(html))
        # 整句不加粗（只留判词和数字加粗）。
        self.assertIn("<p class=sub>下一步：安排置顶 / 补置顶。", html)

    def test_lede_does_not_point_at_rows_that_are_not_there(self):
        """名单两块都空：第一屏那句不指着不存在的行和链接说话。只有已归档的：指到那一块。"""
        empty = build(snap([rec("a", xhs(1), tags=["爆贴"], pin="置顶成功")]))
        lede = re.search(r"<p class=lede>(.*?)</p>", panel_view.strategy_page(
            board=empty, error="", fetched_at=NOW.timestamp())).group(1)
        self.assertEqual(visible_text(lede), "名单空着；这一页只看不改。")
        only_old = build(snap([rec("a", xhs(1), tags=["爆贴"], pin="无置顶", days=40)]))
        lede = re.search(r"<p class=lede>(.*?)</p>", panel_view.strategy_page(
            board=only_old, error="", fetched_at=NOW.timestamp())).group(1)
        # 只有已归档的：不说「名单空着」（下面已归档折叠里有行、有「复制这几条」；12-13 夜复核），
        # 也不再指到飞书去勾「排队刷新」、不报价（12-13 交接前）。
        self.assertEqual(visible_text(lede), "这一页只看不改。")
        # 只有清单④（掉了的帖）有行：也不说「名单空着」。
        only_drop = build(snap([rec("a", xhs(1), tags=["风控中"])]))
        self.assertTrue(only_drop.dropped)
        self.assertFalse(only_drop.live or only_drop.archived or only_drop.comments)
        lede = re.search(r"<p class=lede>(.*?)</p>", panel_view.strategy_page(
            board=only_drop, error="", fetched_at=NOW.timestamp())).group(1)
        self.assertEqual(visible_text(lede), "这一页只看不改。")
        first = re.search(r"<p class=lede>(.*?)</p>", panel_view.strategy_page(
            board=None, error="", fetched_at=0)).group(1)
        self.assertEqual(first, "这一页只看不改、不花钱。")

    def test_phone_layout_turns_tables_into_cards(self):
        """手机上两张表都变卡片，不用横滑就看得到置顶状态和下一步。"""
        style = panel_view._STYLE
        phone = style[style.index(".tablewrap.strat-wrap{overflow-x:visible}"):]
        phone = phone[:phone.index("@media print")]
        for rule in (".strat thead{display:none}", ".strat-strip td.c-hot{display:none}",
                     ".strat-pin td.c-pin{order:70", ".strat-pin td.c-next{order:80}"):
            self.assertIn(rule, phone)
        self.assertIn("@media (max-width:700px){\n  .tablewrap.strat-wrap", style)
        html = self._page()
        for cell in ("c-proj", "c-persona", "c-post", "c-day", "c-level", "c-count", "c-pin",
                     "c-next", "c-recent", "c-hot", "c-pinned", "c-lost", "c-dead", "c-when"):
            self.assertIn(cell, html)

    def test_failed_read_says_so(self):
        html = self._page(error="读注册表失败")
        self.assertIn(panel_view.READ_FAILED, html)
        self.assertIn("<div class=note title='读注册表失败'>", html, "原话只在悬停提示里")

    def test_first_read_not_done_yet(self):
        html = panel_view.strategy_page(board=None, error="", fetched_at=0)
        # 2026-12-13：不再叫人自己刷新，页面隔几秒自己重开（_first_read_empty）。
        self.assertIn(panel_view.FIRST_READ, html)
        self.assertIn("正在读飞书，第一次要几秒，好了自动出来。", html)
        self.assertIn("<script>setTimeout(function(){location.reload()},4000)</script>", html)
        self.assertNotIn("几秒钟后刷新这一页", html)
        self.assertIn("<p class=eb>策略 · 内部，勿外发 · 飞书还没读到</p>", html)

    def test_first_read_failed_does_not_keep_reloading(self):
        # 第一次就没读成（一份数都没有）：不重开（一直闪），也不说「下面还是之前读到的数」。
        html = panel_view.strategy_page(board=None, error="读登记表失败：TimeoutError", fetched_at=0)
        self.assertNotIn("location.reload", html)          # 这一页的脚本里本来就没有重开
        self.assertNotIn(panel_view.FIRST_READ, html)
        self.assertNotIn(panel_view.READ_FAILED, html)
        self.assertIn(panel_view.FIRST_READ_FAILED, html)
        self.assertIn("<div class=empty title='读登记表失败：TimeoutError'>", html)

    def test_no_action_buttons_on_the_page(self):
        """只看不改：除了「复制这几条」、深浅模式和退出，页面上没有别的按钮和表单。"""
        html = self._page()
        forms = re.findall(r"<form [^>]*>", html)
        self.assertEqual(forms, ["<form method=post action=/logout>"])
        buttons = re.findall(r"<button[^>]*>", html)
        self.assertTrue(all("data-copy" in b or "themeBtn" in b or "type=submit" in b
                            for b in buttons), buttons)
        self.assertEqual(sum("type=submit" in b for b in buttons), 1)
        self.assertNotIn("data-queue", html)
        self.assertNotIn("/api/queue", html)
        self.assertNotIn("/api/keep", html)


# ---------------------------------------------------------------- 想马上确认：找监控投流

class TestRefreshAdvice(unittest.TestCase):
    """想马上确认某一篇、已归档的想再看：这一页只说找监控投流（12-13 交接前，方案 30「不教策略去花钱」）。
    以前（Codex P2 以后）这里教去飞书那一行勾「排队刷新」、手机上去监控面板勾、报每行单价和「老帖继续查」每次
    多少钱——刷新要花钱，是监控面板的活，监控投流知道「无置顶」的行在监控面板上没有勾选框、要去飞书勾
    （下面 test_main_panel_has_a_checkbox_only_for_pin_lost_rows 照旧钉着监控面板那一头）。
    这一页照旧只读：不加按钮、不发请求、不放去监控面板的链接。"""

    def _project(self):
        return snap([rec("never", xhs(1), tags=["爆贴"], pin="无置顶", days=3),
                     rec("lost", xhs(2), tags=["爆贴"], pin="置顶掉了", days=3),
                     rec("old", xhs(3), tags=["爆贴"], pin="置顶掉了", days=40, checked_hours=900),
                     rec("oldnever", xhs(4), tags=["爆贴"], pin="无置顶", days=40,
                         checked_hours=900)])

    def _page(self, settings=None):
        board = build(self._project(), settings=settings)
        return panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp(),
                                        settings=settings)

    def test_main_panel_has_a_checkbox_only_for_pin_lost_rows(self):
        """页面上那几句话的依据：监控面板只给「要人管的行」勾选框（已归档的在折叠区里单独勾），
        「无置顶」的两行在监控面板上一个勾选框都没有。"""
        project = self._project()
        board = build(project)
        self.assertEqual({r.record_id for r in (*board.live, *board.archived)},
                         {"never", "lost", "old", "oldnever"})
        cfg = panel.PanelConfig.from_env({"PANEL_PASSWORD": "a-long-enough-password"})
        html = panel_view.overview_page(
            overview=summary.Overview(projects=[project], generated_at=NOW), error="",
            fetched_at=NOW.timestamp(), config=cfg, runs=[])
        rows = re.findall(r"<tr[^>]*data-rec='[^']*'[^>]*>.*?</tr>", html, re.S)
        picks = {re.search(r"data-rec='([^']*)'", tr).group(1) for tr in rows if "todoPick" in tr}
        self.assertEqual(picks, {"lost", "old"})

    def test_says_ask_the_monitor_person_instead_of_teaching_the_queue(self):
        html = self._page()
        text = visible_text(html)
        # 名单（线内两行 + 已归档两行）每一行照旧带着「表里这一行」（给要看原表的人，不再是「去那儿勾」）。
        self.assertEqual(html.count(">表里这一行</a>"), 4)
        # 12-13 夜（S-3 按建议）：统一成「复制这几条发给监控投流」。复核后：按钮复制整张表，刷新、「老帖继续查」
        # 都按条花钱，写明只留下要的那几篇再发；「要更新的数」这个说法不再用。
        self.assertIn("过了归档线的不会自己更新。想马上看某几篇的新数，或者想让过了归档线的接着查：点「复制这几条」，"
                      "只留下那几篇，发给监控投流，请他刷新或加进监控面板「老帖继续查」。两样都按条花钱，别整张发；"
                      "这一页本身不排队、不花钱。", text)
        self.assertNotIn("要更新的数", text)
        self.assertNotIn("想让机器接着查：点「复制这几条」发给监控投流", text)
        # 清单③的按钮只复制要转交的行，刷新那句不点名按钮。
        self.assertIn("补了、改了、负面处理了以后，这一行按自己的间隔再查才会变；急的话只把要看的那几篇发给监控投流，"
                      "请他刷新（按条花钱）。", text)
        # 不教去飞书勾、不教去监控面板勾、不报单价（以前三处「¥0.07」、四处「排队刷新」）。
        for gone in ("排队刷新", "¥", "每行约", "每次每篇", "一直花到", "手机上也能刷", "在飞书里勾"):
            self.assertNotIn(gone, text)
        # 只写人和页面的名字，不带链接：三个面板不互相跳，统一从工作台进（owner 12-08 / 12-11）。
        self.assertNotIn("href='/#s-todo'", html)
        self.assertNotIn("href='/monitor", html)
        self.assertNotIn("href='/#s-keep'", html)
        self.assertNotIn("不算要人管的事", text)

    def test_main_panel_labels_named_on_this_page_exist(self):
        """小字里点名的监控面板上的那一栏（「老帖继续查」）真的在监控面板上；监控投流刷新用的按钮也还在。"""
        project = self._project()
        cfg = panel.PanelConfig.from_env({"PANEL_PASSWORD": "a-long-enough-password"})
        html = panel_view.overview_page(
            overview=summary.Overview(projects=[project], generated_at=NOW), error="",
            fetched_at=NOW.timestamp(), config=cfg, runs=[])
        self.assertIn("「老帖继续查」", visible_text(self._page()))
        for label in ("id=s-keep", "<h2 id=s-keep>老帖继续查", "排队刷新（<span id=pickN>0</span>）"):
            self.assertIn(label, html)

    def test_keep_note_is_the_same_whatever_the_refresh_settings(self):
        # 「老帖继续查」怎么收钱、查多勤不在这一页说了（12-13 交接前）：默认参数自动查不查，这一句都一样、都不带钱。
        quiet = Settings()
        quiet.refresh.tiers = []
        for settings in (None, quiet):
            text = visible_text(self._page(settings))
            self.assertIn("只留下那几篇，发给监控投流，请他刷新或加进监控面板「老帖继续查」。", text)
            for gone in ("放进去也不会查", "一直花到", "最多 20 篇", "¥"):
                self.assertNotIn(gone, text)

    def test_the_queue_column_is_not_named_whatever_it_is_called(self):
        """以前小字点名飞书那一列（跟着设置走）让策略去勾；12-13 交接前起不教了，改了列名也不出现。"""
        settings = Settings()
        settings.fields.queued = "马上刷新"
        text = visible_text(self._page(settings))
        self.assertNotIn("马上刷新", text)
        self.assertNotIn("排队刷新", text)
        self.assertIn("发给监控投流", text)


# ---------------------------------------------------------------- 数据不全时不下「没有」的结论

class TestIncompleteData(unittest.TestCase):
    """有项目读不全、缺「流量状态」或「置顶状态」那一列时，它的行进不了清单①；
    这时页面不能说「没有爆了没置顶的」，要说这不是结论、哪几个项目缺什么。"""

    ALL_CLEAR = "归档线内没有爆了没置顶、置顶掉了的小红书帖子。"
    LIST_CLEAR = "归档线以内没有爆了没置顶、置顶掉了的小红书帖子。"

    def _text(self, board):
        return visible_text(panel_view.strategy_page(board=board, error="",
                                                     fetched_at=NOW.timestamp()))

    def test_a_failed_read_is_not_an_all_clear(self):
        broken = summary.ProjectSnapshot(label="项目E", app_token="bascE", table_id="tblE",
                                         error="读记录失败：超时")
        fine = snap([rec("r1", xhs(1), tags=["爆贴"], pin="置顶成功")],
                    label="项目A", table_id="tblA")
        board = build(fine, broken)
        self.assertEqual(board.live, [])
        self.assertEqual(board.incomplete, [("项目E", "这张表这一趟没读全")])
        text = self._text(board)
        self.assertNotIn(self.ALL_CLEAR, text)
        self.assertNotIn(self.LIST_CLEAR, text)
        self.assertIn("但这不是结论：1 个项目这一趟没读全。", text)
        self.assertIn("归档线以内暂时没查到爆了没置顶、置顶掉了的小红书帖子，但这不是结论："
                      "1 个项目的数不全：项目E（这张表这一趟没读全）。", text)

    def test_missing_tag_column_is_not_an_all_clear_and_not_quiet(self):
        """缺「流量状态」的项目即使近 30 天没发帖、什么都没挂着，也不进「什么都没有」那一行。"""
        project = snap([rec("r1", xhs(1), days=60, pin="无置顶")], label="项目B", table_id="tblB")
        project.report_tags_available = False
        board = build(project)
        self.assertEqual(board.quiet, [])
        self.assertEqual([p.label for p in board.others], ["项目B"])
        self.assertEqual(board.incomplete,
                         [("项目B", "表里没有「流量状态」那一列，爆没爆待核实")])
        text = self._text(board)
        self.assertNotIn(self.ALL_CLEAR, text)
        self.assertIn("1 个项目的数不全：项目B（表里没有「流量状态」那一列，爆没爆待核实）", text)
        self.assertIn("项目B：表里缺流量状态那一列，爆没爆待核实；", text)
        self.assertNotIn("什么都没有", text)

    def test_missing_pin_column_is_not_an_all_clear(self):
        project = snap([rec("r1", xhs(1), tags=["爆贴"], days=2)], label="项目C", table_id="tblC")
        project.report_pin_available = False
        board = build(project)
        self.assertEqual(board.live, [])
        self.assertEqual(board.incomplete,
                         [("项目C", "表里没有「置顶状态」那一列，置顶待核实")])
        text = self._text(board)
        self.assertNotIn(self.ALL_CLEAR, text)
        self.assertIn("但这不是结论：1 个项目的数不全：项目C（表里没有「置顶状态」那一列，置顶待核实）",
                      text)

    def test_a_list_with_rows_says_it_may_be_incomplete(self):
        listed = snap([rec("r1", xhs(1), tags=["爆贴"], pin="无置顶", days=2)],
                      label="项目A", table_id="tblA")
        broken = summary.ProjectSnapshot(label="项目E", app_token="bascE", table_id="tblE",
                                         error="读记录失败：超时")
        board = build(listed, broken)
        self.assertEqual(len(board.live), 1)
        text = self._text(board)
        self.assertNotIn("要交给执行的", text)
        self.assertIn("名单可能不全，1 个项目的数不全：项目E（这张表这一趟没读全）。", text)

    def test_complete_data_still_gives_the_plain_all_clear(self):
        board = build(snap([rec("r1", xhs(1), tags=["爆贴"], pin="置顶成功")]))
        self.assertEqual(board.incomplete, [])
        text = self._text(board)
        # 页头那句「归档线内没有…」随「要交给执行的」一起拿掉了（12-14 前界面小改），折叠里那句照旧。
        self.assertNotIn(self.ALL_CLEAR, text)
        self.assertIn(self.LIST_CLEAR, text)
        self.assertNotIn("但这不是结论", text)
        self.assertNotIn("名单可能不全", text)

    def test_labels_and_reasons_are_escaped(self):
        broken = summary.ProjectSnapshot(label="<b>x</b>", app_token="bascE", table_id="tblE",
                                         error="e")
        html = panel_view.strategy_page(board=build(broken), error="", fetched_at=NOW.timestamp())
        self.assertNotIn("<b>x</b>（", html)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;（这张表这一趟没读全）", html)

    def test_json_lists_incomplete_projects(self):
        broken = summary.ProjectSnapshot(label="项目E", app_token="bascE", table_id="tblE",
                                         error="读记录失败：超时")
        payload = json.loads(json.dumps(strategy.board_json(build(broken))))
        self.assertEqual(payload["incomplete"], [{"project": "项目E", "why": "这张表这一趟没读全"}])


# ---------------------------------------------------------------- 帖子链接：只认本平台

FOREIGN = "https://example.com/form?id=1"


class TestPostLink(unittest.TestCase):
    """「打开」和「复制这几条」用的链接只认这一行自己平台的域名（links.post_link），
    格子里排在前面的别家链接不拿；没有就按笔记 ID 拼，再没有写「—」。"""

    def _page(self, board):
        return panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())

    def test_foreign_url_before_the_post_is_skipped(self):
        cell = f"活动表单 {FOREIGN} 帖子在这 {xhs(7)}"
        board = build(snap([rec("r1", cell, tags=["爆贴"], pin="无置顶", persona="S-1")]))
        self.assertEqual(board.live[0].post_url, xhs(7))
        self.assertEqual(strategy.copy_text(board.live), f"S-1 {xhs(7)}")
        html = self._page(board)
        self.assertIn(f"<a class='act see-post' href='{xhs(7)}'", html)
        self.assertNotIn("example.com", html)
        self.assertEqual(strategy.board_json(board)["live"][0]["post_url"], xhs(7))

    def test_lookalike_hosts_are_not_the_platform(self):
        """子串、userinfo 骗不过去：只认 hostname 是白名单域名本身或它的子域。"""
        cell = (f"https://www.xiaohongshu.com.evil.example/explore/{8:024x} "
                f"https://www.xiaohongshu.com@evil.example/x https://xhslink.com/a/AbC")
        board = build(snap([rec("r1", cell, tags=["爆贴"], pin="无置顶")]))
        self.assertEqual(board.live[0].post_url, "https://xhslink.com/a/AbC")
        self.assertNotIn("evil.example", self._page(board))

    def test_rebuilt_from_the_note_id_when_the_cell_has_no_platform_url(self):
        note = f"{9:024x}"
        board = build(snap([
            rec("r1", note, tags=["爆贴"], pin="无置顶", days=1),
            rec("r2", f"xiaohongshu.com/explore/{note}", tags=["爆贴"], pin="无置顶", days=2),
        ]))
        self.assertEqual([r.post_url for r in board.live],
                         ["https://www.xiaohongshu.com/explore/" + note] * 2)

    def test_no_platform_url_and_no_id_shows_no_link(self):
        board = build(snap([rec("r1", "xhslink.com/a/AbC", tags=["爆贴"], pin="无置顶",
                                persona="S-1")]))
        self.assertEqual(board.live[0].post_url, "")
        self.assertEqual(strategy.copy_text(board.live), "S-1 （没有链接）")
        html = self._page(board)
        self.assertIn("<td class=c-post><span class=muted>—</span></td>", html)
        self.assertNotIn(">打开</a>", html)

    def test_post_link_follows_the_row_platform(self):
        both = f"{xhs(1)} {dy(2)}"
        self.assertEqual(links.post_link(both, "douyin", None), dy(2))
        self.assertEqual(links.post_link(both, "xhs", None), xhs(1))
        self.assertEqual(links.post_link(FOREIGN, None, None), "")
        self.assertEqual(links.post_link(FOREIGN, "xhs", "not-a-note-id"), "")


# ---------------------------------------------------------------- ReportRow 留下的字

class TestReportRowKeeps(unittest.TestCase):
    """ProjectSnapshot.report_rows 那条注释说的：评论正文和命中词只有负面行才留，昵称、IP、
    赞数在解析时就丢掉；另留素人编号和帖子链接。"""

    def test_only_negative_rows_keep_comment_text_without_author_marks(self):
        digest = ("1. [命中「词A」 · 3赞 · 某地] 路人甲: 用了不太行\n"
                  "2. [命中「词B」] 路人乙: 第二条")
        project = snap([
            rec("r1", xhs(1), persona="S-1", **{F.negative_status: "有负面",
                                                F.negative_digest: digest}),
            rec("r2", xhs(2), persona="S-2", **{F.negative_status: "无负面",
                                                F.negative_digest: digest}),
        ])
        rows = {r.record_id: r for r in project.report_rows}
        self.assertEqual(rows["r1"].negative_comments, [("用了不太行", "词A"), ("第二条", "词B")])
        kept = repr(rows["r1"].negative_comments)
        for gone in ("路人甲", "路人乙", "3赞", "某地"):
            self.assertNotIn(gone, kept)
        self.assertEqual(rows["r2"].negative_comments, [])
        self.assertEqual((rows["r1"].persona, rows["r1"].post_url), ("S-1", xhs(1)))
        self.assertEqual((rows["r2"].persona, rows["r2"].post_url), ("S-2", xhs(2)))


# ---------------------------------------------------------------- 复制这几条

class TestCopyText(unittest.TestCase):
    def test_only_persona_and_link(self):
        board = build(snap([
            rec("r1", xhs(1), tags=["爆贴"], pin="置顶掉了", persona="S-1001", days=2),
            rec("r2", xhs(2), tags=["爆贴"], pin="无置顶", persona="", days=1),
        ]))
        self.assertEqual(strategy.copy_text(board.live),
                         f"S-1001 {xhs(1)}\n（没填素人编号） {xhs(2)}")
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        area = re.search(r"<textarea id=copyLive[^>]*>(.*?)</textarea>", html, re.S).group(1)
        self.assertEqual(area, f"S-1001 {xhs(1)}\n（没填素人编号） {xhs(2)}")
        self.assertIn("data-copy=copyLive", html)

    def test_non_http_link_is_not_copied(self):
        row = strategy.PinRow(
            project="项目A", table_id="tblA", record_id="r", record_url="", persona="S-1",
            post_url="javascript:alert(1)", level="爆贴", pin_status="无置顶",
            next_step="安排置顶", comment_count=None, checked_ms=None, publish_ms=None,
            publish_inferred=False, archived=False, kept=False)
        self.assertEqual(strategy.copy_text([row]), "S-1 （没有链接）")

    def test_newline_in_persona_cannot_make_a_line_of_its_own(self):
        """素人编号里夹着换行和一条假链接：还是一条一行，不会多冒出一行「编号 链接」。"""
        board = build(snap([
            rec("r1", xhs(1), tags=["爆贴"], pin="置顶掉了", persona="S-1\nhttps://evil.example/x",
                days=2),
            rec("r2", xhs(2), tags=["爆贴"], pin="无置顶", persona="S-2\r\n\t S-2b", days=1),
        ]))
        text = strategy.copy_text(board.live)
        self.assertEqual(text.split("\n"), [f"S-1 https://evil.example/x {xhs(1)}",
                                            f"S-2 S-2b {xhs(2)}"])
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        area = re.search(r"<textarea id=copyLive[^>]*>(.*?)</textarea>", html, re.S).group(1)
        self.assertEqual(area.split("\n"), text.split("\n"))

    def test_persona_cannot_start_a_formula(self):
        cases = {
            '=HYPERLINK("https://evil.example","x")': 'HYPERLINK("https://evil.example","x")',
            "+S-2": "S-2", "-S-3": "S-3", "@S-4": "S-4", " \t=- @S-5": "S-5",
            "S-1001": "S-1001", "==": "", "": "",
        }
        for persona, expected in cases.items():
            self.assertEqual(strategy.copy_persona(persona), expected, persona)
        row = strategy.PinRow(
            project="项目A", table_id="tblA", record_id="r", record_url="",
            persona="=1+1", post_url=xhs(1), level="爆贴", pin_status="无置顶",
            next_step="安排置顶", comment_count=None, checked_ms=None, publish_ms=None,
            publish_inferred=False, archived=False, kept=False)
        self.assertEqual(strategy.copy_text([row]), f"1+1 {xhs(1)}")
        row.persona = "=+-@"
        self.assertEqual(strategy.copy_text([row]), f"（没填素人编号） {xhs(1)}")

    def test_script_does_not_talk_to_the_server(self):
        script = panel_view._STRATEGY_SCRIPT
        for word in ("fetch(", "XMLHttpRequest", "sendBeacon", "WebSocket", "EventSource"):
            self.assertNotIn(word, script)
        self.assertEqual(_raw_newline_in_js_string(script), [])
        self.assertIn("navigator.clipboard.writeText", script)


# ---------------------------------------------------------------- 转义

class TestEscaping(unittest.TestCase):
    def test_feishu_values_are_escaped(self):
        evil = "<script>alert(1)</script>"
        board = build(snap([
            rec("r1", xhs(1), tags=["爆贴"], pin="无置顶", persona=evil),
            rec("r2", xhs(2), tags=["爆贴"], pin="置顶掉了", persona="S-2", days=40),
        ], label="项目<img src=x onerror=alert(1)>"))
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        body = html.split("<script>")[0]
        self.assertNotIn("<script>alert", html)
        self.assertNotIn("<img src=x", body)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body)
        self.assertIn("项目&lt;img src=x onerror=alert(1)&gt;", body)

    def test_links_are_http_only_and_quoted(self):
        def row(url, record_url):
            return strategy.PinRow(
                project="项目A", table_id="tblA", record_id="r", record_url=record_url,
                persona="S-1", post_url=url, level="爆贴", pin_status="无置顶",
                next_step="安排置顶", comment_count=1, checked_ms=NOW_MS, publish_ms=NOW_MS,
                publish_inferred=False, archived=False, kept=False)
        board = strategy.Board(as_of_ms=NOW_MS, live=[
            row("javascript:alert(1)", "javascript:alert(2)"),
            row("https://www.xiaohongshu.com/explore/x?a='onmouseover='alert(3)", ""),
        ])
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        self.assertNotIn("href='javascript:", html)
        self.assertNotIn("onmouseover='", html)
        self.assertIn("a=&#x27;onmouseover=&#x27;alert(3)", html)

    def test_error_text_is_escaped(self):
        board = build(summary.ProjectSnapshot(label="项目A", app_token="b", table_id="t",
                                              error="<b>坏</b>"))
        html = panel_view.strategy_page(board=board, error="<i>x</i>",
                                        fetched_at=NOW.timestamp())
        self.assertNotIn("<b>坏</b>", html)
        self.assertNotIn("<i>x</i>", html)


# ---------------------------------------------------------------- JSON

class TestJson(unittest.TestCase):
    def test_board_json_shape(self):
        board = build(snap([rec("r1", xhs(1), tags=["爆贴"], pin="无置顶", days=3,
                                persona="S-1001", comments=7),
                            rec("r2", xhs(2), tags=["爆贴"], pin="无置顶", days=31)]))
        payload = json.loads(json.dumps(strategy.board_json(board)))
        self.assertEqual(set(payload), {"as_of_ms", "projects", "others", "quiet", "live",
                                        "archived", "incomplete", "close_ms", "close_settling",
                                        "new_post_hours", "writer_column", "new_posts",
                                        "comments", "comment_archived", "comment_gaps",
                                        "dropped", "dropped_archived", "drop_gaps",
                                        "drop_preview"})
        self.assertEqual(payload["incomplete"], [])
        self.assertEqual(payload["as_of_ms"], NOW_MS)
        live = payload["live"][0]
        self.assertEqual((live["record_id"], live["persona"], live["post_url"], live["age_days"],
                          live["next_step"], live["comment_count"], live["archived"]),
                         ("r1", "S-1001", xhs(1), 3, "安排置顶", 7, False))
        self.assertEqual([r["record_id"] for r in payload["archived"]], ["r2"])
        line = payload["projects"][0]
        self.assertEqual((line["hot"], line["pinned"], line["unpinned"],
                          line["unpinned_archived"], line["overdue_grace_hours"]),
                         (1, 0, 1, 1, 12))
        self.assertEqual(line["overdue_list"], [])

    def test_overdue_rows_are_in_the_json(self):
        board = build(snap([rec("r1", xhs(1), days=1, checked_hours=30, persona="S-1003")]))
        line = json.loads(json.dumps(strategy.board_json(board)))["projects"][0]
        self.assertEqual(line["overdue_rows"], 1)
        self.assertEqual([(r["record_id"], r["persona"], r["checked_ms"])
                          for r in line["overdue_list"]],
                         [("r1", "S-1003", NOW_MS - 30 * 3_600_000)])
        self.assertTrue(line["overdue_list"][0]["record_url"].endswith("&record=r1"))

    def test_inferred_publish_is_marked(self):
        """链接 ID 3 天前：最晚可能是此刻才发（第 0 天），最早是 3 天前（第 3 天）。"""
        board = build(snap([rec("r1", id_link(3), tags=["爆贴"], pin="无置顶", published=False)]))
        self.assertTrue(board.live[0].publish_inferred)
        self.assertEqual(board.live[0].age_span(NOW_MS), (0, 3))
        self.assertEqual(board.live[0].age_days(NOW_MS), 0)
        html = panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp())
        self.assertIn("约第 0～3 天", html)
        live = strategy.board_json(board)["live"][0]
        self.assertEqual((live["age_days"], live["age_days_max"]), (0, 3))


# ---------------------------------------------------------------- 不写飞书、不多读

class TestReadOnlyModule(unittest.TestCase):
    def test_strategy_module_never_reaches_feishu_or_providers(self):
        imported = _imported_modules(strategy)
        for name in ("feishu", "providers", "runner", "transport", "panel"):
            self.assertNotIn(name, imported)
        for name in _called_names(strategy):
            self.assertFalse(name.startswith(("feishu.", "providers.", "runner.", "transport.")),
                             name)


class SpyTable:
    """照 feishu.Bitable 的样子 autospec 出来的客户端：多调一个方法都记得住。"""

    def __new__(cls, records, *, table_id="tblA", app_token="bascA"):
        meta = healthy_meta()
        meta[PERSONA] = {"type": 1, "ui_type": "", "options": None}
        table = mock.create_autospec(feishu.Bitable, instance=True)
        table.app_token, table.table_id, table.route = app_token, table_id, "base"
        table.fields_meta.return_value = meta

        def search(field_names, *, filter_spec=None, **_kwargs):
            out = []
            for record in records:
                cells = dict(record["fields"])
                if cells.get(F.monitoring) is False:
                    del cells[F.monitoring]       # 飞书对没勾的复选框不返回这一格
                else:
                    cells.setdefault(F.monitoring, True)
                out.append({**record, "fields": {k: v for k, v in cells.items()
                                                 if k in set(field_names)}})
            return out

        table.search.side_effect = search
        return table


READS = {"fields_meta", "search"}


class TestRoutes(unittest.TestCase):
    """真起一个面板服务：两个路由都要登录；看页面、拉 JSON 都不写飞书、不多读一趟。"""

    @classmethod
    def setUpClass(cls):
        quiet = mock.patch.object(panel.PanelHandler, "log_message",
                                  lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)
        cls.table = SpyTable([
            rec("r1", xhs(1), tags=["爆贴"], pin="无置顶", persona="S-1001"),
            rec("r2", xhs(2), tags=["大爆"], pin="置顶掉了", persona="S-1002", days=40),
            rec("r3", dy(3), tags=["爆贴"]),
        ])
        # 页面按「此刻」算第几天、过没过归档线：把面板的时钟钉在 NOW，测试不随真实日期过期。
        frozen = mock.patch.object(panel, "datetime", FrozenDatetime)
        frozen.start()
        cls.addClassCleanup(frozen.stop)
        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0,
                                       cache_seconds=999)
        cls.cache = panel.Cache(
            lambda: panel.collect([("项目A", cls.table)], Settings(), {}, now=NOW), ttl=999)
        cls.cache.refresh()
        cls.queueing = mock.create_autospec(panel.Queueing, instance=True)
        cls.keeping = mock.create_autospec(panel.Keeping, instance=True)
        cls.keeping.enabled = False
        cls.server = panel.build_server(cls.config, cls.cache, settings=Settings(),
                                        queueing=cls.queueing, keeping=cls.keeping,
                                        host="localhost")
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.cache.stop()

    def _call(self, path, *, data=None, headers=None):
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(_NoRedirect)
        request = urllib.request.Request(f"http://localhost:{self.port}{path}", data=data,
                                         headers=headers or {})
        try:
            resp = opener.open(request, timeout=5)
            return resp.status, resp.read().decode("utf-8", "replace"), resp.headers
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace"), exc.headers

    def _login(self, extra=b""):
        status, _body, headers = self._call(
            "/login", data=b"password=" + GOOD_PASSWORD.encode() + extra)
        cookie = headers.get("Set-Cookie") or ""
        token = cookie.split("=", 1)[1].split(";")[0] if "=" in cookie else ""
        return status, headers.get("Location"), {"Cookie": f"{panel.COOKIE_NAME}={token}"}

    def test_page_needs_login(self):
        status, body, _ = self._call("/strategy")
        self.assertEqual(status, 200)
        self.assertIn("<form method=post action=/login><input type=hidden name=next "
                      "value='/strategy'>", body)
        self.assertNotIn("爆了没置顶", body)
        self.assertNotIn("S-1001", body)

    def test_api_needs_login(self):
        status, body, _ = self._call("/api/strategy")
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body), {"error": "未登录"})
        self.assertNotIn("S-1001", body)

    def test_a_forged_cookie_is_not_a_login(self):
        headers = {"Cookie": f"{panel.COOKIE_NAME}=999999999.forged"}
        self.assertEqual(self._call("/api/strategy", headers=headers)[0], 401)
        self.assertNotIn("S-1001", self._call("/strategy", headers=headers)[1])

    def test_login_comes_back_to_the_strategy_page(self):
        status, location, _ = self._login(b"&next=%2Fstrategy")
        self.assertEqual((status, location), (303, "/strategy"))

    def test_login_never_redirects_off_site(self):
        for target in (b"https%3A%2F%2Fexample.com", b"%2F%2Fexample.com", b"%2Fapi%2Fqueue",
                       b"%2Fstrategy%0d%0aX-Evil%3A1"):
            status, location, _ = self._login(b"&next=" + target)
            self.assertEqual((status, location), (303, "/"), target)

    def test_wrong_password_keeps_the_target(self):
        status, body, _ = self._call("/login", data=b"password=nope&next=%2Fstrategy")
        self.assertEqual(status, 401)
        self.assertIn("name=next value='/strategy'", body)

    def test_authed_page_and_json(self):
        _status, _location, auth = self._login()
        status, body, headers = self._call("/strategy", headers=auth)
        self.assertEqual(status, 200)
        self.assertIn("内部，勿外发", body)
        self.assertIn("S-1001", body)
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        status, body, _ = self._call("/api/strategy", headers=auth)
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["error"], "")
        self.assertEqual([r["record_id"] for r in payload["live"]], ["r1"])
        self.assertEqual([r["record_id"] for r in payload["archived"]], ["r2"])
        self.assertEqual(payload["projects"][0]["douyin_hot"], 1)

    def test_page_carries_no_csrf_token_and_logout_still_works(self):
        """这一页不嵌 CSRF 令牌（没有要它的请求）；「退出」是普通表单，照样能退。"""
        _status, _location, auth = self._login()
        status, body, _ = self._call("/strategy", headers=auth)
        self.assertEqual(status, 200)
        self.assertIn('<body data-csrf="">', body)
        token = auth["Cookie"].split("=", 1)[1]
        self.assertNotIn(panel.csrf_token(self.config, token), body)
        main = self._call("/monitor", headers=auth)[1]
        self.assertIn(f'<body data-csrf="{panel.csrf_token(self.config, token)}">', main)
        status, _body, headers = self._call("/logout", data=b"", headers=auth)
        self.assertEqual((status, headers.get("Location")), (303, "/"))
        self.assertIn(f"{panel.COOKIE_NAME}=;", headers.get("Set-Cookie") or "")
        self.assertIn("Max-Age=0", headers.get("Set-Cookie") or "")

    def test_main_page_does_not_link_to_strategy(self):
        """三个面板不互相跳（owner 12-08 / 12-11）：监控面板（/monitor）不挂策略面板，策略从工作台进、同一个口令。"""
        _status, _location, auth = self._login()
        status, body, _ = self._call("/monitor", headers=auth)
        self.assertEqual(status, 200)
        self.assertNotIn("href='/strategy'", body)
        self.assertIn("<a href='/board'>", body)

    def test_no_feishu_write_and_no_extra_read(self):
        """看页面、拉 JSON：飞书客户端上只有开头那一趟 fields_meta + search，别的一个不调；
        排队、老帖继续查那两条会写表的路也一下没碰。"""
        before = list(self.table.method_calls)
        self.assertEqual({c[0] for c in before}, READS)
        _status, _location, auth = self._login()
        for path in ("/strategy", "/api/strategy", "/strategy", "/api/strategy"):
            self.assertEqual(self._call(path, headers=auth)[0], 200, path)
        self.assertEqual(self.table.method_calls, before, "策略面板不该另读或写飞书")
        writes = [name for name in dir(feishu.Bitable)
                  if not name.startswith("_") and callable(getattr(feishu.Bitable, name))
                  and name not in READS | {"token", "batch_get", "fields_meta_raw",
                                           "field_names", "list_field_options"}]
        self.assertIn("batch_update", writes)
        for name in writes:
            getattr(self.table, name).assert_not_called()
        self.assertEqual(self.queueing.method_calls, [])
        self.assertEqual(self.keeping.method_calls, [])



# ---------------------------------------------------------------- 第一句里的「执行期结束了」

class TestDecideWithEndedPeriods(unittest.TestCase):
    """_strat_decide(board, settings, ended)：ended 空着时和加它以前一字不差；有的话句首先说它。"""

    LEAD = ("今天要你定的：DEMO_phase2 执行期 12-09 结束了 → 定下一期拿什么接搜索 "
            "<a href='#s-period'>看这一期 ↓</a>")
    ENDED = [("DEMO_phase2", datetime(2026, 12, 9).date())]

    def boards(self):
        surge = build(snap([rec("a", xhs(1), days=1, comments=5, **{F.surge_time: NOW_MS - 3_600_000}),
                            rec("b", xhs(2), days=1, comments=35)]))
        caveat = build(snap([rec("a", xhs(1), days=1, comments=None)]))
        quiet = build(snap([rec("a", xhs(1), days=1, comments=5)]))
        return surge, caveat, quiet

    def test_empty_is_byte_identical(self):
        surge, caveat, quiet = self.boards()
        settings = Settings()
        expected = [
            "<p class=strat-decide>今天要你定的：近 72 小时的新帖里 <b class=num>1</b> 篇在冒头、"
            "另 <b class=num>1</b> 篇离线不到 20 条，投流 / 加评论 / 不动 <a href='#s-new'>看是哪几篇 ↓</a></p>",
            "<p class=strat-decide>今天要你定的：近 72 小时的新帖里暂时没查到在冒头或离线不到 20 条的，"
            "<span class=bad>但这不是结论：1 篇新帖还没有评论数。</span></p>",
            "<p class=strat-decide>今天要你定的：没有。近 72 小时 1 篇新帖，没有在冒头或离线不到 20 条的。</p>",
        ]
        for board, text in zip((surge, caveat, quiet), expected):
            with self.subTest(text=text[:40]):
                self.assertEqual(panel_view._strat_decide(board, settings), text)
                self.assertEqual(panel_view._strat_decide(board, settings, ()), text)
                self.assertEqual(panel_view._strat_decide(board, settings, []), text)

    def test_nothing_else_to_decide(self):
        _surge, _caveat, quiet = self.boards()
        self.assertEqual(panel_view._strat_decide(quiet, Settings(), self.ENDED),
                         f"<p class=strat-decide>{self.LEAD}。近 72 小时 1 篇新帖，"
                         "没有在冒头或离线不到 20 条的。</p>")

    def test_with_new_posts_to_decide(self):
        surge, caveat, _quiet = self.boards()
        self.assertEqual(panel_view._strat_decide(surge, Settings(), self.ENDED),
                         f"<p class=strat-decide>{self.LEAD}；近 72 小时的新帖里 <b class=num>1</b> 篇在冒头、"
                         "另 <b class=num>1</b> 篇离线不到 20 条，投流 / 加评论 / 不动 "
                         "<a href='#s-new'>看是哪几篇 ↓</a></p>")
        self.assertTrue(panel_view._strat_decide(caveat, Settings(), self.ENDED).startswith(
            f"<p class=strat-decide>{self.LEAD}；近 72 小时的新帖里暂时没查到"))

    def test_several_projects_and_escaping(self):
        _surge, _caveat, quiet = self.boards()
        ended = [("DEMO_phase2", datetime(2026, 12, 9).date()), ("<b>ZETA</b>", datetime(2026, 11, 30).date())]
        text = panel_view._strat_decide(quiet, Settings(), ended)
        self.assertIn("DEMO_phase2 执行期 12-09 结束了、&lt;b&gt;ZETA&lt;/b&gt; 执行期 11-30 结束了 → "
                      "定下一期拿什么接搜索", text)
        self.assertNotIn("<b>ZETA", text)

    def test_the_page_passes_it_through(self):
        _surge, _caveat, quiet = self.boards()
        html = panel_view.strategy_page(board=quiet, error="", fetched_at=NOW.timestamp(), ended=self.ENDED)
        self.assertIn(f"<p class=strat-decide>{self.LEAD}。", html)
        plain = panel_view.strategy_page(board=quiet, error="", fetched_at=NOW.timestamp())
        self.assertNotIn("s-period", plain)


# ---------------------------------------------------------------- 「这一期做出来没有」接进路由

class TestRoutesWithTheSearchIndexFeed(TestRoutes):
    """同一套路由，面板接了「搜索指数」那个 Feed（后台读，spawn 换成只记下、不跑）：开页面、拉 JSON
    只拿 Feed 内存里那一份，一趟飞书都不碰（Feed 取飞书客户端的那两个口子一下都没调），只排了一趟后台读。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.jobs = []
        cls.touched = []

        def nope(name):
            def getter():
                cls.touched.append(name)
                raise AssertionError("页面这一刻不读飞书")
            return getter

        cls.server.deps.manual = manual_numbers.Feed(nope("store"), nope("workspace"),
                                                     spawn=cls.jobs.append, log=lambda *_: None)

    def test_the_block_and_this_period_never_wait_for_feishu(self):
        _status, _location, auth = self._login()
        status, body, _ = self._call("/strategy", headers=auth)
        self.assertEqual(status, 200)
        self.assertIn("<h2 id=s-period>这一期做出来没有</h2>", body)
        self.assertIn("搜索指数在读，几秒后刷新。", body)
        # 12-14 前界面小改：「搜索指数在读」从小标挪到标题和第一句下面，小标只留一行。
        self.assertIn("<p class=eb>搜索指数在读</p>", body)
        self.assertIn("读的 <button type=button class=sm data-copy=copySummary>复制小结</button></p>", body)
        status, body, _ = self._call("/api/strategy?vs=tblA:2026-10-01:2026-10-30", headers=auth)
        self.assertEqual(status, 200)
        this = json.loads(body)["this_period"]
        self.assertEqual((this["table"], this["projects"], this["rules"]), ("loading", [], "1"))
        self.assertEqual(self.touched, [])
        self.assertGreaterEqual(len(self.jobs), 1, "到点了就在后台排一趟读")

    def test_no_feed_is_null_and_says_not_on(self):
        _status, _location, auth = self._login()
        feed, self.server.deps.manual = self.server.deps.manual, None
        self.addCleanup(setattr, self.server.deps, "manual", feed)
        payload = json.loads(self._call("/api/strategy", headers=auth)[1])
        self.assertIsNone(payload["this_period"])
        body = self._call("/strategy", headers=auth)[1]
        self.assertIn("没开：面板还没接上飞书里的登记表，截图发 owner。", body)
        self.assertNotIn("找技术", body)
        self.assertNotIn("搜索指数填到", body)

    def test_a_crash_is_one_line_with_the_class_name(self):
        _status, _location, auth = self._login()
        with mock.patch.object(panel.period_check, "build", side_effect=KeyError("secret 3,420")):
            body = self._call("/strategy", headers=auth)[1]
            payload = json.loads(self._call("/api/strategy", headers=auth)[1])
        self.assertIn("<h2 id=s-period>这一期做出来没有</h2><p class=strat-flag title='KeyError'>"
                      "这一块这次没算出来，别的块不受影响；刷新一次还这样就截图发 owner。</p>", body)
        self.assertNotIn("3,420", body)
        self.assertIn("S-1001", body, "别的块照常")
        self.assertEqual((payload["this_period"]["table"], payload["this_period"]["read_error"]),
                         ("failed", "KeyError"))
        self.assertEqual([r["record_id"] for r in payload["live"]], ["r1"])


if __name__ == "__main__":
    unittest.main()
