"""策略面板上「项目要事」的节点和指标那几行 HTML（2026-12-11 加，飞轮更新第 2 步；数据见 milestones.py）。

三样，都不是新块，只是现有地方多一行：

* `head`：页头「今天要你定的」下面「14 天内要到的：」，后面一项一行「12-20 · DEMO · 中期汇报 · 剩 9 天」
  （日期 · 项目 · 节点 / 指标，12-13 夜从一句话改成一项一行），还剩 3 天以内、过了截止日还没做到的红字。
  读挂了只这一句灰字「项目要事这次没读到」。「复制小结」里还是一句话（`head_text`，各项用「；」连）。
* `strip_note`：表建好了一行没填，项目条上面一句灰字「项目要事表还空着」。
* `progress_rows`：项目条每个在跑项目那一行下面多一行（{table_id: <tr>}）：
  「下个节点 12-20 中期汇报（剩 9 天）· 爆贴 6/10（含铺评）· 篇数 80/120 · 时间过了 6 成」，落后的跟一个黄底「比时间慢」。
  第 3 步起同一格里再起一行「方向 N 天前 · 知识 N 天前」（direction_notes_view 拼好、从 `extra` 传进来）。

表没建、没接登记表、第一趟还没读完：三样都是空串，页面和加它以前一字不差。红字借 `.bad`，「比时间慢」借黄底的
`chip a`，灰字借 `.muted`、`.sub`；只有「14 天内要到的」那张小清单有自己的一条样式（`.strat-due`，12-13 夜）。
「内容」是人填的：一律转义，最多摆 SHORT 个字；链接只放行 http(s)。
"""

from __future__ import annotations

from typing import Optional

from . import milestones as ms
from . import period_check
from . import project_notes as pn
from .panel_view import _e, _plain, _safe_href

HEAD = "14 天内要到的："
NOTHING = "没有"
EMPTY = "项目要事表还空着"
READ_ERROR = "项目要事这次没读到"
FAILED = "项目要事这次没算出来"
PERIOD_END = "执行期结束"
NEXT = "下个节点"
SELF_CHECK = "自己核"
WITH_SEEDING = "（含铺评）"
SLOW = "比时间慢"
TO_CHECK = "待核实"
# 节点、指标名最多摆几个字，多的用省略号（全文在鼠标提示里）。
SHORT = 16
# 项目条有几列（panel_view._strat_lines 的表头）：进度那一行一格占满。
STRIP_COLUMNS = 8


def _num(value) -> str:
    if isinstance(value, float) and not value.is_integer():
        return f"{value:g}"
    return str(int(value))


def _text(text: str, link: str = "") -> str:
    """表里的一句（节点、指标名）：转义，长的截短（全文放 title），有 http(s) 链接就点得开。"""
    text = " ".join(str(text or "").split())
    short = text if len(text) <= SHORT else text[:SHORT] + "…"
    title = f" title='{_e(text)}'" if short != text else ""
    href = _safe_href(link)
    if href:
        return (f"<a href='{_e(href)}' target=_blank rel='noopener noreferrer'{title}>{_e(short)}</a>")
    return f"<span{title}>{_e(short)}</span>" if title else _e(short)


def _when(days: int, self_check: bool = False) -> str:
    if days > 0:
        text = f"剩 {days} 天"
    elif days == 0:
        text = "今天"
    else:
        text = f"过了 {-days} 天"
    return text + (f" · {SELF_CHECK}" if self_check else "")


def _target(metric: "ms.Metric") -> str:
    """目标照人写的原话摆（「180-200」「180 以上」「进入搜索前三」）；没带原话的（老的调用方）摆那条线。"""
    if metric.target_text:
        return " ".join(metric.target_text.split())
    return "" if metric.target is None else _num(metric.target)


def _metric_numbers(metric: "ms.Metric") -> str:
    """指标做到多少：系统数了的「4/10」（爆贴后面注「含铺评」），数不出来的「待核实/10」，自己核的「目标 10」。
    目标都照人写的原话（「6/180-200」「目标 进入搜索前三」）。"""
    target = _target(metric)
    if not metric.counted:
        return f"目标 {target}"
    done = TO_CHECK if metric.actual is None else _num(metric.actual)
    return f"{done}/{target}" + (WITH_SEEDING if metric.key == ms.HOT else "")


def _label(item: "ms.Item") -> str:
    if item.kind == ms.PERIOD_END:
        return PERIOD_END + (f"（{_e(item.table_label)}）" if item.table_label else "")
    if item.kind == ms.METRIC and item.metric is not None:
        return f"{_text(item.text, item.link)}截止 {_e(_metric_numbers(item.metric))}"
    return _text(item.text, item.link)


