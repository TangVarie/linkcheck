"""period_view 的两块，全部离线、纯渲染。

监控面板「搜索指数（每周一贴）」（monitor_section）钉的是：每个状态逐字说什么、按钮只在「没建」
「被删了」时出现、表里来的字一律转义、链接只放行 http(s)、不链到策略面板、出错只这一块说一句、
侧栏带要改的处数。

策略面板「这一期做出来没有」（section / chart_svg / head_bit）钉的是：金样例整块的顺序和字、没接
登记表说「没开」、各个状态一句、表里和网址里来的字（项目名、段名、原值）在正文、aria-label、<title>、
明细里一律转义、图的断线（一段一个 M）和点、纵轴好看的最大值、横轴日期不挤、「再比一段」只是本页
GET 链接（&amp;）、出错只这一块说一句类名、页头「搜索指数填到 …」每个状态。数全是编的（金样例见
tests/test_period_check.py）。

图上的记号（第 4 步 4c）钉的是：投流记录一天一条竖虚线（同一天几条也一条，位置就是那天，<title> 写几次）、块③每组
起量的第一天在图顶一个小三角（<title> 写组名和几篇）、图外的不画、画了记号才有图例、块③没算出来只画竖线、
<title> 里的字转义、两个新类只用 token。块③那一份借 tests/test_after_burst.py 的金样例。
"""

import ast
import pathlib
import re
import unicodedata
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

from xhsearch import after_burst as ab, directions as d
from xhsearch import manual_numbers, panel, panel_view, period_check, period_view as pv, summary
from xhsearch.config import Settings

from tests import test_after_burst as at
from tests import test_period_check as pcs

BEIJING = period_check.BEIJING
LABELS = ["DEMO_phase1", "DEMO_phase2", "ZETA"]
BASE = "https://demo.example.cn"
LOC = {"app_token": "bascnDEMO1", "table_id": "tblIDX1",
       "url": f"{BASE}/base/bascnDEMO1?table=tblIDX1", "shared": True, "at": 1}


def bj(y, m, d, h=15, minute=0):
    return int(datetime(y, m, d, h, minute, tzinfo=BEIJING).timestamp() * 1000)


# 2026-12-09 周三下午：该贴到 12-06（周日）。
NOW = bj(2026, 12, 9)


def r(day, raw, code="DEMO", metric="品牌词合计", source="", rid=""):
    return {"record_id": rid or f"rec{day}{code}{metric}", "日期": day, "原值": raw,
            "项目代号": code, "指标": metric, "来源": source}


def week(code="DEMO", metric="品牌词合计", start=1, end=6):
    return [r(f"2026-12-{d:02d}", str(100 + d), code, metric) for d in range(start, end + 1)]


def snap(state="ready", rows=(), **kw):
    rows = tuple(rows)
    values = dict(state=state, location=dict(LOC), rows=rows, read_at=NOW / 1000 - 30,
                  row_count=len(rows))
    values.update(kw)
    return manual_numbers.Snapshot(**values)


def section(snapshot, labels=LABELS, now=NOW, base=BASE, sheet=None):
    return pv.monitor_section(snapshot, sheet, labels, feishu_base=base, now_ms=now)


def e(text):
    return panel_view._e(text)


BUTTON = "data-manual-create"


class TestStates(unittest.TestCase):
    def test_every_state_starts_with_the_head_and_the_how_to(self):
        for snapshot in (None, snap("missing"), snap("broken"), snap("deleted"), snap("loading"),
                         snap("error", error="FeishuError", read_at=None), snap(), snap(rows=week())):
            with self.subTest(state=getattr(snapshot, "state", None)):
                html, _ = section(snapshot)
                self.assertTrue(html.startswith("<h2 id=s-index>搜索指数（每周一贴）</h2>"))
                self.assertIn(e(pv.SUB), html)

    def test_no_registry(self):
        html, count = section(None)
        self.assertIn(e("没开：面板还没接上飞书里的登记表（表建在哪要记在那里），截图发 owner。"), html)
        self.assertNotIn("找技术", html)
        self.assertNotIn("FEISHU_REGISTRY", html)
        self.assertNotIn(BUTTON, html)
        self.assertEqual(count, "")

    def test_not_created_offers_the_button(self):
        html, count = section(snap("missing", location=None))
        self.assertIn(e("表还没建：监控投流每周贴的数没地方放。点下面的按钮建一张。"), html)
        # 点了会怎样（会开权限、群里会收到通知）写在按钮旁边，不用点开确认框才知道（12-12 界面小改排期第 5 行）。
        self.assertIn(f"<p class=why><button type=button class=sm {BUTTON}>建「搜索指数」表</button>"
                      "<span>点了会在飞书里建一个多维表格「linkcheck · 人工填的数」，按「新建的表给谁开权限」"
                      "开给同样的人和群，群里会收到一条飞书通知。</span></p>", html)
        self.assertIn("id=manualOut", html)
        self.assertEqual(count, "")

    def test_deleted_offers_to_build_again(self):
        html, _ = section(snap("deleted"))
        self.assertIn(e("表找不到了（在飞书里被删了？），点下面的按钮再建一张。"), html)
        # 原来那个 base 开过权限：按钮带 again，确认框和按钮旁那句都说权限照旧、不发通知（panel_view._SCRIPT）。
        self.assertIn(f"<button type=button class=sm {BUTTON}=again>重新建一张</button>"
                      f"<span>{e(pv.WHY_AGAIN)}</span>", html)
        self.assertIn("权限照旧，不再发通知", pv.WHY_AGAIN)
        html, _ = section(snap("deleted", location=dict(LOC, shared=False)))
        self.assertIn(f"{BUTTON}=again-share>重新建一张</button><span>{e(pv.WHY_AGAIN_SHARE)}</span>", html,
                      "没开过权限的，这一次会开、会发通知")
        self.assertIn("群里会收到一条飞书通知", pv.WHY_AGAIN_SHARE)
        self.assertNotIn("base", html.replace("/base/", ""))

    def test_a_table_without_access_yet_says_so_and_offers_to_share(self):
        html, count = section(snap(rows=week(), location=dict(LOC, shared=False)))
        self.assertIn("<div class='problem'>", html)
        self.assertIn(e("表建好了，但权限还没开：别人在飞书里还打不开这张表。"), html)
        self.assertIn(f"<button type=button class=sm {BUTTON}=share>开权限</button>"
                      "<span>点了会按「新建的表给谁开权限」开给同样的人和群，群里会收到一条飞书通知。</span>", html)
        self.assertEqual(count, "")
        self.assertNotIn(f"{BUTTON}=share", section(snap(rows=week()))[0])

    def test_a_reload_that_started_a_read_says_so(self):
        """贴完刷新这一页：这一次打开才开始重读，下面还是上一份，说一句过几秒再刷新。"""
        html, _ = section(snap(rows=week(), refreshing=True))
        self.assertRegex(html, r"正在重读（下面是 .+ 读的那份），几秒后再刷新这一页。")
        self.assertNotIn("正在重读（", section(snap(rows=week()))[0])
        self.assertNotIn("正在重读（", section(snap(rows=week(), refreshing=True, error="FeishuError"))[0])
        self.assertIn(e("看到「正在重读」就过几秒再刷新一次"), html, "这一块开头的说明也说了")

    def test_broken_location_says_so_and_offers_no_button(self):
        html, _ = section(snap("broken", location=None))
        self.assertIn(e(manual_numbers.BROKEN), html)
        self.assertNotIn(BUTTON, html)

    def test_loading_and_first_read_failing(self):
        html, _ = section(snap("loading", location=None, read_at=None))
        self.assertIn("正在读表，几秒后刷新。", html)
        html, _ = section(snap("error", location=None, read_at=None, error="FeishuError"))
        self.assertIn("这一趟没读到表；1 分钟后再读。", html)
        self.assertNotIn("FeishuError", html, "不露错误名（共通第 4 条）")

    def test_the_button_only_shows_when_there_is_no_table_or_no_access(self):
        with_button = {s for s in ("missing", "broken", "deleted", "loading", "error", "ready")
                       if BUTTON in section(snap(s, rows=week() if s == "ready" else ()))[0]}
        self.assertEqual(with_button, {"missing", "deleted"})

    def test_empty_table(self):
        html, count = section(snap())
        self.assertIn(e("表建好了，还没贴数。从执行期开始前至少 7 天（有上一期要对照的，从上一期开始那天）贴到昨天："
                        "聚光一次最多拉 90 天，超过就分几段拉，贴进同一张表；"
                        "品牌词那一组之外再贴 3～5 个不带品牌的品类词。"), html)
        self.assertNotRegex(pv.EMPTY, r"\d{1,2}-\d{2}", "表重建以后也是这一句，不写死日期")
        self.assertIn(f"执行期开始前至少 {pv.period_check.PRE_DAYS} 天", pv.EMPTY,
                      "起点要盖住策略面板判词比的「开始前 N 天」，不然新项目这一期只有数、没有判词")
        self.assertIn("表在这里：<a href='https://demo.example.cn/base/bascnDEMO1?table=tblIDX1'", html)
        self.assertIn(e("项目代号写：") + "DEMO（DEMO_phase1、DEMO_phase2 共用）、ZETA", html)
        self.assertEqual(count, "")

    def test_only_blank_rows_still_reads_as_empty(self):
        blank = {"record_id": "recB", "日期": "", "原值": "", "项目代号": "", "指标": "", "来源": ""}
        html, _ = section(snap(rows=[blank, dict(blank, record_id="recC")]))
        self.assertIn(e(pv.EMPTY), html)

    def test_a_missing_column_is_named(self):
        html, _ = section(snap(missing=("原值",)))
        self.assertIn(e("表里找不到「原值」这一列（改名或删了？改回来就行）"), html)
        self.assertNotIn(e(pv.EMPTY), html)
        self.assertNotIn("mn-table", html)

    def test_a_missing_column_does_not_say_the_table_is_empty(self):
        """缺列时 manual_numbers.read 不读行，row_count 是 0：不能接着说「共 0 行」，像是贴的数没了。"""
        html, _ = section(snap(missing=("原值",)))
        self.assertRegex(html, r"表在这里：<a [^>]+>linkcheck · 人工填的数 › 搜索指数</a> · .+ 读的表</p>")
        self.assertNotIn("共 0 行", html)
        self.assertRegex(section(snap())[0], r"读的表 · 共 0 行</p>", "列都在、真没贴：照说")

    def test_a_failed_read_keeps_the_last_copy(self):
        html, _ = section(snap(rows=week(), error="FeishuError"))
        self.assertRegex(html, r"这一趟没读到表，下面是 .+ 读的那份；1 分钟后再读。")
        self.assertNotIn("FeishuError", html)
        self.assertIn("mn-table", html)

    def test_no_codes_on_the_panel(self):
        html, _ = section(snap(), labels=[])
        self.assertIn("项目代号写：面板上还没有项目", html)


