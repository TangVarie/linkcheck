"""「评论维护汇总」（监控面板 /upkeep，2026-12-17 加）：一个项目从「巡检留痕」启用起（或者选的
那几天里）巡查看过多少篇帖子的评论、检出多少条负面 / 竞品评论、发现之后标了几次「已处理」、
转交评论区「控评」几次、多少条负面后来没再扫到；再加业务表**此刻**的几样人工记录（「笔记状态」
里的「控评&置顶✅」「待删除竞品评论」，「已删除评论留底」里的截图）。结案时要的「巡查覆盖了多少篇、
删评控评各多少、处理过几次负面」从这里出。

**纯函数**：不读飞书、不写、不看钟。读数在 panel.Upkeep（只读、不花钱）。

口径（页面和 CSV 上都写着）：

* 留痕 2026-10-28 才上线，扫描记录只留 200 天（daily_report.RETENTION_DAYS）。启用之前的
  巡查、负面、处理都查不到，**不是 0**。
* 「巡查看过评论」= 留痕里有这一篇的扫描事件：那一轮评论页读成功了（runner 只在
  saw_negative_pool 时记）。篇按帖子键数（短链展开前后认作同一篇，和日报一个数法），
  次数按扫描事件数。
* 负面 / 竞品评论：只有命中「负面词」的才进留痕；机器只看第一页（开了的话加最新 10 条和楼中楼），
  条数是**下限**。按平台评论 ID 去重（同一篇登记了好几行也只算一次；帖子明细一行一份），
  按「首次扫到」（各行里最早那次）落在哪几天里筛（comment_handling）。
* 「此后没再扫到」：最后一次扫到之后，同一篇下一次查负面时它不在了。**可能是删了，也可能只是
  被挤出了第一页**，只能当删评的旁证。系统从来不记删评本身。
* 「发现负面后标已处理」：运营在面板上点「已处理」，**按帖子算**，不是删评那一刻；面板自己补的
  状态不算。次数 = 这一篇第一次检出负面之后点「已处理」的次数，点完又退回「待处理」（撤销）
  的那一下不算。检出早于选的日子、日子里才点的「已处理」照算。
* 「转交评论区」：2026-12-02 起面板上的按钮，留痕里是带 handoff 的「正在处理」，按期望动作
  （控评 / 补承接评）分开数。之前转交的没有记录。
* 业务表那几样是**此刻**的状态，不跟着选的日子走：「笔记状态」是人工打的（「控评&置顶✅」把
  控评和置顶算在一起），「已删除评论留底」数的是截图张数。表里没这一列就是「表里没有这一列」，不是 0。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time as dt_time, timedelta
from typing import Any, Optional

from . import board, comment_handling, daily_report, feishu, schema, summary
from .config import Settings
from .rows import Row

SHANGHAI = daily_report.SHANGHAI
DAY_MS = daily_report.DAY_MS
PATH = "/upkeep"

STATUS_COLUMN = "笔记状态"
# 「笔记状态」里的两个人工标记。模板里叫「控评&置顶✅」「待删除竞品评论」，线上有的表把 ✅ 去掉、
# 或者写成「控评/置顶」，所以按字认：带「控评」的、同时带「删除」和「评论」的。
CONTROL_WORD = "控评"
DELETE_WORDS = ("删除", "评论")
SHOTS_COLUMN = "已删除评论留底"
SHOTS_COLUMNS = (SHOTS_COLUMN, *schema.COLUMN_ALIASES.get(SHOTS_COLUMN, ()))
WANT_CONTROL = "control"
WANT_FOLLOW = "follow"
TITLE_CHARS = 40
# 「转交评论区」上线那天（docs/面板.md）。在那之前的日子里数到 0 是「那时还没有这个按钮」。
HANDOFF_SINCE = date(2026, 12, 2)


# ---------- 时间段 ----------

def parse_day(text: str, name: str) -> Optional[date]:
    text = (text or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"{name}要写成 2026-11-01 这样的日期") from None


def window(since: Optional[date], until: Optional[date]) -> tuple[Optional[int], Optional[int]]:
    """北京日期 → [起点当天 0 点, 终点次日 0 点)，两头都含。都不给 = 留痕里有的全部。"""
    def start(day: date) -> int:
        return int(datetime.combine(day, dt_time(0), SHANGHAI).timestamp() * 1000)

    since_ms = start(since) if since else None
    until_ms = start(until + timedelta(days=1)) if until else None
    if since_ms is not None and until_ms is not None and until_ms <= since_ms:
        raise ValueError("结束日期不能早于开始日期")
    return since_ms, until_ms


def day_text(ms: Optional[int]) -> str:
    if ms is None:
        return ""
    return datetime.fromtimestamp(ms / 1000, SHANGHAI).strftime("%Y-%m-%d")


def time_text(ms: Optional[int]) -> str:
    if ms is None:
        return ""
    return datetime.fromtimestamp(ms / 1000, SHANGHAI).strftime("%Y-%m-%d %H:%M")


# ---------- 业务表此刻的样子 ----------

@dataclass
class PostInfo:
    persona: str = ""
    title: str = ""
    link: str = ""
    monitored: Optional[bool] = None       # None = 表里没有「是否巡查」这一列
    tags: tuple = ()                       # 「笔记状态」的选项
    shots: Optional[int] = None            # 「已删除评论留底」里几张图；None = 没这一列


@dataclass
class TableFacts:
    posts: dict = field(default_factory=dict)      # record_id → PostInfo（有链接的行）
    has_monitoring: bool = False
    status_column: str = ""                        # "" = 表里没有「笔记状态」
    shots_column: str = ""                         # "" = 表里没有「已删除评论留底」（或它的别名）


def shots_column(known) -> str:
    return next((c for c in SHOTS_COLUMNS if c in known), "")


def wanted_columns(known, settings: Settings, label_column: str = "") -> list[str]:
    """按需读业务表时请求哪几列：只请求表里真有的（按名字请求不存在的列，整个 search 报错）。"""
    f = settings.fields
    picked = summary.pick_label_column(set(known), label_column)
    names = (f.link, f.monitoring, summary.PERSONA_COLUMN, picked, STATUS_COLUMN, shots_column(known))
    return [c for c in dict.fromkeys(names) if c and c in known]


def is_control(tag: str) -> bool:
    return CONTROL_WORD in tag


def is_delete(tag: str) -> bool:
    return all(w in tag for w in DELETE_WORDS)


def _shots(value: Any) -> int:
    """附件列一格几张图。读回来是 [{file_token, name, …}, …]，别的形状一律 0。"""
    if not isinstance(value, list):
        return 0
    return sum(1 for item in value if isinstance(item, dict) and (item.get("file_token") or item.get("name")))


def table_facts(records: list, known, settings: Settings, label_column: str = "") -> TableFacts:
    """业务表 search 回来的行 → TableFacts。**纯函数。**

    ⚠️ 「是否巡查」没勾的格子飞书不返回（和 panel._collect_one 同一条）：表里有这一列时，格子不在 = 没勾。"""
    known = set(known)
    f = settings.fields
    picked = summary.pick_label_column(known, label_column)
    shots_col = shots_column(known)
    facts = TableFacts(has_monitoring=f.monitoring in known,
                       status_column=STATUS_COLUMN if STATUS_COLUMN in known else "",
                       shots_column=shots_col)
    for record in records or []:
        if not isinstance(record, dict):
            continue
        cells = record.get("fields") or {}
        link_cell = feishu.read_text(cells.get(f.link)).strip()
        if not link_cell:
            continue
        record_id = str(record.get("record_id") or "")
        row = Row(record_id=record_id, link_cell=link_cell)
        title = " ".join(summary.row_label(row, cells, settings, picked).split())
        if len(title) > TITLE_CHARS:
            title = title[: TITLE_CHARS - 1] + "…"
        facts.posts[record_id] = PostInfo(
            persona=feishu.read_text(cells.get(summary.PERSONA_COLUMN)).strip(),
            title=title,
            link=row.parsed.url or link_cell,
            monitored=(feishu.read_bool(cells.get(f.monitoring)) if facts.has_monitoring else None),
            tags=tuple(t.strip() for t in feishu.read_multi_select(cells.get(STATUS_COLUMN)) if t.strip())
            if facts.status_column else (),
            shots=_shots(cells.get(shots_col)) if shots_col else None)
    return facts


# ---------- 汇总 ----------

@dataclass
class Totals:
    """一个项目一份。None = 不知道（表没读到、没这一列），页面和 CSV 上写原因，不写 0。"""
    label: str
    table_id: str
    since_ms: Optional[int] = None
    until_ms: Optional[int] = None
    started_ms: Optional[int] = None       # 留痕启用时刻；None = 还没启用
    # 业务表此刻
    table_posts: Optional[int] = None
    monitored: Optional[int] = None
    control_tagged: Optional[int] = None
    delete_tagged: Optional[int] = None
    shots: Optional[int] = None
    shot_posts: Optional[int] = None
    # 留痕（选的日子里）
    patrolled_posts: int = 0
    patrol_times: int = 0
    negative_comments: int = 0
    negative_posts: int = 0
    gone_comments: int = 0
    handled_posts: int = 0
    handled_clicks: int = 0
    open_posts: int = 0
    control_handoffs: int = 0
    control_posts: int = 0
    follow_handoffs: int = 0
    follow_posts: int = 0
    gaps: int = 0
    notes: list = field(default_factory=list)


@dataclass
class PostLine:
    """帖子明细一行（CSV）：一个飞书行一行。同一行换过链接的，几篇的数合在这一行里。"""
    record_id: str
    info: PostInfo
    patrol_times: int = 0
    first_patrol_ms: Optional[int] = None
    last_patrol_ms: Optional[int] = None
    negative_comments: int = 0
    gone_comments: int = 0
    first_negative_ms: Optional[int] = None
    handled_clicks: int = 0
    first_handled_ms: Optional[int] = None
    control_handoffs: int = 0
    follow_handoffs: int = 0
    in_table: bool = True


@dataclass
class Found:
    """panel.Upkeep.get 的结果。error 非空 = 留痕没读到，一个数都不给（不拿业务表那几样凑一页）。"""
    items: list = field(default_factory=list)      # [(Totals, [PostLine])]，按监控清单的顺序
    error: str = ""
    warning: str = ""
    as_of: float = 0.0                             # 留痕是几点读的（秒）


def _in(at: int, since_ms: Optional[int], until_ms: Optional[int]) -> bool:
    return (since_ms is None or at >= since_ms) and (until_ms is None or at < until_ms)


def _effective_resolves(statuses: list[tuple[int, Optional[str], str, str]]) -> list[tuple[int, Optional[str]]]:
    """一个飞书行的人工状态（按时刻排好）→ 算数的「已处理」[(时刻, 帖子键)]。

    点完「已处理」、下一下（同一篇）是退回「待处理」的，那是撤销，不算。之后又「正在处理」再「已处理」
    的（复开后又处理了一轮）照算。"""
    out = []
    for index, (at, post, state, _handoff) in enumerate(statuses):
        if state != "resolved":
            continue
        following = next((s for s in statuses[index + 1:]
                          if s[1] is None or post is None or s[1] == post), None)
        if following is not None and following[2] == "pending":
            continue
        out.append((at, post))
    return out


def summarize(label: str, table_id: str, events: list, *, facts: Optional[TableFacts],
              ledger_rows: Optional[dict] = None, accumulating: bool = False,
              since_ms: Optional[int] = None, until_ms: Optional[int] = None,
              ) -> tuple[Totals, list[PostLine]]:
    """一张表的留痕事件（扫描 + 处理状态 + 启用 + 缺口，别的表的事件会被筛掉）+ 业务表此刻 →
    (这个项目的汇总, 帖子明细)。**纯函数。** facts=None：业务表这一趟没读到，那几样写「不知道」。"""
    totals = Totals(label=label, table_id=table_id, since_ms=since_ms, until_ms=until_ms)
    unique = {daily_report.event_key(e): e for e in events or []
              if isinstance(e, dict) and str(e.get("table_id") or "") == table_id
              and comment_handling._ms(e.get("at")) is not None}
    mine = list(unique.values())
    aliases = comment_handling._alias_map(mine)
    totals.started_ms = min((e["at"] for e in mine if e.get("type") == "coverage"), default=None)
    totals.gaps = sum(1 for e in mine if e.get("type") == "gap"
                      and (e.get("history")
                           or ((since_ms is None or e.get("end", e["at"]) >= since_ms)
                               and (until_ms is None or e["at"] < until_ms))))

    lines: dict[str, PostLine] = {}
    posts = facts.posts if facts is not None else {}

    def line(record_id: str) -> PostLine:
        found = lines.get(record_id)
        if found is None:
            info = posts.get(record_id)
            found = lines[record_id] = PostLine(record_id, info or PostInfo(),
                                                in_table=info is not None or facts is None)
        return found

    # 巡查看过评论
    patrolled: set[str] = set()
    for scan in mine:
        if scan.get("type") != "scan" or not _in(scan["at"], since_ms, until_ms):
            continue
        totals.patrol_times += 1
        patrolled.add(comment_handling._post_of(scan, aliases))
        entry = line(str(scan.get("record_id") or ""))
        entry.patrol_times += 1
        entry.first_patrol_ms = min(filter(None, (entry.first_patrol_ms, scan["at"])))
        entry.last_patrol_ms = max(entry.last_patrol_ms or 0, scan["at"])
    totals.patrolled_posts = len(patrolled)

    # 负面 / 竞品评论（按首次扫到筛）。collect_comments 一行一份（同一篇登记了两行就各一份）：
    # 帖子明细照行数；项目合计按「帖子 + 评论」去重，首次扫到取各行里最早的，
    # 「没再扫到」= 它最后一次被扫到（各行里最晚那次）之后，这一篇（不管哪一行）又查了负面、它不在了；
    # 攒负面的表标了已处理之后不再留痕，那之后的「不在」看不出、不算（同 collect_comments）。
    # 哪一行标了已处理就算这一条处理过。
    everything = comment_handling.collect_comments(mine, ledger_rows=ledger_rows, accumulating=accumulating)
    comments = comment_handling.within(everything, since_ms, until_ms)
    for c in comments:
        entry = line(c["record_id"])
        entry.negative_comments += 1
        entry.gone_comments += int(c["gone_ms"] is not None)
        entry.first_negative_ms = min(filter(None, (entry.first_negative_ms, c["first_seen_ms"])))
    same: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for c in everything:
        same[(c["post"], c["key"])].append(c)
    post_checks: dict[str, list[int]] = defaultdict(list)
    for scan in mine:
        if scan.get("type") == "scan" and scan.get("negative_checked", True):
            post_checks[comment_handling._post_of(scan, aliases)].append(scan["at"])
    open_posts: set[str] = set()
    negative_posts: set[str] = set()
    for (post, _key), rows in same.items():
        if not _in(min(c["first_seen_ms"] for c in rows), since_ms, until_ms):
            continue
        totals.negative_comments += 1
        last = max((c["last_seen_ms"] for c in rows if c["last_seen_ms"] is not None), default=None)
        if last is not None:
            gone = min((at for at in post_checks.get(post, ()) if at > last), default=None)
            handled = min((c["handled_ms"] for c in rows if c["handled_ms"] is not None), default=None)
            if gone is not None and accumulating and handled is not None and gone > handled:
                gone = None
            totals.gone_comments += int(gone is not None)
        negative_posts.add(post)
        if all(c["handled_ms"] is None for c in rows):
            open_posts.add(post)
    totals.negative_posts = len(negative_posts)
    totals.open_posts = len(open_posts)
    # 「发现负面后标已处理」看的是这一行这一篇**任何时候**第一次检出负面（不只是选的日子里检出的）：
    # 周一检出、周二标已处理，只看周二也算周二处理了一次。
    by_post: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for c in everything:
        by_post[(c["record_id"], c["post"])].append(c)

    # 人工状态：发现负面后的「已处理」、转交评论区
    statuses: dict[str, list] = defaultdict(list)
    for e in mine:
        if e.get("type") == "status" and not e.get("auto"):
            post = comment_handling._post_of(e, aliases) if e.get("post_key") else None
            statuses[str(e.get("record_id") or "")].append(
                (e["at"], post, str(e.get("state") or ""), str(e.get("handoff") or "")))
    handled_posts: set[str] = set()
    control_posts: set[str] = set()
    follow_posts: set[str] = set()
    for record_id, items in statuses.items():
        items.sort(key=lambda s: s[0])
        firsts = {post: min(c["first_seen_ms"] for c in found)
                  for (rid, post), found in by_post.items() if rid == record_id}
        for at, post in _effective_resolves(items):
            if not _in(at, since_ms, until_ms):
                continue
            hit = [p for p, first in firsts.items() if (post is None or p == post) and at >= first]
            if not hit:
                continue
            totals.handled_clicks += 1
            handled_posts.update(hit)
            entry = line(record_id)
            entry.handled_clicks += 1
            entry.first_handled_ms = min(filter(None, (entry.first_handled_ms, at)))
        for at, post, state, handoff in items:
            if state != "processing" or not handoff or not _in(at, since_ms, until_ms):
                continue
            key = post or f"row:{record_id}"
            if handoff == WANT_CONTROL:
                totals.control_handoffs += 1
                control_posts.add(key)
                line(record_id).control_handoffs += 1
            elif handoff == WANT_FOLLOW:
                totals.follow_handoffs += 1
                follow_posts.add(key)
                line(record_id).follow_handoffs += 1
    totals.handled_posts = len(handled_posts)
    totals.control_posts = len(control_posts)
    totals.follow_posts = len(follow_posts)

    # 业务表此刻
    if facts is not None:
        totals.table_posts = len(posts)
        if facts.has_monitoring:
            totals.monitored = sum(1 for p in posts.values() if p.monitored)
        if facts.status_column:
            totals.control_tagged = sum(1 for p in posts.values() if any(is_control(t) for t in p.tags))
            totals.delete_tagged = sum(1 for p in posts.values() if any(is_delete(t) for t in p.tags))
        if facts.shots_column:
            totals.shots = sum(p.shots or 0 for p in posts.values())
            totals.shot_posts = sum(1 for p in posts.values() if p.shots)
        for record_id, info in posts.items():
            if (info.shots or any(is_control(t) or is_delete(t) for t in info.tags)) and record_id not in lines:
                line(record_id)
        if not facts.status_column:
            totals.notes.append(f"表里没有「{STATUS_COLUMN}」这一列，「控评&置顶✅」「待删除竞品评论」数不了。")
        if not facts.shots_column:
            totals.notes.append(f"表里没有「{SHOTS_COLUMN}」这一列，删评截图数不了。")
    if totals.started_ms is None:
        totals.notes.append("这个项目在「巡检留痕」里还没有启用记录：巡查、负面、处理都查不到，不是 0。")
    elif since_ms is None or since_ms < totals.started_ms:
        totals.notes.append(f"留痕从 {time_text(totals.started_ms)} 开始，之前的巡查、负面、处理查不到。")
    if totals.gaps:
        totals.notes.append(f"留痕有 {totals.gaps} 处缺口（分片读不出来，或处理状态没写进去），数可能偏少。")
    ordered = sorted(lines.values(), key=lambda p: (
        min(filter(None, (p.first_patrol_ms, p.first_negative_ms)), default=float("inf")), p.record_id))
    return totals, ordered


# ---------- 输出 ----------

def _n(value: Optional[int], unknown: str = "不知道") -> str:
    return unknown if value is None else str(value)


SUMMARY_HEAD = (
    "项目", "统计起点", "统计截止", "留痕启用",
    "表里帖子数（此刻）", "勾了是否巡查（此刻）",
    "巡查看过评论的篇数", "巡查看评论次数",
    "检出负面/竞品评论条数", "涉及帖子篇数", "其中此后没再扫到的条数（删评旁证）",
    "发现负面后标过已处理的篇数", "发现负面后标已处理次数", "还有负面没标已处理的篇数",
    "转交评论区·控评次数", "转交评论区·控评篇数", "转交评论区·补承接评次数", "转交评论区·补承接评篇数",
    "笔记状态标控评&置顶的篇数（此刻）", "笔记状态标待删除竞品评论的篇数（此刻）",
    "已删除评论留底截图张数（此刻）", "有删评截图的篇数（此刻）",
    "留痕缺口", "说明")


def summary_cells(t: Totals, now_ms: int) -> list:
    no_column = "表里没有这一列"
    unknown = "业务表没读到" if t.table_posts is None else no_column
    journal = [t.patrolled_posts, t.patrol_times,
               t.negative_comments, t.negative_posts, t.gone_comments,
               t.handled_posts, t.handled_clicks, t.open_posts,
               t.control_handoffs, t.control_posts, t.follow_handoffs, t.follow_posts]
    if t.started_ms is None:
        # 没启用留痕：那些数不是 0，是查不到。
        journal = ["还没留痕"] * len(journal)
    return [
        t.label, day_text(t.since_ms) or (day_text(t.started_ms) or "留痕启用起"),
        day_text((t.until_ms - 1) if t.until_ms is not None else now_ms),
        time_text(t.started_ms) or "还没启用",
        _n(t.table_posts, "业务表没读到"),
        _n(t.monitored, unknown),
        *journal,
        _n(t.control_tagged, unknown), _n(t.delete_tagged, unknown),
        _n(t.shots, unknown), _n(t.shot_posts, unknown),
        t.gaps, " ".join(t.notes)]


POSTS_HEAD = (
    "项目", "素人编号", "帖子标题", "帖子链接", "飞书行ID", "勾了是否巡查（此刻）", "笔记状态（此刻）",
    "已删除评论留底截图张数（此刻）", "巡查看评论次数", "最早一次看评论", "最近一次看评论",
    "检出负面/竞品评论条数", "其中此后没再扫到", "首次发现负面", "发现负面后标已处理次数",
    "首次标已处理", "转交评论区·控评次数", "转交评论区·补承接评次数", "备注")


def post_cells(label: str, p: PostLine) -> list:
    info = p.info
    return [label, info.persona, info.title, info.link, p.record_id,
            "" if info.monitored is None else ("是" if info.monitored else "否"),
            "、".join(info.tags), "" if info.shots is None else info.shots,
            p.patrol_times, time_text(p.first_patrol_ms), time_text(p.last_patrol_ms),
            p.negative_comments, p.gone_comments, time_text(p.first_negative_ms),
            p.handled_clicks, time_text(p.first_handled_ms), p.control_handoffs, p.follow_handoffs,
            "" if p.in_table else "表里已经没有这一行（删了，或者链接清空了）"]


def summary_csv(totals: list[Totals], now_ms: int) -> str:
    return board._csv(SUMMARY_HEAD, [summary_cells(t, now_ms) for t in totals])


def posts_csv(found: list[tuple[Totals, list[PostLine]]]) -> str:
    return board._csv(POSTS_HEAD, [post_cells(t.label, p) for t, lines in found for p in lines])


def summary_text(t: Totals, now_ms: int) -> str:
    """一个项目一段话，结案报告里直接用。数字后面带口径，不另外解释也不会被读错。"""
    # 选的日子早于留痕启用：起点写留痕真正开始那天，说明里再写一句（下面的 caveats）。
    since = day_text(max((ms for ms in (t.since_ms, t.started_ms) if ms is not None), default=None))
    until = day_text((t.until_ms - 1) if t.until_ms is not None else now_ms)
    if t.started_ms is None:
        head = f"{t.label}：「巡检留痕」里还没有这个项目的记录，巡查、负面、处理查不到。"
    else:
        head = (f"{t.label}（{since} 至 {until}）：巡查看过 {t.patrolled_posts} 篇帖子的评论，"
                f"共 {t.patrol_times} 次；检出负面/竞品评论 {t.negative_comments} 条，涉及 "
                f"{t.negative_posts} 篇；发现负面后在面板标「已处理」{t.handled_posts} 篇、"
                f"{t.handled_clicks} 次，还有 {t.open_posts} 篇有负面没标；"
                f"转交评论区控评 {t.control_handoffs} 次（{t.control_posts} 篇）、补承接评 "
                f"{t.follow_handoffs} 次；其中 {t.gone_comments} 条负面后来没再扫到（可能被删，"
                "也可能被挤出评论第一页）。")
    parts = []
    if t.table_posts is not None:
        parts.append(f"表里帖子 {t.table_posts} 篇" + (f"，在巡查 {t.monitored} 篇" if t.monitored is not None else ""))
        if t.control_tagged is not None:
            parts.append(f"「笔记状态」标「控评&置顶」{t.control_tagged} 篇、「待删除竞品评论」{t.delete_tagged} 篇")
        if t.shots is not None:
            parts.append(f"「已删除评论留底」截图 {t.shots} 张（{t.shot_posts} 篇）")
    tail = ("此刻" + "；".join(parts) + "。") if parts else ""
    # 留痕从几点开始、有缺口、业务表没读到这些说明跟着这段话走：贴进结案报告不能当整段日子的全数。
    caveats = [n for n in t.notes if not (t.started_ms is None and "还没有启用记录" in n)]
    return head + tail + (("说明：" + "".join(caveats)) if caveats else "")
