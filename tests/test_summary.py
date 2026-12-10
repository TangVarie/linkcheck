"""跨表聚合层的单测。全部离线，不需要 API Key，不发任何请求。

这一层的每个数字都会被运营拿去做决定，所以口径必须钉死：
「到期」和「卡住了」不是一回事，没填关键词的行必须被数出来，
取消巡查的行一个数字都不该进。
"""

import unittest
from datetime import datetime, timedelta, timezone

from xhsearch import links, runner, summary
from xhsearch.config import Settings

UTC = timezone.utc
NOW = datetime(2026, 8, 26, 12, 0, tzinfo=UTC)
XHS = "https://www.xiaohongshu.com/explore/65a1b2c3d4e5f60718293a4b"
# 小红书短链：光看链接解不出 note_id，也就解不出发布时刻。
SHORT = "http://xhslink.com/a/AbCdEf"


def ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def record(record_id="rec1", *, settings=None, link=XHS, published_hours_ago=10,
           checked_hours_ago=1, tags=(), refresh_status="", negative_status="",
           pin_status="", queued=False, seed=None, negative=None,
           comment_count=None, diagnosis="", digest="", negative_digest="",
           monitoring=None, extra=None):
    """造一条飞书 record。只填给到的列——飞书对空单元格根本不返回键，
    测试里也照这个来，否则测不到「这一格没值」的路径。"""
    f = (settings or Settings()).fields
    cells = {}
    if link:
        cells[f.link] = link
    if published_hours_ago is not None:
        cells[f.publish_time] = ms(NOW - timedelta(hours=published_hours_ago))
    if checked_hours_ago is not None:
        cells[f.last_updated] = ms(NOW - timedelta(hours=checked_hours_ago))
    if tags:
        cells[f.traffic_status] = list(tags)
    if refresh_status:
        cells[f.refresh_status] = refresh_status
    if negative_status:
        cells[f.negative_status] = negative_status
    if pin_status:
        cells[f.pinned_status] = pin_status
    if queued:
        cells[f.queued] = True
    if monitoring is not None:
        cells[f.monitoring] = monitoring
    if seed:
        cells[f.seed_keywords] = list(seed)
    if negative:
        cells[f.negative_keywords] = list(negative)
    if comment_count is not None:
        cells[f.comment_count] = comment_count
    if diagnosis:
        cells[f.failure_reason] = diagnosis
    if digest:
        cells[f.comment_digest] = digest
    if negative_digest:
        cells[f.negative_digest] = negative_digest
    # 机器不认识的业务列（「笔记内容」之类）。面板要读它，判定链路不碰它。
    cells.update(extra or {})
    return {"record_id": record_id, "fields": cells}


def snapshot(records, settings=None, **kwargs):
    settings = settings or Settings()
    return summary.build_snapshot(
        label="项目A", app_token="bascnAAA", table_id="tblBBB",
        records=records, settings=settings, now=NOW,
        api_keys={"tikhub": "k"}, **kwargs)


class TestCounts(unittest.TestCase):
    def test_empty_table_is_all_zero_and_healthy(self):
        snap = snapshot([])
        self.assertEqual(snap.total_rows, 0)
        self.assertEqual(snap.due_rows, 0)
        self.assertEqual(snap.due_yuan, 0.0)
        self.assertEqual(snap.todos, [])
        self.assertTrue(snap.healthy)

    def test_refresh_status_and_traffic_tags_are_tallied(self):
        snap = snapshot([
            record("r1", refresh_status="正常", tags=["爆贴"]),
            record("r2", refresh_status="正常", tags=["无水花"]),
            record("r3", refresh_status="刷新失败", tags=["风控中", "大爆"]),
        ])
        self.assertEqual(snap.total_rows, 3)
        self.assertEqual(snap.refresh_status_counts, {"正常": 2, "刷新失败": 1})
        self.assertEqual(snap.traffic_tag_counts,
                         {"爆贴": 1, "无水花": 1, "风控中": 1, "大爆": 1})

    def test_a_row_can_carry_several_tags_and_each_is_counted(self):
        snap = snapshot([record("r1", tags=["风控中", "疑似限流", "大爆"])])
        self.assertEqual(snap.traffic_tag_counts,
                         {"风控中": 1, "疑似限流": 1, "大爆": 1})

    def test_negative_and_pin_lost_counted_from_their_own_columns(self):
        settings = Settings()
        snap = snapshot([
            record("r1", negative_status=settings.negative_status.found),
            record("r2", negative_status=settings.negative_status.clean),
            record("r3", pin_status=settings.pin_status.pinned_lost),
            record("r4", pin_status=settings.pin_status.pinned_ok),
        ], settings)
        self.assertEqual(snap.negative_rows, 1)
        self.assertEqual(snap.pin_lost_rows, 1)

    def test_queued_rows_counted(self):
        snap = snapshot([record("r1", queued=True), record("r2")])
        self.assertEqual(snap.queued_rows, 1)


class TestFreshness(unittest.TestCase):
    def test_due_matches_row_is_due_exactly(self):
        """面板报的「到期」必须和 sweep 真正会刷的是同一批，
        否则「预计花费」永远对不上账。"""
        settings = Settings()
        records = [
            record("fresh", published_hours_ago=10, checked_hours_ago=1),
            record("due", published_hours_ago=10, checked_hours_ago=20),
        ]
        snap = snapshot(records, settings)
        expected = [r for r in (runner.row_from_record(rec, settings) for rec in records)
                    if r.is_due(settings, NOW)]
        self.assertEqual(snap.due_rows, len(expected))
        self.assertEqual(snap.due_rows, 1)

    def test_due_is_not_the_same_as_stale(self):
        """刚过期 8 小时的行是「到期」，但不是「卡住了」——
        cron 每 5 分钟一轮，任何时刻都有一批刚到期的行。"""
        snap = snapshot([record("r1", published_hours_ago=10, checked_hours_ago=9)])
        self.assertEqual(snap.due_rows, 1)
        self.assertEqual(snap.stale_rows, 0)

    def test_stale_needs_twice_the_interval(self):
        # 0-2 天档间隔 8 小时，两倍 = 16 小时。
        snap = snapshot([record("r1", published_hours_ago=30, checked_hours_ago=20)])
        self.assertEqual(snap.stale_rows, 1)
        self.assertIn("卡住了", snap.todos[0].reasons)

    def test_never_checked_managed_row_is_stale(self):
        snap = snapshot([record("r1", published_hours_ago=10, checked_hours_ago=None)])
        self.assertEqual(snap.never_checked_rows, 1)
        self.assertEqual(snap.stale_rows, 1)

    def test_archived_rows_are_never_stale(self):
        """归档的行本来就不再自动刷，把它报成「卡住了」是纯噪声。"""
        snap = snapshot([record("r1", published_hours_ago=24 * 400,
                                checked_hours_ago=24 * 300)])
        self.assertEqual(snap.archived_rows, 1)
        self.assertEqual(snap.stale_rows, 0)
        self.assertEqual(snap.due_rows, 0)

    def test_missing_publish_time_is_not_reported_as_stale(self):
        """发布时间读不出来是「那一格有问题」，诊断信息里已经在报了，
        不该在面板上占第二个位置。它有自己的计数，见 TestMissingPublishTime。"""
        snap = snapshot([record("r1", published_hours_ago=None,
                                checked_hours_ago=24 * 30)])
        self.assertEqual(snap.stale_rows, 0)

    def test_oldest_checked_is_the_minimum(self):
        snap = snapshot([
            record("r1", checked_hours_ago=1),
            record("r2", checked_hours_ago=50),
            record("r3", checked_hours_ago=10),
        ])
        self.assertEqual(snap.oldest_checked_ms, ms(NOW - timedelta(hours=50)))


