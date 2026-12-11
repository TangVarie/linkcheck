"""运营面板（/ops，2026-12-11 加）的 HTML：一页，按项目一块一块往下排。写操作在 ops.py，路由在 panel.py。

每个项目一块（面板上的项目顺序，`period_check.codes_of`；结案的表只属于它们的代号不列）：
最上面一行写作台代号（对上了哪个 / 还没对上、建议、「对上」「换」「解除」，写作台没接上就没有这一行，见 ops.py
「写作台代号」）、① 节点 ② 指标 ③ 方向和知识文件 ④ AI 整理结果（从写作台读的，ops_desk）⑤ 发现（折起来）。
表还没建 → 只有一句说明和「建「项目要事」表」按钮（走 POST /api/projects/notes_table）。

样式尽量借现成的（样式表几个页面共用，加一条别的页面的字节就变了）：借流量看板那几页的版式（`.bd-page`、顶栏；
顶栏只有「工作台」一个链接，`TOP_LINKS`）、
「加表」框（`.addbox`、`.row`）、发丝线小节（`.share`）、明细表（`.dl`）、折叠（`.fold`）、`.out`（保留换行）。
只为「AI 找节点和指标」的草稿加了四条（`.ops-draft`、`.ops-draft-err`：格子下面的原话、没存上的原因、要填的格子标红）。
表里来的字、写作台来的字（项目名、卡的全文、一句话说明、文件名）一律过 `_e`；浏览器那头显示回包也只用 textContent。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from . import manual_numbers, milestones, ops, period_check, project_notes as pn
from .milestones_view import _when
from .panel_view import _BOARD_SCRIPT, _bd_top, _clock, _e, _icon, _shell
from .period_view import (LOADING, MISSING_COLUMN, NO_REGISTRY, NOTES_DELETED, NOTES_NEED_BASE,
                          NOTES_WAIT_BASE, READ_ERROR, READ_ERROR_FIRST, _empty, _line, _note)

TITLE = "运营面板"
WHEN = "运营面板 · 写进「项目要事」表"
# 顶栏只有「工作台」（回 /）：三个面板不互相跳，统一从工作台进（owner 12-08 / 12-11），不链监控面板、策略面板。
TOP_LINKS = (("/", "工作台"),)
LEDE = ("运营在这一页上记节点、指标，上传方向、知识文件，不用打开飞书表。"
        "写进去的就是策略页读的那一份。")
NO_TABLE = "「项目要事」表还没建：点下面的按钮建一张，建好就能在这一页上填。"
TABLE_BUTTON = "建「项目要事」表"
TABLE_AGAIN = "重新建一张"
NO_FILES_COLUMN = "表里缺「附件」列：上传的原文件没地方放。点下面的按钮补上（只加这一列，别的列不动）。"
FILES_BUTTON = "补上「附件」列"
PROBLEM_ROWS = "表里有 {n} 行读不懂，这一页不显示：去监控面板「项目要事」那一小块看是哪几行。"
NO_CODES = "面板上还没有项目。"
DELETE_WARNING = "删了这一行，写手那边已经整理好的背景卡不会跟着退，要退找 owner。"
DESK_OFF = "后台 AI 整理还没接上：文件已存，接上以后要重新上传一次。"
DESK_UNREAD = "这次没读到写作台。"
IN_BRIEF_ON = "写手简报里带不带卡：已带上。"
IN_BRIEF_OFF = "写手简报里带不带卡：还没带上：owner 过目首批以后打开。"
NO_DESK_PROJECT = "这个代号还没对上在写的写作台项目。"
CARD_TITLE = "写手会拿到的背景卡"
CARD_GAPS = "后台说还缺的资料："
RESEND = "重新交给后台"
# 指标的目标（12-11 晚放宽，见 project_notes.parse_target）。
TARGET_HELP = "目标：写一个数、一个范围（180-200）或「180 以上」都行；写不成数的也能存，进度自己核。"
TARGET_PLACEHOLDER = "目标，比如 10、180-200"
SELF_CHECK = "自己核"
# 指标名怎么数（12-11 晚认得更宽，见 project_notes.AUTO_METRICS）：每个指标名字后面写一句。
SYSTEM_COUNTS = "系统自己数：{kind}"
NAME_HELP = ("名字写成 篇数 / 爆贴 / 大爆 / 置顶（或常见说法，比如爆文、笔记数）系统就自己数；"
             "括号里可以留原话，比如「爆贴（爆文）」。别的也能存，进度自己核。")
# AI 找节点和指标（12-11 晚加，见 ops.py 最后一节、ops_ai.py）。没配 DEEPSEEK_API_KEY 就没有这个按钮。
DRAFT_BUTTON = "AI 找节点和指标"
DRAFT_NODES = "节点（AI 草拟）"
DRAFT_METRICS = "指标（AI 草拟）"
DRAFT_SAVE = "把勾上的存进表"
DRAFT_DROP = "不要了"
DRAFT_AGAIN = "重新读一遍"
DRAFT_RETRY = "再试一次"
DRAFT_PICK = "存这一条"
DRAFT_QUOTE = "文件原话："
DRAFT_WAIT = "正在取文件、读字，再让 AI 找节点和指标…"
DRAFT_SLOW = "比平时久一些（文件长，或者 AI 忙），还在读，别关这一页。"
DRAFT_UNPICKED = "一条都没勾上：勾上要存的那几条再点。"
DRAFT_MISSING = "标红的格子要填上才能存（指标要写截止日和目标）。"
DRAFT_SAVING = "正在存…"
DRAFT_NET = "网络断了，没成，稍后再试。"
# 写作台代号那一行（12-11 晚加，见 ops.py「写作台代号」）。
LINKED = "写作台：{code}"
LINKED_ACTIVE = "在写的 {n} 个：{names}"
LINKED_INACTIVE = "另有 {n} 个近 30 天没写稿"
LINKED_IDLE = "近 30 天没写稿，交上去不会整理（要先在写作台上写一批）"
LINKED_UNLISTED = "（写作台这次没列出这个代号）"
NOT_LINKED = "还没对上写作台代号，交文件会被拒。"
NOT_LINKED_UNREAD = "还没对上写作台代号；这次没读到写作台的代号表，过一会儿刷新"
SUGGEST = "建议：{code}（写作台里叫 {names}）"
SUGGEST_IDLE = "建议：{code}（近 30 天没写稿）"
USE_IT = "用这个"
LINK_IT = "对上"
CHANGE = "换"
UNLINK = "解除"
PICK = "选写作台代号"
IDLE = "近 30 天没写稿"
LINK_HELP = "代号是写作台那边的项目代号；对上一次就记住，以后传文件、看整理结果都按它。"
NOT_LINKED_RESULT = "还没对上写作台代号，对上以后这里才有整理结果。"
NAMES_SHOWN = 3

STATE_TEXT = {"pending": "整理中", "building": "整理中", "ready": "整理好了", "failed": "没整理成",
              "invalid": "没整理成", "retired": "换下了"}


# ---------- 小件 ----------


def _when_chip(days: int) -> str:
    text = _e(_when(days))
    return f"<span class='chip r'>{text}</span>" if 0 <= days <= milestones.RED_DAYS else text


def _at(text: str) -> str:
    """写作台给的时刻（ISO，带时区）→ 北京时间「12-12 10:09」；读不懂照原样（转义）。"""
    try:
        moment = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return _e(text)
    if moment.tzinfo is None:
        return _e(text)
    return _e(moment.astimezone(period_check.BEIJING).strftime("%m-%d %H:%M"))


def _out() -> str:
    return "<div class=out role=status aria-live=polite></div>"


def _hidden(name: str, value: str) -> str:
    return f"<input type=hidden name={name} value='{_e(value)}'>"


def _submit(label: str) -> str:
    return f"<button type=submit class='sm primary'>{_e(label)}</button>"


def _delete(rid: str, warn: str = "") -> str:
    ask = "删掉这一行？" + (f"\n\n{warn}" if warn else "")
    return (f"<button type=button class='sm danger' data-ops-delete='{_e(rid)}' "
            f"data-confirm='{_e(ask)}'>删</button>")


def _edit(note: pn.Note, inner: str) -> str:
    return (f"<details><summary>改</summary><form class=row data-ops=edit>{_hidden('record_id', note.record_id)}"
            f"{inner}{_submit('存')}{_out()}</form></details>")


def _day_input(value: str) -> str:
    return f"<input type=date name=day value='{_e(value)}' required aria-label=日期>"


def _text_input(name: str, value: str, placeholder: str, limit: int, *, required: bool = True) -> str:
    need = " required" if required else ""
    return (f"<input type=text name={name} value='{_e(value)}' maxlength={limit}{need} "
            f"placeholder='{_e(placeholder)}' aria-label='{_e(placeholder)}'>")


def _table(head: tuple, rows: list) -> str:
    if not rows:
        return ""
    th = "".join(f"<th>{_e(h)}</th>" for h in head)
    return f"<div class=tablewrap><table class=dl><thead><tr>{th}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"


def _add_form(code: str, kind: str, today: str, fields: str) -> str:
    return (f"<form class=row data-ops=add>{_hidden('code', code)}{_hidden('kind', kind)}"
            f"{_day_input(today)}{fields}{_submit('加一条')}{_out()}</form>")


# ---------- 一个项目的五小节 ----------


def _nodes(code: str, notes, today) -> str:
    rows = []
    for note in sorted(pn.of(notes, code, (pn.NODE,)), key=lambda n: (n.day, n.row)):
        days = (note.day - today).days
        edit = _edit(note, _day_input(note.day.isoformat())
                     + _text_input("text", note.text, "事项", ops.MAX_TEXT))
        rows.append(f"<tr><td>{_e(note.day.isoformat())}</td><td>{_e(note.text)}</td>"
                    f"<td>{_when_chip(days)}</td><td>{edit}{_delete(note.record_id)}</td></tr>")
    body = _table(("日期", "事项", "还剩几天", ""), rows) or _line("还没有节点。")
    add = _add_form(code, pn.NODE, today.isoformat(), _text_input("text", "", "事项", ops.MAX_TEXT))
    return f"<div class=share><p class=addbox-t>节点</p>{body}{add}</div>"


def _counted(note: pn.Note) -> str:
    """名字后面那一句：系统自己数哪一种，还是自己核。目标读不出数（「进入搜索前三」）的没有线，名字认得也是自己核
    （和策略页 milestones 一样）。"""
    kind = pn.auto_metric(note.text) if note.target is not None else ""
    return SYSTEM_COUNTS.format(kind=kind) if kind else SELF_CHECK


def _metrics(code: str, notes, today) -> str:
    rows = []
    for note in sorted(pn.of(notes, code, (pn.METRIC,)), key=lambda n: (n.day, n.row)):
        target = note.target_text or _target(note.target)
        edit = _edit(note, _day_input(note.day.isoformat())
                     + _text_input("text", note.text, "指标名称", ops.MAX_TEXT)
                     + _text_input("target", target, TARGET_PLACEHOLDER, ops.MAX_TARGET))
        rows.append(f"<tr><td>{_e(note.text)} <span class=muted>· {_e(_counted(note))}</span></td>"
                    f"<td>{_e(target)}</td><td>{_e(note.day.isoformat())}</td>"
                    f"<td>{edit}{_delete(note.record_id)}</td></tr>")
    body = _table(("名称", "目标", "截止日", ""), rows) or _line("还没有指标。")
    add = _add_form(code, pn.METRIC, today.isoformat(),
                    _text_input("text", "", "指标名称", ops.MAX_TEXT)
                    + _text_input("target", "", TARGET_PLACEHOLDER, ops.MAX_TARGET))
    return (f"<div class=share><p class=addbox-t>指标（日期是截止日）</p>{body}{add}"
            f"{_line(_e(NAME_HELP), 'mn-line muted')}{_line(_e(TARGET_HELP), 'mn-line muted')}</div>")


def _target(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value)


# ---------- 写作台代号那一行 ----------


def _names(projects) -> str:
    """写作台项目名：最多摆 3 个，多的写「等 N 个」（N 是一共几个）。转义好的。"""
    names = "、".join(_e(name) for name in projects[:NAMES_SHOWN])
    return names + (f"等 {len(projects)} 个" if len(projects) > NAMES_SHOWN else "")


def _option(entry: "ops_desk.DeskCode", selected: str) -> str:
    """下拉里的一项：「DEMO · 名甲、名乙」，近 30 天没写稿的「DEMO2 · 近 30 天没写稿」。"""
    text = f"{_e(entry.code)} · " + (_names(entry.projects) if entry.projects else _e(IDLE))
    chosen = " selected" if entry.code == selected else ""
    return f"<option value='{_e(entry.code)}'{chosen}>{text}</option>"


def _picker(code: str, desk_codes: list, selected: str = "") -> str:
    """下拉选写作台代号 +「对上」（POST /api/ops/desk_code）。没选不让交（required，第一项是空的）。"""
    options = "".join(_option(entry, selected) for entry in desk_codes)
    return (f"<form class=row data-ops=desk_code>{_hidden('code', code)}"
            f"<select name=desk_code required aria-label='{_e(PICK)}'><option value=''>{_e(PICK)}</option>"
            f"{options}</select>{_submit(LINK_IT)}{_out()}</form>")


def _set_form(code: str, desk_code: str, label: str, cls: str = "sm primary") -> str:
    """一个按钮直接把这个面板代号对上 `desk_code`（「用这个」）或解除（`desk_code` 空，「解除」）。"""
    return (f"<form class=row data-ops=desk_code>{_hidden('code', code)}{_hidden('desk_code', desk_code)}"
            f"<button type=submit class='{cls}'>{_e(label)}</button>{_out()}</form>")


def _linked_line(link: "ops.Link", listed: Optional[dict]) -> str:
    text = _e(LINKED.format(code=link.desk_code))
    if listed is None:
        return text
    entry = listed.get(link.desk_code)
    if entry is None:
        return text + _e(LINKED_UNLISTED)
    if not entry.projects:
        return f"{text} · {_e(LINKED_IDLE)}"
    # 几句固定的话里没有要转义的字：填进去的项目名先转义好（_names）。
    text += " · " + LINKED_ACTIVE.format(n=len(entry.projects), names=_names(entry.projects))
    if entry.inactive:
        text += " · " + _e(LINKED_INACTIVE.format(n=entry.inactive))
    return text


def _link_block(code: str, names: list, link: "ops.Link", desk_codes: Optional[list], *, help_line: bool) -> str:
    """这个项目对上的写作台代号那一行（写作台接上了才有）。对上了：写作台那边在写哪几个项目 + 「换」（人对上的还能
    「解除」）；没对上：一句会被拒、像的那个建议 +「用这个」、下拉 +「对上」。代号表这次没读到：只说一句，不给选。"""
    listed = None if desk_codes is None else {entry.code: entry for entry in desk_codes}
    if link.desk_code:
        line = _line(_linked_line(link, listed))
        if listed is None:
            return line
        unlink = _set_form(code, "", UNLINK, "sm") if link.explicit else ""
        return (f"{line}<details><summary>{_e(CHANGE)}</summary>"
                f"{_picker(code, desk_codes, link.desk_code)}{unlink}</details>")
    if listed is None:
        return _line(_e(NOT_LINKED_UNREAD))
    parts = [_line(_e(NOT_LINKED))]
    best = ops.suggest_desk_code(code, names, desk_codes)
    if best is not None:
        said = (SUGGEST.format(code=_e(best.code), names=_names(best.projects)) if best.projects
                else SUGGEST_IDLE.format(code=_e(best.code)))
        parts.append(_line(said) + _set_form(code, best.code, USE_IT))
    parts.append(_picker(code, desk_codes))
    if help_line:
        parts.append(_line(_e(LINK_HELP), "mn-line muted"))
    return "".join(parts)


def _file_links(note: pn.Note) -> str:
    if not note.files:
        return "<span class=muted>没存原文件</span>"
    return "<br>".join(f"<a href='/ops/file?record={_e(note.record_id)}&amp;i={i}' target=_blank "
                       f"rel=noopener>{_e(att.name or '原文件')}</a>" for i, att in enumerate(note.files))


def _draft_button(note: pn.Note) -> str:
    """「AI 找节点和指标」：读这一行第一个原文件（POST /api/ops/draft `{record, i}`），草稿摆在这一小节的表下面。"""
    return (f"<button type=button class=sm data-ops-draft='{_e(note.record_id)}' data-i=0>"
            f"{_e(DRAFT_BUTTON)}</button>")


def _files(code: str, notes, today, *, desk_on: bool, ai_on: bool = False) -> str:
    rows = []
    found = sorted(pn.of(notes, code, ops.FILE_KINDS), key=lambda n: (n.day, n.row), reverse=True)
    for note in found:
        shown = "" if note.files and note.text == note.files[0].name else note.text
        edit = _edit(note, _day_input(note.day.isoformat())
                     + _text_input("text", shown, "一句话说明", ops.MAX_NOTE, required=note.kind == pn.DIRECTION))
        resend = (f"<button type=button class=sm data-ops-resend='{_e(note.record_id)}'>{_e(RESEND)}</button>"
                  if note.files else "")
        draft = _draft_button(note) if ai_on and note.files else ""
        rows.append(f"<tr><td>{_e(note.day.isoformat())}</td><td>{_e(note.kind)}</td><td>{_e(shown)}</td>"
                    f"<td>{_file_links(note)}</td><td>{edit}{draft}{resend}"
                    f"{_delete(note.record_id, DELETE_WARNING)}</td></tr>")
    parts = ["<div class=share><p class=addbox-t>方向和知识文件</p>"]
    if not desk_on:
        parts.append(_note(_e(DESK_OFF), icon="alert-circle"))
    parts.append(_table(("日期", "类别", "一句话说明", "文件", ""), rows) or _line("还没有传过文件。"))
    if rows:
        parts.append(_line(_e(DELETE_WARNING), "mn-line muted"))
    if ai_on:
        # AI 草稿摆在这里（页面脚本按 #opsDraftTpl 填）：离点的那一行近，草稿没存之前不进上面任何一张表。
        parts.append("<div data-draft-slot></div>")
    parts.append(
        f"<form data-ops=upload>{_hidden('code', code)}"
        "<p class=mn-line>上传一份：</p>"
        f"<label><input type=radio name=kind value='{pn.DIRECTION}' checked> 方向</label>"
        f"<label><input type=radio name=kind value='{pn.KNOWLEDGE}'> 知识</label>"
        f"<div class=row>{_day_input(today.isoformat())}"
        f"{_text_input('note', '', '一句话说明（方向必填，100 字以内）', ops.MAX_NOTE, required=False)}</div>"
        f"<div class=row><input type=file name=file accept='{','.join(ops.EXTENSIONS)}' aria-label=文件></div>"
        f"<textarea name=paste rows=4 maxlength={ops.MAX_PASTE_CHARS} "
        "placeholder='或者把文字直接粘贴在这里（和上面的文件二选一，存成 .md）' aria-label=粘贴的文字></textarea>"
        "<p class=mn-line>只收 .pdf .docx .md .txt，10 MB 以内。</p>"
        f"<p class=mn-line>{_submit('上传')}</p>{_out()}</form></div>")
    return "".join(parts)


def _card_state(card: "ops_desk.Card") -> str:
    text = STATE_TEXT.get(card.status, "还没有")
    if card.status == "ready":
        if card.version is not None:
            text += f" v{card.version}"
        if card.at:
            return f"{_e(text)} · {_at(card.at)}"
    return _e(text)


def _history(project: "ops_desk.DeskProject") -> str:
    if not project.history:
        return ""
    items = []
    for version, status, at in project.history:
        bits = [f"v{version}" if version is not None else "", STATE_TEXT.get(status, status)]
        text = " ".join(_e(b) for b in bits if b)
        items.append(text + (f" · {_at(at)}" if at else ""))
    return f"<p class='mn-line muted'>最近几版：{'；'.join(items)}</p>"


def _desk(code: str, status: Optional["ops_desk.DeskStatus"], *, linked: bool = True) -> str:
    parts = ["<div class=share><p class=addbox-t>AI 整理结果</p>"]
    if not linked:
        parts.append(_line(_e(NOT_LINKED_RESULT)))
        parts.append("</div>")
        return "".join(parts)
    if status is None or not status.ok:
        parts.append(_line(_e(DESK_UNREAD)))
        parts.append("</div>")
        return "".join(parts)
    parts.append(_line(_e(IN_BRIEF_ON if status.in_brief else IN_BRIEF_OFF)))
    if not status.projects:
        parts.append(_line(_e(NO_DESK_PROJECT)))
    items = []
    for project in status.projects:
        card = project.card
        show = ""
        if card.show:
            show = (f"<details><summary>{_e(CARD_TITLE)}</summary>"
                    f"<div class=out>{_e(card.show)}</div></details>")
        gaps = ""
        if card.gaps:                                   # 后台整理时说还缺的资料: 运营照着补(Codex 复审 12-11)
            gaps = f"<p class='mn-line'>{_e(CARD_GAPS)}{'；'.join(_e(g) for g in card.gaps)}</p>"
        items.append(f"<li><b>{_e(project.name or '（没有名字）')}</b> · {_card_state(card)}{show}{gaps}"
                     f"{_history(project)}</li>")
    if items:
        parts.append(f"<ul class=mn-list>{''.join(items)}</ul>")
    parts.append("</div>")
    return "".join(parts)


def _findings(code: str, notes, today) -> str:
    rows = []
    found = sorted(pn.of(notes, code, (pn.FINDING,)), key=lambda n: (n.day, n.row), reverse=True)
    for note in found:
        link = ""
        if note.link:
            href = milestones.safe_link(note.link)
            link = (f"<a href='{_e(href)}' target=_blank rel='noopener noreferrer'>{_e('链接')}</a>"
                    if href else _e(note.link))
        rows.append(f"<tr><td>{_e(note.day.isoformat())}</td><td>{_e(note.text)}</td><td>{link}</td>"
                    f"<td>{_delete(note.record_id)}</td></tr>")
    body = _table(("日期", "内容", "链接", ""), rows) or _line("还没有发现。")
    add = _add_form(code, pn.FINDING, today.isoformat(),
                    _text_input("text", "", "发现", ops.MAX_TEXT)
                    + _text_input("link", "", "链接（可不填）", ops.MAX_LINK, required=False))
    return ("<details class=fold><summary>"
            f"{_icon('pin')}<span class=fold-t>发现（策略的） · {len(rows)} 条</span>"
            "<span class=fold-hint><span class=fold-open>点开看</span><span class=fold-close>收起</span></span>"
            f"</summary>{body}{add}</details>")


def _project(code: str, labels: list, notes, today, desk_on: bool,
             status: Optional["ops_desk.DeskStatus"], link: Optional["ops.Link"] = None,
             desk_codes: Optional[list] = None, *, help_line: bool = False, ai_on: bool = False) -> str:
    names = "、".join(labels)
    link = link if link is not None else ops.link_of(code, {})
    top = _link_block(code, labels, link, desk_codes, help_line=help_line) if desk_on else ""
    return (f"<h2 id='p-{_e(code)}'>{_e(code)}</h2><p class=sub>{_e(names)}</p>"
            f"<div class=addbox data-code='{_e(code)}'>"
            f"<div class=out id='say-{_e(code)}' role=status aria-live=polite></div>{top}"
            f"{_nodes(code, notes, today)}{_metrics(code, notes, today)}"
            f"{_files(code, notes, today, desk_on=desk_on, ai_on=ai_on)}"
            f"{_desk(code, status, linked=bool(link.desk_code) or not desk_on)}"
            f"{_findings(code, notes, today)}</div>")


# ---------- AI 草稿的样子（页面脚本照着填）----------


def _draft_table(head: tuple) -> str:
    th = "".join(f"<th>{_e(h)}</th>" for h in head)
    return f"<div class=tablewrap><table class=dl><thead><tr>{th}</tr></thead><tbody></tbody></table></div>"


def _draft_cell(name: str, label: str, limit: int, *, quote: bool = False) -> str:
    extra = (f"<span class=muted data-quote></span><span class=ops-draft-err data-draft-err></span>"
             if quote else "")
    return (f"<td><input type=text name={name} maxlength={limit} aria-label='{_e(label)}'>{extra}</td>")


def _draft_day(label: str) -> str:
    return f"<td><input type=date name=day aria-label='{_e(label)}'></td>"


def _draft_pick() -> str:
    return f"<td><input type=checkbox checked aria-label='{_e(DRAFT_PICK)}'></td>"


def draft_templates() -> str:
    """AI 草稿那一块的样子（三个 `<template>`，整页一份；写死的字都在这里，AI 回的字由页面脚本用 value /
    textContent 填进去，不当 HTML）。一块里：上面一句（几个节点几个指标、怎么做）→ 「节点（AI 草拟）」「指标（AI 草拟）」
    两张小表（每行：勾选（默认勾上）+ 能改的格子 + 「文件原话：…」）→ 唯一的实心按钮「把勾上的存进表」、
    「不要了」、「重新读一遍」→ 存的结果那一句。"""
    block = (
        "<template id=opsDraftTpl><div class='share ops-draft'>"
        "<p class=mn-line data-draft-say></p>"
        f"<div data-draft-part=nodes><p class=mn-line><b>{_e(DRAFT_NODES)}</b></p>"
        f"{_draft_table(('存', '日期', '事项'))}</div>"
        f"<div data-draft-part=metrics><p class=mn-line><b>{_e(DRAFT_METRICS)}</b></p>"
        f"{_draft_table(('存', '内容', '目标', '截止日'))}</div>"
        f"<div class=row><button type=button class='sm primary' data-draft-save>{_e(DRAFT_SAVE)}</button>"
        f"<button type=button class=sm data-draft-close>{_e(DRAFT_DROP)}</button>"
        f"<button type=button class=link data-draft-again>{_e(DRAFT_AGAIN)}</button></div>"
        "<div class=out role=status aria-live=polite></div></div></template>")
    node = (f"<template id=opsDraftNode><tr data-kind='{pn.NODE}'>{_draft_pick()}{_draft_day('日期')}"
            f"{_draft_cell('text', '事项', ops.MAX_TEXT, quote=True)}</tr></template>")
    metric = (f"<template id=opsDraftMetric><tr data-kind='{pn.METRIC}'>{_draft_pick()}"
              f"{_draft_cell('text', '内容', ops.MAX_TEXT, quote=True)}"
              f"{_draft_cell('target', '目标', ops.MAX_TARGET)}{_draft_day('截止日')}</tr></template>")
    return block + node + metric


# ---------- 整页 ----------


def _create_button(mode: str = "", *, enabled: bool = True, label: str = TABLE_BUTTON) -> str:
    if not enabled:
        return f"<p class=mn-line><button type=button class=sm disabled>{_e(label)}</button></p>"
    attr = f"data-notes-create={_e(mode)}" if mode else "data-notes-create"
    return f"<p class=mn-line><button type=button class=sm {attr}>{_e(label)}</button></p>"


def _table_state(notes, manual) -> Optional[str]:
    """表不能用的时候整页只说这一句（加按钮）；能用回 None。"""
    if notes is None:
        return _empty(_e(NO_REGISTRY))
    state = notes.state
    if state == "missing":
        base = manual is not None and bool((manual.location or {}).get("app_token"))
        if base:
            return _empty(_e(NO_TABLE)) + _create_button()
        waiting = manual is None or manual.state in ("loading", "error", "broken")
        return _empty(_e(NOTES_WAIT_BASE if waiting else NOTES_NEED_BASE)) + _create_button(enabled=False)
    if state == "broken":
        return _note(_e(manual_numbers.NOTES_BROKEN), icon="alert-circle", cls="problem")
    if state == "deleted":
        return (_note(_e(NOTES_DELETED), icon="alert-circle", cls="problem")
                + _create_button("again", label=TABLE_AGAIN))
    if state == "loading":
        return _empty(_e(LOADING))
    if state == "error":
        return _note(_e(READ_ERROR_FIRST.format(name=notes.error or "?")))
    if notes.missing:
        return "".join(_note(_e(MISSING_COLUMN.format(column=c)), icon="alert-circle", cls="problem")
                       for c in notes.missing)
    return None


def page(*, notes: Optional["manual_numbers.NotesSnapshot"], manual: Optional["manual_numbers.Snapshot"],
         labels, closed=(), now_ms: int, desk: Optional[dict], csrf: str = "",
         offset_hours: float = 8.0, links: Optional[dict] = None, desk_codes: Optional[list] = None,
         ai_on: bool = False) -> str:
    """/ops 整页。`notes` 是 Feed.notes_view()（None = 没接登记表），`manual` 是 Feed.view()（看搜索指数那个 base
    有没有，没有就不能建表）；`labels` / `closed` 是面板上的项目名和停用了的表名；`desk` 是 {面板代号: DeskStatus}
    （只有对上了写作台代号的），None = 写作台没接上。`links` 是 {面板代号: ops.Link}（不给 = 只认面板代号本身就是
    写作台那种代号的），`desk_codes` 是写作台的代号表（[DeskCode, …]，None = 这次没读到）；这两样都在
    ops.Ops.desk_view 里一起拿。`ai_on` = 配了 DEEPSEEK_API_KEY（每个方向 / 知识文件那一行多一个「AI 找节点和指标」）。"""
    top = _bd_top("/ops", WHEN, TOP_LINKS)
    header = (f"<header class=ph><p class=eb>内部，勿外发</p><h1>{_e(TITLE)}</h1>"
              f"<p class=lede>{_e(LEDE)}</p></header>"
              "<div class=out id=opsSay role=status aria-live=polite></div>")
    blocked = _table_state(notes, manual)
    if blocked is not None:
        body = blocked
    else:
        body = _ready(notes, labels, closed, now_ms, desk, offset_hours, links, desk_codes, ai_on=ai_on)
    inner = f"<div class='main bd-page'>{top}<div class=content>{header}{body}</div></div>"
    return _shell(TITLE, inner, csrf=csrf, theme_in_body=False, script=_BOARD_SCRIPT + _OPS_SCRIPT)


def _ready(notes, labels, closed, now_ms: int, desk: Optional[dict], offset_hours: float,
           links: Optional[dict] = None, desk_codes: Optional[list] = None, *, ai_on: bool = False) -> str:
    parts = []
    today = period_check.beijing_today(now_ms)
    if notes.error:
        read_ms = int(notes.read_at * 1000) if notes.read_at else None
        at = _clock(read_ms, now_ms, offset_hours) if read_ms else "?"
        parts.append(_note(_e(READ_ERROR.format(name=notes.error, at=at))))
    if notes.files_missing:
        parts.append(_note(_e(NO_FILES_COLUMN), icon="alert-circle")
                     + "<p class=mn-line><button type=button class=sm data-ops-files-column>"
                     f"{_e(FILES_BUTTON)}</button></p>")
    found = pn.sheet(notes.rows, labels, today, closed=closed)
    if found.problems:
        parts.append(_note(_e(PROBLEM_ROWS.format(n=len(found.problems)))))
    codes = period_check.codes_of(labels)
    if not codes:
        parts.append(_empty(_e(NO_CODES)))
        return "".join(parts)
    desk_on = desk is not None
    explained = False                       # 「代号是写作台那边的项目代号…」整页只说一次（第一个要选的项目下面）
    for code, names in codes.items():
        link = (links or {}).get(code) or ops.link_of(code, {})
        explain = desk_on and not explained and not link.desk_code and desk_codes is not None
        explained = explained or explain
        parts.append(_project(code, names, found.notes, today, desk_on, (desk or {}).get(code), link,
                              desk_codes, help_line=explain, ai_on=ai_on))
    if ai_on:
        parts.append(draft_templates())
    return "".join(parts)


def file_error_page() -> str:
    """`/ops/file` 拿不到临时下载地址时的那一页：一句话 + 回运营面板。"""
    inner = (f"<div class='main bd-page'>{_bd_top('/ops', WHEN, TOP_LINKS)}<div class=content>"
             f"{_empty(_e('原文件暂时打不开，去飞书表里看。'))}"
             "<p class=mn-line><a href='/ops'>回运营面板</a></p></div></div>")
    return _shell(TITLE, inner, theme_in_body=False, script=_BOARD_SCRIPT)


# 运营面板的脚本（接在 _BOARD_SCRIPT 后面：主题开关那一段共用）。所有写都是 POST /api/ops/<动作>，带 CSRF 头；
# 成功就把回包那句话记进 sessionStorage、整页刷新，刷新出来顶上用 textContent 显示（不当 HTML）。
# 上传：浏览器用 FileReader 把文件读成 base64 和别的字段一起 JSON 发过去（服务端不用解析 multipart）。
# AI 找节点和指标（12-11 晚加）：POST /api/ops/draft 拿草稿，照 draft_templates() 那三个 <template> 摆在这个项目
# 「方向和知识文件」那一小节下面；AI 回的字只用 value / textContent 填。人点「把勾上的存进表」才 POST /api/ops/add_many，
# 全存上了整页刷新；没全存上的留在原处、每一条后面写为什么。页面上的几句话从下面 _DRAFT_TEXT 来（一处写）。
_DRAFT_TEXT = json.dumps({
    "button": DRAFT_BUTTON, "wait": DRAFT_WAIT, "slow": DRAFT_SLOW, "retry": DRAFT_RETRY, "drop": DRAFT_DROP,
    "quote": DRAFT_QUOTE, "unpicked": DRAFT_UNPICKED, "missing": DRAFT_MISSING, "saving": DRAFT_SAVING,
    "net": DRAFT_NET,
}, ensure_ascii=False).replace("<", "\\u003c")
_OPS_SCRIPT = r"""
(function(){
  var token = document.body.dataset.csrf || "";
  var KEY = "linkcheck.ops.say";
  var MAX = 10 * 1024 * 1024;
  var DRAFT = __DRAFT_TEXT__;
  var top = document.getElementById("opsSay");
  // 刷新前记下的那句话：摆回写的那个项目那一块的顶上（浏览器刷新后停在原处，看得见），找不到就摆页面顶上。
  // 传完文件那句话后面带「AI 找节点和指标」（服务端回了 draft、这一页有 AI 才带），点一下读刚传的那一份。
  try {
    var said = JSON.parse(sessionStorage.getItem(KEY) || "null");
    sessionStorage.removeItem(KEY);
    if (said && said.text) {
      var where = (said.code && document.getElementById("say-" + said.code)) || top;
      if (where) where.textContent = said.text;
      if (where && where !== top && said.draft && document.getElementById("opsDraftTpl")) {
        var offer = document.createElement("button");
        offer.type = "button"; offer.className = "sm"; offer.textContent = DRAFT.button;
        offer.setAttribute("data-ops-draft", String(said.draft.record || ""));
        offer.setAttribute("data-i", String(said.draft.i || 0));
        where.appendChild(document.createTextNode(" "));
        where.appendChild(offer);
      }
    }
  } catch (e) {}
  function codeOf(el){
    var box = el && el.closest ? el.closest("[data-code]") : null;
    return box ? box.getAttribute("data-code") : "";
  }
  // out 为空（行上的按钮）：没成就弹一句，免得写在看不见的地方。
  function post(url, body, out, btn){
    function tell(text){ if (out) out.textContent = text; else alert(text); }
    if (btn) btn.disabled = true;
    if (out) out.textContent = "正在提交…";
    return fetch(url, {method: "POST", credentials: "same-origin",
      headers: {"X-Panel-Token": token, "Content-Type": "application/json"}, body: JSON.stringify(body)})
    .then(function(r){
      return r.json().catch(function(){ return {}; }).then(function(j){ return {ok: r.ok, j: j}; });
    }).then(function(res){
      if (res.ok) {
        var text = (res.j && res.j.message) || "好了";
        var keep = {code: codeOf(btn), text: text};
        if (res.j && res.j.draft) keep.draft = res.j.draft;
        try { sessionStorage.setItem(KEY, JSON.stringify(keep)); } catch (e) {}
        location.reload();
        return;
      }
      if (btn) btn.disabled = false;
      tell((res.j && res.j.error) || "没成，稍后再试。");
    }).catch(function(){
      if (btn) btn.disabled = false;
      tell("网络断了，没成，稍后再试。");
    });
  }
  function fields(form){
    var o = {};
    Array.prototype.forEach.call(form.elements, function(el){
      if (!el.name || el.type === "file" || el.type === "submit") return;
      if ((el.type === "radio" || el.type === "checkbox") && !el.checked) return;
      o[el.name] = el.value;
    });
    return o;
  }
  Array.prototype.forEach.call(document.querySelectorAll("form[data-ops]"), function(form){
    form.addEventListener("submit", function(ev){
      ev.preventDefault();
      var out = form.querySelector(".out"), btn = form.querySelector("button[type=submit]");
      var action = form.getAttribute("data-ops"), body = fields(form);
      var url = "/api/ops/" + action;
      var input = form.querySelector("input[type=file]");
      var file = input && input.files && input.files[0];
      if (action !== "upload" || !file) { post(url, body, out, btn); return; }
      if (body.paste && body.paste.trim()) { if (out) out.textContent = "文件和粘贴的文字只能二选一"; return; }
      if (file.size > MAX) { if (out) out.textContent = "文件超过 10 MB"; return; }
      var reader = new FileReader();
      reader.onload = function(){
        var s = String(reader.result || "");
        body.filename = file.name;
        body.content_b64 = s.slice(s.indexOf(",") + 1);
        post(url, body, out, btn);
      };
      reader.onerror = function(){ if (out) out.textContent = "文件没读出来：重新选一次"; };
      if (out) out.textContent = "正在读文件…";
      reader.readAsDataURL(file);
    });
  });
  Array.prototype.forEach.call(document.querySelectorAll("button[data-ops-delete]"), function(b){
    b.addEventListener("click", function(){
      if (!confirm(b.getAttribute("data-confirm") || "删掉这一行？")) return;
      post("/api/ops/delete", {record_id: b.getAttribute("data-ops-delete")}, null, b);
    });
  });
  Array.prototype.forEach.call(document.querySelectorAll("button[data-ops-resend]"), function(b){
    b.addEventListener("click", function(){
      post("/api/ops/resend", {record_id: b.getAttribute("data-ops-resend")}, null, b);
    });
  });
  Array.prototype.forEach.call(document.querySelectorAll("button[data-ops-files-column]"), function(b){
    b.addEventListener("click", function(){ post("/api/ops/files_column", {}, null, b); });
  });
  Array.prototype.forEach.call(document.querySelectorAll("button[data-notes-create]"), function(b){
    b.addEventListener("click", function(){
      if (!confirm("建「项目要事」表？\n\n建在搜索指数表那个 base 里，权限跟着那个 base，不另开、群里不会收到通知。")) return;
      post("/api/projects/notes_table", {}, null, b);
    });
  });

  // —— AI 找节点和指标 ——
  function make(tag, cls, text){
    var el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text) el.textContent = text;
    return el;
  }
  function button(cls, text, onClick){
    var b = make("button", cls, text);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }
  function slotOf(el){
    var box = el && el.closest ? el.closest("[data-code]") : null;
    return box ? box.querySelector("[data-draft-slot]") : null;
  }
  function call(url, body){
    return fetch(url, {method: "POST", credentials: "same-origin",
      headers: {"X-Panel-Token": token, "Content-Type": "application/json"}, body: JSON.stringify(body)})
    .then(function(r){
      return r.json().catch(function(){ return {}; }).then(function(j){ return {ok: r.ok, j: j || {}}; });
    });
  }
  // 读：这一块先说正在读（15 秒还没回就说比平时久），回来了摆草稿或那一句话；读的时候同一块不再发第二个。
  function draftAsk(slot, record, i, force){
    if (!slot || slot.getAttribute("aria-busy") === "true") return;
    slot.textContent = "";
    var box = make("div", "share ops-draft"), wait = make("p", "mn-line", DRAFT.wait);
    box.appendChild(wait);
    slot.appendChild(box);
    slot.setAttribute("aria-busy", "true");
    var slow = setTimeout(function(){ wait.textContent = DRAFT.slow; }, 15000);
    if (slot.scrollIntoView) slot.scrollIntoView({block: "nearest"});
    call("/api/ops/draft", {record: record, i: i, force: !!force})
    .catch(function(){ return {ok: false, j: {status: "error", message: DRAFT.net}}; })
    .then(function(res){
      clearTimeout(slow);
      slot.removeAttribute("aria-busy");
      var j = res.j;
      if (res.ok && j.status === "ok") draftShow(slot, j, record, i);
      else draftFail(slot, j.message || j.error || DRAFT.net, record, i, j.status);
    });
  }
  // 没读成：那一句留在原处；AI 那边的毛病、网络断了给「再试一次」，读不出字、没接上、次数用完不给。
  function draftFail(slot, text, record, i, status){
    slot.textContent = "";
    var box = make("div", "share ops-draft"), row = make("div", "row");
    box.appendChild(make("p", "mn-line", text));
    if (status !== "unavailable" && status !== "no_text" && status !== "throttled") {
      row.appendChild(button("sm", DRAFT.retry, function(){ draftAsk(slot, record, i, false); }));
    }
    row.appendChild(button("sm", DRAFT.drop, function(){ slot.textContent = ""; }));
    box.appendChild(row);
    slot.appendChild(box);
  }
  function setValue(tr, name, value){
    var el = tr.querySelector("[name=" + name + "]");
    if (!el) return;
    el.value = value || "";
    if (!el.value) el.setAttribute("aria-invalid", "true");     // 文件里没写截止日的指标：一摆出来就标红
    el.addEventListener("input", function(){ if (el.value.trim()) el.removeAttribute("aria-invalid"); });
  }
  function fill(box, part, items, tplId, put){
    var holder = box.querySelector("[data-draft-part=" + part + "]");
    if (!items.length) { holder.parentNode.removeChild(holder); return; }
    var body = holder.querySelector("tbody"), tpl = document.getElementById(tplId);
    items.forEach(function(item){
      var tr = tpl.content.firstElementChild.cloneNode(true);
      put(tr, item);
      var quote = tr.querySelector("[data-quote]");
      if (quote && item.quote) quote.textContent = DRAFT.quote + item.quote;
      body.appendChild(tr);
    });
  }
  function draftShow(slot, j, record, i){
    slot.textContent = "";
    var tpl = document.getElementById("opsDraftTpl");
    var box = tpl.content.firstElementChild.cloneNode(true);
    var nodes = j.nodes || [], metrics = j.metrics || [];
    box.querySelector("[data-draft-say]").textContent = j.message || "";
    fill(box, "nodes", nodes, "opsDraftNode", function(tr, item){
      setValue(tr, "day", item.day);
      setValue(tr, "text", item.text);
    });
    fill(box, "metrics", metrics, "opsDraftMetric", function(tr, item){
      setValue(tr, "text", item.text);
      setValue(tr, "target", item.target);
      setValue(tr, "day", item.day);
    });
    var save = box.querySelector("[data-draft-save]");
    if (!nodes.length && !metrics.length) save.hidden = true;
    else save.addEventListener("click", function(){ draftSave(box, save); });
    box.querySelector("[data-draft-close]").addEventListener("click", function(){
      if (slot.getAttribute("aria-busy") === "true") return;                // 正在存：不让拿掉
      slot.textContent = "";
    });
    box.querySelector("[data-draft-again]").addEventListener("click", function(){ draftAsk(slot, record, i, true); });
    slot.appendChild(box);
  }
  // 存：只交勾上的；要填的格子（指标的截止日、目标，事项、内容）空着就标红、不发。全存上了整页刷新；
  // 没全存上的：存上了的那几行拿掉，没存上的留着、后面写为什么。存的时候这一块锁住（aria-busy）：「重新读一遍」、
  // 文件那一行的按钮、「不要了」都不能把草稿换掉，免得同几行又交一次、存成两份（codex review on lc#161）。
  function draftSave(box, save){
    var out = box.querySelector(".out"), picked = [], items = [], missing = 0;
    Array.prototype.forEach.call(box.querySelectorAll("tr[data-kind]"), function(tr){
      var tick = tr.querySelector("input[type=checkbox]");
      if (!tick || !tick.checked) return;
      var item = {kind: tr.getAttribute("data-kind")};
      ["day", "text", "target"].forEach(function(name){
        var el = tr.querySelector("[name=" + name + "]");
        if (!el) return;
        item[name] = String(el.value || "").trim();
        if (item[name]) el.removeAttribute("aria-invalid");
        else { el.setAttribute("aria-invalid", "true"); missing += 1; }
      });
      picked.push(tr);
      items.push(item);
    });
    if (!items.length) { out.textContent = DRAFT.unpicked; return; }
    if (missing) { out.textContent = DRAFT.missing; return; }
    var code = codeOf(box), slot = box.parentNode;
    var others = [box.querySelector("[data-draft-again]"), box.querySelector("[data-draft-close]")];
    function lock(on){
      save.disabled = on;
      others.forEach(function(b){ if (b) b.disabled = on; });
      if (!slot) return;
      if (on) slot.setAttribute("aria-busy", "true"); else slot.removeAttribute("aria-busy");
    }
    lock(true);
    out.textContent = DRAFT.saving;
    call("/api/ops/add_many", {code: code, items: items})
    .then(function(res){
      var j = res.j;
      if (res.ok && j.ok) {
        try { sessionStorage.setItem(KEY, JSON.stringify({code: code, text: j.message || "好了"})); } catch (e) {}
        location.reload();
        return;
      }
      lock(false);
      var results = j.results || [];
      picked.forEach(function(tr, k){
        var r = results[k] || {}, err = tr.querySelector("[data-draft-err]");
        if (r.saved && tr.parentNode) { tr.parentNode.removeChild(tr); return; }
        if (err) err.textContent = r.error || "";
      });
      out.textContent = j.message || j.error || DRAFT.net;
    }).catch(function(){
      lock(false);
      out.textContent = DRAFT.net;
    });
  }
  Array.prototype.forEach.call(document.querySelectorAll("button[data-ops-draft]"), function(b){
    b.addEventListener("click", function(){
      draftAsk(slotOf(b), b.getAttribute("data-ops-draft"), parseInt(b.getAttribute("data-i") || "0", 10) || 0, false);
    });
  });
})();
""".replace("__DRAFT_TEXT__", _DRAFT_TEXT)
