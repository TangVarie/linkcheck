"""流量看板 · 各项目执行期 + 进行中 / 已结束（2026-12-10 运营要的，12-11 改了分组）。

全是编的数据：项目叫「项目A / 项目B / 项目C」，表是 tblA / tblB / tblC。不起真的飞书。

钉的几件事：
* 一个项目存**一段**执行期（「面板设置」board.periods：{"at", "periods": {表: {from, to}}}）；
  存的时候只改请求里带的那几个项目，两格都清空 = 删掉；base 对不上（别人刚改过）拦下；
* 看板默认（查询串里什么时间都没写）每一列按自己那段数；没填执行期的不限时间（全部帖子）；
  上面选了「最近几天 / 不限 / 某几天」就所有项目按同一段（各项目执行期只用来分组）；
* 填了执行期（哪怕只填一头、哪怕结束日期过了）= 进行中，在左边；
  没填 = 已结束，排在最右边（12-11：有补发、跨度长的项目结束了要看全部帖子）；
* 看板上一格的数字点过去，数据大库筛出来的正好是那几篇（用那一列自己的时间）；
* 存执行期要登录、要 CSRF 头，只写「面板设置」那一格：不写业务表、不多读。
"""

import json
import shutil
import subprocess
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock
from urllib.parse import parse_qs, urlparse

from xhsearch import board, feishu, panel, panel_view
from xhsearch.config import Settings

from tests.test_board import NOW_MS, bj, overview, page, project, row
from tests.test_panel import GOOD_PASSWORD
from tests.test_strategy import F, NOW, FrozenDatetime, SpyTable, rec, visible_text, xhs

PERIODS = {
    "tblA": board.Period("2026-11-13", "2026-12-08"),   # 今天（12-08）结束
    "tblB": board.Period("2026-11-01", "2026-11-20"),   # 结束日期过了：填着就还是进行中
}


def three_projects():
    """面板上的顺序：B、A、C（C 没填执行期 = 已结束）。"""
    b = project([row("b1", 1, publish=bj(11, 5), tags=["爆贴"]),       # B 的执行期里
                 row("b2", 2, publish=bj(12, 3))],                     # B 的执行期外（虽然在最近 30 天里）
                label="项目B", table_id="tblB")
    a = project([row("a1", 1, publish=bj(11, 13, 0, 0), tags=["大爆"]),  # A 第一天 0 点：算
                 row("a2", 2, publish=bj(11, 12, 23, 59)),             # 前一分钟：不算
                 row("a3", 3, publish=bj(12, 8, 23, 59), status="已失效")],
                label="项目A", table_id="tblA")
    c = project([row("c1", 1, publish=bj(11, 9, 0, 0)),               # 最近 30 天第一天
                 row("c2", 2, publish=bj(11, 8, 23, 59))],             # 前一天：没填执行期，也算
                label="项目C", table_id="tblC")
    return overview(b, a, c)


def per_project():
    query, problems = board.parse_board_query({})
    assert problems == [] and query.per_project
    return query


def build(query=None, periods=PERIODS, ov=None):
    return board.build(ov or three_projects(), Settings(), query or per_project(), now_ms=NOW_MS,
                       periods=periods)


def ids(col):
    return sorted(p.record_id for p in col.posts)


# ---------------------------------------------------------------- 存的那一格

