"""运营面板「行业知识」页（/ops/knowledge，2026-12-18 加）：团队在这一页上看、写、改、核过、退役写作台的行业知识条目，
给写作台代号订知识包。页面在 knowledge_view.py，路由在 panel.py，这里是两样东西：

* **转一手**：条目、包、订阅都存在写作台（autowriter 的 `deskcore/knowledge_ops.py`，`GET` / `POST /ops/knowledge`，
  走 ops_desk.Desk 的 `knowledge` / `knowledge_act`，和交文件同一把钥匙）。面板不存一份、不缓存：团队改完刷新就看到，
  写手下一次写就用上。
* **收拾表单**（`clean`）：只认那几种动作和那几个字段，类型、长度先在面板这头卡一道（超了直接 400，不往写作台发）；
  条目内容对不对（要点几条、多长、「直接说」要出处……）交给写作台那一套校验，它回的一句一句中文原样给人看。

规矩（12-18 owner：「实时更新和编辑」「无缝衔接进目前的工作台」「每一条不应该由我这边的总控来决定」）：

* **谁都能改，但要留名**：面板只有一道共用口令、不分人，所以改条目、改包都要在页面上填名字（≤ 20 字，浏览器记住），
  写作台记进「谁建 / 谁改 / 谁核」和每一版的改动记录。**核过 = 团队里一个人填了名字说「我看过、对的」**，没有总控那一道。
* **只有核过的给写手**：存的时候勾「存完就给写手用」= 存成已核、核对人是自己；不勾 = 待核，等懂行的同事点「核过」。
* **两个人同时改不互相盖掉**：每次改都带着打开时的版本号，写作台那边已经不是这一版就回 409（谁刚改过），页面说一句、
  填的字留着。

**自动起草**（12-18 续，`action: draft`；owner：「一个知识包基础知识从哪里来？……运营是核实以及补充」）：在一个包下面填
「要覆盖什么」、几个小红书搜索词、想要几条，写作台存单，三省六部的 worker 用模型自带的网页搜索逐题查出处起草，起草的一律
是待核。**没填搜索词**就直接把单子交给写作台；**填了**就先交给 knowledge_collect（用 linkcheck 的 TikHub 采一份小红书摘要，
TikHub 没通换 SocialDataX；后台跑、有每月额度），采完自动交（两家都没通也照样交，只按「要覆盖什么」上网起草）。开采之前先问一次写作台：这个包已经有一单在排队 / 起草、写作台还不是能起草的那一版，就不花钱。

**日志只打动作、HTTP 状态和结果**（ops_desk 打一行）：名字、条目内容、包名一个字都不打。
"""

from __future__ import annotations

import dataclasses
from typing import Any, Callable, Optional

from . import knowledge_collect, ops_desk

ACTIONS = ("save", "status", "pack", "subscribe", "draft")
STATUS_TO = ("reviewed", "retired", "draft")
ENTRY_FIELDS = ("title", "kind", "tags", "aliases", "points", "caution", "sources", "sayable", "as_of")
MAX_EDITOR = 20
MAX_ID = 64
MAX_FIELD = 2000            # 面板这头每一格的上限（要点、出处是几行合在一格里）；细的上限写作台那头卡
MAX_TAGS = 8
MAX_TAG = 60
MAX_PACK_TITLE = 40
MAX_FACETS = 200

DESK_OFF = "写作台还没接上，这一页要接上写作台才能用：截图发 owner"
DENIED = "写作台不认运营面板的钥匙（或者写作台还不是能改知识库的那一版）：截图发 owner"
NOT_READY = "写作台的知识库还没建好：截图发 owner"
FAILED = "写作台这次没回：过一会儿再试（填的字还在）"
REJECTED = "写作台没收：看下面那几句"
UNKNOWN_ACTION = "不认识的操作"
NO_EDITOR = "先在页面最上面填你的名字（每次改都会记下是谁改的）"
EDITOR_TOO_LONG = f"名字最多 {MAX_EDITOR} 个字"
BAD_FORM = "表单读不懂：刷新页面再试"
TOO_LONG = "有一格字太多了（一格最多 {n} 字）"
GONE = "要看的那一条 / 那个包不在了，下面是现在的样子"
NO_SCOPE = f"先写「要覆盖什么」（1～{knowledge_collect.SCOPE_MAX} 字）"
BAD_SEEDS = (f"小红书搜索词最多 {knowledge_collect.SEEDS_MAX} 个，每个最多 {knowledge_collect.SEED_MAX} 个字，"
             "用顿号或逗号分开")
BAD_WANT = f"想要几条：{knowledge_collect.WANT_MIN}～{knowledge_collect.WANT_MAX}"
DRAFTS_OLD = "写作台还不是能自动起草的那一版：截图发 owner"
DRAFTS_NOT_READY = "写作台的自动起草还没建好（单子表没建）：截图发 owner"
DRAFT_BUSY = "这个包已经有一单在{state}（{who}下的）：等它跑完再下"
DRAFT_COLLECTING = "这个包正在采小红书（{who}下的），采完自动交给写作台：等它交了再下"
DRAFT_STATE_WORDS = {"pending": "排队", "running": "起草"}
OPEN_STATUSES = ("pending", "running")


