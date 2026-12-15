"""策略面板上「项目要事」的方向、知识、发现（2026-12-11 加，飞轮更新第 3 步）。**纯函数，不读飞书、不写、不看钟。**

四处（页面在 direction_notes_view.py，口径见 docs/面板.md §二·七「「项目要事」的方向、知识、发现」那一条）：

* 项目条：每个在跑项目「方向 N 天前 · 知识 N 天前」（`Fresh`）。方向超过 7 天、知识超过 30 天没有新行、
  从没写过的，标红（`stale`；正好 7 天、30 天不算）。
* 块④：每个项目上面摆最近一条方向的原文和日子，再加上一条（`Steer`）。块④里的方向值在最近那条方向原文里
  一字不差地出现的，标「本周定的」（`picked`，不猜近似的）。块④下面折起来「最近 14 天的发现和知识」（`recent`）。
* 清单③「评论区要动的」标题下面、「复制小结」里：每个写过方向的项目一句本周方向（`Steer`，超过 7 天的写几天前）。

读的就是第 2 步 milestones.build 那一份（同一次解析、同一个「今天」、同几种状态）：表没建、空着、读挂了，
这一步一个字都不多（空着、读挂了的那句灰字第 2 步已经写了）。哪几个代号：面板上没停用的表的代号
（milestones.Result.codes，和页头「14 天内要到的」一样）；项目条那一行只给项目条上有的代号。
日期在今天以后的方向、知识、发现不算（还没到那天；和 project_notes.recent 一样）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Optional

from . import board, milestones as ms
from . import period_check
from . import project_notes as pn

READY = ms.READY
# 块④下面那个折叠：最近几天（今天和正好第 14 天前都算），最多列几条（多的写「还有 N 条」）。
RECENT_DAYS = pn.RECENT_DAYS
RECENT_MAX = 10
RECENT_KINDS = (pn.FINDING, pn.KNOWLEDGE)


# 「内容」在策略页上的显示上限：运营面板上线后这一格只放一句话，但飞书表还能直接改，有人贴整篇纪要进来时不把策略页撑爆
# （块④上面的方向、清单③、发现 / 知识折叠、复制小结各出现一遍）。/api/strategy 里还是全文。
BRIEF_MAX = 60
TITLE_MAX = 300


def brief(text: Any) -> str:
    """策略页上摆的那一句：第一行非空的那一行，空白并成一个空格，超过 60 字截断加「…」。全空是空串。"""
    for line in str(text or "").splitlines():
        line = " ".join(line.split())
        if line:
            return line if len(line) <= BRIEF_MAX else line[:BRIEF_MAX] + "…"
    return ""


def whole(text: Any, limit: int = TITLE_MAX) -> str:
    """全文（几行并成一行，空白并成一个空格），超过 `limit` 字截断加「…」。默认 300 字：鼠标停在那一句上看的
    （页面放进 title）；「复制小结」那句是纯文本、没有 title，就用它截到 60 字（BRIEF_MAX）。"""
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


def stale(days: Optional[int], kind: str) -> bool:
    """这一类最近一行是 `days` 天前：从没写过（None），或者超过线（方向 7 天、知识 30 天，正好那天不算），页面标红。"""
    return days is None or days > pn.STALE_DAYS[kind]


def picked(value: Any, text: str) -> bool:
    """块④里的一个方向值，算不算「本周定的」：值去掉前后空白以后，在最近那条方向页面上摆的那一句（`brief`：第一行、
    截到 60 字；不拿全文，贴了整篇纪要也不会把一堆方向都标上）里原样出现（一字不差，大小写、全角半角不一样就不算）。
    空的、方向空着那一行（「（空）」）不算。不猜近似的。"""
    value = str(value or "").strip()
    return bool(value) and value != board.BLANK_DIRECTION and value in brief(text)


@dataclass(frozen=True)
class Fresh:
    """一个代号的方向、知识各是几天前写的（今天写的是 0；从没写过是 None）。"""

    code: str
    direction: Optional[int]
    knowledge: Optional[int]

    @property
    def direction_stale(self) -> bool:
        return stale(self.direction, pn.DIRECTION)

    @property
    def knowledge_stale(self) -> bool:
        return stale(self.knowledge, pn.KNOWLEDGE)


@dataclass(frozen=True)
class Steer:
    """一个代号最近一条方向（`latest`）和它上一条（`previous`，没有是 None）；`days` 是最近那条几天前写的。
    按日期排，同一天后写的算新（project_notes.directions）。"""

    code: str
    latest: pn.Note
    previous: Optional[pn.Note]
    days: int

    @property
    def stale(self) -> bool:
        return stale(self.days, pn.DIRECTION)

    def picked(self, value: Any) -> bool:
        return picked(value, self.latest.text)


@dataclass
class Result:
    """整页要的。`ages`：每个代号的 Fresh（面板顺序）；`placed`：项目条上每个代号那一行摆在哪
    （{代号: 项目条那一行的 table_id}，和第 2 步进度那一行同一个位置）；`steer`：写过方向的代号的 Steer
    （面板顺序）；`recent`：最近 14 天的发现和知识，新的在前（全部，页面只列前 RECENT_MAX 条）。"""

    state: str
    today: Optional[date] = None
    codes: list = field(default_factory=list)
    ages: dict = field(default_factory=dict)
    placed: dict = field(default_factory=dict)
    steer: dict = field(default_factory=dict)
    recent: list = field(default_factory=list)


def build(found: Optional["ms.Result"]) -> Optional[Result]:
    """milestones.build 那一份 → 这一步要的。**纯函数**。None（没接登记表、第 2 步没算出来）还是 None；
    不是 READY 的（表没建、空着、读挂了）只带状态，别的都空着。"""
    if found is None:
        return None
    if found.state != READY:
        return Result(state=found.state, today=found.today)
    today = found.today
    past = tuple(n for n in found.notes if n.kind in pn.LOGGED and n.day <= today)
    result = Result(state=READY, today=today, codes=list(found.codes), placed=dict(found.placed))
    for code in found.codes:
        result.ages[code] = Fresh(code, pn.days_since(past, code, pn.DIRECTION, today),
                                  pn.days_since(past, code, pn.KNOWLEDGE, today))
        latest, previous = pn.directions(past, code)
        if latest is not None:
            result.steer[code] = Steer(code, latest, previous, (today - latest.day).days)
    rows = [n for code in found.codes for n in pn.recent(past, code, today, RECENT_DAYS, RECENT_KINDS)]
    result.recent = sorted(rows, key=lambda n: (n.day, n.row), reverse=True)
    return result


# ---------- /api/strategy ----------


def _note_json(note: Optional[pn.Note]) -> Optional[dict]:
    if note is None:
        return None
    return {"date": note.day.isoformat(), "text": note.text, "link": ms.safe_link(note.link)}


def directions_json(result: Optional[Result]) -> list:
    """/api/strategy 的 `notes_directions`：每个代号一条（面板顺序）——最近一条方向和上一条（没写过是 null）、
    方向和知识各是几天前（没写过是 null）、标不标红。不是 READY 的是 []。"""
    if result is None or result.state != READY:
        return []
    out = []
    for code in result.codes:
        fresh, steer = result.ages[code], result.steer.get(code)
        out.append({"code": code,
                    "direction": _note_json(steer.latest if steer else None),
                    "previous": _note_json(steer.previous if steer else None),
                    "direction_days": fresh.direction, "direction_stale": fresh.direction_stale,
                    "knowledge_days": fresh.knowledge, "knowledge_stale": fresh.knowledge_stale})
    return out


def recent_json(result: Optional[Result]) -> dict:
    """/api/strategy 的 `notes_recent`：最近 14 天的发现和知识，新的在前，全部（页面只列 10 条）。不是 READY 的没有条目。"""
    items = []
    if result is not None and result.state == READY:
        items = [{"date": n.day.isoformat(), "code": n.code, "kind": n.kind, "text": n.text,
                  "link": ms.safe_link(n.link)} for n in result.recent]
    return {"days": RECENT_DAYS, "items": items}


# ---------- 监控面板：核对负面评论时的项目背景（2026-12-15 加） ----------

MONITOR_CONTEXT_MAX = 80
MONITOR_CONTEXT_PREFIX = "项目背景（核对负面用）"


def monitor_brief(text: Any) -> str:
    """监控面板提示条上摆的那一句：第一行非空文字、空白并成一个空格，超过 80 字截断加「…」。全空是空串。"""
    for line in str(text or "").splitlines():
        line = " ".join(line.split())
        if line:
            return line if len(line) <= MONITOR_CONTEXT_MAX else line[:MONITOR_CONTEXT_MAX] + "…"
    return ""


@dataclass(frozen=True)
class MonitorNote:
    date: str
    brief: str
    full: str


@dataclass(frozen=True)
class MonitorContext:
    direction: Optional[MonitorNote] = None
    knowledge: Optional[MonitorNote] = None

    @property
    def text(self) -> str:
        parts = [MONITOR_CONTEXT_PREFIX]
        if self.direction is not None:
            parts.append(f"方向（{self.direction.date}）：{self.direction.brief}")
        if self.knowledge is not None:
            parts.append(f"知识（{self.knowledge.date}）：{self.knowledge.brief}")
        return " · ".join(parts)

    def title(self) -> str:
        parts = []
        if self.direction is not None:
            parts.append(f"方向（{self.direction.date}）：{self.direction.full}")
        if self.knowledge is not None:
            parts.append(f"知识（{self.knowledge.date}）：{self.knowledge.full}")
        return "；".join(parts)


def _monitor_note(note: pn.Note) -> MonitorNote:
    return MonitorNote(date=period_check.mmdd(note.day), brief=monitor_brief(note.text),
                       full=str(note.text or "").strip())


def monitor_context(snapshot: Any, labels: list, now_ms: int, closed=()) -> dict:
    """「项目要事」内存快照 → {项目名: MonitorContext}（每个项目最新一条方向与最新一条知识，未来日期不算）。
    表没建、读失败、空表、没有可用行都安静回 {}；不抛、不读飞书。"""
    try:
        if snapshot is None or getattr(snapshot, "state", "") != READY:
            return {}
        if getattr(snapshot, "missing", ()):
            return {}
        rows = getattr(snapshot, "rows", None) or ()
        if not rows:
            return {}
        today = period_check.beijing_today(now_ms)
        found = pn.sheet(rows, labels, today, closed=closed)
        past = [n for n in found.notes
                if n.day <= today and n.kind in (pn.DIRECTION, pn.KNOWLEDGE)]
        if not past:
            return {}
        latest: dict = {}
        for note in past:
            key = (note.code, note.kind)
            if key not in latest or (note.day, note.row) > (latest[key].day, latest[key].row):
                latest[key] = note
        out: dict = {}
        for code, names in period_check.codes_of(labels).items():
            direction = latest.get((code, pn.DIRECTION))
            knowledge = latest.get((code, pn.KNOWLEDGE))
            if direction is None and knowledge is None:
                continue
            ctx = MonitorContext(
                direction=_monitor_note(direction) if direction is not None else None,
                knowledge=_monitor_note(knowledge) if knowledge is not None else None)
            for label in names:
                out[label] = ctx
        return out
    except Exception:  # noqa: BLE001 — 监控面板读不到项目背景时安静退化为空
        return {}
