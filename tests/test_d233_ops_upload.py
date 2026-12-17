"""D-233 U3（O3）：运营页上传、清除和失败后续传。

钉的是 `xhsearch/ops_view.py` 里的上传表单（SSR）和 `_OPS_SCRIPT`（真跑一遍 node，假 DOM）。
后端 `ops.py` 的校验口径和消息一个字不动：页面这一头只是照同一套规则先就地指出、零提交。

全部离线、零第三方依赖；表名 / 代号都是合成样例（DEMO / DEMO2）。
"""

import json
import re
import shutil
import unittest

from tests import test_ops_drafts as _drafts
from tests.test_ops import block, content, page, primaries
from tests.test_ops_ai import ai_page
from xhsearch import ops, ops_view, project_notes as pn

HINT = "支持 PDF、Word（.docx）、TXT、Markdown，10 MB 以内"


class TestUploadFormMarkup(unittest.TestCase):
    """SSR：文件选择、粘贴、日期、方向说明都还在；已选文件旁边多一个「清除」；按钮和说明在 `.upload-foot` 里。"""

    def setUp(self):
        self.part = block(page(), "DEMO")

    def test_the_form_still_has_file_paste_day_and_note(self):
        self.assertIn("<form data-ops=upload id='up-DEMO'>", self.part)
        self.assertIn("data-pick-file", self.part)
        self.assertIn("<input type=file name=file hidden accept='.pdf,.docx,.md,.txt' aria-label=文件>", self.part)
        self.assertIn("<textarea name=paste", self.part)
        self.assertIn("type=date name=day", self.part)
        self.assertIn("placeholder='一句话说明（方向必填，100 字以内）'", self.part)

    def test_chosen_file_shows_its_name_and_a_clear_button(self):
        self.assertIn("<span class=muted data-file-name>还没选文件</span>", self.part)
        self.assertIn("<button type=button class=sm data-clear-file hidden>清除</button>", self.part,
                      "没选文件时「清除」不占地方")

    def test_footer_is_a_flat_primary_button_with_the_supported_formats_on_the_right(self):
        self.assertIn("<div class=upload-foot><button type=submit class='sm primary'>上传</button>", self.part)
        self.assertIn(f"<span class='mn-line muted upload-hint'>{HINT}</span></div>", self.part)
        self.assertNotIn("能传 PDF、Word（.docx）、TXT、Markdown，10 MB 以内。", self.part, "旧的那句换成新的")
        self.assertEqual(len(primaries(re.sub(r"<template\b.*?</template>", "", self.part, flags=re.S))), 1,
                         "还是只有「上传」一个填色按钮")

    def test_every_field_has_its_own_place_to_point_at(self):
        for name in ("day", "note", "file", "paste"):
            with self.subTest(field=name):
                self.assertIn(f"<p class='mn-line field-err' data-err={name} hidden></p>", self.part)

    def test_footer_style_gives_the_button_at_least_88px_and_stays_flat(self):
        css = re.sub(r"/\*.*?\*/", "", ops_view._OPS_STYLE, flags=re.S)
        self.assertIn(".upload-foot{display:flex;flex-wrap:wrap", css, "窄屏换行")
        self.assertRegex(css, r"\.upload-foot button\.primary\{[^}]*min-width:88px")
        self.assertRegex(css, r"\.upload-foot button\.primary\{[^}]*box-shadow:none")
        self.assertRegex(css, r"\.upload-foot button\.primary\{[^}]*background-image:none")
        self.assertIn(".field-err[hidden]{display:none}", css)
        # D-235：两段回执另起一行，没送达写作台那一段醒目；「比平时稍久」是次要色。
        self.assertIn(".ops-receipt{display:block;margin-top:4px}", css)
        self.assertIn(".ops-receipt [data-state=fail]{color:var(--warning-deep);font-weight:600}", css)
        self.assertIn(".ops-slow{color:var(--t3)}", css)
        self.assertIn(f"<style>{ops_view._OPS_STYLE}</style>", page(), "样式跟着这一页走，不动共用的样式表")

    def test_no_new_write_request_is_added(self):
        urls = set(re.findall(r'"(/api/[a-z_/-]+)"', ops_view._OPS_SCRIPT))
        self.assertEqual(urls, {"/api/ops/", "/api/ops/upload", "/api/ops/resend", "/api/ops/delete",
                                "/api/ops/files_column", "/api/ops/draft", "/api/ops/add_many",
                                "/api/ops/tables_create", "/api/projects/notes_table"})


