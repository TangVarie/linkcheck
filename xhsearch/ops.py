"""运营面板（/ops，2026-12-11 加）：运营在这一页上记节点、指标，上传方向、知识文件，不用打开「项目要事」表。

页面在 ops_view.py，路由在 panel.py，交给写作台的那一步在 ops_desk.py。这里是两样东西：

* **表单校验的纯函数**（`check_*`、`parse_add`、`parse_edit`、`parse_upload`）：日期认得出、类别对、代号是面板上的、
  目标写了、字数不超。错了抛 `Invalid`（面板回 400 和这一句）。
* **`Ops`**：真去写「项目要事」表（batch_create / batch_update / delete_record），上传时把原文件传进飞书当附件、
  再交给写作台；写成功以后当场重读这张表（`manual_numbers.Feed.notes_reload`），局部回包（`_render_regions`，页面先就地
  换掉那几块）和兜底的整页刷新都是新的样子；重读没成时局部回包不画表格（`NOTES_STALE`）。
  飞书那一步失败抛 `Failed`（面板回 502 和这一句）。

上传按顺序走五步（每一步失败都有一句看得懂的话）：核文件 → 原文件传进飞书拿 file_token（失败不挡）→
在表里建一行（失败就整个算失败，不交给写作台）→ 交给写作台 → 回写作台那句话。

## 写作台代号（12-11 晚加）

面板上的项目代号是项目名第一个 `_ - 空格 ·` 前面那一段（period_check.project_code），项目名没有分隔符的（全中文、
「DEMOX第一期」）代号就是整个名字；写作台只认 `[A-Z0-9]{1,32}` 的代号。所以每个面板代号另有一个**写作台代号**
（`link_of`）：① 人在运营面板上对上的（存在「面板设置」`ops.desk_codes`：{面板代号: 写作台代号}，`link` 写）；
② 没对上过、面板代号本身就是大写字母和数字的，就用它；③ 都不是 = 还没对上。交文件、「重新交给写作台」、读整理结果
都按写作台代号问写作台；还没对上的根本不问（文件照存，说一句先对上）。几个面板代号对上同一个写作台代号的，读整理结果
只问一次。没对上的给一个建议（`suggest_desk_code`，只建议、从不自己存）。「项目要事」表、策略面板照旧用面板代号。

**日志只打写作台那种代号（大写字母、数字）、字节数、状态**：文件内容、文件名、一句话说明、表里的字一个都不打；
面板代号是中文项目名的也不打（`_log_code`）。

## AI 找节点和指标（12-11 晚加，模型那一头在 ops_ai.py）

`draft`（POST /api/ops/draft `{record, i}`）：这一行（只认「项目要事」表里的方向 / 知识行）第 i 个原文件照
「重新交给写作台」那样从飞书取回来 → 读成字（.md / .txt / .docx 本地读，.pdf 交写作台读）→ 问 AI → 回草稿，**不存**。
没配 `DEEPSEEK_API_KEY`（`ai` 是 None）回 unavailable，不去飞书取文件。日志一行：写作台代号或「-」、字数、
几个节点几个指标几条对不上、状态。
`add_many`（POST /api/ops/add_many `{code, items}`）：人勾好、改好的那几条一次交过来（最多 30 条）。每条照「加一条」
的规矩先核（指标的截止日空着不收），有一条不对就一条都不写、说清是哪几条；都对了一条条写（和「加一条」同一个写法），
飞书报错就停下、说清哪几条没存上；写进去至少一条就重读一次表。
"""

from __future__ import annotations

import base64
import binascii
import concurrent.futures
import re
import secrets
import threading
import urllib.parse
from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Optional

from . import feishu, ops_ai, ops_desk, panel_settings, period_check, project_notes as pn

MAX_TEXT = 200                       # 节点事项、指标名称、发现
MAX_NOTE = 100                       # 方向、知识的一句话说明
MAX_TARGET = 20
MAX_LINK = 1000
MAX_DAY = 20
MAX_FILE_BYTES = 10 * 1024 * 1024    # 解码以后
MAX_PASTE_CHARS = 40000              # 写作台一次最多收 4 万字
UPLOAD_BODY_BYTES = 15 * 1024 * 1024  # 只有上传这一个路由放宽到这么大（base64 多三分之一）
EXTENSIONS = (".pdf", ".docx", ".md", ".txt")
MAX_FILENAME = 120
FILE_KINDS = (pn.DIRECTION, pn.KNOWLEDGE)
# 「加一条」能加的三类（方向、知识走上传）。
ADD_KINDS = (pn.NODE, pn.METRIC, pn.FINDING)
# AI 草稿一次存进表的两类、最多几条（节点、指标各最多 15 条）。
DRAFT_KINDS = (pn.NODE, pn.METRIC)
MAX_BATCH = 30
EDIT_KINDS = (pn.NODE, pn.METRIC, pn.DIRECTION, pn.KNOWLEDGE)

# 写作台那一步的几句（页面原样显示，浏览器那边用 textContent，不当 HTML）。
# 页面上「后台」一律叫「写作台」（12-12 界面小改排期第 10 行）；写作台回的原话里的「后台」也换掉（`desk_words`）。
DESK_OFF = "文件已存，写作台还没接上，这次不会整理成背景卡"
# 交给写作台算「交上了」的两种（页面上那句话成功的样子、几秒后淡出）；别的都带 stay 留着。
DELIVERED = (ops_desk.QUEUED, ops_desk.DUPLICATE)
DESK_FAILED = "文件已存，交给写作台没成功：过几分钟在这一行点「重新交给写作台」"
DESK_FAILED_NO_FILE = "这一行记下了，但原文件没存进飞书、交给写作台也没成功：过几分钟重新上传一次"
DESK_DONE = "已交给写作台，几分钟后整理成背景卡，在这个项目顶上看"
# 写作台回 401 / 404（12-13 加）：重交没用，要 owner 核对两边的设置；不在页面上写变量名。
DESK_DENIED = ("文件已存，但写作台不认运营面板的钥匙（或者还没开这个接口）：重交没用，截图发 owner；"
               "owner 说修好了以后在这一行点「重新交给写作台」")
DESK_DENIED_NO_FILE = ("这一行记下了，但原文件没存进飞书；写作台也不认运营面板的钥匙（或者还没开这个接口）："
                       "截图发 owner，owner 说修好了以后重新上传一次")
# 写作台 5xx 时说了一句的（比如这会儿读不了库、背景卡表还没建），把那一句给人看（12-13 加）。
DESK_SAID = "文件已存，写作台这次没收：{said}"
DESK_SAID_NO_FILE = "这一行记下了，但原文件没存进飞书；写作台这次也没收：{said}"
DESK_SAID_TAIL = "（文件不用重传，好了以后在这一行点「重新交给写作台」）"
RESEND_HINT = "在这一行点「重新交给写作台」"
FILE_NOT_STORED = "原文件没存进飞书（这一行照样记下了）"
NO_FILES_COLUMN = "表里缺「附件」列，原文件没存进飞书：先在这一页点「补上「附件」列」"
ROW_FAILED = "这一行没写进「项目要事」表（飞书报错 {code}），文件没交给写作台：过一会儿再传一次"
WRITE_FAILED = "没写进「项目要事」表（飞书报错 {code}）：过一会儿再试"
DOWNLOAD_FAILED = "原文件没从飞书取回来（飞书报错 {code}）：过几分钟再点一次"
NOT_READY = "「项目要事」表还没读到，过几秒刷新再试"
NO_TABLE = "「项目要事」表还没建：先点「建「项目要事」表」"
NO_ROW = "这一行找不到了（可能刚被删了）：刷新页面再试"
NO_PROJECTS = "面板还没读到项目列表，过几秒刷新再试"
# 写进表了、但写完重读「项目要事」表没成（飞书限频、超时）：局部回包不拿写之前那份画表格（刚加的行不出现、删掉的
# 又回来），页面上的表格先不动，回执后面接这一句（`_render_regions` 的 stale）。
NOTES_STALE = "（表里已经写好；下面的表格这次没重读成，1 分钟后刷新再看，别重复提交）"
DESK_NOT_CONNECTED = "写作台还没接上：文件已存，接上以后在这一行再点一次「重新交给写作台」（不用重新上传）"
# 写作台代号（见模块说明）。
DESK_CODES_KEY = panel_settings.KEY_DESK_CODES
DESK_CODE = ops_desk.DESK_CODE
NOT_LINKED = "文件已存。这个项目还没对上写作台代号，在这一块上面选好代号，再在这一行点「重新交给写作台」。"
NOT_LINKED_NO_FILE = ("这一行记下了，但原文件没存进飞书；这个项目也还没对上写作台代号："
                      "在这一块上面选好代号，再重新上传一次。")
