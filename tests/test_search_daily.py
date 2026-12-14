"""搜索可见日检（search_daily.py）：sweep 收尾每天一次、每月上限、租约、只在策略面板上看。

全部离线。飞书是内存里的「面板设置」表 + 几张业务表的替身，发请求的那一下是
`test_search_trial.Sender`，钟都是停住的（北京时间 2026-12-08 12:00）。词、表名都是占位的
（「占位词甲」「甲表」），笔记 ID 是造的。
"""

import ast
import contextlib
import copy
import io
import json
import pathlib
import signal
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest import mock
from urllib.parse import parse_qs, urlparse

import cli
from tests.test_panel import GOOD_PASSWORD, _called_names
from tests.test_search_trial import KEY, Sender, TrialTable, by_page, item, nid, ok, page_of
from tests.test_trial_panel import Clock, SettingsTable, settings_store
from xhsearch import (panel, panel_settings, panel_view, search_daily, search_daily_view,
                      summary, transport, trial, visibility)
from xhsearch.config import Settings

BJ = timezone(timedelta(hours=8))
WORD_A, WORD_B = "占位词甲", "占位词乙"
LABEL_A, LABEL_B = "甲表", "乙表"
BASE = "https://x.feishu.cn"
PRICE = trial.search_price()


def bj(day: int, hour: int = 12, minute: int = 0, *, month: int = 12, year: int = 2026) -> float:
    return datetime(year, month, day, hour, minute, tzinfo=BJ).timestamp()


NOON = bj(8)


class DailyTable(SettingsTable):
    """「面板设置」的替身，多一个删行（日检删自己用过的租约座位），行号不会重复。"""

    def __init__(self):
        super().__init__()
        self._next = 0

    def batch_create(self, records, *, client_token):
        ids = []
        for record in records:
            fields = dict(record["fields"])
            self._check(fields[panel_settings.COL_KEY], fields[panel_settings.COL_VALUE])
            self._next += 1
            rid = f"rec{self._next}"
            self.rows.append({"record_id": rid, "fields": fields})
            ids.append(rid)
        return ids

    def batch_delete(self, record_ids):
        gone = set(record_ids)
        before = len(self.rows)
        self.rows = [r for r in self.rows if r["record_id"] not in gone]
        return before - len(self.rows)

    def prefixed(self, prefix: str) -> dict:
        return {r["fields"][panel_settings.COL_KEY]: r["fields"][panel_settings.COL_VALUE]
                for r in self.rows if r["fields"][panel_settings.COL_KEY].startswith(prefix)}


def logged_store(table, sink: list) -> panel_settings.SettingsStore:
    """和 `settings_store` 一样，但把 SettingsStore 自己打的日志也收下来（看它有没有打值）。"""
    workspace = mock.Mock()
    workspace.list_tables.return_value = [{"table_id": "tblSET",
                                           "name": panel_settings.TABLE_NAME}]
    return panel_settings.SettingsStore(workspace, lambda _app, _table: table, "bascnREG",
                                        log=lambda *a: sink.append(" ".join(map(str, a))))


def record(n: int, words, age_days: float, *, now: float = NOON, monitored: bool = True) -> dict:
    """`monitored=False`：「是否巡查」没勾——飞书对没勾的复选框不返回那一格，这里也就不放。"""
    f = Settings().fields
    fields = {f.link: f"https://www.xiaohongshu.com/explore/{nid(n)}",
              f.publish_time: int((now - age_days * 86400) * 1000),
              f.search_keywords: words}
    if monitored:
        fields[f.monitoring] = True
    return {"record_id": f"rec{n}", "fields": fields}


def biz(records, *, table_id="tblA", app_token="bascnA"):
    table = TrialTable(records, table_id=table_id)
    table.app_token = app_token
    return table


def query(request) -> dict:
    return {k: v[0] for k, v in parse_qs(urlparse(request.url).query).items()}


def fail_500(_request):
    return transport.Response(500, "application/json", "{}")


class Day:
    """一个「cron 容器」看日检：同一张「面板设置」表，每跑一次都是一个新进程（新的 SettingsStore）。"""

    def __init__(self, *, at: float = NOON, cap: float = 100.0):
        self.table = DailyTable()
        self.clock = Clock(at)
        self.mono = Clock(1000.0)
        self.cap = cap
        self.logs: list[str] = []
        self.store_logs: list[str] = []
        self.sleeps: list[float] = []
        self.sender = Sender(default=by_page)

    def run(self, tables, **kwargs):
        kwargs.setdefault("cap", self.cap)
        kwargs.setdefault("send", self.sender)
        store = kwargs.pop("store", None) or logged_store(self.table, self.store_logs)
        return search_daily.run_day(
            settings_store=store, tables=tables, settings=Settings(), api_key=KEY,
            now=self.clock, monotonic=self.mono, sleep=self.sleeps.append,
            resolver=lambda: (lambda _url: None), log=self.logs.append, **kwargs)

    def state(self):
        return search_daily.make_store(settings_store(self.table)).load_state()

    def result(self) -> dict:
        return json.loads(self.table.value(search_daily.KEY_RESULT))

    def mark(self) -> dict:
        return json.loads(self.table.value(search_daily.KEY_MARK))

    def leases(self) -> dict:
        return self.table.prefixed(search_daily.KEY_PREFIX + "lease.")


def one_table(*posts, words=WORD_A, label=LABEL_A, table_id="tblA"):
    posts = posts or ((105, 5),)
    return [(label, biz([record(n, words, age) for n, age in posts], table_id=table_id))]


def many_words(count: int, tag: str = "") -> str:
    return "，".join(f"占位词{tag}{i:02d}" for i in range(count))


def rate_limited(_request):
    return transport.Response(429, "application/json", "{}", retry_after=1.0)


def page_2_fails(request):
    return fail_500(request) if query(request)["page"] == "2" else by_page(request)


class ResultWriteFails:
    """「面板设置」照常读写，只有写日检结果那一格时飞书一时写不进。"""

    def __init__(self, inner):
        self.inner = inner

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def write_text(self, key, text, **kwargs):
        if key == search_daily.KEY_RESULT:
            raise RuntimeError("飞书一时写不进（测试造的）")
        return self.inner.write_text(key, text, **kwargs)


class LedgerWriteFailsAfterResult:
    """结果那一格写进去了，之后存账本（清单那一格）时飞书一时写不进。"""

    def __init__(self, inner):
        self.inner = inner
        self.result_written = False

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def write_text(self, key, text, **kwargs):
        if key == search_daily.KEY_PREFIX + "manifest" and self.result_written:
            raise RuntimeError("飞书一时写不进（测试造的）")
        out = self.inner.write_text(key, text, **kwargs)
        self.result_written = self.result_written or key == search_daily.KEY_RESULT
        return out


class Killed(BaseException):
    """cli 的硬闹钟（`_DailyOverrun`）那样的：不是 Exception，谁也不接。"""


class ResultWriteKilled(ResultWriteFails):
    """写结果那一格时飞书卡住、硬闹钟响了。"""

    def write_text(self, key, text, **kwargs):
        if key == search_daily.KEY_RESULT:
            raise Killed()
        return self.inner.write_text(key, text, **kwargs)


class TableReadFails:
    """业务表一时读不到（飞书出错）：读字段列表就失败。"""

    def __init__(self, inner):
        self.inner = inner

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def fields_meta(self):
        raise RuntimeError("飞书一时读不到（测试造的）")


class SlowWrites(ResultWriteFails):
    """「面板设置」每写一格，钟走 `seconds` 秒（一趟飞书）。"""

    def __init__(self, inner, clock, seconds):
        super().__init__(inner)
        self.clock, self.seconds = clock, seconds

    def write_text(self, key, text, **kwargs):
        self.clock.at += self.seconds
        return self.inner.write_text(key, text, **kwargs)


# ---------- 开关、几点、哪一天 ----------


class TestGates(unittest.TestCase):
    def test_cap_unset_blank_or_zero_is_off(self):
        for env in ({}, {search_daily.ENV: ""}, {search_daily.ENV: "  "},
                    {search_daily.ENV: "0"}, {search_daily.ENV: "0.0"}):
            self.assertEqual(search_daily.monthly_cap(env), (None, ""), env)

    def test_cap_unparsable_or_negative_is_off_and_says_so(self):
        for raw in ("一百", "100元", "-5", "nan", "inf", "1e400"):
            cap, problem = search_daily.monthly_cap({search_daily.ENV: raw})
            self.assertIsNone(cap, raw)
            self.assertIn(search_daily.ENV, problem)
            self.assertIn("没开", problem)

    def test_a_cap_above_the_sanity_maximum_is_off(self):
        """100 多敲一个 0 不该悄悄放出十倍的钱。"""
        cap, problem = search_daily.monthly_cap({search_daily.ENV: "10000"})
        self.assertIsNone(cap)
        self.assertIn("最多 5000", problem)
        self.assertEqual(search_daily.monthly_cap({search_daily.ENV: "5000"}), (5000.0, ""))

    def test_cap_positive_number_is_on(self):
        self.assertEqual(search_daily.monthly_cap({search_daily.ENV: " 100 "}), (100.0, ""))
        self.assertEqual(search_daily.monthly_cap({search_daily.ENV: "12.5"}), (12.5, ""))

    def test_before_11_beijing_touches_no_table_and_sends_nothing(self):
        day = Day(at=bj(8, 10, 59))
        table = biz([record(105, WORD_A, 5)])
        table.fields_meta = mock.Mock(side_effect=AssertionError("11 点以前不该读业务表"))
        outcome = day.run([(LABEL_A, table)])
        self.assertEqual(outcome.status, "early")
        self.assertEqual((day.table.searches, day.table.writes, day.sender.requests), (0, [], []))

    def test_after_11_each_word_gets_three_pages_of_the_comprehensive_sort(self):
        day = Day(at=bj(8, 11, 0))
        outcome = day.run(one_table())
        self.assertEqual((outcome.status, outcome.requests), ("ran", 3))
        asked = [query(r) for r in day.sender.requests]
        self.assertEqual([q["page"] for q in asked], ["1", "2", "3"])
        self.assertEqual({q["sort_type"] for q in asked}, {"general"})
        self.assertEqual({q["keyword"] for q in asked}, {WORD_A})
        self.assertTrue(day.mark()["done"])
        self.assertTrue(day.result()["today"]["done"])

    def test_a_finished_day_is_not_run_again_the_same_day(self):
        day = Day()
        day.run(one_table())
        writes, searches, seats = len(day.table.writes), day.table.searches, day.leases()
        day.clock.at += 3600
        outcome = day.run(one_table())
        self.assertEqual((outcome.status, outcome.requests), ("done", 0))
        self.assertEqual(len(day.sender.requests), 3)
        self.assertEqual(len(day.table.writes), writes, "查完的那一天不该再写租约")
        self.assertEqual(day.leases(), seats)
        self.assertEqual(day.table.searches, searches + 1, "只读「今天查完没有」那一格")

    def test_the_next_day_runs_again_and_keeps_only_todays_pages(self):
        day = Day()
        day.run(one_table())
        day.clock.at = bj(9, 11, 30)
        outcome = day.run(one_table((105, 6), ))
        self.assertEqual(outcome.requests, 3)
        pages = day.state().data["pages"]
        self.assertEqual(len(pages), 3)
        self.assertTrue(all(k.startswith("day-2026-12-09|") for k in pages), list(pages))
        self.assertEqual(day.state().data["day_calls"], 3)
        self.assertEqual(day.state().calls, 6, "这个月的账是累计的")

    def test_the_state_done_flag_wins_over_a_stale_mark(self):
        day = Day()
        day.run(one_table())
        # 「今天查完没有」那一格被人删了 / 写丢了：账本说查完了，就不再查，补上那一格。
        store = settings_store(day.table)
        store.write_text(search_daily.KEY_MARK, "")
        outcome = day.run(one_table())
        self.assertEqual((outcome.status, outcome.requests), ("done", 0))
        self.assertEqual(len(day.sender.requests), 3)
        self.assertTrue(day.mark()["done"])

    def test_no_store_or_no_key_sends_nothing(self):
        day = Day()
        outcome = search_daily.run_day(cap=100.0, settings_store=None, tables=one_table(),
                                       settings=Settings(), api_key=KEY, now=day.clock,
                                       send=day.sender, log=day.logs.append)
        self.assertEqual(outcome.status, "no_store")
        outcome = search_daily.run_day(cap=100.0, settings_store=settings_store(day.table),
                                       tables=one_table(), settings=Settings(), api_key="",
                                       now=day.clock, send=day.sender, log=day.logs.append)
        self.assertEqual(outcome.status, "no_key")
        self.assertEqual((day.sender.requests, day.table.searches), ([], 0))

    def test_without_the_registry_this_round_nothing_is_read_or_marked(self):
        """这一轮没读到登记表（巡查退回了环境变量里的表清单）：不知道哪几张表开了「搜索检查」，
        不能当成「一张都没开」把今天记成查完了。"""
        day = Day()
        outcome = day.run(None)
        self.assertEqual(outcome.status, "no_tables")
        self.assertEqual((day.table.searches, day.table.writes, day.sender.requests), (0, [], []))

    def test_a_clock_behind_the_ledger_sends_nothing_and_keeps_the_month(self):
        day = Day()
        day.run(one_table())
        day.clock.at = bj(30, month=11)
        outcome = day.run(one_table((105, 5), ))
        self.assertEqual((outcome.status, outcome.requests), ("ledger_error", 0))
        state = day.state()
        self.assertEqual((state.data["month"], state.calls, state.data["day"]),
                         ("2026-12", 3, "2026-12-08"))
        self.assertTrue(any("钟比账本里记的还早" in line for line in day.logs))


# ---------- 哪些帖子、哪些词、名次 ----------


