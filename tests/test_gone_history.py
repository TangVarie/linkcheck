"""tools/gone_history.py：按「连续失败次数」和「最近检查时间」倒推判失效的时刻。

倒推必须和 rows.Row.gone_backoff_hours 是同一个节奏，否则一条 12-01 判死、复查过
几次的行会被算到别的日子上，而这个脚本就是拿来回答「以前有没有」的。
"""

import unittest
from datetime import datetime, timedelta, timezone

from tools import gone_history
from xhsearch.config import Settings
from xhsearch.rows import STATUS_FAILED, STATUS_GONE, STATUS_OK, STATUS_SUSPECT, Row

SH = timezone(timedelta(hours=8))
LAST = datetime(2026, 12, 8, 10, 0, tzinfo=SH)
LAST_MS = int(LAST.timestamp() * 1000)


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


class TestConviction(unittest.TestCase):
    def test_heuristic_conviction_is_the_second_strike(self):
        self.assertEqual(gone_history.conviction_ms(LAST_MS, 2, 72, False), LAST_MS)

    def test_heuristic_rechecks_walk_back_72_then_144(self):
        # 第 2 次判死 → +72h 第 3 次 → +144h 第 4 次（就是现在）。
        self.assertEqual(gone_history.conviction_ms(LAST_MS, 4, 72, False),
                         _ms(LAST - timedelta(hours=216)))

    def test_definitive_conviction_is_the_first_strike(self):
        self.assertEqual(gone_history.conviction_ms(LAST_MS, 1, 72, True), LAST_MS)
        # 1 → +72 → 2 → +72 → 3：权威码判死之后头两次间隔都是最慢那一档。
        self.assertEqual(gone_history.conviction_ms(LAST_MS, 3, 72, True),
                         _ms(LAST - timedelta(hours=144)))

    def test_walk_back_matches_the_live_backoff(self):
        """逐次用线上的 gone_backoff_hours 往回走，和倒推公式对得上。"""
        settings = Settings()
        slowest = settings.refresh.slowest_interval_hours()
        for definitive, first in ((False, 2), (True, 1)):
            for strikes in range(first, 8):
                elapsed = 0.0
                for s in range(first, strikes):
                    row = Row(record_id="r", link_cell="", refresh_status=STATUS_GONE,
                              consecutive_failures=s)
                    elapsed += row.gone_backoff_hours(settings)
                self.assertEqual(
                    gone_history.conviction_ms(LAST_MS, strikes, slowest, definitive),
                    LAST_MS - int(elapsed * 3_600_000),
                    (definitive, strikes))

    def test_table_specific_slowest_tier(self):
        self.assertEqual(gone_history.conviction_ms(LAST_MS, 3, 48, False),
                         _ms(LAST - timedelta(hours=48)))


class TestClassify(unittest.TestCase):
    def test_error_code_from_operator_text(self):
        text = ("评论接口返回了空壳（无作者、无排序策略、无评论），疑似笔记已不存在"
                "（错误码 empty_shell，request_id=09dc766f-9d70）")
        self.assertEqual(gone_history.error_code(text), "empty_shell")
        self.assertEqual(gone_history.error_code("没有码"), "")

    def test_kinds(self):
        def kind(status, strikes, diag=""):
            item = gone_history.classify("T", "r", status, strikes, LAST_MS, diag, "xhs", 72)
            return item.kind if item else None
        self.assertEqual(kind(STATUS_GONE, 2), "已失效")
        self.assertEqual(kind(STATUS_SUSPECT, 1), "疑似受限")
        self.assertEqual(kind(STATUS_FAILED, 1), "熔断记过一次")
        self.assertIsNone(kind(STATUS_FAILED, 0))     # 网络失败不动计数，不算
        self.assertIsNone(kind(STATUS_OK, 0))

    def test_no_check_time_is_skipped(self):
        self.assertIsNone(gone_history.classify("T", "r", STATUS_GONE, 2, None, "", "xhs", 72))

    def test_definitive_code_moves_the_estimate(self):
        heuristic = gone_history.classify("T", "r", STATUS_GONE, 3, LAST_MS,
                                          "（错误码 empty_shell）", "xhs", 72)
        definitive = gone_history.classify("T", "r", STATUS_GONE, 3, LAST_MS,
                                           "（错误码 filtered）", "douyin", 72)
        confirmed = gone_history.classify("T", "r", STATUS_GONE, 3, LAST_MS,
                                          "（错误码 shell_no_note）", "xhs", 72)
        self.assertEqual(heuristic.at_ms, _ms(LAST - timedelta(hours=72)))
        self.assertEqual(definitive.at_ms, _ms(LAST - timedelta(hours=144)))
        self.assertEqual(confirmed.at_ms, definitive.at_ms)

    def test_a_recheck_after_a_one_shot_conviction_is_ambiguous(self):
        """12-08 起空壳可能第一次就判了（shell_no_note），72 小时后复查不再确认、
        诊断被覆盖成 empty_shell：判定时刻在第 1 次和第 2 次之间分不清。"""
        later = _ms(LAST + timedelta(hours=72))
        f = gone_history.classify("T", "r", STATUS_GONE, 2, later,
                                  "（错误码 empty_shell）", "xhs", 72)
        self.assertEqual(f.at_ms, later)
        self.assertEqual(f.earliest_ms, LAST_MS)

    def test_rows_from_before_the_one_shot_flow_are_not_ambiguous(self):
        before = _ms(LAST - timedelta(days=10))
        f = gone_history.classify("T", "r", STATUS_GONE, 2, before,
                                  "（错误码 empty_shell）", "xhs", 72)
        self.assertIsNone(f.earliest_ms)
        confirmed = gone_history.classify("T", "r", STATUS_GONE, 1, LAST_MS,
                                          "（错误码 shell_no_note）", "xhs", 72)
        self.assertIsNone(confirmed.earliest_ms)

    def test_every_one_shot_code_the_runner_writes_is_known(self):
        from xhsearch import providers
        self.assertIn(providers.SHELL_NO_NOTE, gone_history.DEFINITIVE_CODES)


