"""策略面板块①「近 3 天有没有冒头的帖？」的 HTML（2026-12 策略面板改版第 2 步 2c；数见 rising.py）。

照 directions_view 的分法：单独一个模块，`panel` 算好、这里拼好，`panel_view.strategy_page` 只多一个参数
（`rising_html`）、一处拼接——放在所有块的最前面：页头下面（该查没查的浅红块、读飞书失败那句之后），当然也在块②
（`s-period`）前面。一个项目一小段（`.pc`，和块②、块④同一套类，不加新样式）：项目名 → 一句（判不全的灰字接在后面）
→ 建议 → 卡片。明细（清单②，`s-new`）是紧跟在这一块下面的一个折叠（PR-5a，`strategy_page` 拼的），这里不再放
「明细：近 72 小时的新帖 ↓」那一行链接（2c 时清单②还在下面好几块之后，才要它）。
句子、卡片上的字全是 rising 拼好的纯文本，这里只排版、转义（项目名、方向、素人编号都是表里来的，一律过
`panel_view._e`）。卡片上「表里这一行」「看帖子」两个链接只放行 http(s)（和清单②同一个判法）。

这一块只看：没有按钮、表单、脚本，不发请求、不另读飞书；每次刷新都跟着面板缓存重算。出任何错都只这一块说一句
（只有类名），不让整个策略页出错。
"""

from __future__ import annotations

from typing import Optional

from . import rising, strategy
from .panel_view import _e, _post_cell, _record_link, _safe_href

# 出错的类名不上页面（12-14 前界面小改），放进悬停提示（排查用）。
FAILED = "这一块这次没算出来，别的块不受影响；刷新一次还这样就截图发 owner。"
# 页面上不露「清单②」这类编号代称，用标题原名（12-13 交接前）；「不等于实际投没投」只在这里说一次（rising.BOOST_NOTE）。
SUB = ("在冒头 = 机器在这一篇上记了起量时间；快到线 = 还没爆、离这张表的爆贴线不到 {line} 条。"
       "判法和页首那一句、「近 {hours} 小时的新帖」里的「为什么在这」同一个；投不投由策略定。" + rising.BOOST_NOTE)
RECORD = "表里这一行"


def title() -> str:
    """「近 3 天有没有冒头的帖？」（天数跟着清单②的窗口走）。"""
    return f"近 {rising.window_days()} 天有没有冒头的帖？"


def head() -> str:
    return f"<h2 id=s-rising>{_e(title())} <span class=n>每轮巡查后更新</span></h2>"


def _links(cl: "rising.CardLine") -> list:
    """「表里这一行」「看帖子」：只放行 http(s)，别的一律不出。"""
    out = []
    if _record_link(cl.record_url):
        out.append(f"<a href='{_e(cl.record_url)}' target=_blank rel='noopener noreferrer'>{RECORD}</a>")
    if _safe_href(cl.post_url):
        out.append(_post_cell(cl.post_url))
    return out


def _item(cl: "rising.CardLine") -> str:
    small = " · ".join(x for x in ([_e(cl.small)] if cl.small else []) + _links(cl))
    main = f"<span class=pc-m>{_e(cl.main)}</span>" if cl.main else ""
    return f"<li>{main}" + (f"<span class=pc-s>{small}</span>" if small else "") + "</li>"


def _cards(project: "rising.ProjectRising", now_ms: int) -> str:
    out = []
    for card in rising.cards(project, now_ms):
        items = "".join(_item(cl) for cl in card.lines)
        out.append(f"<div class=pc-card><p class=pc-ct>{_e(card.title)}</p><ul>{items}</ul></div>")
    return f"<div class=pc-cards>{''.join(out)}</div>" if out else ""


def _say(project: "rising.ProjectRising") -> tuple:
    """pc-say 那一句：(句子, 接在后面的灰字「（判不全的几样）」，没有是空串)。页面和「复制小结」都用它。"""
    return project.sentence, (f"（{'；'.join(project.caveats)}）" if project.caveats else "")


def _project(project: "rising.ProjectRising", now_ms: int) -> str:
    sentence, note = _say(project)
    say = _e(sentence) + (f"<span class=muted>{_e(note)}</span>" if note else "")
    parts = [f"<p class=pc-h><b>{_e(project.label)}</b></p>", f"<p class=pc-say>{say}</p>"]
    if project.suggestion:
        parts.append(f"<p class=pc-do>{_e(project.suggestion)}</p>")
    parts.append(_cards(project, now_ms))
    return f"<div class=pc>{''.join(parts)}</div>"


def failed(name: str) -> str:
    """这一块没算出来：标题 + 一句人话（类名只在悬停提示里），别的都不显示。"""
    return f"{head()}<p class=strat-flag title='{_e(name)}'>{_e(FAILED)}</p>"


def section(result: Optional["rising.Result"]) -> str:
    """策略面板块①整块。`result` 是 rising.build 的结果；None 或项目条上没有项目 = 空串（项目条那里已经说了）。
    出任何错都只这一块说一句（只有类名），不让整个策略页出错。"""
    try:
        return _section(result)
    except Exception as exc:                                    # noqa: BLE001
        return failed(type(exc).__name__)


def summary_lines(result: Optional["rising.Result"]) -> list:
    """页头「复制小结」里这一块的几行（PR-5b）：[(项目名, pc-say 那一句的纯文本，灰字接在后面)]，
    和 section 摆的是同一批项目、同一句（_say）。这一块不在页面上（None、项目条空着）= []。"""
    if result is None or not result.projects:
        return []
    return [(project.label, "".join(_say(project))) for project in result.projects]


def _section(result: Optional["rising.Result"]) -> str:
    if result is None or not result.projects:
        return ""
    parts = [head(), f"<p class=sub>{_e(SUB.format(line=strategy.NEAR_LINE, hours=strategy.NEW_POST_HOURS))}</p>"]
    parts += [_project(project, result.now_ms) for project in result.projects]
    return "".join(parts)