class TestMatching(unittest.TestCase):
    def test_only_posts_published_3_to_14_days_ago_are_counted(self):
        day = Day()
        day.run(one_table((102, 2), (103, 3), (114, 14), (115, 15)))
        counts = day.result()["today"]["tables"][0]["counts"]
        self.assertEqual(counts["帖子"], 2)
        # 按北京时间的日历日算：08 日 00:30 看，05 日 23:59 发的是 3 天前。
        accept = search_daily.in_window("2026-12-08")
        self.assertTrue(accept(int(bj(5, 23, 59) * 1000)))
        self.assertFalse(accept(int(bj(6, 0, 1) * 1000)))
        self.assertTrue(accept(int(bj(24, 0, 1, month=11) * 1000)))
        self.assertFalse(accept(int(bj(23, 23, 59, month=11) * 1000)))

    def test_a_table_without_an_in_window_post_spends_nothing_on_its_words(self):
        day = Day()
        tables = [*one_table(), *one_table((150, 20), words=WORD_B, label=LABEL_B, table_id="tblB")]
        day.run(tables)
        self.assertEqual({query(r)["keyword"] for r in day.sender.requests}, {WORD_A})
        second = day.result()["today"]["tables"][1]
        self.assertEqual((second["counts"]["词"], second["counts"]["帖子"], second["words"]), (0, 0, []))

    # —— 帖子只算勾了「是否巡查」的行；词还是整张表的 ——

    def test_an_unchecked_post_is_not_counted_and_spends_nothing(self):
        """一张表只有一篇没勾「是否巡查」、发布 5 天的帖子：它的词不查、一分钱不花，也不算一篇帖子。
        表里有这一列、这一格飞书没返回 = 没勾（和 panel 读表一个分法）。"""
        day = Day()
        table = biz([record(105, WORD_A, 5, monitored=False)])
        self.assertIn(Settings().fields.monitoring, table.fields_meta())
        outcome = day.run([(LABEL_A, table)])
        self.assertEqual((outcome.status, outcome.requests, day.sender.requests), ("ran", 0, []))
        self.assertIn("帖子 0 篇", outcome.line)
        entry = day.result()["today"]["tables"][0]
        self.assertEqual((entry["counts"]["词"], entry["counts"]["帖子"], entry["words_total"]), (0, 0, 1))
        self.assertEqual(entry["skipped"], {visibility.SKIP_UNMONITORED: 1})
        html = search_daily_view.section(search_daily.view(
            day.table.value(search_daily.KEY_RESULT), cap=100.0, problem="", feishu_base=BASE,
            now=NOON))
        self.assertIn("发布 3–14 天、勾了巡查的帖子一篇都没有", html)

    def test_a_table_whose_rows_are_all_unchecked_spends_nothing_next_to_a_checked_one(self):
        """甲表的行全没勾：甲表的词一个都不查；乙表勾着的照常查。"""
        day = Day()
        tables = [(LABEL_A, biz([record(105, WORD_A, 5, monitored=False),
                                 record(106, WORD_A, 8, monitored=False)])),
                  *one_table((210, 6), words=WORD_B, label=LABEL_B, table_id="tblB")]
        outcome = day.run(tables)
        self.assertEqual(outcome.requests, 3)
        self.assertEqual({query(r)["keyword"] for r in day.sender.requests}, {WORD_B})
        first, second = day.result()["today"]["tables"]
        self.assertEqual((first["counts"]["帖子"], first["skipped"]), (0, {visibility.SKIP_UNMONITORED: 2}))
        self.assertEqual((second["counts"]["帖子"], second["counts"]["21到40"]), (1, 1))

    def test_words_on_an_unchecked_row_still_count_for_the_table(self):
        """词是整张表的：只写在没勾的那一行上的词照样查，拿去对勾着的帖子；没勾的那篇不算
        （它在第 1 页上也不算搜到）。"""
        day = Day()
        table = biz([record(105, "", 5), record(106, WORD_A, 5, monitored=False)])
        outcome = day.run([(LABEL_A, table)])
        self.assertEqual(outcome.requests, 3)
        self.assertEqual({query(r)["keyword"] for r in day.sender.requests}, {WORD_A})
        entry = day.result()["today"]["tables"][0]
        self.assertEqual((entry["counts"]["词"], entry["counts"]["帖子"], entry["counts"]["前20"]), (1, 1, 1))
        self.assertEqual([f["note_id"] for f in entry["found"]], [nid(105)])

    def test_a_table_without_the_monitoring_column_counts_every_row(self):
        """表里根本没有「是否巡查」这一列：分不出来，照旧每一行都算（和 panel 一样）。"""
        day = Day()
        table = biz([record(105, WORD_A, 5, monitored=False)])
        del table._meta[Settings().fields.monitoring]
        outcome = day.run([(LABEL_A, table)])
        self.assertEqual(outcome.requests, 3)
        self.assertEqual(day.result()["today"]["tables"][0]["counts"]["帖子"], 1)

    def test_the_trial_still_counts_unchecked_rows(self):
        """读表给的 `Row.monitoring` 照实（有这一列：没返回那一格 = 没勾；没这一列：都算在管）；
        试跑不传 `monitored_only`，行为不变：没勾的行照样拿去对。日检传了，没勾的短链也不展开。"""
        f = Settings().fields
        table = biz([record(105, WORD_A, 5), record(106, WORD_A, 5, monitored=False)])
        read = trial.read_tables([(LABEL_A, table)], Settings())[0]
        self.assertEqual([row.monitoring for row, _cell in read.pairs], [True, False])
        info = visibility.intake([read.pairs], resolve=lambda _url: None)
        self.assertEqual(([p.note_id for p in info.posts], info.keywords),
                         ([nid(105), nid(106)], [WORD_A]))
        no_column = biz([record(106, WORD_A, 5, monitored=False)])
        del no_column._meta[f.monitoring]
        read = trial.read_tables([(LABEL_A, no_column)], Settings())[0]
        self.assertEqual([row.monitoring for row, _cell in read.pairs], [True])

        short = record(107, WORD_A, 5, monitored=False)
        short["fields"][f.link] = "https://xhslink.com/a/abc"
        read = trial.read_tables([(LABEL_A, biz([record(105, WORD_A, 5), short]))], Settings())[0]
        expanded = []
        info = visibility.intake([read.pairs], resolve=expanded.append, monitored_only=True)
        self.assertEqual(([p.note_id for p in info.posts], expanded), ([nid(105)], []))
        self.assertEqual(info.skipped, {visibility.SKIP_UNMONITORED: 1})

    def test_only_the_first_15_words_of_a_table_are_searched_and_the_rest_are_counted(self):
        day = Day()
        cell = "，".join(f"占位词{i:02d}" for i in range(1, 18))
        outcome = day.run(one_table(words=cell))
        searched = []
        for request in day.sender.requests:
            if query(request)["keyword"] not in searched:
                searched.append(query(request)["keyword"])
        self.assertEqual(searched, [f"占位词{i:02d}" for i in range(1, 16)])
        self.assertEqual(outcome.requests, 45)
        table = day.result()["today"]["tables"][0]
        self.assertEqual((table["words_total"], table["capped"], table["counts"]["词"]), (17, 2, 15))
        self.assertIn("多出来的 2 个没查", outcome.line)

    def test_a_word_written_in_two_tables_is_searched_once(self):
        day = Day()
        tables = [*one_table((105, 5)), *one_table((210, 6), label=LABEL_B, table_id="tblB")]
        outcome = day.run(tables)
        self.assertEqual(outcome.requests, 3)
        first, second = day.result()["today"]["tables"]
        self.assertEqual((first["counts"]["前20"], second["counts"]["21到40"]), (1, 1))

    def test_rank_bands_top20_21_40_later_paid_and_not_found(self):
        def with_ad(request):
            page = int(query(request)["page"])
            return ok(page_of(page * 100) + ([item(998, kind="ads")] if page == 1 else []))
        day = Day()
        day.sender = Sender(default=with_ad)
        day.run(one_table((105, 5), (210, 5), (305, 5), (998, 5), (999, 5)))
        table = day.result()["today"]["tables"][0]
        self.assertEqual(table["counts"], {"词": 1, "帖子": 5, "前20": 1, "21到40": 1, "40以后": 1,
                                           "付费位": 1, "没搜到": 1, "没查全": 0})
        self.assertEqual([(f["rank"], f["note_id"]) for f in table["found"]],
                         [(6, nid(105)), (31, nid(210)), (46, nid(305))])
        self.assertEqual(table["words"][0]["ours"], 3)

    def test_a_failed_page_makes_unfound_posts_incomplete_not_not_found(self):
        day = Day()
        day.sender = Sender([ok(page_of(100)), fail_500(None), fail_500(None)])
        outcome = day.run(one_table((105, 5), (999, 5)))
        self.assertEqual(outcome.requests, 3, "第 2 页失败重试一次，第 3 页不翻")
        counts = day.result()["today"]["tables"][0]["counts"]
        self.assertEqual((counts["前20"], counts["没查全"], counts["没搜到"]), (1, 1, 0))
        self.assertFalse(day.mark()["done"])

    def test_a_failed_page_is_retried_once_in_a_second_pass_and_then_the_day_is_done(self):
        day = Day()
        day.sender = Sender([ok(page_of(100)), fail_500(None), fail_500(None)], default=by_page)
        day.run(one_table((105, 5), (999, 5)))
        outcome = day.run(one_table((105, 5), (999, 5)))
        self.assertEqual(outcome.requests, 2, "第二遍只补第 2、3 页")
        self.assertTrue(day.mark()["done"])
        counts = day.result()["today"]["tables"][0]["counts"]
        self.assertEqual((counts["没查全"], counts["没搜到"]), (0, 1))
        self.assertEqual(day.run(one_table()).status, "done")
        self.assertEqual(len(day.sender.requests), 5)

    def test_a_rate_limited_stop_is_not_a_pass_and_a_later_run_finishes_the_words(self):
        tables = one_table(words=many_words(15))
        day = Day()

        def limited_after(pages):
            sent = []

            def send(request, timeout):
                sent.append(request)
                return by_page(request) if len(sent) <= pages else rate_limited(request)
            return send
        first = day.run(tables, send=limited_after(4))           # 拿到 4 页，然后被限流两次
        self.assertEqual((first.status, first.requests), ("ran", 6))
        self.assertIn("被限流了两次", first.line)
        day.clock.at += 300
        second = day.run(tables, send=limited_after(1))          # 5 分钟后：1 页，又被限流两次
        self.assertEqual(second.requests, 3)
        self.assertFalse(day.mark()["done"], "两次短暂的限流不能把一整天记成查完：后面 13 个词还没试过")
        self.assertEqual(day.mark()["misses"], 0, "拿到了新的页，算有进展")
        self.assertEqual(day.state().data["passes"], 0)
        day.clock.at += 300
        third = day.run(tables)                                  # 限流过去了：只补没拿到的页
        # K02 被限流的那四次也是它的：1 + 2 + 1 + 2 = 6 次用满了，它的第 3 页今天不再补。
        self.assertEqual(day.state().word_calls(visibility.keyword_hash(f"占位词{1:02d}")), 6)
        self.assertEqual(third.requests, 15 * 3 - 5 - 1)
        self.assertTrue(day.mark()["done"])
        self.assertIn("今天的请求次数用满了", day.result()["today"]["note"])
        self.assertEqual(day.result()["today"]["tables"][0]["counts"]["没查全"], 0)

    def test_a_run_that_keeps_stopping_at_tikhub_gives_up_for_the_day_after_six_tries(self):
        day = Day()
        day.sender = Sender(default=rate_limited)
        tables = one_table(words=many_words(3))
        statuses = [day.run(tables).status for _ in range(search_daily.MAX_MISSES)]
        self.assertEqual(statuses, ["ran"] * search_daily.MAX_MISSES)
        self.assertFalse(day.mark()["done"])
        self.assertTrue(any("今天不再试" in line for line in day.logs))
        self.assertEqual(day.run(tables).status, "gave_up")
        self.assertEqual(len(day.sender.requests), 2 * search_daily.MAX_MISSES, "每次第 1 页被限流两次就停")

    def test_an_unreadable_table_keeps_the_day_open_and_gives_up_after_six_tries(self):
        broken = biz([])
        broken.fields_meta = mock.Mock(side_effect=RuntimeError("读不到（测试造的）"))
        day = Day()
        statuses = [day.run([(LABEL_A, broken)]).status for _ in range(search_daily.MAX_MISSES)]
        self.assertEqual(statuses, ["ran"] * search_daily.MAX_MISSES)
        self.assertFalse(day.mark()["done"])
        self.assertEqual(day.result()["today"]["tables"][0]["column"], trial.UNREADABLE)
        self.assertTrue(any("今天不再试" in line for line in day.logs))
        writes = len(day.table.writes)
        self.assertEqual(day.run([(LABEL_A, broken)]).status, "gave_up")
        self.assertEqual(len(day.table.writes), writes)
        html = search_daily_view.section(search_daily.view(
            day.table.value(search_daily.KEY_RESULT), cap=100.0, problem="", feishu_base=BASE,
            now=NOON))
        self.assertIn("这张表这一次没读到", html)
        self.assertEqual(day.state().data["passes"], 0, "一个词都没查，一遍都不算")

    # —— 有表没读到的那一次不算一遍：读到以后它的词照样有两遍 ——

    def test_a_run_whose_table_could_not_be_read_is_not_a_pass(self):
        """甲表头一次一时读不到：它的词一个都没查，这一次不算一遍。读到以后第一遍里第 2 页失败的，
        同一天照样有第二遍去补；算了的话第二遍还没来就记成查完了，那一篇今天一直是「没查全」。"""
        day = Day()
        tables = one_table((105, 5), (999, 5))
        (label, table), = tables
        first = day.run([(label, TableReadFails(table))])
        self.assertEqual((first.status, first.requests), ("ran", 0))
        self.assertEqual(day.state().data["passes"], 0, "一个词都没查，不算一遍")
        self.assertFalse(day.mark()["done"])
        day.clock.at += 300
        day.sender = Sender([ok(page_of(100)), fail_500(None), fail_500(None)], default=by_page)
        second = day.run(tables)                      # 读到了：第 1 页拿到，第 2 页失败两次
        self.assertEqual(second.requests, 3)
        self.assertEqual(day.state().data["passes"], 1)
        self.assertFalse(day.mark()["done"], "这才是第一遍：第 2 页同一天还要再补一次")
        self.assertEqual(day.result()["today"]["tables"][0]["counts"]["没查全"], 1)
        day.clock.at += 300
        third = day.run(tables)
        self.assertEqual((third.status, third.requests), ("ran", 2), "第二遍只补第 2、3 页")
        self.assertTrue(day.mark()["done"])
        today = day.result()["today"]
        self.assertEqual((today["tables"][0]["counts"]["没查全"], today["tables"][0]["counts"]["没搜到"]),
                         (0, 1))
        self.assertEqual((today["passes"], today["done"]), (2, True))
        self.assertFalse(day.mark()["unpublished"])
        self.assertEqual(day.run(tables).status, "done")
        self.assertEqual(len(day.sender.requests), 5)

    def test_runs_while_a_table_cannot_be_read_do_not_use_up_its_words_passes(self):
        """乙表照常查、甲表一时读不到的那几次也不算一遍：甲表读到以后它的词照样有两遍。
        乙表的词多来几次也只补没拿到的页，每个词一天 6 次的上限照样管着。"""
        day = Day()
        tables = [*one_table((105, 5), (999, 5)),
                  *one_table((210, 6), words=WORD_B, label=LABEL_B, table_id="tblB")]
        (label_a, table_a), (label_b, table_b) = tables
        partial = [(label_a, TableReadFails(table_a)), (label_b, table_b)]
        for _ in range(3):
            day.run(partial)
            day.clock.at += 300
        self.assertEqual(len(day.sender.requests), 3, "乙表的词 3 页拿全了，后面几次一页都不再花")
        self.assertEqual(day.state().data["passes"], 0)
        self.assertFalse(day.mark()["done"])
        self.assertEqual(list(day.result()["history"][0]["tables"]), ["bascnA|tblB"])
        day.sender = Sender([ok(page_of(100)), fail_500(None), fail_500(None)], default=by_page)
        day.run(tables)                               # 甲表读到了：第 2 页失败两次
        self.assertFalse(day.mark()["done"], "甲表的词这才是第一遍")
        day.clock.at += 300
        last = day.run(tables)
        self.assertEqual(last.requests, 2, "第二遍只补甲表那个词的第 2、3 页")
        self.assertTrue(day.mark()["done"])
        self.assertEqual([t["counts"]["没查全"] for t in day.result()["today"]["tables"]], [0, 0])
        self.assertEqual(sorted(day.result()["history"][0]["tables"]), ["bascnA|tblA", "bascnA|tblB"])
        self.assertFalse(day.mark()["unpublished"])

    def test_a_table_unreadable_all_day_still_bounds_what_the_other_tables_words_spend(self):
        """甲表一整天读不到、乙表的词第 2 页一直失败：那几次都不算一遍，今天也一直不算查完，
        可乙表那个词一天最多 6 次；用满了以后一个请求都不发，连着 6 次没进展就今天不再试。"""
        day = Day()
        tables = [*one_table((105, 5), label=LABEL_A),
                  *one_table((210, 6), (999, 6), words=WORD_B, label=LABEL_B, table_id="tblB")]
        (label_a, table_a), (label_b, table_b) = tables
        partial = [(label_a, TableReadFails(table_a)), (label_b, table_b)]
        day.sender = Sender(default=page_2_fails)
        statuses = []
        for _ in range(20):
            statuses.append(day.run(partial).status)
            day.clock.at += 300
            if statuses[-1] == "gave_up":
                break
        self.assertEqual(statuses[-1], "gave_up")
        self.assertEqual(len(day.sender.requests), search_daily.CALLS_PER_WORD_PER_DAY)
        self.assertEqual(day.state().word_calls(visibility.keyword_hash(WORD_B)),
                         search_daily.CALLS_PER_WORD_PER_DAY)
        self.assertEqual(day.state().data["passes"], 0)
        self.assertFalse(day.mark()["done"])
        self.assertTrue(day.state().data["unpublished"], "甲表没读到：写进去的那一份不全，记号不清")


# ---------- 钱 ----------


