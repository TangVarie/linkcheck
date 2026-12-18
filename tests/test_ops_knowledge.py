"""运营面板「行业知识」页（/ops/knowledge，2026-12-18）：写作台客户端那两个方法（ops_desk.Desk.knowledge /
knowledge_act、parse_knowledge）、面板这头收拾表单和转一手（ops_knowledge）、页面（knowledge_view）、两条路由（panel）。

全部离线：写作台是注入的假 `send`。钥匙、地址、名字、条目都是编的。
"""

import json
import re
import threading
import unittest
import urllib.parse
from unittest import mock

from xhsearch import knowledge_view, ops_desk, ops_knowledge, ops_view, panel, summary, transport
from tests.test_ops_desk import TOKEN, URL, Clock, FakeSend
from tests.test_portal import GOOD_PASSWORD, NoRedirect, no_network

import urllib.error
import urllib.request

NAME = "示例同事"
SECRET_TEXT = "只在条目里出现的一句话"

LIMITS = {"title": 40, "tag": 30, "caution": 160, "pack_title": 20, "project_packs": 5}
KINDS = ["概念", "规则", "方法"]
REVIEWED = {"key": "e-1", "status": "reviewed", "kind": "规则", "title": "示例规则", "tags": {"体系": "甲"},
            "aliases": ["别名一", "简称"], "points": ["要点一", "要点二"], "caution": "别说成一定",
            "sources": [{"name": "官网说明", "url": "https://example.com/a"},
                        {"name": "坏链接", "url": "javascript:alert(1)"}],
            "sayable": "yes", "as_of": "2026", "revision": 3, "updated_by": "示例甲",
            "updated_at": "2026-12-18T07:02:00+00:00", "created_by": "示例乙", "reviewed_by": "示例甲", "problems": []}
DRAFT = {"key": "e-2", "status": "draft", "kind": "方法", "title": "待核的一条", "tags": {}, "aliases": ["x"],
         "points": [], "caution": "", "sources": [], "sayable": "careful", "as_of": "2026", "revision": 1,
         "updated_by": "示例乙", "updated_at": "2026-12-18T08:30:00Z", "problems": ["要点至少一条"]}
RETIRED = dict(DRAFT, key="e-3", status="retired", title="退役的一条", problems=[])
PACK = {"pack": "demo_pack", "title": "示例行业", "facets": ["体系", "科目"],
        "counts": {"draft": 1, "reviewed": 1, "retired": 1}}
CODES = [{"code": "DEMO", "projects": 2, "packs": {"demo_pack": 1}},
         {"code": "DEMO2", "projects": 1, "packs": {"demo_pack": 1}},
         {"code": "DEMO3", "projects": 3, "packs": {}}]


def overview(*, on=True, packs=(PACK,), codes=CODES):
    return {"on": on, "kinds": KINDS, "limits": LIMITS, "packs": list(packs), "codes": list(codes)}


def with_detail(entries=(REVIEWED, DRAFT, RETIRED), **kw):
    return dict(overview(**kw), pack_detail=dict(PACK, entries=list(entries)))


def desk(send, logs=None):
    return ops_desk.Desk(URL, TOKEN, send=send, clock=Clock(),
                         log=(logs.append if logs is not None else (lambda *_: None)))


def render(data=None, *, outcome=ops_desk.OK, message="", desk_on=True, **kw):
    reply = ops_desk.Knowledge(outcome, message, data=data) if desk_on else None
    return knowledge_view.page(reply=reply, desk_on=desk_on, csrf="tok", **kw)


def body_of(html):
    """顶栏下面的正文（不含样式表和脚本）。"""
    return html.split("<div class=content>", 1)[1].split("<script>", 1)[0]


def save_payload(**over):
    payload = {"action": "save", "editor": f"  {NAME} ", "pack": "demo_pack", "key": "", "base_revision": 0,
               "publish": True, "junk": "x",
               "entry": {"title": "标题", "kind": "规则", "tags": {"体系": "甲"}, "aliases": "别名",
                         "points": "要点一\n要点二", "caution": "", "sources": "官网 | https://example.com",
                         "sayable": "yes", "as_of": "2026", "extra": "drop"}}
    payload.update(over)
    return payload


# ---------- 写作台客户端 ----------


