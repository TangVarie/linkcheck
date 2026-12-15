"""监控面板「搜索可见试跑」上面那一小段「今天的日检拿没拿到页」（2026-12-13 搜索可见测试方要的）。

试跑和日检用的是同一个 TikHub 搜索接口：日检今天一页都没拿到，试跑点了多半也拿不到。以前要先跑到
策略面板「搜索可见（每天一次）」看，现在试跑那一栏上面就说。数和策略面板那一块是同一份。
"""

from __future__ import annotations

import json
import re
import unittest
import unittest.mock
from types import SimpleNamespace

from tests.test_search_daily import (BASE, NOON, Day, Sender, bj, by_page, one_table, outage_400,
                                     page_2_fails, ranked_day)
from xhsearch import panel, panel_view, search_daily, search_daily_view


def view_of(text, *, cap=100.0, problem="", now=NOON + 600, **kwargs):
    return search_daily.view(text, cap=cap, problem=problem, feishu_base=BASE, now=now, **kwargs)


def brief(day: Day, **kwargs) -> str:
    return search_daily_view.monitor_brief(view_of(day.table.value(search_daily.KEY_RESULT), **kwargs))


def words(*items, day="2026-12-08", done=True, free=0) -> str:
    """手写一份结果：items 是 (K 编号, 拿到几页, 翻全了没有, 哪张表[, 只给了第 1 页])。"""
    tables: dict[str, list] = {}
    for k, pages, complete, table, *only in items:
        tables.setdefault(table, []).append({"k": k, "word": "占位", "pages": pages,
                                             "complete": complete, "ours": 0,
                                             **({"first_only": True} if only and only[0] else {})})
    return json.dumps({
        "v": 1, "at": NOON, "cap": 100.0, "price": 0.07,
        "month": {"month": "2026-12", "calls": 3, "yuan": 0.2},
        "today": {"day": day, "done": done, "started_at": NOON - 120, "finished_at": NOON,
                  "requests_today": 6, "free_today": free, "yuan_today": 0.1,
                  "tables": [{"label": name, "app_token": "bascnA", "table_id": f"tbl{name}",
                              "counts": {"词": len(ws)}, "words": ws, "found": []}
                             for name, ws in tables.items()]},
        "history": []}, ensure_ascii=False)


