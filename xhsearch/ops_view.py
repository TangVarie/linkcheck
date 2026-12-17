"""运营面板（/ops，2026-12-11 加）的 HTML：一页，按项目一块一块往下排。写操作在 ops.py，路由在 panel.py。

页头下面：有项目还没对上写作台代号时一张浅青提示卡「N 个项目还没对上写作台代号…」（项目名点了跳到那一块，`unlinked`；
写作台没接上、这次没读到代号表时不出）。
每个项目一块（面板上的项目顺序，`period_check.codes_of`；结案的表只属于它们的代号不列）：
最上面一行写作台代号（对上了哪个 / 还没对上、建议、「对上」「换」「解除」，写作台没接上就没有这一行，见 ops.py
「写作台代号」），紧跟着背景卡一句话（整理好了没有、写作台说还缺什么 +「传文件」，从写作台读的，ops_desk）、
① 节点 ② 指标 ③ 方向和知识文件 ④ 发现（折起来）。
表还没建 → 只有一张浅青提示卡（三句话）和「建「项目要事」表」按钮（走 POST /api/projects/notes_table）：
能建时按钮填色（这一屏唯一的填色按钮）、旁边写建了会怎样；搜索指数表还没有时（12-13 夜起）换成填色的
「两张表一起建」（走 POST /api/ops/tables_create：先照监控面板建「搜索指数」表、开权限，再建这张）；
还没读到、位置读不懂时按钮灰着、旁边写为什么。

样式尽量借现成的（样式表几个页面共用，加一条别的页面的字节就变了）：借流量看板那几页的版式（`.bd-page`、顶栏；
顶栏只有「工作台」一个链接，`TOP_LINKS`）、
「加表」框（`.addbox`、`.row`）、发丝线小节（`.share`）、明细表（`.dl`）、折叠（`.fold`）、`.out`（保留换行）。
为「AI 找节点和指标」的草稿加了四条（`.ops-draft`、`.ops-draft-err`：格子下面的原话、没存上的原因、要填的格子标红）；
12-12 界面小改又加了几条（`.tip` 浅青提示卡、`.why` 按钮旁一句、`button.danger-ink` 红字的「删」、
`.out[data-state]` 成功的几秒后淡出 / 没成的红字留着）。
一屏只留一个填色按钮：每个项目块里是「上传」；别的（加节点、加指标、存、对上、删……）都是浅灰或红字。
写成功以后先局部刷新：请求带 `X-Ops-Partial`，服务端只回刚落库的那几块 HTML（`regions`：几张表、项目头、
页头提示卡，ops.py `_render_regions`），脚本过三道闸门（服务端实例号 / 版本号 revision / 浏览器请求序号，旧回包一个格子
都不碰）就地换掉，别的表单里没存的字不动；回包没带 `regions`（或改写作台代号牵动了别的几期）、又没有别的草稿要保的，
才把那句话记进 sessionStorage、整页刷新兜底。
操作的结果写在刚点的按钮 / 那一行下面（每个结果位置有自己的 id，整页刷新以后脚本照 id 摆回去、滚到眼前），
页面顶上（顶栏下）同时一条；成功的几秒后淡出，没成的一直留着，直到下一次操作；传文件、重新交只成了一半的
（服务端回 `stay`）也留着。
表里来的字、写作台来的字（项目名、卡的全文、一句话说明、文件名）一律过 `_e`；浏览器那头显示回包也只用 textContent。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from . import direction_notes, manual_numbers, milestones, ops, ops_ai, ops_desk, period_check, project_notes as pn
from .milestones_view import _when
from .panel_view import _BOARD_SCRIPT, _LOGO, _bd_top, _clock, _e, _icon, _shell
from .period_view import (LOADING, MISSING_COLUMN, NO_REGISTRY, NOTES_DELETED, NOTES_MORE, NOTES_SHOWN,
                          NOTES_WHY_AGAIN, READ_ERROR, READ_ERROR_FIRST, _empty, _line, _note, _notes_problem)

TITLE = "运营面板"
WHEN = "运营面板"           # 顶栏左边只写在哪个面板（2026-12-13 各页统一）
# 顶栏只有「工作台」（回 /）：三个面板不互相跳，统一从工作台进（owner 12-08 / 12-11），不链监控面板、策略面板。
TOP_LINKS = (("/", "工作台"),)
# 背景卡是什么（U-03）：固定那句末尾和现状句后面都接这一句，页头换成现状句时第一次来的人也看得到。
CARD_WHAT = "传上去的方向、知识文件，写作台几分钟后整理成「背景卡」，写手写稿时看。"
LEDE = ("运营在这一页上记节点、指标，上传方向、知识文件，不用打开飞书表。"
        "写进去的就是策略页读的那一份。" + CARD_WHAT)
# 页头那一句（12-13 夜）：能拼出现状就说现状（几个项目、最近的节点、几个没对上写作台、谁的背景卡没整理成），
# 后面照样接 CARD_WHAT；一样都拼不出（没项目、表不能用、都没事）才退回上面的 LEDE。
LEDE_NOW = "{n} 个项目：{bits}。"
LEDE_NODE = "最近的节点是 {code}「{text}」，{when}"
LEDE_NODE_IN = "{n} 天后到"
LEDE_NODE_TODAY = "今天到"
LEDE_UNLINKED = "{n} 个还没对上写作台代号"
LEDE_FAILED = "{names} 的背景卡没整理成"
LEDE_FAILED_MANY = "{names} 等 {n} 个项目的背景卡没整理成"      # 超过 3 个：只点前 3 个名
LEDE_TEXT_MAX = 16
# 表没建那一屏（12-12 界面小改，排期第 5 行）：一张浅青提示卡，按钮在卡里，按钮旁一句为什么点不了 / 点了会怎样。
NO_TABLE_WHAT = "这一页要先有一张「项目要事」表，节点、指标、文件都记在里面。"
# 搜索指数表还没建时的按钮（12-13 夜，UI-36）：先走监控面板「建「搜索指数」表」那一套（manual_numbers.create：
# 建多维表格、按「新建的表给谁开权限」开权限，选了群的群里收到一条飞书通知），再在同一个多维表格里建「项目要事」
# （manual_numbers.create_notes：不另开权限、不发通知）。按钮旁和确认框照这个实际行为写。
# 第二轮（12-13 夜）：「新建的表给谁开权限」「应用自己的空间」运营看不懂，改说是谁在哪设的那份名单；按钮名照按钮写。
BOTH_BUTTON = "两张表一起建"
NO_TABLE_NEED = f"它要和「搜索指数」表放在一起，而那张表还没建：点下面的「{BOTH_BUTTON}」。"
# 第二轮复核：「可管理」的人是部署时配的，只有「群可编辑」在面板上选，所以不点名谁设的，只说是监控面板上那份名单。
BOTH_WHO = "权限按监控面板上设好的那份名单开（选了群的，群里会收到一条飞书通知）"
NO_TABLE_NEED_WHY = f"点了先建「搜索指数」表，{BOTH_WHO}，再在它旁边建这张，不另开权限、不另发通知。"
BOTH_ASK = (f"建「{manual_numbers.TABLE_NAME}」「{manual_numbers.NOTES_TABLE}」两张表？\n\n"
            f"会在飞书里新建一个多维表格「{manual_numbers.BASE_NAME}」，两张表都在里面。"
            f"{BOTH_WHO}，只开这一次；"
            f"「{manual_numbers.NOTES_TABLE}」跟着这个多维表格，不另开权限、不另发通知。已经建过的那张不会再建。")
BOTH_DONE = "两张表建好了。"
# 「搜索指数」表其实已经有了（点之前别人刚建好）：这一次只建了「项目要事」。
BOTH_DONE_INDEX_THERE = f"「{manual_numbers.NOTES_TABLE}」表建好了（「{manual_numbers.TABLE_NAME}」表之前已经有了）。"
BOTH_SHARE_FAILED = "这几处权限没开成，去飞书这个多维表格的「分享」里手动加：{failures}"
# 只成了一半（第一张建好、第二张没成）：先说第一张怎么样了（有没开成的权限照样点名），再说第二张为什么没成、怎么补。
BOTH_HALF_INDEX = f"「{manual_numbers.TABLE_NAME}」表建好了。"
BOTH_HALF_INDEX_THERE = f"「{manual_numbers.TABLE_NAME}」表已经有了。"
BOTH_HALF_NOTES = (f"「{manual_numbers.NOTES_TABLE}」表没建成：{{error}}。"
                   f"再点一次「{BOTH_BUTTON}」只补建这一张，不再开权限、不再发通知。")
NO_TABLE_WAIT = "它要和「搜索指数」表放在一起，面板这次还没读到那张表，读到才知道能不能建。过 1 分钟刷新这一页再看。"
NO_TABLE_WAIT_WHY = "读到「搜索指数」表以后才能点。"
NO_TABLE_BROKEN = "它要和「搜索指数」表放在一起，可面板记的那张表的位置读不懂（可能被人手改过），这一页先建不了：截图发 owner。"
NO_TABLE_BROKEN_WHY = "owner 修好以后才能点。"
NO_TABLE_READY = "「搜索指数」表已经有了，这张就建在它旁边。"
NO_TABLE_READY_WHY = ("点了就建，建好以后这一页就能记节点、指标、传文件。"
                      "能看「搜索指数」表的人就能看这张，不另开权限，群里不会收到通知。")
NOTES_BROKEN = "面板记的「项目要事」表的位置读不懂（可能被人手改过），这一页先用不了：截图发 owner。"
TABLE_BUTTON = "建「项目要事」表"
TABLE_AGAIN = "重新建一张"
NO_FILES_COLUMN = "表里缺「附件」列：上传的原文件没地方放。点下面的按钮补上（只加这一列，别的列不动）。"
FILES_BUTTON = "补上「附件」列"
# 读不懂的行就在这一页列出来（第几行、哪里不对、去飞书这一行），不叫人去别的面板看（12-13 夜）。
PROBLEM_ROWS = "表里有 {n} 行读不懂，这一页不显示："
NO_CODES = "面板上还没有项目。"
# 刚部署 / 重启的头几秒，面板还没读出概览（项目列表）：和「确实没有项目」分开说，同 ops.NO_PROJECTS 一个意思。
LABELS_UNREAD = "面板还没读到项目列表，过几秒刷新。"
# 页头下面那张提示卡（排期第 6 行）：{n} 个、{names} 是转义好的项目名链接（点了跳到那一块）。
UNLINKED = ("{n} 个项目还没对上写作台代号（{names}）：传上去的文件先存着，写作台不整理。"
            "在每个项目顶上那一行选好代号。")
DELETE_WARNING = "删了这一行，写手那边已经整理好的背景卡不会跟着退，要退就截图发 owner。"
DESK_OFF = ("写作台还没接上：文件照样存进表里，但不会整理成背景卡；接上以后在文件那一行点「重新交给写作台」"
            "（原文件没存进飞书的那几行才要重传）。")
# 背景卡（12-12 界面小改，排期第 10 行：原来叫「AI 整理结果」、在块最底下，现在一句话、在代号那一行下面）。
CARD = "背景卡"
DESK_UNREAD = "背景卡：这次没读到写作台，暂时看不到（传文件不受影响），过 1 分钟刷新再看。"
# 写作台回 401 / 404（12-13 加）：不是过一会儿就好的那种。页头一句 + 每个项目的卡那里一句。
DESK_DENIED = ("写作台不认运营面板的钥匙（或者还没开这个接口）：交文件、看背景卡、选代号现在都用不了，"
               "文件照样存进表里。重交没用，截图发 owner。")
CARD_DENIED = "背景卡：写作台不认运营面板的钥匙（或者还没开这个接口），看不到：截图发 owner。"
CARD_STALE_BLOCKED = "背景卡：刚提交了新资料，写作台还在同步最新状态（已拦下旧版结果），过一会儿刷新再看。"
CARD_UNCORRELATED = "本次上传未返回对应版本号，上面展示的是项目当前最新状态，暂不能确认本文件已整理完成。"
IN_BRIEF_ON = "写手写稿时已经能看到这张卡。"
IN_BRIEF_OFF = "写手写稿时还看不到这张卡：owner 看过第一批以后再打开。"
NO_DESK_PROJECT = "背景卡：写作台上这个代号还没有在写的项目，所以还没有卡。"
CARD_FULL = "看全文"
CARD_GAPS = "写作台说还缺："
CARD_UPLOAD = "去传文件"
CARD_READY = "整理好了"
CARD_BUILDING = "正在整理，一般几分钟，过一会儿刷新再看"
CARD_FAILED = "没整理成"
# 写作台没说原因、或者说了一个这里不认识的类别（`FAIL_WHY` 里没有的，比如 internal）：都是这一句（第二轮 BG-4）。
CARD_FAILED_WHY = "写作台没说原因：先别重交，截图发 owner"
CARD_NONE = "还没有：传一份方向或知识文件，写作台几分钟后整理出来"
# 以下几句 12-13 加（owner：0 信息的情况也要能处理）：卡上说清为什么没整理成、等太久了怎么办。
CARD_NONE_FILES = ("还没有：下面传过的文件没交到写作台（可能是对上代号以前传的），"
                   "在文件那一行点「重新交给写作台」")
CARD_UNAVAILABLE = "这次没读到这张卡，过 1 分钟刷新再看"
CARD_INVALID = "整理出来的卡没过检查，在下面文件那一行点「重新交给写作台」再试一次；连着两次都这样就截图发 owner"
# 攒着 / 整理中超过这么久就说「比平时久」：平常几分钟就整理完。
SLOW_MINUTES = 30
# 12-13 夜：「整理额度」看不懂，改成说次数和上限（三省六部那边 12-13 起每月最多 100 版）。
CARD_SLOW = "从 {at} 起还在整理，比平时久：可能这个月能整理的次数用完了（现在每月最多 100 版），或者整理那边停了。截图发 owner，别重传"
CARD_OPEN = "新传的一版在整理"
CARD_OPEN_SLOW = ("新传的一版从 {at} 起还在整理，比平时久：可能这个月能整理的次数用完了（现在每月最多 100 版），"
                  "或者整理那边停了，截图发 owner")
# 和主状态句同一个格式「没整理成，（原因）」：原因里自己带冒号，这里再用冒号就连成一串（第二轮复核）。
CARD_NEWER_FAILED = "最新传的第 {n} 版没整理成，{why}。写手现在用的还是第 {m} 版。"
_FAIL_RETRY = ("整理用的模型这次没调通（超时或出错），过一会儿在下面文件那一行点「重新交给写作台」；"
               "连着两次都这样就截图发 owner")
# 要 owner 动手的三类（资料太长要调上限、模型账户、写到一半被截断）末尾统一这一句（第二轮 BG-4）：修好了不用重新上传，
# 在文件那一行重新交就行（重新上传会在表里多记一行）。「在下面文件那一行」：文件在同代号另一块时 _point_to 换成指那一块。
_AFTER_FIX = "owner 说修好了以后，在下面文件那一行点「重新交给写作台」（不用重新上传）"
_FAIL_ACCOUNT = f"整理用的模型账户出了问题（余额、钥匙或没配好）：截图发 owner，别重传；{_AFTER_FIX}"
# 写作台回的失败类别（三省六部那边写进 project_context.error_class）→ 一句人话；不在这里的用 CARD_FAILED_WHY。
FAIL_WHY = {
    "budget": ("资料太长：新传的会连着之前传的一起整理，合起来超过了一版的用量上限。截图发 owner 调上限"
               f"（或者把文件删短再传）；{_AFTER_FIX}"),
    "balance": _FAIL_ACCOUNT, "auth": _FAIL_ACCOUNT, "not_configured": _FAIL_ACCOUNT,
    "timeout": _FAIL_RETRY, "vendor_error": _FAIL_RETRY, "stale": _FAIL_RETRY, "attempts": _FAIL_RETRY,
    "lost_claim": _FAIL_RETRY, "stopping": _FAIL_RETRY,
    "content_filter": "资料里有模型不肯处理的说法（两家都拒了）：看看文件里有没有敏感内容，删改以后再传",
    "invalid_json": CARD_INVALID, "invalid_card": CARD_INVALID, "bad_request": CARD_INVALID,
    # 12-13 加：整理时模型写到输出上限、卡写了一半被截断（三省六部那边不再白调第二次）。重传还是一样。
    "truncated": f"整理时模型写到一半被截断了，是系统这边的问题，不是文件的问题：截图发 owner，别重传；{_AFTER_FIX}",
    "superseded": "后面又传了一版，这一版不整理了",
}
CARD_VERSION = "第 {n} 版"
RESEND = "重新交给写作台"
UPLOAD = "上传"
# 表单（12-13 夜）：日期框前面一个看得见的字（原来只有读屏念的 aria-label）；加指标的截止日不再默认今天，空着交不上。
DAY_NODE = "哪天"
DAY_METRIC = "截止日"
DAY_FILE = "哪天定的"
KIND_DIRECTION = "方向（这一期写什么、怎么写，会上定的）"
KIND_KNOWLEDGE = "知识（产品资料、卖点、禁用词，甲方给的）"
NOTE_SHOWN = f"这句会显示在策略面板上（最多显示 {direction_notes.BRIEF_MAX} 字）"
PICK_FILE = "选文件"
NO_FILE = "还没选文件"
# D-233 U3：上传表单自己那几句（已选文件旁边的「清除」、二选一的提示、分开说的「已存表」「已送达写作台」、
# 网络断开结果未知时只给一个只读核实入口）。校验用的那几句照 ops.py 的原话（脚本先就地指出、零提交）。
CLEAR_FILE = "清除"
UPLOAD_HINT = "支持 PDF、Word（.docx）、TXT、Markdown，10 MB 以内"
UPLOAD_EXCL_TITLE = "文件和粘贴的文字只能二选一"
UPLOAD_EXCL_TO_FILE = "已经粘贴了文字：文件和粘贴的文字只能二选一。改用文件会清掉粘贴的文字，别的输入不动。"
UPLOAD_EXCL_TO_PASTE = "已经选了文件：文件和粘贴的文字只能二选一。改用粘贴的文字会清掉已选的文件，别的输入不动。"
UPLOAD_USE_FILE = "用文件"
UPLOAD_USE_PASTE = "用粘贴的文字"
UPLOAD_SAVED_ROW = "已存表"
UPLOAD_SAVED_DESK = "已送达写作台"
UPLOAD_NOT_DESK = "没送达写作台"
UPLOAD_NET_UNKNOWN = "网络断了，这次有没有写进去说不准：先别重发，先核实。"
UPLOAD_VERIFY = "刷新这一页核实"
# 改了写作台代号、同一写作台代号（改前或改后）还有别的几期，而页面上另有没存的草稿、不整页刷新时，接在回执后面。
LINK_SIBLINGS_STALE = "（同一写作台代号的其他几期，刷新页面后提示才会更新）"
NODES_PAST = "已过的 {n} 个"
NODES_NONE_AHEAD = "接下来没有要到的节点。"
FINDINGS = "策略记的发现（{n} 条）"
# 手动加指标、名字系统数不了时，框下一句（页面脚本照 AUTO_METRICS 判，见 _NAME_TEXT）。
NAME_GUESS = "系统数不了这个名字。是不是「{kind}」？"
NAME_USE = "用「{kind}」"
NAME_NONE = "系统数不了这个名字，进度要自己核。"
# 指标的目标（12-11 晚放宽，见 project_notes.parse_target）。
TARGET_HELP = "目标：写一个数、一个范围（180-200）或「180 以上」都行；写不成数的也能存，进度自己核。"
TARGET_PLACEHOLDER = "目标，比如 10、180-200"
SELF_CHECK = "自己核"
# 指标名怎么数（12-11 晚认得更宽，见 project_notes.AUTO_METRICS）：每个指标名字后面写一句。
SYSTEM_COUNTS = "系统自己数：{kind}"
NAME_HELP = ("名字写成 篇数 / 爆贴 / 大爆 / 置顶（或常见说法，比如爆文、笔记数）系统就自己数；"
             "括号里可以留原话，比如「爆贴（爆文）」。别的也能存，进度自己核。")
# AI 找节点和指标（12-11 晚加，见 ops.py 最后一节、ops_ai.py）。没配 DEEPSEEK_API_KEY 就没有这个按钮。
DRAFT_BUTTON = "AI 找节点和指标"
DRAFT_NODES = "节点（AI 草拟）"
DRAFT_METRICS = "指标（AI 草拟）"
DRAFT_SAVE = "把勾上的存进表"
DRAFT_DROP = "不要了"
DRAFT_AGAIN = "重新读一遍"
DRAFT_RETRY = "再试一次"
DRAFT_PICK = "存这一条"
DRAFT_QUOTE = "文件原话："
DRAFT_WAIT = "正在取文件、读字，再让 AI 找节点和指标…"
DRAFT_SLOW = "比平时久一些（文件长，或者 AI 忙），还在读，别关这一页。"
DRAFT_UNPICKED = "一条都没勾上：勾上要存的那几条再点。"
DRAFT_MISSING = "标红的格子要填上才能存（指标要写截止日和目标）。"
DRAFT_SAVING = "正在存…"
DRAFT_NET = "网络断了，没成，稍后再试。"
# 文件表下面那一行灰字、两个按钮的悬停提示（第二轮 O-5）：点了会怎样。「重新交给写作台」：写作台对同一份文字、最新一版
# 还在排队 / 整理中 / 已整理好时回 duplicate、不重复整理；最新一版没整理成时才开新一版重整（算一版）。
# 第二轮复核：不说「显示没整理成时才点」——BG-4 以后好几类「没整理成」卡上叫人先别点、先截图发 owner（点了写作台会
# 开新一版、照样失败）；照卡上那句话来。「AI 找节点和指标」：次数照 ops_ai 的每天上限（整个面板服务一天）。
RESEND_WHAT = "背景卡上叫你点时才点（写着先截图发 owner 的，等 owner 说修好了再点）；整理中或已整理好时再点不会重复整理"
DRAFT_WHAT = (f"读这份文件，草拟节点和指标给你改，你不点「{DRAFT_SAVE}」就不会写进表"
              f"（全团队每天最多 {ops_ai.DAILY_CAP} 次）")
# 写作台代号那一行（12-11 晚加，见 ops.py「写作台代号」）。
LINKED = "写作台：{code}"
# 12-13 夜：原来「在写的 1 个：… · 另有 7 个近 30 天没写稿」看不懂。这一行只说背景卡给谁整理；
# 没写稿的那几个挪进「换」点开以后下拉上面一行小灰字（0 个不出）。
LINKED_ACTIVE = "背景卡给写作台里的「{names}」整理"
LINKED_ACTIVE_MANY = "背景卡给写作台里的「{names}」等 {n} 个项目整理"
LINKED_INACTIVE = "这个代号下另有 {n} 个写作台项目近 30 天没写稿，传了也不整理，不用管"
# 几个面板项目对上同一个写作台代号（比如一个品牌的第一期、第二期）：背景卡是同一张，页面上说清楚。
# {others} 是转义好的另几个项目名（点了跳到那一块）。
LINKED_SHARED = ("和「{others}」对上的是同一个写作台代号，两边看到的是同一张背景卡："
                 "在哪一期下面传都一样，不用两边都传。")
# 三块以上对上同一个写作台代号（第二轮）：不说「两边」。
LINKED_SHARED_MANY = ("和「{others}」对上的是同一个写作台代号，这几期看到的是同一张背景卡："
                      "在哪一期下面传都一样，不用每一期都传。")
LINKED_IDLE = "近 30 天没写稿，交上去不会整理（要先在写作台上写一批）"
LINKED_UNLISTED = "写作台的代号表里现在没有「{code}」，传上去不会整理：点「换」选一个"
NOT_LINKED = "还没对上写作台代号：传的文件先存着，不交给写作台；对上以后在文件那一行点「重新交给写作台」。"
NOT_LINKED_UNREAD = "还没对上写作台代号；这次没读到写作台的代号表，过一会儿刷新"
SUGGEST = "建议：{code}（写作台里叫 {names}）"
SUGGEST_IDLE = "建议：{code}（近 30 天没写稿）"
USE_IT = "用这个"
LINK_IT = "对上"
CHANGE = "换"
UNLINK = "解除"
PICK = "选写作台代号"
IDLE = "近 30 天没写稿"
LINK_HELP = "代号是写作台那边的项目代号；对上一次就记住，以后传文件、看背景卡都按它。"
NOT_LINKED_RESULT = "背景卡：对上写作台代号以后才有。"
NAMES_SHOWN = 3

STATE_TEXT = {"pending": "整理中", "building": "整理中", "ready": "整理好了", "failed": "没整理成",
              "invalid": "没整理成", "retired": "旧版（已换成新一版）"}
# 每个结果位置的 id 用的英文名（中文类别也能当 id，换成英文好认）。
_KIND_ID = {pn.NODE: "node", pn.METRIC: "metric", pn.FINDING: "finding"}


# ---------- 小件 ----------


def _when_chip(days: int) -> str:
    text = _e(_when(days))
    return f"<span class='chip r'>{text}</span>" if 0 <= days <= milestones.RED_DAYS else text


def _at(text: str) -> str:
    """写作台给的时刻（ISO，带时区）→ 北京时间「12-12 10:09」；读不懂照原样（转义）。"""
    try:
        moment = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return _e(text)
    if moment.tzinfo is None:
        return _e(text)
    return _e(moment.astimezone(period_check.BEIJING).strftime("%m-%d %H:%M"))


def _out(out_id: str = "") -> str:
    """操作结果写的地方（`role=status`）。有 id 的：刷新以后脚本照 id 把那句话摆回这里（`_OPS_SCRIPT`）。"""
    attr = f" id='{_e(out_id)}'" if out_id else ""
    return f"<div class=out{attr} role=status aria-live=polite></div>"


def _row_out(rid: str) -> str:
    """一行的结果位置 id：这一行的「删」「重新交给写作台」「改」没成写在这里，成功了刷新回来也写在这里。"""
    return f"out-r-{rid}"


def _hidden(name: str, value: str) -> str:
    return f"<input type=hidden name={name} value='{_e(value)}'>"


def _submit(label: str, *, primary: bool = False) -> str:
    """表单的提交按钮。一屏只留一个填色的（每个项目块里是「上传」），别的都是浅灰。"""
    cls = "'sm primary'" if primary else "sm"
    return f"<button type=submit class={cls}>{_e(label)}</button>"


def _row_label(note: pn.Note) -> str:
    """「改」「删」是哪一行：日期 + 事项 / 名称 / 一句话说明（没有就文件名），截到 16 个字。读屏念按钮、点「删」时浏览器
    问的那一下都带上，一张表几十个同名按钮也分得清。"""
    text = note.text or (note.files[0].name if note.files else "")
    return f"{note.day.isoformat()} {_clip(text)}".strip()


def _delete(rid: str, warn: str = "", *, done: str = "", label: str = "") -> str:
    """行上的「删」：红字、不填色（悬停才有浅红底），点了先确认。没成写在这一行（`data-out`）；删掉了这一行就没了，
    刷新回来那句话写在这一小节的结果位置（`data-done`）。`label`（`_row_label`）= 删的是哪一行：读屏念「删：…」，
    确认那一下也说；看得见的字还是「删」。"""
    ask = (f"删掉这一行（{label}）？" if label else "删掉这一行？") + (f"\n\n{warn}" if warn else "")
    done_attr = f" data-done='{_e(done)}'" if done else ""
    name_attr = f" aria-label='{_e('删：' + label)}'" if label else ""
    return (f"<button type=button class='sm danger-ink' data-ops-delete='{_e(rid)}'{name_attr} "
            f"data-confirm='{_e(ask)}' data-out='{_e(_row_out(rid))}'{done_attr}>删</button>")


def _edit(note: pn.Note, inner: str, *, after: str = "") -> str:
    """「改」：点开是一张小表单；存好了刷新回来，那句话写在这一行的结果位置（折叠会收起，写在外面看得见）。
    `after` 摆在表单最后（指标名称框下面那一句）。读屏念「改：日期 事项」（`_row_label`），看得见的字还是「改」。"""
    return (f"<details><summary aria-label='{_e('改：' + _row_label(note))}'>改</summary>"
            f"<form class=row data-ops=edit data-done='{_e(_row_out(note.record_id))}'>"
            f"{_hidden('record_id', note.record_id)}{inner}{_submit('存')}{_out()}{after}</form></details>")


def _day_input(value: str, label: str = DAY_NODE) -> str:
    """日期框，前面一个看得见的字（「哪天」「截止日」「哪天定的」；12-13 夜，原来只有读屏念的 aria-label）。
    `value` 空 = 不给默认值（加指标的截止日：空着交，浏览器先拦住）。"""
    return f"<label class=lbl>{_e(label)} <input type=date name=day value='{_e(value)}' required></label>"


def _text_input(name: str, value: str, placeholder: str, limit: int, *, required: bool = True,
                extra: str = "") -> str:
    """`extra` 是写死的属性（比如指标名称框的 `data-metric-name`），不来自表里。"""
    need = " required" if required else ""
    more = f" {extra}" if extra else ""
    return (f"<input type=text name={name} value='{_e(value)}' maxlength={limit}{need} "
            f"placeholder='{_e(placeholder)}' aria-label='{_e(placeholder)}'{more}>")


def _metric_name(value: str) -> str:
    """指标名称框：失焦时页面脚本看系统数不数得了这个名字，数不了就在框下提示（_NAME_TEXT）。"""
    return _text_input("text", value, "指标名称", ops.MAX_TEXT, extra="data-metric-name")


def _name_hint() -> str:
    """指标名称框下面那一句的位置（脚本往里写；空着不占地方）。"""
    return "<p class='mn-line name-hint' data-name-hint hidden></p>"


def _field_err(name: str) -> str:
    """上传表单里某个字段就地报错的位置（脚本往里写；空着不占地方）。D-233 U3。"""
    return f"<p class='mn-line field-err' data-err={name} hidden></p>"


# D-233 U3：上传表单自己那几条样式。跟着 /ops 这一页走（样式表是几个页面共用的，不往里加）。
_OPS_STYLE = (
    ".upload-foot{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px;margin:8px 0 0}"
    ".upload-foot button.primary{min-width:88px;box-shadow:none;background-image:none;filter:none}"
    ".upload-foot .upload-hint{margin:0}"
    ".upload-foot button[hidden]{display:none}"
    ".field-err{margin:4px 0 0;color:var(--danger-deep)}"
    ".field-err[hidden]{display:none}"
    # 上传回执（已存表 / 已送达写作台）另起一行；没送达写作台那一段用警示色加粗，免得漏点「重新交给写作台」。
    ".ops-receipt{display:block;margin-top:4px}"
    ".ops-receipt [data-state=fail]{color:var(--warning-deep);font-weight:600}"
    ".ops-slow{color:var(--t3)}"
)


def _table(head: tuple, rows: list, cls: str = "") -> str:
    """一张记录表。`cls` 是手机上怎么排的那一类（ops-nodes / ops-metrics / ops-files / ops-finds，样式见 panel_view
    `.addbox table.ops-rows`：手机上一行拆成两三行，不用横滑）。"""
    if not rows:
        return ""
    th = "".join(f"<th>{_e(h)}</th>" for h in head)
    kind = f"'dl ops-rows {cls}'" if cls else "dl"
    return (f"<div class=tablewrap><table class={kind}><thead><tr>{th}</tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table></div>")


def _add_id(code: str, kind: str) -> str:
    return f"out-{code}-{_KIND_ID.get(kind, 'x')}"


def _add_form(code: str, kind: str, day: str, fields: str, label: str, *, after: str = "") -> str:
    """「加节点」「加指标」「加发现」那几张表单。`day` 是日期框（带字，_day_input）；`after` 摆在结果位置后面
    （指标名称框下面那一句）。"""
    return (f"<form class=row data-ops=add>{_hidden('code', code)}{_hidden('kind', kind)}"
            f"{day}{fields}{_submit(label)}{_out(_add_id(code, kind))}{after}</form>")


# ---------- 一个项目的几小节 ----------


_NODE_HEAD = ("日期", "事项", "还剩几天", "")


def _nodes_rows(code: str, notes, today) -> str:
    """节点：主表只放还没过的（按日期）；已经过了的折在表尾「已过的 N 个」里（12-13 夜，原来混在一张表里）。"""
    ahead, past = [], []
    for note in sorted(pn.of(notes, code, (pn.NODE,)), key=lambda n: (n.day, n.row)):
        days = (note.day - today).days
        edit = _edit(note, _day_input(note.day.isoformat())
                     + _text_input("text", note.text, "事项", ops.MAX_TEXT))
        (past if days < 0 else ahead).append(
            f"<tr data-ops-row=node data-ops-record='{_e(note.record_id)}' "
            f"data-ops-day='{_e(note.day.isoformat())}' data-ops-text='{_e(note.text)}'>"
            f"<td data-label=日期>{_e(note.day.isoformat())}</td>"
            f"<td data-label=事项>{_e(note.text)}</td>"
            f"<td data-label=还剩几天>{_when_chip(days)}</td>"
            f"<td>{edit}{_delete(note.record_id, done=_add_id(code, pn.NODE), label=_row_label(note))}"
            f"{_out(_row_out(note.record_id))}</td></tr>")
    if ahead:
        body = _table(_NODE_HEAD, ahead, "ops-nodes")
    else:
        body = _line(NODES_NONE_AHEAD if past else "还没有节点。")
    if past:
        body += (f"<details class=ops-past><summary>{_e(NODES_PAST.format(n=len(past)))}</summary>"
                 f"{_table(_NODE_HEAD, past, 'ops-nodes')}</details>")
    return body


def _nodes(code: str, notes, today) -> str:
    body = f"<div data-ops-rows=node>{_nodes_rows(code, notes, today)}</div>"
    add = _add_form(code, pn.NODE, _day_input(today.isoformat(), DAY_NODE),
                    _text_input("text", "", "事项", ops.MAX_TEXT), "加节点")
    return f"<div class=share><p class=addbox-t>节点</p>{body}{add}</div>"


def _counted(note: pn.Note) -> str:
    """名字后面那一句：系统自己数哪一种，还是自己核。目标读不出数（「进入搜索前三」）的没有线，名字认得也是自己核
    （和策略页 milestones 一样）。"""
    kind = pn.auto_metric(note.text) if note.target is not None else ""
    return SYSTEM_COUNTS.format(kind=kind) if kind else SELF_CHECK


def _metrics_rows(code: str, notes, today) -> str:
    rows = []
    for note in sorted(pn.of(notes, code, (pn.METRIC,)), key=lambda n: (n.day, n.row)):
        target = note.target_text or _target(note.target)
        edit = _edit(note, _day_input(note.day.isoformat(), DAY_METRIC)
                     + _metric_name(note.text)
                     + _text_input("target", target, TARGET_PLACEHOLDER, ops.MAX_TARGET), after=_name_hint())
        rows.append(f"<tr data-ops-row=metric data-ops-record='{_e(note.record_id)}' "
                    f"data-ops-day='{_e(note.day.isoformat())}' data-ops-text='{_e(note.text)}' "
                    f"data-ops-target='{_e(target)}'>"
                    f"<td data-label=名称>{_e(note.text)} <span class=muted>· {_e(_counted(note))}</span></td>"
                    f"<td data-label=目标>{_e(target)}</td>"
                    f"<td data-label=截止日>{_e(note.day.isoformat())}</td>"
                    f"<td>{edit}{_delete(note.record_id, done=_add_id(code, pn.METRIC), label=_row_label(note))}"
                    f"{_out(_row_out(note.record_id))}</td></tr>")
    return _table(("名称", "目标", "截止日", ""), rows, "ops-metrics") or _line("还没有指标。")


def _metrics(code: str, notes, today) -> str:
    body = f"<div data-ops-rows=metric>{_metrics_rows(code, notes, today)}</div>"
    # 截止日不给默认值（12-13 夜）：原来默认今天，不改就存，策略面板「14 天内要到的」和复制汇报都跟着错。
    add = _add_form(code, pn.METRIC, _day_input("", DAY_METRIC),
                    _metric_name("") + _text_input("target", "", TARGET_PLACEHOLDER, ops.MAX_TARGET), "加指标",
                    after=_name_hint())
    return (f"<div class=share><p class=addbox-t>指标</p>{body}{add}"
            f"{_line(_e(NAME_HELP), 'mn-line muted')}{_line(_e(TARGET_HELP), 'mn-line muted')}</div>")


def _target(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value)


# ---------- 写作台代号那一行 ----------


def _names(projects) -> str:
    """写作台项目名：最多摆 3 个，多的写「等 N 个」（N 是一共几个）。转义好的。"""
    names = "、".join(_e(name) for name in projects[:NAMES_SHOWN])
    return names + (f"等 {len(projects)} 个" if len(projects) > NAMES_SHOWN else "")


def _option(entry: "ops_desk.DeskCode", selected: str) -> str:
    """下拉里的一项：「DEMO · 名甲、名乙」，近 30 天没写稿的「DEMO2 · 近 30 天没写稿」。"""
    text = f"{_e(entry.code)} · " + (_names(entry.projects) if entry.projects else _e(IDLE))
    chosen = " selected" if entry.code == selected else ""
    return f"<option value='{_e(entry.code)}'{chosen}>{text}</option>"


def _say_id(code: str) -> str:
    """项目块顶上（代号那一行上面）的结果位置：对上 / 换 / 解除以后那一行整个换了样子，回来的话写在这里。"""
    return f"say-{code}"


def _picker(code: str, desk_codes: list, selected: str = "") -> str:
    """下拉选写作台代号 +「对上」（POST /api/ops/desk_code）。没选不让交（required，第一项是空的）。"""
    options = "".join(_option(entry, selected) for entry in desk_codes)
    return (f"<form class=row data-ops=desk_code data-done='{_e(_say_id(code))}'>{_hidden('code', code)}"
            f"<select name=desk_code required aria-label='{_e(PICK)}'><option value=''>{_e(PICK)}</option>"
            f"{options}</select>{_submit(LINK_IT)}{_out()}</form>")


def _set_form(code: str, desk_code: str, label: str) -> str:
    """一个按钮直接把这个面板代号对上 `desk_code`（「用这个」）或解除（`desk_code` 空，「解除」）。浅灰按钮。"""
    return (f"<form class=row data-ops=desk_code data-done='{_e(_say_id(code))}'>{_hidden('code', code)}"
            f"{_hidden('desk_code', desk_code)}{_submit(label)}{_out()}</form>")


def _linked_line(link: "ops.Link", listed: Optional[dict]) -> str:
    text = _e(LINKED.format(code=link.desk_code))
    if listed is None:
        return text
    entry = listed.get(link.desk_code)
    if entry is None:
        return f"{text} · {_e(LINKED_UNLISTED.format(code=link.desk_code))}"
    if not entry.projects:
        return f"{text} · {_e(LINKED_IDLE)}"
    # 几句固定的话里没有要转义的字：填进去的项目名先转义好。最多摆 3 个，多的写「等 N 个项目」。
    shown = "、".join(_e(name) for name in entry.projects[:NAMES_SHOWN])
    more = len(entry.projects) > NAMES_SHOWN
    return f"{text} · " + (LINKED_ACTIVE_MANY.format(names=shown, n=len(entry.projects)) if more
                           else LINKED_ACTIVE.format(names=shown))


def _inactive_line(link: "ops.Link", listed: Optional[dict]) -> str:
    """「换」点开以后下拉上面那一行小灰字：这个代号下另有几个写作台项目近 30 天没写稿（0 个、代号下一个在写的都
    没有、代号表没读到都不出：那时代号那一行自己说）。"""
    entry = (listed or {}).get(link.desk_code)
    if entry is None or not entry.projects or not entry.inactive:
        return ""
    return _line(_e(LINKED_INACTIVE.format(n=entry.inactive)), "mn-line muted")


def _link_block(code: str, names: list, link: "ops.Link", desk_codes: Optional[list], *, help_line: bool) -> str:
    """这个项目对上的写作台代号那一行（写作台接上了才有）。对上了：写作台那边在写哪几个项目 + 「换」（人对上的还能
    「解除」）；没对上：一句会被拒、像的那个建议 +「用这个」、下拉 +「对上」。代号表这次没读到：只说一句，不给选。"""
    listed = None if desk_codes is None else {entry.code: entry for entry in desk_codes}
    if link.desk_code:
        line = _line(_linked_line(link, listed))
        if listed is None:
            return line
        unlink = _set_form(code, "", UNLINK) if link.explicit else ""
        return (f"{line}<details><summary>{_e(CHANGE)}</summary>{_inactive_line(link, listed)}"
                f"{_picker(code, desk_codes, link.desk_code)}{unlink}</details>")
    if listed is None:
        return _line(_e(NOT_LINKED_UNREAD))
    parts = [_line(_e(NOT_LINKED))]
    best = ops.suggest_desk_code(code, names, desk_codes)
    if best is not None:
        said = (SUGGEST.format(code=_e(best.code), names=_names(best.projects)) if best.projects
                else SUGGEST_IDLE.format(code=_e(best.code)))
        parts.append(_line(said) + _set_form(code, best.code, USE_IT))
    parts.append(_picker(code, desk_codes))
    if help_line:
        parts.append(_line(_e(LINK_HELP), "mn-line muted"))
    return "".join(parts)


def _file_links(note: pn.Note) -> str:
    if not note.files:
        return "<span class=muted>没存原文件</span>"
    return "<br>".join(f"<a href='/ops/file?record={_e(note.record_id)}&amp;i={i}' target=_blank "
                       f"rel=noopener>{_e(att.name or '原文件')}</a>" for i, att in enumerate(note.files))


def _draft_button(note: pn.Note) -> str:
    """「AI 找节点和指标」：读这一行第一个原文件（POST /api/ops/draft `{record, i}`），草稿摆在这一小节的表下面。"""
    return (f"<button type=button class=sm data-ops-draft='{_e(note.record_id)}' data-i=0 "
            f"title='{_e(DRAFT_WHAT)}'>{_e(DRAFT_BUTTON)}</button>")


def _up_id(code: str) -> str:
    """上传那张表单的结果位置：传完、文件那一行删了、刷新回来，那句话都写在这里（就在「上传」按钮下面）。"""
    return f"out-{code}-up"


def _files_rows(code: str, notes, today, *, ai_on: bool = False, desk_on: bool = False) -> str:
    rows = []
    found = sorted(pn.of(notes, code, ops.FILE_KINDS), key=lambda n: (n.day, n.row), reverse=True)
    for note in found:
        shown = "" if note.files and note.text == note.files[0].name else note.text
        edit = _edit(note, _day_input(note.day.isoformat(), DAY_FILE)
                     + _text_input("text", shown, "一句话说明", ops.MAX_NOTE, required=note.kind == pn.DIRECTION))
        # 写作台没接上时没有背景卡，悬停提示也不说背景卡（点了服务端回「写作台还没接上」）。
        title = f" title='{_e(RESEND_WHAT)}'" if desk_on else ""
        resend = (f"<button type=button class=sm data-ops-resend='{_e(note.record_id)}' "
                  f"data-out='{_e(_row_out(note.record_id))}'{title}>{_e(RESEND)}</button>" if note.files else "")
        draft = _draft_button(note) if ai_on and note.files else ""
        rows.append(f"<tr data-ops-row=files data-ops-record='{_e(note.record_id)}' "
                    f"data-ops-day='{_e(note.day.isoformat())}' data-ops-kind='{_e(note.kind)}' "
                    f"data-ops-text='{_e(shown)}'>"
                    f"<td data-label=日期>{_e(note.day.isoformat())}</td>"
                    f"<td data-label=类别>{_e(note.kind)}</td>"
                    f"<td data-label=一句话说明>{_e(shown)}</td>"
                    f"<td data-label=文件>{_file_links(note)}</td><td>{edit}{draft}{resend}"
                    f"{_delete(note.record_id, DELETE_WARNING, done=_up_id(code), label=_row_label(note))}"
                    f"{_out(_row_out(note.record_id))}</td></tr>")
    body = _table(("日期", "类别", "一句话说明", "文件", ""), rows, "ops-files") or _line("还没有传过文件。")
    said = ((f"「{RESEND}」：{RESEND_WHAT}。" if desk_on else "")
            + (f"「{DRAFT_BUTTON}」：{DRAFT_WHAT}。" if ai_on else "")) if any(n.files for n in found) else ""
    if said:
        body += _line(_e(said), "mn-line muted")
    return body


def _files(code: str, notes, today, *, desk_on: bool, ai_on: bool = False) -> str:
    parts = ["<div class=share><p class=addbox-t>方向和知识文件</p>"]
    if not desk_on:
        parts.append(_note(_e(DESK_OFF), icon="alert-circle"))
    parts.append(f"<div data-ops-rows=files>{_files_rows(code, notes, today, ai_on=ai_on, desk_on=desk_on)}</div>")
    if ai_on:
        # AI 草稿摆在这里（页面脚本按 #opsDraftTpl 填）：离点的那一行近，草稿没存之前不进上面任何一张表。
        # 草稿存好了刷新回来，那句话写在紧跟着的结果位置（草稿那时已经没了）。
        parts.append(f"<div data-draft-slot></div>{_out(f'out-{code}-draft')}")
    parts.append(
        f"<form data-ops=upload id='up-{_e(code)}'>{_hidden('code', code)}"
        "<p class=mn-line>上传一份：</p>"
        f"<div class=ops-kind><label><input type=radio name=kind value='{pn.DIRECTION}' checked> {_e(KIND_DIRECTION)}</label>"
        f"<label><input type=radio name=kind value='{pn.KNOWLEDGE}'> {_e(KIND_KNOWLEDGE)}</label></div>"
        f"<div class=row>{_day_input(today.isoformat(), DAY_FILE)}"
        f"{_text_input('note', '', '一句话说明（方向必填，100 字以内）', ops.MAX_NOTE, required=False)}</div>"
        f"{_field_err('day')}{_field_err('note')}"
        f"{_line(_e(NOTE_SHOWN), 'mn-line muted')}"
        # 「选文件」（12-13 夜）：原来是浏览器自带的那个灰框。换成和别的一样的灰按钮，真的文件框 hidden、
        # 按钮点了由页面脚本点它；选了以后把文件名写在旁边。交的时候还是照 input[type=file] 取。
        # D-233 U3：选了文件旁边多一个「清除」（只清文件，别的输入不动）。
        f"<div class=row><button type=button class=sm data-pick-file>{_e(PICK_FILE)}</button>"
        f"<input type=file name=file hidden accept='{','.join(ops.EXTENSIONS)}' aria-label=文件>"
        f"<span class=muted data-file-name>{_e(NO_FILE)}</span>"
        f"<button type=button class=sm data-clear-file hidden>{_e(CLEAR_FILE)}</button></div>"
        f"{_field_err('file')}"
        f"<textarea name=paste rows=4 maxlength={ops.MAX_PASTE_CHARS} "
        "placeholder='或者把文字直接粘贴在这里（和上面的文件二选一）' aria-label=粘贴的文字></textarea>"
        f"{_field_err('paste')}"
        # D-233 U3：左边一个平面主按钮（至少 88px），右边写清支持哪几种格式、多大以内；窄屏换行。
        f"<div class=upload-foot>{_submit(UPLOAD, primary=True)}"
        f"<span class='mn-line muted upload-hint'>{_e(UPLOAD_HINT)}</span></div>"
        f"{_out(_up_id(code))}</form></div>")
    return "".join(parts)


# ---------- 背景卡（写作台整理出来的，排期第 10 行挪到代号那一行下面）----------


def _version(version) -> str:
    return CARD_VERSION.format(n=version) if version is not None else ""


def _slow_since(at: str, now_ms: Optional[int]) -> str:
    """攒着 / 整理中的那一版进来超过 SLOW_MINUTES 了：回北京时间「12-12 10:09」（转义好的）；没超、读不懂、没给现在
    的时刻回空串。"""
    if not at or now_ms is None:
        return ""
    try:
        moment = datetime.fromisoformat(at)
    except (TypeError, ValueError):
        return ""
    if moment.tzinfo is None or now_ms / 1000 - moment.timestamp() < SLOW_MINUTES * 60:
        return ""
    return _at(at)


def _why(error_class: str) -> str:
    return FAIL_WHY.get(error_class) or CARD_FAILED_WHY


def _point_to(text_html: str, files_at: str) -> str:
    """文件不在这一块、在对上同一个写作台代号的另一块里（`files_at` 是转义好的那一块的名字，只有一块：几块都传过的
    只指第一块，见 `_project`）：句子里「在下面文件那一行」改成「在「X」那一块的文件那一行」，「下面传过的文件」改成
    「「X」那一块传过的文件」（12-13 夜）。"""
    if not files_at:
        return text_html
    return (text_html.replace("在下面文件那一行", f"在「{files_at}」那一块的文件那一行")
            .replace("下面传过的文件", f"「{files_at}」那一块传过的文件")
            .replace("，在文件那一行点", "，在那一块的文件那一行点"))


def _card_state(card: "ops_desk.Card", *, now_ms: Optional[int] = None, has_files: bool = False,
                files_at: str = "") -> str:
    """一张背景卡的状态，一句话（转义好的）：整理好了（第 3 版，12-12 10:09）/ 正在整理… / 没整理成…

    12-13 加：没整理成的按写作台回的失败类别说为什么、下一步做什么；攒着 / 整理中超过 30 分钟说比平时久、截图发 owner；
    整理好的后面又传了一版在整理的，括号里带一句；一版都没有、下面却有传过的文件，叫人点「重新交给写作台」。
    12-13 夜：文件只在同一个写作台代号的另一块里（`files_at`），叫人去那一块点（`_point_to`）。"""
    return _point_to(_state_text(card, now_ms=now_ms, has_files=has_files), files_at)


def _state_text(card: "ops_desk.Card", *, now_ms: Optional[int], has_files: bool) -> str:
    if card.status == "ready":
        bits = [b for b in (_e(_version(card.version)), _at(card.at) if card.at else "") if b]
        if card.open:
            slow = _slow_since(card.open_at, now_ms)
            bits.append(CARD_OPEN_SLOW.format(at=slow) if slow else _e(CARD_OPEN))
        return _e(CARD_READY) + (f"（{'，'.join(bits)}）" if bits else "")
    if card.status in ("pending", "building"):
        slow = _slow_since(card.open_at, now_ms)
        return CARD_SLOW.format(at=slow) if slow else _e(CARD_BUILDING)
    if card.status in ("failed", "invalid"):
        # 写作台说了还缺什么、没说类别的，下一行就是原因；别的按类别告诉人下一步（invalid = 整理出来的卡读不出来）。
        if card.gaps and not card.error_class:
            return _e(CARD_FAILED)
        return _e(f"{CARD_FAILED}，{CARD_INVALID if card.status == 'invalid' else _why(card.error_class)}")
    if card.status == "unavailable":
        return _e(CARD_UNAVAILABLE)
    if card.status == "retired":
        return _e(STATE_TEXT["retired"])
    return _e(CARD_NONE_FILES if has_files else CARD_NONE)


def _history(project: "ops_desk.DeskProject") -> str:
    if not project.history:
        return ""
    items = []
    for version, status, at in project.history:
        bits = [_version(version), STATE_TEXT.get(status, status)]
        text = " ".join(_e(b) for b in bits if b)
        items.append(text + (f" · {_at(at)}" if at else ""))
    return f"<p class='mn-line muted'>最近几版：{'；'.join(items)}</p>"


def _card_line(code: str, project: "ops_desk.DeskProject", *, now_ms: Optional[int] = None,
               has_files: bool = False, files_at: str = "") -> str:
    """一个写作台项目的背景卡：「背景卡 · 名字：整理好了（第 3 版，12-12 10:09）」+ 折起来的全文（最近几版在全文底下）；
    写作台说还缺的资料紧跟着一行，后面一个「去传文件」跳到这个项目的上传表单。`files_at` 见 `_point_to`。"""
    card = project.card
    history = _history(project)
    more = ""
    if card.show:
        more = (f"<details><summary>{_e(CARD_FULL)}</summary>"
                f"<div class=out>{_e(card.show)}</div>{history}</details>")
    elif history:
        more = history
    line = (f"<div class=mn-line>{_e(CARD)} · <b>{_e(project.name or '（没有名字）')}</b>："
            f"{_card_state(card, now_ms=now_ms, has_files=has_files, files_at=files_at)}{more}</div>")
    newer = card.newer_failed
    if card.status == "ready" and newer and newer[1] != "superseded":
        # 整理好的卡后面又有一版没整理成（12-13 加）：写手用的还是整理好的那版，运营要知道新传的没进去。
        said = CARD_NEWER_FAILED.format(n="?" if newer[0] is None else newer[0], why=_why(newer[1]),
                                        m="?" if card.version is None else card.version)
        line += f"<p class=mn-line>{_point_to(_e(said), files_at)}</p>"
    if card.gaps:                                   # 写作台整理时说还缺的资料: 运营照着补(Codex 复审 12-11)
        line += (f"<p class='mn-line'>{_e(CARD_GAPS)}{'；'.join(_e(g) for g in card.gaps)}"
                 f" · <a href='#up-{_e(code)}'>{_e(CARD_UPLOAD)}</a></p>")
    return line


def _card(code: str, status: Optional["ops_desk.DeskStatus"], *, linked: bool, now_ms: Optional[int] = None,
          has_files: bool = False, files_at: str = "", uncorrelated_upload: bool = False) -> str:
    """代号那一行下面的背景卡（写作台接上了才有）：没对上、没读到写作台（写作台不认钥匙的单说）、写作台上没在写的
    项目各说一句；有卡的每个写作台项目一句状态，最后一句写手写稿时能不能看到。"""
    if not linked:
        return _line(_e(NOT_LINKED_RESULT))
    if status is None or not status.ok:
        if status is not None and getattr(status, "stale", False):
            return _line(_e(CARD_STALE_BLOCKED))
        denied = status is not None and status.http in ops_desk.DENIED_HTTP
        return _line(_e(CARD_DENIED if denied else DESK_UNREAD))
    if not status.projects:
        return _line(_e(NO_DESK_PROJECT))
    lines = "".join(_card_line(code, project, now_ms=now_ms, has_files=has_files, files_at=files_at)
                    for project in status.projects)
    tail = _line(_e(IN_BRIEF_ON if status.in_brief else IN_BRIEF_OFF))
    if uncorrelated_upload and any(p.card.status == "ready" and not p.card.open for p in status.projects):
        tail += _line(_e(CARD_UNCORRELATED), "mn-line muted")
    return lines + tail


def _findings_rows(code: str, notes) -> tuple[str, int]:
    rows = []
    found = sorted(pn.of(notes, code, (pn.FINDING,)), key=lambda n: (n.day, n.row), reverse=True)
    for note in found:
        link = ""
        if note.link:
            href = milestones.safe_link(note.link)
            link = (f"<a href='{_e(href)}' target=_blank rel='noopener noreferrer'>{_e('链接')}</a>"
                    if href else _e(note.link))
        rows.append(f"<tr data-ops-row=finding data-ops-record='{_e(note.record_id)}' "
                    f"data-ops-day='{_e(note.day.isoformat())}' data-ops-text='{_e(note.text)}'>"
                    f"<td data-label=日期>{_e(note.day.isoformat())}</td>"
                    f"<td data-label=内容>{_e(note.text)}</td>"
                    f"<td data-label=链接>{link}</td>"
                    f"<td>{_delete(note.record_id, done=_add_id(code, pn.FINDING), label=_row_label(note))}"
                    f"{_out(_row_out(note.record_id))}</td></tr>")
    return (_table(("日期", "内容", "链接", ""), rows, "ops-finds") or _line("还没有发现。")), len(rows)


def _findings(code: str, notes, today) -> str:
    rows_body, count = _findings_rows(code, notes)
    body = f"<div data-ops-rows=finding>{rows_body}</div>"
    add = _add_form(code, pn.FINDING, _day_input(today.isoformat(), DAY_NODE),
                    _text_input("text", "", "发现", ops.MAX_TEXT)
                    + _text_input("link", "", "链接（可不填）", ops.MAX_LINK, required=False), "加发现")
    # 12-13 夜：原来叫「发现（策略的）」、警告黄底；这一块不是要处理的问题，换成白底发丝线（`.fold.plain`）。
    return ("<details class='fold plain'><summary>"
            f"{_icon('pin')}<span class=fold-t>{_e(FINDINGS.format(n=count))}</span>"
            "<span class=fold-hint><span class=fold-open>点开看</span><span class=fold-close>收起</span></span>"
            f"</summary>{body}{add}</details>")


def _same_name(a: str, b: str) -> bool:
    """两个名字只差大小写、空格（全角半角也不算）。"""
    def plain(text: str) -> str:
        return "".join(period_check._nfkc(text).split()).casefold()
    return plain(a) == plain(b)


def _block_links(codes: list) -> str:
    """几个面板项目名，转义好、点了跳到那一块，顿号隔开。"""
    return "、".join(f"<a href='#p-{_e(code)}'>{_e(code)}</a>" for code in codes)


def _has_files(notes, code: str) -> bool:
    return any(note.files for note in pn.of(notes, code, ops.FILE_KINDS))


def rows_html(code: str, section: str, notes, today, *, ai_on: bool = False, desk_on: bool = False) -> str:
    """单个项目某一小节（node / metric / files / finding）的已存表格 HTML（局部刷新与整页渲染共用）。"""
    if section == "node":
        return _nodes_rows(code, notes, today)
    if section == "metric":
        return _metrics_rows(code, notes, today)
    if section == "files":
        return _files_rows(code, notes, today, ai_on=ai_on, desk_on=desk_on)
    if section == "finding":
        return _findings_rows(code, notes)[0]
    return ""


def link_state(link: "ops.Link", desk_codes: Optional[list]) -> str:
    """写作台代号对上的四种现状，和页头提示卡 `unlinked()` 同一套算法：unread = 这次没读到写作台的代号表；
    none = 还没对上；unlisted = 对上的代号写作台的代号表里没有（传上去不会整理）；ok = 对上了、代号表里有。"""
    if desk_codes is None:
        return "unread"
    if not link.desk_code:
        return "none"
    return "ok" if link.desk_code in {entry.code for entry in desk_codes} else "unlisted"


def _state_marker(link: "ops.Link", status: Optional["ops_desk.DeskStatus"], desk_codes: Optional[list]) -> str:
    """项目顶上那一块里的结构化状态（D-233 U2）：日程面板和状态表只读这几个 data 属性，不再去猜 `.mn-line` 里的文案。

    `data-ops-linked` = 这个面板代号对没对上写作台代号；`data-card-status` = 背景卡现状
    （ready 整理好了 / building 正在整理 / failed 没整理成 / none 还没有卡 / unread 这次没读到 / unlinked 没对上代号）；
    `data-card-version` = 写手现在能用的那一版（整理好的卡里最大的版本号，没有就空）；
    `data-ops-link` = `link_state()` 那四种（侧栏「!」读它，和页头提示卡同一个口径）。"""
    linked = bool(link.desk_code)
    state, version = "unlinked", ""
    if linked:
        if status is None or not status.ok:
            state = "unread"
        elif status.projects:
            ready = [p.card.version for p in status.projects if p.card.status == "ready" and p.card.version is not None]
            if ready:
                state, version = "ready", str(max(ready))
            elif any(p.card.status in ("pending", "building") for p in status.projects):
                state = "building"
            elif any(p.card.status in ("failed", "invalid") for p in status.projects):
                state = "failed"
            else:
                state = "none"
        else:
            state = "none"
    return (f"<span class=ops-state data-ops-state data-ops-linked='{1 if linked else 0}' "
            f"data-card-status='{state}' data-card-version='{_e(version)}' "
            f"data-ops-link='{link_state(link, desk_codes)}' hidden></span>")


def project_head_html(code: str, labels: list, notes, *, link: Optional["ops.Link"] = None,
                      desk_codes: Optional[list] = None, status: Optional["ops_desk.DeskStatus"] = None,
                      help_line: bool = False, now_ms: Optional[int] = None,
                      uncorrelated_upload: bool = False, siblings: tuple = ()) -> str:
    """单个项目顶上的写作台代号 + 背景卡那一块 HTML（不含 #say-<code> 和下面的节点表单）。"""
    link = link if link is not None else ops.link_of(code, {})
    top = _link_block(code, labels, link, desk_codes, help_line=help_line)
    has_files = _has_files(notes, code)
    files_at = "" if has_files else _block_links([c for c in siblings if _has_files(notes, c)][:1])
    card = _card(code, status, linked=bool(link.desk_code), now_ms=now_ms, has_files=has_files or bool(files_at),
                 files_at=files_at, uncorrelated_upload=uncorrelated_upload)
    if link.desk_code and siblings:
        shared = LINKED_SHARED if len(siblings) == 1 else LINKED_SHARED_MANY
        card += _line(shared.format(others=_block_links(list(siblings))))
    return _state_marker(link, status, desk_codes) + top + card


