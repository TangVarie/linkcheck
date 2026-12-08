"""逐项目参数（2026-10-30）：刷新频率三档、小红书加扫「最新」那一页、
开了最新评论的项目负面评论攒到点「已处理」为止、改参数前后的花费估算。"""

import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

import cli
from xhsearch import (analyze, keep, negatives, panel, protocol, provision, providers,
                      registry, rows, runner, summary)
from xhsearch.config import Settings
from xhsearch.rows import Row

NOW = datetime(2026, 10, 30, 8, tzinfo=timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)
HOUR_MS = 3_600_000
POST_ID = "6aa749520000000000000004"
LINK = "https://www.xiaohongshu.com/explore/" + POST_ID


def entry(**values):
    return registry.Entry(record_id="recP", label="TUGE", thresholds=values)


def comment(text, cid, **kw):
    return analyze.CommentView(text, comment_id=cid, **kw)


def xhs_row(**kw):
    kw.setdefault("publish_time_ms", int((NOW - timedelta(days=1)).timestamp() * 1000))
    kw.setdefault("negative_keywords", ["踩雷"])
    return Row("rec1", LINK, **kw)


class TestParameters(unittest.TestCase):
    def test_intervals_and_latest_threshold_apply_to_that_table_only(self):
        base = Settings()
        per_table = registry.apply_overrides(base, entry(**{
            registry.COL_INTERVAL_LATE: 48, registry.COL_LATEST_OVER: 5}))
        self.assertEqual(per_table.refresh.tiers, [(2, 8), (7, 24), (30, 48)])
        self.assertEqual(per_table.latest_comments_over, 5)
        self.assertEqual(base.refresh.tiers, [(2, 8), (7, 24), (30, 72)], "不能串到别的表")
        self.assertIsNone(base.latest_comments_over)
        self.assertEqual(per_table.refresh.interval_hours_for_age(20), 48)

    def test_zero_means_always_scan_latest_and_bad_values_are_reported(self):
        override = registry.read_overrides(entry(**{
            registry.COL_LATEST_OVER: 0, registry.COL_INTERVAL_EARLY: 0,
            registry.COL_INTERVAL_WEEK: 24 * 61}), Settings())
        self.assertEqual(override.values, {registry.COL_LATEST_OVER: 0})
        self.assertEqual(len(override.problems), 2)

    def test_every_parameter_column_has_a_form_spec_with_its_global_default(self):
        specs = registry.param_specs(Settings())
        self.assertEqual({s["column"] for s in specs}, set(registry.THRESHOLD_COLUMNS))
        by = {s["column"]: s for s in specs}
        self.assertEqual(by[registry.COL_INTERVAL_LATE]["default"], 72)
        self.assertIsNone(by[registry.COL_LATEST_OVER]["default"], "默认不扫最新")
        self.assertIn("只对小红书", by[registry.COL_LATEST_OVER]["hint"])

    def test_saving_creates_missing_registry_columns_instead_of_failing(self):
        table = mock.Mock()
        table.fields_meta.return_value = {registry.COL_LABEL: {}, registry.COL_ARCHIVE_DAYS: {}}
        made = registry.set_thresholds(table, "recP", {
            registry.COL_INTERVAL_LATE: 48, registry.COL_LATEST_OVER: None,
            registry.COL_ARCHIVE_DAYS: 40})
        self.assertEqual(made, [registry.COL_INTERVAL_LATE])
        table.create_field.assert_called_once_with(
            {"field_name": registry.COL_INTERVAL_LATE, "type": 2, "property": {"formatter": "0"}})
        fields = table.batch_update.call_args.args[0][0]["fields"]
        self.assertEqual(fields, {registry.COL_INTERVAL_LATE: 48, registry.COL_ARCHIVE_DAYS: 40},
                         "清空一个不存在的格子不用建列")


