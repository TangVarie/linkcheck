"""策略面板块①「近 3 天有没有冒头的帖？」（2026-12 策略面板改版第 2 步 2c）。

**纯函数：不读飞书、不写任何东西、不看钟**（此刻由调用方给）。块①回答「近 3 天有没有冒头的帖，要不要追」：
这件事动钱、窗口只有 1～2 天，所以排在所有块的最前面。**判断词只从固定词表里取**（`WORDS`：在冒头 / 快到线 /
没有冒头），建议一律「策略定：……」（`SUGGESTION`），不写「会爆」「该投」，不用因果词（`period_check.CAUSAL`）。
句子、卡片都是这里拼好的纯文本，页面（rising_view）只排版、转义。

数从哪来，一样都不另数、不另读飞书：

* 帖子 = 策略面板已经算好的清单② `board.new_posts`（strategy.NewRow：勾了巡查、发布不满 NEW_POST_HOURS 小时，
  小红书、抖音都算）。在冒头 = `REASON_SURGE in row.reasons`（表里有「起量时间」）；快到线 = `REASON_NEAR in
  row.reasons` 且不在冒头（还没爆、离这张表的爆贴线差 1～NEAR_LINE-1 条）。**判法和清单②、页首「今天要你定的」
  那一句是同一个**（`is_rising` / `is_near`），不另定口径。
* 「近 3 天」= NEW_POST_HOURS // 24（`window_days`），字从常量拼，不写死。
* 「这个方向这一期已出几篇爆」= 块④那份 directions.Result 里这个项目、这个方向的 Tally（本期、按此刻档位、
  一篇填了几个方向各算一次）。panel 把块④已经算好的那一份传进来，这里不再算一遍；块④算不出来（None）时那半句
  不说，卡片上写一句。块④这个项目数不全（不是摆数的那两种）时也不说。
* 摆哪几个项目：和块②、块④同一批——策略页项目条上的项目、项目条的顺序；同一个代号下一张表已经开始了的老表不单独摆
  （`period_check.superseded`，执行期用块④那一份；没给 = 都摆，和块④执行期没读到时一样）。

这个项目属于哪种见 `_mode`（第一条满足的生效）。

**投流记录**（第 4 步 4a 加）：读表时挂在项目快照上的那一份（`boosts.BoostLog`，项目条那一行 `ProjectLine.boosts` 原样
带过来，不另读飞书）。句子后面每个项目都接半句（`boost_half`：「本项目最近一次投流记录：MM-DD。」/「本项目表里没有投流
记录。」/「本项目表里没有投流列。」），没读全那一种不接，不知道（None）也不接；只说表里记没记，不写「没投」。卡片多一张
「投流记录」（`_boost_card`），跟着原来的卡片一起出（有在冒头或快到线的才出，不新加出卡的条件），放在最后。

**本 PR 不做**：清单②折进块①当明细（收尾那一步）——2c 只在块①最后放了一个跳到清单②的链接；PR-5a 把清单②收进块①
下面一个折叠（页面层，`panel_view.strategy_page`），那一行链接随之拿掉。

只 import strategy、directions、period_check、boosts、config（tests/test_rising.py 按语法树查）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from . import boosts, directions, period_check, strategy
from .config import Settings

# 判断词：只有这三个（句子里的判断只从这里取）。
WORD_RISING = "在冒头"
WORD_NEAR = "快到线"
WORD_NONE = "没有冒头"
WORDS = (WORD_RISING, WORD_NEAR, WORD_NONE)

# 这个项目属于哪种（`_mode`，第一条满足的生效）。
MODE_UNREAD = "unread"                      # 1 这个项目这一趟没读全
MODE_NO_NEW = "no_new"                      # 2 近 3 天 0 篇新帖
MODE_STALE = "stale"                        # 3 近 3 天新帖全部评论刷新失败或有效观测已过期
MODE_RISING = "rising"                      # 4 有效子集里有在冒头的
MODE_NO_SURGE_COLUMN = "no_surge_column"    # 5 表里没有「起量时间」这一列：在冒头判不出
MODE_NEAR = "near"                          # 6 有效子集里没有在冒头的，有快到线的
MODE_NONE = "none"                          # 7 其余

# 句子（`sentence`）。{days} = 近几天（window_days），{line} = strategy.NEAR_LINE，{column} = 「起量时间」那一列的名字。
UNREAD = "这一趟没读全，答不了。"
NO_NEW = "近 {days} 天没有新帖。"
# {who} = 那一篇的素人编号：「复制小结」发到群里，执行看编号才知道是哪篇（12-13 交接前加）。
ONE = "近 {days} 天 1 篇在冒头：{who}（{direction}），{what}。"
ONE_NO_COLUMN = "近 {days} 天 1 篇在冒头：{who}，{what}。"
SEVERAL = "近 {days} 天 {s} 篇在冒头，评论最多的是 {who}（{direction}那篇）：{what}。"
SEVERAL_NO_COLUMN = "近 {days} 天 {s} 篇在冒头，评论最多的是 {who}：{what}。"
# 编号空着：「没填素人编号」不当成名字塞进「是 ___」里（读成「评论最多的是 没填素人编号」不通），
# 和方向一起放进括号（12-13 夜改）。
ONE_BLANK = "近 {days} 天 1 篇在冒头（{blank}，{direction}），{what}。"
ONE_BLANK_NO_COLUMN = "近 {days} 天 1 篇在冒头（{blank}），{what}。"
SEVERAL_BLANK = "近 {days} 天 {s} 篇在冒头，评论最多的那篇（{blank}，{direction}）：{what}。"
SEVERAL_BLANK_NO_COLUMN = "近 {days} 天 {s} 篇在冒头，评论最多的那篇（{blank}）：{what}。"
STALE_FAILED = "近 {days} 天 {n} 篇新帖，评论刷新失败，暂不能判断有没有冒头或快到线的帖。"
STALE_UNUPDATED = "近 {days} 天 {n} 篇新帖，评论数据未更新，暂不能判断有没有冒头或快到线的帖。"
NEAR_TAIL = "另 {m} 篇快到线。"
NO_SURGE_COLUMN = "近 {days} 天 {n} 篇新帖；这张表没有「{column}」这一列，在冒头判不出。"
NEAR_AFTER = "{m} 篇快到线（离爆贴线不到 {line} 条）。"
ONLY_NEAR = "近 {days} 天 {n} 篇新帖，没有在冒头的；{m} 篇快到线（离爆贴线不到 {line} 条）。"
NOTHING = "近 {days} 天 {n} 篇新帖，没有冒头的。"
PARTIAL_NOTHING = "近 {days} 天 {n} 篇新帖，已有效观测的帖里没有冒头的。"
# 在冒头那一篇（`_what`）：方向、第几天、评论数、比上次。
DAY = "第 {d} 天"
DAYS = "第 {lo}～{hi} 天"
COMMENTS = "{c} 条评论"
DELTA = "（比上次 {x}）"
NO_COUNT = "评论数还没有"
BLANK = "方向空着"
# 这个方向这一期（块④的 Tally）。{period} 是块④的本期名（period_check.period_name：「第二期」「本期」）。
DIR_HOT = "这个方向{period}已出 {h} 篇爆（共 {n} 篇）。"
DIR_COLD = "这个方向{period} {n} 篇，还没有爆。"
DIR_SEVERAL = "它填了 {k} 个方向，各方向{period}的数见下面。"
# 判不全就说出来（接在句子后面，灰字），不说「没有」的结论。
NO_COUNT_YET = "{n} 篇新帖还没有评论数"
STALE = "数是旧的"
RETAINED_CAVEAT = "这一趟没读全，以下为上一份完整快照的数据，暂不能按最新全量下判断"
# 有在冒头或快到线的才出这一句（策略面板改版定的原话）。
SUGGESTION = ("策略定：投不投（投了请执行在表里填投流平台、开投时间、投流结果）；"
              "要搜索就同步发产品帖或投聚光搜索（花钱）。")

# 卡片（`cards`）。
CARD_RISING = "在冒头的帖（近 {days} 天 {n} 篇新帖里 {s} 篇）"
CARD_DIRECTION = "这个方向{period}"
CARD_DIRECTIONS = "这几个方向{period}"
CARD_NEAR = "快到线的帖（近 {days} 天 {n} 篇新帖里 {m} 篇，离爆贴线不到 {line} 条）"
DIRECTIONS_FAILED = "各方向{period}的数这一趟没算出来"
DIRECTION_LINE = "「{name}」{period} {n} 篇 {h} 爆"
SEVERAL_DIRECTIONS = "（{k} 个方向）"
NO_PERSONA = "（没填素人编号）"
# 句子里编号空着时（*_BLANK 的 {blank}）：和卡片同一个说法，不带括号（句子自己给它套括号）。
WHO_BLANK = NO_PERSONA.strip("（）")
CARD_DELTA = "比上次 {x}"
SURGE_AT = "起量 {at}（北京时间）"
ON_LINE = "已到线"
TO_LINE = "离爆贴线差 {g} 条"
NEAR_GAP = "差 {g} 条"
# 快到线那张卡最多列几篇，多的写「另 k 篇见明细」（明细 = 清单②）。
NEAR_SHOWN = 5
NEAR_MORE = "另 {k} 篇见明细"
# 高曝光低评论（2026-12-15 加）：近 3 天有效新帖里既不在冒头也不在快到线、曝光读数到线的帖。
HIGH_EXPOSURE_MIN = 1000
HIGH_EXPOSURE_SHOWN = 5
CARD_HIGH_EXPOSURE = "高曝光低评论（近 {days} 天曝光 ≥ {min}、评论未到快到线）"
HIGH_EXPOSURE_LINE = "曝光 {n}"
HIGH_EXPOSURE_MORE = "另 {k} 篇见明细"
# 投流记录（第 4 步 4a）。句子后面那半句（`boost_half`）：只说表里有没有记，不说投没投。{day} 是 MM-DD。
BOOST_LAST = "本项目最近一次投流记录：{day}。"
BOOST_NONE = "本项目表里没有投流记录。"
BOOST_NO_COLUMNS = "本项目表里没有投流列。"
# 投流记录卡（`_boost_card`）：第一行近 30 天几次、最近一次哪天、其中「没投上」几次；最近 boosts.SHOWN 条一条一行
# （日子 · 哪一列 · 平台 · 结果，带「表里这一行」）；认不出的格子数一句灰字。
CARD_BOOST = "投流记录"
BOOST_COUNT = "近 {days} 天 {n} 次"
BOOST_LAST_DAY = "最近一次 {day}"
BOOST_NOT_PLACED = "其中「{word}」{k} 次"
BOOST_EMPTY = "表里没有投流记录"
BOOST_COLUMNS_GONE = "表里没有投流列"
BOOST_UNREADABLE = "另 {n} 格写了字但认不出日子"
# 这一句以前每张投流记录卡末尾各说一遍（项目多就是一屏好几遍）；12-13 交接前起只在块①标题下面那段说一次
# （rising_view.SUB 接在末尾）。「投了请填…」那半句建议里已经有（SUGGESTION），不再重复。
BOOST_NOTE = "表里的投流记录不等于实际投没投。"
# 负数用真减号（U+2212），正数和 0 带「+」。
MINUS = "−"


def window_days() -> int:
    """「近 N 天」的 N：清单②的窗口（NEW_POST_HOURS）按整天数。每次现算，常量改了字跟着变。"""
    return strategy.NEW_POST_HOURS // 24


def is_rising(row: strategy.NewRow) -> bool:
    """在冒头 = 清单②「为什么在这」里有「起量」（表里有起量时间）。和页首那一句同一个判法。"""
    return strategy.REASON_SURGE in row.reasons


def is_near(row: strategy.NewRow) -> bool:
    """快到线 = 「为什么在这」里有「离线不到 N 条」、又不在冒头（一篇两样都有只算在冒头里，和页首那一句一样）。"""
    return strategy.REASON_NEAR in row.reasons and not is_rising(row)


def signed(value: int) -> str:
    """增量的写法：+30、+0、−3（真减号）。"""
    return f"{MINUS}{-value}" if value < 0 else f"+{value}"


def _order(row: strategy.NewRow) -> tuple:
    # 评论数多的在前（没有评论数的排最后），一样多的起量时间近的在前，再按 record_id。
    return (row.comment_count is None, -(row.comment_count or 0), -(row.surge_ms or 0), row.record_id)


def values_of(row: strategy.NewRow) -> list:
    """这一篇填的方向（飞书里的顺序，同一个值只算一次）；表里没有这一列 = []。"""
    return list(dict.fromkeys(row.directions)) if row.direction_known else []


def direction_text(row: strategy.NewRow) -> str:
    """句子里的 {方向}：一个「「A」」，几个「「A」「B」」，空着「方向空着」；表里没有这一列 = 空串（不说方向）。"""
    if not row.direction_known:
        return ""
    values = values_of(row)
    return "".join(f"「{v}」" for v in values) if values else BLANK


def day_text(row: strategy.NewRow, now_ms: int) -> str:
    """第几天（strategy.NewRow.age_span）：两头一样「第 d 天」，不一样「第 lo～hi 天」；算不出 = 空串。"""
    span = row.age_span(now_ms)
    if span is None:
        return ""
    low, high = span
    return DAY.format(d=low) if low == high else DAYS.format(lo=low, hi=high)


def _what(row: strategy.NewRow, now_ms: int) -> str:
    """冒号后面那一截（不带方向）：「第 2 天 85 条评论（比上次 +30）」「第 2 天，评论数还没有」。"""
    day = day_text(row, now_ms)
    if row.comment_count is None:
        return f"{day}，{NO_COUNT}" if day else NO_COUNT
    count = COMMENTS.format(c=row.comment_count)
    if row.delta is not None:
        count += DELTA.format(x=signed(row.delta))
    return f"{day} {count}" if day else count


@dataclass(frozen=True)
class DirectionCount:
    """卡片「这个方向这一期」的一行：块④里这个项目、这个方向的数（本期篇数、其中爆）。"""

    name: str
    posts: int
    hot: int


@dataclass
class ProjectRising:
    """块①里的一个项目（一张表）。

    rising / near 是清单②里这个项目在冒头、快到线的帖（strategy.NewRow，按 `_order` 排）；new_count 是近 3 天的
    新帖篇数。direction_cards = 在冒头的帖填的方向在块④里的数（卡片「这个方向这一期」）；directions_failed =
    块④这一趟没算出来，那张卡只写一句。period 是块④的本期名（没有块④那一份时照 period_check.period_name 起）。"""

    label: str
    table_id: str
    mode: str = MODE_NO_NEW
    sentence: str = ""
    rising: list = field(default_factory=list)
    near: list = field(default_factory=list)
    high_exposure: list = field(default_factory=list)
    new_count: int = 0
    direction_cards: list = field(default_factory=list)
    directions_failed: bool = False
    caveats: list = field(default_factory=list)
    suggestion: str = ""
    period: str = ""
    # 这个项目的投流记录（boosts.BoostLog；项目条那一行带过来的）。没读全的那一种、不知道的 = None（不接半句、不出卡）。
    # table_url 是这张表的链接（项目条那一行的），投流记录卡上「表里这一行」照清单②的拼法（strategy._record_url）拼。
    boosts: Any = None
    table_url: str = ""
    excluded_count: int = 0
    has_failed_refresh: bool = False


@dataclass
class Result:
    """整块：一个项目一条（项目条的顺序）。now_ms = 流量看板那份缓存的时刻（第几天按它算）。"""

    now_ms: int
    projects: list = field(default_factory=list)


def _mode(project: ProjectRising, rows: list, valid_rows: list, settings: Settings, error: str) -> str:
    """第一条满足的生效：没读全 → 1 近 3 天 0 篇 → 2 全部刷新失败或观测过期 → 3 有效子集有在冒头的 → 4
    表里没有「起量时间」（有一篇就算）→ 5 只有快到线的 → 6 其余 → 7。"""
    if error:
        return MODE_UNREAD
    if not rows:
        return MODE_NO_NEW
    if not valid_rows:
        return MODE_STALE
    if project.rising:
        return MODE_RISING
    if any(settings.fields.surge_time in r.missing for r in valid_rows):
        return MODE_NO_SURGE_COLUMN
    if project.near:
        return MODE_NEAR
    return MODE_NONE


def _tallies(dproject: Optional[directions.Project]) -> dict:
    """块④这个项目每个方向的 Tally（{方向值: Tally}）；块④没这个项目、或数不全（不是摆数的那两种）= {}。"""
    if dproject is None or dproject.mode not in directions.COUNTED:
        return {}
    return {t.name: t for t in dproject.tallies}


def _this_direction(row: strategy.NewRow, tallies: dict, period: str) -> str:
    """{这个方向这一期}：只填了一个方向、块④有它的数 →「这个方向本期已出 h 篇爆（共 n 篇）。」（h = 0 时「…n 篇，
    还没有爆。」）；填了几个、块④至少有一个的数 →「它填了 k 个方向，各方向本期的数见下面。」；别的不说。"""
    values = values_of(row)
    if not values or not tallies:
        return ""
    if len(values) == 1:
        t = tallies.get(values[0])
        if t is None:
            return ""
        return DIR_HOT.format(period=period, h=t.hot, n=t.posts) if t.hot else DIR_COLD.format(
            period=period, n=t.posts)
    if not any(v in tallies for v in values):
        return ""
    return DIR_SEVERAL.format(k=len(values), period=period)


def _rising_sentence(project: ProjectRising, tallies: dict, now_ms: int) -> str:
    days, top, s = window_days(), project.rising[0], len(project.rising)
    what, direction, who = _what(top, now_ms), direction_text(top), top.persona
    if who:
        one, one_bare, several, several_bare = ONE, ONE_NO_COLUMN, SEVERAL, SEVERAL_NO_COLUMN
    else:
        one, one_bare = ONE_BLANK, ONE_BLANK_NO_COLUMN
        several, several_bare = SEVERAL_BLANK, SEVERAL_BLANK_NO_COLUMN
    fill = dict(days=days, s=s, who=who, blank=WHO_BLANK, direction=direction, what=what)
    if s == 1:
        text = (one if direction else one_bare).format(**fill)
    else:
        text = (several if direction else several_bare).format(**fill)
    text += _this_direction(top, tallies, project.period)
    return text + (NEAR_TAIL.format(m=len(project.near)) if project.near else "")


def sentence(project: ProjectRising, tallies: dict, now_ms: int, settings: Settings) -> str:
    """这个项目那一句（纯文本，页面转义）。模板见上面；句子里的每个数卡片上都有（`cards`）。"""
    days, mode = window_days(), project.mode
    n, m, line = project.new_count, len(project.near), strategy.NEAR_LINE
    if mode == MODE_UNREAD:
        return UNREAD
    if mode == MODE_NO_NEW:
        return NO_NEW.format(days=days)
    if mode == MODE_STALE:
        tpl = STALE_FAILED if project.has_failed_refresh else STALE_UNUPDATED
        return tpl.format(days=days, n=n)
    if mode == MODE_RISING:
        return _rising_sentence(project, tallies, now_ms)
    if mode == MODE_NO_SURGE_COLUMN:
        text = NO_SURGE_COLUMN.format(days=days, n=n, column=settings.fields.surge_time)
        return text + (NEAR_AFTER.format(m=m, line=line) if m else "")
    if mode == MODE_NEAR:
        return ONLY_NEAR.format(days=days, n=n, m=m, line=line)
    if project.excluded_count:
        return PARTIAL_NOTHING.format(days=days, n=n)
    return NOTHING.format(days=days, n=n)


def _direction_cards(project: ProjectRising, tallies: dict) -> list:
    """在冒头的帖填的每个方向（按帖的顺序、同一个方向只算一次），块④有数的各一行。"""
    seen = dict.fromkeys(v for row in project.rising for v in values_of(row))
    return [DirectionCount(name=v, posts=tallies[v].posts, hot=tallies[v].hot) for v in seen if v in tallies]


def _caveats(line: strategy.ProjectLine, valid_rows: list, excluded: list,
             project: ProjectRising, now_ms: int) -> list:
    """判不全的：还没有评论数的新帖（快到线判不出；已经在冒头的不算）、评论刷新失败或观测过期被排除的帖、
    保留上一份完整快照、数是旧的。缺「起量时间」那一列第 5 种的句子里已经说了，不重复。"""
    out = []
    nocount = sum(1 for r in valid_rows if r.to_line is None and not is_rising(r))
    if nocount:
        out.append(NO_COUNT_YET.format(n=nocount))
    if excluded:
        if not valid_rows:
            out.append(strategy.describe_excluded_posts(excluded, now_ms, full_batch=True))
        else:
            note = strategy.describe_excluded_posts(excluded, now_ms, full_batch=False)
            tail = "未计入结论" if (project.rising or project.near) else "暂不能对整批下结论"
            out.append(f"另 {note}，{tail}")
    if getattr(line, "retained_snapshot", False):
        out.append(RETAINED_CAVEAT)
    overdue_new = sum(1 for r in excluded if r.overdue)
    if line.overdue_rows and line.overdue_rows > overdue_new:
        out.append(STALE)
    return out


def _project(line: strategy.ProjectLine, rows: list, settings: Settings,
             dproject: Optional[directions.Project], failed: bool, now_ms: int) -> ProjectRising:
    project = ProjectRising(label=line.label, table_id=line.table_id, table_url=line.table_url,
                            period=dproject.name if dproject is not None else period_check.period_name(line.label))
    valid_rows, excluded = strategy.partition_new_posts(rows)
    if not line.error:
        project.new_count = len(rows)
        project.excluded_count = len(excluded)
        project.has_failed_refresh = any(
            r.count_status in (strategy.COUNT_FAILED, strategy.COUNT_UNKNOWN) for r in excluded
        )
        project.rising = sorted((r for r in valid_rows if is_rising(r)), key=_order)
        project.near = sorted((r for r in valid_rows if is_near(r)), key=_order)
        project.high_exposure = sorted(
            (r for r in valid_rows if not is_rising(r) and not is_near(r)
             and r.exposure is not None and r.exposure >= HIGH_EXPOSURE_MIN),
            key=lambda r: (-(r.exposure or 0), -(r.comment_count or 0), r.record_id))
    project.mode = _mode(project, rows, valid_rows, settings, line.error)
    tallies = _tallies(dproject)
    if project.mode == MODE_RISING:
        project.direction_cards = _direction_cards(project, tallies)
        project.directions_failed = failed and any(values_of(r) for r in project.rising)
    if project.mode != MODE_UNREAD:
        project.caveats = _caveats(line, valid_rows, excluded, project, now_ms)
        project.boosts = line.boosts
    project.sentence = sentence(project, tallies, now_ms, settings) + boost_half(project.boosts)
    project.suggestion = SUGGESTION if project.rising or project.near else ""
    return project


def boost_half(log: Any) -> str:
    """句子后面接的那半句（投流记录）：有记录「本项目最近一次投流记录：MM-DD。」；有列、一条都没有「本项目表里没有
    投流记录。」；三列都没有「本项目表里没有投流列。」；不知道（None）= 空串。"""
    if log is None:
        return ""
    if log.columns_missing:
        return BOOST_NO_COLUMNS
    last = log.last_day
    return BOOST_LAST.format(day=boosts.mmdd(last)) if last is not None else BOOST_NONE


def build(board: Optional[strategy.Board], settings: Optional[Settings],
          by_direction: Optional[directions.Result], *, now_ms: int,
          periods: Optional[dict] = None) -> Result:
    """块①整块要的东西。**纯函数：不读飞书、不看钟**（此刻由 now_ms 给，就是 board.as_of_ms）。

    * board：策略面板那份 strategy.Board（清单②的 new_posts、项目条）。
    * settings：config.Settings（「起量时间」那一列叫什么）。
    * by_direction：块④那份 directions.Result（panel 已经算好的同一份）；None = 块④这一趟没算出来。
    * periods：块④用的那一份执行期 {table_id: board.Period}（判同一个代号的老表要不要单独摆）；None = 都摆。"""
    settings = settings or Settings()
    result = Result(now_ms=now_ms)
    if board is None:
        return result
    periods = periods or {}
    today = period_check.beijing_today(now_ms)
    everyone = period_check.pairs([*board.projects, *board.others, *board.quiet_lines])
    found = {p.table_id: p for p in by_direction.projects} if by_direction is not None else {}
    rows_of: dict = {}
    for row in board.new_posts:
        rows_of.setdefault(row.table_id, []).append(row)
    for line in board.projects:
        if period_check.superseded(line.table_id, line.label, periods, everyone, today):
            continue
        result.projects.append(_project(line, rows_of.get(line.table_id, []), settings,
                                        found.get(line.table_id), by_direction is None, now_ms))
    return result


# ---------- 卡片 ----------


@dataclass(frozen=True)
class CardLine:
    """卡片上的一行：大字 + 小字（纯文本，页面转义）；record_url / post_url 是「表里这一行」「打开」两个链接
    （原样给，页面只放行 http(s)，和清单②同一个判法）。"""

    main: str = ""
    small: str = ""
    record_url: str = ""
    post_url: str = ""


@dataclass(frozen=True)
class Card:
    title: str
    lines: tuple


def _beijing(ms: int) -> str:
    return period_check.beijing_now(ms).strftime("%m-%d %H:%M")


def _line_text(row: strategy.NewRow) -> str:
    """卡片上的方向那一截：几个方向的后面写几个；空着「方向空着」；表里没有这一列 = 空串。"""
    text = direction_text(row)
    values = values_of(row)
    return text + (SEVERAL_DIRECTIONS.format(k=len(values)) if len(values) > 1 else "")


def _rising_line(row: strategy.NewRow, now_ms: int) -> CardLine:
    """在冒头的一篇：素人编号 · 方向 · 第几天 · 评论数 · 比上次；小字起量时间、离爆贴线差几条。"""
    count = COMMENTS.format(c=row.comment_count) if row.comment_count is not None else NO_COUNT
    delta = CARD_DELTA.format(x=signed(row.delta)) if row.delta is not None else ""
    main = " · ".join(x for x in (row.persona or NO_PERSONA, _line_text(row), day_text(row, now_ms),
                                  count, delta) if x)
    gap = row.to_line
    small = " · ".join(x for x in (
        SURGE_AT.format(at=_beijing(row.surge_ms)) if row.surge_ms is not None else "",
        "" if gap is None else (ON_LINE if gap == 0 else TO_LINE.format(g=gap))) if x)
    return CardLine(main, small, row.record_url, row.post_url)


def _near_line(row: strategy.NewRow) -> CardLine:
    """快到线的一篇：素人编号 · 评论数 · 差几条 · 方向。"""
    count = COMMENTS.format(c=row.comment_count) if row.comment_count is not None else NO_COUNT
    gap = NEAR_GAP.format(g=row.to_line) if row.to_line is not None else ""
    return CardLine(" · ".join(x for x in (row.persona or NO_PERSONA, count, gap, _line_text(row)) if x))


def _high_exposure_line(row: strategy.NewRow, now_ms: int) -> CardLine:
    """高曝光低评论的一篇：素人编号 · 曝光 N · c 条评论 · 第 d 天 · 方向。"""
    count = COMMENTS.format(c=row.comment_count) if row.comment_count is not None else NO_COUNT
    exposure = HIGH_EXPOSURE_LINE.format(n=int(round(row.exposure or 0)))
    return CardLine(" · ".join(x for x in (row.persona or NO_PERSONA, exposure, count,
                                            day_text(row, now_ms), _line_text(row)) if x),
                    "", row.record_url, row.post_url)


def cards(project: ProjectRising, now_ms: int) -> list:
    """卡片（纯文本，页面转义），有在冒头或快到线的才有：① 在冒头的帖（全列）；② 这个方向这一期（块④的数；
    块④没算出来写一句；都没有就不出）；③ 快到线的帖（最多列 NEAR_SHOWN 篇，多的写「另 k 篇见明细」）；④ 投流记录
    （跟着前面几张一起出，不知道的不出）。句子里的每个数这里都有（测试按正则逐个核）。"""
    days, n = window_days(), project.new_count
    out = []
    if project.rising:
        out.append(Card(CARD_RISING.format(days=days, n=n, s=len(project.rising)),
                        tuple(_rising_line(r, now_ms) for r in project.rising)))
    if project.direction_cards:
        title = CARD_DIRECTION if len(project.direction_cards) == 1 else CARD_DIRECTIONS
        out.append(Card(title.format(period=project.period), tuple(
            CardLine(DIRECTION_LINE.format(name=d.name, period=project.period, n=d.posts, h=d.hot))
            for d in project.direction_cards)))
    elif project.directions_failed:
        out.append(Card(CARD_DIRECTION.format(period=project.period),
                        (CardLine(DIRECTIONS_FAILED.format(period=project.period)),)))
    if project.near:
        lines = [_near_line(r) for r in project.near[:NEAR_SHOWN]]
        more = len(project.near) - NEAR_SHOWN
        if more > 0:
            lines.append(CardLine(small=NEAR_MORE.format(k=more)))
        out.append(Card(CARD_NEAR.format(days=days, n=n, m=len(project.near), line=strategy.NEAR_LINE),
                        tuple(lines)))
    if project.high_exposure:
        lines = [_high_exposure_line(r, now_ms) for r in project.high_exposure[:HIGH_EXPOSURE_SHOWN]]
        more = len(project.high_exposure) - HIGH_EXPOSURE_SHOWN
        if more > 0:
            lines.append(CardLine(small=HIGH_EXPOSURE_MORE.format(k=more)))
        out.append(Card(CARD_HIGH_EXPOSURE.format(days=days, min=HIGH_EXPOSURE_MIN), tuple(lines)))
    if out and project.boosts is not None:
        out.append(_boost_card(project))
    return out


def _boost_card(project: ProjectRising) -> Card:
    """投流记录卡：近 30 天几次 · 最近一次哪天 · 其中「没投上」几次；最近几条一条一行（日子 · 哪一列 · 平台 · 结果，
    「表里这一行」链到飞书那一行，拼法和清单②一样）；认不出的格子数（灰字）。「不等于实际投没投」那句不在卡上，
    在块①标题下面说一次（BOOST_NOTE）。"""
    log = project.boosts
    if log.columns_missing:
        lines = [CardLine(BOOST_COLUMNS_GONE)]
    else:
        head = [BOOST_COUNT.format(days=boosts.RECENT_DAYS, n=log.count_30d)]
        last = log.last_day
        if last is None:
            head.append(BOOST_EMPTY)
        else:
            head.append(BOOST_LAST_DAY.format(day=boosts.mmdd(last)))
            head.append(BOOST_NOT_PLACED.format(word=boosts.NOT_PLACED, k=log.not_placed_30d))
        lines = [CardLine(" · ".join(head))]
        for record in log.latest():
            main = " · ".join(x for x in (boosts.mmdd(record.day), record.source, record.platform, record.result) if x)
            url = strategy._record_url(project, record.record_id) if record.record_id else ""
            lines.append(CardLine(main, record_url=url))
        if log.unreadable:
            lines.append(CardLine(small=BOOST_UNREADABLE.format(n=log.unreadable)))
    return Card(CARD_BOOST, tuple(lines))


# ---------- /api/strategy 的 rising ----------

# 在冒头的帖在 JSON 里给哪几样：都是清单② JSON（strategy._new_row_json）里本来就有的键、同样的值，不多给。
POST_KEYS = ("record_id", "record_url", "persona", "platform", "post_url", "age_days", "age_days_max",
             "comment_count", "previous_count", "delta", "surge_ms", "to_line", "hot_line", "directions")


def project_json(project: ProjectRising, now_ms: int) -> dict:
    """一个项目一条。posts 是在冒头的帖（`_order` 的顺序），每篇是清单② JSON 那一条的一部分。"""
    posts = []
    for row in project.rising:
        full = strategy._new_row_json(row, now_ms)
        posts.append({key: full[key] for key in POST_KEYS})
    return {"project": project.label, "table_id": project.table_id, "mode": project.mode,
            "sentence": project.sentence, "rising_count": len(project.rising),
            "near_count": len(project.near), "new_count": project.new_count,
            "high_exposure_count": len(project.high_exposure),
            "caveats": list(project.caveats), "posts": posts, "boosts": boosts.as_json(project.boosts)}


def as_json(result: Optional[Result]) -> list:
    """/api/strategy 的 `rising`：一个项目一条（项目条的顺序）。"""
    if result is None:
        return []
    return [project_json(project, result.now_ms) for project in result.projects]
