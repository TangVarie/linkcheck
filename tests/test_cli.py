"""cli 层的离线测试：doctor 的期望 schema 必须和代码实际读写的列对得上。

「表面对了，内在配置没对」的体检清单如果本身漏了列，就等于没体检——
这里钉住：代码要读的每一列、要写的每个选择值，都在 doctor 的清单里。
"""

import contextlib
import io
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import cli
from xhsearch import feishu, readout, runner, schema
from xhsearch.config import Settings


class TestDoctorSchema(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()
        self.schema = {name: (allowed, label, options, note)
                       for name, allowed, label, options, note
                       in cli._expected_schema(self.settings)}

    def test_covers_every_column_the_code_reads(self):
        # 「数据整理」的体检判据在 readout.py（截图读数四列），schema_problems 一起核对。
        from xhsearch import readout
        checked = set(self.schema) | set(readout.NAMES)
        for column in self.settings.fields.must_read():
            self.assertIn(column, checked, f"doctor 的体检清单漏了要读的列「{column}」")

    def test_collation_source_is_the_readout_data_column(self):
        """基线判定读的那一列，必须就是截图读数四列里的「数据整理」——
        两个名字漂开，提醒就永远读不到东西，而且没有任何报错。"""
        from xhsearch import readout
        self.assertEqual(self.settings.fields.collation_source, readout.DATA_COLUMN)

    def test_covers_every_machine_written_column(self):
        f = self.settings.fields
        for column in (f.platform, f.comment_count, f.previous_comment_count,
                       f.surge_time, f.pinned_status, f.comment_status,
                       f.comment_digest, f.negative_status, f.negative_digest,
                       f.traffic_status, f.refresh_status,
                       f.failure_reason, f.last_updated, f.alive_confirmed,
                       f.consecutive_failures, f.resolved_id, f.collation_status,
                       f.collation_comments, f.collation_interactions):
            self.assertIn(column, self.schema, f"doctor 的体检清单漏了要写的列「{column}」")

    def test_select_columns_require_every_machine_value(self):
        """机器往选择列里写的每一个值都必须在必备选项清单里——
        漏一个，那个值就会被 known_options 静默拦下，判定等于没生效。"""
        f = self.settings.fields
        _, _, traffic_required, _ = self.schema[f.traffic_status]
        for tag in self.settings.tags.machine_written():
            self.assertIn(tag, traffic_required)
        # 退役标签（已失效）只留在 merge 的管辖范围里用于摘掉旧值，
        # 不该被 doctor 要求建选项——新表根本不需要它。
        for tag in self.settings.tags.retired:
            self.assertNotIn(tag, traffic_required)
            self.assertIn(tag, self.settings.tags.namespace())
        _, _, status_required, _ = self.schema[f.comment_status]
        for value in self.settings.comment_status.machine_written():
            self.assertIn(value, status_required)
        _, _, pin_required, _ = self.schema[f.pinned_status]
        for value in self.settings.pin_status.machine_written():
            self.assertIn(value, pin_required)
        _, _, negative_required, _ = self.schema[f.negative_status]
        for value in self.settings.negative_status.machine_written():
            self.assertIn(value, negative_required)

    def test_column_types_match_write_semantics(self):
        """流量状态按多选列表合并写入（必须类型码 4）；评论状态/置顶状态
        按单选字符串覆盖写入（必须类型码 3）。类型和写法错配 = 整行写回失败。"""
        f = self.settings.fields
        self.assertEqual(self.schema[f.traffic_status][0], (4,))
        self.assertEqual(self.schema[f.comment_status][0], (3,))
        self.assertEqual(self.schema[f.negative_status][0], (3,))
        self.assertEqual(self.schema[f.pinned_status][0], (3,))
        # 「起量时间」写的是毫秒时间戳，和「最近检查时间」同一种列。
        # 建成文本/数字的话这一格在飞书里排不了序、也筛不了区间，
        # 而「这一波谁先起来的」正是要靠排序看的。
        self.assertEqual(self.schema[f.surge_time][0], (5,))


class TestTablesFromEnv(unittest.TestCase):
    """FEISHU_TABLES 解析：这是多表部署的唯一配置入口，
    解析错一项就是少刷一整张表（静默）或整个进程起不来（吵闹）——
    必须吵闹，且报错要说得清哪一项、该怎么写。"""

    @staticmethod
    def tuples(targets):
        """`_tables_from_env` 返回 TableTarget（要保住 route，见 C6）。
        这些用例只关心 (标签, app_token, table_id)，路由单独有用例。"""
        return [t.as_tuple() for t in targets]

    def test_single_table_fallback(self):
        entries = cli._tables_from_env(
            {"FEISHU_APP_TOKEN": "bascnA", "FEISHU_TABLE_ID": "tblX"})
        self.assertEqual(self.tuples(entries), [("tblX", "bascnA", "tblX")])

    def test_multi_with_labels_and_both_forms(self):
        spec = ("OKMAN一期=bascnA:tbl1; "
                "OKMAN二期=https://xx.feishu.cn/base/bascnA?table=tbl2&view=vewZ;"
                "bascnB:tbl3")
        entries = cli._tables_from_env({"FEISHU_TABLES": spec})
        self.assertEqual(self.tuples(entries), [
            ("OKMAN一期", "bascnA", "tbl1"),
            ("OKMAN二期", "bascnA", "tbl2"),
            ("tbl3", "bascnB", "tbl3"),      # 不带标签时标签取 table_id
        ])

    def test_tables_wins_over_single_vars(self):
        entries = cli._tables_from_env({
            "FEISHU_TABLES": "甲=bascnA:tbl1",
            "FEISHU_APP_TOKEN": "bascnZ", "FEISHU_TABLE_ID": "tblZ"})
        self.assertEqual(self.tuples(entries), [("甲", "bascnA", "tbl1")])

    def test_newline_and_chinese_semicolon_separators(self):
        entries = cli._tables_from_env(
            {"FEISHU_TABLES": "甲=bascnA:tbl1\n乙=bascnA:tbl2；丙=bascnB:tbl3"})
        self.assertEqual([e.label for e in entries], ["甲", "乙", "丙"])

    def test_nothing_configured_exits(self):
        with self.assertRaises(SystemExit):
            cli._tables_from_env({})

    def test_garbage_entry_exits(self):
        with self.assertRaises(SystemExit):
            cli._tables_from_env({"FEISHU_TABLES": "甲=看不懂的东西"})

    def test_url_without_table_param_exits(self):
        with self.assertRaises(SystemExit):
            cli._tables_from_env(
                {"FEISHU_TABLES": "甲=https://xx.feishu.cn/base/bascnA"})

    def test_duplicate_table_exits(self):
        """同一张表配两遍会被两轮 cron 各刷一次——纯白花钱，必须拦。"""
        with self.assertRaises(SystemExit):
            cli._tables_from_env(
                {"FEISHU_TABLES": "甲=bascnA:tbl1; 乙=bascnA:tbl1"})

    def test_duplicate_label_exits(self):
        with self.assertRaises(SystemExit):
            cli._tables_from_env(
                {"FEISHU_TABLES": "甲=bascnA:tbl1; 甲=bascnB:tbl2"})

    def test_wiki_link_is_parsed_like_a_base_link(self):
        """实测过：/wiki/ 地址栏里的 token 直接当 app_token 用，接口就认，
        不需要额外换算——跟 /base/ 一视同仁，只是前缀不同。"""
        entries = cli._tables_from_env(
            {"FEISHU_TABLES": "企业C=https://xx.feishu.cn/wiki/wikcnA?table=tbl9&view=vewZ"})
        self.assertEqual(self.tuples(entries), [("企业C", "wikcnA", "tbl9")])
        # 接口一视同仁，但**链接不能**：/base/<wiki-token> 是打不开的，
        # 所以走的是哪条路由要留住（C6）。
        self.assertEqual(entries[0].route, "wiki")


class TestMainArgs(unittest.TestCase):
    def test_empty_table_filter_exits(self):
        """「--table ,」解析出空清单，和「没传 --table」在下游没法区分，
        会静默变成全表都跑——必须当场拒绝。"""
        with self.assertRaises(SystemExit):
            cli.main(["cli.py", "sweep", "--table", ","])

    def test_duplicate_table_label_exits(self):
        """COR-010：`--table A,A` 会让同一张表被读两遍、付费刷两遍，
        两次结果还可能互相覆盖。仓库对 FEISHU_TABLES 里的重复物理表
        已经是报错处理，这里保持同一口径。"""
        with self.assertRaises(SystemExit) as ctx:
            cli.main(["cli.py", "sweep", "--table", "A,A"])
        self.assertIn("重复", str(ctx.exception))


class TestNumericEnvBounds(unittest.TestCase):
    """ROB-005：越界要**拒绝**，不能静默 clamp。

    静默 clamp 会让人以为自己设的值生效了，然后按一个从没生效过的配置
    去解释运行结果。没有这道闸时，这里接受过 MAX_CONCURRENCY=1000
    （线程/FD 耗尽 + 把供应商限流打出来）和 SOFT_DEADLINE_SECONDS=-1
    （每一行都立刻「留待下一轮」，任务表面正常、实际一行都不刷）。
    """

    def setUp(self):
        import os
        self._saved = {}
        for name in ("MAX_CONCURRENCY", "SOFT_DEADLINE_SECONDS", "DETAIL_WITHIN_DAYS",
                     "MAX_RECORDS_PER_RUN", "TIKHUB_BASE", "CHANNEL_ORDER",
                     "DISPLAY_UTC_OFFSET", "TAG_OBSERVING", "EVAL_MIN_GAIN",
                     "EVAL_START_HOURS", "EVAL_WINDOW_HOURS", "DUE_SLACK_MINUTES",
                     "THROTTLE_RECOVERY_RATIO"):
            self._saved[name] = os.environ.pop(name, None)

    def tearDown(self):
        import os
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def _settings_with(self, **env):
        import os
        for key, value in env.items():
            os.environ[key] = value
        return cli.build_settings()

    def test_concurrency_out_of_range_is_rejected(self):
        for value in ("0", "4", "1000", "-1"):
            with self.subTest(value=value), self.assertRaises(SystemExit):
                self._settings_with(MAX_CONCURRENCY=value)

    def test_eval_growth_knobs(self):
        settings = self._settings_with(EVAL_MIN_GAIN="5", EVAL_START_HOURS="72",
                                       EVAL_WINDOW_HOURS="48")
        self.assertEqual((settings.thresholds.eval_min_gain,
                          settings.thresholds.eval_start_hours,
                          settings.thresholds.eval_window_hours), (5, 72, 48))
        for name in ("EVAL_MIN_GAIN", "EVAL_START_HOURS", "EVAL_WINDOW_HOURS"):
            with self.subTest(name=name), self.assertRaises(SystemExit):
                self._settings_with(**{name: "0"})

    def test_throttle_recovery_ratio(self):
        settings = self._settings_with(THROTTLE_RECOVERY_RATIO="0.9")
        self.assertEqual(settings.thresholds.throttle_recovery_ratio, 0.9)
        for value in ("0.4", "1.1"):
            with self.subTest(value=value), self.assertRaises(SystemExit):
                self._settings_with(THROTTLE_RECOVERY_RATIO=value)

    def test_throttle_tracking_needs_a_number_column(self):
        f = Settings().fields
        with mock.patch("builtins.print"):
            self.assertTrue(cli._throttle_ready(Settings(), {f.throttle_baseline: {"type": 2}}))
            self.assertFalse(cli._throttle_ready(Settings(), {f.throttle_baseline: {"type": 1}}))
            self.assertFalse(cli._throttle_ready(Settings(), {}))

    def test_due_slack_minutes(self):
        self.assertEqual(self._settings_with(DUE_SLACK_MINUTES="30").refresh.due_slack_minutes, 30)
        for value in ("-1", "121"):
            with self.subTest(value=value), self.assertRaises(SystemExit):
                self._settings_with(DUE_SLACK_MINUTES=value)

    def test_negative_deadline_is_rejected(self):
        with self.assertRaises(SystemExit):
            self._settings_with(SOFT_DEADLINE_SECONDS="-1")

    def test_negative_detail_days_is_rejected(self):
        with self.assertRaises(SystemExit):
            self._settings_with(DETAIL_WITHIN_DAYS="-3")

    def test_legal_values_are_accepted(self):
        settings = self._settings_with(MAX_CONCURRENCY="3", SOFT_DEADLINE_SECONDS="1500",
                                       DETAIL_WITHIN_DAYS="0", MAX_RECORDS_PER_RUN="40")
        self.assertEqual(settings.max_concurrency, 3)
        self.assertEqual(settings.soft_deadline_seconds, 1500.0)
        self.assertEqual(settings.detail_within_days, 0)
        self.assertEqual(settings.budget.max_records_per_run, 40)

    def test_duplicate_provider_in_channel_order_is_rejected(self):
        """COR-010：同一家排两遍 = 可降级错误发生后再打它一次，
        白花一次钱拿到同一个答案。"""
        with self.assertRaises(SystemExit) as ctx:
            self._settings_with(CHANNEL_ORDER="xhs=tikhub,tikhub,socialdatax")
        self.assertIn("重复", str(ctx.exception))

    def test_non_https_tikhub_base_is_rejected(self):
        """SUP-007：改 base 等于改「API Key 发到哪台机器」。"""
        with self.assertRaises(SystemExit):
            self._settings_with(TIKHUB_BASE="http://api.tikhub.io")

    def test_unlisted_tikhub_host_is_rejected(self):
        with self.assertRaises(SystemExit):
            self._settings_with(TIKHUB_BASE="https://evil.example")

    def test_line_buffering_never_breaks_a_redirected_stdout(self):
        """日志格式的优化不该让进程起不来：stdout 被换成 StringIO
        （测试、某些托管运行时）时静默跳过即可。"""
        import io
        import sys
        saved = sys.stdout
        sys.stdout = io.StringIO()
        try:
            cli._line_buffer_stdout()      # 不抛异常就是通过
        finally:
            sys.stdout = saved

    def test_display_timezone_defaults_to_beijing(self):
        """默认必须是 +8：飞书国内租户就是按北京时间渲染「最近检查时间」的，
        默认不对齐的话每个人第一次看日志都会以为对不上。"""
        self.assertEqual(cli.build_settings().display.utc_offset_hours, 8.0)

    def test_display_offset_out_of_range_is_rejected(self):
        for value in ("-13", "15", "99"):
            with self.subTest(value=value), self.assertRaises(SystemExit):
                self._settings_with(DISPLAY_UTC_OFFSET=value)

    def test_half_hour_offsets_work(self):
        settings = self._settings_with(DISPLAY_UTC_OFFSET="5.5")
        self.assertEqual(settings.display.label(), "+05:30")

    def test_observing_tag_can_be_renamed(self):
        settings = self._settings_with(TAG_OBSERVING="冷启动")
        self.assertEqual(settings.tags.heat_tiers()[0], "冷启动")
        self.assertIn("冷启动", settings.tags.machine_written())

    def test_renaming_keeps_the_old_name_revocable(self):
        """改名和关掉一样要退役**旧**名字。漏了的话，已经写出去的「观察中」
        掉到机器命名空间外面、被当成人工标签保护起来，于是一行会同时挂着
        「观察中」和改名后的档位——两个热度档并排，棘轮形同虚设。"""
        settings = self._settings_with(TAG_OBSERVING="冷启动")
        self.assertIn("观察中", settings.tags.namespace())
        self.assertNotIn("观察中", settings.tags.machine_written())

    def test_setting_the_same_name_changes_nothing(self):
        """显式填成默认值不该把默认名退役掉——那会让它立刻被自己摘掉。"""
        settings = self._settings_with(TAG_OBSERVING="观察中")
        self.assertEqual(settings.tags.observing, "观察中")
        self.assertIn("观察中", settings.tags.machine_written())
        self.assertEqual(settings.tags.retired, Settings().tags.retired)

    def test_switching_observing_off_keeps_it_revocable(self):
        """关掉这一档 ≠ 放着不管：已经写出去的「观察中」要还在机器命名空间里，
        下一轮才摘得掉。漏了这一条，那些格子会永远卡在一个没人再更新的标签上。"""
        settings = self._settings_with(TAG_OBSERVING="")
        self.assertNotIn("观察中", settings.tags.heat_tiers())
        self.assertNotIn("观察中", settings.tags.machine_written())
        self.assertIn("观察中", settings.tags.namespace())


class TestLoadDotenv(unittest.TestCase):
    """本地跑 doctor/row 的前提：.env 真的会被读进环境变量。
    没有这个加载器，文档里「填好 .env 就能跑」在本地是空头支票。"""

    def test_reads_env_file_without_overriding_real_env(self):
        import os
        import tempfile
        from pathlib import Path

        from xhsearch.envfile import load_dotenv

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_text(
                "# 注释行\n"
                "TEST_ENVFILE_A=hello\n"
                'TEST_ENVFILE_B="quoted"\n'
                "TEST_ENVFILE_EXISTING=from-file\n"
                "TEST_ENVFILE_EMPTY=\n"
                "没有等号的行\n",
                encoding="utf-8")
            os.environ["TEST_ENVFILE_EXISTING"] = "from-real-env"
            try:
                load_dotenv(Path(tmp))
                self.assertEqual(os.environ["TEST_ENVFILE_A"], "hello")
                self.assertEqual(os.environ["TEST_ENVFILE_B"], "quoted")
                # 已存在的环境变量优先——.env 只补缺不覆盖
                self.assertEqual(os.environ["TEST_ENVFILE_EXISTING"], "from-real-env")
                # 空值不写入，免得把「没填」变成「填了空串」
                self.assertNotIn("TEST_ENVFILE_EMPTY", os.environ)
            finally:
                for name in ("TEST_ENVFILE_A", "TEST_ENVFILE_B",
                             "TEST_ENVFILE_EXISTING", "TEST_ENVFILE_EMPTY"):
                    os.environ.pop(name, None)

    def test_a_windows_bom_is_not_part_of_the_first_name(self):
        """记事本 / PowerShell 5.1 存的 .env 开头带 BOM，不能因此拒跑。"""
        import os
        import tempfile
        from pathlib import Path

        from xhsearch.envfile import load_dotenv

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_bytes(
                "TEST_ENVFILE_BOM=cli_x\r\nTEST_ENVFILE_BOM2=表\r\n".encode("utf-8-sig"))
            issues: list = []
            try:
                load_dotenv(Path(tmp), issues=issues)
                self.assertEqual(issues, [])
                self.assertEqual(os.environ["TEST_ENVFILE_BOM"], "cli_x")
                self.assertEqual(os.environ["TEST_ENVFILE_BOM2"], "表")
            finally:
                os.environ.pop("TEST_ENVFILE_BOM", None)
                os.environ.pop("TEST_ENVFILE_BOM2", None)

    def test_missing_file_is_silently_skipped(self):
        import tempfile
        from pathlib import Path

        from xhsearch.envfile import load_dotenv

        with tempfile.TemporaryDirectory() as tmp:
            load_dotenv(Path(tmp))   # 没有 .env：不抛异常即通过


class TestDotenvParsing(unittest.TestCase):
    """SUP-009：旧解析器只做 strip('"').strip("'")，一个引号或一个井号的
    差别就会产生「看起来配好了、实际值不对」的部署，而且完全不报错。"""

    def parse(self, line):
        from xhsearch.envfile import parse_line
        return parse_line(line)

    def test_inline_comment_needs_whitespace(self):
        self.assertEqual(self.parse("KEY=value  # 说明")[:2], ("KEY", "value"))
        # 值里本来就有 # 时不能被当注释切掉——Key 里带 # 很常见
        self.assertEqual(self.parse("KEY=abc#def")[:2], ("KEY", "abc#def"))

    def test_quotes_preserve_spaces_and_hashes(self):
        self.assertEqual(self.parse('KEY="a # b"')[:2], ("KEY", "a # b"))
        self.assertEqual(self.parse("KEY='a # b'")[:2], ("KEY", "a # b"))

    def test_double_quotes_handle_escapes_single_quotes_do_not(self):
        self.assertEqual(self.parse(r'KEY="a\nb"')[1], "a\nb")
        self.assertEqual(self.parse(r"KEY='a\nb'")[1], r"a\nb")

    def test_export_prefix_is_accepted(self):
        self.assertEqual(self.parse("export KEY=value")[:2], ("KEY", "value"))

    def test_unterminated_quote_is_reported_not_guessed(self):
        name, value, problem = self.parse('KEY="未闭合')
        self.assertIsNone(name)
        self.assertIn("未配对的引号", problem)

    def test_illegal_name_is_reported(self):
        name, _, problem = self.parse("2BAD=value")
        self.assertIsNone(name)
        self.assertIn("不合法", problem)

    def test_problem_text_never_echoes_the_value(self):
        """问题会打到控制台 / 日志里，看不懂的那一行可能就是一个密钥：只说变量名，不回显值。"""
        secret = "sk-not-a-real-key-123"
        cases = {
            secret: None,                                   # 没有等号
            f'API_KEY="{secret}': "API_KEY",                # 引号没配对
            f"API_KEY='{secret}": "API_KEY",
            f'API_KEY="{secret}"{secret}': "API_KEY",       # 收尾引号后面还有内容
        }
        for line, name in cases.items():
            with self.subTest(line=line):
                parsed, _, problem = self.parse(line)
                self.assertIsNone(parsed)
                self.assertTrue(problem)
                self.assertNotIn(secret, problem)
                if name:
                    self.assertIn(name, problem)

    def test_comment_and_blank_lines_are_not_problems(self):
        for line in ("", "   ", "# 注释"):
            name, value, problem = self.parse(line)
            self.assertIsNone(name)
            self.assertEqual(problem, "")

    def test_load_collects_issues(self):
        import tempfile
        from pathlib import Path

        from xhsearch.envfile import load_dotenv

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_text("没有等号的行\nOK_KEY=1\n", encoding="utf-8")
            issues: list = []
            load_dotenv(Path(tmp), issues=issues)
            self.assertEqual(len(issues), 1)
            self.assertIn("第 1 行", issues[0])

    def test_real_callers_refuse_to_start_on_a_malformed_line(self):
        """严格解析器只有在调用方真的去看 issues 时才有意义。

        悄悄跳过一行畸形配置，产生的是一个「看起来配好了、实际值不对」的
        部署：`MAX_YUAN_PER_RUN="10`（引号没配对）被跳过，这一轮就按
        「不限金额」跑，而运维以为自己设了上限。
        """
        def fake_load(directory=None, *, issues=None):
            if issues is not None:
                issues.append('.env 第 3 行：MAX_YUAN_PER_RUN 的值有未配对的引号')

        with mock.patch.object(cli, "load_dotenv", side_effect=fake_load):
            with self.assertRaises(SystemExit):
                cli.load_env_or_exit()

    def test_clean_env_file_starts_normally(self):
        with mock.patch.object(cli, "load_dotenv", side_effect=lambda *a, **k: None):
            cli.load_env_or_exit()   # 不抛即通过


class TestEnvExampleCoversSettings(unittest.TestCase):
    """.env.example 是「所有环境变量和默认值的权威说明」（HANDOFF「先读什么」）。
    build_settings 读的开关它没写，新维护者就会以为没有这个开关
    （VISIBILITY_CHECK / HIDDEN_COMMENTS_DETAIL 曾经就漏了）。"""

    def test_every_switch_read_by_build_settings_is_documented(self):
        import inspect
        import pathlib
        import re
        source = inspect.getsource(cli.build_settings)
        names = set(re.findall(r'_(?:bool|numeric)_env\(\s*"([A-Z0-9_]+)"', source))
        self.assertIn("VISIBILITY_CHECK", names)   # 正则本身没失灵
        root = pathlib.Path(__file__).resolve().parent.parent
        text = (root / ".env.example").read_text(encoding="utf-8")
        missing = sorted(n for n in names if not re.search(rf"\b{n}=", text))
        self.assertEqual(missing, [], ".env.example 里没写这些变量")


class TestRunLock(unittest.TestCase):
    """ROB-001：两个进程同时刷同一张表 = 重复花钱 + 互相覆盖写入 + 写冲突。"""

    def test_second_acquirer_is_refused_and_told_who_holds_it(self):
        import tempfile
        from pathlib import Path

        from xhsearch import runlock

        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "run.lock")
            first = runlock.acquire("cli.py sweep", path=path)
            try:
                with self.assertRaises(runlock.Busy) as ctx:
                    runlock.acquire("cli.py queue", path=path)
                self.assertIn("cli.py sweep", str(ctx.exception))
                self.assertIsNotNone(ctx.exception.holder)
            finally:
                first.release()

    def test_normal_release_is_recorded_so_the_ttl_path_can_tell(self):
        """没有 fcntl 的平台（Windows）完全靠 released 标记判断上一任是不是
        正常收工的。不写这个标记、只看 TTL 的话，一次正常跑完的运行会把
        后面 30 分钟内的每一次调用都误挡成 Busy。"""
        import json
        import tempfile
        from pathlib import Path

        from xhsearch import runlock

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "run.lock"
            runlock.acquire("first", path=str(path)).release()
            self.assertTrue(json.loads(path.read_text())["released"])

            # 模拟没有 fcntl 的平台：正常释放过的租约必须能被立刻接管
            with mock.patch.object(runlock, "fcntl", None):
                with runlock.acquire("second", path=str(path)) as second:
                    self.assertEqual(second.info.owner, "second")

    def test_ttl_path_still_blocks_a_crashed_holder(self):
        """反面：上一任**没有**正常释放（崩了），TTL 之内仍然要挡住。"""
        import tempfile
        from pathlib import Path

        from xhsearch import runlock

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "run.lock"
            crashed = runlock.acquire("crashed", path=str(path))
            crashed._fd = -1          # 假装进程没走 release 就没了
            with mock.patch.object(runlock, "fcntl", None):
                with self.assertRaises(runlock.Busy):
                    runlock.acquire("next", path=str(path))

    def test_lock_file_open_refuses_to_follow_symlinks(self):
        """锁文件路径是可预测的，而我们随后会 ftruncate + 写它。
        跟着符号链接走 = 把「清空并覆盖任意文件」的能力交给任何能在
        这个目录里建文件的人。"""
        import os
        import tempfile
        from pathlib import Path

        from xhsearch import runlock

        if not hasattr(os, "O_NOFOLLOW"):
            self.skipTest("这个平台没有 O_NOFOLLOW")
        with tempfile.TemporaryDirectory() as tmp:
            victim = Path(tmp) / "victim.txt"
            victim.write_text("不该被清空的内容", encoding="utf-8")
            path = Path(tmp) / "run.lock"
            os.symlink(victim, path)
            with self.assertRaises(OSError):
                runlock.acquire("attacker", path=str(path))
            self.assertEqual(victim.read_text(encoding="utf-8"), "不该被清空的内容")

    def test_unsupported_flock_is_not_reported_as_contention(self):
        """有些文件系统（部分 NFS 配置、容器挂载）根本不支持 flock，会给
        ENOTSUP/ENOLCK。把它们当成 Busy 的话，CLI 会安静地跳过**每一次**
        定时运行并返回 0——一个部署可以就这样永远不刷表而没人发现。"""
        import errno
        import tempfile
        from pathlib import Path

        from xhsearch import runlock

        if runlock.fcntl is None:
            self.skipTest("这个平台没有 fcntl")
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "run.lock")
            with mock.patch.object(runlock.fcntl, "flock",
                                   side_effect=OSError(errno.ENOTSUP, "not supported")):
                with self.assertRaises(OSError) as ctx:
                    runlock.acquire("me", path=path)
            self.assertNotIsInstance(ctx.exception, runlock.Busy)
            self.assertEqual(ctx.exception.errno, errno.ENOTSUP)

    def test_real_contention_is_still_reported_as_busy(self):
        """反面：EAGAIN/EACCES 是真的「别人占着」，必须照旧报 Busy。"""
        import errno
        import tempfile
        from pathlib import Path

        from xhsearch import runlock

        if runlock.fcntl is None:
            self.skipTest("这个平台没有 fcntl")
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "run.lock")
            for code in (errno.EAGAIN, errno.EACCES):
                with self.subTest(code=code):
                    with mock.patch.object(runlock.fcntl, "flock",
                                           side_effect=OSError(code, "locked")):
                        with self.assertRaises(runlock.Busy):
                            runlock.acquire("me", path=path)

    def test_default_path_is_a_private_per_user_directory(self):
        """默认不能是 /tmp 里一个所有人都能预测、都能抢先建立的固定文件名。"""
        import os

        from xhsearch import runlock

        default = runlock.default_path()
        self.assertTrue(default.endswith("run.lock"))
        if hasattr(os, "getuid"):
            self.assertIn(str(os.getuid()), default)

    def test_released_lease_can_be_taken_again_with_a_higher_token(self):
        import tempfile
        from pathlib import Path

        from xhsearch import runlock

        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "run.lock")
            with runlock.acquire("first", path=path) as first:
                first_token = first.token
            with runlock.acquire("second", path=path) as second:
                # fencing token 单调递增：一个「以为自己还持有租约」的僵尸
                # 进程拿着旧 token，凭它可以在日志里被认出来
                self.assertGreater(second.token, first_token)