class TestMoney(unittest.TestCase):
    def test_the_charge_is_in_the_table_before_the_request_leaves(self):
        day = Day()
        seen = []

        def sender(request, timeout):
            seen.append(day.state().calls)
            return by_page(request)
        day.run(one_table(), send=sender)
        self.assertEqual(seen, [1, 2, 3])

    def test_a_failed_request_stays_charged(self):
        day = Day()
        day.sender = Sender(default=fail_500)
        outcome = day.run(one_table())
        self.assertEqual(outcome.requests, 2)
        state = day.state()
        self.assertEqual((state.calls, state.day_calls), (2, 2))
        self.assertAlmostEqual(state.yuan, 2 * PRICE)

    def test_a_not_sent_request_is_refunded(self):
        day = Day()
        day.sender = Sender(default=lambda _r: transport.Response(0, "", "网络错误", not_sent=True))
        outcome = day.run(one_table())
        self.assertEqual(outcome.requests, 0)
        self.assertEqual(len(day.sender.requests), 2)
        self.assertEqual((day.state().calls, day.state().yuan), (0, 0.0))
        self.assertFalse(day.mark()["done"])
        self.assertEqual(day.mark()["misses"], 1)

    def test_the_month_cap_stops_before_the_request_that_would_cross_it(self):
        day = Day(cap=round(PRICE * 2.5, 4))
        outcome = day.run(one_table())
        self.assertEqual(outcome.requests, 2)
        self.assertEqual(len(day.sender.requests), 2)
        self.assertEqual(day.state().data["capped"]["month"], "2026-12")
        self.assertIn("本月上限到了", outcome.line)
        self.assertEqual(day.mark()["capped"]["month"], "2026-12")
        self.assertTrue(day.result()["month"]["capped"])

    def test_a_capped_month_stays_stopped_on_later_days(self):
        day = Day(cap=round(PRICE * 2.5, 4))
        day.run(one_table())
        day.clock.at = bj(9)
        writes = len(day.table.writes)
        outcome = day.run(one_table((105, 6), ))
        self.assertEqual((outcome.status, outcome.requests), ("capped", 0))
        self.assertEqual(len(day.table.writes), writes)
        self.assertEqual(len(day.sender.requests), 2)

    def test_raising_the_cap_resumes_within_the_month(self):
        day = Day(cap=round(PRICE * 2.5, 4))
        day.run(one_table())
        outcome = day.run(one_table(), cap=100.0)
        self.assertEqual((outcome.status, outcome.requests), ("ran", 1))
        self.assertEqual(day.state().data["capped"], {})
        self.assertTrue(day.mark()["done"])

    def test_a_new_month_starts_a_fresh_ledger_and_keeps_the_last_one(self):
        day = Day(at=bj(31))
        day.run([(LABEL_A, biz([record(105, WORD_A, 5, now=day.clock.at)]))])
        day.clock.at = bj(1, month=1, year=2027)
        tables = [(LABEL_A, biz([record(105, WORD_A, 5, now=day.clock.at)]))]
        outcome = day.run(tables)
        self.assertEqual(outcome.requests, 3)
        state = day.state()
        self.assertEqual((state.data["month"], state.calls), ("2027-01", 3))
        self.assertEqual(state.data["months"]["2026-12"]["calls"], 3)
        self.assertEqual(day.result()["month"]["prev"]["2026-12"]["calls"], 3)

    def test_a_day_never_sends_more_than_six_requests_per_word(self):
        day = Day()
        day.sender = Sender(default=fail_500)

        def slow(request, timeout):
            day.mono.at += 250            # 每一次都慢：发完一次这一轮的时间就到了
            return day.sender(request, timeout)
        total = sum(day.run(one_table(), send=slow).requests for _ in range(10))
        self.assertEqual(total, search_daily.CALLS_PER_WORD_PER_DAY)
        self.assertEqual(day.state().day_calls, 6)
        self.assertTrue(day.mark()["done"])
        self.assertIn("今天的请求次数用满了", day.result()["today"]["note"])

    def test_the_daily_ledger_never_touches_the_trial_keys(self):
        day = Day()
        trial_state = trial.TrialStore(settings_store(day.table), log=lambda *_a: None).load_state()
        trial_state.charge(PRICE)
        trial_state.save()
        before = day.table.prefixed(trial.KEY_PREFIX)
        day.run(one_table())
        self.assertEqual(day.table.prefixed(trial.KEY_PREFIX), before)
        again = trial.TrialStore(settings_store(day.table), log=lambda *_a: None).load_state()
        self.assertEqual((again.calls, again.data["trial"]), (1, visibility.TRIAL_NAME))
        self.assertEqual(day.state().calls, 3, "日检那本账里没有试跑的那一次")
        self.assertEqual(day.state().data["trial"], search_daily.NAME)

    def test_a_word_that_keeps_failing_cannot_spend_the_other_words_allowance(self):
        """「每个词一天最多 6 次」按词算：第一个词的第 1 页一直被限流，每次接着跑又从它开始，
        它也只能花掉自己的 6 次，不能把后面几个词的次数花掉。按词的次数记在账本里，只有哈希。"""
        day = Day()
        day.sender = Sender(default=rate_limited)
        tables = one_table(words=many_words(3))
        for _ in range(search_daily.MAX_MISSES):
            day.run(tables)
        per_word = {}
        for request in day.sender.requests:
            word = query(request)["keyword"]
            per_word[word] = per_word.get(word, 0) + 1
        self.assertLessEqual(max(per_word.values()), search_daily.CALLS_PER_WORD_PER_DAY, per_word)
        self.assertEqual(day.state().data["word_calls"],
                         {visibility.keyword_hash(w): n for w, n in per_word.items()})

    def test_the_per_word_count_is_in_the_table_before_the_request_leaves(self):
        day = Day()
        seen = []

        def sender(request, timeout):
            seen.append(day.state().data["word_calls"].get(visibility.keyword_hash(WORD_A)))
            return by_page(request)
        day.run(one_table(), send=sender)
        self.assertEqual(seen, [1, 2, 3])

    def test_a_run_crossing_beijing_midnight_stops_before_the_next_paid_request(self):
        """跑到一半过了北京时间零点：零点以后发的请求不能记在前一天、前一个月的账上——下一次
        换月时它们跟着上个月归档，新的一个月从 0 算，等于多花出去。下一轮按新的一天从头查。"""
        day = Day(at=bj(31, 23, 59))
        tables = [(LABEL_A, biz([record(105, f"{WORD_A}，{WORD_B}", 5, now=day.clock.at)]))]
        sent_in = []

        def slow(request, timeout):
            sent_in.append(search_daily.beijing(day.clock())[0])
            day.clock.at += 25                    # 23:59:00、:25、:50，第 4 次就过了零点
            return by_page(request)
        outcome = day.run(tables, send=slow)
        self.assertEqual(sent_in, ["2026-12-31"] * len(sent_in), "零点以后不该再发")
        self.assertEqual(outcome.requests, 3)
        self.assertIn("零点", outcome.line)
        self.assertFalse(day.mark()["done"])
        state = day.state()
        self.assertEqual((state.data["month"], state.calls), ("2026-12", 3))
        day.clock.at = bj(1, 11, 0, month=1, year=2027)
        again = day.run(tables)
        self.assertEqual(again.requests, 6, "新的一天两个词从头查")
        state = day.state()
        self.assertEqual((state.data["month"], state.calls), ("2027-01", 6))
        self.assertEqual(state.data["months"]["2026-12"]["calls"], 3)

    def test_a_ledger_save_that_crosses_beijing_midnight_does_not_send(self):
        """「还能不能发」问过了（23:59 多），记账、存盘那几趟飞书走完已经过了零点：这一次不发、
        退账，不让一个零点以后的请求记在前一天、前一个月的账上。"""
        # 租约 2 写 + 首存 2 写 + 前 3 页各（预扣 1 写 + 落页 2 写）= 13 写（23:59:59 过 guard），第 4 次预扣第 14 写跨零点。
        day = Day(at=bj(31, 23, 59) + 46)
        tables = [(LABEL_A, biz([record(105, f"{WORD_A}，{WORD_B}", 5, now=day.clock.at)]))]
        sent_in = []

        def send(request, timeout):
            sent_in.append(search_daily.beijing(day.clock())[0])
            return by_page(request)
        slow = SlowWrites(logged_store(day.table, day.store_logs), day.clock, 1.0)
        outcome = day.run(tables, send=send, store=slow)
        self.assertEqual(search_daily.beijing(day.clock())[0], "2027-01-01")
        self.assertEqual(sent_in, ["2026-12-31"] * 3, "零点以后不该再发")
        self.assertEqual(outcome.requests, 3)
        self.assertIn("零点", outcome.line)
        state = day.state()
        self.assertEqual((state.data["month"], state.calls, state.day_calls), ("2026-12", 3, 3))
        self.assertEqual(sum(state.data["word_calls"].values()), 3, "没发的那一次退了")
        self.assertFalse(day.mark()["done"])


# ---------- 时间、两边同时跑 ----------


# ---------- TikHub 搜索回 400 ----------


# 2026-11-28、2026-12-09 TikHub 搜索那一组整段不通时回的原话（request_id 是造的）。
NO_CHARGE_TEXT = ("请求失败，请重试。请查看下方文档核对参数，使用默认演示参数测试，"
                  "并将响应 JSON 提交给支持团队。本次请求不会被扣费。")
RID_400 = "rid-400-synthetic"
WAIT_LINE = "⏸ 搜索可见日检：TikHub 搜索这会儿不通"


def tikhub_400(message: str):
    def send(_request=None):
        return transport.Response(400, "application/json", json.dumps(
            {"detail": {"code": 400, "request_id": RID_400, "message_zh": message}},
            ensure_ascii=False), RID_400)
    return send


outage_400 = tikhub_400(NO_CHARGE_TEXT)          # 写明不扣费
plain_400 = tikhub_400("请求失败，请重试")          # 没写


