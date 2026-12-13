"""策略面板块④「各方向这一期怎么样？」的 HTML（2026-12 策略面板改版第 2 步 2b；数见 directions.py）。

照 period_view 策略那一块的分法：单独一个模块，`panel` 算好、这里拼好，`panel_view.strategy_page` 只多一个参数、
一处拼接（放在「这一期做出来没有」后面、「自己查（数据大库）」前面）。一个项目一小段（`.pc`，和块②同一套类）：
哪张表、数的哪一段 → 一句 → 建议 → 卡片 → 折起来的「明细」；整块最后一个「怎么算的」。句子、卡片、明细上的字
全是 directions 拼好的纯文本，这里只排版、转义（项目名、方向名都是表里来的，一律过 `panel_view._e`）。

卡片上的方向名是去数据大库的普通链接（这张表 + 本期 + dir=方向名，directions.data_params 拼的查询串），
只放行 `/data?` 开头的本站地址。这一块只看：没有按钮、表单、脚本，不发请求、不另读飞书；每次刷新都跟着面板
缓存重算。出任何错都只这一块说一句（只有类名），不让整个策略页出错。

「项目要事」表的方向（飞轮更新第 3 步，`section` 的 `notes`）：每个项目在建议下面、卡片上面多一句最近一条方向
（上一条小一号灰字，direction_notes_view.block_line），卡片和明细里在那条方向原文里原样出现的方向值后面挂一个
「本周定的」（direction_notes.picked，不猜近似的）。不给 `notes` 就和以前一字不差。
"""

from __future__ import annotations

from typing import Optional

from . import board, direction_notes_view, directions, period_check
from .panel_view import _e, _strat_fold, _strat_how, _urlencode

BLOCK_TITLE = "各方向这一期怎么样？"
BLOCK_HEAD = f"<h2 id=s-direction>{BLOCK_TITLE} <span class=n>每轮巡查后更新</span></h2>"
BLOCK_SUB = ("系统给数、策略判：每个方向这一期发了多少、爆了多少、风控·失效多少，只摆数、不下结论。"
             "方向名点过去是数据大库（这张表、本期、这个方向），在那边还能筛、能导出。")
NOT_READ = "执行期这一趟还没读到（没接登记表，或者还在读），「本期」先都按最近 {days} 天，也没有上期可比。"
# 出错的类名不上页面（12-14 前界面小改），放进悬停提示（排查用）。
FAILED = "这一块这次没算出来，别的块不受影响；刷新一次还这样就截图发 owner。"
# 「怎么算的」三条（最后一条带规则版本：口径一改 directions.RULES 就加一）。
HOW = (
    f"本期 = 流量看板这张表的执行期（没设看最近 {board.DEFAULT_DAYS} 天）；篇数、爆（爆贴 + 大爆，按此刻档位）、"
    "风控·失效和看板这一期那一格同一批帖。上期 = 同一个项目代号的上一张表，按它自己的执行期数。",
    "方向按飞书原值，不归并；一篇填了几个方向每个各算一次，加起来会比总篇数多；流量 / 产品按方向开头两个字分。",
    f"产品方向是承接帖，不按爆算；一个方向本期不到 {directions.MIN_RATE_POSTS} 篇只给数，不算爆率"
    f"（规则版本 {directions.RULES}）。",
)
# 各项目那一句都一样时（至少两个项目）只说一次，逐项目那几段收进一个折叠（12-13 交接前；块③「爆帖之后」也用这一套）。
# 「复制小结」里同样只一行（summary_lines 给 (「」, 这一句)，panel_view._strat_summary 不加项目名）。
# 写成「N 个项目一样：那一句」，不硬拼「N 个项目都」+ 那一句：有的句子以「这张表…」「本期…」开头，拼起来读不通（12-13 复核）。
SAME = "{n} 个项目一样：{say}"
SAME_OPEN = "展开看各项目"
DETAIL_TITLE = "明细：按发布周（{n} 行）"
DETAIL_WHY = ("一行一个方向，按本期篇数从多到少；一列一周（北京时间周一到周日，表头写那周周一），"
              "格子是那一周发的篇数和其中爆几篇，0 篇空着。「（空）」是方向空着的帖。")
