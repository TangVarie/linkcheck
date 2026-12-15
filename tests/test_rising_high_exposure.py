"""策略面板块① 高曝光低评论卡片与页首两条确定性行动提示（2026-12-15 加）。

全是编的数据（沿用 tests/test_rising.py 的 DEMO_phase2 / S-1001 / 流量-话题甲 / 产品-话题乙，时钟钉死）。
钉的几件事：
* ProjectRising.high_exposure：从 valid_rows 里筛既不在冒头、也不在快到线、曝光读数 >= 1000 的帖；
  按曝光从高到低、评论数从多到少、record_id 排；排除不可靠评论观测的帖；1000 本身算；
* cards()：有 high_exposure 才追加「高曝光低评论（近 3 天曝光 ≥ 1000、评论未到快到线）」卡片，最多 5 篇，
  多的写「另 k 篇见明细」；每行：素人编号 · 曝光 N · c 条评论 · 第 d 天 · 方向；带表里这一行 / 看帖子链接；
* /api/strategy 的 project_json 多一个可选键 high_exposure_count；
* 页首「今天要你定的」两条提示：高曝光 N 篇；块④非产品方向本期 posts >= 10 且 hot == 0（不满 10 不触发）。
"""

import dataclasses
import re
import unittest

from xhsearch import panel_view, rising, strategy
from xhsearch.config import Settings

import tests.test_rising as rt


def exposed(row, exposure, *, screenshot=False):
    return dataclasses.replace(row, exposure=float(exposure), screenshot=screenshot)


def text_of(html: str) -> str:
    html = re.sub(r"<style>.*?</style>|<script>.*?</script>", "", html, flags=re.S)
    return re.sub(r"<[^>]+>", "", html)


class TestSelection(unittest.TestCase):
    def test_high_exposure_filter_threshold_and_exclusions(self):
        ok = exposed(rt.row(comments=5, record_id="recHigh"), 1000)
        below = exposed(rt.row(comments=5, record_id="recLow"), 999)
        no_reading = rt.row(comments=5, record_id="recNone")
        shot_only = exposed(rt.row(comments=5, record_id="recShot"), 999, screenshot=True)
        shot_only = dataclasses.replace(shot_only, exposure=None, screenshot=True)
        surging = exposed(rt.surging(comments=5, record_id="recRise"), 5000)
        near = exposed(rt.near(comments=45, record_id="recNear"), 5000)
        bad = dataclasses.replace(exposed(rt.row(comments=5, record_id="recBad"), 5000),
                                  count_status=strategy.COUNT_FAILED)
        project = rt.one(ok, below, no_reading, shot_only, surging, near, bad)
        got = [r.record_id for r in project.high_exposure]
        self.assertEqual(got, ["recHigh"])

    def test_sorted_by_exposure_then_comments_then_record_id(self):
        a = exposed(rt.row(comments=5, record_id="recA"), 1200)
        b = exposed(rt.row(comments=9, record_id="recB"), 1200)
        c = exposed(rt.row(comments=9, record_id="recC"), 1500)
        project = rt.one(a, b, c)
        self.assertEqual([r.record_id for r in project.high_exposure], ["recC", "recB", "recA"])


class TestCard(unittest.TestCase):
    def test_card_title_lines_links_and_more(self):
        rows = [exposed(rt.row(comments=5, record_id=f"recH{i}", age_hours=30), 1100 + i * 50)
                for i in range(6)]
        project = rt.one(*rows)
        cards = rising.cards(project, rt.NOW_MS)
        card = next(c for c in cards if c.title == rising.CARD_HIGH_EXPOSURE.format(
            days=rising.window_days(), min=rising.HIGH_EXPOSURE_MIN))
        self.assertEqual(card.title, "高曝光低评论（近 3 天曝光 ≥ 1000、评论未到快到线）")
        self.assertEqual(len(card.lines), 6)                 # 5 篇 + 另 1 篇见明细
        top = card.lines[0]
        self.assertIn("S-1001", top.main)
        self.assertIn("曝光 1350", top.main)
        self.assertIn("5 条评论", top.main)
        self.assertIn("第 1 天", top.main)
        self.assertIn("「流量-话题甲」", top.main)
        self.assertTrue(top.record_url.startswith("https://"))
        self.assertTrue(top.post_url.startswith("https://"))
        self.assertEqual(card.lines[-1].small, "另 1 篇见明细")
        self.assertEqual([c.main for c in card.lines[:5]],
                         sorted([c.main for c in card.lines[:5]], key=lambda s: -int(s.split("曝光 ")[1].split(" ")[0])))

    def test_no_card_when_empty_and_json_count(self):
        project = rt.one(rt.row(comments=5))
        self.assertEqual(project.high_exposure, [])
        self.assertFalse(any(c.title.startswith("高曝光低评论") for c in rising.cards(project, rt.NOW_MS)))
        self.assertEqual(rising.project_json(project, rt.NOW_MS)["high_exposure_count"], 0)
        hot = rt.one(exposed(rt.row(comments=5, record_id="recX"), 1200))
        self.assertEqual(rising.project_json(hot, rt.NOW_MS)["high_exposure_count"], 1)


class TestHeaderHints(unittest.TestCase):
    def test_high_exposure_hint_only_when_present(self):
        board = rt.board_of([exposed(rt.row(comments=5, record_id="recH"), 1200)])
        html = panel_view._strat_decide(board, Settings())
        self.assertIn("近 3 天有 1 篇曝光过千但评论偏少 → 定加不加评论或二次投流", html)
        plain = rt.board_of([rt.row(comments=5)])
        self.assertNotIn("曝光过千", panel_view._strat_decide(plain, Settings()))

    def test_high_exposure_hint_in_strategy_page(self):
        board = rt.board_of([exposed(rt.row(comments=5, record_id="recH"), 1200)])
        html = panel_view.strategy_page(board=board, error="", fetched_at=rt.NOW.timestamp(),
                                        settings=Settings(), offset_hours=8.0)
        self.assertIn("近 3 天有 1 篇曝光过千但评论偏少 → 定加不加评论或二次投流", text_of(html))

    def test_cold_direction_hint_thresholds(self):
        def decide(tallies):
            board = rt.board_of([rt.row(comments=5)])
            return panel_view._strat_decide(board, Settings(), by_direction=rt.block4(*tallies))

        got = decide([(rt.A, 10, 0)])
        self.assertIn("DEMO_phase2 方向「流量-话题甲」本期已发 10 篇 0 爆 → 定换切口或停发", got)
        self.assertNotIn("换切口", decide([(rt.A, 9, 0)]))
        self.assertNotIn("换切口", decide([(rt.A, 10, 1)]))
        self.assertNotIn("换切口", decide([(rt.B, 12, 0)]))       # 产品方向不触发

    def test_cold_direction_hint_in_strategy_page(self):
        board = rt.board_of([rt.row(comments=5)])
        by_direction = rt.block4((rt.A, 10, 0))
        html = panel_view.strategy_page(board=board, error="", fetched_at=rt.NOW.timestamp(),
                                        settings=Settings(), offset_hours=8.0, by_direction=by_direction)
        self.assertIn("DEMO_phase2 方向「流量-话题甲」本期已发 10 篇 0 爆 → 定换切口或停发", text_of(html))


if __name__ == "__main__":
    unittest.main()
