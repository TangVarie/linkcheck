"""监控面板的单测。全部离线，不起真服务、不发任何请求。

这个文件里最重要的不是「功能对不对」，是**几条不变量**：
面板不发付费请求、不写业务表、不把密钥或个人信息漏到前端、
口令没配就拒绝启动。那几条一旦破了，破法都是安静的。
"""

import json
import re
import threading
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest import mock

from xhsearch import balance as balance_mod
from xhsearch import (channels, feishu, negatives, panel, panel_view, providers,
                      railway, summary, transport)
from xhsearch.config import Settings

UTC = timezone.utc
NOW = datetime(2026, 8, 26, 12, 0, tzinfo=UTC)
GOOD_PASSWORD = "a-very-long-passphrase"
# 「已解决」记录里的时间戳：和 NOW 同一刻（毫秒），在保留期里。
TS = int(NOW.timestamp() * 1000)


def config(**kwargs):
    base = dict(password=GOOD_PASSWORD, secret=b"secret-bytes", port=8080)
    base.update(kwargs)
    return panel.PanelConfig(**base)


class FakeTable:
    """只实现面板真正会调的两个方法。多一个都不给——
    面板要是哪天开始调别的东西，这里会直接 AttributeError。"""

    def __init__(self, meta, records, *, app_token="bascnAAA", table_id="tblBBB",
                 meta_error=None, search_error=None):
        self.app_token = app_token
        self.table_id = table_id
        self._meta = meta
        self._records = records
        self._meta_error = meta_error
        self._search_error = search_error
        self.searched_fields = None
        self.searched_filter = None

    def fields_meta(self):
        if self._meta_error:
            raise self._meta_error
        return self._meta

    def search(self, field_names, *, filter_spec=None, **_kwargs):
        if self._search_error:
            raise self._search_error
        self.searched_fields = list(field_names)
        self.searched_filter = filter_spec
        # 照飞书的样子交回「是否巡查」：勾着的是 True；**没勾的这一格干脆不返回**。
        # 用例里没写这一格的行当成在管的（以前面板按「是否巡查」筛，交回来的
        # 都是在管的行）；要造一行没勾的，写 `是否巡查: False`。
        monitoring = Settings().fields.monitoring
        if not self._meta or monitoring not in self._meta:
            return self._records
        out = []
        for record in self._records:
            cells = dict(record.get("fields") or {})
            if cells.get(monitoring) is False:
                del cells[monitoring]
            else:
                cells.setdefault(monitoring, True)
            out.append({**record, "fields": cells})
        return out


def healthy_meta(settings=None):
    from xhsearch import readout, schema
    settings = settings or Settings()
    meta = {}
    for name, allowed, _label, options, _note in schema.expected_schema(settings):
        meta[name] = {"type": allowed[0], "ui_type": "",
                      "options": list(options) if options else None}
    # 截图读数四列每张表都必须有（见 xhsearch/readout.py）。
    for column in readout.COLUMNS:
        meta[column.name] = {"type": column.type_code, "ui_type": "", "options": None}
    for name, _hint in schema.MAINTENANCE_COLUMNS:
        meta[name] = {"type": 4, "ui_type": "", "options": []}
    return meta


# ---------------------------------------------------------------- 不变量

def _called_names(module) -> set:
    """模块里所有被调用的名字（含 a.b.c 这种点号形式）。

    按 AST 走，不是字符串搜——注释和文档字符串里提到某个函数名是正常的
    （这个仓库的文档就写在代码里），把它们算成「调用了它」会逼着人
    为了过测试而把话说得含糊。
    """
    import ast
    import inspect

    called = set()

    def dotted(node):
        parts = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            parts.append(node.id)
            return ".".join(reversed(parts))
        return None

    tree = ast.parse(inspect.getsource(module))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = dotted(node.func)
            if name:
                called.add(name)
                called.add(name.rsplit(".", 1)[-1])
    return called


def _imported_modules(module) -> set:
    import ast
    import inspect

    names = set()
    tree = ast.parse(inspect.getsource(module))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.update(a.name for a in node.names)
            if node.module:
                names.add(node.module.split(".")[0])
    return names


class TestNeverSpends(unittest.TestCase):
    def test_panel_calls_nothing_that_spends_money(self):
        """面板不调巡检供应商那一层。按 AST 逐个调用节点查，不是字符串搜。

        唯一的例外是**按需的日报 AI 草稿**：它在 `report_ai.py` 里发请求，
        `panel.py` 只调用 `report_ai` 的入口，从不直接调 transport/providers。
        这条不变量守的正是那条线——面板一旦自己伸手去调供应商，就不是
        「读表 + 渲染」那个小东西了。

        只认**带点号的全名**和几个不会撞车的裸名字：光看裸名字的话，
        `Cache.refresh`（重新读一遍飞书）会被当成 `runner.refresh`（真花钱）。
        「面板压根不 import 那两层」由下面两条测试保证，两条合起来才严密。
        """
        called = _called_names(panel)
        for name in called:
            self.assertFalse(
                name.startswith(("providers.", "runner.", "protocol.", "transport.")),
                f"panel.py 调了 {name}——面板不许碰会发请求的那几层")
        for forbidden in ("plan_calls", "estimate_yuan", "_fetch_one",
                          "_call_once", "post_with_retry", "get_with_retry",
                          "get_provider", "write_back"):
            self.assertNotIn(forbidden, called,
                             f"panel.py 调了 {forbidden}——面板不许成为付费执行者")

    def test_panel_does_not_import_the_provider_layer(self):
        self.assertNotIn("providers", _imported_modules(panel))
        self.assertFalse(hasattr(panel, "providers"),
                         "panel 模块不该持有 providers 的引用")

    def test_panel_does_not_import_runner_either(self):
        """连 runner 都不引：面板要的 row_from_record 是 summary 那一层的事，
        面板自己碰不到编排层，也就没有「不小心调了 refresh」的可能。"""
        self.assertNotIn("runner", _imported_modules(panel))

    def test_collect_only_reads(self):
        """跑一趟完整的 collect，确认它只调了 fields_meta 和 search。"""
        table = FakeTable(healthy_meta(), [])
        with mock.patch.object(FakeTable, "search",
                               side_effect=FakeTable.search,
                               autospec=True) as spy:
            panel.collect([("A", table)], Settings(), {"tikhub": "k"}, now=NOW)
        self.assertEqual(spy.call_count, 1)


class TestBusinessTableWrites(unittest.TestCase):
    """面板对**业务表数据**只写一列：`排队刷新`。

    白名单而不是黑名单：黑名单要穷举「不许写什么」，漏一个就是默许；
    白名单漏一个只是少个功能。
    """

    def test_the_whitelist_has_exactly_one_column(self):
        self.assertEqual(panel.BUSINESS_WRITE_WHITELIST, ("排队刷新",))

    def test_the_whitelist_matches_the_configured_column_name(self):
        """有人改了 config 里的列名却忘了改白名单，那一天要挡住。"""
        self.assertIn(Settings().fields.queued, panel.BUSINESS_WRITE_WHITELIST)

    def test_conclusion_columns_are_never_writable(self):
        """写机器的结论列等于伪造监控结果——面板没量过任何东西。"""
        f = Settings().fields
        for column in (f.traffic_status, f.refresh_status, f.comment_status,
                       f.negative_status, f.pinned_status, f.failure_reason,
                       f.last_updated, f.comment_count, f.consecutive_failures,
                       f.alive_confirmed, f.comment_digest, f.negative_digest):
            self.assertNotIn(column, panel.BUSINESS_WRITE_WHITELIST)

    def test_operator_input_columns_are_never_writable(self):
        """那些是人的判断，面板只显示不代填。"""
        f = Settings().fields
        for column in (f.seed_keywords, f.negative_keywords, f.publish_time,
                       f.link, f.monitoring):
            self.assertNotIn(column, panel.BUSINESS_WRITE_WHITELIST)

    def test_the_queue_path_refuses_a_column_off_the_whitelist(self):
        settings = Settings()
        settings.fields.queued = "我不在白名单里"
        cfg = config()
        cfg.app_id, cfg.app_secret = "cli_x", "s"
        with self.assertRaises(RuntimeError):
            panel.Queueing(cfg, settings, log=lambda *a: None).queue(
                "bascnA", "tblB", ["rec1"])


class TestConfigRefusesToStartUnsafe(unittest.TestCase):
    def test_missing_password_refuses(self):
        with self.assertRaises(panel.ConfigError) as ctx:
            panel.PanelConfig.from_env({})
        self.assertIn("PANEL_PASSWORD", str(ctx.exception))

    def test_short_password_refuses(self):
        with self.assertRaises(panel.ConfigError) as ctx:
            panel.PanelConfig.from_env({"PANEL_PASSWORD": "short"})
        self.assertIn("至少", str(ctx.exception))

    def test_secret_is_random_when_unset(self):
        a = panel.PanelConfig.from_env({"PANEL_PASSWORD": GOOD_PASSWORD})
        b = panel.PanelConfig.from_env({"PANEL_PASSWORD": GOOD_PASSWORD})
        self.assertNotEqual(a.secret, b.secret)
        self.assertGreaterEqual(len(a.secret), 32)

    def test_bad_numbers_refuse_rather_than_clamp(self):
        for env in ({"PANEL_CACHE_SECONDS": "0"}, {"PANEL_CACHE_SECONDS": "abc"},
                    {"PORT": "0"}, {"PORT": "99999"}, {"PANEL_SHOW_DIGEST": "maybe"}):
            env = {"PANEL_PASSWORD": GOOD_PASSWORD, **env}
            with self.assertRaises(panel.ConfigError):
                panel.PanelConfig.from_env(env)

    def test_new_table_collaborators_come_from_the_environment(self):
        """建完表给谁开权限：逗号 / 分号分隔都认，两头空白去掉，空就是空元组。"""
        cfg = panel.PanelConfig.from_env({
            "PANEL_PASSWORD": GOOD_PASSWORD,
            "FEISHU_TABLE_MANAGERS": "owner@example.com, ou_abc；ou_def",
            "FEISHU_TABLE_EDITOR_CHATS": " oc_1 ; oc_2 ",
            "FEISHU_TABLE_OWNER": " owner@example.com "})
        self.assertEqual(cfg.table_managers, ("owner@example.com", "ou_abc", "ou_def"))
        self.assertEqual(cfg.table_editor_chats, ("oc_1", "oc_2"))
        self.assertEqual(cfg.table_owner, "owner@example.com")
        bare = panel.PanelConfig.from_env({"PANEL_PASSWORD": GOOD_PASSWORD})
        self.assertEqual((bare.table_managers, bare.table_editor_chats, bare.table_owner),
                         ((), (), ""))

    def test_manager_identities_are_scrubbed_from_the_log_feed(self):
        """运行日志是 cron 那个进程打的，送到浏览器之前要过一遍脱敏。
        管理员的手机号不是密钥，但同样不该出现在这个共用口令的页面上。"""
        cfg = panel.PanelConfig.from_env({
            "PANEL_PASSWORD": GOOD_PASSWORD,
            "FEISHU_TABLE_MANAGERS": "13800008888, manager@example.com",
            "FEISHU_TABLE_OWNER": "ou_boss_identifier"})
        self.assertIn("13800008888", cfg.secrets)
        self.assertIn("manager@example.com", cfg.secrets)
        self.assertIn("ou_boss_identifier", cfg.secrets)
        scrubbed = railway.redact("给 13800008888 开可管理失败", cfg.secrets)
        self.assertNotIn("13800008888", scrubbed)

    def test_a_formatted_phone_number_stays_one_manager(self):
        """「+86 138-0000-0000」按空白切会变成两个人，谁都对不上。"""
        cfg = panel.PanelConfig.from_env({
            "PANEL_PASSWORD": GOOD_PASSWORD,
            "FEISHU_TABLE_MANAGERS": "+86 138-0000-0000, 139 0000 0000"})
        self.assertEqual(cfg.table_managers, ("+86 138-0000-0000", "139 0000 0000"))
        from xhsearch import provision
        self.assertEqual([provision.member_type(m) for m in cfg.table_managers],
                         ["mobile", "mobile"])


class TestSessions(unittest.TestCase):
    def test_roundtrip(self):
        cfg = config()
        self.assertTrue(panel.valid_session(cfg, panel.issue_session(cfg)))

    def test_expired_token_rejected(self):
        # now=0 是 epoch，是个合法时刻。曾经这里写的是 `now or time.time()`，
        # 0 被当成「没传」，于是这个「1970 年签发的 token」反而是有效的。
        cfg = config()
        token = panel.issue_session(cfg, now=0)
        self.assertFalse(panel.valid_session(cfg, token))

    def test_zero_is_a_real_timestamp_not_a_missing_one(self):
        cfg = config()
        token = panel.issue_session(cfg, now=0)
        self.assertTrue(token.startswith(str(panel.SESSION_TTL_SECONDS) + "."))
        self.assertTrue(panel.valid_session(cfg, token, now=0))

    def test_forged_signature_rejected(self):
        cfg = config()
        expiry = int(NOW.timestamp()) + 9999
        self.assertFalse(panel.valid_session(cfg, f"{expiry}.deadbeef"))

    def test_token_from_another_secret_rejected(self):
        token = panel.issue_session(config(secret=b"other"))
        self.assertFalse(panel.valid_session(config(), token))

    def test_garbage_rejected_without_raising(self):
        cfg = config()
        for junk in ("", "x", "....", "abc.def", "9999999999999999999999.x"):
            self.assertFalse(panel.valid_session(cfg, junk))

    def test_csrf_token_is_derived_not_the_session(self):
        cfg = config()
        session = panel.issue_session(cfg)
        derived = panel.csrf_token(cfg, session)
        self.assertNotEqual(derived, session)
        self.assertNotIn(session, derived)
        self.assertEqual(derived, panel.csrf_token(cfg, session))
        self.assertNotEqual(derived, panel.csrf_token(config(secret=b"other"), session))
        self.assertEqual(panel.csrf_token(cfg, ""), "")

    def test_password_check_is_exact(self):
        cfg = config()
        self.assertTrue(panel.check_password(cfg, GOOD_PASSWORD))
        self.assertFalse(panel.check_password(cfg, GOOD_PASSWORD + " "))
        self.assertFalse(panel.check_password(cfg, ""))


class TestLoginThrottle(unittest.TestCase):
    def test_blocks_after_the_limit(self):
        throttle = panel.LoginThrottle(max_failures=3, window=60)
        for _ in range(3):
            self.assertFalse(throttle.blocked("1.2.3.4"))
            throttle.record_failure("1.2.3.4")
        self.assertTrue(throttle.blocked("1.2.3.4"))

    def test_one_source_does_not_lock_out_everyone(self):
        """全局锁定意味着任何人都能让整个团队登不进来。"""
        throttle = panel.LoginThrottle(max_failures=2, window=60)
        for _ in range(5):
            throttle.record_failure("attacker")
        self.assertTrue(throttle.blocked("attacker"))
        self.assertFalse(throttle.blocked("colleague"))

    def test_window_expires(self):
        throttle = panel.LoginThrottle(max_failures=2, window=60)
        throttle.record_failure("ip", now=1000)
        throttle.record_failure("ip", now=1000)
        self.assertTrue(throttle.blocked("ip", now=1010))
        self.assertFalse(throttle.blocked("ip", now=1100))

    def test_bucket_count_is_bounded(self):
        """分桶键在换了平台、边缘不写来源头时能被伪造（见
        PanelHandler._client_key）。伪造只能绕过限速，
        不能把限速本身变成内存耗尽。"""
        throttle = panel.LoginThrottle()
        for i in range(5000):
            throttle.record_failure(f"ip-{i}")
        self.assertLessEqual(len(throttle._buckets), 4096)

    def test_success_clears_the_bucket(self):
        throttle = panel.LoginThrottle(max_failures=2, window=60)
        throttle.record_failure("ip")
        throttle.clear("ip")
        self.assertFalse(throttle.blocked("ip"))


# ---------------------------------------------------------------- 取数

class TestCollect(unittest.TestCase):
    def test_only_asks_for_columns_that_exist(self):
        """按名字请求不存在的列会让整个 search 报 1254045，一行都读不回来。"""
        settings = Settings()
        meta = healthy_meta(settings)
        del meta[settings.fields.negative_status]
        table = FakeTable(meta, [])
        panel.collect([("A", table)], settings, {}, now=NOW)
        self.assertNotIn(settings.fields.negative_status, table.searched_fields)
        self.assertIn(settings.fields.link, table.searched_fields)

    def test_counts_only_monitored_rows(self):
        """一次读回整张表（不按「是否巡查」筛），在面板这边分：没勾的行不进
        任何数字。飞书对没勾的复选框**不返回这一格**——不能拿「这一格不在」
        当在管（Row.monitoring 就是这么默认的）。"""
        settings = Settings()
        f = settings.fields
        link = "https://www.xiaohongshu.com/explore/65a1b2c3d4e5f60718293a4b"
        table = FakeTable(healthy_meta(settings), [
            {"record_id": "on", "fields": {f.link: link}},
            {"record_id": "off", "fields": {f.link: link, f.monitoring: False}},
        ])
        overview = panel.collect([("A", table)], settings, {}, now=NOW)
        self.assertIsNone(table.searched_filter)
        self.assertEqual(overview.projects[0].total_rows, 1)

    def test_missing_monitoring_column_is_flagged_not_silently_ignored(self):
        """没法过滤在管的行，下面每个数字都包含了本该排除的行——
        必须说出来，而不是给一堆看起来正常的数字。"""
        settings = Settings()
        meta = healthy_meta(settings)
        del meta[settings.fields.monitoring]
        overview = panel.collect([("A", FakeTable(meta, []))], settings, {}, now=NOW)
        self.assertTrue(any("无法只统计在管的行" in p
                            for p in overview.projects[0].health))

    def test_unreadable_metadata_explains_the_usual_cause(self):
        overview = panel.collect([("A", FakeTable(None, []))], Settings(), {}, now=NOW)
        self.assertIn("添加文档应用", overview.projects[0].error)

    def test_each_card_says_how_often_cron_will_check_that_table(self):
        """改完频率，运营要能在面板上直接核对「机器现在按什么跑」。
        用的是和 cron 同一个逐表 Settings，不是全局那一份。"""
        settings = Settings()
        tuned = Settings()
        tuned.refresh.tiers = [(2, 8), (7, 24), (30, 24)]
        tables = [("改过", FakeTable(healthy_meta(settings), [], table_id="tblT")),
                  ("没改", FakeTable(healthy_meta(settings), [], table_id="tblD"))]
        overview = panel.collect(tables, settings, {}, now=NOW,
                                 settings_for=lambda t: tuned if t == "tblT" else settings)
        custom, default = overview.projects
        self.assertEqual(custom.refresh_text,
                         "0–2 天每 8 小时 · 3–7 天每 24 小时 · 8 天起每 24 小时 · 满 30 天不再自动查")
        self.assertEqual((custom.refresh_custom, default.refresh_custom), (True, False))
        card = panel_view._project_card(custom, 8)
        self.assertIn("8 天起每 24 小时", card)
        self.assertIn("本表自定", card)
        self.assertIn("全局默认", panel_view._project_card(default, 8))

    def test_a_next_check_column_on_the_old_frequency_stays_flagged(self):
        """频率改了、表里「下次巡查时间」的公式还是旧的：表里报的时间是错的，
        这件事要一直挂在项目卡上，直到对上为止。"""
        from xhsearch import provision
        settings = Settings()
        tuned = Settings()
        tuned.refresh.tiers = [(2, 8), (7, 24), (30, 24)]
        meta = healthy_meta(settings)
        meta["下次巡查时间"] = {"type": 20, "result_type": 5,
                              "formula": provision.next_check_formula(settings)}
        overview = panel.collect([("TUGE", FakeTable(meta, []))], settings, {}, now=NOW,
                                 settings_for=lambda _t: tuned)
        self.assertTrue(any("「下次巡查时间」的公式和这张表现在的刷新频率对不上" in p
                            for p in overview.projects[0].health))
        in_step = panel.collect([("TUGE", FakeTable(meta, []))], settings, {}, now=NOW)
        self.assertFalse(any("刷新频率对不上" in p for p in in_step.projects[0].health),
                         "对得上就不报")

    def test_two_next_check_columns_are_flagged_on_the_card(self):
        """两列都在：公式对得上也要说，运营看的可能是机器不管的那一列。"""
        from xhsearch import provision
        settings = Settings()
        meta = healthy_meta(settings)
        current = provision.next_check_formula(settings)
        meta["下次检查时间"] = {"type": 20, "result_type": 5, "formula": current}
        meta["下次巡查时间"] = {"type": 20, "result_type": 5, "formula": "[最近检查时间] + 3"}
        overview = panel.collect([("TUGE", FakeTable(meta, []))], settings, {}, now=NOW)
        health = overview.projects[0].health
        self.assertTrue(any("机器只更新「下次检查时间」" in p for p in health))
        self.assertFalse(any("刷新频率对不上" in p for p in health),
                         "机器那一列本身是对的，不报频率问题")
        del meta["下次巡查时间"]
        alone = panel.collect([("TUGE", FakeTable(meta, []))], settings, {}, now=NOW)
        self.assertFalse(any("机器只更新" in p for p in alone.projects[0].health),
                         "删掉另一列之后提示就消失")

    def test_empty_metadata_is_treated_the_same_as_unreadable(self):
        """多维表格的主字段不可删，健康的表不可能一列都没有。"""
        overview = panel.collect([("A", FakeTable({}, []))], Settings(), {}, now=NOW)
        self.assertIn("添加文档应用", overview.projects[0].error)

    def test_one_broken_table_does_not_break_the_others(self):
        settings = Settings()
        broken = FakeTable(healthy_meta(settings), [],
                           search_error=RuntimeError("权限被收回"))
        good = FakeTable(healthy_meta(settings), [], app_token="t2", table_id="tb2")
        overview = panel.collect([("坏", broken), ("好", good)], settings, {}, now=NOW)
        self.assertIn("权限被收回", overview.projects[0].error)
        self.assertEqual(overview.projects[1].error, "")

    def test_digest_columns_not_requested_by_default(self):
        settings = Settings()
        table = FakeTable(healthy_meta(settings), [])
        panel.collect([("A", table)], settings, {}, now=NOW)
        self.assertNotIn(settings.fields.comment_digest, table.searched_fields)

    def test_persona_column_is_read_when_the_table_has_it(self):
        """「素人编号」跟着同一次 search 读回来，进待办那一栏；表里没有就不请求。"""
        settings = Settings()
        f = settings.fields
        link = "这款按摩椅绝了 https://www.xiaohongshu.com/explore/65a1b2c3d4e5f60718293a4b 复制打开"
        meta = healthy_meta(settings)
        meta["素人编号"] = {"type": "text", "ui_type": "", "options": None}
        table = FakeTable(meta, [{"record_id": "r1", "fields": {
            f.link: link, f.traffic_status: ["风控中"], "素人编号": "SR-012"}}])
        overview = panel.collect([("A", table)], settings, {}, now=NOW)
        self.assertIn("素人编号", table.searched_fields)
        todo = overview.projects[0].todos[0]
        self.assertEqual(todo.persona, "SR-012")
        self.assertEqual(todo.post_url,
                         "https://www.xiaohongshu.com/explore/65a1b2c3d4e5f60718293a4b")
        bare = FakeTable(healthy_meta(settings), [])
        panel.collect([("A", bare)], settings, {}, now=NOW)
        self.assertNotIn("素人编号", bare.searched_fields)

    # —— 「哪一条」用哪一列 ——

    def _with_content_column(self, name="笔记内容", *, text="露营装备清单"):
        settings = Settings()
        meta = healthy_meta(settings)
        meta[name] = {"type": "text", "ui_type": "", "options": None}
        record = {"record_id": "r1", "fields": {
            settings.fields.link: "https://www.xiaohongshu.com/explore/"
                                  "65a1b2c3d4e5f60718293a4b",
            settings.fields.traffic_status: ["风控中"],
            name: text}}
        return settings, FakeTable(meta, [record])

    def test_the_content_column_is_found_without_any_configuration(self):
        """运营不该为了看见「哪一条」再去配一个环境变量——
        字段元数据本来就读了，列名是白拿的。"""
        settings, table = self._with_content_column()
        overview = panel.collect([("A", table)], settings, {}, now=NOW)
        self.assertIn("笔记内容", table.searched_fields)
        self.assertEqual(overview.projects[0].todos[0].label, "露营装备清单")

    def test_a_configured_column_overrides_the_automatic_pick(self):
        settings = Settings()
        meta = healthy_meta(settings)
        for name in ("笔记内容", "我自己的文案列"):
            meta[name] = {"type": "text", "ui_type": "", "options": None}
        record = {"record_id": "r1", "fields": {
            settings.fields.traffic_status: ["风控中"],
            "笔记内容": "自动认出来的", "我自己的文案列": "我配的那一列"}}
        overview = panel.collect([("A", FakeTable(meta, [record]))], settings, {},
                                 now=NOW, label_column="我自己的文案列")
        self.assertEqual(overview.projects[0].todos[0].label, "我配的那一列")

    def test_no_content_column_anywhere_is_said_out_loud(self):
        """整栏空掉，运营就只能一条条点开链接看——正是这个面板要消灭的动作。
        所以要在项目卡上说清楚试过哪些名字、怎么补。"""
        settings = Settings()
        overview = panel.collect([("A", FakeTable(healthy_meta(settings), []))],
                                 settings, {}, now=NOW)
        notes = " ".join(overview.projects[0].health)
        self.assertIn("笔记内容", notes)
        self.assertIn("找技术配", notes)
        self.assertNotIn("PANEL_LABEL_COLUMN", notes)

    def test_a_configured_column_that_the_table_lacks_is_called_out(self):
        """这条提示是「列名写错了」时唯一的线索。它自己坏掉的话没人会发现。"""
        settings = Settings()
        overview = panel.collect([("A", FakeTable(healthy_meta(settings), []))],
                                 settings, {}, now=NOW, label_column="打错的列名")
        notes = " ".join(overview.projects[0].health)
        self.assertIn("打错的列名", notes)
        self.assertIn("找技术核对", notes)
        self.assertNotIn("PANEL_LABEL_COLUMN", notes)

    def test_a_column_that_exists_raises_no_complaint(self):
        settings, table = self._with_content_column()
        overview = panel.collect([("A", table)], settings, {}, now=NOW)
        self.assertNotIn("PANEL_LABEL_COLUMN", " ".join(overview.projects[0].health))


