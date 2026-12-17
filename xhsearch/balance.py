"""两家数据通道的**余额**。只打官方标明零费用的那两个端点。

## 为什么这件事值得单独一个模块

面板最硬的一条不变量是「**数据通道上永远不发付费请求**」，唯一的例外是「搜索可见试跑」
那个按钮（人点确认才发、有写死的总上限，见 trial.py）——它和 cron 是两个容器，
`runlock.py` 是文件锁拦不住跨容器的第二个付费执行者（钱花两份 + 人工标签
被旧快照覆盖 + 飞书写冲突）。余额查询是个请求，所以它必须被单独关起来，
而不是顺手塞进 `providers.py` 里蹭现成的请求管道——那等于把面板接到了
付费端点的同一根线上，以后谁改一行就可能顺着线漏过去。

所以这个模块：

* **不 import `providers` / `runner` / `protocol`**（有测试钉死）
* 只认 `FREE_ENDPOINTS` 里那两条路径，别的一律拼不出来
* 不做重试之外的任何编排，不写任何东西，不碰飞书

## 「免费」不是我说的，是它们自己的机器可读定义说的

| 通道 | 端点 | 出处 | 零费用的证据 |
|---|---|---|---|
| TikHub | `/api/v1/tikhub/user/get_user_info` | `get_all_endpoints_info`（免鉴权） | `endpoint_cost: 0.0` |
| SocialDataX | `/socialdatax/api/v1/points/balance` | `docs/openapi.json` | `x-socialdatax-cost-points: 0`、`"余额查询不扣积分。"` |

对照组（我们真正在花钱的那两个）：TikHub `get_note_comments` 是 `0.01`，
SocialDataX `xhs/note/comment/list` 是 `10` 积分。差别是明摆着的，不是推测。

核对日期 `FREE_CHECKED_ON`。价格表会变——哪天这两个端点开始收费，
这里的注释就是发现它的线索，`tools/probe_endpoint.py` 那套 401/404 判据同样适用。

## 读不到的时候报「读不到」，不报 0

和「缺列时 estimate 报 ¥0.00」「读到 0 行渲染成健康卡片」是同一类错误：
一个 0 在最该警惕的时刻长得像「一切正常」。余额尤其如此——**真的余额为 0**
和**读不到余额**要人做的事完全相反（一个是去充值，一个是去查 Key）。
所以 `Balance.error` 非空时，`amount` 一律是 None，页面上显示的是原因。
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Iterable, Mapping, Optional

from . import transport


def _finite_float(value: Any) -> float:
    """解析余额数值；拒绝 bool（在 Python 中是 int 子类）与 NaN / Inf。"""
    if isinstance(value, bool):
        raise ValueError("bool is not a numeric balance")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError("non-finite balance")
    return num

# 最后一次对着两家的机器可读定义核对「这两个端点零费用」的日期。
FREE_CHECKED_ON = "2026-08-26"

TIKHUB = "tikhub"
SOCIALDATAX = "socialdatax"

# **唯一允许打的两条路径。** 写成常量而不是拼字符串，是为了让
# 「面板会打哪些端点」这件事能被一个 grep 和一条测试完全回答。
FREE_ENDPOINTS = {
    TIKHUB: "/api/v1/tikhub/user/get_user_info",
    SOCIALDATAX: "/points/balance",
}

# 1 积分 = ¥0.01。和 providers.SOCIALDATAX_YUAN（10 积分/次 = ¥0.10）同源，
# 但这里不 import providers——那是这个模块存在的全部意义。
YUAN_PER_POINT = 0.01

_TIMEOUT = 15.0
_ATTEMPTS = 2


@dataclass
class Balance:
    """一家通道的余额。`error` 非空时 `amount` 一定是 None。"""

    channel: str
    label: str = ""
    # 原始数额，单位见 `unit`。读不到时是 None——**不是 0**。
    amount: Optional[float] = None
    unit: str = ""
    # 折算成人民币。TikHub 那边要乘汇率，所以可能和 amount 不同数量级。
    yuan: Optional[float] = None
    # 换算用的汇率，仅 TikHub 有。写出来是为了让页面上那个 ≈¥ 有据可查。
    rate: Optional[float] = None
    # 赠送额度（TikHub 的 free_credit）。没有这个概念的通道留 None。
    free_credit: Optional[float] = None
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and self.amount is not None

    def describe(self) -> str:
        if self.error:
            return f"{self.label}：读不到（{self.error}）"
        if self.amount is None:
            return f"{self.label}：读不到"
        if self.unit == "USD":
            return f"{self.label}：${self.amount:.2f} ≈ ¥{self.yuan:.2f}"
        return f"{self.label}：{self.amount:.0f} 积分 ≈ ¥{self.yuan:.2f}"


def _headers(api_key: str) -> dict:
    """两家共用的请求头。**一处定义**——分两处写正是 UA 漏掉的原因。

    `User-Agent` 不是可选的：TikHub 挡在 Cloudflare 后面按 UA 拦截，
    不带它直接 403（Cloudflare 1010），而 403 在页面上长得像「Key 不对」。
    """
    return {"Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "User-Agent": transport.BROWSER_UA}


def _url(base: str, channel: str) -> str:
    """拼地址。路径只能从 `FREE_ENDPOINTS` 里取，拼不出别的来。"""
    return f"{base.rstrip('/')}{FREE_ENDPOINTS[channel]}"


def _payload(response: transport.Response) -> tuple[Optional[dict], str]:
    """把响应变成 (dict, 错误话术)。两者恰有一个非空。"""
    if response.status == 0:
        return None, response.body or "请求没发出去"
    if response.status in (401, 403):
        return None, f"HTTP {response.status}：钥匙不对或没权限"
    if not response.ok:
        return None, f"HTTP {response.status}"
    try:
        data = json.loads(response.body)
    except (json.JSONDecodeError, TypeError):
        return None, "返回的不是 JSON"
    if not isinstance(data, dict):
        return None, "返回的不是一个对象"
    return data, ""


def read_tikhub(api_key: str, *, base: str, usd_to_cny: float,
                get=None) -> Balance:
    """TikHub 余额。端点零费用（见模块开头那张表）。

    `balance` 的单位是**美元**——和计价表里的 `endpoint_cost` 同一单位，
    2026-08-26 由使用者对着 TikHub 后台确认过。页面上原值和折算值并排显示：
    汇率是我们自己配的（`USD_TO_CNY`，默认 7.2），折算值随它漂，
    原值不会。

    `free_credit`（赠送额度）**不算进余额**，也不算进「还够跑多久」——
    宁可低报。
    """
    out = Balance(channel=TIKHUB, label="TikHub", unit="USD", rate=usd_to_cny)
    if not api_key:
        out.error = "面板没配 TikHub 的钥匙，截图发 owner"
        return out
    fetch = get or _get_with_retry
    response = fetch(_url(base, TIKHUB), _headers(api_key))
    data, problem = _payload(response)
    if problem:
        out.error = problem
        return out
    user = data.get("user_data")
    if not isinstance(user, dict) or user.get("balance") is None:
        out.error = "返回里没有 user_data.balance"
        return out
    try:
        out.amount = _finite_float(user["balance"])
    except (TypeError, ValueError):
        out.error = f"balance 不是数字：{user['balance']!r}"
        return out
    out.yuan = out.amount * usd_to_cny
    credit = user.get("free_credit")
    if credit is not None:
        try:
            out.free_credit = _finite_float(credit)
        except (TypeError, ValueError):
            pass
    # 账户被停用时余额可能还很好看，但一个请求都发不出去——那比余额低更急。
    if user.get("account_disabled") is True:
        out.error = "账户被停用（余额读到了，但调不动接口）"
        out.amount = None
        out.yuan = None
    return out


def read_socialdatax(api_key: str, *, base: str, get=None) -> Balance:
    """SocialDataX 积分余额。OpenAPI 明写「余额查询不扣积分」。"""
    out = Balance(channel=SOCIALDATAX, label="SocialDataX", unit="积分")
    if not api_key:
        out.error = "面板没配 SocialDataX 的钥匙，截图发 owner"
        return out
    fetch = get or _get_with_retry
    response = fetch(_url(base, SOCIALDATAX), _headers(api_key))
    data, problem = _payload(response)
    if problem:
        out.error = problem
        return out
    # 有的部署把业务体包在 data 里，有的直接平铺。两种都认，认不出就报出来。
    body = data.get("data") if isinstance(data.get("data"), dict) else data
    if body.get("balance") is None:
        out.error = "返回里没有 balance"
        return out
    try:
        out.amount = _finite_float(body["balance"])
    except (TypeError, ValueError):
        out.error = f"balance 不是数字：{body['balance']!r}"
        return out
    out.yuan = out.amount * YUAN_PER_POINT
    return out


def _get_with_retry(url: str, headers: dict) -> transport.Response:
    """重试次数刻意比付费路径少：余额读不到只是页面上少个数字，
    不值得为它把上游的限速吃掉（TikHub 这个端点是 1/second）。"""
    return transport.request_with_retry(
        "GET", url, headers, timeout=_TIMEOUT, attempts=_ATTEMPTS)


def read_all(api_keys: dict, *, tikhub_base: str, socialdatax_base: str,
             usd_to_cny: float, get=None) -> list[Balance]:
    """两家都读一遍。**一家读不到不影响另一家**——那两个账户是独立的，
    合并成一个「读余额失败」会让人分不清该去哪家后台看。
    """
    return [
        read_tikhub(api_keys.get(TIKHUB) or "", base=tikhub_base,
                    usd_to_cny=usd_to_cny, get=get),
        read_socialdatax(api_keys.get(SOCIALDATAX) or "",
                         base=socialdatax_base, get=get),
    ]


def runway_days(balances: list, yuan_per_day: float) -> Optional[float]:
    """按最近的实际花速，余额还够跑几天。算不出返回 None。

    只把**读到了的**通道算进去：读不到的那家当 0 会低报，当无穷会高报，
    两个都是错的。页面上另外说明「有一家没算进来」。

    这个数不发任何请求——花速来自 Railway 日志里已有的 run 历史。
    """
    usable = [b.yuan for b in balances if b.ok and b.yuan is not None]
    if not usable or yuan_per_day <= 0:
        return None
    return sum(usable) / yuan_per_day


# ---------- 费用、覆盖与共享账户余额差对账（Task F，纯本地、零密钥传递）----------

MINOR_SCALE = 1_000_000_000
CURRENCY_CNY = "CNY"
CURRENCY_USD = "USD"
SUPPORTED_CURRENCIES = frozenset({CURRENCY_CNY, CURRENCY_USD})
PENDING_STATUS = "待核"
SETTLED_STATUS = "已结清"
LEDGER_COLUMNS = (
    "attempts",
    "reserved",
    "explicit_free",
    "unknown_pending",
    "confirmed_spend",
    "kept_items",
    "currency",
)
_FORBIDDEN_SECRET_MARKERS = (
    "api_key",
    "apikey",
    "app_secret",
    "secret",
    "token",
    "password",
    "authorization",
    "bearer",
    "cookie",
    "credential",
)
_RAW_BALANCE_KEY_RE = re.compile(
    r"^(balance|balance_before|balance_after|raw_balance|current_balance|"
    r"account_balance|opening_balance|closing_balance|wallet_balance|free_credit)$",
    re.I,
)


def to_minor_amount(value: Any, *, is_charge: bool = False) -> int:
    """把非负金额换算成整数纳单位（1 = 10^9），消除 IEEE-754 浮点漂移。"""
    if value is None:
        return 0
    if isinstance(value, bool):
        raise ValueError("bool is not a numeric amount")
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int):
        return max(0, value * MINOR_SCALE)
    else:
        num = float(value)
        if not math.isfinite(num):
            raise ValueError("non-finite amount")
        if num <= 0.0:
            return 0
        dec = Decimal(f"{num:.12f}")
    if dec <= 0:
        return 0
    units = int((dec * MINOR_SCALE).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if is_charge and units == 0:
        return 1
    return units


def from_minor_amount(minor: int) -> float:
    return 0.0 if minor <= 0 else minor / MINOR_SCALE


def _clean_currency(currency: Any) -> str:
    code = str(currency or CURRENCY_CNY).strip().upper()
    if code not in SUPPORTED_CURRENCIES:
        raise ValueError(f"unsupported currency: {currency!r}")
    return code


def _reject_secret_fields(obj: Any) -> None:
    """严禁在对账载荷中夹带任何密钥、鉴权字段或账户绝对余额（跨服务对账不互传密钥、不暴露原始余额）。"""
    if isinstance(obj, Mapping):
        for raw_key, raw_val in obj.items():
            key_str = str(raw_key or "").strip()
            lowered = key_str.lower()
            if any(marker in lowered for marker in _FORBIDDEN_SECRET_MARKERS):
                raise ValueError(f"reconciliation payload must not carry credential field: {raw_key!r}")
            if _RAW_BALANCE_KEY_RE.fullmatch(key_str) and raw_val is not None:
                raise ValueError(
                    f"reconciliation payload must not carry raw account balance field: {raw_key!r}"
                )
            _reject_secret_fields(raw_val)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _reject_secret_fields(item)


@dataclass(frozen=True)
class SpendLedger:
    """将尝试、预留、明确免单、结果未知（待核）、供应商确认实扣、有效入库与币种分开的不可变分类账。"""

    attempts: int = 0
    reserved_minor: int = 0
    reserved_calls: int = 0
    explicit_free: int = 0
    explicit_free_minor: int = 0
    unknown_pending_minor: int = 0
    unknown_pending_calls: int = 0
    confirmed_spend_minor: int = 0
    confirmed_calls: int = 0
    kept_items: int = 0
    currency: str = CURRENCY_CNY
    service: str = "linkcheck"
    provider: str = ""

    @property
    def reserved(self) -> float:
        return from_minor_amount(self.reserved_minor)

    @property
    def explicit_free_amount(self) -> float:
        return from_minor_amount(self.explicit_free_minor)

    @property
    def unknown_pending(self) -> float:
        return from_minor_amount(self.unknown_pending_minor)

    @property
    def confirmed_spend(self) -> float:
        return from_minor_amount(self.confirmed_spend_minor)

    @property
    def budget_occupied_minor(self) -> int:
        return self.reserved_minor + self.unknown_pending_minor + self.confirmed_spend_minor

    @property
    def budget_occupied(self) -> float:
        return from_minor_amount(self.budget_occupied_minor)

    @property
    def pending_status(self) -> str:
        if (self.unknown_pending_minor > 0 or self.unknown_pending_calls > 0
                or self.reserved_minor > 0 or self.reserved_calls > 0):
            return PENDING_STATUS
        return SETTLED_STATUS

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "attempts": self.attempts,
            "reserved": self.reserved,
            "explicit_free": self.explicit_free,
            "unknown_pending": self.unknown_pending,
            "confirmed_spend": self.confirmed_spend,
            "kept_items": self.kept_items,
            "currency": self.currency,
            "reserved_calls": self.reserved_calls,
            "explicit_free_amount": self.explicit_free_amount,
            "explicit_free_released": self.explicit_free_amount,
            "unknown_pending_calls": self.unknown_pending_calls,
            "unknown_pending_spend": self.unknown_pending,
            "confirmed_calls": self.confirmed_calls,
            "budget_occupied": self.budget_occupied,
            "pending_status": self.pending_status,
            "historical_waiver_is_savings": False,
            "historical_free_not_savings": True,
        }
        if self.service:
            payload["service"] = self.service
        if self.provider:
            payload["provider"] = self.provider
        return payload


def build_spend_ledger(
    *,
    attempts: int = 0,
    reserved: Any = 0.0,
    reserved_minor: Optional[int] = None,
    reserved_calls: int = 0,
    explicit_free: int = 0,
    explicit_free_amount: Any = 0.0,
    explicit_free_minor: Optional[int] = None,
    unknown_pending: Any = 0.0,
    unknown_pending_minor: Optional[int] = None,
    unknown_pending_calls: int = 0,
    confirmed_spend: Any = 0.0,
    confirmed_spend_minor: Optional[int] = None,
    confirmed_calls: int = 0,
    kept_items: int = 0,
    currency: str = CURRENCY_CNY,
    service: str = "linkcheck",
    provider: str = "",
) -> SpendLedger:
    code = _clean_currency(currency)
    res_minor = (max(0, int(reserved_minor)) if reserved_minor is not None
                 else to_minor_amount(reserved))
    free_minor = (max(0, int(explicit_free_minor)) if explicit_free_minor is not None
                  else to_minor_amount(explicit_free_amount))
    unk_minor = (max(0, int(unknown_pending_minor)) if unknown_pending_minor is not None
                 else to_minor_amount(unknown_pending))
    conf_minor = (max(0, int(confirmed_spend_minor)) if confirmed_spend_minor is not None
                  else to_minor_amount(confirmed_spend))
    return SpendLedger(
        attempts=max(0, int(attempts)),
        reserved_minor=res_minor,
        reserved_calls=max(0, int(reserved_calls)),
        explicit_free=max(0, int(explicit_free)),
        explicit_free_minor=free_minor,
        unknown_pending_minor=unk_minor,
        unknown_pending_calls=max(0, int(unknown_pending_calls)),
        confirmed_spend_minor=conf_minor,
        confirmed_calls=max(0, int(confirmed_calls)),
        kept_items=max(0, int(kept_items)),
        currency=code,
        service=str(service or "").strip(),
        provider=str(provider or "").strip().lower(),
    )


def ledger_from_mapping(
    data: SpendLedger | Mapping[str, Any],
    *,
    default_currency: str = CURRENCY_CNY,
    default_service: str = "",
    default_provider: str = "",
) -> SpendLedger:
    if isinstance(data, SpendLedger):
        return data
    if not isinstance(data, Mapping):
        raise TypeError(f"expected SpendLedger or Mapping, got {type(data).__name__}")
    _reject_secret_fields(data)
    if data.get("unknown_pending_spend") is not None:
        # 兼容 JevforCoentent 外部语料账本形状（unknown_pending 为次数、unknown_pending_spend 为金额）。
        unknown_amount = data["unknown_pending_spend"]
        unknown_calls = (
            int(data["unknown_pending_calls"])
            if data.get("unknown_pending_calls") is not None
            else int(data.get("unknown_pending") or 0)
        )
    else:
        unknown_amount = data.get("unknown_pending", 0.0)
        unknown_calls = int(data.get("unknown_pending_calls") or 0)
    free_amount = (
        data["explicit_free_amount"]
        if data.get("explicit_free_amount") is not None
        else data.get("explicit_free_released", 0.0)
    )
    return build_spend_ledger(
        attempts=int(data.get("attempts") or 0),
        reserved=data.get("reserved", 0.0),
        reserved_calls=int(data.get("reserved_calls") or 0),
        explicit_free=int(data.get("explicit_free") or 0),
        explicit_free_amount=free_amount,
        unknown_pending=unknown_amount,
        unknown_pending_calls=unknown_calls,
        confirmed_spend=data.get("confirmed_spend", 0.0),
        confirmed_calls=int(data.get("confirmed_calls") or 0),
        kept_items=int(data.get("kept_items") or 0),
        currency=str(data.get("currency") or default_currency),
        service=str(data.get("service") if data.get("service") is not None else default_service),
        provider=str(data.get("provider") if data.get("provider") is not None else default_provider),
    )


def _convert_minor(minor: int, source_currency: str, target_currency: str, *, usd_to_cny: float) -> int:
    if minor <= 0 or source_currency == target_currency:
        return max(0, int(minor))
    rate_num = _finite_float(usd_to_cny)
    if rate_num <= 0:
        raise ValueError("usd_to_cny must be positive")
    rate = Decimal(f"{rate_num:.12f}")
    raw = Decimal(int(minor))
    if source_currency == CURRENCY_USD and target_currency == CURRENCY_CNY:
        converted = raw * rate
    elif source_currency == CURRENCY_CNY and target_currency == CURRENCY_USD:
        converted = raw / rate
    else:
        raise ValueError(f"cannot convert {source_currency} to {target_currency}")
    return int(converted.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def convert_ledger_currency(
    ledger: SpendLedger | Mapping[str, Any],
    target_currency: str,
    *,
    usd_to_cny: float = 7.2,
) -> SpendLedger:
    src = ledger_from_mapping(ledger)
    dst_code = _clean_currency(target_currency)
    if src.currency == dst_code:
        return src
    return SpendLedger(
        attempts=src.attempts,
        reserved_minor=_convert_minor(src.reserved_minor, src.currency, dst_code, usd_to_cny=usd_to_cny),
        reserved_calls=src.reserved_calls,
        explicit_free=src.explicit_free,
        explicit_free_minor=_convert_minor(
            src.explicit_free_minor, src.currency, dst_code, usd_to_cny=usd_to_cny),
        unknown_pending_minor=_convert_minor(
            src.unknown_pending_minor, src.currency, dst_code, usd_to_cny=usd_to_cny),
        unknown_pending_calls=src.unknown_pending_calls,
        confirmed_spend_minor=_convert_minor(
            src.confirmed_spend_minor, src.currency, dst_code, usd_to_cny=usd_to_cny),
        confirmed_calls=src.confirmed_calls,
        kept_items=src.kept_items,
        currency=dst_code,
        service=src.service,
        provider=src.provider,
    )


def merge_spend_ledgers(
    ledgers: Iterable[SpendLedger | Mapping[str, Any]],
    *,
    currency: str = CURRENCY_CNY,
    usd_to_cny: float = 7.2,
    service: str = "linkcheck",
    provider: str = "",
) -> SpendLedger:
    dst_code = _clean_currency(currency)
    attempts = reserved_minor = reserved_calls = 0
    explicit_free = explicit_free_minor = 0
    unknown_minor = unknown_calls = 0
    confirmed_minor = confirmed_calls = kept_items = 0
    seen_providers: set[str] = set()
    for item in ledgers:
        conv = convert_ledger_currency(item, dst_code, usd_to_cny=usd_to_cny)
        attempts += conv.attempts
        reserved_minor += conv.reserved_minor
        reserved_calls += conv.reserved_calls
        explicit_free += conv.explicit_free
        explicit_free_minor += conv.explicit_free_minor
        unknown_minor += conv.unknown_pending_minor
        unknown_calls += conv.unknown_pending_calls
        confirmed_minor += conv.confirmed_spend_minor
        confirmed_calls += conv.confirmed_calls
        kept_items += conv.kept_items
        if conv.provider:
            seen_providers.add(conv.provider)
    merged_provider = (
        str(provider).strip().lower()
        if provider
        else (next(iter(seen_providers)) if len(seen_providers) == 1 else "")
    )
    return SpendLedger(
        attempts=attempts,
        reserved_minor=reserved_minor,
        reserved_calls=reserved_calls,
        explicit_free=explicit_free,
        explicit_free_minor=explicit_free_minor,
        unknown_pending_minor=unknown_minor,
        unknown_pending_calls=unknown_calls,
        confirmed_spend_minor=confirmed_minor,
        confirmed_calls=confirmed_calls,
        kept_items=kept_items,
        currency=dst_code,
        service=service,
        provider=merged_provider,
    )


def reconcile_shared_balance(
    *,
    local_ledger: SpendLedger | Mapping[str, Any],
    balance_delta: Optional[float] = None,
    balance_before: Optional[float] = None,
    balance_after: Optional[float] = None,
    peer_ledgers: Iterable[SpendLedger | Mapping[str, Any]] = (),
    account_currency: str = CURRENCY_USD,
    usd_to_cny: float = 7.2,
    shared_account: bool = True,
    provider: str = "",
    window_start: Optional[int | str] = None,
    window_end: Optional[int | str] = None,
) -> dict[str, Any]:
    """按共享供应商账户时间窗对账：不互传密钥、输出不暴露账户绝对余额，余额差只计一次，绝不与分项实扣重复相加。

    `peer_ledgers` 生产上还没人传：外部语料抓取那边还不产出分项账本，跨服务对账没接线（1.0 之后再接），
    现在只有测试传；面板上的余额对账按单服务估算，那句话也这么写（visibility.render_report）。
    """
    if balance_delta is not None and (balance_before is not None or balance_after is not None):
        raise ValueError("pass either balance_delta or balance_before/balance_after, not both")
    acct_code = _clean_currency(account_currency)
    expected_prov = str(provider or "").strip().lower()
    local_raw = ledger_from_mapping(local_ledger)
    if expected_prov and local_raw.provider and local_raw.provider != expected_prov:
        raise ValueError(
            f"local_ledger provider {local_raw.provider!r} does not match account provider {expected_prov!r}"
        )
    local_acct = convert_ledger_currency(local_raw, acct_code, usd_to_cny=usd_to_cny)
    peers_acct: list[SpendLedger] = []
    for p in (peer_ledgers or ()):
        peer_parsed = ledger_from_mapping(p, default_currency=acct_code, default_service="peer")
        if expected_prov and peer_parsed.provider and peer_parsed.provider != expected_prov:
            raise ValueError(
                f"peer_ledger provider {peer_parsed.provider!r} does not match account provider {expected_prov!r}"
            )
        peers_acct.append(convert_ledger_currency(peer_parsed, acct_code, usd_to_cny=usd_to_cny))
    peer_merged = merge_spend_ledgers(
        peers_acct, currency=acct_code, usd_to_cny=usd_to_cny, service="peer", provider=expected_prov
    )

    known_confirmed_minor = local_acct.confirmed_spend_minor + peer_merged.confirmed_spend_minor
    known_unknown_minor = local_acct.unknown_pending_minor + peer_merged.unknown_pending_minor
    known_reserved_minor = local_acct.reserved_minor + peer_merged.reserved_minor
    known_max_minor = known_confirmed_minor + known_unknown_minor + known_reserved_minor
    waived_minor = local_acct.explicit_free_minor + peer_merged.explicit_free_minor
    has_pending = (
        known_unknown_minor > 0
        or known_reserved_minor > 0
        or local_acct.unknown_pending_calls > 0
        or peer_merged.unknown_pending_calls > 0
        or local_acct.reserved_calls > 0
        or peer_merged.reserved_calls > 0
    )

    resolved_prov = expected_prov or local_acct.provider or peer_merged.provider
    base_out: dict[str, Any] = {
        "currency": acct_code,
        "shared_account": bool(shared_account),
        "secret_shared": False,
        "raw_balance_included": False,
        "balance_delta_counted_once": True,
        "historical_waiver_is_savings": False,
        "waived_not_savings_amount": from_minor_amount(waived_minor),
        "window_start": window_start,
        "window_end": window_end,
        "local": local_acct.to_dict(),
        "local_confirmed_spend": local_acct.confirmed_spend,
        "local_unknown_pending": local_acct.unknown_pending,
        "local_reserved": local_acct.reserved,
        "local_explicit_free": local_acct.explicit_free,
        "local_kept_items": local_acct.kept_items,
        "peer_confirmed_spend": peer_merged.confirmed_spend,
        "peer_unknown_pending": peer_merged.unknown_pending,
        "known_confirmed_spend": from_minor_amount(known_confirmed_minor),
    }
    if resolved_prov:
        base_out["provider"] = resolved_prov

    delta_minor: Optional[int] = None
    increase_minor: Optional[int] = None
    if balance_delta is not None:
        delta_num = _finite_float(balance_delta)
        if delta_num < 0:
            increase_minor = to_minor_amount(-delta_num)
        else:
            delta_minor = to_minor_amount(delta_num)
    elif balance_before is not None and balance_after is not None:
        before_num = _finite_float(balance_before)
        after_num = _finite_float(balance_after)
        if after_num > before_num:
            increase_minor = max(0, to_minor_amount(after_num) - to_minor_amount(before_num))
        else:
            delta_minor = max(0, to_minor_amount(before_num) - to_minor_amount(after_num))

    if delta_minor is None and increase_minor is None:
        base_out.update(
            status="balance_unavailable",
            pending_status=PENDING_STATUS,
            account_balance_delta=None,
            topup_or_refund_detected=False,
            external_or_unattributed_spend=None,
            unconfirmed_within_pending=None,
            free_credit_or_delayed_gap=None,
            total_deduplicated_spend=from_minor_amount(known_confirmed_minor),
            note="缺少完整的起止余额变化（待核），仅列出已确认实扣与待核金额，不把读不到当零扣费。",
        )
        return base_out

    if increase_minor is not None:
        base_out.update(
            status="topup_detected",
            pending_status=PENDING_STATUS,
            account_balance_delta=None,
            balance_increase=from_minor_amount(max(0, increase_minor)),
            topup_or_refund_detected=True,
            external_or_unattributed_spend=None,
            unconfirmed_within_pending=None,
            free_credit_or_delayed_gap=None,
            total_deduplicated_spend=from_minor_amount(known_confirmed_minor),
            note="窗口内账户余额上升（可能发生充值或退款，待核），保留分项确认实扣，不以负差额冲抵消耗。",
        )
        return base_out

    assert delta_minor is not None
    external_minor = 0
    pending_covered_minor = 0
    shortfall_minor = 0
    if delta_minor > known_max_minor:
        external_minor = delta_minor - known_max_minor
        pending_covered_minor = known_unknown_minor + known_reserved_minor
        status = "shared_external_delta" if shared_account else "unattributed_delta"
        # 无论是否传入 peer_ledgers，只要账户实际降幅仍超出全部已知确认实扣与待核上限（external_minor > 0），
        # 超出部分就尚未被任何已提供账本解释，必须保持「待核」直至该差额完成核销。
        pending_label = PENDING_STATUS
        note = (
            "共享账户余额差只计一次：超出已提供账本确认实扣与待核上限的差额（待核），归属同账户其他未纳入账本的服务"
            "或跨窗口请求，严禁与各仓分项花费重复累加。"
            if shared_account
            else "账户余额降幅超出本地已确认与待核上限（待核），请核查跨进程或跨窗口请求。"
        )
    elif delta_minor < known_confirmed_minor:
        shortfall_minor = known_confirmed_minor - delta_minor
        status = "delta_below_confirmed"
        pending_label = PENDING_STATUS
        note = "余额降幅小于已确认计费额（待核），可能消耗了赠送额度或供应商账单延迟入账。"
    else:
        pending_covered_minor = delta_minor - known_confirmed_minor
        if has_pending:
            status = "pending_verification"
            pending_label = PENDING_STATUS
            note = "存在结果未知请求（待核）；共享账户余额差只计一次，待与供应商逐笔账单核实。"
        elif delta_minor == 0:
            status = "reconciled_zero"
            pending_label = SETTLED_STATUS
            note = "起止余额无变化，确认实扣为 0；明确免单请求仅记尝试与免单，不计为成本节省。"
        else:
            status = "reconciled"
            pending_label = SETTLED_STATUS
            note = "起止余额差与已确认实扣一致；共享账户余额差只计一次。"

    # 共享账户总支出去重口径：取账户实际净降幅与已知确认实扣的较大值，绝不把账户差额与分项花费重复相加。
    deduplicated_minor = max(delta_minor, known_confirmed_minor)
    base_out.update(
        status=status,
        pending_status=pending_label,
        account_balance_delta=from_minor_amount(delta_minor),
        topup_or_refund_detected=False,
        external_or_unattributed_spend=from_minor_amount(external_minor),
        unconfirmed_within_pending=from_minor_amount(pending_covered_minor),
        free_credit_or_delayed_gap=from_minor_amount(shortfall_minor),
        total_deduplicated_spend=from_minor_amount(deduplicated_minor),
        note=note,
    )
    return base_out