class TestMissingPublishTime(unittest.TestCase):
    """「发布时间」空着的在管行要被单独数出来。

    它不报出来就完全没有声音：不算「卡住了」、不进待办，而 analyze 那句 ⚠
    只在评论数够不上任何热度档时才写。代价是这些行**永远不归档**，
    按最快的一档一直刷到有人发现为止。

    链接 ID 里解得出发布时刻的行（小红书 note_id、抖音 aweme_id）**不算**：
    它们按 ID 时间照常分层、归档（rows.Row.publish_ms），没有在空转。
    所以这一组用小红书短链——光看链接解不出时间，那才是真空转的那种。
    """

    def test_managed_row_without_publish_time_is_counted(self):
        snap = snapshot([
            record("r1", published_hours_ago=None, link=SHORT),
            record("r2", published_hours_ago=10),
        ])
        self.assertEqual(snap.missing_publish_time_rows, 1)
        self.assertEqual(snap.rows_without_publish_time, ["r1"])

    def test_unmonitored_rows_do_not_count(self):
        """没勾「是否巡查」的多半是还没发的草稿：它本来就不刷，
        报出来只是噪声（owner 2026-09 拍板）。"""
        snap = snapshot([
            record("draft", published_hours_ago=None, monitoring=False, link=SHORT),
            record("live", published_hours_ago=None, monitoring=True, link=SHORT),
        ])
        self.assertEqual(snap.missing_publish_time_rows, 1)
        self.assertEqual(snap.rows_without_publish_time, ["live"])

    def test_no_monitoring_column_counts_everything(self):
        """表里没有那一列时 row.monitoring 默认 True，这个数就和卡上
        别的数一个口径——那种表另有一条体检提示在说这件事。"""
        snap = snapshot([record("r1", published_hours_ago=None, link=SHORT)])
        self.assertEqual(snap.missing_publish_time_rows, 1)

    def test_it_is_not_a_todo(self):
        """没填发布时间不是「出事了」，是「那一格没填」。
        混进待办会把真正的风控行往下挤。"""
        snap = snapshot([record("r1", published_hours_ago=None, link=SHORT)])
        self.assertEqual(snap.todos, [])

    def test_the_id_list_is_capped_but_the_count_is_not(self):
        records = [record(f"r{i}", published_hours_ago=None, link=SHORT) for i in range(5)]
        snap = snapshot(records, max_todos=2)
        self.assertEqual(snap.missing_publish_time_rows, 5)
        self.assertEqual(len(snap.rows_without_publish_time), 2)

    def test_a_blank_publish_time_with_an_id_in_the_link_is_not_spinning(self):
        """note_id 里编着发布时刻：帖龄照样算得出来，到点照样归档，不报。"""
        snap = snapshot([record("r1", published_hours_ago=None)])   # 65a1b2c3… = 2024-01
        self.assertEqual(snap.missing_publish_time_rows, 0)
        self.assertEqual(snap.archived_rows, 1)

    def test_a_filled_publish_time_counts_nothing(self):
        snap = snapshot([record("r1", published_hours_ago=10)])
        self.assertEqual(snap.missing_publish_time_rows, 0)
        self.assertEqual(snap.rows_without_publish_time, [])


class TestKeywordCoverage(unittest.TestCase):
    def test_counts_and_lists_the_rows_without_keywords(self):
        snap = snapshot([
            record("r1", seed=["西地那非"], negative=["过敏"]),
            record("r2", seed=["西地那非"]),
            record("r3"),
        ])
        self.assertEqual(snap.seed_keyword_rows, 2)
        self.assertEqual(snap.negative_keyword_rows, 1)
        self.assertEqual(snap.rows_without_seed_keyword, ["r3"])
        self.assertEqual(snap.rows_without_negative_keyword, ["r2", "r3"])

    def test_missing_keywords_is_not_a_todo(self):
        """没填词不是「出问题了」，是「还没配」。它属于覆盖度那一行，
        混进待办会把真正的风控行淹掉。"""
        snap = snapshot([record("r1")])
        self.assertEqual(snap.todos, [])


