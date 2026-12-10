"""在原行重发以后、新帖第一次检查之前，读侧的「巡查状态」按 Row 认过的值读（TV D-207，小修第三步）。

第二步（tests/test_repost_reset.py）让 rows._old_post_state 把旧帖的失效记录读成空（Row.old_post_strikes），
可 summary 有四处直接读表里那一格：面板的巡查状态计数、待办原因（连带「转交执行」）、ReportRow.refresh_status
（失效标签配成空串时日报、结算、策略页按它数失效）、临时检查的待办。这一步让这四处都过 summary._refresh_status。

全是编的数据：项目 DEMO_phase3，表 tblP3，素人编号 S-1001 这种，人工标签「已复盘」，诊断是一句合成的话。
期望值都写死（毫秒时间戳旁边注了是几点）。

钉的几件事：
* 旧帖判了已失效（连续失败 2 次、挂着失效标签）、在原行重发、新帖还没查过：监控面板待办、临时检查待办、
  「转交执行」都不再按已失效列它；巡查状态计数不数它；ReportRow.refresh_status 是空串，日报 / 结算的失效数和
  策略页「掉了的帖」（失效标签配成空串、按巡查状态数的那种）都不算它；
* 新帖自己的击（最近检查在这篇发出来之后、连续失败次数 ≥ 1）：巡查状态照读表里那一格，正常、刷新失败、
  已失效都原样，新帖自己判的已失效照样转交执行；
* 没重发的已失效行照旧：计数、待办、转交执行、日报失效数都算它；
* 别处直接拼的 Row（没过 row_from_record）照旧读表里那一格。
"""

import unittest

from xhsearch import handoff, summary
from xhsearch.config import Settings
from xhsearch.rows import STATUS_FAILED, STATUS_GONE, STATUS_OK, Row

from tests.test_strategy import F, NOW, build, xhs

PERSONA = summary.PERSONA_COLUMN
DEAD = Settings().tags.link_dead            # 失效标签（默认配置里那个名字）

# 策略面板的「此刻」是北京 12-08 14:00（tests.test_strategy.NOW）。
TODAY = 1796659200000           # 北京 12-08 00:00：重发那篇的发布时间（这一篇最早可能存在的时刻）
OLD_SEEN = 1796652000000        # 北京 12-07 22:00：旧帖最后一次量评论数、最后一次检查（重发前）
NEW_SEEN = 1796695200000        # 北京 12-08 10:00：新帖发出来以后
EARLIER = 1796400000000         # 北京 12-05 00:00：没重发的那一行的发布时间
EARLIER_SEEN = 1796522400000    # 北京 12-06 10:00：没重发的那一行最后一次量到评论数


def record(record_id: str, n: int, *, status: str, failures: int, tags, published: int,
           observed: int, checked: int, persona: str = "S-1001") -> dict:
    return {"record_id": record_id, "fields": {
        F.link: xhs(n), PERSONA: persona, F.publish_time: published, F.comment_count: 150,
        F.count_observed_at: observed, F.last_updated: checked,
        F.refresh_status: status, F.consecutive_failures: failures,
        F.traffic_status: list(tags), F.failure_reason: "合成的诊断：内容取不到"}}


def reposted_gone(tags=(DEAD, "已复盘")) -> dict:
    """旧帖判了已失效（连续失败 2 次、挂着失效标签），在原行换了链接和发布时间，新帖还没查过。"""
    return record("old", 1, status=STATUS_GONE, failures=2, tags=tags, published=TODAY,
                  observed=OLD_SEEN, checked=OLD_SEEN)


def own_strikes(status: str, failures: int, tags=("已复盘",)) -> dict:
    """重发后查过：最近检查在这篇发出来之后、连续失败次数 ≥ 1，评论数还是旧帖的（查不到的轮次不推进观测时间）。"""
    return record("own", 2, status=status, failures=failures, tags=tags, published=TODAY,
                  observed=OLD_SEEN, checked=NEW_SEEN, persona="S-1002")


