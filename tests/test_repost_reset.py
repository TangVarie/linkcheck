"""在原行重发以后，第一次检查当新帖：旧帖的评论数、档位、置顶状态、失效记录不算（TV D-207，小修第二步）。

R1（tests/test_repost_stamps.py）管的是能自证属于旧帖的两格（起量时间、评估基线）。这一步认的是「评论数」：
它是哪一刻量到的（「评论数观测时间」，没有就看「最近检查时间」）早于这篇帖子最早可能存在的时刻
（Row.post_start_ms），这一行现在的机器状态就是旧帖的，rows.drop_old_post_stamps 读成新帖的样子，表里不动。

全是编的数据：项目叫 DEMO_phase2，表 tblP2，素人编号 S-1001 这种，方向「流量-话题甲」，人工标签「已复盘」
「人工备注甲」，蓝词「蓝词甲」；作品 ID 要么解不出时间（前 8 位是 0 / aaaaaaaa），要么按时刻拼的十六进制。
期望值都写死（毫秒时间戳旁边注了是几点），不从被测函数算。

钉的几件事：
* 判法：观测时间早于 post_start → 认出；不早于 → 不认；没有观测时间退回最近检查时间；观测时间比最近检查
  时间优先（取不到内容的轮次只推进后者）；两样都没有、post_start 是 None → 不认；
* row_from_record：认出来时上次评论数、置顶状态、限流前评论数、两格整理基线读成空着，失效记录清掉，流量状态
  拿掉热度档位、失效类和「疑似限流」；人工标签、风控中、整理状态、数据整理原文、蓝词不动；新帖自己的两击照旧；
* 巡查到写回（含写回前重读流量状态那一步）：旧档位和旧的疑似限流撤掉、人工标签和风控中留着、新档位在；
  上次评论数写 0、限流前评论数写 0（跟着流量状态那一列走）、置顶状态按新帖写；诊断补一句、不说「已记进」；
  旧帖已失效的行马上到期；第一轮取不到内容除了把旧帖的连续失败次数写 0 什么都不多写、下一轮还认得出；没重发的行照旧；
* 两击之间夹一轮刷新失败：新帖的第 1 击和疑似受限留着，再查不到是第 2 击（rows._old_post_state 不看巡查状态，
  靠 runner._clear_old_post_strikes 在第一次写回时把旧帖的计数写成 0）；
* 撤旧标签那一列没写成（重读失败、熔断、类型不对）：评论数观测时间也不写，下一轮还认得出、旧标签再撤一次；
* 小红书行旧帖留着置顶状态、这一轮「置顶状态」没写成（通道看不到置顶、选项没建、类型不对）：评论数观测时间也不写，
  下一轮还认得出，能看置顶的那一轮写「无置顶」/「置顶成功」（不是「置顶掉了」）；抖音行、旧帖置顶状态空着或「无置顶」的不等；
* 读侧：第一次巡查之前，清单①、块④、流量看板、日报都不把它算爆、不进置顶掉了；清单②和块①说还没有评论数；
  ReportRow.old_post_measured 不进任何 JSON。
"""

import json
import threading
import unittest
from datetime import datetime, timedelta, timezone

from xhsearch import analyze, board as board_mod, directions, panel_view, rising, runner, strategy, summary, transport
from xhsearch.config import Settings
from xhsearch.rows import STATUS_FAILED, STATUS_GONE, STATUS_OK, Row, drop_old_post_stamps

from tests.test_runner import NOW as RUN_NOW
from tests.test_runner import RunnerTest, comment_page, err, note_id, sse
from tests.test_strategy import F, NOW, NOW_MS, build, snap, xhs
from tests.test_strategy_new_posts import full

UTC = timezone.utc
BEIJING = timezone(timedelta(hours=8))


def ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


# 北京 12-07 02:00 发的：这一篇最早可能存在的时刻是那一天的零点，北京 12-07 00:00 = 1796572800000。
PUBLISHED = datetime(2026, 12, 7, 2, 0, tzinfo=BEIJING)
# 旧帖最后一次量评论数：北京 12-06 22:00（早于 12-07 零点）。
BEFORE = datetime(2026, 12, 6, 22, 0, tzinfo=BEIJING)
# 新帖发出来以后量的：北京 12-07 09:00。
AFTER = datetime(2026, 12, 7, 9, 0, tzinfo=BEIJING)
# 都没有能用的时刻的链接：xhs(1) 前 8 位是 0，解不出 ID 时间；短链也解不出。
NO_ID_LINKS = (xhs(1), "https://xhslink.com/o/ExAmPlE2")


def id_link(created: datetime, n: int = 1) -> str:
    """作品 ID 里编着 created 那一刻的小红书链接（前 8 位十六进制就是秒数，见 links.id_timestamp）。"""
    return "https://www.xiaohongshu.com/explore/" + f"{int(created.timestamp()):08x}" + f"{n:016x}"


def read(cells: dict, *, link: str = xhs(1), settings: Settings = None, now: datetime = NOW) -> Row:
    record = {"record_id": "rec1", "fields": {F.link: link, **cells}}
    return runner.row_from_record(record, settings or Settings(), now=now)


def old_post(**extra) -> dict:
    """重发前旧帖留下的一整行：大爆、疑似限流、置顶成功、150 条、整理过、有蓝词；人工标签「已复盘」。"""
    cells = {F.publish_time: ms(PUBLISHED), F.count_observed_at: ms(BEFORE), F.last_updated: ms(BEFORE),
             F.comment_count: 150, F.traffic_status: ["大爆", "疑似限流", "已复盘"],
             F.pinned_status: "置顶成功", F.throttle_baseline: 160,
             F.collation_source: "曝光量：9000；阅读量：800；互动量：300",
             F.collation_comments: 150, F.collation_interactions: 300, F.collation_status: "需重新整理",
             F.blue_words: ["蓝词甲"], F.blue_word_sources: "蓝词甲←评论 12-05"}
    cells.update(extra)
    return cells


# ---------------------------------------------------------------- 判法：评论数是不是重发之前量的

class TestRecognizingARepostedRow(unittest.TestCase):
    def test_a_count_measured_before_the_post_went_out_is_the_old_posts(self):
        row = read({F.publish_time: ms(PUBLISHED), F.comment_count: 150,
                    F.count_observed_at: ms(BEFORE), F.last_updated: ms(BEFORE)})
        self.assertTrue(row.old_post_measured)
        self.assertEqual((row.previous_comment_count, row.old_post_count), (None, 150))

    def test_a_count_measured_after_the_post_went_out_is_its_own(self):
        row = read({F.publish_time: ms(PUBLISHED), F.comment_count: 150,
                    F.count_observed_at: ms(AFTER), F.last_updated: ms(AFTER)})
        self.assertFalse(row.old_post_measured)
        self.assertEqual((row.previous_comment_count, row.old_post_count), (150, None))

    def test_a_count_measured_exactly_at_the_start_is_its_own(self):
        """「早于」才算：正好是那一天零点量的，不认。"""
        row = read({F.publish_time: ms(PUBLISHED), F.comment_count: 150,
                    F.count_observed_at: 1796572800000})                      # 北京 12-07 00:00
        self.assertFalse(row.old_post_measured)

    def test_without_an_observed_time_the_last_check_decides(self):
        """老表没有「评论数观测时间」这一列（或那一格空着）：退回「最近检查时间」。"""
        before = read({F.publish_time: ms(PUBLISHED), F.comment_count: 150, F.last_updated: ms(BEFORE)})
        self.assertTrue(before.old_post_measured)
        after = read({F.publish_time: ms(PUBLISHED), F.comment_count: 150, F.last_updated: ms(AFTER)})
        self.assertFalse(after.old_post_measured)

    def test_the_observed_time_wins_over_a_later_last_check(self):
        """重发后第一次巡查取不到内容：「最近检查时间」推进了，「评论数观测时间」没有——还认得出。"""
        row = read({F.publish_time: ms(PUBLISHED), F.comment_count: 150,
                    F.count_observed_at: ms(BEFORE), F.last_updated: ms(AFTER)})
        self.assertTrue(row.old_post_measured)
        self.assertEqual(row.count_measured_ms(), 1796565600000)             # 北京 12-06 22:00

    def test_with_neither_moment_nothing_is_recognized(self):
        row = read({F.publish_time: ms(PUBLISHED), F.comment_count: 150})
        self.assertFalse(row.old_post_measured)
        self.assertEqual(row.previous_comment_count, 150)

    def test_without_a_post_start_nothing_is_recognized(self):
        """没填发布时间、链接里也解不出 ID 时间（短链）：不知道这篇什么时候发的，不认（照旧手工处理）。"""
        for link in NO_ID_LINKS:
            row = read({F.comment_count: 150, F.count_observed_at: ms(BEFORE)}, link=link)
            self.assertFalse(row.old_post_measured, link)
            self.assertEqual(row.previous_comment_count, 150, link)

    def test_a_link_id_alone_is_enough(self):
        """只换了链接、没改发布时间：新链接的 ID 时刻减 1 小时就是下限（ID 是 12-05 10:00 UTC）。"""
        created = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
        old = read({F.comment_count: 150, F.count_observed_at: ms(created - timedelta(minutes=61))},
                   link=id_link(created))
        self.assertTrue(old.old_post_measured)
        slack = read({F.comment_count: 150, F.count_observed_at: ms(created - timedelta(minutes=59))},
                     link=id_link(created))
        self.assertFalse(slack.old_post_measured)