class TestTodos(unittest.TestCase):
    def test_risk_tag_becomes_a_todo(self):
        snap = snapshot([record("r1", tags=["风控中"])])
        self.assertEqual(len(snap.todos), 1)
        self.assertEqual(snap.todos[0].reasons, ["风控中"])

    def test_todo_carries_the_deep_link_to_that_row(self):
        snap = snapshot([record("recXYZ", tags=["风控中"])],
                        feishu_base="https://acme.feishu.cn")
        self.assertEqual(
            snap.todos[0].record_url,
            "https://acme.feishu.cn/base/bascnAAA?table=tblBBB&record=recXYZ")

    def test_todo_carries_diagnosis_verbatim(self):
        snap = snapshot([record("r1", refresh_status="刷新失败",
                                diagnosis="transport: 连接超时")])
        self.assertEqual(snap.todos[0].diagnosis, "transport: 连接超时")

    def test_normal_row_is_not_a_todo(self):
        snap = snapshot([record("r1", refresh_status="正常", tags=["爆贴"])])
        self.assertEqual(snap.todos, [])

    def test_reasons_are_deduped(self):
        snap = snapshot([record("r1", tags=["风控中"], refresh_status="已失效")])
        self.assertEqual(snap.todos[0].reasons, ["风控中", "已失效"])

    def test_todos_sorted_by_severity(self):
        settings = Settings()
        snap = snapshot([
            record("pin", pin_status=settings.pin_status.pinned_lost),
            record("neg", negative_status=settings.negative_status.found),
            record("risk", tags=["风控中"]),
        ], settings)
        self.assertEqual([t.record_id for t in snap.todos], ["risk", "neg", "pin"])

    def test_digest_is_withheld_by_default(self):
        """评论正文、昵称、IP 属地是别人的个人信息，
        「评论区快照」（整页评论）默认不因为「顺手」就上一个公网页面。"""
        snap = snapshot([record("r1", tags=["风控中"], digest="张三：这个真好用",
                                negative_digest="李四：踩雷")])
        self.assertEqual(snap.todos[0].digest, "")

    def test_negative_snapshot_is_carried_whatever_the_switch(self):
        """「负面评论快照」只有命中负面词的那几条。运营要在待办详情里直接看到是哪几条、
        命中了什么词；负责人定的不看 PANEL_SHOW_DIGEST（2026-11-12）。"""
        rows = [record("r1", tags=["风控中"], digest="张三：这个真好用",
                       negative_digest="1. [命中「踩雷」 · 广东] 李四: 踩雷")]
        for shown in (False, True):
            todo = snapshot(rows, show_digest=shown).todos[0]
            self.assertEqual(todo.negative_digest, "1. [命中「踩雷」 · 广东] 李四: 踩雷")

    def test_digest_shown_when_explicitly_enabled(self):
        snap = snapshot([record("r1", tags=["风控中"], digest="张三：这个真好用")],
                        show_digest=True)
        self.assertEqual(snap.todos[0].digest, "张三：这个真好用")

    def test_todos_are_capped(self):
        snap = snapshot([record(f"r{i}", tags=["风控中"]) for i in range(50)],
                        max_todos=10)
        self.assertEqual(len(snap.todos), 10)


class TestPanelFields(unittest.TestCase):
    def test_digest_columns_only_requested_when_shown(self):
        settings = Settings()
        without = summary.panel_fields(settings)
        self.assertNotIn(settings.fields.comment_digest, without)
        self.assertIn(settings.fields.negative_digest, without, "负面评论快照总是读")
        with_digest = summary.panel_fields(settings, show_digest=True)
        self.assertIn(settings.fields.comment_digest, with_digest)
        self.assertIn(settings.fields.negative_digest, with_digest)

    def test_includes_the_columns_the_verdict_path_does_not_need(self):
        """面板要靠这几列回答「这行怎么了」。诊断信息和负面状态判定链路不读；
        巡查状态现在选行要认（熔断记过失败的行提前复查），已进 must_read，
        面板照样要拿到它。"""
        settings = Settings()
        fields = summary.panel_fields(settings)
        for column in (settings.fields.refresh_status, settings.fields.failure_reason,
                       settings.fields.negative_status):
            self.assertIn(column, fields)
        for column in (settings.fields.failure_reason, settings.fields.negative_status):
            self.assertNotIn(column, settings.fields.must_read())

    def test_no_duplicates(self):
        fields = summary.panel_fields(Settings(), show_digest=True)
        self.assertEqual(len(fields), len(set(fields)))


class TestTextWithoutUrls(unittest.TestCase):
    """「哪一条」的兜底：分享文案抠掉链接之后剩的字。"""

    def test_share_text_keeps_the_title_and_loses_the_link(self):
        cell = ("77 露营装备清单 - 小红书 😆 abcDEF😆 " + XHS +
                " 😆 复制本条信息，打开【小红书】App查看精彩内容！")
        left = links.text_without_urls(cell)
        self.assertIn("露营装备清单", left)
        self.assertNotIn("xiaohongshu.com", left)
        self.assertNotIn("http", left)

    def test_a_bare_link_leaves_nothing(self):
        """整格只有一条链接 → 空串，让 row_label 落到笔记 ID。

        直接把原文前十几个字拿去显示的话，每一行都是
        `https://www.xiaohongsh…`，一模一样，等于这一栏没显示。
        """
        self.assertEqual(links.text_without_urls(XHS), "")

    def test_a_scheme_less_short_link_takes_its_path_with_it(self):
        """只剥域名会在文本里留下一截 `/a/AbC`，比留着整条链接还难认。"""
        self.assertEqual(links.text_without_urls("xhslink.com/a/AbC 露营装备"),
                         "露营装备")

    def test_chinese_glued_to_the_link_survives(self):
        """`_URL_RE` 的 CJK 右边界：不排 CJK 会把「很火」一起吞掉。"""
        self.assertEqual(links.text_without_urls("看这条https://v.douyin.com/xxx很火"),
                         "看这条 很火")


class TestFirstUrl(unittest.TestCase):
    def test_the_url_inside_a_share_text(self):
        cell = "露营清单｜第三个坑 https://www.xiaohongshu.com/explore/65a1b2c3d4e5f60718293a4b，复制打开"
        self.assertEqual(links.first_url(cell),
                         "https://www.xiaohongshu.com/explore/65a1b2c3d4e5f60718293a4b")

    def test_no_url_is_an_empty_string(self):
        self.assertEqual(links.first_url("65a1b2c3d4e5f60718293a4b"), "")
        self.assertEqual(links.first_url(""), "")

    def test_fullwidth_colon_is_normalized(self):
        self.assertEqual(links.first_url("https：//xhslink.com/a/AbC"), "https://xhslink.com/a/AbC")


class TestEvalWindowInThePanel(unittest.TestCase):
    """记了评估基线、还是评估中的行 cron 每 24 小时查一次；面板算到期得用同一份输入，
    不然「到期待刷 / 预计花费 / 卡住了」按 72 小时算，和 cron 对不上。"""

    def _rec(self, *, baseline):
        f = Settings().fields
        extra = ({f.eval_baseline_count: 30,
                  f.eval_baseline_time: ms(NOW - timedelta(hours=25))} if baseline else {})
        return record(published_hours_ago=240, checked_hours_ago=25, tags=["评估中"],
                      comment_count=33, extra=extra)

    def test_the_panel_reads_the_baseline_columns(self):
        f = Settings().fields
        wanted = summary.panel_fields(Settings())
        self.assertIn(f.eval_baseline_count, wanted)
        self.assertIn(f.eval_baseline_time, wanted)

    def test_a_row_in_the_window_is_due_after_24_hours(self):
        self.assertEqual(snapshot([self._rec(baseline=True)]).due_rows, 1)
        self.assertEqual(snapshot([self._rec(baseline=False)]).due_rows, 0)


