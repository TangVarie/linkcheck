"""运营面板「行业知识」页的「自动起草」（2026-12-18 续）：采小红书上大家在问什么，连同单子交给写作台。

owner 12-18：「一个知识包基础知识从哪里来？能不能直接从网络或者小红书进行一些搜索来奠基，总不能直接让运营一条条手填，
运营是核实以及补充」；「网页搜索用模型自带搜索，然后小红书用我们的 linkcheck 的实时端口」。

**分工**：面板（这里）在一个包下面收「要覆盖什么」、几个小红书搜索词、想要几条和名字；有搜索词就采一份摘要
（每个词搜一页笔记，赞最多的几篇各拉一页热评），连同单子 `POST /ops/knowledge {action: draft}` 交给写作台。写作台只存单
（`autowriter.knowledge_draft_jobs`）；三省六部的 worker 认领去起草：摘要里大家在问什么拿来出题，事实用模型自带的网页
搜索逐题查权威出处；摘要里真实的体验、担心、圈内说法起草成「用户视角」条目（12-18 owner：「独特的用户视角，不应该不采纳」；
出处写「小红书用户说法（搜「词」，N 篇笔记）」，一律小心说）。起草的一律是**待核**，团队在这一页核过才给写手。

**摘要的形状**只在写作台 `deskcore/knowledge_drafts.py` 定义一次（v1）::

    {"v": 1, "source": "xhs", "collected_at": "...",
     "queries": [{"q": "搜索词", "notes": 8}],
     "notes": [{"q": "搜索词", "title": "笔记标题", "text": "", "likes": 123, "comments": ["热评", "..."]}]}

不收作者、笔记号、链接、图片（只要「大家在问什么、怎么说」）。搜索结果这一页本来就不带正文（providers 的规矩：
作者、正文、图片一个字都不往外带），所以 `text` 空着，问题和说法主要看标题和热评。上限和写作台一样。面板这头另在摘要里
记两样（写作台收拾时丢掉多出来的键，所以只是顺手带着；页面上那一行看的是进程内的 `Job`）：`"via"` 哪几家真回答过，
`"down"` 两家（配了钥匙的那几家）都没通、半路停了的时候是哪几家，没停就是空的。

**哪家接口**（owner 12-18：「如果 TikHub 端口挂了呢？」）：先 TikHub（同搜索可见那个端点）；面板还配了
`SOCIALDATAX_API_KEY` 的，TikHub 没通就换 SocialDataX（巡查里它本来就是 TikHub 的备胎）。**熔断按家算**：同一家连着两次
请求没拿到能用的回答（一次请求 = 一次 `send_with_retry`，里面已经重试过一回；「这篇没了」不算没通），这一单剩下的就不再用它，
刚才没通的那个请求在下一家再发一次。搜索（一个词就这一下）没回答就接着发，直到拿到回答或者这一家熔断；一页热评没回答就算了。
最后一家也熔断就**立刻停**，不再发任何请求，已经采到的照交；一篇没采到也照样交单（只按「要覆盖什么」上网起草），页面上说清是
「两家都没通」还是「词太偏」。TikHub 挂死（每次都等满 20 秒）时最坏：每家 2 次请求 × 2 次尝试 × 20 秒，两家约 3 分钟就停，
不会像以前那样每个请求都等满、一单拖十几分钟。SocialDataX 的搜索那一页只有笔记号和广告标记（没标题、没赞数，见
providers._sdx_parse），换到它之后每个词按页面顺序拉前 3 篇的热评，摘要里那几篇只有热评。

**钱**（和「搜索可见试跑」「日检」各记各的账）：

* 每月上限 `KNOWLEDGE_XHS_MONTHLY_CAP_YUAN`（元，北京时间自然月，默认 ¥50，最多 ¥1000；写 0 = 不采小红书，单子照下、
  只按「要覆盖什么」上网起草）。账本是「面板设置」里的一格 `knowledge.collect.spend`
  （`{"month": "2026-12", "yuan": 已花, "held": 正在采的那一单预留的, "runs": 采过几次}`）。
* **先记账再发**：一单开采之前按最坏情况（每个词 1 页搜索 + 3 页热评，加 RETRY_SLACK 次余量）整笔预留，单价按这一单可能用到的
  几家里最贵的那一家算（SocialDataX ¥0.10 / 次，TikHub 约 ¥0.072），过了本月上限就不采；采完按实际发出的请求、实际那一家的
  单价结账（失败的照样算钱，TikHub 小红书失败也收费），没用完的退回去。进程半路没了，预留的那笔留在账上（宁可多记，不少记）。
  读不到「面板设置」（没接登记表）就不采。
* 一个面板进程同一时刻只采一单（采一单大约 1～2 分钟，在后台线程里跑，不占着请求）。

**日志**只打包代号、条数、请求次数、金额和哪家接口；搜索词、标题、评论、名字、钥匙一个字都不打。
"""