class TestOptionsFromMeta(unittest.TestCase):
    """None = 查不到别过滤；[] = 不是选择列全拦。写反任何一个分支，
    要么未建选项写进表（整批回滚），要么机器值全部静默丢失。"""

    def test_unreadable_meta_means_no_filter(self):
        self.assertIsNone(cli._options_from_meta(None, "流量状态"))

    def test_missing_column_means_no_filter(self):
        self.assertIsNone(cli._options_from_meta({}, "流量状态"))

    def test_non_select_column_blocks_everything(self):
        meta = {"流量状态": {"type": 1, "ui_type": "Text", "options": None}}
        self.assertEqual(cli._options_from_meta(meta, "流量状态"), [])

    def test_select_column_returns_its_options(self):
        meta = {"流量状态": {"type": 4, "ui_type": "MultiSelect", "options": ["爆贴"]}}
        self.assertEqual(cli._options_from_meta(meta, "流量状态"), ["爆贴"])


class TestDoctorSampleRead(unittest.TestCase):
    """体检第③步「试读一行」只能问表里真有的列。

    按名字请求一个还没建的列，飞书会让整个 search 报 1254045、一行都读不到。
    那时第③步会用一句原始 API 错误盖住第②步已经说清楚的「缺哪几列」——
    「少建了一列」被显示成「读不了表」，而两者的处置完全不同。
    真正在跑的读侧（load_rows）本来就按表里实际存在的列过滤，这里对齐它。
    """

    class _Table:
        def __init__(self, meta):
            self._meta = meta
            self.requested = None

        def token(self):
            return "t"

        def fields_meta(self):
            return self._meta

        def search(self, field_names, *, filter_spec=None, max_records=None):
            self.requested = list(field_names)
            missing = [c for c in field_names if c not in self._meta]
            if missing:
                raise RuntimeError(f"1254045 FieldNameNotFound: {missing}")
            return []

    def test_a_missing_column_does_not_break_the_sample_read(self):
        settings = Settings()
        f = settings.fields
        meta = {name: {"type": allowed[0], "ui_type": "",
                       "options": list(options or []) if allowed[0] in (3, 4) else None}
                for name, allowed, _l, options, _n in cli._expected_schema(settings)}
        meta.pop(f.surge_time)          # 老表还没建「起量时间」
        table = self._Table(meta)
        with mock.patch("sys.stdout", new=io.StringIO()) as out:
            cli._doctor_table(settings, table)
        self.assertNotIn(f.surge_time, table.requested or [])
        text = out.getvalue()
        self.assertNotIn("1254045", text, "试读把「缺一列」报成了读表失败")
        # 缺列本身仍要被第②步如实点名，只是不该由第③步用 API 错误来报
        self.assertIn(f.surge_time, text)


