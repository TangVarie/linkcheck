"""策略面板 12-10 改版第 1 步（减负，只动页面层）的单测。

全是编的数据（项目A / 项目B、S-1001 这种素人编号），照 tests/test_strategy.py 的造法。

钉的几件事：
* h1 下面第一句是「今天要你定的」：只放策略自己的决定（近 72 小时新帖里在起量、离爆贴线不到 20 条的），
  判法和清单②「为什么在这」同一个；一篇又起量又快到线只算一次（算在起量里）；
* 读不全、判不全、数是旧的，不说「没有」；
* 第二句「要交给执行的」照旧，跳转链接照旧；
* 页面顺序：两句 → 项目 → 清单②新帖 → 搜索可见 → 最下面收起来的「交给执行的」（清单①③④、其他项目、
  原来第一屏那句「只看不改、不花钱」都在里面），默认收起，条上写各几篇；
* 清单②的口径小字收进「怎么算的」，一字不删；
* 跳转链接指着收起来的标题时，页面脚本先把外面那层打开（不发请求）。
"""

import re
import unittest
from datetime import timedelta

from xhsearch import panel_view, summary
from xhsearch.config import Settings

from tests.test_strategy import F, NOW, build, rec, snap, visible_text, xhs

SEARCH = "<h2 id=s-search>搜索可见</h2>"


def ago(hours: float) -> int:
    return int((NOW - timedelta(hours=hours)).timestamp() * 1000)


def page(board, search: str = SEARCH) -> str:
    return panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp(),
                                    search_daily_html=search)


def decide(html: str) -> str:
    return visible_text(re.search(r"<p class=strat-decide>(.*?)</p>", html, re.S).group(1))


class TestDecide(unittest.TestCase):
    def test_surge_and_near_line(self):
        board = build(snap([
            rec("a", xhs(1), days=1, comments=5, **{F.surge_time: ago(3)}),
            rec("b", xhs(2), days=1, comments=35),
            rec("c", xhs(3), days=1, comments=35, **{F.surge_time: ago(3)}),
            rec("d", xhs(4), days=1, comments=5),
        ]))
        html = page(board)
        self.assertEqual(decide(html), "今天要你定的：近 72 小时的新帖里 2 篇在起量、1 篇离线不到 20 条，"
                                       "投流 / 加评论 / 不动 看是哪几篇 ↓")
        self.assertIn("<a href='#s-new'>看是哪几篇 ↓</a>", html)

    def test_nothing_to_decide(self):
        html = page(build(snap([rec("a", xhs(1), days=1, comments=5)])))
        self.assertEqual(decide(html), "今天要你定的：没有。近 72 小时 1 篇新帖，没有在起量或离线不到 20 条的。")

    def test_unread_or_stale_projects_are_not_a_no(self):
        broken = summary.ProjectSnapshot(label="项目E", app_token="bascE", table_id="tblE",
                                         error="读记录失败：超时")
        text = decide(page(build(snap([rec("a", xhs(1), days=1, comments=5)]), broken)))
        self.assertIn("但这不是结论：1 个项目这一趟没读全。", text)
        self.assertNotIn("没有。", text)
        stale = decide(page(build(snap([rec("a", xhs(1), days=1, comments=5, checked_hours=30)]))))
        self.assertIn("但这不是结论：1 个项目的数是旧的。", stale)

    def test_found_rows_with_a_gap_say_there_may_be_more(self):
        broken = summary.ProjectSnapshot(label="项目E", app_token="bascE", table_id="tblE",
                                         error="读记录失败：超时")
        text = decide(page(build(snap([rec("a", xhs(1), days=1, comments=35)]), broken)))
        self.assertIn("1 篇离线不到 20 条，投流 / 加评论 / 不动（1 个项目这一趟没读全，可能不止这些）", text)

    def test_handoff_line_stays_second(self):
        html = page(build(snap([rec("a", xhs(1), tags=["爆贴"], pin="无置顶", days=2)])))
        self.assertLess(html.index("<p class=strat-decide>"), html.index("<p class=strat-answer>"))
        self.assertIn("<a href='#s-pin'>看名单 ↓</a>", html)


class TestLayout(unittest.TestCase):
    def board(self):
        return build(snap([rec("a", xhs(1), tags=["爆贴"], pin="无置顶", days=2),
                           rec("b", xhs(2), days=1, comments=35,
                               **{F.negative_status: Settings().negative_status.found}),
                           rec("c", xhs(3), days=3, tags=["风控中"])]))

    def test_order_and_the_folded_handoff(self):
        html = page(self.board())
        order = ["<p class=strat-decide>", "<p class=strat-answer>", "id=s-proj", "<h2 id=s-new>",
                 SEARCH, "id=s-hand", "<h2 id=s-pin>", "<h2 id=s-cmt>", "<h2 id=s-drop>"]
        at = [html.index(x) for x in order]
        self.assertEqual(at, sorted(at), order)
        fold = html[html.index("<details class='fold strat-hand' id=s-hand>"):]
        self.assertNotIn("<details class='fold strat-hand' id=s-hand open", html)
        summary_text = visible_text(fold[:fold.index("</summary>")])
        self.assertIn("交给执行的：爆了没置顶、置顶掉了 1 篇 · 评论区要动的 1 篇 · 掉了的帖 1 篇", summary_text)
        # 原来第一屏那句（谁动手、不花钱、想马上刷新去哪勾）挪进这一块开头，一字不删。
        self.assertIn("<p class=lede>下面名单里的帖子交给执行去补置顶；这一页只看不改、不花钱。", fold)
        header = html[:html.index("</header>")]
        self.assertNotIn("<p class=lede>", header)

    def test_first_read_keeps_the_plain_lede(self):
        html = panel_view.strategy_page(board=None, error="", fetched_at=0)
        self.assertIn("<p class=lede>这一页只看不改、不花钱。</p></header>", html)
        self.assertNotIn("<p class=strat-decide>", html)

    def test_new_post_notes_are_folded_not_dropped(self):
        html = page(self.board())
        start = html.index("<h2 id=s-new>")
        new = html[start:html.index(SEARCH)]
        how = new[new.index("<details class='fold strat-how'>"):]
        self.assertIn("怎么算的", how)
        self.assertIn("新帖怎么算：表里填了发布时间的按它。", how)

    def test_script_opens_the_fold_before_jumping(self):
        script = panel_view._STRATEGY_SCRIPT
        self.assertIn("function reveal(id)", script)
        self.assertIn('d.tagName === "DETAILS"', script)
        self.assertIn("hashchange", script)


if __name__ == "__main__":
    unittest.main()