def _project(code: str, labels: list, notes, today, desk_on: bool,
             status: Optional["ops_desk.DeskStatus"], link: Optional["ops.Link"] = None,
             desk_codes: Optional[list] = None, *, help_line: bool = False, ai_on: bool = False,
             now_ms: Optional[int] = None, siblings: tuple = ()) -> str:
    """一个项目那一块。`siblings` = 对上同一个写作台代号的另几个面板项目（12-13 夜）：背景卡下面说一句两边（三块以上
    说「这几期」）是同一张卡；这一块没传过文件、那几块传过的，背景卡上叫人去第一个传过文件的那一块的文件那一行点
    「重新交给写作台」（同一个写作台代号，在哪一块点都一样；点名几块反而说不清在哪点）。"""
    names = "、".join(labels)
    # 标题下面那行小字是面板上的项目名；和标题只差大小写、空格时不再写一遍（12-13 夜）。
    sub = "" if labels and all(_same_name(label, code) for label in labels) else f"<p class=sub>{_e(names)}</p>"
    head = (project_head_html(code, labels, notes, link=link, desk_codes=desk_codes,
                              status=status, help_line=help_line, now_ms=now_ms, siblings=siblings)
            if desk_on else "")
    versions = ops_desk.status_versions(status) if desk_on else {}
    ver_attr = f" data-desk-versions='{_e(json.dumps(versions, ensure_ascii=False))}'" if versions else ""
    return (f"<h2 id='p-{_e(code)}'>{_e(code)}</h2>{sub}"
            f"<div class=addbox data-code='{_e(code)}'{ver_attr}>{_out(_say_id(code))}{head}"
            f"{_nodes(code, notes, today)}{_metrics(code, notes, today)}"
            f"{_files(code, notes, today, desk_on=desk_on, ai_on=ai_on)}"
            f"{_findings(code, notes, today)}</div>")


