"""运营面板（/ops，2026-12-11 加）：运营在这一页上记节点、指标，上传方向、知识文件，不用打开「项目要事」表。

页面在 ops_view.py，路由在 panel.py，交给写作台的那一步在 ops_desk.py。这里是两样东西：

* **表单校验的纯函数**（`check_*`、`parse_add`、`parse_edit`、`parse_upload`）：日期认得出、类别对、代号是面板上的、
  目标写了、字数不超。错了抛 `Invalid`（面板回 400 和这一句）。
* **`Ops`**：真去写「项目要事」表（batch_create / batch_update / delete_record），上传时把原文件传进飞书当附件、
  再交给写作台；写成功以后当场重读这张表（`manual_numbers.Feed.notes_reload`），整页刷新就是新的样子。
  飞书那一步失败抛 `Failed`（面板回 502 和这一句）。

上传按顺序走五步（每一步失败都有一句看得懂的话）：核文件 → 原文件传进飞书拿 file_token（失败不挡）→
在表里建一行（失败就整个算失败，不交给写作台）→ 交给写作台 → 回写作台那句话。

## 写作台代号（12-11 晚加）

面板上的项目代号是项目名第一个 `_ - 空格 ·` 前面那一段（period_check.project_code），项目名没有分隔符的（全中文、
「DEMOX第一期」）代号就是整个名字；写作台只认 `[A-Z0-9]{1,32}` 的代号。所以每个面板代号另有一个**写作台代号**
（`link_of`）：① 人在运营面板上对上的（存在「面板设置」`ops.desk_codes`：{面板代号: 写作台代号}，`link` 写）；
② 没对上过、面板代号本身就是大写字母和数字的，就用它；③ 都不是 = 还没对上。交文件、「重新交给后台」、读整理结果
都按写作台代号问写作台；还没对上的根本不问（文件照存，说一句先对上）。几个面板代号对上同一个写作台代号的，读整理结果
只问一次。没对上的给一个建议（`suggest_desk_code`，只建议、从不自己存）。「项目要事」表、策略面板照旧用面板代号。

**日志只打写作台那种代号（大写字母、数字）、字节数、状态**：文件内容、文件名、一句话说明、表里的字一个都不打；
面板代号是中文项目名的也不打（`_log_code`）。
"""

from __future__ import annotations

import base64
import binascii
import concurrent.futures
import re
import urllib.parse
from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Optional

from . import feishu, ops_desk, panel_settings, period_check, project_notes as pn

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
EDIT_KINDS = (pn.NODE, pn.METRIC, pn.DIRECTION, pn.KNOWLEDGE)

# 写作台那一步的几句（页面原样显示，浏览器那边用 textContent，不当 HTML）。
DESK_OFF = "文件已存，后台 AI 整理还没接上"
DESK_FAILED = "文件已存，交给后台没成功，过几分钟在这一行点「重新交给后台」"
DESK_FAILED_NO_FILE = "这一行记下了，但原文件没存进飞书、交给后台也没成功：过几分钟重新上传一次"
DESK_DONE = "已交给后台，几分钟后整理好"
FILE_NOT_STORED = "原文件没存进飞书（这一行照样记下了）"
NO_FILES_COLUMN = "表里缺「附件」列，原文件没存进飞书：先在这一页点「补上「附件」列」"
ROW_FAILED = "这一行没写进「项目要事」表（飞书报错 {code}），文件没交给后台：过一会儿再传一次"
WRITE_FAILED = "没写进「项目要事」表（飞书报错 {code}）：过一会儿再试"
DOWNLOAD_FAILED = "原文件没从飞书取回来（飞书报错 {code}）：过几分钟再点一次"
NOT_READY = "「项目要事」表还没读到，过几秒刷新再试"
NO_TABLE = "「项目要事」表还没建：先点「建「项目要事」表」"
NO_ROW = "这一行找不到了（可能刚被删了）：刷新页面再试"
NO_PROJECTS = "面板还没读到项目列表，过几秒刷新再试"
DESK_NOT_CONNECTED = "后台 AI 整理还没接上：文件已存，接上以后要重新上传一次"
# 写作台代号（见模块说明）。
DESK_CODES_KEY = panel_settings.KEY_DESK_CODES
DESK_CODE = ops_desk.DESK_CODE
NOT_LINKED = "文件已存。这个项目还没对上写作台代号，在这一块上面选好代号，再在这一行点「重新交给后台」。"
NOT_LINKED_NO_FILE = ("这一行记下了，但原文件没存进飞书；这个项目也还没对上写作台代号："
                      "在这一块上面选好代号，再重新上传一次。")
