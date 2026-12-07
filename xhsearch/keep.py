"""「老帖继续查」名单：发布满归档天数（默认 30 天）的帖子里，面板上点名要接着查的那几篇。

## 为什么要有它

满归档天数的帖子机器不再自动查（rows.Row.refresh_interval_hours）。需求方 2026-12-07 提的：
个别老帖还在被人看、还在进负面，要能单独点名接着查，频率照第一个月最后一档（默认每
72 小时），能撤，总数有上限，日报里报几篇。

## 存在哪、谁读

注册表 base 的「面板设置」表，键 `keep.posts`（见 panel_settings 的键清单）：

    {"xhs:<作品ID>": {"at": 毫秒, "aka": ["xhs:url:<sha256>", …]}, …}

* 键是帖子键（rows.post_key），不是行：同一篇登记在两张表、或者删了重新登记，名单跟着帖子走，
  上限数的也是篇。
* `aka` 是同一篇的别的认法（rows.post_aliases）：短链展开成作品 ID 之前和之后各是一个键。
  所以一条里的键（键 + aka）只能是一个平台、最多一个作品 ID（链接摘要可以有几个：同一篇
  登记成几条不同的短链）；手改成一条装好几篇的，这一条整条不认——不然 20 条能装下 100 篇。
  短链加进来时还没展开的，巡检后来记进「作品ID」，面板读完表把那个 ID 并进 aka（learn）。
* `at` 是哪天点的。面板口令是共用的，记不了是谁。

面板写（panel.Keeping，读-改-写在锁里，上限在锁里查）；cron 每轮 sweep / estimate 开跑时读一次，
面板每次取数读一次。**读不到就一篇都不多查**（unreadable），不会因为飞书抖一下就多花钱。

## 这个模块只认格式

不发请求、不碰飞书，也不 import 这个包里的别的模块：cron 和面板拿同一个 `parse` 认名单，
谁也不会多认一篇。哪一行算「在名单上」由 rows.mark_kept 判，它只要一个带 `match` 的东西。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Iterable, Optional

# 「面板设置」表里的键（panel_settings 那张表，见那里的键清单）。
KEY = "keep.posts"
# 最多继续查几篇（跨所有项目，按篇数，不按行数）。写死在代码里，和面板一次最多勾的
# MAX_QUEUE_ROWS 一样不给环境变量：要改是改代码、过评审。写的时候查一遍，读的时候也只认
# 最早的这么多篇——有人在飞书里手改那一格，多出来的也不会被查。
MAX_POSTS = 20
# 一篇最多记几个别的认法。
MAX_AKA = 4
# 帖子键的样子：平台 + 作品 ID，或者平台 + 链接摘要。`row:rec…`（连链接都没有的行）和
# `None:url:…`（认不出平台的文字）都不算——那不是一篇帖子。
KEY_RE = re.compile(r"^(xhs|douyin):(url:[0-9a-f]{64}|[0-9A-Za-z_-]{1,64})$")


class Full(Exception):
    """名单满了：加不进去。`count` 是现在名单上有几篇。"""

    def __init__(self, count: int):
        super().__init__(f"最多继续查 {MAX_POSTS} 篇（现在 {count} 篇）")
        self.count = count


def valid_key(value: Any) -> bool:
    return isinstance(value, str) and bool(KEY_RE.fullmatch(value))


def _one_post(keys: Iterable[str]) -> bool:
    """这几个键说的是不是同一篇：同一个平台，作品 ID 最多一个（链接摘要不限，同一篇可能
    登记成几条不同的短链）。面板写进去的都是这样：find_posts 只收和贴进来的链接
    共用一个键的行。"""
    keys = list(keys)
    platforms = {k.split(":", 1)[0] for k in keys}
    ids = {k for k in keys if ":url:" not in k}
    return len(platforms) <= 1 and len(ids) <= 1


def _same_post(key: str, more: Iterable[str]) -> list:
    """`more` 里能和 `key` 算同一篇的那些（按原来的顺序，去重，去掉 key 本身和坏键）。"""
    out: list = []
    for a in dict.fromkeys(more):
        if a != key and valid_key(a) and _one_post([key, *out, a]):
            out.append(a)
    return out


@dataclass(frozen=True)
class Entry:
    key: str
    at_ms: int
    aka: tuple = ()

    def keys(self) -> set:
        return {self.key, *self.aka}


@dataclass(frozen=True)
class Book:
    """读回来的名单。`entries` 是算数的那些（最早点的 MAX_POSTS 篇，按（时刻, 键）排），
    `over_cap` 是超出上限、不算数的，`dropped` 是格式坏了、没认的条数。
    `error` 非空 = 读不到，这时名单是空的。"""

    entries: tuple = ()
    over_cap: tuple = ()
    dropped: int = 0
    error: str = ""

    def match(self, aliases: Iterable[str]) -> Optional[Entry]:
        """这几个帖子键里有没有一个在名单上。几条都对得上时最早点的那条算数。"""
        wanted = set(aliases)
        for entry in self.entries:
            if entry.keys() & wanted:
                return entry
        return None

    def __bool__(self) -> bool:
        return bool(self.entries)


def unreadable(error: str) -> Book:
    """读不到名单：一篇都不算，带着原因。"""
    return Book(error=str(error or "读不到")[:200])


def _entry(key: Any, value: Any) -> Optional[Entry]:
    """一条存着的记录 → Entry；格式不对返回 None。"""
    if not valid_key(key) or not isinstance(value, dict):
        return None
    at = value.get("at")
    if not isinstance(at, int) or isinstance(at, bool) or at < 0:
        return None
    aka = value.get("aka", [])
    if not isinstance(aka, list) or len(aka) > MAX_AKA or not all(valid_key(a) for a in aka):
        return None
    if not _one_post([key, *aka]):
        return None                 # 一条里装了别的帖子（手改的）：整条不认，不然能绕过上限
    return Entry(key=key, at_ms=at, aka=tuple(a for a in aka if a != key))


def parse_value(value: Any) -> Book:
    """已经解开的 JSON → Book。不是对象 = 空名单。"""
    if not isinstance(value, dict):
        return Book()
    good, dropped = [], 0
    for key, item in value.items():
        entry = _entry(key, item)
        if entry is None:
            dropped += 1
        else:
            good.append(entry)
    good.sort(key=lambda e: (e.at_ms, e.key))
    return Book(entries=tuple(good[:MAX_POSTS]), over_cap=tuple(good[MAX_POSTS:]),
                dropped=dropped)


def parse(text: Optional[str]) -> Book:
    """「面板设置」那一格的原文 → Book。没有这一行、空的、不是 JSON：空名单，不算出错。
    cron 和面板都走这一个口子。"""
    if text is None or not str(text).strip():
        return Book()
    try:
        return parse_value(json.loads(text))
    except ValueError:
        return Book()


def _clean(current: Any) -> dict:
    """手里那份里格式对的记录，原样的 dict 形态。坏的在写的时候顺手扔掉。"""
    out: dict = {}
    if not isinstance(current, dict):
        return out
    for key, item in current.items():
        entry = _entry(key, item)
        if entry is not None:
            out[key] = {"at": entry.at_ms, "aka": list(entry.aka)}
    return out


def add(current: Any, key: str, aka: Iterable[str], now_ms: int) -> tuple[dict, bool]:
    """加一篇。**纯函数**：→（要写回去的新值, 是不是早就在名单上）。

    已经有一条和它共用一个键（作品 ID 或链接摘要）：只把认法并进去，「哪天点的」不变。
    没有：名单上的（格式对的）已经满 MAX_POSTS 篇就抛 Full，否则加上。
    """
    if not valid_key(key):
        raise ValueError(f"帖子键不对：{key!r}")
    # 和 key 不是同一篇的认法不收：写进去的每一条读回来都得认（见 _one_post）。
    others = _same_post(key, aka)
    clean = _clean(current)
    wanted = {key, *others}
    for existing in sorted(clean, key=lambda k: (clean[k]["at"], k)):
        item = clean[existing]
        if {existing, *item["aka"]} & wanted:
            merged = _same_post(existing, [*item["aka"], key, *others])
            item["aka"] = merged[:MAX_AKA]
            return clean, True
    if len(clean) >= MAX_POSTS:
        raise Full(len(clean))
    clean[key] = {"at": int(now_ms), "aka": others[:MAX_AKA]}
    return clean, False


def learn(current: Any, key: str, more: str) -> Optional[dict]:
    """名单上已有的一篇（键是 key）多记一个认法。**纯函数**。→ 要写回去的新值；
    用不着写（没有这一篇、已经记着、和它不是同一篇、aka 已满 MAX_AKA、别的一条已经认这个 ID）→ None。

    给面板用（panel.Keeping.reconcile）：短链加进名单时还没展开，名单上只有链接摘要；
    巡检后来把它展开、记进「作品ID」，把这个 ID 并进来，换成完整链接、按 ID 重新登记、
    别的表里按 ID 登记的同一篇才都认得。「哪天点的」不变。同一篇的规矩和 add 一样
    （_one_post）：已经记着一个作品 ID 的，别的 ID 一律不收。"""
    clean = _clean(current)
    item = clean.get(key)
    if item is None or more == key or more in item["aka"] or len(item["aka"]) >= MAX_AKA:
        return None
    if not valid_key(more) or not _one_post([key, *item["aka"], more]):
        return None
    if any(more == k or more in v["aka"] for k, v in clean.items() if k != key):
        return None                     # 别的一条已经认这个 ID（同一篇点了两次）：不并，两条各管各的
    item["aka"] = [*item["aka"], more]
    return clean


def remove(current: Any, key: str) -> dict:
    """停掉一篇。**纯函数**。没有这一篇就原样返回（顺手扔掉坏了的记录）；
    超出上限的、在管的表里找不到了的，一样停得掉。"""
    return {k: v for k, v in _clean(current).items() if k != key}
