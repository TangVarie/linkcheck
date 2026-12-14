"""运营面板（/ops，2026-12-11 加）的 HTML：一页，按项目一块一块往下排。写操作在 ops.py，路由在 panel.py。

页头下面：有项目还没对上写作台代号时一张浅青提示卡「N 个项目还没对上写作台代号…」（项目名点了跳到那一块，`unlinked`；
写作台没接上、这次没读到代号表时不出）。
每个项目一块（面板上的项目顺序，`period_check.codes_of`；结案的表只属于它们的代号不列）：
最上面一行写作台代号（对上了哪个 / 还没对上、建议、「对上」「换」「解除」，写作台没接上就没有这一行，见 ops.py
「写作台代号」），紧跟着背景卡一句话（整理好了没有、写作台说还缺什么 +「传文件」，从写作台读的，ops_desk）、
① 节点 ② 指标 ③ 方向和知识文件 ④ 发现（折起来）。
表还没建 → 只有一张浅青提示卡（三句话）和「建「项目要事」表」按钮（走 POST /api/projects/notes_table）：
搜索指数表还没有时按钮灰着、旁边写为什么；能建时按钮填色（这一屏唯一的填色按钮）、旁边写建了会怎样。

样式尽量借现成的（样式表几个页面共用，加一条别的页面的字节就变了）：借流量看板那几页的版式（`.bd-page`、顶栏；
顶栏只有「工作台」一个链接，`TOP_LINKS`）、
「加表」框（`.addbox`、`.row`）、发丝线小节（`.share`）、明细表（`.dl`）、折叠（`.fold`）、`.out`（保留换行）。
为「AI 找节点和指标」的草稿加了四条（`.ops-draft`、`.ops-draft-err`：格子下面的原话、没存上的原因、要填的格子标红）；
12-12 界面小改又加了几条（`.tip` 浅青提示卡、`.why` 按钮旁一句、`button.danger-ink` 红字的「删」、
`.out[data-state]` 成功的几秒后淡出 / 没成的红字留着）。
一屏只留一个填色按钮：每个项目块里是「上传」；别的（加节点、加指标、存、对上、删……）都是浅灰或红字。
操作的结果写在刚点的按钮 / 那一行下面（每个结果位置有自己的 id，刷新以后脚本照 id 摆回去、滚到眼前），
页面顶上（顶栏下）同时一条；成功的几秒后淡出，没成的一直留着，直到下一次操作；传文件、重新交只成了一半的
（服务端回 `stay`）也留着。
表里来的字、写作台来的字（项目名、卡的全文、一句话说明、文件名）一律过 `_e`；浏览器那头显示回包也只用 textContent。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from . import manual_numbers, milestones, ops, ops_desk, period_check, project_notes as pn
from .milestones_view import _when
from .panel_view import _BOARD_SCRIPT, _bd_top, _clock, _e, _icon, _shell
from .period_view import (LOADING, MISSING_COLUMN, NO_REGISTRY, NOTES_DELETED, NOTES_WHY_AGAIN, READ_ERROR,
                          READ_ERROR_FIRST, _empty, _line, _note)

TITLE = "运营面板"
WHEN = "运营面板 · 写进「项目要事」表"
# 顶栏只有「工作台」（回 /）：三个面板不互相跳，统一从工作台进（owner 12-08 / 12-11），不链监控面板、策略面板。
TOP_LINKS = (("/", "工作台"),)
LEDE = ("运营在这一页上记节点、指标，上传方向、知识文件，不用打开飞书表。"
        "写进去的就是策略页读的那一份。")
# 表没建那一屏（12-12 界面小改，排期第 5 行）：一张浅青提示卡，按钮在卡里，按钮旁一句为什么点不了 / 点了会怎样。
NO_TABLE_WHAT = "这一页要先有一张「项目要事」表，节点、指标、文件都记在里面。"
NO_TABLE_NEED = ("它要和「搜索指数」表放在一起，而那张表还没建。"
                 "请监控投流在监控面板「搜索指数」那一节建好，建好以后回到这里点下面的按钮。")
NO_TABLE_NEED_WHY = "「搜索指数」表建好以后才能点。"
NO_TABLE_WAIT = "它要和「搜索指数」表放在一起，面板这次还没读到那张表，读到才知道能不能建。过 1 分钟刷新这一页再看。"
NO_TABLE_WAIT_WHY = "读到「搜索指数」表以后才能点。"
NO_TABLE_BROKEN = "它要和「搜索指数」表放在一起，可面板记的那张表的位置读不懂（可能被人手改过），这一页先建不了：找技术看一下。"
NO_TABLE_BROKEN_WHY = "技术修好以后才能点。"
NO_TABLE_READY = "「搜索指数」表已经有了，这张就建在它旁边。"
NO_TABLE_READY_WHY = ("点了就建，建好以后这一页就能记节点、指标、传文件。"
                      "能看「搜索指数」表的人就能看这张，不另开权限，群里不会收到通知。")
NOTES_BROKEN = "面板记的「项目要事」表的位置读不懂（可能被人手改过），这一页先用不了：找技术看一下。"
TABLE_BUTTON = "建「项目要事」表"
TABLE_AGAIN = "重新建一张"
NO_FILES_COLUMN = "表里缺「附件」列：上传的原文件没地方放。点下面的按钮补上（只加这一列，别的列不动）。"
FILES_BUTTON = "补上「附件」列"
PROBLEM_ROWS = "表里有 {n} 行读不懂，这一页不显示：去监控面板「项目要事」那一小块看是哪几行。"
NO_CODES = "面板上还没有项目。"
# 页头下面那张提示卡（排期第 6 行）：{n} 个、{names} 是转义好的项目名链接（点了跳到那一块）。
UNLINKED = ("{n} 个项目还没对上写作台代号（{names}）：传上去的文件先存着，写作台不整理。"
            "在每个项目顶上那一行选好代号。")
DELETE_WARNING = "删了这一行，写手那边已经整理好的背景卡不会跟着退，要退找 owner。"
DESK_OFF = "写作台还没接上：文件照样存进表里，但不会整理成背景卡；接上以后要把文件再传一次。"
# 背景卡（12-12 界面小改，排期第 10 行：原来叫「AI 整理结果」、在块最底下，现在一句话、在代号那一行下面）。
CARD = "背景卡"
DESK_UNREAD = "背景卡：这次没读到写作台，暂时看不到（传文件不受影响），过 1 分钟刷新再看。"
# 写作台回 401 / 404（12-13 加）：不是过一会儿就好的那种。页头一句 + 每个项目的卡那里一句。
DESK_DENIED = ("写作台不认运营面板的钥匙（或者还没开这个接口）：交文件、看背景卡、选代号现在都用不了，"
               "文件照样存进表里。重交没用，找技术核对两边的设置。")
CARD_DENIED = "背景卡：写作台不认运营面板的钥匙（或者还没开这个接口），看不到：找技术核对两边的设置。"
CARD_STALE_BLOCKED = "背景卡：刚提交了新资料，写作台还在同步最新状态（已拦下旧版结果），过一会儿刷新再看。"
CARD_UNCORRELATED = "本次上传未返回对应版本号，上面展示的是项目当前最新状态，暂不能确认本文件已整理完成。"
IN_BRIEF_ON = "写手写稿时已经能看到这张卡。"
IN_BRIEF_OFF = "写手写稿时还看不到这张卡：owner 看过第一批以后再打开。"
NO_DESK_PROJECT = "背景卡：写作台上这个代号还没有在写的项目，所以还没有卡。"
CARD_FULL = "看全文"
CARD_GAPS = "写作台说还缺："
CARD_UPLOAD = "去传文件"
CARD_READY = "整理好了"
CARD_BUILDING = "正在整理，一般几分钟，过一会儿刷新再看"
CARD_FAILED = "没整理成"
CARD_FAILED_WHY = "写作台没说原因，在下面文件那一行点「重新交给写作台」再试一次"
CARD_NONE = "还没有：传一份方向或知识文件，写作台几分钟后整理出来"
# 以下几句 12-13 加（owner：0 信息的情况也要能处理）：卡上说清为什么没整理成、等太久了怎么办。
CARD_NONE_FILES = ("还没有：下面传过的文件没交到写作台（可能是对上代号以前传的），"
                   "在文件那一行点「重新交给写作台」")
CARD_UNAVAILABLE = "这次没读到这张卡，过 1 分钟刷新再看"
CARD_INVALID = "整理出来的卡没过检查，在下面文件那一行点「重新交给写作台」再试一次；连着两次都这样就找技术"
# 攒着 / 整理中超过这么久就说「比平时久」：平常几分钟就整理完。
SLOW_MINUTES = 30
CARD_SLOW = "从 {at} 起还在整理，比平时久：可能这个月的整理额度用完了，或者整理那边停了。找技术，别重传"
CARD_OPEN = "新传的一版在整理"
CARD_OPEN_SLOW = "新传的一版从 {at} 起还在整理，比平时久：可能这个月的整理额度用完了，或者整理那边停了，找技术"
CARD_NEWER_FAILED = "最新传的第 {n} 版没整理成：{why}。写手现在用的还是第 {m} 版。"
_FAIL_RETRY = ("整理用的模型这次没调通（超时或出错），过一会儿在下面文件那一行点「重新交给写作台」；"
               "连着两次都这样就找技术")
_FAIL_ACCOUNT = "整理用的模型账户出了问题（余额、钥匙或没配好）：找技术，别重传；修好以后在下面文件那一行点「重新交给写作台」"
# 写作台回的失败类别（三省六部那边写进 project_context.error_class）→ 一句人话；不在这里的用 CARD_FAILED_WHY。
FAIL_WHY = {
    "budget": "资料太长：新传的会连着之前传的一起整理，合起来超过了一版的用量上限。找技术（调上限），或者把文件删短再传",
    "balance": _FAIL_ACCOUNT, "auth": _FAIL_ACCOUNT, "not_configured": _FAIL_ACCOUNT,
    "timeout": _FAIL_RETRY, "vendor_error": _FAIL_RETRY, "stale": _FAIL_RETRY, "attempts": _FAIL_RETRY,
    "lost_claim": _FAIL_RETRY, "stopping": _FAIL_RETRY,
    "content_filter": "资料里有模型不肯处理的说法（两家都拒了）：看看文件里有没有敏感内容，删改以后再传",
    "invalid_json": CARD_INVALID, "invalid_card": CARD_INVALID, "bad_request": CARD_INVALID,
    # 12-13 加：整理时模型写到输出上限、卡写了一半被截断（三省六部那边不再白调第二次）。重传还是一样。
    "truncated": "整理时模型写到一半被截断了，是系统这边的问题，不是文件的问题：找技术，别重传",
    "superseded": "后面又传了一版，这一版不整理了",
}
CARD_VERSION = "第 {n} 版"
RESEND = "重新交给写作台"
UPLOAD = "上传"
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
LINKED_UNLISTED = "写作台的代号表里现在没有「{code}」，传上去不会整理：点「换」选一个"
NOT_LINKED = "还没对上写作台代号：传的文件先存着，不交给写作台；对上以后在文件那一行点「重新交给写作台」。"
NOT_LINKED_UNREAD = "还没对上写作台代号；这次没读到写作台的代号表，过一会儿刷新"
SUGGEST = "建议：{code}（写作台里叫 {names}）"
SUGGEST_IDLE = "建议：{code}（近 30 天没写稿）"
USE_IT = "用这个"
LINK_IT = "对上"
CHANGE = "换"
UNLINK = "解除"
PICK = "选写作台代号"
IDLE = "近 30 天没写稿"
LINK_HELP = "代号是写作台那边的项目代号；对上一次就记住，以后传文件、看背景卡都按它。"
NOT_LINKED_RESULT = "背景卡：对上写作台代号以后才有。"
NAMES_SHOWN = 3

STATE_TEXT = {"pending": "整理中", "building": "整理中", "ready": "整理好了", "failed": "没整理成",
              "invalid": "没整理成", "retired": "换下了"}
# 每个结果位置的 id 用的英文名（中文类别也能当 id，换成英文好认）。
_KIND_ID = {pn.NODE: "node", pn.METRIC: "metric", pn.FINDING: "finding"}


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


def _out(out_id: str = "") -> str:
    """操作结果写的地方（`role=status`）。有 id 的：刷新以后脚本照 id 把那句话摆回这里（`_OPS_SCRIPT`）。"""
    attr = f" id='{_e(out_id)}'" if out_id else ""
    return f"<div class=out{attr} role=status aria-live=polite></div>"


def _row_out(rid: str) -> str:
    """一行的结果位置 id：这一行的「删」「重新交给写作台」「改」没成写在这里，成功了刷新回来也写在这里。"""
    return f"out-r-{rid}"


def _hidden(name: str, value: str) -> str:
    return f"<input type=hidden name={name} value='{_e(value)}'>"


def _submit(label: str, *, primary: bool = False) -> str:
    """表单的提交按钮。一屏只留一个填色的（每个项目块里是「上传」），别的都是浅灰。"""
    cls = "'sm primary'" if primary else "sm"
    return f"<button type=submit class={cls}>{_e(label)}</button>"


def _delete(rid: str, warn: str = "", *, done: str = "") -> str:
    """行上的「删」：红字、不填色（悬停才有浅红底），点了先确认。没成写在这一行（`data-out`）；删掉了这一行就没了，
    刷新回来那句话写在这一小节的结果位置（`data-done`）。"""
    ask = "删掉这一行？" + (f"\n\n{warn}" if warn else "")
    done_attr = f" data-done='{_e(done)}'" if done else ""
    return (f"<button type=button class='sm danger-ink' data-ops-delete='{_e(rid)}' "
            f"data-confirm='{_e(ask)}' data-out='{_e(_row_out(rid))}'{done_attr}>删</button>")


def _edit(note: pn.Note, inner: str) -> str:
    """「改」：点开是一张小表单；存好了刷新回来，那句话写在这一行的结果位置（折叠会收起，写在外面看得见）。"""
    return (f"<details><summary>改</summary><form class=row data-ops=edit data-done='{_e(_row_out(note.record_id))}'>"
            f"{_hidden('record_id', note.record_id)}{inner}{_submit('存')}{_out()}</form></details>")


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


def _add_id(code: str, kind: str) -> str:
    return f"out-{code}-{_KIND_ID.get(kind, 'x')}"


def _add_form(code: str, kind: str, today: str, fields: str, label: str) -> str:
    return (f"<form class=row data-ops=add>{_hidden('code', code)}{_hidden('kind', kind)}"
            f"{_day_input(today)}{fields}{_submit(label)}{_out(_add_id(code, kind))}</form>")


# ---------- 一个项目的几小节 ----------


def _nodes_rows(code: str, notes, today) -> str:
    rows = []
    for note in sorted(pn.of(notes, code, (pn.NODE,)), key=lambda n: (n.day, n.row)):
        days = (note.day - today).days
        edit = _edit(note, _day_input(note.day.isoformat())
                     + _text_input("text", note.text, "事项", ops.MAX_TEXT))
        rows.append(f"<tr><td>{_e(note.day.isoformat())}</td><td>{_e(note.text)}</td>"
                    f"<td>{_when_chip(days)}</td><td>{edit}{_delete(note.record_id, done=_add_id(code, pn.NODE))}"
                    f"{_out(_row_out(note.record_id))}</td></tr>")
    return _table(("日期", "事项", "还剩几天", ""), rows) or _line("还没有节点。")


def _nodes(code: str, notes, today) -> str:
    body = f"<div data-ops-rows=node>{_nodes_rows(code, notes, today)}</div>"
    add = _add_form(code, pn.NODE, today.isoformat(), _text_input("text", "", "事项", ops.MAX_TEXT), "加节点")
    return f"<div class=share><p class=addbox-t>节点</p>{body}{add}</div>"


def _counted(note: pn.Note) -> str:
    """名字后面那一句：系统自己数哪一种，还是自己核。目标读不出数（「进入搜索前三」）的没有线，名字认得也是自己核
    （和策略页 milestones 一样）。"""
    kind = pn.auto_metric(note.text) if note.target is not None else ""
    return SYSTEM_COUNTS.format(kind=kind) if kind else SELF_CHECK


def _metrics_rows(code: str, notes, today) -> str:
    rows = []
    for note in sorted(pn.of(notes, code, (pn.METRIC,)), key=lambda n: (n.day, n.row)):
        target = note.target_text or _target(note.target)
        edit = _edit(note, _day_input(note.day.isoformat())
                     + _text_input("text", note.text, "指标名称", ops.MAX_TEXT)
                     + _text_input("target", target, TARGET_PLACEHOLDER, ops.MAX_TARGET))
        rows.append(f"<tr><td>{_e(note.text)} <span class=muted>· {_e(_counted(note))}</span></td>"
                    f"<td>{_e(target)}</td><td>{_e(note.day.isoformat())}</td>"
                    f"<td>{edit}{_delete(note.record_id, done=_add_id(code, pn.METRIC))}"
                    f"{_out(_row_out(note.record_id))}</td></tr>")
    return _table(("名称", "目标", "截止日", ""), rows) or _line("还没有指标。")


def _metrics(code: str, notes, today) -> str:
    body = f"<div data-ops-rows=metric>{_metrics_rows(code, notes, today)}</div>"
    add = _add_form(code, pn.METRIC, today.isoformat(),
                    _text_input("text", "", "指标名称", ops.MAX_TEXT)
                    + _text_input("target", "", TARGET_PLACEHOLDER, ops.MAX_TARGET), "加指标")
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


def _say_id(code: str) -> str:
    """项目块顶上（代号那一行上面）的结果位置：对上 / 换 / 解除以后那一行整个换了样子，回来的话写在这里。"""
    return f"say-{code}"


def _picker(code: str, desk_codes: list, selected: str = "") -> str:
    """下拉选写作台代号 +「对上」（POST /api/ops/desk_code）。没选不让交（required，第一项是空的）。"""
    options = "".join(_option(entry, selected) for entry in desk_codes)
    return (f"<form class=row data-ops=desk_code data-done='{_e(_say_id(code))}'>{_hidden('code', code)}"
            f"<select name=desk_code required aria-label='{_e(PICK)}'><option value=''>{_e(PICK)}</option>"
            f"{options}</select>{_submit(LINK_IT)}{_out()}</form>")


def _set_form(code: str, desk_code: str, label: str) -> str:
    """一个按钮直接把这个面板代号对上 `desk_code`（「用这个」）或解除（`desk_code` 空，「解除」）。浅灰按钮。"""
    return (f"<form class=row data-ops=desk_code data-done='{_e(_say_id(code))}'>{_hidden('code', code)}"
            f"{_hidden('desk_code', desk_code)}{_submit(label)}{_out()}</form>")


def _linked_line(link: "ops.Link", listed: Optional[dict]) -> str:
    text = _e(LINKED.format(code=link.desk_code))
    if listed is None:
        return text
    entry = listed.get(link.desk_code)
    if entry is None:
        return f"{text} · {_e(LINKED_UNLISTED.format(code=link.desk_code))}"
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
        unlink = _set_form(code, "", UNLINK) if link.explicit else ""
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


def _up_id(code: str) -> str:
    """上传那张表单的结果位置：传完、文件那一行删了、刷新回来，那句话都写在这里（就在「上传」按钮下面）。"""
    return f"out-{code}-up"


def _files_rows(code: str, notes, today, *, ai_on: bool = False) -> str:
    rows = []
    found = sorted(pn.of(notes, code, ops.FILE_KINDS), key=lambda n: (n.day, n.row), reverse=True)
    for note in found:
        shown = "" if note.files and note.text == note.files[0].name else note.text
        edit = _edit(note, _day_input(note.day.isoformat())
                     + _text_input("text", shown, "一句话说明", ops.MAX_NOTE, required=note.kind == pn.DIRECTION))
        resend = (f"<button type=button class=sm data-ops-resend='{_e(note.record_id)}' "
                  f"data-out='{_e(_row_out(note.record_id))}'>{_e(RESEND)}</button>" if note.files else "")
        draft = _draft_button(note) if ai_on and note.files else ""
        rows.append(f"<tr><td>{_e(note.day.isoformat())}</td><td>{_e(note.kind)}</td><td>{_e(shown)}</td>"
                    f"<td>{_file_links(note)}</td><td>{edit}{draft}{resend}"
                    f"{_delete(note.record_id, DELETE_WARNING, done=_up_id(code))}"
                    f"{_out(_row_out(note.record_id))}</td></tr>")
    body = _table(("日期", "类别", "一句话说明", "文件", ""), rows) or _line("还没有传过文件。")
    if rows:
        body += _line(_e(DELETE_WARNING), "mn-line muted")
    return body


def _files(code: str, notes, today, *, desk_on: bool, ai_on: bool = False) -> str:
    parts = ["<div class=share><p class=addbox-t>方向和知识文件</p>"]
    if not desk_on:
        parts.append(_note(_e(DESK_OFF), icon="alert-circle"))
    parts.append(f"<div data-ops-rows=files>{_files_rows(code, notes, today, ai_on=ai_on)}</div>")
    if ai_on:
        # AI 草稿摆在这里（页面脚本按 #opsDraftTpl 填）：离点的那一行近，草稿没存之前不进上面任何一张表。
        # 草稿存好了刷新回来，那句话写在紧跟着的结果位置（草稿那时已经没了）。
        parts.append(f"<div data-draft-slot></div>{_out(f'out-{code}-draft')}")
    parts.append(
        f"<form data-ops=upload id='up-{_e(code)}'>{_hidden('code', code)}"
        "<p class=mn-line>上传一份：</p>"
        f"<label><input type=radio name=kind value='{pn.DIRECTION}' checked> 方向</label>"
        f"<label><input type=radio name=kind value='{pn.KNOWLEDGE}'> 知识</label>"
        f"<div class=row>{_day_input(today.isoformat())}"
        f"{_text_input('note', '', '一句话说明（方向必填，100 字以内）', ops.MAX_NOTE, required=False)}</div>"
        f"<div class=row><input type=file name=file accept='{','.join(ops.EXTENSIONS)}' aria-label=文件></div>"
        f"<textarea name=paste rows=4 maxlength={ops.MAX_PASTE_CHARS} "
        "placeholder='或者把文字直接粘贴在这里（和上面的文件二选一）' aria-label=粘贴的文字></textarea>"
        "<p class=mn-line>能传 PDF、Word（.docx）、TXT、Markdown，10 MB 以内。</p>"
        f"<p class=mn-line>{_submit(UPLOAD, primary=True)}</p>{_out(_up_id(code))}</form></div>")
    return "".join(parts)


# ---------- 背景卡（写作台整理出来的，排期第 10 行挪到代号那一行下面）----------


def _version(version) -> str:
    return CARD_VERSION.format(n=version) if version is not None else ""


def _slow_since(at: str, now_ms: Optional[int]) -> str:
    """攒着 / 整理中的那一版进来超过 SLOW_MINUTES 了：回北京时间「12-12 10:09」（转义好的）；没超、读不懂、没给现在
    的时刻回空串。"""
    if not at or now_ms is None:
        return ""
    try:
        moment = datetime.fromisoformat(at)
    except (TypeError, ValueError):
        return ""
    if moment.tzinfo is None or now_ms / 1000 - moment.timestamp() < SLOW_MINUTES * 60:
        return ""
    return _at(at)


def _why(error_class: str) -> str:
    return FAIL_WHY.get(error_class) or CARD_FAILED_WHY


def _card_state(card: "ops_desk.Card", *, now_ms: Optional[int] = None, has_files: bool = False) -> str:
    """一张背景卡的状态，一句话（转义好的）：整理好了（第 3 版，12-12 10:09）/ 正在整理… / 没整理成…

    12-13 加：没整理成的按写作台回的失败类别说为什么、下一步做什么；攒着 / 整理中超过 30 分钟说比平时久、找技术；
    整理好的后面又传了一版在整理的，括号里带一句；一版都没有、下面却有传过的文件，叫人点「重新交给写作台」。"""
    if card.status == "ready":
        bits = [b for b in (_e(_version(card.version)), _at(card.at) if card.at else "") if b]
        if card.open:
            slow = _slow_since(card.open_at, now_ms)
            bits.append(CARD_OPEN_SLOW.format(at=slow) if slow else _e(CARD_OPEN))
        return _e(CARD_READY) + (f"（{'，'.join(bits)}）" if bits else "")
    if card.status in ("pending", "building"):
        slow = _slow_since(card.open_at, now_ms)
        return CARD_SLOW.format(at=slow) if slow else _e(CARD_BUILDING)
    if card.status in ("failed", "invalid"):
        # 写作台说了还缺什么、没说类别的，下一行就是原因；别的按类别告诉人下一步（invalid = 整理出来的卡读不出来）。
        if card.gaps and not card.error_class:
            return _e(CARD_FAILED)
        return _e(f"{CARD_FAILED}，{CARD_INVALID if card.status == 'invalid' else _why(card.error_class)}")
    if card.status == "unavailable":
        return _e(CARD_UNAVAILABLE)
    if card.status == "retired":
        return _e(STATE_TEXT["retired"])
    return _e(CARD_NONE_FILES if has_files else CARD_NONE)


def _history(project: "ops_desk.DeskProject") -> str:
    if not project.history:
        return ""
    items = []
    for version, status, at in project.history:
        bits = [_version(version), STATE_TEXT.get(status, status)]
        text = " ".join(_e(b) for b in bits if b)
        items.append(text + (f" · {_at(at)}" if at else ""))
    return f"<p class='mn-line muted'>最近几版：{'；'.join(items)}</p>"


def _card_line(code: str, project: "ops_desk.DeskProject", *, now_ms: Optional[int] = None,
               has_files: bool = False) -> str:
    """一个写作台项目的背景卡：「背景卡 · 名字：整理好了（第 3 版，12-12 10:09）」+ 折起来的全文（最近几版在全文底下）；
    写作台说还缺的资料紧跟着一行，后面一个「去传文件」跳到这个项目的上传表单。"""
    card = project.card
    history = _history(project)
    more = ""
    if card.show:
        more = (f"<details><summary>{_e(CARD_FULL)}</summary>"
                f"<div class=out>{_e(card.show)}</div>{history}</details>")
    elif history:
        more = history
    line = (f"<div class=mn-line>{_e(CARD)} · <b>{_e(project.name or '（没有名字）')}</b>："
            f"{_card_state(card, now_ms=now_ms, has_files=has_files)}{more}</div>")
    newer = card.newer_failed
    if card.status == "ready" and newer and newer[1] != "superseded":
        # 整理好的卡后面又有一版没整理成（12-13 加）：写手用的还是整理好的那版，运营要知道新传的没进去。
        said = CARD_NEWER_FAILED.format(n="?" if newer[0] is None else newer[0], why=_why(newer[1]),
                                        m="?" if card.version is None else card.version)
        line += f"<p class=mn-line>{_e(said)}</p>"
    if card.gaps:                                   # 写作台整理时说还缺的资料: 运营照着补(Codex 复审 12-11)
        line += (f"<p class='mn-line'>{_e(CARD_GAPS)}{'；'.join(_e(g) for g in card.gaps)}"
                 f" · <a href='#up-{_e(code)}'>{_e(CARD_UPLOAD)}</a></p>")
    return line


def _card(code: str, status: Optional["ops_desk.DeskStatus"], *, linked: bool, now_ms: Optional[int] = None,
          has_files: bool = False, uncorrelated_upload: bool = False) -> str:
    """代号那一行下面的背景卡（写作台接上了才有）：没对上、没读到写作台（写作台不认钥匙的单说）、写作台上没在写的
    项目各说一句；有卡的每个写作台项目一句状态，最后一句写手写稿时能不能看到。"""
    if not linked:
        return _line(_e(NOT_LINKED_RESULT))
    if status is None or not status.ok:
        if status is not None and getattr(status, "stale", False):
            return _line(_e(CARD_STALE_BLOCKED))
        denied = status is not None and status.http in ops_desk.DENIED_HTTP
        return _line(_e(CARD_DENIED if denied else DESK_UNREAD))
    if not status.projects:
        return _line(_e(NO_DESK_PROJECT))
    lines = "".join(_card_line(code, project, now_ms=now_ms, has_files=has_files) for project in status.projects)
    tail = _line(_e(IN_BRIEF_ON if status.in_brief else IN_BRIEF_OFF))
    if uncorrelated_upload and any(p.card.status == "ready" and not p.card.open for p in status.projects):
        tail += _line(_e(CARD_UNCORRELATED), "mn-line muted")
    return lines + tail


def _findings_rows(code: str, notes) -> tuple[str, int]:
    rows = []
    found = sorted(pn.of(notes, code, (pn.FINDING,)), key=lambda n: (n.day, n.row), reverse=True)
    for note in found:
        link = ""
        if note.link:
            href = milestones.safe_link(note.link)
            link = (f"<a href='{_e(href)}' target=_blank rel='noopener noreferrer'>{_e('链接')}</a>"
                    if href else _e(note.link))
        rows.append(f"<tr><td>{_e(note.day.isoformat())}</td><td>{_e(note.text)}</td><td>{link}</td>"
                    f"<td>{_delete(note.record_id, done=_add_id(code, pn.FINDING))}"
                    f"{_out(_row_out(note.record_id))}</td></tr>")
    return (_table(("日期", "内容", "链接", ""), rows) or _line("还没有发现。")), len(rows)


def _findings(code: str, notes, today) -> str:
    rows_body, count = _findings_rows(code, notes)
    body = f"<div data-ops-rows=finding>{rows_body}</div>"
    add = _add_form(code, pn.FINDING, today.isoformat(),
                    _text_input("text", "", "发现", ops.MAX_TEXT)
                    + _text_input("link", "", "链接（可不填）", ops.MAX_LINK, required=False), "加发现")
    return ("<details class=fold><summary>"
            f"{_icon('pin')}<span class=fold-t>发现（策略的） · {count} 条</span>"
            "<span class=fold-hint><span class=fold-open>点开看</span><span class=fold-close>收起</span></span>"
            f"</summary>{body}{add}</details>")


def rows_html(code: str, section: str, notes, today, *, ai_on: bool = False) -> str:
    """单个项目某一小节（node / metric / files / finding）的已存表格 HTML（局部刷新与整页渲染共用）。"""
    if section == "node":
        return _nodes_rows(code, notes, today)
    if section == "metric":
        return _metrics_rows(code, notes, today)
    if section == "files":
        return _files_rows(code, notes, today, ai_on=ai_on)
    if section == "finding":
        return _findings_rows(code, notes)[0]
    return ""


def project_head_html(code: str, labels: list, notes, *, link: Optional["ops.Link"] = None,
                      desk_codes: Optional[list] = None, status: Optional["ops_desk.DeskStatus"] = None,
                      help_line: bool = False, now_ms: Optional[int] = None,
                      uncorrelated_upload: bool = False) -> str:
    """单个项目顶上的写作台代号 + 背景卡那一块 HTML（不含 #say-<code> 和下面的节点表单）。"""
    link = link if link is not None else ops.link_of(code, {})
    top = _link_block(code, labels, link, desk_codes, help_line=help_line)
    has_files = any(note.files for note in pn.of(notes, code, ops.FILE_KINDS))
    card = _card(code, status, linked=bool(link.desk_code), now_ms=now_ms, has_files=has_files,
                 uncorrelated_upload=uncorrelated_upload)
    return top + card


