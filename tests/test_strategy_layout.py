"""策略面板 12-10 改版第 1 步（减负，只动页面层）的单测。

全是编的数据（项目A / 项目B、S-1001 这种素人编号），照 tests/test_strategy.py 的造法。

钉的几件事：
* h1 下面第一句是「今天要你定的」：只放策略自己的决定（近 72 小时新帖里在起量、离爆贴线不到 20 条的），
  判法和清单②「为什么在这」同一个；一篇又起量又快到线只算一次（算在起量里，第二个数写「另 N 篇」）；
* 读不全、判不全（表缺「起量时间」、还没有评论数）、数是旧的，不说「没有」；只缺「评论状态」不算判不全；
* 第二句「要交给执行的」照旧，跳转链接照旧；
* 页面顺序（PR-5a 起）：两句 → 块① → 清单②（收在块①下面的折叠里，默认收起，条上写几篇；块①没放时也在这个位置）
  → 这一期做出来没有 → 块③ → 块④ → 搜索可见 → 自己查 → 项目 → 最下面收起来的「交给执行的」
  （清单①③④、其他项目、原来第一屏那句「只看不改、不花钱」都在里面），默认收起，条上写各几篇；
* 「这一期做出来没有」那一块、页头「搜索指数填到 …」只在读到流量看板以后放（第一次读表时不放）；
* 清单②的口径小字收进「怎么算的」，一字不删；
* 跳转链接指着收起来的标题时，页面脚本先把外面那层打开（不发请求）；
* 折叠套折叠时，「点开看 / 收起」只看自己那一层开没开；折叠里的标题照章节标题的样子；
* 页头点名项目条上没设执行期的项目（owner 12-13，只改字）：这里按最近 30 天、流量看板数全部帖子，两边数不一样。
"""

import re
import unittest
from datetime import timedelta
from html.parser import HTMLParser
from unittest import mock

from xhsearch import board as board_mod, panel_view, strategy, summary
from xhsearch.board import Period
from xhsearch.config import Settings

from tests.test_strategy import F, NOW, build, rec, snap, visible_text, xhs

SEARCH = "<h2 id=s-search>搜索可见</h2>"
PERIOD = "<h2 id=s-period>这一期做出来没有</h2>"
RISING = "<h2 id=s-rising>近 3 天有没有冒头的帖？</h2>"
AFTER = "<h2 id=s-after>爆贴之后搜索动没动？</h2>"
DIRECTION = "<h2 id=s-direction>各方向这一期怎么样？</h2>"
NEW_FOLD = "<details class='fold strat-detail'>"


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
        self.assertEqual(decide(html), "今天要你定的：近 72 小时的新帖里 2 篇在冒头、另 1 篇离线不到 20 条，"
                                       "投流 / 加评论 / 不动 看是哪几篇 ↓")
        self.assertIn("<a href='#s-new'>看是哪几篇 ↓</a>", html)

    def test_nothing_to_decide(self):
        html = page(build(snap([rec("a", xhs(1), days=1, comments=5)])))
        self.assertEqual(decide(html), "今天要你定的：没有。近 72 小时 1 篇新帖，没有在冒头或离线不到 20 条的。")

    def test_unread_or_stale_projects_are_not_a_no(self):
        broken = summary.ProjectSnapshot(label="项目E", app_token="bascE", table_id="tblE",
                                         error="读记录失败：超时")
        text = decide(page(build(snap([rec("a", xhs(1), days=1, comments=5)]), broken)))
        self.assertIn("但这不是结论：1 个项目这一趟没读全。", text)
        self.assertNotIn("没有。", text)
        stale = decide(page(build(snap([rec("a", xhs(1), days=1, comments=5, checked_hours=30)]))))
        # 「数是旧的」只在下面那块浅红里说一次（12-14 前界面小改），第一句只指过去。
        self.assertIn("但这不是结论：下面浅红那块里的 1 个项目先别算。", stale)
        self.assertNotIn("数是旧的", stale)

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
                         "今天要你定的：没有。近 72 小时 2 篇新帖，没有在冒头或离线不到 20 条的。")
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

    def test_no_handoff_line_in_the_header(self):
        # 「要交给执行的：…」那句不在页头了（12-14 前界面小改）：同样的数在最下面「交给执行的」折叠条上。
        html = page(build(snap([rec("a", xhs(1), tags=["爆贴"], pin="无置顶", days=2)])))
        header = html[html.index("<header class=ph>"):html.index("</header>")]
        self.assertNotIn("<p class=strat-answer>", header)
        self.assertNotIn("要交给执行的", html)
        fold = html[html.index("<details class='fold strat-hand' id=s-hand>"):]
        self.assertIn("交给执行的：爆了没置顶、置顶掉了 1 篇", visible_text(fold[:fold.index("</summary>")]))