class TestSchemaProblems(unittest.TestCase):
    """doctor 的判定逻辑本体：喂典型翻车样本，核对报没报、报得对不对。"""

    def setUp(self):
        self.settings = Settings()
        self.f = self.settings.fields

    def _healthy_meta(self) -> dict:
        meta = {}
        for name, allowed, _label, options, _note in cli._expected_schema(self.settings):
            field_type = allowed[0]
            meta[name] = {
                "type": field_type,
                "ui_type": "",
                "options": list(options or []) if field_type in (3, 4) else None,
            }
        # 截图读数四列每张表都必须有（见 xhsearch/readout.py）。
        for column in readout.COLUMNS:
            meta[column.name] = {"type": column.type_code, "ui_type": "", "options": None}
        for name, _hint in schema.MAINTENANCE_COLUMNS:
            meta[name] = {"type": 4, "ui_type": "", "options": []}
        for column in (*schema.BUSINESS_COLUMNS, *schema.BOOST_COLUMNS):
            meta[column.name] = {"type": column.type_code, "ui_type": "",
                                 "options": list(column.options) if column.type_code in (3, 4) else None}
        return meta

    def test_healthy_table_has_no_problems(self):
        self.assertEqual(cli._schema_problems(self.settings, self._healthy_meta()), [])

    def test_doctor_reminds_about_missing_screenshot_columns(self):
        """这四列每张表都要有，doctor 也得报——但它们不拦巡查，文案要说清。"""
        meta = self._healthy_meta()
        del meta["数据整理"], meta["曝光量"]
        problems = cli._schema_problems(self.settings, meta)
        self.assertEqual(len(problems), 1)
        self.assertIn("数据整理、曝光量", problems[0])
        self.assertIn("巡查不受影响", problems[0])

    def test_multiselect_comment_status_is_flagged(self):
        """评论状态现在是单选覆盖写入：建成多选（旧口径的类型）要被点名。"""
        meta = self._healthy_meta()
        meta[self.f.comment_status]["type"] = 4
        problems = cli._schema_problems(self.settings, meta)
        self.assertTrue(any(self.f.comment_status in p and "类型" in p for p in problems))

    def test_system_modified_time_is_flagged(self):
        """「最近检查时间」建成系统的「最后更新时间」类型：机器写不进去，
        且任何编辑都会刷新它——doctor 必须点名。"""
        meta = self._healthy_meta()
        meta[self.f.last_updated] = {"type": 1002, "ui_type": "ModifiedTime",
                                     "options": None}
        problems = cli._schema_problems(self.settings, meta)
        self.assertTrue(any(self.f.last_updated in p for p in problems))

    def test_missing_machine_option_wording_depends_on_filtering(self):
        """流量状态走 merge 过滤，缺选项=安全跳过；巡查状态是直写，
        缺选项=可能整行写回失败。两种后果的文案必须如实区分。"""
        meta = self._healthy_meta()
        meta[self.f.traffic_status]["options"].remove("大爆")
        meta[self.f.refresh_status]["options"].remove("跳过")
        problems = cli._schema_problems(self.settings, meta)
        traffic = next(p for p in problems if self.f.traffic_status in p)
        status = next(p for p in problems if self.f.refresh_status in p)
        self.assertIn("跳过（不会误写", traffic)
        self.assertIn("写回失败", status)

    def test_select_without_options_key_still_reports_missing(self):
        """类型已确认是多选、但 API 没带 options 键（零选项的另一种形态）：
        必须按空清单报缺选项，不能当成非选择列放行——运行时会全拦。"""
        meta = self._healthy_meta()
        meta[self.f.comment_status]["options"] = None
        problems = cli._schema_problems(self.settings, meta)
        self.assertTrue(any(self.f.comment_status in p and "缺这些选项" in p
                            for p in problems))

    def test_exotic_number_subtype_is_flagged(self):
        """评分字段和普通数字共用类型码 2，但封顶 5 星——光看类型码抓不到。"""
        meta = self._healthy_meta()
        meta[self.f.comment_count]["ui_type"] = "Rating"
        problems = cli._schema_problems(self.settings, meta)
        self.assertTrue(any(self.f.comment_count in p and "评分" in p for p in problems))

    def test_missing_required_column_is_called_out_separately(self):
        meta = self._healthy_meta()
        del meta[self.f.link]
        del meta[self.f.comment_digest]
        problems = cli._schema_problems(self.settings, meta)
        self.assertTrue(any("必备列" in p and self.f.link in p for p in problems))
        self.assertTrue(any("自动跳过" in p and self.f.comment_digest in p for p in problems))

    def test_missing_timestamp_column_is_required(self):
        """「最近检查时间」缺失时 sweep 会失控全表重刷——必须按必备列报，
        不能混进「会被自动跳过」的机器列清单里轻描淡写。"""
        meta = self._healthy_meta()
        del meta[self.f.last_updated]
        problems = cli._schema_problems(self.settings, meta)
        self.assertTrue(any("必备列" in p and self.f.last_updated in p for p in problems))


