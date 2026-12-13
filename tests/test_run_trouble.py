"""巡查卡住了：说清是哪一家、什么原因、该做什么（2026-12-11 运营要的）。

那天 TikHub 余额不足（402），小红书一行都没刷，Railway 每一轮发一封「崩溃」邮件，
看不出是钱、Key 还是连不上，也就不知道要不要开备用通道。钉的几件事：

* 第一张表撞到的原话（[quota/402]）后面几张表原样沿用，不再笼统写成「key 没配」；
* 一轮卡在哪归成几类：余额不足 / Key 失效 / 限流 / 连不上 / 程序自己出错 / 只有退出码；
* 连着几轮同一个原因算一串；处理过行又没事的一轮算好了；空轮证明不了通道好了；
* 面板最上面一条带子，日志最后一句白话；「全部刷新失败」那条说得出是不是连不上。
"""

import io
import unittest
from contextlib import redirect_stdout
from unittest import mock

import cli
from xhsearch import channels, panel_view, railway, runner, standby, transport

from tests.test_failover import FailoverTest, KEYS, sdx_ok_comments, sdx_ok_detail, tikhub_err, xhs_row

QUOTA_402 = ("[quota/402] 免费额度以及余额不足，此路由需要付费，可接受免费额度，前往充值或获取免费额度："
             "https://user.tikhub.io/users/add_credit（request_id=r-1）")
NO_CHANNEL = "[auth/no_channel] xhs 没有可用的数据通道了（钥匙没配，或本轮全部失效）"
TIKHUB_ONLY = {"tikhub": "t-key"}


def _402():
    return tikhub_err(402, "免费额度以及余额不足，此路由需要付费")


