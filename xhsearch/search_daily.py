"""搜索可见 · 每日日检（2026-12 加，负责人 12-08 定的）。

每天一次：按每张开了「搜索检查」的表自己的「搜索关键词」（读词的规则就是 `visibility.parse_cell`），
查综合排序前 3 页，看这张表**发布 3–14 天**（北京时间日历日）、勾了「是否巡查」的帖子排在哪：
前 20、21–40、40 以后、只在付费位、没搜到、没查全。一张表最多查前 15 个词，多出来的不查、页面上说。
结果只在策略面板（`/strategy` 最下面那一块）上看。

## 什么时候跑：搭 sweep 的车，不改 Start Command

`cli.py sweep` 收尾时调 `run_day`（`cli._search_daily`）。没设每月上限（下面）= 关，一个请求都
不发、一格飞书都不读。设了：北京时间 11:00 以前直接走；11:00 以后，今天没查完就查，查完了的
那一天只读一格「今天查完没有」（`visibility.daily.mark`）就走。一次最多跑约 5 分钟
（`RUN_SECONDS`，到点不再起新请求，`cli` 那边另有一个 6 分半的硬闹钟兜底；闹钟响了连租约都
不放——放租约要写飞书，闹钟多半正是飞书卡住时响的），没查完的下一轮巡查接着查。
这一步出任何错都只打一行（只有类名和个数），**不改巡查的退出码和结果**。

## 钱：每月上限只有 owner 设，先记账再发

* 上限只有一个变量：`SEARCH_VISIBILITY_MONTHLY_CAP_YUAN`（元，北京时间的自然月）。
  没设、空着、0、看不懂 = 关。不加任何必填的变量。
* 账本是 `DailyState`：`visibility` 那套「先记账、存盘、再发；只有传输层明说没发出去才退；
  失败的照样算钱」一字不改，盘换成登记表 base 的「面板设置」（`trial.TrialStore`，前缀
  `visibility.daily.`）。再发一次会过本月上限就停，这个月剩下的日子都不查（把上限调高才接着查）。
  2026-12-09 起 TikHub 在 HTTP 400 的回答里写明不扣费的那一次只退钱、次数照算（`State.waive`）。
* 每个词一天最多 6 次请求（3 页 × 失败重试一次），按词记（账本里只有词的哈希）：一个词一直失败，
  也只花掉它自己的 6 次。一次运行最多 `REQUESTS_PER_RUN` 次。跑到一半过了北京时间零点，下一个请求
  之前就停：零点以后的请求不记在前一天、前一个月的账上。
* TikHub 搜索整段不通（2026-12-09 头一次真跑就是这样：每个词的第 1 页都回 HTTP 400，同一时间
  评论、详情那几个接口都好好的）：这一次发了请求、一页新的都没拿到、没拿到的页全是 400，就不算
  一遍，在「今天查完没有」那一格记上「一小时以后再来」（`OUTAGE_WAIT_SECONDS`）；那之前的巡查
  只读那一格就走。这一次 5 分钟用完了、发满了的也一样等（词多、一次跑不完的时候，不等的话前面几个词
  每 5 分钟又来一遍）。不然两次 400 就把一整天记成查完了，10 分钟花光一天。每个词一天 6 次照样管着：
  用满了就是「今天的请求次数用满了」，今天查完。只有一个词回 400、今天又已经拿到过页的不算不通
  （多半是 TikHub 不认这个词），照旧算一遍。
* **和面板「搜索可见试跑」各记各的账**：试跑还是它自己写死的上限（每本账 280 次 / ¥20），
  每月上限只管日检。日检开了以后试跑也保留（owner 12-13 定试跑接着修，见 D-217），两边分账：
  合在一本账里要两边共用一份租约、试跑每发一次多存一个键，在花钱的路上多加一处竞争，不值。
  试跑只有人亲手点才花钱。

## 两边同时跑不会花两份钱

同一个服务里 Railway 不会让两轮 cron 重叠，runlock 文件锁在日检期间也一直拿着。跨容器
（queue / sweep 分开的两个服务、本地对着生产跑、跑到一半重新部署）靠「面板设置」里的租约：
同一时刻只有一个日检能拿到；账本拿到租约之后才读，每次存之前对一遍清单（`Superseded`）。
拿到过的页按「day-日期 | 词 | 页」记，接着跑、接手跑都只补没拿到的页。

## 什么进日志、什么进面板

日志（cron 的输出是公开的）只有 K01 这样的编号、个数和金额：没有词、没有表名、没有笔记 ID、
没有链接。账本里词只存哈希。词的原文只在 `visibility.daily.result` 那一格（今天那一块；
往前 14 天只留计数），只给登录了的策略面板看；写它用 `write_text`（日志里不打值），
不用 `set_json`（会把整段值打进日志）。

## 每个词下排在前面的别人的帖（2026-12-11 加，不多发一个请求）

第 1 页本来就拉回来了，里面有别人帖子的标题和赞数。每个词留前 3 篇（`OTHERS_PER_WORD`）：
不是广告（和试跑 `_keep_top` 一个认法），也不是这一次读到的几张表里的帖（链接里认得出的笔记 ID，
加上对名次的那几篇）。留标题前 20 字（去掉换行、控制字符）、赞数（整数，认不出是 null）、链接。
拿到第 1 页时记进账本的 `top`（笔记 ID、标题前 20 字、赞数、打开要带的 token；换天 `roll` 清掉），
写结果时放进今天那一块每个词的 `others`；不是今天的那一块、往前 14 天都不留。一格装不下时先从
最后面的词砍起（那个词记成 null，页面上说装不下），计数一个都不砍（`fit`）。

全部可以离线测：发请求、睡觉、时钟、短链展开都是注入的。
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import threading
import time
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional

from . import balance as balance_mod
from . import panel_settings, providers, summary, transport, trial, visibility
from .rows import SORT_DEFAULT

ENV = "SEARCH_VISIBILITY_MONTHLY_CAP_YUAN"
# 每月上限最多能写多少：多敲一个 0（100 敲成 1000，或者 10000）不该悄悄放出十倍的钱。
CAP_MAX_YUAN = 5000.0
CAP_PROBLEM = (f"{ENV} 看不懂（要写一个正数，单位元，最多 {CAP_MAX_YUAN:.0f}），"
               "搜索可见日检没开")

KEY_PREFIX = "visibility.daily."       # 和试跑的 trial.search. 互不包含：租约的「包含」筛选不会串
KEY_RESULT = KEY_PREFIX + "result"
KEY_MARK = KEY_PREFIX + "mark"
NAME = "search-visibility-daily"

# 日子、月份、11 点、3–14 天都按北京时间算（固定 UTC+8），不跟面板的显示时区走。
BEIJING = timezone(timedelta(hours=8))
START_HOUR = 11
RUN_SECONDS = 300.0
# 离 5 分钟还剩这么多就不再起新的付费请求：一次请求最多等 20 秒、失败重试一次、
# 前后各存一次账本（每次几趟飞书）。
LAST_START_MARGIN = 60.0
REQUEST_TIMEOUT_SECONDS = 20.0
# cli 那边的硬闹钟：5 分钟收不了尾（某一趟飞书或 HTTP 卡住）也不能一直占着 cron 的容器
# ——占着的时候 Railway 跳过后面每一轮巡查。
HARD_STOP_SECONDS = RUN_SECONDS + 90.0
# 一次运行最多发几次（不管时间够不够）：一轮 cron 里日检最多花 120 × ¥0.072 ≈ ¥8.64。
REQUESTS_PER_RUN = 120

PAGES = 3
WORDS_PER_TABLE = visibility.MAX_KEYWORDS
WINDOW_DAYS = (3, 14)
CALLS_PER_WORD_PER_DAY = 6
USED_UP = f"今天的请求次数用满了（每个词一天最多 {CALLS_PER_WORD_PER_DAY} 次），没拿到的页今天不再补"
# 第一遍查完以后，同一天最多再来一遍，只补没拿到的页。
MAX_PASSES = 2
# 同一天连着这么多次「拿到租约、一个请求都没花成、也没查完」（飞书读不到、表读不到、
# 网络不通），今天就不再试：不然每 5 分钟读一遍全部的表，一直读到半夜。
MAX_MISSES = 6
# TikHub 搜索这会儿不通（这一次没拿到的页全回 HTTP 400、一页新的都没拿到）：隔这么久再试。
OUTAGE_WAIT_SECONDS = 3600.0
# 一天的「轮」不限词数：每张表前 15 个的限制在读表时就做了。
ROUND_WORDS = 10_000
HISTORY_DAYS = 14
FOUND_PER_TABLE = 30
MONTHS_KEPT = 6
FAILURES_KEPT = 300
# 租约座位：过期不到这么久还没放掉的，接手时才等那 40 秒；过期超过这么久的座位删掉。
SEAT_GRACE_SECONDS = 3600.0
STALE_HOURS = 36
# 策略面板上那一块：有人打开、离上次读超过 5 分钟时在后台重读那一格（读不到 1 分钟后再试）。
# 打开页面不等飞书：手里那一份是旧的、正在重读时，页面只说「正在重读」，不拿旧的那份报警。
FEED_CACHE_SECONDS = 300.0
FEED_RETRY_SECONDS = 60.0
# 词的原文在页面上留几天：之后那一份只显示 K01 这样的编号。
WORDS_SHOWN_DAYS = 2
# 每个词第 1 页里排在前面的别人的帖（见上面那一节）：留几篇、标题留几个字、结果里那个键。
OTHERS_PER_WORD = 3
OTHERS_TITLE_CHARS = 20
OTHERS = "others"
OTHERS_CUT = "others_cut"

LATER = "40以后"
BANDS = (visibility.FOUND_BANDS[0], visibility.FOUND_BANDS[1], LATER)
PAID = visibility.PAID
NOT_FOUND = visibility.NOT_FOUND
INCOMPLETE = visibility.INCOMPLETE
LABELS = (*BANDS, PAID, NOT_FOUND, INCOMPLETE)
WORDS_KEY, POSTS_KEY = "词", "帖子"


# ---------- 开没开、几点、哪几天 ----------


def monthly_cap(environ: Any) -> tuple[Optional[float], str]:
    """每月上限 →（元 或 None = 关, 看不懂时给人看的一句）。不抛错、不退出进程。"""
    raw = str(environ.get(ENV, "") or "").strip()
    if not raw:
        return None, ""
    try:
        value = float(raw)
    except ValueError:
        return None, CAP_PROBLEM
    if value == 0:
        return None, ""
    if not math.isfinite(value) or value < 0 or value > CAP_MAX_YUAN:
        return None, CAP_PROBLEM
    return value, ""


def _moment(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=BEIJING)


def beijing(ts: float) -> tuple[str, str, int]:
    """秒 →（北京时间的日子 YYYY-MM-DD, 月份 YYYY-MM, 几点）。"""
    moment = _moment(ts)
    return moment.strftime("%Y-%m-%d"), moment.strftime("%Y-%m"), moment.hour


def on_the_hour(ts: float) -> bool:
    """每个整点后的 5 分钟里（cron 每 5 分钟一轮，约一小时一次）：配置不对的那句话只在这时候说，
    不每 5 分钟刷一遍日志。"""
    return _moment(ts).minute < 5


def round_for(day: str) -> visibility.Round:
    """一天一「轮」。名字不在 visibility.ROUNDS 里：试跑那几轮的规矩（top、旧进度文件的兼容）管不到它。"""
    return visibility.Round(f"day-{day}", SORT_DEFAULT, PAGES, ROUND_WORDS, "每日搜索可见")


def in_window(day: str) -> Callable[[int], bool]:
    """发布时间（毫秒）是不是 `day` 往前 3–14 天（北京时间的日历日，含头含尾）。"""
    today = date.fromisoformat(day)
    low, high = WINDOW_DAYS

    def accept(publish_ms: int) -> bool:
        try:
            published = datetime.fromtimestamp(publish_ms / 1000, tz=BEIJING).date()
        except (OverflowError, OSError, ValueError, TypeError):
            return False
        return low <= (today - published).days <= high
    return accept


def _daily(text: str) -> str:
    """借来的 TrialStore / Lease 的话说的是「试跑」；进日检的日志和页面前换成「日检」。"""
    return str(text or "").replace("试跑", "日检")


# ---------- 账本 ----------


class DailyState(trial.StoredState):
    """日检的账本。形状是试跑那一份（`visibility.State`）再加几样：

        "month": 现在这本账是哪个月, "months": {往前几个月: {"calls", "yuan"}}（最多 6 个月）,
        "day": 现在是哪一天的, "day_calls": 今天记了几次, "passes": 今天查过几遍（有表没读到的那次不算）,
        "word_calls": {词的哈希: 今天这个词记了几次}（每个词一天最多 6 次就看它）,
        "day_free": 今天的请求里 TikHub 写明不扣费、没记钱的几次（算在 day_calls 里）,
        "done": 查完了的那一天（"" = 今天还没查完）, "capped": {"month", "cap", "at"}（本月上限到了）,
        "unpublished": 最近那一次的结果那一格还没写进去（每一次查之前记上、跟着账本存，写成了清掉；
                       查完了、本月上限到了、没查完都一样；有表这一次没读到的，写进去了也不清）

    `calls` / `yuan` 是**这个月的**。页只留今天的（`roll`），词的编号每天从 K01 重新排。
    `top`（试跑的账本里也有这一项）在日检里是 {词的哈希: {"at", "notes": [{"id", "title", "liked",
    "token"}]}}：今天第 1 页上排在前面的别人的帖，每个词最多 3 篇（`_keep_others`），换天清掉。
    """

    NAME = NAME

    _DAY_SPLIT_DEFAULTS = (
        ("day_reserved_calls", 0),
        ("day_reserved_yuan", 0.0),
        ("day_free_yuan", 0.0),
        ("day_unknown_calls", 0),
        ("day_unknown_yuan", 0.0),
        ("day_confirmed_calls", 0),
        ("day_confirmed_yuan", 0.0),
        ("month_kept_pages", 0),
    )

    def __init__(self, store: "trial.TrialStore"):
        super().__init__(store)
        self.data.update({
            "month": "", "months": {}, "day": "", "day_calls": 0, "passes": 0,
            "word_calls": {}, "done": "", "capped": {}, "unpublished": False,
            "day_free": 0,
            **dict(self._DAY_SPLIT_DEFAULTS),
        })
        self.cap_yuan = 0.0          # 这一次按多少的上限查（不存，每次从环境变量来）
        self.capped_now = ""         # 这一次撞上上限了（原因）
        self.word = ""               # 正在查的那个词的哈希（不存）：记账时记到它头上
        self.ours: set[str] = set()  # 这一次读到的表里我们的笔记 ID（不存）：第 1 页上留别人的帖时跳过

    def adopt(self, data: Any, where: str, remedy: str = "") -> None:
        has_day_split = False
        has_month_kept = False
        if isinstance(data, dict):
            has_day_split = any(k in data for k, _d in self._DAY_SPLIT_DEFAULTS if k != "month_kept_pages")
            has_month_kept = "month_kept_pages" in data
            # 这几项是后加的：之前存的账本没有它们，不能因此整本账读不了。
            data.setdefault("word_calls", {})
            data.setdefault("unpublished", False)
            data.setdefault("day_free", 0)
            for key, default in self._DAY_SPLIT_DEFAULTS:
                data.setdefault(key, default)
        super().adopt(data, where, remedy)
        if not has_month_kept:
            self.data["month_kept_pages"] = max(
                int(self.data.get("month_kept_pages") or 0),
                self.kept_pages_count(),
            )
        if not has_day_split and int(self.data.get("day_calls") or 0) > 0:
            day_calls = max(0, int(self.data.get("day_calls") or 0))
            day_free = min(day_calls, max(0, int(self.data.get("day_free") or 0)))
            day_unknown_calls = max(0, day_calls - day_free)
            self.data["day_unknown_calls"] = day_unknown_calls
            unit_price = trial.search_price()
            unit_minor = balance_mod.to_minor_amount(unit_price, is_charge=unit_price > 0)
            if day_free > 0:
                self.data["day_free_yuan"] = round(
                    balance_mod.from_minor_amount(day_free * unit_minor), 6
                )
            if day_unknown_calls > 0:
                month_calls = max(0, int(self.data.get("calls") or 0))
                month_yuan = max(0.0, float(self.data.get("yuan") or 0.0))
                if month_calls <= day_calls:
                    self.data["day_unknown_yuan"] = round(month_yuan, 6)
                else:
                    est_yuan = balance_mod.from_minor_amount(day_unknown_calls * unit_minor)
                    self.data["day_unknown_yuan"] = round(
                        min(month_yuan, est_yuan) if month_yuan > 0.0 else est_yuan, 6
                    )

    @property
    def day_calls(self) -> int:
        return int(self.data["day_calls"])

    def word_calls(self, digest: str) -> int:
        """今天这个词记了几次（失败的也算，没发出去退了的不算）。"""
        return int(self.data["word_calls"].get(digest) or 0)

    def blocked(self, price: float) -> str:
        """再发一次会不会过本月上限。试跑那个 280 次的总上限不管日检。"""
        if self.yuan + price > self.cap_yuan + 1e-9:
            self.capped_now = (f"本月上限到了：本月已经记了 ¥{self.yuan:.2f}，再发一次"
                               f"（¥{price:.3f}）会超过 ¥{self.cap_yuan:.2f}；这个月剩下的日子不再查")
            return self.capped_now
        return ""

    def charge(self, price: float) -> None:
        super().charge(price)
        self.data["day_calls"] = self.day_calls + 1
        self.data["day_reserved_calls"] = int(self.data.get("day_reserved_calls") or 0) + 1
        self.data["day_reserved_yuan"] = self._add_amount(self.data.get("day_reserved_yuan", 0.0), price)
        if self.word:
            self.data["word_calls"][self.word] = self.word_calls(self.word) + 1

    def refund(self, price: float) -> None:
        super().refund(price)
        self.data["day_calls"] = max(0, self.day_calls - 1)
        self.data["day_reserved_calls"] = max(0, int(self.data.get("day_reserved_calls") or 0) - 1)
        self.data["day_reserved_yuan"] = self._sub_amount(self.data.get("day_reserved_yuan", 0.0), price)
        if self.word:
            self.data["word_calls"][self.word] = max(0, self.word_calls(self.word) - 1)

    def waive(self, price: float) -> None:
        """TikHub 写明这一次不扣费：只退钱。今天的次数、这个词的次数都不退（6 次的上限照样管着）。"""
        super().waive(price)
        self.data["day_free"] = int(self.data["day_free"]) + 1
        self.data["day_reserved_calls"] = max(0, int(self.data.get("day_reserved_calls") or 0) - 1)
        self.data["day_reserved_yuan"] = self._sub_amount(self.data.get("day_reserved_yuan", 0.0), price)
        self.data["day_free_yuan"] = self._add_amount(self.data.get("day_free_yuan", 0.0), price)

    def settle_confirmed(self, price: float) -> None:
        super().settle_confirmed(price)
        self.data["day_reserved_calls"] = max(0, int(self.data.get("day_reserved_calls") or 0) - 1)
        self.data["day_reserved_yuan"] = self._sub_amount(self.data.get("day_reserved_yuan", 0.0), price)
        self.data["day_confirmed_calls"] = int(self.data.get("day_confirmed_calls") or 0) + 1
        self.data["day_confirmed_yuan"] = self._add_amount(self.data.get("day_confirmed_yuan", 0.0), price)

    def settle_unknown(self, price: float) -> None:
        super().settle_unknown(price)
        self.data["day_reserved_calls"] = max(0, int(self.data.get("day_reserved_calls") or 0) - 1)
        self.data["day_reserved_yuan"] = self._sub_amount(self.data.get("day_reserved_yuan", 0.0), price)
        self.data["day_unknown_calls"] = int(self.data.get("day_unknown_calls") or 0) + 1
        self.data["day_unknown_yuan"] = self._add_amount(self.data.get("day_unknown_yuan", 0.0), price)

    def keep_page(self, round_name: str, digest: str, page: int, data: dict[str, Any],
                  at: float, **kwargs: Any) -> dict:
        """留下一页（规矩和试跑一样）；第 1 页顺带留排在前面的别人的帖（`_keep_others`）。
        只在拿到页的那一刻做，不多发请求。"""
        existed = self.page_key(round_name, digest, page) in self.data["pages"]
        record = super().keep_page(round_name, digest, page, data, at, **kwargs)
        if not existed and not visibility.unreadable(record):
            self.data["month_kept_pages"] = int(self.data.get("month_kept_pages") or 0) + 1
        if page == 1:
            self._keep_others(digest, data, at)
        return record

    def _keep_others(self, digest: str, data: dict[str, Any], at: float) -> None:
        """这个词今天的第 1 页：从上往下，不是广告、也不是我们表里的帖，留前 `OTHERS_PER_WORD` 篇，
        记进 `top`（换天 `roll` 清掉）。广告的认法和试跑的 `_keep_top` 一样：解析那一步标了 `ad` 的
        不算，同一篇只算一次。只留给人看的几样：笔记 ID、标题前 20 字、赞数、打开要带的 token。"""
        kept: list[dict[str, Any]] = []
        seen: set[str] = set()
        for note in data.get("notes") or []:
            if not isinstance(note, dict):
                continue
            note_id = str(note.get("note_id") or "").lower()
            if note.get("ad") or not note_id or note_id in seen:
                continue
            seen.add(note_id)
            if note_id in self.ours:
                continue
            detail = note.get("detail") if isinstance(note.get("detail"), dict) else {}
            entry: dict[str, Any] = {"id": note_id}
            title = short_title(detail.get("title"))
            if title:
                entry["title"] = title
            liked = likes(detail.get("liked"))
            if liked is not None:
                entry["liked"] = liked
            if detail.get("token"):
                entry["token"] = str(detail["token"])
            kept.append(entry)
            if len(kept) >= OTHERS_PER_WORD:
                break
        self.data["top"][digest] = {"at": int(at), "notes": kept}

    def register(self, words: list[str]) -> str:
        """今天的词编号（K01…）。不设总数：每张表 15 个的限制读表时就做了，钱由每月上限管。"""
        for word in words:
            digest = visibility.keyword_hash(word)
            if digest not in self.data["keywords"]:
                self.data["keywords"][digest] = len(self.data["keywords"]) + 1
        return ""

    def day_cost_ledger(self, *, round_name: str = "") -> dict[str, Any]:
        """当天搜索可见日检分类账（CNY，不含词原文、笔记 ID 或任何凭据）。"""
        return balance_mod.build_spend_ledger(
            attempts=self.day_calls,
            reserved=self.data.get("day_reserved_yuan", 0.0),
            reserved_calls=int(self.data.get("day_reserved_calls") or 0),
            explicit_free=int(self.data.get("day_free") or 0),
            explicit_free_amount=self.data.get("day_free_yuan", 0.0),
            unknown_pending=self.data.get("day_unknown_yuan", 0.0),
            unknown_pending_calls=int(self.data.get("day_unknown_calls") or 0),
            confirmed_spend=self.data.get("day_confirmed_yuan", 0.0),
            confirmed_calls=int(self.data.get("day_confirmed_calls") or 0),
            kept_items=self.kept_pages_count(round_name),
            currency=balance_mod.CURRENCY_CNY,
            service="linkcheck.search_daily",
            provider=self.data.get("search_provider", providers.TIKHUB),
        ).to_dict()

    def month_cost_ledger(self) -> dict[str, Any]:
        """当月累计搜索可见日检分类账（CNY，跨天保留有效入库页总数）。"""
        kept = max(self.kept_pages_count(), int(self.data.get("month_kept_pages") or 0))
        return self.cost_ledger(kept_items=kept, service="linkcheck.search_daily")

    def roll(self, day: str, month: str) -> str:
        """换月、换天。空串 = 好了；否则是不查的原因（钟往回走了）。只往前滚：

        钟慢了（容器的钟不对、本地对着生产跑）还按「换了一个月」处理的话，这个月的账会被归档、
        清零，钟对了再清一次——一个月的上限放出去两遍。所以比账本里记的早，就一个请求都不发。
        """
        data = self.data
        if (data["month"] and month < data["month"]) or (data["day"] and day < data["day"]):
            return (f"这台机器的钟比账本里记的还早（账本记到 {data['day'] or data['month']}，"
                    f"现在算出来是 {day}）：账本不动、一个请求都不发；钟对了下一轮自己接着查")
        if month != data["month"]:
            if data["month"]:
                months = dict(data["months"])
                months[data["month"]] = {
                    "calls": self.calls,
                    "yuan": round(self.yuan, 6),
                    "ledger": self.month_cost_ledger(),
                }
                data["months"] = dict(sorted(months.items())[-MONTHS_KEPT:])
            data.update(
                month=month,
                calls=0,
                yuan=0.0,
                capped={},
                reserved_calls=0,
                reserved_yuan=0.0,
                free_calls=0,
                free_yuan=0.0,
                unknown_calls=0,
                unknown_yuan=0.0,
                confirmed_calls=0,
                confirmed_yuan=0.0,
                month_kept_pages=0,
            )
        if day != data["day"]:
            name = round_for(day).name
            data["pages"] = {k: v for k, v in data["pages"].items() if k.startswith(name + "|")}
            data["rounds"] = {k: v for k, v in data["rounds"].items() if k == name}
            data["failures"] = [f for f in data["failures"]
                                if isinstance(f, dict) and f.get("round") == name]
            data.update(
                day=day,
                day_calls=0,
                day_free=0,
                day_reserved_calls=0,
                day_reserved_yuan=0.0,
                day_free_yuan=0.0,
                day_unknown_calls=0,
                day_unknown_yuan=0.0,
                day_confirmed_calls=0,
                day_confirmed_yuan=0.0,
                passes=0,
                word_calls={},
                keywords={},
                top={},
            )
        data["failures"] = data["failures"][-FAILURES_KEPT:]
        return ""


class _DailyLease(trial.Lease):
    """日检租约：每次发请求前的 `check()` 在同一趟筛选读中顺带核验 `manifest` 版本，
    避免紧接着的预扣存盘再为同一刻的 `manifest` 重复读一次飞书。"""

    def check(self) -> str:
        if self._released:
            return "租约已经放掉了，不发请求"
        if self.lost:
            return self.lost
        now = self.store._clock()
        try:
            claims, manifest_text = self.store._read_governance()
            mine = claims.get(self.store._lease_key)
            others = [c for c in claims.values()
                      if c.get("owner") != self.owner and trial._live(c, now)]
            if (mine is None or mine.get("owner") != self.owner or mine.get("released")
                    or any(c.get("confirmed") for c in others)):
                self.lost = self.LOST_TAKEN
            elif not trial._live(mine, now):
                self.lost = self.LOST_EXPIRED
            elif float(mine.get("until") or 0) - now < trial.LEASE_SECONDS / 2:
                self._write(now, confirmed=True)
                now = self.store._clock()
                claims2, manifest_text = self.store._read_governance()
                if any(c.get("owner") != self.owner and trial._live(c, now)
                       for c in claims2.values()):
                    self.lost = self.LOST_TAKEN
            if not self.lost:
                self.store._record_verified_manifest(trial._manifest_mark(manifest_text))
        except Exception as exc:                                # noqa: BLE001
            return f"看不了试跑的租约（{type(exc).__name__}），说不准有没有别人在跑，不发请求"
        return self.lost


class DailySplitState(DailyState):
    """将高频小额预扣/进度账头与按词编号双槽分片的原始页面明细分离持久化的日检账本。

    不跳、不延后任何一次 `save()`：预扣在发请求前立即落表，拿到页面与费用结算后也立即落表，
    崩溃、硬闹钟或租约中途到期均不会丢已拿到的页或重复扣费。
    """

    def __init__(self, store: "trial.TrialStore"):
        super().__init__(store)
        self._page_slots: dict[str, dict[str, Any]] = {}
        self._landed_id_slots: dict[str, str] = {}
        self._dirty_words: set[str] = set()
        self._index_sig: tuple[Any, ...] = ()
        self._loaded_rows: bool = False

    def drop_later(self, round_name: str, digest: str) -> int:
        self._dirty_words.add(digest)
        return super().drop_later(round_name, digest)

    def roll(self, day: str, month: str) -> str:
        old_day = self.data.get("day")
        res = super().roll(day, month)
        if not res and day != old_day:
            remaining = {
                k.split("|")[1]
                for k in self.data["pages"]
                if len(k.split("|")) == 3
            } | set(self.data.get("top") or {})
            self._page_slots = {k: v for k, v in self._page_slots.items() if k in remaining}
            self._dirty_words = set(remaining)
        return res

    def keep_page(self, round_name: str, digest: str, page: int, data: dict[str, Any],
                  at: float, **kwargs: Any) -> dict:
        record = super().keep_page(round_name, digest, page, data, at, **kwargs)
        self._dirty_words.add(digest)
        return record


class DailySplitStore(trial.TrialStore):
    """日检专用设置表存储：
    1. 小额预扣/页计数/分类账头随 `manifest.head` 原子提交，预扣存盘不重写任何大页面分片；
    2. 原始页面明细按当日词位编号独立存于 `state.pg.<id>.{a|b}` 双槽（行数有界，且跨天绝不覆盖
       当前已落表清单仍在引用的槽位），每次拿页只写当前脏词分片；
    3. `_DailyLease.check` 单趟筛选同时拉回 `lease.*` 与 `manifest`，完整保留先记账后发送、
       拿页即落盘、`Superseded` 版本护栏与崩溃恢复零双扣。
    """

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._verified_manifest_mark: Optional[tuple[int, str]] = None

    def _record_verified_manifest(self, mark: tuple[int, str]) -> None:
        self._verified_manifest_mark = mark

    def _consume_verified_manifest(self) -> Optional[tuple[int, str]]:
        mark = self._verified_manifest_mark
        self._verified_manifest_mark = None
        return mark

    def _page_shard_key(self, shard_id: str, slot: str) -> str:
        return f"{self._state_prefix}pg.{shard_id}.{slot}"

    def _read_governance(self) -> tuple[dict[str, dict[str, Any]], Optional[str]]:
        store = self.settings_store
        store_cls = type(store)
        inst_dict = getattr(store, "__dict__", {})
        has_custom_read = (
            (store_cls is not panel_settings.SettingsStore
             and ("read_one" in store_cls.__dict__ or "read_prefix" in store_cls.__dict__))
            or "read_one" in inst_dict
            or "read_prefix" in inst_dict
            or hasattr(getattr(store, "read_one", None), "assert_called")
            or hasattr(getattr(store, "read_prefix", None), "assert_called")
        )
        combined = getattr(store, "read_prefix_and_one", None)
        if not has_custom_read and callable(combined):
            raw_claims, manifest_text = combined(self.prefix + "lease.", self._manifest_key)
            claims: dict[str, dict[str, Any]] = {}
            for key, text in raw_claims.items():
                parsed = trial._parse_lease(text)
                if parsed is not None:
                    claims[key] = parsed
            return claims, manifest_text
        return self._claims(), store.read_one(self._manifest_key)

    def acquire(self, who: str, round_name: str = "") -> trial.Lease:
        owner = trial.secrets.token_hex(8)
        lease = _DailyLease(self, owner, who, round_name)
        wrote = False
        try:
            now = self._clock()
            claims = self._claims()
            live = [c for c in claims.values() if trial._live(c, now)]
            if live:
                raise trial.Busy(trial.describe_holder(live[0], now))
            lease.took_over = any(not c.get("released") and self._recent(c, now)
                                  for c in claims.values())
            lease._write(now)
            wrote = True
            self._sleep(trial.LEASE_SETTLE_SECONDS)
            now = self._clock()
            claims = self._claims()
            mine = claims.get(self._lease_key)
            rivals = [c for c in claims.values()
                      if c.get("owner") != owner and trial._live(c, now)]
            if mine is None or mine.get("owner") != owner or rivals:
                lease.release()
                raise trial.Busy("另一个试跑刚好同时起跑，这一边让开了；过几秒再点一次"
                                 + (f"（{trial.describe_holder(rivals[0], now)}）" if rivals else ""))
            lease._write(now, confirmed=True)
        except trial.Busy:
            raise
        except Exception as exc:                                # noqa: BLE001
            if wrote:
                lease.release()
            raise visibility.StateError(
                f"拿不到试跑的租约（{trial.STORE_NAME}，{type(exc).__name__}），不发付费请求") from exc
        return lease

    def load_state(self, lease: Optional[trial.Lease] = None) -> DailySplitState:
        self._verified_manifest_mark = None
        state = self._state_class(self)
        state.lease = lease
        try:
            texts, dupes = self.settings_store.read_texts(self.prefix)
        except Exception as exc:                                # noqa: BLE001
            raise visibility.StateError(
                f"读不到试跑的账本（{trial.STORE_NAME}，{type(exc).__name__}）。"
                "里面记着已经花了多少，读不到就不能发付费请求；过一会儿再试") from exc
        state._loaded_rows = getattr(self.settings_store, "_rows", None) is not None
        parts = {k: v for k, v in texts.items() if k.startswith(self._state_prefix) and v}
        doubled = sorted(k for k in dupes
                         if k == self._manifest_key or k.startswith(self._state_prefix))
        if doubled:
            raise visibility.StateError(
                f"试跑的账本在{trial.STORE_NAME}里有重复的行（{'、'.join(doubled)}），"
                "说不清哪一行算数，不能用。截图发 owner")
        manifest_text = (texts.get(self._manifest_key) or "").strip()
        if not manifest_text:
            if parts:
                raise visibility.StateError(
                    f"试跑的账本只存了一半：{trial.STORE_NAME}里有账本的分段，却没有清单"
                    f"（{self._manifest_key}）。不能当成没花过钱重新开始。截图发 owner")
            return state
        try:
            manifest = json.loads(manifest_text)
            slot = manifest["slot"]
            count = manifest["chunks"]
            if (manifest.get("v") != trial.MANIFEST_VERSION or slot not in trial.SLOTS
                    or not isinstance(count, int) or not 1 <= count <= trial.MAX_CHUNKS):
                raise ValueError("清单的内容不对")
            if manifest.get("split") == 1:
                if count != 1:
                    raise ValueError("分片清单的索引段数不对")
                idx_piece = texts.get(trial.chunk_key(slot, 0, self._state_prefix))
                if idx_piece is None:
                    raise ValueError("清单说有的分段，表里没有")
                if len(idx_piece) != manifest.get("chars") or trial._digest(idx_piece) != manifest.get("sha"):
                    raise ValueError("分段和清单对不上")
                if not isinstance(json.loads(idx_piece), dict):
                    raise ValueError("索引分段不是对象")
                head = manifest.get("head")
                pages_map = manifest.get("pages_map")
                if not isinstance(head, dict) or not isinstance(pages_map, dict):
                    raise ValueError("分片清单缺少账头或页面映射")
                pages: dict[str, Any] = dict(head.get("_extra_pages") or {})
                top: dict[str, Any] = {}
                clean_slots: dict[str, dict[str, Any]] = {}
                seen_shard_ids: set[str] = set()
                for kw, meta in pages_map.items():
                    if not isinstance(kw, str) or not isinstance(meta, dict):
                        raise ValueError("页面映射条目损坏")
                    shard_id = meta.get("id")
                    if not isinstance(shard_id, str) or not shard_id or shard_id in seen_shard_ids:
                        raise ValueError("页面分片编号不对")
                    seen_shard_ids.add(shard_id)
                    pslot = meta.get("slot")
                    if pslot not in trial.SLOTS:
                        raise ValueError("页面分片槽位不对")
                    pkey = self._page_shard_key(shard_id, pslot)
                    shard_text = texts.get(pkey)
                    if shard_text is None:
                        raise ValueError("清单引用的页面分片不存在")
                    if len(shard_text) != meta.get("chars") or trial._digest(shard_text) != meta.get("sha"):
                        raise ValueError("页面分片校验和与清单不一致")
                    shard_obj = json.loads(shard_text)
                    if not isinstance(shard_obj, dict) or shard_obj.get("kw") != kw:
                        raise ValueError("页面分片归属词不匹配")
                    kw_pages = shard_obj.get("pages")
                    if not isinstance(kw_pages, dict):
                        raise ValueError("页面分片内容不是对象")
                    pages.update(kw_pages)
                    if shard_obj.get("top") is not None:
                        top[kw] = shard_obj["top"]
                    clean_slots[kw] = {
                        "id": shard_id,
                        "slot": pslot,
                        "chars": meta["chars"],
                        "sha": meta["sha"],
                    }
                data = copy.deepcopy(head)
                data.pop("_extra_pages", None)
                data["pages"] = pages
                data["top"] = top
            else:
                pieces = [texts.get(trial.chunk_key(slot, i, self._state_prefix)) for i in range(count)]
                if any(piece is None for piece in pieces):
                    raise ValueError("清单说有的分段，表里没有")
                text = "".join(pieces)
                if len(text) != manifest.get("chars") or trial._digest(text) != manifest.get("sha"):
                    raise ValueError("分段和清单对不上")
                data = json.loads(text)
                clean_slots = {}
        except (ValueError, KeyError, TypeError) as exc:
            raise visibility.StateError(
                f"试跑的账本读不懂（{trial.STORE_NAME}：{exc}）——存了一半，或者被人改过。"
                "里面记着已经花了多少，不能当它不存在。截图发 owner") from exc
        state.adopt(data, trial.STORE_NAME)
        state._slot = slot
        state._generation = int(manifest.get("gen") or 0)
        state._save_id = str(manifest.get("id") or "")
        state._texts = dict(parts)
        state._page_slots = clean_slots
        state._landed_id_slots = {m["id"]: m["slot"] for m in clean_slots.values()}
        state._dirty_words = (
            {k.split("|")[1] for k in state.data["pages"] if len(k.split("|")) == 3}
            | set(state.data.get("top") or {})
        ) if not manifest.get("split") else set()
        state._index_sig = (
            state.data.get("day", ""),
            tuple(sorted((state.data.get("keywords") or {}).items())),
        ) if manifest.get("split") == 1 else ()
        return state

    def _assign_shard_ids(self, state: DailySplitState, active_digests: set[str]) -> dict[str, str]:
        assigned: dict[str, str] = {}
        used_ids: set[str] = set()
        for kw in sorted(active_digests):
            existing_id = (state._page_slots.get(kw) or {}).get("id")
            if isinstance(existing_id, str) and existing_id and existing_id not in used_ids:
                assigned[kw] = existing_id
                used_ids.add(existing_id)
        for kw in sorted(active_digests - set(assigned)):
            num = state.number(kw)
            if isinstance(num, int) and num > 0:
                cand = f"{num:02d}"
                if cand not in used_ids:
                    assigned[kw] = cand
                    used_ids.add(cand)
                    continue
            seq = 1
            while f"{seq:02d}" in used_ids:
                seq += 1
            cand = f"{seq:02d}"
            assigned[kw] = cand
            used_ids.add(cand)
        return assigned

    def save_state(self, state: DailySplitState) -> None:
        if state.lease is not None and state.lease.lost:
            self._verified_manifest_mark = None
            state.superseded = True
            raise trial.Superseded(f"{state.lease.lost}；账本也不再写")
        verified = self._consume_verified_manifest()
        if verified is not None:
            current = verified
        else:
            try:
                current = trial._manifest_mark(self.settings_store.read_one(self._manifest_key))
            except Exception as exc:                            # noqa: BLE001
                raise visibility.StateError(
                    f"{trial.STORE_NAME}读不到（{type(exc).__name__}），没有存") from exc
        if current != (state._generation, state._save_id):
            state.superseded = True
            raise trial.Superseded(
                "账本在这一边读它之后被别处改过了（另一个试跑接手了？），这一边不再写")

        pages_by_kw: dict[str, dict[str, Any]] = {}
        extra_pages: dict[str, Any] = {}
        for pkey, pval in (state.data.get("pages") or {}).items():
            parts = pkey.split("|")
            if len(parts) == 3 and parts[1]:
                pages_by_kw.setdefault(parts[1], {})[pkey] = pval
            else:
                extra_pages[pkey] = pval
        top_map = state.data.get("top") or {}
        active_digests = set(pages_by_kw) | set(top_map)
        shard_ids = self._assign_shard_ids(state, active_digests)
        next_pages_map = {k: dict(v) for k, v in state._page_slots.items() if k in active_digests}
        dirty_to_write = (state._dirty_words & active_digests) | (active_digests - set(next_pages_map))

        idx_sig = (
            state.data.get("day", ""),
            tuple(sorted((state.data.get("keywords") or {}).items())),
        )
        need_idx_write = (not state._slot) or (idx_sig != state._index_sig)
        if need_idx_write:
            slot = trial.SLOTS[1] if state._slot == trial.SLOTS[0] else trial.SLOTS[0]
            idx_text = trial.encode_state({
                "trial": state.data.get("trial", state.NAME),
                "day": state.data.get("day", ""),
                "keywords": state.data.get("keywords", {}),
            })
        else:
            slot = state._slot
            idx_key_existing = trial.chunk_key(slot, 0, self._state_prefix)
            idx_text = state._texts.get(idx_key_existing) or trial.encode_state({
                "trial": state.data.get("trial", state.NAME),
                "day": state.data.get("day", ""),
                "keywords": state.data.get("keywords", {}),
            })

        head = {k: v for k, v in state.data.items() if k not in ("pages", "top")}
        if extra_pages:
            head["_extra_pages"] = extra_pages

        can_skip_reload = state._loaded_rows and getattr(self.settings_store, "_rows", None) is not None
        written: list[str] = []
        failure: Optional[Exception] = None
        manifest: Optional[dict[str, Any]] = None
        try:
            for kw in sorted(dirty_to_write):
                shard_id = shard_ids[kw]
                landed_slot = state._landed_id_slots.get(shard_id)
                pslot = trial.SLOTS[1] if landed_slot == trial.SLOTS[0] else trial.SLOTS[0]
                shard_text = trial.encode_state({
                    "kw": kw,
                    "pages": pages_by_kw.get(kw, {}),
                    "top": top_map.get(kw),
                })
                skey = self._page_shard_key(shard_id, pslot)
                if state._texts.get(skey) != shard_text:
                    self.settings_store.write_text(
                        skey,
                        shard_text,
                        fresh=(skey not in state._texts and not can_skip_reload),
                    )
                    state._texts[skey] = shard_text
                    written.append(skey)
                next_pages_map[kw] = {
                    "id": shard_id,
                    "slot": pslot,
                    "chars": len(shard_text),
                    "sha": trial._digest(shard_text),
                }

            idx_key = trial.chunk_key(slot, 0, self._state_prefix)
            if need_idx_write and state._texts.get(idx_key) != idx_text:
                self.settings_store.write_text(
                    idx_key,
                    idx_text,
                    fresh=(idx_key not in state._texts and not can_skip_reload),
                )
                state._texts[idx_key] = idx_text
                written.append(idx_key)

            manifest = {
                "v": trial.MANIFEST_VERSION,
                "split": 1,
                "trial": state.NAME,
                "slot": slot,
                "chunks": 1,
                "chars": len(idx_text),
                "sha": trial._digest(idx_text),
                "gen": state._generation + 1,
                "id": trial.secrets.token_hex(8),
                "at": int(self._clock()),
                "head": head,
                "pages_map": next_pages_map,
            }
            manifest_json = json.dumps(manifest, ensure_ascii=False, separators=(",", ":"))
            if len(manifest_json) > panel_settings.CELL_MAX_CHARS:
                raise visibility.StateError(
                    f"试跑的账本清单有 {len(manifest_json)} 字，超过单格上限，没有存")
            self.settings_store.write_text(self._manifest_key, manifest_json, fresh=False)
        except visibility.StateError:
            raise
        except Exception as exc:                                # noqa: BLE001
            failure = exc

        landed = self._manifest_landed(manifest) if manifest is not None else False
        if failure is not None and landed is not True:
            if landed is False and not state._slot:
                for key in written:
                    try:
                        self.settings_store.write_text(key, "", fresh=False)
                        state._texts.pop(key, None)
                    except Exception:                           # noqa: BLE001
                        break
            raise visibility.StateError(
                f"{trial.STORE_NAME}写不进去（{type(failure).__name__}）") from failure
        if landed is False:
            state.superseded = True
            raise trial.Superseded(
                "刚存的账本马上被别处盖掉了（另一个试跑同时在存），这一边不再写、不发请求")
        assert manifest is not None
        state._slot = slot
        state._generation += 1
        state._save_id = manifest["id"]
        state._page_slots = next_pages_map
        state._landed_id_slots = {m["id"]: m["slot"] for m in next_pages_map.values()}
        state._dirty_words.difference_update(dirty_to_write)
        state._index_sig = idx_sig
        if landed is None:
            raise visibility.StateError(
                f"账本存完读不回来（{trial.STORE_NAME}），说不准有没有被别处盖掉，这一次不发")


def make_store(settings_store: Any, *, clock: Callable[[], float] = time.time,
               sleep: Callable[[float], None] = time.sleep) -> trial.TrialStore:
    return DailySplitStore(settings_store, clock=clock, sleep=sleep, log=lambda _m: None,
                           prefix=KEY_PREFIX, state_class=DailySplitState,
                           takeover_window=SEAT_GRACE_SECONDS)


def capped_for(capped: Any, month: str, cap: float) -> bool:
    """记下的「本月上限到了」还算不算：同一个月，而且上限没调高。"""
    if not isinstance(capped, dict) or capped.get("month") != month:
        return False
    try:
        return cap <= float(capped.get("cap") or 0) + 1e-9
    except (TypeError, ValueError):
        return False


# ---------- 对名次 ----------


@dataclass
class TableDay:
    """一张开了「搜索检查」的表今天读到的东西。"""

    label: str
    app_token: str = ""
    table_id: str = ""
    route: str = "base"
    column: str = trial.COLUMN_OK
    words_total: int = 0
    capped: int = 0                                   # 超过 15 个、今天没查的词
    words: list = field(default_factory=list)         # [(原词, 哈希)]，今天查的
    posts: list = field(default_factory=list)         # [visibility.Post]，发布 3–14 天、勾了巡查的
    sentence_cells: int = 0
    too_long: int = 0
    skipped: dict = field(default_factory=dict)
    # 这张表每一行链接里认得出的小红书笔记 ID（小写；不管发了几天、勾没勾巡查，短链不展开）：
    # 排在前面的别人的帖里跳过它们。
    note_ids: set = field(default_factory=set)


def our_notes(tables: list[TableDay]) -> set[str]:
    """这一次读到的表里我们的笔记 ID（小写）：每一行链接里认得出的，加上对名次的那几篇（短链展开过的）。
    「是不是我们的」和对名次一个认法：笔记 ID 一样就是。"""
    out: set[str] = set()
    for t in tables:
        out.update(str(n).lower() for n in t.note_ids)
        out.update(str(p.note_id).lower() for p in t.posts)
    return out


def short_title(value: Any) -> str:
    """别人帖子的标题 → 页面上那一小段：换行、控制字符换成空格，格式字符（零宽、改方向的）去掉，
    连着的空白并成一个，留前 `OTHERS_TITLE_CHARS` 个字。"""
    kept = []
    for ch in str(value or ""):
        kind = unicodedata.category(ch)
        if kind == "Cc":
            kept.append(" ")
        elif kind not in ("Cf", "Cs"):
            kept.append(ch)
    return " ".join("".join(kept).split())[:OTHERS_TITLE_CHARS].rstrip()


def likes(value: Any) -> Optional[int]:
    """对方给的点赞数 → 整数；「1.2万」「1.2w」「3千」「10万+」这种也认，认不出是 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    text = str(value or "").strip().lower().replace(",", "").rstrip("+").strip()
    scale = 1
    for unit, times in (("万", 10_000), ("w", 10_000), ("千", 1_000), ("k", 1_000)):
        if text.endswith(unit):
            text, scale = text[:-len(unit)].strip(), times
            break
    try:
        number = float(text)
    except ValueError:
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return int(round(number * scale))


