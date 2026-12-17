"""搜索可见 · 试跑。**试跑只有人亲手起**：面板「搜索可见试跑」那一栏里点了确认
（`trial.py`），或者手工敲 `python3 cli.py search-trial`。没有任何定时的东西起试跑。
2026-12 起 `search_daily.py`（sweep 收尾的每日日检，owner 设了每月上限才跑）也用这里的
读词、记账、翻页、对名次规则；它有自己的账本和每月上限，和试跑的账本互不相干。

要回答的只有一个问题（2026-11-16 定的）：我们的帖子发出去三天，在这张表要查的
那些词下面，前几页里**到底看不看得见**。如果几乎都看不见，按综合排序查排名这件事
就没有意义，得换办法；看得见，才值得做成每天自动查。所以先花小钱试一次，
不建任何自动的东西。

**词是表的，不是帖子的**（2026-11-16 负责人改的）：一张表要查哪些词，全写在
「搜索关键词」那一列里（多选，或者一格里用逗号、顿号隔开写几个；空格不拆，
写成一句话的格子整格不查——规则在 `parse_cell`）。多选还是文本只看**列类型**。这张表所有行里出现过的词
合起来就是这张表的词——每行都填一样的，或者只填一行，效果一样。每个词拉前几页，
再拿这张表**所有**发布帖去对，看对不对得上；不再是「一篇帖子配一个词」。
两张表写了同一个词，只查一次，结果分别和两张表的帖子对。

* **试跑不让巡查多发请求**：rows.plan_calls 从不排搜索那个端点。sweep 收尾的日检
  （`search_daily.py`）是另一件事：只有设了 SEARCH_VISIBILITY_MONTHLY_CAP_YUAN 才发，
  花多少由它自己的每月上限管。
* **不往项目表写一个字**：只读「搜索关键词」和几列现成的（链接、发布时间、巡查状态）。
* **报告里没有客户的东西**：报告只有计数，词用 K01、K02 代替。进度文件（本地那份，
  或者面板存在登记表 base 里的那份，见 `trial.py`）里关键词只存哈希；页只有笔记 ID、
  名次和几个计数。昵称、正文在 providers 归一化那一步就丢了，这里根本拿不到。
* **2026-11-25 起多留了两样，只给登录了的面板页看**（负责人要的，见 `found_posts`、
  `top_lists`）：每个词按综合排序第 1 页前 20 篇别人笔记的标题、赞评藏、打开链接要带的
  xsec_token（进度文件的 `top`）；和我们自己被搜到的帖子的链接、飞书那一行（跟着报告存在
  「面板设置」表里，不在报告文字里）。别人笔记的标题里常常就带着搜的那个词——所以进度文件
  不再是「一个字的词都没有」，只是词本身不存。

## 钱：闸门在代码里，发之前查

整个试跑（不是一次运行）最多 `MAX_CALLS` 次请求、`MAX_YUAN` 元。花了多少记在进度
文件里，分几次跑、隔天再跑，都是同一本账。每发一个 HTTP 请求之前先看这本账——
再发一次会过线就停，已经拿到的页照样算数。账是往多了记的：先记账、存盘，再发；
只有传输层**明说没发出去**（建连失败，`Response.not_sent`）的那一次会退回来。限流、
超时、HTTP 400、读回答时断开或出错的页一律按花了钱算（收不收钱没验过）。
例外（2026-12-09 加）：HTTP 400 的回答里 TikHub 自己写明这一次不扣费（「本次请求不会被扣费」
这一类，见 `not_charged`）的，钱不记（`State.waive`），次数照算——每个词一天 6 次、试跑
280 次这几道按次数的上限照样管着重试。

## 读不懂的页不当成「到底了」

对方返回了条目、却一条笔记 ID 都认不出来（返回的形状和我们猜的不一样），这一页
**不留**：留下来报告就会说「没搜到」，其实是没读懂。第 1 页就这样，整轮立刻停
（只花这一次的钱），退出码非零；只有一条条目都没有的页才算翻到底了。

## 断了能接着跑，拿到的页不付第二次钱

每拿到一页就存盘。再跑同一条命令，拿到过的页直接用，只补没拿到的。
翻页要用的那两个会话值跟着第一页一起存着。第一页有笔记却没给会话值的（2026-12-09 起）：
这一页**留下**（页上记 `nosid`），后面的页翻不了，这个词这一轮只看第 1 页；不算失败，
再跑也不再为它发请求（以前不留、下次重拿，两个新词各白付了好几次第 1 页的钱）。
它第 1 页上的帖子照常排档，不在第 1 页上的算「没查全」。同时留一份那个回答
只有键名的样子（`session_probe`），下次好知道那两个值到底在哪（或者根本没给）。

## 没查到的帖子算「没查全」，后来才发的帖子不算

一篇帖子在它那张表的哪个词下面都没出现，而这些词里有没查全的（缺页、第 1 页失败、
上限先到一页都没拿到，或者这个词是查完之后才加进表的），它就是「没查全」——说不准，
不是「没搜到」，也不是「付费位」（只在付费位出现也一样）；一页都没拿到的词
按这一轮跑的那一刻算帖龄（进度文件里的 `rounds`）。反过来，词查的那一刻还没发出来
的帖子不和那个词对；它那张表的词查的时候它都还没发，就不进这一轮。

全部是**可以离线测的**：发请求的那一下是注入的（`send`），进度文件的位置是参数
（`State` 存本地文件；`trial.StoredState` 存登记表 base，规则是同一套）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import statistics
import time
import unicodedata
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Collection, Iterable, Optional

from . import balance as balance_mod
from . import feishu, links, protocol, providers, transport
from .rows import SORT_DEFAULT, SORT_LATEST, STATUS_GONE, STATUS_SUSPECT, Row

TRIAL_NAME = "search-visibility-2026-11"
STATE_VERSION = 1

# —— 硬上限（2026-11-16 定的：试跑最多 ¥20）——
# 计划是 185 次（约 ¥13），多出来的是给失败的页重试用的。两个闸门都查，先到哪个算哪个：
# 按现在的单价（¥0.072 一次）金额那个先到，277 次。
MAX_CALLS = 280
MAX_YUAN = 20.0
# 词的个数是定死的：上限是按 15 个词算出来的，30 个词要 350 次，装不下。
MAX_KEYWORDS = 15
# 像是整句话的词不查：搜一句话什么都说明不了，钱照花。
MAX_KEYWORD_CHARS = 30

# 两次请求之间至少隔这么久。对方的限速是每秒 10 次，我们不赶时间。
PACE_SECONDS = 0.5
# 限流时对方没说等多久，就等这么久（和 runner 里一个数）。
RATE_LIMIT_WAIT_SECONDS = 5.0
# 第 1 页拿到以后过了这么久，后面的页还没拿全：翻页要回传的会话值（第 1 页给的）多半已经过期，
# 补后面的页之前先重拿第 1 页，后面已经拿到的页也跟着重拿（同一次搜索翻出来的页才能拼在一起排名次）。
# 只有试跑这么做（`run_round(refresh_stale=True)`），日检当天拿当天的，用不上。
# 2026-12-13 加：以前隔几天补第 2 页，用的还是几天前那一页给的值。
SESSION_FRESH_SECONDS = 30 * 60


@dataclass(frozen=True)
class Round:
    """试跑的一轮：用哪种排序、每个词翻几页、查前几个词。"""

    name: str
    sort: str
    pages: int
    keywords: int
    label: str

    @property
    def planned_calls(self) -> int:
        return self.pages * self.keywords


# 五轮加起来 45 + 30 + 45 + 45 + 20 = 185 次。**一次只跑一轮**，默认第一轮——
# 那一轮就能回答「前几页里看不看得见」；后面几轮是为了知道名次稳不稳、能翻多深，
# 要不要跑看第一轮的结果。
ROUNDS: dict[str, Round] = {r.name: r for r in (
    Round("first", SORT_DEFAULT, 3, MAX_KEYWORDS, "第一轮：综合排序，每个词 3 页"),
    Round("latest", SORT_LATEST, 2, MAX_KEYWORDS, "最新排序，每个词 2 页（看收没收录）"),
    Round("repeat1", SORT_DEFAULT, 3, MAX_KEYWORDS, "隔一小时再查一遍（看名次稳不稳）"),
    Round("repeat2", SORT_DEFAULT, 3, MAX_KEYWORDS, "隔一天再查一遍（看名次稳不稳）"),
    Round("depth", SORT_DEFAULT, 10, 2, "前两个词翻到第 10 页（看能翻多深）"),
)}
DEFAULT_ROUND = "first"
PLANNED_CALLS = sum(r.planned_calls for r in ROUNDS.values())

AGE_BANDS = ("3天内", "4到7天", "更早", "发布时间空")
FOUND_BANDS = ("前20", "21到40", "41到60", "60以后")
PAID = "付费位"
NOT_FOUND = "没搜到"
INCOMPLETE = "没查全"
RESULT_LABELS = (*FOUND_BANDS, PAID, NOT_FOUND, INCOMPLETE)

# 没进试跑的行，按原因计数。
SKIP_NOT_XHS = "不是小红书"
SKIP_DEAD = "已失效或疑似受限"
SKIP_NO_ID = "拿不到笔记 ID"
SKIP_NO_TIME = "发布时间空着"
SKIP_NO_WORDS = "所在的表一个词都没写"
# 日检只看发布 3–14 天的帖子（`intake` 的 `accept`）；试跑不传 `accept`，不会有这一项。
SKIP_OUT_OF_WINDOW = "发布时间不在这次要看的范围里"
# 日检只看勾了「是否巡查」的帖子（`intake` 的 `monitored_only`）；试跑不传，不会有这一项。
SKIP_UNMONITORED = "没勾巡查"

# 一页里有条目、却一条笔记 ID 都认不出来：记在失败清单里的种类名。
UNREADABLE = "unreadable_page"
# 第 1 页有笔记、却没给翻页要回传的会话值。2026-12-09 以前这种第 1 页不留、记一条这个种类名的
# 失败（下次重拿）；现在第 1 页留下（页上记 `nosid`），不再记失败。旧账本里的这种记录照样读得出来。
NO_SESSION = "no_session"
SESSION_KEYS = providers.SEARCH_SESSION_KEYS

# 排在前面的笔记：每个词留第 1 页前几篇，留哪几样（见 State 的 `top`）。
TOP_KEEP = 20
TOP_FIELDS = ("title", "liked", "comments", "collected", "type", "token")
# 我们自己被搜到的帖子，面板上最多列几篇（按最好的名次排）。
FOUND_LIST_MAX = 100


# ---------- 读表：哪些帖子、哪些词 ----------


# 文本格子里只按这些符号拆：中英文逗号、顿号、中英文分号、竖线、斜杠、# 号、换行。
# **空格不拆**——「cGMP 因子」是一个词；一句话也不会被拆成一串单字去花钱。
_SEPARATORS = re.compile(r"[，,、;；|｜/／#＃\r\n]+")
# 文本格子里出现这些，就当它是一句话（备注），不是词表：整格不查。
_SENTENCE = re.compile(r"[。！？!?：:…]")
# 行首的编号（「1. 」「2）」「3、」）不是词的一部分。
# 句点后面紧跟数字的是小数（「3.5mm耳机」「2.4G无线鼠标」），那是词本身，不能当编号削掉。
_NUMBERING = re.compile(r"(?m)^\s*(?:\d{1,2}\s*(?:[.．](?!\d)|[)）])|\d、)\s*")

# 飞书的列类型：1 文本，4 多选。
COLUMN_TEXT = 1
COLUMN_MULTI = 4


@dataclass
class CellWords:
    """一格「搜索关键词」读出来的东西。"""

    words: list[str] = field(default_factory=list)
    too_long: int = 0          # 多选里超过 MAX_KEYWORD_CHARS 的选项，不查
    sentence: bool = False     # 文本格子像一句话（有句号、问号、冒号，或有一段太长）：整格不查


def _segments_text(cell: Any) -> str:
    """文本格子 → 人打的字。@人、链接这些分段不是词，不要。"""
    if isinstance(cell, str):
        return cell
    if isinstance(cell, list):
        parts = []
        for item in cell:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type", "text") == "text":
                parts.append(str(item.get("text") or ""))
        return "".join(parts)
    return ""


def keyword_cell(cell: Any, column_type: Optional[int]) -> Any:
    """按**列的类型**把飞书读回来的格子整理成 `parse_cell` 认的样子。

    文本列读回来也是一个数组（富文本分段），里面 @人 的那一段带着 `name`——光看形状会把它
    当成多选的选项，把同事的名字拿去搜。所以多选还是文本，只看列类型：
    多选 → 选项名的列表；别的（文本）→ 一个字符串。
    """
    if column_type == COLUMN_MULTI:
        return feishu.read_multi_select(cell)
    return _segments_text(cell)


def parse_cell(cell: Any) -> CellWords:
    """「搜索关键词」的一格 → 这一格里写的词（去掉前后空白和词前面的 #，一格之内去重）。

    * **多选**（一个全是字符串的列表）：一个选项就是一个词，里面有逗号也不拆。
      超过 MAX_KEYWORD_CHARS 的选项不查。
    * **文本**（字符串，或富文本分段）：只按逗号（中英文）、顿号、分号（中英文）、竖线、
      斜杠、# 号、换行拆；**空格不拆**。行首的「1.」「2）」「3、」这种编号去掉。
      格子里有句号、问号、感叹号、冒号、省略号，或者拆出来有一段超过 MAX_KEYWORD_CHARS：
      这是一句话，不是词表，**整格不查**。
    * 两种都一样：词里连着的空白算一个空格；一个字母、数字、汉字都没有的（只剩符号）不要。
    """
    out = CellWords()
    multi = isinstance(cell, list) and bool(cell) and all(isinstance(i, str) for i in cell)
    if multi:
        pieces = list(cell)
    else:
        text = _NUMBERING.sub("", _segments_text(cell))
        pieces = _SEPARATORS.split(text)
        if _SENTENCE.search(text):
            out.sentence = True
    seen: set[str] = set()
    for word in pieces:
        word = " ".join(str(word or "").split()).lstrip("#＃").strip()
        if not word or not any(ch.isalnum() for ch in word):
            continue
        if len(word) > MAX_KEYWORD_CHARS:
            if multi:
                out.too_long += 1
                continue
            out.sentence = True
        if keyword_hash(word) not in seen:
            seen.add(keyword_hash(word))
            out.words.append(word)
    if out.sentence:
        out.words = []
    return out


def split_keywords(cell: Any) -> list[str]:
    """`parse_cell` 的词那一半。"""
    return parse_cell(cell).words


def keyword_hash(word: str) -> str:
    """词 → 进度文件里用的代号。大小写不分（搜索本来也不分）。"""
    return hashlib.sha256(word.strip().casefold().encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class Post:
    note_id: str
    # 这一篇所在的那张表要查的**全部**词（原词，只在内存里，不落盘、不进报告）。
    # 同一张表的帖子带的是同一组。
    keywords: tuple[str, ...] = ()
    publish_ms: Optional[int] = None   # 表里填的「发布时间」；空着就是 None，不猜
    comments: Optional[int] = None     # 表里现成的评论数
    # 这一篇在哪儿（2026-11-25 加的，给面板列「搜到的帖子」用；不进报告）：
    # 哪张表（调用方给的名字，见 intake 的 `names`）、飞书哪一行、表里那一格链接。
    table: str = ""
    record_id: str = ""
    url: str = ""


@dataclass
class Intake:
    """这次读表读到了什么。"""

    posts: list[Post] = field(default_factory=list)
    # 按第一次出现的顺序：词的原文（同一个词大小写不同只留第一种写法）。
    # 只收「有帖子可对」的表的词——一篇能查的帖子都没有的表，它的词不占名额。
    keywords: list[str] = field(default_factory=list)
    tables: int = 0                   # 读了几张表
    tables_with_keywords: int = 0     # 其中写了词的
    rows: int = 0                     # 一共几行
    rows_with_keyword: int = 0        # 其中「搜索关键词」那一格不空的
    too_long: int = 0                 # 太长（像整句话）没收的多选选项
    sentence_cells: int = 0           # 像一句话（备注）、整格没收的文本格子
    # 短链还没展开的行（只在不展开的模式下有，也就是 --dry-run）。
    short_links: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    # 一张表写的词超过 `max_words` 时，多出来、这次不查的词有几个（只有日检传 `max_words`）。
    capped: int = 0

    def _skip(self, reason: str, count: int = 1) -> None:
        if count:
            self.skipped[reason] = self.skipped.get(reason, 0) + count


def intake(tables: Iterable[Iterable[tuple[Row, Any]]], *,
           resolve: Optional[Callable[[str], Optional[str]]] = None,
           names: Optional[list[str]] = None,
           max_words: Optional[int] = None,
           accept: Optional[Callable[[int], bool]] = None,
           monitored_only: bool = False) -> Intake:
    """一张表一份（行, 那一行「搜索关键词」的原始格子）→ 要查的词和要对的帖子。

    **词是表的**：一张表的词 = 它所有行里写过的词合起来（去重，按第一次出现排）。
    每行都填一样的、只填一行，结果一样。格子空着的行照样是这张表的帖子。
    **帖子是这张表里所有查得了的行**：小红书、没失效、填了发布时间、拿得到笔记 ID。
    每一篇都带着整张表的词，报告里拿它去对每一个词。

    一个词都没写的表整张不看（连免费的短链展开都不做）。
    `resolve` 是免费的短链展开（链接 → 笔记 ID 或 None）；不给就不展开，
    短链行只记个数（--dry-run 用：那时帖子数是下界）。
    `names`：和 `tables` 一一对应的表名，记进每篇帖子的 `Post.table`（面板拿它找回
    是哪张表、拼飞书行的链接）；不给就是空串。

    下面三个只有日检（`search_daily.py`）传，试跑不传、行为不变：
    `max_words`：一张表最多查前几个词（按第一次出现排），多出来的只记个数（`capped`）。
    `accept`：拿「发布时间」（毫秒）问一句这一篇要不要；不要的记成 `SKIP_OUT_OF_WINDOW`，
    连短链都不展开。一篇都不要的表，它的词也不查（不花钱）。
    `monitored_only`：没勾「是否巡查」的行（`Row.monitoring` 是 False）不算帖子，记成
    `SKIP_UNMONITORED`，连短链都不展开；它那一格里写的词照样算这张表的词。
    """
    out = Intake()
    seen_words: dict[str, str] = {}
    for index, table in enumerate(tables):
        name = names[index] if names is not None and index < len(names) else ""
        rows = list(table)
        out.tables += 1
        out.rows += len(rows)
        words: list[str] = []
        own: set[str] = set()
        for _row, cell in rows:
            parsed = parse_cell(cell)
            out.too_long += parsed.too_long
            out.sentence_cells += parsed.sentence
            if parsed.words:
                out.rows_with_keyword += 1
            for word in parsed.words:
                digest = keyword_hash(word)
                if digest in own:
                    continue
                own.add(digest)
                # 两张表写了同一个词：是同一个词，用先见到的那种写法。
                words.append(seen_words.get(digest, word))
        if not words:
            if rows:
                out._skip(SKIP_NO_WORDS, len(rows))
            continue
        if max_words is not None and len(words) > max_words:
            out.capped += len(words) - max_words
            words = words[:max_words]
        out.tables_with_keywords += 1
        group = tuple(words)
        posts: list[Post] = []
        seen_posts: set[str] = set()
        pending = 0
        for row, _cell in rows:
            if monitored_only and not row.monitoring:
                out._skip(SKIP_UNMONITORED)
                continue
            link = row.parsed
            if link.platform != "xhs":
                out._skip(SKIP_NOT_XHS)
                continue
            if row.refresh_status == STATUS_GONE or row.is_suspect:
                # 已失效、疑似受限的帖子搜不到是应该的，对了也说明不了什么。
                out._skip(SKIP_DEAD)
                continue
            if row.publish_time_ms is None:
                # 试跑只问「发了三天的帖子看不看得见」：发布时间空着就算不出它发了几天，
                # 对上了也进不了任何一档。不拿笔记 ID 去猜，也不去展开它的短链。
                out._skip(SKIP_NO_TIME)
                continue
            if accept is not None and not accept(row.publish_time_ms):
                out._skip(SKIP_OUT_OF_WINDOW)
                continue
            note_id = link.content_id
            if not note_id and link.url:
                if resolve is None:
                    pending += 1
                    continue
                note_id = resolve(link.url)
            if not note_id:
                out._skip(SKIP_NO_ID)
                continue
            note_id = str(note_id).lower()
            if note_id in seen_posts:
                continue                      # 同一篇在一张表里出现两行：算一篇
            seen_posts.add(note_id)
            posts.append(Post(note_id=note_id, keywords=group,
                              publish_ms=row.publish_time_ms,
                              comments=row.previous_comment_count,
                              table=name, record_id=row.record_id,
                              url=links.first_url(row.link_cell) or note_url(note_id)))
        out.short_links += pending
        if not posts and not pending:
            continue                          # 没有一篇能对的帖子：这张表的词不查
        out.posts.extend(posts)
        for word in words:
            digest = keyword_hash(word)
            if digest not in seen_words:
                seen_words[digest] = word
                out.keywords.append(word)
    return out


# ---------- 进度文件：账本 + 拿到过的页 ----------


class StateError(RuntimeError):
    """进度文件用不了。`str(exc)` 是可以直接给人看的中文。"""


class State:
    """本地那份进度文件。**只有 ID、名次、计数和哈希**，没有词的原文。

    `NAME` 是写进账本的那个名字（`trial`），读回来对不上就拒用；日检的账本
    （`search_daily.DailyState`）换一个名字，两本账不会被拿错。

    里面**不分帖子、也不分表**：页是按「轮 + 词 + 页」记的。哪篇帖子对哪些词，
    每次出报告时按当时读到的表现算。所以「一篇帖子配一个词」那时候存下的进度文件
    照样能读、能接着跑，账也是同一本（见 docs/搜索可见试跑.md 第五节）。

        {"version", "trial",
         "calls": 一共发了几个请求, "yuan": 按多了算一共花了多少,
         "keywords": {词的哈希: 编号（K01 的 1）},
         "pages": {"轮|词的哈希|页": {"at": 秒, "ids": [按顺序的笔记 ID],
                   "ads": [像广告位的那几条在 ids 里的下标], "items", "other",
                   "types": {类型名: 条数}, "keys": [键名], "sid": {翻页会话},
                   "nosid": 第 1 页没给翻页的值、后面的页翻不了（只有这种页才有这个键）,
                   "sat": 第 1 页翻页的值不在原来那两层、往深里找到的那一层（只有这种第 1 页才有）}},
         "rounds": {"轮": {"at": 最近一次跑这一轮是哪一刻（秒）,
                          "kw": [这一轮定下来要查的词的哈希]}},
         "failures": [{"round", "kw", "page", "kind", "http", "at"}],
         "balance": [{"round", "drop_usd", "requests", "at"}],
         "top": {词的哈希: {"round", "at", "notes": [{"id", "rank", "title", "liked",
                  "comments", "collected", "type", "token"}], "keys": [笔记本体的键名]}}}

    `top` 是 2026-11-25 加的：每个词最近一次按综合排序拿到的第 1 页里，排在前面的
    （最多 `TOP_KEEP` 篇）笔记的标题、赞评藏和打开链接要带的 xsec_token。只给登录了的
    面板页看（`top_lists`），不进报告（2026-12-09 起报告里「标题对得上的笔记」拿它算名次和
    是不是表里的帖子，标题和 ID 照样不进）。之前存的进度文件没有它，读的时候补一个空的。

    `session_probe` 是 2026-12-09 加的（没有就是没遇到过）：最近一次「第 1 页有笔记、却没给翻页
    的值」时那个回答只有键名的样子，只留一份、盖掉上一次：
    {"round", "kw": 词的哈希, "at", "items": 那一页几条, "shape": 见 `providers.key_skeleton`}。
    """

    NAME = TRIAL_NAME
    _FLOAT_KEYS = frozenset({
        "yuan", "reserved_yuan", "free_yuan", "unknown_yuan", "confirmed_yuan",
        "day_free_yuan", "day_unknown_yuan", "day_confirmed_yuan", "day_reserved_yuan",
    })
    _SPLIT_DEFAULTS = (
        ("reserved_calls", 0),
        ("reserved_yuan", 0.0),
        ("free_calls", 0),
        ("free_yuan", 0.0),
        ("unknown_calls", 0),
        ("unknown_yuan", 0.0),
        ("confirmed_calls", 0),
        ("confirmed_yuan", 0.0),
    )

    def __init__(self, path: Path):
        self.path = Path(path)
        self.data: dict[str, Any] = {
            "version": STATE_VERSION, "trial": self.NAME, "calls": 0, "yuan": 0.0,
            "reserved_calls": 0, "reserved_yuan": 0.0,
            "free_calls": 0, "free_yuan": 0.0,
            "unknown_calls": 0, "unknown_yuan": 0.0,
            "confirmed_calls": 0, "confirmed_yuan": 0.0,
            "keywords": {}, "pages": {}, "rounds": {}, "failures": [], "balance": [],
            "top": {},
        }

    @classmethod
    def load(cls, path: Path) -> "State":
        state = cls(path)
        if not state.path.exists():
            return state
        try:
            data = json.loads(state.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            # 读不懂就停，绝不当成「一分钱没花过」重新开始——那等于把上限清零。
            raise StateError(
                f"进度文件读不懂（{type(exc).__name__}）：{state.path}。"
                "里面记着这次试跑已经花了多少，不能当它不存在。"
                "确认不要了再手工删掉它") from exc
        state.adopt(data, str(state.path), "换一个 --state-dir")
        return state

    def adopt(self, data: Any, where: str, remedy: str = "") -> None:
        """把读回来的那份账本收下——先看它是不是这次试跑的、形状对不对。
        本地文件和存在登记表 base 里的那份（见 trial.py）用同一道检查。"""
        if not isinstance(data, dict) or data.get("trial") != self.NAME \
                or data.get("version") != STATE_VERSION:
            raise StateError(f"进度文件不是这次试跑的（{where}）"
                             + (f"，{remedy}" if remedy else ""))
        has_split = any(k in data for k, _d in self._SPLIT_DEFAULTS)
        data.setdefault("rounds", {})     # 早先存的进度文件没有这一项
        data.setdefault("top", {})        # 2026-11-25 之前存的也没有这一项
        for key, default in self._SPLIT_DEFAULTS:
            data.setdefault(key, default)
        for key, default in self.data.items():
            val = data.get(key)
            if isinstance(default, bool):
                ok = isinstance(val, bool)
            elif key in self._FLOAT_KEYS:
                ok = isinstance(val, (int, float)) and not isinstance(val, bool)
            elif isinstance(default, int):
                ok = isinstance(val, int) and not isinstance(val, bool)
            else:
                ok = isinstance(val, type(default))
            if not ok:
                raise StateError(f"进度文件里「{key}」的形状不对（{where}）")
        if not has_split and (int(data.get("calls") or 0) > 0 or float(data.get("yuan") or 0.0) > 0.0):
            # 旧版账本未记录分项状态：不伪造供应商确认回执，已占用金额如实归入结果未知（待核）。
            legacy_calls = max(0, int(data.get("calls") or 0))
            legacy_free = (
                max(0, int(data.get("day_free") or 0))
                if isinstance(data.get("day_free"), int) and not isinstance(data.get("day_free"), bool)
                else 0
            )
            data["free_calls"] = min(legacy_calls, legacy_free)
            if data["free_calls"] > 0:
                unit_price = providers.get_provider(providers.TIKHUB).yuan_per_call("xhs", providers.SEARCH)
                unit_minor = balance_mod.to_minor_amount(unit_price, is_charge=unit_price > 0)
                data["free_yuan"] = round(balance_mod.from_minor_amount(data["free_calls"] * unit_minor), 6)
            data["unknown_calls"] = max(0, legacy_calls - data["free_calls"])
            data["unknown_yuan"] = round(max(0.0, float(data.get("yuan") or 0.0)), 6)
        self.data = data

    def save(self) -> None:
        """原子写：先写旁边的临时文件再换名，断电也不会留下半份账本。"""
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(self.data, handle, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, self.path)

    # —— 账本 ——

    @staticmethod
    def _add_amount(current: Any, delta: float) -> float:
        minor = balance_mod.to_minor_amount(current) + balance_mod.to_minor_amount(delta, is_charge=delta > 0)
        return round(balance_mod.from_minor_amount(minor), 6)

    @staticmethod
    def _sub_amount(current: Any, delta: float) -> float:
        minor = max(
            0,
            balance_mod.to_minor_amount(current) - balance_mod.to_minor_amount(delta, is_charge=delta > 0),
        )
        return round(balance_mod.from_minor_amount(minor), 6)

    @property
    def calls(self) -> int:
        return int(self.data["calls"])

    @property
    def yuan(self) -> float:
        return float(self.data["yuan"])

    def blocked(self, price: float) -> str:
        """再发一个请求会不会过线。空串 = 可以发；否则是停下来的原因。"""
        if self.calls + 1 > MAX_CALLS:
            return f"次数上限到了：已经发了 {self.calls} 次，上限 {MAX_CALLS} 次"
        if self.yuan + price > MAX_YUAN + 1e-9:
            return (f"金额上限到了：已经记了 ¥{self.yuan:.2f}，再发一次（¥{price:.3f}）"
                    f"会超过 ¥{MAX_YUAN:.0f}")
        return ""

    def charge(self, price: float) -> None:
        self.data["calls"] = self.calls + 1
        self.data["yuan"] = self._add_amount(self.yuan, price)
        self.data["reserved_calls"] = int(self.data.get("reserved_calls") or 0) + 1
        self.data["reserved_yuan"] = self._add_amount(self.data.get("reserved_yuan", 0.0), price)

    def refund(self, price: float) -> None:
        self.data["calls"] = max(0, self.calls - 1)
        self.data["yuan"] = self._sub_amount(self.yuan, price)
        self.data["reserved_calls"] = max(0, int(self.data.get("reserved_calls") or 0) - 1)
        self.data["reserved_yuan"] = self._sub_amount(self.data.get("reserved_yuan", 0.0), price)

    def waive(self, price: float) -> None:
        """TikHub 写明这一次不扣费（`not_charged`）：只退钱，次数照算。和 `refund` 不一样——
        请求真的到了对方那边，按次数的上限（试跑 280 次、日检每个词一天 6 次）还得管着重试。"""
        self.data["yuan"] = self._sub_amount(self.yuan, price)
        self.data["reserved_calls"] = max(0, int(self.data.get("reserved_calls") or 0) - 1)
        self.data["reserved_yuan"] = self._sub_amount(self.data.get("reserved_yuan", 0.0), price)
        self.data["free_calls"] = int(self.data.get("free_calls") or 0) + 1
        self.data["free_yuan"] = self._add_amount(self.data.get("free_yuan", 0.0), price)

    def settle_confirmed(self, price: float) -> None:
        """响应确认进入供应商计费层（HTTP 2xx 且无免单声明）：从在途预留转入确认实扣。"""
        self.data["reserved_calls"] = max(0, int(self.data.get("reserved_calls") or 0) - 1)
        self.data["reserved_yuan"] = self._sub_amount(self.data.get("reserved_yuan", 0.0), price)
        self.data["confirmed_calls"] = int(self.data.get("confirmed_calls") or 0) + 1
        self.data["confirmed_yuan"] = self._add_amount(self.data.get("confirmed_yuan", 0.0), price)

    def settle_unknown(self, price: float) -> None:
        """请求已发出但未获确认计费回执（超时/连接中断/限流/未写明免单的错误）：预算保留占用，账目单列待核。"""
        self.data["reserved_calls"] = max(0, int(self.data.get("reserved_calls") or 0) - 1)
        self.data["reserved_yuan"] = self._sub_amount(self.data.get("reserved_yuan", 0.0), price)
        self.data["unknown_calls"] = int(self.data.get("unknown_calls") or 0) + 1
        self.data["unknown_yuan"] = self._add_amount(self.data.get("unknown_yuan", 0.0), price)

    def kept_pages_count(self, round_prefix: str = "") -> int:
        """账本里有效入库（非 unreadable）的页数。"""
        prefix = f"{round_prefix}|" if round_prefix and not round_prefix.endswith("|") else round_prefix
        return sum(
            1 for k, v in self.data["pages"].items()
            if (not prefix or str(k).startswith(prefix)) and isinstance(v, dict) and not unreadable(v)
        )

    def cost_ledger(
        self,
        *,
        kept_items: Optional[int] = None,
        service: str = "linkcheck.search_trial",
    ) -> dict[str, Any]:
        """导出标准化费用与覆盖分类账（CNY，不含词原文、笔记 ID 或任何密钥）。"""
        kept = self.kept_pages_count() if kept_items is None else max(0, int(kept_items))
        return balance_mod.build_spend_ledger(
            attempts=self.calls,
            reserved=self.data.get("reserved_yuan", 0.0),
            reserved_calls=int(self.data.get("reserved_calls") or 0),
            explicit_free=int(self.data.get("free_calls") or 0),
            explicit_free_amount=self.data.get("free_yuan", 0.0),
            unknown_pending=self.data.get("unknown_yuan", 0.0),
            unknown_pending_calls=int(self.data.get("unknown_calls") or 0),
            confirmed_spend=self.data.get("confirmed_yuan", 0.0),
            confirmed_calls=int(self.data.get("confirmed_calls") or 0),
            kept_items=kept,
            currency=balance_mod.CURRENCY_CNY,
            service=service,
            provider=self.data.get("month_provider", providers.TIKHUB),
        ).to_dict()

    # —— 词的编号 ——

    def number(self, digest: str) -> Optional[int]:
        value = self.data["keywords"].get(digest)
        return value if isinstance(value, int) else None

    def register(self, words: list[str], *, live_only: bool = False) -> str:
        """给这次读到的词编号（已经有号的不变）。返回空串 = 好了；否则是拒跑的原因。

        **先数再记**：加上新词会超过 15 个就一个都不记——记了一半再拒，下次这几个
        没查过的词还占着名额。

        `live_only`（2026-12-13 加，试跑用）：名额只数这一次表里有的词。表里已经删掉的词
        不占名额（owner 12-13：「现在没有的词也会占名额」）；它们查过的页和花的钱照样记在
        账本里，钱由 `blocked` 的总上限（次数 / 金额）管着，不靠词数。不给就和以前一样，
        账本里编过号的词都算。
        """
        fresh = [keyword_hash(w) for w in words]
        live = len(set(fresh))
        fresh = [d for i, d in enumerate(fresh)
                 if d not in self.data["keywords"] and d not in fresh[:i]]
        total = live if live_only else len(self.data["keywords"]) + len(fresh)
        if total > MAX_KEYWORDS:
            return (f"词太多了：这次试跑最多 {MAX_KEYWORDS} 个不同的词，"
                    + (f"表里现在有 {total} 个。" if live_only else
                       f"已经查过的加上表里新出现的一共 {total} 个。")
                    + f"上限（{MAX_CALLS} 次 / ¥{MAX_YUAN:.0f}）是按 {MAX_KEYWORDS} 个词算的，"
                    "多一个都装不下——把「搜索关键词」里多出来的词删掉再跑")
        for digest in fresh:
            self.data["keywords"][digest] = len(self.data["keywords"]) + 1
        return ""

    # —— 页 ——

    @staticmethod
    def page_key(round_name: str, digest: str, page: int) -> str:
        return f"{round_name}|{digest}|{page}"

    def page(self, round_name: str, digest: str, page: int) -> Optional[dict]:
        """拿到过的那一页；没有就是 None。读不懂的页（见 `unreadable`）也当没有：现在不会
        再存这种页，这里是防着进度文件里已经有一份——当没有，下次跑才会重新拿。
        翻不下去的第 1 页（见 `sessionless`）只认存的时候记了 `nosid` 的（`_run_round` 有意留下的）；
        没记的（早先的、手改的）照旧当没有。"""
        value = self.data["pages"].get(self.page_key(round_name, digest, page))
        if not isinstance(value, dict) or unreadable(value):
            return None
        round_ = ROUNDS.get(round_name)
        if page == 1 and round_ is not None and round_.pages > 1 and sessionless(value) \
                and not value.get("nosid"):
            return None
        return value

    # —— 每一轮是哪一刻跑的 ——

    def mark_round(self, round_name: str, at: float, digests: list[str]) -> None:
        """记下这一轮是哪一刻跑的、定下来查哪几个词（只有哈希）。"""
        self.data["rounds"][round_name] = {"at": int(at), "kw": list(digests)}

    def selection(self, round_name: str) -> tuple[list[str], bool]:
        """这一轮算哪几个词 →（词的哈希, 是不是当时记下来的）。

        记过就用记的那份（`rounds[轮]["kw"]`）——包括第 1 页失败、一页都没拿到的词。
        早先的进度文件没记：退回「这一轮里留下过痕迹的词」（有页，或者有失败记录），
        按编号排。只认编过号的词。
        """
        entry = self.data["rounds"].get(round_name)
        stored = entry.get("kw") if isinstance(entry, dict) else None
        if isinstance(stored, list) and all(isinstance(d, str) for d in stored):
            seen: list[str] = []
            for digest in stored:
                if digest not in seen and self.number(digest) is not None:
                    seen.append(digest)
            return seen, True
        touched = {k.split("|")[1] for k in self.data["pages"]
                   if k.startswith(f"{round_name}|") and k.count("|") == 2}
        touched |= {str(f.get("kw")) for f in self.data["failures"]
                    if isinstance(f, dict) and f.get("round") == round_name}
        known = sorted((self.number(d), d) for d in touched if self.number(d) is not None)
        return [d for _n, d in known], False

    def round_at(self, round_name: str) -> float:
        """这一轮的观察时刻：最近一次跑它是哪一刻。没查到的词（第 1 页失败、上限先到）
        没有自己的第 1 页时间，帖龄就按这个算。早先的进度文件没记，退回这一轮里
        最晚的那一页 / 那一次失败的时间；都没有就是 0。"""
        entry = self.data["rounds"].get(round_name)
        if isinstance(entry, dict) and isinstance(entry.get("at"), (int, float)) \
                and entry["at"] > 0:
            return float(entry["at"])
        prefix = f"{round_name}|"
        stamps = [v.get("at") for k, v in self.data["pages"].items()
                  if k.startswith(prefix) and isinstance(v, dict)]
        stamps += [f.get("at") for f in self.data["failures"]
                   if isinstance(f, dict) and f.get("round") == round_name]
        return float(max((s for s in stamps if isinstance(s, (int, float))), default=0))

    def keep_page(self, round_name: str, digest: str, page: int,
                  data: dict[str, Any], at: float, *, nosid: bool = False, word: str = "") -> dict:
        """留下一页。`nosid`：第 1 页有笔记、没给翻页的值，有意留下（后面的页翻不了）。
        `word`：搜的那个词，翻页的值在哪一层（`sat`）里正好是这个词的那一段写成「<键>」（见 `_scrub_path`）。"""
        notes = [n for n in data.get("notes") or [] if isinstance(n, dict)]
        record = {
            "at": int(at),
            "ids": [str(n.get("note_id") or "") for n in notes],
            "ads": [i for i, n in enumerate(notes) if n.get("ad")],
            "items": int(data.get("items") or 0),
            "other": int(data.get("other_items") or 0),
            "types": dict(data.get("model_types") or {}),
            "keys": list(data.get("item_keys") or []),
            "sid": {k: str(data[k]) for k in SESSION_KEYS if data.get(k)},
        }
        if "page_token" in data:
            record["sdx"] = True
            record["sid"] = {"page_token": data["page_token"]} if data["page_token"] else {}
        if nosid:
            record["nosid"] = True
        at_ = data.get("session_at")
        # 只记第 1 页的（翻页用的就是第 1 页给的值）。第 2 页起发了那两个值，外层信封回显请求的
        # `params` 里就有，回答别处没再给的话往深里找会找到这份回显，记下来就成了「在 params 找到的」。
        if page == 1 and isinstance(at_, str) and record["sid"] \
                and at_ not in providers.SEARCH_SESSION_USUAL:
            record["sat"] = _scrub_path(at_, word)[:200]
        self.data["pages"][self.page_key(round_name, digest, page)] = record
        round_ = ROUNDS.get(round_name)
        if page == 1 and round_ is not None and round_.sort == SORT_DEFAULT:
            self._keep_top(round_name, digest, notes, data, at)
        return record

    def drop_later(self, round_name: str, digest: str) -> int:
        """扔掉这个词第 2 页起已经拿到的页，返回扔了几页。第 1 页重拿到了才用（见 `_run_round`）：
        后面那几页是上一次搜索翻出来的，和新的第 1 页拼在一起，名次会错（同一篇排两次、或者哪篇
        两头都没排上），还会被当成「查全了」。扔了就当没拿到，下面用新给的翻页值重拿；重拿没成，
        这个词就是「没查全」，不会拿旧页凑。"""
        prefix = f"{round_name}|{digest}|"
        old = [key for key in self.data["pages"]
               if key.startswith(prefix) and key != self.page_key(round_name, digest, 1)]
        for key in old:
            del self.data["pages"][key]
        return len(old)

    def _keep_top(self, round_name: str, digest: str, notes: list[dict[str, Any]],
                  data: dict[str, Any], at: float) -> None:
        """这个词按综合排序的第 1 页：排在前面的笔记留下给人看的几样，盖掉上一次的。
        「最新」那一轮不算——那是刚发的帖子，不是排在前面的。广告不算，名次只在自然结果里数。"""
        kept: list[dict[str, Any]] = []
        seen: set[str] = set()
        for note in notes:
            note_id = str(note.get("note_id") or "")
            if note.get("ad") or not note_id or note_id in seen:
                continue
            seen.add(note_id)
            entry: dict[str, Any] = {"id": note_id, "rank": len(seen)}
            detail = note.get("detail")
            if isinstance(detail, dict):
                entry.update((k, str(v)) for k, v in detail.items() if k in TOP_FIELDS and v)
            kept.append(entry)
            if len(kept) >= TOP_KEEP:
                break
        self.data["top"][digest] = {"round": round_name, "at": int(at), "notes": kept,
                                    "keys": [str(k) for k in data.get("note_keys") or []][:80]}

    def note_failure(self, round_name: str, digest: str, page: int,
                     kind: str, http: Optional[int], at: float,
                     shape: Optional[dict[str, Any]] = None) -> None:
        entry = {"round": round_name, "kw": digest, "page": page,
                 "kind": kind, "http": http, "at": int(at)}
        if shape:
            # 读不懂的页：留下条目的类型和键名（只有名字，没有内容），好知道该怎么改。
            entry["items"] = int(shape.get("items") or 0)
            entry["types"] = dict(shape.get("model_types") or {})
            entry["keys"] = list(shape.get("item_keys") or [])
        self.data["failures"].append(entry)


def unreadable(page: dict[str, Any]) -> bool:
    """这一页有条目、却一条笔记 ID 都没认出来——是没读懂，不是到底了。
    两种形状都认：归一化后的（`notes`）和进度文件里的（`ids`）。"""
    ids = page.get("ids") if "ids" in page else page.get("notes")
    return not ids and int(page.get("items") or 0) > 0


def sessionless(page: dict[str, Any]) -> bool:
    """这一页有笔记、却没给翻页要回传的两个会话值里的任何一个——后面的页翻不了。
    只对第 1 页有意义。两种形状都认：归一化后的和进度文件里的（`sid`）。"""
    if "page_token" in page:
        return bool(page.get("notes")) and not page["page_token"]
    if "ids" in page:
        return bool(page.get("ids")) and not page.get("sid")
    return bool(page.get("notes")) and not any(page.get(k) for k in SESSION_KEYS)


def first_only(round_: Round, record: Optional[dict]) -> bool:
    """这个词的第 1 页是有意留下的「没给翻页的值」那种：后面的页翻不了，这一轮只看第 1 页。"""
    return (round_.pages > 1 and isinstance(record, dict) and bool(record.get("nosid"))
            and bool(record.get("ids")))


def _scrub_shape(shape: Any, word: str) -> Any:
    """只有键名的样子里，键名正好是搜的那个词的（对方拿词当键）也写成「<键>」。
    键名本来就只剩字母、数字、下划线，中文的词到不了这儿；这是防着拉丁字母的词。"""
    folded = word.strip().casefold()
    if isinstance(shape, dict):
        return {(providers.MASKED_KEY if folded and str(k).casefold() == folded else k):
                _scrub_shape(v, word) for k, v in shape.items()}
    return shape


def _scrub_path(path: str, word: str) -> str:
    """「data.data.items[0].note」这样的一串里，正好是搜的那个词的那一段也写成「<键>」（同 `_scrub_shape`：
    对方拿词当键、又在那下面给了翻页的值时，原来这一串照原样进报告；codex review on linkcheck#122）。"""
    folded = word.strip().casefold()
    if not folded:
        return path
    return "".join(providers.MASKED_KEY if part.casefold() == folded else part
                   for part in re.split(r"(\.|\[\d+\])", path))


