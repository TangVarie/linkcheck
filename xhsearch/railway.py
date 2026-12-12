"""Railway 日志：GraphQL 客户端 + 把结构化事件还原成运行历史。

面板要回答「上一轮到底发生了什么」，而巡检的日志在 Railway 那边。
这一层把两边接起来：拉 `environmentLogs`，从里面挑出
`RUN_LOG_JSON=1` 打到 stderr 的那些 JSON 行，重建成一轮一轮的摘要。

## 为什么用 environmentLogs 而不是 deploymentLogs

Railway 官方文档没写清 cron service 每次触发是**新建一个 deployment**
还是**复用同一个**。`environmentLogs` 是环境级的，返回的 `tags` 里带
`serviceId` / `deploymentId`——两种情况它都成立，而 `deploymentLogs`
要先知道 deployment id，猜错就一条也拉不到。

## 日志保留期是硬上限

Hobby 7 天 / Pro 30 天。**面板不另存一份**，所以「运行历史」最多往回看那么久。
要看月度趋势得另想办法（比如让 cron 把每轮摘要写进一张飞书表），
那是另一件事、另一笔工。

## 脱敏不是可选项

日志里可能出现 Key（上游报错话术会回显参数、我们自己的错误里也带过片段）。
这些文本要送到浏览器，所以 `redact()` 必须在返回之前跑，
而且是**先脱敏再截断**——反过来的话 Key 横跨截断边界时会漏半截出去。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Optional

from . import transport

ENDPOINT = "https://backboard.railway.com/graphql/v2"

# 一次最多拉这么多行。Railway 的限流是 Hobby 1000 次/小时、10 次/秒，
# 面板走 TTL 缓存，一小时几十次，余量两个数量级——瓶颈是响应体大小不是次数。
DEFAULT_LIMIT = 500
MAX_LIMIT = 5000

# 查询签名**已对着 backboard 做过 introspection 核实**（2026-08-26）：
#
#   environmentLogs(afterDate: String, afterLimit: Int, anchorDate: String,
#                   beforeDate: String, beforeLimit: Int,
#                   environmentId: String, filter: String): [Log!]!
#   Log     { attributes, message, severity, tags, timestamp }
#   LogTags { deploymentId, deploymentInstanceId, environmentId,
#             projectId, serviceId, snapshotId }
#
# 两个容易写错的地方，都是照着 `deploymentLogs` 想当然会踩的：
#
# * **没有 `limit`。** 有 `limit` 的是 `deploymentLogs` 和 `buildLogs`。
#   往 environmentLogs 上传 limit，GraphQL 在校验期就整个查询报错，
#   一条都拿不到——不是「少拿几条」。条数用 `beforeLimit`（从锚点往回取几条）。
# * **没有 `serviceId`。** `dnsQueryLogs` / `networkFlowLogs` 有，它没有。
#   按服务筛选只能走 `filter` 字符串里的 `@service:<id>`。
#
# introspection 不需要鉴权，签名哪天变了自己再打一次就知道：
#   curl -s -X POST https://backboard.railway.com/graphql/v2 \
#     -H 'Content-Type: application/json' \
#     -d '{"query":"{__type(name:\"Query\"){fields{name args{name}}}}"}'
#
# ⚠️ **要拿 `attributes { key value }`。** Railway 会把一行就是一个 JSON 对象的
# 日志当成「结构化日志」解析掉：`message` 字段当正文，其余字段全部变成
# attributes（docs.railway.com/observability/logs「Structured logs」）。
# RUN_LOG_JSON 打的事件没有 message 字段，所以在 Railway 上正文是空的，
# run_id / event 这些都在 attributes 里。只读 message 的话，运行历史永远是
# 「暂时没有可解析的运行记录」（踩过）。
_QUERY = """query environmentLogs($environmentId: String!, $filter: String,
                            $beforeLimit: Int) {
  environmentLogs(environmentId: $environmentId, filter: $filter,
                  beforeLimit: $beforeLimit) {
    timestamp
    message
    severity
    tags { serviceId deploymentId }
    attributes { key value }
  }
}"""


class RailwayError(RuntimeError):
    pass


class NotConfigured(RailwayError):
    """没配 Railway 凭据。这**不是错误**，只是这块功能没开。"""


@dataclass
class RailwayConfig:
    """Railway 凭据。

    ⚠️ **token 的选型是个安全决定，不只是配置。**

    同一套 GraphQL 上有 `variables` 查询。也就是说一个能读日志的
    **account / workspace token，同样能读回这个项目的全部环境变量**
    ——`TIKHUB_API_KEY`、`SOCIALDATAX_API_KEY`、`FEISHU_APP_SECRET` 全在里面。
    用一把能解开所有密钥的钥匙去换一段日志摘要，这笔交换不一定划算。

    所以优先用 **project token**（`RAILWAY_PROJECT_TOKEN`）：它只作用于
    一个项目的一个环境，走 `Project-Access-Token` 头。两个都配时用 project token。

    project token 能不能读 `environmentLogs` 还没实测过（见 docs/待验证清单.md）。
    读不了就只能退回 account token——那时请至少：建在**面板服务的服务级**变量里
    而不是项目级，并且知道这条风险的存在。实在不放心就整块关掉
    （不配任何 Railway 变量），面板其余部分照常работа。
    """

    token: str
    environment_id: str
    service_id: str = ""
    timeout: float = 20.0
    # project token 走的是另一个请求头，权限范围也小得多。
    project_scoped: bool = False

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.environment_id)

    @staticmethod
    def from_env(environ: dict) -> "RailwayConfig":
        project = (environ.get("RAILWAY_PROJECT_TOKEN") or "").strip()
        account = (environ.get("RAILWAY_API_TOKEN") or "").strip()
        return RailwayConfig(
            # project token 优先：两个都配时用范围更小的那个。
            token=project or account,
            project_scoped=bool(project),
            environment_id=(environ.get("RAILWAY_ENVIRONMENT_ID") or "").strip(),
            # **只认 RAILWAY_CRON_SERVICE_ID，不认 RAILWAY_SERVICE_ID**：后者是
            # Railway 往每个服务里自动注入的「本服务 ID」，在面板服务上它就是
            # 面板自己。以前两个都认、还优先它，结果过滤成「只看面板自己的访问
            # 日志」，巡检输出一条都进不来，运行历史永远是空的（踩过）。
            service_id=(environ.get("RAILWAY_CRON_SERVICE_ID") or "").strip(),
        )

    @property
    def service_ids(self) -> tuple[str, ...]:
        """要看哪几个服务。逗号或空格分隔，去重保序。

        队列和整轮拆成两个 cron 服务时两个 ID 都要填，否则只看得到一半的轮次。
        """
        seen: list[str] = []
        for part in self.service_id.replace("，", ",").replace(",", " ").split():
            if part not in seen:
                seen.append(part)
        return tuple(seen)

    def headers(self) -> dict:
        """两种 token 走不同的头，Railway 对此没有兼容处理。

        User-Agent 必须带：backboard 挡在 Cloudflare 后面，urllib 默认的
        `Python-urllib/3.x` 会被直接 403（error code: 1010）。那个 403 和
        「token 不对」长得一模一样，会把人送去重建一把好好的 token（踩过）。
        """
        key = "Project-Access-Token" if self.project_scoped else "Authorization"
        value = self.token if self.project_scoped else f"Bearer {self.token}"
        return {key: value, "Content-Type": "application/json",
                "User-Agent": transport.BROWSER_UA}

    def missing(self) -> list[str]:
        """还差哪些变量。面板要照原样说给人听，而不是只显示「日志不可用」。"""
        gaps = []
        if not self.token:
            gaps.append("RAILWAY_PROJECT_TOKEN（或 RAILWAY_API_TOKEN）")
        if not self.environment_id:
            gaps.append("RAILWAY_ENVIRONMENT_ID")
        return gaps


@dataclass
class LogLine:
    timestamp: str = ""
    message: str = ""
    severity: str = ""
    service_id: str = ""
    deployment_id: str = ""
    # 这一行如果是结构化事件，解析出来的 dict 放这里；不是就是 None。
    event: Optional[dict] = None

    @property
    def moment(self) -> Optional[datetime]:
        return parse_timestamp(self.timestamp)


def parse_timestamp(raw: str) -> Optional[datetime]:
    """Railway 给的是 RFC3339。**解析失败返回 None，绝不抛异常**——
    一行时间戳格式变了不该让整个日志面板打不开。"""
    if not raw:
        return None
    text = raw.strip().replace("Z", "+00:00")
    # 有些实现给的小数秒超过 6 位，fromisoformat 在 3.11 上会拒绝。
    if "." in text:
        head, _, rest = text.partition(".")
        digits = ""
        for ch in rest:
            if ch.isdigit():
                digits += ch
            else:
                break
        text = f"{head}.{digits[:6]}{rest[len(digits):]}" if digits else head + rest[len(digits):]
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def redact(text: str, secrets: Iterable[str]) -> str:
    """把已知密钥从文本里抹掉。

    和 `providers._redact` 同一个思路，但这里要对**一组**密钥各抹一次：
    送到浏览器的日志可能同时带上游 Key、飞书 Secret 和 Railway token。
    太短的值不替换——一个三字符的「密钥」会把正常文本打成马赛克。
    """
    for secret in secrets:
        secret = (secret or "").strip()
        if len(secret) < 8:
            continue
        text = text.replace(secret, "***")
        # 只泄露首尾片段也算泄露：上游的错误话术常常回显 `sk-abcd…wxyz`。
        text = text.replace(secret[:8], "***").replace(secret[-8:], "***")
    return text


def fetch_logs(
    config: RailwayConfig,
    *,
    limit: int = DEFAULT_LIMIT,
    filter_expr: str = "",
    secrets: Iterable[str] = (),
    post: Optional[Callable[..., transport.Response]] = None,
) -> list[LogLine]:
    """拉一批环境日志。已脱敏、已尽力解析出结构化事件。

    `post` 只为测试注入，生产走 `transport.post_with_retry`
    （重试、full jitter 退避、响应体上限都在那一层）。
    """
    if not config.enabled:
        raise NotConfigured("、".join(config.missing()) + " 没配")
    limit = max(1, min(int(limit), MAX_LIMIT))
    expr = filter_expr.strip()
    sender = post or transport.post_with_retry

    def one(filter_text: str) -> list[LogLine]:
        resp = sender(
            ENDPOINT,
            config.headers(),
            json.dumps({"query": _QUERY, "variables": {
                "environmentId": config.environment_id,
                "filter": filter_text,
                "beforeLimit": limit,
            }}),
            timeout=config.timeout,
            should_retry=lambda r: r.status == 0 or r.status >= 500 or r.status == 429,
        )
        return _parse_response(resp, secrets)

    services = config.service_ids
    if not services:
        return one(expr)
    # 只要这几个服务的日志。面板服务自己的访问日志混进来毫无价值，
    # 还会把真正要看的巡检输出挤出翻页窗口。
    #
    # 走 filter 字符串而不是参数：environmentLogs **没有** serviceId 参数
    # （有的是 dnsQueryLogs / networkFlowLogs）。
    #
    # 多个服务**每个单独查一次**再合并，不拼成一条 OR 过滤：一来 Railway 的
    # 过滤语法里 OR 怎么写没实测过，写错了是整条查询报错；二来队列每 5 分钟
    # 跑一轮、整轮一天三轮，共用一个 beforeLimit 窗口的话，整轮那几行会被
    # 队列的输出挤出去。各查各的，每个服务都有自己那 limit 条。
    if len(services) == 1:
        return one(f"@service:{services[0]} {expr}".strip())
    merged: list[LogLine] = []
    for service in services:
        merged.extend(one(f"@service:{service} {expr}".strip()))
    # 合并后按时间新的在前（调用方取前几百行当「最近的」）；
    # 时间戳解析不了的排最后，不丢。
    floor = datetime.min.replace(tzinfo=timezone.utc)
    merged.sort(key=lambda line: (line.moment is not None, line.moment or floor),
                reverse=True)
    return merged


def _parse_response(resp: transport.Response, secrets: Iterable[str]) -> list[LogLine]:
    if resp.status == 403 and "1010" in (resp.body or ""):
        raise RailwayError("Railway 前面的 Cloudflare 按 User-Agent 拦下了请求"
                           "（403 / error code 1010）。不是 token 的问题，别去重建它")
    if resp.status == 401 or resp.status == 403:
        # 不再劝人换 account token：那把钥匙能读回项目的全部密钥（见 RailwayConfig）。
        raise RailwayError(
            f"Railway 拒绝了这个 token（HTTP {resp.status}）："
            f"{redact(resp.body or '', secrets)[:120]}。"
            "检查 RAILWAY_PROJECT_TOKEN 是不是整串粘对了、没带空格或引号")
    if resp.status == 429:
        raise RailwayError("Railway 限流了（429）。Hobby 是 1000 次/小时，"
                           "把 PANEL_CACHE_SECONDS 调大一点")
    payload = resp.json()
    if not isinstance(payload, dict):
        raise RailwayError(
            f"Railway 返回的不是 JSON（HTTP {resp.status}）："
            f"{redact(resp.body or '', secrets)[:200]}")
    if payload.get("errors"):
        # GraphQL 的错误是 HTTP 200 + errors 数组。只看状态码会把每一个
        # 「字段名写错了」当成成功，然后拿到一个空列表——和「真的没有日志」
        # 长得一模一样，最难查。
        first = payload["errors"][0] if payload["errors"] else {}
        # 先抹再截：反过来的话，跨在截断处的密钥只会被抹掉首尾 8 个字符。
        message = redact(str(first.get("message") or first), secrets)[:300]
        hint = ""
        if "not authorized" in message.lower():
            # token 错了、或者读不了这个环境，Railway 都是 HTTP 200 + 这一句。
            hint = ("。这把 token 读不了这个环境的日志：确认它整串粘对了、建在这个项目、"
                    "建的时候选的是和 RAILWAY_ENVIRONMENT_ID 同一个环境")
        raise RailwayError("Railway GraphQL 报错：" + message + hint)
    raw = ((payload.get("data") or {}).get("environmentLogs")) or []
    lines: list[LogLine] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        tags = item.get("tags") or {}
        message = redact(str(item.get("message") or ""), secrets)
        event = _as_event(message)
        if event is None:
            # Railway 把 JSON 日志拆成了 attributes（见 _QUERY 上面的说明）。
            event = _as_event_dict(_attributes(item.get("attributes"), secrets))
            if event is not None and not message.strip():
                # 正文是空的：拼回原来那一行，原始日志那一栏才不是一片空白。
                message = json.dumps(event, ensure_ascii=False)
        lines.append(LogLine(
            timestamp=str(item.get("timestamp") or ""),
            message=message,
            severity=str(item.get("severity") or ""),
            service_id=str(tags.get("serviceId") or "") if isinstance(tags, dict) else "",
            deployment_id=str(tags.get("deploymentId") or "") if isinstance(tags, dict) else "",
            event=event,
        ))
    return lines


def _attributes(raw: Any, secrets: Iterable[str]) -> dict:
    """Railway 的 attributes（`[{key, value}]`，value 一律是字符串）→ dict。

    value 怎么编码的没有文档：数字、对象可能是 JSON 文本，字符串可能带引号也
    可能不带。所以能按 JSON 解析就解析，解析不了就当原样的字符串。
    嵌套对象万一被拍平成 `counts.正常` 这种键，再拼回嵌套的 dict。
    **先脱敏再解析**：这些值会原样进到浏览器里（比如 run_end 的 error）。
    """
    out: dict = {}
    if not isinstance(raw, list):
        return out
    for pair in raw:
        if not isinstance(pair, dict) or not pair.get("key"):
            continue
        text = redact(str(pair.get("value") if pair.get("value") is not None else ""),
                      secrets)
        try:
            value = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            value = text
        parts = str(pair["key"]).split(".")
        target = out
        for part in parts[:-1]:
            if not isinstance(target.get(part), dict):
                target[part] = {}
            target = target[part]
        target[parts[-1]] = value
    return out


def _as_event(message: str) -> Optional[dict]:
    """这一行是不是我们打的结构化事件。

    判据是「能解析成 JSON 对象 **且** 带 run_id 和 event」——只看
    「是不是 JSON」会把上游偶尔回显的 JSON 片段也收进来，
    那些没有 run_id，混进运行历史就是凭空多出来的轮次。
    """
    text = message.strip()
    if not text.startswith("{") or not text.endswith("}"):
        return None
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    return _as_event_dict(parsed)


def _as_event_dict(parsed: Any) -> Optional[dict]:
    """同一条判据，给已经是 dict 的（Railway 拆出来的 attributes）用。"""
    if not isinstance(parsed, dict):
        return None
    if "run_id" not in parsed or "event" not in parsed:
        return None
    return parsed


# ---------- 把事件重建成一轮一轮 ----------

@dataclass
class TableRun:
    label: str = ""
    rows: int = 0
    cost_yuan: float = 0.0
    counts: dict = field(default_factory=dict)
    used_providers: dict = field(default_factory=dict)
    failovers: int = 0
    breaker_tripped: bool = False
    budget_stopped: str = ""
    aborted_reason: str = ""
    fatal: bool = False
    # 本轮停了的平台 {平台: "[quota/402] 原话"}、因为 Key / 余额停用的通道 {通道: 原话}。
    # 面板「巡查卡住了」那一条靠这两样说清是哪一家、什么原因（channels.run_cause）。
    dead_platforms: dict = field(default_factory=dict)
    disabled_channels: dict = field(default_factory=dict)
    # 「刷新失败」的行按错误类别数（transport / rate_limit / unknown…）。
    failed_kinds: dict = field(default_factory=dict)
    # 同上再细一层：按（平台、哪家、哪个调用、类别、错误码）分组、各带一句原话（runner.failed_detail）。
    # 老日志没有这一项就是空列表。
    failed_detail: list = field(default_factory=list)
    # 被限流、一分钱没花、留到下一轮的行（runner.RunReport.rate_limited_rows）。
    rate_limited_rows: int = 0
    # 真拿到回答的行（runner.answered_rows）。None = 老日志没有这一项，退回按 counts 数。
    answered_rows: Optional[int] = None
    # 同上按平台分开 {"xhs": 3}（runner.answered_by_platform）。None = 老日志。
    answered_by_platform: Optional[dict] = None
    # 这张表刷完时 SocialDataX 还剩多少积分。runner 是在**表级**事件里发它的，
    # 收尾事件里没有——只从 run_end 读会永远读成 None（踩过）。
    points_balance: Optional[int] = None


@dataclass
class Run:
    run_id: str = ""
    mode: str = ""
    started_at: Optional[float] = None
    ended_at: Optional[float] = None
    exit_code: Optional[int] = None
    error: str = ""
    tables: list[TableRun] = field(default_factory=list)
    rows: int = 0
    cost_yuan: float = 0.0
    channels_dead: bool = False
    stopped: bool = False
    budget_stopped: str = ""
    # 这一轮跑完时 SocialDataX 还剩多少积分。**不是额外查来的**——
    # 每一次付费响应本来就带 `points.balance`，runner 已经写进 run_end 事件，
    # 这里只是捞出来。零请求、零 Key，而且它是「花完这一轮之后」的真实读数，
    # 比任何时点查询都更贴近「这轮花掉了多少」。
    # None = 这一轮没走 SocialDataX（全走 TikHub 了），不是 0。
    points_balance: Optional[int] = None

    @property
    def points_yuan(self) -> Optional[float]:
        """积分折成人民币。1 积分 = ¥0.01。"""
        if self.points_balance is None:
            return None
        return self.points_balance * 0.01

    @property
    def finished(self) -> bool:
        return self.ended_at is not None

    @property
    def breaker_tripped(self) -> bool:
        return any(t.breaker_tripped for t in self.tables)

    @property
    def failovers(self) -> int:
        return sum(t.failovers for t in self.tables)

    @property
    def ok(self) -> bool:
        """这一轮算不算「没事」。

        没收尾的轮子（有 run_start 没 run_end）一律算有事——那是被容器
        杀掉的形态（redeploy、回收、OOM），已经付过钱的结果多半丢了。
        """
        return (self.finished and not self.error and self.exit_code == 0
                and not self.channels_dead and not self.breaker_tripped)


_DETAIL_TEXT = ("platform", "channel", "call", "kind", "code")


def _failed_detail(value: Any) -> list:
    """表级事件里的 failed_detail（runner.failed_detail）。日志里来的东西不全信：
    只留认得的几格、都转成字符串 / 整数，坏掉的条目丢掉。"""
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        if not isinstance(item, dict):
            continue
        clean = {k: str(item.get(k) or "")[:60] for k in _DETAIL_TEXT}
        clean["rows"] = _as_int(item.get("rows"))
        clean["said"] = str(item.get("said") or "")[:300]
        if clean["rows"] > 0:
            out.append(clean)
    return out


def build_runs(lines: Iterable[LogLine], *, limit: int = 50) -> list[Run]:
    """把结构化事件重建成运行历史，最近的排前面。

    行级事件（EVENT_ROW）在这里**故意不展开**：一轮几百行，全塞进内存
    只为了在页面上显示一个数字。表级汇总里已经有 counts 了。
    """
    runs: dict[str, Run] = {}
    begun: set = set()      # 看到了 run_start 的轮子：开跑时刻以它为准
    for line in lines:
        event = line.event
        if not event:
            continue
        run_id = str(event.get("run_id") or "")
        if not run_id:
            continue
        run = runs.setdefault(run_id, Run(run_id=run_id))
        kind = event.get("event")
        stamp = event.get("ts")
        if kind == "run_start":
            run.mode = str(event.get("mode") or run.mode)
            run.started_at = _as_float(stamp, run.started_at)
            begun.add(run_id)
        elif kind == "table":
            run.mode = str(event.get("mode") or run.mode)
            first = parse_timestamp(str(event.get("checked_from") or ""))
            if first is not None and run_id not in begun:
                # 没有 run_start 的轮子（面板往前翻用的那份日志只拉表级汇总；原始日志也可能
                # 正好截在一轮中间）：表级事件的 ts 是这张表处理完才发的，拿它当开跑时刻会把
                # 「连着几轮全部刷新失败」的起点说晚几分钟，那一轮早些检查的行也对不上。
                # 这张表第一行的检查时刻比它准。
                at = first.timestamp()
                run.started_at = at if run.started_at is None else min(run.started_at, at)
            run.tables.append(TableRun(
                label=str(event.get("table") or ""),
                rows=_as_int(event.get("rows")),
                cost_yuan=_as_float(event.get("cost_yuan"), 0.0) or 0.0,
                counts=event.get("counts") or {},
                used_providers=event.get("used_providers") or {},
                failovers=_as_int(event.get("failovers")),
                points_balance=(None if event.get("points_balance") is None
                                else _as_int(event.get("points_balance"))),
                breaker_tripped=bool(event.get("breaker_tripped")),
                budget_stopped=str(event.get("budget_stopped") or ""),
                aborted_reason=str(event.get("aborted_reason") or ""),
                fatal=bool(event.get("fatal")),
                dead_platforms=_str_dict(event.get("dead_platforms")),
                disabled_channels=_str_dict(event.get("disabled_channels")),
                failed_kinds={k: _as_int(v) for k, v in _str_dict(event.get("failed_kinds")).items()},
                failed_detail=_failed_detail(event.get("failed_detail")),
                rate_limited_rows=_as_int(event.get("rate_limited_rows")),
                answered_rows=(None if event.get("answered_rows") is None
                               else _as_int(event.get("answered_rows"))),
                answered_by_platform=(
                    None if not isinstance(event.get("answered_by_platform"), dict)
                    else {k: _as_int(v) for k, v in _str_dict(event.get("answered_by_platform")).items()}),
            ))
        elif kind == "run_end":
            run.mode = str(event.get("mode") or run.mode)
            run.ended_at = _as_float(stamp, run.ended_at)
            run.exit_code = _as_int(event.get("exit_code"))
            run.error = str(event.get("error") or "")
            run.rows = _as_int(event.get("rows"))
            run.cost_yuan = _as_float(event.get("cost_yuan"), 0.0) or 0.0
            run.channels_dead = bool(event.get("channels_dead"))
            run.stopped = bool(event.get("stopped"))
            run.budget_stopped = str(event.get("budget_stopped") or "")
            balance = event.get("points_balance")
            run.points_balance = None if balance is None else _as_int(balance)
        # EVENT_ROW 有意忽略，见 docstring。
        if run.started_at is None and stamp is not None:
            run.started_at = _as_float(stamp, None)

    for run in runs.values():
        # 没有 run_end 的轮子，汇总从表级事件里凑——那正是被杀掉的形态，
        # 显示「处理了多少行、花了多少」比显示一片空白有用得多。
        if not run.finished and run.tables:
            run.rows = run.rows or sum(t.rows for t in run.tables)
            run.cost_yuan = run.cost_yuan or sum(t.cost_yuan for t in run.tables)
        # 「跑完剩」：收尾事件带了就以它为准（那是这一轮**最后**看到的余额）；
        # 没带就从表级事件里取**最小**的那个——和 runner 合并同一张表的多次
        # 读数时一个口径，宁可低报。全走 TikHub 的轮子一个都没有，保持 None，
        # 页面显示「—」而不是 ¥0。
        if run.points_balance is None:
            seen = [t.points_balance for t in run.tables
                    if t.points_balance is not None]
            run.points_balance = min(seen) if seen else None

    ordered = sorted(runs.values(),
                     key=lambda r: (r.started_at or 0.0, r.run_id), reverse=True)
    return ordered[:limit]


def _str_dict(value: Any) -> dict:
    """日志里的 {名字: 原话}；不是字典就当没有。"""
    if not isinstance(value, dict):
        return {}
    return {str(k): str(v) for k, v in value.items()}


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _as_float(value: Any, default: Optional[float]) -> Optional[float]:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if result == result else default
