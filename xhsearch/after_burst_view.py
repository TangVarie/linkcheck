"""策略面板块③「爆帖之后搜索动没动？」的 HTML（2026-12 策略面板改版第 4 步 4b；数见 after_burst.py）。

照 directions_view 的分法：单独一个模块，`panel` 算好、这里拼好，`panel_view.strategy_page` 只多一个参数
（`after_html`）、一处拼接——放在块②「这一期做出来没有」（`s-period`）后面、块④「各方向这一期怎么样？」
（`s-direction`）前面。一个项目一小段（`.pc`，和块②、块④同一套类，不加新样式）：哪张表、数的哪一段 → 一句 →
卡片；整块一句建议（分了组的项目有一个就给），最后一个「怎么算的」。句子、卡片上的字全是 after_burst 拼好的纯文本，
这里只排版、转义（项目名是表里来的，一律过 `panel_view._e`）。

这一块只看：没有按钮、表单、脚本、链接，不发请求、不另读飞书；每次刷新都跟着面板缓存和块②那一份重算。出任何错都只
这一块说一句（只有类名），不让整个策略页出错。
"""

from __future__ import annotations

from typing import Optional

from . import after_burst, board, config, period_check
from .directions_view import _span, same_block, same_say, same_summary
from .panel_view import _e, _icon, _strat_how

BLOCK_TITLE = "爆贴之后搜索动没动？"
BLOCK_HEAD = f"<h2 id=s-after>{BLOCK_TITLE}</h2>"
BLOCK_SUB = (f"系统给数、策略判：本期的爆贴按起量日分组，每组起量后 {after_burst.AFTER_DAYS} 天的搜索指数比前 "
             f"{after_burst.BEFORE_DAYS} 天高多少、低多少，前后有没有投流记录、有没有发产品帖，只摆数、不下结论。")
# 出错的类名不上页面（12-14 前界面小改），放进悬停提示（排查用）。
FAILED = "这一块这次没算出来，别的块不受影响；刷新一次还这样就截图发 owner。"
FILLED = "搜索指数填到 {day}"


def _tiers() -> str:
    """「0～2 天的帖 8 小时，3～7 天的帖 24 小时，8～30 天的帖 72 小时」：巡查间隔，照 config.RefreshTiers 的默认档拼。"""
    out, low = [], 0
    for days, hours in config.RefreshTiers().tiers:
        out.append(f"{low}～{days} 天的帖 {hours} 小时")
        low = days + 1
    return "，".join(out)


# 「怎么算的」三条（第一条带规则版本：口径一改 after_burst.RULES 就加一）。
HOW = (
    f"起量后 {after_burst.AFTER_DAYS} 天比前 {after_burst.BEFORE_DAYS} 天 = 起量日起 {after_burst.AFTER_DAYS} 天的均值"
    f" − 前 {after_burst.BEFORE_DAYS} 天的中位数（{after_burst.AFTER_DAYS} 天都要有数，前 {after_burst.BEFORE_DAYS} 天"
    f"至少 {after_burst.MIN_BEFORE} 天有数，{period_check.CENSORED}不算有数）；起量日相隔不超过 {after_burst.MERGE_GAP} 天"
    f"的合成一组；按北京时间算日子（规则版本 {after_burst.RULES}）。",
    f"起量时间是巡查第一次看到评论猛涨的那一轮，误差等于巡查间隔：{_tiers()}。",
    "「爆」是评论数线，里面有我们铺的评论；「没有投流记录」不等于没投；投别的帖也算进前后的投流记录。",
)


def _when(project: "after_burst.Project") -> str:
    """项目名后面那一小段：数的哪一段（和块④一样）、搜索指数填到哪天。"""
    if project.own:
        text = f"执行期 {_span(project.start, project.end)}"
    elif project.start is not None or project.end is not None:
        text = f"看最近 {board.DEFAULT_DAYS} 天（{_span(project.start, project.end)}）"
    else:
        text = ""
    if project.filled_to is not None:
        filled = FILLED.format(day=period_check.mmdd(project.filled_to))
        text = f"{text} · {filled}" if text else filled
    return text


def _cards(project: "after_burst.Project") -> str:
    out = []
    for card in after_burst.cards(project):
        items = "".join(
            f"<li><span class=pc-m>{_e(cl.main)}</span>"
            + (f"<span class=pc-s>{_e(cl.small)}</span>" if cl.small else "") + "</li>"
            for cl in card.lines)
        out.append(f"<div class=pc-card><p class=pc-ct>{_e(card.title)}</p><ul>{items}</ul></div>")
    return f"<div class=pc-cards>{''.join(out)}</div>" if out else ""


def _project(project: "after_burst.Project") -> str:
    when = _when(project)
    head = f"<b>{_e(project.label)}</b>" + (f" · {_e(when)}" if when else "")
    parts = [f"<p class=pc-h>{head}</p>", f"<p class=pc-say>{_e(project.sentence)}</p>", _cards(project)]
    return f"<div class=pc>{''.join(parts)}</div>"


def failed(name: str) -> str:
    """这一块算不出来：标题 + 一句人话（类名只在悬停提示里），别的都不显示。"""
    return f"{BLOCK_HEAD}<p class=strat-flag title='{_e(name)}'>{_e(FAILED)}</p>"


def section(result: Optional["after_burst.Result"]) -> str:
    """策略面板块③整块。`result` 是 after_burst.build 的结果；None 也当「块②没有搜索指数」（整块一句）。
    出任何错都只这一块说一句（只有类名），不让整个策略页出错。"""
    try:
        return _section(result)
    except Exception as exc:                                    # noqa: BLE001
        return failed(type(exc).__name__)


def summary_lines(result: Optional["after_burst.Result"]) -> list:
    """页头「复制小结」里这一块的几行（PR-5b）：[(项目名, pc-say 那一句)]，和 section 摆的是同一批、同一句。
    块②没有搜索指数（整块只有那一句说明）= []。"""
    if result is None or result.no_index:
        return []
    return same_summary([(project.label, project.sentence) for project in result.projects])


def _section(result: Optional["after_burst.Result"]) -> str:
    parts = [BLOCK_HEAD, f"<p class=sub>{_e(BLOCK_SUB)}</p>"]
    if result is None or result.no_index:
        parts.append(f"<div class=empty>{_icon('inbox')}{_e(after_burst.NO_INDEX)}</div>")
        return "".join(parts)
    # 各项目那一句都一样（比如都「等搜索指数填上再看」那一整句）：只说一次，逐项目那几段收进「展开看各项目」。
    each = "".join(_project(project) for project in result.projects)
    say = same_say(project.sentence for project in result.projects)
    parts.append(same_block(len(result.projects), say, each) if say else each)
    if result.grouped:
        parts.append(f"<p class=pc-do>{_e(after_burst.SUGGESTION)}</p>")
    parts.append(_strat_how("<ul class=foot-note>" + "".join(f"<li>{_e(n)}</li>" for n in HOW) + "</ul>"))
    return "".join(parts)
