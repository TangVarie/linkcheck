"""编排：读表 → 调接口 → 判定 → 写回。

两条触发路径（手动刷单行 / 定时刷全表）走的是同一个 refresh()，只是传进来的
行不同。判定口径因此永远只有一份——否则必然出现「白天手动刷出爆文，夜里
批量跑完又变回去」这种最伤信任的 bug。

这个文件里有三处专门用来防「写坏表」的设计，改动时请先读懂它们：

1. 两击定罪：第一次取不到内容不判失效，只计数。权威死讯（1008、抖音 filter_list、
   TikHub 小红书空壳经 detail 当场确认的，见 _confirm_gone）一次就判。
2. 全局熔断：一批里失效比例过高就整批作废标签写入。评论、详情两个接口都确认
   没了的（shell_no_note）不算嫌疑，也不被作废，见 _breaker_exempt。
3. 失败不清空：任何失败路径都保留上一次的数据，只更新状态列。
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Callable, Iterable, Optional

from . import analyze, feishu, protocol, providers, shortlink, tags, transport
from . import balance as balance_mod
from . import negatives as negatives_mod
from .config import Budget, Display, Settings
from .rows import (Row, ToolCall, plan_calls, estimate_yuan, id_form,
                   format_resolved_id, mark_kept, share_key, drop_old_post_stamps,
                   gone_check_call, gone_check_needed, gone_check_reserve,
                   hidden_check_needed, hidden_check_reserve, web_detail_requests)
from .rows import post_aliases as rows_post_aliases
from .rows import post_key as rows_post_key
# 状态常量定义在 rows.py（选行也要认它），这里原样再导出，调用方照旧写 runner.STATUS_*。
from .rows import (  # noqa: F401
    STATUS_OK, STATUS_SUSPECT, STATUS_GONE, STATUS_FAILED,
    STATUS_SKIPPED, STATUS_COOLDOWN, STATUS_DEFERRED, STATUS_RIDE_SKIPPED,
)

# 同一个平台连着这么多行都是「退避一次再试仍被限流」，这一轮剩下的行就改成
# 「只问一次」：被限流就直接留给下一轮，不再睡退避、不再重试。限流的行不再盖
# 时间戳之后，每一轮都会重捞它们；上游真在持续限流时，不这样就是每一行先睡一次
# 退避、再白打一次。
# **不整个停掉这个平台**：限流的行时间戳没动，下一轮还排在最前面；要是限流只
# 粘在某几行上（判限流也看报错文字，不只看 HTTP 429），一停就是每一轮都被这
# 几行堵死，后面健康的行永远轮不到。所以剩下的行照样各问一次。
# 中间只要有一行拿到了上游的真回答，就重新数、恢复正常的退避重试。
RATE_LIMIT_ROWS_BEFORE_PAUSE = 3

# 这些状态没有真正打过上游接口，不该参与熔断的失效比例计算。
_NOT_ATTEMPTED = frozenset({STATUS_COOLDOWN, STATUS_SKIPPED, STATUS_DEFERRED,
                            STATUS_RIDE_SKIPPED})


@dataclass
class TagPlan:
    """写回前重算「流量状态」需要的全部材料。

    存在的理由是 lost update：标签是**读-改-写**的（飞书多选没有原子 append），
    而读发生在整轮开始、写发生在整轮结束，中间可能隔着几分钟。运营在这几分钟里
    手工加的「客户已确认」，会被按旧快照算出来的整列值覆盖掉——
    「人工标签永远不动」这个承诺只在没有并发编辑时成立。

    有了它，write_back 可以在真正写之前重读一次现值，用**新鲜的**人工标签
    重做一次 merge（见 _reconcile_tags）。
    """

    field_name: str
    computed: list[str]
    namespace: list[str]
    known_options: Optional[list[str]]
    exclusive: tuple[tuple[str, ...], ...] = ()
    # 读表那一刻的现值，用来判断「这中间有没有人动过」。
    snapshot_tags: list[str] = field(default_factory=list)
    # 永远不摘的机器标签（风控中 / 疑似限流），见 config.Tags.sticky。
    sticky: list[str] = field(default_factory=list)
    # 只有这一列的标签真写进去才该写的列（「限流前评论数」：摘/打疑似限流那一轮）。
    # 标签那一列没写成（重读失败、类型不对），这些列也不写，下一轮整组重来——
    # 否则标签还挂着、恢复的依据却清零了，之后再也摘不掉。
    coupled: list[str] = field(default_factory=list)
    # 在原行重发以后第一次查到新帖：读表时从流量状态里拿掉的旧帖标签（Row.old_post_tags，
    # 旧档位、疑似限流、失效类）。表里其实还挂着，所以 snapshot_tags 是带着它们的原值；
    # 写回前重读到的现值里也先拿掉它们再 merge——不然 merge 会把 sticky 的「疑似限流」留住、
    # 新档位的选项没建时把旧档位当「同类」保回来。空 = 平常的行，照旧。
    retract: list[str] = field(default_factory=list)


@dataclass
class BlueWordPlan:
    """写回前回填蓝词的材料：这一轮扫蓝词（首抓或爆贴/大爆复扫）看到了什么。

    和 TagPlan 同一个理由：「蓝词字段」是人机共用的多选列，飞书多选没有原子
    append，写入是整列覆盖。开跑时读到的现值到收尾时可能已经被运营改过
    （手工补了一个词、删了一个错词），拿旧快照拼出来整列写回去就把那次
    编辑抹掉了。所以真正要写的值在 write_back 里**重读一次现值**再算，
    「蓝词来源」同样接在那一刻的现值后面。

    同时它把「翻『是否截图』」「记来源」和「记新词」绑在一起：只有词真的能落进
    「蓝词字段」（列存在、类型对、重读成功）时才翻那个开关、才在诊断里说
    「已加进」——否则运营会被叫去截一个表里根本没记下来的词。
    """

    field_name: str            # 「蓝词字段」
    shot_field: str            # 「是否截图」
    reason_field: str          # 「诊断信息」：回填成功时追加一句
    new_words: list[str]
    snapshot_words: list[str]  # 开跑时的现值，用来判断「这中间有没有人动过」
    # 「是否截图」要翻成的值；None = 不提醒（见 remind），或选项还没建。
    shot_value: Optional[str] = None
    # 要不要提醒截图：帖子在爆贴（含）以上，而且这一轮评论里看得到蓝词。
    remind: bool = False
    # True = 到爆贴/大爆的那一次复扫：没有新词也要在「蓝词来源」记一行，那就是账。
    # False = 首抓：没有新词（运营这几分钟里自己填了）就什么都不写。
    rescan: bool = False
    stage: str = ""            # 这一轮的档位（诊断里说「到了爆贴」用）
    hot_tier: str = ""         # 从哪一档起提醒截图（诊断里说「还没到爆贴」用）
    sources_field: str = ""    # 「蓝词来源」
    source_lines: dict[str, str] = field(default_factory=dict)  # 新词 → 记进「蓝词来源」的那一行
    rescan_line: str = ""      # 复扫没有新词时记的那一行
    visible: list[str] = field(default_factory=list)  # 这一轮评论里看得到的全部蓝词
    excluded: list[str] = field(default_factory=list)  # 看得到、但被排除词排掉的


@dataclass
class Outcome:
    record_id: str
    status: str
    fields: dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    # 积分只对 SocialDataX 有意义。双通道之后两家单价差 10 倍（抖音），
    # 唯一能跨供应商相加的单位是钱，所以真正的账在 cost_yuan 上。
    credits: int = 0
    cost_yuan: float = 0.0
    # 写回前重算标签的材料；None = 这一行本轮不碰标签列。
    tag_plan: Optional[TagPlan] = None
    # 写回前回填蓝词的材料；None = 这一轮没有新蓝词，三件套一列都不碰。
    blue_word_plan: Optional[BlueWordPlan] = None
    # 这一行失败的错误码（GONE 路径才填）。小样本熔断靠它识别
    # 「所有行都栽在同一个错误上」这种上游漂移形态。
    failure_code: str = ""
    # 上游给的是不是**权威**结论（1008「内容已删除」、xhs detail 返回空列表）。
    # 权威信号不参与小样本熔断：那是有契约的死讯，不是启发式误判，
    # 否则一张只有三行、三条都真被删了的表会永远等不到「已失效」。
    failure_definitive: bool = False
    # 「刷新失败」那一种（取不到内容、又不是确认没了）是哪一类错：transport / rate_limit / unknown…
    # 表级事件按它数（failed_kinds），面板「连着几轮全部刷新失败」那条据此说是连不上还是别的。
    failure_kind: str = ""
    # 同一种失败是哪家、哪个调用回的（protocol.Err.channel / .call）、错误码和原话（去掉 request_id）。
    # 表级事件按它们分组（failed_detail），面板说「TikHub 的小红书评论接口从几点起回 400」。
    failure_channel: str = ""
    failure_call: str = ""
    failure_err_code: str = ""
    failure_said: str = ""
    # 这一行本轮一个回答都没拿到（取不到内容那一支）。状态不一定是「刷新失败」：旧版疑似受限的行
    # 会保住「疑似受限」。面板认「数据通道好了」只认真拿到回答的行（answered_rows），靠它把这种行剔掉。
    no_answer: bool = False
    # 上一轮诊断是「数据通道看不到」（_still_blind）。熔断把这一行的失效判定作废、改写诊断时
    # 要接着说（_void_gone_writes）：作废了就等于这一轮可见性没回答。
    blind_before: bool = False
    # 这一行是哪个平台的（xhs / douyin）。面板认「这个平台好了」只认这个平台自己拿到的回答。
    platform: str = ""
    # 真正写进「最近检查时间」的那个时刻（UTC）。None = 这一行本轮不推进时间戳
    # （顺延、冷却、熔断作废）。日志逐行打印的就是它——日志和表对得上，
    # 全靠这里和 fields[last_updated] 是同一个值。
    checked_at: Optional[datetime] = None
    # 结论是拿同一篇内容另一行本轮的上游回答判的（FetchShare）：熔断样本里不重复算。
    shared: bool = False
    # 真正拿到评论页的一次观测，由调用方补 table_id 后写入持久留痕表。
    # 失败/跳过/只有 detail 数字的空壳没有扫描事件。
    scan_event: Optional[dict[str, Any]] = None
    # 跟写的列 → 它跟着的那一列。写回时被跟的列被挡下（表里没有 / 类型写不进），
    # 跟着它的列也不写：「评论数观测时间」不能给一个没写进去的评论数盖上新时间。
    follows: dict[str, str] = field(default_factory=dict)
    # 这一轮记了第 1 次「疑似受限」（或维持疑似受限）：2026-12-10 起巡查状态保持「正常」、
    # 标签落到「流量状态=疑似受限」，熔断与复查判断认它（不再只看 status == STATUS_SUSPECT）。
    suspect: bool = False
    # 产出这一行有效观测结果的供应商（如 tikhub / socialdatax），供按供应商账户独立统计 kept_items。
    provider: str = ""


def _ensure_provider_bucket(
    store: dict[str, dict[str, int]],
    provider: str,
) -> Optional[dict[str, int]]:
    key = str(provider or "").strip().lower()
    if not key:
        return None
    bucket = store.get(key)
    if bucket is None:
        bucket = {
            "attempts": 0,
            "reserved_calls": 0,
            "reserved_minor_yuan": 0,
            "explicit_free_calls": 0,
            "explicit_free_minor_yuan": 0,
            "unknown_pending_calls": 0,
            "unknown_pending_minor_yuan": 0,
            "confirmed_calls": 0,
            "confirmed_spend_minor_yuan": 0,
        }
        store[key] = bucket
    return bucket


def _merge_provider_buckets(
    dst: dict[str, dict[str, int]],
    src: dict[str, dict[str, int]],
) -> None:
    for prov, counts in src.items():
        bucket = _ensure_provider_bucket(dst, prov)
        if bucket is not None:
            for k, v in counts.items():
                bucket[k] = bucket.get(k, 0) + int(v)


@dataclass
class RunReport:
    outcomes: list[Outcome] = field(default_factory=list)
    aborted_reason: str = ""
    # 真正的故障（Key 失效、积分耗尽）才置 True。
    # 「有几行没跑完，留给下一轮」也会填 aborted_reason，但那是正常运行——
    # 两者必须分开，否则定时任务会把正常的分批执行当成失败反复重启。
    fatal: bool = False
    breaker_tripped: bool = False
    # 熔断判定用的样本（真正打过上游的行数 / 其中判了失效或嫌疑的行数），
    # 在单表熔断作废**之前**记录。跨表熔断要把各表样本加总重算比例，
    # 作废会把 GONE/SUSPECT 改成 FAILED，事后从 outcomes 里就数不出来了。
    breaker_attempted: int = 0
    breaker_gone: int = 0
    # 评论、详情两个接口都确认没了的行（shell_no_note）：算进 breaker_attempted，
    # 不算进 breaker_gone，也不被作废。单独记一个数，日志里看得出熔断为什么没熔。
    breaker_confirmed: int = 0
    # 判了失效/嫌疑、**且信号是启发式（非权威）**的行各自栽在哪个错误码上。
    # 小样本熔断看的是「是不是全都栽在同一个码上」——那是上游漂移，
    # 不是内容真没了。权威死讯（1008 等）不进这张表，见 Outcome.failure_definitive。
    breaker_soft_codes: dict[str, int] = field(default_factory=dict)
    # 熔断是按哪份样本判的：空 = 这张表自己的；"cross" = 各表合计（apply_cross_run_breaker）。
    # 巡检留痕的 run_end 带着它，日报那一句才写得出「几个项目一起取不到触发的」。
    breaker_scope: str = ""
    points_balance: Optional[int] = None
    # 本轮实际用过的供应商，以及降级次数——写进日志，免得「怎么突然贵/便宜了」查不出来。
    used_providers: dict[str, int] = field(default_factory=dict)
    failovers: int = 0
    # 本轮判定为不可用的平台（COR-004）：{平台: 原因}。
    # 一个平台的通道全倒不该让另一个平台的健康行也停摆。
    dead_platforms: dict[str, str] = field(default_factory=dict)
    # 本轮因为 Key 失效 / 余额不足停掉的通道：{通道: "[quota/402] 原话"}（见 Disabled）。
    # 跨表共享的那一份，所以后面的表也带着第一张表撞到的原因。
    disabled_channels: dict[str, str] = field(default_factory=dict)
    # 预算触顶的原因（SUP-001）。非空 = 还有行没轮到，但它们完全没被写过。
    budget_stopped: str = ""
    # 上游限流（退避一次再试仍是 429、手里没有数据、没花钱）而顺延的行数。这些行一个字
    # 都没写：「最近检查时间」「排队刷新」原样，下一轮重捞（见 refresh 里
    # 「二连限流」那一段）。
    rate_limited_rows: int = 0
    # 抖音短链展开（免费的那一步）：成功换到 aweme_id 的条数 / 展不开的条数。
    # 写进日志是为了让「抖音这轮怎么还在走 SocialDataX」有处可查：
    # 失败数一高，多半是短链落地页形态变了，该去看 shortlink.py 的正则。
    short_links_expanded: int = 0
    short_links_failed: int = 0
    # 同篇共享：本轮有几行直接拿了同一篇内容另一行的结果、没另花钱。
    shared_rows: int = 0
    # 「发出去了、没拿到回答」又按可能收费保留记账的请求数（见 runner._call_once）。
    unanswered: int = 0
    # 本轮因为「收了钱、回的东西认不出来」连续够数而停掉的那一步：（通道, 平台, 用途），
    # 只停这一种调用，同平台别的接口照旧（见 ContractWatch）。
    contract_trips: list = field(default_factory=list)
    # —— 费用与覆盖分类账（Task F：分开尝试、预留、明确免单、结果未知待核、确认实扣、有效入库与币种）——
    _ledger_tracked: bool = False
    _vendor_attempts: int = 0
    _reserved_calls: int = 0
    _reserved_minor_yuan: int = 0
    _explicit_free_calls: int = 0
    _explicit_free_minor_yuan: int = 0
    _unknown_pending_calls: int = 0
    _unknown_pending_minor_yuan: int = 0
    _confirmed_calls: int = 0
    _confirmed_spend_minor_yuan: int = 0
    _by_provider: dict[str, dict[str, int]] = field(default_factory=dict)

    @property
    def credits(self) -> int:
        return sum(o.credits for o in self.outcomes)

    @property
    def cost_yuan(self) -> float:
        return _from_minor_yuan(sum(_to_minor_yuan(o.cost_yuan) for o in self.outcomes))

    @property
    def unfinished_rows(self) -> int:
        return sum(1 for o in self.outcomes if o.status == STATUS_DEFERRED)

    @property
    def currency(self) -> str:
        return balance_mod.CURRENCY_CNY

    @property
    def attempts(self) -> int:
        if self._ledger_tracked:
            return self._vendor_attempts
        return sum(1 for o in self.outcomes if o.cost_yuan > 0 or o.status not in _NOT_ATTEMPTED)

    @property
    def reserved(self) -> float:
        return _from_minor_yuan(self._reserved_minor_yuan)

    @property
    def explicit_free(self) -> int:
        return self._explicit_free_calls

    @property
    def explicit_free_amount(self) -> float:
        return _from_minor_yuan(self._explicit_free_minor_yuan)

    @property
    def unknown_pending_calls(self) -> int:
        return self._unknown_pending_calls if self._ledger_tracked else self.unanswered

    @property
    def unknown_pending(self) -> float:
        return _from_minor_yuan(self._unknown_pending_minor_yuan)

    @property
    def confirmed_calls(self) -> int:
        if self._ledger_tracked:
            return self._confirmed_calls
        return sum(1 for o in self.outcomes if o.cost_yuan > 0)

    @property
    def confirmed_spend(self) -> float:
        if self._ledger_tracked:
            return _from_minor_yuan(self._confirmed_spend_minor_yuan)
        return self.cost_yuan

    @property
    def kept_items(self) -> int:
        """本轮产生有效巡查观测的去重条目数（同篇共享行不重复计，失败/免单/顺延/熔断作废行均为 0）。"""
        return sum(
            1 for o in self.outcomes
            if o.status in ANSWERED_STATUSES and not o.no_answer and not o.shared
        )

    def _outcome_provider(self, outcome: Outcome) -> str:
        if outcome.provider:
            return outcome.provider.strip().lower()
        return providers.SOCIALDATAX if outcome.credits > 0 else providers.TIKHUB

    def _kept_items_for(self, provider: Optional[str] = None) -> int:
        if not provider:
            return self.kept_items
        target = provider.strip().lower()
        return sum(
            1 for o in self.outcomes
            if o.status in ANSWERED_STATUSES
            and not o.no_answer
            and not o.shared
            and self._outcome_provider(o) == target
        )

    def _known_providers(self) -> set[str]:
        seen = {str(k).strip().lower() for k in self._by_provider if str(k).strip()}
        seen.update(str(k).strip().lower() for k in self.used_providers if str(k).strip())
        if not self._ledger_tracked:
            for o in self.outcomes:
                if o.cost_yuan > 0 or o.credits > 0 or (
                    o.status in ANSWERED_STATUSES and not o.no_answer and not o.shared
                ):
                    sdx_minor = _to_minor_yuan(o.credits * balance_mod.YUAN_PER_POINT)
                    if o.credits > 0:
                        seen.add(providers.SOCIALDATAX)
                    if _to_minor_yuan(o.cost_yuan) > sdx_minor or o.credits <= 0:
                        seen.add(self._outcome_provider(o))
        return seen

    def cost_ledger(self, *, provider: Optional[str] = None) -> dict[str, Any]:
        """导出本轮巡查的标准化费用与覆盖分类账（CNY，不含任何凭据；指定 provider 时严格只计该供应商账户）。"""
        if provider is not None:
            target = str(provider).strip().lower()
            if not target:
                raise ValueError("provider must not be empty when specified")
            if self._ledger_tracked:
                b = self._by_provider.get(target) or {}
                return balance_mod.build_spend_ledger(
                    attempts=b.get("attempts", 0),
                    reserved_minor=b.get("reserved_minor_yuan", 0),
                    reserved_calls=b.get("reserved_calls", 0),
                    explicit_free=b.get("explicit_free_calls", 0),
                    explicit_free_minor=b.get("explicit_free_minor_yuan", 0),
                    unknown_pending_minor=b.get("unknown_pending_minor_yuan", 0),
                    unknown_pending_calls=b.get("unknown_pending_calls", 0),
                    confirmed_spend_minor=b.get("confirmed_spend_minor_yuan", 0),
                    confirmed_calls=b.get("confirmed_calls", 0),
                    kept_items=self._kept_items_for(target),
                    currency=self.currency,
                    service="linkcheck.patrol",
                    provider=target,
                ).to_dict()
            # 兼容手工构造未走 refresh() 的 RunReport：按积分（SocialDataX 1 积分 = ¥0.01）与其余金额拆分供应商
            attempts = 0
            conf_calls = 0
            conf_minor = 0
            for o in self.outcomes:
                total_minor = _to_minor_yuan(o.cost_yuan)
                sdx_minor = min(total_minor, _to_minor_yuan(o.credits * balance_mod.YUAN_PER_POINT))
                th_minor = max(0, total_minor - sdx_minor)
                if target == providers.SOCIALDATAX:
                    if sdx_minor > 0 or (o.credits > 0 and o.status not in _NOT_ATTEMPTED):
                        attempts += 1
                    if sdx_minor > 0:
                        conf_calls += 1
                        conf_minor += sdx_minor
                elif target == providers.TIKHUB:
                    if th_minor > 0 or (o.credits <= 0 and o.status not in _NOT_ATTEMPTED and self._outcome_provider(o) == target):
                        attempts += 1
                    if th_minor > 0:
                        conf_calls += 1
                        conf_minor += th_minor
                elif self._outcome_provider(o) == target and o.status not in _NOT_ATTEMPTED:
                    attempts += 1
            return balance_mod.build_spend_ledger(
                attempts=attempts,
                confirmed_spend_minor=conf_minor,
                confirmed_calls=conf_calls,
                kept_items=self._kept_items_for(target),
                currency=self.currency,
                service="linkcheck.patrol",
                provider=target,
            ).to_dict()

        conf_minor = (
            self._confirmed_spend_minor_yuan
            if self._ledger_tracked
            else sum(_to_minor_yuan(o.cost_yuan) for o in self.outcomes)
        )
        known = sorted(self._known_providers())
        single_prov = known[0] if len(known) == 1 else ""
        out = balance_mod.build_spend_ledger(
            attempts=self.attempts,
            reserved_minor=self._reserved_minor_yuan,
            reserved_calls=self._reserved_calls,
            explicit_free=self.explicit_free,
            explicit_free_minor=self._explicit_free_minor_yuan,
            unknown_pending_minor=self._unknown_pending_minor_yuan,
            unknown_pending_calls=self.unknown_pending_calls,
            confirmed_spend_minor=conf_minor,
            confirmed_calls=self.confirmed_calls,
            kept_items=self.kept_items,
            currency=self.currency,
            service="linkcheck.patrol",
            provider=single_prov,
        ).to_dict()
        if known:
            out["by_provider"] = {p: self.cost_ledger(provider=p) for p in known}
        return out

    def reconcile_balance(
        self,
        *,
        provider: str = providers.TIKHUB,
        account_currency: Optional[str] = None,
        balance_delta_usd: Optional[float] = None,
        balance_before_usd: Optional[float] = None,
        balance_after_usd: Optional[float] = None,
        usd_to_cny: Optional[float] = None,
        peer_ledgers: Iterable[Any] = (),
        shared_account: bool = True,
    ) -> dict[str, Any]:
        """将本轮指定供应商（默认 TikHub）的巡查分类账与该供应商账户余额差对账，绝不混入其他供应商花费。"""
        prov = str(provider or providers.TIKHUB).strip().lower()
        acct_cur = (
            account_currency
            if account_currency is not None
            else (balance_mod.CURRENCY_CNY if prov == providers.SOCIALDATAX else balance_mod.CURRENCY_USD)
        )
        rate = providers.usd_to_cny() if usd_to_cny is None else float(usd_to_cny)
        return balance_mod.reconcile_shared_balance(
            balance_delta=balance_delta_usd,
            balance_before=balance_before_usd,
            balance_after=balance_after_usd,
            local_ledger=self.cost_ledger(provider=prov),
            peer_ledgers=peer_ledgers,
            account_currency=acct_cur,
            usd_to_cny=rate,
            shared_account=shared_account,
            provider=prov,
        )

    def counts(self) -> dict[str, int]:
        tally: dict[str, int] = {}
        for outcome in self.outcomes:
            tally[outcome.status] = tally.get(outcome.status, 0) + 1
        return tally

    def checked_span(self, display: Display, *, skip: Iterable[str] = ()) -> str:
        """本轮真正盖上「最近检查时间」的时间跨度，按显示时区渲染。

        写在「已写回 N 行」那一行后面，是为了让日志和表能**直接对上**：
        表里那一格显示的是什么，这里就打印什么。跨度而不是单个时刻，
        是因为几百行的一轮会跨好几分钟，而每一行盖的是自己的那个时刻。

        skip 传入**没写进去**的行（batch_update 逐行失败的那些，比如读表之后
        记录被删了）。算错了方向就白改了：报一个表里根本不存在的时刻，
        正是这次要修的「日志和表对不上」本身。同理，「最近检查时间」整列被
        挡下来时（列没建、类型建错）调用方根本不该问这个跨度——一行都没盖上。
        """
        skipped = set(skip)
        stamps = sorted(o.checked_at for o in self.outcomes
                        if o.checked_at and o.record_id not in skipped)
        if not stamps:
            return ""
        if stamps[0] == stamps[-1]:
            return display.stamp(stamps[0])
        return (f"{display.stamp(stamps[0])} ~ "
                f"{display.clock(stamps[-1])}")

    def summary(self) -> str:
        parts = [f"{k} {v}" for k, v in sorted(self.counts().items())]
        line = f"处理 {len(self.outcomes)} 行（{'，'.join(parts) or '无'}），"
        line += f"花费 ≈ ¥{self.cost_yuan:.2f}"
        if self.used_providers:
            via = "、".join(f"{k} {v} 次" for k, v in sorted(self.used_providers.items()))
            line += f"（{via}）"
        if self.explicit_free:
            line += f"，明确免单 {self.explicit_free} 次（实扣 ¥0.00，不计节省）"
        if self.failovers:
            line += f"，其中 {self.failovers} 次是主通道失败后降级完成的"
        if self.points_balance is not None:
            line += f"，SocialDataX 余额 {self.points_balance} 积分 ≈ ¥{self.points_balance / 100:.2f}"
        if self.breaker_tripped:
            line += ("\n🛑 已熔断：本批失效比例异常偏高，流量状态写入已作废；"
                     "这批行已记 1 次失败，等待期过后复查一次，再取不到即判失效")
        if self.budget_stopped:
            line += f"\n💰 预算触顶：{self.budget_stopped}"
        if self.rate_limited_rows:
            line += (f"\n🚦 上游限流：{self.rate_limited_rows} 行被限流（退避重试后仍是），没有写回"
                     "（「最近检查时间」和「排队刷新」的勾都没动），下一轮重捞")
        if self.short_links_expanded or self.short_links_failed:
            line += (f"\n🔗 抖音短链展开：成功 {self.short_links_expanded}，"
                     f"失败 {self.short_links_failed}（失败的行按原链接走备胎）")
        if self.shared_rows:
            line += (f"\n♻ 同篇共享：{self.shared_rows} 行和表里另一行是同一篇内容，"
                     "直接用了那一行本轮的结果，没另花钱")
        if self.unanswered:
            line += (f"\n⏳ {self.unanswered} 次请求发出去后没拿到回答（超时/断开），"
                     f"结果未知（待核 ¥{self.unknown_pending:.2f}），预算按可能收费保留；"
                     f"确认实扣 ¥{self.confirmed_spend:.2f}")
        for name, platform, purpose in self.contract_trips:
            if purpose == providers.DETAIL_WEB:
                line += (f"\n🧯 {name} 的 {platform} 网页详情接口连续返回认不出的响应（照样扣费），"
                         "本轮剩下的行主接口没查成就直接走备胎、不再试它——多半是上游改版，"
                         "查一下 providers.py")
                continue
            # 只停了这一种调用（ContractWatch）：同平台别的接口照旧走这家，别写成整个平台。
            step = CONTRACT_STEPS.get(purpose, purpose)
            line += (f"\n🧯 {name} 在 {platform} 的{step}接口上连续返回认不出的响应（照样扣费），"
                     f"本轮剩下的 {platform} 行{step}直接走备胎，别的接口不跟着停"
                     "——多半是上游改版，查一下 providers.py")
        for platform, reason in sorted(self.dead_platforms.items()):
            line += f"\n⚠ {platform} 平台本轮无可用通道：{reason[:150]}"
        if self.aborted_reason:
            line += f"\n⚠ 提前中止：{self.aborted_reason}"
        return line


# 运行摘要里契约看门狗那一行怎么称呼被停的那一步（RunReport.summary）。没登记的用途照写原名。
CONTRACT_STEPS = {"comments": "评论", "detail": "详情", providers.REPLIES: "楼中楼",
                  providers.SEARCH: "搜索"}


class Disabled(set):
    """本轮停用的通道（整家写名字；契约看门狗只停一个平台上的一种调用，写
    `providers.scoped(名字, 平台, 用途)`，见 ContractWatch），
    外加**为什么停的**：`why = {名字: protocol.Err}`，只记 Key 失效 / 余额不足那种整家停用的。

    2026-12-11：TikHub 余额不足，第一张表还写着「[quota/402] 余额不足」，后面几张表因为这一家
    已经停了，只剩一句「[auth/no_channel] key 没配，或本轮全部失效」——面板和日志都分不出是钱的事
    还是 Key 的事，也就不知道该充值还是该开备用通道。记下第一次的原话，后面原样沿用。
    普通 `set` 照样能传进来（只是不记原因）。"""

    def __init__(self, *names):
        super().__init__(*names)
        self.why: dict = {}


def _switch_off(disabled: set, name: str, result: protocol.Err) -> None:
    """这一家本轮别再用了，顺手记下第一次是为什么（见 Disabled）。"""
    disabled.add(name)
    why = getattr(disabled, "why", None)
    if isinstance(why, dict):
        why.setdefault(name, result)


def _earlier_cause(disabled: set, channels: Any, platform: str,
                   keys: dict) -> Optional[protocol.Err]:
    """这个平台配着 Key 的通道里，本轮因为 Key / 余额停掉的那一家的原话（按通道顺序取第一家）。"""
    why = getattr(disabled, "why", None)
    if not why:
        return None
    for name in channels.for_platform(platform):
        if keys.get(name) and name in why:
            return why[name]
    return None


def failed_kinds(report: "RunReport") -> dict:
    """这张表「刷新失败」的行按错误类别数：{"transport": 12, "unknown": 1}。"""
    kinds: dict = {}
    for outcome in report.outcomes:
        if outcome.failure_kind:
            kinds[outcome.failure_kind] = kinds.get(outcome.failure_kind, 0) + 1
    return kinds


def failed_detail(report: "RunReport") -> list:
    """同上，再细一层：按（平台、哪家、哪个调用、类别、错误码）分组，每组带一句原话。

    [{"platform": "xhs", "channel": "tikhub", "call": "xhs/comments", "kind": "transport",
      "code": "400", "rows": 12, "said": "请求失败，请重试……本次请求不会被扣费。"}]

    面板那条「连着几轮全部刷新失败」靠它说清是哪一家哪个接口、对方原话是什么，
    并且按平台各算各的（小红书全挂、抖音照常时，抖音的行不该把小红书那条提示冲掉）。
    """
    groups: dict = {}
    for o in report.outcomes:
        if not o.failure_kind:
            continue
        key = (o.platform, o.failure_channel, o.failure_call, o.failure_kind, o.failure_err_code)
        group = groups.get(key)
        if group is None:
            group = groups[key] = {
                "platform": o.platform, "channel": o.failure_channel, "call": o.failure_call,
                "kind": o.failure_kind, "code": o.failure_err_code, "rows": 0,
                "said": o.failure_said}
        group["rows"] += 1
    return sorted(groups.values(), key=lambda g: -g["rows"])


# 拿到了回答才会落成的几种状态。冷却跳过、留待下一轮、跳过、同篇未刷到、刷新失败都不算。
ANSWERED_STATUSES = frozenset({STATUS_OK, STATUS_SUSPECT, STATUS_GONE})


def answered_rows(report: "RunReport") -> int:
    """这张表本轮真问到数据通道、拿到回答的行数（面板据此认「通道好了」，channels.run_trouble）。"""
    return sum(answered_by_platform(report).values())


def answered_by_platform(report: "RunReport") -> dict:
    """同上，按平台分开：{"xhs": 3}。小红书卡住了，抖音刷成了几行不算小红书好了。"""
    by: dict = {}
    for o in report.outcomes:
        if o.status in ANSWERED_STATUSES and not o.no_answer:
            by[o.platform] = by.get(o.platform, 0) + 1
    return by


def disabled_reasons(disabled: Optional[set]) -> dict:
    """`{通道: "[quota/402] 原话（request_id=…）"}`：写进表级事件，面板据此说清是哪一家、什么原因。"""
    why = getattr(disabled, "why", None) or {}
    return {name: str(err) for name, err in sorted(why.items())}


class _Abort(Exception):
    """这个**平台**必须停下（它的通道全部 key 失效 / 积分耗尽）。

    刻意是平台级而不是整批级：xhs 只配了一个已失效的 TikHub、douyin 配了
    健康的 SocialDataX 时，整批级中止会让抖音那些本来能跑完的行全部顺延，
    一个平台的配置故障拖停另一个平台。

    带上这一行已经花掉的钱：中止的行也可能已经产生过成功（并计费）的调用，
    丢掉这笔账就会少报成本。
    """

    def __init__(self, reason: str, platform: str = "", credits: int = 0, yuan: float = 0.0):
        self.reason = reason
        self.platform = platform
        self.credits = credits
        self.yuan = yuan
        super().__init__(reason)


# 内部定点货币单位：1 元 = 10^9 纳元（精确覆盖 ¥0.072、¥0.0072 及汇率/折扣小数，彻底消除浮点累加漂移）。
_YUAN_SCALE = 1_000_000_000


def _to_minor_yuan(value: Any, *, is_charge: bool = False) -> int:
    """把金额（元）换算成精确的整数纳元。

    * `is_charge=True`：对任何 > 0 的极小正收费至少计 1 纳元，绝不把正单价四舍五入成免费；
    * 先按 12 位十进制有效小数消去 IEEE-754 双精度乘法噪声（如 `0.01 * 7.2 = 0.07200000000000001`），
      再用 Decimal 定点量化，保证 `3 * 0.072 == 0.216`、`693 * 0.072 == 49.896` 严格整数相等。
    """
    if value is None:
        return 0
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int) and not isinstance(value, bool):
        return max(0, value * _YUAN_SCALE)
    else:
        num = float(value)
        if num != num or num <= 0.0:  # NaN 或非正数
            return 0
        if num == float("inf"):
            raise ValueError("金额不能为无穷大")
        dec = Decimal(f"{num:.12f}")
    if dec <= 0:
        return 0
    units = int((dec * _YUAN_SCALE).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if is_charge and units == 0:
        return 1
    return units


def _from_minor_yuan(minor: int) -> float:
    return 0.0 if minor <= 0 else minor / _YUAN_SCALE


def _format_cap_yuan(cap: float) -> str:
    safe = max(0.0, float(cap))
    if abs(round(safe, 2) - safe) < 1e-6:
        return f"{safe:.2f}"
    return f"{safe:.3f}"


COMMENT_EXTRA_STORE_KEY = "comments.extra_pages.monthly"
_BEIJING_TZ = timezone(timedelta(hours=8))


class _CapReached(Exception):
    """登记表那本账：这一页记不下（本月额度用完）。在 `update_json` 的 change 里抛，
    让它不写那一行就退出；只在 `CommentExtraBudget.reserve` 里面用，不往外漏。"""


class CommentExtraTicket:
    """评论多翻页（W-66）按北京时间自然月硬上限的预留凭证（整数纳元定点运算，幂等确认/退还）。"""

    __slots__ = ("_budget", "month", "minor_yuan", "_done")

    def __init__(self, budget: "CommentExtraBudget", month: str, minor_yuan: int):
        self._budget = budget
        self.month = month
        self.minor_yuan = minor_yuan
        self._done = False

    def commit(self) -> None:
        if not self._done:
            self._done = True

    def refund(self) -> bool:
        if self._done:
            return False
        self._done = True
        return self._budget._refund(self.month, self.minor_yuan)


class CommentExtraBudget:
    """评论多翻页的北京时间自然月预算账本（W-66）。

    * 默认 `cap_yuan <= 0` 时失败关闭（`reserve` 恒返回 `None`），一页都不多翻；
    * 全程使用 `_YUAN_SCALE = 10^9` 纳元整数定点累加，避免浮点漂移；
    * 先预留并落盘（配置了 `state_path` 或 `settings_store` 时），再允许发起网络请求；
      若落盘失败则当场回滚内存预留并返回 `None`（失败关闭，不发无账请求）；
    * 仅当请求本地未发出或供应商明确免单时才 `refund`，超时 / 结果未知一律按已扣费保留；
    * `reserve` 返回 `None` 时，`last_error` 分清两种：空串 = 本月额度用完；非空 = 账本没读写成
      （只记异常类名）。按线程记，同时翻页的几行互不串。登记表那条路只接飞书 / IO / 值错误，
      TypeError 这类编程错误照常抛出，不再被吞成「已达本月预算上限」；
    * 登记表那条路额度不够时不写那一行（`update_json` 每次都把整张「面板设置」重读一遍再写）；
      本轮第一次因额度拒绝后记下这个月已用多少，同月再要、加上也超的直接拒，不再读写飞书。
      本轮自己退了钱就把这条记忆清掉。
    """

    # 登记表「面板设置」那本账读写失败时会抛的：飞书报错、网络 / 文件、值太长或坏 JSON。
    _STORE_ERRORS = (feishu.FeishuError, OSError, ValueError)

    def __init__(
        self,
        cap_yuan: float,
        *,
        state_path: str = "",
        settings_store: Any = None,
    ):
        self.cap_yuan = max(0.0, float(cap_yuan or 0.0))
        self.cap_minor = _to_minor_yuan(self.cap_yuan, is_charge=False)
        self.state_path = str(state_path or "").strip()
        self.settings_store = settings_store
        self._lock = threading.Lock()
        self._months_minor: dict[str, int] = {}
        self._loaded = False
        self._why = threading.local()
        # 登记表那条路本轮见过的「这个月已经记不下了」：(月份, 那时已用的纳元)。
        self._full: Optional[tuple[str, int]] = None

    @property
    def last_error(self) -> str:
        """这个线程上一次 `reserve` 为什么没给票：空串 = 额度用完（或给了票），非空 = 账本没读写成。"""
        return getattr(self._why, "text", "")

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        settings_store: Any = None,
        default_state_path: str = "",
    ) -> "CommentExtraBudget":
        path = settings.comment_extra_state_path or default_state_path
        return cls(
            settings.comment_extra_monthly_cap_yuan,
            state_path=path,
            settings_store=settings_store if not path else None,
        )

    @staticmethod
    def beijing_month(now: Optional[datetime] = None) -> str:
        moment = now or datetime.now(timezone.utc)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(_BEIJING_TZ).strftime("%Y-%m")

    def _parse_months(self, payload: Any) -> dict[str, int]:
        if not isinstance(payload, dict):
            return {}
        raw = payload.get("months_minor")
        if not isinstance(raw, dict):
            return {}
        out: dict[str, int] = {}
        for k, v in raw.items():
            if isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                out[k] = v
        return out

    def _load_locked(self) -> None:
        if self._loaded:
            return
        if self.state_path:
            p = Path(self.state_path)
            if p.exists():
                data = json.loads(p.read_text(encoding="utf-8"))
                self._months_minor = self._parse_months(data)
        elif self.settings_store is not None:
            raw = self.settings_store.read_one(COMMENT_EXTRA_STORE_KEY)
            if raw:
                self._months_minor = self._parse_months(json.loads(raw))
        self._loaded = True

    def _persist_file_locked(self) -> None:
        p = Path(self.state_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(p.parent, 0o700)
        except OSError:
            pass
        keep = dict(sorted(self._months_minor.items())[-12:])
        content = json.dumps({"v": 1, "months_minor": keep}, ensure_ascii=False, separators=(",", ":"))
        fd, tmp_name = tempfile.mkstemp(prefix=".comment_extra_", dir=str(p.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
                fh.flush()
            os.replace(tmp_name, p)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def reserve(self, yuan: float, *, now: Optional[datetime] = None) -> Optional[CommentExtraTicket]:
        self._why.text = ""
        if self.cap_minor <= 0:
            return None
        need_minor = _to_minor_yuan(yuan, is_charge=yuan > 0)
        if need_minor <= 0:
            return CommentExtraTicket(self, self.beijing_month(now), 0)
        month = self.beijing_month(now)
        with self._lock:
            if self.settings_store is not None and not self.state_path:
                full = self._full
                if full is not None and full[0] == month and full[1] + need_minor > self.cap_minor:
                    # 本轮已经看到这个月用满了：不再为了拒一次去整表读、空写一遍。
                    return None
                seen_used = 0

                def _change(current: Any) -> Any:
                    nonlocal seen_used
                    months = self._parse_months(current)
                    used = months.get(month, 0)
                    if used + need_minor > self.cap_minor:
                        seen_used = used
                        raise _CapReached()       # 不写：change 抛出时 update_json 不落表
                    months[month] = used + need_minor
                    keep = dict(sorted(months.items())[-12:])
                    self._months_minor = dict(keep)
                    self._loaded = True
                    return {"v": 1, "months_minor": keep}

                try:
                    # 第三个参数（没有这个键 / 坏了时的初值）不能省：SettingsStore.update_json 没给它默认值，
                    # 以前省了，TypeError 被吞成「已达本月预算上限」，开了也一页都不翻。
                    self.settings_store.update_json(COMMENT_EXTRA_STORE_KEY, _change, {})
                except _CapReached:
                    self._full = (month, seen_used)
                    return None
                except self._STORE_ERRORS as exc:
                    self._why.text = type(exc).__name__
                    return None
                return CommentExtraTicket(self, month, need_minor)

            try:
                self._load_locked()
            except Exception as exc:  # noqa: BLE001
                self._why.text = type(exc).__name__
                return None
            used = self._months_minor.get(month, 0)
            if used + need_minor > self.cap_minor:
                return None
            self._months_minor[month] = used + need_minor
            if self.state_path:
                try:
                    self._persist_file_locked()
                except Exception as exc:  # noqa: BLE001
                    self._months_minor[month] = used
                    self._why.text = type(exc).__name__
                    return None
            return CommentExtraTicket(self, month, need_minor)

    def _refund(self, month: str, minor_yuan: int) -> bool:
        if minor_yuan <= 0:
            return True
        with self._lock:
            if self.settings_store is not None and not self.state_path:
                # 退了钱，本轮记下的「这个月满了」就不作数了（退没退成都清：宁可多读一次）。
                self._full = None

                def _change(current: Any) -> Any:
                    months = self._parse_months(current)
                    months[month] = max(0, months.get(month, 0) - minor_yuan)
                    keep = dict(sorted(months.items())[-12:])
                    self._months_minor = dict(keep)
                    return {"v": 1, "months_minor": keep}

                try:
                    self.settings_store.update_json(COMMENT_EXTRA_STORE_KEY, _change, {})
                    return True
                except self._STORE_ERRORS:
                    return False

            self._months_minor[month] = max(0, self._months_minor.get(month, 0) - minor_yuan)
            if self.state_path:
                try:
                    self._persist_file_locked()
                except Exception:  # noqa: BLE001
                    return False
            return True

    def spent_yuan(self, *, now: Optional[datetime] = None) -> float:
        month = self.beijing_month(now)
        with self._lock:
            try:
                self._load_locked()
            except Exception:  # noqa: BLE001
                return 0.0
            return _from_minor_yuan(self._months_minor.get(month, 0))


class AttemptTicket:
    """单次出站尝试的原子预留凭证（绑定唯一 token_id，锁保护幂等状态转换）。

    生命周期仅允许从 `"reserved"` 单向迁移一次：
    * `commit(in_doubt=False)`：请求已发出且确认计费（或 `in_doubt=True` 结果未知按可能收费保留），次数与金额永久入账；
    * `release_free()`：请求已发出但确认免单（429、供应商明确免单声明等），保留 1 次调用、退还金额；
    * `abort_unsent()`：在真正进入底层套接字发送前本地取消，次数与金额一并退还。
    重复调用任何释放或确认方法均为线程安全的空操作，绝不发生双释放或双扣费。
    """

    __slots__ = ("_budget", "_row", "token_id", "calls", "minor_yuan", "provider", "_state", "_in_doubt")

    def __init__(
        self,
        budget: "RunBudget",
        token_id: int,
        calls: int,
        minor_yuan: int,
        row: Optional["RowReservation"] = None,
        provider: str = "",
    ):
        self._budget = budget
        self._row = row
        self.token_id = token_id
        self.calls = calls
        self.minor_yuan = minor_yuan
        self.provider = str(provider or "").strip().lower()
        self._state = "reserved"
        self._in_doubt = False

    @property
    def state(self) -> str:
        return self._state

    @property
    def in_doubt(self) -> bool:
        return self._in_doubt

    @property
    def yuan(self) -> float:
        return _from_minor_yuan(self.minor_yuan)

    @property
    def active(self) -> bool:
        return self._state == "reserved"

    def commit(self, *, in_doubt: bool = False) -> bool:
        return self._budget._finish_ticket(self, "committed", in_doubt=in_doubt)

    def release_free(self) -> bool:
        return self._budget._finish_ticket(self, "waived")

    def abort_unsent(self) -> bool:
        return self._budget._finish_ticket(self, "aborted")

    def release(self, *, sent: bool = True) -> bool:
        return self.release_free() if sent else self.abort_unsent()


class RowReservation:
    """单行运行的预留池：首次已预留的额度不重复扣减，重试/补充页/详情/降级超出时向总预算原子追加。"""

    def __init__(self, budget: "RunBudget", row_id: int, pool_calls: int, pool_minor_yuan: int):
        self._budget = budget
        self.row_id = row_id
        self.pool_calls = pool_calls
        self.pool_minor_yuan = pool_minor_yuan
        self.active_calls = 0
        self.active_minor_yuan = 0
        self.committed_calls = 0
        self.committed_minor_yuan = 0
        self.confirmed_calls = 0
        self.confirmed_minor_yuan = 0
        self.unknown_calls = 0
        self.unknown_minor_yuan = 0
        self.waived_calls = 0
        self.waived_minor_yuan = 0
        self.by_provider: dict[str, dict[str, int]] = {}
        self.active = True
        self._tickets: list[AttemptTicket] = []

    @property
    def vendor_attempts(self) -> int:
        return self.confirmed_calls + self.unknown_calls + self.waived_calls + self.active_calls

    @property
    def committed_yuan(self) -> float:
        return _from_minor_yuan(self.committed_minor_yuan)

    @property
    def confirmed_yuan(self) -> float:
        return _from_minor_yuan(self.confirmed_minor_yuan)

    @property
    def unknown_yuan(self) -> float:
        return _from_minor_yuan(self.unknown_minor_yuan)

    @property
    def waived_yuan(self) -> float:
        return _from_minor_yuan(self.waived_minor_yuan)

    @property
    def reserved_yuan(self) -> float:
        return _from_minor_yuan(self.pool_minor_yuan + self.active_minor_yuan)

    def reserve_attempt(
        self,
        calls: int = 1,
        yuan: float = 0.0,
        *,
        record_stop: bool = True,
        provider: str = "",
    ) -> Optional[AttemptTicket]:
        return self._budget._reserve_attempt(
            calls=calls, yuan=yuan, row=self, record_stop=record_stop, provider=provider)

    def can_afford_attempt(self, calls: int = 1, yuan: float = 0.0) -> bool:
        return self._budget._can_possibly_afford(calls=calls, yuan=yuan, row=self)

    def top_up(self, more_calls: int, more_yuan: float, *, record_stop: bool = False) -> bool:
        return self._budget._top_up_row(self, more_calls, more_yuan, record_stop=record_stop)

    def record_free_calls(self, count: int) -> None:
        if count > 0:
            self._budget._record_free_calls(self, count)

    def close(self) -> None:
        self._budget._close_row(self)

    def __enter__(self) -> "RowReservation":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


class RunBudget:
    """一次运行的硬预算，**每次可能收费的出站请求发送之前**原子预留（SUP-001 / Task D & F）。

    「预留」而不是「事后统计」是关键：等花完再统计，钱已经花出去了。
    1. 每一行开跑前先按悲观口径预留行额度池，首次计划内的请求直接消费行内预留，绝不重复扣减；
    2. 每一次可能收费的出站尝试（含首次请求、传输层超时重试、429 退避重试、最新评论页、楼中楼、
       详情、网页详情兜底、备用通道降级）在真正发往网络前都必须获取独立的 `AttemptTicket`；
    3. 只有确认免单（本地未发出、供应商明确免单声明、429/4xx 等未进计费层的响应）才释放金额预留，
       `in_doubt=True` / 超时 / 结果未知一律按可能收费保留并单独记入 `unknown_pending`（待核）；
    4. 内部金额全程使用整数纳元（`_YUAN_SCALE = 10^9`）定点运算，消除浮点累加漂移。

    注意：本类是**单进程单轮运行**的内存预算闸门；多进程/跨服务共享同一供应商账户余额时，
    全账户硬限需由持久化租约/账本协调，单轮 `RunBudget` 不能冒充跨进程全账户硬限。
    """

    def __init__(
        self,
        budget: Budget,
        *,
        strict_zero: bool = False,
        available_yuan: Optional[float] = None,
        available_calls: Optional[int] = None,
        available_records: Optional[int] = None,
    ):
        self._budget = budget
        self._strict_zero = bool(strict_zero)
        self._available_yuan = available_yuan
        self._available_calls = available_calls
        self._available_records = available_records
        self._lock = threading.Lock()
        self.records = 0
        self._calls = 0
        self._minor_yuan = 0
        self._in_flight_calls = 0
        self._in_flight_minor_yuan = 0
        self._ticket_in_flight_calls = 0
        self._ticket_in_flight_minor_yuan = 0
        self._confirmed_calls = 0
        self._confirmed_minor_yuan = 0
        self._unknown_calls = 0
        self._unknown_minor_yuan = 0
        self._released_minor_yuan = 0
        self._waived_minor_yuan = 0
        self._free_waived_calls = 0
        self._by_provider: dict[str, dict[str, int]] = {}
        self._next_token_id = 0
        self._next_row_id = 0
        self._active_rows: dict[int, RowReservation] = {}
        self.stopped_reason = ""

    @property
    def limits(self) -> Budget:
        return self._budget

    @property
    def calls(self) -> int:
        return self._calls

    @calls.setter
    def calls(self, value: int) -> None:
        self._calls = max(0, int(value))

    @property
    def yuan(self) -> float:
        return _from_minor_yuan(self._minor_yuan)

    @yuan.setter
    def yuan(self, value: float) -> None:
        self._minor_yuan = _to_minor_yuan(value)

    @property
    def minor_yuan(self) -> int:
        return self._minor_yuan

    @property
    def reserved_minor_yuan(self) -> int:
        return max(0, self._in_flight_minor_yuan)

    @property
    def reserved_yuan(self) -> float:
        return _from_minor_yuan(self.reserved_minor_yuan)

    @property
    def charged_minor_yuan(self) -> int:
        return max(0, self._minor_yuan - self.reserved_minor_yuan)

    @property
    def charged_yuan(self) -> float:
        return _from_minor_yuan(self.charged_minor_yuan)

    @property
    def confirmed_spend_yuan(self) -> float:
        return _from_minor_yuan(self._confirmed_minor_yuan)

    @property
    def unknown_pending_yuan(self) -> float:
        return _from_minor_yuan(self._unknown_minor_yuan)

    @property
    def released_minor_yuan(self) -> int:
        return self._released_minor_yuan

    @property
    def released_yuan(self) -> float:
        return _from_minor_yuan(self._released_minor_yuan)

    @property
    def free_waived_calls(self) -> int:
        return self._free_waived_calls

    def _records_cap(self) -> Optional[int]:
        b = self._budget
        caps: list[int] = []
        if b.max_records_per_run != 0:
            caps.append(max(0, int(b.max_records_per_run)))
        if self._available_records is not None:
            caps.append(max(0, int(self._available_records)))
        return min(caps) if caps else None

    def _calls_cap(self) -> Optional[int]:
        b = self._budget
        caps: list[int] = []
        if b.max_calls_per_run != 0:
            caps.append(max(0, int(b.max_calls_per_run)))
        if self._available_calls is not None:
            caps.append(max(0, int(self._available_calls)))
        return min(caps) if caps else None

    def _yuan_cap_minor(self) -> tuple[Optional[int], float]:
        b = self._budget
        caps: list[tuple[int, float]] = []
        if b.max_yuan_per_run != 0 or self._strict_zero:
            raw = max(0.0, float(b.max_yuan_per_run))
            caps.append((_to_minor_yuan(raw, is_charge=False), raw))
        if self._available_yuan is not None:
            raw_avail = max(0.0, float(self._available_yuan))
            caps.append((_to_minor_yuan(raw_avail, is_charge=False), raw_avail))
        if not caps:
            return None, 0.0
        return min(caps, key=lambda item: item[0])

    @property
    def remaining_records(self) -> Optional[int]:
        with self._lock:
            cap = self._records_cap()
            return None if cap is None else max(0, cap - self.records)

    @property
    def remaining_calls(self) -> Optional[int]:
        with self._lock:
            cap = self._calls_cap()
            return None if cap is None else max(0, cap - self._calls)

    @property
    def remaining_yuan(self) -> Optional[float]:
        with self._lock:
            cap_minor, _ = self._yuan_cap_minor()
            return None if cap_minor is None else _from_minor_yuan(max(0, cap_minor - self._minor_yuan))

    def cost_ledger(self, *, kept_items: int = 0, provider: Optional[str] = None) -> dict[str, Any]:
        """导出预算分类账：分开 attempts、reserved、explicit_free、unknown_pending、confirmed_spend、kept_items、currency。"""
        with self._lock:
            if provider is not None:
                target = str(provider).strip().lower()
                b = self._by_provider.get(target) or {}
                return balance_mod.build_spend_ledger(
                    attempts=b.get("attempts", 0),
                    reserved_minor=b.get("reserved_minor_yuan", 0),
                    reserved_calls=b.get("reserved_calls", 0),
                    explicit_free=b.get("explicit_free_calls", 0),
                    explicit_free_minor=b.get("explicit_free_minor_yuan", 0),
                    unknown_pending_minor=b.get("unknown_pending_minor_yuan", 0),
                    unknown_pending_calls=b.get("unknown_pending_calls", 0),
                    confirmed_spend_minor=b.get("confirmed_spend_minor_yuan", 0),
                    confirmed_calls=b.get("confirmed_calls", 0),
                    kept_items=max(0, int(kept_items)),
                    currency=balance_mod.CURRENCY_CNY,
                    service="linkcheck.patrol",
                    provider=target,
                ).to_dict()
            in_flight_minor = max(0, self._in_flight_minor_yuan)
            attempts = (
                self._confirmed_calls
                + self._unknown_calls
                + self._free_waived_calls
                + max(0, self._ticket_in_flight_calls)
            )
            return balance_mod.build_spend_ledger(
                attempts=attempts,
                reserved_minor=in_flight_minor,
                reserved_calls=max(0, self._in_flight_calls),
                explicit_free=self._free_waived_calls,
                explicit_free_minor=self._waived_minor_yuan,
                unknown_pending_minor=self._unknown_minor_yuan,
                unknown_pending_calls=self._unknown_calls,
                confirmed_spend_minor=self._confirmed_minor_yuan,
                confirmed_calls=self._confirmed_calls,
                kept_items=max(0, int(kept_items)),
                currency=balance_mod.CURRENCY_CNY,
                service="linkcheck.patrol",
            ).to_dict()

    def snapshot(self) -> dict[str, Any]:
        """线程安全的对账快照：停止原因、调用数、在途预留、实扣、未知待核与已释放免单额。"""
        with self._lock:
            rec_cap = self._records_cap()
            call_cap = self._calls_cap()
            yuan_cap_minor, _ = self._yuan_cap_minor()
            in_flight_minor = max(0, self._in_flight_minor_yuan)
            charged_minor = max(0, self._minor_yuan - in_flight_minor)
            return {
                "stopped_reason": self.stopped_reason,
                "records": self.records,
                "calls": self._calls,
                "yuan": _from_minor_yuan(self._minor_yuan),
                "reserved_calls": max(0, self._in_flight_calls),
                "reserved_yuan": _from_minor_yuan(in_flight_minor),
                "charged_yuan": _from_minor_yuan(charged_minor),
                "confirmed_calls": self._confirmed_calls,
                "confirmed_spend_yuan": _from_minor_yuan(self._confirmed_minor_yuan),
                "unknown_pending_calls": self._unknown_calls,
                "unknown_pending_yuan": _from_minor_yuan(self._unknown_minor_yuan),
                "released_yuan": _from_minor_yuan(self._released_minor_yuan),
                "free_waived_calls": self._free_waived_calls,
                "currency": balance_mod.CURRENCY_CNY,
                "remaining_records": None if rec_cap is None else max(0, rec_cap - self.records),
                "remaining_calls": None if call_cap is None else max(0, call_cap - self._calls),
                "remaining_yuan": (
                    None if yuan_cap_minor is None
                    else _from_minor_yuan(max(0, yuan_cap_minor - self._minor_yuan))
                ),
            }

    def _check_and_add_locked(
        self,
        add_records: int,
        add_calls: int,
        add_minor: int,
        *,
        record_stop: bool,
    ) -> bool:
        rec_cap = self._records_cap()
        if rec_cap is not None and add_records > 0 and self.records + add_records > rec_cap:
            if record_stop:
                self.stopped_reason = f"已达本轮行数上限 {rec_cap} 行，剩余行留给下一轮"
            return False
        call_cap = self._calls_cap()
        if call_cap is not None and add_calls > 0 and self._calls + add_calls > call_cap:
            if record_stop:
                self.stopped_reason = f"已达本轮调用次数上限 {call_cap} 次，剩余行留给下一轮"
            return False
        yuan_cap_minor, yuan_cap_display = self._yuan_cap_minor()
        if yuan_cap_minor is not None and (
            (add_minor > 0 and self._minor_yuan + add_minor > yuan_cap_minor)
            or (yuan_cap_minor == 0 and add_records > 0 and self._strict_zero)
        ):
            if record_stop:
                self.stopped_reason = (
                    f"已达本轮金额上限 ¥{_format_cap_yuan(yuan_cap_display)}，剩余行留给下一轮"
                )
            return False
        self.records += add_records
        self._calls += add_calls
        self._minor_yuan += add_minor
        return True

    def reserve(self, calls: int, yuan: float) -> bool:
        """给一行预留额度。返回 False = 预算不够，这一行不该跑。"""
        need_calls = max(0, int(calls))
        need_minor = _to_minor_yuan(yuan, is_charge=yuan > 0)
        with self._lock:
            return self._check_and_add_locked(1, need_calls, need_minor, record_stop=True)

    def reserve_more(self, calls: int, yuan: float, *, record_stop: bool = False) -> bool:
        """给**已经在跑**的那一行追加额度（不占行数名额）。返回 False = 不够，别发。"""
        need_calls = max(0, int(calls))
        need_minor = _to_minor_yuan(yuan, is_charge=yuan > 0)
        with self._lock:
            return self._check_and_add_locked(0, need_calls, need_minor, record_stop=record_stop)

    def reserve_row(self, calls: int, yuan: float) -> Optional[RowReservation]:
        """为一行建立隔离的预留池（占 1 行名额 + 悲观调用/金额预留），供每次出站尝试领票。"""
        pool_calls = max(0, int(calls))
        pool_minor = _to_minor_yuan(yuan, is_charge=yuan > 0)
        with self._lock:
            if not self._check_and_add_locked(1, pool_calls, pool_minor, record_stop=True):
                return None
            self._next_row_id += 1
            row = RowReservation(self, self._next_row_id, pool_calls, pool_minor)
            self._active_rows[row.row_id] = row
            self._in_flight_calls += pool_calls
            self._in_flight_minor_yuan += pool_minor
            return row

    def reserve_attempt(
        self,
        calls: int = 1,
        yuan: float = 0.0,
        *,
        record_stop: bool = True,
        provider: str = "",
    ) -> Optional[AttemptTicket]:
        """在出站发送前直接原子预留单次尝试（无行预留池时亦可独立使用）。"""
        return self._reserve_attempt(
            calls=calls, yuan=yuan, row=None, record_stop=record_stop, provider=provider)

    def _reserve_attempt(
        self,
        *,
        calls: int,
        yuan: float,
        row: Optional[RowReservation],
        record_stop: bool,
        provider: str = "",
    ) -> Optional[AttemptTicket]:
        need_calls = max(0, int(calls))
        need_minor = _to_minor_yuan(yuan, is_charge=yuan > 0)
        prov_key = str(provider or "").strip().lower()
        with self._lock:
            if row is not None and row.active:
                from_pool_calls = min(need_calls, row.pool_calls)
                from_pool_minor = min(need_minor, row.pool_minor_yuan)
            else:
                from_pool_calls = 0
                from_pool_minor = 0
            extra_calls = need_calls - from_pool_calls
            extra_minor = need_minor - from_pool_minor
            if (extra_calls > 0 or extra_minor > 0) and not self._check_and_add_locked(
                0, extra_calls, extra_minor, record_stop=record_stop
            ):
                return None
            if row is not None and row.active:
                row.pool_calls -= from_pool_calls
                row.pool_minor_yuan -= from_pool_minor
                row.active_calls += need_calls
                row.active_minor_yuan += need_minor
            self._in_flight_calls += extra_calls
            self._in_flight_minor_yuan += extra_minor
            self._ticket_in_flight_calls += need_calls
            self._ticket_in_flight_minor_yuan += need_minor
            for target_store in (
                (self._by_provider, row.by_provider) if row is not None else (self._by_provider,)
            ):
                b = _ensure_provider_bucket(target_store, prov_key)
                if b is not None:
                    b["attempts"] += need_calls
                    b["reserved_calls"] += need_calls
                    b["reserved_minor_yuan"] += need_minor
            self._next_token_id += 1
            ticket = AttemptTicket(
                self, self._next_token_id, need_calls, need_minor, row=row, provider=prov_key
            )
            if row is not None:
                row._tickets.append(ticket)
            return ticket

    def _can_possibly_afford(
        self,
        *,
        calls: int,
        yuan: float,
        row: Optional[RowReservation],
    ) -> bool:
        """快速判断下一次重试是否仍有可能放行（计入其他并行行尚未花掉的可退还余量）。"""
        need_calls = max(0, int(calls))
        need_minor = _to_minor_yuan(yuan, is_charge=yuan > 0)
        with self._lock:
            other_pool_calls = sum(
                r.pool_calls for r in self._active_rows.values() if r is not row
            )
            other_pool_minor = sum(
                r.pool_minor_yuan for r in self._active_rows.values() if r is not row
            )
            own_pool_calls = row.pool_calls if (row is not None and row.active) else 0
            own_pool_minor = row.pool_minor_yuan if (row is not None and row.active) else 0
            extra_calls = max(0, need_calls - own_pool_calls)
            extra_minor = max(0, need_minor - own_pool_minor)
            call_cap = self._calls_cap()
            if call_cap is not None and extra_calls > 0:
                if (self._calls - other_pool_calls) + extra_calls > call_cap:
                    return False
            yuan_cap_minor, _ = self._yuan_cap_minor()
            if yuan_cap_minor is not None and extra_minor > 0:
                if (self._minor_yuan - other_pool_minor) + extra_minor > yuan_cap_minor:
                    return False
            return True

    def _top_up_row(
        self,
        row: RowReservation,
        more_calls: int,
        more_yuan: float,
        *,
        record_stop: bool,
    ) -> bool:
        need_calls = max(0, int(more_calls))
        need_minor = _to_minor_yuan(more_yuan, is_charge=more_yuan > 0)
        with self._lock:
            if not row.active:
                return False
            extra_calls = max(0, need_calls - row.pool_calls)
            extra_minor = max(0, need_minor - row.pool_minor_yuan)
            if (extra_calls > 0 or extra_minor > 0) and not self._check_and_add_locked(
                0, extra_calls, extra_minor, record_stop=record_stop
            ):
                return False
            row.pool_calls += extra_calls
            row.pool_minor_yuan += extra_minor
            self._in_flight_calls += extra_calls
            self._in_flight_minor_yuan += extra_minor
            return True

    def _record_free_calls(self, row: RowReservation, count: int) -> None:
        add = max(0, int(count))
        if not add:
            return
        with self._lock:
            if row.active:
                from_pool = min(add, row.pool_calls)
                extra = add - from_pool
                row.pool_calls -= from_pool
                row.committed_calls += add
                self._calls += extra
                self._in_flight_calls = max(0, self._in_flight_calls - from_pool)
            else:
                row.committed_calls += add
                self._calls += add

    def _finish_ticket(
        self,
        ticket: AttemptTicket,
        target_state: str,
        *,
        in_doubt: bool = False,
    ) -> bool:
        with self._lock:
            if ticket._state != "reserved":
                return False
            ticket._state = target_state
            ticket._in_doubt = bool(in_doubt) if target_state == "committed" else False
            row = ticket._row
            self._in_flight_calls = max(0, self._in_flight_calls - ticket.calls)
            self._in_flight_minor_yuan = max(0, self._in_flight_minor_yuan - ticket.minor_yuan)
            self._ticket_in_flight_calls = max(0, self._ticket_in_flight_calls - ticket.calls)
            self._ticket_in_flight_minor_yuan = max(
                0, self._ticket_in_flight_minor_yuan - ticket.minor_yuan)
            if row is not None:
                row.active_calls = max(0, row.active_calls - ticket.calls)
                row.active_minor_yuan = max(0, row.active_minor_yuan - ticket.minor_yuan)
            prov_stores = (
                (self._by_provider, row.by_provider) if row is not None else (self._by_provider,)
            )
            for target_store in prov_stores:
                b = _ensure_provider_bucket(target_store, ticket.provider)
                if b is not None:
                    b["reserved_calls"] = max(0, b["reserved_calls"] - ticket.calls)
                    b["reserved_minor_yuan"] = max(0, b["reserved_minor_yuan"] - ticket.minor_yuan)

            if target_state == "committed":
                if in_doubt:
                    self._unknown_calls += ticket.calls
                    self._unknown_minor_yuan += ticket.minor_yuan
                else:
                    self._confirmed_calls += ticket.calls
                    self._confirmed_minor_yuan += ticket.minor_yuan
                for target_store in prov_stores:
                    b = _ensure_provider_bucket(target_store, ticket.provider)
                    if b is not None:
                        if in_doubt:
                            b["unknown_pending_calls"] += ticket.calls
                            b["unknown_pending_minor_yuan"] += ticket.minor_yuan
                        else:
                            b["confirmed_calls"] += ticket.calls
                            b["confirmed_spend_minor_yuan"] += ticket.minor_yuan
                if row is not None:
                    row.committed_calls += ticket.calls
                    row.committed_minor_yuan += ticket.minor_yuan
                    if in_doubt:
                        row.unknown_calls += ticket.calls
                        row.unknown_minor_yuan += ticket.minor_yuan
                    else:
                        row.confirmed_calls += ticket.calls
                        row.confirmed_minor_yuan += ticket.minor_yuan
                return True

            if target_state == "waived":
                # 请求已发出但确认免单：次数入账，金额退回（若行仍活跃先回行池供同行的重试/降级复用，行收尾统一退回总账）。
                self._free_waived_calls += ticket.calls
                self._released_minor_yuan += ticket.minor_yuan
                self._waived_minor_yuan += ticket.minor_yuan
                for target_store in prov_stores:
                    b = _ensure_provider_bucket(target_store, ticket.provider)
                    if b is not None:
                        b["explicit_free_calls"] += ticket.calls
                        b["explicit_free_minor_yuan"] += ticket.minor_yuan
                if row is not None:
                    row.committed_calls += ticket.calls
                    row.waived_calls += ticket.calls
                    row.waived_minor_yuan += ticket.minor_yuan
                    if row.active:
                        row.pool_minor_yuan += ticket.minor_yuan
                        self._in_flight_minor_yuan += ticket.minor_yuan
                    else:
                        self._minor_yuan = max(0, self._minor_yuan - ticket.minor_yuan)
                else:
                    self._minor_yuan = max(0, self._minor_yuan - ticket.minor_yuan)
                return True

            if target_state == "aborted":
                # 未进入底层发送前本地放弃：次数与金额一并退回。
                self._released_minor_yuan += ticket.minor_yuan
                for target_store in prov_stores:
                    b = _ensure_provider_bucket(target_store, ticket.provider)
                    if b is not None:
                        b["attempts"] = max(0, b["attempts"] - ticket.calls)
                if row is not None and row.active:
                    row.pool_calls += ticket.calls
                    row.pool_minor_yuan += ticket.minor_yuan
                    self._in_flight_calls += ticket.calls
                    self._in_flight_minor_yuan += ticket.minor_yuan
                else:
                    self._calls = max(0, self._calls - ticket.calls)
                    self._minor_yuan = max(0, self._minor_yuan - ticket.minor_yuan)
                return True

            return False

    def _close_row(self, row: RowReservation) -> None:
        with self._lock:
            if not row.active:
                return
            # 若行因未捕获异常/中断退出且仍有在途未确认的预留票据，按「结果未知按可能收费保留」转入待核。
            for ticket in row._tickets:
                if ticket._state == "reserved":
                    ticket._state = "committed"
                    ticket._in_doubt = True
                    self._in_flight_calls = max(0, self._in_flight_calls - ticket.calls)
                    self._in_flight_minor_yuan = max(
                        0, self._in_flight_minor_yuan - ticket.minor_yuan)
                    self._ticket_in_flight_calls = max(
                        0, self._ticket_in_flight_calls - ticket.calls)
                    self._ticket_in_flight_minor_yuan = max(
                        0, self._ticket_in_flight_minor_yuan - ticket.minor_yuan)
                    row.active_calls = max(0, row.active_calls - ticket.calls)
                    row.active_minor_yuan = max(0, row.active_minor_yuan - ticket.minor_yuan)
                    row.committed_calls += ticket.calls
                    row.committed_minor_yuan += ticket.minor_yuan
                    row.unknown_calls += ticket.calls
                    row.unknown_minor_yuan += ticket.minor_yuan
                    self._unknown_calls += ticket.calls
                    self._unknown_minor_yuan += ticket.minor_yuan
                    for target_store in (self._by_provider, row.by_provider):
                        b = _ensure_provider_bucket(target_store, ticket.provider)
                        if b is not None:
                            b["reserved_calls"] = max(0, b["reserved_calls"] - ticket.calls)
                            b["reserved_minor_yuan"] = max(
                                0, b["reserved_minor_yuan"] - ticket.minor_yuan
                            )
                            b["unknown_pending_calls"] += ticket.calls
                            b["unknown_pending_minor_yuan"] += ticket.minor_yuan
            unused_calls = row.pool_calls
            unused_minor = row.pool_minor_yuan
            row.pool_calls = 0
            row.pool_minor_yuan = 0
            row.active = False
            self._active_rows.pop(row.row_id, None)
            self._calls = max(0, self._calls - unused_calls)
            self._minor_yuan = max(0, self._minor_yuan - unused_minor)
            self._in_flight_calls = max(0, self._in_flight_calls - unused_calls)
            self._in_flight_minor_yuan = max(0, self._in_flight_minor_yuan - unused_minor)

    def release_record(self) -> None:
        """把一行占的行数名额还回去：这一行被上游限流或预算挡在首请求前、什么都没拿到也没花钱，
        留给了下一轮。不还的话，排在最前面的几行持续被限流时会每一轮都占满
        行数上限，后面健康的行永远轮不到。"""
        with self._lock:
            if self.records > 0:
                self.records -= 1

    def settle(self, reserved_yuan: float, actual_yuan: float,
               reserved_calls: int, actual_calls: int) -> None:
        """兼容按行汇总校正的老调用方（内部按定点整数纳元计算差额）。"""
        act_minor = _to_minor_yuan(max(0.0, actual_yuan), is_charge=actual_yuan > 0)
        res_minor = _to_minor_yuan(max(0.0, reserved_yuan), is_charge=reserved_yuan > 0)
        with self._lock:
            self._minor_yuan = max(0, self._minor_yuan + act_minor - res_minor)
            self._calls = max(0, self._calls + max(0, int(actual_calls)) - max(0, int(reserved_calls)))


def _ms_to_utc(ms: Optional[int]) -> Optional[datetime]:
    if ms is None:
        return None
    try:
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _looks_alive(snapshot: Optional[analyze.Snapshot]) -> bool:
    """这一轮有没有拿到「这篇内容还活着」的**强**证据——非零互动数。

    只用于内部抗拒矛盾死讯（见下面 GONE 分支）：评论接口刚拿回非零互动数，
    detail 却说笔记不存在，那是上游自相矛盾，这时候才有资格不信 detail。
    「已确认存活」复选框走的是更宽松的 _measured_this_round，不用这个。
    """
    if snapshot is None:
        return False
    # hidden_comment_count：评论接口说有、只是别人看不到的那几条——实时评论数
    # 按 0 记，但它们照样证明这篇内容活着。
    return (bool(snapshot.comments) or bool(snapshot.comment_count)
            or bool(snapshot.hidden_comment_count)
            or bool(snapshot.like_count) or bool(snapshot.collect_count))


def _measured_this_round(snapshot: Optional[analyze.Snapshot]) -> bool:
    """这一轮有没有真的量到至少一个数字——哪怕量到的是 0。

    区分「量到了、就是 0」和「压根没量到」：评论数/点赞数/收藏数任一
    不是 None（哪怕是 0）都算量到了——这本身就证明这篇内容这一轮被
    成功巡查到，不需要数字非零才算存活。压根没量到的是评论页空壳
    （items 为空且 comment_count 是 None）又赶上 detail 兜底也失败的
    轮次：这一轮对存亡什么信息都没拿到，不该拿它去盖章。
    """
    if snapshot is None:
        return False
    return (bool(snapshot.comments)
            or snapshot.comment_count is not None
            or snapshot.like_count is not None
            or snapshot.collect_count is not None)


@dataclass
class _Spend:
    """这一次「取数」总共花掉了什么。跨供应商唯一能相加的单位是钱。

    是累加而不是覆盖：一次降级会真的产生两笔调用，其中失败的那笔也可能已经扣了钱。
    只记成功的那笔，账面就会比账单少，而少报成本的监控系统没有任何价值。
    """

    credits: int = 0
    minor_yuan: int = 0
    provider: str = ""
    producing_provider: str = ""
    tally: dict[str, int] = field(default_factory=dict)
    # 实际发出去的供应商 HTTP 请求数（含传输层重试和降级到备胎的那几次）。
    # 预算的调用闸门按它记账，而不是按「计划里有几个调用」。
    requests: int = 0
    # 「发出去了、没拿到回答」又按可能收费保留记账的次数（见 _call_once）。
    unanswered: int = 0
    unknown_minor_yuan: int = 0
    confirmed_calls: int = 0
    confirmed_minor_yuan: int = 0
    explicit_free_calls: int = 0
    explicit_free_minor_yuan: int = 0
    by_provider: dict[str, dict[str, int]] = field(default_factory=dict)

    @property
    def yuan(self) -> float:
        return _from_minor_yuan(self.minor_yuan)

    def record_provider(
        self,
        provider_name: str,
        *,
        attempts: int,
        confirmed_calls: int,
        confirmed_minor: int,
        unknown_calls: int,
        unknown_minor: int,
        free_calls: int,
        free_minor: int,
    ) -> None:
        b = _ensure_provider_bucket(self.by_provider, provider_name)
        if b is None:
            return
        b["attempts"] += max(0, int(attempts))
        b["confirmed_calls"] += max(0, int(confirmed_calls))
        b["confirmed_spend_minor_yuan"] += max(0, int(confirmed_minor))
        b["unknown_pending_calls"] += max(0, int(unknown_calls))
        b["unknown_pending_minor_yuan"] += max(0, int(unknown_minor))
        b["explicit_free_calls"] += max(0, int(free_calls))
        b["explicit_free_minor_yuan"] += max(0, int(free_minor))


@dataclass
class _Fetched:
    """一行取数的全部结果。以前是个六元组，多了「同篇共享」之后字段太多，
    位置传参迟早传错一个。"""

    snapshot: Optional[analyze.Snapshot] = None
    error: Optional[protocol.Err] = None
    credits: int = 0
    minor_yuan: int = 0
    failovers: int = 0
    requests: int = 0
    vendor_attempts: int = 0
    unanswered: int = 0
    unknown_minor_yuan: int = 0
    confirmed_calls: int = 0
    confirmed_minor_yuan: int = 0
    explicit_free_calls: int = 0
    explicit_free_minor_yuan: int = 0
    producing_provider: str = ""
    by_provider: dict[str, dict[str, int]] = field(default_factory=dict)
    # 这一轮现场展开短链得到的 aweme_id，以及它对应的那条链接——要记进「作品ID」，
    # 下一轮就不用再展开。
    expanded_id: str = ""
    expanded_url: str = ""
    # 结果是同一篇内容的另一行这一轮刚取到的：这一行一分钱没花。
    shared: bool = False
    # 取这份结果花过钱（抄给同篇行的那一份 yuan 是 0，靠这一格知道原主花过）。
    # 「二连限流不写回」只对一分钱没花的结果成立，见 refresh 里那一段。
    billed: bool = False

    @property
    def yuan(self) -> float:
        return _from_minor_yuan(self.minor_yuan)

    def for_sibling(self) -> "_Fetched":
        """给同篇另一行的那一份：数据照抄，**钱和请求数一律是 0**——
        钱已经记在第一行头上了，再记一遍账面就比账单多。快照深拷贝：
        判定逐行做，谁也不该改到别人的那一份。"""
        return _Fetched(snapshot=copy.deepcopy(self.snapshot), error=self.error,
                        producing_provider=self.producing_provider,
                        expanded_id=self.expanded_id, expanded_url=self.expanded_url,
                        shared=True,
                        billed=bool(self.billed or self.minor_yuan or self.credits))


class _ShareEntry:
    __slots__ = ("done", "started", "state", "value", "abort")

    def __init__(self, *, started: bool = False):
        self.done = threading.Event()
        # 认领它的那一行已经真的开始取数了（不只是派发前登记了名字）。
        self.started = started
        # pending → ok / abandoned（认领的那一行没去取：冷却、预算、截止……）
        #         / failed（取的时候抛了异常）/ aborted（平台倒了）
        self.state = "pending"
        self.value: Optional[_Fetched] = None
        self.abort: Optional["_Abort"] = None


class FetchShare:
    """一轮之内，同一篇内容只付一次钱。

    同一篇笔记出现在好几行里并不少见（换了个表头重贴、复查表里又登记一遍）。
    以前每一行各刷各的，两行就是两份钱，买回来的是同一份评论页。现在同一个
    调用指纹（rows.share_key）只有一行去取，其余的行拿一份结果去做**自己的**
    判定——每行的关键词、上次评论数、现有标签都不一样，判定照旧逐行做，
    共享的只是「上游这一刻回了什么」。

    **谁去取，派发之前就定好了**（refresh 按顺序 claim）：线程池里谁先跑到
    不重要，同指纹的第一行就是取数的那一行，后面的行（重复登记的、搭车的）
    一律等它。以前是「谁先跑到谁取」，两行同时在飞的时候后一行看不到前一行、
    又付一次预算；搭车的行还可能抢在前面、看见空的就跳过了。

    认领的那一行最后没去取（冷却、预算、截止、平台倒了），等它的重复行
    自己接手、照常付钱——和没有共享时一模一样；搭车的行则原样不动。
    整次运行共用一份（cli 跨表传进来），复查表和项目表里重复登记的同一篇
    也只付一次。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._entries: dict[tuple, _ShareEntry] = {}
        self.hits = 0

    # —— 派发前：认领 ——
    def claim(self, key: tuple) -> bool:
        """这个指纹本轮还没人认领 → 归你（True）。已经有人了 → False。"""
        with self._lock:
            if key in self._entries:
                return False
            self._entries[key] = _ShareEntry()
            return True

    # —— 认领的那一行：开始 / 交差 / 放弃 ——
    def start(self, key: tuple) -> None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                entry.started = True

    def fulfil(self, key: tuple, value: _Fetched) -> None:
        self._finish(key, "ok", value=value)

    def fail(self, key: tuple, abort: Optional["_Abort"] = None) -> None:
        self._finish(key, "aborted" if abort is not None else "failed", abort=abort)

    def release(self, key: tuple) -> None:
        """认领了却没去取：放开，让等它的行自己接手。已经交差的不受影响。"""
        self._finish(key, "abandoned", only_if_pending=True)

    def _finish(self, key: tuple, state: str, *, value: Optional[_Fetched] = None,
                abort: Optional["_Abort"] = None, only_if_pending: bool = False) -> None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None or entry.done.is_set():
                return
            if only_if_pending and entry.state != "pending":
                return
            entry.state, entry.value, entry.abort = state, value, abort
            entry.done.set()

    # —— 其余的行：等 ——
    def wait(self, key: tuple) -> Optional[_Fetched]:
        """等认领的那一行取完，拿一份。它没去取 / 取挂了 / 没人认领 → None。

        只能用在**派发前认领过**的指纹上：认领的那一行在派发顺序里一定排在
        前面，所以它一定已经在跑或跑完了，等它不会死锁。
        """
        with self._lock:
            entry = self._entries.get(key)
        return None if entry is None else self._take(entry)

    # 搭车的行用的名字：只吃现成的，绝不自己去取。
    peek = wait

    def run(self, key: tuple, produce: Callable[[], _Fetched]) -> _Fetched:
        """没认领的行要自己取时用（认领的那一行放弃了，或者展开短链后指纹变了）。

        这个指纹空着、或者上一个认领的放弃了 → 我来取，取到的给后面的人；
        有人**正在取** → 等它；有人认领了但**还没开始** → 不等（它可能排在我
        后面，单线程时等它就是死锁），自己取一份、不登记。
        """
        with self._lock:
            entry = self._entries.get(key)
            if entry is None or entry.state in ("abandoned", "failed"):
                entry = _ShareEntry(started=True)
                self._entries[key] = entry
                mine = True
            elif entry.state == "pending" and not entry.started:
                entry, mine = None, False
            else:
                mine = False
        if entry is None:
            return produce()
        if not mine:
            taken = self._take(entry)
            return taken if taken is not None else produce()
        try:
            value = produce()
        except _Abort as exc:
            self._settle(entry, "aborted", abort=exc)
            raise
        except BaseException:
            self._settle(entry, "failed")
            raise
        self._settle(entry, "ok", value=value)
        return value

    def _settle(self, entry: _ShareEntry, state: str, *, value: Optional[_Fetched] = None,
                abort: Optional["_Abort"] = None) -> None:
        with self._lock:
            entry.state, entry.value, entry.abort = state, value, abort
            entry.done.set()

    def _take(self, entry: _ShareEntry) -> Optional[_Fetched]:
        entry.done.wait()
        if entry.state == "aborted" and entry.abort is not None:
            # 平台已经倒了：照样中止，但这一行一分钱都没花。
            raise _Abort(entry.abort.reason, entry.abort.platform)
        if entry.state != "ok" or entry.value is None:
            return None
        with self._lock:
            self.hits += 1
        return entry.value.for_sibling()