class TestReady(unittest.TestCase):
    def test_link_codes_series_and_problems(self):
        rows = (week() + week("ZETA", "品类：示例词")
                + [r("2026-12-0x", "100", rid="recBADDATE"), r("2026-12-02", "很多", rid="recBADRAW")])
        html, count = section(snap(rows=rows))
        self.assertRegex(html, r"表在这里：<a [^>]+>linkcheck · 人工填的数 › 搜索指数</a> · .+ 读的表 · 共 14 行")
        self.assertIn("<table class=mn-table>", html)
        for head in ("项目代号", "指标", "填到", "缺的日子", "截图读数"):
            self.assertIn(f"<th>{head}</th>", html)
        self.assertIn("<td>DEMO</td><td>品牌词合计</td><td><span class=num>12-06</span></td>"
                      "<td>没有</td><td>没有</td>", html)
        self.assertIn("<td>ZETA</td><td>品类：示例词</td>", html)
        self.assertIn("有 <b>2</b> 处要改", html)
        self.assertIn(e("日期看不懂：写成 2026-12-07") + " · 1 行 · 2026-12-0x", html)
        self.assertIn(e("原值看不懂：只要数字、「-」或「<100」") + " · 1 行 · 12-02", html)
        self.assertIn("<a href='https://demo.example.cn/base/bascnDEMO1?table=tblIDX1&amp;record=recBADRAW' "
                      "target=_blank rel='noopener noreferrer'>去飞书这一行</a>", html)
        self.assertEqual(count, "2")
        self.assertNotIn("note bad", html, "填到 12-06，不晚")

    def test_reminders_are_listed_apart_and_not_counted(self):
        rows = week() + [r("2026-12-03", "103", rid="recDUP"), r("2026-12-04", "1", metric="总量")]
        html, count = section(snap(rows=rows))
        self.assertIn("<ul class='mn-list muted'>", html)
        self.assertIn(e("1 处同一天两行、数一样，可以删掉一行"), html)
        self.assertIn(e("指标写成了「总量」：只认「品牌词合计」和「品类：词」（这几行留着，不算错）"), html)
        self.assertNotIn("处要改", html)
        self.assertEqual(count, "")

    def test_a_conflict_names_the_day_and_the_values(self):
        rows = week() + [r("2026-12-03", "999", rid="recOTHER")]
        html, count = section(snap(rows=rows))
        self.assertIn(e("12-03 品牌词合计 有 2 行：103 / 999，对不上，没算；删掉错的那行") + " · 2 行", html)
        self.assertEqual(count, "2")
        self.assertIn("<td>12-03</td>", html, "这一天不算，进了缺的日子")

    def test_late_on_monday_afternoon(self):
        html, _ = section(snap(rows=week()), now=bj(2026, 12, 14, 13))
        self.assertIn("<div class='note bad'>", html)
        self.assertIn("今天周一，该贴到 12-13，现在填到 12-06", html)

    def test_the_late_line_is_red_not_the_yellow_of_other_notes(self):
        """docs 说「红框」：.note.bad 要有自己的红底红字，不然和读不到表、快满行那几条黄的一样。"""
        css = re.sub(r"/\*.*?\*/", "", panel_view._STYLE, flags=re.S)
        self.assertIn(".note.bad{background:var(--tint-danger);color:var(--danger-deep)}", css)
        self.assertLess(css.index(".note{background"), css.index(".note.bad{"), "写在 .note 后面才盖得住")

    def test_projects_with_no_numbers_yet_are_listed_grey_not_late(self):
        """只有 DEMO 贴了：ZETA 一天都没贴过，不算晚（其他项目先不贴），可也列一句，漏贴了看得到。"""
        line = e("表里还没有这几个项目的数：ZETA（只有要看搜索指数的项目才贴；一天都没贴过的不算晚）")
        html, count = section(snap(rows=week()))
        self.assertIn(f"<p class='mn-line muted'>{line}</p>", html)
        self.assertNotIn("note bad", html)
        self.assertEqual(count, "")
        html, _ = section(snap(rows=week() + week("ZETA")))
        self.assertNotIn(e("表里还没有这几个项目的数"), html, "都贴了就不说")
        html, _ = section(snap(rows=[r("2026-12-0x", "100")]))
        self.assertNotIn(e("表里还没有这几个项目的数"), html, "一条能用的都没有时不说这一句")

    def test_a_word_no_longer_pasted_does_not_keep_the_late_line(self):
        """品类词换了：旧词停在 11-22，品牌词合计和新词都贴到了 12-06，不说晚了。"""
        rows = (week() + week(metric="品类：示例词甲")
                + [r(f"2026-11-{d:02d}", "40", metric="品类：示例词乙") for d in range(16, 23)])
        html, _ = section(snap(rows=rows))
        self.assertNotIn("note bad", html)
        self.assertIn("<td>品类：示例词乙</td><td><span class=num>11-22</span></td>", html, "旧词照旧列着")

    def test_monday_morning_is_not_late_yet(self):
        html, _ = section(snap(rows=week()), now=bj(2026, 12, 14, 11))
        self.assertNotIn("note bad", html)

    def test_late_midweek_names_each_code_when_there_are_several(self):
        rows = week(end=5) + week("ZETA", "品类：示例词", end=4)
        html, _ = section(snap(rows=rows))
        self.assertIn("该贴到 12-06，现在填到 DEMO 12-05、ZETA 12-04", html)
        self.assertNotIn("今天周一", html)

    def test_rows_of_a_closed_project_are_not_problems(self):
        """整个项目结案、表停用了（面板上没有这个代号）：那些行是对的历史，不算要改。"""
        html, count = section(snap(rows=week()), labels=["ZETA_phase1"])
        self.assertEqual(count, "6")
        html, count = pv.monitor_section(snap(rows=week()), None, ["ZETA_phase1"], feishu_base=BASE,
                                         now_ms=NOW, closed=["DEMO_phase2"])
        self.assertEqual(count, "")
        self.assertIn(e("项目代号「DEMO」的表都停用了（结案）：这几行留着，不用、不算错") + " · 6 行", html)
        self.assertNotIn("<td>DEMO</td>", html)

    def test_row_warning_from_1600(self):
        sheet = period_check.sheet(week(), LABELS, date(2026, 12, 9))
        html, _ = section(snap(rows=week(), row_count=1599), sheet=sheet)
        self.assertNotIn("快到飞书单表上限", html)
        html, _ = section(snap(rows=week(), row_count=1600), sheet=sheet)
        self.assertIn(e("表里 1600 行，快到飞书单表上限（套餐默认 2,000 行）：截图发 owner。"), html)
        self.assertNotIn("管理员", html)