class TestDeskClient(unittest.TestCase):
    def test_get_carries_pack_and_key_and_the_key(self):
        send = FakeSend((200, with_detail()))
        got = desk(send).knowledge(pack="demo_pack", key="e-1")
        self.assertEqual(got.outcome, ops_desk.OK)
        self.assertEqual(got.data["pack_detail"]["title"], "示例行业")
        call = send.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(call["url"], URL + "/ops/knowledge?pack=demo_pack&key=e-1")
        self.assertEqual(call["headers"].get("Authorization"), f"Bearer {TOKEN}")
        self.assertEqual(call["timeout"], ops_desk.KNOWLEDGE_TIMEOUT)

    def test_get_without_pack_has_no_query(self):
        send = FakeSend((200, overview()))
        desk(send).knowledge()
        self.assertEqual(send.calls[0]["url"], URL + "/ops/knowledge")

    def test_post_sends_the_cleaned_payload(self):
        send = FakeSend((200, {"ok": True, "message": "存好了，写手下一次写就用上", "entry": REVIEWED}))
        got = desk(send).knowledge_act({"action": "save", "editor": NAME})
        self.assertEqual((got.outcome, got.message), (ops_desk.OK, "存好了，写手下一次写就用上"))
        self.assertEqual(send.calls[0]["method"], "POST")
        self.assertEqual(json.loads(send.calls[0]["body"]), {"action": "save", "editor": NAME})

    def test_too_big_is_not_sent(self):
        send = FakeSend((200, {}))
        got = desk(send).knowledge_act({"action": "save", "entry": {"points": "字" * 120000}})
        self.assertEqual(got.outcome, ops_desk.REJECTED)
        self.assertEqual(send.calls, [])

    def test_statuses(self):
        cases = [
            (401, {}, ops_desk.DENIED), (404, {"detail": "Not Found"}, ops_desk.DENIED),
            (400, {"error": "bad_request", "message": "标题不能空"}, ops_desk.REJECTED),
            (413, {"error": "too_large", "message": "太大"}, ops_desk.REJECTED),
            (503, {"error": "not_ready", "message": "表没建"}, ops_desk.NOT_READY),
            (503, {"error": "unavailable", "message": "写作台这会儿读不了库"}, ops_desk.FAILED),
            (500, "oops", ops_desk.FAILED), (200, "not json", ops_desk.FAILED), (200, [1, 2], ops_desk.FAILED),
        ]
        for status, payload, outcome in cases:
            with self.subTest(status=status, payload=payload):
                self.assertEqual(desk(FakeSend((status, payload))).knowledge().outcome, outcome)

    def test_conflict_keeps_the_sentence_and_problems_are_strings_only(self):
        problems = ["要点第 3 条太长"] + [1, None, {"x": 1}, ""] + [f"第 {i} 句" for i in range(30)]
        got = desk(FakeSend((409, {"error": "conflict", "message": "这一条刚被示例甲改过", "problems": problems})))\
            .knowledge_act({"action": "save"})
        self.assertEqual(got.outcome, ops_desk.REJECTED)
        self.assertTrue(got.conflict)
        self.assertEqual(got.message, "这一条刚被示例甲改过")
        self.assertEqual(len(got.problems), ops_desk.KNOWLEDGE_PROBLEMS_MAX)
        self.assertTrue(all(isinstance(p, str) and p for p in got.problems))
        self.assertFalse(desk(FakeSend((400, {"message": "x"}))).knowledge_act({}).conflict)

    def test_a_failing_send_never_raises(self):
        def boom(*_a, **_k):
            raise OSError("down")
        self.assertEqual(desk(boom).knowledge().outcome, ops_desk.FAILED)
        self.assertEqual(desk(boom).knowledge_act({"action": "status"}).outcome, ops_desk.FAILED)

    def test_failed_message_only_from_server_errors(self):
        self.assertEqual(ops_desk.parse_knowledge(502, {"message": "写作台挂了"}).message, "写作台挂了")
        self.assertEqual(ops_desk.parse_knowledge(418, {"message": "别的话"}).message, "")

    def test_logs_one_line_without_names_content_or_key(self):
        logs = []
        send = FakeSend((200, {"ok": True, "message": f"{NAME} 核过了"}))
        desk(send, logs).knowledge_act({"action": "save", "editor": NAME, "entry": {"title": SECRET_TEXT}})
        desk(FakeSend((200, with_detail())), logs).knowledge(pack="demo_pack")
        self.assertEqual(len(logs), 2)
        self.assertIn("save", logs[0])
        for line in logs:
            for leak in (NAME, SECRET_TEXT, TOKEN, "示例行业"):
                self.assertNotIn(leak, line)
        logs.clear()
        desk(FakeSend((200, {})), logs).knowledge_act({"action": "<script>"})
        self.assertIn("（?）", logs[0], "不认识的动作名不进日志")


