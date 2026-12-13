"""数据通道整片报错时，监控面板要让监控员不误判（2026-12-12 运营要的）。

那天北京时间 20:58 起 TikHub 的小红书评论接口对每篇帖都回 HTTP 400「请求失败，请重试……
本次请求不会被扣费」，每一行都是「刷新失败」，退出码照样 0（不发崩溃邮件、「巡查卡住了」不出来）。
面板上原来那条「连着几轮全部刷新失败」只会说「多是连不上数据通道」，而且日志只读得到最近
一小时，起始时刻说不准。运营要的是：情况实时更新、摆在监控面板上、不让监控员误判。钉的几件事：

* runner 记下是哪一家、哪个调用回的错，表级事件按平台分组带上原话（failed_detail）；
* 面板按平台各算各的：小红书全挂、抖音照常时，抖音刷成的行不把小红书那条冲掉；
* 提示说清哪家哪个接口、自几点起、表里的数是旧的（「最近检查时间」照样往前走）、不用处理；
* 往前从只有表级汇总的那份日志接上，「自几点起」才准；上线前的老日志接到同一条上，不拆成两条；
* /api/overview 每 15 秒带一份新的回来，页面原地换；待办里这段时间的「刷新失败」标成「通道故障」。
"""

import unittest

from xhsearch import channels, panel, panel_view, railway, runner, standby

from tests.test_failover import FailoverTest, tikhub_err, xhs_row

SAID_400 = ("请求失败，请重试。请查看下方文档核对参数，使用默认演示参数测试，"
            "并将响应 JSON 提交给支持团队。本次请求不会被扣费。")
TIKHUB_ONLY = {"tikhub": "t-key"}
# 2026-12-12 20:58 北京时间
OUTAGE_START = 1797080178.0


def _detail(rows, platform="xhs", channel="tikhub", call="xhs/comments", code="400", kind="transport",
            said=SAID_400):
    return {"platform": platform, "channel": channel, "call": call, "kind": kind, "code": code,
            "rows": rows, "said": said}


def _table(failed=0, answered=None, detail=None, others=0):
    counts = {}
    if failed:
        counts["刷新失败"] = failed
    if others:
        counts["正常"] = others
    return railway.TableRun(label="t", rows=failed + others, counts=counts,
                            failed_kinds={"transport": failed} if failed else {},
                            failed_detail=list(detail or []),
                            answered_rows=None if answered is None else sum(answered.values()),
                            answered_by_platform=answered)


def _run(started, *tables, run_id=None):
    return railway.Run(run_id=run_id or str(started), started_at=started, ended_at=started + 60,
                       exit_code=0, tables=list(tables))


def _xhs_down(started, rows=2):
    return _run(started, _table(failed=rows, answered={}, detail=[_detail(rows)]))


def _view(enabled=False):
    return standby.View(state=standby.State(enabled=enabled), platforms=("xhs",))


class TestRunnerSaysWhichEndpoint(FailoverTest):
    def test_a_comments_400_is_tagged_with_vendor_call_and_words(self):
        report = self.run_with(on_get=lambda i: tikhub_err(400, SAID_400),
                               on_post=lambda i: self.fail("备用通道关着"), keys=TIKHUB_ONLY)
        outcome = report.outcomes[0]
        self.assertEqual(outcome.status, runner.STATUS_FAILED)
        self.assertEqual((outcome.failure_channel, outcome.failure_call, outcome.failure_kind),
                         ("tikhub", "xhs/comments", "transport"))
        self.assertTrue(outcome.failure_err_code)
        self.assertIn("不会被扣费", outcome.failure_said)
        self.assertEqual(outcome.failure_code, "", "熔断看的那一格不掺进来")
        detail = runner.failed_detail(report)
        self.assertEqual(len(detail), 1)
        self.assertEqual({k: detail[0][k] for k in ("platform", "channel", "call", "rows")},
                         {"platform": "xhs", "channel": "tikhub", "call": "xhs/comments", "rows": 1})
        # 表级事件带上，面板读得回来
        events = []
        runner.emit_run_events(report, events.append, table="t", mode="sweep")
        table = [e for e in events if e["event"] == runner.EVENT_TABLE][0]
        self.assertEqual(table["failed_detail"], detail)
        parsed = railway.build_runs([railway.LogLine(event={**table, "run_id": "r1", "ts": 1.0})])[0]
        self.assertEqual(parsed.tables[0].failed_detail[0]["channel"], "tikhub")
        self.assertIn("不会被扣费", parsed.tables[0].failed_detail[0]["said"])

    def test_answered_rows_have_no_detail(self):
        report = self.run_with(on_get=lambda i: tikhub_err(400, SAID_400),
                               on_post=lambda i: self.fail("备用通道关着"), keys=TIKHUB_ONLY)
        ok = runner.Outcome("r9", runner.STATUS_OK, {}, "", 0)
        ok.platform = "douyin"
        report.outcomes.append(ok)
        self.assertEqual(sum(g["rows"] for g in runner.failed_detail(report)), 1)


