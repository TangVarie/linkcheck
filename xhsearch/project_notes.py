"""「项目要事」表：节点、指标、方向、知识、发现，读成一条条记录（2026-12-11 加，飞轮更新第 1 步）。

12-11 起运营在运营面板（/ops，ops.py）上填，不用打开这张表；方向、知识那一行的「内容」是一句话说明，
原文件放在「附件」那一格（`COL_FILES`，飞书附件列）。

**纯函数，不读飞书、不写任何东西、不看钟。** 表和「搜索指数」放在同一个 base「linkcheck · 人工填的数」里，
一行记一件事；只有人在监控面板（或运营面板）点「建「项目要事」表」才建，面板后台和搜索指数同一趟读（建表、读表在
manual_numbers.py，每一列怎么填见 docs/表结构.md §八）。这里只管两件事：

* 一行一行读（`sheet`）：日期、项目代号、类别、内容、目标、链接 → `Note`。读不懂的行记一笔（`RowProblem`），
  监控面板上按「第几行 · 哪天」点名，**从不照抄「内容」那一格**（`REASONS`）。
* 指标的目标（12-11 晚放宽）：人写的那句原样留着（`Note.target_text`，页面上照它显示），另外读出一条「线」
  （`Note.target`，算进度用，`parse_target`）：一个数就是它；范围（`180-200`）取下限；「180 以上」「≥180」「180+」
  取 180；「180 左右」「约 180」取 180。读不出数的（「进入搜索前三」）照样是好行，只是没有线，进度写「自己核」。
* 给策略页的几个小查询（第 2、3 步用；这一步策略页一个字不变）：某个代号几天内要到的节点（`upcoming`）、
  指标（`metrics`）、最近一条方向和它上一条（`directions`）、某一类最近一行是几天前（`days_since`、`stale`）、
  最近几天的发现和知识（`recent`）。
* 指标的进度（第 2 步加，策略页页头「14 天内要到的」和项目条进度那一行用，拼在 milestones.py）：哪几个指标名系统
  自己数（`auto_metric`）、同一个指标取最后写的那一行（`latest_metrics`）、时间过了几成（`time_share`、`tenths`）、
  比时间慢没有（`behind`）。

项目代号的认法和搜索指数表一字不差（period_check.normalize_code、codes_of）。「今天」一律由调用方给（北京时间）。
日期认的写法和搜索指数表一样（`2026-12-20`、`2026/12/20`、`2026年12月20日`、`20261220`，日期列给的毫秒时间戳），
另外认**不带年的** `12-20`：节点、指标按离今天最近的那一年算（前后各半年），方向、知识、发现是记下那天，
按今天和今天以前最近的那一年算。半年以上的老行写全年份最稳（docs 里也这么说）。

只 import period_check（代号、日期那几样），不 import 飞书、面板那几层。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any, Iterable, NamedTuple, Optional, Union

from . import period_check

TABLE_NAME = "项目要事"

# 列（建表、读表都用这几个名字；一行读回来就是 {列名: 那一格}，外加 record_id）。先后就是表里的先后，第一列是主列。
COL_DATE = "日期"
COL_CODE = "项目代号"
COL_KIND = "类别"
COL_TEXT = "内容"
COL_TARGET = "目标"
COL_LINK = "链接"
# 「附件」（12-11 加，飞书附件列）：方向、知识的原文件，运营面板上传时放进去。读表时这一列缺了不算错
# （老表、手建的表），只有运营面板上传文件时才要它（manual_numbers 读表时先带着它读，缺了再只读前六列）。
COL_FILES = "附件"
TEXT_COLUMNS = (COL_DATE, COL_CODE, COL_KIND, COL_TEXT, COL_TARGET, COL_LINK)
COLUMNS = TEXT_COLUMNS + (COL_FILES,)

NODE, METRIC, DIRECTION, KNOWLEDGE, FINDING = "节点", "指标", "方向", "知识", "发现"
KINDS = (NODE, METRIC, DIRECTION, KNOWLEDGE, FINDING)
# 这三类的日期是记下的那天（不会在今天以后）；节点、指标的日期是要到的那天（截止日）。
LOGGED = (DIRECTION, KNOWLEDGE, FINDING)

# 建表时一次带上的列：类别是单选（正好这 5 个选项），附件是附件列（类型 17），其余是文本列（类型 1）。
# 目标也是文本列：把「10 篇」贴进数字列飞书会悄悄清空那一格，看着就像没填（和搜索指数表一个道理）。
FILES_FIELD = {"field_name": COL_FILES, "type": 17}
FIELDS = [
    {"field_name": COL_DATE, "type": 1},
    {"field_name": COL_CODE, "type": 1},
    {"field_name": COL_KIND, "type": 3, "property": {"options": [{"name": kind} for kind in KINDS]}},
    {"field_name": COL_TEXT, "type": 1},
    {"field_name": COL_TARGET, "type": 1},
    {"field_name": COL_LINK, "type": 1},
    dict(FILES_FIELD),
]

# 策略页要的几条线（第 2、3 步用）：页头列多少天内要到的节点、块④下面折几天内的发现和知识、
# 方向和知识多少天没有新行算久了。
UPCOMING_DAYS = 14
RECENT_DAYS = 14
STALE_DAYS = {DIRECTION: 7, KNOWLEDGE: 30}

# 监控面板上逐字显示的几句（一行哪几处不对）。`{…}` 是填进去的值（只有代号、类别，从不放内容），显示前由页面那边转义。
REASONS = {
    "date_bad": "日期读不懂：写成 2026-12-20 或 12-20",
    "code_empty": "项目代号空着",
    "code_unknown": "项目代号对不上：「{code}」面板上没有",
    "kind_empty": "类别空着：选 节点 / 指标 / 方向 / 知识 / 发现",
    "kind_bad": "类别「{kind}」不认识：只认 节点 / 指标 / 方向 / 知识 / 发现",
    "text_empty": "内容空着",
    "target_empty": "指标行没写目标：写一个数、一个范围（180-200）或「180 以上」都行",
}

_MONTH_DAY = re.compile(r"([0-9]{1,2})(?:[-/.]|月)([0-9]{1,2})[日号]?")
# 目标里的一个数：`10`、`1,200`、`2.5`、`1.2万`，后面可以带一个单位。三组：数、万、单位。
_UNIT = "篇|个|条|次|位|人|%"
_ONE = rf"((?:[0-9]{{1,3}}(?:,[0-9]{{3}})+|[0-9]+)(?:\.[0-9]+)?)(万)?({_UNIT})?"
_TARGET = re.compile(_ONE)
# 范围：两个数中间 - – ~ 到 至（全角的 ～ － 经 NFKC 变成 ~ -），单位、万哪一边写都行。
_RANGE = re.compile(rf"{_ONE}(?:-|–|~|到|至){_ONE}")
# 至少：≥180、>=180、至少180、不少于180；180以上、180起、180+。
_AT_LEAST = re.compile(rf"(?:≥|>=|至少|不少于){_ONE}|{_ONE}(?:以上|起|\+)")
# 大约：约180；180左右、180上下。
_ABOUT = re.compile(rf"约{_ONE}|{_ONE}(?:左右|上下)")
_SAME = re.compile(r"\s+")


class Attachment(NamedTuple):
    """「附件」那一格里的一个文件：文件名（人起的，显示前要转义）、飞书的 file_token、
    飞书读回来时顺手给的临时下载地址接口（`tmp_url`，带着它自己拼好的权限参数；没给就是空）。"""

    name: str
    token: str
    tmp_url: str = ""


@dataclass(frozen=True)
class Note:
    """读得懂的一行。`row` 是表里第几行（读回来的先后，从 1 数，空行也算）；`target_text` 是指标行「目标」那一格
    人写的原话（去前后空白，页面上照它显示），`target` 是从它读出来的线（算进度用，`parse_target`；读不出数的是
    None = 自己核），两样都只有指标行才有；`files` 是「附件」那一格里的文件（表里没有这一列、没传过文件都是空的）。"""

    row: int
    record_id: str
    day: date
    code: str
    kind: str
    text: str
    target: Optional[Union[int, float]] = None
    link: str = ""
    files: tuple = ()
    target_text: str = ""


@dataclass(frozen=True)
class RowProblem:
    """读不懂的一行：第几行、日期读得懂就带上那一天、哪几处不对（`keys` 是 REASONS 的键，`texts` 是逐字显示的几句）。"""

    row: int
    record_id: str
    day: Optional[date]
    keys: tuple
    texts: tuple


@dataclass(frozen=True)
class Sheet:
    """整张表：读得懂的行（`notes`，表里的先后）、读不懂的行（`problems`）、一共几行、几行整行空着。"""

    notes: tuple = ()
    problems: tuple = ()
    rows: int = 0
    blank: int = 0


# ---------- 一格一格读 ----------


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _short(text: str, limit: int = 12) -> str:
    text = text.strip().replace("\n", " ")
    return text if len(text) <= limit else text[:limit] + "…"


def _year_for(month: int, day: int, today: date, kind: str) -> Optional[date]:
    """不带年的 `12-20` 算哪一年：记下那天的三类取今天和今天以前最近的那一年；节点、指标（还有类别读不懂的）
    取离今天最近的那一年（一样近取后面那一年）。2 月 29 日这种前后三年都没有的，读不懂。"""
    found = []
    for year in (today.year - 1, today.year, today.year + 1):
        try:
            found.append(date(year, month, day))
        except ValueError:
            pass
    if kind in LOGGED:
        past = [d for d in found if d <= today]
        return max(past) if past else None
    if not found:
        return None
    return min(found, key=lambda d: (abs((d - today).days), -d.toordinal()))


def parse_day(cell: Any, today: date, kind: str = "") -> Optional[date]:
    """「日期」那一格 → 哪一天，读不懂是 None。写法见模块说明；`kind` 只用来给不带年的写法定年份。"""
    if isinstance(cell, bool):
        return None
    if isinstance(cell, (int, float)):
        ms = period_check._timestamp_ms(cell)
        if ms is None:
            return None
        return datetime.fromtimestamp(ms / 1000, tz=period_check.BEIJING).date()
    text = period_check._squeeze(cell)
    if not text:
        return None
    found = next((m for m in (form.fullmatch(text) for form in period_check._DATE_FORMS) if m), None)
    if found is not None:
        try:
            return date(int(found.group(1)), int(found.group(2)), int(found.group(3)))
        except ValueError:                                      # 2026-02-30 这种
            return None
    short = _MONTH_DAY.fullmatch(text)
    if short is None:
        return None
    month, day = int(short.group(1)), int(short.group(2))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    return _year_for(month, day, today, kind)


def _number(value: Decimal) -> Union[int, float]:
    return int(value) if value == value.to_integral_value() else float(value)


def _amount(digits: str, wan: Optional[str]) -> Decimal:
    number = Decimal(digits.replace(",", ""))
    return number * 10000 if wan else number


def _one(groups: tuple) -> Optional[Decimal]:
    """`_ONE` 的三组（数、万、单位；整组没对上的是三个 None）→ 那个数；没对上是 None。"""
    digits, wan, _unit = groups
    return None if digits is None else _amount(digits, wan)


def parse_target(cell: Any) -> Optional[Union[int, float]]:
    """「目标」那一格 → 算进度用的那条线（一个数），读不出数是 None（这一格照样算写了：进度自己核）。**纯函数。**

    * 一个数：`10`、`1,200`、`2.5`、`1.2万`，后面带个 篇 / 个 / 条 / 次 / 位 / 人 / % 也认 → 就是它；
    * 范围：`180-200`、`180–200`、`180~200`、`180～200`、`180到200`、`180至200`，单位写在一边、两边都行
      （`180-200篇`、`180篇-200篇`，两边单位不一样的不认），`万` 写在哪一边都行 → **下限**（做到 180 就算做到）。
      只有后一个带「万」的（`1-2万`）按中文习惯两头都是万，除非那样下限就比上限大了（`5000-1万` 还是 5000）；
      下限比上限大的不认；
    * 至少：`≥180`、`>=180`、`180+`、`180以上`、`至少180`、`不少于180`、`180起` → 180；
    * 大约：`180左右`、`约180`、`180上下` → 180。

    前后空格、中间的空格、全角半角不碍事。`十篇`、`进入搜索前三` 这种读不出数；一格里像是两个数的
    （`10 12`、换行隔开）也不认，不拼、不猜。"""
    if period_check._SEVERAL.search(period_check._nfkc(cell).strip()):
        return None
    text = period_check._squeeze(cell)
    if not text:
        return None
    found = _TARGET.fullmatch(text)
    if found is not None:
        return _number(_one(found.groups()))
    found = _RANGE.fullmatch(text)
    if found is not None:
        low_digits, low_wan, low_unit, high_digits, high_wan, high_unit = found.groups()
        if low_unit and high_unit and low_unit != high_unit:
            return None
        low, high = _amount(low_digits, low_wan), _amount(high_digits, high_wan)
        if high_wan and not low_wan and low * 10000 <= high:
            low *= 10000                                        # 1-2万 = 1万到2万
        return None if low > high else _number(low)
    for form in (_AT_LEAST, _ABOUT):
        found = form.fullmatch(text)
        if found is not None:
            groups = found.groups()
            value = _one(groups[:3])
            return _number(value if value is not None else _one(groups[3:]))
    return None


def attachments(cell: Any) -> tuple:
    """「附件」那一格 → (Attachment, …)。认飞书读回来的样子（`[{"file_token", "name", …}]`）和
    manual_numbers 已经认好的 Attachment；没有 file_token 的、认不出的都不算。"""
    found = []
    for item in cell if isinstance(cell, (list, tuple)) else ():
        if isinstance(item, Attachment):
            found.append(item)
        elif isinstance(item, dict) and item.get("file_token"):
            found.append(Attachment(name=_text(item.get("name")).strip(), token=_text(item.get("file_token")),
                                    tmp_url=_text(item.get("tmp_url")).strip()))
    return tuple(found)


def _same_text(text: str) -> str:
    """两条指标算不算同一个：空白不算、英文字母不分大小写。"""
    return _SAME.sub("", period_check._nfkc(text)).casefold()


# ---------- 整张表 ----------


def sheet(rows, labels, today: date, closed=()) -> Sheet:
    """表里读回来的行（`{record_id, 日期, 项目代号, 类别, 内容, 目标, 链接, 附件}`）+ 面板上的项目名 + 今天（北京时间）
    → Sheet。**纯函数。** `closed` 是停用了（结案）的表的名字：只属于它们的代号照样读，不算对不上（那是对的历史）。

    一行按 日期 → 项目代号 → 类别 → 内容 → 目标 查，哪几处不对都记下（一行一条，页面上一次看全）；
    有一处不对就不用这一行。目标只看指标行，只查写没写（读不出数的照样用，`target` 是 None）。
    整行空着的不用也不报（飞书表里常有空行）。"""
    codes = period_check.codes_of(labels)
    known = set(codes) | set(period_check.codes_of(closed))
    notes, problems = [], []
    blank = 0
    for index, row in enumerate(rows or (), start=1):
        cells = {name: row.get(name) for name in TEXT_COLUMNS}
        files = attachments(row.get(COL_FILES))
        if all(not _text(value).strip() for value in cells.values()) and not files:
            blank += 1
            continue
        record_id = _text(row.get("record_id"))
        kind = period_check._nfkc(cells[COL_KIND]).strip()
        day = parse_day(cells[COL_DATE], today, kind)
        code = period_check.normalize_code(cells[COL_CODE])
        text = _text(cells[COL_TEXT]).strip()
        found: list = []
        if day is None:
            found.append(("date_bad", REASONS["date_bad"]))
        if not code:
            found.append(("code_empty", REASONS["code_empty"]))
        elif code not in known:
            found.append(("code_unknown", REASONS["code_unknown"].format(code=_short(code))))
        if not kind:
            found.append(("kind_empty", REASONS["kind_empty"]))
        elif kind not in KINDS:
            found.append(("kind_bad", REASONS["kind_bad"].format(kind=_short(kind))))
        if not text:
            found.append(("text_empty", REASONS["text_empty"]))
        target, target_text = None, ""
        if kind == METRIC:
            # 写了就是好行：读得出数的有一条线（算进度），读不出的只是没有线（进度自己核），不算要改。
            target_text = _text(cells[COL_TARGET]).strip()
            if not target_text:
                found.append(("target_empty", REASONS["target_empty"]))
            else:
                target = parse_target(target_text)
        if found:
            problems.append(RowProblem(row=index, record_id=record_id, day=day,
                                       keys=tuple(k for k, _ in found), texts=tuple(t for _, t in found)))
            continue
        notes.append(Note(row=index, record_id=record_id, day=day, code=code, kind=kind, text=text,
                          target=target, link=_text(cells[COL_LINK]).strip(), files=files,
                          target_text=target_text))
    return Sheet(notes=tuple(notes), problems=tuple(problems), rows=len(rows or ()), blank=blank)


# ---------- 给策略页的几个小查询（第 2、3 步用）----------


def of(notes: Iterable[Note], code: str, kinds=KINDS) -> list:
    """这个代号、这几类的行，表里的先后。代号照表里的认法（大小写、全角半角不算）。"""
    code = period_check.normalize_code(code)
    return [n for n in notes if n.code == code and n.kind in kinds]


def _order(note: Note) -> tuple:
    return note.day, note.row


def upcoming(notes: Iterable[Note], code: str, today: date, days: int = UPCOMING_DAYS) -> list:
    """这个代号从今天到 `days` 天以后（两头都算：今天要到的、正好第 14 天要到的都在）要到的节点，按日子排，
    同一天按表里的先后。已经过了的不在里面。"""
    end = today + timedelta(days=days)
    return sorted((n for n in of(notes, code, (NODE,)) if today <= n.day <= end), key=_order)


# 「复制汇报」里每个项目那一行（飞轮更新第 8 步）：几天内要到的节点（今天和第 7 天都算）、最多列几条、事项最多几个字。
NEAR_DAYS = 7
NEAR_MAX = 5
NEAR_TEXT = 16
NEAR_LINE = f"{NEAR_DAYS} 天内要到的节点："


def near_nodes_line(notes: Iterable[Note], code: str, today: date) -> str:
    """「复制汇报」里这个代号正文末尾那一行：「7 天内要到的节点：12-14 阶段汇报；12-16 交付」。**纯函数。**
    就是 `upcoming` 的前 5 条（今天到今天 + 7 天，两头都算，按日子排）；只写日子（mm-dd）和事项（内容去多余空白，
    超过 16 字截断加「…」），不写目标、不写数。7 天内一个节点都没有是空串（整行不出）。"""
    found = upcoming(notes, code, today, NEAR_DAYS)[:NEAR_MAX]
    if not found:
        return ""
    items = []
    for note in found:
        text = " ".join(note.text.split())
        if len(text) > NEAR_TEXT:
            text = text[:NEAR_TEXT] + "…"
        items.append(f"{period_check.mmdd(note.day)} {text}")
    return NEAR_LINE + "；".join(items)


def metrics(notes: Iterable[Note], code: str) -> list:
    """这个代号的指标（每一条都有目标、有截止日），按截止日排。同一个指标（内容一样，空白、英文大小写不算）
    写了几行的只留表里最后一行：甲方改了目标或截止日就加一行，后加的算数。"""
    latest: dict = {}
    for note in of(notes, code, (METRIC,)):
        latest[_same_text(note.text)] = note
    return sorted(latest.values(), key=_order)


def directions(notes: Iterable[Note], code: str) -> tuple:
    """（最近一条方向, 它上一条），没有就是 None。按日期排；同一天按表里的先后，后写的算新。"""
    found = sorted(of(notes, code, (DIRECTION,)), key=_order)
    return (found[-1] if found else None, found[-2] if len(found) > 1 else None)


def last_day(notes: Iterable[Note], code: str, kind: str) -> Optional[date]:
    """这个代号这一类最近一行的日期；一行都没写过是 None。"""
    days = [n.day for n in of(notes, code, (kind,))]
    return max(days) if days else None


def days_since(notes: Iterable[Note], code: str, kind: str, today: date) -> Optional[int]:
    """这个代号这一类最近一行是几天前（今天写的是 0）；一行都没写过是 None（页面写「没写过」）。"""
    last = last_day(notes, code, kind)
    return None if last is None else (today - last).days


def stale(notes: Iterable[Note], code: str, kind: str, today: date) -> Optional[bool]:
    """方向超过 7 天、知识超过 30 天没有新行是 True（正好 7 天、30 天还不算）；一行都没写过是 None。"""
    days = days_since(notes, code, kind, today)
    return None if days is None else days > STALE_DAYS[kind]


def recent(notes: Iterable[Note], code: str, today: date, days: int = RECENT_DAYS,
           kinds=(FINDING, KNOWLEDGE)) -> list:
    """这个代号最近 `days` 天（今天往前数，两头都算：今天的、正好 14 天前的都在）记下的发现和知识，新的在前；
    同一天后写的在前。日期在今天以后的不在里面。"""
    start = today - timedelta(days=days)
    return sorted((n for n in of(notes, code, kinds) if start <= n.day <= today), key=_order, reverse=True)


# ---------- 指标的进度（第 2 步加：策略页页头「14 天内要到的」、项目条进度那一行）----------

# 系统自己数的指标（12-11 晚认得更宽，owner「指标名字全是必须一一对标的，不灵活」）：「内容」写的是下面
# 哪个说法就按流量看板的数自动数，值是归到哪一种（milestones 按它数）；别的名字（互动量、阅读量、搜索指数……）
# 只摆目标，写「自己核」。认法（`auto_metric`）：全角半角、空白、英文大小写不算；末尾一对括号连同里面的字先拿掉
# （「爆贴（爆文）」「爆文(≥1000赞)」）；拿掉以后**整个名字**要正好是下面哪一个，或者是它后面多一个
# 「数」「数量」「篇数」（「爆文数量」「置顶评论数」）；以「数」结尾的说法把「数」换成「数量」也认（「笔记数量」「发帖数量」）。
# 只认整个名字，不认「名字里含着」：「互动量（含爆贴）」还是自己核。
AUTO_METRICS = {
    "篇数": "篇数", "发布篇数": "篇数", "发帖数": "篇数", "发文数": "篇数", "笔记数": "篇数", "笔记篇数": "篇数",
    "铺量": "篇数", "发布量": "篇数", "帖子数": "篇数", "篇": "篇数",
    "爆贴": "爆贴", "爆帖": "爆贴", "爆文": "爆贴", "爆款": "爆贴", "爆款笔记": "爆贴", "小爆": "爆贴",
    "爆贴数": "爆贴", "爆帖数": "爆贴", "爆文数": "爆贴",
    "大爆": "大爆", "大爆款": "大爆", "大爆文": "大爆", "大爆贴": "大爆", "大爆帖": "大爆", "大爆数": "大爆",
    "置顶": "置顶", "置顶数": "置顶", "置顶评论": "置顶", "评论置顶": "置顶",
}
# 名字后面可以多写的一截（长的先试）。
AUTO_SUFFIXES = ("数量", "篇数", "数")
_AUTO = {_SAME.sub("", period_check._nfkc(name)).casefold(): kind for name, kind in AUTO_METRICS.items()}
# 末尾一对括号（NFKC 以后全角括号也是半角的），里面不再套括号。
def _drop_tail_paren(name: str) -> str:
    """去掉末尾一对括号（全角已经 NFKC 成半角）；括号里还套着括号也算一对：「爆贴(原话:爆文(≥1000赞))」→「爆贴」
    （codex review on lc#161：AI 草稿的「X（原话：…）」里原话本身带括号时，以前认不出）。配不上对的不动。"""
    text = name.rstrip()
    if not text.endswith(")"):
        return name
    depth = 0
    for k in range(len(text) - 1, -1, -1):
        if text[k] == ")":
            depth += 1
        elif text[k] == "(":
            depth -= 1
            if depth == 0:
                return text[:k]
    return name