class TestPeriod(unittest.TestCase):
    def test_ended_means_the_end_day_is_before_today(self):
        self.assertFalse(board.Period("2026-11-13", "2026-12-08").ended(NOW_MS))   # 今天结束：进行中
        self.assertTrue(board.Period("2026-11-13", "2026-12-07").ended(NOW_MS))
        self.assertFalse(board.Period("2026-11-13", "").ended(NOW_MS))             # 没填结束：进行中
        self.assertFalse(board.Period().ended(NOW_MS))
        # 北京时间：12-08 00:30（UTC 还是 12-07）结束日期 12-07 已经结束了
        self.assertTrue(board.Period("", "2026-12-07").ended(bj(12, 8, 0, 30)))
        self.assertFalse(board.Period("", "2026-12-07").ended(bj(12, 7, 23, 59)))

    def test_text_and_window(self):
        self.assertEqual(PERIODS["tblA"].text(2026), "11.13-12.8")
        self.assertEqual(board.Period("2026-11-13").text(2026), "11.13 以后")
        self.assertEqual(board.Period("", "2025-12-31").text(2026), "2025.12.31 以前")
        self.assertEqual(PERIODS["tblA"].window(), (bj(11, 13, 0, 0), bj(12, 9, 0, 0)))  # 尾巴不含
        self.assertFalse(board.Period().is_set)

    def test_stored_periods_skips_what_it_cannot_read(self):
        raw = {"at": 5, "periods": {
            "tblA": {"from": "2026-11-13", "to": "2026-12-08"},
            "tblD": {"from": " 2026-11-01 ", "to": ""},             # 多了空格：认
            "bad id!": {"from": "2026-11-01"},                      # 表 ID 不对：跳过
            "tblB": "2026-11-01",                                   # 不是 {from, to}：跳过
            "tblC": {"from": "11/1", "to": "nope"},                 # 日期看不懂：跳过
        }}
        self.assertEqual(board.stored_periods(raw), {
            "tblA": board.Period("2026-11-13", "2026-12-08"), "tblD": board.Period("2026-11-01", "")})
        self.assertEqual(board.stored_at(raw), 5)
        for junk in (None, [], "x", {"periods": []}, {"at": True}):
            self.assertEqual(board.stored_periods(junk), {})
            self.assertIsNone(board.stored_at(junk))


KNOWN = {"tblA": "项目A", "tblB": "项目B", "tblC": "项目C"}


class TestSaveValue(unittest.TestCase):
    def test_first_save_then_patch_then_delete(self):
        first = board.save_value({}, {"base": None, "periods": {"tblA": {"from": "2026-11-13", "to": "2026-12-08"}}},
                                 KNOWN, 1000)
        self.assertEqual(first, {"at": 1000, "periods": {"tblA": {"from": "2026-11-13", "to": "2026-12-08"}}})
        # 只改带了的那个项目，别的原样留着
        second = board.save_value(first, {"base": 1000, "periods": {"tblB": {"from": "2026-11-01", "to": ""}}},
                                  KNOWN, 2000)
        self.assertEqual(second["periods"], {"tblA": {"from": "2026-11-13", "to": "2026-12-08"},
                                             "tblB": {"from": "2026-11-01", "to": ""}})
        # 两格都清空 = 删掉那个项目的
        third = board.save_value(second, {"base": 2000, "periods": {"tblA": {"from": "", "to": ""}}},
                                 KNOWN, 3000)
        self.assertEqual(third, {"at": 3000, "periods": {"tblB": {"from": "2026-11-01", "to": ""}}})

    def test_at_always_moves_forward(self):
        # 机器的钟往回拨了：at 也要比上一份大，不然下一次保存的 base 会撞上
        value = board.save_value({"at": 5000, "periods": {}}, {"base": 5000, "periods": {}}, KNOWN, 10)
        self.assertEqual(value["at"], 5001)

    def test_someone_else_saved_first(self):
        current = {"at": 1000, "periods": {}}
        for base in (None, 999, "1000"):
            with self.assertRaises(board.Conflict):
                board.save_value(current, {"base": base, "periods": {}}, KNOWN, 2000)
        with self.assertRaises(board.Conflict):
            board.save_value({}, {"base": 1000, "periods": {}}, KNOWN, 2000)

    def test_bad_requests_say_why(self):
        cases = [
            ([], "base"),
            ({"base": None}, "periods"),
            ({"base": None, "periods": {"tblZ": {"from": "2026-11-01"}}}, "面板上没有"),
            ({"base": None, "periods": {"tblA": "2026-11-01"}}, "项目A"),
            ({"base": None, "periods": {"tblA": {"from": "11/1"}}}, "「项目A」的开始日期要写成 YYYY-MM-DD"),
            ({"base": None, "periods": {"tblA": {"to": 20261201}}}, "「项目A」的结束日期"),
            ({"base": None, "periods": {"tblA": {"from": "2026-12-02", "to": "2026-12-01"}}}, "开始日期晚于结束日期"),
        ]
        for payload, words in cases:
            with self.assertRaises(ValueError, msg=payload) as caught:
                board.save_value({}, payload, KNOWN, 1000)
            self.assertIn(words, str(caught.exception), payload)

    def test_dates_are_stored_clean(self):
        value = board.save_value({}, {"base": None, "periods": {"tblA": {"from": " 2026-11-13 ", "to": None}}},
                                 KNOWN, 1000)
        self.assertEqual(value["periods"], {"tblA": {"from": "2026-11-13", "to": ""}})

    def test_a_cap_on_how_many(self):
        many = {f"tbl{i}": f"项目{i}" for i in range(board.MAX_PERIODS + 1)}
        payload = {"base": None, "periods": {t: {"from": "2026-11-01"} for t in many}}
        with self.assertRaises(ValueError):
            board.save_value({}, payload, many, 1000)