# ---------------------------------------------------------------- 读表：认出来以后读成什么

class TestReadingARecognizedRow(unittest.TestCase):
    def test_the_old_count_pin_and_throttle_baseline_read_as_empty(self):
        row = read(old_post())
        self.assertEqual((row.previous_comment_count, row.pin_status, row.throttle_baseline),
                         (None, "", None))
        self.assertEqual((row.old_post_count, row.old_post_throttle), (150, 160))

    def test_old_tiers_and_the_old_throttle_tag_come_off_and_are_remembered(self):
        row = read(old_post())
        self.assertEqual(row.current_tags, ["已复盘"])
        self.assertEqual(row.old_post_tags, ["大爆", "疑似限流"])

    def test_manual_tags_and_the_risk_tag_stay(self):
        row = read(old_post(**{F.traffic_status: ["人工备注甲", "风控中", "爆贴", "已复盘"]}))
        self.assertEqual(row.current_tags, ["人工备注甲", "风控中", "已复盘"])
        self.assertEqual(row.old_post_tags, ["爆贴"])

    def test_which_failure_tags_are_the_machines_to_take_back(self):
        """失效类：疑似受限、待确认（Tags.link_dead）、退役的已失效 / 链接失效都是机器可撤回的（不在 sticky 里），
        一起拿掉；风控中是 sticky（owner 定的，人摘），不动；疑似限流也是 sticky，但它是旧帖掉量的结论，单独拿掉。"""
        tags = Settings().tags
        self.assertEqual(tags.sticky(), ["风控中", "疑似限流"])
        for tag in ("疑似受限", "待确认", "已失效", "链接失效"):
            self.assertIn(tag, tags.retractable(), tag)
        row = read(old_post(**{F.traffic_status: ["疑似受限", "待确认", "已失效", "链接失效",
                                                  "风控中", "疑似限流", "已复盘"]}))
        self.assertEqual(row.current_tags, ["风控中", "已复盘"])
        self.assertEqual(row.old_post_tags, ["疑似受限", "待确认", "已失效", "链接失效", "疑似限流"])

    def test_the_old_failure_record_is_cleared(self):
        """旧帖判了已失效、连续失败 3 次：读成 0 次、巡查状态空着（选行不按失效退避）。"""
        row = read(old_post(**{F.refresh_status: STATUS_GONE, F.consecutive_failures: 3}))
        self.assertEqual((row.consecutive_failures, row.refresh_status), (0, ""))
        self.assertTrue(row.old_post_strikes)

    def test_a_refresh_failure_after_the_repost_cleared_the_old_record(self):
        """重发后那一轮是刷新失败（网络、熔断）：那一轮已经把旧帖的计数写成 0 了（runner._clear_old_post_strikes），
        表里是 0、巡查状态刷新失败 → 还是旧帖的失效记录，照样清，失效类标签照样拿掉。"""
        row = read(old_post(**{F.last_updated: ms(AFTER), F.refresh_status: STATUS_FAILED,
                               F.consecutive_failures: 0,
                               F.traffic_status: ["大爆", "待确认", "已复盘"]}))
        self.assertTrue(row.old_post_measured)
        self.assertTrue(row.old_post_strikes)
        self.assertEqual((row.consecutive_failures, row.refresh_status), (0, ""))
        self.assertEqual(row.current_tags, ["已复盘"])
        self.assertEqual(row.old_post_tags, ["大爆", "待确认"])

    def test_a_refresh_failure_between_the_new_posts_strikes_keeps_the_first(self):
        """新帖第 1 击（计数 1、疑似受限）之后夹了一轮刷新失败：巡查状态是刷新失败，计数和疑似受限还是新帖自己的，
        都留着（不看巡查状态），下一次查不到才接得上第 2 击。热度档位照样拿掉。"""
        row = read(old_post(**{F.last_updated: ms(AFTER), F.refresh_status: STATUS_FAILED,
                               F.consecutive_failures: 1,
                               F.traffic_status: ["大爆", "疑似受限", "已复盘"]}))
        self.assertTrue(row.old_post_measured)
        self.assertFalse(row.old_post_strikes)
        self.assertEqual((row.consecutive_failures, row.refresh_status), (1, STATUS_FAILED))
        self.assertEqual(row.current_tags, ["疑似受限", "已复盘"])
        self.assertEqual(row.old_post_tags, ["大爆"])

    def test_old_strikes_left_by_a_failure_before_this_fix_are_held(self):
        """过渡期剩的那一种：这次修之前就重发了、第一次查是刷新失败（那时不写计数），表里留着旧帖的 3 次。
        读的时候分不出来，和没有重发认法之前一样先留着（计数、巡查状态、待确认），等下一次真有结论；档位照样拿掉。"""
        row = read(old_post(**{F.last_updated: ms(AFTER), F.refresh_status: STATUS_FAILED,
                               F.consecutive_failures: 3,
                               F.traffic_status: ["大爆", "待确认", "已复盘"]}))
        self.assertTrue(row.old_post_measured)
        self.assertFalse(row.old_post_strikes)
        self.assertEqual((row.consecutive_failures, row.refresh_status), (3, STATUS_FAILED))
        self.assertEqual(row.current_tags, ["待确认", "已复盘"])
        self.assertEqual(row.old_post_tags, ["大爆"])

    def test_the_new_posts_own_first_strike_is_kept(self):
        """重发后查过一次、记下了「查不到」（最近检查在这篇发出来之后、巡查状态正常、计数 1）：那是新帖自己的
        第 1 击，计数和「疑似受限」都留着，不然新帖查不到就永远停在第 1 击。热度档位照样拿掉。"""
        row = read(old_post(**{F.last_updated: ms(AFTER), F.refresh_status: STATUS_OK,
                               F.consecutive_failures: 1,
                               F.traffic_status: ["大爆", "疑似受限", "已复盘"]}))
        self.assertTrue(row.old_post_measured)
        self.assertEqual((row.consecutive_failures, row.refresh_status), (1, STATUS_OK))
        self.assertFalse(row.old_post_strikes)
        self.assertEqual(row.current_tags, ["疑似受限", "已复盘"])
        self.assertEqual(row.old_post_tags, ["大爆"])

    def test_the_collation_baselines_read_as_empty_but_the_status_and_text_stay(self):
        row = read(old_post())
        self.assertEqual((row.collation_comments, row.collation_interactions), (None, None))
        self.assertEqual(row.collation_status, "需重新整理")
        self.assertEqual(row.collation_text, "曝光量：9000；阅读量：800；互动量：300")

    def test_blue_words_are_left_alone(self):
        row = read(old_post())
        self.assertEqual((row.blue_words, row.blue_word_sources), (["蓝词甲"], "蓝词甲←评论 12-05"))

    def test_a_row_that_was_not_reposted_reads_as_before(self):
        row = read(old_post(**{F.count_observed_at: ms(AFTER), F.last_updated: ms(AFTER),
                               F.refresh_status: STATUS_GONE, F.consecutive_failures: 3}))
        self.assertFalse(row.old_post_measured)
        self.assertEqual((row.previous_comment_count, row.pin_status, row.throttle_baseline),
                         (150, "置顶成功", 160))
        self.assertEqual(row.current_tags, ["大爆", "疑似限流", "已复盘"])
        self.assertEqual((row.consecutive_failures, row.refresh_status), (3, STATUS_GONE))
        self.assertEqual((row.collation_comments, row.collation_interactions), (150, 300))
        self.assertEqual((row.old_post_count, row.old_post_tags, row.old_post_throttle), (None, [], None))

    def test_the_row_passed_in_is_never_changed(self):
        before = Row(record_id="r", link_cell=xhs(1), publish_time_ms=ms(PUBLISHED),
                     count_observed_ms=ms(BEFORE), previous_comment_count=150,
                     current_tags=["爆贴", "已复盘"], pin_status="置顶成功")
        after = drop_old_post_stamps(before, Settings(), NOW)
        self.assertEqual((before.previous_comment_count, before.current_tags, before.pin_status),
                         (150, ["爆贴", "已复盘"], "置顶成功"))
        self.assertFalse(before.old_post_measured)
        self.assertEqual((after.previous_comment_count, after.current_tags, after.pin_status),
                         (None, ["已复盘"], ""))


