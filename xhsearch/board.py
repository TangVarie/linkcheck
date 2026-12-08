"""流量看板（/board）和数据大库（/data）。**纯函数，不发请求。**

读的是面板缓存里那份 Overview（panel.Cache，有人看时 60 秒一趟），和策略面板一样不另读飞书、
不写业务表：每个项目在管的行是 `ProjectSnapshot.report_rows`（adhoc 为假），没勾「是否巡查」的行
是 `ProjectSnapshot.unmonitored_rows`（全部，不只是最近 24 小时临时查过的）。唯一写的东西是
「面板设置」里 KEY 那一格：每一列（一个项目的一个执行期）叫什么、从哪天到哪天、放在哪一组。

口径（2026-12-08 运营定）：

* **按帖子数，不按表行数。** 同一张表里同一篇（`ReportRow.post_key`）有几行只算一篇；链接那一格空着的
  行（`row:rec…`，多半是还没发的草稿）不算。一篇有在管的行就只看在管的那几行；只剩没勾巡查的行，
  就看那几行，它的状态停在最后一次检查（`Post.watched` 为假，页面和导出都写明）。
* **执行期按发布时间。** 表里「发布时间」填了用表里的，空着用链接 ID 里的时刻（`ReportRow.publish_ms`，
  和策略面板一个口径）。日期按北京时间，含头含尾。设了执行期、又算不出发布时间的帖子不算进来，
  页面上单说一句几篇。没设执行期 = 不限时间，全算。
* **失效类** = 巡查状态是「已失效」「疑似受限」「刷新失败」，或流量状态挂着「链接失效」（算已失效）。
  一篇只算一次（三样都沾的也是一篇），细分按 已失效 > 疑似受限 > 刷新失败 取第一个；带「风控中」的
  不算进失效类（算在风控中那一行里），页面上单说一句几篇。
* **风控中 / 爆贴 / 大爆** = 流量状态里有这个**精确的选项名**（`settings.tags`，和日报、策略面板一样；
  「爆帖预备」「伪爆贴」进不来）。爆贴和大爆是同一把尺子上的两档，机器同时只留一个（`config.Tags`），
  这里也一篇只算一档：沾了大爆的算大爆，不再算进爆贴。
* **爆贴预备 / 建议投流**（2026-12-08 运营加）是人打的：流量状态里有 PREP_TAGS / BOOST_TAGS 里的哪个名字就算，
  不管爆没爆（机器不打、不摘，`config.Tags` 管不到它们）。表里还没有「建议投流」这个选项的，在飞书里直接新建；
  新建的表会带上（`provision.EXTRA_OPTIONS`）。
* 「已失效」那个细分就当「帖子被删除 / 隐藏」用（运营定）：两个接口都说没有这篇笔记，删了和藏了机器分不出来。
* 一篇同一张表里有几行时，几样都按「任何一行有」算（和日报「同帖重复行」一个思路：一行的正常
  不能把另一行的失效盖掉）；评论数、巡查状态等显示的值取最近检查的那一行。
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlencode

from . import rows as rows_mod
from . import summary
from .config import Settings

SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")
_DAY_MS = 86_400_000

# 「面板设置」里的键（panel_settings 文档里有一条）。
KEY = "board.columns"   # == panel_settings.KEY_BOARD_COLUMNS

GROUP_ENDED = "ended"
GROUP_CURRENT = "current"
GROUP_HIDDEN = "hidden"
GROUP_NAMES = {GROUP_ENDED: "已结束项目", GROUP_CURRENT: "当前执行期项目", GROUP_HIDDEN: "不显示"}
# 页面上从左到右（和运营自己那张表一样，已结束的在左）。不显示的不上看板。
GROUP_ORDER = (GROUP_ENDED, GROUP_CURRENT)

MAX_COLUMNS = 100
MAX_NAME = 40
_TABLE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# 失效类的三种（巡查状态的原值）。一篇只归一种，按这个顺序取第一个沾上的。
DEAD_KINDS = (rows_mod.STATUS_GONE, rows_mod.STATUS_SUSPECT, rows_mod.STATUS_FAILED)

# 看板的行。键也是数据大库 `cat=` 的值（看板上点数字跳过去，筛出来的就是那几篇）。
CAT_ALL = "all"
CAT_DEAD = "dead"
CAT_GONE = "gone"
CAT_SUSPECT = "suspect"
CAT_FAILED = "failed"
CAT_RISK = "risk"
CAT_HOT = "hot"
CAT_SUPER = "super"
CAT_PREP = "prep"
CAT_BOOST = "boost"
DEAD_CAT = {rows_mod.STATUS_GONE: CAT_GONE, rows_mod.STATUS_SUSPECT: CAT_SUSPECT,
            rows_mod.STATUS_FAILED: CAT_FAILED}
CATS = (CAT_ALL, CAT_DEAD, CAT_GONE, CAT_SUSPECT, CAT_FAILED, CAT_RISK, CAT_HOT, CAT_SUPER,
        CAT_PREP, CAT_BOOST)
# 按流量状态里的标签数的几行（表里缺「流量状态」那一列就待核实）。
TAG_CATS = (CAT_RISK, CAT_HOT, CAT_SUPER, CAT_PREP, CAT_BOOST)
# 人打的两样：流量状态里有其中哪个名字就算。表里的选项叫「爆帖预备」（provision 建的），
# 运营自己那张表写「爆贴预备」，两种写法都认。
PREP_TAGS = ("爆帖预备", "爆贴预备")
BOOST_TAGS = ("建议投流",)
# 「已失效」细分在看板上的叫法：删了、藏了机器分不出来，都在这一行（运营定，2026-12-08）。
GONE_LABEL = f"{rows_mod.STATUS_GONE}（帖子被删除 / 隐藏）"

# 数据大库：页面上最多摆多少篇（导出不限）。
DISPLAY_LIMIT = 500
SORT_COMMENTS = "comments"
SORT_PUBLISH = "publish"
SORT_CHECKED = "checked"
SORTS = {SORT_COMMENTS: "评论数从高到低", SORT_PUBLISH: "发布时间从新到旧",
         SORT_CHECKED: "最近检查从新到旧"}
# 巡查状态那一格空着（还没查过、或者表里缺那一列）。
BLANK_STATUS = "（空）"
# 筛选框里巡查状态的顺序（数据里出现过的才摆）。
STATUS_ORDER = (rows_mod.STATUS_OK, rows_mod.STATUS_SUSPECT, rows_mod.STATUS_GONE,
                rows_mod.STATUS_FAILED, rows_mod.STATUS_SKIPPED, rows_mod.STATUS_COOLDOWN,
                rows_mod.STATUS_DEFERRED)
PLATFORMS = {"xhs": "小红书", "douyin": "抖音"}
MAX_DAYS = 366
MAX_TEXT = 60

_FORMULA_LEAD = ("=", "+", "-", "@", "\t", "\r")


# ---------- 时间 ----------

def today(now_ms: int) -> date:
    return datetime.fromtimestamp(now_ms / 1000, tz=SHANGHAI).date()


def parse_day(text: Any) -> Optional[date]:
    """「YYYY-MM-DD」→ date；别的一律 None（不猜）。"""
    if not isinstance(text, str) or not _DAY.match(text.strip()):
        return None
    try:
        return date.fromisoformat(text.strip())
    except ValueError:
        return None


def day_start_ms(day: date) -> int:
    """这一天北京时间 0 点的毫秒。"""
    return int(datetime(day.year, day.month, day.day, tzinfo=SHANGHAI).timestamp() * 1000)


def window_ms(start: Optional[date], end: Optional[date]) -> tuple[Optional[int], Optional[int]]:
    """[start 0 点, end 第二天 0 点)，含头含尾；哪头空着哪头不限。"""
    return (day_start_ms(start) if start else None,
            day_start_ms(end) + _DAY_MS if end else None)


def stamp(ms: Optional[int]) -> str:
    """导出用的北京时间「YYYY-MM-DD HH:MM」。"""
    if ms is None:
        return ""
    try:
        return datetime.fromtimestamp(ms / 1000, tz=SHANGHAI).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return ""


def _short_day(day: date, this_year: int) -> str:
    return f"{day.month}.{day.day}" if day.year == this_year else f"{day.year}.{day.month}.{day.day}"


# ---------- 列（一个项目的一个执行期）----------

@dataclass(frozen=True)
class Column:
    table_id: str
    name: str = ""
    start: str = ""            # 「YYYY-MM-DD」（北京时间），空 = 不限
    end: str = ""
    group: str = GROUP_CURRENT
    stored: bool = True        # False = 设置里还没有这一列，按默认补上的（不限时间、当前执行期）

    @property
    def start_day(self) -> Optional[date]:
        return parse_day(self.start)

    @property
    def end_day(self) -> Optional[date]:
        return parse_day(self.end)

    @property
    def limited(self) -> bool:
        return bool(self.start_day or self.end_day)

    def window(self) -> tuple[Optional[int], Optional[int]]:
        return window_ms(self.start_day, self.end_day)

    def period_text(self, this_year: int) -> str:
        """表头括号里那一段：「11.13-」「11.9-12.8」「-12.8」；不限 = 空。"""
        start, end = self.start_day, self.end_day
        if not (start or end):
            return ""
        return ((_short_day(start, this_year) if start else "")
                + "-" + (_short_day(end, this_year) if end else ""))

    def as_json(self) -> dict:
        return {"table_id": self.table_id, "name": self.name, "from": self.start,
                "to": self.end, "group": self.group, "stored": self.stored}


def stored_at(raw: Any) -> Optional[int]:
    """存着的那一份是哪一刻写的（保存时拿它判「别人刚改过」）。没存过 = None。"""
    if isinstance(raw, dict) and isinstance(raw.get("at"), int) and not isinstance(raw.get("at"), bool):
        return raw["at"]
    return None


def stored_columns(raw: Any) -> list[Column]:
    """「面板设置」那一格 → 列。认不出的条目跳过（有人手改坏了也不让整页挂掉）。"""
    entries = raw.get("columns") if isinstance(raw, dict) else None
    out: list[Column] = []
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        table_id = entry.get("table_id")
        if not isinstance(table_id, str) or not _TABLE_ID.match(table_id):
            continue
        name = entry.get("name") if isinstance(entry.get("name"), str) else ""
        start = entry.get("from") if parse_day(entry.get("from")) else ""
        end = entry.get("to") if parse_day(entry.get("to")) else ""
        group = entry.get("group") if entry.get("group") in GROUP_NAMES else GROUP_CURRENT
        out.append(Column(table_id=table_id, name=name.strip()[:MAX_NAME], start=start,
                          end=end, group=group))
    return out[:MAX_COLUMNS]


def effective_columns(overview: summary.Overview, raw: Any) -> list[Column]:
    """存着的列，加上面板上有、设置里一列都没有的表（按默认：项目名、不限时间、当前执行期）——
    新加的表不用先去设置里登记就能在看板上看到。"""
    stored = stored_columns(raw)
    seen = {c.table_id for c in stored}
    extra = [Column(table_id=p.table_id, name=p.label, stored=False)
             for p in overview.projects if p.table_id not in seen]
    return stored + extra


class Conflict(Exception):
    """保存时，那一格已经被别人改过了（base 对不上）。"""


def clean_columns(entries: Any, known: dict) -> list[dict]:
    """保存的请求体里那一串列 → 要存的样子。不对就抛 ValueError（中文，原样给人看）。
    known = {table_id: 项目名}：面板上此刻有的表，加上设置里原来就有的（停用了的表那几列可以留着）。"""
    if not isinstance(entries, list):
        raise ValueError("columns 要是一串列")
    if len(entries) > MAX_COLUMNS:
        raise ValueError(f"最多 {MAX_COLUMNS} 列")
    out = []
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            raise ValueError(f"第 {index} 列格式不对")
        table_id = entry.get("table_id")
        if not isinstance(table_id, str) or table_id not in known:
            raise ValueError(f"第 {index} 列选的表面板上没有")
        name = entry.get("name", "")
        if not isinstance(name, str):
            raise ValueError(f"第 {index} 列的名字格式不对")
        name = " ".join(name.split())
        if len(name) > MAX_NAME:
            raise ValueError(f"第 {index} 列的名字超过 {MAX_NAME} 个字")
        days = []
        for key, word in (("from", "开始"), ("to", "结束")):
            value = entry.get(key) or ""
            if value and parse_day(value) is None:
                raise ValueError(f"第 {index} 列的{word}日期要写成 YYYY-MM-DD")
            days.append(value.strip() if value else "")
        if days[0] and days[1] and days[0] > days[1]:
            raise ValueError(f"第 {index} 列的开始日期晚于结束日期")
        group = entry.get("group", GROUP_CURRENT)
        if group not in GROUP_NAMES:
            raise ValueError(f"第 {index} 列的分组不对")
        out.append({"table_id": table_id, "name": name or str(known[table_id]),
                    "from": days[0], "to": days[1], "group": group})
    return out


def save_value(current: Any, payload: Any, known: dict, now_ms: int) -> dict:
    """「面板设置」update_json 里那一步：base 对得上才写。payload = {"base": 毫秒|null, "columns": [...]}。"""
    if not isinstance(payload, dict):
        raise ValueError("要 {\"base\": …, \"columns\": [...]}")
    base = payload.get("base")
    at = stored_at(current)
    if base != at:
        raise Conflict("执行期刚被别人改过，刷新这一页再改")
    columns = clean_columns(payload.get("columns"), known)
    return {"at": max(now_ms, (at or 0) + 1), "columns": columns}


# ---------- 帖子 ----------

@dataclass
class Post:
    """一张表里的一篇帖子（同一篇的几行合成一篇）。显示的值取最近检查的那一行。"""

    table_id: str
    project: str
    record_id: str
    record_url: str
    post_key: str
    rows: int                       # 这一篇在这张表里有几行
    platform: str
    persona: str
    writer: str
    label: str
    post_url: str
    publish_ms: Optional[int]
    publish_inferred: bool
    comment_count: Optional[int]
    checked_ms: Optional[int]
    refresh_status: str
    tags: tuple
    pin_status: str
    watched: bool                   # 假 = 只剩没勾「是否巡查」的行：状态停在最后一次检查
    dead: str = ""                  # 失效类里的哪一种（DEAD_KINDS 之一）；带风控中的是空
    dead_but_risk: bool = False     # 本来算失效类，带着风控中所以没算
    risk: bool = False
    hot: bool = False               # 爆贴（沾了大爆的不算）
    super_hot: bool = False
    prep: bool = False              # 流量状态里有「爆帖预备」（人打的）
    boost: bool = False             # 流量状态里有「建议投流」（人打的）

    def has(self, cat: str) -> bool:
        if cat == CAT_ALL:
            return True
        if cat == CAT_DEAD:
            return bool(self.dead)
        if cat in (CAT_GONE, CAT_SUSPECT, CAT_FAILED):
            return bool(self.dead) and DEAD_CAT[self.dead] == cat
        return {CAT_RISK: self.risk, CAT_HOT: self.hot, CAT_SUPER: self.super_hot,
                CAT_PREP: self.prep, CAT_BOOST: self.boost}.get(cat, False)

    def in_window(self, start_ms: Optional[int], end_ms: Optional[int]) -> bool:
        if start_ms is None and end_ms is None:
            return True
        if self.publish_ms is None:
            return False
        return ((start_ms is None or self.publish_ms >= start_ms)
                and (end_ms is None or self.publish_ms < end_ms))


def _record_url(project: summary.ProjectSnapshot, record_id: str) -> str:
    # 和 strategy._record_url 同一个拼法。
    return f"{project.table_url}&record={record_id}" if project.table_url else ""


def _checked_key(row: summary.ReportRow) -> tuple:
    return (row.last_checked_ms is not None, row.last_checked_ms or 0)


def posts_of(project: summary.ProjectSnapshot, settings: Settings) -> list[Post]:
    """这张表里的帖子，按表里第一次出现的顺序。读表失败的表 = 空。"""
    if project.error or project.report_rows is None:
        return []
    tags = settings.tags
    watched_rows = [r for r in project.report_rows if not r.adhoc]
    unwatched_rows = (project.unmonitored_rows if project.unmonitored_rows is not None
                      else [r for r in project.report_rows if r.adhoc])
    groups: dict[str, tuple[list, list]] = {}
    for row, watched in ([(r, True) for r in watched_rows] + [(r, False) for r in unwatched_rows]):
        key = row.post_key or ""
        if not key or key.startswith("row:"):
            continue
        groups.setdefault(key, ([], []))[0 if watched else 1].append(row)
    out = []
    for key, (watched, unwatched) in groups.items():
        chosen = watched or unwatched
        rep = max(chosen, key=_checked_key)
        seen_tags: list[str] = []
        for row in [rep, *chosen]:
            for tag in row.tags:
                if tag not in seen_tags:
                    seen_tags.append(tag)
        statuses = {row.refresh_status for row in chosen}
        risk = bool(tags.risk) and tags.risk in seen_tags
        super_hot = bool(tags.super_hot) and tags.super_hot in seen_tags
        hot = bool(tags.hot) and tags.hot in seen_tags and not super_hot
        dead = next((kind for kind in DEAD_KINDS
                     if kind in statuses
                     or (kind == rows_mod.STATUS_GONE and tags.link_dead
                         and tags.link_dead in seen_tags)), "")
        publish_from = rep if rep.publish_ms is not None else next(
            (r for r in chosen if r.publish_ms is not None), rep)
        counts = [r.comment_count for r in chosen if r.comment_count is not None]
        out.append(Post(
            table_id=project.table_id, project=project.label, record_id=rep.record_id,
            record_url=_record_url(project, rep.record_id), post_key=key,
            rows=len(watched) + len(unwatched), platform=rep.platform, persona=rep.persona,
            writer=rep.writer, label=rep.label, post_url=rep.post_url,
            publish_ms=publish_from.publish_ms, publish_inferred=publish_from.publish_inferred,
            comment_count=(rep.comment_count if rep.comment_count is not None
                           else (max(counts) if counts else None)),
            checked_ms=rep.last_checked_ms, refresh_status=rep.refresh_status,
            tags=tuple(seen_tags), pin_status=rep.pin_status, watched=bool(watched),
            dead="" if risk else dead, dead_but_risk=bool(dead) and risk,
            risk=risk, hot=hot, super_hot=super_hot,
            prep=any(t in seen_tags for t in PREP_TAGS),
            boost=any(t in seen_tags for t in BOOST_TAGS)))
    return out


# ---------- 看板 ----------

def board_rows(settings: Settings) -> list[tuple[str, str, bool]]:
    """看板的行：(分类键, 名字, 是不是失效类底下的细分)。名字跟着 settings 里的标签名走。"""
    tags = settings.tags
    return [
        (CAT_ALL, "执行期内帖子", False),
        (CAT_DEAD, "疑似受限 / 已失效 / 刷新失败", False),
        (CAT_GONE, GONE_LABEL, True),
        (CAT_SUSPECT, rows_mod.STATUS_SUSPECT, True),
        (CAT_FAILED, rows_mod.STATUS_FAILED, True),
        (CAT_RISK, tags.risk or "风控中", False),
        (CAT_HOT, tags.hot or "爆贴", False),
        (CAT_SUPER, tags.super_hot or "大爆", False),
        (CAT_PREP, "爆贴预备", False),
        (CAT_BOOST, BOOST_TAGS[0], False),
    ]


@dataclass
class Cell:
    count: Optional[int]            # None = 表里缺那一列，待核实
    frozen: int = 0                 # 其中只剩没勾巡查的行（状态停在最后一次检查）


@dataclass
class BoardColumn:
    column: Column
    label: str                      # 面板上这张表的项目名
    error: str = ""                 # 读表失败
    posts: list = field(default_factory=list)       # 执行期内的帖子
    no_time: int = 0                # 设了执行期、算不出发布时间、没算进来的帖子
    dead_but_risk: int = 0          # 失效类因为带风控中没算的帖子
    cells: dict = field(default_factory=dict)
    latest_checked_ms: Optional[int] = None


@dataclass
class Board:
    as_of_ms: int
    columns: list                   # 上看板的列（已结束在左、当前在右，组内按设置里的顺序）
    hidden: list                    # 设成不显示的列
    missing: list                   # 设置里有、面板上没有这张表（停用了、从面板删了）
    editable: list                  # 改执行期那一块要摆的全部列（含不显示的、表没了的）
    tables: list                    # [(table_id, 项目名)]：改执行期时能选的表
    stored_at: Optional[int] = None


def _cell(posts: list, cat: str, known: bool) -> Cell:
    if not known:
        return Cell(count=None)
    hit = [p for p in posts if p.has(cat)]
    return Cell(count=len(hit), frozen=sum(not p.watched for p in hit))


def build(overview: summary.Overview, settings: Settings, raw: Any, *, now_ms: int) -> Board:
    projects = {p.table_id: p for p in overview.projects}
    columns = effective_columns(overview, raw)
    cache: dict[str, list] = {}
    shown, hidden, missing = [], [], []
    for column in columns:
        project = projects.get(column.table_id)
        if project is None:
            missing.append(column)
            continue
        if column.group == GROUP_HIDDEN:
            hidden.append(column)
            continue
        if column.table_id not in cache:
            cache[column.table_id] = posts_of(project, settings)
        start_ms, end_ms = column.window()
        posts = [p for p in cache[column.table_id] if p.in_window(start_ms, end_ms)]
        status_known = project.report_checked_available
        tags_known = project.report_tags_available
        col = BoardColumn(
            column=column, label=project.label, error=project.error, posts=posts,
            no_time=(sum(p.publish_ms is None for p in cache[column.table_id])
                     if column.limited else 0),
            dead_but_risk=sum(p.dead_but_risk for p in posts),
            latest_checked_ms=project.latest_checked_ms)
        for cat, _, _ in board_rows(settings):
            known = not project.error and (
                cat == CAT_ALL
                or (cat in TAG_CATS and tags_known)
                or (cat not in (CAT_ALL, *TAG_CATS) and status_known))
            col.cells[cat] = _cell(posts, cat, known)
        shown.append(col)
    order = {g: i for i, g in enumerate(GROUP_ORDER)}
    shown.sort(key=lambda c: order.get(c.column.group, len(order)))   # sort 是稳定的：组内照设置顺序
    known_tables = [(p.table_id, p.label) for p in overview.projects]
    return Board(as_of_ms=now_ms, columns=shown, hidden=hidden, missing=missing,
                 editable=columns, tables=known_tables, stored_at=stored_at(raw))


def known_tables(overview: summary.Overview, raw: Any) -> dict:
    """保存时认得的表：面板上此刻有的，加上设置里原来就有的（停用了的表那几列可以原样留着）。"""
    known = {c.table_id: c.name or c.table_id for c in stored_columns(raw)}
    known.update({p.table_id: p.label for p in overview.projects})
    return known


def column_title(column: BoardColumn, this_year: int) -> str:
    period = column.column.period_text(this_year)
    name = column.column.name or column.label
    return f"{name}({period})" if period else name


def data_link(column: Column, cat: str) -> str:
    """看板上一个数字点过去：数据大库里筛出的就是这几篇。"""
    params = [("t", column.table_id)]
    if column.start_day:
        params.append(("from", column.start))
    if column.end_day:
        params.append(("to", column.end))
    if cat != CAT_ALL:
        params.append(("cat", cat))
    return "/data?" + urlencode(params)


def board_tsv(board: Board, settings: Settings) -> str:
    """「复制数字」：粘到飞书表格、Excel 里正好是一格一个数。待核实写「待核实」。"""
    year = today(board.as_of_ms).year
    groups, titles = [""], [""]
    last = None
    for col in board.columns:
        groups.append(GROUP_NAMES[col.column.group] if col.column.group != last else "")
        last = col.column.group
        titles.append(column_title(col, year))
    lines = ["\t".join(_tsv(v) for v in groups), "\t".join(_tsv(v) for v in titles)]
    for cat, label, sub in board_rows(settings):
        cells = []
        for col in board.columns:
            cell = col.cells.get(cat)
            cells.append("读表失败" if col.error else
                         ("待核实" if cell is None or cell.count is None else str(cell.count)))
        lines.append("\t".join([_tsv(("  其中 " if sub else "") + label), *cells]))
    return "\n".join(lines)


def _tsv(value: str) -> str:
    """复制出去的一格：空白（含制表符、换行）并成一个空格，再防公式（和 CSV 一样，见 safe_cell）——
    列名、项目名、标签名都是人填的，「=1+1」粘进 Excel 不该被当公式算。"""
    return safe_cell(" ".join(str(value).split()))


# ---------- 数据大库 ----------

@dataclass(frozen=True)
class Query:
    tables: tuple = ()              # 空 = 所有项目
    start: str = ""                 # 发布时间（北京时间日期，含头含尾）
    end: str = ""
    days: Optional[int] = None      # 最近 N 天（含今天）；设了就不看 start / end
    statuses: tuple = ()            # 巡查状态，任一；BLANK_STATUS = 空着
    tags: tuple = ()                # 流量状态，任一
    cat: str = ""                   # 看板的分类（CATS）
    cmin: Optional[int] = None      # 评论数大于
    cmax: Optional[int] = None      # 评论数小于
    platform: str = ""              # xhs / douyin
    watched: str = ""               # "1" 只看勾了巡查的，"0" 只看没勾的
    text: str = ""                  # 素人编号、撰稿人、内容、链接里包含
    sort: str = SORT_COMMENTS

    def window(self, now_ms: int) -> tuple[Optional[int], Optional[int]]:
        if self.days:
            end = today(now_ms)
            return window_ms(end - timedelta(days=self.days - 1), end)
        return window_ms(parse_day(self.start), parse_day(self.end))


def _int(text: str, low: int, high: int) -> Optional[int]:
    try:
        value = int(text.strip())
    except (ValueError, AttributeError):
        return None
    return value if low <= value <= high else None


def parse_query(params: dict) -> tuple[Query, list[str]]:
    """查询串（parse_qs 的结果）→ Query，加上看不懂的几样（原样说给人听，不猜）。"""
    def one(key: str) -> str:
        values = params.get(key) or [""]
        return (values[-1] or "").strip()

    def many(key: str) -> tuple:
        out = []
        for value in params.get(key) or []:
            value = (value or "").strip()
            if value and value not in out:
                out.append(value[:MAX_TEXT])
        return tuple(out[:200])

    problems = []
    start, end = one("from"), one("to")
    if start and parse_day(start) is None:
        problems.append(f"开始日期「{start[:20]}」看不懂，要写成 YYYY-MM-DD，没用上")
        start = ""
    if end and parse_day(end) is None:
        problems.append(f"结束日期「{end[:20]}」看不懂，要写成 YYYY-MM-DD，没用上")
        end = ""
    if start and end and start > end:
        problems.append("开始日期晚于结束日期，两头对调了")
        start, end = end, start
    days = None
    if one("days"):
        days = _int(one("days"), 1, MAX_DAYS)
        if days is None:
            problems.append(f"「最近几天」要是 1～{MAX_DAYS} 的整数，没用上")
    counts = []
    for key, word in (("cmin", "大于"), ("cmax", "小于")):
        value = None
        if one(key):
            value = _int(one(key), 0, 10**9)
            if value is None:
                problems.append(f"评论数{word}那一格要填整数，没用上")
        counts.append(value)
    cat = one("cat")
    if cat and cat not in CATS:
        problems.append("看板分类看不懂，没用上")
        cat = ""
    platform = one("pf")
    if platform not in ("", *PLATFORMS):
        platform = ""
    watched = one("w")
    if watched not in ("", "1", "0"):
        watched = ""
    sort = one("sort")
    if sort not in SORTS:
        sort = SORT_COMMENTS
    return Query(tables=many("t"), start=start, end=end, days=days, statuses=many("st"),
                 tags=many("tag"), cat="" if cat == CAT_ALL else cat, cmin=counts[0],
                 cmax=counts[1], platform=platform, watched=watched,
                 text=one("q")[:MAX_TEXT], sort=sort), problems


def query_params(query: Query) -> list[tuple[str, str]]:
    """Query → 查询串（导出链接、分页回填用）。和 parse_query 互逆。"""
    out = [("t", t) for t in query.tables]
    if query.days:
        out.append(("days", str(query.days)))
    else:
        out += [(k, v) for k, v in (("from", query.start), ("to", query.end)) if v]
    out += [("st", s) for s in query.statuses]
    out += [("tag", t) for t in query.tags]
    for key, value in (("cat", query.cat), ("pf", query.platform), ("w", query.watched),
                       ("q", query.text)):
        if value:
            out.append((key, value))
    for key, value in (("cmin", query.cmin), ("cmax", query.cmax)):
        if value is not None:
            out.append((key, str(value)))
    if query.sort != SORT_COMMENTS:
        out.append(("sort", query.sort))
    return out


@dataclass
class Found:
    posts: list                     # 排好序的全部（页面只摆前 DISPLAY_LIMIT 篇，导出全给）
    projects: list                  # [(table_id, 项目名)]：所有项目，给筛选框用
    statuses: list                  # 数据里出现过的巡查状态（给筛选框用）
    tags: list                      # 数据里出现过的流量状态
    failed: list                    # 读表失败、不在结果里的项目名
    unknown_tables: int = 0         # 查询串里指名、面板上没有的表
    no_time: int = 0                # 按发布时间筛了、算不出发布时间没算进来的帖子


def _sort_key(query: Query):
    if query.sort == SORT_PUBLISH:
        return lambda p: (p.publish_ms is None, -(p.publish_ms or 0), -(p.comment_count or 0))
    if query.sort == SORT_CHECKED:
        return lambda p: (p.checked_ms is None, -(p.checked_ms or 0), -(p.comment_count or 0))
    return lambda p: (p.comment_count is None, -(p.comment_count or 0), -(p.publish_ms or 0))


def search(overview: summary.Overview, settings: Settings, query: Query, *,
           now_ms: int) -> Found:
    wanted = set(query.tables)
    names = {p.table_id for p in overview.projects}
    start_ms, end_ms = query.window(now_ms)
    text = query.text.lower()
    machine = settings.tags.namespace()
    all_statuses: list[str] = []
    all_tags: list[str] = []
    hits, failed, no_time = [], [], 0
    for project in overview.projects:
        if project.error:
            if not wanted or project.table_id in wanted:
                failed.append(project.label)
            continue
        for post in posts_of(project, settings):
            status = post.refresh_status or BLANK_STATUS
            if status not in all_statuses:
                all_statuses.append(status)
            all_tags.extend(t for t in post.tags if t not in all_tags)
            if wanted and post.table_id not in wanted:
                continue
            if query.platform and post.platform != query.platform:
                continue
            if query.watched and post.watched != (query.watched == "1"):
                continue
            if query.statuses and status not in query.statuses:
                continue
            if query.tags and not set(query.tags) & set(post.tags):
                continue
            if query.cat and not post.has(query.cat):
                continue
            if query.cmin is not None and not (post.comment_count is not None
                                               and post.comment_count > query.cmin):
                continue
            if query.cmax is not None and not (post.comment_count is not None
                                               and post.comment_count < query.cmax):
                continue
            if text and not any(text in (v or "").lower() for v in
                                (post.persona, post.writer, post.label, post.post_url,
                                 post.project)):
                continue
            if not post.in_window(start_ms, end_ms):
                no_time += post.publish_ms is None
                continue
            hits.append(post)
    hits.sort(key=_sort_key(query))
    order = {name: i for i, name in enumerate(STATUS_ORDER)}
    all_statuses.sort(key=lambda s: (s == BLANK_STATUS, order.get(s, len(order)), s))
    rank = {t: i for i, t in enumerate(machine)}
    all_tags.sort(key=lambda t: (rank.get(t, len(rank)), t))
    return Found(posts=hits, projects=[(p.table_id, p.label) for p in overview.projects],
                 statuses=all_statuses, tags=all_tags, failed=failed,
                 unknown_tables=len(wanted - names), no_time=no_time)


# ---------- 导出 ----------

CSV_HEAD = ("项目", "素人编号", "撰稿人", "内容", "平台", "帖子链接", "发布时间", "发布时间来源",
            "评论数", "巡查状态", "流量状态", "置顶状态", "是否巡查", "最近检查时间", "表里几行",
            "表里这一行")


def safe_cell(value: Any) -> str:
    """导出的一格：以 = + - @ 开头的字前面加一个 '，Excel / 飞书打开时不当公式算。"""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA_LEAD) else text


