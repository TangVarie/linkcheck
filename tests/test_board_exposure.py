"""数据大库 /data 的曝光量读数、排序、筛选与导出（2026-12-15 加）。

全是编的数据：项目叫「项目A / 项目B」，素人编号 S-1001，曝光读数是截图读数（ReportRow.exposure / screenshot）。
钉的几件事：
* Post 聚合：代表行有曝光读数用它的、没有取同帖其它行里非空的最大值；screenshot 任一行有就算有；读数四舍五入取整；
* emin / emax 是闭区间（>= / <=），设了就只看有曝光读数的帖；没截图读数的帖不出现；
* sort=exposure 按曝光量从高到低，没读数的排最后；同曝光按评论数、发布时间从新到旧；
* parse_query / query_params 互逆，非法值记进 problems；
* 导出 CSV 末尾追加 曝光量 列（没有读数留空），看板 CSV 同样带；
* /data 页面：排序下拉、曝光量 ≥/≤ 输入框、近 3 天高曝光低评论快捷筛选、每行曝光读数（截图没读出 / —）。
"""

import csv
import io
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from xhsearch import board, panel_view, summary
from xhsearch.config import Settings

from tests.test_board import NOW_MS, overview, project, row


def exp_row(record_id, n, exposure=None, *, screenshot=False, **kw):
    item = row(record_id, n, **kw)
    item.exposure = exposure
    item.screenshot = screenshot
    return item


def search(**params):
    query, problems = board.parse_query({k: [str(v)] for k, v in params.items()})
    ov = overview(project([
        exp_row("low", 1, 999.0, publish=1_700_000_000_000, comments=30),
        exp_row("edge", 2, 1000.0, publish=1_700_000_100_000, comments=10),
        exp_row("high", 3, 1800.0, publish=1_700_000_200_000, comments=10),
        exp_row("same_a", 4, 1800.0, publish=1_700_000_050_000, comments=20),
        exp_row("none_shot", 5, None, screenshot=True, comments=99),
        exp_row("none_blank", 6, None, comments=99),
    ]))
    found = board.search(ov, Settings(), query, now_ms=NOW_MS)
    return [p.record_id for p in found.posts], found, problems


class TestPostExposure(unittest.TestCase):
    def test_posts_of_prefers_rep_then_max_other_and_rounds(self):
        ov = project([
            row("old", 1, checked=1_700_000_000_000),
            exp_row("new", 1, None, screenshot=True, checked=1_700_000_100_000),
            exp_row("old2", 2, 800.4, checked=1_700_000_000_000),
            exp_row("new2", 2, 1200.6, checked=1_700_000_100_000),
        ])
        # old2/new2：代表行（new2）有读数 1200.6 → 四舍五入 1201
        # old/new：代表行（new）没有读数 → 取同帖 old 行？这里 old 没有读数，只有 new 的 screenshot
        posts = {p.post_key: p for p in board.posts_of(ov, Settings())}
        self.assertEqual((posts["xhs:2"].exposure, posts["xhs:2"].screenshot), (1201, False))
        self.assertEqual((posts["xhs:1"].exposure, posts["xhs:1"].screenshot), (None, True))

    def test_rep_none_falls_back_to_max_non_null_of_chosen_rows(self):
        ov = project([
            exp_row("r_old", 1, 900.2, checked=1_700_000_000_000),
            exp_row("r_new", 1, None, screenshot=True, checked=1_700_000_100_000),
            exp_row("r_new2", 1, 1500.0, checked=1_700_000_100_000),
        ])
        (post,) = board.posts_of(ov, Settings())
        self.assertEqual(post.record_id, "r_new")       # 显示的值取最近检查的那一行
        self.assertEqual(post.exposure, 1500)           # 代表行没读数 → 同帖非空最大值
        self.assertTrue(post.screenshot)

    def test_conversion_failure_posts_are_empty(self):
        broken = project([exp_row("r1", 1, 1200.0)])
        broken.error = "读表失败"
        self.assertEqual(board.posts_of(broken, Settings()), [])


