"""流量看板（/board）和数据大库（/data）。**纯函数，不发请求。**

读的是面板缓存里那份 Overview（panel.Cache，有人看时 60 秒一趟），和策略面板一样不另读飞书、
什么都不写：每个项目在管的行是 `ProjectSnapshot.report_rows`（adhoc 为假），没勾「是否巡查」的行
是 `ProjectSnapshot.unmonitored_rows`（全部，不只是最近 24 小时临时查过的）。

看板一列一个项目。时间范围是页面上的筛选条件（`BoardQuery`）。**默认按各项目自己的执行期**
（2026-12-10 运营要回来：「每个项目需要分开选时间……HATHERINE、TUGE各选自己的执行期，后期每次看面板
就是默认这个时间」）：执行期存在「面板设置」`board.periods` 那一格（`Period`，每个项目一段，只有
开始、结束两个日期，在看板页面最下面改）。也可以换成统一的最近几天、不限、或者从哪天到哪天，
所有项目按同一段算；点「按各项目执行期」回来。

**进行中 / 已结束看填没填执行期**（2026-12-11 运营改：「以是否填执行期日期区分进行中和结束的项目……
没填执行期的项目默认为已结束项目，默认统计是不限时间+挪到最右边」，因为有补发、有的项目时间跨度很长，
结束了的项目要看全部帖子）：填了（开始、结束至少一个）= 进行中，按那一段数；没填 = 已结束，按各项目执行期
时**不限时间**（`BoardQuery.unset_all`）。看板上进行中的项目在左、已结束的在右，表头上分开写。
项目结束了就在看板最下面把它的执行期清空。12-10 那一版按结束日期早于今天分、没设的看最近 30 天，换掉了。
策略面板（directions、period_check）照旧：调 `BoardQuery(per_project=True)` 不带 unset_all，没设的看最近
30 天，`Period.ended`（结束日期早于今天）也只有它们在用。

（2026-12-08 上线时存过一版执行期，一个项目可以分几期、手动分组，运营说太复杂撤了；那一格
`board.columns` 没人读了。这一版每个项目一段，分组看填没填。）

口径（2026-12-08 运营定）：

* **按帖子数，不按表行数。** 同一张表里同一篇（`ReportRow.post_key`）有几行只算一篇；链接那一格空着的
  行（`row:rec…`，多半是还没发的草稿）不算。一篇有在管的行就只看在管的那几行；只剩没勾巡查的行，
  就看那几行，它的状态停在最后一次检查（`Post.watched` 为假，页面和导出都写明）。
* **时间范围按发布时间。** 表里「发布时间」填了用表里的，空着用链接 ID 里的时刻（`ReportRow.publish_ms`，
  和策略面板一个口径）。日期按北京时间，含头含尾；「最近 N 天」含今天（和数据大库一个算法）。
  限了时间、又算不出发布时间的帖子不算进来，页面上单说一句几篇。选「不限」= 全算。
* **失效类** = 巡查状态是「已失效」「刷新失败」（含旧版「疑似受限」），或流量状态挂着「疑似受限」/ 失效标签「待确认」（2026-12-09 前叫「链接失效」，两个名字都算已失效）。
  一篇只算一次（三样都沾的也是一篇），细分按 已失效 > 疑似受限 > 刷新失败 取第一个；带「风控中」的
  不算进失效类（算在风控中那一行里），页面上单说一句几篇。
* **风控中 / 爆贴 / 大爆** = 流量状态里有这个**精确的选项名**（`settings.tags`，和日报、策略面板一样；
  「爆帖预备」「伪爆贴」进不来）。爆贴和大爆是同一把尺子上的两档，机器同时只留一个（`config.Tags`），
  这里也一篇只算一档：沾了大爆的算大爆，不再算进爆贴。
* **爆贴预备 / 建议投流**（2026-12-08 运营加）是人打的：流量状态里有 PREP_TAGS / BOOST_TAGS 里的哪个名字就算，
  不管爆没爆（机器不打、不摘，`config.Tags` 管不到它们）。表里还没有「建议投流」这个选项的，在飞书里直接新建；
  新建的表会带上（`provision.EXTRA_OPTIONS`）。
* 「已失效」那个细分就当「帖子被删除 / 隐藏」用（运营定）：两个接口都说没有这篇笔记，删了和藏了机器分不出来。
* 一篇同一张表里有几行时，几样都按「任何一行有」算（和日报「同帖重复行」一个思路：一行的正常
  不能把另一行的失效盖掉）；评论数、巡查状态等显示的值取最近检查的那一行。

**方向**（2026-12 策略面板改版第 2 步 2a：「周一打开就能自己按方向筛、导出」）：业务表里执行发帖时填的
「方向」那一列，面板只读不写（`summary.read_directions`，读法和列名见那边）。线上填法不一：带前缀的
「流量-某话题」、多选几个值（有的是款式标）、只填了「流量贴 / 产品贴」、空着——一律原值照列，不拆前缀、
不归并。一篇几行时取这几行的并集（显示的那一行在前，按行的顺序去重）。数据大库能按它筛（`dir=`，几个
任一命中；`（空）` = 表里有这一列、这一篇空着，**表里没有这一列的不算空着**）、按它排（`sort=direction`，
按第一个值的字面排，同方向评论数从高到低，空着的排最后），导出的 CSV 末尾多「方向」「起量时间」两列。

数据大库的 `cat=drop`「掉了的」= 失效类或风控中（上面那两个口径的并集，看板本身没有这一行）：策略面板
「自己查（数据大库）」那一行「本期掉了的」点过去就是它。
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlencode

from . import rows as rows_mod
from . import summary
from .config import Settings

SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")
_DAY_MS = 86_400_000

# 各项目执行期存在「面板设置」的哪一格（== panel_settings.KEY_BOARD_PERIODS）。
KEY = "board.periods"
MAX_PERIODS = 300
_TABLE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
GROUP_CURRENT = "current"
GROUP_ENDED = "ended"
GROUP_NAMES = {GROUP_CURRENT: "进行中", GROUP_ENDED: "已结束"}
# 流量看板按各项目执行期时，没填执行期的项目（已结束）写这个。
ENDED_RANGE = "不限时间"

# 「最近几天」默认的天数（含今天）：查询串里 days 看不懂时按它，策略面板没设执行期的项目也看这么多天
# （流量看板按各项目执行期时，没填的不限时间，见 ENDED_RANGE）。
DEFAULT_DAYS = 30
BOARD_DAYS = (7, 14, 30, 60, 90)
ALL_TIME = "all"          # 查询串 days=all：不限时间

# 从策略面板点进流量看板 / 数据大库时链接上带的来源（owner 12-13 批的放宽，2026-12-13 加）：这两页的顶栏
# 换成「工作台 · 回策略面板 · 流量看板 · 数据大库」，不挂监控面板、素人发帖（不然从策略一路点得进监控面板）；
# 页面里的数字链接、筛选表单、「清空」把它一路带着。不叫 from：from 已经是这两页的「开始日期」。
# 只认 via=strategy，别的当没带。只管顶栏和链接，取数、分组、数出来的数一样都不碰。
VIA = "via"
VIA_STRATEGY = "strategy"

_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# 失效类的三种（巡查状态的原值）。一篇只归一种，按这个顺序取第一个沾上的。
DEAD_KINDS = (rows_mod.STATUS_GONE, rows_mod.STATUS_SUSPECT, rows_mod.STATUS_FAILED)

# 看板的行。键也是数据大库 `cat=` 的值（看板上点数字跳过去，筛出来的就是那几篇）。
CAT_ALL = "all"
CAT_DEAD = "dead"
CAT_GONE = "gone"
CAT_SUSPECT = "suspect"
CAT_FAILED = "failed"
CAT_RISK = "risk"
CAT_HOT = "hot"
CAT_SUPER = "super"
CAT_PREP = "prep"
CAT_BOOST = "boost"
# 只有数据大库有、看板上没有这一行：失效类或风控中（「掉了的」，策略面板「自己查」那一行点过来）。
CAT_DROP = "drop"
DEAD_CAT = {rows_mod.STATUS_GONE: CAT_GONE, rows_mod.STATUS_SUSPECT: CAT_SUSPECT,
            rows_mod.STATUS_FAILED: CAT_FAILED}
CATS = (CAT_ALL, CAT_DEAD, CAT_GONE, CAT_SUSPECT, CAT_FAILED, CAT_RISK, CAT_HOT, CAT_SUPER,
        CAT_PREP, CAT_BOOST, CAT_DROP)
# 按流量状态里的标签数的几行（表里缺「流量状态」那一列就待核实）。
TAG_CATS = (CAT_RISK, CAT_HOT, CAT_SUPER, CAT_PREP, CAT_BOOST)
# 人打的两样：流量状态里有其中哪个名字就算。表里的选项叫「爆帖预备」（provision 建的），
# 运营自己那张表写「爆贴预备」，两种写法都认。
PREP_TAGS = ("爆帖预备", "爆贴预备")
BOOST_TAGS = ("建议投流",)
# 「已失效」细分在看板上的叫法：删了、藏了机器分不出来，都在这一行（运营定，2026-12-08）。
GONE_LABEL = f"{rows_mod.STATUS_GONE}（帖子被删除 / 隐藏）"

# 数据大库：页面上最多摆多少篇（导出不限）。
DISPLAY_LIMIT = 500
SORT_COMMENTS = "comments"
SORT_PUBLISH = "publish"
SORT_CHECKED = "checked"
SORT_DIRECTION = "direction"
SORT_EXPOSURE = "exposure"
SORTS = {SORT_COMMENTS: "评论数从高到低", SORT_EXPOSURE: "按曝光量从高到低",
         SORT_PUBLISH: "发布时间从新到旧",
         SORT_CHECKED: "最近检查从新到旧", SORT_DIRECTION: "方向（同方向评论数从高到低）"}
# 巡查状态那一格空着（还没查过、或者表里缺那一列）。
BLANK_STATUS = "（空）"
# 方向空着：表里有「方向」那一列、这一篇的几行都没填。表里没有那一列的帖不算（筛它时不出现）。
BLANK_DIRECTION = "（空）"
# 「差一点到线的」：评论 30～49 条。数据大库的 cmin 是「大于」、cmax 是「小于」，所以是 29、50。
NEAR_CMIN = 29
NEAR_CMAX = 50
# 筛选框里巡查状态的顺序（数据里出现过的才摆）。
STATUS_ORDER = (rows_mod.STATUS_OK, rows_mod.STATUS_SUSPECT, rows_mod.STATUS_GONE,
                rows_mod.STATUS_FAILED, rows_mod.STATUS_SKIPPED, rows_mod.STATUS_COOLDOWN,
                rows_mod.STATUS_DEFERRED)
PLATFORMS = {"xhs": "小红书", "douyin": "抖音"}
MAX_DAYS = 366
MAX_TEXT = 60
# 方向筛选的一个值最长留多少字：方向是拿整格原值去对的（一个字不差才算命中），按 MAX_TEXT 截了，
# 长于 60 字的方向勾上也一篇都筛不出来。这里只防有人塞一条超长的网址。
MAX_DIRECTION = 500

_FORMULA_LEAD = ("=", "+", "-", "@", "\t", "\r")


# ---------- 时间 ----------

def today(now_ms: int) -> date:
    return datetime.fromtimestamp(now_ms / 1000, tz=SHANGHAI).date()


def parse_day(text: Any) -> Optional[date]:
    """「YYYY-MM-DD」→ date；别的一律 None（不猜）。"""
    if not isinstance(text, str) or not _DAY.match(text.strip()):
        return None
    try:
        return date.fromisoformat(text.strip())
    except ValueError:
        return None


def day_start_ms(day: date) -> int:
    """这一天北京时间 0 点的毫秒。"""
    return int(datetime(day.year, day.month, day.day, tzinfo=SHANGHAI).timestamp() * 1000)


def window_ms(start: Optional[date], end: Optional[date]) -> tuple[Optional[int], Optional[int]]:
    """[start 0 点, end 第二天 0 点)，含头含尾；哪头空着哪头不限。"""
    return (day_start_ms(start) if start else None,
            day_start_ms(end) + _DAY_MS if end else None)


def stamp(ms: Optional[int]) -> str:
    """导出用的北京时间「YYYY-MM-DD HH:MM」。"""
    if ms is None:
        return ""
    try:
        return datetime.fromtimestamp(ms / 1000, tz=SHANGHAI).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return ""


def _short_day(day: date, this_year: int) -> str:
    return f"{day.month}.{day.day}" if day.year == this_year else f"{day.year}.{day.month}.{day.day}"


def _span_text(start: Optional[date], end: Optional[date], this_year: int) -> str:
    """「11.13-12.8」「11.13 以后」「12.8 以前」；两头都空 = 空串。"""
    if start and end:
        return f"{_short_day(start, this_year)}-{_short_day(end, this_year)}"
    if start:
        return f"{_short_day(start, this_year)} 以后"
    return f"{_short_day(end, this_year)} 以前" if end else ""


# ---------- 各项目的执行期（存在「面板设置」board.periods）----------

@dataclass(frozen=True)
class Period:
    """一个项目的执行期：发布时间从哪天到哪天（北京时间，含头含尾）。哪头空着哪头不限。"""

    start: str = ""
    end: str = ""

    @property
    def is_set(self) -> bool:
        return bool(parse_day(self.start) or parse_day(self.end))

    def window(self) -> tuple[Optional[int], Optional[int]]:
        return window_ms(parse_day(self.start), parse_day(self.end))

    def text(self, this_year: int) -> str:
        return _span_text(parse_day(self.start), parse_day(self.end), this_year)

    def ended(self, now_ms: int) -> bool:
        """结束日期早于今天（北京时间）。**流量看板不用它分组**（看板看填没填，见 build）；
        策略面板（period_check）用它说「这一期结束了没有」。"""
        end = parse_day(self.end)
        return end is not None and end < today(now_ms)

    def as_json(self) -> dict:
        return {"from": self.start, "to": self.end}


def stored_at(raw: Any) -> Optional[int]:
    """存着的那一份是哪一刻写的（保存时拿它判「别人刚改过」）。没存过 = None。"""
    at = raw.get("at") if isinstance(raw, dict) else None
    return at if isinstance(at, int) and not isinstance(at, bool) else None


def stored_periods(raw: Any) -> dict:
    """「面板设置」那一格 → {table_id: Period}。认不出的条目跳过（有人手改坏了也不让整页挂掉）。"""
    entries = raw.get("periods") if isinstance(raw, dict) else None
    out: dict = {}
    for table_id, entry in (entries.items() if isinstance(entries, dict) else ()):
        if not isinstance(table_id, str) or not _TABLE_ID.match(table_id) or not isinstance(entry, dict):
            continue
        start, end = parse_day(entry.get("from")), parse_day(entry.get("to"))
        period = Period(start=start.isoformat() if start else "", end=end.isoformat() if end else "")
        if period.is_set and len(out) < MAX_PERIODS:
            out[table_id] = period
    return out


class Conflict(Exception):
    """保存时，那一格已经被别人改过了（base 对不上）。"""


def save_value(current: Any, payload: Any, known: dict, now_ms: int) -> dict:
    """「面板设置」update_json 里那一步。payload = {"base": 毫秒|null, "periods": {table_id: {"from", "to"}}}。

    只改请求里带的那几个项目（两头都空 = 删掉那个项目的执行期），别的原样留着（停用了的表那一段不丢）。
    base 对不上抛 Conflict；格式不对抛 ValueError（中文，原样给人看）。known = {table_id: 项目名}，
    面板上此刻有的表：只能给它们设。"""
    if not isinstance(payload, dict):
        raise ValueError("要 {\"base\": …, \"periods\": {…}}")
    at = stored_at(current)
    if payload.get("base") != at:
        raise Conflict("执行期刚被别人改过，刷新这一页再改")
    entries = payload.get("periods")
    if not isinstance(entries, dict):
        raise ValueError("periods 要是 {表: {from, to}}")
    merged = {t: p.as_json() for t, p in stored_periods(current).items()}
    for table_id, entry in entries.items():
        name = known.get(table_id) if isinstance(table_id, str) else None
        if name is None:
            raise ValueError("选的项目面板上没有了，刷新这一页再改")
        if not isinstance(entry, dict):
            raise ValueError(f"「{name}」的执行期格式不对")
        days = []
        for key, word in (("from", "开始"), ("to", "结束")):
            value = entry.get(key) or ""
            day = parse_day(value)
            if not isinstance(value, str) or (value.strip() and day is None):
                raise ValueError(f"「{name}」的{word}日期要写成 YYYY-MM-DD")
            days.append(day.isoformat() if day else "")
        if days[0] and days[1] and days[0] > days[1]:
            raise ValueError(f"「{name}」的开始日期晚于结束日期")
        if days[0] or days[1]:
            merged[table_id] = {"from": days[0], "to": days[1]}
        else:
            merged.pop(table_id, None)
    if len(merged) > MAX_PERIODS:
        raise ValueError(f"最多存 {MAX_PERIODS} 个项目的执行期")
    return {"at": max(now_ms, (at or 0) + 1), "periods": merged}


# ---------- 看板的时间范围（筛选条件）----------

@dataclass(frozen=True)
class BoardQuery:
    """看板的筛选：时间范围和项目（空 = 所有这段时间有帖子的项目）。

    per_project = 按各项目自己的执行期（默认；查询串里什么时间都没写）：每一列各算各的。没填执行期的
    项目：unset_all 为真（流量看板，parse_board_query 给的）= 不限时间；为假（策略面板直接拼的
    `BoardQuery(per_project=True)`）= 最近 DEFAULT_DAYS 天。per_project 为假时所有项目按同一段：
    days / start / end。下面 window / range_text / time_params / limited 说的都是「没按自己执行期数的
    那几列」用的那一段。"""

    days: Optional[int] = DEFAULT_DAYS      # 最近 N 天（含今天）；None + 没有日期 = 不限
    start: str = ""                         # 从哪天到哪天（北京时间，含头含尾）；填了就不看 days
    end: str = ""
    tables: tuple = ()
    per_project: bool = False
    unset_all: bool = False                 # 按各项目执行期时，没填执行期的不限时间

    @property
    def _unset_open(self) -> bool:
        return self.per_project and self.unset_all

    @property
    def limited(self) -> bool:
        if self.per_project:
            return not self.unset_all
        return bool(self.days or self.start or self.end)

    def window(self, now_ms: int) -> tuple[Optional[int], Optional[int]]:
        if self._unset_open:
            return None, None
        if self.start or self.end:
            return window_ms(parse_day(self.start), parse_day(self.end))
        if self.days:
            end = today(now_ms)
            return window_ms(end - timedelta(days=self.days - 1), end)
        return None, None

    def range_text(self, now_ms: int) -> str:
        """「最近 30 天（11.9-12.8）」「11.13-12.8」「11.13 以后」「不限时间」。"""
        year = today(now_ms).year
        if self._unset_open:
            return ENDED_RANGE
        if self.start or self.end:
            return _span_text(parse_day(self.start), parse_day(self.end), year)
        if self.days:
            end = today(now_ms)
            start = end - timedelta(days=self.days - 1)
            return f"最近 {self.days} 天（{_short_day(start, year)}-{_short_day(end, year)}）"
        return "不限时间"

    def time_params(self) -> list[tuple[str, str]]:
        """时间那几样的查询串。看板和数据大库认同一套（days / from / to），数字点过去时间对得上；
        不限 = 什么都不带（数据大库没写时间就是不限）。按各项目执行期时每一列各带各的
        （BoardColumn.time_params），这里给的是没设执行期的那种：流量看板不限（什么都不带），
        策略面板最近 DEFAULT_DAYS 天。"""
        if self.per_project:
            return [] if self.unset_all else [("days", str(DEFAULT_DAYS))]
        if self.start or self.end:
            return [(k, v) for k, v in (("from", self.start), ("to", self.end)) if v]
        return [("days", str(self.days))] if self.days else []


def parse_board_query(params: dict) -> tuple[BoardQuery, list[str]]:
    """查询串 → BoardQuery。时间什么都没写（或者 days 空着）= 按各项目执行期、所有项目。
    看不懂的照数据大库的样子说出来。"""
    def one(key: str) -> str:
        values = params.get(key) or [""]
        return (values[-1] or "").strip()

    problems = []
    tables = []
    for value in params.get("t") or []:
        value = (value or "").strip()[:64]
        if value and value not in tables:
            tables.append(value)
    start, end = one("from"), one("to")
    for word, value in (("开始", start), ("结束", end)):
        if value and parse_day(value) is None:
            problems.append(f"{word}日期「{value[:20]}」看不懂，要写成 YYYY-MM-DD，没用上")
    start = start if parse_day(start) else ""
    end = end if parse_day(end) else ""
    if start and end and start > end:
        problems.append("开始日期晚于结束日期，两头对调了")
        start, end = end, start
    days: Optional[int] = DEFAULT_DAYS
    raw = one("days")
    per_project = False
    if raw == ALL_TIME:
        days = None
    elif raw:
        days = _int(raw, 1, MAX_DAYS)
        if days is None:
            problems.append(f"「最近几天」要是 1～{MAX_DAYS} 的整数，按最近 {DEFAULT_DAYS} 天看")
            days = DEFAULT_DAYS
    elif not (start or end):
        per_project = True
    if start or end:
        days = None
    return BoardQuery(days=days, start=start, end=end, tables=tuple(tables[:200]),
                      per_project=per_project, unset_all=per_project), problems


def parse_via(params: dict) -> str:
    """查询串（parse_qs 的结果）里的来源：via=strategy 才算（给 VIA_STRATEGY），没带、乱写的一律空串。"""
    values = params.get(VIA) or [""]
    return VIA_STRATEGY if (values[-1] or "").strip() == VIA_STRATEGY else ""


def via_params(via: str) -> list[tuple[str, str]]:
    """拼链接时接在查询串最后的那一对：从策略面板来 = [("via", "strategy")]，别的 = 空。"""
    return [(VIA, VIA_STRATEGY)] if via == VIA_STRATEGY else []


def board_params(query: BoardQuery) -> list[tuple[str, str]]:
    """BoardQuery → 看板自己的查询串（导出链接用）。和 parse_board_query 互逆：按各项目执行期 = 时间什么都不带。"""
    out = [("t", t) for t in query.tables]
    if query.per_project:
        return out
    if query.start or query.end or query.days:
        out += query.time_params()
    else:
        out.append(("days", ALL_TIME))
    return out


# ---------- 帖子 ----------

@dataclass
class Post:
    """一张表里的一篇帖子（同一篇的几行合成一篇）。显示的值取最近检查的那一行。"""

    table_id: str
    project: str
    record_id: str
    record_url: str
    post_key: str
    rows: int                       # 这一篇在这张表里有几行
    platform: str
    persona: str
    writer: str
    label: str
    post_url: str
    publish_ms: Optional[int]
    publish_inferred: bool
    comment_count: Optional[int]
    checked_ms: Optional[int]
    refresh_status: str
    tags: tuple
    pin_status: str
    watched: bool                   # 假 = 只剩没勾「是否巡查」的行：状态停在最后一次检查
    dead: str = ""                  # 失效类里的哪一种（DEAD_KINDS 之一）；带风控中的是空
    dead_but_risk: bool = False     # 本来算失效类，带着风控中所以没算
    risk: bool = False
    hot: bool = False               # 爆贴（沾了大爆的不算）
    super_hot: bool = False
    prep: bool = False              # 流量状态里有「爆帖预备」（人打的）
    boost: bool = False             # 流量状态里有「建议投流」（人打的）
    directions: tuple = ()          # 「方向」：这几行的并集（显示的那一行在前）；空着 = 空
    directions_known: bool = True   # 假 = 这张表没有「方向」那一列（不是空着）
    surge_ms: Optional[int] = None  # 「起量时间」：这几行里最早的那个
    exposure: Optional[int] = None  # 「曝光量」截图读数（四舍五入取整）；None = 没读到
    screenshot: bool = False        # 「相关截图」有内容（没读出曝光时页面上写「截图没读出」）

    def has(self, cat: str) -> bool:
        if cat == CAT_ALL:
            return True
        if cat == CAT_DEAD:
            return bool(self.dead)
        if cat == CAT_DROP:
            # 失效类或风控中：带风控中的 dead 是空的（见 posts_of），所以两样要分开看。
            return bool(self.dead) or self.risk
        if cat in (CAT_GONE, CAT_SUSPECT, CAT_FAILED):
            return bool(self.dead) and DEAD_CAT[self.dead] == cat
        return {CAT_RISK: self.risk, CAT_HOT: self.hot, CAT_SUPER: self.super_hot,
                CAT_PREP: self.prep, CAT_BOOST: self.boost}.get(cat, False)

    def in_window(self, start_ms: Optional[int], end_ms: Optional[int]) -> bool:
        if start_ms is None and end_ms is None:
            return True
        if self.publish_ms is None:
            return False
        return ((start_ms is None or self.publish_ms >= start_ms)
                and (end_ms is None or self.publish_ms < end_ms))


def _record_url(project: summary.ProjectSnapshot, record_id: str) -> str:
    # 和 strategy._record_url 同一个拼法。
    return f"{project.table_url}&record={record_id}" if project.table_url else ""


def _checked_key(row: summary.ReportRow) -> tuple:
    return (row.last_checked_ms is not None, row.last_checked_ms or 0)


def direction_column(project: summary.ProjectSnapshot) -> bool:
    """这张表有没有「方向」那一列（summary.has_direction_column）。一篇帖都没有时 Post.directions_known
    看不到，策略面板块④（directions）要分清「表里没有这一列」和「这一期没有帖」，就问这里。"""
    return summary.has_direction_column(project)


def posts_of(project: summary.ProjectSnapshot, settings: Settings) -> list[Post]:
    """这张表里的帖子，按表里第一次出现的顺序。读表失败的表 = 空。"""
    if project.error or project.report_rows is None:
        return []
    tags = settings.tags
    directions_known = direction_column(project)
    watched_rows = [r for r in project.report_rows if not r.adhoc]
    unwatched_rows = (project.unmonitored_rows if project.unmonitored_rows is not None
                      else [r for r in project.report_rows if r.adhoc])
    groups: dict[str, tuple[list, list]] = {}
    for row, watched in ([(r, True) for r in watched_rows] + [(r, False) for r in unwatched_rows]):
        key = row.post_key or ""
        if not key or key.startswith("row:"):
            continue
        groups.setdefault(key, ([], []))[0 if watched else 1].append(row)
    out = []
    for key, (watched, unwatched) in groups.items():
        chosen = watched or unwatched
        rep = max(chosen, key=_checked_key)
        seen_tags: list[str] = []
        seen_dirs: list[str] = []
        for row in [rep, *chosen]:
            for tag in row.tags:
                if tag not in seen_tags:
                    seen_tags.append(tag)
            for value in row.directions:
                if value not in seen_dirs:
                    seen_dirs.append(value)
        surges = [r.surge_ms for r in chosen if r.surge_ms is not None]
        exposures = [r.exposure for r in chosen if r.exposure is not None]
        exposure = rep.exposure if rep.exposure is not None else (max(exposures) if exposures else None)
        screenshot = any(r.screenshot for r in chosen)
        statuses = {row.refresh_status for row in chosen}
        risk = bool(tags.risk) and tags.risk in seen_tags
        super_hot = bool(tags.super_hot) and tags.super_hot in seen_tags
        hot = bool(tags.hot) and tags.hot in seen_tags and not super_hot
        dead = next((kind for kind in DEAD_KINDS
                     if kind in statuses
                     or (kind == rows_mod.STATUS_GONE and tags.has_dead(seen_tags))
                     or (kind == rows_mod.STATUS_SUSPECT and tags.has_suspect(seen_tags))), "")
        publish_from = rep if rep.publish_ms is not None else next(
            (r for r in chosen if r.publish_ms is not None), rep)
        counts = [r.comment_count for r in chosen if r.comment_count is not None]
        out.append(Post(
            table_id=project.table_id, project=project.label, record_id=rep.record_id,
            record_url=_record_url(project, rep.record_id), post_key=key,
            rows=len(watched) + len(unwatched), platform=rep.platform, persona=rep.persona,
            writer=rep.writer, label=rep.label, post_url=rep.post_url,
            publish_ms=publish_from.publish_ms, publish_inferred=publish_from.publish_inferred,
            comment_count=(rep.comment_count if rep.comment_count is not None
                           else (max(counts) if counts else None)),
            checked_ms=rep.last_checked_ms, refresh_status=rep.refresh_status,
            tags=tuple(seen_tags), pin_status=rep.pin_status, watched=bool(watched),
            dead="" if risk else dead, dead_but_risk=bool(dead) and risk,
            risk=risk, hot=hot, super_hot=super_hot,
            prep=any(t in seen_tags for t in PREP_TAGS),
            boost=any(t in seen_tags for t in BOOST_TAGS),
            directions=tuple(seen_dirs), directions_known=directions_known,
            surge_ms=min(surges) if surges else None,
            exposure=int(round(exposure)) if exposure is not None else None,
            screenshot=screenshot))
    return out


# ---------- 看板 ----------

def board_rows(settings: Settings) -> list[tuple[str, str, bool]]:
    """看板的行：(分类键, 名字, 是不是失效类底下的细分)。名字跟着 settings 里的标签名走。"""
    tags = settings.tags
    return [
        (CAT_ALL, "这段时间发的帖子", False),
        (CAT_DEAD, "疑似受限 / 已失效 / 刷新失败", False),
        (CAT_GONE, GONE_LABEL, True),
        (CAT_SUSPECT, rows_mod.STATUS_SUSPECT, True),
        (CAT_FAILED, rows_mod.STATUS_FAILED, True),
        (CAT_RISK, tags.risk or "风控中", False),
        (CAT_HOT, tags.hot or "爆贴", False),
        (CAT_SUPER, tags.super_hot or "大爆", False),
        (CAT_PREP, "爆贴预备", False),
        (CAT_BOOST, BOOST_TAGS[0], False),
    ]


@dataclass
class Cell:
    count: Optional[int]            # None = 表里缺那一列，待核实
    frozen: int = 0                 # 其中只剩没勾巡查的行（状态停在最后一次检查）


@dataclass
class BoardColumn:
    """看板的一列 = 一个项目在这段时间里的帖子。"""

    table_id: str
    label: str                      # 面板上这张表的项目名
    error: str = ""                 # 读表失败
    posts: list = field(default_factory=list)       # 这段时间里的帖子
    no_time: int = 0                # 限了时间、算不出发布时间、没算进来的帖子
    dead_but_risk: int = 0          # 失效类因为带风控中没算的帖子
    cells: dict = field(default_factory=dict)
    latest_checked_ms: Optional[int] = None
    period: Period = field(default_factory=Period)  # 存着的执行期（没设 = 两头空）
    group: str = GROUP_CURRENT      # 进行中（填了执行期）/ 已结束（没填）
    range_text: str = ""            # 这一列实际数的是哪段发布时间（「11.13-12.8」「不限时间」「最近 7 天（…）」）
    time_params: list = field(default_factory=list)  # 点数字去数据大库带的时间（days / from / to）
    own_period: bool = False        # 这一列按它自己的执行期数（按各项目执行期、而且设了）


@dataclass
class Board:
    as_of_ms: int
    query: BoardQuery
    columns: list                   # 上看板的列：进行中的在前、已结束的在后，各自按面板上项目的顺序
    tables: list                    # [(table_id, 项目名)]：面板上所有项目，给筛选框用
    empty: list = field(default_factory=list)       # 没勾项目时，这段时间一篇都没有、没摆上来的项目名
    unknown_tables: int = 0         # 查询串里指名、面板上没有的表
    periods: dict = field(default_factory=dict)     # 存着的各项目执行期 {table_id: Period}

    @property
    def uses_periods(self) -> bool:
        """按各项目执行期、而且至少有一个项目设了：每一列各写各的时间。"""
        return self.query.per_project and any(self.periods.get(t, Period()).is_set
                                              for t, _ in self.tables)

    @property
    def range_text(self) -> str:
        if self.uses_periods:
            if self.query.unset_all:
                return f"各项目执行期（没填的{ENDED_RANGE}）"
            return f"各项目执行期（没设的看最近 {DEFAULT_DAYS} 天）"
        return self.query.range_text(self.as_of_ms)

    def group_columns(self, group: str) -> list:
        return [c for c in self.columns if c.group == group]


def _cell(posts: list, cat: str, known: bool) -> Cell:
    if not known:
        return Cell(count=None)
    hit = [p for p in posts if p.has(cat)]
    return Cell(count=len(hit), frozen=sum(not p.watched for p in hit))


def build(overview: summary.Overview, settings: Settings, query: Optional[BoardQuery] = None, *,
          now_ms: int, periods: Optional[dict] = None, post_cache: Optional[dict] = None) -> Board:
    """一列一个项目。勾了项目就摆勾的那几个；没勾就摆所有这段时间有帖子的（读表失败的也摆，写明），
    一篇都没有的在页面下面点名。periods = 存着的各项目执行期（stored_periods）：按各项目执行期时
    每一列按自己那段算。不管按哪种时间，填了执行期的是「进行中」，没填的是「已结束」、排在右边。"""
    query = query or BoardQuery()
    periods = periods or {}
    wanted = set(query.tables)
    this_year = today(now_ms).year
    shown, empty = [], []
    for project in overview.projects:
        if wanted and project.table_id not in wanted:
            continue
        period = periods.get(project.table_id, Period())
        own = query.per_project and period.is_set
        if own:
            start_ms, end_ms = period.window()
            range_text = period.text(this_year)
            time_params = [(k, v) for k, v in (("from", period.start), ("to", period.end)) if v]
            limited = True
        else:
            start_ms, end_ms = query.window(now_ms)
            range_text = query.range_text(now_ms)
            time_params = query.time_params()
            limited = query.limited
        # 块②、④在同一请求里用同一份快照和设置。只复用分帖，时间窗、列与告警各自算。
        # 快照持有项目引用。按对象区分同名、同表的不同快照，不把缓存挂在共享 Feed 上。
        if post_cache is None:
            everything = posts_of(project, settings)
        else:
            key = id(project)
            if key not in post_cache:
                post_cache[key] = posts_of(project, settings)
            everything = post_cache[key]
        posts = [p for p in everything if p.in_window(start_ms, end_ms)]
        no_time = sum(p.publish_ms is None for p in everything) if limited else 0
        # 算不出发布时间的也摆出来（格子是 0，下面说几篇没算），不当成「一篇都没有」藏掉
        if not wanted and not posts and not no_time and not project.error:
            empty.append(project.label)
            continue
        status_known = project.report_checked_available
        tags_known = project.report_tags_available
        col = BoardColumn(
            table_id=project.table_id, label=project.label, error=project.error, posts=posts,
            no_time=no_time,
            dead_but_risk=sum(p.dead_but_risk for p in posts),
            latest_checked_ms=project.latest_checked_ms, period=period,
            group=GROUP_CURRENT if period.is_set else GROUP_ENDED,
            range_text=range_text, time_params=time_params, own_period=own)
        for cat, _, _ in board_rows(settings):
            known = not project.error and (
                cat == CAT_ALL
                or (cat in TAG_CATS and tags_known)
                or (cat == CAT_SUSPECT
                    and (tags_known if settings.tags.suspect else status_known))
                or (cat not in (CAT_ALL, CAT_SUSPECT, *TAG_CATS) and status_known))
            col.cells[cat] = _cell(posts, cat, known)
        shown.append(col)
    names = {p.table_id for p in overview.projects}
    # 进行中的在左、已结束的在右（各自保持面板上项目的顺序）。
    shown.sort(key=lambda c: c.group == GROUP_ENDED)
    return Board(as_of_ms=now_ms, query=query, columns=shown,
                 tables=[(p.table_id, p.label) for p in overview.projects], empty=empty,
                 unknown_tables=len(wanted - names),
                 periods={t: p for t, p in periods.items() if t in names})


def data_link(table_id: str, query: BoardQuery, cat: str,
              time_params: Optional[list] = None, via: str = "") -> str:
    """看板上一个数字点过去：数据大库里筛出的就是这几篇（同一个项目、同一段时间、同一类）。
    time_params = 这一列自己的时间（BoardColumn.time_params，按各项目执行期时各列不同）。
    via = 看板是从哪儿点进来的（parse_via）：从策略面板来的，点过去的数据大库顶栏也还是策略那一套。"""
    params = [("t", table_id), *(query.time_params() if time_params is None else time_params)]
    if cat != CAT_ALL:
        params.append(("cat", cat))
    return "/data?" + urlencode(params + via_params(via))


def board_tsv(board: Board, settings: Settings) -> str:
    """「复制数字」：粘到飞书表格、Excel 里正好是一格一个数。左上角写时间范围；待核实写「待核实」。
    有已结束的项目时第一行写每一列是进行中还是已结束；各列时间不一样时表头下面一行写各列的发布时间。"""
    lines = []
    if board.group_columns(GROUP_ENDED):
        lines.append("\t".join(["项目状态", *(GROUP_NAMES[c.group] for c in board.columns)]))
    lines.append("\t".join(_tsv(v) for v in [board.range_text, *(c.label for c in board.columns)]))
    if board.uses_periods:
        lines.append("\t".join(_tsv(v) for v in ["发布时间", *(c.range_text for c in board.columns)]))
    for cat, label, sub in board_rows(settings):
        cells = []
        for col in board.columns:
            cell = col.cells.get(cat)
            cells.append("读表失败" if col.error else
                         ("待核实" if cell is None or cell.count is None else str(cell.count)))
        lines.append("\t".join([_tsv(("  其中 " if sub else "") + label), *cells]))
    return "\n".join(lines)


def _tsv(value: str) -> str:
    """复制出去的一格：空白（含制表符、换行）并成一个空格，再防公式（和 CSV 一样，见 safe_cell）——
    列名、项目名、标签名都是人填的，「=1+1」粘进 Excel 不该被当公式算。"""
    return safe_cell(" ".join(str(value).split()))


# ---------- 数据大库 ----------

@dataclass(frozen=True)
class Query:
    tables: tuple = ()              # 空 = 所有项目
    start: str = ""                 # 发布时间（北京时间日期，含头含尾）
    end: str = ""
    days: Optional[int] = None      # 最近 N 天（含今天）；设了就不看 start / end
    statuses: tuple = ()            # 巡查状态，任一；BLANK_STATUS = 空着
    tags: tuple = ()                # 流量状态，任一
    dirs: tuple = ()                # 方向，任一；BLANK_DIRECTION = 空着（表里没有这一列的不算）
    cat: str = ""                   # 看板的分类（CATS）
    cmin: Optional[int] = None      # 评论数大于
    cmax: Optional[int] = None      # 评论数小于
    emin: Optional[int] = None      # 曝光量大于等于
    emax: Optional[int] = None      # 曝光量小于等于
    platform: str = ""              # xhs / douyin
    watched: str = ""               # "1" 只看勾了巡查的，"0" 只看没勾的
    text: str = ""                  # 素人编号、撰稿人、内容、链接里包含
    sort: str = SORT_COMMENTS

    def window(self, now_ms: int) -> tuple[Optional[int], Optional[int]]:
        if self.days:
            end = today(now_ms)
            return window_ms(end - timedelta(days=self.days - 1), end)
        return window_ms(parse_day(self.start), parse_day(self.end))


def _int(text: str, low: int, high: int) -> Optional[int]:
    try:
        value = int(text.strip())
    except (ValueError, AttributeError):
        return None
    return value if low <= value <= high else None


def parse_query(params: dict) -> tuple[Query, list[str]]:
    """查询串（parse_qs 的结果）→ Query，加上看不懂的几样（原样说给人听，不猜）。"""
    def one(key: str) -> str:
        values = params.get(key) or [""]
        return (values[-1] or "").strip()

    def many(key: str, limit: int = MAX_TEXT) -> tuple:
        out = []
        for value in params.get(key) or []:
            value = (value or "").strip()[:limit]
            if value and value not in out:
                out.append(value)
        return tuple(out[:200])

    problems = []
    start, end = one("from"), one("to")
    if start and parse_day(start) is None:
        problems.append(f"开始日期「{start[:20]}」看不懂，要写成 YYYY-MM-DD，没用上")
        start = ""
    if end and parse_day(end) is None:
        problems.append(f"结束日期「{end[:20]}」看不懂，要写成 YYYY-MM-DD，没用上")
        end = ""
    if start and end and start > end:
        problems.append("开始日期晚于结束日期，两头对调了")
        start, end = end, start
    days = None
    if one("days"):
        days = _int(one("days"), 1, MAX_DAYS)
        if days is None:
            problems.append(f"「最近几天」要是 1～{MAX_DAYS} 的整数，没用上")
    counts = []
    for key, word in (("cmin", "大于"), ("cmax", "小于")):
        value = None
        if one(key):
            value = _int(one(key), 0, 10**9)
            if value is None:
                problems.append(f"评论数{word}那一格要填整数，没用上")
        counts.append(value)
    exposures = []
    for key, word in (("emin", "大于等于"), ("emax", "小于等于")):
        value = None
        if one(key):
            value = _int(one(key), 0, 10**9)
            if value is None:
                problems.append(f"曝光量{word}那一格要填整数，没用上")
        exposures.append(value)
    cat = one("cat")
    if cat and cat not in CATS:
        problems.append("看板分类看不懂，没用上")
        cat = ""
    platform = one("pf")
    if platform not in ("", *PLATFORMS):
        platform = ""
    watched = one("w")
    if watched not in ("", "1", "0"):
        watched = ""
    sort = one("sort")
    if sort not in SORTS:
        sort = SORT_COMMENTS
    return Query(tables=many("t"), start=start, end=end, days=days, statuses=many("st"),
                 tags=many("tag"), dirs=many("dir", MAX_DIRECTION), cat="" if cat == CAT_ALL else cat,
                 cmin=counts[0],
                 cmax=counts[1], emin=exposures[0], emax=exposures[1],
                 platform=platform, watched=watched,
                 text=one("q")[:MAX_TEXT], sort=sort), problems


def query_params(query: Query) -> list[tuple[str, str]]:
    """Query → 查询串（导出链接、分页回填用）。和 parse_query 互逆。"""
    out = [("t", t) for t in query.tables]
    if query.days:
        out.append(("days", str(query.days)))
    else:
        out += [(k, v) for k, v in (("from", query.start), ("to", query.end)) if v]
    out += [("st", s) for s in query.statuses]
    out += [("tag", t) for t in query.tags]
    out += [("dir", d) for d in query.dirs]
    for key, value in (("cat", query.cat), ("pf", query.platform), ("w", query.watched),
                       ("q", query.text)):
        if value:
            out.append((key, value))
    for key, value in (("cmin", query.cmin), ("cmax", query.cmax)):
        if value is not None:
            out.append((key, str(value)))
    for key, value in (("emin", query.emin), ("emax", query.emax)):
        if value is not None:
            out.append((key, str(value)))
    if query.sort != SORT_COMMENTS:
        out.append(("sort", query.sort))
    return out


@dataclass
class Found:
    posts: list                     # 排好序的全部（页面只摆前 DISPLAY_LIMIT 篇，导出全给）
    projects: list                  # [(table_id, 项目名)]：所有项目，给筛选框用
    statuses: list                  # 数据里出现过的巡查状态（给筛选框用）
    tags: list                      # 数据里出现过的流量状态
    failed: list                    # 读表失败、不在结果里的项目名
    unknown_tables: int = 0         # 查询串里指名、面板上没有的表
    no_time: int = 0                # 按发布时间筛了、算不出发布时间没算进来的帖子
    # 数据里出现过的方向（按篇数从多到少，同数按名字），末尾是 BLANK_DIRECTION（有表有这一列时才放）。
    directions: list = field(default_factory=list)


def direction_values(post: Post) -> tuple:
    """筛「方向」时这一篇算哪几个值：有就是它们；表里有这一列、空着 = BLANK_DIRECTION；
    表里没有这一列 = 什么都不算（筛「（空）」时不出现）。"""
    if post.directions:
        return post.directions
    return (BLANK_DIRECTION,) if post.directions_known else ()


def _sort_key(query: Query):
    if query.sort == SORT_EXPOSURE:
        return lambda p: (p.exposure is None, -(p.exposure or 0), -(p.comment_count or 0),
                          -(p.publish_ms or 0))
    if query.sort == SORT_PUBLISH:
        return lambda p: (p.publish_ms is None, -(p.publish_ms or 0), -(p.comment_count or 0))
    if query.sort == SORT_CHECKED:
        return lambda p: (p.checked_ms is None, -(p.checked_ms or 0), -(p.comment_count or 0))
    if query.sort == SORT_DIRECTION:
        # 按第一个方向值的字面排，空着的（含表里没有这一列的）排最后；同方向评论数从高到低。
        return lambda p: (not p.directions, p.directions[0] if p.directions else "",
                          p.comment_count is None, -(p.comment_count or 0), -(p.publish_ms or 0))
    return lambda p: (p.comment_count is None, -(p.comment_count or 0), -(p.publish_ms or 0))


def search(overview: summary.Overview, settings: Settings, query: Query, *,
           now_ms: int) -> Found:
    wanted = set(query.tables)
    names = {p.table_id for p in overview.projects}
    start_ms, end_ms = query.window(now_ms)
    text = query.text.lower()
    machine = settings.tags.namespace()
    all_statuses: list[str] = []
    all_tags: list[str] = []
    dir_counts: dict = {}
    any_direction_column = False
    hits, failed, no_time = [], [], 0
    for project in overview.projects:
        if project.error:
            if not wanted or project.table_id in wanted:
                failed.append(project.label)
            continue
        for post in posts_of(project, settings):
            status = post.refresh_status or BLANK_STATUS
            if status not in all_statuses:
                all_statuses.append(status)
            all_tags.extend(t for t in post.tags if t not in all_tags)
            for value in post.directions:
                dir_counts[value] = dir_counts.get(value, 0) + 1
            any_direction_column = any_direction_column or post.directions_known
            if wanted and post.table_id not in wanted:
                continue
            if query.platform and post.platform != query.platform:
                continue
            if query.watched and post.watched != (query.watched == "1"):
                continue
            if query.statuses and status not in query.statuses:
                continue
            if query.tags and not set(query.tags) & set(post.tags):
                continue
            if query.dirs and not set(query.dirs) & set(direction_values(post)):
                continue
            if query.cat and not post.has(query.cat):
                continue
            if query.cmin is not None and not (post.comment_count is not None
                                               and post.comment_count > query.cmin):
                continue
            if query.cmax is not None and not (post.comment_count is not None
                                               and post.comment_count < query.cmax):
                continue
            if query.emin is not None and not (post.exposure is not None
                                               and post.exposure >= query.emin):
                continue
            if query.emax is not None and not (post.exposure is not None
                                               and post.exposure <= query.emax):
                continue
            if text and not any(text in (v or "").lower() for v in
                                (post.persona, post.writer, post.label, post.post_url,
                                 post.project)):
                continue
            if not post.in_window(start_ms, end_ms):
                no_time += post.publish_ms is None
                continue
            hits.append(post)
    hits.sort(key=_sort_key(query))
    order = {name: i for i, name in enumerate(STATUS_ORDER)}
    all_statuses.sort(key=lambda s: (s == BLANK_STATUS, order.get(s, len(order)), s))
    rank = {t: i for i, t in enumerate(machine)}
    all_tags.sort(key=lambda t: (rank.get(t, len(rank)), t))
    directions = sorted(dir_counts, key=lambda d: (-dir_counts[d], d))
    if any_direction_column and BLANK_DIRECTION not in directions:
        directions.append(BLANK_DIRECTION)
    return Found(posts=hits, projects=[(p.table_id, p.label) for p in overview.projects],
                 statuses=all_statuses, tags=all_tags, failed=failed,
                 unknown_tables=len(wanted - names), no_time=no_time, directions=directions)


# ---------- 导出 ----------

# 「方向」「起量时间」是 2026-12 加的，**只往末尾追加**：已有的导入模板按列的位置对，插在中间会错位。
CSV_HEAD = ("项目", "素人编号", "撰稿人", "内容", "平台", "帖子链接", "发布时间", "发布时间来源",
            "评论数", "巡查状态", "流量状态", "置顶状态", "是否巡查", "最近检查时间", "表里几行",
            "表里这一行", "方向", "起量时间", "曝光量")


def safe_cell(value: Any) -> str:
    """导出的一格：以 = + - @ 开头的字前面加一个 '，Excel / 飞书打开时不当公式算。"""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA_LEAD) else text