# ---------- 发请求 ----------


Send = Callable[[providers.Request, float], transport.Response]


def _send_once(request: providers.Request, timeout: float) -> transport.Response:
    """发**一个** HTTP 请求。不用传输层自带的三次重试：每一个请求发之前都得先过账本。"""
    return transport.request_with_retry(request.method, request.url, request.headers,
                                        request.body, timeout=timeout, attempts=1)


@dataclass
class RunResult:
    round: str
    fetched: int = 0          # 这次新拿到的页（有效入库）
    reused: int = 0           # 进度文件里已经有、没再花钱的页
    failed: int = 0           # 这次没拿到的页
    requests: int = 0         # 这次发出去的 HTTP 请求（进账的，TikHub 写明不扣费的也算一次）
    yuan: float = 0.0         # 这次记的钱（实扣 + 结果未知待核；TikHub 写明不扣费的不在里面）
    todo: int = 0             # 这一轮还没拿到的页（停下来时）
    stopped: str = ""         # 非空 = 中途停了，原因
    free: int = 0             # 这次的请求里，TikHub 在 HTTP 400 的回答里写明不扣费、没记钱的
    failed_400: int = 0       # 这次没拿到的页里，回的是 HTTP 400 的
    no_session: int = 0       # 这次第 1 页有笔记、却没给翻页的值（留下了，后面的页翻不了）的词
    free_yuan: float = 0.0    # 明确免单已退回的预留金额（不计为节省）
    unknown_calls: int = 0    # 结果未知（超时/中断/未写明免单的非 2xx）的请求数（待核）
    unknown_yuan: float = 0.0
    confirmed_calls: int = 0  # 确认进入供应商计费层（HTTP 2xx 且无免单声明）的请求数（实扣）
    confirmed_yuan: float = 0.0

    provider: str = providers.TIKHUB

    @property
    def clean(self) -> bool:
        return not self.stopped and not self.failed

    def cost_ledger(self, *, service: str = "linkcheck.search_trial") -> dict[str, Any]:
        return balance_mod.build_spend_ledger(
            attempts=self.requests,
            reserved=0.0,
            reserved_calls=0,
            explicit_free=self.free,
            explicit_free_amount=self.free_yuan,
            unknown_pending=self.unknown_yuan,
            unknown_pending_calls=self.unknown_calls,
            confirmed_spend=self.confirmed_yuan,
            confirmed_calls=self.confirmed_calls,
            kept_items=self.fetched,
            currency=balance_mod.CURRENCY_CNY,
            service=service,
            provider=self.provider,
        ).to_dict()


