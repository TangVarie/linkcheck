"""搜索指数（每周一贴）：把人贴进飞书的一行行原样格子读成逐日的数（2026-12 加）。

**纯函数，不读飞书、不写任何东西、不看钟。** 表是人填的：监控投流每周一中午 12 点以后，把聚光
「批量分析」里上周一到周日的数贴进飞书「linkcheck · 人工填的数」里的「搜索指数」表（表怎么建、
怎么读见 manual_numbers.py，列见 docs/表结构.md §七）。这里只管三件事：

* 一格一格读：日期（`parse_date`）、原值（`parse_value`）、项目代号（`project_code`）、
  指标（`parse_metric`）。读不懂的不猜，原样列出来让人改（`REASONS`，监控面板上逐字显示）。
* 整张表 → 每个项目代号 × 指标一条逐日的数（`sheet`）：同一天几行怎么取、哪些行不用、
  填到哪天、中间缺哪几天、几天是截图读数。
* 这周该贴到哪天（`expected_to`）：聚光的数是前一天的、中午 12 点以后才出，所以周一中午以前
  还只该到上上个周日。

「今天」一律由调用方给（北京时间，固定 UTC+8）。日期早于今天的才算（T-1：今天的数聚光还没出）。

**「-」「<100」不是 0。** 聚光低到不显示的那几天写「-」（「搜索趋势过低不予展示，不代表搜索量为0」），
导出的表里写「<100」。这里原样留着原文，记成「这一天在 0～99 之间」（`Value.hi`），不当 0、不算进
任何日均；字面上写的「0」才是 0。

**「这一期做出来没有」**（策略面板那一块，2026-12 第二步加，`build` 往下）：本期日均 ÷ 开始前 7 天日均，
不到 1.1 没拉起来、1.1～1.3 略有起色、1.3 及以上拉起来了（`RULES` 是规则版本，口径一改就加一）。
本期 = 流量看板存着的这张表的执行期（`board.stored_periods`，后台读表那一趟顺手读的那一格，页面不等飞书）；
同一个项目代号上一张表的执行期自动再比一段，网址里 `?vs=` 还能加（不存）。先过闸（`judge`，G1～G6，
第一条满足的生效），过不了只给数、不给判词。句子、卡片、注都是这里拼好的纯文本（页面那边转义）：
句子里的每个数卡片上都有；不用因果词（`CAUSAL`）；判词只从 `WORDS` 里取。
发帖、爆帖数就是流量看板这一期那一格（`board.build` 按各项目执行期算的），不另数。
卡片上「投流记录 k 次」（第 4 步 4a 加）数的是同一段里的投流记录：读表时挂在项目快照上的那一份
（`ProjectSnapshot.boosts`，boosts.BoostLog，只按属性读，不 import），不另读飞书；判词、句子不看它。
图上投流记录的竖线（第 4 步 4c 加，`boost_days`）也是这一份，按日子数。

只 import 流量看板（board）和配置（config），不 import 飞书、面板、供应商那几层，也不 import 搜索可见
那三个模块（tests/test_period_check.py 按语法树查）。
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from fractions import Fraction
from typing import Any, Optional, Union
from urllib.parse import urlencode

from . import board
from .config import Settings

# 日子都按北京时间算（固定 UTC+8），不跟面板的显示时区走：聚光后台按北京时间出数。
BEIJING = timezone(timedelta(hours=8))

# 表里的列（manual_numbers 建表、读表都用这几个名字；一行读回来就是 {列名: 那一格}，外加 record_id）。
COL_DATE = "日期"
COL_RAW = "原值"
COL_CODE = "项目代号"
COL_METRIC = "指标"
COL_SOURCE = "来源"
COL_NOTE = "备注"

# 聚光 2026-05-14 改过算法，那以前的数和之后的比不了，不用。
FIRST_DAY = date(2026, 5, 14)
# 一个项目代号最多用几个品类词：多出来的那几个词的行留着、不用，页面上提醒一句。
MAX_WORDS = 5
WORD_MAX_CHARS = 20
BRAND = "品牌词合计"
CATEGORY = "品类"
# 「来源」里带这两个字的，是从截图上估的数（误差可能不小）；空着 = 聚光后台原数（导出或鼠标指着读的）。
SCREENSHOT = "截图"
# 「-」那一天最多是多少：聚光不显示的就是 0～99。
DASH_HI = 99
# 周一几点以后上周的数才全：聚光中午 12 点以后才出前一天的数。
PASTE_HOUR = 12
# 一个品类词的「填到」比这个代号最新的「填到」早这么多天以上，算不再贴了（换了词、改了写法）：
# 表里那一行照旧列着，但不再算「该贴没贴」（品牌词合计一直算）。
STOPPED_DAYS = 7
# 页面上「缺的日子」最多列几段，「要改的」每组最多列几个日期、几个「去飞书这一行」。
GAP_RANGES = 3
SHOWN_DATES = 3
SHOWN_LINKS = 3

# 监控面板上逐字显示的几句（要改的）。`{…}` 是填进去的值，显示前由页面那边转义。
REASONS = {
    "date_bad": "日期看不懂：写成 2026-12-07",
    "date_future": "日期是今天或以后：聚光的数是前一天的",
    "date_early": "日期在 2026-05-14 以前：聚光那天改过算法，不用",
    "raw_empty": "原值空着：聚光显示什么贴什么，显示「-」就贴「-」",
    "raw_bad": "原值看不懂：只要数字、「-」或「<100」",
    "code_empty": "项目代号空着",
    "code_unknown": "项目代号「{code}」面板上没有：写上面列出的代号",
    "conflict": "{day} {metric} 有 {n} 行：{values}，对不上，没算；删掉错的那行",
}
# 只是提醒、不算「要改」的几句。
INFOS = {
    "metric_other": "指标写成了「{metric}」：只认「品牌词合计」和「品类：词」（这几行留着，不算错）",
    "too_many_words": "品类词超过 5 个，只用最近还在贴的 5 个，这几个没用上：{words}",
    "dup_same": "{n} 处同一天两行、数一样，可以删掉一行",
    "shot_yield": "{n} 天截图读数让位给后台原数",
    "code_closed": "项目代号「{code}」的表都停用了（结案）：这几行留着，不用、不算错",
}

_DASHES = frozenset({"-", "--", "—", "——", "–"})
_INT = re.compile(r"[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+")
_WAN = re.compile(r"([0-9]+(?:\.[0-9]{1,2})?)万")
_LESS = re.compile(r"<([0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)")
# 一格里像是几个数：去掉前后空白以后还有换行、制表符这类（普通空格以外的空白），或者两个数字之间隔着空格。
_SEVERAL = re.compile(r"[^\S ]|[0-9] +[0-9]")
_DATE_FORMS = (
    re.compile(r"([0-9]{4})[-/.]([0-9]{1,2})[-/.]([0-9]{1,2})"),
    re.compile(r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})[日号]?"),
    re.compile(r"([0-9]{4})([0-9]{2})([0-9]{2})"),
)
_CODE_SPLIT = re.compile(r"[_\-\s·]")
_PHASE = re.compile(r"(?i)[_\-\s·]?phase\s*0*([0-9]{1,2})$")
_CN_DIGITS = "零一二三四五六七八九"

# 日期列被人改成了「日期」类型时，飞书给的是毫秒时间戳。合法区间和 feishu.read_timestamp_ms 一样
# （2000-01-01 ~ 2100-01-01），超了当这一格是脏的。
_MIN_MS = 946_684_800_000
_MAX_MS = 4_102_444_800_000


def _nfkc(text: Any) -> str:
    """全角转半角（１２３４ → 1234，＜ → <，： → :，－ → -）。"""
    return unicodedata.normalize("NFKC", "" if text is None else str(text))


def _squeeze(text: Any) -> str:
    return re.sub(r"\s+", "", _nfkc(text))


# ---------- 一格一格读 ----------


@dataclass(frozen=True)
class Value:
    """一天的数。`kind`：num = 一个数；dash = 聚光只显示「-」；lt = 聚光只显示「<N」。
    `value` 只有 num 才有；`hi` 是这一天最多可能是多少（num 就是它自己，dash 是 99，<N 是 N−1）。
    `raw` 是表里那一格的原文，原样显示，从不改写。

    两行算「读出来一样」（`same`）看的是 `value` 和 `hi`，不看写法：「-」和「<100」都是 0～99，
    算一样；「99」和「-」、「-」和「<50」不一样。"""

    kind: str
    value: Optional[int]
    hi: Optional[int]
    raw: str

    @property
    def censored(self) -> bool:
        return self.kind != "num"

    def same(self, other: "Value") -> bool:
        return (self.value, self.hi) == (other.value, other.hi)


@dataclass(frozen=True)
class Problem:
    """这一格读不懂（或这一行不能用）的原因。`text` 是页面上逐字显示的那一句。"""

    key: str
    text: str


def _problem(key: str, **values: Any) -> Problem:
    return Problem(key, REASONS[key].format(**values) if values else REASONS[key])


def parse_value(text: Any) -> Union[Value, Problem]:
    """「原值」那一格 → Value 或 Problem。全角半角、前后空格不影响；原文照旧放在 `raw` 里。

    认：`1234`、`1,234`、`1.2万`（万后面最多两位小数）、`0`、`-` `—` `－` `–` `--`、`<100` / `＜100`
    （N 至少是 1；`< 100`、`1.2 万` 中间的空格不碍事）。别的（`约1200`、`1200+`、`-5`、`12.5`）一律不认，不猜。
    **一格里像是几个数的也不认**：中间有换行、制表符，或者两个数字之间隔着空格（一格里是 `312`、换行、`298`，或者 `312 298`）——
    多半是一整列贴进了一格，拼成一个大数就错了。"""
    raw = "" if text is None else str(text)
    stripped = _nfkc(raw).strip()
    if _SEVERAL.search(stripped):
        return _problem("raw_bad")
    compact = re.sub(r"\s+", "", stripped)
    if not compact:
        return _problem("raw_empty")
    if compact in _DASHES:
        return Value("dash", None, DASH_HI, raw)
    less = _LESS.fullmatch(compact)
    if less:
        bound = int(less.group(1).replace(",", ""))
        return Value("lt", None, bound - 1, raw) if bound >= 1 else _problem("raw_bad")
    if _INT.fullmatch(compact):
        number = int(compact.replace(",", ""))
        return Value("num", number, number, raw)
    wan = _WAN.fullmatch(compact)
    if wan:
        try:
            number = int(Decimal(wan.group(1)) * 10000)
        except InvalidOperation:                                # 正则已经卡过，走不到
            return _problem("raw_bad")
        return Value("num", number, number, raw)
    return _problem("raw_bad")


def _timestamp_ms(value: Any) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    number = number * 1000 if abs(number) < 10_000_000_000 else number   # 有的表存的是秒
    return number if _MIN_MS <= number <= _MAX_MS else None


def parse_date(cell: Any, today: date) -> Union[date, Problem]:
    """「日期」那一格 → 北京时间的哪一天，或 Problem。

    文本列认 `2026-12-07`、`2026/12/7`、`2026.12.7`、`2026年12月7日`、`20261207`；这一列被人改成
    日期类型时飞书给毫秒时间戳，按北京时间取那一天。**没写年份的不认**（`12-07`）：表一直留着，
    猜的年份到了一月就是错的。今天和以后的不要（聚光的数是前一天的），2026-05-14 以前的不要。"""
    if isinstance(cell, bool):
        return _problem("date_bad")
    if isinstance(cell, (int, float)):
        ms = _timestamp_ms(cell)
        if ms is None:
            return _problem("date_bad")
        day = datetime.fromtimestamp(ms / 1000, tz=BEIJING).date()
    else:
        text = _squeeze(cell)
        found = next((m for m in (form.fullmatch(text) for form in _DATE_FORMS) if m), None)
        if found is None:
            return _problem("date_bad")
        try:
            day = date(int(found.group(1)), int(found.group(2)), int(found.group(3)))
        except ValueError:                                      # 2026-02-30 这种
            return _problem("date_bad")
    if day >= today:
        return _problem("date_future")
    if day < FIRST_DAY:
        return _problem("date_early")
    return day


def project_code(label: Any) -> str:
    """项目名 → 项目代号：第一个 `_` / `-` / 空格 / `·` 之前那一段，转大写。
    `DEMO_phase2` → `DEMO`，`demo-3` → `DEMO`，`DEMO` → `DEMO`。同一个代号的几张表（几期）共用一组数。"""
    return _CODE_SPLIT.split(_nfkc(label).strip(), maxsplit=1)[0].upper()


def normalize_code(text: Any) -> str:
    """表里填的项目代号：全角半角、前后空格、大小写都不影响；之后要和 `project_code` 一字不差。"""
    return _nfkc(text).strip().upper()


def parse_metric(text: Any) -> tuple[str, str]:
    """「指标」那一格 →（"brand" | "category" | "other", 词）。

    认「品牌词合计」和「品类：词」（写成 `品类:词`、`品类 词` 也认，词最多 20 个字）。
    词照原样交回；哪几种写法算同一个词见 `word_key`。
    别的原样交回（"other"），那几行留着、不用，页面上提醒一句、不算错。"""
    text = _nfkc(text).strip()
    if re.sub(r"\s+", "", text) == BRAND:
        return "brand", BRAND
    found = (re.fullmatch(rf"{CATEGORY}\s*:\s*(.+)", text)
             or re.fullmatch(rf"{CATEGORY}\s+(.+)", text))
    if found:
        word = found.group(1).strip()
        if word and len(word) <= WORD_MAX_CHARS:
            return "category", word
    return "other", text


def word_key(word: str) -> str:
    """两个品类词算不算同一个：空白不算、英文字母不分大小写（「示例 丁」就是「示例丁」，「ab示例词」就是「AB示例词」）。
    不然手一抖多打个空格、换了大小写，就成了另一个词：占掉 5 个里的一个，那几周的数不算进原来那个词。"""
    return re.sub(r"\s+", "", word).casefold()


def metric_key(kind: str, word: str) -> str:
    """一条逐日的数叫什么：「品牌词合计」或「品类：词」。"""
    return BRAND if kind == "brand" else f"{CATEGORY}：{word}"


def _cn_number(n: int) -> str:
    if n <= 10:
        return "十" if n == 10 else _CN_DIGITS[n]
    tens, ones = divmod(n, 10)
    return (("" if tens == 1 else _CN_DIGITS[tens]) + "十" + ("" if ones == 0 else _CN_DIGITS[ones]))


def period_name(label: Any) -> str:
    """项目名末尾的 `phase2` / `_phase 02` → 「第二期」（1～20）；别的一律「本期」。"""
    found = _PHASE.search(_nfkc(label).strip())
    if not found:
        return "本期"
    n = int(found.group(1))
    return f"第{_cn_number(n)}期" if 1 <= n <= 20 else "本期"


# ---------- 日子 ----------


def beijing_now(now_ms: int) -> datetime:
    return datetime.fromtimestamp(now_ms / 1000, tz=BEIJING)


def beijing_today(now_ms: int) -> date:
    return beijing_now(now_ms).date()


def expected_to(now_ms: int) -> date:
    """这一刻表里该贴到哪天：今天之前的那个周日。周一中午 12 点以前（聚光那天的数还没出、
    监控投流还没贴）是再往前一周的周日（8 天前）。"""
    now = beijing_now(now_ms)
    today = now.date()
    if today.weekday() == 0 and now.hour < PASTE_HOUR:
        return today - timedelta(days=8)
    return today - timedelta(days=today.weekday() + 1)


def monday_after_noon(now_ms: int) -> bool:
    """今天是周一、已经过了中午 12 点：这周该贴的时候到了（页面上的提醒前面加「今天周一，」）。"""
    now = beijing_now(now_ms)
    return now.weekday() == 0 and now.hour >= PASTE_HOUR


def mmdd(day: date) -> str:
    return f"{day.month:02d}-{day.day:02d}"


# ---------- 整张表 ----------


@dataclass(frozen=True)
class Day:
    """一条逐日的数里的一天：用的是哪一行的值。"""

    day: date
    value: Value
    screenshot: bool
    record_id: str


@dataclass
class Series:
    """一个项目代号 × 一个指标的逐日的数（只有能用的那几天）。"""

    code: str
    metric: str                      # 「品牌词合计」或「品类：词」
    kind: str                        # brand / category
    word: str
    days: dict = field(default_factory=dict)     # date -> Day

    @property
    def filled_to(self) -> Optional[date]:
        return max(self.days) if self.days else None

    @property
    def first(self) -> Optional[date]:
        return min(self.days) if self.days else None

    @property
    def screenshot_days(self) -> int:
        return sum(1 for d in self.days.values() if d.screenshot)

    def gaps(self) -> list:
        """第一天到填到那天之间没有数的日子，连着的并成一段：[(从, 到), …]，新的在前。"""
        if not self.days:
            return []
        out: list = []
        start: Optional[date] = None
        day, last = self.first, self.filled_to
        while day <= last:
            if day not in self.days:
                start = start or day
            elif start is not None:
                out.append((start, day - timedelta(days=1)))
                start = None
            day += timedelta(days=1)
        return list(reversed(out))


@dataclass
class Issue:
    """一组「要改的」或「提醒」：那一句、几行、前几个日期、前几行的 record_id。"""

    key: str
    text: str
    count: int = 0
    where: list = field(default_factory=list)
    record_ids: list = field(default_factory=list)
    counted: bool = True             # True = 要改；False = 只是提醒，不算要改

    def add(self, where: str, record_id: str, n: int = 1) -> None:
        self.count += n
        if where and where not in self.where and len(self.where) < SHOWN_DATES:
            self.where.append(where)
        if record_id and record_id not in self.record_ids and len(self.record_ids) < SHOWN_LINKS:
            self.record_ids.append(record_id)


@dataclass
class Sheet:
    """整张「搜索指数」表读完的样子。"""

    codes: dict                      # 项目代号 -> [用它的项目名]（面板顺序）
    series: list                     # [Series]：面板顺序，同一个代号里品牌词合计在前、品类词按第一次出现
    problems: list                   # [Issue]（要改的）
    infos: list                      # [Issue]（只是提醒）
    rows: int = 0                    # 表里一共几行（含整行空着的）
    blank: int = 0                   # 整行空着的（日期、原值、项目代号、指标都空）：不用、不报

    @property
    def problem_count(self) -> int:
        return sum(issue.count for issue in self.problems)

    def filled_to(self) -> dict:
        """{项目代号: {指标: 填到哪天}}。"""
        out: dict = {}
        for s in self.series:
            if s.filled_to is not None:
                out.setdefault(s.code, {})[s.metric] = s.filled_to
        return out

    def behind(self, expected: date) -> list:
        """填到的日子早于 `expected` 的项目代号：[(代号, 还在贴的几条里最早的填到)]，面板顺序。

        「还在贴的」：品牌词合计一直算；品类词只算填到离这个代号最新的填到不超过 `STOPPED_DAYS` 天的——
        早于那个的是不再贴了（换了词、改了写法），不然那条旧的一直拖着，「该贴到」那句永远消不掉。"""
        out: list = []
        for code in self.codes:
            mine = [s for s in self.series if s.code == code and s.filled_to]
            if not mine:
                continue
            newest = max(s.filled_to for s in mine)
            ends = [s.filled_to for s in mine
                    if s.kind == "brand" or s.filled_to >= newest - timedelta(days=STOPPED_DAYS)]
            if min(ends) < expected:
                out.append((code, min(ends)))
        return out


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _where(cell: Any, limit: int = 12) -> str:
    """看不懂的那一格在页面上怎么指：原文的前几个字（显示前由页面转义）。"""
    text = _text(cell).strip().replace("\n", " ")
    return text if len(text) <= limit else text[:limit] + "…"


def _date_where(cell: Any) -> str:
    """日期那一格在页面上怎么指：日期列给的毫秒时间戳按北京时间写成 2026-12-07，别的照 `_where`。"""
    if isinstance(cell, (int, float)) and not isinstance(cell, bool):
        ms = _timestamp_ms(cell)
        if ms is not None:
            return datetime.fromtimestamp(ms / 1000, tz=BEIJING).date().isoformat()
    return _where(cell)


def codes_of(labels) -> dict:
    """面板上的项目名 → {项目代号: [项目名…]}，面板顺序。"""
    codes: dict = {}
    for label in labels or ():
        code = project_code(label)
        if code:
            codes.setdefault(code, [])
            if str(label) not in codes[code]:
                codes[code].append(str(label))
    return codes


def sheet(rows, labels, today: date, closed=()) -> Sheet:
    """表里读回来的行（`{record_id, 日期, 原值, 项目代号, 指标, 来源}`）+ 面板上的项目名 + 今天（北京时间）
    → Sheet。**纯函数。** `closed` 是停用了（结案）的表的名字。

    一行按 日期 → 原值 → 项目代号 → 指标 的顺序查，第一处不对就不用这一行、记一笔（`REASONS`）；
    指标认不出、品类词超过 5 个的只提醒（`INFOS`），不算要改。整行空着的不用也不报（表里常有空行）。
    项目代号只属于停用了的表（整个项目结案）的行：留着、不用、不查、不算要改，只提醒一句
    （面板上没有这个代号，可那些数是对的，以后比上一期还要用）。

    同一个代号、同一个指标、同一天有几行（不看时间戳，结果只看这几行本身）：
    * 读出来都一样：用一行，提醒「可以删掉一行」；
    * 不一样，但不是截图读数的那几行都一样、剩下的全是截图读数：用后台原数，提醒一句；
    * 别的：这一天**不算**，记一笔「对不上」。"""
    codes = codes_of(labels)
    closed_codes = set(codes_of(closed)) - set(codes)
    problems: dict = {}
    infos: dict = {}
    words: dict = {}                 # 代号 -> [品类词的 word_key]（第一次出现的顺序）
    spelled: dict = {}               # (代号, word_key) -> 第一次出现的写法（页面上就这么写）
    latest: dict = {}                # (代号, word_key) -> 这个词贴到的最后一天（挑哪 5 个用）
    word_rows: dict = {}             # (代号, word_key) -> [(日子, record_id)]（没用上的要列出来）
    candidates: dict = {}            # (代号, 指标, 日子) -> [(Value, 截图, record_id)]
    order: list = []                 # (代号, 指标, kind, word) 第一次出现的顺序
    total = blank = 0

    def issue(bucket: dict, key: str, text: str, counted: bool) -> Issue:
        if key not in bucket:
            bucket[key] = Issue(key=key, text=text, counted=counted)
        return bucket[key]

    for row in rows or ():
        total += 1
        record_id = _text(row.get("record_id"))
        date_cell = row.get(COL_DATE)
        raw = _text(row.get(COL_RAW))
        code_text = _text(row.get(COL_CODE))
        metric_text = _text(row.get(COL_METRIC))
        if all(not _text(c).strip() for c in (date_cell, raw, code_text, metric_text)):
            blank += 1
            continue
        if normalize_code(code_text) in closed_codes:
            code = normalize_code(code_text)
            issue(infos, f"code_closed:{code}", INFOS["code_closed"].format(code=code),
                  False).add("", "")
            continue
        day = parse_date(date_cell, today)
        if isinstance(day, Problem):
            issue(problems, day.key, day.text, True).add(_date_where(date_cell), record_id)
            continue
        value = parse_value(raw)
        if isinstance(value, Problem):
            issue(problems, value.key, value.text, True).add(mmdd(day), record_id)
            continue
        code = normalize_code(code_text)
        if not code:
            found = _problem("code_empty")
            issue(problems, found.key, found.text, True).add(mmdd(day), record_id)
            continue
        if code not in codes:
            found = _problem("code_unknown", code=code)
            issue(problems, f"code_unknown:{code}", found.text, True).add(mmdd(day), record_id)
            continue
        kind, word = parse_metric(metric_text)
        if kind == "other":
            shown = word or "（空）"
            issue(infos, f"metric_other:{shown}", INFOS["metric_other"].format(metric=shown),
                  False).add(mmdd(day), record_id)
            continue
        if kind == "category":
            mine = words.setdefault(code, [])
            same = word_key(word)
            if same not in mine:
                mine.append(same)
                spelled[(code, same)] = word
            word = spelled[(code, same)]
            if (code, same) not in latest or day > latest[(code, same)]:
                latest[(code, same)] = day
            word_rows.setdefault((code, same), []).append((day, record_id))
        metric = metric_key(kind, word)
        if (code, metric, kind, word) not in order:
            order.append((code, metric, kind, word))
        screenshot = SCREENSHOT in _nfkc(row.get(COL_SOURCE))
        candidates.setdefault((code, metric, day), []).append((value, screenshot, record_id))

    # 一个代号超过 5 个品类词：只用最近还在贴的 5 个（贴到的最后一天越晚越先；一样晚的按第一次出现的先后），
    # 换下来不再贴的词不占名额、不挡新词；没用上的那几个词整个不用，提醒一句。
    unused: set = set()
    for code, mine in words.items():
        if len(mine) <= MAX_WORDS:
            continue
        used = sorted(mine, key=lambda w: (-latest[(code, w)].toordinal(), mine.index(w)))[:MAX_WORDS]
        left = [w for w in mine if w not in used]
        extra = issue(infos, f"too_many_words:{code}", INFOS["too_many_words"].format(
            words="、".join(spelled[(code, w)] for w in left)), False)
        for w in left:
            unused.add((code, metric_key("category", spelled[(code, w)])))
            for day, rid in word_rows[(code, w)]:
                extra.add(mmdd(day), rid)
    if unused:
        order = [o for o in order if (o[0], o[1]) not in unused]
        candidates = {k: v for k, v in candidates.items() if (k[0], k[1]) not in unused}
    series: dict = {(code, metric): Series(code=code, metric=metric, kind=kind, word=word)
                    for code, metric, kind, word in order}
    dup_same = shot_yield = 0
    for (code, metric, day), found in sorted(candidates.items(), key=lambda kv: kv[0][2]):
        picked = _pick(found)
        if picked is None:
            values = " / ".join(v.raw.strip() for v, _shot, _rid in found)
            text = REASONS["conflict"].format(day=mmdd(day), metric=metric, n=len(found), values=values)
            conflict = issue(problems, f"conflict:{code}:{metric}:{day.isoformat()}", text, True)
            for _value, _shot, rid in found:
                conflict.add("", rid)           # 日子已经在那一句里了
            continue
        value, screenshot, record_id, how = picked
        dup_same += how == "same"
        shot_yield += how == "shot"
        series[(code, metric)].days[day] = Day(day=day, value=value, screenshot=screenshot,
                                              record_id=record_id)
    if dup_same:
        issue(infos, "dup_same", INFOS["dup_same"].format(n=dup_same), False).count = dup_same
    if shot_yield:
        issue(infos, "shot_yield", INFOS["shot_yield"].format(n=shot_yield), False).count = shot_yield

    rank = {code: i for i, code in enumerate(codes)}
    ordered = sorted(series.values(), key=lambda s: (
        rank.get(s.code, len(rank)), s.kind != "brand",
        words.get(s.code, []).index(word_key(s.word)) if s.kind == "category" else 0))
    return Sheet(codes=codes, series=[s for s in ordered if s.days],
                 problems=list(problems.values()), infos=list(infos.values()),
                 rows=total, blank=blank)


def _pick(found: list):
    """同一天的几行 →（Value, 截图, record_id, 怎么取的）或 None（对不上，这一天不算）。
    怎么取的：one = 只有一行；same = 几行一样；shot = 截图读数让位给后台原数。"""
    if len(found) == 1:
        value, screenshot, record_id = found[0]
        return value, screenshot, record_id, "one"
    first = found[0][0]
    plain = [item for item in found if not item[1]]
    if all(value.same(first) for value, _shot, _rid in found):
        value, screenshot, record_id = plain[0] if plain else found[0]
        return value, screenshot, record_id, "same"
    if plain and all(value.same(plain[0][0]) for value, _shot, _rid in plain):
        value, screenshot, record_id = plain[0]
        return value, screenshot, record_id, "shot"
    return None


def gap_text(series: Series) -> str:
    """「缺的日子」那一格：「没有」，或「12-01～12-06（6 天）、11-20」，段多了接「…共 9 天」。"""
    gaps = series.gaps()
    if not gaps:
        return "没有"
    parts = []
    for start, end in gaps[:GAP_RANGES]:
        n = (end - start).days + 1
        parts.append(mmdd(start) if n == 1 else f"{mmdd(start)}～{mmdd(end)}（{n} 天）")
    text = "、".join(parts)
    if len(gaps) > GAP_RANGES:
        total = sum((end - start).days + 1 for start, end in gaps)
        text += f"…共 {total} 天"
    return text


def screenshot_text(series: Series) -> str:
    """「截图读数」那一格：「没有」或「104 天里 61 天」。"""
    shots = series.screenshot_days
    return "没有" if not shots else f"{len(series.days)} 天里 {shots} 天"


# ---------- 这一期做出来没有（策略面板那一块，PR-3b）----------
#
# 一个项目一行（`Line`）：本期（执行期，到填到的那天为止）的品牌词合计日均，比「开始前 7 天」那一段。
# 「-」「<N」从不当 0、从不进日均，只拿来核一下（G5）：这几天按 0 算、按上限算，结论一样才下判断。
# 文字都在这里：页面（period_view）只排版、转义，不另拼句子。

# 规则版本：阈值、闸、取整一改就加一（「怎么算的」里写着）。
RULES = "1"
# 本期 ÷ 开始前 7 天：到 UP 算略有起色，到 STRONG 算拉起来了。
UP = Fraction(11, 10)
STRONG = Fraction(13, 10)
# 对照段是开始前几天；本期和对照段各至少要几天有数才下判断。
PRE_DAYS = 7
MIN_DAYS = 7
# 网址里 ?vs= 最多几段、名字最多几个字。
MAX_VS = 3
VS_NAME_CHARS = 8
# 结束了多少天以内，「今天要你定的」那一句提一下。
ENDED_RECENT_DAYS = 14
# 卡片上本期每几天一段。
SEGMENT_DAYS = 10
# 没设开始日期时图上画最近几天。
CHART_DAYS = 60

WORD_FLAT = "没拉起来"
WORD_SOME = "略有起色"
WORD_UP = "拉起来了"
WORDS = (WORD_FLAT, WORD_SOME, WORD_UP)
# 句子、注、卡片里一个都不许有（策略面板改版定的写法）。
CAUSAL = ("因为", "带来", "导致", "靠", "拉出", "会爆", "该投")
FLAT = "持平"
BASELINE = f"开始前 {PRE_DAYS} 天"
TAIL = "{name}的尾巴"
CENSORED = "「<100」「-」"
RECENT = f"最近 {board.DEFAULT_DAYS} 天"

# 这一块整块只说一句的几种（表还没建、在读、没读到……）。`{…}` 是填进去的值，显示前由页面转义。
NOTICES = {
    "none": "没开：面板还没接上飞书里的登记表，截图发 owner。",
    "missing": "搜索指数表还没建：监控投流在监控面板「搜索指数（每周一贴）」点「建表」。",
    "loading": "搜索指数在读，几秒后刷新。",
    "error": "搜索指数这一趟没读到（{name}），1 分钟后再读。",
    "deleted": "搜索指数表在飞书里找不到了：监控投流在监控面板「搜索指数（每周一贴）」点「重新建一张」。",
    "broken": "搜索指数表的位置那一格读不懂：监控面板「搜索指数（每周一贴）」那一块有说明。",
    "column": "搜索指数表里找不到「{column}」这一列，这一块先不算：监控面板「搜索指数（每周一贴）」那一块有说明。",
}

# 句子（`sentence`）。{period} 是本期的名字（「第二期」），{base} 是对照段的名字（「开始前 7 天」）。
G1_PERIOD = "搜索指数没贴，只看帖：{posts}。"
G1_NO_PERIOD = "搜索指数没贴，只看帖：{posts}；执行期没设。"
# 执行期由监控投流填（12-13 夜按建议，owner 还没点头；页头「没设执行期」那句同一个说法）。
G2 = "执行期没设开始日期，判不了：告诉监控投流去流量看板填。搜索指数填到 {filled}。"
G3_NONE = "不下判断：{base}没贴数。{period_level}。"
G3_SOME = "不下判断：{base}只有 {n} 天有数（要 {need} 天）。{period_level}，{base_level}。"
G4_NONE = "不下判断：{period}没贴数。{base_level}。"
G4_SOME = "不下判断：{period}才 {n} 天有数（要 {need} 天）。{mean}{base_level}。"
G5_ZERO = "不下判断：{which}聚光都只显示「<100」「-」，算不出日均。{other}"
G5_SPLIT = ("不下判断：有 {n} 天聚光只显示「<100」「-」，这几天按 0 算和按{hi}算结论不一样。"
            "{period}日均 {pm}{p_left}，{base}日均 {bm}{b_left}。")
G6 = "不下判断：{base}日均是 0，没法比。{period_level}。"
VERDICT = "{word}：{period}日均 {mean}，{clauses}。"
RUNNING = "第 {n} 天，搜索指数填到 {filled}，"
NOT_STARTED = "{start} 才开始，"
ENDED_SHORT = "已结束（{end}），搜索指数填到 {filled}，先按填到的算，"
# 句子后面的灰字注（`notes`）。
NOTE_SHOT = "其中 {n} 天是截图读数，误差可能不小。"
NOTE_CENSORED = "另有 {n} 天聚光只显示「<100」「-」，没算进日均，日均偏高。"
NOTE_CENSORED_LOW = "另有 {n} 天聚光只显示「<100」「-」，没算进日均。"
# 有判词时句子下面那一句（策略面板改版定的原话）。
SUGGESTION = ("策略定：下一期拿什么接搜索（爆贴后跟产品帖、聚光搜索，各几篇、几天）；"
              "投了就填投流列，不然下一期还是分不开。")
# 网址里的对照段用不了时说什么（页面上逐条列出来）。
VS_PROBLEM = "网址里的对照段用不了（{why}），没算"
VS_FORMAT = "表ID:开始:结束[:名字]"
# 卡片（`cards`）。
CARD_INDEX = "搜索指数日均"
CARD_POSTS = "本期帖子"
CARD_WORDS = "品类对照词"
POSTS_SAME = "和流量看板这一期那一格同一个数"
# 没填执行期的：流量看板默认按不限时间摆（2026-12-11），对得上的是选「最近 30 天」那一格。
POSTS_SAME_RECENT = f"和流量看板选「{RECENT}」那一格同一个数"
# 「本期帖子」卡片第二行：这一段里的投流记录（`_boosts`）。只摆数，判词、句子不看它。
BOOST_COUNT = "投流记录 {k} 次"
BOOST_NO_COLUMNS = "表里没有投流列"
UNKNOWN = "待核实"
BOOST_UNKNOWN = f"投流记录{UNKNOWN}"


def half_up(value: Any) -> int:
    """四舍五入到整数（.5 往远离 0 那边进）：110.5 → 111，126.71 → 127。用分数算，不经浮点。"""
    value = Fraction(value)
    if value < 0:
        return -half_up(-value)
    return math.floor(value + Fraction(1, 2))


def pct_text(ratio: Any) -> str:
    """本期 ÷ 对照 → 「高 k%」「低 k%」「持平」。高的往下取整、低的四舍五入：
    判词按比值本身算，这样写不出「没拉起来」配「高 10%」、「略有起色」配「高 30%」。"""
    ratio = Fraction(ratio)
    if ratio >= 1:
        k = math.floor((ratio - 1) * 100)
        return f"高 {k}%" if k else FLAT
    k = half_up((1 - ratio) * 100)
    return f"低 {k}%" if k else FLAT


def verdict(ratio: Any) -> str:
    """本期 ÷ 开始前 7 天 → 判词（`WORDS` 里的一个）：不到 1.1 没拉起来，1.1～1.3 略有起色，1.3 及以上拉起来了。"""
    ratio = Fraction(ratio)
    if ratio >= STRONG:
        return WORD_UP
    return WORD_SOME if ratio >= UP else WORD_FLAT


@dataclass(frozen=True)
class Stretch:
    """一段日子（含头含尾）里一条逐日的数。`days` 是这一段里有数的那几天（按日子排）。

    filled = 有数的天；numeric = 其中是个数的；censored = 其中聚光只显示「-」「<N」的；
    screenshot = 其中截图读数的。日均（`mean`）只算 numeric 那几天；`lo_mean` / `hi_mean` 是把
    「-」「<N」那几天按 0、按上限（`Value.hi`）算进去的日均，只给 G5 核结论用、给卡片写范围，从不当日均显示。"""

    name: str
    start: date
    end: date
    days: tuple = ()
    source: str = ""                 # period / baseline / table / url / category

    @property
    def span(self) -> int:
        return max(0, (self.end - self.start).days + 1)

    @property
    def filled(self) -> int:
        return len(self.days)

    @property
    def numeric(self) -> int:
        return sum(1 for d in self.days if not d.value.censored)

    @property
    def censored(self) -> int:
        return self.filled - self.numeric

    @property
    def screenshot(self) -> int:
        return sum(1 for d in self.days if d.screenshot)

    @property
    def total(self) -> int:
        return sum(d.value.value for d in self.days if not d.value.censored)

    @property
    def hi_total(self) -> int:
        return sum(d.value.hi or 0 for d in self.days if d.value.censored)

    @property
    def mean(self) -> Optional[Fraction]:
        return Fraction(self.total, self.numeric) if self.numeric else None

    @property
    def shown(self) -> Optional[int]:
        """页面上写的日均（四舍五入）；没有一个数 = None。"""
        mean = self.mean
        return None if mean is None else half_up(mean)

    @property
    def lo_mean(self) -> Optional[Fraction]:
        return Fraction(self.total, self.filled) if self.filled else None

    @property
    def hi_mean(self) -> Optional[Fraction]:
        return Fraction(self.total + self.hi_total, self.filled) if self.filled else None

    @property
    def hi_is_99(self) -> bool:
        """「-」「<N」那几天上限都是 99（「-」和「<100」）：句子里写「按 99 算」。"""
        return all(d.value.hi == DASH_HI for d in self.days if d.value.censored)

    def range_text(self) -> str:
        return f"{mmdd(self.start)}～{mmdd(self.end)}"


def stretch(series: Optional[Series], start: date, end: date, *, name: str = "",
            source: str = "") -> Stretch:
    """一条逐日的数在 start～end（含头含尾）那一段。series 是 None、end 早于 start = 空的一段。"""
    days: tuple = ()
    if series is not None and end >= start:
        days = tuple(series.days[d] for d in sorted(series.days) if start <= d <= end)
    return Stretch(name=name, start=start, end=end, days=days, source=source)


@dataclass(frozen=True)
class Judgement:
    """过闸的结果。gate：G1～G6 之一（过不了，只给数）或 None（下了判词）。
    why（只有 G5）：zero = 有一段一个数都没有；split = 按 0 算和按上限算结论不一样。"""

    gate: Optional[str] = None
    verdict: Optional[str] = None
    ratio: Optional[Fraction] = None
    pct: str = ""
    why: str = ""


def _word(num: Optional[Fraction], den: Optional[Fraction]) -> Optional[str]:
    if num is None or den is None:
        return None
    if den == 0:
        return WORD_UP if num > 0 else None
    return verdict(num / den)


def judge(period: Optional[Stretch], baseline: Optional[Stretch], *, pasted: bool = True) -> Judgement:
    """本期、开始前 7 天 → 判词或闸。从上往下，第一条满足的生效：

    * G1 这个项目代号一行品牌词合计都没贴（`pasted` 为假）；
    * G2 执行期没设开始日期（period / baseline 是 None）；
    * G3 开始前 7 天不到 7 天有数；G4 本期不到 7 天有数；
    * G5 有一段一个数都没有；或者「-」「<N」那几天不算 / 按 0 算 / 按上限算，判词不一样
      （按 0、按上限各取最极端的配法：本期按 0 配对照按上限、本期按上限配对照按 0）；
    * G6 开始前 7 天日均（四舍五入）是 0，没法比。
    都过了：比值 = 本期日均 ÷ 对照日均（只算有数的天，分数精确），判词和百分比都按它算。"""
    if not pasted:
        return Judgement(gate="G1")
    if period is None or baseline is None:
        return Judgement(gate="G2")
    if baseline.filled < MIN_DAYS:
        return Judgement(gate="G3")
    if period.filled < MIN_DAYS:
        return Judgement(gate="G4")
    if not period.numeric or not baseline.numeric:
        return Judgement(gate="G5", why="zero")
    if period.censored or baseline.censored:
        words = {_word(period.mean, baseline.mean),
                 _word(period.lo_mean, baseline.hi_mean),
                 _word(period.hi_mean, baseline.lo_mean)}
        if len(words) > 1 or None in words:
            return Judgement(gate="G5", why="split")
    if baseline.shown == 0:
        return Judgement(gate="G6")
    ratio = Fraction(period.total * baseline.numeric, baseline.total * period.numeric)
    return Judgement(verdict=verdict(ratio), ratio=ratio, pct=pct_text(ratio))


@dataclass(frozen=True)
class VsEntry:
    """网址里的一段对照（`?vs=表ID:开始:结束[:名字]`）。`text` 是规整过的那一段，再加一段时照抄回网址；
    `index` 是网址里的第几段（从 1 数）。"""

    table_id: str
    start: date
    end: date
    name: str
    text: str
    index: int = 0


def _vs_values(params: Any) -> list:
    if params is None:
        return []
    if isinstance(params, str):
        return [params]
    if isinstance(params, dict):
        values = params.get("vs") or []
        return [values] if isinstance(values, str) else list(values)
    return list(params)


def parse_vs(params: Any, table_ids, periods: Optional[dict] = None) -> tuple[dict, list]:
    """网址里的对照段 →（{table_id: [VsEntry]}，用不了的那几段说什么）。

    params 是 `parse_qs` 的结果（只看 `vs`），也可以直接给一串。每段 `表ID:YYYY-MM-DD:YYYY-MM-DD[:名字]`，
    名字最多 8 个字，不写就叫「MM-DD～MM-DD」。只认 `table_ids` 里的表（这一块摆出来的那几张）：一段只加在
    它写的那张表上，不串到别的表。用不了的不猜，逐条说（`VS_PROBLEM`）：格式不对、表不在这一块、日期看不懂、
    开始晚于结束、名字太长、和那张表的本期重叠、和前面一段重复、超过 3 段。不存。"""
    known = {str(t) for t in table_ids or ()}
    periods = periods or {}
    out: dict = {}
    problems: list = []
    seen: set = set()
    used = 0
    for index, value in enumerate(_vs_values(params), 1):
        text = _nfkc(value).strip()
        if not text:
            continue
        why = ""
        entry = None
        if used >= MAX_VS:
            why = f"最多 {MAX_VS} 段"
        else:
            parts = text.split(":", 3)
            if len(parts) < 3:
                why = f"要写成 {VS_FORMAT}"
            else:
                table_id, first, last = (p.strip() for p in parts[:3])
                name = parts[3].strip() if len(parts) == 4 else ""
                start, end = board.parse_day(first), board.parse_day(last)
                if table_id not in known:
                    why = "这一块没有这张表"
                elif start is None or end is None:
                    why = "日期要写成 YYYY-MM-DD"
                elif start > end:
                    why = "开始晚于结束"
                elif len(name) > VS_NAME_CHARS:
                    why = f"名字最多 {VS_NAME_CHARS} 个字"
                elif _overlaps(periods.get(table_id), start, end):
                    why = "和本期重叠"
                elif (table_id, start, end) in seen:
                    why = "和前面一段重复"
                else:
                    shown = name or f"{mmdd(start)}～{mmdd(end)}"
                    canon = f"{table_id}:{start.isoformat()}:{end.isoformat()}" + (f":{name}" if name else "")
                    entry = VsEntry(table_id=table_id, start=start, end=end, name=shown, text=canon,
                                    index=index)
        if entry is None:
            problems.append(VS_PROBLEM.format(why=f"第 {index} 段：{why}"))
            continue
        seen.add((entry.table_id, entry.start, entry.end))
        out.setdefault(entry.table_id, []).append(entry)
        used += 1
    return out, problems


def _overlaps(period: Optional[board.Period], start: date, end: date) -> bool:
    if period is None:
        return False
    first, last = board.parse_day(period.start), board.parse_day(period.end)
    if first is None:
        return False
    return end >= first and (last is None or start <= last)


@dataclass(frozen=True)
class Comparison:
    """一段额外的对照：同一个代号上一张表的执行期（source=table，`table_id` 是那张表），或网址里加的
    （source=url，`table_id` 是这一块的表）。只给数、不给判词。
    in_sentence：进不进句子（有判词、这一段满 7 天有数、一天「-」「<N」都没有、日均不是 0）；
    不进的、又不能比的，卡片上写 `card` 那一句（为什么不比）。"""

    stretch: Stretch
    source: str
    table_id: str
    ratio: Optional[Fraction]
    pct: str
    in_sentence: bool
    card: str = ""

    @property
    def usable(self) -> bool:
        return not self.card


@dataclass(frozen=True)
class Category:
    """一个品类对照词：本期、开始前 7 天各一段。不够 7 天有数（或一个数都没有）的只写「数不够」，从不给判词。"""

    word: str
    period: Stretch
    baseline: Stretch
    enough: bool
    pct: str

    def text(self) -> str:
        if not self.enough:
            return f"{self.word}：数不够"
        tail = f"（{self.pct}）" if self.pct else ""
        return (f"{self.word}：{self.period.name} {self.period.shown} / "
                f"{self.baseline.name} {self.baseline.shown}{tail}")


@dataclass(frozen=True)
class Segment:
    """本期每 10 天一段：mean 是这几天的日均（四舍五入，没有一个数 = None）；full = 满 10 天。"""

    start: date
    end: date
    numeric: int
    mean: Optional[int]
    full: bool

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def text(self) -> str:
        if self.mean is None:
            return "没数"
        return str(self.mean) if self.full else f"{self.mean}（{self.days} 天）"


@dataclass(frozen=True)
class DayRow:
    """「明细」和图上的一天：原值照原样（页面转义）。where：period / baseline / comparison / 空（哪段都不算）；
    where_name 是那一段的名字（「第二期」「开始前 7 天」「第一期」）。"""

    day: date
    raw: str
    value: Optional[int]
    kind: str
    hi: Optional[int]
    screenshot: bool
    where: str
    where_name: str
    record_id: str


@dataclass(frozen=True)
class CardLine:
    """卡片上的一行：大字 + 小字（都是纯文本，页面转义）。"""

    main: str
    small: str = ""


@dataclass(frozen=True)
class Card:
    title: str
    lines: tuple


@dataclass
class Line:
    """这一块里的一个项目（一张表）：本期、对照、判词或闸、句子、注、发帖数、品类词。

    period 是存着的执行期（`board.Period`，没设 = None）；series 是这个代号的品牌词合计（没贴 = None）；
    stretch / baseline 只有设了开始日期、也贴了数才有（G1、G2 时是 None）。
    posts / hot 就是流量看板这一期那一格（`board.build` 按各项目执行期：CAT_ALL、CAT_HOT + CAT_SUPER），
    表里缺那一列 = None（待核实）；posts_span 是那一格数的是哪段（「第二期」或「最近 30 天」）。
    boosts 是同一段里的投流记录条数（`_boosts`）；boost_by_day 是同一份投流记录按日子数的（图上的竖线，`boost_days`）。"""

    table_id: str
    label: str
    code: str
    name: str
    period: Optional[board.Period] = None
    ended: bool = False
    running_day: Optional[int] = None
    series: Optional[Series] = None
    stretch: Optional[Stretch] = None
    baseline: Optional[Stretch] = None
    tail: str = ""
    comparisons: list = field(default_factory=list)
    judgement: Judgement = field(default_factory=Judgement)
    posts: Optional[int] = None
    hot: Optional[int] = None
    posts_span: str = ""
    # 投流记录：帖子数那一段里的条数（`_boosts`）；None = 不知道（读表失败、没算）或表里没有投流列（boosts_missing）。
    boosts: Optional[int] = None
    boosts_missing: bool = False
    # 同一份投流记录按日子数：{日子: 条数}（整份，不截段；图上只画图里那几天，`boost_days`）。None 和 boosts 一样是不知道或没有投流列。
    boost_by_day: Optional[dict] = None
    category: list = field(default_factory=list)
    sentence: str = ""
    notes: list = field(default_factory=list)
    suggestion: str = ""

    @property
    def gate(self) -> Optional[str]:
        return self.judgement.gate

    @property
    def verdict(self) -> Optional[str]:
        return self.judgement.verdict

    @property
    def start(self) -> Optional[date]:
        return board.parse_day(self.period.start) if self.period else None

    @property
    def end(self) -> Optional[date]:
        return board.parse_day(self.period.end) if self.period else None

    @property
    def filled_to(self) -> Optional[date]:
        return self.series.filled_to if self.series is not None else None


@dataclass(frozen=True)
class Head:
    """页头「数到哪天」里的一个项目代号：填到哪天（晚了的是还在贴的几条里最早的那天）、
    品牌词合计里几天是截图读数、是不是晚了（早于该贴到的那天）。"""

    code: str
    filled_to: date
    screenshot: int
    late: bool


@dataclass
class Result:
    """整块：表读得怎么样 + 一个项目一行（`lines`，面板顺序）。

    state 就是 `Snapshot.state`（ready / missing / deleted / loading / error / broken）；不是 ready、
    或者表里缺必要的列时 `notice` 是整块唯一的那一句，`lines` 是空的。read_at_ms 是最近一次读成的时刻（毫秒）。
    vs 是网址里用得上的对照段（网址里的顺序），vs_problems 是用不了的那几段说什么。"""

    state: str
    now_ms: int
    today: date
    expected: date
    notice: str = ""
    read_at_ms: Optional[int] = None
    read_error: str = ""
    refreshing: bool = False
    rows: int = 0
    problems: int = 0
    sheet: Optional[Sheet] = None
    periods: dict = field(default_factory=dict)
    vs: list = field(default_factory=list)
    vs_problems: list = field(default_factory=list)
    lines: list = field(default_factory=list)
    heads: list = field(default_factory=list)

    @property
    def monday(self) -> bool:
        return monday_after_noon(self.now_ms)


def periods_of(snapshot: Any) -> dict:
    """Feed 那一份里顺手读的「面板设置」board.periods 那一格 → {table_id: board.Period}。没有 = 空。"""
    return board.stored_periods(getattr(snapshot, "periods_raw", None))


def pairs(items) -> list:
    """[(table_id, 项目名)]：认 strategy.ProjectLine / summary.ProjectSnapshot（有 table_id、label）、
    (table_id, 项目名) 对，或者只有 table_id 的字符串（项目名就当是它）。策略面板块④（directions）也用。"""
    out = []
    for item in items or ():
        if isinstance(item, str):
            out.append((item, item))
        elif isinstance(item, (tuple, list)):
            out.append((str(item[0]), str(item[1])))
        else:
            out.append((str(getattr(item, "table_id", "")), str(getattr(item, "label", ""))))
    return out


def superseded(table_id: str, label: str, periods: dict, everyone: list, today: date) -> bool:
    """这张表的执行期结束了、同一个代号已经有下一张表开始了（开始日期晚于它的结束、不晚于今天）：
    它不再单独摆一行，只当下一张的对照（「比第一期」）。策略面板块④（directions）摆哪几张表也按它。"""
    period = periods.get(table_id)
    end = board.parse_day(period.end) if period else None
    code = project_code(label)
    if end is None or not code:
        return False
    for other_id, other_label in everyone:
        if other_id == table_id or project_code(other_label) != code:
            continue
        other = periods.get(other_id)
        start = board.parse_day(other.start) if other else None
        if start is not None and end < start <= today:
            return True
    return False


def ended_recently(board_projects, periods: dict, now_ms: int, tables=None) -> list:
    """项目条上执行期在今天前 14 天到昨天之间结束的项目：[(项目名, 结束那天)]，项目条的顺序。
    「今天要你定的」那一句用：「DEMO_phase2 执行期 12-09 结束了 → 定下一期拿什么接搜索」。
    同一个代号下一张表已经开始了的不算（那一期的事已经定过了，它只当下一张的对照）；`tables`
    是面板上所有的表（[(table_id, 项目名)] 或 ProjectSnapshot），不给就只在项目条里找下一张。"""
    today = beijing_today(now_ms)
    periods = periods or {}
    first, last = today - timedelta(days=ENDED_RECENT_DAYS), today - timedelta(days=1)
    strip = pairs(board_projects)
    everyone = pairs(tables) if tables is not None else strip
    out = []
    for table_id, label in strip:
        period = periods.get(table_id)
        end = board.parse_day(period.end) if period else None
        if end is None or not first <= end <= last:
            continue
        if superseded(table_id, label, periods, everyone, today):
            continue
        out.append((label, end))
    return out


def _table_name(label: str) -> str:
    """一张表当对照时叫什么：项目名末尾有 phaseN 的叫「第N期」，没有的就叫项目名。"""
    name = period_name(label)
    return name if name != "本期" else str(label)


def previous_table(table_id: str, code: str, start: date, everyone: list, periods: dict):
    """同一个代号、执行期两头都填了、结束早于这一期开始的表里，结束最晚的那张：(table_id, 项目名, 开始, 结束)；
    没有 = None。策略面板块④（directions）的「上期」也是它。"""
    found = None
    for other_id, other_label in everyone:
        if other_id == table_id or project_code(other_label) != code:
            continue
        other = periods.get(other_id)
        if other is None:
            continue
        first, last = board.parse_day(other.start), board.parse_day(other.end)
        if first is None or last is None or last >= start:
            continue
        if found is None or last > found[3]:
            found = (other_id, other_label, first, last)
    return found


# 老名字照旧能用（2026-12 块④要用，改成公开的名字）。
_pairs = pairs
_superseded = superseded
_previous = previous_table


def _tail(table_id: str, code: str, start: date, everyone: list, periods: dict) -> str:
    """开始前 7 天落在同一个代号哪一期里：执行期两头都填了、开始早于这一期、和 start−7…start−1 有重叠的表里
    开始最晚的那张的名字（「第一期」）；没有 = 空。和 `previous_table` 分开判断：两期共用边界那天（上一期结束 =
    这一期开始）时，开始前 7 天整段都在上一期里，句子里也要写明是它的尾巴。"""
    first_day, last_day = start - timedelta(days=PRE_DAYS), start - timedelta(days=1)
    found = None
    for other_id, other_label in everyone:
        if other_id == table_id or project_code(other_label) != code:
            continue
        other = periods.get(other_id)
        if other is None:
            continue
        first, last = board.parse_day(other.start), board.parse_day(other.end)
        if first is None or last is None or first >= start or last < first_day:
            continue
        if found is None or first > found[0]:
            found = (first, other_label)
    return _table_name(found[1]) if found is not None else ""


def _posts(overview: Any, settings: Optional[Settings], table_ids: list, periods: dict,
           now_ms: int, post_cache: Optional[dict] = None) -> dict:
    """流量看板这一期那一格：{table_id: (发帖, 爆帖, 按自己的执行期数的)}。

    就是 `board.build(overview, settings, BoardQuery(per_project=True), periods=…)` 那几格（只是把要的表
    都点名，一篇都没有的也有一列，格子里的数不变）：执行期设了的按执行期，没设的看最近 30 天。
    **不用 `BoardQuery()`**：那是统一的最近 30 天，执行期以前发的帖也会算进来。
    爆帖 = 爆贴 + 大爆（一篇只算一档）；表里缺「流量状态」那一列、读表失败 = None（待核实）。"""
    if overview is None or not table_ids:
        return {}
    query = board.BoardQuery(per_project=True, tables=tuple(table_ids))
    built = board.build(overview, settings or Settings(), query, now_ms=now_ms, periods=periods,
                        post_cache=post_cache)
    out: dict = {}
    for col in built.columns:
        hot, top = _count(col, board.CAT_HOT), _count(col, board.CAT_SUPER)
        out[col.table_id] = (_count(col, board.CAT_ALL),
                             None if hot is None or top is None else hot + top, col.own_period)
    return out


def _boosts(overview: Any, table_ids: list, periods: dict, today: date) -> dict:
    """投流记录：{table_id: (条数或 None, 表里没有投流列, {日子: 条数} 或 None)}。读的是读表时挂在项目快照上的那一份
    （`boosts` 属性，boosts.BoostLog），不另读飞书；读表失败、没有那一份的不在里面（卡片写待核实）。

    条数（卡片）数的是和帖子数同一段：设了执行期的按执行期（北京时间，含头含尾，哪头空着哪头不限），没设的最近 30 天
    （含今天，和流量看板那一格一样）。记录本来就没有今天以后的（boosts 那边算认不出），所以执行期没填结束的数到今天。
    按日子数的是同一份记录整份（同一天几条合成一个数），图上那几天由 `boost_days` 截。"""
    wanted = set(table_ids)
    out: dict = {}
    for project in getattr(overview, "projects", None) or ():
        table_id = getattr(project, "table_id", "")
        log = getattr(project, "boosts", None)
        if table_id not in wanted or log is None or getattr(project, "error", ""):
            continue
        if log.columns_missing:
            out[table_id] = (None, True, None)
            continue
        period = periods.get(table_id)
        if period is not None and period.is_set:
            first, last = board.parse_day(period.start), board.parse_day(period.end)
        else:
            first, last = today - timedelta(days=board.DEFAULT_DAYS - 1), today
        by_day: dict = {}
        for record in log.records:
            by_day[record.day] = by_day.get(record.day, 0) + 1
        out[table_id] = (log.count_between(first, last), False, by_day)
    return out


def _count(col: board.BoardColumn, cat: str) -> Optional[int]:
    cell = col.cells.get(cat)
    return None if cell is None else cell.count


def _compare(period: Stretch, other: Stretch, source: str, table_id: str, judged: bool) -> Comparison:
    ratio = None
    if period.numeric and other.numeric and other.total:
        ratio = Fraction(period.total * other.numeric, other.total * period.numeric)
    card = ""
    head = f"{other.name} {other.range_text()}："
    if not other.filled:
        card = head + "没贴数，不比"
    elif other.censored:
        card = head + f"{other.filled} 天里 {other.censored} 天聚光只显示{CENSORED}，日均算不准，不比"
    elif other.filled < MIN_DAYS:
        card = head + f"只有 {other.filled} 天有数，不比"
    elif not other.shown:
        card = head + "日均是 0，不比"
    in_sentence = not card and judged and ratio is not None
    return Comparison(stretch=other, source=source, table_id=table_id, ratio=ratio,
                      pct=pct_text(ratio) if ratio is not None else "", in_sentence=in_sentence,
                      card=card)


def _category(series: Series, period: Stretch, baseline: Stretch) -> Category:
    mine = stretch(series, period.start, period.end, name=period.name, source="category")
    base = stretch(series, baseline.start, baseline.end, name=baseline.name, source="category")
    enough = (mine.filled >= MIN_DAYS and base.filled >= MIN_DAYS
              and bool(mine.numeric) and bool(base.numeric))
    pct = ""
    if enough and base.total:
        pct = pct_text(Fraction(mine.total * base.numeric, base.total * mine.numeric))
    return Category(word=series.word, period=mine, baseline=base, enough=enough, pct=pct)


def _line(table_id: str, label: str, *, the_sheet: Sheet, periods: dict, everyone: list,
          vs: list, posts: dict, today: date, now_ms: int, boosts: Optional[dict] = None) -> Line:
    code = project_code(label)
    period = periods.get(table_id)
    count, hot, own = posts.get(table_id, (None, None, bool(period and period.is_set)))
    boost_count, boost_missing, boost_by_day = (boosts or {}).get(table_id, (None, False, None))
    series = None
    if code:
        series = next((s for s in the_sheet.series if s.code == code and s.kind == "brand"), None)
    line = Line(table_id=table_id, label=label, code=code, name=period_name(label), period=period,
                ended=bool(period and period.ended(now_ms)), series=series, posts=count, hot=hot,
                posts_span=period_name(label) if own else RECENT, boosts=boost_count,
                boosts_missing=boost_missing, boost_by_day=boost_by_day)
    start, end = line.start, line.end
    if start is not None and not line.ended and today >= start:
        line.running_day = (today - start).days + 1
    if series is None:
        line.judgement = judge(None, None, pasted=False)
    elif start is None:
        line.judgement = judge(None, None)
    else:
        last = series.filled_to if end is None else min(end, series.filled_to)
        line.stretch = stretch(series, start, last, name=line.name, source="period")
        first_day, last_day = start - timedelta(days=PRE_DAYS), start - timedelta(days=1)
        prev = previous_table(table_id, code, start, everyone, periods)
        line.tail = _tail(table_id, code, start, everyone, periods)
        name = BASELINE + (f"（{TAIL.format(name=line.tail)}）" if line.tail else "")
        line.baseline = stretch(series, first_day, last_day, name=name, source="baseline")
        line.judgement = judge(line.stretch, line.baseline)
        judged = line.judgement.verdict is not None
        others = []
        if prev is not None:
            others.append((stretch(series, prev[2], prev[3], name=_table_name(prev[1]), source="table"),
                           "table", prev[0]))
        for entry in vs:
            if prev is not None and (entry.start, entry.end) == (prev[2], prev[3]):
                continue                                # 和自动比的那一段一样，不重复
            if (entry.start, entry.end) == (first_day, last_day):
                continue                                # 就是开始前 7 天，已经在比了
            others.append((stretch(series, entry.start, entry.end, name=entry.name, source="url"),
                           "url", table_id))
        line.comparisons = [_compare(line.stretch, other, source, tid, judged)
                            for other, source, tid in others]
        line.category = [_category(s, line.stretch, line.baseline) for s in the_sheet.series
                         if s.code == code and s.kind == "category"]
    line.sentence = sentence(line)
    line.notes = notes(line)
    line.suggestion = SUGGESTION if line.verdict else ""
    return line


def _chosen(projects: list, board_projects, periods: dict, the_sheet: Sheet, today: date) -> list:
    """这一块摆哪几张表（面板顺序）：项目条上的项目，加上代号贴了品牌词合计、又设了执行期的表；
    同一个代号下一张表已经开始了的老表不单独摆（`superseded`，它只当对照）。"""
    strip = {table_id for table_id, _ in pairs(board_projects)}
    pasted = {s.code for s in the_sheet.series if s.kind == "brand"}
    everyone = [(p.table_id, p.label) for p in projects]
    out = []
    for table_id, label in everyone:
        period = periods.get(table_id)
        if table_id not in strip and not (project_code(label) in pasted and period and period.is_set):
            continue
        if superseded(table_id, label, periods, everyone, today):
            continue
        out.append((table_id, label))
    return out


def _notice(state: str, snapshot: Any) -> str:
    if state == "error":
        return NOTICES["error"].format(name=getattr(snapshot, "error", "") or "?")
    return NOTICES.get(state, NOTICES["loading"])


def build(overview: Any, settings: Optional[Settings], board_projects, snapshot: Any,
          vs: Any = None, *, now_ms: int, post_cache: Optional[dict] = None) -> Optional[Result]:
    """策略面板「这一期做出来没有」整块要的东西。**纯函数：不读飞书、不看钟**（今天由 now_ms 给）。

    * overview：面板缓存里那份 summary.Overview（策略面板本来就用的那份）。发帖、爆帖数在这里面现算：
      调 `board.build(…, BoardQuery(per_project=True), periods=…)`，和流量看板这一期那一格同一个数
      （board 也是纯函数，用例造一个 Overview 就能测，所以不让面板先算好再传进来）。
    * settings：config.Settings（标签名，算爆帖用）。
    * board_projects：策略面板的项目条（strategy.Board.projects；有 table_id、label 的都行）。
    * snapshot：manual_numbers.Feed.view() 那一份（state、rows、periods_raw、read_at、error、row_count、
      missing、refreshing）。**None = 没接登记表，回 None**（页面写「没开」，/api/strategy 给 null）。
      执行期用它里面的 periods_raw（后台读表那一趟顺手读的），打开页面不等飞书。
    * vs：网址查询串（`parse_qs` 的结果）或 None；只看 `vs`。
    * now_ms：此刻（毫秒）。

    摆哪几张表见 `_chosen`；一张一行，句子、注、建议都算好了（`Line`）。"""
    if snapshot is None:
        return None
    today = beijing_today(now_ms)
    state = str(getattr(snapshot, "state", "") or "loading")
    read_at = getattr(snapshot, "read_at", None)
    periods = periods_of(snapshot)
    result = Result(state=state, now_ms=now_ms, today=today, expected=expected_to(now_ms),
                    read_at_ms=int(read_at * 1000) if read_at else None,
                    read_error=str(getattr(snapshot, "error", "") or ""),
                    refreshing=bool(getattr(snapshot, "refreshing", False)),
                    rows=int(getattr(snapshot, "row_count", 0) or 0), periods=periods)
    if state != "ready":
        result.notice = _notice(state, snapshot)
        return result
    missing = tuple(getattr(snapshot, "missing", ()) or ())
    if missing:
        result.notice = NOTICES["column"].format(column=missing[0])
        return result
    projects = list(getattr(overview, "projects", None) or [])
    labels = [p.label for p in projects]
    closed = list(getattr(overview, "disabled_tables", None) or [])
    the_sheet = sheet(getattr(snapshot, "rows", ()) or (), labels, today, closed=closed)
    result.sheet = the_sheet
    result.problems = the_sheet.problem_count
    chosen = _chosen(projects, board_projects, periods, the_sheet, today)
    by_table, result.vs_problems = parse_vs(vs, [t for t, _ in chosen], periods)
    result.vs = sorted((e for entries in by_table.values() for e in entries), key=lambda e: e.index)
    posts = _posts(overview, settings, [t for t, _ in chosen], periods, now_ms, post_cache)
    boost_counts = _boosts(overview, [t for t, _ in chosen], periods, today)
    everyone = [(p.table_id, p.label) for p in projects]
    for table_id, label in chosen:
        result.lines.append(_line(table_id, label, the_sheet=the_sheet, periods=periods,
                                  everyone=everyone, vs=by_table.get(table_id, []), posts=posts,
                                  today=today, now_ms=now_ms, boosts=boost_counts))
    result.heads = _heads(result.lines, the_sheet, result.expected)
    return result


def _heads(lines: list, the_sheet: Sheet, expected: date) -> list:
    behind = dict(the_sheet.behind(expected))
    out, seen = [], set()
    for line in lines:
        if line.series is None or line.code in seen:
            continue
        seen.add(line.code)
        out.append(Head(code=line.code, filled_to=behind.get(line.code, line.series.filled_to),
                        screenshot=line.series.screenshot_days, late=line.code in behind))
    return out


# ---------- 句子 ----------


def _named(name: str, inner: str) -> str:
    """「开始前 7 天」+「127」→「开始前 7 天（127）」；名字本身带括号的并进去：
    「开始前 7 天（第一期的尾巴）」→「开始前 7 天（第一期的尾巴，127）」。"""
    if name.endswith("）"):
        return f"{name[:-1]}，{inner}）"
    return f"{name}（{inner}）"


def _lead(text: str) -> str:
    """接在「比」「和」后面：开头是字母、数字的（网址里没起名字的「09-01～10-31」）隔一个空格。"""
    return f" {text}" if text[:1].isascii() and text[:1].isalnum() else text


def _level(name: str, part: Stretch) -> str:
    if not part.filled:
        return f"{name}没贴数"
    if not part.numeric:
        return f"{name}聚光都只显示{CENSORED}"
    return f"{name}日均 {part.shown}"


def _clause(part: Stretch, pct: str) -> str:
    named = _lead(_named(part.name, str(part.shown)))
    return f"和{named}{FLAT}" if pct == FLAT else f"比{named}{pct}"


def _posts_phrase(span: str, posts: Optional[int], hot: Optional[int]) -> str:
    if posts is None:
        return f"{span}的帖子数{UNKNOWN}"
    if hot is None:
        return f"{span} {posts} 篇、爆几篇{UNKNOWN}"
    return f"{span} {posts} 篇、爆 {hot} 篇"


def _prefix(line: Line) -> str:
    """本期还在跑：「第 n 天，搜索指数填到 MM-DD，」；结束了、数没填到结束那天：「已结束（…），…先按填到的算，」。"""
    if line.stretch is None or line.start is None or line.filled_to is None:
        return ""
    filled = mmdd(line.filled_to)
    if not line.ended:
        if line.running_day is None:
            return NOT_STARTED.format(start=mmdd(line.start))
        return RUNNING.format(n=line.running_day, filled=filled)
    if line.end is not None and line.filled_to < line.end:
        return ENDED_SHORT.format(end=mmdd(line.end), filled=filled)
    return ""


def sentence(line: Line) -> str:
    """这个项目那一句（纯文本，页面转义）。模板见上面 G1～G6、VERDICT；句子里的每个数卡片上都有（`cards`）。"""
    j = line.judgement
    if j.gate == "G1":
        phrase = _posts_phrase(line.posts_span, line.posts, line.hot)
        return (G1_NO_PERIOD if line.posts_span == RECENT else G1_PERIOD).format(posts=phrase)
    if j.gate == "G2":
        return G2.format(filled=mmdd(line.filled_to))
    p, b = line.stretch, line.baseline
    pname, bname = p.name, b.name
    if j.gate == "G3":
        if not b.filled:
            body = G3_NONE.format(base=_named(bname, b.range_text()), period_level=_level(pname, p))
        else:
            body = G3_SOME.format(base=_named(bname, b.range_text()), n=b.filled, need=MIN_DAYS,
                                  period_level=_level(pname, p),
                                  base_level=_level(f"{bname}那 {b.filled} 天", b))
    elif j.gate == "G4":
        if not p.filled:
            body = G4_NONE.format(period=pname, base_level=_level(bname, b))
        else:
            mean = f"日均 {p.shown}，" if p.numeric else ""
            body = G4_SOME.format(period=pname, n=p.filled, need=MIN_DAYS, mean=mean,
                                  base_level=_level(bname, b))
    elif j.gate == "G5" and j.why == "zero":
        if not p.numeric and not b.numeric:
            body = G5_ZERO.format(which=f"{pname}和{bname}", other="")
        elif not p.numeric:
            body = G5_ZERO.format(which=pname, other=_level(bname, b) + "。")
        else:
            body = G5_ZERO.format(which=bname, other=_level(pname, p) + "。")
    elif j.gate == "G5":
        # 「按 99 算」：数字两边空一格；「按显示的上限算」：汉字连着写，不空。
        hi = " 99 " if p.hi_is_99 and b.hi_is_99 else "显示的上限"
        body = G5_SPLIT.format(n=p.censored + b.censored, hi=hi, period=pname, pm=p.shown,
                               p_left=f"（没算这 {p.censored} 天）" if p.censored else "",
                               base=bname, bm=b.shown,
                               b_left=f"（没算这 {b.censored} 天）" if b.censored else "")
    elif j.gate == "G6":
        body = G6.format(base=bname, period_level=_level(pname, p))
    else:
        clauses = [_clause(b, j.pct)] + [_clause(c.stretch, c.pct) for c in line.comparisons
                                         if c.in_sentence]
        body = VERDICT.format(word=j.verdict, period=pname, mean=p.shown, clauses="，".join(clauses))
    return _prefix(line) + body


def notes(line: Line) -> list:
    """句子后面的灰字：几天是截图读数（数的是句子里那几段）；几天「-」「<N」没算进日均（G5 自己说过了不再说）。"""
    j = line.judgement
    if j.gate in ("G1", "G2") or line.stretch is None:
        return []
    parts = [line.stretch, line.baseline] + [c.stretch for c in line.comparisons if c.in_sentence]
    out = []
    # 几段可能重叠（开始前 7 天是上一期的尾巴、网址里加的段），按日子数，一天只算一次。
    shots = len({d.day for part in parts if part is not None for d in part.days if d.screenshot})
    if shots:
        out.append(NOTE_SHOT.format(n=shots))
    if j.gate != "G5":
        left = [part for part in (line.stretch, line.baseline) if part.numeric and part.censored]
        n = sum(part.censored for part in left)
        if n:
            high = all(part.mean >= DASH_HI for part in left)
            out.append((NOTE_CENSORED if high else NOTE_CENSORED_LOW).format(n=n))
    return out


# ---------- 卡片、分段、明细、图 ----------


def segments(line: Line) -> list:
    """本期每 10 天一段（从开始那天数，最后一段不满 10 天的照实算）。"""
    part = line.stretch
    if part is None or part.end < part.start:
        return []
    out = []
    first = part.start
    while first <= part.end:
        last = min(first + timedelta(days=SEGMENT_DAYS - 1), part.end)
        piece = stretch(line.series, first, last)
        out.append(Segment(start=first, end=last, numeric=piece.numeric, mean=piece.shown,
                           full=(last - first).days + 1 == SEGMENT_DAYS))
        first += timedelta(days=SEGMENT_DAYS)
    return out


def segments_text(line: Line) -> str:
    """「第二期每 10 天：115、111、106」；不到两段不写。"""
    pieces = segments(line)
    if len(pieces) < 2:
        return ""
    return f"{line.name}每 {SEGMENT_DAYS} 天：" + "、".join(piece.text() for piece in pieces)


def _small(part: Stretch, *, always_filled: bool = False) -> list:
    bits = [part.range_text()]
    if always_filled or part.filled < part.span:
        bits.append(f"{part.filled} 天有数")
    if part.censored:
        bits.append(f"{part.censored} 天只显示{CENSORED}")
    if part.screenshot:
        bits.append(f"其中 {part.screenshot} 天截图读数")
    return bits


def _index_card(line: Line) -> Optional[Card]:
    series = line.series
    if series is None:
        return None
    if line.stretch is None:
        return Card(CARD_INDEX, (CardLine(f"品牌词合计填到 {mmdd(series.filled_to)}",
                                          f"共 {len(series.days)} 天有数"),))
    p, b, j = line.stretch, line.baseline, line.judgement
    shown = lambda part: "—" if part.shown is None else str(part.shown)       # noqa: E731
    if p.end < p.start:
        small = [f"{mmdd(p.start)} 开始", f"搜索指数填到 {mmdd(series.filled_to)}"]
    else:
        small = _small(p, always_filled=True)
    if line.end is not None and p.end < line.end:
        small.append(f"执行期到 {mmdd(line.end)}")
    if line.running_day is not None:
        small.append(f"今天第 {line.running_day} 天")
    lines = [CardLine(f"{p.name} {shown(p)}", " · ".join(small))]
    base_small = _small(b)
    if j.verdict:
        base_small.append(f"{p.name}{j.pct}")
    lines.append(CardLine(f"{b.name} {shown(b)}", " · ".join(base_small)))
    for comp in line.comparisons:
        if not comp.usable:
            lines.append(CardLine(comp.card))
            continue
        bits = _small(comp.stretch)
        if j.verdict and comp.pct:
            bits.append(f"{p.name}{comp.pct}")
        lines.append(CardLine(f"{comp.stretch.name} {shown(comp.stretch)}", " · ".join(bits)))
    text = segments_text(line)
    if text:
        lines.append(CardLine(text))
    cut = [part for part in (p, b) if part.censored]
    if cut:
        n = sum(part.censored for part in cut)
        span = "0～99 " if all(part.hi_is_99 for part in cut) else "0 到显示的上限"
        ranges = "，".join(f"{part.name}日均 {half_up(part.lo_mean)}～{half_up(part.hi_mean)}"
                          for part in cut)
        lines.append(CardLine(f"把{CENSORED}那 {n} 天按 {span}算：{ranges}"))
    return Card(CARD_INDEX, tuple(lines))


def _posts_card(line: Line) -> Card:
    if line.posts is None:
        main = f"帖子数{UNKNOWN}"
    elif line.hot is None:
        main = f"发 {line.posts} 篇 · 爆几篇{UNKNOWN}"
    else:
        main = f"发 {line.posts} 篇 · 爆 {line.hot} 篇"
    small = POSTS_SAME if line.posts_span != RECENT else f"{RECENT} · {POSTS_SAME_RECENT}"
    return Card(CARD_POSTS, (CardLine(main, small), CardLine(boost_text(line))))


def boost_text(line: Line) -> str:
    """「本期帖子」卡片第二行：「投流记录 k 次」（帖子数那一段里的）；表里没有投流列「表里没有投流列」；不知道「投流记录待核实」。"""
    if line.boosts_missing:
        return BOOST_NO_COLUMNS
    if line.boosts is None:
        return BOOST_UNKNOWN
    return BOOST_COUNT.format(k=line.boosts)


def cards(line: Line) -> list:
    """卡片（最多 3 张，纯文本，页面转义）：搜索指数日均（贴了品牌词合计才有）、本期帖子、品类对照词（贴了才有）。
    句子里的每个数这里都有（测试按正则逐个核）。"""
    out = []
    first = _index_card(line)
    if first is not None:
        out.append(first)
    out.append(_posts_card(line))
    if line.category:
        out.append(Card(CARD_WORDS, tuple(CardLine(c.text()) for c in line.category)))
    return out


def chart_span(line: Line) -> Optional[tuple]:
    """图上画哪几天：最早那一段的开始 → max(执行期结束, 填到)（还没开始的画到开始那天）。
    没设开始日期的画最近 60 天；没贴的 None。"""
    series = line.series
    if series is None:
        return None
    if line.stretch is None:
        return max(series.first, series.filled_to - timedelta(days=CHART_DAYS - 1)), series.filled_to
    parts = [line.stretch, line.baseline] + [c.stretch for c in line.comparisons]
    first = min(part.start for part in parts)
    last = max([series.filled_to, line.end or series.filled_to, line.stretch.start]
               + [min(c.stretch.end, series.filled_to) for c in line.comparisons])
    return first, last


def boost_days(line: Line) -> Optional[list]:
    """图上投流记录的竖线：[(日子, 条数)]，只要图上那几天（`chart_span`）里的，按日子排，同一天几条是一个数。
    和「本期帖子」卡片上的「投流记录 k 次」是同一份记录（`_boosts`）；卡片数的是帖子数那一段，图上那几天可能更宽、也可能
    少几天（执行期没填结束时卡片数到今天，图画到填到那天）。不知道、表里没有投流列 = None；没有图 = []。"""
    if line.boost_by_day is None:
        return None
    span = chart_span(line)
    if span is None:
        return []
    first, last = span
    return [(day, line.boost_by_day[day]) for day in sorted(line.boost_by_day) if first <= day <= last]


def bands(line: Line) -> list:
    """图上的底色：[(kind, Stretch)]，kind = ctl（对照段：上一期、网址里的、开始前 7 天）或 per（本期）。"""
    if line.stretch is None:
        return []
    return ([("ctl", c.stretch) for c in line.comparisons] + [("ctl", line.baseline)]
            + [("per", line.stretch)])


def _stretch_of(line: Line, day: date) -> tuple:
    if line.stretch is not None and line.stretch.start <= day <= line.stretch.end:
        return "period", line.stretch.name
    if line.baseline is not None and line.baseline.start <= day <= line.baseline.end:
        return "baseline", line.baseline.name
    for comp in line.comparisons:
        if comp.stretch.start <= day <= comp.stretch.end:
            return "comparison", comp.stretch.name
    return "", ""


def day_rows(line: Line) -> list:
    """「明细」和图：图上那几天里有数的每一天（按日子排），原值照原样，写明算在哪一段。"""
    span = chart_span(line)
    if span is None:
        return []
    first, last = span
    out = []
    for day in sorted(d for d in line.series.days if first <= d <= last):
        item = line.series.days[day]
        where, where_name = _stretch_of(line, day)
        out.append(DayRow(day=day, raw=item.value.raw, value=item.value.value, kind=item.value.kind,
                          hi=item.value.hi, screenshot=item.screenshot, where=where,
                          where_name=where_name, record_id=item.record_id))
    return out


def vs_links(result: Result, line: Line) -> list:
    """「再比一段」的两个链接：[(字, 链接)]。「加：开始前 30 天」「加：开始前同样长 n 天」（n = 本期有几天；
    和 30 一样、和已经在比的那段一样的不给）。链接是 /strategy?vs=…，网址里原来的几段照带（页面转义成 &amp;）；
    已经 3 段了就不给。只是普通链接，不存。"""
    part = line.stretch
    if part is None or len(result.vs) >= MAX_VS:
        return []
    start = part.start
    last = line.end if line.end is not None else part.end
    length = (last - start).days + 1
    options = [30] + ([length] if length >= 1 and length != 30 else [])
    have = {(c.stretch.start, c.stretch.end) for c in line.comparisons}
    if line.baseline is not None:
        have.add((line.baseline.start, line.baseline.end))     # 本期 7 天时「同样长」就是开始前 7 天
    out = []
    for days in options:
        first, end = start - timedelta(days=days), start - timedelta(days=1)
        if (first, end) in have:
            continue
        name = f"开始前 {days} 天"
        value = f"{line.table_id}:{first.isoformat()}:{end.isoformat()}"
        if len(name) <= VS_NAME_CHARS:
            value += f":{name}"
        text = "加：开始前 30 天" if days == 30 else f"加：开始前同样长 {days} 天"
        query = urlencode([("vs", e.text) for e in result.vs] + [("vs", value)])
        out.append((text, f"/strategy?{query}"))
    return out


# ---------- /api/strategy 的 this_period ----------


def _ratio_text(ratio: Optional[Fraction]) -> Optional[str]:
    if ratio is None:
        return None
    exact = Decimal(ratio.numerator) / Decimal(ratio.denominator)
    return str(exact.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


def _stretch_json(part: Optional[Stretch], *, named: bool = False) -> Optional[dict]:
    if part is None:
        return None
    out = {"name": part.name} if named else {}
    out.update({"from": part.start.isoformat(), "to": part.end.isoformat(), "filled": part.filled,
                "numeric": part.numeric, "censored": part.censored, "screenshot": part.screenshot,
                "mean": part.shown})
    return out


def _boost_days_json(line: Line) -> Optional[list]:
    days = boost_days(line)
    return None if days is None else [{"day": day.isoformat(), "k": k} for day, k in days]


def _line_json(line: Line) -> dict:
    j = line.judgement
    return {
        "table_id": line.table_id, "label": line.label, "code": line.code, "name": line.name,
        "period": line.period.as_json() if line.period is not None else None,
        "ended": line.ended, "running_day": line.running_day,
        "stretch": _stretch_json(line.stretch),
        "baseline": _stretch_json(line.baseline, named=True),
        "comparisons": [{"name": c.stretch.name, "source": c.source, "from": c.stretch.start.isoformat(),
                         "to": c.stretch.end.isoformat(), "filled": c.stretch.filled,
                         "numeric": c.stretch.numeric, "censored": c.stretch.censored,
                         "mean": c.stretch.shown, "pct_text": c.pct or None,
                         "in_sentence": c.in_sentence} for c in line.comparisons],
        "verdict": j.verdict, "gate": j.gate, "ratio": _ratio_text(j.ratio),
        "pct_text": j.pct or None, "sentence": line.sentence, "notes": list(line.notes),
        "segments": [piece.mean for piece in segments(line)],
        "posts": line.posts, "hot": line.hot, "boost": line.boosts, "boost_days": _boost_days_json(line),
        "category": [{"word": c.word, "period_mean": c.period.shown, "baseline_mean": c.baseline.shown,
                      "pct_text": c.pct or None, "enough": c.enough} for c in line.category],
        "days": [{"date": d.day.isoformat(), "raw": d.raw, "value": d.value, "kind": d.kind,
                  "screenshot": d.screenshot, "in": d.where} for d in day_rows(line)],
    }


def as_json(result: Optional[Result]) -> Optional[dict]:
    """/api/strategy 的 `this_period`。None（没接登记表）= null。"""
    if result is None:
        return None
    filled = {}
    if result.sheet is not None:
        filled = {code: {metric: day.isoformat() for metric, day in metrics.items()}
                  for code, metrics in result.sheet.filled_to().items()}
    return {"rules": RULES, "table": result.state, "read_at": result.read_at_ms,
            "read_error": result.read_error, "rows": result.rows, "problems": result.problems,
            "filled_to": filled, "vs_problems": list(result.vs_problems),
            "projects": [_line_json(line) for line in result.lines]}