@unittest.skipUnless(shutil.which("node"), "没装 node")
class TestUploadScript(unittest.TestCase):
    """真跑一遍 `_OPS_SCRIPT` 的上传那一段（页面是真渲染出来的，DOM 是假的）。"""

    run_dom = _drafts.TestOpsDraftPreservationScript.run_dom
    _dom_extra = _drafts.TestOpsDraftPreservationScript._dom_extra

    HEAD = """
    var demoBox = qa("[data-code]").filter(function(b){ return b.getAttribute("data-code") === "DEMO"; })[0];
    var upForm = q("form[data-ops=upload]", demoBox);
    var fileInput = q("input[type=file]", upForm);
    var noteEl = q("[name=note]", upForm);
    var dayEl = q("[name=day]", upForm);
    var pasteEl = q("[name=paste]", upForm);
    var labelEl = q("[data-file-name]", upForm);
    var clearBtn = q("[data-clear-file]", upForm);
    function errs(){
      var o = {};
      ["day", "note", "file", "paste"].forEach(function(n){
        var e = q("[data-err=" + n + "]", upForm);
        o[n] = e ? (e.hidden ? "" : e.textContent) : null;
      });
      return o;
    }
    function chosen(){ return fileInput.files && fileInput.files.length ? fileInput.files[0].name : ""; }
    function pick(name, size, b64){ fileInput.files = [{name: name, size: size, b64: b64 || "IyBh"}]; fileInput.fire("change"); }
    """

    # ---------------------------------------------------------------- 无效输入：就地指出、零提交

    def test_invalid_input_points_at_the_field_and_submits_nothing(self):
        steps = self.HEAD + """
        upForm.fire("submit");                                   // 什么都没填
        report.blank = {calls: calls.length, errs: errs()};

        pick("plan.md", 8);
        noteEl.value = "";
        upForm.fire("submit");                                   // 方向缺说明
        report.noNote = {calls: calls.length, errs: errs()};

        noteEl.value = "周方向说明";
        dayEl.value = "";
        upForm.fire("submit");                                   // 日期空着
        report.noDay = {calls: calls.length, errs: errs()};

        dayEl.value = "下周三";
        upForm.fire("submit");                                   // 日期读不懂
        report.badDay = {calls: calls.length, errs: errs()};

        dayEl.value = "2026-12-11";
        pick("plan.exe", 8);
        upForm.fire("submit");                                   // 格式不符
        report.badExt = {calls: calls.length, errs: errs()};

        pick("big.pdf", 10485761);
        upForm.fire("submit");                                   // 超过 10 MB
        report.tooBig = {calls: calls.length, errs: errs()};

        pick("edge.pdf", 10485760);                              // 恰好 10 MB：能传
        upForm.fire("submit");
        await new Promise(function(r){ setTimeout(r, 20); });
        report.edge = {calls: calls.length, name: calls[0] ? calls[0].body.filename : ""};
        """
        got = self.run_dom(steps, [{"ok": True, "j": {"ok": True, "message": "已交给写作台"}}])
        self.assertEqual(got["blank"], {"calls": 0, "errs": {"day": "", "note": "一句话说明空着",
                                                           "file": "选一个文件，或者把文字粘贴进来", "paste": ""}},
                         got["blank"])
        self.assertEqual(got["noNote"]["calls"], 0)
        self.assertEqual(got["noNote"]["errs"]["note"], "一句话说明空着", got["noNote"])
        self.assertEqual(got["noDay"]["calls"], 0)
        self.assertEqual(got["noDay"]["errs"]["day"], "日期空着", got["noDay"])
        self.assertEqual(got["badDay"]["calls"], 0)
        self.assertEqual(got["badDay"]["errs"]["day"], "日期读不懂：写成 2026-12-20 或 12-20", got["badDay"])
        self.assertEqual(got["badExt"]["calls"], 0)
        self.assertEqual(got["badExt"]["errs"]["file"], "只收 .pdf .docx .md .txt 文件", got["badExt"])
        self.assertEqual(got["tooBig"]["calls"], 0)
        self.assertEqual(got["tooBig"]["errs"]["file"], "文件超过 10 MB", got["tooBig"])
        self.assertEqual(got["edge"], {"calls": 1, "name": "edge.pdf"}, "恰好到上限的照传")

    def test_a_note_longer_than_a_hundred_chars_points_at_the_note(self):
        steps = self.HEAD + """
        pick("plan.md", 8);
        noteEl.value = new Array(102).join("字");
        upForm.fire("submit");
        report.errs = errs(); report.ncalls = calls.length;
        """
        got = self.run_dom(steps, [])
        self.assertEqual(got["ncalls"], 0)
        self.assertEqual(got["errs"]["note"], "一句话说明最多 100 个字，现在 101 个", got["errs"])

    def test_paste_longer_than_the_desk_limit_points_at_the_paste_box(self):
        steps = self.HEAD + """
        noteEl.value = "周方向说明";
        pasteEl.value = new Array(40002).join("字");
        upForm.fire("submit");
        report.errs = errs(); report.ncalls = calls.length;
        """
        got = self.run_dom(steps, [])
        self.assertEqual(got["ncalls"], 0)
        self.assertEqual(got["errs"]["paste"], "粘贴的文字有 40001 字，写作台一次最多收 4 万字，请删减后再传", got["errs"])

    # ---------------------------------------------------------------- 清除

    def test_clear_only_clears_the_file(self):
        steps = self.HEAD + """
        pick("plan.md", 8);
        noteEl.value = "保留的说明";
        dayEl.value = "2026-12-11";
        report.before = {label: labelEl.textContent, clearHidden: clearBtn.hidden, files: chosen()};
        clearBtn.fire("click");
        report.after = {label: labelEl.textContent, clearHidden: clearBtn.hidden, files: chosen(),
                        note: noteEl.value, day: dayEl.value, paste: pasteEl.value, calls: calls.length};
        """
        got = self.run_dom(steps, [])
        self.assertEqual(got["before"], {"label": "plan.md", "clearHidden": False, "files": "plan.md"})
        self.assertEqual(got["after"], {"label": "还没选文件", "clearHidden": True, "files": "",
                                        "note": "保留的说明", "day": "2026-12-11", "paste": "", "calls": 0},
                         "清除只清文件，别的输入一个字不动，也不发请求")

    # ---------------------------------------------------------------- 二选一

    def test_pasting_while_a_file_is_chosen_asks_first_and_keeps_both_on_cancel(self):
        steps = self.HEAD + """
        pick("plan.md", 8);
        noteEl.value = "说明";
        confirm = function(t){ asked.push(t); return false; };
        pasteEl.value = "粘贴的字";
        pasteEl.fire("input");
        report.cancel = {asked: asked.slice(), paste: pasteEl.value, files: chosen(), label: labelEl.textContent};
        confirm = function(t){ asked.push(t); return true; };
        pasteEl.value = "粘贴的字";
        pasteEl.fire("input");
        report.ok = {asked: asked.slice(), paste: pasteEl.value, files: chosen(), label: labelEl.textContent,
                     note: noteEl.value};
        """
        got = self.run_dom(steps, [])
        self.assertEqual(len(got["cancel"]["asked"]), 1, "先明确问一句")
        self.assertIn("二选一", got["cancel"]["asked"][0])
        self.assertEqual((got["cancel"]["paste"], got["cancel"]["files"], got["cancel"]["label"]),
                         ("", "plan.md", "plan.md"), "取消：文件、粘贴都留原值")
        self.assertEqual(len(got["ok"]["asked"]), 2)
        self.assertEqual((got["ok"]["paste"], got["ok"]["files"], got["ok"]["label"], got["ok"]["note"]),
                         ("粘贴的字", "", "还没选文件", "说明"), "确认：只清文件，别的输入不动")

    def test_choosing_a_file_while_paste_has_text_asks_first_and_keeps_both_on_cancel(self):
        steps = self.HEAD + """
        pick("first.md", 8);
        pasteEl.value = "已经粘贴的字";
        confirm = function(t){ asked.push(t); return false; };
        pick("second.md", 9);
        report.cancel = {asked: asked.slice(), paste: pasteEl.value, files: chosen(), label: labelEl.textContent};
        confirm = function(t){ asked.push(t); return true; };
        pick("third.md", 10);
        report.ok = {asked: asked.slice(), paste: pasteEl.value, files: chosen(), label: labelEl.textContent};
        """
        got = self.run_dom(steps, [])
        self.assertEqual(len(got["cancel"]["asked"]), 1)
        self.assertIn("二选一", got["cancel"]["asked"][0])
        self.assertEqual((got["cancel"]["paste"], got["cancel"]["files"], got["cancel"]["label"]),
                         ("已经粘贴的字", "first.md", "first.md"), "取消：原来的文件、粘贴都留着")
        self.assertEqual((got["ok"]["paste"], got["ok"]["files"], got["ok"]["label"]),
                         ("", "third.md", "third.md"), "确认：只清粘贴，文件换成新选的")

    # ---------------------------------------------------------------- 提交中

    def test_double_click_while_submitting_sends_one_request(self):
        steps = self.HEAD + """
        pick("plan.md", 8);
        noteEl.value = "说明";
        upForm.fire("submit");
        upForm.fire("submit");
        upForm.fire("submit");
        await new Promise(function(r){ setTimeout(r, 20); });
        report.ncalls = calls.length;
        report.kept = {note: noteEl.value, files: chosen()};
        """
        got = self.run_dom(steps, [{"ok": True, "j": {"ok": True, "message": "好了"}, "hold": True}])
        self.assertEqual(got["ncalls"], 1, "读文件、提交中连点都只发 1 次")
        self.assertEqual(got["kept"], {"note": "说明", "files": "plan.md"})

    # ---------------------------------------------------------------- 分开反馈、两种部分成功

    def test_saved_and_delivered_are_reported_separately(self):
        steps = self.HEAD + """
        pick("plan.md", 8);
        noteEl.value = "说明";
        upForm.fire("submit");
        await new Promise(function(r){ setTimeout(r, 20); });
        var box = q("[data-ops-receipt]", upForm);
        report.receipt = box ? qa("[data-receipt]", box).map(function(s){ return s.getAttribute("data-receipt") + "=" + s.textContent; }) : null;
        report.states = box ? qa("[data-receipt]", box).map(function(s){ return s.getAttribute("data-state"); }) : null;
        report.cleared = {note: noteEl.value, files: chosen(), label: labelEl.textContent};
        """
        reply = {"ok": True, "j": {"ok": True, "message": "已交给写作台", "receipt": {
            "code": "DEMO", "record_id": "recA1", "row_saved": True, "file_stored": True,
            "desk_outcome": "queued", "desk_delivered": True, "unfinished": []},
            "regions": {"code": "DEMO", "revision": 1}}}
        got = self.run_dom(steps, [reply])
        self.assertEqual(got["receipt"], ["row=已存表", "desk=已送达写作台"], got["receipt"])
        self.assertEqual(got["states"], ["ok", "ok"])
        self.assertEqual(got["cleared"], {"note": "", "files": "", "label": "还没选文件"},
                         "全部完成且指纹没变才清空")

    def test_file_stored_but_desk_not_delivered_retries_through_resend_only(self):
        steps = self.HEAD + """
        pick("plan.md", 8);
        noteEl.value = "说明";
        upForm.fire("submit");
        await new Promise(function(r){ setTimeout(r, 20); });
        report.first = {receipt: qa("[data-receipt]", upForm).map(function(s){ return s.getAttribute("data-receipt") + "=" + s.textContent; }),
                        states: qa("[data-receipt]", upForm).map(function(s){ return s.getAttribute("data-state"); }),
                        note: noteEl.value, files: chosen()};
        q("[data-ops-retry-step]", upForm).fire("click");
        await tick(); await tick();
        report.urls = calls.map(function(c){ return c.url; });
        report.second = {body: calls[1].body, note: noteEl.value, files: chosen(),
                         receipt: qa("[data-receipt]", upForm).map(function(s){ return s.getAttribute("data-receipt") + "=" + s.textContent; })};
        """
        replies = [
            {"ok": True, "j": {"ok": True, "stay": True, "message": "文件已存，交给写作台没成功", "receipt": {
                "code": "DEMO", "record_id": "recB1", "row_saved": True, "file_stored": True,
                "desk_outcome": "failed", "desk_delivered": False, "unfinished": ["desk"]},
                "regions": {"code": "DEMO", "revision": 1}}},
            {"ok": True, "j": {"ok": True, "message": "已交给写作台", "receipt": {
                "code": "DEMO", "record_id": "recB1", "row_saved": True, "file_stored": True,
                "desk_outcome": "queued", "desk_delivered": True, "unfinished": []},
                "regions": {"code": "DEMO", "revision": 2}}},
        ]
        got = self.run_dom(steps, replies)
        self.assertEqual(got["first"]["receipt"], ["row=已存表", "desk=没送达写作台"], got["first"])
        self.assertEqual(got["first"]["states"], ["ok", "fail"], "没送达写作台那一段标 fail（样式上用警示色）")
        self.assertEqual((got["first"]["note"], got["first"]["files"]), ("说明", "plan.md"), "失败保留输入")
        self.assertEqual(got["urls"], ["/api/ops/upload", "/api/ops/resend"])
        self.assertEqual(got["second"]["body"], {"record_id": "recB1"})
        self.assertEqual(got["second"]["receipt"], ["row=已存表", "desk=已送达写作台"])

    def test_file_not_stored_resumes_the_original_body_without_touching_later_edits(self):
        steps = self.HEAD + """
        var resolvers = [];
        fetch = function(url, opts){
          calls.push({url: url, body: JSON.parse(opts.body)});
          return new Promise(function(resolve){ resolvers.push(resolve); });
        };
        pick("first.md", 8);
        noteEl.value = "第一份说明";
        upForm.fire("submit");
        await new Promise(function(r){ setTimeout(r, 20); });
        // 在途 / 失败以后用户又改了输入：换文件、改说明。
        pick("second.md", 9);
        noteEl.value = "第二份未发说明";
        resolvers[0]({ok: true, status: 200, json: async function(){ return {
          ok: true, stay: true, message: "行已记下，附件没存成", receipt: {
            code: "DEMO", record_id: "recC1", row_saved: true, file_stored: false,
            desk_outcome: "queued", desk_delivered: true, unfinished: ["file"]},
          regions: {code: "DEMO", revision: 1}}; }});
        await tick(); await tick();
        report.afterFirst = {note: noteEl.value, files: chosen(),
                             receipt: qa("[data-receipt]", upForm).map(function(s){ return s.getAttribute("data-receipt") + "=" + s.textContent; })};
        q("[data-ops-retry-step]", upForm).fire("click");
        await tick();
        resolvers[1]({ok: true, status: 200, json: async function(){ return {
          ok: true, message: "补传好了", receipt: {
            code: "DEMO", record_id: "recC1", row_saved: true, file_stored: true,
            desk_outcome: "queued", desk_delivered: true, unfinished: []},
          regions: {code: "DEMO", revision: 2}}; }});
        await tick(); await tick();
        report.urls = calls.map(function(c){ return c.url; });
        report.resume = calls[1].body;
        report.afterRetry = {note: noteEl.value, files: chosen()};
        """
        got = self.run_dom(steps, [])
        self.assertEqual(got["afterFirst"], {"note": "第二份未发说明", "files": "second.md",
                                             "receipt": ["row=已存表", "desk=已送达写作台"]}, got["afterFirst"])
        self.assertEqual(got["urls"], ["/api/ops/upload", "/api/ops/upload"])
        self.assertEqual(got["resume"]["filename"], "first.md", "续传的是原来那一份")
        self.assertEqual(got["resume"]["note"], "第一份说明", "原请求体原样")
        self.assertEqual(got["resume"]["resume_record_id"], "recC1")
        self.assertTrue(got["resume"]["skip_desk"], "已经送达过：不再送写作台")
        self.assertEqual(got["afterRetry"], {"note": "第二份未发说明", "files": "second.md"},
                         "指纹变了：不清空用户后来改的输入")

    # ---------------------------------------------------------------- 网络断开：结果未知

    def test_a_dropped_connection_never_resends_and_offers_a_read_only_check(self):
        steps = self.HEAD + """
        fetch = function(url, opts){ calls.push({url: url, body: JSON.parse(opts.body)});
          return Promise.reject(new Error("net")); };
        pick("plan.md", 8);
        noteEl.value = "说明";
        upForm.fire("submit");
        await new Promise(function(r){ setTimeout(r, 20); });
        var verify = q("[data-ops-verify]", upForm);
        report.state = {calls: calls.length, out: q(".out", upForm).textContent,
                        verify: verify ? verify.textContent : "",
                        retry: !!q("[data-ops-retry-step]", upForm),
                        note: noteEl.value, files: chosen()};
        if (verify) verify.fire("click");
        report.afterVerify = {calls: calls.length, reloaded: reloaded};
        """
        got = self.run_dom(steps, [])
        self.assertEqual(got["state"]["calls"], 1, "只发过那 1 次，绝不自动重发")
        self.assertIn("说不准", got["state"]["out"])
        self.assertEqual(got["state"]["verify"], "刷新这一页核实")
        self.assertFalse(got["state"]["retry"], "结果未知时不给「重试」")
        self.assertEqual((got["state"]["note"], got["state"]["files"]), ("说明", "plan.md"), "失败保留输入")
        self.assertEqual(got["afterVerify"], {"calls": 1, "reloaded": True}, "核实只读：不发写请求")


if __name__ == "__main__":
    unittest.main()