def post_cells(post: Post) -> list[str]:
    return [post.project, post.persona, post.writer, post.label,
            PLATFORMS.get(post.platform, post.platform), post.post_url, stamp(post.publish_ms),
            ("" if post.publish_ms is None else
             "按链接推（最早可能）" if post.publish_inferred else "表里"),
            "" if post.comment_count is None else str(post.comment_count),
            post.refresh_status, "、".join(post.tags), post.pin_status,
            "是" if post.watched else "否（状态停在最后一次检查）", stamp(post.checked_ms),
            str(post.rows), post.record_url]


def _csv(head: tuple, rows: list) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(head)
    for row in rows:
        writer.writerow([safe_cell(v) for v in row])
    # 带 BOM：Excel 双击打开才认得是 UTF-8，不然中文是乱码。
    return "﻿" + buffer.getvalue()


def data_csv(posts: list) -> str:
    return _csv(CSV_HEAD, [post_cells(p) for p in posts])


def board_csv(board: Board, settings: Settings) -> str:
    """看板明细：每一列、每一类各是哪几篇（一篇沾了几类就出现几次）。不含「执行期内帖子」那一行。"""
    year = today(board.as_of_ms).year
    rows = []
    for col in board.columns:
        period = col.column.period_text(year) or "不限"
        for cat, label, _ in board_rows(settings):
            if cat == CAT_ALL:
                continue
            for post in col.posts:
                if post.has(cat):
                    rows.append([col.column.name or col.label, GROUP_NAMES[col.column.group],
                                 period, label, *post_cells(post)])
    return _csv(("看板列", "分组", "执行期", "分类", *CSV_HEAD), rows)


