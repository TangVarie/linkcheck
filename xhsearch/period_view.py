"""监控面板「搜索指数（每周一贴）」那一块的 HTML（2026-12 加；数据见 manual_numbers.Feed、period_check.sheet）。

单独一个模块，和 search_daily_view 一个做法：`panel_view.overview_page` 只多两个参数、一处拼接。
表里来的每个字（项目名、代号、指标、原值、日期原文）都过 `panel_view._e`，链接只放行 http(s)
（`_safe_href`）。按钮只有一个，看情况换字：「建「搜索指数」表」、表被删了时「重新建一张」、
表建好了权限还没开时「开权限」；点了都走 POST /api/projects/manual_table（manual_numbers.create，
脚本在 panel_view._SCRIPT，认 `data-manual-create`，它的值决定确认框里说什么），成功就刷新页面。
**不链到策略面板**：两个面板互不跳（owner 12-08）。
出任何错都只这一块说一句（只有类名），不让整个监控面板出错。
"""

from __future__ import annotations

from typing import Any, Optional

from . import manual_numbers, period_check, summary
from .panel_view import _clock, _e, _icon, _safe_href

TITLE = "搜索指数（每周一贴）"
HEAD = f"<h2 id=s-index>{TITLE}</h2>"
SUB = ("监控投流每周一中午 12 点以后，把聚光「批量分析」里上周一到周日的数贴进飞书「搜索指数」表，约 10 分钟。"
       "「-」「<100」照原样贴，不要改成 0，也不要空着。贴完过 1 分钟刷新这一页；"
       "看到「正在重读」就过几秒再刷新一次。")
NO_REGISTRY = "没开：要先配 FEISHU_REGISTRY（表的位置记在登记表那个 base 的「面板设置」里）。"
NOT_CREATED = ("表还没建。点下面的按钮建一张：飞书里会多一个「linkcheck · 人工填的数」，"
               "按「新建的表给谁开权限」开给同样的人和群（群里会收到一条飞书通知）。")
BUTTON_CREATE = "建「搜索指数」表"
DELETED = ("表找不到了（在飞书里被删了？）。点「重新建一张」会在同一个 base 里再建一张空表，"
           "之前贴的数要重贴。")
BUTTON_AGAIN = "重新建一张"
NOT_SHARED = "表建好了，但权限还没开：点下面的按钮再开一次（群里会收到一条飞书通知）。"
BUTTON_SHARE = "开权限"
# 按钮上 data-manual-create 的值（panel_view._SCRIPT 按它挑确认框里的话）：
# 空 = 第一次建；again = 在原来的 base 里重建、权限沿用；again-share = 重建、权限还没开过要开；share = 只开权限。
MODE_AGAIN = "again"
MODE_AGAIN_SHARE = "again-share"
MODE_SHARE = "share"
LOADING = "正在读表，几秒后刷新。"
READ_ERROR = "这一趟没读到表（{name}），下面是 {at} 读的那份；1 分钟后再读。"
READ_ERROR_FIRST = "这一趟没读到表（{name}）；1 分钟后再读。"
REFRESHING = "正在重读（下面是 {at} 读的那份），几秒后再刷新这一页。"
MISSING_COLUMN = "表里找不到「{column}」这一列（改名或删了？改回来就行）"
EMPTY = ("表建好了，还没贴数。第一次（12-14）从 2026-09-01 贴到 12-13，"
         "品牌词那一组之外再贴 3～5 个不带品牌的品类词。")
CREATED = "建好了：{link}。{granted}。这个 base 里还有一张飞书自动建的默认表，别往那张里贴。"
NOBODY = "没开给别人（「新建的表给谁开权限」里还没配人和群）"
KEPT = "权限沿用原来那个 base 的（还是同一个 base，这次没再开、没发通知）"
SHARED_LATER = "权限这次开了：{granted}。"
SHARE_FAILED = "表建好了，但有 {n} 处权限没开成：{failures}。去飞书「分享」里手动加。"
LINK_TEXT = f"{manual_numbers.BASE_NAME} › {manual_numbers.TABLE_NAME}"
LINK_LINE = "表在这里：{link} · {at} 读的表"
# 缺必要的列时不说几行：那时根本没读行（manual_numbers.read），「共 0 行」像是贴的数没了。
ROW_COUNT = " · 共 {n} 行"
CODES = "项目代号写：{codes}"
NO_CODES = "面板上还没有项目"
OVERDUE = "该贴到 {expected}，现在填到 {filled}"
NOT_YET = "表里还没有这几个项目的数：{codes}（只有要看搜索指数的项目才贴；一天都没贴过的不算晚）"
MONDAY = "今天周一，"
ROW_WARN = ("表里 {n} 行，快到飞书单表上限（套餐默认 2,000 行）：请飞书管理员调高上限，"
            "或者告诉工程。")