class TestBrief(unittest.TestCase):
    def test_all_pages_fetched_says_search_is_up(self):
        html = brief(ranked_day())
        self.assertIn("今天的日检拿没拿到页", html)
        self.assertIn("各记各的账、拿到的页不互通", html)
        self.assertIn("<span class=num>1</span> 个搜索词：<span class=num>1</span> 个前 3 页都拿到了。", html)
        self.assertIn("查完了", html)
        self.assertIn("TikHub 搜索接口是通的，可以按下面第 1 步做", html)
        self.assertNotIn("class=note", html)
        self.assertNotIn("一页没拿到", html)

    def test_a_tikhub_outage_is_red_and_says_wait_an_hour(self):
        day = Day()
        day.sender = Sender(default=outage_400)
        day.run(one_table())
        html = brief(day)
        self.assertIn("<div class='note bad'>", html)
        self.assertIn("<span class=num>1</span> 个一页没拿到", html)
        self.assertIn("连第 1 页搜索结果都没拿到：TikHub 搜索接口这会儿多半不通，"
                      "现在点下面「搜索可见试跑」也拿不到页", html)
        self.assertIn("日检记下约 1 小时后再试（等满 1 小时后的下一轮巡查自动再试，不会每 5 分钟反复查）", html)
        self.assertIn("你不用守着，约 1 小时后再刷新这一页看结果", html)
        self.assertIn("今天日检有 <span class=num>1</span> 次 TikHub 搜索请求收到「这次不扣费」的 400 回复", html)
        self.assertIn("还没查完", html, "整段 400 不算一遍，今天没查完")

    def test_some_pages_missing_is_amber(self):
        day = Day()
        day.sender = Sender(default=page_2_fails)
        day.run(one_table())
        html = brief(day)
        self.assertIn("<div class=note>", html)
        self.assertIn("<span class=num>1</span> 个只拿到一部分", html)
        self.assertIn("日检今天还会再试（每个词一天最多 6 次、跑满 2 遍就停）", html)
        self.assertIn("等这里变成都拿到了、或者写着「查完了」再点试跑", html)

    def test_once_the_day_is_done_it_does_not_promise_more(self):
        # Codex 审 linkcheck#172：日检收工了（跑满两遍 / 每个词的次数用完），没拿到的页今天不会再补，
        # 不能再叫人「等日检补完」。
        part = search_daily_view.monitor_brief(view_of(words(
            ("K01", 3, True, "甲"), ("K02", 1, False, "甲"), done=True)))
        self.assertIn("搜索结果不完整（今天不再补）", part)
        self.assertIn("今天的日检已经收工，这几页今天不再补", part)
        self.assertIn("这里不会再变成都拿到了", part)
        self.assertNotIn("日检今天还会再试", part)
        self.assertIn("<div class=note>", part)
        dead = search_daily_view.monitor_brief(view_of(words(("K01", 0, False, "甲"), done=True)))
        self.assertIn("<div class='note bad'>", dead)
        self.assertNotIn("查完了", dead)
        self.assertIn("今天的日检收工了，到最后连第 1 页搜索结果都没拿到", dead)
        self.assertIn("这里今天不会再变了", dead)
        self.assertNotIn("约 1 小时后再刷新这一页看结果", dead)

    def test_a_first_page_without_paging_values_is_its_own_count(self):
        # 第 1 页有笔记、没给翻页的值：日检不会再为它发请求，不是不通、也不会「补完」。
        html = search_daily_view.monitor_brief(view_of(words(
            ("K01", 3, True, "甲"), ("K02", 1, False, "甲", True), done=False)))
        self.assertIn("<span class=num>2</span> 个搜索词：<span class=num>1</span> 个前 3 页都拿到了"
                      "，<span class=num>1</span> 个只给了第 1 页。", html)
        self.assertNotIn("只拿到一部分", html)
        self.assertIn("「只给了第 1 页」指 TikHub 搜索接口只返回了第 1 页、没给翻页要用的值", html)
        self.assertIn("不是接口不通，今天也不会再补", html)
        self.assertIn("TikHub 搜索接口是通的，可以按下面第 1 步做", html)
        self.assertNotIn("class=note", html)
        mixed = search_daily_view.monitor_brief(view_of(words(
            ("K01", 1, False, "甲", True), ("K02", 0, False, "甲"), done=False)))
        self.assertIn("<span class=num>1</span> 个只给了第 1 页，<span class=num>1</span> 个一页没拿到", mixed)
        self.assertIn("<div class=note>", mixed, "有一个拿到了第 1 页：不是整段不通")

    def test_a_word_in_two_tables_counts_once(self):
        html = search_daily_view.monitor_brief(view_of(words(
            ("K01", 3, True, "甲"), ("K01", 3, True, "乙"), ("K02", 0, False, "乙"),
            ("K03", 1, False, "甲"))))
        self.assertIn("<span class=num>3</span> 个搜索词：<span class=num>1</span> 个前 3 页都拿到了"
                      "，<span class=num>1</span> 个只拿到一部分，<span class=num>1</span> 个一页没拿到。", html)
        self.assertIn("<div class=note>", html, "有拿到的，不是整段不通")

    def test_a_search_that_ran_out_early_counts_as_fetched(self):
        # 翻到底了（结果不够 3 页）也算该翻的都翻了。
        html = search_daily_view.monitor_brief(view_of(words(("K01", 2, True, "甲"))))
        self.assertIn("个前 3 页都拿到了。", html)
        self.assertNotIn("class=note", html)

    def test_yesterdays_copy_says_today_has_not_started_or_not_been_written(self):
        text = ranked_day().table.value(search_daily.KEY_RESULT)
        early = search_daily_view.monitor_brief(view_of(text, now=bj(9, 9)))
        self.assertIn("今天（12-09）的搜索可见日检还没开始", early)
        self.assertNotIn("个搜索词", early, "不拿昨天的数冒充今天的")
        late = search_daily_view.monitor_brief(view_of(text, now=bj(9, 13)))
        self.assertIn("今天（12-09）的日检结果还没写出来", late)
        self.assertIn("过了中午还这样，截图发 owner。", late)
        self.assertNotIn("技术", late)
        self.assertIn("<div class=note>", late)
        busy = search_daily_view.monitor_brief(view_of(text, now=bj(9, 13), refreshing=True))
        self.assertIn("后台正在重读飞书里的日检结果记录（只重读记录，不会重新搜索搜索词）", busy)

    def test_off_unwired_capped_and_empty(self):
        self.assertEqual(search_daily_view.monitor_brief(None), "", "没接登记表：不摆")
        off = search_daily_view.monitor_brief(view_of(None, cap=None))
        self.assertIn("日检没开", off)
        self.assertIn("试跑照常能点", off)
        self.assertIn("还没有日检结果", search_daily_view.monitor_brief(view_of(None)))
        self.assertIn("还在读", search_daily_view.monitor_brief(view_of(None, loading=True)))
        capped = json.loads(words(("K01", 3, True, "甲")))
        capped["month"].update(capped="本月上限 ¥100 到了", capped_at=NOON)
        capped_html = search_daily_view.monitor_brief(view_of(json.dumps(capped, ensure_ascii=False)))
        self.assertIn("这个月不再查了，没有今天的参照；试跑照常能点。", capped_html)
        self.assertIn("<p class=strat-flag>本月上限 12-08 12:00 到了：", capped_html)
        # 上限到了：「本月上限」「另记一本账」各只说一次（12-13 复核：以前开头一句、红字一句、末尾一句说了两遍）。
        self.assertEqual(capped_html.count("本月上限"), 1)
        self.assertEqual(capped_html.count("另记一本账"), 1)
        empty = search_daily_view.monitor_brief(view_of(words()))
        self.assertIn("今天没有要查的搜索词", empty)

    def test_the_money_lines_moved_here_from_the_strategy_page(self):
        # 12-13 交接前：日检那天和本月花了多少、上限多少只在监控面板这一小段末尾说，策略面板那一块不写钱。
        view = view_of(words(("K01", 3, True, "甲"), free=2))
        html = search_daily_view.monitor_brief(view)
        self.assertRegex(html, r"<p class=strat-dy>12-08 日检记了 <span class=num>6</span> 次请求（约 <span class=num>¥\d+\.\d\d</span>"
                         r"；其中 <span class=num>2</span> 次 TikHub 写明不扣费，没记钱）。</p>")
        self.assertIn("本月（2026-12）日检发了 <span class=num>3</span> 次请求", html)
        self.assertRegex(html, r"/ 上限 <span class=num>¥\d+\.\d\d</span>")
        self.assertTrue(html.endswith("<p class=foot-note>试跑另记一本账、另有自己的上限，"
                                      "不算在日检这个每月上限里。</p>"), html[-120:])
        self.assertNotIn("下面的「搜索可见试跑」", html)
        strategy = search_daily_view.section(view)
        for money in ("¥", "上限", "不扣费", "另记一本账"):
            self.assertNotIn(money, strategy)
        self.assertNotIn("¥", search_daily_view.monitor_brief(view_of(None)), "还没有日检结果：不摆钱")

    def test_the_docs_say_the_cap_warning_is_on_the_monitor_panel(self):
        # 12-13 复核：「本月上限到了」挪到监控面板以后，两份文档还写着只在策略面板 / 策略面板上红字写。
        import pathlib
        docs = pathlib.Path(search_daily_view.__file__).resolve().parent.parent / "docs"
        trial = (docs / "搜索可见试跑.md").read_text(encoding="utf-8")
        self.assertNotIn("它的数和「本月上限到了」只在策略面板和 cron 日志里", trial)
        self.assertIn("「本月上限到了」在监控面板\n「今天的日检拿没拿到页」那一段和 cron 日志里", trial)
        railway = (docs / "Railway上线手册.md").read_text(encoding="utf-8")
        self.assertNotIn("策略面板上红字写几号几点到的", railway)
        self.assertIn("监控面板「今天的日检拿没拿到页」那一段红字写几号几点到的", railway)

    def test_no_money_lines_when_the_daily_check_is_off(self):
        # 12-13 复核：日检没开（没设每月上限）或上限写得看不懂、手里还有一份关之前的结果时，开头说了「日检没开」，
        # 后面就不该再摆「日检记了几次请求」「本月……/ 上限 ¥…」，不然像自相矛盾。
        text = words(("K01", 3, True, "甲"), free=2)
        for kwargs in ({"cap": None}, {"cap": None, "problem": search_daily.CAP_PROBLEM}):
            with self.subTest(**kwargs):
                html = search_daily_view.monitor_brief(view_of(text, **kwargs))
                self.assertIn("日检没开，这里没有参照；试跑照常能点。", html)
                for money in ("¥", "上限", "日检记了", "日检发了", "另记一本账"):
                    self.assertNotIn(money, html)

    def test_a_failed_read_is_not_called_no_result_or_current(self):
        # Codex 审 linkcheck#172：读飞书那一格没读成——手里没有就不说「还没有日检结果」，
        # 手里有上一份就说清楚是几点读的、不当成现在的。
        nothing = search_daily_view.monitor_brief(view_of(None, read_error="读不到日检结果（X），下面是上一次读到的"))
        self.assertIn("这一次没读到日检结果", nothing)
        self.assertNotIn("还没有日检结果", nothing)
        self.assertNotIn("下面是上一次读到的", nothing, "手里没有上一份，不照抄那句")
        broken = search_daily_view.monitor_brief(view_of(None, read_error=search_daily.BROKEN))
        self.assertIn(search_daily.BROKEN, broken)
        good = words(("K01", 3, True, "甲"))
        kept = search_daily_view.monitor_brief(view_of(good, read_error="读不到", read_at=NOON + 60))
        self.assertIn("本段用的是面板", kept)
        self.assertIn("从飞书读到的日检结果快照，这一次没读到最新结果", kept)
        self.assertIn("那时候 TikHub 搜索接口是通的；刷新这一页确认", kept)
        self.assertNotIn("可以按下面第 1 步做", kept)
        old = search_daily_view.monitor_brief(view_of(words(("K01", 3, True, "甲"), day="2026-12-07"),
                                                      read_error="读不到"))
        self.assertIn("手里只有 12-07 的，不能当今天的参照", old)
        self.assertNotIn("还没写出来", old)
        busy = search_daily_view.monitor_brief(view_of(good, refreshing=True, read_at=NOON + 60))
        self.assertIn("从飞书读到的日检结果快照，后台正在重读飞书里的日检结果记录", busy)
        self.assertIn("只重读记录，不会重新搜索搜索词", busy)

    def test_the_feed_passes_a_failed_first_read_through(self):
        class Store:
            def read_one(self, key):
                raise OSError("飞书那边断了")
        feed = search_daily.Feed(lambda: Store(), feishu_base=BASE,
                                 environ={search_daily.ENV: "100"},
                                 spawn=lambda work: work(), log=lambda _m: None,
                                 wall=lambda: NOON + 600)
        feed.view()                       # 第一次：后台（这里是同步）去读，读不成
        html = search_daily_view.monitor_brief(feed.view())
        self.assertIn("这一次没读到日检结果", html)
        self.assertNotIn("还没有日检结果", html)

    def test_a_broken_cell_only_says_one_line(self):
        # 「面板设置」那一格被人手改坏了（钟点写成了字）：只这一段说一句，不让监控面板出错。
        html = search_daily_view.monitor_brief({"enabled": True, "result": {"today": {"day": "2026-12-07"}},
                                                "day": "2026-12-08", "hour": "十一点"})
        self.assertIn(search_daily.BROKEN, html)

    def test_only_reads_and_escapes(self):
        nasty = json.loads(words(("<img src=x onerror=alert(1)>", 3, True, "<script>")))
        html = search_daily_view.monitor_brief(view_of(json.dumps(nasty, ensure_ascii=False)))
        for banned in ("<button", "<form", "<script", "fetch(", "onclick", "/api/", "<a ", "<img"):
            self.assertNotIn(banned, html)
        # 词和表名本来就不摆（只数个数）。
        self.assertNotIn("占位", html)


