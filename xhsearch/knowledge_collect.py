"""运营面板「行业知识」页的「自动起草」（2026-12-18 续）：采小红书上大家在问什么，连同单子交给写作台。

owner 12-18：「一个知识包基础知识从哪里来？能不能直接从网络或者小红书进行一些搜索来奠基，总不能直接让运营一条条手填，
运营是核实以及补充」；「网页搜索用模型自带搜索，然后小红书用我们的 linkcheck 的实时端口」。

**分工**：面板（这里）在一个包下面收「要覆盖什么」、几个小红书搜索词、想要几条和名字；有搜索词就用 TikHub 采一份摘要
（每个词搜一页笔记，赞最多的几篇各拉一页热评），连同单子 `POST /ops/knowledge {action: draft}` 交给写作台。写作台只存单
（`autowriter.knowledge_draft_jobs`）；三省六部的 worker 认领去起草：摘要只当「大家在问什么、怎么说」的线索，事实用模型
自带的网页搜索逐题查权威出处，起草的一律是**待核**，团队在这一页核过才给写手。

**摘要的形状**只在写作台 `deskcore/knowledge_drafts.py` 定义一次（v1）::

    {"v": 1, "source": "xhs", "collected_at": "...",
     "queries": [{"q": "搜索词", "notes": 8}],
     "notes": [{"q": "搜索词", "title": "笔记标题", "text": "", "likes": 123, "comments": ["热评", "..."]}]}

不收作者、笔记号、链接、图片（只要「大家在问什么、怎么说」）。搜索结果这一页本来就不带正文（providers 的规矩：
作者、正文、图片一个字都不往外带），所以 `text` 空着，问题和说法主要看标题和热评。上限和写作台一样。

**钱**（和「搜索可见试跑」「日检」各记各的账）：

* 每月上限 `KNOWLEDGE_XHS_MONTHLY_CAP_YUAN`（元，北京时间自然月，默认 ¥50，最多 ¥1000；写 0 = 不采小红书，单子照下、
  只按「要覆盖什么」上网起草）。账本是「面板设置」里的一格 `knowledge.collect.spend`
  （`{"month": "2026-12", "yuan": 已花, "held": 正在采的那一单预留的, "runs": 采过几次}`）。
* **先记账再发**：一单开采之前按最坏情况（每个词 1 页搜索 + 3 页热评，加 4 次重试的余量）整笔预留，过了本月上限就不采；
  采完按实际发出的请求结账（失败的照样算钱，TikHub 小红书失败也收费），没用完的退回去。进程半路没了，预留的那笔留在账上
  （宁可多记，不少记）。读不到「面板设置」（没接登记表）就不采。
* 一个面板进程同一时刻只采一单（采一单大约 1～2 分钟，在后台线程里跑，不占着请求）。

**日志**只打包代号、条数、请求次数和金额；搜索词、标题、评论、名字一个字都不打。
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
from typing import Any, Callable, Optional

from . import providers
from .protocol import Ok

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
RETRY_SLACK = 4                    # 一单的请求次数上限在「每个词 1 + 3 次」之外多留几次给重试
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
NO_KEY = "面板没配小红书的接口钥匙：这次不采小红书。清空搜索词就只按「要覆盖什么」上网起草"
CAP_OFF = "采小红书这会儿关着（每月额度设成了 0）：清空搜索词就只按「要覆盖什么」上网起草"
STARTED = ("开始采小红书了：{n} 个词，每个词一页笔记、赞最多的几篇看热评，大约 1～2 分钟。采完自动交给写作台，"
           "过一会儿刷新这一页看")
NOTHING_FOUND = "小红书这次一篇都没采到（词太偏，或者接口不通），单子照样交了：只按「要覆盖什么」上网起草"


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
    """一单的请求次数闸门 + 实际花了多少（给 providers.send_with_retry 的 reserve_attempt 用）。"""

    def __init__(self, calls: int):
        self.left = int(calls)
        self.yuan = 0.0
        self.sent = 0

    def reserve(self, n: int, price: float):
        if self.left < n:
            return None
        self.left -= n
        return _Ticket(self, n, price)


class _Ticket:
    def __init__(self, budget: _Budget, n: int, price: float):
        self.budget, self.n, self.price = budget, n, price

    def commit(self, in_doubt: bool = False) -> None:
        self.budget.yuan += self.n * self.price
        self.budget.sent += self.n

    def release_free(self) -> None:
        self.budget.sent += self.n                 # 发出去了、确认没收钱：次数照算，钱不算

    def abort_unsent(self) -> None:
        self.budget.left += self.n


def worst_calls(seeds: int) -> int:
    return seeds * (1 + COMMENT_NOTES_PER_SEED) + RETRY_SLACK


# ---------- 采 ----------


def _notes_of(result: Any) -> list:
    if not isinstance(result, Ok) or not isinstance(result.data, dict):
        return []
    picked = []
    for n in result.data.get("notes") or []:
        if not isinstance(n, dict) or n.get("ad") or not isinstance(n.get("note_id"), str):
            continue
        detail = n.get("detail") if isinstance(n.get("detail"), dict) else {}
        title = clean_line(detail.get("title"), NOTE_TITLE_MAX)
        if not title:
            continue
        picked.append({"note_id": n["note_id"], "title": title, "likes": likes_of(detail.get("liked")),
                       "has_comments": likes_of(detail.get("comments")) > 0 or "comments" not in detail})
        if len(picked) >= NOTES_PER_SEED:
            break
    return picked


def _comments_of(result: Any) -> list:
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


def collect(seeds: list, *, api_key: str, budget: _Budget, send: Send = providers.send_with_retry,
            clock: Callable[[], float] = time.time) -> dict:
    """按搜索词采一份 v1 摘要。每个词：搜索第 1 页 → 留前 NOTES_PER_SEED 篇 → 赞最多的 COMMENT_NOTES_PER_SEED 篇
    各拉一页热评。请求次数由 budget 管（用完就停，已经采到的照交）。从不抛：一个请求出错只少那一份。"""
    queries: list = []
    notes: list = []

    def _call(purpose: str, arguments: dict) -> Any:
        try:
            out = send(providers.TIKHUB, api_key, "xhs", purpose, arguments, timeout=REQUEST_TIMEOUT,
                       max_attempts=2, reserve_attempt=budget.reserve)
            return out.result
        except Exception:                                   # noqa: BLE001 —— 一个请求出错只少那一份
            return None

    for seed in seeds:
        found = _notes_of(_call(providers.SEARCH, {"keyword": seed, "page": 1}))
        queries.append({"q": seed, "notes": len(found)})
        hot = sorted((n for n in found if n["has_comments"]), key=lambda n: n["likes"], reverse=True)
        hot_ids = {n["note_id"] for n in hot[:COMMENT_NOTES_PER_SEED]}
        for n in found:
            comments = (_comments_of(_call(COMMENTS, {"note_id": n["note_id"]}))
                        if n["note_id"] in hot_ids else [])
            notes.append({"q": seed, "title": n["title"], "text": "", "likes": n["likes"], "comments": comments})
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
    return {"v": 1, "source": "xhs", "collected_at": stamp, "queries": queries, "notes": mixed}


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


def _spawn(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="knowledge-collect", daemon=True).start()


class Collector:
    """「自动起草」带搜索词的那一种：预留 → 后台采 → 交给写作台 → 结账。没有搜索词的单子不经过这里。

    `submit(body)` 是交给写作台那一下（ops_knowledge.Knowledge._submit_draft，回 (HTTP 状态, 回包)）。"""

    def __init__(self, *, api_key: str, ledger: Optional[Ledger], send: Send = providers.send_with_retry,
                 spawn: Callable[[Callable[[], None]], None] = _spawn, clock: Callable[[], float] = time.time,
                 log: Callable[[str], None] = print):
        self.api_key = api_key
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
        """开采之前就知道采不了的（没钥匙、没账本、额度设成 0、正在采别的）→（HTTP 状态, 一句话）；能采回 None。不预留。"""
        if not self.api_key:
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
        tikhub = providers.get_provider(providers.TIKHUB)
        price = max(tikhub.yuan_per_call("xhs", p) for p in (providers.SEARCH, COMMENTS))
        calls = worst_calls(len(seeds))
        held = round(calls * price, 4)
        pack = body.get("pack") or ""
        job = Job(pack=pack, state=COLLECTING, by=body.get("editor") or "", at=self.clock(), seeds=len(seeds))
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
            material = collect(list(body.get("seeds") or []), api_key=self.api_key, budget=budget, send=self.send,
                               clock=self.clock)
            n = len(material["notes"])
            sent = dict(body, material=material if n else None)
            status, reply = submit(sent)
            if 200 <= status < 300:
                msg = str(reply.get("message") or "排上了") if n else NOTHING_FOUND
                final = replace(job, state=SENT, notes=n, message=msg)
            else:
                final = replace(job, state=FAILED, notes=n, message=str(reply.get("error") or "写作台没收"))
        except Exception as exc:                            # noqa: BLE001 —— 后台线程，出错只记类名
            self._log(f"[运营面板] 自动起草 · 采小红书出错（{type(exc).__name__}）")
            final = replace(job, state=FAILED, message="采小红书出错了：过一会儿再下一单")
        finally:
            final = replace(final, calls=budget.sent, yuan=round(budget.yuan, 4), at=self.clock())
            try:
                if self.ledger is not None:
                    self.ledger.settle(held, budget.yuan)
            except Exception as exc:                        # noqa: BLE001 —— 结不了账：预留的那笔留在账上（多记不少记）
                self._log(f"[运营面板] 自动起草 · 结账失败（{type(exc).__name__}），预留的 ¥{held:.2f} 留在账上")
            with self._lock:
                self._jobs[job.pack] = final
            self._log(f"[运营面板] 自动起草 · 包 {job.pack} 采完：{final.state} · {job.seeds} 个词 · "
                      f"{final.notes} 篇 · {final.calls} 次请求 · ¥{final.yuan:.2f}")


def build(api_key: str, store: Optional[Callable[[], Any]], *, env: Optional[dict] = None,
          log: Callable[[str], None] = print) -> Collector:
    """面板起来时建一个。`store` 是 () -> SettingsStore（没接登记表时 None：不采小红书，单子照下）。"""
    cap = cap_from_env(env)
    ledger = Ledger(store, cap) if store is not None else None
    return Collector(api_key=api_key or "", ledger=ledger, log=log)
