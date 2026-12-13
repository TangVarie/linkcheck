"""运营面板 → 写作台（2026-12-11 加，ops.py 用）：把方向、知识文件交给写作台的后台 AI 整理，读回整理结果。

四件事：`submit`（POST `{OPS_DESK_URL}/ops/context`）、`status`（GET `{OPS_DESK_URL}/ops/context?code=…`）、
`codes`（GET `{OPS_DESK_URL}/ops/codes`，写作台的代号表，12-11 晚加）、`extract`（POST `{OPS_DESK_URL}/ops/extract`，
把一份 PDF 读成字，给运营面板的「AI 找节点和指标」用，12-11 晚加：面板服务只有标准库，读不了 PDF），
约定见 docs/面板.md「运营面板」。
服务对服务，请求头 `Authorization: Bearer <OPS_DESK_TOKEN>`，钥匙不进浏览器。

这里的 `code` 一律是**写作台代号**（`[A-Z0-9]{1,32}`，`DESK_CODE`）：面板上的项目代号先在 ops.py 换成写作台代号
（人在运营面板上对上的，或者面板代号本身就是这种），没对上的根本不来问写作台。

* 两个环境变量**都可选**：`OPS_DESK_URL`（写作台的 https 根地址）、`OPS_DESK_TOKEN`。缺一个就是没接上
  （`from_env` 回 None），运营面板照常增改删、照常存原文件。
* 地址只认 https（测试可以注入 `allow_http=True`）。
* `status` 同一个代号 60 秒内只问一次（进程内缓存，读挂了也记 60 秒，免得写作台慢的时候每开一次页面都等 5 秒）；
  `submit` 交成功以后清掉这个代号的缓存，刷新页面就能看到「整理中」。
* `codes` 读成了记 5 分钟，读挂了（404 = 写作台还没上这个接口、别的非 200、回包读不懂）记 60 秒、回 None；
  `fresh=True`（运营面板上点「对上」时）不看缓存现读一遍。
* `extract` 不缓存、不存东西：写作台回 `{"chars","text","truncated"}`（前 4 万字）；422 `no_text` = 读不出字
  （扫描件、图片）；别的都算这次没读成。
* 写作台回 401（钥匙不对）/ 404（没开这几个路由，或者写作台还是旧版本）：交文件算 `denied`（重交没用，截图发 owner），
  读卡带上 HTTP 状态；客户端记住最近一次是不是这样（`denied`，回 200 就清掉），页面在页头说一句（12-13 加）。
* **日志只打写作台代号、字节数、状态、个数**：文件内容、文件名、一句话说明、面板上的项目名、写作台的项目名一个字都不打
  （`extract` 只打字节数、字数和 HTTP 状态）。
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from . import transport

SUBMIT_TIMEOUT = 30.0
STATUS_TIMEOUT = 5.0
CACHE_SECONDS = 60.0
MAX_REQUEST_BYTES = 15 * 1024 * 1024
PATH = "/ops/context"
CODES_PATH = "/ops/codes"
CODES_SECONDS = 300.0            # 代号表读成了记 5 分钟
CODES_FAIL_SECONDS = 60.0        # 读挂了记 60 秒
EXTRACT_PATH = "/ops/extract"
EXTRACT_TIMEOUT = 30.0
# 写作台认的代号：大写字母、数字，1～32 个（`DEMO`、`DEMO2`、`X9`）。
DESK_CODE = re.compile(r"[A-Z0-9]{1,32}")
CARD_STATES = ("none", "pending", "building", "ready", "failed", "invalid", "unavailable")
HISTORY_MAX = 5
GAPS_MAX = 12

QUEUED, NO_PROJECT, REJECTED, FAILED = "queued", "no_project", "rejected", "failed"
# `extract` 的结果（FAILED 共用）。
READ, NO_TEXT = "read", "no_text"
DUPLICATE, PARTIAL = "duplicate", "partial"
# 写作台回 401 / 404：不是一会儿就好的那种，交文件、读卡、读代号表都一样（12-13 加，见模块说明）。
DENIED = "denied"
DENIED_HTTP = (401, 404)
# 卡上的失败类别：写作台只回小写字母和下划线（project_context.error_class 的样子），别的一律当 other。
ERROR_CLASS = re.compile(r"[a-z_]{1,40}")
OPEN_STATES = ("pending", "building")
# 写作台回 200 时认的几种：交上了、代号没对上、这份之前传过（没重复整理）、只存上一部分。都把写作台那句话原样给人看。
ANSWERED = (QUEUED, NO_PROJECT, DUPLICATE, PARTIAL)


@dataclass(frozen=True)
class Submitted:
    """交给写作台的结果。`outcome`：queued（交上了）/ no_project（代号没对上写作台项目）/
    duplicate（这份之前传过，写作台没重复整理）/ partial（几个写作台项目里只存上一部分）/
    rejected（写作台回 4xx，`message` 是它回的那句）/ denied（写作台回 401 / 404：钥匙不对、没开这个接口）/
    failed（超时、5xx、回包读不懂；写作台 5xx 时说了一句的，`message` 是那一句）。"""

    outcome: str
    message: str = ""
    http: int = 0
    chars: int = 0
    projects: tuple = ()


@dataclass(frozen=True)
class Card:
    """一个写作台项目的背景卡。后四样 12-13 加（写作台 TangVarie/autowriter#214），旧写作台不回就是空的：
    `error_class` 失败那一版的类别（status 是 failed 时）；`open` / `open_at` 整理好的卡后面又传了一版、
    正在攒 / 整理（pending / building）和那一版进来的时刻，status 是 pending / building 时 `open_at` 就是它自己的；
    `newer_failed` 整理好的卡后面又有一版没整理成：(版本, 类别)。"""

    status: str = "none"
    version: Optional[int] = None
    at: str = ""
    show: str = ""
    gaps: tuple = ()
    error_class: str = ""
    open: str = ""
    open_at: str = ""
    newer_failed: Optional[tuple] = None


@dataclass(frozen=True)
class DeskProject:
    name: str
    card: Card
    history: tuple = ()          # ((version, status, at), …)，新的在前，最多 5 版


@dataclass(frozen=True)
class DeskStatus:
    """读写作台的结果。`ok=False` 就是这次没读到（没接上不走这里，`Ops` 那头直接判）。"""

    ok: bool
    in_brief: bool = False
    projects: tuple = ()
    http: int = 0                # 没读到时写作台回的 HTTP 状态（0 = 没连上）


@dataclass(frozen=True)
class DeskCode:
    """写作台代号表的一项：代号、近 30 天写过稿的写作台项目名（只有这些会拿到背景卡）、
    对上了这个代号但近 30 天没写稿的有几个。"""

    code: str
    projects: tuple = ()
    inactive: int = 0


@dataclass(frozen=True)
class Extracted:
    """`extract` 的结果。`outcome`：read（读出字了，`text` 是前 4 万字，`truncated` = 后面还有）/
    no_text（写作台回 422 no_text：扫描件、图片这种读不出字）/ failed（超时、别的状态、回包读不懂）。"""

    outcome: str
    text: str = ""
    chars: int = 0
    truncated: bool = False
    http: int = 0


class Desk:
    """写作台客户端。`send` 默认是 transport.request（永远不抛，回 Response），测试注入假的。"""

    def __init__(self, url: str, token: str, *, send: Callable[..., Any] = transport.request,
                 clock: Callable[[], float] = time.monotonic, log: Callable[[str], None] = print,
                 allow_http: bool = False):
        self.base = check_url(url, allow_http=allow_http)
        if not token:
            raise ValueError("OPS_DESK_TOKEN 是空的")
        self._token = token
        self._send = send
        self._clock = clock
        self._log = log
        self._cache: dict[str, tuple[float, DeskStatus]] = {}
        self._codes: Optional[tuple[float, Optional[tuple]]] = None
        self._lock = threading.Lock()
        self.denied = False          # 最近一次写作台回的是 401 / 404（回 200 就清掉）

    def _seen(self, status: int) -> None:
        if status in DENIED_HTTP:
            self.denied = True
        elif status == 200:
            self.denied = False

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json; charset=utf-8",
                "Accept": "application/json"}

    def submit(self, code: str, kind: str, day: str, note: str, filename: str,
               data_bytes: bytes) -> Submitted:
        """POST 一个文件。永远不抛：结果在 `Submitted.outcome` 里。"""
        body = json.dumps({"code": code, "kind": kind, "day": day, "note": note, "filename": filename,
                           "content_b64": base64.b64encode(data_bytes).decode("ascii")},
                          ensure_ascii=False)
        if len(body.encode("utf-8")) > MAX_REQUEST_BYTES:
            self._log(f"[运营面板] 交给写作台：{code} {len(data_bytes)} 字节，超过请求上限，没发")
            return Submitted(FAILED)
        resp = self._send("POST", self.base + PATH, self._headers(), body, timeout=SUBMIT_TIMEOUT)
        status = int(getattr(resp, "status", 0) or 0)
        self._seen(status)
        payload = _json(resp)
        message = _str(payload.get("message")) if isinstance(payload, dict) else ""
        if status == 200 and isinstance(payload, dict) and payload.get("status") in ANSWERED:
            outcome = payload["status"]
            projects = tuple((_str(p.get("name")), _str(p.get("result")), _int(p.get("version")))
                             for p in payload.get("projects") or () if isinstance(p, dict))
            self.forget(code)
            self._log(f"[运营面板] 交给写作台：{code} {len(data_bytes)} 字节 → {outcome}，{len(projects)} 个项目")
            return Submitted(outcome, message, status, _int(payload.get("chars")) or 0, projects)
        if status in DENIED_HTTP:
            self._log(f"[运营面板] 交给写作台：{code} {len(data_bytes)} 字节 → 写作台不认（HTTP {status}）")
            return Submitted(DENIED, "", status)
        if 400 <= status < 500 and message:
            self._log(f"[运营面板] 交给写作台：{code} {len(data_bytes)} 字节 → HTTP {status}")
            return Submitted(REJECTED, message, status)
        self._log(f"[运营面板] 交给写作台：{code} {len(data_bytes)} 字节 → 没成功（HTTP {status}）")
        return Submitted(FAILED, message if status >= 500 else "", status)

    def status(self, code: str) -> DeskStatus:
        """GET 这个代号的整理结果。60 秒内同一个代号只问一次；永远不抛。"""
        now = self._clock()
        with self._lock:
            hit = self._cache.get(code)
            if hit and now - hit[0] < CACHE_SECONDS:
                return hit[1]
        url = self.base + PATH + "?" + urllib.parse.urlencode({"code": code})
        resp = self._send("GET", url, self._headers(), "", timeout=STATUS_TIMEOUT)
        status = int(getattr(resp, "status", 0) or 0)
        self._seen(status)
        result = parse_status(_json(resp)) if status == 200 else None
        if result is None:
            self._log(f"[运营面板] 读写作台：{code} → 没读到（HTTP {status}）")
            result = DeskStatus(ok=False, http=status)
        with self._lock:
            self._cache[code] = (now, result)
        return result

    def codes(self, *, fresh: bool = False) -> Optional[list]:
        """GET 写作台的代号表 → [DeskCode, …]（写作台给的先后）；没读到是 None。读成了 5 分钟内、读挂了 60 秒内
        不再问（`fresh` 不看缓存，现读一遍再记上）。永远不抛；日志一行，只打个数或 HTTP 状态。"""
        now = self._clock()
        with self._lock:
            hit = self._codes
            if hit is not None and not fresh:
                ttl = CODES_SECONDS if hit[1] is not None else CODES_FAIL_SECONDS
                if now - hit[0] < ttl:
                    return None if hit[1] is None else list(hit[1])
        status = 0
        found: Optional[tuple] = None
        try:
            resp = self._send("GET", self.base + CODES_PATH, self._headers(), "", timeout=STATUS_TIMEOUT)
            status = int(getattr(resp, "status", 0) or 0)
            self._seen(status)
            parsed = parse_codes(_json(resp)) if status == 200 else None
            found = None if parsed is None else tuple(parsed)
        except Exception:                                       # noqa: BLE001 —— 永远不抛，算这次没读到
            found = None
        if found is None:
            self._log(f"[运营面板] 读写作台代号表 → 没读到（HTTP {status}）")
        else:
            self._log(f"[运营面板] 读写作台代号表 → {len(found)} 个代号")
        with self._lock:
            self._codes = (now, found)
        return None if found is None else list(found)

    def extract(self, filename: str, data_bytes: bytes) -> Extracted:
        """POST 一个文件让写作台读成字（不缓存、写作台那边也不存）。永远不抛；日志一行，只打字节数、字数、HTTP 状态。"""
        body = json.dumps({"filename": filename, "content_b64": base64.b64encode(data_bytes).decode("ascii")},
                          ensure_ascii=False)
        if len(body.encode("utf-8")) > MAX_REQUEST_BYTES:
            self._log(f"[运营面板] 写作台读字：{len(data_bytes)} 字节，超过请求上限，没发")
            return Extracted(FAILED)
        status = 0
        payload: Any = None
        try:
            resp = self._send("POST", self.base + EXTRACT_PATH, self._headers(), body, timeout=EXTRACT_TIMEOUT)
            status = int(getattr(resp, "status", 0) or 0)
            self._seen(status)
            payload = _json(resp)
        except Exception:                                       # noqa: BLE001 —— 永远不抛，算这次没读成
            status = 0
        if status == 200 and isinstance(payload, dict) and isinstance(payload.get("text"), str):
            text = payload["text"]
            chars = _int(payload.get("chars"))
            self._log(f"[运营面板] 写作台读字：{len(data_bytes)} 字节 → {len(text)} 字"
                      f"{'（截断）' if payload.get('truncated') is True else ''}")
            return Extracted(READ, text, chars if chars is not None else len(text),
                             payload.get("truncated") is True, status)
        if status == 422 and isinstance(payload, dict) and payload.get("error") == NO_TEXT:
            self._log(f"[运营面板] 写作台读字：{len(data_bytes)} 字节 → 读不出字")
            return Extracted(NO_TEXT, http=status)
        self._log(f"[运营面板] 写作台读字：{len(data_bytes)} 字节 → 没读成（HTTP {status}）")
        return Extracted(FAILED, http=status)

    def forget(self, code: str) -> None:
        """清掉这个代号的缓存（上传、重新交成功以后）。"""
        with self._lock:
            self._cache.pop(code, None)


def check_url(url: str, *, allow_http: bool = False) -> str:
    """写作台根地址：只认 https（测试可以放 http），不带查询串和 #；回去掉末尾 / 的样子。不对就抛 ValueError。"""
    text = (url or "").strip()
    parts = urllib.parse.urlsplit(text)
    schemes = ("https", "http") if allow_http else ("https",)
    if parts.scheme not in schemes or not parts.netloc or parts.query or parts.fragment or "@" in parts.netloc:
        raise ValueError("OPS_DESK_URL 要是 https:// 开头的地址")
    return text.rstrip("/")