class TestCollationBaselineAfterARepost(unittest.TestCase):
    """第 6 条为什么置空：旧帖的基线（150 条）留着，新帖要涨过 150 的一半再加 20 条才报「需重新整理」；
    「数据整理」还是旧帖那一份（互动量一样）时连重记都不会。置空了 recollect_check 按这一轮重记。"""

    def test_an_old_baseline_would_hide_a_stale_collation(self):
        check = analyze.recollect_check(collation_text="曝光量：9000；阅读量：800；互动量：300",
                                        stored_comments=150, stored_interactions=300,
                                        comment_count=40, settings=Settings())
        self.assertEqual((check.status, check.baseline_comments, check.stale), ("已整理", None, False))

    def test_an_empty_baseline_is_recorded_again_from_this_round(self):
        check = analyze.recollect_check(collation_text="曝光量：9000；阅读量：800；互动量：300",
                                        stored_comments=None, stored_interactions=None,
                                        comment_count=40, settings=Settings())
        self.assertEqual((check.status, check.baseline_comments, check.baseline_interactions),
                         ("已整理", 40, 300))


# ---------------------------------------------------------------- 巡查到写回

class _Table:
    """写回前重读「流量状态」（runner._reconcile_tags）：cells 就是那一刻表里的值。"""

    def __init__(self, cells, *, fail=False):
        self.cells = cells
        self.fail = fail
        self.updates = None

    def batch_get(self, record_ids):
        if self.fail:
            raise RuntimeError("重读失败")
        return [{"record_id": rid, "fields": dict(self.cells)} for rid in record_ids]

    def batch_update(self, updates, errors=None):
        self.updates = updates
        return len(updates)


class _SearchTable:
    """sweep 读表（runner.load_rows）：只交回请求了的列，和飞书 search 一样。"""

    def __init__(self, records):
        self.records = records
        self.asked = None

    def search(self, field_names, filter_spec=None, max_records=None):
        self.asked = list(field_names)
        return [{"record_id": r["record_id"],
                 "fields": {k: v for k, v in r["fields"].items() if k in field_names}}
                for r in self.records]


DETAIL = {"like_count": 1, "points": {"cost": 10, "balance": 1}}
# 旧帖最后一次量评论数：北京 08-19 20:00（RUN_NOW 是北京 08-21 20:00）。
RUN_OLD = RUN_NOW - timedelta(days=2)