# ---------- 面板这头收拾表单 ----------


class TestClean(unittest.TestCase):
    def test_save_keeps_only_known_fields(self):
        out = ops_knowledge.clean(save_payload())
        self.assertEqual(set(out), {"action", "editor", "pack", "key", "base_revision", "publish", "entry"})
        self.assertEqual(out["editor"], NAME)
        self.assertIs(out["publish"], True)
        self.assertEqual(set(out["entry"]), set(ops_knowledge.ENTRY_FIELDS))
        self.assertEqual(out["entry"]["tags"], {"体系": "甲"})

    def test_publish_only_when_literally_true(self):
        for raw in ("true", 1, "1", None):
            self.assertIs(ops_knowledge.clean(save_payload(publish=raw))["publish"], False, raw)

    def test_editor_rules(self):
        for raw, said in ((None, ops_knowledge.NO_EDITOR), ("   ", ops_knowledge.NO_EDITOR), (7, ops_knowledge.NO_EDITOR),
                          ("字" * 21, ops_knowledge.EDITOR_TOO_LONG)):
            with self.subTest(raw=raw), self.assertRaises(ops_knowledge.Invalid) as caught:
                ops_knowledge.clean(save_payload(editor=raw))
            self.assertEqual(str(caught.exception), said)
        self.assertEqual(ops_knowledge.clean(save_payload(editor=" 示例\t 运营 "))["editor"], "示例 运营")

    def test_bad_forms(self):
        bad = [
            "not a dict", {"action": "delete"}, save_payload(base_revision=True), save_payload(base_revision=-1),
            save_payload(base_revision="3"), save_payload(pack=""), save_payload(entry="x"),
            save_payload(entry=dict(save_payload()["entry"], tags="甲")),
            save_payload(entry=dict(save_payload()["entry"], tags={f"f{i}": "x" for i in range(9)})),
            save_payload(entry=dict(save_payload()["entry"], points="字" * (ops_knowledge.MAX_FIELD + 1))),
            save_payload(entry=dict(save_payload()["entry"], title=["列表"])),
            {"action": "status", "editor": NAME, "pack": "p", "key": "k", "base_revision": 1, "to": "deleted"},
            {"action": "status", "editor": NAME, "pack": "p", "key": "", "base_revision": 1, "to": "reviewed"},
            {"action": "pack", "editor": NAME, "title": "  "},
            {"action": "subscribe", "code": "", "pack": "p", "on": True},
        ]
        for payload in bad:
            with self.subTest(payload=str(payload)[:60]), self.assertRaises(ops_knowledge.Invalid):
                ops_knowledge.clean(payload)

    def test_status_pack_subscribe(self):
        self.assertEqual(ops_knowledge.clean({"action": "status", "editor": NAME, "pack": "p", "key": "k",
                                              "base_revision": 2, "to": "retired", "x": 1}),
                         {"action": "status", "editor": NAME, "pack": "p", "key": "k", "base_revision": 2,
                          "to": "retired"})
        self.assertEqual(ops_knowledge.clean({"action": "pack", "editor": NAME, "title": "示例", "facets": "体系、科目"}),
                         {"action": "pack", "editor": NAME, "pack": "", "title": "示例", "facets": "体系、科目"})
        self.assertEqual(ops_knowledge.clean({"action": "subscribe", "code": "DEMO", "pack": "p", "on": "yes"}),
                         {"action": "subscribe", "code": "DEMO", "pack": "p", "on": False})


# ---------- 转一手 ----------


class FakeDesk:
    def __init__(self, *views, act=None):
        self.views = list(views)
        self.view_calls = []
        self.act_reply = act or ops_desk.Knowledge(ops_desk.OK, "存好了", data={"ok": True, "message": "存好了"})
        self.acts = []

    def knowledge(self, *, pack="", key="", **_kw):
        self.view_calls.append((pack, key))
        return self.views.pop(0) if len(self.views) > 1 else self.views[0]

    def knowledge_act(self, payload, **_kw):
        self.acts.append(payload)
        return self.act_reply