def _item(item: "ms.Item") -> str:
    """一项：日期 · 项目 · 节点 / 指标 · 剩几天（12-13 夜起日期打头，一项一行时按日子往下读）。"""
    text = (f"{_e(period_check.mmdd(item.day))} · {_e(item.code)} · {_label(item)} · "
            f"{_e(_when(item.days, item.self_check))}")
    return f"<span class=bad>{text}</span>" if item.red else text


def head(result: Optional["ms.Result"], failed: bool = False) -> str:
    """页头「今天要你定的」下面那一行。表没建（OFF）、表空着（灰字在项目条上面）是空串。
    有要到的：「14 天内要到的：」后面一张小清单，一项一行；一项都没有还是一句「14 天内要到的：没有」。"""
    if failed:
        return f"<p class=strat-answer><span class=muted>{_e(FAILED)}</span></p>"
    if result is None or result.state in (ms.OFF, ms.EMPTY):
        return ""
    if result.state == ms.ERROR:
        return f"<p class=strat-answer><span class=muted>{_e(READ_ERROR)}</span></p>"
    if not result.head:
        return f"<p class=strat-answer>{HEAD}{NOTHING}</p>"
    items = "".join(f"<li>{_item(i)}</li>" for i in result.head)
    return f"<div class=strat-answer>{HEAD}<ul class=strat-due>{items}</ul></div>"


def head_text(result: Optional["ms.Result"], failed: bool = False) -> str:
    """`head` 的纯文本（「复制小结」用）：还是一句话，各项用「；」连。`head` 是空串时这里也是空串。"""
    page = head(result, failed)
    if not page or result is None or failed or result.state == ms.ERROR or not result.head:
        return _plain(page)
    return HEAD + "；".join(_plain(_item(i)) for i in result.head)


def strip_note(result: Optional["ms.Result"]) -> str:
    """表建好了、一行都没填：项目条上面一句灰字（不逐个项目标红）。别的时候是空串。"""
    if result is None or result.state != ms.EMPTY:
        return ""
    return f"<p class=sub>{_e(EMPTY)}</p>"


def _next(item: "ms.Item") -> str:
    what = PERIOD_END if item.kind == ms.PERIOD_END else _text(item.text, item.link)
    text = f"{NEXT} {_e(period_check.mmdd(item.day))} {what}（{_e(_when(item.days))}）"
    return f"<span class=bad>{text}</span>" if item.red else text


def _metric(metric: "ms.Metric") -> str:
    name = _text(metric.name, metric.link)
    if not metric.key:
        return f"{name} {_e(_metric_numbers(metric))} · {SELF_CHECK}"
    return f"{name} {_e(_metric_numbers(metric))}"


def _share(share) -> str:
    n = pn.tenths(share)
    return "时间过完了" if n >= 10 else f"时间过了 {n} 成"


def progress_line(progress: "ms.Progress", table_id: str) -> str:
    """一个代号的进度那一行（不带 <tr>）。`table_id` 是它摆在项目条哪一行下面：和按哪张表数的不是同一张时，
    开头写明是哪张表。"""
    parts = []
    if progress.next is not None:
        parts.append(_next(progress.next))
    if progress.problem:
        parts.append(_e(progress.problem))
        parts += [_metric(m) for m in progress.metrics if not m.key]
    else:
        parts += [_metric(m) for m in progress.metrics]
        if progress.share is not None:
            parts.append(_share(progress.share))
    text = " · ".join(parts)
    if progress.slow and not progress.problem:
        text += f" <span class='chip a'>{SLOW}</span>"
    if progress.table_id != table_id:
        text = f"{_e(progress.label)}：{text}"
    return text


def progress_rows(result: Optional["ms.Result"], extra: Optional[dict] = None) -> dict:
    """项目条上要多摆的那几行：{项目条那一行的 table_id: 紧跟在它后面的 <tr>}。只有 READY 有。
    `extra`：{table_id: 同一格里再起一行的 HTML}（第 3 步「方向 N 天前 · 知识 N 天前」，direction_notes_view
    拼好的）：和进度那一行摆在同一格（`<br>` 隔开，手机上也还是一张卡）；这个代号没有进度那一行就只有它。
    不给就和第 2 步一字不差。"""
    if result is None or result.state != ms.READY:
        return {}
    lines = {table_id: progress_line(p, table_id) for table_id, p in result.progress.items()}
    for table_id, more in (extra or {}).items():
        if more:
            lines[table_id] = f"{lines[table_id]}<br>{more}" if table_id in lines else more
    return {table_id: f"<tr><td colspan={STRIP_COLUMNS}>{line}</td></tr>" for table_id, line in lines.items()}
