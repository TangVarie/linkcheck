"""运营面板（/ops，2026-12-12 加）：表单校验的纯函数（ops.check_* / parse_*）、写表和上传的处理（ops.Ops，
假飞书 + 假写作台）、页面（ops_view.page）、页面脚本（真跑一遍 node）。

全部离线。表里的字、项目名都是编的（DEMO / DEMO2、「示例节点一」这种）。HTTP 那一层（登录、CSRF、请求体上限、
302）在 tests/test_ops_panel.py，写作台客户端在 tests/test_ops_desk.py。
"""

from tests import run_node_program
import base64
import dataclasses
import json
import re
import shutil
import subprocess
import unicodedata
import unittest
from datetime import date, datetime

from xhsearch import feishu, manual_numbers as mn, ops, ops_ai, ops_desk, ops_view, panel_view, period_check, period_view
from xhsearch import project_notes as pn

TODAY = date(2026, 12, 11)
NOW_MS = int(datetime(2026, 12, 11, 12, 0, tzinfo=period_check.BEIJING).timestamp() * 1000)
LABELS = ["DEMO_phase1", "DEMO_phase2", "DEMO2-a"]
CODES = ["DEMO", "DEMO2"]
LOC = {"app_token": "bascnDEMO1", "table_id": "tblNOTES",
       "url": "https://demo.example.cn/base/bascnDEMO1?table=tblNOTES", "at": 1}
TMP_URL = ("https://open.feishu.cn/open-apis/drive/v1/medias/batch_get_tmp_download_url"
           "?file_tokens=boxOLD1&extra=%7B%22from%22%3A%22feishu%22%7D")
DOWNLOAD = "https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=DEMO"


def row(rid, day, code, kind, text, target="", link="", files=()):
    return {"record_id": rid, "日期": day, "项目代号": code, "类别": kind, "内容": text, "目标": target,
            "链接": link, "附件": tuple(files)}


def snap(rows=(), *, state="ready", files_missing=False, missing=(), error=""):
    return mn.NotesSnapshot(state=state, location=None if state == "missing" else dict(LOC), rows=tuple(rows),
                            read_at=1796600000.0, error=error, row_count=len(rows), missing=tuple(missing),
                            files_missing=files_missing)


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


ROWS = [
    row("recN1", "2026-12-13", "DEMO", "节点", "示例节点一"),
    row("recN2", "2026-12-08", "DEMO", "节点", "示例节点二"),
    row("recN3", "2026-12-30", "DEMO", "节点", "示例节点三"),
    row("recM1", "2026-12-31", "DEMO", "指标", "爆贴", target="10篇"),
    row("recF1", "2026-12-10", "DEMO", "方向", "主推示例方向甲",
        files=[pn.Attachment("周会纪要.docx", "boxOLD1", TMP_URL)]),
    row("recK1", "2026-12-09", "DEMO", "知识", "资料.pdf", files=[pn.Attachment("资料.pdf", "boxOLD2")]),
    row("recK2", "2026-12-07", "DEMO", "知识", "只有说明没有文件"),
    row("recD1", "2026-12-11", "DEMO", "发现", "同方向两篇爆了", link="https://demo.example.cn/post"),
    row("recX1", "2026-12-11", "DEMO2", "指标", "篇数"),           # 指标没写目标：读不懂
]


# ---------------------------------------------------------------- 假的飞书、写作台、Feed


class FakeStore:
    """「面板设置」那张表里 ops.desk_codes 那一格（get_json / update_json，和 SettingsStore 一个样子）。"""

    def __init__(self, value=None):
        self.value = value               # 那一格的 JSON；None = 没有这一行
        self.reads, self.writes = [], []
        self.fail = None

    def get_json(self, key, default):
        self.reads.append(key)
        if self.fail is not None:
            raise self.fail
        return default if self.value is None else json.loads(json.dumps(self.value))

    def update_json(self, key, change, default):
        if self.fail is not None:
            raise self.fail
        current = default if self.value is None else json.loads(json.dumps(self.value))
        self.value = change(current)
        self.writes.append((key, json.dumps(self.value, ensure_ascii=False)))
        return self.value


class FakeFeed:
    def __init__(self, snapshot, base=True, settings=None):
        self.snapshot = snapshot
        self.reloads = []
        self.base = base
        self.settings = settings if settings is not None else FakeStore()
        # 写完重读没成（和 Feed.notes_reload 一样：留着上一份、只记类名）；None = 重读成了。
        self.reload_error = None

    def store(self):
        return self.settings

    def notes_view(self):
        return self.snapshot

    def view(self):
        loc = {"app_token": "bascnDEMO1", "table_id": "tblIDX1", "url": "https://demo.example.cn/x"}
        return mn.Snapshot(state="ready", location=loc if self.base else None)

    def notes_reload(self, *, files=False):
        self.reloads.append(files)
        if self.reload_error is not None:
            self.snapshot = dataclasses.replace(self.snapshot, error=self.reload_error)


class FakeTable:
    table_id = "tblNOTES"

    def __init__(self):
        self.created, self.updated, self.deleted, self.uploads = [], [], [], []
        self.fields_added, self.downloads, self.urls = [], [], []
        self.fail = {}
        self.meta = {name: {"type": 1} for name in pn.COLUMNS}
        self.files = {"boxOLD1": b"# old direction\n", "boxOLD2": b"%PDF-demo"}
        self.download_ok = None          # 只有带这个 extra 才下得下来；None = 都行
        self.url = DOWNLOAD

    def _maybe_fail(self, name):
        if name in self.fail:
            raise self.fail[name]

    def batch_create(self, records, *, client_token):
        self._maybe_fail("batch_create")
        assert client_token
        self.created.append(records)
        return ["recNEW"]

    def batch_update(self, updates):
        self._maybe_fail("batch_update")
        self.updated.append(updates)
        return len(updates)

    def delete_record(self, rid):
        self._maybe_fail("delete_record")
        self.deleted.append(rid)

    def upload_media(self, name, data):
        self._maybe_fail("upload_media")
        self.uploads.append((name, data))
        return "boxNEW1"

    def fields_meta(self):
        return self.meta

    def fields_meta_raw(self):
        return {name: {"field_name": name, "field_id": "fldFILES" if name == "附件" else f"fld{i}"}
                for i, name in enumerate(self.meta)}

    def create_field(self, body):
        self._maybe_fail("create_field")
        self.fields_added.append(body)
        return "fldNEW"

    def media_extra(self, field_id, record_id, file_token):
        return feishu.Bitable.media_extra(self, field_id, record_id, file_token)

    def download_media(self, token, extra="", *, limit):
        self.downloads.append((token, extra))
        self._maybe_fail("download_media")
        if self.download_ok is not None and extra != self.download_ok:
            raise feishu.FeishuError(91403, "Forbidden")
        return self.files[token]

    def media_download_url(self, token, extra=""):
        self.urls.append((token, extra))
        self._maybe_fail("media_download_url")
        return self.url


class FakeWorkspace:
    def __init__(self, table):
        self.t = table
        self.asked = []

    def table(self, app_token, table_id):
        self.asked.append((app_token, table_id))
        return self.t


DESK_CODES = [ops_desk.DeskCode("DEMO", ("DEMO_示例项目",)), ops_desk.DeskCode("DEMO2", ("DEMO2_示例",))]


class FakeDesk:
    def __init__(self, result=None, codes=DESK_CODES):
        self.calls = []
        self.asked = []                  # status 问过哪几个写作台代号
        self.code_reads = []             # codes 读过几次（fresh 没有）
        self.listed = codes
        self.result = result or ops_desk.Submitted(ops_desk.QUEUED, "已交给后台：1 个写作台项目，几分钟后整理好", 200)

    def submit(self, *args):
        self.calls.append(args)
        return self.result

    def status(self, code):
        self.asked.append(code)
        return ops_desk.DeskStatus(ok=True, in_brief=False, projects=())

    def codes(self, *, fresh=False):
        self.code_reads.append(fresh)
        return None if self.listed is None else list(self.listed)


class OpsCase(unittest.TestCase):
    def make(self, rows=ROWS, *, desk="default", **snap_kw):
        self.table = FakeTable()
        self.workspace = FakeWorkspace(self.table)
        self.feed = FakeFeed(snap(rows, **snap_kw))
        self.desk = FakeDesk() if desk == "default" else desk
        self.logs = []
        self.ops = ops.Ops(self.feed, lambda: self.workspace, self.desk, log=self.logs.append)
        return self.ops

    def act(self, action, payload, labels=LABELS):
        return self.ops.act(action, payload, labels=labels, closed=[], now_ms=NOW_MS)


# ---------------------------------------------------------------- 校验（纯函数）


class TestChecks(unittest.TestCase):
    def test_desk_words(self):
        """写作台回的原话照说，只把「后台」换成页面上叫的「写作台」（12-12 排期第 10 行）。"""
        self.assertEqual(ops.desk_words("已交给后台：1 个写作台项目，几分钟后整理好"),
                         "已交给写作台：1 个写作台项目，几分钟后整理好")
        self.assertEqual(ops.desk_words("1 个写作台项目交给了后台，1 个没存上"), "1 个写作台项目交上去了，1 个没存上")
        self.assertEqual(ops.desk_words("后台 AI 正在整理"), "写作台正在整理")
        self.assertEqual(ops.desk_words("存好了"), "存好了")
        self.assertEqual(ops.desk_words(""), "")

    def test_day_forms(self):
        for text in ("2026-12-20", "2026/12/20", "2026年12月20日", "20261220", "12-20", "12月20日", "２０２６-１２-２０"):
            with self.subTest(text=text):
                self.assertEqual(ops.check_day(text, TODAY, pn.NODE), date(2026, 12, 20))

    def test_day_without_year_for_logged_kinds_is_today_or_before(self):
        self.assertEqual(ops.check_day("12-20", TODAY, pn.DIRECTION), date(2025, 12, 20))
        self.assertEqual(ops.check_day("12-11", TODAY, pn.FINDING), TODAY)

    def test_day_unreadable(self):
        for text in ("", "   ", "明天", "2026-02-30", "1" * 30, None, 20261220):
            with self.subTest(text=text), self.assertRaises(ops.Invalid):
                ops.check_day(text, TODAY, pn.NODE)

    def test_kind(self):
        self.assertEqual(ops.check_kind("节点", ops.ADD_KINDS), "节点")
        for bad in ("方向", "知识", "", "其他", None):
            with self.subTest(kind=bad), self.assertRaises(ops.Invalid):
                ops.check_kind(bad, ops.ADD_KINDS)
        self.assertEqual(ops.check_kind("知识", ops.FILE_KINDS), "知识")
        with self.assertRaises(ops.Invalid):
            ops.check_kind("节点", ops.FILE_KINDS)

    def test_code_must_be_on_the_panel(self):
        self.assertEqual(ops.check_code(" demo ", CODES), "DEMO")
        self.assertEqual(ops.check_code("ＤＥＭＯ２", CODES), "DEMO2")
        with self.assertRaises(ops.Invalid) as ctx:
            ops.check_code("DEMO3", CODES)
        self.assertIn("面板上没有", str(ctx.exception))
        with self.assertRaises(ops.Invalid):
            ops.check_code("", CODES)

    def test_closed_codes_are_not_offered(self):
        self.assertEqual(ops.codes_on_panel(LABELS), ["DEMO", "DEMO2"])
        self.assertEqual(ops.codes_on_panel([]), [])

    def test_target(self):
        # 12-11 晚起照人写的存：一个数、范围、「180 以上」、读不出数的都收（读不出数的进度自己核）。
        for good in ("10", "10篇", "1,200", "1.2万", " 2.5 ", "180-200", "180 以上", "进入搜索前三", "十篇",
                     "10-12", "约10", "1" * ops.MAX_TARGET):
            with self.subTest(target=good):
                self.assertEqual(ops.check_target(good), good.strip())
        with self.assertRaises(ops.Invalid) as ctx:
            ops.check_target("")
        self.assertEqual(str(ctx.exception), pn.REASONS["target_empty"])
        for bad in ("   ", None, 10):
            with self.subTest(target=bad), self.assertRaises(ops.Invalid):
                ops.check_target(bad)
        with self.assertRaises(ops.Invalid) as ctx:
            ops.check_target("1" * (ops.MAX_TARGET + 1))
        self.assertEqual(str(ctx.exception), f"目标最多 {ops.MAX_TARGET} 个字，现在 {ops.MAX_TARGET + 1} 个")

    def test_text_limits(self):
        self.assertEqual(ops.check_text(" 示例 ", 200, "事项"), "示例")
        with self.assertRaises(ops.Invalid):
            ops.check_text("", 200, "事项")
        self.assertEqual(ops.check_text("", 100, "一句话说明", required=False), "")
        self.assertEqual(len(ops.check_text("字" * 200, 200, "事项")), 200)
        with self.assertRaises(ops.Invalid) as ctx:
            ops.check_text("字" * 201, 200, "事项")
        self.assertIn("最多 200 个字", str(ctx.exception))

    def test_link(self):
        self.assertEqual(ops.check_link(""), "")
        self.assertEqual(ops.check_link("https://demo.example.cn/a"), "https://demo.example.cn/a")
        for bad in ("javascript:alert(1)", "demo.example.cn", "ftp://demo.example.cn/x", "https://" + "a" * 1000):
            with self.subTest(link=bad), self.assertRaises(ops.Invalid):
                ops.check_link(bad)

    def test_filename_and_extension(self):
        self.assertEqual(ops.check_filename("C:\\fakepath\\周会纪要.docx"), "周会纪要.docx")
        self.assertEqual(ops.check_filename("资料.PDF"), "资料.PDF")
        for name in ("a.md", "a.txt", "a.pdf", "a.docx"):
            self.assertEqual(ops.check_filename(name), name)
        for bad in ("a.doc", "a.exe", "a.md.html", "", "a\n.md", "字" * 130 + ".md"):
            with self.subTest(name=bad), self.assertRaises(ops.Invalid):
                ops.check_filename(bad)

    def test_file_size_boundary_is_ten_megabytes(self):
        exactly = b"x" * ops.MAX_FILE_BYTES
        self.assertEqual(len(ops.check_file(b64(exactly))), ops.MAX_FILE_BYTES)
        with self.assertRaises(ops.Invalid) as ctx:
            ops.check_file(b64(exactly + b"x"))
        self.assertIn("10 MB", str(ctx.exception))

    def test_file_must_be_base64_and_not_empty(self):
        for bad in ("", "不是base64", "@@@@", None):
            with self.subTest(raw=bad), self.assertRaises(ops.Invalid):
                ops.check_file(bad)


class TestParse(unittest.TestCase):
    def test_add_node(self):
        fields = ops.parse_add({"kind": "节点", "code": "demo", "day": "12-20", "text": " 示例节点一 "}, CODES, TODAY)
        self.assertEqual(fields, {"日期": "2026-12-20", "项目代号": "DEMO", "类别": "节点", "内容": "示例节点一"})

    def test_add_metric_needs_a_target(self):
        with self.assertRaises(ops.Invalid) as ctx:
            ops.parse_add({"kind": "指标", "code": "DEMO", "day": "2026-12-31", "text": "爆贴"}, CODES, TODAY)
        self.assertEqual(str(ctx.exception), pn.REASONS["target_empty"])
        fields = ops.parse_add({"kind": "指标", "code": "DEMO", "day": "2026-12-31", "text": "爆贴",
                                "target": "10篇"}, CODES, TODAY)
        self.assertEqual(fields["目标"], "10篇")

    def test_add_finding_with_link(self):
        fields = ops.parse_add({"kind": "发现", "code": "DEMO2", "day": "2026-12-11", "text": "示例",
                                "link": "https://demo.example.cn/p"}, CODES, TODAY)
        self.assertEqual(fields["链接"], "https://demo.example.cn/p")
        self.assertNotIn("链接", ops.parse_add({"kind": "发现", "code": "DEMO2", "day": "2026-12-11",
                                                "text": "示例"}, CODES, TODAY))

    def test_add_refuses_files_kinds_and_unknown_codes(self):
        with self.assertRaises(ops.Invalid):
            ops.parse_add({"kind": "方向", "code": "DEMO", "day": "2026-12-11", "text": "x"}, CODES, TODAY)
        with self.assertRaises(ops.Invalid):
            ops.parse_add({"kind": "节点", "code": "OTHER", "day": "2026-12-11", "text": "x"}, CODES, TODAY)

    def test_edit_only_touches_the_allowed_fields(self):
        payload = {"day": "2026-12-20", "text": "新说明", "target": "20", "link": "https://demo.example.cn"}
        self.assertEqual(ops.parse_edit(payload, "方向", TODAY), {"日期": "2026-12-20", "内容": "新说明"})
        self.assertEqual(ops.parse_edit(payload, "节点", TODAY), {"日期": "2026-12-20", "内容": "新说明"})
        self.assertEqual(ops.parse_edit(payload, "指标", TODAY), {"日期": "2026-12-20", "内容": "新说明", "目标": "20"})
        with self.assertRaises(ops.Invalid):
            ops.parse_edit(payload, "发现", TODAY)
        with self.assertRaises(ops.Invalid):
            ops.parse_edit({"day": "2026-12-20", "text": ""}, "方向", TODAY)
        self.assertEqual(ops.parse_edit({"day": "2026-12-20", "text": ""}, "知识", TODAY)["内容"], "")

    def base(self, **extra):
        payload = {"kind": "方向", "code": "DEMO", "day": "2026-12-11", "note": "一句话"}
        payload.update(extra)
        return payload

    def test_upload_file(self):
        up = ops.parse_upload(self.base(filename="周会纪要.docx", content_b64=b64(b"PK-demo")), CODES, TODAY)
        self.assertEqual((up.code, up.kind, up.day, up.note, up.filename, up.data),
                         ("DEMO", "方向", TODAY, "一句话", "周会纪要.docx", b"PK-demo"))

    def test_upload_paste_becomes_a_markdown_file(self):
        up = ops.parse_upload(self.base(day="2026-12-10", paste="  第一行\n第二行  "), CODES, TODAY)
        self.assertEqual(up.filename, "粘贴-2026-12-10.md")
        self.assertEqual(up.data, "第一行\n第二行".encode("utf-8"))

    def test_upload_file_or_paste_not_both_not_neither(self):
        with self.assertRaises(ops.Invalid) as ctx:
            ops.parse_upload(self.base(filename="a.md", content_b64=b64(b"x"), paste="y"), CODES, TODAY)
        self.assertIn("二选一", str(ctx.exception))
        with self.assertRaises(ops.Invalid):
            ops.parse_upload(self.base(paste="   "), CODES, TODAY)

    def test_upload_direction_needs_a_note_knowledge_does_not(self):
        with self.assertRaises(ops.Invalid) as ctx:
            ops.parse_upload(self.base(note="", paste="x"), CODES, TODAY)
        self.assertIn("一句话说明空着", str(ctx.exception))
        up = ops.parse_upload(self.base(kind="知识", note="", paste="x"), CODES, TODAY)
        self.assertEqual(up.note, "")

    def test_upload_note_is_at_most_a_hundred_characters(self):
        self.assertEqual(len(ops.parse_upload(self.base(note="字" * 100, paste="x"), CODES, TODAY).note), 100)
        with self.assertRaises(ops.Invalid):
            ops.parse_upload(self.base(note="字" * 101, paste="x"), CODES, TODAY)

    def test_upload_bad_extension_and_size(self):
        with self.assertRaises(ops.Invalid):
            ops.parse_upload(self.base(filename="a.exe", content_b64=b64(b"x")), CODES, TODAY)
        with self.assertRaises(ops.Invalid):
            ops.parse_upload(self.base(filename="a.md", content_b64=b64(b"x" * (ops.MAX_FILE_BYTES + 1))),
                             CODES, TODAY)
        with self.assertRaises(ops.Invalid) as ctx:
            ops.parse_upload(self.base(paste="字" * (ops.MAX_PASTE_CHARS + 1)), CODES, TODAY)
        self.assertIn("4 万字", str(ctx.exception))

    def test_record_id(self):
        self.assertEqual(ops.record_id({"record_id": "recN1"}), "recN1")
        for bad in ("", "rec/../x", "rec 1", "记录", 5):
            with self.subTest(rid=bad), self.assertRaises(ops.Invalid):
                ops.record_id({"record_id": bad})

    def test_safe_download_url(self):
        self.assertEqual(ops.safe_download_url(DOWNLOAD), DOWNLOAD)
        for bad in ("http://x.feishu.cn/a", "https://evil.example.com/a", "https://x.feishu.cn/a\r\nSet-Cookie: x",
                    "https://user@x.feishu.cn/a", "https://feishu.cn.evil.example/a", "", None):
            with self.subTest(url=bad):
                self.assertEqual(ops.safe_download_url(bad), "")


