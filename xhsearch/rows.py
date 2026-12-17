"""一行的模型：从表里读到什么、要发哪几个请求、最后写回什么。

调用计划是这里最值钱的部分，因为它直接等于钱：

* 小红书：1 次评论调用就拿到 评论数 + 置顶 + 前 N 条。只有需要点赞/收藏
  （爆文的另一个维度）时才追加 1 次 detail，且只对新笔记追加。
* 抖音：评论接口的 comment_count 是 integer|null，为了「评论数」这一列不
  间歇性变空，detail 必须恒定兜底 —— 抖音单篇成本是小红书的两倍。

计费单位是页不是条，页大小服务端定（接口没有 page_size 参数），所以
「只要前 5 条」和「要前 20 条」一个价，整页存下来即可。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from .config import Settings
from .links import ParsedLink, id_timestamp, parse, xhs_share_url
# 直接导名字并写成一行（理由同 providers.py 顶部的历史说明）。
from .providers import (  # noqa: F401
    DETAIL_WEB, SHARE_URL, TIKHUB, get_provider, is_disabled, skip_tripped,
)

# 「巡查状态」那一列的取值。放在这里而不是 runner 里，是因为**选行**也要认它
# （熔断记过失败的行要提前复查），而 rows 不能反过来依赖 runner。
# runner 原样再导出一遍，调用方照旧写 runner.STATUS_OK。
STATUS_OK = "正常"
STATUS_SUSPECT = "疑似受限"
STATUS_GONE = "已失效"
STATUS_FAILED = "刷新失败"
STATUS_SKIPPED = "跳过"
STATUS_COOLDOWN = "冷却跳过"
# 到软截止（或整批中止）没轮到的行：**完全不写回**，最后更新时间保持原样，
# 下一轮自然重新捞起——这才是 refresh() docstring 承诺的断点续跑。
STATUS_DEFERRED = "留待下一轮"
# 被「同篇搭车」拉进来的行（见 runner.load_rows）：它自己还没到期，只是同一篇
# 内容的另一行这一轮要刷、顺手白拿一份结果。那一行没刷成（预算、截止、
# 通道倒了），这一行就**什么都不写**、一分钱不花——它本来就不该这一轮刷。
# 内部状态，从不落表。
STATUS_RIDE_SKIPPED = "同篇未刷到"


@dataclass
class ToolCall:
    platform: str            # "xhs" | "douyin"
    purpose: str             # "comments" | "detail"
    arguments: dict[str, Any]
    # 有值 = 补充的那一页（小红书「最新」排序）：这一轮评论数超过它才发，
    # 发不成也不影响这一行的结论（和 detail 一样）。见 Settings.latest_comments_over。
    min_count: Optional[int] = None
    # 有值 = 展开楼中楼（小红书、抖音）：不是一次请求，是「最多这么多次」。要展开哪几条
    # 评论得等评论页回来才知道，由 runner 按这一轮的评论一条条发（每次带上
    # comment_id）。发不成也不影响这一行的结论。见 Settings.reply_pages_per_post。
    max_calls: Optional[int] = None

    @property
    def latest_page(self) -> bool:
        return self.purpose == "comments" and self.arguments.get("sort") == SORT_LATEST

    @property
    def reply_pages(self) -> bool:
        return self.purpose == PURPOSE_REPLIES

    @property
    def requests(self) -> int:
        """最多发几次请求（预算按它预留）。"""
        return self.max_calls if self.max_calls is not None else 1


# 评论排序的抽象名，两家各自翻译（providers._sdx_build / _tikhub_build）。
SORT_DEFAULT = "default"
SORT_LATEST = "latest"
# 用途：楼中楼那一页（providers.REPLIES 是同一个字符串）。
PURPOSE_REPLIES = "replies"
# 「预计花费」（乐观口径）猜一篇帖子有没有折叠的楼中楼：表里评论数超过一页
# （10 条）才算它会展开满。预算预留（悲观口径）一律按满额算。
REPLY_ESTIMATE_OVER = 10
# 认「旧帖留下的格子」时，链接 ID 的创建时刻往前让的余量（Row.post_start_ms）：
# ID 是平台服务器的时钟，跟我们差几分钟很正常，让一小时足够，又远小于重发的间隔。
REPOST_ID_SLACK_MS = 3_600_000


# 「作品ID」那一格的写法：`7584415806646124545 ← https://v.douyin.com/abc/`
# （小红书：`6ad8209b0000000000000001 ← xhslink.cn/o/ExAmPlE1`）。
# 箭头右边是**当时展开的那条短链**：运营哪天把「反馈链接」换成另一条，
# 两边对不上，这一格就自动作废、下一轮重新展开——存下来的 ID 永远只替
# 它自己那条链接说话。
_RESOLVED_RE = re.compile(r"^\s*([0-9a-f]{24}|\d{6,})\s*←\s*(\S+)\s*$", re.I)
# 存下来的 ID 也要像这个平台的 ID：抖音是一串数字，小红书是 24 位十六进制。
_RESOLVED_SHAPE = {"douyin": re.compile(r"^\d{6,}$"),
                   "xhs": re.compile(r"^[0-9a-f]{24}$", re.I)}


def format_resolved_id(aweme_id: str, url: str) -> str:
    """短链展开结果 → 「作品ID」那一格要写的字。"""
    return f"{aweme_id} ← {url}"


def read_resolved_id(cell: str, url: Optional[str],
                     platform: str = "douyin") -> Optional[str]:
    """「作品ID」那一格存的 ID，**仅当它是从这条链接展开出来的**、而且长得像
    这个平台的 ID。"""
    if not cell or not url:
        return None
    found = _RESOLVED_RE.match(cell)
    if not found:
        return None
    if found.group(2).rstrip("/") != url.strip().rstrip("/"):
        return None
    shape = _RESOLVED_SHAPE.get(platform)
    if shape is None or not shape.match(found.group(1)):
        return None
    return found.group(1)


def _utc(ms: Optional[int]) -> Optional[datetime]:
    """毫秒时间戳 → UTC 时间。脏值返回 None，**绝不抛异常**。

    feishu.read_timestamp_ms 已经挡过一次范围，这里是第二道：Row 也可能被
    直接构造（测试、tools、未来的其它读源）。datetime.fromtimestamp 对
    超范围的值抛 OverflowError/OSError，而这个调用发生在**选行阶段**——
    一格脏日期就能让整张表一行都刷不了。
    """
    if ms is None:
        return None
    try:
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


@dataclass
class Row:
    record_id: str
    link_cell: str
    publish_time_ms: Optional[int] = None
    # 评论关键词组：任一出现在第一页评论里即算命中（不区分大小写）。
    seed_keywords: list[str] = field(default_factory=list)
    # 负面词/竞品词组：查的是**别人**写了什么，和上面正好相反。
    # 两者共用同一份第一页评论，不额外发请求。
    negative_keywords: list[str] = field(default_factory=list)
    # 「流量状态」的现值。在原行重发以后、还没量到新帖之前（old_post_measured），旧帖的
    # 档位、疑似限流、失效类标签读进来就拿掉（表里其实还挂着，拿掉的那几个在 old_post_tags）。
    current_tags: list[str] = field(default_factory=list)
    # 「实时数据.评论数」那一格的现值（名字是历史原因：runner 写新评论数时把它搬进「上次评论数」）。
    # old_post_measured 的行读成空着：旧帖的数不拿来比。
    previous_comment_count: Optional[int] = None
    last_updated_ms: Optional[int] = None
    # 「评论数观测时间」那一格：上面那个评论数是哪一刻量到的（Fields.count_observed_at）。
    # 和「最近检查时间」不是一回事：取不到内容的轮次推进那一格，不推进这一格。见 count_measured_ms。
    count_observed_ms: Optional[int] = None
    consecutive_failures: int = 0
    # 「诊断信息」那一格里有没有「数据通道看不到」那句（providers.RESTRICTED_MARK）。这一轮详情接口
    # 又没给可见性回答时，runner 把这句接着写下去（runner.STILL_BLIND）：只有真回答了才清掉，
    # 面板上点过「已处理」的那一条才不会因为中间一轮没查成就重新冒出来。读表时没请求这一列就是 False。
    channel_blind_before: bool = False
    # 「置顶状态」单选的现值：上一轮是 置顶成功/置顶掉了、这一轮没置顶
    # → 置顶掉了；否则 → 无置顶。「掉了」和「从来没有」的区分全靠它。
    # old_post_measured 的行读成空着：旧帖置顶过不算，新帖没置顶写「无置顶」，不写「置顶掉了」。
    pin_status: str = ""
    # 「评论状态」现值：手填的（不是机器那两个值）不覆盖。
    comment_status: str = ""
    # 「起量时间」那一格的现值。None = 还没起过量，这一轮判起量就写；
    # 有值 = 已经记过第一次，之后再猛的一轮也不覆盖它。
    # 早于这篇帖子最早可能存在的时刻的（在原行重发前旧帖留下的），读进来就当空着，
    # 见 drop_old_post_stamps。
    surge_time_ms: Optional[int] = None
    # 表里那一格原来的起量时间，**只在它被认成旧帖留下的时候有值**。不从表里读：
    # 只由 drop_old_post_stamps（row_from_record 构造完调的）置位，runner 写新的
    # 起量时间时拿它在诊断信息里补一句「原来那格是旧帖的」。
    old_post_surge_ms: Optional[int] = None
    # —— 在原行重发以后，第一次量到新帖之前（小修第二步）——
    # 下面几格都**不从表里读**：只由 drop_old_post_stamps（row_from_record 构造完调的）置位。
    # old_post_measured = 这一行现在的评论数是在这篇帖子发出来之前量的（count_measured_ms 早于
    # post_start_ms），这一行的机器状态是重发前旧帖的：上次评论数、置顶状态、限流前评论数、
    # 两格整理基线读成空着，旧档位和疑似限流从流量状态里拿掉，按新帖算。
    old_post_measured: bool = False
    # 旧帖的评论数（表里「实时数据.评论数」那一格原来的数）。只给诊断用，不拿来比。
    old_post_count: Optional[int] = None
    # 从流量状态里拿掉的那几个标签（表里其实还挂着）。runner 写回时把它们撤掉，
    # 写回前重读现值（_reconcile_tags）也照样拿掉，见 TagPlan.retract。
    old_post_tags: list[str] = field(default_factory=list)
    # 旧的「限流前评论数」。非 0 时 runner 在这一轮写回 0（跟着流量状态那一列走）。
    old_post_throttle: Optional[int] = None
    # 旧的「置顶状态」（表里那一格读成空着之前的值）。只给诊断用：小红书行是「置顶成功」「置顶掉了」、
    # 这一轮通道看不到置顶时，runner 在重发那句后面请人手工清这一格（机器不清、不等）。
    old_post_pin: str = ""
    # 旧帖的失效记录（连续失败次数、巡查状态、失效类标签）也当旧帖的、读成了空。
    # False = 认出来了，但最近一次检查已经在这篇发出来之后、连续失败次数 ≥ 1：那是新帖自己的
    # 两击定罪，照旧（见 _old_post_state）。True 的行这一轮写回时连续失败次数写 0
    # （runner._clear_old_post_strikes）。
    old_post_strikes: bool = False
    queued: bool = False
    # 「是否巡查」那一格的现值。日常巡查（sweep）只看勾着的行；**queue 不看它**
    # ——勾「排队刷新」是人明确说「我现在就要这一行的数据」，和「这一行日常
    # 要不要维护」是两件事（见 load_rows）。读回来只为了在日志里说清
    # 「这一批里有 N 行没开巡查」，让这种主动取数在运行历史里看得见。
    monitoring: bool = True
    # 在「老帖继续查」名单上（面板上点的，存在「面板设置」keep.posts，见 keep.py）。
    # 不从表里读：只由 mark_kept 置位。满归档天数之后照最后一档接着查，见 refresh_interval_hours。
    keep_watching: bool = False
    # 「蓝词字段」的现值（人工填的 + 机器此前回填的）。回填只追加表里还没有
    # 的词，所以得先知道有哪些；空着 = 还没抓到过，每轮都要扫。
    blue_words: list[str] = field(default_factory=list)
    # 「蓝词来源」的现值。行首记着每次扫描时的档位，是「爆贴/大爆那一次
    # 复扫做过没有」的账（见 analyze.plan_blue_word_scan）。
    blue_word_sources: str = ""
    # 「评估基线评论数 / 评估基线时间」的现值：评估中的增长判据拿这一轮和它比
    # （见 analyze._eval_growth）。两格都有才算有基线。
    # 基线时间早于这篇帖子最早可能存在的时刻的（旧帖留下的），读进来两格一起当空着，
    # 见 drop_old_post_stamps。
    eval_baseline_count: Optional[int] = None
    eval_baseline_ms: Optional[int] = None
    # 「限流前评论数」那一格（0 / 空 = 没有在跟的掉量），见 Fields.throttle_baseline。
    # old_post_measured 的行读成空着（旧帖的掉量不跟），原值在 old_post_throttle。
    throttle_baseline: Optional[int] = None
    # 「巡查状态」的现值。选行只用它认一种情况：熔断记过一次失败的行
    # （刷新失败 + 连续失败次数 ≥ 1），要在 breaker_recheck_hours 之后提前复查，
    # 而不是等分层间隔、也不是排队勾一在就每 5 分钟重刷。
    # 旧帖的失效记录（old_post_strikes）读成空着，「连续失败次数」读成 0：不按失效退避。
    refresh_status: str = ""
    # 「作品ID」那一格的现值：抖音短链上一次展开出来的 aweme_id（带着它
    # 对应的那条短链，见 read_resolved_id）。对得上就直接用 ID，不再展开。
    resolved_id_cell: str = ""
    # —— 数据整理基线（见 analyze.recollect_check）——
    # 「数据整理」原文（AI 读截图吐的那行字），从里面拆出这次整理的互动量。
    collation_text: str = ""
    # 「整理时评论数」「整理时互动数」「整理状态」三格的现值。
    # old_post_measured 的行前两格读成空着（旧帖的基线会把新帖的「要不要重新整理」判晚），
    # 「整理状态」不动，见 drop_old_post_stamps。
    collation_comments: Optional[int] = None
    collation_interactions: Optional[int] = None
    collation_status: str = ""
    # 由 load_rows 置位：这一行自己没到期，是因为同一篇内容的另一行到期了才被
    # 带进来的。它只吃这一轮已经取到的结果，绝不单独花钱（见 STATUS_RIDE_SKIPPED）。
    ride_along: bool = False

    _parsed: Optional[ParsedLink] = field(default=None, repr=False, compare=False)

    @property
    def parsed(self) -> ParsedLink:
        """这一格链接的解析结果，**加上机器已经知道的 ID**。

        抖音短链本身不带 aweme_id。以前每一轮都要现场跟一次 302 才知道是哪个
        作品，展不开（短链过期、落地页改版、网络抖动）的那一轮就只能走贵 14 倍
        的 SocialDataX，只配 TikHub 时干脆跳过。第一次展开成功后机器把 ID 记进
        「作品ID」，之后这一行就是 ID 形态，和贴了完整链接的行一样走。
        """
        if self._parsed is None:
            link = parse(self.link_cell)
            if link.platform in ("douyin", "xhs") and not link.content_id:
                known = read_resolved_id(self.resolved_id_cell, link.url, link.platform)
                if known:
                    link = ParsedLink(link.platform, known, None, link.raw)
            self._parsed = link
        return self._parsed

    def content_key(self) -> Optional[tuple[str, str]]:
        """这一行是哪一篇内容：（平台, ID）。拿不到 ID 的（小红书短链、没展开过的
        抖音短链）返回 None——光看链接文字认不出两条短链是不是同一篇。"""
        link = self.parsed
        if link.platform and link.content_id:
            return (link.platform, link.content_id)
        return None

    def id_publish_ms(self, now: Optional[datetime] = None) -> Optional[int]:
        """链接 ID 里自带的发布时刻（毫秒）。解不出、或解出来在未来，返回 None。"""
        link = self.parsed
        seconds = id_timestamp(link.platform, link.content_id)
        if seconds is None:
            return None
        now = now or datetime.now(timezone.utc)
        # 给一天余量：ID 是平台服务器的时钟，跟我们差几分钟很正常；
        # 差出一天以上就不是这种编码的 ID 了。
        if seconds > now.timestamp() + 86400:
            return None
        return seconds * 1000

    def post_start_ms(self, settings: Settings,
                      now: Optional[datetime] = None) -> Optional[int]:
        """这一行**现在这篇帖子**最早可能存在的时刻（毫秒）。None = 判不了。

        团队重发帖子是在飞书原行换链接、换发布时间，不新开一行（TV D-207：换了
        时间就当新的一篇）。带时间戳的机器格子（起量时间、评估基线时间）早于这个
        时刻，就不可能属于现在这篇，是重发前旧帖留下的（见 drop_old_post_stamps）。

        取下面两样里**较晚**的那个：

        1. 「发布时间」那一格所在那**一天的零点**，按表的显示时区（Display，
           不写死 +8）。用零点不用时刻本身：日期列只有日子、同一天里先起量后补
           时刻的都不会误伤。发布时间在未来的不用——那是填错了，analyze.decide
           另有诊断，这里拿它当下限会把真起量藏掉。
        2. 链接 ID 里编的创建时刻减 REPOST_ID_SLACK_MS（平台时钟和我们差几分钟
           很正常）。定时发布的帖 ID 比发布早，只会让下限更早，安全。

        两样都没有（没填发布时间、链接解不出 ID 时间，比如小红书短链）→ None，照旧。
        """
        now = now or datetime.now(timezone.utc)
        candidates: list[int] = []
        published = _utc(self.publish_time_ms)
        if published is not None and published <= now:
            day = published.astimezone(settings.display.tz()).replace(
                hour=0, minute=0, second=0, microsecond=0)
            candidates.append(int(day.timestamp() * 1000))
        created = self.id_publish_ms(now)
        if created is not None:
            candidates.append(created - REPOST_ID_SLACK_MS)
        return max(candidates) if candidates else None

    def count_measured_ms(self) -> Optional[int]:
        """「实时数据.评论数」那个数是哪一刻量到的：「评论数观测时间」；那一格空着、或表里没有
        这一列，退回「最近检查时间」。None = 两样都没有。

        观测时间优先：取不到内容的轮次也推进「最近检查时间」，但不推进观测时间，所以重发后
        第一次巡查失败了，下一轮照样认得出这一行的评论数还是旧帖的（drop_old_post_stamps）。
        没有观测时间列的老表退回最近检查时间，失败一轮之后就认不出了（docs/运营手册.md 常见问题）。
        """
        return self.count_observed_ms if self.count_observed_ms is not None else self.last_updated_ms

    def schedule_publish_ms(self, settings: Settings,
                            now: Optional[datetime] = None) -> Optional[int]:
        """**分层和归档**用的发布时刻：表里填了就用表里的；空着就用链接 ID
        推一个**最晚可能**的发布时刻。

        「发布时间」空着的行以前按最快一档（8 小时）一直刷、**永远不归档**
        （现在连 ID 也解不出的干脆不巡查，见 refresh_interval_hours），
        一条小红书一个月就是 ¥6.5，而且没有尽头。两个平台的 ID 里编着创建
        时刻（见 links.id_timestamp），但 ID 创建不等于发布：定时发布的笔记
        ID 在排期那一刻就有了，真正发出去可能晚好几天。直接拿 ID 时间当发布
        时间，一条定时发布的帖子会被当成「已经很老了」——分层刷得更慢，甚至
        还活着就被归档、从此没人看。

        所以这里取**最晚可能的发布时刻** = ID 时间 + 定时发布最长的提前量
        （RefreshTiers.inferred_publish_margin_days）。拿它算出来的帖龄只会
        比真实的小、不会比真实的大：任何一条帖子都不会因为这一刀刷得比
        「填了真实发布时间」更慢，也不会更早归档。代价是没定时的帖子在头
        两周多按快档刷几次——比起以前的「永远 8 小时」，还是有尽头的。

        **热度档位不用它**（见 age_hours）：那是给人看的结论，宁可照旧报
        「发布时间是空的，判不了」，也不拿一个推出来的时刻去打「无水花」。
        填了但填成未来的时间同样不换成 ID 时间：那是填错了，诊断信息要
        照实报出来让人去改（见 analyze.decide）。
        """
        if self.publish_time_ms is not None:
            return self.publish_time_ms
        created = self.id_publish_ms(now)
        if created is None:
            return None
        now = now or datetime.now(timezone.utc)
        latest = created + int(settings.refresh.inferred_publish_margin_days * 86_400_000)
        # 链接都在表里了，帖子不可能还没发：最晚也就是此刻。
        return min(latest, int(now.timestamp() * 1000))

    def schedule_age_days(self, settings: Settings,
                          now: Optional[datetime] = None) -> Optional[float]:
        """分层和归档用的帖龄（天）。见 schedule_publish_ms。"""
        published = _utc(self.schedule_publish_ms(settings, now))
        if published is None:
            return None
        now = now or datetime.now(timezone.utc)
        return (now - published).total_seconds() / 86400

    def publish_time_inferred(self, now: Optional[datetime] = None) -> bool:
        """这一行的刷新节奏是不是从链接 ID 推出来的（表里「发布时间」空着）。"""
        return self.publish_time_ms is None and self.id_publish_ms(now) is not None

    def age_hours(self, now: Optional[datetime] = None) -> Optional[float]:
        """**表里填的**发布时间到现在多少小时。热度档位（观察中 / 无水花）只认它。"""
        published = _utc(self.publish_time_ms)
        if published is None:
            return None
        now = now or datetime.now(timezone.utc)
        return (now - published).total_seconds() / 3600

    def age_days(self, now: Optional[datetime] = None) -> Optional[float]:
        hours = self.age_hours(now)
        return None if hours is None else hours / 24

    def in_cooldown(self, settings: Settings, now: Optional[datetime] = None) -> bool:
        """刚刷过就别再刷。

        这是对「有人连点 200 次按钮」的完整回答：连点 200 次 = 1 次真实调用。
        """
        window = settings.safety.cooldown_seconds
        updated = _utc(self.last_updated_ms)
        if not window or updated is None:
            return False
        now = now or datetime.now(timezone.utc)
        elapsed = (now - updated).total_seconds()
        # 负数 = 表里的「最近检查时间」在未来（时钟漂移或人工填错）。
        # 按「不在冷却里」处理：让它至少能被刷一次并把时间戳纠正回来，
        # 否则这一行会被一个未来时间锁死到那个时间点为止。
        return 0 <= elapsed < window

    def hours_since_check(self, now: Optional[datetime] = None) -> float:
        """距上次检查过了多少小时。从没刷过 = +∞（等最久的那种）。"""
        updated = _utc(self.last_updated_ms)
        if updated is None:
            return float("inf")
        now = now or datetime.now(timezone.utc)
        return (now - updated).total_seconds() / 3600

    @property
    def is_suspect(self) -> bool:
        """这一行挂着「疑似受限」：流量状态里有「疑似受限」（2026-12-10 起），
        或巡查状态还是旧版的「疑似受限」（过渡兼容）。"""
        return (self.refresh_status == STATUS_SUSPECT
                or STATUS_SUSPECT in (self.current_tags or ()))

    def is_suspect_row(self, settings: Optional[Settings] = None) -> bool:
        """同 is_suspect，但按 settings.tags.suspect 认自定义标签名。"""
        if settings is None:
            return self.is_suspect
        return (self.refresh_status == STATUS_SUSPECT
                or settings.tags.has_suspect(self.current_tags))

    @property
    def breaker_strike_pending(self) -> bool:
        """上一轮的失效判定被熔断挡下、只记了一次失败：等着第二次看。

        判据是「巡查状态=刷新失败 且 连续失败次数 ≥ 1」。刷新失败本身不涨计数
        （网络抖动对「内容还在不在」没有证据力），所以这个组合几乎只有熔断轮
        会写出来。唯一的旁路是「上一轮疑似受限、这一轮网络失败」的行——它也会
        被提前复查一次，一行的钱，可以接受。
        """
        return self.refresh_status == STATUS_FAILED and (self.consecutive_failures or 0) >= 1

    @property
    def suspect_recheck_pending(self) -> bool:
        """上一轮记了一次嫌疑（流量状态=疑似受限、巡查状态=正常，或旧版巡查状态=疑似受限）、
        等着第二次看的行。

        2026-12-09 运营定：疑似受限的行 1 小时后复查（Safety.breaker_recheck_hours），
        不等分层间隔（老帖是 72 小时）——第一次查不到的帖要尽快给出第二次结论，
        品牌方点开打不开的帖不能在表上挂三天「疑似受限」。见 is_due。

        同时认「巡查状态=正常 且 连续失败次数 ≥ 1」：表里还没建「疑似受限」选项时，
        标签写入会被安全跳过，但计数已经写上去了，1 小时后仍应照常复查。
        """
        return ((self.is_suspect or self.refresh_status == STATUS_OK)
                and (self.consecutive_failures or 0) >= 1)

    def has_suspect_recheck_pending(self, settings: Settings) -> bool:
        """同 suspect_recheck_pending，按 settings.tags.suspect 认标签名。"""
        return ((self.is_suspect_row(settings) or self.refresh_status == STATUS_OK)
                and (self.consecutive_failures or 0) >= 1)

    @property
    def verdict_unresolved(self) -> bool:
        """行上挂着一个还没被推翻的「查不到」结论：疑似受限、已失效，或者中间夹了一轮
        刷新失败、计数还在（刷新失败不动计数和失效标签），以及选项还没建但计数 ≥ 1 的正常行。

        这种行复查时评论页照常不算它还在的证据（查不到的帖评论接口也照常回答），要等
        detail 答上来：计划里没有 detail 时 runner 当场补查一次（_check_visibility 的
        recheck），detail 没查成时保留原结论。
        """
        return (self.is_suspect
                or self.refresh_status == STATUS_GONE
                or (self.refresh_status in (STATUS_OK, STATUS_FAILED)
                    and (self.consecutive_failures or 0) >= 1))

    def has_unresolved_verdict(self, settings: Settings) -> bool:
        """同 verdict_unresolved，按 settings.tags 认标签名。"""
        return (self.is_suspect_row(settings)
                or self.refresh_status == STATUS_GONE
                or (self.refresh_status in (STATUS_OK, STATUS_FAILED)
                    and (self.consecutive_failures or 0) >= 1))

    # 已归档的疑似受限行只在第一次嫌疑之后这么多小时内给一次复查：运营手动勾「排队刷新」
    # 查一篇老帖、第一次查不到，1 小时后机器自己补上第二次；更早以前的嫌疑不翻旧账。
    # 那次复查详情接口没查成时 runner 把计数清零（不再 suspect_recheck_pending），
    # 不然每次都推进「最近检查时间」，这个窗口跟着往后挪，老帖每小时查一次停不下来。
    ARCHIVED_SUSPECT_WINDOW_HOURS = 24.0

    def in_breaker_hold(self, settings: Settings, now: Optional[datetime] = None) -> bool:
        """熔断记过失败之后的等待期内：**排队勾也不接**。

        这是死循环的那一刀。熔断轮以前不推进「最近检查时间」也不清排队勾，
        本意是「这一行没有结论，下一轮接着来」；可 cron 每 5 分钟一轮，
        同一批行每轮重刷、每轮再熔断，一天烧两百多块，没有任何东西让它停。
        现在熔断轮照常盖时间戳、记一次失败，这里按时间戳把它挡 breaker_recheck_hours，
        到点复查一次，还取不到就按两击定罪判失效往下走（owner 2026-09 拍板：
        「最多两次，两次还不行就算失效」）。

        已经挂着「疑似受限」标签的行只是复查时碰上网络抖动（巡查状态=刷新失败），
        不是熔断拦下的：不挡运营手动勾「排队刷新」。
        """
        if not self.breaker_strike_pending or self.is_suspect_row(settings):
            return False
        since = self.hours_since_check(now)
        return 0 <= since < settings.safety.breaker_recheck_hours

    def refresh_interval_hours(self, settings: Settings,
                               now: Optional[datetime] = None) -> Optional[float]:
        """这一行现在按几小时的间隔刷；None = 不自动刷：已归档，或者帖龄算不出来。

        **档位按「上一次检查那一刻」的帖龄算，不是按此刻的帖龄算。**
        这是为了让「下次检查时间」那一列说的是真话：档位按此刻算的话，
        中午显示「下次 14:00」的行，下午一跨过 2 天线就自己变成
        「次日 06:00」——14:00 什么也没发生，而运营完全看不出为什么。
        改成按上次检查时刻定档之后，`最近检查时间 + 间隔` 是一个**定值**，
        表里那个公式算出来的就是机器真正会用的时间。
        代价是跨档前后多刷一轮（按旧档多刷一次就转档了），可以忽略。

        归档仍然看**当下**的帖龄：归档就是归档，不该因为上次检查发生在
        归档线之前就再刷一轮。

        **帖龄算不出来的行不自动巡查**（「发布时间」空着、链接里也解不出 ID
        时间，比如小红书短链；owner 2026-10-16 拍板）。以前按最快一档兜底，
        而这种行永远跨不过归档线——一直按 8 小时刷、一直花钱，没有尽头。
        补上发布时间，下一轮就开始查；「排队刷新」和手动刷一行不看到期，照常管用。
        面板项目卡「没填发布时间」数的就是这些行。

        **「老帖继续查」名单上的行**（keep_watching，需求方 2026-12-07 提的）过了归档线
        不归档，照最后一档（kept_interval_hours，默认 72 小时）接着查。评估中那 24 小时的窗口
        在线外不缩（每篇每月不到 1 块的承诺按 72 小时算）；已失效照常退避 72 → 144 → 288 小时。
        """
        published = _utc(self.schedule_publish_ms(settings, now))
        if published is None:
            return None  # 帖龄算不出来：不自动巡查
        past_line = self.past_archive_line(settings, now)
        if past_line and not self.keep_watching:
            return None  # 已归档
        updated = _utc(self.last_updated_ms)
        if past_line:
            # 满归档天数、在「老帖继续查」名单上：照最后一档。不能走下面按上次检查定档那一套——
            # 上次检查也在线外时那里拿到 None、兜底成最快一档（8 小时，贵 9 倍）。
            interval = settings.refresh.kept_interval_hours()
        elif updated is None:
            # 从没刷过：按最快的那一档（is_due 对从没刷过的行本来就判到期）。
            interval = settings.refresh.fastest_interval_hours()
        else:
            age_at_check = (updated - published).total_seconds() / 86400
            interval = settings.refresh.interval_hours_for_age(age_at_check)
            # None 只可能出现在「最近检查时间」是未来时间的脏数据上（此刻还没
            # 归档、上次检查却已经过了归档线）。兜底成最快档，让它能被刷一次
            # 把那个时间戳纠正回来。
            if interval is None:
                interval = settings.refresh.fastest_interval_hours()
        if interval is not None and not past_line and self.in_eval_window(settings):
            # 评估中的增长判据要每个窗口看一次：发布 8 天以后的档位是 72 小时，
            # 凑不出 24 小时的窗口。判出无水花（或升了爆贴）就回到分层节奏。
            interval = min(interval, settings.thresholds.eval_window_hours)
        backoff = self.gone_backoff_hours(settings)
        if interval is not None and backoff is not None:
            interval = max(interval, backoff)
        return interval

    def past_archive_line(self, settings: Settings, now: Optional[datetime] = None) -> bool:
        """此刻已经过了这张表的归档线（帖龄算得出来、而且没有哪一档管它）。"""
        age = self.schedule_age_days(settings, now)
        return age is not None and settings.refresh.interval_hours_for_age(age) is None

    def in_eval_window(self, settings: Settings) -> bool:
        """这一行是不是正在走「评估中」的增长判据：记过基线、现在还是评估中。

        认基线而不是认评论数：基线是 analyze 真进了这条判断才写的（表里
        填了发布时间、满了起算小时、两列都建了），这里不用再把那几个条件
        抄一遍。还没记基线的老帖下一次照常按分层节奏查，那一次记上基线，
        之后就按窗口查——和「从下一次巡查开始建基线，24 小时后判」一致。
        """
        if self.eval_baseline_count is None or self.eval_baseline_ms is None:
            return False
        if self.publish_time_ms is None:
            return False      # 热度档位只认表里的发布时间，空了就判不了
        t = settings.tags
        return t.top_tier(self.current_tags) == t.evaluating and t.flop not in self.current_tags

    def gone_backoff_hours(self, settings: Settings) -> Optional[float]:
        """已失效的行多久再看一次；None = 不是已失效的行，按分层走。

        已失效以前和活帖一个节奏：发布第 1 天死掉的笔记，归档前还要按
        8 / 24 / 72 小时再查十几次，而 TikHub 查一条不存在的笔记**照样扣钱**
        （返回一个空壳，见 docs/供应商对比.md 3.1）。这十几次几乎只买得到
        同一个答案。

        但也不能一判死就再也不看：两击定罪认的是启发式的空壳，审核中的
        笔记偶尔会这样「死」一阵再回来。所以退避而不是停刷——从最慢那一档
        起步，之后每再确认一次死讯就翻一倍（「连续失败次数」每次失效都 +1）：
        默认 72 → 144 → 288 小时……发布第 1 天死掉的笔记归档前只再看三次左右。
        真活过来了，那一轮成功会把计数清零、巡查状态写回「正常」，节奏自动复原。
        人工勾「排队刷新」不受影响，随时可以手动复查。
        """
        if self.refresh_status != STATUS_GONE:
            return None
        slowest = settings.refresh.slowest_interval_hours()
        if slowest is None:
            return None
        extra = max(0, (self.consecutive_failures or 0) - settings.safety.strikes_before_gone)
        # 封顶 2^10：计数被人手填成一个离谱的大数时，别算出一个溢出的间隔。
        return slowest * 2 ** min(extra, 10)

    def due_interval_hours(self, settings: Settings,
                           now: Optional[datetime] = None) -> Optional[float]:
        """这一行实际按多少小时一刷：分层间隔，再套上两击定罪的提前复查。None = 不自动刷。

        is_due 和派发排序（overdue_hours）共用这一个数：只在 is_due 里提前，积压的
        轮次里提前复查的行仍按分层间隔排队，1 小时的复查会被拖到 72 小时。
        """
        interval = self.refresh_interval_hours(settings, now)
        recheck = settings.safety.breaker_recheck_hours
        if interval is None:
            # 已归档。例外：刚记了一次嫌疑的疑似受限行（多半是运营勾排队刷新查的老帖）
            # 给一次 1 小时后的复查，把两击定罪走完。
            if not (self.has_suspect_recheck_pending(settings)
                    and self.hours_since_check(now) < self.ARCHIVED_SUSPECT_WINDOW_HOURS):
                return None
            return recheck
        if self.breaker_strike_pending or self.has_suspect_recheck_pending(settings):
            # 熔断只记了一次失败的行、记了一次嫌疑（疑似受限）的行：不等分层间隔
            # （老帖是 72 小时），等待期一过就复查，给「两次」一个明确的第二次。
            interval = min(interval, recheck)
        return interval

    def is_due(self, settings: Settings, now: Optional[datetime] = None) -> bool:
        """按分层策略判断这一行现在该不该刷。"""
        interval = self.due_interval_hours(settings, now)
        if interval is None:
            return False
        updated = _utc(self.last_updated_ms)
        if updated is None:
            return True   # 在管、没归档、从来没刷过
        now = now or datetime.now(timezone.utc)
        elapsed_hours = (now - updated).total_seconds() / 3600
        # 未来的更新时间同样按「该刷」处理：否则一个填错的日期能让这一行
        # 长期不到期，而且没有任何人会发现。
        # 余量（DUE_SLACK_MINUTES）只在 sweep 一天跑固定几次的部署上有用，
        # 见 RefreshTiers.due_slack_minutes。
        return elapsed_hours < 0 or settings.refresh.window_reached(elapsed_hours, interval)

    def overdue_hours(self, settings: Settings,
                      now: Optional[datetime] = None) -> float:
        """逾期了多久（小时）。**派发排序用的就是它，越大越先刷。**

        以前派发顺序就是飞书返回的表顺序，中间没有任何排序：到期行数超过
        单轮预算时，排在表上面的那批每一轮都先花掉预算，表尾那批系统性地、
        反复地输——不是随机漂移，是固定歧视。

        从没刷过 = +∞（等最久，最该先刷）；已归档 = -∞（本来就不该刷）。
        「最近检查时间」是未来时间的脏行会算出一个很负的值、排到最后：
        它确实需要被刷一次纠正时间戳，但让整列填错的脏数据插到真正饿着的
        行前面更糟——有余量的轮次里它照样会被刷到。
        """
        interval = self.due_interval_hours(settings, now)
        if interval is None:
            return float("-inf")
        return self.hours_since_check(now) - interval


def drop_old_post_stamps(row: Row, settings: Settings,
                         now: Optional[datetime] = None) -> Row:
    """在原行重发（TV D-207）以后，旧帖留下的带时间戳的格子不算现在这篇的。**纯函数**：
    不改传进来的 Row、不碰表、不发请求；要改就返回一个改过的副本，不用改就原样返回。

    runner.row_from_record 构造完 Row 就调它，所以所有读侧（巡查、面板、流量看板、
    数据大库、策略面板、日报）读到的是同一个值。第一步只管两样能自己证明属于旧帖的：

    * 「起量时间」早于 Row.post_start_ms → 当空着（这一轮判起量就按这一篇重新写），
      原值记在 old_post_surge_ms，runner 在诊断里说一声；
    * 「评估基线时间」早于它 → 基线两格一起当空着（两格都有才算有基线），评估中的
      增长判据下一次进来重新记，不拿旧帖的基线把新帖提前判成无水花。只有一格的
      本来就当没有基线（analyze._eval_growth），这里不动它、不另加判断。

    第二步（重发后第一次检查当新帖）：这一行的评论数是在这篇发出来之前量的
    （Row.count_measured_ms 早于 post_start_ms，置 old_post_measured）→ 这一行现在的机器状态
    都是重发前旧帖的，见 _old_post_state。量到新帖的那一轮写了新的评论数观测时间，之后就
    认不出了，照常；取不到内容的轮次不推进观测时间，下一轮还认得出。「蓝词字段」「蓝词来源」
    不在这里（人和机器共用、只追加，要不要重来留给 owner）。

    表里那几格原样不动：读的时候认出来就够了，下一次真写会覆盖。
    """
    start = row.post_start_ms(settings, now)
    if start is None:
        return row
    changes: dict[str, Any] = {}
    if row.surge_time_ms is not None and row.surge_time_ms < start:
        changes.update(surge_time_ms=None, old_post_surge_ms=row.surge_time_ms)
    if (row.eval_baseline_count is not None and row.eval_baseline_ms is not None
            and row.eval_baseline_ms < start):
        changes.update(eval_baseline_ms=None, eval_baseline_count=None)
    measured = row.count_measured_ms()
    if measured is not None and measured < start:
        changes.update(_old_post_state(row, settings, start))
    return replace(row, **changes) if changes else row


def _old_post_state(row: Row, settings: Settings, start: int) -> dict[str, Any]:
    """评论数是重发前量的那一行，读进来要改成什么（drop_old_post_stamps 的第二步）。

    * 「实时数据.评论数」→ 空着（旧帖的数不拿来比：不算增量、不判掉量、不判起量），原值记在 old_post_count；
    * 「置顶状态」→ 空着（这一轮按新帖量到的写「置顶成功」或「无置顶」，不写「置顶掉了」），原值记在 old_post_pin；
    * 「限流前评论数」→ 空着（旧帖的掉量不跟），原值记在 old_post_throttle；
    * 「整理时评论数」「整理时互动数」→ 空着：拿旧帖的基线比新帖，新帖要涨过旧帖的数才报「需重新整理」，
      换了一份整理碰巧互动量一样也认不出来；置空就按这一轮重记（analyze.recollect_check 本来就认
      「基线空着 = 重新记」，写的是真数，不写空）。「整理状态」不是基线（只拿来比要不要重写），
      「数据整理」原文和截图是人 / AI 填的，都不动；
    * 「流量状态」里拿掉机器**可撤回**的标签（Tags.retractable：热度档位、疑似受限、失效类标签、退役旧名）
      和「疑似限流」（sticky，但它是旧帖掉量的结论），拿掉的记在 old_post_tags，runner 写回时撤掉。
      「风控中」（owner 定的 sticky，人摘）和人工标签（不在机器命名空间里）一个都不动；
    * 失效记录（「连续失败次数」→ 0、「巡查状态」→ 空）：选行不按旧帖的失效退避、熔断记录，按新帖的分层到期。

    失效记录有一个例外：「最近检查时间」已经在这篇发出来之后、「连续失败次数」≥ 1——那是新帖自己的
    两击定罪（查不到的轮次不推进评论数观测时间，这一行还认得出来）。那一套连同疑似受限 / 失效类标签
    照旧，不然新帖查不到就永远停在第 1 击。不看巡查状态：两击之间夹一轮刷新失败（网络、限流）是常事，
    那一轮写「刷新失败」、不动计数，第 1 击得留着，下一次查不到才是第 2 击，1 小时后那次复查也不丢。
    这样认得准，靠的是 runner 那一头（_clear_old_post_strikes）：读成旧帖失效记录的行，这篇发出来以后
    第一次写回就把表里的「连续失败次数」写成 0（刷新失败那一轮也写），所以这一轮之后表里的计数 ≥ 1
    只能是新帖自己记的。
    过渡期剩一种认不准的：这个改动上线之前就重发了、重发后第一次查又是刷新失败的行，表里留着旧帖的计数
    （那时刷新失败不写它）。它和没有这套重发认法之前一样：旧帖的计数和失效类标签先留着，等下一次真有
    结论再说（查到了清零；查不到就接着留着的计数定罪）。热度档位、置顶状态这些照样按新帖读。
    """
    t = settings.tags
    own_strikes = (row.last_updated_ms is not None and row.last_updated_ms >= start
                   and (row.consecutive_failures or 0) >= 1)
    # 热度档位按评论数来，永远是旧帖的；失效类（可撤回、又不是热度档位的）看上面那个例外。
    drop = {tag for tag in t.retractable() if t.rank(tag) >= 0 or not own_strikes}
    if t.throttled:
        drop.add(t.throttled)
    drop.discard(t.risk)
    kept, old = [], []
    for tag in row.current_tags or []:
        (old if (tag or "").strip() in drop else kept).append(tag)
    changes: dict[str, Any] = dict(
        old_post_measured=True,
        old_post_count=row.previous_comment_count, previous_comment_count=None,
        pin_status="", old_post_pin=row.pin_status,
        current_tags=kept, old_post_tags=old,
        old_post_throttle=row.throttle_baseline, throttle_baseline=None,
        collation_comments=None, collation_interactions=None,
    )
    if not own_strikes:
        changes.update(consecutive_failures=0, refresh_status="", old_post_strikes=True)
    return changes


def plan_calls(row: Row, settings: Settings, now: Optional[datetime] = None) -> list[ToolCall]:
    """算出这一行需要发哪些请求。空列表 = 链接不可用，不该花钱。

    优先用 ID 而不是 URL：小红书分享链接带 `xsec_token`，会过期；ID 不会。
    """
    link = row.parsed
    if not link.usable:
        return []

    calls: list[ToolCall] = []
    age_days = row.age_days(now)

    if link.platform == "xhs":
        target = {"note_id": link.content_id} if link.content_id else {"url": link.url}
        # 详情主接口（app_v2）没查成时，runner._call 换网页那一代补一次（运营定的顺序：
        # app_v2 → web_v3 → 都不行再提示要不要开备用通道）。那个接口光给 ID 不行，要分享短链
        # 或带 xsec_token 的长链（links.xhs_share_url）。放在 target 里，评论页派生出来的
        # 死讯确认（gone_check_call）也带着它。别的端点不读它，指纹不算它（share_key）。
        share = xhs_share_url(row.link_cell)
        if share:
            target[SHARE_URL] = share
        # sort=default 是唯一正确的选择：它对应 App 里默认看到的综合排序，
        # 也是置顶评论最可能出现在第一页的排序。换成按时间倒序
        # 会把老的置顶评论压到最后。
        # 参数名是抽象的——两家叫法不同（sort_type / sort_strategy），
        # 由 providers 层各自翻译。
        calls.append(ToolCall("xhs", "comments", {**target, "sort": SORT_DEFAULT}))
        # 再扫一页「最新」：评论数要等默认那一页回来才知道，所以只是排上，
        # 发不发由 runner 按这一轮的评论数定（min_count）。
        if settings.latest_comments_over is not None:
            calls.append(ToolCall("xhs", "comments", {**target, "sort": SORT_LATEST},
                                  min_count=settings.latest_comments_over))
        # 展开楼中楼：展开哪几条要等评论页回来才知道，这里只排上「最多几次」。
        if settings.reply_pages_per_post > 0:
            calls.append(ToolCall("xhs", PURPOSE_REPLIES, dict(target),
                                  max_calls=settings.reply_pages_per_post))

        # 可见性检查开着时不看帖龄，每次都排（Settings.xhs_detail_window_days）。
        window = settings.xhs_detail_window_days()
        want_detail = window > 0 and (age_days is None or age_days <= window)
        if want_detail:
            calls.append(ToolCall("xhs", "detail", dict(target)))

    elif link.platform == "douyin":
        target = {"aweme_id": link.content_id} if link.content_id else {"url": link.url}
        calls.append(ToolCall("douyin", "comments", dict(target)))
        # 展开楼中楼（同小红书）。抖音接口只吃作品 ID：短链展不开的行这一步不发。
        if settings.reply_pages_per_post > 0:
            calls.append(ToolCall("douyin", PURPOSE_REPLIES, dict(target),
                                  max_calls=settings.reply_pages_per_post))
        # 恒定追加：抖音评论接口的 comment_count 类型是 integer|null，
        # 不兜底的话「评论数」这列会间歇性变空，比没有更糟。
        calls.append(ToolCall("douyin", "detail", dict(target)))

    return calls


def gone_check_needed(row: Row, settings: Settings) -> bool:
    """评论接口回空壳时，这一行要不要当场多花一次小红书 detail 去确认（runner._confirm_gone）。

    只给「这一次死讯单独定不了罪」的行：连续失败次数 + 1 还没到定罪线。
    到了线的（已失效之后的复查、熔断挡过一次之后的复查、上一轮疑似受限的）
    这一次空壳本来就定罪，再花一次 detail 买不到新结论。
    「刷新失败」不动这个计数（runner 只在死讯路径上 +1），所以 detail 说笔记
    还在的那一轮之后，下一轮照样会再确认。
    """
    return (row.consecutive_failures or 0) + 1 < settings.safety.strikes_before_gone


def gone_check_call(calls: list[ToolCall]) -> Optional[ToolCall]:
    """拿哪一次 detail 去确认小红书评论接口的死讯。

    计划里本来就有 xhs detail（开了 VISIBILITY_CHECK 或 DETAIL_WITHIN_DAYS）就用它；没有就照评论页的
    参数（去掉排序）现做一次。不是小红书、没有评论页 → None。
    **不进 plan_calls**：活帖不发它，放进计划会让预估、成本模型和探测都按每轮多一次算。
    """
    planned = next((c for c in calls if c.platform == "xhs" and c.purpose == "detail"), None)
    if planned is not None:
        return planned
    comments = next((c for c in calls if c.platform == "xhs" and c.purpose == "comments"
                     and c.min_count is None), None)
    if comments is None:
        return None
    return ToolCall("xhs", "detail",
                    {k: v for k, v in comments.arguments.items() if k != "sort"})


def gone_check_reserve(calls: list[ToolCall], settings: Settings,
                       keys: Optional[dict[str, str]], disabled: set[str], *,
                       channels: int, planned_calls: int,
                       planned_yuan: float) -> tuple[int, float]:
    """预算闸门为「死讯当场确认」那一次 detail **额外**预留多少：(调用数, 元)。

    计划里已经有 detail 的不用加（已经按它预留过了）。没有的，这一行最坏要花的是
    两条路里大的那条：
      * 计划里的调用照常走（planned_calls / planned_yuan，悲观口径）；
      * 评论页在 TikHub 回了空壳（只收 TikHub 一次，空壳不降级，后面「最新」那一页、
        楼中楼也不发）+ 确认的 detail（悲观口径：TikHub 收了钱却失败、再降到备胎，
        两家都收，见 _call_price；调用数按最多打 channels 家）。
    差额才是要多留的；行结束时没用完的预留退回总预算（RowReservation.close）。

    和计划里的调用同一个口径（_call_price 末尾那条 ⚠️）：读超时后「发出去了没回答」
    按已扣费记的那一笔、限流退避后重打的那一次，都不预留。确认这一次撞上它们时，
    那一次另领一张 AttemptTicket（超出这一行预留池的部分向总预算原子追加，总预算不够就不发），
    逐次照实入账，后面的行按真实余量放行。
    """
    if any(c.platform == "xhs" and c.purpose == "detail" for c in calls):
        return 0, 0.0
    check = gone_check_call(calls)
    if check is None:
        return 0, 0.0
    shell = get_provider(TIKHUB).yuan_per_call("xhs", "comments")
    detail = _call_price(check, settings, keys, disabled, True)
    web = web_detail_requests(check, settings, keys, disabled)
    return (max(0, 1 + max(1, channels) + web - planned_calls),
            max(0.0, shell + detail - planned_yuan))


def hidden_check_needed(row: Row, settings: Settings) -> bool:
    """评论页「报有 N 条、一条都不给」时，这一行要不要多花一次小红书 detail
    看它对外还在不在（runner._check_visibility；开关见 Settings.hidden_comments_detail）。

    **不看行上的标签**：已经挂着「风控中」的照样查。同一篇登记在几行时只有一行去取、
    其余行照抄（FetchShare），按「取的那一行」的标签决定查不查，会让同篇里没标的
    那几行也跟着漏掉（Codex 审查 2026-12-09）。这种行本来就少，多花的钱可以忽略；
    帖子恢复可见时诊断里还会说一句「对外可见」，运营知道可以摘标签了。
    """
    return settings.hidden_comments_detail and row.parsed.platform == "xhs"


def web_detail_requests(call: ToolCall, settings: Settings,
                        keys: Optional[dict[str, str]], disabled: set[str]) -> int:
    """这一次调用最多会多发几次网页详情（runner._web_detail）：0 或 1，给预算闸门数调用次数。

    小红书详情在 TikHub 上没查成、又没扣钱时，同一家会再发一次网页那一代：一次调用
    最多打「通道数 + 1」个请求。钱不用多留（app_v2 那一次没扣钱才换，最坏还是两家各收
    一次，_call_price 的口径不变），调用次数要多留，不然 MAX_CALLS_PER_RUN 卡不住它
    （Codex 审查 PR 163）。凑不出网页详情参数的、本轮用不上 TikHub 的不留。
    """
    if call.platform != "xhs" or call.purpose != "detail":
        return 0
    if (TIKHUB not in settings.channels.for_platform(call.platform)
            or (keys is not None and not keys.get(TIKHUB))
            or is_disabled(TIKHUB, call.platform, disabled)):
        return 0
    return int(get_provider(TIKHUB).can_handle(call.platform, DETAIL_WEB, call.arguments))


def hidden_check_reserve(calls: list[ToolCall], settings: Settings,
                         keys: Optional[dict[str, str]], disabled: set[str], *,
                         channels: int) -> tuple[int, float]:
    """预算闸门为「有数没条」补查那一次 detail **额外**预留多少：(调用数, 元)。

    这条路上计划里的调用照常都发（评论页成功了），detail 是叠在上面的，所以整次
    detail 都要留（悲观口径，同 gone_check_reserve）。计划里已经有 detail 的不用加。
    和空壳确认那一次不会在同一行同时发生（评论页要么是空壳、要么不是），
    两样都可能时调用方取大的那个。
    """
    if any(c.platform == "xhs" and c.purpose == "detail" for c in calls):
        return 0, 0.0
    check = gone_check_call(calls)
    if check is None:
        return 0, 0.0
    return (max(1, channels) + web_detail_requests(check, settings, keys, disabled),
            _call_price(check, settings, keys, disabled, True))


def share_key(calls: list[ToolCall]) -> tuple:
    """这一组调用的「指纹」：指纹相同 = 上游会回同一份东西 = 一轮之内只付一次钱。

    用的是**真正要发出去的参数**（平台、用途、ID/链接、排序），不是表里那一格
    原文：同一篇笔记带不同 xsec_token 的两条链接抽出来是同一个 note_id，
    指纹相同；同一个 ID 一行要 detail、一行不要（发布时间不同），指纹不同，
    各走各的——那本来就是两组不同的请求。
    """
    # min_count 也算进去：同一篇登记在两个项目、「最新」门槛不同（一个 100、一个 5）
    # 时，门槛高的那边取回来的只有默认那一页，门槛低的那边不能拿它顶替。
    # max_calls 同理：展开 1 条的那边不能顶替展开 5 条的。
    # 给网页详情用的分享链接只算「有没有」，不算是哪一条：同一篇贴了两条不同的分享链接
    # （token 不一样），发出去的主请求是同一个 ID，一轮之内照样只付一次钱。但带链接的
    # 和不带的不能共用：不带的那一行换不了网页详情，主接口 400 时它取回来的「没查成」
    # 会被带链接的那一行照抄，那条能用的分享链接一次都没试过（Codex 审查 PR 163）。
    return tuple((c.platform, c.purpose,
                  tuple(sorted((k, True if k == SHARE_URL else v)
                               for k, v in c.arguments.items())),
                  c.min_count, c.max_calls)
                 for c in calls)


def post_key(row: "Row") -> str:
    """这一行是哪一篇帖子，给日报留痕和面板处理状态用。**两边必须同一个算法**
    （以前各写一份，已经对不上过）。有作品 ID 用 ID；没有就用链接的摘要。"""
    parsed = row.parsed
    if parsed.content_id:
        return f"{parsed.platform}:{parsed.content_id}"
    if not (parsed.url or row.link_cell):
        return f"row:{row.record_id}"
    return f"{parsed.platform}:url:" + hashlib.sha256(
        (parsed.url or row.link_cell).encode("utf-8")).hexdigest()


def post_aliases(row: "Row") -> set[str]:
    """这一行这一篇帖子可能被记成的键：现在的（post_key），加上「作品ID」还没写进表
    时按链接文字算的那个。短链第一次展开那一轮记下的东西用的是后者，下一轮就是前者；
    运营在面板上点的也可能是展开之前的那个。链接换成别的帖子，两个都对不上。"""
    keys = {post_key(row)}
    link = parse(row.link_cell)
    if not link.content_id and (link.url or row.link_cell):
        keys.add(f"{link.platform}:url:" + hashlib.sha256(
            (link.url or row.link_cell).encode("utf-8")).hexdigest())
    return keys


def mark_kept(row: "Row", book: Any) -> None:
    """按「老帖继续查」名单（keep.Book，或任何带 `match` 的东西）给这一行置 keep_watching。
    cron 选行和面板快照都走这一个函数，两边认的是同一批行。
    名单是空的（包括读不到）就一行都不算。"""
    row.keep_watching = bool(book) and book.match(post_aliases(row)) is not None


def id_form(arguments: dict[str, Any], content_id: str,
            platform: str = "douyin") -> dict[str, Any]:
    """把一条调用的参数从「链接形态」改写成「ID 形态」。

    短链展开成功后用它改写整行的调用计划：去掉 url、放进 aweme_id（抖音）
    或 note_id（小红书），其余参数（sort 等）原样保留。改写完和贴了完整链接
    的行一模一样（plan_calls 给那种行的也只有 ID）。两家 provider 的 build
    都先看 ID。
    """
    args = {k: v for k, v in arguments.items() if k != "url"}
    args["note_id" if platform == "xhs" else "aweme_id"] = content_id
    return args


def _argument_forms(call: ToolCall) -> list[dict[str, Any]]:
    """这条调用在开跑时可能呈现的参数形态。

    抖音短链在开跑时会先被免费展开成 aweme_id（shortlink.py），展开成功
    就走吃 ID 的通道。所以估算要把两种形态都考虑进去：链接形态是它现在
    的样子，ID 形态是展开之后的样子。小红书和已带 ID 的抖音只有一种形态。
    """
    args = call.arguments
    if call.platform == "douyin" and args.get("url") and not args.get("aweme_id"):
        return [args, id_form(args, "0")]
    return [args]


def paying_rows(rows: list[Row], settings: Settings,
                now: Optional[datetime] = None,
                seen: Optional[set] = None) -> list[Row]:
    """这一批里**真正要付钱**的那些行：搭车的不算，同指纹的只算第一行。

    估算和面板「预计花费」都该按它算——一轮里同一篇只付一次钱
    （runner.FetchShare），按行数算就会把重复的那几行报成真花销。
    抖音短链按链接文字算指纹（展开前认不出是不是同一篇），宁可多报一点。

    seen 传同一个集合给每张表，跨表的重复也只算一次（和 cron 跨表共享
    FetchShare 一个口径：按表的先后顺序，第一张表付钱）。
    """
    seen = set() if seen is None else seen
    out: list[Row] = []
    for row in rows:
        if row.ride_along:
            continue
        calls = plan_calls(row, settings, now)
        key = share_key(calls) if calls else ("row", row.record_id)
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def estimate_credits(rows: list[Row], settings: Settings, now: Optional[datetime] = None) -> int:
    """预估这一批要花多少积分（按 SocialDataX 计价：10 积分/次，1 积分 = 0.01 元）。

    批量跑之前先报数给人看，比事后对账单强。
    走 TikHub 时积分这个单位不成立，用 estimate_yuan() 看钱。
    """
    # 楼中楼不算：SocialDataX 不接（providers._sdx_can_handle）。
    return sum(1 for row in rows for call in plan_calls(row, settings, now)
               if not call.reply_pages) * 10


def estimate_yuan(
    rows: list[Row],
    settings: Settings,
    now: Optional[datetime] = None,
    keys: Optional[dict[str, str]] = None,
    disabled: Optional[set[str]] = None,
    worst_case: bool = False,
) -> float:
    """预估这一批要花多少钱，按每个平台**实际会走的那家**的单价算。

    worst_case=True 时改按**这次调用可能被收到的最多的钱**算——不是最贵的那一家：
    主通道收了钱却没给出能用的结果、再降到备胎，是两家都收（见 _call_price）。
    两种口径各有各的用途，别混：

    * 报给人看的「预计花费」要用乐观口径（默认）——报最贵的会让每次估算
      都虚高，没人会信。
    * **预算闸门的预留必须用悲观口径**。预留时主通道是健康的，可跑到一半
      它倒了、这一行就走了贵十几倍的备胎——等事后再校正时，钱已经
      花出去了，`MAX_YUAN_PER_RUN` 在这一行上已经被越过。悲观预留 + 行结束时
      退回没用完的预留（RowReservation.close），既不让上限被突破，也不会长期压低吞吐。

    「实际会走的那家」= 通道顺序里第一家**配了 key、本轮没被判死、且吃这种
    参数形态**的。按配置主通道计价的话，只配了备胎 key 的部署（完全合法）
    会把 SocialDataX 的账按 TikHub 的单价报——抖音差 14 倍，一个天天报错账的
    估算没人会信。keys 不传时退回按「第一家能接的」算。

    抖音短链算两种形态（见 _argument_forms）：乐观口径假定展开成功、走吃 ID 的
    TikHub；悲观口径把展不开、退回 SocialDataX 的那条路也算上——预算闸门
    预留时展开还没发生，不能假定它一定成功。

    disabled 一定要传：主通道在本轮早些时候已经被判死之后，后面每一行**实际**
    走的是备胎。漏传它的后果不只是报表难看——预算闸门就是拿这个数去预留的。
    """
    dead = disabled or set()
    total = 0.0
    for row in rows:
        for call in plan_calls(row, settings, now):
            # 「最新」那一页要等这一轮的评论数：报给人看的按表里现在的评论数猜
            # 发不发；预算预留（悲观口径）一律算上。
            if (call.min_count is not None and not worst_case
                    and not _over(row.previous_comment_count, call.min_count)):
                continue
            total += _call_price(call, settings, keys, dead, worst_case) * _times(
                call, row, worst_case)
    return total


def _times(call: ToolCall, row: Row, worst_case: bool) -> int:
    """这个计划里的调用算几次钱。楼中楼是「最多 N 次」：悲观口径按满额；乐观口径
    按表里的评论数猜（超过一页才算它会展开满，否则不算）。"""
    if not call.reply_pages:
        return 1
    if worst_case or _over(row.previous_comment_count, REPLY_ESTIMATE_OVER):
        return call.requests
    return 0


def _over(count: Optional[int], floor: int) -> bool:
    return count is not None and count > floor


def _call_price(call: ToolCall, settings: Settings, keys: Optional[dict[str, str]],
                dead: set[str], worst_case: bool) -> float:
    """一次调用多少钱：乐观口径按实际会走的那家，悲观口径按**这一次调用可能被
    收到的最多的钱**。一家都接不了 = 这一行实际会以「不支持的链接形态/没通道」
    失败，不产生费用。

    悲观口径不是「最贵的那一家」：一次调用可能被**几家都收一次**。主通道回了
    HTTP 200、东西却认不出来（上游改版）或者说内容没了以外的失败——对失败也
    收费的通道（Provider.bills_failed_lookups，现在是 TikHub）照样扣钱，然后
    runner._call 降到下一家，下一家成功了再收一次。只按最贵那家预留的话，
    `MAX_YUAN_PER_RUN=0.10` 一行能花掉 0.172（2026-11 外部复核离线复现）。

    按通道顺序往后推（和 runner._call 走的是同一个顺序）：

        到第 i 家为止最多花多少 = max(这一家成功：它的单价,
                                    这一家收了钱却失败：它的单价 + 后面几家最多花多少)

    失败不收费的通道（SocialDataX）失败那一支是 0 —— 它失败了再换下一家，
    这一家没花钱。所以「TikHub → SocialDataX」是两家之和，
    「SocialDataX → TikHub」还是两家里贵的那个。

    ⚠️ 没算进去的两种（都要先撞上别的故障才会发生，预留不为它们加码）：
    读超时那几次「发出去了没回答」按已扣费记的账（runner._call 里 unanswered
    那一笔），和限流退避之后重打的那一次。真撞上时，那一次另领一张 AttemptTicket
    （超出这一行预留池的部分向总预算原子追加，总预算不够就不发），逐次照实入账，
    后面的行按真实余量放行。
    """
    able: dict[str, tuple[float, bool]] = {}
    for name in settings.channels.for_platform(call.platform):
        if keys is not None and not keys.get(name):
            continue
        if is_disabled(name, call.platform, dead):
            continue
        try:
            provider = get_provider(name)
        except ValueError:
            continue
        if any(provider.can_handle(call.platform, call.purpose, form)
               for form in _argument_forms(call)):
            able[name] = (provider.yuan_per_call(call.platform, call.purpose),
                          bool(provider.bills_failed_lookups))
    # 契约看门狗只停了这一种调用的那家（比如 TikHub 的小红书详情）：后面还有人接就不算它，
    # 和 runner._call 实际走的顺序一样（providers.skip_tripped）。不跟着拿掉的话，
    # 详情早就直接走备胎了，每行还按「主通道收一次 + 备胎再收一次」预留，白白压住吞吐。
    prices = [able[n] for n in skip_tripped(list(able), call.platform, call.purpose, dead)]
    if not prices:
        return 0.0
    if not worst_case:
        return prices[0][0]
    worst = 0.0
    for price, bills_failures in reversed(prices):
        worst = max(price, (price if bills_failures else 0.0) + worst)
    return worst


@dataclass
class Forecast:
    """接下来一段时间按现在的参数大概要花多少（rows.forecast）。"""

    days: int = 30
    yuan: float = 0.0
    refreshes: int = 0
    rows: int = 0
    # 其中「最新」那一页的钱（小红书，评论数超过门槛的帖子才扫）。
    latest_yuan: float = 0.0
    latest_rows: int = 0
    # 其中展开楼中楼的钱（按每次展开满额、评论数超过一页的帖子算——是上限）。
    reply_yuan: float = 0.0
    reply_rows: int = 0

    @property
    def per_day(self) -> float:
        return self.yuan / self.days if self.days else 0.0


def forecast(rows: list[Row], settings: Settings, now: Optional[datetime] = None,
             *, days: int = 30, keys: Optional[dict[str, str]] = None,
             seen: Optional[set] = None) -> Forecast:
    """按现在的刷新频率，把这些行接下来 `days` 天会被刷几次、花多少钱推一遍。

    **只算现在表里在管、还没归档的帖子**——之后新发的帖子另算。每一行从它
    下一次到期起，按「那一刻的帖龄 → 那一档的间隔」一步步往后推，过了归档线
    就停（和 Row.is_due 同一套档位）。已失效的行按退避节奏算。评估中那 24 小时
    的窗口不重放（要看基线历史），所以评估中的帖子会略报少一点。
    「最新」那一页按表里现在的评论数判发不发；同一篇登记两行只算一次。
    「老帖继续查」名单上的行（keep_watching）过了归档线不停，照最后一档接着往后推。
    """
    now = now or datetime.now(timezone.utc)
    seen = set() if seen is None else seen
    out = Forecast(days=days)
    horizon = now + timedelta(days=days)
    for row in rows:
        if not row.monitoring:
            continue
        calls = plan_calls(row, settings, now)
        if not calls:
            continue
        interval = row.refresh_interval_hours(settings, now)
        published_ms = row.schedule_publish_ms(settings, now)
        if interval is None or published_ms is None:
            continue
        # 先确认这一行真的会被刷，再占同一篇的名额：同一条链接登记两行、一行已归档，
        # 归档那行排在前面时不能把还在查的那行挤掉。
        key = share_key(calls)
        if key in seen:
            continue
        seen.add(key)
        published = datetime.fromtimestamp(published_ms / 1000, timezone.utc)
        gone = row.gone_backoff_hours(settings) is not None
        slowest = settings.refresh.slowest_interval_hours() or 0
        failures = row.consecutive_failures or 0
        updated = (None if row.last_updated_ms is None
                   else datetime.fromtimestamp(row.last_updated_ms / 1000, timezone.utc))
        at = now if updated is None else max(now, updated + timedelta(hours=interval))
        counted = False
        while at <= horizon:
            tier = settings.refresh.interval_hours_for_age(
                (at - published).total_seconds() / 86400)
            if tier is None and row.keep_watching:
                # 在「老帖继续查」名单上：过了归档线照最后一档接着查（已失效的照样退避）。
                tier = settings.refresh.kept_interval_hours()
            if tier is None:
                break                       # 过了归档线（已失效的行也一样，归档了就不再看）
            step = tier
            if gone:
                # 已失效的行每再确认一次死讯「连续失败次数」+1，间隔翻倍
                # （和 Row.gone_backoff_hours 同一个算法）：按还会继续失效算。
                failures += 1
                extra = max(0, failures - settings.safety.strikes_before_gone)
                step = slowest * 2 ** min(extra, 10)
            for call in plan_calls(row, settings, at):
                if call.min_count is not None and not _over(row.previous_comment_count,
                                                            call.min_count):
                    continue
                price = _call_price(call, settings, keys, set(), False) * _times(
                    call, row, False)
                out.yuan += price
                if call.latest_page:
                    out.latest_yuan += price
                if call.reply_pages:
                    out.reply_yuan += price
            out.refreshes += 1
            counted = True
            at += timedelta(hours=step)
        if counted:
            out.rows += 1
            if settings.latest_comments_over is not None and row.parsed.platform == "xhs" \
                    and _over(row.previous_comment_count, settings.latest_comments_over):
                out.latest_rows += 1
            if settings.reply_pages_per_post > 0 \
                    and _over(row.previous_comment_count, REPLY_ESTIMATE_OVER):
                out.reply_rows += 1
    return out
