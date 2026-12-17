"""上线前已有数据也能显示工作台；不把缺失历史和全部待办伪装成负面统计。"""

import copy
import unittest
from datetime import datetime, timedelta, timezone

from xhsearch import runner, summary
from xhsearch.config import Settings


TZ = timezone(timedelta(hours=8))
NOW = datetime(2026, 10, 28, 14, 40, tzinfo=TZ)
START = datetime(2026, 10, 27, 16, tzinfo=TZ)
END = datetime(2026, 10, 28, 16, tzinfo=TZ)


def ms(value):
    return int(value.timestamp() * 1000)


def record(rid, *, post=None, status=runner.STATUS_OK, negative=False, count=99,
           digest=None, checked=None, reasons=None, link=True, published=None):
    f = Settings().fields
    cells = {
        f.link: ("https://www.xiaohongshu.com/explore/" + (post or f"65a1b2c3d4e5f6071829{int(rid):04x}")) if link else "",
        f.publish_time: ms(published or NOW - timedelta(hours=12)),
        f.last_updated: ms(checked or NOW - timedelta(hours=1)),
        f.refresh_status: status,
        f.comment_count: count,
        f.monitoring: True,
    }
    if negative:
        cells[f.negative_status] = Settings().negative_status.found
    if digest is not None:
        cells[f.negative_digest] = digest
    if reasons:
        cells[f.traffic_status] = reasons
    return {"record_id": str(rid), "fields": cells}


def digest(count):
    return "\n".join(f"{i}. [命中「费用」] 私人昵称: 示例预警内容" for i in range(1, count + 1))


def project(records, **kwargs):
    return summary.build_snapshot(label="TUGE", app_token="base", table_id="tbl",
                                  records=records, settings=Settings(), now=NOW, **kwargs)


def report(snap, resolved=None):
    return summary.snapshot_report(summary.Overview(projects=[snap]), resolved or {},
                                   Settings(), ms(START), ms(END), ms(NOW))[0]