# ---------- AI 草稿的样子（页面脚本照着填）----------


def _draft_table(head: tuple) -> str:
    th = "".join(f"<th>{_e(h)}</th>" for h in head)
    return f"<div class=tablewrap><table class=dl><thead><tr>{th}</tr></thead><tbody></tbody></table></div>"


def _draft_cell(name: str, label: str, limit: int, *, quote: bool = False) -> str:
    extra = (f"<span class=muted data-quote></span><span class=ops-draft-err data-draft-err></span>"
             if quote else "")
    return (f"<td><input type=text name={name} maxlength={limit} aria-label='{_e(label)}'>{extra}</td>")


def _draft_day(label: str) -> str:
    return f"<td><input type=date name=day aria-label='{_e(label)}'></td>"


def _draft_pick() -> str:
    return f"<td><input type=checkbox checked aria-label='{_e(DRAFT_PICK)}'></td>"


def draft_templates() -> str:
    """AI 草稿那一块的样子（三个 `<template>`，整页一份；写死的字都在这里，AI 回的字由页面脚本用 value /
    textContent 填进去，不当 HTML）。一块里：上面一句（几个节点几个指标、怎么做）→ 「节点（AI 草拟）」「指标（AI 草拟）」
    两张小表（每行：勾选（默认勾上）+ 能改的格子 + 「文件原话：…」）→ 唯一的实心按钮「把勾上的存进表」、
    「不要了」、「重新读一遍」→ 存的结果那一句。"""
    block = (
        "<template id=opsDraftTpl><div class='share ops-draft'>"
        "<p class=mn-line data-draft-say></p>"
        f"<div data-draft-part=nodes><p class=mn-line><b>{_e(DRAFT_NODES)}</b></p>"
        f"{_draft_table(('存', '日期', '事项'))}</div>"
        f"<div data-draft-part=metrics><p class=mn-line><b>{_e(DRAFT_METRICS)}</b></p>"
        f"{_draft_table(('存', '内容', '目标', '截止日'))}</div>"
        f"<div class=row><button type=button class='sm primary' data-draft-save>{_e(DRAFT_SAVE)}</button>"
        f"<button type=button class=sm data-draft-close>{_e(DRAFT_DROP)}</button>"
        f"<button type=button class=link data-draft-again>{_e(DRAFT_AGAIN)}</button></div>"
        "<div class=out role=status aria-live=polite></div></div></template>")
    node = (f"<template id=opsDraftNode><tr data-kind='{pn.NODE}'>{_draft_pick()}{_draft_day('日期')}"
            f"{_draft_cell('text', '事项', ops.MAX_TEXT, quote=True)}</tr></template>")
    metric = (f"<template id=opsDraftMetric><tr data-kind='{pn.METRIC}'>{_draft_pick()}"
              f"{_draft_cell('text', '内容', ops.MAX_TEXT, quote=True)}"
              f"{_draft_cell('target', '目标', ops.MAX_TARGET)}{_draft_day('截止日')}</tr></template>")
    return block + node + metric