class ContractWatch:
    """盯着「收了钱、回的东西却认不出来」的通道（见 Safety.contract_failures_before_disable）。

    按（通道, 平台, 用途）分开数**连续**次数：这一格正常解析出来了就清零。用途和端点
    一一对应（providers.TIKHUB_PATHS 的键），所以是一个端点一格，别的端点成功清不掉它。
    以前按（通道, 平台）数：同一行的小红书评论接口每次都成功，把详情接口刚记的那一笔
    清掉，详情接口改版时永远数不到门槛，备胎开着的部署每行付两家的详情钱。
    停也按这一格停（providers.scoped(通道, 平台, 用途)）：只停坏掉的那一步，评论照旧走
    主通道（置顶 / 作者 / IP 这些字段备胎不给）。

    整次运行共用一份（和 disabled 一样跨表），否则多表部署里每张表三五行，
    永远数不到门槛。
    """

    def __init__(self, limit: int):
        self._limit = max(0, int(limit or 0))
        self._lock = threading.Lock()
        self._streak: dict[tuple[str, str, str], int] = {}
        # 本轮被停掉的（通道, 平台, 用途），按发生顺序。报表从这里取。
        self.tripped: list[tuple[str, str, str]] = []

    def strike(self, name: str, platform: str, purpose: str) -> bool:
        """记一次。返回 True = 连续次数够门槛了（调用方决定停不停）。"""
        if not self._limit:
            return False
        key = (name, platform, purpose)
        with self._lock:
            count = self._streak.get(key, 0) + 1
            self._streak[key] = count
            return count >= self._limit

    def trip(self, name: str, platform: str, purpose: str) -> None:
        """真的停掉了才记一笔——没有备胎、没停的那种不算，报表里不该出现。"""
        with self._lock:
            if (name, platform, purpose) not in self.tripped:
                self.tripped.append((name, platform, purpose))

    def clear(self, name: str, platform: str, purpose: str) -> None:
        with self._lock:
            self._streak.pop((name, platform, purpose), None)