class TestCreatedReceipt(unittest.TestCase):
    def receipt(self, **kw):
        values = {"state": "created", "url": LOC["url"], "shared": ["群 示例运营群 可编辑"],
                  "share_failures": [], "shared_now": True, "at": NOW / 1000}
        values.update(kw)
        return values

    def test_says_who_got_access_until_numbers_arrive(self):
        html, _ = section(snap(created=self.receipt()))
        self.assertRegex(html, r"建好了：<a href='https://demo\.example\.cn/base/bascnDEMO1\?table=tblIDX1'[^>]*>"
                               r"linkcheck · 人工填的数 › 搜索指数</a>。群 示例运营群 可编辑。"
                               r"这个多维表格里还有一张飞书自动建的默认表，别往那张里贴。")
        html, _ = section(snap(rows=week(), created=self.receipt()))
        self.assertNotIn("建好了：", html)

    def test_nobody_configured(self):
        html, _ = section(snap(created=self.receipt(shared=[])))
        self.assertIn(e(pv.NOBODY), html)

    def test_a_rebuilt_table_keeps_the_access_of_the_base(self):
        """「重新建一张」：base 早开过权限，这次没开、没发通知——不能说「没开给别人」。"""
        html, _ = section(snap(created=self.receipt(state="recreated", shared=[], shared_now=False)))
        self.assertIn(e("权限照旧（还是原来那个多维表格，这次没再开、没发通知）"), html)
        self.assertNotIn(e(pv.NOBODY), html)
        self.assertIn("建好了：", html)

    def test_access_opened_later_for_a_table_that_was_already_there(self):
        html, _ = section(snap(rows=(), created=self.receipt(state="exists")))
        self.assertIn(e("权限这次开了：群 示例运营群 可编辑。"), html)
        self.assertNotIn("建好了：", html, "表早就有，不说建好了")

    def test_share_failures_stay_listed(self):
        html, _ = section(snap(rows=week(), created=self.receipt(
            shared=[], share_failures=["给群「示例运营群」开可编辑失败：x"])))
        self.assertIn(e("表建好了，但有 1 处权限没开成：给群「示例运营群」开可编辑失败：x。去飞书「分享」里手动加。"),
                      html)


class TestEscaping(unittest.TestCase):
    EVIL = '"><svg onload=alert(1)>'

    def test_everything_from_the_table_and_the_panel_is_escaped(self):
        labels = [f"DEMO{self.EVIL}_phase1", "<script>alert(1)</script>"]
        rows = [
            r("2026-12-01", "1", code="<script>alert(2)</script>"),
            r("2026-12-02", "2", code="DEMO", metric=f"品类：<img src=x onerror=alert(3)>"),
            r("2026-12-03", f"<b>{self.EVIL}</b>"),
            r(f"<i>{self.EVIL}</i>", "4"),
            r("2026-12-04", "5", metric=f"<u>{self.EVIL}</u>"),
        ]
        html, _ = section(snap(rows=rows), labels=labels)
        for bad in ("<script", "<img", "<b>&", "<i>", "<u>", "<svg onload", "<SVG"):
            self.assertNotIn(bad, html, bad)
        # 页面自己的图标是 <svg class="icon">；别的 <svg 都是从表里漏出来的。
        self.assertEqual(re.findall(r"<svg(?! class=\"icon\")", html), [])
        self.assertIn("&lt;script&gt;", html)

    def test_an_unsafe_stored_link_is_not_a_link(self):
        bad = dict(LOC, url="javascript:alert(1)")
        html, _ = section(snap(rows=week(), location=bad))
        self.assertNotIn("javascript:", html)
        self.assertIn(e(pv.LINK_TEXT), html)
        self.assertNotIn("<a href='javascript", html)

    def test_an_unsafe_feishu_base_gives_no_row_links(self):
        rows = week() + [r("2026-12-02", "很多", rid="recBADRAW")]
        html, _ = section(snap(rows=rows), base="javascript:alert(1)//")
        self.assertNotIn("去飞书这一行", html)
        self.assertNotIn("javascript:", html)

    def test_never_links_to_the_strategy_page(self):
        for snapshot in (None, snap("missing"), snap("deleted"), snap(rows=week()),
                         snap(rows=week() + [r("2026-12-02", "很多")])):
            self.assertNotIn("/strategy", section(snapshot)[0])


class TestFallback(unittest.TestCase):
    def test_a_crash_only_costs_this_block(self):
        with mock.patch.object(pv.period_check, "sheet", side_effect=KeyError("secret 3,420")):
            html, count = section(snap(rows=week()))
        self.assertIn("<div class='note' title='KeyError'>", html)
        self.assertIn(pv.FAILED, html)
        self.assertNotIn("（KeyError）", html, "类名不上正文，只在悬停提示里")
        self.assertNotIn("3,420", html)
        self.assertEqual(count, "")
        self.assertTrue(html.startswith(pv.HEAD))