# ---------- 整页 ----------


TABLE_OUT = "opsTableOut"


def _create_button(mode: str = "", *, enabled: bool = True, label: str = TABLE_BUTTON, primary: bool = False,
                   why: str = "") -> str:
    """「建「项目要事」表」/「重新建一张」。`why` 是按钮旁边那一句（点不了：为什么、什么时候能点；能点：点了会怎样）。
    能点的才带结果位置（没成写在按钮下面）；`primary` = 这一屏唯一的填色按钮。"""
    if not enabled:
        button = f"<button type=button class=sm disabled>{_e(label)}</button>"
    else:
        cls = "'sm primary'" if primary else "sm"
        attr = f"data-notes-create={_e(mode)}" if mode else "data-notes-create"
        button = f"<button type=button class={cls} {attr} data-out={TABLE_OUT}>{_e(label)}</button>"
    line = f"<p class=why>{button}<span>{_e(why)}</span></p>" if why else f"<p class=mn-line>{button}</p>"
    return line + (_out(TABLE_OUT) if enabled else "")


def _tip(text_html: str, extra: str = "") -> str:
    """浅青提示卡（共通第 4 条「不做就用不了」）：一段话 + 卡里的按钮。"""
    return f"<div class=tip><p>{text_html}</p>{extra}</div>"


def _table_state(notes, manual) -> Optional[str]:
    """表不能用的时候整页只说这一句（加按钮）；能用回 None。

    表还没建：一张提示卡。搜索指数表已经有了 → 卡里的按钮填色（这一屏唯一的填色按钮），旁边说点了会怎样；
    真没建 → 填色的「两张表一起建」（12-13 夜），旁边说点了会怎样（开权限、群里一条通知）；
    还没读到、位置读不懂 → 按钮灰着，旁边说为什么、什么时候能点。"""
    if notes is None:
        return _empty(_e(NO_REGISTRY), icon="lock")
    state = notes.state
    if state == "missing":
        base = manual is not None and bool((manual.location or {}).get("app_token"))
        if base:
            return _tip(_e(NO_TABLE_WHAT + NO_TABLE_READY),
                        _create_button(primary=True, why=NO_TABLE_READY_WHY))
        if manual is not None and manual.state == "broken":
            text, why = NO_TABLE_BROKEN, NO_TABLE_BROKEN_WHY
        elif manual is None or manual.state in ("loading", "error"):
            text, why = NO_TABLE_WAIT, NO_TABLE_WAIT_WHY
        else:
            return _tip(_e(NO_TABLE_WHAT + NO_TABLE_NEED),
                        _create_button("both", label=BOTH_BUTTON, primary=True, why=NO_TABLE_NEED_WHY))
        return _tip(_e(NO_TABLE_WHAT + text), _create_button(enabled=False, why=why))
    if state == "broken":
        return _note(_e(NOTES_BROKEN), icon="alert-circle", cls="problem")
    if state == "deleted":
        return (_note(_e(NOTES_DELETED), icon="alert-circle", cls="problem")
                + _create_button("again", label=TABLE_AGAIN, why=NOTES_WHY_AGAIN))
    if state == "loading":
        return _empty(_e(LOADING))
    if state == "error":
        return _note(_e(READ_ERROR_FIRST.format(name=notes.error or "?")))
    if notes.missing:
        return "".join(_note(_e(MISSING_COLUMN.format(column=c)), icon="alert-circle", cls="problem")
                       for c in notes.missing)
    return None


def tables_said(index: dict) -> str:
    """「两张表一起建」成功后那句话：建好了；搜索指数那一步有没开成的权限就点名（照监控面板的回执，不打链接）。
    搜索指数表点之前就已经有了（`state` 是 exists，这一次没建、没开权限）：只说「项目要事」建好了。"""
    failures = [str(f) for f in (index or {}).get("share_failures") or [] if str(f).strip()]
    head = BOTH_DONE_INDEX_THERE if (index or {}).get("state") == "exists" else BOTH_DONE
    if not failures:
        return head
    return head + BOTH_SHARE_FAILED.format(failures="；".join(failures))


def tables_half_said(index: dict, error: str) -> str:
    """「两张表一起建」只成了一半时那句话：第一张建好了（或者本来就有），有没开成的权限照样点名（这一次不说就再没地方说了），
    再说「项目要事」为什么没建成、再点一次只补这一张。`error` 是第二步原来那句错误。"""
    failures = [str(f) for f in (index or {}).get("share_failures") or [] if str(f).strip()]
    head = BOTH_HALF_INDEX_THERE if (index or {}).get("state") == "exists" else BOTH_HALF_INDEX
    if failures:
        head += BOTH_SHARE_FAILED.format(failures="；".join(failures)).rstrip("。") + "。"
    return head + BOTH_HALF_NOTES.format(error=(error.strip().rstrip("。.") or "?"))


def unlinked(codes, links: Optional[dict], desk_codes: Optional[list], *, desk_on: bool) -> list:
    """还没对上写作台代号的面板代号（照面板顺序），页头下面那张提示卡数的就是它。

    写作台没接上（`desk_on` False）、这次没读到写作台的代号表（`desk_codes` None）→ 空：那时每个项目顶上也给不了
    下拉选，叫人「选好代号」是错话（项目顶上那一行自己会说没读到）。`links` 不给 = 只认面板代号本身就是写作台那种
    代号的（和 `_ready` 一样）。"""
    if not desk_on or desk_codes is None:
        return []
    # 12-13 起，对上的代号写作台的代号表里没有的（面板代号本身是大写字母和数字、写作台却没有这个代号）也算：
    # 传上去写作台不会整理，项目顶上那一行叫人点「换」。和项目头上 `data-ops-link` 同一个 `link_state()`。
    return [code for code in codes
            if link_state((links or {}).get(code) or ops.link_of(code, {}), desk_codes) in ("none", "unlisted")]


def _unlinked_tip(codes: list) -> str:
    if not codes:
        return ""
    names = "、".join(f"<a href='#p-{_e(code)}'>{_e(code)}</a>" for code in codes)
    return _tip(UNLINKED.format(n=len(codes), names=names))


def unlinked_tip_html(codes, links: Optional[dict], desk_codes: Optional[list], *, desk_on: bool) -> str:
    return _unlinked_tip(unlinked(codes, links, desk_codes, desk_on=desk_on))


def _top(here: str) -> str:
    """顶栏（流量看板那几页同一个）+ 顶栏下的状态条（`#opsToast`）：刚做完一件事，页面顶上也说一句（共通第 4 条），
    成功的几秒后自己退场，没成的留着。按钮下面那一句才是给读屏的（这一条 aria-hidden，不念两遍）。"""
    bar = _bd_top(here, WHEN, TOP_LINKS)
    assert bar.endswith("</div>")
    return bar[:-len("</div>")] + "<span id=opsToast class=top-status aria-hidden=true></span></div>"


def page(*, notes: Optional["manual_numbers.NotesSnapshot"], manual: Optional["manual_numbers.Snapshot"],
         labels, closed=(), now_ms: int, desk: Optional[dict], csrf: str = "",
         offset_hours: float = 8.0, links: Optional[dict] = None, desk_codes: Optional[list] = None,
         ai_on: bool = False, desk_denied: bool = False, feishu_base: str = "", labels_ready: bool = True) -> str:
    """/ops 整页。`notes` 是 Feed.notes_view()（None = 没接登记表），`manual` 是 Feed.view()（看搜索指数表
    有没有，没有就不能建表）；`labels` / `closed` 是面板上的项目名和停用了的表名；`desk` 是 {面板代号: DeskStatus}
    （只有对上了写作台代号的），None = 写作台没接上。`links` 是 {面板代号: ops.Link}（不给 = 只认面板代号本身就是
    写作台那种代号的），`desk_codes` 是写作台的代号表（[DeskCode, …]，None = 这次没读到）；这两样都在
    ops.Ops.desk_view 里一起拿。`ai_on` = 配了 AI 的钥匙（每个方向 / 知识文件那一行多一个「AI 找节点和指标」）。
    `desk_denied` = 写作台最近一次回 401 / 404（钥匙不对、没开这个接口），页头说一句（12-13 加）。
    `feishu_base` 拼读不懂的那几行「去飞书这一行」的链接（12-13 夜）。`labels_ready` False = 面板还没读出概览（刚部署 /
    重启的头几秒，`labels` 这时是空的）：不说「面板上还没有项目」，说过几秒刷新。"""
    top = _top("/ops")
    blocked = _table_state(notes, manual)
    lede = _e(LEDE)
    if blocked is not None:
        body = blocked
    else:
        body, now_lede = _ready(notes, labels, closed, now_ms, desk, offset_hours, links, desk_codes, ai_on=ai_on,
                                desk_denied=desk_denied, feishu_base=feishu_base, labels_ready=labels_ready)
        lede = (now_lede + _e(CARD_WHAT)) if now_lede else lede
    header = (f"<header class=ph><p class=eb>内部，勿外发</p><h1>{_e(TITLE)}</h1>"
              f"<p class=lede>{lede}</p></header>"
              "<div class=out id=opsSay role=status aria-live=polite></div>")
    side = (f"<aside class=side><div class=brand>{_LOGO}<span>运营</span></div>"
            f"<div id=opsSideMount></div></aside>")
    inner = (f"<style>{_OPS_STYLE}</style>"
             f"<div class='app ops-app'>{side}<div class='main bd-page'>{top}<div class=content>{header}{body}</div></div></div>")
    return _shell(TITLE, inner, csrf=csrf, theme_in_body=False, script=_BOARD_SCRIPT + _OPS_SCRIPT)


def _clip(text: str, limit: int = LEDE_TEXT_MAX) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "…"


def _failed_card(status: Optional["ops_desk.DeskStatus"]) -> bool:
    return bool(status is not None and status.ok
                and any(p.card.status in ("failed", "invalid") for p in status.projects))


def _lede_now(codes: dict, notes, today, waiting: list, desk: Optional[dict]) -> str:
    """页头那一句现状（转义好的）：「3 个项目：最近的节点是 DEMO「示例节点一」，2 天后到；1 个还没对上写作台代号；
    DEMO2 的背景卡没整理成。」最近的节点、没对上的、没整理成的一样都没有就回空串（页头退回 LEDE）。"""
    bits = []
    ahead = [(note.day, note.row, code, note) for code in codes for note in pn.of(notes, code, (pn.NODE,))
             if note.day >= today]
    if ahead:
        day, _, code, note = min(ahead, key=lambda item: item[:2])
        days = (day - today).days
        when = LEDE_NODE_IN.format(n=days) if days else LEDE_NODE_TODAY
        bits.append(_e(LEDE_NODE.format(code=code, text=_clip(note.text), when=when)))
    if waiting:
        bits.append(_e(LEDE_UNLINKED.format(n=len(waiting))))
    failed = [code for code in codes if _failed_card((desk or {}).get(code))]
    if failed:
        names = "、".join(failed[:NAMES_SHOWN])
        said = (LEDE_FAILED_MANY.format(names=names, n=len(failed)) if len(failed) > NAMES_SHOWN
                else LEDE_FAILED.format(names=names))
        bits.append(_e(said))
    if not bits:
        return ""
    return LEDE_NOW.format(n=len(codes), bits="；".join(bits))


def _problems(found, feishu_base: str, location: Optional[dict]) -> str:
    """读不懂的那几行就在这一页列出来（第几行 · 哪天 · 哪里不对 · 去飞书这一行，和监控面板那一小块同一个写法），
    最多 NOTES_SHOWN 行，多的说还有几条。"""
    items = "".join(_notes_problem(p, feishu_base, location) for p in found.problems[:NOTES_SHOWN])
    left = len(found.problems) - NOTES_SHOWN
    if left > 0:
        items += f"<li class=muted>{_e(NOTES_MORE.format(n=left))}</li>"
    return (_note(_e(PROBLEM_ROWS.format(n=len(found.problems))))
            + f"<ul class='mn-list ops-problems'>{items}</ul>")


def _ready(notes, labels, closed, now_ms: int, desk: Optional[dict], offset_hours: float,
           links: Optional[dict] = None, desk_codes: Optional[list] = None, *, ai_on: bool = False,
           desk_denied: bool = False, feishu_base: str = "", labels_ready: bool = True) -> tuple:
    """表能用时整页的正文 + 页头那一句现状（拼不出是空串）。"""
    parts = []
    today = period_check.beijing_today(now_ms)
    codes = period_check.codes_of(labels)
    desk_on = desk is not None
    if desk_on and desk_denied:
        parts.append(_note(_e(DESK_DENIED), icon="lock"))
    waiting = unlinked(codes, links, desk_codes, desk_on=desk_on)
    tip_html = _unlinked_tip(waiting)
    if desk_on:
        parts.append(f"<div id=opsUnlinked>{tip_html}</div>")
    elif tip_html:
        parts.append(tip_html)
    if notes.error:
        read_ms = int(notes.read_at * 1000) if notes.read_at else None
        at = _clock(read_ms, now_ms, offset_hours) if read_ms else "?"
        parts.append(_note(_e(READ_ERROR.format(name=notes.error, at=at))))
    if notes.files_missing:
        parts.append("<div id=opsFilesMissing>" + _note(_e(NO_FILES_COLUMN), icon="alert-circle")
                     + "<p class=mn-line><button type=button class=sm data-ops-files-column data-out=opsFilesOut>"
                     f"{_e(FILES_BUTTON)}</button></p>{_out('opsFilesOut')}</div>")
    found = pn.sheet(notes.rows, labels, today, closed=closed)
    # 项目列表还没读到时每一行都会算「代号对不上」：这时不列读不懂的行，读到了再说。
    if found.problems and labels_ready:
        parts.append(_problems(found, feishu_base, notes.location))
    if not codes:
        parts.append(_empty(_e(NO_CODES if labels_ready else LABELS_UNREAD)))
        return "".join(parts), ""
    link_of = {code: (links or {}).get(code) or ops.link_of(code, {}) for code in codes}
    # 写作台代号 → 对上它的面板项目（照面板顺序）：两个以上的，每一块都说一句是同一张背景卡（12-13 夜）。
    shared: dict = {}
    for code, link in link_of.items():
        if link.desk_code:
            shared.setdefault(link.desk_code, []).append(code)
    options = "".join(f"<option value='{_e(c)}'>{_e(c)}</option>" for c in codes)
    jumps = "".join(f"<button type=button data-part={key}>{text}</button>"
                    for key, text in (("head", "概览"), ("node", "节点"), ("metric", "指标"),
                                      ("files", "文件"), ("finding", "发现")))
    parts.append(f"<nav class=page-jump id=opsJump aria-label='项目和操作' hidden>"
                 f"<label>当前项目<select id=opsProject>{options}<option value=''>全部项目</option></select></label>"
                 f"<div class=jump-links>{jumps}</div><span id=opsCount></span></nav>")
    explained = False                       # 「代号是写作台那边的项目代号…」整页只说一次（第一个要选的项目下面）
    for code, names in codes.items():
        link = link_of[code]
        explain = desk_on and not explained and not link.desk_code and desk_codes is not None
        explained = explained or explain
        siblings = tuple(c for c in shared.get(link.desk_code, ()) if c != code) if link.desk_code else ()
        parts.append("<section class=ops-project>" + _project(code, names, found.notes, today, desk_on, (desk or {}).get(code), link,
                              desk_codes, help_line=explain, ai_on=ai_on, now_ms=now_ms, siblings=siblings) + "</section>")
    if ai_on:
        parts.append(draft_templates())
    return "".join(parts), _lede_now(codes, found.notes, today, waiting, desk)


def file_error_page() -> str:
    """`/ops/file` 拿不到临时下载地址时的那一页：一句话 + 回运营面板。"""
    inner = (f"<div class='main bd-page'>{_bd_top('/ops', WHEN, TOP_LINKS)}<div class=content>"
             f"{_empty(_e('原文件暂时打不开，去飞书表里看。'))}"
             "<p class=mn-line><a href='/ops'>回运营面板</a></p></div></div>")
    return _shell(TITLE, inner, theme_in_body=False, script=_BOARD_SCRIPT)


