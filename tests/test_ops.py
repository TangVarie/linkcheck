"""运营面板（/ops，2026-12-12 加）：表单校验的纯函数（ops.check_* / parse_*）、写表和上传的处理（ops.Ops，
假飞书 + 假写作台）、页面（ops_view.page）、页面脚本（真跑一遍 node）。

全部离线。表里的字、项目名都是编的（DEMO / DEMO2、「示例节点一」这种）。HTTP 那一层（登录、CSRF、请求体上限、
302）在 tests/test_ops_panel.py，写作台客户端在 tests/test_ops_desk.py。
"""

import base64
import json
import shutil
import subprocess
import unittest
from datetime import date, datetime

from xhsearch import feishu, manual_numbers as mn, ops, ops_desk, ops_view, period_check, period_view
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


class FakeFeed:
    def __init__(self, snapshot, base=True):
        self.snapshot = snapshot
        self.reloads = []
        self.base = base

    def notes_view(self):
        return self.snapshot

    def view(self):
        loc = {"app_token": "bascnDEMO1", "table_id": "tblIDX1", "url": "https://demo.example.cn/x"}
        return mn.Snapshot(state="ready", location=loc if self.base else None)

    def notes_reload(self, *, files=False):
        self.reloads.append(files)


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


class FakeDesk:
    def __init__(self, result=None):
        self.calls = []
        self.result = result or ops_desk.Submitted(ops_desk.QUEUED, "已交给后台：1 个写作台项目，几分钟后整理好", 200)

    def submit(self, *args):
        self.calls.append(args)
        return self.result

    def status(self, code):
        return ops_desk.DeskStatus(ok=True, in_brief=False, projects=())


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
        for good in ("10", "10篇", "1,200", "1.2万", " 2.5 "):
            with self.subTest(target=good):
                self.assertTrue(ops.check_target(good))
        with self.assertRaises(ops.Invalid) as ctx:
            ops.check_target("")
        self.assertEqual(str(ctx.exception), pn.REASONS["target_empty"])
        for bad in ("十篇", "10-12", "约10", "1" * 30):
            with self.subTest(target=bad), self.assertRaises(ops.Invalid):
                ops.check_target(bad)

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
            self.act("edit", {"record_id": "recM1", "day": "2026-12-31", "text": "爆贴", "target": "很多"})
        self.assertEqual(self.feed.reloads, [False, False])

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
        self.assertEqual(result, {"ok": True, "message": "已交给后台：1 个写作台项目，几分钟后整理好"})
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
        self.assertIn("已交给后台", result["message"])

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
        said = "代号 DEMO 还没对上在写的写作台项目，文件先存着；对上以后要重新上传一次"
        self.make(desk=FakeDesk(ops_desk.Submitted(ops_desk.NO_PROJECT, said, 200)))
        self.assertEqual(self.act("upload", dict(self.PAYLOAD))["message"], said)

    def test_desk_duplicate_and_partial_messages(self):
        for outcome, said in ((ops_desk.DUPLICATE, "这份文件之前传过，没有重复整理"),
                              (ops_desk.PARTIAL, "1 个写作台项目交给了后台，1 个没存上（原因看各项目的说明），过几分钟重新上传一次")):
            with self.subTest(outcome=outcome):
                self.make(desk=FakeDesk(ops_desk.Submitted(outcome, said, 200)))
                message = self.act("upload", dict(self.PAYLOAD))["message"]
                self.assertEqual(message, said)
                self.assertNotIn(ops.DESK_FAILED, message)

    def test_desk_timeout(self):
        self.make(desk=FakeDesk(ops_desk.Submitted(ops_desk.FAILED, "", 0)))
        self.assertEqual(self.act("upload", dict(self.PAYLOAD))["message"], ops.DESK_FAILED)
        self.make(desk=FakeDesk(ops_desk.Submitted(ops_desk.FAILED, "", 0)))
        self.table.fail["upload_media"] = feishu.FeishuError(-1, "timeout")
        self.assertIn(ops.DESK_FAILED_NO_FILE, self.act("upload", dict(self.PAYLOAD))["message"],
                      "没有原文件就没有「重新交给后台」，不叫人去点它")

    def test_desk_not_connected(self):
        self.make(desk=None)
        self.assertEqual(self.act("upload", dict(self.PAYLOAD))["message"], ops.DESK_OFF)
        self.assertEqual(len(self.table.created), 1)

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
        self.assertEqual(result["message"], "已交给后台：1 个写作台项目，几分钟后整理好")
        self.assertEqual(self.table.downloads, [("boxOLD1", '{"from":"feishu"}')])
        self.assertEqual(self.desk.calls, [("DEMO", "方向", "2026-12-10", "主推示例方向甲", "周会纪要.docx",
                                            b"# old direction\n")])

    def test_already_handed_over_is_not_a_failure(self):
        # 上一次其实交成了（只是回话慢），再点「重新交给后台」：写作台回 duplicate，页面上照它的原话说。
        said = "这份文件之前传过，没有重复整理"
        self.make(desk=FakeDesk(ops_desk.Submitted(ops_desk.DUPLICATE, said, 200)))
        self.assertEqual(self.act("resend", {"record_id": "recF1"}), {"ok": True, "message": said})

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