class TestDesignRules(unittest.TestCase):
    """test_design 管整页的那几条硬规矩，这一块拼出来的 HTML 单独再查一遍（整页 fixture 不带这一块）。"""

    def rich(self):
        rows = (week(start=1, end=2) + week(start=5, end=6)
                + [r("2026-12-03", "-", source="截图"), r("2026-12-03", "-", rid="recDUP"),
                   r("2026-12-0x", "1"), r("2026-12-04", "1", metric="总量")]
                + week("ZETA", "品类：示例词"))
        return section(snap(rows=rows, created={"state": "created", "url": LOC["url"], "shared": [],
                                                "share_failures": ["x"], "at": NOW / 1000}),
                       now=bj(2026, 12, 14, 13))[0]

    def test_no_inline_style_and_no_emoji(self):
        html = self.rich() + section(snap("missing"))[0]
        self.assertNotIn("style=", html)
        bad = {ch for ch in html if ord(ch) > 0x2100 and unicodedata.category(ch) == "So"}
        self.assertEqual(bad, set())

    def test_a_space_between_a_number_and_a_chinese_unit(self):
        text = re.sub(r"<[^>]+>", "", self.rich())
        self.assertEqual(re.findall(r"\d(天|行|个|条|次|张|轮)", text), [])

    def test_the_heading_uses_the_system_font(self):
        css = re.sub(r"/\*.*?\*/", "", panel_view._STYLE, flags=re.S)
        self.assertIn(".content>h2#s-index{font-family:var(--f-sans)}", css)

    def test_long_unbroken_text_from_the_table_wraps(self):
        """指标、项目代号原样显示：一长串不带断点的字（把链接贴进了指标那一格）在手机上不能把整页撑宽。
        灰字提醒（.mn-list）在折叠外面、不被裁，代号那一行是 .mn-line。"""
        rows = week() + [r("2026-12-04", "1", metric="brandwords_total_https://demo.example.cn/base/"
                                                     "bascnAAAAAAAAAAAAAAAAAAAAAAAA")]
        html, _ = section(snap(rows=rows))
        self.assertIn("<ul class='mn-list muted'>", html)
        css = re.sub(r"/\*.*?\*/", "", panel_view._STYLE, flags=re.S)
        for selector in (".mn-line", ".mn-list"):
            with self.subTest(selector=selector):
                rule = re.search(re.escape(selector) + r"\{([^}]*)\}", css).group(1)
                self.assertIn("overflow-wrap:anywhere", rule)


class TestOnThePage(unittest.TestCase):
    def page(self, **kw):
        cfg = panel.PanelConfig.from_env({"PANEL_PASSWORD": "a-long-enough-password",
                                          "FEISHU_DOMAIN": BASE})
        ov = summary.Overview(projects=[summary.ProjectSnapshot(
            label="DEMO_phase1", app_token="bascnA", table_id="tbl1",
            table_url=f"{BASE}/base/bascnA?table=tbl1")])
        return panel_view.overview_page(overview=ov, error="", fetched_at=NOW / 1000, config=cfg, **kw)

    def nav(self, html):
        return re.search(r"<nav>.*?</nav>", html, re.S).group(0)

    def test_sidebar_item_with_the_count(self):
        block, count = section(snap(rows=week() + [r("2026-12-02", "很多")]))
        html = self.page(manual_html=block, manual_count=count)
        nav = self.nav(html)
        self.assertRegex(nav, r"<a href='#s-index' data-sec='s-index'>.*?<span>搜索指数·周一</span>"
                              r"<span class=cnt>1</span></a>")
        # 侧栏按多久用一次分组（2026-12-13）：每周一贴的搜索指数单独一组「每周」，不藏在配置里。
        self.assertRegex(nav, r"<div class=grp>每周</div><a href='#s-index'")
        self.assertLess(nav.index("s-runs"), nav.index("s-index"))
        self.assertLess(nav.index("s-index"), nav.index("s-manage"))
        self.assertLess(nav.index("s-manage"), nav.index("s-trial"))
        self.assertLess(html.index("<h2 id=s-index>"), html.index("id=s-trial"))
        self.assertNotIn("href='/strategy'", html)

    def test_no_count_when_nothing_to_fix_and_no_item_without_the_block(self):
        block, count = section(snap(rows=week()))
        nav = self.nav(self.page(manual_html=block, manual_count=count))
        self.assertRegex(nav, r"<span>搜索指数·周一</span></a>")
        self.assertNotIn("s-index", self.nav(self.page()))
        self.assertNotIn("<div class=grp>每周</div>", self.nav(self.page()), "没有这一块就没有「每周」这一组")


class TestImports(unittest.TestCase):
    def test_new_modules_stay_off_the_search_visibility_modules(self):
        root = pathlib.Path(__file__).resolve().parent.parent / "xhsearch"
        for name in ("period_view.py", "manual_numbers.py"):
            tree = ast.parse((root / name).read_text(encoding="utf-8"))
            imported = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    imported |= {alias.name for alias in node.names} | {node.module or ""}
                elif isinstance(node, ast.Import):
                    imported |= {alias.name for alias in node.names}
            with self.subTest(module=name):
                self.assertFalse(imported & {"search_daily", "trial", "visibility", "strategy_view"},
                                 imported)



# ---------------------------------------------------------------- 策略面板「这一期做出来没有」

PERIODS = {"tblP2": ("2026-11-10", "2026-12-09")}


def gappy(start, values, **kw):
    """从 start 起一天一个原值；None 那天不贴。"""
    return [pcs.row((start + timedelta(days=i)).isoformat(), v, **kw)
            for i, v in enumerate(values) if v is not None]


def path_runs(svg):
    """pc-line 那条线里有几段（几个 M）。"""
    found = re.findall(r"<path class=pc-line d='([^']*)'", svg)
    return found[0].count("M") if found else 0


def svg_of(html):
    return re.search(r"<svg class=pc-svg.*?</svg>", html, re.S).group(0)


def date_labels(svg):
    return [(float(x), text) for x, text in
            re.findall(r"<text class=pc-t x='([\d.]+)' y='170' text-anchor=middle>([^<]*)</text>", svg)]


