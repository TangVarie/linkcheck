"""策略面板块③「爆帖之后搜索动没动？」（2026-12 策略面板改版第 4 步 4b）。

**纯函数：不读飞书、不写任何东西、不看钟。** **系统给数、策略判**：本期的爆帖按起量日分组，每组起量后 3 天的
搜索指数比前 7 天高多少、低多少，前后有没有投流记录、有没有发产品帖。句子只摆数，没有判断词，不用因果词
（`period_check.CAUSAL`），「拉没拉动」只在句尾那一句里出现、留给策略判；建议整块固定一句（`SUGGESTION`）。
句子、卡片都是这里拼好的纯文本，页面（after_burst_view）只排版、转义。

数从哪来，一样都不另数、不另读飞书（都是策略页这一刻已经算好的）：

* 搜索指数 = 块②「这一期做出来没有」那一份（period_check.Result）里这个项目的品牌词合计（`Line.series`），
  和块②同一批项目、同一份表；网址里加的对照段不管。「-」「<100」和没贴的日子都不算有数（period_check.Value.censored）。
  块②这个项目没贴搜索指数的，这一块不摆它（块②已经说了）。
* 爆帖 = 块④「各方向这一期怎么样？」那一份（directions.Result）里这个项目本期、块④那一句里数的爆
  （`directions.hot_posts`：分类模式是流量帖里爆的，不分类模式是有方向值的帖里爆的），两块的爆帖数对得上；
  产品帖 = 块④分得出流量 / 产品时带产品方向的帖（`directions.product_posts`），分不出的项目产品帖数不知道。
  本期也用块④那一段（设了执行期的按执行期，没设的最近 30 天）。
* 起量日 = 帖子「起量时间」（board.Post.surge_ms：同一篇几行里最早的；在原行重发以后旧帖留下的起量时间已经读成空着，
  见 rows.drop_old_post_stamps）落在北京时间哪天。表里没有这一列看 ProjectSnapshot.columns（None = 不知道，按有算）。
* 投流记录 = 读表时挂在项目快照上的那一份（`ProjectSnapshot.boosts`，boosts.BoostLog，一行 × 一个日子），
  整张表都算：投别的帖也会动搜索。「其中这组爆帖自己的」按记录的 record_id 对到帖子（同一篇几行都算）。

算法（日子都按北京时间，和块②一样）：

* 起量日相隔不超过 1 天的连着并成一组（d、d+1 一组，d、d+2 分开），组的起点 a = 组里最早那天。
* 起量后 3 天比前 7 天 = a、a+1、a+2 三天的均值 − a−7…a−1 里有数那几天的中位数。三天都要有数，前 7 天至少 4 天
  有数；不够的「等数」：搜索指数还没填到 a+2（`WAIT`），或者填到了、要的那几天缺数（`GAP`）。分数精确算，显示时
  四舍五入（period_check.half_up），正负号照块①（rising.signed，负数是真减号）。
* 排名：本期里每一天（到搜索指数填到那天往前 2 天为止）能算的都算一遍，这一组排第几高（一样高的并列取靠前的）；
  能算的不到 7 天不排。
* 投流记录：a−1…a+2（含头含尾）里的条数；≥ 1 条这一组标「分不开」。投流记录不知道的不标，卡片上照块②那张卡说。
* 产品帖：发布日在 a…a+2 的产品帖篇数；块④产品方向那张卡上那一行是几组合起来（一篇只算一次）。
* 一组的标签：等数 > 分不开 > 没有（数在这）。

监控面板（飞轮更新第 9 步）：每组 a～a+2 里搜索指数表还没贴的日子（`Group.unpasted`），`paste_due` 挑出来给监控面板
「搜索指数（每周一贴）」那一两行「今天该补：… 中午后补贴 … 的指数」「之后要补：…」；策略页不放。

只 import config、directions、period_check、rising（tests/test_after_burst.py 按语法树查）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from fractions import Fraction
from typing import Any, Optional

from . import directions, period_check, rising
from .config import Settings

# 规则版本：窗口、合组、排名的门槛一改就加一（「怎么算的」里写着）。
RULES = "1"
AFTER_DAYS = 3          # 起量日起几天算均值
BEFORE_DAYS = 7         # 前几天算中位数
MIN_BEFORE = 4          # 前 7 天至少几天有数
MERGE_GAP = 1           # 起量日相隔不超过几天合成一组
MIN_RANK = 7            # 本期能算的天数不到这么多不排
BOOST_BEFORE = 1        # 投流记录从起量前几天数起（到起量后 AFTER_DAYS - 1 天）
SHOWN_GAPS = 3          # 「缺 k 天的数」最多列几天

WAIT = "wait"
GAP = "gap"
LABEL_WAIT = "等数"
LABEL_MIXED = "分不开"
LABEL_PLAIN = "数在这"

# 这个项目属于哪种（`_mode`，第一条满足的生效）。
MODE_UNREAD = "unread"                      # 帖子没读全 / 块④没这个项目
MODE_NO_BURSTS = "no_bursts"                # 本期 0 篇爆帖
MODE_NO_SURGE_COLUMN = "no_surge_column"    # 表里没有「起量时间」这一列
MODE_NO_SURGE = "no_surge"                  # 爆帖都没有起量时间
MODE_GROUPED = "grouped"                    # 分了组

# 投流记录知不知道（卡片、句子照块②「本期帖子」卡那一行的说法）。
BOOSTS_KNOWN = "known"
BOOSTS_UNKNOWN = "unknown"
BOOSTS_NO_COLUMNS = "no_columns"

# 页面字里统一写「爆贴」（12-13 夜，和标签名、全站一个写法；以前写「爆帖」）。
# 句子（`sentence`）。{period} 是本期的名字（period_check.period_name：「第二期」「本期」，和块②、块④一致）。
# 不写「②」这种编号代称（12-13 交接前，方案 30）：写那一块的标题。谁去哪里贴，那一块自己说。
NO_INDEX = "上面「这一期做出来没有」那一块有了搜索指数，这里才有数。"
UNREAD = "帖子没读全，这一块先不算。"
NO_BURSTS = "{period}还没有爆贴。"
NO_SURGE = "{period} {n} 篇爆贴，表里都没有起量时间，分不了组。"
NO_SURGE_COLUMN = "{period} {n} 篇爆贴，表里没有「{column}」这一列，分不了组。"
HEAD = f"{{period}} {{n}} 篇爆贴按起量日分 {{g}} 组，起量后 {AFTER_DAYS} 天比前 {BEFORE_DAYS} 天：{{groups}}。"
TOKEN = "{label} 组 {lift}"
TOKEN_WAIT = "{label} 组" + LABEL_WAIT
TOKEN_MIXED = "{label} 组" + LABEL_MIXED + "（前后有 {k} 次投流记录）"
NO_BOOSTS = "{g} 组前后表里都没有投流记录。"
BOOST_UNKNOWN = period_check.BOOST_UNKNOWN + "。"
BOOST_NO_COLUMNS = period_check.BOOST_NO_COLUMNS + "。"
UNGROUPED = "另 {k} 篇表里没有起量时间，没分组。"
TAIL = LABEL_PLAIN + "，拉没拉动，策略判。"
TAIL_WAIT = "等搜索指数填上再看。"
# 整块句子下面那一句（策略面板改版定的原话），一块一次。
SUGGESTION = "策略定：这类爆贴下次起量，要不要在 1～2 天里同步发产品帖或投聚光搜索（花钱）。"

# 卡片（`cards`）。
CARD_INDEX = "每组搜索指数"
CARD_PRODUCTS = f"起量当天到第 {AFTER_DAYS - 1} 天的产品帖"
CARD_BOOSTS = f"起量前 {BOOST_BEFORE} 天到后 {AFTER_DAYS - 1} 天的投流记录"
GROUPS_LINE = "{n} 篇爆贴分 {g} 组"
GROUPS_HOW = f"每组：起量后 {AFTER_DAYS} 天的均值减前 {BEFORE_DAYS} 天的中位数"
UNGROUPED_SMALL = "另 {k} 篇表里没有起量时间，没分组"
INDEX_LINE = f"{{label}}：起量后 {AFTER_DAYS} 天均 {{after}}，前 {BEFORE_DAYS} 天中位 {{before}}，{{lift}}"
INDEX_WAIT = "{label}：" + LABEL_WAIT
WAIT_TEXT = "搜索指数填到 {filled}，要填到 {need} 才有"
WAIT_EMPTY = "搜索指数还没填，要填到 {need} 才有"
GAP_TEXT = "缺 {k} 天的数（{days}）"
AND_MORE = " 等"
RANK = "{period}能算的 {n} 天里第 {k} 高"
NO_RANK = f"{{period}}能算的天数不到 {MIN_RANK} 天，不排"
OUTSIDE_RANK = "起量日不在{period}能算的日子里，不排"
PRODUCT_LINE = "{label}：{k} 篇"
NO_KINDS = "这个项目分不出产品帖"
BOOST_LINE = "{label}：{k} 次"
OWN = "，其中这组爆贴自己的 {j} 次"


def beijing_day(ms: int) -> date:
    """一个时刻落在北京时间哪天（和块②的日子一个口径）。"""
    return period_check.beijing_now(ms).date()


# ---------- 分组 ----------


def group_days(days) -> list:
    """几个起量日 → 几组（每组是排好的日子 tuple）：相隔不超过 MERGE_GAP 天的连着并（d、d+1、d+2 是一组，
    d、d+2 分开）。"""
    out: list = []
    for day in sorted(set(days)):
        if out and (day - out[-1][-1]).days <= MERGE_GAP:
            out[-1].append(day)
        else:
            out.append([day])
    return [tuple(g) for g in out]


def group_label(days) -> str:
    """一组叫什么：一天「11-19」；两天同月「11-19/20」、跨月「11-30/12-01」；三天及以上「11-19～11-21」。"""
    mmdd = period_check.mmdd
    first, last = days[0], days[-1]
    if len(days) == 1:
        return mmdd(first)
    if len(days) == 2:
        tail = f"{last.day:02d}" if last.month == first.month else mmdd(last)
        return f"{mmdd(first)}/{tail}"
    return f"{mmdd(first)}～{mmdd(last)}"


# ---------- 起量后 3 天比前 7 天 ----------


def _numeric(series: period_check.Series, day: date) -> Optional[int]:
    """这一天的数：没贴、「-」「<N」= None（不算有数，和块②一个口径）。"""
    item = series.days.get(day)
    if item is None or item.value.censored:
        return None
    return item.value.value


def median(values) -> Fraction:
    """中位数（分数精确）：双数个取中间两个的平均。"""
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return Fraction(ordered[mid])
    return Fraction(ordered[mid - 1] + ordered[mid], 2)


@dataclass(frozen=True)
class Lift:
    """起量日 a 那一组的「起量后 3 天比前 7 天」。value = after_mean − before_median（算不出 = None，why 说为什么：
    WAIT 搜索指数还没填到 need = a+2；GAP 填到了、missing 那几天缺数）。filled_to 是搜索指数填到哪天。"""

    anchor: date
    need: date
    filled_to: Optional[date]
    value: Optional[Fraction] = None
    after_mean: Optional[Fraction] = None
    before_median: Optional[Fraction] = None
    why: Optional[str] = None
    missing: tuple = ()

    @property
    def shown(self) -> Optional[int]:
        return None if self.value is None else period_check.half_up(self.value)


def lift(series: period_check.Series, anchor: date) -> Lift:
    """a = anchor：a、a+1、a+2 的均值 − a−7…a−1 里有数那几天的中位数。三天都要有数、前 7 天至少 MIN_BEFORE 天有数。"""
    after_days = [anchor + timedelta(days=i) for i in range(AFTER_DAYS)]
    before_days = [anchor - timedelta(days=i) for i in range(BEFORE_DAYS, 0, -1)]
    need, filled = after_days[-1], series.filled_to
    if filled is None or filled < need:
        return Lift(anchor=anchor, need=need, filled_to=filled, why=WAIT)
    after = [_numeric(series, d) for d in after_days]
    before = [(d, _numeric(series, d)) for d in before_days]
    have = [v for _, v in before if v is not None]
    missing = [d for d, v in zip(after_days, after) if v is None]
    if len(have) < MIN_BEFORE:
        missing += [d for d, v in before if v is None]
    if missing:
        return Lift(anchor=anchor, need=need, filled_to=filled, why=GAP, missing=tuple(sorted(missing)))
    after_mean, before_median = Fraction(sum(after), AFTER_DAYS), median(have)
    return Lift(anchor=anchor, need=need, filled_to=filled, value=after_mean - before_median,
                after_mean=after_mean, before_median=before_median)


def ranked(series: period_check.Series, start: Optional[date], end: Optional[date]) -> list:
    """本期里每一天的 lift（能算的那几天，分数精确）：start～end（哪头空着从搜索指数第一天 / 到填到那天），
    再截到搜索指数填到那天往前 AFTER_DAYS - 1 天（再往后的后 3 天还没填满）。"""
    return list(ranked_by_day(series, start, end).values())


def ranked_by_day(series: period_check.Series, start: Optional[date], end: Optional[date]) -> dict:
    """同 `ranked`，按日子：{起量日 a: lift}。一组的 a 不在这里面（比如本期发的帖期后才起量）就不排第几，
    不然会拿本期以外的一天去和本期那几天比，排出「7 天里第 8 高」。"""
    if series.filled_to is None:
        return {}
    last = series.filled_to - timedelta(days=AFTER_DAYS - 1)
    if end is not None:
        last = min(last, end)
    day = start if start is not None else series.first
    out: dict = {}
    while day <= last:
        value = lift(series, day).value
        if value is not None:
            out[day] = value
        day += timedelta(days=1)
    return out


def rank_of(value: Fraction, values: list) -> int:
    """第几高：比它高的有几天 + 1（一样高的并列，取靠前的）。"""
    return 1 + sum(1 for v in values if v > value)


# ---------- 一组、一个项目、整块 ----------


@dataclass
class Group:
    """一组爆帖：days 是这一组的起量日（排好的），posts 是这一组的爆帖（board.Post）。

    boosts = a−1…a+2 里的投流记录条数（投流记录不知道 = None），own_boosts 是其中记在这组爆帖那几行上的；
    products = 发布日在 a…a+2 的产品帖篇数（分不出产品帖 = None）；rank / ranked_days 见 `ranked`
    （能算的不到 MIN_RANK 天 rank 是 None）。"""

    days: tuple
    posts: list
    lift: Lift
    rank: Optional[int] = None
    ranked_days: Optional[int] = None
    outside: bool = False           # 有 lift，但起量日不在本期能排的日子里（期后才起量）：不排第几
    boosts: Optional[int] = None
    own_boosts: Optional[int] = None
    products: Optional[int] = None
    product_keys: frozenset = frozenset()
    # a～a+2 里搜索指数表还没贴的日子（排好的）：块②那条逐日的数里没有的那几天。「-」「<N」贴了就算贴了；
    # 同一天几行对不上（period_check 没算那一天）算没贴。监控面板「补贴哪几天的指数」那一句用（`paste_due`）。
    unpasted: tuple = ()

    @property
    def anchor(self) -> date:
        return self.days[0]

    @property
    def name(self) -> str:
        return group_label(self.days)

    @property
    def label(self) -> Optional[str]:
        """等数 > 分不开 > 没有（None，句尾那句「数在这」）。"""
        if self.lift.value is None:
            return LABEL_WAIT
        if self.boosts:
            return LABEL_MIXED
        return None


@dataclass
class Project:
    """块③里的一个项目（一张表）。start / end 是块④数帖子的那一段（北京时间，含头含尾；没设执行期 = 最近 30 天；
    哪头空着哪头是 None），own = 按执行期数的；filled_to 是块②那条搜索指数填到哪天。
    bursts = 本期爆帖篇数（帖子没读全 = None），no_surge = 其中没有起量时间的；boost_state 见 BOOSTS_*；
    products_union = 几组窗口里的产品帖合起来几篇（一篇只算一次；没分组、分不出产品帖 = None）。"""

    table_id: str
    label: str
    name: str
    mode: str = MODE_UNREAD
    own: bool = False
    start: Optional[date] = None
    end: Optional[date] = None
    filled_to: Optional[date] = None
    bursts: Optional[int] = None
    no_surge: int = 0
    groups: list = field(default_factory=list)
    boost_state: str = BOOSTS_UNKNOWN
    products_union: Optional[int] = None
    surge_column: str = ""
    sentence: str = ""


@dataclass
class Result:
    """整块：no_index = 块②一条搜索指数都没有（没接登记表、表还没读到、都没贴），整块只说一句 NO_INDEX。"""

    no_index: bool = False
    projects: list = field(default_factory=list)

    @property
    def grouped(self) -> bool:
        """至少一个项目分了组：整块给建议那一句。"""
        return any(p.groups for p in self.projects)


def _row_keys(snapshot: Any) -> dict:
    """{record_id: 帖子键}：这张表每一行是哪一篇（board.posts_of 合帖用的同一个键），对投流记录用。"""
    out: dict = {}
    rows = [*(getattr(snapshot, "report_rows", None) or ()), *(getattr(snapshot, "unmonitored_rows", None) or ())]
    for row in rows:
        key = row.post_key or ""
        if row.record_id and key and not key.startswith("row:"):
            out.setdefault(row.record_id, key)
    return out


def _boost_log(snapshot: Any) -> tuple:
    """(投流记录 BoostLog 或 None, BOOSTS_* 之一)：和块②那张卡一样，读表失败、没有那一份 = 不知道。"""
    log = getattr(snapshot, "boosts", None) if snapshot is not None else None
    if log is None or getattr(snapshot, "error", ""):
        return None, BOOSTS_UNKNOWN
    if log.columns_missing:
        return None, BOOSTS_NO_COLUMNS
    return log, BOOSTS_KNOWN


def _lacks_surge(snapshot: Any, column: str) -> bool:
    columns = getattr(snapshot, "columns", None) if snapshot is not None else None
    return columns is not None and column not in columns


def _group(days: tuple, posts: list, series: period_check.Series, lifts: dict, *, log: Any,
           keys: dict, products: Optional[list]) -> Group:
    a = days[0]
    group = Group(days=days, posts=posts, lift=lift(series, a),
                  unpasted=tuple(d for d in (a + timedelta(days=i) for i in range(AFTER_DAYS))
                                 if d not in series.days))
    if group.lift.value is not None:
        if a not in lifts:
            group.outside = True
        else:
            group.ranked_days = len(lifts)
            if len(lifts) >= MIN_RANK:
                group.rank = rank_of(group.lift.value, list(lifts.values()))
    if log is not None:
        found = log.between(a - timedelta(days=BOOST_BEFORE), a + timedelta(days=AFTER_DAYS - 1))
        own = {p.post_key for p in posts}
        group.boosts = len(found)
        group.own_boosts = sum(1 for r in found if keys.get(r.record_id) in own)
    if products is not None:
        last = a + timedelta(days=AFTER_DAYS - 1)
        hit = [p for p in products if p.publish_ms is not None and a <= beijing_day(p.publish_ms) <= last]
        group.products = len(hit)
        group.product_keys = frozenset(p.post_key for p in hit)
    return group


def _project(line: period_check.Line, dproject: Optional[directions.Project], snapshot: Any,
             settings: Settings) -> Project:
    name = dproject.name if dproject is not None else period_check.period_name(line.label)
    project = Project(table_id=line.table_id, label=line.label, name=name, filled_to=line.filled_to,
                      surge_column=settings.fields.surge_time)
    bursts = directions.hot_posts(dproject) if dproject is not None else None
    if bursts is None:
        project.mode = MODE_UNREAD
        project.sentence = sentence(project)
        return project
    project.own, project.start, project.end = dproject.own, dproject.start, dproject.end
    project.bursts = len(bursts)
    dated = [p for p in bursts if p.surge_ms is not None]
    project.no_surge = project.bursts - len(dated)
    if not bursts:
        project.mode = MODE_NO_BURSTS
    elif _lacks_surge(snapshot, project.surge_column):
        project.mode = MODE_NO_SURGE_COLUMN
    elif not dated:
        project.mode = MODE_NO_SURGE
    else:
        project.mode = MODE_GROUPED
        log, project.boost_state = _boost_log(snapshot)
        keys = _row_keys(snapshot) if log is not None else {}
        products = directions.product_posts(dproject)
        lifts = ranked_by_day(line.series, project.start, project.end)
        by_day: dict = {}
        for post in dated:
            by_day.setdefault(beijing_day(post.surge_ms), []).append(post)
        for days in group_days(by_day):
            posts = [p for d in days for p in by_day[d]]
            project.groups.append(_group(days, posts, line.series, lifts, log=log, keys=keys,
                                         products=products))
        if products is not None:
            project.products_union = len(frozenset().union(*(g.product_keys for g in project.groups)))
    project.sentence = sentence(project)
    return project


def build(this_period: Optional[period_check.Result], by_direction: Optional[directions.Result],
          overview: Any, settings: Optional[Settings] = None) -> Result:
    """块③整块要的东西。**纯函数：不读飞书、不看钟**（日子都从块②、块④那两份里来）。

    * this_period：块②那份 period_check.Result（None = 没接登记表）。摆哪几个项目、按什么顺序照它的 lines，
      只摆贴了品牌词合计的（`Line.series`）；一个都没有 = no_index。
    * by_direction：块④那份 directions.Result（panel 已经算好的同一份；None = 块④这一趟没算出来，各项目都说没读全）。
    * overview：面板缓存里那份 summary.Overview（投流记录、表里有哪些列、每一行是哪篇帖，只按属性读）。
    * settings：config.Settings（「起量时间」那一列叫什么）。"""
    settings = settings or Settings()
    lines = [line for line in (this_period.lines if this_period is not None else ()) if line.series is not None]
    if not lines:
        return Result(no_index=True)
    found = {p.table_id: p for p in by_direction.projects} if by_direction is not None else {}
    snapshots = {getattr(p, "table_id", ""): p for p in (getattr(overview, "projects", None) or ())}
    return Result(projects=[_project(line, found.get(line.table_id), snapshots.get(line.table_id), settings)
                            for line in lines])


def products_by_table(result: Optional[Result]) -> dict:
    """块④产品方向那张卡要的：{table_id: 几组窗口里的产品帖合起来几篇}，算不出来的项目不在里面。"""
    if result is None:
        return {}
    return {p.table_id: p.products_union for p in result.projects if p.products_union is not None}


def surges_by_table(result: Optional[Result]) -> dict:
    """块②图上的起量点要的（第 4 步 4c）：{table_id: [(组的起点 a, 组名, 这一组几篇爆帖)]}，就是这一块分好的组，
    不另分。没分组的项目不在里面；这一块没算出来（None）= {}。"""
    if result is None:
        return {}
    return {p.table_id: [(g.anchor, g.name, len(g.posts)) for g in p.groups]
            for p in result.projects if p.groups}


# 监控面板「补贴哪几天的指数」那一句：该补的那天（a+3）在今天以前这么多天以上（正好这么多天也算）的不再提。
PASTE_STALE_DAYS = 14


def paste_due(result: Optional[Result], today: date) -> list:
    """监控面板「搜索指数（每周一贴）」那一句要的（飞轮更新第 9 步）：[(项目代号, a, a+2, 该补的那天 a+3)]。
    起量组 a～a+2 里还有没贴的日子（`Group.unpasted`）才在里面；补上了就没有。同一个代号几张表（几期）共用一条
    搜索指数，同一个 (代号, a) 只出一次；按代号、a 排。a+3 比今天早 PASTE_STALE_DAYS 天以上的不要（早过了，
    不再催）。这一块没算出来（None）、块②没有搜索指数 = []。**纯函数，不看钟**：今天由调用方给（北京时间）。"""
    if result is None:
        return []
    found: set = set()
    for project in result.projects:
        code = period_check.project_code(project.label)
        for group in project.groups:
            if not group.unpasted:
                continue
            a = group.anchor
            due = a + timedelta(days=AFTER_DAYS)
            if (today - due).days >= PASTE_STALE_DAYS:
                continue
            found.add((code, a, a + timedelta(days=AFTER_DAYS - 1), due))
    return sorted(found)


def grouped_tables(result: Optional[Result]) -> set:
    """块③知道起量组有几组的表（飞轮更新第 7 步页头那句要的）：分了组的、本期 0 篇爆帖的。帖子没读全、表里没有
    「起量时间」、爆帖都没有起量时间的不在里面——这几种 `surges_by_table` 里也没有它，但不是 0 组，是不知道。
    这一块没算出来（None）= 空集。"""
    if result is None:
        return set()
    return {p.table_id for p in result.projects if p.mode in (MODE_GROUPED, MODE_NO_BURSTS)}


# ---------- 句子 ----------


def _token(group: Group) -> str:
    if group.label == LABEL_WAIT:
        return TOKEN_WAIT.format(label=group.name)
    if group.label == LABEL_MIXED:
        return TOKEN_MIXED.format(label=group.name, k=group.boosts)
    return TOKEN.format(label=group.name, lift=rising.signed(group.lift.shown))


def _boost_clause(project: Project) -> str:
    if project.boost_state == BOOSTS_NO_COLUMNS:
        return BOOST_NO_COLUMNS
    if project.boost_state == BOOSTS_UNKNOWN:
        return BOOST_UNKNOWN
    if all(not g.boosts for g in project.groups):
        return NO_BOOSTS.format(g=len(project.groups))
    return ""


def sentence(project: Project) -> str:
    """这个项目那一句（纯文本，页面转义）。模板见上面；句子里的每个数卡片上都有（`cards`）。"""
    mode, period = project.mode, project.name
    if mode == MODE_UNREAD:
        return UNREAD
    if mode == MODE_NO_BURSTS:
        return NO_BURSTS.format(period=period)
    if mode == MODE_NO_SURGE_COLUMN:
        return NO_SURGE_COLUMN.format(period=period, n=project.bursts, column=project.surge_column)
    if mode == MODE_NO_SURGE:
        return NO_SURGE.format(period=period, n=project.bursts)
    groups = project.groups
    text = HEAD.format(period=period, n=project.bursts, g=len(groups),
                       groups="，".join(_token(g) for g in groups))
    text += _boost_clause(project)
    if project.no_surge:
        text += UNGROUPED.format(k=project.no_surge)
    return text + (TAIL_WAIT if all(g.label == LABEL_WAIT for g in groups) else TAIL)


# ---------- 卡片 ----------


@dataclass(frozen=True)
class CardLine:
    """卡片上的一行：大字 + 小字（纯文本，页面转义）。"""

    main: str = ""
    small: str = ""


@dataclass(frozen=True)
class Card:
    title: str
    lines: tuple


def _shown(value: Optional[Fraction]) -> str:
    return str(period_check.half_up(value)) if value is not None else ""


def wait_text(group: Group) -> str:
    """等数那一组为什么等：还没填到 a+2「搜索指数填到 MM-DD，要填到 MM-DD 才有」；填到了、缺数「缺 k 天的数（…）」。"""
    lf, mmdd = group.lift, period_check.mmdd
    if lf.why == WAIT:
        if lf.filled_to is None:
            return WAIT_EMPTY.format(need=mmdd(lf.need))
        return WAIT_TEXT.format(filled=mmdd(lf.filled_to), need=mmdd(lf.need))
    days = "、".join(mmdd(d) for d in lf.missing[:SHOWN_GAPS])
    return GAP_TEXT.format(k=len(lf.missing), days=days + (AND_MORE if len(lf.missing) > SHOWN_GAPS else ""))


def rank_text(project: Project, group: Group) -> str:
    if group.outside:
        return OUTSIDE_RANK.format(period=project.name)
    if group.ranked_days is None:
        return ""
    if group.rank is None:
        return NO_RANK.format(period=project.name)
    return RANK.format(period=project.name, n=group.ranked_days, k=group.rank)


def _index_card(project: Project) -> Card:
    small = GROUPS_HOW + (" · " + UNGROUPED_SMALL.format(k=project.no_surge) if project.no_surge else "")
    lines = [CardLine(GROUPS_LINE.format(n=project.bursts, g=len(project.groups)), small)]
    for g in project.groups:
        if g.lift.value is None:
            lines.append(CardLine(INDEX_WAIT.format(label=g.name), wait_text(g)))
            continue
        lines.append(CardLine(INDEX_LINE.format(label=g.name, after=_shown(g.lift.after_mean),
                                                before=_shown(g.lift.before_median),
                                                lift=rising.signed(g.lift.shown)),
                              rank_text(project, g)))
    return Card(CARD_INDEX, tuple(lines))


def _products_card(project: Project) -> Card:
    if project.products_union is None:
        return Card(CARD_PRODUCTS, (CardLine(NO_KINDS),))
    return Card(CARD_PRODUCTS, tuple(CardLine(PRODUCT_LINE.format(label=g.name, k=g.products))
                                     for g in project.groups))


def _boosts_card(project: Project) -> Card:
    if project.boost_state == BOOSTS_NO_COLUMNS:
        return Card(CARD_BOOSTS, (CardLine(period_check.BOOST_NO_COLUMNS),))
    if project.boost_state == BOOSTS_UNKNOWN:
        return Card(CARD_BOOSTS, (CardLine(period_check.BOOST_UNKNOWN),))
    lines = []
    for g in project.groups:
        text = BOOST_LINE.format(label=g.name, k=g.boosts)
        if g.boosts:
            text += OWN.format(j=g.own_boosts)
        lines.append(CardLine(text))
    return Card(CARD_BOOSTS, tuple(lines))


def cards(project: Project) -> list:
    """卡片（纯文本，页面转义），分了组的才有三张：每组搜索指数、起量当天到第 2 天的产品帖、起量前 1 天到后 2 天的
    投流记录。句子里的每个数这里都有（测试按正则逐个核）。"""
    if not project.groups:
        return []
    return [_index_card(project), _products_card(project), _boosts_card(project)]


# ---------- /api/strategy 的 after_burst ----------


def _exact(value: Optional[Fraction]) -> Optional[str]:
    return period_check._ratio_text(value)


def _group_json(group: Group) -> dict:
    lf = group.lift
    return {"days": [d.isoformat() for d in group.days], "anchor": group.anchor.isoformat(),
            "lift": lf.shown, "after_mean": _exact(lf.after_mean), "before_median": _exact(lf.before_median),
            "rank": group.rank, "ranked_days": group.ranked_days, "label": group.label, "why": lf.why,
            "boosts": group.boosts, "own_boosts": group.own_boosts, "products": group.products}


def project_json(project: Project) -> dict:
    """一个项目一条：只有数和日子，不放帖子的字、record_id、链接、人名。"""
    return {"table_id": project.table_id, "label": project.label, "mode": project.mode,
            "bursts": project.bursts, "no_surge": project.no_surge,
            "groups": [_group_json(g) for g in project.groups], "products_union": project.products_union}


def as_json(result: Optional[Result]) -> list:
    """/api/strategy 的 `after_burst`：一个项目一条（块②的顺序）；块②一条搜索指数都没有 = []。"""
    if result is None:
        return []
    return [project_json(project) for project in result.projects]