# ---------------------------------------------------------------- 写表、上传


class TestWrites(OpsCase):
    def test_add_writes_one_row_and_reloads(self):
        self.make()
        result = self.act("add", {"kind": "节点", "code": "DEMO2", "day": "2026-12-20", "text": "示例节点"})
        self.assertEqual(result["ok"], True)
        self.assertEqual(self.table.created, [[{"fields": {"日期": "2026-12-20", "项目代号": "DEMO2", "类别": "节点",
                                                            "内容": "示例节点"}}]])
        self.assertEqual(self.workspace.asked, [("bascnDEMO1", "tblNOTES")])
        self.assertEqual(self.feed.reloads, [False])

    def test_add_needs_the_table_and_the_projects(self):
        self.make(state="missing")
        with self.assertRaises(ops.Invalid) as ctx:
            self.act("add", {"kind": "节点", "code": "DEMO", "day": "2026-12-20", "text": "x"})
        self.assertEqual(str(ctx.exception), ops.NO_TABLE)
        self.make(state="loading")
        with self.assertRaises(ops.Invalid):
            self.act("add", {"kind": "节点", "code": "DEMO", "day": "2026-12-20", "text": "x"})
        self.make()
        with self.assertRaises(ops.Invalid) as ctx:
            self.act("add", {"kind": "节点", "code": "DEMO", "day": "2026-12-20", "text": "x"}, labels=[])
        self.assertEqual(str(ctx.exception), ops.NO_PROJECTS)
        self.assertEqual(self.table.created, [])

    def test_partial_after_reload_failed_keeps_the_page_and_says_so(self):
        """写进表了、写完重读没成：局部回包不拿写之前那份画表格 / 项目头（刚加的行不出现、删掉的又回来），
        回执后面接 NOTES_STALE、留着不淡出；重读成了照旧回表格。"""
        def partial(action, payload):
            return self.ops.act(action, payload, labels=LABELS, closed=[], now_ms=NOW_MS, partial=True)

        self.make()
        ok = partial("add", {"kind": "节点", "code": "DEMO", "day": "2026-12-20", "text": "示例节点"})
        self.assertEqual(ok["message"], "记下了")
        self.assertIn("node", ok["regions"]["rows"])
        self.assertNotIn("stale", ok["regions"])
        self.assertNotIn("stay", ok)

        self.make()
        self.feed.reload_error = "TimeoutError"
        cases = [
            ("add", {"kind": "节点", "code": "DEMO", "day": "2026-12-20", "text": "示例节点"}, "记下了"),
            ("edit", {"record_id": "recN1", "day": "2026-12-14", "text": "改过的节点"}, "改好了"),
            ("delete", {"record_id": "recF1"}, "删了"),
        ]
        for action, payload, said in cases:
            with self.subTest(action=action):
                got = partial(action, payload)
                self.assertTrue(got["ok"])
                self.assertEqual(got["message"], said + ops.NOTES_STALE)
                self.assertTrue(got["stay"])
                self.assertTrue(got["regions"]["stale"])
                self.assertNotIn("rows", got["regions"])
                self.assertNotIn("head", got["regions"])
                self.assertEqual(got["regions"]["code"], "DEMO")
        got = partial("upload", {"kind": "方向", "code": "DEMO", "day": "2026-12-11", "note": "示例说明",
                                 "filename": "示例.md", "content_b64": b64(b"# demo")})
        self.assertTrue(got["message"].endswith(ops.NOTES_STALE))
        self.assertTrue(got["stay"] and got["regions"]["stale"])
        self.assertNotIn("rows", got["regions"])
        self.assertNotIn("head", got["regions"])
        self.assertTrue(got["receipt"]["row_saved"])
        many = partial("add_many", {"code": "DEMO", "items": [{"kind": "节点", "day": "2026-12-20", "text": "示例"}]})
        self.assertEqual(many["saved"], 1)
        self.assertTrue(many["message"].endswith(ops.NOTES_STALE))
        self.assertNotIn("rows", many["regions"])
        # 不写「项目要事」表的（对上写作台代号）不看这一份读没读成：项目头照画。
        linked = partial("desk_code", {"code": "DEMO", "desk_code": "DEMO"})
        self.assertNotIn("stale", linked["regions"])
        self.assertIn("head", linked["regions"])
        self.assertNotIn(ops.NOTES_STALE, linked["message"])

    def test_add_feishu_error_is_failed(self):
        self.make()
        self.table.fail["batch_create"] = feishu.FeishuError(1254045, "FieldNameNotFound")
        with self.assertRaises(ops.Failed) as ctx:
            self.act("add", {"kind": "节点", "code": "DEMO", "day": "2026-12-20", "text": "x"})
        self.assertIn("1254045", str(ctx.exception))
        self.assertEqual(self.feed.reloads, [])

    def test_edit_node_and_metric(self):
        self.make()
        self.act("edit", {"record_id": "recN1", "day": "2026-12-14", "text": "改过的节点"})
        self.act("edit", {"record_id": "recM1", "day": "2026-12-31", "text": "爆贴", "target": "12"})
        self.assertEqual(self.table.updated, [
            [{"record_id": "recN1", "fields": {"日期": "2026-12-14", "内容": "改过的节点"}}],
            [{"record_id": "recM1", "fields": {"日期": "2026-12-31", "内容": "爆贴", "目标": "12"}}]])
        with self.assertRaises(ops.Invalid):
            self.act("edit", {"record_id": "recM1", "day": "2026-12-31", "text": "爆贴", "target": ""})
        with self.assertRaises(ops.Invalid):
            self.act("edit", {"record_id": "recM1", "day": "2026-12-31", "text": "爆贴", "target": "字" * 21})
        self.assertEqual(self.feed.reloads, [False, False])
        # 范围、读不出数的目标照原样存（12-11 晚起）。
        self.act("edit", {"record_id": "recM1", "day": "2026-12-31", "text": "爆贴", "target": "180-200"})
        self.act("edit", {"record_id": "recM1", "day": "2026-12-31", "text": "搜索", "target": "进入搜索前三"})
        self.assertEqual([u[0]["fields"]["目标"] for u in self.table.updated[2:]], ["180-200", "进入搜索前三"])

    def test_edit_file_row_only_date_and_note_and_empty_knowledge_note_falls_back_to_the_filename(self):
        self.make()
        self.act("edit", {"record_id": "recK1", "day": "2026-12-09", "text": "", "target": "99"})
        self.assertEqual(self.table.updated, [[{"record_id": "recK1", "fields": {"日期": "2026-12-09",
                                                                                "内容": "资料.pdf"}}]])

    def test_edit_unknown_or_unreadable_row(self):
        self.make()
        for rid in ("recNOPE", "recX1"):
            with self.subTest(rid=rid), self.assertRaises(ops.Invalid) as ctx:
                self.act("edit", {"record_id": rid, "day": "2026-12-14", "text": "x"})
            self.assertEqual(str(ctx.exception), ops.NO_ROW)
        with self.assertRaises(ops.Invalid):
            self.act("edit", {"record_id": "recD1", "day": "2026-12-14", "text": "x"})   # 发现只能加、删

    def test_delete(self):
        self.make()
        self.assertEqual(self.act("delete", {"record_id": "recF1"})["message"], "删了")
        self.assertEqual(self.table.deleted, ["recF1"])
        self.assertEqual(self.feed.reloads, [False])
        with self.assertRaises(ops.Invalid):
            self.act("delete", {"record_id": "recNOPE"})
        self.table.fail["delete_record"] = feishu.FeishuError(1254043, "RecordIdNotFound")
        with self.assertRaises(ops.Failed):
            self.act("delete", {"record_id": "recN1"})

    def test_files_column(self):
        self.make(files_missing=True)
        del self.table.meta["附件"]
        self.assertEqual(self.act("files_column", {})["message"], "补上了")
        self.assertEqual(self.table.fields_added, [{"field_name": "附件", "type": 17}])
        self.assertEqual(self.feed.reloads, [True])
        self.table.meta["附件"] = {"type": 17}
        self.act("files_column", {})
        self.assertEqual(len(self.table.fields_added), 1, "已经有了就不再建")

    def test_unknown_action(self):
        self.make()
        with self.assertRaises(ops.Invalid):
            self.act("drop_table", {})


class TestUpload(OpsCase):
    PAYLOAD = {"kind": "方向", "code": "DEMO", "day": "2026-12-11", "note": "主推示例方向乙",
               "filename": "周会纪要.md", "content_b64": b64("# 示例方向\n正文".encode("utf-8"))}

    def test_ok(self):
        self.make()
        result = self.act("upload", dict(self.PAYLOAD))
        self.assertEqual(result, {"ok": True, "message": "已交给写作台：1 个写作台项目，几分钟后整理好"},
                         "写作台回的原话照说，「后台」换成「写作台」（ops.desk_words）")
        self.assertEqual(self.table.uploads, [("周会纪要.md", "# 示例方向\n正文".encode("utf-8"))])
        self.assertEqual(self.table.created, [[{"fields": {
            "日期": "2026-12-11", "项目代号": "DEMO", "类别": "方向", "内容": "主推示例方向乙",
            "附件": [{"file_token": "boxNEW1"}]}}]])
        self.assertEqual(self.desk.calls, [("DEMO", "方向", "2026-12-11", "主推示例方向乙", "周会纪要.md",
                                            "# 示例方向\n正文".encode("utf-8"))])
        self.assertEqual(self.feed.reloads, [False])

    def test_knowledge_without_a_note_uses_the_filename(self):
        self.make()
        self.act("upload", dict(self.PAYLOAD, kind="知识", note=""))
        self.assertEqual(self.table.created[0][0]["fields"]["内容"], "周会纪要.md")
        self.assertEqual(self.desk.calls[0][3], "", "交给写作台的说明照原样（空的）")

    def test_attachment_fails_but_the_row_is_made_and_the_desk_still_gets_the_file(self):
        self.make()
        self.table.fail["upload_media"] = feishu.FeishuError(1061002, "params error")
        result = self.act("upload", dict(self.PAYLOAD))
        self.assertNotIn("附件", self.table.created[0][0]["fields"])
        self.assertEqual(len(self.desk.calls), 1)
        self.assertIn(ops.FILE_NOT_STORED, result["message"])
        self.assertIn("已交给写作台", result["message"])

    def test_no_files_column_skips_the_attachment(self):
        self.make(files_missing=True)
        result = self.act("upload", dict(self.PAYLOAD))
        self.assertEqual(self.table.uploads, [])
        self.assertNotIn("附件", self.table.created[0][0]["fields"])
        self.assertIn(ops.NO_FILES_COLUMN, result["message"])

    def test_row_fails_then_nothing_goes_to_the_desk(self):
        self.make()
        self.table.fail["batch_create"] = feishu.FeishuError(91403, "Forbidden")
        with self.assertRaises(ops.Failed) as ctx:
            self.act("upload", dict(self.PAYLOAD))
        self.assertIn("91403", str(ctx.exception))
        self.assertEqual(self.desk.calls, [])
        self.assertEqual(self.feed.reloads, [])

    def test_bad_form_touches_nothing(self):
        self.make()
        with self.assertRaises(ops.Invalid):
            self.act("upload", dict(self.PAYLOAD, filename="a.exe"))
        self.assertEqual((self.table.uploads, self.table.created, self.desk.calls), ([], [], []))

    def test_desk_message_is_passed_on_verbatim(self):
        said = "这个文件读不出字（多半是扫描件或图片），请上传 Word、MD，或者直接粘贴文字"
        self.make(desk=FakeDesk(ops_desk.Submitted(ops_desk.REJECTED, said, 422)))
        self.assertEqual(self.act("upload", dict(self.PAYLOAD))["message"], said)
        self.assertEqual(len(self.table.created), 1, "行照样建了")

    def test_desk_no_project_message(self):
        # 写作台 12-13 起的说法（TangVarie/autowriter#214）原样给人看；旧写作台叫人「重新上传一次」的，原文件已经
        # 存进飞书，改成在这一行点「重新交给写作台」（重新上传会多记一行）。
        new = ("写作台上代号 DEMO 近 30 天没有写过稿的项目，这次没整理（文件在运营面板上存着）；"
               "写手在写作台写过一批以后，在这一行点「重新交给写作台」")
        old = "代号 DEMO 还没对上在写的写作台项目，文件先存着；对上以后要重新上传一次"
        for said, shown in ((new, new),
                            (old, "代号 DEMO 还没对上在写的写作台项目，文件先存着；对上以后要在这一行点「重新交给写作台」")):
            with self.subTest(said=said):
                self.make(desk=FakeDesk(ops_desk.Submitted(ops_desk.NO_PROJECT, said, 200)))
                self.assertEqual(self.act("upload", dict(self.PAYLOAD))["message"], shown)

    def test_desk_duplicate_and_partial_messages(self):
        for outcome, said, shown in (
                (ops_desk.DUPLICATE, "这份文件之前传过，没有重复整理", "这份文件之前传过，没有重复整理"),
                (ops_desk.PARTIAL, "1 个写作台项目交给了后台，1 个没存上（原因看各项目的说明），过几分钟重新上传一次",
                 # 12-13 起：原文件已经存进飞书，叫人在这一行点「重新交给写作台」，不重新上传（会多记一行）。
                 "1 个写作台项目交上去了，1 个没存上（原因看各项目的说明），过几分钟在这一行点「重新交给写作台」")):
            with self.subTest(outcome=outcome):
                self.make(desk=FakeDesk(ops_desk.Submitted(outcome, said, 200)))
                message = self.act("upload", dict(self.PAYLOAD))["message"]
                self.assertEqual(message, shown)
                self.assertNotIn(ops.DESK_FAILED, message)

    def test_desk_timeout(self):
        self.make(desk=FakeDesk(ops_desk.Submitted(ops_desk.FAILED, "", 0)))
        self.assertEqual(self.act("upload", dict(self.PAYLOAD))["message"], ops.DESK_FAILED)
        self.make(desk=FakeDesk(ops_desk.Submitted(ops_desk.FAILED, "", 0)))
        self.table.fail["upload_media"] = feishu.FeishuError(-1, "timeout")
        self.assertIn(ops.DESK_FAILED_NO_FILE, self.act("upload", dict(self.PAYLOAD))["message"],
                      "没有原文件就没有「重新交给写作台」，不叫人去点它")

    def test_desk_not_connected(self):
        self.make(desk=None)
        self.assertEqual(self.act("upload", dict(self.PAYLOAD))["message"], ops.DESK_OFF)
        self.assertEqual(len(self.table.created), 1)

    def test_only_a_clean_hand_over_fades(self):
        # 页面上成功的那句几秒后淡出；只成了一半的（行建了、文件存了，但写作台没收下 / 没对上 / 没接上，
        # 或原文件没存进飞书）回 stay，页面上那句留到下一次操作（Codex 在 linkcheck#166 提的）。
        cases = (
            (ops_desk.Submitted(ops_desk.QUEUED, "", 200), False),
            (ops_desk.Submitted(ops_desk.DUPLICATE, "这份文件之前传过，没有重复整理", 200), False),
            (ops_desk.Submitted(ops_desk.PARTIAL, "1 个写作台项目交上去了，1 个没存上", 200), True),
            (ops_desk.Submitted(ops_desk.NO_PROJECT, "代号 DEMO 还没对上在写的写作台项目", 200), True),
            (ops_desk.Submitted(ops_desk.REJECTED, "这个文件读不出字", 422), True),
            (ops_desk.Submitted(ops_desk.FAILED, "", 0), True),
        )
        for sub, stay in cases:
            with self.subTest(outcome=sub.outcome):
                self.make(desk=FakeDesk(sub))
                self.assertEqual(self.act("upload", dict(self.PAYLOAD)).get("stay", False), stay)
        self.make(desk=None)
        self.assertTrue(self.act("upload", dict(self.PAYLOAD))["stay"], "写作台没接上：留着")
        self.make(desk=FakeDesk(ops_desk.Submitted(ops_desk.QUEUED, "", 200)))
        self.table.fail["upload_media"] = feishu.FeishuError(-1, "timeout")
        self.assertTrue(self.act("upload", dict(self.PAYLOAD))["stay"], "原文件没存进飞书：交上了也留着")

    def test_logs_never_carry_the_file_the_name_or_the_note(self):
        self.make()
        self.act("upload", dict(self.PAYLOAD))
        text = "\n".join(self.logs)
        self.assertIn("DEMO", text)
        for secret in ("周会纪要", "主推示例方向乙", "示例方向", "正文"):
            self.assertNotIn(secret, text)


class TestResend(OpsCase):
    def test_uses_the_extra_feishu_gave_first(self):
        self.make()
        result = self.act("resend", {"record_id": "recF1"})
        self.assertEqual(result["message"], "已交给写作台：1 个写作台项目，几分钟后整理好")
        self.assertEqual(self.table.downloads, [("boxOLD1", '{"from":"feishu"}')])
        self.assertEqual(self.desk.calls, [("DEMO", "方向", "2026-12-10", "主推示例方向甲", "周会纪要.docx",
                                            b"# old direction\n")])

    def test_already_handed_over_is_not_a_failure(self):
        # 上一次其实交成了（只是回话慢），再点「重新交给写作台」：写作台回 duplicate，页面上照它的原话说。
        said = "这份文件之前传过，没有重复整理"
        self.make(desk=FakeDesk(ops_desk.Submitted(ops_desk.DUPLICATE, said, 200)))
        self.assertEqual(self.act("resend", {"record_id": "recF1"}), {"ok": True, "message": said})

    def test_resend_that_did_not_get_through_stays(self):
        self.make(desk=FakeDesk(ops_desk.Submitted(ops_desk.FAILED, "", 0)))
        self.assertEqual(self.act("resend", {"record_id": "recF1"}),
                         {"ok": True, "message": ops.DESK_FAILED, "stay": True})
        self.make()
        self.assertNotIn("stay", self.act("resend", {"record_id": "recF1"}), "交上了：照常淡出")

    def test_falls_back_to_the_built_extra_then_none(self):
        self.make()
        self.table.download_ok = ""
        self.act("resend", {"record_id": "recK1"})
        built = json.dumps({"bitablePerm": {"tableId": "tblNOTES",
                                            "attachments": {"fldFILES": {"recK1": ["boxOLD2"]}}}},
                           ensure_ascii=False, separators=(",", ":"))
        self.assertEqual(self.table.downloads, [("boxOLD2", built), ("boxOLD2", "")])
        self.assertEqual(self.desk.calls[0][3:], ("", "资料.pdf", b"%PDF-demo"), "说明就是文件名时不当说明交")

    def test_download_fails(self):
        self.make()
        self.table.fail["download_media"] = feishu.FeishuError(1061045, "not found")
        with self.assertRaises(ops.Failed):
            self.act("resend", {"record_id": "recF1"})
        self.assertEqual(self.desk.calls, [])

    def test_only_file_rows_with_a_file_and_a_desk(self):
        self.make()
        for rid in ("recN1", "recK2"):
            with self.subTest(rid=rid), self.assertRaises(ops.Invalid):
                self.act("resend", {"record_id": rid})
        self.make(desk=None)
        with self.assertRaises(ops.Invalid) as ctx:
            self.act("resend", {"record_id": "recF1"})
        self.assertEqual(str(ctx.exception), ops.DESK_NOT_CONNECTED)