# ---------------------------------------------------------------- 看板

class TestPerProjectBoard(unittest.TestCase):
    def test_each_column_counts_its_own_period(self):
        result = build()
        by_table = {c.table_id: c for c in result.columns}
        self.assertEqual(ids(by_table["tblA"]), ["a1", "a3"])
        self.assertEqual(ids(by_table["tblB"]), ["b1"])
        self.assertEqual(ids(by_table["tblC"]), ["c1", "c2"])    # 没填：不限时间
        self.assertEqual(by_table["tblA"].cells[board.CAT_SUPER].count, 1)
        self.assertEqual((by_table["tblA"].range_text, by_table["tblB"].range_text, by_table["tblC"].range_text),
                         ("11.13-12.8", "11.1-11.20", "不限时间"))
        self.assertEqual([c.own_period for c in result.columns], [True, True, False])
        self.assertTrue(result.uses_periods)
        self.assertEqual(result.range_text, "各项目执行期（没填的不限时间）")

    def test_filled_on_the_left_unfilled_on_the_right(self):
        result = build()
        # B 的结束日期早就过了：填着就是进行中，按面板上的顺序摆
        self.assertEqual([(c.label, c.group) for c in result.columns],
                         [("项目B", "current"), ("项目A", "current"), ("项目C", "ended")])
        self.assertEqual([c.label for c in result.group_columns(board.GROUP_ENDED)], ["项目C"])

    def test_one_end_filled_is_current(self):
        for period in (board.Period("2026-11-01", ""), board.Period("", "2026-11-20")):
            result = build(periods={"tblC": period})
            self.assertEqual({c.table_id: c.group for c in result.columns},
                             {"tblA": "ended", "tblB": "ended", "tblC": "current"}, period)

    def test_a_shared_time_range_still_groups_by_period(self):
        query, _ = board.parse_board_query({"days": ["7"]})
        result = build(query)
        self.assertFalse(result.uses_periods)
        self.assertEqual(result.range_text, "最近 7 天（12.2-12.8）")
        by_table = {c.table_id: c for c in result.columns}
        self.assertEqual(ids(by_table["tblA"]), ["a3"])
        self.assertEqual(ids(by_table["tblB"]), ["b2"])          # 执行期外的也算：所有项目按同一段
        self.assertNotIn("tblC", by_table)                        # 这 7 天一篇都没有：不摆
        self.assertEqual(result.empty, ["项目C"])
        self.assertEqual([(c.label, c.group) for c in result.columns], [("项目B", "current"), ("项目A", "current")])
        self.assertEqual(by_table["tblB"].time_params, [("days", "7")])
        # 选「不限」：C 摆出来，还是已结束、在最右边
        query, _ = board.parse_board_query({"days": ["all"]})
        result = build(query)
        self.assertEqual(result.range_text, "不限时间")
        self.assertEqual([(c.label, c.group) for c in result.columns],
                         [("项目B", "current"), ("项目A", "current"), ("项目C", "ended")])
        self.assertTrue(all(c.time_params == [] for c in result.columns))

    def test_nothing_stored_is_all_ended_and_all_time(self):
        for periods in (None, {}):
            result = build(periods=periods)
            self.assertFalse(result.uses_periods)
            self.assertEqual(result.range_text, "不限时间")
            self.assertEqual({c.group for c in result.columns}, {board.GROUP_ENDED})
            self.assertEqual([c.label for c in result.columns], ["项目B", "项目A", "项目C"])  # 面板上的顺序
            self.assertEqual(ids({c.table_id: c for c in result.columns}["tblA"]), ["a1", "a2", "a3"])
            self.assertTrue(all(c.time_params == [] for c in result.columns))

    def test_periods_of_tables_not_on_the_panel_are_ignored(self):
        result = build(periods={**PERIODS, "tblGone": board.Period("2026-01-01", "2026-01-31")})
        self.assertNotIn("tblGone", result.periods)

    def test_a_board_number_links_to_exactly_its_posts(self):
        ov = three_projects()
        for query in (per_project(), board.parse_board_query({"days": ["7"]})[0],
                      board.parse_board_query({"from": ["2026-11-01"]})[0]):
            result = build(query, ov=ov)
            for col in result.columns:
                for cat, _label, _sub in board.board_rows(Settings()):
                    link = board.data_link(col.table_id, query, cat, col.time_params)
                    got, problems = board.parse_query(parse_qs(urlparse(link).query))
                    found = board.search(ov, Settings(), got, now_ms=NOW_MS)
                    want = sorted(p.record_id for p in col.posts if p.has(cat))
                    self.assertEqual((sorted(p.record_id for p in found.posts), problems), (want, []),
                                     (query, col.label, cat))
        col = {c.table_id: c for c in build().columns}["tblB"]
        self.assertEqual(board.data_link("tblB", per_project(), board.CAT_HOT, col.time_params),
                         "/data?t=tblB&from=2026-11-01&to=2026-11-20&cat=hot")
        col = {c.table_id: c for c in build().columns}["tblC"]
        self.assertEqual(board.data_link("tblC", per_project(), board.CAT_HOT, col.time_params),
                         "/data?t=tblC&cat=hot")                 # 没填：不带时间

    def test_copy_numbers_say_which_group_and_which_dates(self):
        lines = board.board_tsv(build(), Settings()).splitlines()
        self.assertEqual(lines[0], "项目状态\t进行中\t进行中\t已结束")
        self.assertEqual(lines[1], "各项目执行期（没填的不限时间）\t项目B\t项目A\t项目C")
        self.assertEqual(lines[2], "发布时间\t11.1-11.20\t11.13-12.8\t不限时间")
        # 没存执行期：全是已结束、不限时间
        plain = board.board_tsv(build(periods={}), Settings()).splitlines()
        self.assertEqual(plain[:2], ["项目状态\t已结束\t已结束\t已结束", "不限时间\t项目B\t项目A\t项目C"])

    def test_csv_rows_carry_their_column_dates(self):
        text = board.board_csv(build(), Settings())
        self.assertIn("11.1-11.20,爆贴", text)
        self.assertIn("11.13-12.8,大爆", text)

    def test_json(self):
        data = board.board_json(build(), Settings())
        self.assertEqual((data["per_project"], data["unset_all"], data["range"]),
                         (True, True, "各项目执行期（没填的不限时间）"))
        self.assertEqual(data["periods"], {"tblA": {"from": "2026-11-13", "to": "2026-12-08"},
                                           "tblB": {"from": "2026-11-01", "to": "2026-11-20"}})
        cols = {c["table_id"]: c for c in data["columns"]}
        self.assertEqual((cols["tblB"]["group"], cols["tblB"]["range"], cols["tblB"]["own_period"]),
                         ("current", "11.1-11.20", True))
        self.assertEqual((cols["tblC"]["group"], cols["tblC"]["range"], cols["tblC"]["own_period"]),
                         ("ended", "不限时间", False))
        self.assertEqual(cols["tblC"]["period"], {"from": "", "to": ""})


