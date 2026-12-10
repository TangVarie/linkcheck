"""「转交评论区」的转交单、「转交执行」的名单：一段可复制的文字。

监控的人在面板上看到负面，要控评（补新评论把负面压下去）的不自己去写评论，而是把
这一段发给负责评论区创作的人；对方处理完，监控的人只验收「问题还在不在」。
**面板不发消息**（飞书应用也没有发消息的权限）：这里只把字拼出来，人自己复制去发。

只用面板已经给这位用户看的那份待办（summary.TodoRow）来拼，手里没有别的东西，也就
不会比面板多露出什么。评论原文再收一道：转交单是要被贴出面板的，所以跟着
PANEL_SHOW_DIGEST——关着（默认）只写条数和命中词，评论里的字一个都不带；开着才带
评论正文和命中词。IP 属地、赞数不带；昵称按快照那一格的格式剥掉
（summary.negative_digest_comments：第一个「冒号加空格」之前、不超过 24 个字的那一段），
昵称本身带「: 」或者超过 24 个字的剥不干净，会跟着正文出去。

「转交执行」（2026-12-07）：已失效、风控中的行按项目整批转给执行的人去查原因、补发。
名单同样只用面板已经读回来的那几行拼（exec_list），诊断信息只截开头——那一格里是
上游的错误说明和命中词，没有评论正文。名单里有失效信息和飞书行链接，只发内部。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import summary
from .config import Settings
from .rows import STATUS_GONE

# 期望动作、命中原因：页面上各一个下拉，传回来的是代号；留痕里记的也是代号。
WANTS = {"control": "控评（补新评论把负面压下去）", "follow": "补承接评"}
# 负面词和竞品词在表里是同一份词表（「负面词」那一列），机器分不出命中的是哪一种
# （见 analyze.format_negative_digest），所以由转交的人选，不替人猜：人没选就是
# unsure，转交单上照实写「没区分」，不拿「负面词」当默认冒充人判断过。
CAUSES = {"unsure": "负面词或竞品词，没区分", "negative": "负面词", "competitor": "竞品词",
          "both": "负面词和竞品词"}
PLATFORMS = {"xhs": "小红书", "douyin": "抖音"}
# 标题只带开头这么多字（和待办列表上「哪一条」那一栏一样长），不把整段文案带出去。
TITLE_CHARS = 24
_BEIJING = timezone(timedelta(hours=8))
# 转交执行的两类，键是留痕里 exec_handoff 的代号（日报按它拆数），值是名单上写的字。
# 名单写「链接失效」（飞书里筛的是流量状态这个标签），面板上这一行的原因叫「已失效」。
# 「疑似受限」不算：机器还没下结论，下一轮自己复核。
EXEC_KINDS = {"gone": "已失效", "risk": "风控中"}
# 一批最多几行：整批一次存进「面板设置」一格、状态事件先进待补写（OUTBOX_MAX_CHARS），
# 一条两百来字，太多会挤掉别的记录或丢事件。
EXEC_MAX_ROWS = 50
# 诊断信息截多长：和待办列表上那一格的摘要一样长。
DIAGNOSIS_CHARS = 48


def _stamp(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, _BEIJING).strftime("%m月%d日 %H:%M")


def ticket(todo: summary.TodoRow, *, want: str, cause: str, settings: Settings,
           show_comments: bool = False) -> str:
    """一张转交单。**纯函数。** want / cause 是 WANTS / CAUSES 里的代号。

    show_comments = 面板的 PANEL_SHOW_DIGEST。False 时评论正文一个字都不进转交单。
    """
    if want not in WANTS or cause not in CAUSES:
        raise ValueError("want / cause 不认识")
    comments = summary.negative_digest_comments(todo.negative_digest, settings)
    words = list(dict.fromkeys(word for _body, word in comments if word))
    count, lower = summary.negative_digest_count(todo.negative_digest, settings)
    lines = [f"【转交评论区】{todo.project}",
             "帖子链接：" + (todo.post_url or "这一行没有可点开的链接，请按标题找")]
    title = " ".join((todo.label or "").split())
    if title:
        lines.append("标题：" + (title if len(title) <= TITLE_CHARS
                                 else title[:TITLE_CHARS] + "…"))
    if todo.persona:
        lines.append(f"素人编号：{todo.persona}")
    lines.append("平台：" + PLATFORMS.get((todo.post_key or "").split(":", 1)[0], "未识别"))
    lines.append(f"命中原因：{CAUSES[cause]}"
                 + (f"（命中词：{'、'.join(words)}）" if words else ""))
    lines.append("发现时间：" + (f"{_stamp(todo.checked_at_ms)}（北京时间，最近一次巡查看到负面）"
                                 if todo.checked_at_ms is not None else "未知"))
    total = "条数待核实" if count is None else f"{'至少' if lower else '共'} {count} 条负面评论"
    if show_comments and comments:
        lines.append(f"负面摘要：{total}")
        lines.extend(f"{index}. " + (f"命中「{word}」：" if word else "") + body
                     for index, (body, word) in enumerate(comments, start=1))
    else:
        lines.append(f"负面摘要：{total}。评论原文不在转交单里，请打开帖子在评论区按命中词找。")
    lines.append(f"期望动作：{WANTS[want]}")
    lines.append("验收：处理完请回复转交人；下一轮巡查后由监控的同事验收问题还在不在。")
    return "\n".join(lines)


def exec_kinds(todo: summary.TodoRow, settings: Settings) -> list[str]:
    """这一行能不能转交执行、算哪一类（EXEC_KINDS 的代号，可以两样都有）。空 = 不能。"""
    risk = settings.tags.risk
    return [kind for kind, hit in (("gone", STATUS_GONE in todo.reasons),
                                   ("risk", bool(risk) and risk in todo.reasons)) if hit]


def _confirmed(todo: summary.TodoRow, kinds: list[str]) -> str:
    """名单上「什么时候确认的」那一句。表里没有「判失效的时刻」：最近检查时间每次复查都
    会被覆盖，所以只能写最近一次确认是哪一刻、连续几次取不到；「风控中」是标签，不记
    打上的时刻。"""
    if todo.checked_at_ms is None:
        return "最近检查：表里没有"
    when = f"{_stamp(todo.checked_at_ms)}（北京时间"
    if "gone" not in kinds:
        return f"最近检查：{when}；「风控中」这个标签不记打上的时刻）"
    if todo.refresh_status != STATUS_GONE:
        return (f"最近检查：{when}，这一次{todo.refresh_status or '没有结论'}，"
                "失效标签还在）")
    streak = f"，已连续 {todo.consecutive_failures} 次取不到" if todo.consecutive_failures else ""
    return f"最近一次确认失效：{when}{streak}）"


def exec_list(todos: list[summary.TodoRow], *, settings: Settings, now_ms: int) -> str:
    """「转交执行」的名单：一个项目勾的那几行。**纯函数。** todos 只放 exec_kinds 非空的行。

    要让执行的人不开面板也能在飞书里定位每一行：素人编号、标题开头、帖子链接拿去
    Ctrl+F，「飞书这一行」是兜底。末尾写验收怎么走（和面板上的规矩一致）。"""
    project = todos[0].project if todos else ""
    lines = [f"【转交执行】{project} · {len(todos)} 条 · {_stamp(now_ms)} 生成（内部，勿外发）"]
    seen: set[str] = set()
    for index, todo in enumerate(todos, start=1):
        kinds = exec_kinds(todo, settings)
        seen.update(kinds)
        platform = PLATFORMS.get((todo.post_key or "").split(":", 1)[0], "平台未识别")
        head = [todo.persona or "素人编号空着", platform, "、".join(EXEC_KINDS[k] for k in kinds)]
        if todo.archived:
            head.append("老帖·不自动查")
        title = " ".join((todo.label or "").split())
        if len(title) > TITLE_CHARS:
            title = title[:TITLE_CHARS] + "…"
        diagnosis = " ".join((todo.diagnosis or "").split())
        if len(diagnosis) > DIAGNOSIS_CHARS:
            diagnosis = diagnosis[:DIAGNOSIS_CHARS] + "…"
        lines.append(f"{index}. " + " / ".join(head))
        lines.extend("   " + line for line in (
            "帖子链接：" + (todo.post_url or "这一行没有可点开的链接，请按标题找"),
            "标题：" + (title or "表里没有"),
            "发布时间：" + (_stamp(todo.publish_ms) if todo.publish_ms is not None else "表里没填"),
            _confirmed(todo, kinds),
            "诊断：" + (diagnosis or "表里没有"),
            "飞书这一行：" + (todo.record_url or "没有链接，请按素人编号或标题找")))
    lines.append("验收：")
    if "gone" in seen:
        lines.append("- 链接恢复了的不用回复：下一次复查后面板自己收起（已失效的行隔几天才复查一次）。"
                     "想快一点，或者是不自动查的老帖，请监控的同事单独勾这一行「排队刷新」（花一次钱）。")
        # 补发占原行（2026-12-09 定：补发不新开一行，换了发布时间就当新的一篇；linkcheck#138/#144 读的时候认得出）。
        lines.append("- 补发了的：在飞书原行换上新链接、改成新的发布时间，「是否巡查」照旧勾着，再回面板点「已处理」。"
                     "不用新开一行，旧帖的数和失效记录机器认得出、不算。")
        lines.append("- 确认删了、不补发的：在飞书把这一行的「是否巡查」勾掉，再回面板点「已处理」。"
                     "只点「已处理」不勾掉，下一次复查还取不到，这一行会回到面板。")
    if "risk" in seen:
        lines.append("- 风控中：机器不会自己摘这个标签。处理好了在飞书摘掉「风控中」，"
                     "或者回面板点「已处理」。")
    return "\n".join(lines)