class TestFileUrl(OpsCase):
    def test_ok_and_refusals(self):
        self.make()
        self.assertEqual(self.ops.file_url("recF1", 0), DOWNLOAD)
        self.assertEqual(self.table.urls, [("boxOLD1", '{"from":"feishu"}')])
        self.assertEqual(self.ops.file_url("recF1", 1), "")
        self.assertEqual(self.ops.file_url("recNOPE", 0), "")
        self.assertEqual(self.ops.file_url("recN1", 0), "", "没有附件的行")

    def test_not_a_feishu_address(self):
        self.make()
        self.table.url = "https://evil.example.com/x"
        self.assertEqual(self.ops.file_url("recF1", 0), "")

    def test_feishu_error_tries_the_next_extra(self):
        self.make()
        self.table.fail["media_download_url"] = feishu.FeishuError(91403, "Forbidden")
        self.assertEqual(self.ops.file_url("recF1", 0), "")
        self.assertEqual(len(self.table.urls), 3, "飞书给的、自己拼的、不带：三样都试过")


class TestDeskStatuses(OpsCase):
    def test_none_when_not_connected(self):
        self.make(desk=None)
        self.assertIsNone(self.ops.desk_statuses(CODES))

    def test_one_per_code_and_a_crash_is_just_unread(self):
        class Boom(FakeDesk):
            def status(self, code):
                if code == "DEMO2":
                    raise RuntimeError("boom")
                return super().status(code)
        self.make(desk=Boom())
        found = self.ops.desk_statuses(CODES)
        self.assertEqual(list(found), CODES)
        self.assertTrue(found["DEMO"].ok)
        self.assertFalse(found["DEMO2"].ok)


# ---------------------------------------------------------------- 写作台代号（12-11 晚加）

# 面板上的项目名（编的）：DEMO_phase1 → DEMO（大写字母，自动认）；示例乐园第一期 → 整个名字就是代号（中文，要对上）；
# DEMOX第二期 → 整个名字（像「某某第一期」那种，写作台代号是它开头那一段）；样例山庄_一期 → 样例山庄（写作台里没有像的）。
CN_LABELS = ["DEMO_phase1", "示例乐园第一期", "DEMOX第二期", "样例山庄_一期"]
CN_CODES = ["DEMO", "示例乐园第一期", "DEMOX第二期", "样例山庄"]
LISTED = [ops_desk.DeskCode("DEMO", ("DEMO_示例项目",)),
          ops_desk.DeskCode("SLLY", ("示例乐园-一号", "示例乐园-二号"), 1),
          ops_desk.DeskCode("DEMOX", ("DEMOX 写作台项目",)),
          ops_desk.DeskCode("IDLE", (), 2)]
CN_ROWS = [row("recC1", "2026-12-10", "示例乐园第一期", "方向", "示例方向", files=[pn.Attachment("示例.md", "boxOLD1")]),
           row("recC2", "2026-12-09", "样例山庄", "知识", "示例知识", files=[pn.Attachment("资料.pdf", "boxOLD2")])]


class TestLinkOf(unittest.TestCase):
    def test_the_panel_codes(self):
        self.assertEqual(ops.codes_on_panel(CN_LABELS), CN_CODES)

    def test_explicit_beats_ascii_beats_nothing(self):
        mapping = {"示例乐园第一期": "SLLY", "DEMO": "DEMOX"}
        self.assertEqual(ops.link_of("示例乐园第一期", mapping), ops.Link("SLLY", True))
        self.assertEqual(ops.link_of("DEMO", mapping), ops.Link("DEMOX", True), "人对上的比代号本身优先")
        self.assertEqual(ops.link_of("DEMO2", mapping), ops.Link("DEMO2", False), "大写字母、数字的自动认")
        self.assertEqual(ops.link_of("样例山庄", mapping), ops.Link("", False))
        self.assertEqual(ops.link_of("DEMOX第二期", {}), ops.Link(), "混着中文的不是写作台代号")
        self.assertEqual(ops.link_of("示例乐园第一期", {"示例乐园第一期": "GONE"}).desk_code, "GONE",
                         "写作台这次没列出来的也照用：交上去写作台自己说")

    def test_clean_links_drops_junk(self):
        raw = {"示例乐园第一期": "SLLY", "坏的": "slly", "也坏": 5, "": "DEMO", "长的": "X" * 33, "DEMO": "DEMO"}
        self.assertEqual(ops.clean_links(raw), {"示例乐园第一期": "SLLY", "DEMO": "DEMO"})
        for bad in (None, [], "x", 3):
            self.assertEqual(ops.clean_links(bad), {})


def dc(code, *projects, inactive=0):
    return ops_desk.DeskCode(code, tuple(projects), inactive)


class TestSuggest(unittest.TestCase):
    def test_rule_a_the_name_starts_with_the_desk_code(self):
        self.assertEqual(ops.suggest_desk_code("DEMOX第二期", ["DEMOX第二期"], LISTED).code, "DEMOX",
                         "DEMO 也是开头，长的那个更像")
        self.assertEqual(ops.suggest_desk_code("ＤＥＭＯＸ第二期", ["ｄｅｍｏｘ第二期"], LISTED).code, "DEMOX",
                         "全角、大小写不算")
        self.assertEqual(ops.suggest_desk_code("示例", ["demox-示例"], [dc("DEMOX")]).code, "DEMOX",
                         "哪个项目名以它开头都算，没写稿的也建议")

    def test_rule_a_beats_rule_b(self):
        codes = [dc("ZZ", "DEMOX第二期写作台版"), dc("DEMOX")]
        self.assertEqual(ops.suggest_desk_code("DEMOX第二期", ["DEMOX第二期"], codes).code, "DEMOX")

    def test_rule_b_longest_common_start_of_the_names(self):
        self.assertEqual(ops.suggest_desk_code("示例乐园第一期", ["示例乐园第一期"], LISTED).code, "SLLY",
                         "示例乐园第一期 和 示例乐园-一号：开头 4 个字一样")
        codes = [dc("AA", "示例乐"), dc("BB", "示例乐园号")]
        self.assertEqual(ops.suggest_desk_code("示例乐园第一期", ["示例乐园第一期"], codes).code, "BB", "长的赢")

    def test_rule_b_folds_case_width_and_separators(self):
        codes = [dc("ZZ", "示例_乐园 · 一号")]
        self.assertEqual(ops.suggest_desk_code("示例", ["示例 乐园·第一期"], codes).code, "ZZ")
        self.assertEqual(ops.suggest_desk_code("DEMO乐园一期", ["demo乐园一期"], [dc("ZZ", "ＤＥＭＯ乐园号")]).code, "ZZ")

    def test_rule_b_needs_two_characters(self):
        self.assertIsNone(ops.suggest_desk_code("示山", ["示山"], [dc("AA", "示例")]))
        self.assertEqual(ops.suggest_desk_code("示例山", ["示例山"], [dc("AA", "示例")]).code, "AA")

    def test_ties_fewer_desk_projects_then_code_order(self):
        codes = [dc("AA", "示例乐园甲", "示例乐园乙"), dc("BB", "示例乐园丙"), dc("CC", "示例乐园丁")]
        self.assertEqual(ops.suggest_desk_code("示例乐园第一期", ["示例乐园第一期"], codes).code, "BB")
        codes = [dc("BB", "示例乐园丙"), dc("AA", "示例乐园甲")]
        self.assertEqual(ops.suggest_desk_code("示例乐园第一期", ["示例乐园第一期"], codes).code, "BB",
                         "一样像、一样多：按写作台给的先后")
        codes = [dc("AAA"), dc("AA")]
        self.assertEqual(ops.suggest_desk_code("AAA第一期", ["AAA第一期"], codes).code, "AAA")

    def test_no_suggestion(self):
        self.assertIsNone(ops.suggest_desk_code("样例山庄", ["样例山庄_一期"], LISTED))
        self.assertIsNone(ops.suggest_desk_code("示例乐园第一期", ["示例乐园第一期"], []))
        self.assertIsNone(ops.suggest_desk_code("示例乐园第一期", ["示例乐园第一期"], None))


class CnCase(OpsCase):
    def make_cn(self, *, mapping=None, listed=LISTED, desk="default", rows=CN_ROWS):
        self.make(rows, desk=FakeDesk(codes=listed) if desk == "default" else desk)
        self.feed.settings.value = mapping
        return self.ops

    def act_cn(self, action, payload):
        return self.act(action, payload, labels=CN_LABELS)


class TestDeskCodeRoute(CnCase):
    def test_link_saves_and_reads_the_list_fresh(self):
        self.make_cn()
        result = self.act_cn("desk_code", {"code": "示例乐园第一期", "desk_code": " slly "})
        self.assertEqual(result, {"ok": True, "message": "对上了：SLLY"})
        self.assertEqual(self.feed.settings.value, {"示例乐园第一期": "SLLY"})
        self.assertEqual(self.feed.settings.writes, [("ops.desk_codes", '{"示例乐园第一期": "SLLY"}')])
        self.assertEqual(self.desk.code_reads, [True], "对上之前现读一遍写作台的代号表")

    def test_change_keeps_the_others(self):
        self.make_cn(mapping={"示例乐园第一期": "SLLY", "样例山庄": "IDLE"})
        self.act_cn("desk_code", {"code": "样例山庄", "desk_code": "DEMO"})
        self.assertEqual(self.feed.settings.value, {"示例乐园第一期": "SLLY", "样例山庄": "DEMO"})

    def test_unlink(self):
        self.make_cn(mapping={"示例乐园第一期": "SLLY", "样例山庄": "IDLE"})
        self.assertEqual(self.act_cn("desk_code", {"code": "示例乐园第一期", "desk_code": ""}),
                         {"ok": True, "message": "解除了"})
        self.assertEqual(self.feed.settings.value, {"样例山庄": "IDLE"})
        self.assertEqual(self.desk.code_reads, [], "解除不用读写作台")
        self.assertEqual(self.logs, ["[运营面板] 写作台代号：SLLY → unlinked"])
        self.make_cn(desk=None)
        self.assertEqual(self.act_cn("desk_code", {"code": "样例山庄"})["message"], "解除了",
                         "写作台没接上也能解除；没对上过的解除也不出错")
        self.assertEqual(self.feed.settings.value, {})

    def test_refusals(self):
        self.make_cn()
        cases = [({"code": "示例别的", "desk_code": "SLLY"}, "面板上没有"),
                 ({"code": "", "desk_code": "SLLY"}, "项目代号空着"),
                 ({"code": "示例乐园第一期", "desk_code": "NOPE"}, ops.CODE_NOT_LISTED.format(code="NOPE")),
                 ({"code": "示例乐园第一期", "desk_code": "示例"}, ops.CODE_BAD),
                 ({"code": "示例乐园第一期", "desk_code": "S-L"}, ops.CODE_BAD),
                 ({"code": "示例乐园第一期", "desk_code": 5}, "desk_code 要是文字")]
        for payload, said in cases:
            with self.subTest(payload=payload), self.assertRaises(ops.Invalid) as ctx:
                self.act_cn("desk_code", payload)
            self.assertIn(said, str(ctx.exception))
        self.assertEqual(self.feed.settings.writes, [])
        with self.assertRaises(ops.Invalid) as ctx:
            self.act("desk_code", {"code": "DEMO", "desk_code": "DEMO"}, labels=[])
        self.assertEqual(str(ctx.exception), ops.NO_PROJECTS)

    def test_list_unreadable_or_desk_off(self):
        self.make_cn(listed=None)
        with self.assertRaises(ops.Invalid) as ctx:
            self.act_cn("desk_code", {"code": "示例乐园第一期", "desk_code": "SLLY"})
        self.assertEqual(str(ctx.exception), ops.CODES_UNREAD)
        self.make_cn(desk=None)
        with self.assertRaises(ops.Invalid) as ctx:
            self.act_cn("desk_code", {"code": "示例乐园第一期", "desk_code": "SLLY"})
        self.assertEqual(str(ctx.exception), ops.LINK_NO_DESK)
        self.assertEqual(self.feed.settings.writes, [])

    def test_save_fails(self):
        self.make_cn()
        self.feed.settings.fail = feishu.FeishuError(1254291, "Write conflict")
        with self.assertRaises(ops.Failed) as ctx:
            self.act_cn("desk_code", {"code": "示例乐园第一期", "desk_code": "SLLY"})
        self.assertIn("1254291", str(ctx.exception))

    def test_partial_flags_siblings_sharing_the_old_or_new_desk_code(self):
        """局部回包只重画被改的这一期的头：改前或改后的写作台代号还有别的几期在用时带 siblings_changed，
        页面据此整页刷新（那几期头上「同一张背景卡」那句也要跟着变）；没有别的几期不带。"""
        def partial(payload):
            return self.ops.act("desk_code", payload, labels=CN_LABELS, closed=[], now_ms=NOW_MS, partial=True)

        cases = [
            ("原来两期共用，改走一期", {"示例乐园第一期": "SLLY", "样例山庄": "SLLY"},
             {"code": "示例乐园第一期", "desk_code": "IDLE"}, True),
            ("原来两期共用，解除一期", {"示例乐园第一期": "SLLY", "样例山庄": "SLLY"},
             {"code": "示例乐园第一期", "desk_code": ""}, True),
            ("改到别的一期在用的代号", {"样例山庄": "IDLE"}, {"code": "示例乐园第一期", "desk_code": "IDLE"}, True),
            ("改到自动认的那一期的代号", None, {"code": "样例山庄", "desk_code": "DEMO"}, True),
            ("谁都没共用", {"样例山庄": "IDLE"}, {"code": "示例乐园第一期", "desk_code": "SLLY"}, False),
            ("代号没变", {"示例乐园第一期": "SLLY", "样例山庄": "SLLY"},
             {"code": "示例乐园第一期", "desk_code": "SLLY"}, False),
        ]
        for what, mapping, payload, flagged in cases:
            with self.subTest(what=what):
                self.make_cn(mapping=mapping)
                got = partial(payload)
                self.assertIn("head", got["regions"])
                self.assertEqual(got["regions"].get("siblings_changed", False), flagged)
        self.make_cn(mapping={"示例乐园第一期": "SLLY", "样例山庄": "SLLY"})
        self.assertNotIn("regions", self.act_cn("desk_code", {"code": "示例乐园第一期", "desk_code": "IDLE"}),
                         "整页刷新的老路子不带 regions")

    def test_logs_only_the_desk_code(self):
        self.make_cn()
        self.act_cn("desk_code", {"code": "示例乐园第一期", "desk_code": "SLLY"})
        self.assertEqual(self.logs, ["[运营面板] 写作台代号：SLLY → linked"])
        self.feed.settings.fail = feishu.FeishuError(1254291, "Write conflict")
        with self.assertRaises(ops.Failed):
            self.act_cn("desk_code", {"code": "DEMOX第二期", "desk_code": "DEMOX"})
        text = "\n".join(self.logs)
        for label in ("示例乐园", "DEMOX第二期", "第一期"):
            self.assertNotIn(label, text)


class TestDeskRouting(CnCase):
    PAYLOAD = {"kind": "方向", "day": "2026-12-11", "note": "主推示例方向乙", "filename": "周会纪要.md",
               "content_b64": b64("# 示例方向".encode("utf-8"))}

    def test_upload_linked_goes_out_under_the_desk_code(self):
        self.make_cn(mapping={"示例乐园第一期": "SLLY"})
        result = self.act_cn("upload", dict(self.PAYLOAD, code="示例乐园第一期"))
        self.assertEqual(result["message"], "已交给写作台：1 个写作台项目，几分钟后整理好")
        self.assertEqual(self.desk.calls[0][:3], ("SLLY", "方向", "2026-12-11"))
        self.assertEqual(self.table.created[0][0]["fields"]["项目代号"], "示例乐园第一期", "表里还是面板代号")
        text = "\n".join(self.logs)
        self.assertNotIn("示例乐园", text)
        self.assertIn("（中文代号）", text)

    def test_upload_auto_linked(self):
        self.make_cn()
        self.act_cn("upload", dict(self.PAYLOAD, code="DEMO"))
        self.assertEqual(self.desk.calls[0][0], "DEMO")

    def test_upload_unlinked_stores_everything_and_does_not_call_the_desk(self):
        self.make_cn()
        result = self.act_cn("upload", dict(self.PAYLOAD, code="样例山庄"))
        self.assertEqual(result, {"ok": True, "message": ops.NOT_LINKED, "stay": True}, "要人照着做的那句留着")
        self.assertEqual((len(self.table.uploads), len(self.table.created), self.desk.calls), (1, 1, []))
        self.assertEqual(self.table.created[0][0]["fields"]["附件"], [{"file_token": "boxNEW1"}])
        self.assertEqual(ops.NOT_LINKED,
                         "文件已存。这个项目还没对上写作台代号，在这一块上面选好代号，再在这一行点「重新交给写作台」。")

    def test_upload_unlinked_without_the_file_stored(self):
        self.make_cn()
        self.table.fail["upload_media"] = feishu.FeishuError(-1, "timeout")
        result = self.act_cn("upload", dict(self.PAYLOAD, code="样例山庄"))
        self.assertEqual(result["message"], f"{ops.FILE_NOT_STORED}；{ops.NOT_LINKED_NO_FILE}")
        self.assertEqual(self.desk.calls, [])

    def test_upload_desk_off_is_unchanged(self):
        self.make_cn(desk=None)
        self.assertEqual(self.act_cn("upload", dict(self.PAYLOAD, code="样例山庄"))["message"], ops.DESK_OFF)
        self.assertEqual(self.feed.settings.reads, [], "写作台没接上就不读对上的代号")

    def test_resend(self):
        self.make_cn(mapping={"示例乐园第一期": "SLLY"})
        self.act_cn("resend", {"record_id": "recC1"})
        self.assertEqual(self.desk.calls[0][0], "SLLY")
        with self.assertRaises(ops.Invalid) as ctx:
            self.act_cn("resend", {"record_id": "recC2"})
        self.assertEqual(str(ctx.exception), ops.NOT_LINKED)
        self.assertEqual(len(self.desk.calls), 1)
        self.assertEqual([t for t, _ in self.table.downloads], ["boxOLD1"], "没对上的不去飞书取原文件")

    def test_statuses_ask_each_desk_code_once(self):
        self.make_cn(mapping={"示例乐园第一期": "DEMO", "DEMOX第二期": "SLLY"})
        found = self.ops.desk_statuses(CN_CODES)
        self.assertEqual(sorted(self.desk.asked), ["DEMO", "SLLY"], "两个面板代号对上同一个 DEMO：只问一次")
        self.assertEqual(list(found), ["DEMO", "示例乐园第一期", "DEMOX第二期"], "没对上的不问、不在里面")
        self.assertIs(found["DEMO"], found["示例乐园第一期"])
        self.assertEqual(self.feed.settings.reads, ["ops.desk_codes"])

    def test_statuses_when_nobody_is_linked(self):
        self.make_cn()
        self.assertEqual(self.ops.desk_statuses(["样例山庄"]), {})
        self.assertEqual(self.desk.asked, [])

    def test_desk_view_reads_the_mapping_and_the_list_once(self):
        self.make_cn(mapping={"示例乐园第一期": "SLLY"})
        view = self.ops.desk_view(CN_LABELS)
        self.assertEqual(view.links, {"DEMO": ops.Link("DEMO", False), "示例乐园第一期": ops.Link("SLLY", True),
                                      "DEMOX第二期": ops.Link(), "样例山庄": ops.Link()})
        self.assertEqual(view.codes, LISTED)
        self.assertEqual(sorted(view.statuses), ["DEMO", "示例乐园第一期"])
        self.assertEqual((self.feed.settings.reads, self.desk.code_reads), (["ops.desk_codes"], [False]))
        self.make_cn(desk=None)
        self.assertIsNone(self.ops.desk_view(CN_LABELS))

    def test_mapping_unreadable_counts_as_nobody_linked(self):
        self.make_cn(mapping={"示例乐园第一期": "SLLY"})
        self.feed.settings.fail = feishu.FeishuError(99991400, "rate limited")
        self.assertEqual(self.ops.desk_links(), {})
        self.assertEqual(self.logs, ["[运营面板] 写作台代号这次没读到（FeishuError）"])


