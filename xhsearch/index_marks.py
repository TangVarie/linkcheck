"""块②「这一期做出来没有」图上标搜索指数异动 + 页头一句只摆数（飞轮更新第 7 步，2026-12 加）。

**纯函数：不读飞书、不写任何东西、不看钟。** 只看块②那一份（period_check.Line）里这个项目的品牌词合计
（`Line.series`），只在图上那几天（`period_check.chart_span`）里找。两种异动，线先这么定，回看再调：

* **高点**（`spikes`）：某一天是个数（「-」「<N」从不算；截图读数照算，和块②一样），而且 ≥ 前 14 天
  （d−14…d−1，按日历数）有数那几天中位数的 1.5 倍。前 14 天至少 7 天有数（`period_check.MIN_DAYS`）才比；
  「-」「<N」不进中位数。中位数和块③同一个算法（`after_burst.median`）：单数个取中间那个，双数个取中间两个的平均，
  分数精确。中位数是 0 的不比（说不出是几倍）。
* **走低**（`drop`）：只看最近 14 天（到搜索指数填到那天为止）：近 7 天日均 ≤ 再往前 7 天日均 × 0.85
  （低 15% 及以上）。两段各至少 5 天有数；日均只算有数的天（`period_check.stretch`，和块② `Stretch.mean` 一样）；
  再往前 7 天日均是 0 的不比。近 7 天要整段在图上。

比的都是分数（`Fraction`），正好 1.5 倍、正好低 15% 都算。图上（period_view.chart_svg）高点那天在点外面一个圈、
走低那 7 天在横轴上面一道细横线；页头（`head_text`）一句只摆数：每个项目最近 7 天里（到它填到那天）最近的那个高点——
那天的值、是中位数的几倍、前后 1 天（d−1…d+1）起量的有几组（块③分好的组，就是图上小三角那一份：
after_burst.surges_by_table）、投流记录有几次（块②那份投流记录 `Line.boost_by_day`，说法照块②「本期帖子」卡片）；
有走低的再加一句。句子不用因果词（`period_check.CAUSAL`）。

块②的判词、句子、注、卡片、底色、日均虚线、投流竖线、小三角都不看这里；一个异动都没有时页面、/api/strategy、
复制小结和加它以前一字不差。字都在这里拼好（纯文本），页面那边转义。

只 import after_burst（中位数）和 period_check（tests/test_index_marks.py 按语法树查）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction
from typing import Any, Optional

from . import period_check
from .after_burst import median

# 高点：前几天（日历天）、至少几天有数、到中位数的几倍。
SPIKE_DAYS = 14
SPIKE_MIN = period_check.MIN_DAYS
SPIKE_RATIO = Fraction(3, 2)
# 走低：近几天比再往前几天、每段至少几天有数、低几成算（低 DROP_PCT% 及以上）。
DROP_DAYS = 7
DROP_MIN = 5
DROP_PCT = 15
DROP_RATIO = Fraction(100 - DROP_PCT, 100)
# 页头：只说最近几天里（到填到那天）的高点；起量组、投流记录数前后几天。
HEAD_DAYS = 7
AROUND = 1

# 图上每个记号的 <title>（鼠标停上去看得到）、图下面那一行图例、页头那一句。
SPIKE_TITLE = f"{{day}} 搜索指数 {{value}}，是前 {SPIKE_DAYS} 天中位数的 {{ratio}} 倍"
DROP_TITLE = f"近 {DROP_DAYS} 天日均比再往前 {DROP_DAYS} 天{{pct}}"
LEGEND = (f"圈 = 比前 {SPIKE_DAYS} 天中位数高 {float(SPIKE_RATIO):g} 倍以上的那天；"
          f"底下的横线 = 近 {DROP_DAYS} 天日均比再往前 {DROP_DAYS} 天低 {DROP_PCT}% 以上")
HEAD = "指数异动：{items}"
HEAD_SPIKE = f"{{code}} {{title}}；前后 {AROUND} 天{{groups}}、{{boosts}}"
HEAD_DROP = "{code} {title}"
GROUPS = "起量 {g} 组"
# 块③没算出来（不知道有几组）：不写 0。
GROUPS_UNKNOWN = "起量组" + period_check.UNKNOWN


def ratio_text(ratio: Any) -> str:
    """几倍：一位小数，四舍五入（.05 往上进）：7/4 → 「1.8」，2 → 「2.0」。分数算，不经浮点。"""
    tenths = period_check.half_up(Fraction(ratio) * 10)
    return f"{tenths // 10}.{tenths % 10}"


@dataclass(frozen=True)
class Spike:
    """一个高点：那天、那天的数、前 14 天有数那几天的中位数（> 0）。ratio = value ÷ median（≥ 1.5）。"""

    day: date
    value: int
    median: Fraction

    @property
    def ratio(self) -> Fraction:
        return Fraction(self.value) / self.median

    @property
    def ratio_text(self) -> str:
        return ratio_text(self.ratio)

    @property
    def title(self) -> str:
        return SPIKE_TITLE.format(day=period_check.mmdd(self.day), value=self.value, ratio=self.ratio_text)


@dataclass(frozen=True)
class Drop:
    """走低：近 7 天（start～end，end = 搜索指数填到那天）日均 last，再往前 7 天日均 before（> 0）。
    ratio = last ÷ before（≤ 0.85）；pct 是低多少（「18%」，照 period_check.pct_text 四舍五入）。"""

    start: date
    end: date
    last: Fraction
    before: Fraction

    @property
    def ratio(self) -> Fraction:
        return self.last / self.before

    @property
    def pct(self) -> str:
        return f"{period_check.half_up((1 - self.ratio) * 100)}%"

    @property
    def title(self) -> str:
        return DROP_TITLE.format(pct=period_check.pct_text(self.ratio))


@dataclass(frozen=True)
class Marks:
    """一张表的异动：spikes 按日子排；drop 没有 = None。"""

    table_id: str
    code: str
    spikes: tuple = ()
    drop: Optional[Drop] = None

    @property
    def any(self) -> bool:
        return bool(self.spikes) or self.drop is not None


def _numeric(series: period_check.Series, day: date) -> Optional[int]:
    """这一天的数；没贴、「-」「<N」= None（截图读数照算）。"""
    item = series.days.get(day)
    if item is None or item.value.censored:
        return None
    return item.value.value


def spikes(series: Optional[period_check.Series], first: date, last: date) -> list:
    """first～last（含头含尾）里的高点（`Spike`），按日子排。前 14 天可以在这一段外面（逐日的数里有就算）。"""
    if series is None:
        return []
    out = []
    for day in sorted(d for d in series.days if first <= d <= last):
        value = _numeric(series, day)
        if value is None:
            continue
        before = [_numeric(series, day - timedelta(days=i)) for i in range(1, SPIKE_DAYS + 1)]
        have = [v for v in before if v is not None]
        if len(have) < SPIKE_MIN:
            continue
        middle = median(have)
        if middle > 0 and Fraction(value) >= SPIKE_RATIO * middle:
            out.append(Spike(day=day, value=value, median=middle))
    return out


def drop(series: Optional[period_check.Series], first: Optional[date] = None) -> Optional[Drop]:
    """最近 14 天的走低（`Drop`）或 None。first = 图上第一天：近 7 天有一天在它前面就不算（不画到图外）。"""
    end = series.filled_to if series is not None else None
    if end is None:
        return None
    start = end - timedelta(days=DROP_DAYS - 1)
    if first is not None and start < first:
        return None
    last = period_check.stretch(series, start, end)
    before = period_check.stretch(series, start - timedelta(days=DROP_DAYS), start - timedelta(days=1))
    if last.numeric < DROP_MIN or before.numeric < DROP_MIN or not before.mean:
        return None
    if last.mean <= before.mean * DROP_RATIO:
        return Drop(start=start, end=end, last=last.mean, before=before.mean)
    return None


def of_line(line: period_check.Line) -> Marks:
    """块②一张表（一张图）的异动。没贴品牌词合计、没有图 = 空的。"""
    span = period_check.chart_span(line)
    if span is None:
        return Marks(table_id=line.table_id, code=line.code)
    first, last = span
    return Marks(table_id=line.table_id, code=line.code, spikes=tuple(spikes(line.series, first, last)),
                 drop=drop(line.series, first))


# ---------- 页头一句 ----------


def _around(day: date) -> list:
    return [day + timedelta(days=i) for i in range(-AROUND, AROUND + 1)]


def _groups(line: period_check.Line, day: date, surges: Optional[dict], known: Optional[set] = None) -> str:
    """前后 1 天起量的有几组：块③那一份里这张表的组，起点落在 d−1…d+1 的。surges 是 None = 块③没算出来；
    known 是块③知道有几组的表（after_burst.grouped_tables），给了而这张表不在里面（帖子没读全、没有起量时间）
    也写「起量组待核实」，不写 0 组。"""
    if surges is None or (known is not None and line.table_id not in known):
        return GROUPS_UNKNOWN
    days = set(_around(day))
    return GROUPS.format(g=sum(1 for start, *_rest in surges.get(line.table_id, ()) if start in days))


def _boosts(line: period_check.Line, day: date) -> str:
    """前后 1 天的投流记录：块②那一份按日子数的（`Line.boost_by_day`），说法照「本期帖子」卡片那一行。"""
    if line.boosts_missing:
        return period_check.BOOST_NO_COLUMNS
    if line.boost_by_day is None:
        return period_check.BOOST_UNKNOWN
    return period_check.BOOST_COUNT.format(k=sum(line.boost_by_day.get(d, 0) for d in _around(day)))


def recent_spike(marks: Marks, filled_to: Optional[date]) -> Optional[Spike]:
    """最近 7 天里（filled_to−6…filled_to）最近的那个高点；没有 = None。"""
    if filled_to is None:
        return None
    shown = [s for s in marks.spikes if filled_to - timedelta(days=HEAD_DAYS - 1) <= s.day <= filled_to]
    return shown[-1] if shown else None


def head_items(result: Optional[period_check.Result], surges: Optional[dict] = None,
               known: Optional[set] = None) -> list:
    """页头那一句里一个项目一段（纯文本）。块②摆的表、面板顺序；同一个代号几张表共用一组数，只说第一张
    （和页头「搜索指数填到 …」一个取法）。没贴的、没有异动的不说。"""
    if result is None:
        return []
    out, seen = [], set()
    for line in result.lines:
        if line.series is None or line.code in seen:
            continue
        seen.add(line.code)
        marks = of_line(line)
        parts = []
        spike = recent_spike(marks, line.filled_to)
        if spike is not None:
            parts.append(HEAD_SPIKE.format(code=line.code, title=spike.title, groups=_groups(line, spike.day, surges, known),
                                           boosts=_boosts(line, spike.day)))
        if marks.drop is not None:
            parts.append(HEAD_DROP.format(code=line.code, title=marks.drop.title))
        if parts:
            out.append("；".join(parts))
    return out


def head_text(result: Optional[period_check.Result], surges: Optional[dict] = None,
              known: Optional[set] = None) -> str:
    """页头「指数异动：…」那一句（纯文本，页面转义）；一个都没有 = 空串。`surges` 是块③那一份
    （after_burst.surges_by_table），None = 块③没算出来（写「起量组待核实」）；`known` 是块③知道有几组的表
    （after_burst.grouped_tables），不在里面的也写「起量组待核实」。"""
    items = head_items(result, surges, known)
    return HEAD.format(items="；".join(items)) if items else ""


# ---------- /api/strategy 的 index_marks ----------


def as_json(result: Optional[period_check.Result]) -> Optional[dict]:
    """{table_id: {"spikes": [{day, value, ratio}], "drop": {from, to, pct} 或 null}}，只有有异动的表；
    一个都没有 = None（/api/strategy 不加这个键）。只有日子和数。"""
    if result is None:
        return None
    out = {}
    for line in result.lines:
        marks = of_line(line)
        if not marks.any:
            continue
        found = marks.drop
        out[line.table_id] = {
            "spikes": [{"day": s.day.isoformat(), "value": s.value, "ratio": s.ratio_text} for s in marks.spikes],
            "drop": None if found is None else {"from": found.start.isoformat(), "to": found.end.isoformat(),
                                                "pct": found.pct},
        }
    return out or None