class TestLogParsing(unittest.TestCase):
    def test_junk_in_the_log_is_dropped(self):
        line = railway.LogLine(event={"event": "table", "run_id": "r", "ts": 1.0, "rows": 1,
                                      "failed_detail": [_detail(1), "坏的", {"rows": 0}, None]})
        table = railway.build_runs([line])[0].tables[0]
        self.assertEqual(len(table.failed_detail), 1)
        old = railway.LogLine(event={"event": "table", "run_id": "r", "ts": 1.0, "rows": 1})
        self.assertEqual(railway.build_runs([old])[0].tables[0].failed_detail, [])

    def test_table_only_runs_start_when_their_first_row_was_checked(self):
        """往前翻的那份日志只有表级汇总、没有 run_start：开跑时刻取第一行的检查时刻，
        不取汇总发出的时刻（那是处理完才发的，起点会说晚、那一轮早些检查的行对不上）。"""
        def table(ts, first):
            return railway.LogLine(event={"event": "table", "run_id": "r", "ts": ts, "rows": 2,
                                          "checked_from": first})
        runs = railway.build_runs([table(350.0, "1970-01-01T00:03:20+00:00"),
                                   table(420.0, "1970-01-01T00:06:00+00:00")])
        self.assertEqual(runs[0].started_at, 200.0)
        self.assertEqual(railway.build_runs([table(350.0, None)])[0].started_at, 350.0)

    def test_run_start_still_wins(self):
        lines = [railway.LogLine(event={"event": "run_start", "run_id": "r", "ts": 190.0}),
                 railway.LogLine(event={"event": "table", "run_id": "r", "ts": 350.0, "rows": 2,
                                        "checked_from": "1970-01-01T00:03:20+00:00"})]
        self.assertEqual(railway.build_runs(lines)[0].started_at, 190.0)


