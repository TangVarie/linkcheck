"""策略面板「搜索可见（每天一次）」那一块的 HTML（2026-12 加，数据见 search_daily.view；PR-5a 起排在块④后面）。

单独一个模块：`panel_view.py` 同时有别的改动在做，这一块的字和表全在这里拼好，
`strategy_page` 只多一个参数、一处拼接。**只看**：没有按钮、表单、脚本，不发请求；
所有字过 `panel_view._e`，链接只放行 http(s)。用的全是策略页现成的样式，不加 CSS。
数都从「面板设置」那一格来，有人手改坏了也不能让整个策略页出错：数字一律走 `_int` / `_float`，
`section` 外面再兜一层，出错只这一块说一句。
"""

from __future__ import annotations

from typing import Any, Optional

from . import search_daily
from .panel_view import _clock, _e, _icon, _post_cell, _safe_href, _stamp, _strat_fold

SUB = ("每天北京时间 11:00 以后，巡查顺手按各表「搜索关键词」查综合排序前 3 页，看发布 3–14 天、"
       "勾了巡查的帖子排在哪。这一块只看，没有会花钱的按钮。")
# 页面上的写法（计数里的键是 search_daily.LABELS）。
SHOWN = {search_daily.BANDS[0]: "前20", search_daily.BANDS[1]: "21–40", search_daily.LATER: "40以后",
         search_daily.PAID: "只在付费位", search_daily.NOT_FOUND: "没搜到",
         search_daily.INCOMPLETE: "没查全"}