# ---------------------------------------------------------------- 页面


CARD = ops_desk.Card(status="ready", version=3, at="2026-12-12T10:09:00+08:00",
                     show="第一行 <script>alert(1)</script>\n第二行 & 第三段", gaps=("示例缺口<i>", "上市日期"))
READY = ops_desk.DeskStatus(ok=True, in_brief=False, projects=(
    ops_desk.DeskProject(name="DEMO_示例项目<b>", card=CARD,
                         history=((3, "ready", "2026-12-12T10:09:00+08:00"), (2, "retired", "2026-12-10T09:00:00+08:00"))),
    ops_desk.DeskProject(name="DEMO_二号", card=ops_desk.Card(status="building")),
))


def page(rows=ROWS, *, desk=None, labels=LABELS, base=True, ai_on=False, **snap_kw):
    feed = FakeFeed(snap(rows, **snap_kw), base=base)
    return ops_view.page(notes=feed.notes_view(), manual=feed.view(), labels=labels, closed=[], now_ms=NOW_MS,
                         desk=desk, csrf="tok", ai_on=ai_on)


def content(html):
    """页面正文（顶栏下面那一块，不含样式表和脚本：那两样里本来就写着 primary、后台 这些字）。"""
    start = html.index("<div class=content>")
    return re.sub(r"<script\b.*?</script>", "", html[start:], flags=re.S)


def primaries(html_part):
    return re.findall(r"<button[^>]*class='[^']*\bprimary\b", html_part)


class TestPage(unittest.TestCase):
    def test_no_registry(self):
        html = ops_view.page(notes=None, manual=None, labels=LABELS, now_ms=NOW_MS, desk=None)
        self.assertIn(period_view.NO_REGISTRY, html)

    def test_table_not_created_and_it_can_be_built_now(self):
        """表没建那一屏（12-12 排期第 5 行）：一张浅青提示卡；搜索指数表已经有了 → 卡里的按钮填色（这一屏唯一的填色
        按钮），旁边一句建了会怎样（不另开权限、群里不会收到通知）。"""
        body = content(page((), state="missing"))
        self.assertIn(f"<div class=tip><p>{ops_view.NO_TABLE_WHAT}{ops_view.NO_TABLE_READY}</p>"
                      "<p class=why><button type=button class='sm primary' data-notes-create data-out=opsTableOut>"
                      f"建「项目要事」表</button><span>{ops_view.NO_TABLE_READY_WHY}</span></p>"
                      "<div class=out id='opsTableOut' role=status aria-live=polite></div></div>", body)
        self.assertIn("不另开权限，群里不会收到通知", ops_view.NO_TABLE_READY_WHY)
        self.assertEqual(len(primaries(body)), 1, "这一屏只有这一个填色按钮")
        self.assertNotIn("p-DEMO", body)
        self.assertNotIn("base", body)

    def test_table_not_created_and_the_search_index_table_is_not_there_yet(self):
        """搜索指数表还没建（12-13 夜，UI-36）：卡里说两张一起建，填色按钮「两张表一起建」（这一屏唯一的填色按钮），
        旁边一句点了会怎样：照监控面板建「搜索指数」表的实际行为（开权限、群里一条通知），「项目要事」不另开、不另发。"""
        body = content(page((), state="missing", base=False))
        self.assertIn(f"<div class=tip><p>{ops_view.NO_TABLE_WHAT}{ops_view.NO_TABLE_NEED}</p>"
                      "<p class=why><button type=button class='sm primary' data-notes-create=both "
                      "data-out=opsTableOut>两张表一起建</button>"
                      f"<span>{ops_view.NO_TABLE_NEED_WHY}</span></p>"
                      "<div class=out id='opsTableOut' role=status aria-live=polite></div></div>", body)
        self.assertEqual(ops_view.NO_TABLE_WHAT + ops_view.NO_TABLE_NEED,
                         "这一页要先有一张「项目要事」表，节点、指标、文件都记在里面。"
                         "它要和「搜索指数」表放在一起，而那张表还没建：点下面的「两张表一起建」。")
        self.assertEqual(ops_view.NO_TABLE_NEED_WHY,
                         "点了先建「搜索指数」表，权限按监控面板上设好的那份名单开（选了群的，群里会收到一条飞书通知），"
                         "再在它旁边建这张，不另开权限、不另发通知。")
        self.assertIn(f"「{ops_view.BOTH_BUTTON}」", ops_view.NO_TABLE_NEED, "按钮叫什么，卡上就叫什么")
        self.assertEqual(len(primaries(body)), 1, "这一屏只有这一个填色按钮")
        self.assertNotIn("base", body)

    def test_both_tables_button_posts_to_its_own_route_and_says_what_happens(self):
        """「两张表一起建」走 POST /api/ops/tables_create；确认框说清建哪两张、在哪、给谁开权限、群里会不会收到通知
        （和监控面板「建「搜索指数」表」的确认框同一个说法）。别的建表按钮照旧走 /api/projects/notes_table。"""
        html = page((), state="missing", base=False)
        self.assertIn('var url = mode === "both" ? "/api/ops/tables_create" : "/api/projects/notes_table";', html)
        self.assertIn('"both": ' + json.dumps(ops_view.BOTH_ASK, ensure_ascii=False), html)
        self.assertNotIn("__BOTH_ASK__", html)
        self.assertEqual(ops_view.BOTH_ASK,
                         "建「搜索指数」「项目要事」两张表？\n\n"
                         "会在飞书里新建一个多维表格「linkcheck · 人工填的数」，两张表都在里面。"
                         "权限按监控面板上设好的那份名单开（选了群的，群里会收到一条飞书通知），只开这一次；"
                         "「项目要事」跟着这个多维表格，不另开权限、不另发通知。已经建过的那张不会再建。")
        # 第二轮：「新建的表给谁开权限」「应用自己的空间」运营看不懂，确认框和按钮旁那句都换成说是谁在哪设的名单。
        for text in (ops_view.BOTH_ASK, ops_view.NO_TABLE_NEED_WHY):
            with self.subTest(text=text):
                self.assertIn(ops_view.BOTH_WHO, text)
                self.assertNotIn("新建的表给谁开权限", text)
                self.assertNotIn("应用自己的空间", text)
        # 第二轮复核：「可管理」的人是部署时配的、不是监控投流在面板上设的，不点名岗位。
        self.assertNotIn("监控投流", ops_view.BOTH_WHO)
        self.assertIn("群里会收到一条飞书通知", panel_view._SCRIPT, "监控面板建「搜索指数」表的确认框也说群里会收到通知")

    def test_both_tables_reply_names_permissions_that_did_not_open(self):
        self.assertEqual(ops_view.tables_said({"share_failures": []}), "两张表建好了。")
        self.assertEqual(ops_view.tables_said({}), "两张表建好了。")
        self.assertEqual(ops_view.tables_said({"share_failures": ["群 A：应用不在群里", " "]}),
                         "两张表建好了。这几处权限没开成，去飞书这个多维表格的「分享」里手动加：群 A：应用不在群里")

    def test_both_tables_half_built_says_both_halves(self):
        tail = "「项目要事」表没建成：飞书限流了。再点一次「两张表一起建」只补建这一张，不再开权限、不再发通知。"
        self.assertEqual(ops_view.tables_half_said({"state": "created", "share_failures": ["群 A：应用不在群里", " "]},
                                                   "飞书限流了。"),
                         "「搜索指数」表建好了。这几处权限没开成，去飞书这个多维表格的「分享」里手动加：群 A：应用不在群里。"
                         + tail)
        self.assertEqual(ops_view.tables_half_said({"state": "exists", "share_failures": []}, " 飞书限流了 "),
                         "「搜索指数」表已经有了。" + tail, "点之前别人刚建好")
        self.assertIn("没建成：?。", ops_view.tables_half_said({}, ""))

    def test_table_not_created_while_the_search_index_table_is_unread_or_broken(self):
        feed = FakeFeed(snap((), state="missing"))
        for manual, text, why in ((None, ops_view.NO_TABLE_WAIT, ops_view.NO_TABLE_WAIT_WHY),
                                  (mn.Snapshot(state="loading"), ops_view.NO_TABLE_WAIT, ops_view.NO_TABLE_WAIT_WHY),
                                  (mn.Snapshot(state="error", error="FeishuError"), ops_view.NO_TABLE_WAIT,
                                   ops_view.NO_TABLE_WAIT_WHY),
                                  (mn.Snapshot(state="broken"), ops_view.NO_TABLE_BROKEN,
                                   ops_view.NO_TABLE_BROKEN_WHY)):
            with self.subTest(state=getattr(manual, "state", None)):
                body = content(ops_view.page(notes=feed.notes_view(), manual=manual, labels=LABELS, now_ms=NOW_MS,
                                             desk=None))
                self.assertIn(f"{ops_view.NO_TABLE_WHAT}{text}</p>", body)
                self.assertIn(f"<button type=button class=sm disabled>建「项目要事」表</button><span>{why}</span>", body)
                self.assertNotIn("FeishuError", body)

    def test_deleted_loading_error_missing_columns(self):
        deleted = content(page((), state="deleted"))
        self.assertIn("<button type=button class=sm data-notes-create=again data-out=opsTableOut>重新建一张</button>"
                      f"<span>{period_view.NOTES_WHY_AGAIN}</span>", deleted)
        self.assertNotIn("base", deleted)
        self.assertIn(period_view.LOADING, page((), state="loading"))
        failed = content(page((), state="error", error="FeishuError"))
        self.assertIn("这一趟没读到表；1 分钟后再读。", failed)
        self.assertNotIn("FeishuError", failed, "不露错误名")
        self.assertIn("表里找不到「类别」这一列", page((), missing=("类别",)))
        broken = content(page((), state="broken"))
        self.assertIn(ops_view.NOTES_BROKEN, broken)
        self.assertNotIn("manual.project_notes", broken)
        self.assertNotIn("base", broken)

    def test_empty_table_shows_every_project(self):
        html = page(())
        for code in CODES:
            self.assertIn(f"<h2 id='p-{code}'>{code}</h2>", html)
        self.assertIn("还没有节点。", html)
        self.assertIn("还没有指标。", html)
        self.assertIn("还没有传过文件。", html)
        self.assertIn("DEMO_phase1、DEMO_phase2", html)
        self.assertIn("csrf=\"tok\"", html.replace("data-csrf", "csrf"))
        # 顶栏：「工作台」+ 运营面板自己的两页（12-18 加「行业知识」）。三个面板不互相跳（owner 12-08 / 12-11），
        # 监控面板、策略面板、流量看板那几页的链接都不带。
        top = html[html.index("<div class=top>"):html.index("<div class=content>")]
        self.assertIn("<a href='/'>工作台</a><a class=on aria-current=page>运营面板</a>"
                      "<a href='/ops/knowledge'>行业知识</a>", top)
        self.assertEqual(top.count("<a "), 3, top)
        for banned in ("/monitor", "/strategy", "/board", "/data", "/people"):
            self.assertNotIn(f"href='{banned}", top, banned)

    def test_nodes_red_within_three_days_and_past_ones_say_so(self):
        html = page()
        self.assertIn("<span class='chip r'>剩 2 天</span>", html)
        self.assertIn("过了 3 天", html)
        self.assertIn("<td data-label=还剩几天>剩 19 天</td>", html)
        self.assertLess(html.index("示例节点一"), html.index("示例节点三"), "按日期排")

    def test_past_nodes_fold_under_the_table(self):
        """12-13 夜：已经过了的节点不和要盯的混在一张表里，折在表尾「已过的 N 个」。"""
        part = block(page(), "DEMO")
        nodes = part[part.index("<p class=addbox-t>节点</p>"):part.index("<p class=addbox-t>指标</p>")]
        main, past = nodes.split("<details class=ops-past>", 1)
        self.assertIn("示例节点一", main)
        self.assertIn("示例节点三", main)
        self.assertNotIn("示例节点二", main, "过了的不在主表里")
        self.assertTrue(past.startswith("<summary>已过的 1 个</summary><div class=tablewrap>"), past[:80])
        self.assertIn("示例节点二", past)
        self.assertLess(past.index("示例节点二"), past.index("<form class=row data-ops=add>"),
                        "折叠在「加节点」上面")
        only_past = block(page([row("recN2", "2026-12-08", "DEMO", "节点", "示例节点二")]), "DEMO")
        self.assertIn(f"<p class='mn-line'>{ops_view.NODES_NONE_AHEAD}</p><details class=ops-past>", only_past)
        self.assertNotIn("还没有节点。", only_past)
        self.assertIn("还没有节点。", block(page(()), "DEMO"))
        self.assertNotIn("ops-past", block(page(()), "DEMO"))

    def test_metrics_files_findings(self):
        html = page()
        self.assertIn("<td data-label=名称>爆贴 <span class=muted>· 系统自己数：爆贴</span></td>"
                      "<td data-label=目标>10篇</td><td data-label=截止日>2026-12-31</td>", html,
                      "目标照人写的原话摆；名字后面说系统自己数哪一样")
        self.assertIn("href='/ops/file?record=recF1&amp;i=0'", html)
        self.assertIn(">周会纪要.docx</a>", html)
        self.assertEqual(html.count("data-ops-resend="), 2, "只有带原文件的两行有「重新交给写作台」")
        self.assertIn(">重新交给写作台</button>", html)
        self.assertIn("没存原文件", html)
        self.assertLess(html.index("主推示例方向甲"), html.index("只有说明没有文件"), "文件新的在前")
        self.assertIn("href='https://demo.example.cn/post'", html)

    def test_delete_warning_only_in_the_confirm_box(self):
        """12-13 夜：「删了这一行，写手那边…」只在点「删」的确认框里，不再每张文件表下面常驻一行。"""
        body = content(page())
        self.assertEqual(body.count(ops_view.DELETE_WARNING), 3, "三行文件的「删」各带一份确认框里的话，别处没有")
        self.assertIn(f"data-confirm='删掉这一行（2026-12-10 主推示例方向甲）？\n\n{ops_view.DELETE_WARNING}'", body)
        self.assertNotIn(f"<p class='mn-line muted'>{ops_view.DELETE_WARNING}</p>", body)

    def test_edit_and_delete_say_which_row_to_screen_readers(self):
        """D-235：一张表几十个同名「改」「删」，读屏念「改：日期 事项」「删：日期 事项」，确认框也点名；看得见的字不变。
        没写说明的文件行用文件名，长的截到 16 个字。"""
        body = content(page())
        self.assertIn("<details><summary aria-label='改：2026-12-13 示例节点一'>改</summary>", body)
        self.assertIn("data-ops-delete='recN1' aria-label='删：2026-12-13 示例节点一' "
                      "data-confirm='删掉这一行（2026-12-13 示例节点一）？'", body)
        self.assertIn("aria-label='删：2026-12-31 爆贴'", body)
        self.assertIn("aria-label='删：2026-12-09 资料.pdf'", body, "知识行没写说明：用文件名")
        self.assertIn("aria-label='删：2026-12-11 同方向两篇爆了'", body, "发现那张表也带")
        self.assertEqual(body.count(">删</button>"), body.count("aria-label='删："), "每一个「删」都点了名")
        long_text = "很长的节点名" * 5
        html = content(page([row("recL1", "2026-12-20", "DEMO", "节点", long_text)]))
        self.assertIn(f"aria-label='删：2026-12-20 {long_text[:16]}…'", html)

    def test_findings_fold_is_plain_and_renamed(self):
        """12-13 夜：「发现（策略的）」改叫「策略记的发现（N 条）」，不再用警示黄底（`.fold.plain`）。"""
        body = content(page())
        self.assertIn("<details class='fold plain'><summary>", body)
        self.assertIn("<span class=fold-t>策略记的发现（1 条）</span>", body)
        self.assertNotIn("发现（策略的）", body)
        self.assertNotIn("<details class=fold>", body)
        css = re.sub(r"/\*.*?\*/", "", panel_view._STYLE, flags=re.S)
        self.assertIn(".fold.plain>summary{background:var(--surface);border:1px solid var(--hl)}", css)
        self.assertIn(".fold>summary{display:flex;gap:8px;align-items:center;flex-wrap:wrap;padding:12px;"
                      "font-size:var(--sm);\n  color:var(--t1);background:var(--tint-warning)}", css,
                      "监控归档那几个折叠照旧黄底")

    def test_unreadable_rows_are_listed_here_not_on_another_panel(self):
        """12-13 夜：「表里有 N 行读不懂」不再叫人去监控面板看：这一页就列出第几行、哪里不对、去飞书这一行。"""
        body = content(ops_view.page(notes=FakeFeed(snap(ROWS)).notes_view(), manual=FakeFeed(snap(ROWS)).view(),
                                     labels=LABELS, closed=[], now_ms=NOW_MS, desk=None,
                                     feishu_base="https://demo.example.cn"))
        self.assertEqual(ops_view.PROBLEM_ROWS, "表里有 {n} 行读不懂，这一页不显示：")
        self.assertIn(f"<span>{ops_view.PROBLEM_ROWS.format(n=1)}</span></div><ul class='mn-list ops-problems'><li>"
                      "第 9 行 · 12-11 · ", body)
        self.assertIn(">去飞书这一行</a></li></ul>", body)
        self.assertIn("recX1", body, "链接指到飞书里那一行")
        self.assertNotIn("监控面板", body)
        self.assertNotIn("去飞书这一行", content(page()), "没给飞书地址就不拼链接，行照样列")
        self.assertIn("<ul class='mn-list ops-problems'><li>第 9 行", content(page()))

    def test_upload_form(self):
        html = page()
        self.assertIn("<form data-ops=upload id='up-DEMO'>", html)
        self.assertIn("<div class=upload-foot><button type=submit class='sm primary'>上传</button>"
                      "<span class='mn-line muted upload-hint'>支持 PDF、Word（.docx）、TXT、Markdown，10 MB 以内</span></div>"
                      "<div class=out id='out-DEMO-up' role=status aria-live=polite></div></form>", html)
        self.assertNotIn("能传 PDF、Word（.docx）、TXT、Markdown，10 MB 以内。", html)
        self.assertNotIn("存成 .md", html)
        self.assertIn("accept='.pdf,.docx,.md,.txt'", html)
        self.assertIn("name=kind value='方向' checked", html)
        self.assertIn("type=date name=day value='2026-12-11'", html)
        self.assertIn("<textarea name=paste", html)

    def test_desk_not_connected(self):
        """写作台没接上：文件那一小节说一句（文件照存、不会整理成背景卡），没有背景卡那一行。"""
        html = page(desk=None)
        self.assertIn(ops_view.DESK_OFF, html)
        self.assertNotIn(ops_view.DESK_UNREAD, html)
        self.assertNotIn(ops_view.CARD, content(html).replace(ops_view.CARD_WHAT, "")
                         .replace("背景卡不会跟着退", "").replace("整理成背景卡", ""))

    def test_desk_failed(self):
        html = page(desk={"DEMO": ops_desk.DeskStatus(ok=False), "DEMO2": ops_desk.DeskStatus(ok=False)})
        self.assertNotIn(ops_view.DESK_OFF, html)
        self.assertEqual(html.count(ops_view.DESK_UNREAD), 2)
        self.assertEqual(ops_view.DESK_UNREAD, "背景卡：这次没读到写作台，暂时看不到（传文件不受影响），过 1 分钟刷新再看。")

    def test_desk_ok_card_is_escaped_and_keeps_its_newlines(self):
        html = page(desk={"DEMO": READY, "DEMO2": ops_desk.DeskStatus(ok=True, in_brief=True, projects=())})
        self.assertIn("<div class=out>第一行 &lt;script&gt;alert(1)&lt;/script&gt;\n第二行 &amp; 第三段</div>", html)
        self.assertNotIn("<script>alert(1)", html)
        # 状态压成一句话；全文和最近几版折在「看全文」里（12-12 排期第 10 行）。
        self.assertIn("<div class=mn-line>背景卡 · <b>DEMO_示例项目&lt;b&gt;</b>：整理好了（第 3 版，12-12 10:09）"
                      "<details><summary>看全文</summary><div class=out>", html)
        self.assertIn("</div><p class='mn-line muted'>最近几版：第 3 版 整理好了 · 12-12 10:09；"
                      "第 2 版 旧版（已换成新一版） · 12-10 09:00</p></details></div>", html)
        self.assertNotIn("换下了", html, "第二轮 BG-6：旧的一版不说「换下了」")
        self.assertIn("<div class=mn-line>背景卡 · <b>DEMO_二号</b>：正在整理，一般几分钟，过一会儿刷新再看</div>", html)
        self.assertIn(ops_view.IN_BRIEF_OFF, block(html, "DEMO"))
        self.assertNotIn(ops_view.IN_BRIEF_ON, html, "写作台上没有在写的项目：不说写手看不看得到")
        self.assertIn(ops_view.NO_DESK_PROJECT, block(html, "DEMO2"))
        self.assertIn(f"<p class='mn-line'>{ops_view.CARD_GAPS}示例缺口&lt;i&gt;；上市日期"
                      " · <a href='#up-DEMO'>去传文件</a></p>", html, "写作台说还缺的资料照实列出来（转义），后面带去传文件")
        self.assertEqual(html.count(ops_view.CARD_GAPS), 1, "没缺口的卡不出这一行")
        self.assertNotIn("AI 整理结果", html)
        self.assertNotIn(" v3", content(html))

    def test_card_sits_at_the_top_of_the_block(self):
        """背景卡（还缺的资料也在里面）挪到项目名下面、代号那一行附近，不在块最底下。"""
        html = page(desk={"DEMO": READY, "DEMO2": ops_desk.DeskStatus(ok=True, in_brief=True, projects=())})
        part = block(html, "DEMO")
        self.assertLess(part.index(ops_view.CARD_GAPS), part.index("<p class=addbox-t>节点</p>"))
        self.assertLess(part.index("背景卡 · "), part.index("<p class=addbox-t>节点</p>"))

    def test_card_states_in_one_sentence(self):
        def state(card):
            return ops_view._card_state(card)
        self.assertEqual(state(ops_desk.Card(status="ready", version=3, at="2026-12-12T10:09:00+08:00")),
                         "整理好了（第 3 版，12-12 10:09）")
        self.assertEqual(state(ops_desk.Card(status="ready")), "整理好了")
        self.assertEqual(state(ops_desk.Card(status="pending")), ops_view.CARD_BUILDING)
        self.assertEqual(state(ops_desk.Card(status="failed")), "没整理成，写作台没说原因：先别重交，截图发 owner")
        self.assertEqual(state(ops_desk.Card(status="invalid", gaps=("示例缺口",))), "没整理成",
                         "写作台说了还缺什么：下一行就是原因")
        self.assertEqual(state(ops_desk.Card(status="")), ops_view.CARD_NONE)

    def test_one_filled_button_per_project_and_it_is_upload(self):
        """每个项目那一块只有「上传」一个填色按钮（12-12 排期第 11 行）；「删」是红字不填色，「加节点」「加指标」是灰的。"""
        html = page(desk={"DEMO": READY, "DEMO2": ops_desk.DeskStatus(ok=True, in_brief=True, projects=())})
        for code in ("DEMO", "DEMO2"):
            with self.subTest(code=code):
                part = re.sub(r"<template\b.*?</template>", "", block(html, code), flags=re.S)
                self.assertEqual(primaries(part), ["<button type=submit class='sm primary"])
                self.assertIn(f"<button type=submit class='sm primary'>{ops_view.UPLOAD}</button>", part)
        body = content(html)
        self.assertIn("<button type=button class='sm danger-ink' data-ops-delete='recN1'", body)
        self.assertNotIn("class='sm danger'", body)
        self.assertNotIn("class=danger", body)
        self.assertIn("<button type=submit class=sm>加节点</button>", body)
        self.assertIn("<button type=submit class=sm>加指标</button>", body)
        self.assertIn("<button type=submit class=sm>加发现</button>", body)
        self.assertNotIn("加一条", body)

    def test_results_sit_under_the_button_and_the_top_bar_says_it_too(self):
        """结果写在按钮 / 那一行下面（每个都有自己的位置），顶栏下面还有一条（脚本往里写，第 9 行）。"""
        html = page(desk={"DEMO": READY})
        self.assertIn("<span id=opsToast class=top-status aria-hidden=true></span></div>", html)
        self.assertLess(html.index("id=opsToast"), html.index("<div class=content>"))
        body = content(html)
        for rid in ("recN1", "recM1", "recF1", "recD1"):
            with self.subTest(rid=rid):
                self.assertIn(f"<div class=out id='out-r-{rid}' role=status aria-live=polite></div>", body)
        self.assertIn("<div class=out id='out-DEMO-up' role=status aria-live=polite></div>", body)
        self.assertIn("data-out='out-r-recF1' data-done='out-DEMO-up'", body, "删了文件那一行，那句话写在上传按钮下面")
        self.assertIn("data-ops-resend='recF1' data-out='out-r-recF1'", body)

    def test_no_engineering_words_on_the_page(self):
        html = page(desk={"DEMO": READY, "DEMO2": ops_desk.DeskStatus(ok=True, in_brief=True, projects=())})
        body = content(html)
        for word in ("后台", "base", "AI 整理结果", "v3", "快照", "口径"):
            with self.subTest(word=word):
                self.assertNotIn(word, body)
        self.assertNotIn("后台", content(page()), "写作台没接上那一句也不说后台")

    def test_everything_from_the_table_is_escaped(self):
        rows = [row("recE1", "2026-12-12", "DEMO", "节点", "<img src=x onerror=alert(1)>"),
                row("recE2", "2026-12-11", "DEMO", "方向", "说明'><script>",
                    files=[pn.Attachment("<b>名字</b>.md", "boxE")])]
        html = page(rows)
        self.assertNotIn("<img src=x", html)
        self.assertNotIn("'><script>", html)
        self.assertIn("&lt;b&gt;名字&lt;/b&gt;.md", html)

    def test_files_column_missing(self):
        html = page(files_missing=True)
        self.assertIn(ops_view.NO_FILES_COLUMN, html)
        self.assertIn("data-ops-files-column", html)

    def test_no_projects(self):
        self.assertIn(ops_view.NO_CODES, page((), labels=[]))

    def test_project_list_not_read_yet_says_refresh_not_empty(self):
        """D-235：刚部署 / 重启、面板还没读出概览（labels_ready=False）时不说「面板上还没有项目」，说过几秒刷新；
        这时每一行都会算代号对不上，读不懂的行也先不列。"""
        feed = FakeFeed(snap(ROWS))
        html = ops_view.page(notes=feed.notes_view(), manual=feed.view(), labels=[], closed=[], now_ms=NOW_MS,
                             desk=None, csrf="tok", labels_ready=False)
        self.assertIn(ops_view.LABELS_UNREAD, html)
        self.assertNotIn(ops_view.NO_CODES, html)
        self.assertNotIn("行读不懂", content(html))
        self.assertNotIn(ops_view.LABELS_UNREAD, page((), labels=[]), "读到了、确实没有项目：照旧")

    def test_monitor_section_names_the_ops_panel_without_a_link(self):
        """三个面板不互相跳（owner 12-11）：监控面板「项目要事」那一小块只写字、不带去 /ops 的链接。"""
        feed = FakeFeed(snap(()))
        html = period_view.notes_section(feed.view(), feed.notes_view(), LABELS, feishu_base="", now_ms=NOW_MS)
        self.assertIn("<p class='mn-line'>以后在运营面板上填，不用打开这张表。</p>", html)
        self.assertNotIn("href='/ops'", html)