CODES_UNREAD = "这次没读到写作台的代号表：过一会儿刷新再选"
CODE_NOT_LISTED = "写作台的代号表里没有「{code}」：从下拉里选一个"
CODE_BAD = "写作台代号只有大写字母和数字：从下拉里选一个"
LINK_NO_DESK = "写作台还没接上，没法对写作台代号"
LINKED = "对上了：{code}"
UNLINKED = "解除了"
LINK_FAILED = "没存上（飞书报错 {code}）：过一会儿再试"
# AI 找节点和指标、把勾上的存进表（12-11 晚加，见模块说明最后一节）。
DRAFT_NOT_FILE = "只有方向、知识的文件能让 AI 读"
DRAFT_NO_FILE = "这一行没有这个文件：刷新页面再试"
BATCH_EMPTY = "一条都没勾上：勾上要存的那几条再点"
BATCH_TOO_MANY = "一次最多存 {max} 条，现在 {n} 条：分两次存"
BATCH_BAD = "有 {n} 条要先改好（标出来了），这一次一条都还没存"
BATCH_NO_DEADLINE = "截止日空着：填上再存"
BATCH_ITEM_BAD = "这一条读不懂：删掉重新读一遍"
BATCH_SAVED = "存进表了：{what}。"
BATCH_PARTIAL = "存了 {saved} 条；{failed} 条没存上（标出来了），过一会儿再点「把勾上的存进表」。"
BATCH_NONE = "一条都没存上（飞书报错 {code}）：过一会儿再点「把勾上的存进表」。"
BATCH_NOT_TRIED = "前面一条没写进去，这一条先没存"
# 建议时比项目名、写作台项目名前面一样的那一段：去掉这几样再比，至少 2 个字才算。
_FOLD_DROP = re.compile(r"[_\-·\s]")
SUGGEST_MIN = 2


RESUME_CODE_MISMATCH = "跨项目的草稿不能混着续传"
RESUME_NOT_FILE = "只有方向、知识的行能续传"


class Invalid(ValueError):
    """表单不对：面板回 400 和这一句。`results`（只有 add_many 带）是每一条的结果，面板照原样放进回包。"""

    def __init__(self, message: str, *, results: Optional[list] = None,
                 receipt: Optional[dict] = None, regions: Optional[dict] = None):
        super().__init__(message)
        self.results = results
        self.receipt = receipt
        self.regions = regions


class Failed(RuntimeError):
    """飞书那一步没成：面板回 502 和这一句。"""


@dataclass(frozen=True)
class Upload:
    code: str
    kind: str
    day: date
    note: str
    filename: str
    data: bytes


@dataclass(frozen=True)
class Link:
    """一个面板代号对上的写作台代号。`desk_code` 空 = 还没对上；`explicit` = 人在运营面板上对上的（存在「面板设置」，
    能「解除」），False 而 `desk_code` 不空 = 面板代号本身就是写作台那种代号，自动认的。"""

    desk_code: str = ""
    explicit: bool = False


@dataclass(frozen=True)
class DeskView:
    """运营面板一页要的写作台那一份（`Ops.desk_view`）：每个面板代号对上的（{面板代号: Link}）、写作台的代号表
    （[ops_desk.DeskCode, …]，None = 这次没读到）、整理结果（{面板代号: DeskStatus}，只有对上了的）。"""

    links: dict
    codes: Optional[list]
    statuses: dict
    denied: bool = False         # 写作台最近一次回 401 / 404（钥匙不对、没开这个接口），页头说一句（12-13 加）


# ---------- 写作台代号（纯函数）----------


def clean_links(raw: Any) -> dict:
    """「面板设置」`ops.desk_codes` 那一格 → {面板代号: 写作台代号}。形状不对的条目不要（被人手改坏了也不抛）。"""
    if not isinstance(raw, dict):
        return {}
    return {key: value for key, value in raw.items()
            if isinstance(key, str) and key and isinstance(value, str) and DESK_CODE.fullmatch(value)}


# 叫人「找工程 / 找技术」的那半句，换到下一个标点为止（「找技术配一下」「找工程师」整段换，不留「配一下」「师」）。
_ASK_ENGINEER = re.compile(r"找(?:工程|技术)[^，。；：！？、,.;:!?\n（）()「」]*")


def desk_words(text: str) -> str:
    """写作台回的原话（「已交给后台：1 个写作台项目，几分钟后整理好」）照原样上页面，只把「后台」「后台 AI」换成
    「写作台」：运营面板上同一个东西只有一个叫法（12-12 界面小改排期第 10 行）。叫人「找工程」「找技术」的换成
    「截图发 owner」（第二轮：团队里没有技术，整套系统只有 owner 一个人维护；写作台「背景卡表还没建，找工程」就是这种）。"""
    text = (text or "").replace("交给了后台", "交上去了")      # 「1 个写作台项目交给了后台」→「…交上去了」
    text = _ASK_ENGINEER.sub("截图发 owner", text)
    return text.replace("后台 AI ", "写作台").replace("后台 AI", "写作台").replace("后台", "写作台")


def _no_reupload(text: str, stored: bool) -> str:
    """写作台那句话叫人「重新上传一次」的，原文件已经存进飞书时改成在这一行点「重新交给写作台」：重新上传会在表里
    多记一行（12-13 加）。"""
    return text.replace("重新上传一次", RESEND_HINT) if stored else text


def link_of(code: str, mapping: dict) -> Link:
    """面板代号 → 写作台代号：人对上的 > 面板代号本身就是大写字母和数字的 > 还没对上。人对上的那个写作台这次没列出来
    也照用（交上去写作台自己说对不对）。"""
    if code in mapping:
        return Link(mapping[code], True)
    if DESK_CODE.fullmatch(code or ""):
        return Link(code, False)
    return Link()


def _fold(text: Any) -> str:
    return _FOLD_DROP.sub("", period_check._nfkc(text)).casefold()