def _was_billed(provider_name: str, result: protocol.Result) -> bool:
    """这次失败是不是照样扣了钱。

    TikHub 自己的接口文档写着：传入不存在的笔记 ID，接口**正常响应、正常计费**，
    只是 data 里是个空壳。我们把那个空壳翻译成 GONE，但钱是真花了。
    判据是「HTTP 层面成功、业务层面失败」——鉴权失败(401)、参数非法(400)
    这类根本没进业务层的，对方明说不计费。

    是不是收费按供应商定（Provider.bills_failed_lookups），不能一刀切：
    SocialDataX 那边这件事还没验过，凭猜测把账单虚高比少报更糟。
    """
    if not isinstance(result, protocol.Err):
        return False
    if not providers.get_provider(provider_name).bills_failed_lookups:
        return False
    status = result.http_status
    return status is not None and 200 <= status < 300


def _call_provider(
    provider_name: str,
    api_key: str,
    call: ToolCall,
    *,
    deadline: Optional[float],
    timeout: float,
    row_budget: Optional[RowReservation] = None,
    budget: Optional[RunBudget] = None,
) -> providers.AttemptOutcome:
    """带每次出站前原子预留的供应商调用（委托给 providers.send_with_retry）。"""
    reserve_fn: Optional[Callable[[int, float], Any]] = None
    afford_fn: Optional[Callable[[int, float], bool]] = None
    reason_fn: Optional[Callable[[], str]] = None
    if row_budget is not None:
        reserve_fn = lambda c, y: row_budget.reserve_attempt(c, y, provider=provider_name)
        afford_fn = row_budget.can_afford_attempt
        reason_fn = lambda: row_budget._budget.stopped_reason
    elif budget is not None:
        reserve_fn = lambda c, y: budget.reserve_attempt(c, y, provider=provider_name)
        afford_fn = lambda c, y: budget._can_possibly_afford(calls=c, yuan=y, row=None)
        reason_fn = lambda: budget.stopped_reason
    return providers.send_with_retry(
        provider_name,
        api_key,
        call.platform,
        call.purpose,
        call.arguments,
        timeout=timeout,
        deadline=deadline,
        reserve_attempt=reserve_fn,
        can_afford_attempt=afford_fn,
        budget_stopped_reason=reason_fn,
    )


def _call_once(
    provider_name: str,
    api_key: str,
    call: ToolCall,
    *,
    deadline: Optional[float],
    timeout: float,
    row_budget: Optional[RowReservation] = None,
    budget: Optional[RunBudget] = None,
) -> tuple[protocol.Result, int, int]:
    """打一次供应商接口。返回（解析结果, **实际发出的 HTTP 请求数**,
    其中「发出去了、没拿到回答」的次数）。

    保持既有的三元组签名以兼容所有直接单测调用方；带预算时每次实际调用
    `transport.request` 之前都会在 `providers.send_with_retry` 里原子预留。
    """
    outcome = _call_provider(
        provider_name,
        api_key,
        call,
        deadline=deadline,
        timeout=timeout,
        row_budget=row_budget,
        budget=budget,
    )
    return outcome.result, outcome.attempts, outcome.unanswered_calls


def _order(call: ToolCall, keys: dict[str, str], settings: Settings,
           disabled: set[str]) -> list[str]:
    """这一次调用实际按什么顺序去打：有 Key、本轮没停、吃这种参数形态（TikHub 的抖音端点
    只收数字 aweme_id，不吃链接——图文、视频共用同一对端点，形态无关，问题只在参数不能是
    URL），契约看门狗只停了这一步的那家往后让（providers.skip_tripped）。

    _call 按它打，_fetch_one 拿它的第一家当「降级」的基准，两边对得上。
    """
    able = [n for n in providers.usable_order(settings.channels, call.platform, keys, disabled)
            if providers.get_provider(n).can_handle(call.platform, call.purpose, call.arguments)]
    return providers.skip_tripped(able, call.platform, call.purpose, disabled)


def _call(
    call: ToolCall,
    keys: dict[str, str],
    settings: Settings,
    *,
    deadline: Optional[float],
    timeout: float,
    disabled: set[str],
    spend: _Spend,
    watch: Optional[ContractWatch] = None,
    row_budget: Optional[RowReservation] = None,
    budget: Optional[RunBudget] = None,
) -> protocol.Result:
    """双通道：主通道失败就降到备胎，而不是让整批停下。

    AUTH / QUOTA 在单通道时代是「整批立刻停」，因为再打也是白打。有了备胎之后
    它们的正确处置变成「把这家标记为本轮不可用，换一家继续」——只有**所有**
    通道都倒下才轮到 _Abort。这就是双通道真正值钱的地方：
    半夜 TikHub 余额见底不再意味着整晚的监控全丢。
    """
    usable = providers.usable_order(settings.channels, call.platform, keys, disabled)
    order = _order(call, keys, settings, disabled)
    if not order:
        if usable:
            # 有通道、但都不吃这种链接形态：这是行级问题（比如抖音短链提不出 ID），
            # 绝不能报成 AUTH——那会 FATAL 掉整批。UNKNOWN = 行级失败，写清原因。
            return protocol.Err(
                protocol.Failure.UNKNOWN, "unsupported_link",
                f"当前可用通道（{'、'.join(usable)}）不支持这种链接形态："
                f"无法从链接中提取{call.platform}作品 ID。"
                # 这句会进「诊断信息」：不写变量名、不叫人开备用通道（2026-12-13，开不开由 owner 定）。
                "请在表里贴含数字 ID 的完整链接；贴不出来就截图发 owner",
            )
        cause = _earlier_cause(disabled, settings.channels, call.platform, keys)
        if cause is not None:
            # 本轮早些时候某家已经因为 Key / 余额停了：原样沿用那次的原话（类别、错误码、
            # request_id 都不变），不再笼统说成「key 没配」。
            return replace(cause, message=f"{cause.message}{protocol.EARLIER_OFF_NOTE}",
                           definitive=True)
        return protocol.Err(
            protocol.Failure.AUTH, "no_channel",
            f"{call.platform} 没有可用的数据通道了（钥匙没配，或本轮全部失效）",
            definitive=True,
        )

    last: protocol.Result = protocol.Err(protocol.Failure.UNKNOWN, "no_attempt", "没有发起任何请求")
    for index, name in enumerate(order):
        outcome = _call_provider(
            name, keys[name], call,
            deadline=deadline, timeout=timeout,
            row_budget=row_budget, budget=budget,
        )
        result = outcome.result
        attempts = outcome.attempts
        unanswered = outcome.unanswered_calls
        if outcome.budget_blocked and attempts == 0:
            # 这一次连首请求都在发出去之前被预算闸门拦下了：
            # 若前面已经试过主通道，保留主通道那个真实错误返回；若第一家就拦下，原样返回预算错误。
            if index == 0:
                return result
            return last

        spend.requests += attempts
        provider = providers.get_provider(name)
        price = provider.yuan_per_call(call.platform, call.purpose)
        price_minor = _to_minor_yuan(price, is_charge=price > 0)

        billed = outcome.billed_calls > 0
        if billed:
            spend.provider = name
            spend.minor_yuan += outcome.billed_calls * price_minor
            spend.confirmed_calls += outcome.billed_calls
            spend.confirmed_minor_yuan += outcome.billed_calls * price_minor
            spend.credits += (getattr(result, "points_cost", None)
                              or (10 if name == providers.SOCIALDATAX else 0))
            spend.tally[name] = spend.tally.get(name, 0) + outcome.billed_calls
        if unanswered:
            # 发出去了没回答的那几次（in_doubt=True）：无法确认免单，按可能收费保留记账（待核）。
            spend.minor_yuan += unanswered * price_minor
            spend.unanswered += unanswered
            spend.unknown_minor_yuan += unanswered * price_minor
        if outcome.waived_calls:
            spend.explicit_free_calls += outcome.waived_calls
            spend.explicit_free_minor_yuan += outcome.waived_calls * price_minor
        if attempts > 0:
            spend.record_provider(
                name,
                attempts=attempts,
                confirmed_calls=outcome.billed_calls,
                confirmed_minor=outcome.billed_calls * price_minor,
                unknown_calls=unanswered,
                unknown_minor=unanswered * price_minor,
                free_calls=outcome.waived_calls,
                free_minor=outcome.waived_calls * price_minor,
            )

        if isinstance(result, protocol.Ok):
            spend.producing_provider = name
            if watch is not None:
                watch.clear(name, call.platform, call.purpose)
            return result
        if isinstance(result, protocol.Err) and result.kind is protocol.Failure.GONE and not spend.producing_provider:
            spend.producing_provider = name

        # 当前通道重试超预算时保留真实失败类型，较便宜的备选通道仍可自行申请额度。
        if _web_detail_applies(name, call, result, billed, unanswered):
            web_off = providers.scoped(name, call.platform, providers.DETAIL_WEB)
            if web_off in disabled and index < len(order) - 1:
                # 停了也只在后面还有人接时才跳过它（理由同 providers.skip_tripped）。
                result = replace(result, also_tried=WEB_DETAIL_OFF)
            else:
                result, web, web_billed = _web_detail(
                    name, keys[name], call, result, price, spend,
                    deadline=deadline, timeout=timeout,
                    row_budget=row_budget, budget=budget,
                )
                if watch is not None and web is not None:
                    # 网页那一次自己记账：收了钱却回认不出来的东西，记一笔契约失败（下面那一段
                    # 看的是 app_v2 那一次，400 没扣钱，数不到它）。它是另一个端点，自己一格
                    # （用途 DETAIL_WEB），停也只停网页这一步：评论、app_v2 详情照旧走主通道。
                    # 不停的话，网页接口改版时开着备胎的部署每行都付两家的钱（Codex 审查）。
                    if (isinstance(web, protocol.Ok) or web.kind is protocol.Failure.GONE
                            or web.code == providers.RESTRICTED):
                        watch.clear(name, call.platform, providers.DETAIL_WEB)
                    elif web_billed and web.code in providers.CONTRACT_CODES:
                        if (watch.strike(name, call.platform, providers.DETAIL_WEB)
                                and index < len(order) - 1):
                            disabled.add(web_off)
                            watch.trip(name, call.platform, providers.DETAIL_WEB)
            if isinstance(result, protocol.Ok):
                return result
            if result.kind is protocol.Failure.GONE:
                # 网页详情说「不存在 / 看不到」：这家的回答就是这个，不再往备胎降
                # （和 app_v2 说 data:[] 时一样，GONE 不在 FAILOVER_KINDS 里）。
                return result

        if not result.channel:
            # 记下是哪家、哪个调用回的：面板那条「连着几轮全部刷新失败」靠它说清
            # 「TikHub 的小红书评论接口坏了」，而不是笼统一句「连不上数据通道」。
            result = replace(result, channel=name, call=f"{call.platform}/{call.purpose}")
        last = result
        if result.kind in (protocol.Failure.AUTH, protocol.Failure.QUOTA):
            # 这家这一轮别再用了：600 行 × 每行都撞一次同样的 401，
            # 既慢又会把限流打出来。
            _switch_off(disabled, name, result)
        elif watch is not None:
            if billed and result.code in providers.CONTRACT_CODES:
                # 收了钱、回的东西却认不出来。连续够数、而且后面还有一家能接，
                # 就只停**这个平台上的这一种调用**（这一个端点）：上游改版的时候每一行都会
                # 这样，再打下去是每行白付一份主通道的钱，数据照样从备胎来。同平台别的
                # 端点不跟着停——小红书详情坏了，评论照样要从主通道拿置顶 / 作者 / IP。
                if watch.strike(name, call.platform, call.purpose) and index < len(order) - 1:
                    disabled.add(providers.scoped(name, call.platform, call.purpose))
                    watch.trip(name, call.platform, call.purpose)
            elif result.kind is protocol.Failure.GONE:
                # 看得懂的「没了」也说明这一个端点的契约是好的。
                watch.clear(name, call.platform, call.purpose)
        if result.kind not in providers.FAILOVER_KINDS or index == len(order) - 1:
            return result
        # 换下一家。上面已经把这笔（如果被计费了的话）记进账了。

    return last