class TestReport(unittest.TestCase):
    def test_sections_and_cutoff(self):
        old = gone_history.classify("ANSHEN", "rec1", STATUS_GONE, 4, LAST_MS,
                                    "（错误码 empty_shell）", "xhs", 72)   # 估计 11-29
        new = gone_history.classify("ANSHEN", "rec2", STATUS_GONE, 2, LAST_MS,
                                    "（错误码 empty_shell）", "xhs", 72)   # 12-08
        pending = gone_history.classify("HATHERINE", "rec3", STATUS_SUSPECT, 1, LAST_MS,
                                        "（错误码 empty_shell）", "xhs", 72)
        text = gone_history.report([old, new, pending])
        self.assertIn("11-29  共   1 行：ANSHEN 1", text)
        self.assertIn("12-08  共   1 行：ANSHEN 1", text)
        self.assertIn("xhs     empty_shell                 2 行", text)
        self.assertIn("12-08 疑似受限：HATHERINE 1", text)
        detail = text.split("四、", 1)[1]
        self.assertIn("rec1", detail)
        self.assertNotIn("rec2", detail)

    def test_an_ambiguous_row_counts_for_the_earlier_cutoff(self):
        later = _ms(LAST + timedelta(hours=72))       # 12-11 10:00，可能 12-08 就判了
        f = gone_history.classify("HATHERINE", "rec9", STATUS_GONE, 2, later,
                                  "（错误码 empty_shell）", "xhs", 72)
        text = gone_history.report([f], cutoff="12-10")
        self.assertIn("12-11  共   1 行：HATHERINE 1", text)
        self.assertIn("其中 1 行可能早一档判的", text)
        detail = text.split("四、", 1)[1]
        self.assertIn("估计 12-08 10:00～12-11 10:00  HATHERINE  rec9", detail)

    def test_empty(self):
        text = gone_history.report([])
        self.assertEqual(text.count("（没有）"), 3)


class _ReadOnlyTable:
    """只有两个读方法的假表：脚本碰任何写方法都会 AttributeError。"""

    def __init__(self, records):
        self._records = records
        self.searched = []

    def field_names(self):
        return {"反馈链接", "巡查状态", "连续失败次数", "最近检查时间", "诊断信息", "是否巡查"}

    def search(self, field_names):
        self.searched.append(list(field_names))
        return self._records


class TestMainReadsOnly(unittest.TestCase):
    def test_end_to_end_with_a_fake_table(self):
        import contextlib
        import io
        from unittest import mock

        import cli

        def record(rid, status, strikes, diag):
            return {"record_id": rid, "fields": {
                "反馈链接": "https://www.xiaohongshu.com/explore/" + "a" * 23 + "b",
                "巡查状态": status, "连续失败次数": strikes,
                "最近检查时间": LAST_MS, "诊断信息": diag}}

        table = _ReadOnlyTable([
            record("rec_old", STATUS_GONE, 4, "（错误码 empty_shell）"),
            record("rec_new", STATUS_SUSPECT, 1, "（错误码 empty_shell）"),
            record("rec_ok", STATUS_OK, 0, ""),
        ])
        with mock.patch.object(cli, "load_env_or_exit"), \
                mock.patch.object(cli, "build_settings", return_value=Settings()), \
                mock.patch.object(cli, "_tables", return_value=[("ANSHEN", table)]), \
                mock.patch.object(cli, "settings_for_table", side_effect=lambda s, t: s), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(gone_history.main([]), 0)
        text = out.getvalue()
        self.assertEqual(len(table.searched), 1)
        self.assertIn("读完 ANSHEN：3 行，其中失效 / 嫌疑 2 行", text)
        self.assertIn("11-29  共   1 行：ANSHEN 1", text)
        self.assertIn("12-08 疑似受限：ANSHEN 1", text)


if __name__ == "__main__":
    unittest.main()