# ---------------------------------------------------------------- 页面

class TestPage(unittest.TestCase):
    def test_group_header_and_each_columns_dates(self):
        html = page(build())
        self.assertIn("<tr class=bd-group><th class=corner></th>"
                      "<th scope=colgroup colspan=2>进行中（2 个项目）</th>"
                      "<th scope=colgroup colspan=1 class=ended-first>已结束（1 个项目）</th></tr>", html)
        self.assertIn("<th scope=col>项目A<span class=rng>11.13-12.8</span></th>", html)
        self.assertIn("<th scope=col>项目B<span class=rng>11.1-11.20</span></th>", html)
        self.assertIn("<th scope=col class='ended-first ended'>项目C<span class=rng>不限时间</span></th>", html)
        # 已结束那一列每一格左边都有那道线
        self.assertIn("<td class=ended-first><a href='/data?t=tblC'", html)
        self.assertIn("<td class='ended-first zero'>0</td>", html)
        self.assertIn("各项目执行期（没填的不限时间）", visible_text(html))

    def test_no_group_row_when_nothing_ended(self):
        html = page(build(periods={**PERIODS, "tblC": board.Period("2026-11-01", "")})).split("</style>")[1]
        self.assertNotIn("bd-group", html)
        self.assertNotIn("ended-first", html)

    def test_all_ended_has_a_header_but_no_divider(self):
        html = page(build(periods={})).split("</style>")[1]
        self.assertIn("<th scope=colgroup colspan=3>已结束（3 个项目）</th>", html)
        self.assertNotIn("ended-first", html)

    def test_shared_range_has_no_per_column_dates(self):
        html = page(build(board.parse_board_query({"days": ["all"]})[0]))
        self.assertNotIn("class=rng", html)
        self.assertIn("bd-group", html)                           # 分组照分
        self.assertIn("<a class=act href='/board'>按各项目执行期</a>", html)

    def test_form_default_is_per_project(self):
        html = page(build())
        self.assertIn("<option value='' selected>各项目执行期（默认）</option>", html)
        self.assertNotIn(">按各项目执行期</a>", html)
        self.assertIn("href='/board.csv'", html)

    def test_editor_when_connected(self):
        html = page(build(), editable=True, csrf="tok", periods_base=1234)
        self.assertIn('<body data-csrf="tok">', html)
        self.assertIn("<form id=bdPeriods data-base='1234'>", html)
        self.assertIn("设置各项目执行期（2 个项目填了）", html)
        self.assertIn("<tr data-table='tblA'><th scope=row>项目A</th>"
                      "<td><input type=date data-k=from value='2026-11-13' data-orig='2026-11-13' "
                      "aria-label='项目A 开始'></td>", html)
        rows = {t: html.split(f"<tr data-table='{t}'>")[1].split("</tr>")[0] for t in ("tblA", "tblB", "tblC")}
        self.assertIn("<td class=st>进行中</td>", rows["tblA"])
        self.assertIn("<td class=st>进行中</td>", rows["tblB"])     # 结束日期过了也是
        self.assertIn("<td class=st>没填（已结束）</td>", rows["tblC"])
        self.assertIn("value='' data-orig=''", rows["tblC"])
        # 没存过：base 空着（脚本发 null）
        self.assertIn("<form id=bdPeriods data-base=''>", page(build(periods={}), editable=True, csrf="t"))

    def test_project_names_are_escaped_in_the_editor(self):
        ov = overview(project([row("x", 1)], label="<b>坏名字</b>", table_id="tblX"))
        html = page(board.build(ov, Settings(), per_project(), now_ms=NOW_MS), editable=True, csrf="t")
        self.assertNotIn("<b>坏名字</b>", html)
        self.assertIn("&lt;b&gt;坏名字&lt;/b&gt; 开始", html)

    def test_not_connected_or_unreadable(self):
        html = page(build())
        self.assertIn('<body data-csrf="">', html)
        self.assertNotIn("<form id=bdPeriods", html)
        self.assertIn("面板没接上登记表，执行期存不了", html)
        html = page(build(periods={}), editable=True, csrf="t", periods_error="读执行期设置失败：boom")
        self.assertNotIn("<form id=bdPeriods", html)
        self.assertIn("读执行期设置失败：boom。看板先按「都没填」摆", html)