def record_balance_reconciliation(
    round_name: str,
    result: RunResult,
    *,
    at: int,
    balance_delta_usd: Optional[float] = None,
    balance_before_usd: Optional[float] = None,
    balance_after_usd: Optional[float] = None,
    usd_to_cny: Optional[float] = None,
) -> dict[str, Any]:
    """生成试跑/日检单轮的共享账户余额对账条目（保留旧字段，附加去重归因，零密钥、零原始余额）。"""
    if balance_delta_usd is None and (balance_before_usd is None or balance_after_usd is None):
        raise ValueError("either balance_delta_usd or both balance_before_usd/balance_after_usd required")
    rate = providers.usd_to_cny() if usd_to_cny is None else float(usd_to_cny)
    recon = balance_mod.reconcile_shared_balance(
        balance_delta=balance_delta_usd,
        balance_before=balance_before_usd,
        balance_after=balance_after_usd,
        local_ledger=result.cost_ledger(service="linkcheck.search_trial"),
        account_currency=balance_mod.CURRENCY_USD,
        usd_to_cny=rate,
        shared_account=True,
        provider=providers.TIKHUB,
        window_end=int(at),
    )
    drop_val = (
        float(balance_delta_usd)
        if balance_delta_usd is not None
        else float(balance_before_usd) - float(balance_after_usd)
    )
    return {
        "round": round_name,
        "requests": result.requests,
        "drop_usd": round(drop_val, 4),
        "at": int(at),
        "currency": balance_mod.CURRENCY_USD,
        "confirmed_spend_usd": round(float(recon["local_confirmed_spend"]), 4),
        "unknown_pending_usd": round(float(recon["local_unknown_pending"]), 4),
        "explicit_free": int(recon["local_explicit_free"]),
        "kept_items": int(recon["local_kept_items"]),
        "external_or_unattributed_usd": (
            None if recon["external_or_unattributed_spend"] is None
            else round(float(recon["external_or_unattributed_spend"]), 4)
        ),
        "total_deduplicated_usd": round(float(recon["total_deduplicated_spend"]), 4),
        "pending_status": recon["pending_status"],
        "status": recon["status"],
    }