class TestTheRealReasonCarriesOver(FailoverTest):
    def test_later_tables_keep_the_quota_reason(self):
        disabled = runner.Disabled()
        first = self.run_with(on_get=lambda i: _402(), on_post=lambda i: self.fail("没配备胎"),
                              keys=TIKHUB_ONLY, disabled=disabled)
        self.assertIn("[quota/", first.dead_platforms["xhs"])
        self.assertEqual(list(first.disabled_channels), ["tikhub"])
        self.assertIn("[quota/", first.disabled_channels["tikhub"])
        calls = len(self.get_calls)
        second = self.run_with(on_get=lambda i: self.fail("停了的那家不该再问"),
                               on_post=lambda i: self.fail("没配备胎"),
                               rows=[xhs_row("rec2")], keys=TIKHUB_ONLY, disabled=disabled)
        self.assertEqual(len(self.get_calls), calls)
        reason = second.dead_platforms["xhs"]
        self.assertIn("[quota/", reason)
        self.assertIn("本轮早些时候已停用", reason)
        self.assertNotIn("no_channel", reason)
        self.assertTrue(second.fatal)
        self.assertEqual(second.disabled_channels, first.disabled_channels)

    def test_a_plain_set_still_works_the_old_way(self):
        disabled: set = set()
        self.run_with(on_get=lambda i: _402(), on_post=lambda i: self.fail("没配备胎"),
                      keys=TIKHUB_ONLY, disabled=disabled)
        second = self.run_with(on_get=lambda i: self.fail("不该再问"), on_post=lambda i: None,
                               rows=[xhs_row("rec2")], keys=TIKHUB_ONLY, disabled=disabled)
        self.assertIn("no_channel", second.dead_platforms["xhs"])
        self.assertEqual(second.disabled_channels, {})

    def test_failed_rows_record_what_kind_of_failure(self):
        report = self.run_with(on_get=lambda i: transport.Response(0, "", "网络错误：timed out"),
                               on_post=lambda i: self.fail("没配备胎"), keys=TIKHUB_ONLY)
        self.assertEqual(report.outcomes[0].status, runner.STATUS_FAILED)
        self.assertEqual(report.outcomes[0].failure_kind, "transport")
        events = []
        runner.emit_run_events(report, events.append, table="t", mode="queue")
        table = [e for e in events if e["event"] == runner.EVENT_TABLE][0]
        self.assertEqual(table["failed_kinds"], {"transport": 1})
        self.assertEqual(table["disabled_channels"], {})

    def test_the_table_event_carries_the_switched_off_channel(self):
        report = self.run_with(on_get=lambda i: _402(), on_post=lambda i: self.fail("没配备胎"),
                               keys=TIKHUB_ONLY)
        events = []
        runner.emit_run_events(report, events.append, table="t", mode="sweep")
        table = [e for e in events if e["event"] == runner.EVENT_TABLE][0]
        self.assertEqual(list(table["disabled_channels"]), ["tikhub"])
        # 面板那头读得回来
        line = railway.LogLine(event={**table, "run_id": "r1", "ts": 100.0})
        parsed = railway.build_runs([line])[0].tables[0]
        self.assertEqual(list(parsed.disabled_channels), ["tikhub"])
        self.assertIn("[quota/", parsed.dead_platforms["xhs"])

    def test_a_run_that_only_hit_rate_limits_is_stuck_too(self):
        """Codex #158：一直 429、一分钱没花的行留到下一轮，退出码 0、没停平台——以前判成「没事」。"""
        report = self.run_with(on_get=lambda i: tikhub_err(429, "请求过于频繁"),
                               on_post=lambda i: self.fail("没配备胎"), keys=TIKHUB_ONLY)
        self.assertEqual([o.status for o in report.outcomes], [runner.STATUS_DEFERRED])
        self.assertEqual(report.rate_limited_rows, 1)
        self.assertEqual(report.dead_platforms, {})
        events = []
        runner.emit_run_events(report, events.append, table="t", mode="queue")
        table = [e for e in events if e["event"] == runner.EVENT_TABLE][0]
        line = railway.LogLine(event={**table, "run_id": "r1", "ts": 100.0})
        parsed = railway.build_runs([line])[0]
        self.assertEqual(parsed.tables[0].rate_limited_rows, 1)
        trouble = channels.run_cause(parsed)
        self.assertEqual((trouble.cause, trouble.rows), (channels.CAUSE_RATE, 1))
        self.assertEqual(trouble.title, "数据通道在限流")
        self.assertFalse(trouble.standby_helps)
        # cli 拿 RunReport 直接用（counts 在那上面是方法）
        self.assertIn("数据通道在限流", cli._stuck_line([report], None))

    def test_a_legacy_suspect_row_that_got_nothing_is_not_an_answer(self):
        """Codex #158 第二轮：旧版疑似受限的行没取到也保住「疑似受限」，不能当成通道好了。"""
        from dataclasses import replace as _replace
        row = _replace(xhs_row(), refresh_status=runner.STATUS_SUSPECT)
        report = self.run_with(on_get=lambda i: transport.Response(0, "", "网络错误：timed out"),
                               on_post=lambda i: self.fail("没配备胎"), rows=[row], keys=TIKHUB_ONLY)
        self.assertEqual(report.outcomes[0].status, runner.STATUS_SUSPECT)
        self.assertTrue(report.outcomes[0].no_answer)
        self.assertEqual(runner.answered_rows(report), 0)
        events = []
        runner.emit_run_events(report, events.append, table="t", mode="queue")
        table = [e for e in events if e["event"] == runner.EVENT_TABLE][0]
        self.assertEqual(table["answered_rows"], 0)
        line = railway.LogLine(event={**table, "run_id": "r2", "ts": 300.0})
        failed_run = railway.build_runs([line])[0]
        self.assertEqual(failed_run.tables[0].answered_rows, 0)
        self.assertEqual(channels._answered(failed_run), 0)
        failed_run.ended_at = failed_run.ended_at or 360.0
        trouble = channels.run_trouble([failed_run, _quota_run(200.0)])
        self.assertEqual(trouble.cause, channels.CAUSE_QUOTA)

    def test_answers_are_counted_per_platform(self):
        report = self.run_with(on_get=lambda i: transport.Response(0, "", "网络错误：timed out"),
                               on_post=lambda i: self.fail("没配备胎"), keys=TIKHUB_ONLY)
        self.assertEqual(report.outcomes[0].platform, "xhs")
        ok = runner.Outcome("r9", runner.STATUS_OK, {}, "", 0)
        ok.platform = "douyin"
        report.outcomes.append(ok)
        self.assertEqual(runner.answered_by_platform(report), {"douyin": 1})
        events = []
        runner.emit_run_events(report, events.append, table="t", mode="queue")
        table = [e for e in events if e["event"] == runner.EVENT_TABLE][0]
        self.assertEqual((table["answered_rows"], table["answered_by_platform"]), (1, {"douyin": 1}))
        parsed = railway.build_runs([railway.LogLine(event={**table, "run_id": "r3", "ts": 1.0})])[0]
        self.assertEqual(parsed.tables[0].answered_by_platform, {"douyin": 1})
        self.assertEqual(channels._answered(parsed, frozenset({"xhs"})), 0)
        self.assertEqual(channels._answered(parsed, frozenset({"douyin"})), 1)
        self.assertEqual(channels._answered(parsed), 1)

    def test_standby_that_also_failed_is_not_covering(self):
        """Codex #158 第四轮：TikHub 402、SocialDataX 又超时——全是刷新失败，不能说「SocialDataX 顶上」。"""
        report = self.run_with(on_get=lambda i: _402(),
                               on_post=lambda i: transport.Response(0, "", "网络错误：timed out"),
                               keys=KEYS)
        self.assertEqual([o.status for o in report.outcomes], [runner.STATUS_FAILED])
        self.assertEqual(report.dead_platforms, {})
        self.assertEqual(list(report.disabled_channels), ["tikhub"])
        trouble = channels.run_cause(self._parsed(report))
        self.assertEqual((trouble.cause, trouble.channel, trouble.covered),
                         (channels.CAUSE_QUOTA, "tikhub", False))
        self.assertEqual(trouble.title, "TikHub 余额不足")
        self.assertTrue(cli._stuck_line([report], None).startswith("❌ 本轮卡住了：TikHub 余额不足"))

    def test_standby_that_answered_is_covering(self):
        def post(i):
            return sdx_ok_comments() if "comment" in self.post_calls[i] else sdx_ok_detail()
        report = self.run_with(on_get=lambda i: _402(), on_post=post, keys=KEYS)
        self.assertEqual([o.status for o in report.outcomes], [runner.STATUS_OK])
        self.assertGreater(report.used_providers.get("socialdatax", 0), 0)
        trouble = channels.run_cause(self._parsed(report))
        self.assertEqual((trouble.cause, trouble.channel, trouble.covered),
                         (channels.CAUSE_QUOTA, "tikhub", True))
        self.assertTrue(cli._stuck_line([report], None).startswith("⚠ TikHub 余额不足，这一轮由 SocialDataX 顶上"))

    @staticmethod
    def _parsed(report):
        events = []
        runner.emit_run_events(report, events.append, table="t", mode="queue")
        table = [e for e in events if e["event"] == runner.EVENT_TABLE][0]
        return railway.build_runs([railway.LogLine(event={**table, "run_id": "r5", "ts": 1.0})])[0]

    def test_a_real_answer_counts(self):
        report = self.run_with(on_get=lambda i: _402(), on_post=lambda i: self.fail("没配备胎"),
                               keys=TIKHUB_ONLY)
        self.assertEqual(runner.answered_rows(report), 0)
        self.assertEqual(runner.ANSWERED_STATUSES,
                         {runner.STATUS_OK, runner.STATUS_SUSPECT, runner.STATUS_GONE})