def ok(data):
    return ops_desk.Knowledge(ops_desk.OK, data=data)


class TestRelay(unittest.TestCase):
    def test_view_opens_the_first_pack(self):
        fake = FakeDesk(ok(overview()), ok(with_detail()))
        got = ops_knowledge.Knowledge(fake).view()
        self.assertEqual(fake.view_calls, [("", ""), ("demo_pack", "")])
        self.assertIn("pack_detail", got.data)

    def test_view_with_pack_asks_once(self):
        fake = FakeDesk(ok(with_detail()))
        ops_knowledge.Knowledge(fake).view("demo_pack", "e-1")
        self.assertEqual(fake.view_calls, [("demo_pack", "e-1")])

    def test_no_packs_asks_once(self):
        fake = FakeDesk(ok(overview(packs=())))
        ops_knowledge.Knowledge(fake).view()
        self.assertEqual(fake.view_calls, [("", "")])

    def test_gone_entry_falls_back_to_its_pack_and_says_so(self):
        gone = ops_desk.Knowledge(ops_desk.REJECTED, "这一条不在了（可能刚被删了）：刷新页面再看")
        fake = FakeDesk(gone, ok(with_detail()))
        got = ops_knowledge.Knowledge(fake).view("demo_pack", "e-9")
        self.assertEqual(fake.view_calls, [("demo_pack", "e-9"), ("demo_pack", "")])
        self.assertEqual(got.outcome, ops_desk.OK)
        self.assertEqual(got.message, gone.message)
        html = render(got.data, message=got.message)
        self.assertIn("这一条不在了", body_of(html))

    def test_gone_pack_falls_back_to_everything(self):
        gone = ops_desk.Knowledge(ops_desk.REJECTED, "")
        fake = FakeDesk(gone, ok(overview()), ok(with_detail()))
        got = ops_knowledge.Knowledge(fake).view("old_pack")
        self.assertEqual(fake.view_calls, [("old_pack", ""), ("", ""), ("demo_pack", "")])
        self.assertEqual(got.message, ops_knowledge.GONE)

    def test_failures_pass_through(self):
        for outcome in (ops_desk.DENIED, ops_desk.NOT_READY, ops_desk.FAILED):
            fake = FakeDesk(ops_desk.Knowledge(outcome))
            self.assertEqual(ops_knowledge.Knowledge(fake).view().outcome, outcome)
            self.assertEqual(len(fake.view_calls), 1)

    def test_act_invalid_never_reaches_the_desk(self):
        fake = FakeDesk(ok(overview()))
        status, reply = ops_knowledge.Knowledge(fake).act(save_payload(editor=""))
        self.assertEqual((status, reply), (400, {"error": ops_knowledge.NO_EDITOR}))
        self.assertEqual(fake.acts, [])

    def test_act_mapping(self):
        cases = [
            (ops_desk.Knowledge(ops_desk.OK, "核过了", data={"ok": True, "message": "核过了", "entry": REVIEWED,
                                                          "secret": "drop"}),
             200, {"ok": True, "message": "核过了", "entry": REVIEWED}),
            (ops_desk.Knowledge(ops_desk.REJECTED, "这一条刚被示例甲改过", problems=("a",), conflict=True),
             409, {"error": "这一条刚被示例甲改过", "problems": ["a"], "conflict": True}),
            (ops_desk.Knowledge(ops_desk.REJECTED, "", problems=("要点太长",)),
             400, {"error": ops_knowledge.REJECTED, "problems": ["要点太长"], "conflict": False}),
            (ops_desk.Knowledge(ops_desk.DENIED), 502, {"error": ops_knowledge.DENIED}),
            (ops_desk.Knowledge(ops_desk.NOT_READY), 503, {"error": ops_knowledge.NOT_READY}),
            (ops_desk.Knowledge(ops_desk.FAILED, "写作台挂了"), 502, {"error": ops_knowledge.FAILED}),
        ]
        for reply, status, body in cases:
            with self.subTest(outcome=reply.outcome):
                fake = FakeDesk(ok(overview()), act=reply)
                self.assertEqual(ops_knowledge.Knowledge(fake).act(save_payload()), (status, body))
                self.assertEqual(fake.acts[0]["editor"], NAME, "交给写作台的是收拾过的那一份")
                self.assertNotIn("junk", fake.acts[0])

    def test_from_desk(self):
        self.assertIsNone(ops_knowledge.from_desk(None))
        self.assertIsInstance(ops_knowledge.from_desk(desk(FakeSend((200, {})))), ops_knowledge.Knowledge)