class TestPersonaAndPostLink(unittest.TestCase):
    """待办行上的「素人编号」和「帖子链接」。"""

    def test_both_come_from_the_row(self):
        rec = record(refresh_status="刷新失败", link="新款按摩椅 " + XHS + " 复制打开",
                     extra={summary.PERSONA_COLUMN: " SR-012 "})
        todo = snapshot([rec]).todos[0]
        self.assertEqual(todo.persona, "SR-012")
        self.assertEqual(todo.post_url, XHS)

    def test_missing_values_stay_empty(self):
        rec = record(refresh_status="刷新失败", link="65a1b2c3d4e5f60718293a4b")
        todo = snapshot([rec]).todos[0]
        self.assertEqual((todo.persona, todo.post_url), ("", ""))


class TestPickLabelColumn(unittest.TestCase):
    def test_candidates_are_tried_in_order(self):
        self.assertEqual(summary.pick_label_column({"文案", "笔记内容", "标题"}),
                         "笔记内容")
        self.assertEqual(summary.pick_label_column({"文案", "标题"}), "文案")

    def test_no_candidate_matches_gives_empty(self):
        self.assertEqual(summary.pick_label_column({"反馈链接", "平台"}), "")

    def test_explicit_config_beats_the_candidates(self):
        self.assertEqual(
            summary.pick_label_column({"笔记内容", "我自己的文案列"}, "我自己的文案列"),
            "我自己的文案列")

    def test_a_configured_column_that_is_not_there_is_not_silently_swapped(self):
        """配错了就该空着、让面板报出来。悄悄换一列 = 配置没生效却没人知道。"""
        self.assertEqual(summary.pick_label_column({"笔记内容"}, "打错的列名"), "")


class TestRowLabel(unittest.TestCase):
    """待办行上「哪一条」的取值。运营拿它去飞书表里 Ctrl+F 定位，
    所以每一档兜底都必须是**这一行独有**的字，不能各行长一样。"""

    def _label(self, **kwargs):
        column = kwargs.pop("label_column", "笔记内容")
        snap = snapshot([record("r1", tags=["风控中"], **kwargs)],
                        label_column=column)
        return snap.todos[0].label

    def test_the_content_column_wins(self):
        label = self._label(extra={"笔记内容": "露营装备清单｜新手别踩这几个坑"})
        self.assertEqual(label, "露营装备清单｜新手别踩这几个坑")

    def test_an_empty_content_cell_falls_back_to_the_share_text(self):
        """列建了但那一格没填 —— 空字符串不是「有值」。"""
        label = self._label(extra={"笔记内容": ""},
                            link="77 露营装备清单 - 小红书 " + XHS)
        self.assertEqual(label, "77 露营装备清单 - 小红书")

    def test_no_content_column_falls_back_to_the_share_text(self):
        label = self._label(label_column="",
                            link="77 露营装备清单 - 小红书 " + XHS)
        self.assertEqual(label, "77 露营装备清单 - 小红书")

    def test_a_bare_link_falls_back_to_the_note_id(self):
        """网址前缀每行都一样，认不出来；笔记 ID 在表里搜得到。"""
        self.assertEqual(self._label(label_column="", link=XHS),
                         "65a1b2c3d4e5f60718293a4b")

    def test_nothing_usable_is_an_empty_label_not_a_crash(self):
        self.assertEqual(self._label(label_column="", link="   "), "")

    def test_rich_text_content_cells_are_read_as_text(self):
        """飞书文本列读出来可能是富文本分段数组。"""
        label = self._label(extra={"笔记内容": [{"type": "text", "text": "露营装备清单"}]})
        self.assertEqual(label, "露营装备清单")


class TestOverview(unittest.TestCase):
    def test_totals_add_up_across_projects(self):
        # r1 距上次检查 20 小时、0-2 天档间隔 8 小时 → 超两倍，算「卡住了」。
        a = snapshot([record("r1", checked_hours_ago=20), record("r2", queued=True)])
        b = summary.build_snapshot(
            label="项目B", app_token="bascnCCC", table_id="tblDDD",
            records=[record("r3", tags=["风控中"])], settings=Settings(),
            now=NOW, api_keys={"tikhub": "k"})
        overview = summary.Overview(projects=[a, b])
        self.assertEqual(overview.total_rows, 3)
        self.assertEqual(overview.queued_rows, 1)
        self.assertEqual(overview.stale_rows, 1)
        # 跨表拉平：A 的「卡住了」+ B 的「风控中」，风控排前面。
        self.assertEqual([t.record_id for t in overview.todos()], ["r3", "r1"])

    def test_todos_are_flattened_and_sorted_across_projects(self):
        settings = Settings()
        a = summary.build_snapshot(
            label="A", app_token="t1", table_id="tb1", settings=settings, now=NOW,
            records=[record("pin", pin_status=settings.pin_status.pinned_lost)])
        b = summary.build_snapshot(
            label="B", app_token="t2", table_id="tb2", settings=settings, now=NOW,
            records=[record("risk", tags=["风控中"])])
        overview = summary.Overview(projects=[a, b])
        self.assertEqual([t.record_id for t in overview.todos()], ["risk", "pin"])

    def test_a_broken_table_does_not_blank_the_others(self):
        good = snapshot([record("r1")])
        bad = summary.ProjectSnapshot(label="坏表", app_token="x", table_id="y",
                                      error="读不到字段元数据")
        overview = summary.Overview(projects=[good, bad])
        self.assertEqual(overview.total_rows, 1)
        self.assertEqual([p.label for p in overview.unhealthy_projects], ["坏表"])