LOCAL_PREFIX = "/data?"


def same_say(sentences) -> str:
    """各项目那一句都一样、而且至少两个项目 = 那一句；有不同的、只有一个项目 = 空串（照旧一个项目一段）。"""
    said = list(sentences)
    return said[0] if len(said) > 1 and all(x == said[0] for x in said) else ""


def same_block(n: int, say: str, inner: str) -> str:
    """「N 个项目一样：{那一句}」+ 折叠「展开看各项目」（里面是原来的逐项目段落，一字不差）。只看：普通 <details>，不用脚本。"""
    return (f"<p class=pc-say>{_e(SAME.format(n=n, say=say))}</p>"
            f"<details class=pc-same><summary>{SAME_OPEN}</summary>{inner}</details>")


def same_summary(labels_says: list) -> list:
    """「复制小结」那几行：各项目那一句都一样时收成一行 [("", 「N 个项目一样：…」)]，否则原样。"""
    say = same_say(x for _label, x in labels_says)
    return [("", SAME.format(n=len(labels_says), say=say))] if say else labels_says


def _local_href(href: str) -> str:
    """去数据大库的相对链接：只放行 `/data?` 开头、不带空白和引号的；别的一律当没有。"""
    href = href or ""
    if not href.startswith(LOCAL_PREFIX) or any(ch.isspace() or ch in "'\"<>\\" for ch in href):
        return ""
    return href


def _span(start, end) -> str:
    mmdd = period_check.mmdd
    if start and end:
        return f"{mmdd(start)}～{mmdd(end)}"
    if start:
        return f"{mmdd(start)} 起"
    return f"到 {mmdd(end)}" if end else ""


def _when(project: "directions.Project", read: bool) -> str:
    """项目名后面那一小段：数的是哪一段、上期是哪张表。"""
    if project.own:
        text = f"执行期 {_span(project.start, project.end)}"
    else:
        text = ("没设执行期，" if read else "") + (f"看最近 {board.DEFAULT_DAYS} 天"
                                                f"（{_span(project.start, project.end)}）")
    if project.previous:
        text += f" · 上期 {project.previous}（{_span(project.previous_start, project.previous_end)}）"
    return text


def _main(line: "directions.CardLine", picked=frozenset()) -> str:
    """卡片上一行的大字。`picked`：本周定的那几个方向名；这一行说的就是其中一个（开头是「方向名」）就挂「本周定的」。"""
    if not line.main:
        return ""
    text = _e(line.main)
    tag = ""
    if line.link:
        lead, params = line.link
        href = _local_href(LOCAL_PREFIX + _urlencode(params))
        if href and line.main.startswith(lead):
            text = f"<a href='{_e(href)}'>{_e(lead)}</a>{_e(line.main[len(lead):])}"
        if lead in {f"「{name}」" for name in picked}:
            tag = direction_notes_view.TAG
    return f"<span class=pc-m>{text}{tag}</span>"


def _cards(project: "directions.Project", after_burst: Optional[int] = None, picked=frozenset()) -> str:
    out = []
    for card in directions.cards(project, after_burst):
        items = "".join(
            f"<li>{_main(cl, picked)}" + (f"<span class=pc-s>{_e(cl.small)}</span>" if cl.small else "") + "</li>"
            for cl in card.lines)
        out.append(f"<div class=pc-card><p class=pc-ct>{_e(card.title)}</p><ul>{items}</ul></div>")
    return f"<div class=pc-cards>{''.join(out)}</div>" if out else ""