# app_v2 详情这几类失败换网页详情补一次：HTTP 400「请求失败，请重试」（2026-12-11 一整天都是它，
# 归 TRANSPORT）、连不上 / 5xx（TRANSPORT）、里层报错或认不出来（UNKNOWN / unexpected_shape）。
# 限流、Key / 余额（换同一家的另一个端点一样撞墙）、「没了」（那是回答，不是没查成）都不换。
_WEB_DETAIL_KINDS = frozenset({protocol.Failure.TRANSPORT, protocol.Failure.UNKNOWN})

# 网页详情被契约看门狗停掉以后（ContractWatch 里用途 providers.DETAIL_WEB 那一格），
# app_v2 详情没查成时不再试它，诊断信息里接这一句。
WEB_DETAIL_OFF = ("网页详情接口本轮已停用（前面连续几次收了钱、回的东西却认不出来，"
                  "多半是上游改版）")


def _web_detail_applies(name: str, call: ToolCall, result: protocol.Result,
                        billed: bool, unanswered: int) -> bool:
    """这一次 TikHub 小红书详情没查成，要不要换网页那一代再发一次。

    只在**这一次没扣钱**时换（HTTP 400 对方写明不扣费、建连失败对方根本没收到）。
    扣了钱的失败（HTTP 200 里层报错、读超时按已扣费记的那几次）不换：再发一次网页详情
    就是同一行收两次 TikHub，预算闸门的悲观口径（rows._call_price）没为它留钱。
    这样换了以后最坏也只是「网页详情一次 + 备胎一次」，和原来「app_v2 一次 + 备胎一次」同价。
    """
    return (name == providers.TIKHUB and call.platform == "xhs" and call.purpose == "detail"
            and isinstance(result, protocol.Err) and result.kind in _WEB_DETAIL_KINDS
            and result.code != providers.BUDGET_EXCEEDED_CODE
            and not billed and not unanswered)


def _web_detail(name: str, api_key: str, call: ToolCall, first: protocol.Err, price: float,
                spend: _Spend, *, deadline: Optional[float], timeout: float,
                row_budget: Optional[RowReservation] = None,
                budget: Optional[RunBudget] = None,
                ) -> tuple[protocol.Result, Optional[protocol.Result], bool]:
    """app_v2 详情没查成：换网页那一代（providers.DETAIL_WEB）补发一次。

    运营定的顺序（2026-12-11）：app_v2 → web_v3 → 两个都不行，才提示要不要开 SocialDataX
    备用通道（它少置顶等字段，不自动切）。所以这里不碰备胎，只在 TikHub 自己的两个端点之间换。

    链接凑不出网页详情要的参数（裸 ID、不带 xsec_token 的长链）：不发，原来那个失败
    带一句为什么换不了。两个都没查成：回 app_v2 那个失败（类别不变，后面照常降备胎 / 判没查成），
    消息里接上网页详情的原话，also_tried 记下「网页接口也试过」给可见性诊断用。

    返回（给调用方往下走的结果, 网页那一次的原始结果（没发是 None）, 网页那一次扣没扣钱）。
    后两个给 _call 的契约看门狗用：往下走的结果是 app_v2 那个失败时，网页那一次的
    「收了钱、回的认不出来」不能跟着丢掉。
    """
    web_call = replace(call, purpose=providers.DETAIL_WEB)
    provider = providers.get_provider(name)
    if not provider.can_handle(web_call.platform, web_call.purpose, web_call.arguments):
        return replace(first, also_tried=(
            "表里这条链接既不是分享短链、也不带 xsec_token，换不了网页详情接口"
            "（换成 App 里「复制链接」得到的那条就行）")), None, False
    outcome = _call_provider(
        name, api_key, web_call,
        deadline=deadline, timeout=timeout,
        row_budget=row_budget, budget=budget,
    )
    result = outcome.result
    if outcome.budget_blocked and outcome.attempts == 0:
        return replace(first, also_tried="本轮预算已用完，未再尝试网页详情接口"), None, False
    spend.requests += outcome.attempts
    price_minor = _to_minor_yuan(price, is_charge=price > 0)
    billed = outcome.billed_calls > 0
    if billed:
        spend.provider = name
        spend.minor_yuan += outcome.billed_calls * price_minor
        spend.confirmed_calls += outcome.billed_calls
        spend.confirmed_minor_yuan += outcome.billed_calls * price_minor
        spend.tally[name] = spend.tally.get(name, 0) + outcome.billed_calls
    if outcome.unanswered_calls:
        spend.minor_yuan += outcome.unanswered_calls * price_minor
        spend.unanswered += outcome.unanswered_calls
        spend.unknown_minor_yuan += outcome.unanswered_calls * price_minor
    if outcome.waived_calls:
        spend.explicit_free_calls += outcome.waived_calls
        spend.explicit_free_minor_yuan += outcome.waived_calls * price_minor
    if outcome.attempts > 0:
        spend.record_provider(
            name,
            attempts=outcome.attempts,
            confirmed_calls=outcome.billed_calls,
            confirmed_minor=outcome.billed_calls * price_minor,
            unknown_calls=outcome.unanswered_calls,
            unknown_minor=outcome.unanswered_calls * price_minor,
            free_calls=outcome.waived_calls,
            free_minor=outcome.waived_calls * price_minor,
        )
    if (isinstance(result, protocol.Ok) or result.kind is protocol.Failure.GONE
            or result.code == providers.RESTRICTED):
        # 「当前笔记暂时无法浏览」也是一个回答（数据通道看不到这篇），不是网页接口坏了：
        # 原样交回去，诊断照它说，不接「主接口和网页接口都不行」那句。
        spend.producing_provider = name
        return result, result, billed
    if result.kind in (protocol.Failure.AUTH, protocol.Failure.QUOTA,
                       protocol.Failure.RATE_LIMIT):
        # Key / 余额 / 限流是这一家的事，后面要按它处置（停掉这家、等一等），不能被 400 盖住。
        return (replace(result, also_tried=f"详情主接口先没查成（{first.kind.value}/{first.code}）"),
                result, billed)
    return replace(first, also_tried=(
        f"网页详情接口也没查成（{result.kind.value}/{result.code}）："
        f"{result.message[:120]}")), result, billed


def _worth_expanding(call: ToolCall, keys: dict[str, str], settings: Settings,
                     disabled: set[str]) -> bool:
    """要不要先花时间（不花钱）把这条短链展开成 ID。

    展开本身不花钱，但每一行都是一次真实的网络往返；只配 SocialDataX 的部署
    （它直接吃短链）做这一步等于每行白等几百毫秒，还多一个可能出错的环节。

    * 抖音：换成 ID 会不会让某家**此刻可用**的通道从「不能接」变成「能接」
      （TikHub 的抖音端点只吃 aweme_id）。
    * 小红书：TikHub 此刻可用就展开。它吃分享链接，但那样是它自己去跟短链，
      这一步时好时坏——同一条能打开的短链有几轮被它回 400（见 shortlink.py）。
      换成笔记 ID 就和贴了完整链接的行走同一条路。
    """
    args = call.arguments
    if args.get("aweme_id") or args.get("note_id") or not args.get("url"):
        return False
    if call.platform == "xhs":
        return providers.TIKHUB in providers.usable_order(
            settings.channels, call.platform, keys, disabled)
    if call.platform != "douyin":
        return False
    as_id = id_form(call.arguments, "0")
    for name in providers.usable_order(settings.channels, call.platform, keys, disabled):
        provider = providers.get_provider(name)
        if (not provider.can_handle(call.platform, call.purpose, call.arguments)
                and provider.can_handle(call.platform, call.purpose, as_id)):
            return True
    return False


def _fetch_one(
    row: Row,
    keys: dict[str, str],
    settings: Settings,
    *,
    now: datetime,
    deadline: Optional[float],
    timeout: float,
    disabled: set[str],
    tally: dict[str, int],
    lock: Optional[threading.Lock] = None,
    resolver: Optional[shortlink.Resolver] = None,
    share: Optional[FetchShare] = None,
    watch: Optional[ContractWatch] = None,
    owned_key: Optional[tuple] = None,
    retry_rate_limit: bool = True,
    gone_check: bool = False,
    hidden_check: Optional[Callable[[], bool]] = None,
    recheck_visibility: bool = False,
    row_budget: Optional[RowReservation] = None,
    comment_extra_budget: Optional[CommentExtraBudget] = None,
) -> _Fetched:
    """跑完一行需要的全部调用。

    retry_rate_limit=False：被限流不退避、不重试，这一行直接带着限流回来
    （这个平台这一轮已经连着几行二连限流，见 RATE_LIMIT_ROWS_BEFORE_PAUSE）。

    终局错误 code == "deadline" 且无快照 = 这一行根本没开始，留给下一轮。

    owned_key = 这一行在派发前认领了这个指纹（FetchShare.claim）：取到的结果
    要交给等着它的同篇行。没认领的行走 share.run：认领的那一行放弃了，
    它就接手；指纹变了（短链展开成 ID），就看那个指纹有没有人在取。
    """
    calls = plan_calls(row, settings, now)
    if not calls:
        return _Fetched(error=protocol.Err(
            protocol.Failure.UNKNOWN, "bad_link", row.parsed.describe_failure()))

    # —— 短链 → ID（免费）——
    # 抖音只在「换成 ID 会改变走哪家」时才做：有一家可用通道吃 ID 不吃链接
    # （TikHub）。小红书在 TikHub 可用时做（它自己跟短链时好时坏）。
    # 只配 SocialDataX 的部署本来就吃短链，多发一次请求纯属浪费；TikHub
    # 本轮已被判死时同理。见 _worth_expanding。
    # 「作品ID」里已经记着这条链接的 ID 时，row.parsed 本来就是 ID 形态，
    # 走不到这里。
    expand_failure = ""
    expand_requests = 0
    expanded_id = expanded_url = ""
    if resolver is not None and _worth_expanding(calls[0], keys, settings, disabled):
        url = calls[0].arguments.get("url", "")
        expansion = resolver.resolve(url)
        expand_requests = expansion.requests
        if expand_requests and row_budget is not None:
            row_budget.record_free_calls(expand_requests)
        if expansion.ok:
            calls = [replace(c, arguments=id_form(c.arguments, expansion.content_id,
                                                  c.platform))
                     for c in calls]
            expanded_id, expanded_url = expansion.content_id, url
        else:
            expand_failure = expansion.reason

    def produce() -> _Fetched:
        fetched = _fetch_calls(calls, keys, settings, deadline=deadline, timeout=timeout,
                               disabled=disabled, tally=tally, lock=lock, watch=watch,
                               expand_failure=expand_failure,
                               retry_rate_limit=retry_rate_limit,
                               gone_check=gone_check, hidden_check=hidden_check,
                               recheck_visibility=recheck_visibility,
                               row_budget=row_budget,
                               now=now,
                               comment_extra_budget=comment_extra_budget)
        # 展开出的作品 ID 在交给同篇行**之前**就填上：等着的行（for_sibling 照抄）
        # 一拿到就醒，晚一步填，它抄到的就是空的——日报里同一篇会被记成两篇。
        fetched.expanded_id, fetched.expanded_url = expanded_id, expanded_url
        return fetched

    if share is None:
        fetched = produce()
    elif owned_key is not None:
        share.start(owned_key)
        try:
            fetched = produce()
        except _Abort as exc:
            share.fail(owned_key, abort=exc)
            raise
        except BaseException:
            share.fail(owned_key)
            raise
        # 展开成 ID 之后指纹变了也只交给认领的那个指纹：等着的是同一条链接的行。
        # 不去另一个指纹那儿挂号——那边认领的行可能排在后面，等它就是死锁。
        share.fulfil(owned_key, fetched)
    else:
        fetched = share.run(share_key(calls), produce)
    # 这一行自己展开过，就记自己那条链接对应的 ID；没展开（拿的是同篇行的结果）
    # 就保留抄来的那份，别用空值盖掉。
    fetched.requests += expand_requests
    if expanded_id:
        fetched.expanded_id, fetched.expanded_url = expanded_id, expanded_url
    return fetched


def _fetch_calls(
    calls: list[ToolCall],
    keys: dict[str, str],
    settings: Settings,
    *,
    deadline: Optional[float],
    timeout: float,
    disabled: set[str],
    tally: dict[str, int],
    lock: Optional[threading.Lock],
    watch: Optional[ContractWatch],
    expand_failure: str,
    retry_rate_limit: bool = True,
    gone_check: bool = False,
    hidden_check: Optional[Callable[[], bool]] = None,
    recheck_visibility: bool = False,
    row_budget: Optional[RowReservation] = None,
    now: Optional[datetime] = None,
    comment_extra_budget: Optional[CommentExtraBudget] = None,
) -> _Fetched:
    """真正发请求的那一段：评论页 → （可选）detail，带限流退避和失败分类。

    gone_check=True：小红书评论接口回启发式死讯（空壳）时，当场多发一次 detail
    确认（_confirm_gone）。由行的失败计数决定（rows.gone_check_needed），预算已为它预留。

    hidden_check：小红书评论页「报有 N 条、一条都不给」时，多发一次 detail 看这篇
    对外还看不看得到（_check_visibility）。由 rows.hidden_check_needed 决定要不要给；
    给的是「向预算追加这一次的额度」的函数，返回 False = 额度不够，别发。

    recheck_visibility=True：行上挂着还没推翻的「查不到」结论（rows.Row.verdict_unresolved）。
    计划里没有 detail 时，评论页正常也照样用 hidden_check 补查那一次——不然评论页一回得
    像正常帖（查不到的帖评论接口也照常回答），这一行就白白放回正常。
    """
    out = _Fetched()
    guard = lock or threading.Lock()

    def _attempt_with_spend(
        c: ToolCall,
        *,
        pinned_provider: str = "",
    ) -> tuple[protocol.Result, _Spend]:
        spend = _Spend()
        # 评论第 2..N 页钉死第 1 页那一家供应商（游标格式不跨厂商通用，绝不半途降级到另一家）。
        call_disabled = (
            disabled | (set(providers.REGISTRY) - {pinned_provider})
            if pinned_provider else disabled
        )
        candidates = _order(c, keys, settings, call_disabled)
        expected = candidates[0] if candidates else ""
        result = _call(c, keys, settings, deadline=deadline, timeout=timeout,
                       disabled=call_disabled, spend=spend, watch=watch,
                       row_budget=row_budget)
        # 多线程共享 tally / 报表计数：加锁——「读-改-写」在线程间会丢更新，
        # 账目哪怕只差一次也会让人怀疑整张账。
        with guard:
            out.credits += spend.credits
            out.minor_yuan += spend.minor_yuan
            out.requests += spend.requests
            out.vendor_attempts += spend.requests
            out.unanswered += spend.unanswered
            out.unknown_minor_yuan += spend.unknown_minor_yuan
            out.confirmed_calls += spend.confirmed_calls
            out.confirmed_minor_yuan += spend.confirmed_minor_yuan
            out.explicit_free_calls += spend.explicit_free_calls
            out.explicit_free_minor_yuan += spend.explicit_free_minor_yuan
            _merge_provider_buckets(out.by_provider, spend.by_provider)
            if spend.producing_provider and (c.purpose == "comments" or not out.producing_provider):
                out.producing_provider = spend.producing_provider
            for name, count in spend.tally.items():
                tally[name] = tally.get(name, 0) + count
        if not pinned_provider and spend.provider and expected and spend.provider != expected:
            out.failovers += 1
        return result, spend

    def attempt(c: ToolCall) -> protocol.Result:
        res, _ = _attempt_with_spend(c)
        return res

    def done(error: Optional[protocol.Err] = None) -> _Fetched:
        out.error = error
        return out

    # 计划里那一次小红书 detail 的原始回答（开了 VISIBILITY_CHECK / detail_within_days）。
    # 循环后拿它做可见性判断（_check_visibility），不再多发一次——它说「查不到」时
    # 下面不定罪、直接跳过，所以先留一份。
    planned_detail: Optional[protocol.Result] = None
    page1_comment_call: Optional[ToolCall] = None
    page1_comment_data: Optional[dict[str, Any]] = None
    page1_provider = ""
    for call in calls:
        if call.reply_pages:
            # 展开楼中楼：评论页（和「最新」那一页）已经回来了，按这一轮的评论挑。
            if out.snapshot is not None:
                _expand_replies(call, out.snapshot, attempt, keys, settings,
                                deadline=deadline, disabled=disabled)
            continue
        if call.min_count is not None:
            # 补充的那一页（小红书「最新」）：默认那一页回来了、评论数超过门槛才发。
            # 评论数没超的帖子，默认那一页本来就把评论装全了，多付一次钱买不到新东西。
            if out.snapshot is None or out.snapshot.comment_count is None \
                    or out.snapshot.comment_count <= call.min_count:
                continue
        if deadline is not None and time.monotonic() >= deadline:
            if out.snapshot is None:
                # 一个请求都还没发：整行留给下一轮，绝不写回。
                return done(protocol.Err(
                    protocol.Failure.UNKNOWN, "deadline", "已到软截止，本行留给下一轮"))
            break  # 评论已到手，detail 放弃：按已有数据完成本行

        result, call_spend = _attempt_with_spend(call)

        if (retry_rate_limit and isinstance(result, protocol.Err)
                and result.kind is protocol.Failure.RATE_LIMIT):
            # 退避一次再试。等待时间不能越过软截止——设了软截止的运行时里，
            # 一次 30 秒的 retry_after 睡过头会把整轮拖超时。
            # retry_after 已在 protocol.clamp_retry_after 里过滤过负数/NaN/超大值：
            # 直接把上游给的数字传给 time.sleep 会被一个 -1 或 NaN 打挂。
            wait = protocol.clamp_retry_after(result.retry_after_seconds) or 5.0
            if deadline is not None:
                wait = min(wait, max(0.0, deadline - time.monotonic()))
            time.sleep(wait)
            if deadline is not None and time.monotonic() >= deadline:
                # 等待吃光了预算就别再打了：传输层只会回一个合成的截止响应，
                # 被当成普通网络失败写成「刷新失败」——该留给下一轮的行
                # 会因此被顶掉更新时间、清掉排队勾。
                if out.snapshot is None:
                    return done(protocol.Err(
                        protocol.Failure.UNKNOWN, "deadline",
                        "限流等待中到达软截止，本行留给下一轮"))
                break  # 评论已到手：detail 放弃，按已有数据完成本行
            result, call_spend = _attempt_with_spend(call)

        if call.platform == "xhs" and call.purpose == "detail":
            planned_detail = result

        if (isinstance(result, protocol.Err) and call.min_count is not None
                and result.kind not in protocol.FATAL):
            # 「最新」那一页没取到（限流、上游抖动、说笔记没了、本轮预算触顶……）：默认那一页
            # 已经到手，这一行照常下结论，只是负面这一轮只查了默认那一页——
            # 记一句，诊断信息里说出来（analyze.decide）。
            if out.snapshot is not None:
                out.snapshot.latest_error = str(result)[:120]
            continue

        if isinstance(result, protocol.Err):
            # 重试后的结果也走同一套分类——之前的写法在这里直接 return，
            # 导致「限流 → 重试拿到权威 1008」时死亡信号被降级成一条备注。
            if result.kind in protocol.FATAL:
                # 走到这里说明**这个平台**所有通道都是 AUTH/QUOTA，备胎也没了。
                # 只停这个平台：另一个平台可能配着完全健康的通道。
                raise _Abort(str(result), call.platform, out.credits, out.yuan)
            if (result.kind is protocol.Failure.RATE_LIMIT and call.platform == "xhs"
                    and call.purpose == "detail" and out.snapshot is not None):
                # 小红书 detail 只为可见性（赞藏不落表）：评论页已经到手，限流了就
                # 这一轮不判可见性（_check_visibility 说一句「没查成」），评论照常写——
                # 可见性检查开着时每一行都有这一次，不能因为它把整行推到下一轮。
                continue
            if result.kind is protocol.Failure.RATE_LIMIT:
                # 二连限流（或者这一轮已经改成只问一次）：把这一行留给下一轮，
                # 别拖垮整批。
                return done(result)
            if (result.kind is protocol.Failure.GONE and call.platform == "xhs"
                    and call.purpose == "detail" and out.snapshot is not None):
                # 小红书评论页是正常形态（不是空壳），detail 却说查不到：对外不可见
                # （被藏了，或刚删），不是这里能定罪的死讯。2026-12-09 两篇测试帖实测：
                # 藏起来的帖评论接口和正常帖一模一样，detail 回「该笔记已被用户删除或
                # 隐藏」；刚删的帖评论接口也还是正常形态。循环后 _check_visibility 按两击定罪走
                # （不打风控中，2026-12-09 起）；真没了的帖评论接口迟早回空壳，那条路照旧判已失效。
                continue
            if result.kind is protocol.Failure.GONE and not _looks_alive(out.snapshot):
                # 「内容没了」是行级结论，不管它是从评论接口还是 detail 冒出来的。
                # TikHub 通道上最干净的死亡信号恰恰在 detail 里（小红书 data 为 []、
                # 抖音 aweme_detail 为 null + filter_list 命中），漏掉它
                # 等于把双通道最好的一个能力扔了。
                #
                # 但只在**没有活着的证据**时才认：评论接口刚拿回 200 条评论、
                # detail 却说笔记不存在，那是上游自相矛盾，这时候信 detail
                # 就是拿一次上游抖动去杀一条好帖子。
                if call.purpose == "comments" and not result.definitive:
                    # 评论接口的死讯是启发式的（TikHub 小红书的空壳）：当场拿 detail
                    # 确认一次，确认了就这一轮定罪，不用等第二次复检。
                    result = _confirm_gone(call, result, calls, attempt, deadline,
                                           extra_allowed=gone_check)
                out.snapshot = None
                return done(result)
            if expand_failure and result.code not in ("deadline", providers.BUDGET_EXCEEDED_CODE):
                # 短链展不开、请求又失败了：把展开失败的原因带给运营——
                # 「不支持这种链接形态」或 TikHub 的 400 本身没说清为什么这一次
                # 连免费的那一步都没走通（短链过期？落地页改版？网络？）。
                result.message += f"；曾尝试展开短链但失败：{expand_failure}"
            # 评论接口失败 = 这一行的结论；detail 失败只是少几个数字，
            # 已经拿到的评论数据仍然有效，不该整行判死。
            if call.purpose == "comments":
                return done(result)
            continue

        assert isinstance(result, protocol.Ok)
        if call.latest_page:
            if out.snapshot is not None:
                page = analyze.read_comment_page(call.platform, result.data)
                out.snapshot.latest_comments = page.comments
                out.snapshot.latest_replies = page.replies
                out.snapshot.latest_author_reported = page.author_reported
        elif call.purpose == "comments":
            out.snapshot = analyze.read_comment_page(call.platform, result.data)
            page1_comment_call = call
            page1_comment_data = result.data
            page1_provider = call_spend.producing_provider or call_spend.provider
        elif out.snapshot is not None:
            analyze.merge_detail(out.snapshot, result.data)

    if out.snapshot is not None:
        _check_visibility(out.snapshot, calls, attempt, deadline, hidden_check,
                          planned=planned_detail, recheck=recheck_visibility)
        if (page1_comment_call is not None
                and page1_comment_data is not None
                and settings.comment_max_pages > 1):
            _fetch_extra_comment_pages(
                out.snapshot,
                page1_comment_call,
                page1_comment_data,
                page1_provider,
                _attempt_with_spend,
                keys=keys,
                settings=settings,
                deadline=deadline,
                disabled=disabled,
                row_budget=row_budget,
                comment_extra_budget=comment_extra_budget,
                now=now,
            )
    return out


def _fetch_extra_comment_pages(
    snapshot: analyze.Snapshot,
    base_call: ToolCall,
    page1_data: dict[str, Any],
    page1_provider: str,
    attempt_with_spend: Callable[..., tuple[protocol.Result, _Spend]],
    *,
    keys: dict[str, str],
    settings: Settings,
    deadline: Optional[float],
    disabled: set[str],
    row_budget: Optional[RowReservation],
    comment_extra_budget: Optional[CommentExtraBudget],
    now: Optional[datetime],
) -> None:
    """开启评论多翻页（W-66，默认关）时，在第 1 页同一家供应商上向后翻到上限或游标耗尽。

    铁律：
    * `comment_max_pages <= 1` 或未设正数月上限（`comment_extra_monthly_cap_yuan <= 0`）一律不发请求；
    * 游标只在 `page1_provider` 自己内部有效，绝不跨供应商续翻；
    * 每一页先过自然月定点数预算预留（`CommentExtraBudget`）+ 单轮硬预算追加（`row_budget.top_up`），再发网络请求；
    * 第 2..N 页只进 `snapshot.extra_comments` / `extra_replies`（供评论区明细与读者评论拆分列使用），
      不改 `snapshot.comments`（置顶、评论状态、评论区快照、蓝词保持第 1 页口径不变）；
    * 额外页报错或额度到顶只停在已拿到的页，绝不把已成功的第 1 页拖成整行失败。
    """
    max_pages = min(max(1, int(settings.comment_max_pages or 1)), 50)
    if max_pages <= 1 or settings.comment_extra_monthly_cap_yuan <= 0:
        return
    if comment_extra_budget is None or comment_extra_budget.cap_minor <= 0:
        return
    if not snapshot.comments or snapshot.unreachable:
        return
    if not page1_provider or not keys.get(page1_provider):
        return
    if (page1_provider in disabled
            or providers.scoped(page1_provider, base_call.platform, "comments") in disabled):
        return

    seen_comment_ids: set[str] = {
        c.comment_id for c in [*snapshot.comments, *snapshot.replies] if c.comment_id
    }
    visible_loaded = len(snapshot.comments) + len(snapshot.replies)
    if snapshot.comment_count is not None and visible_loaded >= snapshot.comment_count:
        return

    provider = providers.get_provider(page1_provider)
    unit_yuan = provider.yuan_per_call(base_call.platform, "comments")
    seen_cursors: set[str] = set()
    current_data = page1_data

    for page_num in range(2, max_pages + 1):
        next_args = current_data.get("_next_page") if isinstance(current_data, dict) else None
        if not isinstance(next_args, dict) or not next_args:
            break
        cursor_sig = json.dumps(next_args, sort_keys=True, ensure_ascii=False)
        if cursor_sig in seen_cursors:
            break
        seen_cursors.add(cursor_sig)

        if deadline is not None and time.monotonic() >= deadline:
            snapshot.extra_comment_error = "评论多翻页在软截止前停下，保留已拿到的前几页"
            break

        try:
            monthly_ticket = comment_extra_budget.reserve(unit_yuan, now=now)
        except Exception as exc:  # noqa: BLE001
            _extra_ledger_broke(snapshot, exc)
            break
        if monthly_ticket is None:
            # 账本没记上和额度用完要分开说：前者该查登记表 / 存盘，调高预算没用。
            why = comment_extra_budget.last_error
            snapshot.extra_comment_error = (
                f"评论多翻页的月账本没记上（{why}），这一页不发，保留已拿到的前几页" if why
                else "评论多翻页已达本月预算上限，保留已拿到的前几页")
            break

        if row_budget is not None and not row_budget.top_up(1, unit_yuan, record_stop=False):
            if _refund_extra_ticket(snapshot, monthly_ticket):
                snapshot.extra_comment_error = "本轮预算不足以继续翻评论页，保留已拿到的前几页"
            break

        merged_args = {**base_call.arguments, **next_args}
        if base_call.platform == "xhs" and "cursor" in next_args and "index" not in next_args:
            merged_args["index"] = page_num - 1
        page_call = ToolCall(base_call.platform, "comments", merged_args)
        result, spend = attempt_with_spend(page_call, pinned_provider=page1_provider)

        if spend.requests == 0 or (
            spend.confirmed_calls == 0 and spend.unanswered == 0 and spend.explicit_free_calls > 0
        ):
            if not _refund_extra_ticket(snapshot, monthly_ticket):
                break
        else:
            monthly_ticket.commit()

        if isinstance(result, protocol.Err):
            snapshot.extra_comment_error = f"评论第 {page_num} 页未取到（{result.code}），保留前 {page_num - 1} 页"
            break

        extra_page = analyze.read_comment_page(base_call.platform, result.data)
        if not extra_page.comments:
            break
        page_ids = [c.comment_id for c in [*extra_page.comments, *extra_page.replies] if c.comment_id]
        if page_ids and all(cid in seen_comment_ids for cid in page_ids):
            break

        snapshot.extra_comments.extend(extra_page.comments)
        snapshot.extra_replies.extend(extra_page.replies)
        snapshot.extra_author_reported = (
            snapshot.extra_author_reported and extra_page.author_reported
        )
        snapshot.extra_pages_fetched += 1
        seen_comment_ids.update(page_ids)
        visible_loaded += len(extra_page.comments) + len(extra_page.replies)
        current_data = result.data
        if snapshot.comment_count is not None and visible_loaded >= snapshot.comment_count:
            break


