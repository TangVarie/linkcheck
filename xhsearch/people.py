"""素人发帖明细（/people）。**纯函数，不发请求。**

运营原来的做法：从每个品牌的执行单里把「素人编号、发帖日期」一张张复制进一张「素人总表」，再按素人分组、
按发帖日期排序，找出各个品牌基本都发过、又半个月一个月没发帖的人，交给客服派评论任务。这一页替掉复制那一步：
所有项目的帖子直接汇成一张明细，再按人合起来，能筛「最近一次发帖早于哪天」。

数据和流量看板同一份（`board.posts_of`：面板缓存里的行，不另读飞书）：

* 一行明细 = 一张表里的一篇帖子。同一张表里同一篇几行只算一篇；链接那一格空着的行（还没发）不算；
  没勾「是否巡查」的行也算（发过就是发过）。
* **品牌** = 面板上这张表的项目名（`ProjectSnapshot.label`，登记表里的名字）。
* **发帖日期** = 发布时间的北京日期：表里填了用表里的，空着按链接 ID 推（`Post.publish_ms`）。
  推不出来的写空，按人合的时候单说几篇。
* **编号** = 素人编号 + 品牌 + 空格 + YYMMDD，和运营那张表「明细」一个拼法（如「757XIWU第1期型号A 260804」）。
* **素人编号**按表里那一格，全角数字字母换成半角（NFKC）、空白并成一个空格后当同一个人（大小写照原样，
  「AB12」和「ab12」算两个人）；空着的帖子不知道是谁发的，
  不进明细，页面上说几篇。
* 按人合：最近一次 / 最早一次发帖日期、发了几篇、发过几个品牌（每个品牌几篇）。「最近一次发帖早于某天」
  「至少 N 天没发」都按**所有品牌**里最近那一篇算；勾了品牌只是「在这些品牌里发过的人」。
* **纯素人 / 粉丝团**（2026-12-08 运营定，`kind_of`）：素人编号**纯数字**的是纯素人（如「757」）；前面带
  字母或汉字**前缀**、后面跟着数字的是粉丝团，前缀就是哪个粉丝团（如「YR12」「小鱼干3」）。前缀在运营给的名单
  （`FAN_GROUPS`）上就按名单的写法（不分大小写，「yr12」算 YR）；名单外的前缀也算粉丝团，页面上点出来好核对
  是不是填错了。两样都不像的（没有数字的名字、数字开头又带字母的）算「认不出」，筛选里单列，不悄悄归到哪一边。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Optional

from . import board, summary
from .config import Settings

VIEW_POSTS = "posts"
VIEW_PEOPLE = "people"
VIEWS = {VIEW_POSTS: "发帖明细", VIEW_PEOPLE: "按素人"}

SORT_LAST = "last"          # 最近一次发帖从早到晚（最久没发的在前）
SORT_POSTS = "posts"        # 发帖次数从多到少
SORT_BRANDS = "brands"      # 发过的品牌数从多到少
PEOPLE_SORTS = {SORT_LAST: "最久没发的在前", SORT_POSTS: "发帖次数从多到少",
                SORT_BRANDS: "发过的品牌从多到少"}

DISPLAY_LIMIT = 1000
MAX_DAYS = 3660
MAX_TEXT = 40

# 素人的两大类（2026-12-08 运营定，见文件开头）。
KIND_PLAIN = "plain"
KIND_FAN = "fan"
KIND_OTHER = "other"
KINDS = {KIND_PLAIN: "纯素人", KIND_FAN: "粉丝团", KIND_OTHER: "认不出"}
# 运营给的粉丝团前缀（2026-12-08）。名单外的前缀也算粉丝团，这里只管写法和「是不是填错了」的提示。
FAN_GROUPS = ("YR", "小鱼干", "YQ", "卷丝", "MF", "LH", "LX", "PA", "桃妹", "饼干", "GY", "TY",
              "祁煜", "IK", "卷卷", "诗诗")
_KNOWN_GROUPS = sorted(FAN_GROUPS, key=len, reverse=True)       # 长的先认
_SEP = r"[\s\-_#.·/]*"                                           # 前缀和数字之间可以隔着的符号
_ALL_DIGITS = re.compile(r"[0-9]+")
_THEN_DIGIT = re.compile(_SEP + r"(?:[0-9]|$)")                 # 名单上的前缀：后面是数字，或者就这几个字
_PREFIX = re.compile(r"([^\W\d_]+)" + _SEP + r"[0-9]")             # 字母 / 汉字一串，后面跟着数字


def persona_key(text: str) -> str:
    """表里那一格 → 认人用的编号：全角换半角、中间连着的空白（含换行）并成一个空格、去首尾空格。"""
    return " ".join(unicodedata.normalize("NFKC", text or "").split())


def kind_of(persona: str) -> tuple[str, str]:
    """素人编号 → (类型, 粉丝团前缀)。纯数字 = 纯素人；字母 / 汉字前缀后面跟着数字 = 粉丝团（名单上的前缀
    单写也算，如「桃妹」）；别的认不出。"""
    key = persona_key(persona)
    if _ALL_DIGITS.fullmatch(key):
        return KIND_PLAIN, ""
    for group in _KNOWN_GROUPS:
        if key[:len(group)].casefold() == group.casefold() and _THEN_DIGIT.match(key, len(group)):
            return KIND_FAN, group
    match = _PREFIX.match(key)
    if match:
        return KIND_FAN, match.group(1)
    return KIND_OTHER, ""


def kind_text(kind: str, group: str) -> str:
    return f"粉丝团 {group}" if kind == KIND_FAN else KINDS.get(kind, "")


def day_of(ms: Optional[int]) -> Optional[date]:
    if ms is None:
        return None
    try:
        return datetime.fromtimestamp(ms / 1000, tz=board.SHANGHAI).date()
    except (OverflowError, OSError, ValueError):
        return None


def slash(day: Optional[date]) -> str:
    """运营那张表的写法「2026/08/04」。"""
    return day.strftime("%Y/%m/%d") if day else ""


def code_of(persona: str, brand: str, day: Optional[date]) -> str:
    return f"{persona}{brand} {day.strftime('%y%m%d')}" if day else f"{persona}{brand}"


@dataclass
class Entry:
    """明细的一行：一个素人在一个品牌（项目）发的一篇。"""

    code: str
    brand: str
    persona: str
    day: Optional[date]
    table_id: str
    platform: str
    post_url: str
    record_url: str
    inferred: bool              # 表里没填发布时间，按链接 ID 推的
    watched: bool               # 假 = 没勾「是否巡查」
    kind: str = KIND_OTHER      # 纯素人 / 粉丝团 / 认不出（kind_of）
    group: str = ""             # 粉丝团前缀


@dataclass
class Person:
    persona: str
    posts: int
    last_day: Optional[date]
    first_day: Optional[date]
    brands: list                # [(品牌, 篇数)]，最近发过的品牌在前
    undated: int = 0            # 算不出发帖日期的几篇
    kind: str = KIND_OTHER
    group: str = ""

    def idle_days(self, today: date) -> Optional[int]:
        return (today - self.last_day).days if self.last_day else None


@dataclass
class Collected:
    entries: list               # 全部明细（发帖日期新的在前）
    projects: list              # [(table_id, 项目名)]
    blank_persona: int = 0      # 素人编号空着、没进明细的帖子
    failed: list = field(default_factory=list)       # 读表失败的项目
    no_column: list = field(default_factory=list)    # 表里没有「素人编号」这一列的项目


def collect(overview: summary.Overview, settings: Settings) -> Collected:
    out = Collected(entries=[], projects=[(p.table_id, p.label) for p in overview.projects])
    for project in overview.projects:
        if project.error or project.report_rows is None:
            out.failed.append(project.label)
            continue
        if project.columns is not None and summary.PERSONA_COLUMN not in project.columns:
            out.no_column.append(project.label)        # 页面上点名；不再算进「素人编号空着」
            continue
        for post in board.posts_of(project, settings):
            persona = persona_key(post.persona)
            if not persona:
                out.blank_persona += 1
                continue
            day = day_of(post.publish_ms)
            kind, fan = kind_of(persona)
            out.entries.append(Entry(
                code=code_of(persona, project.label, day), brand=project.label, persona=persona,
                day=day, table_id=project.table_id, platform=post.platform,
                post_url=post.post_url, record_url=post.record_url,
                inferred=post.publish_inferred, watched=post.watched, kind=kind, group=fan))
    out.entries.sort(key=lambda e: (e.day is None, -(e.day.toordinal() if e.day else 0),
                                    e.brand, e.persona))
    return out


def group(entries: list) -> list:
    """按素人合起来（顺序：最久没发的在前；没有日期的最后）。"""
    by: dict[str, list] = {}
    for entry in entries:
        by.setdefault(entry.persona, []).append(entry)
    people = []
    for persona, mine in by.items():
        days = [e.day for e in mine if e.day]
        brands: dict[str, list] = {}
        for entry in mine:
            brands.setdefault(entry.brand, []).append(entry.day)
        order = sorted(brands.items(), key=lambda kv: (
            -max((d.toordinal() for d in kv[1] if d), default=0), kv[0]))
        people.append(Person(persona=persona, posts=len(mine),
                             last_day=max(days) if days else None,
                             first_day=min(days) if days else None,
                             brands=[(brand, len(ds)) for brand, ds in order],
                             undated=len(mine) - len(days), kind=mine[0].kind, group=mine[0].group))
    people.sort(key=_last_key)
    return people


def _last_key(p: Person) -> tuple:
    return (p.last_day is None, p.last_day.toordinal() if p.last_day else 0, p.persona)


@dataclass
class Kinds:
    """每一类几个人、每个粉丝团几个人（筛选框上写着；按所有明细里的人数，不跟着筛选变）。"""

    people: dict                # 类型 → 人数
    groups: list                # [(粉丝团前缀, 人数)]，人多的在前
    off_list: list              # [(前缀, 人数)]：不在 FAN_GROUPS 上的粉丝团前缀


def kinds_of(collected: "Collected") -> Kinds:
    seen: dict[str, tuple] = {}
    for entry in collected.entries:
        seen.setdefault(entry.persona, (entry.kind, entry.group))
    people = {kind: 0 for kind in KINDS}
    groups: dict[str, int] = {}
    for kind, fan in seen.values():
        people[kind] = people.get(kind, 0) + 1
        if kind == KIND_FAN:
            groups[fan] = groups.get(fan, 0) + 1
    ranked = sorted(groups.items(), key=lambda kv: (-kv[1], kv[0]))
    return Kinds(people=people, groups=ranked,
                 off_list=[(g, n) for g, n in ranked if g not in FAN_GROUPS])


# ---------- 筛选 ----------

@dataclass(frozen=True)
class Query:
    view: str = VIEW_POSTS
    tables: tuple = ()          # 品牌（项目），空 = 全部
    start: str = ""             # 发帖明细：发帖日期从哪天
    end: str = ""               # 到哪天（含）
    before: str = ""            # 按素人：最近一次发帖早于这一天（不含这一天）
    idle: Optional[int] = None  # 按素人：至少 N 天没发（设了就不看 before）
    min_brands: Optional[int] = None
    text: str = ""              # 素人编号里有
    who: str = ""               # 就是这个素人（按人那一页点进发帖明细用，整格相同才算）
    sort: str = SORT_LAST
    kind: str = ""              # 纯素人 / 粉丝团 / 认不出，空 = 全部
    groups: tuple = ()          # 只看这几个粉丝团（勾了就是粉丝团）


def parse_query(params: dict) -> tuple[Query, list[str]]:
    def one(key: str) -> str:
        values = params.get(key) or [""]
        return (values[-1] or "").strip()

    problems = []
    view = one("view") if one("view") in VIEWS else VIEW_POSTS
    tables = []
    for value in params.get("t") or []:
        value = (value or "").strip()[:64]
        if value and value not in tables:
            tables.append(value)
    days = {}
    for key, word in (("from", "开始日期"), ("to", "结束日期"), ("before", "「早于」那一天")):
        value = one(key)
        if value and board.parse_day(value) is None:
            problems.append(f"{word}「{value[:20]}」看不懂，要写成 YYYY-MM-DD，没用上")
            value = ""
        days[key] = value
    if days["from"] and days["to"] and days["from"] > days["to"]:
        problems.append("开始日期晚于结束日期，两头对调了")
        days["from"], days["to"] = days["to"], days["from"]
    numbers = {}
    for key, word, low, high in (("idle", "「至少几天没发」", 1, MAX_DAYS),
                                 ("min_brands", "「至少发过几个品牌」", 1, 999)):
        value = None
        if one(key):
            try:
                value = int(one(key))
            except ValueError:
                value = None
            if value is None or not low <= value <= high:
                problems.append(f"{word}要填 {low}～{high} 的整数，没用上")
                value = None
        numbers[key] = value
    sort = one("sort") if one("sort") in PEOPLE_SORTS else SORT_LAST
    kind = one("kind")
    if kind and kind not in KINDS:
        problems.append(f"类型「{kind[:20]}」看不懂，按全部看")
        kind = ""
    groups = []
    for value in params.get("g") or []:
        value = persona_key(value or "")[:MAX_TEXT]
        if value and value not in groups:
            groups.append(value)
    if groups and kind != KIND_FAN:
        if kind:
            problems.append(f"勾了粉丝团，类型按「{KINDS[KIND_FAN]}」看")
        kind = KIND_FAN
    return Query(view=view, tables=tuple(tables[:200]), start=days["from"], end=days["to"],
                 before=days["before"], idle=numbers["idle"], min_brands=numbers["min_brands"],
                 text=one("q")[:MAX_TEXT], who=persona_key(one("who"))[:MAX_TEXT],
                 sort=sort, kind=kind, groups=tuple(groups[:200])), problems


def query_params(query: Query) -> list[tuple[str, str]]:
    out = [("view", query.view)]
    out += [("t", t) for t in query.tables]
    if query.kind:
        out.append(("kind", query.kind))
    out += [("g", g) for g in query.groups]
    for key, value in (("from", query.start), ("to", query.end), ("before", query.before),
                       ("q", query.text), ("who", query.who)):
        if value:
            out.append((key, value))
    for key, value in (("idle", query.idle), ("min_brands", query.min_brands)):
        if value is not None:
            out.append((key, str(value)))
    if query.sort != SORT_LAST:
        out.append(("sort", query.sort))
    return out


@dataclass
class Found:
    view: str
    entries: list               # 发帖明细（view=posts 时）
    people: list                # 按素人（view=people 时）
    collected: Collected
    undated_people: int = 0     # 按日期筛人时，一篇有日期的都没有、没算进来的人
    undated_entries: int = 0    # 按日期筛明细时，没有发帖日期、没算进来的帖子
    kinds: Optional[Kinds] = None   # 每一类几个人（不跟着筛选变）


def _kind_ok(query: Query, kind: str, group: str) -> bool:
    if query.kind and kind != query.kind:
        return False
    return not query.groups or group in query.groups


def search(overview: summary.Overview, settings: Settings, query: Query, *,
           now_ms: int) -> Found:
    collected = collect(overview, settings)
    kinds = kinds_of(collected)
    wanted = set(query.tables)
    text = persona_key(query.text).lower()
    if query.view == VIEW_POSTS:
        start, end = board.parse_day(query.start), board.parse_day(query.end)
        out, undated = [], 0
        for entry in collected.entries:
            if wanted and entry.table_id not in wanted:
                continue
            if text and text not in entry.persona.lower():
                continue
            if query.who and entry.persona != query.who:
                continue
            if not _kind_ok(query, entry.kind, entry.group):
                continue
            if start or end:
                if entry.day is None:
                    undated += 1
                    continue
                if (start and entry.day < start) or (end and entry.day > end):
                    continue
            out.append(entry)
        return Found(view=VIEW_POSTS, entries=out, people=[], collected=collected,
                     undated_entries=undated, kinds=kinds)
    today = board.today(now_ms)
    before = board.parse_day(query.before)
    if query.idle:
        before = today - timedelta(days=query.idle - 1)
    people, undated = [], 0
    in_wanted = {e.persona for e in collected.entries if e.table_id in wanted}
    for person in group(collected.entries):
        if wanted and person.persona not in in_wanted:
            continue
        if text and text not in person.persona.lower():
            continue
        if query.who and person.persona != query.who:
            continue
        if not _kind_ok(query, person.kind, person.group):
            continue
        if query.min_brands and len(person.brands) < query.min_brands:
            continue
        if before:
            if person.last_day is None:
                undated += 1
                continue
            if person.last_day >= before:
                continue
        people.append(person)
    if query.sort == SORT_POSTS:
        people.sort(key=lambda p: (-p.posts, _last_key(p)))
    elif query.sort == SORT_BRANDS:
        people.sort(key=lambda p: (-len(p.brands), _last_key(p)))
    return Found(view=VIEW_PEOPLE, entries=[], people=people, collected=collected,
                 undated_people=undated, kinds=kinds)


def cutoff(query: Query, now_ms: int) -> Optional[date]:
    """按素人那一页「最近一次发帖早于」实际用的那一天（给页面写清楚）。"""
    if query.idle:
        return board.today(now_ms) - timedelta(days=query.idle - 1)
    return board.parse_day(query.before)


# ---------- 导出 ----------

# 「类型」「粉丝团」两列加在最后（2026-12-08），前面几列的位置不变。
POSTS_HEAD = ("编号", "品牌", "素人编号", "发帖日期", "平台", "帖子链接", "发帖日期来源", "是否巡查",
              "表里这一行", "类型", "粉丝团")
PEOPLE_HEAD = ("素人编号", "最近发帖日期", "多少天没发", "发帖次数", "发过几个品牌", "品牌（篇数）",
               "最早发帖日期", "没有发帖日期的帖子", "类型", "粉丝团")


def brands_text(person: Person) -> str:
    return "、".join(f"{brand}({n})" for brand, n in person.brands)


def entry_cells(entry: Entry) -> list:
    return [entry.code, entry.brand, entry.persona, slash(entry.day),
            board.PLATFORMS.get(entry.platform, entry.platform), entry.post_url,
            ("" if entry.day is None else "按链接推（最早可能）" if entry.inferred else "表里"),
            "是" if entry.watched else "否", entry.record_url, KINDS.get(entry.kind, ""), entry.group]


def person_cells(person: Person, today: date) -> list:
    idle = person.idle_days(today)
    return [person.persona, slash(person.last_day), "" if idle is None else str(idle),
            str(person.posts), str(len(person.brands)), brands_text(person),
            slash(person.first_day), str(person.undated) if person.undated else "",
            KINDS.get(person.kind, ""), person.group]


def found_tsv(found: Found, now_ms: int) -> str:
    """「复制」：粘进飞书表格、Excel 一格一个值。发帖明细只要运营那张表的四列（编号、品牌、素人编号、
    发帖日期），按人那一页是人名单。不带表头，直接接在自己表格的最后一行下面。"""
    if found.view == VIEW_POSTS:
        rows = [[e.code, e.brand, e.persona, slash(e.day)] for e in found.entries]
    else:
        today = board.today(now_ms)
        rows = [person_cells(p, today)[:6] for p in found.people]
    return "\n".join("\t".join(board._tsv(v) for v in row) for row in rows)


def found_csv(found: Found, now_ms: int) -> str:
    if found.view == VIEW_POSTS:
        return board._csv(POSTS_HEAD, [entry_cells(e) for e in found.entries])
    today = board.today(now_ms)
    return board._csv(PEOPLE_HEAD, [person_cells(p, today) for p in found.people])


def found_json(found: Found, now_ms: int) -> dict[str, Any]:
    today = board.today(now_ms)
    return {
        "view": found.view,
        "entries": [{"code": e.code, "brand": e.brand, "persona": e.persona,
                     "day": e.day.isoformat() if e.day else None, "table_id": e.table_id,
                     "platform": e.platform, "post_url": e.post_url, "record_url": e.record_url,
                     "inferred": e.inferred, "watched": e.watched, "kind": e.kind,
                     "group": e.group} for e in found.entries],
        "people": [{"persona": p.persona, "posts": p.posts,
                    "last_day": p.last_day.isoformat() if p.last_day else None,
                    "first_day": p.first_day.isoformat() if p.first_day else None,
                    "idle_days": p.idle_days(today),
                    "brands": [{"brand": b, "posts": n} for b, n in p.brands],
                    "undated": p.undated, "kind": p.kind, "group": p.group} for p in found.people],
        "blank_persona": found.collected.blank_persona, "failed": found.collected.failed,
        "no_column": found.collected.no_column, "undated_people": found.undated_people,
        "undated_entries": found.undated_entries,
        "kinds": ({"people": found.kinds.people,
                   "groups": [{"group": g, "people": n} for g, n in found.kinds.groups]}
                  if found.kinds else None)}