class TestExistingSnapshot(unittest.TestCase):
    def test_existing_successful_rows_populate_before_any_journal_exists(self):
        snap = project([record(1, negative=True, digest=digest(2)), record(2),
                        record(3, reasons=["风控中"]),
                        record(4, status=runner.STATUS_FAILED, negative=True, digest=digest(1))])
        actual = report(snap)
        self.assertTrue(actual["available"])
        self.assertEqual(actual["source"], "current_table")
        self.assertEqual(actual["window_checked_posts"], 3)
        self.assertEqual(actual["negative_posts"], 2)
        self.assertEqual(actual["negative_comments"], 3)
        self.assertEqual(actual["post_states"], {"pending": 2, "processing": 0, "resolved": 0})
        self.assertEqual(actual["window_negative_posts"], 1)
        self.assertEqual(actual["window_negative_comments"], 2)

    def test_other_todo_reasons_never_become_negative_work(self):
        records = [record(i, reasons=["风控中"]) for i in range(1, 49)]
        records[0] = record(1, negative=True, digest=digest(1))
        actual = report(project(records))
        self.assertEqual(actual["window_checked_posts"], 48)
        self.assertEqual(actual["negative_posts"], 1)
        self.assertEqual(actual["post_states"]["pending"], 1)

    def test_negative_count_is_not_total_post_comment_count(self):
        actual = report(project([record(1, negative=True, count=500, digest=None)]))
        self.assertEqual(actual["negative_posts"], 1)
        self.assertIsNone(actual["negative_comments"])
        self.assertIsNone(actual["comment_states"]["pending"])
        self.assertTrue(actual["negative_comments_lower_bound"])

    def test_missing_some_digests_reports_known_lower_bound(self):
        actual = report(project([record(1, negative=True, digest=digest(2)),
                                 record(2, negative=True)]))
        self.assertEqual(actual["negative_comments"], 2)
        self.assertTrue(actual["negative_comments_lower_bound"])

    def test_report_uses_complete_records_before_todo_truncation(self):
        snap = project([record(i, negative=True, digest=digest(1)) for i in range(1, 6)],
                       max_todos=1)
        self.assertEqual(len(snap.todos), 1)
        self.assertEqual(len(snap.report_rows), 5)
        self.assertEqual(report(snap)["negative_posts"], 5)

    def test_duplicates_share_post_identity_without_double_counting_comments(self):
        post = "65a1b2c3d4e5f60718293a4b"
        actual = report(project([record(1, post=post, negative=True, digest=digest(2)),
                                 record(2, post=post, negative=True, digest=digest(3))]))
        self.assertEqual(actual["window_checked_posts"], 1)
        self.assertEqual(actual["negative_posts"], 1)
        self.assertEqual(actual["negative_comments"], 3)
        self.assertTrue(actual["negative_comments_lower_bound"])

    def test_resolution_progress_matches_current_todo_and_does_not_mutate_input(self):
        snap = project([record(1, negative=True, digest=digest(1)),
                        record(2, negative=True, digest=digest(2)),
                        record(3, negative=True, digest=digest(3))])
        checked = ms(NOW - timedelta(hours=1))
        resolved = {"tbl/1": {"state": "processing", "reasons": ["有负面"], "seen": checked, "at": checked},
                    "tbl/2": {"reasons": ["有负面"], "seen": checked, "at": checked}}
        original = copy.deepcopy(resolved)
        actual = report(snap, resolved)
        self.assertEqual(actual["post_states"], {"pending": 1, "processing": 1, "resolved": 1})
        self.assertEqual(actual["comment_states"], {"pending": 3, "processing": 1, "resolved": 2})
        self.assertEqual(resolved, original)
        self.assertTrue(all(t.work_state == "pending" for t in snap.todos))

    def test_fresh_negative_reopens_resolved_and_new_reason_reopens_processing(self):
        snap = project([record(1, negative=True), record(2, negative=True, reasons=["风控中"])])
        old = ms(NOW - timedelta(hours=2))
        actual = report(snap, {"tbl/1": {"reasons": ["有负面"], "seen": old, "at": old},
                               "tbl/2": {"state": "processing", "reasons": ["有负面"], "at": old}})
        self.assertEqual(actual["post_states"]["pending"], 2)

    def test_todo_list_and_report_agree_on_processing(self):
        # 待办列表（apply_resolutions）和日报（snapshot_report）判「处理中」走同一个
        # summary.is_processing：同一组记录喂给两边，每行落到的状态一致。
        snap = project([record(i, negative=True, digest=digest(1)) for i in range(1, 5)]
                       + [record(5, negative=True, digest=digest(1), reasons=["风控中"])])
        checked = ms(NOW - timedelta(hours=1))
        resolved = {"tbl/1": {"state": "processing", "reasons": ["有负面"], "at": checked},
                    "tbl/2": {"reasons": ["有负面"], "seen": checked, "at": checked},
                    "tbl/4": {"state": "processing", "reasons": ["有负面"], "at": checked,
                              "post_key": "xhs:another"},
                    "tbl/5": {"state": "processing", "reasons": ["有负面"], "at": checked}}
        shown = summary.apply_resolutions(summary.Overview(projects=[snap]), resolved, Settings())
        rows = {t.record_id: t.work_state
                for t in (*shown.projects[0].todos, *shown.projects[0].adhoc_todos, *shown.resolved)}
        self.assertEqual(rows, {"1": "processing", "2": "resolved", "3": "pending",
                                "4": "pending", "5": "pending"})
        counts = {state: list(rows.values()).count(state)
                  for state in ("pending", "processing", "resolved")}
        self.assertEqual(report(snap, resolved)["post_states"], counts)

    def test_window_boundaries_and_stale_rows_are_not_historical_daily_counts(self):
        # 发布时间放在窗口之前：最近检查早于发布那天 0 点的行是在原行重发、新帖还没查过（rows._old_post_state），
        # 巡查状态按 Row 读成空，不算成功巡查（summary._refresh_status）。这里测的是窗口边界，不是重发。
        published = START - timedelta(hours=12)
        snap = project([record(1, checked=START, negative=True, published=published),
                        record(2, checked=START - timedelta(milliseconds=1), negative=True,
                               published=published),
                        record(3, checked=END, negative=True, published=published)])
        actual = report(snap)
        self.assertEqual(actual["window_checked_posts"], 1)
        self.assertEqual(actual["negative_posts"], 3)
        self.assertEqual(actual["window_negative_posts"], 1)
        self.assertFalse(actual["historical"])

    def test_failed_project_or_missing_full_collection_is_unknown_not_zero(self):
        for snap in (summary.ProjectSnapshot("甲", "base", "tbl", error="读取失败"),
                     summary.ProjectSnapshot("甲", "base", "tbl")):
            actual = report(snap)
            self.assertFalse(actual["available"])
            self.assertIsNone(actual["negative_posts"])
            self.assertIsNone(actual["window_checked_posts"])
        self.assertEqual(report(project([]))["negative_posts"], 0)

    def test_missing_columns_leave_only_unsupported_quantities_unknown(self):
        snap = project([record(1, negative=True, digest=digest(1))])
        snap.report_checked_available = False
        actual = report(snap)
        self.assertIsNone(actual["window_checked_posts"])
        self.assertIsNone(actual["window_negative_posts"])
        self.assertEqual(actual["negative_posts"], 1)
        snap.report_checked_available = True
        snap.report_negative_available = False
        actual = report(snap)
        self.assertEqual(actual["window_checked_posts"], 1)
        self.assertIsNone(actual["negative_posts"])
        self.assertIsNone(actual["post_states"]["pending"])

    def test_unmonitored_rows_only_include_recent_temporary_checks(self):
        rows = summary.build_report_rows(
            [record(1, negative=True), record(2, checked=NOW - timedelta(hours=25), negative=True),
             record(3)], Settings(), now=NOW, adhoc=True)
        self.assertEqual({r.record_id for r in rows}, {"1", "3"})
        self.assertTrue(all(r.adhoc for r in rows))

    def test_private_comment_contents_are_not_retained_or_exposed(self):
        """日报这一路不留昵称、不出评论原文。待办详情是另一回事：那里原样显示
        「负面评论快照」（见 test_summary 的同名规则，2026-11-12）。"""
        snap = project([record(1, negative=True, digest=digest(2))], show_digest=False)
        self.assertIn(Settings().fields.negative_digest, summary.panel_fields(Settings()))
        self.assertIn("私人昵称", snap.todos[0].negative_digest)
        self.assertNotIn("私人昵称", repr(snap.report_rows))
        self.assertNotIn("示例预警内容", repr(report(snap)))

    def test_missing_links_do_not_collapse_unrelated_business_rows(self):
        actual = report(project([record(1, link=False, negative=True), record(2, link=False, negative=True)]))
        self.assertEqual(actual["negative_posts"], 2)