@unittest.skipUnless(shutil.which("node"), "没装 node")
class TestScript(unittest.TestCase):
    """真跑一遍 _BOARD_SCRIPT 里存执行期那一段：只发改了的行，带 base 和 CSRF 头。"""

    PROGRAM = r"""
    function el(props){ var o = {dataset: {}, listeners: {}, textContent: "", disabled: false};
      for (var k in props) o[k] = props[k];
      o.addEventListener = function(t, f){ o.listeners[t] = f; }; return o; }
    function input(value, orig){ return el({value: value, dataset: {orig: orig}}); }
    function tr(table, from, to){ var r = el({dataset: {table: table}});
      r.querySelector = function(sel){ return sel.indexOf("from") >= 0 ? from : to; }; return r; }
    var rows = ROWS;
    var say = el({}), btn = el({});
    var form = el({dataset: {base: BASE}});
    form.querySelectorAll = function(){ return rows; };
    form.querySelector = function(){ return btn; };
    var calls = [], reloaded = false;
    var document = {documentElement: {dataset: {}}, body: {dataset: {csrf: "tok"}},
      getElementById: function(id){ return id === "bdPeriods" ? form : id === "bdPeriodsSay" ? say : null; },
      querySelectorAll: function(){ return []; }};
    var localStorage = {getItem: function(){ return null; }};
    var location = {reload: function(){ reloaded = true; }};
    function fetch(url, opts){ calls.push({url: url, opts: opts});
      return Promise.resolve({ok: STATUS === 200, json: function(){ return Promise.resolve(REPLY); }}); }
    SCRIPT
    form.listeners.submit({preventDefault: function(){}});
    setTimeout(function(){
      console.log(JSON.stringify({calls: calls.map(function(c){ return {url: c.url, method: c.opts.method,
        token: c.opts.headers["X-Panel-Token"], body: JSON.parse(c.opts.body)}; }),
        say: say.textContent, reloaded: reloaded, disabled: btn.disabled}));
    }, 0);
    """

    def run_script(self, rows, *, base="1234", status=200, reply=None):
        program = (self.PROGRAM.replace("ROWS", rows).replace("BASE", json.dumps(base))
                   .replace("STATUS", str(status)).replace("REPLY", json.dumps(reply or {}))
                   .replace("SCRIPT", panel_view._BOARD_SCRIPT))
        out = subprocess.run([shutil.which("node"), "-e", program], capture_output=True, text=True, check=True)
        return json.loads(out.stdout)

    def test_sends_only_changed_rows(self):
        got = self.run_script("[tr('tblA', input('2026-11-13', '2026-11-13'), input('2026-12-31', '2026-12-08')),"
                              " tr('tblB', input('', '2026-11-01'), input('', '2026-11-20')),"
                              " tr('tblC', input('', ''), input('', ''))]")
        self.assertEqual(got["calls"], [{"url": "/api/board/periods", "method": "POST", "token": "tok", "body": {
            "base": 1234, "periods": {"tblA": {"from": "2026-11-13", "to": "2026-12-31"},
                                      "tblB": {"from": "", "to": ""}}}}])
        self.assertTrue(got["reloaded"])

    def test_nothing_changed_sends_nothing(self):
        got = self.run_script("[tr('tblA', input('2026-11-13', '2026-11-13'), input('', ''))]")
        self.assertEqual((got["calls"], got["say"]), ([], "没改动。"))

    def test_never_saved_sends_null_base_and_shows_errors(self):
        got = self.run_script("[tr('tblA', input('2026-11-13', ''), input('', ''))]", base="", status=409,
                              reply={"error": "执行期刚被别人改过，刷新这一页再改"})
        self.assertIsNone(got["calls"][0]["body"]["base"])
        self.assertEqual((got["say"], got["reloaded"], got["disabled"]),
                         ("执行期刚被别人改过，刷新这一页再改", False, False))