def _extra_ledger_broke(snapshot: analyze.Snapshot, exc: BaseException) -> None:
    """评论多翻页的月账本抛了意料之外的异常（编程错误、飞书回包形状不对）：停止翻页，
    失败原因里写异常类名，日志里打 traceback。不往上抛——抛到行级兜底，整行记成
    「内部错误」，已经付过钱的第 1 页也跟着丢了；也不吞成「额度已满」，那会让人去调预算。"""
    name = type(exc).__name__
    snapshot.extra_comment_error = f"评论多翻页的月账本出错（{name}），保留已拿到的前几页"
    print(f"  ⚠ 评论多翻页的月账本出错（{name}），这一行停止翻页，保留已拿到的前几页\n    "
          + traceback.format_exc().strip().replace("\n", "\n    "), flush=True)


def _refund_extra_ticket(snapshot: analyze.Snapshot, ticket: CommentExtraTicket) -> bool:
    """退还这一页的月预留。退的时候账本抛了意料之外的异常 → 记下、返回 False，调用方停止翻页。
    （账本自己接住的飞书 / IO 错误不在这里：那种退不成只是多记了一页，照旧往下走。）"""
    try:
        ticket.refund()
    except Exception as exc:  # noqa: BLE001
        _extra_ledger_broke(snapshot, exc)
        return False
    return True


def _check_visibility(snapshot: analyze.Snapshot, calls: list[ToolCall],
                      attempt: Callable[[ToolCall], protocol.Result],
                      deadline: Optional[float], afford: Optional[Callable[[], bool]], *,
                      planned: Optional[protocol.Result] = None,
                      recheck: bool = False) -> None:
    """拿同一篇的小红书 detail 判这篇对外还打不打得开（评论页已经正常拿到了）。

    评论接口看不出帖子被藏了：2026-12-09 两篇测试帖实测，「仅自己可见」的帖评论接口
    和正常帖一模一样（作者 id、排序策略都在，没评论的回「还没有评论哦」，有评论的照常
    回评论），只有 detail 说「该笔记已被用户删除或隐藏，无法查看」。2026-12-08 BJS
    那一条被平台限制的帖，评论接口回「评论数 1、列表是空的」，detail 也查不到。

    两条路：
    * 计划里有 detail（开了 VISIBILITY_CHECK，或表开了 detail_within_days）：每一行都拿
      那一次的回答（planned）判，不多发。它的 Ok 已经并进快照；它的「查不到」被
      _fetch_calls 跳过了，只在这里用。
    * 计划里没有：「有数没条」（analyze.comments_hidden）的行，或者行上挂着还没推翻的
      「查不到」结论（recheck，疑似受限 / 已失效）的行，且调用方给了 afford
      （HIDDEN_COMMENTS_DETAIL 开着、TikHub 能用）时，当场补发一次。

    判法：
    * detail 回占位 → merge_detail 照常译成审核标记 → analyze.decide 打「风控中」；
    * detail 查不到笔记（data 为 []、「删除或隐藏」，或备胎说不存在 / 不可见）→ 记进
      snapshot.unreachable，**不打「风控中」**（2026-12-09 运营定：风控中留给人工，要分得出
      内容被封和帖子没了）。detail 自己分不清删了还是藏了，按两击定罪走（_unreachable_outcome）：
      第 1 次流量状态「疑似受限」、巡查状态保持「正常」（linkcheck#127 起），1 小时后复查，
      第 2 次巡查状态「已失效」、流量状态把「疑似受限」换成「待确认」；
    * detail 查得到笔记本体 → 「有数没条」的说一句看不到的只是评论；
    * detail 没查成 / 软截止 / 额度不够 → 诊断里说一句，结论照旧，下一轮再查。

    只改快照，不改这一行的成败：评论页已经量到了，可见性没查成也不该把整行拖成失败。
    """
    if snapshot.platform != "xhs":
        return
    check = gone_check_call(calls)
    if check is None:
        return
    merged = check in calls
    hidden = analyze.comments_hidden(snapshot)
    if merged:
        if planned is None:
            # 计划里的那一次没发出去（软截止前就停了）。
            snapshot.hidden_note_check = "到了软截止，这一轮没用详情接口确认这篇对外还看不看得到"
            snapshot.visibility_inconclusive = True
            return
        answer = planned
    else:
        if not (hidden or recheck):
            return
        if afford is None:
            if recheck:
                # 行上挂着「查不到」结论、这一轮又补查不了（TikHub 这一轮用不了）：
                # 评论页证明不了别人打得开，按没查成算，保留原结论。
                snapshot.hidden_note_check = "TikHub 这一轮用不了，没用详情接口确认这篇对外还看不看得到，下一轮再查"
                snapshot.visibility_inconclusive = True
            return
        if deadline is not None and time.monotonic() >= deadline:
            snapshot.hidden_note_check = "到了软截止，这一轮没用详情接口确认这篇对外还看不看得到"
            snapshot.visibility_inconclusive = True
            return
        if not afford():
            snapshot.hidden_note_check = "本轮额度不够，没用详情接口确认这篇对外还看不看得到，下一轮再查"
            snapshot.visibility_inconclusive = True
            return
        answer = attempt(check)
    if isinstance(answer, protocol.Err):
        if answer.code == providers.BUDGET_EXCEEDED_CODE:
            snapshot.hidden_note_check = "本轮额度不够，没用详情接口确认这篇对外还看不看得到，下一轮再查"
            snapshot.visibility_inconclusive = True
            return
        # 光秃秃的 HTTP 404 也归 GONE（providers），可那多半是接口路径的事，不是这篇
        # 笔记：不拿它打风控中，按「没查成」说一句。
        if answer.kind is protocol.Failure.GONE and answer.http_status != 404:
            snapshot.visibility_answered = True
            if hidden:
                snapshot.unreachable = (
                    f"评论接口报 {snapshot.hidden_comment_count} 条评论却一条都不给，"
                    f"详情接口也查不到这篇笔记（{answer.message}）——笔记可能已删除或对外不可见")
            else:
                snapshot.unreachable = (
                    f"评论接口照常回答，详情接口却查不到这篇笔记（{answer.message}）"
                    "——笔记可能已删除或对外不可见，别人打不开")
        elif answer.code == providers.RESTRICTED:
            # 数据通道看不到、别人打得开（2026-12-14 实测）：不打风控中、不算查不到，
            # 这一轮可见性算没查成（原结论照旧），诊断照原话说清楚。
            snapshot.hidden_note_check = f"{answer.message}；这一轮确认不了这篇对外还看不看得到"
            snapshot.visibility_inconclusive = True
            snapshot.visibility_restricted = True
        else:
            snapshot.hidden_note_check = (
                f"想用详情接口确认这篇对外还看不看得到，没查成（{answer.kind.value}/"
                f"{answer.code}），下一轮再查") + _web_detail_note(answer)
            snapshot.visibility_inconclusive = True
        return
    if not merged:
        analyze.merge_detail(snapshot, answer.data)
    snapshot.visibility_answered = True
    if snapshot.censored:
        return
    if hidden:
        snapshot.hidden_note_check = "详情接口查得到笔记本体，笔记对外可见：看不到的只是评论"


# 上一轮诊断说「数据通道看不到」（providers.RESTRICTED_MARK）、这一轮可见性又没回答时接着写的那句。
# 面板待办认 RESTRICTED_MARK 出「数据通道看不到」：这句不接，中间一轮没查成，点过的「已处理」就被
# 面板划掉（summary.trim_resolutions），下一轮又看不到时重新冒出来（2026-12-14 复核）。
STILL_BLIND = f"上一轮查到的{providers.RESTRICTED_MARK}，这一轮没确认成，先照上一轮算"
DIAGNOSIS_LIMIT = 500


def _still_blind(row: Row) -> bool:
    """上一轮诊断是「数据通道看不到」，而且那一格是这篇帖子的（原行重发后旧帖留下的不算）。"""
    return row.channel_blind_before and not row.old_post_measured


def _keep_blind_note(text: str) -> str:
    """诊断后面接上 STILL_BLIND（已经有那句就不动），整格不超过 500 字，接上的那句不被截掉。"""
    if providers.RESTRICTED_MARK in text:
        return text
    if not text:
        return STILL_BLIND
    return f"{text[:DIAGNOSIS_LIMIT - len(STILL_BLIND) - 1]}；{STILL_BLIND}"


# 两个 TikHub 详情端点都没查成时，诊断信息里接的那句提示。2026-12-13：不再叫人自己开备用通道
# （开不开由 owner 定），也不在页面上写第三方的名字——只说一直这样就截图发 owner。
BACKUP_HINT = "主接口和网页接口都不行；一直这样的话，截图发 owner"


def _web_detail_note(answer: protocol.Err) -> str:
    """可见性没查成时，网页详情那一次怎么样了：没换过是空串。"""
    if not answer.also_tried:
        return ""
    if answer.also_tried.startswith("网页详情接口也没查成"):
        return f"。{answer.also_tried}——{BACKUP_HINT}"
    return f"。{answer.also_tried}"


def _needs_own_look(row: Row, fetched: Optional["_Fetched"], settings: Settings) -> bool:
    """同篇另一行取来的结果（_Fetched.shared）这一行不能直接吃：这一行挂着还没推翻的
    「查不到」结论（Row.verdict_unresolved），而那份结果里 detail 没对可见性给过回答。

    同一轮里同篇的行在派发前已经汇总过（refresh 的 unresolved_keys），去取的那一行会补查；
    这里兜的是跨表共用一个 FetchShare（前一张表已经取过、只有评论页）和短链展开后
    才对上的指纹。「有数没条」补查关着时不管（没有这套检查，照旧凭评论页）。
    """
    if fetched is None or not getattr(fetched, "shared", False):
        return False
    snap = fetched.snapshot
    if snap is None or snap.platform != "xhs" or not row.has_unresolved_verdict(settings):
        return False
    if not hidden_check_needed(row, settings):
        return False
    return not (snap.visibility_answered or snap.visibility_inconclusive)


# 「评论页是真的、detail 查不到这篇」那一类巡查结论的失败签名（Outcome.failure_code）。
# 熔断不拦它（_breaker_exempt）：两个接口各回了一个正常形态的答案，和 shell_no_note 同理。
NOTE_UNREACHABLE = "note_unreachable"


def _clear_old_post_strikes(row: Row, outcome: Outcome, settings: Settings) -> Outcome:
    """在原行重发以后，读成旧帖失效记录的行（Row.old_post_strikes）：这一轮只要写回，就把表里的
    「连续失败次数」一起写成 0。每一行的结果都从这里过一次（refresh 的 dispatch），不在各条失败路径上各补一句。

    读的时候已经把旧帖的计数读成 0 了，可表里那一格还是旧帖的；刷新失败（网络、限流、内部错误）
    那一轮不动计数，表里就留着旧帖的数，最近检查时间却推进到了这篇发出来之后——下一轮分不清那是
    旧帖的还是新帖自己的第 1 击（rows._old_post_state 的 own_strikes）。这一轮写成 0，之后表里的
    计数 ≥ 1 只能是新帖自己记的。

    不碰的：一个字都不写的结果（顺延、冷却、搭车没刷成……）照旧不写；自己写了计数的路径
    （查不到的两击定罪、已归档停掉复查的清零）用它们自己的数。熔断（_void_gone_writes）不动
    计数和时间戳，不会把这一格撤掉。
    """
    f = settings.fields
    if row.old_post_strikes and outcome.fields and f.consecutive_failures not in outcome.fields:
        outcome.fields[f.consecutive_failures] = 0
    return outcome


def _is_suspect(row: Row, settings: Optional[Settings] = None) -> bool:
    """这一行现在是不是「疑似受限」：流量状态挂着疑似受限标签（现行），
    或巡查状态还是旧版的「疑似受限」（过渡兼容）。"""
    return row.is_suspect_row(settings)


def _prior_strikes(row: Row, settings: Optional[Settings] = None) -> int:
    """这一行之前记过几次「取不到 / 查不到」。已经是「疑似受限」的至少算 1 次：已归档的行
    自动复查没查成时计数清零（只为停掉自动复查），那一次嫌疑仍然在。"""
    prior = row.consecutive_failures or 0
    if _is_suspect(row, settings):
        prior = max(prior, 1)
    return prior


def _unreachable_outcome(row: Row, verdict: analyze.Verdict, snapshot: analyze.Snapshot,
                         settings: Settings, *,
                         suspect_option_ready: bool = True) -> tuple[str, int]:
    """评论页是真的、小红书 detail 却查不到这篇笔记（snapshot.unreachable）时的巡查结论。

    走两击定罪，和评论接口取不到时一个规矩（2026-12-10 运营定：第 1 次写进流量状态）：
    * 第 1 次：巡查状态保持「正常」，流量状态打「疑似受限」（Tags.suspect）；1 小时后复查；
      （表里还没建「疑似受限」选项时暂退回巡查状态写「疑似受限」，免得失去持久记号）；
    * 连续第 2 次：巡查状态「已失效」，流量状态打失效标签（Tags.link_dead，「待确认」），
      同时自动摘掉「疑似受限」——不管一次两次，运营都能在「流量状态」同一列里筛出来。
    两次都**不打「风控中」**：风控中留给人工判的内容风控，运营要分得出那是人打的还是
    帖子没了。detail 自己分不清删了还是藏了（仅作者可见、平台限流），所以要人点开确认。

    评论页这一轮是真的拿到了：评论数、热度档位、蓝词、负面照常按它写，只是诊断第一句
    换成这件事——它比「发布多少小时评论数多少」要紧。
    返回 (巡查状态, 写回的连续失败次数)。

    已经是「疑似受限」的行至少按记过 1 次算：已归档的行自动复查没查成时计数清零（只为
    停掉自动复查），那一次嫌疑仍然在，运营手动排队再查到一次就该定罪。
    """
    strikes = _prior_strikes(row, settings) + 1
    hold = settings.safety.breaker_recheck_hours
    hold_text = f"{hold:g} 小时"
    if strikes >= settings.safety.strikes_before_gone:
        dead = settings.tags.link_dead
        if dead:
            verdict.tags.add(dead)
        tail = f"，流量状态打「{dead}」" if dead else ""
        verdict.notes.insert(0, (
            f"⚠ {snapshot.unreachable}（连续第 {strikes} 次）→ {STATUS_GONE}{tail}，"
            "请点开确认是删了还是被藏了"))
        return STATUS_GONE, strikes
    suspect = settings.tags.suspect
    if suspect:
        verdict.tags.add(suspect)
    tag_note = (f"流量状态打「{suspect}」" if (suspect and suspect_option_ready)
                else STATUS_SUSPECT)
    verdict.notes.insert(0, (
        f"⚠ {snapshot.unreachable} → {tag_note}（第 {strikes} 次，{hold_text}后复查，"
        f"连续 {settings.safety.strikes_before_gone} 次查不到判{STATUS_GONE}）"))
    return (STATUS_OK if suspect_option_ready else STATUS_SUSPECT), strikes


CONFIRMED_GONE = "评论接口返回了空壳，详情接口也查不到这篇笔记：笔记已不存在或对外不可见"
SHELL_BUT_ALIVE = ("评论接口返回了空壳，但详情接口查得到这篇笔记：这一轮没取到评论，"
                   "不算失效，下一轮再查")


def _confirm_gone(comments: ToolCall, suspicion: protocol.Err, calls: list[ToolCall],
                  attempt: Callable[[ToolCall], protocol.Result],
                  deadline: Optional[float], *, extra_allowed: bool) -> protocol.Err:
    """评论接口说「笔记像是没了」（启发式、非权威）时，用同一篇的小红书 detail 当场确认。

    以前这里只记一次嫌疑（疑似受限），等下一档（8 / 24 / 72 小时）复检第二次才判
    「已失效」；备用通道（SocialDataX）的 1008 却一次就判——同一篇死帖，走哪家
    决定运营哪天才看到。TikHub 的 detail 对不存在的笔记回 `data: []`（实测），
    那是权威信号（providers：no_note，definitive），拿它确认就和 1008 一样一次判死。

    * detail 也说没了（权威）→ 换成错误码 shell_no_note 的权威死讯，runner 当场判
      「已失效」。熔断不拦它（_breaker_exempt）：两个接口各回了一个正常形态的答案，
      都说没有这篇笔记。1008 只有一个接口，比例熔断照旧拦它一次。
    * detail 查得到笔记 → 评论接口的空壳不可信：不记死讯（UNKNOWN → 刷新失败，
      连续失败次数不动），下一轮照样再确认。
    * detail 回「Note is not available」占位（对外不可见）、或者确认本身没成
      （网络、限流、余额、软截止……）→ 原来的嫌疑原样往下走，按两次规则复检。

    只做小红书：抖音评论接口本来不出启发式死讯，抖音 detail 在视频没了却没带
    filter_list 时也只是非权威的 no_aweme，拿它当「还活着」的反证会出错。
    用哪一次 detail 确认见 rows.gone_check_call：开了 VISIBILITY_CHECK / DETAIL_WITHIN_DAYS、计划里本来就有
    detail 的，就用那一次（钱本来就要花）；没有的，只在 extra_allowed（这一次死讯单独
    定不了罪，见 rows.gone_check_needed；预算已为它预留）时现做一次。
    """
    if comments.platform != "xhs" or suspicion.code != providers.EMPTY_SHELL:
        # 只确认 TikHub 的空壳。备用通道自己的非权威码（1003 不存在或不可见、
        # 1006 封控）各有含义，拿它家的 detail 再问一遍多半是同一个码，白花 ¥0.10。
        return suspicion
    check = gone_check_call(calls)
    if check is None or (check not in calls and not extra_allowed):
        return suspicion
    if deadline is not None and time.monotonic() >= deadline:
        return suspicion
    answer = attempt(check)
    if isinstance(answer, protocol.Err):
        if answer.kind is protocol.Failure.GONE and answer.definitive:
            return replace(answer, code=providers.SHELL_NO_NOTE, message=CONFIRMED_GONE)
        return replace(suspicion, message=suspicion.message
                       + f"；当场用详情接口确认没成（{answer.kind.value}/{answer.code}），按两次规则复检")
    if answer.data.get("_censor_reason"):
        # 详情接口只回「Note is not available」占位：笔记对外不可见，评论接口又是空壳。
        # 不是权威死讯，也不是活着的证据——按原来的两次规则走，说一声看到了什么。
        return replace(suspicion, message=suspicion.message
                       + "；详情接口也只回「笔记不可见」占位，按两次规则复检")
    return protocol.Err(protocol.Failure.UNKNOWN, "empty_shell_alive", SHELL_BUT_ALIVE,
                        http_status=suspicion.http_status, request_id=suspicion.request_id)


UNABLE_TO_EXPAND = ("这一轮能用的数据通道不支持展开楼中楼"
                    "（只有 TikHub 能；抖音还得有作品 ID，短链没展开的不行）")


def _expand_replies(plan: ToolCall, snapshot: analyze.Snapshot,
                    attempt: Callable[[ToolCall], protocol.Result],
                    keys: dict[str, str], settings: Settings, *,
                    deadline: Optional[float], disabled: set[str]) -> None:
    """把回复比露出来的多的那几条一级评论，各取一页楼中楼，并进快照（只给负面用）。

    发不成的一律不影响这一行的结论（和「最新」那一页一样）：评论页已经到手，
    没展开的那几条评论下面还有露出来的回复查着。原因写进 snapshot.reply_error，
    诊断信息里说出来（analyze.decide）。

    * 限流：不退避重试——楼中楼是加餐，为它睡几十秒会拖慢整轮；这一轮到此为止。
    * Key 失效 / 余额耗尽：_call 已经把那家标成本轮不可用；**不中止这个平台**——
      楼中楼只有 TikHub 能接，它倒了，评论照样能从备胎来。
    * 其余失败（这条评论被删了、上游服务异常）：只算这一条没展开，接着展开下一条。
    """
    def able() -> bool:
        return any(providers.get_provider(n).can_handle(plan.platform, plan.purpose,
                                                        plan.arguments)
                   for n in providers.usable_order(settings.channels, plan.platform,
                                                   keys, disabled))

    # 先看通道：评论页降到了备胎的那一轮，备胎不报回复数，挑不出要展开的——
    # 不先说一声的话，诊断信息里什么都没有，看着像是「没有要展开的」。
    if not able():
        snapshot.reply_error = UNABLE_TO_EXPAND
        return
    targets = analyze.reply_targets(snapshot, plan.requests)
    if not targets:
        return
    snapshot.expanded_replies = []
    for target in targets:
        if deadline is not None and time.monotonic() >= deadline:
            snapshot.reply_error = "已到软截止"
            return
        if not able():          # 前一条把 TikHub 的 Key / 余额用到头了
            snapshot.reply_error = UNABLE_TO_EXPAND
            return
        call = ToolCall(plan.platform, plan.purpose,
                        {**plan.arguments, "comment_id": target.comment_id})
        result = attempt(call)
        if isinstance(result, protocol.Err):
            snapshot.reply_error = str(result)[:120]
            if (result.kind is protocol.Failure.RATE_LIMIT
                    or result.kind in protocol.FATAL
                    or result.code == providers.BUDGET_EXCEEDED_CODE):
                return
            continue
        page = analyze.read_reply_page(result.data, target)
        snapshot.expanded_replies.extend(page.replies)
        snapshot.replies_author_reported = (snapshot.replies_author_reported
                                            and page.author_reported)
        snapshot.replies_expanded += 1


def _base_fields(settings: Settings, *, status: str, notes: list[str],
                 checked_at: datetime) -> dict[str, Any]:
    """每条路径都要写的四列。

    checked_at 是**这一行处理完的那一刻**，不是整轮开跑的那一刻。
    一轮 sweep 要跑几分钟，几百行共用开跑时间的话，表里的「最近检查时间」
    会比日志里那一行早好几分钟——运营拿两边对，怎么对都对不上。
    """
    f = settings.fields
    return {
        f.refresh_status: status,
        f.failure_reason: "；".join(n for n in notes if n)[:500],
        f.last_updated: int(checked_at.timestamp() * 1000),
        # 处理完就把「排队刷新」的勾去掉 —— 勾自动消失就是「已完成」的视觉信号，
        # 不需要向运营解释任何东西。
        f.queued: False,
    }