from __future__ import annotations

import math
import os
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Optional

from . import providers
from .protocol import Err, Failure, Ok

CAP_ENV = "KNOWLEDGE_XHS_MONTHLY_CAP_YUAN"
CAP_DEFAULT_YUAN = 50.0
CAP_MAX_YUAN = 1000.0
KEY_SPEND = "knowledge.collect.spend"
BEIJING = timezone(timedelta(hours=8))

# 和写作台 knowledge_drafts 的上限一样（多交了写作台也会截掉，这里先不多采）
SCOPE_MAX = 200
SEEDS_MAX = 5
SEED_MAX = 20
WANT_MIN, WANT_MAX, WANT_DEFAULT = 5, 40, 20
NOTES_MAX = 40
NOTE_TITLE_MAX = 60
NOTE_COMMENTS_MAX = 8
COMMENT_MAX = 80

NOTES_PER_SEED = 8                 # 每个词第 1 页里留几篇（不是广告位、有标题的）
COMMENT_NOTES_PER_SEED = 3         # 其中赞最多的几篇各拉一页热评
# 一单的发送次数上限（两家合起来数，每次真发出去都算一次）在「每个词 1 + 3 次」之外多留的余量：
# 4 次给一家没通时白发的那两次请求（熔断前连着 2 次 × 每次最多 2 次尝试；熔断的那个请求换到下一家再发一次，
# 顶的是它自己那一格，不另占），另外 4 次照旧留给平常那一下重试（5xx、超时）。
# 两家都没通时一共发 2 × 2 × 2 = 8 次，一个词的一单（4 + 8 = 12 次）也装得下。
RETRY_SLACK = 8
TRIP_AFTER = 2                     # 同一家连着几次请求没拿到能用的回答，这一单就不再用它
VENDORS = (providers.TIKHUB, providers.SOCIALDATAX)   # 先 TikHub，没通再 SocialDataX；没配钥匙的不排
REQUEST_TIMEOUT = 20.0
JOB_MEMORY_SECONDS = 6 * 3600      # 采过的那一单在页面上留多久（进程内，重新部署就清）

COMMENTS = "comments"             # providers 里小红书评论那一页的用途名

COLLECTING = "collecting"
SENT = "sent"
FAILED = "failed"

BUSY = "面板正在采另一个包的小红书（{pack}），采完再下"
CAPPED = ("这个月采小红书的额度用完了（已花 ¥{spent:.2f} / 上限 ¥{cap:.0f}）：清空搜索词就只按「要覆盖什么」上网起草，"
          "或者找 owner 调额度")
NO_LEDGER = "面板读不到记账的地方（登记表没接上）：这次不采小红书。清空搜索词就只按「要覆盖什么」上网起草"
NO_KEY = ("面板没配小红书的接口钥匙（TikHub、SocialDataX 都没配）：这次不采小红书。"
          "清空搜索词就只按「要覆盖什么」上网起草")
CAP_OFF = "采小红书这会儿关着（每月额度设成了 0）：清空搜索词就只按「要覆盖什么」上网起草"
STARTED = ("开始采小红书了：{n} 个词，每个词一页笔记、赞最多的几篇看热评，大约 1～2 分钟。采完自动交给写作台，"
           "过一会儿刷新这一页看")