class TestTikHub400(unittest.TestCase):
    """2026-12-09 日检头一次真跑：TikHub 搜索那一组整段回 400「……本次请求不会被扣费」（评论、详情
    照常），两轮就把一整天记成查完了，一页没拿到、账上记了钱。"""

    def test_a_400_tikhub_says_is_not_charged_counts_the_call_but_books_no_money(self):
        day = Day()
        day.sender = Sender(default=outage_400)
        outcome = day.run(one_table())
        self.assertEqual((outcome.requests, len(day.sender.requests)), (1, 1),
                         "400 归 unknown，不重试；这个词后面的页不翻")
        self.assertEqual(outcome.yuan, 0.0)
        state = day.state()
        self.assertEqual((state.calls, state.day_calls, state.data["day_free"]), (1, 1, 1))
        self.assertEqual(state.word_calls(visibility.keyword_hash(WORD_A)), 1, "次数照算")
        self.assertEqual(state.yuan, 0.0)
        today = day.result()["today"]
        self.assertEqual((today["requests_today"], today["free_today"], today["yuan_today"]),
                         (1, 1, 0.0))
        self.assertEqual(day.result()["month"]["yuan"], 0.0)
        self.assertIn("这一次发了 1 次请求 ≈ ¥0.00（TikHub 写明不扣费的 1 次没记钱）", outcome.line)
        self.assertIn("  K01 第 1 页没拿到（unknown，HTTP 400），这个词后面的页先不翻；再跑一次会补"
                      "（TikHub 写明这次不扣费，没记钱）", day.logs)
        text = "\n".join(day.logs + day.store_logs)
        for secret in ("请求失败", "不会被扣费", RID_400):
            self.assertNotIn(secret, text, "对方的原话、request_id 不进公开日志")
        view = search_daily.view(day.table.value(search_daily.KEY_RESULT), cap=100.0, problem="",
                                 feishu_base=BASE, now=NOON)
        # 钱只在监控面板说（12-13 交接前）：策略面板那一块不写不扣费几次，监控面板那一小段写。
        self.assertNotIn("不扣费", search_daily_view.section(view))
        self.assertIn("其中 <span class=num>1</span> 次 TikHub 写明不扣费，没记钱",
                      search_daily_view.monitor_brief(view))

    def test_a_400_without_the_no_charge_wording_stays_charged(self):
        day = Day()
        day.sender = Sender(default=plain_400)
        outcome = day.run(one_table())
        self.assertEqual(outcome.requests, 1)
        self.assertAlmostEqual(outcome.yuan, PRICE)
        state = day.state()
        self.assertEqual((state.calls, state.data["day_free"]), (1, 0))
        self.assertAlmostEqual(state.yuan, PRICE)
        self.assertAlmostEqual(day.result()["today"]["yuan_today"], round(PRICE, 2))
        self.assertNotIn("没记钱", "\n".join(day.logs))
        self.assertGreater(day.mark()["hold"], 0, "写没写不扣费，整段 400 都是搜索不通")

    def test_a_run_where_every_page_came_back_400_is_not_a_pass_and_waits_an_hour(self):
        day = Day()
        tables = one_table(words=many_words(3))
        day.sender = Sender(default=outage_400)
        first = day.run(tables)
        self.assertEqual((first.status, first.requests), ("ran", 3))
        state = day.state()
        self.assertEqual((state.data["passes"], state.data["done"]), (0, ""), "不算一遍，也没查完")
        mark = day.mark()
        self.assertEqual((mark["done"], mark["misses"]), (False, 0))
        self.assertAlmostEqual(mark["hold"], NOON + search_daily.OUTAGE_WAIT_SECONDS, delta=1)
        self.assertIn("；TikHub 搜索这会儿不通（没拿到的 3 页都回 400），这一次不算一遍，一小时后再试",
                      first.line)
        self.assertNotIn("下一轮巡查接着查", first.line)
        # 10 分钟后：只读「今天查完没有」那一格就走——不读表、不拿租约、不发请求、不写飞书。
        day.clock.at += 600
        (_label, table), = tables
        table.fields_meta = mock.Mock(side_effect=AssertionError("等着的时候不该读业务表"))
        writes, searches, seats = len(day.table.writes), day.table.searches, day.leases()
        waiting = day.run(tables)
        self.assertEqual((waiting.status, waiting.requests), ("outage_wait", 0))
        self.assertEqual(len(day.sender.requests), 3)
        self.assertEqual((len(day.table.writes), day.leases()), (writes, seats))
        self.assertEqual(day.table.searches, searches + 1)
        # 61 分钟后照常再来（这一次好了）：只补没拿到的页，算一遍。
        del table.fields_meta
        day.clock.at = NOON + 61 * 60
        day.sender = Sender(default=by_page)
        again = day.run(tables)
        self.assertEqual((again.status, again.requests), ("ran", 9))
        self.assertEqual(day.state().data["passes"], 1)
        self.assertTrue(day.mark()["done"])
        self.assertEqual(day.mark()["hold"], 0)

    def test_the_wait_is_said_in_the_cron_log_at_most_once_an_hour(self):
        day = Day(at=bj(8, 12, 30))
        day.sender = Sender(default=outage_400)
        day.run(one_table())
        statuses = []
        for hour, minute in ((12, 35), (12, 55), (13, 1), (13, 10), (13, 25)):
            day.clock.at = bj(8, hour, minute)
            statuses.append(day.run(one_table()).status)
        self.assertEqual(statuses, ["outage_wait"] * 5)
        said = [line for line in day.logs if line.startswith(WAIT_LINE)]
        self.assertEqual(said, ["⏸ 搜索可见日检：TikHub 搜索这会儿不通（回 400），13:30（北京时间）以后再试；"
                                "每个词今天最多 6 次"])
        self.assertEqual(len(day.sender.requests), 1)

    def test_an_outage_all_day_spends_six_calls_per_word_then_ends_the_day(self):
        """每 5 分钟一轮巡查、TikHub 搜索一整天都回 400：每个词一小时一次，6 次用满就是「今天的
        请求次数用满了」，今天查完；之后一个请求都不发，不会一直来。"""
        day = Day(at=bj(8, 11, 0))
        tables = one_table(words=many_words(2))
        day.sender = Sender(default=outage_400)
        statuses = []
        while day.clock.at < bj(8, 23, 55):
            statuses.append(day.run(tables).status)
            day.clock.at += 300
        self.assertEqual(statuses.count("ran"), search_daily.CALLS_PER_WORD_PER_DAY)
        self.assertEqual(statuses[statuses.index("done"):],
                         ["done"] * (len(statuses) - statuses.index("done")))
        per_word = {}
        for request in day.sender.requests:
            word = query(request)["keyword"]
            per_word[word] = per_word.get(word, 0) + 1
        self.assertEqual(sorted(per_word.values()), [6, 6], "每个词一天最多 6 次，没有第 7 次")
        state = day.state()
        self.assertEqual((state.data["passes"], state.yuan, state.day_calls), (0, 0.0, 12))
        self.assertTrue(day.mark()["done"])
        self.assertIn("今天的请求次数用满了", day.result()["today"]["note"])
        today = day.result()["today"]
        line = search_daily.count_line(today, {}, {"http400": 2}, cap=100)
        self.assertIn(search_daily.USED_UP, line)
        self.assertIn("2 页回 400", line)
        self.assertNotIn("今天的查完了", line)
        self.assertIn("搜索结果不完整", search_daily_view._today_line(today, {"day": today["day"]}, 8))
        self.assertEqual(day.result()["today"]["tables"][0]["counts"]["没查全"], 1)

    def test_a_run_with_some_pages_fetched_and_some_400_is_a_pass_as_before(self):
        day = Day()
        tables = one_table(words=f"{WORD_A}，{WORD_B}")

        def b_is_down(request):
            return outage_400(request) if query(request)["keyword"] == WORD_B else by_page(request)
        first = day.run(tables, send=Sender(default=b_is_down))
        self.assertEqual(first.requests, 4)
        self.assertEqual(day.state().data["passes"], 1, "拿到了页：照旧算一遍")
        self.assertEqual((day.mark()["done"], day.mark()["hold"]), (False, 0))
        self.assertTrue(first.line.endswith("；还没查完，下一轮巡查接着查"), first.line)
        day.clock.at += 300
        second = day.run(tables, send=Sender(default=by_page))
        self.assertEqual(second.requests, 3, "第二遍只补乙那个词的 3 页")
        self.assertEqual(day.state().data["passes"], 2)
        self.assertTrue(day.mark()["done"])

    def test_a_new_day_ignores_yesterdays_wait(self):
        day = Day()
        day.sender = Sender(default=outage_400)
        day.run(one_table())
        mark = day.mark()
        day.clock.at = bj(9, 11, 0)
        mark["hold"] = int(day.clock.at + 1800)           # 那一格里的「一小时以后再来」还没过
        store = settings_store(day.table)
        store.write_text(search_daily.KEY_MARK, json.dumps(dict(mark, day="2026-12-09")))
        self.assertEqual(day.run(one_table((105, 6), )).status, "outage_wait", "今天的那一格：要等")
        store.write_text(search_daily.KEY_MARK, json.dumps(mark))
        day.sender = Sender(default=by_page)
        outcome = day.run(one_table((105, 6), ))
        self.assertEqual((outcome.status, outcome.requests), ("ran", 3), "昨天的那一格：不管它")

    def test_a_hold_further_than_an_hour_away_is_not_trusted(self):
        """钟往回走了、那一格被人手改过：最多只让这一天晚来一小时。"""
        day = Day()
        store = settings_store(day.table)
        store.write_text(search_daily.KEY_MARK, json.dumps(
            {"v": 1, "day": "2026-12-08", "done": False, "capped": {}, "unpublished": False,
             "misses": 0, "at": int(NOON), "hold": int(NOON + 5 * 3600)}))
        self.assertEqual(day.run(one_table()).status, "ran")

    def test_the_count_line_says_tikhub_search_is_down_and_keeps_the_old_wording_otherwise(self):
        today = {"day": "2026-12-08", "words": 3, "tables": []}
        head = ("🔎 搜索可见日检 12-08：0 张表、3 个词、发布 3–14 天的帖子 0 篇 → 前20 0 · 21–40 0 · "
                "40以后 0 · 只在付费位 0 · 没搜到 0 · 没查全 0；")
        line = search_daily.count_line(today, {"yuan": 0.0}, {
            "requests": 3, "yuan": 0.0, "free": 3, "outage": True, "http400": 3}, cap=100.0)
        self.assertEqual(line, head + "这一次发了 3 次请求 ≈ ¥0.00（TikHub 写明不扣费的 3 次没记钱），"
                                      "本月 ¥0.00 / ¥100；TikHub 搜索这会儿不通（没拿到的 3 页都回 400），"
                                      "这一次不算一遍，一小时后再试")
        line = search_daily.count_line(today, {"yuan": 0.22}, {
            "requests": 3, "yuan": 0.216, "free": 0, "outage": True, "http400": 3}, cap=100.0)
        self.assertTrue(line.endswith("本月 ¥0.22 / ¥100；TikHub 搜索这会儿不通（没拿到的 3 页都回 400），"
                                      "这一次不算一遍，一小时后再试"), line)
        # 以前那几种一个字不变。
        old = {"requests": 3, "yuan": 0.216, "free": 0, "outage": False, "http400": 0}
        self.assertEqual(search_daily.count_line(today, {"yuan": 0.22}, old, cap=100.0),
                         head + "这一次发了 3 次请求 ≈ ¥0.22，本月 ¥0.22 / ¥100；还没查完，下一轮巡查接着查")
        self.assertEqual(search_daily.count_line(dict(today, done=True), {"yuan": 0.22}, old, cap=100.0),
                         head + "这一次发了 3 次请求 ≈ ¥0.22，本月 ¥0.22 / ¥100；今天的查完了")
        self.assertEqual(search_daily.count_line(today, {"yuan": 0.22}, dict(old, stopped="被限流了两次"),
                                                 cap=100.0),
                         head + "这一次发了 3 次请求 ≈ ¥0.22，本月 ¥0.22 / ¥100；还没查完（被限流了两次）")

    def test_an_outage_run_that_runs_out_of_time_still_waits_an_hour(self):
        """词多、一次跑不完（5 分钟用完了）：发出去的又全是 400，照样一小时以后再来。不然前面几个词
        每 5 分钟又来一遍，半小时就把 6 次用满。"""
        day = Day()
        tables = one_table(words=many_words(5))

        def slow400(request, timeout):
            day.mono.at += 100
            return outage_400(request)
        first = day.run(tables, send=slow400)
        self.assertEqual(first.requests, 3, "第 4 个请求之前 5 分钟用完了")
        self.assertAlmostEqual(day.mark()["hold"], NOON + search_daily.OUTAGE_WAIT_SECONDS, delta=1)
        self.assertEqual((day.state().data["passes"], day.mark()["done"]), (0, False))
        self.assertTrue(first.line.endswith("；TikHub 搜索这会儿不通（没拿到的 3 页都回 400），"
                                            "这一次不算一遍，一小时后再试"), first.line)
        self.assertNotIn("5 分钟用完了", first.line)
        sent = []
        day.clock.at += 300
        waiting = day.run(tables, send=lambda r, t: (sent.append(r), slow400(r, t))[1])
        self.assertEqual((waiting.status, sent), ("outage_wait", []))

    def test_an_outage_run_that_fills_the_per_run_cap_still_waits_an_hour(self):
        day = Day()
        tables = one_table(words=many_words(5))
        with mock.patch.object(search_daily, "REQUESTS_PER_RUN", 2):
            first = day.run(tables, send=Sender(default=outage_400))
        self.assertEqual(first.requests, 2)
        self.assertGreater(day.mark()["hold"], 0)
        self.assertIn("TikHub 搜索这会儿不通（没拿到的 2 页都回 400）", first.line)

    def test_one_word_that_keeps_getting_400_after_others_were_fetched_is_not_an_outage(self):
        """搜索好好的，只有一个词一直回 400（TikHub 不认这个词）：第二遍只补它，又是 400——照旧算
        一遍、今天查完，这个词一天 2 次。不当成 TikHub 搜索不通（每小时再来、用满 6 次、晚几个小时查完）。"""
        day = Day()
        tables = one_table(words=f"{WORD_A}，{WORD_B}")

        def b_is_bad(request):
            return plain_400(request) if query(request)["keyword"] == WORD_B else by_page(request)
        day.sender = Sender(default=b_is_bad)
        first = day.run(tables)
        self.assertEqual((first.requests, day.state().data["passes"]), (4, 1))
        day.clock.at += 300
        second = day.run(tables)
        self.assertEqual(second.requests, 1, "第二遍只补乙的第 1 页")
        self.assertEqual(day.state().data["passes"], 2)
        self.assertEqual((day.mark()["done"], day.mark()["hold"]), (True, 0))
        self.assertIn("今天已停止查询，搜索结果不完整", second.line)
        self.assertNotIn("TikHub 搜索这会儿不通", second.line)
        self.assertEqual(sum(query(r)["keyword"] == WORD_B for r in day.sender.requests), 2)

    def test_one_word_whose_later_page_keeps_getting_400_is_not_an_outage_either(self):
        day = Day()
        tables = one_table(words=f"{WORD_A}，{WORD_B}")

        def a_page_2_is_bad(request):
            q = query(request)
            return (plain_400(request) if (q["keyword"], q["page"]) == (WORD_A, "2")
                    else by_page(request))
        day.sender = Sender(default=a_page_2_is_bad)
        day.run(tables)
        day.clock.at += 300
        second = day.run(tables)
        self.assertEqual(second.requests, 1)
        self.assertEqual((day.mark()["done"], day.mark()["hold"]), (True, 0))

    def test_search_going_down_after_the_first_word_is_still_an_outage_on_the_second_pass(self):
        """第一遍拿到了 K01，之后整段 400：第二遍补 K02、K03 又全是 400（两个词）——还是搜索不通，等一小时。"""
        day = Day()
        tables = one_table(words=many_words(3))
        day.sender = Sender([ok(page_of(100)), ok(page_of(200)), ok(page_of(300))],
                            default=outage_400)
        first = day.run(tables)
        self.assertEqual((first.requests, day.state().data["passes"]), (5, 1))
        day.clock.at += 300
        second = day.run(tables)
        self.assertEqual(second.requests, 2)
        self.assertEqual(day.state().data["passes"], 1, "不算第二遍")
        self.assertEqual(day.mark()["done"], False)
        self.assertGreater(day.mark()["hold"], 0)

    def test_the_only_word_getting_400_before_anything_was_fetched_today_is_an_outage(self):
        """今天一页都还没拿到过：只有一个词也当成搜索不通（表里就一个词的时候分不出来，按不通等）。"""
        day = Day()
        day.sender = Sender(default=plain_400)
        day.run(one_table())
        self.assertGreater(day.mark()["hold"], 0)
        self.assertEqual(day.state().data["passes"], 0)


class TestFirstPageWithoutSession(unittest.TestCase):
    """2026-12-09：第 1 页有笔记、却没给翻页用的两个值（试跑里两个新词各三次都这样）。日检和试跑
    用同一个 run_round：这一页留下，算今天拿到了；后面的页翻不了，第二遍不再为它发请求；它第 1 页上
    没有的帖子是「没查全」。"""

    def test_the_page_is_kept_counts_as_fetched_and_is_never_paid_for_again_today(self):
        day = Day()
        texts = many_words(3).split("，")
        tables = one_table((105, 5), (999, 5), words=many_words(3))
        # K01 第 1 页有笔记、没给那两个值；K02、K03 的第 1 页都回 400。
        day.sender = Sender([ok(page_of(100), session=False)], default=outage_400)
        first = day.run(tables)
        self.assertEqual((first.status, first.requests), ("ran", 3))
        state = day.state()
        self.assertEqual((state.data["passes"], state.data["done"]), (1, ""),
                         "拿到了一页：不算搜索不通，照旧算一遍")
        self.assertEqual(day.mark()["hold"], 0)
        self.assertNotIn("TikHub 搜索这会儿不通", first.line)
        self.assertTrue(first.line.endswith("；还没查完，下一轮巡查接着查"), first.line)
        self.assertIn("  K01 第 1 页没给翻页用的会话值：这一页留下了，后面的页翻不了，"
                      "这个词这一轮只看第 1 页", day.logs)
        digest = visibility.keyword_hash(texts[0])
        round_ = search_daily.round_for("2026-12-08")
        self.assertTrue(state.page(round_.name, digest, 1)["nosid"])
        self.assertEqual(visibility.plan(round_, [digest], state), (0, 1))
        self.assertEqual(sorted(f["kw"] for f in state.data["failures"]),
                         sorted(visibility.keyword_hash(w) for w in texts[1:]), "K01 没有失败记录")
        self.assertEqual((state.data["session_probe"]["kw"], state.data["session_probe"]["round"]),
                         (digest, round_.name))
        # 第二遍：K01 一个请求都不发，只补 K02、K03。
        day.clock.at += 300
        day.sender = Sender(default=by_page)
        second = day.run(tables)
        self.assertEqual(second.requests, 6)
        self.assertNotIn(texts[0], [query(r)["keyword"] for r in day.sender.requests])
        self.assertIn("  K01 第 1 页上次就没给翻页用的会话值，后面的页翻不了，不再发请求", day.logs)
        self.assertTrue(day.mark()["done"])
        self.assertEqual(day.state().word_calls(digest), 1)
        table = day.result()["today"]["tables"][0]
        # 105 在 K01 的第 1 页上（K02、K03 下面也有）；999 哪儿都没有，可 K01 只看了第 1 页：没查全。
        self.assertEqual((table["counts"]["前20"], table["counts"]["没搜到"], table["counts"]["没查全"]),
                         (1, 0, 1))
        self.assertEqual([(w["k"], w["pages"], w["complete"], w.get("first_only", False))
                          for w in table["words"]],
                         [("K01", 1, False, True), ("K02", 3, True, False), ("K03", 3, True, False)])
        html = search_daily_view.section(search_daily.view(
            day.table.value(search_daily.KEY_RESULT), cap=100.0, problem="", feishu_base=BASE,
            now=day.clock.at))
        self.assertIn("1 页，第 1 页没给翻页用的值，后面的页翻不了", html)
        logged = "\n".join(day.logs + day.store_logs)
        for secret in (*texts, nid(100), nid(105), nid(999), "某某品牌的标题"):
            self.assertNotIn(secret, logged)

    def test_only_sessionless_first_pages_and_400s_are_still_not_an_outage(self):
        """这一次只拿到一页「没给翻页的值」的第 1 页，别的全是 400：那一页是真拿到的，不算搜索不通。"""
        day = Day()
        tables = one_table(words=many_words(2))
        day.sender = Sender([ok(page_of(100), session=False)], default=plain_400)
        outcome = day.run(tables)
        self.assertEqual(outcome.requests, 2)
        self.assertEqual((day.mark()["hold"], day.state().data["passes"]), (0, 1))


class TestTimeAndOverlap(unittest.TestCase):
    def test_the_five_minute_cap_stops_cleanly_and_the_next_run_pays_only_missing_pages(self):
        day = Day()

        def slow(request, timeout):
            day.mono.at += 100
            return by_page(request)
        tables = one_table(words=f"{WORD_A}，{WORD_B}")
        first = day.run(tables, send=slow)
        self.assertEqual(first.requests, 3)
        self.assertIn("这一次的 5 分钟用完了", first.line)
        self.assertFalse(day.mark()["done"])
        sent = []
        second = day.run(tables, send=lambda r, t: (sent.append(r), slow(r, t))[1])
        self.assertEqual(second.requests, 3)
        self.assertEqual({query(r)["keyword"] for r in sent}, {WORD_B})
        self.assertTrue(day.mark()["done"])
        self.assertEqual(day.state().calls, 6)

    def test_one_run_sends_at_most_requests_per_run_and_the_next_run_sends_the_rest(self):
        tables = [(f"表{t}", biz([record(100 + t, many_words(15, f"{t}_"), 5)], table_id=f"tbl{t}",
                                app_token=f"bascn{t}")) for t in range(3)]      # 45 个不同的词、135 页
        day = Day()
        first = day.run(tables)                  # 钟是停住的：拦下它的只能是这一道
        self.assertEqual(first.requests, search_daily.REQUESTS_PER_RUN)
        self.assertEqual(len(day.sender.requests), search_daily.REQUESTS_PER_RUN)
        self.assertIn(f"这一次最多发 {search_daily.REQUESTS_PER_RUN} 次，发满了", first.line)
        self.assertFalse(day.mark()["done"])
        second = day.run(tables)
        self.assertEqual(second.requests, 3 * 15 * 3 - search_daily.REQUESTS_PER_RUN)
        self.assertTrue(day.mark()["done"])
        self.assertEqual(day.state().calls, 3 * 15 * 3)

    def test_a_stop_signal_stops_before_the_next_request(self):
        day = Day()
        outcome = day.run(one_table(), stop=lambda: len(day.sender.requests) >= 1)
        self.assertEqual(outcome.requests, 1)
        self.assertIn("收到停止信号", outcome.line)
        self.assertFalse(day.mark()["done"])
        self.assertEqual(day.mark()["misses"], 0)

    def test_a_second_runner_while_one_holds_the_lease_sends_nothing(self):
        day = Day()
        holder = search_daily.make_store(settings_store(day.table), clock=day.clock,
                                         sleep=lambda _s: None)
        lease = holder.acquire("日检", "day-2026-12-08")
        outcome = day.run(one_table())
        self.assertEqual((outcome.status, outcome.requests), ("busy", 0))
        self.assertEqual(day.sender.requests, [])
        lease.release()

    def test_losing_the_lease_mid_run_stops_and_publishes_nothing(self):
        day = Day()

        def sender(request, timeout):
            if len(day.sender.requests) == 1:
                # 发第 2 次的时候：别人当这一边过期了，把租约那一行改成了自己的。
                for row in day.table.rows:
                    if row["fields"][panel_settings.COL_KEY].startswith(search_daily.KEY_PREFIX + "lease."):
                        row["fields"][panel_settings.COL_VALUE] = json.dumps({
                            "owner": "someone-else", "who": "日检", "round": "x", "at": int(NOON),
                            "until": int(NOON + 600), "released": False, "confirmed": True})
            return day.sender(request, timeout)
        outcome = day.run(one_table(), send=sender)
        self.assertEqual((outcome.status, outcome.requests), ("lost", 2))
        self.assertIsNone(day.table.value(search_daily.KEY_RESULT))
        self.assertIsNone(day.table.value(search_daily.KEY_MARK))
        self.assertTrue(any("日检" in line and "试跑" not in line for line in day.logs
                            if line.startswith("⏹")))

    def test_a_crashed_run_is_taken_over_and_reuses_its_pages(self):
        class Killed(BaseException):
            pass
        day = Day()

        def dies(request, timeout):
            if len(day.sender.requests) == 3:
                day.sender.requests.append(request)
                raise Killed()
            return day.sender(request, timeout)
        tables = one_table(words=f"{WORD_A}，{WORD_B}")
        with mock.patch.object(trial.Lease, "release", lambda self: None):
            with self.assertRaises(Killed):
                day.run(tables, send=dies)
        day.clock.at += trial.LEASE_SECONDS + 60
        sent = []
        outcome = day.run(tables, send=lambda r, t: (sent.append(r), by_page(r))[1])
        self.assertIn(trial.TAKEOVER_GRACE_SECONDS, day.sleeps)
        self.assertEqual(outcome.requests, 3)
        self.assertEqual({query(r)["keyword"] for r in sent}, {WORD_B})
        self.assertEqual(day.state().calls, 7, "被杀的那一次发之前记上了，照样算钱")

    def test_an_old_unreleased_seat_costs_no_grace_and_is_pruned(self):
        day = Day()
        old = Clock(NOON - 3 * 3600)
        search_daily.make_store(settings_store(day.table), clock=old,
                                sleep=lambda _s: None).acquire("日检", "day-2026-12-08")
        self.assertEqual(len(day.leases()), 1)
        outcome = day.run(one_table())
        self.assertEqual(outcome.status, "ran")
        self.assertNotIn(trial.TAKEOVER_GRACE_SECONDS, day.sleeps)
        self.assertEqual(len(day.leases()), 1, "三小时前没放掉的那个座位删掉了，只剩这一次的")

    def test_thirty_days_of_runs_leave_a_bounded_number_of_lease_rows(self):
        day = Day()
        for offset in range(30):
            day.clock.at = NOON + offset * 86400
            self.assertEqual(day.run([]).status, "ran")
        self.assertLessEqual(len(day.leases()), 2)