def _table(dead=None, disabled=None, counts=None, failed=None, limited=0, answered=None, served=None):
    counts = counts or {}
    return railway.TableRun(label="t", rows=sum(counts.values()), counts=counts,
                            used_providers=served or {},
                            dead_platforms=dead or {}, disabled_channels=disabled or {},
                            failed_kinds=failed or {}, rate_limited_rows=limited,
                            answered_rows=None if answered is None else sum(answered.values()),
                            answered_by_platform=answered)


def _run(*tables, started=100.0, ended=True, exit_code=0, error=""):
    return railway.Run(run_id=str(started), started_at=started,
                       ended_at=started + 60 if ended else None, exit_code=exit_code,
                       error=error, tables=list(tables))


def _quota_run(started=100.0):
    """2026-12-11 12:27 那一轮的样子（老日志：第一张表 402，后面几张只剩「没有可用通道」）。"""
    return _run(_table({"xhs": QUOTA_402}, counts={"留待下一轮": 8}),
                _table({"xhs": NO_CHANNEL}, counts={"留待下一轮": 12}),
                started=started, exit_code=1)


class TestRunCause(unittest.TestCase):
    def test_the_2026_12_11_shape(self):
        trouble = channels.run_cause(_quota_run())
        self.assertEqual((trouble.cause, trouble.channel, trouble.platforms, trouble.rows),
                         (channels.CAUSE_QUOTA, "tikhub", ("xhs",), 20))
        self.assertEqual(trouble.title, "TikHub 余额不足")
        self.assertEqual(trouble.where, "小红书")
        # 2026-12-13：不出充值链接，钱的事截图发 owner。
        self.assertEqual(trouble.advice, "余额用完了：截图发 owner 充值，到账后下一轮自己接着刷。")
        self.assertNotIn("user.tikhub.io", trouble.advice)
        self.assertNotIn("去 TikHub 充值", trouble.advice)
        self.assertTrue(trouble.standby_helps)
        self.assertIn("402", trouble.detail)

    def test_no_channel_does_not_borrow_another_platforms_reason(self):
        """Codex #158 第三轮：小红书 TikHub 没钱，抖音只配了 SocialDataX 却没 Key——
        抖音那句「没有可用通道」不能换成 TikHub 的「余额不足」（runner 按平台换过了，还剩这句就是没 Key）。"""
        dy_none = "[auth/no_channel] douyin 没有可用的数据通道了（钥匙没配，或本轮全部失效）"
        trouble = channels.run_cause(_run(_table({"xhs": QUOTA_402, "douyin": dy_none},
                                                 {"tikhub": QUOTA_402}), exit_code=1))
        self.assertEqual((trouble.cause, trouble.channel, trouble.platforms),
                         (channels.CAUSE_QUOTA, "tikhub", ("xhs",)))
        other = trouble.also[0]
        self.assertEqual((other.cause, other.channel, other.platforms),
                         (channels.CAUSE_AUTH, "", ("douyin",)))
        self.assertEqual(other.label, "没有能用的数据通道（这个平台的钥匙没配，或都失效了）（抖音）")
        self.assertEqual(other.advice, "钥匙失效或没配：截图发 owner。")
        self.assertNotIn("_API_KEY", other.advice)
        alone = channels.run_cause(_run(_table({"xhs": NO_CHANNEL}, {"tikhub": "[auth/401] 无效"}),
                                        exit_code=1))
        self.assertEqual((alone.cause, alone.channel, alone.also), (channels.CAUSE_AUTH, "", ()))

    def test_no_key_at_all_is_a_key_problem(self):
        trouble = channels.run_cause(_run(_table({"xhs": NO_CHANNEL}), exit_code=1))
        self.assertEqual(trouble.cause, channels.CAUSE_AUTH)
        self.assertEqual(trouble.channel_label, "数据通道")

    def test_socialdatax_out_of_money_is_not_helped_by_the_standby(self):
        trouble = channels.run_cause(_run(_table(
            {"douyin": "[quota/1004] 积分不足"}, {"socialdatax": "[quota/1004] 积分不足"}), exit_code=1))
        self.assertEqual((trouble.cause, trouble.channel), (channels.CAUSE_QUOTA, "socialdatax"))
        self.assertEqual(trouble.title, "SocialDataX 余额不足")
        self.assertFalse(trouble.standby_helps)

    def test_feishu_errors_are_not_a_channel_problem(self):
        trouble = channels.run_cause(_run(error="FeishuError", exit_code=1))
        self.assertEqual(trouble.cause, channels.CAUSE_ERROR)
        self.assertFalse(trouble.standby_helps)
        self.assertIn("读写飞书失败一般下一轮自己就好，连着好几轮截图发 owner", trouble.advice)
        self.assertNotIn("备用通道", trouble.advice)

    def test_just_an_exit_code(self):
        trouble = channels.run_cause(_run(exit_code=1))
        self.assertEqual((trouble.cause, trouble.detail), (channels.CAUSE_EXIT, "退出码 1"))

    def test_a_fine_run_is_none(self):
        self.assertIsNone(channels.run_cause(_run(_table(counts={"正常": 3}))))

    def test_rate_limited_and_nothing_answered(self):
        trouble = channels.run_cause(_run(_table(counts={"留待下一轮": 5}, limited=5)))
        self.assertEqual((trouble.cause, trouble.channel, trouble.rows), (channels.CAUSE_RATE, "", 5))
        self.assertIn("多半等一会儿就好", trouble.advice)
        self.assertNotIn("备用通道", trouble.advice)

    def test_some_rate_limits_while_other_rows_went_through_is_fine(self):
        self.assertIsNone(channels.run_cause(_run(
            _table(counts={"留待下一轮": 2, "正常": 6}, limited=2))))

    def test_both_channels_out_of_money_names_the_one_that_said_it(self):
        """Codex #158：两家都是余额不足时，按原话认是哪一家，不按字母挑。"""
        tikhub = "[quota/402] 余额不足（request_id=t-1）"
        sdx = "[quota/1004] 积分不足"
        both = {"socialdatax": sdx, "tikhub": tikhub}
        first = channels.run_cause(_run(_table({"xhs": tikhub}, both), exit_code=1))
        self.assertEqual(first.channel, "tikhub")
        later = ("[quota/402] 余额不足" + channels.protocol.EARLIER_OFF_NOTE + "（request_id=t-1）")
        self.assertEqual(channels.run_cause(_run(_table({"xhs": later}, both), exit_code=1)).channel,
                         "tikhub")
        self.assertEqual(channels.run_cause(_run(_table({"xhs": sdx}, both), exit_code=1)).channel,
                         "socialdatax")
        # 原话对不上一字不差时，错误码也能分开
        self.assertEqual(channels.run_cause(_run(_table({"xhs": "[quota/402] 别的说法"}, both),
                                                 exit_code=1)).channel, "tikhub")

    def test_platforms_stopped_for_different_reasons_stay_apart(self):
        """Codex #158 第二轮：小红书 TikHub 没钱、抖音 SocialDataX Key 坏了，不能并成一句。"""
        tikhub = "[quota/402] 余额不足"
        sdx = "[auth/1401] 无效的 API Key"
        run = _run(_table({"xhs": tikhub, "douyin": sdx}, {"tikhub": tikhub, "socialdatax": sdx},
                          counts={"留待下一轮": 7}), exit_code=1)
        trouble = channels.run_cause(run)
        self.assertEqual((trouble.cause, trouble.channel, trouble.platforms, trouble.rows),
                         (channels.CAUSE_QUOTA, "tikhub", ("xhs",), 7))
        self.assertEqual(len(trouble.also), 1)
        other = trouble.also[0]
        self.assertEqual((other.cause, other.channel, other.platforms),
                         (channels.CAUSE_AUTH, "socialdatax", ("douyin",)))
        self.assertEqual(trouble.summary,
                         "TikHub 余额不足（小红书）；SocialDataX 的钥匙失效或没配（抖音）")
        self.assertTrue(trouble.any_standby_helps)
        # 页面、历史、日志三处都两样都说
        page = panel_view._trouble_note(trouble, standby=_view(enabled=False))
        self.assertIn("TikHub 余额不足", page)
        self.assertIn("另外：<b>SocialDataX 的钥匙失效或没配（抖音）</b>", page)
        self.assertIn("钥匙失效或没配：截图发 owner", page)
        self.assertNotIn("找技术", page)
        self.assertNotIn("Railway", page)
        self.assertIn("1401", page)
        chip = panel_view._run_row(run, 8.0)
        self.assertIn("TikHub 余额不足（小红书）；SocialDataX 的钥匙失效或没配（抖音）", chip)
        report = runner.RunReport()
        report.dead_platforms = {"xhs": tikhub, "douyin": sdx}
        report.disabled_channels = {"tikhub": tikhub, "socialdatax": sdx}
        line = cli._stuck_line([report], None)
        self.assertIn("TikHub 余额不足", line)
        self.assertIn("另外：SocialDataX 的钥匙失效或没配（抖音）", line)

    def test_same_house_same_reason_is_one_group(self):
        both = channels.run_cause(_run(_table({"xhs": QUOTA_402, "douyin": QUOTA_402},
                                              {"tikhub": QUOTA_402}), exit_code=1))
        self.assertEqual((both.platforms, both.also), (("douyin", "xhs"), ()))
        self.assertEqual(both.label, "TikHub 余额不足（抖音、小红书）")

    def test_the_note_runner_appends_is_the_one_the_panel_strips(self):
        self.assertIs(runner.protocol.EARLIER_OFF_NOTE, channels.protocol.EARLIER_OFF_NOTE)

    def test_answered_statuses_match_the_row_statuses(self):
        from xhsearch import rows
        self.assertEqual(channels._ANSWERED,
                         {rows.STATUS_OK, rows.STATUS_SUSPECT, rows.STATUS_GONE})
        self.assertEqual(channels._DEFERRED, rows.STATUS_DEFERRED)


