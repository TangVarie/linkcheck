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
    """手写一份结果：items 是 (K 编号, 拿到几页, 翻全了没有, 哪张表)。"""
    tables: dict[str, list] = {}
    for k, pages, complete, table in items:
        tables.setdefault(table, []).append({"k": k, "word": "占位", "pages": pages,
                                             "complete": complete, "ours": 0})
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
        self.assertIn("<span class=num>1</span> 个词：<span class=num>1</span> 个前 3 页都拿到了。", html)
        self.assertIn("查完了", html)
        self.assertIn("搜索那边是通的，可以按下面第 1 步做", html)
        self.assertNotIn("class=note", html)
        self.assertNotIn("一页没拿到", html)

    def test_a_tikhub_outage_is_red_and_says_wait_an_hour(self):
        day = Day()
        day.sender = Sender(default=outage_400)
        day.run(one_table())
        html = brief(day)
        self.assertIn("<div class='note bad'>", html)
        self.assertIn("<span class=num>1</span> 个一页没拿到", html)
        self.assertIn("一页都没拿到：TikHub 搜索这会儿多半不通，下面试跑点了也拿不到", html)
        self.assertIn("等至少一个小时", html)
        self.assertIn("今天有 <span class=num>1</span> 次 TikHub 回了「这次不扣费」的 400", html)
        self.assertIn("还没查完", html, "整段 400 不算一遍，今天没查完")

    def test_some_pages_missing_is_amber(self):
        day = Day()
        day.sender = Sender(default=page_2_fails)
        day.run(one_table())
        html = brief(day)
        self.assertIn("<div class=note>", html)
        self.assertIn("<span class=num>1</span> 个只拿到一部分", html)
        self.assertIn("等日检补完", html)

    def test_a_word_in_two_tables_counts_once(self):
        html = search_daily_view.monitor_brief(view_of(words(
            ("K01", 3, True, "甲"), ("K01", 3, True, "乙"), ("K02", 0, False, "乙"),
            ("K03", 1, False, "甲"))))
        self.assertIn("<span class=num>3</span> 个词：<span class=num>1</span> 个前 3 页都拿到了"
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
        self.assertIn("今天（12-09）的还没开始", early)
        self.assertNotIn("个词", early, "不拿昨天的数冒充今天的")
        late = search_daily_view.monitor_brief(view_of(text, now=bj(9, 13)))
        self.assertIn("今天（12-09）的还没写出来", late)
        self.assertIn("<div class=note>", late)
        busy = search_daily_view.monitor_brief(view_of(text, now=bj(9, 13), refreshing=True))
        self.assertIn("后台正在重读", busy)

    def test_off_unwired_capped_and_empty(self):
        self.assertEqual(search_daily_view.monitor_brief(None), "", "没接登记表：不摆")
        off = search_daily_view.monitor_brief(view_of(None, cap=None))
        self.assertIn("日检没开", off)
        self.assertIn("试跑照常能点", off)
        self.assertIn("还没有日检结果", search_daily_view.monitor_brief(view_of(None)))
        self.assertIn("还在读", search_daily_view.monitor_brief(view_of(None, loading=True)))
        capped = json.loads(words(("K01", 3, True, "甲")))
        capped["month"].update(capped="本月上限 ¥100 到了", capped_at=NOON)
        self.assertIn("本月上限到了", search_daily_view.monitor_brief(
            view_of(json.dumps(capped, ensure_ascii=False))))
        empty = search_daily_view.monitor_brief(view_of(words()))
        self.assertIn("今天没有要查的词", empty)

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
        for name in ("_search_daily_view", "_search_daily_brief"):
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