PROBLEMS = "有 {n} 处要改"
FAILED = "这一块出错了，先不显示（{name}）"
COLUMNS = ("项目代号", "指标", "填到", "缺的日子", "截图读数")


def _line(text_html: str, cls: str = "mn-line") -> str:
    return f"<p class='{cls}'>{text_html}</p>"


def _note(text_html: str, icon: str = "alert-triangle", cls: str = "note") -> str:
    return f"<div class='{cls}'>{_icon(icon)}<span>{text_html}</span></div>"


def _empty(text_html: str, icon: str = "inbox") -> str:
    return f"<div class=empty>{_icon(icon)}{text_html}</div>"


def _button(label: str, mode: str = "") -> str:
    attr = f"data-manual-create={_e(mode)}" if mode else "data-manual-create"
    return (f"<p class=mn-line><button type=button class=sm {attr}>{_e(label)}</button></p>"
            "<div class=out id=manualOut role=status aria-live=polite></div>")


def _table_link(location: Optional[dict]) -> str:
    url = _safe_href((location or {}).get("url") or "")
    if not url:
        return _e(LINK_TEXT)
    return f"<a href='{_e(url)}' target=_blank rel='noopener noreferrer'>{_e(LINK_TEXT)}</a>"


def _record_link(feishu_base: str, location: Optional[dict], record_id: str) -> str:
    location = location or {}
    if not record_id or not location.get("app_token") or not location.get("table_id"):
        return ""
    url = _safe_href(summary.record_url(feishu_base or "", location["app_token"],
                                        location["table_id"], record_id))
    if not url:
        return ""
    return f"<a href='{_e(url)}' target=_blank rel='noopener noreferrer'>去飞书这一行</a>"


def _codes_line(codes: dict) -> str:
    parts = []
    for code, labels in codes.items():
        others = [label for label in labels if label != code]
        if not others:
            parts.append(_e(code))
        elif len(labels) == 1:
            parts.append(f"{_e(code)}（{_e(others[0])}）")
        else:
            parts.append(f"{_e(code)}（{'、'.join(_e(label) for label in labels)} 共用）")
    return _line(CODES.format(codes="、".join(parts) if parts else NO_CODES))


def _created_line(created: Optional[dict], location: Optional[dict], data: bool) -> str:
    """刚点过按钮的回执：开权限有没开成的一直说（24 小时内），都开成了的贴了数就不再说。

    权限这一句只说这一次点真开了的（`shared_now`）：重建一张表时 base 早开过权限、这次没开，
    说「沿用原来的」，不说「没开给别人」——那是开了、但「新建的表给谁开权限」里一个都没配。
    表早就有、这一次只补开了权限的（`exists`），不说「建好了」。"""
    if not created:
        return ""
    failures = [str(f) for f in created.get("share_failures") or []]
    if failures:
        return _note(_e(SHARE_FAILED.format(n=len(failures), failures="；".join(failures))))
    if data:
        return ""
    granted = [str(g) for g in created.get("shared") or []]
    if created.get("shared_now") is False:
        who = KEPT
    else:
        who = " · ".join(granted) if granted else NOBODY
    if created.get("state") == "exists":
        return _line(_e(SHARED_LATER.format(granted=who)))
    link = _table_link({"url": created.get("url")} if created.get("url") else location)
    return _line(CREATED.format(link=link, granted=_e(who)))