NOTHING_FOUND = "小红书这次一篇都没采到（词太偏），单子照样交了：只按「要覆盖什么」上网起草"
# 下面几句的 {who}：配了两家就是「两家接口都」，只配了一家就是「接口」；{names} 是那几家的名字
ALL_DOWN = "小红书{who}没通（{names}），单子照样交了：只按「要覆盖什么」上网起草"
CUT_SHORT = "采到一半{who}没通（{names}），只交了采到的这些"
SWITCHED = "{dead} 没通，改用 {alive} 采的"
SWITCHED_MIDWAY = "{dead} 中途没通，后面改用 {alive} 采的"
ONLY_VIA = "用 {alive} 采的"


def beijing_month(now: float) -> str:
    return datetime.fromtimestamp(now, BEIJING).strftime("%Y-%m")


def cap_from_env(env: Optional[dict] = None) -> float:
    """每月上限（元）。没设 = 默认 ¥50；0 = 不采；看不懂、负数 = 默认；超过 ¥1000 按 ¥1000。"""
    raw = ((env if env is not None else os.environ).get(CAP_ENV) or "").strip()
    if not raw:
        return CAP_DEFAULT_YUAN
    try:
        value = float(raw)
    except ValueError:
        return CAP_DEFAULT_YUAN
    if not math.isfinite(value) or value < 0:
        return CAP_DEFAULT_YUAN
    return min(value, CAP_MAX_YUAN)


def clean_line(raw: Any, cap: int) -> str:
    """一句话：NFKC、空白并成一个空格、去头尾、去控制字符，截到 cap 字。"""
    if not isinstance(raw, str):
        return ""
    text = unicodedata.normalize("NFKC", raw)
    text = "".join(ch for ch in text if ch in "\t\n\r " or unicodedata.category(ch)[0] != "C")
    return " ".join(text.split())[:cap]


_LIST_SEP = re.compile(r"[、,，;；\n]")


def clean_seeds(raw: Any) -> Optional[list]:
    """搜索词：顿号、逗号、分号、换行分开；去空、去重；最多 SEEDS_MAX 个、每个最多 SEED_MAX 字。不对回 None。"""
    if raw in (None, ""):
        return []
    if isinstance(raw, str):
        items = _LIST_SEP.split(raw)
    elif isinstance(raw, list):
        items = raw
    else:
        return None
    out: list = []
    for item in items:
        if not isinstance(item, str):
            return None
        text = clean_line(item, 10 * SEED_MAX)
        if not text:
            continue
        if len(text) > SEED_MAX:
            return None
        if text not in out:
            out.append(text)
    return out if len(out) <= SEEDS_MAX else None


def likes_of(raw: Any) -> int:
    """赞数：整数，或「1.2万」「3w+」「999+」这种字；认不出回 0。"""
    if isinstance(raw, bool):
        return 0
    if isinstance(raw, (int, float)) and math.isfinite(raw):
        return max(0, int(raw))
    text = str(raw or "").strip().lower().rstrip("+")
    mult = 1
    if text.endswith(("万", "w")):
        mult, text = 10_000, text[:-1]
    elif text.endswith(("千", "k")):
        mult, text = 1_000, text[:-1]
    try:
        return max(0, int(float(text) * mult))
    except ValueError:
        return 0


# ---------- 账本 ----------