class TestFirstCheckAfterARepost(RunnerTest):
    CHECKED = RUN_NOW + timedelta(minutes=2)          # 2026-08-21 12:02 UTC = 1787313720000
    NOTE = ("这一行在原行重发过：评论数是 2026-08-19 20:00 量的，早于这篇发出来，"
            "这一轮按新帖算（旧帖的评论数、档位、置顶状态、失效记录不算）")

    def _record(self, cells: dict) -> dict:
        return {"record_id": "rec1", "fields": {
            F.link: "https://www.xiaohongshu.com/explore/" + note_id("rec1"), **cells}}

    def _row(self, cells: dict, now: datetime = RUN_NOW) -> Row:
        return runner.row_from_record(self._record(cells), self.settings, now=now)

    def _big_old_post(self, **extra) -> dict:
        """旧帖大爆 + 疑似限流 + 置顶成功、150 条；新帖北京 08-21 17:00 发的（3 小时）。"""
        cells = {F.publish_time: ms(RUN_NOW - timedelta(hours=3)),
                 F.count_observed_at: ms(RUN_OLD), F.last_updated: ms(RUN_OLD),
                 F.comment_count: 150, F.traffic_status: ["大爆", "疑似限流", "已复盘"],
                 F.pinned_status: "置顶成功", F.throttle_baseline: 160}
        cells.update(extra)
        return cells

    def _run(self, rows, responses, *, at: datetime = RUN_NOW, **kwargs):
        with self.trusted_channel():
            return self.run_with(responses, rows, clock=lambda: at + timedelta(minutes=2), **kwargs)

    def _fresh(self, count: int, pinned: bool = False) -> list:
        return [sse(comment_page(count=count, pinned=pinned)), sse(DETAIL)]

    def _written(self, report, table_cells: dict, **kwargs) -> dict:
        table = _Table(table_cells)
        runner.write_back(table, report, **kwargs)
        return table.updates[0]["fields"]

    def test_a_big_pinned_old_post_is_checked_as_a_new_post(self):
        f = self.settings.fields
        cells = self._big_old_post()
        report = self._run([self._row(cells)], self._fresh(5), throttle_ready=True)
        said = []
        written = self._written(report, cells, say=said.append)
        # 重读到的还是开跑时表里那个值（带着旧档位）：不算「运行期间被人改过」。
        self.assertEqual(said, [])
        self.assertEqual(written[f.traffic_status], ["已复盘", "观察中"])
        self.assertEqual(written[f.pinned_status], "无置顶")
        self.assertEqual(written[f.previous_comment_count], 0)
        self.assertEqual(written[f.comment_count], 5)
        self.assertEqual(written[f.count_observed_at], 1787313720000)          # 08-21 12:02 UTC
        self.assertEqual(written[f.throttle_baseline], 0)
        self.assertEqual(written[f.consecutive_failures], 0)
        self.assertIn(self.NOTE, written[f.failure_reason])

    def test_the_note_never_claims_a_column_was_written(self):
        """能不能落表要到 write_back 才知道（runner 里「不说已记进某某列」那条规矩）。"""
        f = self.settings.fields
        report = self._run([self._row(self._big_old_post())], self._fresh(5), throttle_ready=True)
        note = report.outcomes[0].fields[f.failure_reason]
        for claim in ("已记进", "已写入", "已记录", "已改记", "已清空"):
            self.assertNotIn(claim, note)

    def test_an_old_flop_does_not_hold_the_new_post_down(self):
        """旧帖无水花、3 条；新帖发了 1 天、25 条 → 按新帖判（评估中），不拿旧帖的无水花垫底，也不算从 3 涨到 25 的起量。"""
        f = self.settings.fields
        cells = {F.publish_time: ms(RUN_NOW - timedelta(days=1)),
                 F.count_observed_at: ms(RUN_NOW - timedelta(days=5)),
                 F.last_updated: ms(RUN_NOW - timedelta(days=5)),
                 F.comment_count: 3, F.traffic_status: ["无水花"]}
        report = self._run([self._row(cells)], self._fresh(25))
        written = self._written(report, cells)
        self.assertEqual(written[f.traffic_status], ["评估中"])
        self.assertEqual(written[f.previous_comment_count], 0)
        self.assertNotIn(f.surge_time, written)

    def test_the_same_flop_without_a_repost_stays_a_flop(self):
        """对照：没重发的行（发布 6 天、昨天量的 3 条）照旧，无水花没到爆贴线不回评估中，从 3 涨到 25 算起量。"""
        f = self.settings.fields
        cells = {F.publish_time: ms(RUN_NOW - timedelta(days=6)),
                 F.count_observed_at: ms(RUN_NOW - timedelta(days=1)),
                 F.last_updated: ms(RUN_NOW - timedelta(days=1)),
                 F.comment_count: 3, F.traffic_status: ["无水花"]}
        report = self._run([self._row(cells)], self._fresh(25))
        written = self._written(report, cells)
        self.assertNotIn(f.traffic_status, written)                            # 表里还是无水花
        self.assertEqual(written[f.previous_comment_count], 3)
        self.assertEqual(written[f.surge_time], 1787313720000)
        self.assertNotIn("原行重发", written[f.failure_reason])

    def _dead(self, published: datetime) -> dict:
        """旧帖判了已失效、连续失败 3 次，最后一次检查北京 08-20 22:00（重发前）。"""
        return self._record({F.monitoring: True, F.publish_time: ms(published),
                             F.count_observed_at: ms(RUN_NOW - timedelta(days=4)),
                             F.last_updated: ms(RUN_NOW - timedelta(hours=22)),
                             F.comment_count: 40, F.traffic_status: ["待确认", "已复盘"],
                             F.refresh_status: STATUS_GONE, F.consecutive_failures: 3})

    def test_an_old_dead_row_is_due_right_away_and_cleared_by_a_good_check(self):
        """重发 2 小时：不按失效退避（3 次 = 144 小时），按新帖的分层到期，不用勾排队刷新；取到了就撤掉待确认、计数归 0。"""
        f = self.settings.fields
        record = self._dead(RUN_NOW - timedelta(hours=2))
        table = _SearchTable([record])
        rows = runner.load_rows(table, self.settings, now=RUN_NOW, known_fields=set(record["fields"]) | {f.link})
        self.assertIn(f.count_observed_at, table.asked)
        self.assertEqual([(r.record_id, r.refresh_status, r.consecutive_failures) for r in rows],
                         [("rec1", "", 0)])
        self.assertEqual(rows[0].due_interval_hours(self.settings, RUN_NOW), 8)
        report = self._run(rows, self._fresh(6))
        written = self._written(report, record["fields"])
        self.assertEqual(written[f.traffic_status], ["已复盘", "观察中"])
        self.assertEqual(written[f.consecutive_failures], 0)
        self.assertEqual(written[f.refresh_status], STATUS_OK)

    def test_the_same_dead_row_without_a_repost_still_backs_off(self):
        """对照：发布 5 天、没重发的已失效行，失效退避 144 小时，22 小时前查过 → 这一轮不选。"""
        f = self.settings.fields
        record = self._dead(RUN_NOW - timedelta(days=5))
        rows = runner.load_rows(_SearchTable([record]), self.settings, now=RUN_NOW,
                                known_fields=set(record["fields"]) | {f.link})
        self.assertEqual(rows, [])
        row = runner.row_from_record(record, self.settings, now=RUN_NOW)
        self.assertEqual(row.due_interval_hours(self.settings, RUN_NOW), 144)

    def test_load_rows_does_not_ask_for_the_observed_column_when_the_table_lacks_it(self):
        """老表没有「评论数观测时间」：不请求（请求不存在的列整个 search 会报错），退回最近检查时间照样认得出。"""
        f = self.settings.fields
        record = self._dead(RUN_NOW - timedelta(hours=2))
        del record["fields"][f.count_observed_at]
        table = _SearchTable([record])
        rows = runner.load_rows(table, self.settings, now=RUN_NOW, known_fields=set(record["fields"]) | {f.link})
        self.assertNotIn(f.count_observed_at, table.asked)
        self.assertEqual([r.old_post_measured for r in rows], [True])

    def test_a_first_round_without_content_writes_nothing_new_and_is_recognized_again(self):
        """第一轮取不到内容：失败不清空照旧，评论数、上次评论数、档位、置顶、限流前评论数一格不碰，诊断不补那句；
        观测时间没推进，下一轮（表里是这一轮写回以后的样子）还认得出。"""
        f = self.settings.fields
        cells = self._big_old_post()
        blip = transport.Response(0, "", "网络错误：timed out")
        report = self._run([self._row(cells)], [blip] * 3, throttle_ready=True)
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, STATUS_FAILED)
        for column in (f.comment_count, f.previous_comment_count, f.count_observed_at, f.traffic_status,
                       f.pinned_status, f.throttle_baseline):
            self.assertNotIn(column, outcome.fields, column)
        self.assertNotIn("原行重发", outcome.fields[f.failure_reason])
        later = {**cells, **outcome.fields}
        row = self._row(later, now=RUN_NOW + timedelta(hours=1))
        self.assertTrue(row.old_post_measured)
        self.assertEqual((row.previous_comment_count, row.current_tags, row.pin_status), (None, ["已复盘"], ""))
        self.assertEqual((row.consecutive_failures, row.refresh_status), (0, ""))

    def test_the_risk_tag_stays_after_the_write(self):
        f = self.settings.fields
        cells = self._big_old_post(**{F.traffic_status: ["风控中", "爆贴", "已复盘"]})
        report = self._run([self._row(cells)], self._fresh(5), throttle_ready=True)
        written = self._written(report, cells)
        self.assertEqual(written[f.traffic_status], ["风控中", "已复盘", "观察中"])

    def test_a_row_that_was_not_reposted_behaves_as_before(self):
        """对照：发布 2 天、1 小时前量的 150 条（大爆、置顶成功）。这一轮 140 条、没置顶 →
        档位只升不降（大爆不动、这一列不写）、置顶掉了、上次评论数搬 150，诊断里没有重发那句。"""
        f = self.settings.fields
        cells = {F.publish_time: ms(RUN_NOW - timedelta(days=2)),
                 F.count_observed_at: ms(RUN_NOW - timedelta(hours=1)),
                 F.last_updated: ms(RUN_NOW - timedelta(hours=1)),
                 F.comment_count: 150, F.traffic_status: ["大爆", "已复盘"], F.pinned_status: "置顶成功"}
        report = self._run([self._row(cells)], self._fresh(140), throttle_ready=True)
        written = self._written(report, cells)
        self.assertNotIn(f.traffic_status, written)
        self.assertEqual(written[f.pinned_status], "置顶掉了")
        self.assertEqual(written[f.previous_comment_count], 150)
        self.assertNotIn(f.throttle_baseline, written)
        self.assertNotIn("原行重发", written[f.failure_reason])

    def test_a_manual_tag_added_during_the_run_stays_and_the_old_tags_do_not_come_back(self):
        """写回前重读到的现值和开跑时不一样（运营这中间加了「人工备注甲」）：拿现值重算时也先撤掉旧帖的标签——
        不然 sticky 的疑似限流会留住。限流前评论数跟着这一列一起写。"""
        f = self.settings.fields
        cells = self._big_old_post()
        report = self._run([self._row(cells)], self._fresh(5), throttle_ready=True)
        written = self._written(report, {**cells, F.traffic_status: ["大爆", "疑似限流", "已复盘", "人工备注甲"]})
        self.assertEqual(written[f.traffic_status], ["已复盘", "人工备注甲", "观察中"])
        self.assertEqual(written[f.throttle_baseline], 0)

    def test_old_tags_are_taken_back_even_when_the_new_tier_has_no_option(self):
        """表里还没建「观察中」：这一轮算出来的档位写不进去，旧帖的大爆、疑似限流照样撤掉（不然下一轮认不出了，
        大爆又成了只升不降的起点）；重读到的现值变了也一样，merge 不会把旧档位当「同类」保回来。"""
        f = self.settings.fields
        options = ["大爆", "爆贴", "疑似限流", "风控中", "已复盘", "人工备注甲"]
        cells = self._big_old_post()
        report = self._run([self._row(cells)], self._fresh(5), throttle_ready=True, known_options=options)
        self.assertEqual(self._written(report, cells)[f.traffic_status], ["已复盘"])
        report = self._run([self._row(cells)], self._fresh(5), throttle_ready=True, known_options=options)
        changed = {**cells, F.traffic_status: ["大爆", "疑似限流", "已复盘", "人工备注甲"]}
        self.assertEqual(self._written(report, changed)[f.traffic_status], ["已复盘", "人工备注甲"])

    def test_the_throttle_baseline_is_not_cleared_when_the_tag_column_is_not_written(self):
        """重读失败：流量状态那一列这一轮不写，限流前评论数也不写（两列对得上），其余照写。"""
        f = self.settings.fields
        report = self._run([self._row(self._big_old_post())], self._fresh(5), throttle_ready=True)
        table = _Table({}, fail=True)
        runner.write_back(table, report)
        written = table.updates[0]["fields"]
        self.assertNotIn(f.traffic_status, written)
        self.assertNotIn(f.throttle_baseline, written)
        self.assertEqual(written[f.previous_comment_count], 0)

    def test_a_zero_or_unready_throttle_baseline_is_not_written(self):
        """旧值本来就是 0、或者表里还没齐限流那几列（throttle_ready 没开）：不写这一格。"""
        f = self.settings.fields
        zero = self._run([self._row(self._big_old_post(**{F.throttle_baseline: 0}))], self._fresh(5),
                         throttle_ready=True)
        self.assertNotIn(f.throttle_baseline, zero.outcomes[0].fields)
        unready = self._run([self._row(self._big_old_post())], self._fresh(5))
        self.assertNotIn(f.throttle_baseline, unready.outcomes[0].fields)

    def test_the_old_collation_is_recorded_again_from_the_new_post(self):
        """数据整理还是旧帖那一份（互动量 300，和表里的整理时互动数一样）：按这一轮的评论数重记基线，
        不拿旧帖的 150 条当基线。"""
        f = self.settings.fields
        cells = self._big_old_post(**{F.collation_source: "曝光量：9000；阅读量：800；互动量：300",
                                      F.collation_comments: 150, F.collation_interactions: 300,
                                      F.collation_status: "已整理"})
        report = self._run([self._row(cells)], self._fresh(5), collation_ready=True)
        fields = report.outcomes[0].fields
        self.assertEqual((fields[f.collation_comments], fields[f.collation_interactions]), (5, 300))
        self.assertNotIn(f.collation_status, fields)                           # 还是已整理，不重写

    def test_the_new_posts_own_two_strikes_still_convict(self):
        """重发后第一次查不到 → 第 1 击（疑似受限）；1 小时后再查不到 → 第 2 击判已失效。旧帖的 3 次不算进去。"""
        f = self.settings.fields
        cells = self._big_old_post(**{F.traffic_status: ["大爆", "已复盘"], F.refresh_status: STATUS_GONE,
                                      F.consecutive_failures: 3})
        first = self._run([self._row(cells)], [err(200, 1003, "未找到对应内容")]).outcomes[0]
        self.assertEqual(first.fields[f.consecutive_failures], 1)
        self.assertEqual(first.fields[f.traffic_status], ["已复盘", "疑似受限"])
        later = RUN_NOW + timedelta(hours=1, minutes=5)
        row = self._row({**cells, **first.fields}, now=later)
        self.assertTrue(row.old_post_measured)
        self.assertEqual((row.consecutive_failures, row.current_tags), (1, ["已复盘", "疑似受限"]))
        self.assertTrue(row.is_due(self.settings, later))
        second = self._run([row], [err(200, 1003, "未找到对应内容")], at=later).outcomes[0]
        self.assertEqual(second.status, STATUS_GONE)
        self.assertEqual(second.fields[f.consecutive_failures], 2)
        self.assertEqual(second.fields[f.traffic_status], ["已复盘", "待确认"])

    # —— 两击之间夹一轮刷新失败（Codex 意见 1）——

    BLIP = transport.Response(0, "", "网络错误：timed out")

    def test_a_refresh_failure_between_the_new_posts_strikes_does_not_restart_the_count(self):
        """第 1 轮查不到（非权威）→ 第 1 击 + 疑似受限；第 2 轮超时 → 刷新失败，计数和疑似受限不动；
        第 3 轮读表：第 1 击和疑似受限还在（1 小时后的复查也还在），再查不到就是第 2 击判已失效，不是又从第 1 击算起。"""
        f = self.settings.fields
        cells = self._big_old_post(**{F.traffic_status: ["大爆", "已复盘"], F.refresh_status: STATUS_GONE,
                                      F.consecutive_failures: 3})
        first = self._run([self._row(cells)], [err(200, 1003, "未找到对应内容")]).outcomes[0]
        self.assertEqual((first.status, first.fields[f.consecutive_failures]), (STATUS_OK, 1))
        self.assertEqual(first.fields[f.traffic_status], ["已复盘", "疑似受限"])
        table = {**cells, **first.fields}

        later = RUN_NOW + timedelta(hours=1, minutes=5)
        second = self._run([self._row(table, now=later)], [self.BLIP] * 3, at=later).outcomes[0]
        self.assertEqual(second.status, STATUS_FAILED)
        for column in (f.consecutive_failures, f.traffic_status, f.count_observed_at):
            self.assertNotIn(column, second.fields, column)
        table = {**table, **second.fields}

        third_at = later + timedelta(hours=1, minutes=5)
        row = self._row(table, now=third_at)
        self.assertTrue(row.old_post_measured)
        self.assertFalse(row.old_post_strikes)
        self.assertEqual((row.consecutive_failures, row.refresh_status, row.current_tags),
                         (1, STATUS_FAILED, ["已复盘", "疑似受限"]))
        self.assertTrue(row.has_suspect_recheck_pending(self.settings))
        third = self._run([row], [err(200, 1003, "未找到对应内容")], at=third_at).outcomes[0]
        self.assertEqual(third.status, STATUS_GONE)
        self.assertEqual(third.fields[f.consecutive_failures], 2)
        self.assertEqual(third.fields[f.traffic_status], ["已复盘", "待确认"])

    def test_a_failed_first_round_writes_the_old_posts_strikes_off(self):
        """旧帖判了已失效（连续失败 2 次、待确认）；重发后第一轮超时：刷新失败那一轮也把「连续失败次数」写成 0，
        流量状态照旧不碰。写回以后的表再读：还是旧帖的失效记录（old_post_strikes），待确认读的时候拿掉、巡查状态空着。"""
        f = self.settings.fields
        cells = self._big_old_post(**{F.traffic_status: ["大爆", "待确认", "已复盘"],
                                      F.refresh_status: STATUS_GONE, F.consecutive_failures: 2})
        row = self._row(cells)
        self.assertTrue(row.old_post_strikes)
        report = self._run([row], [self.BLIP] * 3)
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, STATUS_FAILED)
        self.assertEqual(outcome.fields[f.consecutive_failures], 0)
        self.assertNotIn(f.traffic_status, outcome.fields)
        written = self._written(report, cells)
        self.assertEqual(written[f.consecutive_failures], 0)
        later = RUN_NOW + timedelta(hours=1)
        again = self._row({**cells, **written}, now=later)
        self.assertTrue(again.old_post_measured)
        self.assertTrue(again.old_post_strikes)
        self.assertEqual((again.consecutive_failures, again.refresh_status), (0, ""))
        self.assertEqual(again.current_tags, ["已复盘"])
        self.assertEqual(again.old_post_tags, ["大爆", "待确认"])

    def test_the_breaker_keeps_the_written_off_count(self):
        """熔断只撤标签和定罪结论，不撤计数和时间戳：刷新失败那一轮写的 0 留着。"""
        f = self.settings.fields
        cells = self._big_old_post(**{F.refresh_status: STATUS_GONE, F.consecutive_failures: 2})
        report = self._run([self._row(cells)], [self.BLIP] * 3)
        runner._void_gone_writes(report, self.settings, 3, 3)
        self.assertEqual(report.outcomes[0].fields[f.consecutive_failures], 0)

    def test_writing_off_old_strikes_leaves_other_outcomes_alone(self):
        """不碰的三样：没重发的行刷新失败照旧不写计数；一个字都不写的结果（运行被终止）照旧不写；
        查不到的路径用它自己算的那一击（1），不改成 0。"""
        f = self.settings.fields
        plain = {F.publish_time: ms(RUN_NOW - timedelta(days=2)),
                 F.count_observed_at: ms(RUN_NOW - timedelta(hours=9)),
                 F.last_updated: ms(RUN_NOW - timedelta(hours=9)),
                 F.comment_count: 40, F.refresh_status: STATUS_OK, F.consecutive_failures: 1,
                 F.traffic_status: ["疑似受限"]}
        row = self._row(plain)
        self.assertFalse(row.old_post_measured)
        failed = self._run([row], [self.BLIP] * 3).outcomes[0]
        self.assertEqual(failed.status, STATUS_FAILED)
        self.assertNotIn(f.consecutive_failures, failed.fields)

        old = self._big_old_post(**{F.refresh_status: STATUS_GONE, F.consecutive_failures: 2})
        stop = threading.Event()
        stop.set()
        deferred = self._run([self._row(old)], [], stop=stop).outcomes[0]
        self.assertEqual((deferred.status, deferred.fields), (runner.STATUS_DEFERRED, {}))

        gone = self._run([self._row(old)], [err(200, 1003, "未找到对应内容")]).outcomes[0]
        self.assertEqual(gone.fields[f.consecutive_failures], 1)

    def test_the_hook_only_fills_a_count_nobody_wrote(self):
        """_clear_old_post_strikes 本身：只给读成旧帖失效记录、要写回、又没写计数的结果补 0。"""
        f = self.settings.fields
        old = self._row(self._big_old_post(**{F.consecutive_failures: 2}))
        plain = self._row({F.publish_time: ms(RUN_NOW - timedelta(days=2)),
                           F.count_observed_at: ms(RUN_NOW - timedelta(hours=9)), F.consecutive_failures: 1})
        self.assertEqual((old.old_post_strikes, plain.old_post_strikes), (True, False))

        def outcome(fields):
            return runner.Outcome("rec1", STATUS_FAILED, dict(fields), "", 0)

        cases = [(old, {f.refresh_status: STATUS_FAILED}, {f.refresh_status: STATUS_FAILED,
                                                           f.consecutive_failures: 0}),
                 (old, {}, {}),
                 (old, {f.consecutive_failures: 1}, {f.consecutive_failures: 1}),
                 (plain, {f.refresh_status: STATUS_FAILED}, {f.refresh_status: STATUS_FAILED})]
        for row, fields, expected in cases:
            result = runner._clear_old_post_strikes(row, outcome(fields), self.settings)
            self.assertEqual(result.fields, expected, (row.record_id, fields))

    # —— 撤旧标签那一列没写成：评论数观测时间也不写（Codex 意见 2）——

    def test_the_observed_time_waits_for_the_tag_column(self):
        """第一次查到新帖、写回前重读流量状态失败：流量状态、限流前评论数、评论数观测时间都不写（评论数、上次评论数 0 照写）。
        写回以后的表再读还是重发行，旧档位和疑似限流照样拿掉；下一轮重读成功，撤旧标签和观测时间一起写。"""
        f = self.settings.fields
        cells = self._big_old_post()
        report = self._run([self._row(cells)], self._fresh(5), throttle_ready=True)
        self.assertEqual(report.outcomes[0].tag_plan.coupled, [f.throttle_baseline, f.count_observed_at])
        failing = _Table({}, fail=True)
        runner.write_back(failing, report)
        written = failing.updates[0]["fields"]
        for column in (f.traffic_status, f.throttle_baseline, f.count_observed_at):
            self.assertNotIn(column, written, column)
        self.assertEqual((written[f.comment_count], written[f.previous_comment_count]), (5, 0))

        later = RUN_NOW + timedelta(hours=1)
        table = {**cells, **written}
        row = self._row(table, now=later)
        self.assertTrue(row.old_post_measured)
        self.assertEqual((row.previous_comment_count, row.old_post_count), (None, 5))
        self.assertEqual(row.current_tags, ["已复盘"])
        self.assertEqual(row.old_post_tags, ["大爆", "疑似限流"])
        self.assertEqual((row.throttle_baseline, row.old_post_throttle), (None, 160))

        report = self._run([row], self._fresh(7), throttle_ready=True, at=later)
        written = self._written(report, table)
        self.assertEqual(written[f.traffic_status], ["已复盘", "观察中"])
        self.assertEqual(written[f.throttle_baseline], 0)
        self.assertEqual(written[f.count_observed_at], 1787317320000)          # 08-21 13:02 UTC
        self.assertEqual((written[f.comment_count], written[f.previous_comment_count]), (7, 0))
        self.assertFalse(self._row({**table, **written}, now=later + timedelta(hours=1)).old_post_measured)

    def test_a_reposted_row_with_nothing_to_retract_writes_its_observed_time(self):
        """旧帖没留下机器标签（只有人工标签、限流前评论数是 0）：没有要撤的，观测时间不用跟着流量状态那一列走，
        重读失败也照写；诊断那一句照样补。下一轮就按新帖自己的评论数比了。"""
        f = self.settings.fields
        cells = self._big_old_post(**{F.traffic_status: ["已复盘"], F.throttle_baseline: 0})
        report = self._run([self._row(cells)], self._fresh(5), throttle_ready=True)
        self.assertEqual(report.outcomes[0].tag_plan.retract, [])
        self.assertEqual(report.outcomes[0].tag_plan.coupled, [])
        failing = _Table({}, fail=True)
        runner.write_back(failing, report)
        written = failing.updates[0]["fields"]
        self.assertNotIn(f.traffic_status, written)
        self.assertEqual(written[f.count_observed_at], 1787313720000)
        self.assertIn(self.NOTE, written[f.failure_reason])
        row = self._row({**cells, **written}, now=RUN_NOW + timedelta(hours=1))
        self.assertFalse(row.old_post_measured)
        self.assertEqual(row.previous_comment_count, 5)

    def _plain(self) -> dict:
        """对照：没重发、发布 3 小时、表里还没有档位的行，这一轮会写「观察中」。"""
        return {F.publish_time: ms(RUN_NOW - timedelta(hours=3)),
                F.count_observed_at: ms(RUN_NOW - timedelta(hours=1)),
                F.last_updated: ms(RUN_NOW - timedelta(hours=1)),
                F.comment_count: 2, F.traffic_status: ["已复盘"]}

    def test_the_breaker_drops_the_observed_time_of_a_reposted_row_only(self):
        """熔断作废流量状态：重发行的评论数观测时间跟着撤；没重发的行照旧留着自己的观测时间。"""
        f = self.settings.fields
        reposted = self._run([self._row(self._big_old_post())], self._fresh(5), throttle_ready=True)
        plain = self._run([self._row(self._plain())], self._fresh(5), throttle_ready=True)
        self.assertEqual(plain.outcomes[0].fields[f.traffic_status], ["已复盘", "观察中"])
        for report in (reposted, plain):
            runner._void_gone_writes(report, self.settings, 3, 3)
        self.assertNotIn(f.traffic_status, reposted.outcomes[0].fields)
        self.assertNotIn(f.count_observed_at, reposted.outcomes[0].fields)
        self.assertNotIn(f.throttle_baseline, reposted.outcomes[0].fields)
        self.assertEqual(reposted.outcomes[0].fields[f.comment_count], 5)
        self.assertNotIn(f.traffic_status, plain.outcomes[0].fields)
        self.assertEqual(plain.outcomes[0].fields[f.count_observed_at], 1787313720000)

    def test_a_mistyped_tag_column_holds_back_the_observed_time_of_a_reposted_row(self):
        """「流量状态」建成了单选（写回按类型挡下）：重发行的评论数观测时间也不写；没重发的行照写。"""
        f = self.settings.fields
        types = {f.traffic_status: 3}
        reposted = self._run([self._row(self._big_old_post())], self._fresh(5), throttle_ready=True)
        written = self._written(reposted, self._big_old_post(), field_types=types, mistyped_fields=set())
        self.assertNotIn(f.traffic_status, written)
        self.assertNotIn(f.count_observed_at, written)
        self.assertEqual(written[f.comment_count], 5)
        plain = self._run([self._row(self._plain())], self._fresh(5), throttle_ready=True)
        written = self._written(plain, self._plain(), field_types=types, mistyped_fields=set())
        self.assertNotIn(f.traffic_status, written)
        self.assertEqual(written[f.count_observed_at], 1787313720000)

    def test_a_row_that_was_not_reposted_couples_nothing_new(self):
        """没重发的行：coupled 照旧（这里没有限流那一格要跟，是空的），评论数观测时间照旧和评论数一起写。"""
        f = self.settings.fields
        report = self._run([self._row(self._plain())], self._fresh(5), throttle_ready=True)
        self.assertEqual(report.outcomes[0].tag_plan.coupled, [])
        written = self._written(report, self._plain())
        self.assertEqual(written[f.traffic_status], ["已复盘", "观察中"])
        self.assertEqual((written[f.comment_count], written[f.count_observed_at]), (5, 1787313720000))


    # —— 通道看不到置顶：评论数观测时间等着「置顶状态」那一列（Codex 意见 3）——

    PIN_LATER = "；置顶状态这一轮看不到，等能看置顶的一轮按新帖写"

    def _run_untrusted(self, rows, responses, *, at: datetime = RUN_NOW, **kwargs):
        """固件走的通道（SocialDataX 形状）不报可信的置顶：不包 trusted_channel()，置顶判不了。"""
        return self.run_with(responses, rows, clock=lambda: at + timedelta(minutes=2), **kwargs)

    def _untrusted_first_round(self):
        """旧帖置顶成功的重发行，第一轮落在看不到置顶的通道上；返回写回以后的表和那一轮写进去的列。"""
        cells = self._big_old_post()
        report = self._run_untrusted([self._row(cells)], self._fresh(5, pinned=True), throttle_ready=True)
        return cells, report, self._written(report, cells)

    def test_an_untrusted_first_round_holds_the_observed_time_for_the_pin(self):
        """第一轮通道看不到置顶：置顶状态和评论数观测时间都不写（评论数、上次评论数 0、撤旧标签照写），
        诊断补半句、不说哪一格写没写；写回以后的表再读还是重发行，置顶状态照样读成空着。"""
        f = self.settings.fields
        cells, report, written = self._untrusted_first_round()
        self.assertEqual(report.outcomes[0].follows, {f.count_observed_at: (f.comment_count, f.pinned_status)})
        self.assertNotIn(f.pinned_status, written)
        self.assertNotIn(f.count_observed_at, written)
        self.assertEqual((written[f.comment_count], written[f.previous_comment_count]), (5, 0))
        self.assertEqual(written[f.traffic_status], ["已复盘", "观察中"])
        self.assertIn(self.NOTE + self.PIN_LATER, written[f.failure_reason])
        row = self._row({**cells, **written}, now=RUN_NOW + timedelta(hours=1))
        self.assertTrue(row.old_post_measured)
        self.assertEqual((row.pin_status, row.old_post_pin), ("", "置顶成功"))

    def test_the_next_trusted_round_without_a_pin_writes_no_pin_not_lost(self):
        """接上一轮：下一轮能看置顶、没有置顶 → 写「无置顶」（不是「置顶掉了」），观测时间一起写；之后不再是重发行。"""
        f = self.settings.fields
        cells, _, written = self._untrusted_first_round()
        later = RUN_NOW + timedelta(hours=1)
        table = {**cells, **written}
        report = self._run([self._row(table, now=later)], self._fresh(7), throttle_ready=True, at=later)
        written = self._written(report, table)
        self.assertEqual(written[f.pinned_status], "无置顶")
        self.assertEqual(written[f.count_observed_at], 1787317320000)          # 08-21 13:02 UTC
        self.assertNotIn(self.PIN_LATER, written[f.failure_reason])
        row = self._row({**table, **written}, now=later + timedelta(hours=1))
        self.assertFalse(row.old_post_measured)
        self.assertEqual(row.pin_status, "无置顶")

    def test_the_next_trusted_round_with_a_pin_writes_pinned(self):
        f = self.settings.fields
        cells, _, written = self._untrusted_first_round()
        later = RUN_NOW + timedelta(hours=1)
        table = {**cells, **written}
        report = self._run([self._row(table, now=later)], self._fresh(7, pinned=True), throttle_ready=True,
                           at=later)
        written = self._written(report, table)
        self.assertEqual(written[f.pinned_status], "置顶成功")
        self.assertEqual(written[f.count_observed_at], 1787317320000)          # 08-21 13:02 UTC

    def test_a_missing_pin_option_holds_the_observed_time_too(self):
        """能看置顶，但「置顶状态」里还没建「无置顶」：这一列写不进，观测时间也等着。"""
        f = self.settings.fields
        cells = self._big_old_post()
        report = self._run([self._row(cells)], self._fresh(5), throttle_ready=True,
                           pin_status_options=["置顶成功", "置顶掉了"])
        written = self._written(report, cells)
        self.assertNotIn(f.pinned_status, written)
        self.assertNotIn(f.count_observed_at, written)
        self.assertNotIn(self.PIN_LATER, written[f.failure_reason])

    def test_a_mistyped_pin_column_holds_back_the_observed_time_of_a_reposted_row_only(self):
        """「置顶状态」建成了多选（写回按类型挡下）：旧帖有置顶状态的重发行，观测时间跟着不写；
        没重发的行观测时间照旧只跟着评论数。"""
        f = self.settings.fields
        types = {f.pinned_status: 4}
        cells = self._big_old_post()
        reposted = self._run([self._row(cells)], self._fresh(5), throttle_ready=True)
        written = self._written(reposted, cells, field_types=types, mistyped_fields=set())
        self.assertNotIn(f.pinned_status, written)
        self.assertNotIn(f.count_observed_at, written)
        self.assertEqual(written[f.comment_count], 5)
        plain_cells = {**self._plain(), F.pinned_status: "置顶成功"}
        plain = self._run([self._row(plain_cells)], self._fresh(5), throttle_ready=True)
        self.assertEqual(plain.outcomes[0].follows, {f.count_observed_at: (f.comment_count,)})
        written = self._written(plain, plain_cells, field_types=types, mistyped_fields=set())
        self.assertNotIn(f.pinned_status, written)
        self.assertEqual(written[f.count_observed_at], 1787313720000)

    def test_a_reposted_row_with_no_old_pin_writes_its_observed_time(self):
        """旧帖的置顶状态本来就空着：没有要等的，看不到置顶的通道上观测时间也照写。"""
        f = self.settings.fields
        cells = self._big_old_post(**{F.pinned_status: ""})
        report = self._run_untrusted([self._row(cells)], self._fresh(5), throttle_ready=True)
        self.assertEqual(report.outcomes[0].follows, {f.count_observed_at: (f.comment_count,)})
        written = self._written(report, cells)
        self.assertNotIn(f.pinned_status, written)
        self.assertEqual(written[f.count_observed_at], 1787313720000)
        self.assertNotIn(self.PIN_LATER, written[f.failure_reason])

    def test_a_reposted_row_whose_old_pin_was_never_pinned_writes_its_observed_time(self):
        """旧帖的置顶状态是「无置顶」：读回来也不会被写成「置顶掉了」（没置顶过），不用等，观测时间照写。"""
        f = self.settings.fields
        cells = self._big_old_post(**{F.pinned_status: "无置顶"})
        report = self._run_untrusted([self._row(cells)], self._fresh(5), throttle_ready=True)
        self.assertEqual(report.outcomes[0].follows, {f.count_observed_at: (f.comment_count,)})
        written = self._written(report, cells)
        self.assertNotIn(f.pinned_status, written)
        self.assertEqual(written[f.count_observed_at], 1787313720000)
        self.assertNotIn(self.PIN_LATER, written[f.failure_reason])

    def test_a_douyin_reposted_row_does_not_wait_for_its_hand_filled_pin(self):
        """抖音行的置顶状态是人填的、机器从来不写：重发行观测时间照写，不等这一列。"""
        f = self.settings.fields
        cells = {F.link: "https://www.douyin.com/video/7123456789012345678",
                 **self._big_old_post(**{F.traffic_status: ["已复盘"], F.throttle_baseline: 0})}
        row = runner.row_from_record({"record_id": "d1", "fields": cells}, self.settings, now=RUN_NOW)
        self.assertTrue(row.old_post_measured)
        self.assertEqual(row.old_post_pin, "置顶成功")
        page = {"items": [], "comment_count": 5, "points": {"cost": 10, "balance": 1}}
        report = self._run([row], [sse(page), sse({"comment_count": 5, "points": {"cost": 10, "balance": 1}})])
        self.assertEqual(report.outcomes[0].follows, {f.count_observed_at: (f.comment_count,)})
        written = self._written(report, cells)
        self.assertNotIn(f.pinned_status, written)
        self.assertEqual(written[f.comment_count], 5)
        self.assertEqual(written[f.count_observed_at], 1787313720000)
        self.assertNotIn(self.PIN_LATER, written[f.failure_reason])