def others_for(state: visibility.State, digest: str, ours: set[str]) -> Optional[list[dict]]:
    """一个词今天第 1 页上排在前面的别人的帖 → [{"title", "liked", "url"}]（最多 3 篇）；
    今天第 1 页还没拿到（没查成）是 None。账本里留的时候已经跳过了我们的帖，这里按这一次读到的表再跳一遍。"""
    entry = (state.data.get("top") or {}).get(digest)
    if not isinstance(entry, dict) or not isinstance(entry.get("notes"), list):
        return None
    out = []
    for note in entry["notes"]:
        if not isinstance(note, dict):
            continue
        note_id = str(note.get("id") or "").lower()
        if not note_id or note_id in ours:
            continue
        liked = note.get("liked")
        out.append({"title": short_title(note.get("title")),
                    "liked": liked if isinstance(liked, int) and not isinstance(liked, bool) else None,
                    "url": visibility.note_url(note_id, str(note.get("token") or ""))})
        if len(out) >= OTHERS_PER_WORD:
            break
    return out


def band(rank: int) -> str:
    if rank <= 20:
        return BANDS[0]
    return BANDS[1] if rank <= 40 else LATER


def post_result(listings: dict, digests: list[str], note_id: str) -> tuple[str, Optional[int]]:
    """一篇帖子今天的结论 →（标签, 最好的名次或 None）。**纯函数。**

    名次只在自然结果里数。哪个词下面搜到都算，取名次最好的那个；都没搜到时，有词没查全
    （缺页、一页都没拿到，或者第 1 页没给翻页的值、后面的页翻不了）就是「没查全」，否则只在
    付费位出现过是「付费位」，再否则「没搜到」。
    和试跑的报告（`visibility.build_report`）一个先后。帖子都发了 3 天以上，没有「查之后才发」。
    """
    ranks = [found.rank(note_id) for found in (listings.get(d) for d in digests)
             if found is not None and found.pages]
    ranks = [r for r in ranks if r is not None]
    if ranks:
        best = min(ranks)
        return band(best), best
    if any(d not in listings or not listings[d].pages or not listings[d].complete for d in digests):
        return INCOMPLETE, None
    if any(note_id in listings[d].paid for d in digests):
        return PAID, None
    return NOT_FOUND, None