def _overdue(sheet: "period_check.Sheet", now_ms: int) -> str:
    expected = period_check.expected_to(now_ms)
    behind = sheet.behind(expected)
    if not behind:
        return ""
    shown = {s.code for s in sheet.series}
    if len(shown) <= 1:
        filled = period_check.mmdd(behind[0][1])
    else:
        filled = "、".join(f"{code} {period_check.mmdd(day)}" for code, day in behind)
    text = OVERDUE.format(expected=period_check.mmdd(expected), filled=filled)
    if period_check.monday_after_noon(now_ms):
        text = MONDAY + text
    return _note(_e(text), cls="note bad")


def _not_yet(sheet: "period_check.Sheet", codes: dict) -> str:
    """在跑的项目里，表里一天能用的数都没有的：灰字列出来，不算晚。

    「晚了」只看贴过的项目：目前只有要看搜索指数的项目才贴（其他项目先不贴），把一天都没贴过的也算晚，
    这些项目会一直亮着红框。可也不能一声不吭——漏贴了一个该贴的项目时，这一行就是看得到它的地方。"""
    if not sheet.series:
        return ""
    pasted = {s.code for s in sheet.series}
    left = [code for code in codes if code not in pasted]
    if not left:
        return ""
    return _line(_e(NOT_YET.format(codes="、".join(left))), cls="mn-line muted")


def _series_table(sheet: "period_check.Sheet") -> str:
    if not sheet.series:
        return ""
    head = "".join(f"<th>{name}</th>" for name in COLUMNS)
    rows = "".join(
        "<tr>"
        f"<td>{_e(s.code)}</td><td>{_e(s.metric)}</td>"
        f"<td><span class=num>{_e(period_check.mmdd(s.filled_to))}</span></td>"
        f"<td>{_e(period_check.gap_text(s))}</td><td>{_e(period_check.screenshot_text(s))}</td>"
        "</tr>" for s in sheet.series)
    return (f"<div class=tablewrap><table class=mn-table><thead><tr>{head}</tr></thead>"
            f"<tbody>{rows}</tbody></table></div>")


def _issue_item(issue: "period_check.Issue", feishu_base: str, location: Optional[dict]) -> str:
    parts = [_e(issue.text)]
    if issue.key not in ("dup_same", "shot_yield"):
        parts.append(f"{issue.count} 行")
    if issue.where:
        more = len(issue.where) >= period_check.SHOWN_DATES and issue.count > len(issue.where)
        parts.append("、".join(_e(w) for w in issue.where) + ("…" if more else ""))
    links = [link for link in (_record_link(feishu_base, location, rid) for rid in issue.record_ids)
             if link]
    if links:
        parts.append(" ".join(links))
    return f"<li>{' · '.join(parts)}</li>"


def _problems(sheet: "period_check.Sheet", feishu_base: str, location: Optional[dict]) -> str:
    out = ""
    if sheet.problems:
        items = "".join(_issue_item(i, feishu_base, location) for i in sheet.problems)
        out += ("<details class=fold><summary>"
                f"{_icon('alert-triangle')}<span class=fold-t>{PROBLEMS.format(n=f'<b>{sheet.problem_count}</b>')}</span>"
                "<span class=fold-hint><span class=fold-open>点开看</span>"
                "<span class=fold-close>收起</span></span></summary>"
                f"<ul class=mn-list>{items}</ul></details>")
    if sheet.infos:
        items = "".join(_issue_item(i, feishu_base, location) for i in sheet.infos)
        out += f"<ul class='mn-list muted'>{items}</ul>"
    return out


