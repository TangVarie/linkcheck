"""运营面板 E1 单测：局部刷新保并行草稿、防连点重交、切项目/退出脏草稿保护、两段回执只重试未完成步骤。

全部离线，零第三方依赖（仅标准库 + node 跑真实 _OPS_SCRIPT），表名/代号均为合成样例（DEMO / DEMO2）。
"""

import base64
import json
import shutil
import subprocess
import unittest
from unittest import mock

from tests.test_ops import (
    CODES,
    DESK_CODES,
     FakeDesk,
    FakeFeed,
    FakeTable,
    FakeWorkspace,
    LABELS,
    NOW_MS,
    ROWS,
    TODAY,
    b64,
    page,
    row,
    snap,
)
from tests.test_ops_ai import DOM, DRAFT_OK, ai_page, tree_of
from xhsearch import feishu, ops, ops_desk, ops_view, panel, project_notes as pn, summary, transport


class StatefulNotesTable(FakeTable):
    """按真实表维护内存行，配合 Feed.notes_reload 检验局部 HTML 刷新与幂等续传。"""

    def __init__(self, initial_rows=ROWS):
        super().__init__()
        self._seq = 0
        self.rows_by_id = {r["record_id"]: dict(r) for r in initial_rows}

    def all_rows(self):
        return list(self.rows_by_id.values())

    def batch_create(self, records, *, client_token):
        self._maybe_fail("batch_create")
        assert client_token
        self.created.append(records)
        self._seq += 1
        rid = f"recGEN{self._seq}"
        flds = records[0]["fields"]
        atts = tuple(
            pn.Attachment("资料.md", item["file_token"])
            for item in (flds.get("附件") or ())
            if item.get("file_token")
        )
        self.rows_by_id[rid] = row(
            rid, flds.get("日期", ""), flds.get("项目代号", ""),
            flds.get("类别", ""), flds.get("内容", ""),
            target=flds.get("目标", ""), link=flds.get("链接", ""),
            files=atts,
        )
        return [rid]

    def batch_update(self, updates):
        self._maybe_fail("batch_update")
        self.updated.append(updates)
        for u in updates:
            rid = u["record_id"]
            cur = dict(self.rows_by_id[rid])
            flds = u["fields"]
            for col in ("日期", "类别", "内容", "目标", "链接"):
                if col in flds:
                    cur[col] = flds[col]
            if "附件" in flds:
                cur["附件"] = tuple(
                    pn.Attachment("资料.md", item["file_token"])
                    for item in flds["附件"]
                    if item.get("file_token")
                )
            self.rows_by_id[rid] = cur
        return len(updates)

    def delete_record(self, rid):
        self._maybe_fail("delete_record")
        self.deleted.append(rid)
        self.rows_by_id.pop(rid, None)

    def upload_media(self, name, data):
        self._maybe_fail("upload_media")
        self.uploads.append((name, data))
        tok = f"boxUP{len(self.uploads)}"
        self.files[tok] = data
        return tok


