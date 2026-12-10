"""在原行重发以后，旧帖留下的「起量时间」「评估基线」不算新帖的（TV D-207，小修 R1）。

团队重发帖子是在飞书原行换链接、换发布时间，不新开一行；owner 定的是「换了时间就当新的一篇」。
带时间戳的机器格子早于这篇帖子最早可能存在的时刻（Row.post_start_ms），就是重发前旧帖留下的：
runner.row_from_record 读成空着（rows.drop_old_post_stamps），表里不动。

全是编的数据：项目叫 DEMO_phase2，表 tblP2，素人编号 S-1001 这种，方向「流量-话题甲」；
作品 ID 是按时刻拼的十六进制。期望值都写死（毫秒时间戳旁边注了是几点），不从被测函数算。

钉的几件事：
* post_start_ms：发布时间那天的零点（按设置里的显示时区，不写死 +8）、链接 ID 时刻减 1 小时，两样取较晚；
  都没有 → None；发布时间在未来的不用；
* row_from_record：起量时间早于它 → 读成空着、原值记在 old_post_surge_ms；同一天的、在 1 小时余量里的留着；
  评估基线时间早于它 → 两格一起空着；只有一格的照旧；上次评论数、档位、置顶状态这一步不动；
* 巡查：重发行这一轮判起量 → 写新的起量时间（= 最近检查时间），诊断补一句原来那格是旧帖的；
  正常的行再起量不覆盖；旧基线不会让新帖直接判无水花，这一轮重记基线；
* 读侧：清单②、块①「近 3 天有没有冒头的帖？」、页首「今天要你定的」、数据大库导出都不再把重发行算「起量」。
"""

import re
import unittest
from datetime import datetime, timedelta, timezone

from xhsearch import board as board_mod
from xhsearch import panel_view, rising, runner, strategy
from xhsearch.config import Display, Settings
from xhsearch.rows import Row, drop_old_post_stamps

from tests.test_runner import NOW as RUN_NOW
from tests.test_runner import RunnerTest, comment_page, note_id, sse
from tests.test_strategy import F, NOW, build, snap, xhs
from tests.test_strategy_new_posts import full

UTC = timezone.utc
BEIJING = timezone(timedelta(hours=8))


def ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def id_link(created: datetime, n: int = 1) -> str:
    """作品 ID 里编着 created 那一刻的小红书链接（前 8 位十六进制就是秒数，见 links.id_timestamp）。"""
    return "https://www.xiaohongshu.com/explore/" + f"{int(created.timestamp()):08x}" + f"{n:016x}"


# 链接 ID 编的创建时刻：2026-12-05 10:00 UTC（北京 18:00）。
ID_AT = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
# 北京 12-07 02:00 发的：那一天的零点是北京 12-07 00:00 = 12-06 16:00 UTC。
PUBLISHED = datetime(2026, 12, 7, 2, 0, tzinfo=BEIJING)
# 运营只填日期时「发布时间」那一格的样子：北京 12-07 0 点。
PUBLISH_DAY = datetime(2026, 12, 7, tzinfo=BEIJING)
# 旧帖起量的时刻：北京 12-05 15:30（比 12-07 那篇早两天）。
OLD_SURGE = datetime(2026, 12, 5, 15, 30, tzinfo=BEIJING)
# 新帖当天下午起量：北京 12-07 15:30。
SAME_DAY_SURGE = datetime(2026, 12, 7, 15, 30, tzinfo=BEIJING)
# 都没有能用的时刻的链接：xhs(1) 前 8 位是 0，解不出 ID 时间；短链也解不出。
NO_ID_LINKS = (xhs(1), "https://xhslink.com/o/ExAmPlE1")


def read(cells: dict, *, link: str = xhs(1), settings: Settings = None, now: datetime = NOW) -> Row:
    record = {"record_id": "rec1", "fields": {F.link: link, **cells}}
    return runner.row_from_record(record, settings or Settings(), now=now)


# ---------------------------------------------------------------- 这一篇最早可能存在的时刻