CODES_UNREAD = "这次没读到写作台的代号表：过一会儿刷新再选"
CODE_NOT_LISTED = "写作台的代号表里没有「{code}」：从下拉里选一个"
CODE_BAD = "写作台代号只有大写字母和数字：从下拉里选一个"
LINK_NO_DESK = "后台 AI 整理还没接上，没法对写作台代号"
LINKED = "对上了：{code}"
UNLINKED = "解除了"
LINK_FAILED = "没存上（飞书报错 {code}）：过一会儿再试"
# 建议时比项目名、写作台项目名前面一样的那一段：去掉这几样再比，至少 2 个字才算。
_FOLD_DROP = re.compile(r"[_\-·\s]")
SUGGEST_MIN = 2


class Invalid(ValueError):
    """表单不对：面板回 400 和这一句。"""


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


# ---------- 写作台代号（纯函数）----------


def clean_links(raw: Any) -> dict:
    """「面板设置」`ops.desk_codes` 那一格 → {面板代号: 写作台代号}。形状不对的条目不要（被人手改坏了也不抛）。"""
    if not isinstance(raw, dict):
        return {}
    return {key: value for key, value in raw.items()
            if isinstance(key, str) and key and isinstance(value, str) and DESK_CODE.fullmatch(value)}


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
            raise Invalid(f"粘贴的文字有 {len(text)} 字，后台一次最多收 4 万字，请删减后再传")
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
    `workspace_getter` 给 feishu.Workspace，`desk` 是 ops_desk.Desk 或 None（没接上）。"""

    def __init__(self, feed: Any, workspace_getter: Callable[[], Any], desk: Optional[ops_desk.Desk], *,
                 log: Callable[[str], None] = print):
        self.feed = feed
        self._workspace_getter = workspace_getter
        self.desk = desk
        self._log = log
        self._field_ids: dict = {}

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

    def act(self, action: str, payload: dict, *, labels, closed, now_ms: int) -> dict:
        """面板 POST /api/ops/<action> 交过来的。回 {"ok": True, "message": …}；表单不对抛 Invalid，飞书没成抛 Failed。"""
        today = period_check.beijing_today(now_ms)
        if action == "add":
            return self.add(payload, labels, today)
        if action == "edit":
            return self.edit(payload, labels, closed, today)
        if action == "delete":
            return self.delete(payload)
        if action == "upload":
            return self.upload(payload, labels, today)
        if action == "resend":
            return self.resend(payload, labels, closed, today)
        if action == "files_column":
            return self.files_column()
        if action == "desk_code":
            return self.link(payload, labels)
        raise Invalid("不认识的操作")

    def add(self, payload: dict, labels, today: date) -> dict:
        codes = codes_on_panel(labels)
        if not codes:
            raise Invalid(NO_PROJECTS)
        fields = parse_add(payload, codes, today)
        table = self._table()
        try:
            table.batch_create([{"fields": fields}], client_token=feishu.idempotency_key())
        except feishu.FeishuError as exc:
            self._log(f"[运营面板] 加一条：{_log_code(fields[pn.COL_CODE])} {fields[pn.COL_KIND]} → 飞书报错 {exc.code}")
            raise Failed(WRITE_FAILED.format(code=exc.code)) from exc
        self._log(f"[运营面板] 加一条：{_log_code(fields[pn.COL_CODE])} {fields[pn.COL_KIND]} → 记下了")
        self.feed.notes_reload()
        return {"ok": True, "message": "记下了"}

    def edit(self, payload: dict, labels, closed, today: date) -> dict:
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
        return {"ok": True, "message": "改好了"}

    def delete(self, payload: dict) -> dict:
        rid = record_id(payload)
        snapshot = self._snapshot()
        table = self._table(snapshot)
        row = self._raw_row(snapshot, rid)
        code = _log_code(period_check.normalize_code(row.get(pn.COL_CODE)))
        try:
            table.delete_record(rid)
        except feishu.FeishuError as exc:
            self._log(f"[运营面板] 删：{code} → 飞书报错 {exc.code}")
            raise Failed(WRITE_FAILED.format(code=exc.code)) from exc
        self._log(f"[运营面板] 删：{code} → 删了")
        self.feed.notes_reload()
        return {"ok": True, "message": "删了"}

    def files_column(self) -> dict:
        """补上「附件」列（只追加这一列，别的列一个不碰）。已经有了就什么都不做。"""
        table = self._table()
        meta = table.fields_meta()
        if meta is not None and pn.COL_FILES in meta:
            self.feed.notes_reload(files=True)
            return {"ok": True, "message": "「附件」列已经有了"}
        try:
            table.create_field(dict(pn.FILES_FIELD))
        except feishu.FeishuError as exc:
            self._log(f"[运营面板] 补「附件」列 → 飞书报错 {exc.code}")
            raise Failed(WRITE_FAILED.format(code=exc.code)) from exc
        self._log("[运营面板] 补「附件」列 → 补上了")
        self.feed.notes_reload(files=True)
        return {"ok": True, "message": "补上了"}

    def upload(self, payload: dict, labels, today: date) -> dict:
        codes = codes_on_panel(labels)
        if not codes:
            raise Invalid(NO_PROJECTS)
        up = parse_upload(payload, codes, today)                # ① 核文件
        snapshot = self._snapshot()
        table = self._table(snapshot)
        notes = []
        token = ""
        if snapshot.files_missing:
            notes.append(NO_FILES_COLUMN)
        else:
            try:                                                # ② 原文件传进飞书（失败不挡）
                token = table.upload_media(up.filename, up.data)
            except Exception as exc:                            # noqa: BLE001 —— 不挡后面，只记类名
                self._log(f"[运营面板] 上传：{_log_code(up.code)} {len(up.data)} 字节 → 附件没存上"
                          f"（{type(exc).__name__}）")
                notes.append(FILE_NOT_STORED)
        fields = {pn.COL_DATE: up.day.isoformat(), pn.COL_CODE: up.code, pn.COL_KIND: up.kind,
                  pn.COL_TEXT: up.note or up.filename}
        if token:
            fields[pn.COL_FILES] = [{"file_token": token}]
        try:                                                    # ③ 表里建一行（失败就整个算失败）
            table.batch_create([{"fields": fields}], client_token=feishu.idempotency_key())
        except feishu.FeishuError as exc:
            self._log(f"[运营面板] 上传：{_log_code(up.code)} {len(up.data)} 字节 → 行没建上（飞书报错 {exc.code}）")
            raise Failed(ROW_FAILED.format(code=exc.code)) from exc
        self.feed.notes_reload()
        desk_code = self._desk_code(up.code) if self.desk is not None else ""
        message = self._submit(desk_code, up.kind, up.day, up.note, up.filename, up.data, stored=bool(token))
        self._log(f"[运营面板] 上传：{_log_code(up.code)} {up.kind} {len(up.data)} 字节 → 行已建，"
                  f"附件{'存上了' if token else '没存'}")
        return {"ok": True, "message": "；".join([*notes, message])}

    def _submit(self, desk_code: str, kind: str, day: date, note: str, filename: str, data: bytes, *,
                stored: bool) -> str:
        """④⑤ 按写作台代号交给写作台，回页面上那句话。写作台没接上、这个项目还没对上写作台代号：不交，说一句。"""
        if self.desk is None:
            return DESK_OFF
        if not desk_code:
            return NOT_LINKED if stored else NOT_LINKED_NO_FILE
        sub = self.desk.submit(desk_code, kind, day.isoformat(), note, filename, data)
        if sub.outcome in ops_desk.ANSWERED:
            return sub.message or DESK_DONE
        if sub.outcome == ops_desk.REJECTED:
            return sub.message
        return DESK_FAILED if stored else DESK_FAILED_NO_FILE

    def resend(self, payload: dict, labels, closed, today: date) -> dict:
        """「重新交给后台」：把这一行的原文件从飞书取回来，再交一次写作台。"""
        rid = record_id(payload)
        snapshot = self._snapshot()
        table = self._table(snapshot)
        note = self._note(snapshot, rid, labels, closed, today)
        if note.kind not in FILE_KINDS:
            raise Invalid("只有方向、知识的行能重新交给后台")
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
        message = self._submit(desk_code, note.kind, note.day, text, att.name or paste_name(note.day), data,
                               stored=True)
        return {"ok": True, "message": message}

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

    def _codes(self, *, fresh: bool = False) -> Optional[list]:
        try:
            return self.desk.codes(fresh=fresh)
        except Exception:                                       # noqa: BLE001 —— 算这次没读到
            return None

    def link(self, payload: dict, labels) -> dict:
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

        def change(current: Any) -> dict:
            mapping = dict(current) if isinstance(current, dict) else {}
            before.append(mapping.get(code))
            if wanted:
                mapping[code] = wanted
            else:
                mapping.pop(code, None)
            return mapping

        try:
            self.feed.store().update_json(DESK_CODES_KEY, change, {})
        except feishu.FeishuError as exc:
            self._log(f"[运营面板] 写作台代号：{wanted or '-'} → 没存上（飞书报错 {exc.code}）")
            raise Failed(LINK_FAILED.format(code=exc.code)) from exc
        if wanted:
            self._log(f"[运营面板] 写作台代号：{wanted} → linked")
            return {"ok": True, "message": LINKED.format(code=wanted)}
        old = before[-1] if before and isinstance(before[-1], str) and DESK_CODE.fullmatch(before[-1]) else "-"
        self._log(f"[运营面板] 写作台代号：{old} → unlinked")
        return {"ok": True, "message": UNLINKED}

    # —— 写作台整理结果 ——

    def desk_view(self, labels) -> Optional[DeskView]:
        """运营面板一页要的写作台那一份：每个面板代号对上了谁（「面板设置」那一格只读这一次）、写作台的代号表
        （5 分钟缓存）、整理结果（每个写作台代号 60 秒内只问一次，几个一起问）。写作台没接上回 None。"""
        if self.desk is None:
            return None
        codes = codes_on_panel(labels)
        mapping = self.desk_links()
        links = {code: link_of(code, mapping) for code in codes}
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            listed = pool.submit(self._codes)
            statuses = self.desk_statuses(codes, mapping) or {}
            found = listed.result()
        return DeskView(links=links, codes=found, statuses=statuses)

    def desk_statuses(self, codes, mapping: Optional[dict] = None) -> Optional[dict]:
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
            got = dict(zip(wanted, pool.map(self._status, wanted)))
        return {code: got[d] for code, d in desk_of.items() if d}

    def _status(self, code: str) -> ops_desk.DeskStatus:
        try:
            return self.desk.status(code)
        except Exception:                                       # noqa: BLE001 —— 这一小节说一句，页面照出
            return ops_desk.DeskStatus(ok=False)