def cn_page(*, mapping=None, listed=LISTED, desk="default", rows=CN_ROWS):
    """CN_LABELS 那四个项目的整页：写作台默认接上了、代号表是 LISTED、对上的是 `mapping`（ops.link_of 那样认）。"""
    feed = FakeFeed(snap(rows))
    codes = ops.codes_on_panel(CN_LABELS)
    links = {code: ops.link_of(code, mapping or {}) for code in codes}
    if desk == "default":
        desk = {code: ops_desk.DeskStatus(ok=True, in_brief=False, projects=())
                for code in codes if links[code].desk_code}
    return ops_view.page(notes=feed.notes_view(), manual=feed.view(), labels=CN_LABELS, closed=[], now_ms=NOW_MS,
                         desk=desk, csrf="tok", links=links, desk_codes=listed)


def block(html, code):
    """一个项目那一块（从它的标题到下一个项目的标题）。"""
    start = html.index(f"<h2 id='p-{code}'>")
    end = html.find("<h2 id='p-", start + 1)
    return html[start:] if end < 0 else html[start:end]


def top_of(html, code):
    """一个项目那一块里，节点那一小节上面的部分（写作台代号那一行就在这儿）。"""
    part = block(html, code)
    return part[:part.index("<p class=addbox-t>节点</p>")]


class TestDeskLinkPage(unittest.TestCase):
    def test_unlinked_counts_in_panel_order(self):
        codes = ["DEMO", "示例乐园第一期", "DEMOX第二期"]
        links = {code: ops.link_of(code, {"示例乐园第一期": "SLLY"}) for code in codes}
        self.assertEqual(ops_view.unlinked(codes, links, LISTED, desk_on=True), ["DEMOX第二期"])
        self.assertEqual(ops_view.unlinked(codes, None, LISTED, desk_on=True), ["示例乐园第一期", "DEMOX第二期"],
                         "没给 links：只认面板代号本身就是写作台代号的")
        # 12-13 起：代号表读到了、里面没有的代号也算没对上（DEMO 本身像写作台代号，可写作台没有它）。
        self.assertEqual(ops_view.unlinked(codes, {}, [], desk_on=True), ["DEMO", "示例乐园第一期", "DEMOX第二期"])

    def test_link_state_marker_matches_the_unlinked_tip(self):
        """D-235：项目头上的 data-ops-link 和页头提示卡（unlinked）同一套算法：ok / unlisted / none / unread。
        侧栏「!」读它，不再扫文案。"""
        def link_attr(html, code):
            return re.search(r"data-ops-link='(\w+)'", top_of(html, code)).group(1)
        html = cn_page(mapping={"示例乐园第一期": "SLLY", "DEMOX第二期": "GONE"})
        self.assertEqual({code: link_attr(html, code) for code in CN_CODES},
                         {"DEMO": "ok", "示例乐园第一期": "ok", "DEMOX第二期": "unlisted", "样例山庄": "none"})
        self.assertEqual(ops_view.unlinked(CN_CODES, {c: ops.link_of(c, {"示例乐园第一期": "SLLY", "DEMOX第二期": "GONE"})
                                                      for c in CN_CODES}, LISTED, desk_on=True),
                         ["DEMOX第二期", "样例山庄"], "提示卡数的正好是 unlisted + none")
        unread = cn_page(mapping={"示例乐园第一期": "SLLY"}, listed=None)
        self.assertEqual({link_attr(unread, code) for code in CN_CODES}, {"unread"})
        self.assertEqual(ops_view.link_state(ops.link_of("DEMO", {}), []), "unlisted")
        self.assertEqual(ops_view.link_state(ops.link_of("样例山庄", {}), LISTED), "none")

    def test_unlinked_is_empty_when_nobody_can_pick(self):
        codes = ["示例乐园第一期"]
        self.assertEqual(ops_view.unlinked(codes, None, LISTED, desk_on=False), [], "写作台没接上")
        self.assertEqual(ops_view.unlinked(codes, None, None, desk_on=True), [], "这次没读到代号表")

    def test_unlinked_tip_sits_on_top_with_links_to_each_project(self):
        """N 个项目还没对上写作台代号（12-12 排期第 6 行）：页头下面一张提示卡，名字点了跳到那个项目。"""
        html = cn_page()
        body = content(html)
        tip = ("<div class=tip><p>3 个项目还没对上写作台代号（<a href='#p-示例乐园第一期'>示例乐园第一期</a>、"
               "<a href='#p-DEMOX第二期'>DEMOX第二期</a>、<a href='#p-样例山庄'>样例山庄</a>）：传上去的文件先存着，写作台不整理。"
               "在每个项目顶上那一行选好代号。</p></div>")
        self.assertIn(tip, body)
        self.assertLess(body.index(tip), body.index("<h2 id='p-DEMO'>"), "在第一个项目上面")
        for code in ("示例乐园第一期", "DEMOX第二期", "样例山庄"):
            self.assertIn(f"<h2 id='p-{code}'>", body)

    def test_unlinked_tip_gone_when_all_linked_or_nobody_can_pick(self):
        mapping = {"示例乐园第一期": "SLLY", "DEMOX第二期": "DEMOX", "样例山庄": "IDLE"}
        self.assertNotIn("还没对上写作台代号（", cn_page(mapping=mapping))
        self.assertIn("1 个项目还没对上写作台代号（<a href='#p-样例山庄'>样例山庄</a>）",
                      cn_page(mapping={"示例乐园第一期": "SLLY", "DEMOX第二期": "DEMOX"}))
        self.assertNotIn("还没对上写作台代号（", cn_page(desk=None), "写作台没接上")
        self.assertNotIn("还没对上写作台代号（", cn_page(listed=None), "这次没读到写作台的代号表")

    def test_linked_names_the_desk_projects_and_offers_change_and_unlink(self):
        top = top_of(cn_page(mapping={"示例乐园第一期": "SLLY"}), "示例乐园第一期")
        # 12-13 夜：这一行只说背景卡给谁整理；没写稿的那几个挪进「换」点开以后下拉上面一行小灰字。
        self.assertIn("<p class='mn-line'>写作台：SLLY · 背景卡给写作台里的「示例乐园-一号、示例乐园-二号」整理</p>",
                      top)
        self.assertNotIn("在写的 2 个", top)
        self.assertNotIn("另有 1 个近 30 天没写稿</p>", top)
        self.assertIn("<details><summary>换</summary>"
                      "<p class='mn-line muted'>这个代号下另有 1 个写作台项目近 30 天没写稿，传了也不整理，不用管</p>"
                      "<form class=row data-ops=desk_code data-done='say-示例乐园第一期'>", top)
        self.assertIn("<option value='SLLY' selected>SLLY · 示例乐园-一号、示例乐园-二号</option>", top)
        self.assertIn("<input type=hidden name=desk_code value=''><button type=submit class=sm>解除</button>", top)
        self.assertNotIn(ops_view.NOT_LINKED, top)

    def test_linked_but_nothing_written_lately(self):
        top = top_of(cn_page(mapping={"样例山庄": "IDLE"}), "样例山庄")
        self.assertIn("<p class='mn-line'>写作台：IDLE · 近 30 天没写稿，交上去不会整理（要先在写作台上写一批）</p>", top)

    def test_auto_linked_can_be_changed_but_there_is_nothing_to_unlink(self):
        top = top_of(cn_page(), "DEMO")
        self.assertIn("<p class='mn-line'>写作台：DEMO · 背景卡给写作台里的「DEMO_示例项目」整理</p>", top)
        self.assertIn("<summary>换</summary><form class=row", top, "没有没写稿的：下拉上面不出那一行")
        self.assertNotIn("另有", top)
        self.assertNotIn("解除", top)

    def test_not_linked_with_a_suggestion_and_the_picker(self):
        html = cn_page()
        top = top_of(html, "示例乐园第一期")
        self.assertIn(f"<p class='mn-line'>{ops_view.NOT_LINKED}</p>", top)
        # 12-13 起不说「会被拒」：没对上时文件照样存进表里，只是不交给写作台。
        self.assertEqual(ops_view.NOT_LINKED,
                         "还没对上写作台代号：传的文件先存着，不交给写作台；对上以后在文件那一行点「重新交给写作台」。")
        self.assertIn("<p class='mn-line'>建议：SLLY（写作台里叫 示例乐园-一号、示例乐园-二号）</p>"
                      "<form class=row data-ops=desk_code data-done='say-示例乐园第一期'>"
                      "<input type=hidden name=code value='示例乐园第一期'>"
                      "<input type=hidden name=desk_code value='SLLY'><button type=submit class=sm>用这个</button>",
                      top)
        self.assertIn("<select name=desk_code required aria-label='选写作台代号'><option value=''>选写作台代号</option>"
                      "<option value='DEMO'>DEMO · DEMO_示例项目</option>"
                      "<option value='SLLY'>SLLY · 示例乐园-一号、示例乐园-二号</option>"
                      "<option value='DEMOX'>DEMOX · DEMOX 写作台项目</option>"
                      "<option value='IDLE'>IDLE · 近 30 天没写稿</option></select>"
                      "<button type=submit class=sm>对上</button>", top)
        self.assertIn(ops_view.LINK_HELP, top, "第一个要选的项目下面说一句代号是什么")
        self.assertEqual(html.count(ops_view.LINK_HELP), 1, "整页只说一次")
        self.assertIn(ops_view.NOT_LINKED_RESULT, top, "背景卡那一行也说一句（对上以后才有）")
        self.assertNotIn(ops_view.DESK_UNREAD, block(html, "示例乐园第一期"))

    def test_suggesting_a_code_nobody_wrote_under_lately(self):
        top = top_of(cn_page(listed=[ops_desk.DeskCode("DEMOX", (), 3)]), "DEMOX第二期")
        self.assertIn("<p class='mn-line'>建议：DEMOX（近 30 天没写稿）</p>", top)

    def test_not_linked_and_nothing_alike(self):
        top = top_of(cn_page(), "样例山庄")
        self.assertIn(ops_view.NOT_LINKED, top)
        self.assertNotIn("建议", top)
        self.assertNotIn("用这个", top)
        self.assertIn("<select name=desk_code required", top)

    def test_mapped_code_the_desk_did_not_list(self):
        top = top_of(cn_page(mapping={"示例乐园第一期": "GONE"}), "示例乐园第一期")
        self.assertIn("<p class='mn-line'>写作台：GONE · 写作台的代号表里现在没有「GONE」，传上去不会整理："
                      "点「换」选一个</p>", top)
        self.assertIn("<summary>换</summary>", top)

    def test_code_list_unreadable(self):
        html = cn_page(mapping={"示例乐园第一期": "SLLY"}, listed=None)
        top = top_of(html, "示例乐园第一期")
        # D-233 U2：头上先有一份结构化状态（data-ops-state），后面还是原来那两句，没有「换」。
        self.assertTrue(top.endswith(
            "aria-live=polite></div><span class=ops-state data-ops-state data-ops-linked='1' "
            "data-card-status='none' data-card-version='' data-ops-link='unread' hidden></span>"
            "<p class='mn-line'>写作台：SLLY</p>"
            f"<p class='mn-line'>{ops_view.NO_DESK_PROJECT}</p><div class=share>"), top[-320:])
        self.assertNotIn("<summary>换</summary>", top, "只这一句，没有「换」")
        self.assertIn("<p class='mn-line'>还没对上写作台代号；这次没读到写作台的代号表，过一会儿刷新</p>",
                      top_of(html, "样例山庄"))
        self.assertNotIn("data-ops=desk_code", html, "没读到就不给选")
        self.assertNotIn(ops_view.LINK_HELP, html)

    def test_desk_off_adds_nothing(self):
        html = cn_page(mapping={"示例乐园第一期": "SLLY"}, desk=None)
        self.assertNotIn("写作台：", html)
        self.assertNotIn(ops_view.NOT_LINKED, html)
        self.assertNotIn(ops_view.NOT_LINKED_RESULT, html)
        self.assertNotIn("data-ops=desk_code", html)
        self.assertIn(ops_view.DESK_OFF, html)

    def test_more_than_three_names(self):
        many = [ops_desk.DeskCode("SLLY", ("示例甲", "示例乙", "示例丙", "示例丁"))]
        html = cn_page(mapping={"示例乐园第一期": "SLLY"}, listed=many)
        self.assertIn("写作台：SLLY · 背景卡给写作台里的「示例甲、示例乙、示例丙」等 4 个项目整理</p>", html)
        self.assertIn("<option value='SLLY' selected>SLLY · 示例甲、示例乙、示例丙等 4 个</option>", html)

    def test_desk_names_are_escaped(self):
        bad = [ops_desk.DeskCode("SLLY", ("示例<b>乐园</b>", "x' onmouseover='y"))]
        html = cn_page(listed=bad)
        self.assertNotIn("<b>乐园", html)
        self.assertNotIn("' onmouseover='", html)
        self.assertIn("示例&lt;b&gt;乐园&lt;/b&gt;", html)

    def test_the_new_sentences_have_no_symbols(self):
        texts = [ops_view.TARGET_HELP, ops_view.TARGET_PLACEHOLDER, ops_view.SELF_CHECK, ops_view.LINKED,
                 ops_view.LINKED_ACTIVE, ops_view.LINKED_INACTIVE, ops_view.LINKED_IDLE, ops_view.LINKED_UNLISTED,
                 ops_view.NOT_LINKED, ops_view.NOT_LINKED_UNREAD, ops_view.SUGGEST, ops_view.SUGGEST_IDLE,
                 ops_view.USE_IT, ops_view.LINK_IT, ops_view.CHANGE, ops_view.UNLINK, ops_view.PICK, ops_view.IDLE,
                 ops_view.LINK_HELP, ops_view.NOT_LINKED_RESULT, ops.NOT_LINKED, ops.NOT_LINKED_NO_FILE,
                 ops.CODES_UNREAD, ops.CODE_NOT_LISTED, ops.CODE_BAD, ops.LINK_NO_DESK, ops.LINKED, ops.UNLINKED,
                 ops.LINK_FAILED, pn.REASONS["target_empty"], period_view.EMPTY]
        for text in texts:
            with self.subTest(text=text):
                self.assertFalse([c for c in text if unicodedata.category(c) == "So"])

    def test_target_help_and_self_check(self):
        rows = [row("recM1", "2026-12-31", "DEMO", "指标", "爆贴", target="180-200"),
                row("recM2", "2026-12-31", "DEMO", "指标", "示例搜索排名", target="进入搜索前三")]
        html = page(rows)
        self.assertIn("<td data-label=名称>爆贴 <span class=muted>· 系统自己数：爆贴</span></td>"
                      "<td data-label=目标>180-200</td>", html)
        self.assertIn("<td data-label=名称>示例搜索排名 <span class=muted>· 自己核</span></td>"
                      "<td data-label=目标>进入搜索前三</td>", html)
        self.assertIn(f"<p class='mn-line muted'>{ops_view.TARGET_HELP}</p>", html)
        self.assertIn(f"<p class='mn-line muted'>{ops_view.NAME_HELP}</p>", html)
        self.assertIn("placeholder='目标，比如 10、180-200'", html)