class TestPostStart(unittest.TestCase):
    def test_a_publish_time_counts_from_midnight_of_that_day_in_beijing_by_default(self):
        row = Row(record_id="r", link_cell=xhs(1), publish_time_ms=ms(PUBLISHED))
        self.assertEqual(row.post_start_ms(Settings(), NOW), 1796572800000)   # 12-06 16:00 UTC

    def test_the_day_follows_the_display_offset_in_settings_not_a_hardcoded_plus_8(self):
        row = Row(record_id="r", link_cell=xhs(1), publish_time_ms=ms(PUBLISHED))
        utc = Settings()
        utc.display = Display(utc_offset_hours=0)
        self.assertEqual(row.post_start_ms(utc, NOW), 1796515200000)        # 12-06 00:00 UTC
        west = Settings()
        west.display = Display(utc_offset_hours=-5)
        self.assertEqual(row.post_start_ms(west, NOW), 1796533200000)       # 12-06 00:00 -05

    def test_only_the_link_id_gives_its_creation_time_minus_one_hour(self):
        row = Row(record_id="r", link_cell=id_link(ID_AT))
        self.assertEqual(row.post_start_ms(Settings(), NOW), 1796461200000)  # 12-05 09:00 UTC

    def test_with_both_the_later_one_wins(self):
        later_publish = Row(record_id="r", link_cell=id_link(ID_AT), publish_time_ms=ms(PUBLISHED))
        self.assertEqual(later_publish.post_start_ms(Settings(), NOW), 1796572800000)
        earlier_publish = Row(record_id="r", link_cell=id_link(ID_AT),
                              publish_time_ms=ms(datetime(2026, 12, 3, 9, 0, tzinfo=BEIJING)))
        self.assertEqual(earlier_publish.post_start_ms(Settings(), NOW), 1796461200000)

    def test_with_neither_there_is_no_answer(self):
        for link in NO_ID_LINKS:
            self.assertIsNone(Row(record_id="r", link_cell=link).post_start_ms(Settings(), NOW), link)

    def test_a_publish_time_in_the_future_is_not_used(self):
        """填成未来的是填错了（analyze.decide 另有诊断）：拿它当下限会把真起量藏掉。"""
        future = ms(datetime(2026, 12, 9, tzinfo=BEIJING))                    # 此刻是北京 12-08 14:00
        with_id = Row(record_id="r", link_cell=id_link(ID_AT), publish_time_ms=future)
        self.assertEqual(with_id.post_start_ms(Settings(), NOW), 1796461200000)
        without_id = Row(record_id="r", link_cell=xhs(1), publish_time_ms=future)
        self.assertIsNone(without_id.post_start_ms(Settings(), NOW))


# ---------------------------------------------------------------- 读表：旧帖留下的格子读成空着

