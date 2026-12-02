"""「转交评论区」的转交单：一段可复制的文字。

监控的人在面板上看到负面，要控评（补新评论把负面压下去）的不自己去写评论，而是把
这一段发给负责评论区创作的人；对方处理完，监控的人只验收「问题还在不在」。
**面板不发消息**（飞书应用也没有发消息的权限）：这里只把字拼出来，人自己复制去发。

只用面板已经给这位用户看的那份待办（summary.TodoRow）来拼，手里没有别的东西，也就
不会比面板多露出什么。评论原文再收一道：转交单是要被贴出面板的，所以跟着
PANEL_SHOW_DIGEST——关着（默认）只写条数和命中词；开着才带评论正文，而且只带正文和
命中词（昵称、IP 属地、赞数在 summary.negative_digest_comments 里就去掉了）。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import summary
from .config import Settings

# 期望动作、命中原因：页面上各一个下拉，传回来的是代号；留痕里记的也是代号。
WANTS = {"control": "控评（补新评论把负面压下去）", "follow": "补承接评"}
# 负面词和竞品词在表里是同一份词表（「负面词」那一列），机器分不出命中的是哪一种
# （见 analyze.format_negative_digest），所以由转交的人选，不替人猜。
CAUSES = {"negative": "负面词", "competitor": "竞品词", "both": "负面词和竞品词"}
PLATFORMS = {"xhs": "小红书", "douyin": "抖音"}
# 标题只带开头这么多字（和待办列表上「哪一条」那一栏一样长），不把整段文案带出去。
TITLE_CHARS = 24
_BEIJING = timezone(timedelta(hours=8))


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