class TestStructuredReceiptsAndResume(unittest.TestCase):
    def setUp(self):
        self.table = StatefulNotesTable()
        self.feed = FakeFeed(snap(self.table.all_rows()))
        self.feed.notes_reload = lambda *, files=False: (
            self.feed.reloads.append(files),
            setattr(self.feed, "snapshot", snap(self.table.all_rows())),
        )
        self.desk = FakeDesk()
        self.ops = ops.Ops(self.feed, lambda: FakeWorkspace(self.table), self.desk, log=lambda *_: None)

    def act_partial(self, action, payload, labels=LABELS):
        return self.ops.act(action, payload, labels=labels, closed=[], now_ms=NOW_MS, partial=True)

    def test_revision_scope_is_stable_until_server_restart(self):
        first = self.ops._render_regions(labels=LABELS)
        second = self.ops._render_regions(labels=LABELS)
        restarted = ops.Ops(self.feed, lambda: FakeWorkspace(self.table), self.desk, log=lambda *_: None)
        third = restarted._render_regions(labels=LABELS)
        self.assertTrue(first["instance"])
        self.assertEqual(first["instance"], second["instance"])
        self.assertNotEqual(second["instance"], third["instance"])
        self.assertGreater(second["revision"], third["revision"])

    def test_add_edit_delete_return_only_target_section_html(self):
        added = self.act_partial("add", {"kind": "节点", "code": "DEMO", "day": "2026-12-20", "text": "新增节点甲"})
        self.assertTrue(added["ok"])
        self.assertEqual(added["receipt"]["unfinished"], [])
        self.assertEqual(added["regions"]["code"], "DEMO")
        self.assertEqual(list(added["regions"]["rows"]), ["node"])
        self.assertIn("新增节点甲", added["regions"]["rows"]["node"])

        rid = added["receipt"]["record_id"]
        edited = self.act_partial("edit", {"record_id": rid, "day": "2026-12-21", "text": "改后节点甲"})
        self.assertEqual(list(edited["regions"]["rows"]), ["node"])
        self.assertIn("改后节点甲", edited["regions"]["rows"]["node"])

        deleted = self.act_partial("delete", {"record_id": rid})
        self.assertTrue(deleted["receipt"]["deleted"])
        self.assertNotIn("改后节点甲", deleted["regions"]["rows"]["node"])

    def test_upload_receipts_distinguish_queued_duplicate_partial_and_failed(self):
        payload = {
            "kind": "方向", "code": "DEMO", "day": "2026-12-11", "note": "周方向说明",
            "filename": "plan.md", "content_b64": b64(b"# plan"),
        }
        # 1) 文件重复：视为已投递，无未完成步骤
        self.desk.result = ops_desk.Submitted(
            ops_desk.DUPLICATE, "这份文件之前传过，没有重复整理", 200, 6,
            (("DEMO_示例项目", "duplicate", 2),),
        )
        dup_out = self.act_partial("upload", dict(payload))
        rc = dup_out["receipt"]
        self.assertTrue(rc["row_saved"] and rc["file_stored"] and rc["desk_delivered"] and rc["duplicate_file"])
        self.assertFalse(rc["partial_desk"])
        self.assertEqual(rc["unfinished"], [])
        self.assertEqual(rc["projects"], [{"name": "DEMO_示例项目", "result": "duplicate", "version": 2}])

        # 2) 部分入库：保留逐项目回执并标记 desk 未完成
        self.desk.result = ops_desk.Submitted(
            ops_desk.PARTIAL, "1 个写作台项目交给了后台，1 个没存上", 200, 6,
            (("DEMO_示例项目", "queued", 3), ("DEMO_二号", "not_stored", None)),
        )
        part_out = self.act_partial("upload", dict(payload))
        rc_part = part_out["receipt"]
        self.assertTrue(rc_part["row_saved"] and rc_part["file_stored"] and rc_part["partial_desk"])
        self.assertFalse(rc_part["desk_delivered"])
        self.assertEqual(rc_part["unfinished"], ["desk"])
        self.assertEqual(len(rc_part["projects"]), 2)

        # 3) 写作台失败：仅重试 resend，不再新建行
        rows_before = len(self.table.created)
        uploads_before = len(self.table.uploads)
        self.desk.result = ops_desk.Submitted(ops_desk.QUEUED, "已交给后台", 200, 6,
                                              (("DEMO_示例项目", "queued", 4),))
        resent = self.act_partial("resend", {"record_id": rc_part["record_id"]})
        self.assertEqual(len(self.table.created), rows_before, "重试写作台绝不重复建行")
        self.assertEqual(len(self.table.uploads), uploads_before, "原文件已在飞书，绝不重复传附件")
        self.assertEqual(resent["receipt"]["unfinished"], [])

    def test_upload_resume_retries_only_missing_attachment_or_desk_without_duplicate_row(self):
        payload = {
            "kind": "知识", "code": "DEMO", "day": "2026-12-11", "note": "",
            "filename": "kb.md", "content_b64": b64(b"# kb"),
        }
        # 场景 A：附件上传失败，但建行成功且写作台已投递 → 重试只补传附件（不重建行、不重交写作台）
        self.table.fail["upload_media"] = feishu.FeishuError(-1, "timeout")
        self.desk.result = ops_desk.Submitted(ops_desk.QUEUED, "已交给后台", 200)
        first = self.act_partial("upload", dict(payload))
        rc1 = first["receipt"]
        self.assertTrue(rc1["row_saved"] and rc1["desk_delivered"])
        self.assertFalse(rc1["file_stored"])
        self.assertEqual(rc1["unfinished"], ["file"])
        self.assertEqual((len(self.table.created), len(self.desk.calls)), (1, 1))

        self.table.fail.pop("upload_media", None)
        resumed = self.act_partial("upload", dict(payload, resume_record_id=rc1["record_id"], skip_desk=True))
        rc2 = resumed["receipt"]
        self.assertTrue(rc2["resumed"] and rc2["file_stored"] and rc2["desk_delivered"])
        self.assertEqual(rc2["unfinished"], [])
        self.assertEqual(len(self.table.created), 1, "续传附件绝不新建第二行")
        self.assertEqual(len(self.table.updated), 1, "把附件补回原行")
        self.assertEqual(len(self.desk.calls), 1, "写作台已收到过，续传附件不重发写作台")

        # 跨项目续传必须拒绝（防串稿）
        with self.assertRaises(ops.Invalid) as ctx:
            self.act_partial("upload", dict(payload, code="DEMO2", resume_record_id=rc1["record_id"]))
        self.assertEqual(str(ctx.exception), ops.RESUME_CODE_MISMATCH)
        # 非文件行续传必须拒绝
        with self.assertRaises(ops.Invalid) as ctx:
            self.act_partial("upload", dict(payload, resume_record_id="recN1"))
        self.assertEqual(str(ctx.exception), ops.RESUME_NOT_FILE)

    def test_add_many_partial_write_includes_saved_regions(self):
        calls = [0]
        orig = self.table.batch_create

        def fail_second(records, *, client_token):
            calls[0] += 1
            if calls[0] == 2:
                raise feishu.FeishuError(1254291, "conflict")
            return orig(records, client_token=client_token)

        self.table.batch_create = fail_second
        items = [
            {"kind": "节点", "day": "2026-12-20", "text": "半成功节点一"},
            {"kind": "节点", "day": "2026-12-22", "text": "未成功节点二"},
        ]
        out = self.act_partial("add_many", {"code": "DEMO", "items": items})
        self.assertFalse(out["ok"])
        self.assertEqual(out["saved"], 1)
        self.assertEqual(out["receipt"]["unfinished_indices"], [1])
        self.assertIn("半成功节点一", out["regions"]["rows"]["node"])
        self.assertNotIn("未成功节点二", out["regions"]["rows"]["node"])