# 完成几成比时间过了几成低多少以上算「比时间慢」（正好 15 个点不算）。这条线先这么定，回看时再调。
SLOW_POINTS = Fraction(15, 100)


def auto_metric(text: Any) -> str:
    """指标名 → 系统自己数的那一种（篇数 / 爆贴 / 大爆 / 置顶）；别的名字是空串（自己核）。**纯函数。**
    认法见 `AUTO_METRICS` 上面那段：去掉末尾一对括号 → 整个名字查表 → 查不到再去掉末尾的「数量 / 篇数 / 数」查一次
    → 还查不到、以「数量」结尾的，当「…数」再查一次。"""
    name = _same_text(_drop_tail_paren(period_check._nfkc(_text(text)).strip()))
    if not name:
        return ""
    if name in _AUTO:
        return _AUTO[name]
    for suffix in AUTO_SUFFIXES:
        if name.endswith(suffix) and name[:-len(suffix)] in _AUTO:
            return _AUTO[name[:-len(suffix)]]
    if name.endswith("数量") and name[:-1] in _AUTO:          # 「笔记数量」=「笔记数」
        return _AUTO[name[:-1]]
    return ""


def latest_metrics(notes: Iterable[Note], code: str) -> list:
    """和 `metrics` 一样（同一个指标只留表里最后一行，按截止日排），只是系统自己数的那几种按种类算同一个：
    「爆贴」「爆帖」各写了一行，也是后写的那一行算数。"""
    latest: dict = {}
    for note in of(notes, code, (METRIC,)):
        latest[auto_metric(note.text) or _same_text(note.text)] = note
    return sorted(latest.values(), key=_order)


def time_share(today: date, start: Optional[date], end: Optional[date]) -> Optional[Fraction]:
    """从 `start` 到 `end`，到今天过了几成：(今天 − start) / (end − start)，截在 0～1。
    两头缺一头、或者 end 不晚于 start（这一段算不出来）是 None。"""
    if start is None or end is None or end <= start:
        return None
    return min(Fraction(1), max(Fraction(0), Fraction((today - start).days, (end - start).days)))


def tenths(share: Fraction) -> int:
    """几成：四舍五入到整成（0～10）。"""
    return int(share * 10 + Fraction(1, 2))


def behind(actual: Union[int, float], target: Union[int, float], share: Fraction) -> bool:
    """完成几成（实际 / 目标，做超了也只算做完）比时间过了几成低 15 个点以上：是「比时间慢」。
    正好 15 个点不算；目标不是正数的算已经做到。"""
    goal = Fraction(str(target))
    if goal <= 0:
        return False
    done = min(Fraction(1), Fraction(str(actual)) / goal)
    return share - done > SLOW_POINTS