# ---------------------------------------------------------------- 页面脚本


@unittest.skipUnless(shutil.which("node"), "没装 node")
class TestScript(unittest.TestCase):
    """真跑一遍 _OPS_SCRIPT 的上传那一段：读文件、只发 base64 那一截、带 CSRF 头，成功后记一句话再刷新。"""

    PROGRAM = r"""
    function el(props){ var o = {dataset: {}, listeners: {}, textContent: "", disabled: false};
      for (var k in props) o[k] = props[k];
      o.addEventListener = function(t, f){ o.listeners[t] = f; }; return o; }
    var out = el({id: "out-DEMO-up"}), btn = el({}), top = el({});
    var fileInput = el({type: "file", name: "file", files: FILES});
    var form = el({elements: [el({name: "code", type: "hidden", value: "DEMO"}),
                              el({name: "kind", type: "radio", value: "方向", checked: true}),
                              el({name: "kind", type: "radio", value: "知识", checked: false}),
                              el({name: "day", type: "date", value: "2026-12-11"}),
                              el({name: "note", type: "text", value: "一句话"}),
                              el({name: "paste", type: "textarea", value: PASTE}), fileInput]});
    form.getAttribute = function(k){ return k === "data-ops" ? "upload" : null; };
    form.querySelector = function(sel){ return sel === ".out" ? out : sel.indexOf("file") >= 0 ? fileInput : btn; };
    var stored = {};
    var sessionStorage = {getItem: function(k){ return stored[k] || null; },
                          setItem: function(k, v){ stored[k] = v; }, removeItem: function(k){ delete stored[k]; }};
    var calls = [], reloaded = false;
    var document = {documentElement: {dataset: {}}, body: {dataset: {csrf: "tok"}},
      getElementById: function(id){ return id === "opsSay" ? top : null; },
      querySelectorAll: function(sel){ return sel === "form[data-ops]" ? [form] : []; }};
    var localStorage = {getItem: function(){ return null; }};
    var location = {reload: function(){ reloaded = true; }};
    function FileReader(){ var self = this;
      this.readAsDataURL = function(f){ self.result = "data:application/octet-stream;base64," + f.b64;
        setTimeout(function(){ self.onload(); }, 0); }; }
    function fetch(url, opts){ calls.push({url: url, opts: opts});
      return Promise.resolve({ok: true, json: function(){ return Promise.resolve({message: "已交给写作台"}); }}); }
    SCRIPT
    form.listeners.submit({preventDefault: function(){}});
    setTimeout(function(){
      console.log(JSON.stringify({calls: calls.map(function(c){ return {url: c.url,
        token: c.opts.headers["X-Panel-Token"], body: JSON.parse(c.opts.body)}; }),
        out: out.textContent, said: JSON.parse(stored["linkcheck.ops.say"] || "{}"), reloaded: reloaded}));
    }, 20);
    """

    def run_script(self, files, paste=""):
        program = (self.PROGRAM.replace("FILES", files).replace("PASTE", json.dumps(paste))
                   .replace("SCRIPT", ops_view._BOARD_SCRIPT + ops_view._OPS_SCRIPT))
        done = run_node_program(program)
        return json.loads(done.stdout)

    def test_upload_sends_base64_and_the_name(self):
        got = self.run_script('[{name: "周会纪要.md", size: 3, b64: "IyBh"}]')
        self.assertEqual(got["calls"], [{"url": "/api/ops/upload", "token": "tok", "body": {
            "code": "DEMO", "kind": "方向", "day": "2026-12-11", "note": "一句话", "paste": "",
            "filename": "周会纪要.md", "content_b64": "IyBh"}}])
        # 刷新回来写在哪：上传那张表单自己的结果位置（就在「上传」按钮下面），不写到块顶上（12-12 排期第 9 行）。
        self.assertEqual((got["said"], got["reloaded"]), ({"code": "", "text": "已交给写作台", "at": "out-DEMO-up"}, True))

    def test_file_and_paste_together_sends_nothing(self):
        got = self.run_script('[{name: "a.md", size: 3, b64: "IyBh"}]', paste="粘贴的字")
        self.assertEqual((got["calls"], got["out"]), ([], "文件和粘贴的文字只能二选一"))

    def test_too_big_sends_nothing(self):
        got = self.run_script('[{name: "a.pdf", size: 10485761, b64: ""}]')
        self.assertEqual((got["calls"], got["out"]), ([], "文件超过 10 MB"))

    def test_paste_only_goes_straight_out(self):
        got = self.run_script("[]", paste="粘贴的字")
        self.assertEqual(got["calls"][0]["body"]["paste"], "粘贴的字")
        self.assertNotIn("content_b64", got["calls"][0]["body"])

    def test_desk_code_form_sends_the_panel_code_and_the_choice(self):
        """「对上」那张表单（下拉）：发 {code, desk_code}，回来那句话摆回这个项目那一块。"""
        program = (self.PROGRAM
                   .replace('form.getAttribute = function(k){ return k === "data-ops" ? "upload" : null; };',
                            'form.getAttribute = function(k){ return k === "data-ops" ? "desk_code"'
                            ' : k === "data-done" ? "say-示例乐园第一期" : null; };'
                            'form.elements = [el({name: "code", type: "hidden", value: "示例乐园第一期"}),'
                            ' el({name: "desk_code", type: "select-one", value: "SLLY"})];'
                            'btn.closest = function(){ return {getAttribute: function(){ return "示例乐园第一期"; }}; };')
                   .replace("FILES", "[]").replace("PASTE", '""')
                   .replace("SCRIPT", ops_view._BOARD_SCRIPT + ops_view._OPS_SCRIPT))
        done = run_node_program(program)
        got = json.loads(done.stdout)
        self.assertEqual(got["calls"], [{"url": "/api/ops/desk_code", "token": "tok",
                                         "body": {"code": "示例乐园第一期", "desk_code": "SLLY"}}])
        self.assertEqual(got["said"], {"code": "示例乐园第一期", "text": "已交给写作台", "at": "say-示例乐园第一期"},
                         "对上以后那一行整个换了：话写回项目块顶上（表单上的 data-done）")



@unittest.skipUnless(shutil.which("node"), "没装 node")
class TestProjectHeadRefreshKeepsFindings(unittest.TestCase):
    """D-229 Codex P2：项目头局部刷新（regions.head）不得把 findings 的 details.fold 当成旧头删掉。"""

    def test_project_head_refresh_does_not_drop_findings_fold(self):
        script = ops_view._OPS_SCRIPT
        start = script.index("function applyRegions(")
        end = script.index("function setBusy(", start)
        fn = script[start:end]
        program = r"""
        function Node(tag, cls, text){ this.tagName = String(tag).toUpperCase(); this.className = cls || "";
          this.children = []; this.parentNode = null; this.textContent = text || ""; }
        Node.prototype.appendChild = function(c){ if (c.parentNode) c.parentNode.removeChild(c); c.parentNode = this; this.children.push(c); return c; };
        Node.prototype.removeChild = function(c){ var i = this.children.indexOf(c); if (i >= 0) { this.children.splice(i, 1); c.parentNode = null; } return c; };
        Node.prototype.insertBefore = function(c, ref){ if (c.parentNode) c.parentNode.removeChild(c);
          var i = this.children.indexOf(ref); if (i < 0) i = this.children.length;
          c.parentNode = this; this.children.splice(i, 0, c); return c; };
        Object.defineProperty(Node.prototype, "nextSibling", {get: function(){
          if (!this.parentNode) return null; var a = this.parentNode.children; return a[a.indexOf(this) + 1] || null; }});
        Object.defineProperty(Node.prototype, "firstChild", {get: function(){ return this.children[0] || null; }});
        var document = { createElement: function(tag){ var n = new Node(tag);
          Object.defineProperty(n, "innerHTML", {set: function(v){ this.children = []; this.appendChild(new Node("p", "new-head", v)); }});
          return n; } };
        function mkAddbox(code, enhanced){
          var box = new Node("div", "addbox");
          var say = new Node("p", "out", "say"); say.id = "say-" + code; box.appendChild(say);
          box.appendChild(new Node("div", "head old-head", "old"));
          if (enhanced) {
            var cols = new Node("div", "ops-cols");
            var left = new Node("div", "ops-col");
            var right = new Node("div", "ops-col");
            right.appendChild(new Node("div", "share", "files"));
            right.appendChild(new Node("details", "fold plain", "findings-" + code));
            cols.appendChild(left); cols.appendChild(right); box.appendChild(cols);
          } else {
            box.appendChild(new Node("details", "fold plain", "findings-" + code));
          }
          return box;
        }
        var boxes = {"DEMO": mkAddbox("DEMO", true), "DEMO2": mkAddbox("DEMO2", false)};
        function byId(id){ var m = /^say-(.+)$/.exec(id); if (!m || !boxes[m[1]]) return null;
          return boxes[m[1]].children[0]; }
        function boxByCode(code){ return boxes[code] || null; }
        function canApplyHead(){ return true; }
        function bindRoot(){}
        function canApplySlot(){ return true; }
        function snapshotEditStates(){ return {}; }
        function restoreEditStates(){}
        __FN__
        function textAll(n){ return (n.textContent || "") + "|" + n.children.map(textAll).join(""); }
        function summary(box){ return {kids: box.children.map(function(c){ return c.className || c.tagName; }),
          text: textAll(box)}; }
        var ok1 = applyRegions({code: "DEMO", head: "新头"}, null, 1, {});
        var ok2 = applyRegions({code: "DEMO2", head: "新头"}, null, 1, {});
        var out = {ok1: ok1, ok2: ok2, one: summary(boxes.DEMO), two: summary(boxes.DEMO2)};
        console.log(JSON.stringify(out));
        """.replace("__FN__", fn)
        got = json.loads(run_node_program(program).stdout)
        self.assertTrue(got["ok1"] and got["ok2"], got)
        self.assertEqual(got["one"]["kids"], ["out", "new-head", "ops-cols"], got)
        self.assertIn("findings-DEMO", got["one"]["text"])
        self.assertNotIn("old", got["one"]["text"])
        self.assertEqual(got["two"]["kids"], ["out", "new-head", "fold plain"], got)
        self.assertIn("findings-DEMO2", got["two"]["text"])
        self.assertNotIn("old", got["two"]["text"])
        # 增强器必须把直属 details.fold 收进右列，并在 boundary 判定中兜底认 fold
        self.assertIn('querySelectorAll(":scope > details.fold")', panel_view._TIP_SCRIPT)
        self.assertIn('cls.indexOf(" fold ") >= 0', fn)


class TestZeroInfo1213(OpsCase):
    """owner 12-13「0 信息的情况也都需要能处理」：交文件、看卡时每种没成都说清为什么、下一步做什么。"""

    def upload_with(self, result):
        self.make(desk=FakeDesk(result))
        return self.act("upload", dict(TestUpload.PAYLOAD))

    def test_denied_says_find_tech_and_stays(self):
        out = self.upload_with(ops_desk.Submitted(ops_desk.DENIED, "", 401))
        self.assertEqual(out["message"], ops.DESK_DENIED)
        self.assertTrue(out["stay"])
        self.assertNotIn("DESKCORE", out["message"])
        self.assertNotIn("OPS_DESK", out["message"])
        self.assertIn("截图发 owner", out["message"])
        self.assertNotIn("找技术", out["message"])
        self.assertNotIn("找技术", ops.DESK_DENIED_NO_FILE)

    def test_a_5xx_sentence_is_shown_and_points_at_resend(self):
        out = self.upload_with(ops_desk.Submitted(ops_desk.FAILED, "写作台这会儿读不了库，过几分钟重新上传一次", 503))
        self.assertEqual(out["message"], "文件已存，写作台这次没收：写作台这会儿读不了库，过几分钟在这一行点「重新交给写作台」")
        self.assertTrue(out["stay"])
        # 写作台原话里叫人「找工程」的（第二轮）：页面上换成「截图发 owner」。
        out = self.upload_with(ops_desk.Submitted(ops_desk.FAILED, "写作台的背景卡表还没建，找工程", 503))
        self.assertEqual(out["message"], "文件已存，写作台这次没收：写作台的背景卡表还没建，截图发 owner"
                                         "（文件不用重传，好了以后在这一行点「重新交给写作台」）")
        out = self.upload_with(ops_desk.Submitted(ops_desk.FAILED, "", 0))
        self.assertEqual(out["message"], ops.DESK_FAILED, "什么都没说的照旧")

    def test_desk_view_carries_denied(self):
        fake = FakeDesk()
        fake.denied = True
        self.make(desk=fake)
        self.assertTrue(self.ops.desk_view(CN_LABELS).denied)
        self.make()
        self.assertFalse(self.ops.desk_view(CN_LABELS).denied, "假的没有这个属性：当没有")