class TestBlock(unittest.TestCase):
    def test_the_golden_block_in_order(self):
        html = pv.section(pcs.golden())
        self.assertTrue(html.startswith("<h2 id=s-period>这一期做出来没有</h2><p class=sub>"))
        self.assertIn(e("搜索指数由监控投流每周一贴上周 7 天（聚光的数是前一天的，中午 12 点后才出）；"
                        "贴完 1 分钟内这里跟上 · "), html)
        self.assertIn(e(" 读的表。只比搜索这一头，不说是哪篇帖或哪次投流带的。"), html)
        self.assertIn("<p class=pc-h><b>DEMO_phase2</b> · 执行期 11-10～12-09 · 已结束</p>", html)
        self.assertIn(f"<p class=pc-say>{e(pcs.GOLDEN)}</p>", html)
        for text in ("第二期 111", "11-10～12-09 · 30 天有数", "开始前 7 天 127", "11-03～11-09 · 第二期低 13%",
                     "第一期 151", "09-01～10-31 · 第二期低 27%", "第二期每 10 天：115、111、106"):
            self.assertIn(e(text), html)
        order = ["<p class=pc-say>", "<div class=pc-cards>", "<svg class=pc-svg",
                 "<span class=fold-t>再比一段</span>", "<span class=fold-t>逐日明细",
                 "<span class=fold-t>怎么算的</span>"]
        spots = [html.index(x) for x in order]
        self.assertEqual(spots, sorted(spots))
        self.assertLessEqual(html.count("<div class=pc-card>"), 3)

    def test_the_how_to_has_three_bullets_and_the_rules_version(self):
        html = pv.section(pcs.golden())
        how = re.search(r"<details class='fold strat-how'>.*?</details>", html, re.S).group(0)
        self.assertEqual(how.count("<li>"), 3)
        self.assertIn(e("日均只算有数的天；「-」「<100」是聚光低到不显示，不当 0、不算进日均"), how)
        self.assertIn(e("第 N 期 ÷ 开始前 7 天：不到 1.1 没拉起来，1.1～1.3 略有起色，1.3 及以上拉起来了；"), how)
        self.assertIn(e("两段都要满 7 天有数。"), how)
        self.assertIn(e("规则版本 1。"), how)

    def test_no_registry_says_not_on(self):
        html = pv.section(None)
        self.assertTrue(html.startswith(pv.BLOCK_HEAD))
        self.assertIn(e("没开：面板还没接上飞书里的登记表，截图发 owner。"), html)
        self.assertNotIn("<div class=pc>", html)
        self.assertEqual(pv.head_bit(None), "")

    def test_each_state_is_one_sentence_and_nothing_else(self):
        for state in ("missing", "loading", "error", "deleted", "broken"):
            with self.subTest(state=state):
                result = pcs.scene([], PERIODS, state=state, error="FeishuError")
                html = pv.section(result)
                self.assertTrue(html.startswith(pv.BLOCK_HEAD))
                self.assertIn(e(result.notice), html)
                self.assertNotIn("<div class=pc>", html)
                self.assertNotIn("怎么算的", html)
        html = pv.section(pcs.scene([], {}, missing=("原值",)))
        self.assertIn(e("搜索指数表里找不到「原值」这一列"), html)

    def test_a_failed_reread_keeps_the_last_copy_and_says_so(self):
        html = pv.section(pcs.golden(error="FeishuError"))
        self.assertIn("<p class=strat-flag>这一趟没读到表（FeishuError），下面是 ", html)
        self.assertIn(e(pcs.GOLDEN), html)

    def test_problem_rows_and_url_problems_are_one_line_each(self):
        rows = pcs.golden_rows() + [pcs.row("2026-12-02", "很多")]
        result = pcs.scene(rows, {"tblP1": ("2026-09-01", "2026-10-31"), "tblP2": PERIODS["tblP2"]},
                           tables=(("DEMO_phase1", "tblP1"), ("DEMO_phase2", "tblP2")), shown=["tblP2"],
                           vs={"vs": ["tblP2:2026-10-01"]})
        html = pv.section(result)
        self.assertIn(e("搜索指数表里有 1 处没算：监控投流在监控面板「搜索指数（每周一贴）」那一块照着改。"), html)
        self.assertIn(f"<p class=strat-flag>{e(result.vs_problems[0])}</p>", html)

    def test_nothing_to_show(self):
        html = pv.section(pcs.scene([], {}, tables=()))
        self.assertIn(e(pv.BLOCK_NOTHING), html)
        self.assertIn("怎么算的", html)

    def test_only_get_links_no_form_no_button(self):
        html = pv.section(pcs.golden())
        for bad in ("<form", "<button", "method=post", "data-manual-create"):
            self.assertNotIn(bad, html)

    def test_a_crash_only_costs_this_block_and_keeps_the_class_in_the_tooltip(self):
        result = pcs.golden()
        with mock.patch.object(pv.period_check, "cards", side_effect=KeyError("secret 3,420")):
            html = pv.section(result)
        self.assertEqual(html, "<h2 id=s-period>这一期做出来没有</h2>"
                               "<p class=strat-flag title='KeyError'>"
                               "这一块这次没算出来，别的块不受影响；刷新一次还这样就截图发 owner。</p>")
        with mock.patch.object(pv.period_check, "mmdd", side_effect=ValueError("secret")):
            self.assertEqual(pv.head_bit(result), "")


class TestBlockEscaping(unittest.TestCase):
    EVIL = "<img src=x onerror=alert(1)>'\""

    def test_label_name_and_raw_values_are_escaped_everywhere(self):
        label = f"DEMO_phase2{self.EVIL}"
        rows = (pcs.series_rows(date(2026, 10, 1), [150] * 30)
                + pcs.series_rows(date(2026, 11, 3), pcs.BASE7)
                + gappy(date(2026, 11, 10), ["115"] * 5 + ["<100"] + ["110"] * 24))
        result = pcs.scene(rows, PERIODS, tables=((label, "tblP2"),),
                           vs={"vs": ["tblP2:2026-10-01:2026-10-30:<b>十</b>"]})
        html = pv.section(result)
        for bad in ("<img", "<b>十", "onerror=alert(1)>", "<100<"):
            self.assertNotIn(bad, html, bad)
        self.assertEqual(re.findall(r"<svg(?! class=\"icon\"| class=pc-svg)", html), [])
        svg = svg_of(html)
        aria = re.search(r"aria-label='([^']*)'", svg).group(1)
        title = re.search(r"<title>(.*?)</title>", svg).group(1)
        self.assertEqual(aria, title)
        self.assertIn(e(f"{label}：逐日搜索指数，"), aria)
        self.assertNotIn("<", aria)
        # 段名进了句子、卡、图上的段名、明细「算在」那一格；原值照表里的样子
        name = e("<b>十</b>")
        self.assertIn(f"比{name}（150）", re.search(r"<p class=pc-say>(.*?)</p>", html).group(1))
        self.assertIn(f">{name}</text>", svg)
        details = re.search(r"<table class=pc-days>.*?</table>", html, re.S).group(0)
        self.assertIn("<td>&lt;100</td>", details)
        self.assertIn(f"<td>{name}</td>", details)

    def test_the_head_bit_escapes_the_code(self):
        rows = pcs.series_rows(date(2026, 12, 1), [40] * 13, code="ZE<TA")
        result = pcs.scene(rows, {"tblZ": ("2026-12-01", "")}, tables=(("ZE<TA_phase1", "tblZ"),))
        bit = pv.head_bit(result)
        self.assertNotIn("<TA", bit)