class TestLayout(unittest.TestCase):
    def board(self):
        return build(snap([rec("a", xhs(1), tags=["爆贴"], pin="无置顶", days=2),
                           rec("b", xhs(2), days=1, comments=35,
                               **{F.negative_status: Settings().negative_status.found}),
                           rec("c", xhs(3), days=3, tags=["风控中"])]))

    def test_order_and_the_folded_handoff(self):
        html = page(self.board())
        order = ["<p class=strat-decide>", "<h2 id=s-new>", "<h2 id=s-period>",
                 SEARCH, "id=s-proj", "id=s-hand", "<h2 id=s-pin>", "<h2 id=s-cmt>", "<h2 id=s-drop>"]
        at = [html.index(x) for x in order]
        self.assertEqual(at, sorted(at), order)
        fold = html[html.index("<details class='fold strat-hand' id=s-hand>"):]
        self.assertNotIn("<details class='fold strat-hand' id=s-hand open", html)
        summary_text = visible_text(fold[:fold.index("</summary>")])
        self.assertIn("交给执行的：爆了没置顶、置顶掉了 1 篇 · 评论区要动的 1 篇 · 掉了的帖 1 篇", summary_text)
        # 原来第一屏那句挪进这一块开头；12-13 交接前起只说谁动手、只看不改（不教去飞书勾、不报价）。
        # 12-13 夜（S-3 按建议）：要处理的行复制发给监控投流——复核后只在各块小标里说一次，这句不再重复。
        self.assertIn("<p class=lede>这一页只看不改。</p>", fold)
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
        # 小标只剩一行（12-14 前界面小改）：末尾是「复制小结」那个按钮（PR-5b）；「搜索指数填到 …」挪到标题和第一句下面。
        self.assertRegex(eyebrow, r"^策略 · 内部，勿外发 · 飞书 \d\d:\d\d 读的 "
                         r"<button type=button class=sm data-copy=copySummary>复制小结</button>$")
        header = html[html.index("<header class=ph>"):html.index("</header>")]
        line = "<p class=eb>搜索指数填到 <span class=bad>12-06</span></p>"
        self.assertIn(line, header)
        self.assertLess(header.index("<p class=strat-decide>"), header.index(line))
        bare = page(self.board(), period="")
        self.assertNotIn("搜索指数", bare[bare.index("<header class=ph>"):bare.index("</header>")])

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


class _Folds(HTMLParser):
    """记下 id=s-new 那个元素外面套着的每一层 <details> 的属性。"""

    def __init__(self):
        super().__init__()
        self.stack, self.around = [], None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "details":
            self.stack.append(attrs)
        if attrs.get("id") == "s-new":
            self.around = list(self.stack)

    def handle_endtag(self, tag):
        if tag == "details":
            self.stack.pop()