# ---------- 页面 ----------


class TestPage(unittest.TestCase):
    def test_paths_agree(self):
        self.assertEqual(knowledge_view.PATH, panel.KNOWLEDGE_PATH)
        self.assertEqual(ops_view.KNOWLEDGE_PATH, panel.KNOWLEDGE_PATH)
        self.assertIn(panel.KNOWLEDGE_PATH, panel.LOGIN_TARGETS)
        self.assertEqual(panel.KNOWLEDGE_API, "/api/ops/knowledge")

    def test_top_bar_is_the_ops_panel_one(self):
        html = render(with_detail())
        top = html[html.index("<div class=top>"):html.index("<div class=content>")]
        self.assertIn("<span class=when>运营面板 › 行业知识</span>", top)
        self.assertIn("<a href='/'>工作台</a><a href='/ops'>运营面板</a><a class=on aria-current=page>行业知识</a>",
                      top)
        for banned in ("/monitor", "/strategy", "/board", "/data", "/people"):
            self.assertNotIn(f"href='{banned}", html, banned)

    def test_desk_states(self):
        self.assertIn(ops_knowledge.DESK_OFF, body_of(render(desk_on=False)))
        self.assertIn(ops_knowledge.DENIED, body_of(render(None, outcome=ops_desk.DENIED)))
        self.assertIn(ops_knowledge.NOT_READY, body_of(render(None, outcome=ops_desk.NOT_READY)))
        self.assertIn("写作台这会儿读不了库", body_of(render(None, outcome=ops_desk.FAILED, message="写作台这会儿读不了库")))
        self.assertIn("写作台这次没回", body_of(render(None, outcome=ops_desk.FAILED)))
        for html in (render(desk_on=False), render(None, outcome=ops_desk.DENIED)):
            self.assertNotIn("id=knWho", html, "写作台没接上就不摆表单")

    def test_switch_off_says_writing_still_works(self):
        self.assertIn(knowledge_view.SWITCH_OFF, body_of(render(with_detail(on=False))))
        self.assertNotIn(knowledge_view.SWITCH_OFF, body_of(render(with_detail(on=True))))
        self.assertNotIn("DESKCORE_KNOWLEDGE", render(with_detail(on=False)), "页面上不写环境变量名")

    def test_no_packs(self):
        html = body_of(render(overview(packs=())))
        self.assertIn(knowledge_view.NO_PACKS, html)
        self.assertIn("新建知识包", html)
        self.assertIn("id=knWho", html)

    def test_empty_pack(self):
        self.assertIn(knowledge_view.NO_ENTRIES, body_of(render(with_detail(entries=()))))

    def test_one_filled_button(self):
        html = body_of(render(with_detail()))
        self.assertEqual(html.count("class='sm primary'"), 1)
        add = html[html.index("<details class='kn-add' id=knAdd>"):html.index("<div id=knList>")]
        self.assertIn("class='sm primary'>存</button>", add, "填色的是「加一条」里的「存」")

    def test_everything_from_the_desk_is_escaped(self):
        evil = "<img src=x onerror=alert(1)>"
        entry = dict(REVIEWED, title=evil, updated_by=evil, aliases=[evil], points=[evil], caution=evil,
                     tags={"体系": evil}, sources=[{"name": evil, "url": "https://example.com/'><b>"}])
        data = with_detail(entries=[entry], codes=[{"code": evil, "projects": 1, "packs": {}}],
                           packs=[dict(PACK, title=evil)])
        data["pack_detail"]["title"] = evil
        html = render(data)
        self.assertNotIn("<img", html)
        self.assertNotIn("'><b>", html)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html)

    def test_only_https_sources_are_links(self):
        html = body_of(render(with_detail()))
        hrefs = re.findall(r"href='([^']*)'", html)
        self.assertIn("https://example.com/a", hrefs)
        self.assertFalse([h for h in hrefs if h.lower().startswith("javascript")])
        self.assertIn("rel='noopener noreferrer'", html)

    def test_who_line_in_shanghai_time(self):
        html = body_of(render(with_detail()))
        self.assertIn("第 3 版 · 示例甲 12-18 15:02 改 · 示例乙 建 · 核对人 示例甲", html)
        self.assertIn("第 1 版 · 示例乙 12-18 16:30 改", html)

    def test_buttons_follow_the_status(self):
        html = body_of(render(with_detail()))

        def card(key):
            start = html.index(f"id='kn-{key}'")
            return html[start:html.index("</article>", start)]

        self.assertIn("data-kn-status='reviewed'", card("e-2"))
        self.assertIn(">核过</button>", card("e-2"))
        self.assertNotIn(">改回待核</button>", card("e-2"))
        self.assertIn(">改回待核</button>", card("e-1"))
        self.assertNotIn(">核过</button>", card("e-1"))
        self.assertIn("data-kn-status='retired'", card("e-1"))
        self.assertIn("data-rev='3'", card("e-1"), "带着打开时的版本号")
        self.assertIn(">恢复成待核</button>", card("e-3"))
        self.assertNotIn("data-kn-status='retired'", card("e-3"))
        self.assertIn("data-confirm='退役「示例规则」？", card("e-1"))
        self.assertIn("改动记录</a>", card("e-1"))
        self.assertIn("href='/ops/knowledge?pack=demo_pack&amp;key=e-1'", card("e-1"))

    def test_problems_are_shown(self):
        html = body_of(render(with_detail()))
        self.assertIn("这一条有 1 处要改（改好再核过）：要点至少一条", html)

    def test_edit_form_carries_the_entry(self):
        html = body_of(render(with_detail()))
        start = html.index("id='kn-e-1'")
        card = html[start:html.index("</article>", start)]
        self.assertIn("name=base_revision value='3'", card)
        self.assertIn("name=key value='e-1'", card)
        self.assertIn("name='tag:体系' value='甲'", card)
        self.assertIn("name='aliases' value='别名一、简称'", card)
        self.assertIn(">要点一\n要点二</textarea>", card)
        self.assertIn("官网说明 | https://example.com/a", card)
        self.assertIn("type=checkbox name=publish checked", card, "已核的那一条默认勾着")
        self.assertIn("value='yes' checked", card)
        self.assertIn("<option selected>规则</option>", card)

    def test_entry_forms_leave_checking_to_the_desk(self):
        """条目表单不挂 required：浏览器原生校验会在折着的表单上卡住提交（「not focusable」），而且一格一格弹；
        哪几格不对交给写作台一次说全。"""
        html = body_of(render(with_detail()))
        for form in re.findall(r"<form class=kn-form data-kn=save[^>]*>.*?</form>", html, re.S):
            self.assertIn("novalidate", form[:80])
            self.assertNotIn(" required", form)

    def test_new_entry_form_defaults(self):
        html = body_of(render(with_detail()))
        add = html[html.index("id=knAdd"):html.index("<div id=knList>")]
        self.assertIn("name=base_revision value='0'", add)
        self.assertIn("name=key value=''", add)
        self.assertIn("type=checkbox name=publish>", add, "新的一条默认不勾：存成待核")
        self.assertIn("value='careful' checked", add)
        self.assertIn(knowledge_view.PUBLISH, add)
        for facet in ("体系", "科目"):
            self.assertIn(f"name='tag:{facet}'", add)

    def test_subscriptions(self):
        html = body_of(render(with_detail()))
        block = html[html.index("哪些项目在用"):html.index("<p class=addbox-t>条目</p>")]
        self.assertIn("data-kn-subscribe='DEMO' data-pack='demo_pack' data-on='1'>订上", block)
        self.assertIn("订了 1 个", block)
        self.assertIn("data-kn-subscribe='DEMO2' data-pack='demo_pack' data-on='0'>退订", block)
        self.assertIn("都订了", block)
        self.assertIn("data-kn-subscribe='DEMO3' data-pack='demo_pack' data-on='1'>订上", block)
        self.assertIn("没订", block)
        self.assertIn(knowledge_view.NO_CODES, body_of(render(with_detail(codes=()))))

    def test_entry_page_with_history(self):
        data = with_detail(entries=[REVIEWED])
        data["pack_detail"]["history"] = [
            dict(REVIEWED, revision=3, action="status", status="reviewed", by="示例甲", at="2026-12-18T07:02:00Z"),
            dict(REVIEWED, revision=2, action="save", status="draft", by="", at="2026-12-17T02:00:00Z",
                 title="旧标题"),
            dict(REVIEWED, revision=1, action="import", status="draft", by="导入", at="2026-12-16T02:00:00Z")]
        html = body_of(render(data, pack="demo_pack", key="e-1"))
        self.assertIn("← 回到「示例行业」", html)
        self.assertIn("第 3 版 · 示例甲 12-18 15:02 改状态 · 存成已核", html)
        self.assertIn("第 2 版 · 有人 12-17 10:00 存 · 存成待核", html)
        self.assertIn("第 1 版 · 导入 12-16 10:00 导入 · 存成待核", html)
        self.assertIn("旧标题", html)
        self.assertNotIn("改动记录</a>", html, "这一页本身就是改动记录")
        self.assertNotIn("id=knAdd", html)

    def test_script_writes_text_only_and_sends_the_header(self):
        script = knowledge_view._KN_SCRIPT
        self.assertNotIn("innerHTML", script)
        self.assertNotIn("insertAdjacentHTML", script)
        self.assertIn('"/api/ops/knowledge"', script)
        self.assertIn('"X-Panel-Token": token', script)
        self.assertIn("linkcheck.kn.who", script)
        self.assertIn("beforeunload", script)
        # 卡上「核过」「退役」的回话落在这张卡自己那一句，不落进卡里折着的「改这一条」表单（浏览器里跑出来的）。
        self.assertIn('holder.querySelector(":scope > .out")', script)
        self.assertIn("<script>", render(with_detail()))
        self.assertIn(knowledge_view._KN_SCRIPT.strip()[:40], render(with_detail()))

    def test_no_secret_shapes_in_the_page(self):
        html = render(with_detail())
        self.assertNotIn(TOKEN, html)
        self.assertNotIn("OPS_DESK", html)