def _ready(snapshot: "manual_numbers.Snapshot", sheet: Optional["period_check.Sheet"],
           codes: dict, *, feishu_base: str, now_ms: int, offset_hours: float) -> list:
    parts: list = []
    location = snapshot.location
    read_ms = int(snapshot.read_at * 1000) if snapshot.read_at else None
    at = _clock(read_ms, now_ms, offset_hours) if read_ms else ""
    if snapshot.error:
        parts.append(_note(_e(READ_ERROR.format(name=snapshot.error, at=at))))
    for column in snapshot.missing:
        parts.append(_note(_e(MISSING_COLUMN.format(column=column)), icon="alert-circle",
                           cls="problem"))
    link = _table_link(location)
    if at:
        line = LINK_LINE.format(link=link, at=_e(at))
        if not snapshot.missing:
            line += ROW_COUNT.format(n=snapshot.row_count)
        parts.append(_line(line))
        if snapshot.refreshing and not snapshot.error:
            # 这一次打开页面才开始重读：下面还是上一次读的那份，刚贴的数要等读完再刷新才看得到。
            parts.append(_line(_e(REFRESHING.format(at=at))))
    else:
        parts.append(_line(f"表在这里：{link}"))
    if location and location.get("shared") is False:
        parts += [_note(_e(NOT_SHARED), icon="alert-circle", cls="problem"),
                  _button(BUTTON_SHARE, MODE_SHARE)]
    parts.append(_codes_line(codes))
    if snapshot.missing:
        return parts
    if sheet is None or snapshot.row_count == sheet.blank:
        parts.append(_empty(_e(EMPTY)))
        return parts
    parts.append(_overdue(sheet, now_ms))
    parts.append(_series_table(sheet))
    parts.append(_not_yet(sheet, codes))
    if snapshot.row_count >= manual_numbers.ROW_WARN:
        parts.append(_note(_e(ROW_WARN.format(n=snapshot.row_count))))
    parts.append(_problems(sheet, feishu_base, location))
    return parts


def monitor_section(snapshot: Optional["manual_numbers.Snapshot"],
                    sheet: Optional["period_check.Sheet"], labels, *, feishu_base: str,
                    now_ms: int, offset_hours: float = 8.0, closed=()) -> tuple[str, str]:
    """整块 HTML + 侧栏上的数（要改的处数，没有就是空串）。`snapshot` 是 manual_numbers.Feed.view()；
    None = 面板没接登记表。`sheet` 不给就按 `snapshot.rows`、`labels`（面板上的项目名，面板顺序）和
    `closed`（停用了的表的名字：只属于它们的代号的行不算要改）现算。"""
    try:
        return _monitor(snapshot, sheet, labels, feishu_base=feishu_base, now_ms=now_ms,
                        offset_hours=offset_hours, closed=closed)
    except Exception as exc:                                    # noqa: BLE001
        return (f"{HEAD}<p class=sub>{_e(SUB)}</p>"
                f"{_note(_e(FAILED.format(name=type(exc).__name__)))}"), ""


def _monitor(snapshot, sheet, labels, *, feishu_base: str, now_ms: int,
             offset_hours: float, closed=()) -> tuple[str, str]:
    head = f"{HEAD}<p class=sub>{_e(SUB)}</p>"
    if snapshot is None:
        return head + _empty(_e(NO_REGISTRY)), ""
    codes = period_check.codes_of(labels)
    state = snapshot.state
    if state == "ready" and sheet is None and snapshot.rows and not snapshot.missing:
        sheet = period_check.sheet(snapshot.rows, labels, period_check.beijing_today(now_ms),
                                   closed=closed)
    data = bool(sheet is not None and snapshot.row_count > sheet.blank)
    parts = [head, _created_line(snapshot.created, snapshot.location, data)]
    if state == "missing":
        parts += [_empty(_e(NOT_CREATED)), _button(BUTTON_CREATE)]
    elif state == "broken":
        parts.append(_note(_e(manual_numbers.BROKEN), icon="alert-circle", cls="problem"))
    elif state == "deleted":
        # 原来那个 base 开过权限的，重建不再开（确认框不说会发通知）；没开过的这一次会开。
        shared = bool((snapshot.location or {}).get("shared"))
        parts += [_note(_e(DELETED), icon="alert-circle", cls="problem"),
                  _button(BUTTON_AGAIN, MODE_AGAIN if shared else MODE_AGAIN_SHARE)]
    elif state == "loading":
        parts.append(_empty(_e(LOADING)))
    elif state == "error":
        parts.append(_note(_e(READ_ERROR_FIRST.format(name=snapshot.error or "?"))))
    else:
        parts += _ready(snapshot, sheet, codes, feishu_base=feishu_base, now_ms=now_ms,
                        offset_hours=offset_hours)
    count = sheet.problem_count if (state == "ready" and sheet is not None) else 0
    return "".join(parts), (str(count) if count else "")