def _detail(project: "directions.Project", picked=frozenset()) -> str:
    rows = directions.detail(project)
    if not rows:
        return ""
    head = "<th>方向</th>" + "".join(f"<th>{_e(h)}</th>" for h in directions.detail_heads(project))
    body = "".join(
        f"<tr><td>{_e(row.name)}{direction_notes_view.TAG if row.name in picked else ''}</td>"
        + "".join(f"<td class=nowrap>{_e(cell)}</td>" for cell in row.cells)
        + f"<td class=nowrap>{_e(row.total)}</td></tr>"
        for row in rows)
    table = (f"<div class=tablewrap><table class=pc-days><thead><tr>{head}</tr></thead>"
             f"<tbody>{body}</tbody></table></div>")
    return _strat_fold(_e(DETAIL_TITLE.format(n=len(rows))), f"<p class=fold-why>{_e(DETAIL_WHY)}</p>{table}")


def _project(project: "directions.Project", read: bool, after_burst: Optional[int] = None,
             steer=None) -> str:
    """一个项目一小段。`steer`：这个项目代号在「项目要事」表里最近一条方向（direction_notes.Steer；没写过、
    表没建是 None）：建议下面多一句，卡片和明细里对得上的方向值挂「本周定的」。"""
    parts = [f"<p class=pc-h><b>{_e(project.label)}</b> · {_e(_when(project, read))}</p>",
             f"<p class=pc-say>{_e(project.sentence)}</p>"]
    if project.suggestion:
        parts.append(f"<p class=pc-do>{_e(project.suggestion)}</p>")
    picked = frozenset()
    if steer is not None:
        parts.append(direction_notes_view.block_line(steer))
        picked = frozenset(t.name for t in project.tallies if steer.picked(t.name))
    parts += [_cards(project, after_burst, picked), _detail(project, picked)]
    return f"<div class=pc>{''.join(parts)}</div>"


def failed(name: str) -> str:
    """这一块出错了：标题 + 一句人话（类名只在悬停提示里），别的都不显示。"""
    return f"{BLOCK_HEAD}<p class=strat-flag title='{_e(name)}'>{_e(FAILED)}</p>"


def section(result: Optional["directions.Result"], after: Optional[dict] = None,
            notes: Optional[dict] = None) -> str:
    """策略面板块④整块。`result` 是 directions.build 的结果；None 或项目条上没有项目 = 空串（和「自己查」一样，
    项目条那里已经说了）。`after` = 块③算出来的 {table_id: 发在爆帖起量后 2 天内的产品帖篇数}
    （after_burst.products_by_table；没有的项目产品方向那张卡不多那一行）。
    `notes` = 「项目要事」表里每个代号最近一条方向 {代号: direction_notes.Steer}（飞轮更新第 3 步；
    direction_notes.Result.steer）；不给、空着 = 和以前一字不差。
    出任何错都只这一块说一句（只有类名），不让整个策略页出错。"""
    try:
        return _section(result, after or {}, notes or {})
    except Exception as exc:                                    # noqa: BLE001
        return failed(type(exc).__name__)


def summary_lines(result: Optional["directions.Result"]) -> list:
    """页头「复制小结」里这一块的几行（PR-5b）：[(项目名, pc-say 那一句)]，和 section 摆的是同一批、同一句。
    这一块不在页面上（None、项目条空着）= []。"""
    if result is None or not result.projects:
        return []
    return same_summary([(project.label, project.sentence) for project in result.projects])


def _section(result: Optional["directions.Result"], after: dict, notes: dict) -> str:
    if result is None or not result.projects:
        return ""
    sub = BLOCK_SUB
    if not result.periods_read:
        sub += NOT_READ.format(days=board.DEFAULT_DAYS)
    parts = [BLOCK_HEAD, f"<p class=sub>{_e(sub)}</p>"]
    each = "".join(_project(project, result.periods_read, after.get(project.table_id),
                            notes.get(period_check.project_code(project.label)))
                   for project in result.projects)
    say = same_say(project.sentence for project in result.projects)
    parts.append(same_block(len(result.projects), say, each) if say else each)
    parts.append(_strat_how("<ul class=foot-note>" + "".join(f"<li>{_e(n)}</li>" for n in HOW) + "</ul>"))
    return "".join(parts)