class TestOnTheMonitorPage(unittest.TestCase):
    def test_the_brief_sits_under_the_trial_intro_above_the_buttons(self):
        html = panel_view._trial_section("<p class=strat-dy>BRIEF</p>")
        intro, rest = html.split("<p class=strat-dy>BRIEF</p>")
        self.assertIn("从上往下按第 1 步到第 4 步做", intro)
        self.assertIn("id=trial", rest)
        self.assertNotIn("BRIEF", panel_view._trial_section())

    def test_page_passes_the_brief_from_the_same_feed_as_the_strategy_page(self):
        text = ranked_day().table.value(search_daily.KEY_RESULT)
        feed = SimpleNamespace(view=lambda: view_of(text))
        handler = SimpleNamespace(deps=SimpleNamespace(search_daily=feed))
        handler._search_daily_view = lambda: panel.PanelHandler._search_daily_view(handler)
        out = panel.PanelHandler._search_daily_brief(handler, overview=object())
        self.assertIn("个前 3 页都拿到了", out["search_daily_html"])
        self.assertEqual(panel.PanelHandler._search_daily_brief(handler, overview=None), {}, "骨架页不摆")
        unwired = SimpleNamespace(deps=SimpleNamespace(search_daily=None))
        self.assertEqual(panel.PanelHandler._search_daily_brief(unwired, overview=object()), {})

    def test_the_monitor_page_render_gets_it(self):
        text = ranked_day().table.value(search_daily.KEY_RESULT)
        seen = {}
        deps = SimpleNamespace(logs=None, balances=None, resolutions=None, standby=None,
                               keeping=None, settings=None, config=SimpleNamespace(),
                               search_daily=SimpleNamespace(view=lambda: view_of(text)),
                               render_page=lambda **kw: seen.update(kw) or "page")
        handler = SimpleNamespace(deps=deps)
        for name in ("_search_daily_view", "_search_daily_brief", "_monitor_context"):
            setattr(handler, name, getattr(panel.PanelHandler, name).__get__(handler))
        handler._view = lambda: (object(), "", 0.0)
        handler._runs = lambda: ([], "")
        handler._balances = lambda: ([], "")
        handler._outages = lambda _b: []
        handler._streaks = lambda _r: None
        handler._session_token = lambda: ""
        handler._paste_reminder = lambda: ""
        handler._manual_section = lambda _o, paste="": {}
        with unittest.mock.patch.object(panel, "csrf_token", lambda *_a: ""):
            self.assertEqual(panel.PanelHandler._page(handler), "page")
        self.assertIn("个前 3 页都拿到了", seen.get("search_daily_html", ""))

    def test_the_monitor_page_shows_it(self):
        from tests.test_design import render
        html = render()
        self.assertIn("今天的日检拿没拿到页", html)
        self.assertLess(html.index("今天的日检拿没拿到页"), html.index("id=trial>"))
        text = re.sub(r"<[^>]+>", "", html)
        self.assertNotIn("今天的日检拿没拿到页（每天一次", text.split("搜索可见试跑")[0])


if __name__ == "__main__":
    unittest.main()
