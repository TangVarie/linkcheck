"""一张表里的「投流记录」（2026-12 策略面板改版第 4 步 4a）。

**纯函数：不读飞书、不写任何东西、不看钟**（此刻由调用方给）。面板读表那一趟（`panel._collect_one`）把这几列
顺带读回来（表里有才请求，不多发请求），读回来的格子交给 `build`，结果（`BoostLog`）挂在项目快照上
（`summary.ProjectSnapshot.boosts`）。策略面板块①「近 3 天有没有冒头的帖？」的那半句和投流记录卡、块②「这一期做出来
没有」卡片上的「投流记录 k 次」、`/api/strategy` 都从那里拿；之后块③「爆帖之后」判「分不开」也用这一份。巡查不读不写这几列。

**一条投流记录 = 一行 × 一个日子。** 三个来源，都只读：

1. 「开投时间」（G-26 投流列，`schema.BOOST_COLUMNS`，日期列）：有值就是一条，日子 = 那一刻在显示时区（`Display`）
   是哪天。同一行的「投流结果」「投流平台」（单选）带在这一条上。
2. 「维护时间」（老的投流维护三列，`schema.MAINTENANCE_COLUMNS`，类型不固定：可能是日期列，也可能是文字 / 多选）：
   日期列的值、文字里认得出的日子，各是一条。
3. 「维护情况」（同上，运营写法是「月/日🍟」，例「9/16🍟」）：认得出带 🍟 的「月/日」就是一条，一格里几个各算一条。

🍟 的认法照 truth-vault 已有的那一份（`scripts/_common.py` 的 `PAID_DATED_RE` / `PAID_MARKER_LIKE_RE` /
`paid_cell_elements`，D-133：按元素精确匹配，不按子串；正反例见那边的 `scripts/check_paid_boost.py`）：

* 一格先拆成元素：多选每个选项一个；富文本（列表里是 `{text}` 分段）拼成一个；单个字符串 / 数一个；空的不要。
  元素再按顿号、逗号、分号、空白拆开（一格里写了几个日子），「9/16 🍟」这种 🍟 前面带空格的先并上。
* 「维护情况」里一段整个是「月/日🍟」（月、日一两位数字，「08/27🍟」也认）才算一条；日历上没有的（「2/30🍟」）认不出。
  不是这个样子、又沾着 🍟 / 投流 / 薯条 / 关注后续流量的（「准备投流」「不投流」「已投流，等回收数据」「Sep15🍟」、
  贴进来的评论里带 🍟 的）不算，记一格认不出；别的值（「关注」「✅」「控评&置顶」）跟投流无关，不算也不记。
* 「开投时间」「维护时间」里：数是毫秒时间戳（飞书的日期列）；文字认「2026/10/9」「2026-10-9」「2026.10.9」
  「2026年10月9日」（有年）和「10月13日」「10/26」「9/16🍟」（没年）；「14:30」这种只有钟点的一段跳过；别的写法记一格认不出。

**只有「月/日」、没有年**（`resolve_year`）：年份取「离这一行发布时间最近、且不早于发布日前 7 天」的那一年（帖子发出去
之前不会投流）：12 月 20 日发的帖写「1/3🍟」是下一年 1 月 3 日，写「12/15🍟」是同一年。发布时间也没有的，取离今天最近、
又不在今天以后的那一年。

**日子在今天以后的不算**（还没到；没年的按上面推出来在以后的也一样），记一格认不出，和 truth-vault 把
`date_in_future` 放进隔离一个意思。

**同一行同一天只算一条**（去重键：record_id + 日子），几个来源都认出来时来源记第一个（按上面 1、2、3 的顺序）。
认不出的值不算、也不报错，只数「有字但认不出」的格子有几格（`BoostLog.unreadable`，卡片上灰字一句）。「开投时间」
「维护情况」「维护时间」三列表里一列都没有 → `columns_missing`（页面上说「表里没有投流列」，不说「没有投流记录」）。

只 import config、feishu（tests/test_boosts.py 按语法树查）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from typing import Any, Callable, Iterable, Optional

from . import feishu
from .config import Settings

# 列名（schema.BOOST_COLUMNS、schema.MAINTENANCE_COLUMNS 里定的那几列，逐字一样；tests/test_boosts.py 核着）。
START = "开投时间"          # G-26 投流列，日期
RESULT = "投流结果"         # G-26 投流列，单选
PLATFORM = "投流平台"       # G-26 投流列，单选
OPS_TIME = "维护时间"       # 投流维护三列，类型不固定
OPS_MARK = "维护情况"       # 投流维护三列，「月/日🍟」
# 记录从这三列来，顺序 = 同一行同一天几个来源都有时记哪一个。
SOURCES = (START, OPS_TIME, OPS_MARK)
# 面板读表那一趟要请求的列（表里有的才请求）。
COLUMNS = (START, RESULT, PLATFORM, OPS_TIME, OPS_MARK)
# 「投流结果」里这个选项算「没投上」。
NOT_PLACED = "没投上"
# 「近 30 天」（含今天）；卡片上最多列几条。
RECENT_DAYS = 30
SHOWN = 5
# 没年的「月/日」不早于发布日前几天。
BEFORE_PUBLISH_DAYS = 7

# 元素之间的分隔：顿号、逗号、分号、空白。
_SEP = re.compile(r"[、，,;；\s]+")
# 「9/16 🍟」：🍟 前面的空格并掉（TV 的正则是「/ *🍟」）。
_FRIES_GAP = re.compile(r"[ \t]+(?=🍟)")
# 「维护情况」里算一条的样子（TV PAID_DATED_RE，空格已经并掉）。
_DATED = re.compile(r"([0-9]{1,2})/([0-9]{1,2})🍟")
# 像投流标记、又不是上面那个样子 → 认不出（TV PAID_MARKER_LIKE_RE）。
_MARKER_LIKE = re.compile(r"🍟|投流|薯条|关注后续流量")
# 日期写法（「开投时间」「维护时间」；TV tv_parse_ops_date 那几样，加一个「2026年10月9日」）。
_FULL = (re.compile(r"([0-9]{4})[/.-]([0-9]{1,2})[/.-]([0-9]{1,2})"),
         re.compile(r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日?"))
_NO_YEAR = (_DATED,
            re.compile(r"([0-9]{1,2})月([0-9]{1,2})日?"),
            re.compile(r"([0-9]{1,2})/([0-9]{1,2})"))
# 只有钟点的一段（「2026/10/9 14:30」后半截）：没有日子，跳过。
_CLOCK = re.compile(r"[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?")


def mmdd(day: date) -> str:
    """「12-05」：页面、句子、JSON 都这么写（和 period_check.mmdd 一样）。"""
    return f"{day.month:02d}-{day.day:02d}"


@dataclass(frozen=True)
class Record:
    """一条投流记录：哪一行、哪天、从哪一列认出来的；「开投时间」那一条带上同一行的平台、结果（空着 = 空串）。"""

    record_id: str
    day: date
    source: str
    platform: str = ""
    result: str = ""


@dataclass(frozen=True)
class BoostLog:
    """一个项目（一张表）的投流记录。records 按日子排（同一天按 record_id）；today 是算的那一刻在显示时区的今天
    （「近 30 天」从它往回数）。unreadable = 写了字但认不出日子的格子数；columns_missing = 三列一列都没有。"""

    today: date
    records: tuple = ()
    unreadable: int = 0
    columns_missing: bool = False

    @property
    def last_day(self) -> Optional[date]:
        """最近一次的日子；一条都没有 = None。"""
        return self.records[-1].day if self.records else None

    def between(self, first: Optional[date], last: Optional[date]) -> tuple:
        """日子在 first～last 之间的（含头含尾；哪头是 None 哪头不限）。"""
        return tuple(r for r in self.records
                     if (first is None or r.day >= first) and (last is None or r.day <= last))

    def count_between(self, first: Optional[date], last: Optional[date]) -> int:
        return len(self.between(first, last))

    @property
    def recent(self) -> tuple:
        """近 RECENT_DAYS 天（含今天）的记录。"""
        return self.between(self.today - timedelta(days=RECENT_DAYS - 1), self.today)

    @property
    def count_30d(self) -> int:
        return len(self.recent)

    @property
    def not_placed_30d(self) -> int:
        """近 30 天里「投流结果」是「没投上」的条数。"""
        return sum(1 for r in self.recent if r.result == NOT_PLACED)

    def latest(self, n: int = SHOWN) -> tuple:
        """最近 n 条，新的在前。"""
        return tuple(reversed(self.records[-n:])) if n > 0 else ()


# ---------- 一格一格读 ----------


def _safe(year: int, month: int, day: int) -> Optional[date]:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def resolve_year(month: int, day: int, published: Optional[date], today: date) -> Optional[date]:
    """只有「月/日」的那一天是哪年。有发布日：离发布日最近、又不早于发布日前 BEFORE_PUBLISH_DAYS 天的那一年
    （一样近取早的）；没有发布日：离今天最近、又不在今天以后的那一年。日历上没有这一天（2/30、几年里都没有的 2/29）= None。"""
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    if published is not None:
        floor = published - timedelta(days=BEFORE_PUBLISH_DAYS)
        found = [d for d in (_safe(y, month, day) for y in range(published.year - 1, published.year + 5))
                 if d is not None and d >= floor]
        return min(found, key=lambda d: (abs((d - published).days), d)) if found else None
    found = [d for d in (_safe(y, month, day) for y in range(today.year, today.year - 5, -1))
             if d is not None and d <= today]
    return max(found) if found else None


def _day_of(ms: Optional[int], tz: tzinfo) -> Optional[date]:
    if ms is None:
        return None
    try:
        return datetime.fromtimestamp(ms / 1000, tz=tz).date()
    except (OverflowError, OSError, ValueError):
        return None


def elements(cell: Any) -> list:
    """一格 → 几个元素（字符串或数），照 TV 的 paid_cell_elements：多选每个选项一个；列表里有 {text} 分段的是富文本，
    拼成一个；单个字符串 / 数一个；{text} / {name} 取那个字；None、空串、布尔、别的不要。"""
    if cell is None or isinstance(cell, bool):
        return []
    if isinstance(cell, (int, float)):
        return [cell]
    if isinstance(cell, str):
        return [cell] if cell.strip() else []
    if isinstance(cell, dict):
        inner = cell.get("text") if cell.get("text") is not None else cell.get("name")
        return elements(inner) if isinstance(inner, (str, int, float)) else []
    if isinstance(cell, list):
        if any(isinstance(x, dict) and "text" in x for x in cell):
            joined = "".join(str(x.get("text") or "") if isinstance(x, dict) else
                             (x if isinstance(x, str) else "") for x in cell)
            return [joined] if joined.strip() else []
        out: list = []
        for item in cell:
            if not isinstance(item, list):
                out.extend(elements(item))
        return out
    return []


def tokens(text: str) -> list:
    """一个文字元素 → 几段（按顿号、逗号、分号、空白拆；🍟 前面的空格先并上）。"""
    return [t for t in _SEP.split(_FRIES_GAP.sub("", text.strip())) if t]


def _no_year(match: "re.Match", published: Optional[date], today: date) -> Optional[date]:
    return resolve_year(int(match.group(1)), int(match.group(2)), published, today)


def _date_token(token: str, published: Optional[date], today: date) -> tuple:
    """「开投时间」「维护时间」里的一段 → (日子或 None, 认不出)。只有钟点的一段 = (None, False)。"""
    if _CLOCK.fullmatch(token):
        return None, False
    for pattern in _FULL:
        match = pattern.fullmatch(token)
        if match:
            day = _safe(int(match.group(1)), int(match.group(2)), int(match.group(3)))
            return day, day is None
    for pattern in _NO_YEAR:
        match = pattern.fullmatch(token)
        if match:
            day = _no_year(match, published, today)
            return day, day is None
    return None, True


def _mark_token(token: str, published: Optional[date], today: date) -> tuple:
    """「维护情况」里的一段 → (日子或 None, 认不出)。不沾投流的值 = (None, False)。"""
    match = _DATED.fullmatch(token)
    if match:
        day = _no_year(match, published, today)
        return day, day is None
    return None, bool(_MARKER_LIKE.search(token))


def read_cell(source: str, cell: Any, *, published: Optional[date], today: date, tz: tzinfo) -> tuple:
    """一格 → (认出来的日子（按出现的顺序，同一天只留一个）, 这一格算不算「写了字但认不出」)。
    source 是哪一列（SOURCES 里的一个）；published 是这一行的发布日（没有 = None）；日子在 today 以后的算认不出。"""
    days: list = []
    bad = False
    for item in elements(cell):
        if isinstance(item, (int, float)):
            if source == OPS_MARK:
                continue                                    # 「维护情况」只认「月/日🍟」
            day = _day_of(feishu.read_timestamp_ms(item), tz)
            found = [(day, day is None)]
        else:
            read = _mark_token if source == OPS_MARK else _date_token
            found = [read(token, published, today) for token in tokens(item)]
        for day, unreadable in found:
            if day is not None and day > today:
                day, unreadable = None, True
            bad = bad or unreadable
            if day is not None and day not in days:
                days.append(day)
    return tuple(days), bad


def build(records: Optional[Iterable[dict]], settings: Optional[Settings] = None, *,
          columns: Optional[Iterable[str]] = None, now: datetime,
          clean: Optional[Callable[[str], str]] = None) -> BoostLog:
    """一张表读回来的 records（`{"record_id", "fields"}`）→ 这个项目的投流记录。**纯函数**（此刻由 now 给）。

    * settings：config.Settings（「发布时间」那一列叫什么、显示时区）。
    * columns：表里有哪些列（字段元数据的列名）；None = 不知道，按都有算（columns_missing 是 False）。
    * clean：平台、结果这两个表里的字给人看之前过一遍（面板传它去掉密钥的那个函数）；不给就原样。"""
    settings = settings or Settings()
    clean = clean or (lambda text: text)
    tz = settings.display.tz()
    today = now.astimezone(tz).date()
    known = None if columns is None else frozenset(columns)
    missing = known is not None and not any(c in known for c in SOURCES)
    found: dict = {}
    unreadable = 0
    for record in records or ():
        cells = record.get("fields") or {}
        record_id = str(record.get("record_id") or "")
        published = _day_of(feishu.read_timestamp_ms(cells.get(settings.fields.publish_time)), tz)
        platform = clean(feishu.read_text(cells.get(PLATFORM)).strip())
        result = clean(feishu.read_text(cells.get(RESULT)).strip())
        for source in SOURCES:
            days, bad = read_cell(source, cells.get(source), published=published, today=today, tz=tz)
            unreadable += bad
            for day in days:
                if (record_id, day) in found:
                    continue
                found[(record_id, day)] = Record(
                    record_id=record_id, day=day, source=source,
                    platform=platform if source == START else "",
                    result=result if source == START else "")
    ordered = tuple(sorted(found.values(), key=lambda r: (r.day, r.record_id, SOURCES.index(r.source))))
    return BoostLog(today=today, records=ordered, unreadable=unreadable, columns_missing=missing)


def as_json(log: Optional[BoostLog]) -> Optional[dict]:
    """/api/strategy 里的 `boosts`：只有数和日子，不放表里的原文（平台、结果、record_id 都不放）。None = 不知道。"""
    if log is None:
        return None
    last = log.last_day
    return {"last_day": mmdd(last) if last is not None else None, "count_30d": log.count_30d,
            "not_placed_30d": log.not_placed_30d, "unreadable": log.unreadable,
            "columns_missing": log.columns_missing}