class TestNewListUnderBlockOne(unittest.TestCase):
    """PR-5a：清单②收进块①下面的折叠；搜索可见跟在块④后面；项目条挪到「交给执行的」上面。"""

    def board(self, *rows):
        return build(snap(list(rows) or [rec("a", xhs(1), days=1, comments=35),
                                         rec("b", xhs(2), days=2, comments=5),
                                         rec("c", xhs(3), days=5, tags=["爆贴"], pin="无置顶")]))

    def full(self, board, rising: str = RISING) -> str:
        return page(board, rising_html=rising, after_html=AFTER, direction_html=DIRECTION, periods={})

    def test_the_order_of_the_whole_page(self):
        html = self.full(self.board())
        order = [RISING, NEW_FOLD, "<h2 id=s-new>", PERIOD, AFTER, DIRECTION, SEARCH, "<h2 id=s-self>",
                 "<h2 id=s-proj>", "id=s-hand"]
        for mark in order:
            self.assertEqual(html.count(mark), 1, mark)
        at = [html.index(mark) for mark in order]
        self.assertEqual(at, sorted(at), order)
        # 块①后面紧跟着这个折叠，折叠后面紧跟着块②，中间不夹别的。
        self.assertEqual(html.index(RISING) + len(RISING), html.index(NEW_FOLD))
        new = html[html.index(NEW_FOLD):html.index(PERIOD)]
        self.assertTrue(new.endswith("</details>"), new[-80:])
        # 项目条那一块（标题、小字、新出现那句、项目条）整块挪到「交给执行的」上面，内容不变。
        proj = html[html.index("<h2 id=s-proj>"):html.index("<details class='fold strat-hand' id=s-hand>")]
        self.assertIn("和下面名单一个范围", proj)
        self.assertIn("「比上次结算新出现」", proj)
        self.assertIn("<table class='strat", proj)

    def test_the_list_is_inside_a_closed_fold(self):
        html = self.full(self.board())
        folds = _Folds()
        folds.feed(html)
        self.assertEqual(len(folds.around), 1, "只套一层折叠")
        self.assertEqual(folds.around[0]["class"], "fold strat-detail")
        self.assertNotIn("open", folds.around[0], "默认收起")
        # 里面的东西一样不少：表、「怎么算的」小字。
        new = html[html.index(NEW_FOLD):html.index(PERIOD)]
        self.assertIn("<table class='strat strat-new'>", new)
        self.assertIn("<details class='fold strat-how'>", new)
        self.assertIn("新帖怎么算：表里填了发布时间的按它。", new)
        # 页头那两句的链接照旧指着它，页面脚本先把外面那层打开（不另写脚本）。
        self.assertIn("<a href='#s-new'>", html[:html.index("</header>")])
        self.assertIn('d.tagName === "DETAILS"', panel_view._STRATEGY_SCRIPT)

    def test_the_bar_says_how_many(self):
        html = self.full(self.board())
        new = html[html.index(NEW_FOLD):]
        self.assertEqual(visible_text(new[:new.index("</summary>")]),
                         "明细：近 72 小时的新帖 2 篇（投流、加评论用）点开看收起")
        self.assertIn("<b>2</b> 篇", new[:new.index("</summary>")])
        none = page(self.board(rec("c", xhs(3), days=5)))
        new = none[none.index(NEW_FOLD):none.index(PERIOD)]
        self.assertIn("明细：近 72 小时的新帖 <b>0</b> 篇（投流、加评论用）", new)
        self.assertIn("近 72 小时没有新帖。", new, "空着也照样在，点开看得到那一句")

    def test_the_bar_says_when_a_project_was_not_read(self):
        # 有项目这一趟没读全：收起来的条上也说，不让人只看「0 篇」当成没有；展开后里面那句「这不是结论」照旧。
        broken = summary.ProjectSnapshot(label="项目E", app_token="bascE", table_id="tblE",
                                         error="读记录失败：超时")
        html = page(build(snap([rec("c", xhs(3), days=5)]), broken))
        new = html[html.index(NEW_FOLD):html.index(PERIOD)]
        bar = new[:new.index("</summary>")]
        self.assertIn("明细：近 72 小时的新帖 <b>0</b> 篇（投流、加评论用）"
                      "<span class=bad>（1 个项目没读全，可能不全）</span>", bar)
        self.assertIn("近 72 小时暂时没查到新帖，但这不是结论：", new)
        whole = self.full(self.board())
        self.assertNotIn("没读全", whole[whole.index(NEW_FOLD):whole.index(PERIOD)].split("</summary>")[0])

    def test_without_block_one_the_fold_stays_where_block_one_was(self):
        board = self.board()
        with_block = self.full(board)
        without = self.full(board, rising="")
        self.assertEqual(without.count(NEW_FOLD), 1)
        self.assertEqual(with_block.replace(RISING, "", 1), without)
        self.assertEqual(without.index("</header>") + len("</header>"), without.index(NEW_FOLD))
        # 有「数是旧的」那块浅红、读飞书失败那句时，也在它们后面、块②前面。
        stale = build(snap([rec("a", xhs(1), days=1, comments=5, checked_hours=30)]))
        html = panel_view.strategy_page(board=stale, error="超时", fetched_at=NOW.timestamp(),
                                        period_html=PERIOD)
        self.assertLess(html.index("这些项目的数是旧的"), html.index(NEW_FOLD))
        self.assertLess(html.index("上一次读飞书没读成"), html.index(NEW_FOLD))
        self.assertLess(html.index(NEW_FOLD), html.index(PERIOD))

    def test_first_read_is_unchanged(self):
        html = panel_view.strategy_page(board=None, error="", fetched_at=0, search_daily_html=SEARCH)
        self.assertNotIn("strat-detail", html.split("<style>")[0] + html.split("</style>")[-1])
        self.assertNotIn("s-new", html)
        self.assertLess(html.index("<div class=two>读表不花钱。</div></div>"), html.index(SEARCH))

    def test_the_fold_looks_like_the_other_folds(self):
        # 只用现成的折叠样式；里面的标题照章节标题的样子，手机上留在灰底上（和「交给执行的」一样）。
        html = self.full(self.board())
        self.assertIn(".strat-detail>h2{margin:0 0 16px;font-family:var(--f-sans);font-size:var(--d3);"
                      "font-weight:900;", html)
        self.assertIn(".fold.strat-detail{background:transparent}", html)
        self.assertIn("<span class=fold-hint><span class=fold-open>点开看</span>", html[html.index(NEW_FOLD):])


