"""跨表聚合：一批飞书 record → 一个项目的快照。**纯函数，不发请求。**

面板存在的理由是「表多了以后一张张点开去看太麻烦」，所以这一层的产物
必须是**能直接下判断的东西**，而不是原始行的搬运：哪个项目该管了、
哪几行要人处理、为什么。

三条口径纪律，都是为了让面板上的数字和真正开跑时是同一个数：

1. **Row 的构造复用 `runner.row_from_record`**，不在这里重写读单元格的逻辑。
   两处各写一遍，面板算出来的「到期几行」迟早和 sweep 实际刷的行对不上。
2. **「到期」用 `Row.is_due`、「多少钱」用 `rows.estimate_yuan`**，
   和 `cli estimate` 走的是同一个函数，报出来的数字逐字相同。
3. **「卡住了」和「到期了」是两回事。** 到期只是说「下一轮该刷它」，
   而 cron 每 5 分钟就跑一次，任何时刻都有一批行是刚到期的——
   拿它当告警会天天红。真正要报的是**超过两倍间隔还没刷到**的行，
   那说明它一直没被轮到（预算触顶、一直报错、或者调度根本没在跑）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from . import (analyze, feishu, keep as keep_mod, links, providers, readout, rows as rows_mod, runner,
               schema)
from .config import Settings

# 「卡住了」的判据：超过它应有刷新间隔的这么多倍还没被刷到。
# 1 倍就是「刚到期」，每一轮都会有一堆，报出来没有信息量。
STALE_INTERVAL_MULTIPLE = 2.0


@dataclass
class TodoRow:
    """一行「要人处理的」。字段全部是给人看的，不参与任何判定。"""

    record_id: str
    project: str
    record_url: str
    link_cell: str
    # 人一眼认得出「这是哪一条」的短标识。运营拿它去飞书表里 Ctrl+F
    # 直接定位，不用每条都点开一个新网页——「去这一行」是兜底不是主路径。
    # 来源见 `row_label()`。
    label: str = ""
    # 「素人编号」那一格（PERSONA_COLUMN），和帖子本身的网页链接（「反馈链接」
    # 里的第一条 http 链接）。面板上各占一栏，帖子链接点开就是帖子。
    persona: str = ""
    post_url: str = ""
    # 勾「排队刷新」要拿这两个去定位那张表。
    app_token: str = ""
    table_id: str = ""
    # 已归档 = 超过 archive_after_days，本来就不再自动刷。
    # 面板默认**不把它们混进主待办列表**（除非刚查过，见 recent）：批量勾选会
    # 绕过归档线，而面板恰好把跨表的老旧失效行摆在一屏、天然鼓励全选。
    archived: bool = False
    # 发布超过归档天数、但在「老帖继续查」名单上（面板上点的，见 keep.py）：机器照最后一档
    # 接着查。它不算已归档，留在主列表里，「全选」也带它。
    kept: bool = False
    # 这一行的帖子在名单上时，名单上那一条的键（KeptRow.key，过没过线都填）。只给详情抽屉的
    # 「停止继续查」用（只在 kept 的行上给），不参与任何判定。不在名单上是空串。
    kept_key: str = ""
    # 没勾「是否巡查」、但最近 ADHOC_WINDOW_HOURS 小时里被查过（多半是有人勾了
    # 「排队刷新」临时查一下）的行。进主列表，但「全选」不带它：
    # 没勾巡查是运营说了「这行别管了」，全选重刷等于替人改了主意。
    adhoc: bool = False
    # 最近 ADHOC_WINDOW_HOURS 小时里查过。已归档的行查过不久（多半是有人勾了排队
    # 刷新单独看一眼）照样进主列表；过了这个窗口才收进那个项目底下的归档折叠区。
    recent: bool = False
    reasons: list[str] = field(default_factory=list)
    refresh_status: str = ""
    diagnosis: str = ""
    comment_count: Optional[int] = None
    traffic_tags: list[str] = field(default_factory=list)
    seed_keywords: list[str] = field(default_factory=list)
    negative_keywords: list[str] = field(default_factory=list)
    checked_at_ms: Optional[int] = None
    # 「排队刷新」此刻勾着 = 有人要求刷、cron 还没来接。这是面板上唯一能
    # 分开「同样的错」和「还没刷回来」的信号：勾着，看到的就还是旧结果；
    # 勾没了、「最近检查」变新了，看到的才是这一次的结论。
    queued: bool = False
    # 「评论区快照」（第一页的全部评论）：只有 PANEL_SHOW_DIGEST=1 时才填。默认空——
    # 评论正文、昵称、IP 属地是别人的个人信息，不该因为「顺手」就上一个公网页面。
    digest: str = ""
    # 「负面评论快照」（只有命中负面词的那几条）：**总是填**，不看那个开关——运营要在
    # 详情里直接看到是哪几条、命中了什么词，才知道怎么处理（负责人 2026-11-12 定的，
    # 知道里面带昵称和 IP 属地）。只在登录后的待办详情里显示。「转交评论区」的转交单从它
    # 取条数和命中词；评论正文要 PANEL_SHOW_DIGEST 开着才带（见 handoff.ticket）。
    negative_digest: str = ""
    # 只在 Overview.resolved 里的行有：运营什么时候点的「已解决」（毫秒）。
    resolved_at_ms: Optional[int] = None
    # 帖子级运营进度；正在处理保留在主列表，刷新不会清掉人工进行中的工作。
    work_state: str = "pending"
    working_at_ms: Optional[int] = None
    # 「正在处理」是在面板上点「转交评论区」进来的：转交的时刻（毫秒）。没转交过是 None。
    handoff_at_ms: Optional[int] = None
    # 同上，「转交执行」（链接失效 / 风控中的行整批转交，见 handoff.exec_list）的时刻。
    # 两种转交分开记、可以并存。
    exec_handoff_at_ms: Optional[int] = None
    # 「转交执行」的名单要写的两样：表里的发布时间（毫秒，没填是 None），和巡检记的
    # 「连续失败次数」（已失效的行据此写「已连续 N 次取不到」）。
    publish_ms: Optional[int] = None
    consecutive_failures: int = 0
    post_key: str = ""
    # 短链已经展开成作品 ID 的行：展开之前按链接文字算的那个帖子键（rows.post_aliases）。
    # 面板记处理状态留痕时带上，日报才认得出展开前后点的是同一篇；展开之前点的处理记录
    # 也靠它认回这一行（same_post）。别的行是空的。
    post_alias: str = ""

    @property
    def key(self) -> str:
        """这一条待办的身份。**同一行因为不同原因上榜算不同的待办**——
        「这行开始有负面了」和「这行早就风控中」是两件事，
        后者已经看过不代表前者也看过。
        """
        return f"{self.table_id}:{self.record_id}:{','.join(sorted(self.reasons))}"

    @property
    def keepable(self) -> bool:
        """认得出是小红书 / 抖音的哪一篇：「老帖继续查」按这一行加得进去（和 find_record 一个口径）。
        链接那一格是空的（`row:rec…`）、认不出平台（`None:url:…`）的不算。"""
        return keep_mod.valid_key(self.post_key) or keep_mod.valid_key(self.post_alias)


@dataclass
class ProjectSnapshot:
    """一个项目（= 一张表）此刻的样子。"""

    label: str
    app_token: str
    table_id: str
    table_url: str = ""
    # /base/ 还是 /wiki/，只用于拼链接。见 tablespec.TableTarget.route。
    route: str = "base"
    # 读这张表失败时只填这一个，其余字段保持零值。一张表挂了不该让整个面板空掉。
    error: str = ""
    # 体检问题（_schema_problems 的原文）。空 = 这张表配置没问题。
    health: list[str] = field(default_factory=list)
    # 这张表**现在**按什么节奏刷（RefreshTiers.describe），和 cron 用同一个
    # apply_overrides 算出来；refresh_custom = 注册表里这张表改过刷新频率或归档天数。
    # 项目卡上直接摆出来：改完参数，看这一行就知道机器下一轮按什么跑。
    refresh_text: str = ""
    refresh_custom: bool = False
    # 这张表的负面评论是攒着的（开了「最新评论」或「展开楼中楼」，见 negatives.accumulates）：
    # 评论被压下去了机器也不会自己收掉，转交评论区之后的验收要人去看。
    negatives_accumulate: bool = False

    total_rows: int = 0
    archived_rows: int = 0
    # 发布超过归档天数、在「老帖继续查」名单上的行（不算进 archived_rows）。
    kept_rows: int = 0
    # 这张表的归档天数和「老帖继续查」的间隔（RefreshTiers.kept_interval_hours），
    # 按这张表自己的参数算（build_snapshot 填）。面板那一栏和日报那句话用。
    archive_days: int = 30
    kept_interval_hours: Optional[int] = None
    # 名单上的帖子在这张表里对得上的在管行（不管过没过线），见 KeptRow。
    kept: list["KeptRow"] = field(default_factory=list)
    # 没勾「是否巡查」的行的帖子键（rows.post_aliases），_collect_one 填。贴链接加「老帖继续查」
    # 时用它说「这一篇在这个项目里，但没勾是否巡查」；名单上的帖子只剩这种行时显示「没勾」。
    unmonitored_keys: set = field(default_factory=set)
    queued_rows: int = 0
    due_rows: int = 0
    due_yuan: float = 0.0
    # 非空 = 这张表的「到期待刷 / 预计花费」**算不出来**，不是 0。
    # 缺「最近检查时间」列时 load_rows 直接 return []，两个数都会是 0——
    # 而真相是「没有依据判到期」，把列建出来之后全表都会判到期。
    # 显示 0 会让人刚好在最该警惕的时候放下心来。
    estimate_blocked: str = ""
    stale_rows: int = 0
    oldest_checked_ms: Optional[int] = None
    # 这张表里最近一次检查的时刻（任何一行）。工作台的项目行上摆出来：
    # 一眼看得出机器最近有没有来过这张表。
    latest_checked_ms: Optional[int] = None
    never_checked_rows: int = 0

    # 「发布时间」那一格空着（或读不出来）、链接里也解不出发布时刻的在管行。
    # 帖龄算不出来的行**不自动巡查**（见 rows.Row.refresh_interval_hours；以前
    # 按最快一档一直刷、永不归档，是个会安静烧钱的洞）——于是它们安静地停着，
    # 补上发布时间才会开始查。这件事原来在面板上一点声音都没有：`_is_stale` 故意不把它算成
    # 「卡住了」，`_todo_reasons` 只收机器下过结论的事，`analyze` 那句
    # ⚠ 也只在**评论数够不上任何热度档**时才写进「诊断信息」——
    # 一条有热度、发布时间空着的行，三道口全部躲过去。所以单独数一个。
    # 只数勾着「是否巡查」的行：没勾的多半是还没发的草稿，
    # 那种行本来就不刷，报出来只是噪声（owner 2026-09 拍板）。
    missing_publish_time_rows: int = 0
    rows_without_publish_time: list[str] = field(default_factory=list)

    refresh_status_counts: dict[str, int] = field(default_factory=dict)
    traffic_tag_counts: dict[str, int] = field(default_factory=dict)
    negative_rows: int = 0
    pin_lost_rows: int = 0
    # 「整理状态 = 需重新整理」的行：评论数比数据整理那一刻涨了一大截。
    recollect_rows: int = 0

    # 关键词覆盖度。没填词的行机器**完全不碰**对应的状态列，所以那两格是空的——
    # 把这件事摆出来，运营才分得清「机器没判」和「这行压根没填词」。
    seed_keyword_rows: int = 0
    negative_keyword_rows: int = 0
    rows_without_seed_keyword: list[str] = field(default_factory=list)
    rows_without_negative_keyword: list[str] = field(default_factory=list)

    todos: list[TodoRow] = field(default_factory=list)
    # 没勾「是否巡查」、最近被临时查过、查出了问题的行（见 TodoRow.adhoc）。
    # 不进 todos、不进这张卡上的任何计数——卡上的数字只说在管的行；
    # 主列表那边由 Overview.todos() 合进去。
    adhoc_todos: list[TodoRow] = field(default_factory=list)
    # 按 max_todos 截掉了多少条。**必须显示出来**：把截断后的长度当成精确的
    # 「要人管」行数报出去，等于在大面积事故的时候少报，而那正是最不该少报
    # 的时候。0 = 一条没丢，那个计数就是精确的。
    todos_dropped: int = 0
    # adhoc_todos 按条数上限截掉了多少条（for_display 填）。和 todos_dropped
    # 分开记：那个说的是项目卡上「要人管」准不准，这个不进项目卡。
    adhoc_dropped: int = 0
    # 后端统计用（日报、结算、策略面板），包含正常行并在显示截断前采集。每行留下的字：
    # 内容标题；**只有负面行**留评论正文和命中词（negative_comments，昵称、IP、赞数在解析
    # 快照时就丢掉，见 negative_digest_comments），给日报归纳「仍有负面的帖子」用；素人编号和
    # 帖子链接（策略面板 strategy.py 用，链接只取这一行自己平台的，见 ReportRow.post_url），
    # 只在登录后显示。
    # None 表示不是完整业务表采集结果，不能据此把缺失数据报成零。
    report_rows: Optional[list["ReportRow"]] = None
    report_checked_available: bool = True
    report_negative_available: bool = True
    # 表里有没有「流量状态」「置顶状态」列（panel._collect_one 按读到的列填）。没有那一列，
    # 日报里按它数的那几样写「待核实」，不写 0。
    report_tags_available: bool = True
    report_pin_available: bool = True
    # 策略面板清单②用。hot_line = 这张表的爆贴线（Thresholds.tier_hot，登记表「爆贴门槛」能逐表改，
    # 机器打「爆贴」就按它；build_snapshot 按传进来的这张表的 Settings 填）。columns = 表里有哪些列
    # （panel._collect_one 按字段元数据填）；None = 不知道（直接喂 records 的快照），按都有算。
    hot_line: Optional[int] = None
    columns: Optional[frozenset] = None
    # 流量看板、数据大库（board.py）用：没勾「是否巡查」的**全部**行（adhoc=True），不只是最近 24 小时
    # 临时查过的那几行（那几行另外也在 report_rows 里，日报按它们数）。它们的状态停在最后一次检查。
    # panel._collect_one 填；None = 不知道（直接喂 records 的快照），看板退回用 report_rows 里那几行。
    unmonitored_rows: Optional[list["ReportRow"]] = None
    # 这张表的投流记录（boosts.BoostLog，2026-12 策略面板改版第 4 步 4a）：「开投时间」「维护时间」「维护情况」三列认出来的
    # 一行 × 一个日子，连没勾巡查的行。同一趟 search 读回来的（表里有的列才请求，见 boosts.COLUMNS），只读不写；
    # 策略面板块①②和 /api/strategy 都从这里拿。panel._collect_one 填；None = 不知道（读表失败、直接喂 records 的快照）。
    boosts: Any = None
    # 表级完整度与上次完整快照保留状态（供监控面板与策略面板 B 消费）：
    # * 真实 0 行完整空表：incomplete=False, error="", retained_snapshot=False, snapshot_at=now, report_rows=[]
    # * 首次读取失败/分页残缺且无历史快照：incomplete=True, error=原因, retained_snapshot=False, snapshot_at=None, report_rows=None
    # * 读取失败/分页残缺但保留了上次完整快照：incomplete=True, error=原因, retained_snapshot=True, snapshot_at=上次完整时刻
    incomplete: bool = False
    incomplete_reason: str = ""
    retained_snapshot: bool = False
    snapshot_at: Optional[datetime] = None
    last_complete_due_rows: Optional[int] = None
    last_complete_due_yuan: Optional[float] = None

    @property
    def complete(self) -> bool:
        return not self.error and not self.incomplete

    @property
    def last_complete_at(self) -> Optional[datetime]:
        return self.snapshot_at

    @property
    def snapshot_at_ms(self) -> Optional[int]:
        if self.snapshot_at is None:
            return None
        return int(self.snapshot_at.timestamp() * 1000)

    @property
    def last_complete_at_ms(self) -> Optional[int]:
        return self.snapshot_at_ms

    @property
    def read_state(self) -> str:
        if self.error or self.incomplete:
            return "retained_snapshot" if self.retained_snapshot else "incomplete_no_snapshot"
        if self.total_rows == 0 and not (self.unmonitored_rows or []):
            return "empty_complete"
        return "complete"

    @property
    def needs_attention(self) -> int:
        return len(self.todos)

    @property
    def attention_exact(self) -> bool:
        """`needs_attention` 是不是精确值。False = 还有 `todos_dropped` 条没算进来。"""
        return self.todos_dropped == 0

    @property
    def healthy(self) -> bool:
        return not self.error and not self.incomplete and not self.health


@dataclass
class ReportRow:
    record_id: str
    post_key: str
    last_checked_ms: Optional[int]
    successfully_checked: bool
    negative_found: bool
    negative_digest_count: Optional[int]
    negative_count_lower_bound: bool
    reasons: list[str] = field(default_factory=list)
    adhoc: bool = False
    # 和 TodoRow.post_alias 同一个东西：短链已经展开的行，展开之前按链接文字算的帖子键。
    post_alias: str = ""
    # 此刻已经过了这张表的归档线（Row.past_archive_line）。贴链接加「老帖继续查」时说给人听。
    past_line: bool = False
    # 日报 AI 归纳「仍有负面的帖子」用：这一行的内容标题，和「负面评论快照」里
    # 解析出来的 (评论正文, 命中词)。昵称、IP、赞数在解析时就丢掉，见
    # negative_digest_comments。只有 negative_found 的行才填评论。
    label: str = ""
    negative_comments: list = field(default_factory=list)
    # 日报数失效、风控、爆贴、置顶掉了用（snapshot_report 的 flags）：这一行此刻的
    # 「流量状态」「置顶状态」「巡查状态」，都是表里现在的值。
    tags: list = field(default_factory=list)
    pin_status: str = ""
    refresh_status: str = ""
    # 策略面板（strategy.py）用：都是读表时这一行已经有的东西，不多读一列。
    # platform 按链接认（"xhs" / "douyin" / ""），和机器判不判置顶是同一个口径
    # （analyze.Snapshot.supports_pinned）。publish_ms 是给人看的发布时刻：表里填了用表里的，
    # 空着用链接 ID 里的时刻（publish_inferred，**最早可能**的那一刻）。line_publish_ms 是分层和
    # 归档线用的那个（Row.schedule_publish_ms，空着时是**最晚可能**的那一刻）；表里填了两个一样。
    # 推出来的行两头都要：past_line 按 line_publish_ms 判，只拿 publish_ms 算「第几天」会对不上。
    # post_url 和 TodoRow.post_url 不是一个东西：那个是格子里第一条链接（谁家的都算），这个只认
    # 这一行自己平台的域名，没有就按笔记 ID 拼（links.post_link）——策略面板「打开」「复制」用的。
    # kept = 在「老帖继续查」名单上；interval_hours = 这一行现在按几小时查（None = 不自动查），
    # 按这张表自己的参数算（Row.refresh_interval_hours），判「该查没查」用。
    platform: str = ""
    persona: str = ""
    post_url: str = ""
    publish_ms: Optional[int] = None
    publish_inferred: bool = False
    line_publish_ms: Optional[int] = None
    comment_count: Optional[int] = None
    kept: bool = False
    interval_hours: Optional[float] = None
    # 策略面板清单②「近 72 小时的新帖」用，也都是同一趟 search 读回来的格子（不另发请求）：
    # 「上次评论数」（runner 写新评论数时把旧的搬过去，增量 = 两个相减）、「评论数观测时间」
    # （评论数是哪一刻量到的；「最近检查时间」查失败也推进，代替不了它）、「起量时间」、
    # 「评论状态」「负面状态」的原值、「撰稿人」（WRITER_COLUMN）。exposure 是「数据整理」那行字按
    # 「曝光量」那条公式拆出来的数（readout.exposure），不另读公式列；screenshot = 「相关截图」或
    # 「数据整理」里有东西（曝光读不出时说「截图没读出」，不说「没截图」）。
    previous_count: Optional[int] = None
    observed_ms: Optional[int] = None
    surge_ms: Optional[int] = None
    comment_status: str = ""
    negative_status: str = ""
    writer: str = ""
    exposure: Optional[float] = None
    screenshot: bool = False
    # 链接 ID 里的时刻（Row.id_publish_ms，**最早可能**的发布时刻；解不出 = None）。表里的发布时间只填了
    # 日期（当地 0 点）时，清单②拿它判「不满 72 小时」（strategy._window_ms），发布第几天照旧按表里的。
    id_ms: Optional[int] = None
    # 「方向」那一格的值（read_directions，飞书里的顺序；空着 = 空）。数据大库按它筛、排、导出，策略面板
    # 清单②多一列（2026-12 第 2 步 2a）。同一趟 search 读回来的，表里没有这一列就不请求（见 DIRECTION_NAMES）；
    # 「表里没有这一列」看 ProjectSnapshot.columns（has_direction_column），不在这一格里分。
    directions: tuple = ()
    # 在原行重发以后、第一次量到新帖之前的行（Row.old_post_measured）：comment_count / previous_count
    # 已经是空的、tags 里没有旧档位、pin_status 空着。只读的标记，留给后面用（页头「有 N 行是重发
    # 占了旧行」那句是收尾 PR-5 的事）；这次不上页面、不进 /api/strategy 或别的 JSON。
    old_post_measured: bool = False
    # 策略面板时效判断：区分本轮「评论未取到（刷新失败 / 空壳首击未读到评论页）」与「详情可见性补查未成」。
    comment_refresh_failed: bool = False
    detail_failed: bool = False


# ---------- 「老帖继续查」（见 keep.py）----------
#
# 名单上一篇帖子此刻的状态。一行一个（KeptRow.state），一篇取最「在查」的那个（KeptPost）。
KEEP_ON = "on"              # 过了归档线，照最后一档在查
KEEP_GONE = "gone"          # 过了归档线，已失效：照常越查越慢
KEEP_WAITING = "waiting"    # 还没满归档天数：照常查，满了接着查
KEEP_BLIND = "blind"        # 「发布时间」空着、链接里也解不出：算不出帖龄，不查
KEEP_OFF = "off"            # 只在没勾「是否巡查」的行里：不查
KEEP_UNKNOWN = "unknown"    # 有表未完整读回且无历史快照，暂不推断已被删除
KEEP_MISSING = "missing"    # 在管的表里找不到了（行删了、链接换了、项目停用了）：不查
KEEP_OVER_CAP = "over_cap"  # 超出上限（有人手改了那一格）：不算数，不查
# 一篇登记在几行里时，按这个顺序取第一个出现的。
KEEP_ORDER = (KEEP_ON, KEEP_GONE, KEEP_WAITING, KEEP_BLIND, KEEP_OFF, KEEP_UNKNOWN,
              KEEP_MISSING, KEEP_OVER_CAP)


@dataclass
class KeptRow:
    """名单上的帖子在某张表里对得上的一行（在管的行，build_snapshot 填）。"""

    key: str                         # 名单上那一条的键
    since_ms: int                    # 哪天点的
    project: str
    table_id: str
    record_id: str
    record_url: str = ""
    post_url: str = ""
    label: str = ""
    state: str = KEEP_ON
    # 这一行现在按几小时查（Row.refresh_interval_hours，含已失效的退避）。None = 不查。
    interval_hours: Optional[float] = None
    last_checked_ms: Optional[int] = None
    # 下一次到期：最近检查 + 间隔。从没查过 = None（下一轮就查）。
    next_due_ms: Optional[int] = None
    negative: bool = False
    # 因为在名单上、接下来 30 天多花的钱（rows.forecast 在名单上减不在名单上）。
    extra_yuan_30d: float = 0.0
    # 名单上那一条还只记着链接摘要（加的时候短链没展开），这一行的「作品ID」已经展开出来了：
    # 那个作品 ID 的键。面板读完表把它并进名单（panel.Keeping.reconcile）。别的情况是空串。
    learned_key: str = ""


@dataclass
class KeptPost:
    """名单上的一篇（summary.keep_list）：它在各个项目里对得上的行合在一起。"""

    key: str
    since_ms: int
    state: str
    rows: list[KeptRow] = field(default_factory=list)
    label: str = ""
    # state 是 off 时：这一篇在哪几个项目里，但没勾「是否巡查」。
    off_projects: list[str] = field(default_factory=list)
    # 同一张表里的几行跟着一起刷（runner 的同篇顺带），只付一次钱，取最贵的那一行；
    # 不同的表各查各的（到期时刻对不上，碰巧同一轮到期才省一次），按表相加。
    extra_yuan_30d: float = 0.0
    # 要并进名单的作品 ID 键（KeptRow.learned_key）：几行说的都是同一个才填，说法不一就空着。
    learned_key: str = ""


# 「哪一条」优先去这些列里找。第一个命中的就用，所以顺序 = 优先级。
# 「素人编号」：标准业务表里那一列（provision.FULL_LAYOUT），面板待办里单独
# 一栏显示——运营对账、找人都按这个编号说话。表里没有这一列就显示「—」。
PERSONA_COLUMN = "素人编号"
# 「撰稿人」：写作台导出时写（表里没有这一列会自动建一列，填钥匙的名字）。手贴进表的行没有。
# 只有策略面板清单②读它；表里没有这一列就不请求（按名字请求不存在的列整个 search 会报错）。
WRITER_COLUMN = "撰稿人"

# 「方向」：执行发帖时填的业务列（schema.BUSINESS_COLUMNS 里那一列）。面板**只读不写**（2026-12 策略面板改版
# 第 2 步 2a）：数据大库按它筛、排、导出，策略面板清单②多一列。线上几张表叫法不一，名字按这个顺序认，
# 表里第一个有的就用（pick_direction_column）：schema 里那一列的名字、它的 aliases、认近似列名用的
# COLUMN_ALIASES——都是 schema 那一份，这里不另抄。和「撰稿人」一样，表里没有就不请求。
_DIRECTION = next(c for c in schema.BUSINESS_COLUMNS if c.name == schema.DIRECTION_COLUMN)
DIRECTION_COLUMN = _DIRECTION.name
DIRECTION_NAMES = tuple(dict.fromkeys(
    (_DIRECTION.name, *_DIRECTION.aliases, *schema.COLUMN_ALIASES.get(_DIRECTION.name, ()))))


def pick_direction_column(known) -> str:
    """这张表的「方向」那一列叫什么：DIRECTION_NAMES 里第一个表里有的；都没有 = 空串。**纯函数**，
    在 search 之前调（和 pick_label_column 同一个原因：按名字请求不存在的列，整个 search 报 1254045）。"""
    return next((name for name in DIRECTION_NAMES if name in (known or ())), "")


def has_direction_column(project: "ProjectSnapshot") -> bool:
    """这张表有没有「方向」那一列。columns 是 None（直接喂 records 的快照，不知道有哪些列）= 按有算，
    和清单②缺列的判法一样。没有的，页面上写「这张表没有「方向」这一列」，不写「空」。"""
    return project.columns is None or bool(pick_direction_column(project.columns))


def read_directions(value: Any) -> tuple:
    """「方向」那一格 → 几个值，飞书里的顺序。看格子本身是什么，不猜列的类型：

    * list[str]（或带 name 的对象）= 多选：一个选项一个值。有的值是款式标、不是方向，也照列，不归并、不去掉；
    * str = 单选或文本，list[dict]（{"text": …} 分段）= 富文本：整格**一个**值，「流量-某话题」这种前缀不拆；
    * None 和别的 = 空。

    每个值去掉首尾空白，空的不要；同一格里重复的只留第一个。"""
    if isinstance(value, list) and not any(isinstance(item, dict) and "text" in item
                                           for item in value):
        raw = feishu.read_multi_select(value)
    elif isinstance(value, (str, list)):
        raw = [feishu.read_text(value)]
    else:
        raw = []
    out: list[str] = []
    for item in raw:
        item = item.strip()
        if item and item not in out:
            out.append(item)
    return tuple(out)


def _direction_cell(cells: dict) -> Any:
    """这一行「方向」那一格（DIRECTION_NAMES 里第一个读回来的名字）。面板只请求表里第一个有的那一列，
    所以读回来的至多一个；空着的格子飞书不返回，就是 None。"""
    return next((cells[name] for name in DIRECTION_NAMES if name in cells), None)


# 「笔记内容」排第一是因为运营表里那一列就叫这个名字（2026-08 确认）；
# 后面几个是兜底，别的表换了叫法不至于整栏空掉。
LABEL_CANDIDATES = ("笔记内容", "文案", "笔记标题", "标题", "内容")


def pick_label_column(known: set[str], configured: str = "") -> str:
    """这张表拿哪一列当「哪一条」。**纯函数**，在 search 之前调。

    要在 search 之前定下来，因为按名字请求一个不存在的列会让整个 search
    报 1254045、一行都读不回来（和 `runner.load_rows` 同一条纪律）。
    字段元数据 `_collect_one` 本来就读了，列名是白拿的。

    `configured`（`PANEL_LABEL_COLUMN`）写了就**只认它**：显式配置压过自动识别，
    表里没有那一列就返回空串，让调用方去报「列名写错了」，
    而不是悄悄换一列——悄悄换等于配置没生效却没人知道。
    """
    if configured:
        return configured if configured in known else ""
    for name in LABEL_CANDIDATES:
        if name in known:
            return name
    return ""


def row_label(row: rows_mod.Row, cells: dict, settings: Settings,
              column: str = "") -> str:
    """这一行给人看的短标识。**纯函数。**

    运营拿它去飞书表里 Ctrl+F 直接定位——「去这一行」那个链接是兜底，
    不该是主路径（每条都要开一个新网页，很麻烦）。

    取值顺序：

    1. `column`（`pick_label_column` 挑出来的内容列）的文本——**主路径**；
    2. 「反馈链接」那格**抠掉链接之后**剩的文字：分享文案开头往往就是笔记标题。
       注意不能直接用整格原文，那一格多数是 `https://www.xiaohongsh…`，
       每一行前十几个字**一模一样**，等于没显示；
    3. 笔记 ID——认不出内容，但在表里搜得到；
    4. 都没有 → 空串，视图渲染成「—」。
    """
    if column:
        text = feishu.read_text(cells.get(column)).strip()
        if text:
            return text
    text = links.text_without_urls(row.link_cell or "")
    if text:
        return text
    return row.parsed.content_id or ""


def panel_fields(settings: Settings, *, show_digest: bool = False,
                 extra: tuple = ()) -> list[str]:
    """面板一次 search 要拉的列。

    比 `FieldNames.must_read()` 宽：判定链路用不到 巡查状态/负面状态/诊断信息，
    但面板要靠它们回答「这行怎么了」。宽出来的这几列不花钱——
    飞书读表不计费，多读几列只是多几个字节。
    """
    f = settings.fields
    wanted = [
        f.link, f.publish_time, f.seed_keywords, f.negative_keywords,
        f.monitoring, f.queued, f.traffic_status, f.comment_count,
        f.last_updated, f.consecutive_failures, f.pinned_status,
        f.platform, f.refresh_status, f.failure_reason,
        f.comment_status, f.negative_status, f.alive_confirmed,
        # 后端数预警评论要用；待办详情里也原样显示（不看 show_digest，见 Todo.negative_digest）。
        f.negative_digest,
        f.collation_status,
        # 抖音短链记过的「作品ID」：没有它，面板认不出这一行是哪个作品，
        # 「发布时间」空着时就算不出帖龄、把 cron 早已归档的行报成空转。
        f.resolved_id,
        # 评估中的增长判据的基线：记了基线的行 cron 每 24 小时查一次
        # （Row.in_eval_window）。不读回来，面板算到期、花费、「卡住了」
        # 还按分层的 72 小时，和 cron 对不上。
        f.eval_baseline_count, f.eval_baseline_time,
        # 策略面板清单②「近 72 小时的新帖」：增量、评论数是几点量到的、起量时间（ReportRow）。
        f.previous_comment_count, f.count_observed_at, f.surge_time,
    ]
    if show_digest:
        wanted += [f.comment_digest]
    # 额外要读的列（「哪一条」那一列，见 `pick_label_column`；截图读数的
    # 「相关截图」「数据整理」，见 panel._collect_one）。
    # 读表不计费，多读一列只是多几个字节。
    wanted += [c for c in extra if c]
    # 去重但保持顺序：列名允许被配置成同一个（不推荐，但不该在这里崩）。
    return list(dict.fromkeys(wanted))


def table_url(base: str, app_token: str, table_id: str,
              *, route: str = "base") -> str:
    """拼一个能点开这张表的链接。

    `route` 是原来那条链接走的 /base/ 还是 /wiki/（见
    `tablespec.TableTarget.route`）。一律拼成 /base/ 的话，用 wiki 链接
    登记的项目点开是打不开的——接口两种 token 通用，浏览器地址不通用。
    """
    prefix = "wiki" if route == "wiki" else "base"
    return f"{base.rstrip('/')}/{prefix}/{app_token}?table={table_id}"


def record_url(base: str, app_token: str, table_id: str, record_id: str,
               *, route: str = "base") -> str:
    """直达某一行。面板的全部价值有一半在这个链接上——
    「这 7 行要处理」如果还要人自己去表里找，等于没解决问题。
    """
    return (f"{table_url(base, app_token, table_id, route=route)}"
            f"&record={record_id}")


def _ms(value: Optional[int]) -> Optional[datetime]:
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _is_stale(row: rows_mod.Row, settings: Settings, now: datetime) -> bool:
    """这一行是不是「早该刷到却一直没轮到」。

    归档的行不算（它本来就不再自动刷）。发布时间读不出来的行也不算——
    那是「发布时间那一格有问题」，`诊断信息` 里已经在报了，
    在这里再报一次只会让同一个毛病占两个位置。
    """
    if row.schedule_age_days(settings, now) is None:
        return False
    # 和 Row.is_due 用同一个间隔（按上次检查时刻定档），否则面板说的
    # 「卡住了」和机器真正的到期判断不是一个口径。
    interval = row.refresh_interval_hours(settings, now)
    if interval is None:
        return False
    updated = _ms(row.last_updated_ms)
    if updated is None:
        # 在管、没归档、却从来没被刷过。这正是最该报的一种。
        return True
    elapsed = (now - updated).total_seconds() / 3600
    return elapsed >= interval * STALE_INTERVAL_MULTIPLE


def build_snapshot(
    *,
    label: str,
    app_token: str,
    table_id: str,
    records: list[dict[str, Any]],
    settings: Settings,
    now: Optional[datetime] = None,
    api_keys: Optional[dict[str, str]] = None,
    health: Optional[list[str]] = None,
    feishu_base: str = "https://feishu.cn",
    show_digest: bool = False,
    max_todos: int = 200,
    scrub: Optional[Any] = None,
    route: str = "base",
    label_column: str = "",
    seen_calls: Optional[set] = None,
    truncate: bool = True,
    kept: Optional[Any] = None,
) -> ProjectSnapshot:
    """把一张表读回来的 records 聚合成一个项目快照。

    seen_calls：跨表共用的调用指纹集合（rows.paying_rows）。同一篇内容
    登记在两张表里时，cron 一轮只付一次钱，「预计花费」也只算在先读到的
    那张表头上——各项目加起来才等于真花销。

    records 应该是**在管的行**（`是否巡查` 勾着的）。取消勾选就是运营
    明确说了「这行别管了」，把它算进任何一个数字都是在制造噪声。

    kept：「老帖继续查」名单（keep.Book）。和 cron 一样按它给行置 keep_watching
    （rows.mark_kept）：名单上的老帖不算已归档、到期和花费照最后一档算。
    """
    now = now or datetime.now(timezone.utc)
    clean = scrub or (lambda text: text)
    f = settings.fields
    snap = ProjectSnapshot(
        label=label, app_token=app_token, table_id=table_id, route=route,
        table_url=table_url(feishu_base, app_token, table_id, route=route),
        health=list(health or []),
        report_rows=[],
        archive_days=settings.refresh.archive_after_days,
        kept_interval_hours=settings.refresh.kept_interval_hours(),
        hot_line=settings.thresholds.tier_hot,
        snapshot_at=now,
    )

    due: list[rows_mod.Row] = []
    todos: list[TodoRow] = []
    for record in records:
        cells = record.get("fields") or {}
        row = runner.row_from_record(record, settings, now=now)
        if kept is not None:
            rows_mod.mark_kept(row, kept)
        snap.total_rows += 1

        # 和 cron 同一个口径：「发布时间」空着时按链接 ID 推的保守帖龄（见
        # Row.schedule_publish_ms），算不出来的才是真空转。
        age = row.schedule_age_days(settings, now)
        past_line = row.past_archive_line(settings, now)
        # 在「老帖继续查」名单上的老帖不算已归档：cron 照最后一档在查它。
        archived = past_line and not row.keep_watching
        if archived:
            snap.archived_rows += 1
        if past_line and row.keep_watching:
            snap.kept_rows += 1
        kept_key = ""
        if row.keep_watching:
            snap.kept.append(_kept_row(
                row, cells, settings, kept, now=now, age=age, past_line=past_line,
                project=label, app_token=app_token, table_id=table_id,
                feishu_base=feishu_base, route=route, label_column=label_column,
                clean=clean, api_keys=api_keys))
            kept_key = snap.kept[-1].key
        # 帖龄算不出来 = 那一格是空的或者是脏的，两种都不巡查（见 Row.refresh_interval_hours）。
        # `row.monitoring` 在表里没有「是否巡查」列时默认 True，于是这个数
        # 和这张卡上别的数一个口径（那种表另有一条体检提示在说这件事）。
        if age is None and row.monitoring:
            snap.missing_publish_time_rows += 1
            if len(snap.rows_without_publish_time) < max_todos:
                snap.rows_without_publish_time.append(row.record_id)
        if row.queued:
            snap.queued_rows += 1
        if row.last_updated_ms is None:
            snap.never_checked_rows += 1
        elif (snap.oldest_checked_ms is None
              or row.last_updated_ms < snap.oldest_checked_ms):
            snap.oldest_checked_ms = row.last_updated_ms
        if row.last_updated_ms is not None and (
                snap.latest_checked_ms is None or row.last_updated_ms > snap.latest_checked_ms):
            snap.latest_checked_ms = row.last_updated_ms
        # `queued` 也要算：`runner.load_rows` 决定花钱时写的是
        # `wanted or row.queued or not only_due or row.is_due(...)`。
        # 光看 is_due 会漏掉「人工勾了、但还没到自然间隔」的行——**恰恰是
        # 面板自己那个批量勾按钮制造出来的行**。漏了就意味着：用完面板的
        # 批量勾，面板显示的待刷行数和预估花费比下一轮真实要花的少。
        # （is_due 对已归档行返回 False，而 queued 本来就绕过归档线，
        # 这个写法把两边的语义也对齐了。）
        if row.queued or row.is_due(settings, now):
            due.append(row)

        refresh_status = _refresh_status(row, cells, settings, now)
        if refresh_status:
            snap.refresh_status_counts[refresh_status] = \
                snap.refresh_status_counts.get(refresh_status, 0) + 1
        for tag in row.current_tags:
            snap.traffic_tag_counts[tag] = snap.traffic_tag_counts.get(tag, 0) + 1

        negative_status = feishu.read_text(cells.get(f.negative_status))
        if negative_status == settings.negative_status.found:
            snap.negative_rows += 1
        if row.pin_status == settings.pin_status.pinned_lost:
            snap.pin_lost_rows += 1
        if row.collation_status == settings.collation_status.stale:
            snap.recollect_rows += 1

        if row.seed_keywords:
            snap.seed_keyword_rows += 1
        elif len(snap.rows_without_seed_keyword) < max_todos:
            snap.rows_without_seed_keyword.append(row.record_id)
        if row.negative_keywords:
            snap.negative_keyword_rows += 1
        elif len(snap.rows_without_negative_keyword) < max_todos:
            snap.rows_without_negative_keyword.append(row.record_id)

        stale = _is_stale(row, settings, now)
        if stale:
            snap.stale_rows += 1

        reasons = _todo_reasons(
            row, settings, refresh_status=refresh_status,
            negative_status=negative_status, stale=stale,
            diagnosis=feishu.read_text(cells.get(f.failure_reason)))
        snap.report_rows.append(_report_row(row, cells, settings, reasons=reasons,
                                            label_column=label_column, clean=clean,
                                            past_line=past_line, now=now))
        if reasons:
            # **全部收进来，排完序再截断**（见函数末尾）。在这里按飞书返回的
            # 记录顺序截，一次大面积事故就能用低优先级的「卡住了」占满前
            # max_todos 格，把后面的 风控中/已失效/刷新失败 整个藏掉。
            # 待办只是异常行，records 本来就整份在内存里，全收不多占什么。
            todos.append(_make_todo(
                row, cells, settings, reasons=reasons, refresh_status=refresh_status,
                project=label, app_token=app_token, table_id=table_id,
                feishu_base=feishu_base, route=route, label_column=label_column,
                show_digest=show_digest, clean=clean, archived=archived,
                kept=past_line and row.keep_watching, kept_key=kept_key,
                recent=_checked_recently(row, now)))

    snap.due_rows = len(due)
    if due:
        # 同一篇内容一轮只付一次钱（runner.FetchShare），按「真正付钱的行」估。
        snap.due_yuan = rows_mod.estimate_yuan(
            rows_mod.paying_rows(due, settings, now, seen=seen_calls),
            settings, now, keys=api_keys)
    todos.sort(key=_todo_sort_key)
    # truncate=False：全留着，截断交给出页面那一步（面板要先按「已解决」拿掉
    # 一些行再截，否则被收起来的行占着前 max_todos 格，后面的永远轮不上来，
    # 见 for_display）。
    snap.todos = todos[:max_todos] if truncate else todos
    snap.todos_dropped = max(0, len(todos) - max_todos) if truncate else 0
    return snap


# 待办的严重度排序。数字小的排前面。
# 风控和失效是「可能已经出事了」，负面是「有人在说话」，卡住是「机器没在干活」，
# 置顶掉了是「要补一个动作」——这个顺序就是运营该处理的顺序。
_REASON_RANK = {
    "风控中": 0, "已失效": 1, "刷新失败": 2, "有负面": 3,
    "疑似限流": 4, "数据通道看不到": 5, "卡住了": 6, "置顶掉了": 7, "需重新整理": 8, "疑似受限": 9,
}

# 详情接口说「这篇我这边看不到」（providers.RESTRICTED）的行：机器确认不了这篇对外还看不看得到，
# 要人点开看一眼。2026-12-14 以前这种会被打成「风控中」，那批是误报（客服都打得开、没登录也能看）。
# 不打飞书标签，只在面板待办里出这一条；数据通道又看得到了，诊断换了，它自己就没了。
CHANNEL_BLIND = "数据通道看不到"


# 和巡检写进留痕的帖子键是同一个算法（rows.post_key），面板点的处理状态才对得上。
_post_key = rows_mod.post_key


def _post_alias(row: rows_mod.Row) -> str:
    """短链已经展开成作品 ID 的行：展开之前按链接文字算的那个帖子键（rows.post_aliases）。
    别的行是空串。"""
    return next(iter(rows_mod.post_aliases(row) - {_post_key(row)}), "")


def negative_digest_count(text: str, settings: Settings) -> tuple[Optional[int], bool]:
    """只识别机器的编号格式，不保留正文；返回命中条数及是否仅为下界。

    快照最多写 max_comments 条，满额时原格式没有省略提示，因此必须报至少。
    总字符截断会写明剩余条数，这种情况下可以恢复该次全部命中数。
    """
    indices = [int(n) for n in re.findall(r"(?m)^\s*(\d+)\.\s*\[命中「", text or "")]
    omitted = re.search(r"(?m)^…（还有 (\d+) 条未显示）\s*$", text or "")
    if indices != list(range(1, len(indices) + 1)):
        return None, True
    if omitted:
        return len(indices) + int(omitted.group(1)), False
    if not indices:
        return None, True
    return len(indices), len(indices) >= settings.digest.max_comments


_DIGEST_LINE = re.compile(r"^\s*\d+\.\s*(?:\[(?P<marks>[^\]]*)\]\s*)?(?P<rest>.*)$")
_DIGEST_HIT = re.compile(r"命中「([^」]*)」")
# 「昵称: 」前缀最长认多少个字。再长就当成评论正文里本来就有的冒号，不剥。
_DIGEST_AUTHOR_MAX = 24


def negative_digest_comments(text: str, settings: Settings) -> list[tuple[str, str]]:
    """「负面评论快照」那一格 → [(评论正文, 命中词)]。**纯函数。**

    格式见 analyze.format_negative_digest：`1. [命中「词」 · 3赞 · 广东] 昵称: 正文`。
    只留正文和命中词——昵称、IP、赞数、置顶/作者标记一律不要：这份东西是交给
    日报 AI 归纳用的，那些是个人信息，和「内容特征」无关。「（未命中）」和
    「…（还有 N 条未显示）」不是评论，跳过。
    """
    out: list[tuple[str, str]] = []
    for line in (text or "").splitlines():
        match = _DIGEST_LINE.match(line)
        if not match:
            continue
        hit = _DIGEST_HIT.search(match.group("marks") or "")
        rest = match.group("rest").strip()
        # 不看「现在」开没开 show_author_name：那个开关管的是**以后**怎么写，表里已经
        # 写下的快照可能还带着昵称（关开关之前写的，归档帖会一直留着）。宁可把正文里
        # 恰好有的一个短前缀也剥掉，不把昵称交出去。
        if ": " in rest:
            who, body = rest.split(": ", 1)
            if len(who) <= _DIGEST_AUTHOR_MAX:
                rest = body.strip()
        if rest:
            out.append((rest, hit.group(1) if hit else ""))
    return out


def _refresh_status(row: rows_mod.Row, cells: dict, settings: Settings,
                    now: Optional[datetime] = None) -> str:
    """读侧（面板计数、待办原因、「交给执行的」、日报和结算的失效数）看的「巡查状态」。

    在原行重发以后、旧帖的失效记录被认出来的行（Row.old_post_strikes，见 rows._old_post_state）用
    Row 认过的值（空着）：表里那一格是重发前旧帖判的（已失效、刷新失败、正常……），新帖还没查过，按它算就会
    在面板上挂着旧帖的已失效、算进失效数、整批转交给执行，旧帖查成功的那一次也会算成这一篇查过。
    表里那一格不动，下一次写回会覆盖。

    只在 old_post_strikes 的行上换成 Row 的值，别的行照旧读表里那一格：新帖自己的两击
    （_old_post_state 的 own_strikes）那一格就是新帖的，old_post_strikes 是 False，照读；Row 是别处
    直接拼的（测试、工具，没过 row_from_record）也是 False，它的 refresh_status 不一定填了，照读 cells。
    old_post_strikes 的行「最近检查时间」已经在这篇发出来之后（新帖第一次查就是刷新失败、或者查到了但评论数
    还没量到，计数仍是 0），那一格就是新帖这一轮写的，也照读：和 _old_post_state 认新帖自己的击是同一个口径。
    """
    if row.old_post_strikes:
        start = row.post_start_ms(settings, now)
        if row.last_updated_ms is None or start is None or row.last_updated_ms < start:
            return row.refresh_status
    return feishu.read_text(cells.get(settings.fields.refresh_status))


def _report_row(row: rows_mod.Row, cells: dict, settings: Settings, *,
                reasons: list[str], adhoc: bool = False, label_column: str = "",
                clean=None, past_line: bool = False,
                now: Optional[datetime] = None) -> ReportRow:
    f = settings.fields
    now = now or datetime.now(timezone.utc)
    negative = feishu.read_text(cells.get(f.negative_status)) == settings.negative_status.found
    digest = feishu.read_text(cells.get(f.negative_digest)) if negative else ""
    count, lower = negative_digest_count(digest, settings) if negative else (0, False)
    clean = clean or (lambda text: text)
    refresh_status = _refresh_status(row, cells, settings, now)
    # 「评论数观测时间」用 Row 读出来的那一个（row_from_record），和巡查认重发行是同一格、同一个口径。
    # 经 row_from_record 来的 Row 和 cells 是同一条 record，两边一定一样；Row 是别处直接拼的
    # （测试、工具）、没带这一格时才看 cells。
    observed_ms = (row.count_observed_ms if row.count_observed_ms is not None
                   else feishu.read_timestamp_ms(cells.get(f.count_observed_at)))
    # 2026-12-10 起第 1 次查不到也写 巡查状态=正常 + 流量状态=疑似受限：评论页真读到的轮次
    # （detail 不可见）会同步推进 评论数观测时间 == 最近检查时间，算本轮扫到；评论页本身取失败
    # （非权威 GONE）不会推进 评论数观测时间，不能算本轮成功巡查，免得旧负面快照误算进本期。
    is_suspect = (settings.tags.has_suspect(row.current_tags)
                  or refresh_status == runner.STATUS_SUSPECT
                  or (refresh_status == runner.STATUS_OK
                      and (row.consecutive_failures or 0) >= 1))
    comments_observed = (
        observed_ms is not None
        and row.last_updated_ms is not None
        and observed_ms == row.last_updated_ms
    )
    failure_text = feishu.read_text(cells.get(f.failure_reason))
    comment_refresh_failed = (
        refresh_status in (runner.STATUS_FAILED, runner.STATUS_SUSPECT)
        or (is_suspect and not comments_observed and row.last_updated_ms is not None)
    )
    detail_failed = (
        "详情接口" in failure_text
        and any(mark in failure_text for mark in ("没查成", "没用详情接口确认", "确认没成"))
    )
    id_ms = row.id_publish_ms(now)
    published = row.publish_time_ms if row.publish_time_ms is not None else id_ms
    return ReportRow(
        platform=row.parsed.platform or "",
        persona=clean(feishu.read_text(cells.get(PERSONA_COLUMN)).strip()),
        post_url=links.post_link(row.link_cell, row.parsed.platform, row.parsed.content_id),
        publish_ms=published,
        publish_inferred=row.publish_time_ms is None and published is not None,
        line_publish_ms=row.schedule_publish_ms(settings, now),
        comment_count=row.previous_comment_count,
        kept=row.keep_watching,
        interval_hours=row.refresh_interval_hours(settings, now),
        record_id=row.record_id, post_key=_post_key(row), last_checked_ms=row.last_updated_ms,
        successfully_checked=(refresh_status == runner.STATUS_OK
                              and (not is_suspect or comments_observed)),
        negative_found=negative, negative_digest_count=count,
        negative_count_lower_bound=lower, reasons=list(reasons), adhoc=adhoc,
        post_alias=_post_alias(row), past_line=past_line,
        label=clean(row_label(row, cells, settings, label_column)),
        negative_comments=[(clean(text), word) for text, word
                           in negative_digest_comments(digest, settings)],
        tags=list(row.current_tags), pin_status=row.pin_status, refresh_status=refresh_status,
        # 在原行重发以后、第一次量到新帖之前：「上次评论数」那一格也是旧帖的（和 comment_count 一样当没有）。
        previous_count=(None if row.old_post_measured
                        else feishu.read_int(cells.get(f.previous_comment_count))),
        observed_ms=observed_ms,
        old_post_measured=row.old_post_measured,
        comment_refresh_failed=comment_refresh_failed,
        detail_failed=detail_failed,
        surge_ms=row.surge_time_ms, comment_status=row.comment_status.strip(),
        negative_status=feishu.read_text(cells.get(f.negative_status)).strip(),
        writer=clean(feishu.read_text(cells.get(WRITER_COLUMN)).strip()),
        exposure=readout.exposure(row.collation_text),
        screenshot=not (readout.blank(cells.get(readout.SCREENSHOT_COLUMN))
                        and readout.blank(row.collation_text)),
        id_ms=id_ms,
        directions=tuple(clean(d) for d in read_directions(_direction_cell(cells))))


def build_report_rows(records: list[dict], settings: Settings, *,
                      now: Optional[datetime] = None, adhoc: bool = False,
                      label_column: str = "", scrub=None,
                      recent_only: bool = True) -> list[ReportRow]:
    """为临时检查记录生成同口径的统计数据；未巡查行默认只保留最近 24 小时查过的
    （recent_only=False 全留，流量看板用，再用 recent_report_rows 挑出日报要的那几行）。"""
    now = now or datetime.now(timezone.utc)
    out = []
    for record in records:
        cells = record.get("fields") or {}
        row = runner.row_from_record(record, settings, now=now)
        if adhoc and recent_only and not _checked_recently(row, now):
            continue
        reasons = _todo_reasons(
            row, settings, refresh_status=_refresh_status(row, cells, settings, now),
            negative_status=feishu.read_text(cells.get(settings.fields.negative_status)),
            stale=False if adhoc else _is_stale(row, settings, now),
            diagnosis=feishu.read_text(cells.get(settings.fields.failure_reason)))
        out.append(_report_row(row, cells, settings, reasons=reasons, adhoc=adhoc,
                               label_column=label_column, clean=scrub, now=now))
    return out


def _kept_row(row: rows_mod.Row, cells: dict, settings: Settings, book: Any, *,
              now: datetime, age: Optional[float], past_line: bool, project: str,
              app_token: str, table_id: str, feishu_base: str, route: str,
              label_column: str, clean, api_keys: Optional[dict]) -> KeptRow:
    """名单上的帖子在这张表里的一行：此刻在不在查、多久查一次、多花多少。"""
    entry = book.match(rows_mod.post_aliases(row))
    # 这一行是靠链接摘要对上的（名单上那一条一个作品 ID 都没记），而「作品ID」已经展开了：
    # 记下这个 ID，面板把它并进名单。名单上已经记着作品 ID 的不动（同一篇只有一个 ID，
    # 展开出来的不一样就宁可不并），aka 满了的也不动（keep.learn 同一套规矩）。
    resolved = _post_key(row)
    learned = (resolved if entry is not None and ":url:" not in resolved
               and keep_mod.valid_key(resolved) and len(entry.aka) < keep_mod.MAX_AKA
               and all(":url:" in k for k in entry.keys())
               and book.match([resolved]) in (None, entry) else "")   # 别的一条已认这个 ID：不并
    if age is None:
        state = KEEP_BLIND
    elif not past_line:
        state = KEEP_WAITING
    elif row.refresh_status == runner.STATUS_GONE:
        state = KEEP_GONE
    else:
        state = KEEP_ON
    interval = row.refresh_interval_hours(settings, now)
    next_due = (None if interval is None or row.last_updated_ms is None
                else row.last_updated_ms + int(interval * 3_600_000))
    # 多花的钱 = 在名单上推 30 天 − 不在名单上推 30 天（没满线的只差线外那几天）。
    # 一行一行单独推，不和别的行共用「同一篇只算一次」的账。
    keys = api_keys or None
    extra = (rows_mod.forecast([row], settings, now, keys=keys).yuan
             - rows_mod.forecast([replace(row, keep_watching=False)], settings, now,
                                 keys=keys).yuan)
    return KeptRow(
        key=entry.key if entry else "", since_ms=entry.at_ms if entry else 0,
        project=project, table_id=table_id, record_id=row.record_id,
        record_url=record_url(feishu_base, app_token, table_id, row.record_id, route=route),
        post_url=links.first_url(row.link_cell),
        label=clean(row_label(row, cells, settings, label_column)),
        state=state, interval_hours=interval, last_checked_ms=row.last_updated_ms,
        next_due_ms=next_due,
        negative=feishu.read_text(cells.get(settings.fields.negative_status))
        == settings.negative_status.found,
        extra_yuan_30d=max(0.0, extra), learned_key=learned)


def _make_todo(row: rows_mod.Row, cells: dict, settings: Settings, *,
               reasons: list[str], refresh_status: str, project: str,
               app_token: str, table_id: str, feishu_base: str, route: str,
               label_column: str, show_digest: bool, clean,
               archived: bool = False, adhoc: bool = False,
               recent: bool = False, kept: bool = False, kept_key: str = "") -> TodoRow:
    f = settings.fields
    return TodoRow(
        post_key=_post_key(row),
        post_alias=_post_alias(row),
        archived=archived,
        kept=kept,
        kept_key=kept_key,
        adhoc=adhoc,
        recent=recent,
        record_id=row.record_id,
        project=project,
        record_url=record_url(feishu_base, app_token, table_id,
                              row.record_id, route=route),
        app_token=app_token,
        table_id=table_id,
        link_cell=row.link_cell,
        label=clean(row_label(row, cells, settings, label_column)),
        persona=clean(feishu.read_text(cells.get(PERSONA_COLUMN)).strip()),
        post_url=links.first_url(row.link_cell),
        reasons=reasons,
        refresh_status=refresh_status,
        diagnosis=clean(feishu.read_text(cells.get(f.failure_reason))),
        comment_count=row.previous_comment_count,
        traffic_tags=list(row.current_tags),
        seed_keywords=list(row.seed_keywords),
        negative_keywords=list(row.negative_keywords),
        checked_at_ms=row.last_updated_ms,
        queued=row.queued,
        digest=(clean(feishu.read_text(cells.get(f.comment_digest)))
                if show_digest else ""),
        negative_digest=clean(feishu.read_text(cells.get(f.negative_digest))),
        publish_ms=row.publish_time_ms,
        consecutive_failures=row.consecutive_failures or 0,
    )


# 「最近查过」的窗口（小时）。两处用：没勾巡查的行，这么久以内查过才上面板；
# 已归档的行，这么久以内查过还在主列表，过了才收进归档折叠区。
ADHOC_WINDOW_HOURS = 24


def _checked_recently(row: rows_mod.Row, now: datetime) -> bool:
    return _recent_ms(row.last_updated_ms, now)


def _recent_ms(checked_ms: Optional[int], now: datetime) -> bool:
    if checked_ms is None:
        return False
    since_ms = int((now - timedelta(hours=ADHOC_WINDOW_HOURS)).timestamp() * 1000)
    return checked_ms >= since_ms


def recent_report_rows(rows: list[ReportRow], now: datetime) -> list[ReportRow]:
    """build_report_rows(recent_only=False) 的结果里，recent_only=True 本来会留下的那几行（同一个窗口）。"""
    return [r for r in rows if _recent_ms(r.last_checked_ms, now)]


def adhoc_todos(
    *,
    label: str,
    app_token: str,
    table_id: str,
    records: list[dict[str, Any]],
    settings: Settings,
    now: Optional[datetime] = None,
    feishu_base: str = "https://feishu.cn",
    show_digest: bool = False,
    max_todos: Optional[int] = 200,
    scrub: Optional[Any] = None,
    route: str = "base",
    label_column: str = "",
) -> list[TodoRow]:
    """**没勾「是否巡查」**的行里，最近 ADHOC_WINDOW_HOURS 小时被查过、而且
    查出了问题的那些。

    「排队刷新」不看「是否巡查」（见 runner.load_rows）：结案的表里想临时查
    一行，勾上排队就会刷。以前刷出来的问题只落在飞书那一行里，面板只读在管的
    行，一个字都看不到。窗口之外的不算——那是很久以前查的，早就不是「刚查出来」。
    「卡住了」不判：没勾巡查的行本来就不自动刷，谈不上卡住。
    """
    now = now or datetime.now(timezone.utc)
    clean = scrub or (lambda text: text)
    f = settings.fields
    out: list[TodoRow] = []
    for record in records:
        cells = record.get("fields") or {}
        row = runner.row_from_record(record, settings, now=now)
        if not _checked_recently(row, now):
            continue
        refresh_status = _refresh_status(row, cells, settings, now)
        reasons = _todo_reasons(
            row, settings, refresh_status=refresh_status,
            negative_status=feishu.read_text(cells.get(f.negative_status)), stale=False,
            diagnosis=feishu.read_text(cells.get(f.failure_reason)))
        if reasons:
            out.append(_make_todo(
                row, cells, settings, reasons=reasons, refresh_status=refresh_status,
                project=label, app_token=app_token, table_id=table_id,
                feishu_base=feishu_base, route=route, label_column=label_column,
                show_digest=show_digest, clean=clean, adhoc=True, recent=True))
    out.sort(key=_todo_sort_key)
    return out if max_todos is None else out[:max_todos]


def _todo_sort_key(todo: TodoRow) -> tuple:
    best = min((_REASON_RANK.get(r, 99) for r in todo.reasons), default=99)
    return (best, todo.project, todo.record_id)


def _todo_reasons(row: rows_mod.Row, settings: Settings, *,
                  refresh_status: str, negative_status: str,
                  stale: bool, diagnosis: str = "") -> list[str]:
    """这一行为什么需要人看一眼。空 = 不需要。

    只报**机器已经下过结论**的事和「机器没在干活」这一件事，外加一件「机器确认不了」：
    诊断里写着数据通道看不到这篇（CHANNEL_BLIND）——可见性没查成，得人点开看一眼才知道
    是不是真被藏了。
    不在这里自己重新判一遍热度或掉量——那是 `analyze` 的活，
    面板再判一次就会出现「面板说是爆贴、表里写着评估中」这种谁都不信的局面。
    """
    reasons: list[str] = []
    tags = set(row.current_tags)
    if settings.tags.risk and settings.tags.risk in tags:
        reasons.append(settings.tags.risk)
    if settings.tags.throttled and settings.tags.throttled in tags:
        reasons.append(settings.tags.throttled)
    is_suspect = (settings.tags.has_suspect(tags)
                  or refresh_status == runner.STATUS_SUSPECT)
    # 「待确认/链接失效」标签还在、这一轮却是「刷新失败」或「疑似受限」：帖子没被确认活过来——
    # 只有一次成功取数机器才摘这个标签。原因里留着
    # 「已失效」，和标签说的一致；不留的话，点过「正在处理」「已处理」（含转交执行）的
    # 记录会被当成问题消掉了划掉，日报多记一次自动收起。
    if ((refresh_status in (runner.STATUS_FAILED, runner.STATUS_SUSPECT) or is_suspect)
            and settings.tags.has_dead(tags)):
        reasons.append(runner.STATUS_GONE)
    if refresh_status in (runner.STATUS_GONE, runner.STATUS_FAILED,
                          runner.STATUS_SUSPECT):
        reasons.append(refresh_status)
    if is_suspect:
        reasons.append(settings.tags.suspect or runner.STATUS_SUSPECT)
    if negative_status == settings.negative_status.found:
        reasons.append(settings.negative_status.found)
    if row.pin_status == settings.pin_status.pinned_lost:
        reasons.append(settings.pin_status.pinned_lost)
    # 评论数比数据整理那一刻涨了一大截：要人重新截图回收后台数据。
    # 和「置顶掉了」一样是「要补一个动作」，不是出事了。
    if row.collation_status == settings.collation_status.stale:
        reasons.append(settings.collation_status.stale)
    # 认诊断里机器写的那句。可见性没回答的轮次（刷新失败、详情接口超时……）runner 会接着写
    # （runner.STILL_BLIND），所以刷新失败的行也可能带着它：上一次知道的就是看不到。
    # 巡查状态读成空的（原行重发后、新帖还没查过，_refresh_status）：诊断是旧帖的，不算。
    if refresh_status and diagnosis and providers.RESTRICTED_MARK in diagnosis:
        reasons.append(CHANNEL_BLIND)
    if stale:
        reasons.append("卡住了")
    # 去重但保持顺序：`风控中` 可能同时来自标签和「已失效」，报两遍没意义。
    return list(dict.fromkeys(reasons))


@dataclass
class Overview:
    """所有项目合起来的样子。顶栏就是它。"""

    projects: list[ProjectSnapshot] = field(default_factory=list)
    generated_at: Optional[datetime] = None
    # 注册表里停用了的表的名字。它们不在 projects 里——停用的表不读、不统计、
    # 行也不进待办——但页面上得说一句，否则「停用了」和「读不到了」分不开。
    disabled_tables: list[str] = field(default_factory=list)
    # 点了「已解决」、此刻被收起来的行（apply_resolutions 填）。不在 projects 里。
    resolved: list[TodoRow] = field(default_factory=list)
    # 「老帖继续查」名单，一篇一条（keep_list 填）。keep_error 非空 = 这一趟名单读不到
    # （这时页面上的老帖按「不再自动查」显示；cron 读不到时也是一篇都不多查）。
    keep: list[KeptPost] = field(default_factory=list)
    keep_error: str = ""
    # 供 retain_complete_snapshots 在保留上次完整快照后重新对齐 keep 名单，不参与 repr/比较。
    _kept_book: Any = field(default=None, repr=False, compare=False)

    @property
    def total_rows(self) -> int:
        return sum(p.total_rows for p in self.projects)

    @property
    def due_rows(self) -> int:
        return sum(
            p.due_rows
            for p in self.projects
            if not p.estimate_blocked and not p.incomplete and not p.error
        )

    @property
    def due_yuan(self) -> float:
        return sum(
            p.due_yuan
            for p in self.projects
            if not p.estimate_blocked and not p.incomplete and not p.error
        )

    @property
    def queued_rows(self) -> int:
        return sum(p.queued_rows for p in self.projects)

    @property
    def stale_rows(self) -> int:
        return sum(p.stale_rows for p in self.projects)

    @property
    def incomplete_projects(self) -> list[ProjectSnapshot]:
        return [p for p in self.projects if p.incomplete or p.error]

    @property
    def complete_projects(self) -> list[ProjectSnapshot]:
        return [p for p in self.projects if not p.incomplete and not p.error]

    @property
    def incomplete(self) -> bool:
        return bool(self.incomplete_projects)

    @property
    def partial(self) -> bool:
        return bool(self.incomplete_projects) and bool(self.complete_projects)

    @property
    def complete(self) -> bool:
        return not self.incomplete_projects

    @property
    def coverage_note(self) -> str:
        bad = self.incomplete_projects
        if not bad:
            return ""
        good = self.complete_projects
        if len(self.projects) > 1:
            return (
                f"覆盖范围不全：共 {len(self.projects)} 张表，本次完整读回 {len(good)} 张，"
                f"{len(bad)} 张未完整读回（顶栏合计仅含完整读回的表，未完成表已停报预计花费）。"
            )
        return "覆盖范围不全：当前表本次未完整读回，已停报全表预计花费。"

    @property
    def unestimatable(self) -> list[ProjectSnapshot]:
        """算不出「要花多少钱」的项目。顶栏那个金额是**不含它们**的下界，
        所以必须单独说一句，否则那个数字看着像全部。"""
        return [p for p in self.projects if p.estimate_blocked or p.incomplete or p.error]

    @property
    def unhealthy_projects(self) -> list[ProjectSnapshot]:
        return [p for p in self.projects if not p.healthy]

    @property
    def todos_dropped(self) -> int:
        """各项目按 max_todos 截掉的总条数。>0 = 顶栏那个「要人管」是下界。"""
        return sum(p.todos_dropped + p.adhoc_dropped for p in self.projects)

    def todos_dropped_by(self, limit: int = 500, *,
                         include_archived: bool = False) -> int:
        """`todos(limit)` 这一次调用又额外截掉了多少条。

        和 `todos_dropped` 分开：那个是每张表内部截的，这个是跨表拉平之后
        再截的。两个加起来才是「一共有多少条没显示」。
        """
        total = len(self._main(include_archived))
        return max(0, total - limit)

    def todos(self, limit: int = 500, *, include_archived: bool = False
              ) -> list[TodoRow]:
        """跨表拉平的待办。**这是整个面板的价值所在**——
        运营看到的是「这 7 行要处理」，而不是「去 5 张表里找」。

        默认**不含已归档的行**。它们超过了 archive_after_days、本来就不再
        自动刷，而「排队刷新」会绕过归档线——把一堆老帖混进这一屏，
        再配上一个「全选」，就是一次把钱花在几个月前的内容上。
        要看它们走 `archived_todos()`，那边是折叠的、要单独确认。

        例外是**最近 24 小时查过的**：已归档的行有人勾排队刷新单独看了一眼、
        没勾巡查的行被临时查了一下——刚查出来的问题照样进主列表（TodoRow.recent /
        adhoc）。过了这个窗口，已归档的收进折叠区，没勾巡查的就不再显示。
        """
        merged = self._main(include_archived)
        merged.sort(key=_todo_sort_key)
        return merged[:limit]

    def _main(self, include_archived: bool = False) -> list[TodoRow]:
        out: list[TodoRow] = []
        for project in self.projects:
            out.extend(t for t in project.todos
                       if include_archived or not t.archived or t.recent)
            out.extend(project.adhoc_todos)
        return out

    def archived_todos(self, limit: int = 200) -> list[TodoRow]:
        """已归档、而且 24 小时内没人查过、仍挂着问题的行——每个项目底下的折叠区。"""
        merged = [t for p in self.projects for t in p.todos
                  if t.archived and not t.recent]
        merged.sort(key=_todo_sort_key)
        return merged[:limit]

    def adhoc_todos(self, limit: int = 200) -> list[TodoRow]:
        """没勾巡查、最近临时查过、查出了问题的行。单独一区，同上。"""
        merged = [t for p in self.projects for t in p.adhoc_todos]
        merged.sort(key=_todo_sort_key)
        return merged[:limit]


def _usable_prior_snapshot(project: ProjectSnapshot) -> bool:
    """上一轮快照是否包含经过验证的完整数据（包括上一轮已从更早一轮保留下来的完整快照）。"""
    return project.report_rows is not None and (project.complete or project.retained_snapshot)


def retain_complete_snapshots(
    current: Overview,
    previous: Optional[Overview],
    *,
    previous_at: Optional[float] = None,
) -> Overview:
    """当某张表本次读取失败或分页残缺时，若存在上次验证完整的快照，则只读保留上次完整快照及时间，
    绝不用残缺页或 0 行覆盖它，同时标记本次不完整原因并停报该表全量预计花费。
    下一次完整读取成功时自动解除标记并切换为新快照。
    """
    if previous is None or not current.projects:
        return current
    by_pair: dict[tuple[str, str], ProjectSnapshot] = {}
    by_table: dict[str, ProjectSnapshot] = {}
    for prev in previous.projects:
        if not _usable_prior_snapshot(prev):
            continue
        if prev.app_token and prev.table_id:
            by_pair[(prev.app_token, prev.table_id)] = prev
        if prev.table_id:
            by_table[prev.table_id] = prev
    if not by_pair and not by_table:
        return current

    fallback_at = previous.generated_at
    if fallback_at is None and previous_at:
        try:
            fallback_at = datetime.fromtimestamp(previous_at, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            fallback_at = None

    merged: list[ProjectSnapshot] = []
    changed = False
    for proj in current.projects:
        if not (proj.incomplete or proj.error):
            merged.append(proj)
            continue
        prev = (
            by_pair.get((proj.app_token, proj.table_id))
            if proj.app_token and proj.table_id
            else None
        ) or (by_table.get(proj.table_id) if proj.table_id else None)
        if prev is None:
            merged.append(proj)
            continue
        reason = proj.error or proj.incomplete_reason or "读取未完成"
        snap_at = prev.snapshot_at or fallback_at
        prior_due_rows = (
            prev.last_complete_due_rows if prev.retained_snapshot else prev.due_rows
        )
        prior_due_yuan = (
            prev.last_complete_due_yuan if prev.retained_snapshot else prev.due_yuan
        )
        merged.append(
            replace(
                prev,
                label=proj.label or prev.label,
                table_url=proj.table_url or prev.table_url,
                route=proj.route or prev.route,
                refresh_text=proj.refresh_text or prev.refresh_text,
                refresh_custom=proj.refresh_custom,
                archive_days=proj.archive_days,
                kept_interval_hours=proj.kept_interval_hours,
                negatives_accumulate=proj.negatives_accumulate,
                error=reason,
                incomplete=True,
                incomplete_reason=reason,
                retained_snapshot=True,
                snapshot_at=snap_at,
                last_complete_due_rows=prior_due_rows,
                last_complete_due_yuan=prior_due_yuan,
                due_rows=0,
                due_yuan=0.0,
                estimate_blocked=(
                    f"本次读取未完成（{reason}），当前只读保留上次完整快照，"
                    "暂不提供全表预计花费"
                ),
            )
        )
        changed = True
    if not changed:
        return current
    kept_book = current._kept_book if current._kept_book is not None else previous._kept_book
    new_keep = keep_list(merged, kept_book) if kept_book is not None else current.keep
    return replace(current, projects=merged, keep=new_keep, _kept_book=kept_book)


# ---------- 「老帖继续查」名单 ----------


def post_keys_of(records: list[dict], settings: Settings) -> set:
    """这些行的帖子键（每行连短链展开之前那个一起，rows.post_aliases）。"""
    out: set = set()
    for record in records:
        out |= rows_mod.post_aliases(runner.row_from_record(record, settings))
    return out


def _keep_label(projects: list[ProjectSnapshot], keys: set) -> str:
    """名单上这一篇在面板读到的行里叫什么（找不到就是空串）。"""
    for project in projects:
        for row in project.report_rows or []:
            if {row.post_key, row.post_alias} & keys and row.label:
                return row.label
    return ""


def keep_list(projects: list[ProjectSnapshot], kept: Optional[Any]) -> list[KeptPost]:
    """名单上的每一篇此刻怎么样（面板「老帖继续查」那一栏）。**纯函数。**

    一篇登记在几张表里就合成一条，状态取最「在查」的那一行（KEEP_ORDER）。在管的行里
    一行都对不上的：只在没勾「是否巡查」的行里 = off；有表本次未完整读回 = unknown（不从缺失推删除）；
    所有表均完整读回仍哪儿都没有 = missing——都不查，但不自动删，等人点「停止」。超出上限的单列在后面。
    """
    if kept is None:
        return []
    any_incomplete = any(p.incomplete or p.error for p in projects)
    out: list[KeptPost] = []
    for entry in kept.entries:
        rows = [r for p in projects for r in p.kept if r.key == entry.key]
        if rows:
            per_table: dict = {}
            for r in rows:
                per_table[r.table_id] = max(per_table.get(r.table_id, 0.0), r.extra_yuan_30d)
            learned = (
                set()
                if any_incomplete
                else {r.learned_key for r in rows if r.learned_key}
            )
            out.append(KeptPost(
                key=entry.key, since_ms=entry.at_ms, rows=rows, label=rows[0].label,
                state=min((r.state for r in rows), key=KEEP_ORDER.index),
                extra_yuan_30d=sum(per_table.values()),
                learned_key=next(iter(learned)) if len(learned) == 1 else ""))
            continue
        off = [p.label for p in projects if p.unmonitored_keys & entry.keys()]
        fallback_state = KEEP_UNKNOWN if any_incomplete else KEEP_MISSING
        out.append(KeptPost(key=entry.key, since_ms=entry.at_ms,
                            state=KEEP_OFF if off else fallback_state, off_projects=off,
                            label=_keep_label(projects, entry.keys())))
    for entry in kept.over_cap:
        out.append(KeptPost(key=entry.key, since_ms=entry.at_ms, state=KEEP_OVER_CAP,
                            label=_keep_label(projects, entry.keys())))
    return out


@dataclass
class PostMatch:
    """贴进来的链接在某个项目里对得上的一行（在管的行）。"""

    project: str
    table_id: str
    record_id: str
    label: str
    post_key: str
    keys: tuple
    past_line: bool
    archive_days: int
    interval_hours: Optional[int]


@dataclass
class FoundPost:
    """find_posts 的结果。matches 空、unmonitored 不空 = 只在没勾「是否巡查」的行里；
    keys 空 = find_record 找到了那一行，但认不出是哪一篇。"""

    keys: set
    matches: list[PostMatch] = field(default_factory=list)
    unmonitored: list[str] = field(default_factory=list)

    def key_and_aka(self) -> tuple[str, list[str]]:
        """写进名单的键（第一行的帖子键）和别的认法（所有对上的行的键，去掉它）。"""
        valid = sorted({k for m in self.matches for k in m.keys if keep_mod.valid_key(k)})
        firsts = [m.post_key for m in self.matches if keep_mod.valid_key(m.post_key)]
        key = firsts[0] if firsts else valid[0]
        return key, [k for k in valid if k != key][:keep_mod.MAX_AKA]


def _posts_with(overview: Overview, keys: set) -> FoundPost:
    found = FoundPost(keys=set(keys))
    for project in overview.projects:
        hit = False
        for row in project.report_rows or []:
            if row.adhoc:
                continue
            mine = {row.post_key, row.post_alias} - {""}
            if mine & keys:
                hit = True
                found.matches.append(PostMatch(
                    project=project.label, table_id=project.table_id,
                    record_id=row.record_id, label=row.label, post_key=row.post_key,
                    keys=tuple(sorted(mine)), past_line=row.past_line,
                    archive_days=project.archive_days,
                    interval_hours=project.kept_interval_hours))
        if not hit and keys & project.unmonitored_keys:
            found.unmonitored.append(project.label)
    return found


def find_posts(overview: Overview, text: str) -> Optional[FoundPost]:
    """贴进来的一段文字是面板在管的哪几行。**纯函数，不发请求。**

    认不出是小红书或抖音的链接（或作品 ID）→ None：随便一段字算出来的键是
    `None:url:…`，不能拿去对。短链**不展开**（展开要对外发请求，面板不发）：短链只对得上
    表里那一格是同一条短链的行，或者巡检已经把它展开、记过「作品ID」的行（rows.post_aliases）。
    """
    text = (text or "").strip()
    if links.parse(text).platform not in ("xhs", "douyin"):
        return None
    keys = rows_mod.post_aliases(rows_mod.Row(record_id="", link_cell=text))
    return _posts_with(overview, {k for k in keys if keep_mod.valid_key(k)})


def find_record(overview: Overview, table_id: str, record_id: str) -> Optional[FoundPost]:
    """面板快照里这一行（在管的）是哪一篇，连同这一篇在别的项目里的行。不在快照里 → None；
    在，但认不出是哪一篇（链接那一格是空的、认不出平台）→ keys 是空的 FoundPost。"""
    for project in overview.projects:
        if project.table_id != table_id:
            continue
        for row in project.report_rows or []:
            if row.record_id == record_id and not row.adhoc:
                keys = {k for k in (row.post_key, row.post_alias) if keep_mod.valid_key(k)}
                return _posts_with(overview, keys) if keys else FoundPost(keys=set())
    return None


# ---------- 「已解决」 ----------
#
# 运营在面板上点「已解决」= 「这一行的这几个问题我处理完了，先别显示」。
# 不写业务表（面板对业务表的写白名单只有「排队刷新」一列），存在注册表 base
# 的「面板设置」里（panel.Resolutions）；这里只管**什么时候再冒出来**。
#
# 难点在「下次刷新又发现问题再显示」：有几种问题刷新也不会自己消——
# 风控中 / 疑似限流是只增不减的标签（Tags.sticky），置顶掉了要等有人重新
# 置顶，需重新整理要等下一次数据整理：人不去动，刷多少次都还在。按「刷过
# 一次就重新显示」处理，这几种点了「已解决」下一轮又回来了，按钮等于没用。所以：
#
# * 冒出了**没标过的问题** → 重新显示（新问题一定要看见）；
# * 只剩标过的问题，而且**还没再刷过**（最近检查 ≤ 点的时候看到的那一次）→ 收着；
# * 又刷过了、问题还在：每一轮都会重新判的（有负面 / 已失效 / 刷新失败 /
#   疑似受限 / 卡住了）→ 重新显示——这就是「下次刷新又发现问题」；
#   只剩上面那几种刷新消不掉的 → 继续收着，它们的「还在」不是新发现。
#   「数据通道看不到」也归这一类（每轮重判，但通道一直看不到时每轮原样再说一遍，见 sticky_reasons）。
#
# 「继续收着」只管同一次没消掉的问题。问题**消掉过**（重新置顶了、标签被人删了、
# 整理过了）之后再冒出来，是「又发生了一次」，要重新显示——这一步靠面板每次读完
# 表之后把已经消掉的问题从记录里划掉（trim_resolutions → panel.Resolutions.reconcile）：
# 记录里没有它了，它再出现就是「没标过的问题」。


def resolution_key(table_id: str, record_id: str) -> str:
    return f"{table_id}/{record_id}"


def sticky_reasons(settings: Settings) -> set[str]:
    """刷新不会自己消掉的问题。见上面那段。

    「数据通道看不到」也算：数据通道那边一直看不到，每一轮都原样再说一遍，不是新发现——
    运营点开确认过打得开、点了「已处理」，下一轮又冒出来，按钮就白点了。中间哪一轮没查成
    （刷新失败、详情接口超时）runner 照上一轮接着写这句（runner.STILL_BLIND），不会中途消掉；
    详情接口真回答了（看得到 / 查不到）才消，这一条从记录里划掉（trim_resolutions），
    以后再看不到就重新显示。"""
    return {r for r in (*settings.tags.sticky(), settings.pin_status.pinned_lost,
                        settings.collation_status.stale, CHANNEL_BLIND) if r}


def _int_ms(value: Any) -> Optional[int]:
    """存起来的毫秒数。不是整数（坏了 / 手改过）就当没有。"""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def same_post(entry: dict, todo: TodoRow) -> bool:
    """这条记录点的是不是这一行现在这篇帖子。**纯函数。**

    记录不带帖子键（老记录）算是。带了的，要等于这一行的帖子键，或者这一行短链展开之前
    按链接文字算的那个（post_alias）：展开只是同一篇换了个认法，展开之前点的「已处理」
    「正在处理」、转交都还作数——巡检那边认记录也是两个键都认（negatives.resolution_cut）。
    换了链接的行两个都对不上，还是另一篇。"""
    marked = entry.get("post_key")
    return not marked or marked in (todo.post_key, todo.post_alias)


def still_resolved(todo: TodoRow, entry: Any, sticky: set[str]) -> bool:
    """这一行按那条「已解决」记录该不该继续收着。**纯函数。**"""
    if not isinstance(entry, dict):
        return False
    if entry.get("state", "resolved") != "resolved":
        return False
    if not same_post(entry, todo):
        return False
    marked = entry.get("reasons")
    if not isinstance(marked, list) or not set(todo.reasons) <= set(marked):
        return False                       # 有没标过的新问题
    seen = _int_ms(entry.get("seen"))
    if todo.checked_at_ms is None:
        return True                        # 从来没查过，自然也没再刷过
    if seen is not None and todo.checked_at_ms <= seen:
        return True                        # 点的时候看到的就是这一次的结果
    return set(todo.reasons) <= sticky     # 又刷过了：只剩刷新消不掉的才继续收着


def is_processing(entry: Any, todo: TodoRow) -> bool:
    """这一行按那条记录是不是「正在处理」。**纯函数。**

    待办列表（apply_resolutions）和日报快照（snapshot_report）都用这一个判法，
    两边的「处理中」不会各说各的。有没标过的新问题就不算，回到「待处理」。"""
    return (isinstance(entry, dict) and entry.get("state") == "processing"
            and same_post(entry, todo)
            and isinstance(entry.get("reasons"), list)
            and set(todo.reasons) <= set(entry["reasons"]))


def apply_resolutions(overview: Overview, resolved: dict,
                      settings: Settings) -> Overview:
    """按「已解决」记录把行收起来。返回一份新的 Overview，**不改传进来的那份**
    （它是面板缓存里的，别的请求还在读）。收起来的行放进 `resolved`。"""
    if not resolved:
        return overview
    sticky = sticky_reasons(settings)
    hidden: list[TodoRow] = []

    def apply(todo: TodoRow) -> Optional[TodoRow]:
        entry = resolved.get(resolution_key(todo.table_id, todo.record_id))
        if is_processing(entry, todo):
            return replace(todo, work_state="processing",
                           working_at_ms=_int_ms(entry.get("at")),
                           handoff_at_ms=_int_ms(entry.get("handoff")),
                           exec_handoff_at_ms=_int_ms(entry.get("exec_handoff")))
        if entry is None or not still_resolved(todo, entry, sticky):
            return todo
        hidden.append(replace(todo, resolved_at_ms=_int_ms(entry.get("at")),
                              work_state="resolved"))
        return None

    projects = [replace(p, todos=[out for t in p.todos if (out := apply(t)) is not None],
                        adhoc_todos=[out for t in p.adhoc_todos
                                     if (out := apply(t)) is not None])
                for p in overview.projects]
    hidden.sort(key=lambda t: -(t.resolved_at_ms or 0))
    return replace(overview, projects=projects, resolved=hidden)


def work_stats(overview: Overview, resolved: dict, settings: Settings) -> list[dict]:
    """完整待办进度；不受页面条数上限、搜索词或项目标签影响。单位是帖子行。"""
    shown = apply_resolutions(overview, resolved, settings)
    result = []
    for project in shown.projects:
        counts = {"pending": 0, "processing": 0, "resolved": 0}
        old = 0
        for todo in (*project.todos, *project.adhoc_todos):
            counts[todo.work_state] += 1
            # 还没处理完的里面有几行是不再自动查的老帖——主列表里最近 24 小时查过的
            # 那几行和底下折叠区的一起算（面板那一行写「其中 N 行是老帖」）。
            if todo.archived and todo.work_state != "resolved":
                old += 1
        counts["resolved"] = sum(t.table_id == project.table_id for t in shown.resolved)
        result.append({"table_id": project.table_id, "label": project.label, **counts,
                       "old": old,
                       "latest_checked_ms": project.latest_checked_ms,
                       "error": project.error})
    return result


# 日报按标签数的五样（2026-12-07 会议要的）：链接失效、风控中、爆贴、大爆、置顶掉了；
# 第六样「爆了没置顶」（2026-12-08，策略面板 1b）按归档线拆成两个键：no_pin 是归档线以内的，
# no_pin_archived 是已归档的。键固定，标签名按 settings 取。daily_report.FLAG_KEYS 是同一份，
# 两处一起改（tests 钉着相等）。
FLAG_KEYS = ("link_dead", "risk", "hot", "super_hot", "pin_lost", "no_pin", "no_pin_archived")


def flag_tests(settings: Settings) -> dict:
    """FLAG_KEYS 每一样怎么判一行：{键: 行 → bool}。**纯函数。**

    行是 ReportRow（或任何带 tags / pin_status / refresh_status 的东西；no_pin 两个键还要
    platform / past_line / kept）。日报、结算（report_flags）和策略面板（strategy.py）共用这一份，
    所以三处的「爆」「置顶掉了」「爆了没置顶」是同一个数。只认精确的选项名：「爆贴预备」「伪爆贴」
    这类人工值和「爆贴」不是一个名字，判不进来。失效标签（Tags.link_dead）被配成空串时，失效改按
    「巡查状态=已失效」判。

    「爆了没置顶」= 小红书行、流量状态有爆贴或大爆、置顶状态是「无置顶」——就是策略面板清单①里
    「安排置顶」的那几行。「置顶掉了」照旧是第五样（全表、不看爆没爆），两样不重叠（置顶状态是单选），
    爆了又掉了置顶的只算在「置顶掉了」里。置顶状态空着（机器还没判过）的哪样都不算。归档线和策略
    面板一个判法：过了这张表自己的归档线、又不在「老帖继续查」名单上的才算已归档。
    """
    tags = settings.tags
    pin = settings.pin_status

    def dead(r) -> bool:
        if tags.link_dead:
            return tags.has_dead(r.tags)
        return r.refresh_status == runner.STATUS_GONE

    def no_pin(r, archived: bool) -> bool:
        return (r.platform == "xhs" and r.pin_status == pin.never_pinned
                and (tags.hot in r.tags or tags.super_hot in r.tags)
                and (r.past_line and not r.kept) == archived)

    return {
        "link_dead": dead,
        "risk": lambda r: tags.risk in r.tags,
        "hot": lambda r: tags.hot in r.tags,
        "super_hot": lambda r: tags.super_hot in r.tags,
        "pin_lost": lambda r: r.pin_status == pin.pinned_lost,
        "no_pin": lambda r: no_pin(r, False),
        "no_pin_archived": lambda r: no_pin(r, True),
    }


def report_flags(project: ProjectSnapshot, settings: Settings) -> dict:
    """此刻表里挂着 FLAG_KEYS 这几样的行（snapshot_report 的 flags / flag_ids）。**纯函数。**

    只数在管的行（不含临时检查的），按表行数、不按帖子去重——和项目卡「费用、巡检与
    字段详情」里那几个小标签是同一个数，和飞书按「流量状态 包含 X」且勾了「是否巡查」
    筛出来的行数也是同一个数。一行可以同时算进好几样。数的是表里此刻的值，分不出是
    机器打的还是人打的；只认精确的选项名。

    → {"counts": {键: 行数}, "ids": {键: [record_id]}, "suspect": 行数, "pin_blank": 行数,
       "dead_by_status": bool}。读不到那一列的键，行数和名单都是 None（写「待核实」，
    不写 0）。失效标签（Tags.link_dead）被配成空串时，失效改按「巡查状态=已失效」数。
    suspect 是「巡查状态=疑似受限」的行：第一次没取到，下次检查再定。
    pin_blank 是归档线内的小红书爆贴里置顶状态还空着（机器还没判过）的行：爆了没置顶算不进、
    也不能当成置顶上了，日报当期预览单说一句待核实；和策略面板项目条「N 篇置顶状态空着」同一个数。
    """
    tags = settings.tags
    dead_by_status = not tags.link_dead
    statuses = project.report_checked_available
    # 「爆了没置顶」两列都要：缺「流量状态」不知道爆没爆，缺「置顶状态」不知道置没置顶。
    no_pin = (project.report_tags_available and project.report_pin_available
              and bool(tags.hot or tags.super_hot) and bool(settings.pin_status.never_pinned))
    known = {"link_dead": statuses if dead_by_status else project.report_tags_available,
             "risk": project.report_tags_available and bool(tags.risk),
             "hot": project.report_tags_available and bool(tags.hot),
             "super_hot": project.report_tags_available and bool(tags.super_hot),
             "pin_lost": project.report_pin_available,
             "no_pin": no_pin, "no_pin_archived": no_pin}
    tests = flag_tests(settings)
    watched = [r for r in project.report_rows or [] if not r.adhoc]
    ids = {key: ([r.record_id for r in watched if tests[key](r)] if known[key] else None)
           for key in FLAG_KEYS}
    pin_blank = (sum(r.platform == "xhs" and not r.pin_status and not (r.past_line and not r.kept)
                     and (tests["hot"](r) or tests["super_hot"](r)) for r in watched)
                 if no_pin else None)
    suspect_known = project.report_tags_available if tags.suspect else statuses
    return {"counts": {key: None if v is None else len(v) for key, v in ids.items()},
            "ids": ids, "dead_by_status": dead_by_status, "pin_blank": pin_blank,
            "suspect": (sum(tags.has_suspect(r.tags) or r.refresh_status == runner.STATUS_SUSPECT
                            for r in watched)
                        if suspect_known else None)}


def snapshot_report(overview: Overview, resolved: dict, settings: Settings,
                    start_ms: int, end_ms: int, as_of_ms: int) -> list[dict]:
    """现有业务表快照的可确认数据。当前状态与本窗口最近检查分开，不回造历史。

    当前负面含在管的归档行和最近临时检查行，与完整待办范围一致；同帖重复行
    去重后采用尚未完成的状态，防止一行的已处理掩盖另一行的未处理。
    """
    if end_ms <= start_ms:
        raise ValueError("日报结束时间必须晚于开始时间")
    states = ("pending", "processing", "resolved")
    sticky = sticky_reasons(settings)
    out = []
    for project in overview.projects:
        available = not project.error and not project.incomplete and project.report_rows is not None
        item = {"table_id": project.table_id, "label": project.label, "source": "current_table",
                "available": available, "as_of_ms": as_of_ms, "historical": False,
                "checked_posts": None, "window_checked_posts": None, "monitoring_posts": None,
                "negative_posts": None, "negative_comments": None,
                "negative_comments_lower_bound": False, "negative_comments_estimated": True,
                # 仍有负面的这批帖子，最近一次检查最早 / 最晚在什么时候。「当前」不是一个
                # 时段，是「最近一次检查的结果」，正文要把这批检查落在哪几天写出来。
                "negative_checked_from_ms": None, "negative_checked_to_ms": None,
                "post_states": dict.fromkeys(states), "comment_states": dict.fromkeys(states),
                "window_negative_posts": None, "window_negative_comments": None,
                "window_negative_comments_lower_bound": False,
                "window_negative_comments_estimated": True,
                "window_post_states": dict.fromkeys(states), "window_comment_states": dict.fromkeys(states),
                "scope": "在管帖子（含不再自动查的老帖）及最近24小时临时检查帖子",
                # 发布满归档天数、在「老帖继续查」名单上、此刻在查的帖子（篇）。
                "kept_posts": len({r.key for r in project.kept
                                   if r.state in (KEEP_ON, KEEP_GONE)}),
                "kept_interval_hours": project.kept_interval_hours,
                "archive_days": project.archive_days,
                # 链接失效、风控中、爆贴、大爆、置顶掉了、爆了没置顶（线内 / 已归档）此刻各几行
                # （report_flags）。
                # flag_ids 是逐行名单，只在服务端用（算「上一期结算后新出现」），
                # present_report 出页面之前拿掉，不进 API 响应。
                "flags": dict.fromkeys(FLAG_KEYS), "flag_ids": None,
                "flags_dead_by_status": not settings.tags.link_dead, "suspect_rows": None,
                # 归档线内的小红书爆贴里置顶状态还空着的行（report_flags 的 pin_blank）。
                "pin_blank_rows": None,
                "error": project.error}
        if not available:
            out.append(item)
            continue
        flags = report_flags(project, settings)
        item.update({"flags": flags["counts"], "flag_ids": flags["ids"],
                     "suspect_rows": flags["suspect"], "pin_blank_rows": flags["pin_blank"]})
        groups: dict[str, list[ReportRow]] = {}
        for row in project.report_rows:
            groups.setdefault(row.post_key or f"row:{row.record_id}", []).append(row)
        item["monitoring_posts"] = sum(
            key.startswith(("xhs:", "douyin:")) and any(not row.adhoc for row in rows)
            for key, rows in groups.items())
        checked = {key for key, rows in groups.items()
                   if any(row.successfully_checked and row.last_checked_ms is not None
                          and start_ms <= row.last_checked_ms < min(end_ms, as_of_ms)
                          for row in rows)}

        def row_state(row: ReportRow) -> str:
            entry = resolved.get(resolution_key(project.table_id, row.record_id))
            todo = TodoRow(record_id=row.record_id, project=project.label, record_url="", link_cell="",
                           reasons=row.reasons, checked_at_ms=row.last_checked_ms,
                           post_key=row.post_key, post_alias=row.post_alias)
            if is_processing(entry, todo):
                return "processing"
            return "resolved" if still_resolved(todo, entry, sticky) else "pending"

        negatives = {}
        for key, rows in groups.items():
            negative_rows = [row for row in rows if row.negative_found]
            if not negative_rows:
                continue
            state = min((row_state(row) for row in negative_rows), key=states.index)
            # 重复行可能有不同关键词配置；没有评论 ID，不将数量相加冒充去重。
            counts = [row.negative_digest_count for row in negative_rows
                      if row.negative_digest_count is not None]
            count = max(counts) if counts else None
            lower = (any(row.negative_count_lower_bound for row in negative_rows)
                     or any(row.negative_digest_count is None for row in negative_rows)
                     or len(negative_rows) > 1)
            checked_at = [row.last_checked_ms for row in negative_rows
                          if row.last_checked_ms is not None]
            negatives[key] = {"state": state, "count": count, "lower": lower,
                              "checked": max(checked_at) if checked_at else None}

        def totals(selected):
            posts = dict.fromkeys(states, 0)
            comments = {}
            for value in selected:
                posts[value["state"]] += 1
            for state in states:
                values = [value for value in selected if value["state"] == state]
                counts = [value["count"] for value in values if value["count"] is not None]
                comments[state] = sum(counts) if counts or not values else None
            counts = [value["count"] for value in selected if value["count"] is not None]
            count = sum(counts) if counts or not selected else None
            return len(selected), count, any(value["lower"] for value in selected), posts, comments

        current = totals(list(negatives.values()))
        # 有一篇的检查时间读不出来，就不报这一批的日期范围——用其余几篇的范围冒充
        # 「这 N 篇最近一次检查都在……」，说的就不是真话。
        checked_at = ([value["checked"] for value in negatives.values()]
                      if all(value["checked"] is not None for value in negatives.values())
                      else [])
        window = totals([value for key, value in negatives.items() if key in checked])
        item.update({"checked_posts": len(checked), "window_checked_posts": len(checked),
                     "negative_posts": current[0], "negative_comments": current[1],
                     "negative_comments_lower_bound": current[2],
                     "post_states": current[3], "comment_states": current[4],
                     "negative_checked_from_ms": min(checked_at) if checked_at else None,
                     "negative_checked_to_ms": max(checked_at) if checked_at else None,
                     "window_negative_posts": window[0], "window_negative_comments": window[1],
                     "window_negative_comments_lower_bound": window[2],
                     "window_post_states": window[3], "window_comment_states": window[4]})
        if not project.report_checked_available:
            item.update({"checked_posts": None, "window_checked_posts": None,
                         "window_negative_posts": None, "window_negative_comments": None,
                         "window_post_states": dict.fromkeys(states),
                         "window_comment_states": dict.fromkeys(states)})
            item["error"] = "缺少最近检查时间或巡查状态，无法确认本期检查数量"
        if not project.report_negative_available:
            item.update({"negative_posts": None, "negative_comments": None,
                         "negative_checked_from_ms": None, "negative_checked_to_ms": None,
                         "post_states": dict.fromkeys(states), "comment_states": dict.fromkeys(states),
                         "window_negative_posts": None, "window_negative_comments": None,
                         "window_post_states": dict.fromkeys(states),
                         "window_comment_states": dict.fromkeys(states)})
            item["error"] = "缺少负面状态，无法确认负面及处置数量"
        out.append(item)
    return out


def trim_resolutions(overview: Overview, resolved: dict) -> dict[str, Optional[list]]:
    """哪些「已解决」记录里的问题已经消掉了。**纯函数。**

    返回 {记录键: 还剩下的问题}，None = 整条可以删（这一行已经不在待办里，
    或者标过的问题一个都不剩）。没变的记录不在返回值里。

    只看读成功的表：读失败或分页残缺的表（ProjectSnapshot.error / incomplete，含只读保留上次完整快照时）
    分不出「问题消了」和「没读全」，一律不动。overview 必须是**没截过**的那份（panel.collect 读回来的），
    截过的话「不在列表里」可能只是被截掉了。
    """
    by_table = {
        p.table_id: p
        for p in overview.projects
        if p.table_id and not p.error and not p.incomplete
    }
    rows_of: dict[str, dict[str, TodoRow]] = {}
    edits: dict[str, Optional[list]] = {}
    for key, entry in resolved.items():
        table_id, _, record_id = key.partition("/")
        project = by_table.get(table_id)
        if project is None or not isinstance(entry, dict):
            continue
        if table_id not in rows_of:
            rows_of[table_id] = {t.record_id: t for t in (*project.todos, *project.adhoc_todos)}
        todo = rows_of[table_id].get(record_id)
        marked = entry.get("reasons") if isinstance(entry.get("reasons"), list) else []
        kept = [r for r in marked if todo is not None and r in todo.reasons]
        if todo is not None and not same_post(entry, todo):
            kept = []
        if kept != marked:
            edits[key] = kept or None
    return edits


# 出页面时每个项目最多列多少条待办（没勾巡查的那几条另算一份）。
MAX_TODOS = 200


def for_display(overview: Overview, resolved: dict, settings: Settings, *,
                max_todos: int = MAX_TODOS) -> Overview:
    """出页面前的最后一步：先按「已解决」收起来，**再**按条数上限截。

    顺序不能反：先截再收，被收起来的行照样占着前 max_todos 格——一次大面积
    事故里运营把前 200 行都点了「已解决」，页面上就一行不剩，却还写着「另有
    N 行没显示」，而那 N 行永远轮不上来。所以面板读表时全留着（build_snapshot
    truncate=False），截断放在这里。截掉的条数照样记下来，页面上照实说。
    """
    shown = apply_resolutions(overview, resolved, settings)
    projects = [replace(p, todos=p.todos[:max_todos],
                        todos_dropped=p.todos_dropped + max(0, len(p.todos) - max_todos),
                        adhoc_todos=p.adhoc_todos[:max_todos],
                        adhoc_dropped=p.adhoc_dropped + max(0, len(p.adhoc_todos) - max_todos))
                for p in shown.projects]
    return replace(shown, projects=projects)


# ---------- 改阈值之前先算给人看 ----------

@dataclass
class TierShift:
    """按新口径，这个项目有多少行的热度档会变。"""

    changed: int = 0
    up: int = 0
    down_blocked: int = 0
    examples: list = field(default_factory=list)

    def describe(self) -> str:
        if not self.changed and not self.down_blocked:
            return "按新口径，这个项目没有行的档位会变。"
        parts = []
        if self.up:
            parts.append(f"{self.up} 行会**升档**（下一轮生效）")
        if self.down_blocked:
            parts.append(
                f"{self.down_blocked} 行按新口径本该**降档，但不会降**"
                "——热度档是棘轮（只升不降），改阈值不回溯")
        return "；".join(parts) + "。"


def preview_cost(records: list[dict], old: Settings, new: Settings, *,
                 keys: Optional[dict] = None, now: Optional[datetime] = None,
                 days: int = 30, kept: Optional[Any] = None,
                 ) -> tuple["rows_mod.Forecast", "rows_mod.Forecast"]:
    """改参数前后，这些行接下来 `days` 天各要花多少（rows.forecast）。**不发请求、不花钱。**

    `kept` 是「老帖继续查」名单（keep.Book）：改前改后都按它标（rows.mark_kept，和 cron、
    面板快照同一个函数），名单上的老帖过了归档线照最后一档算。None = 不按名单算。"""
    now = now or datetime.now(timezone.utc)

    def rows_for(settings: Settings) -> list:
        out = [runner.row_from_record(r, settings, now=now) for r in records]
        if kept is not None:
            for row in out:
                rows_mod.mark_kept(row, kept)
        return out

    before = rows_mod.forecast(rows_for(old), old, now, days=days, keys=keys)
    after = rows_mod.forecast(rows_for(new), new, now, days=days, keys=keys)
    return before, after


def describe_forecast(before: "rows_mod.Forecast", after: "rows_mod.Forecast") -> str:
    """改参数前后，接下来那几天大概花多少钱，一句话。"""
    days = after.days

    def money(f) -> str:
        return f"¥{f.yuan:.2f}（约 ¥{f.per_day:.2f}/天，刷 {f.refreshes} 次）"

    head = (f"按现在还在自动查的 {after.rows} 篇帖子算，未来 {days} 天："
            if after.rows else f"按现在在管的帖子算，未来 {days} 天：")
    if abs(after.yuan - before.yuan) < 0.005 and after.refreshes == before.refreshes:
        text = f"{head}{money(after)}，和现在一样"
    else:
        diff = after.yuan - before.yuan
        text = (f"{head}改之前 {money(before)}，改之后 {money(after)}，"
                f"{'多' if diff > 0 else '少'} ¥{abs(diff):.2f}")
    if after.latest_yuan:
        text += (f"；其中多扫「最新」那一页 ¥{after.latest_yuan:.2f}"
                 f"（{after.latest_rows} 篇评论数超过门槛的小红书帖子）")
    if after.reply_yuan:
        text += (f"；其中展开楼中楼最多 ¥{after.reply_yuan:.2f}"
                 f"（{after.reply_rows} 篇评论数超过 {rows_mod.REPLY_ESTIMATE_OVER} 条的帖子，"
                 "按每次都展开满算；回复不多的评论不展开，实际会少）")
    return text + "。之后新发的帖子另算。"


def preview_tier_shift(records: list[dict], old: Settings, new: Settings,
                       *, now: Optional[datetime] = None,
                       max_examples: int = 5) -> TierShift:
    """改阈值会影响哪些行。**纯函数，不发请求、不花钱**——
    用表里已经有的评论数就能算。

    这是改阈值唯一的真实副作用，所以保存前必须摆出来：热度档是**棘轮
    （只升不降）**的，改完不回溯。调低门槛的行下一轮会升上去；
    调高门槛的行**不会降回来**，于是表里会短暂并存两套口径打出来的标签。
    """
    now = now or datetime.now(timezone.utc)
    shift = TierShift()
    for record in records:
        row = runner.row_from_record(record, old, now=now)
        count = row.previous_comment_count
        if count is None:
            continue
        before = _tier_for(row, count, old, now)
        after = _tier_for(row, count, new, now)
        if before == after:
            continue
        rank_before = old.tags.rank(before or "")
        rank_after = new.tags.rank(after or "")
        if rank_after > rank_before:
            shift.changed += 1
            shift.up += 1
            if len(shift.examples) < max_examples:
                shift.examples.append(
                    f"{row.record_id}：{count} 条评论 {before or '—'} → {after}")
        else:
            # 棘轮：算出来更低也不会真降。摆出来，别让人以为改完就回退了。
            shift.down_blocked += 1
    return shift


def _tier_for(row: rows_mod.Row, count: int, settings: Settings,
              now: datetime) -> Optional[str]:
    """这一行按这套口径落在哪一档。和 analyze 那边同一套**按评论数**的判据。

    评估中的增长判据（满 48 小时后按窗口增长判无水花）要看这一行的基线历史，
    这里不重放：改门槛的预览只回答「按评论数会挪档的有几行」。
    但「无水花保持」要算进来（analyze.held_tier）：格子里已经是无水花、评论数
    还没到这套口径的爆贴门槛，下一轮照旧是无水花——调低评估中门槛不会让它升档，
    预览不能说会。
    """
    t = settings.tags
    if (analyze.held_tier(row.current_tags, settings) == t.flop
            and count < settings.thresholds.tier_hot):
        return t.flop
    tier = settings.thresholds.heat_tier(count, t)
    if tier:
        return tier
    age = row.age_hours(now)
    if age is None:
        return None
    if age < settings.thresholds.flop_hours:
        return settings.tags.observing or None
    return settings.tags.flop or None