# ---------------------------------------------------------------- 读侧：第一次巡查之前

# 策略面板的「此刻」是北京 12-08 14:00。两行都是北京 12-08 发的（这一篇最早可能存在的时刻 = 北京 12-08 0 点）。
TODAY = 1796659200000            # 北京 12-08 00:00
OLD_SEEN = 1796652000000         # 北京 12-07 22:00：旧帖最后一次量评论数（重发前）
NEW_SEEN = 1796695200000         # 北京 12-08 10:00：对照组，新帖发出来以后量的


def _project(seen: int):
    """两行：p1 大爆 + 置顶掉了、150 条；p2 爆贴 + 无置顶、90 条。seen = 这两个评论数是哪一刻量的。"""
    records = []
    for record_id, link, count, tags, pin, persona in (
            ("p1", xhs(1), 150, ("大爆", "已复盘"), "置顶掉了", "S-1001"),
            ("p2", xhs(2), 90, ("爆贴",), "无置顶", "S-1002")):
        record = full(record_id, link, comments=count, tags=tags, pin=pin, persona=persona,
                      cells={F.publish_time: TODAY, F.count_observed_at: seen, F.last_updated: seen,
                             F.previous_comment_count: 120, "方向": "流量-话题甲"})
        del record["fields"][F.surge_time]
        records.append(record)
    return snap(records, label="DEMO_phase2", table_id="tblP2")