# ---------- 结果那一格一时写不进 ----------


class TestUnpublishedResult(unittest.TestCase):
    def test_a_capped_run_whose_result_was_not_written_writes_it_later_without_paying(self):
        """撞上本月上限的那一次结果没写进去：之后的巡查先补写（不发请求），不能一直走「本月上限
        到了」的快路，让策略面板整个月既看不到结果、也看不到「本月上限到了」。"""
        day = Day(cap=round(PRICE * 2.5, 4))
        first = day.run(one_table(), store=ResultWriteFails(logged_store(day.table, day.store_logs)))
        self.assertEqual(first.requests, 2)
        self.assertIsNone(day.table.value(search_daily.KEY_RESULT))
        self.assertEqual(day.state().data["capped"]["month"], "2026-12")
        day.clock.at += 300                                       # 飞书好了
        again = day.run(one_table())
        self.assertEqual((again.status, again.requests), ("capped", 0))
        self.assertEqual(len(day.sender.requests), 2, "补写结果不发请求")
        self.assertIsNotNone(day.table.value(search_daily.KEY_RESULT), "补写了结果")
        result = day.result()
        self.assertTrue(result["month"]["capped"])
        self.assertEqual(result["today"]["tables"][0]["words"][0]["pages"], 2)
        writes = len(day.table.writes)
        self.assertEqual(day.run(one_table()).status, "capped")
        self.assertEqual(len(day.table.writes), writes, "补写成了以后回到只读一格的快路")

    def test_a_capped_result_not_written_is_written_on_a_later_day_of_the_month(self):
        day = Day(cap=round(PRICE * 2.5, 4))
        day.run(one_table(), store=ResultWriteFails(logged_store(day.table, day.store_logs)))
        day.clock.at = bj(9)
        outcome = day.run(one_table((105, 6), ))
        self.assertEqual((outcome.status, outcome.requests), ("capped", 0))
        self.assertIsNotNone(day.table.value(search_daily.KEY_RESULT), "补写了结果")
        self.assertTrue(day.result()["month"]["capped"])
        self.assertEqual(len(day.sender.requests), 2)

    def test_a_finished_day_whose_result_was_not_written_writes_it_later_without_a_third_pass(self):
        """第二遍之后算查完，可结果那一格没写进去：下一轮只补写结果，不为了写结果再来第三遍
        （第三遍会再花钱去补那一页）。"""
        day = Day()
        day.sender = Sender(default=page_2_fails)
        tables = one_table((105, 5), (999, 5))
        self.assertEqual(day.run(tables).requests, 3)             # 第一遍：第 2 页失败、重试一次
        second = day.run(tables, store=ResultWriteFails(logged_store(day.table, day.store_logs)))
        self.assertEqual(second.requests, 2)                      # 第二遍：第 2 页又失败、重试一次
        self.assertFalse(day.result()["today"]["done"], "面板上还是第一遍那一份")
        third = day.run(tables)
        self.assertEqual((third.status, third.requests), ("done", 0))
        self.assertEqual(len(day.sender.requests), 5, "补写结果不发请求")
        self.assertTrue(day.result()["today"]["done"])
        self.assertEqual(day.result()["today"]["passes"], 2)
        writes = len(day.table.writes)
        self.assertEqual(day.run(tables).status, "done")
        self.assertEqual(len(day.table.writes), writes)

    def test_a_finished_day_whose_last_ledger_save_fails_pays_for_no_third_pass(self):
        """结果写进去了，可之后那一次存账本没存上：「查完了」早和「结果还没写」一起进了账本，
        下一轮不会因为账本里没记「查完了」再来第三遍。"""
        day = Day()
        day.sender = Sender(default=page_2_fails)
        tables = one_table((105, 5), (999, 5))
        self.assertEqual(day.run(tables).requests, 3)
        store = LedgerWriteFailsAfterResult(logged_store(day.table, day.store_logs))
        self.assertEqual(day.run(tables, store=store).requests, 2)
        self.assertTrue(store.result_written)
        self.assertEqual(day.state().data["done"], "2026-12-08")
        third = day.run(tables)
        self.assertEqual((third.status, third.requests), ("done", 0))
        self.assertEqual(len(day.sender.requests), 5, "不为没拿到的那一页再花钱")
        self.assertEqual(day.state().data["word_calls"], {visibility.keyword_hash(WORD_A): 5})
        self.assertFalse(day.state().data["unpublished"])
        self.assertTrue(day.result()["today"]["done"])

    def test_a_run_killed_while_writing_the_finishing_result_pays_for_no_third_pass(self):
        """写结果那一格时飞书卡住、硬闹钟响了（BaseException，谁也不接）：账本里已经记着
        「查完了」和「结果还没写」，接手的那一次只补写结果。"""
        day = Day()
        day.sender = Sender(default=page_2_fails)
        tables = one_table((105, 5), (999, 5))
        self.assertEqual(day.run(tables).requests, 3)
        with self.assertRaises(Killed):
            day.run(tables, store=ResultWriteKilled(logged_store(day.table, day.store_logs)))
        state = day.state()
        self.assertEqual((state.data["done"], state.data["unpublished"]), ("2026-12-08", True))
        day.clock.at += trial.LEASE_SECONDS + 60
        third = day.run(tables)
        self.assertEqual((third.status, third.requests), ("done", 0))
        self.assertEqual(len(day.sender.requests), 5, "不为没拿到的那一页再花钱")
        self.assertTrue(day.result()["today"]["done"])
        self.assertEqual(day.result()["today"]["passes"], 2)
        self.assertFalse(day.state().data["unpublished"])

    def test_a_finished_day_is_not_republished_while_a_table_cannot_be_read(self):
        """补写查完了的那一天时有表一时读不到：不写一块「这张表没读到」进去——写了以后走
        「查完了」的快路、再也不重读，页面一直说「下一轮再读」。记号留着，下一轮再补。"""
        day = Day()
        day.sender = Sender(default=page_2_fails)
        tables = one_table((105, 5), (999, 5))
        day.run(tables)
        day.run(tables, store=ResultWriteFails(logged_store(day.table, day.store_logs)))
        before = day.table.value(search_daily.KEY_RESULT)
        label, table = tables[0]
        flaky = day.run([(label, TableReadFails(table))])
        self.assertEqual((flaky.status, flaky.requests), ("ledger_error", 0))
        self.assertEqual(day.table.value(search_daily.KEY_RESULT), before, "没写一块读不到的进去")
        self.assertTrue(day.state().data["unpublished"])
        self.assertEqual((day.mark()["unpublished"], day.mark()["misses"]), (True, 1))
        again = day.run(tables)                                   # 飞书好了
        self.assertEqual((again.status, again.requests), ("done", 0))
        today = day.result()["today"]
        self.assertTrue(today["done"])
        self.assertEqual(today["tables"][0]["column"], trial.COLUMN_OK)
        self.assertEqual(len(day.sender.requests), 5)
        self.assertFalse(day.mark()["unpublished"])

    # —— 换了一天才补写：前一天的页、次数还在账本里，换天之前先按那一天写 ——

    def test_a_capped_days_result_written_the_next_day_is_that_days_result(self):
        """撞上本月上限的那一天（记了 2 次）结果没写进去，第二天（同一个月）才补写：写进去的是
        前一天那一份（2 次请求、拿到的 2 页），不是换天清零以后的一份「今天 0 次」。"""
        day = Day(cap=round(PRICE * 2.5, 4))
        day.run(one_table(), store=ResultWriteFails(logged_store(day.table, day.store_logs)))
        self.assertIsNone(day.table.value(search_daily.KEY_RESULT))
        day.clock.at = bj(9)
        outcome = day.run(one_table())
        self.assertEqual((outcome.status, outcome.requests), ("capped", 0))
        self.assertEqual(len(day.sender.requests), 2, "补写结果不发请求")
        result = day.result()
        today = result["today"]
        self.assertEqual((today["day"], today["done"], today["requests_today"]),
                         ("2026-12-08", False, 2))
        self.assertEqual(today["tables"][0]["words"][0]["pages"], 2)
        self.assertEqual(today["tables"][0]["counts"]["前20"], 1)
        self.assertEqual([h["day"] for h in result["history"]], ["2026-12-08"])
        self.assertEqual(result["month"]["calls"], 2)
        self.assertTrue(result["month"]["capped"])
        self.assertFalse(day.state().data["unpublished"])
        writes = len(day.table.writes)
        self.assertEqual(day.run(one_table()).status, "capped")
        self.assertEqual(len(day.table.writes), writes, "补写成了以后回到只读一格的快路")

    def test_a_finished_days_result_is_written_before_the_next_day_searches(self):
        """查完了的那一天结果没写进去，第二天才补：先按前一天写那一格（不发请求），再查新的
        一天；新的一天写完以后，前一天那一条还在历史里。哪些帖子算进去也按前一天：12-08 发布
        满 14 天的那篇，12-09 已经出了 3–14 天，补写的那一份里还得有它。"""
        day = Day()
        tables = one_table((105, 5), (110, 14))
        day.run(tables, store=ResultWriteFails(logged_store(day.table, day.store_logs)))
        self.assertEqual(len(day.sender.requests), 3)
        day.clock.at = bj(9)
        seen = []
        outcome = day.run(tables, send=watching(day, seen))
        self.assertEqual((outcome.status, outcome.requests), ("ran", 3))
        self.assertIsNotNone(seen[0], "新的一天发第一次之前，前一天的结果已经写进去了")
        old = seen[0]["today"]
        self.assertEqual((old["day"], old["done"], old["requests_today"]), ("2026-12-08", True, 3))
        self.assertEqual((old["tables"][0]["counts"]["帖子"], old["tables"][0]["counts"]["前20"]),
                         (2, 2))
        result = day.result()
        self.assertEqual(result["today"]["day"], "2026-12-09")
        self.assertEqual([h["day"] for h in result["history"]], ["2026-12-09", "2026-12-08"])
        self.assertTrue(result["history"][1]["done"])
        self.assertEqual(result["history"][1]["tables"]["bascnA|tblA"]["前20"], 2)
        self.assertFalse(day.state().data["unpublished"])

    def test_a_past_days_result_that_still_cannot_be_written_holds_the_new_day_without_paying(self):
        """第二天补写前一天的结果又没写成：一个请求都不发、账本不换天，记新的一天一次「没进展」；
        飞书好了以后先补写前一天，再查新的一天。"""
        day = Day()
        tables = one_table()
        day.run(tables, store=ResultWriteFails(logged_store(day.table, day.store_logs)))
        day.clock.at = bj(9)
        outcome = day.run(tables, store=ResultWriteFails(logged_store(day.table, day.store_logs)))
        self.assertEqual((outcome.status, outcome.requests), ("ledger_error", 0))
        self.assertEqual(len(day.sender.requests), 3, "新的一天一个请求都没发")
        mark = day.mark()
        self.assertEqual((mark["day"], mark["unpublished"], mark["misses"]),
                         ("2026-12-09", True, 1))
        state = day.state()
        self.assertEqual((state.data["day"], state.data["day_calls"], state.data["unpublished"]),
                         ("2026-12-08", 3, True), "账本没换天")
        self.assertEqual(len(state.data["pages"]), 3)
        self.assertIsNone(day.table.value(search_daily.KEY_RESULT))
        day.clock.at += 300                                       # 飞书好了
        again = day.run(tables)
        self.assertEqual((again.status, again.requests), ("ran", 3))
        self.assertEqual([h["day"] for h in day.result()["history"]], ["2026-12-09", "2026-12-08"])

    def test_a_past_days_result_written_in_the_next_month_carries_that_months_numbers(self):
        """11-30 撞上本月上限、结果没写进去，12-01 才补：那一份带的是 11 月的数（次数、金额、
        「本月上限到了」），换月归档之前算；之后 12 月从 0 记。"""
        cap = round(PRICE * 2.5, 4)
        day = Day(at=bj(30, month=11), cap=cap)
        tables = [(LABEL_A, biz([record(105, WORD_A, 5, now=day.clock.at)]))]
        day.run(tables, store=ResultWriteFails(logged_store(day.table, day.store_logs)))
        self.assertEqual(len(day.sender.requests), 2)
        day.clock.at = bj(1)
        seen = []
        outcome = day.run(tables, send=watching(day, seen))
        self.assertEqual(outcome.requests, 2, "12 月从 0 记")
        self.assertIsNotNone(seen[0], "12 月发第一次之前，11-30 的结果已经写进去了")
        old = seen[0]
        self.assertEqual((old["today"]["day"], old["today"]["requests_today"]), ("2026-11-30", 2))
        self.assertEqual((old["month"]["month"], old["month"]["calls"]), ("2026-11", 2))
        self.assertAlmostEqual(old["month"]["yuan"], round(2 * PRICE, 2))
        self.assertTrue(old["month"]["capped"])
        result = day.result()
        self.assertEqual((result["month"]["month"], result["month"]["calls"]), ("2026-12", 2))
        self.assertEqual(result["month"]["prev"]["2026-11"]["calls"], 2)
        self.assertEqual([h["day"] for h in result["history"]], ["2026-12-01", "2026-11-30"])

    def test_a_finished_past_day_is_written_even_if_a_table_cannot_be_read_now(self):
        """前一天查完了、结果没写进去，第二天补写时有一张表一直读不到：多等两轮（不发请求），
        还读不到就照样按前一天写（那张表标「没读到」，历史里不记它那一行，不记成一行 0）。
        那一天以后不会再重读，一直等下去，一张一直读不到的表就把以后每一天都卡住。"""
        day = Day()
        tables = [*one_table(), *one_table((210, 6), words=WORD_B, label=LABEL_B, table_id="tblB")]
        day.run(tables, store=ResultWriteFails(logged_store(day.table, day.store_logs)))
        self.assertEqual(len(day.sender.requests), 6)
        day.clock.at = bj(9)
        (label_a, table_a), (label_b, table_b) = tables
        flaky = [(label_a, table_a), (label_b, TableReadFails(table_b))]
        for misses in (1, 2):
            waited = day.run(flaky)
            self.assertEqual((waited.status, waited.requests), ("ledger_error", 0))
            self.assertIsNone(day.table.value(search_daily.KEY_RESULT))
            self.assertEqual((day.mark()["unpublished"], day.mark()["misses"]), (True, misses))
            day.clock.at += 300
        seen = []
        outcome = day.run(flaky, send=watching(day, seen))
        self.assertEqual(outcome.requests, 3, "新的一天照常查读得到的那张表")
        self.assertIsNotNone(seen[0], "新的一天发第一次之前，前一天的结果已经写进去了")
        old = seen[0]["today"]
        self.assertEqual((old["day"], old["done"]), ("2026-12-08", True))
        first, second = old["tables"]
        self.assertEqual((first["column"], first["counts"]["前20"]), (trial.COLUMN_OK, 1))
        self.assertEqual(second["column"], trial.UNREADABLE)
        history = day.result()["history"]
        self.assertEqual([h["day"] for h in history], ["2026-12-09", "2026-12-08"])
        self.assertEqual(list(history[1]["tables"]), ["bascnA|tblA"], "读不到的那张表不记一行 0")
        # 新的一天这一次也有表没读到：结果写进去了，记号照样留着（那张表读到了再写全）。
        self.assertEqual((day.result()["today"]["day"], day.state().data["unpublished"]),
                         ("2026-12-09", True))

    def test_a_past_day_waits_a_round_for_a_table_that_cannot_be_read_for_a_moment(self):
        """补写前一天时有一张表一时读不到（飞书一时出错）：不发请求、先不写，下一轮读到了，
        那张表前一天付了钱的页照样写进那一天，不留一行 0。"""
        day = Day()
        tables = [*one_table(), *one_table((210, 6), words=WORD_B, label=LABEL_B, table_id="tblB")]
        day.run(tables, store=ResultWriteFails(logged_store(day.table, day.store_logs)))
        day.clock.at = bj(9)
        (label_a, table_a), (label_b, table_b) = tables
        waited = day.run([(label_a, table_a), (label_b, TableReadFails(table_b))])
        self.assertEqual((waited.status, waited.requests), ("ledger_error", 0))
        self.assertEqual(len(day.sender.requests), 6)
        self.assertIsNone(day.table.value(search_daily.KEY_RESULT))
        day.clock.at += 300                                       # 读得到了
        seen = []
        outcome = day.run(tables, send=watching(day, seen))
        self.assertEqual(outcome.requests, 6)
        old = seen[0]["today"]
        self.assertEqual(old["day"], "2026-12-08")
        self.assertEqual([(t["column"], t["counts"]["帖子"]) for t in old["tables"]],
                         [(trial.COLUMN_OK, 1), (trial.COLUMN_OK, 1)])
        entry = day.result()["history"][1]
        self.assertEqual((entry["day"], entry["tables"]["bascnA|tblB"]["21到40"]), ("2026-12-08", 1))

    def test_a_republish_whose_ledger_save_fails_is_not_hidden_by_a_capped_month(self):
        """补写成了、之后存账本没存上（不是被接手）：「结果还没写」照实留着，下一轮再补写一遍
        （不花钱）、再存。不然「本月上限到了」的快路把它藏一整个月，下个月按那时候的表把那一天
        重写一遍（这期间表里的词改过，那一天就成了另一份数）。当天补写、第二天补写都一样。"""
        for later in (bj(10, 12, 5, month=11), bj(11, month=11)):
            with self.subTest(later=later):
                day = Day(at=bj(10, month=11), cap=round(PRICE * 2.5, 4))
                posts = [record(105, WORD_A, 5, now=day.clock.at)]
                day.run([(LABEL_A, biz(posts))],
                        store=ResultWriteFails(logged_store(day.table, day.store_logs)))
                day.clock.at = later
                store = LedgerWriteFailsAfterResult(logged_store(day.table, day.store_logs))
                day.run([(LABEL_A, biz(posts))], store=store)
                self.assertTrue(store.result_written)
                self.assertTrue(day.mark()["unpublished"], "没存上就照实记着")
                day.clock.at += 300                               # 飞书好了
                self.assertEqual(day.run([(LABEL_A, biz(posts))]).status, "capped")
                self.assertFalse(day.state().data["unpublished"])
                edited = [record(105, WORD_B, 5, now=bj(10, month=11))]
                day.clock.at = bj(1)
                day.run([(LABEL_A, biz(edited))])
                history = day.result()["history"]
                self.assertEqual([h["day"] for h in history], ["2026-12-01", "2026-11-10"])
                self.assertEqual(history[1]["tables"]["bascnA|tblA"]["前20"], 1, "11-10 没被重写")
                self.assertEqual(len(day.sender.requests), 2)

    def test_a_past_days_result_whose_ledger_save_fails_never_covers_the_new_day(self):
        """补写了前一天，之后存账本没存上：账本还是前一天的、还记着「结果还没写」。新的一天要先
        把换了天的账本存上才发请求，存不上就不发——那一格里不会有新的一天，下一轮再补写一遍
        前一天（不花钱）也盖不掉什么。"""
        day = Day()
        tables = one_table()
        day.run(tables, store=ResultWriteFails(logged_store(day.table, day.store_logs)))
        day.clock.at = bj(9)
        store = LedgerWriteFailsAfterResult(logged_store(day.table, day.store_logs))
        outcome = day.run(tables, store=store)
        self.assertEqual((outcome.status, outcome.requests), ("ledger_error", 0))
        self.assertEqual(len(day.sender.requests), 3)
        self.assertEqual(day.result()["today"]["day"], "2026-12-08")
        self.assertEqual((day.state().data["day"], day.state().data["unpublished"]),
                         ("2026-12-08", True))
        day.clock.at += 300
        again = day.run(tables)
        self.assertEqual((again.status, again.requests), ("ran", 3))
        result = day.result()
        self.assertEqual(result["today"]["day"], "2026-12-09")
        self.assertEqual([h["day"] for h in result["history"]], ["2026-12-09", "2026-12-08"])

    # —— 没查完的那一次结果没写进去：照样记着；当天下一轮照常接着查，换了天先按那一天补写 ——

    def test_a_run_stopped_at_midnight_whose_result_was_not_written_is_written_the_next_day(self):
        """跑到一半过了北京时间零点停下（没查完），结果那一格又没写进去：账本里照样记着「结果还没写」。
        第二天先按前一天写那一格（不发请求）：那一天付了钱的 3 页、3 次请求、没查完；再查新的一天，
        新的一天写完以后前一天那一条还在历史里。不然换天把那一天的页清掉，面板上就没有这一天。"""
        day = Day(at=bj(8, 23, 59))
        tables = [(LABEL_A, biz([record(105, f"{WORD_A}，{WORD_B}", 5, now=day.clock.at)]))]

        def slow(request, timeout):
            day.clock.at += 25                    # 23:59:00、:25、:50，第 4 次就过了零点
            return by_page(request)
        first = day.run(tables, send=slow,
                        store=ResultWriteFails(logged_store(day.table, day.store_logs)))
        self.assertEqual(first.requests, 3)
        self.assertIn("零点", first.line)
        self.assertIsNone(day.table.value(search_daily.KEY_RESULT))
        self.assertEqual((day.state().data["done"], day.state().data["unpublished"]), ("", True))
        self.assertEqual((day.mark()["day"], day.mark()["unpublished"]), ("2026-12-08", True))
        day.clock.at = bj(9, 11, 0)
        seen = []
        outcome = day.run(tables, send=watching(day, seen))
        self.assertEqual((outcome.status, outcome.requests), ("ran", 6), "新的一天两个词从头查")
        self.assertIsNotNone(seen[0], "新的一天发第一次之前，前一天的结果已经写进去了")
        old = seen[0]["today"]
        self.assertEqual((old["day"], old["done"], old["requests_today"]), ("2026-12-08", False, 3))
        self.assertEqual([w["pages"] for w in old["tables"][0]["words"]], [3, 0])
        self.assertEqual(old["tables"][0]["counts"]["前20"], 1)
        history = day.result()["history"]
        self.assertEqual([h["day"] for h in history], ["2026-12-09", "2026-12-08"])
        self.assertFalse(history[1]["done"])
        self.assertEqual(history[1]["tables"]["bascnA|tblA"]["前20"], 1)
        self.assertFalse(day.state().data["unpublished"])

    def test_a_run_stopped_by_its_time_or_request_limit_is_written_the_next_day(self):
        """这一次的 5 分钟用完了 / 发满了（没查完）、结果那一格没写进去，当天之后再没有一次写成：
        第二天先按前一天写（两轮一共 6 次请求、两个词的页），不是新的一天清零以后什么都没有。"""
        for kind in ("time", "per_run"):
            with self.subTest(kind=kind):
                day = Day()
                tables = one_table(words=many_words(3))

                def slow(request, timeout):
                    day.mono.at += 100            # 发完 3 次，这一次的 5 分钟就用完了
                    return by_page(request)
                for _ in range(2):                # 当天两轮，每轮拿一个词的 3 页，结果都没写进去
                    store = ResultWriteFails(logged_store(day.table, day.store_logs))
                    if kind == "time":
                        outcome = day.run(tables, send=slow, store=store)
                    else:
                        with mock.patch.object(search_daily, "REQUESTS_PER_RUN", 3):
                            outcome = day.run(tables, store=store)
                    self.assertEqual(outcome.requests, 3)
                    day.clock.at += 300
                self.assertIsNone(day.table.value(search_daily.KEY_RESULT))
                day.clock.at = bj(9, 11, 0)
                seen = []
                outcome = day.run(tables, send=watching(day, seen))
                self.assertEqual((outcome.status, outcome.requests), ("ran", 9))
                self.assertIsNotNone(seen[0], "新的一天发第一次之前，前一天的结果已经写进去了")
                old = seen[0]["today"]
                self.assertEqual((old["day"], old["done"], old["requests_today"]),
                                 ("2026-12-08", False, 6))
                self.assertEqual([w["pages"] for w in old["tables"][0]["words"]], [3, 3, 0])
                history = day.result()["history"]
                self.assertEqual([h["day"] for h in history], ["2026-12-09", "2026-12-08"])
                self.assertFalse(history[1]["done"])

    def test_an_unfinished_run_whose_result_was_not_written_is_searched_on_the_same_day(self):
        """没查完的那一次结果没写进去：账本、「今天查完没有」那一格里照样记着「结果还没写」，可当天
        下一轮不是只补写、不发请求的那一种（那是查完了 / 本月上限到了才走的路）：照常接着查没拿到的页、
        写结果，写成了把记号清掉——还没查完也清。"""
        day = Day()
        tables = one_table(words=many_words(3))

        def slow(request, timeout):
            day.mono.at += 100
            return by_page(request)
        first = day.run(tables, send=slow,
                        store=ResultWriteFails(logged_store(day.table, day.store_logs)))
        self.assertEqual(first.requests, 3)
        self.assertIsNone(day.table.value(search_daily.KEY_RESULT))
        self.assertEqual((day.state().data["done"], day.state().data["unpublished"]), ("", True))
        mark = day.mark()
        self.assertEqual((mark["done"], mark["unpublished"], mark["misses"]), (False, True, 0))
        day.clock.at += 300
        sent = []
        second = day.run(tables, send=lambda r, t: (sent.append(r), slow(r, t))[1])
        self.assertEqual((second.status, second.requests), ("ran", 3))
        self.assertEqual({query(r)["keyword"] for r in sent}, {"占位词01"}, "只补没拿到的页")
        today = day.result()["today"]
        self.assertEqual((today["day"], today["done"], today["requests_today"]),
                         ("2026-12-08", False, 6))
        self.assertEqual([w["pages"] for w in today["tables"][0]["words"]], [3, 3, 0])
        self.assertFalse(day.state().data["unpublished"])
        mark = day.mark()
        self.assertEqual((mark["done"], mark["unpublished"], mark["misses"]), (False, False, 0))

    def test_an_unfinished_past_day_written_in_the_next_month_carries_that_months_numbers(self):
        """11-30 跑到零点停下（没查完）、结果没写进去，12-01 才补：那一份带的是 11 月的数（次数、
        金额，没有「本月上限到了」），换月归档之前算；之后 12 月从 0 记。"""
        day = Day(at=bj(30, 23, 59, month=11))
        tables = [(LABEL_A, biz([record(105, f"{WORD_A}，{WORD_B}", 5, now=day.clock.at)]))]

        def slow(request, timeout):
            day.clock.at += 25
            return by_page(request)
        first = day.run(tables, send=slow,
                        store=ResultWriteFails(logged_store(day.table, day.store_logs)))
        self.assertEqual(first.requests, 3)
        self.assertIn("零点", first.line)
        day.clock.at = bj(1, 11, 0)
        seen = []
        outcome = day.run(tables, send=watching(day, seen))
        self.assertEqual(outcome.requests, 6, "12 月从 0 记，两个词从头查")
        self.assertIsNotNone(seen[0], "12 月发第一次之前，11-30 的结果已经写进去了")
        old = seen[0]
        self.assertEqual((old["today"]["day"], old["today"]["done"], old["today"]["requests_today"]),
                         ("2026-11-30", False, 3))
        self.assertEqual((old["month"]["month"], old["month"]["calls"], old["month"]["capped"]),
                         ("2026-11", 3, ""))
        self.assertAlmostEqual(old["month"]["yuan"], round(3 * PRICE, 2))
        result = day.result()
        self.assertEqual((result["month"]["month"], result["month"]["calls"]), ("2026-12", 6))
        self.assertEqual(result["month"]["prev"]["2026-11"]["calls"], 3)
        self.assertEqual([h["day"] for h in result["history"]], ["2026-12-01", "2026-11-30"])
        self.assertFalse(result["history"][1]["done"])

    def test_a_run_killed_mid_way_is_written_the_next_day(self):
        """跑到一半硬闹钟响了（BaseException，谁也不接，结果那一格一次都没写），当天之后再没有一次
        写成：拿到的页在账本里，「结果还没写」从第一次发请求起就跟着记上了，第二天先按前一天写。"""
        day = Day(at=bj(8, 23, 55))
        tables = one_table(words=f"{WORD_A}，{WORD_B}")

        def dies(request, timeout):
            if len(day.sender.requests) == 3:
                raise Killed()
            return day.sender(request, timeout)
        with self.assertRaises(Killed):
            day.run(tables, send=dies)
        self.assertIsNone(day.table.value(search_daily.KEY_RESULT))
        self.assertTrue(day.state().data["unpublished"])
        day.clock.at = bj(9, 11, 0)
        seen = []
        outcome = day.run(tables, send=watching(day, seen))
        self.assertEqual((outcome.status, outcome.requests), ("ran", 6))
        self.assertIsNotNone(seen[0], "新的一天发第一次之前，前一天的结果已经写进去了")
        old = seen[0]["today"]
        # 被杀的那一次发之前记上了，照样算钱；它那一页没拿到。
        self.assertEqual((old["day"], old["done"], old["requests_today"]), ("2026-12-08", False, 4))
        self.assertEqual([w["pages"] for w in old["tables"][0]["words"]], [3, 0])
        self.assertEqual([h["day"] for h in day.result()["history"]], ["2026-12-09", "2026-12-08"])

    def test_a_result_written_while_a_table_could_not_be_read_is_written_again_the_next_day(self):
        """甲表的词这一天付了 3 页，之后那一次甲表一时读不到、乙表照常查：结果写进去了，可这一份里
        甲表是「没读到」，历史里这一天只有乙表。所以「结果还没写」不清：当天再没有一次写全的，第二天
        先按前一天补写（甲表读得到了，那 3 页照样写进那一天）。不然换天把那 3 页清掉，这一天的历史里
        就再也没有甲表。前一次的结果写没写进去都一样。"""
        for first_written in (True, False):
            with self.subTest(first_written=first_written):
                day = Day()
                tables = [*one_table(),
                          *one_table((210, 6), words=WORD_B, label=LABEL_B, table_id="tblB")]
                (label_a, table_a), (label_b, table_b) = tables

                def slow(request, timeout):
                    day.mono.at += 100            # 甲表的词发完 3 次，这一次的 5 分钟就用完了
                    return by_page(request)
                store = (None if first_written
                         else ResultWriteFails(logged_store(day.table, day.store_logs)))
                self.assertEqual(day.run(tables, send=slow, store=store).requests, 3)
                day.clock.at += 300
                second = day.run([(label_a, TableReadFails(table_a)), (label_b, table_b)])
                self.assertEqual((second.status, second.requests), ("ran", 3))
                result = day.result()
                self.assertEqual([t["column"] for t in result["today"]["tables"]],
                                 [trial.UNREADABLE, trial.COLUMN_OK])
                self.assertEqual(list(result["history"][0]["tables"]), ["bascnA|tblB"])
                self.assertEqual((day.state().data["unpublished"], day.mark()["unpublished"]),
                                 (True, True), "写进去的这一份里没有甲表付了钱的页")
                day.clock.at = bj(9, 11, 0)
                seen = []
                outcome = day.run(tables, send=watching(day, seen))
                self.assertEqual((outcome.status, outcome.requests), ("ran", 6))
                old = seen[0]["today"]
                self.assertEqual((old["day"], old["done"], old["requests_today"]),
                                 ("2026-12-08", False, 6))
                self.assertEqual([(t["column"], [w["pages"] for w in t["words"]])
                                  for t in old["tables"]],
                                 [(trial.COLUMN_OK, [3]), (trial.COLUMN_OK, [3])])
                entry = day.result()["history"][1]
                self.assertEqual((entry["day"], entry["tables"]["bascnA|tblA"]["前20"],
                                  entry["tables"]["bascnA|tblB"]["21到40"]), ("2026-12-08", 1, 1))
                self.assertFalse(day.state().data["unpublished"])