class TestHttpPartial400Forwarding(unittest.TestCase):
    def test_panel_forwards_structured_receipt_and_regions_on_400(self):
        cfg = panel.PanelConfig(password="example-pass-123", secret=b"s" * 32, port=0, cache_seconds=999)
        cache = panel.Cache(lambda: summary.Overview(projects=[
            summary.ProjectSnapshot(label="DEMO_phase1", app_token="bascnA", table_id="tbl0")
        ]), ttl=999)
        cache.refresh()
        self.addCleanup(cache.stop)

        h = panel.PanelHandler.__new__(panel.PanelHandler)
        h.headers = {"X-Ops-Partial": "1", "Content-Length": "2"}
        h.path = "/api/ops/add_many"
        h.log_message = lambda *a, **k: None
        sent = []
        h._read_body = lambda limit: b"{}"
        h._send_json = lambda status, data: sent.append((status, data))

        class StubOps:
            def act(self, *a, **kw):
                assert kw.get("partial") is True
                raise ops.Invalid(
                    "部分条目未过校验",
                    results=[{"saved": True}, {"saved": False, "error": "缺少截止日"}],
                    receipt={"code": "DEMO", "saved": 1, "failed": 1},
                    regions={"code": "DEMO", "rows": {"node": "<p>已存 1 条</p>"}},
                )

        h.server = mock.MagicMock()
        h.server.deps = panel._Deps(cfg, cache, render_page=lambda *a, **k: "", ops=StubOps())
        h._ops_action("add_many")
        self.assertEqual(len(sent), 1)
        status, body = sent[0]
        self.assertEqual(status, 400)
        self.assertEqual(body["results"][0], {"saved": True})
        self.assertEqual(body["receipt"]["saved"], 1)
        self.assertEqual(body["regions"]["code"], "DEMO")


