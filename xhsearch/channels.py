"""通道此刻还能不能用，以及用不了的时候我们丢了什么能力。

## 为什么这件事值得单独一个模块

面板上那个「余额还够跑 N 天」是**两家加起来**算的。主通道余额见底、备胎还
很充裕时，它照样是绿的——而这恰恰是 2026-09 那次事故的形态：TikHub 归零
→ `runner._call` 把它判死 → 整轮小红书降到备胎 → 一整表的「置顶成功」被刷成
「置顶掉了」，**面板上一个字都没报**。

所以要的不是「还剩多少钱」，是几个更具体的问题：

    这家在**这个平台上**还发得出一次请求吗？  ← 不是「余额是不是 0」，
                                              也不是所有平台一个口径
    顶上来的是谁？它比这家少了哪几项能力？     ← 照实测登记表逐项比
    说得准吗？                                ← 读不到余额时一个字都不许编

## 三条贯穿始终的纪律

**一、按平台分别算，每一条结论都绑着平台。** 同一家对小红书下线、对抖音
还能用是常态（抖音一次 ¥0.0072，小红书 ¥0.072，差十倍）；两个平台的备胎
也可以配成不同的（`CHANNEL_ORDER`）。所以「降到了谁」「有没有备胎」都是
**每个平台各自一份**，只有处境完全相同的平台才合并成一条告警。

**二、读不到就说说不准，绝不替它编一个状态。** 这和 `balance.py` 开头那条
「读不到就报读不到，不报 ¥0」是同一条纪律，而且这里有**两个**方向要挡：
把读不到算成「下线了」会在 Key 过期时报假警；把读不到算成「备胎顶上了」
同样是编——它的 Key 可能就是坏的，付费端点照样会拒。

**三、只说自己算得出的那部分。** 实际走哪家还取决于**链接形态**
（`runner._call` 会拿 `provider.can_handle` 过滤顺序），而面板手上没有行、
看不到链接。所以这里不假装能预测每一行，只报一件算得出的事：某一家空了、
而首选恰好接不了某种形态、只有它能接——那些行会刷不到。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any, Optional

from . import protocol, providers

PLATFORM_LABELS = {"xhs": "小红书", "douyin": "抖音"}

# 能力维度 → 运营看得懂的说法。`providers.XHS_COMMENT_CAPABILITIES` 里那几个
# 名字是判定层的词汇，这里是给人看的话，两套刻意不混：改判定不该顺手改话术，
# 改话术更不该碰到判定。
CAPABILITY_LABELS = {
    "pinned": "置顶监控",
    "author": "负面判定里「自家回复不算」",
    "blue_words": "蓝词回填",
}

# TikHub 的赠送额度（每日签到送的 free_credit）**不是所有端点都认**：
# 小红书那两个端点 `allow_free_credit = 0`，抖音的可以用（实测，见
# docs/供应商对比.md 二）。所以同一笔赠送额度，对抖音算钱、对小红书不算。
#
# ⚠️ 注意这和 balance.py 里「free_credit 不算进余额、也不算进还够跑多久」
# 不矛盾，方向恰恰相反：那边算的是「还能跑多久」，少算一点是**保守**；
# 这边判的是「是不是已经发不出请求了」，少算一点会**造一条假告警**。
# 同一个数字，在两个问题上的安全方向不同。
FREE_CREDIT_PLATFORMS = frozenset({"douyin"})

# 拿来问 `can_handle` 的「链接形态」样本。值本身无所谓——那几个判据只看
# 有没有 aweme_id / note_id 这类 ID 字段，不看链接内容。
_LINK_SHAPED = {"url": "https://example.invalid/probe"}


@dataclass
class Outage:
    """一条数据通道在某几个平台上发不出请求了，以及由此丢了什么。

    只有**处境完全相同**的平台才会合在一条里（同一家、同样的角色、同样的
    备胎结论）。备胎不同就是两条——把它们并成一条，必然有一个平台的说法
    是假的。
    """

    channel: str
    label: str
    # 还能花多少、发一次要多少。两个都显示，因为「还剩 ¥0.04」单看像是还有钱，
    # 配上「一次要 ¥0.07」才看得懂为什么说它下线了。一条里含多个平台时取
    # **最便宜的那次调用**——「连最便宜的一次都发不起」是最强的真话。
    yuan_left: float
    one_call_yuan: float
    platforms: list = field(default_factory=list)
    # 顶上来的那家。空串 + fallback_unknown=False = 确认没有备胎了。
    fallback_label: str = ""
    # 后面只剩「余额读不到」的通道：**说不准**。既不能说降级成功
    # （它的 Key 可能就是坏的），也不能说彻底停摆（它可能好好的）。
    fallback_unknown: bool = False
    # 降到备胎之后丢掉的能力（中文）。只有小红书有登记表，所以只在小红书
    # 那一份上算得出来。
    lost: list = field(default_factory=list)
    # primary    = 这个平台的首选，整轮都走它
    # shape_only = 首选还健康，但首选接不了某种链接形态、只有这家能接
    #              （展不开的抖音短链就是这种），那些行会刷不到
    role: str = "primary"

    @property
    def stopped(self) -> bool:
        """确认没有任何通道顶得上：这些平台彻底不转了。

        `fallback_unknown` 时**不算** stopped——那时候我们不知道，
        而「巡查已经停了」是一句不能靠猜说出口的话。
        """
        return (self.role == "primary"
                and not self.fallback_label and not self.fallback_unknown)


def _spendable_yuan(balance: Any, platform: str) -> Optional[float]:
    """这家在这个平台上还能花多少钱（人民币）。**None = 读不到，不下结论。**"""
    if balance is None or not getattr(balance, "ok", False):
        return None
    yuan = getattr(balance, "yuan", None)
    if yuan is None:
        return None
    credit = getattr(balance, "free_credit", None)
    rate = getattr(balance, "rate", None)
    # 赠送额度和 amount 同单位（TikHub 是美元），要拿汇率折成人民币才能加。
    # 折不了（没有 rate）就不加——宁可低报，也不拿一个单位不明的数去
    # 抵消一条可能是真的告警。
    if platform in FREE_CREDIT_PLATFORMS and credit and isinstance(rate, (int, float)):
        yuan += credit * rate
    return yuan


def _affordable(balance: Any, platform: str, one_call_yuan: float) -> Optional[bool]:
    """这家在这个平台上还发得出一次请求吗。None = 读不到。"""
    spendable = _spendable_yuan(balance, platform)
    if spendable is None:
        return None
    return spendable >= one_call_yuan


def _pick_standby(rest: list, by_name: dict, platform: str) -> tuple:
    """顺着配置往后找顶上来的那一家。返回 `(名字, 说不准)`。

    三种结局，缺一不可：

        ("socialdatax", False)  确认它还付得起 → 可以说「降到了它」
        ("",            True)   后面只剩读不到余额的 → **说不准**
        ("",            False)  后面全都确认付不起 → 真的没有备胎了

    读不到的那家不会让搜索停下来：后面若还有一家确认付得起，那家才是答案。
    """
    unknown = False
    for name, cost in rest:
        payable = _affordable(by_name.get(name), platform, cost)
        if payable is None:
            unknown = True
            continue
        if payable:
            return name, False
    return "", unknown


def _lost_capabilities(primary: str, standby: str) -> list:
    """主通道有、备胎没有的那几项能力，照登记表逐项比。

    照表生成而不是写死一句「置顶和蓝词没了」：哪天备胎验收通过、表里那一格
    翻成 True，这句话要跟着自己变短，而不是还得有人记得回来改文案。
    """
    caps = providers.XHS_COMMENT_CAPABILITIES
    before = caps.get(primary) or {}
    after = caps.get(standby) or {}
    return [CAPABILITY_LABELS.get(dim, dim)
            for dim, ok in before.items()
            if ok and not after.get(dim)]


def _takes_links(name: str, platform: str) -> bool:
    """这家收不收「只有链接、没有 ID」的那种调用。

    `runner._call` 会拿 `can_handle` 过滤通道顺序，所以首选接不了、而它接得了
    的时候，**它才是那些行的实际首选**——抖音短链展不开时就是这样。
    """
    return providers.get_provider(name).can_handle(platform, "comments", _LINK_SHAPED)


def outages(balances: Any, settings: Any, api_keys: Any) -> list:
    """哪几条通道此刻发不出请求了，以及各自的处境。

    纯函数，不发任何请求——余额是 `BalanceFeed` 早就取好的（那两个端点官方
    标明零费用），通道顺序来自 settings，能力来自 providers 那张实测登记表。
    面板「数据通道上不发付费请求（只有搜索可见试跑那个按钮例外）」这条不变量一点没动。
    """
    by_name = {getattr(b, "channel", ""): b for b in (balances or [])}
    keys = providers.credentials(api_keys)
    records: list[tuple] = []     # (分组键, 平台, 单价, 能花多少, 丢了什么)

    for platform in PLATFORM_LABELS:
        order = providers.usable_order(settings.channels, platform, keys)
        if not order:
            continue
        # 用**评论接口**的价：每一行必发的就是它，detail 是可选的第二发，
        # 拿它当门槛会高估。
        states = [
            (name, providers.get_provider(name).yuan_per_call(platform, "comments"))
            for name in order
        ]
        primary, primary_cost = states[0]

        if _affordable(by_name.get(primary), platform, primary_cost) is False:
            standby, unknown = _pick_standby(states[1:], by_name, platform)
            lost = (_lost_capabilities(primary, standby)
                    if platform == "xhs" and standby else [])
            label = providers.get_provider(standby).label if standby else ""
            records.append((
                (primary, "primary", label, unknown), platform, primary_cost,
                _spendable_yuan(by_name.get(primary), platform) or 0.0, lost))
            continue

        # 首选还付得起。但**实际走哪家还看链接形态**：首选接不了、只有后面
        # 某一家能接的那种形态，那家才是那些行的首选。它空了，那些行就刷不到，
        # 而上面那道闸一个字都不会报。面板看不到具体的行，所以只报这一件
        # 算得出的事，不假装能预测每一行。
        if _takes_links(primary, platform):
            continue
        for name, cost in states[1:]:
            if (_affordable(by_name.get(name), platform, cost) is False
                    and _takes_links(name, platform)):
                records.append((
                    (name, "shape_only", "", False), platform, cost,
                    _spendable_yuan(by_name.get(name), platform) or 0.0, []))

    return _group(records)


def _group(records: list) -> list:
    """把逐平台的记录合并成告警：**处境相同的平台才合并**。

    备胎不同、角色不同的平台绝不并进同一条——并了就必然有一个平台的说法
    是假的（比如 `douyin=[tikhub]` 没有备胎，却跟着小红书一起被说成
    「降到了 SocialDataX」）。
    """
    found: dict[tuple, Outage] = {}
    for key, platform, cost, spendable, lost in records:
        channel, role, fallback_label, unknown = key
        outage = found.get(key)
        if outage is None:
            outage = Outage(
                channel=channel,
                label=providers.get_provider(channel).label,
                yuan_left=spendable, one_call_yuan=cost,
                fallback_label=fallback_label, fallback_unknown=unknown,
                role=role)
            found[key] = outage
        else:
            # 一条里含多个平台时取**最便宜的那次调用**和对应的最小余额：
            # 「连最便宜的一次都发不起」是这组平台上最强的那句真话。
            if cost < outage.one_call_yuan:
                outage.one_call_yuan = cost
                outage.yuan_left = spendable
        outage.platforms.append(PLATFORM_LABELS[platform])
        for item in lost:
            if item not in outage.lost:
                outage.lost.append(item)
    return list(found.values())


# —— 「最近几轮一行都没刷成」——————————————————————————————————————————————
#
# 上面那一套只看**余额**。2026-11-28 那次 TikHub 余额好好的，只是对每个请求都回
# 400，面板上的余额卡全是绿的；五个半小时里唯一的痕迹是待办里一行行冒出来的
# 「刷新失败」——看着像几条帖子出了问题，而不是整条通道停了。
#
# 这里换一个口径：直接看运行历史（Railway 日志里每张表的汇总，零费用）。连着几轮
# 处理过行、而且**一行都没成功**，那就不是哪几条帖子的事。它说不出是哪一家的问题
# （表级汇总里只有「用了谁」，全失败的轮子这一栏是空的），所以只说现象、指路去看
# 运行历史，再给出能做的那一件事（打开备用通道）。

# 门槛：至少连着两轮、合计至少三行。一条坏链接被人连勾两次「排队刷新」是两轮各一行，
# 凑不到三行，不该把它报成通道故障。
STREAK_MIN_RUNS = 2
STREAK_MIN_ROWS = 3
_FAILED = "刷新失败"           # rows.STATUS_FAILED；不 import rows，免得这一层牵出整套行逻辑


# 调用名 → 人话（runner 记的是 "xhs/comments" 这种）。
CALL_LABELS = {"comments": "评论", "detail": "详情", "detail_web": "网页详情",
               "replies": "楼中楼", "search": "搜索"}



# 是链接（填的东西）本身不对的失败：没发出去的（链接认不出、当前通道吃不了这种形态），和发出去了、
# 对方明说链接不合要求的（SocialDataX 1001 invalid_argument：「ID/链接不符合接口要求」）。
# 这些要人去改链接，不能算到通道头上、更不能标成「通道故障、不用处理」。
_LINK_CODES = frozenset({"bad_link", "unsupported_link"})
_LINK_VENDOR_CODES = frozenset({(providers.SOCIALDATAX, "1001")})


# 同一套认法落到待办的一行上：「诊断信息」里写着的错误码（protocol.Err.operator_text 写「错误码 XX」）。
# 通道整片报错时，同平台还有几行是链接本身的问题，面板不能把它们一起标成「通道故障、不用处理」。
_LINK_PROBLEM_MARKS = tuple(f"错误码 {code}" for code in
                            sorted(_LINK_CODES | {c for _, c in _LINK_VENDOR_CODES}))


def link_problem(diagnosis: str) -> bool:
    """待办这一行的「刷新失败」是链接本身的问题（诊断信息里有对应的错误码）。"""
    text = str(diagnosis or "")
    return any(mark in text for mark in _LINK_PROBLEM_MARKS)


def _vendor_side(group: dict) -> bool:
    """这一组失败是对方接口的事：真发出去了，而且不是对方说链接不对。"""
    channel, code = str(group.get("channel") or ""), str(group.get("code") or "")
    return bool(channel) and code not in _LINK_CODES and (channel, code) not in _LINK_VENDOR_CODES


@dataclass(frozen=True)
class FailingStreak:
    runs: int                   # 连着几轮
    rows: int                   # 这几轮合计处理了多少行（全是刷新失败）
    since: Optional[float]      # 最早那一轮的开跑时刻（epoch 秒）；日志里没有就是 None
    # 这几轮「刷新失败」按错误类别数（老日志没有这一项就是空的）。
    kinds: dict = field(default_factory=dict)
    # 哪个平台（"xhs" / "douyin"）；空 = 老日志，说不出平台，按全部行算的。
    platform: str = ""
    # 这几轮按（哪家、哪个调用、类别、错误码）合起来的分组，行数多的在前（runner.failed_detail）。
    # 老日志没有就是空的。
    groups: tuple = ()
    # 往前翻到日志头了还在失败：真正开始的时刻比 since 更早，面板只看得到这么远。
    open_ended: bool = False

    @property
    def likely(self) -> str:
        """占一半以上的那一类，说成人话；说不出就空串。"""
        if self.groups and not self.channel_fault:
            # 一大半是链接本身的问题（认不出、对方说不合要求）：别让人以为在等通道恢复。
            return "链接本身的问题（认不出，或者数据通道说它不合要求），照待办里那几行的诊断信息改链接"
        total = sum(self.kinds.values())
        if not total:
            return ""
        kind, n = max(self.kinds.items(), key=lambda kv: kv[1])
        if n * 2 <= total:
            return ""
        return {
            "transport": "连不上数据通道（超时、断线，或对方服务出错）",
            "rate_limit": "数据通道在限流",
            "unknown": "数据通道回了没见过的错（多半是对方改了接口）",
        }.get(kind, "")

    @property
    def platform_label(self) -> str:
        return PLATFORM_LABELS.get(self.platform, self.platform)

    @property
    def top(self) -> Optional[dict]:
        """占一半以上的那一组（哪家哪个接口、错误码、原话）；说不出（没有、或者几样错混着）就 None。

        链接本身的问题（没发出去的，或对方说链接不合要求的，见 _vendor_side）也返回 None：那不是对方接口的事。
        """
        total = sum(int(g.get("rows") or 0) for g in self.groups)
        if not total:
            return None
        group = self.groups[0]
        if int(group.get("rows") or 0) * 2 <= total or not _vendor_side(group):
            return None
        return group

    @property
    def channel_fault(self) -> bool:
        """这一串是数据通道的事：失败一大半是真发出去、对方回了错的（不算对方说链接不对的，见 _vendor_side）。

        链接认不出（bad_link）这类没发出去的失败不算——那正是要人去改链接的行，面板不能把它们
        标成「通道故障、不用处理」。老日志没有分组，看类别：一大半是连不上、限流才算。
        """
        total = sum(int(g.get("rows") or 0) for g in self.groups)
        if total:
            sent = sum(int(g.get("rows") or 0) for g in self.groups if _vendor_side(g))
            return sent * 2 > total
        counted = sum(self.kinds.values())
        channel = sum(n for k, n in self.kinds.items() if k in ("transport", "rate_limit"))
        return bool(counted) and channel * 2 > counted

    @property
    def who(self) -> str:
        """「TikHub 的小红书评论接口」；说不出就空串。"""
        group = self.top
        if group is None:
            return ""
        try:
            label = providers.get_provider(group["channel"]).label
        except Exception:  # noqa: BLE001 — 日志里来的名字，认不出就原样
            label = group["channel"]
        platform, _, call = str(group.get("call") or "").partition("/")
        where = PLATFORM_LABELS.get(platform or self.platform, platform or self.platform)
        what = CALL_LABELS.get(call, call)
        return f"{label} 的{where}{what}接口" if what else f"{label} 的{where}接口"

    @property
    def free(self) -> bool:
        """对方原话里写明这些失败不扣费（TikHub 的 400 就是）。"""
        group = self.top
        said = str(group.get("said") or "") if group else ""
        return "不扣费" in said or "不会被扣费" in said


def _merge_answered(tables: list) -> Optional[dict]:
    """这一轮各平台真拿到回答的行数；有一张表是老日志（没有 answered_by_platform）就 None。"""
    merged: dict = {}
    for table in tables:
        by = getattr(table, "answered_by_platform", None)
        if not isinstance(by, dict):
            return None
        for platform, n in by.items():
            merged[str(platform)] = merged.get(str(platform), 0) + _as_int(n)
    return merged


def _failed_by_platform(tables: list) -> tuple[dict, dict]:
    """这一轮「刷新失败」按平台数，和按平台的分组。表级汇总里没有细分的（老日志）记在平台 "" 下。"""
    counts: dict = {}
    groups: dict = {}
    for table in tables:
        try:
            failed = int((getattr(table, "counts", None) or {}).get(_FAILED, 0) or 0)
        except (TypeError, ValueError):
            failed = 0
        detail = getattr(table, "failed_detail", None) or []
        seen = 0
        for item in detail if isinstance(detail, list) else []:
            if not isinstance(item, dict):
                continue
            n = _as_int(item.get("rows"))
            platform = str(item.get("platform") or "")
            counts[platform] = counts.get(platform, 0) + n
            groups.setdefault(platform, []).append(item)
            seen += n
        if failed > seen:
            counts[""] = counts.get("", 0) + failed - seen
    return counts, groups


def _add_groups(into: dict, items: list) -> None:
    for item in items:
        key = tuple(str(item.get(k) or "") for k in ("channel", "call", "kind", "code"))
        group = into.get(key)
        if group is None:
            into[key] = group = {"channel": key[0], "call": key[1], "kind": key[2],
                                 "code": key[3], "rows": 0, "said": str(item.get("said") or "")}
        group["rows"] += _as_int(item.get("rows"))


def failing_streaks(runs: Any) -> list[FailingStreak]:
    """每个平台最近连着几轮「处理过这个平台的行、一行都没刷成」。不够门槛的不报。

    `runs` 是 railway.build_runs 的结果，最近的排前面。没处理行的空轮（没到期）
    既不算证据、也不打断——cron 五分钟一轮，大部分轮子本来就是空的。

    按平台各算各的（表级汇总里有 answered_by_platform / failed_detail 以后）：小红书全挂、
    抖音照常时，抖音那几行刷成了不说明小红书好了。冷却跳过、留待下一轮这些没碰通道的行
    不算证据。老日志说不出平台：按原来的口径，整轮有一行不是「刷新失败」就算好了。
    """
    state: dict = {}      # platform -> {"count", "rows", "since", "kinds", "groups"}
    closed: set = set()   # 已经看到刷成过的平台：再往前的失败不接上
    stop_all = False
    for run in runs or []:
        tables = list(getattr(run, "tables", None) or [])
        attempted = sum(_as_int(getattr(t, "rows", 0)) for t in tables)
        if attempted <= 0:
            continue
        failed, groups = _failed_by_platform(tables)
        answered = _merge_answered(tables)
        if answered is None:
            # 老日志：没有按平台的回答数，按原来的口径。
            if sum(failed.values()) < attempted:
                stop_all = True
                break
        else:
            for platform, n in answered.items():
                if n > 0:
                    closed.add(platform)
            if sum(answered.values()) > 0:
                closed.add("")          # 说不出平台的失败：有一行刷成了就当好了（老口径）
        # 已经看到刷成过的平台，再往前的失败不接上——老日志也一样，不然后面刷成了、
        # 前面几轮老日志照样拼出一条「说不出平台」的故障，把两个平台的刷新失败都标成通道故障。
        unknown = failed.pop("", 0)
        hits = {p: n for p, n in failed.items() if n > 0 and p not in closed}
        if unknown > 0:
            # 说不出平台的失败（上线前的老日志没有 failed_detail）：接到正在算、还没恢复的平台上，
            # 不然刚上线那会儿同一场故障会拆成两条（「小红书自上线起」和「自 20:58 起」）。
            # 那一轮抖音刷成了也照样接：刷成的是抖音，没刷成的那几行说明不了小红书好了。
            # 没有正在算的平台，才自成一条「说不出平台」的，且只在还没看到刷成的时候。
            going = [p for p in state if p and p not in closed]
            for platform in going or ([] if "" in closed else [""]):
                hits[platform] = hits.get(platform, 0) + unknown
        for platform, n in hits.items():
            entry = state.setdefault(platform, {"count": 0, "rows": 0, "since": None,
                                                "kinds": {}, "groups": {}})
            entry["count"] += 1
            entry["rows"] += n
            entry["since"] = getattr(run, "started_at", None) or entry["since"]
            _add_groups(entry["groups"], groups.get(platform, []))
            if not platform:
                # 说不出平台的（老日志）：按类别数只有整张表那一份 failed_kinds。
                # 分了平台的，类别从分组里数（见下面）。
                for table in tables:
                    for kind, k in _table_attr(table, "failed_kinds").items():
                        entry["kinds"][str(kind)] = entry["kinds"].get(str(kind), 0) + _as_int(k)
    out = []
    for platform, entry in state.items():
        if entry["count"] < STREAK_MIN_RUNS or entry["rows"] < STREAK_MIN_ROWS:
            continue
        ordered = tuple(sorted(entry["groups"].values(), key=lambda g: -g["rows"]))
        kinds = dict(entry["kinds"])
        if platform:
            for group in ordered:
                kinds[group["kind"]] = kinds.get(group["kind"], 0) + group["rows"]
        out.append(FailingStreak(
            runs=entry["count"], rows=entry["rows"], since=entry["since"], kinds=kinds,
            platform=platform, groups=ordered,
            open_ended=not stop_all and platform not in closed))
    return sorted(out, key=lambda s: (-s.rows, s.platform))


def failing_streak(runs: Any) -> Optional[FailingStreak]:
    """最近连着几轮「处理过行、一行都没刷成」，行数最多的那个平台。没有（或不够门槛）→ None。"""
    streaks = failing_streaks(runs)
    return streaks[0] if streaks else None


def outage_marks(streaks: Any) -> list[dict]:
    """通道整片报错的平台，给页面改标待办（「刷新失败 · 通道故障」）、不算进「最急」用。

    只收确是数据通道的事（channel_fault）：链接认不出这类没发出去的失败也会连着几轮全挂，
    那些行正要人去改链接。since_ms = 0：说不准从几点起，这个平台的都算。
    /api/overview 的 outages 和首屏服务端算「最急」用的是这同一份（2026-12-13 起两边一个口径）。
    `streaks` 可以是一串，也可以是单独一个 FailingStreak（页面那边两种都收），None = 没有。"""
    if isinstance(streaks, FailingStreak):
        streaks = [streaks]
    return [{"platform": s.platform or "*",
             "since_ms": 0 if (s.open_ended or not s.since) else int(s.since * 1000),
             "who": s.who or "数据通道"} for s in (streaks or []) if s.channel_fault]


def outage_hit(marks: Any, *, post_key: str, checked_at_ms: Any, diagnosis: str) -> bool:
    """这一行的「刷新失败」是不是赶上了通道整片报错（和页面脚本 outageFor 一样）：
    链接本身的问题不算；按平台找，找不到用「*」；最近检查早于出事那一刻的不算。"""
    if not marks or link_problem(diagnosis):
        return False
    by_platform = {m.get("platform"): m for m in marks}
    hit = by_platform.get(str(post_key or "").split(":")[0]) or by_platform.get("*")
    if not hit:
        return False
    since = hit.get("since_ms") or 0
    return not (since and checked_at_ms and int(checked_at_ms) < int(since))


# ---------------------------------------------------------------- 一轮卡在哪（2026-12-11）
#
# 那天 TikHub 余额不足：每一轮小红书一行都没刷，程序退出码 1，Railway 每一轮发一封「崩溃」邮件，
# 运营只知道「崩了」，看不出是钱的事、Key 的事还是连不上，也就不知道要不要开备用通道。
# 面板上也没响：余额卡读的是余额端点（那几分钱看着还够），「连着几轮全部刷新失败」那条只数
# 「刷新失败」，而通道停了的行记的是「留待下一轮」。
#
# 这里把一轮里**已经有的**几样东西（平台停了的原话、哪家通道因为什么停用、程序自己报的错、
# 退出码）归成一类、一句该做什么。纯函数，不发请求；面板（railway.Run）和 cron 收尾那一句
# （cli 里的 RunReport）用同一套。

CAUSE_QUOTA = "quota"               # 余额不足
CAUSE_AUTH = "auth"                 # Key 失效 / 没配
CAUSE_RATE = "rate_limit"           # 对方限流
CAUSE_TRANSPORT = "transport"       # 连不上：超时、断线、对方 5xx
CAUSE_CHANNEL = "channel"           # 通道停了，但原话归不了类
CAUSE_ERROR = "error"               # 程序自己出错（读写飞书失败之类）
CAUSE_EXIT = "exit"                 # 退出码不是 0，结构化日志里没写为什么
# 数据通道那几类：开备用通道可能有用；另外几类开了也没用。
CHANNEL_CAUSES = frozenset({CAUSE_QUOTA, CAUSE_AUTH, CAUSE_RATE, CAUSE_TRANSPORT, CAUSE_CHANNEL})
# 钱和钥匙的事页面上怎么说（advice 用；2026-12-13 起不出充值链接、不叫人找技术）。
QUOTA_ASK = "余额用完了：截图发 owner 充值"
AUTH_ASK = "钥匙失效或没配：截图发 owner"
# 备用通道关着、开了能顶上时那一句（告警带和 cron 日志最后一行共用；owner 12-12 定了不开备用通道，
# 开不开由 owner 定，不叫人自己先开）。同一处前面已经说过「截图发 owner」时用 STANDBY_ALSO，不说两遍。
STANDBY_ASK = "备用通道开不开由 owner 定（另外计费），先截图发 owner。"
STANDBY_ALSO = "备用通道开不开也由 owner 定（另外计费）。"


def standby_ask(said: str) -> str:
    """接在 `said` 后面的那句备用通道：前面已经叫人截图发 owner 了就只说「也由 owner 定」。"""
    return STANDBY_ALSO if "截图发 owner" in said else STANDBY_ASK
_DEFERRED = "留待下一轮"          # runner.STATUS_DEFERRED
# 真问到了数据通道、拿到了回答的行（rows.STATUS_OK / STATUS_SUSPECT / STATUS_GONE）。
# 冷却跳过、留待下一轮、跳过、同篇未刷到都没碰通道，刷新失败是没问成：这几样都证明不了通道好了。
_ANSWERED = frozenset({"正常", "疑似受限", "已失效"})


@dataclass(frozen=True)
class Trouble:
    """最近几轮卡在同一个原因上。runs / since / rows 是这一串的合计。"""

    cause: str
    channel: str = ""           # "tikhub" / "socialdatax"；空 = 不是某一家通道的事，或认不出是哪家
    platforms: tuple = ()       # ("xhs",)：停了的平台
    detail: str = ""            # 原话（截过）
    runs: int = 1               # 连着几轮
    since: Optional[float] = None   # 最早那一轮的开跑时刻（epoch 秒）
    rows: int = 0               # 这几轮没刷成（留到下一轮）的行
    # 同一轮里别的平台停在**别的**原因 / 别的家上（小红书 TikHub 没钱、抖音 SocialDataX Key 坏了）：
    # 各自一组，不并进这一条，免得只修了一处、另一处没人知道。
    also: tuple = ()
    # 这一家停了，但这一轮的行由另一家顶上了（备用通道开着）：巡查没卡住，只是在花备用通道的钱，
    # 原来那家还得有人去修（充值 / 换 Key），修好后把备用通道关掉。
    covered: bool = False

    @property
    def channel_label(self) -> str:
        if not self.channel:
            return "数据通道"
        try:
            return providers.get_provider(self.channel).label
        except Exception:  # noqa: BLE001 — 日志里来的名字，认不出就原样
            return self.channel

    @property
    def where(self) -> str:
        return "、".join(PLATFORM_LABELS.get(p, p) for p in self.platforms)

    @property
    def title(self) -> str:
        """一句话：卡在哪。"""
        who = self.channel_label
        if self.covered:
            return f"{self._head(who)}，这一轮由 {self.other_label} 顶上"
        return self._head(who)

    def _head(self, who: str) -> str:
        if self.cause == CAUSE_AUTH and not self.channel:
            return "没有能用的数据通道（这个平台的钥匙没配，或都失效了）"
        return {
            CAUSE_QUOTA: f"{who} 余额不足",
            CAUSE_AUTH: f"{who} 的钥匙失效或没配",
            CAUSE_RATE: f"{who}{' ' if self.channel else ''}在限流",
            CAUSE_TRANSPORT: f"连不上 {who}（超时、断线，或对方服务出错）",
            CAUSE_CHANNEL: f"{who} 用不了了",
            CAUSE_ERROR: "巡查程序自己出错了，不是数据通道的事",
            CAUSE_EXIT: "巡查程序没正常结束",
        }.get(self.cause, "巡查出了问题")

    @property
    def other_label(self) -> str:
        """顶上来的那一家（只有两家）。"""
        other = providers.SOCIALDATAX if self.channel == providers.TIKHUB else providers.TIKHUB
        try:
            return providers.get_provider(other).label
        except Exception:  # noqa: BLE001
            return other

    @property
    def label(self) -> str:
        """「TikHub 余额不足（小红书）」：标题带上停了的平台。"""
        return f"{self.title}（{self.where}）" if self.where else self.title

    @property
    def summary(self) -> str:
        """连同别的那几组一起：「TikHub 余额不足（小红书）；SocialDataX 的 Key 失效或没配（抖音）」。"""
        return "；".join(t.label for t in (self, *self.also))

    @property
    def any_standby_helps(self) -> bool:
        return any(t.standby_helps for t in (self, *self.also))

    @property
    def standby_helps(self) -> bool:
        """打开 SocialDataX 备用通道能不能顶上：停的是 TikHub、而且是钱 / Key / 连不上那几类。"""
        return (self.cause in (CAUSE_QUOTA, CAUSE_AUTH, CAUSE_TRANSPORT, CAUSE_CHANNEL)
                and self.channel == providers.TIKHUB and not self.covered)

    @property
    def advice(self) -> str:
        """该做什么（纯文本）。备用通道那一句由调用方按开关状态另说。

        2026-12-13：团队里没有技术，钱和钥匙的事一律「截图发 owner」，不出充值链接；
        备用通道开不开由 owner 定（12-12），这里不再叫人「先开备用通道顶上」。"""
        who = self.channel_label
        if self.covered:
            fix = (QUOTA_ASK if self.cause == CAUSE_QUOTA else
                   AUTH_ASK if self.cause == CAUSE_AUTH else f"等 {who} 恢复，先截图发 owner")
            return f"巡查没停，只是在花 {self.other_label} 的钱。{fix}；{who} 好了以后，备用通道由 owner 关掉。"
        if self.cause == CAUSE_QUOTA:
            return f"{QUOTA_ASK}，到账后下一轮自己接着刷。"
        if self.cause == CAUSE_AUTH:
            return f"{AUTH_ASK}。"
        if self.cause == CAUSE_RATE:
            return "多半等一会儿就好，下一轮刷成了这条提示自己消失。"
        if self.cause == CAUSE_TRANSPORT:
            return "多半是对方临时故障，通常过几轮自己会好；连着一个多小时都这样，截图发 owner。"
        if self.cause == CAUSE_CHANNEL:
            return "看下面的原话，截图发 owner。"
        if self.cause == CAUSE_ERROR:
            return "看下面的原话；读写飞书失败一般下一轮自己就好，连着好几轮截图发 owner。"
        return "截图发 owner（要查这一轮的运行记录）。"


_KIND = re.compile(r"\[([a-z_]+)/([^\]]*)\]")


def _kind_of(reason: str) -> tuple[str, str]:
    """「[quota/402] 原话」→ ("quota", "402")；没有那个前缀 → ("", "")。"""
    found = _KIND.search(reason or "")
    return (found.group(1), found.group(2)) if found else ("", "")


def _guess_channel(text: str) -> str:
    low = (text or "").lower()
    for name in (providers.TIKHUB, providers.SOCIALDATAX):
        if name in low:
            return name
    return ""


def _table_attr(table: Any, name: str) -> dict:
    value = getattr(table, name, None)
    return value if isinstance(value, dict) else {}


# 几组同时停时谁排前面：钱和 Key 是要人动手的，排前面。
_RANK = {"quota": 0, "auth": 1, "channel": 2, "transport": 3, "rate_limit": 4}


def _platform_cause(reason: str, disabled: dict) -> tuple[str, str, str]:
    """一个平台停下时的原话 → (类, 哪一家, 用来展示的原话)。"""
    kind, code = _kind_of(reason)
    if code == "no_channel":
        # 这个平台压根没有能走的通道。能走的那家本轮停用了的话，runner 已经把这句换成那家的原话
        # （runner._earlier_cause，按平台挑的）；还是这一句，就是这个平台没配 Key——
        # 别的平台上停掉的那家和它不相干，不能拿来顶（xhs 走 TikHub 没钱、抖音只配了 SocialDataX
        # 却没 Key，不是「TikHub 余额不足」）。
        return CAUSE_AUTH, "", reason
    channel = _channel_of(reason, disabled) or _guess_channel(reason)
    cause = {"quota": CAUSE_QUOTA, "auth": CAUSE_AUTH, "rate_limit": CAUSE_RATE,
             "transport": CAUSE_TRANSPORT}.get(kind, CAUSE_CHANNEL)
    return cause, channel, reason


def run_cause(run: Any) -> Optional[Trouble]:
    """一轮（railway.Run，或带同样几样东西的对象）卡在哪；没事 → None。

    先看平台停了的原话（最具体），再看程序自己报的错，再看是不是一行没问成、全被限流挡回来，
    最后才是光有一个退出码。几个平台停在不同的家 / 不同的原因上时各算一组：
    排前面的那组是这个 Trouble 本身，其余放在 `also` 里。
    """
    tables = list(getattr(run, "tables", None) or [])
    dead: dict = {}
    disabled: dict = {}
    for table in tables:
        for platform, reason in _table_attr(table, "dead_platforms").items():
            # 同一个平台好几张表各写一遍：留最具体的那句（不是「no_channel」那句笼统的）。
            if platform not in dead or _kind_of(dead[platform])[1] == "no_channel":
                dead[platform] = str(reason)
        for name, reason in _table_attr(table, "disabled_channels").items():
            disabled.setdefault(name, str(reason))
    if dead:
        groups: dict = {}
        for platform in sorted(dead):
            cause, channel, reason = _platform_cause(dead[platform], disabled)
            group = groups.setdefault((cause, channel), {"platforms": [], "detail": reason})
            group["platforms"].append(platform)
        order = sorted(groups, key=lambda k: (_RANK.get(k[0], 9), groups[k]["platforms"][0]))
        made = [Trouble(cause=cause, channel=channel, platforms=tuple(groups[(cause, channel)]["platforms"]),
                        detail=groups[(cause, channel)]["detail"][:300])
                for cause, channel in order]
        return replace(made[0], rows=_deferred(tables), also=tuple(made[1:]))
    error = str(getattr(run, "error", "") or "")
    if error:
        return Trouble(cause=CAUSE_ERROR, detail=error[:300])
    limited = sum(_as_int(getattr(t, "rate_limited_rows", 0)) for t in tables)
    if limited and not _answered(run):
        # 一行都没问成、留下的行是被限流挡回去的：没停哪个平台、退出码也可能是 0，
        # 可这一轮实际什么都没刷（「刷新失败」那条带子也数不到，这些行是「留待下一轮」）。
        deferred = _deferred(tables)
        return Trouble(cause=CAUSE_RATE, rows=deferred,
                       detail=f"{limited} 行被对方限流（退避重试后还是），一分钱没花，留到下一轮")
    code = getattr(run, "exit_code", 0)
    if code:
        return Trouble(cause=CAUSE_EXIT, detail=f"退出码 {code}")
    if disabled:
        # 有一家本轮因为钱 / Key 停了，可没有平台停下：多半是另一家（备用通道）在接。
        # 「顶上了」要有证据：另一家这一轮真回答过（used_providers 记的是收了钱的回答），
        # 而且有行真拿到了回答。另一家也超时、全是刷新失败的，照样是卡住了。
        name, why = sorted(disabled.items(), key=lambda kv: (kv[0] != providers.TIKHUB, kv[0]))[0]
        cause = {"quota": CAUSE_QUOTA, "auth": CAUSE_AUTH}.get(_kind_of(why)[0], CAUSE_CHANNEL)
        other = providers.SOCIALDATAX if name == providers.TIKHUB else providers.TIKHUB
        served = sum(_as_int((getattr(t, "used_providers", None) or {}).get(other)) for t in tables)
        covered = served > 0 and _answered(run) > 0
        return Trouble(cause=cause, channel=name, detail=why[:300], covered=covered,
                       rows=_deferred(tables))
    return None


def _channel_of(reason: str, disabled: dict) -> str:
    """平台停下时那句原话是哪一家说的。

    先找停用记录里**原话一字不差**的那家（后面几张表的原话多接了一句 EARLIER_OFF_NOTE，去掉再比）；
    再找类别和错误码都对得上的（TikHub 402、SocialDataX 1004 不会认混）；最后才只看类别。
    只按类别挑会在两家同类失败时永远挑字母在前的那家。"""
    core = reason.replace(protocol.EARLIER_OFF_NOTE, "")
    items = sorted(disabled.items())
    for name, why in items:
        if why == core:
            return name
    head = _kind_of(reason)
    for name, why in items:
        if _kind_of(why) == head:
            return name
    for name, why in items:
        if _kind_of(why)[0] == head[0]:
            return name
    return ""


def _as_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _counts(table: Any) -> dict:
    """表级的 {状态: 行数}。railway.TableRun 上是 dict，runner.RunReport 上是方法（cli 直接拿报告来用）。"""
    counts = getattr(table, "counts", None)
    if callable(counts):
        counts = counts()
    return counts if isinstance(counts, dict) else {}


def _deferred(tables: list) -> int:
    return sum(_as_int(_counts(table).get(_DEFERRED)) for table in tables)


def _answered_in(table: Any, platforms: Optional[frozenset]) -> int:
    outcomes = getattr(table, "outcomes", None)
    if isinstance(outcomes, list):           # cli 手里的 RunReport
        return sum(1 for o in outcomes
                   if getattr(o, "status", "") in _ANSWERED and not getattr(o, "no_answer", False)
                   and (platforms is None or getattr(o, "platform", "") in platforms))
    by = getattr(table, "answered_by_platform", None)
    if platforms is not None and isinstance(by, dict):
        return sum(_as_int(by.get(p)) for p in platforms)
    explicit = getattr(table, "answered_rows", None)
    if isinstance(explicit, int):
        return explicit                      # 新日志：runner 直接数好的（runner.answered_rows）
    # 老日志：只能按状态数，也分不了平台。旧版「疑似受限」的行没取到也保住这个状态，会多算——新日志不会。
    return sum(_as_int(_counts(table).get(status)) for status in _ANSWERED)


def _answered(run: Any, platforms: Optional[frozenset] = None) -> int:
    """这一轮真问到数据通道、拿到回答的行数（给了平台就只数这几个平台的）。只有它能证明通道好了。"""
    return sum(_answered_in(table, platforms) for table in (getattr(run, "tables", None) or []))


def _scope(trouble: Trouble) -> Optional[frozenset]:
    """这一组：哪几个平台好了才算过去了；说不出平台的（限流、程序出错）看全部。"""
    return frozenset(trouble.platforms) or None


def _key(trouble: Trouble) -> tuple:
    return (trouble.cause, trouble.channel, trouble.covered)


def _still_open(trouble: Trouble, fine_runs: list) -> Optional[Trouble]:
    """比它新的没事的轮里，每一组**各自**看自己的平台有没有拿到回答；好了的那组拿掉，剩下的照旧说。
    小红书 TikHub 没钱、抖音 SocialDataX Key 坏了，后来只有小红书刷成了：抖音那组还在。"""
    groups = []
    for t in (trouble, *trouble.also):
        if not t.platforms:          # 说不出平台的：哪儿拿到回答都算过去了
            if not any(_answered(run) > 0 for run in fine_runs):
                groups.append(t)
            continue
        # 一组里几个平台也各看各的：小红书配上 Key 刷成了，抖音还没 Key，这组留着、只剩抖音。
        left = tuple(p for p in t.platforms
                     if not any(_answered(run, frozenset({p})) > 0 for run in fine_runs))
        if left:
            groups.append(t if left == t.platforms else replace(t, platforms=left))
    if not groups:
        return None
    if groups[0] is trouble and len(groups) == 1 + len(trouble.also):
        return trouble
    return replace(groups[0], rows=trouble.rows, also=tuple(groups[1:]))


def run_trouble(runs: Any) -> Optional[Trouble]:
    """最近卡在同一个原因上的那一串（`runs` 最近的排前面，railway.build_runs 的结果）。没有 → None。

    * 没跑完的轮（正在跑，或被容器停掉）不算证据也不打断。
    * 没事的一轮里，**卡住的那几个平台**有行真拿到了回答（正常 / 疑似受限 / 已失效）= 好了，到此为止。
      别的平台刷成了不算（小红书卡在 TikHub 上，抖音走 SocialDataX 刷成了，小红书还是卡着）。
    * 没有这种行的没事的一轮（cron 五分钟一轮，大部分是空的；也有只剩冷却跳过、留待下一轮的）：
      没真问到数据通道，证明不了通道好了，所以通道那几类照样往前数；但程序自己出的错
      （飞书读不了之类）在那之后已经正常跑完一轮，算过去了。
    * 「备用通道顶上了」（covered）和「卡住了」算两回事：开了备用通道以后从那一轮起重新数。
    * 最近一次出的事已经过去了，不等于更早那件也过去了：小红书 TikHub 没钱 → 抖音 Key 坏 →
      抖音好了，小红书照样没人回答过，还要说。
    """
    found: Optional[Trouble] = None
    count = rows = 0
    since: Optional[float] = None
    newer: list = []           # 比这一串新的轮（没事的、已经过去了的）：拿来看各组好没好
    for run in runs or []:
        if getattr(run, "ended_at", None) is None:
            continue
        cause = run_cause(run)
        if found is None:
            if cause is None:
                newer.append(run)
                continue
            if newer:
                if cause.cause not in CHANNEL_CAUSES:
                    # 程序自己出的错：之后正常跑完过一轮就算过去了。再往前可能还有没好的通道问题，接着看。
                    if any(run_cause(r) is None for r in newer):
                        newer.append(run)
                        continue
                else:
                    cause = _still_open(cause, newer)
                    if cause is None:
                        # 这一轮的几组都好了；更早的轮可能还有别的平台没好，接着往前看。
                        newer.append(run)
                        continue
            found = cause
        elif cause is None:
            if _answered(run, _scope(found)) > 0:
                break
            continue
        elif _key(found) not in {_key(t) for t in (cause, *cause.also)}:
            break
        count += 1
        rows += cause.rows
        since = getattr(run, "started_at", None) or since
    if found is None:
        return None
    return replace(found, runs=count, since=since, rows=rows)