# TikHub 回 400 时自己写的「这一次不扣费」（2026-11-28、2026-12-09 见过的原文是「请求失败，请重试……
# 本次请求不会被扣费」，英文版是「… will not be charged」）。
NOT_CHARGED = ("不会被扣费", "不会扣费", "不扣费", "not be charged", "will not be charged")


def not_charged(response: Any) -> bool:
    """这一次是不是 HTTP 400、而且 TikHub 在错误信封的那句话（`message_zh` / `message`）里写明这一次
    不扣费。只认这两格：回答别处可能原样带着发过去的词（词是表里人填的，里面有「不扣费」也不能当成
    免费），不是 JSON 的回答也不认——认错了就是少记钱。只看对方的原话，不往日志里打。"""
    if getattr(response, "status", None) != 400:
        return False
    try:
        payload = json.loads(getattr(response, "body", "") or "")
    except (TypeError, ValueError):
        return False
    if not isinstance(payload, dict):
        return False
    envelope = payload.get("detail") if isinstance(payload.get("detail"), dict) else payload
    said = " ".join(v for v in (envelope.get("message_zh"), envelope.get("message"))
                    if isinstance(v, str)).lower()
    return any(phrase in said for phrase in NOT_CHARGED)


def select(round_: Round, available: list[str],
           state: State) -> tuple[list[str], list[str], list[str]]:
    """这一轮查哪几个词 →（这一轮定下来的全部词, 这一次能查的, 这一次表里有却排不进的）。

    `available` 是这一次读表读到的词（哈希，按编号排好）。规则只有一条，报告、演练、
    真跑、接着跑都用它：**一轮的词一旦定下就不换，只往空位里补**。

    - 以前跑这一轮时定下的词（见 `State.selection`）全都留着，不管这一次的表里有没有它；
    - 还有空位（这一轮最多 `round_.keywords` 个词），就按编号从这一次的词里补；
    - 补不进去的词这一轮不查——不然换一张表再跑一次，「最多 20 次」的那一轮就能
      查出第三、第四个词来，花的比这一轮说好的多。

    拿到过的页按「轮 + 词 + 页」记着，和这一次点了哪张表没关系，所以不会付第二次钱。
    纯函数，不改进度文件。
    """
    selection = list(state.selection(round_.name)[0])
    # 查全部词的轮（每轮 15 个）：表里已经删掉的词还留在定下来的词里（查过的页和钱照样记着），
    # 但不占空位，空位只数表里现在还有的（2026-12-13，和 `State.register(live_only=True)` 一起）。
    # 只查一部分词的轮（depth 只查 2 个）照旧按定下来的全部词数：那一轮的花费是按个数说好的。
    counting = (set(available) if round_.keywords >= MAX_KEYWORDS else None)
    for digest in available:
        taken = (len(selection) if counting is None
                 else sum(1 for d in selection if d in counting))
        if digest not in selection and taken < round_.keywords:
            selection.append(digest)
    now = [d for d in available if d in selection]
    left = [d for d in available if d not in selection]
    return selection, now, left


def stale_first(round_: Round, digest: str, state: State, now: Optional[float]) -> bool:
    """这个词的第 1 页放久了（超过 `SESSION_FRESH_SECONDS`）、后面还有页要拿：补之前要先重拿第 1 页，
    后面已经拿到的页也跟着重拿（见 `State.drop_later`）。

    只看这种情况：第 1 页有笔记、给了翻页的值（不是 `first_only`），后面有页没拿到、也没在
    中间翻到底。`now` 是 None 就一律不算（日检、报告、命令行都不传）。"""
    if now is None or round_.pages < 2:
        return False
    record = state.page(round_.name, digest, 1)
    if not record or not record.get("ids") or not record.get("sid") or first_only(round_, record):
        return False
    for page in range(2, round_.pages + 1):
        later = state.page(round_.name, digest, page)
        if later is None:
            break                         # 有页要补
        if not later.get("ids"):
            return False                  # 中间翻到底了，后面没有要补的
    else:
        return False                      # 都拿到了
    at = record.get("at")
    return isinstance(at, (int, float)) and now - float(at) > SESSION_FRESH_SECONDS


def plan(round_: Round, digests: list[str], state: State,
         now: Optional[float] = None) -> tuple[int, int]:
    """这一轮（最多还要发几页, 已经拿到几页）。按「每个词都翻满」算，是上界。
    `digests` 是要算的那几个词（调用方用 `select` 定好的，这里不再截）。
    第 1 页没给翻页的值、有意留下的词（`first_only`），后面的页翻不了，不算「还要发」。
    给了 `now`（试跑）：第 1 页放久了要重拿的词（`stale_first`）从第 1 页起整个重拿，按翻满算，
    它手上那几页不算「已经拿到」（跑的时候会扔掉、重新付钱拿）。"""
    have = need = 0
    for digest in digests:
        if stale_first(round_, digest, state, now):
            need += round_.pages
            continue
        ended = False
        for page in range(1, round_.pages + 1):
            record = state.page(round_.name, digest, page)
            if record is not None:
                have += 1
                ended = (not record.get("sid") if record.get("sdx") else
                         not record.get("ids") or (page == 1 and first_only(round_, record)))
            elif not ended:
                need += 1
    return need, have


def stuck(round_: Round, digests: list[str], state: State) -> int:
    """这一轮翻不了的页：第 1 页没给翻页的值、有意留下的词，后面那几页。再跑也拿不到，不算「还差」。"""
    return sum(round_.pages - 1 for digest in digests
               if first_only(round_, state.page(round_.name, digest, 1)))


def run_round(round_: Round, keywords: list[tuple[str, str]], state: State, api_key: str, *,
              send: Optional[Send] = None, sleep: Optional[Callable[[float], None]] = None,
              clock: Optional[Callable[[], float]] = None,
              log: Callable[[str], None] = print,
              timeout: float = 30.0, pace: Optional[float] = None,
              guard: Optional[Callable[[], str]] = None,
              budget: Optional[int] = None, refresh_stale: bool = False,
              stale_at: Optional[float] = None, search_provider: str = providers.TIKHUB) -> RunResult:
    """跑一轮。`keywords` 是按编号排好的 [(词的原文, 哈希)]。

    `refresh_stale`（试跑传 True）：第 1 页放久了、后面还有页要补的词（`stale_first`），
    先重拿第 1 页；拿到了就扔掉后面已经拿到的旧页，用新给的翻页值从第 2 页起重新翻。
    重拿第 1 页没成功的话，旧的那几页照样留着（它们是同一次搜索的，拼得起来）。
    `stale_at` 是拿哪一刻判断「放久了」：试跑传开跑前算 `budget` 的那一刻（`plan(now=...)` 用的同一个），
    跑到一半才放久的词这一次不重拿——重拿的次数不在 `budget` 里，发满了就停，后面的词一个都没查。
    不给就用开跑这一刻。

    `budget` 是这一次最多发几个请求（开跑前告诉人的那个「最多 N 次」）。失败重试、
    限流重试的那一次也是一个进账的请求，也算在里面：发满了就停，差的页下次再补。
    不给就只受总上限管。

    `guard` 是每发一个付费请求之前多问的一句「还能不能发」（空串 = 能；否则是停下来的
    原因）。账本存在登记表 base 里的时候用它看租约还在不在自己手里（见 trial.py）。
    账本存不上（`state.save()` 抛 `StateError`）就停：发之前存不上，这一次不发；
    发之后存不上，后面的都不发。

    日志里**不出现词的原文**（只说 K 几）、不出现地址、不出现对方回的错误正文
    ——这条命令可能跑在日志公开的地方。
    """
    provider = providers.get_provider(search_provider)
    price = provider.yuan_per_call("xhs", providers.SEARCH)
    # 在调用时才取默认值，不绑在参数上——绑死了测试就换不掉，一个限流用例能睡 5 秒。
    send = send or _send_once
    sleep = sleep or time.sleep
    clock = clock or time.time
    pace = PACE_SECONDS if pace is None else pace
    out = RunResult(round_.name, provider=provider.name)
    selection, chosen, left = select(round_, [digest for _word, digest in keywords], state)
    keywords = [(word, digest) for word, digest in keywords if digest in chosen]
    # 这一轮是哪一刻跑的、定下来查哪几个词：报告按记下的这份词来算，没查到的词
    # （第 1 页失败、上限先到）也在里面，帖龄按这一刻算（不发请求、不花钱）。
    state.mark_round(round_.name, clock(), selection)
    if left:
        log(f"  这一轮最多 {round_.keywords} 个词，已经定了 {len(selection)} 个；"
            f"表里另外 {len(left)} 个词这一轮不查")
    try:
        _run_round(round_, keywords, chosen, state, api_key, provider, price, out,
                   send, sleep, clock, log, timeout, pace, guard, budget,
                   (clock() if stale_at is None else stale_at) if refresh_stale else None)
    except StateError as exc:
        # 发完请求之后账本存不上：这一次的钱在发之前就记上、存好了，只是这一页没留住。
        # 不接着发——接着发的每一页都留不住，全是白花。
        out.stopped = f"账本存不上，停了：{exc}"
    out.todo = plan(round_, chosen, state)[0]
    return out


def repair_first_only(round_: Round, keywords: list[tuple[str, str]], state: State,
                      api_key: str, *, send: Optional[Send] = None,
                      sleep: Optional[Callable[[float], None]] = None,
                      clock: Optional[Callable[[], float]] = None,
                      log: Optional[Callable[[str], None]] = None,
                      timeout: float = 30.0, pace: Optional[float] = None,
                      guard: Optional[Callable[[], str]] = None) -> RunResult:
    """定向修复旧的第 1 页 `nosid` 记录：只重拿这些词的第 1 页一次。

    只接受账本里已经有 `nosid` 第 1 页的词；不翻第 2、3 页、不动其他词和其他页。
    新第 1 页有翻页会话值时盖掉旧的 `nosid` 页（后面的旧页一并扔掉），
    还是没有就按新的 `nosid` 页留下；请求失败时旧第 1 页原样保留。
    账本和普通请求一样先记后发，跑不完也不会少记。"""
    provider = providers.get_provider(providers.TIKHUB)
    price = provider.yuan_per_call("xhs", providers.SEARCH)
    send = send or _send_once
    sleep = sleep or time.sleep
    clock = clock or time.time
    log = log or (lambda _line: None)
    pace = PACE_SECONDS if pace is None else pace
    targets: list[tuple[str, str]] = []
    seen: set[str] = set()
    for word, digest in keywords:
        if digest in seen:
            raise ValueError("同一个词在修复目标里出现了两次")
        record = state.page(round_.name, digest, 1)
        if not first_only(round_, record):
            raise ValueError("只能修复账本里旧的第 1 页 nosid 记录")
        seen.add(digest)
        targets.append((word, digest))
    if not targets:
        raise ValueError("没有要定向修复的词")
    out = RunResult(round_.name, provider=provider.name)
    try:
        _run_round(round_, targets, [d for _w, d in targets], state, api_key, provider, price,
                   out, send, sleep, clock, log, timeout, pace, guard, None, None,
                   repair=set(seen))
    except StateError as exc:
        out.stopped = f"账本存不上，停了：{exc}"
    out.todo = plan(round_, [d for _w, d in targets], state)[0]
    return out