class TestChart(unittest.TestCase):
    def test_the_golden_chart(self):
        svg = pv.chart_svg(pcs.only(pcs.golden()))
        self.assertTrue(svg.startswith("<svg class=pc-svg viewBox='0 0 560 180' role=img "
                                       "aria-label='DEMO_phase2：逐日搜索指数，第二期 11-10～12-09'>"
                                       "<title>DEMO_phase2：逐日搜索指数，第二期 11-10～12-09</title>"))
        for cls in ("rect class=pc-ctl", "rect class=pc-per", "path class=pc-line", "line class=pc-mean",
                    "text class=pc-t"):
            self.assertIn(f"<{cls} ", svg)
        # 09-01～10-31 一段，11-03～12-13 一段（11-01、11-02 没贴，断开）
        self.assertEqual(path_runs(svg), 2)
        self.assertIn("text-anchor=end>200</text>", svg)
        self.assertIn("text-anchor=end>0</text>", svg)
        for text in ("日均 111", "日均 127", "日均 151", "第一期", "第二期", "开始前 7 天"):
            self.assertIn(f">{text}</text>", svg)
        self.assertEqual([t for _x, t in date_labels(svg)], ["12-13", "09-01", "11-10"])

    def test_no_style_no_colour_no_script(self):
        svg = pv.chart_svg(pcs.only(pcs.golden()))
        for bad in ("style=", "<script", "fill='", "stroke='", "#", "gradient", "shadow"):
            self.assertNotIn(bad, svg, bad)

    def test_a_break_at_every_missing_or_censored_day(self):
        values = (["127"] * 7 + ["115"] * 5 + ["-"] + ["110"] * 5 + [None] + ["106"] * 3 + ["<100"]
                  + ["120"] + [None] + ["112"] * 12)
        line = pcs.only(pcs.scene(gappy(date(2026, 11, 3), values), PERIODS))
        svg = pv.chart_svg(line)
        # 11-03～11-14、11-16～11-20、11-22～11-24、11-28～12-09 四段；11-26 前后都断，画一个点
        self.assertEqual(path_runs(svg), 4)
        self.assertEqual(svg.count("<circle class=pc-dot"), 1)
        self.assertEqual(svg.count("<line class=pc-low"), 2)

    def test_zero_and_one_numeric_day(self):
        only_dashes = pcs.only(pcs.scene(gappy(date(2026, 11, 3), ["-"] * 20), PERIODS))
        svg = pv.chart_svg(only_dashes)
        self.assertNotIn("<path", svg)
        self.assertNotIn("<circle", svg)
        self.assertEqual(svg.count("<line class=pc-low"), 20)
        self.assertIn("text-anchor=end>100</text>", svg)
        one = pcs.only(pcs.scene([pcs.row("2026-11-20", "100")], PERIODS))
        svg = pv.chart_svg(one)
        self.assertNotIn("<path", svg)
        self.assertEqual(svg.count("<circle class=pc-dot"), 1)
        nothing = pcs.only(pcs.scene([], PERIODS))
        self.assertEqual(pv.chart_svg(nothing), "")
        self.assertNotIn("<svg class=pc-svg", pv.section(pcs.scene([], PERIODS)))

    def test_nice_maximum(self):
        for top, nice in ((0, 100), (5, 5), (99, 100), (100, 100), (101, 120), (151, 200), (1234, 1500),
                          (2600, 3000), (9001, 10000)):
            with self.subTest(top=top):
                self.assertEqual(pv._nice(top), nice)

    def test_date_labels_are_apart_and_inside(self):
        for result in (pcs.golden(), pcs.scene(pcs.golden_rows(), {"tblP2": ("2026-12-08", "2026-12-12")})):
            svg = pv.chart_svg(pcs.only(result))
            xs = [x for x, _t in date_labels(svg)]
            self.assertTrue(xs)
            for i, a in enumerate(xs):
                self.assertTrue(17.5 <= a <= 560 - 17.5, a)
                for b in xs[i + 1:]:
                    self.assertGreaterEqual(abs(a - b), pv.LABEL_GAP)

    def test_a_long_label_still_fits(self):
        rows = pcs.series_rows(date(2026, 11, 3), pcs.BASE7 + pcs.PERIOD)
        result = pcs.scene(rows, PERIODS, vs={"vs": ["tblP2:2026-11-01:2026-11-02:八个字的名字呀"]})
        svg = pv.chart_svg(pcs.only(result))
        for x in re.findall(r"<text class=pc-t x='([\d.]+)'", svg):
            self.assertLessEqual(float(x), 560)


def marks_scene(*boost_days):
    """块②、块③同一份（借 tests/test_after_burst.py 的金样例：执行期 12-01～12-20，搜索指数 11-20～12-13，块③三组
    12-03/04（2 篇）、12-07（1 篇）、12-11/12（2 篇）），DEMO_phase2 那张表带着 boost_days 那几天的投流记录（一天一条）。
    图画 11-24～12-20。回 (块②那一行, 块③那一份)。"""
    records = [at.boost(f"recM{i}", when) for i, when in enumerate(boost_days)]
    tab = at.table(at.golden_posts(), boosts=at.log(*records))
    ov = summary.Overview(projects=[tab])
    strip = [SimpleNamespace(table_id=tab.table_id, label=tab.label)]
    this = period_check.build(ov, Settings(), strip,
                              pcs.snapshot(at.index_rows(at.values(**at.GOLDEN)), {"tblP2": at.P2}), now_ms=at.NOW)
    found = d.build(ov, Settings(), strip, this.periods, now_ms=at.NOW)
    return this, ab.build(this, found, ov, Settings())


def x_at(line, day):
    first, last = period_check.chart_span(line)
    slot = (pv.PLOT_RIGHT - pv.PLOT_LEFT) / ((last - first).days + 1)
    return pv._num(pv.PLOT_LEFT + ((day - first).days + 0.5) * slot)


BOOST_LINE = re.compile(r"<line class=pc-boost x1='([\d.]+)' y1='32' x2='\1' y2='152'><title>([^<]*)</title></line>")
SURGE = re.compile(r"<polygon class=pc-surge points='([\d.]+),34 ([\d.]+),40 ([\d.]+),40'>"
                   r"<title>([^<]*)</title></polygon>")
LEGEND = f"<p class=foot-note>{panel_view._e(pv.MARKS_LEGEND)}</p>"