class TestScreenshotReadoutOnTheCard(unittest.TestCase):
    """截图读数四列每张表都必须有：项目卡上缺了、错了要提醒。「数据整理」上的
    AI 捷径字段接口看不见，只能按数据看——截图传了、这一格一直空着，就是捷径
    没在干活（没挂、没开自动更新、豆包账号失效）。"""

    SHOT = [{"file_token": "boxA", "name": "后台.png", "size": 1024, "type": "image/png"}]

    def setUp(self):
        self.settings = Settings()
        self.meta = healthy_meta(self.settings)
        self.meta["相关截图"] = {"type": 17, "ui_type": "Attachment", "options": None}

    def _record(self, rid, cells=None):
        f = self.settings.fields
        base = {f.link: "https://www.xiaohongshu.com/explore/65a1b2c3d4e5f60718293a4b"}
        return {"record_id": rid, "fields": {**base, **(cells or {})}}

    def _readout_notes(self, meta, records):
        overview = panel.collect([("A", FakeTable(meta, records))], self.settings, {},
                                 now=NOW)
        return [n for n in overview.projects[0].health if "截图读数" in n]

    def test_a_missing_column_is_on_the_card(self):
        meta = dict(self.meta)
        del meta["互动数"]
        notes = self._readout_notes(meta, [])
        self.assertEqual(len(notes), 1)
        self.assertIn("截图读数的列缺了：互动数", notes[0])

    def test_screenshots_without_extracted_text_are_counted(self):
        records = [
            self._record("r1", {"相关截图": self.SHOT}),                      # 捷径没跑
            self._record("r2", {"相关截图": self.SHOT,                        # 只剩空文本段
                                "数据整理": [{"text": "", "type": "text"}]}),
            self._record("r3", {"相关截图": self.SHOT,
                                "数据整理": "曝光量：600；阅读量：43；互动量：2"}),
            self._record("r4", {"相关截图": self.SHOT,                        # 认不出也有字
                                "数据整理": [{"text": "曝光量：/；阅读量：/；互动量：23",
                                              "type": "text"}]}),
            self._record("r5"),                                              # 没传截图，不算
        ]
        notes = self._readout_notes(self.meta, records)
        self.assertEqual(len(notes), 1)
        self.assertIn("有 2 行", notes[0])
        self.assertIn("自动更新", notes[0])

    def test_a_shape_we_do_not_recognise_counts_as_filled(self):
        """AI 捷径写进来的值长什么样没在真机上看过：认不出的形状算「有东西」，
        宁可少报，也别对着一格有字的说它是空的。"""
        records = [self._record("r1", {"相关截图": self.SHOT,
                                       "数据整理": {"value": ["x"], "type": 1}})]
        self.assertEqual(self._readout_notes(self.meta, records), [])

    def test_both_columns_ride_along_in_the_one_search(self):
        table = FakeTable(self.meta, [])
        with mock.patch.object(FakeTable, "search", side_effect=FakeTable.search,
                               autospec=True) as spy:
            panel.collect([("A", table)], self.settings, {}, now=NOW)
        self.assertEqual(spy.call_count, 1, "不能为这件事多发一个请求")
        self.assertIn("相关截图", table.searched_fields)
        self.assertIn("数据整理", table.searched_fields)

    def test_without_the_screenshot_column_there_is_nothing_to_judge(self):
        """没有「相关截图」这一列：判不了，也不能按名字去请求它（整个 search 会报错）。"""
        table = FakeTable(healthy_meta(self.settings), [self._record("r1")])
        overview = panel.collect([("A", table)], self.settings, {}, now=NOW)
        self.assertNotIn("相关截图", table.searched_fields)
        self.assertFalse(any("截图读数" in n for n in overview.projects[0].health))

    def test_a_working_table_says_nothing(self):
        records = [self._record("r1", {"相关截图": self.SHOT,
                                       "数据整理": "曝光量：1；阅读量：1；互动量：1"})]
        self.assertEqual(self._readout_notes(self.meta, records), [])


class TestCheckSeesDisabledEntries(unittest.TestCase):
    """体检查重必须**连停用的行一起看**。

    踩过的坑：查重用的清单过滤了 `usable`，而 `usable = enabled and …`——
    于是把一张表停用之后再去体检它，会报「配置齐了，可以直接入册」，
    加进去就是同一张表两行。等两行都启用了才被 `find_duplicates` 抓到，
    而在那之前，**一轮里这张表会被刷两遍 = 付两次钱**。
    """

    class _Entry:
        def __init__(self, label, table_id, enabled):
            self.label, self.table_id, self.enabled = label, table_id, enabled
            self.app_token, self.problem = "bascnA", ""

        @property
        def usable(self):
            return self.enabled and not self.problem and bool(self.table_id)

    def _known(self, *entries):
        projects = panel.Projects.__new__(panel.Projects)
        projects.settings = Settings()
        projects.config = mock.Mock(allow_option_patch=False, label_column="")
        projects.list = lambda: list(entries)                   # noqa: ARG005
        captured = {}

        def fake_check(_table, _settings, *, label, target, known_tables, **_kw):
            from xhsearch import provision
            captured["known"] = list(known_tables)
            return provision.Checkup()

        with mock.patch.object(panel.Projects, "_bitable", lambda *a, **k: None), \
             mock.patch("xhsearch.provision.check", fake_check):
            panel.Projects.check(projects, "新项目", "bascnA:tblB")
        return captured["known"]

    def test_a_disabled_table_still_counts_as_known(self):
        known = self._known(self._Entry("停用的", "tblB", enabled=False))
        self.assertIn("tblB", [t for _l, _a, t in known],
                      "停用的表没进查重清单，再体检会报「可以入册」，加进去就是两行")

    def test_an_enabled_table_counts_too(self):
        known = self._known(self._Entry("在跑的", "tblB", enabled=True))
        self.assertIn("tblB", [t for _l, _a, t in known])

    def test_a_row_with_no_table_id_is_skipped(self):
        """链接没解析出来的行没有 table_id，拿它查重只会误报。"""
        known = self._known(self._Entry("坏行", "", enabled=True))
        self.assertEqual(known, [])


class TestCache(unittest.TestCase):
    def test_keeps_the_last_good_snapshot_when_a_refresh_fails(self):
        """一次网络抖动不该让整个面板变成白纸。"""
        results = [summary.Overview(projects=[]), RuntimeError("网络抖了一下")]

        def produce():
            item = results.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        cache = panel.Cache(produce, ttl=999)
        cache.refresh()
        first, error, _ = cache.snapshot()
        self.assertIsNotNone(first)
        self.assertEqual(error, "")
        cache.refresh()
        second, error, _ = cache.snapshot()
        self.assertIs(second, first)
        self.assertIn("网络抖了一下", error)

    def test_first_failure_leaves_no_snapshot_but_records_why(self):
        cache = panel.Cache(lambda: (_ for _ in ()).throw(RuntimeError("挂了")), ttl=999)
        cache.refresh()
        value, error, _ = cache.snapshot()
        self.assertIsNone(value)
        self.assertIn("挂了", error)


class TestFeishuBase(unittest.TestCase):
    def test_explicit_domain_wins(self):
        self.assertEqual(panel._feishu_base({"FEISHU_DOMAIN": "https://acme.feishu.cn"}),
                         "https://acme.feishu.cn")

    def test_bare_domain_gets_https(self):
        self.assertEqual(panel._feishu_base({"FEISHU_DOMAIN": "acme.feishu.cn"}),
                         "https://acme.feishu.cn")

    def test_scraped_from_tables_spec(self):
        spec = "A=bascnX:tblY; B=https://acme.feishu.cn/base/bascnZ?table=tblW"
        self.assertEqual(panel._feishu_base({"FEISHU_TABLES": spec}),
                         "https://acme.feishu.cn")

    def test_falls_back_to_the_generic_domain(self):
        self.assertEqual(panel._feishu_base({}), "https://feishu.cn")


# ---------------------------------------------------------------- 渲染

class TestRendering(unittest.TestCase):
    def _page(self, snap, **kwargs):
        overview = summary.Overview(projects=[snap], generated_at=NOW)
        return panel_view.overview_page(
            overview=overview, error="", fetched_at=NOW.timestamp(),
            config=config(**kwargs), csrf="tok")

    def _snap(self, **kwargs):
        base = dict(label="项目A", app_token="t", table_id="tb")
        base.update(kwargs)
        return summary.ProjectSnapshot(**base)

    def test_escapes_text_that_came_from_feishu(self):
        """诊断信息、项目名、评论正文都是人写的字。直接拼进 HTML 就是存储型 XSS。"""
        todo = summary.TodoRow(record_id="r1", project="<img src=x onerror=alert(1)>",
                               record_url="https://x/base/t?table=tb&record=r1",
                               link_cell="", reasons=["风控中"],
                               diagnosis="</td><script>alert(1)</script>")
        page = self._page(self._snap(todos=[todo]))
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertNotIn("<img src=x onerror", page)
        self.assertIn("&lt;script&gt;", page)

    def test_persona_and_post_link_stay_with_post_identity(self):
        """素人编号、原帖入口收进帖子身份栏的第二行；信息保留，但不挤占问题与处理列。"""
        url = "https://www.xiaohongshu.com/explore/65a1b2c3d4e5f60718293a4b?xsec_token=AB"
        todo = summary.TodoRow(record_id="r1", project="A", link_cell="",
                               record_url="https://x/base/t?table=tb&record=r1",
                               reasons=["风控中"], persona="SR-012", post_url=url)
        page = self._page(self._snap(todos=[todo]))
        self.assertIn("<th>帖子 / 素人</th><th>为什么</th>", page)
        self.assertIn("<span class=persona>SR-012</span>", page)
        link = re.search(r"<span class=post><a href='([^']*)' title='[^']*' "
                         r"target=_blank rel='noopener noreferrer'>([^<]*)</a></span>", page)
        self.assertIsNotNone(link)
        self.assertEqual(link.group(1), url.replace("&", "&amp;"))
        self.assertTrue(link.group(2).startswith("xiaohongshu.com/explore/"))

    def test_find_box_sits_in_the_workbench_and_rows_carry_full_search_keys(self):
        """处理完回来点「已处理」时靠它找帖子：要在项目选择旁边，不在顶栏角落；
        能搜到屏幕上截断掉的完整标题、素人编号、帖子链接、作品 ID 和飞书行号。"""
        long = "露营装备清单｜新手最容易踩的五个坑，第三个我自己也中招了"
        todo = summary.TodoRow(record_id="recX1", project="A", record_url="https://x/r",
                               link_cell="http://xhslink.com/a/Zx9", reasons=["有负面"],
                               label=long, persona="K02",
                               post_url="https://www.xiaohongshu.com/explore/6aa7?xsec_token=t",
                               post_key="xhs:6aa749520000000000000005")
        page = self._page(self._snap(todos=[todo]))
        work = page[page.index("id=s-work"):page.index("id=s-todo")]
        self.assertIn("id=filter", work)
        self.assertIn("id=findResult", work)
        self.assertNotIn("id=filter", page[page.index("class=top"):page.index("id=s-work")])
        row = page[page.index("data-rec='recX1'"):]
        row = row[:row.index(">")]
        for key in (long, "K02", "xhslink.com/a/Zx9", "6aa749520000000000000005", "recX1",
                    "explore/6aa7"):
            self.assertIn(key, row, key)

    def test_post_link_only_allows_http(self):
        """链接是运营贴进表里的字：`javascript:` 不能变成一个能点的链接。"""
        todo = summary.TodoRow(record_id="r1", project="A", link_cell="",
                               record_url="https://x/base/t?table=tb&record=r1",
                               reasons=["风控中"], persona="<b>x</b>",
                               post_url="javascript:alert(1)")
        page = self._page(self._snap(todos=[todo]))
        self.assertNotIn("javascript:alert(1)", page)
        self.assertIn("<span class=post><span class=muted>—</span></span>", page)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", page)

    def test_the_which_one_cell_is_clipped_but_keeps_the_full_text_on_hover(self):
        """这一栏太长会把「为什么」和「诊断信息」挤没；太短就定位不了。
        截断的那一份给眼睛，完整的那一份挂 title 给鼠标。"""
        long = "露营装备清单｜新手最容易踩的五个坑，第三个我自己也中招了"
        todo = summary.TodoRow(record_id="r1", project="A", link_cell="",
                               record_url="https://x/base/t?table=tb&record=r1",
                               label=long, reasons=["风控中"])
        page = self._page(self._snap(todos=[todo]))
        cell = re.search(r"<td class=which title='([^']*)'><span class=todo-title>([^<]*)</span>", page)
        self.assertIsNotNone(cell, "待办表里没有「哪一条」那一栏")
        self.assertEqual(cell.group(1), long)
        self.assertTrue(cell.group(2).endswith("…"))
        self.assertLess(len(cell.group(2)), len(long))
        self.assertTrue(long.startswith(cell.group(2)[:-1]))

    def test_an_empty_label_renders_a_dash_not_a_blank_cell(self):
        """空单元格和「读到了但是空的」在表格里长得一样，会被当成渲染坏了。"""
        todo = summary.TodoRow(record_id="r1", project="A", link_cell="",
                               record_url="https://x/base/t?table=tb&record=r1",
                               label="", reasons=["风控中"])
        page = self._page(self._snap(todos=[todo]))
        self.assertIn("<td class=which title=''><span class=todo-title>—</span>", page)

    def test_the_commit_comes_from_the_variable_railway_injects(self):
        """Railway 自己注入 RAILWAY_GIT_COMMIT_SHA，不用额外配。取前 7 位。"""
        cfg = panel.PanelConfig.from_env({
            "PANEL_PASSWORD": "a-long-enough-password",
            "RAILWAY_GIT_COMMIT_SHA": "ea69577b2eb12ebfab5e2b9f9a683d37cfa8ddb1"})
        self.assertEqual(cfg.commit, "ea69577")

    def test_the_footer_says_which_commit_is_running(self):
        """「这个修复上线了吗」不该靠问。对着 GitHub 上的短号一眼能对。"""
        page = self._page(self._snap(), commit="abc1234")
        self.assertIn("版本 abc1234", page)

    def test_no_commit_means_no_version_line_at_all(self):
        """本地跑、别的平台跑都读不到它——那就整块不显示，
        而不是显示一个「版本 」或者硬编一个假值。"""
        page = self._page(self._snap())
        self.assertNotIn("版本", page)

    def test_no_external_resources(self):
        page = self._page(self._snap())
        for pattern in (r'src=["\']https?://', r'href=["\']https?://(?!\w+\.feishu)',
                        r'@import', r'//cdn\.'):
            self.assertIsNone(re.search(pattern, page),
                              f"页面里出现了外部资源：{pattern}")

    def test_empty_todo_list_says_so_plainly(self):
        page = self._page(self._snap())
        self.assertIn("没有需要处理的行", page)

    def test_deep_link_is_present_for_each_todo(self):
        todo = summary.TodoRow(record_id="rec1", project="A",
                               record_url="https://acme.feishu.cn/base/t?table=tb&record=rec1",
                               link_cell="", reasons=["有负面"])
        page = self._page(self._snap(todos=[todo]))
        self.assertIn("record=rec1", page)
        self.assertIn("去飞书这一行", page)

    def test_generic_domain_warning_shown_when_unset(self):
        page = self._page(self._snap())
        self.assertIn("飞书的通用地址", page)
        self.assertNotIn("FEISHU_DOMAIN", page)

    def test_no_warning_when_domain_is_configured(self):
        page = self._page(self._snap(), feishu_base="https://acme.feishu.cn")
        self.assertNotIn("飞书的通用地址", page)

    def test_health_problems_are_shown_verbatim(self):
        page = self._page(self._snap(health=["「流量状态」缺这些选项：观察中。"]))
        self.assertIn("缺这些选项", page)

    def test_stale_snapshot_is_labelled(self):
        overview = summary.Overview(projects=[self._snap()], generated_at=NOW)
        page = panel_view.overview_page(
            overview=overview, error="FeishuError: 权限被收回",
            fetched_at=NOW.timestamp(), config=config(), csrf="tok")
        self.assertIn("上一次读飞书没读成", page)
        # 错误原话不在页面字里，只在悬停提示里给技术看（12-14 前界面小改）。
        self.assertIn("title='FeishuError: 权限被收回'", page)
        self.assertNotIn(">FeishuError", page)

    def test_cold_start_page_does_not_crash(self):
        page = panel_view.overview_page(
            overview=None, error="", fetched_at=0.0, config=config(), csrf="")
        self.assertIn("正在第一次取数", page)

    def test_login_page_escapes_its_message(self):
        page = panel_view.login_page("<script>alert(1)</script>")
        self.assertNotIn("<script>alert(1)</script>", page)

    def test_page_never_contains_the_password_or_secret(self):
        """密钥绝不下发前端。"""
        page = self._page(self._snap())
        self.assertNotIn(GOOD_PASSWORD, page)
        self.assertNotIn("secret-bytes", page)


class TestJsonPayload(unittest.TestCase):
    def test_todo_json_is_serialisable_and_carries_no_secrets(self):
        todo = summary.TodoRow(record_id="r1", project="A", record_url="u",
                               link_cell="https://xhs/x", reasons=["风控中"])
        blob = json.dumps(panel._todo_json(todo), ensure_ascii=False)
        self.assertIn("风控中", blob)

    def test_project_json_round_trips(self):
        snap = summary.ProjectSnapshot(label="A", app_token="t", table_id="tb",
                                       total_rows=3, due_yuan=1.23456)
        payload = panel._project_json(snap)
        self.assertEqual(payload["due_yuan"], 1.23)
        json.dumps(payload, ensure_ascii=False)


class TestLogSanitising(unittest.TestCase):
    def test_control_characters_are_scrubbed(self):
        """Python 3.12 才在 BaseHTTPRequestHandler 里做这件事，
        而这个项目钉在 3.11——不自己做，远端能往终端里塞转义序列。"""
        dirty = "GET /\x1b[31mred\x00\x07 HTTP/1.1"
        clean = panel._sanitize_for_log(dirty)
        self.assertNotIn("\x1b", clean)
        self.assertNotIn("\x00", clean)
        self.assertNotIn("\x07", clean)

    def test_长度有上界(self):
        self.assertLessEqual(len(panel._sanitize_for_log("x" * 5000)), 200)


# ---------------------------------------------------------------- 真起服务

class TestOverHttp(unittest.TestCase):
    """真起一个服务、真发 HTTP 请求。

    鉴权、CSRF、Cookie 属性这几件事，单看函数是测不出来的——
    它们的 bug 全都长在「handler 到底往响应里写了什么」上。
    """

    @classmethod
    def setUpClass(cls):
        from xhsearch import schema as _schema

        # 访问日志会把测试输出淹掉。这里静音，但**不改生产行为**——
        # 日志的清洗逻辑另有单测（TestLogSanitising）盯着。
        quiet = mock.patch.object(panel.PanelHandler, "log_message",
                                  lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)

        settings = Settings()

        class Table:
            app_token, table_id = "bascnAAA", "tblBBB"

            def fields_meta(self):
                return {n: {"type": a[0], "ui_type": "",
                            "options": list(o) if o else None}
                        for n, a, _l, o, _x in _schema.expected_schema(settings)}

            def search(self, fields, *, filter_spec=None, **kwargs):
                return [{"record_id": "r1", "fields": {
                    settings.fields.link: "https://www.xiaohongshu.com/explore/aa",
                    settings.fields.monitoring: True,
                    settings.fields.traffic_status: ["风控中"],
                    settings.fields.failure_reason: "1006 内容被限制",
                }}]

        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32,
                                       port=0, cache_seconds=999)
        cache = panel.Cache(
            lambda: panel.collect([("A", Table())], settings, {}, now=NOW), ttl=999)
        cache.refresh()
        cls.cache = cache
        cls.server = panel.build_server(cls.config, cache, host="127.0.0.1")
        cls.port = cls.server.server_address[1]
        cls.thread = __import__("threading").Thread(
            target=cls.server.serve_forever, kwargs={"poll_interval": 0.05},
            daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.cache.stop()

    def _call(self, path, *, data=None, headers=None, method=None,
              follow=True, host="localhost"):
        import urllib.error
        import urllib.request

        url = f"http://{host}:{self.port}{path}"
        request = urllib.request.Request(url, data=data, headers=headers or {},
                                         method=method)
        if follow:
            opener = urllib.request.build_opener()
        else:
            class _NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *a, **k):
                    return None
            opener = urllib.request.build_opener(_NoRedirect)
        try:
            resp = opener.open(request, timeout=5)
            return resp.status, resp.read().decode("utf-8", "replace"), resp.headers
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace"), exc.headers

    def _login(self, host="localhost", headers=None):
        status, _body, resp_headers = self._call(
            "/login", data=b"password=" + GOOD_PASSWORD.encode(),
            headers=headers, follow=False, host=host)
        cookie = resp_headers.get("Set-Cookie") or ""
        token = cookie.split("=", 1)[1].split(";")[0] if "=" in cookie else ""
        return status, cookie, token

    def _authed(self, token):
        return {"Cookie": f"{panel.COOKIE_NAME}={token}"}

    def test_a_timed_poll_does_not_count_as_someone_watching(self):
        """页面定时拉的（X-Panel-Poll）不记「有人在看」、不叫醒停下的后台取数；
        开着不动的标签页不能让后台整夜整表读。人点的请求照旧算。"""
        _status, _cookie, token = self._login()
        with mock.patch.object(self.cache, "touch", wraps=self.cache.touch) as touch, \
                mock.patch.object(self.cache, "view", wraps=self.cache.view) as view:
            status, _body, _ = self._call("/api/overview", headers={
                **self._authed(token), "X-Panel-Poll": "1"})
            self.assertEqual(status, 200)
            touch.assert_not_called()
            view.assert_not_called()
            self._call("/api/overview", headers=self._authed(token))
            touch.assert_called()
            view.assert_called()

    # —— 面板自带的字体（panel_fonts）——
    def _raw(self, path):
        import urllib.error
        import urllib.request
        try:
            resp = urllib.request.urlopen(f"http://localhost:{self.port}{path}", timeout=5)
            return resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), exc.headers

    def test_fonts_are_served_same_origin_without_a_session(self):
        """登录页也用这两份字体，所以免鉴权；它们是公开的 OFL 字体。URL 带内容哈希，
        缓存一年 immutable——字体一换 URL 就换。"""
        from xhsearch import panel_fonts
        self.assertEqual(set(panel_fonts.URLS), {"display", "archivo"},
                         "xhsearch/fonts/ 里少了字体文件")
        for url in panel_fonts.URLS.values():
            status, body, headers = self._raw(url)
            self.assertEqual(status, 200, url)
            self.assertEqual(body[:4], b"wOF2", "不是 woff2")
            self.assertEqual(body, panel_fonts.ROUTES[url])
            self.assertEqual(headers.get("Content-Type"), "font/woff2")
            self.assertEqual(headers.get("Cache-Control"), "public, max-age=31536000, immutable")
            self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")

    def test_only_the_hashed_font_urls_exist(self):
        """路由只查那张表，不拼路径：不带哈希的名字、目录里的别的文件、`..` 一律 404，
        而且 404 不带长缓存。"""
        for path in ("/fonts/display.woff2", "/fonts/archivo.woff2", "/fonts/OFL.txt",
                     "/fonts/display.chars.txt", "/fonts/../panel.py", "/fonts/%2e%2e/panel.py",
                     "/fonts/"):
            status, _body, headers = self._raw(path)
            self.assertEqual(status, 404, path)
            self.assertEqual(headers.get("Cache-Control"), "no-store", path)

    def test_csp_allows_fonts_only_from_itself(self):
        csp = self._call("/healthz")[2].get("Content-Security-Policy", "")
        directives = {c.split()[0]: c.split()[1:] for c in csp.split(";") if c.split()}
        self.assertEqual(directives.get("font-src"), ["'self'"],
                         "字体只许来自面板自己：不放外链，也不放 data:")

    # —— 无需登录 ——
    def test_healthz_needs_no_password(self):
        status, body, _ = self._call("/healthz")
        self.assertEqual((status, body), (200, "ok"))

    def test_root_without_session_is_the_login_page(self):
        status, body, _ = self._call("/")
        self.assertEqual(status, 200)
        self.assertIn("口令", body)
        self.assertNotIn("要人管的行", body)

    def test_api_without_session_is_401(self):
        self.assertEqual(self._call("/api/overview")[0], 401)

    def test_unknown_route_is_404(self):
        self.assertEqual(self._call("/nope")[0], 404)

    def test_security_headers_are_present(self):
        _s, _b, headers = self._call("/healthz")
        self.assertIn("Content-Security-Policy", headers)
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(headers.get("Cache-Control"), "no-store")

    def test_csp_lets_the_page_call_its_own_api(self):
        """**页面里每一个 fetch() 都必须被 CSP 放行。**

        CSP 只有真浏览器认——这个仓库的测试全走 urllib，截图走 file://，
        两者都看不见这个头。所以拦不住它的唯一办法是把「脚本里 fetch 了什么」
        和「CSP 允许连什么」放在一起判，而不是只断言这个头存在。

        踩过的坑：`default-src 'none'` 且没写 `connect-src`，于是 fetch 全部
        被浏览器拦下，页面上是 `TypeError: Failed to fetch`——项目列表、加表、
        体检、新建、重新取数、勾排队刷新，一个都点不动。服务端一切正常，
        请求根本没发出去。
        """
        _s, _b, headers = self._call("/healthz")
        csp = headers.get("Content-Security-Policy", "")
        directives = {}
        for chunk in csp.split(";"):
            parts = chunk.split()
            if parts:
                directives[parts[0].lower()] = parts[1:]

        # 脚本里真的 fetch 了哪些地址——从源码里抠，别手写清单，
        # 否则将来新加一个 fetch 这条测试就又变成摆设了。
        targets = re.findall(r'fetch\(\s*"([^"]+)"', panel_view._SCRIPT)
        self.assertTrue(targets, "脚本里一个 fetch 都没找到，这条测试失去意义")
        self.assertTrue(all(t.startswith("/") for t in targets),
                        f"出现了非同源的 fetch：{targets}")

        governing = directives.get("connect-src", directives.get("default-src"))
        self.assertIsNotNone(governing, f"CSP 里既没有 connect-src 也没有 default-src：{csp}")
        self.assertIn(
            "'self'", governing,
            f"CSP 不允许页面连自己的接口，{len(targets)} 个 fetch 会被浏览器全部拦下"
            f"（管这件事的是 {'connect-src' if 'connect-src' in directives else 'default-src'}"
            f"：{' '.join(governing)}）")

    def test_csp_still_refuses_everything_it_used_to(self):
        """放开 connect-src 不等于放开别的。外部脚本/样式/图片仍然不许。"""
        _s, _b, headers = self._call("/healthz")
        csp = headers.get("Content-Security-Policy", "")
        for directive in ("default-src 'none'", "base-uri 'none'",
                          "frame-ancestors 'none'", "form-action 'self'"):
            self.assertIn(directive, csp)
        self.assertNotIn("connect-src *", csp)
        self.assertNotIn("'unsafe-eval'", csp)

    # —— 登录 ——
    def test_wrong_password_is_401_and_grants_nothing(self):
        status, body, headers = self._call("/login", data=b"password=nope")
        self.assertEqual(status, 401)
        self.assertIn("口令不对", body)
        self.assertNotIn("Set-Cookie", headers)

    def test_oversized_body_is_rejected_before_reading(self):
        status, _b, _h = self._call("/login", data=b"password=" + b"x" * 70000)
        self.assertEqual(status, 413)

    def test_missing_content_length_is_411(self):
        # urllib 总会带 Content-Length，所以直接走裸 socket。
        import socket
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(b"POST /login HTTP/1.0\r\nHost: localhost\r\n\r\n")
            self.assertIn(b"411", sock.recv(64))

    def test_login_then_see_the_panel(self):
        status, _cookie, token = self._login()
        self.assertEqual(status, 303)
        body = self._call("/monitor", headers=self._authed(token))[1]
        self.assertIn("要人管的行", body)
        self.assertIn("1006 内容被限制", body)
        self.assertIn("record=r1", body)

    def test_password_never_appears_in_any_response(self):
        _s, _c, token = self._login()
        for path in ("/", "/monitor", "/api/overview"):
            self.assertNotIn(GOOD_PASSWORD, self._call(path, headers=self._authed(token))[1])

    # —— Cookie 属性 ——
    def test_plain_localhost_omits_secure_so_local_dev_works(self):
        _s, cookie, _t = self._login()
        self.assertNotIn("Secure", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)

    def test_https_forwarded_gets_secure(self):
        _s, cookie, _t = self._login(headers={"X-Forwarded-Proto": "https"})
        self.assertIn("Secure", cookie)

    def test_unknown_host_gets_secure(self):
        """判断不出来是不是明文时，从严——失败方向必须是「更严」。"""
        _s, cookie, _t = self._login(host="127.0.0.1",
                                     headers={"Host": "panel.up.railway.app"})
        self.assertIn("Secure", cookie)

    # —— CSRF ——
    def test_post_without_the_header_is_refused(self):
        _s, _c, token = self._login()
        status, _b, _h = self._call("/api/refresh", data=b"", method="POST",
                                    headers=self._authed(token))
        self.assertEqual(status, 403)

    def test_post_with_a_wrong_header_is_refused(self):
        _s, _c, token = self._login()
        headers = {**self._authed(token), panel.CSRF_HEADER: "not-the-token"}
        status, _b, _h = self._call("/api/refresh", data=b"", method="POST",
                                    headers=headers)
        self.assertEqual(status, 403)

    def test_post_with_the_matching_header_works(self):
        _s, _c, token = self._login()
        csrf = panel.csrf_token(self.config, token)
        headers = {**self._authed(token), panel.CSRF_HEADER: csrf}
        status, body, _h = self._call("/api/refresh", data=b"", method="POST",
                                      headers=headers)
        self.assertEqual(status, 200)
        self.assertIn("风控中", body)

    def test_session_value_is_not_accepted_as_the_csrf_token(self):
        """CSRF token 是派生值，不是会话本身——会话原值不该能当它用。
        （否则页面里那个 data-csrf 就等于把 HttpOnly 的 Cookie 抄进了 DOM。）"""
        _s, _c, token = self._login()
        headers = {**self._authed(token), panel.CSRF_HEADER: token}
        status, _b, _h = self._call("/api/refresh", data=b"", method="POST",
                                    headers=headers)
        self.assertEqual(status, 403)

    def test_page_does_not_leak_the_session_value(self):
        _s, _c, token = self._login()
        body = self._call("/monitor", headers=self._authed(token))[1]
        self.assertNotIn(token, body)
        self.assertIn(panel.csrf_token(self.config, token), body)

    def test_forged_cookie_does_not_get_in(self):
        headers = {"Cookie": f"{panel.COOKIE_NAME}=99999999999.deadbeef"}
        self.assertEqual(self._call("/api/overview", headers=headers)[0], 401)