class TestDigestCounts(unittest.TestCase):
    def test_silent_max_comments_cap_is_a_lower_bound(self):
        self.assertEqual(summary.negative_digest_count(digest(8), Settings()), (8, True))
        self.assertEqual(summary.negative_digest_count(digest(2), Settings()), (2, False))

    def test_explicit_remaining_count_restores_snapshot_count(self):
        self.assertEqual(summary.negative_digest_count(digest(2) + "\n…（还有 4 条未显示）", Settings()), (6, False))
        self.assertEqual(summary.negative_digest_count("…（还有 3 条未显示）", Settings()), (3, False))

    def test_unrecognizable_or_missing_digest_is_unknown(self):
        for value in ("", "（未命中）", "2. [命中「费用」] 破损编号", "手工修改的文本"):
            self.assertEqual(summary.negative_digest_count(value, Settings()), (None, True))



class TestNegativeSnapshotForTheReport(unittest.TestCase):
    """日报 AI 归纳「仍有负面的帖子」要用的东西：标题、负面评论正文、最近一次检查时间。"""

    def test_snapshot_comments_keep_only_text_and_keyword(self):
        text = ("1. [命中「太贵」 · 最新 · 3赞 · 广东] 私人昵称: 这个价格太贵了\n"
                "2. [命中「售后」 · 置顶] 小号: 售后: 一直不回\n"
                "…（还有 2 条未显示）")
        self.assertEqual(summary.negative_digest_comments(text, Settings()),
                         [("这个价格太贵了", "太贵"), ("售后: 一直不回", "售后")])
        for not_comments in ("", "（未命中）", "手工写的备注"):
            self.assertEqual(summary.negative_digest_comments(not_comments, Settings()), [])

    def test_nicknames_are_stripped_even_after_the_setting_was_turned_off(self):
        """开关管的是以后怎么写；关开关之前写下的快照还带着昵称，归档帖会一直留着。
        宁可把正文里恰好有的短前缀也剥掉，不把昵称交出去。"""
        settings = Settings()
        settings.digest.show_author_name = False
        self.assertEqual(summary.negative_digest_comments("1. [命中「贵」] 私人昵称: 太贵", settings),
                         [("太贵", "贵")])

    def test_report_rows_carry_title_and_comments_only_for_negative_rows(self):
        f = Settings().fields
        negative = record(1, negative=True, digest=digest(1))
        negative["fields"]["文案"] = "露营装备清单"
        snap = project([negative, record(2, digest=digest(1))], label_column="文案")
        rows = {row.record_id: row for row in snap.report_rows}
        self.assertEqual(rows["1"].label, "露营装备清单")
        self.assertEqual(rows["1"].negative_comments, [("示例预警内容", "费用")])
        self.assertEqual(rows["2"].negative_comments, [], "没负面的行不带评论")
        self.assertNotIn("私人昵称", str(rows["1"].negative_comments))
        self.assertIn(f.negative_digest, negative["fields"])

    def test_report_says_when_the_still_negative_posts_were_last_checked(self):
        older, newer = NOW - timedelta(days=4), NOW - timedelta(days=1)
        snap = project([record(1, negative=True, digest=digest(1), checked=older),
                        record(2, negative=True, digest=digest(1), checked=newer),
                        record(3, checked=NOW - timedelta(days=9))])
        actual = report(snap)
        self.assertEqual(actual["negative_posts"], 2)
        self.assertEqual(actual["negative_checked_from_ms"], ms(older))
        self.assertEqual(actual["negative_checked_to_ms"], ms(newer),
                         "没负面的行不算进这批帖子的检查时间")

    def test_one_unknown_check_time_suppresses_the_range(self):
        """有一篇的检查时间读不出来，就不能拿其余几篇的范围说「这 N 篇都在……」。"""
        known = record(1, negative=True, digest=digest(1), checked=NOW - timedelta(days=2))
        unknown = record(2, negative=True, digest=digest(1))
        del unknown["fields"][Settings().fields.last_updated]
        actual = report(project([known, unknown]))
        self.assertEqual(actual["negative_posts"], 2)
        self.assertIsNone(actual["negative_checked_from_ms"])
        self.assertIsNone(actual["negative_checked_to_ms"])

if __name__ == "__main__":
    unittest.main()