def post_cells(post: Post) -> list[str]:
    return [post.project, post.persona, post.writer, post.label,
            PLATFORMS.get(post.platform, post.platform), post.post_url, stamp(post.publish_ms),
            ("" if post.publish_ms is None else
             "按链接推（最早可能）" if post.publish_inferred else "表里"),
            "" if post.comment_count is None else str(post.comment_count),
            post.refresh_status, "、".join(post.tags), post.pin_status,
            "是" if post.watched else "否（状态停在最后一次检查）", stamp(post.checked_ms),
            str(post.rows), post.record_url, "、".join(post.directions), stamp(post.surge_ms),
            "" if post.exposure is None else str(post.exposure)]


def _csv(head: tuple, rows: list) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(head)
    for row in rows:
        writer.writerow([safe_cell(v) for v in row])
    # 带 BOM：Excel 双击打开才认得是 UTF-8，不然中文是乱码。
    return "﻿" + buffer.getvalue()


def data_csv(posts: list) -> str:
    return _csv(CSV_HEAD, [post_cells(p) for p in posts])


def board_csv(board: Board, settings: Settings) -> str:
    """看板明细：每个项目、每一类各是哪几篇（一篇沾了几类就出现几次）。不含「这段时间发的帖子」那一行。"""
    rows = []
    for col in board.columns:
        for cat, label, _ in board_rows(settings):
            if cat == CAT_ALL:
                continue
            for post in col.posts:
                if post.has(cat):
                    rows.append([col.range_text or board.range_text, label, *post_cells(post)])
    return _csv(("时间范围", "分类", *CSV_HEAD), rows)


