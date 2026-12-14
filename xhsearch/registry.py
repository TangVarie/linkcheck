"""表清单存在哪儿：一张飞书多维表格。

## 为什么需要它

Railway 上是两个容器，**它们之间什么都不共享**：面板是常驻的，cron 每 5 分钟
起一次、跑完就退出。你在面板上点「加表」，这件事必须写到一个 **cron 五分钟后
读得到的地方**。没有共享磁盘（Railway 的 Volume 只能挂一个服务），没有共享内存。

四个候选里只有「一张飞书表」是通的：应用已经有飞书凭据、持久、不要钱，
而且人也看得懂——**面板挂了的时候，它是唯一还能止损的地方**（去掉某张表的
`启用`）。改环境变量要一个可写的 Railway token 且每次触发重新部署；
Volume 挂不到两个服务上；让 cron 去面板拉清单，则面板一崩巡检静默全停。

## 它是数据库，不是界面

`python3 cli.py init-registry` 自动建好，打印一行 `FEISHU_REGISTRY=...`
粘进 Railway，**这辈子就这一次**。之后加表删表全在面板上。

## 失败时绝不静默降级成零张表

读不到注册表（网络、权限、表被删）时用 `FEISHU_TABLES` 兜底并**大声警告**；
两个都没有就让调用方非零退出。静默跑成「零张表」= 进程正常退出、日志一切正常、
实际一行都不刷——这是这套东西最难发现的一种故障。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from . import feishu, tablespec

# 注册表自己的列名。刻意和业务表的列名（config.FieldNames）完全不重叠：
# 万一 FEISHU_REGISTRY 被误填成一张业务表，`looks_like_registry()` 才认得出来。
COL_LABEL = "项目名"
COL_TARGET = "表格链接"
COL_ENABLED = "启用"
COL_NOTE = "备注"
COL_STATUS = "入册状态"        # 机器写：体检结论
COL_CHECKED = "上次体检"       # 机器写：时间戳
COL_FIRST_RUN = "首轮已完成"   # 机器写：新表的小闸用它判断「还是不是首轮」

# —— 逐表阈值。空着 = 用全局默认（config.py 里那一套）——
#
# 只放**纯行级分类**的参数：它们没有跨表语义，一张表改了不影响另一张表的
# 任何判定。而共用一套本来就是错的——美妆客户和医药客户的评论量级差一个
# 数量级，config.py 自己就写着那几个默认值「是占位的，上线前必须按你们
# 自己的历史数据校准一次」。
#
# **熔断比例、熔断最小样本、两击定罪次数、冷却秒数、单轮硬预算不在这里，
# 而且不会加。** 它们有跨表语义——`runner.apply_cross_run_breaker` 要把各表
# 样本加总重算比例，逐表不同的熔断口径会让「这一轮到底该不该熔」说不清。
COL_TIER_EVALUATING = "评估中门槛"
COL_TIER_HOT = "爆贴门槛"
COL_TIER_SUPER_HOT = "大爆门槛"
COL_FLOP_HOURS = "无水花小时"
COL_ARCHIVE_DAYS = "归档天数"
# —— 逐表刷新频率（2026-10-30 加）：分层刷新三档各自的间隔（小时）——
# 档位界线不动（发布 0-2 天 / 3-7 天 / 8 天起到归档），只改每档隔多久查一次。
# 刷新节奏也是纯行级的：一张表查得勤，不影响别的表任何判定（预算是整轮共享
# 的，但那是「钱够不够」，不是「这一行该怎么判」）。
COL_INTERVAL_EARLY = "0到2天间隔小时"
COL_INTERVAL_WEEK = "3到7天间隔小时"
COL_INTERVAL_LATE = "8天起间隔小时"
INTERVAL_COLUMNS = (COL_INTERVAL_EARLY, COL_INTERVAL_WEEK, COL_INTERVAL_LATE)
# —— 小红书加扫「最新」那一页（2026-10-30 加）：空着 = 不扫；填 N = 评论数超过
# N 条的帖子每次多扫一页按时间倒序的评论。见 Settings.latest_comments_over。
COL_LATEST_OVER = "最新评论门槛"
# —— 展开楼中楼（2026-11-05 加，小红书、抖音）：空着 / 0 = 不展开（露出来的那几条回复照样查，
# 不花钱）；填 N = 每查一次最多展开 N 条回复比露出来的多的评论，每条多一次评论调用的钱。
# 见 Settings.reply_pages_per_post。
COL_REPLY_PAGES = "楼中楼展开条数"
# 一次最多展开几条：每条 ¥0.07，填错一个 100 就是每篇每次多花 ¥7。
MAX_REPLY_PAGES = 10

THRESHOLD_COLUMNS = (COL_TIER_EVALUATING, COL_TIER_HOT, COL_TIER_SUPER_HOT,
                     COL_FLOP_HOURS, COL_ARCHIVE_DAYS, *INTERVAL_COLUMNS,
                     COL_LATEST_OVER, COL_REPLY_PAGES)

# —— 逐表蓝词排除词（2026-10-22 加）——
# 这张表不往「蓝词字段」里记的词，主要是竞品名。文本列，逗号分隔（顿号、
# 分号、换行也认）。和门槛一样是纯行级的，一张表填了不影响别的表。
# 不拿每行的「负面词」代替：那一列按子串匹配评论正文，拿来排蓝词会误伤
# （skincare 里有 are，delivery 里有 live）。匹配规则见 analyze.excluded_by。
# 老的注册表里没有这一列：在飞书里手工加一列同名的文本列就行，没加 = 不排除。
COL_BLUE_WORD_EXCLUDES = "蓝词排除词"

# —— 逐表「搜索检查」开关（2026-11-16 加）——
# 复选框，空着 = 关。开了的表才有「搜索关键词」那一列的事：体检才会说它缺、
# 「补齐缺的列」才会建它、搜索可见的试跑（cli.py search-trial）和日检（search_daily.py）才读它。
# 关着的表一切照旧——老表不会因为多了一个新功能就集体变红。
# 开关在面板上点（「加表 / 改配置」→ 这张表的「参数」→「搜索检查」，见 set_search_check）：
# 老的注册表里没有这一列，保存时会自己建上。在飞书里手工勾也照样认。
# 巡查本身不因它多发请求。2026-12 起 sweep 收尾有日检：owner 设了每月上限
# （SEARCH_VISIBILITY_MONTHLY_CAP_YUAN）才查，查开了这个开关的表，钱算在那个上限里；没设就和以前
# 一样，只有人在面板上（或命令行里）亲手起的试跑才发搜索请求。
COL_SEARCH_CHECK = "搜索检查"

# 建注册表时用的列定义（类型码见 schema.FIELD_TYPE_NAMES）。
REGISTRY_FIELDS = [
    {"field_name": COL_LABEL, "type": 1},
    {"field_name": COL_TARGET, "type": 1},
    {"field_name": COL_ENABLED, "type": 7},
    {"field_name": COL_NOTE, "type": 1},
    {"field_name": COL_STATUS, "type": 1},
    {"field_name": COL_CHECKED, "type": 5,
     "property": {"date_formatter": "yyyy/MM/dd HH:mm"}},
    {"field_name": COL_FIRST_RUN, "type": 7},
    *[{"field_name": name, "type": 2, "property": {"formatter": "0"}}
      for name in THRESHOLD_COLUMNS],
    {"field_name": COL_BLUE_WORD_EXCLUDES, "type": 1},
    {"field_name": COL_SEARCH_CHECK, "type": 7},
]

# 认出「这确实是一张注册表」要的最小列集。用来挡住 FEISHU_REGISTRY 被误填成
# 业务表——那种情况下机器会往运营的生产表里凭空 batch_create 出一批行。
_SIGNATURE = (COL_LABEL, COL_TARGET, COL_ENABLED)


class RegistryError(RuntimeError):
    pass


@dataclass
class Entry:
    """注册表里的一行。"""

    record_id: str = ""
    label: str = ""
    target: str = ""
    enabled: bool = True
    note: str = ""
    status: str = ""
    first_run_done: bool = False
    # 解析出来的结果；`problem` 非空表示这一行有毛病，不参与巡查。
    app_token: str = ""
    table_id: str = ""
    problem: str = ""
    # /base/ 还是 /wiki/。只用来拼给人点的链接，见 tablespec.TableTarget.route。
    route: str = "base"
    # 逐表阈值。None = 这一格空着，用全局默认。
    thresholds: dict = field(default_factory=dict)
    # 「蓝词排除词」那一格拆出来的词（没校验长度，见 read_blue_word_excludes）。
    blue_word_excludes: list = field(default_factory=list)
    # 「搜索检查」那个勾。没这一列、没勾都是 False。
    search_check: bool = False

    @property
    def usable(self) -> bool:
        return self.enabled and not self.problem and bool(self.table_id)

    def as_tuple(self) -> tuple[str, str, str]:
        return (self.label, self.app_token, self.table_id)

    def as_target(self) -> tablespec.TableTarget:
        return tablespec.TableTarget(self.label, self.app_token,
                                     self.table_id, route=self.route)


def looks_like_registry(meta: Optional[dict]) -> bool:
    """这张表是不是一张注册表。

    **写任何一行之前必须过这一关。** `FEISHU_REGISTRY` 填成一张业务表的话，
    机器会往运营的生产表里凭空造出一批行，而这个项目刻意不实现批量删行——
    只能一行行手工删。
    """
    if not meta:
        return False
    return all(name in meta for name in _SIGNATURE)


def read(table: feishu.Bitable) -> list[Entry]:
    """读注册表。**一行解析不了只影响它自己**，其余照常返回。

    这一点和 `cli._tables_from_env` 相反：环境变量是部署方填的，填错就该让
    整个进程起不来；注册表是运营填的，一行填错不该让其余项目停摆——
    那一行标成「配置有误」，面板上红着，剩下的照跑。
    """
    meta = table.fields_meta()
    if meta is None:
        raise RegistryError(
            "读不到登记表的字段列表。多半是应用没被加进这张表："
            "表格右上角「…」→「添加文档应用」，权限给「可编辑」")
    if not looks_like_registry(meta):
        raise RegistryError(
            f"面板接的那张表不像登记表——缺 "
            f"{'、'.join(n for n in _SIGNATURE if n not in meta)} 这几列。"
            "多半是接成了业务表；截图发 owner。机器不会往认不出来的表里写东西")

    wanted = [c for c in (COL_LABEL, COL_TARGET, COL_ENABLED, COL_NOTE,
                          COL_STATUS, COL_FIRST_RUN, *THRESHOLD_COLUMNS,
                          COL_BLUE_WORD_EXCLUDES, COL_SEARCH_CHECK)
              if c in meta]
    entries: list[Entry] = []
    for record in table.search(wanted):
        cells = record.get("fields") or {}
        entry = Entry(
            record_id=record.get("record_id") or "",
            label=feishu.read_text(cells.get(COL_LABEL)).strip(),
            target=feishu.read_text(cells.get(COL_TARGET)).strip(),
            # 空着算启用：新加的一行忘了勾就静默不刷，是个很难发现的坑。
            enabled=feishu.read_bool(cells.get(COL_ENABLED))
            if COL_ENABLED in cells else True,
            note=feishu.read_text(cells.get(COL_NOTE)),
            status=feishu.read_text(cells.get(COL_STATUS)),
            first_run_done=feishu.read_bool(cells.get(COL_FIRST_RUN)),
            thresholds={name: feishu.read_int(cells.get(name))
                        for name in THRESHOLD_COLUMNS
                        if feishu.read_int(cells.get(name)) is not None},
            blue_word_excludes=feishu.read_keywords(cells.get(COL_BLUE_WORD_EXCLUDES)),
            # 空着算关（和「启用」相反）：这是个要人主动打开的功能。
            search_check=feishu.read_bool(cells.get(COL_SEARCH_CHECK))
            if COL_SEARCH_CHECK in cells else False,
        )
        if not entry.target:
            entry.problem = f"「{COL_TARGET}」是空的"
        else:
            try:
                target = tablespec.parse_target(
                    entry.target, default_label=entry.label)
                entry.app_token = target.app_token
                entry.table_id = target.table_id
                entry.route = target.route
                entry.label = entry.label or target.label
            except tablespec.BadTarget as exc:
                entry.problem = str(exc)
        entries.append(entry)

    # 查重只看**在用的**行：停用的那些留着当历史，不该因为和在用的撞了就报错。
    #
    # 用 `find_duplicates`（复数）而不是 `find_duplicate`：后者只报碰到的
    # 第一组，第二组重复会原样放行——那张表一轮里被排两遍，钱付两份、
    # 两份旧快照互相覆盖人工标签。
    # 而且是**精确查表**，不是拿 table_id 去那句话里做子串匹配：
    # 一个恰好是别处子串的 table_id 会被误伤，那种故障查起来毫无线索。
    live = [e.as_target() for e in entries if e.usable]
    duplicates = tablespec.find_duplicates(live)
    if duplicates:
        for entry in entries:
            if not entry.usable:
                continue
            message = duplicates.message_for(table_id=entry.table_id,
                                             label=entry.label)
            if message:
                entry.problem = message
    return entries


def to_targets(entries: list[Entry]) -> list:
    """能巡查的那些 → `TableTarget` 列表（带 `route`，拼链接要用）。"""
    return [e.as_target() for e in entries if e.usable]


def to_tuples(entries: list[Entry]) -> list[tuple[str, str, str]]:
    """能巡查的那些 → `(label, app_token, table_id)` 三元组。

    路由信息在这里会丢掉，只给不拼链接的调用方用；要拼链接走 `to_targets`。
    """
    return [e.as_tuple() for e in entries if e.usable]


def add(table: feishu.Bitable, *, label: str, target: str, note: str = "",
        enabled: bool = False, client_token: str) -> str:
    """往注册表加一行，返回 record_id。

    `enabled` 默认 **False**：新加的表体检多半还没过（应用没加协作者、
    列没建全），先让它躺在注册表里不参与巡查，体检绿了再由人点「启用」。
    默认开启的话，一张缺「最近检查时间」列的表会在下一轮 sweep 全表判到期。
    """
    meta = table.fields_meta()
    if not looks_like_registry(meta):
        raise RegistryError("面板接的那张表不像登记表，没往里写：截图发 owner")
    fields: dict[str, Any] = {COL_LABEL: label, COL_TARGET: target,
                              COL_ENABLED: enabled}
    if note:
        fields[COL_NOTE] = note
    # 只写表里真有的列：注册表是机器建的，但人可能删过列。
    fields = {k: v for k, v in fields.items() if k in (meta or {})}
    created = table.batch_create([{"fields": fields}], client_token=client_token)
    return created[0] if created else ""


def set_enabled(table: feishu.Bitable, record_id: str, enabled: bool) -> None:
    """停用 / 启用一张表。**可逆，不动业务表里的任何数据。**"""
    table.batch_update([{"record_id": record_id,
                         "fields": {COL_ENABLED: enabled}}])


def remove(table: feishu.Bitable, record_id: str) -> None:
    """从注册表删掉一行 = 不再监控这张表。

    **只删注册表那一行，业务表和它的数据一个字都不动。**
    停止监控和删除数据是两回事。
    """
    table.delete_record(record_id)


@dataclass
class Health:
    """一行的体检结果，写回注册表的机器列，也给面板展示。"""

    ok: bool = False
    summary: str = ""
    problems: list = field(default_factory=list)


# ---------- 逐表阈值 ----------

@dataclass
class Override:
    """一张表的阈值覆盖，以及它有没有毛病。"""

    values: dict = field(default_factory=dict)
    problems: list = field(default_factory=list)

    @property
    def any(self) -> bool:
        return bool(self.values)


def read_overrides(entry: Entry, base) -> Override:
    """把注册表那几格数字读成覆盖值。**纯函数。**

    每一格单独校验，一格填错只丢那一格、不影响别的——和「一行填错只影响
    那一行」是同一条纪律。校验不过的**不静默忽略**：写进 problems 让面板
    和日志都能看见。静默忽略一个配置，比不支持它更糟。

    三档门槛是唯一的例外：它们是**一组**，得按**生效后的值**一起看。
    `base` 就是为这个要的——只校验「填了的那几格」会漏掉两种形态：

    * 只填「爆贴门槛=10」，全局「评估中门槛」是 20 → 生效后是 (20, 10, 100)
    * 两档填成相等 → `heat_tier()` 从高往低判，下面那一档**永远够不着**

    两种都会让 cron 从下一轮起给这张表写错热度档，而热度是**棘轮
    （只升不降）**的——写错了不会自己回来。所以要求**严格递增**。
    """
    out = Override()
    raw = dict(entry.thresholds or {})

    tier_columns = (COL_TIER_EVALUATING, COL_TIER_HOT, COL_TIER_SUPER_HOT)
    tiers = {}
    for column in tier_columns:
        value = raw.get(column)
        if value is None:
            continue
        if value < 1:
            out.problems.append(f"「{column}」= {value}，要是正整数，已忽略")
            continue
        tiers[column] = value
    if tiers:
        # 没填的格子用全局值补齐，校验的是**这张表实际会用的那三个数**。
        fallback = {
            COL_TIER_EVALUATING: base.thresholds.tier_evaluating,
            COL_TIER_HOT: base.thresholds.tier_hot,
            COL_TIER_SUPER_HOT: base.thresholds.tier_super_hot,
        }
        effective = [tiers.get(c, fallback[c]) for c in tier_columns]
        a, b, c = effective
        if not (a < b < c):
            shown = "、".join(f"{col}={val}" for col, val
                             in zip(tier_columns, effective))
            out.problems.append(
                f"三档门槛生效后不是严格递增的（{shown}；没填的那几格用的是"
                "全局默认），整组已忽略——必须 评估中 < 爆贴 < 大爆，"
                "相等也不行：热度从高往低判，等值会让下面那一档永远够不着")
            tiers = {}
    out.values.update(tiers)

    for column, floor, ceiling in ((COL_FLOP_HOURS, 1, 24 * 365),
                                   (COL_ARCHIVE_DAYS, 1, 3650),
                                   # 最快每小时一次（cron 5 分钟一轮，再快就是
                                   # 每轮都刷）；最慢两个月一次。
                                   *((c, 1, 24 * 60) for c in INTERVAL_COLUMNS),
                                   # 0 = 不管多少评论都扫。
                                   (COL_LATEST_OVER, 0, 1_000_000),
                                   # 0 = 不展开（和空着一样）。
                                   (COL_REPLY_PAGES, 0, MAX_REPLY_PAGES)):
        value = raw.get(column)
        if value is None:
            continue
        if not floor <= value <= ceiling:
            out.problems.append(
                f"「{column}」= {value} 超出 [{floor}, {ceiling}]，已忽略")
            continue
        out.values[column] = value
    return out


def param_specs(base) -> list[dict]:
    """面板「参数」表单要画的东西：分组、说人话的名字、全局默认值（空着时用的那个）。
    列名就是注册表里的列名；表单只认这里列出来的。"""
    tiers = list(base.refresh.tiers)

    def tier_hours(index: int):
        return tiers[index][1] if index < len(tiers) else None

    th = base.thresholds
    return [
        {"column": COL_INTERVAL_EARLY, "group": "刷新频率", "label": "发布 0–2 天：每几小时查一次",
         "default": tier_hours(0), "min": 1},
        {"column": COL_INTERVAL_WEEK, "group": "刷新频率", "label": "发布 3–7 天：每几小时查一次",
         "default": tier_hours(1), "min": 1},
        {"column": COL_INTERVAL_LATE, "group": "刷新频率", "label": "发布 8 天起：每几小时查一次",
         "default": tier_hours(2), "min": 1},
        {"column": COL_ARCHIVE_DAYS, "group": "刷新频率", "label": "发布满几天不再自动查（归档）",
         "default": base.refresh.archive_after_days, "min": 1},
        {"column": COL_LATEST_OVER, "group": "评论扫描",
         "label": "评论数超过几条，就多扫一页「最新」评论",
         "default": base.latest_comments_over, "min": 0,
         "hint": "空着 = 只扫默认排序那一页。只对小红书（抖音接口没有按最新排序）。"
                 "开了之后扫到的负面评论会攒着，点了「已处理」才收。"},
        {"column": COL_REPLY_PAGES, "group": "评论扫描",
         "label": "每次最多展开几条评论的楼中楼（回复）",
         "default": base.reply_pages_per_post, "min": 0, "max": MAX_REPLY_PAGES,
         **({"default_text": "默认不展开"} if not base.reply_pages_per_post else {}),
         "hint": "空着或 0 = 不展开：评论下面直接露出来的那几条回复照样查负面，不花钱。"
                 "填 N = 回复比露出来的多的评论，按藏着的回复数从多到少，每次最多展开 N 条，"
                 "每展开一条多一次评论调用的钱（小红书约 ¥0.07，抖音约 ¥0.007）。"
                 "小红书、抖音都管，没有折叠回复的帖子不多花钱。"
                 "开了之后扫到的负面评论会攒着，点了「已处理」才收。"},
        {"column": COL_TIER_EVALUATING, "group": "热度判定", "label": "评估中：评论数到几条",
         "default": th.tier_evaluating, "min": 1},
        {"column": COL_TIER_HOT, "group": "热度判定", "label": "爆贴：评论数到几条",
         "default": th.tier_hot, "min": 1},
        {"column": COL_TIER_SUPER_HOT, "group": "热度判定", "label": "大爆：评论数到几条",
         "default": th.tier_super_hot, "min": 1},
        {"column": COL_FLOP_HOURS, "group": "热度判定", "label": "发布满几小时还不到评估中算无水花",
         "default": th.flop_hours, "min": 1},
    ]


# 排除词至少几个字：一个字的词（「S」「黑」）几乎能排掉任何东西。
MIN_EXCLUDE_CHARS = 2


def read_blue_word_excludes(entry: Entry) -> tuple[list[str], list[str]]:
    """「蓝词排除词」那一格 → (生效的词, 问题)。**纯函数。**

    太短的词不生效、也不静默丢：写进问题里，日志和面板看得见。
    """
    kept: list[str] = []
    short: list[str] = []
    for word in entry.blue_word_excludes or []:
        word = word.strip()
        if not word:
            continue
        (kept if len(word) >= MIN_EXCLUDE_CHARS else short).append(word)
    problems = ([f"「{COL_BLUE_WORD_EXCLUDES}」里这些词不到 {MIN_EXCLUDE_CHARS} 个字，"
                 f"不生效：{'、'.join(short)}"] if short else [])
    return kept, problems


def apply_overrides(base, entry: Entry, *, log=None):
    """全局 Settings + 这一行的覆盖 → 这张表专用的 Settings。**纯函数。**

    深拷贝而不是就地改：`_run_locked` 的表循环共用一个基准 Settings，
    就地改会让第一张表的阈值串味到后面所有表——那种 bug 只在多表部署上
    出现，而且看起来像「判定口径莫名其妙」。
    """
    import copy

    override = read_overrides(entry, base)
    excludes, exclude_problems = read_blue_word_excludes(entry)
    if log:
        for problem in override.problems:
            log(f"⚠ 登记表里「{entry.label}」的阈值有问题：{problem}")
        for problem in exclude_problems:
            log(f"⚠ 登记表里「{entry.label}」的{problem}")
    search_check = bool(getattr(entry, "search_check", False))
    if not override.any and not excludes and not search_check:
        return base

    settings = copy.deepcopy(base)
    if search_check:
        settings.search_check = True
    if excludes:
        settings.blue_word_excludes = tuple(excludes)
        if log:
            log(f"⚙ 「{entry.label}」的蓝词排除词：{'、'.join(excludes)}")
    if not override.any:
        return settings
    values = override.values
    if COL_TIER_EVALUATING in values:
        settings.thresholds.tier_evaluating = values[COL_TIER_EVALUATING]
    if COL_TIER_HOT in values:
        settings.thresholds.tier_hot = values[COL_TIER_HOT]
    if COL_TIER_SUPER_HOT in values:
        settings.thresholds.tier_super_hot = values[COL_TIER_SUPER_HOT]
    if COL_FLOP_HOURS in values:
        settings.thresholds.flop_hours = values[COL_FLOP_HOURS]
    if COL_ARCHIVE_DAYS in values:
        settings.refresh.archive_after_days = values[COL_ARCHIVE_DAYS]
    if any(c in values for c in INTERVAL_COLUMNS):
        # 只换间隔，不换档位界线；没填的那一档用全局的。
        tiers = list(settings.refresh.tiers)
        for index, column in enumerate(INTERVAL_COLUMNS):
            if column in values and index < len(tiers):
                tiers[index] = (tiers[index][0], values[column])
        settings.refresh.tiers = tiers
    if COL_LATEST_OVER in values:
        settings.latest_comments_over = values[COL_LATEST_OVER]
    if COL_REPLY_PAGES in values:
        settings.reply_pages_per_post = values[COL_REPLY_PAGES]
    if log:
        shown = "、".join(f"{k}={v}" for k, v in sorted(values.items()))
        log(f"⚙ 「{entry.label}」用的是这张表自己的参数：{shown}")
    return settings


# 面板上一次最多存多少个排除词、每个最长多少字。登记表那一格是运营共用的；上限只是
# 挡住误粘（整段文章贴进来），正常用远远到不了。
MAX_EXCLUDE_WORDS = 100
MAX_EXCLUDE_WORD_CHARS = 40


def parse_blue_word_excludes(text: str) -> list[str]:
    """面板上填的那一段 → 要写进登记表「蓝词排除词」的词。**纯函数。**

    拆法和读表时同一个（feishu.read_keywords：逗号 / 顿号 / 分号 / 换行，保序去重），
    存进去什么、下一轮读出来就是什么。不到 2 个字的词**拒存**，不是存进去再在日志里
    报一句「不生效」——运营在面板上当场看得到回执，当场改比事后翻日志好。
    """
    words = feishu.read_keywords(text or "")
    short = [word for word in words if len(word) < MIN_EXCLUDE_CHARS]
    if short:
        raise ValueError(f"这些词不到 {MIN_EXCLUDE_CHARS} 个字，一个字的词几乎能排掉任何东西，"
                         f"没有保存：{'、'.join(short)}")
    long = [word for word in words if len(word) > MAX_EXCLUDE_WORD_CHARS]
    if long:
        raise ValueError(f"这些词超过 {MAX_EXCLUDE_WORD_CHARS} 个字，像是粘错了，没有保存："
                         f"{'、'.join(word[:12] + '…' for word in long)}")
    if len(words) > MAX_EXCLUDE_WORDS:
        raise ValueError(f"一次最多 {MAX_EXCLUDE_WORDS} 个词（现在 {len(words)} 个），没有保存")
    return words


def set_blue_word_excludes(table: feishu.Bitable, record_id: str,
                           words: list[str]) -> list[str]:
    """写回这张表的「蓝词排除词」。空列表 = 清空。返回这次新建的列名。

    老的登记表没有这一列就先建上（文本列，纯追加，不碰已有的列），不让人去飞书里
    手工加列。这一列被人改成了别的类型（比如多选）就不写——往多选列写一串文字会被
    飞书拒，就算写进去了，读的时候也对不上。
    """
    meta = table.fields_meta()
    if meta is None:
        raise RegistryError("读不到登记表的字段列表，没写")
    made: list[str] = []
    info = meta.get(COL_BLUE_WORD_EXCLUDES)
    if info is None:
        if not words:
            return []                   # 本来就没有这一格，谈不上清空
        table.create_field({"field_name": COL_BLUE_WORD_EXCLUDES, "type": 1})
        made.append(COL_BLUE_WORD_EXCLUDES)
    elif info.get("type") not in (None, 1):
        raise RegistryError(f"登记表里「{COL_BLUE_WORD_EXCLUDES}」这一列不是文本列，没写——"
                            "在飞书里把它改回文本列再保存")
    table.batch_update([{"record_id": record_id,
                         "fields": {COL_BLUE_WORD_EXCLUDES: "、".join(words) or None}}])
    return made


def set_search_check(table: feishu.Bitable, record_id: str, on: bool) -> list[str]:
    """写回这张表的「搜索检查」开关。返回这次新建的列名。

    老的登记表没有这一列就先建上（复选框，纯追加，不碰已有的列），不让人去飞书里
    手工加列——和逐表参数那几列一个做法。本来就没有这一列、又是要关：什么都不用做。
    这一列被人改成了别的类型就不写：往文本列里写一个勾，读回来不是勾。
    """
    meta = table.fields_meta()
    if meta is None:
        raise RegistryError("读不到登记表的字段列表，没写")
    made: list[str] = []
    info = meta.get(COL_SEARCH_CHECK)
    if info is None:
        if not on:
            return []
        table.create_field({"field_name": COL_SEARCH_CHECK, "type": 7})
        made.append(COL_SEARCH_CHECK)
    elif info.get("type") not in (None, 7):
        raise RegistryError(f"登记表里「{COL_SEARCH_CHECK}」这一列不是复选框，没写——"
                            "在飞书里把它改回复选框再保存")
    table.batch_update([{"record_id": record_id, "fields": {COL_SEARCH_CHECK: bool(on)}}])
    return made


def set_thresholds(table: feishu.Bitable, record_id: str,
                   values: dict) -> list[str]:
    """写回逐表参数。`None` / 空 = 清掉那一格，回到全局默认。

    老的注册表里没有后来加的那几列（刷新频率、最新评论门槛、楼中楼展开条数）：要写的列不在就
    先建上（数字列，纯追加，不碰已有的列），不让人去飞书里手工加列。
    返回这次新建的列名。"""
    fields = {}
    for column in THRESHOLD_COLUMNS:
        if column in values:
            fields[column] = values[column]
    if not fields:
        return []
    meta = table.fields_meta()
    if meta is None:
        raise RegistryError("读不到登记表的字段列表，没写")
    made = []
    for column in list(fields):
        if column in meta:
            continue
        if fields[column] is None:
            del fields[column]          # 本来就没有这一格，谈不上清空
            continue
        table.create_field({"field_name": column, "type": 2,
                            "property": {"formatter": "0"}})
        made.append(column)
    if fields:
        table.batch_update([{"record_id": record_id, "fields": fields}])
    return made
