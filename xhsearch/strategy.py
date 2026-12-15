"""策略面板（/strategy）：项目条 + 清单①「爆了没置顶、置顶掉了」+ 清单②「近 72 小时的新帖」+
清单③「评论区要动的」+ 清单④「掉了的帖」。**纯函数，不发请求。**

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
  名单上的老帖照常在查，和监控面板一样不算已归档。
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

清单②（NewRow）：勾了巡查、发布不满 NEW_POST_HOURS 小时的小红书和抖音行（这张表不看置顶，别的几样两个平台
机器都判），评论数从高到低。没填发布时间的按链接 ID 的时刻（最早可能）算，只收确定在窗口里的；发布时间只填了
日期（当地 0 点）的，链接 ID 的时刻落在那一天里就按它判（_window_ms），解不出的按 0 点。「已经爆了」用
上面那个 hot_level；爆贴线是这张表自己的「爆贴门槛」（ProjectSnapshot.hot_line，机器打「爆贴」的那条线）；档位
是 Tags.top_tier；「为什么在这」见 new_reasons。表里没有的列记在 NewRow.missing，页面写「待核实」。
「方向」（2026-12 第 2 步 2a，只读不写）是业务表里执行发帖时填的那一格，原值照列（summary.read_directions）；
表里没有这一列的记在 missing 里（summary.DIRECTION_COLUMN），那一格写「—」，不写「空」。

清单③（CommentRow）：勾了巡查、归档线以内（和清单①同一条线：过了线、不在「老帖继续查」名单上的才算已归档）、
有负面（ReportRow.negative_found：负面状态是「有负面」，日报「仍有负面的帖子」同一个判法）或我们铺的评论没显示
（comment_hidden：评论状态是机器写的「没有显示」，和清单②「评论没显示」同一个判法）的行。两个平台都在（这两列机器
两个平台都判），按表行数。下一步见 comment_steps。先有负面的、再只是评论没显示的，同一组里新发的在前；挂着已失效的
排最后（失效那一趟机器取不到评论页，评论状态、负面状态停在失效之前，下一步只写「已失效，见掉了的帖」，不叫人去
补评、转交）。已归档的同样的行只数个数（comment_archived），不列。

清单④（DropRow）：勾了巡查、挂着已失效、风控中或疑似限流的行（一行可以挂几样）。失效、风控就是日报那两样
（flag_tests 的 link_dead / risk，全表：两个平台、含已归档），疑似限流是 Tags.throttled 在流量状态里（监控面板
「要人管的行」同一个判法；日报和结算不数它）。归档线以内的进 dropped，已归档的进 dropped_archived（页面上收起来），
两块加起来就是项目条上（日报）的失效、风控数。「上次结算后新出现」用 daily_report.new_ids（new_flags 数的就是它）：
只比失效、风控；疑似限流结算时不记，比不了。表里没有「失效时间」这种列，从什么时候掉的不写。

「该查没查」：一行此刻的间隔（这张表自己的分层间隔，`ReportRow.interval_hours`）再加
OVERDUE_GRACE_HOURS 还没查过，就算。从没查过的行不算（刚贴进表、cron 五分钟内会来）；
不再自动查的行（已归档、没有发布时间）也不算。

「自己查（数据大库）」（self_queries，2026-12 第 2 步 2a）：项目条上每个项目四个链接，跳到数据大库、条件带好——
本期爆帖按方向、差一点到线的（评论 30～49 条）、近 7 天按方向、本期掉了的（失效类或风控中，board.CAT_DROP）。
「本期」= 流量看板存着的这张表的执行期（board.stored_periods，和「这一期做出来没有」同一份，页面不另读飞书）；
没设的按最近 30 天（board.DEFAULT_DAYS）。这里只拼查询串，不数、不读。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from . import board as board_mod
from . import daily_report, summary
from .config import Settings
from .rows import STATUS_FAILED, STATUS_GONE, STATUS_SUSPECT

XHS = "xhs"
DOUYIN = "douyin"
PLATFORM_LABELS = {XHS: "小红书", DOUYIN: "抖音"}

# 评论数这一项的新鲜度状态（按来源平台、字段、行分层刷新周期与当前时间评估）。
COUNT_FRESH = "fresh"            # 有效观测在当前分层周期内，且最近一次评论刷新未失败
COUNT_UNOBSERVED = "unobserved"  # 新贴入表尚未巡查（评论数为空，未发生刷新失败）
COUNT_UNKNOWN = "unknown"        # 评论刷新失败且无历史有效观测（记未知，绝不显示为 0）
COUNT_FAILED = "failed"          # 评论刷新失败，当前保留的是历史旧值（带旧观测时间）
COUNT_STALE = "stale"            # 有效观测时间已超过本行分层周期阈值（未及时更新）
UNRELIABLE_COUNTS = frozenset({COUNT_UNKNOWN, COUNT_FAILED, COUNT_STALE})

# 比这张表自己的间隔多出这么多小时还没查，项目条上标红（计划 §3）。
OVERDUE_GRACE_HOURS = 12
# 项目条「近 N 天发」；近 QUIET_DAYS 天一篇没发的项目挪到最下面「其他项目」。
RECENT_DAYS = 7
QUIET_DAYS = 30
# 清单①「下一步」那一格只写这两个固定词。
NEXT_PIN = "安排置顶"
NEXT_REPIN = "补置顶"
# 清单②「近 72 小时的新帖」：多新算新帖；「离线不到 N 条」的 N；「下一步」只写这一句（计划 §3）。
NEW_POST_HOURS = 72
NEAR_LINE = 20
NEXT_NEW = "策略定：投流 / 加评论 / 不动"
# 清单②「为什么在这」的三样（一行可以挂几样，都没有就是只是新帖）。
REASON_SURGE = "起量"
REASON_NEAR = f"离线不到 {NEAR_LINE} 条"
REASON_HIDDEN = "评论没显示"
# 清单③「下一步」只写这两个词：有负面 → 转交评论区（监控面板上那个转交）；评论没显示 → 补评或改评；
# 两样都有两个都写（comment_steps）。挂着已失效的帖子没法补评、转交，只写 NEXT_DEAD。
NEXT_HANDOFF = "转交评论区"
NEXT_RECOMMENT = "补评或改评"
NEXT_DEAD = "已失效，见掉了的帖"
# 清单③那一行也挂着清单④的哪几样就标出来（失效、风控这两样归执行管）。
COMMENT_DROP_KEYS = ("link_dead", "risk")
# 清单④：三样的键（失效、风控是 summary.FLAG_KEYS 里的，疑似限流不在那里）；比得了「上次结算后新出现」的
# 只有前两样；页面上每个项目先显示几行，其余收起来。
DROP_KEYS = ("link_dead", "risk", "throttled")
DROP_COMPARED = ("link_dead", "risk")
DROP_PREVIEW = 5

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
        return _age_span(self.publish_ms, self.line_publish_ms, now_ms)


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


def _age_span(publish_ms: Optional[int], line_publish_ms: Optional[int],
              now_ms: int) -> Optional[tuple[int, int]]:
    """PinRow.age_span / NewRow.age_span 共用：小的那头按 line_publish_ms（没有就按 publish_ms），
    大的那头按 publish_ms。"""
    low = _whole_days(line_publish_ms if line_publish_ms is not None else publish_ms, now_ms)
    if low is None:
        return None
    high = _whole_days(publish_ms, now_ms)
    return (low, max(low, high if high is not None else low))


@dataclass
class NewRow:
    """清单②的一行：勾了巡查、发布不满 NEW_POST_HOURS 小时的一篇（小红书、抖音都算）。

    missing = 这张表里没有的列（只放 new_post_columns 里那几列）：那几格写「待核实」，不写 0、
    不写空。别的值照表里的：空着就是空着（None / 空串），页面上各写各的说法。"""

    project: str
    table_id: str
    record_id: str
    record_url: str
    persona: str
    writer: str
    platform: str
    post_url: str
    publish_ms: Optional[int]       # 表里的发布时间；没填 = 链接 ID 的时刻（最早可能）
    publish_inferred: bool
    line_publish_ms: Optional[int]  # 最晚可能的发布时刻（归档线用的那个）
    comment_count: Optional[int]
    previous_count: Optional[int]   # 「上次评论数」
    observed_ms: Optional[int]      # 「评论数观测时间」：评论数是哪一刻量到的
    checked_ms: Optional[int]       # 「最近检查时间」
    surge_ms: Optional[int]         # 「起量时间」
    tier: str                       # 档位：流量状态里最高的热度档（Tags.top_tier），没有 = 空串
    hot: bool                       # 流量状态有「爆贴」或「大爆」（flag_tests，和清单①一个判法）
    hot_line: int                   # 这张表的爆贴线（「爆贴门槛」）
    comment_status: str
    negative_status: str
    exposure: Optional[float]
    screenshot: bool
    archived: bool
    kept: bool
    overdue: bool
    missing: frozenset = frozenset()
    reasons: list[str] = field(default_factory=list)
    directions: tuple = ()          # 「方向」那一格的值（飞书里的顺序）；表里没有这一列的看 missing
    refresh_status: str = ""
    interval_hours: Optional[float] = None
    count_status: str = COUNT_FRESH
    detail_failed: bool = False

    def age_span(self, now_ms: int) -> Optional[tuple[int, int]]:
        return _age_span(self.publish_ms, self.line_publish_ms, now_ms)

    @property
    def count_reliable(self) -> bool:
        """这一篇的评论观测未失败且未过期，可计入今日策略自动结论。"""
        return self.count_status not in UNRELIABLE_COUNTS

    @property
    def direction_known(self) -> bool:
        """这张表有「方向」这一列（没有的记在 missing 里：清单②那一格写「—」，块①不说方向）。"""
        return summary.DIRECTION_COLUMN not in self.missing

    @property
    def delta(self) -> Optional[int]:
        """增量 = 评论数 - 上次评论数；有一个没有就是 None。"""
        if self.comment_count is None or self.previous_count is None:
            return None
        return self.comment_count - self.previous_count

    @property
    def to_line(self) -> Optional[int]:
        """离爆贴线还差几条。0 = 已经过线（已经是爆贴 / 大爆，或评论数到线了、机器下一轮会打）；
        None = 评论数还没有。"""
        if self.hot:
            return 0
        if self.comment_count is None:
            return None
        return max(0, self.hot_line - self.comment_count)


def new_post_columns(settings: Settings) -> tuple:
    """清单②要用、表里可能没有的列（老表可能缺）。缺了的那一格写「待核实」（「方向」写「—」）。
    「方向」这里写的是 summary.DIRECTION_COLUMN，表里叫别名的也算有（见 _lacks）。"""
    f = settings.fields
    return (f.previous_comment_count, f.count_observed_at, f.surge_time, f.traffic_status,
            f.comment_status, f.negative_status, f.collation_source, summary.WRITER_COLUMN,
            summary.DIRECTION_COLUMN)


def _lacks(project: summary.ProjectSnapshot, column: str) -> bool:
    """这张表没有这一列。columns 是 None（不知道有哪些列）= 按都有算；「方向」按 summary 的那几个名字认。"""
    if project.columns is None:
        return False
    if column == summary.DIRECTION_COLUMN:
        return not summary.has_direction_column(project)
    return column not in project.columns


def new_reasons(row: NewRow, settings: Settings) -> list[str]:
    """「为什么在这」：起量（表里有起量时间，机器第一次见它起量那一轮写的）/ 离线不到 NEAR_LINE 条
    （还没爆、评论数离这张表的爆贴线差 1～NEAR_LINE-1 条）/ 评论没显示（评论状态是机器写的
    「没有显示」；手填的值不算）。一样都没有 = 空列表（只是近 72 小时的新帖）。"""
    out = []
    if row.surge_ms is not None:
        out.append(REASON_SURGE)
    gap = row.to_line
    if gap is not None and 0 < gap < NEAR_LINE:
        out.append(REASON_NEAR)
    if comment_hidden(row, settings):
        out.append(REASON_HIDDEN)
    return out


def comment_hidden(row: Any, settings: Settings) -> bool:
    """我们铺的评论没显示：评论状态**精确**是机器写的「没有显示」（CommentStatus.not_displayed）。手填的
    「改评发布」之类、空着的都不算。清单②「评论没显示」和清单③共用这一个判法。"""
    value = row.comment_status
    return bool(value) and value == settings.comment_status.not_displayed


@dataclass
class CommentRow:
    """清单③的一行：归档线以内、有负面或我们铺的评论没显示的一篇（两个平台都算）。
    missing = 这张表里没有的列（只看评论状态、负面状态）：那一格写「待核实」。drops = 这一行同时挂着的
    清单④那几样里的失效、风控（COMMENT_DROP_KEYS 的键）；挂着失效的，评论状态、负面状态停在失效之前。"""

    project: str
    table_id: str
    record_id: str
    record_url: str
    persona: str
    platform: str
    post_url: str
    publish_ms: Optional[int]
    publish_inferred: bool
    line_publish_ms: Optional[int]
    comment_count: Optional[int]
    observed_ms: Optional[int]      # 「评论数观测时间」：评论数是哪一刻量到的（查失败的轮次不写它）
    checked_ms: Optional[int]
    kept: bool
    overdue: bool
    comment_status: str
    negative_status: str
    negative: bool              # 负面状态是「有负面」（ReportRow.negative_found）
    hidden: bool                # 评论状态是机器写的「没有显示」（comment_hidden）
    missing: frozenset = frozenset()
    drops: list = field(default_factory=list)

    def age_span(self, now_ms: int) -> Optional[tuple[int, int]]:
        return _age_span(self.publish_ms, self.line_publish_ms, now_ms)

    @property
    def dead(self) -> bool:
        return "link_dead" in self.drops

    @property
    def next_steps(self) -> list[str]:
        return comment_steps(self.negative, self.hidden, self.dead)


def comment_steps(negative: bool, hidden: bool, dead: bool = False) -> list[str]:
    """清单③「下一步」：有负面 → 转交评论区；评论没显示 → 补评或改评；两样都有两个都写（负面在前）。
    挂着已失效的（dead）：帖子没了，补评、转交都做不了，只写 NEXT_DEAD。"""
    if dead:
        return [NEXT_DEAD]
    return [step for step, on in ((NEXT_HANDOFF, negative), (NEXT_RECOMMENT, hidden)) if on]


def handoff_rows(rows: list) -> list:
    """清单③里要转交评论区的那几行：下一步里有 NEXT_HANDOFF 的（有负面、没失效）。页面上「复制要转交的」只复制
    它们（2026-12-13 夜复核：只补评或改评的、已失效的不进，免得监控投流把它们也当成要转交的）。"""
    return [row for row in rows if NEXT_HANDOFF in row.next_steps]


@dataclass
class DropRow:
    """清单④的一行：挂着已失效、风控中、疑似限流里的一样或几样（states 是 DROP_KEYS 里的键，
    names 是页面上写的名字）。new = 上一次结算后新出现（只比失效、风控）：True / False；None = 比不了
    （没有上一次结算的名单，或这一行只挂着疑似限流）。"""

    project: str
    table_id: str
    record_id: str
    record_url: str
    persona: str
    platform: str
    post_url: str
    publish_ms: Optional[int]
    publish_inferred: bool
    line_publish_ms: Optional[int]
    comment_count: Optional[int]
    observed_ms: Optional[int]
    checked_ms: Optional[int]
    kept: bool
    overdue: bool
    states: list[str]
    names: list[str]
    archived: bool
    new: Optional[bool] = None

    def age_span(self, now_ms: int) -> Optional[tuple[int, int]]:
        return _age_span(self.publish_ms, self.line_publish_ms, now_ms)


def drop_names(settings: Settings) -> dict:
    """清单④三样在页面上的名字（跟着 settings 的标签名走）。「已失效」标签被配成空串时，失效按
    「巡查状态=已失效」数（flag_tests 的 link_dead），名字也跟着写。"""
    tags = settings.tags
    return {"link_dead": tags.link_dead or f"{STATUS_GONE}（巡查状态）", "risk": tags.risk,
            "throttled": tags.throttled}


def drop_new(record_id: str, states: list[str], fresh: Optional[dict]) -> Optional[bool]:
    """这一行是不是上一次结算后新出现的（fresh = daily_report.new_ids 的结果）。挂着的失效、风控里有一样
    是新的就算新；都比得了、都不新 = False；比不了（没有名单、那一样那一次没记、只挂着疑似限流）= None。"""
    compared = [k for k in states if k in DROP_COMPARED]
    if not compared or fresh is None:
        return None
    known = [fresh.get(k) for k in compared]
    if any(ids is not None and record_id in ids for ids in known):
        return True
    if all(ids is not None for ids in known):
        return False
    return None


def _window_ms(row: Any, offset_ms: int) -> int:
    """判「不满 NEW_POST_HOURS 小时」用的发布时刻（调用方先确定 publish_ms 不是空的、不在未来）。

    运营多半只填发布日期，格子里是当地 0 点：只按它算，窗口实际只有「今天、昨天、前天」三个日子，上午看时
    大前天发的整天都不在。所以表里的值正好是当地 0 点、链接 ID 的时刻又落在那一天里的，用 ID 的时刻——它是
    最早可能的发布时刻（ID 先有、帖子后发），按它收进来的一定在窗口里。别的照 publish_ms（没填发布时间的
    它已经是 ID 的时刻）。发布第几天照旧按表里的，和清单①同一个数。"""
    published, created = row.publish_ms, row.id_ms
    if (created is not None and not row.publish_inferred
            and (published + offset_ms) % _DAY_MS == 0
            and published <= created < published + _DAY_MS):
        return created
    return published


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
    # 疑似限流的行（全表，和失效、风控一个范围；清单④两块里这个项目挂着它的行数）。日报不数它。
    throttled: Optional[int] = None
    # 比上一次结算新出现几行：{FLAG_KEYS 的键: 行数或 None}（daily_report.new_flags）。
    # None = 上一次结算的名单没有（没记下、还在记、表这一趟没读全），写「待核实」。
    new: Optional[dict] = None
    latest_checked_ms: Optional[int] = None
    overdue_rows: int = 0
    # 该查没查的那几行（overdue_rows 数的就是它们），最久没查的在前。
    overdue_list: list[StaleRow] = field(default_factory=list)
    auto_rows: int = 0          # 机器还会自己去查的行（有间隔的：线内的、名单上的老帖）
    # 这张表的投流记录（boosts.BoostLog），就是读表时挂在项目快照上的那一份（ProjectSnapshot.boosts），原样带过来给
    # 块①（rising）用；None = 不知道（读表失败、直接喂 records 的快照）。
    boosts: Any = None
    # 表级分页完整性（消费 Task C ProjectSnapshot 的 incomplete / retained_snapshot / snapshot_at）与行级观测时效计数。
    incomplete: bool = False
    incomplete_reason: str = ""
    retained_snapshot: bool = False
    snapshot_ms: Optional[int] = None
    stale_observations: int = 0
    failed_refresh_rows: int = 0
    detail_failed_rows: int = 0

    @property
    def open_items(self) -> int:
        """还挂着要处理的：清单①两块、置顶掉了、失效、风控、疑似限流（清单④里有它的行，项目就不算
        「什么都没有」）。"""
        return (self.unpinned + self.unpinned_archived + (self.pin_lost_all or 0)
                + (self.link_dead or 0) + (self.risk or 0) + (self.throttled or 0))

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
    # quiet 那几个项目的整条（页面上不显示，只给清单④顶上那句「比上次结算新出现」算合计用：
    # 什么都没挂着的项目也是比过的，不能因为它们只剩名字，就把「失效 0 条」写成待核实）。
    quiet_lines: list[ProjectLine] = field(default_factory=list)
    live: list[PinRow] = field(default_factory=list)
    archived: list[PinRow] = field(default_factory=list)
    # 数据不全的项目（项目名, 缺什么）：表没读全、缺「流量状态」或「置顶状态」那一列。
    # 这些项目的行进不了清单①，所以清单空着不等于「没有爆了没置顶的」，页面要说明。
    incomplete: list[tuple[str, str]] = field(default_factory=list)
    # 「比上次结算新出现」比的是哪一次结算（毫秒）；None = 面板没接结算记录（没配登记表）。
    close_ms: Optional[int] = None
    # 那一次结算刚过、面板还在记（或刚起来还没读进来）：没有名单不等于没记下。
    close_settling: bool = False
    # 清单②：近 NEW_POST_HOURS 小时的新帖，评论数从高到低。writer_column = 这几行里至少有一行的表
    # 有「撰稿人」那一列（都没有就整列不显示）；direction_column 是「方向」那一列，同一个做法。
    new_posts: list[NewRow] = field(default_factory=list)
    writer_column: bool = False
    direction_column: bool = False
    # 清单③：归档线以内的行；comment_archived = 已归档的同样的行几行（只数不列）。
    # comment_gaps / drop_gaps：（项目名, 缺什么）——表里缺那几列，这个项目的行判不全（读不全的表另在
    # incomplete 里）。
    comments: list[CommentRow] = field(default_factory=list)
    comment_archived: int = 0
    comment_gaps: list[tuple[str, str]] = field(default_factory=list)
    # 读全了的表里，缺「负面状态」/「评论状态」那一列的项目：{列名: [项目名]}；read_tables = 读全了几张表。
    # 页面上「有负面 N 篇」这类数只数有那一列的表，缺列的项目写待核实（都缺就整个数待核实，不写 0）。
    comment_missing: dict = field(default_factory=dict)
    read_tables: int = 0
    # 清单④：归档线以内（按项目，项目里新出现的在前）/ 已归档（页面上收起来）。
    dropped: list[DropRow] = field(default_factory=list)
    dropped_archived: list[DropRow] = field(default_factory=list)
    drop_gaps: list[tuple[str, str]] = field(default_factory=list)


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


def project_is_incomplete(project: Any) -> bool:
    """这张表本轮是不是没读全（含读表报错，或分页截断 / Task C 表级不完整标记）。"""
    return bool(
        getattr(project, "error", None)
        or getattr(project, "incomplete", False)
        or getattr(project, "partial", False)
        or getattr(project, "complete", True) is False
    )


def _snapshot_ms(project: Any) -> Optional[int]:
    """这张表上一份完整快照的时间戳（毫秒），供保留旧完整快照只读展示时标注时刻。"""
    raw = getattr(project, "snapshot_at_ms", None)
    if isinstance(raw, int):
        return raw
    for attr in ("snapshot_at", "last_complete_at"):
        val = getattr(project, attr, None)
        if isinstance(val, datetime):
            return int(val.timestamp() * 1000)
        if isinstance(val, (int, float)):
            return int(val)
    return None


def comment_freshness(row: Any, now_ms: int, *, archived: bool = False, dead: bool = False) -> str:
    """按平台来源、评论字段、本行刷新周期（8h/24h/72h 或表级自定义）及当前时刻判定评论观测时效。

    * 已归档或已确认失效的帖子不再自动刷新评论，不计入活跃评论时效异常；
    * 最近一次尝试若评论未取到（刷新失败 / 疑似受限 / 空壳首击未读到评论页，含详情成功但评论失败）：
      无历史有效评论数记 COUNT_UNKNOWN（未知，绝不当 0），有历史评论数记 COUNT_FAILED；
    * 未显式报错时按有效观测时刻（observed_ms 优先，无该列时退回检查时刻）与本行分层间隔比对：
      超过 interval + OVERDUE_GRACE_HOURS，或尝试时刻已推进到 observed_ms 之后而有效观测仍满一个
      分层间隔未推进（例如仅详情刷新成功、评论未刷新），记 COUNT_STALE；
    * 其余：尚无评论数记 COUNT_UNOBSERVED，已观测记 COUNT_FRESH。"""
    if archived or dead:
        return COUNT_FRESH
    refresh_status = getattr(row, "refresh_status", "") or ""
    failed = bool(
        getattr(row, "comment_refresh_failed", False)
        or refresh_status in (STATUS_FAILED, STATUS_SUSPECT)
    )
    count = getattr(row, "comment_count", None)
    if failed:
        return COUNT_UNKNOWN if count is None else COUNT_FAILED
    interval = getattr(row, "interval_hours", None)
    observed = getattr(row, "observed_ms", None)
    checked = getattr(row, "last_checked_ms", getattr(row, "checked_ms", None))
    if interval is not None:
        eff_observed = observed if observed is not None else checked
        if eff_observed is not None:
            if now_ms - eff_observed > (interval + OVERDUE_GRACE_HOURS) * _HOUR_MS:
                return COUNT_STALE
            if (observed is not None and checked is not None and checked > observed
                    and now_ms - observed >= interval * _HOUR_MS):
                return COUNT_STALE
    return COUNT_UNOBSERVED if count is None else COUNT_FRESH


def is_reliable_new_row(row: NewRow) -> bool:
    """这一篇新帖的评论观测是否可靠、可进入今日策略自动结论。"""
    return row.count_status not in UNRELIABLE_COUNTS


def partition_new_posts(rows: list[NewRow]) -> tuple[list[NewRow], list[NewRow]]:
    """把新帖拆成（有效子集, 因评论刷新失败或观测过期被排除的子集）。"""
    valid = [r for r in rows if is_reliable_new_row(r)]
    excluded = [r for r in rows if not is_reliable_new_row(r)]
    return valid, excluded


def _platform_count_text(rows: list[NewRow]) -> str:
    by_plat: dict[str, int] = {}
    for r in rows:
        key = r.platform or ""
        by_plat[key] = by_plat.get(key, 0) + 1
    if len(by_plat) == 1:
        plat, n = next(iter(by_plat.items()))
        return f"{n} 篇{PLATFORM_LABELS.get(plat, '')}"
    parts = []
    for plat in (XHS, DOUYIN, ""):
        n = by_plat.get(plat, 0)
        if n:
            parts.append(f"{n} 篇{PLATFORM_LABELS.get(plat, '其他平台')}")
    for plat, n in by_plat.items():
        if plat not in (XHS, DOUYIN, "") and n:
            parts.append(f"{n} 篇{PLATFORM_LABELS.get(plat, plat)}")
    return "、".join(parts)


def _observation_age_text(rows: list[NewRow], now_ms: int, *, full_batch: bool) -> str:
    unknown_n = sum(1 for r in rows if r.comment_count is None)
    with_obs = [r for r in rows if r.comment_count is not None
                and r.observed_ms is not None and now_ms >= r.observed_ms]
    if unknown_n == len(rows):
        return "尚无有效评论观测"
    age_span = ""
    if with_obs:
        hours = [max(0, (now_ms - r.observed_ms) // _HOUR_MS) for r in with_obs]
        lo, hi = min(hours), max(hours)
        if lo == hi:
            age_span = f"{lo} 小时前" if lo >= 1 else "不足 1 小时前"
        else:
            age_span = f"{lo}～{hi} 小时前"
    if unknown_n:
        tail = f"，其余数据停在 {age_span}" if age_span else "，其余为历史旧值"
        return f"其中 {unknown_n} 篇尚无有效观测{tail}"
    if age_span:
        return f"以下为 {age_span}的数据" if full_batch else f"数据停在 {age_span}"
    return "以下为历史旧值" if full_batch else "数据为历史旧值"


def describe_excluded_posts(excluded: list[NewRow], now_ms: int, *, full_batch: bool = False) -> str:
    """把被排除的新帖按「平台 + 接口字段故障 / 观测过期 + 上次有效观测时长」写成统一说明。
    首屏决策句、块①冒头小结、复制框与 API 警示全部复用这一份口径。"""
    if not excluded:
        return ""
    failed = [r for r in excluded if r.count_status in (COUNT_FAILED, COUNT_UNKNOWN)]
    stale = [r for r in excluded if r.count_status == COUNT_STALE]
    parts = []
    if failed:
        who = _platform_count_text(failed)
        only_failed = full_batch and not stale
        age = _observation_age_text(failed, now_ms, full_batch=only_failed)
        parts.append(f"{who}评论刷新失败，{age}" if only_failed else f"{who}评论刷新失败（{age}）")
    if stale:
        who = _platform_count_text(stale)
        only_stale = full_batch and not failed
        age = _observation_age_text(stale, now_ms, full_batch=only_stale)
        parts.append(f"{who}评论未更新，{age}" if only_stale else f"{who}评论未更新（{age}）")
    return "；".join(parts)


def _record_url(project: summary.ProjectSnapshot, record_id: str) -> str:
    # 和 summary.record_url 同一个拼法：表链接（已经按 base / wiki 拼好）+ &record=。
    return f"{project.table_url}&record={record_id}" if project.table_url else ""


def _sort_key(row: PinRow, order: dict) -> tuple:
    group = 0 if row.next_step == NEXT_REPIN else 1
    # 同一组里新发的在前；发布时刻算不出的排最后。
    return (group, row.publish_ms is None, -(row.publish_ms or 0),
            order.get(row.table_id, 0), row.record_id)


def _new_sort_key(row: NewRow, order: dict) -> tuple:
    # 评论数从高到低，没有评论数的排最后；一样多的新发的在前。
    return (row.comment_count is None, -(row.comment_count or 0), row.publish_ms is None,
            -(row.publish_ms or 0), order.get(row.table_id, 0), row.record_id)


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
    # 清单④三样：失效、风控就是日报那两样的判法；疑似限流和监控面板「要人管的行」一个判法（标签在流量状态里）。
    drop_tests = {"link_dead": tests["link_dead"], "risk": tests["risk"],
                  "throttled": lambda r: settings.tags.throttled in r.tags}
    names = drop_names(settings)
    order = {p.table_id: i for i, p in enumerate(overview.projects)}
    offset_ms = round(settings.display.utc_offset_hours * _HOUR_MS)
    for project in overview.projects:
        is_inc = project_is_incomplete(project)
        retained = bool(getattr(project, "retained_snapshot", False)) and project.report_rows is not None
        snap_ms = _snapshot_ms(project)
        inc_reason = (project.error or getattr(project, "incomplete_reason", "")
                      or ("这张表这一趟没读全，数字待核实" if is_inc else ""))
        line = ProjectLine(
            label=project.label, table_id=project.table_id, table_url=project.table_url,
            error="" if retained else project.error, archive_days=project.archive_days,
            refresh_text=project.refresh_text, refresh_custom=project.refresh_custom,
            latest_checked_ms=project.latest_checked_ms,
            boosts=None if (is_inc and not retained) else project.boosts,
            incomplete=is_inc or project.report_rows is None,
            incomplete_reason=inc_reason,
            retained_snapshot=retained,
            snapshot_ms=snap_ms)
        if (is_inc and not retained) or project.report_rows is None:
            line.error = inc_reason or "这张表这一趟没读全，数字待核实"
            line.incomplete_reason = line.error
            board.projects.append(line)
            board.incomplete.append((project.label, "这张表这一趟没读全"))
            continue
        if retained:
            board.incomplete.append((project.label, "这张表这一趟没读全，暂按上一份完整快照显示"))
        report = summary.report_flags(project, settings)
        flags = report["counts"]
        line.pin_lost_all, line.link_dead, line.risk = (
            flags["pin_lost"], flags["link_dead"], flags["risk"])
        line.no_pin, line.no_pin_archived = flags["no_pin"], flags["no_pin_archived"]
        fresh = None
        if last_close is not None:
            base = last_close.records.get(project.table_id)
            base_ids = base.get("ids") if isinstance(base, dict) else None
            line.new = daily_report.new_flags(report["ids"], base_ids)
            fresh = daily_report.new_ids(report["ids"], base_ids)
        # 清单④：失效、风控读得到才判（report_flags 读不到那一列给 None）；疑似限流要「流量状态」那一列。
        drop_known = {"link_dead": flags["link_dead"] is not None,
                      "risk": flags["risk"] is not None,
                      "throttled": project.report_tags_available and bool(settings.tags.throttled)}
        line.throttled = 0 if drop_known["throttled"] else None
        unknown = [names[k] for k in DROP_KEYS if not drop_known[k]]
        if unknown:
            why = "" if project.report_tags_available else (
                f"（表里没有「{settings.fields.traffic_status}」那一列）")
            board.drop_gaps.append((project.label, f"{'、'.join(unknown)}待核实{why}"))
        # 清单③：表里没有「负面状态」「评论状态」那一列，那一样判不了（project.columns 是 None = 按都有算）。
        comment_missing = frozenset(
            c for c in (settings.fields.comment_status, settings.fields.negative_status)
            if project.columns is not None and c not in project.columns)
        board.read_tables += 1
        for column in comment_missing:
            board.comment_missing.setdefault(column, []).append(project.label)
        if comment_missing:
            board.comment_gaps.append(
                (project.label, "表里没有" + "".join(f"「{c}」" for c in sorted(comment_missing))
                 + "那一列，判不全"))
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
        missing = frozenset(c for c in new_post_columns(settings) if _lacks(project, c))
        hot_line = project.hot_line if project.hot_line is not None else settings.thresholds.tier_hot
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
            archived = row.past_line and not row.kept
            states = [k for k in DROP_KEYS if drop_known[k] and drop_tests[k](row)]
            dead_row = ("link_dead" in states) or row.refresh_status == STATUS_GONE
            c_status = comment_freshness(row, now_ms, archived=archived, dead=dead_row)
            if c_status in UNRELIABLE_COUNTS:
                line.stale_observations += 1
                if c_status in (COUNT_FAILED, COUNT_UNKNOWN):
                    line.failed_refresh_rows += 1
            if not archived and not dead_row and getattr(row, "detail_failed", False):
                line.detail_failed_rows += 1
            level = hot_level(row, settings, tests) if tags_known else ""
            if (row.platform in (XHS, DOUYIN) and row.publish_ms is not None
                    and 0 <= now_ms - row.publish_ms
                    and now_ms - _window_ms(row, offset_ms) < NEW_POST_HOURS * _HOUR_MS):
                board.new_posts.append(_new_row(project, row, settings, level, hot_line,
                                                missing, now_ms, count_status=c_status))
            if states:
                # 挂着疑似限流 → 那一列读得到（drop_known），line.throttled 是 0 不是 None。
                if "throttled" in states:
                    line.throttled += 1
                item = DropRow(**_basics(project, row, now_ms), states=states,
                               names=[names[k] for k in states], archived=archived,
                               new=drop_new(row.record_id, states, fresh))
                (board.dropped_archived if archived else board.dropped).append(item)
            hidden = comment_hidden(row, settings)
            if row.negative_found or hidden:
                if archived:
                    board.comment_archived += 1
                else:
                    board.comments.append(CommentRow(
                        **_basics(project, row, now_ms), comment_status=row.comment_status,
                        negative_status=row.negative_status, negative=row.negative_found,
                        hidden=hidden, missing=comment_missing,
                        drops=[k for k in states if k in COMMENT_DROP_KEYS]))
            if not level:
                continue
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
        if line.posted_quiet_window or line.incomplete:
            board.projects.append(line)
        elif (line.open_items or line.overdue_rows or line.stale_observations or line.pin_blank
              or not (tags_known and pins_known)):
            # 这几种都不能算「什么都没有」：缺列的项目，它的爆贴和置顶根本没法判；线内爆贴的置顶状态
            # 还空着（机器还没判过）的，置顶上没上不知道；有行该查没查或评论观测过期的项目，它的数是旧的
            # （页头那块「数是旧的」只看项目条和这一块，进了 quiet 就丢了）。读不全的表上面已经进了项目条。
            # 所以 quiet 里只有数全、不旧、什么都没挂着的项目。
            board.others.append(line)
        else:
            board.quiet.append(line.label)
            board.quiet_lines.append(line)
    board.live.sort(key=lambda r: _sort_key(r, order))
    board.archived.sort(key=lambda r: _sort_key(r, order))
    board.new_posts.sort(key=lambda r: _new_sort_key(r, order))
    board.writer_column = any(summary.WRITER_COLUMN not in r.missing for r in board.new_posts)
    board.direction_column = any(summary.DIRECTION_COLUMN not in r.missing for r in board.new_posts)
    board.comments.sort(key=lambda r: (r.dead, not r.negative, *_newest_first(r, order)))
    for rows in (board.dropped, board.dropped_archived):
        rows.sort(key=lambda r: (order.get(r.table_id, 0), r.new is not True,
                                 *_newest_first(r, order)))
    return board


def _newest_first(row: Any, order: dict) -> tuple:
    # 新发的在前，发布时刻算不出的排最后（和清单①同组里的排法一样）。
    return (row.publish_ms is None, -(row.publish_ms or 0), order.get(row.table_id, 0),
            row.record_id)


def _basics(project: summary.ProjectSnapshot, row: Any, now_ms: int) -> dict:
    """清单③④每行都有的那几格（项目、素人编号、链接、发布时刻、评论数、几点查的……），照 ReportRow 抄。"""
    return dict(project=project.label, table_id=project.table_id, record_id=row.record_id,
                record_url=_record_url(project, row.record_id), persona=row.persona,
                platform=row.platform, post_url=row.post_url, publish_ms=row.publish_ms,
                publish_inferred=row.publish_inferred, line_publish_ms=row.line_publish_ms,
                comment_count=row.comment_count, observed_ms=row.observed_ms,
                checked_ms=row.last_checked_ms, kept=row.past_line and row.kept,
                overdue=overdue(row, now_ms))


def _new_row(project: summary.ProjectSnapshot, row: Any, settings: Settings, level: str,
             hot_line: int, missing: frozenset, now_ms: int, *,
             count_status: str = COUNT_FRESH) -> NewRow:
    item = NewRow(
        project=project.label, table_id=project.table_id, record_id=row.record_id,
        record_url=_record_url(project, row.record_id), persona=row.persona, writer=row.writer,
        platform=row.platform, post_url=row.post_url, publish_ms=row.publish_ms,
        publish_inferred=row.publish_inferred, line_publish_ms=row.line_publish_ms,
        comment_count=row.comment_count, previous_count=row.previous_count,
        observed_ms=row.observed_ms, checked_ms=row.last_checked_ms, surge_ms=row.surge_ms,
        tier=settings.tags.top_tier(row.tags) or "", hot=bool(level), hot_line=hot_line,
        comment_status=row.comment_status, negative_status=row.negative_status,
        exposure=row.exposure, screenshot=row.screenshot,
        archived=row.past_line and not row.kept, kept=row.past_line and row.kept,
        overdue=overdue(row, now_ms), missing=missing, directions=tuple(row.directions),
        refresh_status=getattr(row, "refresh_status", "") or "",
        interval_hours=getattr(row, "interval_hours", None),
        count_status=count_status,
        detail_failed=bool(getattr(row, "detail_failed", False)))
    item.reasons = new_reasons(item, settings)
    return item


# 「自己查（数据大库）」：每个项目四个链接（名字照这里，页面原样写）。
SELF_HOT = "本期爆贴按方向"
SELF_NEAR = "差一点到线的"
SELF_RECENT_DAYS = 7
SELF_RECENT = f"近 {SELF_RECENT_DAYS} 天按方向"
SELF_DROP = "本期掉了的"
SELF_HIGH_EXPOSURE_DAYS = 3
SELF_HIGH_EXPOSURE_MIN = 1000
SELF_HIGH_EXPOSURE_CMAX = 19
SELF_HIGH_EXPOSURE = f"近 {SELF_HIGH_EXPOSURE_DAYS} 天高曝光低评论"


def self_queries(table_id: str, period: Optional[board_mod.Period],
                 settings: Settings) -> list[tuple[str, list]]:
    """「自己查（数据大库）」一个项目的四个链接：[(名字, 数据大库的查询串 [(键, 值)])]，页面拼成 /data?…。

    period = 流量看板存着的这张表的执行期（board.stored_periods 里那一段；None 或两头空 = 没设）。设了的，
    「本期」那三个带 from / to（哪头空着哪头不带）；没设的带 days=30（board.DEFAULT_DAYS）。爆帖 = 流量状态里
    「爆贴」「大爆」两个精确的名字（settings 里的，任一）；差一点到线 = 评论数大于 29、小于 50；掉了 = cat=drop。
    查询串照 board.query_params 拼（和数据大库自己的筛选、导出同一个写法，parse_query 读回来一样），
    末尾再带 via=strategy（board.via_params，2026-12-13）：点过去的数据大库顶栏是「回策略面板」那一套。"""
    if period is not None and period.is_set:
        span: dict = {"start": period.start, "end": period.end}
    else:
        span = {"days": board_mod.DEFAULT_DAYS}
    tables = (table_id,)
    hot = tuple(t for t in (settings.tags.hot, settings.tags.super_hot) if t)
    queries = (
        (SELF_HOT, board_mod.Query(tables=tables, tags=hot, sort=board_mod.SORT_DIRECTION, **span)),
        (SELF_NEAR, board_mod.Query(tables=tables, cmin=board_mod.NEAR_CMIN,
                                    cmax=board_mod.NEAR_CMAX, **span)),
        (SELF_RECENT, board_mod.Query(tables=tables, days=SELF_RECENT_DAYS,
                                      sort=board_mod.SORT_DIRECTION)),
        (SELF_DROP, board_mod.Query(tables=tables, cat=board_mod.CAT_DROP, **span)),
        (SELF_HIGH_EXPOSURE, board_mod.Query(tables=tables, days=SELF_HIGH_EXPOSURE_DAYS,
                                             emin=SELF_HIGH_EXPOSURE_MIN, cmax=SELF_HIGH_EXPOSURE_CMAX,
                                             sort=board_mod.SORT_EXPOSURE)),
    )
    via = board_mod.via_params(board_mod.VIA_STRATEGY)
    return [(name, board_mod.query_params(query) + via) for name, query in queries]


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
            "error": line.error, "incomplete": line.incomplete,
            "incomplete_reason": line.incomplete_reason,
            "retained_snapshot": line.retained_snapshot, "snapshot_ms": line.snapshot_ms,
            "data_fresh": not (line.incomplete or line.overdue_rows > 0 or line.stale_observations > 0),
            "stale_observations": line.stale_observations,
            "failed_refresh_rows": line.failed_refresh_rows,
            "detail_failed_rows": line.detail_failed_rows,
            "archive_days": line.archive_days,
            "refresh_text": line.refresh_text, "refresh_custom": line.refresh_custom,
            "rows": line.rows, "posted_7d": line.posted_recent,
            "posted_30d": line.posted_quiet_window, "hot": line.hot, "pinned": line.pinned,
            "pin_blank": line.pin_blank, "unpinned": line.unpinned,
            "unpinned_archived": line.unpinned_archived, "douyin_hot": line.douyin_hot,
            "douyin_hot_archived": line.douyin_hot_archived, "pin_lost": line.pin_lost,
            "pin_lost_archived": line.pin_lost_archived, "pin_lost_all": line.pin_lost_all,
            "link_dead": line.link_dead, "risk": line.risk, "throttled": line.throttled,
            "no_pin": line.no_pin, "no_pin_archived": line.no_pin_archived,
            "new_since_close": dict(line.new) if line.new is not None else None,
            "latest_checked_ms": line.latest_checked_ms, "overdue_rows": line.overdue_rows,
            "overdue_list": [{"record_id": r.record_id, "record_url": r.record_url,
                              "persona": r.persona, "checked_ms": r.checked_ms}
                             for r in line.overdue_list],
            "auto_rows": line.auto_rows,
            "overdue_grace_hours": OVERDUE_GRACE_HOURS}


def _new_row_json(row: NewRow, now_ms: int) -> dict:
    span = row.age_span(now_ms)
    reliable = is_reliable_new_row(row)
    return {"project": row.project, "table_id": row.table_id, "record_id": row.record_id,
            "record_url": row.record_url, "persona": row.persona, "writer": row.writer,
            "platform": row.platform, "post_url": row.post_url,
            "publish_ms": row.publish_ms, "publish_inferred": row.publish_inferred,
            "line_publish_ms": row.line_publish_ms,
            "age_days": span[0] if span else None, "age_days_max": span[1] if span else None,
            "comment_count": row.comment_count, "previous_count": row.previous_count,
            "delta": row.delta, "observed_ms": row.observed_ms, "checked_ms": row.checked_ms,
            "refresh_status": row.refresh_status, "count_status": row.count_status,
            "count_stale": not reliable,
            "refresh_failed": row.count_status in (COUNT_FAILED, COUNT_UNKNOWN),
            "detail_status": "failed" if row.detail_failed else "ok",
            "surge_ms": row.surge_ms, "tier": row.tier, "hot_line": row.hot_line,
            "to_line": row.to_line, "comment_status": row.comment_status,
            "negative_status": row.negative_status, "exposure": row.exposure,
            "screenshot": row.screenshot, "archived": row.archived, "kept": row.kept,
            "overdue": row.overdue, "missing_columns": sorted(row.missing),
            "reasons": list(row.reasons), "next_step": NEXT_NEW,
            "directions": list(row.directions)}


def _basics_json(row: Any, now_ms: int) -> dict:
    span = row.age_span(now_ms)
    return {"project": row.project, "table_id": row.table_id, "record_id": row.record_id,
            "record_url": row.record_url, "persona": row.persona, "platform": row.platform,
            "post_url": row.post_url, "publish_ms": row.publish_ms,
            "publish_inferred": row.publish_inferred, "line_publish_ms": row.line_publish_ms,
            "age_days": span[0] if span else None, "age_days_max": span[1] if span else None,
            "comment_count": row.comment_count, "observed_ms": row.observed_ms,
            "checked_ms": row.checked_ms, "kept": row.kept, "overdue": row.overdue}


def _comment_row_json(row: CommentRow, now_ms: int) -> dict:
    return {**_basics_json(row, now_ms), "comment_status": row.comment_status,
            "negative_status": row.negative_status, "negative": row.negative,
            "hidden": row.hidden, "missing_columns": sorted(row.missing),
            "drops": list(row.drops), "next_steps": row.next_steps}


def _drop_row_json(row: DropRow, now_ms: int) -> dict:
    return {**_basics_json(row, now_ms), "states": list(row.states), "names": list(row.names),
            "archived": row.archived, "new_since_close": row.new}


def freshness_json(board: Optional[Board], settings: Optional[Settings] = None) -> dict:
    """/api/strategy 顶层 `freshness`：和页面首屏决策句、块①冒头小结、复制框共用同一份新鲜度与完整性判断。"""
    if board is None:
        return {"status": "unread", "fresh": False, "can_judge": False,
                "valid_new_posts": 0, "excluded_new_posts": 0,
                "stale_rows": 0, "failed_rows": 0, "unknown_rows": 0,
                "incomplete_projects": 0, "platforms": {},
                "fields": {"comments": {"fresh": False, "failed_rows": 0, "stale_rows": 0, "unknown_rows": 0},
                           "detail": {"fresh": True, "failed_rows": 0}},
                "warnings": ["策略面板尚未完成首次读表，暂不可判断"]}
    settings = settings or Settings()
    all_lines = (*board.projects, *board.others, *board.quiet_lines)
    active_lines = (*board.projects, *board.others)
    incomplete_projects = sum(1 for p in active_lines if p.error or p.incomplete)
    overdue_projects = sum(1 for p in active_lines if p.overdue_rows)
    total_stale_obs = sum(p.stale_observations for p in all_lines)
    total_failed_obs = sum(p.failed_refresh_rows for p in all_lines)
    total_detail_failed = sum(p.detail_failed_rows for p in all_lines)
    valid_new, excluded_new = partition_new_posts(board.new_posts)
    unknown_new = sum(1 for r in excluded_new if r.count_status == COUNT_UNKNOWN)
    failed_new = sum(1 for r in excluded_new if r.count_status in (COUNT_FAILED, COUNT_UNKNOWN))
    stale_new = sum(1 for r in excluded_new if r.count_status == COUNT_STALE)
    lacking_surge = sum(1 for r in valid_new if settings.fields.surge_time in r.missing)
    nocount_new = sum(1 for r in valid_new if r.to_line is None and REASON_SURGE not in r.reasons)

    platforms: dict[str, dict] = {}
    for r in board.new_posts:
        key = r.platform or "unknown"
        entry = platforms.setdefault(
            key, {"total": 0, "valid": 0, "failed": 0, "stale": 0, "unknown": 0})
        entry["total"] += 1
        if is_reliable_new_row(r):
            entry["valid"] += 1
        elif r.count_status == COUNT_UNKNOWN:
            entry["failed"] += 1
            entry["unknown"] += 1
        elif r.count_status == COUNT_FAILED:
            entry["failed"] += 1
        else:
            entry["stale"] += 1

    stale_rows = max(total_stale_obs, len(excluded_new), sum(p.overdue_rows for p in active_lines))
    comments_fresh = (len(excluded_new) == 0 and stale_rows == 0 and incomplete_projects == 0)
    can_judge = comments_fresh and lacking_surge == 0 and nocount_new == 0

    warnings: list[str] = []
    if excluded_new:
        warnings.append(describe_excluded_posts(excluded_new, board.as_of_ms, full_batch=not valid_new))
    if incomplete_projects:
        warnings.append(f"{incomplete_projects} 个项目这一趟没读全，暂不能按全量判断")
    if overdue_projects and not excluded_new:
        warnings.append(f"{overdue_projects} 个项目有行该查没查，数是旧的")
    if lacking_surge:
        warnings.append(f"{lacking_surge} 篇新帖的表缺「{settings.fields.surge_time}」，在冒头判不出")
    if nocount_new:
        warnings.append(f"{nocount_new} 篇新帖还没有评论数，待核实")

    if incomplete_projects and not board.read_tables:
        status = "unread"
    elif failed_new and not valid_new:
        status = "failed"
    elif excluded_new and not valid_new:
        status = "stale"
    elif not comments_fresh:
        status = "degraded"
    elif not can_judge:
        status = "insufficient"
    else:
        status = "fresh"

    return {
        "status": status,
        "fresh": comments_fresh,
        "can_judge": can_judge,
        "valid_new_posts": len(valid_new),
        "excluded_new_posts": len(excluded_new),
        "stale_rows": stale_rows,
        "failed_rows": max(total_failed_obs, failed_new),
        "unknown_rows": unknown_new,
        "incomplete_projects": incomplete_projects,
        "platforms": platforms,
        "fields": {
            "comments": {
                "fresh": len(excluded_new) == 0 and total_stale_obs == 0,
                "failed_rows": max(total_failed_obs, failed_new),
                "stale_rows": max(total_stale_obs - total_failed_obs, stale_new),
                "unknown_rows": unknown_new,
            },
            "detail": {
                "fresh": total_detail_failed == 0,
                "failed_rows": total_detail_failed,
            },
        },
        "warnings": warnings,
    }


def board_json(board: Board) -> dict:
    """/api/strategy 的回包（不含 error / fetched_at，那两个 panel 加）。"""
    return {"as_of_ms": board.as_of_ms,
            "close_ms": board.close_ms, "close_settling": board.close_settling,
            "projects": [_line_json(p) for p in board.projects],
            "others": [_line_json(p) for p in board.others],
            "quiet": list(board.quiet),
            "incomplete": [{"project": label, "why": why} for label, why in board.incomplete],
            "live": [_pin_row_json(r, board.as_of_ms) for r in board.live],
            "archived": [_pin_row_json(r, board.as_of_ms) for r in board.archived],
            "new_post_hours": NEW_POST_HOURS, "writer_column": board.writer_column,
            "new_posts": [_new_row_json(r, board.as_of_ms) for r in board.new_posts],
            "comments": [_comment_row_json(r, board.as_of_ms) for r in board.comments],
            "comment_archived": board.comment_archived,
            "comment_gaps": [{"project": label, "why": why} for label, why in board.comment_gaps],
            "dropped": [_drop_row_json(r, board.as_of_ms) for r in board.dropped],
            "dropped_archived": [_drop_row_json(r, board.as_of_ms)
                                 for r in board.dropped_archived],
            "drop_gaps": [{"project": label, "why": why} for label, why in board.drop_gaps],
            "drop_preview": DROP_PREVIEW}