# ---------------------------------------------------------------- 日志

class FakeRailwayConfig:
    def __init__(self, enabled=True, missing=()):
        self._enabled = enabled
        self._missing = list(missing)
        self.token = "tok-1234567890" if enabled else ""
        self.environment_id = "env-1" if enabled else ""
        self.service_id = ""

    @property
    def enabled(self):
        return self._enabled

    def missing(self):
        return list(self._missing)


class TestLogFeed(unittest.TestCase):
    def _feed(self, fetch, *, enabled=True, missing=(), ttl=999):
        cfg = config()
        cfg.railway = FakeRailwayConfig(enabled=enabled, missing=missing)
        cfg.secrets = ("sk-live-abcdefghijklmnop",)
        return panel.LogFeed(cfg, ttl, fetch=fetch)

    def test_disabled_says_exactly_which_variable_is_missing(self):
        """「日志不可用」这种话没用。"""
        feed = self._feed(lambda *a, **k: [], enabled=False,
                          missing=["RAILWAY_API_TOKEN"])
        lines, message = feed.get()
        self.assertEqual(lines, [])
        self.assertIn("RAILWAY_API_TOKEN", message)

    def test_secrets_are_handed_to_the_fetcher(self):
        seen = {}

        def fetch(cfg, *, secrets=()):
            seen["secrets"] = secrets
            return []
        self._feed(fetch).get()
        self.assertIn("sk-live-abcdefghijklmnop", seen["secrets"])

    def test_result_is_cached_within_the_ttl(self):
        calls = []

        def fetch(cfg, *, secrets=()):
            calls.append(1)
            return [railway.LogLine(message="x")]
        feed = self._feed(fetch)
        feed.get()
        feed.get()
        self.assertEqual(len(calls), 1)

    def test_force_bypasses_the_cache(self):
        calls = []

        def fetch(cfg, *, secrets=()):
            calls.append(1)
            return []
        feed = self._feed(fetch)
        feed.get()
        feed.get(force=True)
        self.assertEqual(len(calls), 2)

    def test_a_railway_failure_keeps_the_last_batch(self):
        """日志少一次刷新不该让页面上那一块变空白。"""
        state = {"fail": False}

        def fetch(cfg, *, secrets=()):
            if state["fail"]:
                raise railway.RailwayError("429 限流")
            return [railway.LogLine(message="上一批")]
        feed = self._feed(fetch, ttl=0)
        feed.get()
        state["fail"] = True
        lines, error = feed.get()
        self.assertEqual([l.message for l in lines], ["上一批"])
        self.assertIn("429", error)

    def test_an_unexpected_exception_is_contained(self):
        def fetch(cfg, *, secrets=()):
            raise ValueError("没想到的错")
        lines, error = self._feed(fetch).get()
        self.assertEqual(lines, [])
        self.assertIn("没想到的错", error)


