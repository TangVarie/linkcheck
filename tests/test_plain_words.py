"""12-14 前界面小改（PR-B）：页面上的字说人话、价钱从设置读、手机 390 宽不撑宽。

只钉这次新加的判断：运行历史里日志的名字（sweep / queue、错误名、退出码）不上页面，放进悬停提示；
「上一次读飞书没读成」那句不露错误名；策略面板不报「每行约 ¥… 起」；「看帖子」不折行、下拉框不撑宽。
"""

import re
import types
import unittest
from unittest import mock

from xhsearch import panel_view, providers, railway
from tests.test_strategy_layout import build, page, rec, snap, xhs


def _run(mode="", exit_code=0, error=""):
    table = railway.TableRun(label="DEMO", rows=1, counts={"正常": 1})
    return railway.Run(run_id="1", started_at=100.0, ended_at=160.0, exit_code=exit_code,
                       error=error, tables=[table], mode=mode)


def visible(html: str) -> str:
    """去掉标签和悬停提示，只剩页面上看得见的字。"""
    return re.sub(r"<[^>]+>", "", html)


class TestRunHistory(unittest.TestCase):
    def test_modes_are_plain_words(self):
        for mode, word in (("sweep", "定时检查"), ("queue", "你勾的排队刷新")):
            row = panel_view._run_row(_run(mode=mode), 8.0)
            self.assertIn(f"<td class=nowrap>{word}</td>", row)
            self.assertNotIn(mode, visible(row))

    def test_error_and_exit_code_only_in_the_tooltip(self):
        row = panel_view._run_row(_run(error="KeyError: '评论数'"), 8.0)
        self.assertIn("中途出错停了", visible(row))
        self.assertNotIn("KeyError", visible(row))
        self.assertIn("title='KeyError: &#x27;评论数&#x27;'", row)
        row = panel_view._run_row(_run(exit_code=137), 8.0)
        self.assertIn("没正常结束", visible(row))
        self.assertNotIn("退出码", visible(row))
        self.assertIn("title='退出码 137'", row)

    def test_breaker_chip_has_no_jargon(self):
        self.assertNotIn("熔断", panel_view._BREAKER_CHIP)
        self.assertIn("取不到的太多，提前停了", visible(panel_view._BREAKER_CHIP))


class TestReadFailed(unittest.TestCase):
    def test_says_what_and_what_to_do_without_the_error_name(self):
        note = panel_view._read_failed_note("KeyError: app_token")
        self.assertIn(panel_view.READ_FAILED, note)
        self.assertNotIn("KeyError", visible(note))
        # 团队里没有技术，整套系统只有 owner 一个人维护（12-13 夜）。
        self.assertIn("截图发 owner", note)
        self.assertNotIn("技术", visible(note))
        self.assertIn("title='KeyError: app_token'", note)


class TestRowPrice(unittest.TestCase):
    def test_the_unused_row_price_helper_is_gone(self):
        # 12-13 夜：页面上不报单价以后 _row_yuan 没人用了，删掉（原来那条只钉它跟着 providers 走的测试一起删）。
        self.assertFalse(hasattr(panel_view, "_row_yuan"))

    def test_strategy_page_shows_no_row_price(self):
        # 12-13 交接前（方案 30「不教策略去花钱」）：策略面板不报每行单价，供应商调价也不会冒出来。
        board = build(snap([rec("a", xhs(1), tags=["爆贴"], pin="无置顶", days=2)]))
        fake = types.SimpleNamespace(yuan_per_call=lambda platform, kind: 0.1)
        with mock.patch.object(providers, "get_provider", return_value=fake):
            html = page(board)
        self.assertNotIn("¥0.10", html)
        self.assertNotIn("¥0.07", html)
        self.assertNotIn("每行约", html)


class TestPhoneWidth(unittest.TestCase):
    def test_post_link_is_called_see_post_and_does_not_wrap(self):
        cell = panel_view._post_cell("https://www.xiaohongshu.com/explore/demo")
        self.assertIn(">看帖子</a>", cell)
        self.assertIn("class='act see-post'", cell)
        self.assertIn("a.see-post{white-space:nowrap}", panel_view._STYLE)
        self.assertEqual(panel_view._post_cell("javascript:alert(1)"), "<span class=muted>—</span>")

    def test_select_and_long_names_do_not_push_the_page_wider(self):
        self.assertIn("select{max-width:100%;", panel_view._STYLE)
        picks = re.search(r"\.dl-picks label\{[^}]*\}", panel_view._STYLE).group(0)
        self.assertNotIn("nowrap", picks)
        self.assertIn("max-width:100%", picks)
        self.assertIn("overflow-wrap:anywhere", picks)
        # 流量看板「设置各项目执行期」展开后，表在自己的框里横滑，不把整页撑宽。
        self.assertIn("#bdPeriods{max-width:100%;overflow-x:auto}", panel_view._STYLE)


if __name__ == "__main__":
    unittest.main()
