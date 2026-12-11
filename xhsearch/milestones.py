"""策略面板上「项目要事」的节点和指标（2026-12-11 加，飞轮更新第 2 步）。**纯函数，不读飞书、不写、不看钟。**

两样东西（页面在 milestones_view.py，数法见 docs/面板.md §二·七「「项目要事」的节点和指标」那一条）：

* 页头「14 天内要到的」（`Result.head`）：在跑项目的节点行（今天到第 14 天）、执行期结束日（流量看板存着的
  `board.periods`，没人写节点行也算）、截止日在这 14 天里的指标，按还剩几天排；过了截止日还没做到的指标再挂 14 天。
* 项目条每个在跑项目下面多一行进度（`Result.progress`）：下个节点、每个指标做到多少、时间过了几成、比时间慢没有。

读的都是这一刻已经在内存里的：「项目要事」表那一份（manual_numbers.Feed.notes_view()，和搜索指数同一趟后台读）、
面板缓存里那份 Overview、流量看板存着的执行期（和「这一期做出来没有」「自己查」同一份）。篇数、爆贴、大爆就是
流量看板这个执行期那几格（`board.build(…, BoardQuery(per_project=True))`，和 period_check._posts 同一个调法）；
置顶是同一批帖子里置顶状态「置顶成功」的篇数。

几条口径（第 2 步定，回看再调）：

* 项目代号和表一样认（period_check.project_code）。同一个代号几张表时，按「当前那张」的执行期数（`current_table`）。
* 「没设执行期」怎么办只在 `period_problem` 一处定：算不了就写一句，不写 0。
* 表没建、没接登记表、第一趟还没读完 = `OFF`：页面一个字不多。读挂了（被删了、位置那一格读不懂、缺列、这一趟
  没读成）= `ERROR`，页面只多一句灰字。建好了一行没填 = `EMPTY`，也只多一句灰字。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from fractions import Fraction
from typing import Any, Optional, Union

from . import board, period_check
from . import project_notes as pn
from .config import Settings

OFF, ERROR, EMPTY, READY = "off", "error", "empty", "ready"

# 页头列多少天内要到的（今天和第 14 天都算）；还剩几天以内标红；过了截止日还没做到的指标再挂几天。
DAYS = pn.UPCOMING_DAYS
RED_DAYS = 3
OVERDUE_DAYS = 14

NODE, PERIOD_END, METRIC = "node", "period_end", "metric"
_KIND_ORDER = {NODE: 0, PERIOD_END: 1, METRIC: 2}

# 系统自己数的四种（project_notes.AUTO_METRICS 归到的名字）。
POSTS, HOT, SUPER, PINNED = "篇数", "爆贴", "大爆", "置顶"

# 进度算不了的那一句（`period_problem`）。
NO_PERIOD = "没设执行期，进度算不了"
NO_START = "执行期没填开始日期，进度算不了"
NOT_READ = "执行期还没读到，进度算不了"

Number = Union[int, float]


@dataclass(frozen=True)
class Metric:
    """一个指标（同名的只留表里最后一行）。`key` 是系统自己数的那一种（POSTS / HOT / SUPER / PINNED），
    空 = 自己核（名字不是那几种，或者目标读不出数：没有线就没法自动数）。`target` 是目标读出来的线
    （范围取下限，见 project_notes.parse_target；读不出数是 None），`target_text` 是人写的原话（页面上照它显示）。
    `counted` = 系统数了（自己数的那几种，而且执行期算得了）；`actual` 是数出来的（表里缺列、
    读表失败是 None，写待核实）。`share` 是从执行期开始到这个截止日，时间过了几成（截在 0～1，算不出是 None）。"""

    name: str
    key: str
    day: date
    target: Optional[Number]
    row: int
    link: str = ""
    counted: bool = False
    actual: Optional[int] = None
    share: Optional[Fraction] = None
    slow: bool = False
    target_text: str = ""

    @property
    def reached(self) -> bool:
        return self.counted and self.actual is not None and self.actual >= self.target

    @property
    def missed(self) -> bool:
        """系统数了、数得出来、还没做到。"""
        return self.counted and self.actual is not None and self.actual < self.target


@dataclass(frozen=True)
class Item:
    """页头「14 天内要到的」一条。`days` 是还剩几天（今天是 0，过了截止日是负数）。
    `text` / `link` 是表里那一行的内容和链接（没转义；执行期结束没有）；`table_label` 只在同一个代号面板上
    有几张表时写（执行期结束是哪一张）。`self_check` = 过了截止日、系统数不了的指标（写「自己核」，不标红）。"""

    code: str
    day: date
    kind: str
    days: int
    red: bool = False
    text: str = ""
    link: str = ""
    table_label: str = ""
    metric: Optional[Metric] = None
    self_check: bool = False
    order: tuple = ()


@dataclass(frozen=True)
class Progress:
    """项目条上一个代号的进度那一行。`table_id` / `label` 是按哪张表的执行期数的（同一个代号几张表时是
    当前那张，不一定是这一行项目条那张）。`problem` 非空 = 进度算不了（那一句），这时不摆数。
    `share` 是这一行写的「时间过了几成」（截截止日最近的那个系统数的指标；没有就是执行期从头到尾）。"""

    code: str
    table_id: str
    label: str
    period: Optional[board.Period]
    problem: str = ""
    next: Optional[Item] = None
    metrics: tuple = ()
    share: Optional[Fraction] = None

    @property
    def slow(self) -> bool:
        return any(m.slow for m in self.metrics)


@dataclass
class Result:
    """整页要的：状态、页头那几条（排好了）、项目条上哪一行下面摆哪一份进度（{项目条那一行的 table_id: Progress}）。

    第 3 步（direction_notes：方向、知识、发现）接着用的三样，只有 READY 有：`notes` 是表里读得懂的行
    （project_notes.Note，表里的先后）；`codes` 是面板上没停用的表的代号（面板顺序）；`placed` 是项目条上每个代号
    那一行摆在哪：{代号: 项目条那一行的 table_id}（和进度那一行同一个位置，见 `_placed`）。"""

    state: str
    today: Optional[date] = None
    head: list = field(default_factory=list)
    progress: dict = field(default_factory=dict)
    notes: tuple = ()
    codes: list = field(default_factory=list)
    placed: dict = field(default_factory=dict)


# ---------- 几个小判断 ----------


def period_problem(period: Optional[board.Period], read: bool = True) -> str:
    """进度算不算得了：算得了是空串，算不了是页面上那一句（不写 0）。**「没设执行期」怎么算只在这里定**
    （流量看板那边「没设执行期」的意思可能会改，要跟着改的只有这一处）。`read` 为假 = 执行期那一格还没读到。"""
    if not read:
        return NOT_READ
    if period is None or not period.is_set:
        return NO_PERIOD
    if board.parse_day(period.start) is None:
        return NO_START
    return ""


def current_table(code: str, tables, periods: dict, today: date) -> Optional[tuple]:
    """同一个代号几张表时按哪一张的执行期数：(table_id, 项目名)。已经开始了的表里开始得最晚的那张；
    都还没开始的，开始得最早的那张；都没设执行期的，面板上第一张。这个代号面板上一张表都没有 = None。
    （执行期结束了、下一张已经开始的老表，就这样让给了下一张：和「这一期做出来没有」的 superseded 一个意思。）"""
    mine = [(t, label) for t, label in tables if period_check.project_code(label) == code]
    if not mine:
        return None
    dated = []
    for index, (table_id, label) in enumerate(mine):
        period = periods.get(table_id)
        if period is not None and period.is_set:
            dated.append((board.parse_day(period.start), index, table_id, label))
    started = [d for d in dated if d[0] is None or d[0] <= today]
    if started:
        best = max(started, key=lambda d: (d[0] or date.min, d[1]))
    elif dated:
        best = min(dated, key=lambda d: (d[0], d[1]))
    else:
        return mine[0]
    return best[2], best[3]


def safe_link(url: Any) -> str:
    """只放行 http(s)，别的（`javascript:` 之类）一律当没有。"""
    url = str(url or "").strip()
    return url if url.lower().startswith(("http://", "https://")) else ""


def counts(overview: Any, settings: Optional[Settings], table_ids, periods: dict, now_ms: int) -> dict:
    """流量看板这个执行期那几格：{table_id: {篇数, 爆贴, 大爆, 置顶: 数或 None}}。

    就是 `board.build(overview, settings, BoardQuery(per_project=True), periods=…)` 那一列（表都点名，一篇都没有的
    也有一列，格子里的数不变）：篇数 = 「这段时间发的帖子」那一格；爆贴 = 「爆贴」+「大爆」两格（一篇只算一档，
    和块②的爆帖一样）；大爆 = 「大爆」那一格；置顶 = 同一批帖子里置顶状态是「置顶成功」的篇数。
    表里缺那一列、读表失败 = None（待核实）。"""
    if overview is None or not table_ids:
        return {}
    settings = settings or Settings()
    query = board.BoardQuery(per_project=True, tables=tuple(table_ids))
    built = board.build(overview, settings, query, now_ms=now_ms, periods=periods)
    pins = {p.table_id: not p.error and bool(getattr(p, "report_pin_available", True))
            for p in getattr(overview, "projects", None) or ()}
    ok = settings.pin_status.pinned_ok
    out: dict = {}
    for col in built.columns:
        def cell(cat: str) -> Optional[int]:
            found = col.cells.get(cat)
            return None if found is None else found.count
        hot, top = cell(board.CAT_HOT), cell(board.CAT_SUPER)
        out[col.table_id] = {
            POSTS: cell(board.CAT_ALL),
            HOT: None if hot is None or top is None else hot + top,
            SUPER: top,
            PINNED: (sum(p.pin_status == ok for p in col.posts)
                     if pins.get(col.table_id) and not col.error else None),
        }
    return out


def state_of(snapshot: Any) -> str:
    """表那一份（NotesSnapshot）→ OFF / ERROR / READY（READY 里一行没填的，`build` 再分出 EMPTY）。
    第一趟就没读成的，只有知道表在哪（点过建表按钮）才算 ERROR，不然不知道表建没建，当 OFF。"""
    if snapshot is None:
        return OFF
    state = str(getattr(snapshot, "state", "") or "loading")
    if state == "error":
        return ERROR if getattr(snapshot, "location", None) else OFF
    if state in ("broken", "deleted"):
        return ERROR
    if state != "ready":
        return OFF
    if getattr(snapshot, "error", "") or getattr(snapshot, "missing", ()):
        return ERROR
    return READY


# ---------- 整页 ----------


def build(snapshot: Any, overview: Any, settings: Optional[Settings], strip, periods: Optional[dict], *,
          now_ms: int) -> Result:
    """页头那几条 + 项目条上的进度。**纯函数**。

    * snapshot：manual_numbers.Feed.notes_view() 那一份；None = 没接登记表。
    * overview：面板缓存里那份 summary.Overview（面板上的表、读回来的行）。
    * strip：策略面板的项目条（strategy.Board.projects；有 table_id、label 的都行）。进度只摆在它上面。
    * periods：流量看板存着的各项目执行期 {table_id: board.Period}；None = 那一格还没读到。
    * now_ms：此刻（毫秒），今天按北京时间算。"""
    state = state_of(snapshot)
    if state != READY:
        return Result(state=state)
    today = period_check.beijing_today(now_ms)
    tables = [(p.table_id, p.label) for p in getattr(overview, "projects", None) or ()]
    labels = [label for _, label in tables]
    closed = list(getattr(overview, "disabled_tables", None) or [])
    found = pn.sheet(getattr(snapshot, "rows", ()) or (), labels, today, closed=closed)
    if found.rows == found.blank:
        return Result(state=EMPTY, today=today)
    notes = found.notes
    read = periods is not None
    periods = periods or {}
    codes = list(period_check.codes_of(labels))
    current = {code: current_table(code, tables, periods, today) for code in codes}
    wanted = [c[0] for c in current.values() if c is not None]
    numbers = counts(overview, settings, wanted, periods, now_ms) if read else {}
    result = Result(state=READY, today=today)
    order = {code: i for i, code in enumerate(codes)}
    per_code: dict = {}
    for code in codes:
        chosen = current[code]
        period = periods.get(chosen[0]) if chosen else None
        problem = period_problem(period, read)
        per_code[code] = (chosen, period, problem,
                          _metrics(notes, code, today, period, problem,
                                   numbers.get(chosen[0], {}) if chosen else {}))
    result.head = _head(notes, codes, order, tables, periods, per_code, today)
    result.placed = _placed(codes, strip, per_code)
    result.progress = _progress(notes, codes, result.placed, per_code, today)
    result.notes, result.codes = notes, codes
    return result


def _metrics(notes, code: str, today: date, period: Optional[board.Period], problem: str,
             numbers: dict) -> list:
    """这个代号的指标（同名取最后一行，按截止日排），系统自己数的那几种带上实际数、时间过了几成、比时间慢没有。"""
    start = end = None
    if not problem:
        start, end = board.parse_day(period.start), board.parse_day(period.end)
    out = []
    for note in pn.latest_metrics(notes, code):
        # 目标读不出数（「进入搜索前三」）：没有线，和名字不认识的一样走「自己核」。
        key = pn.auto_metric(note.text) if note.target is not None else ""
        counted = bool(key) and not problem
        actual = numbers.get(key) if counted else None
        share = None
        if not problem:
            # 截止日不晚于执行期开始（这一段算不出来）就用执行期结束那天。
            share = pn.time_share(today, start, note.day if note.day > start else end)
        slow = counted and actual is not None and share is not None and pn.behind(actual, note.target, share)
        out.append(Metric(name=note.text, key=key, day=note.day, target=note.target, row=note.row,
                          link=safe_link(note.link), counted=counted, actual=actual, share=share, slow=slow,
                          target_text=note.target_text))
    return out


def _head(notes, codes: list, order: dict, tables: list, periods: dict, per_code: dict, today: date) -> list:
    """页头那几条，按还剩几天排（过了截止日的在最前）；同一天按面板上的项目顺序、节点 → 执行期结束 → 指标。"""
    items = []
    for code in codes:
        for note in pn.upcoming(notes, code, today, DAYS):
            days = (note.day - today).days
            items.append(Item(code=code, day=note.day, kind=NODE, days=days, red=days <= RED_DAYS,
                              text=note.text, link=safe_link(note.link),
                              order=(days, order[code], _KIND_ORDER[NODE], note.row)))
        for metric in per_code[code][3]:
            days = (metric.day - today).days
            if days > DAYS or days < -OVERDUE_DAYS:
                continue
            if days >= 0:
                red, self_check = days <= RED_DAYS and not metric.reached, False
            elif metric.reached:
                continue                                # 过了截止日、已经做到了：不再提
            else:
                red, self_check = metric.missed, not metric.missed
            items.append(Item(code=code, day=metric.day, kind=METRIC, days=days, red=red, text=metric.name,
                              link=metric.link, metric=metric, self_check=self_check,
                              order=(days, order[code], _KIND_ORDER[METRIC], metric.row)))
    by_code: dict = {}
    for table_id, label in tables:
        by_code.setdefault(period_check.project_code(label), []).append(label)
    for index, (table_id, label) in enumerate(tables):
        code = period_check.project_code(label)
        period = periods.get(table_id)
        end = board.parse_day(period.end) if period is not None else None
        if not code or code not in order or end is None or not 0 <= (end - today).days <= DAYS:
            continue
        days = (end - today).days
        items.append(Item(code=code, day=end, kind=PERIOD_END, days=days, red=days <= RED_DAYS,
                          table_label=label if len(by_code.get(code, ())) > 1 else "",
                          order=(days, order[code], _KIND_ORDER[PERIOD_END], index)))
    return sorted(items, key=lambda item: item.order)


def _next(notes, code: str, today: date, period: Optional[board.Period]) -> Optional[Item]:
    """下个节点：今天和今天以后最近的一个节点行，或者执行期结束那天，哪个先到用哪个（同一天节点在前）。"""
    found = []
    for note in pn.of(notes, code, (pn.NODE,)):
        if note.day >= today:
            days = (note.day - today).days
            found.append(Item(code=code, day=note.day, kind=NODE, days=days, red=days <= RED_DAYS,
                              text=note.text, link=safe_link(note.link), order=(note.day, 0, note.row)))
    end = board.parse_day(period.end) if period is not None else None
    if end is not None and end >= today:
        days = (end - today).days
        found.append(Item(code=code, day=end, kind=PERIOD_END, days=days, red=days <= RED_DAYS,
                          order=(end, 1, 0)))
    return min(found, key=lambda item: item.order) if found else None


def _placed(codes: list, strip, per_code: dict) -> dict:
    """项目条上每个代号那一行摆在哪：{代号: 项目条那一行的 table_id}。一个代号只摆一处：当前那张表那一行下面；
    当前那张不在项目条上（比如新开的表还没发帖），摆在这个代号在项目条上的第一行下面。项目条上没有这个代号的不在里面。
    进度那一行（第 2 步）和「方向 N 天前 · 知识 N 天前」（第 3 步）都摆在这里。"""
    rows = period_check.pairs(strip)
    out: dict = {}
    for code in codes:
        chosen = per_code[code][0]
        mine = [table_id for table_id, label in rows if period_check.project_code(label) == code]
        if chosen is not None and mine:
            out[code] = chosen[0] if chosen[0] in mine else mine[0]
    return out


def _progress(notes, codes: list, placed: dict, per_code: dict, today: date) -> dict:
    """项目条上的进度：{项目条那一行的 table_id: Progress}，摆在 `_placed` 定的那一行下面（不是当前那张表那一行时，
    页面上写明是哪张表的）。这个代号在「项目要事」表里一行都没有的，不摆。"""
    out: dict = {}
    for code in codes:
        if not pn.of(notes, code) or code not in placed:
            continue
        chosen, period, problem, metrics = per_code[code]
        where = placed[code]
        shown = tuple(m for m in metrics if (m.day - today).days >= -OVERDUE_DAYS)
        share = None
        if not problem:
            auto = [m for m in shown if m.key]
            if auto:
                ahead = [m for m in auto if m.day >= today]
                share = (ahead[0] if ahead else auto[-1]).share
            else:
                share = pn.time_share(today, board.parse_day(period.start), board.parse_day(period.end))
        out[where] = Progress(code=code, table_id=chosen[0], label=chosen[1], period=period, problem=problem,
                              next=_next(notes, code, today, period), metrics=shown, share=share)
    return out


# ---------- /api/strategy ----------


def _metric_json(metric: Metric) -> dict:
    # target 是算进度的那条线（读不出数是 null），target_text 是人写的原话（12-11 晚加）。
    return {"name": metric.name, "auto": metric.key, "date": metric.day.isoformat(), "target": metric.target,
            "target_text": metric.target_text, "actual": metric.actual, "counted": metric.counted,
            "time_tenths": pn.tenths(metric.share) if metric.share is not None else None,
            "slow": metric.slow, "link": metric.link}


def _item_json(item: Item) -> dict:
    return {"code": item.code, "date": item.day.isoformat(), "kind": item.kind, "days_left": item.days,
            "red": item.red, "text": item.text, "link": item.link, "table_label": item.table_label,
            "self_check": item.self_check,
            "metric": _metric_json(item.metric) if item.metric is not None else None}


def head_json(result: Optional[Result], failed: bool = False) -> Optional[dict]:
    """/api/strategy 的 `notes_head`：表没建（OFF）是 None，调用方就不加这个键。`state` 是 ready / empty / error /
    failed（算不出来）；`items` 就是页头那几条（只有 ready 有）。"""
    if failed:
        return {"state": "failed", "days": DAYS, "items": []}
    if result is None or result.state == OFF:
        return None
    return {"state": result.state, "days": DAYS, "items": [_item_json(i) for i in result.head]}


def progress_json(progress: Optional[Progress]) -> Optional[dict]:
    """/api/strategy 每个项目的 `progress`：这一行下面没摆进度是 None。"""
    if progress is None:
        return None
    period = progress.period
    return {"code": progress.code, "table_id": progress.table_id, "label": progress.label,
            "period": period.as_json() if period is not None and period.is_set else None,
            "problem": progress.problem,
            "next": _item_json(progress.next) if progress.next is not None else None,
            "metrics": [_metric_json(m) for m in progress.metrics],
            "time_tenths": pn.tenths(progress.share) if progress.share is not None else None,
            "slow": progress.slow}