class TestUnsetPeriodLine(unittest.TestCase):
    """owner 12-13（「按你的新建议来，流量看板不动」）：页头点名项目条上没设执行期的项目，说清这一页按最近 30 天、
    流量看板把它们算作已结束、数全部帖子（linkcheck#149，不动），所以两边的数不一样。只改字，不改取数。"""

    TAIL = ("。这一页按最近 30 天数；流量看板把没设执行期的算作已结束、数全部帖子，所以两边的数不一样。"
            "还在跑的项目没设执行期：告诉监控投流去流量看板填。"
            " <a class=sm href='/board?via=strategy#bdPeriods'>去流量看板填执行期</a></p>")

    def board(self, *names):
        """项目条上的几个项目，照给的顺序，表 ID 是 tbl0、tbl1……"""
        return build(*(snap([rec(f"r{i}", xhs(i + 1), days=1)], label=name, table_id=f"tbl{i}")
                       for i, name in enumerate(names or ("DEMO", "DEMO2", "DEMO3"))))

    @staticmethod
    def header(html: str) -> str:
        return html[html.index("<header class=ph>"):html.index("</header>")]

    def line(self, html: str) -> str:
        found = re.search(r"<p class=strat-answer>没设执行期的项目：.*?</p>", self.header(html))
        return found.group(0) if found else ""

    def test_only_the_unset_ones_in_strip_order(self):
        board = self.board("DEMO", "DEMO2", "DEMO3", "DEMO4")
        periods = {"tbl0": Period("2026-12-01", "2026-12-20"),   # 两头都填了：设了
                   "tbl1": Period(),                              # 两头都空：没设
                   # tbl2 根本没有：没设
                   "tbl3": Period(end="2026-12-20")}              # 只填一头：算设了
        html = page(board, periods=periods)
        self.assertEqual(self.line(html), "<p class=strat-answer>没设执行期的项目：DEMO2、DEMO3" + self.TAIL)
        self.assertEqual(self.header(html).count("没设执行期的项目"), 1)
        # 照项目条的顺序，不照 periods 里的先后、也不排字。
        board = self.board("DEMO3", "DEMO", "DEMO2")
        self.assertEqual([p.label for p in board.projects], ["DEMO3", "DEMO", "DEMO2"])
        self.assertIn("没设执行期的项目：DEMO3、DEMO、DEMO2。", self.line(page(board, periods={})))

    def test_same_judgement_as_the_self_section(self):
        # 「自己查」每行后面那句灰字和页头点的名是同一批项目（同一个判法 _period_unset）。
        periods = {"tbl0": Period("2026-12-01", ""), "tbl2": Period("", "")}
        html = page(self.board(), periods=periods)
        start = html.index("<h2 id=s-self>")
        block = html[start:html.index("</select>", start)]
        # 「自己查」12-13 起是一个下拉框：没设执行期那句灰字在每个项目 <option> 的 data-note 上。
        noted = re.findall(r"<option [^>]*data-note='没设执行期[^']*'>(.*?)</option>", block)
        self.assertEqual(noted, ["DEMO2", "DEMO3"])
        self.assertIn("没设执行期的项目：DEMO2、DEMO3。", self.line(html))

    def test_sits_after_the_index_lines_with_the_grey_style_and_one_link(self):
        html = page(self.board(), periods={}, period_head=" · 搜索指数填到 12-13",
                    index_head="<p class=eb>指数异动：DEMO 12-13 搜索指数 3210</p>")
        header = self.header(html)
        line = self.line(html)
        self.assertTrue(line.startswith("<p class=strat-answer>"), line)
        self.assertTrue(header.endswith("<p class=eb>搜索指数填到 12-13</p>"
                                        "<p class=eb>指数异动：DEMO 12-13 搜索指数 3210</p>" + line), header[-400:])
        self.assertLess(header.index("<p class=strat-decide>"), header.index(line))
        # 句末一个「去流量看板填执行期」（owner 批过的三处放宽之一，12-13 交接前加），只有这一个链接、不是按钮。
        self.assertEqual(re.findall(r"<a [^>]*>[^<]*</a>", line),
                         ["<a class=sm href='/board?via=strategy#bdPeriods'>去流量看板填执行期</a>"])
        # 带来源（Codex 在 linkcheck#177 提的）：点过去的流量看板顶栏是「回策略面板」那一套，不露监控面板的导航。
        self.assertIn(panel_view.STRATEGY_BOARD + "#bdPeriods", line)
        self.assertNotIn("<button", line)
        # 不新加样式：用的是页头现成的灰字小样式（「14 天内要到的」那一句同一个）。
        self.assertIn(".strat-answer{margin:8px 0 0;", html)

    def test_the_board_opens_its_period_box_for_that_link(self):
        """「去流量看板填执行期」到 /board#bdPeriods：流量看板见到这个井号，把最下面「设置各项目执行期」展开、滚过去。
        能填、填不了都是那一个 details.bd-periods；看板的显示、取数、分组不动（只多几行脚本）。"""
        script = panel_view._BOARD_SCRIPT
        at = script.index('if (location.hash === "#bdPeriods")')
        hook = script[at:script.index("}", script.index("periodsBox.open = true", at)) + 1]
        self.assertIn('document.querySelector("details.bd-periods")', hook)
        self.assertIn("periodsBox.scrollIntoView()", hook)
        self.assertNotIn("_STRATEGY_SCRIPT", hook)
        self.assertNotIn("#bdPeriods", panel_view._STRATEGY_SCRIPT)

    def test_days_follow_the_default(self):
        with mock.patch.object(board_mod, "DEFAULT_DAYS", 14):
            line = self.line(page(self.board("DEMO"), periods={}))
        self.assertIn("这一页按最近 14 天数；", line)
        self.assertNotIn("30", line)

    def test_nothing_when_all_set(self):
        periods = {"tbl0": Period("2026-12-01", "2026-12-20"), "tbl1": Period(start="2026-12-01"),
                   "tbl2": Period(end="2026-12-20")}
        board = self.board()
        html = page(board, periods=periods)
        self.assertNotIn("没设执行期", visible_text(html))
        # 页头和不传 periods 时一字不差（periods 在页头只管这一句）。
        self.assertEqual(self.header(html), self.header(page(board)))
        # 项目条空着也不点名（其他项目、什么都没挂着的不管）。
        board.projects = []
        self.assertNotIn("没设执行期的项目", page(board, periods={}))

    def test_only_projects_on_the_strip(self):
        quiet = snap([rec("q", xhs(9), days=40)], label="DEMO_OLD", table_id="tblOLD")
        board = build(snap([rec("a", xhs(1), days=1)], label="DEMO", table_id="tbl0"), quiet)
        self.assertNotIn("DEMO_OLD", [p.label for p in board.projects])
        line = self.line(page(board, periods={}))
        self.assertIn("没设执行期的项目：DEMO。", line)
        self.assertNotIn("DEMO_OLD", line)

    def test_nothing_before_periods_or_the_board_are_read(self):
        board = self.board()
        # 执行期还没读到：页头不点名（「自己查」那一块已经说了一句）。
        html = page(board)
        self.assertNotIn("没设执行期的项目", html)
        self.assertIn("执行期这一趟还没读到", html)
        html = panel_view.strategy_page(board=None, error="", fetched_at=0, periods={"tbl0": Period()})
        self.assertNotIn("没设执行期", visible_text(html))

    def test_names_are_escaped(self):
        board = self.board("<b>DEMO</b>&2")
        line = self.line(page(board, periods={}))
        self.assertIn("没设执行期的项目：&lt;b&gt;DEMO&lt;/b&gt;&amp;2。", line)
        self.assertNotIn("<b>DEMO</b>", line)

    def test_at_most_six_names(self):
        top = panel_view.UNSET_PERIOD_MAX
        self.assertEqual(top, 6)
        names = [f"DEMO{i}" for i in range(1, 10)]
        line = self.line(page(self.board(*names), periods={}))
        self.assertEqual(line, "<p class=strat-answer>没设执行期的项目：DEMO1、DEMO2、DEMO3、DEMO4、DEMO5、DEMO6"
                               " 等 9 个" + self.TAIL)
        self.assertNotIn("DEMO7", line)
        # 正好 6 个：全列，不写「等」。
        line = self.line(page(self.board(*names[:top]), periods={}))
        self.assertIn("DEMO6。这一页", line)
        self.assertNotIn("等 ", line)

    def test_not_in_the_copied_summary(self):
        html = page(self.board(), periods={})
        self.assertTrue(self.line(html))
        text = html[html.index("<textarea id=copySummary"):html.index("</textarea>")]
        self.assertNotIn("没设执行期", text)
        self.assertNotIn("流量看板", text)



