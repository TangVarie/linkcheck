"""运营面板「行业知识」页（/ops/knowledge，2026-12-18 加）的 HTML。写操作转给写作台在 ops_knowledge.py，路由在 panel.py。

一页从上到下：顶栏（工作台 · 运营面板 · 行业知识）→ 页头一句（这是什么、只有核过的给写手）→ 写作台那头的状态（没接上 /
钥匙不对 / 表还没建 / 写手那边还没打开）→ **你的名字**（每次改都要，浏览器记住）→ 知识包一排（点哪个看哪个，最后一个是
「新建知识包」）→ 当前这个包：名字和标签维度（「改这个包」折着）、「哪些项目在用」（每个写作台代号一行：订上 / 退订）、
条目（按状态筛、搜字；「加一条」折着；每条一张卡：状态、类型、标题、谁哪天改的、要点、注意、出处、「改」「核过」「退役」
「改回待核」「改动记录」）。带 `key` 时只看这一条和它的改动记录（每一版谁改的、改成了什么）。

写作台来的字（包名、条目、名字、出处……）一律过 `_e`；浏览器那头显示回包只用 textContent。出处链接只认 https。
一屏只留一个填色按钮：「加一条」里的「存」（打开某一条的「改」时那张表单的「存」也是浅灰）。
存成功以后：页面上没有别的没存的字就记一句话、整页刷新（看到的就是写作台那头现在的样子）；有就不刷、说一句。

「自动起草」（12-18 续，在「哪些项目在用」和「条目」之间）：最近几单（排队 / 起草中 / 完成 / 没成，谁下的、起草了几条、
没成的那句话）、这个面板正在采 / 刚采完的小红书（进程内），和「下一单」那张表单（要覆盖什么、小红书搜索词、想要几条）。
这个包有一单在排队 / 起草、或者正在采小红书时不放表单。写作台还不是能起草的那一版就不显示这一块。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlencode

from . import knowledge_collect, ops_desk, ops_knowledge
from .ops_view import TOP_LINKS
from .panel_view import _BOARD_SCRIPT, _LOGO, _bd_top, _e, _shell
from .period_view import _empty, _line, _note

TITLE = "行业知识"
WHEN = "运营面板 › 行业知识"   # 顶栏左边「在哪个面板 › 哪一页」，同监控面板的子页
PATH = "/ops/knowledge"        # 和 ops_view.KNOWLEDGE_PATH、panel.KNOWLEDGE_PATH 同一个（tests 钉着）
LEDE = ("写手写评论、写笔记时用的行业专业知识：怎么考、差在哪、怎么选、最容易说错的地方。"
        "团队在这里写、改、核，改完写手下一次写就用上；只有「已核」的会给写手。")
WHO_LABEL = "你的名字"
WHO_HINT = "每次改都会记下是谁改的；这台电脑会记住"
SWITCH_OFF = "写手那边还没打开：owner 打开以后才会给写手用。这里照样能先写、先核。"
NO_PACKS = "还没有知识包。先新建一个（一个行业 / 领域一个包，比如「国际课程」「护肤成分」），再往里加条目。"
NO_ENTRIES = "这个包里还没有条目。点「加一条」开始写。"
NO_MATCH = "这样筛没有条目。"
NO_CODES = "写作台上还没有接上代号的项目。"
PUBLISH = "存完就给写手用（我核过了，内容我负责）"
PUBLISH_HINT = "不勾就是「待核」：等懂行的同事看过点「核过」才给写手。"
STATUS_WORDS = {"draft": "待核", "reviewed": "已核", "retired": "退役"}
STATUS_CHIP = {"draft": "a", "reviewed": "g", "retired": "o"}
ACTION_WORDS = {"save": "存", "status": "改状态", "import": "导入"}
SAYABLE_WORDS = {"yes": "直接说", "careful": "小心说"}
SAYABLE_HINT = "「直接说」：官方规定、数字这种能说死的，要写出处。「小心说」：经验、多数情况，写手只说成「一般」「多数」。"
POINTS_HINT = "一行一条，最多 6 条，每条 160 字以内。写能直接落到评论里的具体信息，别写「这个很重要」。"
SOURCES_HINT = "一行一个：名字 | https://链接（链接可以不写）。"
ALIASES_HINT = "帖子里真会出现的叫法，用顿号分开：缩写、简称、中英混写。匹配就靠它。"
SHANGHAI = timezone(timedelta(hours=8))
DRAFT_TITLE = "自动起草"
DRAFT_LEDE = ("给一个方向，写作台让模型上网逐题查权威出处，起草成条目；填了小红书搜索词，面板先采小红书上的笔记和热评："
              "大家在问什么拿来出题，真实的体验、担心、圈内说法起草成「用户视角」条目（出处写「小红书用户说法」，一律小心说，"
              "核的时候照搜索词去小红书搜一搜）。起草的一律是「待核」：大家核过、补充过才给写手。")
DRAFT_NOT_READY = "写作台的自动起草还没建好（单子表没建）：截图发 owner。手动加条目照常能用。"
DRAFT_WAIT = "这个包有一单还没跑完：跑完再下一单。"
DRAFT_NONE = "这个包还没起草过。"
DRAFT_STATUS = {"pending": ("排队", "a"), "running": ("起草中", "a"), "done": ("完成", "g"), "failed": ("没成", "o")}
SCOPE_HINT = "一句话说清这个包要覆盖哪些问题，写得越具体，起草的越对路。"
SCOPE_PLACEHOLDER = "比如：这个领域里大家最常问、最容易说错的规则和区别"
SEEDS_HINT = ("用顿号或逗号分开，最多 5 个、每个 20 字以内；不填就不搜小红书，只按上面那句上网起草。"
              "搜一次大约 1～2 分钟，每个词花几毛钱（有每月额度）。")
WANT_HINT = "一次起草几条（5～40）。起草出来的要有人一条条核，别一次要太多。"


# ---------- 小件 ----------


def _s(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _strs(value: Any) -> list:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _when(iso: Any) -> str:
    """写作台回的时刻（ISO）→ 北京时间「12-18 15:02」；读不懂回空串。"""
    if not isinstance(iso, str) or not iso:
        return ""
    try:
        at = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return at.astimezone(SHANGHAI).strftime("%m-%d %H:%M")


def _href(pack: str = "", key: str = "") -> str:
    query = [(k, v) for k, v in (("pack", pack), ("key", key)) if v]
    return PATH + ("?" + urlencode(query) if query else "")


def _out(out_id: str = "") -> str:
    attr = f" id='{_e(out_id)}'" if out_id else ""
    return f"<div class=out{attr} role=status aria-live=polite></div>"


def _chip(text: str, tone: str = "") -> str:
    cls = f"'chip {tone}'" if tone else "chip"
    return f"<span class={cls}>{_e(text)}</span>"


def _field(label: str, inner: str, hint: str = "") -> str:
    tip = f"<span class='muted kn-hint'>{_e(hint)}</span>" if hint else ""
    return f"<label class=kn-field><span class=kn-lbl>{_e(label)}</span>{inner}{tip}</label>"


def _input(name: str, value: str, limit: int, *, placeholder: str = "", required: bool = False, extra: str = "") -> str:
    need = " required" if required else ""
    more = f" {extra}" if extra else ""
    return (f"<input type=text name='{_e(name)}' value='{_e(value)}' maxlength={limit}{need} "
            f"placeholder='{_e(placeholder)}'{more}>")


def _area(name: str, value: str, *, placeholder: str = "", rows: int = 4) -> str:
    return (f"<textarea name='{_e(name)}' rows={rows} maxlength={ops_knowledge.MAX_FIELD} "
            f"placeholder='{_e(placeholder)}'>{_e(value)}</textarea>")


# ---------- 条目 ----------


def _sources_text(sources: Any) -> str:
    lines = []
    for src in sources if isinstance(sources, list) else ():
        if not isinstance(src, dict):
            continue
        name, url = _s(src.get("name")), _s(src.get("url"))
        if name:
            lines.append(f"{name} | {url}" if url else name)
    return "\n".join(lines)


def _entry_form(pack: dict, entry: Optional[dict], kinds: list, limits: dict, *, primary: bool) -> str:
    """新建（`entry` None）或改一条的表单。`data-kn=save`；隐藏的 pack / key / base_revision 交给脚本。"""
    entry = entry or {}
    key = _s(entry.get("key"))
    kind_now = _s(entry.get("kind"))
    options = "".join(f"<option{' selected' if k == kind_now else ''}>{_e(k)}</option>" for k in kinds)
    tags = entry.get("tags") if isinstance(entry.get("tags"), dict) else {}
    facet_inputs = "".join(
        _field(f"标签：{facet}", _input(f"tag:{facet}", _s(tags.get(facet)), _int(limits.get("tag")) or 30))
        for facet in _strs(pack.get("facets")))
    sayable = _s(entry.get("sayable")) or "careful"
    radios = "".join(
        f"<label class=kn-radio><input type=radio name=sayable value='{v}'{' checked' if v == sayable else ''}>"
        f"{_e(w)}</label>" for v, w in SAYABLE_WORDS.items())
    checked = " checked" if (entry and entry.get("status") == "reviewed") else ""
    button = "'sm primary'" if primary else "sm"
    hidden = (f"<input type=hidden name=pack value='{_e(_s(pack.get('pack')))}'>"
              f"<input type=hidden name=key value='{_e(key)}'>"
              f"<input type=hidden name=base_revision value='{_int(entry.get('revision'))}'>")
    # 不挂 required：哪几格不对交给写作台一次说全（中文、一条一条），不靠浏览器一格一格弹。
    return (
        f"<form class=kn-form data-kn=save novalidate>{hidden}"
        + _field("标题", _input("title", _s(entry.get("title")), _int(limits.get("title")) or 40,
                                placeholder="一句话说清这一条讲什么"))
        + f"<label class=kn-field><span class=kn-lbl>类型</span><select name=kind>{options}</select></label>"
        + facet_inputs
        + _field("别名", _input("aliases", "、".join(_strs(entry.get("aliases"))), 400), ALIASES_HINT)
        + _field("要点", _area("points", "\n".join(_strs(entry.get("points"))), rows=5), POINTS_HINT)
        + _field("注意", _input("caution", _s(entry.get("caution")), _int(limits.get("caution")) or 160,
                                placeholder="最容易说错的那一点（可以不写）"))
        + _field("出处", _area("sources", _sources_text(entry.get("sources")), rows=2), SOURCES_HINT)
        + f"<div class=kn-field><span class=kn-lbl>说法</span><span class=kn-radios>{radios}</span>"
          f"<span class='muted kn-hint'>{_e(SAYABLE_HINT)}</span></div>"
        + _field("版本", _input("as_of", _s(entry.get("as_of")), 10, placeholder="2026 或 2026-09"),
                 "这条知识是哪一年 / 哪个月的规定或情况。")
        + f"<label class=kn-check><input type=checkbox name=publish{checked}>{_e(PUBLISH)}</label>"
        + f"<p class='muted kn-hint'>{_e(PUBLISH_HINT)}</p>"
        + f"<p class=kn-foot><button type=submit class={button}>存</button></p>{_out()}"
          "<ul class=kn-problems hidden></ul></form>")


def _status_button(pack: str, entry: dict, to: str, label: str, *, danger: bool = False, confirm: str = "") -> str:
    cls = "'sm danger-ink'" if danger else "sm"
    ask = f" data-confirm='{_e(confirm)}'" if confirm else ""
    return (f"<button type=button class={cls} data-kn-status='{_e(to)}' data-pack='{_e(pack)}' "
            f"data-key='{_e(_s(entry.get('key')))}' data-rev='{_int(entry.get('revision'))}'{ask}>{_e(label)}</button>")


def _sources_html(sources: Any) -> str:
    items = []
    for src in sources if isinstance(sources, list) else ():
        if not isinstance(src, dict) or not _s(src.get("name")):
            continue
        name, url = _s(src.get("name")), _s(src.get("url"))
        if url.startswith("https://"):
            items.append(f"<a href='{_e(url)}' target=_blank rel='noopener noreferrer'>{_e(name)}</a>")
        else:
            items.append(_e(name))
    return "；".join(items)


def _who_line(entry: dict) -> str:
    bits = [f"第 {_int(entry.get('revision')) or 1} 版"]
    by, at = _s(entry.get("updated_by")), _when(entry.get("updated_at"))
    if by or at:
        bits.append(f"{by or '有人'} {at} 改".strip())
    made = _s(entry.get("created_by"))
    if made and made != by:
        bits.append(f"{made} 建")
    if entry.get("status") == "reviewed" and _s(entry.get("reviewed_by")):
        bits.append(f"核对人 {_s(entry.get('reviewed_by'))}")
    return " · ".join(bits)


def _entry_body(entry: dict, facets: list) -> str:
    tags = entry.get("tags") if isinstance(entry.get("tags"), dict) else {}
    tag_text = "　".join(f"{f}：{_s(tags.get(f))}" for f in facets if _s(tags.get(f)))
    parts = []
    if tag_text:
        parts.append(f"<p class=kn-line>{_e(tag_text)}</p>")
    aliases = _strs(entry.get("aliases"))
    if aliases:
        parts.append(f"<p class=kn-line><span class=muted>别名</span> {_e('、'.join(aliases))}</p>")
    points = _strs(entry.get("points"))
    if points:
        parts.append("<ul class=kn-points>" + "".join(f"<li>{_e(p)}</li>" for p in points) + "</ul>")
    if _s(entry.get("caution")):
        parts.append(f"<p class=kn-line><span class=muted>注意</span> {_e(_s(entry.get('caution')))}</p>")
    src = _sources_html(entry.get("sources"))
    tail = [SAYABLE_WORDS.get(_s(entry.get("sayable")), "")]
    if _s(entry.get("as_of")):
        tail.append(f"版本 {_s(entry.get('as_of'))}")
    parts.append(f"<p class='kn-line muted'>{_e(' · '.join(t for t in tail if t))}"
                 + (f" · 出处 {src}" if src else "") + "</p>")
    return "".join(parts)


def _entry_card(pack: dict, entry: dict, kinds: list, limits: dict, *, open_edit: bool = False,
                with_history_link: bool = True) -> str:
    pid = _s(pack.get("pack"))
    status = _s(entry.get("status"))
    facets = _strs(pack.get("facets"))
    key = _s(entry.get("key"))
    title = _s(entry.get("title"))
    problems = _strs(entry.get("problems"))
    search = " ".join([title, " ".join(_strs(entry.get("aliases"))), " ".join(_strs(entry.get("points"))),
                       _s(entry.get("caution"))]).lower()
    warn = ""
    if problems:
        hidden = "写手看不到它，" if status == "reviewed" else ""
        warn = _note(_e(f"这一条有 {len(problems)} 处要改（{hidden}改好再核过）：" + "；".join(problems)),
                     icon="alert-circle", cls="note kn-bad")
    actions = []
    if status == "draft":
        actions.append(_status_button(pid, entry, "reviewed", "核过"))
    if status == "reviewed":
        actions.append(_status_button(pid, entry, "draft", "改回待核",
                                      confirm="改回待核？写手这会儿起就看不到这一条了，等有人再核过。"))
    if status != "retired":
        actions.append(_status_button(pid, entry, "retired", "退役", danger=True,
                                      confirm=f"退役「{title}」？写手这会儿起就看不到它（不删，能恢复）。"))
    else:
        actions.append(_status_button(pid, entry, "draft", "恢复成待核"))
    if with_history_link:
        actions.append(f"<a class=kn-history href='{_e(_href(pid, key))}'>改动记录</a>")
    actions.append(f"<details class=kn-edit{' open' if open_edit else ''}><summary>改这一条</summary>"
                   f"{_entry_form(pack, entry, kinds, limits, primary=False)}</details>")
    return (f"<article class=kn-entry data-status='{_e(status)}' data-text='{_e(search)}' id='kn-{_e(key)}'>"
            f"<h3>{_chip(STATUS_WORDS.get(status, status), STATUS_CHIP.get(status, ''))}"
            f"{_chip(_s(entry.get('kind')))}<span>{_e(title)}</span></h3>"
            f"<p class=kn-meta>{_e(_who_line(entry))}</p>{warn}{_entry_body(entry, facets)}"
            f"<div class=kn-actions>{''.join(actions)}</div>{_out()}<ul class=kn-problems hidden></ul></article>")


# ---------- 包、订阅 ----------


def _pack_form(pack: Optional[dict], limits: Optional[dict] = None) -> str:
    pack = pack or {}
    limits = limits or {}
    pid = _s(pack.get("pack"))
    label = "存" if pid else "新建"
    return (f"<form class=kn-form data-kn=pack><input type=hidden name=pack value='{_e(pid)}'>"
            + _field("包的名字", _input("title", _s(pack.get("title")), _int(limits.get("pack_title")) or 20,
                                     required=True,
                                     placeholder="比如：国际课程、护肤成分"))
            + _field("标签维度", _input("facets", "、".join(_strs(pack.get("facets"))), 60,
                                     placeholder="比如：体系、科目（最多 4 个，可以不写）"),
                     "给条目分类用；删掉一个标签维度之前，要先把条目里的这个标签清掉。")
            + f"<p class=kn-foot><button type=submit class=sm>{label}</button></p>{_out()}"
            "<ul class=kn-problems hidden></ul></form>")


def _packs_bar(packs: list, current: str, limits: dict) -> str:
    items = []
    for p in packs:
        if not isinstance(p, dict) or not _s(p.get("pack")):
            continue
        counts = p.get("counts") if isinstance(p.get("counts"), dict) else {}
        n_ok, n_wait = _int(counts.get("reviewed")), _int(counts.get("draft"))
        tail = f"已核 {n_ok}" + (f" · 待核 {n_wait}" if n_wait else "")
        here = " aria-current=page" if p.get("pack") == current else ""
        items.append(f"<a class=kn-pack href='{_e(_href(_s(p.get('pack'))))}'{here}>"
                     f"<b>{_e(_s(p.get('title')) or _s(p.get('pack')))}</b><span class=muted>{_e(tail)}</span></a>")
    new = f"<details class=kn-new><summary>新建知识包</summary>{_pack_form(None, limits)}</details>"
    return f"<div class=kn-packs>{''.join(items)}</div>{new}"


def _codes_block(pack: dict, codes: list, max_packs: int) -> str:
    pid = _s(pack.get("pack"))
    rows = []
    for c in codes:
        if not isinstance(c, dict) or not _s(c.get("code")):
            continue
        code = _s(c.get("code"))
        total = _int(c.get("projects"))
        packs = c.get("packs") if isinstance(c.get("packs"), dict) else {}
        have = _int(packs.get(pid))
        if total and have >= total:
            state, on = _chip("都订了", "g"), False
        elif have:
            state, on = _chip(f"订了 {have} 个", "o"), True
        else:
            state, on = _chip("没订", ""), True
        label = "订上" if on else "退订"
        button = (f"<button type=button class=sm data-kn-subscribe='{_e(code)}' data-pack='{_e(pid)}' "
                  f"data-on='{'1' if on else '0'}'>{label}</button>")
        rows.append(f"<div class=kn-code><b>{_e(code)}</b><span class=muted>{total} 个写作台项目</span>"
                    f"{state}{button}{_out()}</div>")
    body = "".join(rows) if rows else _line(_e(NO_CODES), "mn-line muted")
    return (f"<div class=share><p class=addbox-t>哪些项目在用</p>"
            f"<p class='mn-line muted'>{_e(f'按写作台代号订：代号下面的写作台项目都订上（一个项目最多订 {max_packs} 个包），写手下一次写就用得上。')}</p>"
            f"{body}</div>")


def _job_line(job: dict) -> str:
    """写作台回的一单（deskcore/knowledge_drafts.job_view 的形状）→ 一行。"""
    status = _s(job.get("status"))
    word, tone = DRAFT_STATUS.get(status, (status or "?", ""))
    who = _s(job.get("requested_by")) or "有人"
    meta = [f"{who} {_when(job.get('created_at'))} 下的".strip()]
    seeds = _strs(job.get("seeds"))
    if seeds:
        meta.append(f"小红书：{'、'.join(seeds)}（采了 {_int(job.get('notes'))} 篇）")
    meta.append(f"想要 {_int(job.get('want'))} 条")
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    said = []
    if status in ("done", "failed") and result:
        said.append(f"起草了 {_int(result.get('added'))} 条待核")
        skipped = [(k, label) for k, label in (("existing", "包里已有"), ("invalid", "不合格"), ("dropped", "没出处"))
                   if _int(result.get(k))]
        if skipped:
            said.append("、".join(f"{label} {_int(result.get(k))}" for k, label in skipped) + " 条没收")
    if status in ("pending", "running"):
        quiet = _int(job.get("quiet_min"))
        if job.get("stale") is True:
            said.append(f"已经 {quiet} 分钟没动静了：再等等，一直这样就截图发 owner")
        elif quiet:
            said.append(f"{quiet} 分钟前有动静")
    error = _s(job.get("error"))
    body = f"<p class=kn-line>{_chip(word, tone)} <b>{_e(_s(job.get('scope')))}</b></p>"
    body += f"<p class=kn-meta>{_e(' · '.join(meta))}</p>"
    if said:
        body += f"<p class=kn-line>{_e('；'.join(said))}</p>"
    if error:
        body += f"<p class='kn-line kn-err'>{_e(error)}</p>"
    return f"<div class=kn-job>{body}</div>"


def _collect_line(job: "knowledge_collect.Job") -> str:
    """这个面板正在采 / 刚采完的小红书（进程内）。"""
    if job.state == knowledge_collect.COLLECTING:
        text = (f"正在采小红书（{job.by or '有人'}下的，{job.seeds} 个词）：采完自动交给写作台，"
                "过一两分钟刷新这一页看")
        return f"<div class=kn-job><p class=kn-line>{_chip('采小红书中', 'a')} {_e(text)}</p></div>"
    cost = f"采了 {job.notes} 篇笔记，发了 {job.calls} 次请求，约 ¥{job.yuan:.2f}"
    how = job.outcome()                       # TikHub 没通换了 SocialDataX、采到一半都没通……平常是空的
    if how:
        cost += f"；{how}"
    if job.state == knowledge_collect.FAILED:
        return (f"<div class=kn-job><p class=kn-line>{_chip('交单没成', 'o')} {_e(cost)}</p>"
                f"<p class='kn-line kn-err'>{_e(job.message)}</p></div>")
    # 一篇没采到：说清是接口都没通还是词太偏（单子照样交了）
    nothing = f"<p class=kn-line>{_e(job.message)}</p>" if not job.notes and job.message else ""
    return f"<div class=kn-job><p class='kn-meta'>{_e(f'上一次小红书：{cost}')}</p>{nothing}</div>"


def _draft_form(pack: str) -> str:
    want = (f"<input type=number name=want value={knowledge_collect.WANT_DEFAULT} min={knowledge_collect.WANT_MIN} "
            f"max={knowledge_collect.WANT_MAX} step=1 inputmode=numeric>")
    return (f"<details class=kn-draft><summary>下一单</summary>"
            f"<form class=kn-form data-kn=draft novalidate><input type=hidden name=pack value='{_e(pack)}'>"
            + _field("要覆盖什么", _input("scope", "", knowledge_collect.SCOPE_MAX, required=True,
                                     placeholder=SCOPE_PLACEHOLDER), SCOPE_HINT)
            + _field("小红书搜索词（可以不填）", _input("seeds", "", knowledge_collect.SEEDS_MAX * (knowledge_collect.SEED_MAX + 1),
                                               placeholder="比如：两三个大家真会搜的词"), SEEDS_HINT)
            + _field("想要几条", want, WANT_HINT)
            + f"<p class=kn-foot><button type=submit class=sm>下单</button></p>{_out()}"
            "<ul class=kn-problems hidden></ul></form></details>")


def _drafts_block(detail: dict, collecting: Optional["knowledge_collect.Job"]) -> str:
    """「自动起草」那一块。写作台不是能起草的那一版（回包里没有 `drafts_ready`）→ 空串。"""
    if "drafts_ready" not in detail:
        return ""
    head = f"<p class=addbox-t>{_e(DRAFT_TITLE)}</p><p class='mn-line muted'>{_e(DRAFT_LEDE)}</p>"
    if detail.get("drafts_ready") is not True:
        return f"<div class=share>{head}{_line(_e(DRAFT_NOT_READY), 'mn-line muted')}</div>"
    jobs = [j for j in detail.get("drafts") or [] if isinstance(j, dict)]
    rows = []
    if collecting is not None:
        rows.append(_collect_line(collecting))
    rows.extend(_job_line(j) for j in jobs)
    listing = "".join(rows) if rows else _line(_e(DRAFT_NONE), "mn-line muted")
    busy = (any(_s(j.get("status")) in ("pending", "running") for j in jobs)
            or (collecting is not None and collecting.state == knowledge_collect.COLLECTING))
    form = _line(_e(DRAFT_WAIT), "mn-line muted") if busy else _draft_form(_s(detail.get("pack")))
    return f"<div class=share>{head}{listing}{form}</div>"


def _filters(counts: dict) -> str:
    def btn(value: str, label: str, n: Optional[int] = None) -> str:
        tail = f" {n}" if n is not None else ""
        return f"<button type=button class=sm data-kn-filter='{value}' aria-pressed=false>{_e(label)}{tail}</button>"
    return ("<div class=kn-filter role=group aria-label=按状态筛>"
            + btn("draft", "待核", _int(counts.get("draft"))) + btn("reviewed", "已核", _int(counts.get("reviewed")))
            + btn("retired", "退役", _int(counts.get("retired"))) + btn("all", "全部")
            + "<input type=search id=knSearch placeholder='搜标题、别名、要点' aria-label='搜标题、别名、要点'>"
            "</div>")


def _pack_section(detail: dict, codes: list, kinds: list, limits: dict,
                  collecting: Optional["knowledge_collect.Job"] = None) -> str:
    entries = [e for e in detail.get("entries") or [] if isinstance(e, dict)]
    counts = detail.get("counts") if isinstance(detail.get("counts"), dict) else {}
    facets = _strs(detail.get("facets"))
    meta = [f"标签维度：{'、'.join(facets)}" if facets else "没有标签维度"]
    if _s(detail.get("updated_by")):
        meta.append(f"{_s(detail.get('updated_by'))} {_when(detail.get('updated_at'))} 改过".strip())
    head = (f"<div class=kn-head><h2>{_e(_s(detail.get('title')))}</h2>"
            f"<p class='mn-line muted'>{_e(' · '.join(meta))}</p>"
            f"<details class=kn-edit><summary>改这个包的名字和标签维度</summary>{_pack_form(detail, limits)}</details></div>")
    add = (f"<details class='kn-add' id=knAdd><summary>加一条</summary>"
           f"{_entry_form(detail, None, kinds, limits, primary=True)}</details>")
    cards = "".join(_entry_card(detail, e, kinds, limits) for e in entries)
    listing = (f"<div id=knList>{cards}</div><p class='mn-line muted' id=knNone hidden>{_e(NO_MATCH)}</p>"
               if entries else _empty(_e(NO_ENTRIES)))
    return (f"<section class=addbox>{head}{_codes_block(detail, codes, _int(limits.get('project_packs')) or 5)}"
            f"{_drafts_block(detail, collecting)}"
            f"<div class=share><p class=addbox-t>条目</p>{_filters(counts)}{add}{listing}</div></section>")


def _history(detail: dict) -> str:
    rows = []
    facets = _strs(detail.get("facets"))
    for h in detail.get("history") or []:
        if not isinstance(h, dict):
            continue
        what = ACTION_WORDS.get(_s(h.get("action")), _s(h.get("action")))
        status = STATUS_WORDS.get(_s(h.get("status")), _s(h.get("status")))
        line = f"第 {_int(h.get('revision'))} 版 · {_s(h.get('by')) or '有人'} {_when(h.get('at'))} {what} · 存成{status}"
        rows.append(f"<details class=kn-ver><summary>{_e(line)}</summary>"
                    f"<p class=kn-line><b>{_e(_s(h.get('title')))}</b> {_chip(_s(h.get('kind')))}</p>"
                    f"{_entry_body(h, facets)}</details>")
    if not rows:
        return _line(_e("还没有改动记录。"), "mn-line muted")
    return "".join(rows)


def _entry_page(detail: dict, kinds: list, limits: dict) -> str:
    entries = [e for e in detail.get("entries") or [] if isinstance(e, dict)]
    pid = _s(detail.get("pack"))
    back = f"<p class=mn-line><a href='{_e(_href(pid))}'>← 回到「{_e(_s(detail.get('title')))}」</a></p>"
    if not entries:
        return back + _empty(_e("这一条找不到了。"))
    card = _entry_card(detail, entries[0], kinds, limits, with_history_link=False)
    return (f"<section class=addbox>{back}{card}<div class=share><p class=addbox-t>改动记录（最近 10 版，新的在上）</p>"
            f"{_history(detail)}</div></section>")


# ---------- 整页 ----------


def page(*, reply: Optional["ops_desk.Knowledge"], desk_on: bool, pack: str = "", key: str = "",
         csrf: str = "", collecting: Optional["knowledge_collect.Job"] = None) -> str:
    """/ops/knowledge 整页。`reply` 是 ops_knowledge.Knowledge.view 的结果（写作台没接上时 None、`desk_on` False）；
    `collecting` 是这个面板正在采 / 刚采完的、当前这个包的小红书（ops_knowledge.Knowledge.collecting）。"""
    top = _bd_top(PATH, WHEN, TOP_LINKS)
    parts = []
    data = reply.data if (reply is not None and reply.outcome == ops_desk.OK and isinstance(reply.data, dict)) else None
    if not desk_on:
        parts.append(_note(_e(ops_knowledge.DESK_OFF), icon="lock"))
    elif data is None:
        outcome = reply.outcome if reply is not None else ops_desk.FAILED
        said = {ops_desk.DENIED: ops_knowledge.DENIED, ops_desk.NOT_READY: ops_knowledge.NOT_READY}.get(
            outcome, (reply.message if reply is not None and reply.message else "") or "写作台这次没回：过一会儿刷新再看")
        parts.append(_note(_e(said), icon="alert-circle"))
    else:
        if reply.message:
            parts.append(_note(_e(reply.message), icon="alert-circle"))
        if data.get("on") is not True:
            parts.append(f"<div class=tip><p>{_e(SWITCH_OFF)}</p></div>")
        limits = data.get("limits") if isinstance(data.get("limits"), dict) else {}
        kinds = _strs(data.get("kinds"))
        packs = [p for p in data.get("packs") or [] if isinstance(p, dict)]
        codes = [c for c in data.get("codes") or [] if isinstance(c, dict)]
        detail = data.get("pack_detail") if isinstance(data.get("pack_detail"), dict) else None
        who = (f"<div class=kn-who><label for=knWho>{_e(WHO_LABEL)}</label>"
               f"<input id=knWho type=text maxlength={ops_knowledge.MAX_EDITOR} autocomplete=nickname "
               f"placeholder='比如：小王' aria-describedby=knWhoHint><span class='muted kn-hint' id=knWhoHint>"
               f"{_e(WHO_HINT)}</span></div>")
        parts.append(who)
        current = _s(detail.get("pack")) if detail else ""
        parts.append(f"<div class=share><p class=addbox-t>知识包</p>{_packs_bar(packs, current, limits)}</div>")
        if not packs:
            parts.append(_empty(_e(NO_PACKS)))
        elif detail is not None and key:
            parts.append(_entry_page(detail, kinds, limits))
        elif detail is not None:
            parts.append(_pack_section(detail, codes, kinds, limits, collecting))
    header = (f"<header class=ph><p class=eb>内部，勿外发</p><h1>{_e(TITLE)}</h1>"
              f"<p class=lede>{_e(LEDE)}</p></header>"
              "<div class=out id=knSay role=status aria-live=polite></div>")
    side = f"<aside class=side><div class=brand>{_LOGO}<span>运营</span></div></aside>"
    inner = (f"<style>{_KN_STYLE}</style><div class='app ops-app'>{side}<div class='main bd-page'>{top}"
             f"<div class=content>{header}{''.join(parts)}</div></div></div>")
    return _shell(TITLE, inner, csrf=csrf, theme_in_body=False, script=_BOARD_SCRIPT + _KN_SCRIPT)


_KN_STYLE = (
    ".kn-who{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px;margin:0 0 20px}"
    ".kn-who label{font-weight:600}"
    ".kn-who input{flex:0 1 20em;min-width:12em}"
    ".kn-who input[data-missing]{outline:2px solid var(--danger);outline-offset:1px}"
    ".kn-packs{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 8px}"
    ".kn-pack{display:inline-flex;flex-direction:column;gap:2px;padding:8px 12px;border:1px solid var(--border);"
    "border-radius:var(--radius-control);color:inherit;text-decoration:none;min-width:8em}"
    ".kn-pack[aria-current]{border-color:var(--primary);background:var(--tint-primary)}"
    ".kn-pack span{font-size:var(--mi)}"
    ".kn-head h2{margin:0 0 4px}"
    ".kn-code{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;padding:6px 0;border-top:1px solid var(--rule)}"
    ".kn-code .out{flex-basis:100%;margin-top:0}"
    ".kn-filter{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin:0 0 12px}"
    ".kn-filter button[aria-pressed=true]{border-color:var(--primary);background:var(--tint-primary)}"
    ".kn-filter input{flex:1 1 12em;min-width:10em}"
    ".kn-entry{padding:12px 0;border-top:1px solid var(--rule)}"
    ".kn-entry[hidden]{display:none}"
    ".kn-entry h3{display:flex;flex-wrap:wrap;align-items:center;gap:4px;margin:0 0 4px;font-size:1em}"
    ".kn-entry h3 .chip{margin:0}"
    ".kn-meta{margin:0 0 6px;color:var(--t3);font-size:var(--mi)}"
    ".kn-line{margin:2px 0}"
    ".kn-points{margin:4px 0 4px 1.2em;padding:0}"
    ".kn-actions{display:flex;flex-wrap:wrap;align-items:flex-start;gap:6px 10px;margin-top:6px}"
    ".kn-actions details{flex-basis:100%}"
    ".kn-history{font-size:var(--sm);align-self:center}"
    ".kn-form{max-width:44em}"
    ".kn-field{display:block;margin:10px 0 0}"
    ".kn-lbl{display:block;margin:0 0 2px;font-weight:600;font-size:var(--sm)}"
    ".kn-field input[type=text],.kn-field textarea,.kn-field select{width:100%;box-sizing:border-box}"
    ".kn-hint{display:block;font-size:var(--mi);margin-top:2px}"
    ".kn-radios{display:flex;gap:16px}"
    ".kn-check{display:flex;align-items:center;gap:6px;margin:12px 0 0;font-weight:600}"
    ".kn-foot{margin:10px 0 0}"
    ".kn-problems{margin:4px 0 0 1.2em;padding:0;color:var(--danger-deep);font-size:var(--sm)}"
    ".kn-problems[hidden]{display:none}"
    ".kn-bad{margin:4px 0}"
    ".kn-ver{padding:6px 0;border-top:1px solid var(--rule)}"
    ".kn-add{margin:0 0 8px}"
    ".kn-job{padding:8px 0;border-top:1px solid var(--rule)}"
    ".kn-job .chip{margin:0 4px 0 0}"
    ".kn-err{color:var(--danger-deep)}"
    ".kn-draft{margin:8px 0 0}"
    ".kn-field input[type=number]{width:6em}"
)

# 页面脚本：名字记在 localStorage；表单 / 按钮 → POST /api/ops/knowledge（带 X-Panel-Token）；回包只用 textContent。
# 存成功、页面上没有别的没存的字 → 那句话记进 sessionStorage、整页刷新；有 → 不刷、说一句。筛选（状态 + 搜字）只在浏览器里。
_KN_SCRIPT = r"""
(function(){
  var token = document.body.dataset.csrf || "";
  var WHO_KEY = "linkcheck.kn.who", SAY_KEY = "linkcheck.kn.say", FILTER_KEY = "linkcheck.kn.filter";
  var who = document.getElementById("knWho");
  var top = document.getElementById("knSay");
  var dirty = [];
  function store(kind){ try { return window[kind]; } catch (e) { return null; } }
  var local = store("localStorage"), session = store("sessionStorage");
  if (who && local) { who.value = local.getItem(WHO_KEY) || ""; }
  if (who) who.addEventListener("input", function(){
    who.removeAttribute("data-missing");
    if (local) local.setItem(WHO_KEY, who.value.trim());
  });
  function tell(el, text, state){
    if (!el) return;
    el.textContent = text || "";
    if (state) el.setAttribute("data-state", state); else el.removeAttribute("data-state");
  }
  function problems(box, list){
    if (!box) return;
    while (box.firstChild) box.removeChild(box.firstChild);
    (list || []).forEach(function(p){ var li = document.createElement("li"); li.textContent = String(p); box.appendChild(li); });
    if (list && list.length) box.removeAttribute("hidden"); else box.setAttribute("hidden", "");
  }
  if (session && top) {
    var said = session.getItem(SAY_KEY);
    if (said) { session.removeItem(SAY_KEY); tell(top, said, "ok"); }
  }
  function editor(){
    var name = who ? who.value.trim() : "";
    if (!name && who) { who.setAttribute("data-missing", "1"); who.focus(); if (who.scrollIntoView) who.scrollIntoView({block: "center"}); }
    return name;
  }
  function others(form){ return dirty.filter(function(f){ return f !== form && document.body.contains(f); }); }
  function done(form, out, data){
    if (form) dirty = dirty.filter(function(f){ return f !== form; });
    var msg = (data && data.message) || "存好了";
    if (others(form).length) { tell(out, msg + "（页面上还有没存的改动：存完再刷新看最新的样子）", "ok"); return; }
    if (session) session.setItem(SAY_KEY, msg);
    window.location.reload();
  }
  function send(body, out, box, btn, form){
    if (btn) btn.disabled = true;
    tell(out, "正在交给写作台…", "");
    problems(box, []);
    fetch("/api/ops/knowledge", {method: "POST", credentials: "same-origin",
      headers: {"X-Panel-Token": token, "Content-Type": "application/json"}, body: JSON.stringify(body)})
      .then(function(r){ return r.json().catch(function(){ return {}; }).then(function(d){ return {ok: r.ok, d: d}; }); })
      .then(function(res){
        if (btn) btn.disabled = false;
        if (res.ok && res.d && res.d.ok) { done(form, out, res.d); return; }
        tell(out, (res.d && res.d.error) || "没存上：过一会儿再试", "error");
        problems(box, res.d && res.d.problems);
      })
      .catch(function(){ if (btn) btn.disabled = false; tell(out, "没连上面板：过一会儿再试（填的字还在）", "error"); });
  }
  function value(form, name){ var el = form.elements[name]; return el ? String(el.value || "") : ""; }
  document.addEventListener("input", function(ev){
    var form = ev.target && ev.target.closest ? ev.target.closest("form.kn-form") : null;
    if (form && dirty.indexOf(form) < 0) dirty.push(form);
  });
  window.addEventListener("beforeunload", function(ev){
    if (dirty.filter(function(f){ return document.body.contains(f); }).length) { ev.preventDefault(); ev.returnValue = ""; }
  });
  document.addEventListener("submit", function(ev){
    var form = ev.target;
    if (!form || !form.getAttribute || !form.getAttribute("data-kn")) return;
    ev.preventDefault();
    var out = form.querySelector(".out"), box = form.querySelector(".kn-problems");
    var btn = form.querySelector("button[type=submit]");
    var name = editor();
    if (!name) { tell(out, "先在页面最上面填你的名字（每次改都会记下是谁改的）", "error"); return; }
    if (form.getAttribute("data-kn") === "draft") {
      send({action: "draft", editor: name, pack: value(form, "pack"), scope: value(form, "scope"),
            seeds: value(form, "seeds"), want: value(form, "want")}, out, box, btn, form);
      return;
    }
    if (form.getAttribute("data-kn") === "pack") {
      send({action: "pack", editor: name, pack: value(form, "pack"), title: value(form, "title"),
            facets: value(form, "facets")}, out, box, btn, form);
      return;
    }
    var tags = {};
    Array.prototype.forEach.call(form.elements, function(el){
      if (el.name && el.name.indexOf("tag:") === 0) tags[el.name.slice(4)] = String(el.value || "");
    });
    var say = form.querySelector("input[name=sayable]:checked");
    var pub = form.elements["publish"];
    send({action: "save", editor: name, pack: value(form, "pack"), key: value(form, "key"),
          base_revision: parseInt(value(form, "base_revision"), 10) || 0, publish: !!(pub && pub.checked),
          entry: {title: value(form, "title"), kind: value(form, "kind"), tags: tags, aliases: value(form, "aliases"),
                  points: value(form, "points"), caution: value(form, "caution"), sources: value(form, "sources"),
                  sayable: say ? say.value : "", as_of: value(form, "as_of")}}, out, box, btn, form);
  });
  function ask(btn, text, yes){
    if (!text) { yes(); return; }
    var danger = btn.classList.contains("danger-ink");
    if (typeof window.bwAskOr === "function") {
      window.bwAskOr(btn, {text: text, title: btn.textContent, ok: btn.textContent, danger: danger}, yes); return;
    }
    if (confirm(text)) yes();
  }
  document.addEventListener("click", function(ev){
    var btn = ev.target && ev.target.closest ? ev.target.closest("button[data-kn-status],button[data-kn-subscribe],button[data-kn-filter]") : null;
    if (!btn) return;
    if (btn.hasAttribute("data-kn-filter")) { filter(btn.getAttribute("data-kn-filter")); return; }
    // 只认这一张卡 / 这一行自己的那句话（:scope >），不落进卡里折着的「改这一条」表单。
    var holder = btn.closest(".kn-entry") || btn.closest(".kn-code");
    var out = holder ? holder.querySelector(":scope > .out") : top;
    var box = holder ? holder.querySelector(":scope > .kn-problems") : null;
    if (btn.hasAttribute("data-kn-subscribe")) {
      send({action: "subscribe", code: btn.getAttribute("data-kn-subscribe"), pack: btn.getAttribute("data-pack"),
            on: btn.getAttribute("data-on") === "1"}, out, box, btn, null);
      return;
    }
    var name = editor();
    if (!name) { tell(out, "先在页面最上面填你的名字（每次改都会记下是谁改的）", "error"); return; }
    ask(btn, btn.getAttribute("data-confirm"), function(){
      send({action: "status", editor: name, pack: btn.getAttribute("data-pack"), key: btn.getAttribute("data-key"),
            base_revision: parseInt(btn.getAttribute("data-rev"), 10) || 0, to: btn.getAttribute("data-kn-status")},
           out, box, btn, null);
    });
  });
  var list = document.getElementById("knList"), none = document.getElementById("knNone");
  var search = document.getElementById("knSearch");
  var current = "all";
  function apply(){
    if (!list) return;
    var q = search ? search.value.trim().toLowerCase() : "", shown = 0;
    Array.prototype.forEach.call(list.querySelectorAll(".kn-entry"), function(card){
      var ok = (current === "all" || card.getAttribute("data-status") === current) &&
               (!q || (card.getAttribute("data-text") || "").indexOf(q) >= 0);
      if (ok) { card.removeAttribute("hidden"); shown++; } else card.setAttribute("hidden", "");
    });
    if (none) { if (shown) none.setAttribute("hidden", ""); else none.removeAttribute("hidden"); }
  }
  function filter(value){
    current = value;
    Array.prototype.forEach.call(document.querySelectorAll("button[data-kn-filter]"), function(b){
      b.setAttribute("aria-pressed", b.getAttribute("data-kn-filter") === value ? "true" : "false");
    });
    if (session) session.setItem(FILTER_KEY, value);
    apply();
  }
  if (search) search.addEventListener("input", apply);
  if (list) {
    var saved = session ? session.getItem(FILTER_KEY) : "";
    var draftBtn = document.querySelector("button[data-kn-filter=draft]");
    var hasDraft = !!list.querySelector(".kn-entry[data-status=draft]");
    filter(saved || (hasDraft && draftBtn ? "draft" : "reviewed"));
    if (!list.querySelector(".kn-entry:not([hidden])") && !saved) filter("all");
  }
})();
"""