def from_env(env: Optional[Mapping[str, str]] = None, *, log: Callable[[str], None] = print,
             **kwargs) -> Optional[Desk]:
    """从环境变量建客户端。缺一个、地址不是 https → None（没接上，面板照常）。"""
    import os
    env = os.environ if env is None else env
    url = (env.get("OPS_DESK_URL") or "").strip()
    token = (env.get("OPS_DESK_TOKEN") or "").strip()
    if not url or not token:
        return None
    try:
        return Desk(url, token, log=log, **kwargs)
    except ValueError:
        log("[运营面板] OPS_DESK_URL 不是 https 地址，写作台这次不接")
        return None


def parse_status(payload: Any) -> Optional[DeskStatus]:
    """GET 的回包 → DeskStatus。形状不对回 None（= 这次没读到）。**纯函数。**"""
    if not isinstance(payload, dict) or not isinstance(payload.get("projects", []), list):
        return None
    projects = []
    for item in payload.get("projects") or ():
        if not isinstance(item, dict):
            continue
        raw = item.get("card") if isinstance(item.get("card"), dict) else {}
        state = _str(raw.get("status")) or "none"
        opened = _str(raw.get("open"))
        newer = raw.get("newer_failed")
        card = Card(status=state if state in CARD_STATES else "unavailable",
                    version=_int(raw.get("version")), at=_str(raw.get("at")), show=_str(raw.get("show")),
                    gaps=tuple(_str(g) for g in (raw.get("gaps") if isinstance(raw.get("gaps"), list) else [])
                               if _str(g))[:GAPS_MAX],
                    error_class=_class(raw.get("error_class")),
                    open=opened if opened in OPEN_STATES else "", open_at=_str(raw.get("open_at")),
                    newer_failed=((_int(newer.get("version")), _class(newer.get("error_class")) or "other")
                                  if isinstance(newer, dict) else None))
        history = tuple((_int(h.get("version")), _str(h.get("status")), _str(h.get("at")))
                        for h in (item.get("history") or ())[:HISTORY_MAX] if isinstance(h, dict))
        projects.append(DeskProject(name=_str(item.get("name")), card=card, history=history))
    return DeskStatus(ok=True, in_brief=payload.get("in_brief") is True, projects=tuple(projects))


