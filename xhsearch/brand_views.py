"""品牌对外视图的小保护（交付材料 22 §七；负责人 2026-12-08 点头）。

品牌看的是飞书里每张表上一个「独立分享视图」：只读、只露几列。表里以后
补的列，飞书默认在**已有视图里是显示着的**（12-08 在废表上看到过），所以
不管的话，下一次「补齐缺的列」就把投流、评论区这类内部列露给品牌了。
这里做两件事：

1. **补列时顺手藏起来**（`hide_new_columns`）：面板「补齐缺的列」建出新列后，
   马上在这张表的每个对外视图里把新列藏起来。藏不成就报在补列结果里，
   让人去飞书手动藏——不会让补列本身失败。
2. **每天看一眼**（`Watch`）：面板后台每天把每张在查的表的对外视图读一遍，
   露出了名单以外的列，就在**监控面板**这张表的卡片上报。只在监控面板上：
   不进往外发的日报正文、不进策略面板（那两处用的是另一份快照，见
   panel.PanelHandler._view）。

**怎么认对外视图**：视图名（去掉首尾空白）以「帖子清单」开头，比如「帖子清单」
「帖子清单 12 月」。不用「对外」两个字，因为对方看得到视图名。表单视图不算。

**名单**（`allowed_columns`，交付材料 22 §二）：反馈链接、平台、发布时间、
实时数据.评论数、评论数观测时间；老表里意思相同的叫法（「笔记链接」「发帖时间」
这类，取自 schema.COLUMN_ALIASES）也算。表的第一列（索引列）在任何视图里都
藏不掉，不报也不藏。

纪律：
- 只读视图 + 只往「隐藏的列」里**加**，绝不从里面拿掉、绝不碰视图的别的设置
  （读-改-写和写后核对都在 feishu.Bitable.hide_fields_in_view 里）。
- 日志只打个数和异常类名：不打表名、视图名、列名、任何 id。视图名和列名只出现在
  要登录才看得到的面板上。
- 全是飞书的读和改视图，不花钱。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, replace
from typing import Any, Callable, Iterable

from . import feishu, schema

PREFIX = "帖子清单"
# 这几类视图不是「一张表给人看」，名字起成「帖子清单」开头也不管。
SKIP_VIEW_TYPES = ("form",)
# 卡片上一条最多点几列的名字，多的写「等 N 列」。
MAX_NAMES = 8


def is_brand_view(view: dict) -> bool:
    name = str(view.get("view_name") or "").strip()
    return name.startswith(PREFIX) and str(view.get("view_type") or "") not in SKIP_VIEW_TYPES


def allowed_columns(settings) -> frozenset:
    """对外视图里可以露的列（索引列另算）。名单只有这一处。"""
    f = settings.fields
    names = {f.link, f.platform, f.publish_time, f.comment_count, f.count_observed_at}
    for standard in (f.link, f.publish_time):
        names.update(schema.COLUMN_ALIASES.get(standard, ()))
    return frozenset(n for n in names if n)


def _why(exc: BaseException) -> str:
    if isinstance(exc, feishu.FeishuError):
        return f"飞书 {exc.code}：{exc.msg}"[:120]
    return type(exc).__name__


# ---------------------------------------------------------------- 1. 补列时藏

def hide_new_columns(table: "feishu.Bitable", names: Iterable[str], *,
                     log: Callable[[str], None] = print) -> tuple[list[str], list[str]]:
    """把刚建出来的这几列在这张表的每个对外视图里藏起来。**从不抛。**

    返回 (做了什么, 没做成的)，都是给人看的整句：前者进补列结果的摘要，后者进
    补列结果的「没成的」。这张表没有对外视图 = 两个都空。
    """
    names = [str(n) for n in dict.fromkeys(names) if n]
    if not names:
        return [], []
    manual = f"去飞书在「{PREFIX}」开头的视图里把新建的 {len(names)} 列（{'、'.join(names)}）藏起来"
    try:
        views = [v for v in table.list_views() if is_brand_view(v)]
    except Exception as exc:                                    # noqa: BLE001
        log(f"🙈 对外视图：读不到视图列表（{type(exc).__name__}），新列没藏")
        return [], [f"新列没能在对外视图里自动藏起来：读不到这张表的视图（{_why(exc)}）——{manual}"]
    if not views:
        return [], []
    raw = table.fields_meta_raw()
    if raw is None:
        log("🙈 对外视图：读不到字段，新列没藏")
        return [], [f"新列没能在对外视图里自动藏起来：读不到这张表的列——{manual}"]
    ids: list[str] = []
    resolved_names: list[str] = []
    unresolved: list[str] = []
    for n in names:
        info = raw.get(n)
        if isinstance(info, dict) and info.get("is_primary"):
            continue
        fid = str(info.get("field_id") or "") if isinstance(info, dict) else ""
        if fid:
            ids.append(fid)
            resolved_names.append(n)
        else:
            unresolved.append(n)
    done: list[str] = []
    problems: list[str] = []
    if unresolved:
        log(f"🙈 对外视图：{len(unresolved)} 个新列找不到字段编号，没自动藏")
        problems.append(
            f"新列中 {len(unresolved)} 列找不到字段编号（{'、'.join(unresolved)}），没能在对外视图里自动藏起来——"
            f"去飞书在「{PREFIX}」开头的视图里把它们藏起来"
        )
    if not ids:
        return done, problems
    for view in views:
        try:
            added = table.hide_fields_in_view(view["view_id"], ids)
        except Exception as exc:                                # noqa: BLE001
            log(f"🙈 对外视图：有 1 个视图没藏成（{type(exc).__name__}）")
            problems.append(f"对外视图「{view['view_name']}」里新列没藏成（{_why(exc)}）——"
                            f"去飞书在这个视图里把 {'、'.join(resolved_names)} 藏起来，再看一眼它的筛选还在不在")
            continue
        done.append(f"对外视图「{view['view_name']}」里藏好了新列"
                    + (f"（{len(added)} 列）" if added else "（本来就藏着）"))
    log(f"🙈 对外视图：{len(views)} 个，藏好 {len(done)} 个，没藏成 {len(problems)} 个")
    return done, problems


# ---------------------------------------------------------------- 2. 每天看一眼

def exposed_columns(table: "feishu.Bitable", allowed: frozenset) -> list[tuple[str, list[str]]]:
    """这张表每个对外视图露出来的、名单以外的列：[(视图名, [列名, …])]。

    按表里列的顺序排。没有对外视图 = 空列表。读不到**抛**（调用方记成「没查成」，
    不能当成「一列没露」）。
    """
    views = [v for v in table.list_views() if is_brand_view(v)]
    if not views:
        return []
    raw = table.fields_meta_raw()
    if raw is None:
        raise feishu.FeishuError(-1, "读不到这张表的列")
    out = []
    for view in views:
        hidden = set(table.view_hidden_fields(view["view_id"]))
        shown = [name for name, item in raw.items()
                 if str(item.get("field_id") or "") not in hidden
                 and not item.get("is_primary") and name not in allowed]
        out.append((view["view_name"], shown))
    return out


@dataclass(frozen=True)
class Checked:
    at: float
    # ((视图名, (露出的列名, …)), …)；没有对外视图 = 空。
    views: tuple = ()
    # 没查成的原因（给面板看）。空 = 查成了。
    error: str = ""

    @property
    def clean(self) -> bool:
        return not self.error and not any(shown for _, shown in self.views)


class Watch:
    """面板后台线程：每天把每张在查的表的对外视图读一遍（PeriodCloses 那个样子）。

    节奏：面板起来后先等一会儿查一遍（每次部署都会重查，读视图不花钱）；之后
    干净的表每天查一次，露了列或没查成的表每小时再查一次——人在飞书里藏好了，
    一小时内卡片上那条就消。结果只放内存：丢了就重查，比存一格省事。
    """

    START_DELAY = 120.0
    TICK_SECONDS = 900.0
    CLEAN_EVERY = 24 * 3600.0
    RECHECK_EVERY = 3600.0
    GAP_SECONDS = 1.0

    def __init__(self, list_tables: Callable[[], list], bitable: Callable[[str, str], Any],
                 settings, *, log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep):
        self._list_tables = list_tables
        self._bitable = bitable
        self.allowed = allowed_columns(settings)
        self.log = log
        self.clock = clock
        self.sleep = sleep
        self._lock = threading.Lock()
        self._results: dict[str, Checked] = {}

    def _due(self, table_id: str, now: float) -> bool:
        with self._lock:
            last = self._results.get(table_id)
        if last is None:
            return True
        return now - last.at >= (self.CLEAN_EVERY if last.clean else self.RECHECK_EVERY)

    def tick(self) -> int:
        """查一遍到期的表，返回这次查了几张。从不抛。"""
        try:
            entries = [e for e in self._list_tables() if e.usable]
        except Exception as exc:                                # noqa: BLE001
            self.log(f"🙈 对外视图日检：读不到登记表（{type(exc).__name__}），下一轮再查")
            return 0
        live = {e.table_id for e in entries}
        with self._lock:
            for gone in [t for t in self._results if t not in live]:
                del self._results[gone]
        checked = exposed = failed = 0
        for entry in entries:
            now = self.clock()
            if not self._due(entry.table_id, now):
                continue
            if checked:
                self.sleep(self.GAP_SECONDS)
            try:
                table = self._bitable(entry.app_token, entry.table_id)
                views = exposed_columns(table, self.allowed)
                result = Checked(at=now, views=tuple((n, tuple(s)) for n, s in views))
                exposed += sum(1 for _, s in views if s)
            except Exception as exc:                            # noqa: BLE001
                result = Checked(at=now, error=_why(exc))
                failed += 1
            with self._lock:
                self._results[entry.table_id] = result
            checked += 1
        if checked:
            self.log(f"🙈 对外视图日检：查了 {checked} 张表，{exposed} 个视图露出了名单以外的列，"
                     f"{failed} 张没查成")
        return checked

    def run(self) -> None:
        self.sleep(self.START_DELAY)
        while True:
            try:
                self.tick()
            except Exception as exc:                            # noqa: BLE001
                self.log(f"🙈 对外视图日检出错（{type(exc).__name__}），下一轮再查")
            self.sleep(self.TICK_SECONDS)

    def lines(self, table_id: str) -> list[str]:
        """这张表卡片上要加的几行（并进「体检发现」那一栏）。"""
        with self._lock:
            last = self._results.get(table_id)
        if last is None:
            return []
        if last.error:
            return [f"对外视图（「{PREFIX}」开头的）这次没查成（{last.error}），一小时内自动再查"]
        out = []
        for name, shown in last.views:
            if not shown:
                continue
            listed = "、".join(shown[:MAX_NAMES])
            if len(shown) > MAX_NAMES:
                listed += f" 等 {len(shown)} 列"
            out.append(f"对外视图「{name}」露出了名单以外的列：{listed}——品牌看得到，"
                       "去飞书在这个视图里把它们藏起来（能露哪几列见 docs/运营手册.md）")
        return out

    def annotate(self, overview):
        """把每张表的那几行并进卡片的体检里。返回新的一份，传进来的不动。"""
        if overview is None:
            return overview
        projects = []
        changed = False
        for project in overview.projects:
            extra = self.lines(project.table_id)
            if extra:
                project = replace(project, health=[*project.health, *extra])
                changed = True
            projects.append(project)
        return replace(overview, projects=projects) if changed else overview
