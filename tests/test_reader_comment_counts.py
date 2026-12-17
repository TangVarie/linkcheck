"""W-66：真实读者评论数 0 元首页拆分 + 默认关闭的评论多翻页与定点数预算守卫。

全部使用合成夹具（严禁出现真实客户品牌名、表标识或线上评论原文）。
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import cli
from tests.test_failover import NOW, FailoverTest, xhs_row
from tests.test_provision import full_meta
from xhsearch import analyze, brand_views, feishu, provision, runner, schema, transport
from xhsearch.config import Budget, Settings


def _tikhub_xhs_page(
    comments: list[dict],
    *,
    total: int = 35,
    l1: int = 28,
    has_more: bool = False,
    cursor: object = "{}",
    request_id: str = "th-p1",
) -> transport.Response:
    return transport.Response(
        200,
        "application/json",
        json.dumps(
            {
                "code": 200,
                "request_id": request_id,
                "message": "Request successful. This request will incur a charge.",
                "data": {
                    "code": 0,
                    "success": True,
                    "data": {
                        "comments": comments,
                        "comment_count": total,
                        "comment_count_l1": l1,
                        "has_more": has_more,
                        "cursor": cursor,
                        "all_sort_strategies": [{"type": "default"}],
                        "user_id": "u-post-author",
                    },
                },
            },
            ensure_ascii=False,
        ),
        request_id,
    )


def _raw_xhs_comment(
    cid: str,
    content: str,
    *,
    pinned: bool = False,
    author: bool = False,
    subs: list[dict] | None = None,
) -> dict:
    tags = []
    if pinned:
        tags.append({"type": "user_top"})
    if author:
        tags.append({"type": "is_author"})
    return {
        "id": cid,
        "content": content,
        "like_count": 2,
        "create_time": 1_760_000_000_000,
        "ip_location": "Shanghai",
        "show_tags_v2": tags,
        "user": {"nickname": "合成账号"},
        "sub_comment_count": str(len(subs or [])),
        "sub_comments": subs or [],
    }


class TestReaderCommentSplitPure(unittest.TestCase):
    """纯函数层：按 D-155 口径拆出素人、路人、贴主，无关键词标「分不出」且不写路人。"""

    def test_split_with_seed_keywords_matches_tv_d155_exact_formula(self):
        page = {
            "items": [
                # 贴主置顶但命中关键词 -> 先归素人（与 TV is_scripted 优先于 comment_role 一致）
                {
                    "content": "合成置顶引导 #SynthSeedA[搜索高亮]# 在这里",
                    "comment_id": "c-1",
                    "is_pinned": True,
                    "is_author_comment": True,
                    "replies": [
                        # 贴主普通回复（未命中关键词）-> 归贴主
                        {
                            "content": "谢谢支持",
                            "comment_id": "c-1-r1",
                            "is_author_comment": True,
                        },
                        # 路人楼中楼询问 -> 归路人
                        {
                            "content": "请问怎么选尺码？",
                            "comment_id": "c-1-r2",
                            "is_author_comment": False,
                        },
                    ],
                },
                # 素人铺评命中第二个关键词（忽略大小写与标点）-> 归素人
                {
                    "content": "入手了 synth-seed-b 感觉还行",
                    "comment_id": "c-2",
                    "is_author_comment": False,
                },
                # 普通路人评论 -> 归路人
                {
                    "content": "蹲一个后续反馈",
                    "comment_id": "c-3",
                    "is_author_comment": False,
                },
                # 重复的评论 ID（只计首次）
                {
                    "content": "蹲一个后续反馈",
                    "comment_id": "c-3",
                    "is_author_comment": False,
                },
                # 空正文 / 空白 -> 跳过不计（对齐 TV parse_records）
                {
                    "content": "   \n\t  ",
                    "comment_id": "c-empty",
                    "is_author_comment": False,
                },
            ],
            "comment_count": 20,
            "top_level_comment_count": 15,
        }
        snapshot = analyze.read_comment_page("xhs", page)
        counts = analyze.count_reader_comments(
            snapshot, seed_keywords=["SynthSeedA", "SynthSeedB"]
        )
        self.assertEqual(counts.status, "已拆分")
        self.assertEqual(counts.seen, 5)
        self.assertEqual(counts.seeded, 2)     # c-1, c-2
        self.assertEqual(counts.author, 1)     # c-1-r1
        self.assertEqual(counts.passerby, 2)   # c-1-r2, c-3
        self.assertEqual(counts.seeded + counts.author + counts.passerby, counts.seen)

        # 与 format_records 产出的 JSON 逐条核对口径一致性
        records_json = json.loads(
            analyze.format_records(
                snapshot,
                observed_at_ms=1_763_000_000_000,
                seed_keywords=["SynthSeedA", "SynthSeedB"],
            )
        )
        valid_rows = []
        seen_ids = set()
        for entry in records_json["c"]:
            cleaned = analyze._strip_highlight_tag(entry["x"]).strip()
            if not cleaned:
                continue
            if entry["id"] in seen_ids:
                continue
            seen_ids.add(entry["id"])
            valid_rows.append(entry)
        tv_seeded = sum(1 for r in valid_rows if r["k"] == 1)
        tv_author = sum(1 for r in valid_rows if r["k"] != 1 and r["a"] == 1)
        tv_reader = sum(1 for r in valid_rows if r["k"] != 1 and r["a"] != 1)
        self.assertEqual(
            (counts.seen, counts.seeded, counts.author, counts.passerby),
            (len(valid_rows), tv_seeded, tv_author, tv_reader),
        )

    def test_missing_seed_keywords_marks_unsplit_and_never_counts_passerby(self):
        snapshot = analyze.read_comment_page(
            "xhs",
            {
                "items": [
                    {"content": "合成评论一", "comment_id": "c-1", "is_author_comment": False},
                    {"content": "合成评论二", "comment_id": "c-2", "is_author_comment": True},
                ],
                "comment_count": 2,
            },
        )
        for empty_kw in (None, [], ["", "  ，、 "]):
            counts = analyze.count_reader_comments(snapshot, seed_keywords=empty_kw)
            self.assertEqual(counts.status, "分不出")
            self.assertEqual(counts.seen, 2)
            self.assertIsNone(counts.seeded)
            self.assertIsNone(counts.passerby)
            self.assertIsNone(counts.author)

    def test_douyin_identifies_post_author_via_detail_account_ids(self):
        snapshot = analyze.read_comment_page(
            "douyin",
            {
                "items": [
                    {"content": "合成种子词 K01", "comment_id": "d-1", "author_ids": ["u-seed"]},
                    {"content": "贴主补充说明", "comment_id": "d-2", "author_ids": ["u-host"]},
                    {"content": "路人提问", "comment_id": "d-3", "author_ids": ["u-guest"]},
                ],
                "comment_count": 3,
            },
        )
        snapshot.post_author_ids = ("u-host",)
        counts = analyze.count_reader_comments(snapshot, seed_keywords=["K01"])
        self.assertEqual(
            (counts.status, counts.seen, counts.seeded, counts.author, counts.passerby),
            ("已拆分", 3, 1, 1, 1),
        )


class TestReaderCommentColumnsSchemaAndRunner(FailoverTest):
    """表结构、老表兼容、对外视图自动隐藏及 runner 写回行为。"""

    def test_old_tables_without_split_columns_stay_green_and_brand_views_hide_them(self):
        f = self.settings.fields
        split_cols = (
            f.comment_split_status,
            f.seen_comment_count,
            f.seeded_comment_count,
            f.passerby_comment_count,
            f.author_comment_count,
        )
        for col in split_cols:
            self.assertIn(col, schema.downstream_columns(self.settings))
            self.assertNotIn(col, f.must_read())
            self.assertNotIn(col, brand_views.allowed_columns(self.settings))

        meta_old = full_meta(self.settings, drop=split_cols)
        self.assertEqual(schema.schema_problems(self.settings, meta_old), [])
        self.assertEqual(schema.downstream_missing(self.settings, meta_old), list(split_cols))

        # 新建表模板包含全部 5 列且类型正确
        fields, _deferred, _skipped = provision.template_fields(self.settings, "full")
        by_name = {b["field_name"]: b["type"] for b in fields}
        self.assertEqual(by_name[f.comment_split_status], 1)
        for num_col in split_cols[1:]:
            self.assertEqual(by_name[num_col], 2)

    def test_runner_writes_split_columns_when_keywords_present_and_omits_passerby_when_absent(self):
        f = self.settings.fields
        self.settings.detail_within_days = 0
        page = _tikhub_xhs_page(
            [
                _raw_xhs_comment("a1", "包含合成词 AlphaSeed 的评论"),
                _raw_xhs_comment("a2", "贴主回复一句", author=True),
                _raw_xhs_comment(
                    "a3",
                    "路人真实评论一",
                    subs=[_raw_xhs_comment("a3-r1", "路人真实回复二")],
                ),
            ],
            total=12,
            l1=10,
        )

        # 1) 填了评论关键词 -> 写齐五列且通过飞书类型闸
        row_with_kw = xhs_row()
        row_with_kw.seed_keywords = ["AlphaSeed"]
        report_kw = self.run_with(
            on_get=lambda _i: page,
            on_post=lambda _i: self.fail("不该走备胎"),
            rows=[row_with_kw],
        )
        fields_kw = report_kw.outcomes[0].fields
        self.assertEqual(fields_kw[f.comment_split_status], "已拆分")
        self.assertEqual(fields_kw[f.seen_comment_count], 4)
        self.assertEqual(fields_kw[f.seeded_comment_count], 1)
        self.assertEqual(fields_kw[f.author_comment_count], 1)
        self.assertEqual(fields_kw[f.passerby_comment_count], 2)
        self.assertTrue(feishu.value_fits(1, fields_kw[f.comment_split_status]))
        for col in (
            f.seen_comment_count,
            f.seeded_comment_count,
            f.passerby_comment_count,
            f.author_comment_count,
        ):
            self.assertTrue(feishu.value_fits(2, fields_kw[col]))

        # 2) 没填评论关键词 -> 标「分不出」，只写本轮可见评论数，不写素人/路人/贴主
        row_no_kw = xhs_row()
        row_no_kw.seed_keywords = []
        report_no_kw = self.run_with(
            on_get=lambda _i: page,
            on_post=lambda _i: self.fail("不该走备胎"),
            rows=[row_no_kw],
        )
        fields_no_kw = report_no_kw.outcomes[0].fields
        self.assertEqual(fields_no_kw[f.comment_split_status], "分不出")
        self.assertEqual(fields_no_kw[f.seen_comment_count], 4)
        self.assertNotIn(f.seeded_comment_count, fields_no_kw)
        self.assertNotIn(f.passerby_comment_count, fields_no_kw)
        self.assertNotIn(f.author_comment_count, fields_no_kw)


class TestMultiPageSwitchAndFixedPointBudget(FailoverTest):
    """评论多翻页默认关闭、开启时钉死同通道并遵守每篇页数上限、月度定点预算与单轮硬预算。"""

    def setUp(self):
        super().setUp()
        self.settings.detail_within_days = 0

    def test_default_off_and_zero_monthly_cap_never_send_second_page(self):
        calls = []

        def on_get(_i):
            calls.append(1)
            return _tikhub_xhs_page(
                [_raw_xhs_comment("p1-1", "第一页评论")],
                total=50,
                has_more=True,
                cursor='{"cursor":"cur-p2","index":10}',
            )

        # 默认 comment_max_pages == 1
        row = xhs_row()
        row.seed_keywords = ["Alpha"]
        self.run_with(on_get=on_get, on_post=lambda _i: self.fail("不该走备胎"), rows=[row])
        self.assertEqual(len(calls), 1)

        # comment_max_pages = 3 但未开月度预算上限（默认 0.0）-> 失败关闭，仍只发 1 页
        calls.clear()
        self.settings.comment_max_pages = 3
        self.settings.comment_extra_monthly_cap_yuan = 0.0
        self.run_with(on_get=on_get, on_post=lambda _i: self.fail("不该走备胎"), rows=[row])
        self.assertEqual(len(calls), 1)

    def test_multipage_fetches_up_to_page_cap_keeps_digest_on_page1_and_bills_exact_price(self):
        f = self.settings.fields
        self.settings.comment_max_pages = 3
        self.settings.comment_extra_monthly_cap_yuan = 1.0
        pages = [
            _tikhub_xhs_page(
                [
                    _raw_xhs_comment("p1-seed", "第一页铺评 AlphaSeed", pinned=True),
                    _raw_xhs_comment("p1-reader", "第一页路人甲"),
                ],
                total=40,
                has_more=True,
                cursor='{"cursor":"cur-2","index":10}',
                request_id="th-1",
            ),
            _tikhub_xhs_page(
                [
                    _raw_xhs_comment("p2-reader", "第二页路人乙"),
                    _raw_xhs_comment("p2-author", "第二页贴主答复", author=True),
                ],
                total=40,
                has_more=True,
                cursor='{"cursor":"cur-3","index":20}',
                request_id="th-2",
            ),
            _tikhub_xhs_page(
                [
                    _raw_xhs_comment("p3-reader", "第三页路人丙"),
                    # 与第 1 页重复的 ID 应被去重
                    _raw_xhs_comment("p1-reader", "第一页路人甲"),
                ],
                total=40,
                has_more=True,
                cursor='{"cursor":"cur-4","index":30}',
                request_id="th-3",
            ),
        ]
        row = xhs_row()
        row.seed_keywords = ["AlphaSeed"]
        report = self.run_with(
            on_get=lambda i: pages[i],
            on_post=lambda _i: self.fail("不该走备胎"),
            rows=[row],
        )
        requested_urls = list(self.get_calls)

        # 受 comment_max_pages=3 限制，第 3 页即使 has_more=True 也不再翻第 4 页
        self.assertEqual(len(requested_urls), 3)
        self.assertIn("index=0", requested_urls[0])
        self.assertNotIn("cursor=", requested_urls[0])
        self.assertIn("cursor=cur-2", requested_urls[1])
        self.assertIn("index=10", requested_urls[1])
        self.assertIn("cursor=cur-3", requested_urls[2])
        self.assertIn("index=20", requested_urls[2])

        fields = report.outcomes[0].fields
        # 评论区快照仍只展示第 1 页，不混入第 2、3 页
        self.assertIn("第一页路人甲", fields[f.comment_digest])
        self.assertNotIn("第二页路人乙", fields[f.comment_digest])
        self.assertNotIn("第三页路人丙", fields[f.comment_digest])

        # 评论区明细与读者拆分五列汇总去重后的 3 页共 5 条（1 素人 + 1 贴主 + 3 路人）
        self.assertEqual(fields[f.comment_split_status], "已拆分")
        self.assertEqual(fields[f.seen_comment_count], 5)
        self.assertEqual(fields[f.seeded_comment_count], 1)
        self.assertEqual(fields[f.author_comment_count], 1)
        self.assertEqual(fields[f.passerby_comment_count], 3)
        records = json.loads(fields[f.comment_records])
        self.assertEqual([c["id"] for c in records["c"]],
                         ["p1-seed", "p1-reader", "p2-reader", "p2-author", "p3-reader"])

        # 记账沿用现有单价：3 页 × ¥0.072 = ¥0.216
        self.assertAlmostEqual(report.cost_yuan, 0.216, places=6)

    def test_extra_page_error_never_crosses_vendors_and_keeps_page1_intact(self):
        f = self.settings.fields
        self.settings.comment_max_pages = 3
        self.settings.comment_extra_monthly_cap_yuan = 1.0
        answers = [
            _tikhub_xhs_page(
                [_raw_xhs_comment("p1-1", "第一页路人")],
                total=30,
                has_more=True,
                cursor='{"cursor":"cur-2","index":10}',
            ),
            # 第 2 页在 TikHub 报 400（写明不扣费），不该把游标发给 SocialDataX，也不该让整行变刷新失败
            transport.Response(
                400,
                "application/json",
                json.dumps(
                    {
                        "detail": {
                            "code": 400,
                            "message_zh": "请求失败，请重试，本次请求不会被扣费",
                        }
                    },
                    ensure_ascii=False,
                ),
            ),
        ]
        row = xhs_row()
        row.seed_keywords = ["AlphaSeed"]
        with tempfile.TemporaryDirectory() as tmp:
            state_file = str(Path(tmp) / "extra_budget.json")
            self.settings.comment_extra_state_path = state_file
            extra_budget = runner.CommentExtraBudget.from_settings(self.settings)
            report = self.run_with(
                on_get=lambda i: answers[i],
                on_post=lambda _i: self.fail("第 2 页绝不能跨供应商降级到 SocialDataX"),
                rows=[row],
                comment_extra_budget=extra_budget,
            )
            self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
            fields = report.outcomes[0].fields
            self.assertEqual(fields[f.seen_comment_count], 1)
            self.assertEqual(fields[f.passerby_comment_count], 1)
            self.assertIn("评论第 2 页未取到", fields[f.failure_reason])
            # 第 2 页明确免单，月度额外翻页账本已退回 0 元
            self.assertEqual(extra_budget.spent_yuan(), 0.0)

    def test_monthly_and_per_run_fixed_point_budgets_cap_extra_pages(self):
        f = self.settings.fields
        with tempfile.TemporaryDirectory() as tmp:
            state_file = str(Path(tmp) / "extra_budget.json")
            self.settings.comment_max_pages = 4
            # 月上限 ¥0.10：TikHub 单页 ¥0.072，最多只够翻 1 页额外页（第 2 页），第 3 页（累计 ¥0.144）必须拦下
            self.settings.comment_extra_monthly_cap_yuan = 0.10
            self.settings.comment_extra_state_path = state_file

            pages = [
                _tikhub_xhs_page(
                    [_raw_xhs_comment("c1", "第一页路人")],
                    total=40,
                    has_more=True,
                    cursor="cur-2",
                ),
                _tikhub_xhs_page(
                    [_raw_xhs_comment("c2", "第二页路人")],
                    total=40,
                    has_more=True,
                    cursor="cur-3",
                ),
                _tikhub_xhs_page(
                    [_raw_xhs_comment("c3", "第三页不该发出")],
                    total=40,
                    has_more=False,
                ),
            ]
            now_aug = NOW
            row = xhs_row()
            row.seed_keywords = ["SeedX"]
            extra_budget = runner.CommentExtraBudget.from_settings(self.settings)

            self.get_calls.clear()
            report = self.run_with(
                on_get=lambda i: pages[i],
                on_post=lambda _i: self.fail("不该走备胎"),
                rows=[row],
                keys={"tikhub": "th-key"},
                comment_extra_budget=extra_budget,
            )

            self.assertEqual(len(self.get_calls), 2)
            fields = report.outcomes[0].fields
            self.assertEqual(fields[f.seen_comment_count], 2)
            self.assertIn("本月预算上限", fields[f.failure_reason])
            self.assertAlmostEqual(extra_budget.spent_yuan(now=now_aug), 0.072, places=6)

            # 同一自然月新起进程重读 state_path：剩余 ¥0.028 < ¥0.072，不再多翻；跨到下个自然月自动清零恢复
            reloaded = runner.CommentExtraBudget.from_settings(self.settings)
            self.assertIsNone(reloaded.reserve(0.072, now=now_aug))
            now_jan = datetime(2026, 9, 1, 0, 5, tzinfo=timezone.utc)
            ticket_jan = reloaded.reserve(0.072, now=now_jan)
            self.assertIsNotNone(ticket_jan)
            ticket_jan.refund()

            # 单轮硬金额上限 MAX_YUAN_PER_RUN=0.20 时：前 2 页合计 ¥0.144 放行，第 3 页（¥0.216）在发请求前被拦下，且第 3 页月度预留同步退还
            self.settings.comment_extra_monthly_cap_yuan = 5.0
            self.settings.budget = Budget(max_yuan_per_run=0.20)
            fresh_budget = runner.CommentExtraBudget(5.0)
            self.get_calls.clear()
            report2 = self.run_with(
                on_get=lambda i: pages[i],
                on_post=lambda _i: self.fail("不该走备胎"),
                rows=[row],
                keys={"tikhub": "th-key"},
                budget=runner.RunBudget(self.settings.budget),
                comment_extra_budget=fresh_budget,
            )
            self.assertEqual(len(self.get_calls), 2)
            self.assertAlmostEqual(fresh_budget.spent_yuan(now=now_aug), 0.072, places=6)
            self.assertIn("本轮预算不足", report2.outcomes[0].fields[f.failure_reason])

    def test_cli_build_settings_parses_multipage_env_vars_with_safe_defaults(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("COMMENT_MAX_PAGES", None)
            os.environ.pop("COMMENT_EXTRA_MONTHLY_CAP_YUAN", None)
            os.environ.pop("COMMENT_EXTRA_STATE_PATH", None)
            default_cfg = cli.build_settings()
            self.assertEqual(default_cfg.comment_max_pages, 1)
            self.assertEqual(default_cfg.comment_extra_monthly_cap_yuan, 0.0)
            self.assertEqual(default_cfg.comment_extra_state_path, "")

        with mock.patch.dict(
            os.environ,
            {
                "COMMENT_MAX_PAGES": "5",
                "COMMENT_EXTRA_MONTHLY_CAP_YUAN": "50.5",
                "COMMENT_EXTRA_STATE_PATH": "/tmp/synth_comment_extra.json",
            },
            clear=False,
        ):
            custom_cfg = cli.build_settings()
            self.assertEqual(custom_cfg.comment_max_pages, 5)
            self.assertAlmostEqual(custom_cfg.comment_extra_monthly_cap_yuan, 50.5)
            self.assertEqual(custom_cfg.comment_extra_state_path, "/tmp/synth_comment_extra.json")


class TestRailwayLedgerMustSurviveTheRound(FailoverTest):
    """Railway 的 cron 每轮一个新容器：月账本文件不在挂载的 Volume 下，下一轮就清零，
    「北京时间自然月上限」变成每轮上限。这种时候这一轮不翻页（失败关闭），巡查照常。"""

    def setUp(self):
        super().setUp()
        self.settings.detail_within_days = 0
        self.settings.comment_max_pages = 3
        self.settings.comment_extra_monthly_cap_yuan = 1.0
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for name in ("RAILWAY_ENVIRONMENT_NAME", "RAILWAY_VOLUME_MOUNT_PATH", "FEISHU_REGISTRY"):
            os.environ.pop(name, None)

    def build(self, *, store=None):
        out = io.StringIO()
        with mock.patch.object(cli, "_panel_store", return_value=store) as panel_store, \
                contextlib.redirect_stdout(out):
            budget = cli._comment_extra_budget(self.settings, "sweep")
        return budget, out.getvalue(), panel_store

    def test_off_by_default_and_estimate_build_nothing(self):
        self.settings.comment_max_pages = 1
        self.assertIsNone(self.build()[0])
        self.settings.comment_max_pages = 3
        with mock.patch.object(cli, "_panel_store", side_effect=AssertionError("estimate 不该读飞书")):
            self.assertIsNone(cli._comment_extra_budget(self.settings, "estimate"))

    def test_local_state_path_is_used_as_is(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.settings.comment_extra_state_path = str(Path(tmp) / "extra.json")
            budget, said, panel_store = self.build()
        self.assertEqual(budget.state_path, self.settings.comment_extra_state_path)
        self.assertGreater(budget.cap_minor, 0)
        self.assertNotIn("❌", said)
        panel_store.assert_not_called()

    def test_state_path_on_railway_without_a_volume_refuses_multipage(self):
        os.environ["RAILWAY_ENVIRONMENT_NAME"] = "production"
        with tempfile.TemporaryDirectory() as tmp:
            self.settings.comment_extra_state_path = str(Path(tmp) / "extra.json")
            budget, said, _store = self.build()
        self.assertEqual(budget.cap_minor, 0)
        self.assertIsNone(budget.reserve(0.072))
        self.assertIn("❌ 评论多翻页本轮不开", said)
        self.assertIn("没挂 Volume", said)

    def test_state_path_outside_the_mounted_volume_refuses_multipage(self):
        os.environ["RAILWAY_ENVIRONMENT_NAME"] = "production"
        with tempfile.TemporaryDirectory() as volume, tempfile.TemporaryDirectory() as other:
            os.environ["RAILWAY_VOLUME_MOUNT_PATH"] = volume
            self.settings.comment_extra_state_path = str(Path(other) / "extra.json")
            budget, said, _store = self.build()
        self.assertEqual(budget.cap_minor, 0)
        self.assertIn("不在这个服务挂的 Volume 目录下", said)

    def test_state_path_under_the_mounted_volume_is_kept(self):
        os.environ["RAILWAY_ENVIRONMENT_NAME"] = "production"
        with tempfile.TemporaryDirectory() as volume:
            os.environ["RAILWAY_VOLUME_MOUNT_PATH"] = volume
            self.settings.comment_extra_state_path = str(Path(volume) / "w66" / "extra.json")
            budget, said, _store = self.build()
        self.assertGreater(budget.cap_minor, 0)
        self.assertEqual(budget.state_path, self.settings.comment_extra_state_path)
        self.assertNotIn("❌", said)

    def test_registry_store_on_railway_needs_no_volume(self):
        os.environ["RAILWAY_ENVIRONMENT_NAME"] = "production"
        store = object()
        budget, said, _store = self.build(store=store)
        self.assertIs(budget.settings_store, store)
        self.assertEqual(budget.state_path, "")
        self.assertNotIn("❌", said)

    def test_no_registry_on_railway_falls_back_to_a_temp_file_and_refuses(self):
        os.environ["RAILWAY_ENVIRONMENT_NAME"] = "production"
        budget, said, _store = self.build(store=None)
        self.assertEqual(budget.cap_minor, 0)
        self.assertIn("FEISHU_REGISTRY", said)

    def test_the_refused_ledger_stops_refresh_from_building_its_own(self):
        """传给 runner.refresh 的是零额度账本：它不会再按 settings 自己建一份内存账本去翻页。"""
        os.environ["RAILWAY_ENVIRONMENT_NAME"] = "production"
        with tempfile.TemporaryDirectory() as tmp:
            self.settings.comment_extra_state_path = str(Path(tmp) / "extra.json")
            budget, _said, _store = self.build()
        page1 = _tikhub_xhs_page(
            [_raw_xhs_comment("p1-1", "第一页路人")],
            total=40,
            has_more=True,
            cursor='{"cursor":"cur-2","index":10}',
        )
        row = xhs_row()
        row.seed_keywords = ["AlphaSeed"]
        report = self.run_with(
            on_get=lambda i: page1 if i == 0 else self.fail("不该翻第 2 页"),
            on_post=lambda _i: self.fail("不该走备胎"),
            rows=[row],
            comment_extra_budget=budget,
        )
        self.assertEqual(len(self.get_calls), 1)
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)


class TestRegistryLedgerReallyReserves(FailoverTest):
    """Railway 上走的是登记表「面板设置」那本账（cli 没设 COMMENT_EXTRA_STATE_PATH 时用 _panel_store）。
    以前 update_json 少传第三个参数，TypeError 被吞成「已达本月预算上限」：开了也一页都不翻。
    这里用真的 SettingsStore 加 test_trial_panel 的表替身，签名和生产一模一样。"""

    AUG = datetime(2026, 8, 21, 12, 0, tzinfo=timezone.utc)
    SEP = datetime(2026, 9, 1, 0, 5, tzinfo=timezone.utc)   # 北京时间 9 月 1 日 08:05

    def setUp(self):
        super().setUp()
        from tests.test_trial_panel import SettingsTable, settings_store
        self.table = SettingsTable()
        self.store = settings_store(self.table)
        self.settings.detail_within_days = 0

    def budget(self, cap: float) -> runner.CommentExtraBudget:
        return runner.CommentExtraBudget(cap, settings_store=self.store)

    def months(self) -> dict:
        return json.loads(self.table.value(runner.COMMENT_EXTRA_STORE_KEY))["months_minor"]

    def test_reserves_within_the_cap_and_refuses_over_it(self):
        budget = self.budget(0.15)
        first = budget.reserve(0.072, now=self.AUG)
        second = budget.reserve(0.072, now=self.AUG)
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertEqual(budget.last_error, "")
        self.assertEqual(self.months(), {"2026-08": 144_000_000})
        # 第 3 次累计 ¥0.216 > ¥0.15：拒，而且说的是额度用完、不是账本坏了
        self.assertIsNone(budget.reserve(0.072, now=self.AUG))
        self.assertEqual(budget.last_error, "")
        # 另一个进程（下一轮 cron）读同一张表，看到的是同一本账
        self.assertIsNone(self.budget(0.15).reserve(0.072, now=self.AUG))

    def test_refund_gives_the_money_back(self):
        budget = self.budget(0.10)
        ticket = budget.reserve(0.072, now=self.AUG)
        self.assertIsNotNone(ticket)
        self.assertIsNone(budget.reserve(0.072, now=self.AUG))
        self.assertTrue(ticket.refund())
        self.assertEqual(self.months(), {"2026-08": 0})
        self.assertIsNotNone(budget.reserve(0.072, now=self.AUG))

    def test_a_new_beijing_month_starts_from_zero(self):
        budget = self.budget(0.10)
        self.assertIsNotNone(budget.reserve(0.072, now=self.AUG))
        self.assertIsNone(budget.reserve(0.072, now=self.AUG))
        self.assertIsNotNone(budget.reserve(0.072, now=self.SEP))
        self.assertEqual(self.months(), {"2026-08": 72_000_000, "2026-09": 72_000_000})

    def test_a_failed_write_says_ledger_not_cap(self):
        self.table.fail_on = lambda key, _value: key == runner.COMMENT_EXTRA_STORE_KEY
        budget = self.budget(1.0)
        self.assertIsNone(budget.reserve(0.072, now=self.AUG))
        self.assertEqual(budget.last_error, "FeishuError")

    def test_programming_errors_are_not_swallowed_as_cap_reached(self):
        class Broken:
            def update_json(self, key, change):   # 少一个参数：调用方传三个就 TypeError
                raise AssertionError("不该走到这里")

        budget = runner.CommentExtraBudget(1.0, settings_store=Broken())
        with self.assertRaises(TypeError):
            budget.reserve(0.072, now=self.AUG)

    def test_a_full_month_stops_reading_and_writing_feishu(self):
        """额度用完以后：被拒的那一次不写那一行；本轮再要同一个月的，直接拒，飞书一次都不碰。
        update_json 每次都把整张「面板设置」重读一遍再写——每 5 分钟一轮、每个还有下一页的行
        都来一次，用满之后到月底一直空读空写。"""
        budget = self.budget(0.10)
        first = budget.reserve(0.072, now=self.AUG)
        self.assertIsNotNone(first)
        searches, writes = self.table.searches, len(self.table.writes)
        self.assertIsNone(budget.reserve(0.072, now=self.AUG))
        self.assertEqual(budget.last_error, "")
        self.assertEqual(len(self.table.writes), writes, "额度不够就不该写")
        self.assertEqual(self.table.searches, searches + 1)
        for _ in range(10):
            self.assertIsNone(budget.reserve(0.072, now=self.AUG))
            self.assertEqual(budget.last_error, "")
        self.assertEqual(self.table.searches, searches + 1, "同月用满之后不该再读飞书")
        self.assertEqual(len(self.table.writes), writes, "同月用满之后不该再写飞书")
        self.assertEqual(self.months(), {"2026-08": 72_000_000})
        # 换了月份照常去读、照常记
        self.assertIsNotNone(budget.reserve(0.072, now=self.SEP))
        # 本轮自己退了钱：记下的「满了」作废，再要就能拿到
        self.assertTrue(first.refund())
        self.assertIsNotNone(budget.reserve(0.072, now=self.AUG))
        self.assertEqual(self.months(), {"2026-08": 72_000_000, "2026-09": 72_000_000})

    def test_refresh_keeps_page1_when_the_ledger_raises_something_unexpected(self):
        """账本抛的不是飞书 / IO / 值错误（编程错误、回包形状不对）：不吞成「额度已满」，
        也不冒到行级兜底把整行记成「内部错误」——停止翻页，第 1 页照常写，原因里带异常类名。"""
        class Broken:
            def update_json(self, key, change):   # 少一个参数：调用方传三个就 TypeError
                raise AssertionError("不该走到这里")

        self.settings.comment_max_pages = 2
        self.settings.comment_extra_monthly_cap_yuan = 1.0
        page1 = _tikhub_xhs_page([_raw_xhs_comment("p1-1", "第一页路人")], total=40,
                                 has_more=True, cursor='{"cursor":"cur-2","index":10}')
        row = xhs_row()
        row.seed_keywords = ["AlphaSeed"]
        budget = runner.CommentExtraBudget(1.0, settings_store=Broken())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            report = self.run_with(on_get=lambda i: page1 if i == 0 else self.fail("账本出错就不该发"),
                                   on_post=lambda _i: self.fail("不该走备胎"),
                                   rows=[row], keys={"tikhub": "th-key"},
                                   comment_extra_budget=budget)
        self.assertEqual(len(self.get_calls), 1)
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        reason = report.outcomes[0].fields[self.settings.fields.failure_reason]
        self.assertIn("月账本出错（TypeError）", reason)
        self.assertNotIn("本月预算上限", reason)
        self.assertNotIn("内部错误", reason)
        self.assertIn("Traceback", out.getvalue())

    def test_an_unexpected_error_while_refunding_stops_paging_without_raising(self):
        class BrokenRefund:
            def update_json(self, key, change, default):
                raise KeyError("items")           # 飞书回包形状不对那一类

        budget = runner.CommentExtraBudget(1.0, settings_store=BrokenRefund())
        ticket = runner.CommentExtraTicket(budget, "2026-08", 72_000_000)
        snapshot = analyze.Snapshot(platform="xhs")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(runner._refund_extra_ticket(snapshot, ticket))
        self.assertIn("月账本出错（KeyError）", snapshot.extra_comment_error)

    def test_registry_ledger_lets_refresh_turn_the_page(self):
        """端到端：开了开关、账本在登记表里，第 2 页真的发出去、真的记账。"""
        self.settings.comment_max_pages = 2
        self.settings.comment_extra_monthly_cap_yuan = 1.0
        pages = [
            _tikhub_xhs_page([_raw_xhs_comment("p1-1", "第一页路人")], total=40,
                             has_more=True, cursor='{"cursor":"cur-2","index":10}'),
            _tikhub_xhs_page([_raw_xhs_comment("p2-1", "第二页路人")], total=40),
        ]
        row = xhs_row()
        row.seed_keywords = ["AlphaSeed"]
        budget = runner.CommentExtraBudget.from_settings(self.settings, settings_store=self.store)
        report = self.run_with(on_get=lambda i: pages[i],
                               on_post=lambda _i: self.fail("不该走备胎"),
                               rows=[row], keys={"tikhub": "th-key"},
                               comment_extra_budget=budget)
        self.assertEqual(len(self.get_calls), 2)
        fields = report.outcomes[0].fields
        self.assertNotIn("本月预算上限", fields.get(self.settings.fields.failure_reason, ""))
        self.assertEqual(sum(self.months().values()), 72_000_000)

    def test_refresh_reports_a_broken_ledger_as_such(self):
        self.settings.comment_max_pages = 2
        self.settings.comment_extra_monthly_cap_yuan = 1.0
        self.table.fail_on = lambda key, _value: key == runner.COMMENT_EXTRA_STORE_KEY
        page1 = _tikhub_xhs_page([_raw_xhs_comment("p1-1", "第一页路人")], total=40,
                                 has_more=True, cursor='{"cursor":"cur-2","index":10}')
        row = xhs_row()
        row.seed_keywords = ["AlphaSeed"]
        budget = runner.CommentExtraBudget.from_settings(self.settings, settings_store=self.store)
        report = self.run_with(on_get=lambda i: page1 if i == 0 else self.fail("账本没记上就不该发"),
                               on_post=lambda _i: self.fail("不该走备胎"),
                               rows=[row], keys={"tikhub": "th-key"},
                               comment_extra_budget=budget)
        self.assertEqual(report.outcomes[0].status, runner.STATUS_OK)
        reason = report.outcomes[0].fields[self.settings.fields.failure_reason]
        self.assertIn("月账本没记上（FeishuError）", reason)
        self.assertNotIn("本月预算上限", reason)


if __name__ == "__main__":
    unittest.main()
