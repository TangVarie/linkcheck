"""把一张表「接进来」：免费体检 → 建缺的列 → 入册。

这一层是面板「加表」按钮背后的东西，也是整个项目里少数几个**会改别人表
结构**的地方。三条纪律写在实现里：

1. **体检一分钱不花。** 只读字段元数据、只读一行——判定链路一个请求都不发。
2. **只追加。** 建列是 `POST fields`，这张表已有的列一个都不碰，
   建错了删掉那列就回退干净。**绝不改已有列的类型**（会转换/丢数据）。
   唯一的例外是**改名**：缺「随贴评论」、表里有一列「跟评」，人在页面上明确选了
   「改名」才改，而且只改名字（类型、选项、格子里的值原样不动，改回去也只是
   再改一次名）。没人选就一个字不碰（见 build_missing、Conflict）。
3. **补选项默认不做。** `PUT fields` 对 property 是整体覆盖、飞书按 id 认
   选项，写错一次就是清空全表那一列的值且不可逆。默认只给清单，
   等真机验过（见 docs/待验证清单.md）再由 `PANEL_ALLOW_OPTION_PATCH` 放行。

「把应用加进这张表当协作者」这一步机器代替不了——飞书没有接口能让应用给
自己开别人文档的权限，有的话就是提权漏洞。体检读不到字段列表时，
九成是这一步没做，所以那句提示要写得能直接照着操作。

反过来，**应用自己建的表**是应用的文档，把人和群加成协作者是它的本分
（见 share_table）——不加的话人打开只有「可阅读」，连分享范围都动不了。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

from . import feishu, readout, runner, schema, summary
from .config import Settings
from .schema import expected_schema
# 类型码和业务列的定义搬到了 schema（体检也要用）；这里沿用原来的名字，
# provision.TEXT、provision.BusinessColumn 照旧能用。
from .schema import (ATTACHMENT, CHECKBOX, DATE, FORMULA, LINK, MULTI,  # noqa: F401
                     NUMBER, SINGLE, TEXT, BusinessColumn)

# 「应用没被加进这张表」的标准话术。这是接管已有表时唯一必须人做的一步，
# 也是最容易卡住半天的一步——飞书对它是**静默返回空结果**，不报错。
NOT_A_COLLABORATOR = (
    "读不到这张表的字段列表。九成是应用还没被加进去：\n"
    "打开表格 → 右上角「···」→ 更多 → 添加文档应用 → 搜应用名 → 添加，"
    "权限给「可编辑」。\n"
    "如果这张表开了「高级权限」，还要进高级权限设置再给这个应用「可管理」——"
    "光「可编辑」不够。\n"
    "（飞书对这种情况是静默返回空结果、不报错，所以这里只能猜，"
    "但九成是它。）")


@dataclass
class Checkup:
    """一张候选表的体检结果。**做这件事不花钱。**"""

    label: str = ""
    target: str = ""
    app_token: str = ""
    table_id: str = ""
    reachable: bool = False
    error: str = ""
    diff: Optional[schema.SchemaDiff] = None
    sample_rows: Optional[int] = None
    duplicate: str = ""
    # 缺的列里，表里有叫法相近的（见 Conflict）。补齐时要人先选怎么处理。
    conflicts: list = field(default_factory=list)
    # 「缺 N 列」按什么顺序列的、存的列顺序有没有读到（面板填，见 panel.Projects.check）。
    # 体检和「补齐缺的列」读同一份存的顺序，所以体检列出来的先后就是补齐时建的先后。
    order_notes: list = field(default_factory=list)

    @property
    def ready(self) -> bool:
        """现在就能开始巡查吗。"""
        return (self.reachable and not self.duplicate
                and self.diff is not None and self.diff.clean)

    @property
    def buildable(self) -> list:
        """缺的、补齐直接就建的列。表里有叫法相近的不在这里，在 conflicts 里。"""
        if self.diff is None:
            return []
        return [c for c in self.diff.missing_columns if c.name not in self.diff.similar]

    @property
    def manual(self) -> list[str]:
        """机器不做、要人去飞书处理的那几条。**这是唯一还要回飞书的清单。**"""
        if self.diff is None:
            return []
        out = [w.describe() for w in self.diff.wrong_types]
        out += [g.describe() for g in self.diff.missing_options]
        out += [g.describe() for g in self.diff.wrong_formulas]
        return out


def check(table: feishu.Bitable, settings: Settings, *,
          label: str = "", target: str = "",
          known_tables: Optional[list] = None,
          allow_select_rename: bool = False, protected=(),
          order: Optional["ColumnOrder"] = None) -> Checkup:
    """给一张候选表做体检。只读，不花钱。

    `order` 是面板上存的默认列顺序（见「列的先后」）：给了的话「缺 N 列」就按
    「补齐缺的列」会建的先后列（同一个 `plan`）；不给就是标准顺序。"""
    result = Checkup(label=label, target=target,
                     app_token=table.app_token, table_id=table.table_id)

    for existing_label, _app_token, table_id in (known_tables or []):
        if table_id == result.table_id:
            # 查重看 table_id 单独一维：同一张表用 /base/ 和 /wiki/ 两种链接
            # 各登记一次，app_token 不同但指的是同一张表，一轮内付两次钱。
            result.duplicate = (
                f"这张表已经在监控里了（叫「{existing_label}」）。"
                "同一张表登记两遍会一轮内付两次钱、两份旧快照互相覆盖")
            break

    try:
        meta = table.fields_meta()
    except Exception as exc:                                    # noqa: BLE001
        result.error = f"读字段元数据失败：{exc}"
        return result
    if not meta:
        result.error = NOT_A_COLLABORATOR
        return result

    result.reachable = True
    result.diff = plan(settings, meta, order=order)
    result.conflicts = conflicts(result.diff, meta,
                                 allow_select_rename=allow_select_rename,
                                 protected=protected)
    try:
        # 读一行确认真读得到记录。字段列表读得到、记录读到 0 行，
        # 也是「没加协作者」的典型症状之一。
        result.sample_rows = len(table.search(
            [c for c in settings.fields.must_read() if c in meta], max_records=1))
    except Exception:                                           # noqa: BLE001
        result.sample_rows = None
    return result


@dataclass
class BuildResult:
    created: list = field(default_factory=list)
    options_added: dict = field(default_factory=dict)
    skipped_options: list = field(default_factory=list)
    failures: list = field(default_factory=list)
    # 建出来了、但还要人在飞书里补一步的列（「数据整理」要挂 AI 捷径），
    # 和新建表的结果同一个形状（见 manual_steps）。
    manual_steps: list = field(default_factory=list)
    # 表里叫法相近、人选了改名的：[(原来的名字, 标准名)]。
    renamed: list = field(default_factory=list)
    # 表里叫法相近、还没选怎么处理的（Conflict）。这几列这次没动。
    pending: list = field(default_factory=list)
    # 人选了「先不动」的列。
    left_alone: list = field(default_factory=list)
    # 要引用的列还没定下来（在等人选、或人选了先不动），这次没建的。
    waiting: list = field(default_factory=list)
    # 建出来的列在飞书里该拖到哪儿（补列只能加在表尾，见 placement_hints）。
    placement: list = field(default_factory=list)
    # 这次按什么顺序建的、存的顺序有没有读到（面板填，见 panel.Projects.build）。
    order_notes: list = field(default_factory=list)
    # 新建的列在对外视图（「帖子清单」开头的）里藏好了的，一个视图一句
    # （面板填，见 brand_views.hide_new_columns；没藏成的进 failures）。
    brand_hidden: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failures

    def summary(self) -> str:
        parts = []
        if self.created:
            parts.append(f"建了 {len(self.created)} 列（{'、'.join(self.created)}）")
        if self.brand_hidden:
            parts.extend(self.brand_hidden)
        if self.renamed:
            done = "、".join(f"{old} → {new}" for old, new in self.renamed)
            parts.append(f"改了 {len(self.renamed)} 列的名（{done}）")
        if self.pending:
            parts.append(f"{len(self.pending)} 列表里有叫法相近的，等你选怎么处理（见下）")
        if self.left_alone:
            parts.append(f"{len(self.left_alone)} 列按你选的先不动（{'、'.join(self.left_alone)}）")
        if self.waiting:
            parts.append(f"{len(self.waiting)} 列等它要引用的列定下来再建")
        if self.options_added:
            done = "；".join(f"{k} +{'、'.join(v)}"
                             for k, v in self.options_added.items())
            parts.append(f"补了选项（{done}）")
        if self.skipped_options:
            parts.append(f"{len(self.skipped_options)} 处缺选项**没动**（见下）")
        if self.failures:
            parts.append(f"{len(self.failures)} 处失败")
        # 「没有要做的」要说清**查了哪些列**：以前只说这一句，运营以为表里该有的
        # 都齐了——其实投流维护三列那时根本不在核对范围里（2026-10-26）。
        return "；".join(parts) or (
            "没有要做的：巡查要用的列、截图读数四列、投流维护三列、标准业务列、"
            "投流和封面文案的列、下次检查时间都已经在表里了")


def build_missing(table: feishu.Bitable, diff: schema.SchemaDiff, *,
                  meta: Optional[dict] = None, decisions: Optional[dict] = None,
                  allow_option_patch: bool = False, protected=(),
                  order: Optional["ColumnOrder"] = None, placed=(),
                  log=print) -> BuildResult:
    """把缺的列建出来。**只追加，绝不改已有列的类型。**

    按 `diff.missing_columns` 的先后一列一列建（plan 已经按默认列顺序排好）。
    飞书补列只能加在表尾：给了 `order` 和 `meta` 的话，建完在 `placement` 里逐列说
    在飞书里拖到哪一列后面（见 placement_hints）；不给就不说。`placed` 是同一轮前几次
    建的列（页面上选完相近的列再点一次时带回来）：表里还在的，和这次建的一起重新算
    拖到哪儿——中间改了名的列，提示里用的是新名字。

    每一次结构写入都单独打一条日志（表 + 动了哪一列），在 Railway 日志里
    可检索——这是「面板能改别人表结构」这件事唯一的审计线索。

    `allow_option_patch` 默认关：补选项对已有列是整体覆盖，未经真机验证之前
    只给清单。开之前请照 docs/待验证清单.md 在一张废表上验一次。

    缺的列里表里有叫法相近的（`diff.similar`：缺「随贴评论」、表里有「跟评」），
    **不直接建**——照建表里就成了两列。没在 `decisions` 里说怎么办的，原样放进
    `pending` 交回去让人选；说了的照办：

        {"文案": {"action": "rename", "from": "正文"}}   把「正文」改名成「文案」
        {"文案": {"action": "create"}}                    另建一列，「正文」留着
        {"文案": {"action": "skip"}}                      先不动

    改名只认这次认出来的那一列（`from` 对不上就当没选、再问一次），也只改名：
    类型、选项、格子里的值都不动（见 feishu.rename_field）。`meta` 是调用方已经
    读过的字段元数据，给了就不再读一遍。
    """
    result = BuildResult()
    tag = f"{table.app_token[-6:]}/{table.table_id}"
    decisions = decisions or {}
    if diff.similar and meta is None:
        meta = table.fields_meta() or {}
    found = {c.column: c for c in conflicts(diff, meta, allow_select_rename=allow_option_patch,
                                            protected=protected)}

    failed: set = set()        # 这一批建 / 改失败的
    absent: set = set()        # 这一批没出现在表里的（失败、等人选、先不动）
    for column in diff.missing_columns:
        blocked = [name for name in column.needs if name in absent]
        if blocked:
            absent.add(column.name)
            if any(name in failed for name in blocked):
                # 公式要引用的列这次没建成：硬建只会再收一条看不懂的飞书错误，
                # 不如直接说清楚卡在哪。先把那一列弄好，再点一次就会补上。
                failed.add(column.name)
                result.failures.append(
                    f"「{column.name}」没建：它要引用「{'」「'.join(blocked)}」，"
                    "那一列这次没建成。先把它弄好，再点一次「补齐缺的列」")
            else:
                result.waiting.append(
                    f"「{column.name}」要引用「{'」「'.join(blocked)}」，那一列还没定下来，"
                    "定了再点一次「补齐缺的列」就会建上")
            continue
        conflict = found.get(column.name)
        if conflict is not None:
            choice = decisions.get(column.name) or {}
            action = choice.get("action") if isinstance(choice, dict) else None
            if action == "rename" and choice.get("from") == conflict.existing:
                if not conflict.can_rename:
                    failed.add(column.name)
                    absent.add(column.name)
                    result.failures.append(
                        f"没把「{conflict.existing}」改成「{column.name}」：{conflict.why_not}")
                    continue
                try:
                    table.rename_field(conflict.existing, column.name,
                                       allow_select=allow_option_patch)
                except Exception as exc:                        # noqa: BLE001
                    failed.add(column.name)
                    absent.add(column.name)
                    result.failures.append(
                        f"把「{conflict.existing}」改名成「{column.name}」失败：{exc}")
                    log(f"🧱 [{tag}] 改名失败 {conflict.existing} → {column.name}：{exc}")
                    continue
                result.renamed.append((conflict.existing, column.name))
                log(f"🧱 [{tag}] 改名 {conflict.existing} → {column.name}")
                continue
            if action == "skip":
                absent.add(column.name)
                result.left_alone.append(column.name)
                continue
            if action != "create":
                absent.add(column.name)
                result.pending.append(conflict)
                continue
        try:
            if column.name == NEXT_CHECK_COLUMN and column.type_code == FORMULA:
                # 和新建表走同一条路：id 引用 + 按日期显示（见 create_monitored_table）。
                as_date = column.formula != '""'
                shown = table.create_formula_field(
                    column.name, column.formula,
                    result_type=feishu.DATE_RESULT if as_date else None)
                if as_date and not shown:
                    result.manual_steps.append(_date_format_step(column.name))
            else:
                table.create_field(column.body(table_id=table.table_id))
        except Exception as exc:                                # noqa: BLE001
            failed.add(column.name)
            absent.add(column.name)
            result.failures.append(f"建列「{column.name}」失败：{exc}")
            log(f"🧱 [{tag}] 建列失败 {column.name}：{exc}")
            continue
        result.created.append(column.name)
        log(f"🧱 [{tag}] 建列 {column.describe()}")
    result.manual_steps = manual_steps(result.created) + result.manual_steps
    for step in result.manual_steps:
        log(f"✋ [{tag}] 「{step['column']}」还要人在飞书里补一步")

    for gap in diff.missing_options:
        if not allow_option_patch:
            result.skipped_options.append(gap.describe())
            continue
        try:
            added = table.add_field_options(gap.column, gap.missing)
        except Exception as exc:                                # noqa: BLE001
            result.failures.append(f"给「{gap.column}」补选项失败：{exc}")
            log(f"🧱 [{tag}] 补选项失败 {gap.column}：{exc}")
            continue
        if added:
            result.options_added[gap.column] = added
            log(f"🧱 [{tag}] 补选项 {gap.column} +{'、'.join(added)}")

    if order is not None and meta is not None:
        made = set(result.created)
        earlier = [name for name in dict.fromkeys(placed or ())
                   if isinstance(name, str) and name in meta and name not in made]
        result.placement = placement_hints(
            order, meta, earlier + result.created,
            renamed=[new for _old, new in result.renamed], similar=diff.similar)

    # 类型建错的列一个字都不碰：改类型会转换/丢已有数据。
    return result


def _date_format_step(column: str) -> dict:
    return {"column": column,
            "step": f"「{column}」现在按数字显示（一串像 46312 的数）："
                    "点列名 → 编辑字段 → 「格式」选日期，不用动公式",
            "paste": ""}


# ---------- 近似列名：缺「文案」、表里有「正文」 ----------


@dataclass
class Conflict:
    """缺的一列在表里有叫法相近的另一列。补齐不直接建它，先问人。"""

    column: str               # 标准列名（缺的那一列）
    type_label: str           # 标准列要的类型
    existing: str             # 表里叫法相近的那一列
    existing_type: str        # 那一列现在的类型
    can_rename: bool = True
    why_not: str = ""         # 不能改名的原因（can_rename 为假时）
    note: str = ""            # 能改名，但要提醒一句的

    def describe(self) -> str:
        return (f"缺「{self.column}」（{self.type_label}），"
                f"表里有一列「{self.existing}」（{self.existing_type}），看着是同一样东西")


def conflicts(diff: schema.SchemaDiff, meta: Optional[dict], *,
              allow_select_rename: bool = False, protected=()) -> list:
    """把 `diff.similar` 展开成给人看、给人选的样子。**纯函数。**

    改不改得了名在这里就判好，页面上直接把「改名」那个选项灰掉、说清楚为什么：

    * 面板「哪一条」按 PANEL_LABEL_COLUMN 指名读的那一列（`protected`），改了名
      那一栏就空了；
    * 机器要读写的列，改过来的那一列类型得对，不然改了名机器还是读不到；
    * 单选 / 多选列改名要把带 id 的选项原样发回去，和补选项是同一个没在真表上
      验过的问题，跟着同一个开关（PANEL_ALLOW_OPTION_PATCH）；
    * 关联 / 引用列不碰；
    * 机器要读写的列，候选是评分 / 进度 / 货币这种「共用类型码、写法不同」的
      子类型（schema.EXOTIC_UI_TYPES），和类型不对同样处理。
    """
    meta = meta or {}
    protected = {p for p in (protected or ()) if p}
    by_name = {c.name: c for c in diff.missing_columns}
    out = []
    for name, existing in diff.similar.items():
        column = by_name.get(name)
        info = meta.get(existing)
        if column is None or info is None:
            continue
        code = info.get("type")
        # 评分 / 进度 / 货币和普通数字、文本共用类型码，光看类型码会当成普通列。
        exotic = schema.EXOTIC_UI_TYPES.get(str(info.get("ui_type") or ""), "")
        found = Conflict(column=name, type_label=column.type_label, existing=existing,
                         existing_type=exotic or schema.type_name(code))
        if existing in protected:
            found.can_rename = False
            found.why_not = (f"面板「哪一条」那一栏读的就是「{existing}」这一列，"
                             "改了名那一栏会空掉——面板这边要跟着改。要改名，先截图发 owner")
        elif column.accepts and code not in column.accepts:
            found.can_rename = False
            found.why_not = (f"「{existing}」是「{found.existing_type}」，这一列要「{column.type_label}」，"
                             "改了名机器也读不到、写不进。改类型会动已有的数据，面板不代劳")
        elif column.machine and exotic:
            # 改名会把这个子类型原样带过去（见 feishu.rename_field），体检照样报它，
            # 机器写进去也会被截（评分封顶 5 星）。
            found.can_rename = False
            found.why_not = (f"「{existing}」是「{exotic}」字段：和普通「{column.type_label}」共用"
                             "类型码，但写入行为不同（评分封顶 5 星、进度按百分比），改了名机器"
                             "写进去会出错。改类型会动已有的数据，面板不代劳")
        elif code in feishu.Bitable.RENAME_REFUSED_TYPES:
            found.can_rename = False
            found.why_not = "关联 / 引用列改名要动它指向别的表的配置，面板不碰——在飞书里点列名直接改"
        elif code in feishu.Bitable.RENAME_GATED_TYPES and not allow_select_rename:
            found.can_rename = False
            found.why_not = ("单选 / 多选列改名要把带 id 的选项原样发回去，能不能保住格子里的值"
                             "还没在真表上验过（和「补选项」同一个问题），面板先不代劳——"
                             "在飞书里点列名 → 编辑字段 → 改名就行，改名不丢数据")
        elif not column.accepts and code != column.type_code:
            found.note = (f"「{existing}」是「{found.existing_type}」，模板里这一列是"
                          f"「{column.type_label}」。人工列，机器不管类型；想完全一样，"
                          "改完名在飞书里自己改类型")
        if found.can_rename and column.machine:
            found.note = (f"「{name}」是机器要读写的列：改了名，机器下一轮就按它读写。"
                          "机器写的列，原来手填的值会被新值覆盖")
        out.append(found)
    return out


def plan(settings: Settings, meta: Optional[dict], *,
         order: Optional["ColumnOrder"] = None) -> schema.SchemaDiff:
    """「补齐缺的列」要做的全部事：`schema.diff` 加上「下次检查时间」，
    缺的列按默认列顺序排好（`order`；不给就是标准顺序，见「列的先后」）。
    **纯函数，不发请求。** 体检和补齐都用它。

    「下次检查时间」不在 `schema.diff` 里，是因为它的公式要按这张表的刷新频率
    拼（next_check_formula），那在 provision 这一层。表里有它或者老叫法
    「下次巡查时间」就不算缺。它引用四列巡查列，排在最后建，那四列这次也缺的话
    先建它们。

    建完再补的那 5 列（三个拆数公式、下次检查时间……）不管存的顺序怎么写都排在
    最后：它们要引用的列（数据整理、四列巡查列）一定排在它们前面先建。没存过也一样：
    2026-12-08 之前三个拆数公式紧跟在「数据整理」后面，现在和新建的表一样排在最后，
    体检列出来的「缺 N 列」也是这个先后（列还是那几列）。默认顺序里
    没有的列（「搜索关键词」）排在它们前面。认「叫法相近的列」用的还是标准顺序
    （先算 similar 再按 `order` 排），存的顺序改不了「表里哪一列像哪一列」。
    """
    meta = meta or {}
    result = schema.diff(settings, meta)
    layout = {name: index for index, name in enumerate(_layout_names(settings))}
    tail = len(layout)
    result.missing_columns.sort(key=lambda c: layout.get(c.name, tail))
    if not any(name in meta for name in NEXT_CHECK_ALIASES):
        f = settings.fields
        result.missing_columns.append(schema.MissingColumn(
            name=NEXT_CHECK_COLUMN, type_code=FORMULA, type_label="公式",
            formula=next_check_formula(settings), accepts=(FORMULA,),
            needs=(f.publish_time, f.last_updated, f.refresh_status,
                   f.consecutive_failures),
            note="飞书按公式算，表里看得到下一次什么时候查"))
    result.similar = schema.similar_columns(
        result.missing_columns, meta, schema.standard_names(settings))
    order = order or effective_order(settings)
    position = {name: index for index, name in enumerate(order.names)}
    last = {name: index for index, name in enumerate(order.tail)}

    def follow(column) -> tuple:
        if column.name in last:
            return (2, last[column.name])
        if column.name in position:
            return (0, position[column.name])
        return (1, 0)
    # sort 是稳定的：默认顺序里没有的那几列之间，还是上面按标准顺序排好的先后。
    result.missing_columns.sort(key=follow)
    return result


def _layout_names(settings: Settings) -> list:
    """XIWU表的列名顺序（FULL_LAYOUT 展开成列名）。"""
    names = []
    for item in FULL_LAYOUT:
        names.append(getattr(settings.fields, item) if isinstance(item, str) else item.name)
    return names


# ---------- 从零建表：标准业务表模板 ----------
#
# 「直接新建一张」原来只建巡查要用的那二十来列。但运营真正用的表远不止这些
# ——素人编号、文案、配图、截图、蓝词、笔记状态……建完还得回飞书手工补十几列，
# 等于没省事。下面这份模板照 2026-09 的「XIWU」表导出逐列抄的：列名、类型、
# 选项、**顺序**都跟它一致，巡查列夹在业务列中间的位置也原样保留
# （运营看惯了那个顺序，把机器列全堆到末尾反而要重新找）。
#
# 巡查列**不在这里重复定义**：它们的名字和类型只有 schema.expected_schema
# 一份真相，这里只按角色名引用（"link"、"traffic_status"……），改列名两边不漂。

# 业务列的定义（列名、类型、选项）在 schema.BUSINESS_COLUMNS（投流和封面文案那九列在
# schema.BOOST_COLUMNS）：体检、「补齐缺的列」和这里的建表模板用同一份，
# 新建和补齐建出来的是同一个样子。
_BIZ = {c.name: c for c in (*schema.BUSINESS_COLUMNS, *schema.TEMPLATE_ONLY_COLUMNS,
                            *schema.BOOST_COLUMNS)}


def _tier_expr(age_expr: str, tiers) -> str:
    """把分层配置写成嵌套 IF。档位直接来自 settings.refresh.tiers——
    公式和代码用同一份配置，改了刷新节奏不会只改一半。

    一档都没配的情况由调用方先挡掉（见 next_check_formula）：那种配置下
    根本没有「下次检查」，这里返回什么都是错的。
    """
    if not tiers:
        return ""
    expr = str(tiers[-1][1])
    for max_age_days, interval_hours in reversed(tiers[:-1]):
        expr = f"IF({age_expr} <= {max_age_days}, {interval_hours}, {expr})"
    return expr


# 「下次检查时间」的名字和老叫法定在 schema（认近似列名时它们也算标准列），
# 这里沿用原来的名字。
NEXT_CHECK_COLUMN = schema.NEXT_CHECK_COLUMN
NEXT_CHECK_ALIASES = schema.NEXT_CHECK_ALIASES


def next_check_column(meta: Optional[dict]) -> str:
    """表里「下次检查时间」那一列实际叫什么。一个都没有就返回新表该建的名字。"""
    for name in NEXT_CHECK_ALIASES:
        if name in (meta or {}):
            return name
    return NEXT_CHECK_COLUMN


def next_check_formula(settings: Settings) -> str:
    """「下次检查时间」的公式。默认配置下长这样：

        IF(DATEDIF([发布时间], NOW(), "D") > 30, "",
           [最近检查时间] + IF(DATEDIF([发布时间], [最近检查时间], "D") <= 2, 8,
                            IF(DATEDIF([发布时间], [最近检查时间], "D") <= 7, 24, 72)) / 24)

    发布 2 天内每 8 小时、7 天内每 24 小时、之后每 72 小时——和分层刷新的
    节奏一致，表里看得到「下一次什么时候来」。

    （上面是去掉「已失效」那一支的样子。实际生成的公式里层还套着一层
    `IF([巡查状态] = "已失效", 72 * POWER(2, …[连续失败次数]…), <档位>)`：
    已失效的行按退避节奏走，见 rows.Row.gone_backoff_hours。）

    **档位用的是 `[最近检查时间]` 那一刻的帖龄，不是 `NOW()`。** 原来里层
    也写 `NOW()`：中午显示「下次 14:00」的行，下午一跨过 2 天线，这一格
    自己就变成了「次日 06:00」，14:00 什么也没发生。现在它和
    `Row.refresh_interval_hours` 是同一个口径，算出来的就是机器真正会用的
    时间——上次检查确定了，下次检查就确定了，不会再自己往后跳。

    外面那层仍然看 `NOW()`：发布超过归档天数（全局默认 30 天）就显示空——
    归档后 sweep 不再自动刷这一行，再显示一个「下次检查」就是在报一个不会
    发生的时间。用的是全局默认值：建表时这张表还没入册，没有逐表覆盖可看；
    改过「归档天数」的表，去列设置里把那个数改一下就行。
    """
    f = settings.fields
    if not settings.refresh.tiers:
        # 一档都没配 = 没有任何自动刷新（`interval_hours_for_age` 对每个帖龄
        # 都返回 None）。这时候还给一个「下次检查」就是在报一个不会发生的
        # 时间——整列留空，和归档行的处理一致。
        return '""'
    age_now = f'DATEDIF([{f.publish_time}], NOW(), "D")'
    age_at_check = f'DATEDIF([{f.publish_time}], [{f.last_updated}], "D")'
    days = settings.refresh.archive_after_days
    tier = _tier_expr(age_at_check, settings.refresh.tiers)
    # 已失效的行退避：最慢一档起步，每多确认一次死讯翻一倍
    # （和 rows.Row.gone_backoff_hours 同一个算法、同一份配置）。
    # 不用再和档位取大：最慢一档 × 2^k 本来就不小于任何一档。
    backoff = (f"{settings.refresh.slowest_interval_hours()} * POWER(2, MIN(10, "
               f"MAX(0, [{f.consecutive_failures}] - "
               f"{settings.safety.strikes_before_gone})))")
    interval = f'IF([{f.refresh_status}] = "{runner.STATUS_GONE}", {backoff}, {tier})'
    inner = f"[{f.last_updated}] + {interval} / 24"
    return f'IF({age_now} > {days}, "", {inner})'


# 截图读数四列（「数据整理」+ 三个拆数公式）是**每张表都必须有**的业务列，
# 定义、公式、AI 指令都在 readout.py——体检和建表从同一份取。

# 字符串 = 巡查列的角色名（settings.fields 上的属性），BusinessColumn = 业务列。
# 这是**标准顺序**。面板上存了默认顺序的话，「直接新建一张」发的是存的那一份，
# 「补齐缺的列」也按它的先后建（见下面「列的先后」）；没存过就是这一份。
FULL_LAYOUT: tuple = (
    _BIZ["素人编号"],
    "publish_time",
    "link",
    _BIZ["已删除评论留底"],
    "traffic_status",
    "surge_time",
    _BIZ["笔记状态"],
    _BIZ["方向"],
    _BIZ["找人备注"],
    _BIZ["内容配图"],
    _BIZ["文案"],
    # 封面文案（2026-12-07 加，G-26）：写作台导出时写，挨着「文案」。
    _BIZ[schema.COVER_COPY_COLUMN],
    _BIZ["随贴评论"],
    _BIZ["评论的素人编号"],
    _BIZ["评论配图"],
    "comment_status",
    _BIZ["发布截图"],
    _BIZ[readout.SCREENSHOT_COLUMN],
    # 截图读数：紧挨着「相关截图」，因为读的就是它。三个公式列要等
    # 「数据整理」先存在，所以和其他公式列一样建完再补、排到表尾。
    *(BusinessColumn(c.name, c.type_code, formula=c.formula) for c in readout.COLUMNS),
    # 数据整理基线三列：机器写，紧跟着截图读数——它们说的就是那一份整理还新不新。
    "collation_status",
    "collation_comments",
    "collation_interactions",
    # 投流维护三列（2026-10-10 加，XIWU表里原来没有）：纯人工，巡查不读不写，策略面板只读；
    # 列名在 schema.MAINTENANCE_COLUMNS，体检看它们在不在、缺了能一键补。排在
    # 截图读数后面，因为「维护效果」记的就是投流后 12 小时的曝光增长。三列都
    # 建成空的多选，和「作者」一样，填的时候飞书自动加选项——选项名由运营自己定。
    *(BusinessColumn(name, MULTI) for name, _hint in schema.MAINTENANCE_COLUMNS),
    # 投流记录九列（2026-12-07 加，G-26）：纯人工，巡查不读不写，策略面板只读其中三列，紧跟投流维护三列。
    # 定义在 schema.BOOST_COLUMNS（「封面文案」也在那一组，位置在上面「文案」后面）。
    *(c for c in schema.BOOST_COLUMNS if c.name != schema.COVER_COPY_COLUMN),
    # 蓝词三件套现在是巡查列（机器回填新蓝词、翻「是否截图」），类型和选项
    # 以 schema.expected_schema 为准；位置沿用XIWU表，「是否截图」插在中间。
    # 「蓝词来源」（2026-10-22 加）紧跟在后面：记每个词出自哪条评论、什么时候。
    "blue_words",
    "blue_word_shot",
    "blue_word_images",
    "blue_word_sources",
    _BIZ["作者"],
    _BIZ["父记录"],
    "negative_keywords",
    "seed_keywords",
    "monitoring",
    "queued",
    "failure_reason",
    "pinned_status",
    "alive_confirmed",
    "refresh_status",
    "negative_status",
    "negative_digest",
    "comment_digest",
    # 评论区快照的机器可读版（2026-11-15 加，机器写）：挨着快照。
    "comment_records",
    # 读者评论拆分五列（2026-12-15 加，W-66，只给下游数据仓库）：紧挨评论区明细。
    "comment_split_status",
    "seen_comment_count",
    "seeded_comment_count",
    "passerby_comment_count",
    "author_comment_count",
    "comment_count",
    # 评论数是哪一刻量到的（2026-11-15 加，机器写）：夹在评论数和最近检查时间中间，
    # 两个时刻并排，一眼看得出「查过」和「量到」不是同一回事。
    "count_observed_at",
    "last_updated",
    # 公式本体在 next_check_formula()（要按配置里的列名拼），这里只占位。
    BusinessColumn(NEXT_CHECK_COLUMN, FORMULA, formula="<next_check_formula>"),
    "consecutive_failures",
    "platform",
    "previous_comment_count",
    "resolved_id",
    # 评估中增长判据的基线两列（2026-10-22 加，机器写）：系统列，排在最后。
    "eval_baseline_count",
    "eval_baseline_time",
    # 疑似限流的掉量前评论数（2026-10-26 加，机器写）：同样是系统列。
    "throttle_baseline",
)

# 模板里有但刻意不建的列。现在是空的：XIWU表的列全部建得出来。
# 留着这个口子是给将来「这一列机器不该猜」的情况用——那种列宁可不建、
# 明说没建，也别建一个看着像真的的。
NOT_BUILT: tuple = ()

# 人机共用的「流量状态」在业务表里还有几个人工选项。新表一起带上是纯追加、
# 零风险；接管已有表时**不**补它们——补选项对已有列是整体覆盖（见 build_missing）。
# 「建议投流」是 2026-12-08 加的（流量看板数它，见 board.BOOST_TAGS）；已有的表运营在飞书里自己新建。
EXTRA_OPTIONS = {"traffic_status": ("观察中", "爆帖预备", "建议投流")}

# 以前还有一个 "monitor"（只建巡查列 + 截图读数 + 投流维护）。表要求统一之后
# （2026-12-01），业务列体检也要查，只建必备列的表一建出来就过不了自己的体检，
# 所以停了：新建一律按XIWU表建齐。
TEMPLATES = ("full",)


def template_fields(settings: Settings, template: str = "full"
                    ) -> tuple[list[dict], list[BusinessColumn], list[str]]:
    """把模板翻译成建表请求：(建表时一次带上的列, 建完再补的列, 没建的列)。

    只有 `full`：按XIWU表的结构连业务列一起建。
    """
    if template not in TEMPLATES:
        raise ValueError(f"不认识的建表模板 {template!r}，只有 {'/'.join(TEMPLATES)}"
                         + ("（只建必备列的模板停用了：表要求统一，新建一律按标准业务表建齐）"
                            if template == "monitor" else ""))
    expected = {name: (allowed, list(options or []))
                for name, allowed, _label, options, _note in expected_schema(settings)}
    fields: list[dict] = []
    deferred: list[BusinessColumn] = []
    placed: set = set()
    for item in FULL_LAYOUT:
        if isinstance(item, str):
            name = getattr(settings.fields, item)
            allowed, options = expected[name]
            options = options + [o for o in EXTRA_OPTIONS.get(item, ()) if o not in options]
            fields.append(schema.create_field_body(name, allowed[0], options or None))
            placed.add(name)
        elif item.deferred:
            if item.formula == "<next_check_formula>":
                item = BusinessColumn(item.name, item.type_code,
                                      formula=next_check_formula(settings))
            deferred.append(item)
        else:
            fields.append(schema.create_field_body(
                item.name, item.type_code, list(item.options) or None,
                formatter=item.formatter))
    # expected_schema 以后再加的巡查列，模板还没来得及排位置也不能漏建——
    # 少一列巡查列的后果（体检红、数据落不下来）比排在末尾大得多。
    for name, (allowed, options) in expected.items():
        if name not in placed:
            fields.append(schema.create_field_body(name, allowed[0], options or None))
    return fields, deferred, list(NOT_BUILT)


# ---------- 列的先后：面板上存一份默认顺序，建表和补列都照它 ----------
#
# 2026-12-08 在真飞书上验过：建表时一次带上的列，表里就是发出去的先后（61 列逐列对上）；
# 建完再补的 5 列全在最后；在一个视图里拖列不影响别的视图，**新建的视图按建表时的先后**。
# 所以「建表时就排好」最值钱：之后每个新视图都是这个顺序。
#
# 存的是一串**列名**（建表时一次带上的那些），存在「面板设置」provision.column_order 那一格
# （见 panel_settings）。读的时候先过一遍 ordered_fields：
#   * 认不出的名字跳过（模板后来删了、改了名的列；部署时用配置改了机器列名字的也算），
#     重复的跳过；
#   * 模板后来加的、存的里面没有的，按标准顺序接在后面——老的存档照样能用；
#   * 建完再补的那 5 列（三个拆数公式、父记录、下次检查时间）不管存的怎么写都在最后，
#     顺序固定：飞书只能等表建好再补，补列只会加在表尾；
#   * 第一列是飞书的索引列，只能是文本、数字或日期。存的第一列不是这几种，
#     这次就把标准的第一列（素人编号）放回第一列，结果里说一句。
# 存的时候（save_order）第一列不对直接拒，不替人改。
#
# 补列（补齐缺的列）也按这个先后一列一列建，但飞书补列只能加在表尾，插不到中间：
# 补完逐列说「拖到「X」后面」（placement_hints）。在哪个视图里拖，只改那个视图。

DEFAULT_VIEW_NAME = "全部"
PRIMARY_TYPES = (TEXT, NUMBER, DATE)
MAX_ORDER_NAMES, MAX_ORDER_NAME_CHARS = 200, 64

ORDER_CONFLICT = "列顺序刚有人改过，刷新再改"
READ_FAIL = "读不到存的列顺序（{exc}），这次按标准顺序"
ORDER_BAD_JSON = "存的列顺序坏了（不是合法的 JSON），这次按标准顺序；在面板上重新存一份就好"
ORDER_BAD_SHAPE = "存的列顺序格式不对，这次按标准顺序；在面板上重新存一份就好"
ORDER_UNKNOWN = "存的顺序里有 {n} 列现在的模板里没有，跳过了：{names}"
ORDER_ADDED = "模板后来加的 {n} 列存的顺序里没有，排在了最后（建完再补的那几列前面）：{names}"
ORDER_FIRST_FALLBACK = ("存的顺序第一列是「{x}」（{kind}），飞书的第一列只能是文本、数字或日期，"
                        "这次把「{std}」放在了第一列")
SRC_STORED = "列的先后按面板上存的默认顺序建，第一列「{x}」"
SRC_STANDARD = "列的先后是标准顺序"
TAIL_LINE = "{names}飞书只能等表建好再补，排在最后"
RETRY_NOTE = ("飞书没收第一次的建表请求（{msg}），按原来的办法又建了一次：标准顺序，"
              "默认视图没改名。这条截图发 owner")
RETRY_HELD = ("表没建成：飞书没收第一次的建表请求（{msg}），{why}，第一次的表可能其实建上了，"
              "所以没再建，免得多出一张。这个 base 在应用自己的云空间里，表建好才给人开权限，"
              "人在飞书里找不到它；这条截图发 owner，owner 用应用自己的权限按 base 名和尾 6 位查")
HELD_FOUND = "可新建的 base「{base}」（…{tag}）里除了飞书自带的默认表，还有表{found}"
HELD_UNREAD = "想再建一次之前查不了新建的 base「{base}」（…{tag}）里有没有这张表（{exc}）"
HELD_NO_DEFAULT = "读到的表里没有这个 base 自带的那张默认表，这份列表信不过"
HINT_AFTER = "「{c}」拖到「{anchor}」后面"
HINT_FIRST = "「{c}」拖到最前面（第一列是索引列挪不动，就放它后面）"
HINT_TAIL = "{names}按默认顺序就排在最后，不用拖"
HINT_ANY = "「{c}」不在默认顺序里，放哪儿都行"
SAVE_BAD_BODY = '请求体要是 JSON 对象：{"base": …, "action": "save", "order": [列名…]}'
SAVE_BAD_ACTION = "action 只认 save / standard / previous"
SAVE_BAD_ORDER = (f"order 要是一串列名（最多 {MAX_ORDER_NAMES} 个，"
                  f"每个不超过 {MAX_ORDER_NAME_CHARS} 字）")
SAVE_BAD_FIRST = "第一列只能放文本、数字或日期类型的列（飞书的索引列），「{x}」是{kind}"
SAVE_NO_PREVIOUS = "没有上一份可以恢复"
SAVE_WRITE_FAIL = "写「面板设置」失败（{type}: {exc}），列顺序没改，稍后再试"
SAVE_ACTIONS = ("save", "standard", "previous")


class OrderConflict(Exception):
    """存列顺序时那一格已经被别人改过了（base 对不上）。文字是 ORDER_CONFLICT。"""


@dataclass(frozen=True)
class ColumnOrder:
    """这一次建表 / 补列用的列顺序。"""

    names: tuple          # 建表时一次带上的列，按发出去的先后；names[0] 是索引列
    tail: tuple           # 建完再补的那 5 列，顺序固定
    types: dict           # 列名 → 类型码（全部 70 列）
    source: str = "standard"   # "stored"：和标准顺序不一样（面板上存过、而且用上了）
    notes: tuple = ()     # 读存的顺序时跳过 / 补上 / 换掉了什么，给人看

    def full(self) -> tuple:
        return self.names + self.tail


def _quoted(names, limit: int = 8) -> str:
    names = list(names)
    shown = "".join(f"「{n}」" for n in names[:limit])
    return shown + ("等" if len(names) > limit else "")


def ordered_fields(fields: list, stored: Any, *, tail=()) -> tuple[list, list]:
    """按存的顺序排建表请求里的列 →（排好的列, 给人看的话）。**纯函数。**

    `fields` 是 `template_fields()` 的第一项（标准顺序）；返回的是同一批 dict，只换先后。
    `stored` 是存的一串列名；None 或空 = 没存过，原样返回（和以前发的一模一样）。
    `tail` 是建完再补的那几列的名字：存的里面有也不管，它们永远在最后。
    """
    if stored is None or (isinstance(stored, list) and not stored):
        return list(fields), []
    if not isinstance(stored, list) or not all(isinstance(n, str) for n in stored):
        return list(fields), [ORDER_BAD_SHAPE]
    by_name = {body["field_name"]: body for body in fields}
    skip = set(tail)
    picked: list = []
    unknown: list = []
    seen: set = set()
    for raw in stored:
        name = raw.strip()
        if not name or name in skip or name in seen:
            continue
        seen.add(name)
        (picked if name in by_name else unknown).append(name)
    notes: list = []
    if unknown:
        notes.append(ORDER_UNKNOWN.format(n=len(unknown), names=_quoted(unknown)))
    if not picked:
        return list(fields), notes
    chosen = set(picked)
    added = [body["field_name"] for body in fields if body["field_name"] not in chosen]
    if added:
        notes.append(ORDER_ADDED.format(n=len(added), names=_quoted(added)))
    names = picked + added
    first_type = by_name[names[0]].get("type")
    if first_type not in PRIMARY_TYPES:
        standard_first = fields[0]["field_name"]
        notes.append(ORDER_FIRST_FALLBACK.format(
            x=names[0], kind=schema.type_name(first_type), std=standard_first))
        names = [standard_first] + [n for n in names if n != standard_first]
    return [by_name[n] for n in names], notes


def effective_order(settings: Settings, stored: Any = None) -> ColumnOrder:
    """这一次真正用的列顺序：标准模板 + 存的那一串（见 ordered_fields）。不抛。"""
    fields, deferred, _skipped = template_fields(settings)
    tail = tuple(c.name for c in deferred)
    types = {body["field_name"]: body.get("type") for body in fields}
    types.update({c.name: c.type_code for c in deferred})
    ordered, notes = ordered_fields(fields, stored, tail=tail)
    names = tuple(body["field_name"] for body in ordered)
    standard = tuple(body["field_name"] for body in fields)
    return ColumnOrder(names=names, tail=tail, types=types,
                       source="stored" if names != standard else "standard",
                       notes=tuple(notes))


def stored_order(raw: Any) -> tuple[Optional[list], str]:
    """「面板设置」那一格解开之后 →（存的一串列名或 None, 有问题时给人看的一句）。

    没存过、`{}`、`"order": null` 都是标准顺序，不算问题。"""
    if raw is None or raw == {}:
        return None, ""
    if not isinstance(raw, dict):
        return None, ORDER_BAD_SHAPE
    order = raw.get("order")
    if order is None:
        return None, ""
    if isinstance(order, list) and all(isinstance(n, str) for n in order):
        return list(order), ""
    return None, ORDER_BAD_SHAPE


def order_at(raw: Any) -> Optional[int]:
    """存的那一份是哪一刻写的（毫秒）。保存时拿它当 base 判「别人刚改过」。没存过 = None。"""
    at = raw.get("at") if isinstance(raw, dict) else None
    return at if isinstance(at, int) and not isinstance(at, bool) else None


def check_save_request(payload: Any, settings: Settings) -> str:
    """存列顺序的请求，不用读「面板设置」就判得了的那几样 → action。**纯函数。**

    请求体不是对象、action 不认识、order 不是一串列名、第一列放不了索引列，都抛
    ValueError（中文，原样给人看）。面板在进「面板设置」的锁之前先查一遍
    （见 panel.Projects.save_column_order）：请求不对就不去读、更不会去建「面板设置」表。
    save_order 在锁里再查一遍。base 对不对、有没有上一份要读了当前值才知道，留在 save_order。
    """
    if not isinstance(payload, dict):
        raise ValueError(SAVE_BAD_BODY)
    action = payload.get("action", "save")
    if action not in SAVE_ACTIONS:
        raise ValueError(SAVE_BAD_ACTION)
    if action == "save":
        wanted = payload.get("order")
        if (not isinstance(wanted, list) or len(wanted) > MAX_ORDER_NAMES
                or not all(isinstance(n, str) and len(n) <= MAX_ORDER_NAME_CHARS
                           for n in wanted)):
            raise ValueError(SAVE_BAD_ORDER)
        standard = effective_order(settings)
        first = next((n.strip() for n in wanted if n.strip() in standard.names), None)
        if first is not None and standard.types.get(first) not in PRIMARY_TYPES:
            raise ValueError(SAVE_BAD_FIRST.format(
                x=first, kind=schema.type_name(standard.types.get(first))))
    return action


def save_order(current: Any, payload: Any, settings: Settings,
               now_ms: int) -> tuple[Any, list]:
    """「面板设置」update_json 里那一步（锁里、刚重读过）→（要写的值, 给人看的话）。

    payload = {"base": 毫秒|null, "action": "save"|"standard"|"previous", "order": [列名…]}。
    base 对不上抛 OrderConflict；请求不对抛 ValueError（中文，原样给人看，见 check_save_request）。

    * save：存这一串（先按 ordered_fields 整理好；整理完和标准顺序一样就存 null）。
      第一列不是文本、数字、日期直接拒，不替人改；
    * standard：恢复标准顺序（存 null，上一份留着）；
    * previous：恢复上一份。是对调：再点一次又回来。
    """
    action = check_save_request(payload, settings)
    base = payload.get("base")
    at = order_at(current)
    if isinstance(base, bool) or base != at:
        raise OrderConflict(ORDER_CONFLICT)
    current_order, problem = stored_order(current)
    notes: list = []
    if action == "save":
        wanted = payload["order"]
        standard = effective_order(settings)
        normalized = effective_order(settings, wanted)
        notes = list(normalized.notes)
        new = None if normalized.names == standard.names else list(normalized.names)
    elif action == "standard":
        new = None
    else:
        previous = current.get("previous") if isinstance(current, dict) else None
        if not isinstance(previous, dict):
            raise ValueError(SAVE_NO_PREVIOUS)
        new = stored_order(previous)[0]
    if new == current_order and not problem:
        return current, notes
    return {"at": max(now_ms, (at or 0) + 1), "order": new,
            "previous": {"at": at, "order": current_order}}, notes


def order_json(order: ColumnOrder) -> list:
    """给页面的样子：每列一项，建完再补的那 5 列标 tail，能不能放第一列也标上。"""
    tail = set(order.tail)
    return [{"name": name, "type": schema.type_name(order.types.get(name)),
             "tail": name in tail,
             "can_be_first": order.types.get(name) in PRIMARY_TYPES and name not in tail}
            for name in order.full()]


def _order_aliases() -> dict:
    """标准列名 → 线上另一套表里的叫法（表里有其中一个就算有这一列）。"""
    out = {c.name: tuple(c.aliases)
           for c in (*schema.BUSINESS_COLUMNS, *schema.TEMPLATE_ONLY_COLUMNS,
                     *schema.BOOST_COLUMNS) if c.aliases}
    out[NEXT_CHECK_COLUMN] = tuple(n for n in NEXT_CHECK_ALIASES if n != NEXT_CHECK_COLUMN)
    return out


def placement_hints(order: ColumnOrder, meta: Optional[dict], created: list, *,
                    renamed=(), similar: Optional[dict] = None) -> list:
    """补完的列在飞书里该拖到哪儿。**纯函数。**

    飞书补列只能加在表尾。照默认顺序往前找最近的、表里已经有的那一列（`meta` 是补之前
    读的字段元数据；这次建的、改名改过来的也算有），说「拖到「X」后面」。X 用表里自己的
    叫法（表里是「笔记内容」就说「笔记内容」，不说「文案」）。缺的列表里有叫法相近的
    （`similar`，即 `diff.similar`：缺「文案」、表里有「正文」），还在等人选、选了先不动
    或者改名没成的，「正文」还在原地，X 就用「正文」。按先后给：前一句拖完，
    后一句的 X 就在了。建完再补的那几列（`order.tail`）补完排在表尾，只有表里在它后面的
    那几列（默认顺序里排在它后面、又比它先在表里的）一列都没有时，才合成一句「按默认顺序
    就排在最后，不用拖」；有的（比如表里已经有「阅读量」，这次补的是排在它前面的「曝光量」），
    和前面那些列一样说「拖到「X」后面」。不在默认顺序里的列（比如「搜索关键词」）说放哪儿
    都行。每一列只出现在一句里。
    """
    created = list(created or [])
    if not created:
        return []
    made = set(created)
    renamed = set(renamed or ())
    meta = meta or {}
    similar = similar or {}
    aliases = _order_aliases()
    def present(name: str) -> str:
        """这一列在表里叫什么（补之前就在的、改名改过来的；这次建的不算）。不在 = 空串。"""
        if name in renamed or (name in meta and name not in made):
            return name
        for alias in aliases.get(name, ()):
            if alias in meta:
                return alias
        existing = similar.get(name)
        return existing if existing and existing in meta else ""

    def rank(name: str) -> int:
        """在表里的先后：0 本来就在，1 以前补过（`created` 里、又在补之前的元数据里），
        2 这次补的。补列都加在表尾，所以数大的排在数小的后面。表里没有 = -1。"""
        if name in made:
            return 1 if name in meta else 2
        return 0 if present(name) else -1

    lines: list = []
    anchor = ""
    for name in order.names:
        if name in made:
            lines.append(HINT_AFTER.format(c=name, anchor=anchor) if anchor
                         else HINT_FIRST.format(c=name))
            anchor = name
            continue
        anchor = present(name) or anchor
    tail_made: list = []
    for index, name in enumerate(order.tail):
        if name in made:
            # 补完在表尾。默认顺序里排在它后面的列，只要有一列比它先在表里，它就不在该在的位置。
            mine = rank(name)
            if any(0 <= rank(later) < mine for later in order.tail[index + 1:]):
                lines.append(HINT_AFTER.format(c=name, anchor=anchor) if anchor
                             else HINT_FIRST.format(c=name))
            else:
                tail_made.append(name)
            anchor = name
            continue
        anchor = present(name) or anchor
    if tail_made:
        lines.append(HINT_TAIL.format(names=_quoted(tail_made, limit=len(tail_made))))
    known = set(order.full())
    lines += [HINT_ANY.format(c=name) for name in created if name not in known]
    return lines


# ---------- 建好之后：把人和群加成协作者 ----------


@dataclass(frozen=True)
class SharePlan:
    """建完表要给谁开什么权限。全部来自环境变量，每次建表都一样——
    运营背后的飞书账号各不相同，所以给的是**群**（可编辑）；管理权限给
    具体的人（可管理），不再全绑在应用这个机器人身上。"""

    managers: tuple = ()       # 可管理（full_access）：手机号 / 邮箱 / ou_ 开头的 open_id
    editor_chats: tuple = ()   # 可编辑（edit）：oc_ 开头的 chat_id。应用得先在群里
    owner: str = ""            # 把所有权转给这个人（应用保留可管理）。可选
    # 给人看的名字，**只给群用**（chat_id → 「示例运营群」）。人不在这里：
    # 可管理的人是后台配的，面板上、结果里、日志里都不写是谁——手机号 / 邮箱
    # 是个人信息，面板口令又是运营共用的。人只按「FEISHU_TABLE_MANAGERS 第 N 项」称呼。
    labels: dict = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.managers or self.editor_chats or self.owner)

    def label(self, member_id: str) -> str:
        return self.labels.get(member_id) or member_id


@dataclass
class ShareResult:
    granted: list = field(default_factory=list)
    failures: list = field(default_factory=list)


# 加群失败那一句的后半：叫人把应用拉进群「再来一次」（「直接新建一张」「按上面的设置补」都能再点）。
# 「搜索指数」表的权限只开一次、没有再点的地方，manual_numbers 把这半句去掉，只留「去飞书「分享」里手动加」。
GROUP_RETRY = "。飞书要求应用本身在这个群里——群设置里把它作为机器人加进去，再来一次"


_PHONE = re.compile(r"^\+?\d{6,15}$")


def normalize_mobile(value: str) -> str:
    """去掉空格和连字符。大陆号码飞书收裸的 11 位；非大陆要带 + 区号，原样保留。"""
    return re.sub(r"[\s\-]", "", (value or "").strip())


def member_type(member_id: str) -> str:
    """一个 ID 长什么样就是什么：邮箱 / 手机号 / ou_ 开头的 open_id /
    oc_ 开头的 chat_id。认不出返回空串——宁可拒掉让人改配置，也别猜一种
    类型送给飞书。手机号不是协作者接口认的类型，要先换成 open_id
    （见 share_table）。"""
    value = (member_id or "").strip()
    if "@" in value:
        return "email"
    if value.startswith("ou_"):
        return "openid"
    if value.startswith("oc_"):
        return "openchat"
    if _PHONE.match(normalize_mobile(value)):
        return "mobile"
    return ""


def redact(text, *identifiers) -> str:
    """把人的身份从一段文字里抹掉，用「…」顶上。

    **上游的报错会回声。** 飞书对一个不认识的 open_id / 邮箱，msg 里常常
    原样带着你送过去的那个值；这段 msg 会进 `ShareResult.failures`（面板直接
    显示给运营）和运行日志。上面费劲不写身份，这里一句 `{exc}` 就全漏回去了。
    所以凡是把异常文本往外抛的地方，先过这一道。

    只抹够长的（≥3）：一个一两个字符的值抹下去会把整句话打成马赛克。
    """
    out = str(text)
    for value in identifiers:
        value = str(value or "").strip()
        if len(value) >= 3 and value in out:
            out = out.replace(value, "…")
    return out


def resolve_person(workspace: feishu.Workspace, who: str, shown: str,
                   failures: list) -> Optional[tuple[str, str]]:
    """把一个「人」的写法变成协作者接口认的 (member_type, member_id)。
    认不出 / 找不到 → 记一条失败，返回 None。

    `shown` 是这个人在失败信息里的称呼（「FEISHU_TABLE_MANAGERS 第 2 项」），
    **不是** `who` 本身：手机号 / 邮箱不进任何会显示给运营的文字。
    """
    kind = member_type(who)
    if kind in ("email", "openid"):
        return kind, who.strip()
    if kind == "mobile":
        mobile = normalize_mobile(who)
        try:
            open_id = workspace.resolve_open_id(mobile=mobile)
        except Exception as exc:                                # noqa: BLE001
            failures.append(
                f"按{shown}的手机号找用户失败：{redact(exc, who, mobile)}。要给应用开 "
                "contact:user.id:readonly（通过手机号或邮箱获取用户 ID）权限，开完发布新版本")
            return None
        if not open_id:
            failures.append(
                f"飞书里没有{shown}那个手机号对应的用户——号码要和飞书账号绑定的一致，"
                "非大陆号码带 + 区号")
            return None
        return "openid", open_id
    failures.append(f"{shown}认不出是谁：只认手机号、邮箱，或 ou_ 开头的 open_id")
    return None


def share_table(workspace: feishu.Workspace, app_token: str, plan: SharePlan,
                *, log=print) -> ShareResult:
    """按 SharePlan 给一张**应用自己建的** base 加协作者。

    一条失败不拦下一条，也不拦建表——表已经建好了，权限少给一个人的代价是
    去飞书里补一下，比「建了又建」便宜。每一步单独打日志：给谁开了什么权限
    是这套东西改别人可见范围的唯一审计线索。
    """
    result = ShareResult()
    tag = app_token[-6:]
    # 人：只按「第 N 项」称呼，成功的合成一条「可管理 N 人」。手机号 / 邮箱
    # 不进结果、不进日志——面板口令是运营共用的，管理员是谁不该从面板上看出来。
    managers_ok = 0
    for index, who in enumerate(plan.managers, 1):
        shown = f"FEISHU_TABLE_MANAGERS 第 {index} 项"
        person = resolve_person(workspace, who, shown, result.failures)
        if person is None:
            continue
        kind, member_id = person
        try:
            workspace.add_member(app_token, kind, member_id, "full_access")
        except Exception as exc:                                # noqa: BLE001
            # 报错文本先抹身份：飞书对不认识的 open_id / 邮箱常把原值回声回来。
            why = redact(exc, who, normalize_mobile(who), member_id)
            result.failures.append(f"给{shown}开可管理失败：{why}")
            log(f"🔑 [{tag}] 开可管理失败（{shown}）：{why}")
            continue
        managers_ok += 1
        log(f"🔑 [{tag}] 可管理 +1（{shown}）")
    if managers_ok:
        result.granted.append(f"可管理 {managers_ok} 人（后台配置，面板上不显示是谁）")
    for chat in plan.editor_chats:
        shown = plan.label(chat)
        if member_type(chat) != "openchat":
            result.failures.append(
                f"「{chat}」不是群 ID：群要填 oc_ 开头的 chat_id"
                "（面板「选群」或 python3 cli.py chats 能列出应用所在的群）")
            continue
        try:
            workspace.add_member(app_token, "openchat", chat, "edit")
        except Exception as exc:                                # noqa: BLE001
            result.failures.append(f"给群「{shown}」开可编辑失败：{exc}{GROUP_RETRY}")
            log(f"🔑 [{tag}] 开群可编辑失败 {shown}：{exc}")
            continue
        result.granted.append(f"群 {shown} 可编辑")
        log(f"🔑 [{tag}] 协作者 群 {shown} 可编辑")
    if plan.owner:
        shown = "FEISHU_TABLE_OWNER"
        person = resolve_person(workspace, plan.owner, shown, result.failures)
        if person is not None:
            kind, member_id = person
            try:
                workspace.transfer_owner(app_token, kind, member_id)
            except Exception as exc:                            # noqa: BLE001
                why = redact(exc, plan.owner, normalize_mobile(plan.owner), member_id)
                result.failures.append(f"把所有权转给 {shown} 配的人失败：{why}")
                log(f"🔑 [{tag}] 转移所有权失败（{shown}）：{why}")
            else:
                result.granted.append("所有权已转给后台配置的人（应用保留可管理）")
                log(f"🔑 [{tag}] 所有权 → {shown} 配的人（应用保留可管理）")
    return result


def create_monitored_table(workspace: feishu.Workspace, settings: Settings,
                           name: str, *, template: str = "full",
                           share: Optional[SharePlan] = None,
                           order: Optional[ColumnOrder] = None, order_notes=(),
                           view_name: str = DEFAULT_VIEW_NAME,
                           log=print) -> dict:
    """从零建一张监控表：建 base → 建数据表（连列带选项一次建齐）→ 补自关联列
    和公式列（要等表和被引用的列先存在）→ 按 SharePlan 加协作者。

    这条路**一次飞书都不用点**：应用自己建的 base，应用天然有完全权限，
    不需要「添加文档应用」。（这一点还没在真机上验过，见待验证清单。）

    列的先后：给了 `order`（面板上存的默认顺序，见「列的先后」）就按它发，不给就是
    标准顺序。飞书按发出去的先后建列（2026-12-08 真表验过），之后新建的视图也是这个
    先后。建完再补的 5 列永远在最后，顺序固定。默认视图在同一个请求里起名
    （`view_name`，默认「全部」；空串 = 飞书自己的名字）。

    第一次的建表请求被拒、而这次发的又和以前不一样（换了顺序或给视图起了名）时，照以前
    的请求（标准顺序、不起名）再建一次，结果里说一句——存的顺序出问题，不该让「直接
    新建一张」建不出表。建表不幂等，重发前要拿得准第一次没建上：

    * 网络断了、回包不是 JSON（-1），或者飞书回的是 `feishu.INCONCLUSIVE_CODES` 里的码
      （忙、它自己出错、超时：说明不了请求本身不对，表还可能其实建上了）——不重发，
      照旧报错；
    * 别的错误码，先读一遍新 base 里的表（`list_tables`）。base 是刚建的，里面只该有
      飞书自带的那张默认表（`create_base` 返回它的 id）：读到的正好只有它，才重发。
      还有别的表（不管叫什么，都可能是第一次建上的）、读不出来、或者读到的里面连那张
      默认表都没有（这份列表信不过），不重发，报错（「表没建成」打头、带第一次的错误码）
      点名这个 base，说第一次的表可能已经在里面了。这时 base 还没给人开权限（`share_table`
      在表建好之后），人找不到它，报错里叫人截图发 owner。

    结果里多三样：`order_source`（"stored" / "standard"，以实际发出去的为准）、
    `order_notes`（给人看的几句：按什么顺序建的、存的顺序读到了什么、最后 5 列）、
    `view_name`（默认视图实际起的名字，重发过就是空串）。
    """
    standard, deferred, skipped = template_fields(settings, template)
    fields = standard
    if order is not None:
        by_name = {body["field_name"]: body for body in standard}
        fields = [by_name[n] for n in order.names if n in by_name]
        picked = {body["field_name"] for body in fields}
        # 兜底：order 和模板对不上的列（不该有）照标准顺序接在后面，一列都不少建。
        fields += [body for body in standard if body["field_name"] not in picked]
    sent_names = [body["field_name"] for body in fields]
    standard_names = [body["field_name"] for body in standard]
    base_name = f"linkcheck · {name}"
    base = workspace.create_base(base_name)
    if not base["app_token"]:
        raise feishu.FeishuError(-1, "建 base 失败：飞书没返回 app_token")
    retry_note = ""
    try:
        table_id = workspace.create_table(base["app_token"], name, fields,
                                          default_view_name=view_name)
    except feishu.FeishuError as exc:
        differs = bool(view_name) or sent_names != standard_names
        if not differs or exc.code == -1 or exc.code in feishu.INCONCLUSIVE_CODES:
            raise
        _hold_retry_if_unsure(workspace, base, base_name, exc, log=log)
        log(f"🧱 [{base['app_token'][-6:]}] 建数据表第一次没收（[{exc.code}] {exc.msg}），"
            "新 base 里只有飞书自带的默认表，按标准顺序、不给视图起名再建一次")
        table_id = workspace.create_table(base["app_token"], name, standard)
        fields, sent_names, view_name = standard, standard_names, ""
        retry_note = RETRY_NOTE.format(msg=f"[{exc.code}] {exc.msg}")
    if not table_id:
        raise feishu.FeishuError(-1, "建数据表失败：飞书没返回 table_id")
    built = [f["field_name"] for f in fields]
    column_failures: list[str] = []
    format_steps: list[dict] = []
    for column in deferred:
        try:
            if column.name == NEXT_CHECK_COLUMN:
                # 走「换公式」脚本在真表上验过的那条路：id 引用 + 按日期显示。
                # 只发公式的话飞书按数字显示（一串像 46312 的数），运营看不懂。
                # 一档都没配时公式是 '""'（整列留空），没有日期可显示。
                as_date = column.formula != '""'
                shown = workspace.create_formula_field(
                    base["app_token"], table_id, column.name, column.formula,
                    result_type=feishu.DATE_RESULT if as_date else None)
                if as_date and not shown:
                    format_steps.append({
                        "column": column.name,
                        "step": f"「{column.name}」现在按数字显示（一串像 46312 的数）："
                                "点列名 → 编辑字段 → 「格式」选日期，不用动公式",
                        "paste": ""})
            else:
                if column.formula:
                    body = schema.create_field_body(column.name, column.type_code,
                                                    formula=column.formula)
                else:
                    body = {"field_name": column.name, "type": column.type_code,
                            "property": {"table_id": table_id, "multiple": False}}
                workspace.create_field(base["app_token"], table_id, body)
        except Exception as exc:                                # noqa: BLE001
            # 表已经建好了。一列关联列没补上，不该让整张表变成「建失败」。
            column_failures.append(f"建列「{column.name}」失败：{exc}")
            log(f"🧱 [{base['app_token'][-6:]}/{table_id}] 补列失败 {column.name}：{exc}")
        else:
            built.append(column.name)
    source = "stored" if sent_names != standard_names else "standard"
    notes = [SRC_STORED.format(x=sent_names[0]) if source == "stored" else SRC_STANDARD]
    notes += list(order_notes)
    if order is not None and not retry_note:
        notes += list(order.notes)
    if retry_note:
        notes.append(retry_note)
    tail_built = [column.name for column in deferred if column.name in built]
    if tail_built:
        notes.append(TAIL_LINE.format(names=_quoted(tail_built, limit=len(tail_built))))
    shared = share_table(workspace, base["app_token"], share, log=log) if share else ShareResult()
    steps = manual_steps(built) + format_steps
    for step in steps:
        log(f"✋ [{base['app_token'][-6:]}/{table_id}] 「{step['column']}」还要人在飞书里补一步")
    # ⚠️ 链接必须带上**新建的这张表**的 table_id。`create_base` 会顺带建一张
    # 飞书自己的默认表，返回的 base 级 url 点进去就是那一张——运营可能直接
    # 在里面开始填数据，而注册表监控的是另一张，填的东西一行都不会被巡查。
    return {"app_token": base["app_token"], "table_id": table_id,
            "url": _table_url(base.get("url") or "", base["app_token"], table_id),
            "base_url": base.get("url") or "",
            # base 里那张默认表不删——删表不可逆，不该有一个网页按钮能干。
            # 页面上说一句就够了。
            "note": "这个 base 里还有一张飞书自动建的默认表，没在监控范围内，"
                    "别往那张里填东西",
            "target": f"{base['app_token']}:{table_id}",
            "template": template,
            "columns": len(built), "built": built,
            "skipped_columns": skipped, "column_failures": column_failures,
            "manual_steps": steps,
            "shared": shared.granted, "share_failures": shared.failures,
            "order_source": source, "order_notes": notes, "view_name": view_name or ""}


def _hold_retry_if_unsure(workspace, base: dict, base_name: str,
                          exc: feishu.FeishuError, *, log=print) -> None:
    """第一次建表被拒之后、照以前的请求重发之前：新 base 里读到的正好只有飞书自带的那张
    默认表才放行。还有别的表、读不出来、或者读到的里面连默认表都没有（回包没带错误码
    也没带数据时 `_check` 当成功，`list_tables` 读出空列表——那不等于 base 是空的），
    抛 FeishuError（还是第一次的错误码），不重发。"""
    app_token = base["app_token"]
    default_id = str(base.get("default_table_id") or "")
    tag = app_token[-6:]
    try:
        tables = workspace.list_tables(app_token)
    except Exception as read_exc:                               # noqa: BLE001
        # 只放一行「[码] 原文」：str(FeishuError) 带「飞书接口报错」前缀和换行的提示。
        detail = (f"[{read_exc.code}] {read_exc.msg}" if isinstance(read_exc, feishu.FeishuError)
                  else f"{type(read_exc).__name__}: {read_exc}")
        why = HELD_UNREAD.format(base=base_name, tag=tag, exc=" ".join(detail.split())[:200])
    else:
        ids = [str(t.get("table_id") or "") for t in tables]
        others = [str(t.get("name") or t.get("table_id") or "") for t in tables
                  if str(t.get("table_id") or "") != default_id]
        if not default_id or default_id not in ids:
            why = HELD_UNREAD.format(base=base_name, tag=tag, exc=HELD_NO_DEFAULT)
        elif others:
            why = HELD_FOUND.format(base=base_name, tag=tag, found=_quoted(others, limit=3))
        else:
            return
    # 面板只显示 msg（不带错误码），错误码要放进 msg 里，和 RETRY_NOTE 一样。
    message = RETRY_HELD.format(msg=f"[{exc.code}] {exc.msg}", why=why)
    log(f"🧱 [{tag}] {message}")
    raise feishu.FeishuError(exc.code, message, exc.hint) from exc


def manual_steps(built: list) -> list:
    """建出来之后还要人在飞书里补一步的列，连要粘的原文一起。
    新建表和「补齐缺的列」都用它。

    只报**真建出来了的**：没建出来的列已经在失败清单里报着，这里再说
    「去给它挂捷径」就是把人支去找一列不存在的东西。
    """
    names = set(built)
    return [{"column": c.name, "step": c.manual_step, "paste": c.manual_paste}
            for c in readout.COLUMNS if c.manual_step and c.name in names]


def _table_url(base_url: str, app_token: str, table_id: str) -> str:
    """把飞书返回的 base 级链接改写成指向具体某张表。

    只取 scheme+host 重拼，不在原地址后面接 `?table=`——那个地址可能已经
    带了查询串，接上去就成了两个 `?`。
    """
    from urllib.parse import urlsplit

    parts = urlsplit(base_url)
    if not parts.scheme or not parts.netloc:
        # 飞书没给可用的地址时，退回 base 级原文，别拼一个假的出来。
        return base_url
    return summary.table_url(f"{parts.scheme}://{parts.netloc}",
                             app_token, table_id)


# ---------- 已有表：把「下次检查时间」换成新版公式 ----------


@dataclass(frozen=True)
class FormulaPlan:
    """一张表的「下次检查时间」该怎么处理。**纯数据，不发请求。**

    action：
        update     换成新版（current 是现在的公式，可能为空 = 读不到原文）；
                   公式已经是新版、但结果按数字显示的，也走这一支（重发一次带日期格式）
        up_to_date 已经是新版
        missing    表里没有这一列，`--apply` 会在表尾建一列（引用的列都在才会走到这）
        wrong_type 这一列不是公式列（有人手填日期？）——不动它，那会丢数据
        no_refs    公式要引用的列不全，换上去 / 建出来只会算出错误
    """

    action: str
    wanted: str
    current: str = ""
    reason: str = ""
    # 这张表里那一列实际叫什么（见 NEXT_CHECK_ALIASES）。missing 时是要建的名字。
    column: str = NEXT_CHECK_COLUMN


# 公式结果的 data_type：5 = 日期。见 feishu.DATE_RESULT。
_DATE_RESULT_TYPE = 5


def next_check_plan(settings: Settings, meta: Optional[dict]) -> FormulaPlan:
    """拿一张表的字段元数据（`fields_meta()`）判断「下次检查时间」要不要换公式。

    新版公式比老版多一支：「巡查状态 = 已失效」的行按退避节奏算（72 → 144 →
    288 小时……），和机器真正的复查节奏一致（见 rows.Row.gone_backoff_hours）。
    老版对已失效的行报的是一个**更早**的时间——不出错，但不是真话。

    那一列叫「下次检查时间」还是「下次巡查时间」都认（见 NEXT_CHECK_ALIASES），
    实际的列名放在 `plan.column` 里，换公式、建列、回执都用它。
    """
    f = settings.fields
    meta = meta or {}
    wanted = next_check_formula(settings)
    column = next_check_column(meta)
    info = meta.get(column)
    if info is not None and info.get("type") != FORMULA:
        return FormulaPlan("wrong_type", wanted, column=column,
                           reason=f"「{column}」不是公式列"
                                  f"（现在是「{schema.type_name(info.get('type'))}」），"
                                  "改类型会动这一列已有的数据，这里不动它")
    refs = (f.publish_time, f.last_updated, f.refresh_status, f.consecutive_failures)
    gaps = [c for c in refs if c not in meta]
    current = (info or {}).get("formula") or ""
    if gaps:
        return FormulaPlan("no_refs", wanted, current=current, column=column,
                           reason=f"公式要引用的列不全：缺 {'、'.join(gaps)}，"
                                  "先在面板上「补齐缺的列」")
    if info is None:
        names = "」或「".join(NEXT_CHECK_ALIASES)
        return FormulaPlan("missing", wanted, column=column,
                           reason=f"表里没有「{names}」这一列")
    if current and readout.canonical(current) == readout.canonical(wanted):
        shown_as = info.get("result_type")
        if shown_as is not None and shown_as != _DATE_RESULT_TYPE:
            return FormulaPlan("update", wanted, current=current, column=column,
                               reason="公式已经是新版，但结果按数字显示（一串像 46312 的数），"
                                      "重发一次带上日期格式")
        return FormulaPlan("up_to_date", wanted, current=current, column=column)
    # 读不到原文、或者原文里还有翻不回列名的引用（`bitable::…`）：比不了，
    # 按新版覆盖——这一列是机器算的公式，不存人填的数据，换掉不丢东西。
    return FormulaPlan("update", wanted, current=current, column=column)


def next_check_drift(settings: Settings, meta: Optional[dict]) -> str:
    """表里那一列「下次检查时间」跟这张表现在的刷新频率对不对得上。
    对不上返回一句给运营看的话，对得上（或者判断不了）返回空串。**纯函数。**

    面板每次读表都跑一遍：改了频率而公式没换，表里报的下次时间就是错的，
    运营会照着它错误地估计什么时候查——这种错不能只在改参数那一下的回执里
    闪一次，得一直挂在项目卡上，直到对上为止。

    只在**确定**对不上时才说：公式原文读不到、或者还有翻不回列名的引用
    （`bitable::…`）时比不了，不报；结果只是按数字显示的那种不算频率问题。
    """
    plan = next_check_plan(settings, meta)
    if plan.action == "wrong_type":
        return (f"「{plan.column}」不是公式列，不会跟着刷新频率变，"
                "表里显示的下次时间可能不准")
    if plan.action != "update" or plan.reason:
        return ""
    if not plan.current or "bitable::" in plan.current:
        return ""
    return (f"「{plan.column}」的公式和这张表现在的刷新频率对不上，表里显示的下次时间不准。"
            "在「加表 / 改配置」里点这张表的「参数」，保存一次就会换上")


def next_check_shadows(meta: Optional[dict]) -> str:
    """表里同时有好几列「下次…时间」时，提醒哪一列机器不管。没有返回空串。**纯函数。**

    TUGE那张表两列都在：改频率时机器换的是「下次检查时间」的公式，运营视图里
    看的却是另一列「下次巡查时间」——那一列的公式写死了 72 小时，谁也不会去换它。
    两列显示的时间不一样，运营照着不动的那一列估检查时间，看上去就像改了频率没生效。
    机器只认一列（next_check_column），另外那几列不碰：它们可能是运营自己的东西，
    删不删由人定。
    """
    meta = meta or {}
    kept = next_check_column(meta)
    others = [name for name in NEXT_CHECK_ALIASES if name in meta and name != kept]
    if not others:
        return ""
    shown = "」「".join(others)
    return (f"表里同时有「{kept}」和「{shown}」：机器只更新「{kept}」，"
            f"「{shown}」不会跟着刷新频率变，看它会估错检查时间。"
            f"删掉「{shown}」，或者在视图里只留「{kept}」")