class TestStreakPerPlatform(unittest.TestCase):
    def test_tonight_names_the_endpoint(self):
        runs = [_xhs_down(OUTAGE_START + 600 * i) for i in range(5, 0, -1)]
        runs.append(_run(OUTAGE_START - 600, _table(others=4, answered={"xhs": 4})))
        streak = channels.failing_streak(runs)
        self.assertEqual((streak.platform, streak.runs, streak.rows), ("xhs", 5, 10))
        self.assertEqual(streak.since, OUTAGE_START + 600)
        self.assertEqual(streak.who, "TikHub 的小红书评论接口")
        self.assertEqual(streak.top["code"], "400")
        self.assertTrue(streak.free)
        self.assertFalse(streak.open_ended, "看到了刷成的那一轮")

    def test_douyin_rows_do_not_wash_out_a_dead_xhs(self):
        mixed = [_run(300.0 + 100 * i, _table(failed=2, others=3, answered={"douyin": 3},
                                               detail=[_detail(2)]))
                 for i in range(3)]
        streaks = channels.failing_streaks(list(reversed(mixed)))
        self.assertEqual([s.platform for s in streaks], ["xhs"])

    def test_one_xhs_answer_ends_it(self):
        runs = [_xhs_down(500.0), _run(400.0, _table(failed=1, others=1, answered={"xhs": 1},
                                                     detail=[_detail(1)])),
                _xhs_down(300.0), _xhs_down(200.0)]
        self.assertEqual(channels.failing_streaks(runs), [])

    def test_never_saw_it_work_is_open_ended(self):
        streak = channels.failing_streak([_xhs_down(300.0), _xhs_down(200.0)])
        self.assertTrue(streak.open_ended)

    def test_logs_from_before_the_deploy_join_the_same_streak(self):
        """上线前那几轮没有 failed_detail（只有 answered_by_platform）：接到小红书那一条上。"""
        old = _run(100.0, _table(failed=3, answered={}))
        runs = [_xhs_down(300.0), _xhs_down(200.0), old,
                _run(50.0, _table(others=2, answered={"xhs": 2}))]
        streaks = channels.failing_streaks(runs)
        self.assertEqual(len(streaks), 1)
        self.assertEqual((streaks[0].platform, streaks[0].since, streaks[0].rows), ("xhs", 100.0, 7))

    def test_old_logs_behind_a_recovery_raise_nothing(self):
        """最新一轮小红书刷成了；再往前两轮是没有按平台数的老日志、全失败：不能拼出一条故障。"""
        runs = [_run(300.0, _table(others=2, answered={"xhs": 2})),
                _run(200.0, _table(failed=2)), _run(100.0, _table(failed=2))]
        self.assertEqual(channels.failing_streaks(runs), [])

    def test_a_douyin_answer_before_the_deploy_does_not_cut_the_xhs_streak(self):
        """上线前那几轮里抖音刷成、小红书全挂：没刷成的那几行照样接到小红书上，起始时刻不缩到上线那一刻。"""
        runs = [_xhs_down(500.0), _xhs_down(400.0),
                _run(300.0, _table(failed=2, others=3, answered={"douyin": 3})),
                _run(200.0, _table(failed=2, answered={})),
                _run(100.0, _table(others=2, answered={"xhs": 2}))]
        streaks = channels.failing_streaks(runs)
        self.assertEqual([(s.platform, s.since, s.rows) for s in streaks], [("xhs", 200.0, 8)])
        self.assertFalse(streaks[0].open_ended)

    def test_failures_that_never_left_are_not_blamed_on_a_vendor(self):
        bad_link = _detail(2, channel="", call="", code="bad_link", kind="unknown", said="链接认不出")
        runs = [_run(300.0, _table(failed=2, answered={}, detail=[bad_link])),
                _run(200.0, _table(failed=2, answered={}, detail=[bad_link]))]
        streak = channels.failing_streak(runs)
        self.assertEqual(streak.who, "")
        self.assertIsNone(streak.top)
        self.assertFalse(streak.channel_fault, "链接认不出的行要人去改，不能当成通道故障")

    def test_which_streaks_are_the_channel(self):
        runs = [_xhs_down(300.0), _xhs_down(200.0)]
        self.assertTrue(channels.failing_streak(runs).channel_fault)
        old = [_run(300.0, _table(failed=2)), _run(200.0, _table(failed=2))]
        self.assertTrue(channels.failing_streak(old).channel_fault, "老日志：全是连不上")
        unknown = channels.FailingStreak(runs=2, rows=4, since=200.0, kinds={"unknown": 4})
        self.assertFalse(unknown.channel_fault, "老日志说不清是不是链接的事：不改标")

    def test_a_vendor_saying_the_link_is_wrong_is_not_an_outage(self):
        """SocialDataX 回 1001（ID/链接不符合接口要求）：发出去了，但要改的是链接，不点名、不改标。"""
        wrong = _detail(2, channel="socialdatax", call="xhs/comments", code="1001", kind="unknown",
                        said="invalid_argument")
        runs = [_run(300.0, _table(failed=2, answered={}, detail=[wrong])),
                _run(200.0, _table(failed=2, answered={}, detail=[wrong]))]
        streak = channels.failing_streak(runs)
        self.assertFalse(streak.channel_fault)
        self.assertEqual(streak.who, "")
        self.assertIn("链接本身的问题", streak.likely)

    def test_a_mix_of_errors_names_nobody(self):
        runs = [_run(300.0, _table(failed=2, answered={}, detail=[
                    _detail(1), _detail(1, call="xhs/detail", code="500")])),
                _run(200.0, _table(failed=2, answered={}, detail=[
                    _detail(1), _detail(1, call="xhs/detail", code="500")]))]
        self.assertEqual(channels.failing_streak(runs).who, "")