class Invalid(ValueError):
    """面板这头就看出不对的（回 400 和这一句，不往写作台发）。"""


def _text(raw: Any, limit: int, *, required: bool = False) -> str:
    if raw is None:
        raw = ""
    if not isinstance(raw, str):
        raise Invalid(BAD_FORM)
    if len(raw) > limit:
        raise Invalid(TOO_LONG.format(n=limit))
    if required and not raw.strip():
        raise Invalid(BAD_FORM)
    return raw


def _editor(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise Invalid(NO_EDITOR)
    name = " ".join(raw.split())
    if len(name) > MAX_EDITOR:
        raise Invalid(EDITOR_TOO_LONG)
    return name


def _revision(raw: Any) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise Invalid(BAD_FORM)
    return raw


def _want(raw: Any) -> int:
    if raw in (None, ""):
        return knowledge_collect.WANT_DEFAULT
    if isinstance(raw, bool) or not isinstance(raw, (int, str)):
        raise Invalid(BAD_WANT)
    try:
        n = int(raw)
    except ValueError:
        raise Invalid(BAD_WANT) from None
    if not knowledge_collect.WANT_MIN <= n <= knowledge_collect.WANT_MAX:
        raise Invalid(BAD_WANT)
    return n


def _entry(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise Invalid(BAD_FORM)
    out: dict = {}
    for field in ENTRY_FIELDS:
        value = raw.get(field)
        if field == "tags":
            if value in (None, ""):
                out["tags"] = {}
                continue
            if not isinstance(value, dict) or len(value) > MAX_TAGS:
                raise Invalid(BAD_FORM)
            out["tags"] = {_text(k, MAX_TAG, required=True): _text(v, MAX_TAG) for k, v in value.items()}
            continue
        out[field] = _text(value, MAX_FIELD)
    return out


def clean(payload: Any) -> dict:
    """浏览器交来的 `{action, …}` → 交给写作台的那一份：只留认得的字段，类型、长度先卡一道。不对抛 Invalid。"""
    if not isinstance(payload, dict):
        raise Invalid(BAD_FORM)
    action = payload.get("action")
    if action not in ACTIONS:
        raise Invalid(UNKNOWN_ACTION)
    if action == "save":
        return {"action": "save", "editor": _editor(payload.get("editor")),
                "pack": _text(payload.get("pack"), MAX_ID, required=True), "key": _text(payload.get("key"), MAX_ID),
                "base_revision": _revision(payload.get("base_revision")), "publish": payload.get("publish") is True,
                "entry": _entry(payload.get("entry"))}
    if action == "status":
        to = payload.get("to")
        if to not in STATUS_TO:
            raise Invalid(BAD_FORM)
        return {"action": "status", "editor": _editor(payload.get("editor")),
                "pack": _text(payload.get("pack"), MAX_ID, required=True),
                "key": _text(payload.get("key"), MAX_ID, required=True),
                "base_revision": _revision(payload.get("base_revision")), "to": to}
    if action == "pack":
        return {"action": "pack", "editor": _editor(payload.get("editor")), "pack": _text(payload.get("pack"), MAX_ID),
                "title": _text(payload.get("title"), MAX_PACK_TITLE, required=True),
                "facets": _text(payload.get("facets"), MAX_FACETS)}
    if action == "draft":
        scope = " ".join(_text(payload.get("scope"), knowledge_collect.SCOPE_MAX).split())
        if not scope:
            raise Invalid(NO_SCOPE)
        seeds = knowledge_collect.clean_seeds(payload.get("seeds"))
        if seeds is None:
            raise Invalid(BAD_SEEDS)
        return {"action": "draft", "editor": _editor(payload.get("editor")),
                "pack": _text(payload.get("pack"), MAX_ID, required=True), "scope": scope, "seeds": seeds,
                "want": _want(payload.get("want"))}
    return {"action": "subscribe", "code": _text(payload.get("code"), MAX_ID, required=True),
            "pack": _text(payload.get("pack"), MAX_ID, required=True), "on": payload.get("on") is True}


class Knowledge:
    """`desk` 是 ops_desk.Desk（写作台没接上时面板不建这个对象，页面只说一句）。`collector` 是采小红书的那一个
    （knowledge_collect.Collector；None = 这个面板不采，填了搜索词的单子说一句）。"""

    def __init__(self, desk: ops_desk.Desk, *, collector: Optional[knowledge_collect.Collector] = None,
                 log: Callable[[str], None] = print):
        self.desk = desk
        self.collector = collector
        self._log = log

    def collecting(self, pack: str) -> Optional[knowledge_collect.Job]:
        """页面上「这个包正在采 / 刚采完」那一行。"""
        return self.collector.job_for(pack) if (self.collector is not None and pack) else None

    def view(self, pack: str = "", key: str = "") -> ops_desk.Knowledge:
        """页面要的那一份。没指定包、库里有包时，第二次带上第一个包去拿条目（页面默认打开第一个包）。
        指定的条目 / 包不在了（写作台回 400，比如刚被人退了包、链接是旧的）：退一步看这个包 / 全部包，写作台那句话放在
        回包的 `message` 里给页面顶上说一句（看得到的回包本来不带 message）。"""
        first = self.desk.knowledge(pack=pack, key=key)
        if first.outcome == ops_desk.REJECTED and pack:
            wider = self.view(pack if key else "", "")
            if wider.outcome == ops_desk.OK:
                return dataclasses.replace(wider, message=first.message or GONE)
            return wider
        if pack or first.outcome != ops_desk.OK or not first.data:
            return first
        packs = first.data.get("packs")
        if not isinstance(packs, list) or not packs or not isinstance(packs[0], dict):
            return first
        head = packs[0].get("pack")
        if not isinstance(head, str) or not head:
            return first
        detail = self.desk.knowledge(pack=head)
        return detail if detail.outcome == ops_desk.OK else first

    def act(self, payload: Any) -> tuple[int, dict]:
        """`POST /api/ops/knowledge`：回（HTTP 状态, 回包）。面板这头就不对 400；写作台那头按它回的翻。从不抛。"""
        try:
            body = clean(payload)
        except Invalid as exc:
            return 400, {"error": str(exc)}
        if body["action"] == "draft":
            # 这个面板正在给同一个包采小红书（别人开着的另一页下的）：不管这一单带不带搜索词都先不转。不然写作台先收了
            # 这一单，采完的那一单交过去就被「一个包只排一单」拒掉——采小红书的钱白花，先下的那一单也丢了。
            running = self.collecting(body["pack"])
            if running is not None and running.state == knowledge_collect.COLLECTING:
                return 409, {"error": DRAFT_COLLECTING.format(who=running.by or "有人")}
            if body["seeds"]:
                return self._draft_with_xhs(body)
        return self._submit(body)

    def _draft_with_xhs(self, body: dict) -> tuple[int, dict]:
        """填了搜索词的单子：能采就先问一次写作台（这个包有没有一单在跑、写作台是不是能起草的那一版），再交给采集线程。"""
        if self.collector is None:
            return 400, {"error": knowledge_collect.NO_KEY}
        said = self.collector.refusal()
        if said is not None:
            return said[0], {"error": said[1]}
        pre = self.desk.knowledge(pack=body["pack"])
        if pre.outcome != ops_desk.OK:
            return self._failure(pre)
        detail = (pre.data or {}).get("pack_detail")
        if not isinstance(detail, dict) or "drafts_ready" not in detail:
            return 502, {"error": DRAFTS_OLD}
        if detail.get("drafts_ready") is not True:
            return 503, {"error": DRAFTS_NOT_READY}
        drafts = detail.get("drafts") if isinstance(detail.get("drafts"), list) else []
        mine = next((j for j in drafts if isinstance(j, dict) and j.get("status") in OPEN_STATUSES), None)
        if mine is not None:
            who = f"「{mine.get('requested_by')}」" if mine.get("requested_by") else "别人"
            return 409, {"error": DRAFT_BUSY.format(state=DRAFT_STATE_WORDS.get(mine.get("status"), "排队"), who=who)}
        return self.collector.start(body, self._submit)

    def _submit(self, body: dict) -> tuple[int, dict]:
        got = self.desk.knowledge_act(body)
        if got.outcome == ops_desk.OK:
            data = got.data or {}
            out: dict = {"ok": True, "message": got.message or "存好了"}
            for k in ("entry", "pack", "changed", "job"):
                if k in data:
                    out[k] = data[k]
            return 200, out
        return self._failure(got)

    def _failure(self, got: ops_desk.Knowledge) -> tuple[int, dict]:
        if got.outcome == ops_desk.REJECTED:
            return (409 if got.conflict else 400), {"error": got.message or REJECTED, "problems": list(got.problems),
                                                    "conflict": got.conflict}
        if got.outcome == ops_desk.DENIED:
            return 502, {"error": DENIED}
        if got.outcome == ops_desk.NOT_READY:
            # 写作台说是哪张表没建（知识库 029 / 自动起草 030）就照它说的
            return 503, {"error": got.message or NOT_READY}
        return 502, {"error": FAILED}


def from_desk(desk: Optional[ops_desk.Desk], *, collector: Optional[knowledge_collect.Collector] = None,
              log: Callable[[str], None] = print) -> Optional[Knowledge]:
    return Knowledge(desk, collector=collector, log=log) if desk is not None else None