class TestReadingARow(unittest.TestCase):
    def test_a_surge_time_before_the_publish_day_is_the_old_posts(self):
        row = read({F.publish_time: ms(PUBLISHED), F.surge_time: ms(OLD_SURGE)})
        self.assertIsNone(row.surge_time_ms)
        self.assertEqual(row.old_post_surge_ms, 1796455800000)              # 北京 12-05 15:30

    def test_a_surge_later_on_the_publish_day_is_kept(self):
        """日期列只有日子（0 点）、当天下午起量：不能当成「早于发布」。"""
        row = read({F.publish_time: ms(PUBLISH_DAY), F.surge_time: ms(SAME_DAY_SURGE)})
        self.assertEqual(row.surge_time_ms, 1796628600000)                  # 北京 12-07 15:30
        self.assertIsNone(row.old_post_surge_ms)

    def test_a_surge_more_than_an_hour_before_the_link_id_is_dropped(self):
        row = read({F.surge_time: ms(ID_AT - timedelta(minutes=61))}, link=id_link(ID_AT))
        self.assertIsNone(row.surge_time_ms)
        self.assertEqual(row.old_post_surge_ms, 1796461140000)              # 12-05 08:59 UTC

    def test_a_surge_inside_the_one_hour_slack_is_kept(self):
        """平台时钟和我们差几分钟很正常：比 ID 时刻早不到 1 小时（含正好 1 小时）的留着。"""
        for minutes, want in ((59, 1796461260000), (60, 1796461200000)):
            row = read({F.surge_time: ms(ID_AT - timedelta(minutes=minutes))}, link=id_link(ID_AT))
            self.assertEqual(row.surge_time_ms, want, minutes)
            self.assertIsNone(row.old_post_surge_ms, minutes)

    def test_without_a_publish_time_or_a_link_id_nothing_changes(self):
        for link in NO_ID_LINKS:
            row = read({F.surge_time: ms(OLD_SURGE)}, link=link)
            self.assertEqual(row.surge_time_ms, 1796455800000, link)
            self.assertIsNone(row.old_post_surge_ms, link)

    def test_an_old_eval_baseline_clears_both_cells(self):
        row = read({F.publish_time: ms(PUBLISHED), F.eval_baseline_count: 30,
                    F.eval_baseline_time: ms(datetime(2026, 12, 3, 10, 0, tzinfo=BEIJING))})
        self.assertEqual((row.eval_baseline_count, row.eval_baseline_ms), (None, None))

    def test_a_baseline_from_this_post_is_kept(self):
        row = read({F.publish_time: ms(PUBLISHED), F.eval_baseline_count: 30,
                    F.eval_baseline_time: ms(datetime(2026, 12, 7, 20, 0, tzinfo=BEIJING))})
        self.assertEqual((row.eval_baseline_count, row.eval_baseline_ms), (30, 1796644800000))

    def test_a_half_baseline_is_read_as_it_is(self):
        """只有一格的本来就当没有基线（analyze._eval_growth），这里不另加判断。"""
        old = ms(datetime(2026, 12, 3, 10, 0, tzinfo=BEIJING))
        only_time = read({F.publish_time: ms(PUBLISHED), F.eval_baseline_time: old})
        self.assertEqual((only_time.eval_baseline_count, only_time.eval_baseline_ms),
                         (None, 1796263200000))                             # 北京 12-03 10:00
        only_count = read({F.publish_time: ms(PUBLISHED), F.eval_baseline_count: 30})
        self.assertEqual((only_count.eval_baseline_count, only_count.eval_baseline_ms), (30, None))

    def test_the_other_cells_are_left_for_the_next_step(self):
        """光凭起量时间早，不动别的格子：上次评论数、档位、置顶状态、失效退避要看评论数是不是重发前量的（这一行没有观测时间、最近检查时间，认不出），见 test_repost_reset.py。"""
        row = read({F.publish_time: ms(PUBLISHED), F.surge_time: ms(OLD_SURGE),
                    F.comment_count: 120, F.traffic_status: ["爆贴"], F.pinned_status: "置顶掉了",
                    F.consecutive_failures: 3})
        self.assertEqual((row.previous_comment_count, row.current_tags, row.pin_status,
                          row.consecutive_failures), (120, ["爆贴"], "置顶掉了", 3))

    def test_the_row_passed_in_is_never_changed(self):
        """纯函数：要改就给一个副本；不用改就原样返回同一个。"""
        before = Row(record_id="r", link_cell=xhs(1), publish_time_ms=ms(PUBLISHED),
                     surge_time_ms=ms(OLD_SURGE))
        after = drop_old_post_stamps(before, Settings(), NOW)
        self.assertEqual(before.surge_time_ms, 1796455800000)
        self.assertIsNone(before.old_post_surge_ms)
        self.assertIsNone(after.surge_time_ms)
        untouched = Row(record_id="r", link_cell=xhs(1), surge_time_ms=ms(OLD_SURGE))
        self.assertIs(drop_old_post_stamps(untouched, Settings(), NOW), untouched)

    def test_load_rows_judges_with_the_runs_own_clock(self):
        """巡查读表用的是这一轮的「此刻」，不是机器上的钟：拿一个远在以后的「此刻」，
        发布时间按真钟算在未来（不用它），按这一轮的钟算已经发了（用它）。"""
        far = datetime(2099, 1, 10, tzinfo=UTC)
        record = {"record_id": "rec1", "fields": {
            F.link: xhs(1), F.publish_time: ms(datetime(2099, 1, 9, tzinfo=BEIJING)),
            F.surge_time: ms(datetime(2099, 1, 1, tzinfo=BEIJING))}}

        class _Table:
            def batch_get(self, record_ids):
                return [record]

        (row,) = runner.load_rows(_Table(), Settings(), only_record_ids=["rec1"], now=far)
        self.assertIsNone(row.surge_time_ms)
        self.assertEqual(row.old_post_surge_ms, 4070880000000)              # 北京 2099-01-01 0:00