def plain_gone(tags=(DEAD,)) -> dict:
    """没重发的已失效行：评论数是这篇发出来以后量的。"""
    return record("plain", 3, status=STATUS_GONE, failures=2, tags=tags, published=EARLIER,
                  observed=EARLIER_SEEN, checked=NEW_SEEN, persona="S-1003")


def by_status() -> Settings:
    """失效标签配成空串：日报、结算、策略页改按「巡查状态=已失效」数失效。"""
    settings = Settings()
    settings.tags.link_dead = ""
    return settings


def project(records, settings=None) -> summary.ProjectSnapshot:
    return summary.build_snapshot(label="DEMO_phase3", app_token="bascP3", table_id="tblP3",
                                  records=records, settings=settings or Settings(), now=NOW)


def adhoc(records, settings=None) -> list:
    return summary.adhoc_todos(label="DEMO_phase3", app_token="bascP3", table_id="tblP3",
                               records=records, settings=settings or Settings(), now=NOW)


def gone_todos(todos, settings=None) -> list:
    """待办里原因带「已失效」的行，和其中能「转交执行」（按失效）的行。"""
    settings = settings or Settings()
    return ([t.record_id for t in todos if STATUS_GONE in t.reasons],
            [t.record_id for t in todos if "gone" in handoff.exec_kinds(t, settings)])


def report(snapshot: summary.ProjectSnapshot) -> dict:
    return {r.record_id: r for r in snapshot.report_rows}


class TestOldPostGoneBeforeTheFirstCheck(unittest.TestCase):
    def test_the_fixture_is_read_as_the_old_posts_strikes(self):
        row = summary.runner.row_from_record(reposted_gone(), Settings(), now=NOW)
        self.assertEqual((row.old_post_measured, row.old_post_strikes, row.refresh_status),
                         (True, True, ""))

    def test_it_is_not_listed_as_gone_or_handed_to_execution(self):
        for settings in (Settings(), by_status()):
            with self.subTest(link_dead=settings.tags.link_dead):
                tags = (DEAD, "已复盘") if settings.tags.link_dead else ("已复盘",)
                records = [reposted_gone(tags=tags)]
                self.assertEqual(gone_todos(project(records, settings).todos, settings), ([], []))
                self.assertEqual(gone_todos(adhoc(records, settings), settings), ([], []))

    def test_the_status_counts_do_not_count_it(self):
        self.assertEqual(project([reposted_gone()]).refresh_status_counts, {})

    def test_the_report_row_has_no_status_and_the_daily_counts_skip_it(self):
        for settings in (Settings(), by_status()):
            with self.subTest(link_dead=settings.tags.link_dead):
                snapshot = project([reposted_gone()], settings)
                row = report(snapshot)["old"]
                self.assertEqual((row.refresh_status, row.successfully_checked), ("", False))
                self.assertNotIn(STATUS_GONE, row.reasons)
                self.assertEqual(summary.report_flags(snapshot, settings)["counts"]["link_dead"], 0)
                self.assertEqual(build(snapshot, settings=settings).dropped, [])

    def test_the_adhoc_report_rows_agree(self):
        (row,) = summary.build_report_rows([reposted_gone()], Settings(), now=NOW, adhoc=True)
        self.assertEqual(row.refresh_status, "")
        self.assertNotIn(STATUS_GONE, row.reasons)