class TestSlowFeedDoesNotBlockThePage(unittest.TestCase):
    """以前日志和余额过期了就在请求里当场去取：面板常常隔几分钟才有人开，
    于是几乎每次打开都要先等 Railway 和两家余额接口跑完，慢的时候整页超时。"""

    def _feed(self, fetch, ttl=0.0):
        cfg = config()
        cfg.railway = FakeRailwayConfig(enabled=True)
        feed = panel.LogFeed(cfg, ttl, fetch=fetch)
        feed.STALE_WAIT = 0.05
        feed.FIRST_WAIT = 0.05
        return feed

    def test_stale_lines_come_back_without_waiting_for_a_slow_fetch(self):
        release = threading.Event()
        state = {"n": 0}

        def fetch(cfg, *, secrets=()):
            state["n"] += 1
            if state["n"] > 1:
                release.wait(5)
            return [railway.LogLine(message=f"第{state['n']}批")]
        feed = self._feed(fetch)
        self.assertEqual([l.message for l in feed.get()[0]], ["第1批"])
        started = time.monotonic()
        lines, _ = feed.get()
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual([l.message for l in lines], ["第1批"])
        release.set()
        lines, _ = feed.get(force=True)
        self.assertEqual([l.message for l in lines], ["第2批"])

    def test_simultaneous_page_loads_share_one_fetch(self):
        release = threading.Event()
        calls = []

        def fetch(cfg, *, secrets=()):
            calls.append(1)
            release.wait(5)
            return []
        feed = self._feed(fetch)
        threads = [threading.Thread(target=feed.get) for _ in range(5)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(2)
        release.set()
        feed.get(force=True)
        # 五个同时打开的页面只打了一次上游；最后那次 force 是第二次。
        self.assertLessEqual(len(calls), 2)

    def test_a_slow_first_load_says_it_is_loading(self):
        release = threading.Event()

        def fetch(cfg, *, secrets=()):
            release.wait(5)
            return [railway.LogLine(message="到了")]
        feed = self._feed(fetch, ttl=999)
        started = time.monotonic()
        lines, message = feed.get()
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(lines, [])
        self.assertIn("正在", message)
        release.set()
        self.assertEqual([l.message for l in feed.get(force=True)[0]], ["到了"])

    def test_prime_fetches_in_the_background(self):
        got = threading.Event()

        def fetch(cfg, *, secrets=()):
            got.set()
            return [railway.LogLine(message="预取")]
        feed = self._feed(fetch, ttl=999)
        feed.prime()
        self.assertTrue(got.wait(2))
        feed.FIRST_WAIT = 2.0
        self.assertEqual([l.message for l in feed.get()[0]], ["预取"])


class TestLoadingIsNotAFailure(unittest.TestCase):
    def test_loading_reads_as_a_note_not_a_failure(self):
        html = panel_view._runs_section([], panel_view.Loading("正在从 Railway 读取运行记录"), 8)
        self.assertIn("正在从 Railway 读取运行记录", html)
        self.assertNotIn("失败", html)
        self.assertNotIn("RUN_LOG_JSON", html)

    def test_a_real_error_still_says_failed(self):
        html = panel_view._runs_section([], "Railway 限流了（429）", 8)
        self.assertIn("运行记录这次没读到", html)
        self.assertIn("title='Railway 限流了（429）'", html, "原话只给技术悬停看")

    def test_the_feed_hands_back_a_loading_marker(self):
        release = threading.Event()
        cfg = config()
        cfg.railway = FakeRailwayConfig(enabled=True)
        feed = panel.LogFeed(cfg, 999, fetch=lambda *a, **k: release.wait(5) and [])
        feed.FIRST_WAIT = 0.05
        _lines, message = feed.get()
        release.set()
        self.assertIsInstance(message, panel_view.Loading)


class TestSecretsList(unittest.TestCase):
    def test_collects_every_secret_that_could_show_up_in_a_log(self):
        env = {"TIKHUB_API_KEY": "tk", "SOCIALDATAX_API_KEY": "sd",
               "FEISHU_APP_SECRET": "fs", "RAILWAY_API_TOKEN": "rw",
               "PANEL_PASSWORD": "pw"}
        found = panel._secrets(env)
        for value in env.values():
            self.assertIn(value, found)

    def test_empty_values_are_dropped(self):
        self.assertEqual(panel._secrets({"TIKHUB_API_KEY": "  "}), ())


class TestRunHistoryRendering(unittest.TestCase):
    def _page(self, runs, log_error=""):
        overview = summary.Overview(
            projects=[summary.ProjectSnapshot(label="A", app_token="t",
                                              table_id="tb")],
            generated_at=NOW)
        return panel_view.overview_page(
            overview=overview, error="", fetched_at=NOW.timestamp(),
            config=config(), csrf="tok", runs=runs, log_error=log_error)

    def _run(self, **kwargs):
        base = dict(run_id="r1", mode="sweep", started_at=NOW.timestamp(),
                    ended_at=NOW.timestamp() + 30, exit_code=0, rows=7,
                    cost_yuan=0.5)
        base.update(kwargs)
        return railway.Run(**base)

    def test_no_runs_explains_what_is_needed(self):
        page = self._page([])
        self.assertIn("找技术配", page)
        self.assertNotIn("RUN_LOG_JSON", page)

    def test_a_normal_run_reads_as_normal(self):
        page = self._page([self._run()])
        self.assertIn("正常", page)
        self.assertIn("¥0.50", page)

    def test_an_unfinished_run_is_called_out(self):
        """有 run_start 没 run_end = 被容器杀掉了，那几轮的钱多半白花了。"""
        page = self._page([self._run(ended_at=None, exit_code=None)])
        self.assertIn("没跑完", page)
        self.assertIn("服务中途重启", page)
        self.assertIn("连着两轮这样截图给技术", page)
        self.assertNotIn("OOM", page)

    def test_a_tripped_breaker_is_shown(self):
        run = self._run()
        run.tables = [railway.TableRun(label="A", breaker_tripped=True)]
        page = self._page([run])
        self.assertIn("取不到的太多，提前停了", page)
        self.assertNotIn("熔断", page[page.index("<h2 id=s-runs>"):])

    def test_failovers_are_surfaced(self):
        run = self._run()
        run.tables = [railway.TableRun(label="A", failovers=4)]
        self.assertIn("4 次改走备用通道", self._page([run]))

    def test_log_error_is_shown_without_hiding_the_runs(self):
        page = self._page([self._run()], log_error="429 限流")
        self.assertIn("429 限流", page)
        self.assertIn("¥0.50", page)

    def test_run_fields_are_escaped(self):
        page = self._page([self._run(error="<script>alert(1)</script>")])
        self.assertNotIn("<script>alert(1)</script>", page)


class TestUnknownEstimateIsNotZero(unittest.TestCase):
    """缺「最近检查时间」列时，`load_rows` 直接 return []，于是「到期待刷」
    和「预计花费」都是 0——而真相是**算不出来**。

    这个 0 出现的时机恰恰最危险：把那一列建出来之后全表都会判到期，
    而人刚刚才看着 0 放下心来。
    """

    def _snap(self, drop_last_updated):
        from xhsearch import schema as schema_mod
        settings = Settings()
        meta = {}
        for name, allowed, _l, options, _n in schema_mod.expected_schema(settings):
            if drop_last_updated and name == settings.fields.last_updated:
                continue
            meta[name] = {"type": allowed[0], "ui_type": "",
                          "options": list(options) if options else None}

        class Table:
            app_token, table_id = "t", "tb"

            def fields_meta(self):
                return meta

            def search(self, fields, *, filter_spec=None, **kwargs):
                return [{"record_id": "r1", "fields": {
                    settings.fields.link: "https://www.xiaohongshu.com/explore/aa",
                    settings.fields.monitoring: True}}]

        return panel.collect([("A", Table())], settings, {}, now=NOW).projects[0]

    def test_missing_column_blocks_the_estimate(self):
        snap = self._snap(drop_last_updated=True)
        self.assertTrue(snap.estimate_blocked)
        self.assertIn("算不出来", snap.estimate_blocked)

    def test_a_healthy_table_estimates_normally(self):
        self.assertEqual(self._snap(drop_last_updated=False).estimate_blocked, "")

    def test_the_card_says_so_instead_of_showing_a_number(self):
        snap = self._snap(drop_last_updated=True)
        page = panel_view.overview_page(
            overview=summary.Overview(projects=[snap], generated_at=NOW),
            error="", fetched_at=NOW.timestamp(), config=config(), csrf="t")
        self.assertIn("无法估算", page)
        self.assertNotIn("≈ ¥0.00", page)

    def test_the_top_bar_flags_that_the_total_is_only_a_lower_bound(self):
        blocked = summary.ProjectSnapshot(label="A", app_token="t", table_id="tb",
                                          estimate_blocked="缺列")
        fine = summary.ProjectSnapshot(label="B", app_token="t2", table_id="tb2",
                                       due_yuan=3.0)
        overview = summary.Overview(projects=[blocked, fine], generated_at=NOW)
        self.assertEqual([p.label for p in overview.unestimatable], ["A"])
        page = panel_view.overview_page(
            overview=overview, error="", fetched_at=NOW.timestamp(),
            config=config(), csrf="t")
        self.assertIn("算不出", page)


class TestMissingPublishTimeOnTheCard(unittest.TestCase):
    """「没填发布时间」这一行有就说、没有就一个字都不占。

    它不是覆盖度（「还没配」），是「这些行在空转」——帖龄算不出来就
    永远跨不过归档线，会按最快的一档一直刷下去。
    """

    def _page(self, count: int) -> str:
        snap = summary.ProjectSnapshot(label="A", app_token="t", table_id="tb",
                                       total_rows=9, missing_publish_time_rows=count)
        return panel_view.overview_page(
            overview=summary.Overview(projects=[snap], generated_at=NOW),
            error="", fetched_at=NOW.timestamp(), config=config(), csrf="t")

    def test_the_card_shows_the_count_and_why_it_matters(self):
        page = self._page(3)
        self.assertIn("没填发布时间", page)
        self.assertIn("3 行", page)
        self.assertIn("不巡查", page)

    def test_zero_takes_no_space_at_all(self):
        self.assertNotIn("没填发布时间", self._page(0))


class TestProjectRoutes(unittest.TestCase):
    """项目页的写路径。它们改的是**注册表**（这套东西自己的配置存储），
    以及业务表的**结构**（只追加）——业务表的数据一个字都不碰。
    """

    def _projects(self, **overrides):
        cfg = config()
        cfg.registry_target = "bascnREG:tblREG"
        cfg.app_id = "cli_x"
        cfg.app_secret = "s"
        for key, value in overrides.items():
            setattr(cfg, key, value)
        projects = panel.Projects(cfg, Settings(), log=lambda *a: None)
        # 「补齐缺的列」会读存的默认列顺序（「面板设置」）：给一份内存版的，别真去连飞书。
        projects._settings_store = FakeStore()
        return projects, cfg

    def test_disabled_until_the_registry_is_configured(self):
        cfg = config()
        cfg.app_id = "cli_x"
        projects = panel.Projects(cfg, Settings())
        self.assertFalse(projects.enabled)
        self.assertIn("找技术配", projects.why_disabled())
        self.assertNotIn("FEISHU_REGISTRY", projects.why_disabled())

    def test_missing_app_id_is_reported_distinctly(self):
        projects = panel.Projects(config(), Settings())
        self.assertEqual(panel.NOT_LINKED, projects.why_disabled())
        self.assertIn("还没接上飞书", projects.why_disabled())

    def test_enabled_when_both_are_set(self):
        projects, _ = self._projects()
        self.assertTrue(projects.enabled)

    def test_build_refuses_when_not_a_collaborator(self):
        """读不到字段列表就不该乱建列——先把提示给对。"""
        projects, _ = self._projects()
        with mock.patch.object(panel.feishu.Bitable, "fields_meta",
                               return_value=None):
            with self.assertRaises(panel.feishu.FeishuError) as ctx:
                projects.build("bascnA", "tblB")
        self.assertIn("添加文档应用", str(ctx.exception))

    def test_build_passes_the_option_switch_through(self):
        from xhsearch import provision as provision_mod
        for allowed in (False, True):
            projects, _ = self._projects(allow_option_patch=allowed)
            with mock.patch.object(panel.feishu.Bitable, "fields_meta",
                                   return_value={"x": {"type": 1, "ui_type": "",
                                                       "options": None}}), \
                 mock.patch.object(provision_mod, "build_missing") as built:
                projects.build("bascnA", "tblB")
            self.assertEqual(built.call_args.kwargs["allow_option_patch"], allowed)

    def test_remove_only_touches_the_registry_row(self):
        from xhsearch import registry as registry_mod
        projects, _ = self._projects()
        with mock.patch.object(registry_mod, "remove") as removed:
            projects.remove("rec1")
        self.assertEqual(removed.call_args[0][1], "rec1")


class FakeStore:
    """内存版的面板设置表。"""

    def __init__(self, **data):
        self.data = dict(data)

    def get_json(self, key, default):
        return self.data.get(key, default)

    def get_text(self, key):
        value = self.data.get(key)
        return None if value is None else json.dumps(value, ensure_ascii=False)

    def set_json(self, key, value):
        self.data[key] = value


class TestShareSettings(unittest.TestCase):
    """新建表给谁开权限：可管理只来自后台环境变量；可编辑的群在面板上选
    （存注册表 base 里），环境变量里配的群也认。"""

    def _projects(self, store=None, **overrides):
        from xhsearch import panel_settings
        cfg = config()
        cfg.registry_target = "bascnREG:tblREG"
        cfg.app_id = "cli_x"
        cfg.app_secret = "s"
        for key, value in overrides.items():
            setattr(cfg, key, value)
        projects = panel.Projects(cfg, Settings(), log=lambda *a: None)
        projects._settings_store = store or FakeStore()
        return projects, panel_settings

    def test_state_merges_env_and_panel_and_says_which_is_which(self):
        store = FakeStore(**{"share.editor_chats": [{"chat_id": "oc_1", "name": "运营群"}]})
        projects, _ = self._projects(store, table_managers=("13800008888",),
                                     table_editor_chats=("oc_env",), table_owner="")
        state = projects.share_state()
        self.assertEqual(state["managers_count"], 1)
        self.assertEqual([(c["chat_id"], c["name"], c["source"]) for c in state["editor_chats"]],
                         [("oc_env", "", "env"), ("oc_1", "运营群", "panel")])
        plan = projects.share_plan()
        self.assertEqual(plan.managers, ("13800008888",))
        self.assertEqual(plan.editor_chats, ("oc_env", "oc_1"))
        self.assertEqual(plan.label("oc_1"), "运营群")
        self.assertEqual(plan.label("oc_env"), "oc_env")

    def test_the_browser_never_learns_who_the_managers_are(self):
        """手机号 / 邮箱是个人信息，面板口令又是运营共用的。share_state 是原样
        送进浏览器的 JSON——里面只能有数量，不能有号码、邮箱、open_id。"""
        projects, _ = self._projects(table_managers=("13800008888", "manager@x.com"),
                                     table_owner="ou_boss")
        state = projects.share_state()
        dumped = json.dumps(state, ensure_ascii=False)
        for secret in ("13800008888", "manager@x.com", "ou_boss"):
            self.assertNotIn(secret, dumped, f"{secret} 被送到了浏览器")
        self.assertEqual(state["managers_count"], 2)
        self.assertTrue(state["owner_configured"])
        self.assertNotIn("managers", state)
        self.assertNotIn("owner", state)

    def test_the_count_is_deduplicated_like_the_plan(self):
        """同一个人写了两遍时，面板说「已配 2 人」而实际只开一个——
        数数和真正开权限必须用同一份清单。"""
        projects, _ = self._projects(
            table_managers=("13800008888", "13800008888", "manager@x.com"))
        self.assertEqual(projects.share_state()["managers_count"], 2)
        self.assertEqual(projects.share_plan().managers,
                         ("13800008888", "manager@x.com"))

    def test_managers_come_only_from_the_backend(self):
        """面板口令是运营共用的：面板上要是能加可管理的人，谁拿到口令谁就能给
        自己开所有新表的管理权。所以设置表里就算有人塞了一份，也不认。"""
        store = FakeStore(**{"share.managers": [{"id": "ou_evil", "label": "x"}]})
        projects, _ = self._projects(store, table_managers=())
        self.assertEqual(projects.share_state()["managers_count"], 0)
        self.assertEqual(projects.share_plan().managers, ())
        self.assertFalse(hasattr(projects, "add_manager"))
        self.assertFalse(hasattr(projects, "remove_manager"))

    def test_chats_are_replaced_as_a_whole_and_must_be_oc_ids(self):
        projects, ps = self._projects()
        state = projects.set_editor_chats([{"chat_id": "oc_1", "name": "运营群"},
                                           {"chat_id": "oc_1", "name": "运营群"},
                                           "garbage"])
        self.assertEqual(projects._settings_store.data[ps.KEY_EDITOR_CHATS],
                         [{"chat_id": "oc_1", "name": "运营群"}])
        self.assertEqual(state["editor_chats"][0]["name"], "运营群")
        with self.assertRaises(ValueError):
            projects.set_editor_chats([{"chat_id": "运营群"}])
        projects.set_editor_chats([])
        self.assertEqual(projects._settings_store.data[ps.KEY_EDITOR_CHATS], [])

    def test_apply_uses_the_merged_plan_on_an_existing_table(self):
        from xhsearch import provision as provision_mod
        from xhsearch import registry as registry_mod
        store = FakeStore(**{"share.editor_chats": [{"chat_id": "oc_1", "name": "运营群"}]})
        projects, _ = self._projects(store, table_managers=("boss@x.com",))
        known = [registry_mod.Entry(label="旧表", target="bascnOLD:tblA",
                                    app_token="bascnOLD", table_id="tblA")]
        with mock.patch.object(panel.Projects, "list", return_value=known), \
             mock.patch.object(provision_mod, "share_table",
                               return_value=provision_mod.ShareResult(granted=["x"])) as shared:
            result = projects.apply_share("bascnOLD")
        self.assertEqual(result.granted, ["x"])
        _workspace, app_token, plan = shared.call_args[0]
        self.assertEqual(app_token, "bascnOLD")
        self.assertEqual(plan.managers, ("boss@x.com",))
        self.assertEqual(plan.editor_chats, ("oc_1",))
        with self.assertRaises(ValueError):
            projects.apply_share("")

    def test_apply_refuses_a_table_that_is_not_in_the_registry(self):
        """面板口令是运营共用的：不查清单的话，知道任何一个应用能管的 base 的
        app_token，就能把配好的群和人加到那个 base 上去。"""
        from xhsearch import provision as provision_mod
        from xhsearch import registry as registry_mod
        projects, _ = self._projects(table_managers=("boss@x.com",))
        known = [registry_mod.Entry(label="旧表", target="bascnOLD:tblA",
                                    app_token="bascnOLD", table_id="tblA")]
        with mock.patch.object(panel.Projects, "list", return_value=known), \
             mock.patch.object(provision_mod, "share_table") as shared:
            with self.assertRaises(ValueError) as ctx:
                projects.apply_share("bascnSOMEONE_ELSES")
        shared.assert_not_called()
        self.assertIn("不在监控清单里", str(ctx.exception))

    def test_the_store_lives_in_the_registry_base(self):
        projects = panel.Projects(self._projects()[0].config, Settings(), log=lambda *a: None)
        self.assertEqual(projects._store().app_token, "bascnREG")


class TestProjectRoutesOverHttp(unittest.TestCase):
    """路由层：鉴权、CSRF、错误翻译。"""

    @classmethod
    def setUpClass(cls):
        quiet = mock.patch.object(panel.PanelHandler, "log_message",
                                  lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)

        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32,
                                       port=0, cache_seconds=999)
        cls.config.registry_target = "bascnREG:tblREG"
        cls.config.app_id = "cli_x"
        cls.config.app_secret = "s"
        cls.actions = mock.Mock(spec=panel.Projects)
        cls.actions.enabled = True
        cls.actions.why_disabled.return_value = ""
        cls.actions.list.return_value = []
        cache = panel.Cache(lambda: summary.Overview(projects=[]), ttl=999)
        cache.refresh()
        cls.cache = cache
        cls.server = panel.build_server(cls.config, cache, projects=cls.actions,
                                        host="127.0.0.1")
        cls.port = cls.server.server_address[1]
        cls.thread = __import__("threading").Thread(
            target=cls.server.serve_forever, kwargs={"poll_interval": 0.05},
            daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.cache.stop()

    def setUp(self):
        self.actions.reset_mock()
        self.actions.enabled = True
        self.actions.list.return_value = []

    def _call(self, path, *, data=None, headers=None, method=None):
        import urllib.error
        import urllib.request
        req = urllib.request.Request(f"http://localhost:{self.port}{path}",
                                     data=data, headers=headers or {}, method=method)
        try:
            resp = urllib.request.urlopen(req, timeout=5)
            return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")

    def _login(self):
        import urllib.error
        import urllib.request

        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(_NoRedirect)
        req = urllib.request.Request(f"http://localhost:{self.port}/login",
                                     data=b"password=" + GOOD_PASSWORD.encode())
        try:
            resp = opener.open(req, timeout=5)
            cookie = resp.headers.get("Set-Cookie") or ""
        except urllib.error.HTTPError as exc:
            cookie = exc.headers.get("Set-Cookie") or ""
        token = cookie.split("=", 1)[1].split(";")[0]
        return {"Cookie": f"{panel.COOKIE_NAME}={token}",
                panel.CSRF_HEADER: panel.csrf_token(self.config, token),
                "Content-Type": "application/json"}

    def test_listing_needs_a_session(self):
        self.assertEqual(self._call("/api/projects")[0], 401)

    def test_writes_need_a_session(self):
        status, _ = self._call("/api/projects/remove", data=b"{}", method="POST")
        self.assertEqual(status, 401)

    def test_writes_need_the_csrf_header(self):
        headers = self._login()
        headers.pop(panel.CSRF_HEADER)
        status, _ = self._call("/api/projects/remove", data=b'{"record_id":"r"}',
                               headers=headers, method="POST")
        self.assertEqual(status, 403)

    def test_a_valid_remove_reaches_the_action_layer(self):
        status, _ = self._call("/api/projects/remove", data=b'{"record_id":"rec9"}',
                               headers=self._login(), method="POST")
        self.assertEqual(status, 200)
        self.actions.remove.assert_called_once_with("rec9")

    def test_blue_word_excludes_are_saved_from_the_panel(self):
        self.actions.set_blue_word_excludes.return_value = {
            "words": ["竞品K", "rivalb"], "created_columns": []}
        status, body = self._call("/api/projects/excludes",
                                  data=json.dumps({"record_id": "rec9", "text": "竞品K、rivalb"}).encode(),
                                  headers=self._login(), method="POST")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["words"], ["竞品K", "rivalb"])
        self.actions.set_blue_word_excludes.assert_called_with("rec9", "竞品K、rivalb")

    def test_blue_word_excludes_must_be_text(self):
        status, _ = self._call("/api/projects/excludes",
                               data=json.dumps({"record_id": "rec9", "text": ["竞品K"]}).encode(),
                               headers=self._login(), method="POST")
        self.assertEqual(status, 400)

    def test_create_passes_the_template_and_defaults_to_full(self):
        self.actions.create.return_value = {"target": "b:t", "columns": 37}
        status, body = self._call(
            "/api/projects/create", data=json.dumps({"name": "甲"}).encode(),
            headers=self._login(), method="POST")
        self.assertEqual(status, 200)
        self.actions.create.assert_called_with("甲", template="full")
        self.assertEqual(json.loads(body)["created"]["columns"], 37)
        # 只建必备列的模板停用了（表要求统一）：点名要它就是 400，一列都不建。
        self.actions.create.reset_mock()
        status, body = self._call("/api/projects/create",
                                  data=json.dumps({"name": "乙", "template": "monitor"}).encode(),
                                  headers=self._login(), method="POST")
        self.assertEqual(status, 400)
        self.actions.create.assert_not_called()

    def test_listing_chats_is_read_only_and_needs_a_session(self):
        self.assertEqual(self._call("/api/chats")[0], 401)
        self.actions.list_chats.return_value = [{"chat_id": "oc_1", "name": "运营群"}]
        status, body = self._call("/api/chats", headers=self._login())
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["chats"][0]["chat_id"], "oc_1")

    def test_share_state_needs_a_session_and_is_read_only(self):
        self.assertEqual(self._call("/api/share")[0], 401)
        self.actions.share_state.return_value = {"managers_count": 1, "editor_chats": [],
                                                 "owner_configured": False}
        status, body = self._call("/api/share", headers=self._login())
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["share"]["managers_count"], 1)

    def test_share_writes_reach_the_action_layer(self):
        self.actions.set_editor_chats.return_value = {"ok": 1}
        headers = self._login()
        status, body = self._call("/api/projects/share_chats",
                                  data=json.dumps({"chats": [{"chat_id": "oc_1", "name": "群"}]}).encode(),
                                  headers=headers, method="POST")
        self.assertEqual(status, 200)
        self.actions.set_editor_chats.assert_called_with([{"chat_id": "oc_1", "name": "群"}])
        status, _ = self._call("/api/projects/share_chats", data=b'{"chats": "x"}',
                               headers=headers, method="POST")
        self.assertEqual(status, 400)

    def test_there_is_no_route_to_add_a_manager(self):
        """可管理的人只在后台环境变量里定：面板上没有这条路，连动作都没有。"""
        status, _ = self._call("/api/projects/share_manager",
                               data=json.dumps({"who": "13800000000"}).encode(),
                               headers=self._login(), method="POST")
        self.assertEqual(status, 404)

    def test_share_apply_reports_granted_and_failures(self):
        from xhsearch import provision as provision_mod
        self.actions.apply_share.return_value = provision_mod.ShareResult(
            granted=["群 运营群 可编辑"], failures=["给「x」开可管理失败：nope"])
        status, body = self._call("/api/projects/share_apply",
                                  data=json.dumps({"app_token": "bascnOLD"}).encode(),
                                  headers=self._login(), method="POST")
        self.assertEqual(status, 200)
        self.actions.apply_share.assert_called_with("bascnOLD")
        payload = json.loads(body)
        self.assertEqual(payload["granted"], ["群 运营群 可编辑"])
        self.assertFalse(payload["ok"])

    def test_listing_chats_translates_the_missing_scope(self):
        self.actions.list_chats.side_effect = feishu.FeishuError(99991672, "no scope")
        status, body = self._call("/api/chats", headers=self._login())
        self.assertEqual(status, 400)
        self.assertIn("im:chat:readonly", body)

    def test_create_refuses_an_unknown_template(self):
        status, body = self._call(
            "/api/projects/create",
            data=json.dumps({"name": "甲", "template": "everything"}).encode(),
            headers=self._login(), method="POST")
        self.assertEqual(status, 400)
        self.assertIn("template", body)
        self.actions.create.assert_not_called()

    def test_a_bad_link_becomes_a_400_with_the_reason(self):
        from xhsearch import tablespec
        self.actions.check.side_effect = tablespec.BadTarget("这一项看不懂")
        status, body = self._call("/api/projects/check",
                                  data=b'{"label":"x","target":"junk"}',
                                  headers=self._login(), method="POST")
        self.assertEqual(status, 400)
        self.assertIn("看不懂", body)

    def test_build_hands_back_the_manual_step_and_each_failure(self):
        """补齐把「数据整理」建出来之后，挂 AI 捷径那一步要跟着结果回到页面上；
        没建成的也要逐条回来——光一句「N 处失败」没法修。"""
        from xhsearch import provision as provision_mod
        # reset_mock() 不清 side_effect：别的用例给 build 装的报错会留下来。
        self.actions.build.side_effect = None
        self.actions.build.return_value = provision_mod.BuildResult(
            created=["数据整理"], failures=["「曝光量」没建：它要引用「数据整理」"],
            manual_steps=[{"column": "数据整理", "step": "挂捷径", "paste": "指令原文"}])
        status, body = self._call("/api/projects/build",
                                  data=b'{"app_token":"a","table_id":"t"}',
                                  headers=self._login(), method="POST")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["manual_steps"][0]["paste"], "指令原文")
        self.assertEqual(payload["failures"], ["「曝光量」没建：它要引用「数据整理」"])

    def test_build_passes_the_choices_through_and_hands_back_what_is_pending(self):
        """缺「文案」、表里有「正文」：第一次点交回去让人选，选完带着选择再点一次。"""
        from xhsearch import provision as provision_mod
        self.actions.build.side_effect = None
        self.actions.build.return_value = provision_mod.BuildResult(
            created=["素人编号"], renamed=[("笔记内容", "文案")],
            pending=[provision_mod.Conflict("作者", "单选", "达人", "单选", can_rename=False,
                                            why_not="单选 / 多选列改名……")],
            left_alone=["方向"], waiting=["「曝光量」要引用「数据整理」"])
        choices = {"文案": {"action": "rename", "from": "笔记内容"}, "方向": {"action": "skip"}}
        status, body = self._call(
            "/api/projects/build",
            data=json.dumps({"app_token": "a", "table_id": "t", "decisions": choices},
                            ensure_ascii=False).encode(),
            headers=self._login(), method="POST")
        self.assertEqual(status, 200)
        self.actions.build.assert_called_with("a", "t", decisions=choices)
        payload = json.loads(body)
        self.assertEqual(payload["renamed"], [{"from": "笔记内容", "to": "文案"}])
        self.assertEqual(payload["pending"][0]["existing"], "达人")
        self.assertFalse(payload["pending"][0]["can_rename"])
        self.assertEqual(payload["left_alone"], ["方向"])
        self.assertEqual(len(payload["waiting"]), 1)

    def test_build_refuses_choices_it_does_not_understand(self):
        for bad in ([1], {"文案": "rename"}, {"文案": {"action": "delete"}}):
            with self.subTest(bad):
                status, _ = self._call(
                    "/api/projects/build",
                    data=json.dumps({"app_token": "a", "table_id": "t", "decisions": bad}).encode(),
                    headers=self._login(), method="POST")
                self.assertEqual(status, 400)

    def test_a_feishu_error_carries_its_remedy(self):
        """面板要把「怎么修」摆在错误旁边，而不是让人从报错文本里自己找。"""
        self.actions.build.side_effect = panel.feishu.FeishuError(
            1254302, "no permission", "这张表开了「高级权限」")
        status, body = self._call("/api/projects/build",
                                  data=b'{"app_token":"a","table_id":"t"}',
                                  headers=self._login(), method="POST")
        self.assertEqual(status, 400)
        self.assertIn("高级权限", body)

    def test_a_non_json_body_is_rejected_cleanly(self):
        status, body = self._call("/api/projects/add", data=b"not json",
                                  headers=self._login(), method="POST")
        self.assertEqual(status, 400)
        self.assertIn("JSON", body)

    def test_an_unknown_action_is_404(self):
        status, _ = self._call("/api/projects/frobnicate", data=b"{}",
                               headers=self._login(), method="POST")
        self.assertEqual(status, 404)

    def test_oversized_body_is_still_capped(self):
        status, _ = self._call("/api/projects/add", data=b"{" + b"x" * 70000,
                               headers=self._login(), method="POST")
        self.assertEqual(status, 413)

    def _token_of(self, body: bytes) -> str:
        self._call("/api/projects/add", data=body,
                   headers=self._login(), method="POST")
        return self.actions.add.call_args.kwargs["client_token"]

    def assertCanonicalUuid(self, token: str) -> None:
        """规范形式 8-4-4-4-12，**而且版本位是 4**。

        飞书文档的原话是「格式为标准的 uuidv4」，不合规报 1254037。
        判据放松任何一格，这条测试就又没有牙：解析器收没有连字符的
        十六进制串，规范形式又收 UUIDv5——两次线上失败正好各占一样。
        """
        parsed = uuid.UUID(token)
        self.assertEqual(str(parsed), token, f"不是规范 UUID：{token!r}")
        self.assertEqual(parsed.version, 4,
                         f"飞书要 uuidv4，这个是 v{parsed.version}：{token!r}")

    def test_add_generates_an_idempotency_key_when_absent(self):
        """**必须是合法 UUID**，不是「非空就行」。

        飞书的 client_token 只吃标准 UUID，格式不对整条 batch_create 就报
        `Invalid client token, make sure that it complies with the specification.`
        原来这条只断言非空——空串会红，而线上真正送过去的那个
        `add-https://…?table=…-中文` 全绿。它就是这次漏网的直接原因。
        """
        self.assertCanonicalUuid(self._token_of(b'{"label":"x","target":"a:b"}'))

    def test_the_key_the_browser_sends_is_normalised_not_passed_through(self):
        """前端那个键是按 (target, label) 拼的，带 `://`、`?`、空格、中文。

        它是**幂等语义的种子**，不是 token 本身——原样透传给飞书就是这次的错。
        """
        raw = ("add-https://example.feishu.cn/base/bascnEXAMPLE"
               "?table=tblXXXX-HATHERINE 素人执行表单")
        token = self._token_of(json.dumps(
            {"label": "HATHERINE 素人执行表单", "target": "a:b",
             "client_token": raw}).encode())
        self.assertCanonicalUuid(token)
        self.assertNotEqual(token, raw)

    def test_the_same_add_twice_keeps_the_same_key(self):
        """连点两次「加」不该多出两行——归一化不能把幂等性弄丢。"""
        raw = json.dumps({"label": "甲", "target": "a:b",
                          "client_token": "add-a:b-甲"}).encode()
        other = json.dumps({"label": "乙", "target": "a:b",
                            "client_token": "add-a:b-乙"}).encode()
        self.assertEqual(self._token_of(raw), self._token_of(raw))
        self.assertNotEqual(self._token_of(raw), self._token_of(other))

    def test_disabled_projects_explain_why(self):
        self.actions.enabled = False
        self.actions.why_disabled.return_value = "还没配 FEISHU_REGISTRY"
        status, body = self._call("/api/projects/add", data=b"{}",
                                  headers=self._login(), method="POST")
        self.assertEqual(status, 400)
        self.assertIn("FEISHU_REGISTRY", body)


class TestQueueing(unittest.TestCase):
    """勾「排队刷新」。面板自己一个付费请求都不发——勾上之后 cron 五分钟内
    接手，和运营手工勾同一条路，同样受 MAX_RECORDS_PER_RUN 约束。"""

    def _queueing(self):
        cfg = config()
        cfg.app_id, cfg.app_secret = "cli_x", "s"
        return panel.Queueing(cfg, Settings(), log=lambda *a: None)

    def _meta(self, queued_type=7, present=True):
        f = Settings().fields
        meta = {f.link: {"type": 1, "ui_type": "", "options": None}}
        if present:
            meta[f.queued] = {"type": queued_type, "ui_type": "", "options": None}
        return meta

    def test_writes_only_the_queued_column(self):
        captured = {}

        def batch_update(self, updates, **kwargs):
            captured["updates"] = updates
            return len(updates)

        with mock.patch.object(panel.feishu.Bitable, "fields_meta",
                               return_value=self._meta()), \
             mock.patch.object(panel.feishu.Bitable, "batch_update", batch_update):
            result = self._queueing().queue("bascnA", "tblB", ["r1", "r2"])
        self.assertEqual(result.queued, 2)
        for update in captured["updates"]:
            self.assertEqual(list(update["fields"]), [Settings().fields.queued])
            self.assertIs(update["fields"][Settings().fields.queued], True)

    def test_refuses_when_the_column_is_missing(self):
        with mock.patch.object(panel.feishu.Bitable, "fields_meta",
                               return_value=self._meta(present=False)):
            with self.assertRaises(panel.feishu.FeishuError) as ctx:
                self._queueing().queue("bascnA", "tblB", ["r1"])
        self.assertIn("先在面板上把它建出来", str(ctx.exception))

    def test_refuses_when_the_column_is_not_a_checkbox(self):
        """勾上去会写失败，不如提前说清。"""
        with mock.patch.object(panel.feishu.Bitable, "fields_meta",
                               return_value=self._meta(queued_type=1)):
            with self.assertRaises(panel.feishu.FeishuError) as ctx:
                self._queueing().queue("bascnA", "tblB", ["r1"])
        self.assertIn("不是复选框", str(ctx.exception))

    def test_refuses_when_not_a_collaborator(self):
        with mock.patch.object(panel.feishu.Bitable, "fields_meta",
                               return_value=None):
            with self.assertRaises(panel.feishu.FeishuError) as ctx:
                self._queueing().queue("bascnA", "tblB", ["r1"])
        self.assertIn("添加文档应用", str(ctx.exception))

    def test_an_empty_list_touches_nothing(self):
        with mock.patch.object(panel.feishu.Bitable, "fields_meta") as meta:
            self.assertEqual(self._queueing().queue("a", "b", []).queued, 0)
        meta.assert_not_called()

    def test_row_level_failures_are_reported_not_swallowed(self):
        def batch_update(self, updates, *, errors=None, **kwargs):
            errors.append(("r2", panel.feishu.FeishuError(1254043, "行没了")))
            return 1
        with mock.patch.object(panel.feishu.Bitable, "fields_meta",
                               return_value=self._meta()), \
             mock.patch.object(panel.feishu.Bitable, "batch_update", batch_update):
            result = self._queueing().queue("bascnA", "tblB", ["r1", "r2"])
        self.assertEqual(result.queued, 1)
        self.assertIn("行没了", result.failures[0])
        # 前端只给真勾上的行标「排队中」：失败的那行不能在里面
        self.assertEqual(result.record_ids, ["r1"])