class TestLatestPage(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()
        self.settings.latest_comments_over = 5

    def test_xhs_plans_a_conditional_latest_page_and_douyin_does_not(self):
        calls = rows.plan_calls(xhs_row(), self.settings, NOW)
        self.assertEqual([c.arguments.get("sort") for c in calls], ["default", "latest"])
        self.assertTrue(calls[1].latest_page)
        self.assertEqual(calls[1].min_count, 5)
        douyin = Row("rec2", "https://www.douyin.com/video/7448118824848588801",
                     publish_time_ms=NOW_MS - 86_400_000)
        self.assertFalse(any(c.latest_page for c in rows.plan_calls(douyin, self.settings, NOW)))
        self.assertEqual(len(rows.plan_calls(xhs_row(), Settings(), NOW)), 1, "默认不扫")

    def test_both_vendors_get_their_own_name_for_latest(self):
        tikhub = providers._tikhub_build("k", "xhs", "comments", {"note_id": POST_ID, "sort": "latest"})
        self.assertIn("sort_strategy=latest_v2", tikhub.url)
        sdx = providers._sdx_build("k", "xhs", "comments", {"note_id": POST_ID, "sort": "latest"})
        self.assertIn('"sort_type": "time_descending"', sdx.body)
        self.assertIn("sort_strategy=default",
                      providers._tikhub_build("k", "xhs", "comments",
                                              {"note_id": POST_ID, "sort": "default"}).url)

    def fetch(self, count, latest_result):
        sent = []

        def fake_call(call, *args, **kwargs):
            sent.append(call.arguments.get("sort"))
            if call.latest_page:
                return latest_result
            return protocol.Ok({"comment_count": count, "items": [
                {"content": "好用", "comment_id": "c1", "is_pinned": True,
                 "is_author_comment": False}]})
        with mock.patch.object(runner, "_call", side_effect=fake_call):
            fetched = runner._fetch_calls(
                rows.plan_calls(xhs_row(), self.settings, NOW), {"tikhub": "k"}, self.settings,
                deadline=None, timeout=1, disabled=set(), tally={}, lock=None, watch=None,
                expand_failure="")
        return fetched, sent

    def test_latest_page_is_only_bought_when_the_post_has_more_comments(self):
        latest = protocol.Ok({"comment_count": 9, "items": [
            {"content": "踩雷了", "comment_id": "c9"}]})
        fetched, sent = self.fetch(5, latest)
        self.assertEqual(sent, ["default"], "5 条没超过门槛，默认那一页已经装全")
        self.assertIsNone(fetched.snapshot.latest_comments)
        fetched, sent = self.fetch(9, latest)
        self.assertEqual(sent, ["default", "latest"])
        self.assertEqual([c.comment_id for c in fetched.snapshot.latest_comments], ["c9"])
        self.assertEqual([c.comment_id for c in fetched.snapshot.comments], ["c1"],
                         "默认那一页不能被最新那一页盖掉")
        self.assertTrue(fetched.snapshot.author_reported)
        self.assertFalse(fetched.snapshot.latest_author_reported,
                         "最新那一页没带作者标记，就按它自己的不可信算")

    def test_a_failed_latest_page_does_not_fail_the_row(self):
        err = protocol.Err(protocol.Failure.RATE_LIMIT, "429", "too fast")
        with mock.patch.object(runner.time, "sleep"):
            fetched, _ = self.fetch(9, err)
        self.assertIsNone(fetched.error)
        self.assertIn("too fast", fetched.snapshot.latest_error)

    def test_negatives_use_both_pages_but_pin_and_seed_only_the_default_page(self):
        snap = analyze.Snapshot("xhs", comment_count=30, comments=[
            comment("好用 推荐", "c1", is_pinned=True), comment("踩雷 别买", "c2")],
            latest_comments=[comment("踩雷 别买", "c2"), comment("用了踩雷", "c3"),
                             comment("求链接 推荐", "c4")])
        verdict = analyze.decide(snap, self.settings, previous_comment_count=30, age_hours=24,
                                 seed_keywords=["求链接"], negative_keywords=["踩雷"])
        self.assertEqual([h.comment.comment_id for h in verdict.negative_hits], ["c2", "c3"],
                         "两页都有的那条只算一次")
        self.assertTrue(verdict.negative_hits[1].comment.from_latest)
        self.assertIsNone(verdict.seed_hit, "评论状态说的是默认那一屏，最新页里的不算")
        self.assertIs(verdict.pin, analyze.Pin.PINNED)
        digest = analyze.format_negative_digest(verdict.negative_hits, self.settings.digest)
        self.assertIn("最新", digest.splitlines()[1])
        self.assertIn("1 条只在最新那一页", "；".join(verdict.notes))

    def test_each_page_uses_its_own_author_marker_trust(self):
        own = comment("踩雷？不会的，温和配方", "mine", is_author=True)
        trusted_latest = analyze.Snapshot("xhs", comment_count=30, comments=[comment("好", "c1")],
                                          author_reported=False, latest_comments=[own],
                                          latest_author_reported=True)
        verdict = analyze.decide(trusted_latest, self.settings, previous_comment_count=30,
                                 age_hours=24, negative_keywords=["踩雷"])
        self.assertEqual(verdict.negative_hits, [], "最新那一页的作者标记可信，自家回复要排除")
        untrusted_latest = analyze.Snapshot("xhs", comment_count=30, comments=[comment("好", "c1")],
                                            latest_comments=[own], latest_author_reported=False)
        verdict = analyze.decide(untrusted_latest, self.settings, previous_comment_count=30,
                                 age_hours=24, negative_keywords=["踩雷"])
        self.assertEqual([h.comment.comment_id for h in verdict.negative_hits], ["mine"],
                         "不可信的标记不拿来排除")
        self.assertIn("不报作者标记", "；".join(verdict.notes))

    def test_an_empty_default_page_still_lets_the_latest_page_be_checked(self):
        snap = analyze.Snapshot("xhs", comment_count=30, comments=[],
                                latest_comments=[comment("用了踩雷", "c3")])
        verdict = analyze.decide(snap, self.settings, previous_comment_count=30, age_hours=24,
                                 seed_keywords=["求链接"], negative_keywords=["踩雷"])
        self.assertTrue(verdict.negative_checked)
        self.assertEqual([h.comment.comment_id for h in verdict.negative_hits], ["c3"])
        self.assertFalse(verdict.seed_checked, "评论状态仍只认默认那一页")
        self.assertFalse(verdict.pin_checked)

    def test_projects_with_different_latest_thresholds_do_not_share_a_fetch(self):
        strict = Settings()
        strict.latest_comments_over = 100
        key5 = rows.share_key(rows.plan_calls(xhs_row(), self.settings, NOW))
        key100 = rows.share_key(rows.plan_calls(xhs_row(), strict, NOW))
        self.assertNotEqual(key5, key100,
                            "门槛 100 那边只取了默认那一页，门槛 5 那边不能拿它顶替")

    def test_a_missing_latest_page_is_said_out_loud(self):
        snap = analyze.Snapshot("xhs", comment_count=30, comments=[comment("好", "c1")],
                                latest_error="[rate_limit/429] too fast")
        verdict = analyze.decide(snap, self.settings, previous_comment_count=30, age_hours=24,
                                 negative_keywords=["踩雷"])
        self.assertIn("「最新」排序那一页没取到", "；".join(verdict.notes))


def hit(text, cid, word="踩雷", latest=False):
    return analyze.KeywordHit(word, comment(text, cid, from_latest=latest))


class TestNegativeLedger(unittest.TestCase):
    def test_comments_pushed_off_the_page_stay_until_resolved(self):
        post = "xhs:" + POST_ID
        pending, memory = negatives.advance(None, post_key=post, hits=[hit("踩雷A", "a")],
                                            now_ms=NOW_MS, cut_ms=None)
        self.assertEqual([p.key for p in pending], ["id:a"])
        later = NOW_MS + 8 * HOUR_MS
        pending, memory = negatives.advance(memory, post_key=post, hits=[hit("踩雷B", "b")],
                                            now_ms=later, cut_ms=None)
        self.assertEqual([p.key for p in pending], ["id:b", "id:a"], "这一轮的在前，挤出去的还在")
        self.assertIsNone(pending[1].hit)
        # 运营看到的是 later 那一次的结果、点了已处理；之后 a 又出现、c 是新的
        pending, memory = negatives.advance(
            memory, post_key=post, hits=[hit("踩雷A", "a"), hit("踩雷C", "c")],
            now_ms=later + 8 * HOUR_MS, cut_ms=later)
        self.assertEqual([p.key for p in pending], ["id:c"], "处理过的再看到也不提醒")
        self.assertEqual(len(memory["i"]), 3)
        pending, _ = negatives.advance(memory, post_key="xhs:other", hits=[],
                                       now_ms=later, cut_ms=None)
        self.assertEqual(pending, [], "链接换成另一篇，旧的那篇的不算")

    def test_old_items_expire_and_rows_are_capped(self):
        post = "xhs:p"
        old = NOW_MS - (negatives.KEEP_DAYS + 1) * 86_400_000
        _, memory = negatives.advance(None, post_key=post, hits=[hit("踩雷", "old")],
                                      now_ms=old, cut_ms=None)
        pending, memory = negatives.advance(memory, post_key=post, hits=[],
                                            now_ms=NOW_MS, cut_ms=None)
        self.assertEqual(pending, [])
        many = [hit(f"踩雷{i}", f"x{i}") for i in range(negatives.MAX_ITEMS_PER_ROW + 5)]
        pending, memory = negatives.advance(None, post_key=post, hits=many,
                                            now_ms=NOW_MS, cut_ms=None)
        self.assertEqual(len(pending), negatives.MAX_ITEMS_PER_ROW + 5, "这一轮看到的不丢")
        _, memory = negatives.advance(memory, post_key=post, hits=[hit("踩雷new", "new")],
                                      now_ms=NOW_MS + 1, cut_ms=None)
        self.assertEqual(len(memory["i"]), negatives.MAX_ITEMS_PER_ROW)

    def test_undo_brings_handled_comments_back_and_the_cell_never_overflows(self):
        _, memory = negatives.advance(None, post_key="p", hits=[hit("踩雷A", "a")],
                                      now_ms=NOW_MS, cut_ms=None)
        pending, memory = negatives.advance(memory, post_key="p", hits=[hit("踩雷A", "a")],
                                            now_ms=NOW_MS + 10, cut_ms=NOW_MS, cut_at=NOW_MS + 5)
        self.assertEqual(pending, [])
        self.assertEqual(memory["i"][0]["d"], NOW_MS + 5, "记的是点「已处理」的时刻")
        pending, memory = negatives.advance(memory, post_key="p", hits=[], now_ms=NOW_MS + 20,
                                            cut_ms=None, reopened_ms=NOW_MS + 15)
        self.assertEqual([(p.key, p.content) for p in pending], [("id:a", "踩雷A")],
                         "撤销之后回到待处理，正文还在")
        # 撤销之后又点了一次已处理（时刻在撤销之后）：撤销那一笔不再把它翻回来
        pending, _ = negatives.advance(memory, post_key="p", hits=[], now_ms=NOW_MS + 40,
                                       cut_ms=NOW_MS + 20, cut_at=NOW_MS + 30,
                                       reopened_ms=NOW_MS + 15)
        self.assertEqual(pending, [])
        ledger = negatives.TableLedger("tbl1", {}, {}, Settings())
        for i in range(400):
            ledger.apply(f"rec{i}", "p", [hit("踩雷" * 30 + str(j), f"c{i}-{j}") for j in range(5)],
                         NOW_MS + i)
        payload = ledger.payload(NOW_MS + 500)
        import json
        self.assertLessEqual(len(json.dumps(payload, ensure_ascii=False)), negatives.MAX_CHARS)
        self.assertGreater(ledger.dropped_rows, 0)
        self.assertNotIn("rec0", payload["rows"], "先丢最久没动的行")
        self.assertIn("rec399", payload["rows"])

    def test_a_short_link_resolved_to_an_id_keeps_its_memory_and_resolution(self):
        short = "https://v.douyin.com/abc123/"
        before = Row("rec1", short)
        after = Row("rec1", short, resolved_id_cell="7448118824848588801 ← " + short)
        self.assertNotEqual(rows.post_key(before), rows.post_key(after))
        self.assertEqual(rows.post_aliases(after), {rows.post_key(before), rows.post_key(after)})
        ledger = negatives.TableLedger("tbl1", {}, {}, Settings())
        ledger.apply("rec1", rows.post_key(before), [hit("踩雷", "a")], NOW_MS,
                     aliases=rows.post_aliases(before))
        pending, _ = ledger.apply("rec1", rows.post_key(after), [], NOW_MS + HOUR_MS,
                                  aliases=rows.post_aliases(after))
        self.assertEqual([p.key for p in pending], ["id:a"], "展开成 ID 之后还是同一篇")
        found = Settings().negative_status.found
        ledger.resolved["tbl1/rec1"] = {"reasons": [found], "seen": NOW_MS + HOUR_MS,
                                        "post_key": rows.post_key(before)}
        pending, _ = ledger.apply("rec1", rows.post_key(after), [], NOW_MS + 2 * HOUR_MS,
                                  aliases=rows.post_aliases(after))
        self.assertEqual(pending, [], "展开之前点的「已处理」照样认")
        other = Row("rec1", "https://v.douyin.com/zzz999/")
        pending, _ = ledger.apply("rec1", rows.post_key(other), [], NOW_MS + 3 * HOUR_MS,
                                  aliases=rows.post_aliases(other))
        self.assertEqual(pending, [])

    def test_resolution_cut_reads_what_the_operator_saw(self):
        found = Settings().negative_status.found
        resolved = {"tbl1/rec1": {"reasons": [found], "seen": 111, "at": 222, "post_key": "xhs:p"}}
        self.assertEqual(negatives.resolution_cut(resolved, "tbl1", "rec1", "xhs:p", found),
                         (111, 222))
        self.assertIsNone(negatives.resolution_cut(resolved, "tbl1", "rec1", "xhs:q", found))
        resolved["tbl1/rec1"]["state"] = "processing"
        self.assertIsNone(negatives.resolution_cut(resolved, "tbl1", "rec1", "xhs:p", found),
                          "正在处理不是处理完")
        other = {"tbl1/rec1": {"reasons": ["置顶掉了"], "seen": 111}}
        self.assertIsNone(negatives.resolution_cut(other, "tbl1", "rec1", "xhs:p", found))

    def test_digest_keeps_the_panel_count_format(self):
        settings = Settings()
        pending, _ = negatives.advance(None, post_key="p", hits=[
            hit(f"踩雷{i}", f"c{i}") for i in range(12)], now_ms=NOW_MS, cut_ms=None)
        text = negatives.format_digest(pending, settings.digest, minute=settings.display.minute)
        self.assertEqual(summary.negative_digest_count(text, settings), (12, False))
        earlier = negatives.Pending("id:z", "踩雷", "很久以前" * 20, NOW_MS, from_latest=True)
        line = negatives.format_digest([earlier], settings.digest, minute=settings.display.minute)
        self.assertIn("这一轮没再看到", line)
        self.assertIn("最新", line)
        self.assertEqual(summary.negative_digest_count(line, settings), (1, False))
        self.assertIn("已处理过", negatives.format_digest([], settings.digest,
                                                       minute=settings.display.minute,
                                                       resolved_now=2))


class TestLedgerInRunner(unittest.TestCase):
    """一行连刷三轮：负面被挤出页面也留着；点了已处理收掉；新的再冒出来。"""

    def setUp(self):
        self.settings = Settings()
        self.settings.max_concurrency = 1
        self.settings.soft_deadline_seconds = 0
        self.settings.latest_comments_over = 5
        self.resolved = {}
        self.ledger = negatives.TableLedger("tbl1", {}, self.resolved, self.settings)
        self.f = self.settings.fields

    def run_once(self, at, comments):
        snap = analyze.Snapshot("xhs", comment_count=30, comments=comments)
        with mock.patch.object(runner, "_fetch_one", return_value=runner._Fetched(snapshot=snap)):
            outcome = runner.refresh([xhs_row()], "unused-test-key", self.settings, forced=True,
                                     now=at, clock=lambda: at,
                                     negatives=self.ledger).outcomes[0]
        self.journaled = [h["id"] for h in outcome.scan_event["hits"]]
        return outcome.fields

    def test_accumulates_then_resolves_then_raises_only_new_ones(self):
        found, clean = self.settings.negative_status.found, self.settings.negative_status.clean
        first = self.run_once(NOW, [comment("踩雷 别买", "a")])
        self.assertEqual(first[self.f.negative_status], found)
        second_at = NOW + timedelta(hours=8)
        second = self.run_once(second_at, [comment("好用", "ok")])
        self.assertEqual(second[self.f.negative_status], found, "被挤出那一页不等于处理了")
        self.assertIn("这一轮没再看到", second[self.f.negative_digest])
        self.assertIn("还有 1 条之前扫到的负面评论没处理", second[self.f.failure_reason])
        self.resolved["tbl1/rec1"] = {"reasons": [found], "seen": second[self.f.last_updated],
                                      "at": second[self.f.last_updated] + 1000}
        third = self.run_once(second_at + timedelta(hours=8), [comment("踩雷 别买", "a")])
        self.assertEqual(third[self.f.negative_status], clean)
        self.assertIn("之前已处理过", third[self.f.failure_reason])
        self.assertNotIn(f"→ {found}", third[self.f.failure_reason], "诊断信息不能和负面状态打架")
        self.assertEqual(self.journaled, [], "处理过的那条再看到，日报不能把这篇算回待处理")
        fourth = self.run_once(second_at + timedelta(hours=16),
                               [comment("踩雷 别买", "a"), comment("又踩雷", "b")])
        self.assertEqual(fourth[self.f.negative_status], found)
        self.assertEqual(summary.negative_digest_count(fourth[self.f.negative_digest],
                                                       self.settings), (1, False))
        self.assertEqual(self.journaled, ["b"])
        # 运营在面板上点了「撤销」：那次「已处理」标掉的 a 回到待处理
        del self.resolved["tbl1/rec1"]
        self.resolved[negatives.REOPENED_KEY] = {
            "tbl1/rec1": second[self.f.last_updated] + 5000}
        fifth = self.run_once(second_at + timedelta(hours=24), [comment("好用", "ok")])
        self.assertEqual(summary.negative_digest_count(fifth[self.f.negative_digest],
                                                       self.settings), (2, False))

    def test_runner_hands_the_link_alias_to_the_ledger(self):
        short = "https://v.douyin.com/abc123/"
        before = Row("rec1", short, negative_keywords=["踩雷"],
                     publish_time_ms=NOW_MS - 86_400_000)
        self.ledger.rows["rec1"] = {"p": rows.post_key(before), "i": [
            {"k": "id:a", "t": NOW_MS - HOUR_MS, "w": "踩雷", "c": "踩雷了"}]}
        after = Row("rec1", short, negative_keywords=["踩雷"],
                    publish_time_ms=NOW_MS - 86_400_000,
                    resolved_id_cell="7448118824848588801 ← " + short)
        snap = analyze.Snapshot("douyin", comment_count=3, comments=[comment("好用", "ok")])
        with mock.patch.object(runner, "_fetch_one", return_value=runner._Fetched(snapshot=snap)):
            fields = runner.refresh([after], "unused-test-key", self.settings, forced=True,
                                    now=NOW, clock=lambda: NOW,
                                    negatives=self.ledger).outcomes[0].fields
        self.assertEqual(fields[self.f.negative_status], self.settings.negative_status.found)

    def test_without_a_ledger_the_old_behaviour_is_unchanged(self):
        self.ledger = None
        self.run_once(NOW, [comment("踩雷", "a")])
        fields = self.run_once(NOW + timedelta(hours=8), [comment("好用", "ok")])
        self.assertEqual(fields[self.f.negative_status], self.settings.negative_status.clean)


class TestLedgerStore(unittest.TestCase):
    def test_load_and_save_go_through_panel_settings(self):
        settings = Settings()
        store = mock.Mock()
        store.get_json.side_effect = lambda key, default: (
            {"tbl1/rec1": {}} if key == "todo.resolved" else {"v": 1, "rows": {}})
        ledger = negatives.Ledger(store, settings, log=lambda _: None)
        table = ledger.for_table("tbl1", settings)
        table.apply("rec1", "xhs:p", [hit("踩雷", "a")], NOW_MS)
        self.assertTrue(ledger.save(NOW_MS))
        key, change, _default = store.update_json.call_args.args
        self.assertEqual(key, "negatives.tbl1")
        self.assertIn("rec1", change(None)["rows"])
        store.get_json.side_effect = RuntimeError("feishu down")
        broken = negatives.Ledger(store, settings, log=lambda _: None)
        self.assertIsNone(broken.for_table("tbl2", settings))

    def test_cli_hands_a_ledger_only_to_tables_that_scan_latest(self):
        settings = Settings()
        on = Settings()
        on.latest_comments_over = 5
        ledger = mock.Mock()
        seen = {}

        def refresh(mode, record_ids, per_table, *args, **kwargs):
            seen[args[1].table_id] = kwargs.get("negatives")
            return 0, set(), 0, 0.0, None
        tables = [("开了", SimpleNamespace(table_id="tblOn")),
                  ("没开", SimpleNamespace(table_id="tblOff"))]
        with mock.patch.object(cli, "_tables", return_value=tables), \
                mock.patch.object(cli, "settings_for_table",
                                  side_effect=lambda s, t: on if t.table_id == "tblOn" else s), \
                mock.patch.object(cli, "_daily_journal", return_value=None), \
                mock.patch.object(cli, "_negative_ledger", return_value=ledger), \
                mock.patch.object(cli, "_install_stop_handlers"), \
                mock.patch.object(cli, "_event_sink", return_value=(None, "")), \
                mock.patch.object(cli, "_refresh_table", side_effect=refresh), \
                redirect_stdout(io.StringIO()):
            cli._run_locked("sweep", None, None, settings, {"tikhub": "k"})
        ledger.for_table.assert_called_once_with("tblOn", on)
        self.assertIs(seen["tblOn"], ledger.for_table.return_value)
        self.assertIsNone(seen["tblOff"])
        ledger.save.assert_called_once()


class TestForecast(unittest.TestCase):
    def rows(self, settings, *, days_old=10, count=30):
        published = int((NOW - timedelta(days=days_old)).timestamp() * 1000)
        return [runner.row_from_record({"record_id": "rec1", "fields": {
            settings.fields.link: LINK, settings.fields.publish_time: published,
            settings.fields.last_updated: NOW_MS - HOUR_MS,
            settings.fields.comment_count: count, settings.fields.monitoring: True}}, settings)]

    def test_faster_late_tier_and_latest_page_both_show_up_in_the_estimate(self):
        old = Settings()
        new = registry.apply_overrides(old, entry(**{
            registry.COL_INTERVAL_LATE: 48, registry.COL_LATEST_OVER: 5}))
        keys = {"tikhub": "k"}
        before = rows.forecast(self.rows(old), old, NOW, keys=keys)
        after = rows.forecast(self.rows(new), new, NOW, keys=keys)
        # 发布 10 天、满 31 天归档，1 小时前刚查过：72 小时一次是第 3、6、…、21 天
        # 共 7 次；48 小时一次是第 2、4、…、20 天共 10 次（第 22 天已过归档线）。
        self.assertEqual(before.refreshes, 7)
        self.assertEqual(after.refreshes, 10)
        price = providers._tikhub_yuan("xhs", "comments")
        self.assertAlmostEqual(before.yuan, 7 * price)
        self.assertAlmostEqual(after.latest_yuan, 10 * price)
        self.assertAlmostEqual(after.yuan, 20 * price)
        self.assertEqual(after.latest_rows, 1)
        text = summary.describe_forecast(before, after)
        self.assertIn("多扫「最新」那一页", text)
        self.assertIn("之后新发的帖子另算", text)

    def test_few_comments_do_not_buy_the_latest_page_and_archived_rows_cost_nothing(self):
        on = Settings()
        on.latest_comments_over = 5
        few = rows.forecast(self.rows(on, count=3), on, NOW, keys={"tikhub": "k"})
        self.assertEqual(few.latest_yuan, 0)
        gone = rows.forecast(self.rows(on, days_old=40), on, NOW, keys={"tikhub": "k"})
        self.assertEqual((gone.refreshes, gone.yuan), (0, 0))

    def test_an_archived_duplicate_does_not_hide_the_active_registration(self):
        on = Settings()
        archived = self.rows(on, days_old=40)
        active = self.rows(on, days_old=1)
        active[0].record_id = "rec2"
        forward = rows.forecast(archived + active, on, NOW, keys={"tikhub": "k"})
        backward = rows.forecast(active + archived, on, NOW, keys={"tikhub": "k"})
        self.assertGreater(forward.refreshes, 0)
        self.assertEqual(forward.refreshes, backward.refreshes)

    def test_an_invalid_post_backs_off_further_after_each_confirmation(self):
        on = Settings()
        f = on.fields
        row = runner.row_from_record({"record_id": "rec1", "fields": {
            f.link: LINK, f.publish_time: NOW_MS - 86_400_000, f.last_updated: NOW_MS,
            f.refresh_status: runner.STATUS_GONE, f.consecutive_failures: 2,
            f.monitoring: True}}, on)
        # 72 → 144 → 288 小时：第 3、9、21 天，下一次是第 45 天
        self.assertEqual(rows.forecast([row], on, NOW, keys={"tikhub": "k"}).refreshes, 3)

    def test_an_invalid_post_is_not_charged_past_the_archive_line(self):
        on = Settings()
        f = on.fields
        published = int((NOW - timedelta(days=30)).timestamp() * 1000)
        row = runner.row_from_record({"record_id": "rec1", "fields": {
            f.link: LINK, f.publish_time: published, f.last_updated: NOW_MS,
            f.refresh_status: runner.STATUS_GONE, f.consecutive_failures: 2,
            f.monitoring: True}}, on)
        self.assertEqual(rows.forecast([row], on, NOW, keys={"tikhub": "k"}).refreshes, 0,
                         "下一次是 72 小时后、发布 33 天，已经归档了")

    def test_kept_old_post_keeps_stepping_at_the_last_tier(self):
        """「老帖继续查」名单上的老帖（需求方 2026-12-07 提的）：过了归档线照最后一档往后推。"""
        on = Settings()
        price = providers._tikhub_yuan("xhs", "comments")
        kept = self.rows(on, days_old=40)
        kept[0].keep_watching = True
        plain = rows.forecast(kept, on, NOW, keys={"tikhub": "k"})
        # 1 小时前刚查过：第 71、143、…、719 小时，共 10 次。
        self.assertEqual(plain.refreshes, 10)
        self.assertAlmostEqual(plain.yuan, 10 * price)
        latest = Settings()
        latest.latest_comments_over = 5
        busy = self.rows(latest, days_old=40, count=30)
        busy[0].keep_watching = True
        self.assertAlmostEqual(rows.forecast(busy, latest, NOW, keys={"tikhub": "k"}).yuan,
                               20 * price)
        untouched = self.rows(on, days_old=40)
        self.assertEqual((rows.forecast(untouched, on, NOW, keys={"tikhub": "k"}).refreshes,
                          rows.forecast(untouched, on, NOW, keys={"tikhub": "k"}).yuan), (0, 0))

    def test_kept_dead_post_still_backs_off(self):
        on = Settings()
        f = on.fields
        published = int((NOW - timedelta(days=40)).timestamp() * 1000)
        row = runner.row_from_record({"record_id": "rec1", "fields": {
            f.link: LINK, f.publish_time: published, f.last_updated: NOW_MS - HOUR_MS,
            f.refresh_status: runner.STATUS_GONE, f.consecutive_failures: 2,
            f.monitoring: True}}, on)
        row.keep_watching = True
        # 72 → 144 → 288 小时：第 71、215、503 小时，下一次在 30 天以外。
        self.assertEqual(rows.forecast([row], on, NOW, keys={"tikhub": "k"}).refreshes, 3)

    def test_next_round_estimate_skips_the_latest_page_for_small_posts(self):
        on = Settings()
        on.latest_comments_over = 5
        small, big = self.rows(on, count=3), self.rows(on, count=30)
        price = providers._tikhub_yuan("xhs", "comments")
        self.assertAlmostEqual(rows.estimate_yuan(small, on, NOW, keys={"tikhub": "k"}), price)
        self.assertAlmostEqual(rows.estimate_yuan(big, on, NOW, keys={"tikhub": "k"}), 2 * price)
        self.assertAlmostEqual(rows.estimate_yuan(small, on, NOW, keys={"tikhub": "k"},
                                                  worst_case=True), 2 * price,
                               "预算预留按悲观口径，最新那一页也留出钱")


KEPT_NOTE = "a" * 24
KEPT_KEY = "xhs:" + KEPT_NOTE


def kept_record(settings, now, *, days_old=40):
    """一行发布 40 天、1 小时前刚查过的小红书帖子（编的）。"""
    f = settings.fields
    return {"record_id": "recA", "fields": {
        f.link: "https://www.xiaohongshu.com/explore/" + KEPT_NOTE,
        f.publish_time: int((now - timedelta(days=days_old)).timestamp() * 1000),
        f.last_updated: int((now - timedelta(hours=1)).timestamp() * 1000),
        f.comment_count: 3, f.monitoring: True}}


def kept_book():
    return keep.parse(json.dumps({KEPT_KEY: {"at": 1, "aka": []}}))


class TestPreviewWithKeepList(unittest.TestCase):
    """「先算给我看」把「老帖继续查」名单上的老帖算进去（需求方 2026-12-07 提的）：
    cron 真会照最后一档查它们，估花费不能当它们不存在。全是编的数据。"""

    def change(self, **values):
        old = Settings()
        new = registry.apply_overrides(
            old, registry.Entry(record_id="recP", label="项目A", thresholds=values))
        return old, new

    def test_a_faster_last_tier_costs_more_for_a_kept_post(self):
        old, new = self.change(**{registry.COL_INTERVAL_LATE: 24})
        records = [kept_record(old, NOW)]
        keys = {"tikhub": "k"}
        plain = summary.preview_cost(records, old, new, keys=keys, now=NOW)
        self.assertEqual([f.yuan for f in plain], [0, 0], "不按名单算：老帖一分不花")
        before, after = summary.preview_cost(records, old, new, keys=keys, now=NOW,
                                             kept=kept_book())
        price = providers._tikhub_yuan("xhs", "comments")
        # 1 小时前刚查过：72 小时一次是 10 次，24 小时一次是 30 次。
        self.assertEqual((before.refreshes, after.refreshes), (10, 30))
        self.assertAlmostEqual(before.yuan, 10 * price)
        self.assertAlmostEqual(after.yuan, 30 * price)
        self.assertIn("改之后", summary.describe_forecast(before, after))

    def test_a_later_archive_line_changes_nothing_for_a_kept_post(self):
        old, new = self.change(**{registry.COL_ARCHIVE_DAYS: 60})
        records = [kept_record(old, NOW)]
        plain = summary.preview_cost(records, old, new, keys={"tikhub": "k"}, now=NOW)
        self.assertGreater(plain[1].yuan, plain[0].yuan, "不按名单算会多报")
        before, after = summary.preview_cost(records, old, new, keys={"tikhub": "k"}, now=NOW,
                                             kept=kept_book())
        self.assertEqual(before.refreshes, after.refreshes)
        self.assertAlmostEqual(before.yuan, after.yuan)

    def projects(self):
        p = panel.Projects(panel.PanelConfig(password="p", secret="s", registry_target="x",
                                             app_id="a", app_secret="s"),
                           Settings(), log=lambda _: None)
        p.list = lambda: [registry.Entry(record_id="recP", label="项目A", app_token="app",
                                         table_id="tblA", thresholds={})]
        return p

    def preview(self, store):
        p = self.projects()
        settings = Settings()
        f = settings.fields
        table = mock.Mock()
        table.fields_meta.return_value = {c: {} for c in (*f.must_read(), f.resolved_id)}
        table.search.return_value = [kept_record(settings, datetime.now(timezone.utc))]
        with mock.patch.object(p, "_bitable", return_value=table), \
                mock.patch.object(p, "_store", return_value=store):
            return p.preview_thresholds("recP", {registry.COL_INTERVAL_LATE: 24})["cost"]

    def test_the_panel_preview_reads_the_list(self):
        store = mock.Mock()
        store.read_one.return_value = json.dumps({KEPT_KEY: {"at": 1, "aka": []}})
        cost = self.preview(store)
        store.read_one.assert_called_once_with(keep.KEY)
        self.assertGreater(cost["before"]["yuan"], 0)
        self.assertGreater(cost["after"]["yuan"], cost["before"]["yuan"])

    def test_an_unreadable_list_is_left_out_not_an_error(self):
        store = mock.Mock()
        store.read_one.side_effect = RuntimeError("飞书挂了")
        cost = self.preview(store)
        self.assertEqual((cost["before"]["yuan"], cost["after"]["yuan"]), (0, 0))


class TestPanelSave(unittest.TestCase):
    def projects(self, entry_values):
        p = panel.Projects(panel.PanelConfig(password="p", secret="s", registry_target="x",
                                             app_id="a", app_secret="s"),
                           Settings(), log=lambda _: None)
        e = registry.Entry(record_id="recP", label="TUGE", app_token="app", table_id="tblT",
                           thresholds=entry_values)
        p.list = lambda: [e]
        p._registry = mock.Mock()
        p._registry.return_value.fields_meta.return_value = {
            c: {} for c in registry.THRESHOLD_COLUMNS}
        return p

    def test_changing_frequency_also_fixes_that_tables_next_check_formula(self):
        p = self.projects({registry.COL_INTERVAL_LATE: 48})
        table = mock.Mock()
        table.fields_meta.return_value = {"下次检查时间": {"type": 20, "formula": "old"}}
        plan = provision.FormulaPlan("update", "NEW", column="下次检查时间")
        with mock.patch.object(p, "_bitable", return_value=table), \
                mock.patch.object(panel.provision, "next_check_plan", return_value=plan) as planner:
            result = p.set_thresholds("recP", {registry.COL_INTERVAL_LATE: 48})
        used = planner.call_args.args[0]
        self.assertEqual(used.refresh.tiers[-1], (30, 48), "公式按这张表自己的频率写")
        table.set_formula.assert_called_once()
        self.assertIn("已按新频率换好", result["formula"])

    def _business(self, column, settings):
        """一张业务表：引用的列都在，那一列「下次…时间」是按 settings 写的公式列。"""
        f = settings.fields
        meta = {c: {"type": 1} for c in (f.publish_time, f.last_updated,
                                          f.refresh_status, f.consecutive_failures)}
        meta[column] = {"type": 20, "formula": provision.next_check_formula(settings),
                        "result_type": 5}
        table = mock.Mock()
        table.fields_meta.return_value = meta
        return table

    def test_the_older_column_name_gets_its_formula_swapped_too(self):
        """TUGE那张表的这一列叫「下次巡查时间」。以前只认「下次检查时间」，
        判成「表里没有这一列」就跳过——频率改了，表里一直按 72 小时报。"""
        p = self.projects({})
        table = self._business("下次巡查时间", Settings())
        with mock.patch.object(p, "_bitable", return_value=table):
            result = p.set_thresholds("recP", {registry.COL_INTERVAL_LATE: 24})
        table.set_formula.assert_called_once()
        column, expression = table.set_formula.call_args.args
        self.assertEqual(column, "下次巡查时间")
        self.assertIn('"D") <= 7, 24, 24)', expression, "8 天起那一档换成了 24 小时")
        self.assertIn("「下次巡查时间」的公式已按新频率换好", result["formula"])
        self.assertIn("8 天起每 24 小时", result["formula"], "回执里说清楚现在按什么跑")
        self.assertEqual(result["refresh"],
                         "0–2 天每 8 小时 · 3–7 天每 24 小时 · 8 天起每 24 小时 · 满 30 天不再自动查")

    def test_the_formula_follows_what_was_just_written_not_a_stale_read_back(self):
        """刚写完立刻读回来，读到的可能还是旧值。公式要按这次写进去的值算，
        不然会得出一句「公式本来就对」，表里一个字都没变。"""
        p = self.projects({registry.COL_INTERVAL_LATE: 72})      # 读回来的还是旧的 72
        table = self._business("下次检查时间", Settings())
        with mock.patch.object(p, "_bitable", return_value=table):
            result = p.set_thresholds("recP", {registry.COL_INTERVAL_LATE: 12})
        table.set_formula.assert_called_once()
        self.assertIn('"D") <= 7, 24, 12)', table.set_formula.call_args.args[1])
        self.assertIn("8 天起每 12 小时", result["refresh"])

    def test_clearing_a_value_goes_back_to_the_global_default(self):
        tuned = Settings()
        tuned.refresh.tiers = [(2, 8), (7, 24), (30, 48)]
        p = self.projects({registry.COL_INTERVAL_LATE: 48})
        table = self._business("下次检查时间", tuned)
        with mock.patch.object(p, "_bitable", return_value=table):
            result = p.set_thresholds("recP", {registry.COL_INTERVAL_LATE: None})
        self.assertIn('"D") <= 7, 24, 72)', table.set_formula.call_args.args[1])
        self.assertIn("8 天起每 72 小时", result["refresh"])

    def test_threshold_only_changes_leave_the_formula_alone(self):
        p = self.projects({})
        with mock.patch.object(p, "_bitable") as bitable:
            result = p.set_thresholds("recP", {registry.COL_TIER_HOT: 60})
        bitable.assert_not_called()
        self.assertEqual(result["formula"], "")

    def test_saving_excludes_writes_the_registry_and_reports_the_words(self):
        p = self.projects({})
        result = p.set_blue_word_excludes("recP", "竞品K，rivalb")
        self.assertEqual(result["words"], ["竞品K", "rivalb"])
        update = p._registry.return_value.batch_update.call_args.args[0]
        self.assertEqual(update, [{"record_id": "recP",
                                   "fields": {registry.COL_BLUE_WORD_EXCLUDES: "竞品K、rivalb"}}])

    def test_short_excludes_are_refused_before_anything_is_written(self):
        p = self.projects({})
        with self.assertRaises(ValueError):
            p.set_blue_word_excludes("recP", "竞品K、S")
        p._registry.return_value.batch_update.assert_not_called()

    def test_the_parameter_form_shows_and_saves_the_excludes(self):
        from xhsearch import panel_view
        data = panel._entry_json(registry.Entry(record_id="r", label="x",
                                                blue_word_excludes=["竞品K", "rivalb"]), Settings())
        self.assertEqual(data["blue_word_excludes"], ["竞品K", "rivalb"])
        self.assertIn("function excludesForm(e)", panel_view._SCRIPT)
        self.assertIn('post("excludes", {record_id: exclBox.dataset.rec, text: field.value})',
                      panel_view._SCRIPT)

    def test_entry_json_carries_the_grouped_form(self):
        data = panel._entry_json(registry.Entry(record_id="r", label="x"), Settings())
        self.assertEqual({p["group"] for p in data["params"]}, {"刷新频率", "评论扫描", "热度判定"})


if __name__ == "__main__":
    unittest.main()