def watching(day: Day, seen: list):
    """发请求的替身：每发一次之前，记下这一刻结果那一格里是哪一份（还没有就是 None）。"""
    def send(request, timeout):
        text = day.table.value(search_daily.KEY_RESULT)
        seen.append(json.loads(text) if text else None)
        return day.sender(request, timeout)
    return send


# ---------- cli：只在 sweep 收尾、出错不改退出码 ----------


class TestCli(unittest.TestCase):
    def setUp(self):
        patches = [
            mock.patch.object(cli, "build_settings", lambda: Settings()),
            mock.patch.object(cli, "_api_keys", lambda: {"tikhub": KEY}),
            mock.patch.object(cli, "_apply_standby", lambda s, _k: (s, None)),
            mock.patch.dict(cli.os.environ, {"RUN_LOCK_DISABLED": "1"}),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.order: list[str] = []

    def sweep(self, mode="sweep", selected=None, code=3):
        def locked(*_a, **_kw):
            self.order.append(mode)
            return code
        out = io.StringIO()
        with mock.patch.object(cli, "_run_locked", locked), redirect_stdout(out):
            result = cli._run(mode, None, selected)
        return result, out.getvalue()

    def daily(self, day, *, send, store=None):
        """cli 真的调到 run_day（带着 cli 自己给的 stop、log）：只把发请求、钟、短链展开换成测试的。"""
        real = search_daily.run_day
        store = store or logged_store(day.table, [])

        def run_day(**kwargs):
            return real(now=day.clock, monotonic=day.mono, send=send, sleep=lambda _s: None,
                        resolver=lambda: (lambda _url: None), **kwargs)
        stack = contextlib.ExitStack()
        for patch in (mock.patch.dict(cli.os.environ, {search_daily.ENV: "100"}),
                      mock.patch.dict(cli._REGISTRY_ROWS, {"占位": None}),
                      mock.patch.object(cli, "_panel_store", lambda **_kw: store),
                      mock.patch.object(cli, "_search_daily_tables",
                                        lambda: one_table(words=f"{WORD_A}，{WORD_B}")),
                      mock.patch.object(search_daily, "run_day", run_day)):
            stack.enter_context(patch)
        return stack

    def test_the_daily_check_runs_after_the_sweep_finished(self):
        with mock.patch.object(cli, "_search_daily", lambda *_a: self.order.append("daily")):
            code, _out = self.sweep()
        self.assertEqual((code, self.order), (3, ["sweep", "daily"]))

    def test_queue_row_and_estimate_never_run_the_daily_check(self):
        with mock.patch.object(cli, "_search_daily", lambda *_a: self.order.append("daily")):
            for mode in ("queue", "row", "estimate"):
                self.sweep(mode)
        self.assertEqual(self.order, ["queue", "row", "estimate"])

    def test_a_sweep_with_table_flag_does_not_run_the_daily_check(self):
        with mock.patch.object(cli, "_search_daily", lambda *_a: self.order.append("daily")):
            self.sweep(selected=[LABEL_A])
        self.assertEqual(self.order, ["sweep"])

    def test_an_error_in_the_daily_check_keeps_the_sweep_exit_code(self):
        env = {search_daily.ENV: "100"}
        with mock.patch.dict(cli.os.environ, env), \
                mock.patch.object(cli, "_panel_store", lambda **_kw: mock.Mock()), \
                mock.patch.object(search_daily, "run_day", side_effect=RuntimeError(WORD_A)):
            code, out = self.sweep(code=0)
        self.assertEqual(code, 0)
        self.assertIn("搜索可见日检这一次没做成（RuntimeError）", out)
        self.assertNotIn(WORD_A, out)

    def test_sys_exit_inside_the_daily_check_is_caught(self):
        def boom(**_kw):
            raise SystemExit("FEISHU_APP_ID 没配")
        with mock.patch.dict(cli.os.environ, {search_daily.ENV: "100"}), \
                mock.patch.object(cli, "_panel_store", boom):
            code, out = self.sweep(code=2)
        self.assertEqual(code, 2)
        self.assertIn("（SystemExit）", out)

    def test_off_reads_nothing_and_sends_nothing(self):
        env = {k: v for k, v in cli.os.environ.items() if k != search_daily.ENV}
        with mock.patch.dict(cli.os.environ, env, clear=True), \
                mock.patch.object(cli, "_panel_store", side_effect=AssertionError("不该读飞书")), \
                mock.patch.object(search_daily, "run_day", side_effect=AssertionError("不该跑")):
            code, out = self.sweep(code=0)
        self.assertEqual(code, 0)
        self.assertNotIn("搜索可见日检", out)

    def test_an_unparsable_cap_is_said_once_an_hour(self):
        with mock.patch.dict(cli.os.environ, {search_daily.ENV: "一百"}), \
                mock.patch.object(cli, "_panel_store", side_effect=AssertionError("不该读飞书")):
            with mock.patch.object(search_daily, "on_the_hour", lambda _t: False):
                _code, quiet = self.sweep()
            with mock.patch.object(search_daily, "on_the_hour", lambda _t: True):
                _code, loud = self.sweep()
        self.assertNotIn(search_daily.ENV, quiet)
        self.assertIn(search_daily.ENV, loud)

    def test_a_stop_signal_during_the_sweep_means_no_daily_check(self):
        previous = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
        self.addCleanup(lambda: [signal.signal(s, h) for s, h in previous.items()])

        def locked(*_a, **_kw):
            cli._install_stop_handlers(threading.Event())
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)    # 巡查跑到一半收到 SIGTERM
            return 0
        out = io.StringIO()
        with mock.patch.dict(cli.os.environ, {search_daily.ENV: "100"}), \
                mock.patch.object(cli, "_run_locked", locked), \
                mock.patch.object(cli, "_panel_store", side_effect=AssertionError("不该读飞书")), \
                mock.patch.object(search_daily, "run_day", side_effect=AssertionError("不该跑")), \
                redirect_stdout(out):
            self.assertEqual(cli._run("sweep", None, None), 0)
        self.assertIn("收到过停止信号", out.getvalue())
        self.assertNotIn("没做成", out.getvalue())

    def test_a_stop_signal_during_the_daily_check_stops_before_the_next_request(self):
        previous = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
        self.addCleanup(lambda: [signal.signal(s, h) for s, h in previous.items()])
        self.addCleanup(cli._SIGNALLED.clear)
        day = Day()
        sent = []

        def send(request, timeout):
            sent.append(request)
            if len(sent) == 1:
                # 日检发出第一次之后重新部署：SIGTERM 走的是 cli 真装上的那个处理器。
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            return by_page(request)

        def locked(*_a, **_kw):
            cli._install_stop_handlers(threading.Event())
            return 0
        out = io.StringIO()
        with self.daily(day, send=send), mock.patch.object(cli, "_run_locked", locked), \
                redirect_stdout(out):
            self.assertEqual(cli._run("sweep", None, None), 0)
        self.assertEqual(len(sent), 1, "收到信号以后一个新的付费请求都不该再起")
        self.assertIn("收到停止信号", out.getvalue())
        self.assertFalse(day.mark()["done"])

    def test_the_hard_stop_does_not_wait_for_feishu_after_the_alarm(self):
        if not hasattr(signal, "setitimer"):
            self.skipTest("这个平台没有 SIGALRM")
        day = Day()
        store = logged_store(day.table, [])
        rang = threading.Event()
        write = store.write_text

        def slow_after_alarm(key, text, **kwargs):
            if rang.is_set():
                time.sleep(5)        # 闹钟多半正是飞书卡住时响的：之后每一趟都很慢
            return write(key, text, **kwargs)
        store.write_text = slow_after_alarm

        def hang(_request, _timeout):
            try:
                time.sleep(10)       # 发出去就卡住，直到闹钟响
            finally:
                rang.set()
        with mock.patch.object(search_daily, "HARD_STOP_SECONDS", 0.5), \
                self.daily(day, send=hang, store=store):
            started = time.monotonic()
            code, out = self.sweep(code=2)
            elapsed = time.monotonic() - started
        self.assertEqual(code, 2)
        self.assertIn("（_DailyOverrun）", out)
        self.assertLess(elapsed, 3.0, "闹钟响了就走：不再写飞书（连租约都不放）")
        self.assertEqual(day.state().calls, 1, "卡住的那一次发之前就记上了")
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL)[0], 0)

    def test_without_this_rounds_registry_rows_no_tables_are_passed(self):
        seen = {}
        with mock.patch.dict(cli.os.environ, {search_daily.ENV: "100", "FEISHU_REGISTRY": "x"}), \
                mock.patch.dict(cli._REGISTRY_ROWS, {}, clear=True), \
                mock.patch.object(cli, "_panel_store", lambda **_kw: mock.Mock()), \
                mock.patch.object(search_daily, "run_day", lambda **kw: seen.update(kw)):
            self.sweep()
        self.assertIsNone(seen["tables"])
        self.assertEqual(seen["cap"], 100.0)

    def test_the_hard_stop_alarm_is_set_only_during_the_daily_check(self):
        if not hasattr(signal, "setitimer"):
            self.skipTest("这个平台没有 SIGALRM")
        seen = {}

        def run_day(**_kw):
            seen["timer"] = signal.getitimer(signal.ITIMER_REAL)[0]
            raise cli._DailyOverrun()
        before = signal.getsignal(signal.SIGALRM)
        with mock.patch.dict(cli.os.environ, {search_daily.ENV: "100"}), \
                mock.patch.object(cli, "_panel_store", lambda **_kw: mock.Mock()), \
                mock.patch.object(search_daily, "run_day", run_day):
            code, out = self.sweep(code=0)
        self.assertEqual(code, 0)
        self.assertGreater(seen["timer"], search_daily.RUN_SECONDS)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL)[0], 0)
        self.assertIs(signal.getsignal(signal.SIGALRM), before)
        self.assertIn("（_DailyOverrun）", out)

    def test_the_cli_imports_the_daily_check_inside_the_function_only(self):
        tree = ast.parse(pathlib.Path(cli.__file__).read_text(encoding="utf-8"))
        top = {a.name for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))
               for a in n.names}
        self.assertNotIn("search_daily", top)