def _run_round(round_: Round, keywords: list[tuple[str, str]], chosen: list[str],
               state: State, api_key: str, provider: Any, price: float, out: RunResult,
               send: Send, sleep: Callable[[float], None], clock: Callable[[], float],
               log: Callable[[str], None], timeout: float, pace: float,
               guard: Optional[Callable[[], str]], budget: Optional[int] = None,
               stale_at: Optional[float] = None, repair: Optional[set[str]] = None) -> None:
    """`run_round` 的正文：一个词一个词、一页一页地拿。停下来的原因写在 `out.stopped`。
    `stale_at` 是 None 就不重拿放久了的第 1 页（没传 `refresh_stale`）。"""
    last_sent = [0.0]
    free = [False]                # 最近那一次：TikHub 写明不扣费（`not_charged`），钱没记

    def fetch(word: str, digest: str, page: int, session: dict) -> Optional[protocol.Result]:
        """拿一页。None = 整轮该停了（原因在 out.stopped）。"""
        request = provider.build(api_key, "xhs", providers.SEARCH, {
            "keyword": word, "page": page, "sort": round_.sort, **session})
        tries = 0
        while True:
            reason = state.blocked(price)
            if not reason and budget is not None and out.requests >= budget:
                reason = (f"这一轮说好最多发 {budget} 次，已经发满了"
                          "（有请求失败后重试过，重试的那一次也算次数）")
            reason = reason or (guard() if guard else "")
            if reason:
                out.stopped = reason
                return None
            # 先记账、存盘，再发：发出去之后进程被杀，这一次也在账上。
            state.charge(price)
            try:
                state.save()
            except StateError as exc:
                # 这一笔没存上，就不发：存不上还发，重启之后这次花的钱就不在账上了。
                state.refund(price)
                out.stopped = f"账本存不上，这一次没发：{exc}"
                return None
            wait = pace - (clock() - last_sent[0])
            if wait > 0:
                sleep(wait)
            response = send(request, timeout)
            last_sent[0] = clock()
            tries += 1
            # 只有传输层**明说没发出去**（建连那一步失败）才退账。别的 status 0
            # ——超时、被断开、读回答时的 TLS / 系统错误——都可能已经到了对方那边。
            unreached = response.status == 0 and bool(getattr(response, "not_sent", False))
            result = provider.parse("xhs", providers.SEARCH, response.status,
                                    response.content_type, response.body,
                                    response.request_id, api_key)
            sdx = provider.name == providers.SOCIALDATAX
            free[0] = not unreached and not sdx and not_charged(response)
            if unreached:
                # 建连失败：对方根本没收到，这一次不算。
                state.refund(price)
                state.save()
            elif free[0]:
                # 到了对方那边、回 400，对方写明这一次不扣费：钱不记，次数照算（按次数的上限照样管着重试）。
                # 不单独存：这一页回到下面，记失败时就存（下一次发之前一定存过）。日检的账本存在飞书里，
                # 多存一次是几趟飞书，5 分钟就更早用完。这中间断了，账上多记这一次的钱，往多了记。
                out.requests += 1
                out.free += 1
                out.free_yuan = State._add_amount(out.free_yuan, price)
                state.waive(price)
            elif 200 <= response.status < 300 and (not sdx or isinstance(result, protocol.Ok)):
                out.requests += 1
                out.yuan = State._add_amount(out.yuan, price)
                out.confirmed_calls += 1
                out.confirmed_yuan = State._add_amount(out.confirmed_yuan, price)
                state.settle_confirmed(price)
            else:
                out.requests += 1
                out.yuan = State._add_amount(out.yuan, price)
                out.unknown_calls += 1
                out.unknown_yuan = State._add_amount(out.unknown_yuan, price)
                state.settle_unknown(price)
            if isinstance(result, protocol.Ok):
                return result
            if result.kind in protocol.FATAL:
                out.stopped = (f"{provider.label} 的 Key 不对或被拦了" if result.kind is protocol.Failure.AUTH
                               else f"{provider.label} 余额不够了")
                state.note_failure(round_.name, digest, page, result.kind.value,
                                   result.http_status, clock())
                return None
            if unreached and tries >= 2:
                out.stopped = "连不上 TikHub（网络不通），这两次没算钱"
                return None
            if result.kind is protocol.Failure.RATE_LIMIT:
                if tries >= 2:
                    state.note_failure(round_.name, digest, page, result.kind.value,
                                       result.http_status, clock())
                    out.stopped = "被限流了两次，过一会儿再跑同一条命令接着来"
                    return None
                sleep(protocol.clamp_retry_after(
                    result.retry_after_seconds if result.retry_after_seconds is not None
                    else response.retry_after) or RATE_LIMIT_WAIT_SECONDS)
                continue
            if (result.kind is protocol.Failure.TRANSPORT and tries < 2
                    and result.code not in providers.CONTRACT_CODES):
                continue                  # 5xx、超时：再试一次（照样先过账本）
            return result

    for word, digest in keywords:
        number = state.number(digest) or 0
        session: dict[str, str] = {}
        refreshing = False                # 这个词的第 1 页这一次在重拿（放久了）
        repairing = bool(repair and digest in repair)

        def drop_old() -> None:
            """第 1 页重拿到了：后面的旧页扔掉（和 `state.save()` 一起存）。"""
            dropped = state.drop_later(round_.name, digest)
            if dropped:
                log(f"  K{number:02d} 第 1 页重拿到了：后面 {dropped} 页是上一次搜索翻的，扔掉，"
                    "用新给的翻页值重拿")

        used_tokens: set[str] = set()
        for page in range(1, round_.pages + 1):
            record = state.page(round_.name, digest, page)
            if page == 1 and repairing:
                log(f"  K{number:02d} 定向重拿第 1 页（只修翻页会话值，不动其他词和后面的页）")
                record = None
                refreshing = True
            elif page == 1 and stale_first(round_, digest, state, stale_at):
                hours = (clock() - float(record["at"])) / 3600
                log(f"  K{number:02d} 第 1 页是 {hours:.1f} 小时前拿的，后面还有页没拿到：翻页用的会话值多半"
                    "过期了，先重拿第 1 页，后面已经拿到的页也跟着重拿（同一次搜索的页才拼得到一起）")
                record = None             # 当没有：下面重拿，成功了盖掉旧的，失败了旧的还在
                refreshing = True
            if page > 1 and first_only(round_, state.page(round_.name, digest, 1)):
                # 第 1 页没给翻页的值（以前那一次留下的）：后面的页翻不了，不发、不记账。
                log(f"  K{number:02d} 第 1 页上次就没给翻页用的会话值，后面的页翻不了，不再发请求")
                break
            if record is None:
                if page > 1 and not session:
                    # 第 2 页起要回传第 1 页给的会话值；没给就不翻（翻了多半是白花钱）。
                    # 正常走不到这儿（没给会话值的第 1 页记了 `nosid`，上面就停了）；走到了也算没拿到。
                    out.failed += 1
                    log(f"  K{number:02d} 第 1 页没给翻页用的会话值，后面的页不翻；这个词没查全")
                    break
                result = fetch(word, digest, page, session if page > 1 else {})
                if result is None:
                    try:
                        state.save()
                    except StateError:
                        pass              # 停下来的原因已经写在 out.stopped 里了
                    return
                if isinstance(result, protocol.Err):
                    out.failed += 1
                    if result.http_status == 400:
                        out.failed_400 += 1
                    state.note_failure(round_.name, digest, page, result.kind.value,
                                       result.http_status, clock())
                    state.save()
                    # 只打固定的话：对方的原话、request_id 一个字都不打（日志是公开的）。
                    log(f"  K{number:02d} 第 {page} 页没拿到（{result.kind.value}"
                        f"{f'，HTTP {result.http_status}' if result.http_status else ''}），"
                        "这个词后面的页先不翻；再跑一次会补"
                        + ("（TikHub 写明这次不扣费，没记钱）" if free[0] else ""))
                    break
                if unreadable(result.data):
                    # 有条目、没有一条认得出笔记 ID：不留这一页（留了就成了「到底了」，
                    # 报告会把没读懂说成没搜到，而且以后再也不会重新拿）。
                    out.failed += 1
                    state.note_failure(round_.name, digest, page, UNREADABLE, None,
                                       clock(), shape=result.data)
                    state.save()
                    count = int(result.data.get("items") or 0)
                    if page == 1:
                        # 第 1 页就读不懂 = 返回的形状和我们猜的不一样，每个词都会这样。
                        # 现在就停：只花这一次的钱，不把 15 个词的第 1 页都搭进去。
                        out.stopped = (f"K{number:02d} 第 1 页返回了 {count} 条，却一条笔记 ID "
                                       "都认不出来（返回的形状和代码猜的不一样）。这不是「没搜到」，"
                                       "要先改代码才能接着查")
                        return
                    log(f"  K{number:02d} 第 {page} 页返回了 {count} 条，却一条笔记 ID 都认不出来，"
                        "这一页不算数（不是到底了）；这个词记成没查全")
                    break
                if provider.name == providers.SOCIALDATAX:
                    token = result.data.get("page_token")
                    if token and token in used_tokens:
                        out.failed += 1
                        state.note_failure(round_.name, digest, page, "repeated_cursor", None, clock())
                        state.save()
                        log(f"  K{number:02d} 第 {page} 页重复返回同一翻页令牌，未计入排名")
                        break
                if page == 1 and round_.pages > 1 and sessionless(result.data):
                    # 有笔记、却没给翻页用的会话值（2026-12-09 两个新词各三次都这样）：后面的页翻不了。
                    # 这一页**留下**，这个词这一轮只看第 1 页；不算失败，再跑也不再为它发请求——
                    # 以前不留、下次重拿，同样的第 1 页一次次付钱。回答只有键名的样子留一份，
                    # 好知道那两个值到底在哪（或者根本没给）。
                    at = clock()
                    state.keep_page(round_.name, digest, page, result.data, at, nosid=True, word=word)
                    if refreshing:
                        drop_old()        # 后面的页翻不了了，旧的也不留（留着也不算数，见 `listing`）
                    state.data["session_probe"] = {
                        "round": round_.name, "kw": digest, "at": int(at),
                        "items": int(result.data.get("items") or 0),
                        "shape": _scrub_shape(result.data.get("shape"), word)}
                    state.save()
                    out.fetched += 1
                    out.no_session += 1
                    log(f"  K{number:02d} 第 1 页没给翻页用的会话值：这一页留下了，后面的页翻不了，"
                        "这个词这一轮只看第 1 页")
                    break
                record = state.keep_page(round_.name, digest, page, result.data, clock(), word=word)
                if page == 1 and refreshing:
                    drop_old()
                if repairing:
                    probe = state.data.get("session_probe")
                    if (isinstance(probe, dict) and probe.get("round") == round_.name
                            and probe.get("kw") == digest):
                        state.data.pop("session_probe", None)
                state.save()
                out.fetched += 1
                if repairing:
                    break
            else:
                out.reused += 1
            if record.get("sdx"):
                # 过滤广告等卡片后即使是空页，也要按新令牌继续。
                session = dict(record.get("sid") or {})
                token = session.get("page_token")
                if not token or token in used_tokens:
                    break
                used_tokens.add(token)
                continue
            if page == 1:
                session = dict(record.get("sid") or {})
            if not record.get("ids"):
                break                     # 这一页一条条目都没有：到底了


# ---------- 报告：只有计数 ----------


def age_band(publish_ms: Optional[int], at_seconds: float, tz: timezone) -> str:
    """查的那一刻，这一篇发了几天——按日历日（表里日期列显示的那个时区）。
    只认表里填的「发布时间」，空着就是「发布时间空」，不拿笔记 ID 去猜。"""
    if publish_ms is None:
        return AGE_BANDS[3]
    try:
        published = datetime.fromtimestamp(publish_ms / 1000, tz=tz).date()
        seen = datetime.fromtimestamp(at_seconds, tz=tz).date()
    except (OverflowError, OSError, ValueError):
        return AGE_BANDS[3]
    days = (seen - published).days
    if days <= 3:
        return AGE_BANDS[0]
    return AGE_BANDS[1] if days <= 7 else AGE_BANDS[2]


def rank_band(rank: int) -> str:
    if rank <= 20:
        return FOUND_BANDS[0]
    if rank <= 40:
        return FOUND_BANDS[1]
    return FOUND_BANDS[2] if rank <= 60 else FOUND_BANDS[3]


@dataclass
class Listing:
    """一轮里一个词的结果单：自然结果按名次排好的笔记 ID。"""

    organic: list[str] = field(default_factory=list)
    paid: set[str] = field(default_factory=set)
    pages: int = 0             # 拿到了几页
    complete: bool = False     # 该翻的都翻了（翻满了，或者翻到底了）
    ended: bool = False        # 翻到了一条条目都没有的页
    at: float = 0.0            # 第一页是哪一刻拿的
    sizes: list[int] = field(default_factory=list)
    # 第 1 页没给翻页的值、有意留下的（`first_only`）：只有第 1 页，后面的页翻不了，`complete` 是 False。
    first_only: bool = False

    def rank(self, note_id: str) -> Optional[int]:
        try:
            return self.organic.index(note_id) + 1
        except ValueError:
            return None

    def result(self, note_id: str) -> tuple[str, Optional[int]]:
        """这一篇在这个词下面的结论 →（标签, 名次或 None）。

        名次只在自然结果里数；我们自己的帖子出现在付费位上不算搜到，单独记。
        「没搜到」只在该翻的页都翻了的时候说——缺了页就是「没查全」。
        """
        rank = self.rank(note_id)
        if rank is not None:
            return rank_band(rank), rank
        if not self.complete:
            # 页没翻全：不管它在已翻的页里是不是出现在付费位上，没翻的页里可能自然排上了，
            # 「只在付费位」和「没搜到」一样，要翻全了才能说。
            return INCOMPLETE, None
        return (PAID if note_id in self.paid else NOT_FOUND), None


def listing(round_: Round, digest: str, state: State) -> Listing:
    out = Listing()
    seen: set[str] = set()
    for page in range(1, round_.pages + 1):
        record = state.page(round_.name, digest, page)
        if record is None:
            return out
        out.pages += 1
        if page == 1:
            out.at = float(record.get("at") or 0)
        ids = [str(i) for i in record.get("ids") or []]
        ads = set(record.get("ads") or [])
        out.sizes.append(len(ids))
        if not ids and not record.get("sdx"):
            out.ended = out.complete = True
            return out
        for index, note_id in enumerate(ids):
            if index in ads:
                out.paid.add(note_id)
            elif note_id not in seen:
                seen.add(note_id)
                out.organic.append(note_id)
        if record.get("sdx") and not record.get("sid") and page < round_.pages:
            # 厂商的空令牌也可能表示无法翻页，缺席的笔记不得判成没搜到。
            out.first_only = page == 1
            return out
        if page == 1 and first_only(round_, record):
            # 第 1 页上的照常排档；不在第 1 页上的说不准（后面的页翻不了），是「没查全」。
            out.first_only = True
            return out
    out.complete = True
    return out


def _blank() -> dict[str, int]:
    return {"篇数": 0, **{label: 0 for label in RESULT_LABELS}}


# —— 标题对得上的笔记（2026-12-09 加，不花钱的自查）——
# 词是照着表里某篇帖子的标题抄的，搜出来却一篇都没对上：先看那个词自己的第 1 页里有没有一篇
# 标题和它对得上的笔记，有的话是不是表里的那一篇。
# 短的那一方至少几个字，「包含」才算对得上；更短的只认一模一样（两三个字的词到处都包含得到）。
TITLE_MATCH_MIN_CHARS = 6
# 去掉标点（P）、符号（S，表情也在里面）、空白（Z）、控制和格式字符（C）之外，表情后面跟着的
# 变体选择符、键帽那个圈也去掉（它们归在 M，跟着表情走）。
_EMOJI_TAILS = re.compile("[\ufe00-\ufe0f\u20e3\U000e0100-\U000e01ef]")


def plain_text(text: Any) -> str:
    """对标题用的写法：NFKC（全角半角归一）、不分大小写，去掉标点、符号、表情、空白、控制字符。"""
    folded = _EMOJI_TAILS.sub("", unicodedata.normalize("NFKC", str(text or "")).casefold())
    return "".join(ch for ch in folded if unicodedata.category(ch)[0] not in "PSZC")


def title_matches(word: str, title: str) -> bool:
    """一个词和一篇笔记的标题对不对得上：去掉标点这些之后一模一样，或者一个包含另一个、
    短的那个至少 `TITLE_MATCH_MIN_CHARS` 个字。"""
    a, b = plain_text(word), plain_text(title)
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    return len(short) >= TITLE_MATCH_MIN_CHARS and short in long_