# ---------------------------------------------------------------- 页面


CARD = ops_desk.Card(status="ready", version=3, at="2026-12-12T10:09:00+08:00",
                     show="第一行 <script>alert(1)</script>\n第二行 & 第三段", gaps=("示例缺口<i>", "上市日期"))
READY = ops_desk.DeskStatus(ok=True, in_brief=False, projects=(
    ops_desk.DeskProject(name="DEMO_示例项目<b>", card=CARD,
                         history=((3, "ready", "2026-12-12T10:09:00+08:00"), (2, "retired", "2026-12-10T09:00:00+08:00"))),
    ops_desk.DeskProject(name="DEMO_二号", card=ops_desk.Card(status="building")),
))


def page(rows=ROWS, *, desk=None, labels=LABELS, base=True, **snap_kw):
    feed = FakeFeed(snap(rows, **snap_kw), base=base)
    return ops_view.page(notes=feed.notes_view(), manual=feed.view(), labels=labels, closed=[], now_ms=NOW_MS,
                         desk=desk, csrf="tok")


class TestPage(unittest.TestCase):
    def test_no_registry(self):
        html = ops_view.page(notes=None, manual=None, labels=LABELS, now_ms=NOW_MS, desk=None)
        self.assertIn(period_view.NO_REGISTRY, html)

    def test_table_not_created_only_the_sentence_and_the_button(self):
        html = page((), state="missing")
        self.assertIn(ops_view.NO_TABLE, html)
        self.assertIn("<button type=button class=sm data-notes-create>建「项目要事」表</button>", html)
        self.assertNotIn("p-DEMO", html)
        html = page((), state="missing", base=False)
        self.assertIn("<button type=button class=sm disabled>建「项目要事」表</button>", html)
        self.assertIn(period_view.NOTES_NEED_BASE, html)

    def test_deleted_loading_error_missing_columns(self):
        self.assertIn("data-notes-create=again", page((), state="deleted"))
        self.assertIn(period_view.LOADING, page((), state="loading"))
        self.assertIn("这一趟没读到表（FeishuError）", page((), state="error", error="FeishuError"))
        self.assertIn("表里找不到「类别」这一列", page((), missing=("类别",)))

    def test_empty_table_shows_every_project(self):
        html = page(())
        for code in CODES:
            self.assertIn(f"<h2 id='p-{code}'>{code}</h2>", html)
        self.assertIn("还没有节点。", html)
        self.assertIn("还没有指标。", html)
        self.assertIn("还没有传过文件。", html)
        self.assertIn("DEMO_phase1、DEMO_phase2", html)
        self.assertIn("csrf=\"tok\"", html.replace("data-csrf", "csrf"))
        # 顶栏只有「工作台」：三个面板不互相跳（owner 12-08 / 12-11），流量看板那几页的链接也不带。
        top = html[html.index("<div class=top>"):html.index("<div class=content>")]
        self.assertIn("<a href='/'>工作台</a>", top)
        self.assertEqual(top.count("<a "), 1, top)

    def test_nodes_red_within_three_days_and_past_ones_say_so(self):
        html = page()
        self.assertIn("<span class='chip r'>剩 2 天</span>", html)
        self.assertIn("过了 3 天", html)
        self.assertIn("<td>剩 19 天</td>", html)
        self.assertLess(html.index("示例节点二"), html.index("示例节点一"), "按日期排")

    def test_metrics_files_findings(self):
        html = page()
        self.assertIn("<td>爆贴</td><td>10</td><td>2026-12-31</td>", html)
        self.assertIn("href='/ops/file?record=recF1&amp;i=0'", html)
        self.assertIn(">周会纪要.docx</a>", html)
        self.assertEqual(html.count("data-ops-resend="), 2, "只有带原文件的两行有「重新交给后台」")
        self.assertIn("没存原文件", html)
        self.assertIn(ops_view.DELETE_WARNING, html)
        self.assertLess(html.index("主推示例方向甲"), html.index("只有说明没有文件"), "文件新的在前")
        self.assertIn("发现（策略的） · 1 条", html)
        self.assertIn("href='https://demo.example.cn/post'", html)
        self.assertIn(ops_view.PROBLEM_ROWS.format(n=1), html)

    def test_upload_form(self):
        html = page()
        self.assertIn("<form data-ops=upload>", html)
        self.assertIn("accept='.pdf,.docx,.md,.txt'", html)
        self.assertIn("name=kind value='方向' checked", html)
        self.assertIn("type=date name=day value='2026-12-11'", html)
        self.assertIn("<textarea name=paste", html)

    def test_desk_not_connected(self):
        html = page(desk=None)
        self.assertIn(ops_view.DESK_OFF, html)
        self.assertIn(ops_view.DESK_UNREAD, html)

    def test_desk_failed(self):
        html = page(desk={"DEMO": ops_desk.DeskStatus(ok=False), "DEMO2": ops_desk.DeskStatus(ok=False)})
        self.assertNotIn(ops_view.DESK_OFF, html)
        self.assertEqual(html.count(ops_view.DESK_UNREAD), 2)

    def test_desk_ok_card_is_escaped_and_keeps_its_newlines(self):
        html = page(desk={"DEMO": READY, "DEMO2": ops_desk.DeskStatus(ok=True, in_brief=True, projects=())})
        self.assertIn("<div class=out>第一行 &lt;script&gt;alert(1)&lt;/script&gt;\n第二行 &amp; 第三段</div>", html)
        self.assertNotIn("<script>alert(1)", html)
        self.assertIn("<b>DEMO_示例项目&lt;b&gt;</b> · 整理好了 v3 · 12-12 10:09", html)
        self.assertIn("<b>DEMO_二号</b> · 整理中", html)
        self.assertIn("最近几版：v3 整理好了 · 12-12 10:09；v2 换下了 · 12-10 09:00", html)
        self.assertIn(ops_view.IN_BRIEF_OFF, html)
        self.assertIn(ops_view.IN_BRIEF_ON, html)
        self.assertIn(ops_view.NO_DESK_PROJECT, html)
        self.assertIn(f"<p class='mn-line'>{ops_view.CARD_GAPS}示例缺口&lt;i&gt;；上市日期</p>", html,
                      "后台说还缺的资料照实列出来（转义）")
        self.assertEqual(html.count(ops_view.CARD_GAPS), 1, "没缺口的卡不出这一行")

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

    def test_monitor_section_names_the_ops_panel_without_a_link(self):
        """三个面板不互相跳（owner 12-11）：监控面板「项目要事」那一小块只写字、不带去 /ops 的链接。"""
        feed = FakeFeed(snap(()))
        html = period_view.notes_section(feed.view(), feed.notes_view(), LABELS, feishu_base="", now_ms=NOW_MS)
        self.assertIn("<p class='mn-line'>以后在运营面板上填，不用打开这张表。</p>", html)
        self.assertNotIn("href='/ops'", html)