# ---------------------------------------------------------------- 路由

class FakeHolder:
    """「面板设置」那一格的替身：走真的 save_value，只是不写飞书。"""

    enabled = True

    def __init__(self):
        self.value = {}
        self.saves = 0
        self.error = ""

    def raw(self):
        return (self.value, "") if not self.error else ({}, self.error)

    def save(self, payload, ov):
        known = {p.table_id: p.label for p in ov.projects}
        self.value = board.save_value(self.value, payload, known, 1000 + self.saves)
        self.saves += 1
        return self.value


class TestRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        quiet = mock.patch.object(panel.PanelHandler, "log_message", lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)
        frozen = mock.patch.object(panel, "datetime", FrozenDatetime)
        frozen.start()
        cls.addClassCleanup(frozen.stop)
        cls.table = SpyTable([
            rec("r1", xhs(1), tags=["爆贴"], persona="S-1001"),
            # 40 天前发的：默认的最近 30 天里没有，执行期往前放就有
            rec("r4", xhs(4), persona="S-1004", days=40),
        ])
        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0, cache_seconds=999)
        cls.cache = panel.Cache(lambda: panel.collect([("项目A", cls.table)], Settings(), {}, now=NOW), ttl=999)
        cls.cache.refresh()
        cls.holder = FakeHolder()
        cls.server = panel.build_server(cls.config, cls.cache, settings=Settings(),
                                        board_periods=cls.holder, host="localhost")
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.cache.stop()

    def setUp(self):
        self.holder.value, self.holder.error = {}, ""

    def _call(self, path, *, data=None, headers=None):
        request = urllib.request.Request(f"http://localhost:{self.port}{path}", data=data, headers=headers or {})
        try:
            resp = urllib.request.urlopen(request, timeout=5)
            return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")

    def _auth(self):
        opener = urllib.request.build_opener(type("NoRedirect", (urllib.request.HTTPRedirectHandler,),
                                                  {"redirect_request": lambda self, *a, **k: None}))
        try:
            opener.open(urllib.request.Request(f"http://localhost:{self.port}/login",
                                               data=b"password=" + GOOD_PASSWORD.encode()), timeout=5)
        except urllib.error.HTTPError as exc:
            cookie = exc.headers.get("Set-Cookie") or ""
        token = cookie.split("=", 1)[1].split(";")[0]
        auth = {"Cookie": f"{panel.COOKIE_NAME}={token}"}
        return auth, {**auth, panel.CSRF_HEADER: panel.csrf_token(self.config, token),
                      "Content-Type": "application/json"}

    def _table_id(self):
        overview, _err, _at = self.cache.view()
        return overview.projects[0].table_id

    def test_page_carries_the_token_and_the_editor(self):
        auth, csrf = self._auth()
        status, body = self._call("/board", headers=auth)
        self.assertEqual(status, 200)
        self.assertIn(f'<body data-csrf="{csrf[panel.CSRF_HEADER]}">', body)
        self.assertIn("<form id=bdPeriods data-base=''>", body)

    def test_save_then_the_board_uses_it(self):
        auth, csrf = self._auth()
        tid = self._table_id()
        before = json.loads(self._call("/api/board", headers=auth)[1])
        # 没填：已结束、不限时间，r1（3 天前）和 r4（40 天前）都算
        self.assertEqual((before["columns"][0]["group"], before["columns"][0]["range"],
                          before["columns"][0]["cells"]["all"]["count"]), ("ended", "不限时间", 2))
        body = json.dumps({"base": None, "periods": {tid: {"from": "2026-11-01", "to": "2026-12-31"}}}).encode()
        saves = self.holder.saves
        self.assertEqual(self._call("/api/board/periods", data=body, headers=auth)[0], 403)   # 没 CSRF 头
        self.assertEqual(self.holder.saves, saves)
        status, reply = self._call("/api/board/periods", data=body, headers=csrf)
        self.assertEqual(status, 200, reply)
        reply = json.loads(reply)
        self.assertEqual(reply["periods"], {tid: {"from": "2026-11-01", "to": "2026-12-31"}})
        after = json.loads(self._call("/api/board", headers=auth)[1])
        self.assertEqual((after["columns"][0]["group"], after["columns"][0]["range"],
                          after["columns"][0]["cells"]["all"]["count"]), ("current", "11.1-12.31", 1))
        self.assertEqual(after["periods_error"], "")
        page_html = self._call("/board", headers=auth)[1]
        self.assertIn(f"<form id=bdPeriods data-base='{reply['stored_at']}'>", page_html)
        # 拿旧的 base 再存：别人刚改过，拦下
        status, reply = self._call("/api/board/periods", data=body, headers=csrf)
        self.assertEqual(status, 409)
        self.assertIn("刷新", json.loads(reply)["error"])

    def test_bad_requests(self):
        _auth, csrf = self._auth()
        for data, status in ((b"{nope", 400),
                             (json.dumps({"base": None, "periods": {"tblNope": {"from": "2026-11-01"}}}).encode(), 400),
                             (json.dumps({"base": None, "periods": {self._table_id(): {"from": "11/1"}}}).encode(), 400)):
            got, reply = self._call("/api/board/periods", data=data, headers=csrf)
            self.assertEqual(got, status, reply)
            self.assertTrue(json.loads(reply)["error"])
        self.assertEqual(self.holder.value, {})

    def test_needs_login(self):
        self.assertEqual(self._call("/api/board/periods", data=b"{}")[0], 401)

    def test_unreadable_store_still_shows_the_board(self):
        auth, _csrf = self._auth()
        self.holder.error = "读执行期设置失败：boom"
        status, body = self._call("/board", headers=auth)
        self.assertEqual(status, 200)
        self.assertIn("读执行期设置失败：boom", body)
        self.assertNotIn("<form id=bdPeriods", body)
        payload = json.loads(self._call("/api/board", headers=auth)[1])
        self.assertEqual(payload["periods_error"], "读执行期设置失败：boom")

    def test_no_business_table_write_and_no_extra_read(self):
        before = list(self.table.method_calls)
        _auth, csrf = self._auth()
        body = json.dumps({"base": None, "periods": {self._table_id(): {"from": "2026-11-01"}}}).encode()
        self.assertEqual(self._call("/api/board/periods", data=body, headers=csrf)[0], 200)
        self.assertEqual(self.table.method_calls, before, "存执行期不该读或写业务表")