def _k(state: visibility.State, digest: str) -> str:
    number = state.number(digest)
    return f"K{number:02d}" if number is not None else ""


def summarize(state: visibility.State, round_: visibility.Round,
              tables: list[TableDay]) -> list[dict[str, Any]]:
    """账本里今天的页 + 今天读到的表 → 每张表一块（页面和日志都从这里出）。**纯函数。**
    每个词今天第 1 页拿到了的，多一个 `others`（排在前面的别人的帖，见 `others_for`）。"""
    digests = {d for t in tables for _w, d in t.words}
    listings = {d: visibility.listing(round_, d, state) for d in digests}
    ours_all = our_notes(tables)
    others = {d: others_for(state, d, ours_all) for d in digests}
    out = []
    for t in tables:
        mine = [d for _w, d in t.words]
        counts = {WORDS_KEY: len(mine), POSTS_KEY: len(t.posts), **{label: 0 for label in LABELS}}
        ours = {d: 0 for d in mine}
        found = []
        for post in t.posts:
            label, rank = post_result(listings, mine, post.note_id)
            counts[label] += 1
            hits = sorted((listings[d].rank(post.note_id), state.number(d) or 0, d) for d in mine
                          if listings[d].rank(post.note_id) is not None)
            for _r, _n, digest in hits:
                ours[digest] += 1
            if rank is not None:
                found.append({"k": _k(state, hits[0][2]), "rank": rank, "note_id": post.note_id,
                              "url": post.url, "record_id": post.record_id})
        found.sort(key=lambda f: (f["rank"], f["note_id"]))
        entry = {
            "label": t.label, "app_token": t.app_token, "table_id": t.table_id, "route": t.route,
            "column": t.column, "words_total": t.words_total, "capped": t.capped,
            "counts": counts,
            "words": [{"k": _k(state, d), "word": w, "pages": listings[d].pages,
                       "complete": listings[d].complete, "ended": listings[d].ended,
                       "ours": ours[d],
                       **({"first_only": True} if listings[d].first_only else {}),
                       **({OTHERS: others[d]} if others[d] is not None else {})}
                      for w, d in t.words],
            "found": found[:FOUND_PER_TABLE],
            "skipped": dict(sorted(t.skipped.items())),
            "sentence_cells": t.sentence_cells, "too_long": t.too_long}
        if len(found) > FOUND_PER_TABLE:
            entry["found_cut"] = True
        out.append(entry)
    return out


