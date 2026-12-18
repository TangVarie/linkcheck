"""运营面板 → 写作台（2026-12-11 加，ops.py 用）：把方向、知识文件交给写作台的后台 AI 整理，读回整理结果。

四件事：`submit`（POST `{OPS_DESK_URL}/ops/context`）、`status`（GET `{OPS_DESK_URL}/ops/context?code=…`）、
`codes`（GET `{OPS_DESK_URL}/ops/codes`，写作台的代号表，12-11 晚加）、`extract`（POST `{OPS_DESK_URL}/ops/extract`，
把一份 PDF 读成字，给运营面板的「AI 找节点和指标」用，12-11 晚加：面板服务只有标准库，读不了 PDF），
约定见 docs/面板.md「运营面板」。12-18 加第五件：`knowledge` / `knowledge_act`（GET / POST `{OPS_DESK_URL}/ops/knowledge`，
运营面板「行业知识」页看、改写作台的行业知识库，见 ops_knowledge.py），不缓存（改完马上要看到）。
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
import hashlib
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
DEFAULT_READ_SLOTS = 1           # 写作台 /ops/* 共 2 个并发槽：状态/代号读最多占 1 槽，始终留 1 槽给上传与抽字
PATH = "/ops/context"
CODES_PATH = "/ops/codes"
CODES_SECONDS = 300.0            # 代号表读成了记 5 分钟
CODES_FAIL_SECONDS = 60.0        # 读挂了记 60 秒
EXTRACT_PATH = "/ops/extract"
EXTRACT_TIMEOUT = 30.0
KNOWLEDGE_PATH = "/ops/knowledge"
KNOWLEDGE_TIMEOUT = 10.0
# 写作台那头 POST 收的上限，同 deskcore/knowledge_ops.BODY_MAX_BYTES（12-18 续：自动起草的单子带着小红书摘要，放到 320 KB）
KNOWLEDGE_MAX_BYTES = 320 * 1024
# 行业知识库那一头的结果（REJECTED / DENIED / FAILED 共用）：ok、表还没建（写作台回 503 not_ready）。
OK, NOT_READY = "ok", "not_ready"
KNOWLEDGE_PROBLEMS_MAX = 20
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
    """读写作台的结果。`ok=False` 就是这次没读到（没接上不走这里，`Ops` 那头直接判）；
    `stale=True` 表示回包世代已过期或服务端版本低于已知版本，已被拦下（绝不写回缓存或覆盖新版界面）。"""

    ok: bool
    in_brief: bool = False
    projects: tuple = ()
    http: int = 0                # 没读到时写作台回的 HTTP 状态（0 = 没连上）
    stale: bool = False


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


@dataclass(frozen=True)
class Knowledge:
    """写作台行业知识库那一头回的（`knowledge` / `knowledge_act`）。`outcome`：ok（`data` 是写作台回的那个对象）/
    rejected（写作台回 400 / 409 / 413：`message` 是它那句，`problems` 是一句一句要改的，`conflict` = 409 两个人撞了）/
    denied（401 / 404：钥匙不对、写作台还没上这个接口）/ not_ready（503 not_ready：知识库的表还没建）/
    failed（超时、别的 5xx、回包读不懂；写作台说了一句的，`message` 是那一句）。"""

    outcome: str
    message: str = ""
    data: Optional[dict] = None
    problems: tuple = ()
    conflict: bool = False
    http: int = 0


class _Flight:
    """同一（授权主体、项目代号、输入版本）在途读取的合并凭证。"""

    __slots__ = ("done", "result")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.result: Any = None


def _freeze_version(value: Any) -> Any:
    """把调用方传入的 input_version 规范成可哈希键，保证 status / codes 永远不因入参形态抛 TypeError。"""
    if value is None or isinstance(value, (bool, int, float, str, bytes)):
        return value
    if isinstance(value, dict):
        return tuple(sorted((str(k), _freeze_version(v)) for k, v in value.items()))
    if isinstance(value, (list, tuple, set, frozenset)):
        items = (_freeze_version(v) for v in value)
        return tuple(sorted(items, key=repr)) if isinstance(value, (set, frozenset)) else tuple(items)
    return repr(value)


def project_max_version(project: DeskProject) -> Optional[int]:
    """从单个写作台项目的 card / newer_failed / history 提取已观测到的最高整数版本号；均无版本号时回 None。"""
    versions = [
        v for v in (
            project.card.version,
            project.card.newer_failed[0] if project.card.newer_failed else None,
            *(item[0] for item in project.history if isinstance(item, tuple) and item),
        )
        if isinstance(v, int)
    ]
    return max(versions) if versions else None


def status_versions(status: Optional[DeskStatus]) -> dict[str, int]:
    """提取 DeskStatus 中各项目的最高版本号映射 {项目名: 版本号}（供多实例版本单调核对与前端防回退使用）。"""
    if status is None or not status.ok:
        return {}
    out: dict[str, int] = {}
    for proj in status.projects:
        if not proj.name:
            continue
        mv = project_max_version(proj)
        if mv is not None:
            out[proj.name] = max(out.get(proj.name, 0), mv)
    return out


def correlate_upload(submitted_projects: tuple, status: Optional[DeskStatus] = None) -> dict[str, Any]:
    """核对上传回执（Submitted.projects）与写作台当前卡片状态（DeskStatus）的版本对应关系。

    规则（对齐 autowriter/deskcore/opsdoc.py 与 store.py 契约）：
    - 仅当上传回执带明确整数版本号且每个入队项目都能在当前状态中定位该版本时，`correlated=True`；
    - 仅当 `correlated=True` 且本次入队的目标版本在全部目标项目上都已变为 `ready`（`card.status=="ready"`
      且 `card.version == target_version`）时，`this_file_ready=True`；
    - 一旦回执未带版本号、项目列表变化、历史截断、处于 `duplicate` 复用旧版或服务端尚未追上版本，
      一律标记 `correlated=False`、`this_file_ready=False`、`mode="project_latest"`（只展示项目当前最新状态，
      绝不声称“本文件已整理完成”）。"""
    entries = [item for item in (submitted_projects or ()) if isinstance(item, (tuple, list)) and len(item) >= 3]
    if not entries:
        return {"correlated": False, "this_file_ready": False, "mode": "project_latest", "projects": []}
    by_name = {p.name: p for p in (status.projects if status is not None and status.ok else ()) if p.name}
    details = []
    all_correlated = True
    any_queued = False
    all_queued_ready = True
    for raw_name, res_kind, target_ver in entries:
        name = _str(raw_name)
        proj = by_name.get(name) if name else None
        obs_ver = project_max_version(proj) if proj is not None else None
        if res_kind == DUPLICATE and isinstance(target_ver, int):
            # 重复文件未触发新整理：版本号只代表既有版本，不能作为“本次新上传刚整理好”认领
            item_corr = proj is not None and obs_ver is not None and obs_ver >= target_ver
            if not item_corr:
                all_correlated = False
            details.append({
                "name": name, "submit_result": res_kind, "submitted_version": target_ver,
                "observed_version": obs_ver, "correlated": item_corr,
                "state": "duplicate_existing" if item_corr else "project_latest",
                "this_file_ready": False,
            })
            continue
        if res_kind != QUEUED or not isinstance(target_ver, int) or target_ver <= 0:
            all_correlated = False
            all_queued_ready = False
            details.append({
                "name": name, "submit_result": res_kind, "submitted_version": target_ver,
                "observed_version": obs_ver, "correlated": False,
                "state": "not_stored" if res_kind == "not_stored" else "project_latest",
                "this_file_ready": False,
            })
            continue
        any_queued = True
        if proj is None:
            # 尚未拉取 status 或该项目不在近 30 天活跃集内：只记目标版本，不能声称已整理完成
            if status is not None:
                all_correlated = False
            all_queued_ready = False
            details.append({
                "name": name, "submit_result": res_kind, "submitted_version": target_ver,
                "observed_version": None, "correlated": status is None,
                "state": "queued" if status is None else "project_latest",
                "this_file_ready": False,
            })
            continue
        hist_map = {v: st for v, st, _at in proj.history if isinstance(v, int)}
        card = proj.card
        item_corr = True
        item_ready = False
        if card.status == "ready" and card.version == target_ver:
            state = "ready"
            item_ready = True
        elif (card.newer_failed and card.newer_failed[0] == target_ver) or hist_map.get(target_ver) in ("failed", "invalid") or (
            card.status in ("failed", "invalid") and card.version == target_ver
        ):
            state = "failed"
        elif hist_map.get(target_ver) in OPEN_STATES or (
            card.version is None and card.status in OPEN_STATES and (not hist_map or max(hist_map) == target_ver)
        ) or (
            isinstance(card.version, int) and card.version < target_ver and card.open in OPEN_STATES
        ):
            state = "organizing"
        elif isinstance(card.version, int) and card.version > target_ver and target_ver in hist_map:
            state = "superseded"
        else:
            item_corr = False
            state = "project_latest"
        if not item_corr:
            all_correlated = False
        if not item_ready:
            all_queued_ready = False
        details.append({
            "name": name, "submit_result": res_kind, "submitted_version": target_ver,
            "observed_version": obs_ver, "correlated": item_corr,
            "state": state, "this_file_ready": item_ready,
        })
    correlated = bool(details) and all_correlated and (any_queued or all(
        d["state"] == "duplicate_existing" for d in details
    ))
    this_file_ready = bool(correlated and any_queued and all_queued_ready)
    return {
        "correlated": correlated,
        "this_file_ready": this_file_ready,
        "mode": "correlated_version" if correlated else "project_latest",
        "projects": details,
    }


class Desk:
    """写作台客户端。`send` 默认是 transport.request（永远不抛，回 Response），测试注入假的。"""

    def __init__(self, url: str, token: str, *, send: Callable[..., Any] = transport.request,
                 clock: Callable[[], float] = time.monotonic, log: Callable[[str], None] = print,
                 allow_http: bool = False, auth_subject: str = "",
                 read_slots: int = DEFAULT_READ_SLOTS, wait_timeout: Optional[float] = None):
        self.base = check_url(url, allow_http=allow_http)
        if not token:
            raise ValueError("OPS_DESK_TOKEN 是空的")
        if read_slots < 1:
            raise ValueError("read_slots 至少为 1")
        self._token = token
        self._auth_subject = auth_subject
        self._default_subject = self._subject("")
        self._send = send
        self._clock = clock
        self._log = log
        self._read_slots = int(read_slots)
        self._wait_timeout = float(STATUS_TIMEOUT if wait_timeout is None else max(0.01, wait_timeout))
        # 状态缓存 key: (subject_digest, code, input_version) -> (clock_ts, epoch, DeskStatus)
        self._cache: dict[tuple[str, str, Any], tuple[float, int, DeskStatus]] = {}
        # 代号表缓存 key: (subject_digest, input_version) -> (clock_ts, codes_epoch, Optional[tuple])
        self._codes_cache: dict[tuple[str, Any], tuple[float, int, Optional[tuple]]] = {}
        self._codes: Optional[tuple[float, Optional[tuple]]] = None
        # 单调世代与服务端已知最高版本：上传/失效推进 epoch，多实例读取比对 _min_versions
        self._epochs: dict[tuple[str, str], int] = {}
        self._codes_epochs: dict[str, int] = {}
        self._min_versions: dict[tuple[str, str], dict[str, int]] = {}
        self._submit_versions: dict[tuple[str, str], tuple[int, dict[str, int]]] = {}
        self._inflight: dict[tuple, _Flight] = {}
        self._lock = threading.Lock()
        self._slot_cond = threading.Condition(self._lock)
        self._active_reads = 0
        self._oldest_read_started = 0.0
        self._active_read_starts: list[float] = []
        self._denied_by_subject: dict[str, bool] = {}
        self.denied = False          # 默认授权主体最近一次写作台回的是 401 / 404（回 200 就清掉）

    def _subject(self, auth_subject: str = "", token: Optional[str] = None) -> str:
        eff_token = self._token if token is None else token
        eff_sub = auth_subject if auth_subject else self._auth_subject
        raw = f"{self.base}\0{eff_token}\0{eff_sub}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def is_denied(self, *, auth_subject: str = "") -> bool:
        subject = self._subject(auth_subject)
        with self._lock:
            if subject == self._default_subject:
                return self.denied
            return self._denied_by_subject.get(subject, False)

    def _seen(self, status: int, *, subject: Optional[str] = None) -> None:
        sub = self._default_subject if subject is None else subject
        with self._lock:
            if status in DENIED_HTTP:
                self._denied_by_subject[sub] = True
                if sub == self._default_subject:
                    self.denied = True
            elif status == 200:
                self._denied_by_subject[sub] = False
                if sub == self._default_subject:
                    self.denied = False

    def _headers(self, *, token: Optional[str] = None) -> dict[str, str]:
        bearer = self._token if token is None else token
        return {"Authorization": f"Bearer {bearer}",
                "Content-Type": "application/json; charset=utf-8",
                "Accept": "application/json"}

    def _acquire_read_slot(self) -> Optional[float]:
        """获取只读出站槽（默认最多 1 槽，给上传/抽字留足第 2 槽）。
        若前序健康读取逐个推进则顺次放行；一旦在途读卡死达到 `_wait_timeout`，当场释放排队者，绝不连环积压。"""
        with self._slot_cond:
            while self._active_reads >= self._read_slots:
                now_mono = time.monotonic()
                oldest = self._active_read_starts[0] if self._active_read_starts else now_mono
                held = now_mono - oldest
                if held >= self._wait_timeout:
                    return None
                self._slot_cond.wait(timeout=max(0.001, self._wait_timeout - held))
            stamp = time.monotonic()
            self._active_reads += 1
            self._active_read_starts.append(stamp)
            self._oldest_read_started = self._active_read_starts[0]
            return stamp

    def _release_read_slot(self, stamp: Optional[float]) -> None:
        if stamp is None:
            return
        with self._slot_cond:
            self._active_reads = max(0, self._active_reads - 1)
            try:
                self._active_read_starts.remove(stamp)
            except ValueError:
                if self._active_read_starts:
                    self._active_read_starts.pop(0)
            self._oldest_read_started = self._active_read_starts[0] if self._active_read_starts else 0.0
            self._slot_cond.notify_all()

    def _is_version_stale(self, subject: str, code: str, result: DeskStatus,
                          input_version: Any = None) -> bool:
        """核对回包各项目版本是否落后于本地已确认的服务端版本（或调用方指定的 input_version）。"""
        if not result.ok:
            return False
        known = self._min_versions.get((subject, code)) or {}
        req_ver = input_version if isinstance(input_version, int) and not isinstance(input_version, bool) and input_version > 0 else None
        if not known and req_ver is None:
            return False
        if not result.projects:
            if req_ver is not None:
                return True
            cur_epoch = self._epochs.get((subject, code), 0)
            sub_info = self._submit_versions.get((subject, code))
            return bool(sub_info and sub_info[0] == cur_epoch and sub_info[1])
        for proj in result.projects:
            floor = known.get(proj.name)
            if req_ver is not None:
                floor = req_ver if floor is None else max(floor, req_ver)
            if floor is None or floor <= 0:
                continue
            obs = project_max_version(proj)
            if obs is None:
                if proj.card.status in OPEN_STATES or proj.card.open in OPEN_STATES or proj.card.status == "unavailable":
                    continue
                return True
            if obs < floor:
                # 兼容 autowriter history 偶发读取为空但 card 已标明 ready=floor-1 且 open=pending/building 的合法中间态
                if not proj.history and proj.card.open in OPEN_STATES and obs == floor - 1:
                    continue
                return True
        return False

    def _record_observed_versions(self, subject: str, code: str, result: DeskStatus) -> None:
        observed = status_versions(result)
        if not observed:
            return
        cur = self._min_versions.setdefault((subject, code), {})
        for name, ver in observed.items():
            if ver > cur.get(name, 0):
                cur[name] = ver

    def _invalidate_code_locked(self, subject: str, code: str, projects: tuple = ()) -> int:
        new_epoch = self._epochs.get((subject, code), 0) + 1
        self._epochs[(subject, code)] = new_epoch
        stale_keys = [k for k in self._cache if k[0] == subject and k[1] == code]
        for k in stale_keys:
            self._cache.pop(k, None)
        submitted_ver_map: dict[str, int] = {}
        if projects:
            cur = self._min_versions.setdefault((subject, code), {})
            for item in projects:
                if not isinstance(item, (tuple, list)) or len(item) < 3:
                    continue
                name, res_kind, ver = item[0], item[1], item[2]
                if name and res_kind in (QUEUED, DUPLICATE) and isinstance(ver, int):
                    submitted_ver_map[name] = max(submitted_ver_map.get(name, 0), ver)
                    if ver > cur.get(name, 0):
                        cur[name] = ver
        self._submit_versions[(subject, code)] = (new_epoch, submitted_ver_map)
        return new_epoch

    def epoch_of(self, code: str, *, auth_subject: str = "") -> int:
        subject = self._subject(auth_subject)
        with self._lock:
            return self._epochs.get((subject, code), 0)

    def submit(self, code: str, kind: str, day: str, note: str, filename: str,
               data_bytes: bytes, *, auth_subject: str = "", token: Optional[str] = None) -> Submitted:
        """POST 一个文件。永远不抛：结果在 `Submitted.outcome` 里。"""
        subject = self._subject(auth_subject, token=token)
        body = json.dumps({"code": code, "kind": kind, "day": day, "note": note, "filename": filename,
                           "content_b64": base64.b64encode(data_bytes).decode("ascii")},
                          ensure_ascii=False)
        if len(body.encode("utf-8")) > MAX_REQUEST_BYTES:
            self._log(f"[运营面板] 交给写作台：{code} {len(data_bytes)} 字节，超过请求上限，没发")
            return Submitted(FAILED)
        try:
            resp = self._send("POST", self.base + PATH, self._headers(token=token), body, timeout=SUBMIT_TIMEOUT)
            status = int(getattr(resp, "status", 0) or 0)
        except Exception:                                       # noqa: BLE001 —— 永远不抛
            status = 0
            resp = None
        self._seen(status, subject=subject)
        payload = _json(resp) if resp is not None else None
        message = _str(payload.get("message")) if isinstance(payload, dict) else ""
        if status == 200 and isinstance(payload, dict) and payload.get("status") in ANSWERED:
            outcome = payload["status"]
            projects = tuple((_str(p.get("name")), _str(p.get("result")), _int(p.get("version")))
                             for p in payload.get("projects") or () if isinstance(p, dict))
            with self._lock:
                self._invalidate_code_locked(subject, code, projects)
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

    def status(self, code: str, *, auth_subject: str = "", input_version: Any = None,
               token: Optional[str] = None) -> DeskStatus:
        """GET 这个代号的整理结果。按（授权主体、项目代号、输入版本）合并同一时刻在途读取；
        上传推进世代或服务端版本回退时阻断旧回包写回缓存；超时释放等待者；永远不抛。"""
        subject = self._subject(auth_subject, token=token)
        norm_ver = _freeze_version(input_version)
        wait_deadline = time.monotonic() + self._wait_timeout
        cache_key = (subject, code, norm_ver)
        with self._lock:
            now = self._clock()
            epoch = self._epochs.get((subject, code), 0)
            hit = self._cache.get(cache_key)
            if hit is not None and hit[1] == epoch and now - hit[0] < CACHE_SECONDS:
                if not self._is_version_stale(subject, code, hit[2], norm_ver):
                    return hit[2]
                self._cache.pop(cache_key, None)
            ver_sig = tuple(sorted((self._min_versions.get((subject, code)) or {}).items()))
            flight_key = ("status", subject, code, epoch, ver_sig, norm_ver)
            flight = self._inflight.get(flight_key)
            leader = flight is None
            if leader:
                flight = _Flight()
                self._inflight[flight_key] = flight

        if not leader:
            remaining = max(0.0, wait_deadline - time.monotonic())
            if not flight.done.wait(timeout=remaining):
                return DeskStatus(ok=False, http=0)
            with self._lock:
                cur_epoch = self._epochs.get((subject, code), 0)
                if cur_epoch != epoch:
                    newer = self._cache.get(cache_key)
                    if newer is not None and newer[1] == cur_epoch and self._clock() - newer[0] < CACHE_SECONDS:
                        return newer[2]
                    return DeskStatus(ok=False, http=200, stale=True)
            return flight.result if isinstance(flight.result, DeskStatus) else DeskStatus(ok=False, http=0)

        slot_stamp: Optional[float] = None
        try:
            slot_stamp = self._acquire_read_slot()
            if slot_stamp is None:
                flight.result = DeskStatus(ok=False, http=0)
                return flight.result
            with self._lock:
                send_epoch = self._epochs.get((subject, code), 0)
                now2 = self._clock()
                hit2 = self._cache.get(cache_key)
                if hit2 is not None and hit2[1] == send_epoch and now2 - hit2[0] < CACHE_SECONDS:
                    if not self._is_version_stale(subject, code, hit2[2], norm_ver):
                        flight.result = hit2[2]
                        return hit2[2]
            url = self.base + PATH + "?" + urllib.parse.urlencode({"code": code})
            status_code = 0
            resp = None
            try:
                resp = self._send("GET", url, self._headers(token=token), "", timeout=STATUS_TIMEOUT)
                status_code = int(getattr(resp, "status", 0) or 0)
            except Exception:                                   # noqa: BLE001 —— 永远不抛，释放合并等待者
                status_code = 0
            self._seen(status_code, subject=subject)
            parsed = parse_status(_json(resp)) if status_code == 200 and resp is not None else None
            if parsed is None:
                self._log(f"[运营面板] 读写作台：{code} → 没读到（HTTP {status_code}）")
                result = DeskStatus(ok=False, http=status_code)
            else:
                result = parsed
            with self._lock:
                done_now = self._clock()
                cur_epoch = self._epochs.get((subject, code), 0)
                if cur_epoch != send_epoch:
                    # 在途期间发生了新上传/失效：严禁旧响应反写回 60 秒缓存或覆盖新版结果
                    newer = self._cache.get(cache_key)
                    if newer is not None and newer[1] == cur_epoch and done_now - newer[0] < CACHE_SECONDS:
                        flight.result = newer[2]
                    else:
                        flight.result = DeskStatus(ok=False, http=status_code, stale=True)
                    return flight.result
                if result.ok and self._is_version_stale(subject, code, result, norm_ver):
                    self._log(f"[运营面板] 读写作台：{code} → 拦下旧版回包")
                    flight.result = DeskStatus(ok=False, http=status_code, stale=True)
                    return flight.result
                if result.ok:
                    self._record_observed_versions(subject, code, result)
                self._cache[cache_key] = (done_now, cur_epoch, result)
                flight.result = result
                return result
        finally:
            self._release_read_slot(slot_stamp)
            with self._lock:
                if self._inflight.get(flight_key) is flight:
                    self._inflight.pop(flight_key, None)
            flight.done.set()

    def codes(self, *, fresh: bool = False, auth_subject: str = "", input_version: Any = None,
              token: Optional[str] = None) -> Optional[list]:
        """GET 写作台的代号表 → [DeskCode, …]（写作台给的先后）；没读到是 None。读成了 5 分钟内、读挂了 60 秒内
        不再问（`fresh` 不看缓存，现读一遍再记上）。同权限并发冷开自动合并在途请求；永远不抛。"""
        subject = self._subject(auth_subject, token=token)
        norm_ver = _freeze_version(input_version)
        wait_deadline = time.monotonic() + self._wait_timeout
        cache_key = (subject, norm_ver)
        with self._lock:
            now = self._clock()
            if fresh:
                codes_epoch = self._codes_epochs.get(subject, 0) + 1
                self._codes_epochs[subject] = codes_epoch
                for k in [k for k in self._codes_cache if k[0] == subject]:
                    self._codes_cache.pop(k, None)
                if subject == self._default_subject:
                    self._codes = None
            else:
                codes_epoch = self._codes_epochs.get(subject, 0)
                hit = self._codes_cache.get(cache_key)
                if hit is not None and hit[1] == codes_epoch:
                    ttl = CODES_SECONDS if hit[2] is not None else CODES_FAIL_SECONDS
                    if now - hit[0] < ttl:
                        return None if hit[2] is None else list(hit[2])
            flight_key = ("codes", subject, codes_epoch, norm_ver)
            flight = self._inflight.get(flight_key)
            leader = flight is None
            if leader:
                flight = _Flight()
                self._inflight[flight_key] = flight

        if not leader:
            remaining = max(0.0, wait_deadline - time.monotonic())
            if not flight.done.wait(timeout=remaining):
                return None
            return None if flight.result is None else list(flight.result)

        slot_stamp: Optional[float] = None
        try:
            slot_stamp = self._acquire_read_slot()
            if slot_stamp is None:
                flight.result = None
                return None
            if not fresh:
                with self._lock:
                    cur_ce = self._codes_epochs.get(subject, 0)
                    hit2 = self._codes_cache.get(cache_key)
                    if hit2 is not None and hit2[1] == cur_ce:
                        ttl2 = CODES_SECONDS if hit2[2] is not None else CODES_FAIL_SECONDS
                        if self._clock() - hit2[0] < ttl2:
                            flight.result = hit2[2]
                            return None if hit2[2] is None else list(hit2[2])
            status = 0
            found: Optional[tuple] = None
            try:
                resp = self._send("GET", self.base + CODES_PATH, self._headers(token=token), "", timeout=STATUS_TIMEOUT)
                status = int(getattr(resp, "status", 0) or 0)
                self._seen(status, subject=subject)
                parsed = parse_codes(_json(resp)) if status == 200 else None
                found = None if parsed is None else tuple(parsed)
            except Exception:                                   # noqa: BLE001 —— 永远不抛，算这次没读到
                found = None
            if found is None:
                self._log(f"[运营面板] 读写作台代号表 → 没读到（HTTP {status}）")
            else:
                self._log(f"[运营面板] 读写作台代号表 → {len(found)} 个代号")
            with self._lock:
                done_now = self._clock()
                cur_ce = self._codes_epochs.get(subject, 0)
                if cur_ce == codes_epoch:
                    self._codes_cache[cache_key] = (done_now, codes_epoch, found)
                    if subject == self._default_subject and input_version is None:
                        self._codes = (done_now, found)
                flight.result = found
            return None if found is None else list(found)
        finally:
            self._release_read_slot(slot_stamp)
            with self._lock:
                if self._inflight.get(flight_key) is flight:
                    self._inflight.pop(flight_key, None)
            flight.done.set()

    def extract(self, filename: str, data_bytes: bytes, *, auth_subject: str = "",
                token: Optional[str] = None) -> Extracted:
        """POST 一个文件让写作台读成字（不缓存、写作台那边也不存）。永远不抛；日志一行，只打字节数、字数、HTTP 状态。"""
        subject = self._subject(auth_subject, token=token)
        body = json.dumps({"filename": filename, "content_b64": base64.b64encode(data_bytes).decode("ascii")},
                          ensure_ascii=False)
        if len(body.encode("utf-8")) > MAX_REQUEST_BYTES:
            self._log(f"[运营面板] 写作台读字：{len(data_bytes)} 字节，超过请求上限，没发")
            return Extracted(FAILED)
        status = 0
        payload: Any = None
        try:
            resp = self._send("POST", self.base + EXTRACT_PATH, self._headers(token=token), body,
                              timeout=EXTRACT_TIMEOUT)
            status = int(getattr(resp, "status", 0) or 0)
            self._seen(status, subject=subject)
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

    # —— 行业知识库（12-18）——

    def knowledge(self, *, pack: str = "", key: str = "", auth_subject: str = "",
                  token: Optional[str] = None) -> Knowledge:
        """GET 写作台的行业知识库：全部包、各代号的订阅；带 `pack` 另给这个包的全部条目，再带 `key` 只给这一条和最近几版。
        不缓存（团队刚改完要马上看到）；占一个读槽（和读卡、读代号表一样，给交文件留一个）。永远不抛；日志一行，只打
        HTTP 状态和结果。"""
        query = {k: v for k, v in (("pack", pack), ("key", key)) if v}
        url = self.base + KNOWLEDGE_PATH + ("?" + urllib.parse.urlencode(query) if query else "")
        stamp = self._acquire_read_slot()
        if stamp is None:
            self._log("[运营面板] 读行业知识库 → 没读到（写作台忙）")
            return Knowledge(FAILED)
        try:
            return self._knowledge_call("GET", url, "", "读行业知识库", auth_subject=auth_subject, token=token)
        finally:
            self._release_read_slot(stamp)

    def knowledge_act(self, payload: dict, *, auth_subject: str = "", token: Optional[str] = None) -> Knowledge:
        """POST 一次改动（`{action, …}`，ops_knowledge 收拾好的）。永远不抛；日志一行，只打动作、HTTP 状态和结果，
        名字、条目内容一个字都不打。"""
        action = payload.get("action") if isinstance(payload, dict) else ""
        body = json.dumps(payload, ensure_ascii=False)
        what = f"改行业知识库（{action if action in ('save', 'status', 'pack', 'subscribe', 'draft') else '?'}）"
        if len(body.encode("utf-8")) > KNOWLEDGE_MAX_BYTES:
            self._log(f"[运营面板] {what} → 太大，没发")
            return Knowledge(REJECTED, "一次交的字太多了")
        return self._knowledge_call("POST", self.base + KNOWLEDGE_PATH, body, what,
                                    auth_subject=auth_subject, token=token)

    def _knowledge_call(self, method: str, url: str, body: str, what: str, *, auth_subject: str,
                        token: Optional[str]) -> Knowledge:
        subject = self._subject(auth_subject, token=token)
        status = 0
        payload: Any = None
        try:
            resp = self._send(method, url, self._headers(token=token), body, timeout=KNOWLEDGE_TIMEOUT)
            status = int(getattr(resp, "status", 0) or 0)
            self._seen(status, subject=subject)
            payload = _json(resp)
        except Exception:                                       # noqa: BLE001 —— 永远不抛，算这次没成
            status = 0
        result = parse_knowledge(status, payload)
        self._log(f"[运营面板] {what} → {result.outcome}（HTTP {status}）")
        return result

    def forget(self, code: str, *, auth_subject: str = "", token: Optional[str] = None) -> None:
        """推进这个代号的失效世代并清掉缓存（上传、重新交成功以后）。"""
        subject = self._subject(auth_subject, token=token)
        with self._lock:
            self._invalidate_code_locked(subject, code)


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


def parse_knowledge(status: int, payload: Any) -> Knowledge:
    """写作台 /ops/knowledge 的回包 → Knowledge。**纯函数。** 写作台回的话只取字符串（`message`、`problems` 里的每一句），
    别的形状一律不要。"""
    said = _str(payload.get("message")) if isinstance(payload, dict) else ""
    if status == 200:
        if isinstance(payload, dict):
            return Knowledge(OK, said, data=payload, http=status)
        return Knowledge(FAILED, http=status)
    if status in DENIED_HTTP:
        return Knowledge(DENIED, http=status)
    if status in (400, 409, 413):
        raw = payload.get("problems") if isinstance(payload, dict) else None
        problems = tuple(p for p in (raw if isinstance(raw, list) else ()) if isinstance(p, str) and p)
        return Knowledge(REJECTED, said, problems=problems[:KNOWLEDGE_PROBLEMS_MAX], conflict=status == 409,
                         http=status)
    if status == 503 and isinstance(payload, dict) and payload.get("error") == NOT_READY:
        return Knowledge(NOT_READY, said, http=status)
    return Knowledge(FAILED, said if status >= 500 else "", http=status)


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