def _ms(seconds: Any) -> Optional[int]:
    try:
        return int(float(seconds) * 1000) if seconds else None
    except (TypeError, ValueError, OverflowError):
        return None


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def _float(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _n(counts: dict, key: str) -> int:
    return _int(counts.get(key))


def _items(value: Any) -> list:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _sd_counts(counts: dict) -> str:
    """「前20 5 · 21–40 3 · …」。"""
    return " · ".join(f"{SHOWN[label]} <span class=num>{_n(counts, label)}</span>"
                      for label in search_daily.LABELS)


def _share(counts: dict) -> str:
    """前 40 占查全的：(前20 + 21–40) ÷ (帖子 − 没查全)。没查全的说不准，不进分母。"""
    checked = _n(counts, search_daily.POSTS_KEY) - _n(counts, search_daily.INCOMPLETE)
    if checked <= 0:
        return "—"
    top = _n(counts, search_daily.BANDS[0]) + _n(counts, search_daily.BANDS[1])
    return f"{top / checked:.0%}"


def _record_link(url: str) -> str:
    url = _safe_href(url)
    return (f"<a class=act href='{_e(url)}' target=_blank rel='noopener noreferrer'>表里这一行</a>"
            if url else "<span class=muted>—</span>")


OTHERS_TITLE = "这个词下排在前面的别人的帖"
OTHERS_WHY = ("每个词综合排序第 1 页上，从上往下数，广告和开了搜索检查的表里的帖不算，留前 "
              f"{search_daily.OTHERS_PER_WORD} 篇。只摆今天查的。链接带的 token 过几天会失效，"
              "打不开就复制标题到 App 里搜。")
NOT_TODAY = "今天没查成"
TOO_BIG = "今天查了，结果那一格装不下，这个词的没留"


def _sd_others(t: dict, cut: bool = False) -> str:
    """一张表每个词下排在前面的别人的帖：收起来的一块（只有今天那一份才调它）。
    今天第 1 页没拿到的词写「今天没查成」；一格装不下砍掉的（null，或者整块都砍了 `cut`）照实说。"""
    words = _items(t.get("words"))
    if not words:
        return ""
    rows = []
    for word in words:
        name = _e(f"{word.get('k') or ''} {word.get('word') or ''}".strip())
        others = word.get(search_daily.OTHERS)
        if (search_daily.OTHERS in word and others is None) or (
                search_daily.OTHERS not in word and cut and _int(word.get("pages"))):
            rows.append(f"<tr><td class=nowrap>{name}</td><td colspan=3 class=muted>"
                        f"{TOO_BIG}</td></tr>")
            continue
        if not isinstance(others, list):
            rows.append(f"<tr><td class=nowrap>{name}</td><td colspan=3 class=muted>{NOT_TODAY}</td></tr>")
            continue
        items = _items(others)[:search_daily.OTHERS_PER_WORD]
        if not items:
            rows.append(f"<tr><td class=nowrap>{name}</td><td colspan=3 class=muted>"
                        "第 1 页上没有别人的帖（都是广告或我们的帖）</td></tr>")
            continue
        for item in items:
            title = str(item.get("title") or "")
            liked = item.get("liked")
            liked = (str(liked) if isinstance(liked, int) and not isinstance(liked, bool)
                     else "—")
            rows.append(f"<tr><td class=nowrap>{name}</td>"
                        f"<td>{_e(title) if title else '<span class=muted>（没拿到标题）</span>'}</td>"
                        f"<td class='num nowrap'>{_e(liked)}</td>"
                        f"<td>{_post_cell(str(item.get('url') or ''))}</td></tr>")
    table = ("<div class='tablewrap strat-wrap'><table class=strat><thead><tr><th>词</th>"
             f"<th>标题（前 {search_daily.OTHERS_TITLE_CHARS} 字）</th><th>赞</th><th>帖子</th>"
             f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>")
    return _strat_fold(_e(OTHERS_TITLE), f"<p class=fold-why>{_e(OTHERS_WHY)}</p>{table}")


def _sd_table(t: dict, view: dict, fresh: bool = False, cut: bool = False) -> str:
    """一张表今天的结果：一句计数、词、搜到的帖子；`fresh`（那一份是今天的）时再加
    「这个词下排在前面的别人的帖」那个折叠（`cut`：一格装不下，别人的帖整块都砍了）。"""
    label = _e(t.get("label") or "（没有名字的表）")
    counts = t.get("counts") if isinstance(t.get("counts"), dict) else {}
    column = t.get("column")
    if column == "missing":
        return (f"<p class=strat-dy><b>{label}</b>：表里没有「搜索关键词」这一列，今天没查。"
                "去监控面板这个项目的「补齐缺的列」建上，再把要查的词写进去。</p>")
    if column == "wrong_type":
        return f"<p class=strat-dy><b>{label}</b>：「搜索关键词」不是多选或文本列，今天没查。</p>"
    if column == "unreadable":
        return f"<p class=strat-dy><b>{label}</b>：<span class=bad>这张表这一次没读到，下一轮巡查再读</span>。</p>"
    if not t.get("words_total"):
        return f"<p class=strat-dy><b>{label}</b>：「搜索关键词」一个词都没写，今天没查。</p>"
    if not _n(counts, search_daily.WORDS_KEY):
        low, high = search_daily.WINDOW_DAYS
        return (f"<p class=strat-dy><b>{label}</b>：发布 {low}–{high} 天、勾了巡查的帖子一篇都没有，"
                "这张表的词今天没查（不花钱）。</p>")
    low, high = search_daily.WINDOW_DAYS
    parts = [f"<p class=strat-dy><b>{label}</b>：查了 <span class=num>{_n(counts, search_daily.WORDS_KEY)}</span> 个词，"
             f"发布 {low}–{high} 天的帖子 <span class=num>{_n(counts, search_daily.POSTS_KEY)}</span> 篇："
             f"{_sd_counts(counts)}</p>"]
    capped = _int(t.get("capped"))
    if capped:
        per = view.get("words_per_table") or search_daily.WORDS_PER_TABLE
        parts.append(f"<p class=strat-flag>这张表写了 {_n(counts, search_daily.WORDS_KEY) + capped} 个词，"
                     f"每张表只查前 {per} 个，后面 {capped} 个没查（在「搜索关键词」里把要查的写在前面）。</p>")
    chips = []
    for word in _items(t.get("words")):
        text = f"{word.get('k') or ''} {word.get('word') or ''}".strip()
        state = f"{_int(word.get('pages'))} 页" + (
            "" if word.get("complete")
            else "，第 1 页没给翻页用的值，后面的页翻不了" if word.get("first_only") else "，没查全")
        chips.append(f"<span class=chip>{_e(text)} · {_e(state)} · 搜到我们 {_int(word.get('ours'))} 篇</span>")
    if chips:
        parts.append(f"<p class=strat-dy>{''.join(chips)}</p>")
    found = _items(t.get("found"))
    if found:
        rows = "".join(
            f"<tr><td class=nowrap>{_e(f.get('k'))}</td><td class='num nowrap'>第 {_int(f.get('rank'))} 位</td>"
            f"<td>{_post_cell(str(f.get('url') or ''))}</td>"
            f"<td>{_record_link(str(f.get('record_url') or ''))}</td></tr>" for f in found)
        more = ("<p class=foot-note>只列了名次最好的这几篇（一格装不下全部）。</p>"
                if t.get("found_cut") else "")
        parts.append("<div class='tablewrap strat-wrap'><table class=strat><thead><tr><th>词</th><th>名次</th>"
                     f"<th>帖子</th><th>表里这一行</th></tr></thead><tbody>{rows}</tbody></table></div>{more}")
    if fresh:
        parts.append(_sd_others(t, cut))
    return "".join(parts)


def _sd_trend(history: list, key: str) -> str:
    """一张表近 14 天的计数（最新的在上面）。"""
    rows = []
    for entry in history:
        if not isinstance(entry, dict):
            continue
        tables = entry.get("tables")
        counts = tables.get(key) if isinstance(tables, dict) else None
        if not isinstance(counts, dict):
            continue
        day = str(entry.get("day") or "")[5:]
        flag = "" if entry.get("done") else " <span class=muted>没查完</span>"
        cells = "".join(f"<td class=num>{_n(counts, label)}</td>" for label in
                        (search_daily.WORDS_KEY, search_daily.POSTS_KEY, *search_daily.LABELS))
        rows.append(f"<tr><td class=nowrap>{_e(day)}{flag}</td>{cells}<td class=num>{_share(counts)}</td></tr>")
    if not rows:
        return ""
    head = "".join(f"<th>{name}</th>" for name in
                   ("日期", "词", "帖子", *(SHOWN[label] for label in search_daily.LABELS), "前40 占查全的"))
    return (f"<div class='tablewrap strat-wrap'><table class=strat><thead><tr>{head}</tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table></div>")


def _month_line(result: dict, view: dict, offset_hours: float) -> str:
    """本月花了多少、上限多少、一次多少钱、哪些不扣费，上限到了怎么办。12-13 交接前起只在监控面板
    「今天的日检拿没拿到页」后面出（monitor_brief）：钱的事归监控，策略面板这一块不写钱（上限到了只说
    「本月不再查，数停在哪天」，_capped_line）。"""
    month = result.get("month") if isinstance(result.get("month"), dict) else {}
    cap = result.get("cap")
    price = _float(result.get("price"))
    at = _ms(result.get("at"))
    now_ms = int(view["now"]) * 1000
    line = (f"截至 {_e(_clock(at, now_ms, offset_hours))}，本月（{_e(month.get('month') or '')}）日检发了 "
            f"<span class=num>{_int(month.get('calls'))}</span> 次请求，按多了记 "
            f"<span class=num>¥{_float(month.get('yuan')):.2f}</span>"
            + (f" / 上限 <span class=num>¥{float(cap):.2f}</span>" if isinstance(cap, (int, float)) else "")
            + (f"（约 <span class=num>¥{price:.2f}</span> 一次，失败的也算，TikHub 写明不扣费的不算）"
               if price else "") + "。")
    panel_cap = view.get("cap")
    if isinstance(panel_cap, (int, float)) and isinstance(cap, (int, float)) and abs(panel_cap - cap) > 1e-9:
        line += (f"面板这边看到的上限是 <span class=num>¥{panel_cap:.2f}</span>："
                 "改过上限的话，下一轮巡查起按新的算。")
    out = f"<p class=strat-dy>{line}</p>"
    if _capped(result, view):
        # 红字用全站都有的 .strat-flag（.bad 只在策略页上色，这一句现在在监控面板）。「这个月不再查」
        # 监控那一小段开头已经说了（_monitor_brief），这里只说哪天到的、要接着查怎么办。
        when = _stamp(_ms(month.get("capped_at")), offset_hours) if month.get("capped_at") else ""
        out += (f"<p class=strat-flag>本月上限{(' ' + _e(when) + ' ') if when else ''}到了："
                "要接着查就把上限调高（下一轮巡查起生效），或者等下个月 1 号。</p>")
    return out


def _capped_line(result: dict, view: dict, offset_hours: float) -> str:
    """策略面板上「上限到了」那一句：不说钱、不说上限，只说这个月不再查、数停在哪天（cron 记下上限到了的那一刻；
    没记的话用最后一份的日子）。没到 = 空串。"""
    if not _capped(result, view):
        return ""
    month = result.get("month") if isinstance(result.get("month"), dict) else {}
    today = result.get("today") if isinstance(result.get("today"), dict) else {}
    at = _ms(month.get("capped_at"))
    day = _stamp(at, offset_hours)[:5] if at else str(today.get("day") or "")[5:]
    return f"<p class=strat-flag>本月不再查{('，数停在 ' + _e(day)) if day else ''}。</p>"


def _capped(result: dict, view: dict) -> bool:
    """这个月的上限到了（cron 记下的）：这个月剩下的日子不再查，也就没有「今天的」。"""
    month = result.get("month") if isinstance(result.get("month"), dict) else {}
    return bool(month.get("capped")) and month.get("month") == view.get("month")


def _today_line(today: dict, view: dict, offset_hours: float, *, capped: bool = False) -> str:
    day = str(today.get("day") or "")
    started, finished = _ms(today.get("started_at")), _ms(today.get("finished_at"))
    clock = lambda ms: _e(_stamp(ms, offset_hours)[6:]) if ms else "—"   # noqa: E731
    if today.get("done"):
        state = "今天已停止查询，搜索结果不完整" if search_daily.incomplete_search(today) else "查完了"
    elif capped:
        # 「这个月不再查」上面红字刚说过（_capped_line），这里不再说一遍（12-13 夜）。
        state = "没查完"
    else:
        state = "还没查完，后面的巡查会接着查（TikHub 搜索接口整段不通时会等约 1 小时再试）"
    # 今天发了几次请求、花了多少、哪些不扣费：12-13 交接前起不写在策略面板（钱的事归监控面板，见 _day_money）。
    text = f"{_e(day[5:])}（北京时间）{clock(started)} 开始查，{clock(finished)} 写的这一份，{state}。"
    if today.get("provider") == "socialdatax":
        text += "来源为 SocialDataX。"
    if today.get("note"):
        text += _e(today["note"]) + "。"
    lead = ""
    # 上限到了不会再有「今天的」；手里这一份是旧的、正在重读时也说不准今天的写没写：这两种都不说。
    if day and day != view.get("day") and not capped and not view.get("refreshing"):
        now_day = _e(str(view.get("day") or "")[5:])
        if int(view.get("hour") or 0) < int(view.get("start_hour") or search_daily.START_HOUR):
            lead = f"今天（{now_day}）的还没开始：北京时间 11:00 以后第一轮巡查查。下面是 {_e(day[5:])} 的。"
        else:
            lead = (f"今天（{now_day}）的还没写出来：11:00 以后的巡查会查；过了中午还这样，"
                    f"截图发 owner。下面是 {_e(day[5:])} 的。")
        lead = f"<p class=strat-flag>{lead}</p>"
    return f"{lead}<p class=strat-dy>{text}</p>"


# ---------- 监控面板「搜索可见试跑」上面那一小段 ----------

BRIEF_TITLE = "今天的日检拿没拿到页"


def monitor_brief(view: Optional[dict], offset_hours: float = 8.0) -> str:
    """监控面板「搜索可见试跑」标题下面那一小段（2026-12-13 搜索可见测试方要的）：每天一次的日检
    今天拿没拿到页。试跑和日检用的是同一个 TikHub 搜索接口：日检一页都没拿到的时候，试跑点了多半
    也拿不到，先看这一段再点，不用跑到策略面板去看。数和策略面板那一块是同一份（`search_daily.view`）。
    后面跟着日检那天和本月花了多少、上限多少（`_day_money`、`_month_line`，12-13 交接前从策略面板挪过来：钱的事
    只在监控面板说）。
    **只看**：没有按钮、表单、链接，不发请求。None = 面板没接登记表，不摆。出错只说一句。"""
    if view is None:
        return ""
    try:
        return _monitor_brief(view, offset_hours) + _monitor_money(view, offset_hours)
    except Exception:                                           # noqa: BLE001
        return f"<p class=strat-dy><b>{BRIEF_TITLE}</b>：{_e(search_daily.BROKEN)}。</p>"


def _monitor_money(view: dict, offset_hours: float) -> str:
    """监控面板那一小段末尾：日检这一份那天的钱（`_day_money`）、本月的钱（`_month_line`）+ 一句试跑另记一本账。
    还没有日检结果、日检没开、上限写得看不懂 = 空串。"""
    result = view.get("result") if isinstance(view.get("result"), dict) else None
    if result is None:
        return ""
    if not view.get("enabled") or view.get("problem"):
        # 日检没开 / 上限写得看不懂：开头已经说了「日检没开」，手里那份关之前的旧账不再摆（摆了像自相矛盾）。
        return ""
    today = result.get("today") if isinstance(result.get("today"), dict) else {}
    return (_day_money(today) + _month_line(result, view, offset_hours)
            + "<p class=foot-note>试跑另记一本账、另有自己的上限，不算在日检这个每月上限里。</p>")


def _day_money(today: dict) -> str:
    """日检这一份那天记了几次请求、约多少钱、几次 TikHub 写明不扣费（12-13 交接前从策略面板「今天」那一句挪过来）。
    这一份没有日子 = 空串。"""
    day = str(today.get("day") or "")
    if not day:
        return ""
    free = _int(today.get("free_today"))
    return (f"<p class=strat-dy>{_e(day[5:])} 日检记了 <span class=num>{_int(today.get('requests_today'))}</span> 次请求"
            f"（约 <span class=num>¥{_float(today.get('yuan_today')):.2f}</span>"
            + (f"；其中 <span class=num>{free}</span> 次 TikHub 写明不扣费，没记钱" if free else "")
            + "）。</p>")


def _word_pages(tables: list) -> tuple[int, int, int, int]:
    """今天这一份里的词（按 K 编号去重：同一个词在几张表里，页是同一份）→
    (都拿到了, 只给了第 1 页, 拿到一部分, 一页没拿到)。

    「都拿到了」= 该翻的都翻了（翻满了，或者翻到底了）。「只给了第 1 页」= 第 1 页有笔记、却没给
    翻页要回传的值（`first_only`）：后面的页翻不了，日检不会再为它发请求——这不是搜索不通，也不会
    「补完」，单数。「拿到一部分」「一页没拿到」是日检还可能再补的（今天还没收工的话）。"""
    seen: dict[str, tuple[int, bool, bool]] = {}
    for t in tables:
        if not isinstance(t, dict):
            continue
        for word in _items(t.get("words")):
            if not isinstance(word, dict):
                continue
            key = str(word.get("k") or "") or f"#{len(seen)}"
            seen.setdefault(key, (_int(word.get("pages")), bool(word.get("complete")),
                                  bool(word.get("first_only"))))
    full = sum(1 for _p, complete, _f in seen.values() if complete)
    first = sum(1 for pages, complete, only in seen.values() if not complete and only and pages > 0)
    none = sum(1 for pages, complete, _f in seen.values() if not complete and pages <= 0)
    return full, first, len(seen) - full - first - none, none


def _limits() -> str:
    return (f"每个词一天最多 {search_daily.CALLS_PER_WORD_PER_DAY} 次、"
            f"跑满 {search_daily.MAX_PASSES} 遍就停")


def _monitor_brief(view: dict, offset_hours: float) -> str:
    title = (f"<b>{BRIEF_TITLE}</b>（每天一次，北京时间 11:00 以后巡查顺手查；"
             "和下面「搜索可见试跑」共用同一个 TikHub 搜索接口，但日检和试跑各记各的账、拿到的页不互通）：")
    result = view.get("result") if isinstance(view.get("result"), dict) else None
    if not view.get("enabled") or view.get("problem"):
        return f"<p class=strat-dy>{title}日检没开，这里没有参照；试跑照常能点。</p>"
    read_error = str(view.get("read_error") or "")
    if result is None:
        if read_error == search_daily.BROKEN:
            return f"<div class=note>{title}{_e(read_error)}。这会儿没有参照，点试跑拿不拿得到页说不准。</div>"
        if read_error:
            # 面板读「面板设置」那一格没读成（飞书那边），手里也没有上一份：不是「还没有结果」。
            return (f"<div class=note>{title}这一次没读到日检结果（读飞书里的日检记录没读成），"
                    "1 分钟后后台会重新读取，刷新这一页再看。没读到之前没有参照，"
                    "点试跑拿不拿得到页说不准。</div>")
        if view.get("loading") or view.get("refreshing"):
            return f"<p class=strat-dy>{title}还在读取日检结果，几秒钟后刷新这一页。</p>"
        return f"<p class=strat-dy>{title}还没有日检结果：11:00 以后第一轮巡查查完一遍才有。</p>"
    today = result.get("today") if isinstance(result.get("today"), dict) else {}
    day = str(today.get("day") or "")
    now_day = str(view.get("day") or "")
    if _capped(result, view):
        # 只说这个月不查了；哪天到的上限、怎么接着查在后面钱那几行的红字里（_month_line），试跑另记一本账在最后一句。
        return f"<p class=strat-dy>{title}这个月不再查了，没有今天的参照；试跑照常能点。</p>"
    if day != now_day:
        if view.get("refreshing"):
            return (f"<p class=strat-dy>{title}后台正在重读飞书里的日检结果记录"
                    "（只重读记录，不会重新搜索搜索词），几秒钟后刷新这一页。</p>")
        if read_error:
            return (f"<div class=note>{title}这一次没读到日检结果（读飞书里的日检记录没读成），手里只有"
                    f" {_e(day[5:])} 的，不能当今天的参照；1 分钟后后台会重新读取，刷新这一页再看。</div>")
        if int(view.get("hour") or 0) < int(view.get("start_hour") or search_daily.START_HOUR):
            return f"<p class=strat-dy>{title}今天（{_e(now_day[5:])}）的搜索可见日检还没开始，11:00 以后第一轮巡查会查。</p>"
        return (f"<div class=note>{title}今天（{_e(now_day[5:])}）的日检结果还没写出来：11:00 以后的巡查会查；"
                "过了中午还这样，截图发 owner。</div>")
    full, first, part, none = _word_pages(_items(today.get("tables")))
    total = full + first + part + none
    done = bool(today.get("done"))
    started = _ms(today.get("started_at"))
    free = _int(today.get("free_today"))
    when = f"{_e(_stamp(started, offset_hours)[6:])} 开始查搜索词，" if started else ""
    if done:
        state = ("搜索结果不完整（今天不再补）" if search_daily.incomplete_search(today)
                 else "查完了（今天不再补）")
    elif free and total and none == total:
        state = ("还没查完；TikHub 搜索接口这会儿不通，日检记下约 1 小时后再试"
                 "（等满 1 小时后的下一轮巡查自动再试，不会每 5 分钟反复查）")
    else:
        state = "还没查完；没拿到的搜索页，后面的巡查会接着补"
    # 手里这一份不是刚读的：读飞书没读成（留着上一份），或者放久了、后台正在重读。说清楚是几点读的、重读的是什么。
    read_at = _ms(view.get("read_at"))
    cached = ""
    if read_error or view.get("refreshing"):
        at = _clock(read_at, int(view.get("now") or 0) * 1000, offset_hours) if read_at else "之前"
        why = ("这一次没读到最新结果" if read_error
               else "后台正在重读飞书里的日检结果记录（只重读记录，不会重新搜索搜索词）")
        cached = (f"（本段用的是面板 {_e(at)} 从飞书读到的日检结果快照，{why}；"
                  "请刷新这一页看最新结果）")
    free_text = (f"今天日检有 <span class=num>{free}</span> 次 TikHub 搜索请求收到「这次不扣费」的 400 回复"
                 "（表示当时 TikHub 搜索接口不通）。") if free else ""
    if not total:
        return (f"<p class=strat-dy>{title}{cached}{when}{state}。今天没有要查的搜索词"
                "（没有表勾「搜索检查」，或者表里「搜索关键词」是空的）。</p>")
    counts = (f"<span class=num>{total}</span> 个搜索词：<span class=num>{full}</span> 个前 3 页都拿到了"
              + (f"，<span class=num>{first}</span> 个只给了第 1 页" if first else "")
              + (f"，<span class=num>{part}</span> 个只拿到一部分" if part else "")
              + (f"，<span class=num>{none}</span> 个一页没拿到" if none else "") + "。")
    if today.get("provider") == "socialdatax":
        return (f"<div class=note>{title}{cached}{when}{state}。{counts}"
                "本次日检使用 SocialDataX 搜索接口。手动「搜索可见试跑」使用 TikHub 搜索接口，"
                "翻页情况和排名可能不同。</div>")
    first_text = ("「只给了第 1 页」指 TikHub 搜索接口只返回了第 1 页、没给翻页要用的值，第 2、3 页翻不了，"
                  "所以日检和试跑都只能看到前 20 位；这不是接口不通，今天也不会再补。") if first else ""
    head = f"{title}{cached}{when}{state}。{counts}{free_text}{first_text}"
    if none == total:
        if done:
            return (f"<div class='note bad'>{head}<b>今天的日检收工了，到最后连第 1 页搜索结果都没拿到："
                    "TikHub 搜索接口多半一直不通。</b>这里今天不会再变了；要试跑就隔至少 1 小时再点。</div>")
        wait = ("你不用守着，约 1 小时后再刷新这一页看结果。") if free else (
                "过一会儿再刷新这一页看结果。")
        return (f"<div class='note bad'>{head}<b>连第 1 页搜索结果都没拿到：TikHub 搜索接口这会儿多半不通，"
                f"现在点下面「搜索可见试跑」也拿不到页。</b>{wait}</div>")
    if part or none:
        if done:
            return (f"<div class=note>{head}有没拿到的搜索页，今天的日检已经收工，这几页今天不再补"
                    f"（{_limits()}），这里不会再变成都拿到了。TikHub 搜索接口多半时通时不通："
                    "试跑可以点，拿不到的搜索页隔 1 小时以上再点一次补。</div>")
        return (f"<div class=note>{head}有没拿到的搜索页：多半是 TikHub 搜索接口时通时不通。日检今天还会再试"
                f"（{_limits()}）：等这里变成都拿到了、或者写着「查完了」再点试跑，"
                "成功的机会大。</div>")
    if cached:
        return f"<p class=strat-dy>{head}那时候 TikHub 搜索接口是通的；刷新这一页确认后再按下面第 1 步做。</p>"
    return f"<p class=strat-dy>{head}TikHub 搜索接口是通的，可以按下面第 1 步做。</p>"


def _head() -> str:
    return f"<h2 id=s-search>搜索可见（每天一次）</h2><p class=sub>{SUB}</p>"


def section(view: Optional[dict], offset_hours: float = 8.0) -> str:
    """整块 HTML。`view` 是 search_daily.view() 的结果；None = 面板没接登记表。
    出任何错都只这一块说一句（不带值），不让整个策略页出错。"""
    try:
        return _section(view, offset_hours)
    except Exception:                                           # noqa: BLE001
        return f"{_head()}<p class=strat-flag>{_e(search_daily.BROKEN)}。</p>"


def _section(view: Optional[dict], offset_hours: float) -> str:
    head = _head()
    if view is None:
        return (f"{head}<div class=empty>{_icon('lock')}没开：日检的账本和结果还没地方存。"
                "截图发 owner。</div>")
    parts = [head]
    if view.get("problem"):
        parts.append(f"<div class=empty>{_icon('alert-triangle')}没开：每月上限写得看不懂"
                     f"（要写一个正数，单位元，最多 {search_daily.CAP_MAX_YUAN:.0f}）。</div>")
    elif not view.get("enabled"):
        # 上限空着和设成 0 都走到这里（search_daily.monthly_cap：0 = 关），两种都说到（12-13 夜复核）。
        parts.append(f"<div class=empty>{_icon('search')}没开：每月上限没设，或者设成了 0（关着）。"
                     "要开就截图发 owner。</div>")
    if view.get("read_error"):
        parts.append(f"<p class=strat-flag>{_e(view['read_error'])}</p>")
    if view.get("stale_hint"):
        parts.append(f"<p class=strat-flag>{_e(view['stale_hint'])}</p>")
    result = view.get("result") if isinstance(view.get("result"), dict) else None
    read_at = _ms(view.get("read_at"))
    now_ms = int(view.get("now") or 0) * 1000
    if result is not None and view.get("refreshing"):
        parts.append(f"<p class=strat-flag>下面这一份是面板 {_e(_clock(read_at, now_ms, offset_hours))} 从飞书读到的"
                     "日检结果快照；后台正在重读飞书里的日检结果记录（只重读记录，不会重新搜索搜索词），"
                     "几秒钟后刷新这一页看最新的。</p>")
    if result is None:
        if view.get("loading"):
            parts.append("<p class=strat-dy>还在读日检结果，几秒钟后刷新这一页。</p>")
        elif view.get("enabled") and not view.get("read_error"):
            parts.append("<p class=strat-dy>还没有日检结果：北京时间 11:00 以后第一轮巡查查完一遍才有。</p>")
        return "".join(parts)
    if not view.get("enabled"):
        parts.append("<p class=strat-dy><b>关之前查的</b>（不再更新）：</p>")
    # 本月花了多少、上限多少、哪家不扣费不写在这里（12-13 交接前挪去监控面板，monitor_brief）；
    # 上限到了只说一句「本月不再查，数停在哪天」。
    parts.append(_capped_line(result, view, offset_hours))
    today = result.get("today") if isinstance(result.get("today"), dict) else {}
    parts.append(_today_line(today, view, offset_hours, capped=_capped(result, view)))
    tables = _items(today.get("tables"))
    if not tables:
        parts.append(f"<div class=empty>{_icon('search')}没有一张表开了「搜索检查」：在监控面板"
                     "「加表 / 改配置」里点那张表的「参数」，勾上「搜索检查」再保存。</div>")
    history = _items(result.get("history"))
    # 排在前面的别人的帖只摆今天的（search_daily.view 已经把旧的拿掉了，这里再对一次日子）。
    fresh = bool(today.get("day")) and str(today.get("day")) == str(view.get("day") or "")
    cut = bool(today.get(search_daily.OTHERS_CUT))
    for t in tables:
        parts.append(_sd_table(t, view, fresh, cut))
        trend = _sd_trend(history, f"{t.get('app_token')}|{t.get('table_id')}")
        if trend:
            parts.append(_strat_fold(f"<b>{_e(t.get('label') or '')}</b> 近 {search_daily.HISTORY_DAYS} 天",
                                     "<p class=fold-why>每天一行，最新的在上面。「前40 占查全的」= (前20 + 21–40) ÷ "
                                     "(帖子 − 没查全)，没查全的说不准，不算进去。</p>" + trend))
    if read_at:
        parts.append(f"<p class=foot-note>面板 {_e(_clock(read_at, now_ms, offset_hours))} 读的这一份"
                     "（有人打开这一页、离上次读超过 5 分钟时，后台重读一次）。</p>")
    parts.append(
        "<ul class=foot-note>"
        "<li>「没查全」：这张表的词里有没拿到的页（失败了、没轮到，或者第 1 页没给翻页用的值、后面的页翻不了），"
        "说不准它在不在里面，不算没搜到。</li>"
        "<li>「只在付费位」：只出现在广告位上，名次不算；页都拿全了才这么说。</li>"
        "<li>名次是供应商那一刻看到的综合排序，不是某个读者看到的；一张表的帖子在它自己的每个词下面都找，"
        "取最好的那个名次。</li>"
        "<li>词的原文和帖子链接只在这一页（要登录）上；后台的运行记录里只有 K01 这样的编号和个数。"
        f"词的原文只留最近 {search_daily.WORDS_SHOWN_DAYS} 天那一份，之后只显示编号。</li>"
        "</ul>")
    return "".join(parts)