class Ledger:
    """「面板设置」里那一格（update_json：读、改、写一次）。`store` 是 () -> SettingsStore。"""

    def __init__(self, store: Callable[[], Any], cap_yuan: float, *, clock: Callable[[], float] = time.time):
        self.store = store
        self.cap = float(cap_yuan)
        self.clock = clock

    def _fresh(self, current: Any, month: str) -> dict:
        cur = dict(current) if isinstance(current, dict) else {}
        if cur.get("month") != month:
            cur = {"month": month, "yuan": 0.0, "held": 0.0, "runs": 0}
        for k in ("yuan", "held"):
            try:
                cur[k] = max(0.0, float(cur.get(k) or 0.0))
            except (TypeError, ValueError):
                cur[k] = 0.0
        return cur

    def reserve(self, yuan: float) -> tuple[bool, float]:
        """预留 yuan。回（拿到没有, 本月已花 + 预留着的）。读写出错原样上抛。"""
        month = beijing_month(self.clock())
        box: dict = {}

        def change(current: Any) -> Any:
            cur = self._fresh(current, month)
            used = cur["yuan"] + cur["held"]
            box["used"] = used
            if used + yuan > self.cap + 1e-9:
                box["ok"] = False
                return current if isinstance(current, dict) and current.get("month") == month else cur
            box["ok"] = True
            cur["held"] = round(cur["held"] + yuan, 4)
            return cur

        self.store().update_json(KEY_SPEND, change, {})
        return bool(box.get("ok")), float(box.get("used") or 0.0)

    def settle(self, held: float, spent: float) -> None:
        """结账：退回预留的 held，记上实际花的 spent。跨了月的：预留在上个月，花的记进这个月（宁可多记）。"""
        month = beijing_month(self.clock())

        def change(current: Any) -> Any:
            cur = self._fresh(current, month)
            cur["held"] = round(max(0.0, cur["held"] - held), 4)
            cur["yuan"] = round(cur["yuan"] + spent, 4)
            cur["runs"] = int(cur.get("runs") or 0) + 1
            return cur

        self.store().update_json(KEY_SPEND, change, {})


class _Budget:
    """一单的发送次数闸门 + 花了多少（给 providers.send_with_retry 的 reserve_attempt 用；两家合起来数，每张票按
    那一家的单价记）。

    **拿票的时候就把这一次的钱和次数记上**，只有确认没收钱（release_free）或者根本没发（abort_unsent）才退回去。
    send_with_retry 是先解回包、再 commit：解回包那一步要是抛了（回包里某个字段的类型怪），这一次已经发出去、可能收了钱，
    票却既没 commit 也没退——以前那样「commit 才记」就少记一笔，结账时把花掉的钱当没花退回账上。宁可多记，不少记。"""

    def __init__(self, calls: int):
        self.left = int(calls)
        self.yuan = 0.0
        self.sent = 0

    def reserve(self, n: int, price: float):
        if self.left < n:
            return None
        self.left -= n
        self.yuan += n * price
        self.sent += n
        return _Ticket(self, n, price)

    def spent(self) -> float:
        """结账、页面上用的那个数（加加减减的浮点零头抹掉，不会出现 -0.00）。"""
        return max(0.0, round(self.yuan, 4))


class _Ticket:
    def __init__(self, budget: _Budget, n: int, price: float):
        self.budget, self.n, self.price = budget, n, price
        self.open = True                           # 每张票只结一次（退过、认过就不再动）

    def commit(self, in_doubt: bool = False) -> None:
        self.open = False                          # 拿票时已经记上了

    def release_free(self) -> None:
        if self.open:                              # 发出去了、确认没收钱：次数照算，钱退回
            self.open = False
            self.budget.yuan -= self.n * self.price

    def abort_unsent(self) -> None:
        if self.open:                              # 根本没发：钱、次数、额度都退回
            self.open = False
            self.budget.yuan -= self.n * self.price
            self.budget.sent -= self.n
            self.budget.left += self.n


def worst_calls(seeds: int) -> int:
    return seeds * (1 + COMMENT_NOTES_PER_SEED) + RETRY_SLACK


def _keys(raw: Any) -> dict:
    """{供应商: 钥匙}，只留认得的那两家、去掉空的。面板交来的是 config.api_keys 那一份（cli._api_keys）。"""
    raw = raw if isinstance(raw, Mapping) else {}
    out = {}
    for vendor in VENDORS:
        key = str(raw.get(vendor) or "").strip()
        if key:
            out[vendor] = key
    return out


def vendor_chain(keys: Mapping[str, str]) -> list:
    """这一单按顺序能用哪几家：先 TikHub，再 SocialDataX；没配钥匙的不排。一家都没有 = 采不了。"""
    return [v for v in VENDORS if keys.get(v)]