def refresh(
    rows: list[Row],
    api_key: Any,
    settings: Settings,
    *,
    now: Optional[datetime] = None,
    known_options: Optional[list[str]] = None,
    comment_status_options: Optional[list[str]] = None,
    negative_status_options: Optional[list[str]] = None,
    pin_status_options: Optional[list[str]] = None,
    blue_word_shot_options: Optional[list[str]] = None,
    collation_status_options: Optional[list[str]] = None,
    collation_ready: bool = False,
    eval_unready: str = "",
    throttle_ready: bool = False,
    forced: bool = False,
    timeout: float = 30.0,
    progress: Optional[Callable[[str], None]] = None,
    deadline: Optional[float] = None,
    disabled: Optional[set[str]] = None,
    budget: Optional[RunBudget] = None,
    stop: Optional[threading.Event] = None,
    clock: Optional[Callable[[], datetime]] = None,
    share: Optional[FetchShare] = None,
    watch: Optional[ContractWatch] = None,
    negatives: Optional[Any] = None,
    comment_extra_budget: Optional[CommentExtraBudget] = None,
) -> RunReport:
    """刷新一批行。不写回，只算结果——写回由调用方决定时机。

    api_key 可以是一个字符串（只有一家供应商时的老写法，继续支持），
    也可以是 {"tikhub": "...", "socialdatax": "..."}——双通道要用后者。

    forced=True 表示这是人明确要求的刷新（手动触发），会跳过冷却检查。

    到软截止就停止派发新行；没跑到的行**不会**被写回，因此它们的
    「最后更新时间」保持原样，下一轮自然会被重新捞起来。这是断点续跑的全部机制。

    deadline / disabled / budget 是给多表调用方用的：软截止是整次运行的预算
    而不是每张表各一份，deadline 传入绝对的 time.monotonic() 截止点让各表共享；
    disabled 传入同一个集合，「某家 Key 已失效/余额耗尽」的结论就能跨表
    生效，不用每张表都花一次真实请求重新发现；budget 同理，行数/调用/金额
    的硬上限是**整次运行**的，不是每张表各领一份。都不传时行为与单表一致。

    stop 是优雅停机的开关（SIGTERM/SIGINT）：置位后不再派发新行，
    已经在跑的行跑完，结果照常返回给调用方写回。

    share / watch 同理是整次运行一份：share 让同一篇内容一轮只付一次钱
    （跨表也算），watch 数「收了钱、回的东西认不出来」的连续次数。
    不传就各建一份，只在这张表里生效。

    collation_ready = 表里「数据整理」和三格基线列都在。缺任何一格就整个
    不做「数据整理过时」判定——半套列会让基线每轮重记、永远报不出来。

    eval_unready 非空 = 「评估基线评论数 / 时间」两列不能用（没建、建错类型），
    评估中的增长判据整个跳过，这句话写进走到这条判断的行的诊断信息。
    两列都得能写：只写得进一格的话，基线每轮重记、永远判不出来。

    throttle_ready = 表里有能写的「限流前评论数」。没有就不跟：机器打的
    「疑似限流」照旧只能人摘（见 analyze.decide）。

    now 是**开跑那一刻**，用于筛行（到期、冷却）和算发布时长——整轮一个值，
    行与行之间的判定口径才一致。clock 是**当下**，只用来给每一行盖
    「最近检查时间」的戳；默认就是真实时钟，测试可以注入一个假的。
    两者分开是刻意的：判定要可复现，时间戳要说实话。

    结构化事件不在这里发：熔断（尤其是跨表熔断，发生在调用方那一层）会把
    已失效/疑似受限改写成刷新失败，在这里发等于让告警看到一个比实际落表
    **更吓人**的结论。用 emit_run_events()，在所有熔断都定案之后再发。
    """
    now = now or datetime.now(timezone.utc)
    tick = clock or (lambda: datetime.now(timezone.utc))

    def stamp() -> datetime:
        """这一行的「最近检查时间」。

        兜住时钟回拨：绝不写一个比开跑还早的时刻，否则这一行会显得比
        同一轮里先跑完的行更旧，分层刷新的先后关系就乱了。
        """
        moment = tick()
        return moment if moment >= now else now

    if deadline is None:
        deadline = (
            time.monotonic() + settings.soft_deadline_seconds
            if settings.soft_deadline_seconds
            else None
        )
    report = RunReport(_ledger_tracked=True)
    say = progress or (lambda _: None)
    f = settings.fields

    keys = providers.credentials(api_key)
    # 本轮已经确认不可用的通道（Key 失效、余额耗尽）。多线程共享，
    # 但只做「加一个字符串」这一种写入，GIL 下天然安全，不值得上锁。
    if disabled is None:
        disabled = Disabled()
    tally: dict[str, int] = {}
    # tally / report 计数的读-改-写要过这把锁（见 _fetch_one.attempt）。
    lock = threading.Lock()
    # 触发 FATAL 的**平台**在这里登记原因；同平台后来的行看到就直接顺延，
    # 不再穿透 pool.map——那样会把已完成但还没取出的结果一起丢掉。
    # 按平台分粒度是刻意的：xhs 的通道全倒，不该让 douyin 的健康行陪葬。
    dead_platforms: dict[str, str] = {}
    # 上游限流（退避一次再试仍是 429）的账：被顺延了几行、每个平台连着几行、
    # 哪个平台这一轮先改成「只问一次、不退避」（见 RATE_LIMIT_ROWS_BEFORE_PAUSE）。
    # 读写都过 lock。
    rate_limited = {"rows": 0}
    rate_limit_streak: dict[str, int] = {}
    rate_limit_single: set[str] = set()
    crashed_row_spend: dict[int, tuple[int, float]] = {}
    if budget is None:
        budget = RunBudget(settings.budget)
    if (comment_extra_budget is None
            and settings.comment_max_pages > 1
            and settings.comment_extra_monthly_cap_yuan > 0):
        comment_extra_budget = CommentExtraBudget.from_settings(settings)
    # 抖音短链 → aweme_id 的缓存，一轮一份（跨表共享没有意义：同一条短链
    # 出现在两张表里的概率可以忽略，而 Resolver 的统计是按表报的）。
    resolver = shortlink.Resolver(timeout=min(timeout, shortlink.TIMEOUT_SECONDS),
                                  deadline=deadline)
    if share is None:
        share = FetchShare()
    shared_before = share.hits
    if watch is None:
        watch = ContractWatch(settings.safety.contract_failures_before_disable)
    tripped_before = len(watch.tripped)

    def finish(
        row: Row,
        verdict: analyze.Verdict,
        snapshot,
        *,
        status: str,
        credits: int,
        cost_yuan: float = 0.0,
        touch_tags: bool = True,
        comments_read: Optional[bool] = None,
    ) -> Outcome:
        """把判定结果落成待写字段。所有路径都汇总到这里，保证列的写法一致。

        comments_read：这一轮评论页是不是真的读到了（留痕里记不记一条扫描）。默认跟着
        status == 正常；评论页读到了、detail 却查不到这篇的行（疑似受限 / 已失效）传 True，
        不然日报的扫描覆盖、负面命中会漏掉这些读过的评论。

        touch_tags=False 用于「这一轮没获得关于这篇笔记的任何新信息」的情况
        （链接识别不了、第一次取不到内容）。这时必须完全不碰流量状态——
        否则易变标签会被当成「本轮判定为不需要」而摘掉，等于用一次失败
        抹掉上一次的真实结论。
        """
        checked_at = stamp()
        # 开了最新评论的表：负面评论攒着，点了「已处理」才收（negatives.py）。
        # 要在拼诊断信息之前算：「命中 N 条」那句要和攒下来的对得上。
        pending, handled = None, 0
        # 留痕里记的负面命中。攒负面的表只记还没处理的：处理过的那条再被看到，
        # 日报会当成「处理之后又有负面」把这篇算回待处理，和表里写的无负面打架。
        journal_hits = verdict.negative_hits
        if touch_tags and verdict.negative_checked and negatives is not None:
            pending, handled = negatives.apply(
                row.record_id, rows_post_key(row), verdict.negative_hits,
                int(checked_at.timestamp() * 1000), aliases=rows_post_aliases(row))
            open_keys = {p.key for p in pending}
            journal_hits = [h for h in verdict.negative_hits
                            if negatives_mod.comment_key(h.comment) in open_keys]
            earlier = sum(1 for p in pending if p.hit is None)
            if earlier:
                verdict.notes.append(
                    f"⚠ 还有 {earlier} 条之前扫到的负面评论没处理（这一轮没再看到，"
                    f"多半被新评论挤出了那一页），在面板上点「已处理」才收")
            if handled and not pending:
                # 判定那一步写的是「命中 N 条 → 有负面」，这里落表的是无负面：换掉那句。
                claim = f"→ {settings.negative_status.found}，详见"
                verdict.notes[:] = [n for n in verdict.notes if claim not in n]
                verdict.notes.append(f"这一轮看到的 {handled} 条负面评论之前已处理过，不再提醒")
        fields = _base_fields(settings, status=status, notes=verdict.notes,
                              checked_at=checked_at)
        tag_plan: Optional[TagPlan] = None
        # 这一轮落表的热度档位。蓝词的爆贴/大爆复扫认的是它，不是算出来的那一档：
        # 「大爆」选项没建、写不进去的话，那一档每轮都会像是刚到。
        landed_tier: Optional[str] = None

        if touch_tags:
            # sticky 标签机器不摘，除非这一轮的结论明说要摘（恢复了的疑似限流）。
            sticky = [t for t in settings.tags.sticky() if t not in verdict.retract]
            merged = tags.merge(
                row.current_tags,
                verdict.tags,
                settings.tags.namespace(),
                known_options=known_options,
                exclusive=(settings.tags.heat_tiers(), settings.tags.dead_group()),
                sticky=sticky,
            )
            # 记下重算所需的材料：写回前会拿**那一刻**的现值再 merge 一次，
            # 这样运行期间运营新加的人工标签不会被旧快照算出的整列值覆盖。
            # 在原行重发以后第一次查到新帖的行，row.current_tags 已经拿掉了旧帖的标签
            # （rows.drop_old_post_stamps），表里其实还挂着：「表里原来的值」要把它们加回来，
            # 重读那一步才判得对「这中间有没有人动过」。
            table_tags = [*(row.current_tags or []), *row.old_post_tags]
            tag_plan = TagPlan(
                field_name=f.traffic_status,
                computed=sorted(verdict.tags),
                namespace=list(settings.tags.namespace()),
                known_options=None if known_options is None else list(known_options),
                exclusive=(tuple(settings.tags.heat_tiers()), settings.tags.dead_group()),
                snapshot_tags=table_tags,
                sticky=sticky,
                retract=list(row.old_post_tags),
            )
            if merged.dropped_unknown:
                fields[f.failure_reason] = (
                    fields[f.failure_reason]
                    + f"；这些标签在「{f.traffic_status}」里还没建选项，已跳过："
                    + "、".join(merged.dropped_unknown)
                )[:500]
            # 无变化就根本不进 payload：省一次写、避开选项冲突、
            # 也避免让人看到这一行被反复改动。
            # 「有没有变化」比的是表里原来的值：重发行拿掉的旧标签也是变化——哪怕这一轮
            # 算出来的标签一个都没加上（选项没建、发布时间空着判不了档位），旧档位也得撤掉，
            # 不然下一轮这一行认不出了（评论数观测时间推进了），旧档位又被当成棘轮的起点。
            if _tags_changed(merged, table_tags, tag_plan.retract):
                fields[f.traffic_status] = merged.final
            landed_tier = settings.tags.top_tier(merged.final)

        # 「评论状态」「置顶状态」都是单选列，机器直接覆盖当前值——
        # 单选只显示当前状态（「待评论」这类人工排期旧值一并被结论覆盖）。
        # None = 这一轮判不了（没填关键词/抖音/空壳轮），保持原样。
        # 选项还没建就跳过并提示，别让一个缺选项拖垮整行写回。
        if touch_tags:
            for column, value, options in (
                (f.comment_status,
                 analyze.comment_status_value(verdict, settings),
                 comment_status_options),
                (f.negative_status,
                 (analyze.negative_status_value(verdict, settings) if pending is None
                  else settings.negative_status.found if pending
                  else settings.negative_status.clean),
                 negative_status_options),
                (f.pinned_status,
                 analyze.pin_status_value(verdict, row.pin_status, settings),
                 pin_status_options),
            ):
                if value is None:
                    continue
                if column == f.comment_status:
                    current = (row.comment_status or "").strip()
                    if current and current not in settings.comment_status.machine_written():
                        # 手填的值（改评发布 / 二次评论 / 改评显示……）不覆盖。
                        if current != value:
                            fields[f.failure_reason] = (
                                fields[f.failure_reason]
                                + f"；「{column}」是手填的「{current}」，不覆盖"
                                f"（本轮判定：{value}）"
                            )[:500]
                        continue
                if options is not None and value not in options:
                    fields[f.failure_reason] = (
                        fields[f.failure_reason]
                        + f"；「{column}」里还没建选项「{value}」，已跳过"
                    )[:500]
                    continue
                fields[column] = value

        if row.parsed.platform:
            fields[f.platform] = "小红书" if row.parsed.platform == "xhs" else "抖音"

        if snapshot is not None:
            if snapshot.comment_count is not None:
                # 先把旧值搬到「上次评论数」，公式列才能算出增量。
                if row.previous_comment_count is not None:
                    fields[f.previous_comment_count] = row.previous_comment_count
                elif row.old_post_measured:
                    # 在原行重发以后第一次量到新帖：表里那个评论数是旧帖的，不搬。写 0——新帖从
                    # 0 起，增量 = 这一轮的评论数。这一格没有安全的清空办法（写回不放 None，
                    # 日期 / 数字写 0 以外的哨兵会显示错），0 是真的「发出来那一刻」。
                    # 平常的行第一次量到（表里没有评论数）照旧不写。
                    fields[f.previous_comment_count] = 0
                fields[f.comment_count] = snapshot.comment_count
                # 这个数是哪一刻量到的。和上面那一格同写同不写——取不到内容、
                # 评论数没量到的轮次（它们照样推进「最近检查时间」）不碰它，
                # 所以它不会给一个旧数盖上新时间。时刻和「最近检查时间」同值。
                fields[f.count_observed_at] = int(checked_at.timestamp() * 1000)
            # 「起量时间」**只写第一次**：它回答「什么时候起来的」，是个历史
            # 事实；后面每一波都覆盖的话，这一列就退化成「最近一次涨得猛的
            # 时间」，而那个问题「评论增量」已经回答了。格子空着才写。
            # 「空着」按 Row 读出来的算：在原行重发以后，早于这篇发出来的那格是旧帖
            # 留下的，row_from_record 已经把它读成空着（rows.drop_old_post_stamps）。
            # 写的时刻和「最近检查时间」是同一个 checked_at——两列必须逐字
            # 对得上，否则运营拿它对运行日志会差出几分钟。
            # 评估中的增长判据：记基线（第一次进判断，或这个窗口涨够了）。
            # 基线同理：旧帖留下的基线读成空着，这一轮当「第一次进判断」重记。
            # 时刻和「最近检查时间」是同一个 checked_at——下一轮到没到窗口，
            # 和到没到期是同一把尺子量的。
            if verdict.eval_baseline_reset and snapshot.comment_count is not None:
                fields[f.eval_baseline_count] = snapshot.comment_count
                fields[f.eval_baseline_time] = int(checked_at.timestamp() * 1000)
            # 只有标签那一列真写进去才该写的列（TagPlan.coupled），最后一起交给 tag_plan。
            coupled: list[str] = []
            tags_written = tag_plan is not None and f.traffic_status in fields
            if verdict.throttle_baseline is not None and touch_tags:
                fields[f.throttle_baseline] = verdict.throttle_baseline
                # 摘（恢复）或新打（记掉量前的数）都是跟着标签那一列走的。
                if tags_written and (verdict.retract or verdict.throttle_baseline > 0):
                    coupled.append(f.throttle_baseline)
            if row.old_post_measured and snapshot.comment_count is not None:
                if touch_tags and throttle_ready and (row.old_post_throttle or 0) > 0:
                    # 旧帖那次掉量不跟了：写回现有的哨兵 0。旧帖的「疑似限流」这一轮从流量状态里
                    # 撤掉（Row.old_post_tags），两列一起写、一起不写（TagPlan.coupled）：标签那一列
                    # 没写成，这一格也别清，不然标签还挂着、依据没了。标签那一列本来就不用写
                    # （表里已经没有「疑似限流」），清这一格不会和它对不上。
                    fields[f.throttle_baseline] = 0
                    if tags_written and f.throttle_baseline not in coupled:
                        coupled.append(f.throttle_baseline)
                if tags_written and tag_plan.retract and f.count_observed_at in fields:
                    # 评论数观测时间也跟着撤旧标签那一列走：标签那一列没写成（写回前重读失败、熔断、
                    # 类型不对），这一格也不写。评论数和上次评论数 = 0 照写不要紧——观测时间还是重发前
                    # 那个，下一轮照样认得出是重发行：评论数不拿来比，旧标签下一轮再撤。要是这一格先
                    # 写了，下一轮就认不出了，旧档位又成了只升不降的起点、疑似限流和它的基线留在新帖上。
                    # 老表没有这一格时退回的「最近检查时间」不绑（熔断的复查靠它往前走），见运营手册。
                    coupled.append(f.count_observed_at)
                # ⚠️ 和「这是它第一次起量」同一条规矩：不说「已记进 / 已清空某某列」——能不能
                # 落表要到 write_back 才知道。只说这一行是怎么认出来的、这一轮按什么算。
                measured = _ms_to_utc(row.count_measured_ms())
                if measured is not None:
                    dropped = "评论数、档位、置顶状态" + ("、失效记录" if row.old_post_strikes else "")
                    # 小红书行旧帖留着「置顶成功」「置顶掉了」（Row.old_post_pin），这一轮通道看不到置顶：置顶状态
                    # 不写，评论数观测时间也不等它（等的话下一轮新帖的评论数、档位又被当旧帖的）。观测时间一写，下一轮
                    # 就不当重发行了，旧帖那一格当新帖的读，新帖没置顶也会记成「置顶掉了」。表里没有能记「置顶还没按
                    # 新帖写」的地方（写「无置顶」不中性，单选清空要写 None、写回不放），只请人手工清那一格。
                    # 同上，不说哪一格写没写。
                    old_pin = (row.old_post_pin or "").strip()
                    pin_by_hand = (f"；置顶状态这一轮看不到，表里的「{old_pin}」是旧帖的，请人工清空这一格"
                                   f"（不然之后新帖没置顶也会被记成「{settings.pin_status.pinned_lost}」）"
                                   if row.parsed.platform == "xhs" and not verdict.pin_checked
                                   and settings.pin_status.ever_pinned(old_pin) else "")
                    _append_note(fields, f.failure_reason,
                                 f"这一行在原行重发过：评论数是 {settings.display.minute(measured)} 量的，"
                                 f"早于这篇发出来，这一轮按新帖算（旧帖的{dropped}不算）{pin_by_hand}")
            if coupled:
                tag_plan.coupled = coupled
            if verdict.surged and row.surge_time_ms is None:
                fields[f.surge_time] = int(checked_at.timestamp() * 1000)
                # 补一句「这是第一次」，把这一轮和后面几波区分开。
                # ⚠️ 措辞刻意**不说「已记进某某列」**：这句话是在这里定的，
                # 而那一列能不能落表要到 write_back 才知道——表里还没建
                # 「起量时间」时它会被整列挡下（dropped_fields，运行日志会说），
                # 诊断却照样落表。那就成了「表里写着已记录、格子根本不存在」。
                # 同一条纪律在 cli 里已有先例：整列被挡下时连「本轮巡查时间
                # 区间」都不报，因为报一个表里不存在的时刻正是要修的病。
                first = "；这是它第一次起量"
                old = _ms_to_utc(row.old_post_surge_ms)
                if old is not None:
                    # 表里那一格原来有值、读的时候认成了重发前旧帖留下的
                    # （rows.drop_old_post_stamps）：说一声，免得人以为机器覆盖了历史。
                    # 说的是表里**原来**那个值（读得到，那一列就在），这一轮的写不写得进
                    # 照样不说（不说「已记进/已改记」），理由同上。
                    first += (f"（表里原来的「{f.surge_time}」{settings.display.minute(old)} "
                              "早于这篇发出来，是在原行重发前旧帖留下的，不算这一篇的）")
                fields[f.failure_reason] = (
                    fields[f.failure_reason] + first
                )[:500]
            # 赞藏不再写表（四列已去掉）。snapshot.like_count / collect_count
            # 仍然解析、仍然当「这一轮真的量到了东西」的存活证据用
            # （见 _observed / _measured_this_round），只是不落表。
            # 快照只在看到了评论页（有评论、或至少知道评论数）时更新：
            # 空壳轮写「暂无评论」会把上一轮的真实快照抹掉。
            # 命中关键词的那条评论排最前并带「命中」标记。
            if analyze.saw_comment_page(snapshot):
                fields[f.comment_digest] = analyze.format_digest(
                    snapshot, settings.digest, hit=verdict.seed_hit)
                # 同一页评论的机器可读版，和快照同写同不写（表里没建这一列时
                # write_back 会把它挡下，别的列照常写）。
                fields[f.comment_records] = analyze.format_records(
                    snapshot, observed_at_ms=int(checked_at.timestamp() * 1000),
                    seed_keywords=row.seed_keywords)
                # 读者评论拆分五列（W-66，只给下游数据仓库；老表未建时由 write_back 安静跳过）。
                split = analyze.count_reader_comments(snapshot, seed_keywords=row.seed_keywords)
                fields[f.comment_split_status] = split.status
                fields[f.seen_comment_count] = split.seen
                if split.status == analyze.SPLIT_OK:
                    assert split.seeded is not None and split.passerby is not None and split.author is not None
                    fields[f.seeded_comment_count] = split.seeded
                    fields[f.passerby_comment_count] = split.passerby
                    fields[f.author_comment_count] = split.author
                if snapshot.extra_comment_error:
                    _append_note(fields, f.failure_reason, snapshot.extra_comment_error)

        # —— 数据整理过时提醒：评论数比整理那一刻涨了一大截 → 需重新整理 ——
        # 只在这一轮真的量到了评论数时判（失败路径不碰这三格），而且表里
        # 四列齐了才判，见 refresh 的 collation_ready。
        collation_note = ""
        if (collation_ready and touch_tags and snapshot is not None
                and snapshot.comment_count is not None):
            check = analyze.recollect_check(
                collation_text=row.collation_text,
                stored_comments=row.collation_comments,
                stored_interactions=row.collation_interactions,
                comment_count=snapshot.comment_count,
                settings=settings)
            if check is not None:
                if check.baseline_comments is not None:
                    fields[f.collation_comments] = check.baseline_comments
                if check.baseline_interactions is not None:
                    fields[f.collation_interactions] = check.baseline_interactions
                if check.status != row.collation_status:
                    if (collation_status_options is not None
                            and check.status not in collation_status_options):
                        fields[f.failure_reason] = (
                            fields[f.failure_reason]
                            + f"；「{f.collation_status}」里还没建选项「{check.status}」，已跳过"
                        )[:500]
                    else:
                        fields[f.collation_status] = check.status
                if check.note:
                    collation_note = check.note
                    fields[f.failure_reason] = (
                        f"{fields[f.failure_reason]}；{check.note}"
                        if fields[f.failure_reason] else check.note)[:500]

        # 「负面评论快照」跟着「负面状态」一起写：判过就写（命中的几条，
        # 或者「（未命中）」），没判过一个字都不碰。
        # 判过却不写的话，上一轮的负面评论会一直留在格子里，
        # 运营会以为负面还在——那比不写更误导。
        if touch_tags and verdict.negative_checked and pending is not None:
            fields[f.negative_digest] = negatives_mod.format_digest(
                pending, settings.digest, minute=settings.display.minute,
                resolved_now=handled)
        elif touch_tags and verdict.negative_checked:
            fields[f.negative_digest] = analyze.format_negative_digest(
                verdict.negative_hits, settings.digest)

        # —— 蓝词：只在三个时刻扫（analyze.plan_blue_word_scan）——
        # 「蓝词字段」还空着就每轮扫、抓到一次就停；到爆贴、到大爆各再扫一次。
        # 其余轮次评论里冒出什么新词都不动——这几列一个字都不碰。
        # 「蓝词字段」只追加不删除：人工填的、机器此前回填的、竞品的词都原样
        # 保留，蓝词掉了是要人去看的事，不是机器撤掉的事。
        # 「是否截图」只在爆贴（含）以上的那次扫描里、评论里看得到蓝词时翻成
        # 「未截图」：爆贴以下抓到的词只记录不提醒。
        #
        # 这里只登记材料，不直接写列：真正的值在 write_back 里重读现值之后
        # 再拼（人机共用的多选列，整列覆盖），而且「翻开关」必须等「记词」
        # 确认能落表才做——见 BlueWordPlan / _reconcile_blue_words。
        blue_word_plan: Optional[BlueWordPlan] = None
        log_notes = list(verdict.notes)
        if collation_note:
            log_notes.append(collation_note)
        scan = (analyze.plan_blue_word_scan(
                    settings, known_words=row.blue_words,
                    log_text=row.blue_word_sources,
                    read_tier=settings.tags.top_tier(row.current_tags),
                    landed_tier=landed_tier)
                if touch_tags and verdict.blue_words_checked else None)
        fresh = (analyze.new_blue_words(verdict.blue_words, row.blue_words)
                 if scan is not None else [])
        if scan is not None and (fresh or scan.rescan):
            remind = scan.remind and bool(verdict.blue_words)
            pending: Optional[str] = settings.blue_word_shot.pending if remind else None
            if pending and blue_word_shot_options is not None \
                    and pending not in blue_word_shot_options:
                fields[f.failure_reason] = (
                    fields[f.failure_reason]
                    + f"；「{f.blue_word_shot}」里还没建选项「{pending}」，已跳过"
                )[:500]
                pending = None
            when = settings.display.minute(checked_at)
            blue_word_plan = BlueWordPlan(
                field_name=f.blue_words, shot_field=f.blue_word_shot,
                reason_field=f.failure_reason, new_words=fresh,
                snapshot_words=list(row.blue_words), shot_value=pending,
                remind=remind, rescan=scan.rescan, stage=scan.stage,
                hot_tier=settings.tags.hot,
                sources_field=f.blue_word_sources,
                source_lines={
                    s.word: analyze.blue_word_source_line(
                        s, when=when, stage=scan.stage, fmt=settings.digest)
                    for s in verdict.blue_word_sightings if s.word in fresh},
                rescan_line=analyze.blue_word_rescan_line(
                    when=when, stage=scan.stage, visible=verdict.blue_words,
                    excluded=verdict.blue_words_excluded),
                visible=list(verdict.blue_words),
                excluded=list(verdict.blue_words_excluded))
            log_notes.append(
                f"🔵 到了{scan.stage}，蓝词复扫一次" if scan.rescan
                else f"🔵 评论里出现新蓝词：{'、'.join(fresh)}")

        scan_event = None
        if comments_read is None:
            comments_read = status == STATUS_OK
        if comments_read and snapshot is not None and analyze.saw_negative_pool(snapshot):
            identity = row.parsed.content_id
            scan_event = {
                "type": "scan", "at": int(checked_at.timestamp() * 1000),
                "record_id": row.record_id, "post_key": rows_post_key(row),
                "post_key_estimated": not bool(identity),
                "negative_checked": bool(verdict.negative_checked),
                "visible_comments": len(snapshot.comments),
                "hits": [{"id": hit.comment.comment_id,
                          "content": hit.comment.content,
                          "created_at_ms": hit.comment.created_at_ms,
                          "keywords": [hit.keyword]}
                         for hit in journal_hits],
            }

        return Outcome(row.record_id, status, fields, "；".join(log_notes)[:200],
                       credits, cost_yuan, tag_plan=tag_plan, checked_at=checked_at,
                       blue_word_plan=blue_word_plan, scan_event=scan_event,
                       follows=({f.count_observed_at: f.comment_count}
                                if f.count_observed_at in fields else {}))

    def work(row: Row) -> Outcome:
        platform = row.parsed.platform or ""
        with lock:
            dead_reason = dead_platforms.get(platform)
        if dead_reason:
            return Outcome(row.record_id, STATUS_DEFERRED, {},
                           f"{platform} 平台本轮无可用通道，留给下一轮", 0)
        if stop is not None and stop.is_set():
            # 收到 SIGTERM：停止派发新行，**不写回任何字段**——
            # 和软截止完全同一套语义，下一轮自然重捞。
            return Outcome(row.record_id, STATUS_DEFERRED, {}, "运行被终止，留给下一轮", 0)
        if deadline is not None and time.monotonic() >= deadline:
            # 到软截止：**不写回任何字段**。最后更新时间保持原样，下一轮自然重捞；
            # 排队勾保留，运营的手动请求不会被静默吞掉。
            return Outcome(row.record_id, STATUS_DEFERRED, {}, "已到软截止，留给下一轮", 0)

        if not row.parsed.usable:
            verdict = analyze.Verdict(notes=[row.parsed.describe_failure()])
            return finish(row, verdict, None, status=STATUS_SKIPPED, credits=0, touch_tags=False)

        if not forced and row.in_cooldown(settings, now):
            return Outcome(row.record_id, STATUS_COOLDOWN, {},
                           f"{settings.safety.cooldown_seconds} 秒内刚刷过，跳过（不计费）", 0)

        with lock:
            # 这个平台刚连着几行都是二连限流：后面的行只问一次，被限流就直接
            # 留给下一轮，不睡退避、不重试（见 RATE_LIMIT_ROWS_BEFORE_PAUSE）。
            single_attempt = platform in rate_limit_single

        # —— 同篇共享：同一篇内容这一轮只有认领的那一行去取（派发前定好的）——
        # 重复登记的行等它、拿一份结果去做自己的判定，不预留预算、不花钱；
        # 认领的那一行没去取（冷却、预算、截止……），重复行就自己接手照常付钱。
        # 搭车的行（自己没到期、被同篇的到期行带进来的）**只**吃现成的结果：
        # 那一行没刷成，这一行就原样不动，绝不单独花钱。
        planned = plan_calls(row, settings, now)
        key = share_key(planned) if planned else None
        owned = key is not None and owners.get(id(row)) == key
        row_budget: Optional[RowReservation] = None
        fetched: Optional[_Fetched] = None
        try:
            if key is not None and not owned:
                fetched = share.wait(key)
                if fetched is not None and _needs_own_look(row, fetched, settings):
                    # 同篇另一行取的结果里没有 detail 的回答，这一行挂着「查不到」结论：
                    # 评论页证明不了它还在，自己去取（搭车的行就原样不动）。
                    fetched = None
            if fetched is None and not row.ride_along:
                # —— 预算：在发请求**之前**预留行池 + 每次出站尝试前原子领票（SUP-001 / Task D）——
                # 预留必须是**悲观**的：预留时主通道是健康的，可跑到一半它倒了、
                # 这一行就走了贵十几倍的备胎。所以先按「这一行可能被收到的最多的钱」预留行池；
                # 行内每一次真正出站（首次、超时重试、429 重试、最新评论页、楼中楼、详情、降级）
                # 都在发请求前从行池领票，行池不够时向总预算原子追加、越界即拦；
                # 确认免单释放金额预留，`in_doubt=True` / 结果未知保留为可能收费，行收尾自动退回未用余量。
                reserved_yuan = estimate_yuan([row], settings, now, keys=keys,
                                              disabled=disabled, worst_case=True)
                channels = len(providers.usable_order(settings.channels, platform, keys,
                                                      disabled))
                reserved_calls = sum(c.requests for c in planned) * max(1, channels)
                # 小红书详情在 TikHub 上没查成时多发的那一次网页详情（_web_detail）。
                reserved_calls += sum(web_detail_requests(c, settings, keys, disabled)
                                      for c in planned)
                # 小红书评论接口回空壳时当场确认的那一次 detail（只有第一次看到死讯的行
                # 才发，见 rows.gone_check_needed）：活帖不发，但预留时不知道这篇还在不在。
                # 空壳只有 TikHub 会回：本轮用不上 TikHub 的（只配备胎、TikHub 已判死）不预留。
                tikhub_up = providers.TIKHUB in providers.usable_order(
                    settings.channels, platform, keys, disabled)
                gone_check = (platform == "xhs" and gone_check_needed(row, settings)
                              and tikhub_up)
                # 为空壳确认多留的那一截：评论页不是空壳时它留在行预留池里，「有数没条」补查直接先抵它。
                if gone_check:
                    gone_calls, gone_yuan = gone_check_reserve(
                        planned, settings, keys, disabled, channels=channels,
                        planned_calls=reserved_calls, planned_yuan=reserved_yuan)
                    reserved_calls += gone_calls
                    reserved_yuan += gone_yuan
                row_budget = budget.reserve_row(reserved_calls, reserved_yuan)
                if row_budget is None:
                    return Outcome(row.record_id, STATUS_DEFERRED, {},
                                   budget.stopped_reason or "本轮预算已用完，留给下一轮", 0)
                hidden_check: Optional[Callable[[], bool]] = None
                if platform == "xhs" and tikhub_up and hidden_check_needed(row, settings):
                    def afford_hidden_check() -> bool:
                        if row_budget is None:
                            return False
                        more_calls, more_yuan = hidden_check_reserve(
                            planned, settings, keys, disabled, channels=channels)
                        return row_budget.top_up(more_calls, more_yuan, record_stop=False)
                    hidden_check = afford_hidden_check
                # 行上（或同篇另一行上）挂着还没推翻的「查不到」结论：评论页正常也补查 detail。
                # 「有数没条」补查关着时不补，照旧凭评论页（两个开关都关着就是没有这套检查）。
                recheck_visibility = (platform == "xhs" and hidden_check_needed(row, settings)
                                      and (row.has_unresolved_verdict(settings) or key in unresolved_keys))
                fetched = _fetch_one(
                    row, keys, settings, now=now, deadline=deadline, timeout=timeout,
                    disabled=disabled, tally=tally, lock=lock, resolver=resolver,
                    share=share, watch=watch, owned_key=key if owned else None,
                    retry_rate_limit=not single_attempt, gone_check=gone_check,
                    hidden_check=hidden_check, recheck_visibility=recheck_visibility,
                    row_budget=row_budget,
                    comment_extra_budget=comment_extra_budget,
                )
                if _needs_own_look(row, fetched, settings):
                    # 拿到的是同篇另一行（可能是前一张表）取的、没有 detail 回答的结果：
                    # 不吃，自己取一份、带补查。预留的预算还在（抄来的那份不花钱）。
                    fetched = _fetch_one(
                        row, keys, settings, now=now, deadline=deadline, timeout=timeout,
                        disabled=disabled, tally=tally, lock=lock, resolver=resolver,
                        share=None, watch=watch, owned_key=None,
                        retry_rate_limit=not single_attempt, gone_check=gone_check,
                        hidden_check=hidden_check, recheck_visibility=recheck_visibility,
                        row_budget=row_budget,
                        comment_extra_budget=comment_extra_budget,
                    )
        except _Abort as exc:
            if row_budget is not None:
                row_budget.close()
            with lock:
                dead_platforms.setdefault(exc.platform or platform, exc.reason)
                if row_budget is not None:
                    report._vendor_attempts += row_budget.vendor_attempts
                    report._explicit_free_calls += row_budget.waived_calls
                    report._explicit_free_minor_yuan += row_budget.waived_minor_yuan
                    report._unknown_pending_calls += row_budget.unknown_calls
                    report._unknown_pending_minor_yuan += row_budget.unknown_minor_yuan
                    report._confirmed_calls += row_budget.confirmed_calls
                    report._confirmed_spend_minor_yuan += row_budget.confirmed_minor_yuan
                    report.unanswered += row_budget.unknown_calls
                    _merge_provider_buckets(report._by_provider, row_budget.by_provider)
                elif exc.yuan > 0:
                    exc_minor = _to_minor_yuan(exc.yuan, is_charge=True)
                    report._vendor_attempts += 1
                    report._confirmed_calls += 1
                    report._confirmed_spend_minor_yuan += exc_minor
                    b = _ensure_provider_bucket(
                        report._by_provider,
                        providers.SOCIALDATAX if exc.credits > 0 else providers.TIKHUB,
                    )
                    if b is not None:
                        b["attempts"] += 1
                        b["confirmed_calls"] += 1
                        b["confirmed_spend_minor_yuan"] += exc_minor
            spent_yuan = row_budget.committed_yuan if row_budget is not None else exc.yuan
            # 这一行没有完整结论，不写回；但已经花掉的钱要入账。
            return Outcome(row.record_id, STATUS_DEFERRED, {},
                           f"{exc.platform or platform} 平台中止：{exc.reason[:150]}",
                           exc.credits, spent_yuan)
        except Exception:
            if row_budget is not None:
                row_budget.close()
                with lock:
                    report._vendor_attempts += row_budget.vendor_attempts
                    report._explicit_free_calls += row_budget.waived_calls
                    report._explicit_free_minor_yuan += row_budget.waived_minor_yuan
                    report._unknown_pending_calls += row_budget.unknown_calls
                    report._unknown_pending_minor_yuan += row_budget.unknown_minor_yuan
                    report._confirmed_calls += row_budget.confirmed_calls
                    report._confirmed_spend_minor_yuan += row_budget.confirmed_minor_yuan
                    report.unanswered += row_budget.unknown_calls
                    _merge_provider_buckets(report._by_provider, row_budget.by_provider)
                    crashed_row_spend[id(row)] = (0, row_budget.committed_yuan)
            raise
        finally:
            if row_budget is not None:
                row_budget.close()
        if fetched is None:
            # 只有搭车的行会走到这里：同篇那一行这一轮没刷成。
            return Outcome(row.record_id, STATUS_RIDE_SKIPPED, {},
                           "同一篇内容的另一行这一轮没刷成，这一行还没到期，不单独花钱", 0)
        with lock:
            report.failovers += fetched.failovers
            report.unanswered += fetched.unanswered
            report._vendor_attempts += fetched.vendor_attempts
            report._explicit_free_calls += fetched.explicit_free_calls
            report._explicit_free_minor_yuan += fetched.explicit_free_minor_yuan
            report._unknown_pending_calls += fetched.unanswered
            report._unknown_pending_minor_yuan += fetched.unknown_minor_yuan
            report._confirmed_calls += fetched.confirmed_calls
            report._confirmed_spend_minor_yuan += fetched.confirmed_minor_yuan
            _merge_provider_buckets(report._by_provider, fetched.by_provider)
            crashed_row_spend[id(row)] = (fetched.credits, fetched.yuan)
        snapshot, error = fetched.snapshot, fetched.error
        credits, cost_yuan = fetched.credits, fetched.yuan

        def remember(outcome: Outcome) -> Outcome:
            """这一轮现场展开过短链：把 ID 记进「作品ID」，下一轮就不用再展开。
            只在这一行本来就要写回时附带——顺延的行一个字都不写。"""
            if fetched.producing_provider:
                outcome.provider = fetched.producing_provider
            if fetched.expanded_id and outcome.fields:
                value = format_resolved_id(fetched.expanded_id, fetched.expanded_url)
                if value != row.resolved_id_cell:
                    outcome.fields[f.resolved_id] = value
                if outcome.scan_event is not None:
                    # 面板这一刻还只认得链接那个键（「作品ID」写进表之前），
                    # 记成别名，日报才认得出它点的处理状态是这一篇。
                    outcome.scan_event["post_alias"] = outcome.scan_event["post_key"]
                    outcome.scan_event["post_key"] = f"{platform}:{fetched.expanded_id}"
                    outcome.scan_event["post_key_estimated"] = False
            outcome.blind_before = _still_blind(row)
            if outcome.blind_before and outcome.no_answer and f.failure_reason in outcome.fields:
                # 这一轮一个回答都没拿到（刷新失败那一支）：可见性当然也没回答，接着说看不到。
                outcome.fields[f.failure_reason] = _keep_blind_note(
                    str(outcome.fields[f.failure_reason] or ""))
            if fetched.shared:
                # 熔断的样本里只算一次：同一份上游回答抄给了几行，它仍然只是
                # **一次**观测（见 _apply_circuit_breaker）。
                outcome.shared = True
                if outcome.fields:
                    outcome.reason = ("（同篇另一行本轮已取到，这一行没另花钱）"
                                      + outcome.reason)[:200]
            return outcome

        # —— 软截止在这一行开始前就到了：不写回，留给下一轮 ——
        if snapshot is None and error is not None and error.code == "deadline":
            return Outcome(row.record_id, STATUS_DEFERRED, {},
                           "已到软截止，留给下一轮", credits, cost_yuan)

        # —— 预算在拿到首个有效回答前就触顶（如 429 免单退避后重打前调用次数触顶）且未产生费用：顺延 ——
        if (snapshot is None and error is not None
                and error.code == providers.BUDGET_EXCEEDED_CODE
                and not (cost_yuan or credits or fetched.billed)):
            if row_budget is not None:
                budget.release_record()
            return Outcome(row.record_id, STATUS_DEFERRED, {},
                           budget.stopped_reason or error.message or "本轮预算已用完，留给下一轮", 0)

        # —— 二连限流、手里一点数据都没有、一分钱没花：不写回，留给下一轮 ——
        # 退避一次再试还是 429（_fetch_calls 里那句「把这一行留给下一轮」）。以前
        # 这个结果往下掉进「刷新失败」：盖「最近检查时间」、清「排队刷新」的勾——
        # 这一行就按正常节奏等到下一档（8 小时到 3 天），运营勾的排队也像是
        # 「处理完了」。限流对这篇内容什么都没说，和软截止、预算触顶是一回事：
        # 一个字都不写，时间戳和排队勾原样，下一轮自然重捞；不算一次失败的巡查。
        # 评论已经到手、只是后面的 detail 被限流的行不走这里（snapshot 不是 None），
        # 照常按已有数据下结论。
        #
        # ⚠️ 只对**没花钱**的行这样做。主通道收了钱却给了认不出的东西、降到备胎
        # 又被限流，这一行已经付过一次钱；不盖时间戳的话，每 5 分钟一轮都会把
        # 同一批行再买一遍，表里什么都不留、花销没有上限（和「不盖戳的行每一轮
        # 都重取」是同一个坑）。花过钱的行照旧往下走「刷新失败」：盖时间戳，
        # 等它的下一档，花销以行数为界。
        if (snapshot is None and error is not None
                and error.kind is protocol.Failure.RATE_LIMIT):
            with lock:
                if not fetched.shared:
                    # 同篇行抄来的是同一次限流，不重复计。
                    rate_limit_streak[platform] = rate_limit_streak.get(platform, 0) + 1
                    if rate_limit_streak[platform] >= RATE_LIMIT_ROWS_BEFORE_PAUSE:
                        rate_limit_single.add(platform)
            if not (cost_yuan or credits or fetched.billed):
                with lock:
                    rate_limited["rows"] += 1
                if row_budget is not None:
                    budget.release_record()
                return Outcome(row.record_id, STATUS_DEFERRED, {},
                               "上游限流（本轮该平台持续限流，只问了一次），留给下一轮"
                               if single_attempt else
                               "上游限流（退避重试后仍被限流），留给下一轮", 0)
        if snapshot is not None or (error is not None
                                    and error.kind is protocol.Failure.GONE):
            # 上游给了一个真回答（数据，或者「内容没了」）：不是持续限流，重新数，
            # 后面的行恢复正常的退避重试。
            with lock:
                rate_limit_streak.pop(platform, None)
                rate_limit_single.discard(platform)

        # —— 链接形态不被当前配置的通道支持（比如只配 TikHub 的抖音短链）——
        # 这是链接/配置问题，不是上游观测：按「跳过」处理（和坏链接同类），
        # 不进熔断的失效比例分母，也不碰任何标签和定罪计数。
        if snapshot is None and error is not None and error.code == "unsupported_link":
            verdict = analyze.Verdict(notes=[error.operator_text()])
            return remember(finish(row, verdict, None, status=STATUS_SKIPPED,
                                   credits=credits, cost_yuan=cost_yuan, touch_tags=False))

        # 表里「流量状态」已经建了「疑似受限」选项（或测试未传 known_options）时，
        # 第 1 次查不到把「疑似受限」落到流量状态、巡查状态保持「正常」；选项还没建的老表
        # 暂退回巡查状态写「疑似受限」，防止归档行计数清零或复查没查成时丢掉持久嫌疑记号。
        suspect_option_ready = (
            bool(settings.tags.suspect)
            and (known_options is None or settings.tags.suspect in known_options)
        )
        suspect_status = STATUS_OK if suspect_option_ready else STATUS_SUSPECT

        # —— 取不到内容：两击定罪 ——
        if snapshot is None and error is not None and error.kind is protocol.Failure.GONE:
            strikes = _prior_strikes(row, settings) + 1
            # 上游给出权威结论时（错误码 1008「内容已删除」，规范明写「不要重试」）
            # 不必等第二次——它已经确定了，再等一轮只是让运营晚一天看到。
            if error.definitive or strikes >= settings.safety.strikes_before_gone:
                verdict = analyze.gone_verdict(settings, error.operator_text(),
                                               current_tags=row.current_tags)
                outcome = finish(row, verdict, None, status=STATUS_GONE,
                                 credits=credits, cost_yuan=cost_yuan)
                outcome.fields[f.alive_confirmed] = False
            else:
                verdict = analyze.suspect_verdict(settings, strikes, error.operator_text(),
                                                  current_tags=row.current_tags)
                outcome = finish(row, verdict, None, status=suspect_status,
                                 credits=credits, cost_yuan=cost_yuan,
                                 comments_read=False)
                outcome.suspect = True
            outcome.fields[f.consecutive_failures] = strikes
            # 记下失败签名：小样本熔断靠「是不是全都栽在同一个码上」识别上游漂移。
            outcome.failure_code = f"{error.code}"
            outcome.failure_definitive = bool(error.definitive)
            return remember(outcome)

        # —— 取不到内容且不是「确认不存在」：只记，绝不打标签 ——
        if snapshot is None:
            reason = error.operator_text() if error else "没有拿到任何数据"
            checked_at = stamp()
            # 疑似受限的行这一轮没取到：网络失败对「还在不在」没有证据力，不动流量状态
            # （「疑似受限」标签原样留在流量状态里）。旧版行（疑似受限只在巡查状态、流量状态还没
            # 打上）保住巡查状态=疑似受限，免得已归档计数清零后丢掉仅剩的记号；新版行流量状态
            # 里已经有「疑似受限」，巡查状态写回刷新失败如实反映本轮没取到。
            has_suspect_tag = settings.tags.has_suspect(row.current_tags)
            was_suspect = (has_suspect_tag
                           or row.refresh_status == STATUS_SUSPECT
                           or (row.refresh_status == STATUS_OK
                               and bool(row.consecutive_failures)))
            keep_legacy_status = row.refresh_status == STATUS_SUSPECT and not has_suspect_tag
            # 已归档的疑似受限行：1 小时后的复查只给一次（同上面详情没查成的那条）。
            # 这一轮没取到也推进「最近检查时间」，计数不清零的话 24 小时窗口跟着往后挪，
            # 老帖每小时花一次钱停不下来；计数清零，疑似受限留在表上等人看。
            stop_archived = (was_suspect and bool(row.consecutive_failures)
                             and row.refresh_interval_hours(settings, now) is None)
            status = STATUS_SUSPECT if keep_legacy_status else STATUS_FAILED
            suspect_label = settings.tags.suspect or STATUS_SUSPECT
            if stop_archived:
                notes = [f"⚠ 这一轮没取到（{reason}），{suspect_label}不变；"
                         "帖子已归档，不再自动复查，请点开确认，或勾「排队刷新」再查一次"]
            elif was_suspect:
                notes = [f"⚠ 这一轮没取到（{reason}），{suspect_label}不变，下一轮再查"]
            else:
                notes = [reason]
            outcome = Outcome(
                row.record_id,
                status,
                _base_fields(settings, status=status, notes=notes,
                             checked_at=checked_at),
                reason,
                credits,
                cost_yuan,
                checked_at=checked_at,
            )
            if was_suspect:
                outcome.failure_code = NOTE_UNREACHABLE   # 没有新的死讯：熔断不拦、不算嫌疑
            outcome.failure_kind = error.kind.value if error else ""
            if error is not None:
                # 错误码另记一格：failure_code 是熔断看的（只该有 GONE 路径的码），不能混进来。
                outcome.failure_channel, outcome.failure_call = error.channel, error.call
                outcome.failure_err_code = error.code
                outcome.failure_said = error.message[:200]
            outcome.no_answer = True
            if stop_archived:
                outcome.fields[f.consecutive_failures] = 0
            # ⚠️ 刻意不涨「连续失败次数」（上面已归档的那条只清零）：超时、5xx、限流这类失败对
            # 「内容还在不在」没有任何证据力。把它们也计进去，等于让一次
            # 网络抖动为下一次非权威 GONE 嫌疑「预热」定罪计数——
            # 单次嫌疑就能把活帖标成已失效，正是两击定罪要防的误伤。
            # 这个计数器只由 GONE 路径累加、由成功路径清零。
            return remember(outcome)

        if (snapshot.visibility_inconclusive and not snapshot.visibility_restricted
                and _still_blind(row)):
            # 上一轮是「数据通道看不到」，这一轮详情接口又没给回答（超时、额度、接口出错……）：
            # 照上一轮算，排在诊断最前面（analyze.decide）。只有真回答了（看得到 / 查不到）才清掉。
            # 换一份快照再改：同篇别的行可能共用这一份（FetchShare）。
            snapshot = replace(snapshot, visibility_restricted=True, hidden_note_check=(
                f"{STILL_BLIND}；{snapshot.hidden_note_check}" if snapshot.hidden_note_check
                else STILL_BLIND))
        verdict = analyze.decide(
            snapshot,
            settings,
            previous_comment_count=row.previous_comment_count,
            age_hours=row.age_hours(now),
            seed_keywords=row.seed_keywords,                  # 评论关键词组，任一命中即算命中
            negative_keywords=row.negative_keywords,          # 负面/竞品词，复用同一份评论页
            current_tags=row.current_tags,                    # 热度档位的棘轮要看现有档位
            current_pin_status=row.pin_status,                # 区分「掉了」和「从来没有」
            eval_baseline_count=row.eval_baseline_count,      # 评估中的增长判据
            eval_baseline_at=_ms_to_utc(row.eval_baseline_ms),
            now=now,
            eval_unready=eval_unready,
            throttle_baseline=row.throttle_baseline,          # 疑似限流恢复了没有
            throttle_tracked=throttle_ready,
        )
        if row.publish_time_inferred(now):
            # 刷新节奏是从链接 ID 推出来的：说一声，免得运营以为「发布时间」那一格
            # 空着也没关系——热度档位和表里自己的公式（下次检查时间）还是要靠它。
            created = _ms_to_utc(row.id_publish_ms(now))
            if created is not None:
                verdict.notes.append(
                    f"「{f.publish_time}」是空的，刷新节奏按链接 ID 推算"
                    f"（ID 生成于 {created.astimezone(settings.display.tz()):%Y-%m-%d}，"
                    "按定时发布最晚的情况保守算）；补上发布时间就以表里的为准")
        if error is not None:
            verdict.notes.append(f"（detail 未取到：{error.operator_text()[:120]}）")
        if snapshot.points_balance is not None:
            with lock:
                # 取**最小**值而不是「最后一个线程写的那个」：余额随消费单调下降，
                # 最小值就是这一轮结束时的真实余额。裸赋值的结果由线程完成顺序
                # 决定，可能显示一个较高的旧余额——一个会高报余额的资金监控
                # 比没有监控更危险。
                report.points_balance = (
                    snapshot.points_balance if report.points_balance is None
                    else min(report.points_balance, snapshot.points_balance))

        if snapshot.unreachable:
            # 评论页是真的、detail 却查不到这篇：两击定罪，不打风控中（见 _unreachable_outcome）。
            status, strikes = _unreachable_outcome(
                row, verdict, snapshot, settings,
                suspect_option_ready=suspect_option_ready)
            outcome = finish(row, verdict, snapshot, status=status,
                             credits=credits, cost_yuan=cost_yuan, comments_read=True)
            outcome.fields[f.consecutive_failures] = strikes
            if status == STATUS_GONE:
                outcome.fields[f.alive_confirmed] = False
            else:
                outcome.suspect = True
            outcome.failure_code = NOTE_UNREACHABLE
            return remember(outcome)

        # 之前判过已失效 / 记过一次查不到、这一轮详情没查成：评论页本来就是好的（查不到的帖
        # 评论接口照常回答），证明不了别人打得开。结论不动，等详情接口真的答上来。
        # 不只看上一轮的巡查状态：中间夹一轮刷新失败，状态是「刷新失败」，失效标签和
        # 计数却都还在（刷新失败不动它们），照样算。
        strikes = row.consecutive_failures
        held_gone = row.refresh_status == STATUS_GONE or (
            row.refresh_status == STATUS_FAILED
            and (settings.tags.has_dead(row.current_tags)
                 or (strikes or 0) >= settings.safety.strikes_before_gone))
        # 疑似受限不看计数：已归档的行停止自动复查时计数清零，运营再手动排队刷新、
        # detail 又没查成，也不能就此放回正常（标签留在流量状态里）。
        was_suspect = _is_suspect(row, settings)
        held_strike = was_suspect or (
            row.refresh_status in (STATUS_OK, STATUS_FAILED) and (strikes or 0) >= 1)
        if snapshot.visibility_inconclusive and (held_gone or held_strike):
            suspect_label = settings.tags.suspect or STATUS_SUSPECT
            if held_gone:
                # 失效标签也留着：不加回去的话 tags.merge 会把它当机器结论撤掉。
                dead = settings.tags.link_dead
                if dead and settings.tags.has_dead(row.current_tags):
                    verdict.tags.add(dead)
                verdict.notes.insert(0, (
                    f"⚠ 这篇已判{STATUS_GONE}（连续 {strikes or 0} 次查不到），"
                    "这一轮详情接口没查成，结论不变，下一轮再查"))
                status = STATUS_GONE
            else:
                # 疑似受限标签也留着（巡查状态保持正常，选项未建时退回巡查状态=疑似受限）：
                # 不加回去的话 tags.merge 会撤掉它。
                if settings.tags.suspect:
                    verdict.tags.add(settings.tags.suspect)
                if not strikes:
                    # 已归档、自动复查已经停了（计数清零）的疑似受限，运营手动排队刷新又没查成。
                    verdict.notes.insert(0, (
                        f"⚠ 之前查不到这篇（{suspect_label}），这一轮详情接口还是没查成，"
                        "结论先不变；请点开确认，或过一会儿再勾「排队刷新」"))
                elif row.refresh_interval_hours(settings, now) is None:
                    # 已归档：1 小时后的复查只给一次（rows.Row.ARCHIVED_SUSPECT_WINDOW_HOURS）。
                    # 每次没查成都推进「最近检查时间」，窗口跟着往后挪，老帖会每小时花一次钱
                    # 停不下来。计数清零就不再自动复查；疑似受限留在表上（今日待办）等人看。
                    verdict.notes.insert(0, (
                        f"⚠ 上一轮查不到这篇（{suspect_label}），这一轮详情接口没查成；"
                        "帖子已归档，不再自动复查，请点开确认，或勾「排队刷新」再查一次"))
                    strikes = 0
                else:
                    hold = settings.safety.breaker_recheck_hours
                    if was_suspect:
                        note = (f"⚠ 上一轮查不到这篇（{suspect_label}），这一轮详情接口没查成，"
                                f"{hold:g} 小时后再查")
                    else:
                        tag_note = (f"流量状态打「{suspect_label}」" if suspect_option_ready
                                    else STATUS_SUSPECT)
                        note = (f"⚠ 之前查不到过这篇（连续 {strikes} 次），这一轮详情接口没查成"
                                f" → {tag_note}，{hold:g} 小时后再查")
                    verdict.notes.insert(0, note)
                status = suspect_status
            outcome = finish(row, verdict, snapshot, status=status,
                             credits=credits, cost_yuan=cost_yuan, comments_read=True)
            if not held_gone:
                outcome.suspect = True
            if strikes is not None:
                outcome.fields[f.consecutive_failures] = strikes
            outcome.failure_code = NOTE_UNREACHABLE   # 熔断不拦、不算嫌疑：这一轮没有新的死讯
            return remember(outcome)

        outcome = finish(row, verdict, snapshot, status=STATUS_OK,
                         credits=credits, cost_yuan=cost_yuan)
        outcome.fields[f.consecutive_failures] = 0
        # 「已确认存活」只要这一轮真的量到了数字（哪怕是 0）就打勾——
        # 巡查状态=正常本身就是这篇内容还在的证明，不需要互动数字非零。
        # 评论页空壳 + detail 兜底也失败的轮次对存亡零信息，复选框不动。
        if _measured_this_round(snapshot):
            outcome.fields[f.alive_confirmed] = True
        return remember(outcome)

    def guarded(row: Row) -> Outcome:
        """行级异常隔离（ROB-003）。

        `work` 里除了 _Abort 之外的任何异常，原来会经 pool.map 重新抛出，
        refresh() 直接不返回 report——这张表所有**已经花过钱**的行一条都不写回，
        多表时还会阻断后续的表。一条脏数据、一次上游形状漂移就能造成这个后果。

        所以这里兜住 Exception（不兜 BaseException：KeyboardInterrupt /
        SystemExit 该照常穿透），把这一行记成「刷新失败」并带上 traceback 摘要。
        与其它 STATUS_FAILED 路径一致：写状态和诊断、推进最近检查时间、
        清排队勾——让它按正常节奏重试，而不是每一轮都在同一个 bug 上重复花钱。
        """
        try:
            outcome = work(row)
            with lock:
                crashed_row_spend.pop(id(row), None)
            return outcome
        except Exception as exc:  # noqa: BLE001
            with lock:
                spent_credits, spent_yuan = crashed_row_spend.pop(id(row), (0, 0.0))
            detail = f"{type(exc).__name__}: {exc}"
            say(f"  ⚠ {row.record_id} 处理时抛异常：{detail}")
            say("    " + traceback.format_exc().strip().replace("\n", "\n    "))
            reason = f"内部错误，本行已跳过：{detail}"[:300]
            checked_at = stamp()
            return Outcome(
                row.record_id,
                STATUS_FAILED,
                _base_fields(settings, status=STATUS_FAILED, notes=[reason],
                             checked_at=checked_at),
                reason,
                spent_credits,
                spent_yuan,
                checked_at=checked_at,
            )

    pending = list(rows)
    # —— 同篇共享：派发之前按顺序认领，谁去取就定了（见 FetchShare）——
    # 必须在进线程池之前做：在线程里各自去抢，两行同时在飞的时候后一行看不到
    # 前一行（又付一次预算），搭车的行还可能抢在到期行前面看见空的。
    # 搭车的行不认领：它们只吃现成的。
    owners: dict[int, tuple] = {}
    # 同篇里有哪一行挂着还没推翻的「查不到」结论（Row.verdict_unresolved）：去取的那一行
    # 也要补查 detail，不然照抄的那一行拿到一份只有评论页的结果，就被放回正常了。
    unresolved_keys: set[tuple] = set()
    for row in pending:
        try:
            if not row.parsed.usable:
                continue
            planned = plan_calls(row, settings, now)
        except Exception:  # noqa: BLE001
            # 行级异常隔离（ROB-003）同样管到这里：这一行不认领，让它进了
            # 线程池之后照常在 guarded 里被记成「刷新失败」，别的行不受影响。
            continue
        if not planned:
            continue
        claimed = share_key(planned)
        if row.has_unresolved_verdict(settings):
            unresolved_keys.add(claimed)
        if not row.ride_along and share.claim(claimed):
            owners[id(row)] = claimed

    def dispatch(row: Row) -> Outcome:
        try:
            outcome = _clear_old_post_strikes(row, guarded(row), settings)
            outcome.platform = getattr(getattr(row, "parsed", None), "platform", "") or ""
            return outcome
        finally:
            claimed = owners.get(id(row))
            if claimed is not None:
                # 认领了却没去取（冷却、预算、截止、跳过……）：放开，等它的行自己接手。
                share.release(claimed)

    with ThreadPoolExecutor(max_workers=max(1, settings.max_concurrency)) as pool:
        for outcome in pool.map(dispatch, pending):
            report.outcomes.append(outcome)
            # 行首的时间是**这一行的**「最近检查时间」，和写进表里的是同一个值。
            # pool.map 按提交顺序产出，日志行的打印时刻可能比实际处理晚好几秒
            # （前一行卡住时后几行会一起冲出来），所以不能拿日志自己的时间戳去
            # 对表——必须把落表的那个值直接打出来。顺延/冷却的行没有时间戳，
            # 留空占位，一眼就能看出「这一行本轮没动过时间」。
            when = (settings.display.clock(outcome.checked_at)
                    if outcome.checked_at else "  --  ")
            say(f"  [{when}] {outcome.record_id} → {outcome.status} "
                f"{outcome.reason}".rstrip())

    report.dead_platforms = dict(dead_platforms)
    report.disabled_channels = disabled_reasons(disabled)
    report.budget_stopped = budget.stopped_reason
    if dead_platforms:
        report.aborted_reason = "；".join(
            f"{platform}：{reason}" for platform, reason in sorted(dead_platforms.items()))
        report.fatal = True
    else:
        deferred = sum(1 for o in report.outcomes if o.status == STATUS_DEFERRED)
        if deferred:
            limited = min(rate_limited["rows"], deferred)
            if limited >= deferred:
                cause = "上游限流"
            else:
                cause = budget.stopped_reason or "到达软截止"
                if limited:
                    cause += f"；其中 {limited} 行是上游限流"
            report.aborted_reason = f"{deferred} 行未处理（{cause}），留给下一轮"
    report.rate_limited_rows = rate_limited["rows"]

    report.used_providers = dict(tally)
    report.short_links_expanded = resolver.expanded
    report.short_links_failed = resolver.failed
    report.shared_rows = share.hits - shared_before
    report.contract_trips = list(watch.tripped[tripped_before:])
    _apply_circuit_breaker(report, settings)
    return report


