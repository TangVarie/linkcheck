"""飞书多维表格读写。

用企业自建应用 + tenant_access_token，不用扣子的官方飞书插件——后者走的是
用户级 OAuth，绑在某个具体人的飞书身份上，无人值守的定时任务里那个人离职、
改密码或撤销授权，整条链路就断了，而且断得很安静。

上线前必做的两件事，漏了必报错：
1. 应用要开 bitable:app 权限
2. 要在**那张多维表格**里「添加文档应用」把这个应用加成协作者
   （只发布应用不加协作者 → 99991672 权限错误）
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional

from . import transport

BASE = "https://open.feishu.cn/open-apis"

# 官方文档（app-table-record/batch_update）写明单次最多 500 条记录。
# 早期注释说「文档上限 1000，这里取一半」是过时信息：500 就是硬上限本身。
BATCH_SIZE = 500
# 新增记录的单次上限是 1000（和 batch_update 的 500 不是一个数）。
# 单独一个常量：共用一个的话，哪天改了其中一边就会静默超限。


def _parse_uuid(text: str):
    """解析失败返回 None——校验用，不该因为一个坏字符串抛出去。"""
    try:
        return uuid.UUID(text)
    except (ValueError, AttributeError, TypeError):
        return None


def idempotency_key(seed: str = "") -> str:
    """把任意字符串变成飞书收得下的 `client_token`。

    飞书要求它是**标准 UUID**，格式不对整条 batch_create 直接报
    `Invalid client token, make sure that it complies with the specification.`
    调用方拼出来的幂等键（面板的「加进清单」拼的是 `add-<表链接>-<项目名>`）
    带着 `://`、`?`、空格和中文，原样送过去必挂——这是真出过的线上故障。

    文档原话是「格式为标准的 **uuidv4**」，示例
    `xxxxxxxx-xxxx-4xxx-xxxx-xxxxxxxxxxxx`（8-4-4-4-12）。**版本位必须是 4**——
    UUIDv5 也是规范 UUID，但飞书照样拒（线上就是这么第二次红的）。

    `seed` 非空 → SHA-256 取前 16 字节，交给 `uuid.UUID(..., version=4)`
    按 RFC 4122 把版本位和 variant 位改好。这样**同样的 seed 永远算出
    同一个键**（幂等语义一点没丢），同时又是 v4 形状。
    `seed` 为空 → uuid4，随机。

    别拿「`uuid.UUID()` 解析得过」当判据：Python 的解析器很宽松，
    `secrets.token_hex(16)` 那种没有连字符的 32 位十六进制串它照收，飞书不收。
    """
    if not seed:
        return str(uuid.uuid4())
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    return str(uuid.UUID(bytes=digest[:16], version=4))


BATCH_CREATE_SIZE = 1000

# 值得二分定位的**行级**错误码：这一行的问题不影响别的行，隔离出来其余照写。
# 表级错误（权限 91403/99991672、列名 1254045、token 失效、网络中断）会让每个
# 子分片同样失败——对 500 行的分片，二分会把一次失败放大成近千次请求，
# 既拖垮任务超时又在捶打飞书接口，必须立刻向上抛。
#
# ⚠️ 这张表按官方 batch_update 文档校对过一次。改之前先去查文档，别猜：
# 1254291 曾被当成「多选选项不存在」而进了这个集合，那是**写冲突**——
# 二分会把一次冲突放大成 2n-1 次立即重试，恰好在冲突最严重的时候
# 用最大的请求量去捶打同一张表。
_ROW_LEVEL_CODES = frozenset({
    1254043,   # RecordIdNotFound：record_id 不存在（写回前行刚被删）—— 官方码
    1254005,   # 历史上见过的同义码，保留：它同样只影响这一行
    1254060,   # 字段值类型不对（某一行的坏值）
})

# 写冲突：同一张表被并发写、或请求过快。这是**整块**的问题，不是某一行的问题。
# 正确处置是整块退避后重发（带 jitter），而不是拆分——拆分只会制造更多并发。
WRITE_CONFLICT_CODE = 1254291
# 冲突重试次数与基准退避。总等待上限 ≈ base*(1+2+4)，够穿过一次人工批量编辑。
_CONFLICT_ATTEMPTS = 4
_CONFLICT_BASE_DELAY = 1.0

# 限流：TooManyRequest ——「请求过快，稍后重试」。被频控挡在门外、**没有执行**，
# 所以读和写都能原样重发（这一点和 1254002 不同，那个可能其实写进去了）。
# 2026-11 线上：sweep 从一天三轮改成每 5 分钟一轮之后，和面板每分钟一次的读表
# 撞在一起，面板上一张表报「读记录失败：[1254290] TooManyRequest」。原来它不在
# 任何重试名单里：读就是这张表这一轮整张跳过，写就是**已经付过钱的结果写不回去**。
RATE_LIMIT_CODE = 1254290

# 读接口上「飞书说过一会儿再试」的业务码，按官方 records/search 文档的错误码表：
# * 1254002 Fail ——「如果该报错偶尔发生，可能是服务器超时或不稳定，请重试解决」。
#   2026-10 线上实测：queue 模式里两张表同一轮各报一次、其余表照常、之后自己好了。
#   它是 **HTTP 200** 带业务码，传输层看到的是成功响应，根本不会重试——原来一次
#   抖动就是「这张表这一轮整张跳过」。
# * 1254607 Data not ready ——「建议等待一段时间后重试」。HTTP 400，传输层同样不重试。
# * 1254290 TooManyRequest ——「请求过快，稍后重试」，见 RATE_LIMIT_CODE。
# * 1254291 写冲突 ——「表正在被别的请求写」。读本身不写，却也会撞上它：
#   2026-11-09 线上，sweep 读 SPX 时回了它（那一轮没有任何写，前一轮 queue
#   已经结束——多半是有人在飞书里批量改、或者表上的自动化在写）。不在名单里的话
#   一次撞车就是这张表这一轮整张跳过、退出码 1，Railway 记成 Crashed。
# * 1255001 InternalError —— 飞书自己的内部错误。2026-11-26 14:44–14:54（北京时间）
#   线上：cron 两轮读「TUGE_phase1」各报一次、整张跳过、退出码 1，Railway 记成失败；
#   面板读登记表、读「已解决」同一段时间也报。同一轮里别的表半秒后照常读出来，
#   是时有时无的抖动，隔几秒重发多半就过了。它是 HTTP 几没实测过：要是 5xx，传输层
#   已经试过几次，这里再叠一层也只多等几秒（它是马上回的错，不像 1255040 超时那样
#   一次就耗掉 30 秒，所以那个不叠、这个叠）。
# （1255040 请求超时是 HTTP 504，传输层已经按 5xx 重试过，这里不再叠一层。）
#
# **只用在读上。** 读重发多少次都改不坏表；写不一样——1254002 也可能是「其实
# 写进去了、只是回包说失败」，盲目重发 batch_create 会多出重复行（写冲突
# 1254291 和限流 1254290 另有自己的整块退避，见 _post_with_backoff）。1255001 同理不进写。
INTERNAL_ERROR_CODE = 1255001
_TRANSIENT_READ_CODES = frozenset({1254002, 1254607, RATE_LIMIT_CODE, WRITE_CONFLICT_CODE,
                                   INTERNAL_ERROR_CODE})
TIMEOUT_CODE = 1255040
# 回了这些码，**说明不了请求本身有什么不对**：上面那几个「过一会儿再试」，加上超时。
# 对不幂等的写（建表）来说，1254002 / 1255001 / 超时还可能其实已经写进去了。
# 所以不能拿它们当「飞书不收这个请求、换一个再发」的依据（见 provision.create_monitored_table）。
# 网络断了、回包不是 JSON（-1）是同一类，调用方自己判。
INCONCLUSIVE_CODES = _TRANSIENT_READ_CODES | {TIMEOUT_CODE}
# 总共试几次、退避基准（full jitter：第 1 次重试前等 0~2 秒、第 2 次 0~4 秒）。
# 一张表最多多等几秒，换掉的是「这张表这一轮整张不巡查」。
_READ_ATTEMPTS = 3
_READ_BASE_DELAY = 2.0

# 分页防循环：上游/代理反复返回同一个 page_token 时，原来的 while True
# 会把进程永远挂在这里。页数、总行数两道闸都要有。
#
# ⚠️ 两道闸必须对得上。页数闸写死 200 页时，默认 page_size=200 只能翻到
# 40,000 行——一张 45,000 行的合法大表会被页数闸拦下，而它明明没超过行数闸。
# 所以页数闸按「行数硬上限 ÷ 实际页大小」推出来，行数闸才是那个说了算的。
MIN_PAGES = 200
MAX_RECORDS_HARD_CAP = 50_000
SAFE_RECORD_PAGE_BYTES = 2 * 1024 * 1024
HIGH_RECORD_PAGE_BYTES = 4 * 1024 * 1024
_INVALID_TENANT_TOKEN_CODES = frozenset({99991663})


class _OversizedPageError(Exception):
    """单页记录响应超过传输层字节上限，交由 `Bitable.search` 降档页长后整表重读。"""


def _page_limit(page_size: int) -> int:
    """翻多少页才算异常。留一点余量，容忍上游返回不满页。"""
    return max(MIN_PAGES, -(-MAX_RECORDS_HARD_CAP // max(1, page_size)) + 10)

# batch_get 官方单次上限 100 条 record_id。
BATCH_GET_SIZE = 100


class FeishuError(RuntimeError):
    def __init__(self, code: int, msg: str, hint: str = ""):
        self.code = code
        self.msg = msg
        # 单独留一份：面板要把「怎么修」摆在错误旁边，而不是让人从一长串
        # 报错文本里自己找。
        self.hint = hint
        super().__init__(f"飞书接口报错 [{code}] {msg}" + (f"\n → {hint}" if hint else ""))


# 高频踩坑的错误码，直接把解法写进异常里，省得回头翻文档。
_HINTS = {
    10003: "参数不合法：多半是 app_id / app_secret 填错或填串了（实测过的返回）",
    99991663: "app_id / app_secret 不对，或应用还没发布",
    99991672: "应用没有这张多维表格的权限：去表格右上角「…」→「添加文档应用」把应用加成协作者",
    1254005: "record_id 不存在，可能这行已被删除",
    1254043: "record_id 不存在（RecordIdNotFound），可能这行在写回前刚被删除",
    1254045: "字段名对不上：config.py 里的列名必须和表头逐字相同（含空格、括号全半角）",
    1254037: "client_token 必须是标准 uuidv4——用 feishu.idempotency_key() 生成",
    # 幂等键是按内容算的，所以「同一张表加第二次」必然撞上它。
    # 这正是它该拦住的事，但要说人话，不能把飞书的原文甩给运营。
    1255006: "这条刚才已经提交过了（幂等键重复）。要是清单里没看到，刷新一下再看",
    1254060: "字段值类型不对：数字列不能写字符串，日期列要写毫秒时间戳",
    1254063: "多选列的值转换失败（MultiSelectFieldConvFail）：某一列的**类型**和"
             "机器写进去的值形状对不上——最常见的是「流量状态」被建成了单选"
             "（机器按多选写列表），或者「评论状态」「负面状态」「置顶状态」"
             "被建成了多选（机器写字符串）。跑 "
             "`python3 cli.py doctor --table 表名` 会逐列指出是哪一列。"
             "这是**整表**的配置问题，不是某一行的问题，所以不二分",
    1254291: "写冲突：同一张表正在被并发写入或请求过快。"
             "检查是不是有两个调度器（queue/sweep/手动）同时在跑——"
             "所有付费入口必须共享同一个运行租约（见 xhsearch/runlock.py）",
    1254290: "请求过快：同一个应用对飞书多维表格的请求太密，已经退避重试过几次还是被限流。"
             "偶尔一次不用管，下一轮会自己好；常常出现的话，看是不是有两个调度器同时在跑，"
             "或者面板读表太勤（可以设 PANEL_IDLE_MINUTES 让没人看时停下）",
    91403: "没有权限，检查应用权限范围和文档协作者设置",
    99991661: "访问令牌缺失或格式无效，请检查应用鉴权配置",
    99991668: "用户或授权令牌已过期/失效：无人值守任务请改用企业自建应用 tenant_access_token，并检查文档协作者权限",
    99991677: "授权令牌已过期：请刷新令牌或检查应用/协作者授权是否被收回",
    1254302: "这张表开了「高级权限」：光把应用加成「可编辑」协作者不够，"
             "还要进高级权限设置给这个应用「可管理」",
    1254304: "这张表开了「高级权限」：光把应用加成「可编辑」协作者不够，"
             "还要进高级权限设置给这个应用「可管理」",
}


def _next_page_token(
    data: dict[str, Any],
    seen_tokens: set[str],
    page: int,
    *,
    context: str = "分页",
) -> str:
    """校验分页响应的 has_more 与 page_token。

    末页（has_more 为假）无需令牌，返回空串；
    has_more 为真时，page_token 必须是非空字符串且在整个翻页序列中从未出现过
    （覆盖相邻 A→A 与跨页 A→B→A 循环），并原样保留不透明令牌（绝不 strip 改写）。
    """
    raw_more = data.get("has_more")
    if raw_more is not None and not isinstance(raw_more, (bool, int)):
        raise FeishuError(
            -1,
            f"{context}返回的 has_more 类型异常（第 {page + 1} 页）：{raw_more!r}，"
            "上游分页状态异常，已中止本次读取",
        )
    if not raw_more:
        return ""
    raw_token = data.get("page_token")
    if not isinstance(raw_token, str) or not raw_token.strip():
        raise FeishuError(
            -1,
            f"{context}在 has_more=true 时缺少有效的 page_token（第 {page + 1} 页），"
            "上游分页状态异常，已中止本次读取",
        )
    if raw_token in seen_tokens:
        raise FeishuError(
            -1,
            f"{context}出现重复的 page_token（第 {page + 1} 页），"
            "上游分页状态异常，已中止本次读取",
        )
    seen_tokens.add(raw_token)
    return raw_token


def parse_code(raw: Any) -> int:
    """把响应里的 code 转成整数。转不了返回 -1，**绝不抛 ValueError**。

    上游/代理返回 `{"code":"oops"}` 时，裸的 int() 会抛 ValueError——
    那个异常不是 FeishuError，会绕过 CLI 的「按表隔离」直接把整轮打挂。
    """
    if isinstance(raw, bool):
        return -1
    if isinstance(raw, int):
        return raw
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return -1


def _raise_business_error(payload: dict[str, Any], resp: transport.Response) -> None:
    code = parse_code(payload.get("code"))
    msg = str(payload.get("msg", ""))
    if code == -1:
        # 保住原始 code 和 request_id：没有它们，厂商那边什么都查不了。
        msg = f"响应里的 code 不是数字（原文 {payload.get('code')!r}）：{msg}"
    request_id = str(payload.get("request_id") or resp.request_id or "")
    if request_id:
        msg = f"{msg}（request_id={request_id}）"
    raise FeishuError(code, msg, _HINTS.get(code, ""))


def _check(resp: transport.Response) -> dict[str, Any]:
    payload = resp.json()
    if not isinstance(payload, dict):
        # 非 JSON（网关错误页、连接中断）：把 HTTP 状态、body 片段和 request_id
        # 都带上——只报「响应不是 JSON：None」等于把排查线索全丢了。
        detail = f"HTTP {resp.status} {resp.body[:200]}".strip()
        if resp.request_id:
            detail += f"（request_id={resp.request_id}）"
        raise FeishuError(-1, f"响应不是 JSON：{detail}")
    code = payload.get("code")
    if code not in (0, None):
        _raise_business_error(payload, resp)
    return payload.get("data") or {}


@dataclass
class _Token:
    value: str
    expires_at: float


class Workspace:
    """不绑定某一张表的操作：建 base、建数据表。

    和 `Bitable` 分开是因为它们的 URL 形状不同——`Bitable._url()` 永远带
    `/apps/<app_token>/tables/<table_id>/`，而建 base 根本还没有 app_token。
    鉴权是同一套（同一个自建应用），所以复用 `Bitable` 的 token 逻辑。

    ⚠️ **应用自己建的 base，应用天然有完全权限，不需要「添加文档应用」。**
    这是「面板新建监控表 = 一次飞书都不用点」的全部依据，
    但还没在真机上验过（见 docs/待验证清单.md）。
    """

    def __init__(self, app_id: str, app_secret: str, *, timeout: float = 30.0):
        # 借 Bitable 的鉴权：token 那套（缓存、提前 5 分钟续、带重试）
        # 只该有一份实现。
        self._auth = Bitable(app_id=app_id, app_secret=app_secret,
                             app_token="", table_id="", timeout=timeout)
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        return self._auth._headers()

    def create_base(self, name: str, folder_token: str = "") -> dict[str, str]:
        """建一个多维表格，返回 {app_token, url, default_table_id}。

        `folder_token` 留空就建在应用自己的云空间根目录——用
        tenant_access_token 时也**只能**指定应用自己创建的文件夹，
        所以默认就是留空。
        """
        body: dict[str, Any] = {"name": name}
        if folder_token:
            body["folder_token"] = folder_token
        resp = transport.post_with_retry(
            f"{BASE}/bitable/v1/apps", self._headers(),
            json.dumps(body, ensure_ascii=False),
            timeout=self.timeout,
            should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
        )
        app = _check(resp).get("app") or {}
        return {
            "app_token": str(app.get("app_token") or ""),
            "url": str(app.get("url") or ""),
            "default_table_id": str(app.get("default_table_id") or ""),
        }

    def create_table(self, app_token: str, name: str,
                     fields: list[dict[str, Any]], *,
                     default_view_name: str = "") -> str:
        """在一个 base 里建数据表，连列一起建，返回 table_id。

        一次把列都带上，比「先建空表再逐列 POST」少 20 次请求，也少一个
        「建到一半失败、留下一张残表」的中间状态。列在表里的先后就是 `fields`
        的先后（2026-12-08 真表验过）。

        `default_view_name`：顺带给默认视图起名（「新增数据表」接口自带的参数，
        同一个请求，不多发）。名字里不能有 [ ]；不给就不带这个参数，用飞书默认的名字，
        请求体和以前一字不差。
        """
        table: dict[str, Any] = {"name": name, "fields": fields}
        if default_view_name:
            table["default_view_name"] = default_view_name
        resp = transport.post_with_retry(
            f"{BASE}/bitable/v1/apps/"
            f"{urllib.parse.quote(app_token, safe='')}/tables",
            self._headers(),
            json.dumps({"table": table}, ensure_ascii=False),
            timeout=self.timeout,
            should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
        )
        return str(_check(resp).get("table_id") or "")

    def delete_table(self, app_token: str, table_id: str) -> None:
        """删整张数据表。**只给「巡检留痕」轮换后清空的旧表用**。"""
        resp = transport.request_with_retry(
            "DELETE",
            f"{BASE}/bitable/v1/apps/{urllib.parse.quote(app_token, safe='')}"
            f"/tables/{urllib.parse.quote(table_id, safe='')}",
            self._headers(), "", timeout=self.timeout,
            should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
        )
        _check(resp)

    def create_field(self, app_token: str, table_id: str,
                     body: dict[str, Any]) -> str:
        """给一张刚建好的表补一列，返回 field_id。

        建表时一次带齐是常态（见 create_table）；这条路只给**建表时带不了**的列
        ——「父记录」这种关联到本表的列，property 里要填 table_id，
        而 table_id 要等表建出来才有。
        """
        resp = transport.post_with_retry(
            f"{BASE}/bitable/v1/apps/{urllib.parse.quote(app_token, safe='')}"
            f"/tables/{urllib.parse.quote(table_id, safe='')}/fields",
            self._headers(), json.dumps(body, ensure_ascii=False),
            timeout=self.timeout,
            should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
        )
        return str((_check(resp).get("field") or {}).get("field_id") or "")

    def table(self, app_token: str, table_id: str, *, route: str = "base") -> "Bitable":
        """这个 base 里某一张表的客户端。共用同一份 token，不多取一次。"""
        table = Bitable(app_id=self._auth.app_id, app_secret=self._auth.app_secret,
                        app_token=app_token, table_id=table_id, timeout=self.timeout, route=route)
        table._shared_auth = self._auth
        return table

    def create_formula_field(self, app_token: str, table_id: str, column: str,
                             expression: str, *, result_type: Optional[dict] = None) -> bool:
        """给刚建好的表补一列公式列，走 `Bitable.create_formula_field` 那条
        在真表上验过的路（2026-10-16，见待验证清单 C2）：本表的列写成 id 引用、
        连显示格式一起发、格式被拒就只发公式。返回显示格式有没有一起写进去。
        """
        return self.table(app_token, table_id).create_formula_field(
            column, expression, result_type=result_type)

    # ---------- 建好之后：把人和群加成协作者 ----------
    #
    # 应用自己建的 base，应用是**所有者**——而所有者能给任何人开权限，这一步
    # 不需要额外的权限范围（bitable:app 就够，官方文档写明）。这正是「接管
    # 已有表」做不到而「新建表」做得到的事：那边是别人的文档，应用给自己开
    # 权限就是提权漏洞；这边是应用自己的文档，把人加进来是它的本分。
    #
    # 不加的话，建出来的表只有应用能管：人打开只有「可阅读」，连链接分享范围
    # 都动不了（提示「联系文档所有者 @<应用名>」——一个不会回话的所有者）。

    def add_member(self, app_token: str, member_type: str, member_id: str,
                   perm: str, *, notify: bool = True) -> None:
        """给一个人 / 群 / 部门开协作权限。perm ∈ view / edit / full_access。

        member_type 按飞书的叫法：email / openid / userid / unionid /
        openchat（群）/ opendepartmentid。**加群要求应用本身在那个群里**
        （官方原话：需要将应用作为机器人添加至群组），不在会报错，不会静默。
        """
        query = urllib.parse.urlencode({
            "type": "bitable", "need_notification": "true" if notify else "false"})
        resp = transport.post_with_retry(
            f"{BASE}/drive/v1/permissions/"
            f"{urllib.parse.quote(app_token, safe='')}/members?{query}",
            self._headers(),
            json.dumps({"member_type": member_type, "member_id": member_id,
                        "perm": perm}, ensure_ascii=False),
            timeout=self.timeout,
            should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
        )
        _check(resp)

    def transfer_owner(self, app_token: str, member_type: str, member_id: str,
                       *, old_owner_perm: str = "full_access") -> None:
        """把这个 base 的所有权转给一个人。member_type ∈ email / openid / userid。

        应用（原所有者）**默认保留可管理**（old_owner_perm=full_access）：
        它还要往这张表里写巡查结果、以后还要给新加进来的人开权限。
        转走的是「谁说了算」，不是「机器还能不能干活」。
        """
        query = urllib.parse.urlencode({
            "type": "bitable", "remove_old_owner": "false",
            "old_owner_perm": old_owner_perm})
        resp = transport.post_with_retry(
            f"{BASE}/drive/v1/permissions/"
            f"{urllib.parse.quote(app_token, safe='')}/members/transfer_owner?{query}",
            self._headers(),
            json.dumps({"member_type": member_type, "member_id": member_id},
                       ensure_ascii=False),
            timeout=self.timeout,
            should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
        )
        _check(resp)

    def list_tables(self, app_token: str) -> list[dict[str, str]]:
        """一个 base 里的数据表：[{table_id, name}]。自动翻页。

        给「面板设置」那张表找位置用（panel_settings）——它按名字认表，
        建过就复用，没建过才建。
        """
        out: list[dict[str, str]] = []
        page_token = ""
        seen_tokens: set[str] = {""}
        seen_ids: set[str] = set()
        limit = _page_limit(100)
        for page in range(limit):
            url = (f"{BASE}/bitable/v1/apps/{urllib.parse.quote(app_token, safe='')}"
                   f"/tables?page_size=100")
            if page_token:
                url += f"&page_token={urllib.parse.quote(page_token, safe='')}"
            resp = transport.request_with_retry(
                "GET", url, self._headers(), "", timeout=self.timeout,
                should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
            )
            data = _check(resp)
            for item in data.get("items") or []:
                if isinstance(item, dict) and item.get("table_id"):
                    tid = str(item.get("table_id"))
                    if tid not in seen_ids:
                        seen_ids.add(tid)
                        out.append({"table_id": tid,
                                    "name": str(item.get("name") or "")})
            page_token = _next_page_token(data, seen_tokens, page, context="列数据表时分页")
            if not page_token:
                return out
        raise FeishuError(-1, f"列数据表翻页超过 {limit} 页仍未结束，这次没读全")

    def resolve_open_id(self, *, mobile: str = "", email: str = "") -> str:
        """手机号 / 邮箱 → open_id。找不到返回空串。

        协作者接口不收手机号，而运营的飞书账号多半是手机号登录的——这一步
        把手机号换成接口认的 open_id。要 contact:user.id:readonly 权限
        （「通过手机号或邮箱获取用户 ID」）。非大陆号码要带 + 区号。
        """
        body: dict[str, Any] = {"include_resigned": False}
        if mobile:
            body["mobiles"] = [mobile]
        if email:
            body["emails"] = [email]
        resp = transport.post_with_retry(
            f"{BASE}/contact/v3/users/batch_get_id?user_id_type=open_id",
            self._headers(), json.dumps(body, ensure_ascii=False),
            timeout=self.timeout,
            should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
        )
        for item in _check(resp).get("user_list") or []:
            if isinstance(item, dict) and item.get("user_id"):
                return str(item["user_id"])
        return ""

    def list_chats(self) -> list[dict[str, str]]:
        """应用（作为机器人）所在的群：[{chat_id, name}]。自动翻页。

        给「给哪个群开编辑权限」这件事找 chat_id 用——飞书界面上普通成员
        看不到群的 ID，只有这条接口能列出来。要 im:chat:readonly 权限。
        """
        out: list[dict[str, str]] = []
        page_token = ""
        seen_tokens: set[str] = {""}
        seen_ids: set[str] = set()
        limit = _page_limit(100)
        for page in range(limit):
            url = f"{BASE}/im/v1/chats?page_size=100"
            if page_token:
                url += f"&page_token={urllib.parse.quote(page_token, safe='')}"
            resp = transport.request_with_retry(
                "GET", url, self._headers(), "", timeout=self.timeout,
                should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
            )
            data = _check(resp)
            for item in data.get("items") or []:
                if isinstance(item, dict) and item.get("chat_id"):
                    cid = str(item.get("chat_id"))
                    if cid not in seen_ids:
                        seen_ids.add(cid)
                        out.append({"chat_id": cid,
                                    "name": str(item.get("name") or "")})
            page_token = _next_page_token(data, seen_tokens, page, context="列群组时分页")
            if not page_token:
                return out
        raise FeishuError(-1, f"列群组翻页超过 {limit} 页仍未结束，这次没读全")


class Bitable:
    """一张多维表格的读写客户端。"""

    def __init__(
        self,
        app_id: str,
        app_secret: str,
        app_token: str,
        table_id: str,
        *,
        timeout: float = 30.0,
        route: str = "base",
    ):
        self.app_id = app_id
        self.app_secret = app_secret
        self.app_token = app_token
        self.table_id = table_id
        # 原链接走的是 /base/ 还是 /wiki/。**只用来拼给人点的链接，一个字都
        # 不参与接口调用**——接口两种 token 通用（见 tablespec.parse_target），
        # 浏览器地址不通用。放在这里是因为面板拿到的就是一个 Bitable。
        self.route = route
        self.timeout = timeout
        self._token: Optional[_Token] = None
        self._token_lock = threading.Lock()
        self._shared_auth: Optional["Bitable"] = None
        self._safe_record_page_size: int = 500

    # ---------- 鉴权 ----------

    def _peek_valid_token(self) -> str:
        auth = self._shared_auth if self._shared_auth is not None else self
        with auth._token_lock:
            now = time.monotonic()
            if auth._token and auth._token.expires_at > now:
                return auth._token.value
            return ""

    def invalidate_token(self, stale_value: Optional[str] = None) -> None:
        """驱逐已失效/被吊销的缓存 tenant_access_token，下一次请求自动重取新令牌。"""
        auth = self._shared_auth if self._shared_auth is not None else self
        with auth._token_lock:
            if auth._token is not None and (stale_value is None or auth._token.value == stale_value):
                auth._token = None

    def token(self) -> str:
        """tenant_access_token，有效期 7200 秒，提前 5 分钟续。

        飞书对重复请求会返回同一个未过期的 token，所以这里不需要跨进程缓存，
        每次冷启动重新取一次是安全的。
        """
        # 同一应用内的表共用鉴权锁和续期。Workspace 由这批表创建，进程间、不同批次均隔离。
        if self._shared_auth is not None:
            return self._shared_auth.token()
        with self._token_lock:
            now = time.monotonic()
            if self._token and self._token.expires_at > now:
                return self._token.value

            # 带重试：token 是整轮的第一步，一次网络抖动就断送整轮太不值。
            resp = transport.post_with_retry(
                f"{BASE}/auth/v3/tenant_access_token/internal",
                {"Content-Type": "application/json; charset=utf-8"},
                json.dumps({"app_id": self.app_id, "app_secret": self.app_secret}),
                timeout=self.timeout,
                should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
            )
            payload = resp.json()
            if not isinstance(payload, dict):
                raise FeishuError(-1, f"取 token 失败：HTTP {resp.status} {resp.body[:200]}")
            code = payload.get("code")
            if code not in (0, None):
                _raise_business_error(payload, resp)

            value = payload.get("tenant_access_token")
            if not value:
                raise FeishuError(-1, f"响应里没有 tenant_access_token：{resp.body[:200]}")
            expire = int(payload.get("expire", 7200))
            self._token = _Token(value, now + max(expire - 300, 60))
            return value

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token()}",
            "Content-Type": "application/json; charset=utf-8",
        }

    def _url(self, suffix: str) -> str:
        """拼接接口地址。**两个 token 必须转义。**

        它们的来源正在变多：早期只有环境变量（部署方自己填），现在还会
        来自监控面板的表单和注册表——那是运营能改的地方。一个含 `/` 或 `..`
        的 app_token 直接 f-string 拼进去，就能把这个**带着
        tenant_access_token 的请求**改写到别的 open-apis 端点上。

        上游还有一道字符集校验（见 cli.parse_table_target），这里是第二道：
        将来多一个输入源，绕过第一道也仍然安全。
        """
        app_token = urllib.parse.quote(self.app_token, safe="")
        table_id = urllib.parse.quote(self.table_id, safe="")
        return f"{BASE}/bitable/v1/apps/{app_token}/tables/{table_id}/{suffix}"

    # ---------- 读 ----------

    def _note_max_page_bytes(self, body_bytes: int) -> None:
        if body_bytes >= HIGH_RECORD_PAGE_BYTES:
            self._safe_record_page_size = min(self._safe_record_page_size, 100)
        elif body_bytes >= SAFE_RECORD_PAGE_BYTES:
            self._safe_record_page_size = min(self._safe_record_page_size, 200)

    def _read(
        self,
        send: Callable[[], transport.Response],
        *,
        allow_oversized_stepdown: bool = False,
        on_body_bytes: Optional[Callable[[int], None]] = None,
    ) -> dict[str, Any]:
        """发一个**读**请求并解析出 data；飞书回「过一会儿再试」的业务码
        （_TRANSIENT_READ_CODES）时整次退避重发，最多 _READ_ATTEMPTS 次。

        `send` 每调一次就真发一次请求（网络断、5xx、429 那层重试在它里面）。
        试满了还是这个码就照常抛出，并在报错里说明已经连试过几次——日志里
        看到这句，就知道不是一次抖动，是这张表这会儿一直读不出来。
        """
        token_refreshed = False
        for attempt in range(_READ_ATTEMPTS):
            prior_token = self._peek_valid_token()
            resp = send()
            if allow_oversized_stepdown and resp.oversized:
                raise _OversizedPageError()
            try:
                data = _check(resp)
                if on_body_bytes is not None:
                    on_body_bytes(len(resp.body.encode("utf-8")))
                return data
            except FeishuError as exc:
                if (self._shared_auth is not None and exc.code in _INVALID_TENANT_TOKEN_CODES
                        and not token_refreshed and prior_token):
                    token_refreshed = True
                    self.invalidate_token(prior_token)
                    continue
                if exc.code not in _TRANSIENT_READ_CODES:
                    raise
                if attempt == _READ_ATTEMPTS - 1:
                    raise FeishuError(
                        exc.code,
                        f"{exc.msg}（同一个读请求隔几秒连试了 {_READ_ATTEMPTS} 次都是这个结果）",
                        exc.hint) from exc
                time.sleep(transport.backoff_delay(
                    attempt, _READ_BASE_DELAY, resp.retry_after))
        raise AssertionError("unreachable")   # 循环里要么 return 要么 raise

    def search(
        self,
        field_names: Iterable[str],
        *,
        filter_spec: Optional[dict[str, Any]] = None,
        page_size: int = 500,
        max_records: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        """按条件拉记录，自动翻页。

        field_names 一定要把「流量状态」和「评论数」带上——前者是合并多选的前提，
        后者是判定掉量的基线。少读一个就会写错。

        分页完整性不变量：
        * `has_more` 为真时，`page_token` 必须是非空字符串、原样透传，且在整个翻页序列中
          未曾出现过（覆盖相邻 A→A 与跨页 A→B→A 循环），且本页必须实际推进记录；
          否则显式抛 `FeishuError`，绝不把残缺页静默当成完整全表返回。
        * 末页（`has_more` 为假，含 0 行真实空表）无需 `page_token`。
        * 按 `record_id` 保序去重；若上游返回 `total` 且翻页期间漂移或结束时唯一记录数与
          `total` 不符（跳页/漏页迹象），显式抛 `FeishuError`。
        * 单趟翻页始终使用恒定 `effective_size`（绝不在持有 `page_token` 中途改写页长）；
          若某页触发传输层 `oversized`，自动降档页长（`500 → 200 → 100`）并从首页完整重读。
        """
        fields = list(field_names)
        requested_size = min(max(1, int(page_size)), 500)

        while True:
            collected: list[dict[str, Any]] = []
            page_token = ""
            seen_tokens: set[str] = {""}
            seen_ids: set[str] = set()
            expected_total: Optional[int] = None
            effective_size = min(requested_size, self._safe_record_page_size)
            page_limit = _page_limit(effective_size)
            max_page_bytes = [0]

            def _track_bytes(n: int) -> None:
                if n > max_page_bytes[0]:
                    max_page_bytes[0] = n

            try:
                for page in range(page_limit):
                    url = self._url(f"records/search?page_size={effective_size}")
                    if page_token:
                        # page_token 是服务端生成的不透明字符串，可能带 +/= 等字符，必须原样编码回传。
                        url += f"&page_token={urllib.parse.quote(page_token, safe='')}"
                    body: dict[str, Any] = {"field_names": fields, "automatic_fields": False}
                    if filter_spec:
                        body["filter"] = filter_spec

                    # 按页重试：重发的是**同一页**（同一个 page_token），已经读到的页不重读。
                    data = self._read(
                        lambda: transport.post_with_retry(
                            url,
                            self._headers(),
                            json.dumps(body, ensure_ascii=False),
                            timeout=self.timeout,
                            should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
                        ),
                        allow_oversized_stepdown=effective_size > 100,
                        on_body_bytes=_track_bytes,
                    )

                    raw_total = data.get("total")
                    if raw_total is not None:
                        if isinstance(raw_total, bool) or not isinstance(raw_total, int) or raw_total < 0:
                            raise FeishuError(
                                -1, f"分页返回的 total 非法（第 {page + 1} 页）：{raw_total!r}，已中止本次读取"
                            )
                        if expected_total is None:
                            expected_total = raw_total
                        elif raw_total != expected_total:
                            raise FeishuError(
                                -1,
                                f"分页过程中表总行数变化（{expected_total} → {raw_total}，第 {page + 1} 页），"
                                "疑似并发增删导致跳页，已中止本次读取",
                            )

                    raw_items = data.get("items")
                    if raw_items is not None and not isinstance(raw_items, list):
                        raise FeishuError(
                            -1, f"分页返回的 items 不是列表（第 {page + 1} 页），已中止本次读取"
                        )
                    added_on_page = 0
                    for item in raw_items or []:
                        if not isinstance(item, dict):
                            raise FeishuError(
                                -1, f"分页返回的记录不是对象（第 {page + 1} 页），已中止本次读取"
                            )
                        rid = item.get("record_id")
                        if isinstance(rid, str) and rid:
                            if rid in seen_ids:
                                continue
                            seen_ids.add(rid)
                        collected.append(item)
                        added_on_page += 1

                    if max_records is not None and len(collected) >= max_records:
                        self._note_max_page_bytes(max_page_bytes[0])
                        return collected[:max_records]
                    if len(collected) > MAX_RECORDS_HARD_CAP:
                        raise FeishuError(
                            -1,
                            f"一张表读回了超过 {MAX_RECORDS_HARD_CAP} 行仍未翻完，已中止。"
                            "要么表真的这么大（那就传 max_records 分批处理），"
                            "要么上游的分页出了问题",
                        )
                    if max_records is None and expected_total is not None and len(collected) > expected_total:
                        raise FeishuError(
                            -1,
                            f"分页实读唯一记录数 {len(collected)} 超过上游声明的 total={expected_total}"
                            f"（第 {page + 1} 页），上游分页状态异常，已中止本次读取",
                        )

                    next_token = _next_page_token(data, seen_tokens, page, context="分页")
                    if not next_token:
                        if max_records is None and expected_total is not None and len(collected) != expected_total:
                            raise FeishuError(
                                -1,
                                f"分页结束时唯一记录数 {len(collected)} 与上游声明的 total={expected_total} "
                                "不一致，疑似跳页或残缺分页，已中止本次读取",
                            )
                        self._note_max_page_bytes(max_page_bytes[0])
                        return collected
                    if added_on_page == 0:
                        raise FeishuError(
                            -1,
                            f"分页未前进（第 {page + 1} 页无新记录但 has_more=true），"
                            "上游分页状态异常，已中止本次读取",
                        )
                    page_token = next_token

                raise FeishuError(
                    -1, f"分页超过 {page_limit} 页仍未结束，已中止本次读取（疑似上游分页异常）")
            except _OversizedPageError:
                nxt = 200 if effective_size > 200 else 100
                self._safe_record_page_size = min(self._safe_record_page_size, nxt)
                continue

    def batch_get(self, record_ids: Iterable[str]) -> list[dict[str, Any]]:
        """按 record_id 定点读回若干行。官方单次上限 100 条，这里自动分批。

        两个用处：
        1. `row` 模式只刷指定几行——原来是把全表读回来再本地筛 ID，
           多表部署下每张表都要全量扫一遍。
        2. 写回前重读「流量状态」做乐观并发控制（见 runner._reconcile_tags）。

        返回的形状和 search() 一致（[{record_id, fields}, ...]）。
        表里已经不存在的 record_id 不会出现在结果里——调用方据此判断
        「这一行在我们跑的这几分钟里被删了」。
        """
        ids = [str(r) for r in record_ids if r]
        out: list[dict[str, Any]] = []
        for start in range(0, len(ids), BATCH_GET_SIZE):
            chunk = ids[start : start + BATCH_GET_SIZE]
            data = self._read(lambda: transport.post_with_retry(
                self._url("records/batch_get"),
                self._headers(),
                json.dumps({"record_ids": chunk, "automatic_fields": False},
                           ensure_ascii=False),
                timeout=self.timeout,
                should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
            ))
            out.extend(data.get("records") or data.get("items") or [])
        return out

    # ---------- 写 ----------

    def batch_update(
        self,
        updates: list[dict[str, Any]],
        *,
        errors: Optional[list[tuple[str, FeishuError]]] = None,
    ) -> int:
        """批量更新。updates 形如 [{"record_id": "...", "fields": {...}}, ...]

        串行发，不并行：飞书官方建议同一时刻对同一篇多维表格只做一个写操作。
        并行写会拿到写冲突（1254291），还可能写坏。

        飞书的批量写是全成功或全失败，失败分三类，处置完全不同：

        * **行级错误**（_ROW_LEVEL_CODES，比如写回前刚被删掉的 1254043）：
          二分定位，把坏行隔离出来单独失败，好行照写——一个坏行只该损失
          它自己，不该作废同分片的 499 个好行，更不该丢掉后续分片。
        * **写冲突**（1254291）：整块退避后重发，**绝不二分**。冲突是整块的
          问题，拆分只会在冲突最严重的时候用 2n-1 次立即重试去捶打同一张表。
        * **表级错误**（权限、列名、token）：立刻抛出。那种错误每个子分片都会
          同样失败，二分只是把一次失败放大成上千次请求。

        行级坏行收集进 errors（(record_id, FeishuError) 列表）；不传 errors
        时，所有分片都尝试完之后才抛一个汇总异常。
        """
        collected: list[tuple[str, FeishuError]] = []
        written = 0
        for start in range(0, len(updates), BATCH_SIZE):
            written += self._submit(updates[start : start + BATCH_SIZE], collected)
        if collected:
            if errors is not None:
                errors.extend(collected)
            else:
                first_id, first_exc = collected[0]
                raise FeishuError(
                    first_exc.code,
                    f"{len(collected)} 行写回失败（其余 {written} 行已写回）。"
                    f"第一个失败行 {first_id}：{first_exc.msg}",
                    _HINTS.get(first_exc.code, ""),
                )
        return written

    def _post_chunk(self, chunk: list[dict[str, Any]]) -> None:
        """把一个分片发出去。写冲突（1254291）和限流（1254290）整块退避重试，见 _post_with_backoff。"""
        self._post_with_backoff(self._url("records/batch_update"),
                                json.dumps({"records": chunk}, ensure_ascii=False))

    def _post_with_backoff(self, url: str, body: str) -> dict[str, Any]:
        """发一个写请求（POST），返回 _check 过的 data。写冲突（1254291）和限流（1254290）整块退避重试。

        重试次数固定、退避带 full jitter：多个写入方同时撞上同一张表时，
        固定退避会让它们在同一毫秒一起回来，冲突永远解不开。限流同理，而且
        限流的请求没被执行，重发不会写两遍。
        **只退这两个码**：1254002 / 1255001 / 1255040 可能其实已经执行过，再发会多写一遍
        或撞幂等重复（1255006），原样抛给调用方（见 _TRANSIENT_READ_CODES 那段）。
        batch_update、batch_create、batch_delete 共用这一处（2026-12 补：巡检留痕、
        注册表新增原来一次 1254290 就整批失败，日报因此判成不完整）。
        """
        last: Optional[FeishuError] = None
        for attempt in range(_CONFLICT_ATTEMPTS):
            resp = transport.post_with_retry(
                url,
                self._headers(),
                body,
                timeout=self.timeout,
                should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
            )
            try:
                return _check(resp)
            except FeishuError as exc:
                if exc.code not in (WRITE_CONFLICT_CODE, RATE_LIMIT_CODE):
                    raise
                last = exc
                if attempt == _CONFLICT_ATTEMPTS - 1:
                    break
                time.sleep(transport.backoff_delay(
                    attempt, _CONFLICT_BASE_DELAY, resp.retry_after))
        assert last is not None
        raise last

    def _submit(self, chunk: list[dict[str, Any]], errors: list[tuple[str, FeishuError]]) -> int:
        try:
            self._post_chunk(chunk)
            return len(chunk)
        except FeishuError as exc:
            if exc.code not in _ROW_LEVEL_CODES:
                # 表级错误、写冲突和限流：二分只会放大失败，直接向上抛。
                # 写冲突和限流已经在 _post_chunk 里退避重试过 _CONFLICT_ATTEMPTS 次。
                raise
            if len(chunk) == 1:
                errors.append((str(chunk[0].get("record_id") or ""), exc))
                return 0
            mid = len(chunk) // 2
            return self._submit(chunk[:mid], errors) + self._submit(chunk[mid:], errors)

    def _fetch_fields(self) -> Optional[list[dict[str, Any]]]:
        """这张表全部字段的**原始** item 列表，自动翻页。读不到返回 None。

        分页只写一遍：`fields_meta()`（摘要）和 `fields_meta_raw()`（含
        field_id 和完整 property）都从这里派生。两处各翻一遍页的话，
        补选项那条路迟早会拿到和体检不一致的一份元数据。
        """
        page_token = ""
        items: list[dict[str, Any]] = []
        seen_tokens: set[str] = set()
        for _ in range(_page_limit(100)):
            # 列出字段接口的 page_size 上限是 100（比记录接口低），超了会被拒。
            url = self._url("fields?page_size=100")
            if page_token:
                url += f"&page_token={urllib.parse.quote(page_token, safe='')}"
            # 和记录接口用同一套重试（0/429/5xx + full jitter），外加 _read 那层
            # 「过一会儿再试」的业务码。原来只在 status==0 时固定睡 1 秒重试一次：
            # 飞书一次 429 或 502 就让整份元数据变成 None（=不过滤），未建选项
            # 被放行就是行级写回失败；一次 1254002 则让 cron 整张表拒跑这一轮。
            try:
                data = self._read(lambda: transport.request_with_retry(
                    "GET", url, self._headers(), "",
                    timeout=self.timeout,
                    should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
                ))
            except FeishuError:
                # 语义不变：读不到（含重试完仍失败）返回 None，调用方据此拒跑。
                return None
            items.extend(f for f in (data.get("items") or []) if isinstance(f, dict))
            if not data.get("has_more"):
                return items
            raw_token = data.get("page_token")
            if not isinstance(raw_token, str) or not raw_token.strip() or raw_token in seen_tokens:
                # 缺 token 或重复 token = 上游分页状态异常（拿不全所有列）。返回 None
                # （读不到）而不是返回半截列表或死循环：调用方会把「元数据读不到」当成拒跑 / 没查成。
                return None
            seen_tokens.add(raw_token)
            page_token = raw_token
        return None

    def fields_meta(self) -> Optional[dict[str, dict]]:
        """这张表全部字段的元数据：列名 → {"type", "ui_type", "options"}，
        公式列（20）再多一个 "formula"。

        读不到（权限/网络）返回 None。options 的三种取值必须区分：
        列表（可能为空）= 这是个选择类字段，列出已建的选项名；
        None = 这个字段没有「选项」概念（文本/数字/日期……）。

        "formula" 是公式原文，本表的列引用已经翻回 `[列名]`（见
        `readable_formula`）；接口没给公式原文时这个键不出现 = 不知道。

        doctor 用它做全量体检（列在不在、类型对不对、选项建没建），
        跑批入口用它一次拿全 列名清单 + 两个选择列的选项，省两次分页请求。

        ⚠️ 这里**只留选项的名字**。要改选项（补一个进去）必须用
        `fields_meta_raw()`——名字不够，飞书那边是按 id 认选项的。
        """
        items = self._fetch_fields()
        if items is None:
            return None
        names_by_id = {str(f["field_id"]): str(f["field_name"]) for f in items
                       if f.get("field_id") and f.get("field_name")}
        meta: dict[str, dict] = {}
        for field in items:
            name = field.get("field_name")
            if not name:
                continue
            prop = field.get("property") if isinstance(field.get("property"), dict) else {}
            options: Optional[list[str]] = None
            if isinstance(prop, dict) and "options" in prop:
                # 空列表要保留：「建了选择列但一个选项都没配」和
                # 「不是选择列」是两回事。
                options = [o["name"] for o in (prop.get("options") or [])
                           if isinstance(o, dict) and o.get("name")]
            entry: dict[str, Any] = {
                "type": field.get("type"),
                "ui_type": str(field.get("ui_type") or ""),
                "options": options,
            }
            expression = prop.get("formula_expression") if isinstance(prop, dict) else None
            if field.get("type") == 20 and isinstance(expression, str):
                entry["formula"] = readable_formula(expression, names_by_id, self.table_id)
            result = prop.get("type") if isinstance(prop, dict) else None
            if field.get("type") == 20 and isinstance(result, dict):
                # 公式结果按什么显示（5 = 日期，2 = 数字）。接口没给就不出现 = 不知道。
                entry["result_type"] = result.get("data_type")
            meta[str(name)] = entry
        return meta

    def fields_meta_raw(self) -> Optional[dict[str, dict]]:
        """列名 → 原样的 field item（含 `field_id` 和完整 `property`）。

        **补选项必须用这个，不能用 `fields_meta()`。** 飞书的
        `PUT .../fields/:field_id` 对 `property` 是**整体覆盖**，而选项在
        飞书那边是有 id 的对象——只按名字重建一遍写回去，旧选项会被当成
        删除、新建，用到它们的单元格**连值一起没**。要保住值就得把现有选项
        的 id 原样带回去，而 id 只有这里有。
        """
        items = self._fetch_fields()
        if items is None:
            return None
        return {str(f["field_name"]): f for f in items if f.get("field_name")}

    # ---------- 建：列 / 表 / base ----------
    #
    # 这几个是监控面板「一键建齐」用的。三条纪律，都在下面的实现里钉死：
    #
    # 1. **只追加。** 建列是纯追加，删掉那列就能回退，不销毁任何已有数据。
    # 2. **绝不改列的类型。** 那会转换/丢已有数据，只报不改（见 schema.diff）。
    # 3. **补选项只增不减。** 见 add_field_options 的断言。

    def create_field(self, body: dict[str, Any]) -> str:
        """建一列，返回 field_id。body 由 `schema.create_field_body()` 产。

        `POST .../fields` 是纯追加：这张表已有的列一个都不碰。
        """
        resp = transport.post_with_retry(
            self._url("fields"), self._headers(),
            json.dumps(body, ensure_ascii=False),
            timeout=self.timeout,
            should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
        )
        data = _check(resp)
        return str((data.get("field") or {}).get("field_id") or "")

    def add_field_options(self, column: str, wanted: Iterable[str]) -> list[str]:
        """给一个已有的单选/多选列补选项。返回**实际新增**的那几个。

        ⚠️ **这是这个文件里最危险的一个方法。** `PUT .../fields/:field_id` 对
        `property` 是整体覆盖，飞书按 id 认选项——只发新选项，或者按名字重建
        一遍，旧选项都会被当成删除，**用到它们的单元格连值一起没**，不可逆。
        `流量状态` 是多选、人机共用，那意味着运营手工打的标签全丢。

        所以这里是严格的读-改-写：

            现值（原样，带 id 和 color） ∪ 新增的（只有 name）

        写之前**硬断言新集合包含全部旧选项**，出现缩集直接 raise、绝不执行。
        这和 `xhsearch/tags.py` 合并多选标签是同一个问题、同一套纪律。

        ⚠️ 「带 id 回填能不能保住单元格值」**还没在真机上验过**。
        调用方要自己决定放不放行（面板默认不放，见 PANEL_ALLOW_OPTION_PATCH），
        验证步骤见 docs/待验证清单.md。
        """
        wanted = [w for w in wanted if w]
        raw = self.fields_meta_raw()
        if raw is None:
            raise FeishuError(-1, f"读不到字段元数据，不能改「{column}」的选项——"
                                  "补选项是读-改-写，读不到现值就没有安全的写法")
        info = raw.get(column)
        if info is None:
            raise FeishuError(-1, f"表里没有「{column}」这一列")
        field_id = str(info.get("field_id") or "")
        if not field_id:
            raise FeishuError(-1, f"「{column}」没有 field_id，改不了")
        if info.get("type") not in (3, 4):
            raise FeishuError(-1, f"「{column}」不是单选/多选列，没有选项可补")

        prop = dict(info.get("property") or {})
        existing = [o for o in (prop.get("options") or []) if isinstance(o, dict)]
        existing_names = [str(o.get("name")) for o in existing if o.get("name")]
        added = [w for w in dict.fromkeys(wanted) if w not in existing_names]
        if not added:
            return []

        # 现有的原样带回去（id 和 color 都保住），新的只给 name 让飞书分配 id。
        merged = existing + [{"name": name} for name in added]
        merged_names = [str(o.get("name")) for o in merged if o.get("name")]
        lost = [name for name in existing_names if name not in merged_names]
        if lost:
            # 到不了这里——除非上面的合并逻辑被改坏。这一条就是为了那一天。
            raise FeishuError(
                -1, f"拒绝执行：这次改动会让「{column}」少掉选项 "
                    f"{'、'.join(lost)}，用到它们的单元格会连值一起丢")
        prop["options"] = merged

        resp = transport.request_with_retry(
            "PUT", self._url(f"fields/{urllib.parse.quote(field_id, safe='')}"),
            self._headers(),
            json.dumps({"field_name": column, "type": info.get("type"),
                        "property": prop}, ensure_ascii=False),
            timeout=self.timeout,
            should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
        )
        _check(resp)
        return added

    # 改名时，这几类列的 property 面板不往回发：选项有 id（带 id 回填能不能保住
    # 格子里的值还没在真表上验过，同 add_field_options），关联 / 引用指着别的表。
    RENAME_GATED_TYPES = (3, 4)
    RENAME_REFUSED_TYPES = (18, 19, 21)

    def rename_field(self, column: str, new_name: str, *,
                     allow_select: bool = False) -> None:
        """把一列改个名字，**别的一样不动**：类型、property、ui_type 原样发回去。

        给「补齐缺的列」用：表里已经有一列「正文」，标准名叫「文案」——改名
        比另建一列空的「文案」干净（数据在原地，格子的值一个不动）。

        `PUT .../fields/:field_id` 对 property 是**整体覆盖**，所以照样读-改-写
        （和 set_formula 同一个做法）：读回原样的 field item，只换 field_name。
        单选 / 多选列的 property 里是带 id 的选项，原样回填能不能保住值和补选项
        是同一个没验过的问题——`allow_select` 不开就拒绝（面板跟着
        PANEL_ALLOW_OPTION_PATCH 走）。关联 / 引用列一律拒绝。
        """
        new_name = str(new_name or "").strip()
        if not new_name:
            raise FeishuError(-1, "新列名是空的")
        raw = self.fields_meta_raw()
        if raw is None:
            raise FeishuError(-1, f"读不到字段元数据，不能改「{column}」的名字——"
                                  "改名要把这一列的配置原样发回去，读不到就没有安全的写法")
        if new_name in raw:
            raise FeishuError(-1, f"表里已经有「{new_name}」这一列了，不能再把「{column}」改成它")
        info = raw.get(column)
        if info is None:
            raise FeishuError(-1, f"表里没有「{column}」这一列")
        field_id = str(info.get("field_id") or "")
        if not field_id:
            raise FeishuError(-1, f"「{column}」没有 field_id，改不了")
        ftype = info.get("type")
        if ftype in self.RENAME_REFUSED_TYPES:
            raise FeishuError(-1, f"「{column}」是关联 / 引用列，改名要动它指向别的表的配置，"
                                  "这里不代劳，在飞书里点列名改")
        if ftype in self.RENAME_GATED_TYPES and not allow_select:
            raise FeishuError(-1, f"「{column}」是单选 / 多选列：改名要把选项原样发回去，"
                                  "这一步还没在真表上验过，面板没放行；在飞书里点列名改就行；要面板代劳，截图发 owner")
        body: dict[str, Any] = {"field_name": new_name, "type": ftype}
        prop = info.get("property")
        if isinstance(prop, dict) and prop:
            body["property"] = prop
        if info.get("ui_type"):
            # 不带的话，评分 / 进度 / 货币这些「和数字共用类型码」的列可能被打回普通数字。
            body["ui_type"] = info["ui_type"]
        if info.get("description"):
            body["description"] = info["description"]
        resp = transport.request_with_retry(
            "PUT", self._url(f"fields/{urllib.parse.quote(field_id, safe='')}"),
            self._headers(), json.dumps(body, ensure_ascii=False),
            timeout=self.timeout,
            should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
        )
        _check(resp)

    # ---------- 视图：品牌对外视图的小保护用（见 brand_views.py）----------
    #
    # 只有两样：读视图（列表、某个视图藏了哪几列），和**往某个视图的「隐藏的列」
    # 里加**。绝不从里面拿掉、绝不碰视图的别的设置。

    # 视图「隐藏的列」接口的长度上限（飞书文档：hidden_fields 最多 300 个）。
    VIEW_HIDDEN_MAX = 300
    # 跨 Bitable 实例按 (app_token, table_id, view_id) 串行化视图读-改-写，
    # 防止面板并发补列时两个线程读到同一份旧 property 互相覆盖 hidden_fields / filter_info。
    _VIEW_LOCKS_GUARD = threading.Lock()
    _VIEW_LOCKS: dict[tuple[str, str, str], threading.Lock] = {}

    @classmethod
    def _view_lock(cls, app_token: str, table_id: str, view_id: str) -> threading.Lock:
        key = (app_token, table_id, view_id)
        with cls._VIEW_LOCKS_GUARD:
            lock = cls._VIEW_LOCKS.get(key)
            if lock is None:
                lock = threading.Lock()
                cls._VIEW_LOCKS[key] = lock
            return lock

    def list_views(self) -> list[dict[str, str]]:
        """这张表的全部视图：[{"view_id", "view_name", "view_type"}]，自动翻页。

        读不到**抛 FeishuError**，不返回空列表：空列表的意思是「这张表没有对外视图」，
        读失败当成没有，保护就悄悄停了。
        """
        page_token = ""
        views: list[dict[str, str]] = []
        seen_tokens: set[str] = set()
        for _ in range(_page_limit(100)):
            url = self._url("views?page_size=100")
            if page_token:
                url += f"&page_token={urllib.parse.quote(page_token, safe='')}"
            data = self._read(lambda: transport.request_with_retry(
                "GET", url, self._headers(), "",
                timeout=self.timeout,
                should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
            ))
            for item in data.get("items") or []:
                if isinstance(item, dict) and item.get("view_id"):
                    views.append({"view_id": str(item["view_id"]),
                                  "view_name": str(item.get("view_name") or ""),
                                  "view_type": str(item.get("view_type") or "")})
            if not data.get("has_more"):
                return views
            raw_token = data.get("page_token")
            if not isinstance(raw_token, str) or not raw_token.strip() or raw_token in seen_tokens:
                raise FeishuError(-1, "列视图时飞书的翻页状态不对（重复或缺 page_token），这次没读全")
            seen_tokens.add(raw_token)
            page_token = raw_token
        raise FeishuError(-1, "列视图翻页次数超了上限，这次没读全")

    def _view_property(self, view_id: str) -> dict[str, Any]:
        """一个视图的 property（hidden_fields / filter_info / hierarchy_config），原样。"""
        data = self._read(lambda: transport.request_with_retry(
            "GET", self._url(f"views/{urllib.parse.quote(view_id, safe='')}"),
            self._headers(), "",
            timeout=self.timeout,
            should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
        ))
        prop = (data.get("view") or {}).get("property")
        return dict(prop) if isinstance(prop, dict) else {}

    def view_hidden_fields(self, view_id: str) -> list[str]:
        """这个视图藏了哪几列：field_id 列表（飞书给 null = 一列没藏 = 空列表）。"""
        hidden = self._view_property(view_id).get("hidden_fields") or []
        return [str(x) for x in hidden if x]

    def hide_fields_in_view(self, view_id: str, field_ids: Iterable[str]) -> list[str]:
        """把这几列在这个视图里藏起来。返回**这次新藏上的** field_id（已经藏着的不算）。

        `PATCH .../views/:view_id` 的 hidden_fields 是整份替换还是追加，飞书文档没写清
        （待验证清单 P16），所以按最保守的读-改-写：

            现在藏着的（原样） ∪ 这次要藏的

        写之前硬断言新集合包含全部旧的；property 里别的设置（筛选、分组）原样带回去，
        万一这个接口对 property 是整体覆盖，筛选也不会被冲掉。同一个视图跨实例串行更新，
        且瞬时失败（网络/5xx/429 或写冲突业务码）重试前**重新读一次 property 再算并集**，
        不重发过期的整份 property。写完**再读一遍核**：要藏的都藏上了、原来藏着的一个没少、
        筛选和写之前一样。哪一条不对都抛——对外视图上品牌看得到，宁可报出来让人去飞书看一眼。
        """
        wanted = [str(i) for i in dict.fromkeys(field_ids) if i]
        if not wanted:
            return []
        url = self._url(f"views/{urllib.parse.quote(view_id, safe='')}")
        with self._view_lock(self.app_token, self.table_id, view_id):
            for attempt in range(_READ_ATTEMPTS):
                before = self._view_property(view_id)
                old = [str(x) for x in (before.get("hidden_fields") or []) if x]
                added = [i for i in wanted if i not in old]
                if not added:
                    return []
                merged = old + added
                lost = [i for i in old if i not in merged]
                if lost:
                    # 到不了这里——除非上面的合并逻辑被改坏。
                    raise FeishuError(-1, f"拒绝执行：这次改动会让视图少藏 {len(lost)} 列")
                if len(merged) > self.VIEW_HIDDEN_MAX:
                    raise FeishuError(-1, f"这个视图要藏的列超过飞书上限 {self.VIEW_HIDDEN_MAX}，没动")
                prop = {k: v for k, v in before.items() if v is not None and k != "hidden_fields"}
                prop["hidden_fields"] = merged
                body = json.dumps({"property": prop}, ensure_ascii=False)
                # 单次发送（should_retry=False）：若遇网络/5xx/429 或瞬时业务码，由外层循环
                # 退避并重新读最新 property 后再重算并集，绝不重发旧 body。
                resp = transport.request_with_retry(
                    "PATCH", url, self._headers(), body,
                    timeout=self.timeout,
                    should_retry=lambda _r: False,
                )
                transient_http = resp.status == 0 or resp.status >= 500 or resp.status == 429
                if transient_http:
                    if attempt < _READ_ATTEMPTS - 1:
                        time.sleep(transport.backoff_delay(
                            attempt, _READ_BASE_DELAY, resp.retry_after))
                        continue
                    _check(resp)
                try:
                    _check(resp)
                except FeishuError as exc:
                    if exc.code not in _TRANSIENT_READ_CODES:
                        raise
                    if attempt == _READ_ATTEMPTS - 1:
                        raise FeishuError(
                            exc.code,
                            f"{exc.msg}（同一个视图更新隔几秒连试了 {_READ_ATTEMPTS} 次都是这个结果）",
                            exc.hint) from exc
                    time.sleep(transport.backoff_delay(
                        attempt, _READ_BASE_DELAY, resp.retry_after))
                    continue
                after = self._view_property(view_id)
                now_hidden = {str(x) for x in (after.get("hidden_fields") or []) if x}
                missing = [i for i in merged if i not in now_hidden]
                if missing:
                    raise FeishuError(-1, f"写完再读，这个视图还有 {len(missing)} 列没藏上")
                if _filter_shape(after.get("filter_info")) != _filter_shape(before.get("filter_info")):
                    raise FeishuError(-1, "写完再读，这个视图的筛选条件和写之前不一样了——"
                                          "去飞书看一眼它的筛选还在不在")
                return added
            raise AssertionError("unreachable")

    def set_formula(self, column: str, expression: str, *,
                    result_type: Optional[dict] = None) -> bool:
        """把一个**已有公式列**的公式换掉。只给 tools/update_next_check_formula.py 用。

        公式列不存人填的数据（值是飞书算出来的），换公式不丢东西——这是它和
        补选项（add_field_options）的根本区别。但 `PUT .../fields/:field_id`
        对 `property` 同样是整体覆盖，所以照样读-改-写：现有 property 原样
        带回去，只换 formula_expression（和 result_type 给了时的显示格式）。
        不是公式列就拒绝——把一列手填的日期改成公式，等于清空那一列。

        返回显示格式有没有一起写进去（见 `_send_formula`）。
        """
        raw = self.fields_meta_raw()
        if raw is None:
            raise FeishuError(-1, f"读不到字段元数据，不能改「{column}」的公式")
        info = raw.get(column)
        if info is None:
            raise FeishuError(-1, f"表里没有「{column}」这一列")
        if info.get("type") != 20:
            raise FeishuError(-1, f"「{column}」不是公式列，拒绝改——改了会清掉这一列已有的数据")
        field_id = str(info.get("field_id") or "")
        if not field_id:
            raise FeishuError(-1, f"「{column}」没有 field_id，改不了")
        prop = dict(info.get("property") or {})
        prop["formula_expression"] = self._id_formula(expression, raw)
        return self._send_formula("PUT", f"fields/{urllib.parse.quote(field_id, safe='')}",
                                  column, prop, result_type)

    def create_formula_field(self, column: str, expression: str, *,
                             result_type: Optional[dict] = None) -> bool:
        """在表尾**新建**一列公式列。纯追加，不碰已有的列。

        表里已经有同名的列就拒绝（不管什么类型）——那是 set_formula 的事，
        或者是一列人填的数据，都不该在这里动。返回显示格式有没有一起写进去。
        """
        raw = self.fields_meta_raw()
        if raw is None:
            raise FeishuError(-1, f"读不到字段元数据，不能建「{column}」")
        if column in raw:
            raise FeishuError(-1, f"表里已经有「{column}」这一列，不再新建")
        prop = {"formula_expression": self._id_formula(expression, raw)}
        return self._send_formula("POST", "fields", column, prop, result_type)

    def _id_formula(self, expression: str, raw: dict) -> str:
        # 按接口文档的写法发：本表的列写成 id 引用（读回来的也是这种）。
        # `[列名]` 能不能直接写进去没验过（待验证清单 P12 ③），id 写法是文档给的。
        ids_by_name = {name: str(f.get("field_id")) for name, f in raw.items()
                       if f.get("field_id")}
        return id_formula(expression, ids_by_name, self.table_id)

    def _send_formula(self, method: str, suffix: str, column: str, prop: dict,
                      result_type: Optional[dict]) -> bool:
        """发一次公式列的建/改。给了 result_type 就先连显示格式一起发。

        显示格式（`property.type`）是照字段编辑指南写的，没在真表上验过：
        飞书**明确拒绝**（业务错误码 = 什么都没改）就退一步，只发公式再来一次
        ——公式本身已经实测能写进去，格式可以在列设置里点一下补上。
        网络错误 / 非 JSON（code -1）不退：说不准第一次有没有生效，
        再发一次可能多建一列。返回 True = 格式也一起写进去了。
        """
        def send(property_: dict) -> None:
            resp = transport.request_with_retry(
                method, self._url(suffix), self._headers(),
                json.dumps({"field_name": column, "type": 20, "property": property_},
                           ensure_ascii=False),
                timeout=self.timeout,
                should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
            )
            _check(resp)

        if result_type:
            try:
                send({**prop, "type": result_type})
                return True
            except FeishuError as exc:
                if exc.code == -1:
                    raise
        send(prop)
        return False

    def batch_create(self, records: list[dict[str, Any]], *,
                     client_token: str) -> list[str]:
        """新增记录，返回新行的 record_id。**`client_token` 是必填的。**

        为什么必填而不是可选：`transport` 对超时和 5xx 是自动重试的，而
        「请求发出去了、响应没回来」和「请求根本没发出去」在客户端看来一样。
        没有幂等键的话一次超时重试就多出一批重复行——注册表里同一张业务表
        登记两次 = 一轮内付两次钱、两份旧快照互相覆盖。做成必填参数是为了
        让「忘了传」变成一个 TypeError，而不是一个偶发的线上问题。

        同一批内容重发要用**同一个** client_token（调用方负责），
        换一个就等于告诉飞书「这是新的一批」。
        """
        if not client_token:
            raise ValueError("batch_create 需要 client_token（幂等键）")
        # 「格式不对」和「忘了传」是同一类事：飞书只吃标准 UUID，送错了换回来
        # 的是一个 request_id，不是一句能看懂的话。在本地就炸掉，
        # 用 `idempotency_key()` 把你的幂等键转成 UUID 再传进来。
        parsed = _parse_uuid(client_token)
        if str(parsed) != client_token or parsed.version != 4:
            raise ValueError(
                f"batch_create 的 client_token 必须是标准 uuidv4（飞书的要求，"
                f"不合规是错误码 1254037），收到的是 {client_token!r}——"
                f"用 feishu.idempotency_key() 转一下")
        created: list[str] = []
        for start in range(0, len(records), BATCH_CREATE_SIZE):
            chunk = records[start : start + BATCH_CREATE_SIZE]
            # 整批共用一个键的话，第二片会被飞书当成第一片的重发而整片丢掉。
            # 分片时每片一个稳定的键。**不能直接拼后缀**：`<uuid>-1000`
            # 不再是合法 UUID，飞书会连第二片一起拒掉。
            token = (client_token if start == 0
                     else idempotency_key(f"{client_token}:{start}"))
            url = (self._url("records/batch_create")
                   + f"?client_token={urllib.parse.quote(token, safe='')}")
            # 限流 / 写冲突整片退避重发，同一片重发用同一个键（URL 不变），飞书按幂等去重。
            data = self._post_with_backoff(
                url, json.dumps({"records": chunk}, ensure_ascii=False))
            created.extend(str(r.get("record_id") or "")
                           for r in (data.get("records") or []))
        return created

    def batch_delete(self, record_ids: Iterable[str]) -> int:
        """批量删行（一次最多 500 行，分批发）。返回发出去删除的行数。
        **只给「巡检留痕」的定期清理，和「面板设置」里日检删自己用过的租约座位用**
        （`panel_settings.SettingsStore.delete_keys`）；业务表永远不删行。"""
        ids = [str(r) for r in record_ids if r]
        for start in range(0, len(ids), 500):
            self._post_with_backoff(
                self._url("records/batch_delete"),
                json.dumps({"records": ids[start:start + 500]}, ensure_ascii=False))
        return len(ids)

    def delete_record(self, record_id: str) -> None:
        """删一行。**只给注册表（「不再监控这张表」）和「项目要事」表（运营面板上点「删」）用**，业务表永远不删行。"""
        resp = transport.request_with_retry(
            "DELETE",
            self._url(f"records/{urllib.parse.quote(record_id, safe='')}"),
            self._headers(), "",
            timeout=self.timeout,
            should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
        )
        _check(resp)

    # ---------- 附件（运营面板传方向、知识的原文件用，ops.py） ----------
    #
    # 多维表格的附件不在 bitable 接口里，在云文档的「素材」接口里：先传上去拿 file_token，
    # 再把 [{"file_token": …}] 写进附件列那一格。下载也走素材接口。开了高级权限的表要多带一个
    # `extra`（哪张表、哪一列、哪一行的附件），见 `media_extra`。

    def media_extra(self, field_id: str, record_id: str, file_token: str) -> str:
        """下载附件时带的 `extra`（飞书素材接口的格式；表没开高级权限时不带也行）。"""
        return json.dumps({"bitablePerm": {"tableId": self.table_id,
                                           "attachments": {field_id: {record_id: [file_token]}}}},
                          ensure_ascii=False, separators=(",", ":"))

    def upload_media(self, name: str, data: bytes, *, timeout: float = 60.0) -> str:
        """把一个文件传进这个 base（`drive/v1/medias/upload_all`，parent_type=bitable_file），返回 file_token。
        **不重试**：超时了不知道传没传上，再传一遍就是两份；调用方按「原文件没存进飞书」处理。
        文件名只用来起名字，进 multipart 前去掉引号和换行。"""
        boundary = f"linkcheck-{uuid.uuid4().hex}"
        safe = re.sub(r'["\\\r\n]', "_", name) or "file"
        parts = []
        for key, value in (("file_name", safe), ("parent_type", "bitable_file"),
                           ("parent_node", self.app_token), ("size", str(len(data)))):
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n'
                         f"{value}\r\n".encode("utf-8"))
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{safe}"\r\n'
                     f"Content-Type: application/octet-stream\r\n\r\n".encode("utf-8"))
        body = b"".join(parts) + data + f"\r\n--{boundary}--\r\n".encode("utf-8")
        headers = {"Authorization": f"Bearer {self.token()}",
                   "Content-Type": f"multipart/form-data; boundary={boundary}"}
        resp = transport.post_bytes(f"{BASE}/drive/v1/medias/upload_all", headers, body, timeout=timeout)
        data_ = _check(resp)
        token = str(data_.get("file_token") or "")
        if not token:
            raise FeishuError(-1, "传附件的回包里没有 file_token")
        return token

    def media_download_url(self, file_token: str, extra: str = "") -> str:
        """附件的临时下载地址（`drive/v1/medias/batch_get_tmp_download_url`，飞书说 24 小时内有效）。"""
        query = {"file_tokens": file_token}
        if extra:
            query["extra"] = extra
        data = self._read(lambda: transport.request_with_retry(
            "GET", f"{BASE}/drive/v1/medias/batch_get_tmp_download_url?{urllib.parse.urlencode(query)}",
            self._headers(), "", timeout=self.timeout,
            should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429))
        for item in data.get("tmp_download_urls") or ():
            if isinstance(item, dict) and item.get("file_token") == file_token and item.get("tmp_download_url"):
                return str(item["tmp_download_url"])
        raise FeishuError(-1, "临时下载地址的回包里没有这个文件")

    def download_media(self, file_token: str, extra: str = "", *, limit: int) -> bytes:
        """把一个附件原样下载回来（`drive/v1/medias/:file_token/download`）。超过 `limit` 字节、
        网络断了、飞书报错都抛 FeishuError——不把半截文件交出去。"""
        url = f"{BASE}/drive/v1/medias/{urllib.parse.quote(file_token, safe='')}/download"
        if extra:
            url += "?" + urllib.parse.urlencode({"extra": extra})
        status, body, kind = transport.get_bytes(
            url, {"Authorization": f"Bearer {self.token()}"}, timeout=max(self.timeout, 60.0), limit=limit)
        if status == 200 and "json" not in kind.lower():
            return body
        if status == 0:
            raise FeishuError(-1, "下载附件失败：网络断了、超时，或文件比上限大")
        try:
            payload = json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            payload = None
        if isinstance(payload, dict) and payload.get("code") not in (0, None):
            raise FeishuError(parse_code(payload.get("code")), str(payload.get("msg") or ""))
        raise FeishuError(-1, f"下载附件失败：HTTP {status}")

    def field_names(self) -> Optional[set[str]]:
        """这张表实际存在的全部列名；读不到返回 None（= 不过滤，宁可试着写）。

        用来在写回前挡掉表里还没建的机器列——按名字写一个不存在的列是
        **表级错误**（1254045），会让整批写回失败。挡下来的列在日志里提示，
        运营按提示建好列，下一轮自然补上。
        """
        meta = self.fields_meta()
        return None if meta is None else set(meta)

    def list_field_options(self, field_name: str) -> Optional[list[str]]:
        """读某个单选/多选字段已配置的选项，读不到返回 None。

        用来在写回前过滤掉字段里不存在的标签——batch_update 是全成功或全失败，
        一个没建过的选项名可能让整批几百行一起回滚。

        返回 None 表示「查不到，别过滤」而不是「没有选项」，两者必须区分：
        前者应放行（宁可试着写），后者应全部拦下。
        """
        meta = self.fields_meta()
        if meta is None or field_name not in meta:
            return None
        options = meta[field_name]["options"]
        # 沿用旧行为：列存在但不是选择类字段时返回 []（全拦）——
        # 往文本列里写多选列表本来就写不进去。
        return options if options is not None else []


# ---------- 单元格取值 / 赋值 ----------


# 机器写得进去的字段类型码。本项目写回构造的每一个值都落在这六种类型里
# （逐列的期望类型见 cli._expected_schema）。一列被建成别的类型
# ——人员、附件、超链接、公式、创建时间、最后更新时间——说明那一列
# 压根不是给机器写的，硬写必然失败。
_WRITABLE_TYPES = frozenset({1, 2, 3, 4, 5, 7})


def _filter_shape(filter_info: Any) -> Any:
    """视图筛选条件的「意思」，用来比写前写后是不是同一个筛选。

    只比 连接词 + 每条的（列、比较方式、值），不比 condition_id 这类飞书
    自己分配的编号——重写一遍编号可能变，筛选的意思没变。没有筛选（null 或
    空条件）都算 None。
    """
    if not isinstance(filter_info, dict):
        return None
    conditions = [c for c in (filter_info.get("conditions") or []) if isinstance(c, dict)]
    if not conditions:
        return None
    return (str(filter_info.get("conjunction") or ""),
            sorted(json.dumps([c.get("field_id"), c.get("operator"), c.get("value")],
                              ensure_ascii=False, sort_keys=True) for c in conditions))


def value_fits(field_type: Any, value: Any) -> bool:
    """这个值写进这个类型的列，形状对不对。

    存在的理由是一次线上事故：一张表里有一列的类型和机器写的值对不上，
    飞书回 1254063（MultiSelectFieldConvFail）。batch_update 是全成功或
    全失败，而这是**整表**的配置问题——4 行付了钱、0 行落表。写回前先按
    类型筛一遍，坏的那一列被单独摘掉，其余列照写。

    判断只看形状，不看内容（选项名是否已建由另一条路径过滤）：
    多选要列表、单选/文本要字符串、数字/日期要数（bool 不算数，
    Python 里 bool 是 int 的子类，但飞书的数字列不收 True）、
    复选框要布尔。类型不在可写清单里一律返回 False——判不了的时候
    宁可少写一列，也不要赌上整张表的写回。
    """
    code = parse_code(field_type)
    if code not in _WRITABLE_TYPES:
        return False
    if code == 4:
        return isinstance(value, list)
    if code == 7:
        return isinstance(value, bool)
    if code in (2, 5):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, str)


# 公式里对列的引用在接口里长这样（字段编辑指南的请求/响应示例）：
#     IF(bitable::$table[tblxxxxxxxxxxxxx].$field[fldxxxxxxx].CONTAIN("飞书"),"aaa","bbb")
# 人在飞书里看到、模板里写的是 [列名]。
_FORMULA_REF = re.compile(
    r"bitable::\$table\[(?P<table>[A-Za-z0-9]+)\]\.\$field\[(?P<field>[A-Za-z0-9]+)\]")


def readable_formula(expression: str, names_by_id: dict, table_id: str) -> str:
    """把公式里对**本表**列的 id 引用翻回 `[列名]`，才能和标准公式逐字比。

    接口按 id 存引用（列改名了公式照样对），而运营写、模板里存的是 `[列名]`。
    翻不回来的（别的表、这张表里找不到的 id）**原样留着**：比对那边看到残留的
    `bitable::` 就知道这条没法比，不会拿它报「对不上」（readout.formula_differs）。
    接口要是直接给 `[列名]`，这里什么都不换，照样能比。
    """
    def swap(match):
        if match.group("table") != table_id:
            return match.group(0)
        name = names_by_id.get(match.group("field"))
        return f"[{name}]" if name else match.group(0)
    return _FORMULA_REF.sub(swap, expression)


# 公式结果按日期显示（「下次检查时间」）。照字段编辑指南里新版公式的
# `property.type` 写：data_type 5 = 日期。没在真表上验过，所以 _send_formula
# 被拒时会退回只发公式。
DATE_RESULT = {"data_type": 5, "ui_type": "DateTime",
               "ui_property": {"date_formatter": "yyyy/MM/dd HH:mm"}}


def id_formula(expression: str, ids_by_name: dict, table_id: str) -> str:
    """`readable_formula` 的反方向：把 `[列名]` 换成本表的 id 引用。

    只换引号**外**、而且这张表里确有其列的 `[…]`；引号里的字符串原样不动
    （`"[草稿]"` 是一个字符串，不是列）。找不到的列名原样留着，交给飞书报错——
    报错 = 什么都没改。
    """
    def swap(match):
        field_id = ids_by_name.get(match.group(1))
        if not field_id:
            return match.group(0)
        return f"bitable::$table[{table_id}].$field[{field_id}]"

    parts = re.split(r'("[^"]*")', expression)
    return "".join(part if part.startswith('"') else re.sub(r"\[([^\[\]]+)\]", swap, part)
                   for part in parts)


def read_text(value: Any) -> str:
    """多维表格的文本列读出来可能是字符串，也可能是富文本分段数组。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("name") or ""))
        return "".join(parts)
    if isinstance(value, dict):
        # 链接列形如 {"link": "...", "text": "..."}
        return str(value.get("link") or value.get("text") or "")
    return str(value)