def held_price(chain: list) -> float:
    """预留的单价：这一单可能用到的几家、两种请求里最贵的那一个（宁可多留，不少留）。"""
    return max(providers.get_provider(v).yuan_per_call("xhs", p) for v in chain for p in (providers.SEARCH, COMMENTS))


def label(vendor: str) -> str:
    try:
        return providers.get_provider(vendor).label
    except ValueError:
        return vendor


# ---------- 采 ----------


def _notes_of(result: Any) -> list:
    """搜索那一页 → 留前 NOTES_PER_SEED 篇（不是广告位的）。

    TikHub 那一页每篇带一张卡片（`detail`：标题、赞评数）：有卡片没标题的（话题卡这类）不要。SocialDataX 的搜索那一页
    根本不带卡片（只有笔记号和广告标记，见 providers._sdx_parse）：照页面顺序留着、标题空着、赞数当 0，内容靠后面那页
    热评；拉完热评还是什么都没有的，collect 最后丢掉。"""
    if not isinstance(result, Ok) or not isinstance(result.data, dict):
        return []
    picked = []
    for n in result.data.get("notes") or []:
        if not isinstance(n, dict) or n.get("ad") or not isinstance(n.get("note_id"), str):
            continue
        detail = n.get("detail")
        if isinstance(detail, dict):
            title = clean_line(detail.get("title"), NOTE_TITLE_MAX)
            if not title:
                continue
            picked.append({"note_id": n["note_id"], "title": title, "likes": likes_of(detail.get("liked")),
                           "has_comments": likes_of(detail.get("comments")) > 0 or "comments" not in detail})
        else:
            picked.append({"note_id": n["note_id"], "title": "", "likes": 0, "has_comments": True})
        if len(picked) >= NOTES_PER_SEED:
            break
    return picked


def _comments_of(result: Any) -> list:
    """一页热评（两家归一成同一种形状：content / like_count / is_author_comment，见 providers 文件头）。"""
    if not isinstance(result, Ok) or not isinstance(result.data, dict):
        return []
    items = [c for c in result.data.get("items") or [] if isinstance(c, dict) and not c.get("is_author_comment")]
    items.sort(key=lambda c: likes_of(c.get("like_count")), reverse=True)
    out: list = []
    for c in items:
        text = clean_line(c.get("content"), COMMENT_MAX)
        if text and text not in out:
            out.append(text)
        if len(out) >= NOTE_COMMENTS_MAX:
            break
    return out


Send = Callable[..., Any]


def _answered(result: Any) -> bool:
    """这一家给了能用的回答：解出来了，或者明说「这篇没了」（内容的事，不是这家没通）。"""
    return isinstance(result, Ok) or (isinstance(result, Err) and result.kind == Failure.GONE)


class _Chain:
    """这一单按顺序用哪几家、当前这家连着几次没拿到回答（熔断，见文件头「哪家接口」）。只往后换，不回头。"""

    def __init__(self, vendors: list):
        self.vendors = list(vendors)
        self.at = 0
        self.misses = 0
        self.via: list = []               # 真回答过（拿到过结果）的，按先后
        self.tripped: list = []           # 这一单不再用的，按先后

    def current(self) -> Optional[str]:
        return self.vendors[self.at] if self.at < len(self.vendors) else None

    def answered(self, vendor: str, served: bool) -> None:
        self.misses = 0
        if served and vendor not in self.via:
            self.via.append(vendor)

    def missed(self, vendor: str) -> bool:
        """这一家又一次没回答。到了 TRIP_AFTER 次就熔断、换下一家，回 True。"""
        self.misses += 1
        if self.misses < TRIP_AFTER:
            return False
        self.tripped.append(vendor)
        self.at += 1
        self.misses = 0
        return True

    @property
    def down(self) -> list:
        """配了钥匙的每一家都熔断了（半路停了）→ 那几家；不然空的。"""
        return list(self.tripped) if self.vendors and self.current() is None else []