def column_json(col: BoardColumn, settings: Settings) -> dict:
    return {"column": col.column.as_json(), "label": col.label, "error": col.error,
            "no_time": col.no_time, "dead_but_risk": col.dead_but_risk,
            "latest_checked_ms": col.latest_checked_ms,
            "cells": {cat: {"count": col.cells[cat].count, "frozen": col.cells[cat].frozen}
                      for cat, _, _ in board_rows(settings)}}


def board_json(board: Board, settings: Settings) -> dict:
    return {"as_of_ms": board.as_of_ms, "stored_at": board.stored_at,
            "rows": [{"key": c, "label": l, "sub": s} for c, l, s in board_rows(settings)],
            "columns": [column_json(c, settings) for c in board.columns],
            "hidden": [c.as_json() for c in board.hidden],
            "missing": [c.as_json() for c in board.missing],
            "tables": [{"table_id": t, "label": l} for t, l in board.tables]}


def post_json(post: Post) -> dict:
    return {"project": post.project, "table_id": post.table_id, "record_id": post.record_id,
            "record_url": post.record_url, "rows": post.rows, "platform": post.platform,
            "persona": post.persona, "writer": post.writer, "label": post.label,
            "post_url": post.post_url, "publish_ms": post.publish_ms,
            "publish_inferred": post.publish_inferred, "comment_count": post.comment_count,
            "checked_ms": post.checked_ms, "refresh_status": post.refresh_status,
            "tags": list(post.tags), "pin_status": post.pin_status, "watched": post.watched,
            "dead": post.dead, "risk": post.risk, "hot": post.hot, "super_hot": post.super_hot,
            "prep": post.prep, "boost": post.boost}