def merge_result(previous: Optional[dict], today: dict, month: dict, *, cap: float,
                 price: float, now: float) -> dict:
    """今天这一块 + 上一份结果的历史 → 要存的那一份。历史只留计数（没有词、没有帖子），
    最新的在前，最多 14 天。这一次没读到的表不进历史：进了就是一行全 0，像是真查过、什么都没有。
    排在前面的别人的帖（`others`）只留今天的：补写前一天的那一块时拿掉。"""
    if today.get("day") != beijing(now)[0]:
        today = _without_others(today)
    history = []
    if isinstance(previous, dict) and isinstance(previous.get("history"), list):
        history = [h for h in previous["history"]
                   if isinstance(h, dict) and h.get("day") != today["day"]]
    entry = {"day": today["day"], "done": bool(today.get("done")),
             "tables": {f"{t['app_token']}|{t['table_id']}": {"label": t["label"], **t["counts"]}
                        for t in today["tables"] if t.get("column") != trial.UNREADABLE}}
    history = sorted([entry, *history], key=lambda h: str(h.get("day")), reverse=True)
    return {"v": 1, "at": int(now), "cap": cap, "price": round(price, 4), "month": month,
            "today": today, "history": history[:HISTORY_DAYS]}


def _without_others(today: dict) -> dict:
    """今天那一块的一份拷贝，每个词都不带 `others`。"""
    today = copy.deepcopy(today)
    for t in today.get("tables") or []:
        for word in (t.get("words") or []) if isinstance(t, dict) else []:
            if isinstance(word, dict):
                word.pop(OTHERS, None)
    return today