def _title_check(state: State, numbered: list[tuple[int, str]], current: Collection[str],
                 text_of: dict[str, str], ours: dict[str, set[str]]
                 ) -> tuple[dict[str, Any], dict[str, int]]:
    """表里现在有、留着第 1 页排在前面那几篇（`top`）的词 →
    （{"K05": {"名次", "在表里"} / "没有" / "没拿到标题"}, {"K05": 有标题、对过的几篇}）。
    没有 `top` 的词不出现。对得上的有好几篇时，先挑表里的帖子（带着这个词的那几篇），
    没有表里的才挑名次最好的：不然排在前面的一篇同标题的别人的笔记，会把排在后面的表里那篇遮住。
    `text_of`：词的哈希 → 原词（只在内存里）；`ours`：词的哈希 → 带着这个词的帖子的笔记 ID。
    出来的东西里只有编号、名次、真假和个数：没有词、标题、笔记 ID。"""
    verdicts: dict[str, Any] = {}
    compared: dict[str, int] = {}
    for number, digest in numbered:
        word = text_of.get(digest)
        entry = (state.data.get("top") or {}).get(digest)
        if digest not in current or not word or not isinstance(entry, dict):
            continue
        titled = [n for n in entry.get("notes") or []
                  if isinstance(n, dict) and n.get("id") and n.get("title")]
        k = f"K{number:02d}"
        compared[k] = len(titled)
        if not titled:
            verdicts[k] = "没拿到标题"
            continue
        mine = ours.get(digest, set())
        hits = sorted((str(n["id"]) not in mine, int(n.get("rank") or 0)) for n in titled
                      if title_matches(word, str(n["title"])))
        if not hits:
            verdicts[k] = "没有"
            continue
        not_ours, rank = hits[0]
        verdicts[k] = {"名次": rank, "在表里": not not_ours}
    return verdicts, compared


def _comment_group(comments: Optional[int], floor: int) -> str:
    if comments is None:
        return "评论数没量到"
    return f"评论数到 {floor} 条" if comments >= floor else f"评论数不到 {floor} 条"


def _before_first(state: State, failure: dict[str, Any]) -> bool:
    """这条失败记的是第 2 页起，而且比这个词现在的第 1 页还早（第 1 页后来重拿过）。"""
    try:
        page = int(failure.get("page") or 0)
        first = state.page(str(failure.get("round")), str(failure.get("kw")), 1)
        return page > 1 and first is not None and float(failure.get("at") or 0) < float(first.get("at") or 0)
    except (TypeError, ValueError):
        return False


def build_report(state: State, posts: list[Post], *, tz: timezone,
                 comment_floor: int = 20, now: Optional[float] = None,
                 intake_info: Optional[Intake] = None,
                 current_words: Optional[Collection[str]] = None) -> dict[str, Any]:
    """进度文件 + 这次读到的帖子 → 报告（一个能直接 json.dump 的字典）。**纯函数。**

    里面只有计数：没有词、没有笔记 ID、没有链接。词用 K01 这样的编号。

    `current_words`（2026-12-09 加）：表里现在有的词（哈希；试跑传这一次读表读到、交给 `select`
    的那些）。给了的话：一轮定下来的词里表里已经删掉的，不进「按词」、不进这一轮的页数，
    只在那一轮下面说一句有几个（钱和请求照常是账本的总数）；另外加一块「标题对得上的笔记」。
    不给（None）就和以前一模一样。

    2026-12-09 加的几样（没有就不出现这个键）：
    一轮里 `页.翻不了`（第 1 页没给翻页的值、后面的页翻不了的页数，不在 `还差` 里）、
    `只看了第 1 页的词`（个数）、`翻页的值在哪一层找到的`（不在原来那两层时，只有键名和下标）、
    `第 1 页没给翻页的值时的样子`（`session_probe` 的只有键名的样子）、`表里已经删掉的词`（["K01"…]）；
    「按词」每一行的 `只看了第 1 页`；整份的 `表里已经删掉的词`（个数）、`标题对得上的笔记`
    （{"K05": {"名次", "在表里"} / "没有" / "没拿到标题"}）和 `第 1 页对了几篇`（{"K05": 有标题、对过的篇数}）。

    怎么对：每一篇帖子带着它那张表的全部词（`Post.keywords`）。一轮里，它和这一轮
    定下来的、属于它那张表的**每一个**词都对一遍；

    * 至少在一个词下面出现（自然结果）= 搜到，档位取名次最好的那一个；
    * 一个词下面都没有，而且这些词该翻的页都翻了 = 没搜到；
    * 一个词下面都没有，但有词没查全（包括一页都没拿到、这一轮没查过）= 没查全，说不准；
    * 只在付费位出现：它那张表的词都查全了才记「付费位」，否则也是没查全。
    """
    # 同一篇帖子在两张表里都有：算一篇，词取两张表的合起来。
    merged: dict[str, Post] = {}
    words_of: dict[str, list[str]] = {}
    for post in posts:
        merged.setdefault(post.note_id, post)
        mine = words_of.setdefault(post.note_id, [])
        for word in post.keywords:
            digest = keyword_hash(word)
            if digest not in mine:
                mine.append(digest)
    by_word: dict[str, list[Post]] = {}
    for note_id, digests in words_of.items():
        for digest in digests:
            by_word.setdefault(digest, []).append(merged[note_id])
    numbered = sorted(((n, d) for d, n in state.data["keywords"].items()
                       if isinstance(n, int)))
    current = set(current_words) if current_words is not None else None
    probe = state.data.get("session_probe")
    probe = probe if isinstance(probe, dict) and probe.get("shape") else None
    rounds: dict[str, Any] = {}
    results: dict[str, dict[tuple[str, str], tuple[str, Optional[int]]]] = {}

    for round_ in ROUNDS.values():
        selected, recorded = state.selection(round_.name)
        if not selected and round_.name not in state.data["rounds"]:
            continue                      # 这一轮没跑过
        round_at = state.round_at(round_.name) or (now if now is not None else time.time())
        # 这一轮算哪几个词：跑的时候记下的那一份（`select` 定的），不多不少——
        # 第 1 页失败、一页都没拿到的词也在里面；没被选中的词不在。
        # 早先的进度文件没记：留下过痕迹的词（有页或有失败记录）都算，再从前往后补到
        # 这一轮该查的个数（上限先到、还没轮到的词没有痕迹，别让它下面的帖子消失）。
        # 这是推的，报告里会说。
        chosen = [(state.number(d) or 0, d) for d in selected]
        if not recorded:
            for pair in numbered:
                if len(chosen) >= round_.keywords:
                    break
                if pair not in chosen:
                    chosen.append(pair)
        chosen.sort()
        # 本来就只查一部分词的轮（depth 只查 2 个）定满了没有，按定下来的全部词算（删掉的也算）。
        by_design = round_.keywords < MAX_KEYWORDS and len(chosen) >= round_.keywords
        gone: list[int] = []
        if current is not None:
            # 表里已经删掉的词：拿到过的页还在账本里，这份报告不列它、不数它的页。
            gone = [n for n, d in chosen if d not in current]
            chosen = [(n, d) for n, d in chosen if d in current]
        digests = [d for _n, d in chosen]
        listings = {d: listing(round_, d, state) for d in digests}
        by_age = {band: _blank() for band in AGE_BANDS}
        by_comments: dict[str, dict[str, int]] = {}
        per_word = []
        failed_words = {str(f.get("kw")) for f in state.data.get("failures") or []
                        if isinstance(f, dict) and f.get("round") == round_.name}
        results[round_.name] = {}
        sizes: list[int] = []
        types: dict[str, int] = {}
        keys: set[str] = set()
        deeper: set[str] = set()          # 翻页的值不在原来那两层、往深里找到的那几层
        ads = other = 0
        # 这一轮里每一篇帖子对出来的结果：{笔记 ID: [(词的哈希, 标签, 名次)]}。
        pairs: dict[str, list[tuple[str, str, Optional[int]]]] = {}
        seen_ats: dict[str, float] = {}
        fetched_ats: list[float] = []     # 这一轮各词第 1 页是哪一刻拿的（有页的词才有）
        touched: set[str] = set()         # 这一轮里至少有一个词轮到它的帖子（含后来才发的）
        for number, digest in chosen:
            found = listings[digest]
            for page in range(1, found.pages + 1):
                record = state.page(round_.name, digest, page) or {}
                if record.get("ids"):
                    sizes.append(len(record["ids"]))
                ads += len(record.get("ads") or [])
                other += int(record.get("other") or 0)
                keys.update(record.get("keys") or [])
                for kind, count in (record.get("types") or {}).items():
                    types[kind] = types.get(kind, 0) + int(count)
                if page == 1 and isinstance(record.get("sat"), str):
                    deeper.add(record["sat"])     # 只看第 1 页的（见 `keep_page`）
            row = {"词": f"K{number:02d}", "拿到几页": found.pages,
                   "看了前几位": len(found.organic), "查全了": found.complete,
                   "翻到底了": found.ended, "帖子": _blank(), "按帖龄": {}}
            if found.first_only:
                row["只看了第 1 页"] = True
            if not found.pages and digest in failed_words:
                row["试过"] = True             # 这一轮试过、第 1 页没拿到；不是「还没轮到查」
            # 这个词在这一轮是哪一刻查的：有第 1 页就是拿到它的那一刻；一页都没拿到
            # （第 1 页失败了，或者上限先到、还没轮到它）就用这一轮跑的那一刻。
            seen_at = found.at if found.pages and found.at else round_at
            seen_ats[digest] = seen_at
            if found.pages and found.at:
                # 这个词的页是哪一刻拿的（2026-12-13 owner 试跑：报告看着像今天现查的，其实
                # K05 的页是几天前拿的，之后发的帖子根本不在那几页里）。只有时刻，不进别的。
                row["查的时刻"] = _moment_text(found.at, tz)
                fetched_ats.append(found.at)
            for post in by_word.get(digest, []):
                touched.add(post.note_id)
                if post.publish_ms is not None and post.publish_ms > seen_at * 1000:
                    # 那一刻这一篇还没发：它不在这个词当时对的那批帖子里。算进来的话
                    # 帖龄是负的，会被说成「3 天内、没搜到」。
                    if found.pages:
                        row["查之后才发的"] = row.get("查之后才发的", 0) + 1
                    continue
                # 一页都没拿到的词，这张表的帖子在它下面是「没查全」，不是不存在。
                label, rank = (found.result(post.note_id) if found.pages
                               else (INCOMPLETE, None))
                results[round_.name][(digest, post.note_id)] = (label, rank)
                pairs.setdefault(post.note_id, []).append((digest, label, rank))
                band = age_band(post.publish_ms, seen_at, tz)
                for bucket in (row["帖子"], row["按帖龄"].setdefault(band, _blank())):
                    bucket["篇数"] += 1
                    bucket[label] += 1
            per_word.append(row)
        # 表里现在有、这一轮却没查的词（多半是查完之后才加进表的）：它下面有没有这篇帖子
        # 不知道，所以别的词下面没搜到的帖子是「没查全」，不能说「没搜到」。
        # 例外是本来就只查一部分词的轮（depth 只查 2 个）定满了的时候：别的词不归这一轮管（见上面 `by_design`）。
        in_round = set(digests)
        unsearched: set[str] = set()
        # 一篇帖子一个结论：它那张表在这一轮查的每个词都对过了，合起来看。
        # 先后是：自然结果里搜到 > 没查全 > 只在付费位 > 没搜到。只在付费位、可还有词没查全的，
        # 说不准它在没查的地方是不是自然排上了，所以是「没查全」。
        for note_id, found_pairs in pairs.items():
            post = merged[note_id]
            labels = {label for _d, label, _r in found_pairs}
            missing = ([] if by_design else
                       [d for d in words_of[note_id] if d not in in_round])
            unsearched.update(missing)
            # 帖龄跟着「这个结论是哪一刻看到的」走。一轮隔了几天才续跑完的时候，同一篇帖子在
            # 不同的词下面是在不同帖龄查的：第 2 天在甲词下没搜到、第 5 天在乙词下搜到了，
            # 不能记成「3 天内搜到」。
            first_seen = min(seen_ats[d] for d, _l, _r in found_pairs)
            bands = {age_band(post.publish_ms, seen_ats[d], tz) for d, _l, _r in found_pairs}
            hits = sorted((seen_ats[d], rank) for d, _l, rank in found_pairs if rank is not None)
            if hits:
                # 搜到了：按最早搜到它的那一次算帖龄和名次。
                seen_at, rank = hits[0]
                label = rank_band(rank)
                band = age_band(post.publish_ms, seen_at, tz)
            else:
                band = age_band(post.publish_ms, first_seen, tz)
                if INCOMPLETE in labels or missing or len(bands) > 1:
                    # 各个词不是在同一个帖龄段查的：最早那一段里还有词没查，说不了「没搜到」。
                    label = INCOMPLETE
                else:
                    label = PAID if PAID in labels else NOT_FOUND
            group = _comment_group(post.comments, comment_floor)
            for bucket in (by_age[band], by_comments.setdefault(group, _blank())):
                bucket["篇数"] += 1
                bucket[label] += 1
        late = len(touched) - len(pairs)
        outside = len(merged) - len(touched)
        need, have = plan(round_, digests, state)
        pages_line: dict[str, Any] = {
            "计划": round_.pages * len(digests), "拿到": have, "还差": need,
            "失败过": sum(1 for f in state.data["failures"]
                       if f.get("round") == round_.name
                       and (current is None or f.get("kw") in in_round))}
        blocked = stuck(round_, digests, state)
        if blocked:
            pages_line["翻不了"] = blocked     # 第 1 页没给翻页的值：再跑也拿不到，不在「还差」里
        rounds[round_.name] = {
            "说明": round_.label,
            "词是当时记下的": recorded,
            "词数": len(digests),
            "每个词翻几页": round_.pages,
            "页": pages_line,
            "每页笔记数": ({"最少": min(sizes), "中位": statistics.median(sizes),
                         "最多": max(sizes)} if sizes else {}),
            "像广告位的条数": ads,
            "认不出笔记的条数": other,
            "查之后才发的帖子（不算）": late,
            "这一轮没查它那张表的词的帖子（不算）": outside,
            "表里有、这一轮没查的词": len(unsearched),
            "条目类型": dict(sorted(types.items())),
            "条目键名": sorted(keys),
            "按帖龄": by_age,
            "按评论数": dict(sorted(by_comments.items())),
            "按词": per_word,
        }
        block = rounds[round_.name]
        if fetched_ats:
            block["页是什么时候查的"] = {"最早": _moment_text(min(fetched_ats), tz),
                                  "最晚": _moment_text(max(fetched_ats), tz)}
        if gone:
            block["表里已经删掉的词"] = [f"K{n:02d}" for n in gone]
        first_only_words = sum(1 for d in digests if listings[d].first_only)
        if first_only_words:
            block["只看了第 1 页的词"] = first_only_words
        if deeper:
            block["翻页的值在哪一层找到的"] = sorted(deeper)
        if probe is not None and probe.get("round") == round_.name:
            block["第 1 页没给翻页的值时的样子"] = probe["shape"]

    stability: dict[str, Any] = {}
    base = results.get("first") or {}
    for name in ("repeat1", "repeat2"):
        again = results.get(name)
        if not again or not base:
            continue
        tally = {"对得上的（帖子×词）": 0, "档位一样": 0, "档位变了": 0,
                 "名次差超过20": 0, "一次搜到一次没搜到": 0}
        for key, (label, rank) in again.items():
            if key not in base:
                continue
            first_label, first_rank = base[key]
            if INCOMPLETE in (label, first_label):
                continue
            tally["对得上的（帖子×词）"] += 1
            tally["档位一样" if label == first_label else "档位变了"] += 1
            if rank is not None and first_rank is not None and abs(rank - first_rank) > 20:
                tally["名次差超过20"] += 1
            if (rank is None) != (first_rank is None):
                tally["一次搜到一次没搜到"] += 1
        stability[name] = tally

    failures: dict[str, int] = {}
    # 读不懂的页：只数**现在还没拿到**的（改好代码重新拿到之后，这个警告就该没了）。
    # 第 2 页起的、比现在的第 1 页还早的也不数：第 1 页后来重拿过（`State.drop_later`），那是上一次搜索的页，
    # 后来读懂过也被一起扔了，不能再拿出来说「要先改代码」。
    unread = {"页数": 0, "条目类型": {}, "条目键名": set()}
    unread_seen: set[tuple] = set()
    for item in state.data["failures"]:
        kind = item.get("kind")
        tag = f"{item.get('round')}：{'读不懂的页' if kind == UNREADABLE else kind}" + (
            f"（HTTP {item.get('http')}）" if item.get("http") else "")
        failures[tag] = failures.get(tag, 0) + 1
        where = (item.get("round"), item.get("kw"), item.get("page"))
        if kind != UNREADABLE or where in unread_seen \
                or not all(isinstance(v, (str, int)) for v in where) \
                or state.page(str(where[0]), str(where[1]), int(where[2] or 0)) is not None \
                or _before_first(state, item):
            continue
        unread_seen.add(where)
        unread["页数"] += 1
        unread["条目键名"].update(str(k) for k in item.get("keys") or [])
        for name, count in (item.get("types") or {}).items():
            unread["条目类型"][name] = unread["条目类型"].get(name, 0) + int(count)
    unread["条目键名"] = sorted(unread["条目键名"])
    unread["条目类型"] = dict(sorted(unread["条目类型"].items()))

    day3 = (rounds.get("first") or {}).get("按帖龄", {}).get(AGE_BANDS[0]) or _blank()
    ledger = state.cost_ledger(service="linkcheck.search_trial")
    report = {
        "试跑": TRIAL_NAME,
        "生成时间": datetime.fromtimestamp(now if now is not None else time.time(),
                                        tz=tz).strftime("%Y-%m-%d %H:%M"),
        "花费": {
            "已发请求": state.calls,
            "已记金额": round(state.yuan, 2),
            "确认实扣": round(float(ledger["confirmed_spend"]), 2),
            "结果未知待核": round(float(ledger["unknown_pending"]), 2),
            "明确免单次数": int(ledger["explicit_free"]),
            "预留金额": round(float(ledger["reserved"]), 2),
            "有效入库页数": int(ledger["kept_items"]),
            "币种": str(ledger["currency"]),
            "次数上限": MAX_CALLS,
            "金额上限": MAX_YUAN,
            "计划次数": PLANNED_CALLS,
        },
        "cost_ledger": ledger,
        "词": (len(numbered) if current is None
              else sum(1 for _n, d in numbered if d in current)),
        "帖子": len(merged),
        "回答": {
            "问题": "发布 3 天内的帖子，在这张表要查的词下面，综合排序前 3 页里看不看得见",
            "3天内的帖子": day3["篇数"],
            "搜到的": sum(day3[label] for label in FOUND_BANDS),
            "只在付费位的": day3[PAID],
            "没搜到的": day3[NOT_FOUND],
            "没查全的": day3[INCOMPLETE],
        },
        "各轮": rounds,
        "名次稳不稳": stability,
        "失败的页": failures,
        "读不懂的页": unread,
        "余额对账": list(state.data["balance"]),
    }
    if current is not None:
        gone_words = sum(1 for _n, d in numbered if d not in current)
        if gone_words:
            report["表里已经删掉的词"] = gone_words
        # 从全部帖子里拿词（不是 `merged`：同一篇在两张表里时 `merged` 只留第一张表的那一份，
        # 第二张表的词就对不了）。
        text_of: dict[str, str] = {}
        for post in posts:
            for word in post.keywords:
                text_of.setdefault(keyword_hash(word), word)
        ours = {digest: {p.note_id for p in group} for digest, group in by_word.items()}
        verdicts, compared = _title_check(state, numbered, current, text_of, ours)
        if verdicts:
            report["标题对得上的笔记"] = verdicts
            report["第 1 页对了几篇"] = compared
            # 每个词对的是哪一刻拿的第 1 页（2026-12-13：之后才发的帖子不在里面，对不上很正常）。
            tops = state.data.get("top") or {}
            when = {f"K{n:02d}": _moment_text(float(tops[d]["at"]), tz) for n, d in numbered
                    if f"K{n:02d}" in verdicts and isinstance(tops.get(d), dict)
                    and isinstance(tops[d].get("at"), (int, float)) and tops[d]["at"] > 0}
            if when:
                report["第 1 页是哪一刻拿的"] = when
    if intake_info is not None:
        report["读表"] = {"表": intake_info.tables,
                        "写了词的表": intake_info.tables_with_keywords,
                        "行": intake_info.rows,
                        "填了词的行": intake_info.rows_with_keyword,
                        "太长没收的词": intake_info.too_long,
                        "像整句话没收的格子": intake_info.sentence_cells,
                        "没进试跑的行": dict(sorted(intake_info.skipped.items()))}
    return report