class TestRunTrouble(unittest.TestCase):
    def test_a_streak_of_the_same_cause(self):
        runs = [_run(started=500.0, ended=False),          # 正在跑：不算
                _quota_run(400.0),
                _run(started=300.0),                       # 空轮：通道没碰过，接着往前数
                _quota_run(200.0),
                _run(_table(counts={"正常": 4}), started=100.0)]   # 刷成了：到此为止
        trouble = channels.run_trouble(runs)
        self.assertEqual((trouble.cause, trouble.runs, trouble.since, trouble.rows),
                         (channels.CAUSE_QUOTA, 2, 200.0, 40))

    def test_a_working_run_clears_it(self):
        self.assertIsNone(channels.run_trouble([_run(_table(counts={"正常": 1}), started=300.0),
                                                _quota_run(200.0)]))

    def test_a_different_cause_ends_the_streak(self):
        runs = [_quota_run(300.0), _run(error="FeishuError", exit_code=1, started=200.0)]
        trouble = channels.run_trouble(runs)
        self.assertEqual((trouble.cause, trouble.runs), (channels.CAUSE_QUOTA, 1))

    def test_a_program_error_is_over_once_a_run_ends_cleanly(self):
        self.assertIsNone(channels.run_trouble([_run(started=300.0),
                                                _run(error="FeishuError", exit_code=1, started=200.0)]))

    def test_but_an_empty_run_does_not_prove_the_money_is_back(self):
        trouble = channels.run_trouble([_run(started=300.0), _quota_run(200.0)])
        self.assertEqual(trouble.cause, channels.CAUSE_QUOTA)

    def test_another_platform_refreshing_does_not_clear_it(self):
        """Codex #158 第三轮：小红书卡在 TikHub 上，抖音刷成了几行，小红书还是卡着。"""
        douyin_ok = _run(_table(counts={"正常": 4}, answered={"douyin": 4}), started=300.0)
        trouble = channels.run_trouble([douyin_ok, _quota_run(200.0)])
        self.assertEqual((trouble.cause, trouble.platforms), (channels.CAUSE_QUOTA, ("xhs",)))
        xhs_ok = _run(_table(counts={"正常": 1}, answered={"xhs": 1}), started=400.0)
        self.assertIsNone(channels.run_trouble([xhs_ok, douyin_ok, _quota_run(200.0)]))
        # 在一串中间也一样：抖音那一轮不打断，前后两轮连起来数
        trouble = channels.run_trouble([_quota_run(400.0), douyin_ok, _quota_run(200.0)])
        self.assertEqual((trouble.runs, trouble.since), (2, 200.0))

    def test_each_group_clears_on_its_own(self):
        """Codex #158 第五轮：小红书 TikHub 没钱 + 抖音 SocialDataX Key 坏了，后来只有小红书刷成了——
        抖音那组还得留着。"""
        sdx = "[auth/1401] 无效的 API Key"
        both = _run(_table({"xhs": QUOTA_402, "douyin": sdx}, {"tikhub": QUOTA_402, "socialdatax": sdx},
                           counts={"留待下一轮": 5}), started=200.0, exit_code=1)
        xhs_ok = _run(_table(counts={"正常": 3}, answered={"xhs": 3}), started=300.0)
        left = channels.run_trouble([xhs_ok, both])
        self.assertEqual((left.cause, left.channel, left.platforms, left.also),
                         (channels.CAUSE_AUTH, "socialdatax", ("douyin",), ()))
        self.assertEqual((left.runs, left.since), (1, 200.0))
        # 更早一轮也是这两组：剩下的那组接着往前数
        left = channels.run_trouble([xhs_ok, both, _run(*both.tables, started=100.0, exit_code=1)])
        self.assertEqual((left.channel, left.runs, left.since), ("socialdatax", 2, 100.0))
        # 抖音也刷成了：都过去了
        dy_ok = _run(_table(counts={"正常": 1}, answered={"douyin": 1}), started=400.0)
        self.assertIsNone(channels.run_trouble([dy_ok, xhs_ok, both]))
        # 没有更新的轮：两组都在
        whole = channels.run_trouble([both])
        self.assertEqual((whole.channel, [t.channel for t in whole.also]), ("tikhub", ["socialdatax"]))

    def test_platforms_inside_one_group_clear_one_by_one(self):
        """Codex #158 第七轮：两个平台都没 Key 并成一组，后来只给小红书配上了——抖音还要说。"""
        dy_none = "[auth/no_channel] douyin 没有可用的数据通道了（钥匙没配，或本轮全部失效）"
        both = _run(_table({"xhs": NO_CHANNEL, "douyin": dy_none}), started=100.0, exit_code=1)
        self.assertEqual(channels.run_cause(both).platforms, ("douyin", "xhs"))
        xhs_ok = _run(_table(counts={"正常": 2}, answered={"xhs": 2}), started=200.0)
        left = channels.run_trouble([xhs_ok, both])
        self.assertEqual((left.cause, left.platforms, left.also), (channels.CAUSE_AUTH, ("douyin",), ()))
        dy_ok = _run(_table(counts={"正常": 1}, answered={"douyin": 1}), started=300.0)
        self.assertIsNone(channels.run_trouble([dy_ok, xhs_ok, both]))

    def test_an_older_unrecovered_failure_is_still_found(self):
        """Codex #158 第六轮：小红书 TikHub 没钱 → 抖音 Key 坏 → 抖音好了：小红书那件还要说。"""
        sdx = "[auth/1401] 无效的 API Key"
        xhs_down = _run(_table({"xhs": QUOTA_402}, {"tikhub": QUOTA_402}), started=100.0, exit_code=1)
        dy_down = _run(_table({"douyin": sdx}, {"socialdatax": sdx}), started=200.0, exit_code=1)
        dy_ok = _run(_table(counts={"正常": 2}, answered={"douyin": 2}), started=300.0)
        left = channels.run_trouble([dy_ok, dy_down, xhs_down])
        self.assertEqual((left.cause, left.channel, left.platforms, left.since),
                         (channels.CAUSE_QUOTA, "tikhub", ("xhs",), 100.0))
        # 抖音那一轮里小红书刷成了，就都过去了
        dy_down_xhs_ok = _run(_table({"douyin": sdx}, {"socialdatax": sdx}, answered={"xhs": 1}),
                              started=200.0, exit_code=1)
        self.assertIsNone(channels.run_trouble([dy_ok, dy_down_xhs_ok, xhs_down]))
        # 程序出错过去了，更早的通道问题照样找得到
        feishu = _run(error="FeishuError", exit_code=1, started=200.0)
        left = channels.run_trouble([_run(started=300.0), feishu, xhs_down])
        self.assertEqual((left.cause, left.platforms), (channels.CAUSE_QUOTA, ("xhs",)))

    def test_standby_covering_is_its_own_note(self):
        """开了备用通道以后：巡查没停，但 TikHub 还是没钱——不消失，改说「由 SocialDataX 顶上」。"""
        covered = _run(_table(disabled={"tikhub": QUOTA_402}, counts={"正常": 6},
                              answered={"xhs": 6}, served={"socialdatax": 12}), started=300.0)
        trouble = channels.run_trouble([covered, _quota_run(200.0)])
        self.assertTrue(trouble.covered)
        self.assertEqual((trouble.cause, trouble.channel, trouble.runs), (channels.CAUSE_QUOTA, "tikhub", 1))
        self.assertEqual(trouble.title, "TikHub 余额不足，这一轮由 SocialDataX 顶上")
        self.assertIn("截图发 owner 充值", trouble.advice)
        self.assertIn("备用通道由 owner 关掉", trouble.advice)
        self.assertFalse(trouble.any_standby_helps)
        # TikHub 充上了：不再停用，小红书刷成了 → 没事了
        fine = _run(_table(counts={"正常": 2}, answered={"xhs": 2}), started=400.0)
        self.assertIsNone(channels.run_trouble([fine, covered, _quota_run(200.0)]))

    def test_rows_that_never_reached_a_channel_do_not_prove_it_either(self):
        """Codex #158：只有冷却跳过 / 留待下一轮 / 刷新失败的行、退出码 0 的一轮，不算通道好了。"""
        for counts in ({"冷却跳过": 1}, {"留待下一轮": 2}, {"跳过": 3, "同篇未刷到": 1}, {"刷新失败": 2}):
            with self.subTest(counts=counts):
                trouble = channels.run_trouble([_run(_table(counts=counts), started=300.0),
                                                _quota_run(200.0)])
                self.assertEqual(trouble.cause, channels.CAUSE_QUOTA)
        for counts in ({"疑似受限": 1}, {"已失效": 1}):
            with self.subTest(counts=counts):
                self.assertIsNone(channels.run_trouble([_run(_table(counts=counts), started=300.0),
                                                        _quota_run(200.0)]))

    def test_nothing(self):
        self.assertIsNone(channels.run_trouble([]))
        self.assertIsNone(channels.run_trouble(None))