class TestSchedulingBlockers(unittest.TestCase):
    """`最近检查时间` / `排队刷新` 写不进去会**循环烧钱**：刷过的行下一轮
    还是判到期，每一轮重新付费刷同一批，而进程一路返回 0。别的机器列
    建错只是少一列数据，这两列建错是无底洞——必须在花钱之前拦。"""

    def setUp(self):
        self.settings = Settings()
        self.f = self.settings.fields

    def _meta(self, **overrides) -> dict:
        meta = {}
        for name, allowed, _l, options, _n in cli._expected_schema(self.settings):
            t = overrides.get(name, allowed[0])
            meta[name] = {"type": t, "ui_type": "",
                          "options": list(options or []) if t in (3, 4) else None}
        return meta

    def test_a_healthy_table_blocks_nothing(self):
        self.assertEqual(cli._scheduling_blockers(self.settings, self._meta()), [])

    def test_last_updated_built_as_text_is_a_blocker(self):
        blockers = cli._scheduling_blockers(
            self.settings, self._meta(**{self.f.last_updated: 1}))
        self.assertEqual(len(blockers), 1)
        self.assertIn(self.f.last_updated, blockers[0])
        self.assertIn("文本", blockers[0])       # 现在是什么
        self.assertIn("日期", blockers[0])       # 应该是什么

    def test_queued_built_as_text_is_a_blocker(self):
        blockers = cli._scheduling_blockers(
            self.settings, self._meta(**{self.f.queued: 1}))
        self.assertEqual(len(blockers), 1)
        self.assertIn(self.f.queued, blockers[0])

    def test_a_missing_column_is_not_this_guards_business(self):
        """缺列另有护栏（而且缺 `最近检查时间` 时 sweep 本来就拒跑）。
        两道闸各管各的，别互相顶替。"""
        meta = self._meta()
        del meta[self.f.last_updated]
        self.assertEqual(cli._scheduling_blockers(self.settings, meta), [])

    def test_other_mistyped_columns_do_not_block_the_run(self):
        """「流量状态」建错只是这一列落不下来，不该拦下整轮巡查——
        拦得过宽和拦不住一样糟。"""
        self.assertEqual(
            cli._scheduling_blockers(self.settings,
                                     self._meta(**{self.f.traffic_status: 3})),
            [])