# ---------------------------------------------------------------- 巡查：重发行起量了就按这一篇重记

class TestRunnerAfterARepost(RunnerTest):
    CHECKED = RUN_NOW + timedelta(minutes=2)          # 2026-08-21 12:02 UTC

    def _row(self, cells: dict) -> Row:
        record = {"record_id": "rec1", "fields": {
            F.link: "https://www.xiaohongshu.com/explore/" + note_id("rec1"), **cells}}
        return runner.row_from_record(record, self.settings, now=RUN_NOW)

    def _run(self, row: Row, count: int) -> dict:
        return self.run_with(
            [sse(comment_page(count=count, pinned=False)),
             sse({"points": {"cost": 10, "balance": 1}})],
            [row], clock=lambda: self.CHECKED).outcomes[0].fields

    def test_a_reposted_row_that_surges_gets_a_new_surge_time(self):
        f = self.settings.fields
        row = self._row({F.publish_time: ms(RUN_NOW - timedelta(days=1)),
                         F.surge_time: ms(RUN_NOW - timedelta(days=9)),     # 旧帖 08-12 起的量
                         F.comment_count: 12})
        fields = self._run(row, 60)
        self.assertEqual(fields[f.surge_time], 1787313720000)               # 08-21 12:02 UTC
        self.assertEqual(fields[f.last_updated], 1787313720000)
        self.assertIn("这是它第一次起量（表里原来的「起量时间」2026-08-12 20:00 早于这篇发出来，"
                      "是在原行重发前旧帖留下的，不算这一篇的）", fields[f.failure_reason])

    def test_the_repost_note_never_claims_the_cell_was_written(self):
        """那一列能不能落表要到 write_back 才知道（TestSurgeTime 那条纪律），补的这句也不说。"""
        f = self.settings.fields
        row = self._row({F.publish_time: ms(RUN_NOW - timedelta(days=1)),
                         F.surge_time: ms(RUN_NOW - timedelta(days=9)), F.comment_count: 12})
        note = self._run(row, 60)[f.failure_reason]
        for claim in ("已记进", "已写入", "已记录", "已改记"):
            self.assertNotIn(claim, note)

    def test_a_reposted_row_that_does_not_surge_writes_nothing_there(self):
        f = self.settings.fields
        row = self._row({F.publish_time: ms(RUN_NOW - timedelta(days=1)),
                         F.surge_time: ms(RUN_NOW - timedelta(days=9)), F.comment_count: 40})
        fields = self._run(row, 44)
        self.assertNotIn(f.surge_time, fields)
        self.assertNotIn("旧帖", fields[f.failure_reason])

    def test_a_surge_time_from_this_post_is_never_overwritten(self):
        f = self.settings.fields
        row = self._row({F.publish_time: ms(RUN_NOW - timedelta(days=3)),
                         F.surge_time: ms(RUN_NOW - timedelta(days=2)), F.comment_count: 100})
        self.assertEqual(row.surge_time_ms, 1787140800000)                  # 08-19 12:00 UTC，在发布之后
        fields = self._run(row, 400)
        self.assertNotIn(f.surge_time, fields)
        self.assertIn("这一轮起量", fields[f.failure_reason])
        self.assertNotIn("第一次起量", fields[f.failure_reason])

    def _evaluating(self, baseline_hours_ago: float) -> Row:
        """发布 2.5 天（北京 08-19 08:00）、挂着评估中、基线 30 条的一行。"""
        return self._row({F.publish_time: ms(RUN_NOW - timedelta(days=2.5)),
                          F.traffic_status: ["评估中"], F.comment_count: 30,
                          F.eval_baseline_count: 30,
                          F.eval_baseline_time: ms(RUN_NOW - timedelta(hours=baseline_hours_ago))})

    def test_an_old_baseline_does_not_flop_the_new_post_and_is_recorded_again(self):
        """旧帖 5 天前记的基线：新帖 60 小时只涨 9 条，不能拿旧基线直接判无水花；这一轮当第一次进判断重记。"""
        f = self.settings.fields
        row = self._evaluating(baseline_hours_ago=5 * 24)
        self.assertEqual((row.eval_baseline_count, row.eval_baseline_ms), (None, None))
        fields = self._run(row, 39)
        self.assertNotIn("无水花", fields.get(f.traffic_status, []))
        self.assertEqual(fields[f.eval_baseline_count], 39)
        self.assertEqual(fields[f.eval_baseline_time], 1787313720000)       # 08-21 12:02 UTC
        self.assertIn("记下评估基线", fields[f.failure_reason])

    def test_a_baseline_from_this_post_still_judges_as_before(self):
        """对照：基线是这一篇发出来以后记的（26 小时前），照旧满 24 小时只涨 9 条 → 无水花。"""
        f = self.settings.fields
        row = self._evaluating(baseline_hours_ago=26)
        self.assertEqual(row.eval_baseline_count, 30)
        fields = self._run(row, 39)
        self.assertEqual(fields[f.traffic_status], ["无水花"])
        self.assertNotIn(f.eval_baseline_count, fields)