def column_json(col: BoardColumn, settings: Settings) -> dict:
    return {"table_id": col.table_id, "label": col.label, "error": col.error,
            "group": col.group, "range": col.range_text, "period": col.period.as_json(),
            "own_period": col.own_period,
            "no_time": col.no_time, "dead_but_risk": col.dead_but_risk,
            "latest_checked_ms": col.latest_checked_ms,
            "cells": {cat: {"count": col.cells[cat].count, "frozen": col.cells[cat].frozen}
                      for cat, _, _ in board_rows(settings)}}


def board_json(board: Board, settings: Settings) -> dict:
    start_ms, end_ms = board.query.window(board.as_of_ms)
    return {"as_of_ms": board.as_of_ms, "range": board.range_text,
            "per_project": board.query.per_project, "unset_all": board.query.unset_all,
            "periods": {t: p.as_json() for t, p in board.periods.items()},
            "query": board_params(board.query), "from_ms": start_ms, "until_ms": end_ms,
            "rows": [{"key": c, "label": l, "sub": s} for c, l, s in board_rows(settings)],
            "columns": [column_json(c, settings) for c in board.columns],
            "empty": board.empty, "tables": [{"table_id": t, "label": l} for t, l in board.tables]}


def post_json(post: Post) -> dict:
    return {"project": post.project, "table_id": post.table_id, "record_id": post.record_id,
            "record_url": post.record_url, "rows": post.rows, "platform": post.platform,
            "persona": post.persona, "writer": post.writer, "label": post.label,
            "post_url": post.post_url, "publish_ms": post.publish_ms,
            "publish_inferred": post.publish_inferred, "comment_count": post.comment_count,
            "checked_ms": post.checked_ms, "refresh_status": post.refresh_status,
            "tags": list(post.tags), "pin_status": post.pin_status, "watched": post.watched,
            "dead": post.dead, "risk": post.risk, "hot": post.hot, "super_hot": post.super_hot,
            "prep": post.prep, "boost": post.boost, "directions": list(post.directions),
            "directions_known": post.directions_known, "surge_ms": post.surge_ms,
            "exposure": post.exposure, "screenshot": post.screenshot}