class TestTheNewPostsOwnStrikes(unittest.TestCase):
    CASES = ((STATUS_OK, 1, ()), (STATUS_FAILED, 1, (STATUS_FAILED,)),
             (STATUS_GONE, 2, (STATUS_GONE,)))

    def test_the_status_is_read_from_the_cell(self):
        for status, failures, reasons in self.CASES:
            with self.subTest(status=status):
                tags = (DEAD, "已复盘") if status == STATUS_GONE else ("已复盘",)
                cells = own_strikes(status, failures, tags=tags)
                row = summary.runner.row_from_record(cells, Settings(), now=NOW)
                self.assertEqual((row.old_post_measured, row.old_post_strikes), (True, False))
                snapshot = project([cells])
                self.assertEqual(snapshot.refresh_status_counts, {status: 1})
                self.assertEqual(report(snapshot)["own"].refresh_status, status)
                todo_reasons = [r for t in snapshot.todos for r in t.reasons]
                self.assertEqual([r for r in todo_reasons if r in (STATUS_FAILED, STATUS_GONE)],
                                 list(reasons))

    def test_its_own_gone_still_goes_to_execution_and_counts(self):
        """新帖自己两击判了已失效：照样转交执行、算进日报失效数（两种失效口径都算）。"""
        for settings in (Settings(), by_status()):
            with self.subTest(link_dead=settings.tags.link_dead):
                tags = (DEAD, "已复盘") if settings.tags.link_dead else ("已复盘",)
                snapshot = project([own_strikes(STATUS_GONE, 2, tags=tags)], settings)
                self.assertEqual(gone_todos(snapshot.todos, settings), (["own"], ["own"]))
                self.assertEqual(summary.report_flags(snapshot, settings)["counts"]["link_dead"], 1)


    def test_its_first_check_failing_to_refresh_is_read_from_the_cell(self):
        """重发后第一次查就刷新失败：表里写了「刷新失败」、连续失败次数 0（旧帖的计数被写回清了），评论数还没量到。
        Row 仍认成旧帖的失效记录，可最近检查在这篇发出来之后，那一格是新帖这一轮写的，照读。"""
        cells = record("first", 4, status=STATUS_FAILED, failures=0, tags=("已复盘",), published=TODAY,
                       observed=OLD_SEEN, checked=NEW_SEEN, persona="S-1004")
        row = summary.runner.row_from_record(cells, Settings(), now=NOW)
        self.assertEqual((row.old_post_measured, row.old_post_strikes), (True, True))
        snapshot = project([cells])
        self.assertEqual(snapshot.refresh_status_counts, {STATUS_FAILED: 1})
        self.assertEqual(report(snapshot)["first"].refresh_status, STATUS_FAILED)
        self.assertIn(STATUS_FAILED, [r for t in snapshot.todos for r in t.reasons])


class TestRowsThatWereNotReposted(unittest.TestCase):
    def test_a_dead_row_counts_and_is_handed_over_as_before(self):
        for settings in (Settings(), by_status()):
            with self.subTest(link_dead=settings.tags.link_dead):
                records = [plain_gone(tags=(DEAD,) if settings.tags.link_dead else ())]
                row = summary.runner.row_from_record(records[0], settings, now=NOW)
                self.assertEqual((row.old_post_measured, row.old_post_strikes), (False, False))
                snapshot = project(records, settings)
                self.assertEqual(snapshot.refresh_status_counts, {STATUS_GONE: 1})
                self.assertEqual(report(snapshot)["plain"].refresh_status, STATUS_GONE)
                self.assertEqual(gone_todos(snapshot.todos, settings), (["plain"], ["plain"]))
                self.assertEqual(gone_todos(adhoc(records, settings), settings), (["plain"], ["plain"]))
                self.assertEqual(summary.report_flags(snapshot, settings)["counts"]["link_dead"], 1)
                self.assertEqual([r.record_id for r in build(snapshot, settings=settings).dropped],
                                 ["plain"])

    def test_next_to_a_reposted_row_only_the_plain_one_counts(self):
        snapshot = project([reposted_gone(), plain_gone()])
        self.assertEqual(snapshot.refresh_status_counts, {STATUS_GONE: 1})
        self.assertEqual(gone_todos(snapshot.todos), (["plain"], ["plain"]))

    def test_a_row_built_by_hand_reads_the_cell(self):
        """没过 row_from_record 的 Row（测试、工具里直接拼的）：old_post_strikes 是 False，照读表里那一格。"""
        cells = {F.refresh_status: STATUS_GONE}
        self.assertEqual(summary._refresh_status(Row(record_id="r", link_cell=xhs(1)), cells, Settings()),
                         STATUS_GONE)


if __name__ == "__main__":
    unittest.main()