class TestMistypedWarning(unittest.TestCase):
    """写回时按类型摘掉的列，得让运营不看代码就知道该去改什么。
    只说「跳过了 1 列」等于让人回头再体检一遍——而钱已经花了。"""

    def setUp(self):
        self.settings = Settings()
        self.f = self.settings.fields

    def test_it_names_the_column_the_actual_type_and_the_wanted_type(self):
        meta = {self.f.traffic_status: {"type": 3, "ui_type": "", "options": []}}
        text = cli._mistyped_warning({self.f.traffic_status}, meta,
                                     self.settings, "XIWU_phase1")
        self.assertIn(self.f.traffic_status, text)
        self.assertIn("单选", text)      # 现在建成了什么
        self.assertIn("多选", text)      # 应该是什么
        self.assertIn("doctor --table XIWU_phase1", text)

    def test_it_survives_a_column_missing_from_the_meta(self):
        text = cli._mistyped_warning({self.f.traffic_status}, None, self.settings)
        self.assertIn(self.f.traffic_status, text)
        self.assertIn("doctor", text)
        self.assertNotIn("--table", text)   # 没表名就别编一个

    def _run_write_back(self, meta) -> int:
        """把一份 meta 喂给写回，拿到退出码。"""
        f = self.f

        class _Outcome:
            tag_plan = None
            blue_word_plan = None
            record_id = "rec1"
            checked_at = None
            fields = {f.refresh_status: "正常", f.last_updated: 1787313600000,
                      f.queued: False, f.traffic_status: ["大爆"]}

        class _Report:
            fatal = False
            outcomes = [_Outcome()]

            def summary(self):
                return ""

            def checked_span(self, display, *, skip=()):
                return ""

        class _Table:
            def batch_get(self, ids):
                return [{"record_id": i, "fields": {}} for i in ids]

            def batch_update(self, updates, errors=None):
                return len(updates)

        with mock.patch("builtins.print"):
            return cli._write_back_table(_Table(), _Report(), meta, self.settings, "表A")

    def _meta(self, **overrides) -> dict:
        meta = {}
        for name, allowed, _l, options, _n in cli._expected_schema(self.settings):
            t = overrides.get(name, allowed[0])
            meta[name] = {"type": t, "ui_type": "",
                          "options": list(options or []) if t in (3, 4) else None}
        return meta

    def test_a_dropped_column_does_not_exit_green(self):
        """钱花了、那一列没落表，而且不改配置每一轮都会这样。
        让 cron 和 Actions 显示绿色的成功等于把它藏起来。"""
        self.assertEqual(self._run_write_back(self._meta()), 0)
        self.assertEqual(
            self._run_write_back(self._meta(**{self.f.traffic_status: 3})), 1)