# ---------- 给登录了的面板页看的两张清单（不进报告）----------

XHS_NOTE_URL = "https://www.xiaohongshu.com/explore/"


def note_url(note_id: str, token: str = "") -> str:
    """一篇小红书笔记的网页链接。只有 ID 的链接在浏览器里常常打不开（docs/面板.md），
    带上搜索结果给的 xsec_token 才比较容易打开；token 过几天会失效。"""
    url = XHS_NOTE_URL + urllib.parse.quote(note_id, safe="")
    if token:
        url += "?" + urllib.parse.urlencode({"xsec_token": token, "xsec_source": "pc_search"})
    return url


def found_posts(state: State, posts: list[Post], *, tz: timezone,
                limit: int = FOUND_LIST_MAX) -> list[dict[str, Any]]:
    """我们自己被搜到的帖子：每篇在哪一轮、哪个词下面、排第几位。**纯函数。**

    2026-11-25 运营要的（「给到搜到的帖子链接 / 去飞书这一行」）。只给登录了的面板页列
    清单，**不进报告**，报告还是只有计数。对法和报告一样：每篇帖子对它那张表在每一轮
    查的每个词，名次只在自然结果里数；那个词查的时候帖子还没发出来的不算。

        [{"note_id", "table", "record_id", "url", "best": 最好的名次,
          "hits": [{"round", "label", "k": "K01", "rank", "band", "age", "at"}]}]

    按最好的名次排，最多 `limit` 篇。
    """
    merged: dict[str, Post] = {}
    words_of: dict[str, set[str]] = {}
    for post in posts:
        merged.setdefault(post.note_id, post)
        words_of.setdefault(post.note_id, set()).update(keyword_hash(w) for w in post.keywords)
    by_word: dict[str, list[str]] = {}
    for note_id, digests in words_of.items():
        for digest in digests:
            by_word.setdefault(digest, []).append(note_id)
    out: dict[str, dict[str, Any]] = {}
    for round_ in ROUNDS.values():
        selected, _recorded = state.selection(round_.name)
        round_at = state.round_at(round_.name)
        for digest in selected:
            found = listing(round_, digest, state)
            if not found.pages:
                continue
            number = state.number(digest)
            seen_at = found.at or round_at
            for note_id in by_word.get(digest, []):
                post = merged[note_id]
                if post.publish_ms is not None and post.publish_ms > seen_at * 1000:
                    continue                  # 那时候它还没发出来
                rank = found.rank(note_id)
                if rank is None:
                    continue
                entry = out.setdefault(note_id, {
                    "note_id": note_id, "table": post.table, "record_id": post.record_id,
                    "url": post.url, "best": rank, "hits": []})
                entry["best"] = min(entry["best"], rank)
                entry["hits"].append({
                    "round": round_.name, "label": round_.label,
                    "k": f"K{number:02d}" if number is not None else "",
                    "rank": rank, "band": rank_band(rank),
                    "age": age_band(post.publish_ms, seen_at, tz), "at": int(seen_at)})
    ranked = sorted(out.values(), key=lambda e: (e["best"], e["note_id"]))
    for entry in ranked:
        entry["hits"].sort(key=lambda h: (h["rank"], h["k"], h["round"]))
    return ranked[:limit]


def top_lists(state: State) -> list[dict[str, Any]]:
    """每个词排在前面的笔记（State 的 `top`），按词的编号排。给登录了的面板页看。

        [{"k": "K01", "digest", "round", "label", "at", "keys": [笔记本体的键名],
          "notes": [{"rank", "id", "url", "has_token", "title", "liked", "comments",
                     "collected", "type"}]}]（后五样拿不到就没有那个键）
    """
    out: list[tuple[int, dict[str, Any]]] = []
    for digest, entry in (state.data.get("top") or {}).items():
        number = state.number(digest)
        if number is None or not isinstance(entry, dict):
            continue
        round_ = ROUNDS.get(str(entry.get("round") or ""))
        notes = []
        for note in entry.get("notes") or []:
            if not isinstance(note, dict) or not note.get("id"):
                continue
            token = str(note.get("token") or "")
            item: dict[str, Any] = {"rank": int(note.get("rank") or 0), "id": str(note["id"]),
                                    "url": note_url(str(note["id"]), token),
                                    "has_token": bool(token)}
            item.update((k, str(note[k])) for k in TOP_FIELDS if k != "token" and note.get(k))
            notes.append(item)
        out.append((number, {
            "k": f"K{number:02d}", "digest": digest,
            "round": round_.name if round_ else "", "label": round_.label if round_ else "",
            "at": int(entry.get("at") or 0), "keys": [str(k) for k in entry.get("keys") or []],
            "notes": notes}))
    return [entry for _n, entry in sorted(out, key=lambda pair: pair[0])]


def _moment_text(at: float, tz: timezone) -> str:
    """时刻 → 「12-08 20:19（北京时间）」。表里日期是北京时间的（UTC+8）才写「北京时间」。"""
    try:
        moment = datetime.fromtimestamp(at, tz=tz)
    except (OverflowError, OSError, ValueError):
        return "时刻不明"
    offset = moment.utcoffset()
    zone = "（北京时间）" if offset is not None and offset.total_seconds() == 8 * 3600 else ""
    return moment.strftime("%m-%d %H:%M") + zone


def _found(bucket: dict[str, int]) -> int:
    return sum(bucket.get(label, 0) for label in FOUND_BANDS)


def _share(found: int, checked: int, unknown: int) -> str:
    """搜到的比例。分母是查全了的篇数：没查全的说不准，不算进去。"""
    if not checked:
        return ""
    pct = f"{found / checked:.0%}"
    return f"（查全的 {checked} 篇里占 {pct}）" if unknown else f"（{pct}）"


def _counts(bucket: dict[str, int]) -> str:
    """一组帖子 → 「9 篇，搜到 0 篇（0%）」。搜到的再分档；只在付费位、没查全的单列。

    2026-11-25 运营要的：每一组都直接写搜到的比例，不用自己拿篇数去除。
    """
    total = bucket["篇数"]
    if not total:
        return "0 篇"
    found = _found(bucket)
    unknown = bucket.get(INCOMPLETE, 0)
    if unknown == total:
        # 一篇都没查全（词有页没拿到）：别写成「搜到 0 篇」，读起来像查过、没搜到。
        return f"{total} 篇，都没查全（有页没拿到，说不准搜不搜得到）"
    text = f"{total} 篇，搜到 {found} 篇{_share(found, total - unknown, unknown)}"
    bands = [f"{label} {bucket[label]}" for label in FOUND_BANDS if bucket.get(label)]
    if bands:
        text += "：" + " · ".join(bands)
    if bucket.get(PAID):
        text += f"；只在付费位（广告）{bucket[PAID]} 篇，不算搜到"
    if unknown:
        text += f"；没查全（说不准，不算进比例）{unknown} 篇"
    return text