class TestReportFlags(unittest.TestCase):
    """日报里的链接失效、风控中、爆贴、大爆、置顶掉了（2026-12-07 会议要的）。

    验收的口径：日报里每个数 = 项目卡「费用、巡检与字段详情」里同名小标签的数 =
    飞书按「流量状态 包含 X」且勾了「是否巡查」筛出的行数。"""

    def flags(self, snap, settings=None):
        return summary.snapshot_report(summary.Overview(projects=[snap]), {},
                                       settings or Settings(), ms(NOW - timedelta(days=1)),
                                       ms(NOW + timedelta(hours=1)), ms(NOW))[0]

    def test_report_rows_carry_the_current_tags_pin_and_status(self):
        settings = Settings()
        snap = snapshot([record("r1", tags=["爆贴", "风控中"], refresh_status="正常",
                                pin_status=settings.pin_status.pinned_lost)], settings)
        row = snap.report_rows[0]
        self.assertEqual(row.tags, ["爆贴", "风控中"])
        self.assertEqual(row.pin_status, settings.pin_status.pinned_lost)
        self.assertEqual(row.refresh_status, "正常")

    def test_the_counts_are_the_project_card_counts(self):
        settings = Settings()
        snap = snapshot([
            record("r1", tags=["链接失效", "风控中"]),     # 一行可以同时算进两样
            record("r2", tags=["爆贴"]),
            record("r3", tags=["大爆"]),                   # 大爆不算进爆贴：同一行只挂一档
            record("r4", tags=["爆贴预备"]),               # 人工值，只认精确的选项名
            record("r5", tags=["无水花"], pin_status=settings.pin_status.pinned_lost),
            record("r6", pin_status=settings.pin_status.pinned_ok),
        ], settings)
        item = self.flags(snap, settings)
        self.assertEqual(item["flags"], {"link_dead": 1, "risk": 1, "hot": 1, "super_hot": 1,
                                         "pin_lost": 1, "no_pin": 0, "no_pin_archived": 0})
        card = snap.traffic_tag_counts
        self.assertEqual([item["flags"][k] for k in ("link_dead", "risk", "hot", "super_hot")],
                         [card["链接失效"], card["风控中"], card["爆贴"], card["大爆"]])
        self.assertEqual(item["flags"]["pin_lost"], snap.pin_lost_rows)
        self.assertEqual(item["flag_ids"]["link_dead"], ["r1"])
        self.assertEqual(item["flag_ids"]["pin_lost"], ["r5"])

    def test_rows_not_posts_and_only_watched_rows(self):
        """同一篇登记两行算两行（飞书筛出来也是两行）；没勾「是否巡查」、最近临时查过的行不算。"""
        snap = snapshot([record("r1", tags=["爆贴"]), record("r2", tags=["爆贴"])])
        snap.report_rows.extend(summary.build_report_rows(
            [record("adhoc", tags=["爆贴", "链接失效"])], Settings(), now=NOW, adhoc=True))
        item = self.flags(snap)
        self.assertEqual(item["flags"]["hot"], 2)
        self.assertEqual(item["flags"]["link_dead"], 0)

    def test_a_missing_column_is_unknown_not_zero(self):
        snap = snapshot([record("r1", tags=["爆贴"])])
        snap.report_tags_available = False
        item = self.flags(snap)
        self.assertEqual(item["flags"], {"link_dead": None, "risk": None, "hot": None,
                                         "super_hot": None, "pin_lost": 0, "no_pin": None,
                                         "no_pin_archived": None})
        snap.report_tags_available, snap.report_pin_available = True, False
        item = self.flags(snap)
        self.assertEqual(item["flags"]["hot"], 1)
        self.assertIsNone(item["flags"]["pin_lost"])
        self.assertIsNone(item["flag_ids"]["pin_lost"])
        self.assertIsNone(item["flags"]["no_pin"], "缺置顶状态：爆了没置顶待核实，不写 0")
        self.assertIsNone(item["flag_ids"]["no_pin_archived"])
        broken = summary.ProjectSnapshot("坏表", "x", "y", error="读不到")
        self.assertEqual(set(self.flags(broken)["flags"].values()), {None})

    def test_tag_names_come_from_the_settings(self):
        settings = Settings()
        settings.tags.hot = "爆款"
        item = self.flags(snapshot([record("r1", tags=["爆款"]), record("r2", tags=["爆贴"])],
                                   settings), settings)
        self.assertEqual(item["flag_ids"]["hot"], ["r1"])

    def test_dead_links_fall_back_to_the_status_when_the_tag_is_off(self):
        settings = Settings()
        settings.tags.link_dead = ""
        item = self.flags(snapshot([record("r1", refresh_status=runner.STATUS_GONE),
                                    record("r2", refresh_status=runner.STATUS_SUSPECT),
                                    record("r3", refresh_status="正常")], settings), settings)
        self.assertEqual(item["flag_ids"]["link_dead"], ["r1"])
        self.assertTrue(item["flags_dead_by_status"])
        self.assertEqual(item["suspect_rows"], 1, "第一次没取到的单独数，下次检查再定")


if __name__ == "__main__":
    unittest.main()


class TestQueuedMarker(unittest.TestCase):
    """待办行要带上「排队刷新」此刻勾没勾——这是面板上唯一能分开
    「同样的错」和「还没刷回来」的信号。"""

    def test_a_queued_row_carries_the_flag(self):
        snap = snapshot([record(refresh_status="刷新失败", queued=True)])
        self.assertTrue(snap.todos[0].queued)

    def test_an_unqueued_row_does_not(self):
        snap = snapshot([record(refresh_status="刷新失败")])
        self.assertFalse(snap.todos[0].queued)