class TestCardWhy1213(unittest.TestCase):
    """卡上：失败类别翻成人话、等太久说找技术、整理好的后面又传了一版、一版都没有却传过文件。"""

    @staticmethod
    def state(card, **kw):
        return ops_view._card_state(card, now_ms=NOW_MS, **kw)

    @staticmethod
    def ago(minutes):
        return datetime.fromtimestamp(NOW_MS / 1000 - minutes * 60, tz=period_check.BEIJING).isoformat()

    def test_failure_classes(self):
        for cls, part in (("budget", "资料太长"), ("balance", "模型账户"), ("auth", "模型账户"),
                          ("not_configured", "模型账户"), ("timeout", "没调通"), ("vendor_error", "没调通"),
                          ("stale", "没调通"), ("attempts", "没调通"), ("content_filter", "不肯处理"),
                          ("invalid_card", "没过检查"), ("superseded", "后面又传了一版"),
                          ("truncated", "写到一半被截断")):
            with self.subTest(cls=cls):
                said = self.state(ops_desk.Card(status="failed", error_class=cls))
                self.assertTrue(said.startswith("没整理成，"), said)
                self.assertIn(part, said)
        self.assertIn("别重传", self.state(ops_desk.Card(status="failed", error_class="truncated")))
        for cls in ("other", "", "brand_new"):
            with self.subTest(cls=cls):
                self.assertEqual(self.state(ops_desk.Card(status="failed", error_class=cls)),
                                 f"{ops_view.CARD_FAILED}，{ops_view.CARD_FAILED_WHY}")
        self.assertIn("没过检查", self.state(ops_desk.Card(status="invalid")))
        self.assertEqual(self.state(ops_desk.Card(status="unavailable")), ops_view.CARD_UNAVAILABLE)

    def test_building_too_long_says_find_tech(self):
        self.assertEqual(self.state(ops_desk.Card(status="pending", open="pending", open_at=self.ago(10))),
                         ops_view.CARD_BUILDING)
        slow = self.state(ops_desk.Card(status="building", open="building", open_at=self.ago(31)))
        self.assertTrue(slow.startswith("从 12-11 11:29 起还在整理，比平时久"), slow)
        self.assertIn("截图发 owner，别重传", slow)
        self.assertNotIn("找技术", slow)
        self.assertEqual(self.state(ops_desk.Card(status="pending", open_at="not a time")), ops_view.CARD_BUILDING)
        self.assertEqual(ops_view._card_state(ops_desk.Card(status="pending", open_at=self.ago(90))),
                         ops_view.CARD_BUILDING, "没给现在的时刻：不判断")

    def test_ready_with_a_newer_version_open(self):
        base = dict(status="ready", version=3, at="2026-12-12T10:09:00+08:00", open="pending")
        self.assertEqual(self.state(ops_desk.Card(**base, open_at=self.ago(5))),
                         "整理好了（第 3 版，12-12 10:09，新传的一版在整理）")
        slow = self.state(ops_desk.Card(**base, open_at=self.ago(45)))
        self.assertIn("新传的一版从 12-11 11:15 起还在整理，比平时久", slow)

    def test_ready_with_a_newer_failed_version(self):
        card = ops_desk.Card(status="ready", version=3, newer_failed=(4, "budget"))
        html = ops_view._card_line("DEMO", ops_desk.DeskProject(name="x", card=card), now_ms=NOW_MS)
        self.assertIn("<p class=mn-line>最新传的第 4 版没整理成，资料太长：", html)
        self.assertIn("写手现在用的还是第 3 版。</p>", html)
        card = ops_desk.Card(status="ready", version=3, newer_failed=(4, "superseded"))
        self.assertNotIn("最新传的", ops_view._card_line("DEMO", ops_desk.DeskProject(name="x", card=card)))

    def test_no_version_but_files_were_uploaded(self):
        self.assertEqual(self.state(ops_desk.Card()), ops_view.CARD_NONE)
        self.assertEqual(self.state(ops_desk.Card(), has_files=True), ops_view.CARD_NONE_FILES)
        status = {"示例乐园第一期": ops_desk.DeskStatus(ok=True, projects=(
            ops_desk.DeskProject(name="示例乐园-一号", card=ops_desk.Card()),))}
        top = top_of(cn_page(mapping={"示例乐园第一期": "SLLY"}, desk=status), "示例乐园第一期")
        self.assertIn(ops_view.CARD_NONE_FILES, top, "这个项目下面传过文件")
        top = top_of(cn_page(mapping={"DEMOX第二期": "DEMOX"}, desk={"DEMOX第二期": status["示例乐园第一期"]}),
                     "DEMOX第二期")
        self.assertIn(ops_view.CARD_NONE, top, "没传过文件的照旧")

    def test_denied_on_top_and_on_the_card(self):
        self.assertIn(ops_view.CARD_DENIED,
                      ops_view._card("DEMO", ops_desk.DeskStatus(ok=False, http=401), linked=True))
        self.assertIn(ops_view.CARD_DENIED,
                      ops_view._card("DEMO", ops_desk.DeskStatus(ok=False, http=404), linked=True))
        self.assertIn(ops_view.DESK_UNREAD,
                      ops_view._card("DEMO", ops_desk.DeskStatus(ok=False, http=503), linked=True))
        feed = FakeFeed(snap(ROWS))
        html = ops_view.page(notes=feed.notes_view(), manual=feed.view(), labels=LABELS, closed=[], now_ms=NOW_MS,
                             desk={}, csrf="tok", desk_denied=True)
        self.assertIn(ops_view.DESK_DENIED, content(html))
        html = ops_view.page(notes=feed.notes_view(), manual=feed.view(), labels=LABELS, closed=[], now_ms=NOW_MS,
                             desk=None, csrf="tok", desk_denied=True)
        self.assertNotIn(ops_view.DESK_DENIED, content(html), "写作台没接上时不说")

    def test_a_code_the_desk_does_not_have_counts_as_unlinked(self):
        codes = ["DEMO", "NOPE"]
        links = {code: ops.link_of(code, {}) for code in codes}
        self.assertEqual(ops_view.unlinked(codes, links, LISTED, desk_on=True), ["NOPE"])

    def test_slow_sentences_name_the_monthly_cap(self):
        """12-13 夜：「整理额度」看不懂，改成说次数和上限（每月最多 100 版）。"""
        slow = self.state(ops_desk.Card(status="building", open="building", open_at=self.ago(31)))
        self.assertIn("可能这个月能整理的次数用完了（现在每月最多 100 版）", slow)
        ready = self.state(ops_desk.Card(status="ready", version=3, open="pending", open_at=self.ago(45)))
        self.assertIn("可能这个月能整理的次数用完了（现在每月最多 100 版）", ready)
        for text in (ops_view.CARD_SLOW, ops_view.CARD_OPEN_SLOW):
            self.assertNotIn("额度", text)


# ---------------------------------------------------------------- 12-13 夜：运营面板界面修补


SHARED_LABELS = ["Demox第一期", "DEMOX第二期_b", "DEMO_phase1"]
SHARED_CODES = ["DEMOX第一期", "DEMOX第二期", "DEMO"]
SHARED_LISTED = [ops_desk.DeskCode("DEMOX", ("DEMOX 写作台项目",), 7), ops_desk.DeskCode("DEMO", ("DEMO_示例项目",))]


def shared_page(rows=(), *, card=ops_desk.Card(status="failed"), listed=SHARED_LISTED, now_ms=NOW_MS):
    """一个品牌两期（DEMOX第一期、DEMOX第二期）都对上写作台 DEMOX、背景卡是同一张；DEMO 自己一个。"""
    feed = FakeFeed(snap(rows))
    links = {code: ops.link_of(code, {"DEMOX第一期": "DEMOX", "DEMOX第二期": "DEMOX"}) for code in SHARED_CODES}
    status = ops_desk.DeskStatus(ok=True, projects=(ops_desk.DeskProject(name="DEMOX 写作台项目", card=card),))
    desk = {code: status for code in SHARED_CODES}
    return ops_view.page(notes=feed.notes_view(), manual=feed.view(), labels=SHARED_LABELS, closed=[], now_ms=now_ms,
                         desk=desk, csrf="tok", links=links, desk_codes=listed)


FILE_IN_SECOND = [row("recS1", "2026-12-10", "DEMOX第二期", "方向", "示例方向", files=[pn.Attachment("示例.md", "boxS1")])]


class TestOpsNight1213(unittest.TestCase):
    def test_two_phases_on_one_desk_code_say_it_is_the_same_card(self):
        html = shared_page(FILE_IN_SECOND)
        first, second = top_of(html, "DEMOX第一期"), top_of(html, "DEMOX第二期")
        self.assertIn("<p class='mn-line'>和「<a href='#p-DEMOX第二期'>DEMOX第二期</a>」对上的是同一个写作台代号，"
                      "两边看到的是同一张背景卡：在哪一期下面传都一样，不用两边都传。</p>", first)
        self.assertIn("和「<a href='#p-DEMOX第一期'>DEMOX第一期</a>」对上的是同一个写作台代号", second)
        self.assertNotIn("同一个写作台代号", top_of(html, "DEMO"), "只自己一个的不说")
        self.assertLess(first.index("背景卡 · "), first.index("同一张背景卡"), "在背景卡那几句下面")

    def test_failure_sentence_points_at_the_block_that_has_the_files(self):
        html = shared_page(FILE_IN_SECOND, card=ops_desk.Card(status="invalid"))
        first, second = top_of(html, "DEMOX第一期"), top_of(html, "DEMOX第二期")
        self.assertIn("没整理成，整理出来的卡没过检查，在「<a href='#p-DEMOX第二期'>DEMOX第二期</a>」那一块的文件那一行点"
                      "「重新交给写作台」再试一次", first)
        self.assertNotIn("在下面文件那一行", first)
        self.assertIn("在下面文件那一行点「重新交给写作台」", second, "文件就在这一块的照旧")
        # 要 owner 动手的那几类末尾那半句（第二轮 BG-4）也指过去。
        cut = top_of(shared_page(FILE_IN_SECOND, card=ops_desk.Card(status="failed", error_class="truncated")),
                     "DEMOX第一期")
        self.assertIn("owner 说修好了以后，在「<a href='#p-DEMOX第二期'>DEMOX第二期</a>」那一块的文件那一行点"
                      "「重新交给写作台」（不用重新上传）", cut)
        none = top_of(shared_page(FILE_IN_SECOND, card=ops_desk.Card()), "DEMOX第一期")
        self.assertIn("还没有：「<a href='#p-DEMOX第二期'>DEMOX第二期</a>」那一块传过的文件没交到写作台"
                      "（可能是对上代号以前传的），在那一块的文件那一行点「重新交给写作台」", none)
        nowhere = top_of(shared_page((), card=ops_desk.Card(status="invalid")), "DEMOX第一期")
        self.assertIn("在下面文件那一行点", nowhere, "两块都没文件：照旧")
        newer = ops_desk.Card(status="ready", version=3, newer_failed=(4, "timeout"))
        self.assertIn("过一会儿在「<a href='#p-DEMOX第二期'>DEMOX第二期</a>」那一块的文件那一行点",
                      top_of(shared_page(FILE_IN_SECOND, card=newer), "DEMOX第一期"))

    def test_inactive_count_moves_into_the_change_dropdown(self):
        top = top_of(shared_page(), "DEMOX第一期")
        self.assertIn("<p class='mn-line'>写作台：DEMOX · 背景卡给写作台里的「DEMOX 写作台项目」整理</p>", top)
        self.assertIn("<details><summary>换</summary><p class='mn-line muted'>这个代号下另有 7 个写作台项目"
                      "近 30 天没写稿，传了也不整理，不用管</p>", top)
        idle = [ops_desk.DeskCode("DEMOX", (), 7), ops_desk.DeskCode("DEMO", ("DEMO_示例项目",))]
        self.assertNotIn("另有", top_of(shared_page(listed=idle), "DEMOX第一期"), "一个在写的都没有：不说「另有」")

    def test_sub_line_dropped_when_it_only_differs_in_case(self):
        html = shared_page()
        self.assertIn("<h2 id='p-DEMOX第一期'>DEMOX第一期</h2><div class=addbox", html, "Demox第一期 只差大小写")
        self.assertIn("<h2 id='p-DEMOX第二期'>DEMOX第二期</h2><p class=sub>DEMOX第二期_b</p>", html)
        self.assertIn("<p class=sub>DEMO_phase1</p>", html)
        self.assertTrue(ops_view._same_name("Demo X 第一期", "DEMOX第一期"))
        self.assertFalse(ops_view._same_name("DEMOX第二期", "DEMOX第一期"))

    def test_lede_says_how_things_stand(self):
        rows = [row("recN1", "2026-12-13", "DEMO", "节点", "示例节点一示例节点一示例节点一示例节点一"),
                row("recN2", "2026-12-08", "DEMO", "节点", "已经过了的")]
        html = content(shared_page(rows, listed=[ops_desk.DeskCode("DEMO", ("DEMO_示例项目",))]))
        lede = html[html.index("<p class=lede>"):html.index("</header>")]
        card = "传上去的方向、知识文件，写作台几分钟后整理成「背景卡」，写手写稿时看。"
        self.assertEqual(lede, "<p class=lede>3 个项目：最近的节点是 DEMO「示例节点一示例节点一示例节点一示…」，2 天后到；"
                               "2 个还没对上写作台代号；DEMOX第一期、DEMOX第二期、DEMO 的背景卡没整理成。"
                               f"{card}</p>", "现状句后面照样说背景卡是什么")
        self.assertEqual(ops_view.CARD_WHAT, card)
        self.assertNotIn(ops_view.LEDE, html)
        today = content(shared_page([row("recN1", "2026-12-11", "DEMO", "节点", "今天的")],
                                    card=ops_desk.Card(status="ready")))
        self.assertIn(f"<p class=lede>3 个项目：最近的节点是 DEMO「今天的」，今天到。{card}</p>", today)
        self.assertEqual(today.count("整理成「背景卡」"), 1, "只说一遍")

    def test_lede_falls_back_when_there_is_nothing_to_say(self):
        quiet = content(shared_page(card=ops_desk.Card(status="ready")))
        self.assertIn(f"<p class=lede>{ops_view.LEDE}</p>", quiet)
        self.assertTrue(ops_view.LEDE.endswith("传上去的方向、知识文件，写作台几分钟后整理成「背景卡」，写手写稿时看。"))
        self.assertIn(f"<p class=lede>{ops_view.LEDE}</p>", content(page((), state="missing")), "表不能用")
        self.assertIn(f"<p class=lede>{ops_view.LEDE}</p>", content(page((), labels=[])), "没项目")
        failed = ops_desk.DeskStatus(ok=True, projects=(ops_desk.DeskProject("x", ops_desk.Card(status="invalid")),))
        self.assertEqual(ops_view._lede_now({f"P{i}": [] for i in range(4)}, [], TODAY, [],
                                            {f"P{i}": failed for i in range(4)}),
                         "4 个项目：P0、P1、P2 等 4 个项目的背景卡没整理成。", "最多点 3 个名")

    def test_date_boxes_have_visible_words_and_metric_deadline_starts_empty(self):
        part = block(page(), "DEMO")
        self.assertNotIn("aria-label=日期", part)
        self.assertIn("<label class=lbl>哪天 <input type=date name=day value='2026-12-11' required></label>"
                      "<input type=text name=text value='' maxlength=200 required placeholder='事项'", part, "加节点")
        self.assertIn("<label class=lbl>截止日 <input type=date name=day value='' required></label>"
                      "<input type=text name=text value='' maxlength=200 required placeholder='指标名称'", part,
                      "加指标：截止日不默认今天，空着交不上")
        self.assertIn("<label class=lbl>哪天定的 <input type=date name=day value='2026-12-11' required></label>"
                      "<input type=text name=note", part, "上传")
        self.assertIn("<label class=lbl>截止日 <input type=date name=day value='2026-12-31' required></label>", part,
                      "改指标")
        self.assertIn("<p class=addbox-t>指标</p>", part)
        self.assertNotIn("日期是截止日", part)

    def test_kinds_are_explained_and_the_note_says_where_it_shows(self):
        part = block(page(), "DEMO")
        self.assertIn("<div class=ops-kind><label><input type=radio name=kind value='方向' checked> "
                      "方向（这一期写什么、怎么写，会上定的）</label><label><input type=radio name=kind value='知识'> "
                      "知识（产品资料、卖点、禁用词，甲方给的）</label></div>", part)
        self.assertIn("placeholder='一句话说明（方向必填，100 字以内）'", part)
        self.assertIn("<p class='mn-line muted'>这句会显示在策略面板上（最多显示 60 字）</p>", part)
        from xhsearch import direction_notes
        self.assertEqual(direction_notes.BRIEF_MAX, 60, "说的字数和策略面板截的字数是同一个")

    def test_pick_file_is_a_plain_button(self):
        part = block(page(), "DEMO")
        self.assertIn("<div class=row><button type=button class=sm data-pick-file>选文件</button>"
                      "<input type=file name=file hidden accept='.pdf,.docx,.md,.txt' aria-label=文件>"
                      "<span class=muted data-file-name>还没选文件</span>"
                      "<button type=button class=sm data-clear-file hidden>清除</button></div>", part)
        self.assertEqual(len(primaries(re.sub(r"<template\b.*?</template>", "", part, flags=re.S))), 1,
                         "还是只有「上传」一个填色按钮")

    def test_metric_name_boxes_carry_the_hint_slot(self):
        part = block(page(), "DEMO")
        self.assertEqual(part.count("data-metric-name"), 2, "加指标一个、改那一行一个")
        self.assertEqual(part.count("<p class='mn-line name-hint' data-name-hint hidden></p></form>"), 2)

    def test_tables_stack_on_phones(self):
        part = block(page(), "DEMO")
        for cls in ("ops-nodes", "ops-metrics", "ops-files", "ops-finds"):
            self.assertIn(f"<table class='dl ops-rows {cls}'>", part)
        css = re.sub(r"/\*.*?\*/", "", panel_view._STYLE, flags=re.S)
        self.assertIn(".addbox table.ops-rows thead{display:none}", css)
        self.assertIn(".addbox table.ops-nodes td:nth-child(2),.addbox table.ops-finds td:nth-child(2)"
                      "{grid-row:2;grid-column:1/-1}", css)
        self.assertIn(".addbox table.ops-files td:nth-child(5){grid-row:4;grid-column:1/-1}", css,
                      "文件表的三个按钮单占一行，不把「类别」挤成一字一行")
        media = css.index(".addbox table.ops-rows thead{display:none}")
        self.assertGreater(media, css.rindex("@media (max-width:700px){", 0, media))
        self.assertLess(css.index(".addbox-t{"), media, "放在 .addbox 那几条旁边")

    def test_new_sentences_have_no_symbols(self):
        for text in (ops_view.LINKED_ACTIVE, ops_view.LINKED_ACTIVE_MANY, ops_view.LINKED_INACTIVE,
                     ops_view.LINKED_SHARED, ops_view.LEDE, ops_view.LEDE_NODE, ops_view.LEDE_UNLINKED,
                     ops_view.LEDE_FAILED, ops_view.NAME_GUESS, ops_view.NAME_USE, ops_view.NAME_NONE,
                     ops_view.CARD_WHAT, ops_view.BOTH_HALF_INDEX, ops_view.BOTH_HALF_INDEX_THERE,
                     ops_view.BOTH_HALF_NOTES,
                     ops_view.NOTE_SHOWN, ops_view.KIND_DIRECTION, ops_view.KIND_KNOWLEDGE, ops_view.FINDINGS,
                     ops_view.NODES_PAST, ops_view.NODES_NONE_AHEAD, ops_view.PROBLEM_ROWS):
            with self.subTest(text=text):
                self.assertFalse([c for c in text if unicodedata.category(c) == "So"])


# ---------------------------------------------------------------- 第二轮（12-13 夜）：运营面板


# 页面上不能露的：环境变量名、钥匙名（XXX_API_KEY、XXX_TOKEN、XXX_URL 这种）。
ENV_NAME = re.compile(r"(?<![A-Za-z0-9_])[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*_(?:API_KEY|KEY|TOKEN|URL|SECRET)(?![A-Za-z0-9_])")
HELP_WORDS = ("找技术", "找工程", "告诉工程", "截图给技术", "技术配", "找负责人")