def _common(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def suggest_desk_code(code: str, labels, desk_codes) -> Optional["ops_desk.DeskCode"]:
    """还没对上的面板代号，建议对上写作台哪个代号（最多一个，没有像的回 None）。**纯函数**，只建议、从不自己存。

    ① 面板代号或它的哪个项目名以写作台代号开头（全角半角、大小写不算）：最像，写作台代号长的在前；
    ② 不然比项目名和这个写作台代号下的写作台项目名开头一样的那一段（全角半角、大小写不算，去掉 `_ - · 空格`），
       至少 2 个字，长的在前。同样像的，写作台项目少的在前，再按写作台给的先后。"""
    heads = [period_check._nfkc(code).strip().casefold()]
    heads += [period_check._nfkc(label).strip().casefold() for label in labels or ()]
    folded = [_fold(label) for label in labels or ()]
    best, best_key = None, None
    for index, entry in enumerate(desk_codes or ()):
        mark = entry.code.casefold()
        if any(head.startswith(mark) for head in heads):
            key = (2, len(mark), -len(entry.projects), -index)
        else:
            longest = max((_common(label, _fold(name)) for label in folded for name in entry.projects), default=0)
            if longest < SUGGEST_MIN:
                continue
            key = (1, longest, -len(entry.projects), -index)
        if best_key is None or key > best_key:
            best, best_key = entry, key
    return best


def _log_code(code: str) -> str:
    """日志里的代号：大写字母、数字的照打（写作台那种代号），中文项目名一个字不打（那就是项目的真名）。"""
    return code if DESK_CODE.fullmatch(code or "") else "（中文代号）"


# ---------- 校验（纯函数）----------


def _str(payload: dict, key: str) -> str:
    value = payload.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise Invalid(f"{key} 要是文字")
    return value.strip()


def _siblings_changed(code: str, codes, old_map: dict, new_map: dict) -> bool:
    """`code` 对上的写作台代号从 old_map 换到 new_map 以后，面板上有没有别的项目原来或现在和它对上同一个写作台代号
    （那几期头上「两边看到的是同一张背景卡」那句要跟着变）。没换（同一个代号）回 False。"""
    old_desk, new_desk = link_of(code, old_map).desk_code, link_of(code, new_map).desk_code
    if old_desk == new_desk:
        return False
    touched = {d for d in (old_desk, new_desk) if d}
    return any(link_of(other, new_map).desk_code in touched for other in codes if other != code)


def codes_on_panel(labels) -> list:
    """面板上的项目代号，面板顺序（结案的表不在 labels 里，只属于它们的代号自然不列）。"""
    return list(period_check.codes_of(labels))


def check_code(raw: Any, codes) -> str:
    code = period_check.normalize_code(raw if isinstance(raw, str) else "")
    if not code:
        raise Invalid("项目代号空着")
    if code not in codes:
        raise Invalid(f"项目代号「{code[:12]}」面板上没有")
    return code


def check_kind(raw: Any, allowed) -> str:
    kind = period_check._nfkc(raw if isinstance(raw, str) else "").strip()
    if kind not in allowed:
        raise Invalid("类别只能是 " + " / ".join(allowed))
    return kind


def check_day(raw: Any, today: date, kind: str) -> date:
    text = raw.strip() if isinstance(raw, str) else ""
    if not text:
        raise Invalid("日期空着")
    day = pn.parse_day(text, today, kind) if len(text) <= MAX_DAY else None
    if day is None:
        raise Invalid(pn.REASONS["date_bad"])
    return day


def check_text(raw: Any, limit: int, what: str, *, required: bool = True) -> str:
    text = raw.strip() if isinstance(raw, str) else ""
    if required and not text:
        raise Invalid(f"{what}空着")
    if len(text) > limit:
        raise Invalid(f"{what}最多 {limit} 个字，现在 {len(text)} 个")
    return text


def check_target(raw: Any) -> str:
    """指标的目标：照人写的存（一个数、`180-200`、「180 以上」、读不出数的「进入搜索前三」都收，读不出数的进度自己核，
    见 project_notes.parse_target）。只拦空着的和超过 MAX_TARGET 个字的。"""
    text = raw.strip() if isinstance(raw, str) else ""
    if not text:
        raise Invalid(pn.REASONS["target_empty"])
    if len(text) > MAX_TARGET:
        raise Invalid(f"目标最多 {MAX_TARGET} 个字，现在 {len(text)} 个")
    return text


def check_link(raw: Any) -> str:
    text = raw.strip() if isinstance(raw, str) else ""
    if not text:
        return ""
    parts = urllib.parse.urlsplit(text)
    if len(text) > MAX_LINK or parts.scheme not in ("http", "https") or not parts.netloc:
        raise Invalid("链接要是 http:// 或 https:// 开头的地址")
    return text


def check_filename(raw: Any) -> str:
    name = raw.strip() if isinstance(raw, str) else ""
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    if not name or len(name) > MAX_FILENAME or any(ord(ch) < 32 for ch in name):
        raise Invalid("文件名不对：换个短一点的名字再传")
    if not name.lower().endswith(EXTENSIONS):
        raise Invalid("只收 " + " ".join(EXTENSIONS) + " 文件")
    return name


def check_file(raw_b64: Any) -> bytes:
    """浏览器 FileReader 读出来的 base64 → 原文件。空的、超过 10 MB、不是 base64 都不收。"""
    text = raw_b64 if isinstance(raw_b64, str) else ""
    if not text:
        raise Invalid("没选文件")
    if len(text) > (MAX_FILE_BYTES // 3 + 2) * 4:
        raise Invalid("文件超过 10 MB")
    try:
        data = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise Invalid("文件没读出来：重新选一次") from exc
    if not data:
        raise Invalid("文件是空的")
    if len(data) > MAX_FILE_BYTES:
        raise Invalid("文件超过 10 MB")
    return data


def paste_name(day: date) -> str:
    return f"粘贴-{day.isoformat()}.md"


def parse_add(payload: dict, codes, today: date) -> dict:
    """「加一条」（节点 / 指标 / 发现）→ 要写进表的那一行 fields。"""
    kind = check_kind(payload.get("kind"), ADD_KINDS)
    code = check_code(payload.get("code"), codes)
    day = check_day(payload.get("day"), today, kind)
    what = {pn.NODE: "事项", pn.METRIC: "指标名称", pn.FINDING: "发现"}[kind]
    fields = {pn.COL_DATE: day.isoformat(), pn.COL_CODE: code, pn.COL_KIND: kind,
              pn.COL_TEXT: check_text(payload.get("text"), MAX_TEXT, what)}
    if kind == pn.METRIC:
        fields[pn.COL_TARGET] = check_target(payload.get("target"))
    if kind == pn.FINDING:
        link = check_link(payload.get("link"))
        if link:
            fields[pn.COL_LINK] = link
    return fields


def parse_edit(payload: dict, kind: str, today: date) -> dict:
    """「改」：节点改日期、事项；指标改日期、名称、目标；方向 / 知识只改日期和一句话说明（换文件就再传一份）。"""
    if kind not in EDIT_KINDS:
        raise Invalid("这一类不能在这里改")
    fields = {pn.COL_DATE: check_day(payload.get("day"), today, kind).isoformat()}
    if kind in FILE_KINDS:
        fields[pn.COL_TEXT] = check_text(payload.get("text"), MAX_NOTE, "一句话说明",
                                         required=kind == pn.DIRECTION)
    else:
        fields[pn.COL_TEXT] = check_text(payload.get("text"), MAX_TEXT,
                                         "事项" if kind == pn.NODE else "指标名称")
    if kind == pn.METRIC:
        fields[pn.COL_TARGET] = check_target(payload.get("target"))
    return fields


def parse_upload(payload: dict, codes, today: date) -> Upload:
    """上传：类别（方向 / 知识）、日期、一句话说明（方向必填，≤ 100 字）、文件**或者**粘贴的文字，只能二选一。"""
    kind = check_kind(payload.get("kind"), FILE_KINDS)
    code = check_code(payload.get("code"), codes)
    day = check_day(payload.get("day"), today, kind)
    note = check_text(payload.get("note"), MAX_NOTE, "一句话说明", required=kind == pn.DIRECTION)
    raw_file = payload.get("content_b64")
    pasted = payload.get("paste")
    has_file = isinstance(raw_file, str) and bool(raw_file)
    has_paste = isinstance(pasted, str) and bool(pasted.strip())
    if has_file and has_paste:
        raise Invalid("文件和粘贴的文字只能二选一")
    if not has_file and not has_paste:
        raise Invalid("选一个文件，或者把文字粘贴进来")
    if has_paste:
        text = pasted.strip()
        if len(text) > MAX_PASTE_CHARS:
            raise Invalid(f"粘贴的文字有 {len(text)} 字，写作台一次最多收 4 万字，请删减后再传")
        data = text.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            raise Invalid("粘贴的文字超过 10 MB")
        return Upload(code, kind, day, note, paste_name(day), data)
    name = check_filename(payload.get("filename"))
    return Upload(code, kind, day, note, name, check_file(raw_file))


def record_id(payload: dict) -> str:
    rid = _str(payload, "record_id")
    if not rid or len(rid) > 64 or not rid.isascii() or not rid.replace("_", "").isalnum():
        raise Invalid("record_id 不对")
    return rid


# ---------- 真去写 ----------


_DOWNLOAD_HOSTS = (".feishu.cn", ".larksuite.com", ".larkoffice.com", ".feishucdn.com", ".larksuitecdn.com")


def safe_download_url(url: Any) -> str:
    """飞书给的临时下载地址：只放行 https、飞书自己的域名、没有空白和控制字符的。不对回空。"""
    text = url if isinstance(url, str) else ""
    if not text or len(text) > 4000 or not text.isascii() or any(ch.isspace() or ord(ch) < 33 for ch in text):
        return ""
    parts = urllib.parse.urlsplit(text)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or "@" in parts.netloc or not host.endswith(_DOWNLOAD_HOSTS):
        return ""
    return text


def _extra_of(tmp_url: str) -> str:
    """飞书读表时顺手给的 tmp_url 里带着它自己拼好的 `extra`：拿出来用（比自己拼的准）。"""
    if not tmp_url:
        return ""
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(tmp_url).query)
    return (query.get("extra") or [""])[0]


class Ops:
    """运营面板的写操作。`feed` 是 manual_numbers.Feed（「项目要事」表的位置和读到的行都从它拿），
    `workspace_getter` 给 feishu.Workspace，`desk` 是 ops_desk.Desk 或 None（没接上），`ai` 是 ops_ai.Drafts 或 None。"""

    def __init__(self, feed: Any, workspace_getter: Callable[[], Any], desk: Optional[ops_desk.Desk], *,
                 log: Callable[[str], None] = print, ai: Optional[ops_ai.Drafts] = None):
        self.feed = feed
        self._workspace_getter = workspace_getter
        self.desk = desk
        # 「AI 找节点和指标」（ops_ai.Drafts）；None = 没配 DEEPSEEK_API_KEY，页面上没有那个按钮。
        self.ai = ai
        self._log = log
        self._field_ids: dict = {}
        self._rev_lock = threading.Lock()
        self._region_instance = secrets.token_hex(16)
        self._region_rev = 0

    # —— 读 ——

    def _snapshot(self):
        return self.feed.notes_view()

    def _table(self, snapshot=None):
        snapshot = snapshot or self._snapshot()
        loc = snapshot.location
        if snapshot.state == "missing":
            raise Invalid(NO_TABLE)
        if snapshot.state != "ready" or not loc or not loc.get("table_id"):
            raise Invalid(NOT_READY)
        return self._workspace_getter().table(loc["app_token"], loc["table_id"])

    def _raw_row(self, snapshot, rid: str) -> dict:
        row = next((r for r in snapshot.rows if r.get("record_id") == rid), None)
        if row is None:
            raise Invalid(NO_ROW)
        return row

    def _note(self, snapshot, rid: str, labels, closed, today: date) -> pn.Note:
        found = pn.sheet(snapshot.rows, labels, today, closed=closed)
        note = next((n for n in found.notes if n.record_id == rid), None)
        if note is None:
            raise Invalid(NO_ROW)
        return note

    # —— 动作 ——

    def act(self, action: str, payload: dict, *, labels, closed, now_ms: int,
            partial: bool = False) -> dict:
        """面板 POST /api/ops/<action> 交过来的。回 {"ok": True, "message": …}（upload / resend 没交上写作台、
        原文件没存上时多带 "stay": True，页面上那句话不淡出）；`partial=True`（浏览器局部刷新）时另带结构化 `receipt`
        与本次确认成功的局部 `regions` HTML；表单不对抛 Invalid，飞书没成抛 Failed。"""
        today = period_check.beijing_today(now_ms)
        if action == "add":
            return self.add(payload, labels, today, closed=closed, now_ms=now_ms, partial=partial)
        if action == "edit":
            return self.edit(payload, labels, closed, today, now_ms=now_ms, partial=partial)
        if action == "delete":
            return self.delete(payload, labels=labels, closed=closed, now_ms=now_ms, partial=partial)
        if action == "upload":
            return self.upload(payload, labels, today, closed=closed, now_ms=now_ms, partial=partial)
        if action == "resend":
            return self.resend(payload, labels, closed, today, now_ms=now_ms, partial=partial)
        if action == "files_column":
            return self.files_column(partial=partial)
        if action == "desk_code":
            return self.link(payload, labels, closed=closed, now_ms=now_ms, partial=partial)
        if action == "draft":
            return self.draft(payload, labels, closed, today)
        if action == "add_many":
            return self.add_many(payload, labels, today, closed=closed, now_ms=now_ms, partial=partial)
        raise Invalid("不认识的操作")

    def _render_regions(self, *, labels, closed=(), now_ms: int = 0, code: str = "",
                        sections: tuple = (), head: bool = False, unlinked_tip: bool = False,
                        files_column_ready: bool = False, submitted_projects: tuple = (),
                        desk_outcome: str = "", auth_subject: str = "") -> dict:
        """只渲染刚确认落库的那一小块 HTML（与整页 ops_view.page 同源纯函数，绝不触碰其他表单草稿）。"""
        from . import ops_view
        out: dict = {}
        if code:
            out["code"] = code
        if files_column_ready:
            out["files_column_ready"] = True
        with self._rev_lock:
            self._region_rev += 1
            out["instance"] = self._region_instance
            out["revision"] = self._region_rev
            if not (sections or head or unlinked_tip):
                return out
            notes_snap = self._snapshot()
        if notes_snap is None or notes_snap.state != "ready" or notes_snap.missing:
            return out
        if sections and notes_snap.error:
            # 带 sections 的都是刚写了表、紧接着 notes_reload 过的。重读没成时 Feed 留着写之前那份、只记 error
            # （重读成了 error 是空的）：拿它画表格和项目头就是写之前的样子，不画，页面保持原样、回执说一句。
            out["stale"] = True
            return out
        today = period_check.beijing_today(now_ms)
        found = pn.sheet(notes_snap.rows, labels, today, closed=closed)
        ai_on = self.ai is not None
        if sections and code:
            rows_map = {}
            for sec in sections:
                rows_map[sec] = ops_view.rows_html(code, sec, found.notes, today, ai_on=ai_on, desk_on=self.desk is not None)
                if sec == "finding":
                    rows_map["finding_count"] = len(pn.of(found.notes, code, (pn.FINDING,)))
            out["rows"] = rows_map
        if (head or unlinked_tip) and self.desk is not None:
            codes_map = period_check.codes_of(labels)
            mapping = self.desk_links()
            links_map = {c: link_of(c, mapping) for c in codes_map}
            listed = self._codes(auth_subject=auth_subject)
            if unlinked_tip:
                out["unlinked_tip"] = ops_view.unlinked_tip_html(codes_map, links_map, listed, desk_on=True)
            if head and code and code in codes_map:
                link_entry = links_map.get(code) or link_of(code, {})
                desk_status = self._status(link_entry.desk_code, auth_subject=auth_subject) if link_entry.desk_code else None
                versions = ops_desk.status_versions(desk_status)
                for p_name, p_res, p_ver in submitted_projects or ():
                    if p_name and p_res in (ops_desk.QUEUED, ops_desk.DUPLICATE) and isinstance(p_ver, int):
                        versions[p_name] = max(versions.get(p_name, 0), p_ver)
                out["desk_versions"] = versions
                uncorr = False
                if desk_outcome in ops_desk.ANSWERED:
                    corr = ops_desk.correlate_upload(submitted_projects, desk_status)
                    out["_correlation"] = corr
                    uncorr = desk_outcome == ops_desk.QUEUED and not corr["correlated"]
                out["head"] = ops_view.project_head_html(
                    code, codes_map[code], found.notes, link=link_entry, desk_codes=listed,
                    status=desk_status, now_ms=now_ms, uncorrelated_upload=uncorr,
                    siblings=tuple(c for c, other in links_map.items()
                                   if c != code and link_entry.desk_code and other.desk_code == link_entry.desk_code),
                )
        return out

    @staticmethod
    def _mark_stale(result: dict, regions: dict) -> None:
        """局部回包里表格这次没重读成（`_render_regions` 的 stale）：回执后面接 NOTES_STALE，那句话留着不淡出。"""
        if regions.get("stale"):
            result["message"] = f"{result.get('message') or ''}{NOTES_STALE}"
            result["stay"] = True

    @staticmethod
    def _section_of(kind: str) -> str:
        if kind in FILE_KINDS:
            return "files"
        return {pn.NODE: "node", pn.METRIC: "metric", pn.FINDING: "finding"}.get(kind, "")

    def add(self, payload: dict, labels, today: date, *, closed=(), now_ms: int = 0,
            partial: bool = False) -> dict:
        codes = codes_on_panel(labels)
        if not codes:
            raise Invalid(NO_PROJECTS)
        fields = parse_add(payload, codes, today)
        table = self._table()
        try:
            created = table.batch_create([{"fields": fields}], client_token=feishu.idempotency_key())
        except feishu.FeishuError as exc:
            self._log(f"[运营面板] 加一条：{_log_code(fields[pn.COL_CODE])} {fields[pn.COL_KIND]} → 飞书报错 {exc.code}")
            raise Failed(WRITE_FAILED.format(code=exc.code)) from exc
        self._log(f"[运营面板] 加一条：{_log_code(fields[pn.COL_CODE])} {fields[pn.COL_KIND]} → 记下了")
        self.feed.notes_reload()
        result: dict = {"ok": True, "message": "记下了"}
        if partial:
            rid = created[0] if isinstance(created, (list, tuple)) and created and isinstance(created[0], str) else ""
            code, kind = fields[pn.COL_CODE], fields[pn.COL_KIND]
            sec = self._section_of(kind)
            result["receipt"] = {"code": code, "kind": kind, "record_id": rid, "row_saved": True, "unfinished": []}
            result["regions"] = self._render_regions(
                labels=labels, closed=closed, now_ms=now_ms, code=code, sections=(sec,) if sec else (),
            )
            self._mark_stale(result, result["regions"])
        return result

    def edit(self, payload: dict, labels, closed, today: date, *, now_ms: int = 0,
             partial: bool = False) -> dict:
        rid = record_id(payload)
        snapshot = self._snapshot()
        table = self._table(snapshot)
        note = self._note(snapshot, rid, labels, closed, today)
        fields = parse_edit(payload, note.kind, today)
        if note.kind in FILE_KINDS and not fields[pn.COL_TEXT]:
            # 知识行一句话说明清空了：内容那一格照上传时的规矩用文件名（内容空着是读不懂的行）。
            fields[pn.COL_TEXT] = note.files[0].name if note.files and note.files[0].name else note.text
        try:
            table.batch_update([{"record_id": rid, "fields": fields}])
        except feishu.FeishuError as exc:
            self._log(f"[运营面板] 改：{_log_code(note.code)} {note.kind} → 飞书报错 {exc.code}")
            raise Failed(WRITE_FAILED.format(code=exc.code)) from exc
        self._log(f"[运营面板] 改：{_log_code(note.code)} {note.kind} → 改好了")
        self.feed.notes_reload()
        result: dict = {"ok": True, "message": "改好了"}
        if partial:
            sec = self._section_of(note.kind)
            result["receipt"] = {"code": note.code, "kind": note.kind, "record_id": rid,
                                 "row_saved": True, "unfinished": []}
            result["regions"] = self._render_regions(
                labels=labels, closed=closed, now_ms=now_ms, code=note.code, sections=(sec,) if sec else (),
            )
            self._mark_stale(result, result["regions"])
        return result

    def delete(self, payload: dict, *, labels=(), closed=(), now_ms: int = 0,
               partial: bool = False) -> dict:
        rid = record_id(payload)
        snapshot = self._snapshot()
        table = self._table(snapshot)
        row = self._raw_row(snapshot, rid)
        raw_code = period_check.normalize_code(row.get(pn.COL_CODE))
        raw_kind = period_check._nfkc(row.get(pn.COL_KIND) if isinstance(row.get(pn.COL_KIND), str) else "").strip()
        code = _log_code(raw_code)
        try:
            table.delete_record(rid)
        except feishu.FeishuError as exc:
            self._log(f"[运营面板] 删：{code} → 飞书报错 {exc.code}")
            raise Failed(WRITE_FAILED.format(code=exc.code)) from exc
        self._log(f"[运营面板] 删：{code} → 删了")
        self.feed.notes_reload()
        result: dict = {"ok": True, "message": "删了"}
        if partial:
            sec = self._section_of(raw_kind)
            result["receipt"] = {"code": raw_code, "kind": raw_kind, "record_id": rid,
                                 "deleted": True, "unfinished": []}
            result["regions"] = self._render_regions(
                labels=labels, closed=closed, now_ms=now_ms, code=raw_code,
                sections=(sec,) if sec else (), head=(sec == "files" and self.desk is not None),
            )
            self._mark_stale(result, result["regions"])
        return result

    def files_column(self, *, partial: bool = False) -> dict:
        """补上「附件」列（只追加这一列，别的列一个不碰）。已经有了就什么都不做。"""
        table = self._table()
        meta = table.fields_meta()
        if meta is not None and pn.COL_FILES in meta:
            self.feed.notes_reload(files=True)
            result: dict = {"ok": True, "message": "「附件」列已经有了"}
            if partial:
                result["regions"] = {"files_column_ready": True}
            return result
        try:
            table.create_field(dict(pn.FILES_FIELD))
        except feishu.FeishuError as exc:
            self._log(f"[运营面板] 补「附件」列 → 飞书报错 {exc.code}")
            raise Failed(WRITE_FAILED.format(code=exc.code)) from exc
        self._log("[运营面板] 补「附件」列 → 补上了")
        self.feed.notes_reload(files=True)
        result = {"ok": True, "message": "补上了"}
        if partial:
            result["regions"] = {"files_column_ready": True}
        return result

    def upload(self, payload: dict, labels, today: date, *, closed=(), now_ms: int = 0,
               partial: bool = False) -> dict:
        codes = codes_on_panel(labels)
        if not codes:
            raise Invalid(NO_PROJECTS)
        up = parse_upload(payload, codes, today)                # ① 核文件
        raw_resume = payload.get("resume_record_id")
        resume_rid = record_id({"record_id": raw_resume}) if raw_resume is not None and raw_resume != "" else ""
        skip_desk = payload.get("skip_desk") is True
        snapshot = self._snapshot()
        table = self._table(snapshot)
        notes = []
        token = ""
        rid = ""
        if resume_rid:
            try:
                existing = self._raw_row(snapshot, resume_rid)
            except Invalid:
                if not snapshot.error:
                    raise
                self.feed.notes_reload()
                snapshot = self._snapshot()
                existing = self._raw_row(snapshot, resume_rid)
            row_code = period_check.normalize_code(existing.get(pn.COL_CODE))
            row_kind = period_check._nfkc(
                existing.get(pn.COL_KIND) if isinstance(existing.get(pn.COL_KIND), str) else ""
            ).strip()
            if row_code != up.code:
                raise Invalid(RESUME_CODE_MISMATCH)
            if row_kind not in FILE_KINDS:
                raise Invalid(RESUME_NOT_FILE)
            existing_files = pn.attachments(existing.get(pn.COL_FILES))
            if existing_files:
                token = existing_files[0].token
            elif snapshot.files_missing:
                notes.append(NO_FILES_COLUMN)
            else:
                try:
                    token = table.upload_media(up.filename, up.data)
                except Exception as exc:                        # noqa: BLE001 —— 不挡后面，只记类名
                    self._log(f"[运营面板] 上传：{_log_code(up.code)} {len(up.data)} 字节 → 附件没存上"
                              f"（{type(exc).__name__}）")
                    notes.append(FILE_NOT_STORED)
                if token:
                    update_fields = {pn.COL_DATE: up.day.isoformat(), pn.COL_KIND: up.kind,
                                     pn.COL_TEXT: up.note or up.filename,
                                     pn.COL_FILES: [{"file_token": token}]}
                    try:
                        table.batch_update([{"record_id": resume_rid, "fields": update_fields}])
                    except feishu.FeishuError as exc:
                        self._log(f"[运营面板] 上传：{_log_code(up.code)} {len(up.data)} 字节 → 行没补上"
                                  f"（飞书报错 {exc.code}）")
                        raise Failed(WRITE_FAILED.format(code=exc.code)) from exc
                    self.feed.notes_reload()
            rid = resume_rid
        else:
            if snapshot.files_missing:
                notes.append(NO_FILES_COLUMN)
            else:
                try:                                            # ② 原文件传进飞书（失败不挡）
                    token = table.upload_media(up.filename, up.data)
                except Exception as exc:                        # noqa: BLE001 —— 不挡后面，只记类名
                    self._log(f"[运营面板] 上传：{_log_code(up.code)} {len(up.data)} 字节 → 附件没存上"
                              f"（{type(exc).__name__}）")
                    notes.append(FILE_NOT_STORED)
            fields = {pn.COL_DATE: up.day.isoformat(), pn.COL_CODE: up.code, pn.COL_KIND: up.kind,
                      pn.COL_TEXT: up.note or up.filename}
            if token:
                fields[pn.COL_FILES] = [{"file_token": token}]
            try:                                                # ③ 表里建一行（失败就整个算失败）
                created = table.batch_create([{"fields": fields}], client_token=feishu.idempotency_key())
            except feishu.FeishuError as exc:
                self._log(f"[运营面板] 上传：{_log_code(up.code)} {len(up.data)} 字节 → 行没建上（飞书报错 {exc.code}）")
                raise Failed(ROW_FAILED.format(code=exc.code)) from exc
            self.feed.notes_reload()
            rid = created[0] if isinstance(created, (list, tuple)) and created and isinstance(created[0], str) else ""
        desk_code = self._desk_code(up.code) if self.desk is not None else ""
        if skip_desk and resume_rid:
            delivered = True
            desk_outcome = ops_desk.QUEUED if self.desk is not None else "off"
            sub_projects: tuple = ()
            message = DESK_DONE if self.desk is not None else DESK_OFF
        else:
            message, delivered, desk_outcome, sub_projects = self._submit_detail(
                desk_code, up.kind, up.day, up.note, up.filename, up.data, stored=bool(token)
            )
        self._log(f"[运营面板] 上传：{_log_code(up.code)} {up.kind} {len(up.data)} 字节 → "
                  f"{'行已续作' if resume_rid else '行已建'}，附件{'存上了' if token else '没存'}")
        result = {"ok": True, "message": "；".join([*notes, message])}
        if notes or not delivered:
            result["stay"] = True
        if self.ai is not None and token and rid:
            # 传完那句话后面直接给「AI 找节点和指标」（原文件存进飞书了才给：AI 读的是飞书里那一份）。
            result["draft"] = {"record": rid, "i": 0}
        if partial:
            unfinished = []
            if not token and not snapshot.files_missing:
                unfinished.append("file")
            if self.desk is not None and not delivered:
                unfinished.append("desk")
            regions = self._render_regions(
                labels=labels, closed=closed, now_ms=now_ms, code=up.code,
                sections=("files",), head=(self.desk is not None),
                submitted_projects=sub_projects, desk_outcome=desk_outcome,
            )
            correlation = regions.pop("_correlation", None)
            if correlation is None:
                correlation = ops_desk.correlate_upload(sub_projects, None)
            result["receipt"] = {
                "code": up.code,
                "record_id": rid,
                "row_saved": True,
                "resumed": bool(resume_rid),
                "file_stored": bool(token),
                "files_missing": bool(snapshot.files_missing),
                "desk_outcome": desk_outcome,
                "desk_delivered": bool(delivered),
                "duplicate_file": desk_outcome == ops_desk.DUPLICATE,
                "partial_desk": desk_outcome == ops_desk.PARTIAL,
                "projects": [
                    {"name": name, "result": res_kind, "version": ver}
                    for name, res_kind, ver in sub_projects
                ],
                "version_correlation": correlation,
                "unfinished": unfinished,
            }
            result["regions"] = regions
            self._mark_stale(result, regions)
        return result

    def _submit(self, desk_code: str, kind: str, day: date, note: str, filename: str, data: bytes, *,
                stored: bool) -> tuple[str, bool]:
        message, delivered, _, _ = self._submit_detail(
            desk_code, kind, day, note, filename, data, stored=stored
        )
        return message, delivered

    def _submit_detail(self, desk_code: str, kind: str, day: date, note: str, filename: str, data: bytes, *,
                       stored: bool) -> tuple[str, bool, str, tuple]:
        """④⑤ 按写作台代号交给写作台，回（页面上那句话, 交上了没有, 细分状态, 逐项目回执）。
        写作台没接上、这个项目还没对上写作台代号：不交，说一句。写作台回「交上了」（queued）或「这份之前传过」
        （duplicate，上一次其实交成了）才算交上了；别的回给页面时带 `stay`，那句话留着不淡出。"""
        if self.desk is None:
            return DESK_OFF, False, "off", ()
        if not desk_code:
            return (NOT_LINKED if stored else NOT_LINKED_NO_FILE), False, "unlinked", ()
        sub = self.desk.submit(desk_code, kind, day.isoformat(), note, filename, data)
        projects = getattr(sub, "projects", ()) or ()
        if sub.outcome in ops_desk.ANSWERED:
            return (_no_reupload(desk_words(sub.message), stored) or DESK_DONE,
                    sub.outcome in DELIVERED, sub.outcome, projects)
        if sub.outcome == ops_desk.REJECTED:
            return desk_words(sub.message), False, sub.outcome, projects
        if sub.outcome == ops_desk.DENIED:
            return (DESK_DENIED if stored else DESK_DENIED_NO_FILE), False, sub.outcome, projects
        if sub.message:
            said = desk_words(sub.message)
            if not stored:
                return DESK_SAID_NO_FILE.format(said=said), False, sub.outcome, projects
            said = _no_reupload(said, True)
            return (DESK_SAID.format(said=said) + ("" if RESEND_HINT in said else DESK_SAID_TAIL),
                    False, sub.outcome, projects)
        return (DESK_FAILED if stored else DESK_FAILED_NO_FILE), False, sub.outcome, projects

    def resend(self, payload: dict, labels, closed, today: date, *, now_ms: int = 0,
               partial: bool = False) -> dict:
        """「重新交给写作台」：把这一行的原文件从飞书取回来，再交一次写作台。"""
        rid = record_id(payload)
        snapshot = self._snapshot()
        table = self._table(snapshot)
        note = self._note(snapshot, rid, labels, closed, today)
        if note.kind not in FILE_KINDS:
            raise Invalid("只有方向、知识的行能重新交给写作台")
        if not note.files:
            raise Invalid("这一行没有原文件：重新上传一次")
        if self.desk is None:
            raise Invalid(DESK_NOT_CONNECTED)
        desk_code = self._desk_code(note.code)
        if not desk_code:
            raise Invalid(NOT_LINKED)
        att = note.files[0]
        try:
            data = self._download(table, rid, att)
        except feishu.FeishuError as exc:
            self._log(f"[运营面板] 重新交给后台：{desk_code} → 原文件没取回来（飞书报错 {exc.code}）")
            raise Failed(DOWNLOAD_FAILED.format(code=exc.code)) from exc
        text = "" if att.name and note.text == att.name else note.text
        message, delivered, desk_outcome, sub_projects = self._submit_detail(
            desk_code, note.kind, note.day, text, att.name or paste_name(note.day), data, stored=True
        )
        result: dict = {"ok": True, "message": message}
        if not delivered:
            result["stay"] = True
        if partial:
            unfinished = [] if delivered else ["desk"]
            regions = self._render_regions(
                labels=labels, closed=closed, now_ms=now_ms, code=note.code, head=True,
                submitted_projects=sub_projects, desk_outcome=desk_outcome,
            )
            correlation = regions.pop("_correlation", None)
            if correlation is None:
                correlation = ops_desk.correlate_upload(sub_projects, None)
            result["receipt"] = {
                "code": note.code,
                "record_id": rid,
                "row_saved": True,
                "file_stored": True,
                "desk_outcome": desk_outcome,
                "desk_delivered": bool(delivered),
                "duplicate_file": desk_outcome == ops_desk.DUPLICATE,
                "partial_desk": desk_outcome == ops_desk.PARTIAL,
                "projects": [
                    {"name": name, "result": res_kind, "version": ver}
                    for name, res_kind, ver in sub_projects
                ],
                "version_correlation": correlation,
                "unfinished": unfinished,
            }
            result["regions"] = regions
        return result

    # —— AI 找节点和指标（12-11 晚加）——

    def draft(self, payload: dict, labels, closed, today: date) -> dict:
        """`POST /api/ops/draft` `{record, i, force?}`：这一行第 i 个原文件 → AI 草拟的节点和指标（不存）。
        回 ops_ai.Drafts.draft 那个样子；读不成字回 {status: no_text / unavailable / error, message}。
        行不对、不是方向 / 知识、没有这个文件抛 Invalid；从飞书取文件没成抛 Failed（和「重新交给写作台」一样）。"""
        rid = record_id({"record_id": payload.get("record")})
        index = payload.get("i", 0)
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < 20:
            raise Invalid(DRAFT_NO_FILE)
        force = payload.get("force", False)
        if not isinstance(force, bool):
            raise Invalid("force 要是 true / false")
        if self.ai is None:
            return {"status": ops_ai.UNAVAILABLE, "message": ops_ai.AI_OFF}
        snapshot = self._snapshot()
        table = self._table(snapshot)
        note = self._note(snapshot, rid, labels, closed, today)
        if note.kind not in FILE_KINDS:
            raise Invalid(DRAFT_NOT_FILE)
        if index >= len(note.files):
            raise Invalid(DRAFT_NO_FILE)
        att = note.files[index]
        where = link_of(note.code, self.desk_links() if self.desk is not None else {}).desk_code or "-"
        ext = ops_ai.extension(att.name)
        if ext == ops_ai.PDF and self.desk is None:
            return self._drafted(where, 0, {"status": ops_ai.UNAVAILABLE, "message": ops_ai.PDF_NEEDS_DESK})
        if ext != ops_ai.PDF and ext not in ops_ai.LOCAL_EXTENSIONS:
            return self._drafted(where, 0, {"status": ops_ai.ERROR, "message": ops_ai.BAD_KIND})
        try:
            data = self._download(table, rid, att)
        except feishu.FeishuError as exc:
            self._log(f"[运营面板] AI 找节点和指标：{where} → 原文件没取回来（飞书报错 {exc.code}）")
            raise Failed(DOWNLOAD_FAILED.format(code=exc.code)) from exc
        if ext == ops_ai.PDF:
            got = self.desk.extract(att.name, data)
            if got.outcome == ops_desk.NO_TEXT:
                return self._drafted(where, 0, {"status": ops_ai.NO_TEXT, "message": ops_ai.NO_TEXT_SAID})
            if got.outcome != ops_desk.READ:
                return self._drafted(where, 0, {"status": ops_ai.ERROR, "message": ops_ai.PDF_FAILED})
            found = ops_ai.capped(got.text, got.truncated)
            if not found.text:
                return self._drafted(where, 0, {"status": ops_ai.NO_TEXT, "message": ops_ai.NO_TEXT_SAID})
        else:
            try:
                found = ops_ai.local_text(att.name, data)
            except ops_ai.Unreadable as exc:
                return self._drafted(where, 0, {"status": exc.status, "message": str(exc)})
        result = self.ai.draft(found.text, today=today, file_day=note.day, kind=note.kind,
                               force=force, truncated=found.truncated)
        return self._drafted(where, len(found.text), result)

    def _drafted(self, where: str, chars: int, result: dict) -> dict:
        """「AI 找节点和指标」那一行日志：写作台代号或「-」、字数、几个节点几个指标几条对不上、状态。"""
        status = result.get("status", "")
        counts = ""
        if status == ops_ai.OK:
            counts = (f" 节点 {len(result.get('nodes') or ())} 指标 {len(result.get('metrics') or ())}"
                      f" 对不上 {result.get('dropped', 0)}{'（缓存）' if result.get('cached') else ''}")
        self._log(f"[运营面板] AI 找节点和指标：{where} {chars} 字 → {status}{counts}")
        return result

    def add_many(self, payload: dict, labels, today: date, *, closed=(), now_ms: int = 0,
                 partial: bool = False) -> dict:
        """`POST /api/ops/add_many` `{code, items: [{kind, day, text, target?}]}`：AI 草稿里勾上的那几条（最多 30 条）。
        每条照「加一条」的规矩核（`parse_add`；指标截止日空着不收）。有一条不对：抛 Invalid（带每一条的结果），
        一条都不写。都对：一条条写（和「加一条」一样，一行一个幂等键），飞书报错就停下，后面的标「先没存」；
        写进去至少一条就重读一次表。回 {ok: 都存上了没有, saved, results: [{saved, error?}], message}。"""
        codes = codes_on_panel(labels)
        if not codes:
            raise Invalid(NO_PROJECTS)
        code = check_code(payload.get("code"), codes)
        items = payload.get("items")
        if not isinstance(items, list) or not items:
            raise Invalid(BATCH_EMPTY)
        if len(items) > MAX_BATCH:
            raise Invalid(BATCH_TOO_MANY.format(max=MAX_BATCH, n=len(items)))
        rows, results = [], []
        for item in items:
            try:
                if not isinstance(item, dict):
                    raise Invalid(BATCH_ITEM_BAD)
                kind = check_kind(item.get("kind"), DRAFT_KINDS)
                day = item.get("day")
                if kind == pn.METRIC and not (day.strip() if isinstance(day, str) else day):
                    raise Invalid(BATCH_NO_DEADLINE)                # 文件里没写截止日的指标：人填上才收
                fields = parse_add({"kind": kind, "code": code, "day": item.get("day"), "text": item.get("text"),
                                    "target": item.get("target")}, codes, today)
            except Invalid as exc:
                rows.append(None)
                results.append({"saved": False, "error": str(exc)})
                continue
            rows.append(fields)
            results.append({"saved": False})
        bad = sum(1 for fields in rows if fields is None)
        if bad:
            self._log(f"[运营面板] AI 草稿存表：{_log_code(code)} {len(rows)} 条 → {bad} 条不对，没存")
            raise Invalid(BATCH_BAD.format(n=bad), results=results)
        table = self._table()
        saved, error_code = 0, None
        saved_sections = []
        for index, fields in enumerate(rows):
            try:
                table.batch_create([{"fields": fields}], client_token=feishu.idempotency_key())
            except feishu.FeishuError as exc:
                error_code = exc.code
                results[index] = {"saved": False, "error": WRITE_FAILED.format(code=exc.code)}
                for later in range(index + 1, len(rows)):
                    results[later] = {"saved": False, "error": BATCH_NOT_TRIED}
                break
            results[index] = {"saved": True}
            saved += 1
            sec = self._section_of(fields[pn.COL_KIND])
            if sec and sec not in saved_sections:
                saved_sections.append(sec)
        if saved:
            self.feed.notes_reload()
        failed = len(rows) - saved
        self._log(f"[运营面板] AI 草稿存表：{_log_code(code)} {len(rows)} 条 → 存了 {saved} 条"
                  + (f"，飞书报错 {error_code}" if error_code is not None else ""))
        if not failed:
            nodes = sum(1 for fields in rows if fields[pn.COL_KIND] == pn.NODE)
            what = [f"{nodes} 个节点"] if nodes else []
            what += [f"{len(rows) - nodes} 个指标"] if len(rows) - nodes else []
            message = BATCH_SAVED.format(what="、".join(what))
        elif saved:
            message = BATCH_PARTIAL.format(saved=saved, failed=failed)
        else:
            message = BATCH_NONE.format(code=error_code)
        out: dict = {"ok": not failed, "saved": saved, "results": results, "message": message}
        if partial:
            out["receipt"] = {
                "code": code,
                "saved": saved,
                "failed": failed,
                "unfinished_indices": [i for i, r in enumerate(results) if not r.get("saved")],
            }
            if saved_sections:
                out["regions"] = self._render_regions(
                    labels=labels, closed=closed, now_ms=now_ms, code=code, sections=tuple(saved_sections),
                )
                self._mark_stale(out, out["regions"])
        return out

    # —— 附件 ——

    def _extras(self, table, rid: str, att: pn.Attachment) -> list:
        """下载附件时依次试的几个 `extra`：飞书读表时给的、自己按「哪张表哪一列哪一行」拼的、不带。"""
        field_id = self._field_ids.get(table.table_id)
        if field_id is None:
            try:
                raw = table.fields_meta_raw() or {}
                field_id = str((raw.get(pn.COL_FILES) or {}).get("field_id") or "")
            except feishu.FeishuError:
                field_id = ""
            if field_id:
                self._field_ids[table.table_id] = field_id
        built = table.media_extra(field_id, rid, att.token) if field_id else ""
        extras: list = []
        for extra in (_extra_of(att.tmp_url), built):
            if extra and extra not in extras:
                extras.append(extra)
        return extras + [""]

    def _download(self, table, rid: str, att: pn.Attachment) -> bytes:
        last: Optional[feishu.FeishuError] = None
        for extra in self._extras(table, rid, att):
            try:
                return table.download_media(att.token, extra, limit=MAX_FILE_BYTES)
            except feishu.FeishuError as exc:
                last = exc
        raise last or feishu.FeishuError(-1, "下载附件失败")

    def file_url(self, rid: str, index: int) -> str:
        """`GET /ops/file`：这一行第几个附件的临时下载地址；拿不到回空（页面说「原文件暂时打不开」）。
        record 只认「项目要事」表里读到的行。"""
        snapshot = self._snapshot()
        row = next((r for r in snapshot.rows if r.get("record_id") == rid), None)
        if row is None:
            return ""
        files = pn.attachments(row.get(pn.COL_FILES))
        if not 0 <= index < len(files):
            return ""
        try:
            table = self._table(snapshot)
        except Invalid:
            return ""
        att = files[index]
        for extra in self._extras(table, rid, att):
            try:
                url = safe_download_url(table.media_download_url(att.token, extra))
            except feishu.FeishuError:
                continue
            if url:
                return url
        self._log("[运营面板] 下载原文件 → 没拿到临时地址")
        return ""

    # —— 写作台代号 ——

    def desk_links(self) -> dict:
        """人对上的写作台代号 {面板代号: 写作台代号}（「面板设置」那一格，走那张表的缓存）。读不到当谁都没对上，
        日志只打类名。"""
        try:
            return clean_links(self.feed.store().get_json(DESK_CODES_KEY, {}))
        except Exception as exc:                                # noqa: BLE001 —— 读不到不挡页面、不挡上传
            self._log(f"[运营面板] 写作台代号这次没读到（{type(exc).__name__}）")
            return {}

    def _desk_code(self, code: str) -> str:
        return link_of(code, self.desk_links()).desk_code

    def _codes(self, *, fresh: bool = False, auth_subject: str = "") -> Optional[list]:
        try:
            if auth_subject:
                return self.desk.codes(fresh=fresh, auth_subject=auth_subject)
            return self.desk.codes(fresh=fresh)
        except Exception:                                       # noqa: BLE001 —— 算这次没读到
            return None

    def link(self, payload: dict, labels, *, closed=(), now_ms: int = 0,
             partial: bool = False) -> dict:
        """`POST /api/ops/desk_code` `{code, desk_code}`：把面板代号对上写作台代号（`desk_code` 空 = 解除）。
        对上的那个要在写作台这一刻的代号表里（现读一遍，不看缓存）。日志只打写作台代号和 linked / unlinked。"""
        codes = codes_on_panel(labels)
        if not codes:
            raise Invalid(NO_PROJECTS)
        code = check_code(payload.get("code"), codes)
        wanted = period_check.normalize_code(_str(payload, "desk_code"))
        if wanted:
            if not DESK_CODE.fullmatch(wanted):
                raise Invalid(CODE_BAD)
            if self.desk is None:
                raise Invalid(LINK_NO_DESK)
            listed = self._codes(fresh=True)
            if listed is None:
                raise Invalid(CODES_UNREAD)
            if wanted not in {entry.code for entry in listed}:
                raise Invalid(CODE_NOT_LISTED.format(code=wanted))
        before: list = []
        maps: list = []

        def change(current: Any) -> dict:
            mapping = dict(current) if isinstance(current, dict) else {}
            before.append(mapping.get(code))
            old_map = clean_links(mapping)
            if wanted:
                mapping[code] = wanted
            else:
                mapping.pop(code, None)
            maps.append((old_map, clean_links(mapping)))
            return mapping

        try:
            self.feed.store().update_json(DESK_CODES_KEY, change, {})
        except feishu.FeishuError as exc:
            self._log(f"[运营面板] 写作台代号：{wanted or '-'} → 没存上（飞书报错 {exc.code}）")
            raise Failed(LINK_FAILED.format(code=exc.code)) from exc
        if wanted:
            self._log(f"[运营面板] 写作台代号：{wanted} → linked")
            result: dict = {"ok": True, "message": LINKED.format(code=wanted)}
        else:
            old = before[-1] if before and isinstance(before[-1], str) and DESK_CODE.fullmatch(before[-1]) else "-"
            self._log(f"[运营面板] 写作台代号：{old} → unlinked")
            result = {"ok": True, "message": UNLINKED}
        if partial:
            result["receipt"] = {"code": code, "desk_code": wanted, "unfinished": []}
            result["regions"] = self._render_regions(
                labels=labels, closed=closed, now_ms=now_ms, code=code, head=True, unlinked_tip=True,
            )
            if maps and _siblings_changed(code, codes, *maps[-1]):
                # 局部回包只重画这一个项目的头；和它共用（改前或改后）同一个写作台代号的另几期头上「同一张背景卡」
                # 那句还是旧的：页面没有别的没存的草稿就整页刷新一次，有就留在本页、说一句刷新后才更新。
                result["regions"]["siblings_changed"] = True
        return result

    # —— 写作台整理结果 ——

    def desk_view(self, labels, *, auth_subject: str = "") -> Optional[DeskView]:
        """运营面板一页要的写作台那一份：每个面板代号对上了谁（「面板设置」那一格只读这一次）、写作台的代号表
        （5 分钟缓存）、整理结果（每个写作台代号 60 秒内只问一次，几个一起问）。写作台没接上回 None。"""
        if self.desk is None:
            return None
        codes = codes_on_panel(labels)
        mapping = self.desk_links()
        links = {code: link_of(code, mapping) for code in codes}
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            listed = pool.submit(self._codes, auth_subject=auth_subject)
            statuses = self.desk_statuses(codes, mapping, auth_subject=auth_subject) or {}
            found = listed.result()
        is_denied_fn = getattr(self.desk, "is_denied", None)
        denied = bool(is_denied_fn(auth_subject=auth_subject)) if callable(is_denied_fn) else bool(
            getattr(self.desk, "denied", False)
        )
        return DeskView(links=links, codes=found, statuses=statuses, denied=denied)

    def desk_statuses(self, codes, mapping: Optional[dict] = None, *,
                      auth_subject: str = "") -> Optional[dict]:
        """每个面板代号的整理结果 {面板代号: ops_desk.DeskStatus}；没接上回 None。只问写作台代号、一个代号只问一次
        （两个面板代号对上同一个写作台代号也只问一次），再按面板代号摆回去；还没对上的不问、不在里面。
        几个代号一起问（每个最多等 5 秒）。`mapping` 是人对上的那几个（不给就现读「面板设置」那一格）。"""
        if self.desk is None:
            return None
        mapping = self.desk_links() if mapping is None else mapping
        desk_of = {code: link_of(code, mapping).desk_code for code in codes}
        wanted = list(dict.fromkeys(d for d in desk_of.values() if d))
        if not wanted:
            return {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(wanted))) as pool:
            got = dict(zip(wanted, pool.map(lambda d: self._status(d, auth_subject=auth_subject), wanted)))
        return {code: got[d] for code, d in desk_of.items() if d}

    def _status(self, code: str, *, auth_subject: str = "") -> ops_desk.DeskStatus:
        try:
            if auth_subject:
                return self.desk.status(code, auth_subject=auth_subject)
            return self.desk.status(code)
        except Exception:                                       # noqa: BLE001 —— 这一小节说一句，页面照出
            return ops_desk.DeskStatus(ok=False)