def collect(seeds: list, *, keys: Mapping[str, str], budget: _Budget, send: Send = providers.send_with_retry,
            clock: Callable[[], float] = time.time) -> dict:
    """按搜索词采一份 v1 摘要。每个词：搜索第 1 页 → 留前 NOTES_PER_SEED 篇 → 赞最多的 COMMENT_NOTES_PER_SEED 篇
    各拉一页热评。先 TikHub、没通换 SocialDataX（`keys` 里配了的才用；熔断见文件头）。发送次数由 budget 管（两家合起来，
    用完就停）；每一家都熔断了也立刻停。已经采到的照交。从不抛：一个请求出错只少那一份。"""
    keys = _keys(keys)
    chain = _Chain(vendor_chain(keys))
    stop = {"budget": False}
    queries: list = []
    notes: list = []

    def _call(purpose: str, arguments: dict) -> Any:
        """发一个请求，回 providers 解好的结果；没拿到能用的回答回 None。搜索一直发到拿到回答或者这一家熔断
        （丢一个搜索就丢一整个词）；一页热评没回答就算了，除非这一下让这一家熔断了：那就换下一家再发一次。"""
        persist = purpose == providers.SEARCH
        while not stop["budget"]:
            vendor = chain.current()
            if vendor is None:                              # 每一家都熔断了：一个请求也不再发
                return None
            try:
                out = send(vendor, keys[vendor], "xhs", purpose, arguments, timeout=REQUEST_TIMEOUT,
                           max_attempts=2, reserve_attempt=budget.reserve)
            except Exception:                               # noqa: BLE001 —— 一个请求出错只少那一份
                out = None
            result = getattr(out, "result", None)
            if getattr(out, "budget_blocked", False):       # 这一单的次数用完了：不算哪家没通
                stop["budget"] = True
                return result if isinstance(result, Ok) else None
            if _answered(result):
                chain.answered(vendor, isinstance(result, Ok))
                return result
            if chain.missed(vendor) or persist:
                continue
            return None
        return None

    for seed in seeds:
        # sort 两家都认（SocialDataX 的搜索一定要带；page 它不认，第 1 页本来就是默认）
        found = _notes_of(_call(providers.SEARCH, {"keyword": seed, "page": 1, "sort": "default"}))
        hot = sorted((n for n in found if n["has_comments"]), key=lambda n: n["likes"], reverse=True)
        hot_ids = {n["note_id"] for n in hot[:COMMENT_NOTES_PER_SEED]}
        kept = 0
        for n in found:
            comments = (_comments_of(_call(COMMENTS, {"note_id": n["note_id"]}))
                        if n["note_id"] in hot_ids else [])
            if n["title"] or comments:                      # 没标题又没热评的（SocialDataX 那一页）什么也不带
                notes.append({"q": seed, "title": n["title"], "text": "", "likes": n["likes"], "comments": comments})
                kept += 1
        queries.append({"q": seed, "notes": kept})
    # 每个词轮着取，最多 NOTES_MAX 篇（词多的时候每个词都留一些）
    by_seed: dict = {}
    for n in notes:
        by_seed.setdefault(n["q"], []).append(n)
    mixed: list = []
    while len(mixed) < NOTES_MAX and any(by_seed.values()):
        for q in list(by_seed):
            if by_seed[q] and len(mixed) < NOTES_MAX:
                mixed.append(by_seed[q].pop(0))
    stamp = datetime.fromtimestamp(clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"v": 1, "source": "xhs", "collected_at": stamp, "queries": queries, "notes": mixed,
            "via": list(chain.via), "down": chain.down}


def outcome_words(*, notes: int, vendors: Any, via: Any, down: Any) -> str:
    """接在页面上「采了几篇、发了几次请求、约多少钱」后面的那半句：TikHub 没通换了 SocialDataX、采到一半每一家都没通、
    只配了 SocialDataX。平常（TikHub 采的）回空串。一篇没采到的那一句不在这里（见 nothing_words，单独一行）。

    `vendors` 是这一单配了钥匙的那几家（按顺序），`via` / `down` 见 collect。只往后换、不回头，所以排在前面的那家
    没出现在 `via` 里、后面那家出现了，就是前面那家熔断了。"""
    vendors, via, down = list(vendors or ()), list(via or ()), list(down or ())
    if down:
        return CUT_SHORT.format(who=_who(down), names="、".join(label(v) for v in down)) if notes else ""
    if not vendors:
        return ""
    first = vendors[0]
    later = [v for v in via if v != first]
    if later:
        words = SWITCHED_MIDWAY if first in via else SWITCHED
        return words.format(dead=label(first), alive=label(later[0]))
    if first != VENDORS[0] and first in via:
        return ONLY_VIA.format(alive=label(first))
    return ""