class TestPlainerPage(unittest.TestCase):
    """12-13 交接前（方案 30）：页面上不再用「块③」「清单②」「清单④」这种编号，写那一块的标题；折叠条、卡片白底；
    整句不加粗（判词和数照旧）。"""

    def board(self):
        return TestLayout().board()

    def test_no_block_numbers_on_the_page(self):
        from xhsearch import after_burst_view, directions, period_view, rising_view
        text = visible_text(page(self.board()))
        for word in ("块③", "块④", "清单②", "清单④"):
            self.assertNotIn(word, text)
        # 裸的「②」也不行（12-13 复核：块③没有搜索指数时那一句原来写「先在②接上…」）。块③放上页、还没有搜索指数时
        # 整页上一个圈号都没有。
        bare = visible_text(page(self.board(), after_html=after_burst_view.section(None)))
        self.assertIn("上面「这一期做出来没有」那一块有了搜索指数，这里才有数。", bare)
        for check in (text, bare):
            self.assertIsNone(re.search("[①-⑥]", check), re.findall(".{0,20}[①-⑥].{0,20}", check))
        self.assertIn("「爆贴之后搜索动没动」", directions.AFTER_BURST)
        self.assertIn("「爆贴之后搜索动没动」", period_view.MARKS_LEGEND)
        self.assertIn("「近 {hours} 小时的新帖」", rising_view.SUB)

    def test_folds_and_cards_are_white_and_only_on_this_page(self):
        css = panel_view._STYLE
        self.assertIn(".strat-page .fold>summary{background:var(--surface);border:1px solid var(--hl)}", css)
        self.assertIn(".strat-page .fold>summary .icon{color:var(--t3)}", css)
        self.assertIn(".pc-card{min-width:0;padding:16px 20px;background:var(--surface);", css)
        # 监控面板归档那几个折叠照旧（警告色图标那一条还在、没改成白底）。
        self.assertIn(".fold>summary .icon{color:var(--warning-deep)}", css)
        self.assertIn("<div class='main strat-page'>", page(self.board()))

    def test_whole_sentences_are_not_bold(self):
        html = page(self.board())
        for sentence in ("下一步：安排置顶 / 补置顶。", "下一步由策略定：投流 / 加评论 / 不动。",
                         "只看不处理，处理归执行。", "评论数里有我们铺的，进这张表不等于会爆。"):
            with self.subTest(sentence=sentence):
                self.assertIn(sentence, html)
                self.assertNotIn(f"<b>{sentence}</b>", html)
        self.assertNotIn("<b>下一步：", html)