def _view(enabled=False, *, writable=True):
    return standby.View(state=standby.State(enabled=enabled,
                                            source=standby.SOURCE_PANEL if enabled
                                            else standby.SOURCE_DEFAULT),
                        platforms=("xhs", "douyin"),
                        why_locked="" if writable else "钉在环境变量里了")


class TestBanner(unittest.TestCase):
    def trouble(self):
        return channels.run_trouble([_quota_run(1796992058.0), _quota_run(1796980020.0)])

    def test_says_who_why_since_and_what_to_do(self):
        html = panel_view._trouble_note(self.trouble(), [], _view(False))
        self.assertIn("巡查卡住了：TikHub 余额不足", html)
        self.assertIn("小红书", html)
        self.assertIn("自 12-11 17:07 起", html)
        self.assertIn("连着 2 轮", html)
        self.assertIn("40 行没刷", html)
        self.assertIn("截图发 owner 充值", html)
        self.assertNotIn("去 TikHub 充值", html)
        # 告警带不放备用通道按钮（2026-12-13）：开不开由 owner 定。前面已经叫人截图发 owner 充值了，
        # 备用通道那句只说「也由 owner 定」，不说第二遍「截图发 owner」。
        self.assertIn(panel_view.STANDBY_ALSO, html)
        self.assertEqual(html.count("截图发 owner"), 1)
        self.assertNotIn("data-standby", html)
        self.assertNotIn("先打开它", html)
        self.assertIn("原话：[quota/402]", html)

    def test_standby_already_on(self):
        html = panel_view._trouble_note(self.trouble(), [], _view(True))
        self.assertIn("已经开着", html)
        self.assertNotIn("data-standby", html)

    def test_locked_standby_still_just_asks_the_owner(self):
        """面板改不了开关时也一样只说找 owner；为什么改不了留在余额区那张开关卡上说。"""
        html = panel_view._trouble_note(self.trouble(), [], _view(False, writable=False))
        self.assertIn(panel_view.STANDBY_ALSO, html)
        self.assertNotIn("data-standby", html)

    def test_no_switch_for_a_program_error(self):
        trouble = channels.run_trouble([_run(error="FeishuError", exit_code=1)])
        html = panel_view._trouble_note(trouble, [], _view(False))
        self.assertIn("巡查程序自己出错了", html)
        self.assertNotIn("备用通道", html)
        self.assertNotIn("data-standby", html)

    def test_not_said_twice_when_the_balance_note_already_says_it(self):
        outage = channels.Outage(channel="tikhub", label="TikHub", yuan_left=0.0, one_call_yuan=0.07,
                                 platforms=["小红书"])
        self.assertEqual(panel_view._trouble_note(self.trouble(), [outage], _view(False)), "")

    def test_covered_is_a_yellow_note_without_a_switch(self):
        trouble = channels.Trouble(cause=channels.CAUSE_QUOTA, channel="tikhub", detail=QUOTA_402,
                                   covered=True, since=1796980020.0, runs=3)
        page = panel_view._trouble_note(trouble, standby=_view(enabled=True))
        self.assertTrue(page.startswith("<div class=note>"))
        self.assertNotIn("巡查卡住了", page)
        self.assertIn("TikHub 余额不足，这一轮由 SocialDataX 顶上", page)
        self.assertIn("备用通道由 owner 关掉", page)
        self.assertNotIn("data-standby", page)
        run = _run(_table(disabled={"tikhub": QUOTA_402}, counts={"正常": 1}, answered={"xhs": 1},
                          served={"socialdatax": 2}))
        self.assertIn("chip a", panel_view._run_row(run, 8.0))

    def test_breaker_is_not_hidden_by_the_cause_chip(self):
        """Codex #158 第六轮：熔断了的轮，历史里「已熔断」和原因并排，不被黄字盖掉。"""
        run = _run(_table(disabled={"tikhub": QUOTA_402}, counts={"正常": 1, "刷新失败": 9},
                          answered={"xhs": 1}, served={"socialdatax": 10}))
        run.tables[0].breaker_tripped = True
        row = panel_view._run_row(run, 8.0)
        self.assertIn("TikHub 余额不足，这一轮由 SocialDataX 顶上", row)
        self.assertIn(panel_view._BREAKER_CHIP, row)

    def test_nothing_to_say(self):
        self.assertEqual(panel_view._trouble_note(None, [], _view(False)), "")

    def test_history_names_the_cause(self):
        html = panel_view._run_row(_quota_run(1796992058.0), 8.0)
        self.assertIn("TikHub 余额不足（小红书）", html)
        self.assertNotIn("退出码", html)

    def test_streak_says_when_it_is_a_connection_problem(self):
        streak = channels.FailingStreak(runs=3, rows=10, since=1795822000.0,
                                        kinds={"transport": 9, "unknown": 1})
        self.assertIn("多是连不上数据通道", panel_view._streak_note(streak, _view(False)))
        mixed = channels.FailingStreak(runs=3, rows=10, since=None,
                                       kinds={"transport": 5, "unknown": 5})
        self.assertEqual(mixed.likely, "")
        self.assertIn("多半是数据通道出了事", panel_view._streak_note(mixed, _view(False)))

    def test_streak_adds_up_the_kinds(self):
        runs = [_run(_table(counts={"刷新失败": 3}, failed={"transport": 3}), started=200.0),
                _run(_table(counts={"刷新失败": 2}, failed={"transport": 1, "rate_limit": 1}),
                     started=100.0)]
        streak = channels.failing_streak(runs)
        self.assertEqual(streak.kinds, {"transport": 4, "rate_limit": 1})


