"""「搜索指数（每周一贴）」在两个面板上的 HTML（2026-12 加；数据见 manual_numbers.Feed、period_check）。

* 监控面板那一块（`monitor_section`）：表在哪、项目代号怎么写、填到哪天、哪几行要改。标题下面一两行
  「今天该补：DEMO 12-14 中午后补贴 12-11～12-13 的指数」「早该补：…（已过期 N 天）」「之后要补：…」（`paste_note`，飞轮更新第 9 步）：
  策略页块③那一份里起量组 a～a+2 还有没贴的日子才有，补上了就没有；策略页不放这一句。
* 监控面板那一块下面的「项目要事」（`notes_section`，2026-12-11 加，飞轮更新第 1 步）：那张表建了没有、
  共几行、哪几行读不懂（按第几行、哪天点名，从不照抄「内容」）。12-11 起运营在运营面板（/ops）上填，这一小块多一句
  「以后在运营面板上填」（`NOTES_OPS`，只写字、不带链接：三个面板不互相跳），别的照旧。按钮「建「项目要事」表」走
  POST /api/projects/notes_table（manual_numbers.create_notes，脚本认 `data-notes-create`）；搜索指数表
  还没有时按钮不能点，旁边写「先建上面的「搜索指数」表」。策略面板这一步一个字不变。
* 建表 / 开权限的按钮旁边都有一句（`.why`，12-12 界面小改排期第 5 行）：点不了的写为什么、什么时候能点；
  能点的写点了会怎样（会不会开权限、群里会不会收到飞书通知），不用点开确认框才知道。页面上的字不写 base、
  不露错误名（「这一趟没读到表」不再带类名）。
* 策略面板「这一期做出来没有」（`section`、页头那一小段 `head_bit`，2026-12 第二步加）：
  一个项目一句判断或「数摆在这」、灰字注、建议、最多三张卡、一张逐日的图（`chart_svg`，服务端画的 SVG），
  折起来的「再比一段」（普通链接）、「逐日明细」，整块最后一个「怎么算的」。句子、卡片上的字全是
  period_check 拼好的纯文本，这里只排版、转义。图上投流记录的竖线、块③爆帖起量组的小三角（第 4 步 4c 加）
  也是算好的数：竖线是 period_check.boost_days，小三角是 panel 传进来的块③那一份（after_burst.surges_by_table）。
  图上搜索指数异动的记号（飞轮更新第 7 步，`index_marks`）：高点那天在线上的点外面一个圈，走低那 7 天在横轴上面
  一道细横线，图例多一行；页头「搜索指数填到 …」下面一句「指数异动：…」（`index_head`），只摆数。一个异动都没有时
  这一块、页头和加它以前一字不差。

单独一个模块，和 search_daily_view 一个做法：`panel_view` 的两个页面函数只多几个参数、一处拼接。
表里来的每个字（项目名、代号、指标、原值、日期原文）都过 `panel_view._e`，外链只放行 http(s)
（`_safe_href`）；策略面板上「再比一段」那几个链接是本页的相对地址，只放行 `/strategy?` 开头的
（`_local_href`）。监控面板的按钮只有一个，看情况换字：「建「搜索指数」表」、表被删了时「重新建一张」、
表建好了权限还没开时「开权限」；点了都走 POST /api/projects/manual_table（manual_numbers.create，
脚本在 panel_view._SCRIPT，认 `data-manual-create`，它的值决定确认框里说什么），成功就刷新页面。
策略面板那一块只看：没有按钮、表单、脚本，不发请求。
**三个面板不互相跳，统一从工作台进**（owner 12-08 / 12-11）：监控那一块不链策略面板、运营面板（说到运营面板只写字），
策略那一块说到监控面板上的按钮只写字。
出任何错都只这一块说一句人话（类名只在悬停提示里），不让整个页面出错。
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Optional

from . import after_burst, index_marks, manual_numbers, period_check, project_notes, summary
from .panel_view import _clock, _e, _icon, _safe_href, _strat_fold, _strat_how

TITLE = "搜索指数（每周一贴）"
HEAD = f"<h2 id=s-index>{TITLE}</h2>"
SUB = ("监控投流每周一中午 12 点以后，把聚光「批量分析」里上周一到周日的数贴进飞书「搜索指数」表，约 10 分钟。"
       "「-」「<100」照原样贴，不要改成 0，也不要空着。贴完过 1 分钟刷新这一页；"
       "看到「正在重读」就过几秒再刷新一次。")
NO_REGISTRY = "没开：面板还没接上飞书里的登记表（表建在哪要记在那里），截图发 owner。"
NOT_CREATED = "表还没建：监控投流每周贴的数没地方放。点下面的按钮建一张。"
BUTTON_CREATE = "建「搜索指数」表"
DELETED = "表找不到了（在飞书里被删了？），点下面的按钮再建一张。"
BUTTON_AGAIN = "重新建一张"
NOT_SHARED = "表建好了，但权限还没开：别人在飞书里还打不开这张表。"
BUTTON_SHARE = "开权限"
# 按钮旁边那一句：点了会怎样（原来只在确认框里说，现在点之前就看得到）。
WHY_CREATE = (f"点了会在飞书里建一个多维表格「{manual_numbers.BASE_NAME}」，按「新建的表给谁开权限」"
              "开给同样的人和群，群里会收到一条飞书通知。")
WHY_AGAIN = "点了会在原来的地方再建一张空表，之前贴的数要重贴；权限照旧，不再发通知。"
WHY_AGAIN_SHARE = ("点了会在原来的地方再建一张空表，之前贴的数要重贴；还会按「新建的表给谁开权限」开权限，"
                   "群里会收到一条飞书通知。")
WHY_SHARE = "点了会按「新建的表给谁开权限」开给同样的人和群，群里会收到一条飞书通知。"
# 按钮上 data-manual-create 的值（panel_view._SCRIPT 按它挑确认框里的话）：
# 空 = 第一次建；again = 在原来的 base 里重建、权限沿用；again-share = 重建、权限还没开过要开；share = 只开权限。
MODE_AGAIN = "again"
MODE_AGAIN_SHARE = "again-share"
MODE_SHARE = "share"
LOADING = "正在读表，几秒后刷新。"
# 不露错误名（共通第 4 条）：调用的地方照旧传 name，句子里不用（日志里有类名）。
READ_ERROR = "这一趟没读到表，下面是 {at} 读的那份；1 分钟后再读。"
READ_ERROR_FIRST = "这一趟没读到表；1 分钟后再读。"
REFRESHING = "正在重读（下面是 {at} 读的那份），几秒后再刷新这一页。"
MISSING_COLUMN = "表里找不到「{column}」这一列（改名或删了？改回来就行）"
# 聚光的搜索指数一次最多拉 90 天（12-11 owner 自测发现）：超过就分几段拉，贴进同一张表。
# 不写具体日期：表重建、清空以后也是这一句，写死的日期一过就会让人漏贴最近几天。
# 起点要盖住对照段：策略面板的判词比「开始前 7 天」（period_check.PRE_DAYS，闸 G3 要满 7 天有数），
# 自动对照的上一期整段都要有数，所以从执行期开始前至少 7 天、有上一期的从上一期开始那天贴起。
EMPTY = ("表建好了，还没贴数。从执行期开始前至少 7 天（有上一期要对照的，从上一期开始那天）贴到昨天："
         "聚光一次最多拉 90 天，超过就分几段拉，贴进同一张表；品牌词那一组之外再贴 3～5 个不带品牌的品类词。")
CREATED = "建好了：{link}。{granted}。这个多维表格里还有一张飞书自动建的默认表，别往那张里贴。"
NOBODY = "没开给别人（「新建的表给谁开权限」里还没配人和群）"
KEPT = "权限照旧（还是原来那个多维表格，这次没再开、没发通知）"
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
ROW_WARN = "表里 {n} 行，快到飞书单表上限（套餐默认 2,000 行）：截图发 owner。"
PROBLEMS = "有 {n} 处要改"
# 出错的类名不上页面（和 directions_view 等几块一样），放进悬停提示（排查用）。
FAILED = "这一块这次没算出来，别的块不受影响；刷新一次还这样就截图发 owner。"
COLUMNS = ("项目代号", "指标", "填到", "缺的日子", "截图读数")


def _line(text_html: str, cls: str = "mn-line") -> str:
    return f"<p class='{cls}'>{text_html}</p>"


def _note(text_html: str, icon: str = "alert-triangle", cls: str = "note", title: str = "") -> str:
    tip = f" title='{_e(title)}'" if title else ""
    return f"<div class='{cls}'{tip}>{_icon(icon)}<span>{text_html}</span></div>"


def _empty(text_html: str, icon: str = "inbox") -> str:
    return f"<div class=empty>{_icon(icon)}{text_html}</div>"


def _why(button_html: str, why: str) -> str:
    """按钮 + 旁边一句（`.why`：窄了就折到按钮下面）。`why` 空就只摆按钮。"""
    if not why:
        return f"<p class=mn-line>{button_html}</p>"
    return f"<p class=why>{button_html}<span>{_e(why)}</span></p>"


def _button(label: str, mode: str = "", why: str = "") -> str:
    attr = f"data-manual-create={_e(mode)}" if mode else "data-manual-create"
    return (_why(f"<button type=button class=sm {attr}>{_e(label)}</button>", why)
            + "<div class=out id=manualOut role=status aria-live=polite></div>")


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
                  _button(BUTTON_SHARE, MODE_SHARE, WHY_SHARE)]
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
                    now_ms: int, offset_hours: float = 8.0, closed=(), paste: str = "") -> tuple[str, str]:
    """整块 HTML + 侧栏上的数（要改的处数，没有就是空串）。`snapshot` 是 manual_numbers.Feed.view()；
    None = 面板没接登记表。`sheet` 不给就按 `snapshot.rows`、`labels`（面板上的项目名，面板顺序）和
    `closed`（停用了的表的名字：只属于它们的代号的行不算要改）现算。`paste` 是 `paste_note` 拼好的那一句
    （起量后要补贴哪几天的指数），摆在标题和说明下面；空串就不摆。"""
    try:
        return _monitor(snapshot, sheet, labels, feishu_base=feishu_base, now_ms=now_ms,
                        offset_hours=offset_hours, closed=closed, paste=paste)
    except Exception as exc:                                    # noqa: BLE001
        return (f"{HEAD}<p class=sub>{_e(SUB)}</p>"
                f"{_note(_e(FAILED), title=type(exc).__name__)}"), ""


def _monitor(snapshot, sheet, labels, *, feishu_base: str, now_ms: int,
             offset_hours: float, closed=(), paste: str = "") -> tuple[str, str]:
    head = f"{HEAD}<p class=sub>{_e(SUB)}</p>{paste}"
    if snapshot is None:
        return head + _empty(_e(NO_REGISTRY), icon="lock"), ""
    codes = period_check.codes_of(labels)
    state = snapshot.state
    if state == "ready" and sheet is None and snapshot.rows and not snapshot.missing:
        sheet = period_check.sheet(snapshot.rows, labels, period_check.beijing_today(now_ms),
                                   closed=closed)
    data = bool(sheet is not None and snapshot.row_count > sheet.blank)
    parts = [head, _created_line(snapshot.created, snapshot.location, data)]
    if state == "missing":
        parts += [_empty(_e(NOT_CREATED), icon="table"), _button(BUTTON_CREATE, why=WHY_CREATE)]
    elif state == "broken":
        parts.append(_note(_e(manual_numbers.BROKEN), icon="alert-circle", cls="problem"))
    elif state == "deleted":
        # 原来那个 base 开过权限的，重建不再开（确认框、按钮旁那句都不说会发通知）；没开过的这一次会开。
        shared = bool((snapshot.location or {}).get("shared"))
        parts += [_note(_e(DELETED), icon="alert-circle", cls="problem"),
                  _button(BUTTON_AGAIN, MODE_AGAIN if shared else MODE_AGAIN_SHARE,
                          WHY_AGAIN if shared else WHY_AGAIN_SHARE)]
    elif state == "loading":
        parts.append(_empty(_e(LOADING)))
    elif state == "error":
        parts.append(_note(_e(READ_ERROR_FIRST.format(name=snapshot.error or "?"))))
    else:
        parts += _ready(snapshot, sheet, codes, feishu_base=feishu_base, now_ms=now_ms,
                        offset_hours=offset_hours)
    count = sheet.problem_count if (state == "ready" and sheet is not None) else 0
    return "".join(parts), (str(count) if count else "")


# ---------- 监控面板：起量后补贴哪几天的指数（飞轮更新第 9 步）----------

# 今天该补的和早过了的用提示样式（.note），以后才该补的一行普通灰字（2026-12-13 拆成两行：
# 原来挤在一句里、同一个颜色，分不出哪个今天就要补）。早过了的单独一行「早该补」、每件后面写过了几天
# （第二轮：原来也写「今天该补」，一件 12-06 的到 12-14 还说今天）。
PASTE_LATE = "早该补：{items}"
PASTE_TODAY = "今天该补：{items}"
PASTE_LATER = "之后要补：{items}"
PASTE_ITEM = "{code} {due} 中午后补贴 {start}～{end} 的指数"
PASTE_OVERDUE = "（已过期 {days} 天）"


def paste_note(result: Optional["after_burst.Result"], today: date) -> str:
    """「搜索指数（每周一贴）」标题下面那一两行：该补的那天是今天或已经过了的，用现有的提示样式（`.note`）
    该补的那天就是今天：「今天该补：DEMO 12-14 中午后补贴 12-11～12-13 的指数；DEMO2 …」；早过了的另起一个提示框
    「早该补：DEMO 12-06 中午后补贴 12-03～12-05 的指数（已过期 8 天）」，排在今天的前面；以后才该补的另起一行
    普通灰字（`.mn-line`）「之后要补：…」。没有的那种就不出。
    `result` 是策略页块③那一份（after_burst.build），要补的是 after_burst.paste_due 挑出来的（起量组 a～a+2 里
    还有没贴的日子；补上了就不在里面）。字都转义。没有要补的、`result` 是 None、出任何错都是空串（这一块照旧）。"""
    try:
        due = after_burst.paste_due(result, today)
        if not due:
            return ""
        mmdd = period_check.mmdd

        def items(rows):
            return "；".join(PASTE_ITEM.format(code=code, due=mmdd(when), start=mmdd(start), end=mmdd(end))
                            + (PASTE_OVERDUE.format(days=(today - when).days) if when < today else "")
                            for code, start, end, when in rows)
        late = [row for row in due if row[3] < today]
        now = [row for row in due if row[3] == today]
        later = [row for row in due if row[3] > today]
        return ((_note(_e(PASTE_LATE.format(items=items(late)))) if late else "")
                + (_note(_e(PASTE_TODAY.format(items=items(now)))) if now else "")
                + (_line(_e(PASTE_LATER.format(items=items(later)))) if later else ""))
    except Exception:                                           # noqa: BLE001
        return ""


# ---------- 监控面板「项目要事」（2026-12-11 加，飞轮更新第 1 步）----------
#
# 接在「搜索指数（每周一贴）」那一块后面，同一个 base、同一趟后台读（manual_numbers.Feed.notes_view()）。
# 只说表建了没有、共几行、哪几行要改。表是运营在运营面板（/ops）上填的；策略页读它（飞轮更新第 2、3 步）。

NOTES_TITLE = project_notes.TABLE_NAME
# 不加新样式（样式表是几个页面共用的，加一条策略页的字节就变了）：借「加表 / 改配置」框里发丝线隔开的小节
# （.share）和那个框的小标题（.addbox-t），不用显示字体（「事」不在 BW Display 子集里）。
NOTES_OPEN = "<div class=share id=s-notes>"
NOTES_HEAD = f"<p class=addbox-t>{NOTES_TITLE}</p>"
NOTES_SUB = ("节点、指标、方向、知识、发现，一行一件事；这张表和「搜索指数」表放在同一个飞书多维表格里。"
             "不写金额，不开对外视图。这里只点名读不懂的行。")
NOTES_NOT_CREATED = "表还没建：运营面板要有这张表才能用。点下面的按钮建一张。"
NOTES_NEED_BASE = "表还没建：它要和「搜索指数」表放在一起，那张表还没建。"
NOTES_WAIT_BASE = "表还没建：「搜索指数」表那一块还没读到，读到以后才知道能不能建。"
NOTES_BUTTON = "建「项目要事」表"
NOTES_DELETED = "表找不到了（在飞书里被删了？），点下面的按钮再建一张，之前记的要重记。"
# 按钮旁边那一句（运营面板表没建那一屏也用 NOTES_WHY_AGAIN）。
NOTES_WHY = "点了会建在「搜索指数」表旁边，权限跟着那张表，不另开，群里不会收到通知。"
NOTES_WHY_NEED = "先建上面的「搜索指数」表，这张才能建。"
NOTES_WHY_WAIT = "读到「搜索指数」表以后才能点，过 1 分钟刷新再看。"
NOTES_WHY_BROKEN = "上面「搜索指数」表那一块先修好，这张才能建。"
NOTES_WHY_AGAIN = "点了会在「搜索指数」表旁边再建一张空表；权限跟着那张表，不另开，群里不会收到通知。"
NOTES_EMPTY = "表建好了，还没填。运营在运营面板上把每个在跑项目的节点、指标各记一行。"
# 运营面板（/ops，2026-12-11 加）：这张表以后在那一页上填。只写字、不带链接（三个面板不互相跳，owner 12-11）。
NOTES_OPS = "以后在运营面板上填，不用打开这张表。"
NOTES_CREATED = "建好了：{link}。权限跟着「搜索指数」表，这次没再开、没发通知。"
NOTES_LINK_TEXT = f"{manual_numbers.BASE_NAME} › {project_notes.TABLE_NAME}"
NOTES_PROBLEMS = "有 {n} 行要改"
NOTES_ROW = "第 {row} 行"
NOTES_MORE = "还有 {n} 条"
# 「有 N 行要改」最多列几行，多的只说还有几条。
NOTES_SHOWN = 10
NOTES_MODE_AGAIN = "again"


def _notes_button(label: str, mode: str = "", *, enabled: bool = True, why: str = "") -> str:
    if not enabled:
        return _why(f"<button type=button class=sm disabled>{_e(label)}</button>", why)
    attr = f"data-notes-create={_e(mode)}" if mode else "data-notes-create"
    return (_why(f"<button type=button class=sm {attr}>{_e(label)}</button>", why)
            + "<div class=out id=notesOut role=status aria-live=polite></div>")


def _notes_link(location: Optional[dict]) -> str:
    url = _safe_href((location or {}).get("url") or "")
    if not url:
        return _e(NOTES_LINK_TEXT)
    return f"<a href='{_e(url)}' target=_blank rel='noopener noreferrer'>{_e(NOTES_LINK_TEXT)}</a>"


def _notes_problem(problem: "project_notes.RowProblem", feishu_base: str, location: Optional[dict]) -> str:
    """一行要改的：第几行 · 哪天（读得懂才写）· 哪几处不对 · 去飞书这一行。不照抄「内容」。"""
    parts = [_e(NOTES_ROW.format(row=problem.row))]
    if problem.day is not None:
        parts.append(_e(period_check.mmdd(problem.day)))
    parts.append(_e("；".join(problem.texts)))
    link = _record_link(feishu_base, location, problem.record_id)
    if link:
        parts.append(link)
    return f"<li>{' · '.join(parts)}</li>"


def _notes_problems(found: "project_notes.Sheet", feishu_base: str, location: Optional[dict]) -> str:
    if not found.problems:
        return ""
    items = "".join(_notes_problem(p, feishu_base, location) for p in found.problems[:NOTES_SHOWN])
    left = len(found.problems) - NOTES_SHOWN
    if left > 0:
        items += f"<li class=muted>{_e(NOTES_MORE.format(n=left))}</li>"
    n = f"<b>{len(found.problems)}</b>"
    return ("<details class=fold><summary>"
            f"{_icon('alert-triangle')}<span class=fold-t>{NOTES_PROBLEMS.format(n=n)}</span>"
            "<span class=fold-hint><span class=fold-open>点开看</span>"
            "<span class=fold-close>收起</span></span></summary>"
            f"<ul class=mn-list>{items}</ul></details>")


def _notes_ready(notes: "manual_numbers.NotesSnapshot", labels, *, feishu_base: str, now_ms: int,
                 offset_hours: float, closed) -> list:
    parts: list = []
    location = notes.location
    read_ms = int(notes.read_at * 1000) if notes.read_at else None
    at = _clock(read_ms, now_ms, offset_hours) if read_ms else ""
    if notes.error:
        parts.append(_note(_e(READ_ERROR.format(name=notes.error, at=at))))
    for column in notes.missing:
        parts.append(_note(_e(MISSING_COLUMN.format(column=column)), icon="alert-circle", cls="problem"))
    link = _notes_link(location)
    if at:
        line = LINK_LINE.format(link=link, at=_e(at))
        if not notes.missing:
            line += ROW_COUNT.format(n=notes.row_count)
        parts.append(_line(line))
        if notes.refreshing and not notes.error:
            parts.append(_line(_e(REFRESHING.format(at=at))))
    else:
        parts.append(_line(f"表在这里：{link}"))
    if notes.missing:
        return parts
    found = project_notes.sheet(notes.rows, labels, period_check.beijing_today(now_ms), closed=closed)
    if found.rows == found.blank:
        parts.append(_empty(_e(NOTES_EMPTY)))
        return parts
    parts.append(_notes_problems(found, feishu_base, location))
    return parts


def notes_section(snapshot: Optional["manual_numbers.Snapshot"],
                  notes: Optional["manual_numbers.NotesSnapshot"], labels, *, feishu_base: str,
                  now_ms: int, offset_hours: float = 8.0, closed=()) -> str:
    """「项目要事」那一小块 HTML。`snapshot` 是搜索指数那一份（看那个 base 有没有），`notes` 是
    manual_numbers.Feed.notes_view()；`notes` 为 None（没接登记表、只测渲染）就不摆。出错只这一块说一句。"""
    if notes is None:
        return ""
    try:
        return _notes(snapshot, notes, labels, feishu_base=feishu_base, now_ms=now_ms,
                      offset_hours=offset_hours, closed=closed)
    except Exception as exc:                                    # noqa: BLE001
        return (f"{NOTES_OPEN}{NOTES_HEAD}<p class=sub>{_e(NOTES_SUB)}</p>"
                f"{_note(_e(FAILED), title=type(exc).__name__)}</div>")


def _notes(snapshot, notes, labels, *, feishu_base: str, now_ms: int, offset_hours: float,
           closed) -> str:
    parts = [NOTES_OPEN, NOTES_HEAD, f"<p class=sub>{_e(NOTES_SUB)}</p>", _line(_e(NOTES_OPS))]
    created = notes.created
    if created and notes.row_count == 0:
        link = _notes_link({"url": created.get("url")} if created.get("url") else notes.location)
        parts.append(_line(NOTES_CREATED.format(link=link)))
    state = notes.state
    if state == "missing":
        base = snapshot is not None and bool((snapshot.location or {}).get("app_token"))
        if base:
            parts += [_empty(_e(NOTES_NOT_CREATED), icon="table"), _notes_button(NOTES_BUTTON, why=NOTES_WHY)]
        else:
            waiting = snapshot is None or snapshot.state in ("loading", "error", "broken")
            if not waiting:
                why = NOTES_WHY_NEED
            elif snapshot is not None and snapshot.state == "broken":
                why = NOTES_WHY_BROKEN
            else:
                why = NOTES_WHY_WAIT
            parts += [_empty(_e(NOTES_WAIT_BASE if waiting else NOTES_NEED_BASE)),
                      _notes_button(NOTES_BUTTON, enabled=False, why=why)]
    elif state == "broken":
        parts.append(_note(_e(manual_numbers.NOTES_BROKEN), icon="alert-circle", cls="problem"))
    elif state == "deleted":
        parts += [_note(_e(NOTES_DELETED), icon="alert-circle", cls="problem"),
                  _notes_button(BUTTON_AGAIN, NOTES_MODE_AGAIN, why=NOTES_WHY_AGAIN)]
    elif state == "loading":
        parts.append(_empty(_e(LOADING)))
    elif state == "error":
        parts.append(_note(_e(READ_ERROR_FIRST.format(name=notes.error or "?"))))
    else:
        parts += _notes_ready(notes, labels, feishu_base=feishu_base, now_ms=now_ms,
                              offset_hours=offset_hours, closed=closed)
    parts.append("</div>")
    return "".join(parts)


# ---------- 策略面板「这一期做出来没有」（2026-12 第二步加）----------
#
# 数据全在 period_check.build 那一份 Result 里（页面这一刻不读飞书：执行期、表里的行都是 Feed 后台读的）。
# 一个项目一小段（`.pc`）：哪张表、执行期 → 一句 → 灰字注 → 建议 → 卡片 → 图 → 「再比一段」「逐日明细」。

BLOCK_TITLE = "这一期做出来没有"
BLOCK_HEAD = f"<h2 id=s-period>{BLOCK_TITLE}</h2>"
BLOCK_SUB = ("搜索指数由监控投流每周一贴上周 7 天（聚光的数是前一天的，中午 12 点后才出）；"
             "贴完 1 分钟内这里跟上{at}。只比搜索这一头，不说是哪篇帖或哪次投流带的。")
BLOCK_AT = " · {at} 读的表"
BLOCK_STALE = "这一趟没读到表（{name}），下面是 {at} 读的那份；1 分钟后再读。"
BLOCK_PROBLEMS = "搜索指数表里有 {n} 处没算：监控投流在监控面板「搜索指数（每周一贴）」那一块照着改。"
BLOCK_NOTHING = "项目条上没有项目，也没有贴了搜索指数、又设了执行期的表。"
# 「怎么算的」三条（最后一条带规则版本：口径一改 period_check.RULES 就加一）。
HOW = (
    "日均只算有数的天；「-」「<100」是聚光低到不显示，不当 0、不算进日均，只拿来核一下："
    "这几天按 0 算、按 99 算结论都一样才下判断。",
    f"第 N 期 ÷ 开始前 {period_check.PRE_DAYS} 天：不到 {float(period_check.UP):g} 没拉起来，"
    f"{float(period_check.UP):g}～{float(period_check.STRONG):g} 略有起色，"
    f"{float(period_check.STRONG):g} 及以上拉起来了；高多少往下取整，低多少四舍五入。"
    f"两段都要满 {period_check.MIN_DAYS} 天有数。",
    # 12-13 夜：删了「网址里还能加，加了不存」（不教人改网址，见 MORE_HINT）。
    "本期 = 流量看板这张表的执行期；同一个项目代号前一张表的执行期自动再比一段。"
    f"规则版本 {period_check.RULES}。",
)
MORE_TITLE = "再比一段"
MORE_WHY = "只比数、不下判词。点了只是临时比一下，不存，流量看板那一格不改。"
# 手改网址的写法：12-13 交接前起不上页面（团队第一次用，不教人改网址；以后另做日期小表单），常量留给 owner 查。
MORE_HINT = ("别的段：把网址改成 /strategy?vs={table_id}:2026-09-01:2026-10-31:第一期"
             "（日期写成这样，名字最多 {chars} 个字、可以不写，最多 {most} 段；不存）")
MORE_FULL = "已经加了 {n} 段，最多 {most} 段。"
MORE_CLEAR = "不比了："
MORE_CLEAR_LINK = "回到没加对照段的样子"
DAYS_TITLE = "逐日明细（{n} 天）"
DAYS_COLUMNS = ("日期", "原值", "来源", "算在")
DAYS_SHOT = "截图读数"
# 「截图读数」是什么（悬停提示；页底那一行小字是同一句，panel_view.SHOT_WORD，12-13 夜 S-8）。
SHOT_TITLE = "从截图上估出来的搜索指数，不是导出的准数"
DAYS_PLAIN = "后台原数"
# 页头「数到哪天」那一小段（接在「…评论数里有我们自己铺的评论」后面）。
HEAD_FILLED = " · 搜索指数填到 {days}"
HEAD_FILLED_SEVERAL = " · 搜索指数填到：{days}"
HEAD_SHOTS = "（有 {n} 天是截图读数）"
HEAD_PROBLEMS = "（{n} 处没算，监控面板上改）"
HEAD_STATES = {
    "missing": " · 搜索指数表还没建",
    "deleted": " · 搜索指数表找不到了",
    "loading": " · 搜索指数在读",
    "error": " · 搜索指数这一趟没读到",
    "broken": " · 搜索指数这一趟没读到",
}
HEAD_COLUMN = " · 搜索指数表缺列，没算"
HEAD_NOT_PASTED = " · 搜索指数还没贴"
# 「再比一段」只给本页的链接：period_check.vs_links 拼的就是这个开头。
LOCAL_PREFIX = "/strategy?"
ANCHOR = "#s-period"

# 图（`chart_svg`）：viewBox 560 × 180，左边留出纵轴的两个数，顶上两行放段名，底下一行放日期。
CHART_W, CHART_H = 560, 180
PLOT_LEFT, PLOT_RIGHT = 40, 552
PLOT_TOP, PLOT_BOTTOM = 32, 152
NAME_ROWS = (12, 26)
DATE_Y = 170
TICK = 6
LABEL_GAP = 40
# 图上的记号（第 4 步 4c）：投流记录一天一条竖虚线（几条也只画一条），块③每组起量的第一天在图顶上画一个小三角。
# 竖线、小三角各带一个 <title>（鼠标停上去看得到）；画了至少一个记号，图下面才有一行灰字图例。
BOOST_TITLE = "{day} 投流记录 {k} 次"
SURGE_TITLE = "{label} 组爆贴起量（{n} 篇）"
# 「不等于实际投没投」只在块①标题下面说一次（rising.BOOST_NOTE）；页面上不露「块③」这类编号，用标题原名（12-13）。
MARKS_LEGEND = "竖虚线 = 表里的投流记录；顶上的小三角 = 「爆贴之后搜索动没动」里的爆贴起量组"
SURGE_TOP = PLOT_TOP + 2          # 小三角的尖：图顶往里一点，不碰顶上两行段名
SURGE_H, SURGE_HALF = 6, 4
# 搜索指数异动（飞轮更新第 7 步，index_marks）：高点那天在线上的点外面一个圈（半径 RING_R，用逐日那条线的样式
# .pc-line：不填色、主色描边）；走低那 7 天在横轴上面一道细横线、两头往上翘 DROP_TICK（用「-」「<N」那一小竖的样式
# .pc-low，灰色）。都不加新类、不写颜色，各带一个 <title>；字（title、图例）都是 index_marks 拼好的。
RING_R = 5
DROP_Y = PLOT_BOTTOM - 3
DROP_TICK = 4
# 纵轴最大值取「好看」的整数：1、1.2、1.5、2、2.5、3、4、5、6、8 乘 10 的几次方里，不小于最大那天的第一个。
_NICE = (10, 12, 15, 20, 25, 30, 40, 50, 60, 80, 100)


def _local_href(href: str) -> str:
    """本页的相对链接（「再比一段」）：只放行 `/strategy?` 开头、不带空白和引号的；别的一律当没有。
    `_safe_href` 只认 http(s) 外链，这几个是本页地址，单独查。"""
    href = href or ""
    if not href.startswith(LOCAL_PREFIX) or any(ch.isspace() or ch in "'\"<>\\" for ch in href):
        return ""
    return href


def _when(line: "period_check.Line", today: date) -> str:
    """项目名后面那一小段：执行期哪天到哪天、进行到第几天。"""
    start, end = line.start, line.end
    mmdd = period_check.mmdd
    if line.period is None:
        return "执行期没设"
    if start is None:
        return f"执行期到 {mmdd(end)}，没设开始日期" if end else "执行期没设"
    text = f"执行期 {mmdd(start)}～{mmdd(end)}" if end else f"执行期 {mmdd(start)} 起"
    if line.ended:
        return text + " · 已结束"
    if line.running_day is not None:
        return text + f" · 今天第 {line.running_day} 天"
    return text + " · 还没开始" if start > today else text


def _cards(line: "period_check.Line") -> str:
    out = []
    for card in period_check.cards(line):
        items = "".join(
            f"<li><span class=pc-m>{_e(cl.main)}</span>"
            + (f"<span class=pc-s>{_e(cl.small)}</span>" if cl.small else "") + "</li>"
            for cl in card.lines)
        out.append(f"<div class=pc-card><p class=pc-ct>{_e(card.title)}</p><ul>{items}</ul></div>")
    return f"<div class=pc-cards>{''.join(out)}</div>" if out else ""


def _links(result: "period_check.Result", line: "period_check.Line") -> str:
    """「再比一段」：普通 GET 链接（不存、不是表单），网址里原来加的段照带。怎么自己改网址（MORE_HINT）不上页面。"""
    if line.stretch is None:
        return ""
    items = []
    for text, href in period_check.vs_links(result, line):
        href = _local_href(href)
        if href:
            items.append(f"<li><a href='{_e(href + ANCHOR)}'>{_e(text)}</a></li>")
    parts = [f"<p class=fold-why>{_e(MORE_WHY)}</p>"]
    if items:
        parts.append(f"<ul class=pc-links>{''.join(items)}</ul>")
    elif len(result.vs) >= period_check.MAX_VS:
        parts.append(f"<p class=foot-note>{_e(MORE_FULL.format(n=len(result.vs), most=period_check.MAX_VS))}</p>")
    if result.vs:
        parts.append(f"<p class=foot-note>{_e(MORE_CLEAR)}<a href='/strategy{ANCHOR}'>"
                     f"{_e(MORE_CLEAR_LINK)}</a></p>")
    return _strat_fold(_e(MORE_TITLE), "".join(parts))


def _details(line: "period_check.Line") -> str:
    """「逐日明细」：图上那几天里有数的每一天，新的在上面；原值照表里原样（转义），写明算在哪一段。"""
    rows = period_check.day_rows(line)
    if not rows:
        return ""
    head = "".join(f"<th>{name}</th>" for name in DAYS_COLUMNS)
    body = "".join(
        f"<tr><td class=num>{_e(d.day.isoformat())}</td><td>{_e(d.raw)}</td>"
        + (f"<td title='{_e(SHOT_TITLE)}'>{_e(DAYS_SHOT)}</td>" if d.screenshot else f"<td>{_e(DAYS_PLAIN)}</td>")
        + f"<td>{_e(d.where_name or '—')}</td></tr>"
        for d in reversed(rows))
    table = (f"<div class=tablewrap><table class=pc-days><thead><tr>{head}</tr></thead>"
             f"<tbody>{body}</tbody></table></div>")
    return _strat_fold(_e(DAYS_TITLE.format(n=len(rows))), table)


def _legend(line: "period_check.Line", boosts, surges) -> str:
    """图下面的灰字图例：图上画了至少一个竖线或小三角，有 MARKS_LEGEND 那一行（一字不变）；图上画了搜索指数异动的圈
    或横线（第 7 步），再跟一行 index_marks.LEGEND。一个记号都没画 = 空串。"""
    span = period_check.chart_span(line)
    if span is None:
        return ""
    out = ""
    if _inside(span, boosts) or _inside(span, surges):
        out += f"<p class=foot-note>{_e(MARKS_LEGEND)}</p>"
    if _index_marks(line).any:
        out += f"<p class=foot-note>{_e(index_marks.LEGEND)}</p>"
    return out


def _index_marks(line: "period_check.Line") -> "index_marks.Marks":
    """这张图的搜索指数异动（第 7 步）。算出错就当一个都没有：块②别的东西照画，不跟着整块出错。"""
    try:
        return index_marks.of_line(line)
    except Exception:                                           # noqa: BLE001
        return index_marks.Marks(table_id=line.table_id, code=line.code)


def _project(result: "period_check.Result", line: "period_check.Line", surges: Optional[dict] = None) -> str:
    parts = [f"<p class=pc-h><b>{_e(line.label)}</b> · {_e(_when(line, result.today))}</p>",
             f"<p class=pc-say>{_e(line.sentence)}</p>"]
    parts += [f"<p class=pc-note>{_e(note)}</p>" for note in line.notes]
    if line.suggestion:
        parts.append(f"<p class=pc-do>{_e(line.suggestion)}</p>")
    boosts = period_check.boost_days(line) or []
    marks = (surges or {}).get(line.table_id, [])
    # 图包一层 .pc-chart（12-13 夜）：手机上按原宽画、框里横着滑（样式见 panel_view 的 .pc-chart）。
    chart = chart_svg(line, boosts, marks)
    parts += [_cards(line), f"<div class=pc-chart>{chart}</div>" if chart else "", _legend(line, boosts, marks),
              _links(result, line), _details(line)]
    return f"<div class=pc>{''.join(parts)}</div>"


def _block_sub(result: Optional["period_check.Result"], offset_hours: float) -> str:
    at = ""
    if result is not None and result.read_at_ms:
        at = BLOCK_AT.format(at=_clock(result.read_at_ms, result.now_ms, offset_hours))
    return f"<p class=sub>{_e(BLOCK_SUB.format(at=at))}</p>"


def failed(name: str) -> str:
    """这一块出错了：标题 + 一句人话（类名只在悬停提示里），别的都不显示。"""
    return f"{BLOCK_HEAD}<p class=strat-flag title='{_e(name)}'>{_e(FAILED)}</p>"


def section(result: Optional["period_check.Result"], offset_hours: float = 8.0,
            surges: Optional[dict] = None) -> str:
    """策略面板「这一期做出来没有」整块。`result` 是 period_check.build 的结果；None = 没接登记表。
    `surges` 是块③分好的组（after_burst.surges_by_table：{table_id: [(起点, 组名, 几篇)]}）；不给、块③没算出来 = 图上
    只画投流记录的竖线。出任何错都只这一块说一句（类名只在悬停提示里），不让整个策略页出错。"""
    try:
        return _section(result, offset_hours, surges)
    except Exception as exc:                                    # noqa: BLE001
        return failed(type(exc).__name__)


def _section(result: Optional["period_check.Result"], offset_hours: float,
             surges: Optional[dict] = None) -> str:
    head = BLOCK_HEAD + _block_sub(result, offset_hours)
    if result is None:
        return head + _empty(_e(period_check.NOTICES["none"]), icon="lock")
    if result.notice:
        icon = "inbox" if result.state in ("missing", "loading") else "alert-triangle"
        return head + _empty(_e(result.notice), icon)
    parts = [head]
    if result.read_error and result.read_at_ms:
        at = _clock(result.read_at_ms, result.now_ms, offset_hours)
        parts.append(f"<p class=strat-flag>{_e(BLOCK_STALE.format(name=result.read_error, at=at))}</p>")
    parts += [f"<p class=strat-flag>{_e(text)}</p>" for text in result.vs_problems]
    if result.problems:
        parts.append(f"<p class=strat-dy>{_e(BLOCK_PROBLEMS.format(n=result.problems))}</p>")
    if result.lines:
        parts += [_project(result, line, surges) for line in result.lines]
    else:
        parts.append(_empty(_e(BLOCK_NOTHING)))
    parts.append(_strat_how("<ul class=foot-note>" + "".join(f"<li>{_e(n)}</li>" for n in HOW) + "</ul>"))
    return "".join(parts)


def summary_lines(result: Optional["period_check.Result"]) -> list:
    """页头「复制小结」里这一块的几行（PR-5b）：[(项目名, pc-say 那一句)]，和 section 摆的是同一批、同一句。
    这一块只有一句说明、没有项目那一句时（没接登记表、表的状态那几句）= []。"""
    if result is None or result.notice:
        return []
    return [(line.label, line.sentence) for line in result.lines]


# ---------- 页头「数到哪天」 ----------


def head_bit(result: Optional["period_check.Result"]) -> str:
    """接在策略面板页头那一行后面的一小段：搜索指数填到哪天（晚了的那天红字，和监控面板「该贴到」同一个判法：
    Sheet.behind）、几天是截图读数、表里几处没算。没接登记表 = 空串；出错也是空串（这一块自己会说）。"""
    try:
        return _head_bit(result)
    except Exception:                                           # noqa: BLE001
        return ""


def _head_bit(result: Optional["period_check.Result"]) -> str:
    if result is None:
        return ""
    if result.state != "ready":
        return _e(HEAD_STATES.get(result.state, HEAD_STATES["error"]))
    if result.notice:
        return _e(HEAD_COLUMN)
    problems = _e(HEAD_PROBLEMS.format(n=result.problems)) if result.problems else ""
    if not result.heads:
        return _e(HEAD_NOT_PASTED) + problems

    def one(head: "period_check.Head") -> str:
        day = _e(period_check.mmdd(head.filled_to))
        text = f"<span class=bad>{day}</span>" if head.late else day
        shots = (f"<span title='{_e(SHOT_TITLE)}'>{_e(HEAD_SHOTS.format(n=head.screenshot))}</span>"
                 if head.screenshot else "")
        return text + shots

    if len(result.heads) == 1:
        return HEAD_FILLED.format(days=one(result.heads[0])) + problems
    days = "、".join(f"{_e(head.code)} {one(head)}" for head in result.heads)
    return HEAD_FILLED_SEVERAL.format(days=days) + problems


def index_head(result: Optional["period_check.Result"], surges: Optional[dict] = None,
               known: Optional[set] = None) -> str:
    """页头「搜索指数填到 …」那一行下面的一句（飞轮更新第 7 步）：<p class=eb>指数异动：…</p>，只摆数
    （index_marks.head_text：最近 7 天的高点、前后 1 天起量几组、投流记录几次；近 7 天走低低多少）。
    `surges` 是块③那一份（after_burst.surges_by_table），None = 块③没算出来；`known` 是块③知道有几组的表
    （after_burst.grouped_tables），不在里面的写「起量组待核实」。一个异动都没有、没接登记表 = 空串；
    出错也是空串（块②自己会说）。不进「复制小结」。"""
    try:
        text = index_marks.head_text(result, surges, known)
    except Exception:                                           # noqa: BLE001
        return ""
    return f"<p class=eb>{_e(text)}</p>" if text else ""


# ---------- 图 ----------


def _width(text: str) -> float:
    """12px 字大约占多宽（汉字 12、别的 7）：只用来躲开别的字，不求准。"""
    return sum(12 if ord(ch) > 0x2E7F else 7 for ch in text)


def _num(value: float) -> str:
    text = f"{value:.1f}"
    return text[:-2] if text.endswith(".0") else text


def _nice(top: float) -> int:
    """纵轴最大值：不小于 top 的「好看」整数。没有一个数（全是「-」「<N」）按 100 画：那几天在 0～99。"""
    if top <= 0:
        return period_check.DASH_HI + 1
    scale = 1
    while scale * 10 < top:
        scale *= 10
    for step in _NICE:
        value = step * scale
        if value % 10 == 0 and value // 10 >= top:
            return value // 10
    return scale * 10


def _clip(start: date, end: date, first: date, last: date) -> Optional[tuple]:
    start, end = max(start, first), min(end, last)
    return (start, end) if start <= end else None


def _inside(span: tuple, marks) -> list:
    """记号里日子在图上那几天（含头含尾）的那几个；marks 每个的第一样是日子。"""
    first, last = span
    return [mark for mark in marks or () if first <= mark[0] <= last]


def chart_svg(line: "period_check.Line", boosts=(), surges=()) -> str:
    """逐日搜索指数（品牌词合计）一张图，服务端画的 SVG：对照段、本期各一块底色（顶上写段名），
    逐日一条线（没数的、「-」「<N」的那天断开，前后都断开的单独一天画一个点），「-」「<N」那几天在横轴上
    画一小竖，每段的日均一条虚线（写「日均 n」）。纵轴 0 到一个好看的整数，横轴写每段开头和最后一天。

    boosts = [(日子, 条数)]（period_check.boost_days）：一天一条竖虚线，画在底色上面、线和点下面；
    surges = [(起点, 组名, 几篇)]（块③那一份）：起点那天在图顶上一个小三角，画在最上面。图外的日子不画。
    搜索指数异动（第 7 步，index_marks.of_line，只在图上那几天里找）：走低那 7 天一道细横线、高点那天一个圈，
    画在逐日的线上面、小三角下面；没有异动一样都不画。

    颜色、字号全在 CSS（.pc-*，只用 token）；这里没有 style、没有颜色值、没有脚本。没贴的 = 空串。"""
    span = period_check.chart_span(line)
    if span is None:
        return ""
    first, last = span
    n = (last - first).days + 1
    slot = (PLOT_RIGHT - PLOT_LEFT) / n
    series = line.series

    def x_of(day: date) -> float:
        return PLOT_LEFT + ((day - first).days + 0.5) * slot

    def band_x(start: date, end: date) -> tuple:
        return PLOT_LEFT + (start - first).days * slot, PLOT_LEFT + ((end - first).days + 1) * slot

    values = {d: item.value for d, item in series.days.items() if first <= d <= last}
    numbers = [v.value for v in values.values() if not v.censored]
    pieces = [part for _kind, part in period_check.bands(line)]
    means = [part.shown for part in pieces if part.shown is not None]
    top = _nice(max(numbers + means + [0]))

    def y_of(value: float) -> float:
        return PLOT_BOTTOM - value / top * (PLOT_BOTTOM - PLOT_TOP)

    out: list = []
    names: list = []                 # (行, x0, x1)：顶上段名已经占了的地方
    marks: list = []                 # (x0, x1, y0, y1)：日均那几个字已经占了的地方

    def put_name(text: str, x: float) -> None:
        width = _width(text)
        x = max(PLOT_LEFT, min(x, CHART_W - 2 - width))
        for row in NAME_ROWS:
            if all(r != row or x + width + 4 <= a or b + 4 <= x for r, a, b in names):
                names.append((row, x, x + width))
                out.append(f"<text class=pc-t x='{_num(x)}' y='{row}'>{_e(text)}</text>")
                return

    # 底色：本期是执行期整段（还没填到的日子也算），对照段是它自己那几天。段名先排本期、再开始前 7 天、
    # 再别的对照段；挤不下的（两行都占了）不写，底色照画。
    period_band = None
    if line.stretch is not None and line.start is not None:
        period_end = line.end if line.end is not None else max(line.stretch.end, line.start)
        period_band = _clip(line.start, period_end, first, last)
    labels: list = []
    for kind, part in period_check.bands(line):
        if kind == "per":
            if period_band is None:
                continue
            start, end = period_band
            name, rank = line.name, 0
        else:
            clipped = _clip(part.start, part.end, first, last)
            if clipped is None:
                continue
            start, end = clipped
            name, rank = part.name, 1 if part.source == "baseline" else 2
        x0, x1 = band_x(start, end)
        out.append(f"<rect class=pc-{kind} x='{_num(x0)}' y='{PLOT_TOP}' width='{_num(x1 - x0)}' "
                   f"height='{PLOT_BOTTOM - PLOT_TOP}'/>")
        labels.append((rank, x0 + 2, name))
    for _rank, x, name in sorted(labels, key=lambda item: item[0]):
        put_name(name, x)

    # 投流记录：一天一条竖虚线，从图顶到横轴；在底色上面、日均和逐日的线下面。
    for day, k in _inside(span, boosts):
        x = _num(x_of(day))
        title = _e(BOOST_TITLE.format(day=period_check.mmdd(day), k=k))
        out.append(f"<line class=pc-boost x1='{x}' y1='{PLOT_TOP}' x2='{x}' y2='{PLOT_BOTTOM}'>"
                   f"<title>{title}</title></line>")

    # 每段的日均：只画这一段自己有数的那几天（本期到填到那天为止）。「日均 n」本期的写在线的右头，
    # 别的段写在左头（本期和开始前 7 天挨着，这样两个字分得开）；先排本期、再开始前 7 天，
    # 和别的字挤在一起的（线上、线下都放不下）不写，虚线照画。
    rank = {"period": 0, "baseline": 1}
    for part in sorted(pieces, key=lambda p: rank.get(p.source, 2)):
        if part.shown is None:
            continue
        clipped = _clip(part.start, part.end, first, last)
        if clipped is None:
            continue
        x0, x1 = band_x(*clipped)
        y = y_of(part.shown)
        out.append(f"<line class=pc-mean x1='{_num(x0)}' y1='{_num(y)}' x2='{_num(x1)}' y2='{_num(y)}'/>")
        text = f"日均 {part.shown}"
        width = _width(text)
        x = max(x0 + 2, x1 - 2 - width) if part.source == "period" else x0 + 2
        x = max(PLOT_LEFT, min(x, CHART_W - 2 - width))
        for base in (y - 4, y + 14):
            if base - 12 < PLOT_TOP - 2 or base > PLOT_BOTTOM:
                continue
            box = (x, x + width, base - 12, base)
            if all(box[1] + 2 <= a or b + 2 <= box[0] or box[3] <= c or d <= box[2]
                   for a, b, c, d in marks):
                marks.append(box)
                out.append(f"<text class=pc-t x='{_num(x)}' y='{_num(base)}'>{_e(text)}</text>")
                break

    # 逐日的线：没数的、「-」「<N」的那天断开（新起一个 M）；前后都断开的单独一天画一个点。
    runs: list = []
    current: list = []
    day = first
    while day <= last:
        value = values.get(day)
        if value is not None and not value.censored:
            current.append((x_of(day), y_of(value.value)))
        else:
            if current:
                runs.append(current)
            current = []
            if value is not None:
                x = x_of(day)
                out.append(f"<line class=pc-low x1='{_num(x)}' y1='{PLOT_BOTTOM}' x2='{_num(x)}' "
                           f"y2='{PLOT_BOTTOM - TICK}'/>")
        day += timedelta(days=1)
    if current:
        runs.append(current)
    path = " ".join("M" + " L".join(f"{_num(x)} {_num(y)}" for x, y in run) for run in runs if len(run) > 1)
    if path:
        out.append(f"<path class=pc-line d='{path}'/>")
    for run in runs:
        if len(run) == 1:
            x, y = run[0]
            out.append(f"<circle class=pc-dot cx='{_num(x)}' cy='{_num(y)}' r='2.5'/>")

    # 搜索指数异动（第 7 步）：走低那 7 天，横轴上面一道细横线、两头往上翘一点；高点那天，线上的点外面一个圈。
    found = _index_marks(line)
    if found.drop is not None:
        x0, x1 = _num(x_of(found.drop.start)), _num(x_of(found.drop.end))
        tip = DROP_Y - DROP_TICK
        out.append(f"<g class=pc-low><title>{_e(found.drop.title)}</title>"
                   f"<line x1='{x0}' y1='{tip}' x2='{x0}' y2='{DROP_Y}'/>"
                   f"<line x1='{x0}' y1='{DROP_Y}' x2='{x1}' y2='{DROP_Y}'/>"
                   f"<line x1='{x1}' y1='{DROP_Y}' x2='{x1}' y2='{tip}'/></g>")
    for spike in found.spikes:
        out.append(f"<circle class=pc-line cx='{_num(x_of(spike.day))}' cy='{_num(y_of(spike.value))}' "
                   f"r='{RING_R}'><title>{_e(spike.title)}</title></circle>")

    # 纵轴两个数、横轴日期（每段开头和最后一天；离别的不到 40 的不写）。
    out.append(f"<text class=pc-t x='{PLOT_LEFT - 6}' y='{PLOT_BOTTOM + 4}' text-anchor=end>0</text>")
    out.append(f"<text class=pc-t x='{PLOT_LEFT - 6}' y='{PLOT_TOP + 4}' text-anchor=end>{top}</text>")
    starts = [line.start] if period_band is not None else []
    starts += [part.start for kind, part in period_check.bands(line) if kind == "ctl"]
    kept: list = []
    for day in [last, first] + starts:
        if day is None or not first <= day <= last:
            continue
        # 字居中在那天上；贴边的往里挪，整个字留在图里。
        half = _width(period_check.mmdd(day)) / 2
        x = min(max(x_of(day), half + 2), CHART_W - half - 2)
        if all(abs(x - k) >= LABEL_GAP for k in kept):
            kept.append(x)
            out.append(f"<text class=pc-t x='{_num(x)}' y='{DATE_Y}' text-anchor=middle>"
                       f"{_e(period_check.mmdd(day))}</text>")

    # 块③的爆帖起量组：起点那天在图顶往里一点画一个尖朝上的小三角，压在最上面。
    for day, label, count in _inside(span, surges):
        x = x_of(day)
        points = (f"{_num(x)},{SURGE_TOP} {_num(x - SURGE_HALF)},{SURGE_TOP + SURGE_H} "
                  f"{_num(x + SURGE_HALF)},{SURGE_TOP + SURGE_H}")
        title = _e(SURGE_TITLE.format(label=label, n=count))
        out.append(f"<polygon class=pc-surge points='{points}'><title>{title}</title></polygon>")

    if line.stretch is not None and line.start is not None:
        what = (f"{line.name} {period_check.mmdd(line.start)}～{period_check.mmdd(line.end)}" if line.end
                else f"{line.name} {period_check.mmdd(line.start)} 起")
    else:
        what = f"{period_check.mmdd(first)}～{period_check.mmdd(last)}"
    title = _e(f"{line.label}：逐日搜索指数，{what}")
    return (f"<svg class=pc-svg viewBox='0 0 {CHART_W} {CHART_H}' role=img aria-label='{title}'>"
            f"<title>{title}</title>{''.join(out)}</svg>")
