"""表结构的期望值，以及「现有表和期望差在哪」。**纯函数，不发请求。**

这是 `docs/表结构.md` 的机器可执行版，而且是**唯一的一份**。三个地方用它：

* `cli doctor` —— 逐列核对，报出人话问题
* 写回前的类型闸 —— 一列建错只摘掉它自己，不作废整表
* 监控面板 —— 同一份定义既当体检判据，将来也当建表脚本

截图读数四列（「数据整理」+ 三个拆数公式）的定义在 `readout.py`：它们不是
巡查列（机器不读不写、写回的类型闸不管它们），但每张表都必须有，所以
`schema_problems` 和 `diff` 在这里一起核对——缺了、错了只提醒，不拦巡查。

从 `cli.py` 挪进包里，是因为面板要用它，而 `cli` 反过来 import 包——
留在 cli 里就是循环依赖。挪动只改了位置，逻辑一行没动，
`cli._expected_schema` 这些名字仍然指向这里（旧测试照常绿）。
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from . import readout, runner
from .config import Settings


# 飞书多维表格字段类型码 → 界面上的叫法。体检报错时把数字翻译成人话。
FIELD_TYPE_NAMES = {
    1: "文本", 2: "数字", 3: "单选", 4: "多选", 5: "日期", 7: "复选框",
    11: "人员", 13: "电话号码", 15: "超链接", 17: "附件", 18: "单向关联",
    19: "查找引用", 20: "公式", 21: "双向关联", 22: "地理位置", 23: "群组",
    1001: "创建时间", 1002: "最后更新时间", 1003: "创建人", 1004: "修改人",
    1005: "自动编号",
}


def type_name(code) -> str:
    return FIELD_TYPE_NAMES.get(code, f"未知类型 {code}")


def expected_schema(settings: Settings) -> list[tuple]:
    """每一列的期望配置：(列名, 允许的类型码, 类型的人话, 必备选项, 备注)。

    「表面对了，内在配置没对」通常就死在类型上：列名一字不差，
    但「最近检查时间」建成了系统的「最后更新时间」类型（机器写不进去），
    或「评论状态」建成了单选（机器按多选合并写入会整批失败）。
    这张清单就是 docs/表结构.md 的机器可执行版。
    """
    f = settings.fields
    statuses = [runner.STATUS_OK, runner.STATUS_GONE,
                runner.STATUS_FAILED, runner.STATUS_SKIPPED]
    return [
        # —— 人工维护 ——
        (f.link, (1,), "文本", None,
         "别建成「超链接」字段——它会规范化链接，可能吞掉小红书短链里的 token"),
        (f.publish_time, (5,), "日期", None,
         "要手填的普通日期字段；建成「创建时间」类型拿到的是建行时间，不是发布时间"),
        (f.seed_keywords, (4, 1), "多选或文本", None,
         "文本列时用顿号/逗号/分号分隔多个词"),
        (f.negative_keywords, (4, 1), "多选或文本", None,
         "负面词 + 竞品词，格式同「评论关键词」；留空的行完全不做负面判定"),
        (f.monitoring, (7,), "复选框", None, None),
        (f.queued, (7,), "复选框", None, None),
        # —— 机器写入 ——
        (f.platform, (3, 1), "单选或文本", ["小红书", "抖音"], None),
        (f.comment_count, (2,), "数字", None, None),
        (f.previous_comment_count, (2,), "数字", None, None),
        (f.count_observed_at, (5,), "日期", None,
         f"机器写：「{f.comment_count}」那个数是哪一刻量到的。只在这一轮真的量到评论数时写；"
         f"「{f.last_updated}」巡查失败的轮次也会推进，不能代替它。普通日期字段。"
         "给下游数据仓库用，老表缺了不算问题（见 downstream_columns）"),
        (f.surge_time, (5,), "日期", None,
         "普通日期字段。机器只在**第一次**判定起量时写一次，之后不再改；"
         "手工清空这一格就等于让它重新计一次"),
        (f.eval_baseline_count, (2,), "数字", None,
         "机器写：评估中的帖发布满 48 小时后记下的评论数基线，每 24 小时拿新评论数"
         "和它比，涨不到 10 条判无水花。手工清空 = 让机器下一轮重新记"),
        (f.eval_baseline_time, (5,), "日期", None,
         "机器写：上面那个基线是什么时候记的。普通日期字段，不能用「最近检查时间」代替——"
         "巡查失败的轮次也会推进那一格"),
        (f.throttle_baseline, (2,), "数字", None,
         "机器写：打「疑似限流」时记下掉量前的评论数；评论数回到它的 80% 以上，机器自己"
         "摘「疑似限流」并把这一格写回 0。没这一列，机器打的疑似限流只能人摘"),
        (f.pinned_status, (3,), "单选", settings.pin_status.machine_written(),
         "机器直接覆盖写入当前状态；抖音行不写这一列"),
        (f.comment_status, (3,), "单选", settings.comment_status.machine_written(),
         "机器直接覆盖写入当前状态（待评论等旧值会被覆盖）"),
        (f.comment_digest, (1,), "文本", None, None),
        (f.comment_records, (1,), "文本", None,
         f"机器写：「{f.comment_digest}」的机器可读版（一行 JSON：每条评论的平台评论 ID、"
         "发布时刻、作者 / 置顶 / 命中关键词标记、赞数、父评论 ID、截短的正文，和这一页是"
         "哪一刻看到的），给下游数据仓库用，不带昵称。普通文本字段，别手改。"
         "老表缺了不算问题（见 downstream_columns）"),
        (f.comment_split_status, (1,), "文本", None,
         "机器写（W-66）：这一行有没有填「评论关键词」按 D-155 拆出素人与路人（已拆分 / 分不出）。"
         "给下游数据仓库用，老表缺了不算问题（见 downstream_columns）"),
        (f.seen_comment_count, (2,), "数字", None,
         "机器写（W-66）：本轮实际看到并去重后的评论条数（含露出的楼中楼及开启多翻页后的额外页）。"
         "给下游数据仓库用，老表缺了不算问题（见 downstream_columns）"),
        (f.seeded_comment_count, (2,), "数字", None,
         "机器写（W-66）：本轮可见评论中命中「评论关键词」的素人条数；没填关键词的行不写。"
         "给下游数据仓库用，老表缺了不算问题（见 downstream_columns）"),
        (f.passerby_comment_count, (2,), "数字", None,
         "机器写（W-66）：本轮可见评论中排除命中「评论关键词」与贴主后的路人条数；没填关键词的行不写（不算路人）。"
         "给下游数据仓库用，老表缺了不算问题（见 downstream_columns）"),
        (f.author_comment_count, (2,), "数字", None,
         "机器写（W-66）：本轮可见评论中未命中「评论关键词」的贴主自评/回复条数；没填关键词的行不写。"
         "给下游数据仓库用，老表缺了不算问题（见 downstream_columns）"),
        (f.negative_status, (3,), "单选", settings.negative_status.machine_written(),
         "由「负面词」命中驱动，机器直接覆盖；没填负面词的行不碰这一列"),
        (f.negative_digest, (1,), "文本", None, None),
        (f.traffic_status, (4,), "多选", settings.tags.machine_written(),
         "机器按多选合并写入——建成单选会让写回整批失败"),
        (f.refresh_status, (3, 1), "单选或文本", statuses, None),
        # —— 蓝词三件套（人机共用）+ 蓝词来源（机器写）——
        (f.blue_words, (4,), "多选", None,
         "还没抓到过蓝词时每轮扫、抓到一次就停，到爆贴、到大爆各再扫一次；"
         "扫到的新词追加进来（只加不减），选项跟着词自动出现；人工也能填"),
        (f.blue_word_shot, (3,), "单选", settings.blue_word_shot.all_options(),
         "只在爆贴（含大爆）以上扫到蓝词时机器翻成「未截图」；"
         "运营截完图放进「蓝词图片」后手动改回「已截图」"),
        (f.blue_word_images, (17,), "附件", None,
         "机器不写，运营放蓝词截图"),
        (f.blue_word_sources, (1,), "文本", None,
         "机器写，只追加：每个蓝词出自哪条评论、什么时候扫到的。行首的"
         "「【档位】」是爆贴/大爆复扫的账，别手改；整格清空 = 按「流量状态」重新记账"),
        (f.failure_reason, (1,), "文本", None, None),
        (f.last_updated, (5,), "日期", None,
         "必须是普通「日期」字段——建成系统的「最后更新时间」类型机器写不进去，"
         "而且任何人工编辑都会刷新它，分层刷新的节奏会被打乱"),
        (f.alive_confirmed, (7,), "复选框", None, None),
        (f.consecutive_failures, (2,), "数字", None, None),
        # —— 数据整理基线（机器写）——
        (f.collation_status, (3,), "单选", settings.collation_status.machine_written(),
         f"评论数比「{f.collation_source}」那一刻涨了一大截时机器写「"
         f"{settings.collation_status.stale}」；重新截图整理后机器自己改回「"
         f"{settings.collation_status.fresh}」，不用人改"),
        (f.collation_comments, (2,), "数字", None,
         "机器写：这份数据整理对应的评论数基线。手工清空 = 让机器下一轮重新记"),
        (f.collation_interactions, (2,), "数字", None,
         "机器写：基线记的是哪一份整理（那一份的互动量），换了一份整理会自动重记"),
        (f.resolved_id, (1,), "文本", None,
         "机器写：短链展开出来的作品 / 笔记 ID（带着当时那条链接），之后直接按 ID 刷、"
         "不用每轮展开；换了链接会自动作废重写。贴的是完整链接的行不写"),
    ]


def downstream_columns(settings: Settings) -> tuple[str, ...]:
    """只给下游（数据仓库）读的机器列：`评论数观测时间`、`评论区明细`，以及 W-66 的
    五列读者评论拆分（拆分状态加四个计数，见下面返回值）。

    它们和别的机器列有一处不一样：**老表缺了不算问题**。巡查、判定、运营看的
    每一格都不靠它们，缺了只是下游少几样更准的东西——为这个把每张老表的体检
    都染红、催运营挨个去点，不值得。所以：

    * `schema_problems`（体检、面板项目卡的红绿）缺了不报；建了但类型不对照报
      ——那种列每一轮都会被写回的类型闸摘掉、把退出码染红，得让人知道；
    * `diff`（「补齐缺的列」要建哪些）照样列出来：想要就点一次，一起建上；
    * 新建的表自带（它们在 `expected_schema` 里）。
    """
    f = settings.fields
    return (
        f.count_observed_at,
        f.comment_records,
        f.comment_split_status,
        f.seen_comment_count,
        f.seeded_comment_count,
        f.passerby_comment_count,
        f.author_comment_count,
    )


def downstream_missing(settings: Settings, meta) -> list[str]:
    """下游用的那几列里，这张表还没建的。"""
    return [name for name in downstream_columns(settings) if name not in (meta or {})]


def downstream_note(missing) -> str:
    """缺下游列时说的那一句（doctor 和运行日志共用）。空清单返回空串。"""
    if not missing:
        return ""
    return (f"ℹ 给下游数据仓库用的列还没建：{'、'.join(missing)}。不影响巡查，这几格不写而已；"
            "想要的话在面板下面「加表 / 改配置」那一节的「owner 用的设置」里点这张表的「补齐缺的列」，一次就建上")


def search_columns(settings: Settings) -> list[tuple]:
    """搜索可见用的列，形状同 `expected_schema` 的一行。现在只有运营填的那一列。

    这是第三种列（另两种：巡查列、只给下游用的列），**跟着这张表的「搜索检查」
    开关走**（`settings.search_check`，登记表里那个复选框，见 registry.apply_overrides）：

    * 开关关着（默认）：缺了不报、「补齐缺的列」不建、新建的表不带——没开的表
      看不出多了一个功能。直接加进 `expected_schema` 的话，每张老表的体检都会多
      一条「缺列」，随手点一次「补齐缺的列」就把它建到所有表上。
    * 开关开着：缺了要报（没有它一个词都查不了）、「补齐缺的列」会建、类型不对照报。

    所以 `schema_problems` 和 `diff` 要拿到**这张表自己的** Settings（面板的项目卡、
    doctor、「补齐缺的列」都是）；拿全局那份就等于开关永远关着。

    「搜索关键词」是**整张表**的词表（2026-11-16 负责人定）：这张表所有行里写过的词
    合起来算，每个词拉前几页，再拿这张表所有发布帖去对（见 visibility.intake）。

    机器写结果的那几列（搜索可见 / 搜索排名 / 搜索检查时间 / 搜索明细）还没有：
    试跑（visibility.py）一个字都不往表里写，等试跑有了结论再定。
    """
    f = settings.fields
    return [
        # 多选排前面：「补齐缺的列」建的是空的多选（和投流维护那三列一样，选项填的时候
        # 自己长出来，建列不用先定选项）。手工建成文本列也认。
        (f.search_keywords, (4, 1), "多选或文本", None,
         "运营填：这张表要查的全部词（多选，或者文本里用逗号 / 顿号隔开，空格不算隔开）。"
         "词是整张表的，不是这一行的：每行填一样的，或者只填一行，都行。"
         "只有开了「搜索检查」的表才用得上"),
    ]


def _search_problems(settings: Settings, meta: dict) -> list[str]:
    if not getattr(settings, "search_check", False):
        return []
    problems: list[str] = []
    for name, allowed, type_label, _options, _note in search_columns(settings):
        info = (meta or {}).get(name)
        if info is None:
            problems.append(
                f"这张表开了「搜索检查」，但缺「{name}」这一列——没有它一个词都查不了。"
                "巡查不受影响；在面板下面「加表 / 改配置」那一节的「owner 用的设置」里点这张表的「补齐缺的列」就能建上"
                f"（或者在飞书里手工加一列同名的{type_label.split('或')[0]}列）。")
        elif info.get("type") not in allowed:
            problems.append(
                f"「{name}」的字段类型是「{type_name(info.get('type'))}」，"
                f"需要「{type_label}」——搜索可见读不了这一列。巡查不受影响。")
    return problems


# 这些 ui_type 和普通数字/文本共用类型码（2/1），但写入行为完全不同：
# 评分字段封顶 5 星，写 like_count=3000 会失败或被截断。光看类型码抓不到。
EXOTIC_UI_TYPES = {"Progress": "进度", "Currency": "货币",
                    "Rating": "评分", "Barcode": "条码"}


def schema_problems(settings: Settings, meta: dict) -> list[str]:
    """按期望 schema 逐列核对 fields_meta 的结果，返回人话问题清单。

    独立成纯函数：doctor 调用它，测试也能直接喂假 meta 驱动。
    """
    f = settings.fields
    problems: list[str] = []
    missing_required: list[str] = []
    missing_optional: list[str] = []
    # 这几列的写入有选项守卫（流量状态走 merge 过滤，评论状态/置顶状态
    # 写前核对选项清单）：缺选项会被安全跳过。其余带选项要求的列
    # （平台/巡查状态）是直写字符串，没有写侧守卫，缺选项的后果是
    # 写回可能失败——两种情况的文案必须如实区分。
    filtered_columns = {f.traffic_status, f.comment_status, f.negative_status,
                        f.pinned_status, f.blue_word_shot, f.collation_status}
    downstream = downstream_columns(settings)
    for name, allowed, type_label, required_options, note in expected_schema(settings):
        info = meta.get(name)
        if info is None:
            if name in downstream:
                continue      # 只给下游用的列：老表缺了不算问题（见 downstream_columns）
            # 缺链接/巡查开关机器一行都读不出来；缺最近检查时间分层刷新
            # 失去依据，每轮 sweep 都会全表重刷烧钱——这三列单独点名。
            (missing_required if name in (f.link, f.monitoring, f.last_updated)
             else missing_optional).append(name)
            continue
        if info["type"] not in allowed:
            hint = f"。{note}" if note else ""
            problems.append(
                f"「{name}」的字段类型是「{type_name(info['type'])}」，"
                f"需要「{type_label}」——列名对了但类型不对，"
                f"机器会读不到或写不进这一列{hint}"
            )
            continue
        ui = info.get("ui_type") or ""
        if ui in EXOTIC_UI_TYPES:
            problems.append(
                f"「{name}」是「{EXOTIC_UI_TYPES[ui]}」字段——它和普通"
                f"「{type_label}」共用类型码，但写入行为不同（评分封顶 5 星、"
                f"进度按百分比），请换成普通「{type_label}」"
            )
            continue
        # 类型对了再看选项。零选项的选择列 options 可能是 [] 也可能整个
        # 缺 options 键（API 行为未验证）——既然类型已确认是单选/多选，
        # 一律按「已建选项清单」对待，缺键当成空清单，别放行。
        if required_options and info["type"] in (3, 4):
            missing = [v for v in required_options if v not in (info["options"] or [])]
            if missing:
                if name in filtered_columns:
                    problems.append(
                        f"「{name}」缺这些选项，请先在飞书里手工建好：{'、'.join(missing)}。"
                        f"机器要写它们，没建就会被跳过（不会误写，但对应判定等于没生效）。"
                    )
                else:
                    problems.append(
                        f"「{name}」缺这些选项，请先在飞书里手工建好：{'、'.join(missing)}。"
                        f"机器写这一列时**不做选项过滤**，缺选项可能让该行整行写回失败。"
                    )
    if missing_required:
        problems.append(
            f"表里缺必备列：{'、'.join(missing_required)}——"
            f"缺「{f.link}」「{f.monitoring}」机器一行都读不出来；"
            f"缺「{f.last_updated}」分层刷新失去依据，每轮 sweep 都会全表重刷烧钱"
            "（sweep 会拒跑）。列名要和 config.py 逐字一致（含空格和标点）。"
        )
    if missing_optional:
        problems.append(
            f"表里缺这些列（列名要和 config.py 逐字一致）：{'、'.join(missing_optional)}。"
            "机器列没建会被自动跳过（不会写坏表），但对应的数据就落不下来。"
        )
    problems.extend(_search_problems(settings, meta))
    problems.extend(_readout_problems(meta))
    gaps = [c.name for c in _maintenance_missing(meta)]
    if gaps:
        problems.append(
            f"投流维护的列缺了：{'、'.join(gaps)}。人工列，巡查不受影响；在面板下面「加表 / 改配置」那一节的「owner 用的设置」里"
            "点这张表的「补齐缺的列」就能建上（空的多选，选项填的时候自己长出来）。")
    business = [c.name for c in _business_missing(meta)]
    if business:
        problems.append(
            f"标准业务列缺了：{'、'.join(business)}。人工列，机器不读不写、巡查不受影响；"
            "表要统一，在面板下面「加表 / 改配置」那一节的「owner 用的设置」里点这张表的「补齐缺的列」就能建上。表里有叫法相近的列"
            "（比如用的是「正文」不是「文案」），补齐时会先问你改名还是另建。")
    boost = [c.name for c in _boost_missing(meta)]
    if boost:
        problems.append(
            f"投流和封面文案的列缺了：{'、'.join(boost)}。人工列，机器不写、巡查不读（策略面板只读其中几列），巡查不受影响；"
            "在面板下面「加表 / 改配置」那一节的「owner 用的设置」里点这张表的「补齐缺的列」就能建上。")
    return problems


# ---------- 截图读数四列：每张表都必须有，但只提醒、不拦巡查 ----------
#
# 定义在 readout.py。和上面的巡查列分开核对，因为后果不是一个量级：巡查列
# 缺了、错了，机器读不到或写不进；这四列机器一个字都不碰，缺了只是截图里
# 的数读不出来。所以文案里要说清「巡查不受影响」，别让人以为监控停了。


def _readout_note(column: readout.Column) -> str:
    # 公式列的这句话以公式本身结尾，**后面不能再接句号**——人会整段复制去粘。
    if column.formula:
        return ("手填的数不会跟着截图自动更新。改类型会动这一列已有的数据，"
                f"面板不代劳——在飞书里把它改成公式：{column.formula}")
    return ("三个拆数公式读的就是这一列的文字。改类型会动这一列已有的数据，"
            "面板不代劳，去飞书里改。")


def _readout_diff(meta) -> tuple[list, list, list]:
    """四列逐列核对 → (缺的列, 类型不对的, 公式对不上的)。`diff` 和
    `schema_problems` 都从这里取，两边对这四列的判断不会漂。"""
    missing: list[MissingColumn] = []
    wrong_types: list[WrongType] = []
    wrong_formulas: list[WrongFormula] = []
    for column in readout.COLUMNS:
        info = (meta or {}).get(column.name)
        if info is None:
            missing.append(MissingColumn(
                name=column.name, type_code=column.type_code,
                type_label=column.type_label, formula=column.formula,
                needs=column.needs, accepts=(column.type_code,)))
            continue
        if info.get("type") != column.type_code:
            wrong_types.append(WrongType(
                column=column.name, actual=type_name(info.get("type")),
                expected=column.type_label, note=_readout_note(column)))
            continue
        # 公式内容只在读得到、比得了的时候比（见 readout.formula_differs）。
        if column.formula and readout.formula_differs(info.get("formula"),
                                                      column.formula):
            wrong_formulas.append(WrongFormula(
                column=column.name, actual=info.get("formula") or "",
                expected=column.formula))
    return missing, wrong_types, wrong_formulas


# ---------- 投流维护三列：人工列，体检只看在不在 ----------
#
# 2026-10-10 加进标准模板，纯人工：巡查不读不写；策略面板只读（块①②，之后块③）
# 「维护情况」「维护时间」认投流记录（xhsearch/boosts.py）。起初只进了建表模板，体检和
# 「补齐缺的列」都不管它们——结果新加进来的老表缺这三列没人发现（运营反馈）。
# 现在和截图读数四列一样：每张表都该有，缺了体检会说、面板一键能补。
# 只看在不在，**不看类型和选项**：选项是运营填的时候自己长出来的，类型
# 哪天他们觉得日期更顺手改了，也不是机器该拦的事。
# 「维护情况」的提示照运营实际的写法（2026-11-15 改）：投了流就填「月/日🍟」。
# 以前这里写的是「准备投流 / 已投流」，而表里实际填的、下游数据仓库认得出是
# 哪天投的，都是带日期的那种——照旧提示填的人会填成认不出日期的写法。
MAINTENANCE_COLUMNS = (
    ("维护情况", "投了流就填「月/日🍟」，如 9/16🍟"),
    ("维护时间", "投流的时间"),
    ("维护效果", "投流后 12 小时的曝光量增长情况"),
)
_MULTI = 4


def _maintenance_missing(meta) -> list[MissingColumn]:
    return [MissingColumn(
                name=name, type_code=_MULTI, type_label="多选",
                note=f"人工列（{hint}），机器不写、巡查不读（策略面板只读其中几列）；建成空的多选，"
                     "填的时候飞书自动加选项")
            for name, hint in MAINTENANCE_COLUMNS if name not in (meta or {})]


# ---------- 标准业务列：人工列，体检只看在不在 ----------
#
# XIWU表里机器不读不写的那些列（素人编号、随贴评论……）。以前只有
# 「直接新建一张」会建，接管来的老表缺了体检不说、「补齐缺的列」也不建——
# 可表是要求统一的（2026-12-01 负责人定）：新建能建齐的，补齐也要补得齐。
# 所以和投流维护三列一样：缺了体检提醒（巡查不受影响），面板一键能补。
# 只看在不在，**不看类型**：机器不读这些列，类型是运营的事。
#
# ⚠️ 「标准」以线上在跑的表为准，不以XIWU模板为准。第一版把XIWU模板（2026-09）
# 的十四列全当标准，上线一看TUGE_phase1、SPX、BJS-成人款一直正常跑的表
# 报的缺列一模一样——是模板和线上对不上，不是表缺列。对过 truth-vault 的映射
# （mappings/*.yaml，2026-12-01，linkcheck 在巡查的 11 张表）：
#   * 11 张全有：素人编号、方向、随贴评论、相关截图；
#   * 线上两套叫法并存，每张表恰好有其中一个：文案 / 笔记内容、内容配图 / 笔记配图、
#     评论配图 / 随贴评论配图（ANSHEN、BJS、HATHERINE、SPX、TUGE用后一个）。
#     两个都认（`aliases`），**不让人改名**——truth-vault 的夜里同步按各表自己的
#     列名映射，改了名那边就对不上了；
#   * 笔记状态 10/11 张有，负责人定算标准（2026-12-01；XIWU_phase1缺它，会被报出来）；
#   * 父记录（9/11）负责人定不算；已删除评论留底（1）、发布截图（3）、找人备注、作者、
#     评论的素人编号（0）线上基本没有。这几列只留在新建表的模板里
#     （TEMPLATE_ONLY_COLUMNS）：体检不查、补齐不建。
#
# 定义只有这一份：建表模板（provision.FULL_LAYOUT）按名字引用这里。

TEXT, NUMBER, SINGLE, MULTI, DATE, CHECKBOX, ATTACHMENT, LINK, FORMULA = (
    1, 2, 3, 4, 5, 7, 17, 18, 20)


@dataclass(frozen=True)
class BusinessColumn:
    """一列机器**完全不读不写**的业务列。选项为空 = 建成空的选择列，运营
    往里填的时候飞书会自动加选项（作者这类每个项目都不一样的词）。"""

    name: str
    type_code: int
    options: tuple = ()
    # 单向关联到**本表**（「父记录」）。property 里要填 table_id，新建表时
    # table_id 要等表建出来才有——所以这种列不能跟着 create_table 一次带上，得建完再补。
    self_link: bool = False
    # 公式列。公式按列名引用别的列（[最近检查时间]），那些列得先存在，
    # 所以同样是建完再补。飞书的 POST fields 只会追加到末尾，这两种列
    # 在新表里会排在最后，而不是XIWU表里的位置——顺序在视图里拖一下就好。
    formula: str = ""
    # 线上另一套表里的叫法：表里有其中一个就算有这一列（不缺、不建、不问改名）。
    aliases: tuple = ()
    # 数字列的显示格式（飞书的 formatter）。空 = 默认整数（_CREATE_PROPERTY）。
    formatter: str = ""
    # 谁填、填什么（一句话，进 MissingColumn.note）。
    hint: str = ""

    @property
    def deferred(self) -> bool:
        return self.self_link or bool(self.formula)

    def present_in(self, meta) -> bool:
        return any(name in (meta or {}) for name in (self.name, *self.aliases))


# 「方向」：执行发帖时填。2026-12 起面板**只读**它（数据大库按它筛、排、导出，策略面板清单②多一列，
# 见 summary.DIRECTION_NAMES：这个名字、它的 aliases、下面 COLUMN_ALIASES 里的叫法），从不写；
# 别的业务列照旧不读不写。
DIRECTION_COLUMN = "方向"

# 每张表都该有的：体检查、补齐建（缺了建的是第一个名字，XIWU那套）。
BUSINESS_COLUMNS: tuple = (
    BusinessColumn("素人编号", TEXT),
    BusinessColumn("笔记状态", MULTI, ("已发布", "重点关注⭐️", "控评&置顶✅",
                                      "已投流，等回收数据", "待回复", "待删除竞品评论")),
    BusinessColumn(DIRECTION_COLUMN, SINGLE, ("流量贴", "产品贴")),
    BusinessColumn("内容配图", ATTACHMENT, aliases=("笔记配图",)),
    BusinessColumn("文案", TEXT, aliases=("笔记内容",)),
    BusinessColumn("随贴评论", TEXT),
    BusinessColumn("评论配图", ATTACHMENT, aliases=("随贴评论配图",)),
    # 「数据整理」上的 AI 捷径读的就是这一列。以前它算普通业务列、补齐不建，
    # 结果老表补出了「数据整理」，捷径却没有图可读。
    BusinessColumn(readout.SCREENSHOT_COLUMN, ATTACHMENT),
)
# 只在XIWU模板里有、线上不是每张表都有的：新建表照建，体检不查、补齐不建（见上）。
TEMPLATE_ONLY_COLUMNS: tuple = (
    BusinessColumn("已删除评论留底", ATTACHMENT),
    BusinessColumn("找人备注", TEXT),
    BusinessColumn("评论的素人编号", TEXT),
    BusinessColumn("发布截图", ATTACHMENT),
    BusinessColumn("作者", SINGLE),
    BusinessColumn("父记录", LINK, self_link=True),
)
BUSINESS_NAMES = tuple(c.name for c in BUSINESS_COLUMNS)


# ---------- 投流记录 + 封面文案：人工列，体检只看在不在 ----------
#
# 2026-12-07 负责人定（G-26，2026-12-10 精简为九列：投流 8 列 + 封面文案）：
# 每张表都该有。和投流维护三列、标准业务列一样：新建表带上，缺了体检提醒（巡查不受影响），面板一键能补。
# 只看在不在，**不看类型和选项**；巡查不读不写；策略面板只读（块①②，之后块③）
# 「开投时间」「投流结果」「投流平台」三列认投流记录（xhsearch/boosts.py），别的几列面板也不读。
# 「封面文案」由写作台导出时写（表里有这一列才写），面板只管把列建出来。
# 不并进 BUSINESS_COLUMNS：那边的「标准」是线上在跑的表本来就有的列（见上），
# 这九列是新定的，线上的表都还没有。2027 年的新表单可能会改这一组。
# 列名逐字照负责人定的，不认别的叫法（没有 aliases）。
COVER_COPY_COLUMN = "封面文案"
BOOST_COLUMNS: tuple = (
    BusinessColumn("投流预算", NUMBER, formatter="0.00", hint="项目负责人填"),
    BusinessColumn("投流人群", TEXT, hint="项目负责人填"),
    # 聚光分开记信息流、搜索（2026-12-10，材料 25 排的小修）：策略要分得清搜索是不是投出来的。
    # 「聚光」留着：一起投、分不开的，和以前填的。体检照旧不看选项，老表不提醒、不替人补（补选项是整列覆盖）。
    BusinessColumn("投流平台", SINGLE, ("聚光-信息流", "聚光-搜索", "聚光", "App 薯条", "PC 薯条"),
                   hint="执行投流的同事填"),
    BusinessColumn("开投时间", DATE, hint="执行投流的同事填"),
    BusinessColumn("开投时评论", NUMBER, hint="执行投流的同事填：开投那一刻的评论数"),
    BusinessColumn("投流消耗", NUMBER, formatter="0.00", hint="执行投流的同事填"),
    BusinessColumn("投流结果", SINGLE, ("跑完了", "没花完就停了", "没投上"),
                   hint="执行投流的同事填"),
    BusinessColumn("投流备注", TEXT, hint="执行投流的同事填"),
    BusinessColumn(COVER_COPY_COLUMN, TEXT, hint="写作台导出时自动写"),
)
BOOST_NAMES = tuple(c.name for c in BOOST_COLUMNS)

# 「下次检查时间」不是巡查列（机器不读不写，飞书自己算），公式在
# provision.next_check_formula（要按这张表的刷新频率拼）。
NEXT_CHECK_COLUMN = "下次检查时间"
# 同一列在老表里的另一个叫法：运营自己建过一列「下次巡查时间」。只有它的表，
# 以前判成「表里没有这一列」就跳过，那一列一直按默认 72 小时报下次时间。
# 新建的表仍然叫「下次检查时间」；两个名字都在的表，认前一个，另一个见
# provision.next_check_shadows——TUGE那张表就是两列都在，机器换的是「下次检查时间」，
# 运营看的是「下次巡查时间」，看上去就像改了频率没生效。
NEXT_CHECK_ALIASES = (NEXT_CHECK_COLUMN, "下次巡查时间")


def _business_missing(meta) -> list[MissingColumn]:
    out = []
    for column in BUSINESS_COLUMNS:
        if column.present_in(meta):
            continue
        note = ("人工列，机器不读不写；单向关联到本表自己" if column.self_link
                else "人工列，机器不读不写")
        out.append(MissingColumn(
            name=column.name, type_code=column.type_code,
            type_label=type_name(column.type_code), options=list(column.options),
            note=note, self_link=column.self_link))
    return out


def _boost_missing(meta) -> list[MissingColumn]:
    return [MissingColumn(
                name=c.name, type_code=c.type_code, type_label=type_name(c.type_code),
                options=list(c.options), formatter=c.formatter,
                note=f"人工列（{c.hint}），机器不写、巡查不读（策略面板只读其中几列）")
            for c in BOOST_COLUMNS if not c.present_in(meta)]


def standard_names(settings: Settings) -> set:
    """标准表里会出现的全部列名：巡查列、搜索列、截图读数、投流维护、业务列
    （连只在模板里的那几列）、投流记录 + 封面文案、「下次检查时间」和它的老叫法。

    认「近似列名」时，这些名字**不当候选**：表里有「评论配图」没有「内容配图」，
    不能把「评论配图」当成「内容配图」改名——它自己就是一列标准列。
    搜索列不看开关：开关关着的表里那一列也是标准列，不是写歪了的什么。"""
    names = {row[0] for row in expected_schema(settings)}
    names.update(row[0] for row in search_columns(settings))
    names.update(readout.NAMES)
    names.update(name for name, _hint in MAINTENANCE_COLUMNS)
    for column in (*BUSINESS_COLUMNS, *TEMPLATE_ONLY_COLUMNS, *BOOST_COLUMNS):
        names.add(column.name)
        names.update(column.aliases)
    names.update(NEXT_CHECK_ALIASES)
    return names


# ---------- 近似列名：表里有一列「正文」，缺的是「文案」 ----------
#
# 补齐是按列名逐字比的。老表里同一样东西常常叫法不同（「正文」「笔记内容」
# 之于「文案」，「达人」之于「作者」，「随帖评论」之于「随贴评论」），照缺的
# 直接建，表里就成了两列、一列有数一列空着。所以建之前先认一遍：缺的那一列
# 在表里有没有名字相近的。认出来的**不自动做任何事**，由人选改名、另建还是先不动。
#
# 认法从严到宽，一列只配一个：
#   1. 去掉空格、标点、表情、大小写、全半角、「帖/贴」之后一模一样；
#   2. 在下面这张别名表里；
#   3. 一个名字整个包含另一个（「文案（终稿）」之于「文案」）；
#   4. 字面很像（错一个字：「评论关健词」）。
# 宽的几档会认错，所以只是「建议」——页面上让人确认，从不自己改。

COLUMN_ALIASES = {
    # 「笔记内容」「笔记配图」「随贴评论配图」不在这里：那是线上另一套表的标准叫法，
    # 直接算有（BusinessColumn.aliases），不问改名。
    "文案": ("正文", "笔记正文", "笔记文案", "帖子正文", "帖子内容",
            "内容", "文案内容", "内容文案"),
    "素人编号": ("编号", "素人ID", "博主编号", "达人编号", "账号编号", "KOC编号"),
    "作者": ("达人", "博主", "达人昵称", "博主昵称", "作者昵称", "账号昵称", "发布账号"),
    "随贴评论": ("跟评", "随评", "评论文案", "随贴评论文案"),
    "评论的素人编号": ("评论素人编号", "评论人编号", "评论账号编号"),
    "内容配图": ("配图", "图片", "内容图片", "笔记图片"),
    "评论配图": ("评论图片",),
    "发布截图": ("发布后截图", "发帖截图"),
    "相关截图": ("截图", "数据截图", "后台截图", "后台数据截图"),
    "笔记状态": ("状态", "帖子状态", "内容状态"),
    DIRECTION_COLUMN: ("内容方向", "笔记方向", "帖子方向"),
    "找人备注": ("备注",),
    "已删除评论留底": ("删评留底", "删除评论留底", "已删评论留底"),
    "反馈链接": ("链接", "笔记链接", "帖子链接", "发布链接", "作品链接", "视频链接"),
    "发布时间": ("发帖时间", "发布日期", "发文时间"),
}


def _name_key(name: str) -> str:
    """比较用的列名：全半角归一、小写、帖→贴，只留字母数字和汉字。"""
    text = unicodedata.normalize("NFKC", str(name)).lower().replace("帖", "贴")
    return "".join(ch for ch in text if ch.isalnum())


def _similarity(wanted: str, existing: str) -> int:
    """`existing` 像不像 `wanted`：0 = 不像，分越高越像（只用来排先后）。"""
    a, b = _name_key(wanted), _name_key(existing)
    if not a or not b:
        return 0
    if a == b:
        return 100
    if b in {_name_key(x) for x in COLUMN_ALIASES.get(wanted, ())}:
        return 90
    if len(a) >= 2 and a in b:
        return 70
    # 投流那九列是「投流 / 开投 / 封面 + 通用词」：表里一列「备注」「预算」「封面」
    # 多半是别的东西，不能拿去改名成「投流备注」「投流预算」「封面文案」。
    if len(b) >= 2 and b in a and wanted not in BOOST_NAMES:
        return 60
    if min(len(a), len(b)) >= 3 and SequenceMatcher(None, a, b).ratio() >= 0.8:
        return 50
    return 0


def similar_columns(missing: list, meta, reserved) -> dict:
    """缺的列 → 表里名字相近的那一列（列名）。**纯函数。**

    `reserved` 是标准列名（`standard_names`）：它们自己就是标准列，不当候选。
    一列只配一个：同一列「正文」既像「文案」又像别的，给最像的那个；
    分数一样时按缺列的先后。"""
    names = [str(n) for n in (meta or {}) if n not in reserved]
    pairs = []
    for order, column in enumerate(missing):
        for position, name in enumerate(names):
            score = _similarity(column.name, name)
            if score:
                pairs.append((-score, order, position, column.name, name))
    taken_missing: set = set()
    taken_existing: set = set()
    out: dict = {}
    for _score, _order, _pos, wanted, name in sorted(pairs):
        if wanted in taken_missing or name in taken_existing:
            continue
        out[wanted] = name
        taken_missing.add(wanted)
        taken_existing.add(name)
    return out


def _readout_problems(meta) -> list[str]:
    missing, wrong_types, wrong_formulas = _readout_diff(meta)
    problems: list[str] = []
    if missing:
        names = [c.name for c in missing]
        tail = (f"（「{readout.DATA_COLUMN}」建完还要在飞书里挂一次 AI 字段捷径，"
                "建完会告诉你怎么挂）" if readout.DATA_COLUMN in names else "")
        problems.append(
            f"截图读数的列缺了：{'、'.join(names)}。这四列每张表都要有——巡查不受影响，"
            "但截图里的曝光 / 阅读 / 互动读不出来。在面板下面「加表 / 改配置」那一节的「owner 用的设置」里点这张表的"
            f"「补齐缺的列」就能建上{tail}。")
    for wrong in wrong_types:
        problems.append(
            f"截图读数：「{wrong.column}」的字段类型是「{wrong.actual}」，"
            f"要的是「{wrong.expected}」。{wrong.note}")
    for gap in wrong_formulas:
        problems.append(
            f"截图读数：「{gap.column}」的公式和标准的对不上，拆出来的数可能不对。"
            f"在飞书里把公式整段换成：{gap.expected}（现在是：{gap.actual}）")
    return problems


def options_from_meta(meta, column: str):
    """从 fields_meta 的结果里取某列的选项清单，语义与旧 list_field_options 一致：
    None = 查不到别过滤（元数据整体读不到、或列不存在）；
    []   = 列存在但不是选择类字段，机器值全拦（写文本列本来就写不进多选列表）。
    """
    if meta is None or column not in meta:
        return None
    options = meta[column]["options"]
    return options if options is not None else []


# ---------- 建列：把同一份定义翻译成飞书的请求体 ----------
#
# `expected_schema` 本来就是「这张表应该长什么样」的唯一真相，`doctor` 拿它
# 做体检判据。这一段把它再用一次，当建表脚本——同一份定义两个用途，不会漂移。
#
# 「允许的类型码」是个元组（比如 `(4, 1)` = 多选或文本都行），建列时得挑一个。
# 挑**第一个**：那是文档里推荐的那种，也是 `_expected_schema` 里排在前面的原因。

# 类型码 → 建列时要带的 property。缺了它飞书会用默认值，而默认值不一定是
# 我们要的（数字默认带小数、日期默认带时间）。
_CREATE_PROPERTY = {
    2: {"formatter": "0"},                       # 数字：整数
    5: {"date_formatter": "yyyy/MM/dd HH:mm"},   # 日期：要到分钟，巡查时间靠它
}


def create_field_body(name: str, type_code: int, options=None, *,
                      formula: str = "", formatter: str = "") -> dict:
    """一列 → `POST .../fields` 的请求体。

    选择类字段（单选 3 / 多选 4）**连选项一起建**：新建的列没有存量数据，
    带着选项一次建完是纯追加、零风险，比「先建空列再补选项」少一整类问题
    （补选项对已有列是整体覆盖，见 feishu.add_field_options）。

    公式列（20）带上 `formula_expression`。公式按 `[列名]` 引用别的列，被引用
    的列得先存在——所以公式列总是等别的列建完再建（见 provision）。

    `formatter` 只给数字列（2）用，换掉默认的整数格式（金额要两位小数：「0.00」）。
    """
    body: dict = {"field_name": name, "type": type_code}
    prop = dict(_CREATE_PROPERTY.get(type_code) or {})
    if type_code == 2 and formatter:
        prop["formatter"] = formatter
    if type_code in (3, 4) and options:
        prop["options"] = [{"name": value} for value in options]
    if type_code == 20 and formula:
        prop["formula_expression"] = formula
    if prop:
        body["property"] = prop
    return body


@dataclass
class MissingColumn:
    name: str
    type_code: int
    type_label: str
    options: list = field(default_factory=list)
    note: str = ""
    # 公式列的标准公式（截图读数那三列）。
    formula: str = ""
    # 建它之前得先在的列：这一批里它们没建成，这一列就不硬建（见 build_missing）。
    needs: tuple = ()
    # 单向关联到本表自己（「父记录」）：建的时候要带上这张表的 table_id。
    self_link: bool = False
    # 表里一列别的名字的列改名过来顶替它，那一列得是这几种类型（机器才读得到、
    # 写得进）。空 = 什么类型都行：人工列（投流维护、业务列）只看在不在。
    accepts: tuple = ()
    # 巡查列（机器要读写的）。别的列改名过来顶替它，机器就开始按它读写。
    machine: bool = False
    # 数字列的显示格式（见 create_field_body）。空 = 默认整数。
    formatter: str = ""

    def body(self, table_id: str = "") -> dict:
        if self.self_link:
            if not table_id:
                raise ValueError(f"「{self.name}」关联的是本表，建它要知道 table_id")
            return {"field_name": self.name, "type": self.type_code,
                    "property": {"table_id": table_id, "multiple": False}}
        return create_field_body(self.name, self.type_code, self.options,
                                 formula=self.formula, formatter=self.formatter)

    def describe(self) -> str:
        tail = f"（选项：{'、'.join(self.options)}）" if self.options else ""
        return f"{self.name} · {self.type_label}{tail}"


@dataclass
class MissingOptions:
    column: str
    missing: list
    existing: list = field(default_factory=list)

    def describe(self) -> str:
        return f"{self.column} 缺选项：{'、'.join(self.missing)}"


@dataclass
class WrongType:
    column: str
    actual: str
    expected: str
    note: str = ""

    def describe(self) -> str:
        tail = f"。{self.note}" if self.note else ""
        return (f"{self.column} 现在是「{self.actual}」，应该是「{self.expected}」"
                f"{tail}")


@dataclass
class WrongFormula:
    """公式列在、类型也对，但公式和标准的不一样（截图读数那三列）。

    和类型建错一样**不自动改**：改公式是改一列已有的配置，面板的纪律是只追加。
    标准公式整段给出来，人去飞书里粘。"""

    column: str
    actual: str
    expected: str

    def describe(self) -> str:
        return (f"{self.column} 的公式和标准的对不上——在飞书里整段换成："
                f"{self.expected}（现在是：{self.actual}）")


@dataclass
class SchemaDiff:
    """现有表 vs 期望，差在哪。几类的处置完全不同，所以分开装。"""

    missing_columns: list = field(default_factory=list)
    missing_options: list = field(default_factory=list)
    wrong_types: list = field(default_factory=list)
    wrong_formulas: list = field(default_factory=list)
    # 缺的列里，表里有叫法相近的那几列：缺的列名 → 表里那一列的名字
    # （`similar_columns`）。它们照样在 missing_columns 里（就是缺），
    # 但补齐不直接建，先问人：改名、另建，还是先不动（见 provision.build_missing）。
    similar: dict = field(default_factory=dict)

    @property
    def clean(self) -> bool:
        return not (self.missing_columns or self.missing_options
                    or self.wrong_types or self.wrong_formulas)

    @property
    def auto_fixable(self) -> bool:
        """有没有面板能一键做掉的事。

        建列永远算（纯追加）。补选项算不算取决于调用方给不给开关——
        它对已有列是整体覆盖，未经真机验证之前只给清单。
        """
        return bool(self.missing_columns)


def diff(settings: Settings, meta: dict) -> SchemaDiff:
    """按期望逐列核对现有表。**纯函数。**

    和 `schema_problems()` 看的是同一批东西，但产出不同：那个产的是给人读的
    句子，这个产的是**可执行的差异**（建哪些列、补哪些选项、哪些列类型建错）。
    两个都留着——体检报文案要稳定，一键建齐要结构化。
    """
    result = SchemaDiff()
    for name, allowed, type_label, required_options, note in expected_schema(settings):
        info = (meta or {}).get(name)
        if info is None:
            result.missing_columns.append(MissingColumn(
                name=name, type_code=allowed[0], type_label=type_label,
                options=list(required_options or []), note=note or "",
                accepts=tuple(allowed), machine=True))
            continue
        if info["type"] not in allowed:
            # 类型建错**不自动改**：改类型会转换/丢已有数据。只报。
            result.wrong_types.append(WrongType(
                column=name, actual=type_name(info["type"]),
                expected=type_label, note=note or ""))
            continue
        ui = info.get("ui_type") or ""
        if ui in EXOTIC_UI_TYPES:
            result.wrong_types.append(WrongType(
                column=name, actual=EXOTIC_UI_TYPES[ui], expected=type_label,
                note="它和普通类型共用类型码，但写入行为不同"))
            continue
        if required_options and info["type"] in (3, 4):
            existing = list(info.get("options") or [])
            gap = [v for v in required_options if v not in existing]
            if gap:
                result.missing_options.append(MissingOptions(
                    column=name, missing=gap, existing=existing))
    # 搜索可见的列：只有这张表开了「搜索检查」才看（见 search_columns）。
    if getattr(settings, "search_check", False):
        for name, allowed, type_label, _options, note in search_columns(settings):
            info = (meta or {}).get(name)
            if info is None:
                result.missing_columns.append(MissingColumn(
                    name=name, type_code=allowed[0], type_label=type_label,
                    note=note or "", accepts=tuple(allowed), machine=True))
            elif info.get("type") not in allowed:
                result.wrong_types.append(WrongType(
                    column=name, actual=type_name(info.get("type")),
                    expected=type_label, note=note or ""))
    # 截图读数四列排在巡查列后面：一键建齐时先建机器要用的，而且「数据整理」
    # 一定排在引用它的三个公式前面（readout.COLUMNS 的顺序）。
    missing, wrong_types, wrong_formulas = _readout_diff(meta)
    result.missing_columns.extend(missing)
    result.wrong_types.extend(wrong_types)
    result.wrong_formulas.extend(wrong_formulas)
    result.missing_columns.extend(_maintenance_missing(meta))
    result.missing_columns.extend(_business_missing(meta))
    result.missing_columns.extend(_boost_missing(meta))
    result.similar = similar_columns(result.missing_columns, meta, standard_names(settings))
    return result