# ---------------------------------------------------------------- 读侧：重发行不再算「起量」

class TestReadersAfterARepost(unittest.TestCase):
    """清单②、块①、页首那一句、数据大库导出都读 ReportRow.surge_ms（summary 从 row_from_record 来）。"""

    def _board(self, surge: datetime):
        record = full("p1", xhs(1), comments=85, persona="S-1001",
                      cells={F.publish_time: ms(PUBLISH_DAY), F.surge_time: ms(surge),
                             "方向": "流量-话题甲"})
        project = snap([record], label="DEMO_phase2", table_id="tblP2")
        return project, build(project)

    def test_a_reposted_row_is_not_rising_anywhere(self):
        project, board = self._board(OLD_SURGE)
        (new,) = board.new_posts
        self.assertIsNone(new.surge_ms)
        self.assertNotIn(strategy.REASON_SURGE, new.reasons)
        result = rising.build(board, Settings(), None, now_ms=board.as_of_ms)
        (block,) = result.projects
        self.assertEqual(block.rising, [])
        self.assertEqual(block.mode, rising.MODE_NONE)
        self.assertEqual(block.sentence, "近 3 天 1 篇新帖，没有冒头的。")
        self.assertEqual(panel_view._strat_decide(board, Settings()),
                         "<p class=strat-decide>今天要你定的：没有。近 72 小时 1 篇新帖，"
                         "没有在起量或离线不到 20 条的。</p>")
        (post,) = board_mod.posts_of(project, Settings())
        self.assertIsNone(post.surge_ms)                                    # 数据大库 CSV 那一格空着

    def test_the_same_row_surging_after_it_went_out_is_still_rising(self):
        project, board = self._board(SAME_DAY_SURGE)
        (new,) = board.new_posts
        self.assertEqual(new.surge_ms, 1796628600000)                       # 北京 12-07 15:30
        self.assertIn(strategy.REASON_SURGE, new.reasons)
        result = rising.build(board, Settings(), None, now_ms=board.as_of_ms)
        (block,) = result.projects
        self.assertEqual(block.mode, rising.MODE_RISING)
        self.assertEqual([r.record_id for r in block.rising], ["p1"])
        decide = panel_view._strat_decide(board, Settings())
        self.assertEqual(re.findall(r"<b class=num>(\d+)</b> 篇在起量", decide), ["1"])
        (post,) = board_mod.posts_of(project, Settings())
        self.assertEqual(post.surge_ms, 1796628600000)


if __name__ == "__main__":
    unittest.main()