class TestKeepInSnapshot(unittest.TestCase):
    """「老帖继续查」名单（需求方 2026-12-07 提的）在面板快照里：名单上的老帖不算已归档，
    到期和花费照最后一档算。全是编的数据。"""

    NOTE = "a" * 24
    LINK = "https://www.xiaohongshu.com/explore/" + "a" * 24
    KEY = "xhs:" + "a" * 24
    DAY = 24

    def book(self, *keys):
        import json
        from xhsearch import keep
        return keep.parse(json.dumps({k: {"at": 1000 + i, "aka": []} for i, k in enumerate(keys)}))

    def old(self, record_id="recA", *, days=40, checked=73, **kw):
        return record(record_id, link=kw.pop("link", self.LINK),
                      published_hours_ago=None if days is None else days * self.DAY,
                      checked_hours_ago=checked, **kw)

    def test_a_kept_old_row_is_not_archived(self):
        settings = Settings()
        rec = self.old(negative_status=settings.negative_status.found)
        plain = snapshot([rec])
        kept = snapshot([rec], kept=self.book(self.KEY))
        self.assertEqual((plain.archived_rows, plain.kept_rows), (1, 0))
        self.assertEqual((kept.archived_rows, kept.kept_rows), (0, 1))
        todo = kept.todos[0]
        self.assertTrue(todo.kept)
        self.assertFalse(todo.archived)
        self.assertFalse(plain.todos[0].kept)
        self.assertTrue(plain.todos[0].archived)
        overview = summary.Overview(projects=[kept], generated_at=NOW)
        self.assertEqual([t.record_id for t in overview.todos()], ["recA"])
        self.assertEqual(overview.archived_todos(), [])
        self.assertEqual(kept.due_rows, 1)
        self.assertGreater(kept.due_yuan, 0)
        self.assertEqual((plain.due_rows, plain.due_yuan), (0, 0))
        stats = summary.work_stats(overview, {}, settings)
        self.assertEqual(stats[0]["old"], 0)
        plain_stats = summary.work_stats(
            summary.Overview(projects=[plain], generated_at=NOW), {}, settings)
        self.assertEqual(plain_stats[0]["old"], 1)

    def test_a_kept_row_not_yet_old_has_no_kept_chip(self):
        """名单上、还没满 30 天的帖子：照常查，不标「老帖·继续查」。"""
        young = snapshot([self.old(days=10, checked=1, negative_status=Settings().negative_status.found)],
                         kept=self.book(self.KEY))
        self.assertFalse(young.todos[0].kept)
        self.assertFalse(young.todos[0].archived)
        self.assertEqual(young.kept_rows, 0)

    def test_the_todo_carries_the_list_key_for_the_drawer(self):
        """详情抽屉里「停止继续查」要名单上那一条的键（TodoRow.kept_key）：在名单上就填，
        过没过线都填；不在名单上是空串。填的是名单上记的那个键，不是这一行自己的帖子键。"""
        from xhsearch import rows
        settings = Settings()
        found = settings.negative_status.found
        on = snapshot([self.old(negative_status=found)], kept=self.book(self.KEY))
        self.assertEqual(on.todos[0].kept_key, self.KEY)
        young = snapshot([self.old(days=10, checked=1, negative_status=found)],
                         kept=self.book(self.KEY))
        self.assertEqual(young.todos[0].kept_key, self.KEY)
        self.assertFalse(young.todos[0].kept)
        for plain in (snapshot([self.old(negative_status=found)]),
                      snapshot([self.old(negative_status=found)],
                               kept=self.book("xhs:" + "b" * 24))):
            self.assertEqual(plain.todos[0].kept_key, "")
            self.assertTrue(plain.todos[0].archived)
        # 名单上记的是短链摘要（加的时候还没展开），这一行的「作品ID」已经记了：给名单上那个键。
        short = "http://xhslink.com/a/KeEpMe"
        digest = next(k for k in rows.post_aliases(rows.Row(record_id="", link_cell=short))
                      if ":url:" in k)
        resolved = snapshot([self.old(link=short, negative_status=found, extra={
                                settings.fields.resolved_id: rows.format_resolved_id("c" * 24, short)})],
                            kept=self.book(digest))
        todo = resolved.todos[0]
        self.assertEqual(todo.post_key, "xhs:" + "c" * 24)
        self.assertEqual(todo.kept_key, digest)
        self.assertTrue(todo.kept)

    def test_a_row_without_a_post_cannot_be_kept(self):
        """链接那一格空着、或者认不出平台的行：TodoRow.keepable 是 False（详情抽屉里不给「继续查
        这一篇」）；find_record 找得到这一行、认不出是哪一篇（keys 空），面板据此回自己那句 404。
        快照里没有的行还是 None。"""
        found = Settings().negative_status.found
        snap = snapshot([self.old("recA", negative_status=found),
                         self.old("recE", link="", negative_status=found),
                         self.old("recX", link="https://example.com/p/1", negative_status=found)])
        overview = summary.Overview(projects=[snap], generated_at=NOW)
        todos = {t.record_id: t for t in snap.todos}
        self.assertEqual([todos[r].keepable for r in ("recA", "recE", "recX")],
                         [True, False, False])
        self.assertEqual(summary.find_record(overview, snap.table_id, "recA").keys, {self.KEY})
        for record_id in ("recE", "recX"):
            none = summary.find_record(overview, snap.table_id, record_id)
            self.assertEqual((none.keys, none.matches), (set(), []), record_id)
        self.assertIsNone(summary.find_record(overview, snap.table_id, "recNope"))

    def test_a_kept_row_goes_stale_after_two_intervals(self):
        stuck = snapshot([self.old(checked=145)], kept=self.book(self.KEY))
        self.assertEqual(stuck.stale_rows, 1)
        fine = snapshot([self.old(checked=100)], kept=self.book(self.KEY))
        self.assertEqual(fine.stale_rows, 0)

    def test_kept_row_states(self):
        f = Settings().fields
        short = "http://xhslink.com/a/KeEpMe"
        records = [
            self.old("on"),
            self.old("wait", days=25, checked=1),
            self.old("gone", link="https://www.xiaohongshu.com/explore/" + "b" * 24,
                     refresh_status=runner.STATUS_GONE, extra={f.consecutive_failures: 2}),
            self.old("blind", days=None, link=short),
        ]
        blind_key = next(k for k in rows_of(short) if ":url:" in k)
        snap = snapshot(records, kept=self.book(self.KEY, "xhs:" + "b" * 24, blind_key))
        states = {r.record_id: r for r in snap.kept}
        self.assertEqual({k: v.state for k, v in states.items()},
                         {"on": summary.KEEP_ON, "wait": summary.KEEP_WAITING,
                          "gone": summary.KEEP_GONE, "blind": summary.KEEP_BLIND})
        on = states["on"]
        self.assertEqual(on.interval_hours, 72)
        self.assertEqual(on.next_due_ms, on.last_checked_ms + 72 * 3_600_000)
        self.assertEqual(on.key, self.KEY)
        self.assertEqual(on.since_ms, 1000)
        self.assertGreater(on.extra_yuan_30d, 0)
        self.assertEqual(states["blind"].extra_yuan_30d, 0)
        self.assertIsNone(states["blind"].next_due_ms)
        self.assertGreater(states["wait"].extra_yuan_30d, 0, "满线以后那几天多花的")
        self.assertLess(states["wait"].extra_yuan_30d, on.extra_yuan_30d)
        self.assertEqual(snap.kept_rows, 2, "只数过了线的：on 和 gone")

    def test_keep_list_merges_projects_and_reports_off_missing_over_cap(self):
        import json
        from xhsearch import keep
        a = snapshot([self.old("recA")], kept=self.book(self.KEY))
        b = summary.build_snapshot(
            label="项目乙", app_token="bascnB", table_id="tblB",
            records=[self.old("recB", checked=1)], settings=Settings(), now=NOW,
            api_keys={"tikhub": "k"}, kept=self.book(self.KEY))
        off_key, gone_key = "xhs:" + "c" * 24, "xhs:" + "d" * 24
        a.unmonitored_keys = {off_key}
        value = {f"xhs:{i:024d}": {"at": 5000 + i, "aka": []} for i in range(18)}
        value.update({self.KEY: {"at": 1, "aka": []}, off_key: {"at": 2, "aka": []},
                      gone_key: {"at": 3, "aka": []}})
        book = keep.parse(json.dumps(value))
        posts = summary.keep_list([a, b], book)
        first = posts[0]
        self.assertEqual(first.key, self.KEY)
        self.assertEqual(first.state, summary.KEEP_ON)
        self.assertEqual(sorted(r.project for r in first.rows), ["项目A", "项目乙"])
        self.assertAlmostEqual(first.extra_yuan_30d, sum(r.extra_yuan_30d for r in first.rows),
                               msg="两张表各查各的")
        by_key = {p.key: p for p in posts}
        self.assertEqual(by_key[off_key].state, summary.KEEP_OFF)
        self.assertEqual(by_key[off_key].off_projects, ["项目A"])
        self.assertEqual(by_key[gone_key].state, summary.KEEP_MISSING)
        self.assertEqual(sum(p.state == summary.KEEP_OVER_CAP for p in posts), 1)
        self.assertEqual(posts[-1].state, summary.KEEP_OVER_CAP)
        self.assertEqual(summary.keep_list([a], None), [])

    def test_a_post_in_two_tables_costs_once_per_table(self):
        """同一篇登记在两张表：两边到期时刻对不上，各查各的，多花的钱按表相加；
        同一张表里的几行跟着一起刷（同篇顺带），只算最贵的那一行。"""
        book = self.book(self.KEY)
        a = snapshot([self.old("recA"), self.old("recA2", checked=10)], kept=book)
        b = summary.build_snapshot(
            label="项目乙", app_token="bascnB", table_id="tblB",
            records=[self.old("recB", checked=11)], settings=Settings(), now=NOW,
            api_keys={"tikhub": "k"}, kept=book)
        [one] = summary.keep_list([a], book)
        self.assertEqual(len(one.rows), 2)
        self.assertGreater(one.extra_yuan_30d, 0)
        self.assertAlmostEqual(one.extra_yuan_30d, max(r.extra_yuan_30d for r in one.rows))
        [both] = summary.keep_list([a, b], book)
        self.assertEqual(len(both.rows), 3)
        self.assertAlmostEqual(both.extra_yuan_30d,
                               one.extra_yuan_30d + b.kept[0].extra_yuan_30d)
        self.assertGreater(both.extra_yuan_30d, max(r.extra_yuan_30d for r in both.rows))

    def test_find_posts(self):
        a = snapshot([self.old("recA")])
        b = summary.build_snapshot(
            label="项目乙", app_token="bascnB", table_id="tblB",
            records=[self.old("recB"), record("recS", link="http://xhslink.com/a/ShArE1",
                                              published_hours_ago=None)],
            settings=Settings(), now=NOW, api_keys={"tikhub": "k"})
        b.unmonitored_keys = {"xhs:" + "e" * 24}
        overview = summary.Overview(projects=[a, b], generated_at=NOW)
        for text in (self.LINK, self.NOTE, "看看这篇 " + self.LINK + " 复制打开"):
            found = summary.find_posts(overview, text)
            self.assertEqual(sorted(m.record_id for m in found.matches), ["recA", "recB"], text)
        key, aka = found.key_and_aka()
        self.assertEqual(key, self.KEY)
        share = summary.find_posts(overview, "分享一篇 http://xhslink.com/a/ShArE1 打开看看")
        self.assertEqual([m.record_id for m in share.matches], ["recS"])
        other = summary.find_posts(overview, "http://xhslink.com/a/OtHeR2")
        self.assertEqual(other.matches, [])
        self.assertIsNone(summary.find_posts(overview, "随便一段字"))
        self.assertIsNone(summary.find_posts(overview, ""))
        unticked = summary.find_posts(overview, "https://www.xiaohongshu.com/explore/" + "e" * 24)
        self.assertEqual((unticked.matches, unticked.unmonitored), ([], ["项目乙"]))
        self.assertEqual(summary.find_record(overview, "tblB", "recB").matches[0].project, "项目A")
        self.assertIsNone(summary.find_record(overview, "tblB", "recNope"))

    def test_snapshot_report_counts_posts_past_the_line_only(self):
        f = Settings().fields
        records = [self.old("on"), self.old("on2", checked=5),
                   self.old("wait", days=25, link="https://www.xiaohongshu.com/explore/" + "b" * 24),
                   self.old("gone", link="https://www.xiaohongshu.com/explore/" + "c" * 24,
                            refresh_status=runner.STATUS_GONE,
                            extra={f.consecutive_failures: 2})]
        snap = snapshot(records, kept=self.book(self.KEY, "xhs:" + "b" * 24, "xhs:" + "c" * 24))
        overview = summary.Overview(projects=[snap], generated_at=NOW)
        report = summary.snapshot_report(overview, {}, Settings(), ms(NOW) - 86_400_000,
                                         ms(NOW), ms(NOW))[0]
        self.assertEqual(report["kept_posts"], 2, "on 两行是同一篇；wait 不算")
        self.assertEqual((report["archive_days"], report["kept_interval_hours"]), (30, 72))

    SHORT = "http://xhslink.com/a/LeArN1"

    def short_row(self, record_id, note):
        """表里那一格是短链、巡检已经把它展开成 `note`、记进了「作品ID」的一行。"""
        from xhsearch import rows
        f = Settings().fields
        return self.old(record_id, link=self.SHORT, extra={
            f.resolved_id: rows.format_resolved_id(note, self.SHORT)})

    def url_book(self, aka=()):
        import json
        from xhsearch import keep
        url_key = next(k for k in rows_of(self.SHORT) if ":url:" in k)
        return url_key, keep.parse(json.dumps({url_key: {"at": 1, "aka": list(aka)}}))

    def test_a_short_link_entry_learns_the_resolved_id(self):
        """名单上只记着短链摘要，那一行后来展开成了作品 ID：这个 ID 要并进名单。"""
        url_key, book = self.url_book()
        snap = snapshot([self.short_row("recS", "f" * 24)], kept=book)
        [row] = snap.kept
        self.assertEqual((row.key, row.learned_key), (url_key, "xhs:" + "f" * 24))
        [post] = summary.keep_list([snap], book)
        self.assertEqual(post.learned_key, "xhs:" + "f" * 24)

    def test_nothing_to_learn(self):
        url_key, book = self.url_book()
        unresolved = snapshot([self.old("recU", link=self.SHORT)], kept=book)
        self.assertEqual(unresolved.kept[0].learned_key, "", "还没展开")
        by_id = snapshot([self.old("recA")], kept=self.book(self.KEY))
        self.assertEqual(by_id.kept[0].learned_key, "", "名单本来就按作品 ID 记")
        _, merged = self.url_book(aka=["xhs:" + "f" * 24])
        done = snapshot([self.short_row("recS", "f" * 24)], kept=merged)
        self.assertEqual(done.kept[0].learned_key, "", "已经并过")
        _, full = self.url_book(aka=[f"xhs:url:{i:064d}" for i in range(4)])
        self.assertEqual(snapshot([self.short_row("recS", "f" * 24)], kept=full)
                         .kept[0].learned_key, "", "aka 满了")

    def test_a_foreign_id_is_never_learned(self):
        """名单上已经记着一个作品 ID，这一行展开出来的是另一个；或者几行展开出来的不一样：都不并。"""
        _, has_id = self.url_book(aka=["xhs:" + "b" * 24])
        snap = snapshot([self.short_row("recS", "f" * 24)], kept=has_id)
        self.assertEqual(snap.kept[0].learned_key, "")
        self.assertEqual(summary.keep_list([snap], has_id)[0].learned_key, "")
        _, book = self.url_book()
        split = snapshot([self.short_row("recS", "f" * 24), self.short_row("recT", "e" * 24)],
                         kept=book)
        self.assertEqual(sorted(r.learned_key for r in split.kept),
                         ["xhs:" + "e" * 24, "xhs:" + "f" * 24])
        self.assertEqual(summary.keep_list([split], book)[0].learned_key, "", "说法不一")

    def test_an_id_another_entry_holds_is_not_learned(self):
        """同一篇点了两次：一条只记短链摘要（先点的），一条按作品 ID。不把 ID 并进先点的那条，
        不然按 ID 那条的行都会被先点的那条认走，面板上显示「找不到了」。"""
        import json
        from xhsearch import keep
        url_key = next(k for k in rows_of(self.SHORT) if ":url:" in k)
        book = keep.parse(json.dumps({url_key: {"at": 1, "aka": []},
                                      "xhs:" + "f" * 24: {"at": 2, "aka": []}}))
        snap = snapshot([self.short_row("recS", "f" * 24)], kept=book)
        self.assertEqual(snap.kept[0].learned_key, "")