# 结构化事件的四种类型。面板靠它们把一轮跑成什么样从日志里还原出来，
# 所以每条都带 event 字段——少了它，消费方只能靠「有没有 record_id」猜。
EVENT_RUN_START = "run_start"
EVENT_TABLE = "table"
EVENT_ROW = "row"
EVENT_RUN_END = "run_end"


def emit(sink: Optional[Callable[[dict[str, Any]], None]], event: str,
         **payload: Any) -> None:
    """发一条结构化事件。**任何异常都吞掉。**

    日志出问题绝不能影响业务流程——一轮已经付过钱的结果，不该因为
    序列化一个奇怪的值失败就丢掉。
    """
    if sink is None:
        return
    try:
        sink({"event": event, **payload})
    except Exception:  # noqa: BLE001
        pass


def emit_run_events(report: RunReport, sink: Optional[Callable[[dict[str, Any]], None]],
                    **context: Any) -> None:
    """把这份 report 发成结构化事件：一条表级汇总 + 每行一条。

    **必须在所有熔断都定案之后调用**（单表熔断在 refresh 末尾、跨表熔断在
    调用方那一层）。在行跑完时就发的话，一旦事后触发熔断，
    原本记成「已失效」的行会被改写成「刷新失败」再落表——
    看板和告警消费到的就是一个比表里更吓人的结论，
    而这恰恰发生在上游故障、最不该误报的时候。

    表级汇总（EVENT_TABLE）是给面板用的：从容器日志里还原「这一轮哪张表
    处理了多少行、花了多少、有没有熔断、降级几次」，不用把几百条行级事件
    都拉回来自己加总。行级事件仍然照发，排查具体某一行时要用。
    """
    if sink is None:
        return
    first = min((o.checked_at for o in report.outcomes if o.checked_at), default=None)
    last = max((o.checked_at for o in report.outcomes if o.checked_at), default=None)
    emit(sink, EVENT_TABLE, **{
        **context,
        "rows": len(report.outcomes),
        "counts": report.counts(),
        "cost_yuan": round(report.cost_yuan, 6),
        "credits": report.credits,
        "used_providers": dict(report.used_providers),
        "failovers": report.failovers,
        "short_links_expanded": report.short_links_expanded,
        "short_links_failed": report.short_links_failed,
        "shared_rows": report.shared_rows,
        "unanswered": report.unanswered,
        "breaker_tripped": report.breaker_tripped,
        "breaker_attempted": report.breaker_attempted,
        "breaker_gone": report.breaker_gone,
        "breaker_confirmed": report.breaker_confirmed,
        "budget_stopped": report.budget_stopped,
        "rate_limited_rows": report.rate_limited_rows,
        "dead_platforms": dict(report.dead_platforms),
        "disabled_channels": dict(report.disabled_channels),
        "failed_kinds": failed_kinds(report),
        "failed_detail": failed_detail(report),
        "answered_rows": answered_rows(report),
        "answered_by_platform": answered_by_platform(report),
        "aborted_reason": report.aborted_reason,
        "fatal": report.fatal,
        "points_balance": report.points_balance,
        "cost_ledger": report.cost_ledger(),
        "checked_from": first.isoformat() if first else None,
        "checked_to": last.isoformat() if last else None,
    })
    for outcome in report.outcomes:
        emit(sink, EVENT_ROW, **{
            **context,
            "record_id": outcome.record_id,
            "status": outcome.status,
            "reason": outcome.reason,
            "cost_yuan": round(outcome.cost_yuan, 6),
            "credits": outcome.credits,
            "failure_code": outcome.failure_code,
            "breaker_tripped": report.breaker_tripped,
        })


def merge_report_ledgers(
    reports: Iterable[RunReport],
    *,
    provider: Optional[str] = None,
) -> dict[str, Any]:
    """合并一轮多张表的巡查分类账（精确整数纳元累加，CNY；指定 provider 时仅合并该供应商账户）。"""
    rep_list = list(reports)
    if provider is not None:
        prov = str(provider).strip().lower()
        return balance_mod.merge_spend_ledgers(
            [r.cost_ledger(provider=prov) for r in rep_list],
            currency=balance_mod.CURRENCY_CNY,
            usd_to_cny=providers.usd_to_cny(),
            service="linkcheck.patrol",
            provider=prov,
        ).to_dict()
    merged = balance_mod.merge_spend_ledgers(
        [r.cost_ledger() for r in rep_list],
        currency=balance_mod.CURRENCY_CNY,
        usd_to_cny=providers.usd_to_cny(),
        service="linkcheck.patrol",
    ).to_dict()
    all_provs = sorted({p for r in rep_list for p in r._known_providers()})
    if all_provs:
        merged["by_provider"] = {
            p: merge_report_ledgers(rep_list, provider=p) for p in all_provs
        }
    return merged


def reconcile_patrol_balance(
    reports: RunReport | Iterable[RunReport],
    *,
    provider: str = providers.TIKHUB,
    account_currency: Optional[str] = None,
    balance_delta_usd: Optional[float] = None,
    balance_before_usd: Optional[float] = None,
    balance_after_usd: Optional[float] = None,
    usd_to_cny: Optional[float] = None,
    peer_ledgers: Iterable[Any] = (),
    shared_account: bool = True,
) -> dict[str, Any]:
    """将单表或多表指定供应商（默认 TikHub）的巡查分类账与该供应商账户余额差对账，绝不混入其他供应商花费。"""
    prov = str(provider or providers.TIKHUB).strip().lower()
    acct_cur = (
        account_currency
        if account_currency is not None
        else (balance_mod.CURRENCY_CNY if prov == providers.SOCIALDATAX else balance_mod.CURRENCY_USD)
    )
    local = (
        reports.cost_ledger(provider=prov)
        if isinstance(reports, RunReport)
        else merge_report_ledgers(reports, provider=prov)
    )
    rate = providers.usd_to_cny() if usd_to_cny is None else float(usd_to_cny)
    return balance_mod.reconcile_shared_balance(
        balance_delta=balance_delta_usd,
        balance_before=balance_before_usd,
        balance_after=balance_after_usd,
        local_ledger=local,
        peer_ledgers=peer_ledgers,
        account_currency=acct_cur,
        usd_to_cny=rate,
        shared_account=shared_account,
        provider=prov,
    )


def _is_second_look(outcome: Outcome, settings: Settings) -> bool:
    """这一行的失效判定是不是**第二次**看到取不到内容。

    熔断最多拦一次：第一次整批取不到，当上游故障处理、只记一次失败；
    等待期过后再看一次仍然取不到，就按两击定罪判失效往下走，熔断不再拦
    （owner 2026-09 拍板：「最多两次，两次还不行就算失效」）。
    否则上游真出了一次长故障、或者一张本来就全是死链的复查表，
    会让同一批行每轮重刷、每轮再熔断，永远得不到结论。

    判据是这一轮写出去的「连续失败次数」已达定罪线：那个数 = 上一轮的
    计数 + 1，所以 ≥ strikes_before_gone 就意味着上一轮已经记过至少一次。
    权威死讯（1008、抖音 filter_list）第一次看到时计数也只是 1，
    同样会被熔断拦一次——熔断存在的理由之一就是「权威信号本身漂移了」。
    """
    if outcome.status not in (STATUS_GONE, STATUS_SUSPECT) and not outcome.suspect:
        return False
    strikes = outcome.fields.get(settings.fields.consecutive_failures) or 0
    return strikes >= settings.safety.strikes_before_gone


def _breaker_exempt(outcome: Outcome) -> bool:
    """评论、详情两个接口都确认没了的死讯（shell_no_note），以及评论页是真的、详情查不到
    这篇的那一类（note_unreachable）：熔断不拦，也不算嫌疑。

    熔断防的是上游出故障、却回了一个看着像「内容没了」的答案。这种行是两个
    不同接口各回了一个正常形态的答案（评论接口的空壳、detail 的 data 为 []），
    都说没有这篇笔记。TikHub 真出故障时回的是报错和错误码（不收费），走不到这里，
    不会把活帖说成没了。

    以前它和 1008 一样被比例熔断拦一次，可成批掉帖是真会发生的：2026-12-07、
    12-08 运营成批勾老帖复查（让博主把藏起来的笔记重新打开），一批里 20%～40%
    都没了，熔断每次都当成上游故障，面板先写「刷新失败：疑似上游故障」，
    1 小时后才变「已失效」（owner 2026-12-08 拍板：双接口确认的直接判失效，不走熔断）。

    它仍算「打过上游」的样本（分母），只是不算嫌疑（分子）：同一批里剩下的
    启发式空壳照常按比例熔断。
    """
    if outcome.failure_code == NOTE_UNREACHABLE:
        # 评论页是真的、detail 说没有这篇（_unreachable_outcome）：同样是两个接口各回了一个
        # 正常形态的答案。它本来就走两击定罪，熔断再拦一次只会把第一次的「疑似受限」
        # 改写成「刷新失败：疑似上游故障」——运营成批勾老帖复查时，一批里藏起来的多是常事。
        return outcome.status in (STATUS_GONE, STATUS_SUSPECT) or outcome.suspect
    return outcome.status == STATUS_GONE and outcome.failure_code == providers.SHELL_NO_NOTE