class TestReadersBeforeTheFirstCheck(unittest.TestCase):
    def test_the_report_rows_have_no_count_tier_or_pin(self):
        rows = _project(OLD_SEEN).report_rows
        self.assertEqual([(r.record_id, r.comment_count, r.previous_count, r.tags, r.pin_status,
                           r.observed_ms, r.old_post_measured) for r in rows],
                         [("p1", None, None, ["已复盘"], "", 1796652000000, True),
                          ("p2", None, None, [], "", 1796652000000, True)])

    def test_strategy_list_one_does_not_count_it_hot_or_pin_lost(self):
        board = build(_project(OLD_SEEN))
        (line,) = board.projects
        self.assertEqual((line.hot, line.pin_lost, line.no_pin), (0, 0, 0))
        self.assertEqual((board.live, board.archived), ([], []))

    def test_directions_board_and_daily_report_count_no_hot_posts(self):
        project = _project(OLD_SEEN)
        board = build(project)
        result = directions.build(summary.Overview(projects=[project], generated_at=NOW), Settings(),
                                  board.projects, None, now_ms=NOW_MS)
        (block,) = result.projects
        self.assertEqual([(t.name, t.posts, t.hot) for t in block.tallies], [("流量-话题甲", 2, 0)])
        self.assertEqual([(p.record_id, p.hot, p.super_hot) for p in board_mod.posts_of(project, Settings())],
                         [("p1", False, False), ("p2", False, False)])
        counts = summary.report_flags(project, Settings())["counts"]
        self.assertEqual((counts["hot"], counts["super_hot"], counts["pin_lost"], counts["no_pin"]),
                         (0, 0, 0, 0))

    def test_new_post_list_and_rising_block_say_there_is_no_count_yet(self):
        board = build(_project(OLD_SEEN))
        self.assertEqual([(r.record_id, r.comment_count, r.previous_count, r.delta, r.to_line, r.tier, r.hot)
                          for r in board.new_posts],
                         [("p1", None, None, None, None, "", False), ("p2", None, None, None, None, "", False)])
        self.assertEqual([panel_view._seen_count(r, board.as_of_ms, 8) for r in board.new_posts],
                         ["<span class=muted>—</span>"] * 2)
        self.assertEqual(panel_view._strat_decide(board, Settings()),
                         "<p class=strat-decide>今天要你定的：近 72 小时的新帖里暂时没查到在起量或离线不到 20 条的，"
                         "<span class=bad>但这不是结论：2 篇新帖还没有评论数。</span></p>")
        (block,) = rising.build(board, Settings(), None, now_ms=board.as_of_ms).projects
        self.assertEqual(block.caveats, ["2 篇新帖还没有评论数"])
        self.assertTrue(all(rising._what(r, board.as_of_ms).endswith("评论数还没有") for r in board.new_posts))

    def test_the_same_rows_without_a_repost_count_as_before(self):
        """对照：评论数是新帖发出来以后量的 → 两篇都算爆，一篇置顶掉了、一篇爆了没置顶。"""
        project = _project(NEW_SEEN)
        board = build(project)
        (line,) = board.projects
        self.assertEqual((line.hot, line.pin_lost, line.no_pin), (2, 1, 1))
        self.assertEqual([r.record_id for r in board.live], ["p1", "p2"])
        counts = summary.report_flags(project, Settings())["counts"]
        self.assertEqual((counts["hot"], counts["super_hot"], counts["pin_lost"], counts["no_pin"]),
                         (1, 1, 1, 1))
        self.assertEqual([(r.record_id, r.comment_count, r.previous_count) for r in board.new_posts],
                         [("p1", 150, 120), ("p2", 90, 120)])

    def test_the_flag_is_not_in_any_json(self):
        """只读标记，这次不上页面、不扩接口（页头那句留给收尾 PR-5）。"""
        project = _project(OLD_SEEN)
        board = build(project)
        result = directions.build(summary.Overview(projects=[project], generated_at=NOW), Settings(),
                                  board.projects, None, now_ms=NOW_MS)
        payloads = [strategy.board_json(board),
                    rising.as_json(rising.build(board, Settings(), None, now_ms=board.as_of_ms)),
                    [directions.project_json(p) for p in result.projects],
                    [board_mod.post_json(p) for p in board_mod.posts_of(project, Settings())]]
        for payload in payloads:
            self.assertNotIn("old_post", json.dumps(payload, ensure_ascii=False, default=str))


if __name__ == "__main__":
    unittest.main()