class TestMarks(unittest.TestCase):
    """块②图上的记号（第 4 步 4c）：投流记录的竖虚线、块③爆贴起量组的小三角、图例。"""

    def test_one_dashed_line_per_boost_day_at_that_day(self):
        this, _after = marks_scene(date(2026, 11, 20), date(2026, 11, 28), date(2026, 12, 9), date(2026, 12, 9))
        line = pcs.only(this)
        self.assertEqual(period_check.chart_span(line), (date(2026, 11, 24), date(2026, 12, 20)))
        days = period_check.boost_days(line)
        self.assertEqual(days, [(date(2026, 11, 28), 1), (date(2026, 12, 9), 2)], "11-20 在图外；12-09 两条是一个数")
        svg = pv.chart_svg(line, days)
        self.assertEqual(BOOST_LINE.findall(svg), [(x_at(line, date(2026, 11, 28)), "11-28 投流记录 1 次"),
                                                   (x_at(line, date(2026, 12, 9)), "12-09 投流记录 2 次")])
        self.assertNotIn("pc-surge", svg)

    def test_a_small_triangle_per_block_three_group(self):
        this, after = marks_scene()
        line = pcs.only(this)
        surges = ab.surges_by_table(after)
        self.assertEqual(surges, {"tblP2": [(date(2026, 12, 3), "12-03/04", 2), (date(2026, 12, 7), "12-07", 1),
                                            (date(2026, 12, 11), "12-11/12", 2)]})
        svg = pv.chart_svg(line, [], surges["tblP2"])
        found = SURGE.findall(svg)
        self.assertEqual([title for *_xs, title in found],
                         ["12-03/04 组爆贴起量（2 篇）", "12-07 组爆贴起量（1 篇）", "12-11/12 组爆贴起量（2 篇）"])
        for (tip, left, right, _t), anchor in zip(found, (date(2026, 12, 3), date(2026, 12, 7), date(2026, 12, 11))):
            self.assertEqual(tip, x_at(line, anchor))
            self.assertEqual((float(tip) - float(left), float(right) - float(tip)), (pv.SURGE_HALF, pv.SURGE_HALF))
        self.assertNotIn("pc-boost", svg)
        # 尖在图顶往里一点：顶上两行段名（基线 y 12、26，字在基线上面）碰不到它
        self.assertGreater(pv.SURGE_TOP, pv.PLOT_TOP)
        self.assertGreater(pv.SURGE_TOP, max(pv.NAME_ROWS) + 4)

    def test_layers_bands_then_lines_then_the_data_then_triangles(self):
        this, after = marks_scene(date(2026, 12, 5))
        line = pcs.only(this)
        svg = pv.chart_svg(line, period_check.boost_days(line), ab.surges_by_table(after)["tblP2"])
        last_band = svg.rindex("<rect class=pc-")
        self.assertLess(last_band, svg.index("<line class=pc-boost"))
        self.assertLess(svg.index("<line class=pc-boost"), svg.index("<path class=pc-line"))
        self.assertLess(svg.index("<path class=pc-line"), svg.index("<polygon class=pc-surge"))
        self.assertTrue(svg.startswith("<svg class=pc-svg viewBox='0 0 560 180' "), "图的大小不变")

    def test_marks_outside_the_chart_are_skipped(self):
        this, _after = marks_scene()
        line = pcs.only(this)
        svg = pv.chart_svg(line, [(date(2026, 11, 23), 1), (date(2026, 12, 21), 3), (date(2026, 11, 24), 1)],
                           [(date(2026, 11, 23), "11-23", 1), (date(2026, 12, 21), "12-21", 2),
                            (date(2026, 12, 20), "12-20", 1)])
        self.assertEqual([t for _x, t in BOOST_LINE.findall(svg)], ["11-24 投流记录 1 次"])
        self.assertEqual([found[-1] for found in SURGE.findall(svg)], ["12-20 组爆贴起量（1 篇）"])
        html = pv.section(this, surges={"tblP2": [(date(2026, 12, 25), "12-25", 1)]})
        self.assertNotIn("pc-surge", html)
        self.assertNotIn(LEGEND, html, "记号都在图外，一个没画，不写图例")

    def test_the_legend_only_when_a_mark_is_drawn(self):
        this, after = marks_scene(date(2026, 12, 5))
        both = pv.section(this, surges=ab.surges_by_table(after))
        self.assertEqual(both.count(LEGEND), 1)
        self.assertIn("</svg></div>" + LEGEND, both, "图例紧跟在图（和包着它的横滑框）下面")
        self.assertEqual(pv.MARKS_LEGEND, "竖虚线 = 表里的投流记录；顶上的小三角 = 「爆贴之后搜索动没动」里的爆贴起量组")
        quiet, _ = marks_scene()
        self.assertNotIn(LEGEND, pv.section(quiet))
        self.assertNotIn("pc-boost", pv.section(quiet))
        self.assertIn(LEGEND, pv.section(quiet, surges=ab.surges_by_table(after)), "只有小三角也写")
        for html in (pv.section(pcs.golden()), pv.section(pcs.golden(), surges={})):
            self.assertNotIn(LEGEND, html)
            self.assertNotIn("pc-boost", html)

    def test_block_three_missing_draws_only_the_lines(self):
        this, _after = marks_scene(date(2026, 12, 5))
        for surges in (None, ab.surges_by_table(None)):
            html = pv.section(this, surges=surges)
            self.assertEqual(len(BOOST_LINE.findall(html)), 1)
            self.assertNotIn("pc-surge", html)
            self.assertIn(LEGEND, html)
        self.assertEqual(ab.surges_by_table(None), {})

    def test_only_this_projects_groups(self):
        this, after = marks_scene()
        html = pv.section(this, surges={"tblOTHER": ab.surges_by_table(after)["tblP2"]})
        self.assertNotIn("pc-surge", html)

    def test_titles_are_escaped(self):
        this, _after = marks_scene()
        svg = pv.chart_svg(pcs.only(this), [], [(date(2026, 12, 3), "<b>甲</b>'", 1)])
        self.assertNotIn("<b>", svg)
        self.assertIn(f"<title>{e('<b>甲</b>' + chr(39) + ' 组爆贴起量（1 篇）')}</title>", svg)

    def test_design_rules_with_marks(self):
        this, after = marks_scene(date(2026, 11, 28), date(2026, 12, 9), date(2026, 12, 9))
        html = pv.section(this, surges=ab.surges_by_table(after))
        svg = svg_of(html)
        for bad in ("style=", "<script", "fill='", "stroke='", "#", "gradient", "shadow"):
            self.assertNotIn(bad, svg, bad)
        bad = {ch for ch in html if ord(ch) > 0x2100 and unicodedata.category(ch) == "So"}
        self.assertEqual(bad, set(), "小三角是画的，不是字")
        text = re.sub(r"<(?!/?title)[^>]+>", "", html)
        self.assertEqual(re.findall(r"\d(天|行|个|条|次|张|轮|篇|处|段)", text), [])
        for word in period_check.CAUSAL:
            self.assertNotIn(word, re.sub(r"<[^>]+>", "", html).replace("带的", ""), word)


class TestMoreLinks(unittest.TestCase):
    def fold(self, html):
        return re.search(r"<span class=fold-t>再比一段</span>.*?</details>", html, re.S).group(0)

    def test_add_links_are_plain_page_links(self):
        fold = self.fold(pv.section(pcs.golden()))
        self.assertIn("<a href='/strategy?vs=tblP2%3A2026-10-11%3A2026-11-09%3A%E5%BC%80%E5%A7%8B%E5%89%8D+30"
                      "+%E5%A4%A9#s-period'>加：开始前 30 天</a>", fold)
        # 「别的段：把网址改成…」那句教手改网址的话不再上页（常量 MORE_HINT 留着），只留「加的段不存」那一句。
        self.assertNotIn("别的段", fold)
        self.assertNotIn("/strategy?vs=tblP2:", fold)
        self.assertIn(f"<p class=fold-why>{e(pv.MORE_WHY)}</p>", fold)
        self.assertNotIn("回到没加对照段的样子", fold)

    def test_the_handbook_does_not_teach_editing_the_address_either(self):
        # 12-13 复核：页面不教改网址以后，运营手册还写着「或者照它说的改网址（/strategy?vs=…）」，照着找找不到。
        docs = pathlib.Path(pv.__file__).resolve().parent.parent / "docs"
        handbook = (docs / "运营手册.md").read_text(encoding="utf-8")
        self.assertIn("点开那一块的「再比一段」，用现成的链接；只在这个网址里，不存。", handbook)
        self.assertNotIn("照它说的改网址", handbook)
        self.assertNotIn("/strategy?vs=", handbook)

    def test_an_existing_entry_is_kept_with_amp(self):
        rows = pcs.series_rows(date(2026, 11, 1), [100] * 9) + pcs.series_rows(
            date(2026, 11, 10), [120] * 20)
        result = pcs.scene(rows, {"tblP2": ("2026-11-10", "2026-11-29")},
                           vs={"vs": ["tblP2:2026-10-01:2026-10-30:十月"]})
        fold = self.fold(pv.section(result))
        hrefs = re.findall(r"<a href='([^']*)'", fold)
        self.assertTrue(any("&amp;vs=" in h for h in hrefs), hrefs)
        for href in hrefs:
            self.assertNotRegex(href, r"&(?!amp;)")
            self.assertTrue(href.startswith("/strategy"), href)
        self.assertIn("<a href='/strategy#s-period'>回到没加对照段的样子</a>", fold)

    def test_three_entries_is_full(self):
        rows = pcs.series_rows(date(2026, 9, 1), pcs.PHASE1) + pcs.base_rows() + pcs.series_rows(
            date(2026, 11, 10), pcs.PERIOD)
        result = pcs.scene(rows, PERIODS, vs={"vs": [f"tblP2:2026-10-0{d}:2026-10-2{d}" for d in (1, 2, 3)]})
        fold = self.fold(pv.section(result))
        self.assertNotIn("<ul class=pc-links>", fold)
        self.assertIn(e("已经加了 3 段，最多 3 段。"), fold)
        self.assertNotIn("网址", fold, "12-13 夜：不教人改网址")

    def test_only_this_page_is_a_link(self):
        for href in ("javascript:alert(1)", "//evil.example/strategy?vs=x", "https://evil.example/",
                     "/strategy?vs=x' onmouseover='1", "/strategy?vs=x y", "/board?x=1", ""):
            with self.subTest(href=href):
                self.assertEqual(pv._local_href(href), "")
        self.assertEqual(pv._local_href("/strategy?vs=a%3Ab&vs=c"), "/strategy?vs=a%3Ab&vs=c")
        with mock.patch.object(pv.period_check, "vs_links", return_value=[("加", "javascript:alert(1)")]):
            fold = self.fold(pv.section(pcs.golden()))
        self.assertNotIn("javascript:", fold)
        self.assertNotIn("<ul class=pc-links>", fold)