class TestLogLine(unittest.TestCase):
    def report(self, dead, disabled, deferred=3):
        report = runner.RunReport()
        report.dead_platforms = dead
        report.disabled_channels = disabled
        report.outcomes = [runner.Outcome(f"r{i}", runner.STATUS_DEFERRED, {}, "", 0)
                           for i in range(deferred)]
        return report

    def test_says_why_and_what_to_do(self):
        line = cli._stuck_line([self.report({"xhs": QUOTA_402}, {"tikhub": QUOTA_402})],
                               standby.State(enabled=False))
        self.assertTrue(line.startswith("❌ 本轮卡住了：TikHub 余额不足（小红书，3 行没刷、留到下一轮）。"))
        self.assertIn("余额用完了：截图发 owner 充值", line)
        # 和告警带同一句：开不开由 owner 定，不叫人自己先开（2026-12-13 复核）。
        self.assertTrue(line.endswith(channels.STANDBY_ALSO), line)
        for gone in ("等不及", "打开", "SocialDataX"):
            self.assertNotIn(gone, line)
        self.assertEqual(line.count("截图发 owner"), 1)

    def test_no_standby_hint_when_it_is_on_or_not_a_standby(self):
        reports = [self.report({"xhs": QUOTA_402}, {"tikhub": QUOTA_402})]
        self.assertNotIn("备用通道", cli._stuck_line(reports, standby.State(enabled=True)))
        self.assertNotIn("备用通道", cli._stuck_line(reports, None))

    def test_covered_is_a_warning_not_a_stop(self):
        report = self.report({}, {"tikhub": QUOTA_402}, 0)
        report.used_providers = {"socialdatax": 2}
        ok = runner.Outcome("r1", runner.STATUS_OK, {}, "", 0)
        ok.platform = "xhs"
        report.outcomes.append(ok)
        line = cli._stuck_line([report], standby.State(enabled=True))
        self.assertTrue(line.startswith("⚠ TikHub 余额不足，这一轮由 SocialDataX 顶上。"))
        self.assertNotIn("卡住了", line)

    def test_silent_when_nothing_stopped(self):
        self.assertEqual(cli._stuck_line([self.report({}, {}, 0)], None), "")
        self.assertEqual(cli._stuck_line([], None), "")


if __name__ == "__main__":
    unittest.main()