class TestQueueRoute(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        quiet = mock.patch.object(panel.PanelHandler, "log_message",
                                  lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)
        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32,
                                       port=0, cache_seconds=999)
        cls.config.app_id, cls.config.app_secret = "cli_x", "s"
        cls.queueing = mock.Mock(spec=panel.Queueing)
        cls.queueing.queue.return_value = panel.QueueResult(queued=1)
        cache = panel.Cache(lambda: summary.Overview(projects=[]), ttl=999)
        cache.refresh()
        cls.cache = cache
        cls.server = panel.build_server(cls.config, cache, queueing=cls.queueing,
                                        host="127.0.0.1")
        cls.port = cls.server.server_address[1]
        __import__("threading").Thread(
            target=cls.server.serve_forever, kwargs={"poll_interval": 0.05},
            daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.cache.stop()

    def setUp(self):
        self.queueing.reset_mock()
        self.queueing.queue.return_value = panel.QueueResult(queued=1)

    def _call(self, data, headers=None):
        import urllib.error
        import urllib.request
        req = urllib.request.Request(f"http://localhost:{self.port}/api/queue",
                                     data=data, headers=headers or {}, method="POST")
        try:
            resp = urllib.request.urlopen(req, timeout=5)
            return resp.status, resp.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    def _auth(self):
        import urllib.error
        import urllib.request

        class _NR(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(_NR)
        req = urllib.request.Request(f"http://localhost:{self.port}/login",
                                     data=b"password=" + GOOD_PASSWORD.encode())
        try:
            cookie = opener.open(req, timeout=5).headers.get("Set-Cookie")
        except urllib.error.HTTPError as exc:
            cookie = exc.headers.get("Set-Cookie")
        token = cookie.split("=", 1)[1].split(";")[0]
        return {"Cookie": f"{panel.COOKIE_NAME}={token}",
                panel.CSRF_HEADER: panel.csrf_token(self.config, token)}

    def test_needs_a_session_and_a_csrf_header(self):
        self.assertEqual(self._call(b'{"rows":[]}')[0], 401)
        auth = self._auth()
        auth.pop(panel.CSRF_HEADER)
        self.assertEqual(self._call(b'{"rows":[]}', auth)[0], 403)

    def test_groups_rows_by_table(self):
        """飞书官方建议同一张表同一时刻只做一个写操作。"""
        body = ('{"rows":[{"app_token":"a","table_id":"t1","record_id":"r1"},'
                '{"app_token":"a","table_id":"t1","record_id":"r2"},'
                '{"app_token":"b","table_id":"t2","record_id":"r3"}]}')
        status, _ = self._call(body.encode(), self._auth())
        self.assertEqual(status, 200)
        self.assertEqual(self.queueing.queue.call_count, 2)
        first = self.queueing.queue.call_args_list[0][0]
        self.assertEqual(first[2], ["r1", "r2"])

    def test_a_huge_selection_is_refused(self):
        """一次「全选」勾几千行 = 下一轮直接顶穿预算。"""
        rows = [{"app_token": "a", "table_id": "t", "record_id": f"r{i}"}
                for i in range(panel.MAX_QUEUE_ROWS + 1)]
        status, body = self._call(json.dumps({"rows": rows}).encode(), self._auth())
        self.assertEqual(status, 400)
        self.assertIn(str(panel.MAX_QUEUE_ROWS), body)
        self.queueing.queue.assert_not_called()

    def test_one_broken_table_does_not_lose_the_others(self):
        self.queueing.queue.side_effect = [
            panel.feishu.FeishuError(-1, "权限没了"),
            panel.QueueResult(queued=2)]
        body = ('{"rows":[{"app_token":"a","table_id":"t1","record_id":"r1"},'
                '{"app_token":"b","table_id":"t2","record_id":"r2"}]}')
        status, out = self._call(body.encode(), self._auth())
        self.assertEqual(status, 200)
        self.assertIn("权限没了", out)
        self.assertIn('"queued": 2', out)

    def test_malformed_rows_are_skipped_not_fatal(self):
        body = ('{"rows":["junk",{"app_token":"","table_id":"t","record_id":"r"},'
                '{"app_token":"a","table_id":"t","record_id":"ok"}]}')
        status, _ = self._call(body.encode(), self._auth())
        self.assertEqual(status, 200)
        self.assertEqual(self.queueing.queue.call_args[0][2], ["ok"])

    def test_a_bad_body_is_a_400(self):
        self.assertEqual(self._call(b"not json", self._auth())[0], 400)
        self.assertEqual(self._call(b'{"nope":1}', self._auth())[0], 400)


if __name__ == "__main__":
    unittest.main()


class TestCacheRefreshWaitsForTheOneInFlight(unittest.TestCase):
    """停用一张表之后紧接着 refresh()，撞上后台正在跑的那趟（它读注册表时
    那张表还是启用的）。原来的写法是「有人在跑就直接返回」——空手而归，
    页面重载后那张表照样在，看着就像停用没生效。"""

    def _blocking_cache(self):
        import threading
        import time
        entered, release, calls = threading.Event(), threading.Event(), []

        def produce():
            calls.append(time.monotonic())
            if len(calls) == 1:
                entered.set()
                release.wait(5)
            return summary.Overview(projects=[])

        return panel.Cache(produce, ttl=999), entered, release, calls

    def test_a_refresh_asked_mid_flight_still_gets_a_fresh_snapshot(self):
        import threading
        import time
        cache, entered, release, calls = self._blocking_cache()
        first = threading.Thread(target=cache.refresh)
        first.start()
        self.assertTrue(entered.wait(5))
        second = threading.Thread(target=cache.refresh)
        second.start()
        time.sleep(0.05)
        self.assertTrue(second.is_alive(), "第二个调用者不该空手而归")
        release.set()
        first.join(5)
        second.join(5)
        self.assertEqual(len(calls), 2,
                         "第一趟跑完必须再补一趟——它开跑时读到的世界可能已经变了")

    def test_everyone_who_waited_shares_one_follow_up_refresh(self):
        """五个人同时点「重新取数」撞上正在跑的那趟：只补跑一趟，不是五趟。"""
        import threading
        import time
        cache, entered, release, calls = self._blocking_cache()
        first = threading.Thread(target=cache.refresh)
        first.start()
        self.assertTrue(entered.wait(5))
        waiters = [threading.Thread(target=cache.refresh) for _ in range(5)]
        for w in waiters:
            w.start()
        time.sleep(0.1)
        release.set()
        first.join(5)
        for w in waiters:
            w.join(5)
        self.assertEqual(len(calls), 2)


class TestQueueRefusesTablesNotUnderWatch(unittest.TestCase):
    """勾「排队刷新」只给还在监控中的表。给停用/已移除/配置有误的表勾，
    勾会写进飞书、面板回「等 cron 接手」，然后永远没人来接——那句话是假的，
    而且那些勾会悬着，哪天一启用就集中花一笔钱。"""

    @classmethod
    def setUpClass(cls):
        from xhsearch import registry as registry_mod
        quiet = mock.patch.object(panel.PanelHandler, "log_message",
                                  lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)
        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32,
                                       port=0, cache_seconds=999)
        cls.config.app_id, cls.config.app_secret = "cli_x", "s"
        cls.queueing = mock.Mock(spec=panel.Queueing)
        cls.queueing.queue.return_value = panel.QueueResult(queued=1)

        def entry(label, table_id, enabled, problem=""):
            e = registry_mod.Entry(record_id="r-" + table_id, label=label,
                                   target="bascnA:" + table_id, enabled=enabled,
                                   app_token="bascnA", table_id=table_id)
            e.problem = problem
            return e
        cls.projects = mock.Mock()
        cls.projects.enabled = True
        cls.entries = [entry("在管", "tblON", True),
                       entry("停了", "tblOFF", False),
                       entry("坏的", "tblBAD", True, "「表格链接」是空的")]
        cls.projects.list.return_value = cls.entries
        cache = panel.Cache(lambda: summary.Overview(projects=[]), ttl=999)
        cache.refresh()
        cls.cache = cache
        cls.server = panel.build_server(cls.config, cache, queueing=cls.queueing,
                                        projects=cls.projects, host="127.0.0.1")
        cls.port = cls.server.server_address[1]
        __import__("threading").Thread(
            target=cls.server.serve_forever, kwargs={"poll_interval": 0.05},
            daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.cache.stop()

    def setUp(self):
        self.queueing.reset_mock()
        self.queueing.queue.side_effect = None
        self.queueing.queue.return_value = panel.QueueResult(queued=1, record_ids=["r1"])
        self.projects.list.side_effect = None
        self.projects.list.return_value = self.entries

    def _call(self, data, headers=None):
        import urllib.error
        import urllib.request
        req = urllib.request.Request(f"http://localhost:{self.port}/api/queue",
                                     data=data, headers=headers or {}, method="POST")
        try:
            resp = urllib.request.urlopen(req, timeout=5)
            return resp.status, resp.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    def _auth(self):
        import urllib.error
        import urllib.request

        class _NR(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(_NR)
        req = urllib.request.Request(f"http://localhost:{self.port}/login",
                                     data=b"password=" + GOOD_PASSWORD.encode())
        try:
            cookie = opener.open(req, timeout=5).headers.get("Set-Cookie")
        except urllib.error.HTTPError as exc:
            cookie = exc.headers.get("Set-Cookie")
        token = cookie.split("=", 1)[1].split(";")[0]
        return {"Cookie": f"{panel.COOKIE_NAME}={token}",
                panel.CSRF_HEADER: panel.csrf_token(self.config, token)}

    def test_only_the_table_still_under_watch_gets_written(self):
        body = ('{"rows":['
                '{"app_token":"bascnA","table_id":"tblON","record_id":"r1"},'
                '{"app_token":"bascnA","table_id":"tblOFF","record_id":"r2"},'
                '{"app_token":"bascnA","table_id":"tblOFF","record_id":"r3"},'
                '{"app_token":"bascnA","table_id":"tblBAD","record_id":"r4"},'
                '{"app_token":"bascnA","table_id":"tblGONE","record_id":"r5"}]}')
        status, text = self._call(body.encode(), self._auth())
        self.assertEqual(status, 200, text)
        payload = json.loads(text)
        # 真正写进飞书的只有还在监控中的那张
        self.assertEqual(self.queueing.queue.call_count, 1)
        self.assertEqual(self.queueing.queue.call_args[0][1], "tblON")
        self.assertEqual(payload["queued"], 1)
        # 前端只给这些 record_id 标「排队中」——被拒的表一行都不在里面
        self.assertEqual(payload["queued_records"], ["r1"])
        # 拒掉的三张各说清楚为什么、几行没勾
        joined = "\n".join(payload["skipped"])
        self.assertIn("「停了」已停用", joined)
        self.assertIn("这 2 行没勾", joined)
        self.assertIn("「坏的」配置有误", joined)
        self.assertIn("不在监控清单里", joined)
        self.assertNotIn("失败", joined, "拒勾是决定，不是写入失败，别混进 failures 的口径")
        # 移除、停用的表页面上本来不显示，勾得到就是页面过期了：说出来，并说刷新。
        # 配置有误跟页面新旧无关，刷新也没用，不能这么说。
        by_name = {line.split("」")[0].lstrip("「"): line for line in payload["skipped"]}
        for name in ("tblGONE", "停了"):
            self.assertIn("页面已过期", by_name[name])
            self.assertIn("刷新页面", by_name[name])
        self.assertNotIn("刷新", by_name["坏的"])

    def test_a_disabled_duplicate_row_does_not_shadow_the_live_one(self):
        """注册表允许同一张表「一行在用 + 一行停用的历史」（查重只看在用的行）。
        按 table_id 归并时在用的那行必须优先——不然一行历史就能把正在巡查的
        表拒成「已停用」。"""
        from xhsearch import registry as registry_mod
        live = self.entries[0]
        stale = registry_mod.Entry(record_id="r-old", label="在管（旧）",
                                   target="bascnA:tblON", enabled=False,
                                   app_token="bascnA", table_id="tblON")
        self.projects.list.return_value = [live, stale]      # 停用的历史排在后面
        body = '{"rows":[{"app_token":"bascnA","table_id":"tblON","record_id":"r1"}]}'
        status, text = self._call(body.encode(), self._auth())
        self.assertEqual(status, 200, text)
        self.assertEqual(self.queueing.queue.call_count, 1)
        self.assertEqual(json.loads(text)["skipped"], [])

    def test_rows_of_a_table_whose_write_blew_up_are_not_called_queued(self):
        """整表写炸的那几行只出现在 failures 里，绝不能出现在 queued_records 里
        ——前端按后者标「排队中」，标了就是替 cron 做一个它不会兑现的承诺。"""
        self.queueing.queue.side_effect = panel.feishu.FeishuError(99991663, "token 过期")
        body = '{"rows":[{"app_token":"bascnA","table_id":"tblON","record_id":"r1"}]}'
        status, text = self._call(body.encode(), self._auth())
        self.assertEqual(status, 200, text)
        payload = json.loads(text)
        self.assertEqual(payload["queued_records"], [])
        self.assertEqual(payload["queued"], 0)
        self.assertTrue(payload["failures"] and "token 过期" in payload["failures"][0])

    def test_an_unreadable_registry_refuses_everything(self):
        """确认不了这些表还在不在监控中，就一行都不勾——勾错了要悬到下次
        启用才发现，重试只是再点一下。"""
        self.projects.list.side_effect = RuntimeError("网络挂了")
        body = '{"rows":[{"app_token":"bascnA","table_id":"tblON","record_id":"r1"}]}'
        status, text = self._call(body.encode(), self._auth())
        self.assertEqual(status, 400)
        self.assertIn("注册表", json.loads(text)["error"])
        self.queueing.queue.assert_not_called()


class TestDisabledTablesAreSaidOutLoud(unittest.TestCase):
    """停用的表是从页面上整体消失的。不说一句，「停用了」和「读不到了」
    在运营眼里长得一模一样——而两者要做的事完全不同。"""

    def _page(self, overview):
        from xhsearch import panel_view
        cfg = panel.PanelConfig.from_env({
            "PANEL_PASSWORD": "a-long-enough-password",
            "FEISHU_DOMAIN": "https://x.feishu.cn"})
        return panel_view.overview_page(overview=overview, error="",
                                        fetched_at=0.0, config=cfg, csrf="tok")

    def _snap(self, **kwargs):
        base = dict(label="项目A", app_token="t", table_id="tb")
        base.update(kwargs)
        return summary.ProjectSnapshot(**base)

    def test_disabled_tables_are_listed_next_to_the_live_ones(self):
        page = self._page(summary.Overview(projects=[self._snap()],
                                           disabled_tables=["旧项目"]))
        self.assertIn("张表已停用：旧项目", page)
        self.assertIn("点「启用」", page)

    def test_all_disabled_is_not_reported_as_no_tables(self):
        """表都在，只是全停了。说「还没有一张可用的表」会把人引去加表。"""
        page = self._page(summary.Overview(projects=[], disabled_tables=["甲", "乙"]))
        self.assertIn("2 张表全都停用了", page)
        self.assertIn("甲、乙", page)
        self.assertNotIn("还没有一张可用的表", page)

    def test_truly_empty_registry_keeps_the_add_a_table_hint(self):
        page = self._page(summary.Overview(projects=[]))
        self.assertIn("还没有一张可用的表", page)
        # 查的是那两句说明，不是「已停用」四个字——项目清单的 JS 里本来就有
        # 一枚「已停用」芯片的文案，页面字节里永远含它。
        self.assertNotIn("张表已停用", page)
        self.assertNotIn("全都停用了", page)

    def _todo_table(self, todo):
        """只看待办那张表。「排队中」四个字页面字节里永远有——前端就地补标记
        的脚本里写着它——所以要查的是服务端有没有把它渲染进那一行。"""
        page = self._page(summary.Overview(projects=[self._snap(todos=[todo])]))
        start = page.index("<table class=todos>")
        return page[start:page.index("</table>", start)]

    def test_a_queued_todo_shows_the_pending_marker(self):
        todo = summary.TodoRow(record_id="r1", project="A", link_cell="",
                               record_url="https://x/base/t?table=tb&record=r1",
                               label="x", reasons=["刷新失败"], queued=True)
        self.assertIn("<span class=chip>排队中</span>", self._todo_table(todo))

    def test_an_unqueued_todo_does_not(self):
        todo = summary.TodoRow(record_id="r1", project="A", link_cell="",
                               record_url="https://x/base/t?table=tb&record=r1",
                               label="x", reasons=["刷新失败"])
        self.assertNotIn("排队中", self._todo_table(todo))


class TestTodosAreSplitByProject(unittest.TestCase):
    """待办按项目分 tab。表一多，每个项目那几行告警就被别的项目的几十行
    淹掉，运营找自己那几行要滚很久——所以每个项目一页，tab 上带条数。"""

    def _page(self, snaps):
        from xhsearch import panel_view
        cfg = panel.PanelConfig.from_env({
            "PANEL_PASSWORD": "a-long-enough-password",
            "FEISHU_DOMAIN": "https://x.feishu.cn"})
        return panel_view.overview_page(
            overview=summary.Overview(projects=snaps), error="",
            fetched_at=0.0, config=cfg, csrf="tok")

    def _snap(self, label, table_id, reasons_per_row):
        todos = [summary.TodoRow(record_id=f"{table_id}-{i}", project=label,
                                 link_cell="", label=f"笔记{i}",
                                 record_url=f"https://x/base/t?table={table_id}&record={table_id}-{i}",
                                 app_token="t", table_id=table_id, reasons=list(reasons))
                 for i, reasons in enumerate(reasons_per_row)]
        return summary.ProjectSnapshot(label=label, app_token="t", table_id=table_id,
                                       total_rows=len(todos), todos=todos)

    def _todos_block(self, page):
        start = page.index("<div id=todos>")
        return page[start:page.index("<h2 id=s-proj>", start)]

    def _tabs(self, page):
        # tab 上的 id 是无障碍关联（aria-controls / aria-labelledby）用的，
        # 用非捕获组匹配，捕获顺序与断言里的下标保持原样。
        return re.findall(
            r"<button type=button role=tab (?:id='tab-p\d+' )?class='tab( on)?' "
            r"aria-selected=(true|false) "
            r"data-tab='(p\d+)' data-project='([^']*)' aria-controls='todos-\3'>"
            r"<span class=tab-name>\4</span><span class=tab-count[^>]*>"
            r"<span class='(cnt[^']*)'>(\d+)</span> 行还没处理完", page)

    def _panels(self, page):
        return re.findall(
            r"<div class=tabpanel id='todos-(p\d+)' role=tabpanel data-tab='\1' "
            r"aria-labelledby='tab-\1' "
            r"data-project='([^']*)'( hidden)?>", page)

    def test_one_tab_and_one_panel_per_project_with_todos(self):
        page = self._page([self._snap("甲", "ta", [["有负面"], ["置顶掉了"]]),
                           self._snap("乙", "tb", [["风控中"]])])
        tabs = self._tabs(page)
        self.assertEqual([(t[3], t[5]) for t in tabs], [("甲", "2"), ("乙", "1")])
        panels = self._panels(page)
        self.assertEqual([(p[1], bool(p[2])) for p in panels], [("甲", False), ("乙", True)],
                         "第一页展开、其余 hidden——不靠 JS 也先能看到一页")
        self.assertEqual([(bool(t[0]), t[1]) for t in tabs],
                         [(True, "true"), (False, "false")])

    def test_rows_land_in_their_own_project_page(self):
        page = self._page([self._snap("甲", "ta", [["有负面"]]),
                           self._snap("乙", "tb", [["风控中"], ["刷新失败"]])])
        block = self._todos_block(page)
        pages = re.split(r"<div class=tabpanel ", block)[1:]
        self.assertEqual(len(pages), 2)
        self.assertIn("data-project='甲'", pages[0])
        self.assertEqual(pages[0].count("data-tbl='ta'"), 1)
        self.assertEqual(pages[0].count("data-tbl='tb'"), 0)
        self.assertIn("data-project='乙'", pages[1])
        self.assertEqual(pages[1].count("data-tbl='tb'"), 2)
        self.assertEqual(pages[1].count("data-tbl='ta'"), 0)

    def test_tab_order_follows_the_registry_not_severity(self):
        """位置每次刷新都跳的话运营找不到自己的项目。跨表待办本身是按严重度
        排的（乙的风控排在甲的负面前面），tab 顺序不能跟着它。"""
        page = self._page([self._snap("甲", "ta", [["有负面"]]),
                           self._snap("乙", "tb", [["风控中"]])])
        self.assertEqual([t[3] for t in self._tabs(page)], ["甲", "乙"])

    def test_projects_without_todos_get_no_tab(self):
        """没事的项目在下面项目卡里本来就是绿的，开一个空页只会让人点进去
        看一张空表。"""
        page = self._page([self._snap("甲", "ta", []),
                           self._snap("乙", "tb", [["风控中"]]),
                           self._snap("丙", "tc", [])])
        self.assertEqual([t[3] for t in self._tabs(page)], ["乙"])

    def test_the_count_is_coloured_by_the_worst_reason_on_that_page(self):
        page = self._page([self._snap("红", "ta", [["有负面"], ["刷新失败"]]),
                           self._snap("黄", "tb", [["置顶掉了"], ["有负面"]]),
                           self._snap("素", "tc", [["置顶掉了"]])])
        by_label = {t[3]: t[4] for t in self._tabs(page)}
        self.assertEqual(by_label, {"红": "cnt r", "黄": "cnt a", "素": "cnt"})

    def test_the_project_column_is_gone_from_the_todo_pages(self):
        """整页都是同一个项目，那一栏只会占宽度。（归档折叠区现在也跟着项目页走，
        同样没有「项目」列。）"""
        page = self._page([self._snap("甲", "ta", [["有负面"]])])
        block = self._todos_block(page)
        self.assertNotIn("<th>项目</th>", block)
        self.assertIn("<th>帖子 / 素人</th>", block)
        self.assertIn("class=todoAll title='全选这一页", block)

    def test_every_page_gets_its_own_select_all(self):
        page = self._page([self._snap("甲", "ta", [["有负面"]]),
                           self._snap("乙", "tb", [["风控中"]])])
        self.assertEqual(self._todos_block(page).count("class=todoAll"), 2)

    def test_project_labels_are_escaped_in_the_tab_attributes(self):
        evil = "甲' onclick='alert(1)"
        page = self._page([self._snap(evil, "ta", [["有负面"]])])
        self.assertNotIn("onclick='alert(1)", page)
        self.assertIn("data-project='甲&#x27; onclick=&#x27;alert(1)'", page)

    def test_the_lede_explains_the_tabs(self):
        page = self._page([self._snap("甲", "ta", [["有负面"]])])
        self.assertIn("左边的数字是这个项目还没处理完的行数", page)
        self.assertIn("不再自动查不等于处理完了", page)
        self.assertIn("aria-label='按项目分开看'", page)


class TestChannelOutage(unittest.TestCase):
    """「有通道发不出请求了」这条告警。

    它是 2026-09 那次事故直接催生的：TikHub 余额见底 → runner 把它判死 →
    整轮小红书降到备胎 → 一整表的「置顶成功」被刷成「置顶掉了」，
    而面板上**从头到尾一个字都没报**——因为「余额还够跑 N 天」是两家加
    起来算的，备胎充裕时它照样是绿的。
    """

    KEYS = {"tikhub": "k1", "socialdatax": "k2"}

    def setUp(self):
        self.settings = Settings()

    @staticmethod
    def _bal(channel, label, yuan, *, error=""):
        return balance_mod.Balance(
            channel=channel, label=label, unit="USD",
            amount=None if error else (yuan or 0.0) / 7.2,
            yuan=None if error else yuan, error=error)

    def _healthy_standby(self):
        return self._bal("socialdatax", "SocialDataX", 85.2)

    def _outages(self, *balances):
        return channels.outages(list(balances), self.settings, self.KEYS)

    def test_primary_that_cannot_afford_one_call_is_an_outage(self):
        """判据是「**还发得出一次请求吗**」，不是「余额是不是 0」。

        TikHub 剩 ¥0.03、一次小红书调用要 ¥0.072：它对我们来说已经下线了，
        而余额还是正数——按「余额 > 0」判会整段漏掉。
        """
        outs = self._outages(self._bal("tikhub", "TikHub", 0.03),
                             self._healthy_standby())
        self.assertEqual(len(outs), 1)
        self.assertEqual(outs[0].channel, "tikhub")
        self.assertEqual(outs[0].platforms, ["小红书"])
        self.assertEqual(outs[0].fallback_label, "SocialDataX")
        self.assertFalse(outs[0].stopped)

    def test_lost_capabilities_come_from_the_measured_table(self):
        """丢了什么照 providers 那张实测登记表生成，不在这里写死——
        哪天备胎验收通过、表里那一格翻成 True，这句话要自己变短。"""
        outs = self._outages(self._bal("tikhub", "TikHub", 0.03),
                             self._healthy_standby())
        self.assertIn("置顶监控", outs[0].lost)
        self.assertIn("蓝词回填", outs[0].lost)
        with mock.patch.dict(
                providers.XHS_COMMENT_CAPABILITIES,
                {"socialdatax": {"pinned": True, "author": True,
                                 "blue_words": True}}):
            same = self._outages(self._bal("tikhub", "TikHub", 0.03),
                                 self._healthy_standby())
        self.assertEqual(same[0].lost, [], "备胎补齐能力后不该还报「丢了」")

    def test_a_cheaper_platform_the_same_channel_still_serves_is_not_listed(self):
        """同一家可能对一个平台下线、对另一个还能用：抖音一次才 ¥0.0072，
        剩 ¥0.03 还发得起。报「抖音也停了」是吓唬人。"""
        outs = self._outages(self._bal("tikhub", "TikHub", 0.03),
                             self._healthy_standby())
        self.assertEqual(outs[0].platforms, ["小红书"])

    def test_one_outage_per_channel_even_across_platforms(self):
        """两个平台的主通道是同一家时，那是一条告警、两个受影响平台，
        不是两条一模一样的告警。"""
        outs = self._outages(self._bal("tikhub", "TikHub", 0.0),
                             self._bal("socialdatax", "SocialDataX", 0.0))
        self.assertEqual(len(outs), 1)
        self.assertEqual(outs[0].platforms, ["小红书", "抖音"])

    def test_no_standby_left_is_a_different_and_worse_story(self):
        """两家都付不起：丢的不是几项能力，是整条链路。话术必须分开。"""
        outs = self._outages(self._bal("tikhub", "TikHub", 0.0),
                             self._bal("socialdatax", "SocialDataX", 0.0))
        self.assertTrue(outs[0].stopped)
        self.assertEqual(outs[0].lost, [], "停摆的时候不该还在列「少了哪几项」")

    def test_unreadable_balance_never_becomes_an_outage(self):
        """读不到余额和余额见底，要人做的事完全相反（一个查 Key、一个充值）。
        把「读不到」算成「下线了」会在 Key 过期时报「置顶监控停摆」，
        把人引向错误的那一边。和 balance.py 那条「不报 ¥0」同一个道理。"""
        self.assertEqual(
            self._outages(self._bal("tikhub", "TikHub", 0, error="HTTP 401"),
                          self._healthy_standby()),
            [])

    def test_unreadable_standby_is_not_called_no_standby_left(self):
        """备胎余额读不到时它仍算候选——「没有备胎了」是更吓人的一句话，
        不能靠猜说出口。"""
        outs = self._outages(
            self._bal("tikhub", "TikHub", 0.0),
            self._bal("socialdatax", "SocialDataX", 0, error="读不到"))
        self.assertFalse(outs[0].stopped)

    def test_healthy_channels_report_nothing(self):
        self.assertEqual(
            self._outages(self._bal("tikhub", "TikHub", 86.4),
                          self._healthy_standby()),
            [])

    # —— 以下五条钉的是 Codex 在 PR #40 上逐条指出的洞。
    #    它们都属于同一类错误：**拿一个算不准的东西当准话说出口**。

    def test_douyin_can_still_run_on_free_credit(self):
        """TikHub 的赠送额度抖音端点认、小红书端点不认（allow_free_credit=0）。

        只看现金的话，现金归零但还有赠送额度的账号会被报成「抖音也停了」
        ——而 runner 那边照样发得出去。同一笔钱，两个平台两个口径。
        """
        bal = balance_mod.Balance(
            channel="tikhub", label="TikHub", unit="USD",
            amount=0.0, yuan=0.0, rate=7.2, free_credit=5.0)
        outs = self._outages(bal, self._healthy_standby())
        self.assertEqual(len(outs), 1)
        self.assertEqual(outs[0].platforms, ["小红书"],
                         "抖音还能靠赠送额度跑，不该报它")

    def test_unreadable_standby_is_reported_as_unknown_not_as_failover(self):
        """备胎余额读不到时**两个方向都不许编**。

        说「降到了它」是编：它的 Key 可能就是坏的，付费端点照样会拒。
        说「巡查停了」也是编：它可能好好的。就说说不准。
        """
        outs = self._outages(
            self._bal("tikhub", "TikHub", 0.0),
            self._bal("socialdatax", "SocialDataX", 0, error="HTTP 401"))
        self.assertTrue(outs[0].fallback_unknown)
        self.assertEqual(outs[0].fallback_label, "")
        self.assertFalse(outs[0].stopped, "说不准 ≠ 确认停摆")

    def test_a_confirmed_standby_wins_over_an_earlier_unreadable_one(self):
        """读不到的那家**不让搜索停下来**：后面若还有确认付得起的，那家才是答案。

        直接测挑备胎那一步——注册表里只有两家，编不出「读不到的排在
        付得起的前面」这种真实配置，而这条规则本身值得钉住。
        """
        by_name = {"socialdatax": self._bal("socialdatax", "SocialDataX",
                                            0, error="读不到"),
                   "tikhub": self._bal("tikhub", "TikHub", 86.4)}
        name, unknown = channels._pick_standby(
            [("socialdatax", 0.1), ("tikhub", 0.072)], by_name, "xhs")
        self.assertEqual(name, "tikhub")
        self.assertFalse(unknown, "找到了确认能用的，就不该再说「说不准」")

    def test_platforms_with_different_fallbacks_are_separate_alerts(self):
        """`xhs=[tikhub,socialdatax]` + `douyin=[tikhub]`：抖音根本没有备胎。

        并成一条的话，那一条必然对其中一个平台说了假话——说抖音也
        「降到了 SocialDataX」，而 runner._call 那边它压根没有下一家。
        """
        settings = Settings()
        settings.channels.order = {
            "xhs": ["tikhub", "socialdatax"], "douyin": ["tikhub"]}
        outs = channels.outages(
            [self._bal("tikhub", "TikHub", 0.0), self._healthy_standby()],
            settings, self.KEYS)
        self.assertEqual(len(outs), 2, "处境不同的平台不能并成一条")
        by_platform = {o.platforms[0]: o for o in outs}
        self.assertEqual(by_platform["小红书"].fallback_label, "SocialDataX")
        self.assertTrue(by_platform["抖音"].stopped)

    def test_a_depleted_channel_that_only_it_can_take_links_is_reported(self):
        """首选健康，不等于每一行都刷得到。

        `runner._call` 会拿 `can_handle` 过滤通道顺序：抖音短链展不开时
        TikHub 直接让位，那种行只有 SocialDataX 能接。它空了，那些行就
        刷不到，而「首选还好好的」这道闸一个字都不会报。
        """
        outs = self._outages(self._bal("tikhub", "TikHub", 86.4),
                             self._bal("socialdatax", "SocialDataX", 0.0))
        self.assertEqual(len(outs), 1)
        self.assertEqual(outs[0].role, "shape_only")
        self.assertEqual(outs[0].channel, "socialdatax")
        self.assertEqual(outs[0].platforms, ["抖音"])

    def test_a_depleted_standby_is_silent_where_the_primary_takes_links(self):
        """小红书那边 TikHub 长短链分享文案都吃，备胎空了也不影响任何一行。
        在这里报警就是纯噪音——他们本来就可能不给备胎充值。"""
        outs = self._outages(self._bal("tikhub", "TikHub", 86.4),
                             self._bal("socialdatax", "SocialDataX", 0.0))
        self.assertNotIn("小红书", outs[0].platforms)

    def test_computing_outages_sends_no_request(self):
        """这条告警**不花一分钱**：余额是 BalanceFeed 早取好的（那两个端点
        官方标明零费用），其余全是本地常量。面板那条不变量一点没动。"""
        with mock.patch.object(transport, "request") as sent, \
             mock.patch.object(transport, "post") as posted:
            self._outages(self._bal("tikhub", "TikHub", 0.0),
                          self._healthy_standby())
        sent.assert_not_called()
        posted.assert_not_called()


class TestChannelOutageOnThePage(unittest.TestCase):
    """告警在页面上要出现在三个地方——只报一处等于没报。"""

    class _Outage:
        channel = "tikhub"
        label = "TikHub"
        yuan_left = 0.03
        one_call_yuan = 0.072
        platforms = ["小红书"]
        fallback_label = "SocialDataX"
        fallback_unknown = False
        lost = ["置顶监控", "蓝词回填"]
        role = "primary"
        stopped = False

    class _Stopped(_Outage):
        fallback_label = ""
        lost = []
        stopped = True

    class _Unknown(_Outage):
        """备胎余额读不到：两个方向都不许编。"""
        fallback_label = ""
        fallback_unknown = True
        lost = []
        stopped = False

    class _ShapeOnly(_Outage):
        """首选还健康，但它接不了某种链接形态，只有这家能接。"""
        channel = "socialdatax"
        label = "SocialDataX"
        platforms = ["抖音"]
        fallback_label = ""
        lost = []
        role = "shape_only"
        stopped = False

    class _Runway:
        known = True
        days = 41.0
        yuan_per_day = 2.1
        partial = False
        runs_used = 6
        hours_covered = 18.0
        reason = ""

    def test_the_band_names_what_stopped_and_what_to_do(self):
        html = panel_view._outage_note([self._Outage()])
        self.assertIn("TikHub 发不出请求了", html)
        self.assertIn("置顶监控", html)
        self.assertIn("SocialDataX", html)
        self.assertIn("充值", html)
        # 归档的老帖不会自己刷回来，这一点必须在同一条告警里说清楚
        self.assertIn("排队刷新", html)

    def test_the_band_does_not_promise_row_level_traces_for_blue_words(self):
        """置顶和作者标记会在诊断信息里逐行留痕，**蓝词不会**——它一个字都不写。
        笼统承诺「逐行点名」会把人支去找一个不存在的东西。"""
        html = panel_view._outage_note([self._Outage()])
        self.assertIn("置顶和作者标记会在「诊断信息」里逐行点名", html)
        self.assertIn("蓝词不写任何东西", html)

    def test_unknown_standby_claims_neither_failover_nor_stoppage(self):
        """备胎余额读不到时，两个方向都是编：说降级成功是编（它的 Key 可能
        就是坏的），说巡查停了也是编（它可能好好的）。"""
        html = panel_view._outage_note([self._Unknown()])
        self.assertIn("说不准", html)
        self.assertNotIn("已经整轮降到", html)
        self.assertNotIn("巡查已经停了", html)

    def test_shape_only_outage_says_which_kind_of_row(self):
        """面板看不到具体的行，所以说的是「哪一类行」，不是「多少行」。"""
        html = panel_view._outage_note([self._ShapeOnly()])
        self.assertIn("接不了某些链接形态", html)
        self.assertNotIn("已经整轮降到", html)
        self.assertNotIn("巡查已经停了", html)

    def test_no_standby_reads_differently(self):
        html = panel_view._outage_note([self._Stopped()])
        self.assertIn("巡查已经停了", html)
        self.assertNotIn("降到", html)

    def test_no_outage_renders_nothing(self):
        self.assertEqual(panel_view._outage_note([]), "")

    def test_runway_kpi_stops_looking_green(self):
        """顶上四个数是大多数人唯一会看的地方。主通道下线时这一格还显示
        绿油油的「还够跑 41 天」，等于把最该被看见的事藏起来。"""
        boxes = panel_view._runway_box(self._Runway(), config(), [self._Outage()])
        self.assertIn("warn", boxes[0])
        self.assertIn("TikHub", boxes[0])
        self.assertIn("发不出请求", boxes[0])

    def test_runway_kpi_unchanged_when_everything_is_fine(self):
        boxes = panel_view._runway_box(self._Runway(), config(), [])
        self.assertNotIn("warn", boxes[0])
        self.assertIn("实际花速", boxes[0])

    def test_balance_card_turns_red_for_the_dead_channel(self):
        """余额是正数但不够发一次时，一张普通白卡上的 "$0.00" 看着完全正常
        ——这正是要在卡片上说破的那个落差。"""
        balances = [
            balance_mod.Balance(channel="tikhub", label="TikHub",
                                amount=0.004, unit="USD", yuan=0.03),
            balance_mod.Balance(channel="socialdatax", label="SocialDataX",
                                amount=8520, unit="POINT", yuan=85.2),
        ]
        html = panel_view._balance_section(balances, "", self._Runway(),
                                           config(), [self._Outage()])
        self.assertIn("card bad", html)
        self.assertIn("发不出请求了", html)
        # 另一家照常是白卡（金额带千分位）。单位单独一个 <small>，按渲染出来的字查。
        self.assertIn("8,520 积分", re.sub(r"<[^>]+>", "", html))


# ---------------------------------------------------------------- 不在主列表里的异常

class TestAdhocAndArchivedSections(unittest.TestCase):
    """两件事：
    * 没勾「是否巡查」、勾了「排队刷新」临时查出问题的行，以前在面板上一个字都
      看不到（面板只读在管的行）——现在单独一区；
    * 「已归档的老帖」那一区以前是一行灰色小字，看不到——现在按项目分组、常开。
    """

    LINK = "https://www.xiaohongshu.com/explore/65a1b2c3d4e5f60718293a4b"

    def setUp(self):
        self.settings = Settings()
        self.f = self.settings.fields

    def _rec(self, rid, *, checked_hours_ago, tags=("风控中",), monitored=False, **cells):
        f = self.f
        fields = {f.link: self.LINK, f.traffic_status: list(tags),
                  f.last_updated: int((NOW - timedelta(hours=checked_hours_ago))
                                      .timestamp() * 1000), **cells}
        if not monitored:
            fields[f.monitoring] = False
        return {"record_id": rid, "fields": fields}

    def test_only_recent_problems_count(self):
        records = [
            self._rec("fresh", checked_hours_ago=2),
            self._rec("old", checked_hours_ago=30),                 # 窗口外
            self._rec("fine", checked_hours_ago=2, tags=()),        # 没问题
            {"record_id": "never", "fields": {self.f.link: self.LINK,
                                              self.f.traffic_status: ["风控中"]}},
        ]
        got = summary.adhoc_todos(label="A", app_token="t", table_id="tb",
                                  records=records, settings=self.settings, now=NOW)
        self.assertEqual([t.record_id for t in got], ["fresh"])
        self.assertTrue(got[0].adhoc)
        self.assertNotIn("卡住了", got[0].reasons, "没勾巡查的行本来就不自动刷")

    def _published(self, days_ago):
        return {self.f.publish_time: int((NOW - timedelta(days=days_ago)).timestamp() * 1000)}

    def test_the_panel_lists_them_but_keeps_them_out_of_the_project_numbers(self):
        table = FakeTable(healthy_meta(self.settings), [
            # 发布时间要填：这个 note_id 解出来在 2024 年，空着就按 ID 推成已归档。
            self._rec("watched", checked_hours_ago=2, monitored=True, **self._published(2)),
            self._rec("adhoc", checked_hours_ago=2),
        ])
        overview = panel.collect([("A", table)], self.settings, {}, now=NOW)
        project = overview.projects[0]
        self.assertEqual(project.total_rows, 1)
        self.assertEqual([t.record_id for t in project.todos], ["watched"])
        self.assertEqual(project.needs_attention, 1, "项目卡上的数只说在管的行")
        self.assertEqual([t.record_id for t in overview.adhoc_todos()], ["adhoc"])
        self.assertEqual(sorted(t.record_id for t in overview.todos()), ["adhoc", "watched"],
                         "刚临时查出来的问题进主列表")

    def test_archived_rows_checked_within_24h_stay_in_the_main_list(self):
        table = FakeTable(healthy_meta(self.settings), [
            self._rec("fresh", checked_hours_ago=3, monitored=True, **self._published(60)),
            self._rec("stale", checked_hours_ago=30, monitored=True, **self._published(60)),
        ])
        overview = panel.collect([("A", table)], self.settings, {}, now=NOW)
        self.assertEqual([t.record_id for t in overview.todos()], ["fresh"])
        self.assertTrue(overview.todos()[0].archived)
        self.assertEqual([t.record_id for t in overview.archived_todos()], ["stale"],
                         "过了 24 小时才收进归档折叠区")
        self.assertEqual(overview.todos_dropped_by(1), 0)

    def _todo(self, rid, project, *, archived=False, adhoc=False, recent=False,
              reasons=("风控中",), diagnosis="", table_id="a"):
        return summary.TodoRow(record_id=rid, project=project,
                               record_url=f"https://x/{rid}", link_cell=self.LINK,
                               label=f"帖子{rid}", archived=archived, adhoc=adhoc,
                               recent=recent or adhoc, app_token="t", table_id=table_id,
                               reasons=list(reasons), diagnosis=diagnosis,
                               checked_at_ms=int(NOW.timestamp() * 1000))

    def _page(self, projects, *, resolvable=False, resolved=()):
        overview = summary.Overview(projects=projects, generated_at=NOW,
                                    resolved=list(resolved))
        return panel_view.overview_page(overview=overview, error="",
                                        fetched_at=NOW.timestamp(), config=config(),
                                        csrf="tok", resolvable=resolvable)

    def _panel(self, page, label):
        """某个项目那一页的 HTML。"""
        at = page.index(f"role=tabpanel data-tab='p", page.index("<div id=todos>"))
        while True:
            end = page.find("<div class=tabpanel ", at + 1)
            chunk = page[at:end if end > 0 else page.index("<h2 id=s-proj>")]
            if f"data-project='{label}'" in chunk[:200]:
                return chunk
            if end < 0:
                raise AssertionError(f"没有「{label}」那一页")
            at = end

    def _two_projects(self):
        a = summary.ProjectSnapshot(label="TUGE", app_token="t", table_id="a", todos=[
            self._todo("a0", "TUGE", reasons=("有负面",)),
            self._todo("a1", "TUGE", archived=True),
            self._todo("a2", "TUGE", archived=True, reasons=("有负面",))])
        b = summary.ProjectSnapshot(label="XIWU", app_token="t", table_id="b", todos=[
            self._todo("b1", "XIWU", archived=True, table_id="b")])
        return [a, b]

    def test_the_fold_lives_under_its_own_project_tab(self):
        page = self._page(self._two_projects())
        tugo, xiwu = self._panel(page, "TUGE"), self._panel(page, "XIWU")
        self.assertIn("<details class=fold>", tugo)
        self.assertIn("还有 <b class=foldN>2</b> 行老帖也有异常（不再自动查）", tugo)
        self.assertIn("还有 <b class=foldN>1</b> 行老帖也有异常（不再自动查）", xiwu)
        self.assertNotIn("帖子b1", tugo, "别的项目的老帖不摊在这一页")
        self.assertNotIn("帖子a1", xiwu)
        self.assertNotIn("id=s-side", page, "不再有一个汇总所有项目的区")
        self.assertNotIn("其他异常", page)

    def test_the_fold_is_closed_by_default_but_says_what_is_inside(self):
        page = self._page(self._two_projects())
        tugo = self._panel(page, "TUGE")
        self.assertNotIn("<details class=fold open", page, "默认收起")
        summary_line = tugo[tugo.index("<details class=fold>"):tugo.index("</summary>")]
        self.assertIn("风控中 1", summary_line, "条上就写着各是什么问题")
        self.assertIn("有负面 1", summary_line)
        self.assertIn("点开看", summary_line)
        self.assertIn("绕过「不再自动查」这条线", tugo)
        self.assertIn("还没处理", tugo, "不再自动查不等于处理完了，条下要说清")
        self.assertIn("取消巡查", tugo)

    def test_a_project_with_only_old_problems_still_gets_a_tab(self):
        page = self._page(self._two_projects())
        tab = re.search(r"data-project='XIWU'[^>]*><span class=tab-name>XIWU</span>"
                        r"<span class=tab-count[^>]*><span class='cnt[^']*'>(\d+)</span> 行还没处理完"
                        r"<span class=more[^>]*>其中 (\d+) 行是老帖<span class=nw>（不再自动查）</span></span>", page)
        self.assertIsNotNone(tab, "只有老帖的项目也要有 tab，上面写着其中几行是老帖")
        self.assertEqual(tab.groups(), ("1", "1"),
                         "左边的数连老帖一起算：和进度条后面的待处理 + 正在处理对得上")
        self.assertIn("class=tab-empty", self._panel(page, "XIWU"))
        self.assertNotIn("没有需要处理的行", page)

    def test_fold_rows_can_be_picked_one_by_one_but_not_select_all(self):
        """2026-11-18 运营要的：刷新失败的老帖，在面板上直接勾、直接排队刷新。
        单独勾是人对这一行拿了主意；全选还是不带它们（排队刷新绕过归档线，花钱）。"""
        page = self._page(self._two_projects())
        fold = self._panel(page, "TUGE")
        fold = fold[fold.index("<details class=fold>"):]
        rows = dict(re.findall(r"<tr data-rec='(\w+)'.*?<input type=checkbox class='?([^ >']+(?: solo)?)", fold))
        self.assertEqual(rows, {"a1": "todoPick solo", "a2": "todoPick solo"})
        self.assertNotIn("todoAll", fold, "折叠区没有全选")
        self.assertIn("单独勾", fold, "条下的说明要告诉人可以在这里勾")
        self.assertNotIn("data-key=", fold, "「新」标记只说主列表")

    def test_fold_checkbox_column_lines_up_with_its_header(self):
        fold = self._panel(self._page(self._two_projects()), "TUGE")
        fold = fold[fold.index("<details class=fold>"):]
        head = fold[fold.index("<thead>"):fold.index("</thead>")]
        first_row = fold[fold.index("<tbody>"):fold.index("</tr>", fold.index("<tbody>"))]
        self.assertEqual(len(re.findall(r"<th[ >]", head)), len(re.findall(r"<td[ >]", first_row)),
                         "表头和行的格数对得上")

    def test_script_keeps_fold_checkboxes_and_ignores_a_collapsed_fold(self):
        script = panel_view._SCRIPT
        self.assertNotIn('checkbox.closest("td").remove()', script,
                         "行挪进折叠区时不能再把勾选框拆掉")
        self.assertIn("!main || t.archived || t.adhoc ? ' solo'", script,
                      "后台同步新画出来的折叠区行也有勾选框，而且全选不带")
        self.assertIn('tr.closest("details.fold")', script,
                      "收起的折叠区里的勾不算进「排队刷新」的行数")
        self.assertIn('addEventListener("toggle"', script, "收起折叠区就清掉里面的勾")

    def test_phone_cards_in_the_fold_keep_the_checkbox_beside_the_title(self):
        """Codex 在 #88 指出：手机宽度下折叠区原来是单栏卡片（那时没有勾选框那一格），
        加了勾选框之后它和标题会挤在同一格里、叠到标题底下。折叠区要用主列表那套两栏。"""
        page = self._page(self._two_projects())
        self.assertNotIn(".fold-t tbody tr{grid-template-columns:minmax(0,1fr)}", page)
        self.assertNotIn(".fold-t tbody td,.fold-t tbody td.which{grid-column:1}", page)
        self.assertIn(".todos tbody td:first-child{grid-column:1;grid-row:1", page)

    def test_recent_archived_and_adhoc_rows_join_the_main_list_but_not_select_all(self):
        p = summary.ProjectSnapshot(label="TUGE", app_token="t", table_id="a", todos=[
            self._todo("n", "TUGE"),
            self._todo("old", "TUGE", archived=True, recent=True)],
            adhoc_todos=[self._todo("ad", "TUGE", adhoc=True, reasons=("有负面",))])
        page = self._page([p])
        main = self._panel(page, "TUGE")
        self.assertNotIn("<details class=fold", main, "24 小时内查过的不进折叠区")
        rows = dict(re.findall(r"<tr data-rec='(\w+)'.*?<input type=checkbox class='?([^ >']+(?: solo)?)", main))
        self.assertEqual(rows, {"n": "todoPick", "old": "todoPick solo", "ad": "todoPick solo"})
        self.assertIn(">老帖·不自动查</span>", main)
        self.assertIn(">未巡查</span>", main)
        self.assertIn(">3</span> 行还没处理完", page, "tab 上的数把它们算进去")
        self.assertIn(">其中 1 行是老帖<span class=nw>", page,
                      "最近查过、回到主列表的老帖也是老帖（Codex 在 #100 上指出只数了折叠区）")
        self.assertIn("data-old=1", main, "主列表里的老帖行带标记，脚本数得到")

    def test_select_all_skips_solo_rows_in_the_script(self):
        script = panel_view._SCRIPT
        self.assertIn('querySelectorAll(".todoPick:not(.solo)")', script)

    def test_nothing_to_show_takes_no_space(self):
        page = self._page([summary.ProjectSnapshot(label="A", app_token="t", table_id="a")])
        self.assertNotIn("<details class=fold", page)
        self.assertIn("没有需要处理的行", page)

    def test_text_from_feishu_is_escaped(self):
        p = summary.ProjectSnapshot(label="<b>x</b>", app_token="t", table_id="a",
                                    todos=[self._todo("r", "<b>x</b>", archived=True,
                                                      diagnosis="<script>1</script>")])
        page = self._page([p])
        block = page[page.index("<div id=todos>"):page.index("id=s-proj")]
        self.assertNotIn("<script>1</script>", block)
        self.assertNotIn("<b><b>x</b></b>", block)

    def test_resolve_buttons_only_when_there_is_somewhere_to_store_them(self):
        self.assertNotIn("class='resolve'", self._page(self._two_projects()))
        page = self._page(self._two_projects(), resolvable=True)
        tugo = self._panel(page, "TUGE")
        self.assertEqual(tugo.count("class='resolve'"), 3, "主列表和折叠区都有")
        self.assertIn("data-reasons='[&quot;有负面&quot;]'", tugo)
        self.assertIn(f"data-checked='{int(NOW.timestamp() * 1000)}'", tugo)

    def test_resolved_rows_are_listed_with_an_undo(self):
        gone = summary.TodoRow(record_id="z", project="TUGE", record_url="https://x/z",
                               link_cell=self.LINK, label="帖子z", table_id="a",
                               reasons=["有负面"], resolved_at_ms=int(NOW.timestamp() * 1000))
        page = self._page([summary.ProjectSnapshot(label="TUGE", app_token="t", table_id="a")],
                          resolvable=True, resolved=[gone])
        self.assertIn("没有需要处理的行", page)
        self.assertIn("1 行标了「已解决」", page)
        self.assertIn("class='link unresolve'", page)
        self.assertNotIn("<details class=resolved open", page)


# ---------------------------------------------------------------- 已解决

class TestResolutionRule(unittest.TestCase):
    """什么时候继续收着、什么时候重新冒出来（summary.still_resolved）。"""

    SEEN = int(NOW.timestamp() * 1000)

    def setUp(self):
        self.sticky = summary.sticky_reasons(Settings())

    def _todo(self, reasons, checked_at_ms):
        return summary.TodoRow(record_id="r", project="A", record_url="", link_cell="",
                               table_id="t", reasons=list(reasons), checked_at_ms=checked_at_ms)

    def _entry(self, reasons, seen=SEEN):
        return {"reasons": list(reasons), "seen": seen, "at": self.SEEN + 1000}

    def test_hidden_until_the_next_refresh(self):
        entry = self._entry(["有负面"])
        self.assertTrue(summary.still_resolved(self._todo(["有负面"], self.SEEN), entry, self.sticky))
        self.assertFalse(summary.still_resolved(self._todo(["有负面"], self.SEEN + 60_000),
                                                entry, self.sticky),
                         "又刷了一次还是有负面 = 又发现了")

    def test_a_new_kind_of_problem_always_shows(self):
        entry = self._entry(["风控中"])
        self.assertFalse(summary.still_resolved(
            self._todo(["风控中", "有负面"], self.SEEN), entry, self.sticky))

    def test_problems_a_refresh_never_clears_stay_hidden_after_refreshes(self):
        """风控中 / 疑似限流 是只增不减的标签，置顶掉了、需重新整理也不会因为
        刷一次就消——按「刷过就重新显示」，点了等于没点。"""
        for reason in ("风控中", "疑似限流", "置顶掉了", "需重新整理"):
            entry = self._entry([reason, "有负面"])
            self.assertTrue(summary.still_resolved(
                self._todo([reason], self.SEEN + 3_600_000), entry, self.sticky), reason)
        self.assertFalse(summary.still_resolved(
            self._todo(["风控中", "有负面"], self.SEEN + 3_600_000),
            self._entry(["风控中", "有负面"]), self.sticky),
            "混着一个每轮都重判的问题，刷过之后还在 = 又发现了")

    def test_every_round_reasons_reappear_after_a_refresh(self):
        for reason in ("有负面", "已失效", "刷新失败", "疑似受限", "卡住了"):
            self.assertFalse(summary.still_resolved(
                self._todo([reason], self.SEEN + 1), self._entry([reason]), self.sticky), reason)

    def test_never_checked_rows(self):
        self.assertTrue(summary.still_resolved(self._todo(["卡住了"], None),
                                               self._entry(["卡住了"], seen=None), self.sticky))
        self.assertFalse(summary.still_resolved(self._todo(["卡住了"], self.SEEN),
                                                self._entry(["卡住了"], seen=None), self.sticky),
                         "点的时候还没查过，现在查过了")

    def test_broken_entries_hide_nothing(self):
        todo = self._todo(["有负面"], self.SEEN)
        # 最后一个：seen 不是毫秒数 = 当作点的时候没看到这一次
        for entry in (None, "x", {}, {"reasons": "有负面"}, {"reasons": ["有负面"], "seen": True}):
            self.assertFalse(summary.still_resolved(todo, entry, self.sticky), entry)

    def test_apply_returns_a_copy_and_lists_what_it_hid(self):
        keep = summary.TodoRow(record_id="k", project="A", record_url="", link_cell="",
                               table_id="t", reasons=["有负面"], checked_at_ms=self.SEEN)
        gone = summary.TodoRow(record_id="g", project="A", record_url="", link_cell="",
                               table_id="t", reasons=["有负面"], checked_at_ms=self.SEEN)
        adhoc = summary.TodoRow(record_id="h", project="A", record_url="", link_cell="",
                                table_id="t", reasons=["风控中"], checked_at_ms=self.SEEN,
                                adhoc=True, recent=True)
        snap = summary.ProjectSnapshot(label="A", app_token="b", table_id="t",
                                       todos=[keep, gone], adhoc_todos=[adhoc])
        original = summary.Overview(projects=[snap])
        resolved = {"t/g": self._entry(["有负面"]), "t/h": self._entry(["风控中"])}
        out = summary.apply_resolutions(original, resolved, Settings())
        self.assertEqual([t.record_id for t in out.todos()], ["k"])
        self.assertEqual(sorted(t.record_id for t in out.resolved), ["g", "h"])
        self.assertEqual(out.resolved[0].resolved_at_ms, self.SEEN + 1000)
        self.assertEqual(out.projects[0].needs_attention, 1)
        self.assertEqual(len(original.projects[0].todos), 2, "缓存里那份不能被改")
        self.assertEqual(len(original.projects[0].adhoc_todos), 1)
        self.assertIs(summary.apply_resolutions(original, {}, Settings()), original)


class TestResolutions(unittest.TestCase):
    """panel.Resolutions：内存里一份、写穿到「面板设置」、读失败不挡页面。"""

    def _make(self, store, *, ticks=None, wall=None):
        projects = mock.Mock(spec=panel.Projects)
        projects.enabled = True
        projects._store.return_value = store
        ticks = ticks if ticks is not None else [0.0]
        self.spawned = []
        res = panel.Resolutions(projects, log=lambda *a: None,
                                clock=lambda: ticks[0],
                                wall=wall or (lambda: NOW.timestamp()),
                                spawn=self.spawned.append)
        return res, ticks

    def _run_spawned(self):
        while self.spawned:
            self.spawned.pop(0)()

    class _Store:
        def __init__(self, value=None):
            self.value = value if value is not None else {}
            self.reads = 0
            self.fail = None

        def get_json(self, key, default):
            self.reads += 1
            if self.fail:
                raise self.fail
            return self.value

        def update_json(self, key, change, default):
            self.value = change(json.loads(json.dumps(self.value)))
            return self.value

    def test_disabled_means_nothing_is_hidden(self):
        projects = mock.Mock(spec=panel.Projects)
        projects.enabled = False
        self.assertEqual(panel.Resolutions(projects).snapshot(), {})
        projects._store.assert_not_called()

    def test_mark_and_unmark_write_through(self):
        store = self._Store()
        res, _ = self._make(store)
        res.mark("tblA", "rec1", ["有负面"], 123)
        self.assertEqual(store.value["tblA/rec1"],
                         {"reasons": ["有负面"], "seen": 123, "at": int(NOW.timestamp() * 1000)})
        self.assertEqual(res.snapshot(), store.value)
        self.assertEqual(store.reads, 0, "刚写完不用再读一遍")
        res.unmark("tblA", "rec1")
        # 撤销的是一条「有负面」的已处理：另记一笔撤销时刻，攒着的负面评论好回到待处理
        self.assertEqual(store.value, {negatives.REOPENED_KEY: {"tblA/rec1": int(NOW.timestamp() * 1000)}})
        self.assertEqual(res.snapshot(), {}, "这一笔不是「已解决」记录，不收任何行")
        res.mark("tblA", "rec1", ["有负面"], 124)
        self.assertNotIn(negatives.REOPENED_KEY, store.value, "再点已处理就清掉")

    def test_reads_are_cached(self):
        store = self._Store({"t/r": {"reasons": ["有负面"], "at": TS}})
        res, ticks = self._make(store)
        res.snapshot(); res.snapshot()
        self.assertEqual(store.reads, 1)
        self.assertEqual(self.spawned, [], "第一次手里什么都没有，当场读")

    def test_later_rereads_serve_the_old_copy_and_read_in_the_background(self):
        """出页面不等飞书：过期了先给旧的，后台再读。"""
        store = self._Store({"t/r": {"reasons": ["有负面"], "at": TS}})
        res, ticks = self._make(store)
        old = res.snapshot()
        store.value = {"t/x": {"reasons": ["风控中"], "at": TS + 1}}
        ticks[0] += panel.panel_settings.CACHE_SECONDS + 1
        self.assertEqual(res.snapshot(), old)
        self.assertEqual(store.reads, 1, "页面这一下没读")
        self.assertEqual(len(self.spawned), 1)
        res.snapshot()
        self.assertEqual(len(self.spawned), 1, "已经在读了，不再起第二个")
        self._run_spawned()
        self.assertEqual(res.snapshot(), store.value)

    def test_a_background_read_does_not_overwrite_a_newer_click(self):
        store = self._Store({})
        res, ticks = self._make(store)
        res.snapshot()
        ticks[0] += panel.panel_settings.CACHE_SECONDS + 1
        res.snapshot()                       # 后台读排上了，读的是点之前的那份
        stale = dict(store.value)
        res.mark("t", "r", ["有负面"], None)
        store.value = stale                  # 模拟后台读回来的是点之前的
        self._run_spawned()
        self.assertIn("t/r", res.snapshot(), "后台读回来的旧数据盖掉了刚点的")

    def test_a_failed_read_keeps_the_page_up_and_backs_off(self):
        store = self._Store({"t/r": {"reasons": ["有负面"], "at": TS}})
        res, ticks = self._make(store)
        good = res.snapshot()
        ticks[0] += panel.panel_settings.CACHE_SECONDS + 1
        store.fail = panel.feishu.FeishuError(-1, "超时")
        res.snapshot()
        self._run_spawned()
        self.assertEqual(res.snapshot(), good, "读失败用上一份")
        self.assertEqual(self.spawned, [], "一分钟之内不再试")
        reads = store.reads
        ticks[0] += panel.Resolutions.RETRY_SECONDS + 1
        store.fail = None
        res.snapshot()
        self._run_spawned()
        self.assertEqual(store.reads, reads + 1)

    def test_a_failed_first_read_hides_nothing(self):
        store = self._Store({"t/r": {"reasons": ["有负面"], "at": TS}})
        store.fail = panel.feishu.FeishuError(-1, "超时")
        res, _ = self._make(store)
        self.assertEqual(res.snapshot(), {})

    def test_old_entries_expire_and_the_list_is_capped(self):
        now_ms = int(NOW.timestamp() * 1000)
        day = 86_400_000
        old = {"t/old": {"reasons": ["有负面"], "at": now_ms - (panel.Resolutions.KEEP_DAYS + 1) * day},
               "t/new": {"reasons": ["有负面"], "at": now_ms - day},
               "t/bad": "x"}
        store = self._Store(old)
        res, _ = self._make(store)
        res.mark("t", "r", ["风控中"], None)
        self.assertEqual(sorted(store.value), ["t/new", "t/r"])
        many = {f"t/r{i}": {"reasons": ["有负面"], "at": now_ms - i} for i in range(600)}
        store.value = many
        res.mark("t", "fresh", ["有负面"], None)
        self.assertEqual(len(store.value), panel.Resolutions.MAX_ENTRIES)
        self.assertIn("t/fresh", store.value)
        self.assertIn("t/r0", store.value, "留最近点的")
        self.assertNotIn("t/r599", store.value)

    # ---- Codex 审查 #49 ----

    def test_expired_entries_stop_hiding_without_anyone_clicking(self):
        """过期要在读的时候就生效：没人再点按钮，存着的旧记录也不能一直藏着行。"""
        day = 86_400_000
        store = self._Store({
            "t/old": {"reasons": ["风控中"], "at": TS - (panel.Resolutions.KEEP_DAYS + 1) * day},
            "t/new": {"reasons": ["风控中"], "at": TS - day}})
        res, _ = self._make(store)
        self.assertEqual(sorted(res.snapshot()), ["t/new"])
        self.assertEqual(sorted(res.snapshot()), ["t/new"], "缓存里的那份也一样筛")
        self.assertIn("t/old", store.value, "读的时候不写飞书，下次有人点按钮再删")

    def test_undo_at_the_cap_does_not_evict_someone_elses_entry(self):
        full = {f"t/r{i}": {"reasons": ["有负面"], "at": TS - i}
                for i in range(panel.Resolutions.MAX_ENTRIES)}
        store = self._Store(full)
        res, _ = self._make(store)
        res.unmark("t", "r5")
        entries = {k: v for k, v in store.value.items() if k != negatives.REOPENED_KEY}
        self.assertEqual(len(entries), panel.Resolutions.MAX_ENTRIES - 1)
        self.assertIn(f"t/r{panel.Resolutions.MAX_ENTRIES - 1}", store.value,
                      "撤销一条，最早点的那条不能跟着没")

    def test_undoing_the_oldest_record_of_an_overfull_store_still_reopens_its_negatives(self):
        """存着的记录超了上限（比如之前整批转交执行一次写多了一条），撤销的正好是最早那条
        带「有负面」的「已处理」：先收掉最早的再撤销，撤销那一笔就记不上，攒着的负面评论
        还当处理过。"""
        oldest = f"r{panel.Resolutions.MAX_ENTRIES}"
        for via in ("unmark", "transition"):
            with self.subTest(via=via):
                store = self._Store({f"t/r{i}": {"reasons": ["有负面"], "at": TS - i}
                                     for i in range(panel.Resolutions.MAX_ENTRIES + 1)})
                res, _ = self._make(store)
                if via == "unmark":
                    res.unmark("t", oldest)
                else:
                    res.transition("t", oldest, ["有负面"], TS, "pending", mock.Mock())
                self.assertIn(f"t/{oldest}", store.value.get(negatives.REOPENED_KEY, {}))
                entries = [k for k in store.value if not k.startswith("__")]
                self.assertEqual(len(entries), panel.Resolutions.MAX_ENTRIES)
                self.assertNotIn(f"t/{oldest}", entries)

    def test_an_older_commit_cannot_overwrite_a_newer_one_in_memory(self):
        """先写进飞书的请求晚一步换内存，会把后一个请求的结果盖回旧的。"""
        import threading
        import time as time_mod

        class SlowReturnStore(self._Store):
            def __init__(self):
                super().__init__()
                self.lock = threading.Lock()
                self.calls = 0
                self.first_waiting = threading.Event()
                self.release_first = threading.Event()

            def update_json(self, key, change, default):
                with self.lock:                      # 飞书这边按顺序写
                    self.calls += 1
                    first = self.calls == 1
                    self.value = change(json.loads(json.dumps(self.value)))
                    value = self.value
                if first:                            # 写完了，还没回到面板手里
                    self.first_waiting.set()
                    self.release_first.wait(2)
                return value

        store = SlowReturnStore()
        res, _ = self._make(store)
        a = threading.Thread(target=res.mark, args=("t", "a", ["有负面"], None))
        a.start()
        store.first_waiting.wait(2)
        b = threading.Thread(target=res.mark, args=("t", "b", ["有负面"], None))
        b.start()
        time_mod.sleep(0.05)
        store.release_first.set()
        a.join(2)
        b.join(2)
        self.assertEqual(sorted(res.snapshot()), ["t/a", "t/b"])

    def _overview(self, todos, *, error=""):
        snap = summary.ProjectSnapshot(label="A", app_token="b", table_id="t",
                                       todos=list(todos), error=error)
        return summary.Overview(projects=[snap])

    def _todo(self, rid, reasons, checked=TS):
        return summary.TodoRow(record_id=rid, project="A", record_url="", link_cell="",
                               table_id="t", reasons=list(reasons), checked_at_ms=checked)

    def test_reconcile_strikes_out_problems_that_went_away(self):
        store = self._Store({
            "t/gone": {"reasons": ["置顶掉了"], "seen": TS, "at": TS},
            "t/part": {"reasons": ["风控中", "需重新整理"], "seen": TS, "at": TS},
            "t/same": {"reasons": ["风控中"], "seen": TS, "at": TS}})
        res, _ = self._make(store)
        changed = res.reconcile(self._overview([
            self._todo("part", ["风控中"]), self._todo("same", ["风控中"])]))
        self.assertEqual(changed, 2)
        self.assertNotIn("t/gone", store.value, "重新置顶了 = 这一行不在待办里了")
        self.assertEqual(store.value["t/part"]["reasons"], ["风控中"])
        self.assertEqual(store.value["t/same"]["reasons"], ["风控中"])
        self.assertEqual(res.reconcile(self._overview([
            self._todo("part", ["风控中"]), self._todo("same", ["风控中"])])), 0,
            "没有要改的就不写飞书")

    def test_a_recurring_pin_problem_shows_again(self):
        """置顶掉了 → 点已解决 → 重新置顶好了 → 后来又掉了：要重新显示。"""
        settings = Settings()
        store = self._Store({"t/r": {"reasons": ["置顶掉了"], "seen": TS, "at": TS}})
        res, _ = self._make(store)
        res.reconcile(self._overview([]))                       # 这一轮好了
        again = self._overview([self._todo("r", ["置顶掉了"], checked=TS + 3_600_000)])
        shown = summary.for_display(again, res.snapshot(), settings)
        self.assertEqual([t.record_id for t in shown.todos()], ["r"])

    def test_reconcile_leaves_tables_it_could_not_read_alone(self):
        store = self._Store({"t/r": {"reasons": ["风控中"], "seen": TS, "at": TS}})
        res, _ = self._make(store)
        self.assertEqual(res.reconcile(self._overview([], error="读记录失败")), 0)
        self.assertIn("t/r", store.value)
        other = summary.Overview(projects=[summary.ProjectSnapshot(
            label="B", app_token="b", table_id="other")])
        self.assertEqual(res.reconcile(other), 0, "停用 / 不在这一轮里的表不动")

    def test_reconcile_does_not_undo_a_click_made_meanwhile(self):
        store = self._Store({"t/r": {"reasons": ["风控中"], "seen": TS, "at": TS}})
        res, _ = self._make(store)
        res.snapshot()
        real = store.update_json

        def clicked_meanwhile(key, change, default):
            store.value["t/r"] = {"reasons": ["风控中"], "seen": TS, "at": TS + 5}
            return real(key, change, default)
        store.update_json = clicked_meanwhile
        res.reconcile(self._overview([]))
        self.assertIn("t/r", store.value, "以后来那一次点为准")

    def test_reconciling_never_breaks_the_refresh(self):
        overview = self._overview([])
        res = mock.Mock(spec=panel.Resolutions)
        res.enabled = True
        res.reconcile.side_effect = RuntimeError("飞书挂了")
        lines = []
        run = panel.reconciling(lambda: overview, res, log=lines.append)
        self.assertIs(run(), overview)
        res.reconcile.assert_called_once_with(overview)
        self.assertIn("飞书挂了", lines[0])


class TestTruncationAfterResolutions(unittest.TestCase):
    """先按「已解决」收起来，再按条数上限截（summary.for_display）。"""

    def _todos(self, n, *, adhoc=False, prefix="r"):
        return [summary.TodoRow(record_id=f"{prefix}{i}", project="A", record_url="",
                                link_cell="", table_id="t", reasons=["风控中"],
                                checked_at_ms=TS, adhoc=adhoc, recent=adhoc)
                for i in range(n)]

    def test_resolved_rows_free_their_slots(self):
        snap = summary.ProjectSnapshot(label="A", app_token="b", table_id="t",
                                       todos=self._todos(250))
        resolved = {f"t/r{i}": {"reasons": ["风控中"], "seen": TS, "at": TS}
                    for i in range(200)}
        shown = summary.for_display(summary.Overview(projects=[snap]), resolved, Settings())
        self.assertEqual(len(shown.projects[0].todos), 50, "后面 50 行补上来")
        self.assertEqual(shown.todos_dropped, 0)
        plain = summary.for_display(summary.Overview(projects=[snap]), {}, Settings())
        self.assertEqual(len(plain.projects[0].todos), summary.MAX_TODOS)
        self.assertEqual(plain.todos_dropped, 50)

    def test_truncated_adhoc_rows_are_counted(self):
        snap = summary.ProjectSnapshot(label="A", app_token="b", table_id="t",
                                       adhoc_todos=self._todos(230, adhoc=True, prefix="h"))
        shown = summary.for_display(summary.Overview(projects=[snap]), {}, Settings())
        self.assertEqual(len(shown.projects[0].adhoc_todos), summary.MAX_TODOS)
        self.assertEqual(shown.projects[0].adhoc_dropped, 30)
        self.assertEqual(shown.todos_dropped, 30, "顶栏和页面那句「另有 N 行」要算上它")
        self.assertTrue(shown.projects[0].attention_exact, "项目卡上的数只说在管的行")

    def test_the_panel_reads_everything_and_caps_on_the_way_out(self):
        settings = Settings()
        f = settings.fields
        link = "https://www.xiaohongshu.com/explore/65a1b2c3d4e5f60718293a4b"
        published = int((NOW - timedelta(days=2)).timestamp() * 1000)
        records = [{"record_id": f"r{i}", "fields": {
            f.link: link, f.traffic_status: ["风控中"], f.publish_time: published,
            f.last_updated: TS - 3_600_000}} for i in range(230)]
        overview = panel.collect([("A", FakeTable(healthy_meta(settings), records))],
                                 settings, {}, now=NOW)
        self.assertEqual(len(overview.projects[0].todos), 230, "读表这一步不截")
        self.assertEqual(overview.projects[0].todos_dropped, 0)
        shown = summary.for_display(overview, {}, settings)
        self.assertEqual(len(shown.projects[0].todos), summary.MAX_TODOS)
        self.assertEqual(shown.projects[0].todos_dropped, 30)

    def test_the_page_and_api_go_through_the_cap(self):
        snap = summary.ProjectSnapshot(label="A", app_token="b", table_id="t",
                                       todos=self._todos(230))
        cfg = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0,
                                cache_seconds=999)
        cache = panel.Cache(lambda: summary.Overview(projects=[snap]), ttl=999)
        cache.refresh()
        self.addCleanup(cache.stop)
        quiet = mock.patch.object(panel.PanelHandler, "log_message",
                                  lambda self, fmt, *args: None)
        quiet.start()
        self.addCleanup(quiet.stop)
        server = panel.build_server(cfg, cache, host="127.0.0.1")
        self.addCleanup(server.server_close)
        __import__("threading").Thread(target=server.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(server.shutdown)
        holder = type("H", (), {"port": server.server_address[1], "config": cfg})()
        auth = TestQueueRoute._auth(holder)
        _, api = TestResolveRoute._req(holder, "/api/overview",
                                       headers={"Cookie": auth["Cookie"]})
        self.assertEqual(len(json.loads(api)["todos"]), summary.MAX_TODOS)


class TestServeWiring(unittest.TestCase):
    def test_every_refresh_reconciles_resolutions(self):
        """serve 里缓存用的取数函数，读完表要顺手收拾「已解决」记录。"""
        overview = summary.Overview(projects=[])
        resolutions = mock.Mock(spec=panel.Resolutions)
        resolutions.enabled = True
        server = mock.Mock()
        server.serve_forever.side_effect = KeyboardInterrupt
        with mock.patch.object(panel, "Resolutions", return_value=resolutions), \
             mock.patch.object(panel, "Cache") as cache_cls, \
             mock.patch.object(panel, "build_server", return_value=server), \
             mock.patch("builtins.print"):
            panel.serve(config(), lambda: overview, Settings())
        produce = cache_cls.call_args[0][0]
        self.assertIs(produce(), overview)
        resolutions.reconcile.assert_called_once_with(overview)


class TestResolveRoute(unittest.TestCase):
    """POST /api/resolve，以及页面上真的收起来。"""

    TS = int(NOW.timestamp() * 1000)

    @classmethod
    def setUpClass(cls):
        quiet = mock.patch.object(panel.PanelHandler, "log_message",
                                  lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)
        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32,
                                       port=0, cache_seconds=999)
        cls.config.app_id, cls.config.app_secret = "cli_x", "s"
        cls.store = TestResolutions._Store()
        cls.projects = mock.Mock(spec=panel.Projects)
        cls.projects.enabled = True
        cls.projects._store.return_value = cls.store
        cls.resolutions = panel.Resolutions(cls.projects, log=lambda *a: None)
        todo = summary.TodoRow(record_id="rec1", project="TUGE", record_url="https://x/1",
                               link_cell="", label="那条笔记", app_token="bas", table_id="tblA",
                               reasons=["有负面"], checked_at_ms=cls.TS)
        snap = summary.ProjectSnapshot(label="TUGE", app_token="bas", table_id="tblA",
                                       todos=[todo])
        cache = panel.Cache(lambda: summary.Overview(projects=[snap]), ttl=999)
        cache.refresh()
        cls.cache = cache
        cls.server = panel.build_server(cls.config, cache, projects=cls.projects,
                                        settings=Settings(), resolutions=cls.resolutions,
                                        host="127.0.0.1")
        cls.port = cls.server.server_address[1]
        __import__("threading").Thread(
            target=cls.server.serve_forever, kwargs={"poll_interval": 0.05},
            daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.cache.stop()

    def setUp(self):
        self.store.value = {}
        self.resolutions._data = {}

    _auth = TestQueueRoute._auth

    def _req(self, path, data=None, headers=None):
        import urllib.error
        import urllib.request
        req = urllib.request.Request(f"http://localhost:{self.port}{path}", data=data,
                                     headers=headers or {},
                                     method="POST" if data is not None else "GET")
        try:
            resp = urllib.request.urlopen(req, timeout=5)
            return resp.status, resp.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    def _resolve(self, body, auth=None):
        return self._req("/api/resolve", json.dumps(body).encode(),
                         auth if auth is not None else self._auth())

    def test_needs_a_session_and_a_csrf_header(self):
        body = json.dumps({"table_id": "tblA", "record_id": "rec1", "reasons": ["有负面"]}).encode()
        self.assertEqual(self._req("/api/resolve", body)[0], 401)
        auth = self._auth()
        auth.pop(panel.CSRF_HEADER)
        self.assertEqual(self._req("/api/resolve", body, auth)[0], 403)
        self.assertEqual(self.store.value, {})

    def test_bad_bodies_are_refused(self):
        auth = self._auth()
        for body in ({"table_id": "tblA", "record_id": "rec1"},                  # 没有 reasons
                     {"table_id": "tblA", "record_id": "rec1", "reasons": []},
                     {"table_id": "../x", "record_id": "rec1", "reasons": ["有负面"]},
                     {"table_id": "tblA", "record_id": "rec1", "reasons": ["有负面"],
                      "checked_at_ms": "1"},
                     {"table_id": "tblA", "record_id": "rec1", "reasons": ["\x1b[2J"]},  # 控制字符进日志
                     ["tblA"]):
            status, _ = self._resolve(body, auth)
            self.assertEqual(status, 400, body)
        self.assertEqual(self.store.value, {})

    def test_resolving_hides_the_row_and_undo_brings_it_back(self):
        auth = self._auth()
        status, page = self._req("/monitor", headers={"Cookie": auth["Cookie"]})
        self.assertIn("那条笔记", page)
        self.assertIn("class='resolve'", page)
        status, _ = self._resolve({"table_id": "tblA", "record_id": "rec1",
                                   "reasons": ["有负面"], "checked_at_ms": self.TS}, auth)
        self.assertEqual(status, 200)
        self.assertEqual(self.store.value["tblA/rec1"]["seen"], self.TS)
        _, page = self._req("/monitor", headers={"Cookie": auth["Cookie"]})
        todos = page[page.index("id=s-todo"):page.index("id=s-proj")]
        self.assertIn("没有需要处理的行", todos)
        self.assertIn("1 行标了「已解决」", todos)
        _, api = self._req("/api/overview", headers={"Cookie": auth["Cookie"]})
        self.assertEqual(json.loads(api)["todos"], [])
        self.assertEqual(json.loads(api)["resolved"][0]["record_id"], "rec1")
        self.assertEqual(len(self.cache.view()[0].projects[0].todos), 1, "缓存里那份不动")

        status, _ = self._resolve({"table_id": "tblA", "record_id": "rec1", "undo": True}, auth)
        self.assertEqual(status, 200)
        _, page = self._req("/monitor", headers={"Cookie": auth["Cookie"]})
        self.assertNotIn("标了「已解决」", page)
        self.assertIn("那条笔记", page)

    def test_a_store_failure_is_reported_not_swallowed(self):
        auth = self._auth()
        with mock.patch.object(self.store, "update_json",
                               side_effect=panel.feishu.FeishuError(-1, "没权限")):
            status, out = self._resolve({"table_id": "tblA", "record_id": "rec1",
                                         "reasons": ["有负面"]}, auth)
        self.assertEqual(status, 400)
        self.assertIn("没权限", out)

    def test_it_never_touches_the_business_table(self):
        with mock.patch.object(panel.feishu.Bitable, "batch_update") as batch_update:
            self._resolve({"table_id": "tblA", "record_id": "rec1", "reasons": ["有负面"]})
        batch_update.assert_not_called()


class TestResolveWithoutRegistry(unittest.TestCase):
    def test_says_why_it_cannot_store(self):
        quiet = mock.patch.object(panel.PanelHandler, "log_message",
                                  lambda self, fmt, *args: None)
        quiet.start()
        self.addCleanup(quiet.stop)
        cfg = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0,
                                cache_seconds=999)
        cfg.app_id, cfg.app_secret = "cli_x", "s"
        projects = panel.Projects(cfg, Settings())
        cache = panel.Cache(lambda: summary.Overview(projects=[]), ttl=999)
        cache.refresh()
        self.addCleanup(cache.stop)
        server = panel.build_server(cfg, cache, projects=projects,
                                    resolutions=panel.Resolutions(projects), host="127.0.0.1")
        self.addCleanup(server.server_close)
        __import__("threading").Thread(target=server.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(server.shutdown)
        holder = type("H", (), {"port": server.server_address[1], "config": cfg})()
        auth = TestQueueRoute._auth(holder)
        status, out = TestResolveRoute._req(
            holder, "/api/resolve",
            json.dumps({"table_id": "tblA", "record_id": "rec1", "reasons": ["有负面"]}).encode(),
            auth)
        self.assertEqual(status, 400)
        self.assertIn("找技术配", out)
        _, page = TestResolveRoute._req(holder, "/monitor", headers={"Cookie": auth["Cookie"]})
        self.assertNotIn("class='resolve'", page)


class TestIncompletePaginationAndSnapshotRetention(unittest.TestCase):
    """残缺分页停止发布全量统计与快照保留不变量（Task C）。"""

    def _synth_records(self, count: int, *, start: int = 0, tag_first: bool = False):
        settings = Settings()
        f = settings.fields
        published = int((NOW - timedelta(days=1)).timestamp() * 1000)
        checked = int((NOW - timedelta(hours=10)).timestamp() * 1000)
        out = []
        for idx in range(start, start + count):
            fields = {
                f.link: f"https://www.xiaohongshu.com/explore/{idx + 1:024x}",
                f.publish_time: published,
                f.last_updated: checked,
                f.monitoring: True,
                f.refresh_status: "正常",
                f.comment_count: 8,
            }
            if tag_first and idx == start:
                fields[f.traffic_status] = ["风控中"]
                fields[f.negative_status] = settings.negative_status.found
            out.append({"record_id": f"rec{idx:04d}", "fields": fields})
        return out

    def _paginated_bitable(self, records, *, app_token="appSimA", table_id="tblSimA",
                           fault="", fault_page=0, auth_error=None, meta_none=False):
        from urllib.parse import parse_qs, urlsplit

        meta = None if meta_none else healthy_meta()
        fields_payload = (
            [{"field_name": name, **spec} for name, spec in (meta or {}).items()]
            if meta is not None else []
        )

        def get_fn(url, headers=None, timeout=30.0):
            if meta_none:
                return transport.Response(403, "application/json",
                                          json.dumps({"code": 91403, "msg": "Forbidden"}))
            return transport.Response(
                200, "application/json",
                json.dumps({"code": 0, "data": {"items": fields_payload, "has_more": False}}),
            )

        pages_seen = {"n": 0}

        def post_fn(url, headers=None, body="", timeout=30.0):
            if "tenant_access_token" in url:
                return transport.Response(
                    200, "application/json",
                    json.dumps({"code": 0, "tenant_access_token": "tok-sim", "expire": 7200}),
                )
            if auth_error is not None:
                code, msg = auth_error
                return transport.Response(
                    200, "application/json", json.dumps({"code": code, "msg": msg})
                )
            pages_seen["n"] += 1
            query = parse_qs(urlsplit(url).query)
            size = int(query.get("page_size", ["200"])[0])
            token = query.get("page_token", [""])[0]
            offset = int(token.split("/")[1].rstrip("=")) if token else 0
            end = min(offset + size, len(records))
            more = end < len(records)
            data = {"items": records[offset:end], "has_more": more}
            if more:
                next_tok = f"next+/{end}="
                if pages_seen["n"] == fault_page and fault == "missing":
                    pass
                elif pages_seen["n"] == fault_page and fault == "empty":
                    data["page_token"] = ""
                elif pages_seen["n"] == fault_page and fault == "cycle":
                    data["page_token"] = token
                else:
                    data["page_token"] = next_tok
            return transport.Response(
                200, "application/json", json.dumps({"code": 0, "data": data})
            )

        table = feishu.Bitable("app-sim", "sec-sim", app_token, table_id)
        return table, get_fn, post_fn

    def test_distinguishes_empty_table_first_failure_and_retained_snapshot_and_recovers(self):
        settings = Settings()
        keys = {"tikhub": "k-sim"}
        t1 = NOW
        t2 = NOW + timedelta(minutes=5)
        t3 = NOW + timedelta(minutes=10)

        # (a) 真实 0 行完整空表
        empty_tbl, g0, p0 = self._paginated_bitable([])
        with mock.patch.object(transport, "get", side_effect=g0), \
             mock.patch.object(transport, "post", side_effect=p0), \
             mock.patch("time.sleep"):
            ov_empty = panel.collect([("空项目", empty_tbl)], settings, keys, now=t1)
        p_empty = ov_empty.projects[0]
        self.assertTrue(p_empty.complete)
        self.assertFalse(p_empty.incomplete)
        self.assertEqual(p_empty.error, "")
        self.assertFalse(p_empty.retained_snapshot)
        self.assertEqual(p_empty.snapshot_at, t1)
        self.assertEqual(p_empty.read_state, "empty_complete")
        self.assertEqual((p_empty.total_rows, p_empty.due_rows, p_empty.due_yuan), (0, 0, 0.0))
        self.assertEqual(p_empty.estimate_blocked, "")
        self.assertEqual(p_empty.report_rows, [])

        # (b) 首次无成功历史且第 1 页缺令牌（620 行截在 200 行，绝不得以 14.40 元声称全量）
        rows_620 = self._synth_records(620, tag_first=True)
        trunc_tbl, g1, p1 = self._paginated_bitable(rows_620, fault="missing", fault_page=1)
        with mock.patch.object(transport, "get", side_effect=g1), \
             mock.patch.object(transport, "post", side_effect=p1), \
             mock.patch("time.sleep"):
            ov_first_fail = panel.collect([("项目甲", trunc_tbl)], settings, keys, now=t1)
        p_fail = ov_first_fail.projects[0]
        self.assertFalse(p_fail.complete)
        self.assertTrue(p_fail.incomplete)
        self.assertIn("page_token", p_fail.error)
        self.assertFalse(p_fail.retained_snapshot)
        self.assertIsNone(p_fail.snapshot_at)
        self.assertEqual(p_fail.read_state, "incomplete_no_snapshot")
        self.assertEqual((p_fail.total_rows, p_fail.due_rows, p_fail.due_yuan), (0, 0, 0.0))
        self.assertTrue(p_fail.estimate_blocked)
        self.assertIsNone(p_fail.report_rows)
        self.assertEqual([p.label for p in ov_first_fail.unestimatable], ["项目甲"])

        # (c) 有上次成功完整快照（620 行 = 44.64 元 @ t1）→ 第 2 页缺令牌 @ t2 → 恢复全量 @ t3
        ok_tbl, g_ok, p_ok = self._paginated_bitable(rows_620)
        with mock.patch.object(transport, "get", side_effect=g_ok), \
             mock.patch.object(transport, "post", side_effect=p_ok), \
             mock.patch("time.sleep"):
            ov_good = panel.collect([("项目甲", ok_tbl)], settings, keys, now=t1)
        p_good = ov_good.projects[0]
        self.assertTrue(p_good.complete)
        self.assertEqual((p_good.total_rows, p_good.due_rows), (620, 620))
        self.assertAlmostEqual(p_good.due_yuan, 44.64, places=2)
        self.assertEqual(p_good.snapshot_at, t1)

        mid_tbl, g_mid, p_mid = self._paginated_bitable(rows_620, fault="missing", fault_page=2)
        with mock.patch.object(transport, "get", side_effect=g_mid), \
             mock.patch.object(transport, "post", side_effect=p_mid), \
             mock.patch("time.sleep"):
            ov_retained = panel.collect(
                [("项目甲", mid_tbl)], settings, keys, now=t2, previous=ov_good
            )
        p_ret = ov_retained.projects[0]
        self.assertTrue(p_ret.incomplete)
        self.assertFalse(p_ret.complete)
        self.assertTrue(p_ret.retained_snapshot)
        self.assertEqual(p_ret.read_state, "retained_snapshot")
        self.assertEqual(p_ret.total_rows, 620, "保留上次完整 620 行，不用 400 行残缺页覆盖")
        self.assertEqual(len(p_ret.report_rows), 620)
        self.assertEqual(p_ret.snapshot_at, t1, "保留上次完整快照时间戳 t1")
        self.assertEqual(p_ret.due_yuan, 0.0, "不完整时停报全表预计花费")
        self.assertAlmostEqual(p_ret.last_complete_due_yuan, 44.64, places=2)
        self.assertTrue(p_ret.estimate_blocked)
        self.assertEqual(ov_retained.due_yuan, 0.0)

        rec_tbl, g_rec, p_rec = self._paginated_bitable(rows_620)
        with mock.patch.object(transport, "get", side_effect=g_rec), \
             mock.patch.object(transport, "post", side_effect=p_rec), \
             mock.patch("time.sleep"):
            ov_recovered = panel.collect(
                [("项目甲", rec_tbl)], settings, keys, now=t3, previous=ov_retained
            )
        p_rec_snap = ov_recovered.projects[0]
        self.assertTrue(p_rec_snap.complete)
        self.assertFalse(p_rec_snap.incomplete)
        self.assertFalse(p_rec_snap.retained_snapshot)
        self.assertEqual(p_rec_snap.error, "")
        self.assertEqual(p_rec_snap.estimate_blocked, "")
        self.assertEqual(p_rec_snap.snapshot_at, t3)
        self.assertAlmostEqual(p_rec_snap.due_yuan, 44.64, places=2)

    def test_multi_table_cache_keeps_second_table_working_and_marks_partial_coverage(self):
        settings = Settings()
        keys = {"tikhub": "k-sim"}
        rows_a = self._synth_records(620, start=0, tag_first=True)
        rows_b1 = self._synth_records(100, start=1000)
        rows_b2 = self._synth_records(110, start=1000)
        state = {"step": 0}

        def produce():
            state["step"] += 1
            if state["step"] == 1:
                ta, ga, pa = self._paginated_bitable(rows_a, app_token="appA", table_id="tblSimA")
                tb, gb, pb = self._paginated_bitable(rows_b1, app_token="appB", table_id="tblSimB")
                now = NOW
            elif state["step"] == 2:
                ta, ga, pa = self._paginated_bitable(
                    rows_a, app_token="appA", table_id="tblSimA", fault="empty", fault_page=2
                )
                tb, gb, pb = self._paginated_bitable(rows_b2, app_token="appB", table_id="tblSimB")
                now = NOW + timedelta(minutes=5)
            else:
                ta, ga, pa = self._paginated_bitable(rows_a, app_token="appA", table_id="tblSimA")
                tb, gb, pb = self._paginated_bitable(rows_b2, app_token="appB", table_id="tblSimB")
                now = NOW + timedelta(minutes=10)

            def mux_get(url, headers=None, timeout=30.0):
                return (ga if "tblSimA" in url else gb)(url, headers, timeout)

            def mux_post(url, headers=None, body="", timeout=30.0):
                return (pa if "tblSimA" in url else pb)(url, headers, body, timeout)

            with mock.patch.object(transport, "get", side_effect=mux_get), \
                 mock.patch.object(transport, "post", side_effect=mux_post), \
                 mock.patch("time.sleep"):
                return panel.collect([("项目甲", ta), ("项目乙", tb)], settings, keys, now=now)

        cache = panel.Cache(produce, ttl=999)
        cache.refresh()
        ov1, _, _ = cache.snapshot()
        self.assertTrue(ov1.complete)
        self.assertFalse(ov1.partial)
        self.assertAlmostEqual(ov1.due_yuan, 44.64 + 7.20, places=2)

        # 第 2 轮：项目甲第 2 页空令牌失败，项目乙 110 行正常更新
        cache.refresh()
        ov2, _, fetched2 = cache.snapshot()
        pa2, pb2 = ov2.projects
        self.assertTrue(ov2.partial)
        self.assertTrue(ov2.incomplete)
        self.assertTrue(pa2.incomplete and pa2.retained_snapshot)
        self.assertEqual(pa2.total_rows, 620)
        self.assertEqual(pa2.snapshot_at, NOW)
        self.assertTrue(pb2.complete and not pb2.retained_snapshot)
        self.assertEqual(pb2.total_rows, 110)
        self.assertAlmostEqual(pb2.due_yuan, 7.92, places=2)
        self.assertAlmostEqual(ov2.due_yuan, 7.92, places=2, msg="合计只含完整读回的项目乙")
        self.assertEqual([p.label for p in ov2.unestimatable], ["项目甲"])
        self.assertIn("覆盖范围不全", ov2.coverage_note)

        html = panel_view.overview_page(
            overview=ov2, error="", fetched_at=fetched2, config=config(), csrf="tok"
        )
        self.assertIn("¥7.92+", html)
        self.assertIn("1 张表算不出，这是下界", html)
        self.assertIn("覆盖范围不全", html)
        self.assertIn("只读保留", html)

        # 第 3 轮：项目甲恢复完整数据，自动解除
        cache.refresh()
        ov3, _, _ = cache.snapshot()
        self.assertTrue(ov3.complete)
        self.assertFalse(ov3.partial)
        self.assertEqual(ov3.coverage_note, "")
        self.assertAlmostEqual(ov3.due_yuan, 44.64 + 7.92, places=2)

    def test_expired_user_permission_retains_snapshot_and_recovers(self):
        settings = Settings()
        keys = {"tikhub": "k-sim"}
        rows = self._synth_records(50, tag_first=True)
        ok_tbl, g_ok, p_ok = self._paginated_bitable(rows)
        with mock.patch.object(transport, "get", side_effect=g_ok), \
             mock.patch.object(transport, "post", side_effect=p_ok), \
             mock.patch("time.sleep"):
            ov1 = panel.collect([("项目甲", ok_tbl)], settings, keys, now=NOW)

        for label, kw in [
            ("用户授权过期99991668", {"auth_error": (99991668, "user token expired")}),
            ("协作者被移除元数据不可读", {"meta_none": True}),
        ]:
            with self.subTest(label):
                exp_tbl, g_exp, p_exp = self._paginated_bitable(rows, **kw)
                with mock.patch.object(transport, "get", side_effect=g_exp), \
                     mock.patch.object(transport, "post", side_effect=p_exp), \
                     mock.patch("time.sleep"):
                    ov2 = panel.collect(
                        [("项目甲", exp_tbl)], settings, keys,
                        now=NOW + timedelta(minutes=5), previous=ov1,
                    )
                snap = ov2.projects[0]
                self.assertTrue(snap.incomplete and snap.retained_snapshot)
                self.assertEqual(snap.total_rows, 50, "权限过期绝不能把快照覆盖成 0 行")
                self.assertEqual(snap.snapshot_at, NOW)
                self.assertEqual(snap.due_yuan, 0.0)

    def test_never_infers_deletions_or_commits_settlements_from_incomplete_tables(self):
        from xhsearch import keep, strategy

        settings = Settings()
        kept_key = f"xhs:{1:024x}"
        book = keep.parse(json.dumps({kept_key: {"at": TS, "aka": []}}))

        # 首次无历史失败时：老帖继续查名单不得报 KEEP_MISSING（推断行已删除），须报 KEEP_UNKNOWN
        unread = summary.ProjectSnapshot(
            label="项目甲", app_token="appA", table_id="tblSimA",
            error="读记录失败：缺少 page_token", incomplete=True, report_rows=None,
        )
        posts = summary.keep_list([unread], book)
        self.assertEqual(posts[0].state, summary.KEEP_UNKNOWN)

        # 保留上次完整快照但当前不完整时：trim_resolutions 不划掉已解决记录，snapshot_report 标不可用
        rows = self._synth_records(3, tag_first=True)
        good = summary.build_snapshot(
            label="项目甲", app_token="appA", table_id="tblSimA",
            records=rows[1:], settings=settings, now=NOW,
        )
        failed_current = summary.Overview(projects=[unread])
        retained_ov = summary.retain_complete_snapshots(
            failed_current, summary.Overview(projects=[good], generated_at=NOW)
        )
        # good 里没有 rec0000，若把保留快照当成本轮完整快照就会误删 tblSimA/rec0000 的已解决记录
        resolved = {"tblSimA/rec0000": {"reasons": ["风控中"], "seen": TS, "at": TS}}
        self.assertEqual(summary.trim_resolutions(retained_ov, resolved), {})
        rep = summary.snapshot_report(retained_ov, resolved, settings, TS - 86_400_000, TS, TS)
        self.assertFalse(rep[0]["available"])

        # C -> B 表级不完整状态传播：strategy.build 识别出保留快照下的不完整项目
        board = strategy.build(retained_ov, settings, now=NOW)
        self.assertTrue(any(name == "项目甲" for name, _ in board.incomplete))
        self.assertTrue(board.projects[0].error or getattr(board.projects[0], "incomplete", False))

    def test_batch_operations_disabled_on_incomplete_table_and_work_on_healthy_sibling(self):
        quiet = mock.patch.object(panel.PanelHandler, "log_message", lambda self, fmt, *a: None)
        quiet.start()
        self.addCleanup(quiet.stop)
        cfg = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0, cache_seconds=999)
        cfg.app_id, cfg.app_secret, cfg.registry_target = "cli_x", "s", "appReg:tblReg"
        store = TestResolutions._Store()
        projects = mock.Mock(spec=panel.Projects)
        projects.enabled = True
        projects._store.return_value = store
        from xhsearch import registry as registry_mod
        projects.list.return_value = [
            registry_mod.Entry(record_id="eA", label="项目甲", target="appA:tblSimA",
                               enabled=True, app_token="appA", table_id="tblSimA"),
            registry_mod.Entry(record_id="eB", label="项目乙", target="appB:tblSimB",
                               enabled=True, app_token="appB", table_id="tblSimB"),
        ]
        resolutions = panel.Resolutions(projects, log=lambda *a: None)
        keeping = panel.Keeping(projects, log=lambda *a: None)
        queueing = mock.Mock(spec=panel.Queueing)
        queueing.queue.side_effect = lambda app, tbl, rids: panel.QueueResult(
            queued=len(rids), record_ids=list(rids)
        )

        todo_a = summary.TodoRow(
            record_id="recA1", project="项目甲", record_url="https://feishu.cn/base/appA?table=tblSimA&record=recA1",
            link_cell=f"https://www.xiaohongshu.com/explore/{1:024x}", label="甲笔记",
            app_token="appA", table_id="tblSimA", reasons=["风控中", "有负面"],
            checked_at_ms=TS, post_key=f"xhs:{1:024x}",
        )
        todo_b = summary.TodoRow(
            record_id="recB1", project="项目乙", record_url="https://feishu.cn/base/appB?table=tblSimB&record=recB1",
            link_cell=f"https://www.xiaohongshu.com/explore/{2:024x}", label="乙笔记",
            app_token="appB", table_id="tblSimB", reasons=["风控中", "有负面"],
            checked_at_ms=TS, post_key=f"xhs:{2:024x}",
        )
        row_a = summary.ReportRow(
            record_id="recA1", post_key=f"xhs:{1:024x}", last_checked_ms=TS,
            successfully_checked=True, negative_found=True, negative_digest_count=1,
            negative_count_lower_bound=False,
        )
        row_b = summary.ReportRow(
            record_id="recB1", post_key=f"xhs:{2:024x}", last_checked_ms=TS,
            successfully_checked=True, negative_found=True, negative_digest_count=1,
            negative_count_lower_bound=False,
        )
        state = {"broken": True}

        def produce():
            snap_a = summary.ProjectSnapshot(
                label="项目甲", app_token="appA", table_id="tblSimA",
                total_rows=10, todos=[todo_a], report_rows=[row_a], snapshot_at=NOW,
                error="读记录失败：缺少 page_token" if state["broken"] else "",
                incomplete=state["broken"],
                incomplete_reason="读记录失败：缺少 page_token" if state["broken"] else "",
                retained_snapshot=state["broken"],
            )
            snap_b = summary.ProjectSnapshot(
                label="项目乙", app_token="appB", table_id="tblSimB",
                total_rows=10, todos=[todo_b], report_rows=[row_b], snapshot_at=NOW,
            )
            return summary.Overview(projects=[snap_a, snap_b], generated_at=NOW)

        cache = panel.Cache(produce, ttl=999)
        cache.refresh()
        self.addCleanup(cache.stop)
        server = panel.build_server(
            cfg, cache, projects=projects, queueing=queueing,
            resolutions=resolutions, keeping=keeping, settings=Settings(), host="127.0.0.1",
        )
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(server.shutdown)
        holder = type("H", (), {"port": server.server_address[1], "config": cfg})()
        auth = TestQueueRoute._auth(holder)

        # 1) 批量排队刷新：项目甲（不完整）被拒勾，项目乙（正常）照常执行
        code, q_body = TestResolveRoute._req(
            holder, "/api/queue",
            json.dumps({"rows": [
                {"app_token": "appA", "table_id": "tblSimA", "record_id": "recA1"},
                {"app_token": "appB", "table_id": "tblSimB", "record_id": "recB1"},
            ]}).encode(),
            auth,
        )
        self.assertEqual(code, 200)
        q_payload = json.loads(q_body)
        self.assertEqual(q_payload["queued_records"], ["recB1"])
        self.assertTrue(any("项目甲" in s and "未完整读回" in s for s in q_payload["skipped"]))
        self.assertEqual(queueing.queue.call_count, 1)

        # 2) 转交执行 / 已解决 / 按行加老帖继续查：不完整表项目甲 409，健康表项目乙 200
        code_exec, _ = TestResolveRoute._req(
            holder, "/api/handoff-exec",
            json.dumps({"table_id": "tblSimA", "rows": [
                {"record_id": "recA1", "reasons": ["风控中", "有负面"], "checked_at_ms": TS}
            ]}).encode(),
            auth,
        )
        self.assertEqual(code_exec, 409)
        code_res_a, _ = TestResolveRoute._req(
            holder, "/api/resolve",
            json.dumps({"table_id": "tblSimA", "record_id": "recA1",
                        "reasons": ["风控中", "有负面"], "checked_at_ms": TS}).encode(),
            auth,
        )
        self.assertEqual(code_res_a, 409)
        code_keep_a, _ = TestResolveRoute._req(
            holder, "/api/keep",
            json.dumps({"table_id": "tblSimA", "record_id": "recA1", "preview": True}).encode(),
            auth,
        )
        self.assertEqual(code_keep_a, 409)

        code_res_b, _ = TestResolveRoute._req(
            holder, "/api/resolve",
            json.dumps({"table_id": "tblSimB", "record_id": "recB1",
                        "reasons": ["风控中", "有负面"], "checked_at_ms": TS}).encode(),
            auth,
        )
        self.assertEqual(code_res_b, 200)

        # 3) 项目甲恢复完整读取后，批量排队与标记操作自动恢复可用
        state["broken"] = False
        cache.refresh()
        code_res_a_ok, _ = TestResolveRoute._req(
            holder, "/api/resolve",
            json.dumps({"table_id": "tblSimA", "record_id": "recA1",
                        "reasons": ["风控中", "有负面"], "checked_at_ms": TS}).encode(),
            auth,
        )
        self.assertEqual(code_res_a_ok, 200)

    def test_overview_polling_synchronizes_completeness_notices_and_project_cards(self):
        from tests.test_panel_keep import run_node, script_function

        settings = Settings()
        rows_a = self._synth_records(4)
        snap_ok = summary.build_snapshot(
            label="项目甲", app_token="appA", table_id="tblSimA",
            records=rows_a, settings=settings, now=NOW,
        )
        snap_ok.due_rows = 4
        snap_ok.due_yuan = 0.288
        snap_ok.last_complete_due_rows = 4
        snap_ok.last_complete_due_yuan = 0.288

        failed_a = summary.ProjectSnapshot(
            label="项目甲", app_token="appA", table_id="tblSimA",
            error="读记录失败：缺少 page_token", incomplete=True, report_rows=None,
        )
        ov_healthy = summary.Overview(projects=[snap_ok], generated_at=NOW)
        ov_retained = summary.retain_complete_snapshots(
            summary.Overview(projects=[failed_a]),
            ov_healthy,
        )

        # 初始页面带 #liveCoverage 与 #projectCards 容器
        initial_html = panel_view.overview_page(
            overview=ov_healthy, error="", fetched_at=TS / 1000,
            config=panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0),
        )
        self.assertIn("<div id=liveCoverage></div>", initial_html)
        self.assertIn("<div class=grid id=projectCards>", initial_html)

        # 用 Node 真实执行 updateOverviewSummary（覆盖服务端 HTML 字段 + 纯 JSON 回退两条路径）
        retained_json = panel._project_json(ov_retained.projects[0])
        healthy_json = panel._project_json(snap_ok)
        program = """
var dom = {
  liveCoverage: {innerHTML: ""},
  liveStaleNote: {innerHTML: "<div>old</div>"},
  projectCards: {innerHTML: "", querySelectorAll: function(){ return []; }},
  totalRows: {textContent: ""},
  projectCount: {textContent: ""},
  queuedRows: {textContent: ""},
  dataWhen: {textContent: ""}
};
var kpis = {};
var document = {
  getElementById: function(id){ return dom[id] || null; },
  querySelector: function(){ return null; },
  querySelectorAll: function(){ return []; }
};
function setText(id, v){ if (dom[id]) dom[id].textContent = String(v); }
function updateKpi(label, val, sub){ kpis[label] = {val: val, sub: sub}; }
function esc(s){ return String(s == null ? "" : s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;"); }
function attr(s){ return esc(s).replace(/"/g,"&quot;"); }
function safeUrl(u){ return u && /^https?:\\/\\//i.test(u) ? u : ""; }
function chinaTime(ms){ return "12-13 14:00"; }
var lastCoverage = null, lastProjectsHtml = null, lastKeepNote = null, lastKeepList = null;
var WARN_NOTE_ICON = "<svg></svg>", ERR_CARD_ICON = "<svg></svg>";
FALLBACK
APPLYCOMP
UPDATESUM
var steps = [];
// 1) 从健康状态轮询收到残缺保留快照（纯 JSON 路径：验证 j.coverage_note / retained_snapshot / snapshot_at_ms 生效）
updateOverviewSummary(RETAINED_JSON_ONLY);
steps.push({cov: dom.liveCoverage.innerHTML, cards: dom.projectCards.innerHTML, kpi: kpis["下一轮预计花费"]});
// 2) 下一轮轮询恢复完整读取（服务端 HTML 路径：验证警示消除、卡片恢复正常报价）
updateOverviewSummary(RECOVERED_SERVER_PAYLOAD);
steps.push({cov: dom.liveCoverage.innerHTML, cards: dom.projectCards.innerHTML, kpi: kpis["下一轮预计花费"]});
process.stdout.write(JSON.stringify(steps));
"""
        program = (
            program.replace("FALLBACK", script_function("renderProjectCardFallback"))
            .replace("APPLYCOMP", script_function("applyCompleteness"))
            .replace("UPDATESUM", script_function("updateOverviewSummary"))
            .replace("RETAINED_JSON_ONLY", json.dumps({
                "fetched_at": TS / 1000 + 15,
                "coverage_note": ov_retained.coverage_note,
                "projects": [retained_json],
            }, ensure_ascii=False))
            .replace("RECOVERED_SERVER_PAYLOAD", json.dumps({
                "fetched_at": TS / 1000 + 30,
                "coverage_note": "",
                "coverage_html": panel_view.coverage_note_html(""),
                "projects": [healthy_json],
                "projects_html": panel_view.project_cards_html([snap_ok], 8.0),
            }, ensure_ascii=False))
        )
        step_fail, step_recovered = run_node(program)
        self.assertIn("覆盖范围不全", step_fail["cov"])
        self.assertIn("以下只读保留 12-13 14:00 的上次完整快照", step_fail["cards"])
        self.assertIn("无法估算", step_fail["cards"])
        self.assertEqual(step_fail["kpi"]["val"], "¥0.00+")

        self.assertEqual(step_recovered["cov"], "")
        self.assertNotIn("上次完整快照", step_recovered["cards"])
        self.assertIn("4 行 ≈ ¥0.29", step_recovered["cards"])
        self.assertEqual(step_recovered["kpi"]["val"], "¥0.29")

