"""策略面板 12-10 改版第 1 步（减负，只动页面层）的单测。

全是编的数据（项目A / 项目B、S-1001 这种素人编号），照 tests/test_strategy.py 的造法。

钉的几件事：
* h1 下面第一句是「今天要你定的」：只放策略自己的决定（近 72 小时新帖里在起量、离爆贴线不到 20 条的），
  判法和清单②「为什么在这」同一个；一篇又起量又快到线只算一次（算在起量里，第二个数写「另 N 篇」）；
* 读不全、判不全（表缺「起量时间」、还没有评论数）、数是旧的，不说「没有」；只缺「评论状态」不算判不全；
* 第二句「要交给执行的」照旧，跳转链接照旧；
* 页面顺序：两句 → 项目 → 清单②新帖 → 这一期做出来没有 → 搜索可见 → 最下面收起来的「交给执行的」
  （清单①③④、其他项目、原来第一屏那句「只看不改、不花钱」都在里面），默认收起，条上写各几篇；
* 「这一期做出来没有」那一块、页头「搜索指数填到 …」只在读到流量看板以后放（第一次读表时不放）；
* 清单②的口径小字收进「怎么算的」，一字不删；
* 跳转链接指着收起来的标题时，页面脚本先把外面那层打开（不发请求）；
* 折叠套折叠时，「点开看 / 收起」只看自己那一层开没开；折叠里的标题照章节标题的样子。
"""

import re
import unittest
from datetime import timedelta

from xhsearch import panel_view, strategy, summary
from xhsearch.config import Settings

from tests.test_strategy import F, NOW, build, rec, snap, visible_text, xhs

SEARCH = "<h2 id=s-search>搜索可见</h2>"
PERIOD = "<h2 id=s-period>这一期做出来没有</h2>"


def ago(hours: float) -> int:
    return int((NOW - timedelta(hours=hours)).timestamp() * 1000)


def page(board, search: str = SEARCH, period: str = PERIOD, **kw) -> str:
    return panel_view.strategy_page(board=board, error="", fetched_at=NOW.timestamp(),
                                    search_daily_html=search, period_html=period, **kw)


def all_columns_but(*drop: str) -> frozenset:
    """这张表有的列：Settings 里所有列名和清单②要读的列，去掉 drop。"""
    s = Settings()
    names = {v for v in vars(s.fields).values() if isinstance(v, str)}
    names |= set(strategy.new_post_columns(s))
    return frozenset(c for c in names if c not in drop)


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
        # c 两样都有，只算在起量里；第二个数写「另」，和清单②小计（两样都算、3 篇）对得上。
        self.assertEqual(decide(html), "今天要你定的：近 72 小时的新帖里 2 篇在起量、另 1 篇离线不到 20 条，"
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

    def test_missing_comment_status_column_is_still_a_no(self):
        # 「评论状态」只管「评论没显示」，第一句不用它：缺这一列照样能说「没有」。
        project = snap([rec("a", xhs(1), days=1, comments=5), rec("b", xhs(2), days=1, comments=3)])
        project.columns = all_columns_but(F.comment_status)
        board = build(project)
        self.assertTrue(all(F.comment_status in r.missing for r in board.new_posts))
        self.assertEqual(decide(page(board)),
                         "今天要你定的：没有。近 72 小时 2 篇新帖，没有在起量或离线不到 20 条的。")
        project = snap([rec("a", xhs(1), days=1, comments=35)])
        project.columns = all_columns_but(F.comment_status)
        self.assertNotIn("可能不止这些", decide(page(build(project))))

    def test_missing_surge_column_is_not_a_no(self):
        project = snap([rec("a", xhs(1), days=1, comments=5)])
        project.columns = all_columns_but(F.surge_time)
        text = decide(page(build(project)))
        self.assertIn(f"但这不是结论：1 篇新帖的表缺「{F.surge_time}」、起量判不出。", text)
        self.assertNotIn("没有。", text)

    def test_post_without_a_comment_count_is_not_a_no(self):
        for checked in (None, 1):
            board = build(snap([rec("a", xhs(1), days=1, comments=None, checked_hours=checked)]))
            text = decide(page(board))
            self.assertIn("但这不是结论：1 篇新帖还没有评论数。", text, checked)
        # 已经算在起量里的，离不离线都不影响这一句，不提。
        board = build(snap([rec("a", xhs(1), days=1, comments=None, **{F.surge_time: ago(3)})]))
        self.assertNotIn("还没有评论数", decide(page(board)))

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
                 "<h2 id=s-period>", SEARCH, "id=s-hand", "<h2 id=s-pin>", "<h2 id=s-cmt>", "<h2 id=s-drop>"]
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

    def test_the_period_block_and_head_wait_for_the_board(self):
        html = panel_view.strategy_page(board=None, error="", fetched_at=0, period_html=PERIOD,
                                        period_head=" · 搜索指数填到 12-13")
        self.assertNotIn("s-period", html)
        self.assertNotIn("搜索指数填到", html)
        html = page(self.board(), period_head=" · 搜索指数填到 <span class=bad>12-06</span>")
        eyebrow = re.search(r"<p class=eb>(.*?)</p>", html).group(1)
        self.assertTrue(eyebrow.endswith("评论数里有我们自己铺的评论 · 搜索指数填到 <span class=bad>12-06</span>"),
                        eyebrow)
        self.assertNotIn("搜索指数", re.search(r"<p class=eb>(.*?)</p>", page(self.board(), period="")).group(1))

    def test_new_post_notes_are_folded_not_dropped(self):
        html = page(self.board())
        start = html.index("<h2 id=s-new>")
        new = html[start:html.index(PERIOD)]
        how = new[new.index("<details class='fold strat-how'>"):]
        self.assertIn("怎么算的", how)
        self.assertIn("新帖怎么算：表里填了发布时间的按它。", how)

    def test_nested_folds_follow_their_own_open_state(self):
        # 「交给执行的」里套着「已归档」这类小折叠：外层打开时，里面收着的不能显示「收起」。
        html = page(self.board())
        self.assertIn(".fold[open]>summary .fold-open{display:none}", html)
        self.assertIn(".fold[open]>summary .fold-close{display:inline}", html)
        self.assertIn(".fold[open]>summary .fold-hint::after{", html)
        self.assertNotRegex(html, r"\.fold\[open\] \.fold-(open|close|hint)")

    def test_headings_inside_the_fold_look_like_section_headings(self):
        html = page(self.board())
        self.assertIn(".strat-hand>h2{margin:48px 0 16px;font-family:var(--f-sans);font-size:var(--d3);"
                      "font-weight:900;", html)
        self.assertIn(".fold.strat-hand{background:transparent}", html)

    def test_script_opens_the_fold_before_jumping(self):
        script = panel_view._STRATEGY_SCRIPT
        self.assertIn("function reveal(id)", script)
        self.assertIn('d.tagName === "DETAILS"', script)
        self.assertIn("hashchange", script)


if __name__ == "__main__":
    unittest.main()