class TestSecondRoundWords(unittest.TestCase):
    """12-13 夜第二轮（策略面板）：两个词的解释（页底一行 + 悬停提示）、手机上图能横滑、卡片加一圈细线、
    「曝光」从哪来、转交和刷新归监控投流（S-3 按建议）。"""

    def board(self):
        return TestLayout().board()

    def test_the_foot_explains_screenshot_readings_and_the_archive_line(self):
        html = page(self.board())
        self.assertIn("<p class=foot-note>截图读数＝从截图上估出来的搜索指数，不是导出的准数。"
                      "归档线＝发布满 30 天后不再自动查（改过天数的表，项目名下面写着它自己的）；"
                      "在「老帖继续查」名单上的仍算线内。</p>", html)
        # 天数照设置走，不写死。
        settings = Settings()
        settings.refresh.archive_after_days = 45
        other = page(self.board(), settings=settings)
        self.assertIn("归档线＝发布满 45 天后不再自动查", other)
        self.assertNotIn("发布满 30 天", other)

    def test_the_archive_column_has_a_hover_hint(self):
        html = page(self.board())
        self.assertIn("<th class=right title='归档线＝发布满 30 天后不再自动查（改过天数的表，项目名下面写着它自己的）；"
                      "在「老帖继续查」名单上的仍算线内'>归档线内爆了（小红书）</th>", html)

    def test_charts_scroll_sideways_on_phones_and_cards_have_a_line(self):
        css = panel_view._STYLE
        blocks = re.findall(r"@media \(max-width:700px\)\{(.*?)\n\}", css, re.S)
        chart = [b for b in blocks if ".pc-chart" in b]
        self.assertEqual(len(chart), 1, "手机上图外面那层框只有一条规则")
        self.assertIn(".pc-chart{margin:16px 0 0;overflow-x:auto;border:1px solid var(--hl);"
                      "border-radius:var(--radius-container)}", chart[0])
        self.assertIn(".pc-chart .pc-svg{min-width:560px;margin:0}", chart[0])
        self.assertIn(".pc-card{min-width:0;padding:16px 20px;background:var(--surface);border:1px solid var(--hl);",
                      css)

    def test_charts_open_scrolled_to_this_period(self):
        """12-13 夜复核：手机上图比框宽，本期那一段在右边——页面一打开就把框滚到最右（宽屏上框不溢出，不起作用）。
        只是这一页自己的脚本里一行，不发请求。"""
        script = panel_view._STRATEGY_SCRIPT
        self.assertIn('document.querySelectorAll(".pc-chart"), function(c){ c.scrollLeft = c.scrollWidth; }',
                      script)
        self.assertNotIn("fetch(", script)
        html = page(self.board())
        self.assertIn("c.scrollLeft = c.scrollWidth", html)

    def test_exposure_comes_from_the_rows_own_screenshots(self):
        text = visible_text(page(build(snap([rec("n", xhs(1), days=1)]))))
        self.assertIn("曝光是从这一行「相关截图」里的后台截图 AI 读出来的", text)
        self.assertNotIn("运营传截图", text)

    def test_handoffs_go_through_the_monitor_person(self):
        text = visible_text(page(self.board()))
        self.assertIn("这张名单是去核对的起点，不是结论。", text)
        self.assertNotIn("去问执行的起点", text)
        self.assertIn("转交执行由监控投流在监控面板「要人管的行」里做（只收已失效、风控中两样）。", text)
        self.assertNotIn("勾上这几行，点「转交执行」", text)


if __name__ == "__main__":
    unittest.main()