def _apply_circuit_breaker(report: RunReport, settings: Settings) -> None:
    """一批里失效比例异常偏高 → 判定为上游故障，撤销所有标签写入。

    几百条笔记不可能在同一小时里被集体删除。真发生这种事，一定是上游挂了或者
    错误话术改版了，而不是内容真出事。宁可这一轮不打标签，也不能把整张表刷红。

    但熔断**只拦第一次**：被拦下的行照常盖时间戳、记一次失败，等待期
    （Safety.breaker_recheck_hours）过后复查一次，第二次仍取不到就判失效，
    不再进熔断的样本（见 _is_second_look）。

    评论、详情两个接口都确认没了的行不算嫌疑、也不被作废（见 _breaker_exempt）。
    """
    # 分母只算真正打过上游的行：冷却/坏链接/软截止顺延的行没有产生任何
    # 「取不到内容」的观测，混进分母会稀释失效比例，让该熔的批熔不了。
    # 第二次看到失效的行也不算：它们的结论已经定了，熔断管不着。
    # 同一篇内容的几行共用的是**同一次**上游回答（FetchShare）：抄过去的那几份
    # 不另算样本，否则一条死链登记三行就能凑满小样本熔断的门槛。
    attempted = [o for o in report.outcomes
                 if o.status not in _NOT_ATTEMPTED and not o.shared
                 and not _is_second_look(o, settings)]
    total = len(attempted)
    confirmed = [o for o in attempted if _breaker_exempt(o)]
    suspects = [o for o in attempted
                if (o.status in (STATUS_GONE, STATUS_SUSPECT) or o.suspect)
                and not _breaker_exempt(o)]
    gone = len(suspects)
    soft_codes: dict[str, int] = {}
    for outcome in suspects:
        if outcome.failure_definitive:
            continue
        key = outcome.failure_code or "unknown"
        soft_codes[key] = soft_codes.get(key, 0) + 1
    # 样本先记在 report 上再决定熔不熔：跨表熔断要用作废前的原始计数。
    report.breaker_attempted, report.breaker_gone = total, gone
    report.breaker_confirmed = len(confirmed)
    report.breaker_soft_codes = soft_codes
    if total >= settings.safety.breaker_min_sample:
        if gone / total > settings.safety.breaker_gone_ratio:
            _void_gone_writes(report, settings, gone, total)
        return
    if _uniform_failure(total, soft_codes, settings):
        _void_gone_writes(report, settings, gone, total,
                          extra="、且全部栽在同一个非权威错误码上")


def _uniform_failure(total: int, soft_codes: dict[str, int], settings: Settings) -> bool:
    """小样本的第二道熔断（ROB-010）。

    比例闸门要 10 行样本才生效，而 queue 模式一批常常只有三五行——
    上游把所有笔记都译成 empty_shell 的那种漂移，在小批次上完全没有保护，
    两轮之后一批活帖就全被标成「已失效」。

    判据有三条，缺一不可：
    1. 打过上游的行数够小样本线（默认 3）；
    2. **每一行**都判了失效/嫌疑；
    3. 全部栽在**同一个非权威错误码**上。

    第 3 条里的「非权威」是这道闸不误伤真实死讯的关键：真被删掉的内容拿到的是
    有契约的权威码（SocialDataX 1008、TikHub 小红书 detail 空列表 / 抖音
    filter_list 命中），它们不进这张表，所以「一张只有三行、三条都真被删了」
    的表照常能判「已失效」。被挡住的是启发式信号（empty_shell、not_found）
    整批一致命中——那是上游改了话术或 schema，不是内容集体消失。
    """
    if total < settings.safety.breaker_uniform_min_sample:
        return False
    return len(soft_codes) == 1 and sum(soft_codes.values()) == total


def apply_cross_run_breaker(reports: list[RunReport], settings: Settings) -> bool:
    """跨表熔断：把同一轮里多张表的观测合起来再算一次失效比例。

    多表部署下每张表可能只有三五行，单表永远凑不满 breaker_min_sample——
    但上游故障是通道级的，跟行分在哪张表没关系，样本理应全局算。
    这里用各 report 在单表熔断**之前**记下的原始计数（见 breaker_attempted），
    已经自己熔断过的表不重复作废（诊断信息会追加两遍），
    但它的样本照常计入全局比例。触发时返回 True，调用方据此提示。
    """
    total = sum(r.breaker_attempted for r in reports)
    gone = sum(r.breaker_gone for r in reports)
    soft_codes: dict[str, int] = {}
    for report in reports:
        for code, count in report.breaker_soft_codes.items():
            soft_codes[code] = soft_codes.get(code, 0) + count

    uniform = False
    if total < settings.safety.breaker_min_sample:
        uniform = _uniform_failure(total, soft_codes, settings)
        if not uniform:
            return False
    elif gone / total <= settings.safety.breaker_gone_ratio:
        return False

    for report in reports:
        if not report.breaker_tripped:
            _void_gone_writes(
                report, settings, gone, total,
                extra="、且全部栽在同一个非权威错误码上" if uniform else "")
            report.breaker_scope = "cross"
    return True


def _void_gone_writes(report: RunReport, settings: Settings, gone: int, total: int,
                      *, extra: str = "") -> None:
    """熔断的执行动作：把这份 report 里**第一次**看到的失效判定降级成「记一次失败」。

    gone/total 是触发熔断的样本（单表熔断是本表的，跨表熔断是全局合计的），
    只用于诊断文案，让运营看到判定被作废的依据。

    作废的是**结论**，不是**这一轮**：不改流量状态、不摘「已确认存活」的勾，
    但照常盖「最近检查时间」、连续失败次数 +1、排队勾保留。这样下一轮
    不会把同一批行原样重刷（首轮小闸和「从没刷过」都认时间戳），选行时
    按 Safety.breaker_recheck_hours 挡一段，到点复查一次；第二次还取不到
    就是两击定罪，熔断不再拦（_is_second_look）。

    以前这里连时间戳和计数都撤掉，承诺「宁可这一轮什么都不写」——结果是
    cron 每 5 分钟把同一批 50 行重刷一遍、每遍再熔断，一天烧两百多块，
    没有任何东西让它停（2026-09「LNKT复查」）。
    """
    report.breaker_tripped = True
    f = settings.fields
    for outcome in report.outcomes:
        if _is_second_look(outcome, settings) or _breaker_exempt(outcome):
            # 第二次了，或者两个接口都确认没了：结论照写，标签照打。
            continue
        outcome.fields.pop(f.traffic_status, None)
        if outcome.tag_plan is not None:
            for col in outcome.tag_plan.coupled:
                outcome.fields.pop(col, None)
            outcome.tag_plan = None
        if outcome.blue_word_plan is not None:
            # 本轮流量状态被熔断作废，不按作废的档位写蓝词复扫/提醒账；下一正常轮会重扫。
            outcome.blue_word_plan = None
        if outcome.status in (STATUS_GONE, STATUS_SUSPECT) or outcome.suspect:
            outcome.status = STATUS_FAILED
            outcome.suspect = False
            # 「已确认存活=取消」作废：上游故障轮不能把一批活帖的勾全摘掉。
            outcome.fields.pop(f.alive_confirmed, None)
            # 排队勾保留：运营的请求还没得到答案，等待期过后自动再看一次。
            # 时间戳和计数**保留**：它们就是「已经看过一次」的跨轮记忆。
            outcome.fields.pop(f.queued, None)
            # 追加而不是覆盖：原始错误文案里带着 request_id，是找厂商排查的唯一凭据。
            original = str(outcome.fields.get(f.failure_reason) or "")
            hold = settings.safety.breaker_recheck_hours
            hold_text = f"{hold:g} 小时" if hold != int(hold) else f"{int(hold)} 小时"
            note = (
                f"本批 {gone}/{total} 行都取不到内容{extra}，疑似上游故障而非内容失效，"
                f"本轮不改流量状态；已记第 1 次失败，{hold_text}后自动复查，再取不到即判失效"
            )
            outcome.fields[f.refresh_status] = STATUS_FAILED
            outcome.fields[f.failure_reason] = (
                f"{original}；{note}" if original else note
            )[:500]
            if outcome.blind_before:
                outcome.fields[f.failure_reason] = _keep_blind_note(outcome.fields[f.failure_reason])


# ---------- 与飞书表的对接 ----------


def row_from_record(record: dict[str, Any], settings: Settings, *,
                    now: Optional[datetime] = None) -> Row:
    """一条飞书 record → 一个 Row。**纯函数，不发请求。**

    抽出来是为了给第二个读侧用：监控面板要按更宽的列做一次 search
    （它还要 巡查状态/负面状态/诊断信息 这些判定链路用不到的列），
    但「这一格怎么读成 Row 的哪个字段」必须和 load_rows 逐字相同——
    两处各写一遍的话，面板算出来的「到期几行、预计多少钱」迟早和
    真正开跑时不是一个数，而那正是最难发现的一类不一致。

    读完再过一道 rows.drop_old_post_stamps：在原行重发（TV D-207）以后，早于这篇
    帖子最早可能存在的时刻的「起量时间」「评估基线时间」是旧帖留下的，读成空着
    （表里不动）；评论数也是那之前量的（「评论数观测时间」，没有就看「最近检查时间」），
    这一行就按新帖读：上次评论数、旧档位、置顶状态、失效记录都不算（Row.old_post_measured）。
    now 是「此刻」（发布时间在不在未来、链接 ID 时间可不可信拿它比），
    不传就是现在；巡查和面板传它们自己的那个时刻。
    """
    f = settings.fields
    cells = record.get("fields") or {}
    row = Row(
        record_id=record.get("record_id") or "",
        link_cell=feishu.read_text(cells.get(f.link)),
        publish_time_ms=feishu.read_timestamp_ms(cells.get(f.publish_time)),
        seed_keywords=feishu.read_keywords(cells.get(f.seed_keywords)),
        negative_keywords=feishu.read_keywords(cells.get(f.negative_keywords)),
        current_tags=feishu.read_multi_select(cells.get(f.traffic_status)),
        previous_comment_count=feishu.read_int(cells.get(f.comment_count)),
        last_updated_ms=feishu.read_timestamp_ms(cells.get(f.last_updated)),
        count_observed_ms=feishu.read_timestamp_ms(cells.get(f.count_observed_at)),
        consecutive_failures=feishu.read_int(cells.get(f.consecutive_failures)) or 0,
        channel_blind_before=providers.RESTRICTED_MARK in feishu.read_text(cells.get(f.failure_reason)),
        pin_status=feishu.read_text(cells.get(f.pinned_status)),
        comment_status=feishu.read_text(cells.get(f.comment_status)),
        surge_time_ms=feishu.read_timestamp_ms(cells.get(f.surge_time)),
        queued=feishu.read_bool(cells.get(f.queued)),
        refresh_status=feishu.read_text(cells.get(f.refresh_status)),
        blue_words=feishu.read_multi_select(cells.get(f.blue_words)),
        blue_word_sources=feishu.read_text(cells.get(f.blue_word_sources)),
        eval_baseline_count=feishu.read_int(cells.get(f.eval_baseline_count)),
        eval_baseline_ms=feishu.read_timestamp_ms(cells.get(f.eval_baseline_time)),
        throttle_baseline=feishu.read_int(cells.get(f.throttle_baseline)),
        # 这一列不在时按「在管」算：定点读（batch_get）和老快照都可能没有它，
        # 而默认 False 会让日志把一整批正常的行说成「没开巡查」。
        monitoring=(feishu.read_bool(cells.get(f.monitoring))
                    if f.monitoring in cells else True),
        resolved_id_cell=feishu.read_text(cells.get(f.resolved_id)),
        collation_text=feishu.read_text(cells.get(f.collation_source)),
        collation_comments=feishu.read_int(cells.get(f.collation_comments)),
        collation_interactions=feishu.read_int(cells.get(f.collation_interactions)),
        collation_status=feishu.read_text(cells.get(f.collation_status)),
    )
    return drop_old_post_stamps(row, settings, now)


def load_rows(
    table: feishu.Bitable,
    settings: Settings,
    *,
    only_record_ids: Optional[list[str]] = None,
    only_due: bool = True,
    only_queued: bool = False,
    now: Optional[datetime] = None,
    max_records: Optional[int] = None,
    known_fields: Optional[set[str]] = None,
    seen: Optional[list[Row]] = None,
    kept: Optional[Any] = None,
) -> list[Row]:
    """从表里读出待刷新的行。

    分层刷新在这里落地，而且只是一个过滤条件，不是一套调度代码。

    seen 传一个列表进来，会收到**这次读回来的每一行**（筛选之前）——
    给 estimate 数「重复行 / 空发布时间 / 已失效」用，不用再读一遍表。

    sweep 时同一篇内容的其它行会被「搭车」带进来（Row.ride_along）：
    它们自己没到期，但同一篇的另一行这一轮要刷，结果本来就要付一次钱，
    顺手给它们也写一份，**不另花钱**。这一下之后两行的「最近检查时间」
    对齐了，以后每次都一起到期、一起只付一次——不对齐的话两行各有各的
    节奏，永远凑不到同一轮里，共享就一次都发生不了。

    known_fields 传入表里实际存在的列名时，search 只请求存在的列——
    按名字请求不存在的列（比如还没建的「点赞数」）会让整个 search 直接
    报 1254045，一行都读不到，写侧的列过滤根本轮不到出场。

    kept 是「老帖继续查」名单（keep.Book）：sweep / estimate 按它给行置 keep_watching
    （rows.mark_kept），名单上的老帖过了归档线照最后一档到期。queue 和点名刷几行不看它——
    那两种本来就不看到期。None = 没读名单，一行都不算。
    """
    f = settings.fields
    now = now or datetime.now(timezone.utc)

    if known_fields is not None and only_queued and f.queued not in known_fields:
        # 「排队刷新」列还没建：queue 模式无事可做。绝不能退化成无过滤
        # 全表刷新——那会花掉一整轮 sweep 的钱。
        return []

    if known_fields is not None and only_due and f.last_updated not in known_fields:
        # 「最近检查时间」列还没建：分层刷新没有依据，每一行都会被判成
        # 「该刷了」，一轮 sweep 就是全表重刷；写回侧又会把时间戳挡掉
        # （列不存在），下一轮照样全刷——烧钱死循环。拒跑，调用方提示建列。
        return []

    filter_spec: Optional[dict[str, Any]] = None
    if only_record_ids is None:
        if only_queued:
            # **queue 不看「是否巡查」。** 巡查是日常维护的开关；勾「排队刷新」
            # 是人明确说「我现在就要看这一行的数据」，一次性的主动请求。
            # 两件事不该互相否决——结案的表里想临时查一行，取消勾选之后
            # 手动勾排队本来就该管用（owner 2026-09 拍板）。
            #
            # 旧行为是 `是否巡查=true AND 排队刷新=true`：没开巡查的行勾了
            # 永远不会被接走，那个勾也永远不会被清掉（清勾是处理完顺带做的），
            # 而面板还回一句「cron 五分钟内接手」——一句不成立的承诺。
            #
            # 花钱这一侧不靠这个条件兜底：queue 照样受 MAX_RECORDS_PER_RUN /
            # MAX_YUAN_PER_RUN 约束，面板一次最多勾 MAX_QUEUE_ROWS 行。
            conditions = [{"field_name": f.queued, "operator": "is", "value": ["true"]}]
        else:
            conditions = [{"field_name": f.monitoring, "operator": "is", "value": ["true"]}]
        filter_spec = {"conjunction": "and", "conditions": conditions}

    wanted_fields = f.must_read()
    if known_fields is not None:
        wanted_fields = [c for c in wanted_fields if c in known_fields]
        if f.count_observed_at in known_fields:
            # 不在 must_read 里（没有这一列照样能跑），有就顺带读：认「评论数是重发前量的」
            # 要它，取不到内容的轮次推进「最近检查时间」但不推进它（Row.count_measured_ms）。
            # 不知道表里有哪些列时不请求（请求不存在的列整个 search 会报错）。
            wanted_fields.append(f.count_observed_at)
        if f.failure_reason in known_fields:
            # 同上，有就顺带读：上一轮是不是「数据通道看不到」（Row.channel_blind_before）。
            wanted_fields.append(f.failure_reason)

    if only_record_ids:
        # 定点读（SUP-003）：原来是「把表里所有 monitoring 行都读回来再本地筛
        # record_id」，多表时每张表都全量扫一遍。手动刷一行不该是 O(全表×表数)。
        records = table.batch_get(only_record_ids)
    else:
        records = table.search(wanted_fields, filter_spec=filter_spec, max_records=max_records)

    wanted = set(only_record_ids or [])
    result: list[Row] = []
    idle: list[Row] = []          # 读回来了、但这一轮没到期的行（搭车的候选）
    for record in records:
        record_id = record.get("record_id") or ""
        if wanted and record_id not in wanted:
            continue
        row = row_from_record(record, settings, now=now)
        if kept is not None and not wanted and not only_queued:
            mark_kept(row, kept)
        if seen is not None:
            seen.append(row)
        # 手动触发时无视分层节流——人明确要求刷新，就该刷。
        if wanted:
            result.append(row)
            continue
        if row.in_breaker_hold(settings, now):
            # 熔断记过一次失败、还在等待期：排队勾也不接。这是「同一批行每
            # 5 分钟重刷一次、每次再熔断」那个死循环的出口，见 Row.in_breaker_hold。
            continue
        if row.queued or not only_due or row.is_due(settings, now):
            result.append(row)
        else:
            idle.append(row)

    # —— 派发顺序：等得最久的先走 ——
    # `refresh` 就按这个顺序派发，而单轮预算（MAX_RECORDS_PER_RUN /
    # MAX_YUAN_PER_RUN / 软截止）是从前往后花的。以前这里不排序，顺序就是
    # 飞书返回的表顺序，于是到期行数长期超过单轮容量时，排在表上面的那批
    # 每轮都先花掉预算、表尾那批永远轮不到——运营看到的就是「有些行像被
    # 遗忘了一样」。排序是稳定的，同样等待时长的行保持表内顺序。
    #
    # ⚠️ 这个顺序**不是逐行精确**的：`refresh` 用 ThreadPoolExecutor 派发，
    # 线程按提交顺序取活，但每个线程要先解析链接、算调用计划，才走到
    # `budget.reserve_row()` / `reserve_attempt()`。所以在预算刚好卡住的那个位置上，同时在飞的
    # 几行（≤ MAX_CONCURRENCY，默认 2）谁先预留是时序决定的。
    # 保证的是「拿到预算的是排在前面的那一批」，边界上最多差几行；
    # 而差掉的那几行逾期只会更久、下一轮排得更前，不会重新变成饿死。
    # 想要逐行精确就得把预留搬到派发前串行做，那要把 disabled/降级这套
    # 运行期状态一起搬走——为了边界上的一两行不值得。
    if wanted:
        # 人点名的几行：按调用方给的顺序，别重排。
        return result
    if only_queued:
        # 排队刷新没有「到期」可言（勾了就是要看），按「数据最旧的先看」排。
        result.sort(key=lambda r: r.hours_since_check(now), reverse=True)
        return result
    result.sort(key=lambda r: r.overdue_hours(settings, now), reverse=True)
    if not only_due:
        return result
    # —— 同篇搭车：排在所有到期行**后面**，等它们取完了再白拿 ——
    due_content = {r.content_key() for r in result} - {None}
    riders = [r for r in idle
              if r.content_key() in due_content
              and r.refresh_interval_hours(settings, now) is not None]   # 不自动刷的不带
    for rider in riders:
        rider.ride_along = True
    return result + riders


def _reconcile_tags(
    table: feishu.Bitable,
    report: RunReport,
    *,
    say: Callable[[str], None] = lambda _: None,
) -> None:
    """写回**之前**重读一次流量状态，用新鲜的人工标签重做 merge（COR-002）。

    为什么必须有这一步：飞书多选字段没有原子 append，写入是整列覆盖，
    所以每次都得读-改-写。而这一轮的「读」发生在开跑时、「写」发生在收尾时，
    中间隔着几分钟的付费调用。运营在这几分钟里手工加的「客户已确认」，
    会被按开跑那一刻的旧快照算出来的整列值直接抹掉——
    「人工标签永远不动」这个承诺原本只在没有并发编辑时成立。

    重读失败（网络、权限、接口不支持）时**不写这一列**，而不是拿旧快照赌一把：
    宁可这一轮少打一个机器标签（下一轮自动补上），也不能覆盖掉人手打的标签。
    """
    targets = [o for o in report.outcomes
               if o.tag_plan is not None and o.tag_plan.field_name in o.fields]
    if not targets:
        return

    try:
        fresh = {r.get("record_id"): (r.get("fields") or {})
                 for r in table.batch_get([o.record_id for o in targets])}
    except Exception as exc:  # noqa: BLE001 —— 重读失败不该炸穿写回
        say(f"⚠ 写回前重读「流量状态」失败（{type(exc).__name__}: {exc}）："
            "本轮不改这一列，避免覆盖运营刚打的人工标签；下一轮会自动补上")
        for outcome in targets:
            outcome.fields.pop(outcome.tag_plan.field_name, None)
            for column in outcome.tag_plan.coupled:
                outcome.fields.pop(column, None)
        return

    changed_rows = 0
    for outcome in targets:
        plan = outcome.tag_plan
        cells = fresh.get(outcome.record_id)
        if cells is None:
            # 这一行在我们跑的这几分钟里被删了：整行交给 batch_update 去报
            # 1254043 并被隔离，不必在这里特殊处理。
            continue
        current = feishu.read_multi_select(cells.get(plan.field_name))
        if sorted(current) == sorted(plan.snapshot_tags):
            continue   # 没人动过，开跑时算出来的值仍然成立
        # 重发行（plan.retract 非空）：旧帖的那几个标签在新鲜现值里也先拿掉，和开跑时读表那一步
        # 一个口径。直接拿现值 merge 的话，sticky 的「疑似限流」会被留住，新档位的选项没建时
        # 旧档位还会被当成「同类」保回来（tags.merge 的 preserved）。人工标签、风控中不在 retract 里。
        merged = tags.merge(
            _without(current, plan.retract),
            plan.computed,
            plan.namespace,
            known_options=plan.known_options,
            exclusive=plan.exclusive,
            sticky=plan.sticky,
        )
        changed_rows += 1
        if _tags_changed(merged, current, plan.retract):
            outcome.fields[plan.field_name] = merged.final
        else:
            # 拿新鲜现值重算后无需改动：那就一列都别写。
            outcome.fields.pop(plan.field_name, None)
    if changed_rows:
        say(f"ℹ 写回前发现 {changed_rows} 行的「流量状态」在本轮运行期间被改过，"
            "已按最新现值重算标签（人工标签原样保留）")


def _without(labels: list[str], retract: list[str]) -> list[str]:
    """labels 里拿掉 retract 里有的（按去掉首尾空白比，和 tags.merge 一个口径）。"""
    if not retract:
        return labels
    drop = {t.strip() for t in retract if t}
    return [t for t in labels if (t or "").strip() not in drop]


def _tags_changed(merged: tags.TagMerge, table: list[str], retract: list[str]) -> bool:
    """这一轮的「流量状态」要不要写。

    平常的行（retract 空）就是 merged.changed：merge 的输入就是表里的值。
    重发行的 merge 输入拿掉了旧帖的标签（retract），merged.changed 只说明「和拿掉之后比」变没变；
    要比的是表里真有的值——撤掉旧档位本身就是变化。按集合比，只换了顺序不算变。
    """
    if not retract:
        return merged.changed
    return ({t.strip() for t in merged.final if t and t.strip()}
            != {t.strip() for t in table if t and t.strip()})


def _append_note(fields: dict[str, Any], column: str, note: str) -> None:
    current = str(fields.get(column) or "")
    fields[column] = (f"{current}；{note}" if current else note)[:500]


def _reconcile_blue_words(
    table: feishu.Bitable,
    report: RunReport,
    *,
    known_fields: Optional[set[str]],
    field_types: Optional[dict[str, Any]],
    dropped_fields: Optional[set[str]],
    mistyped_fields: Optional[set[str]],
    say: Callable[[str], None] = lambda _: None,
) -> None:
    """写回**之前**把蓝词回填算成真正要写的列。

    两件事必须在这里、而不是在 finish 里做：

    1. **重读现值再拼**。「蓝词字段」是人机共用的多选列，写入是整列覆盖。
       开跑到收尾隔着几分钟付费调用，运营这几分钟里手工加的词会被按旧快照
       拼出来的值抹掉（和 _reconcile_tags 同一个坑）。重读失败就这一轮不写：
       首抓的词没记下来，「蓝词字段」还空着，下一轮照样扫；爆贴/大爆复扫的
       账没记上，下一轮看账还是没扫过，也照样扫。只有「蓝词来源」一条账都
       没有的老行例外——它拿开跑时的档位当账，这一次复扫就错过了。
    2. **记词和翻开关绑定**。只有词真的能落进「蓝词字段」（列存在、类型对）
       才翻「是否截图」、才在诊断里说「已加进」。列没建/建错时 write_back 会
       把这一列挡掉，若开关和那句话照写，运营就会被叫去截一个表里根本
       没记下来的词，而下一轮又把它当新词再叫一次。
    """
    targets = [o for o in report.outcomes if o.blue_word_plan is not None]
    if not targets:
        return

    column = targets[0].blue_word_plan.field_name
    unwritable = ""
    if known_fields is not None and column not in known_fields:
        unwritable = f"表里还没建「{column}」"
        if dropped_fields is not None:
            dropped_fields.add(column)
    elif field_types is not None and column in field_types \
            and feishu.parse_code(field_types[column]) != 4:
        unwritable = f"「{column}」不是多选列"
        if mistyped_fields is not None:
            mistyped_fields.add(column)
    if unwritable:
        for outcome in targets:
            plan = outcome.blue_word_plan
            if plan.new_words:
                _append_note(outcome.fields, plan.reason_field,
                             f"🔵 评论里出现新蓝词：{'、'.join(plan.new_words)}，"
                             f"但{unwritable}，未能记录")
        return

    try:
        fresh = {r.get("record_id"): (r.get("fields") or {})
                 for r in table.batch_get([o.record_id for o in targets])}
    except Exception as exc:  # noqa: BLE001 —— 重读失败不该炸穿写回
        say(f"⚠ 写回前重读「{column}」失败（{type(exc).__name__}: {exc}）："
            "本轮不回填蓝词，避免覆盖运营刚填的词；下一轮会再扫到")
        return

    for outcome in targets:
        plan = outcome.blue_word_plan
        cells = fresh.get(outcome.record_id)
        if cells is None:
            continue   # 行被删了：交给 batch_update 报 1254043 并隔离
        current = feishu.read_multi_select(cells.get(plan.field_name))
        still_new = analyze.new_blue_words(plan.new_words, current)
        if not still_new and not plan.rescan:
            # 首抓，而运营在这几分钟里自己把词填上了：那就什么都不写、也不翻
            # 开关——人已经看到了，再翻成「未截图」是在撤销人的动作。
            continue
        if still_new:
            outcome.fields[plan.field_name] = list(current) + still_new
        # 「蓝词来源」只追加，接在**那一刻**的现值后面。复扫没有新词也记一行——
        # 那一行就是「这一档扫过了」的账，下一轮据此不再扫。
        lines = [plan.source_lines[w] for w in still_new] or [plan.rescan_line]
        log = feishu.read_text(cells.get(plan.sources_field)).rstrip()
        outcome.fields[plan.sources_field] = "\n".join(([log] if log else []) + lines)
        if plan.remind and plan.shot_value is not None:
            outcome.fields[plan.shot_field] = plan.shot_value
        _append_note(outcome.fields, plan.reason_field, _blue_word_note(plan, still_new))


def _blue_word_note(plan: BlueWordPlan, still_new: list[str]) -> str:
    """回填落表那一轮在「诊断信息」里说的那一句。

    「请截图」只在真要人截图时说（爆贴含以上、评论里看得到蓝词）——
    爆贴以下抓到的词明说先不用截，免得运营以为机器漏翻了「是否截图」。
    """
    added = f"已加进「{plan.field_name}」"
    skipped = f"；排除词不记：{'、'.join(plan.excluded)}" if plan.excluded else ""
    if not plan.rescan:
        ask = "，请截图" if plan.remind else f"；还没到{plan.hot_tier}，先不用截图"
        return f"🔵 评论里出现新蓝词：{'、'.join(still_new)}（{added}{ask}）{skipped}"
    head = f"🔵 到了{plan.stage}，蓝词复扫一次："
    if still_new:
        body = f"新蓝词 {'、'.join(still_new)}（{added}）"
    elif plan.visible:
        body = f"没有新蓝词，评论里还看得到 {'、'.join(plan.visible)}"
    else:
        return head + "评论里没看到蓝词" + skipped
    return head + body + ("，请截图" if plan.remind else "") + skipped


def write_back(
    table: feishu.Bitable,
    report: RunReport,
    *,
    errors: Optional[list] = None,
    known_fields: Optional[set[str]] = None,
    field_types: Optional[dict[str, Any]] = None,
    dropped_fields: Optional[set[str]] = None,
    mistyped_fields: Optional[set[str]] = None,
    say: Callable[[str], None] = lambda _: None,
) -> int:
    """写回。errors 传一个列表进来可以收集失败的行（(record_id, FeishuError)），
    不传则在所有行都尝试过之后抛汇总异常——见 feishu.Bitable.batch_update。

    写回前有两道按列的闸，理由是同一个：batch_update 全成功或全失败，
    一列不对就能让整表已经付过钱的结果全部落空。

    known_fields 传入表里实际存在的列名（table.field_names()）时，会把表里
    还没建的机器列挡下来（记进 dropped_fields 供调用方提示）——按名字写
    不存在的列是表级错误（1254045）。None = 不过滤，宁可试着写。

    field_types 传入列名 → 字段类型码（table.fields_meta() 里的 "type"）时，
    会把类型和值形状对不上的列挡下来（记进 mistyped_fields）——比如
    「流量状态」被建成单选而机器写列表，飞书回 1254063，整表写回全灭。
    None = 不过滤（旧行为）。
    """
    _reconcile_tags(table, report, say=say)
    _reconcile_blue_words(table, report, known_fields=known_fields, field_types=field_types,
                          dropped_fields=dropped_fields, mistyped_fields=mistyped_fields,
                          say=say)
    updates = []
    for o in report.outcomes:
        fields = o.fields
        if not fields:
            continue
        plan = o.tag_plan
        tags_planned = plan is not None and plan.field_name in fields
        if known_fields is not None:
            missing = set(fields) - known_fields
            if missing:
                if dropped_fields is not None:
                    dropped_fields |= missing
                fields = {k: v for k, v in fields.items() if k in known_fields}
        if field_types is not None:
            bad = {k for k, v in fields.items()
                   if k in field_types and not feishu.value_fits(field_types[k], v)}
            if bad:
                if mistyped_fields is not None:
                    mistyped_fields |= bad
                fields = {k: v for k, v in fields.items() if k not in bad}
        if tags_planned and plan.field_name not in fields and plan.coupled:
            # 标签那一列被挡下了：跟着它的列也别单独写（见 TagPlan.coupled）。
            fields = {k: v for k, v in fields.items() if k not in plan.coupled}
        follows = getattr(o, "follows", None)
        if follows:
            fields = {k: v for k, v in fields.items()
                      if k not in follows or follows[k] in fields}
        if fields:
            updates.append({"record_id": o.record_id, "fields": fields})
    return table.batch_update(updates, errors=errors) if updates else 0