def render_report(report: dict[str, Any]) -> str:
    """报告 → 给人看的文字。"""
    spend = report["花费"]
    ledger = report.get("cost_ledger") or {}
    answer = report["回答"]
    lines = [
        f"# 搜索可见试跑报告（{report['生成时间']}）",
        "",
        f"花费：发了 {spend['已发请求']} 次请求，按多了算 ¥{spend['已记金额']:.2f}"
        f"（上限 {spend['次数上限']} 次 / ¥{spend['金额上限']:.0f}，计划 {spend['计划次数']} 次）。",
    ]
    if ledger:
        lines.append(
            f"费用分类账（{ledger.get('currency', 'CNY')}）："
            f"尝试 {int(ledger.get('attempts', 0))} 次 · "
            f"预留 ¥{float(ledger.get('reserved', 0.0)):.2f} · "
            f"明确免单 {int(ledger.get('explicit_free', 0))} 次（不计节省） · "
            f"结果未知（待核）¥{float(ledger.get('unknown_pending', 0.0)):.2f} · "
            f"供应商确认实扣 ¥{float(ledger.get('confirmed_spend', 0.0)):.2f} · "
            f"有效入库 {int(ledger.get('kept_items', 0))} 页。"
        )
    lines.append(
        f"词 {report['词']} 个"
        + (f"（账本里另有 {report['表里已经删掉的词']} 个编过号、表里已经删掉的词）"
           if report.get("表里已经删掉的词") else "")
        + f"，帖子 {report['帖子']} 篇。"
    )
    read = report.get("读表")
    if read:
        skipped = "、".join(f"{k} {v} 行" for k, v in read["没进试跑的行"].items()) or "没有"
        lines.append(f"读了 {read['表']} 张表、{read['行']} 行，其中 {read['写了词的表']} 张表写了词"
                     f"（填了「搜索关键词」的 {read['填了词的行']} 行）；没进试跑的行：{skipped}"
                     + (f"；太长（像整句话）没收的词 {read['太长没收的词']} 个"
                        if read["太长没收的词"] else "")
                     + (f"；像一句话、整格没收的 {read['像整句话没收的格子']} 格"
                        if read.get("像整句话没收的格子") else "") + "。")
    lines.append("怎么对：一张表「搜索关键词」列里写过的词都算这张表的。查的时候，拿这张表的"
                 "**每一篇**帖子去每一个词的搜索结果里找，不看帖子的标题、正文、话题里有没有写这个词。")
    lines += ["", "## 先回答那个问题", ""]
    unread = report.get("读不懂的页") or {}
    if unread.get("页数"):
        lines += [
            f"⚠ 有 {unread['页数']} 页对方返回了条目，却一条笔记 ID 都认不出来——返回的形状和"
            "代码猜的不一样。**下面的数不能当成「没搜到」**：是没读懂，要先改代码再重新查。",
            "那几页的条目类型：" + ("、".join(
                f"{k} {v}" for k, v in unread["条目类型"].items()) or "（没有）")
            + "；条目里的键名：" + ("、".join(unread["条目键名"]) or "（没有）") + "。",
            ""]
    first = (report.get("各轮") or {}).get("first") or {}
    when = first.get("页是什么时候查的")
    if when:
        span = (when["最早"] if when["最早"] == when["最晚"]
                else f"{when['最早']}到 {when['最晚']}")
        lines.append(f"第一轮各词的页是 {span}查的：报告是现在生成的，页不是现在现查的；"
                     "之后才发的帖子不在这些页里，不算（每个词哪天查的见下面「按词」）。")
    if not answer["3天内的帖子"]:
        lines.append("第一轮里还没有「发布 3 天内」的帖子有结果——要么第一轮还没跑，"
                     "要么这几张表的帖子都超过 3 天了（看下面按帖龄的表）。")
    elif answer["没查全的"] == answer["3天内的帖子"]:
        lines.append(f"发布 3 天内的帖子 {answer['3天内的帖子']} 篇，这次都没查全：它们那张表的词有页"
                     "没拿到，这一次回答不了。等没拿到的页补上再看（见下面「失败的页」）。")
    else:
        unknown = answer["没查全的"]
        lines.append(
            f"发布 3 天内的帖子 {answer['3天内的帖子']} 篇，综合排序前 3 页里"
            f"至少在一个词下面搜到 {answer['搜到的']} 篇"
            + _share(answer["搜到的"], answer["3天内的帖子"] - unknown, unknown) + "，"
            f"哪个词下面都没搜到 {answer['没搜到的']} 篇"
            + (f"，只出现在付费位 {answer['只在付费位的']} 篇" if answer.get("只在付费位的") else "")
            + (f"，没查全（说不准）{unknown} 篇" if unknown else "") + "。")
        if not answer["搜到的"] and answer["没搜到的"]:
            lines.append("一篇都没搜到：先别急着下结论，手册（docs/搜索可见试跑.md）「五、报告怎么看」里"
                         "「一篇都没搜到，先查这三件事」那一段，有不花钱就能查的办法。")
    lines.append("「没搜到」只是说前几页里没有，不等于没被收录；名次是供应商那一刻看到的，"
                 "不是某个读者看到的。")
    for name, block in report["各轮"].items():
        pages = block["页"]
        words, per = block.get("词数"), block.get("每个词翻几页")
        how = (f"{words} 个词，每个词翻 {per} 页，一共计划 {pages['计划']} 页"
               if words is not None and per else f"计划 {pages['计划']} 页")
        stuck_pages = int(pages.get("翻不了") or 0)
        gap = (f"差 {pages['还差'] + stuck_pages} 页（其中 {stuck_pages} 页翻不了：第 1 页没给翻页用的值）"
               if stuck_pages else f"还差 {pages['还差']}")
        lines += ["", f"## {block['说明']}（{name}）", "",
                  f"页：{how}；拿到 {pages['拿到']}，{gap}，"
                  f"失败过 {pages['失败过']} 次。"]
        gone = block.get("表里已经删掉的词") or []
        if gone:
            lines.append(f"这一轮还记着 {len(gone)} 个表里已经删掉的词（{'、'.join(gone)}）：查过的页还在"
                         "账本里、请求和钱照常算在总数里，不进这份报告。")
        if block.get("只看了第 1 页的词"):
            lines.append(f"{block['只看了第 1 页的词']} 个词的第 1 页没给翻页用的会话值：只看了前 20 位，"
                         "后面的页翻不了。")
        if not block.get("词是当时记下的", True):
            lines.append("这一轮是早先的进度文件，没记当时查的是哪几个词：下面的词是按留下的页和"
                         "失败记录推的，可能多列了没查过的词（列成「还没查」）。再跑一次这一轮就会记下。")
        size = block["每页笔记数"]
        if size:
            types = block.get("条目类型") or {}
            ad_items = sum(int(n) for kind, n in types.items() if providers.is_ad_type(kind))
            other, ad_notes = block["认不出笔记的条数"], block["像广告位的条数"]
            line = (f"每页认得出的笔记：最少 {size['最少']} 篇，中位 {size['中位']:g}，"
                    f"最多 {size['最多']}。")
            if ad_items:
                line += f"结果里有 {ad_items} 条是广告（类型名是 ads 一类），广告不算名次。"
            if other:
                line += (f"认不出是哪篇笔记的 {other} 条"
                         + ("，就是这些广告。" if other == ad_items and not ad_notes
                            else "，不算名次。"))
            if ad_notes:
                line += f"认得出笔记、但标着广告的 {ad_notes} 条，不算名次。"
            lines.append(line)
        if block.get("查之后才发的帖子（不算）"):
            lines.append(f"有 {block['查之后才发的帖子（不算）']} 篇帖子是这一轮查完之后才发的，"
                         "不算在这一轮里（那时候它还不存在，搜不到说明不了什么）。")
        if block.get("这一轮没查它那张表的词的帖子（不算）"):
            lines.append(f"有 {block['这一轮没查它那张表的词的帖子（不算）']} 篇帖子，它那张表的词"
                         "这一轮一个都没轮到，不算在这一轮里。")
        if block.get("表里有、这一轮没查的词"):
            lines.append(f"表里现在有 {block['表里有、这一轮没查的词']} 个词这一轮没查过（多半是查完之后"
                         "才加的），下面「按词」里没有它们：别的词下面没搜到的帖子记成「没查全」。"
                         "再跑一次这一轮会补上。")
        lines += ["", "按帖龄（一篇帖子算一次：它那张表这一轮查的词里，至少一个词下面搜到就算搜到；"
                      "帖龄是查的那一刻、按表里的「发布时间」算）："]
        lines += [f"- {band}：{_counts(block['按帖龄'][band])}" for band in AGE_BANDS]
        if block["按评论数"]:
            lines += ["", "按评论数："]
            lines += [f"- {group}：{_counts(bucket)}"
                      for group, bucket in block["按评论数"].items()]
        lines += ["", "按词（每个词都拿这张表的全部帖子去对，不是只对标题、正文里写了这个词的帖子，"
                      "所以每个词后面的篇数一样多。看的是这些帖子在这个词的搜索结果里出现了几篇、排在哪一档；"
                      "下面都是「搜索可见试跑」自己的记录，和每天 11:00 的日检各记各的账、拿到的页不互通）："]
        for row in block["按词"]:
            total = row.get("帖子") or _blank()
            if not row["拿到几页"]:
                tried = bool(row.get("试过"))
                if tried:
                    lines.append(f"- {row['词']}：这一轮试过搜这个词，但第 1 页没拿到（不是没搜到）")
                    why = "这个词这一轮试过，第 1 页没拿到，不是没搜到"
                else:
                    lines.append(f"- {row['词']}：这一轮还没轮到搜这个词"
                                 "（还没查，不是没搜到，也不是查了没拿到）")
                    why = "这个词这一轮还没轮到查，不是没搜到"
                if total["篇数"]:
                    def one(bucket: dict[str, int]) -> str:
                        if not bucket.get("篇数"):
                            return "0 篇"
                        return f"{bucket['篇数']} 篇，都没查全（{why}，说不准搜不搜得到）"
                    ages = "；".join(f"{band} {one(row['按帖龄'][band])}"
                                    for band in AGE_BANDS if band in row["按帖龄"])
                    lines += [f"  全部：{one(total)}", f"  按帖龄：{ages}"]
                else:
                    lines.append("  这一轮没有要对的帖子")
                continue
            ages = "；".join(f"{band} {_counts(row['按帖龄'][band])}"
                            for band in AGE_BANDS if band in row["按帖龄"])
            detail = [f"  全部：{_counts(total)}", f"  按帖龄：{ages}"]
            state_text = ("翻到底了，后面没有了" if row["翻到底了"]
                          else ("查全了" if row["查全了"]
                                else ("第 1 页没给翻页用的值，后面的页翻不了" if row.get("只看了第 1 页")
                                      else "没查全，有页没拿到")))
            when = f"；{row['查的时刻']}查的" if row.get("查的时刻") else ""
            if row.get("查之后才发的"):
                when += f"，之后才发的 {row['查之后才发的']} 篇不在这几页里，没对"
            lines += [f"- {row['词']}：这个词翻了 {row['拿到几页']} 页，里面一共 {row['看了前几位']} 篇"
                      f"笔记（广告不算；{state_text}）{when}", *detail]
        if block["条目类型"] or block["条目键名"]:
            lines += ["", "（给 owner 看）结果条目的类型：" + ("、".join(
                f"{k} {v}" for k, v in block["条目类型"].items()) or "（没有）"),
                      "（给 owner 看）结果条目里出现过的键名：" + ("、".join(block["条目键名"]) or "（没有）")]
        if block.get("翻页的值在哪一层找到的"):
            lines.append("（给 owner 看）翻页用的值是在 " + "、".join(
                where or "最外层" for where in block["翻页的值在哪一层找到的"]) + " 那一层找到的。")
        if block.get("第 1 页没给翻页的值时的样子") is not None:
            lines.append("（给 owner 看）第 1 页没给翻页用的值时，返回长这样（只有键名）："
                         + json.dumps(block["第 1 页没给翻页的值时的样子"], ensure_ascii=False))
    if report.get("标题对得上的笔记"):
        lines += ["", "## 标题对得上的笔记（不花钱的自查）", "",
                  "每个词拿它自己最近一次综合排序第 1 页留下的那几篇（广告不算）的标题来对：去掉标点、符号、"
                  "表情、空格，不分大小写和全角半角，一模一样、或者一个包含另一个（短的那个至少 "
                  f"{TITLE_MATCH_MIN_CHARS} 个字）就算对得上；对得上的有好几篇，先说表里的那篇。词要是照着表里"
                  "哪篇帖子的标题抄的，看这里就知道它在不在 TikHub 第 1 页的结果里（更靠后的页没对标题）。"]
        compared = report.get("第 1 页对了几篇") or {}
        taken = report.get("第 1 页是哪一刻拿的") or {}
        for k, verdict in report["标题对得上的笔记"].items():
            when = (f"；这一页是 {taken[k]}拿的，之后才发的帖子不在里面" if taken.get(k) else "")
            if isinstance(verdict, dict):
                where = ("它就是表里的帖子" if verdict.get("在表里")
                         else "它不在表里的帖子中（表里没有这篇，或者那一行的链接指向的是别的笔记）")
                lines.append(f"- {k}：第 1 页第 {verdict.get('名次')} 位有一篇标题和这个词对得上的笔记，{where}{when}")
            elif verdict == "没有":
                lines.append(f"- {k}：第 1 页留下的 {compared.get(k, 0)} 篇有标题的笔记里，没有标题和这个词"
                             f"对得上的（只对了第 1 页，更靠后的没对过）{when}")
            else:
                lines.append(f"- {k}：第 1 页没拿到标题，对不了{when}")
    if report["名次稳不稳"]:
        lines += ["", "## 名次稳不稳（和第一轮比；一篇帖子在一个词下面算一次）", ""]
        for name, tally in report["名次稳不稳"].items():
            lines.append(f"- {name}：" + "，".join(f"{k} {v}" for k, v in tally.items()))
    if report["失败的页"]:
        lines += ["", "## 失败的页", ""]
        lines += [f"- {tag}：{count} 次" for tag, count in report["失败的页"].items()]
        http400 = sum(count for tag, count in report["失败的页"].items() if "HTTP 400" in tag)
        if http400:
            lines.append(f"其中 {http400} 次是 TikHub 回的 HTTP 400：多半是它的搜索当时不通（同一时间日检也拿不到页），"
                         "不是词或表的问题。隔一个小时以上再补；补之前可以先看监控面板「搜索可见试跑」上面"
                         "「今天的日检拿没拿到页」那一句。")
    if report["余额对账"]:
        lines += [
            "",
            "## 余额对账（看失败的页收没收钱）",
            "",
            "同一时间巡查与外部语料抓取也在共用同一个余额，所以这个差只能当参考。"
            "目前还没接入外部语料抓取的分项账本（尚未跨服务对账），下面按这一个服务估算；"
            "以后接上跨服务对账时，共享余额差只计一次，不与分项实扣重复相加，各服务不互传密钥。",
        ]
        for item in report["余额对账"]:
            line = (
                f"- {item.get('round')}：发了 {item.get('requests')} 次请求，"
                f"余额少了 ${item.get('drop_usd')}"
            )
            if "confirmed_spend_usd" in item:
                ext = item.get("external_or_unattributed_usd")
                ext_part = "" if ext is None else f"，共享账户他方或未归因差额 ${ext}"
                line += (
                    f"（本轮实扣 ${item.get('confirmed_spend_usd')}，"
                    f"待核 ${item.get('unknown_pending_usd')}，"
                    f"明确免单 {item.get('explicit_free', 0)} 次，"
                    f"有效入库 {item.get('kept_items', 0)} 页{ext_part}，"
                    f"状态：{item.get('pending_status', '已结清')}）"
                )
            lines.append(line)
    return "\n".join(lines) + "\n"


def write_report(directory: Path, report: dict[str, Any]) -> tuple[Path, Path]:
    """报告写两份：给人看的 .md 和给机器读的 .json。都只有计数。"""
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    text_path = directory / "report.md"
    json_path = directory / "report.json"
    text_path.write_text(render_report(report), encoding="utf-8")
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    return text_path, json_path


# ---------- 进度文件放哪 ----------


def default_state_dir() -> Path:
    """默认放在自己的家目录下。不放系统临时目录：试跑要隔天再跑一轮，
    临时目录重启就清，清了账本也就没了。"""
    return Path.home() / ".linkcheck" / "search-trial"


def check_state_dir(directory: Path, repo_root: Path) -> str:
    """进度文件不许放进仓库里（里面有别人笔记的 ID，不能被顺手提交）。
    空串 = 可以；否则是原因。"""
    try:
        resolved = Path(directory).expanduser().resolve()
        root = Path(repo_root).resolve()
    except OSError as exc:
        return f"--state-dir 看不懂：{exc}"
    if resolved == root or root in resolved.parents:
        return (f"--state-dir 不能放在仓库目录里（{resolved}）——进度文件里有笔记 ID，"
                "放这儿迟早被一起提交。换一个仓库外面的目录")
    return ""


def dry_run_lines(round_: Round, info: Intake, state: State, price: float,
                  digests: list[str], now: Optional[float] = None) -> list[str]:
    """--dry-run 打印的那几行：会做什么、要花多少。不发任何付费请求。
    `now`：面板的空跑传和黄框同一个（见 `plan`），两边的数才对得上；命令行不传。"""
    selection, digests, left = select(round_, digests, state)
    need, have = plan(round_, digests, state, now=now)
    stale = sum(1 for digest in digests if stale_first(round_, digest, state, now))
    upper = ""
    if info.short_links:
        upper = (f"（另有 {info.short_links} 行是短链，真跑时先免费展开，展开了也算帖子；"
                 "一张表的帖子全是展不开的短链时，它的词不查，所以词数、页数是上界）")
    room_calls = MAX_CALLS - state.calls
    room_yuan = MAX_YUAN - state.yuan
    lines = [
        f"【只演练，不发付费请求】{round_.label}",
        f"  表：{info.tables} 张，写了词的 {info.tables_with_keywords} 张；"
        f"词：{len(info.keywords)} 个（最多 {MAX_KEYWORDS} 个）；"
        f"要对的帖子：{len(info.posts)} 篇{upper}",
        "  每个词拉前几页，这张表的每一篇帖子和这张表的每一个词都对一遍",
        f"  这一轮查 {len(digests)} 个词，每个词最多 {round_.pages} 页："
        f"已经拿到 {have} 页，还要发最多 {need} 次，约 ¥{need * price:.2f}"
        f"（¥{price:.3f} 一次）",
        f"  账本：已经发了 {state.calls} 次、记了 ¥{state.yuan:.2f}；"
        f"上限 {MAX_CALLS} 次 / ¥{MAX_YUAN:.0f}，还剩 {room_calls} 次 / ¥{room_yuan:.2f}",
    ]
    affordable = min(room_calls, int((room_yuan + 1e-9) // price) if price > 0 else room_calls)
    if stale:
        lines.insert(4, f"  其中 {stale} 个词的第 1 页拿了超过半小时、后面还有页没拿到：翻页用的值多半过期了，"
                        "从第 1 页起整个重拿，它们手上的页不算「已经拿到」")
    if left:
        lines.insert(4, f"  这一轮最多 {round_.keywords} 个词，已经定了 {len(selection)} 个"
                        f"（以前跑这一轮时定的不换）；表里另外 {len(left)} 个词这一轮不查")
    if need > affordable:
        lines.append(f"  ⚠ 剩下的额度只够 {max(0, affordable)} 次，这一轮跑不完，跑到上限会自己停")
    if info.skipped:
        lines.append("  没进试跑的行：" + "、".join(
            f"{reason} {count} 行" for reason, count in sorted(info.skipped.items())))
    if info.too_long:
        lines.append(f"  有 {info.too_long} 个词超过 {MAX_KEYWORD_CHARS} 个字（像整句话），不查")
    if info.sentence_cells:
        lines.append(f"  有 {info.sentence_cells} 格「搜索关键词」像一句话（有句号、问号、冒号，或有一段超过 "
                     f"{MAX_KEYWORD_CHARS} 个字），整格不查。词之间用逗号、顿号、分号或换行隔开")
    return lines