def parse_codes(payload: Any) -> Optional[list]:
    """GET /ops/codes 的回包 → [DeskCode, …]。`codes` 不是列表回 None（= 这次没读到）；单个项形状不对、代号不是
    `[A-Z0-9]{1,32}`、和前面重了的跳过。**纯函数。**"""
    if not isinstance(payload, dict) or not isinstance(payload.get("codes"), list):
        return None
    found, seen = [], set()
    for item in payload["codes"]:
        if not isinstance(item, dict):
            continue
        code = item.get("code")
        if not isinstance(code, str) or not DESK_CODE.fullmatch(code) or code in seen:
            continue
        raw = item.get("projects")
        projects = tuple(p.strip() for p in (raw if isinstance(raw, list) else ())
                         if isinstance(p, str) and p.strip())
        inactive = _int(item.get("inactive"))
        found.append(DeskCode(code=code, projects=projects, inactive=max(0, inactive or 0)))
        seen.add(code)
    return found


def _class(value: Any) -> str:
    """失败类别：没有是空串，样子不对的一律 other（不把写作台回的别的字放上页面）。"""
    if value is None or value == "":
        return ""
    return value if isinstance(value, str) and ERROR_CLASS.fullmatch(value) else "other"


def _json(resp: Any) -> Any:
    try:
        return json.loads(getattr(resp, "body", "") or "")
    except (TypeError, ValueError):
        return None


def _str(value: Any) -> str:
    return value if isinstance(value, str) else ("" if value is None or isinstance(value, (dict, list)) else str(value))


def _int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None
