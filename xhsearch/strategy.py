"""策略面板（/strategy）：项目条 + 清单①「爆了没置顶、置顶掉了」。**纯函数，不发请求。**

读的是面板缓存里那份 Overview（panel.Cache，有人看时 60 秒一趟），不另读飞书、不写任何东西：
每个项目的 `report_rows` 是读表时 `summary.build_snapshot` 顺手攒下的，和日报、结算是同一份行，
这里只是换个方式摆出来。

口径都是现成的，不在这里另写一套：

* 「爆」= 流量状态里有「爆贴」或「大爆」这两个**精确的选项名**（`summary.flag_tests` 的
  hot / super_hot，日报那五样用的就是它）。「爆贴预备」「爆帖预备」「伪爆贴」名字不一样，进不来。
* 置顶状态的三个值取 `settings.pin_status`（`config.PinStatus`）。只有小红书判置顶（机器对
  抖音行不写这一列）；抖音的爆贴不进名单，每个项目另说一句有几篇。
* 归档线 = `ReportRow.past_line`：读表时按**这张表自己**的归档天数算的（`Row.past_archive_line`
  → `RefreshTiers.interval_hours_for_age`，按完整天数，满 30 天整还算 30 天内）。在「老帖继续查」
  名单上的老帖照常在查，和面板主页一样不算已归档。
* 只算勾了「是否巡查」的行（`ReportRow.adhoc` 为假）；按表行数，不按帖子去重（和日报一个口径）。
* 项目条上「置顶掉了」和清单①一个范围：归档线内的小红书爆贴里置顶掉了的（就是这个项目「补置顶」
  那几行）。日报那个数（`summary.report_flags`，全表：含已归档、没爆的、手填了的抖音行）另记在
  `pin_lost_all`，页面上数不一样时用小字写在旁边。失效、风控只有日报那一个数（全表）。
* 发布第几天：表里填了发布时间就是一个数；没填、按链接 ID 推的只知道一个范围——最晚可能是
  `line_publish_ms`（归档线按它算），最早可能是链接 ID 的时刻——两头都写（`PinRow.age_span`）。
* 「爆了没置顶」（日报第六样，`summary.flag_tests` 的 no_pin / no_pin_archived）= 清单①里
  「安排置顶」的那几行（置顶状态「无置顶」）；「补置顶」的那几行是「置顶掉了」，不算在里面。
* 项目条「比上次结算新出现」：此刻的名单（`summary.report_flags`）减去上一次结算（北京时间 16:00，
  `PeriodCloses` 记的）的名单，用的是日报、结算同一个函数 `daily_report.new_flags`，所以和日报
  当期预览（还没结算的那一期）的「上一期结算后新出现」是同一个数（全表，不只是线内的小红书爆贴）。
  16:00 以后日报默认打开刚结算的那一期，那一期比的是再前一次结算，和这里不是同一个数。
* 项目条「已归档没置顶或掉了」、红字、「其他项目」那一句、页头那一句数的是清单①两样合起来
  （无置顶 + 置顶掉了）；日报第六样「爆了没置顶」只是无置顶那一样，页面上两种说法分开写。

「该查没查」：一行此刻的间隔（这张表自己的分层间隔，`ReportRow.interval_hours`）再加
OVERDUE_GRACE_HOURS 还没查过，就算。从没查过的行不算（刚贴进表、cron 五分钟内会来）；
不再自动查的行（已归档、没有发布时间）也不算。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from . import daily_report, summary
from .config import Settings

XHS = "xhs"
DOUYIN = "douyin"

# 比这张表自己的间隔多出这么多小时还没查，项目条上标红（计划 §3）。
OVERDUE_GRACE_HOURS = 12
# 项目条「近 N 天发」；近 QUIET_DAYS 天一篇没发的项目挪到最下面「其他项目」。
RECENT_DAYS = 7
QUIET_DAYS = 30
# 清单①「下一步」那一格只写这两个固定词。
NEXT_PIN = "安排置顶"
NEXT_REPIN = "补置顶"

_DAY_MS = 86_400_000
_HOUR_MS = 3_600_000


@dataclass
class PinRow:
    """清单①的一行：一篇小红书爆贴，置顶状态是「置顶掉了」或「无置顶」。"""

    project: str
    table_id: str
    record_id: str
    record_url: str
    persona: str
    post_url: str
    level: str                  # 「爆贴」或「大爆」（settings 里的名字）
    pin_status: str
    next_step: str              # NEXT_REPIN / NEXT_PIN
    comment_count: Optional[int]
    checked_ms: Optional[int]   # 这一行最近一次检查（「最近检查时间」）
    publish_ms: Optional[int]   # 表里的发布时间；没填 = 链接 ID 的时刻（最早可能）
    publish_inferred: bool      # 表里没填发布时间，按链接 ID 推的
    archived: bool              # 过了归档线、不在「老帖继续查」名单上
    kept: bool                  # 过了归档线、在名单上（照常在查）
    # 归档线用的发布时刻（Row.schedule_publish_ms：没填时是最晚可能的那一刻）。None = 同 publish_ms。
    line_publish_ms: Optional[int] = None
    overdue: bool = False       # 这一行按它自己的间隔该查没查（见 overdue()）

    def age_days(self, now_ms: int) -> Optional[int]:
        """发布第几天，和归档线同一个算法（完整天数，刚发是第 0 天；按 line_publish_ms）。
        推出来的行这是**最小**的可能值，见 age_span。算不出或在未来 = None。"""
        return _whole_days(self.line_publish_ms if self.line_publish_ms is not None
                           else self.publish_ms, now_ms)

    def age_span(self, now_ms: int) -> Optional[tuple[int, int]]:
        """（最小, 最大）可能的「第几天」。表里填了发布时间的两个一样；按链接 ID 推的，最小那头
        按最晚可能的发布时刻（归档线也按它判，所以线内的行最小那头一定不过线），最大那头按链接 ID
        的时刻（可能已经过了线）。算不出 = None。"""
        low = self.age_days(now_ms)
        if low is None:
            return None
        high = _whole_days(self.publish_ms, now_ms)
        return (low, max(low, high if high is not None else low))


@dataclass
class StaleRow:
    """项目里该查没查的一行。页头那块「数是旧的」逐行列出它的素人编号和「表里这一行」：
    这一行不一定在清单①里（置顶好好的、没爆的都不在），不列出来读的人没地方点。"""

    record_id: str
    record_url: str
    persona: str
    checked_ms: Optional[int]


def _whole_days(published_ms: Optional[int], now_ms: int) -> Optional[int]:
    if published_ms is None or now_ms < published_ms:
        return None
    return (now_ms - published_ms) // _DAY_MS


@dataclass
class ProjectLine:
    """项目条上的一行。None = 表里缺那一列，算不出（写「待核实」，不写 0）。"""

    label: str
    table_id: str
    table_url: str = ""
    error: str = ""
    archive_days: int = 30
    refresh_text: str = ""
    refresh_custom: bool = False
    rows: int = 0
    posted_recent: int = 0      # 近 RECENT_DAYS 天发的（行）
    posted_quiet_window: int = 0  # 近 QUIET_DAYS 天发的（行）
    hot: Optional[int] = None   # 归档线内的小红书爆贴 / 大爆
    pinned: Optional[int] = None  # 其中「置顶成功」
    pin_blank: int = 0          # 其中置顶状态空着（机器还没判过）
    unpinned: int = 0           # 清单①线内那一块里这个项目的行数
    unpinned_archived: int = 0  # 清单①已归档那一块里这个项目的行数
    douyin_hot: int = 0         # 归档线内的抖音爆贴 / 大爆
    douyin_hot_archived: int = 0
    # 归档线内的小红书爆贴里「置顶掉了」的（= 清单①线内这个项目「补置顶」的行数）。
    pin_lost: Optional[int] = None
    pin_lost_archived: int = 0  # 清单①已归档那一块里「补置顶」的
    pin_lost_all: Optional[int] = None  # 以下五个就是日报的数（summary.report_flags，全表）
    link_dead: Optional[int] = None
    risk: Optional[int] = None
    no_pin: Optional[int] = None        # 日报第六样：归档线内爆了没置顶（= 线内「安排置顶」的行数）
    no_pin_archived: Optional[int] = None  # 已归档那一块里「安排置顶」的行数
    # 比上一次结算新出现几行：{FLAG_KEYS 的键: 行数或 None}（daily_report.new_flags）。
    # None = 上一次结算的名单没有（没记下、还在记、表这一趟没读全），写「待核实」。
    new: Optional[dict] = None
    latest_checked_ms: Optional[int] = None
    overdue_rows: int = 0
    # 该查没查的那几行（overdue_rows 数的就是它们），最久没查的在前。
    overdue_list: list[StaleRow] = field(default_factory=list)
    auto_rows: int = 0          # 机器还会自己去查的行（有间隔的：线内的、名单上的老帖）

    @property
    def open_items(self) -> int:
        """还挂着要处理的：清单①两块、置顶掉了、失效、风控。"""
        return (self.unpinned + self.unpinned_archived + (self.pin_lost_all or 0)
                + (self.link_dead or 0) + (self.risk or 0))

    @property
    def pin_lost_elsewhere(self) -> int:
        """日报数了、清单①两块都没有的「置顶掉了」：没爆的、抖音行上手填的、标签列缺的。"""
        listed = (self.pin_lost or 0) + self.pin_lost_archived
        return max(0, (self.pin_lost_all or 0) - listed)


@dataclass
class Board:
    """整页：项目条（最近有发帖的 / 其他项目 / 什么都没有的名字）+ 清单①两块。
    其他项目 = 近 30 天没发帖，但挂着要处理的行、线内爆贴的置顶状态还空着、缺列，或者有行该查没查；
    quiet 只是名字。"""

    as_of_ms: int
    projects: list[ProjectLine] = field(default_factory=list)
    others: list[ProjectLine] = field(default_factory=list)
    quiet: list[str] = field(default_factory=list)
    live: list[PinRow] = field(default_factory=list)
    archived: list[PinRow] = field(default_factory=list)
    # 数据不全的项目（项目名, 缺什么）：表没读全、缺「流量状态」或「置顶状态」那一列。
    # 这些项目的行进不了清单①，所以清单空着不等于「没有爆了没置顶的」，页面要说明。
    incomplete: list[tuple[str, str]] = field(default_factory=list)
    # 「比上次结算新出现」比的是哪一次结算（毫秒）；None = 面板没接结算记录（没配登记表）。
    close_ms: Optional[int] = None
    # 那一次结算刚过、面板还在记（或刚起来还没读进来）：没有名单不等于没记下。
    close_settling: bool = False


@dataclass
class LastClose:
    """上一次结算（北京时间 16:00）面板记下的东西（panel.PeriodCloses.get_flags）。panel 取好传进来，
    build 只读它。records：{table_id: 那一次记下的 {at, n, new, ids}}，没记下的表不在里面。"""

    at_ms: int
    records: dict = field(default_factory=dict)
    settling: bool = False


def hot_level(row: Any, settings: Settings, tests: Optional[dict] = None) -> str:
    """这一行是爆贴还是大爆（settings 里的名字）；都不是 = 空串。
    判法就是日报那五样的 hot / super_hot（summary.flag_tests；一页里判很多行时把它传进来，
    不用每行重建一次）。同一行只该挂一档，真两个都挂着时报高的那一档。"""
    tests = tests or summary.flag_tests(settings)
    if tests["super_hot"](row):
        return settings.tags.super_hot
    if tests["hot"](row):
        return settings.tags.hot
    return ""


def next_step(pin_status: str, settings: Settings) -> str:
    """清单①「下一步」：置顶掉了 → 补置顶；无置顶 → 安排置顶；别的（置顶成功、空着）不进名单 = 空串。"""
    if pin_status == settings.pin_status.pinned_lost:
        return NEXT_REPIN
    if pin_status == settings.pin_status.never_pinned:
        return NEXT_PIN
    return ""


def overdue(row: Any, now_ms: int) -> bool:
    """这一行按它自己的间隔该查了、又多过了 OVERDUE_GRACE_HOURS 还没查。"""
    interval = row.interval_hours
    checked = row.last_checked_ms
    if interval is None or checked is None:
        return False
    return now_ms - checked > (interval + OVERDUE_GRACE_HOURS) * _HOUR_MS


def _record_url(project: summary.ProjectSnapshot, record_id: str) -> str:
    # 和 summary.record_url 同一个拼法：表链接（已经按 base / wiki 拼好）+ &record=。
    return f"{project.table_url}&record={record_id}" if project.table_url else ""


def _sort_key(row: PinRow, order: dict) -> tuple:
    group = 0 if row.next_step == NEXT_REPIN else 1
    # 同一组里新发的在前；发布时刻算不出的排在最后。
    return (group, row.publish_ms is None, -(row.publish_ms or 0),
            order.get(row.table_id, 0), row.record_id)


def build(overview: summary.Overview, settings: Settings,
          now: Optional[datetime] = None, *, last_close: Optional[LastClose] = None) -> Board:
    """缓存里的 Overview → 整页要的东西。**只读 Overview 和传进来的上一次结算，不碰飞书。**"""
    now = now or datetime.now(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    board = Board(as_of_ms=now_ms)
    if last_close is not None:
        board.close_ms, board.close_settling = last_close.at_ms, last_close.settling
    pin = settings.pin_status
    tests = summary.flag_tests(settings)
    order = {p.table_id: i for i, p in enumerate(overview.projects)}
    for project in overview.projects:
        line = ProjectLine(
            label=project.label, table_id=project.table_id, table_url=project.table_url,
            error=project.error, archive_days=project.archive_days,
            refresh_text=project.refresh_text, refresh_custom=project.refresh_custom,
            latest_checked_ms=project.latest_checked_ms)
        if project.error or project.report_rows is None:
            line.error = project.error or "这张表这一趟没读全，数字待核实"
            board.projects.append(line)
            board.incomplete.append((project.label, "这张表这一趟没读全"))
            continue
        report = summary.report_flags(project, settings)
        flags = report["counts"]
        line.pin_lost_all, line.link_dead, line.risk = (
            flags["pin_lost"], flags["link_dead"], flags["risk"])
        line.no_pin, line.no_pin_archived = flags["no_pin"], flags["no_pin_archived"]
        if last_close is not None:
            base = last_close.records.get(project.table_id)
            line.new = daily_report.new_flags(
                report["ids"], base.get("ids") if isinstance(base, dict) else None)
        tags_known = project.report_tags_available
        pins_known = project.report_pin_available
        if not tags_known:
            board.incomplete.append(
                (project.label, f"表里没有「{settings.fields.traffic_status}」那一列，爆没爆待核实"))
        elif not pins_known:
            board.incomplete.append(
                (project.label, f"表里没有「{settings.fields.pinned_status}」那一列，置顶待核实"))
        line.hot = 0 if tags_known else None
        line.pinned = 0 if (tags_known and pins_known) else None
        line.pin_lost = 0 if (tags_known and pins_known) else None
        for row in project.report_rows:
            if row.adhoc:
                continue
            line.rows += 1
            if row.publish_ms is not None and 0 <= now_ms - row.publish_ms:
                age_ms = now_ms - row.publish_ms
                line.posted_recent += age_ms < RECENT_DAYS * _DAY_MS
                line.posted_quiet_window += age_ms < QUIET_DAYS * _DAY_MS
            if overdue(row, now_ms):
                line.overdue_rows += 1
                line.overdue_list.append(StaleRow(
                    record_id=row.record_id, record_url=_record_url(project, row.record_id),
                    persona=row.persona, checked_ms=row.last_checked_ms))
            line.auto_rows += row.interval_hours is not None
            level = hot_level(row, settings, tests) if tags_known else ""
            if not level:
                continue
            archived = row.past_line and not row.kept
            if row.platform == DOUYIN:
                if archived:
                    line.douyin_hot_archived += 1
                else:
                    line.douyin_hot += 1
                continue
            if row.platform != XHS:
                continue
            if not archived:
                line.hot += 1
                if pins_known:
                    line.pinned += row.pin_status == pin.pinned_ok
                    line.pin_lost += tests["pin_lost"](row)
                    line.pin_blank += not row.pin_status
            elif pins_known:
                line.pin_lost_archived += tests["pin_lost"](row)
            step = next_step(row.pin_status, settings) if pins_known else ""
            if not step:
                continue
            item = PinRow(
                project=project.label, table_id=project.table_id, record_id=row.record_id,
                record_url=_record_url(project, row.record_id), persona=row.persona,
                post_url=row.post_url, level=level, pin_status=row.pin_status,
                next_step=step, comment_count=row.comment_count,
                checked_ms=row.last_checked_ms, publish_ms=row.publish_ms,
                publish_inferred=row.publish_inferred, archived=archived,
                kept=row.past_line and row.kept, line_publish_ms=row.line_publish_ms,
                overdue=overdue(row, now_ms))
            if archived:
                line.unpinned_archived += 1
                board.archived.append(item)
            else:
                line.unpinned += 1
                board.live.append(item)
        line.overdue_list.sort(key=lambda r: (r.checked_ms or 0, r.record_id))
        if line.posted_quiet_window:
            board.projects.append(line)
        elif (line.open_items or line.overdue_rows or line.pin_blank
              or not (tags_known and pins_known)):
            # 这几种都不能算「什么都没有」：缺列的项目，它的爆贴和置顶根本没法判；线内爆贴的置顶状态
            # 还空着（机器还没判过）的，置顶上没上不知道；有行该查没查的项目，它的数是旧的（页头那块
            # 「数是旧的」只看项目条和这一块，进了 quiet 就丢了）。读不全的表上面已经进了项目条。
            # 所以 quiet 里只有数全、不旧、什么都没挂着的项目。
            board.others.append(line)
        else:
            board.quiet.append(line.label)
    board.live.sort(key=lambda r: _sort_key(r, order))
    board.archived.sort(key=lambda r: _sort_key(r, order))
    return board


# 贴进表格时，开头是这几个字的格子会被当成公式（公式注入）。
_FORMULA_LEAD = "=+-@"


def copy_persona(persona: str) -> str:
    """素人编号进「复制这几条」之前过一遍：空白（含换行、制表符）压成一个空格——一格里的换行
    会把一条拆成两行，第二行看着像另一条「编号 链接」；开头的 = + - @ 剥掉，贴进表格不会变成公式。"""
    return " ".join((persona or "").split()).lstrip(_FORMULA_LEAD + " ")


def copy_text(rows: list[PinRow]) -> str:
    """「复制这几条」：每行「素人编号 链接」，别的什么都不带。缺的那一格写明缺。
    链接就是 PinRow.post_url（只认这一行自己平台的域名，见 links.post_link），这里再核一遍 http(s)。"""
    lines = []
    for row in rows:
        url = row.post_url if row.post_url.lower().startswith(("http://", "https://")) else ""
        lines.append(f"{copy_persona(row.persona) or '（没填素人编号）'} {url or '（没有链接）'}")
    return "\n".join(lines)


def _pin_row_json(row: PinRow, now_ms: int) -> dict:
    span = row.age_span(now_ms)
    return {"project": row.project, "table_id": row.table_id, "record_id": row.record_id,
            "record_url": row.record_url, "persona": row.persona, "post_url": row.post_url,
            "level": row.level, "pin_status": row.pin_status, "next_step": row.next_step,
            "comment_count": row.comment_count, "checked_ms": row.checked_ms,
            "publish_ms": row.publish_ms, "publish_inferred": row.publish_inferred,
            "line_publish_ms": row.line_publish_ms,
            "age_days": span[0] if span else None, "age_days_max": span[1] if span else None,
            "archived": row.archived, "kept": row.kept, "overdue": row.overdue}


def _line_json(line: ProjectLine) -> dict:
    return {"label": line.label, "table_id": line.table_id, "table_url": line.table_url,
            "error": line.error, "archive_days": line.archive_days,
            "refresh_text": line.refresh_text, "refresh_custom": line.refresh_custom,
            "rows": line.rows, "posted_7d": line.posted_recent,
            "posted_30d": line.posted_quiet_window, "hot": line.hot, "pinned": line.pinned,
            "pin_blank": line.pin_blank, "unpinned": line.unpinned,
            "unpinned_archived": line.unpinned_archived, "douyin_hot": line.douyin_hot,
            "douyin_hot_archived": line.douyin_hot_archived, "pin_lost": line.pin_lost,
            "pin_lost_archived": line.pin_lost_archived, "pin_lost_all": line.pin_lost_all,
            "link_dead": line.link_dead, "risk": line.risk,
            "no_pin": line.no_pin, "no_pin_archived": line.no_pin_archived,
            "new_since_close": dict(line.new) if line.new is not None else None,
            "latest_checked_ms": line.latest_checked_ms, "overdue_rows": line.overdue_rows,
            "overdue_list": [{"record_id": r.record_id, "record_url": r.record_url,
                              "persona": r.persona, "checked_ms": r.checked_ms}
                             for r in line.overdue_list],
            "auto_rows": line.auto_rows,
            "overdue_grace_hours": OVERDUE_GRACE_HOURS}


def board_json(board: Board) -> dict:
    """/api/strategy 的回包（不含 error / fetched_at，那两个 panel 加）。"""
    return {"as_of_ms": board.as_of_ms,
            "close_ms": board.close_ms, "close_settling": board.close_settling,
            "projects": [_line_json(p) for p in board.projects],
            "others": [_line_json(p) for p in board.others],
            "quiet": list(board.quiet),
            "incomplete": [{"project": label, "why": why} for label, why in board.incomplete],
            "live": [_pin_row_json(r, board.as_of_ms) for r in board.live],
            "archived": [_pin_row_json(r, board.as_of_ms) for r in board.archived]}