@unittest.skipUnless(shutil.which("node"), "没装 node")
class TestOpsDraftPreservationScript(unittest.TestCase):
    """在 Node 里运行真实 _OPS_SCRIPT，覆盖双表单交错保存、防连点、两段部分失败续传、HTTP 400 部分入库与切项目/退出保护。"""

    def _dom_extra(self, *, allow_confirm=True):
        return f"""
        confirm = function(text){{ asked.push(text); return {'true' if allow_confirm else 'false'}; }};
        Object.defineProperty(El.prototype, "name", {{
          get: function(){{ return this.getAttribute("name") || ""; }}
        }});
        Object.defineProperty(El.prototype, "elements", {{
          get: function(){{
            var out = [];
            walk(this, function(c){{
              if (c.tagName === "INPUT" || c.tagName === "SELECT" || c.tagName === "TEXTAREA" || c.tagName === "BUTTON") {{
                out.push(c);
              }}
            }});
            return out;
          }}
        }});
        Object.defineProperty(El.prototype, "innerHTML", {{
          get: function(){{ return this._rawHtml || this.textContent; }},
          set: function(v){{
            this.children.forEach(function(c){{ c.parentNode = null; }});
            this.children = [];
            this._rawHtml = String(v);
            this._text = String(v).replace(/<[^>]+>/g, " ");
          }}
        }});
        function FileReader(){{
          var self = this;
          this.readAsDataURL = function(f){{
            self.result = "data:text/markdown;base64," + (f.b64 || "IyB0ZXN0");
            setTimeout(function(){{ if (self.onload) self.onload(); }}, 5);
          }};
        }}
        """

    def run_dom(self, steps, replies, *, allow_confirm=True, html_text=None):
        extra = self._dom_extra(allow_confirm=allow_confirm)
        program = (
            DOM.replace("__SCRIPT__", extra + "\n" + ops_view._BOARD_SCRIPT + ops_view._OPS_SCRIPT)
            .replace("__STEPS__", steps)
            .replace("__REPLIES__", json.dumps(replies, ensure_ascii=False))
            .replace("__STORED__", "{}")
            .replace("__TREE__", json.dumps(tree_of(html_text or ai_page()), ensure_ascii=False))
        )
        done = subprocess.run([shutil.which("node"), "-e", program], capture_output=True, text=True, check=True, timeout=30)
        got = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertNotIn("crash", got, got.get("crash"))
        return got

    def test_interleaved_forms_preserve_sibling_inputs_and_file_node_without_reload_or_storage(self):
        steps = """
        var demoBox = qa("[data-code]").filter(function(b){ return b.getAttribute("data-code") === "DEMO"; })[0];
        var addForms = qa("form[data-ops=add]", demoBox);
        var nodeForm = addForms[0], metricForm = addForms[1];
        var upForm = q("form[data-ops=upload]", demoBox);
        var fileInput = q("input[type=file]", upForm);
        fileInput.files = [{name: "secret.md", size: 12, b64: "IyBzZWNyZXQ="}];
        q("[name=note]", upForm).value = "未提交的方向草稿";
        q("[name=text]", metricForm).value = "未提交的指标草稿";
        q("[name=target]", metricForm).value = "15篇";
        q("[name=text]", nodeForm).value = "已提交的节点";

        nodeForm.fire("submit");
        nodeForm.fire("submit");   // 连点第二次：在途锁必须挡住
        await tick(); await tick();

        report.sameFileNode = q("input[type=file]", upForm) === fileInput;
        report.fileCount = q("input[type=file]", upForm).files.length;
        report.metricText = q("[name=text]", metricForm).value;
        report.metricTarget = q("[name=target]", metricForm).value;
        report.nodeCleared = q("[name=text]", nodeForm).value;
        report.nodeRowsText = q("[data-ops-rows=node]", demoBox).innerHTML;
        report.storedKeys = Object.keys(stored);
        """
        replies = [{
            "ok": True,
            "j": {
                "ok": True,
                "message": "记下了",
                "receipt": {"code": "DEMO", "kind": "节点", "record_id": "recNEW1", "row_saved": True, "unfinished": []},
                "regions": {"code": "DEMO", "rows": {"node": "<table><tr><td>已提交的节点</td></tr></table>"}},
            },
        }]
        got = self.run_dom(steps, replies)
        self.assertEqual(len(got["calls"]), 1, "连续触发 submit 只能发出 1 次请求")
        self.assertFalse(got["reloaded"], "局部更新严禁整页重载")
        self.assertTrue(got["sameFileNode"] and got["fileCount"] == 1)
        self.assertEqual((got["metricText"], got["metricTarget"]), ("未提交的指标草稿", "15篇"))
        self.assertEqual(got["nodeCleared"], "")
        self.assertIn("已提交的节点", got["nodeRowsText"])
        self.assertEqual(got["storedKeys"], [], "敏感草稿绝不写入 sessionStorage")

    def test_upload_partial_failure_retries_only_unfinished_steps_and_blocks_file_read_double_submit(self):
        steps = """
        var demoBox = qa("[data-code]").filter(function(b){ return b.getAttribute("data-code") === "DEMO"; })[0];
        var upForm = q("form[data-ops=upload]", demoBox);
        var fileInput = q("input[type=file]", upForm);
        fileInput.files = [{name: "doc.md", size: 8, b64: "IyBkb2M="}];
        q("[name=note]", upForm).value = "阶段性方向";

        // 第 1 次：FileReader 异步读文件期间连点两次，只发 1 次；回执 file_stored=false, row_saved=true
        upForm.fire("submit");
        upForm.fire("submit");
        await new Promise(function(r){ setTimeout(r, 20); });
        report.after1Calls = calls.length;
        report.noteKept = q("[name=note]", upForm).value;

        // 第 2 次重试：自动带 resume_record_id 续传原行，回执 file_stored=true 但 desk 仍 partial
        upForm.fire("submit");
        await new Promise(function(r){ setTimeout(r, 20); });

        // 第 3 次重试：原文件与行均已落库，自动走 /api/ops/resend 只重试写作台
        upForm.fire("submit");
        await tick(); await tick();
        report.noteCleared = q("[name=note]", upForm).value;
        """
        replies = [
            {
                "ok": True,
                "j": {
                    "ok": True,
                    "stay": True,
                    "message": "这一行记下了，原文件没存进飞书、写作台也没收",
                    "receipt": {
                        "code": "DEMO", "record_id": "recUP1", "row_saved": True,
                        "file_stored": False, "desk_outcome": "failed", "desk_delivered": False,
                        "unfinished": ["file", "desk"],
                    },
                    "regions": {"code": "DEMO", "rows": {"files": "<table><tr><td>阶段性方向</td></tr></table>"}},
                },
            },
            {
                "ok": True,
                "j": {
                    "ok": True,
                    "stay": True,
                    "message": "1 个写作台项目交上去了，1 个没存上",
                    "receipt": {
                        "code": "DEMO", "record_id": "recUP1", "row_saved": True,
                        "file_stored": True, "desk_outcome": "partial", "desk_delivered": False,
                        "partial_desk": True, "unfinished": ["desk"],
                    },
                    "regions": {"code": "DEMO", "rows": {"files": "<table><tr><td>doc.md</td></tr></table>"}},
                },
            },
            {
                "ok": True,
                "j": {
                    "ok": True,
                    "message": "这份文件之前传过，没有重复整理",
                    "receipt": {
                        "code": "DEMO", "record_id": "recUP1", "row_saved": True,
                        "file_stored": True, "desk_outcome": "duplicate", "desk_delivered": True,
                        "duplicate_file": True, "unfinished": [],
                    },
                    "regions": {"code": "DEMO"},
                },
            },
        ]
        got = self.run_dom(steps, replies)
        self.assertEqual(got["after1Calls"], 1, "FileReader 读文件期间连点不重发")
        self.assertEqual(got["noteKept"], "阶段性方向")
        self.assertEqual([c["url"] for c in got["calls"]], ["/api/ops/upload", "/api/ops/upload", "/api/ops/resend"])
        self.assertNotIn("resume_record_id", got["calls"][0]["body"])
        self.assertEqual(got["calls"][1]["body"]["resume_record_id"], "recUP1")
        self.assertEqual(got["calls"][2]["body"], {"record_id": "recUP1"})
        self.assertEqual(got["noteCleared"], "")
        self.assertFalse(got["reloaded"])

    def test_http_400_partial_batch_removes_saved_rows_and_retries_only_remaining(self):
        steps = """
        q("button[data-ops-draft]").fire("click");
        await tick(); await tick();
        q("[name=day]", q("tr[data-kind=指标]", slot())).value = "2026-12-31";
        q("[data-draft-save]", slot()).fire("click");
        await tick(); await tick();
        report.leftAfter400 = rows().length;
        q("[data-draft-save]", slot()).fire("click");
        await tick(); await tick();
        report.slotChildren = slot().children.length;
        """
        replies = [
            {"ok": True, "j": DRAFT_OK},
            {
                "ok": False,
                "j": {
                    "error": "第 2 条写表受阻",
                    "results": [{"saved": True}, {"saved": False, "error": "稍后再存"}],
                    "regions": {"code": "DEMO", "rows": {"node": "<table><tr><td>交第一版方向给品牌</td></tr></table>"}},
                },
            },
            {
                "ok": True,
                "j": {
                    "ok": True,
                    "saved": 1,
                    "results": [{"saved": True}],
                    "message": "存进表了：1 个指标。",
                    "regions": {"code": "DEMO", "rows": {"metric": "<table><tr><td>爆贴</td></tr></table>"}},
                },
            },
        ]
        got = self.run_dom(steps, replies)
        self.assertEqual(got["leftAfter400"], 1, "HTTP 400 中已成功入库的第 1 条当场移除，不重复提交")
        self.assertEqual(len(got["calls"][2]["body"]["items"]), 1)
        self.assertEqual(got["calls"][2]["body"]["items"][0]["kind"], "指标")
        self.assertEqual(got["slotChildren"], 0)
        self.assertFalse(got["reloaded"])

    def test_dirty_draft_guards_logout_leave_project_jump_and_desk_switch(self):
        steps = """
        var demoBox = qa("[data-code]").filter(function(b){ return b.getAttribute("data-code") === "DEMO"; })[0];
        var addForm = qa("form[data-ops=add]", demoBox)[0];
        q("[name=text]", addForm).value = "未保存的节点";

        var prevented = [];
        function fireCancelable(el, type){
          var p = false;
          (el.listeners[type] || []).forEach(function(fn){ fn({preventDefault: function(){ p = true; }}); });
          prevented.push(p);
        }
        fireCancelable(q("form[action=\\"/logout\\"]"), "submit");
        var homeLink = qa("a[href]").filter(function(a){ return a.getAttribute("href") === "/"; })[0];
        fireCancelable(homeLink, "click");
        report.prevented = prevented;
        """
        got = self.run_dom(steps, [], allow_confirm=False)
        self.assertEqual(got["prevented"], [True, True], "有脏草稿且用户点取消时，阻止退出账号和离开页面")
        self.assertEqual(len(got["asked"]), 2)
        self.assertTrue(all("DEMO" in msg for msg in got["asked"]))

    def test_project_and_desk_code_switch_guard_and_http_200_error_receipt(self):
        # 1) HTTP 200 内含 status="error" 或 ok=false：不清空未落库输入、标记 error
        steps_err = """
        var demoBox = qa("[data-code]").filter(function(b){ return b.getAttribute("data-code") === "DEMO"; })[0];
        var nodeForm = qa("form[data-ops=add]", demoBox)[0];
        q("[name=text]", nodeForm).value = "待保护的草稿";
        nodeForm.fire("submit");
        await tick(); await tick();
        report.kept = q("[name=text]", nodeForm).value;
        report.state = q(".out", nodeForm).getAttribute("data-state");
        """
        got_err = self.run_dom(steps_err, [{"ok": True, "j": {"status": "error", "message": "AI 校验未通过"}}])
        self.assertEqual(got_err["kept"], "待保护的草稿")
        self.assertEqual(got_err["state"], "error")
        self.assertFalse(got_err["reloaded"])

        # 2) 切到另一个项目（#p-样例山庄）或切换当前项目 desk_code 时检测脏草稿
        from tests.test_ops import cn_page
        steps_sw = """
        var slBox = qa("[data-code]").filter(function(b){ return b.getAttribute("data-code") === "示例乐园第一期"; })[0];
        q("[name=text]", qa("form[data-ops=add]", slBox)[0]).value = "乐园未存节点";
        var deskForm = q("form[data-ops=desk_code]", slBox);
        deskForm.fire("submit");
        var jumpOther = qa("a[href]").filter(function(a){ return a.getAttribute("href") === "#p-样例山庄"; })[0];
        var jumpPrevented = false;
        (jumpOther.listeners.click || []).forEach(function(fn){ fn({preventDefault: function(){ jumpPrevented = true; }}); });
        report.jumpPrevented = jumpPrevented;
        """
        got_sw = self.run_dom(steps_sw, [], allow_confirm=False, html_text=cn_page())
        self.assertEqual(got_sw["calls"], [], "用户取消切换写作台代号时不发请求")
        self.assertTrue(got_sw["jumpPrevented"], "用户取消跨项目跳转时留在原项目")
        self.assertEqual(len(got_sw["asked"]), 2)

    def test_cross_project_upload_anchor_guard_and_transient_502_keeps_retry(self):
        # 带 gaps 的页面会渲染 #up-DEMO2 的「去传文件」锚点；DEMO 有脏草稿时跳去 DEMO2 必须拦截，跳去自身 #up-DEMO 不拦截
        statuses = {
            "DEMO": ops_desk.DeskStatus(ok=True, projects=(
                ops_desk.DeskProject("示例一", ops_desk.Card(status="ready", version=1, gaps=("缺方向",))),
            )),
            "DEMO2": ops_desk.DeskStatus(ok=True, projects=(
                ops_desk.DeskProject("示例二", ops_desk.Card(status="ready", version=1, gaps=("缺知识",))),
            )),
        }
        html_with_gaps = page(desk=statuses)
        steps = """
        var demoBox = qa("[data-code]").filter(function(b){ return b.getAttribute("data-code") === "DEMO"; })[0];
        q("[name=text]", qa("form[data-ops=add]", demoBox)[0]).value = "未存节点";
        var selfUp = qa("a[href]").filter(function(a){ return a.getAttribute("href") === "#up-DEMO"; })[0];
        var otherUp = qa("a[href]").filter(function(a){ return a.getAttribute("href") === "#up-DEMO2"; })[0];
        var selfPrev = false, otherPrev = false;
        (selfUp.listeners.click || []).forEach(function(fn){ fn({preventDefault: function(){ selfPrev = true; }}); });
        (otherUp.listeners.click || []).forEach(function(fn){ fn({preventDefault: function(){ otherPrev = true; }}); });
        report.selfPrev = selfPrev;
        report.otherPrev = otherPrev;
        """
        got = self.run_dom(steps, [], allow_confirm=False, html_text=html_with_gaps)
        self.assertFalse(got["selfPrev"], "跳往自身项目的 #up-DEMO 不应误拦")
        self.assertTrue(got["otherPrev"], "DEMO 有脏草稿时点 #up-DEMO2 必须确认保护")
        self.assertEqual(len(got["asked"]), 1)

    def test_same_section_concurrent_mutations_serialize_and_reject_older_revision(self):
        steps = """
        var demoBox = qa("[data-code]").filter(function(b){ return b.getAttribute("data-code") === "DEMO"; })[0];
        var nodeHolder = q("[data-ops-rows=node]", demoBox);
        var editForm = q("form[data-ops=edit]", nodeHolder);
        var addForm = qa("form[data-ops=add]", demoBox)[0];

        // 模拟自定义慢/快交错 fetch：同小节必须排队串行发出，且即便回包携带旧 revision 也绝不回盖新版快照
        var resolvers = [];
        fetch = function(url, opts){
          var b = JSON.parse(opts.body);
          calls.push({url: url, body: b});
          return new Promise(function(resolve){ resolvers.push(resolve); });
        };

        q("[name=text]", editForm).value = "改后节点一";
        q("[name=text]", addForm).value = "新增节点二";
        editForm.fire("submit");
        addForm.fire("submit");
        await tick();
        report.inflightBeforeFirstFinish = calls.length;

        // 第 1 个请求（edit，revision=2）完成，自动放行第 2 个请求（add）
        resolvers[0]({ok: true, status: 200, json: async function(){
          return {
            ok: true, message: "改好了",
            regions: {code: "DEMO", revision: 2, rows: {node: "<table><tr><td>改后节点一</td></tr></table>"}}
          };
        }});
        await tick(); await tick();
        report.inflightAfterFirstFinish = calls.length;

        // 若第 2 个回包意外带了更老的 revision=1，canApplySlot 必须拒绝用旧快照覆盖 revision=2
        resolvers[1]({ok: true, status: 200, json: async function(){
          return {
            ok: true, message: "记下了",
            regions: {code: "DEMO", revision: 1, rows: {node: "<table><tr><td>过期旧快照</td></tr></table>"}}
          };
        }});
        await tick(); await tick();
        report.afterStaleRev = q("[data-ops-rows=node]", demoBox).innerHTML;

        // 正常递增 revision=3 则正常更新为最新快照
        q("[name=text]", addForm).value = "新增节点三";
        addForm.fire("submit");
        await tick();
        resolvers[2]({ok: true, status: 200, json: async function(){
          return {
            ok: true, message: "记下了",
            regions: {code: "DEMO", revision: 3, rows: {node: "<table><tr><td>改后节点一</td><td>新增节点三</td></tr></table>"}}
          };
        }});
        await tick(); await tick();
        report.afterFreshRev = q("[data-ops-rows=node]", demoBox).innerHTML;
        """
        got = self.run_dom(steps, [])
        self.assertEqual(got["inflightBeforeFirstFinish"], 1, "同小节并发提交必须串行排队，第 1 个未回前不发第 2 个")
        self.assertEqual(got["inflightAfterFirstFinish"], 2, "第 1 个完成后自动推进发送第 2 个")
        self.assertIn("改后节点一", got["afterStaleRev"])
        self.assertNotIn("过期旧快照", got["afterStaleRev"], "低 revision 旧快照绝不能回盖高 revision 新快照")
        self.assertIn("新增节点三", got["afterFreshRev"])

    def test_revision_resets_on_restart_and_advances(self):
        steps = """
        var box = qa("[data-code]").filter(function(b){ return b.getAttribute("data-code") === "DEMO"; })[0];
        var form = qa("form[data-ops=add]", box)[0];
        report.history = [];
        for (var i = 0; i < 3; i++) {
          q("[name=text]", form).value = "新节点" + i;
          form.fire("submit");
          await tick(); await tick();
          report.history.push(q("[data-ops-rows=node]", box).innerHTML);
        }
        """
        replies = [{"ok": True, "j": {"ok": True, "message": "记下了", "regions": {
            "code": "DEMO", "instance": server, "revision": revision, "rows": {"node": value}}}}
            for server, revision, value in [("a", 92, "重启前"), ("b", 1, "重启后"), ("b", 2, "第二次")]]
        self.assertEqual(self.run_dom(steps, replies)["history"], ["重启前", "重启后", "第二次"])

    def test_upload_pending_receipt_retained_when_edit_is_undone(self):
        steps = """
        var demoBox = qa("[data-code]").filter(function(b){ return b.getAttribute("data-code") === "DEMO"; })[0];
        var upForm = q("form[data-ops=upload]", demoBox);
        var fileInput = q("input[type=file]", upForm);
        fileInput.files = [{name: "doc.md", size: 8, b64: "IyBkb2M="}];
        var noteEl = q("[name=note]", upForm);
        noteEl.value = "原始说明";

        // 第 1 次上传：行与附件均已落库，但写作台暂未收下（unfinished=["desk"]）
        upForm.fire("submit");
        await new Promise(function(r){ setTimeout(r, 20); });

        // 临时改了 note（触发 input）又撤回成原始说明（再次触发 input）
        noteEl.value = "临时改一下";
        noteEl.fire("input");
        // 未撤回前切走属于新脏草稿，离开应提示
        var logoutForm = q("form[action=\\"/logout\\"]");
        var dirtyWhileEdited = false;
        (logoutForm.listeners.submit || []).forEach(function(fn){ fn({preventDefault: function(){ dirtyWhileEdited = true; }}); });
        report.dirtyWhileEdited = dirtyWhileEdited;

        noteEl.value = "原始说明";
        noteEl.fire("input");

        // 点「重试未完成步骤」按钮：指纹恢复一致，必须走 /api/ops/resend 而非重建新行
        var retryBtn = q("[data-ops-retry-step]", upForm);
        retryBtn.fire("click");
        await tick(); await tick();
        report.noteCleared = noteEl.value;
        """
        replies = [
            {
                "ok": True,
                "j": {
                    "ok": True,
                    "stay": True,
                    "message": "文件已存，交给写作台没成功",
                    "receipt": {
                        "code": "DEMO", "record_id": "recUP9", "row_saved": True,
                        "file_stored": True, "desk_outcome": "failed", "desk_delivered": False,
                        "unfinished": ["desk"],
                    },
                    "regions": {"code": "DEMO", "revision": 1, "rows": {"files": "<table><tr><td>doc.md</td></tr></table>"}},
                },
            },
            {
                "ok": True,
                "j": {
                    "ok": True,
                    "message": "已交给写作台",
                    "receipt": {
                        "code": "DEMO", "record_id": "recUP9", "row_saved": True,
                        "file_stored": True, "desk_outcome": "queued", "desk_delivered": True,
                        "unfinished": [],
                    },
                    "regions": {"code": "DEMO", "revision": 2},
                },
            },
        ]
        got = self.run_dom(steps, replies, allow_confirm=False)
        self.assertTrue(got["dirtyWhileEdited"], "改成新内容未撤回时仍受脏草稿保护")
        self.assertEqual([c["url"] for c in got["calls"]], ["/api/ops/upload", "/api/ops/resend"],
                         "撤回临时编辑后点击重试必须走 /api/ops/resend，绝不新建重复行")
        self.assertEqual(got["calls"][1]["body"], {"record_id": "recUP9"})
        self.assertEqual(got["noteCleared"], "")


if __name__ == "__main__":
    unittest.main()
