"""监控面板「搜索指数（每周一贴）」那一块（period_view.monitor_section）。全部离线、纯渲染。

钉的是：每个状态逐字说什么、按钮只在「没建」「被删了」时出现、表里来的字一律转义、
链接只放行 http(s)、不链到策略面板、出错只这一块说一句、侧栏带要改的处数。
"""

import ast
import pathlib
import re
import unicodedata
import unittest
from datetime import date, datetime
from unittest import mock

from xhsearch import manual_numbers, panel, panel_view, period_check, period_view as pv, summary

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
        self.assertIn(e("没开：要先配 FEISHU_REGISTRY（表的位置记在登记表那个 base 的「面板设置」里）。"),
                      html)
        self.assertNotIn(BUTTON, html)
        self.assertEqual(count, "")

    def test_not_created_offers_the_button(self):
        html, count = section(snap("missing", location=None))
        self.assertIn(e("表还没建。点下面的按钮建一张：飞书里会多一个「linkcheck · 人工填的数」，"
                        "按「新建的表给谁开权限」开给同样的人和群（群里会收到一条飞书通知）。"), html)
        self.assertIn(f"<button type=button class=sm {BUTTON}>建「搜索指数」表</button>", html)
        self.assertIn("id=manualOut", html)
        self.assertEqual(count, "")

    def test_deleted_offers_to_build_again(self):
        html, _ = section(snap("deleted"))
        self.assertIn(e("表找不到了（在飞书里被删了？）。点「重新建一张」会在同一个 base 里再建一张空表，"
                        "之前贴的数要重贴。"), html)
        # 原来那个 base 开过权限：按钮带 again，确认框说权限沿用、不发通知（panel_view._SCRIPT）。
        self.assertIn(f"<button type=button class=sm {BUTTON}=again>重新建一张</button>", html)
        html, _ = section(snap("deleted", location=dict(LOC, shared=False)))
        self.assertIn(f"{BUTTON}=again-share>重新建一张</button>", html, "没开过权限的，这一次会开、会发通知")

    def test_a_table_without_access_yet_says_so_and_offers_to_share(self):
        html, count = section(snap(rows=week(), location=dict(LOC, shared=False)))
        self.assertIn("<div class='problem'>", html)
        self.assertIn(e("表建好了，但权限还没开：点下面的按钮再开一次（群里会收到一条飞书通知）。"), html)
        self.assertIn(f"<button type=button class=sm {BUTTON}=share>开权限</button>", html)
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
        self.assertIn("这一趟没读到表（FeishuError）；1 分钟后再读。", html)

    def test_the_button_only_shows_when_there_is_no_table_or_no_access(self):
        with_button = {s for s in ("missing", "broken", "deleted", "loading", "error", "ready")
                       if BUTTON in section(snap(s, rows=week() if s == "ready" else ()))[0]}
        self.assertEqual(with_button, {"missing", "deleted"})

    def test_empty_table(self):
        html, count = section(snap())
        self.assertIn(e("表建好了，还没贴数。第一次（12-14）从 2026-09-01 贴到 12-13，"
                        "品牌词那一组之外再贴 3～5 个不带品牌的品类词。"), html)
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
        self.assertRegex(html, r"这一趟没读到表（FeishuError），下面是 .+ 读的那份；1 分钟后再读。")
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
        self.assertIn(e("表里 1600 行，快到飞书单表上限（套餐默认 2,000 行）：请飞书管理员调高上限，"
                        "或者告诉工程。"), html)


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
                               r"这个 base 里还有一张飞书自动建的默认表，别往那张里贴。")
        html, _ = section(snap(rows=week(), created=self.receipt()))
        self.assertNotIn("建好了：", html)

    def test_nobody_configured(self):
        html, _ = section(snap(created=self.receipt(shared=[])))
        self.assertIn(e(pv.NOBODY), html)

    def test_a_rebuilt_table_keeps_the_access_of_the_base(self):
        """「重新建一张」：base 早开过权限，这次没开、没发通知——不能说「没开给别人」。"""
        html, _ = section(snap(created=self.receipt(state="recreated", shared=[], shared_now=False)))
        self.assertIn(e("权限沿用原来那个 base 的（还是同一个 base，这次没再开、没发通知）"), html)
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
        self.assertIn("这一块出错了，先不显示（KeyError）", html)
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
        self.assertRegex(nav, r"<a href='#s-index' data-sec='s-index'>.*?<span>搜索指数</span>"
                              r"<span class=cnt>1</span></a>")
        self.assertLess(nav.index("s-manage"), nav.index("s-index"))
        self.assertLess(nav.index("s-index"), nav.index("s-trial"))
        self.assertLess(html.index("<h2 id=s-index>"), html.index("id=s-trial"))
        self.assertNotIn("href='/strategy'", html)

    def test_no_count_when_nothing_to_fix_and_no_item_without_the_block(self):
        block, count = section(snap(rows=week()))
        nav = self.nav(self.page(manual_html=block, manual_count=count))
        self.assertRegex(nav, r"<span>搜索指数</span></a>")
        self.assertNotIn("s-index", self.nav(self.page()))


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


if __name__ == "__main__":
    unittest.main()