# ---------- 日志、账本、结果里有什么 ----------


class TestPrivacy(unittest.TestCase):
    def run_with_a_failure(self):
        day = Day()
        day.sender = Sender([ok(page_of(100)), fail_500(None), fail_500(None)], default=by_page)
        with mock.patch.object(panel_settings.SettingsStore, "set_json",
                               side_effect=AssertionError("set_json 会把整段值打进日志")), \
                mock.patch.object(panel_settings.SettingsStore, "update_json",
                                  side_effect=AssertionError("update_json 会把整段值打进日志")):
            day.run(one_table((105, 5), (999, 5)))
            day.run(one_table((105, 5), (999, 5)))
        return day

    def test_logs_have_k_labels_and_counts_only(self):
        day = self.run_with_a_failure()
        text = "\n".join(day.logs + day.store_logs)
        self.assertIn("K01", text)
        self.assertIn("🔎 搜索可见日检", text)
        for secret in (WORD_A, LABEL_A, nid(105), nid(999), "xiaohongshu", "http", KEY, "tblA",
                       "bascnA", "rec105"):
            self.assertNotIn(secret, text, secret)

    def test_ledger_chunks_hold_hashes_not_words(self):
        day = self.run_with_a_failure()
        ledger = "".join(day.table.prefixed(search_daily.KEY_PREFIX + "state.").values())
        self.assertIn(visibility.keyword_hash(WORD_A), ledger)
        for key, value in day.table.prefixed(search_daily.KEY_PREFIX).items():
            if key != search_daily.KEY_RESULT:
                self.assertNotIn(WORD_A, value, key)
                self.assertNotIn(LABEL_A, value, key)

    def test_only_todays_block_in_the_result_has_word_text(self):
        day = Day()
        day.run(one_table())
        day.clock.at = bj(9)
        day.run(one_table((105, 6), ))
        result = day.result()
        self.assertEqual(result["today"]["tables"][0]["words"][0]["word"], WORD_A)
        self.assertEqual(len(result["history"]), 2)
        self.assertNotIn(WORD_A, json.dumps(result["history"], ensure_ascii=False))
        # 页面上词的原文只留最近两天那一份。
        text = day.table.value(search_daily.KEY_RESULT)
        later = search_daily.view(text, cap=100.0, problem="", feishu_base=BASE, now=bj(12))
        self.assertNotIn(WORD_A, json.dumps(later, ensure_ascii=False))
        fresh = search_daily.view(text, cap=100.0, problem="", feishu_base=BASE, now=bj(10))
        self.assertIn(WORD_A, json.dumps(fresh, ensure_ascii=False))

    def test_history_keeps_the_last_14_days_newest_first(self):
        result = None
        for offset in range(20):
            when = datetime(2026, 12, 1, tzinfo=BJ) + timedelta(days=offset)
            today = {"day": when.strftime("%Y-%m-%d"), "done": True, "tables": [
                {"label": LABEL_A, "app_token": "bascnA", "table_id": "tblA",
                 "counts": {"词": 1, "帖子": offset}, "words": [{"k": "K01", "word": WORD_A}]}]}
            result = search_daily.merge_result(result, today, {"month": "2026-12"}, cap=100.0,
                                               price=PRICE, now=when.timestamp())
        days = [h["day"] for h in result["history"]]
        self.assertEqual(len(days), search_daily.HISTORY_DAYS)
        self.assertEqual(days, sorted(days, reverse=True))
        self.assertEqual(days[0], "2026-12-20")
        self.assertEqual(result["history"][0]["tables"]["bascnA|tblA"]["帖子"], 19)

    def test_an_oversized_result_is_trimmed_under_the_cell_limit_keeping_counts(self):
        found = [{"k": "K01", "rank": i, "note_id": nid(i), "url": f"https://example.invalid/{i}",
                  "record_id": f"rec{i}"} for i in range(1, 31)]
        tables = [{"label": f"表{i}", "app_token": "bascnA", "table_id": f"tbl{i}",
                   "counts": {"词": 15, "帖子": 30, "前20": 3}, "found": list(found),
                   "words": [{"k": f"K{j:02d}", "word": "占" * 40} for j in range(15)]}
                  for i in range(10)]
        result = {"v": 1, "month": {"month": "2026-12", "calls": 9, "yuan": 0.65},
                  "today": {"day": "2026-12-08", "tables": tables},
                  "history": [{"day": f"2026-11-{d:02d}", "tables": {}} for d in range(1, 15)]}
        text = search_daily.fit(result, limit=6000)
        self.assertLessEqual(len(text), 6000)
        kept = json.loads(text)
        self.assertEqual(kept["month"], result["month"])
        self.assertEqual([t["counts"] for t in kept["today"]["tables"]],
                         [t["counts"] for t in tables])
        self.assertTrue(all(t.get("found_cut") for t in kept["today"]["tables"]))


# ---------- 策略面板那一块 ----------


def page_for(view) -> str:
    return panel_view.strategy_page(board=None, error="", fetched_at=0.0,
                                    search_daily_html=search_daily_view.section(view))


def ranked_day() -> Day:
    day = Day()
    day.run(one_table((105, 5), (999, 5)))
    return day