# ---------- 两条路由 ----------


class SpyKnowledge:
    """替面板的 deps.knowledge：记下来问了什么，回编好的。"""

    def __init__(self):
        self.views = []
        self.acts = []
        self.view_reply = ok(with_detail())
        self.act_reply = (200, {"ok": True, "message": "存好了"})

    def view(self, pack="", key=""):
        self.views.append((pack, key))
        return self.view_reply

    def act(self, payload):
        self.acts.append(payload)
        return self.act_reply

    def collecting(self, pack):
        return None


class TestRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        quiet = mock.patch.object(panel.PanelHandler, "log_message", lambda self, fmt, *args: None)
        quiet.start()
        cls.addClassCleanup(quiet.stop)
        offline = mock.patch.object(transport, "_perform", no_network)
        offline.start()
        cls.addClassCleanup(offline.stop)
        cls.config = panel.PanelConfig(password=GOOD_PASSWORD, secret=b"s" * 32, port=0, cache_seconds=999)
        cls.cache = panel.Cache(lambda: summary.Overview(projects=[]), ttl=999)
        cls.cache.refresh()
        cls.server = panel.build_server(cls.config, cls.cache, host="127.0.0.1")
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.cache.stop()

    def setUp(self):
        self.spy = SpyKnowledge()
        self.server.deps.knowledge = self.spy
        self.server.deps.ops = None             # 飞书的登记表没接：行业知识照样能用
        self.server.deps.manual = None

    def _call(self, path, *, data=None, headers=None, follow=True):
        req = urllib.request.Request(f"http://localhost:{self.port}{path}", data=data, headers=headers or {})
        opener = urllib.request.build_opener() if follow else urllib.request.build_opener(NoRedirect)
        try:
            resp = opener.open(req, timeout=5)
            return resp.status, resp.read().decode("utf-8", "replace"), resp.headers
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace"), exc.headers

    def _login(self, next_path=b""):
        data = b"password=" + GOOD_PASSWORD.replace(" ", "+").encode()
        if next_path:
            data += b"&next=" + next_path
        status, _, headers = self._call("/login", data=data, follow=False)
        token = (headers.get("Set-Cookie") or "").split("=", 1)[1].split(";")[0]
        auth = {"Cookie": f"{panel.COOKIE_NAME}={token}"}
        return status, headers.get("Location"), auth, {**auth, panel.CSRF_HEADER: panel.csrf_token(self.config, token),
                                                       "Content-Type": "application/json"}

    def _post(self, payload, headers):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        status, text, _ = self._call(panel.KNOWLEDGE_API, data=data, headers=headers)
        try:
            return status, json.loads(text)
        except ValueError:
            return status, text

    def test_page_needs_login_and_comes_back(self):
        status, html, _ = self._call(panel.KNOWLEDGE_PATH)
        self.assertEqual(status, 200)
        self.assertIn("name=next value='/ops/knowledge'", html)
        self.assertEqual(self.spy.views, [])
        self.assertEqual(self._login(b"%2Fops%2Fknowledge")[:2], (303, "/ops/knowledge"))

    def test_page_without_the_feishu_table(self):
        _s, _l, auth, _csrf = self._login()
        status, html, _ = self._call(panel.KNOWLEDGE_PATH + "?pack=demo_pack&key=e-1", headers=auth)
        self.assertEqual(status, 200)
        self.assertIn("示例行业", html)
        self.assertEqual(self.spy.views, [("demo_pack", "e-1")])
        self.assertIn('data-csrf="', html)

    def test_page_query_is_checked(self):
        _s, _l, auth, _csrf = self._login()
        for query, asked in (("?pack=../etc&key=e-1", ("", "")), ("?key=e-1", ("", "")),
                             ("?pack=" + urllib.parse.quote("包"), ("", "")), ("?pack=a" * 1, ("a", "")),
                             ("?pack=" + "a" * 65, ("", ""))):
            self.spy.views.clear()
            self._call(panel.KNOWLEDGE_PATH + query, headers=auth)
            self.assertEqual(self.spy.views, [asked], query)

    def test_page_when_the_desk_is_not_connected(self):
        self.server.deps.knowledge = None
        _s, _l, auth, _csrf = self._login()
        status, html, _ = self._call(panel.KNOWLEDGE_PATH, headers=auth)
        self.assertEqual(status, 200)
        self.assertIn(ops_knowledge.DESK_OFF, html)

    def test_post_needs_login_and_csrf(self):
        status, _ = self._post({"action": "save"}, {"Content-Type": "application/json"})
        self.assertEqual(status, 401)
        _s, _l, auth, _csrf = self._login()
        status, reply = self._post({"action": "save"}, auth)
        self.assertEqual(status, 403)
        self.assertEqual(self.spy.acts, [])

    def test_post_goes_to_the_desk_not_the_feishu_actions(self):
        _s, _l, _auth, csrf = self._login()
        status, reply = self._post(save_payload(), csrf)
        self.assertEqual((status, reply), (200, {"ok": True, "message": "存好了"}))
        self.assertEqual(self.spy.acts[0]["action"], "save")

    def test_post_passes_the_status_through(self):
        _s, _l, _auth, csrf = self._login()
        self.spy.act_reply = (409, {"error": "这一条刚被示例甲改过", "problems": [], "conflict": True})
        self.assertEqual(self._post(save_payload(), csrf), (409, self.spy.act_reply[1]))

    def test_post_bad_json(self):
        _s, _l, _auth, csrf = self._login()
        status, reply = self._post(b"{not json", csrf)
        self.assertEqual(status, 400)
        self.assertEqual(self.spy.acts, [])

    def test_post_when_the_desk_is_not_connected(self):
        self.server.deps.knowledge = None
        _s, _l, _auth, csrf = self._login()
        self.assertEqual(self._post(save_payload(), csrf), (400, {"error": ops_knowledge.DESK_OFF}))

    def test_post_end_to_end_through_the_real_relay(self):
        """真的 ops_knowledge + ops_desk，只把写作台换成假的 send：收拾过的那一份到了写作台，409 原样回来。"""
        send = FakeSend((409, {"error": "conflict", "message": "这一条刚被示例甲改过（现在是第 4 版，你打开的是第 3 版）"}))
        self.server.deps.knowledge = ops_knowledge.Knowledge(desk(send))
        _s, _l, _auth, csrf = self._login()
        status, reply = self._post(save_payload(), csrf)
        self.assertEqual(status, 409)
        self.assertTrue(reply["conflict"])
        self.assertIn("第 4 版", reply["error"])
        sent = json.loads(send.calls[0]["body"])
        self.assertEqual(sent["editor"], NAME)
        self.assertNotIn("junk", sent)
        self.assertEqual(send.calls[0]["url"], URL + "/ops/knowledge")


if __name__ == "__main__":
    unittest.main()