def _project(code: str, labels: list, notes, today, desk_on: bool,
             status: Optional["ops_desk.DeskStatus"], link: Optional["ops.Link"] = None,
             desk_codes: Optional[list] = None, *, help_line: bool = False, ai_on: bool = False,
             now_ms: Optional[int] = None) -> str:
    names = "、".join(labels)
    head = (project_head_html(code, labels, notes, link=link, desk_codes=desk_codes,
                              status=status, help_line=help_line, now_ms=now_ms)
            if desk_on else "")
    versions = ops_desk.status_versions(status) if desk_on else {}
    ver_attr = f" data-desk-versions='{_e(json.dumps(versions, ensure_ascii=False))}'" if versions else ""
    return (f"<h2 id='p-{_e(code)}'>{_e(code)}</h2><p class=sub>{_e(names)}</p>"
            f"<div class=addbox data-code='{_e(code)}'{ver_attr}>{_out(_say_id(code))}{head}"
            f"{_nodes(code, notes, today)}{_metrics(code, notes, today)}"
            f"{_files(code, notes, today, desk_on=desk_on, ai_on=ai_on)}"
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


TABLE_OUT = "opsTableOut"


def _create_button(mode: str = "", *, enabled: bool = True, label: str = TABLE_BUTTON, primary: bool = False,
                   why: str = "") -> str:
    """「建「项目要事」表」/「重新建一张」。`why` 是按钮旁边那一句（点不了：为什么、什么时候能点；能点：点了会怎样）。
    能点的才带结果位置（没成写在按钮下面）；`primary` = 这一屏唯一的填色按钮。"""
    if not enabled:
        button = f"<button type=button class=sm disabled>{_e(label)}</button>"
    else:
        cls = "'sm primary'" if primary else "sm"
        attr = f"data-notes-create={_e(mode)}" if mode else "data-notes-create"
        button = f"<button type=button class={cls} {attr} data-out={TABLE_OUT}>{_e(label)}</button>"
    line = f"<p class=why>{button}<span>{_e(why)}</span></p>" if why else f"<p class=mn-line>{button}</p>"
    return line + (_out(TABLE_OUT) if enabled else "")


def _tip(text_html: str, extra: str = "") -> str:
    """浅青提示卡（共通第 4 条「不做就用不了」）：一段话 + 卡里的按钮。"""
    return f"<div class=tip><p>{text_html}</p>{extra}</div>"


def _table_state(notes, manual) -> Optional[str]:
    """表不能用的时候整页只说这一句（加按钮）；能用回 None。

    表还没建：一张提示卡。搜索指数表已经有了 → 卡里的按钮填色（这一屏唯一的填色按钮），旁边说点了会怎样；
    还没有 → 按钮灰着，旁边说为什么、什么时候能点（还没读到、位置读不懂、真没建，各说各的）。"""
    if notes is None:
        return _empty(_e(NO_REGISTRY))
    state = notes.state
    if state == "missing":
        base = manual is not None and bool((manual.location or {}).get("app_token"))
        if base:
            return _tip(_e(NO_TABLE_WHAT + NO_TABLE_READY),
                        _create_button(primary=True, why=NO_TABLE_READY_WHY))
        if manual is not None and manual.state == "broken":
            text, why = NO_TABLE_BROKEN, NO_TABLE_BROKEN_WHY
        elif manual is None or manual.state in ("loading", "error"):
            text, why = NO_TABLE_WAIT, NO_TABLE_WAIT_WHY
        else:
            text, why = NO_TABLE_NEED, NO_TABLE_NEED_WHY
        return _tip(_e(NO_TABLE_WHAT + text), _create_button(enabled=False, why=why))
    if state == "broken":
        return _note(_e(NOTES_BROKEN), icon="alert-circle", cls="problem")
    if state == "deleted":
        return (_note(_e(NOTES_DELETED), icon="alert-circle", cls="problem")
                + _create_button("again", label=TABLE_AGAIN, why=NOTES_WHY_AGAIN))
    if state == "loading":
        return _empty(_e(LOADING))
    if state == "error":
        return _note(_e(READ_ERROR_FIRST.format(name=notes.error or "?")))
    if notes.missing:
        return "".join(_note(_e(MISSING_COLUMN.format(column=c)), icon="alert-circle", cls="problem")
                       for c in notes.missing)
    return None


def unlinked(codes, links: Optional[dict], desk_codes: Optional[list], *, desk_on: bool) -> list:
    """还没对上写作台代号的面板代号（照面板顺序），页头下面那张提示卡数的就是它。

    写作台没接上（`desk_on` False）、这次没读到写作台的代号表（`desk_codes` None）→ 空：那时每个项目顶上也给不了
    下拉选，叫人「选好代号」是错话（项目顶上那一行自己会说没读到）。`links` 不给 = 只认面板代号本身就是写作台那种
    代号的（和 `_ready` 一样）。"""
    if not desk_on or desk_codes is None:
        return []
    listed = {entry.code for entry in desk_codes}
    # 12-13 起，对上的代号写作台的代号表里没有的（面板代号本身是大写字母和数字、写作台却没有这个代号）也算：
    # 传上去写作台不会整理，项目顶上那一行叫人点「换」。
    return [code for code in codes
            if ((links or {}).get(code) or ops.link_of(code, {})).desk_code not in listed]


def _unlinked_tip(codes: list) -> str:
    if not codes:
        return ""
    names = "、".join(f"<a href='#p-{_e(code)}'>{_e(code)}</a>" for code in codes)
    return _tip(UNLINKED.format(n=len(codes), names=names))


def unlinked_tip_html(codes, links: Optional[dict], desk_codes: Optional[list], *, desk_on: bool) -> str:
    return _unlinked_tip(unlinked(codes, links, desk_codes, desk_on=desk_on))


def _top(here: str) -> str:
    """顶栏（流量看板那几页同一个）+ 顶栏下的状态条（`#opsToast`）：刚做完一件事，页面顶上也说一句（共通第 4 条），
    成功的几秒后自己退场，没成的留着。按钮下面那一句才是给读屏的（这一条 aria-hidden，不念两遍）。"""
    bar = _bd_top(here, WHEN, TOP_LINKS)
    assert bar.endswith("</div>")
    return bar[:-len("</div>")] + "<span id=opsToast class=top-status aria-hidden=true></span></div>"


def page(*, notes: Optional["manual_numbers.NotesSnapshot"], manual: Optional["manual_numbers.Snapshot"],
         labels, closed=(), now_ms: int, desk: Optional[dict], csrf: str = "",
         offset_hours: float = 8.0, links: Optional[dict] = None, desk_codes: Optional[list] = None,
         ai_on: bool = False, desk_denied: bool = False) -> str:
    """/ops 整页。`notes` 是 Feed.notes_view()（None = 没接登记表），`manual` 是 Feed.view()（看搜索指数表
    有没有，没有就不能建表）；`labels` / `closed` 是面板上的项目名和停用了的表名；`desk` 是 {面板代号: DeskStatus}
    （只有对上了写作台代号的），None = 写作台没接上。`links` 是 {面板代号: ops.Link}（不给 = 只认面板代号本身就是
    写作台那种代号的），`desk_codes` 是写作台的代号表（[DeskCode, …]，None = 这次没读到）；这两样都在
    ops.Ops.desk_view 里一起拿。`ai_on` = 配了 AI 的钥匙（每个方向 / 知识文件那一行多一个「AI 找节点和指标」）。
    `desk_denied` = 写作台最近一次回 401 / 404（钥匙不对、没开这个接口），页头说一句（12-13 加）。"""
    top = _top("/ops")
    header = (f"<header class=ph><p class=eb>内部，勿外发</p><h1>{_e(TITLE)}</h1>"
              f"<p class=lede>{_e(LEDE)}</p></header>"
              "<div class=out id=opsSay role=status aria-live=polite></div>")
    blocked = _table_state(notes, manual)
    if blocked is not None:
        body = blocked
    else:
        body = _ready(notes, labels, closed, now_ms, desk, offset_hours, links, desk_codes, ai_on=ai_on,
                      desk_denied=desk_denied)
    inner = f"<div class='main bd-page'>{top}<div class=content>{header}{body}</div></div>"
    return _shell(TITLE, inner, csrf=csrf, theme_in_body=False, script=_BOARD_SCRIPT + _OPS_SCRIPT)


def _ready(notes, labels, closed, now_ms: int, desk: Optional[dict], offset_hours: float,
           links: Optional[dict] = None, desk_codes: Optional[list] = None, *, ai_on: bool = False,
           desk_denied: bool = False) -> str:
    parts = []
    today = period_check.beijing_today(now_ms)
    codes = period_check.codes_of(labels)
    desk_on = desk is not None
    if desk_on and desk_denied:
        parts.append(_note(_e(DESK_DENIED), icon="alert-circle"))
    tip_html = _unlinked_tip(unlinked(codes, links, desk_codes, desk_on=desk_on))
    if desk_on:
        parts.append(f"<div id=opsUnlinked>{tip_html}</div>")
    elif tip_html:
        parts.append(tip_html)
    if notes.error:
        read_ms = int(notes.read_at * 1000) if notes.read_at else None
        at = _clock(read_ms, now_ms, offset_hours) if read_ms else "?"
        parts.append(_note(_e(READ_ERROR.format(name=notes.error, at=at))))
    if notes.files_missing:
        parts.append("<div id=opsFilesMissing>" + _note(_e(NO_FILES_COLUMN), icon="alert-circle")
                     + "<p class=mn-line><button type=button class=sm data-ops-files-column data-out=opsFilesOut>"
                     f"{_e(FILES_BUTTON)}</button></p>{_out('opsFilesOut')}</div>")
    found = pn.sheet(notes.rows, labels, today, closed=closed)
    if found.problems:
        parts.append(_note(_e(PROBLEM_ROWS.format(n=len(found.problems)))))
    if not codes:
        parts.append(_empty(_e(NO_CODES)))
        return "".join(parts)
    explained = False                       # 「代号是写作台那边的项目代号…」整页只说一次（第一个要选的项目下面）
    for code, names in codes.items():
        link = (links or {}).get(code) or ops.link_of(code, {})
        explain = desk_on and not explained and not link.desk_code and desk_codes is not None
        explained = explained or explain
        parts.append(_project(code, names, found.notes, today, desk_on, (desk or {}).get(code), link,
                              desk_codes, help_line=explain, ai_on=ai_on, now_ms=now_ms))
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
# 成功就把回包那句话和该写在哪（结果位置的 id）记进 sessionStorage、整页刷新，刷新出来摆回刚点的那个按钮 /
# 那一行下面、滚到眼前，页面顶上（#opsToast）同时一条；成功的几秒后淡出（样式），用 textContent 显示（不当 HTML）。
# 没成的写在按钮下面（红字）和顶上，一直留着，下一次操作才清掉；不再弹浏览器对话框（共通第 4 条）。
# 结果位置：表单自己的 .out（有 id 的刷新后照 id 找回来）；表单上 data-done = 成功以后写在哪（「改」写回这一行、
# 「对上」写回项目块顶上）；行上的按钮 data-out = 没成写在哪（这一行）、data-done = 成功以后写在哪（删了这一行就没了，
# 写到这一小节的结果位置）。上传：浏览器用 FileReader 把文件读成 base64 和别的字段一起 JSON 发过去（服务端不用解析 multipart）。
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
  var DIRTY_MSG = {
    leave: "项目「{codes}」还有未保存的草稿，离开这一页会丢失这些内容，确定离开？",
    logout: "项目「{codes}」还有未保存的草稿，退出或切换账号会清空这些内容，确定退出？",
    project: "项目「{codes}」还有未保存的草稿，确定切到「{target}」？点取消可先回原项目保存或清空。",
    desk: "项目「{code}」还有未保存的草稿，切换写作台代号前确定继续？",
    remind: "提示：项目「{codes}」还有未保存的草稿",
    retryStep: "重试未完成步骤"
  };
  var top = document.getElementById("opsSay");
  var toast = document.getElementById("opsToast");
  var said = [];          // 这一页上写过的结果（成功的、没成的）：下一次操作开始时清掉
  var activeCode = "";
  function byId(id){ return id ? document.getElementById(id) : null; }
  function hasNode(root, target){
    var cur = target;
    while (cur) {
      if (cur === root) return true;
      cur = cur.parentNode;
    }
    return false;
  }
  function mark(el, state){
    if (!el || !el.setAttribute) return;
    if (state) el.setAttribute("data-state", state);
    else if (el.removeAttribute) el.removeAttribute("data-state");
  }
  // 写的地方在收起的折叠里（「发现」那一块）：先打开，不然看不见。
  function openUp(el){
    var d = el && el.closest ? el.closest("details") : null;
    while (d) {
      d.open = true;
      var up = d.parentNode;
      d = up && up.closest ? up.closest("details") : null;
    }
  }
  function show(el, how){ if (el && el.scrollIntoView) el.scrollIntoView({block: how || "nearest"}); }
  function tell(el, text, state){
    if (!el) return;
    el.textContent = text;
    mark(el, state);
    said.push(el);
  }
  // 新的一次操作开始：上一次写下的那几句（没成的也是）、顶上那一条都清掉。
  function fresh(){
    said.forEach(function(el){ el.textContent = ""; mark(el, ""); });
    said = [];
    if (toast) { toast.textContent = ""; mark(toast, ""); }
  }
  function fail(el, text, keepScroll){
    el = el || top;
    tell(el, text, "error");
    openUp(el);
    if (!keepScroll) show(el);
    if (toast) { toast.textContent = text; mark(toast, "error"); }
  }
  function appendDraftOffer(where, draftInfo){
    if (!where || where === top || !draftInfo || !document.getElementById("opsDraftTpl") || !document.createElement) return null;
    var offer = document.createElement("button");
    offer.type = "button"; offer.className = "sm"; offer.textContent = DRAFT.button;
    offer.setAttribute("data-ops-draft", String(draftInfo.record || ""));
    offer.setAttribute("data-i", String(draftInfo.i || 0));
    offer._opsBound = true;
    offer.addEventListener("click", function(){
      draftAsk(slotOf(offer), offer.getAttribute("data-ops-draft"), parseInt(offer.getAttribute("data-i") || "0", 10) || 0, false);
    });
    where.appendChild(document.createTextNode(" "));
    where.appendChild(offer);
    return offer;
  }
  function appendRetryStep(where, onRetry){
    if (!where || !onRetry || !document.createElement) return null;
    var retryBtn = document.createElement("button");
    retryBtn.type = "button"; retryBtn.className = "sm"; retryBtn.textContent = DIRTY_MSG.retryStep;
    retryBtn.setAttribute("data-ops-retry-step", "1");
    retryBtn.addEventListener("click", onRetry);
    where.appendChild(document.createTextNode(" "));
    where.appendChild(retryBtn);
    return retryBtn;
  }
  // 刷新前记下的那句话：摆回刚点的那个按钮 / 那一行下面（找不到就摆项目块顶上，再找不到摆页面顶上），滚到眼前。
  // 传完文件那句话后面带「AI 找节点和指标」（服务端回了 draft、这一页有 AI 才带），点一下读刚传的那一份。
  var where = null;
  try {
    var kept = JSON.parse(sessionStorage.getItem(KEY) || "null");
    sessionStorage.removeItem(KEY);
    if (kept && kept.text) {
      where = byId(kept.at) || (kept.code && byId("say-" + kept.code)) || top;
      var offer = null;
      if (where) {
        openUp(where);
        tell(where, kept.text, "");
        offer = appendDraftOffer(where, kept.draft);
        // 成功的几秒后淡出；带着按钮的留着（按钮还要点）；只成了一半的（stay：文件存了但写作台没收下、
        // 没对上代号、写作台没接上……）也留着，到下一次操作才清，免得人没看见要照着做的那句。
        if (!offer && !kept.stay) mark(where, "ok");
        show(where, "center");
      }
      if (toast) { toast.textContent = kept.text; mark(toast, kept.stay ? "" : "ok"); }
    }
  } catch (e) {}
  // 刷新前把「浏览器自己恢复滚动位置」关了（remember）：等整页加载完再滚一次（图、字体会把版面撑开），
  // 然后打开，免得以后人自己按刷新也不恢复。
  function settle(){
    if (where) show(where, "center");
    if (typeof history !== "undefined" && history.scrollRestoration === "manual") history.scrollRestoration = "auto";
  }
  if (typeof window !== "undefined" && window.addEventListener && document.readyState !== "complete") {
    window.addEventListener("load", settle);
  } else {
    settle();
  }
  function codeOf(el){
    var box = el && el.closest ? el.closest("[data-code]") : null;
    return box ? box.getAttribute("data-code") : "";
  }
  function boxByCode(code){
    if (!code || !document.querySelectorAll) return null;
    var boxes = document.querySelectorAll("[data-code]");
    for (var i = 0; i < boxes.length; i++) {
      if (boxes[i].getAttribute && boxes[i].getAttribute("data-code") === code) return boxes[i];
    }
    return null;
  }
  function remember(keep){
    sessionStorage.setItem(KEY, JSON.stringify(keep));
    if (typeof history !== "undefined" && history.scrollRestoration) history.scrollRestoration = "manual";
  }
  function snapshotFormBaseline(form){
    if (!form || !form.elements) return;
    Array.prototype.forEach.call(form.elements, function(el){
      if (!el || el.type === "submit" || el.type === "file") return;
      if (el.type === "radio" || el.type === "checkbox") el._initChecked = !!el.checked;
      else el._initVal = String(el.value || "");
    });
  }
  var sectionQueues = {};
  var clientReqSeq = 0;
  function sectionOfKind(kind){
    if (kind === "节点") return "node";
    if (kind === "指标") return "metric";
    if (kind === "发现") return "finding";
    if (kind === "方向" || kind === "知识") return "files";
    return "";
  }
  function lockKeysFor(action, code, body, el){
    var keys = [];
    function addKey(k){ if (k && keys.indexOf(k) === -1) keys.push(k); }
    var holder = el && el.closest ? el.closest("[data-ops-rows]") : null;
    var sec = holder && holder.getAttribute ? (holder.getAttribute("data-ops-rows") || "") : "";
    if (!sec && body && body.kind) sec = sectionOfKind(body.kind);
    if (action === "upload" || action === "resend") {
      addKey(code + ":files");
      addKey(code + ":head");
    } else if (action === "desk_code") {
      addKey(code + ":head");
      addKey(":unlinked");
    } else if (action === "add_many") {
      var items = (body && Array.isArray(body.items)) ? body.items : [];
      items.forEach(function(it){
        var s = sectionOfKind(it && it.kind);
        if (s) addKey(code + ":" + s);
      });
      if (!keys.length) { addKey(code + ":node"); addKey(code + ":metric"); }
    } else if (action === "files_column") {
      addKey(":files_col");
    } else if (sec) {
      addKey(code + ":" + sec);
      if (action === "delete" && sec === "files") addKey(code + ":head");
    } else if (code) {
      addKey(code + ":all");
    }
    return keys;
  }
  function enqueueSections(keys, run){
    if (!keys || !keys.length) return run();
    var waits = keys.map(function(k){ return sectionQueues[k] || Promise.resolve(); });
    var next = Promise.all(waits).then(run, run);
    var settled = next.then(function(){}, function(){});
    keys.forEach(function(k){ sectionQueues[k] = settled; });
    return next;
  }
  function canApplySlot(target, rev, seq){
    if (!target) return false;
    if (typeof rev === "number") {
      if (typeof target._opsRev === "number" && rev < target._opsRev) return false;
      target._opsRev = rev;
    } else if (typeof seq === "number") {
      if (typeof target._opsSeq === "number" && seq < target._opsSeq) return false;
    }
    if (typeof seq === "number" && (typeof target._opsSeq !== "number" || seq > target._opsSeq)) {
      target._opsSeq = seq;
    }
    return true;
  }
  function isFormDirty(form){
    if (!form || !form.elements) return false;
    var action = form.getAttribute ? (form.getAttribute("data-ops") || "") : "";
    if (action === "desk_code") return false;
    if (action === "upload" && form._pending && form._pending.fp === uploadFp(form) && form._pending.row_saved && form._pending.file_stored) {
      return false;
    }
    var dirty = false;
    Array.prototype.forEach.call(form.elements, function(el){
      if (dirty || !el || !el.name || el.type === "hidden" || el.type === "submit") return;
      if (el.type === "file") {
        if (el.files && el.files.length > 0) dirty = true;
        return;
      }
      if (el.type === "radio" || el.type === "checkbox") return;
      var cur = String(el.value || "");
      var base = el._initVal !== undefined ? el._initVal : String(el.defaultValue || "");
      if (action === "add" && el.name !== "day") {
        if (cur.trim() !== "") dirty = true;
      } else if (action === "upload" && (el.name === "note" || el.name === "paste")) {
        if (cur.trim() !== "") dirty = true;
      } else if (cur !== base) {
        dirty = true;
      }
    });
    return dirty;
  }
  function isSlotDirty(slot){
    if (!slot || !slot.querySelectorAll) return false;
    return slot.querySelectorAll("tr[data-kind]").length > 0;
  }
  function hasOtherDirtyDrafts(excludeNode){
    if (!document.querySelectorAll) return false;
    var forms = document.querySelectorAll("form[data-ops]");
    for (var i = 0; i < forms.length; i++) {
      var f = forms[i];
      if (excludeNode && (f === excludeNode || hasNode(excludeNode, f) || hasNode(f, excludeNode))) continue;
      if (isFormDirty(f)) return true;
    }
    var slots = document.querySelectorAll("[data-draft-slot]");
    for (var s = 0; s < slots.length; s++) {
      var sl = slots[s];
      if (excludeNode && (sl === excludeNode || hasNode(excludeNode, sl) || hasNode(sl, excludeNode))) continue;
      if (isSlotDirty(sl)) return true;
    }
    return false;
  }
  function isProjectDirty(code, excludeNode){
    var box = boxByCode(code);
    if (!box || !box.querySelectorAll) return false;
    var forms = box.querySelectorAll("form[data-ops]");
    for (var i = 0; i < forms.length; i++) {
      var f = forms[i];
      if (excludeNode && (f === excludeNode || hasNode(excludeNode, f) || hasNode(f, excludeNode))) continue;
      if (isFormDirty(f)) return true;
    }
    var slot = box.querySelector("[data-draft-slot]");
    if (slot && !(excludeNode && (slot === excludeNode || hasNode(excludeNode, slot) || hasNode(slot, excludeNode)))) {
      if (isSlotDirty(slot)) return true;
    }
    return false;
  }
  function dirtyProjectCodes(exceptCode){
    if (!document.querySelectorAll) return [];
    var out = [], boxes = document.querySelectorAll("[data-code]");
    for (var i = 0; i < boxes.length; i++) {
      var c = boxes[i].getAttribute ? (boxes[i].getAttribute("data-code") || "") : "";
      if (!c || (exceptCode && c === exceptCode)) continue;
      if (isProjectDirty(c)) out.push(c);
    }
    return out;
  }
  function focusFirstDirty(code){
    var box = boxByCode(code);
    if (!box || !box.querySelectorAll) return;
    var forms = box.querySelectorAll("form[data-ops]");
    for (var i = 0; i < forms.length; i++) {
      if (!isFormDirty(forms[i])) continue;
      Array.prototype.some.call(forms[i].elements || [], function(el){
        if (el && el.type !== "hidden" && el.type !== "submit" && el.focus) {
          show(el, "nearest");
          el.focus();
          return true;
        }
        return false;
      });
      return;
    }
  }
  function uploadFp(form){
    if (!form) return "";
    var b = fields(form);
    var fi = form.querySelector ? form.querySelector("input[type=file]") : null;
    var f = fi && fi.files && fi.files[0];
    var fmeta = f ? (f.name + ":" + f.size + ":" + (f.lastModified || 0)) : "";
    return [b.code || "", b.kind || "", b.day || "", b.note || "", b.paste || "", fmeta].join("|");
  }
  function resetConfirmedForm(form, action){
    if (!form || !form.elements) return;
    if (action === "add") {
      Array.prototype.forEach.call(form.elements, function(el){
        if (!el || !el.name || el.type === "hidden" || el.type === "submit") return;
        if (el.name !== "day") el.value = "";
      });
      snapshotFormBaseline(form);
    } else if (action === "upload") {
      Array.prototype.forEach.call(form.elements, function(el){
        if (!el || !el.name || el.type === "hidden" || el.type === "submit") return;
        if (el.type === "file") {
          try { el.value = ""; } catch (e) {}
        } else if (el.name === "note" || el.name === "paste") {
          el.value = "";
        }
      });
      form._pending = null;
      snapshotFormBaseline(form);
    }
  }
  function snapshotEditStates(holder, skipForm){
    var saved = {};
    if (!holder || !holder.querySelectorAll) return saved;
    var edits = holder.querySelectorAll("form[data-ops=edit]");
    for (var i = 0; i < edits.length; i++) {
      var ef = edits[i];
      if (skipForm && ef === skipForm) continue;
      var ridEl = ef.querySelector ? ef.querySelector("[name=record_id]") : null;
      var rid = ridEl ? ridEl.value : "";
      if (!rid) continue;
      var det = ef.closest ? ef.closest("details") : null;
      var dirty = isFormDirty(ef);
      var activeEl = document.activeElement || null;
      var focusName = (activeEl && hasNode(ef, activeEl) && activeEl.name) ? activeEl.name : "";
      if (dirty || (det && det.open) || focusName) {
        var vals = {};
        ["day", "text", "target"].forEach(function(n){
          var inp = ef.querySelector ? ef.querySelector("[name=" + n + "]") : null;
          if (inp) vals[n] = inp.value;
        });
        saved[rid] = {open: !!(det && det.open), dirty: dirty, vals: vals, focusName: focusName};
      }
    }
    return saved;
  }
  function restoreEditStates(holder, saved){
    if (!holder || !holder.querySelectorAll || !saved) return;
    var edits = holder.querySelectorAll("form[data-ops=edit]");
    for (var i = 0; i < edits.length; i++) {
      var ef = edits[i];
      var ridEl = ef.querySelector ? ef.querySelector("[name=record_id]") : null;
      var rid = ridEl ? ridEl.value : "";
      var st = rid && saved[rid];
      if (!st) continue;
      var det = ef.closest ? ef.closest("details") : null;
      if (det && st.open) det.open = true;
      if (st.dirty) {
        for (var k in st.vals) {
          var inp = ef.querySelector ? ef.querySelector("[name=" + k + "]") : null;
          if (inp) inp.value = st.vals[k];
        }
      }
      if (st.focusName) {
        var fInp = ef.querySelector ? ef.querySelector("[name=" + st.focusName + "]") : null;
        if (fInp && fInp.focus) {
          try { fInp.focus({preventScroll: true}); } catch (e) { fInp.focus(); }
        }
      }
    }
  }
  function boxVersions(box){
    if (!box) return {};
    if (!box._deskVersions) {
      var raw = box.getAttribute ? (box.getAttribute("data-desk-versions") || "") : "";
      var parsed = {};
      if (raw) {
        try { parsed = JSON.parse(raw) || {}; } catch (e) { parsed = {}; }
      }
      box._deskVersions = (parsed && typeof parsed === "object") ? parsed : {};
    }
    return box._deskVersions;
  }
  function canApplyHead(box, regions, rev, reqSeq, meta){
    if (!box) return false;
    meta = meta || {};
    var curEpoch = box._headEpoch || 0;
    if (typeof meta.startEpoch === "number" && meta.startEpoch < curEpoch && !meta.isUploadAdvance) {
      return false;
    }
    var current = boxVersions(box);
    var incoming = (regions.desk_versions && typeof regions.desk_versions === "object") ? regions.desk_versions : null;
    if (incoming && meta.action !== "desk_code") {
      for (var name in incoming) {
        var ver = incoming[name];
        if (typeof ver === "number" && typeof current[name] === "number" && ver < current[name]) {
          return false;
        }
      }
    }
    box._headSlot = box._headSlot || {};
    if (!canApplySlot(box._headSlot, rev, reqSeq)) {
      return false;
    }
    if (meta.action === "desk_code") {
      box._deskVersions = {};
      current = box._deskVersions;
    }
    if (incoming) {
      for (var k in incoming) {
        var v = incoming[k];
        if (typeof v === "number" && (typeof current[k] !== "number" || v > current[k])) {
          current[k] = v;
        }
      }
      if (box.setAttribute) {
        try { box.setAttribute("data-desk-versions", JSON.stringify(current)); } catch (e) {}
      }
    }
    return true;
  }
  function applyRegions(regions, sourceForm, reqSeq, meta){
    if (!regions || typeof regions !== "object") return false;
    var rev = typeof regions.revision === "number" ? regions.revision : undefined;
    var applied = false;
    if (regions.files_column_ready) {
      var fm = byId("opsFilesMissing");
      if (fm && fm.parentNode) { fm.parentNode.removeChild(fm); applied = true; }
    }
    if (typeof regions.unlinked_tip === "string") {
      var ut = byId("opsUnlinked");
      if (ut && "innerHTML" in ut && canApplySlot(ut, rev, reqSeq)) {
        ut.innerHTML = regions.unlinked_tip;
        bindRoot(ut);
        applied = true;
      }
    }
    var box = regions.code ? boxByCode(regions.code) : null;
    if (box && regions.rows && typeof regions.rows === "object") {
      var findingApplied = false;
      ["node", "metric", "files", "finding"].forEach(function(sec){
        if (typeof regions.rows[sec] !== "string") return;
        var holder = box.querySelector ? box.querySelector("[data-ops-rows=" + sec + "]") : null;
        if (holder && "innerHTML" in holder && canApplySlot(holder, rev, reqSeq)) {
          var editSaved = snapshotEditStates(holder, sourceForm);
          holder.innerHTML = regions.rows[sec];
          bindRoot(holder);
          restoreEditStates(holder, editSaved);
          applied = true;
          if (sec === "finding") findingApplied = true;
        }
      });
      if (findingApplied && typeof regions.rows.finding_count === "number") {
        var ft = box.querySelector ? box.querySelector("span.fold-t") : null;
        if (ft) ft.textContent = "发现（策略的） · " + regions.rows.finding_count + " 条";
      }
    }
    if (box && typeof regions.head === "string" && document.createElement && canApplyHead(box, regions, rev, reqSeq, meta)) {
      var sayNode = byId("say-" + regions.code);
      var firstShare = box.querySelector ? box.querySelector("div.share") : null;
      if (sayNode && firstShare && sayNode.parentNode === box && firstShare.parentNode === box) {
        var cur = sayNode.nextSibling;
        while (cur && cur !== firstShare) {
          var nxt = cur.nextSibling;
          box.removeChild(cur);
          cur = nxt;
        }
        var tmp = document.createElement("div");
        if ("innerHTML" in tmp) {
          tmp.innerHTML = regions.head;
          while (tmp.firstChild) {
            box.insertBefore(tmp.firstChild, firstShare);
          }
          bindRoot(box);
          applied = true;
        }
      }
    }
    return applied;
  }
  function setBusy(form, btn, on){
    if (form) {
      form._opsBusy = on;
      if (form.setAttribute) {
        if (on) form.setAttribute("data-busy", "1");
        else if (form.removeAttribute) form.removeAttribute("data-busy");
      }
    }
    if (btn) {
      btn._opsBusy = on;
      btn.disabled = on;
    }
  }
  function placeInPlaceNotice(targetId, code, fallbackOut, text, stay, draftInfo, retryFn, preserveScroll){
    var target = byId(targetId) || fallbackOut || (code && byId("say-" + code)) || top;
    var offer = null, retryBtn = null;
    if (target) {
      openUp(target);
      tell(target, text, "");
      offer = appendDraftOffer(target, draftInfo);
      retryBtn = appendRetryStep(target, retryFn);
      if (!offer && !retryBtn && !stay) mark(target, "ok");
      if (!preserveScroll) show(target, "nearest");
    }
    if (toast) {
      toast.textContent = text;
      mark(toast, (stay || retryBtn) ? "" : "ok");
    }
  }
  function retryPendingUpload(uploadForm){
    if (!uploadForm || uploadForm._opsBusy) return;
    var pending = uploadForm._pending;
    if (pending && pending.row_saved && pending.record_id && pending.file_stored && !pending.desk_delivered) {
      var out = uploadForm.querySelector(".out"), btn = uploadForm.querySelector("button[type=submit]");
      var done = (uploadForm.getAttribute && uploadForm.getAttribute("data-done")) || "";
      post("/api/ops/resend", {record_id: pending.record_id}, out, btn, done,
           {form: uploadForm, uploadForm: uploadForm, action: "resend", code: pending.code || codeOf(uploadForm), fp: pending.fp});
      return;
    }
    submitUploadForm(uploadForm);
  }
  function post(url, body, out, btn, done, ctx){
    ctx = ctx || {};
    var form = ctx.form || null;
    var action = ctx.action || "";
    var code = ctx.code || codeOf(btn) || codeOf(form) || (body && body.code) || "";
    var targetBox = code ? boxByCode(code) : null;
    var startEpoch = targetBox ? (targetBox._headEpoch || 0) : 0;
    var isHeadWrite = (action === "upload" || action === "resend" || action === "desk_code");
    var reqSeq = ++clientReqSeq;
    var keys = lockKeysFor(action, code, body, form || btn);
    var activeBefore = document.activeElement || null;
    var ownedFocus = !!(activeBefore && (activeBefore === btn || (form && hasNode(form, activeBefore))));
    var sx = typeof window !== "undefined" ? (window.scrollX || 0) : 0;
    var sy = typeof window !== "undefined" ? (window.scrollY || 0) : 0;
    fresh();
    setBusy(form, btn, true);
    if (out) tell(out, "正在提交…", "");
    return enqueueSections(keys, function(){
      return fetch(url, {method: "POST", credentials: "same-origin",
        headers: {"X-Panel-Token": token, "X-Ops-Partial": "1", "Content-Type": "application/json"},
        body: JSON.stringify(body)})
      .then(function(r){
        return r.json().catch(function(){ return {}; }).then(function(j){ return {ok: r.ok, status: r.status, j: j || {}}; });
      }).then(function(res){
        var j = res.j || {};
        var rc = (j.receipt && typeof j.receipt === "object") ? j.receipt : null;
        var bizFail = !res.ok || j.ok === false || j.status === "error";
        var activeNow = document.activeElement || null;
        var userMovedFocus = !!(activeNow && activeNow !== document.body && activeNow !== btn && !(form && hasNode(form, activeNow)));
        var anchorTop = (userMovedFocus && activeNow.getBoundingClientRect) ? activeNow.getBoundingClientRect().top : null;
        var committedHeadWrite = isHeadWrite && (!bizFail || !!(rc && (rc.desk_delivered || rc.partial_desk)));
        var applyEpoch = startEpoch;
        if (targetBox && committedHeadWrite) {
          targetBox._headEpoch = (targetBox._headEpoch || 0) + 1;
          applyEpoch = targetBox._headEpoch;
        }
        if (j.regions) applyRegions(j.regions, form, reqSeq, {
          action: action,
          startEpoch: applyEpoch,
          isUploadAdvance: committedHeadWrite
        });
        var uploadForm = (action === "upload" && form) ? form : (ctx.uploadForm || null);
        var retryFn = null;
        if (uploadForm && rc && rc.row_saved && rc.record_id) {
          var unfinished = Array.isArray(rc.unfinished) ? rc.unfinished : [];
          if (unfinished.length === 0) {
            if (!uploadForm._pending || !ctx.fp || uploadFp(uploadForm) === ctx.fp) {
              resetConfirmedForm(uploadForm, "upload");
            } else {
              uploadForm._pending = null;
            }
          } else {
            var fp = ctx.fp || uploadFp(uploadForm);
            uploadForm._pending = {
              fp: fp,
              code: rc.code || code,
              record_id: rc.record_id,
              row_saved: true,
              file_stored: !!rc.file_stored,
              desk_delivered: !!rc.desk_delivered,
              unfinished: unfinished
            };
            if (rc.desk_outcome !== "denied" && rc.desk_outcome !== "unlinked" && rc.desk_outcome !== "off") {
              retryFn = function(){ retryPendingUpload(uploadForm); };
            }
          }
        } else if (action === "resend" && rc && rc.desk_delivered && rc.code) {
          var upBox = boxByCode(rc.code);
          var upForm = upBox && upBox.querySelector ? upBox.querySelector("form[data-ops=upload]") : null;
          if (upForm && upForm._pending && upForm._pending.record_id === rc.record_id) {
            if (uploadFp(upForm) === upForm._pending.fp) resetConfirmedForm(upForm, "upload");
            else upForm._pending = null;
          }
        }
        var bizFail = !res.ok || j.ok === false || j.status === "error";
        if (bizFail) {
          if (!retryFn && uploadForm && uploadForm._pending && uploadForm._pending.row_saved) {
            retryFn = function(){ retryPendingUpload(uploadForm); };
          }
          setBusy(form, btn, false);
          fail(out, j.error || j.message || "没成，稍后再试。", userMovedFocus);
          if (retryFn && out) appendRetryStep(out, retryFn);
          if (anchorTop !== null && typeof window !== "undefined" && window.scrollBy && activeNow.getBoundingClientRect) {
            var errDelta = activeNow.getBoundingClientRect().top - anchorTop;
            if (Math.abs(errDelta) > 1) {
              try { window.scrollBy({left: 0, top: errDelta, behavior: "instant"}); }
              catch (e) { window.scrollBy(0, errDelta); }
            }
          }
          return;
        }
        var text = j.message || "好了";
        var at = done || (out && out.id) || "";
        var stay = !!j.stay || !!(rc && Array.isArray(rc.unfinished) && rc.unfinished.length > 0);
        var canStayOnPage = !!(j.regions || hasOtherDirtyDrafts(form || btn));
        if (canStayOnPage) {
          if (form && action === "add") resetConfirmedForm(form, "add");
          else if (uploadForm && (!rc || !Array.isArray(rc.unfinished) || rc.unfinished.length === 0)) {
            if (!ctx.fp || uploadFp(uploadForm) === ctx.fp) resetConfirmedForm(uploadForm, "upload");
          }
          setBusy(form, btn, false);
          placeInPlaceNotice(at, code, out, text, stay, j.draft, retryFn, true);
          if (userMovedFocus) {
            if (anchorTop !== null && typeof window !== "undefined" && window.scrollBy && activeNow.getBoundingClientRect) {
              var deltaY = activeNow.getBoundingClientRect().top - anchorTop;
              if (Math.abs(deltaY) > 1) {
                try { window.scrollBy({left: 0, top: deltaY, behavior: "instant"}); }
                catch (e) { window.scrollBy(0, deltaY); }
              }
            }
          } else {
            if (typeof window !== "undefined" && window.scrollTo) {
              try { window.scrollTo({left: sx, top: sy, behavior: "instant"}); }
              catch (e) { window.scrollTo(sx, sy); }
            }
            if (ownedFocus) {
              var focusTarget = (activeBefore && activeBefore !== btn && hasNode(document.body, activeBefore)) ? activeBefore : null;
              if (!focusTarget && form && action === "add" && form.querySelector) {
                focusTarget = form.querySelector("input[name=text]");
              }
              if (focusTarget && focusTarget.focus) {
                try { focusTarget.focus({preventScroll: true}); } catch (e) { focusTarget.focus(); }
              }
            }
          }
          return;
        }
        var keep = {code: codeOf(btn), text: text};
        if (at) keep.at = at;
        if (j.draft) keep.draft = j.draft;
        if (stay) keep.stay = true;
        try { remember(keep); } catch (e) {}
        location.reload();
      }).catch(function(){
        setBusy(form, btn, false);
        fail(out, "网络断了，没成，稍后再试。");
      });
    });
  }
  function fields(form){
    var o = {};
    Array.prototype.forEach.call(form.elements || [], function(el){
      if (!el.name || el.type === "file" || el.type === "submit") return;
      if ((el.type === "radio" || el.type === "checkbox") && !el.checked) return;
      o[el.name] = el.value;
    });
    return o;
  }
  function submitUploadForm(form){
    if (!form || form._opsBusy) return;
    var out = form.querySelector(".out"), btn = form.querySelector("button[type=submit]");
    var body = fields(form);
    var done = (form.getAttribute && form.getAttribute("data-done")) || "";
    var input = form.querySelector("input[type=file]");
    var file = input && input.files && input.files[0];
    var fp = uploadFp(form);
    var pending = form._pending;
    if (pending && pending.fp === fp && pending.row_saved && pending.record_id) {
      if (pending.file_stored && !pending.desk_delivered) {
        post("/api/ops/resend", {record_id: pending.record_id}, out, btn, done,
             {form: form, uploadForm: form, action: "resend", code: pending.code || body.code, fp: fp});
        return;
      }
      if (!pending.file_stored) {
        body.resume_record_id = pending.record_id;
        if (pending.desk_delivered) body.skip_desk = true;
      }
    }
    if (!file) {
      post("/api/ops/upload", body, out, btn, done, {form: form, action: "upload", fp: fp});
      return;
    }
    fresh();
    if (body.paste && body.paste.trim()) { fail(out, "文件和粘贴的文字只能二选一"); return; }
    if (file.size > MAX) { fail(out, "文件超过 10 MB"); return; }
    setBusy(form, btn, true);
    var reader = new FileReader();
    reader.onload = function(){
      var s = String(reader.result || "");
      body.filename = file.name;
      body.content_b64 = s.slice(s.indexOf(",") + 1);
      form._opsBusy = false;
      post("/api/ops/upload", body, out, btn, done, {form: form, action: "upload", fp: fp});
    };
    reader.onerror = function(){
      setBusy(form, btn, false);
      fail(out, "文件没读出来：重新选一次");
    };
    if (out) tell(out, "正在读文件…", "");
    reader.readAsDataURL(file);
  }
  // 行上、页上的按钮：data-out 是没成写在哪，data-done 是成功以后写在哪（不给就和 data-out 一样）。
  function outOf(b){ return byId(b.getAttribute("data-out")); }
  function doneOf(b){ return b.getAttribute("data-done") || b.getAttribute("data-out") || ""; }
  var notesAsk = {
    "": "建「项目要事」表？\n\n建在「搜索指数」表旁边：能看那张表的人就能看这张，不另开权限，群里不会收到通知。",
    "again": "再建一张空的「项目要事」表？\n\n建在「搜索指数」表旁边，之前记的要重记；不另开权限，群里不会收到通知。"
  };
  function bindForm(form){
    if (!form || form._opsBound) return;
    form._opsBound = true;
    snapshotFormBaseline(form);
    form.addEventListener("submit", function(ev){
      ev.preventDefault();
      if (form._opsBusy) return;
      var out = form.querySelector(".out"), btn = form.querySelector("button[type=submit]");
      if (btn && btn._opsBusy) return;
      var action = form.getAttribute("data-ops"), body = fields(form);
      var done = (form.getAttribute("data-done")) || "";
      if (action === "desk_code") {
        var c = codeOf(form) || body.code || "";
        if (c && isProjectDirty(c, form) && !confirm(DIRTY_MSG.desk.replace("{code}", c))) return;
      }
      if (action === "upload") {
        submitUploadForm(form);
        return;
      }
      post("/api/ops/" + action, body, out, btn, done, {form: form, action: action});
    });
  }
  function bindRoot(root){
    if (!root || !root.querySelectorAll) return;
    Array.prototype.forEach.call(root.querySelectorAll("form[data-ops]"), bindForm);
    Array.prototype.forEach.call(root.querySelectorAll("button[data-ops-delete]"), function(b){
      if (b._opsBound) return;
      b._opsBound = true;
      b.addEventListener("click", function(){
        if (b._opsBusy || b.disabled) return;
        if (!confirm(b.getAttribute("data-confirm") || "删掉这一行？")) return;
        post("/api/ops/delete", {record_id: b.getAttribute("data-ops-delete")}, outOf(b), b, doneOf(b), {action: "delete"});
      });
    });
    Array.prototype.forEach.call(root.querySelectorAll("button[data-ops-resend]"), function(b){
      if (b._opsBound) return;
      b._opsBound = true;
      b.addEventListener("click", function(){
        if (b._opsBusy || b.disabled) return;
        post("/api/ops/resend", {record_id: b.getAttribute("data-ops-resend")}, outOf(b), b, doneOf(b), {action: "resend"});
      });
    });
    Array.prototype.forEach.call(root.querySelectorAll("button[data-ops-files-column]"), function(b){
      if (b._opsBound) return;
      b._opsBound = true;
      b.addEventListener("click", function(){
        if (b._opsBusy || b.disabled) return;
        post("/api/ops/files_column", {}, outOf(b), b, doneOf(b), {action: "files_column"});
      });
    });
    Array.prototype.forEach.call(root.querySelectorAll("button[data-notes-create]"), function(b){
      if (b._opsBound) return;
      b._opsBound = true;
      b.addEventListener("click", function(){
        if (b._opsBusy || b.disabled) return;
        var mode = b.getAttribute("data-notes-create") || "";
        if (!confirm(notesAsk[mode] || notesAsk[""])) return;
        post("/api/projects/notes_table", {}, outOf(b), b, "opsSay", {action: "notes_table"});
      });
    });
    Array.prototype.forEach.call(root.querySelectorAll("button[data-ops-draft]"), function(b){
      if (b._opsBound) return;
      b._opsBound = true;
      b.addEventListener("click", function(){
        draftAsk(slotOf(b), b.getAttribute("data-ops-draft"), parseInt(b.getAttribute("data-i") || "0", 10) || 0, false);
      });
    });
    Array.prototype.forEach.call(root.querySelectorAll("form[action=\"/logout\"]"), function(f){
      if (f._opsBound) return;
      f._opsBound = true;
      f.addEventListener("submit", function(ev){
        var codes = dirtyProjectCodes();
        if (codes.length && !confirm(DIRTY_MSG.logout.replace("{codes}", codes.join("、")))) {
          ev.preventDefault();
        }
      });
    });
    Array.prototype.forEach.call(root.querySelectorAll("a[href]"), function(a){
      if (a._opsBound) return;
      a._opsBound = true;
      a.addEventListener("click", function(ev){
        var href = a.getAttribute ? (a.getAttribute("href") || "") : "";
        var tgt = a.getAttribute ? (a.getAttribute("target") || "") : "";
        if (!href || tgt === "_blank") return;
        if (href.indexOf("#p-") === 0 || href.indexOf("#up-") === 0) {
          var dest = href.slice(href.indexOf("#up-") === 0 ? 4 : 3);
          try { dest = decodeURIComponent(dest); } catch (e) {}
          var other = dirtyProjectCodes(dest);
          if (other.length && !confirm(DIRTY_MSG.project.replace("{codes}", other.join("、")).replace("{target}", dest))) {
            ev.preventDefault();
            focusFirstDirty(other[0]);
          }
          return;
        }
        if (href.charAt(0) === "#") return;
        var allDirty = dirtyProjectCodes();
        if (allDirty.length && !confirm(DIRTY_MSG.leave.replace("{codes}", allDirty.join("、")))) {
          ev.preventDefault();
        }
      });
    });
  }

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
      headers: {"X-Panel-Token": token, "X-Ops-Partial": "1", "Content-Type": "application/json"},
      body: JSON.stringify(body)})
    .then(function(r){
      return r.json().catch(function(){ return {}; }).then(function(j){ return {ok: r.ok, status: r.status, j: j || {}}; });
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
  // 存：只交勾上的；要填的格子（指标的截止日、目标，事项、内容）空着就标红、不发。全存上了局部更新对应表；
  // 没全存上的（含 HTTP 200 半成功或 HTTP 400 部分入库回执）：已存的那几行当场拿掉并刷新表格，没存上的留着、后面写原因。
  function draftSave(box, save){
    var slot = box.parentNode;
    if (box._savingInFlight) return;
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
    var code = codeOf(box);
    fresh();
    var others = [box.querySelector("[data-draft-again]"), box.querySelector("[data-draft-close]")];
    function lock(on){
      box._savingInFlight = on;
      save.disabled = on;
      others.forEach(function(b){ if (b) b.disabled = on; });
      if (!slot) return;
      if (on) slot.setAttribute("aria-busy", "true"); else slot.removeAttribute("aria-busy");
    }
    lock(true);
    out.textContent = DRAFT.saving;
    var reqSeq = ++clientReqSeq;
    var keys = lockKeysFor("add_many", code, {items: items}, box);
    enqueueSections(keys, function(){
      return call("/api/ops/add_many", {code: code, items: items})
      .then(function(res){
        box._savingInFlight = false;
        var j = res.j || {};
        if (j.regions) applyRegions(j.regions, box, reqSeq);
        if (res.ok && j.ok) {
          if (j.regions || hasOtherDirtyDrafts(box)) {
            lock(false);
            if (slot) slot.textContent = "";
            placeInPlaceNotice("out-" + code + "-draft", code, null, j.message || "好了", false, null, null, true);
            return;
          }
          // 兼容无局部片段且无旁路草稿时的回退刷新。
          try { remember({code: code, text: j.message || "好了", at: "out-" + code + "-draft"}); } catch (e) {}
          location.reload();
          return;
        }
        lock(false);
        var results = Array.isArray(j.results) ? j.results : [];
        picked.forEach(function(tr, k){
          var r = results[k] || {}, err = tr.querySelector("[data-draft-err]");
          if (r.saved && tr.parentNode) { tr.parentNode.removeChild(tr); return; }
          if (err) err.textContent = r.error || "";
        });
        out.textContent = j.message || j.error || DRAFT.net;
        mark(out, "error");
      }).catch(function(){
        lock(false);
        out.textContent = DRAFT.net;
        mark(out, "error");
      });
    });
  }

  bindRoot(document);
  if (typeof window !== "undefined" && window.addEventListener) {
    window.addEventListener("beforeunload", function(ev){
      if (dirtyProjectCodes().length) {
        ev.preventDefault();
        ev.returnValue = "";
      }
    });
    window.addEventListener("focusin", function(ev){
      var c = codeOf(ev && ev.target);
      if (!c || c === activeCode) return;
      activeCode = c;
      var other = dirtyProjectCodes(c);
      if (other.length && toast && !toast.textContent) {
        toast.textContent = DIRTY_MSG.remind.replace("{codes}", other.join("、"));
        mark(toast, "");
      }
    });
  }
})();
""".replace("__DRAFT_TEXT__", _DRAFT_TEXT)