class TestSpendCapIsLoudWhenAbsent(unittest.TestCase):
    """没设金额上限时，以前**一个字都不打**。

    `Budget.describe()` 在什么都没设时返回「无上限」，而收尾那行只在
    `!= "无上限"` 时才打印——于是唯一真正能兜住「全表被误勾」「最近检查
    时间列被清空」「上游故障每轮重刷」这三类事故的闸门，没设时是最安静的。
    """

    def test_describe_still_says_unbounded(self):
        from xhsearch.config import Budget
        self.assertEqual(Budget().describe(), "无上限")

    def test_doctor_has_a_budget_section(self):
        import inspect
        source = inspect.getsource(cli.cmd_doctor)
        self.assertIn("MAX_YUAN_PER_RUN", source)
        self.assertIn("没有上界", source)

    def test_a_paid_run_warns_before_spending(self):
        import inspect
        source = inspect.getsource(cli._run_locked)
        head = source[:source.index("for index, (label, table)")]
        self.assertIn("没有金额上界", head,
                      "警告必须在开跑之前打，事后说没有意义")


class TestEveryExitPathReportsTheRunEnd(unittest.TestCase):
    """面板靠「有 run_start 没有 run_end」认出被容器杀掉的那些轮。

    所以每一条**正常**退出路径都必须发 run_end。漏一条，那一轮在看板上
    就长得和「跑到一半被回收」一模一样——一个假的故障信号比没有信号更糟。
    这里按 AST 检查，因为这类遗漏都是「新加了一个 return 忘了改」，
    靠人看 diff 挡不住。
    """

    def _run_locked_ast(self):
        import ast
        import inspect
        tree = ast.parse(inspect.getsource(cli))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_run_locked":
                return node
        self.fail("找不到 cli._run_locked")

    def _returns_in(self, node):
        """_run_locked 自己的 return，不含嵌套函数（_finish 自己那条不算）。"""
        import ast
        found = []
        stack = list(node.body)
        while stack:
            item = stack.pop()
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if isinstance(item, ast.Return):
                found.append(item)
            for child in ast.iter_child_nodes(item):
                stack.append(child)
        return found

    def test_every_return_goes_through_finish(self):
        import ast
        for node in self._returns_in(self._run_locked_ast()):
            self.assertIsInstance(
                node.value, ast.Call,
                f"cli.py 第 {node.lineno} 行的 return 不是 _finish(...)")
            self.assertEqual(
                getattr(node.value.func, "id", None), "_finish",
                f"cli.py 第 {node.lineno} 行的 return 绕开了 _finish，"
                "这一轮不会发 run_end，看板会把它当成被杀掉的轮子")

    def test_the_raise_path_also_reports(self):
        """刷新阶段炸了也要发一条（带错误类型），否则一次 Python 异常
        和一次 SIGKILL 在看板上分不出来。"""
        import inspect
        source = inspect.getsource(cli._run_locked)
        head, _, tail = source.partition("except BaseException:")
        self.assertTrue(tail, "_run_locked 里的 BaseException 兜底不见了")
        self.assertIn("_finish(1, error=", tail)

    def test_run_start_is_emitted_before_any_table_runs(self):
        import inspect
        source = inspect.getsource(cli._run_locked)
        self.assertIn("EVENT_RUN_START", source)
        self.assertLess(source.index("EVENT_RUN_START"),
                        source.index("for index, (label, table) in enumerate(tables)"),
                        "run_start 要在开跑之前发")


class TestReportedSpanOnlyCoversRowsThatLanded(unittest.TestCase):
    """「已写回 N 行，本轮『最近检查时间』= …」那一行只能报**真的落表**的时刻。

    报一个表里不存在的时刻，就是这次要修的「日志和表对不上」本身。
    """

    def setUp(self):
        self.settings = Settings()
        self.f = self.settings.fields
        self.stamp = datetime(2026, 8, 26, 0, 7, 14, tzinfo=timezone.utc)

    def _report(self):
        report = runner.RunReport()
        for index in range(2):
            report.outcomes.append(runner.Outcome(
                f"rec{index}", runner.STATUS_OK,
                {self.f.refresh_status: "正常",
                 self.f.last_updated: int(self.stamp.timestamp() * 1000)},
                checked_at=self.stamp + timedelta(minutes=index),
            ))
        return report

    def _write_back(self, meta, *, row_error=None):
        settings = self.settings

        class _Table:
            def batch_get(self, ids):
                return [{"record_id": i, "fields": {}} for i in ids]

            def batch_update(self, updates, errors=None):
                if row_error is not None and errors is not None:
                    errors.append(
                        (row_error, feishu.FeishuError(1254005, "record_id 不存在")))
                    return len(updates) - 1
                return len(updates)

        printed = []
        with mock.patch("builtins.print", side_effect=lambda *a, **k: printed.append(
                " ".join(str(x) for x in a))):
            cli._write_back_table(_Table(), self._report(), meta, settings, "表A")
        return "\n".join(printed)

    def _meta(self, **overrides):
        meta = {}
        for name, allowed, _l, options, _n in cli._expected_schema(self.settings):
            t = overrides.get(name, allowed[0])
            meta[name] = {"type": t, "ui_type": "",
                          "options": list(options or []) if t in (3, 4) else None}
        return meta

    def test_all_rows_landed_reports_the_full_span(self):
        out = self._write_back(self._meta())
        self.assertIn("2026-08-26 08:07:14 +08", out)
        self.assertIn("08:08:14", out)

    def test_a_row_that_failed_to_write_is_excluded(self):
        """rec1 没写进去 → 跨度不能把它的时刻当成终点。"""
        out = self._write_back(self._meta(), row_error="rec1")
        self.assertIn("2026-08-26 08:07:14 +08", out)
        self.assertNotIn("08:08:14", out)

    def test_the_span_is_omitted_when_the_timestamp_column_itself_was_blocked(self):
        """「最近检查时间」整列被挡下来（列没建 / 类型建错）= 一行都没盖上。"""
        without_column = self._meta()
        del without_column[self.f.last_updated]
        self.assertNotIn("最近检查时间」=", self._write_back(without_column))
        mistyped = self._meta(**{self.f.last_updated: 1})   # 建成了文本
        self.assertNotIn("最近检查时间」=", self._write_back(mistyped))


if __name__ == "__main__":
    unittest.main()


class TestFirstRunCap(unittest.TestCase):
    """整张表一个「最近检查时间」都没有 = 全新表，或者刚把那一列建出来。
    两种情况下每一行都判到期，一轮就是全表付费。

    这个闸和 MAX_RECORDS_PER_RUN 不是一回事：那个是整次运行共享的，
    这个是**单张新表**的，防的是「一张 800 行的表刚入册就吃掉整轮预算」。
    """

    def test_the_cap_is_read_from_the_environment(self):
        import inspect
        source = inspect.getsource(cli._refresh_table)
        self.assertIn("FIRST_RUN_MAX_RECORDS", source)

    def test_it_only_fires_when_every_row_is_unchecked(self):
        """有一行刷过就说明这张表已经在跑了，不该再当新表限流。"""
        import inspect
        source = inspect.getsource(cli._refresh_table)
        self.assertIn("all(r.last_updated_ms is None for r in row_list)", source)

    def test_zero_disables_it(self):
        import inspect
        source = inspect.getsource(cli._refresh_table)
        self.assertIn("if (first_run_cap and", source,
                      "0 要能关掉这个闸，否则没法一次刷完")

    def test_the_default_is_fifty_and_the_docs_agree(self):
        """默认值是运营看得见的行为（新表勾一批只刷这么多就「停」了），
        改了却忘了改文档，下次排查就得从代码里翻。"""
        import inspect
        import pathlib
        source = inspect.getsource(cli._refresh_table)
        self.assertIn('"FIRST_RUN_MAX_RECORDS", int, 50', source)
        root = pathlib.Path(__file__).resolve().parent.parent
        for name in (".env.example", "docs/部署.md", "docs/面板.md"):
            text = (root / name).read_text(encoding="utf-8")
            self.assertNotIn("FIRST_RUN_MAX_RECORDS=20", text, name)
            self.assertNotIn("默认 20", text, f"{name} 还写着旧的默认值")