def page_texts(*modules):
    """这几个模块自己写的大写名字的字符串常量（字典的值也算）：页面上的句子都在这里。从 period_view、panel_view
    借来的不算（那是别的页面的字），脚本不算（变量名本来就是大写）。"""
    found = []
    for module in modules:
        for name in dir(module):
            if not name.lstrip("_").isupper() or name.endswith("_SCRIPT"):
                continue
            value = getattr(module, name)
            if any(getattr(other, name, None) is value for other in (period_view, panel_view)):
                continue
            values = value.values() if isinstance(value, dict) else [value]
            found += [(f"{module.__name__}.{name}", v) for v in values if isinstance(v, str)]
    return found


THREE_LABELS = ["DEMOX第一期", "DEMOX第二期_b", "DEMOX第三期_c"]
THREE_CODES = ["DEMOX第一期", "DEMOX第二期", "DEMOX第三期"]


def three_page(rows, *, card=ops_desk.Card(status="invalid")):
    """一个品牌三期都对上写作台 DEMOX（背景卡是同一张）。"""
    feed = FakeFeed(snap(rows))
    links = {code: ops.link_of(code, {c: "DEMOX" for c in THREE_CODES}) for code in THREE_CODES}
    status = ops_desk.DeskStatus(ok=True, projects=(ops_desk.DeskProject(name="DEMOX 写作台项目", card=card),))
    return ops_view.page(notes=feed.notes_view(), manual=feed.view(), labels=THREE_LABELS, closed=[], now_ms=NOW_MS,
                         desk={code: status for code in THREE_CODES}, csrf="tok", links=links,
                         desk_codes=[ops_desk.DeskCode("DEMOX", ("DEMOX 写作台项目",))])


class TestOpsRound2(unittest.TestCase):
    AFTER_FIX = "owner 说修好了以后，在下面文件那一行点「重新交给写作台」（不用重新上传）"

    @staticmethod
    def state(card, **kw):
        return ops_view._card_state(card, now_ms=NOW_MS, **kw)

    def test_no_help_words_or_variable_names_in_page_sentences(self):
        """叫人求助一律「截图发 owner」，页面句子里不露变量名、钥匙名（common2）。"""
        texts = page_texts(ops_view, ops, ops_ai)
        self.assertGreater(len(texts), 100)
        for where, text in texts:
            with self.subTest(where=where):
                for word in HELP_WORDS:
                    self.assertNotIn(word, text)
                self.assertIsNone(ENV_NAME.search(text), text)
        self.assertIn("截图发 owner", ops_view.NOTES_BROKEN)
        self.assertEqual(ops_view.NO_TABLE_BROKEN_WHY, "owner 修好以后才能点。")
        self.assertTrue(ops_view.DELETE_WARNING.endswith("要退就截图发 owner。"))

    def test_every_failure_class_says_screenshot_to_owner(self):
        """BG-4：逐个失败类别，输出里没有「找技术」；要 owner 动手的三类（资料太长、模型账户、写到一半被截断）末尾统一说
        修好了以后点「重新交给写作台」、不用重新上传；不认识的类别（internal 这种）和没给类别的走同一句兜底。"""
        for cls in [*ops_view.FAIL_WHY, "internal", "other", "brand_new", ""]:
            with self.subTest(cls=cls):
                said = self.state(ops_desk.Card(status="failed", error_class=cls))
                self.assertTrue(said.startswith("没整理成，"), said)
                for word in HELP_WORDS:
                    self.assertNotIn(word, said)
        for cls in ("truncated", "budget", "balance", "auth", "not_configured"):
            with self.subTest(cls=cls):
                said = self.state(ops_desk.Card(status="failed", error_class=cls))
                self.assertTrue(said.endswith(self.AFTER_FIX), said)
                self.assertIn("截图发 owner", said)
        self.assertIn("「重新交给写作台」", self.state(ops_desk.Card(status="failed", error_class="truncated")))
        self.assertEqual(ops_view.CARD_FAILED_WHY, "写作台没说原因：先别重交，截图发 owner")
        for cls in ("internal", "other", ""):
            with self.subTest(cls=cls):
                self.assertEqual(self.state(ops_desk.Card(status="failed", error_class=cls)),
                                 "没整理成，写作台没说原因：先别重交，截图发 owner")
        for cls in ("timeout", "invalid_card"):
            self.assertTrue(self.state(ops_desk.Card(status="failed", error_class=cls))
                            .endswith("连着两次都这样就截图发 owner"), cls)
        newer = ops_desk.Card(status="ready", version=3, newer_failed=(4, "internal"))
        newer_line = ops_view._card_line("DEMO", ops_desk.DeskProject(name="x", card=newer))
        self.assertIn("最新传的第 4 版没整理成，写作台没说原因：先别重交，截图发 owner。写手现在用的还是第 3 版。",
                      newer_line)
        # 第二轮复核：和主状态句一样「没整理成，（原因）」，不再「没整理成：写作台没说原因：…」连着两个冒号。
        self.assertNotIn("没整理成：", newer_line)
        for cls in ("truncated", "internal", "budget"):
            with self.subTest(newer=cls):
                card = ops_desk.Card(status="ready", version=3, newer_failed=(4, cls))
                said = ops_view._card_line("DEMO", ops_desk.DeskProject(name="x", card=card))
                said = said[said.index("最新传的"):said.index("写手现在用的")]
                self.assertLessEqual(said.count("："), 1, said)

    def test_file_table_says_what_the_two_buttons_do(self):
        """O-5：文件表下面一行灰字说「重新交给写作台」「AI 找节点和指标」点了会怎样，两个按钮上有同样的 title；
        次数照 ops_ai 的每天上限。"""
        self.assertEqual(ops_view.RESEND_WHAT, "背景卡上叫你点时才点（写着先截图发 owner 的，等 owner 说修好了再点）；"
                                               "整理中或已整理好时再点不会重复整理")
        # 第二轮复核：不叫人一看到「没整理成」就点——好几类没整理成，卡上叫先截图发 owner、别重传（点了会开新一版、照样失败）。
        self.assertNotIn("没整理成", ops_view.RESEND_WHAT)
        self.assertNotIn("或卡上叫你点", ops_view.RESEND_WHAT)
        for cls in ("truncated", "budget", "balance", "auth", "not_configured", "internal", ""):
            with self.subTest(cls=cls):
                said = self.state(ops_desk.Card(status="failed", error_class=cls))
                self.assertIn("截图发 owner", said, "卡上叫先截图发 owner 的这几类，灰字说等 owner 修好了再点")
        self.assertEqual(ops_view.DRAFT_WHAT, "读这份文件，草拟节点和指标给你改，你不点「把勾上的存进表」就不会写进表"
                                              f"（全团队每天最多 {ops_ai.DAILY_CAP} 次）")
        self.assertIn(f"每天最多 {ops_ai.Drafts('k').daily_cap} 次", ops_view.DRAFT_WHAT, "和真的上限是同一个数")
        line = (f"<p class='mn-line muted'>「重新交给写作台」：{ops_view.RESEND_WHAT}。"
                f"「AI 找节点和指标」：{ops_view.DRAFT_WHAT}。</p>")
        part = block(page(desk={"DEMO": READY}, ai_on=True), "DEMO")
        self.assertIn(line, part)
        files = part.index("<table class='dl ops-rows ops-files'>")
        self.assertLess(files, part.index(line))
        self.assertLess(part.index(line), part.index("data-ops=upload"), "就在文件表下面、上传上面")
        self.assertIn(f"data-ops-resend='recF1' data-out='out-r-recF1' title='{ops_view.RESEND_WHAT}'>重新交给写作台<",
                      part)
        self.assertIn(f"data-ops-draft='recF1' data-i=0 title='{ops_view.DRAFT_WHAT}'>AI 找节点和指标<", part)
        self.assertIn('"title": ' + json.dumps(ops_view.DRAFT_WHAT, ensure_ascii=False), ops_view._DRAFT_TEXT)
        self.assertIn("offer.title = DRAFT.title;", ops_view._OPS_SCRIPT, "传完那句话后面那个按钮也有")
        no_ai = block(page(desk={"DEMO": READY}), "DEMO")
        self.assertIn(f"<p class='mn-line muted'>「重新交给写作台」：{ops_view.RESEND_WHAT}。</p>", no_ai,
                      "没配 AI：只说「重新交给写作台」")
        no_desk = block(page(desk=None, ai_on=True), "DEMO")
        self.assertIn(f"<p class='mn-line muted'>「AI 找节点和指标」：{ops_view.DRAFT_WHAT}。</p>", no_desk,
                      "写作台没接上：没有背景卡，不说「重新交给写作台」那半句")
        self.assertNotIn(ops_view.RESEND_WHAT, no_desk)
        self.assertNotIn(ops_view.RESEND_WHAT, block(page(desk=None), "DEMO"))
        self.assertNotIn(ops_view.RESEND_WHAT, block(page(desk={"DEMO2": READY}, ai_on=True), "DEMO2"),
                         "一个原文件都没有：没有那两个按钮，也不说")

    def test_retired_version_reads_as_an_old_version(self):
        """BG-6（部分）：最近几版里换下来的那一版说「旧版（已换成新一版）」，页面上没有「换下了」。"""
        self.assertEqual(ops_view.STATE_TEXT["retired"], "旧版（已换成新一版）")
        self.assertEqual(self.state(ops_desk.Card(status="retired")), "旧版（已换成新一版）")
        self.assertNotIn("换下了", page(desk={"DEMO": READY}))

    def test_ai_off_says_what_to_do_without_a_variable_name(self):
        self.assertEqual(ops_ai.AI_OFF, "AI 这一步现在用不了：截图发 owner。可以先手动加节点和指标")
        self.assertIsNone(ENV_NAME.search(ops_ai.AI_OFF))
        self.assertNotIn("KEY", ops_ai.AI_OFF)

    def test_desk_sentences_asking_for_engineering_say_screenshot(self):
        self.assertEqual(ops.desk_words("写作台的背景卡表还没建，找工程"), "写作台的背景卡表还没建，截图发 owner")
        self.assertEqual(ops.desk_words("连着几次都这样就找技术"), "连着几次都这样就截图发 owner")
        # 第二轮复核：换到下一个标点为止，不留半截（「截图发 owner配一下」「截图发 owner师」）。
        self.assertEqual(ops.desk_words("找技术配一下"), "截图发 owner")
        self.assertEqual(ops.desk_words("后台卡住了，找工程师看看。过一会儿再试"), "写作台卡住了，截图发 owner。过一会儿再试")
        self.assertEqual(ops.desk_words("没配好（找技术配置）"), "没配好（截图发 owner）")
        for text in ("找技术配一下", "找工程师", "找技术配置好以后再交"):
            with self.subTest(text=text):
                said = ops.desk_words(text)
                self.assertNotIn("owner配", said)
                self.assertNotIn("owner师", said)
                self.assertTrue(said.endswith("截图发 owner"), said)

    def test_lede_with_more_than_three_failed_cards(self):
        failed = ops_desk.DeskStatus(ok=True, projects=(ops_desk.DeskProject("x", ops_desk.Card(status="failed")),))
        said = ops_view._lede_now({f"P{i}": [] for i in range(5)}, [], TODAY, [], {f"P{i}": failed for i in range(5)})
        self.assertEqual(said, "5 个项目：P0、P1、P2 等 5 个项目的背景卡没整理成。")
        self.assertNotIn("个 的", said)
        three = ops_view._lede_now({f"P{i}": [] for i in range(3)}, [], TODAY, [], {f"P{i}": failed for i in range(3)})
        self.assertEqual(three, "3 个项目：P0、P1、P2 的背景卡没整理成。", "3 个以内照旧全点名")

    def test_three_blocks_on_one_desk_code(self):
        """三块对上同一个写作台代号：不说「两边」，说「这几期」；叫人去别的块点的，只指第一个传过文件的那一块。"""
        rows = [row("recS2", "2026-12-10", "DEMOX第二期", "方向", "示例方向", files=[pn.Attachment("示例.md", "boxS2")]),
                row("recS3", "2026-12-10", "DEMOX第三期", "方向", "示例方向", files=[pn.Attachment("示例.md", "boxS3")])]
        html = three_page(rows)
        first = top_of(html, "DEMOX第一期")
        self.assertIn("<p class='mn-line'>和「<a href='#p-DEMOX第二期'>DEMOX第二期</a>、<a href='#p-DEMOX第三期'>"
                      "DEMOX第三期</a>」对上的是同一个写作台代号，这几期看到的是同一张背景卡："
                      "在哪一期下面传都一样，不用每一期都传。</p>", first)
        self.assertNotIn("两边", first)
        self.assertIn("在「<a href='#p-DEMOX第二期'>DEMOX第二期</a>」那一块的文件那一行点「重新交给写作台」", first)
        self.assertNotIn("DEMOX第二期</a>、<a href='#p-DEMOX第三期'>DEMOX第三期</a>」那一块", first,
                         "不说「在「A、B」那一块」")
        none = top_of(three_page(rows, card=ops_desk.Card()), "DEMOX第一期")
        self.assertIn("还没有：「<a href='#p-DEMOX第二期'>DEMOX第二期</a>」那一块传过的文件没交到写作台", none)
        two = top_of(shared_page(FILE_IN_SECOND), "DEMOX第一期")
        self.assertIn("两边看到的是同一张背景卡", two, "两块照旧说两边")
        self.assertNotIn("这几期", two)

    def test_both_tables_reply_when_the_index_table_was_already_there(self):
        self.assertEqual(ops_view.tables_said({"state": "exists", "share_failures": []}),
                         "「项目要事」表建好了（「搜索指数」表之前已经有了）。")
        self.assertEqual(ops_view.tables_said({"state": "created", "share_failures": []}), "两张表建好了。")


@unittest.skipUnless(shutil.which("node"), "没装 node")
class TestOpsNightScript(unittest.TestCase):
    """真跑一遍 _OPS_SCRIPT 新加的两段：选文件写文件名、指标名称框失焦时的提示。"""

    PROGRAM = r"""
    function el(props){ var o = {dataset: {}, listeners: {}, textContent: "", hidden: false, children: [],
        value: "", files: null};
      for (var k in props) o[k] = props[k];
      // 和真的 DOM 一样：写 textContent 把里面的元素（按钮）都换掉。
      var text = o.textContent;
      Object.defineProperty(o, "textContent", {enumerable: true,
        get: function(){ return text; }, set: function(v){ text = String(v); o.children = []; }});
      o.addEventListener = function(t, f){ o.listeners[t] = f; };
      o.appendChild = function(c){ o.children.push(c); };
      o.focus = function(){};
      return o; }
    var shown = el({}), fileInput = el({}), pick = el({});
    var clicked = 0;
    fileInput.click = function(){ clicked += 1; };
    var upForm = {querySelector: function(sel){
      if (sel === "input[type=file]") return fileInput;
      if (sel === "[data-file-name]") return shown;
      return null; }};
    pick.closest = function(){ return upForm; };
    var hint = el({hidden: true}), nameInput = el({});
    nameInput.form = {querySelector: function(){ return hint; }};
    var document = {documentElement: {dataset: {}}, body: {dataset: {csrf: "tok"}},
      getElementById: function(){ return null; },
      createElement: function(tag){ return el({tag: tag}); },
      querySelectorAll: function(sel){
        if (sel === "button[data-pick-file]") return [pick];
        if (sel === "input[data-metric-name]") return [nameInput];
        return [];
      }};
    var sessionStorage = {getItem: function(){ return null; }, setItem: function(){}, removeItem: function(){}};
    var localStorage = {getItem: function(){ return null; }};
    var location = {reload: function(){}};
    SCRIPT
    var out = {};
    pick.listeners.click();
    out.clicked = clicked;
    fileInput.files = [{name: "周会纪要.docx"}];
    fileInput.listeners.change();
    out.picked = shown.textContent;
    fileInput.files = [];
    fileInput.listeners.change();
    out.cleared = shown.textContent;
    out.names = {};
    NAMES.forEach(function(n){
      nameInput.value = n; hint.children = []; hint.textContent = ""; hint.hidden = true;
      nameInput.listeners.blur();
      out.names[n] = {hidden: hint.hidden, text: hint.textContent,
                      button: hint.children.length ? hint.children[0].textContent : ""};
    });
    nameInput.listeners.input();               // 打字：提示先收起
    nameInput.value = "笔记发布";
    nameInput.listeners.blur();
    hint.children[0].listeners.click();
    out.used = {value: nameInput.value, hidden: hint.hidden};
    // 提示出来以后点回名称框、不打字，再去点按钮：按下那一下名称框又失焦一次。
    nameInput.value = "笔记发布";
    nameInput.listeners.blur();
    var first = hint.children[0], prevented = 0;
    if (first.listeners.mousedown) first.listeners.mousedown({preventDefault: function(){ prevented += 1; }});
    nameInput.listeners.blur();
    var still = hint.children.indexOf(first) >= 0;
    if (still) first.listeners.click();       // 按钮被换掉了的话，这一下点击落不到它上面
    out.again = {still: still, prevented: prevented, value: nameInput.value, hidden: hint.hidden};
    // 改了名字再失焦：提示跟着换。
    nameInput.listeners.input();
    nameInput.value = "爆款率";
    nameInput.listeners.blur();
    out.changed = hint.children.length ? hint.children[0].textContent : "";
    console.log(JSON.stringify(out));
    """

    NAMES = ["爆贴", "爆文（≥1000赞）", "笔记数量", "置顶评论数", "  ＢＡＯ  ", "笔记发布", "爆款率", "大爆款文章",
             "互动量", "评论置顶情况", "", "篇", "发文"]

    def run_script(self):
        program = (self.PROGRAM.replace("NAMES", json.dumps(self.NAMES, ensure_ascii=False))
                   .replace("SCRIPT", ops_view._BOARD_SCRIPT + ops_view._OPS_SCRIPT))
        done = run_node_program(program)
        return json.loads(done.stdout)

    def test_pick_file_clicks_the_hidden_box_and_shows_the_name(self):
        got = self.run_script()
        self.assertEqual((got["clicked"], got["picked"], got["cleared"]), (1, "周会纪要.docx", "还没选文件"))

    def test_metric_hint_matches_auto_metric_and_guesses(self):
        got = self.run_script()["names"]
        for name in self.NAMES:
            with self.subTest(name=name):
                said = got[name]
                counted = bool(pn.auto_metric(name)) or not name.strip()
                self.assertEqual(said["hidden"], counted, said)
        self.assertEqual(got["笔记发布"], {"hidden": False, "text": "系统数不了这个名字。是不是「篇数」？",
                                       "button": "用「篇数」"})
        self.assertEqual(got["爆款率"]["button"], "用「爆贴」")
        self.assertEqual(got["大爆款文章"]["button"], "用「大爆」")
        self.assertEqual(got["评论置顶情况"]["button"], "用「置顶」")
        self.assertEqual(got["互动量"], {"hidden": False, "text": ops_view.NAME_NONE, "button": ""})

    def test_use_button_puts_the_name_in(self):
        self.assertEqual(self.run_script()["used"], {"value": "篇数", "hidden": True})

    def test_use_button_survives_a_second_blur(self):
        """名称框点回来过、没打字就去点「用「篇数」」：按下那一下不抢焦点，提示也不重摆，这一下点击照样把名字换进去。"""
        got = self.run_script()
        self.assertEqual(got["again"], {"still": True, "prevented": 1, "value": "篇数", "hidden": True})
        self.assertEqual(got["changed"], "用「爆贴」", "名字换了，提示跟着换")


if __name__ == "__main__":
    unittest.main()