class TestBanner(unittest.TestCase):
    def streak(self, **kw):
        runs = [_xhs_down(OUTAGE_START + 600 * i) for i in range(3, 0, -1)]
        runs.append(_run(OUTAGE_START - 600, _table(others=1, answered={"xhs": 1})))
        streak = channels.failing_streak(runs)
        return streak if not kw else channels.FailingStreak(**{**streak.__dict__, **kw})

    def test_it_tells_monitors_what_it_means(self):
        html = panel_view._streak_note([self.streak()], _view())
        self.assertIn("小红书现在刷不了：TikHub 的小红书评论接口自", html)
        self.assertIn("每次都回错（HTTP 400）", html)
        self.assertIn("最近 3 轮、6 行", html)
        self.assertIn("不是帖子或链接的问题", html)
        self.assertIn("表里的数是旧的", html)
        self.assertIn("「最近检查时间」照样往前走", html)
        self.assertIn("恢复以后", html)
        self.assertIn("对方写明这些失败不扣费", html)
        self.assertIn("这条提示自己消失", html)
        self.assertIn("对方原话：请求失败，请重试", html)
        # owner 12-12 定了不开备用通道：带子里不再有开关按钮，只说一句找 owner（2026-12-13 第二轮）。
        self.assertNotIn("data-standby", html)
        self.assertIn(panel_view.STANDBY_ASK, html)
        self.assertNotIn("先打开它", html)

    def test_it_does_not_promise_a_backfill_that_will_not_happen(self):
        """刷新失败照样推进「最近检查时间」、清掉「排队刷新」，之后按分层间隔才再刷（rows.Row.is_due）：
        不能说「恢复后下一轮自动补刷」，要说清等下次到期、急着看就等恢复后勾排队刷新。"""
        html = panel_view._streak_note([self.streak()], _view())
        self.assertNotIn("下一轮自动补刷", html)
        self.assertIn("下次检查时间", html)
        self.assertIn("等这条提示消失后再勾「排队刷新」", html)
        self.assertIn("现在勾也是白刷一次", html)

    def test_open_ended_says_at_least(self):
        html = panel_view._streak_note([self.streak(open_ended=True)], _view())
        self.assertIn("至少从", html)
        self.assertIn("真正开始的时刻可能更早", html)

    def test_two_platforms_ask_for_the_owner_once(self):
        douyin = self.streak(platform="douyin", groups=(dict(_detail(4, platform="douyin",
                                                                     call="douyin/comments")),))
        html = panel_view._streak_note([self.streak(), douyin], _view())
        self.assertEqual(html.count(panel_view.STANDBY_ASK), 1)
        self.assertNotIn("data-standby", html)
        self.assertIn("抖音现在刷不了：TikHub 的抖音评论接口", html)

    def test_alerts_html_is_the_three_notes(self):
        self.assertEqual(panel_view.alerts_html(), "")
        html = panel_view.alerts_html(streaks=[self.streak()], standby=_view())
        self.assertIn("小红书现在刷不了", html)

    def test_the_page_wraps_them_for_live_swaps(self):
        from tests.test_design import render  # 设计测试那份 fixture（带着一条「全部刷新失败」）
        self.assertIn("<div id=liveAlerts>", render())


class TestLiveAlerts(unittest.TestCase):
    def handler(self, runs):
        from unittest import mock
        h = object.__new__(panel.PanelHandler)
        h.server = mock.Mock(deps=panel._Deps(config=None, cache=None, standby=None))
        h._runs = lambda: (list(runs), "")
        return h

    def test_overview_carries_the_alerts_and_the_platforms(self):
        runs = [_xhs_down(OUTAGE_START + 600 * i) for i in range(3, 0, -1)]
        runs.append(_run(OUTAGE_START - 600, _table(others=1, answered={"xhs": 1})))
        h = self.handler(runs)
        html, live = h._alerts()
        self.assertIn("小红书现在刷不了", html)
        self.assertEqual(live, [{"platform": "xhs", "since_ms": int((OUTAGE_START + 600) * 1000),
                                 "who": "TikHub 的小红书评论接口"}])

    def test_nothing_wrong_nothing_said(self):
        h = self.handler([_run(100.0, _table(others=3, answered={"xhs": 3}))])
        self.assertEqual(h._alerts(), ("", []))

    def test_bad_links_keep_their_red(self):
        """连着几轮全挂、但挂在链接认不出上：带子照旧说，待办里那几行不改标成「通道故障」。"""
        bad_link = _detail(2, channel="", call="", code="bad_link", kind="unknown", said="链接认不出")
        h = self.handler([_run(300.0, _table(failed=2, answered={}, detail=[bad_link])),
                          _run(200.0, _table(failed=2, answered={}, detail=[bad_link]))])
        html, live = h._alerts()
        self.assertIn("全部「刷新失败」", html)
        self.assertIn("链接本身的问题", html)
        self.assertNotIn("对方改了接口", html)
        self.assertEqual(live, [])