class TestDayTable(unittest.TestCase):
    def test_newest_first_with_where_it_counts(self):
        html = pv.section(pcs.golden())
        table = re.search(r"<table class=pc-days>.*?</table>", html, re.S).group(0)
        self.assertIn("<th>日期</th><th>原值</th><th>来源</th><th>算在</th>", table)
        dates = re.findall(r"<td class=num>(\d{4}-\d{2}-\d{2})</td>", table)
        self.assertEqual(dates, sorted(dates, reverse=True))
        self.assertEqual(dates[0], "2026-12-13")
        self.assertIn("<td class=num>2026-12-09</td><td>106</td><td>后台原数</td><td>第二期</td>", table)
        self.assertIn("<td class=num>2026-11-09</td><td>125</td><td>后台原数</td><td>开始前 7 天</td>", table)
        self.assertIn("<td class=num>2026-12-10</td><td>120</td><td>后台原数</td><td>—</td>", table)
        self.assertIn("<span class=fold-t>逐日明细（102 天）</span>", html)
        self.assertIn("<div class=tablewrap><table class=pc-days>", html)

    def test_screenshot_readings_say_what_they_are_on_hover(self):
        """12-13 夜（S-8）：「截图读数」那一格悬停说它是什么；和策略页页底那一行是同一句。"""
        rows = pcs.series_rows(date(2026, 11, 3), [127] * 7, source="截图读数") + pcs.series_rows(
            date(2026, 11, 10), [111] * 27)
        html = pv.section(pcs.scene(rows, {"tblP2": ("2026-11-10", "")}))
        self.assertIn("<td title='从截图上估出来的搜索指数，不是导出的准数'>截图读数</td>", html)
        self.assertIn("<td>后台原数</td>", html)
        self.assertEqual(pv.SHOT_TITLE, panel_view.SHOT_WORD.split("＝", 1)[1])

    def test_the_chart_sits_in_a_box_that_scrolls_on_phones(self):
        """12-13 夜：图外面包一层 .pc-chart（手机上按原宽画、框里横着滑，样式在 panel_view）。"""
        html = pv.section(pcs.golden())
        self.assertEqual(html.count("<div class=pc-chart><svg class=pc-svg"), 1)
        self.assertEqual(html.count("<svg class=pc-svg"), 1)

    def test_no_sentence_teaches_editing_the_address(self):
        """12-13 夜：说明和「再比一段」里不再暗示改网址（「网址里还能加，加了不存」一类）。"""
        html = pv.section(pcs.golden())
        self.assertNotIn("网址", panel_view._plain(html))
        for line in (*pv.HOW, pv.MORE_WHY, pv.MORE_FULL, pv.BLOCK_SUB):
            self.assertNotIn("网址", line)


class TestHeadBit(unittest.TestCase):
    def test_one_code(self):
        self.assertEqual(pv.head_bit(pcs.golden()), " · 搜索指数填到 12-13")

    def test_several_codes_late_and_screenshots(self):
        rows = (pcs.series_rows(date(2026, 11, 3), [127] * 7, source="截图读数")
                + pcs.series_rows(date(2026, 11, 10), [111] * 27)
                + pcs.series_rows(date(2026, 12, 1), [40] * 13, code="ZETA"))
        result = pcs.scene(rows, {"tblP2": ("2026-11-10", ""), "tblZ": ("2026-12-01", "")},
                           tables=(("DEMO_phase2", "tblP2"), ("ZETA", "tblZ")))
        self.assertEqual(pv.head_bit(result),
                         " · 搜索指数填到：DEMO <span class=bad>12-06</span>"
                         "<span title='从截图上估出来的搜索指数，不是导出的准数'>（有 7 天是截图读数）</span>、ZETA 12-13")

    def test_problem_rows(self):
        rows = pcs.golden_rows() + [pcs.row("2026-12-02", "很多")]
        result = pcs.scene(rows, PERIODS)
        self.assertEqual(pv.head_bit(result), " · 搜索指数填到 12-13（1 处没算，监控面板上改）")

    def test_other_states(self):
        expected = {"missing": " · 搜索指数表还没建", "loading": " · 搜索指数在读",
                    "error": " · 搜索指数这一趟没读到", "broken": " · 搜索指数这一趟没读到",
                    "deleted": " · 搜索指数表找不到了"}
        for state, text in expected.items():
            with self.subTest(state=state):
                self.assertEqual(pv.head_bit(pcs.scene([], PERIODS, state=state, error="X")), text)
        self.assertEqual(pv.head_bit(pcs.scene([], PERIODS)), " · 搜索指数还没贴")
        self.assertEqual(pv.head_bit(pcs.scene([pcs.row("2026-12-02", "很多")], PERIODS)),
                         " · 搜索指数还没贴（1 处没算，监控面板上改）")
        self.assertEqual(pv.head_bit(pcs.scene([], {}, missing=("原值",))), " · 搜索指数表缺列，没算")
        self.assertEqual(pv.head_bit(None), "")


class TestBlockDesignRules(unittest.TestCase):
    def pages(self):
        rows = gappy(date(2026, 11, 3), ["127"] * 7 + ["115"] * 5 + ["-"] + ["110"] * 20)
        return (pv.section(pcs.golden()) + pv.section(pcs.scene(rows, PERIODS))
                + pv.section(None) + pv.section(pcs.scene([], PERIODS, state="missing")))

    def test_no_inline_style_no_hex_no_emoji(self):
        html = self.pages()
        self.assertNotIn("style=", html)
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b", html), [])
        bad = {ch for ch in html if ord(ch) > 0x2100 and unicodedata.category(ch) == "So"}
        self.assertEqual(bad, set())

    def test_a_space_between_a_number_and_a_chinese_unit(self):
        text = re.sub(r"<[^>]+>", "", self.pages())
        self.assertEqual(re.findall(r"\d(天|行|个|条|次|张|轮|篇|处|段)", text), [])

    def test_the_chart_classes_only_use_tokens(self):
        css = re.sub(r"/\*.*?\*/", "", panel_view._STYLE, flags=re.S)
        for selector, want in ((".pc-ctl", "fill:var(--fill)"), (".pc-per", "fill:var(--tint-primary)"),
                               (".pc-line", "stroke:var(--primary)"), (".pc-low", "stroke:var(--t4)"),
                               (".pc-boost", "stroke:var(--t4)"), (".pc-boost", "stroke-dasharray:"),
                               (".pc-surge", "fill:var(--accent)"),
                               (".pc-t", "font-size:var(--mi)"), (".pc-t", "font-family:var(--f-num)"),
                               (".pc-t", "fill:var(--t3)"), (".pc-svg", "width:100%"),
                               (".pc-svg", "max-width:none")):
            with self.subTest(selector=selector, want=want):
                rule = re.search(r"(?m)^" + re.escape(selector) + r"\{([^}]*)\}", css).group(1)
                self.assertIn(want, rule)
                self.assertNotRegex(rule, r"#[0-9a-fA-F]{3,8}")

    def test_long_text_wraps(self):
        css = re.sub(r"/\*.*?\*/", "", panel_view._STYLE, flags=re.S)
        for selector in (".pc-h", ".pc-say", ".pc-note", ".pc-m", ".pc-s"):
            with self.subTest(selector=selector):
                rule = re.search(r"(?m)^" + re.escape(selector) + r"\{([^}]*)\}", css).group(1)
                self.assertIn("overflow-wrap:anywhere", rule)

    def test_no_causal_words_in_the_block(self):
        text = re.sub(r"<[^>]+>", "", self.pages())
        for word in ("因为", "带来", "导致", "靠", "拉出", "会爆", "该投"):
            self.assertNotIn(word, text.replace("带的", ""), word)


if __name__ == "__main__":
    unittest.main()
