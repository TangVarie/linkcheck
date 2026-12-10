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

这一版（PR-3a）只有读表这一半；「这一期做出来没有」那一套判词（比开始前 7 天、比上一期）在下一步。
不 import 飞书、面板、供应商那几层，也不 import 搜索可见那三个模块（tests/test_period_check.py 按语法树查）。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Optional, Union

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