def _dumped(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def fit(result: dict, limit: int = panel_settings.CELL_MAX_CHARS) -> str:
    """要存的那一份 → 一格装得下的文字。装不下先砍排在前面的别人的帖：从最后面的词往前，一个词
    一个词地换成 null（页面上说装不下）；都砍了还装不下，连 null 也拿掉（今天那一块记一个
    `others_cut`），再按原来的顺序砍：每张表搜到的帖子砍一半（记 `found_cut`）、词的原文
    （只留 K01）、最老的历史。本月的数和今天的计数不砍。"""
    result = copy.deepcopy(result)
    tables = result["today"]["tables"]

    def dump() -> str:
        return _dumped(result)
    text = dump()
    sliced = [w for t in tables for w in t.get("words") or [] if isinstance(w, dict) and OTHERS in w]
    if len(text) > limit and sliced:
        words = [w for w in sliced if isinstance(w[OTHERS], list) and w[OTHERS]]
        # 紧凑写法下整份的长度就是各段之和：换掉一个词的那一段，整份就短这么多，不用每砍一个重写一遍。
        over = len(text) - limit
        while over > 0 and words:
            word = words.pop()
            over -= len(_dumped(word[OTHERS])) - len(_dumped(None))
            word[OTHERS] = None
        text = dump()
        if len(text) > limit:
            result["today"] = _without_others(result["today"])
            result["today"][OTHERS_CUT] = True     # 页面上说「装不下」，不说「今天没查成」
            tables = result["today"]["tables"]
            text = dump()
    while len(text) > limit and any(t.get("found") for t in tables):
        for t in tables:
            if t.get("found"):
                t["found"] = t["found"][:len(t["found"]) // 2]
                t["found_cut"] = True
        text = dump()
    if len(text) > limit:
        for t in tables:
            for word in t.get("words") or []:
                word.pop("word", None)
        text = dump()
    while len(text) > limit and result["history"]:
        result["history"].pop()
        text = dump()
    if len(text) > limit:
        for t in tables:
            t["words"] = []
        text = dump()
    return text


def _totals(today: dict) -> dict[str, int]:
    totals = {POSTS_KEY: 0, **{label: 0 for label in LABELS}}
    for t in today.get("tables") or []:
        for key in totals:
            totals[key] += int((t.get("counts") or {}).get(key) or 0)
    return totals


def incomplete_search(today: dict) -> bool:
    """done 只表示停止调度。读回的结果可能因为飞书格子上限丢了词明细。"""
    for table in today.get("tables") or []:
        if not isinstance(table, dict):
            continue
        counts = table.get("counts") or {}
        if isinstance(counts, dict) and counts.get(INCOMPLETE):
            return True
        if any(isinstance(w, dict) and w.get("complete") is False for w in table.get("words") or []):
            return True
    return today.get("note") == USED_UP


def count_line(today: dict, month: dict, run: dict, *, cap: float) -> str:
    """cron 日志里那一行。**只有个数和金额**：没有表名、词、笔记 ID、链接。**纯函数。**"""
    totals = _totals(today)
    unknown_yuan = float(run.get("unknown_pending") or 0.0)
    confirmed_yuan = float(run.get("confirmed_spend") or 0.0)
    pending_note = (
        f"（实扣 ¥{confirmed_yuan:.2f}，待核 ¥{unknown_yuan:.2f}）"
        if unknown_yuan > 0
        else ""
    )
    line = (f"🔎 搜索可见日检 {today['day'][5:]}：{len(today['tables'])} 张表、"
            f"{today.get('words', 0)} 个词、发布 3–14 天的帖子 {totals[POSTS_KEY]} 篇 → "
            f"前20 {totals[BANDS[0]]} · 21–40 {totals[BANDS[1]]} · 40以后 {totals[LATER]} · "
            f"只在付费位 {totals[PAID]} · 没搜到 {totals[NOT_FOUND]} · 没查全 {totals[INCOMPLETE]}；"
            f"这一次发了 {run.get('requests', 0)} 次请求 ≈ ¥{run.get('yuan', 0.0):.2f}"
            + (f"（TikHub 写明不扣费的 {run['free']} 次没记钱）" if run.get("free") else "")
            + pending_note
            + f"，本月 ¥{float(month.get('yuan') or 0):.2f} / ¥{cap:g}")
    if today.get("provider") == providers.SOCIALDATAX:
        line += "（SocialDataX）"
    capped_words = [int(t.get("capped") or 0) for t in today["tables"] if t.get("capped")]
    if capped_words:
        line += (f"；有 {len(capped_words)} 张表写的词超过 {WORDS_PER_TABLE} 个，"
                 f"多出来的 {sum(capped_words)} 个没查")
    unread = sum(1 for t in today["tables"] if t.get("column") == trial.UNREADABLE)
    if unread:
        line += f"；有 {unread} 张表这一次没读到，下一轮再读"
    if month.get("capped"):
        line += "；本月上限到了，这个月剩下的日子不再查"
    elif today.get("done") and incomplete_search(today):
        line += "；今天已停止查询，搜索结果不完整"
        if today.get("note") == USED_UP:
            line += f"；{USED_UP}"
        if run.get("http400"):
            line += f"；这一次有 {int(run['http400'])} 页回 400"
    elif today.get("done"):
        line += "；今天的查完了"
    elif run.get("outage"):                   # 5 分钟用完了、发满了的也是这一句：要等一小时，不是下一轮
        line += (f"；TikHub 搜索这会儿不通（没拿到的 {int(run.get('http400') or 0)} 页都回 400），"
                 "这一次不算一遍，一小时后再试")
    elif run.get("why"):
        line += f"；还没查完（{run['why']}）"
    elif run.get("stopped"):
        line += f"；还没查完（{run['stopped']}）"
    else:
        line += "；还没查完，下一轮巡查接着查"
    if run.get("gave_up"):
        line += f"；今天连着 {MAX_MISSES} 次没进展，今天不再试，明天 11:00 以后重来"
    return line


def reconcile_day_balance(
    result_or_today: dict,
    *,
    balance_delta_usd: Optional[float] = None,
    balance_before_usd: Optional[float] = None,
    balance_after_usd: Optional[float] = None,
    usd_to_cny: Optional[float] = None,
    peer_ledgers: Iterable[Any] = (),
    shared_account: bool = True,
) -> dict[str, Any]:
    """将日检当天（或整份日检结果）的费用分类账与共享供应商账户（USD）余额差对账，账户差额只计一次，零密钥且零原始余额。"""
    block = (
        result_or_today.get("today")
        if isinstance(result_or_today, dict) and isinstance(result_or_today.get("today"), dict)
        else result_or_today
    )
    if not isinstance(block, dict):
        raise TypeError("expected daily result or today mapping")
    ledger = block.get("ledger")
    if (block.get("provider", providers.TIKHUB) != providers.TIKHUB
            or (isinstance(ledger, dict) and ledger.get("provider", providers.TIKHUB) != providers.TIKHUB)):
        raise ValueError("仅支持 TikHub 美元账户对账")
    if not isinstance(ledger, dict):
        requests_today = max(0, int(block.get("requests_today") or 0))
        free_today = min(requests_today, max(0, int(block.get("free_today") or 0)))
        yuan_today = max(0.0, float(block.get("yuan_today") or 0.0))
        ledger = balance_mod.build_spend_ledger(
            attempts=requests_today,
            reserved=0.0,
            explicit_free=free_today,
            unknown_pending=yuan_today,
            unknown_pending_calls=max(0, requests_today - free_today),
            confirmed_spend=0.0,
            kept_items=0,
            currency=balance_mod.CURRENCY_CNY,
            service="linkcheck.search_daily",
            provider=providers.TIKHUB,
        ).to_dict()
    rate = providers.usd_to_cny() if usd_to_cny is None else float(usd_to_cny)
    return balance_mod.reconcile_shared_balance(
        balance_delta=balance_delta_usd,
        balance_before=balance_before_usd,
        balance_after=balance_after_usd,
        local_ledger=ledger,
        peer_ledgers=peer_ledgers,
        account_currency=balance_mod.CURRENCY_USD,
        usd_to_cny=rate,
        shared_account=shared_account,
        provider=providers.TIKHUB,
        window_start=int(block["started_at"]) if isinstance(block.get("started_at"), int) else None,
        window_end=int(block["finished_at"]) if isinstance(block.get("finished_at"), int) else None,
    )


# ---------- 跑一次 ----------


@dataclass
class Outcome:
    """这一次做了什么：off / early / no_tables / no_store / no_key / done / capped / gave_up /
    outage_wait / busy / ledger_error / lost / ran。

    `outage_wait`：上一次 TikHub 搜索不通（`OUTAGE_WAIT_SECONDS`），还没到再试的时候：只读了
    「今天查完没有」那一格，没读表、没拿租约、没发请求。"""

    status: str
    requests: int = 0
    yuan: float = 0.0
    line: str = ""
    ledger: dict[str, Any] = field(default_factory=dict)


class _OutOfTime(Exception):
    """读表、展开短链就用完了这一次的 5 分钟。"""


def _parse(text: Optional[str]) -> dict:
    try:
        value = json.loads(text) if text and text.strip() else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _write_mark(settings_store: Any, day: str, *, done: bool, capped: Any, misses: int,
                now: float, unpublished: Any = False, hold: float = 0.0) -> None:
    """「今天查完没有」：只是一份缓存（算数的是账本里的），写不进去不要紧。
    `unpublished`：结果那一格还没写进去——这时候不走「查完了」「本月上限到了」的快路。
    `hold`：TikHub 搜索这会儿不通，这一刻（秒）以前不再来（0 = 没有）。只管这一天：
    换了天就不看它。写不进去顶多早来一次，每个词一天 6 次照样管着。"""
    mark = {"v": 1, "day": day, "done": bool(done),
            "capped": ({"month": capped.get("month"), "cap": capped.get("cap")}
                       if isinstance(capped, dict) and capped.get("month") else {}),
            "unpublished": bool(unpublished), "misses": int(misses), "at": int(now),
            "hold": int(hold) if hold else 0}
    try:
        settings_store.write_text(KEY_MARK, json.dumps(mark, separators=(",", ":")))
    except Exception:                                           # noqa: BLE001
        pass


def _hold(mark: dict, at: float) -> float:
    """那一格里记的「这一刻以前不再来」→ 秒；没有、看不懂、已经过了、或者比一小时以后还远
    （钟往回走了、被人手改过）都是 0：最多只让这一天晚来一小时。"""
    try:
        hold = float(mark.get("hold") or 0)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(hold) or not at < hold <= at + OUTAGE_WAIT_SECONDS:
        return 0.0
    return hold


def run_day(*, cap: float, settings_store: Any, tables: Optional[list], settings: Any,
            api_key: str, search_provider: str = providers.TIKHUB, now: Callable[[], float] = time.time,
            monotonic: Callable[[], float] = time.monotonic,
            send: Optional[visibility.Send] = None,
            sleep: Optional[Callable[[float], None]] = None,
            resolver: Optional[Callable[[], Callable[[str], Optional[str]]]] = None,
            stop: Callable[[], bool] = lambda: False,
            log: Callable[[str], None] = print) -> Outcome:
    """sweep 收尾时跑一次日检（闸门的先后见 docs/面板.md 二·七「搜索可见（每天一次）」）。

    `tables`：[(项目名, 飞书表)]，开了「搜索检查」、正在巡查的表；None = 这一轮没读到登记表
    （cli 退回了环境变量里的表清单），这一次不查。调用方已经确认 `cap` 不是 None。
    """
    deadline = monotonic() + RUN_SECONDS
    at = now()
    day, month, hour = beijing(at)
    if hour < START_HOUR:
        return Outcome("early")                 # 只看钟：一格飞书都不读
    hourly = on_the_hour(at)
    if tables is None:
        if hourly:
            log("⚠ 搜索可见日检：这一轮没读到登记表，不知道哪几张表开了「搜索检查」，"
                "这一次不查（不花钱），下一轮再看")
        return Outcome("no_tables")
    if settings_store is None:
        if hourly:
            log(f"⚠ 设了 {ENV}，但没配 FEISHU_REGISTRY：搜索可见日检没地方记账，不查")
        return Outcome("no_store")
    if search_provider not in (providers.TIKHUB, providers.SOCIALDATAX):
        log("⚠ 日检搜索渠道配置无效，本轮不查")
        return Outcome("no_key")
    if not api_key:
        if hourly and search_provider == providers.SOCIALDATAX:
            log("⚠ 日检缺少 SocialDataX 密钥，本轮不查")
        elif hourly:
            log(f"⚠ 设了 {ENV}，日检走 TikHub（SEARCH_DAILY_PROVIDER 留空或是 tikhub），"
                "但没配 TIKHUB_API_KEY：搜索可见日检不查")
        return Outcome("no_key")
    try:
        mark = _parse(settings_store.read_one(KEY_MARK))
    except Exception as exc:                                    # noqa: BLE001
        log(f"⚠ 搜索可见日检：读不到「今天查完没有」（{type(exc).__name__}），这一次不查，下一轮再看")
        return Outcome("ledger_error")
    today_mark = mark.get("day") == day
    # 上一次的结果没写进去：不走下面两条快路，进去先补写（不发请求）。没查完的那一天本来就不走快路。
    pending = bool(mark.get("unpublished"))
    if today_mark and mark.get("done") and not pending:
        return Outcome("done")
    if capped_for(mark.get("capped"), month, cap) and not pending:
        if hourly:
            # 页面上红字说「本月上限到了」；cron 日志里也大约每小时说一句，两边对得上。
            log("⏸ 搜索可见日检：本月上限到了，这个月剩下的日子不再查（把上限调高，下一轮巡查起接着查）")
        return Outcome("capped")
    misses = int(mark.get("misses") or 0) if today_mark else 0
    if misses >= MAX_MISSES:
        return Outcome("gave_up")
    # 上一次 TikHub 搜索不通（没拿到的页全回 400）：一小时以内不读表、不拿租约、不发请求。
    # 结果那一格没写进去的也等着：没查完的那一天下一次查的时候照常写。
    hold = _hold(mark, at) if today_mark else 0.0
    if hold:
        if hourly:
            log(f"⏸ 搜索可见日检：TikHub 搜索这会儿不通（回 400），{_moment(hold):%H:%M}（北京时间）"
                f"以后再试；每个词今天最多 {CALLS_PER_WORD_PER_DAY} 次")
        return Outcome("outage_wait")
    store = make_store(settings_store, clock=now, sleep=sleep or time.sleep)
    round_ = round_for(day)
    try:
        lease = store.acquire("日检", round_.name)
    except trial.Busy:
        log("⏭ 搜索可见日检：另一个日检正在跑，这一次跳过（不花钱）")
        return Outcome("busy")
    except visibility.StateError as exc:
        log(f"⚠ 搜索可见日检：{_daily(str(exc))}")
        _write_mark(settings_store, day, done=False, capped=mark.get("capped"),
                    misses=misses + 1, now=now(), unpublished=pending)
        return Outcome("ledger_error")
    run = _DayRun(cap=cap, settings_store=settings_store, store=store, lease=lease,
                  round_=round_, day=day, month=month, deadline=deadline, misses=misses,
                  mark=mark, tables=tables, settings=settings, api_key=api_key, now=now, search_provider=search_provider,
                  monotonic=monotonic, send=send, sleep=sleep, resolver=resolver, stop=stop,
                  log=log)
    # 不用 finally：cli 的硬闹钟（`_DailyOverrun`，BaseException）响了就直接走，不放租约。
    # 放租约要写飞书（读一遍「面板设置」再写，每一趟最多 3 次 × 30 秒），闹钟多半正是飞书
    # 卡住时响的——在这儿等，「6 分半」就不硬了。没放掉的座位 LEASE_SECONDS 后过期，
    # 下一轮巡查等 TAKEOVER_GRACE_SECONDS 再接手，拿到过的页照样不再花钱。
    try:
        outcome = run.go()
    except Exception:
        lease.release()
        raise
    lease.release()
    return outcome


@dataclass
class _DayRun:
    """拿着租约的那一段。拆成一个类只是为了不把一个函数写成三百行。"""

    cap: float
    settings_store: Any
    store: trial.TrialStore
    lease: trial.Lease
    round_: visibility.Round
    day: str
    month: str
    deadline: float
    misses: int
    mark: dict
    tables: list
    settings: Any
    api_key: str
    search_provider: str
    now: Callable[[], float]
    monotonic: Callable[[], float]
    send: Optional[visibility.Send]
    sleep: Optional[Callable[[float], None]]
    resolver: Optional[Callable[[], Callable[[str], Optional[str]]]]
    stop: Callable[[], bool]
    log: Callable[[str], None]

    def _missed(self, capped: Any = None, unpublished: Any = None) -> Outcome:
        """一个请求都没花成、也没查完：记一次「没进展」。"""
        _write_mark(self.settings_store, self.day, done=False,
                    capped=capped if capped is not None else self.mark.get("capped"),
                    misses=self.misses + 1, now=self.now(),
                    unpublished=(unpublished if unpublished is not None
                                 else self.mark.get("unpublished")))
        if self.misses + 1 >= MAX_MISSES:
            self.log(f"⚠ 搜索可见日检：今天连着 {MAX_MISSES} 次没进展，今天不再试，明天 11:00 以后重来")
        return Outcome("ledger_error")

    def go(self) -> Outcome:
        if self.lease.took_over:
            # 上一个日检没有正常收尾、而且是一小时以内的事：等它可能还在路上的那一次存进账本。
            self.store.wait_out_previous(self.lease)
        self.store.prune_seats(SEAT_GRACE_SECONDS)
        try:
            state = self.store.load_state(self.lease)
        except visibility.StateError as exc:
            self.log(f"⚠ 搜索可见日检：{_daily(str(exc))}")
            return self._missed()
        state.cap_yuan = self.cap
        past = state.data["day"]
        if state.data["unpublished"] and "" < past < self.day:
            # 换了天，前一天最后那一次的结果还没写进去（查完了、撞上本月上限、没查完都一样）：换天
            # （`roll`）会把那一天的页、次数清掉、把那个月归档，所以先按那一天、那个月补写（不发
            # 请求），写成了再换天。
            missed = self._republish(state, replace(self, day=past, month=state.data["month"],
                                                    round_=round_for(past)))
            if missed is not None:
                return missed
        problem = state.roll(self.day, self.month)
        if problem:
            self.log(f"⚠ 搜索可见日检：{problem}")
            return self._missed()
        previous = state.data.get("search_provider", providers.TIKHUB)
        scope = hashlib.sha256(self.api_key.encode()).hexdigest()[:20] if self.search_provider == providers.SOCIALDATAX else ""
        changed = previous != self.search_provider or state.data.get("cursor_scope", "") != scope
        if past == self.day and changed and (state.day_calls or state.data["pages"]):
            self.log("⚠ 今日已有其他渠道的搜索记录，暂停续查，次日再换渠道")
            return Outcome("provider_changed")
        state.data["cursor_scope"] = scope
        state.data["search_provider"] = self.search_provider
        month_source = state.data.get("month_provider", providers.TIKHUB)
        state.data["month_provider"] = (self.search_provider if not state.calls or month_source == self.search_provider
                                        else "mixed")
        done_today = state.data["done"] == self.day
        capped = capped_for(state.data["capped"], self.month, self.cap)
        if (done_today or capped) and state.data["unpublished"]:
            # 查完了 / 撞上本月上限的那一次，结果那一格没写进去：先补写（不发请求）再走快路，
            # 不然策略面板这一天（这个月）既看不到结果、也看不到「本月上限到了」。
            missed = self._republish(state)
            if missed is not None:
                return missed
        if done_today:
            # 账本说今天查完了（「今天查完没有」那一格没写上、或者被人删了）：补上那一格就走。
            _write_mark(self.settings_store, self.day, done=True, capped=state.data["capped"],
                        misses=0, now=self.now(), unpublished=state.data["unpublished"])
            return Outcome("done")
        if capped:
            _write_mark(self.settings_store, self.day, done=False, capped=state.data["capped"],
                        misses=self.misses, now=self.now(), unpublished=state.data["unpublished"])
            return Outcome("capped")
        # 走到这儿还记着「本月上限到了」= owner 把上限调高了：那一条不再算，下一次存账本时清掉。
        state.data["capped"] = {}
        try:
            days = self._read()
        except _OutOfTime:
            self.log("⏸ 搜索可见日检：读表、展开短链就用完了这一次的 5 分钟，一个请求没发；下一轮接着来")
            return self._missed(state.data["capped"], state.data["unpublished"])
        return self._search(state, days)

    def _republish(self, state: DailyState, past: Optional[_DayRun] = None) -> Optional[Outcome]:
        """补写上一次没写进去的结果：读表（免费）、拿账本里今天的页对名次、写那一格。**不发请求。**
        写成了返回 None（当天的接着走查完了 / 本月上限到了的路，前一天的接着换天）；没写成算一次
        没进展，下一轮再补。

        `past`：那一次是前一天的（账本还没换天），按那一天、那个月来。没写成照样记在今天的
        「没进展」上：账本不换天，今天一个请求都不发。"""
        run = past or self
        try:
            days = run._read()
        except _OutOfTime:
            self.log("⏸ 搜索可见日检：读表就用完了这一次的 5 分钟，上一次没写进去的结果下一轮再补")
            return self._missed(state.data["capped"], True)
        if any(t.column == trial.UNREADABLE for t in days) \
                and (state.data["done"] == self.day if past is None else self.misses < 2):
            # 查完了的那一天有表这一次没读到：写进去就是一块「这张表没读到、下一轮再读」，可写完
            # 以后走「查完了」的快路，再也不会重读。和 `_search` 一样不拿它当查完了的结果写。
            # 前一天的只多等两轮（`misses` 是今天的，从 0 起）：一时读不到的，等一等那张表那一天
            # 付了钱的页就写得进去；一直读不到的，一直等就把以后每一天都卡住。两轮以后读到的
            # 照写，读不到的那张表标「没读到」。
            self.log("⏸ 搜索可见日检：有表这一次没读到，上一次没写进去的结果下一轮再补（不发请求）")
            return self._missed(state.data["capped"], True)
        ordered, selection = run._words(state, days)
        price = providers.get_provider(state.data.get("search_provider", providers.TIKHUB)).yuan_per_call("xhs", providers.SEARCH)
        today = run._today(state, days, selection, state.data["done"] == run.day,
                           run._note(state, [d for _w, d in ordered]), price)
        if not self._publish(today, run._month(state), price):
            return self._missed(state.data["capped"], True)
        state.data["unpublished"] = False
        try:
            state.save()
        except visibility.StateError as exc:
            if state.superseded or self.lease.lost:
                self.log(f"⏹ 搜索可见日检：{_daily(str(exc))}")
                return Outcome("lost")
            # 结果写成了，只是账本里的记号没清掉：记号照实留着，下一轮再补写一遍（不花钱）、再存。
            # 不然「本月上限到了」的快路把它藏一整个月，下个月再按那时候的表把那一天重写一遍。
            # 当天的不算没进展；前一天的就不换天（换了天还记着，下面就把清零以后的新的一天
            # 当成那一份补写了），算今天一次没进展。
            state.data["unpublished"] = True
            if past is not None:
                return self._missed(state.data["capped"], True)
        self.log("📝 搜索可见日检：上一次没写进去的结果补写好了（没发请求）")
        return None

    # —— 读表（免费）——

    def _read(self) -> list[TableDay]:
        expand = (self.resolver or trial._default_resolver)()

        def resolve(url: str) -> Optional[str]:
            if self.monotonic() > self.deadline:
                raise _OutOfTime()
            self.lease.keepalive()
            return expand(url)

        def timed(pairs):
            for pair in pairs:
                if self.monotonic() > self.deadline:
                    raise _OutOfTime()
                self.lease.keepalive()
                yield pair

        accept = in_window(self.day)
        out = []
        for read in trial.read_tables(timed(self.tables), self.settings):
            entry = TableDay(label=read.label, app_token=read.app_token, table_id=read.table_id,
                             route=read.route, column=read.column)
            out.append(entry)
            if read.column != trial.COLUMN_OK:
                continue
            entry.note_ids = {str(row.parsed.content_id).lower() for row, _cell in read.pairs
                              if row.parsed.platform == "xhs" and row.parsed.content_id}
            entry.words_total = len(trial.table_words(read.pairs))
            # 词是整张表的（没勾巡查的行上写的词也算）；帖子只算勾了巡查的行（试跑不传，照旧每行都算）。
            info = visibility.intake([read.pairs], resolve=resolve, names=[trial.table_name(read)],
                                     max_words=WORDS_PER_TABLE, accept=accept, monitored_only=True)
            # 一篇发布 3–14 天、勾了巡查的帖子都没有的表，词一个都不查，「多出来几个没查」也就不说了。
            entry.capped = info.capped if info.keywords else 0
            entry.words = [(w, visibility.keyword_hash(w)) for w in info.keywords]
            entry.posts = list(info.posts)
            entry.sentence_cells, entry.too_long = info.sentence_cells, info.too_long
            entry.skipped = {k: v for k, v in info.skipped.items() if k != visibility.SKIP_NO_WORDS}
        return out

    # —— 查（花钱）——

    def _words(self, state: DailyState,
               days: list[TableDay]) -> tuple[list[tuple[str, str]], list[str]]:
        """今天查哪些词 →（[(原词, 哈希)]，按编号排好；这一轮定下来的哈希）。编号记进账本（还没存）。"""
        words: list[tuple[str, str]] = []
        seen: set[str] = set()
        for entry in days:                         # 两张表写了同一个词：查一次，两边各自去对
            for word, digest in entry.words:
                if digest not in seen:
                    seen.add(digest)
                    words.append((word, digest))
        state.register([w for w, _d in words])
        ordered = sorted(words, key=lambda pair: state.number(pair[1]) or 0)
        return ordered, visibility.select(self.round_, [d for _w, d in ordered], state)[0]

    def _note(self, state: DailyState, digests: list[str]) -> str:
        """有词今天的次数用满了、页还没拿全，别的词也没有今天还补得了的页：今天就到这儿。"""
        left = {d: visibility.plan(self.round_, [d], state)[0] for d in digests}
        full = {d for d, n in left.items() if n and state.word_calls(d) >= CALLS_PER_WORD_PER_DAY}
        if full and not any(n for d, n in left.items() if d not in full):
            return USED_UP
        return ""

    def _search(self, state: DailyState, days: list[TableDay]) -> Outcome:
        ordered, selection = self._words(state, days)
        try:
            state.save()                           # 换天、编号先存
        except visibility.StateError as exc:
            if state.superseded or self.lease.lost:
                self.log(f"⏹ 搜索可见日检：{_daily(str(exc))}")
                return Outcome("lost")
            self.log(f"⚠ 搜索可见日检：{_daily(str(exc))}")
            return self._missed(state.data["capped"], state.data["unpublished"])
        chosen = [(w, d) for w, d in ordered if d in selection]
        price = providers.get_provider(state.data.get("search_provider", providers.TIKHUB)).yuan_per_call("xhs", providers.SEARCH)
        fired = {"why": "", "kind": ""}
        start_calls = state.day_calls
        word_full = [False]
        midnight = "过了北京时间零点，这一边停下；新的一天 11:00 以后从头查"
        send = self.send or visibility._send_once

        def send_today(request: Any, timeout: float) -> transport.Response:
            # 账本的日子、月份是开跑时定的：零点以后发出去，就记到前一天、前一个月头上了。
            # guard 在记账、存盘之前问；存盘那几趟飞书走完才过零点的，真发之前在这儿拦下：
            # 「明说没发出去」，run_round 照常退账，再问 guard 就停。
            if beijing(self.now())[0] != self.day:
                fired.update(why=midnight, kind="midnight")
                return transport.Response(0, "", "过了北京时间零点，没发", not_sent=True)
            return send(request, timeout)

        def guard() -> str:
            why = kind = ""
            if self.stop():
                why, kind = "收到停止信号，这一边停下；下一轮巡查接着查", "stop"
            elif self.monotonic() > self.deadline - LAST_START_MARGIN:
                why, kind = "这一次的 5 分钟用完了，下一轮巡查接着查", "time"
            elif state.day_calls - start_calls >= REQUESTS_PER_RUN:
                why, kind = f"这一次最多发 {REQUESTS_PER_RUN} 次，发满了，下一轮巡查接着查", "per_run"
            elif beijing(self.now())[0] != self.day:
                why, kind = midnight, "midnight"     # 见 send_today
            elif state.word_calls(state.word) >= CALLS_PER_WORD_PER_DAY:
                word_full[0] = True                # 只停这个词，下一个词接着查
                return f"这个词今天的 {CALLS_PER_WORD_PER_DAY} 次用满了"
            else:
                lost = self.lease.check()
                if lost:
                    why, kind = _daily(lost), "lease"
            if why:
                fired.update(why=why, kind=kind)
            return why

        # 从这一次的第一个请求起，账本里就记着「结果还没写」（每次发之前存账本都带着它），写成了再清。
        # 没写成（飞书出错、硬闹钟响了、最后那一次存账本没存上）：查完了 / 本月上限到了的，下一轮
        # 先补写（不发请求）再走快路；没查完的，当天下一轮照常接着查、照常写，当天再没写成的，换了天
        # 先按那一天补写（`go`）——不然换天把这一天付了钱的页清掉，面板上就没有这一天。
        state.data["unpublished"] = True
        # 第 1 页上留排在前面的别人的帖时跳过我们的（`DailyState._keep_others`）。不发请求、不读表。
        state.ours = our_notes(days)
        # 一个词一个词地查，每个词一天最多 6 次（按词记在账本里，发之前记上）：一个词一直失败、
        # 每次接着跑又从它开始，也只花掉它自己的。两个词之间至少存两次账本（几趟飞书），
        # 比 run_round 自己的发请求间隔长。
        state.mark_round(self.round_.name, self.now(), selection)
        result = visibility.RunResult(self.round_.name, provider=self.search_provider)
        words_400 = 0                              # 这一次有页回 400 的词
        for word, digest in chosen:
            if state.word_calls(digest) >= CALLS_PER_WORD_PER_DAY:
                continue                           # 今天的次数用满了：没拿到的页今天不再补
            state.word, word_full[0] = digest, False
            part = visibility.run_round(
                self.round_, [(word, digest)], state, self.api_key, send=send_today,
                sleep=self.sleep, clock=self.now, log=self.log, timeout=REQUEST_TIMEOUT_SECONDS,
                guard=guard, search_provider=self.search_provider)
            for name in ("fetched", "reused", "failed", "requests", "free", "failed_400",
                         "no_session", "unknown_calls", "confirmed_calls"):
                setattr(result, name, getattr(result, name) + getattr(part, name))
            for amount_name in ("yuan", "free_yuan", "unknown_yuan", "confirmed_yuan"):
                setattr(
                    result,
                    amount_name,
                    visibility.State._add_amount(getattr(result, amount_name), getattr(part, amount_name)),
                )
            words_400 += self.search_provider == providers.TIKHUB and bool(part.failed_400)
            if part.stopped and not word_full[0]:
                result.stopped = part.stopped      # 整个停下（上限、时间、限流……）：后面的词这一次不试
                break
        state.word = ""
        result.todo = visibility.plan(self.round_, [d for _w, d in chosen], state)[0]
        if self.lease.lost or state.superseded:
            # 手里这份账本是旧的（另一个日检接手了）：不再写账本、不出结果，以接手那一边的为准。
            self.log(f"⏹ 搜索可见日检：{_daily(result.stopped or self.lease.lost)}。这一边发了 "
                     f"{result.requests} 次请求（发之前都记在账上）；结果以接手的那一边为准")
            return Outcome("lost", result.requests, result.yuan,
                           ledger=result.cost_ledger(service="linkcheck.search_daily"))

        unreadable = any(t.column == trial.UNREADABLE for t in days)
        note = "" if state.capped_now else self._note(state, [d for _w, d in chosen])
        # 中途停在 run_round 自己那几道上（被限流两次、Key 不对 / 余额不够、账本存不上、
        # 网络不通、第 1 页读不懂）：后面的词根本没试过，不能算「一遍」，不然两次短暂的限流
        # 就把一整天记成查完了。这一次又一页新的都没拿到的，算一次「没进展」（连着 6 次今天不再试）。
        upstream = bool(result.stopped) and not note and not fired["kind"] and not state.capped_now
        # TikHub 搜索这会儿不通（2026-12-09 头一次真跑：每个词的第 1 页都回 400，两轮就记成查完了，
        # 10 分钟花光一天、一页都没拿到）：发了请求、一页新的都没拿到、没拿到的页全是 400。
        # 不算一遍，一小时以后再试（`run_day` 看那一格）。每个词一天 6 次照样管着：用满了上面的
        # `note` 就是「今天的请求次数用满了」，今天查完，不会一直来。
        # 只有一个词回 400、今天又已经拿到过页的不算：多半是 TikHub 不认这一个词（别的词好好的），
        # 照旧算一遍。不然第二遍只补它的时候，它每小时再来一次、用满 6 次，今天晚几个小时才查完。
        # 第 1 页有笔记、没给翻页的值的词（2026-12-09 起这一页留下、记 `nosid`）算拿到了一页：它在
        # `fetched` 里，不算搜索不通；第二遍也不再为它发请求（后面的页翻不了，`plan` 不算它还差）。
        fetched_today = any(k.startswith(self.round_.name + "|") for k in state.data["pages"])
        outage = (result.requests > 0 and result.fetched == 0 and result.failed > 0
                  and result.failed_400 == result.failed and (words_400 > 1 or not fetched_today))
        held = False
        done = False
        if note:
            done = not unreadable
        elif fired["kind"]:
            # 时间到了 / 收到停止信号 / 这一次发满了 / 过了零点：下一轮接着。发出去的又全是 400 的，
            # 照样一小时以后再来：词多、一次跑不完的时候，不等的话前面几个词每 5 分钟又来一遍，
            # 半小时就把 6 次用满。过了零点的不用（那一格只管当天）。
            held = outage and fired["kind"] != "midnight"
        elif state.capped_now:
            state.data["capped"] = {"month": self.month, "cap": self.cap, "at": int(self.now())}
        elif upstream:
            pass                                   # 见上：下一轮接着，不算一遍
        elif outage:
            held = True                            # 见上：不算一遍，一小时以后再试
        elif unreadable:
            # 有表这一次没读到：那张表的词一个都没查，这一次不算一遍（今天也不算查完），下一轮再读。
            # 算了的话，读到以后它的词第一遍有页失败，就没有第二遍去补了。
            pass
        else:
            state.data["passes"] = int(state.data["passes"]) + 1
            done = int(state.data["passes"]) >= MAX_PASSES or result.todo == 0
        if done:
            # 「查完了」和「结果还没写」（上面记上的）一起先进账本，再写结果：等写完结果再记，
            # 中间一断，下一轮就当没查完，再花钱来一遍。
            state.data["done"] = self.day
        try:
            state.save()                           # 查完了、本月上限到了、第几遍、结果还没写：先进账本
        except visibility.StateError as exc:
            self.log(f"⚠ 搜索可见日检：最后一次存账本没存上（{_daily(str(exc))}）；"
                     "发出去的每一次在发之前都已经记上了，下一轮接着查")
            return Outcome("ran", result.requests, result.yuan,
                           ledger=state.day_cost_ledger(round_name=self.round_.name))
        finished = done

        today = self._today(state, days, selection, done, note, price)
        month = self._month(state)
        # 有表这一次没读到：写进去的这一份里那张表是「没读到」，它今天付了钱的页不在里面，历史里也
        # 没有它那一行。记号不清：没查完的，当天后面哪一次读到了照常写全，当天再没写全的，换了天先
        # 按那一天补写（`go`，不然换天把那些页清掉）；本月上限到了的，下一轮再补写一遍（不发请求）。
        # 查完了的那一次不会有表没读到。
        if self._publish(today, month, price) and not unreadable:
            state.data["unpublished"] = False
            try:
                state.save()
            except visibility.StateError:
                # 结果写成了，只是账本里的记号没清掉：之后多补写一遍（不花钱）——查完了 / 本月上限
                # 到了的在下一轮，没查完的当天下一轮照常查、照常写，换了天还记着才补写。
                state.data["unpublished"] = True
        if finished or result.fetched > 0 or (result.requests > 0 and not upstream):
            misses = 0
        elif fired["kind"] == "stop":
            misses = self.misses                   # 要停机了，不算它没进展
        else:
            misses = self.misses + 1
        _write_mark(self.settings_store, self.day, done=finished, capped=state.data["capped"],
                    misses=misses, now=self.now(), unpublished=state.data["unpublished"],
                    hold=self.now() + OUTAGE_WAIT_SECONDS if held else 0.0)
        today["done"] = finished
        line = count_line(today, month, {
            "requests": result.requests, "yuan": result.yuan, "why": fired["why"],
            "stopped": _daily(result.stopped) if not state.capped_now else "",
            "gave_up": misses >= MAX_MISSES, "free": result.free, "outage": held,
            "http400": result.failed_400,
            "confirmed_spend": result.confirmed_yuan,
            "unknown_pending": result.unknown_yuan}, cap=self.cap)
        self.log(line)
        return Outcome("ran", result.requests, result.yuan, line,
                       ledger=dict(today["ledger"]))

    def _today(self, state: DailyState, days: list[TableDay], selection: list[str], done: bool,
               note: str, price: float) -> dict:
        free = int(state.data["day_free"])           # TikHub 写明不扣费的几次：算次数，不算钱
        day_ledger = state.day_cost_ledger(round_name=self.round_.name)
        yuan_today = (
            round(float(day_ledger["budget_occupied"]), 2)
            if float(day_ledger.get("budget_occupied") or 0.0) > 0.0
            else round(max(0, state.day_calls - free) * price, 2)
        )
        return {"day": self.day, "done": done, "note": note,
                "provider": state.data.get("search_provider", providers.TIKHUB),
                "passes": int(state.data["passes"]), "words": len(selection),
                "requests_today": state.day_calls, "free_today": free,
                "yuan_today": yuan_today,
                "ledger": day_ledger,
                "started_at": int(self._started_at(state)), "finished_at": int(self.now()),
                "tables": summarize(state, self.round_, days)}

    def _started_at(self, state: DailyState) -> float:
        """今天第一次开始查是几点：页里最早的那一页，没有就是这一次。"""
        stamps = [v.get("at") for v in state.data["pages"].values() if isinstance(v, dict)]
        stamps = [s for s in stamps if isinstance(s, (int, float)) and s > 0]
        return min(stamps) if stamps else self.now()

    def _month(self, state: DailyState) -> dict:
        capped = state.data["capped"]
        hit = capped_for(capped, self.month, self.cap)
        return {"month": self.month, "calls": state.calls, "yuan": round(state.yuan, 2),
                "ledger": state.month_cost_ledger(),
                "capped": (f"本月上限 ¥{float(capped.get('cap') or 0):g} 到了，这个月剩下的日子不再查"
                           if hit else ""),
                "capped_at": int(capped.get("at") or 0) if hit else 0,
                "prev": dict(state.data["months"])}

    def _publish(self, today: dict, month: dict, price: float) -> bool:
        """写策略面板要的那一份。读不到上一份（历史会丢）或写不进去都算没写成，账本里记着「结果
        还没写」：没查完的当天下一轮查的时候再写，换了天先补写那一天；查完了 / 本月上限到了的，
        下一轮先补写（补写都不花钱）。"""
        try:
            previous = _parse(self.settings_store.read_one(KEY_RESULT))
            text = fit(merge_result(previous, today, month, cap=self.cap, price=price,
                                    now=self.now()))
            self.settings_store.write_text(KEY_RESULT, text)
            return True
        except Exception as exc:                                # noqa: BLE001
            self.log(f"⚠ 搜索可见日检：结果没写进「面板设置」（{type(exc).__name__}），下一轮再写")
            return False


# ---------- 策略面板那一块读什么（只读）----------


# 那一格在「面板设置」里，有编辑权限的人都能手改：改坏了只这一块说一句，策略页别的清单照常。
BROKEN = "日检结果那一格读不懂（可能被人手改过），这一块先不显示，等下一次日检重写"


def _seconds(value: Any) -> float:
    """那一格里存的时间戳 → 秒；看不懂就是 0。"""
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def _items(value: Any) -> list:
    return value if isinstance(value, list) else []


def view(text: Optional[str], *, cap: Optional[float], problem: str, feishu_base: str,
         now: float, read_error: str = "", read_at: Optional[float] = None,
         loading: bool = False, store: bool = True, refreshing: bool = False) -> dict[str, Any]:
    """「面板设置」里那一格 + 面板这边看到的上限 → 页面要的东西。**纯函数，不读飞书。**

    `store`：面板接没接登记表（没接 = 没地方记账，日检开不了）。词的原文只在登录了的页面上，
    而且只留最近 `WORDS_SHOWN_DAYS` 天那一份的；排在前面的别人的帖（`others`）只给今天那一份的。
    `refreshing`：手里这一份是超过 5 分钟前读的、
    后台正在重读——这时候不拿它说「cron 没在跑」「今天的还没写出来」，那一格里可能早就有新的了。"""
    day, month, hour = beijing(now)
    result = _parse(text) or None
    stale = ""
    if result is not None:
        result = copy.deepcopy(result)
        today = result.get("today") if isinstance(result.get("today"), dict) else {}
        result["today"] = today
        try:
            old = (date.fromisoformat(day) - date.fromisoformat(str(today.get("day")))).days
        except (TypeError, ValueError):
            old = WORDS_SHOWN_DAYS + 1
        for t in _items(today.get("tables")):
            if not isinstance(t, dict):
                continue
            for item in _items(t.get("found")):
                if isinstance(item, dict) and item.get("record_id") and t.get("app_token"):
                    item["record_url"] = summary.record_url(
                        feishu_base, str(t["app_token"]), str(t.get("table_id") or ""),
                        str(item["record_id"]), route=str(t.get("route") or "base"))
            for word in _items(t.get("words")):
                if not isinstance(word, dict):
                    continue
                if old > WORDS_SHOWN_DAYS:
                    word.pop("word", None)
                if old != 0:
                    word.pop(OTHERS, None)          # 排在前面的别人的帖只给今天的，旧的不摆
        month_info = result.get("month") if isinstance(result.get("month"), dict) else {}
        capped_now = bool(month_info.get("capped")) and month_info.get("month") == month
        age = now - _seconds(result.get("at"))
        if refreshing:
            pass                               # 手里这一份是旧的、正在重读：不拿它报警
        elif cap is not None and age > STALE_HOURS * 3600 and not capped_now:
            stale = (f"日检超过 {STALE_HOURS} 小时没写新结果：可能没在跑，或者一直没查成。"
                     "截图发 owner")
        elif cap is None and not problem and age <= STALE_HOURS * 3600:
            stale = (f"面板这边没看到每月上限，可是 {STALE_HOURS} 小时内机器还写过结果：两边的设置可能对不上，"
                     "截图发 owner")
    return {"enabled": cap is not None, "cap": cap, "problem": bool(problem), "store": store,
            "loading": loading, "read_error": read_error, "refreshing": refreshing,
            "read_at": int(read_at) if read_at else None, "now": int(now), "day": day,
            "month": month, "hour": hour, "start_hour": START_HOUR, "stale_hint": stale,
            "words_per_table": WORDS_PER_TABLE, "window": list(WINDOW_DAYS),
            "result": result}


def _spawn(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="panel-search-daily", daemon=True).start()


class Feed:
    """策略面板读日检结果：有人打开这一页、离上次读超过 5 分钟时，**在后台**重读一次「面板设置」
    那一格（读不到 1 分钟后再试）；没人看就不读。打开页面只拿内存里那一份，不等飞书——所以
    隔了很久头一个打开的人看到的是旧的那一份，页面上说「正在重读」。只读：从不调 `run_day`，
    也不写任何东西。"""

    def __init__(self, store_getter: Callable[[], Any], *, feishu_base: str,
                 environ: Any = None, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time,
                 spawn: Callable[[Callable[[], None]], None] = _spawn,
                 log: Callable[[str], None] = print):
        self._store_getter = store_getter
        self.feishu_base = feishu_base
        self._environ = environ
        self._clock = clock
        self._wall = wall
        self._spawn = spawn
        self._log = log
        self._lock = threading.Lock()
        self._text: Optional[str] = None
        self._error = ""
        self._read_at: Optional[float] = None
        self._loaded = False
        self._running = False
        self._next = 0.0                 # 单调钟：到了这一刻才再读

    def prime(self) -> None:
        """到点了就在后台读一次，不等。启动时调一次，每次出页面前也调。"""
        with self._lock:
            if self._running or self._clock() < self._next:
                return
            self._running = True
        try:
            self._spawn(self._refresh)
        except RuntimeError:
            with self._lock:
                self._running = False

    def _refresh(self) -> None:
        text, error = None, ""
        try:
            text = self._store_getter().read_one(KEY_RESULT)
        except Exception as exc:                                # noqa: BLE001
            error = f"读不到日检结果（{type(exc).__name__}），下面是上一次读到的；1 分钟后再读"
        with self._lock:
            if not error:
                self._text, self._read_at = text, self._wall()
            self._error = error
            self._loaded = self._loaded or not error
            self._next = self._clock() + (FEED_RETRY_SECONDS if error else FEED_CACHE_SECONDS)
            self._running = False

    def view(self) -> dict[str, Any]:
        self.prime()
        cap, problem = monthly_cap(self._environ if self._environ is not None else os.environ)
        with self._lock:
            text, error, read_at, loaded = self._text, self._error, self._read_at, self._loaded
            # 手里有一份、后台正在重读：这一份至少是 5 分钟前（隔了一夜就是昨天）读的。
            refreshing = self._running and loaded
        now = self._wall()
        try:
            return view(text, cap=cap, problem=problem, feishu_base=self.feishu_base, now=now,
                        read_error=error, read_at=read_at, loading=not loaded and not error,
                        refreshing=refreshing)
        except Exception as exc:                                # noqa: BLE001
            # 只打类名：异常的话里可能带着那一格的值（词、表名）。
            self._log(f"⚠ 策略面板：日检结果那一格读不懂（{type(exc).__name__}），这一块先不显示")
            return view(None, cap=cap, problem=problem, feishu_base=self.feishu_base, now=now,
                        read_error=BROKEN, read_at=read_at)