class TestDeepHistory(unittest.TestCase):
    def test_deep_runs_push_the_start_back(self):
        recent = [_xhs_down(500.0), _xhs_down(400.0)]
        deep = [_xhs_down(400.0), _xhs_down(300.0), _xhs_down(200.0),
                _run(100.0, _table(others=1, answered={"xhs": 1}))]
        merged = panel._merge_runs(recent, deep)
        self.assertEqual([r.started_at for r in merged], [500.0, 400.0, 300.0, 200.0, 100.0])
        streak = channels.failing_streak(merged)
        self.assertEqual((streak.since, streak.runs), (200.0, 4))
        self.assertFalse(streak.open_ended)

    def test_recent_wins_but_a_cut_run_borrows_the_tables(self):
        cut = _run(400.0, _table(failed=1, answered={}, detail=[_detail(1)]))
        whole = _run(400.0, _table(failed=1, answered={}, detail=[_detail(1)]),
                     _table(failed=2, answered={}, detail=[_detail(2)]))
        merged = panel._merge_runs([cut], [whole])
        self.assertEqual(len(merged), 1)
        self.assertEqual(len(merged[0].tables), 2)
        self.assertEqual(merged[0].ended_at, cut.ended_at)

    def test_a_stale_deep_copy_does_not_drop_a_recovery(self):
        """表级那份是这一轮早些时候的样子（A、B 两张全失败），原始日志那份截掉了开头、只有后面刷成的 C：
        合起来三张都在，C 刷成了，就不能凭空拼出一条故障。"""
        import dataclasses
        a = dataclasses.replace(_table(failed=2, answered={}, detail=[_detail(2)]), label="A")
        b = dataclasses.replace(_table(failed=2, answered={}, detail=[_detail(2)]), label="B")
        c = dataclasses.replace(_table(others=2, answered={"xhs": 2}), label="C")
        recent = [_run(400.0, c)]
        deep = [_run(400.0, a, b), _xhs_down(300.0), _xhs_down(200.0)]
        merged = panel._merge_runs(recent, deep)
        self.assertEqual([t.label for t in merged[0].tables], ["A", "B", "C"])
        self.assertEqual(channels.failing_streaks(merged), [])

    def test_a_cut_run_keeps_the_earlier_start(self):
        """原始日志截在最早失败那一轮中间：剩下那张 300 才检查，被截掉的那张 200 就检查了。
        合起来那一轮从 200 起算，故障起点不说晚。"""
        import dataclasses
        early = dataclasses.replace(_table(failed=2, answered={}, detail=[_detail(2)]), label="A")
        late = dataclasses.replace(_table(failed=2, answered={}, detail=[_detail(2)]), label="B")
        recent = [_xhs_down(500.0), _run(300.0, late, run_id="cut")]
        deep = [_run(200.0, early, late, run_id="cut"),
                _run(100.0, _table(others=1, answered={"xhs": 1}))]
        merged = panel._merge_runs(recent, deep)
        self.assertEqual([r.started_at for r in merged], [500.0, 200.0, 100.0])
        streak = channels.failing_streak(merged)
        self.assertEqual((streak.since, streak.open_ended), (200.0, False))

    def test_the_deep_feed_asks_railway_for_table_events_only(self):
        asked = []

        def fetch(config, **kw):
            asked.append(kw.get("filter_expr"))
            return []

        cfg = panel.PanelConfig.from_env({"PANEL_PASSWORD": "x" * 12, "PANEL_SECRET": "y" * 32,
                                          "RAILWAY_PROJECT_TOKEN": "t",
                                          "RAILWAY_ENVIRONMENT_ID": "e"})
        feed = panel.TableLogFeed(cfg, 60.0, fetch=fetch)
        feed.get(force=True)
        self.assertEqual(asked, ["@event:table"])