class TestQueryExposure(unittest.TestCase):
    def test_emin_emax_are_inclusive_and_drop_posts_without_exposure(self):
        ids, _, problems = search(emin=1000)
        self.assertEqual(set(ids), {"edge", "high", "same_a"})
        self.assertEqual(problems, [])
        ids, _, _ = search(emin=1000, emax=1000)
        self.assertEqual(ids, ["edge"])
        ids, _, _ = search(emax=1000)
        self.assertEqual(set(ids), {"low", "edge"})

    def test_bad_exposure_bounds_are_reported_not_guessed(self):
        _, _, problems = search(emin="abc")
        self.assertEqual(len(problems), 1)
        self.assertIn("曝光量", problems[0])
        _, _, problems = search(emax="-5")
        self.assertEqual(len(problems), 1)
        _, _, problems = search(emin="1000000001")
        self.assertEqual(len(problems), 1)

    def test_sort_exposure_desc_with_ties_and_missing_last(self):
        ids, _, _ = search(sort="exposure")
        self.assertEqual(ids, ["same_a", "high", "edge", "low", "none_shot", "none_blank"])
        # 同曝光（1800）：评论数多的在前；评论数也一样时发布时间新的在前（high 比 same_a 新但评论少）
        ids, _, _ = search(sort="exposure", cmin=9)
        self.assertEqual(ids[:2], ["same_a", "high"])

    def test_params_round_trip(self):
        query, problems = board.parse_query({"t": ["tblA"], "days": ["3"], "emin": ["1000"],
                                             "emax": ["5000"], "cmax": ["19"], "sort": ["exposure"]})
        self.assertEqual(problems, [])
        self.assertEqual((query.emin, query.emax, query.cmax, query.sort), (1000, 5000, 19, "exposure"))
        again, problems = board.parse_query(parse_qs(urlparse(
            "/data?" + board.urlencode(board.query_params(query))).query))
        self.assertEqual((again, problems), (query, []))

    def test_csv_appends_exposure_and_keeps_empty_when_missing(self):
        self.assertEqual(board.CSV_HEAD[-1], "曝光量")
        _, found, _ = search(sort="exposure")
        text = board.data_csv(found.posts)
        rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
        self.assertEqual(rows[0][-1], "曝光量")
        self.assertEqual([r[-1] for r in rows[1:]], ["1800", "1800", "1000", "999", "", ""])

    def test_board_csv_also_has_exposure(self):
        result = board.build(overview(project([exp_row("a", 1, 2500.0, tags=["爆贴"])])), Settings(),
                             board.BoardQuery(days=None), now_ms=NOW_MS)
        text = board.board_csv(result, Settings())
        rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
        self.assertEqual(rows[0][-1], "曝光量")
        self.assertEqual(rows[1][-1], "2500")


class TestDataPageExposure(unittest.TestCase):
    def test_form_quick_chip_and_rows(self):
        query, problems = board.parse_query({})
        ov = overview(project([
            exp_row("a", 1, 1800.0, checked=1_700_000_000_000),
            exp_row("b", 2, None, screenshot=True),
            exp_row("c", 3, None),
        ]))
        found = board.search(ov, Settings(), query, now_ms=NOW_MS)
        with patch.object(panel_view, "datetime") as dt:
            dt.now.return_value = __import__("datetime").datetime(2026, 12, 8, 6, 0, tzinfo=__import__("datetime").timezone.utc)
            html = panel_view.data_page(query=query, problems=problems, found=found, error="",
                                        fetched_at=NOW_MS / 1000, settings=Settings())
        self.assertIn("按曝光量从高到低", html)
        self.assertIn("name=emin", html)
        self.assertIn("name=emax", html)
        self.assertIn("曝光量 ≥", html)
        self.assertIn("曝光量 ≤", html)
        self.assertIn("days=3&amp;emin=1000&amp;cmax=19&amp;sort=exposure", html)
        self.assertIn("近 3 天高曝光低评论", html)
        self.assertIn("1800", html)
        self.assertIn("截图没读出", html)

    def test_form_keeps_chosen_exposure_values(self):
        query, _ = board.parse_query({"emin": ["1000"], "emax": ["5000"]})
        found = board.search(overview(project([exp_row("a", 1, 1800.0)])), Settings(), query, now_ms=NOW_MS)
        html = panel_view.data_page(query=query, problems=[], found=found, error="", fetched_at=1.0,
                                    settings=Settings())
        self.assertIn("name=emin min=0 value='1000'", html)
        self.assertIn("name=emax min=0 value='5000'", html)


if __name__ == "__main__":
    unittest.main()