def read_keywords(value: Any) -> list[str]:
    """读一组关键词：多选列直接取选项名；文本列按 顿号/逗号/分号/换行 拆分。

    刻意不按空格拆——「cGMP 因子」这种带空格的词组会被拆碎。
    单个词里的前后空白剥掉，空项丢弃，保序去重。
    """
    # 只有列表才可能是多选列（字符串或带 name 的对象）；纯字符串是文本列，
    # 必须走拆分（read_multi_select 会把整串包成单元素列表，等于不拆）。
    # 列表按多选取不到时再当富文本分段拼成整段文本去拆——
    # 否则单行文本列的关键词会静默消失。
    raw = read_multi_select(value) if isinstance(value, list) else []
    if not raw:
        raw = re.split(r"[，,、;；\n]+", read_text(value))
    seen: set[str] = set()
    out: list[str] = []
    for word in raw:
        word = (word or "").strip()
        if word and word not in seen:
            seen.add(word)
            out.append(word)
    return out


def read_multi_select(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        out = []
        for item in value:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, dict) and item.get("name"):
                out.append(str(item["name"]))
        return out
    return []


def read_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def read_bool(value: Any) -> bool:
    return bool(value) if isinstance(value, bool) else str(value).lower() in ("true", "1", "是")


# 时间戳的合法区间（毫秒）。2000-01-01 ~ 2100-01-01。
# 超出这个范围的值一律当成「这一格是脏数据」而不是「一个很久以前/以后的时间」：
# 后面 datetime.fromtimestamp() 对超大值会抛 OverflowError/OSError，
# 那个异常发生在选行阶段，会把整张表打挂。
MIN_TIMESTAMP_MS = 946_684_800_000
MAX_TIMESTAMP_MS = 4_102_444_800_000


def read_timestamp_ms(value: Any) -> Optional[int]:
    """日期列读出来是毫秒时间戳。超出合法区间的脏值返回 None（=这一格没有时间）。"""
    number = read_int(value)
    if number is None:
        return None
    # 有些表把日期存成秒，宽松兼容一下。
    number = number * 1000 if abs(number) < 10_000_000_000 else number
    if not MIN_TIMESTAMP_MS <= number <= MAX_TIMESTAMP_MS:
        return None
    return number