class TestTodoChipScript(unittest.TestCase):
    def test_the_script_marks_outage_failures(self):
        import json
        import shutil
        import subprocess
        from tests.test_panel_flow_filter import script_function
        if not shutil.which("node"):
            self.skipTest("需要 Node")
        program = """
function attr(v){ return String(v).replace(/&/g, "&amp;").replace(/"/g, "&quot;"); }
function esc(v){ return String(v); }
function reasonClass(r){ return ["风控中", "已失效", "刷新失败"].indexOf(r) >= 0 ? "r" : ""; }
function reasonChip(r){ return '<span class="chip ' + reasonClass(r) + '">' + esc(r) + '</span>'; }
var outages = {xhs: {platform: "xhs", since_ms: 1000, who: "TikHub 的小红书评论接口"}};
OUTAGEFOR
REASONCHIPS
LIVEREASONS
process.stdout.write(JSON.stringify({
  during: reasonChips({post_key: "xhs:abc", checked_at_ms: 2000, reasons: ["刷新失败", "有负面"]}),
  before: reasonChips({post_key: "xhs:abc", checked_at_ms: 500, reasons: ["刷新失败"]}),
  douyin: reasonChips({post_key: "douyin:1", checked_at_ms: 2000, reasons: ["刷新失败"]}),
  severity: liveReasons({dataset: {outage: "1", reasons: JSON.stringify(["刷新失败", "有负面"])}}),
  normal: liveReasons({dataset: {reasons: JSON.stringify(["刷新失败"])}}),
  link: reasonChips({post_key: "xhs:bad", checked_at_ms: 2000, link_problem: true, reasons: ["刷新失败"]})
}));
""".replace("OUTAGEFOR", script_function("outageFor")).replace(
            "REASONCHIPS", script_function("reasonChips")).replace(
            "LIVEREASONS", script_function("liveReasons"))
        out = json.loads(subprocess.run(["node", "-e", program], capture_output=True, text=True,
                                        check=True).stdout)
        self.assertIn("刷新失败 · 通道故障", out["during"])
        self.assertIn('<span class="chip" title=', out["during"], "通道故障那一条不标红")
        self.assertIn("有负面", out["during"])
        self.assertNotIn("通道故障", out["before"], "故障开始前就失败的，照常算")
        self.assertNotIn("通道故障", out["douyin"])
        self.assertEqual(out["severity"], ["有负面"], "通道故障那一条不算紧急")
        self.assertEqual(out["normal"], ["刷新失败"])
        self.assertNotIn("通道故障", out["link"], "链接本身的问题照常标红，要人去改")
        self.assertIn('class="chip r"', out["link"])


class TestLinkProblemRows(unittest.TestCase):
    """通道整片报错时，同平台上是链接本身问题的那几行（看诊断信息里的错误码）照常标红。"""

    def test_which_diagnoses_are_the_link(self):
        from xhsearch import protocol
        bad = protocol.Err(protocol.Failure.UNKNOWN, "bad_link", "已识别平台但没有可用的 ID 或链接")
        wrong = protocol.Err(protocol.Failure.UNKNOWN, "1001", "invalid_argument", request_id="req-1")
        down = protocol.Err(protocol.Failure.TRANSPORT, "400", SAID_400)
        self.assertTrue(channels.link_problem(bad.operator_text()))
        self.assertTrue(channels.link_problem(f"⚠ 这一轮没取到（{wrong.operator_text()}），疑似受限不变"))
        self.assertFalse(channels.link_problem(down.operator_text()))
        self.assertFalse(channels.link_problem(""))

    def test_the_todo_json_carries_it(self):
        from xhsearch import summary
        row = summary.TodoRow(record_id="r", project="p", record_url="", link_cell="",
                              diagnosis="已识别平台但没有可用的 ID 或链接（错误码 bad_link）")
        self.assertTrue(panel._todo_json(row)["link_problem"])
        row.diagnosis = "请求失败（错误码 400）"
        self.assertFalse(panel._todo_json(row)["link_problem"])


if __name__ == "__main__":
    unittest.main()