class TestDirections(unittest.TestCase):
    """「方向」那一格（2026-12 策略面板改版第 2 步 2a：面板只读、不写）。值全是编的：流量-话题甲、
    产品-话题乙、贴型A、款式B。线上四种填法都要接住：带前缀的单选 / 文本、多选几个值、只填贴型、空着或没这一列。"""

    def test_names_are_the_schema_ones(self):
        from xhsearch import schema
        self.assertEqual(summary.DIRECTION_COLUMN, schema.DIRECTION_COLUMN)
        self.assertIn(schema.DIRECTION_COLUMN, schema.BUSINESS_NAMES)
        self.assertEqual(summary.DIRECTION_NAMES,
                         (schema.DIRECTION_COLUMN, *schema.COLUMN_ALIASES[schema.DIRECTION_COLUMN]))

    def test_the_four_shapes_of_a_cell(self):
        read = summary.read_directions
        # 多选：list[str]（带 name 的对象也认），一个选项一个值；款式标也照列，不归并
        self.assertEqual(read(["流量-话题甲", "款式B"]), ("流量-话题甲", "款式B"))
        self.assertEqual(read([{"name": "贴型A"}, {"name": "款式B"}]), ("贴型A", "款式B"))
        # 单选 / 文本：str，整格一个值，前缀不拆（几种分隔符都原样）
        for value in ("流量-话题甲", "流量－话题甲", "流量—话题甲", "流量_话题甲", "产品贴"):
            self.assertEqual(read(value), (value,))
        # 富文本：分段 list[dict]，拼成一个值
        self.assertEqual(read([{"type": "text", "text": "产品-"}, {"type": "text", "text": "话题乙"}]),
                         ("产品-话题乙",))
        # 空着：飞书不返回这一格
        self.assertEqual(read(None), ())

    def test_blanks_dropped_and_repeats_kept_once(self):
        read = summary.read_directions
        self.assertEqual(read([" 款式B ", "", "款式B", "贴型A", "   "]), ("款式B", "贴型A"))
        self.assertEqual(read("  流量-话题甲 \n"), ("流量-话题甲",))
        for blank in ("", "   ", [], [{"type": "text", "text": "  "}], 3, {"x": 1}):
            self.assertEqual(read(blank), (), blank)

    def test_first_name_the_table_has(self):
        pick = summary.pick_direction_column
        self.assertEqual(pick({"帖子方向", "笔记方向"}), "笔记方向")
        self.assertEqual(pick({"内容方向", "方向"}), "方向")
        self.assertEqual(pick({"反馈链接"}), "")
        self.assertEqual(pick(None), "")

    def test_has_the_column(self):
        snap = summary.ProjectSnapshot(label="DEMO", app_token="bascnAAA", table_id="tblBBB")
        self.assertTrue(summary.has_direction_column(snap), "不知道有哪些列 = 按有算")
        snap.columns = frozenset({"反馈链接", "帖子方向"})
        self.assertTrue(summary.has_direction_column(snap))
        snap.columns = frozenset({"反馈链接"})
        self.assertFalse(summary.has_direction_column(snap))

    def test_report_rows_carry_the_values(self):
        snap = snapshot([
            record("r1", extra={"方向": ["贴型A", "款式B", "贴型A"]}),
            record("r2", extra={"笔记方向": " 流量-话题甲 "}),
            record("r3", extra={"内容方向": [{"type": "text", "text": "产品-话题乙"}]}),
            record("r4"),
        ])
        self.assertEqual([r.directions for r in snap.report_rows],
                         [("贴型A", "款式B"), ("流量-话题甲",), ("产品-话题乙",), ()])


def rows_of(link):
    from xhsearch import rows
    return rows.post_aliases(rows.Row(record_id="", link_cell=link))