def nothing_words(down: Any) -> str:
    """一篇没采到时那一句：每一家都没通 → 说是哪几家；接口是通的 → 词太偏。"""
    down = list(down or ())
    if down:
        return ALL_DOWN.format(who=_who(down), names="、".join(label(v) for v in down))
    return NOTHING_FOUND


def _who(down: list) -> str:
    return "两家接口都" if len(down) > 1 else "接口"


# ---------- 面板那一栏 ----------


@dataclass(frozen=True)
class Job:
    pack: str
    state: str                       # collecting / sent / failed
    by: str
    at: float
    seeds: int = 0
    notes: int = 0
    calls: int = 0
    yuan: float = 0.0
    message: str = ""
    vendors: tuple = ()              # 这一单配了钥匙的那几家（按顺序）
    via: tuple = ()                  # 真回答过的（见 collect）
    down: tuple = ()                 # 每一家都没通、半路停了的时候是哪几家

    def outcome(self) -> str:
        """页面上接在花费后面的那半句（见 outcome_words）。"""
        return outcome_words(notes=self.notes, vendors=self.vendors, via=self.via, down=self.down)


def _spawn(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="knowledge-collect", daemon=True).start()


class Collector:
    """「自动起草」带搜索词的那一种：预留 → 后台采 → 交给写作台 → 结账。没有搜索词的单子不经过这里。

    `keys` 是 {供应商: 钥匙}（面板 config.api_keys 那一份，只认 TikHub、SocialDataX）。
    `submit(body)` 是交给写作台那一下（ops_knowledge.Knowledge._submit_draft，回 (HTTP 状态, 回包)）。"""

    def __init__(self, *, keys: Mapping[str, str], ledger: Optional[Ledger], send: Send = providers.send_with_retry,
                 spawn: Callable[[Callable[[], None]], None] = _spawn, clock: Callable[[], float] = time.time,
                 log: Callable[[str], None] = print):
        self.keys = _keys(keys)
        self.vendors = tuple(vendor_chain(self.keys))
        self.ledger = ledger
        self.send = send
        self.spawn = spawn
        self.clock = clock
        self._log = log
        self._lock = threading.Lock()
        self._jobs: dict = {}

    def _visible(self, job: Optional[Job]) -> Optional[Job]:
        if job is None or (job.state != COLLECTING and self.clock() - job.at > JOB_MEMORY_SECONDS):
            return None
        return job

    def job_for(self, pack: str) -> Optional[Job]:
        """页面上「这个包」那一行：正在采的，或者几个小时内采完的（进程内，重新部署就清）。"""
        with self._lock:
            return self._visible(self._jobs.get(pack))

    def busy(self) -> Optional[Job]:
        with self._lock:
            return next((j for j in self._jobs.values() if j.state == COLLECTING), None)

    def refusal(self) -> Optional[tuple[int, str]]:
        """开采之前就知道采不了的（两家钥匙都没配、没账本、额度设成 0、正在采别的）→（HTTP 状态, 一句话）；能采回 None。
        不预留。"""
        if not self.vendors:
            return 400, NO_KEY
        if self.ledger is None:
            return 400, NO_LEDGER
        if self.ledger.cap <= 0:
            return 400, CAP_OFF
        running = self.busy()
        if running is not None:
            return 409, BUSY.format(pack=running.pack)
        return None

    def start(self, body: dict, submit: Callable[[dict], tuple]) -> tuple[int, dict]:
        """body 是收拾好的单子（action=draft，带 seeds）。预留成了就起后台线程、回 202；采不了回 4xx / 503 和一句话。"""
        seeds = list(body.get("seeds") or [])
        said = self.refusal()
        if said is not None:
            return said[0], {"error": said[1]}
        assert self.ledger is not None
        calls = worst_calls(len(seeds))
        held = round(calls * held_price(list(self.vendors)), 4)
        pack = body.get("pack") or ""
        job = Job(pack=pack, state=COLLECTING, by=body.get("editor") or "", at=self.clock(), seeds=len(seeds),
                  vendors=self.vendors)
        with self._lock:                                    # 先占位再记账：两个人同时点，后一个直接 409、不预留
            running = next((j for j in self._jobs.values() if j.state == COLLECTING), None)
            if running is not None:
                return 409, {"error": BUSY.format(pack=running.pack)}
            self._jobs[pack] = job
        try:
            ok, used = self.ledger.reserve(held)
        except Exception as exc:                            # noqa: BLE001
            self._log(f"[运营面板] 自动起草 · 记账失败（{type(exc).__name__}），不采")
            self._drop(job)
            return 503, {"error": NO_LEDGER}
        if not ok:
            self._drop(job)
            return 400, {"error": CAPPED.format(spent=used, cap=self.ledger.cap)}
        self.spawn(lambda: self._run(job, body, submit, held, calls))
        return 202, {"ok": True, "message": STARTED.format(n=len(seeds)), "collecting": True}

    def _drop(self, job: Job) -> None:
        with self._lock:
            if self._jobs.get(job.pack) is job:
                del self._jobs[job.pack]

    def _run(self, job: Job, body: dict, submit: Callable[[dict], tuple], held: float, calls: int) -> None:
        budget = _Budget(calls)
        final = job
        try:
            material = collect(list(body.get("seeds") or []), keys=self.keys, budget=budget, send=self.send,
                               clock=self.clock)
            n = len(material["notes"])
            got = replace(job, notes=n, via=tuple(material["via"]), down=tuple(material["down"]))
            sent = dict(body, material=material if n else None)
            status, reply = submit(sent)
            if 200 <= status < 300:
                msg = str(reply.get("message") or "排上了") if n else nothing_words(material["down"])
                final = replace(got, state=SENT, message=msg)
            else:
                final = replace(got, state=FAILED, message=str(reply.get("error") or "写作台没收"))
        except Exception as exc:                            # noqa: BLE001 —— 后台线程，出错只记类名
            self._log(f"[运营面板] 自动起草 · 采小红书出错（{type(exc).__name__}）")
            final = replace(job, state=FAILED, message="采小红书出错了：过一会儿再下一单")
        finally:
            final = replace(final, calls=budget.sent, yuan=budget.spent(), at=self.clock())
            try:
                if self.ledger is not None:
                    self.ledger.settle(held, budget.spent())
            except Exception as exc:                        # noqa: BLE001 —— 结不了账：预留的那笔留在账上（多记不少记）
                self._log(f"[运营面板] 自动起草 · 结账失败（{type(exc).__name__}），预留的 ¥{held:.2f} 留在账上")
            with self._lock:
                self._jobs[job.pack] = final
            via = "→".join(final.via) or "没有一家回答"
            down = f" · 都没通：{'、'.join(final.down)}" if final.down else ""
            self._log(f"[运营面板] 自动起草 · 包 {job.pack} 采完：{final.state} · {job.seeds} 个词 · "
                      f"{final.notes} 篇 · {final.calls} 次请求 · ¥{final.yuan:.2f} · {via}{down}")


def build(keys: Mapping[str, str], store: Optional[Callable[[], Any]], *, env: Optional[dict] = None,
          log: Callable[[str], None] = print) -> Collector:
    """面板起来时建一个。`keys` 是 {供应商: 钥匙}（面板 config.api_keys 那一份：TikHub 先用，配了 SocialDataX 的
    TikHub 没通就换它）；`store` 是 () -> SettingsStore（没接登记表时 None：不采小红书，单子照下）。"""
    cap = cap_from_env(env)
    ledger = Ledger(store, cap) if store is not None else None
    return Collector(keys=keys, ledger=ledger, log=log)