# ---------------------------------------------------------------- 页面脚本


@unittest.skipUnless(shutil.which("node"), "没装 node")
class TestScript(unittest.TestCase):
    """真跑一遍 _OPS_SCRIPT 的上传那一段：读文件、只发 base64 那一截、带 CSRF 头，成功后记一句话再刷新。"""

    PROGRAM = r"""
    function el(props){ var o = {dataset: {}, listeners: {}, textContent: "", disabled: false};
      for (var k in props) o[k] = props[k];
      o.addEventListener = function(t, f){ o.listeners[t] = f; }; return o; }
    var out = el({}), btn = el({}), top = el({});
    var fileInput = el({type: "file", name: "file", files: FILES});
    var form = el({elements: [el({name: "code", type: "hidden", value: "DEMO"}),
                              el({name: "kind", type: "radio", value: "方向", checked: true}),
                              el({name: "kind", type: "radio", value: "知识", checked: false}),
                              el({name: "note", type: "text", value: "一句话"}),
                              el({name: "paste", type: "textarea", value: PASTE}), fileInput]});
    form.getAttribute = function(){ return "upload"; };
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
      return Promise.resolve({ok: true, json: function(){ return Promise.resolve({message: "已交给后台"}); }}); }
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
        done = subprocess.run([shutil.which("node"), "-e", program], capture_output=True, text=True, check=True)
        return json.loads(done.stdout)

    def test_upload_sends_base64_and_the_name(self):
        got = self.run_script('[{name: "周会纪要.md", size: 3, b64: "IyBh"}]')
        self.assertEqual(got["calls"], [{"url": "/api/ops/upload", "token": "tok", "body": {
            "code": "DEMO", "kind": "方向", "note": "一句话", "paste": "", "filename": "周会纪要.md",
            "content_b64": "IyBh"}}])
        self.assertEqual((got["said"], got["reloaded"]), ({"code": "", "text": "已交给后台"}, True))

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


if __name__ == "__main__":
    unittest.main()