# 运营面板的脚本（接在 _BOARD_SCRIPT 后面：主题开关那一段共用）。所有写都是 POST /api/ops/<动作>，带 CSRF 头和
# X-Ops-Partial；成功先局部替换（回包的 regions 过实例号 / revision / 请求序号三道闸门，见 applyRegions），那句话就地
# 写在刚点的按钮 / 那一行下面；不能留在本页时（没有 regions、改代号牵动别的几期，又没有别的草稿要保）才把那句话和
# 该写在哪（结果位置的 id）记进 sessionStorage、整页刷新，刷新出来摆回原处、滚到眼前。页面顶上（#opsToast）同时一条；
# 成功的几秒后淡出（样式），用 textContent 显示（不当 HTML）。
# 没成的写在按钮下面（红字）和顶上，一直留着，下一次操作才清掉；不再弹浏览器对话框（共通第 4 条）。
# 结果位置：表单自己的 .out（有 id 的刷新后照 id 找回来）；表单上 data-done = 成功以后写在哪（「改」写回这一行、
# 「对上」写回项目块顶上）；行上的按钮 data-out = 没成写在哪（这一行）、data-done = 成功以后写在哪（删了这一行就没了，
# 写到这一小节的结果位置）。上传：浏览器用 FileReader 把文件读成 base64 和别的字段一起 JSON 发过去（服务端不用解析 multipart）。
# AI 找节点和指标（12-11 晚加）：POST /api/ops/draft 拿草稿，照 draft_templates() 那三个 <template> 摆在这个项目
# 「方向和知识文件」那一小节下面；AI 回的字只用 value / textContent 填。人点「把勾上的存进表」才 POST /api/ops/add_many，
# 全存上了先局部换掉那几张表（没有 regions、也没有别的草稿时才整页刷新）；没全存上的留在原处、每一条后面写为什么。
# 页面上的几句话从下面 _DRAFT_TEXT 来（一处写）。
_DRAFT_TEXT = json.dumps({
    "button": DRAFT_BUTTON, "wait": DRAFT_WAIT, "slow": DRAFT_SLOW, "retry": DRAFT_RETRY, "drop": DRAFT_DROP,
    "quote": DRAFT_QUOTE, "unpicked": DRAFT_UNPICKED, "missing": DRAFT_MISSING, "saving": DRAFT_SAVING,
    "net": DRAFT_NET, "title": DRAFT_WHAT,
}, ensure_ascii=False).replace("<", "\\u003c")
# 指标名称框下那句（12-13 夜）：auto = 系统自己数的名字（project_notes.AUTO_METRICS，键已经去空白、小写，和
# project_notes.auto_metric 同一个认法，脚本照着认）；guesses = 认不出时「是不是…」按名字里的字猜（先长的、具体的）。
_NAME_TEXT = json.dumps({
    "auto": {pn._same_text(name): kind for name, kind in pn.AUTO_METRICS.items()},
    "suffixes": list(pn.AUTO_SUFFIXES),
    "guesses": [["置顶", "置顶"], ["大爆", "大爆"], ["爆", "爆贴"], ["篇", "篇数"], ["笔记", "篇数"], ["发", "篇数"]],
    "guess": NAME_GUESS, "use": NAME_USE, "none": NAME_NONE, "nofile": NO_FILE,
}, ensure_ascii=False).replace("<", "\\u003c")
# D-233 U3：上传表单那几句。校验用的那几句逐字照 ops.py（`parse_upload` / `check_day` / `check_text` /
# `check_filename` / `check_file`），页面这一头只是先就地指出、零提交，后端口径一个字不改。
_UPLOAD_TEXT = json.dumps({
    "clear": CLEAR_FILE,
    "exclTitle": UPLOAD_EXCL_TITLE, "exclToFile": UPLOAD_EXCL_TO_FILE, "exclToPaste": UPLOAD_EXCL_TO_PASTE,
    "useFile": UPLOAD_USE_FILE, "usePaste": UPLOAD_USE_PASTE,
    "savedRow": UPLOAD_SAVED_ROW, "savedDesk": UPLOAD_SAVED_DESK, "notDesk": UPLOAD_NOT_DESK,
    "netUnknown": UPLOAD_NET_UNKNOWN, "verify": UPLOAD_VERIFY, "siblingsStale": LINK_SIBLINGS_STALE,
    "errContent": "选一个文件，或者把文字粘贴进来",
    "errBoth": "文件和粘贴的文字只能二选一",
    "errDayEmpty": "日期空着",
    "errDayBad": pn.REASONS["date_bad"],
    "errNoteEmpty": "一句话说明空着",
    "errNoteLong": f"一句话说明最多 {ops.MAX_NOTE} 个字，现在 {{n}} 个",
    "errName": "文件名不对：换个短一点的名字再传",
    "errExt": "只收 " + " ".join(ops.EXTENSIONS) + " 文件",
    "errEmptyFile": "文件是空的",
    "errSize": "文件超过 10 MB",
    "errPasteLong": "粘贴的文字有 {n} 字，写作台一次最多收 4 万字，请删减后再传",
    "errPasteBytes": "粘贴的文字超过 10 MB",
    "ext": list(ops.EXTENSIONS), "maxNote": ops.MAX_NOTE, "maxPaste": ops.MAX_PASTE_CHARS,
    "maxName": ops.MAX_FILENAME, "maxBytes": ops.MAX_FILE_BYTES, "direction": pn.DIRECTION,
}, ensure_ascii=False).replace("<", "\\u003c")
_OPS_SCRIPT = r"""
(function(){
  var token = document.body.dataset.csrf || "";
  // 确认层（D-226）由页面末尾的提示脚本提供；没有它时（离线单测沙箱）同步回退 confirm。
  function bwCanAsk(){
    return typeof window !== "undefined" && typeof window.bwCanAsk === "function" && window.bwCanAsk();
  }
  function bwAskOr(trigger, opts, onYes, onNo){
    if (bwCanAsk()) { window.bwAskOr(trigger, opts, onYes, onNo); return; }
    if (confirm(String((opts && opts.text) || opts || ""))) { if (onYes) onYes(); } else if (onNo) onNo();
  }
  var KEY = "linkcheck.ops.say";
  var MAX = 10 * 1024 * 1024;
  var DRAFT = __DRAFT_TEXT__;
  var NAME = __NAME_TEXT__;
  var UP = __UPLOAD_TEXT__;
  var DIRTY_MSG = {
    leave: "项目「{codes}」还有未保存的草稿，离开这一页会丢失这些内容，确定离开？",
    logout: "项目「{codes}」还有未保存的草稿，退出或切换账号会清空这些内容，确定退出？",
    project: "项目「{codes}」还有未保存的草稿，确定切到「{target}」？点取消可先回原项目保存或清空。",
    desk: "项目「{code}」还有未保存的草稿，切换写作台代号前确定继续？",
    remind: "提示：项目「{codes}」还有未保存的草稿",
    retryStep: "重试未完成步骤"
  };
  var top = document.getElementById("opsSay");
  var toast = document.getElementById("opsToast");
  var toastJumped = false;
  if (toast && toast.addEventListener) {
    toast.addEventListener("click", function(){
      if (!lastError || !toast.getAttribute || toast.getAttribute("data-state") !== "error") return;
      if (toastJumped) {
        toastJumped = false;
        toast.textContent = ""; mark(toast, "");
        return;
      }
      toastJumped = true;
      openUp(lastError);
      if (lastError.scrollIntoView) lastError.scrollIntoView({block: "center", behavior: "smooth"});
      if (lastError.focus) { try { lastError.focus({preventScroll: true}); } catch (e) { lastError.focus(); } }
    });
  }
  var said = [];          // 这一页上写过的结果（成功的、没成的）：下一次操作开始时清掉
  var activeCode = "";
  var lastError = null;
  function byId(id){ return id ? document.getElementById(id) : null; }
  function hasNode(root, target){
    var cur = target;
    while (cur) {
      if (cur === root) return true;
      cur = cur.parentNode;
    }
    return false;
  }
  function mark(el, state){
    if (!el || !el.setAttribute) return;
    if (state) el.setAttribute("data-state", state);
    else if (el.removeAttribute) el.removeAttribute("data-state");
  }
  // 写的地方在收起的折叠里（「发现」那一块）：先打开，不然看不见。
  function openUp(el){
    var d = el && el.closest ? el.closest("details") : null;
    while (d) {
      d.open = true;
      var up = d.parentNode;
      d = up && up.closest ? up.closest("details") : null;
    }
  }
  function show(el, how){ if (el && el.scrollIntoView) el.scrollIntoView({block: how || "nearest"}); }
  function tell(el, text, state){
    if (!el) return;
    el.textContent = text;
    mark(el, state);
    said.push(el);
  }
  // 新的一次操作开始：上一次写下的那几句（没成的也是）、顶上那一条都清掉。
  function fresh(){
    said.forEach(function(el){ el.textContent = ""; mark(el, ""); });
    said = [];
    lastError = null;
    toastJumped = false;
    if (toast) { toast.textContent = ""; mark(toast, ""); }
  }
  function fail(el, text, keepScroll){
    el = el || top;
    lastError = el;
    toastJumped = false;
    tell(el, text, "error");
    openUp(el);
    if (!keepScroll) show(el);
    if (toast) { toast.textContent = text; mark(toast, "error"); }
  }
  function appendDraftOffer(where, draftInfo){
    if (!where || where === top || !draftInfo || !document.getElementById("opsDraftTpl") || !document.createElement) return null;
    var offer = document.createElement("button");
    offer.type = "button"; offer.className = "sm"; offer.textContent = DRAFT.button; offer.title = DRAFT.title;
    offer.setAttribute("data-ops-draft", String(draftInfo.record || ""));
    offer.setAttribute("data-i", String(draftInfo.i || 0));
    offer._opsBound = true;
    offer.addEventListener("click", function(){
      draftAsk(slotOf(offer), offer.getAttribute("data-ops-draft"), parseInt(offer.getAttribute("data-i") || "0", 10) || 0, false);
    });
    where.appendChild(document.createTextNode(" "));
    where.appendChild(offer);
    return offer;
  }
  function appendRetryStep(where, onRetry){
    if (!where || !onRetry || !document.createElement) return null;
    var retryBtn = document.createElement("button");
    retryBtn.type = "button"; retryBtn.className = "sm"; retryBtn.textContent = DIRTY_MSG.retryStep;
    retryBtn.setAttribute("data-ops-retry-step", "1");
    retryBtn.addEventListener("click", onRetry);
    where.appendChild(document.createTextNode(" "));
    where.appendChild(retryBtn);
    return retryBtn;
  }
  // D-233 U3：「已存表」和「已送达写作台」分开说（只读回执，不改后端那句话）。
  function receiptNotes(rc){
    if (!rc || !rc.row_saved) return [];
    return [{key: "row", text: UP.savedRow, state: "ok"},
            {key: "desk", text: rc.desk_delivered ? UP.savedDesk : UP.notDesk,
             state: rc.desk_delivered ? "ok" : "fail"}];
  }
  function appendReceiptNotes(where, rc){
    var notes = receiptNotes(rc);
    if (!where || !notes.length || !document.createElement) return null;
    var box = document.createElement("span");
    box.className = "ops-receipt";
    box.setAttribute("data-ops-receipt", "1");
    notes.forEach(function(n, i){
      if (i) box.appendChild(document.createTextNode(" "));
      var s = document.createElement("span");
      s.setAttribute("data-receipt", n.key);
      s.setAttribute("data-state", n.state);
      s.textContent = n.text;
      box.appendChild(s);
    });
    where.appendChild(document.createTextNode(" "));
    where.appendChild(box);
    return box;
  }
  // 网络断开、写入结果未知：不重发、不给「重试」，只给一个只读核实入口（刷新这一页自己看）。
  function appendVerifyStep(where){
    if (!where || !document.createElement) return null;
    var b = document.createElement("button");
    b.type = "button"; b.className = "sm"; b.textContent = UP.verify;
    b.setAttribute("data-ops-verify", "1");
    b.addEventListener("click", function(){
      if (typeof location !== "undefined" && location.reload) location.reload();
    });
    where.appendChild(document.createTextNode(" "));
    where.appendChild(b);
    return b;
  }
  // 刷新前记下的那句话：摆回刚点的那个按钮 / 那一行下面（找不到就摆项目块顶上，再找不到摆页面顶上），滚到眼前。
  // 传完文件那句话后面带「AI 找节点和指标」（服务端回了 draft、这一页有 AI 才带），点一下读刚传的那一份。
  var where = null;
  try {
    var kept = JSON.parse(sessionStorage.getItem(KEY) || "null");
    sessionStorage.removeItem(KEY);
    if (kept && kept.text) {
      where = byId(kept.at) || (kept.code && byId("say-" + kept.code)) || top;
      var offer = null;
      if (where) {
        openUp(where);
        tell(where, kept.text, "");
        offer = appendDraftOffer(where, kept.draft);
        appendReceiptNotes(where, kept.receipt);
        // 成功的几秒后淡出；带着按钮的留着（按钮还要点）；只成了一半的（stay：文件存了但写作台没收下、
        // 没对上代号、写作台没接上……）也留着，到下一次操作才清，免得人没看见要照着做的那句。
        if (!offer && !kept.stay) mark(where, "ok");
        show(where, "center");
      }
      if (toast) { toast.textContent = kept.text; mark(toast, kept.stay ? "" : "ok"); }
    }
  } catch (e) {}
  // 刷新前把「浏览器自己恢复滚动位置」关了（remember）：等整页加载完再滚一次（图、字体会把版面撑开），
  // 然后打开，免得以后人自己按刷新也不恢复。
  function settle(){
    if (where) show(where, "center");
    if (typeof history !== "undefined" && history.scrollRestoration === "manual") history.scrollRestoration = "auto";
  }
  if (typeof window !== "undefined" && window.addEventListener && document.readyState !== "complete") {
    window.addEventListener("load", settle);
  } else {
    settle();
  }
  function codeOf(el){
    var box = el && el.closest ? el.closest("[data-code]") : null;
    return box ? box.getAttribute("data-code") : "";
  }
  function boxByCode(code){
    if (!code || !document.querySelectorAll) return null;
    var boxes = document.querySelectorAll("[data-code]");
    for (var i = 0; i < boxes.length; i++) {
      if (boxes[i].getAttribute && boxes[i].getAttribute("data-code") === code) return boxes[i];
    }
    return null;
  }
  function remember(keep){
    sessionStorage.setItem(KEY, JSON.stringify(keep));
    if (typeof history !== "undefined" && history.scrollRestoration) history.scrollRestoration = "manual";
  }
  function snapshotFormBaseline(form){
    if (!form || !form.elements) return;
    Array.prototype.forEach.call(form.elements, function(el){
      if (!el || el.type === "submit" || el.type === "file") return;
      if (el.type === "radio" || el.type === "checkbox") el._initChecked = !!el.checked;
      else el._initVal = String(el.value || "");
    });
  }
  var sectionQueues = {};
  var clientReqSeq = 0;
  function sectionOfKind(kind){
    if (kind === "节点") return "node";
    if (kind === "指标") return "metric";
    if (kind === "发现") return "finding";
    if (kind === "方向" || kind === "知识") return "files";
    return "";
  }
  function lockKeysFor(action, code, body, el){
    var keys = [];
    function addKey(k){ if (k && keys.indexOf(k) === -1) keys.push(k); }
    var holder = el && el.closest ? el.closest("[data-ops-rows]") : null;
    var sec = holder && holder.getAttribute ? (holder.getAttribute("data-ops-rows") || "") : "";
    if (!sec && body && body.kind) sec = sectionOfKind(body.kind);
    if (action === "upload" || action === "resend") {
      addKey(code + ":files");
      addKey(code + ":head");
    } else if (action === "desk_code") {
      addKey(code + ":head");
      addKey(":unlinked");
    } else if (action === "add_many") {
      var items = (body && Array.isArray(body.items)) ? body.items : [];
      items.forEach(function(it){
        var s = sectionOfKind(it && it.kind);
        if (s) addKey(code + ":" + s);
      });
      if (!keys.length) { addKey(code + ":node"); addKey(code + ":metric"); }
    } else if (action === "files_column") {
      addKey(":files_col");
    } else if (sec) {
      addKey(code + ":" + sec);
      if (action === "delete" && sec === "files") addKey(code + ":head");
    } else if (code) {
      addKey(code + ":all");
    }
    return keys;
  }
  function enqueueSections(keys, run){
    if (!keys || !keys.length) return run();
    var waits = keys.map(function(k){ return sectionQueues[k] || Promise.resolve(); });
    var next = Promise.all(waits).then(run, run);
    var settled = next.then(function(){}, function(){});
    keys.forEach(function(k){ sectionQueues[k] = settled; });
    return next;
  }
  function canApplySlot(target, rev, seq, instance){
    if (!slotAccepts(target, rev, seq, instance)) return false;
    // 同一实例按快照版本排序。跨重启或滚动部署时只比较浏览器请求序号，
    // 避免旧实例迟到的响应把已接受的新实例快照覆盖掉。旧版响应无实例号。
    instance = instance || "";
    if ((target._opsInstance || "") !== instance) {
      target._opsInstance = instance;
      target._opsRev = undefined;
    }
    if (typeof rev === "number") target._opsRev = rev;
    if (typeof seq === "number" && (typeof target._opsSeq !== "number" || seq > target._opsSeq)) {
      target._opsSeq = seq;
    }
    return true;
  }
  function isFormDirty(form){
    if (!form || !form.elements) return false;
    var action = form.getAttribute ? (form.getAttribute("data-ops") || "") : "";
    if (action === "desk_code") return false;
    if (action === "upload" && form._pending && form._pending.fp === uploadFp(form) && form._pending.row_saved && form._pending.file_stored) {
      return false;
    }
    var dirty = false;
    Array.prototype.forEach.call(form.elements, function(el){
      if (dirty || !el || !el.name || el.type === "hidden" || el.type === "submit") return;
      if (el.type === "file") {
        if (el.files && el.files.length > 0) dirty = true;
        return;
      }
      if (el.type === "radio" || el.type === "checkbox") return;
      var cur = String(el.value || "");
      var base = el._initVal !== undefined ? el._initVal : String(el.defaultValue || "");
      if (action === "add" && el.name !== "day") {
        if (cur.trim() !== "") dirty = true;
      } else if (action === "upload" && (el.name === "note" || el.name === "paste")) {
        if (cur.trim() !== "") dirty = true;
      } else if (cur !== base) {
        dirty = true;
      }
    });
    return dirty;
  }
  function isSlotDirty(slot){
    if (!slot || !slot.querySelectorAll) return false;
    return slot.querySelectorAll("tr[data-kind]").length > 0;
  }
  function hasOtherDirtyDrafts(excludeNode){
    if (!document.querySelectorAll) return false;
    var forms = document.querySelectorAll("form[data-ops]");
    for (var i = 0; i < forms.length; i++) {
      var f = forms[i];
      if (excludeNode && (f === excludeNode || hasNode(excludeNode, f) || hasNode(f, excludeNode))) continue;
      if (isFormDirty(f)) return true;
    }
    var slots = document.querySelectorAll("[data-draft-slot]");
    for (var s = 0; s < slots.length; s++) {
      var sl = slots[s];
      if (excludeNode && (sl === excludeNode || hasNode(excludeNode, sl) || hasNode(sl, excludeNode))) continue;
      if (isSlotDirty(sl)) return true;
    }
    return false;
  }
  function isProjectDirty(code, excludeNode){
    var box = boxByCode(code);
    if (!box || !box.querySelectorAll) return false;
    var forms = box.querySelectorAll("form[data-ops]");
    for (var i = 0; i < forms.length; i++) {
      var f = forms[i];
      if (excludeNode && (f === excludeNode || hasNode(excludeNode, f) || hasNode(f, excludeNode))) continue;
      if (isFormDirty(f)) return true;
    }
    var slot = box.querySelector("[data-draft-slot]");
    if (slot && !(excludeNode && (slot === excludeNode || hasNode(excludeNode, slot) || hasNode(slot, excludeNode)))) {
      if (isSlotDirty(slot)) return true;
    }
    return false;
  }
  function dirtyProjectCodes(exceptCode){
    if (!document.querySelectorAll) return [];
    var out = [], boxes = document.querySelectorAll("[data-code]");
    for (var i = 0; i < boxes.length; i++) {
      var c = boxes[i].getAttribute ? (boxes[i].getAttribute("data-code") || "") : "";
      if (!c || (exceptCode && c === exceptCode)) continue;
      if (isProjectDirty(c)) out.push(c);
    }
    return out;
  }
  function focusFirstDirty(code){
    var box = boxByCode(code);
    if (!box || !box.querySelectorAll) return;
    var select = byId("opsProject");
    if (select && select.value && select.value !== code && select.dispatchEvent) {
      select.value = code;
      select.dispatchEvent(new Event("change"));
    }
    var forms = box.querySelectorAll("form[data-ops]");
    for (var i = 0; i < forms.length; i++) {
      if (!isFormDirty(forms[i])) continue;
      Array.prototype.some.call(forms[i].elements || [], function(el){
        if (el && el.type !== "hidden" && el.type !== "submit" && el.focus) {
          openUp(el);
          show(el, "center");
          el.focus();
          return true;
        }
        return false;
      });
      return;
    }
  }
  function uploadFp(form){
    if (!form) return "";
    var b = fields(form);
    var fi = form.querySelector ? form.querySelector("input[type=file]") : null;
    var f = fi && fi.files && fi.files[0];
    var fmeta = f ? (f.name + ":" + f.size + ":" + (f.lastModified || 0)) : "";
    return [b.code || "", b.kind || "", b.day || "", b.note || "", b.paste || "", fmeta].join("|");
  }
  // —— D-233 U3：已选文件、清除、二选一、就地指出 ——
  function chosenFiles(input){
    return (input && input.files && input.files.length) ? Array.prototype.slice.call(input.files) : [];
  }
  // 把文件框里的文件换成 `files`（空 = 清掉）。真浏览器用 DataTransfer 补回去；补不回去就只清、不硬来。
  function setChosenFiles(input, files){
    files = files || [];
    if (!files.length) {
      try { input.value = ""; } catch (e) {}
      try { input.files = []; } catch (e) {}
      return true;
    }
    try {
      if (typeof DataTransfer === "function") {
        var dt = new DataTransfer();
        files.forEach(function(f){ dt.items.add(f); });
        input.files = dt.files;
        return true;
      }
    } catch (e) {}
    try { input.files = files; return true; } catch (e) {}
    return false;
  }
  function showFileName(form){
    var input = form.querySelector ? form.querySelector("input[type=file]") : null;
    var f = input && input.files && input.files[0];
    var shown = form.querySelector ? form.querySelector("[data-file-name]") : null;
    if (shown) shown.textContent = f ? f.name : NAME.nofile;
    var clearBtn = form.querySelector ? form.querySelector("button[data-clear-file]") : null;
    if (clearBtn) clearBtn.hidden = !f;
    return f;
  }
  function setFieldErr(form, name, text){
    var slot = form.querySelector ? form.querySelector("[data-err=" + name + "]") : null;
    if (slot && slot.getAttribute && slot.getAttribute("data-err") === name) {
      slot.textContent = text || "";
      slot.hidden = !text;
    }
    var el = form.querySelector ? form.querySelector("[name=" + name + "]") : null;
    if (!el || !el.setAttribute) return;
    if (text) el.setAttribute("aria-invalid", "true");
    else if (el.removeAttribute) el.removeAttribute("aria-invalid");
  }
  function clearUploadErrs(form){
    ["day", "note", "file", "paste"].forEach(function(n){ setFieldErr(form, n, ""); });
  }
  // 「清除」：只清文件，别的输入一个字不动。
  function clearChosenFile(form){
    var input = form.querySelector ? form.querySelector("input[type=file]") : null;
    if (!input) return;
    setChosenFiles(input, []);
    input._opsPrevFiles = [];
    showFileName(form);
    setFieldErr(form, "file", "");
  }
  function squeezeDay(raw){
    var text = String(raw || "");
    if (text.normalize) { try { text = text.normalize("NFKC"); } catch (e) {} }
    return text.replace(/\s+/g, "");
  }
  function realDay(y, m, d){
    if (m < 1 || m > 12 || d < 1 || d > 31) return false;
    var dt = new Date(y, m - 1, d);
    return dt.getFullYear() === y && dt.getMonth() === m - 1 && dt.getDate() === d;
  }
  // 照 project_notes.parse_day / period_check._DATE_FORMS 那几种写法认；认不出的交给后端（后端口径不动）。
  function dayOk(raw){
    var text = squeezeDay(raw);
    if (!text) return false;
    var m = /^([0-9]{4})[-/.]([0-9]{1,2})[-/.]([0-9]{1,2})$/.exec(text)
         || /^([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})[日号]?$/.exec(text)
         || /^([0-9]{4})([0-9]{2})([0-9]{2})$/.exec(text);
    if (m) return realDay(+m[1], +m[2], +m[3]);
    var s = /^([0-9]{1,2})(?:[-/.]|月)([0-9]{1,2})[日号]?$/.exec(text);
    if (!s) return false;
    var mo = +s[1], d = +s[2];
    return mo >= 1 && mo <= 12 && d >= 1 && d <= 31;
  }
  function utf8Bytes(text){
    try { if (typeof TextEncoder === "function") return new TextEncoder().encode(text).length; } catch (e) {}
    return String(text).length;
  }
  // 缺内容、方向缺说明（方向必填、100 字以内）、日期、格式 / 大小不对：就地指出具体字段，一个请求都不发。
  function validateUpload(form, body, file){
    fresh();
    clearUploadErrs(form);
    var pasted = String(body.paste || "").trim();
    var note = String(body.note || "").trim();
    var day = String(body.day || "").trim();
    var bad = [];
    if (file && pasted) bad.push(["paste", UP.errBoth]);
    else if (!file && !pasted) bad.push(["file", UP.errContent]);
    if (!day) bad.push(["day", UP.errDayEmpty]);
    else if (!dayOk(day)) bad.push(["day", UP.errDayBad]);
    if (body.kind === UP.direction && !note) bad.push(["note", UP.errNoteEmpty]);
    else if (note.length > UP.maxNote) bad.push(["note", UP.errNoteLong.replace("{n}", String(note.length))]);
    if (file) {
      var name = String(file.name || "").replace(/\\/g, "/").split("/").pop();
      var lower = name.toLowerCase();
      var okExt = UP.ext.some(function(x){ return lower.slice(-x.length) === x; });
      if (!name || name.length > UP.maxName || /[\u0000-\u001f]/.test(name)) bad.push(["file", UP.errName]);
      else if (!okExt) bad.push(["file", UP.errExt]);
      else if (!file.size) bad.push(["file", UP.errEmptyFile]);
      else if (file.size > UP.maxBytes) bad.push(["file", UP.errSize]);
    } else if (pasted) {
      if (pasted.length > UP.maxPaste) bad.push(["paste", UP.errPasteLong.replace("{n}", String(pasted.length))]);
      else if (utf8Bytes(pasted) > UP.maxBytes) bad.push(["paste", UP.errPasteBytes]);
    }
    if (!bad.length) return true;
    bad.forEach(function(b){ setFieldErr(form, b[0], b[1]); });
    fail(form.querySelector ? form.querySelector(".out") : null, bad[0][1], true);
    var first = bad[0][0];
    var focusEl = form.querySelector ? form.querySelector(first === "file" ? "button[data-pick-file]" : "[name=" + first + "]") : null;
    if (focusEl) {
      openUp(focusEl);
      show(focusEl, "center");
      if (focusEl.focus) { try { focusEl.focus({preventScroll: true}); } catch (e) { focusEl.focus(); } }
    }
    return false;
  }
  function formFp(form){
    if (!form || !form.elements) return "";
    var parts = [];
    Array.prototype.forEach.call(form.elements, function(el){
      if (!el || !el.name || el.type === "submit") return;
      if (el.type === "file") {
        var f = el.files && el.files[0];
        parts.push(el.name + "=" + (f ? (f.name + ":" + f.size + ":" + (f.lastModified || 0)) : ""));
        return;
      }
      if (el.type === "radio" || el.type === "checkbox") {
        if (el.checked) parts.push(el.name + "=" + String(el.value || ""));
        return;
      }
      parts.push(el.name + "=" + String(el.value || ""));
    });
    return parts.join("\u001f");
  }
  var refreshDraftMenu = function(){};
  function resetConfirmedForm(form, action){
    if (!form || !form.elements) return;
    if (action === "add") {
      Array.prototype.forEach.call(form.elements, function(el){
        if (!el || !el.name || el.type === "hidden" || el.type === "submit") return;
        if (el.name !== "day") el.value = "";
      });
      snapshotFormBaseline(form);
    } else if (action === "upload") {
      Array.prototype.forEach.call(form.elements, function(el){
        if (!el || !el.name || el.type === "hidden" || el.type === "submit") return;
        if (el.type === "file") {
          setChosenFiles(el, []);
          el._opsPrevFiles = [];
        } else if (el.name === "note" || el.name === "paste") {
          el.value = "";
          if (el.name === "paste") el._opsPrev = "";
        }
      });
      showFileName(form);
      clearUploadErrs(form);
      form._pending = null;
      snapshotFormBaseline(form);
    }
    refreshDraftMenu();
  }
  function snapshotEditStates(holder, skipForm, forceDirtyForm){
    var saved = {};
    if (!holder || !holder.querySelectorAll) return saved;
    var edits = holder.querySelectorAll("form[data-ops=edit]");
    for (var i = 0; i < edits.length; i++) {
      var ef = edits[i];
      if (skipForm && ef === skipForm) continue;
      var ridEl = ef.querySelector ? ef.querySelector("[name=record_id]") : null;
      var rid = ridEl ? ridEl.value : "";
      if (!rid) continue;
      var det = ef.closest ? ef.closest("details") : null;
      var dirty = !!(forceDirtyForm && ef === forceDirtyForm) || isFormDirty(ef);
      var activeEl = document.activeElement || null;
      var focusName = (activeEl && hasNode(ef, activeEl) && activeEl.name) ? activeEl.name : "";
      if (dirty || (det && det.open) || focusName) {
        var vals = {};
        ["day", "text", "target"].forEach(function(n){
          var inp = ef.querySelector ? ef.querySelector("[name=" + n + "]") : null;
          if (inp) vals[n] = inp.value;
        });
        saved[rid] = {open: !!(det && det.open), dirty: dirty, vals: vals, focusName: focusName};
      }
    }
    return saved;
  }
  function restoreEditStates(holder, saved){
    if (!holder || !holder.querySelectorAll || !saved) return;
    var edits = holder.querySelectorAll("form[data-ops=edit]");
    for (var i = 0; i < edits.length; i++) {
      var ef = edits[i];
      var ridEl = ef.querySelector ? ef.querySelector("[name=record_id]") : null;
      var rid = ridEl ? ridEl.value : "";
      var st = rid && saved[rid];
      if (!st) continue;
      var det = ef.closest ? ef.closest("details") : null;
      if (det && st.open) det.open = true;
      if (st.dirty) {
        for (var k in st.vals) {
          var inp = ef.querySelector ? ef.querySelector("[name=" + k + "]") : null;
          if (inp) inp.value = st.vals[k];
        }
      }
      if (st.focusName) {
        var fInp = ef.querySelector ? ef.querySelector("[name=" + st.focusName + "]") : null;
        if (fInp && fInp.focus) {
          try { fInp.focus({preventScroll: true}); } catch (e) { fInp.focus(); }
        }
      }
    }
  }
  function boxVersions(box){
    if (!box) return {};
    if (!box._deskVersions) {
      var raw = box.getAttribute ? (box.getAttribute("data-desk-versions") || "") : "";
      var parsed = {};
      if (raw) {
        try { parsed = JSON.parse(raw) || {}; } catch (e) { parsed = {}; }
      }
      box._deskVersions = (parsed && typeof parsed === "object") ? parsed : {};
    }
    return box._deskVersions;
  }
  function canApplyHead(box, regions, rev, reqSeq, meta){
    if (!headAccepts(box, regions, rev, reqSeq, meta)) return false;
    meta = meta || {};
    var current = boxVersions(box);
    var incoming = (regions.desk_versions && typeof regions.desk_versions === "object") ? regions.desk_versions : null;
    box._headSlot = box._headSlot || {};
    if (!canApplySlot(box._headSlot, rev, reqSeq, regions.instance)) {
      return false;
    }
    if (meta.action === "desk_code") {
      box._deskVersions = {};
      current = box._deskVersions;
    }
    if (incoming) {
      for (var k in incoming) {
        var v = incoming[k];
        if (typeof v === "number" && (typeof current[k] !== "number" || v > current[k])) {
          current[k] = v;
        }
      }
      if (box.setAttribute) {
        try { box.setAttribute("data-desk-versions", JSON.stringify(current)); } catch (e) {}
      }
    }
    return true;
  }
  // 每轮（一次 applyRegions）只重画一次日程：先整包校验，全部有效区域替换完再调一次；
  // 重画失败不吞错，post() 那边据此说「已保存，日程未更新」并只给「重新读取」。
  function applyRegions(regions, sourceForm, reqSeq, meta){
    lastSchedule = {tried: false, ok: true};
    if (!regions || typeof regions !== "object") return false;
    var rev = typeof regions.revision === "number" ? regions.revision : undefined;
    var forceDirtyForm = meta && meta.forceDirtyForm;
    // —— 整包校验：项目在不在、这一包带的响应版本每个目标收不收。有一样不过，整包一个格子都不落地 ——
    var box = regions.code ? boxByCode(regions.code) : null;
    if (regions.code && !box) return false;
    var secNames = ["node", "metric", "files", "finding"];
    var rowPlan = [];
    if (box && regions.rows && typeof regions.rows === "object") {
      for (var si = 0; si < secNames.length; si++) {
        var secName = secNames[si];
        if (typeof regions.rows[secName] !== "string") continue;
        var planHolder = box.querySelector ? box.querySelector("[data-ops-rows=" + secName + "]") : null;
        if (!planHolder || !("innerHTML" in planHolder)) return false;
        if (!slotAccepts(planHolder, rev, reqSeq, regions.instance)) return false;
        rowPlan.push({sec: secName, holder: planHolder, html: regions.rows[secName]});
      }
    }
    var unlinkedEl = null;
    if (typeof regions.unlinked_tip === "string") {
      var ut = byId("opsUnlinked");
      if (ut && "innerHTML" in ut) {
        if (!slotAccepts(ut, rev, reqSeq, regions.instance)) return false;
        unlinkedEl = ut;
      }
    }
    var headWanted = !!(box && typeof regions.head === "string" && document.createElement);
    // —— 落地：全部有效区域替换完，再一次性重画日程 ——
    var applied = false;
    if (regions.files_column_ready) {
      var fm = byId("opsFilesMissing");
      if (fm && fm.parentNode) { fm.parentNode.removeChild(fm); applied = true; }
    }
    if (unlinkedEl) {
      unlinkedEl.innerHTML = regions.unlinked_tip;
      bindRoot(unlinkedEl);
      applied = true;
    }
    if (rowPlan.length) {
      var findingApplied = false;
      rowPlan.forEach(function(plan){
        if (!canApplySlot(plan.holder, rev, reqSeq, regions.instance)) return;
        var editSaved = snapshotEditStates(plan.holder, sourceForm, forceDirtyForm);
        plan.holder.innerHTML = plan.html;
        bindRoot(plan.holder);
        restoreEditStates(plan.holder, editSaved);
        applied = true;
        if (plan.sec === "finding") findingApplied = true;
      });
      if (findingApplied && typeof regions.rows.finding_count === "number") {
        var ft = box.querySelector ? box.querySelector("span.fold-t") : null;
        if (ft) ft.textContent = "策略记的发现（" + regions.rows.finding_count + " 条）";
      }
    }
    if (headWanted && canApplyHead(box, regions, rev, reqSeq, meta)) {
      var sayNode = byId("say-" + regions.code);
      // D-229: enhancement wraps node/metric .share into left and files .share + findings
      // details.fold into right under .ops-cols. The head refresh boundary is the first
      // direct child that is .share, .ops-cols, or (fallback) .fold; anything between
      // sayNode and that boundary is old header and safe to replace.
      var boundary = null;
      if (sayNode && sayNode.parentNode === box) {
        var kids = box.children || [];
        for (var bi = 0; bi < kids.length; bi++) {
          var ch = kids[bi];
          if (ch === sayNode || !ch.className) continue;
          var cls = " " + ch.className + " ";
          if (cls.indexOf(" share ") >= 0 || cls.indexOf(" ops-cols ") >= 0 || cls.indexOf(" fold ") >= 0) {
            boundary = ch;
            break;
          }
        }
      }
      if (sayNode && boundary && sayNode.parentNode === box && boundary.parentNode === box) {
        var cur = sayNode.nextSibling;
        while (cur && cur !== boundary) {
          var nxt = cur.nextSibling;
          box.removeChild(cur);
          cur = nxt;
        }
        var tmp = document.createElement("div");
        if ("innerHTML" in tmp) {
          tmp.innerHTML = regions.head;
          while (tmp.firstChild) {
            box.insertBefore(tmp.firstChild, boundary);
          }
          bindRoot(box);
          applied = true;
        }
      }
    }
    if (applied) scheduleRefreshOnce();
    return applied;
  }
  // —— applyRegions 用到的三个辅助（放在 applyRegions 后面：单测按 applyRegions 到 setBusy 这段切片取）——
  // 这个槽位会不会收下这一包（纯判断，不改状态）：整包先全部过一遍，全过才落地，旧响应一个格子都不碰。
  function slotAccepts(target, rev, seq, instance){
    if (!target) return false;
    instance = instance || "";
    if ((target._opsInstance || "") !== instance) {
      // 换了实例（或旧版响应没有实例号）：只比浏览器请求序号。
      return !(typeof target._opsSeq === "number" && !(seq > target._opsSeq));
    }
    if (typeof rev === "number") {
      if (typeof target._opsRev === "number" && rev < target._opsRev) return false;
    } else if (typeof seq === "number") {
      if (typeof target._opsSeq === "number" && seq < target._opsSeq) return false;
    }
    return true;
  }
  function headAccepts(box, regions, rev, reqSeq, meta){
    if (!box) return false;
    meta = meta || {};
    var curEpoch = box._headEpoch || 0;
    if (typeof meta.startEpoch === "number" && meta.startEpoch < curEpoch && !meta.isUploadAdvance) {
      return false;
    }
    var incoming = (regions.desk_versions && typeof regions.desk_versions === "object") ? regions.desk_versions : null;
    if (incoming && meta.action !== "desk_code") {
      var current = boxVersions(box);
      for (var name in incoming) {
        var ver = incoming[name];
        if (typeof ver === "number" && typeof current[name] === "number" && ver < current[name]) {
          return false;
        }
      }
    }
    return slotAccepts(box._headSlot || {}, rev, reqSeq, regions.instance);
  }
  var lastSchedule = {tried: false, ok: true};
  function scheduleRefreshOnce(){
    if (lastSchedule.tried) return lastSchedule.ok;
    lastSchedule.tried = true;
    try {
      if (typeof window !== "undefined" && typeof window.bwRefreshOpsSchedule === "function") {
        lastSchedule.ok = window.bwRefreshOpsSchedule() !== false;
      }
    } catch (e) { lastSchedule.ok = false; }
    return lastSchedule.ok;
  }
  function setBusy(form, btn, on){
    if (form) {
      form._opsBusy = on;
      if (form.setAttribute) {
        if (on) form.setAttribute("data-busy", "1");
        else if (form.removeAttribute) form.removeAttribute("data-busy");
      }
    }
    if (btn) {
      if (on) {
        if (!btn._opsW && btn.offsetWidth) btn._opsW = btn.offsetWidth;
        if (btn._opsW && btn.style) btn.style.minWidth = btn._opsW + "px";
      } else if (btn.style) {
        btn.style.minWidth = "";
        btn._opsW = 0;
      }
      btn._opsBusy = on;
      btn.disabled = on;
    }
  }
  function opsStage(out, state){
    if (!out || typeof document === "undefined" || !document.createElement) return { set: function(){}, end: function(){} };
    var slot = null, loader = null, timer = 0, slowTimer = 0;
    try {
      timer = setTimeout(function(){
        timer = 0;
        try {
          slot = document.createElement("span"); slot.className = "bw-loader-slot";
          if (out.insertBefore) out.insertBefore(slot, out.firstChild); else out.appendChild(slot);
          if (typeof window !== "undefined" && window.bwMountLoader) loader = window.bwMountLoader(slot, state || "working");
          slowTimer = setTimeout(function(){
            slowTimer = 0;
            try {
              if (!out.querySelector || !out.querySelector(".ops-slow")) {
                var tail = document.createElement("span"); tail.className = "ops-slow";
                tail.textContent = " 比平时稍久，正在等飞书响应，请勿关页";
                out.appendChild(tail);
              }
            } catch (e) {}
          }, 10000);
        } catch (e) {}
      }, 300);
    } catch (e) {}
    return {
      set: function(s){ if (loader) { try { loader.setState(s); } catch (e) {} } },
      end: function(s){
        if (timer) { clearTimeout(timer); timer = 0; }
        if (slowTimer) { clearTimeout(slowTimer); slowTimer = 0; }
        if (loader) { try { if (s) loader.setState(s); loader.destroy(); } catch (e) {} loader = null; }
        if (slot && slot.parentNode) slot.parentNode.removeChild(slot);
        try { var slowEl = out && out.querySelector ? out.querySelector(".ops-slow") : null;
          if (slowEl && slowEl.parentNode) slowEl.parentNode.removeChild(slowEl); } catch (e) {}
      }
    };
  }
  function placeInPlaceNotice(targetId, code, fallbackOut, text, stay, draftInfo, retryFn, preserveScroll){
    var target = byId(targetId) || fallbackOut || (code && byId("say-" + code)) || top;
    var offer = null, retryBtn = null;
    if (target) {
      openUp(target);
      tell(target, text, "");
      offer = appendDraftOffer(target, draftInfo);
      retryBtn = appendRetryStep(target, retryFn);
      if (!offer && !retryBtn && !stay) mark(target, "ok");
      if (!preserveScroll) show(target, "nearest");
    }
    if (toast) {
      toast.textContent = text;
      mark(toast, (stay || retryBtn) ? "" : "ok");
    }
    return target;
  }
  // 已保存但日程没重画成功（D-233 U2）：明说「已保存，日程未更新」，只给「重新读取」（零写请求，不再重提写操作）。
  function scheduleStaleNotice(target){
    var el = target || top;
    if (!el) return;
    tell(el, "已保存，日程未更新", "error");
    if (toast) { toast.textContent = "已保存，日程未更新"; mark(toast, "error"); }
    appendReread(el);
  }
  function appendReread(el){
    if (!el || !document.createElement) return;
    var btn = document.createElement("button");
    btn.type = "button"; btn.className = "sm"; btn.textContent = "重新读取";
    btn.setAttribute("data-ops-reread", "1");
    btn.addEventListener("click", function(){
      var ok = false;
      try {
        if (typeof window !== "undefined" && typeof window.bwRefreshOpsSchedule === "function") {
          ok = window.bwRefreshOpsSchedule() !== false;
        }
      } catch (e) { ok = false; }
      if (ok) {
        tell(el, "已保存，日程已重新读取", "");
        if (toast) { toast.textContent = "已保存，日程已重新读取"; mark(toast, ""); }
      } else {
        scheduleStaleNotice(el);
      }
    });
    el.appendChild(document.createTextNode(" "));
    el.appendChild(btn);
  }
  function retryPendingUpload(uploadForm){
    if (!uploadForm || uploadForm._opsBusy) return;
    var pending = uploadForm._pending;
    if (pending && pending.row_saved && pending.record_id) {
      var out = uploadForm.querySelector(".out"), btn = uploadForm.querySelector("button[type=submit]");
      var done = (uploadForm.getAttribute && uploadForm.getAttribute("data-done")) || "";
      if (pending.file_stored && !pending.desk_delivered) {
        post("/api/ops/resend", {record_id: pending.record_id}, out, btn, done,
             {form: uploadForm, uploadForm: uploadForm, action: "resend", code: pending.code || codeOf(uploadForm), fp: pending.fp});
        return;
      }
      if (!pending.file_stored && pending.body && uploadFp(uploadForm) !== pending.fp) {
        var resumeBody = {};
        for (var k in pending.body) {
          if (Object.prototype.hasOwnProperty.call(pending.body, k)) resumeBody[k] = pending.body[k];
        }
        resumeBody.resume_record_id = pending.record_id;
        if (pending.desk_delivered) resumeBody.skip_desk = true;
        post("/api/ops/upload", resumeBody, out, btn, done,
             {form: uploadForm, uploadForm: uploadForm, action: "upload", code: pending.code || codeOf(uploadForm), fp: pending.fp});
        return;
      }
    }
    submitUploadForm(uploadForm);
  }
  function post(url, body, out, btn, done, ctx){
    ctx = ctx || {};
    var form = ctx.form || null;
    var action = ctx.action || "";
    var code = ctx.code || codeOf(btn) || codeOf(form) || (body && body.code) || "";
    var targetBox = code ? boxByCode(code) : null;
    var startEpoch = targetBox ? (targetBox._headEpoch || 0) : 0;
    var isHeadWrite = (action === "upload" || action === "resend" || action === "desk_code");
    var reqSeq = ++clientReqSeq;
    var keys = lockKeysFor(action, code, body, form || btn);
    var activeBefore = document.activeElement || null;
    var ownedFocus = !!(activeBefore && (activeBefore === btn || (form && hasNode(form, activeBefore))));
    var sx = typeof window !== "undefined" ? (window.scrollX || 0) : 0;
    var sy = typeof window !== "undefined" ? (window.scrollY || 0) : 0;
    fresh();
    setBusy(form, btn, true);
    if (out) tell(out, "正在提交…", "");
    var stage = out ? opsStage(out, action === "upload" || action === "resend" ? "working" : "working") : null;
    var pending = enqueueSections(keys, function(){
      return fetch(url, {method: "POST", credentials: "same-origin",
        headers: {"X-Panel-Token": token, "X-Ops-Partial": "1", "Content-Type": "application/json"},
        body: JSON.stringify(body)})
      .then(function(r){
        return r.json().catch(function(){ return {}; }).then(function(j){ return {ok: r.ok, status: r.status, j: j || {}}; });
      }).then(function(res){
        var j = res.j || {};
        var rc = (j.receipt && typeof j.receipt === "object") ? j.receipt : null;
        var bizFail = !res.ok || j.ok === false || j.status === "error";
        var activeNow = document.activeElement || null;
        var userMovedFocus = !!(activeNow && activeNow !== document.body && activeNow !== btn && !(form && hasNode(form, activeNow)));
        var anchorTop = (userMovedFocus && activeNow.getBoundingClientRect) ? activeNow.getBoundingClientRect().top : null;
        var committedHeadWrite = isHeadWrite && (!bizFail || !!(rc && (rc.desk_delivered || rc.partial_desk)));
        var applyEpoch = startEpoch;
        if (targetBox && committedHeadWrite) {
          targetBox._headEpoch = (targetBox._headEpoch || 0) + 1;
          applyEpoch = targetBox._headEpoch;
        }
        var uploadForm = (action === "upload" && form) ? form : (ctx.uploadForm || null);
        var curFormFp = uploadForm ? uploadFp(uploadForm) : (form ? formFp(form) : "");
        var formEditedInFlight = !!(ctx.fp && (uploadForm || form) && curFormFp !== ctx.fp);
        var skipEditForm = (!bizFail && !formEditedInFlight) ? form : null;
        var forceDirtyEditForm = (!bizFail && action === "edit" && formEditedInFlight) ? form : null;
        // 失败响应里没有任何已落库的证据（没建行、没存上任何一条）时不拿它去盖现在的画面；
        // 有已落库证据的部分成功（HTTP 400 部分入库、文件存了写作台没收下）照样按版本闸门局部替换。
        var committed = !!(rc && (rc.row_saved || rc.saved || rc.deleted)) ||
          (Array.isArray(j.results) && j.results.some(function(r){ return !!(r && r.saved); }));
        var applied = false;
        if (j.regions && (!bizFail || committed)) {
          applied = applyRegions(j.regions, skipEditForm, reqSeq, {
            action: action,
            startEpoch: applyEpoch,
            isUploadAdvance: committedHeadWrite,
            forceDirtyForm: forceDirtyEditForm
          });
        }
        var retryFn = null;
        var uploadHandled = false;
        var receiptOn = (action === "upload" || action === "resend") ? rc : null;
        if (uploadForm && rc && rc.row_saved && rc.record_id) {
          var unfinished = Array.isArray(rc.unfinished) ? rc.unfinished : [];
          if (unfinished.length === 0) {
            uploadHandled = true;
            if (!ctx.fp || uploadFp(uploadForm) === ctx.fp) {
              resetConfirmedForm(uploadForm, "upload");
            } else {
              uploadForm._pending = null;
            }
          } else {
            uploadHandled = true;
            var fp = ctx.fp || uploadFp(uploadForm);
            var savedBody = (action === "upload" && body && typeof body === "object")
              ? body
              : (uploadForm._pending && uploadForm._pending.fp === fp ? uploadForm._pending.body : null);
            uploadForm._pending = {
              fp: fp,
              body: savedBody,
              code: rc.code || code,
              record_id: rc.record_id,
              row_saved: true,
              file_stored: !!rc.file_stored,
              desk_delivered: !!rc.desk_delivered,
              unfinished: unfinished
            };
            if (rc.desk_outcome !== "denied" && rc.desk_outcome !== "unlinked" && rc.desk_outcome !== "off") {
              retryFn = function(){ retryPendingUpload(uploadForm); };
            }
          }
        } else if (action === "resend" && rc && rc.desk_delivered && rc.code) {
          var upBox = boxByCode(rc.code);
          var upForm = upBox && upBox.querySelector ? upBox.querySelector("form[data-ops=upload]") : null;
          if (upForm && upForm._pending && upForm._pending.record_id === rc.record_id) {
            if (uploadFp(upForm) === upForm._pending.fp) resetConfirmedForm(upForm, "upload");
            else upForm._pending = null;
          }
        }
        if (bizFail) {
          if (!retryFn && uploadForm && uploadForm._pending && uploadForm._pending.row_saved) {
            retryFn = function(){ retryPendingUpload(uploadForm); };
          }
          setBusy(form, btn, false);
          fail(out, j.error || j.message || "没成，稍后再试。", userMovedFocus);
          if (retryFn && out) appendRetryStep(out, retryFn);
          if (receiptOn && out) appendReceiptNotes(out, receiptOn);
          if (applied && lastSchedule.tried && !lastSchedule.ok) scheduleStaleNotice(out || top);
          if (anchorTop !== null && typeof window !== "undefined" && window.scrollBy && activeNow.getBoundingClientRect) {
            var errDelta = activeNow.getBoundingClientRect().top - anchorTop;
            if (Math.abs(errDelta) > 1) {
              try { window.scrollBy({left: 0, top: errDelta, behavior: "instant"}); }
              catch (e) { window.scrollBy(0, errDelta); }
            }
          }
          return;
        }
        var text = j.message || "好了";
        var at = done || (out && out.id) || "";
        var stay = !!j.stay || !!(rc && Array.isArray(rc.unfinished) && rc.unfinished.length > 0);
        // 改了写作台代号、共用同一代号的别的几期头上那句也跟着变：局部回包只重画了这一期，没别的草稿就整页刷新一次。
        var siblingsStale = action === "desk_code" && !!(j.regions && j.regions.siblings_changed);
        var canStayOnPage = !!((j.regions && !siblingsStale) || formEditedInFlight || hasOtherDirtyDrafts(form || btn));
        if (canStayOnPage) {
          if (siblingsStale) text += UP.siblingsStale;
          if (form && action === "add") {
            if (!ctx.fp || formFp(form) === ctx.fp) resetConfirmedForm(form, "add");
          } else if (uploadForm && !uploadHandled && (!rc || !Array.isArray(rc.unfinished) || rc.unfinished.length === 0)) {
            if (!ctx.fp || uploadFp(uploadForm) === ctx.fp) resetConfirmedForm(uploadForm, "upload");
          }
          setBusy(form, btn, false);
          var noticeAt = placeInPlaceNotice(at, code, out, text, stay, j.draft, retryFn, true);
          if (receiptOn) appendReceiptNotes(noticeAt, receiptOn);
          if (applied && lastSchedule.tried && !lastSchedule.ok) scheduleStaleNotice(noticeAt);
          refreshDraftMenu();
          if (userMovedFocus) {
            if (anchorTop !== null && typeof window !== "undefined" && window.scrollBy && activeNow.getBoundingClientRect) {
              var deltaY = activeNow.getBoundingClientRect().top - anchorTop;
              if (Math.abs(deltaY) > 1) {
                try { window.scrollBy({left: 0, top: deltaY, behavior: "instant"}); }
                catch (e) { window.scrollBy(0, deltaY); }
              }
            }
          } else {
            if (typeof window !== "undefined" && window.scrollTo) {
              try { window.scrollTo({left: sx, top: sy, behavior: "instant"}); }
              catch (e) { window.scrollTo(sx, sy); }
            }
            if (ownedFocus) {
              var focusTarget = (activeNow && activeNow !== btn && form && hasNode(form, activeNow))
                ? activeNow
                : ((activeBefore && activeBefore !== btn && hasNode(document.body, activeBefore)) ? activeBefore : null);
              if (!focusTarget && form && action === "add" && form.querySelector) {
                focusTarget = form.querySelector("input[name=text]");
              }
              if (focusTarget && focusTarget.focus) {
                try { focusTarget.focus({preventScroll: true}); } catch (e) { focusTarget.focus(); }
              }
            }
          }
          return;
        }
        var keep = {code: codeOf(btn), text: text};
        if (at) keep.at = at;
        if (j.draft) keep.draft = j.draft;
        if (stay) keep.stay = true;
        if (receiptOn) keep.receipt = {row_saved: !!receiptOn.row_saved, desk_delivered: !!receiptOn.desk_delivered};
        try { remember(keep); } catch (e) {}
        location.reload();
      }).catch(function(){
        // 网络断开：这次有没有写进去说不准 —— 不重发、不给「重试」，只给一个只读核实入口。
        setBusy(form, btn, false);
        fail(out, UP.netUnknown);
        appendVerifyStep(out);
      });
    });
    if (!stage) return pending;
    return pending.then(function(r){ stage.end("done"); return r; }, function(e){ stage.end("error"); throw e; });
  }
  function fields(form){
    var o = {};
    Array.prototype.forEach.call(form.elements || [], function(el){
      if (!el.name || el.type === "file" || el.type === "submit") return;
      if ((el.type === "radio" || el.type === "checkbox") && !el.checked) return;
      o[el.name] = el.value;
    });
    return o;
  }
  // 「选文件」（12-13 夜）：按钮点了去点藏着的文件框；选了以后文件名写在旁边，没选写「还没选文件」。
  // D-233 U3：旁边多一个「清除」（只清文件）；文件和粘贴的文字二选一，先问一句，取消就都留原值。
  function bindUploadForm(form, pickBtn){
    if (!form || form._opsUploadBound) return;
    var input = form.querySelector ? form.querySelector("input[type=file]") : null;
    if (!input) return;
    form._opsUploadBound = true;
    var pasteEl = form.querySelector ? form.querySelector("textarea[name=paste]") : null;
    if (pasteEl && pasteEl._opsPrev === undefined) pasteEl._opsPrev = String(pasteEl.value || "");
    input._opsPrevFiles = chosenFiles(input);
    if (pickBtn) pickBtn.addEventListener("click", function(){ input.click(); });
    input.addEventListener("change", function(){
      var now = chosenFiles(input);
      var pasted = pasteEl ? String(pasteEl.value || "").trim() : "";
      if (!now.length) {
        input._opsPrevFiles = [];
        showFileName(form);
        setFieldErr(form, "file", "");
        return;
      }
      if (pasted) {
        // 粘贴非空时换成文件：先问。取消就把文件框恢复成原来那份，粘贴的字一个字不动。
        bwAskOr(pickBtn || input, {text: UP.exclToFile, ok: UP.useFile, title: UP.exclTitle}, function(){
          if (pasteEl) { pasteEl.value = ""; pasteEl._opsPrev = ""; }
          input._opsPrevFiles = now;
          showFileName(form);
          setFieldErr(form, "paste", "");
        }, function(){
          setChosenFiles(input, input._opsPrevFiles || []);
          showFileName(form);
        });
        return;
      }
      input._opsPrevFiles = now;
      showFileName(form);
      setFieldErr(form, "file", "");
    });
    var clearBtn = form.querySelector ? form.querySelector("button[data-clear-file]") : null;
    if (clearBtn) clearBtn.addEventListener("click", function(){ clearChosenFile(form); });
    if (pasteEl) {
      pasteEl.addEventListener("input", function(){
        if (pasteEl._opsAsking) return;
        var text = String(pasteEl.value || "");
        var hasFile = !!(input.files && input.files[0]);
        if (hasFile && text.trim()) {
          // 已选文件时改成粘贴：先问。取消就恢复粘贴框原来的字，文件留着。
          var before = pasteEl._opsPrev !== undefined ? pasteEl._opsPrev : "";
          pasteEl._opsAsking = true;
          bwAskOr(pickBtn || input, {text: UP.exclToPaste, ok: UP.usePaste, title: UP.exclTitle}, function(){
            pasteEl._opsAsking = false;
            clearChosenFile(form);
            pasteEl._opsPrev = text;
          }, function(){
            pasteEl._opsAsking = false;
            pasteEl.value = before;
            showFileName(form);
          });
          return;
        }
        pasteEl._opsPrev = text;
      });
    }
  }
  Array.prototype.forEach.call(document.querySelectorAll("button[data-pick-file]"), function(b){
    var form = b.closest ? b.closest("form") : null;
    bindUploadForm(form, b);
  });
  // 指标名称（12-13 夜）：框失焦时照 project_notes.auto_metric 的认法看系统数不数得了；数不了就在框下说一句，
  // 猜得出是哪一种的带一个「用「篇数」」按钮，点了把字换进去。
  function plainName(s){
    s = String(s || "");
    if (s.normalize) s = s.normalize("NFKC");
    return s.replace(/\s+/g, "").toLowerCase();
  }
  function dropParen(s){
    var t = s.replace(/\s+$/, "");
    if (t.charAt(t.length - 1) !== ")") return s;
    var depth = 0;
    for (var k = t.length - 1; k >= 0; k--) {
      var c = t.charAt(k);
      if (c === ")") depth += 1;
      else if (c === "(") { depth -= 1; if (depth === 0) return t.slice(0, k); }
    }
    return s;
  }
  function known(name){ return Object.prototype.hasOwnProperty.call(NAME.auto, name) ? NAME.auto[name] : ""; }
  function countsAs(text){
    var raw = String(text || "");
    if (raw.normalize) raw = raw.normalize("NFKC");
    var name = plainName(dropParen(raw.trim()));
    if (!name) return "";
    if (known(name)) return known(name);
    for (var i = 0; i < NAME.suffixes.length; i++) {
      var sfx = NAME.suffixes[i];
      if (name.slice(-sfx.length) === sfx && known(name.slice(0, -sfx.length))) return known(name.slice(0, -sfx.length));
    }
    if (name.slice(-2) === "数量" && known(name.slice(0, -1))) return known(name.slice(0, -1));
    return "";
  }
  function guessOf(text){
    var name = plainName(text);
    for (var i = 0; i < NAME.guesses.length; i++) {
      if (name.indexOf(NAME.guesses[i][0]) >= 0) return NAME.guesses[i][1];
    }
    return "";
  }
  Array.prototype.forEach.call(document.querySelectorAll("input[data-metric-name]"), function(input){
    var hint = input.form ? input.form.querySelector("[data-name-hint]") : null;
    if (!hint) return;
    var shownFor = "";
    function clear(){ hint.textContent = ""; hint.hidden = true; shownFor = ""; }
    input.addEventListener("input", clear);
    input.addEventListener("blur", function(){
      var text = String(input.value || "").trim();
      if (!text || countsAs(text)) { clear(); return; }
      var kind = guessOf(text);
      var said = kind ? NAME.guess.replace("{kind}", kind) : NAME.none;
      // 已经摆着同一句就不重摆：点「用「…」」时按下那一下先让名称框失焦，这里要是把按钮换成新的，
      // 鼠标下面那个旧按钮没了，这一下点击就丢了（名称框又点回来过、没打字再点按钮时）。
      if (!hint.hidden && shownFor === said) return;
      hint.textContent = said;
      if (kind) {
        var use = document.createElement("button");
        use.type = "button"; use.className = "sm"; use.textContent = NAME.use.replace("{kind}", kind);
        // 按下按钮不抢名称框的焦点：不失焦就不走上面那段。
        use.addEventListener("mousedown", function(ev){ ev.preventDefault(); });
        use.addEventListener("click", function(){ input.value = kind; clear(); input.focus(); });
        hint.appendChild(use);
      }
      hint.hidden = false;
      shownFor = said;
    });
  });
  function submitUploadForm(form){
    if (!form || form._opsBusy) return;
    var out = form.querySelector(".out"), btn = form.querySelector("button[type=submit]");
    var body = fields(form);
    var done = (form.getAttribute && form.getAttribute("data-done")) || "";
    var input = form.querySelector("input[type=file]");
    var file = input && input.files && input.files[0];
    var fp = uploadFp(form);
    var pending = form._pending;
    // 行已存、文件已落库、只差送达写作台 —— 重试只走 /api/ops/resend（不重传文件、不重建行）。
    if (pending && pending.fp === fp && pending.row_saved && pending.record_id && pending.file_stored && !pending.desk_delivered) {
      post("/api/ops/resend", {record_id: pending.record_id}, out, btn, done,
           {form: form, uploadForm: form, action: "resend", code: pending.code || body.code, fp: fp});
      return;
    }
    // 无效输入：就地指出具体字段，一个请求都不发。
    if (!validateUpload(form, body, file)) return;
    if (pending && pending.fp === fp && pending.row_saved && pending.record_id && !pending.file_stored) {
      body.resume_record_id = pending.record_id;
      if (pending.desk_delivered) body.skip_desk = true;
    }
    if (!file) {
      post("/api/ops/upload", body, out, btn, done, {form: form, action: "upload", fp: fp});
      return;
    }
    setBusy(form, btn, true);
    var readStage = out ? opsStage(out, "working") : null;
    var reader = new FileReader();
    reader.onload = function(){
      if (readStage) readStage.end("done");
      var s = String(reader.result || "");
      body.filename = file.name;
      body.content_b64 = s.slice(s.indexOf(",") + 1);
      form._opsBusy = false;
      post("/api/ops/upload", body, out, btn, done, {form: form, action: "upload", fp: fp});
    };
    reader.onerror = function(){
      if (readStage) readStage.end("error");
      setBusy(form, btn, false);
      fail(out, "文件没读出来：重新选一次");
    };
    if (out) tell(out, "正在读文件…", "");
    reader.readAsDataURL(file);
  }
  // 行上、页上的按钮：data-out 是没成写在哪，data-done 是成功以后写在哪（不给就和 data-out 一样）。
  function outOf(b){ return byId(b.getAttribute("data-out")); }
  function doneOf(b){ return b.getAttribute("data-done") || b.getAttribute("data-out") || ""; }
  var notesAsk = {
    "": "建「项目要事」表？\n\n建在「搜索指数」表旁边：能看那张表的人就能看这张，不另开权限，群里不会收到通知。",
    "again": "再建一张空的「项目要事」表？\n\n建在「搜索指数」表旁边，之前记的要重记；不另开权限，群里不会收到通知。",
    "both": __BOTH_ASK__
  };
  function bindForm(form){
    if (!form || form._opsBound) return;
    form._opsBound = true;
    snapshotFormBaseline(form);
    form.addEventListener("submit", function(ev){
      ev.preventDefault();
      if (form._opsBusy) return;
      var out = form.querySelector(".out"), btn = form.querySelector("button[type=submit]");
      if (btn && btn._opsBusy) return;
      var action = form.getAttribute("data-ops"), body = fields(form);
      var done = (form.getAttribute("data-done")) || "";
      function goSubmit(){
        if (action === "upload") {
          submitUploadForm(form);
          return;
        }
        post("/api/ops/" + action, body, out, btn, done, {form: form, action: action, fp: formFp(form)});
      }
      if (action === "desk_code") {
        var c = codeOf(form) || body.code || "";
        if (c && isProjectDirty(c, form)) {
          bwAskOr(btn, {text: DIRTY_MSG.desk.replace("{code}", c), ok: "继续切换", title: "未保存的草稿", danger: true}, goSubmit);
          return;
        }
      }
      goSubmit();
    });
  }
  function bindRoot(root){
    if (!root || !root.querySelectorAll) return;
    Array.prototype.forEach.call(root.querySelectorAll("form[data-ops]"), bindForm);
    Array.prototype.forEach.call(root.querySelectorAll("button[data-ops-delete]"), function(b){
      if (b._opsBound) return;
      b._opsBound = true;
      b.addEventListener("click", function(){
        if (b._opsBusy || b.disabled) return;
        var askText = b.getAttribute("data-confirm") || "删掉这一行？";
        function goDelete(){
          post("/api/ops/delete", {record_id: b.getAttribute("data-ops-delete")}, outOf(b), b, doneOf(b), {action: "delete"});
        }
        bwAskOr(b, {text: askText, ok: "删掉这一行", title: "删掉这一行", danger: true, pop: true}, goDelete);
      });
    });
    Array.prototype.forEach.call(root.querySelectorAll("button[data-ops-resend]"), function(b){
      if (b._opsBound) return;
      b._opsBound = true;
      b.addEventListener("click", function(){
        if (b._opsBusy || b.disabled) return;
        post("/api/ops/resend", {record_id: b.getAttribute("data-ops-resend")}, outOf(b), b, doneOf(b), {action: "resend"});
      });
    });
    Array.prototype.forEach.call(root.querySelectorAll("button[data-ops-files-column]"), function(b){
      if (b._opsBound) return;
      b._opsBound = true;
      b.addEventListener("click", function(){
        if (b._opsBusy || b.disabled) return;
        post("/api/ops/files_column", {}, outOf(b), b, doneOf(b), {action: "files_column"});
      });
    });
    Array.prototype.forEach.call(root.querySelectorAll("button[data-notes-create]"), function(b){
      if (b._opsBound) return;
      b._opsBound = true;
      b.addEventListener("click", function(){
        if (b._opsBusy || b.disabled) return;
        var mode = b.getAttribute("data-notes-create") || "";
        var url = mode === "both" ? "/api/ops/tables_create" : "/api/projects/notes_table";
        bwAskOr(b, {text: notesAsk[mode] || notesAsk[""], ok: mode === "both" ? "两张表一起建" : "建表",
                    title: mode === "both" ? "建「搜索指数」和「项目要事」表" : "建「项目要事」表"}, function(){
          post(url, {}, outOf(b), b, "opsSay", {action: "notes_table"});
        });
      });
    });
    Array.prototype.forEach.call(root.querySelectorAll("button[data-ops-draft]"), function(b){
      if (b._opsBound) return;
      b._opsBound = true;
      b.addEventListener("click", function(){
        draftAsk(slotOf(b), b.getAttribute("data-ops-draft"), parseInt(b.getAttribute("data-i") || "0", 10) || 0, false);
      });
    });
    Array.prototype.forEach.call(root.querySelectorAll("form[action=\"/logout\"]"), function(f){
      if (f._opsBound) return;
      f._opsBound = true;
      f.addEventListener("submit", function(ev){
        var codes = dirtyProjectCodes();
        if (!codes.length) return;
        var askText = DIRTY_MSG.logout.replace("{codes}", codes.join("、"));
        if (typeof bwCanAsk !== "function" || !bwCanAsk()) {
          if (!confirm(askText)) ev.preventDefault();
          return;
        }
        ev.preventDefault();
        bwAsk(f, {text: askText, ok: "退出登录", title: "未保存的草稿", danger: true}, function(){
          if (f.requestSubmit) f.requestSubmit(); else if (f.submit) f.submit();
        });
      });
    });
    Array.prototype.forEach.call(root.querySelectorAll("a[href]"), function(a){
      if (a._opsBound) return;
      a._opsBound = true;
      a.addEventListener("click", function(ev){
        var href = a.getAttribute ? (a.getAttribute("href") || "") : "";
        var tgt = a.getAttribute ? (a.getAttribute("target") || "") : "";
        if (!href || tgt === "_blank") return;
        var canDialog = (typeof bwCanAsk === "function" && bwCanAsk());
        function leaveTo(){
          if (href.charAt(0) === "#") { if (location) location.hash = href; }
          else if (location) location.href = href;
        }
        if (href.indexOf("#p-") === 0 || href.indexOf("#up-") === 0) {
          var dest = href.slice(href.indexOf("#up-") === 0 ? 4 : 3);
          try { dest = decodeURIComponent(dest); } catch (e) {}
          var other = dirtyProjectCodes(dest);
          if (!other.length) return;
          var askText = DIRTY_MSG.project.replace("{codes}", other.join("、")).replace("{target}", dest);
          if (!canDialog) {
            if (!confirm(askText)) { ev.preventDefault(); focusFirstDirty(other[0]); }
            return;
          }
          ev.preventDefault();
          bwAsk(a, {text: askText, ok: "切过去", title: "未保存的草稿"}, leaveTo, function(){ focusFirstDirty(other[0]); });
          return;
        }
        if (href.charAt(0) === "#") return;
        var allDirty = dirtyProjectCodes();
        if (!allDirty.length) return;
        var leaveText = DIRTY_MSG.leave.replace("{codes}", allDirty.join("、"));
        if (!canDialog) {
          if (!confirm(leaveText)) ev.preventDefault();
          return;
        }
        ev.preventDefault();
        bwAsk(a, {text: leaveText, ok: "离开这一页", title: "未保存的草稿"}, leaveTo);
      });
    });
  }

  // —— AI 找节点和指标 ——
  function make(tag, cls, text){
    var el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text) el.textContent = text;
    return el;
  }
  function button(cls, text, onClick){
    var b = make("button", cls, text);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }
  function slotOf(el){
    var box = el && el.closest ? el.closest("[data-code]") : null;
    return box ? box.querySelector("[data-draft-slot]") : null;
  }
  function call(url, body){
    return fetch(url, {method: "POST", credentials: "same-origin",
      headers: {"X-Panel-Token": token, "X-Ops-Partial": "1", "Content-Type": "application/json"},
      body: JSON.stringify(body)})
    .then(function(r){
      return r.json().catch(function(){ return {}; }).then(function(j){ return {ok: r.ok, status: r.status, j: j || {}}; });
    });
  }
  // 读：这一块先说正在读（15 秒还没回就说比平时久），回来了摆草稿或那一句话；读的时候同一块不再发第二个。
  function draftAsk(slot, record, i, force){
    if (!slot || slot.getAttribute("aria-busy") === "true") return;
    slot.textContent = "";
    var box = make("div", "share ops-draft"), wait = make("p", "mn-line");
    var waitSlot = make("span", "bw-loader-slot"), waitText = make("span", "", DRAFT.wait);
    wait.appendChild(waitSlot); wait.appendChild(waitText);
    box.appendChild(wait);
    slot.appendChild(box);
    slot.setAttribute("aria-busy", "true");
    var loader = null;
    var loadTimer = setTimeout(function(){
      loadTimer = 0;
      if (typeof window !== "undefined" && typeof window.bwMountLoader === "function") {
        try { loader = window.bwMountLoader(waitSlot, "working"); } catch (e) { loader = null; }
      }
    }, 300);
    var thinkTimer = setTimeout(function(){
      if (loader) { try { loader.setState("thinking"); } catch (e) {} }
    }, 3000);
    function stopLoader(state){
      if (loadTimer) { clearTimeout(loadTimer); loadTimer = 0; }
      if (thinkTimer) { clearTimeout(thinkTimer); thinkTimer = 0; }
      if (loader) { try { if (state) loader.setState(state); loader.destroy(); } catch (e) {} loader = null; }
      if (waitSlot && waitSlot.parentNode) waitSlot.parentNode.removeChild(waitSlot);
    }
    var slow = setTimeout(function(){ waitText.textContent = DRAFT.slow; }, 15000);
    if (slot.scrollIntoView) slot.scrollIntoView({block: "nearest"});
    call("/api/ops/draft", {record: record, i: i, force: !!force})
    .catch(function(){ return {ok: false, j: {status: "error", message: DRAFT.net}}; })
    .then(function(res){
      clearTimeout(slow);
      slot.removeAttribute("aria-busy");
      var j = res.j, ok = res.ok && j.status === "ok";
      stopLoader(ok ? "done" : "error");
      if (ok) draftShow(slot, j, record, i);
      else draftFail(slot, j.message || j.error || DRAFT.net, record, i, j.status);
    });
  }
  // 没读成：那一句留在原处；AI 那边的毛病、网络断了给「再试一次」，读不出字、没接上、次数用完不给。
  function draftFail(slot, text, record, i, status){
    slot.textContent = "";
    var box = make("div", "share ops-draft"), row = make("div", "row");
    box.appendChild(make("p", "mn-line", text));
    if (status !== "unavailable" && status !== "no_text" && status !== "throttled") {
      row.appendChild(button("sm", DRAFT.retry, function(){ draftAsk(slot, record, i, false); }));
    }
    row.appendChild(button("sm", DRAFT.drop, function(){ slot.textContent = ""; }));
    box.appendChild(row);
    slot.appendChild(box);
  }
  function setValue(tr, name, value){
    var el = tr.querySelector("[name=" + name + "]");
    if (!el) return;
    el.value = value || "";
    if (!el.value) el.setAttribute("aria-invalid", "true");     // 文件里没写截止日的指标：一摆出来就标红
    el.addEventListener("input", function(){ if (el.value.trim()) el.removeAttribute("aria-invalid"); });
  }
  function fill(box, part, items, tplId, put){
    var holder = box.querySelector("[data-draft-part=" + part + "]");
    if (!items.length) { holder.parentNode.removeChild(holder); return; }
    var body = holder.querySelector("tbody"), tpl = document.getElementById(tplId);
    items.forEach(function(item){
      var tr = tpl.content.firstElementChild.cloneNode(true);
      put(tr, item);
      var quote = tr.querySelector("[data-quote]");
      if (quote && item.quote) quote.textContent = DRAFT.quote + item.quote;
      body.appendChild(tr);
    });
  }
  function draftShow(slot, j, record, i){
    slot.textContent = "";
    var tpl = document.getElementById("opsDraftTpl");
    var box = tpl.content.firstElementChild.cloneNode(true);
    var nodes = j.nodes || [], metrics = j.metrics || [];
    box.querySelector("[data-draft-say]").textContent = j.message || "";
    fill(box, "nodes", nodes, "opsDraftNode", function(tr, item){
      setValue(tr, "day", item.day);
      setValue(tr, "text", item.text);
    });
    fill(box, "metrics", metrics, "opsDraftMetric", function(tr, item){
      setValue(tr, "text", item.text);
      setValue(tr, "target", item.target);
      setValue(tr, "day", item.day);
    });
    var save = box.querySelector("[data-draft-save]");
    if (!nodes.length && !metrics.length) save.hidden = true;
    else save.addEventListener("click", function(){ draftSave(box, save); });
    box.querySelector("[data-draft-close]").addEventListener("click", function(){
      if (slot.getAttribute("aria-busy") === "true") return;                // 正在存：不让拿掉
      slot.textContent = "";
    });
    box.querySelector("[data-draft-again]").addEventListener("click", function(){ draftAsk(slot, record, i, true); });
    slot.appendChild(box);
  }
  function draftRowFp(tr){
    if (!tr || !tr.querySelector) return "";
    var tick = tr.querySelector("input[type=checkbox]");
    var vals = [tick && tick.checked ? "1" : "0"];
    ["day", "text", "target"].forEach(function(name){
      var el = tr.querySelector("[name=" + name + "]");
      vals.push(el ? String(el.value || "") : "");
    });
    return vals.join("\u001f");
  }
  function pruneEmptyDraftParts(box){
    if (!box || !box.querySelectorAll) return;
    Array.prototype.forEach.call(box.querySelectorAll("[data-draft-part]"), function(part){
      if (!part.querySelector("tr[data-kind]") && part.parentNode) part.parentNode.removeChild(part);
    });
  }
  // 存：只交勾上的；要填的格子（指标的截止日、目标，事项、内容）空着就标红、不发。全存上了局部更新对应表；
  // 没全存上的（含 HTTP 200 半成功或 HTTP 400 部分入库回执）：已存的那几行当场拿掉并刷新表格，没存上的留着、后面写原因。
  function draftSave(box, save){
    var slot = box.parentNode;
    if (box._savingInFlight) return;
    var out = box.querySelector(".out"), picked = [], pickedFps = [], unpicked = [], items = [], missing = 0;
    Array.prototype.forEach.call(box.querySelectorAll("tr[data-kind]"), function(tr){
      var tick = tr.querySelector("input[type=checkbox]");
      if (!tick || !tick.checked) {
        unpicked.push({tr: tr, fp: draftRowFp(tr)});
        return;
      }
      var item = {kind: tr.getAttribute("data-kind")};
      ["day", "text", "target"].forEach(function(name){
        var el = tr.querySelector("[name=" + name + "]");
        if (!el) return;
        item[name] = String(el.value || "").trim();
        if (item[name]) el.removeAttribute("aria-invalid");
        else { el.setAttribute("aria-invalid", "true"); missing += 1; }
      });
      picked.push(tr);
      pickedFps.push(draftRowFp(tr));
      items.push(item);
    });
    if (!items.length) { out.textContent = DRAFT.unpicked; return; }
    if (missing) { out.textContent = DRAFT.missing; return; }
    var code = codeOf(box);
    fresh();
    var others = [box.querySelector("[data-draft-again]"), box.querySelector("[data-draft-close]")];
    function lock(on){
      box._savingInFlight = on;
      save.disabled = on;
      others.forEach(function(b){ if (b) b.disabled = on; });
      picked.forEach(function(tr){
        if (!tr || !tr.querySelectorAll) return;
        Array.prototype.forEach.call(tr.querySelectorAll("input"), function(inp){ inp.disabled = on; });
      });
      if (!slot) return;
      if (on) slot.setAttribute("aria-busy", "true"); else slot.removeAttribute("aria-busy");
    }
    lock(true);
    out.textContent = DRAFT.saving;
    var reqSeq = ++clientReqSeq;
    var keys = lockKeysFor("add_many", code, {items: items}, box);
    enqueueSections(keys, function(){
      return call("/api/ops/add_many", {code: code, items: items})
      .then(function(res){
        box._savingInFlight = false;
        var j = res.j || {};
        var savedSome = Array.isArray(j.results) && j.results.some(function(r){ return !!(r && r.saved); });
        if (j.regions && (res.ok || savedSome)) applyRegions(j.regions, box, reqSeq);
        var unpickedTouched = unpicked.some(function(u){ return draftRowFp(u.tr) !== u.fp; });
        var pickedTouched = picked.some(function(tr, k){ return draftRowFp(tr) !== pickedFps[k]; });
        var draftEditedInFlight = unpickedTouched || pickedTouched;
        if (res.ok && j.ok) {
          if (draftEditedInFlight) {
            picked.forEach(function(tr, k){
              if (draftRowFp(tr) === pickedFps[k] && tr.parentNode) tr.parentNode.removeChild(tr);
            });
            pruneEmptyDraftParts(box);
            lock(false);
            if (slot && !box.querySelector("tr[data-kind]")) slot.textContent = "";
            placeInPlaceNotice("out-" + code + "-draft", code, null, j.message || "好了", false, null, null, true);
            refreshDraftMenu();
            return;
          }
          if (j.regions || hasOtherDirtyDrafts(box)) {
            lock(false);
            if (slot) slot.textContent = "";
            placeInPlaceNotice("out-" + code + "-draft", code, null, j.message || "好了", false, null, null, true);
            refreshDraftMenu();
            return;
          }
          // 兼容无局部片段且无旁路草稿时的回退刷新。
          try { remember({code: code, text: j.message || "好了", at: "out-" + code + "-draft"}); } catch (e) {}
          location.reload();
          return;
        }
        lock(false);
        var results = Array.isArray(j.results) ? j.results : [];
        picked.forEach(function(tr, k){
          var r = results[k] || {}, err = tr.querySelector("[data-draft-err]");
          if (r.saved && draftRowFp(tr) === pickedFps[k] && tr.parentNode) { tr.parentNode.removeChild(tr); return; }
          if (err) err.textContent = r.error || "";
        });
        pruneEmptyDraftParts(box);
        out.textContent = j.message || j.error || DRAFT.net;
        mark(out, "error");
        refreshDraftMenu();
      }).catch(function(){
        lock(false);
        out.textContent = DRAFT.net;
        mark(out, "error");
      });
    });
  }

  // 只切换可见项目，不替换表单，文件框和未完成步骤仍是原来的 DOM。
  var opsSideRefs = null;
  // 侧栏「!」只读项目头上的结构化属性 data-ops-link（服务端 link_state()，和页头提示卡同一个口径；D-233 U2 不扫文案）：
  // none 还没对上 / unlisted 对上的代号写作台代号表里没有 → 亮；unread 这次没读到代号表 → 只有压根没对上的亮（照旧）。
  var OPS_SIDE_WARN = {none: "还没对上写作台代号", unlisted: "写作台的代号表里没有对上的那个代号"};
  function opsUnlinkedWhy(code){
    var box = boxByCode(code);
    var st = box && box.querySelector ? box.querySelector("[data-ops-state]") : null;
    if (!st || !st.getAttribute) return "";
    var s = st.getAttribute("data-ops-link") || "";
    if (s === "unread" && st.getAttribute("data-ops-linked") === "0") s = "none";
    return OPS_SIDE_WARN[s] || "";
  }
  function setSideWarn(w, code){
    var why = opsUnlinkedWhy(code);
    w.textContent = why ? "!" : "";
    if (why) { w.setAttribute("title", why); w.setAttribute("aria-label", why); w.setAttribute("role", "img"); }
    else { w.removeAttribute("title"); w.removeAttribute("aria-label"); w.removeAttribute("role"); }
  }
  function opsSideIcon(){
    return '<svg class="icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 4h4l1.5 2H14v7H2z"/></svg>';
  }
  function buildOpsSide(select, opts){
    var mount = byId("opsSideMount");
    if (!mount || !mount.appendChild || opsSideRefs) return;
    var nav = document.createElement("nav");
    nav.id = "opsSideNav";
    nav.setAttribute("aria-label", "运营项目导航");
    var grp = document.createElement("div");
    grp.className = "grp";
    grp.textContent = "项目切换";
    nav.appendChild(grp);
    function mk(code, label, count){
      var a = document.createElement("a");
      a.href = code ? "#p-" + code : "#opsJump";
      a.setAttribute("data-side-code", code);
      a.innerHTML = opsSideIcon();
      var sp = document.createElement("span");
      sp.textContent = label;
      a.appendChild(sp);
      if (count !== null && count !== undefined) {
        var c = document.createElement("span");
        c.className = "cnt";
        c.textContent = String(count);
        a.appendChild(c);
      } else {
        var w = document.createElement("span");
        w.className = "side-warn";
        setSideWarn(w, code);
        a.appendChild(w);
        var d = document.createElement("span");
        d.className = "side-draft";
        d.textContent = "";
        a.appendChild(d);
      }
      a.addEventListener("click", function(ev){
        if (ev && ev.preventDefault) ev.preventDefault();
        select.value = code || "";
        if (select.dispatchEvent && typeof Event !== "undefined") {
          try { select.dispatchEvent(new Event("change")); } catch (e) {}
        }
      });
      nav.appendChild(a);
      return a;
    }
    opsSideRefs = {nav: nav, opts: opts, links: {}, all: mk("", "全部项目", opts.length)};
    opts.forEach(function(o){
      var a = mk(o.value, o.value, null);
      opsSideRefs.links[o.value] = {el: a,
        draft: a.querySelector ? a.querySelector(".side-draft") : null,
        warn: a.querySelector ? a.querySelector(".side-warn") : null};
    });
    mount.appendChild(nav);
  }
  function syncOpsSide(){
    if (!opsSideRefs) return;
    var select = byId("opsProject");
    var cur = select ? select.value : "";
    opsSideRefs.all.className = cur ? "" : "on";
    Object.keys(opsSideRefs.links).forEach(function(code){
      var ref = opsSideRefs.links[code];
      ref.el.className = code === cur ? "on" : "";
      if (ref.draft) ref.draft.textContent = isProjectDirty(code) ? "未存" : "";
      if (ref.warn) setSideWarn(ref.warn, code);
    });
  }
  function setupProjectJump(){
    var nav = byId("opsJump"), select = byId("opsProject");
    if (!nav || !select || !select.options || !nav.querySelectorAll) return;
    var opts = Array.from(select.options).filter(function(o){ return o.value; });
    var buttons = Array.from(nav.querySelectorAll("[data-part]"));
    buildOpsSide(select, opts);
    function noteDrafts(){
      opts.forEach(function(o){
        var label = o.value + (isProjectDirty(o.value) ? " · 未保存" : "");
        if (o.textContent !== label) o.textContent = label;
      });
      syncOpsSide();
    }
    refreshDraftMenu = noteDrafts;
    function pick(code){
      if (code && !boxByCode(code)) return;
      select.value = code;
      opts.forEach(function(o){
        boxByCode(o.value).closest(".ops-project").hidden = !!code && o.value !== code;
      });
      nav.querySelector(".jump-links").hidden = !code;
      byId("opsCount").textContent = code ? (select.selectedIndex + 1) + " / " + opts.length : opts.length + " 个项目";
      buttons.forEach(function(b){ b.setAttribute("aria-pressed", String(b.dataset.part === "head")); });
      noteDrafts();
      syncOpsSide();
    }
    function followHash(){
      var id;
      try { id = decodeURIComponent(location.hash.slice(1)); } catch(e){ return; }
      var target = byId(id);
      if (!target || !/^(p|up)-/.test(id)) return;
      pick(id.slice(id.indexOf("-") + 1));
      target.scrollIntoView({block:"start"});
    }
    select.addEventListener("change", function(){
      pick(select.value);
      var id = select.value ? "p-" + select.value : "opsJump";
      history.replaceState(null, "", "#" + encodeURIComponent(id));
      (select.value ? byId(id) : nav).scrollIntoView({block:"start"});
    });
    buttons.forEach(function(b){
      b.addEventListener("click", function(){
        var box = boxByCode(select.value), part = b.dataset.part;
        if (!box) return;
        var rows = box.querySelector("[data-ops-rows=" + part + "]");
        var section = rows ? rows.parentElement : byId("p-" + select.value);
        if (part === "finding") {
          section = section.closest("details");
          section.open = true;
        }
        buttons.forEach(function(btn){ btn.setAttribute("aria-pressed", String(b === btn)); });
        section.scrollIntoView({block:"start"});
        section.setAttribute("tabindex", "-1");
        section.focus({preventScroll:true});
      });
    });
    if (typeof window !== "undefined") {
      window.__opsBridge = { isProjectDirty: isProjectDirty, switchProject: pick,
        getSelect: function(){ return select; }, dirtyMsg: DIRTY_MSG };
    }
    window.addEventListener("hashchange", followHash);
    document.addEventListener("click", function(e){
      var a = e.target.closest("a[href^='#']");
      if (a && !e.defaultPrevented && a.hash === location.hash) followHash();
    });
    // 当前项目有未保存内容时直接显示，其他项目等打开菜单再检查。
    function noteCurrent(ev){
      var o = select.options[select.selectedIndex];
      if (!o || !o.value || codeOf(ev.target) !== o.value) return;
      var label = o.value + (isProjectDirty(o.value) ? " · 未保存" : "");
      if (o.textContent !== label) o.textContent = label;
      syncOpsSide();
    }
    document.addEventListener("input", noteCurrent);
    document.addEventListener("change", noteCurrent);
    select.addEventListener("focus", noteDrafts);
    select.addEventListener("pointerdown", noteDrafts);
    nav.hidden = false;
    if (kept && kept.code && boxByCode(kept.code)) pick(kept.code);
    else { pick(select.value); followHash(); }
  }
  bindRoot(document);
  setupProjectJump();
  syncOpsSide();
  if (typeof window !== "undefined" && window.addEventListener) {
    window.addEventListener("beforeunload", function(ev){
      if (dirtyProjectCodes().length) {
        ev.preventDefault();
        ev.returnValue = "";
      }
    });
    window.addEventListener("focusin", function(ev){
      var c = codeOf(ev && ev.target);
      if (!c || c === activeCode) return;
      activeCode = c;
      var other = dirtyProjectCodes(c);
      if (other.length && toast && !toast.textContent) {
        toast.textContent = DIRTY_MSG.remind.replace("{codes}", other.join("、"));
        mark(toast, "");
      }
    });
  }
})();
""".replace("__DRAFT_TEXT__", _DRAFT_TEXT).replace("__NAME_TEXT__", _NAME_TEXT).replace(
    "__UPLOAD_TEXT__", _UPLOAD_TEXT).replace(
    "__BOTH_ASK__", json.dumps(BOTH_ASK, ensure_ascii=False).replace("<", "\\u003c"))
