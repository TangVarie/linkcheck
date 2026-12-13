"""策略面板上「项目要事」的方向、知识、发现那几处 HTML（2026-12-11 加，飞轮更新第 3 步；数据见 direction_notes.py）。

都不是新块，只是现有地方多一行或一个折叠：

* `strip_lines`：项目条每个在跑项目下面那一格里再起一行「方向 3 天前 · 知识 41 天前」（{table_id: HTML}，
  交给 milestones_view.progress_rows 和进度那一行拼在同一格）。过线、没写过的红字。
* `block_line`：块④每个项目上面「本周方向（12-08）：…」，下面一行小一号灰字是上一条（directions_view 拼进去）；
  `TAG` 是块④里对得上的方向值后面那个「本周定的」小标签。
* `recent_fold`：块④下面一个收起来的「最近 14 天的发现和知识」；一条都没有只放一行灰字说新发现记在哪。
* `comment_lines`：清单③「评论区要动的」标题下面，每个写过方向的项目一句「DEMO 本周方向（12-08）：…」。
* `summary_lines`：「复制小结」里「今天要你定的」后面那两句（纯文本）。

「内容」长的只摆一句（第一行、截到 60 字，全文放 title；`_said`），复制小结里那句是纯文本，几行并成一行截到 60 字。
表没建、没接登记表：全是空的，页面和第 2 步一字不差。**不加新样式**：红字借 `.bad`，上一条借 `.pc-s`，
一句借 `.pc-do`、`.strat-dy`，标签借 `.chip`，折叠借 `_strat_fold`，折叠里的单子借「其他项目」那一块的 `ul.strat-others`。
「内容」是人填的：一律转义；链接只放行 http(s)。
"""

from __future__ import annotations

from typing import Optional

from . import direction_notes as dn
from . import milestones as ms
from . import milestones_view as mv
from . import period_check
from . import project_notes as pn
from .panel_view import _e, _safe_href, _strat_fold

NEVER = "没写过"
LATE = "（{n} 天前，可能过期）"
THIS_WEEK = "本周方向"
PREVIOUS = "上一条"
TAG = " <span class=chip>本周定的</span>"
OPEN = "打开"
FOLD_TITLE = f"最近 {dn.RECENT_DAYS} 天的发现和知识"
FOLD_WHY = (f"「项目要事」表里最近 {dn.RECENT_DAYS} 天（今天往前数）记下的发现和知识，新的在前，"
            f"最多列 {dn.RECENT_MAX} 条。")
MORE = "还有 {n} 条"
# 折叠标题下面第一行灰字（12-13 夜）：新发现记在哪。运营面板那一节叫「策略记的发现」（ops_view.FINDINGS）；
# 运营那边一存就重读，策略页这边离上次读超过 1 分钟才在后台再读（manual_numbers.FEED_TTL），所以说「一两分钟」。
# 不放链接（三个面板不互链）。
ADD_WHERE = "有新发现：发给运营，在运营面板这个项目的「策略记的发现」里加；加完过一两分钟刷新这一页就能看到。"
# 一条都没有时块④下面只放这一行灰字（不放空折叠）。
NONE_YET = f"{FOLD_TITLE}：还没有。{ADD_WHERE}"


def _said(text: str) -> str:
    """表里的一句（方向、知识、发现的「内容」），照 milestones_view._text 的样子：取第一行非空、空白并成一个空格，
    超过 60 字截断加「…」（direction_notes.brief），转义；截了的（或者后面还有别的行）全文放 title（最多 300 字，
    direction_notes.whole）。短的一句和以前一字不差。"""
    short, full = dn.brief(text), dn.whole(text)
    if full == short:
        return _e(short)
    return f"<span title='{_e(full)}'>{_e(short)}</span>"


def _open(link: str) -> str:
    """「 · 打开」：只放行 http(s)，别的（`javascript:` 之类、空着）不放。"""
    href = _safe_href(link)
    if not href:
        return ""
    return f" · <a href='{_e(href)}' target=_blank rel='noopener noreferrer'>{OPEN}</a>"


def _ago(days: int) -> str:
    return "今天" if days == 0 else f"{days} 天前"


def _late(steer: "dn.Steer") -> str:
    return LATE.format(n=steer.days) if steer.stale else ""


# ---------- 项目条 ----------


def fresh_line(fresh: "dn.Fresh") -> str:
    """「方向 3 天前 · 知识 41 天前」：方向超过 7 天、知识超过 30 天、没写过的红字。"""
    parts = []
    for kind, days, late in ((pn.DIRECTION, fresh.direction, fresh.direction_stale),
                             (pn.KNOWLEDGE, fresh.knowledge, fresh.knowledge_stale)):
        text = f"{kind} {NEVER if days is None else _ago(days)}"
        parts.append(f"<span class=bad>{text}</span>" if late else text)
    return " · ".join(parts)