class TestHolder(unittest.TestCase):
    def test_reads_and_saves_through_the_settings_store(self):
        store = mock.Mock()
        store.get_json.return_value = {"at": 3, "periods": {}}
        store.update_json.side_effect = lambda key, change, default: change({"at": 3, "periods": {}})
        projects = mock.Mock(enabled=True)
        projects._store.return_value = store
        holder = panel.BoardPeriods(projects, wall=lambda: 10.0)
        self.assertEqual(holder.raw(), ({"at": 3, "periods": {}}, ""))
        store.get_json.assert_called_once_with(board.KEY, {})
        value = holder.save({"base": 3, "periods": {"tblA": {"from": "2026-11-13"}}},
                            overview(project([], label="项目A")))
        self.assertEqual(value, {"at": 10000, "periods": {"tblA": {"from": "2026-11-13", "to": ""}}})
        self.assertEqual(store.update_json.call_args[0][0], "board.periods")

    def test_unreadable_store_does_not_break_the_page(self):
        projects = mock.Mock(enabled=True)
        projects._store.return_value.get_json.side_effect = feishu.FeishuError(1, "boom")
        raw, error = panel.BoardPeriods(projects).raw()
        self.assertEqual(raw, {})
        self.assertIn("boom", error)

    def test_no_registry_no_saving(self):
        projects = mock.Mock(enabled=False)
        projects.why_disabled.return_value = "没配登记表"
        holder = panel.BoardPeriods(projects)
        self.assertFalse(holder.enabled)
        self.assertEqual(holder.raw(), ({}, "没配登记表"))
        with self.assertRaises(PermissionError):
            holder.save({"base": None, "periods": {}}, overview())

    def test_settings_key_is_documented(self):
        from xhsearch import panel_settings
        doc = panel_settings.__doc__
        self.assertIn("`board.periods`", doc)
        self.assertIn("cron 从不读它", doc[doc.index("`board.periods`"):][:400])


if __name__ == "__main__":
    unittest.main()
