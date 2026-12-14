"""策略面板块④「各方向这一期怎么样？」（2026-12 策略面板改版第 2 步 2b）。

**纯函数：不读飞书、不写任何东西、不看钟**（此刻由调用方给）。**系统给数、策略判**：每个方向这一期发了多少、
爆了多少、风控·失效多少。句子只摆数，没有判断词，不用因果词（`period_check.CAUSAL`）；建议固定一句
（`SUGGESTION`），不自动说「减量」「继续」。句子、卡片、明细都是这里拼好的纯文本，页面（directions_view）
只排版、转义。

数从哪来，一样都不另数：

* 本期 = 流量看板存着的这张表的执行期（`periods`，和块②「这一期做出来没有」、「自己查（数据大库）」同一份，
  后台读表那一趟顺手读的）；没设的看最近 30 天（`board.DEFAULT_DAYS`）。
* 帖子 = `board.build(…, BoardQuery(per_project=True, tables=…), periods=…)` 那一列的 posts：和流量看板这一期
  那一格同一批（没填执行期的是看板选「最近 30 天」那一格：看板默认把它们摆成已结束、不限时间，这里不跟），一篇只算一次（同一篇的几行在 board.posts_of 里已经合成一篇）。爆 = 爆贴或大爆，按此刻档位
  （`Post.hot or Post.super_hot`）；风控·失效 = 风控中或失效类（`Post.risk or Post.dead`，一篇只算一次）。
* 上期 = 同一个项目代号的上一张表（`period_check.previous_table`：执行期两头都填了、结束早于本期开始、
  结束最晚的那张），按它自己的执行期数，同一次 board.build 里一起数；没有就不比。本期没设开始日期的也不比
  （不知道「上一张」从哪天往前找）。
* 摆哪几个项目：策略页项目条上的项目；同一个代号下一张表已经开始了的老表不单独摆（`period_check.superseded`，
  和块②一样）。

方向怎么分（`kind_of`）：开头是「流量」= 流量，开头是「产品」= 产品，其余不分类。**方向名原样显示，不拆前缀、
不归并**（一格怎么读成几个值见 summary.read_directions）。一篇填了几个方向，每个方向各算一次（加起来会比总
篇数多）；流量 / 产品 / 总数按篇数，一篇只算一次。这个项目这一期属于哪种见 `_mode`（第一条满足的生效）。

只 import board、config、period_check（tests/test_directions.py 按语法树查）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from fractions import Fraction
from typing import Any, Optional

from . import board, period_check
from .config import Settings

# 规则版本：分类、爆率的门槛一改就加一（「怎么算的」里写着）。
RULES = "1"
# 一个方向本期到这么多篇才写爆率（四舍五入到整数）；产品方向永远不写。
MIN_RATE_POSTS = 20
# 卡片上一张最多列几个方向；不分类模式的句子里爆按方向最多列几个（多的写「等」）。
TOP = 3
HOT_NAMES = 2

TRAFFIC = "traffic"
PRODUCT = "product"
OTHER = "other"
BLANK = "blank"                     # 明细里「方向空着」那一行
PREFIXES = ((TRAFFIC, "流量"), (PRODUCT, "产品"))
# 只填了贴型：有方向值的全是这两个（第 4 种）。
POST_TYPES = ("流量贴", "产品贴")

# 这个项目这一期属于哪种（`_mode`）。读不到、没这一列、没帖……只说一句；后两种摆数、给卡片和建议。
MODE_UNREAD = "unread"              # 这张表这一趟没读到
MODE_NO_COLUMN = "no_column"        # 1 表里没有「方向」这一列
MODE_NO_POSTS = "no_posts"          # 2 本期 0 篇
MODE_ALL_BLANK = "all_blank"        # 3 本期的帖「方向」都空着
MODE_TYPES_ONLY = "types_only"      # 4 有方向值的全是「流量贴」「产品贴」
MODE_NO_TAGS = "no_tags"            # 表里没有「流量状态」这一列：爆、风控数不了
MODE_BY_KIND = "by_kind"            # 5 有值带流量 / 产品开头：分类模式
MODE_PLAIN = "plain"                # 6 其余：不分类模式
COUNTED = (MODE_BY_KIND, MODE_PLAIN)

# 句子（`sentence`）。{period} 是本期的名字（period_check.period_name：「第二期」「本期」，和块②一致）。
UNREAD = "这张表这一趟没读到，按方向看不了。"
NO_COLUMN = "这张表没有「方向」这一列，按方向看不了。"
NO_POSTS = "{period}还没有帖。"
ALL_BLANK = "{period} {n} 篇，「方向」都空着，按方向看不了。"
TYPES_ONLY = "方向只填了贴型（流量贴 / 产品贴），按方向看不了。"
NO_TAGS = "这张表没有「{column}」这一列，爆和风控·失效数不了，按方向看不了。"
# 分类模式：F 流量篇数，H 流量里的爆，D 流量里爆最多的方向（并列取篇数多的、再按名字），P 产品篇数。
HOT_ALL = "{period}流量 {f} 篇出 {h} 爆，全在「{d}」（{n} 篇）{rest}。"
HOT_MOST = "{period}流量 {f} 篇出 {h} 爆，最多的是「{d}」（{n} 篇出 {dh} 爆）{rest}。"
REST = "；另 {k} 个流量方向 {m} 篇 {z} 爆"
COLD = "{period}流量 {f} 篇，0 爆，分 {k} 个方向；篇数最多的是「{d}」（{n} 篇）。"
NO_TRAFFIC = "{period}流量帖 0 篇。"
PRODUCTS = "产品 {p} 篇是承接帖，不按爆算。"
# 不分类模式：N 有方向值的帖，H 其中爆。
PLAIN_HOT = "{period} {n} 篇分 {k} 个方向，出 {h} 爆：{hot}；篇数最多的是「{d}」（{dn} 篇）。"
PLAIN_COLD = "{period} {n} 篇分 {k} 个方向，0 爆；篇数最多的是「{d}」（{dn} 篇）。"
AND_MORE = " 等"
# 摆数的两种，句子下面那一句（策略面板改版定的原话）。
SUGGESTION = "策略定：本周主推哪个方向、停哪个。"

# 卡片（`cards`）。
CARD_TOP_TRAFFIC = "篇数最多的流量方向"
CARD_TOP = "篇数最多的方向"
CARD_RISK_TRAFFIC = "风控·失效最多的流量方向"
CARD_RISK = "风控·失效最多的方向"
CARD_PRODUCT = "产品方向"
CARD_BLANK = "方向空着的帖"
NO_RISK = "本期没有风控·失效的帖"
NO_PRODUCT = "本期没有产品方向的帖"
PRODUCT_NOTE = "承接帖，不按爆算"
OTHER_NOTE = "不带流量 / 产品开头，不进上面那句"
# 产品方向那张卡的第二行（第 4 步 4b）：块③「爆帖之后」那几组的窗口里发的产品帖，和块③同一批。
AFTER_BURST = "发在爆贴起量后 2 天内的 {k} 篇（和「爆贴之后搜索动没动」同一批）"
BLANK_NOTE = "表里有「方向」这一列、没填"
NO_PREVIOUS = "没有上一期可比"
PREV_ABSENT = "上期没有这个方向"
PREV_UNREAD = "上期 {label} 这一趟没读到，不比"
PREV_NO_TAGS = "上期 {label} 没有「{column}」这一列，不比"
PREV_NO_COLUMN = "上期 {label} 没有「方向」这一列，不比"
# 明细最后一列。
TOTAL = "本期合计"


def kind_of(value: str) -> str:
    """一个方向值是哪一类：开头是「流量」= 流量，开头是「产品」= 产品，其余不分类。只看开头两个字，不拆、不改名。"""
    for kind, prefix in PREFIXES:
        if value.startswith(prefix):
            return kind
    return OTHER


def has_kind(post: board.Post, kind: str) -> bool:
    """这一篇有没有填这一类的方向（`kind_of`）。块④数流量 / 产品篇数、块③（after_burst）挑爆帖和产品帖都用它。"""
    return any(kind_of(v) == kind for v in post.directions)


def is_hot(post: board.Post) -> bool:
    """爆 = 爆贴或大爆（按此刻档位，和流量看板那两行同一个口径；一篇只算一次）。"""
    return bool(post.hot or post.super_hot)


def is_risk_dead(post: board.Post) -> bool:
    """风控·失效 = 风控中或失效类（board.CAT_DROP 那个口径；一篇只算一次）。"""
    return bool(post.risk or post.dead)


def week_of(ms: int) -> date:
    """发布时刻落在北京时间哪一周：那一周的周一。"""
    day = datetime.fromtimestamp(ms / 1000, tz=period_check.BEIJING).date()
    return day - timedelta(days=day.weekday())


@dataclass
class Tally:
    """一个方向这一期的数。posts / hot / risk_dead 按篇（这个方向里一篇只算一次）；prev_* 是上期同名方向的数
    （没有上期、上期读不全 = None；上期有、没这个方向 = 0）；weeks：那一周的周一 → [篇, 爆]。"""

    name: str
    kind: str
    posts: int = 0
    hot: int = 0
    risk_dead: int = 0
    prev_posts: Optional[int] = None
    prev_hot: Optional[int] = None
    weeks: dict = field(default_factory=dict)

    def add(self, post: board.Post) -> None:
        hot = is_hot(post)
        self.posts += 1
        self.hot += hot
        self.risk_dead += is_risk_dead(post)
        if post.publish_ms is not None:
            cell = self.weeks.setdefault(week_of(post.publish_ms), [0, 0])
            cell[0] += 1
            cell[1] += hot

    @property
    def rate(self) -> Optional[int]:
        """爆率（%，四舍五入）：本期不到 20 篇的、产品方向的 = None（只给数）。"""
        if self.kind == PRODUCT or self.posts < MIN_RATE_POSTS:
            return None
        return period_check.half_up(Fraction(100 * self.hot, self.posts))


def _by_posts(t: Tally) -> tuple:
    return (-t.posts, -t.hot, t.name)


def _by_hot(t: Tally) -> tuple:
    return (-t.hot, -t.posts, t.name)


def _by_risk(t: Tally) -> tuple:
    return (-t.risk_dead, -t.posts, t.name)


def tally(posts) -> tuple[dict, Tally]:
    """几篇帖 →（{方向值: Tally}，方向空着的那几篇）。一篇填了几个方向，每个各算一次。"""
    found: dict = {}
    blank = Tally(name=board.BLANK_DIRECTION, kind=BLANK)
    for post in posts:
        if not post.directions:
            blank.add(post)
            continue
        for value in dict.fromkeys(post.directions):
            if value not in found:
                found[value] = Tally(name=value, kind=kind_of(value))
            found[value].add(post)
    return found, blank


@dataclass
class Project:
    """这一块里的一个项目（一张表）。

    own = 按它自己的执行期数（设了）；start / end 是实际数的那一段（北京时间，含头含尾；没设执行期 = 最近
    30 天；执行期哪头空着哪头是 None）。items 是本期的帖（board.Post，流量看板这一期那一格同一批）。
    previous = 上期那张表的项目名（没有 = 空）；previous_note = 上期读不全、不比时卡片上说什么。
    blank = 方向空着的篇数（表里没有这一列 = None）；traffic / product / other 是带这一类方向的篇数
    （一篇只算一次），traffic_hot 是 traffic 里爆的；with_direction / hot_with_direction 是有方向值的帖和其中爆的。"""

    table_id: str
    label: str
    name: str
    mode: str = MODE_NO_POSTS
    period: Optional[board.Period] = None
    own: bool = False
    start: Optional[date] = None
    end: Optional[date] = None
    previous: str = ""
    previous_id: str = ""
    previous_start: Optional[date] = None
    previous_end: Optional[date] = None
    previous_note: str = ""
    items: list = field(default_factory=list)
    posts: int = 0
    blank: Optional[int] = None
    blank_tally: Optional[Tally] = None
    with_direction: int = 0
    hot_with_direction: int = 0
    traffic: int = 0
    traffic_hot: int = 0
    product: int = 0
    other: int = 0
    tallies: list = field(default_factory=list)
    weeks: list = field(default_factory=list)
    sentence: str = ""
    suggestion: str = ""
    traffic_column: str = ""
    tags_known: bool = True             # 表里有「流量状态」这一列（爆、风控数得了）

    @property
    def compared(self) -> bool:
        """有上一期、也读得全：卡片上每个方向写上期的数。"""
        return bool(self.previous) and not self.previous_note

    def of_kind(self, kind: str) -> list:
        return [t for t in self.tallies if t.kind == kind]


@dataclass
class Result:
    """整块：periods_read = 执行期读到了（False = 没接登记表、还在读第一遍：都按最近 30 天，页面说一句）。"""

    now_ms: int
    today: date
    periods_read: bool = True
    projects: list = field(default_factory=list)


def _mode(project: Project, *, unread: bool, known: bool, tags_known: bool) -> str:
    """第一条满足的生效：读不到 → 1 没这一列 → 2 本期 0 篇 → 3 有方向值的 0 篇 → 4 有值的全是「流量贴」
    「产品贴」→ 表里没有「流量状态」（爆、风控数不了）→ 5 有值带流量 / 产品开头 → 6 其余。"""
    if unread:
        return MODE_UNREAD
    if not known:
        return MODE_NO_COLUMN
    if not project.items:
        return MODE_NO_POSTS
    values = {t.name for t in project.tallies}
    if not values:
        return MODE_ALL_BLANK
    if values <= set(POST_TYPES):
        return MODE_TYPES_ONLY
    if not tags_known:
        return MODE_NO_TAGS
    if any(t.kind != OTHER for t in project.tallies):
        return MODE_BY_KIND
    return MODE_PLAIN


def _tags_known(col: board.BoardColumn) -> bool:
    cell = col.cells.get(board.CAT_HOT)
    return cell is not None and cell.count is not None


def _weeks(items) -> list:
    """明细的几周：最早那篇所在的周一到最晚那篇所在的周一，一周不落。"""
    mondays = sorted({week_of(p.publish_ms) for p in items if p.publish_ms is not None})
    if not mondays:
        return []
    return [mondays[0] + timedelta(weeks=i) for i in range((mondays[-1] - mondays[0]).days // 7 + 1)]


def _compare(project: Project, col: Optional[board.BoardColumn], snapshot: Any, column: str) -> None:
    """上期：读不全的（这一趟没读到、没有「流量状态」、没有「方向」）不比，卡片上说一句；读得全的，
    每个方向写上期同名方向的篇数、爆（没有这个方向 = 0）。"""
    label = project.previous
    if col is None or col.error:
        project.previous_note = PREV_UNREAD.format(label=label)
    elif not _tags_known(col):
        project.previous_note = PREV_NO_TAGS.format(label=label, column=column)
    elif snapshot is None or not board.direction_column(snapshot):
        project.previous_note = PREV_NO_COLUMN.format(label=label)
    if project.previous_note:
        return
    before, _blank = tally(col.posts)
    for t in project.tallies:
        old = before.get(t.name)
        t.prev_posts = old.posts if old is not None else 0
        t.prev_hot = old.hot if old is not None else 0


def _project(table_id: str, label: str, *, col: board.BoardColumn, snapshot: Any,
             periods: dict, previous: Optional[tuple], columns: dict, snapshots: dict,
             today: date, column: str) -> Project:
    period = periods.get(table_id)
    project = Project(table_id=table_id, label=label, name=period_check.period_name(label),
                      period=period if period is not None and period.is_set else None,
                      own=col.own_period, traffic_column=column)
    if project.own:
        project.start, project.end = board.parse_day(period.start), board.parse_day(period.end)
    else:
        project.start, project.end = today - timedelta(days=board.DEFAULT_DAYS - 1), today
    known = board.direction_column(snapshot) if snapshot is not None else True
    project.items = [] if col.error else list(col.posts)
    found, blank = tally(project.items)
    project.tallies = sorted(found.values(), key=_by_posts)
    project.posts = len(project.items)
    if known and not col.error:
        project.blank, project.blank_tally = blank.posts, blank
    with_dir = [p for p in project.items if p.directions]
    project.with_direction = len(with_dir)
    project.hot_with_direction = sum(is_hot(p) for p in with_dir)
    traffic = [p for p in with_dir if has_kind(p, TRAFFIC)]
    project.traffic, project.traffic_hot = len(traffic), sum(is_hot(p) for p in traffic)
    project.product = sum(has_kind(p, PRODUCT) for p in with_dir)
    project.other = sum(has_kind(p, OTHER) for p in with_dir)
    project.weeks = _weeks(project.items)
    project.tags_known = _tags_known(col)
    project.mode = _mode(project, unread=bool(col.error), known=known, tags_known=project.tags_known)
    if previous is not None:
        project.previous_id, project.previous = previous[0], previous[1]
        project.previous_start, project.previous_end = previous[2], previous[3]
        if project.mode in COUNTED:
            _compare(project, columns.get(previous[0]), snapshots.get(previous[0]), column)
    project.sentence = sentence(project)
    project.suggestion = SUGGESTION if project.mode in COUNTED else ""
    return project


def build(overview: Any, settings: Optional[Settings], board_projects, periods: Optional[dict], *,
          now_ms: int, post_cache: Optional[dict] = None) -> Result:
    """块④整块要的东西。**纯函数：不读飞书、不看钟**（今天由 now_ms 给）。

    * overview：面板缓存里那份 summary.Overview（策略面板本来就用的那份）；帖子在这里面现算，
      调一次 `board.build(…, BoardQuery(per_project=True, tables=本期这几张 + 它们的上一张), periods=…)`。
    * settings：config.Settings（标签名，算爆、风控用）。
    * board_projects：策略面板的项目条（strategy.Board.projects；有 table_id、label 的都行）。
    * periods：流量看板存着的各项目执行期 {table_id: board.Period}（和块②、「自己查」同一份）；
      None = 还没读到（没接登记表、还在读第一遍），都按最近 30 天，也就没有上期可比。
    * now_ms：此刻（毫秒）。"""
    settings = settings or Settings()
    read = periods is not None
    periods = periods or {}
    today = period_check.beijing_today(now_ms)
    result = Result(now_ms=now_ms, today=today, periods_read=read)
    snapshots = {p.table_id: p for p in (getattr(overview, "projects", None) or [])}
    everyone = [(table_id, p.label) for table_id, p in snapshots.items()]
    chosen = [(table_id, label) for table_id, label in period_check.pairs(board_projects)
              if table_id in snapshots
              and not period_check.superseded(table_id, label, periods, everyone, today)]
    previous: dict = {}
    for table_id, label in chosen:
        period = periods.get(table_id)
        start = board.parse_day(period.start) if period is not None else None
        code = period_check.project_code(label)
        if start is not None and code:
            found = period_check.previous_table(table_id, code, start, everyone, periods)
            if found is not None:
                previous[table_id] = found
    if not chosen:
        return result
    ids = tuple(dict.fromkeys([t for t, _ in chosen] + [found[0] for found in previous.values()]))
    built = board.build(overview, settings, board.BoardQuery(per_project=True, tables=ids),
                        now_ms=now_ms, periods=periods, post_cache=post_cache)
    columns = {col.table_id: col for col in built.columns}
    column = settings.fields.traffic_status
    for table_id, label in chosen:
        col = columns.get(table_id)
        if col is None:
            continue
        result.projects.append(_project(
            table_id, label, col=col, snapshot=snapshots.get(table_id), periods=periods,
            previous=previous.get(table_id), columns=columns, snapshots=snapshots, today=today,
            column=column))
    return result


# ---------- 块③「爆帖之后」要的两批帖（after_burst 用，不另定口径）----------


def hot_posts(project: Project) -> Optional[list]:
    """这个项目本期算作「爆」的那几篇：就是块④那一句里数的爆，两块的爆帖数对得上。

    分类模式 = 带流量方向的帖里爆的（句子里流量「出 h 爆」那几篇）；不分类模式 = 有方向值的帖里爆的（「出 h 爆」）；
    没有「方向」这一列、方向都空着、只填了贴型（句子不分方向数爆）= 本期全部帖子里爆的；本期 0 篇 = []。
    读不到、表里没有「流量状态」（爆数不了）= None。"""
    if project.mode == MODE_UNREAD or not project.tags_known:
        return None
    if project.mode == MODE_BY_KIND:
        return [p for p in project.items if has_kind(p, TRAFFIC) and is_hot(p)]
    if project.mode == MODE_PLAIN:
        return [p for p in project.items if p.directions and is_hot(p)]
    return [p for p in project.items if is_hot(p)]


def product_posts(project: Project) -> Optional[list]:
    """这个项目本期的产品帖（带产品方向的，卡片「产品 n 篇」那几篇）：只有分类模式分得出；别的几种 = None（分不出）。"""
    if project.mode != MODE_BY_KIND:
        return None
    return [p for p in project.items if has_kind(p, PRODUCT)]


# ---------- 句子 ----------


def _outside(project: Project, name: str) -> tuple[int, int]:
    """不在这个方向里的流量帖：(篇, 其中爆)。"""
    rest = [p for p in project.items
            if name not in p.directions and any(kind_of(v) == TRAFFIC for v in p.directions)]
    return len(rest), sum(is_hot(p) for p in rest)


def _hot_list(found: list) -> str:
    """不分类模式「出 H 爆：」后面那一截：爆按方向，最多 2 个，多的写「等」。"""
    hot = sorted((t for t in found if t.hot), key=_by_hot)
    text = "、".join(f"「{t.name}」{t.hot}" for t in hot[:HOT_NAMES])
    return text + (AND_MORE if len(hot) > HOT_NAMES else "")


def _by_kind_sentence(project: Project) -> str:
    name = project.name
    traffic = project.of_kind(TRAFFIC)
    f, h = project.traffic, project.traffic_hot
    if not f:
        head = NO_TRAFFIC.format(period=name)
    elif not h:
        top = min(traffic, key=_by_posts)
        head = COLD.format(period=name, f=f, k=len(traffic), d=top.name, n=top.posts)
    else:
        top = min(traffic, key=_by_hot)
        m, z = _outside(project, top.name)
        rest = REST.format(k=len(traffic) - 1, m=m, z=z) if len(traffic) > 1 else ""
        template = HOT_ALL if top.hot == h else HOT_MOST
        head = template.format(period=name, f=f, h=h, d=top.name, n=top.posts, dh=top.hot, rest=rest)
    return head + (PRODUCTS.format(p=project.product) if project.product else "")


def _plain_sentence(project: Project) -> str:
    top = min(project.tallies, key=_by_posts)
    values = dict(period=project.name, n=project.with_direction, k=len(project.tallies), d=top.name,
                  dn=top.posts)
    if project.hot_with_direction:
        return PLAIN_HOT.format(h=project.hot_with_direction, hot=_hot_list(project.tallies), **values)
    return PLAIN_COLD.format(**values)


def sentence(project: Project) -> str:
    """这个项目那一句（纯文本，页面转义）。模板见上面；句子里的每个数卡片上都有（`cards`）。"""
    mode = project.mode
    if mode == MODE_UNREAD:
        return UNREAD
    if mode == MODE_NO_COLUMN:
        return NO_COLUMN
    if mode == MODE_NO_POSTS:
        return NO_POSTS.format(period=project.name)
    if mode == MODE_ALL_BLANK:
        return ALL_BLANK.format(period=project.name, n=project.posts)
    if mode == MODE_TYPES_ONLY:
        return TYPES_ONLY
    if mode == MODE_NO_TAGS:
        return NO_TAGS.format(column=project.traffic_column)
    if mode == MODE_BY_KIND:
        return _by_kind_sentence(project)
    return _plain_sentence(project)


# ---------- 卡片、明细 ----------


@dataclass(frozen=True)
class CardLine:
    """卡片上的一行：大字 + 小字（纯文本，页面转义）。link = (大字开头那几个字, 数据大库的查询串)：
    页面把开头那几个字做成去数据大库的链接（这张表、本期、这个方向）。"""

    main: str = ""
    small: str = ""
    link: Optional[tuple] = None


@dataclass(frozen=True)
class Card:
    title: str
    lines: tuple


def data_params(project: Project, value: str) -> list:
    """去数据大库看这个方向本期那几篇的查询串：这张表 + 本期（执行期的 from / to，哪头空着哪头不带；
    没设执行期 days=30）+ dir=方向名（空着那几篇是「（空）」）。照 board.query_params 拼，数据大库读回来一样；
    末尾再带 via=strategy（这一块只在策略面板上，2026-12-13）：点过去的数据大库顶栏是「回策略面板」那一套。"""
    if project.own and project.period is not None:
        span: dict = {"start": project.period.start, "end": project.period.end}
    else:
        span = {"days": board.DEFAULT_DAYS}
    return (board.query_params(board.Query(tables=(project.table_id,), dirs=(value,), **span))
            + board.via_params(board.VIA_STRATEGY))


def _named(project: Project, t: Tally) -> tuple:
    return (f"「{t.name}」", data_params(project, t.name))


def _direction_line(project: Project, t: Tally) -> CardLine:
    """「D」本期 n 篇、爆 h（到 20 篇的加爆率）、风控·失效 r；小字是上期。产品方向不写爆、不算爆率。"""
    main = f"「{t.name}」本期 {t.posts} 篇"
    if t.kind != PRODUCT:
        main += f"、爆 {t.hot}"
        if t.rate is not None:
            main += f"、爆率 {t.rate}%"
    main += f"、风控·失效 {t.risk_dead}"
    small = ""
    if project.compared:
        if not t.prev_posts:
            small = PREV_ABSENT
        elif t.kind == PRODUCT:
            small = f"上期 {t.prev_posts} 篇"
        else:
            small = f"上期 {t.prev_posts} 篇、爆 {t.prev_hot}"
    return CardLine(main, small, _named(project, t))


def _previous_line(project: Project) -> Optional[CardLine]:
    if project.previous_note:
        return CardLine(small=project.previous_note)
    if not project.previous:
        return CardLine(small=NO_PREVIOUS)
    return None


def _top_card(project: Project, found: list, title: str, summary: CardLine) -> Card:
    lines = [summary] + [_direction_line(project, t) for t in sorted(found, key=_by_posts)[:TOP]]
    tail = _previous_line(project)
    if tail is not None:
        lines.append(tail)
    return Card(title, tuple(lines))


def _traffic_summary(project: Project) -> CardLine:
    traffic = project.of_kind(TRAFFIC)
    f, h = project.traffic, project.traffic_hot
    if not f:
        return CardLine(f"流量 {f} 篇")
    if not h:
        return CardLine(f"流量 {f} 篇 · 爆 {h}", f"分 {len(traffic)} 个方向")
    top = min(traffic, key=_by_hot)
    small = f"爆最多的「{top.name}」{top.posts} 篇、爆 {top.hot}"
    if len(traffic) > 1:
        m, z = _outside(project, top.name)
        small += f" · 另 {len(traffic) - 1} 个方向 {m} 篇、爆 {z}"
    return CardLine(f"流量 {f} 篇 · 爆 {h}", small)


def _plain_summary(project: Project) -> CardLine:
    small = f"分 {len(project.tallies)} 个方向"
    if project.hot_with_direction:
        small += " · 出爆的：" + _hot_list(project.tallies)
    return CardLine(f"有方向的 {project.with_direction} 篇 · 爆 {project.hot_with_direction}", small)


def _risk_card(project: Project, found: list, title: str) -> Card:
    bad = [t for t in found if t.risk_dead]
    if not bad:
        return Card(title, (CardLine(NO_RISK),))
    t = min(bad, key=_by_risk)
    return Card(title, (CardLine(f"「{t.name}」{t.posts} 篇里风控·失效 {t.risk_dead} 篇、爆 {t.hot}",
                                 link=_named(project, t)),))


def _blank_line(project: Project, text: str) -> CardLine:
    return CardLine(text, BLANK_NOTE, (text, data_params(project, board.BLANK_DIRECTION)))


def _product_card(project: Project, after_burst: Optional[int] = None) -> Card:
    """分类模式第三张：产品方向（篇数、按篇数列最多 3 个），再加不分类的方向几篇、方向空着几篇（有才写）。
    after_burst = 块③算出来的「发在爆帖起量后 2 天内」的产品帖篇数（几组的窗口合起来，一篇只算一次）；
    块③这个项目算不出来 = None，不写这一行（不写 0）。"""
    lines = [CardLine(f"产品 {project.product} 篇", PRODUCT_NOTE) if project.product else CardLine(NO_PRODUCT)]
    if after_burst is not None:
        lines.append(CardLine(AFTER_BURST.format(k=after_burst)))
    lines += [_direction_line(project, t) for t in sorted(project.of_kind(PRODUCT), key=_by_posts)[:TOP]]
    others = sorted(project.of_kind(OTHER), key=_by_posts)
    if others:
        names = " · ".join(f"「{t.name}」{t.posts} 篇" for t in others[:TOP])
        names += AND_MORE if len(others) > TOP else ""
        lines.append(CardLine(f"不分类的方向 {project.other} 篇", f"{names} · {OTHER_NOTE}"))
    if project.blank:
        lines.append(_blank_line(project, f"方向空着的 {project.blank} 篇"))
    return Card(CARD_PRODUCT, tuple(lines))


def cards(project: Project, after_burst: Optional[int] = None) -> list:
    """卡片（纯文本，页面转义）。分类模式三张：篇数最多的流量方向、风控·失效最多的流量方向、产品方向；
    不分类模式两三张：篇数最多的方向、风控·失效最多的方向、方向空着的帖（0 篇不出）；「方向」都空着的
    只一张方向空着的帖；别的几种没有卡片。句子里的每个数这里都有（测试按正则逐个核）。
    after_burst：块③给的「发在爆帖起量后 2 天内」的产品帖篇数（只进产品方向那张卡；None = 不写）。"""
    if project.mode == MODE_ALL_BLANK:
        return [Card(CARD_BLANK, (_blank_line(project, f"{project.posts} 篇"),))]
    if project.mode == MODE_BY_KIND:
        traffic = project.of_kind(TRAFFIC)
        return [_top_card(project, traffic, CARD_TOP_TRAFFIC, _traffic_summary(project)),
                _risk_card(project, traffic, CARD_RISK_TRAFFIC), _product_card(project, after_burst)]
    if project.mode == MODE_PLAIN:
        out = [_top_card(project, project.tallies, CARD_TOP, _plain_summary(project)),
               _risk_card(project, project.tallies, CARD_RISK)]
        if project.blank:
            out.append(Card(CARD_BLANK, (_blank_line(project, f"{project.blank} 篇"),)))
        return out
    return []


@dataclass(frozen=True)
class DetailRow:
    """明细的一行：一个方向（最后可能有一行「（空）」= 方向空着），一周一格（「n 篇 h 爆」，0 篇空着），
    最后一格本期合计。"""

    name: str
    kind: str
    cells: tuple
    total: str


def _cell(week: Optional[list]) -> str:
    if not week or not week[0]:
        return ""
    return f"{week[0]} 篇 {week[1]} 爆"


def detail_heads(project: Project) -> tuple:
    """明细的表头（方向那一列之后）：每一周写那周周一「11-17 起」，最后「本期合计」。"""
    return tuple(f"{period_check.mmdd(week)} 起" for week in project.weeks) + (TOTAL,)


def detail(project: Project) -> list:
    """明细（按发布周，北京时间周一到周日）：一行一个方向，按本期篇数从多到少；方向空着的那几篇最后一行。
    只有摆数的两种才有。"""
    if project.mode not in COUNTED:
        return []
    rows = list(project.tallies)
    if project.blank_tally is not None and project.blank_tally.posts:
        rows.append(project.blank_tally)
    return [DetailRow(name=t.name, kind=t.kind,
                      cells=tuple(_cell(t.weeks.get(week)) for week in project.weeks),
                      total=f"{t.posts} 篇 · 爆 {t.hot} · 风控·失效 {t.risk_dead}") for t in rows]


# ---------- /api/strategy 的 by_direction ----------


def _day(value: Optional[date]) -> Optional[str]:
    return value.isoformat() if value is not None else None


def project_json(project: Project) -> dict:
    """一个项目一条。directions 只在摆数的两种给（别的几种数不全：读不到、没这一列、没「流量状态」），
    别的几种是 []；blank 是方向空着的篇数（没这一列、读不到 = null）。"""
    counted = project.mode in COUNTED
    return {
        "table_id": project.table_id, "label": project.label, "mode": project.mode,
        "sentence": project.sentence,
        "period": {"from": _day(project.start), "to": _day(project.end), "own": project.own},
        "previous": project.previous or None,
        "posts": project.posts,
        "directions": [{"name": t.name, "kind": t.kind, "posts": t.posts, "hot": t.hot,
                        "risk_dead": t.risk_dead, "prev_posts": t.prev_posts, "prev_hot": t.prev_hot}
                       for t in (project.tallies if counted else ())],
        "blank": project.blank,
    }


def as_json(result: Optional[Result]) -> list:
    """/api/strategy 的 `by_direction`：一个项目一条（项目条的顺序）。"""
    if result is None:
        return []
    return [project_json(project) for project in result.projects]
