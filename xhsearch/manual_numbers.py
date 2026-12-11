"""搜索指数（每周一贴）：人工填的那张飞书表怎么建、面板怎么读（2026-12 加，负责人 12-10 定的）。

负责人 12-10 定：搜索指数由**监控投流每周一贴**（品牌方的清单要不到）。每周一北京时间中午 12 点
以后，监控投流把聚光「批量分析」里上周一到周日的数原样贴进飞书「linkcheck · 人工填的数」里的
「搜索指数」表，约 10 分钟；面板只读这张表，列在监控面板「搜索指数（每周一贴）」那一块。
贴的规矩、每一列怎么读见 docs/表结构.md §七，读格子的纯函数在 period_check.py。

## 表只在有人点按钮时建（`create`）

监控面板上那个「建「搜索指数」表」按钮（POST /api/projects/manual_table，和「直接新建一张」同一条
路：要登录、要 CSRF 头，飞书报错翻成 400）。部署、启动、读表都不建：不然一次部署就给运营群发一条
飞书通知，崩溃重启几次就多几个没人认的 base。

* 位置记在登记表 base「面板设置」的 `manual.numbers` 那一格：
  `{"app_token", "table_id", "url", "shared": 开过权限没有, "at": 毫秒}`。用 `update_json` 写：
  日志里只打字数（`set_json` 会把整格打进日志，里面有完整的 app_token 和链接）。
* **建 base 之后立刻先记一笔**（table_id 还空着），后面哪一步失败，下一次点都在同一个 base 里接着建，
  不会再建一个 base。连这一笔都没记上的，app_token 留在这个进程里，下一次点照样用它。
* 一把模块锁把整段串起来：两个人同时点，第二个人看到的是第一个建好的，回「已经有了」。
* 权限照「直接新建一张」：`provision.share_table`，`Projects.share_plan()` 那一份（后台配的可管理的人、
  「新建的表给谁开权限」里选的群可编辑、可选的转所有权）。**加群会给群发一条飞书通知**，所以只开一次：
  - 给谁开（`share_plan()`，要读「面板设置」）在建任何东西之前先算好，读不到就整个不建，不会留下
    一张建好了、权限却开不了的表；
  - **先记上「开过」再开**：开完那一笔写不上时，下一次点也不会再给群发一遍通知。代价是记上之后、
    开完之前进程没了的那一次，权限开了一半、不再补开（日志里有开到哪）；
  - 开不成的列出来让人去飞书「分享」里手动加，不自动重试。
  记「开过」那一笔没写上的（表建好了、`shared` 还是 false），页面上说权限还没开，给一个「开权限」按钮，
  点了走同一个 `create`：表已经在，只补开权限（回执 `shared_now`）。
* 飞书建 base 时自带一张默认表，**不删**（删表不可逆，不该有一个网页按钮能干，见 provision）：
  页面上说一句别往那张里贴。

## 读（`Feed`）：后台读，页面从不等飞书

有人打开监控面板、离上次读超过 1 分钟（`FEED_TTL`）时在后台读一遍（读不到 1 分钟后再试）；
面板启动时、点「重新取数」时也读一遍。打开页面那一刻拿到的是上一次读的那份：这一次打开才开始读的，
`Snapshot.refreshing` 是真，页面上说「正在重读」，过几秒再刷新才看得到刚贴的数。
一遍是：`read_one` 读「面板设置」里表的位置那一格和流量看板执行期那一格（`board.KEY`，给下一步「这一期做出来没有」用，带筛选条件读，不把整张设置表拉回来），
读这张表的列（缺日期、原值、项目代号、指标哪一列就停，页面上点名），再把行读回来（每页 500 行）。
读这张表报错时再看一眼这个 base 里还有没有它：没有了就是被人在飞书里删了。
手里只留原样的格子；怎么算（今天是哪天、该贴到哪天）都在出页面那一刻用 period_check 算。
点过按钮（`Feed.created`）以后，点之前就开始的那一趟读完不往上盖：它读到的是建表以前的样子。

## 「项目要事」表（2026-12-11 加，飞轮更新第 1 步）

记节点、指标、方向、知识、发现的那张表（列和读格子的纯函数在 project_notes.py，怎么填见 docs/表结构.md §八）。
12-11 起运营在运营面板（/ops，ops.py）上填，不用打开这张表。照「搜索指数」这一套，只差三处：

* **只建在搜索指数那个 base 里**（`create_notes`，监控面板「建「项目要事」表」，POST /api/projects/notes_table，
  同一把模块锁）：那个 base 还没有就不建（ValueError，面板翻成 400；页面上那一块本来就说「先建搜索指数表」）。
  不建 base、不开权限（权限是 base 级的，那个 base 开过）、不发通知、从不删表；同名的表已经在了就认它。
  位置记在「面板设置」新的一格 `manual.project_notes`：`{"app_token", "table_id", "url", "at"}`，也用 `update_json` 写。
* **和搜索指数同一趟读**（`Feed`），一趟只多发一个请求：带着 7 个列名把行读回来（`read_notes`，每页 500 行），
  不先读列。读挂了先看一眼表还在不在（`list_tables`），在的话再看是不是缺了列（`fields_meta`），缺了就点名。
  只缺「附件」（12-11 加的那一列，老表、手建的表没有）不算错：当场只带前 6 列再读一遍，记下「缺附件列」
  （`NotesSnapshot.files_missing`，运营面板上说一句、给「补列」按钮），之后每一趟直接只读前 6 列，
  点「重新取数」或补了列以后再带着它试。
* 运营面板写完一行当场重读这一张（`Feed.notes_reload`，同步，只读行那一个请求），整页刷新出来就是刚写的样子。
* **位置那一格不是每一趟都读**：面板启动后第一趟、点「重新取数」以后那一趟、那一格读不懂的时候才读；
  点了按钮的直接用回执里的位置。表还没建的时候，每一趟一个请求都不多发、日志里一句不多打。

两张表各读各的：一张没读成不影响另一张，页面上各说各的（`Feed.view()` 是搜索指数，`Feed.notes_view()` 是项目要事）。

日志里只打类名，不打表里的值。不 import 搜索可见那三个模块（search_daily、trial、visibility）。
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from . import board, feishu, panel_settings, period_check, project_notes, provision

BASE_NAME = "linkcheck · 人工填的数"
TABLE_NAME = "搜索指数"
VIEW_NAME = provision.DEFAULT_VIEW_NAME
KEY = panel_settings.KEY_MANUAL

COL_DATE = period_check.COL_DATE
COL_RAW = period_check.COL_RAW
COL_CODE = period_check.COL_CODE
COL_METRIC = period_check.COL_METRIC
COL_SOURCE = period_check.COL_SOURCE
COL_NOTE = period_check.COL_NOTE
# 贴的先后就是列的先后，全是文本列（类型 1），第一列是主列。
# 没有「数值」列：把「-」「<100」贴进数字列飞书会悄悄清空那一格，看着就像没填；也没有「谁填的」：
# 飞书的记录历史里有谁改了什么。
FIELDS = [{"field_name": name, "type": 1}
          for name in (COL_DATE, COL_RAW, COL_CODE, COL_METRIC, COL_SOURCE, COL_NOTE)]
# 缺了这几列就读不下去（来源、备注可以没有）。
REQUIRED = (COL_DATE, COL_RAW, COL_CODE, COL_METRIC)
READ_COLUMNS = (COL_DATE, COL_RAW, COL_CODE, COL_METRIC, COL_SOURCE)
# 表里到这么多行就提醒：飞书单表默认上限 2,000 行（套餐不同可能不一样，见待验证清单）。
ROW_WARN = 1600
FEED_TTL = 60.0
FEED_RETRY = 60.0
PAGE_SIZE = 500
# 点完「建表」那一句回执在页面上留多久（只在这个进程里记着，重新部署就没了）。
CREATED_SHOWN_SECONDS = 24 * 3600

NOTE = "这个 base 里还有一张飞书自动建的默认表，别往那张里贴。"
BROKEN = ("表的位置那一格（登记表 base「面板设置」里的 manual.numbers）读不懂，可能被人手改过："
          "改回原样就行")

_TOKEN = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

# 「项目要事」表（见模块说明）。
NOTES_KEY = panel_settings.KEY_NOTES
NOTES_TABLE = project_notes.TABLE_NAME
NOTES_BROKEN = ("「项目要事」表的位置那一格（登记表 base「面板设置」里的 manual.project_notes）读不懂，"
                "可能被人手改过：改回原样，再点「重新取数」")
NEED_BASE = "先建搜索指数表：「项目要事」表建在搜索指数表那个 base 里，那个 base 还没有。"


class BrokenLocation(ValueError):
    """「面板设置」里表的位置那一格读不懂。不当成「没建过」：那样一点按钮就又建一个 base。"""


def location(text: Optional[str]) -> Optional[dict]:
    """那一格的原文 → `{"app_token", "table_id", "url", "shared", "at"}` 或 None（没有这一行 / 空着）。
    读不懂抛 BrokenLocation。app_token、table_id 只认字母数字和 `_-`（它们要进飞书接口的路径）。"""
    if text is None or not str(text).strip():
        return None
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise BrokenLocation(BROKEN) from exc
    if not isinstance(value, dict):
        raise BrokenLocation(BROKEN)
    app_token = value.get("app_token")
    table_id = value.get("table_id") or ""
    if (not isinstance(app_token, str) or not _TOKEN.match(app_token)
            or not isinstance(table_id, str) or (table_id and not _TOKEN.match(table_id))):
        raise BrokenLocation(BROKEN)
    url = value.get("url")
    at = value.get("at")
    return {"app_token": app_token, "table_id": table_id,
            "url": url if isinstance(url, str) else "",
            "shared": value.get("shared") is True,
            "at": at if isinstance(at, int) and not isinstance(at, bool) else None}


def _json(text: Optional[str]) -> Any:
    if text is None or not str(text).strip():
        return {}
    try:
        return json.loads(text)
    except ValueError:
        return {}


# ---------- 建表（只有人点按钮才走到这里）----------

_LOCK = threading.Lock()
# 建了 base、连第一笔都没记进「面板设置」的：{登记表 base: {app_token, url}}。下一次点接着用它。
_PENDING: dict = {}


def _now_ms() -> int:
    return int(time.time() * 1000)


def create(workspace: feishu.Workspace, store: Any, share_plan: Any, *,
           log: Callable[[str], None] = print) -> dict:
    """建「搜索指数」表（已经有了、权限也开过就什么都不做），返回给页面的回执：
    `{"state": "created" | "recreated" | "exists", "url", "shared": [开了的], "share_failures": [没开成的],
    "shared_now": 这一次点有没有真去开权限, "note", "location"}`。`share_plan` 是 provision.SharePlan，
    或者交回它的函数（权限已经开过时不用算）。

    读不到「面板设置」、飞书报错照原样抛（面板翻成 400）；那一格读不懂抛 BrokenLocation（ValueError）。
    **从不删表**，也不碰飞书自带的那张默认表。"""
    with _LOCK:
        pending_key = str(getattr(store, "app_token", "") or "")
        loc = location(store.read_one(KEY))
        # 要开权限的，先把给谁开算好（要读「面板设置」）：读不到就什么都还没建，下一次点从头来。
        plan = None
        if loc is None or not loc["shared"]:
            plan = share_plan() if callable(share_plan) else share_plan
        if loc is None and pending_key in _PENDING:
            # 上一次建了 base、记位置那一步没成：接着用那个 base，不再建一个。
            held = _PENDING[pending_key]
            loc = {"app_token": held["app_token"], "table_id": "", "url": held["url"],
                   "shared": False, "at": held["at"]}
            _save(store, loc)
            _PENDING.pop(pending_key, None)
        if loc is None:
            return _create_fresh(workspace, store, plan, pending_key, log=log)
        app_token = loc["app_token"]
        tables = workspace.list_tables(app_token)
        ids = {str(t.get("table_id") or "") for t in tables}
        if loc["table_id"] and loc["table_id"] in ids:
            state, granted, failures = "exists", [], []
        else:
            # 位置记了、表不在了（被人删了），或者上一次 base 建了、表没建成：在同一个 base 里建。
            # 同名的表已经在了（上一次其实建上了、回包没收到）就认它，不再建一张同名的。
            same = next((str(t.get("table_id") or "") for t in tables
                         if t.get("name") == TABLE_NAME and t.get("table_id")), "")
            table_id = same or _create_table(workspace, app_token)
            # 记着的链接是 base 级的还是表级的都行：_table_url 只取 scheme+host 重拼。
            loc = dict(loc, table_id=table_id,
                       url=provision._table_url(loc["url"], app_token, table_id))
            _save(store, loc)
            log(f"🧱 [{app_token[-6:]}] 「{TABLE_NAME}」表"
                + ("认回了同名的那一张" if same else "在原来的 base 里重新建了一张"))
            state, granted, failures = "recreated", [], []
        shared_now = not loc["shared"]
        if shared_now:
            granted, failures = _share(workspace, store, loc, plan, log=log)
            loc = dict(loc, shared=True)
        return _receipt(state, loc, granted, failures, shared_now)


def _create_fresh(workspace, store, plan, pending_key: str, *, log) -> dict:
    base = workspace.create_base(BASE_NAME)
    app_token = str(base.get("app_token") or "")
    if not app_token or not _TOKEN.match(app_token):
        raise feishu.FeishuError(-1, "建 base 失败：飞书没返回 app_token")
    base_url = str(base.get("url") or "")
    log(f"🧱 [{app_token[-6:]}] 建了「{BASE_NAME}」base（搜索指数表，监控面板上有人点了建表）")
    _PENDING[pending_key] = {"app_token": app_token, "url": base_url, "at": _now_ms()}
    loc = {"app_token": app_token, "table_id": "", "url": base_url, "shared": False,
           "at": _PENDING[pending_key]["at"]}
    # 先记下 base：后面哪一步失败，下一次点都在这个 base 里接着建。
    _save(store, loc)
    _PENDING.pop(pending_key, None)
    table_id = _create_table(workspace, app_token)
    loc = dict(loc, table_id=table_id, url=provision._table_url(base_url, app_token, table_id))
    _save(store, loc)
    granted, failures = _share(workspace, store, loc, plan, log=log)
    return _receipt("created", dict(loc, shared=True), granted, failures, True)


def _create_table(workspace, app_token: str) -> str:
    table_id = workspace.create_table(app_token, TABLE_NAME, FIELDS, default_view_name=VIEW_NAME)
    if not table_id or not _TOKEN.match(str(table_id)):
        raise feishu.FeishuError(-1, f"建「{TABLE_NAME}」表失败：飞书没返回 table_id")
    return str(table_id)


def _share(workspace, store, loc: dict, plan: Any, *, log) -> tuple:
    """按「新建的表给谁开权限」开一次。**先记上「开过」再开**：开完那一笔写不上时，下一次点不会再给群
    发一遍通知（开不成的也不重试：每加一个群就发一条飞书通知）。`plan` 在建任何东西之前就算好了。"""
    _save(store, dict(loc, shared=True))
    result = provision.share_table(workspace, loc["app_token"], plan, log=log)
    # 加群失败那一句叫人「把应用拉进群，再来一次」：这张表记上「开过」就不再开，页面上也没有再点的按钮，
    # 只能去飞书「分享」里手动加（页面上接着就说），那半句去掉。
    failures = [str(f).replace(provision.GROUP_RETRY, "") for f in result.failures]
    return list(result.granted), failures


def _save(store, loc: dict) -> None:
    # update_json 不是 set_json：set_json 把整格打进日志，里面有完整的 app_token 和链接。
    value = {"app_token": loc["app_token"], "table_id": loc["table_id"], "url": loc["url"],
             "shared": bool(loc["shared"]), "at": loc.get("at") or _now_ms()}
    store.update_json(KEY, lambda _current: value, {})


def _receipt(state: str, loc: dict, granted: list, failures: list, shared_now: bool) -> dict:
    return {"state": state, "url": loc["url"], "shared": granted, "share_failures": failures,
            "shared_now": bool(shared_now), "note": NOTE if state != "exists" else "",
            "location": dict(loc)}


# ---------- 建「项目要事」表（只有人点按钮才走到这里）----------


def notes_location(text: Optional[str]) -> Optional[dict]:
    """「项目要事」位置那一格的原文 → `{"app_token", "table_id", "url", "at"}` 或 None（没有这一行 / 空着）。
    读不懂抛 BrokenLocation（话是 NOTES_BROKEN）。规矩和 `location` 一样。"""
    try:
        loc = location(text)
    except BrokenLocation as exc:
        raise BrokenLocation(NOTES_BROKEN) from exc
    if loc is None:
        return None
    loc.pop("shared", None)
    return loc


def create_notes(workspace: feishu.Workspace, store: Any, *,
                 log: Callable[[str], None] = print) -> dict:
    """在搜索指数那个 base 里建「项目要事」表（已经有了就什么都不做），返回给页面的回执：
    `{"state": "created" | "recreated" | "exists", "url", "location"}`。

    搜索指数那个 base 还没有就抛 ValueError（NEED_BASE，面板翻成 400）；两格位置读不懂抛 BrokenLocation
    （也是 ValueError）；读不到「面板设置」、飞书报错照原样抛。**不建 base、不开权限、不发通知、从不删表。**
    同名的表已经在了（上一次其实建上了、记位置那一步没成）就认它，不再建一张同名的。"""
    with _LOCK:
        base = location(store.read_one(KEY))
        if base is None:
            raise ValueError(NEED_BASE)
        app_token = base["app_token"]
        before = notes_location(store.read_one(NOTES_KEY))
        tables = workspace.list_tables(app_token)
        ids = {str(t.get("table_id") or "") for t in tables}
        if (before is not None and before["app_token"] == app_token
                and before["table_id"] and before["table_id"] in ids):
            return {"state": "exists", "url": before["url"], "location": dict(before)}
        same = next((str(t.get("table_id") or "") for t in tables
                     if t.get("name") == NOTES_TABLE and t.get("table_id")), "")
        table_id = same or _create_notes_table(workspace, app_token)
        loc = {"app_token": app_token, "table_id": table_id,
               "url": provision._table_url(base["url"], app_token, table_id), "at": _now_ms()}
        _save_notes(store, loc)
        log(f"🧱 [{app_token[-6:]}] 「{NOTES_TABLE}」表"
            + ("认回了同名的那一张" if same else "建在搜索指数那个 base 里（监控面板上有人点了建表）"))
        return {"state": "created" if before is None else "recreated", "url": loc["url"],
                "location": dict(loc)}


def _create_notes_table(workspace, app_token: str) -> str:
    table_id = workspace.create_table(app_token, NOTES_TABLE, project_notes.FIELDS,
                                      default_view_name=VIEW_NAME)
    if not table_id or not _TOKEN.match(str(table_id)):
        raise feishu.FeishuError(-1, f"建「{NOTES_TABLE}」表失败：飞书没返回 table_id")
    return str(table_id)


def _save_notes(store, loc: dict) -> None:
    # 和 _save 一样用 update_json：日志里只打字数，不打 app_token 和链接。
    value = {"app_token": loc["app_token"], "table_id": loc["table_id"], "url": loc["url"],
             "at": loc.get("at") or _now_ms()}
    store.update_json(NOTES_KEY, lambda _current: value, {})


# ---------- 读表 ----------


def _cell(value: Any) -> str:
    """一格 → 原文。数字列（有人改了列类型）里的整数不带「.0」。"""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (int, float)):
        return str(value)
    return feishu.read_text(value)


def _date_cell(value: Any) -> Any:
    """日期那一格：文本照原文；被人改成日期列的，飞书给毫秒时间戳，交给 period_check 按北京时间取那一天。"""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        ms = feishu.read_timestamp_ms(value)
        return ms if ms is not None else _cell(value)
    return feishu.read_text(value)


def read(bitable: feishu.Bitable) -> dict:
    """读这张表：`{"rows": [{record_id, 日期, 原值, 项目代号, 指标, 来源}], "missing": [缺的必要列]}`。
    缺了必要列就不读行（rows 是空的）。读不到列、读不到行抛 FeishuError。"""
    meta = bitable.fields_meta()
    if meta is None:
        raise feishu.FeishuError(-1, f"读不到「{TABLE_NAME}」表的列")
    missing = [name for name in REQUIRED if name not in meta]
    if missing:
        return {"rows": [], "missing": missing}
    names = [name for name in READ_COLUMNS if name in meta]
    rows = []
    for record in bitable.search(names, page_size=PAGE_SIZE):
        cells = record.get("fields") or {}
        row = {"record_id": str(record.get("record_id") or "")}
        for name in names:
            value = cells.get(name)
            row[name] = _date_cell(value) if name == COL_DATE else _cell(value)
        rows.append(row)
    return {"rows": rows, "missing": []}


def read_notes(bitable: feishu.Bitable, columns=project_notes.COLUMNS) -> list:
    """读「项目要事」表：`[{record_id, 日期, 项目代号, 类别, 内容, 目标, 链接, 附件}]`（「附件」是
    (project_notes.Attachment, …)；`columns` 里没有它就没有这个键）。**只发读行那一个请求**
    （每页 500 行），不先读列：列不全飞书会报错，由 Feed 再去看缺了哪一列（`notes_missing`）。读不到抛 FeishuError。"""
    rows = []
    for record in bitable.search(list(columns), page_size=PAGE_SIZE):
        cells = record.get("fields") or {}
        row = {"record_id": str(record.get("record_id") or "")}
        for name in columns:
            value = cells.get(name)
            if name == project_notes.COL_FILES:
                row[name] = project_notes.attachments(value)
            else:
                row[name] = _date_cell(value) if name == project_notes.COL_DATE else _cell(value)
        rows.append(row)
    return rows


def notes_missing(bitable: feishu.Bitable) -> list:
    """「项目要事」表缺了哪几列（读挂了以后才看，含「附件」）。读不到列 = 不知道，当没缺（照原来的错报）。"""
    meta = bitable.fields_meta()
    if meta is None:
        return []
    return [name for name in project_notes.COLUMNS if name not in meta]


@dataclass(frozen=True)
class Snapshot:
    """监控面板那一块要的东西（读的时候拿的那一份，原样的格子）。

    state：loading = 还没读完第一遍；error = 一遍都没读成；missing = 表还没建；broken = 位置那一格读不懂；
    deleted = 记着的那张表在飞书里找不到了；ready = 读到了（`missing` 里是缺的必要列）。
    `error` 是最近一趟没读成的类名（空 = 这一趟读成了），`read_at` 是最近一次读成的时刻（秒）。
    `refreshing` = 拿这一份的时候后台正在重读（多半是这一次打开页面才开始的）：这一份还是上一次读的。"""

    state: str
    location: Optional[dict] = None
    rows: tuple = ()
    periods_raw: Any = field(default_factory=dict)
    read_at: Optional[float] = None
    error: str = ""
    row_count: int = 0
    missing: tuple = ()
    created: Optional[dict] = None
    refreshing: bool = False


@dataclass(frozen=True)
class NotesSnapshot:
    """监控面板「项目要事」那一小块要的东西（读的时候拿的那一份，原样的格子）。

    state 和 Snapshot 一样：loading / error / missing / broken / deleted / ready（`missing` 里是缺的列，那时不读行；
    「附件」不在里面）。`files_missing` = 表里没有「附件」列（老表、手建的表；行照读，只是运营面板传不了文件）。
    `created` 是刚点过按钮的回执（24 小时内），`refreshing` = 后台正在重读。"""

    state: str
    location: Optional[dict] = None
    rows: tuple = ()
    read_at: Optional[float] = None
    error: str = ""
    row_count: int = 0
    missing: tuple = ()
    created: Optional[dict] = None
    refreshing: bool = False
    files_missing: bool = False


def _spawn(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="panel-manual-numbers", daemon=True).start()


class Feed:
    """监控面板读「搜索指数」表，同一趟顺带读「项目要事」表：在后台读，页面只拿内存里那一份（见模块说明）。
    只读，从不建表。两张表的状态各记各的：一张没读成不影响另一张。"""

    def __init__(self, store_getter: Callable[[], Any], workspace_getter: Callable[[], Any], *,
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 spawn: Callable[[Callable[[], None]], None] = _spawn,
                 log: Callable[[str], None] = print):
        self._store_getter = store_getter
        self._workspace_getter = workspace_getter
        self._workspace: Any = None
        self._clock = clock
        self._wall = wall
        self._spawn = spawn
        self._log = log
        self._lock = threading.Lock()
        self._state = "loading"
        self._location: Optional[dict] = None
        self._rows: tuple = ()
        self._periods: Any = {}
        self._missing: tuple = ()
        self._read_at: Optional[float] = None
        self._error = ""
        self._created: Optional[dict] = None
        self._running = False
        self._again = False                # 正在读的时候又要求立刻重读（刚建完表）：读完再来一遍
        self._next = 0.0                   # 单调钟：到了这一刻才再读
        # 刚点过按钮（created）就加一。在那以前开始的那一趟读到的是建表以前的样子，读完不往上盖。
        self._gen = 0
        # 「项目要事」那一份（notes_view）。位置那一格读过一次就记着（读到「没有」也算），
        # 点「重新取数」（prime(force=True)）以后那一趟再读一次；读不懂的那一格每一趟都再读，改回来就跟上。
        self._notes_state = "loading"
        self._notes_location: Optional[dict] = None
        self._notes_rows: tuple = ()
        self._notes_missing: tuple = ()
        self._notes_read_at: Optional[float] = None
        self._notes_error = ""
        self._notes_created: Optional[dict] = None
        self._notes_known = False
        self._notes_recheck = False
        self._notes_gen = 0                # 点过「建「项目要事」表」就加一，道理同 _gen
        self._notes_no_files = False       # 上一趟看过：表里没有「附件」列（之后只读前 6 列，重新取数再试）

    def store(self) -> Any:
        """「面板设置」那张表（后台读表用的同一个 SettingsStore）。运营面板记「写作台代号」那一格用（ops.py）。"""
        return self._store_getter()

    # ---------- 什么时候读 ----------

    def prime(self, force: bool = False) -> None:
        """到点了（或 `force`）就在后台读一次，不等。"""
        with self._lock:
            if force:
                self._notes_recheck = True
                self._notes_no_files = False
            if self._running:
                self._again = self._again or force
                return
            if not force and self._clock() < self._next:
                return
            self._running = True
        self._start()

    def _start(self) -> None:
        try:
            self._spawn(self._refresh)
        except RuntimeError:
            with self._lock:
                self._running = False

    def _refresh(self) -> None:
        with self._lock:
            gen, notes_gen = self._gen, self._notes_gen
            notes_loc = self._notes_location
            recheck = self._notes_recheck or not self._notes_known
            self._notes_recheck = False
        found, error = None, ""
        store = None
        try:
            store = self._store_getter()
            found = self._read(store)
        except Exception as exc:                                # noqa: BLE001
            # 只打类名：异常的话里可能带着表里的值或链接。
            error = type(exc).__name__
            self._log(f"⚠ 搜索指数表这一趟没读到（{error}），1 分钟后再读")
        # 「项目要事」：同一趟接着读，搜索指数那张没读成也照读（各记各的）；连「面板设置」都没拿到的这一趟不读。
        notes, notes_error = None, error
        if store is not None:
            notes_error = ""
            try:
                notes = self._read_notes(store, notes_loc, recheck)
            except Exception as exc:                            # noqa: BLE001
                notes_error = type(exc).__name__
                self._log(f"⚠ 项目要事表这一趟没读到（{notes_error}），1 分钟后再读")
        with self._lock:
            if notes_gen == self._notes_gen:
                self._put_notes(notes, notes_error)
            # 这一趟开始以后有人点过按钮：读到的（或没读成）是点以前的样子，不盖掉刚记的新位置。
            # created 已经要了立刻再读一遍（_again），下一趟读的才算。
            if gen == self._gen:
                if found is not None:
                    (self._state, self._location, self._rows, self._periods,
                     self._missing) = found
                    self._read_at = self._wall()
                elif self._read_at is None and self._state == "loading":
                    self._state = "error"
                self._error = error
            self._next = self._clock() + (FEED_RETRY if error else FEED_TTL)
            again, self._again = self._again, False
            self._running = again
        if again:
            self._start()

    def _ws(self) -> Any:
        # 同一个 Workspace 一直用：它自己缓存、续 token，每一趟不用重新取。
        if self._workspace is None:
            self._workspace = self._workspace_getter()
        return self._workspace

    def _read(self, store: Any) -> tuple:
        try:
            loc = location(store.read_one(KEY))
        except BrokenLocation:
            return "broken", None, (), _json(store.read_one(board.KEY)), ()
        periods = _json(store.read_one(board.KEY))
        if loc is None or not loc["table_id"]:
            return "missing", loc, (), periods, ()
        workspace = self._ws()
        table = workspace.table(loc["app_token"], loc["table_id"])
        try:
            found = read(table)
        except feishu.FeishuError:
            ids = {str(t.get("table_id") or "") for t in workspace.list_tables(loc["app_token"])}
            if loc["table_id"] not in ids:
                return "deleted", loc, (), periods, ()
            raise
        return "ready", loc, tuple(found["rows"]), periods, tuple(found["missing"])

    def _put_notes(self, notes: Optional[tuple], error: str) -> None:
        """（拿着锁）把这一趟读到的「项目要事」记下；没读成（None）就留着上一份，只记类名。"""
        if notes is not None:
            (self._notes_state, self._notes_location, self._notes_rows,
             self._notes_missing, self._notes_no_files) = notes
            self._notes_known = self._notes_state != "broken"
            self._notes_read_at = self._wall()
        elif self._notes_read_at is None and self._notes_state == "loading":
            self._notes_state = "error"
        self._notes_error = error

    def _read_notes(self, store: Any, loc: Optional[dict], recheck: bool) -> tuple:
        """「项目要事」这一趟：(state, location, rows, missing, 缺不缺「附件」列)。位置那一格只在 `recheck` 时读
        （见 __init__）；表还没建就什么请求都不发。读挂了先看表还在不在，在的话再看缺没缺列：只缺「附件」就只带
        前 6 列再读一遍（之后每一趟直接这样读），缺别的就点名，都不是就照原样抛。"""
        if recheck:
            try:
                loc = notes_location(store.read_one(NOTES_KEY))
            except BrokenLocation:
                return "broken", None, (), (), False
        if loc is None or not loc["table_id"]:
            return "missing", loc, (), (), False
        workspace = self._ws()
        table = workspace.table(loc["app_token"], loc["table_id"])
        short = self._notes_no_files
        try:
            rows = read_notes(table, project_notes.TEXT_COLUMNS if short else project_notes.COLUMNS)
        except feishu.FeishuError:
            ids = {str(t.get("table_id") or "") for t in workspace.list_tables(loc["app_token"])}
            if loc["table_id"] not in ids:
                return "deleted", loc, (), (), False
            missing = notes_missing(table)
            no_files = project_notes.COL_FILES in missing
            missing = [name for name in missing if name != project_notes.COL_FILES]
            if missing:
                return "ready", loc, (), tuple(missing), no_files
            if short or not no_files:
                raise
            self._notes_no_files = True
            return "ready", loc, tuple(read_notes(table, project_notes.TEXT_COLUMNS)), (), True
        return "ready", loc, tuple(rows), (), short

    def notes_reload(self, *, files: bool = False) -> None:
        """运营面板写完一行以后：当场把「项目要事」表重读一遍（只这一张、同步、等它读完），整页刷新出来就是刚写的样子。
        `files`：刚补了「附件」列，这一次带着它读。点这之前就在后台读的那一趟读完不往上盖（读到的是写以前的样子）。
        读不成留着上一份、记类名（日志里只打类名），下一趟后台照常读。从不抛。"""
        with self._lock:
            self._notes_gen += 1
            gen = self._notes_gen
            loc = self._notes_location
            recheck = not self._notes_known
            if files:
                self._notes_no_files = False
        notes, error = None, ""
        try:
            store = self._store_getter() if recheck else None
            notes = self._read_notes(store, loc, recheck)
        except Exception as exc:                                # noqa: BLE001
            error = type(exc).__name__
            self._log(f"⚠ 项目要事表写完重读没成（{error}），1 分钟内后台再读")
        with self._lock:
            if gen == self._notes_gen:
                self._put_notes(notes, error)

    # ---------- 页面拿的那一份 ----------

    def view(self) -> Snapshot:
        """内存里那一份。**从不抛、从不等飞书**：到点了顺手在后台重读。"""
        try:
            self.prime()
        except Exception as exc:                                # noqa: BLE001
            self._log(f"⚠ 搜索指数表没能开始重读（{type(exc).__name__}）")
        with self._lock:
            created = self._created
            if created is not None and self._wall() - created["at"] > CREATED_SHOWN_SECONDS:
                created = self._created = None
            return Snapshot(state=self._state, location=dict(self._location) if self._location else None,
                            rows=self._rows, periods_raw=self._periods, read_at=self._read_at,
                            error=self._error, row_count=len(self._rows), missing=self._missing,
                            created=dict(created) if created else None, refreshing=self._running)

    def created(self, result: dict) -> None:
        """刚点过按钮：把回执记下（页面上说一句建好了、权限开给了谁、哪几处没开成），位置先换成新的，
        立刻重读。表早就有、这一次只补开了权限的（`exists` + `shared_now`）也记：没开成的要在页面上说
        （按钮那边只刷新页面，不看回包）；只是不清掉手里读到的行。什么都没做的 `exists` 不记。
        记了的，点之前就在读的那一趟读完不往上盖（它读到的是建表以前的样子：没建、被删了、权限没开），
        上一趟没读成的那句也清掉：按钮刷新出来的页面不自相矛盾，等这里要的那一趟重读。"""
        state = result.get("state")
        loc = result.get("location")
        fresh = state in ("created", "recreated")
        failures = list(result.get("share_failures") or [])
        with self._lock:
            if isinstance(loc, dict) and (fresh or result.get("shared_now") or failures):
                self._created = {"state": state, "url": str(result.get("url") or ""),
                                 "shared": list(result.get("shared") or []),
                                 "share_failures": failures,
                                 "shared_now": bool(result.get("shared_now")),
                                 "at": self._wall()}
                self._location = dict(loc)
                if fresh:
                    self._state, self._rows, self._missing = "ready", (), ()
                # 正在读的那一趟是点以前开始的，读完不往上盖；上一趟没读成的那句也不留（马上就重读）。
                self._gen += 1
                self._error = ""
                if self._state == "error":
                    self._state = "loading"        # 一遍都还没读成过：页面说正在读
        self.prime(force=True)

    # ---------- 「项目要事」那一份 ----------

    def notes_view(self) -> NotesSnapshot:
        """「项目要事」内存里那一份。和 `view` 一样**从不抛、从不等飞书**：到点了顺手在后台重读（两张表同一趟）。"""
        try:
            self.prime()
        except Exception as exc:                                # noqa: BLE001
            self._log(f"⚠ 项目要事表没能开始重读（{type(exc).__name__}）")
        with self._lock:
            created = self._notes_created
            if created is not None and self._wall() - created["at"] > CREATED_SHOWN_SECONDS:
                created = self._notes_created = None
            return NotesSnapshot(state=self._notes_state,
                                 location=dict(self._notes_location) if self._notes_location else None,
                                 rows=self._notes_rows, read_at=self._notes_read_at,
                                 error=self._notes_error, row_count=len(self._notes_rows),
                                 missing=self._notes_missing,
                                 created=dict(created) if created else None, refreshing=self._running,
                                 files_missing=self._notes_no_files)

    def notes_created(self, result: dict) -> None:
        """刚点过「建「项目要事」表」：建了（或重建、认回了同名的）就记下回执（页面上说一句建好了），位置换成新的，
        点之前就在读的那一趟读完不往上盖；什么都没做的 `exists` 不记。都立刻重读。"""
        loc = result.get("location")
        if isinstance(loc, dict) and result.get("state") in ("created", "recreated"):
            with self._lock:
                self._notes_created = {"state": result.get("state"),
                                       "url": str(result.get("url") or ""), "at": self._wall()}
                self._notes_location = dict(loc)
                self._notes_known = True
                self._notes_state, self._notes_rows, self._notes_missing = "ready", (), ()
                self._notes_no_files = False
                self._notes_gen += 1
                self._notes_error = ""
        self.prime(force=True)