def strip_lines(result: Optional["dn.Result"]) -> dict:
    """{项目条那一行的 table_id: 「方向 N 天前 · 知识 N 天前」}。只有 READY 有（表空着第 2 步写一句灰字，
    不逐个项目标红）。"""
    if result is None or result.state != dn.READY:
        return {}
    return {table_id: fresh_line(result.ages[code]) for code, table_id in result.placed.items()}


# ---------- 块④ ----------


def block_line(steer: "dn.Steer") -> str:
    """块④一个项目上面那一句：最近一条方向的原文和日子（超过 7 天写几天前、可能过期），下面小一号灰字是上一条。"""
    latest = steer.latest
    text = (f"{THIS_WEEK}（{period_check.mmdd(latest.day)}）：{_said(latest.text)}{_late(steer)}"
            f"{_open(latest.link)}")
    if steer.previous is not None:
        before = steer.previous
        text += (f"<span class=pc-s>{PREVIOUS}（{period_check.mmdd(before.day)}）：{_said(before.text)}"
                 f"{_open(before.link)}</span>")
    return f"<p class=pc-do>{text}</p>"


def recent_fold(result: Optional["dn.Result"]) -> str:
    """块④下面那个收起来的「最近 14 天的发现和知识」：一行「MM-DD · 代号 · 类别 · 内容 · 打开」，新的在前，
    最多 10 条，多的写「还有 N 条」。一条都没有（表建好了一行没填，或者 14 天里没人记过）不放折叠，只放一行灰字
    「最近 14 天的发现和知识：还没有。有新发现：…」（12-13 夜复核：最需要知道记在哪的时候恰恰是一条都没有的时候）。
    表没建、没接登记表、读挂了还是空串。"""
    if result is None or result.state not in (dn.READY, ms.EMPTY):
        return ""
    if not result.recent:
        return f"<p class=foot-note>{_e(NONE_YET)}</p>"
    shown = result.recent[:dn.RECENT_MAX]
    items = "".join(f"<li>{period_check.mmdd(n.day)} · {_e(n.code)} · {_e(n.kind)} · {_said(n.text)}"
                    f"{_open(n.link)}</li>" for n in shown)
    more = len(result.recent) - len(shown)
    tail = f"<p class=fold-why>{MORE.format(n=more)}</p>" if more > 0 else ""
    return _strat_fold(f"{_e(FOLD_TITLE)} <b>{len(result.recent)}</b> 条",
                       f"<p class=fold-why>{_e(ADD_WHERE)}</p><p class=fold-why>{_e(FOLD_WHY)}</p>"
                       f"<ul class=strat-others>{items}</ul>{tail}")


# ---------- 清单③ ----------


def comment_lines(result: Optional["dn.Result"]) -> str:
    """清单③「评论区要动的」标题下面：每个写过方向的项目一句「DEMO 本周方向（12-08）：…」，超过 7 天的
    后面写「（N 天前，可能过期）」。没写过方向的项目不写（项目条上已经红字「没写过」）。"""
    if result is None or result.state != dn.READY:
        return ""
    return "".join(f"<p class=strat-dy><b>{_e(code)}</b> {THIS_WEEK}（{period_check.mmdd(steer.latest.day)}）："
                   f"{_said(steer.latest.text)}{_late(steer)}</p>" for code, steer in result.steer.items())


# ---------- 复制小结 ----------


def direction_sentence(result: Optional["dn.Result"]) -> str:
    """「本周方向：DEMO 示例方向甲；DEMO2 示例方向乙（10 天前）」：每个写过方向的项目最近那一条（纯文本，几行并成一行、
    截到 60 字加「…」），超过 7 天的写几天前；一个都没写过是「本周方向：没写过」。"""
    steer = result.steer if result is not None else {}
    items = "；".join(f"{code} {dn.whole(s.latest.text, dn.BRIEF_MAX)}" + (f"（{s.days} 天前）" if s.stale else "")
                     for code, s in steer.items())
    return f"{THIS_WEEK}：{items or NEVER}"


def summary_lines(found: Optional["ms.Result"], result: Optional["dn.Result"], failed: bool = False) -> list:
    """「复制小结」里「今天要你定的」后面那两句（纯文本）：「14 天内要到的：…」（就是页头那一句去掉标签，
    长的照页面截短）、「本周方向：…」。表没建、没接登记表 = []，小结一字不多；空着、读挂了、算挂了 =
    页面上那一句灰字。"""
    if failed:
        return [mv.FAILED]
    if found is None or found.state == ms.OFF:
        return []
    if found.state == ms.EMPTY:
        return [mv.EMPTY]
    if found.state == ms.ERROR:
        return [mv.READ_ERROR]
    return [mv.head_text(found), direction_sentence(result)]