class TestBlindRowsAreCounted(unittest.TestCase):
    """帖龄算不出来的行不巡查——它们安静地停着、表里一点痕迹都没有，
    只有把它数出来才有人去补那一格。

    （以前是按最快档一直刷、永不归档；再以前 `is_due` 对这种行无条件返回
    True，每一轮 cron 都重刷一次。）
    """

    NOW = datetime(2026, 8, 21, 12, 0, tzinfo=timezone.utc)

    class _Table:
        def __init__(self, meta, records):
            self._meta, self._records = meta, records

        def fields_meta(self):
            return self._meta

        def search(self, field_names, *, filter_spec=None, max_records=None):
            return self._records

    def _meta(self, settings, *, drop=()):
        return {name: {"type": next(iter(allowed)), "options": []}
                for name, allowed, _label, _opts, _note in cli._expected_schema(settings)
                if name not in drop}

    def _run(self, *, drop=(), publish=True):
        from xhsearch.config import Settings
        settings = Settings()
        f = settings.fields
        cells = {f.link: "https://www.xiaohongshu.com/explore/" + "a" * 24}
        if publish:
            cells[f.publish_time] = int(
                (self.NOW - timedelta(days=1)).timestamp() * 1000)
        table = self._Table(self._meta(settings, drop=drop),
                            [{"record_id": "rec1", "fields": cells}])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli._refresh_table("estimate", None, settings, {}, table, self.NOW)
        return out.getvalue()

    def test_a_row_without_a_publish_time_is_reported(self):
        said = self._run(publish=False)
        self.assertIn("有 1 行的「发布时间」是空的", said)
        self.assertIn("不巡查", said)
        self.assertIn("补上，下一轮就开始查", said)

    def test_it_is_reported_even_when_nothing_else_is_due(self):
        """整张表都是这种行时，「没有需要刷新的行」会提前返回——
        提示必须赶在那之前说，那正是最该说的时候。"""
        said = self._run(publish=False)
        self.assertIn("没有需要刷新的行", said)
        self.assertLess(said.index("是空的"), said.index("没有需要刷新的行"))

    def test_a_normal_row_says_nothing(self):
        self.assertNotIn("是空的", self._run())

    def test_a_missing_publish_column_is_reported_before_anything_else(self):
        """整列不存在 = 全表帖龄未知。不拒跑（那等于整张表停止监控），
        但这笔账要在日志里说清楚。"""
        from xhsearch.config import Settings
        said = self._run(drop=(Settings().fields.publish_time,))
        self.assertIn("表里没有「发布时间」列", said)
        self.assertIn("一行都不会巡查", said)


class TestEstimateSaysUnknownNotZero(unittest.TestCase):
    """缺「最近检查时间」列时 load_rows 直接 return []，
    于是 estimate 报「¥0.00」——而真相是算不出来。"""

    def test_the_guard_returns_none_not_zero(self):
        import inspect
        source = inspect.getsource(cli._refresh_table)
        guard = source[source.index("分层刷新没有依据"):]
        self.assertIn("return 1, found, 0, None, None", guard,
                      "花费要返回 None（未知），不是 0.0")

    def test_the_total_line_counts_the_unestimatable_tables(self):
        import inspect
        source = inspect.getsource(cli._run_locked)
        self.assertIn("unknown_cost", source)
        self.assertIn("无法估算", source)


class TestDisabledTablesAreRecordedForThePanel(unittest.TestCase):
    """停用的表是从面板上整体消失的。不把名字带过去，「停用了」和「读不到了」
    在页面上长得一模一样。清单和 _REGISTRY_ROWS 同一处更新、同一处清空。"""

    def _entry(self, label, table_id, enabled):
        from xhsearch import registry as registry_mod
        return registry_mod.Entry(record_id="r-" + table_id, label=label,
                                  target="bascnA:" + table_id, enabled=enabled,
                                  app_token="bascnA", table_id=table_id)

    def test_disabled_labels_are_kept_next_to_the_usable_rows(self):
        import os
        from xhsearch import registry as registry_mod
        entries = [self._entry("在管", "tblON", True),
                   self._entry("停了", "tblOFF", False)]
        with mock.patch.dict(os.environ, {"FEISHU_REGISTRY": "bascnREG:tblREG"}), \
             mock.patch.object(registry_mod, "read", return_value=entries):
            targets = cli._entries_or_raise("cli_x", "s")
        self.assertEqual([t.table_id for t in targets], ["tblON"])
        self.assertEqual(cli._REGISTRY_DISABLED, ["停了"])
        self.assertEqual(set(cli._REGISTRY_ROWS), {"tblON"})

    def test_falling_back_to_the_env_list_clears_the_disabled_names(self):
        """读不到注册表、退回 FEISHU_TABLES 时，「谁停用了」也一起不知道了——
        留着上一趟的名字会让页面拿旧事实说话。"""
        import os
        from xhsearch import registry as registry_mod
        cli._REGISTRY_DISABLED[:] = ["上一趟留下的"]
        env = {"FEISHU_REGISTRY": "bascnREG:tblREG", "FEISHU_TABLES": "甲=bascnA:tblON"}
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(registry_mod, "read", side_effect=RuntimeError("网络挂了")), \
             mock.patch("sys.stdout", new=io.StringIO()):
            cli._entries_or_raise("cli_x", "s")
        self.assertEqual(cli._REGISTRY_DISABLED, [])


class TestEvalUnready(unittest.TestCase):
    """「评估中」增长判据要的两列：都在、类型都对才判；否则说清楚原因。"""

    def setUp(self):
        self.settings = Settings()
        f = self.settings.fields
        self.meta = {f.eval_baseline_count: {"type": 2}, f.eval_baseline_time: {"type": 5}}

    def _reason(self, meta):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            reason = cli._eval_unready(self.settings, meta)
        return reason, out.getvalue()

    def test_both_columns_ready(self):
        self.assertEqual(self._reason(self.meta), ("", ""))

    def test_missing_columns_are_named(self):
        reason, printed = self._reason({})
        self.assertEqual(reason, "表里没建「评估基线评论数」、「评估基线时间」")
        self.assertIn("补齐缺的列", printed)

    def test_wrong_type_is_named(self):
        self.meta[self.settings.fields.eval_baseline_time] = {"type": 1}
        reason, _ = self._reason(self.meta)
        self.assertEqual(reason, "「评估基线时间」不是日期列")