class TestPage(unittest.TestCase):
    def view(self, text, *, cap=100.0, problem="", now=NOON + 600, **kwargs):
        return search_daily.view(text, cap=cap, problem=problem, feishu_base=BASE, now=now,
                                 **kwargs)

    def test_the_page_says_off_until_the_owner_sets_a_cap(self):
        off = search_daily_view.section(self.view(None, cap=None))
        # 空着和设成 0 都是 cap=None（search_daily.monthly_cap），这句两种都说到，不说「还没定」（12-13 夜复核）。
        self.assertIn("没开：每月上限没设，或者设成了 0（关着）。要开就截图发 owner。", off)
        self.assertNotIn("还没定", off)
        for raw in ("", "0"):
            cap, problem = search_daily.monthly_cap({search_daily.ENV: raw})
            self.assertEqual((cap, problem), (None, ""))
            self.assertIn("设成了 0（关着）", search_daily_view.section(self.view(None, cap=cap, problem=problem)))
        self.assertNotIn("找技术", off)
        self.assertNotIn("负责人", off)
        self.assertNotIn(search_daily.ENV, off, "设置名不上页面（12-14 前界面小改）")
        bad = search_daily_view.section(self.view(None, cap=None, problem=search_daily.CAP_PROBLEM))
        self.assertIn("每月上限写得看不懂", bad)
        unset = search_daily_view.section(None)
        self.assertIn("日检的账本和结果还没地方存。截图发 owner。", unset)
        self.assertNotIn("FEISHU_REGISTRY", unset)
        old = search_daily_view.section(self.view(ranked_day().table.value(search_daily.KEY_RESULT),
                                                  cap=None))
        self.assertIn("关之前查的", old)

    def test_the_page_shows_counts_words_and_found_posts_with_row_links(self):
        html = search_daily_view.section(self.view(ranked_day().table.value(search_daily.KEY_RESULT)))
        self.assertIn(f"<b>{LABEL_A}</b>：查了 <span class=num>1</span> 个词", html)
        self.assertIn(f"K01 {WORD_A} · 3 页 · 搜到我们 1 篇", html)
        self.assertIn("第 6 位", html)
        self.assertIn(f"https://www.xiaohongshu.com/explore/{nid(105)}", html)
        self.assertIn("&amp;record=rec105", html)
        self.assertIn("前20 <span class=num>1</span>", html)
        self.assertIn("没搜到 <span class=num>1</span>", html)
        self.assertIn("近 14 天", html)
        self.assertIn("查完了", html)
        self.assertIn("面板", search_daily_view.section(self.view(
            ranked_day().table.value(search_daily.KEY_RESULT), read_at=NOON + 300)))

    def test_the_page_says_when_the_month_cap_was_hit(self):
        day = Day(cap=round(PRICE * 2.5, 4))
        day.run(one_table())
        view = self.view(day.table.value(search_daily.KEY_RESULT), cap=round(PRICE * 2.5, 4),
                         now=NOON + 40 * 3600)
        html = search_daily_view.section(view)
        # 策略面板只说不再查、数停在哪天；上限、钱和「把上限调高」在监控面板（12-13 交接前）。
        self.assertIn("<p class=strat-flag>本月不再查，数停在 12-08。</p>", html)
        self.assertNotIn("上限", html)
        brief = search_daily_view.monitor_brief(view)
        # 监控面板那句红字用全站都上色的 .strat-flag（.bad 只在策略页上色）；同一个状态只说一遍（12-13 复核）。
        self.assertIn("<p class=strat-flag>本月上限 12-08 12:00 到了：要接着查就把上限调高（下一轮巡查起生效），"
                      "或者等下个月 1 号。</p>", brief)
        self.assertNotIn("class=bad", brief)
        self.assertIn("这个月不再查了，没有今天的参照；试跑照常能点。", brief)
        for once in ("本月上限", "另记一本账", "不再查"):
            self.assertEqual(brief.count(once), 1, once)
        self.assertEqual(view["stale_hint"], "", "上限到了不再写新结果，不该说 cron 没在跑")

    def test_a_capped_month_says_it_stopped_instead_of_pointing_at_the_cron_log(self):
        cap = round(PRICE * 2.5, 4)
        day = Day(cap=cap)
        day.run(one_table())
        text = day.table.value(search_daily.KEY_RESULT)
        for now in (NOON + 600, bj(10, 14)):              # 上限到的那一天、两天以后
            html = search_daily_view.section(self.view(text, cap=cap, now=now))
            self.assertIn("本月不再查，数停在 12-08。", html)
            # 12-13 夜：上面红字已经说了不再查，下面这一句不再说一遍。
            self.assertIn("写的这一份，没查完。", html)
            self.assertEqual(html.count("不再查"), 1, "「这个月不再查」只说一次")
            self.assertNotIn("还没查完，下一轮巡查接着查", html)
            self.assertNotIn("还没写出来", html)
            self.assertNotIn("看 cron 日志", html)
        # cron 日志里也说（大约每小时一句），和页面对得上。
        day.clock.at = bj(10, 14)
        day.logs.clear()
        self.assertEqual(day.run(one_table((105, 6))).status, "capped")
        self.assertTrue(any(line.startswith("⏸") and "本月上限到了" in line for line in day.logs))
        day.clock.at = bj(10, 14, 20)
        day.logs.clear()
        self.assertEqual(day.run(one_table((105, 6))).status, "capped")
        self.assertEqual(day.logs, [])

    def test_a_hand_edited_result_cell_only_affects_this_block(self):
        good = json.loads(ranked_day().table.value(search_daily.KEY_RESULT))
        edits = {
            "at": lambda v: v.update(at="x"),
            "rank": lambda v: v["today"]["tables"][0]["found"][0].update(rank="abc"),
            "calls": lambda v: v["month"].update(calls="abc"),
            "price": lambda v: v.update(price="abc"),
            "capped": lambda v: v["today"]["tables"][0].update(capped="x"),
            "history": lambda v: v["history"][0].update(tables=[1]),
            "found": lambda v: v["today"]["tables"][0].update(found=5),
            "huge": lambda v: v.update(at=1e400),
        }
        for name, edit in edits.items():
            with self.subTest(name):
                value = copy.deepcopy(good)
                edit(value)
                html = search_daily_view.section(self.view(json.dumps(value)))
                self.assertIn("搜索可见（每天一次）", html)
        # 漏网的也只这一块说一句、不带值，不往外抛（外面是整个策略页）。
        with mock.patch.object(search_daily_view, "_capped_line", side_effect=ValueError(WORD_A)):
            html = search_daily_view.section(self.view(json.dumps(good)))
        self.assertIn("日检结果那一格读不懂", html)
        self.assertNotIn(WORD_A, html)

    def test_the_page_says_when_today_has_not_started_yet(self):
        text = ranked_day().table.value(search_daily.KEY_RESULT)
        early = search_daily_view.section(self.view(text, now=bj(9, 9)))
        self.assertIn("今天（12-09）的还没开始", early)
        late = search_daily_view.section(self.view(text, now=bj(9, 13)))
        self.assertIn("今天（12-09）的还没写出来", late)
        self.assertIn("过了中午还这样，截图发 owner。", late)
        self.assertNotIn("技术", late)

    def test_the_section_has_no_button_form_or_fetch(self):
        html = search_daily_view.section(self.view(ranked_day().table.value(search_daily.KEY_RESULT)))
        for banned in ("<button", "<form", "<script", "fetch(", "onclick", "/api/"):
            self.assertNotIn(banned, html)
        page = page_for(self.view(None))
        self.assertEqual(page.count("<form"), 1, "只有「退出」那一个表单")

    def test_words_and_labels_are_escaped(self):
        result = {"v": 1, "at": NOON, "cap": 100.0, "price": PRICE,
                  "month": {"month": "2026-12", "calls": 3, "yuan": 0.2},
                  "today": {"day": "2026-12-08", "done": True, "tables": [{
                      "label": "<script>alert(1)</script>", "app_token": "bascnA",
                      "table_id": "tblA", "column": "ok", "words_total": 1,
                      "counts": {"词": 1, "帖子": 1, "前20": 1},
                      "words": [{"k": "K01", "word": "<img src=x onerror=alert(1)>", "pages": 3,
                                 "complete": True, "ours": 1}],
                      "found": [{"k": "K01", "rank": 1, "note_id": "x",
                                 "url": "javascript:alert(1)", "record_id": "rec1"}]}]},
                  "history": []}
        html = search_daily_view.section(self.view(json.dumps(result)))
        self.assertNotIn("<script>alert", html)
        self.assertNotIn("<img src=x", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("javascript:", html)

    def test_money_carries_the_num_class_and_two_decimals(self):
        view = self.view(ranked_day().table.value(search_daily.KEY_RESULT))
        self.assertNotIn("¥", search_daily_view.section(view), "策略面板这一块不写钱（12-13 交接前）")
        html = search_daily_view.monitor_brief(view)
        import re
        holders = re.findall(r"<([a-z]+)([^>]*)>([^<]*¥[^<]*)</\1>", html)
        self.assertTrue(holders)
        self.assertEqual([h for h in holders if "num" not in h[1]], [])
        text = re.sub(r"<[^>]+>", " ", html)
        self.assertEqual([m for m in re.findall(r"¥[\d,]+(?:\.\d+)?", text)
                          if not re.fullmatch(r"¥[\d,]+\.\d{2}", m)], [])

    def test_the_search_check_toggle_no_longer_says_it_is_free(self):
        import inspect
        source = inspect.getsource(panel_view)
        self.assertNotIn("勾上本身不花钱", source)
        self.assertIn("算在每月上限里", source)


class TestFeed(unittest.TestCase):
    def make(self, table, *, wall=NOON):
        self.pending = []
        self.logs = []
        self.mono = Clock(0.0)
        self.wall = Clock(wall)
        return search_daily.Feed(lambda: settings_store(table), feishu_base=BASE,
                                 environ={search_daily.ENV: "100"}, clock=self.mono,
                                 wall=self.wall, spawn=self.pending.append, log=self.logs.append)

    def test_an_old_copy_being_reread_raises_no_false_alarm(self):
        # 面板 12-05 10:00 读过一次（那一格里是 12-04 的），之后没人看；12-06 14:00 头一个打开。
        day = Day(at=bj(4))
        day.run(one_table((105, 5)))
        feed = self.make(day.table, wall=bj(5, 10))
        feed.view()
        self.pending.pop()()
        self.wall.at, self.mono.at = bj(6, 14), 2 * 86400.0
        view = feed.view()
        self.assertEqual(len(self.pending), 1, "后台重读起来了；打开页面不等它")
        self.assertTrue(view["refreshing"])
        self.assertEqual(view["stale_hint"], "")
        html = search_daily_view.section(view)
        self.assertIn("后台正在重读", html)
        self.assertNotIn("还没写出来", html)
        self.assertNotIn("超过 36 小时", html)
        self.assertNotIn("每 5 分钟读一次", html)
        self.pending.pop()()
        fresh = feed.view()                       # 重读完了还是 12-04 的：这时候才是真的没写
        self.assertFalse(fresh["refreshing"])
        self.assertIn("超过 36 小时", fresh["stale_hint"])

    def test_a_cell_the_view_cannot_read_is_logged_by_type_only(self):
        table = ranked_day().table
        feed = self.make(table)
        feed.view()
        self.pending.pop()()
        real = search_daily.view

        def picky(text, **kwargs):
            if text is not None:
                raise ValueError(WORD_A)
            return real(text, **kwargs)
        with mock.patch.object(search_daily, "view", picky):
            view = feed.view()
        self.assertIsNone(view["result"])
        self.assertEqual(view["read_error"], search_daily.BROKEN)
        self.assertEqual(self.logs, ["⚠ 策略面板：日检结果那一格读不懂（ValueError），这一块先不显示"])
        html = search_daily_view.section(view)
        self.assertIn("日检结果那一格读不懂", html)
        self.assertNotIn("还没有日检结果", html)

    def test_the_feed_reads_the_result_once_per_cache_window(self):
        table = ranked_day().table
        feed = self.make(table)
        searches = table.searches
        first = feed.view()
        self.assertTrue(first["loading"])
        self.assertEqual(table.searches, searches, "打开页面不等飞书")
        self.assertEqual(len(self.pending), 1)
        self.pending.pop()()
        self.assertEqual(table.searches, searches + 1)
        self.assertEqual(feed.view()["result"]["today"]["day"], "2026-12-08")
        self.mono.at += search_daily.FEED_CACHE_SECONDS - 1
        feed.view()
        self.assertEqual(self.pending, [])
        self.mono.at += 2
        feed.view()
        self.assertEqual(len(self.pending), 1)

    def test_a_failed_read_keeps_the_last_copy_and_retries_in_a_minute(self):
        table = ranked_day().table
        feed = self.make(table)
        feed.view()
        self.pending.pop()()
        table.search = mock.Mock(side_effect=RuntimeError("断了"))
        self.mono.at += search_daily.FEED_CACHE_SECONDS + 1
        feed.view()
        self.pending.pop()()
        view = feed.view()
        self.assertIn("读不到日检结果", view["read_error"])
        self.assertIsNotNone(view["result"])
        self.mono.at += search_daily.FEED_RETRY_SECONDS + 1
        feed.view()
        self.assertEqual(len(self.pending), 1)


class TestStrategyRoute(unittest.TestCase):
    """真起一个面板：打开 /strategy、拉 /api/strategy 都只拿内存里那一份，不为日检读飞书。"""

    def setUp(self):
        quiet = mock.patch.object(panel.PanelHandler, "log_message", lambda self, fmt, *a: None)
        quiet.start()
        self.addCleanup(quiet.stop)
        self.table = ranked_day().table
        self.pending = []
        # 墙上的钟钉在日检那一天（NOON + 10 分钟）：不钉的话过了北京时间 12-10 那一天，那一份就「旧」过
        # WORDS_SHOWN_DAYS，页面把词藏掉，这条测试跟着真实日期变红（2026-12-11 0 点起就是这样）。
        self.feed = search_daily.Feed(lambda: settings_store(self.table), feishu_base=BASE,
                                      environ={search_daily.ENV: "100"}, spawn=self.pending.append,
                                      wall=lambda: NOON + 600)
        config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0,
                                   cache_seconds=999)
        cache = panel.Cache(lambda: summary.Overview(projects=[]), ttl=999)
        cache.refresh()
        self.addCleanup(cache.stop)
        self.server = panel.build_server(config, cache, settings=Settings(),
                                         search_daily=self.feed, host="localhost")
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()
        port = self.server.server_address[1]
        self.base = f"http://localhost:{port}"
        login = urllib.request.Request(f"{self.base}/login",
                                       data=b"password=" + GOOD_PASSWORD.encode())

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        self.opener = urllib.request.build_opener(NoRedirect)
        try:
            response = self.opener.open(login, timeout=5)
            headers = response.headers
        except urllib.error.HTTPError as exc:
            headers = exc.headers
        cookie = headers.get("Set-Cookie") or ""
        self.cookie = {"Cookie": f"{panel.COOKIE_NAME}={cookie.split('=', 1)[1].split(';')[0]}"}

    def get(self, path):
        request = urllib.request.Request(self.base + path, headers=self.cookie)
        return self.opener.open(request, timeout=5).read().decode("utf-8")

    def test_the_page_and_the_api_read_nothing_on_the_request_path(self):
        searches = self.table.searches
        page = self.get("/strategy")
        api = json.loads(self.get("/api/strategy"))
        self.assertEqual(self.table.searches, searches)
        self.assertIn("搜索可见（每天一次）", page)
        self.assertIn("还在读日检结果", page)
        self.assertTrue(api["search_daily"]["loading"])
        self.pending[0]()
        page = self.get("/strategy")
        self.assertIn(WORD_A, page)
        self.assertEqual(json.loads(self.get("/api/strategy"))["search_daily"]["result"]["today"]
                         ["tables"][0]["label"], LABEL_A)

    def test_a_hand_edited_cell_keeps_the_strategy_page_up(self):
        value = json.loads(self.table.value(search_daily.KEY_RESULT))
        value.update(at="x", price="abc")
        value["month"]["calls"] = "abc"
        value["history"][0]["tables"] = [1]
        value["today"]["tables"][0]["found"][0]["rank"] = "abc"
        settings_store(self.table).write_text(search_daily.KEY_RESULT, json.dumps(value))
        self.get("/strategy")                     # 头一次打开：后台读那一格
        self.pending.pop()()
        page = self.get("/strategy")
        self.assertIn("搜索可见（每天一次）", page)
        self.assertIn("</html>", page)
        api = json.loads(self.get("/api/strategy"))
        self.assertEqual(api["search_daily"]["result"]["at"], "x")

    def test_the_panel_never_calls_run_day(self):
        for module in (panel, search_daily_view):
            names = _called_names(module)
            self.assertFalse({n for n in names if n.split(".")[-1] in ("run_day", "_DayRun")},
                             module.__name__)


if __name__ == "__main__":
    unittest.main()