class TestReadKeep(unittest.TestCase):
    """cron 每轮读一次「老帖继续查」名单（需求方 2026-12-07 提的）。全是编的数据。"""

    KEY_A = "xhs:" + "a" * 24

    class _Store:
        def __init__(self, text=None, error=None):
            self.text, self.error, self.reads = text, error, 0

        def read_one(self, key):
            self.reads += 1
            if self.error:
                raise self.error
            return self.text

    def _read(self, **kwargs):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            book = cli._read_keep(**kwargs)
        return book, out.getvalue()

    def test_no_registry_is_empty_and_silent(self):
        import os
        with mock.patch.dict(os.environ, {"FEISHU_REGISTRY": ""}):
            book, said = self._read()
        self.assertFalse(book)
        self.assertEqual((book.error, said), ("", ""))

    def test_a_failed_read_checks_nothing_extra_and_says_so(self):
        from xhsearch import feishu
        store = self._Store(error=feishu.FeishuError(-1, "网络挂了"))
        book, said = self._read(store=store)
        self.assertFalse(book)
        self.assertIn("FeishuError", book.error)
        self.assertIn("读不到「老帖继续查」名单", said)
        self.assertIn("一篇都不查", said)
        quiet, nothing = self._read(store=store, quiet=True)
        self.assertTrue(quiet.error)
        self.assertEqual(nothing, "")

    def test_counts_over_cap_and_malformed_entries(self):
        import json
        value = {f"xhs:{i:024d}": {"at": i, "aka": []} for i in range(22)}
        value["row:recX"] = {"at": 1, "aka": []}
        book, said = self._read(store=self._Store(json.dumps(value)))
        self.assertEqual(len(book.entries), 20)
        self.assertIn("老帖继续查：名单上 20 篇（上限 20）", said)
        self.assertIn("超出上限 2 篇没算", said)
        self.assertIn("1 条坏了没认", said)

    def test_sweep_reads_once_and_every_table_gets_the_same_list(self):
        from types import SimpleNamespace
        from xhsearch import keep
        book = keep.parse('{"%s": {"at": 1, "aka": []}}' % self.KEY_A)
        tables = [("甲", SimpleNamespace(table_id="tblA")), ("乙", SimpleNamespace(table_id="tblB"))]
        for mode, reads in (("sweep", 1), ("estimate", 1), ("queue", 0)):
            seen = []

            def refreshed(*args, **kwargs):
                seen.append(kwargs.get("kept"))
                return 0, set(), 0, 0.0, None

            with self.subTest(mode=mode), \
                    mock.patch.object(cli, "_tables", return_value=tables), \
                    mock.patch.object(cli, "_daily_journal", return_value=None), \
                    mock.patch.object(cli, "_install_stop_handlers"), \
                    mock.patch.object(cli, "_event_sink", return_value=(None, "")), \
                    mock.patch.object(cli, "_read_keep", return_value=book) as read, \
                    mock.patch.object(cli, "_refresh_table", side_effect=refreshed), \
                    contextlib.redirect_stdout(io.StringIO()):
                cli._run_locked(mode, None, None, cli.Settings(), {"tikhub": "fake"})
            self.assertEqual(read.call_count, reads)
            expected = book if reads else None
            self.assertEqual(len(seen), 2)
            self.assertTrue(all(k is expected for k in seen), mode)

    def test_estimate_says_search_daily_and_multipage_are_not_in_the_total(self):
        """estimate 的合计只算巡查；日检、评论多翻页各按自己的月上限封顶，要说一句不在此数内。
        单表（--table）没有合计行也要说；sweep 不说。"""
        from types import SimpleNamespace
        tables = [("甲", SimpleNamespace(table_id="tblA")), ("乙", SimpleNamespace(table_id="tblB"))]
        for mode, picked, said in (("estimate", tables, True), ("estimate", tables[:1], True),
                                   ("sweep", tables, False)):
            out = io.StringIO()
            with self.subTest(mode=mode, tables=len(picked)), \
                    mock.patch.object(cli, "_tables", return_value=picked), \
                    mock.patch.object(cli, "_daily_journal", return_value=None), \
                    mock.patch.object(cli, "_install_stop_handlers"), \
                    mock.patch.object(cli, "_event_sink", return_value=(None, "")), \
                    mock.patch.object(cli, "_read_keep", return_value=None), \
                    mock.patch.object(cli, "_search_daily", return_value=None), \
                    mock.patch.object(cli, "_refresh_table",
                                      return_value=(0, set(), 3, (0.5 if mode == "estimate" else 0.0),
                                                    None)), \
                    contextlib.redirect_stdout(out):
                cli._run_locked(mode, None, None, cli.Settings(), {"tikhub": "fake"})
            text = out.getvalue()
            self.assertEqual(cli.ESTIMATE_EXTRAS in text, said, text)
            if said:
                self.assertIn("各按自己的月上限封顶，不在此数内", text)
                self.assertNotIn("¥", cli.ESTIMATE_EXTRAS, "公开日志里不打上限金额")

    def test_serve_hands_the_list_to_every_collect(self):
        """钉住 cmd_serve 的形状：produce 里的 panel.collect 必须带 kept=_read_keep(quiet=True, …)。
        少了它，面板上的名单是空的、名单上的老帖显示成「老帖·不自动查」、日报不报，
        cron 那头却照样在查、在花钱。"""
        import ast
        import inspect
        tree = ast.parse(inspect.getsource(cli.cmd_serve).strip())
        produce = next(n for n in ast.walk(tree)
                       if isinstance(n, ast.FunctionDef) and n.name == "produce")
        collect = next(n for n in ast.walk(produce)
                       if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                       and n.func.attr == "collect" and isinstance(n.func.value, ast.Name)
                       and n.func.value.id == "panel")
        kept = next((k.value for k in collect.keywords if k.arg == "kept"), None)
        self.assertIsNotNone(kept, "panel.collect 没带 kept=")
        reads = [n for n in ast.walk(kept) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Name) and n.func.id == "_read_keep"]
        self.assertEqual(len(reads), 1, "kept= 得是现读的那一份")
        quiet = {k.arg: k.value for k in reads[0].keywords}.get("quiet")
        self.assertTrue(isinstance(quiet, ast.Constant) and quiet.value is True,
                        "面板每分钟取一次数，得 quiet=True")


class TestKeptRowsAreReported(unittest.TestCase):
    """名单上的老帖在 estimate / sweep 的日志里有数。"""

    NOW = datetime(2026, 8, 21, 12, 0, tzinfo=timezone.utc)

    def _records(self, settings):
        f = settings.fields
        published = int((self.NOW - timedelta(days=40)).timestamp() * 1000)

        def cells(note, hours):
            return {f.link: "https://www.xiaohongshu.com/explore/" + note * 24,
                    f.publish_time: published, f.monitoring: True,
                    f.last_updated: int((self.NOW - timedelta(hours=hours)).timestamp() * 1000)}
        return [{"record_id": "recA", "fields": cells("a", 80)},
                {"record_id": "recB", "fields": cells("b", 10)},
                {"record_id": "recC", "fields": cells("c", 80)}]

    def test_per_table_line_and_waste_report(self):
        import json
        from xhsearch import keep
        from xhsearch.config import Settings
        settings = Settings()
        book = keep.parse(json.dumps({"xhs:" + "a" * 24: {"at": 1, "aka": []},
                                      "xhs:" + "b" * 24: {"at": 2, "aka": []}}))
        table = TestBlindRowsAreCounted._Table(
            TestBlindRowsAreCounted._meta(None, settings), self._records(settings))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli._refresh_table("estimate", None, settings, {}, table, self.NOW, kept=book)
        said = out.getvalue()
        self.assertIn("老帖继续查：这张表 2 行（满 30 天后每 72 小时查），这一轮到期 1 行", said)
        self.assertIn("满 30 天还在「老帖继续查」名单上：2 行（照最后一档每 72 小时查", said)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli._refresh_table("estimate", None, settings, {}, table, self.NOW)
        self.assertNotIn("这张表", out.getvalue())


class TestStopHandlerDoesNotPrint(unittest.TestCase):
    """ROB-009 的信号处理器只置标志位。那一行提示不走 print：主线程正在 print 时
    信号打进来，再进同一个 BufferedWriter 会抛 RuntimeError（reentrant call），
    从任意位置冒进主线程——正好可能是刷新或写回的半路。"""

    def setUp(self):
        import signal
        previous = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
        self.addCleanup(lambda: [signal.signal(s, h) for s, h in previous.items()])
        self.addCleanup(cli._SIGNALLED.clear)

    def test_handler_sets_both_flags_without_print(self):
        import signal
        import threading
        stop = threading.Event()
        cli._install_stop_handlers(stop)
        handler = signal.getsignal(signal.SIGTERM)
        with mock.patch("builtins.print", side_effect=AssertionError("信号处理器里不该 print")), \
                mock.patch.object(cli.os, "write") as write:
            handler(signal.SIGTERM, None)
            handler(signal.SIGTERM, None)       # 第二次只置位，不再重复提示
        self.assertTrue(stop.is_set())
        self.assertTrue(cli._SIGNALLED.is_set())
        self.assertEqual(write.call_count, 1)
        fd, data = write.call_args.args
        self.assertEqual(fd, 2)
        self.assertIn("收到 SIGTERM", data.decode("utf-8"))

    def test_a_closed_stderr_does_not_raise_into_the_main_thread(self):
        import signal
        import threading
        stop = threading.Event()
        cli._install_stop_handlers(stop)
        with mock.patch.object(cli.os, "write", side_effect=OSError("bad fd")):
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
        self.assertTrue(stop.is_set())
