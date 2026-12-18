"""监控面板：一个常驻 HTTP 服务。不发巡检付费请求，写操作只走下面 do_POST 那张白名单。

**这个进程不发巡检付费请求。** 它只做三件事：读飞书表、聚合、渲染。
巡检仍然只有那一个 Railway cron service 在跑——`xhsearch/runlock.py` 是
文件锁，跨容器挡不住第二个付费执行者，所以面板从设计上就不许成为执行者。
代码层面的保证：这个模块不 import 供应商那一层，也不调用任何会发付费请求的
函数——有一条测试按 AST 逐个节点检查，不是靠字符串搜。

计费的外呼只有三处，都是**人在页面上亲手点了才发**，都不在这个模块里发：

* **运营在单个项目日报里点「AI 归纳（按次计费）」按钮时的 DeepSeek 草稿（D-233 U1）**（POST `/api/report-ai`，见
  `report_ai.py`）：按需、15 分钟短缓存、「重新生成」30 秒冷却、整个进程一天最多真问
  `REPORT_AI_DAILY_CAP` 次（可选，默认 `report_ai.DAILY_CAP`）、有超时，不参与任何轮询，也不碰业务表。不配 `DEEPSEEK_API_KEY` 就整块降级成人工填写。
* **运营面板「AI 读文件」草拟节点和指标**（POST `/api/ops/draft`，见 `ops_ai.py`，12-11 加）：
  同一份字 24 小时只真问一次、「重新读一遍」60 秒冷却、整个进程一天最多真问
  `ops_ai.DAILY_CAP` 次；回的是草稿不写表，人勾选后才走 `/api/ops/add_many` 写进「项目要事」。
  同样用 `DEEPSEEK_API_KEY`，不配就没有这个按钮。
* **「搜索可见试跑」那一栏的「跑第一轮」和后面几轮**（POST `/api/trial/start`，见
  `trial.py`，2026-11-16 加）：页面上先给出「最多几次、多少钱」，人点了确认才跑；
  整个试跑有写死的上限（280 次 / ¥20），账本和租约存在登记表 base 里，重新部署不丢、
  两处同时点只有一处能跑。这一栏的其余按钮（看状态、空跑、只重出报告）不花钱。
  它不是巡查，也不替巡查发任何请求；没有任何定时的东西会点它。

## 为什么敢用标准库的 http.server

Python 文档自己写着「not recommended for production, it only implements
basic security checks」。用它是为了守住这个项目的零依赖，代价逐条堵掉：

* **不用 `SimpleHTTPRequestHandler`**——它会跟符号链接、能读到目录外的文件。
  面板不从磁盘 serve 任何东西，HTML 在内存里拼好写出去。
* **响应头全是写死的常量**——`send_header()` 不校验 CRLF，任何把用户输入
  放进响应头的路径都是头注入，所以干脆没有这种路径。
* **请求体卡上限**（`MAX_BODY_BYTES`）——它没有内置上限，不卡就是一个
  「发一个超大 body 把内存打爆」的洞。
* **不开 HTTP/1.1 长连接**——保持默认的 HTTP/1.0，每个响应后关连接。
  少一点吞吐，换掉一整类 keep-alive 上的请求走私/长度失配问题。
* **socket 有超时**，线程是 daemon，进程不会被半开连接拖住。

再加两层是环境给的：Railway 的边缘做 TLS 终止和一遍 HTTP 解析，面板不直接
面对裸 TCP；以及除 `/healthz` 外所有路由都要口令。

要给更大范围的人用，正确做法是前面放 nginx/Caddy——那会打破零依赖，
所以现在不做，但这个取舍写在这里，不是等出事了才发现。
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Collection, Iterable, Optional
from urllib.parse import parse_qs, urlparse

from . import balance as balance_mod
from . import board as board_mod
from . import boosts as boosts_mod
from . import brand_views
from . import directions, directions_view, index_marks, manual_numbers, period_check, period_view
from . import rising, rising_view
from . import after_burst, after_burst_view
from . import milestones, milestones_view
from . import direction_notes, direction_notes_view
from . import project_notes
from . import ops as ops_mod, ops_ai, ops_desk, ops_view
from . import knowledge_collect, knowledge_view, ops_knowledge
from . import people as people_mod
from . import search_daily as search_daily_mod
from . import search_daily_view
from . import (channels as channels_mod, feishu, handoff as handoff_mod, keep as keep_mod,
               negatives, panel_fonts, panel_settings, panel_view, provision, railway, readout,
               registry, report_ai as report_ai_mod, schema, standby as standby_mod,
               strategy as strategy_mod, summary, tablespec, trial as trial_mod)

tablespec_BadTarget = tablespec.BadTarget
from .config import Settings

# 请求体上限。默认 64 KiB：登录表单和各个写接口的 JSON 都远小于它。只有运营面板上传
# （POST /api/ops/upload）放宽到 ops.UPLOAD_BODY_BYTES（见 _read_body）。
MAX_BODY_BYTES = 64 * 1024
# 读一个请求最多等这么久。半开连接不该占着一个线程不放。
SOCKET_TIMEOUT_SECONDS = 30.0
# 会话有效期。面板是内部工具，一天一次登录不算负担。
SESSION_TTL_SECONDS = 12 * 3600
# 口令最短长度。**拒绝启动**而不是警告——一个 4 位口令的公网面板，
# 和没有口令的区别只是攻击者要多试几千次。
MIN_PASSWORD_LENGTH = 12
# 显式配的签名密钥至少这么长。猜中它就能自己签一个未来过期的会话 Cookie，
# **完全绕过 PANEL_PASSWORD**——而且伪造 Cookie 这条路根本不经过
# LoginThrottle，连节流都碰不到，可以离线穷举。不填时自动生成的就是
# 32 字节，显式填的没理由比它弱。
MIN_SECRET_LENGTH = 32
# 一次最多勾多少行「排队刷新」。「全选」一次勾几千行 = 下一轮直接顶穿预算。
# 这个上限和 MAX_RECORDS_PER_RUN 是两回事：那个是 cron 那边的，
# 这个是防手滑的——面板上一个「全选」比误改一列容易得多。
MAX_QUEUE_ROWS = 200
# 根地址 / 是工作台首页（2026-12-11 加，panel_view.portal_page）：三张卡，分别进监控、运营、策略三个面板；
# 不读飞书、不读写作台、不摆任何数。三个面板不互相跳，统一从工作台进（owner 12-08 / 12-11）。
# 监控面板（原来的 /，`_page()`）挪到 /monitor。四页同一道口令、同一个登录。
MONITOR_PATH = "/monitor"
# 策略面板（/strategy，见 strategy.py）。只读：和监控面板同一道口令、同一份缓存，不另读飞书；
# 有两块要读「面板设置」，都在后台读、打开页面不等它们：
# 「这一期做出来没有」用 manual_numbers.Feed（manual.numbers、board.periods 两格和那张「搜索指数」表，
# 离上次读超过 1 分钟才读，和监控面板「搜索指数（每周一贴）」同一份）；
# 「搜索可见（每天一次）」用 search_daily.Feed（离上次读超过 5 分钟才读）。
STRATEGY_PATH = "/strategy"
# 流量看板（/board）、数据大库（/data）、素人发帖（/people），见 board.py / people.py。全是只读的
# GET 筛选：和监控面板同一道口令、同一份缓存，不另读飞书、什么都不写。
BOARD_PATH = "/board"
DATA_PATH = "/data"
PEOPLE_PATH = "/people"
# 评论维护汇总（/upkeep，2026-12-17 加，见 upkeep.py）：一个项目从留痕起巡查了多少篇、检出多少负面、标了几次
# 「已处理」、转交控评几次，加业务表此刻的几样人工记录。只读、不花钱；和上面几页不同，它有人打开才另读一趟
# 「巡检留痕」和业务表的几列（panel.Upkeep，缓存半小时）。CSV：汇总一个项目一行，帖子明细一个飞书行一行。
UPKEEP_PATH = "/upkeep"
UPKEEP_CSV = UPKEEP_PATH + ".csv"
UPKEEP_POSTS_CSV = UPKEEP_PATH + "-posts.csv"
# 运营面板（/ops，2026-12-11 加，见 ops.py / ops_view.py）：运营记节点、指标，传方向、知识文件。和监控面板同一道口令；
# 写的是「项目要事」表（POST /api/ops/<动作>，要 CSRF 头），上传时交给写作台（ops_desk.py，两个环境变量都可选）。
OPS_PATH = "/ops"
OPS_FILE_PATH = "/ops/file"
# 运营面板的「行业知识」页（/ops/knowledge，2026-12-18 加，见 ops_knowledge.py / knowledge_view.py）：团队看、写、改、核过
# 写作台的行业知识条目，给写作台代号订知识包。条目存在写作台，面板只转一手（POST /api/ops/knowledge，要 CSRF 头）；
# 不靠飞书的登记表，写作台接上了就能用。
KNOWLEDGE_PATH = "/ops/knowledge"
KNOWLEDGE_API = "/api/ops/knowledge"
# 包代号、条目编号（查询串里的 pack / key）：面板这头只认这几种字，别的当没带；对不对写作台那头再卡。
KNOWLEDGE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
# 登录后回到哪一页：只认这几个写死的路径（Location 头里只放常量，见 _do_login）。
LOGIN_TARGETS = ("/", MONITOR_PATH, STRATEGY_PATH, BOARD_PATH, DATA_PATH, PEOPLE_PATH, OPS_PATH,
                 UPKEEP_PATH, KNOWLEDGE_PATH)
# 登录失败的限速：同一来源在窗口内失败这么多次就先歇着。
LOGIN_MAX_FAILURES = 10
LOGIN_WINDOW_SECONDS = 300
# 登录页上那一句（2026-12-13 改：以前只说「口令不对」，不说还能试几次、错多了会怎样）。次数、分钟数跟着上面两个数。
LOGIN_WRONG = (f"口令不对，再输一次。连错 {LOGIN_MAX_FAILURES} 次要等 "
               f"{LOGIN_WINDOW_SECONDS // 60} 分钟。")
LOGIN_BLOCKED = f"连错太多次了，{LOGIN_WINDOW_SECONDS // 60} 分钟后再试。"


class ConfigError(RuntimeError):
    """配置不对，拒绝启动。"""


class _HalfBuilt(Exception):
    """「两张表一起建」第一步（「搜索指数」表、开权限）成了、第二步（「项目要事」表）没成：带着第一步的回执往外抛，
    出错那句前面接上第一步的结果（建好了、哪几处权限没开成）。不接的话没开成的权限就没人知道了：
    那个多维表格记上「开过」以后不会再开，也不会再说一遍。`cause` 是第二步原来的异常，状态码和错误照它翻。"""

    def __init__(self, index: dict, cause: Exception):
        super().__init__(str(cause))
        self.index = index
        self.cause = cause


@dataclass
class PanelConfig:
    password: str
    secret: bytes
    port: int = 8080
    cache_seconds: float = 60.0
    # 最后一个请求之后多久没人来，后台就停止整表拉取（见 Cache）。0 = 永不停。
    # 默认 0（owner 2026-10-16 拍板）：停过之后每次打开都要先等一趟整表取数，
    # 进来看一眼就得干等；后台一直刷只花飞书的免费读额度，不花钱。
    idle_minutes: float = 0.0
    show_digest: bool = False
    # 飞书租户域名。直达链接靠它拼出来，而面板的价值有一半在那个链接上。
    feishu_base: str = "https://feishu.cn"
    # 补选项默认不做：PUT fields 对 property 是整体覆盖、飞书按 id 认选项，
    # 写错一次就是清空全表那一列的值且不可逆。在一张废表上验过再开
    # （步骤见 docs/待验证清单.md）。
    allow_option_patch: bool = False
    registry_target: str = ""
    app_id: str = ""
    app_secret: str = ""
    # 待办行上「哪一条」读哪一列。**空 = 面板自己在表里找**
    # （`summary.LABEL_CANDIDATES`，「笔记内容」打头）。写了就只认它——
    # 表里没有那一列会在项目卡上点名，而不是悄悄换一列。
    label_column: str = ""
    # 「直接新建一张」建完给谁开权限。不配的话建出来的表只有应用能管：
    # 人打开只有「可阅读」，连链接分享范围都动不了。运营背后的飞书账号各不
    # 相同，所以编辑权限给**群**；管理权限给具体的人，不再全绑在机器人上。
    table_managers: tuple = ()        # FEISHU_TABLE_MANAGERS：邮箱 / ou_ open_id → 可管理
    table_editor_chats: tuple = ()    # FEISHU_TABLE_EDITOR_CHATS：oc_ chat_id → 可编辑
    table_owner: str = ""             # FEISHU_TABLE_OWNER：把所有权转给这个人（可选）

    # 余额那一块。两家的余额端点都是官方标明零费用的（见 xhsearch/balance.py
    # 开头那张表），所以「面板不发付费请求」这条不变量没被动过——
    # 而且面板本来就一直在发免费请求（飞书、Railway）。
    show_balance: bool = True
    tikhub_base: str = ""
    socialdatax_base: str = ""
    usd_to_cny: float = 7.2
    # 余额还够跑几天，低于这个就报红/报黄。做成两级是因为它们要人做的事
    # 不一样：黄 = 该安排充值了，红 = 再不管就要断供。
    runway_warn_days: float = 14.0
    runway_alert_days: float = 5.0
    # 面板在跑哪个 commit。Railway 自己会注入 RAILWAY_GIT_COMMIT_SHA。
    # 有它才能一眼回答「这个修复上线了吗」——这一轮排查里，这个问题
    # 出现了两次，每次都只能靠问，而问和答之间就是一次白跑的部署。
    # 读不到就是空串，页脚整块不显示（本地跑、别的平台跑都不该硬编一个假值）。
    commit: str = ""
    api_keys: dict = field(default_factory=dict)
    # DeepSeek 只用于人点了按钮才发的两处草稿（日报「AI 归纳」、运营面板「AI 找节点和指标」），
    # 不在轮询或巡检中调用。
    deepseek_api_key: str = ""
    deepseek_timeout: float = 20.0
    # 日报 AI 草稿一天最多真问几次（REPORT_AI_DAILY_CAP，可选）：不设就是 report_ai.DAILY_CAP。
    report_ai_daily_cap: int = report_ai_mod.DAILY_CAP
    railway: railway.RailwayConfig = field(
        default_factory=lambda: railway.RailwayConfig(token="", environment_id=""))
    # 工作台首页和登录页的大标题（PANEL_PORTAL_TITLE，可选）：去两头空白、最多 30 个字，没设是「系统工作台」
    # （panel_view.portal_title）。真名字只设在 Railway 上，仓里不写。
    portal_title: str = panel_view.PORTAL_TITLE
    # 送到浏览器的日志文本要按这一组逐个脱敏。**别只放上游 Key**：
    # 飞书 Secret、Railway token、面板口令同样可能出现在某条报错话术里。
    secrets: tuple = ()

    @staticmethod
    def from_env(environ: Optional[dict] = None) -> "PanelConfig":
        env = environ if environ is not None else os.environ
        password = (env.get("PANEL_PASSWORD") or "").strip()
        if not password:
            raise ConfigError(
                "没设 PANEL_PASSWORD，拒绝启动。这个服务会把所有项目的监控数据"
                "放到公网上，不能默认裸奔。设一个长口令再来（参考 .env.example）")
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ConfigError(
                f"PANEL_PASSWORD 只有 {len(password)} 个字符，至少要 "
                f"{MIN_PASSWORD_LENGTH} 个。公网上的短口令等于没有口令")
        raw_secret = (env.get("PANEL_SECRET") or "").strip()
        if raw_secret and len(raw_secret) < MIN_SECRET_LENGTH:
            raise ConfigError(
                f"PANEL_SECRET 只有 {len(raw_secret)} 个字符，至少要 "
                f"{MIN_SECRET_LENGTH} 个。它签的是会话 Cookie——猜中就能"
                "绕过 PANEL_PASSWORD 直接进来，而且伪造 Cookie 不走登录节流，"
                "可以离线慢慢试。生成一个："
                'python3 -c "import secrets; print(secrets.token_hex(32))"')
        # 不填就每次启动随机生成：重启即掉线，比一个默认密钥好得多——
        # 默认密钥会被写进文档、被复制到每一个部署里，等于人人都能伪造会话。
        secret = raw_secret.encode("utf-8") if raw_secret else secrets.token_bytes(32)
        return PanelConfig(
            password=password,
            secret=secret,
            port=_int_env(env, "PORT", 8080, 1, 65535),
            cache_seconds=_float_env(env, "PANEL_CACHE_SECONDS", 60.0, 5.0, 3600.0),
            idle_minutes=_float_env(env, "PANEL_IDLE_MINUTES", 0.0, 0.0, 1440.0),
            show_digest=_bool_env(env, "PANEL_SHOW_DIGEST", False),
            feishu_base=_feishu_base(env),
            allow_option_patch=_bool_env(env, "PANEL_ALLOW_OPTION_PATCH", False),
            registry_target=(env.get("FEISHU_REGISTRY") or "").strip(),
            app_id=(env.get("FEISHU_APP_ID") or "").strip(),
            app_secret=(env.get("FEISHU_APP_SECRET") or "").strip(),
            label_column=(env.get("PANEL_LABEL_COLUMN") or "").strip(),
            table_managers=_list_env(env, "FEISHU_TABLE_MANAGERS"),
            table_editor_chats=_list_env(env, "FEISHU_TABLE_EDITOR_CHATS"),
            table_owner=(env.get("FEISHU_TABLE_OWNER") or "").strip(),
            commit=(env.get("RAILWAY_GIT_COMMIT_SHA") or "").strip()[:7],
            show_balance=_bool_env(env, "PANEL_SHOW_BALANCE", True),
            runway_warn_days=_float_env(env, "PANEL_RUNWAY_WARN_DAYS",
                                        14.0, 0.5, 3650.0),
            runway_alert_days=_float_env(env, "PANEL_RUNWAY_ALERT_DAYS",
                                         5.0, 0.5, 3650.0),
            deepseek_api_key=(env.get("DEEPSEEK_API_KEY") or "").strip(),
            deepseek_timeout=_float_env(env, "DEEPSEEK_TIMEOUT_SECONDS", 20.0, 5.0, 60.0),
            report_ai_daily_cap=_int_env(env, "REPORT_AI_DAILY_CAP", report_ai_mod.DAILY_CAP,
                                         1, 1000),
            railway=railway.RailwayConfig.from_env(env),
            portal_title=panel_view.portal_title(env.get("PANEL_PORTAL_TITLE")),
            secrets=_secrets(env),
        )


def _int_env(env, name, default, minimum, maximum) -> int:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"环境变量 {name} 的值 {raw!r} 不是整数") from exc
    if not minimum <= value <= maximum:
        raise ConfigError(f"环境变量 {name} 的值 {value} 超出 [{minimum}, {maximum}]")
    return value


def _float_env(env, name, default, minimum, maximum) -> float:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"环境变量 {name} 的值 {raw!r} 不是数字") from exc
    if value != value or not minimum <= value <= maximum:
        raise ConfigError(f"环境变量 {name} 的值 {raw} 超出 [{minimum}, {maximum}]")
    return value


def _list_env(env, name) -> tuple:
    """逗号 / 分号分隔的一组值，每一项两头的空白去掉。空 = 空元组。

    **不按空白切**：手机号常写成「+86 138-0000-0000」，按空白切会变成两个人
    （`+86` 和 `138-0000-0000`），谁都对不上。号码内部的空格和连字符交给
    provision.normalize_mobile 去掉。
    """
    raw = env.get(name) or ""
    return tuple(v.strip() for v in re.split(r"[,;，；]+", raw) if v.strip())


def _bool_env(env, name, default: bool) -> bool:
    raw = (env.get(name) or "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"环境变量 {name} 的值 {raw!r} 看不懂，填 1/0")


def _secrets(env) -> tuple:
    """所有可能出现在日志里、绝不能送到浏览器的值。

    宁可多列几个：漏一个的代价是把生产密钥贴在一个公网页面上，
    多列一个的代价只是某条日志里多几个星号。
    """
    # ⚠️ `RailwayConfig.from_env()` **优先**用 RAILWAY_PROJECT_TOKEN，
    # 漏掉它就等于把正在用的那把钥匙原样贴在公网页面上。
    # `tests/test_panel.py` 里有一条 AST 不变量钉住这件事：railway.py 读的
    # 每一个凭据环境变量都必须出现在这个名单里。
    names = ("TIKHUB_API_KEY", "SOCIALDATAX_API_KEY", "FEISHU_APP_SECRET",
             "FEISHU_APP_ID", "RAILWAY_PROJECT_TOKEN", "RAILWAY_API_TOKEN",
             "PANEL_PASSWORD", "PANEL_SECRET", "DEEPSEEK_API_KEY", "OPS_DESK_TOKEN")
    out = [v for v in ((env.get(n) or "").strip() for n in names) if v]
    # 管理员的手机号 / 邮箱不是密钥，但同样不该出现在这个共用口令的页面上。
    # `provision.redact` 已经在源头抹过一遍；这里是第二道——运行日志是 cron
    # 那个进程打的，将来某条话术回声了身份，面板这边也不会原样贴出来。
    # 是**逐项**加进来的：整串「a,b」在日志里永远不会原样出现，抹不到任何东西。
    out += [v for v in _list_env(env, "FEISHU_TABLE_MANAGERS")]
    owner = (env.get("FEISHU_TABLE_OWNER") or "").strip()
    if owner:
        out.append(owner)
    return tuple(out)


# 直达链接只允许指向飞书自己。这个域名会被渲染进页面上每一个「去这一行」，
# 而它的来源是配置（将来还会是注册表——运营能改的地方）。不过白名单的话，
# 一个改过的域名就是一整屏钓鱼链接，指向的还是「点进去填飞书账号」的场景。
FEISHU_HOSTS = ("feishu.cn", "larksuite.com", "feishu-pre.net")
DEFAULT_FEISHU_BASE = "https://feishu.cn"


def allowed_feishu_base(raw: str) -> str:
    """把一个候选域名收敛成安全的 base，不合格返回空串。

    只放行 https + 飞书自己的域名（含子域）。
    """
    text = (raw or "").strip().rstrip("/")
    if not text:
        return ""
    if not text.startswith(("http://", "https://")):
        text = "https://" + text
    parsed = urlparse(text)
    if parsed.scheme != "https" or not parsed.hostname:
        return ""
    host = parsed.hostname.lower()
    if not any(host == d or host.endswith("." + d) for d in FEISHU_HOSTS):
        return ""
    return f"https://{parsed.netloc}"


def _feishu_base(env) -> str:
    """直达链接的域名。

    优先 `FEISHU_DOMAIN`；没设就从 `FEISHU_TABLES` 里第一条完整网址上扒一个下来
    （多表配置里本来就常常直接粘网址）；都没有就退回 `https://feishu.cn`。
    退回值多半也能跳转，但不保证——所以面板上会提示去设 `FEISHU_DOMAIN`。

    每一个候选都要过 `allowed_feishu_base`：不认识的域名一律丢掉退回默认值，
    而不是「用户填什么就渲染什么」。
    """
    explicit = allowed_feishu_base(env.get("FEISHU_DOMAIN") or "")
    if explicit:
        return explicit
    spec = env.get("FEISHU_TABLES") or ""
    for chunk in spec.replace("；", ";").split(";"):
        if "://" not in chunk:
            continue
        candidate = allowed_feishu_base(chunk[chunk.index("http"):].strip().split("/base")[0].split("/wiki")[0])
        if candidate:
            return candidate
    return DEFAULT_FEISHU_BASE


# ---------- 取数 ----------

def collect(
    tables: list[tuple[str, feishu.Bitable]],
    settings: Settings,
    api_keys: dict[str, str],
    *,
    show_digest: bool = False,
    feishu_base: str = DEFAULT_FEISHU_BASE,
    now: Optional[datetime] = None,
    secrets: Iterable[str] = (),
    settings_for: Optional[Callable[[str], Settings]] = None,
    label_column: str = "",
    disabled_tables: Iterable[str] = (),
    kept: Optional[keep_mod.Book] = None,
    previous: Optional[summary.Overview] = None,
) -> summary.Overview:
    """把每张表读一遍、聚合成 Overview。**只读，不花钱。**

    `disabled_tables` 是注册表里**停用了**的那些表的名字。它们不读、不统计，
    但要随快照一起带到页面上：停用之后那张表是从页面上**整体消失**的，
    不说一句的话，「停用了」和「读不到了」在运营眼里长得一模一样。

    一张表出问题只影响它自己那张卡：错误写进 `ProjectSnapshot.error` 并置 `incomplete=True`，
    其余表照常展示。若传入 `previous`（或经 `Cache.refresh` 刷新）且该表有上次完整快照，
    保留上次完整读数与快照时间而不以残缺页覆盖，并停报该表全量预计花费。

    `secrets` 是最后一道脱敏：`诊断信息` 那一列存的是上游的错误话术，
    `providers._redact` 在写进表之前已经脱过一次，但那只脱了当时那家的 Key，
    而且是**写入时**的行为——表里可能还留着更早版本写下的值。
    这里是送上公网页面前的最后一次机会，成本只是几次字符串替换。

    `kept` 是「老帖继续查」名单（cli 每次取数读一次「面板设置」里那一格）。名单上的老帖
    和 cron 一样不算已归档；名单本身整理成 Overview.keep 给那一栏用。
    """
    now = now or datetime.now(timezone.utc)
    projects: list[summary.ProjectSnapshot] = []
    scrub = (lambda text: railway.redact(text, secrets)) if secrets else None
    # 跨表共用：同一篇登记在两张表里，「预计花费」只算一次（和 cron 一个口径）。
    seen_calls: set = set()
    for label, table in tables:
        # 逐表 Settings：cron 那边 `_run_locked` 是逐表 `apply_overrides` 的。
        # 这里不跟着做，改过 归档天数 的项目会出现「面板说到期 12 行、
        # cron 刷了 40 行」这种谁都不信的局面。不传就是全局那一份。
        per_table = settings_for(table.table_id) if settings_for else settings
        snap = _collect_one(
            label, table, per_table, api_keys,
            show_digest=show_digest, feishu_base=feishu_base, now=now,
            scrub=scrub, label_column=label_column, seen_calls=seen_calls, kept=kept)
        snap.refresh_text = per_table.refresh.describe()
        snap.archive_days = per_table.refresh.archive_after_days
        snap.kept_interval_hours = per_table.refresh.kept_interval_hours()
        snap.refresh_custom = (
            per_table.refresh.tiers != settings.refresh.tiers
            or per_table.refresh.archive_after_days != settings.refresh.archive_after_days)
        snap.negatives_accumulate = negatives.accumulates(per_table)
        projects.append(snap)
    overview = summary.Overview(
        projects=projects,
        generated_at=now,
        disabled_tables=[t for t in disabled_tables if t],
        keep=summary.keep_list(projects, kept),
        keep_error=kept.error if kept is not None else "",
        _kept_book=kept,
    )
    if previous is not None:
        overview = summary.retain_complete_snapshots(overview, previous)
    return overview


def _mark_read_incomplete(
    blank: summary.ProjectSnapshot,
    reason: str,
    *,
    health: Optional[list[str]] = None,
) -> summary.ProjectSnapshot:
    blank.error = reason
    blank.incomplete = True
    blank.incomplete_reason = reason
    blank.estimate_blocked = f"本次读取未完成（{reason}），无法给出全表待刷行数与预计花费"
    if health is not None:
        blank.health = health
    return blank


def _collect_one(label, table, settings, api_keys, *,
                 show_digest, feishu_base, now,
                 scrub: Optional[Callable[[str], str]] = None,
                 seen_calls: Optional[set] = None,
                 label_column: str = "",
                 kept: Optional[keep_mod.Book] = None,
                 ) -> summary.ProjectSnapshot:
    route = getattr(table, "route", "base")
    blank = summary.ProjectSnapshot(
        label=label, app_token=table.app_token, table_id=table.table_id,
        route=route,
        table_url=summary.table_url(feishu_base, table.app_token,
                                    table.table_id, route=route))
    f = settings.fields
    try:
        meta = table.fields_meta()
    except Exception as exc:                                    # noqa: BLE001
        return _mark_read_incomplete(blank, f"读字段元数据失败：{exc}")
    if not meta:
        # None（读失败）和空 dict（0 列）同罪，和 doctor 一个口径：
        # 多维表格的主字段不可删，健康的表不可能一列都没有。
        return _mark_read_incomplete(
            blank,
            "读不到字段列表。多半是应用没被加进这张多维表格："
            "表格右上角「…」→「添加文档应用」，权限给「可编辑」。"
            "若这张表开了「高级权限」，还要在高级权限里给应用「可管理」——"
            "漏这一步的表现是读到空结果而不是报错。",
        )

    known = set(meta)
    health = schema.schema_problems(settings, meta)
    # 「下次检查时间」那一列的公式跟这张表的刷新频率对不上，就一直挂在卡上，
    # 不能只在改参数那一下的回执里闪一次（见 provision.next_check_drift）。
    # 两列「下次…时间」并存也要说：机器只换其中一列，运营看的可能是另一列。
    notes = [provision.next_check_drift(settings, meta), provision.next_check_shadows(meta)]
    health = [*health, *(n for n in notes if n)]
    # 「哪一条」用哪一列，在 search 之前定下来（下面那条纪律的同一个原因）。
    picked = summary.pick_label_column(known, label_column)
    # 只请求确实存在的列：按名字请求不存在的列会让整个 search 报 1254045，
    # 一行都读不回来（和 runner.load_rows 同一条纪律）。
    # 「相关截图」「数据整理」跟着同一次 search 读回来，数「截图传了、
    # 数没出来」的行（见下面），策略面板清单②也从「数据整理」拆曝光；「撰稿人」
    # 只有清单②用；「方向」（只读不写）给数据大库筛、排、导出和清单②，表里叫法不一，
    # 只请求第一个有的那个名字（pick_direction_column）；投流记录那五列（只读不写，boosts.COLUMNS：
    # 开投时间、投流结果、投流平台、维护时间、维护情况）给策略面板块①②——都不多发一个请求。
    wanted = [c for c in summary.panel_fields(
                  settings, show_digest=show_digest,
                  extra=(picked, summary.PERSONA_COLUMN, summary.WRITER_COLUMN,
                         summary.pick_direction_column(known),
                         readout.SCREENSHOT_COLUMN, readout.DATA_COLUMN, *boosts_mod.COLUMNS))
              if c in known]
    # 不按「是否巡查」筛，一次读回整张表，在这里分成两份：在管的行照旧统计；
    # 没勾的行只挑「最近临时查过、查出了问题」的（summary.adhoc_todos）——
    # 排队刷新不看「是否巡查」，以前那些结果在面板上一个字都看不到。
    # 读表不计费，多读几行只是多几个字节，也省得再发第二次 search。
    #
    # ⚠️ 分法不能用 Row.monitoring：飞书对**没勾**的复选框直接不返回这一格，
    # row_from_record 把「这一格不在」当成「表里没这一列」→ 默认在管。
    # 这里已经确认表里有这一列，所以「这一格不在」就是没勾。
    has_monitoring = f.monitoring in known
    try:
        everything = table.search(wanted, filter_spec=None)
    except Exception as exc:                                    # noqa: BLE001
        return _mark_read_incomplete(blank, f"读记录失败：{exc}", health=health)
    if has_monitoring:
        records = [r for r in everything
                   if feishu.read_bool((r.get("fields") or {}).get(f.monitoring))]
        unmonitored = [r for r in everything
                       if not feishu.read_bool((r.get("fields") or {}).get(f.monitoring))]
    else:
        records, unmonitored = everything, []

    snap = summary.build_snapshot(
        label=label, app_token=table.app_token, table_id=table.table_id,
        records=records, settings=settings, now=now, api_keys=api_keys,
        health=health, feishu_base=feishu_base, show_digest=show_digest,
        scrub=scrub, route=route, label_column=picked, seen_calls=seen_calls,
        # 待办全留着，截断放到出页面那一步——先按「已解决」拿掉再截（summary.for_display）。
        # 「已解决」记录的收拾（Resolutions.reconcile）也要靠这份没截过的全集。
        truncate=False, kept=kept)
    # 没勾「是否巡查」的行是哪几篇：贴链接加「老帖继续查」时要说「这一篇在这儿，但没勾」。
    snap.unmonitored_keys = summary.post_keys_of(unmonitored, settings)
    snap.report_checked_available = f.last_updated in known and f.refresh_status in known
    snap.report_negative_available = f.negative_status in known
    snap.report_tags_available = f.traffic_status in known
    snap.report_pin_available = f.pinned_status in known
    # 策略面板清单②按它分「表里没有这一列（待核实）」和「这一格空着」。
    snap.columns = frozenset(known)
    # 投流记录（策略面板块①②用）：整张表都算，没勾巡查的行也算（和流量看板数帖子一样）。纯函数，
    # 读回来的格子再怪也不该让这张表整个读失败——真出了错只是这一样不知道（None），页面上那半句、那张卡不出。
    try:
        snap.boosts = boosts_mod.build(everything, settings, columns=known, now=now, clean=scrub)
    except Exception:                                           # noqa: BLE001
        snap.boosts = None
    snap.adhoc_todos = summary.adhoc_todos(
        label=label, app_token=table.app_token, table_id=table.table_id,
        records=unmonitored, settings=settings, now=now, feishu_base=feishu_base,
        show_digest=show_digest, scrub=scrub, route=route, label_column=picked,
        max_todos=None)
    # 没勾巡查的行全留一份给流量看板、数据大库（board.py：都算，状态停在最后一次检查）；
    # 日报照旧只要最近 24 小时临时查过的那几行。只解析一遍。
    snap.unmonitored_rows = summary.build_report_rows(
        unmonitored, settings, now=now, adhoc=True, label_column=picked, scrub=scrub,
        recent_only=False)
    snap.report_rows.extend(summary.recent_report_rows(snap.unmonitored_rows, now))
    # 截图读数：字段接口看不出「数据整理」上的 AI 捷径挂没挂，只能看数据——
    # 截图传了、这一格却一直空着，就是捷径没在干活。两列都在才判得了；
    # 缺列的情况体检那边已经在报，这里不重复。
    if readout.SCREENSHOT_COLUMN in known and readout.DATA_COLUMN in known:
        unread = readout.unread_rows(records)
        if unread:
            snap.health = list(snap.health) + [readout.unread_message(unread)]
    if not has_monitoring:
        snap.health = list(snap.health) + [
            f"表里没有「{f.monitoring}」列，面板无法只统计在管的行，"
            f"下面的数字包含了本该被排除的行"]
    if not picked:
        # 「哪一条」空掉一整栏，运营就只能一条条点开链接看——正是这个面板
        # 要消灭的动作。所以要在项目卡上说清楚差什么、怎么补。
        tried = "」「".join(summary.LABEL_CANDIDATES)
        snap.health = list(snap.health) + ([
            f"面板设的内容列叫「{label_column}」，这张表没有这一列，"
            f"「哪一条」那一栏只能退回用「{f.link}」的残余文字。列名可能写错了，截图发 owner。"
        ] if label_column else [
            f"这张表里没有笔记内容列（试过「{tried}」），「哪一条」那一栏"
            f"只能退回用「{f.link}」抠掉链接之后剩的文字。"
            f"把内容列改名成其中之一，或者截图发 owner。"])
    if f.last_updated not in known:
        snap.estimate_blocked = (
            f"表里没有「{f.last_updated}」列，判不了哪些行到期——"
            "「到期待刷」和「预计花费」这两个数**算不出来**（不是 0）。"
            "把这一列建出来之后全表都会判到期，先看清有多少行")
    if not records:
        # 飞书在「应用被移出协作者」时是**静默返回 0 行**，不报错。
        # 不单独点名的话，这张表会渲染成一张所有数字都是 0 的健康卡片——
        # 和「这个项目结案了、行都取消巡查了」长得一模一样，
        # 而前者意味着这张表已经完全没在被巡查，没人会发现。
        snap.health = list(snap.health) + [
            f"读到 0 行在管的记录。要么这个项目确实全部取消了「{f.monitoring}」，"
            "要么应用被移出了这张表的协作者——飞书对后者是静默返回空结果、"
            "不报错的。去表格右上角「…」→「添加文档应用」确认一下。"]
    return snap


# ---------- 缓存 ----------

class Cache:
    """TTL 缓存 + 后台单线程刷新，**没人看的时候停下来**。

    **不能改成「每次有人开页面就去拉一遍」**：五个人同时刷新页面就是五倍
    飞书请求，而这一趟要把每张表整表读回来。后台一个线程按 TTL 刷，
    所有人看同一份快照，页面秒开。

    但以前这个线程是 7×24 小时不停的：没人打开面板的深夜，也每 60 秒把所有表
    整表读一遍（一张表一天 1440 次），和 cron 抢同一个飞书应用的限频额度，
    读回来的东西谁都没看。

    现在：**有人看**的判据是「来了一个人发的请求」——打开、刷新页面或点按钮。
    页面开着时前端会定时轮询（工作台概览每 15 秒、日报每 60 秒），这些请求带
    `X-Panel-Poll: 1`，只拿现成的快照，不算「有人在看」（见 _authed / _cached_view），
    不然开着不动的标签页会让后台整夜整表读。最后一个人发的请求之后 idle_seconds 内照旧每 TTL 刷一次，
    和以前完全一样；过了这段时间就停下。停过之后的第一个请求会**先等一趟
    新的取数再出页面**（和点「重新取数」一样的等待），所以回来的人看到的
    永远不会比 TTL 更旧——取数失败时照旧显示上一份快照和它的时间、外加
    错误原因。面板是只读的、不发告警，cron 也不读这份缓存，停下来不会让
    任何判断出错。idle_seconds=None = 永不停（老行为）。
    """

    def __init__(self, produce: Callable[[], summary.Overview], ttl: float,
                 idle_seconds: Optional[float] = None,
                 clock: Callable[[], float] = time.monotonic):
        self._produce = produce
        self._ttl = ttl
        self._idle = idle_seconds if idle_seconds and idle_seconds > 0 else None
        self._clock = clock
        self._last_seen = clock()
        # 后台线程因为没人看跳过过至少一轮：下一个请求得先等一趟新的。
        self._paused = False
        self._lock = threading.Lock()
        self._done = threading.Condition(self._lock)
        self._value: Optional[summary.Overview] = None
        self._error: str = ""
        self._fetched_at: float = 0.0
        self._refreshing = False
        # 最近一次取数**开始**的时刻（monotonic）。判「我之后有没有人刷过」
        # 要看开始时刻而不是完成时刻：一趟在我之前开始、我之后才完成的取数，
        # 读注册表那一步发生在我之前，我刚写进去的停用它看不见。
        self._started_at: float = -1.0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def snapshot(self) -> tuple[Optional[summary.Overview], str, float]:
        with self._lock:
            return self._value, self._error, self._fetched_at

    def touch(self) -> None:
        """有人来了（任何一个登录后的请求）。"""
        with self._lock:
            self._last_seen = self._clock()

    def view(self) -> tuple[Optional[summary.Overview], str, float]:
        """给页面用的快照：记一次「有人在看」；停过的话先等一趟新的再给。

        停过之后同时进来好几个请求（两个人同时打开）：有人正在取就**等它**——
        停着的时候后台不取，正在跑的那一趟一定是停过之后才开始的，就是新的；
        没人在取才自己去取。「停过」的标记要等那一趟**取完**才清（见 refresh），
        否则第二个请求会在第一个还没取完时拿走停之前的旧快照。
        """
        with self._done:
            self._last_seen = self._clock()
            while self._paused and self._refreshing:
                self._done.wait()
            resume = self._paused
        if resume:
            self.refresh()
        return self.snapshot()

    def _someone_watching(self) -> bool:
        if self._idle is None:
            return True
        with self._lock:
            return self._clock() - self._last_seen < self._idle

    def refresh(self) -> None:
        """跑一次取数。**返回时保证有一趟在本次调用之后开始的取数已经完成。**

        同一时刻仍只允许一个在跑——并发刷新只是把飞书请求翻倍。但「有人在跑
        就直接返回」是不够的：停用一张表之后接着调 refresh()，撞上后台那趟
        正在跑的（它读注册表时那张表还是启用的）就会空手而归，页面重载后
        那张表照样在——看着就像停用没生效。所以改成：有人在跑就**等它跑完**，
        然后看在我之后有没有人已经开始过一趟；没有才自己跑。五个人同时点
        「重新取数」仍然只会跑一到两趟，不会五趟。
        """
        asked = time.monotonic()
        with self._done:
            while self._refreshing:
                self._done.wait()
            if self._started_at >= asked:
                return
            self._refreshing = True
            self._started_at = time.monotonic()
        try:
            value = self._produce()
            with self._lock:
                if self._value is not None and isinstance(value, summary.Overview):
                    value = summary.retain_complete_snapshots(
                        value, self._value, previous_at=self._fetched_at
                    )
                self._value, self._error, self._fetched_at = value, "", time.time()
        except Exception as exc:                                # noqa: BLE001
            # 取数失败保留上一份快照：一次网络抖动不该让整个面板变空白。
            with self._lock:
                self._error = f"{type(exc).__name__}: {exc}"
        finally:
            with self._done:
                self._refreshing = False
                # 这一趟取完了，就是「停过之后的新一趟」：清掉停过的标记，紧接着
                # 的 view() 不再取第二遍（点「重新取数」= 先 refresh 再出页面）。
                self._paused = False
                self._done.notify_all()

    def start(self) -> None:
        def loop():
            while not self._stop.is_set():
                if self._someone_watching():
                    self.refresh()
                else:
                    with self._lock:
                        self._paused = True
                self._stop.wait(self._ttl)
        self._thread = threading.Thread(target=loop, name="panel-cache", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


class _SlowFeed:
    """取一次要好几秒的那几块（Railway 日志、两家余额）共用的缓存。

    以前这几块是「过期了就在请求里当场去取」：TTL 60 秒，而面板常常隔几分钟
    才有人开一次，于是几乎每次打开页面都要先等 Railway（每个服务各查一次，
    20 秒超时、最多试三次）和两家余额接口（各 15 秒超时、试两次）全跑完，
    上游一慢整页就超时。

    现在：过期了在**后台**重取，页面最多等 STALE_WAIT 秒——取完了给新的，
    没取完先给上一份（和它当时的错误），下一次打开就是新的了。一份都还
    没有的时候最多等 FIRST_WAIT 秒，再没有就说「正在读取」。同一时刻只有
    一趟在取：几个人同时开页面也只打一次上游。force=True（点「重新取数」）
    照旧等到取完。页面先对每一块调 prime()，几块一起取，等的时间不叠加。
    """

    STALE_WAIT = 0.3
    FIRST_WAIT = 1.5

    def __init__(self, ttl: float):
        self._ttl = ttl
        self._lock = threading.Lock()
        self._done = threading.Condition(self._lock)
        self._items: list = []
        self._error = ""
        self._fetched_at = 0.0
        # 这一轮有没有结果可以端出去（有数据、零条、或者一个错误都算）。
        # **不能用 `self._items or self._error` 代替**：
        # 一次成功但零条的拉取会让两个都为假，于是 TTL 内每次开页面都重打
        # 上游——而新服务、或 RUN_LOG_JSON 还没产出的时候正好就是这个
        # 状态，缓存在最该生效的空态下失效。
        self._loaded = False
        self._running = False
        # 已经取完了几趟。等的人认「我来之后又取完了一趟」，不认时间。
        self._finished = 0

    def _fetch_now(self) -> list:
        raise NotImplementedError

    def _describe(self, exc: Exception) -> str:
        return f"{type(exc).__name__}: {exc}"

    def _loading_hint(self) -> str:
        return panel_view.Loading("正在读取，几秒后刷新页面再看")

    def _run(self) -> None:
        try:
            items, error = list(self._fetch_now()), ""
        except Exception as exc:                                # noqa: BLE001
            # 保留上一批：少一次刷新不该让页面上那一块变空白。
            items, error = None, self._describe(exc)
        with self._done:
            if items is not None:
                self._items = items
            self._error = error
            self._fetched_at = time.time()
            self._loaded = True
            self._running = False
            self._finished += 1
            self._done.notify_all()

    def _start_locked(self) -> None:
        if not self._running:
            self._running = True
            try:
                threading.Thread(target=self._run, daemon=True,
                                 name=f"panel-{type(self).__name__}").start()
            except RuntimeError:
                # 起不了线程（极少见）：别让 _running 卡在 True，下次再试。
                self._running = False
                raise

    def prime(self) -> None:
        """没有、或者已经过期，就在后台开始取，不等。

        启动时调一次，第一个打开面板的人就不用等；出页面前对每一块各调一次，
        几块一起取，而不是取完日志再开始取余额。
        """
        with self._done:
            if not self._loaded or (time.time() - self._fetched_at) >= self._ttl:
                self._start_locked()

    def peek(self) -> tuple[list, str]:
        """手上那一份，过期了也不去取。页面定时轮询用：开着不动的标签页不该隔一分钟去打一次上游。"""
        with self._lock:
            return list(self._items), self._error

    def _get(self, force: bool) -> tuple[list, str]:
        with self._done:
            fresh = self._loaded and (time.time() - self._fetched_at) < self._ttl
            if fresh and not force:
                return list(self._items), self._error
            target = self._finished + 1
            self._start_locked()
            budget = (None if force else
                      self.STALE_WAIT if self._loaded else self.FIRST_WAIT)
            deadline = None if budget is None else time.monotonic() + budget
            while self._finished < target:
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    break
                self._done.wait(remaining)
            if not self._loaded:
                return [], self._loading_hint()
            return list(self._items), self._error


class LogFeed(_SlowFeed):
    """Railway 日志的缓存。

    和聚合缓存分开是有意的：飞书那趟慢、Railway 这趟快，失败模式也不一样
    （飞书挂了整个面板没数据，Railway 挂了只是日志那一块看不了）。
    合成一个的话，Railway 一个 401 就能让整个面板变空白。
    """

    def __init__(self, config: PanelConfig, ttl: float,
                 fetch: Optional[Callable[..., list]] = None):
        super().__init__(ttl)
        self._config = config
        self._fetch = fetch or railway.fetch_logs

    @property
    def enabled(self) -> bool:
        return self._config.railway.enabled

    def _missing_hint(self) -> str:
        gaps = self._config.railway.missing()
        # 只进悬停提示（页面上那一栏见 panel_view._runs_section）。悬停提示也是页面字，不写设置名，只说差几样
        # （12-13 夜）；差的是哪几个，服务启动时日志里「Railway 日志：未接入（差 …）」那一行写着，对照 docs/面板.md「运行历史」那一节配。
        return f"运行记录还没接上（面板还差 {len(gaps)} 样设置），截图发 owner。"

    def _fetch_now(self) -> list:
        return self._fetch(self._config.railway, secrets=self._config.secrets)

    def _describe(self, exc: Exception) -> str:
        if isinstance(exc, railway.RailwayError):
            return str(exc)
        return super()._describe(exc)

    def _loading_hint(self) -> str:
        return panel_view.Loading("正在读运行记录，几秒后刷新页面再看")

    def get(self, *, force: bool = False) -> tuple[list, str]:
        if not self.enabled:
            return [], self._missing_hint()
        return self._get(force)


class TableLogFeed(LogFeed):
    """只拉表级汇总（`@event:table`）的那一份，给「连着几轮全部刷新失败」往前数用。

    LogFeed 拉的是最近 500 行原始日志：一轮哪怕一行都没刷也要打几十行（每张表「读表…没有需要
    刷新的行」），500 行只够一个来小时。故障一长，提示里的「自几点起」就只能说到一小时前，
    监控员会以为表里的数只旧了一小时。表级汇总只有处理过行的表才发，同样 500 条能往前看好多个
    小时。TTL 比原始日志长（最近这一段原始日志里已经有，深处的不急），多打的 Railway 请求很少。
    """

    def _fetch_now(self) -> list:
        return self._fetch(self._config.railway, filter_expr="@event:table",
                           secrets=self._config.secrets)


class BalanceFeed(_SlowFeed):
    """两家通道余额的缓存。**只打官方标明零费用的端点**（见 balance.py）。

    单独一个缓存，和聚合缓存、日志缓存都分开。三者的失败模式互不相干：
    余额接口 401 不该让整个面板空白，也不该让日志那一块跟着消失。

    TTL 跟着面板的聚合缓存走。TikHub 那个端点限速 1/second，60 秒一次
    余量三个数量级；后台一趟一趟地取（见 _SlowFeed），不是「谁开页面就打
    一次」——否则五个人同时刷新页面就是五倍上游请求。
    """

    def __init__(self, config: PanelConfig, ttl: float, read=None):
        super().__init__(ttl)
        self._config = config
        self._read = read or balance_mod.read_all

    @property
    def enabled(self) -> bool:
        return bool(self._config.show_balance and self._config.api_keys)

    def why_disabled(self) -> str:
        if not self._config.show_balance:
            return "余额这一块在后台关掉了；要看，截图发 owner"
        return ("面板还没配取数通道的钥匙，读不到余额。看余额不花钱，截图发 owner")

    def _fetch_now(self) -> list:
        return self._read(
            self._config.api_keys,
            tikhub_base=self._config.tikhub_base,
            socialdatax_base=self._config.socialdatax_base,
            usd_to_cny=self._config.usd_to_cny)

    def _describe(self, exc: Exception) -> str:
        # 整块取数炸了和「某一家读不到」是两回事——后者由 Balance.error
        # 逐家表达，不会走到这里。
        #
        # 过一遍脱敏：这句话会渲染到页面上，而异常文本的内容不由我们决定
        # （第三方库可能把请求头、URL 原样塞进去）。这里的 Key 本来就在
        # 配置里，多脱一次的代价只是几次字符串替换。
        return railway.redact(super()._describe(exc), self._config.secrets)

    def _loading_hint(self) -> str:
        return panel_view.Loading("正在读取两家余额，几秒后刷新页面再看")

    def get(self, *, force: bool = False) -> tuple[list, str]:
        if not self.enabled:
            return [], self.why_disabled()
        return self._get(force)


@dataclass
class Runway:
    """按最近的实际花速，余额还够跑多久。**不发任何请求**——
    花速来自 Railway 日志里已有的 run 历史，余额来自 BalanceFeed。

    这是运营真正想知道的那个数：「还能跑多久」比「还剩多少钱」有用，
    因为后者要人自己心算，而心算的前提是知道每天花多少——那正是没人知道的。
    """

    days: Optional[float] = None
    yuan_per_day: float = 0.0
    yuan_left: float = 0.0
    # 算这个花速用了几轮、覆盖多长时间。样本太少的时候这个数会很飘，
    # 页面上要把依据一起显示出来，别让人把它当成一个准数。
    runs_used: int = 0
    hours_covered: float = 0.0
    # 有通道读不到余额时，`yuan_left` 是**下界**，days 也就是下界。
    partial: bool = False
    # TikHub 的余额算进来了。那个账户还被外部语料抓取共用，花速里没有
    # 那部分，days 会偏多——页面要说一句（见 panel_view._runway_box）。
    includes_tikhub: bool = False
    reason: str = ""

    @property
    def known(self) -> bool:
        return self.days is not None


# 花速至少要这么多轮、这么长时间才算得准。低于它就只报「样本不够」——
# 一轮恰好赶上批量勾排队刷新，算出来的日花速能比真实高一个数量级，
# 据此说「只够跑 2 天」会让人白白去充一笔钱。
MIN_RUNWAY_RUNS = 3
MIN_RUNWAY_HOURS = 2.0


def runway_from_runs(balances: list, runs: list) -> Runway:
    """余额 + run 历史 → 还够跑几天。"""
    usable = [b for b in (balances or []) if getattr(b, "ok", False)]
    if not usable:
        return Runway(reason="两家余额都读不到")
    yuan_left = sum(b.yuan or 0.0 for b in usable)
    partial = len(usable) < len(balances or [])

    # `is not None`，**不是真值判断**：一个 started_at == 0 的轮子会被真值
    # 判断悄悄丢掉，于是花速按少一轮算、还够跑多久跟着偏。同一类坑在这个
    # 仓库里已经踩过一次（`now or time.time()` 把 epoch 0 当成没传）。
    finished = [r for r in (runs or [])
                if r.started_at is not None and r.ended_at is not None
                and r.cost_yuan is not None and r.cost_yuan >= 0]
    if len(finished) < MIN_RUNWAY_RUNS:
        return Runway(yuan_left=yuan_left, partial=partial,
                      runs_used=len(finished),
                      reason=f"只有 {len(finished)} 轮记录，"
                             f"至少要 {MIN_RUNWAY_RUNS} 轮才算得准")
    first = min(r.started_at for r in finished)
    last = max(r.ended_at for r in finished)
    hours = (last - first) / 3600.0
    if hours < MIN_RUNWAY_HOURS:
        return Runway(yuan_left=yuan_left, partial=partial,
                      runs_used=len(finished), hours_covered=hours,
                      reason=f"这些轮只覆盖了 {hours:.1f} 小时，"
                             f"不足 {MIN_RUNWAY_HOURS:.0f} 小时，花速还看不准")
    spent = sum(r.cost_yuan for r in finished)
    per_day = spent / hours * 24.0
    if per_day <= 0:
        return Runway(yuan_left=yuan_left, partial=partial,
                      runs_used=len(finished), hours_covered=hours,
                      reason="最近这些轮一分钱没花，算不出花速（也就不用担心）")
    return Runway(days=yuan_left / per_day, yuan_per_day=per_day,
                  yuan_left=yuan_left, runs_used=len(finished),
                  hours_covered=hours, partial=partial,
                  includes_tikhub=any(getattr(b, "channel", "") == balance_mod.TIKHUB
                                      for b in usable))


# 面板对**业务表数据**唯一允许写的列。只有一个元素，而且不会变长。
#
# 为什么是白名单而不是黑名单：黑名单要穷举「不许写什么」，漏一个就是默许。
# 白名单漏一个只是少个功能。这一列是运营本来就会手动勾的东西，
# 面板勾它和人勾它走的是同一条路（cron 五分钟内接手）。
#
# 永不写的两类，都在这个白名单之外：
# * 机器的**结论列**（流量状态/巡查状态/诊断信息/最近检查时间/评论数……）
#   —— 写它们等于伪造监控结果，面板没量过任何东西
# * 运营的**输入列**（评论关键词/负面词/发布时间/反馈链接）
#   —— 那些是人的判断，面板只显示不代填
BUSINESS_WRITE_WHITELIST = ("排队刷新",)


@dataclass
class QueueResult:
    queued: int = 0
    skipped_archived: int = 0
    failures: list = field(default_factory=list)
    # **真的勾上了**的那些行。前端只给这些行标「排队中」——逐行失败的、
    # 整表写炸的都不在里面，否则标记会说「cron 会来刷」而 cron 根本没收到。
    record_ids: list = field(default_factory=list)


class Queueing:
    """把业务表里的「排队刷新」勾上。**面板对业务表数据唯一的写路径。**

    面板自己一个付费请求都不发——勾上之后由 cron 那个服务在五分钟内接手，
    和运营手工勾完全是同一条路，同样受 MAX_RECORDS_PER_RUN 这些硬预算约束。
    """

    def __init__(self, config: PanelConfig, settings: Settings,
                 log: Callable[[str], None] = print):
        self.config = config
        self.settings = settings
        self.log = log

    def queue(self, app_token: str, table_id: str,
              record_ids: list[str]) -> QueueResult:
        column = self.settings.fields.queued
        if column not in BUSINESS_WRITE_WHITELIST:
            # 到不了这里——除非有人改了 config 里的列名却忘了改白名单。
            # 那一天这条断言会挡住一次「面板开始写一列它不该写的东西」。
            raise RuntimeError(
                f"「{column}」不在面板的业务表写白名单里，拒绝写入")
        result = QueueResult()
        if not record_ids:
            return result
        table = feishu.Bitable(app_id=self.config.app_id,
                               app_secret=self.config.app_secret,
                               app_token=app_token, table_id=table_id)
        meta = table.fields_meta()
        if not meta:
            raise feishu.FeishuError(-1, provision.NOT_A_COLLABORATOR)
        info = meta.get(column)
        if info is None:
            raise feishu.FeishuError(
                -1, f"表里没有「{column}」列，勾不了——先在面板上把它建出来")
        if not feishu.value_fits(info.get("type"), True):
            raise feishu.FeishuError(
                -1, f"「{column}」不是复选框（现在是类型 {info.get('type')}），"
                    "勾上去会写失败")

        errors: list = []
        written = table.batch_update(
            [{"record_id": rid, "fields": {column: True}} for rid in record_ids],
            errors=errors)
        result.queued = written
        result.failures = [f"{rid}：{exc.msg}" for rid, exc in errors]
        failed = {rid for rid, _ in errors}
        result.record_ids = [rid for rid in record_ids if rid not in failed]
        self.log(f"☑ 勾「{column}」{written} 行 @ {app_token[-6:]}/{table_id}"
                 f"（cron 五分钟内接手）")
        return result


# 面板还没接上飞书（少配了飞书应用）时页面上那一句。团队里没有技术，整套系统只有 owner 一个人维护（12-13 夜）。
NOT_LINKED = "面板还没接上飞书，截图发 owner。"


class Projects:
    """注册表的读写。面板对**注册表**的全部写路径都在这里。

    和业务表的写路径（P4 的「排队刷新」）刻意分开：注册表是这套东西自己的
    配置存储，改它不会碰运营的任何数据；业务表是运营的资产，那边的白名单
    只有一列。两者混在一起会让「面板到底能写什么」说不清。
    """

    def __init__(self, config: PanelConfig, settings: Settings,
                 log: Callable[[str], None] = print):
        self.config = config
        self.settings = settings
        self.log = log
        self._store_lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.config.registry_target and self.config.app_id)

    def why_disabled(self) -> str:
        if not self.config.app_id:
            return NOT_LINKED
        # owner 照 docs/面板.md「注册表」那一节配（init-registry），页面上不写命令和设置名。
        return "加表、删表、存面板设置，要先有一张存清单的飞书表，现在还没有。截图发 owner。"

    def _bitable(self, app_token: str, table_id: str) -> feishu.Bitable:
        return feishu.Bitable(app_id=self.config.app_id,
                              app_secret=self.config.app_secret,
                              app_token=app_token, table_id=table_id)

    def _registry(self) -> feishu.Bitable:
        from . import tablespec
        target = tablespec.parse_target(self.config.registry_target,
                                        default_label="registry")
        return self._bitable(target.app_token, target.table_id)

    def list(self) -> list:
        return registry.read(self._registry())

    def check(self, label: str, target: str):
        """体检一个候选表。**不花钱，也不写任何东西。**"""
        from . import tablespec
        parsed = tablespec.parse_target(target, default_label=label)
        # **停用的行也要参与查重。** `usable` 里含 `enabled`，拿它过滤的话，
        # 把一张表停用之后再体检它会报「配置齐了，可以直接入册」，
        # 于是同一张表在清单里出现两行——两行都启用之后，一轮里这张表
        # 会被刷两遍，等于付两次钱。这里只要求「解析出了 table_id」。
        known = [(e.label, e.app_token, e.table_id)
                 for e in self.list() if e.table_id]
        # 「缺 N 列」按存的默认列顺序列，和「补齐缺的列」建的先后一样（见 build）。
        # 读不到、存坏了不挡体检：按标准顺序列，结果里说一句。
        order, notes = self.column_order()
        result = provision.check(
            self._bitable(parsed.app_token, parsed.table_id), self.settings,
            label=label or parsed.label, target=target, known_tables=known,
            allow_select_rename=self.config.allow_option_patch,
            protected=(self.config.label_column,), order=order)
        if result.buildable:
            result.order_notes = notes + list(order.notes)
        return result

    def build(self, app_token: str, table_id: str, decisions: Optional[dict] = None,
              placed=()):
        """把缺的列建出来（巡查列、截图读数、投流维护、标准业务列、投流和封面文案、下次检查时间）。
        只追加，绝不改已有列的类型。表里有叫法相近的列，没在 `decisions` 里选过就
        不动它、交回去问人；选了「改名」才改名（见 provision.build_missing）。

        缺的列按面板上存的默认列顺序一列一列建（没存过就是标准顺序，见 column_order）。
        飞书补列只能加在表尾：结果的 `placement` 逐列说在飞书里拖到哪一列后面
        （`placed` 是页面带回来的、同一轮前几次建的列，一起重新算）；
        有要拖的列的话，`order_notes` 说按什么顺序建的、存的顺序有没有读到。"""
        table = self._bitable(app_token, table_id)
        meta = table.fields_meta()
        if not meta:
            raise feishu.FeishuError(-1, provision.NOT_A_COLLABORATOR)
        order, notes = self.column_order()
        result = provision.build_missing(
            table, provision.plan(self._settings_for_table(table_id), meta, order=order),
            meta=meta, decisions=decisions,
            allow_option_patch=self.config.allow_option_patch,
            protected=(self.config.label_column,), order=order, placed=placed,
            log=self.log)
        if result.created or result.placement:
            result.order_notes = notes + list(order.notes)
        if isinstance(result.created, list) and result.created:
            # 品牌对外视图：新列飞书默认是显示着的，马上藏起来（见 brand_views）。
            # 从不抛；藏不成的进「没成的」，列照样算建好了。
            done, problems = brand_views.hide_new_columns(table, result.created, log=self.log)
            result.brand_hidden = done
            result.failures.extend(problems)
        return result

    def _settings_for_table(self, table_id: str) -> Settings:
        """这张表自己的 Settings（全局 + 登记表里它那一行）。「补齐缺的列」要建哪些
        取决于这张表的开关（「搜索检查」开了才建「搜索关键词」，见
        schema.search_columns）。登记表读不到、表不在登记表里：用全局那份，
        也就是开关全关——宁可少建一列，不能因为读不到就建到不该建的表上。"""
        try:
            entry = next((e for e in self.list() if e.table_id == table_id), None)
        except Exception:                                       # noqa: BLE001
            entry = None
        if entry is None:
            return self.settings
        return registry.apply_overrides(self.settings, entry)

    def add(self, label: str, target: str, note: str, client_token: str) -> str:
        from . import tablespec
        parsed = tablespec.parse_target(target, default_label=label)
        self.log(f"📋 入册：{label or parsed.label} → "
                 f"{parsed.app_token[-6:]}/{parsed.table_id}")
        return registry.add(self._registry(), label=label or parsed.label,
                            target=target, note=note, client_token=client_token)

    # ---------- 新建表给谁开权限 ----------
    #
    # 两种权限两个来源，刻意不一样：
    # * **可管理（人）只来自环境变量**（FEISHU_TABLE_MANAGERS，部署方在后台定）。
    #   面板口令是运营共用的，要是面板上能随手把一个人加成所有新表的管理员，
    #   那就等于谁拿到面板口令谁就能给自己开全部表的管理权。面板上只显示。
    # * **可编辑（群）在面板上选**，存在注册表 base 里的「面板设置」表
    #   （见 panel_settings）。给哪个运营群开编辑权限本来就是运营自己的事，
    #   而且编辑权限的上限是「改数据」，不是「改权限」。环境变量里配的群也认，合并。

    def _workspace(self) -> feishu.Workspace:
        return feishu.Workspace(app_id=self.config.app_id,
                                app_secret=self.config.app_secret)

    def _store(self) -> panel_settings.SettingsStore:
        store = getattr(self, "_settings_store", None)
        if store is not None:
            return store
        with self._store_lock:
            store = getattr(self, "_settings_store", None)
            if store is None:
                target = tablespec.parse_target(self.config.registry_target,
                                                default_label="registry")
                store = panel_settings.SettingsStore(
                    self._workspace(), self._bitable, target.app_token, log=self.log)
                self._settings_store = store
            return store

    def _stored_chats(self) -> list:
        raw = self._store().get_json(panel_settings.KEY_EDITOR_CHATS, [])
        return [c for c in raw if isinstance(c, dict) and c.get("chat_id")]

    def _chat_entries(self) -> list:
        return ([{"chat_id": c, "name": "", "source": "env"}
                 for c in self.config.table_editor_chats]
                + [{"chat_id": c["chat_id"], "name": c.get("name") or "",
                    "source": "panel"} for c in self._stored_chats()])

    def _managers(self) -> list:
        """去重之后的可管理清单。**数数和真正开权限必须用同一份**——
        同一个人在环境变量里写了两遍时，面板说「已配 2 人」而实际只开一个，
        那个数字就是错的（去重在下面 share_plan 里做过一次）。"""
        out: list = []
        for m in self.config.table_managers:
            if m not in out:
                out.append(m)
        return out

    def share_state(self) -> dict:
        """面板「协作者」那一栏要显示的东西。

        **可管理的人只给数量，不给是谁。** 手机号 / 邮箱是个人信息，面板口令又是
        运营共用的——管理员是谁不该从面板上看出来。这个字典是原样送进浏览器的，
        所以这里就不放。群名可以放：群本来就是给运营看的。
        """
        return {"managers_count": len(self._managers()),
                "editor_chats": self._chat_entries(),
                "owner_configured": bool(self.config.table_owner)}

    def share_plan(self) -> provision.SharePlan:
        managers = self._managers()
        chats, labels = [], {}
        for c in self._chat_entries():
            if c["chat_id"] not in chats:
                chats.append(c["chat_id"])
                if c["name"]:
                    labels[c["chat_id"]] = c["name"]
        return provision.SharePlan(managers=tuple(managers), editor_chats=tuple(chats),
                                   owner=self.config.table_owner, labels=labels)

    def list_chats(self) -> list:
        """应用（作为机器人）所在的群。给「选群」用——飞书界面上普通成员
        看不到群的 ID。只读，不花钱。"""
        return self._workspace().list_chats()

    def set_editor_chats(self, chats: list) -> dict:
        """面板上选好的群，整体覆盖存下来。只认 oc_ 开头的 chat_id。"""
        clean = []
        for item in chats:
            if not isinstance(item, dict):
                continue
            chat_id = str(item.get("chat_id") or "").strip()
            if provision.member_type(chat_id) != "openchat":
                raise ValueError(f"「{chat_id}」不是群 ID（要 oc_ 开头）")
            if chat_id in [c["chat_id"] for c in clean]:
                continue
            clean.append({"chat_id": chat_id, "name": str(item.get("name") or "").strip()})
        self._store().set_json(panel_settings.KEY_EDITOR_CHATS, clean)
        self.log(f"🔑 新建表的可编辑群 → {'、'.join(c['name'] or c['chat_id'] for c in clean) or '（清空）'}")
        return self.share_state()

    def apply_share(self, app_token: str) -> provision.ShareResult:
        """按当前设置给一张**已经建好的**表补协作者。应用得是这张表的所有者或
        可管理——自己建的表天然是；接管的业务表要看当初给应用的是什么权限。

        **只认注册表里的表。** 面板口令是运营共用的；不查的话，知道任何一个
        应用能管的 base 的 app_token，就能把配好的群（和人）加到那个 base 上去
        ——下拉框只列清单里的表，但服务端不能指望前端。
        """
        if not app_token:
            raise ValueError("要选一张表")
        known = {e.app_token for e in self.list() if e.app_token}
        if app_token not in known:
            raise ValueError("这张表不在监控清单里——只给清单里的表补协作者")
        self.log(f"🔑 给 {app_token[-6:]} 补协作者")
        return provision.share_table(self._workspace(), app_token, self.share_plan(),
                                     log=self.log)

    def create(self, name: str, template: str = "full") -> dict:
        """从零建一张监控表，建完按配置加协作者。一次飞书都不用点。
        列按面板上存的默认顺序建（没存过、读不到、存坏了都按标准顺序，不挡建表）。"""
        order, notes = self.column_order()
        made = provision.create_monitored_table(
            self._workspace(), self.settings, name, template=template,
            share=self.share_plan(), order=order, order_notes=notes, log=self.log)
        source = "存的默认顺序" if made.get("order_source") == "stored" else "标准顺序"
        self.log(f"🧱 新建监控表 {name}（{template}，{made['columns']} 列，{source}）→ "
                 f"{made['app_token'][-6:]}/{made['table_id']}")
        return made

    # ---------- 建表 / 补列的默认列顺序 ----------
    #
    # 存在「面板设置」provision.column_order 那一格（见 panel_settings、provision「列的先后」）。
    # 面板口令是运营共用的，这个顺序也是大家共用的：谁存了，之后所有人新建的表都按它。
    # 读不到、存坏了都**不挡**建表和补列：按标准顺序来，结果里说一句。

    def _read_column_order(self) -> tuple:
        """存的默认列顺序 →（解开的值或 None, 读的时候出的问题, 读没读到）。不抛。"""
        try:
            text = self._store().get_text(panel_settings.KEY_COLUMN_ORDER)
        except Exception as exc:                                # noqa: BLE001
            # 也接住测试里用 __new__ 造的、没有 _store_lock 的 Projects。
            why = f"{type(exc).__name__}: {exc}"[:200]
            return None, [provision.READ_FAIL.format(exc=why)], False
        if text is None or not text.strip():
            return None, [], True
        try:
            return json.loads(text), [], True
        except ValueError:
            return None, [provision.ORDER_BAD_JSON], True

    def column_order(self) -> tuple:
        """这一次建表 / 补列用的列顺序 →（provision.ColumnOrder, 读存档时的问题）。不抛。"""
        try:
            raw, notes, _readable = self._read_column_order()
            stored, problem = provision.stored_order(raw)
            return (provision.effective_order(self.settings, stored),
                    notes + ([problem] if problem else []))
        except Exception as exc:                                # noqa: BLE001
            why = f"{type(exc).__name__}: {exc}"[:200]
            return provision.effective_order(self.settings), [provision.READ_FAIL.format(exc=why)]

    def _column_order_payload(self, raw: Any, notes: list, readable: bool) -> dict:
        stored, problem = provision.stored_order(raw)
        order = provision.effective_order(self.settings, stored)
        previous = raw.get("previous") if isinstance(raw, dict) else None
        return {"columns": provision.order_json(order), "source": order.source,
                # 存的时候要原样带回来（见 provision.save_order）。没存过、不是合法 JSON = null。
                "base": provision.order_at(raw),
                "has_previous": isinstance(previous, dict),
                # 假 = 「面板设置」读不到：页面上别让人存（存了也是 409 或写失败）。
                "readable": readable,
                "notes": list(notes) + ([problem] if problem else []) + list(order.notes),
                "default_view_name": provision.DEFAULT_VIEW_NAME}

    def column_order_state(self) -> dict:
        """GET /api/column-order：现在用的列顺序（70 列，最后 5 列标 tail）和存的时候要带的 base。只读。"""
        raw, notes, readable = self._read_column_order()
        return self._column_order_payload(raw, notes, readable)

    def save_column_order(self, payload: Any, *, now_ms: Optional[int] = None) -> dict:
        """POST /api/column-order：存 / 恢复标准顺序 / 恢复上一份（见 provision.save_order）。

        读-比-写整段在「面板设置」的锁里（update_json）：base 对不上抛 provision.OrderConflict，
        请求不对抛 ValueError，写飞书失败照原样抛。只写「面板设置」那一格，不碰业务表、不花钱。
        请求的形状先在锁外查（provision.check_save_request）：不对就直接 400，不去读「面板设置」、
        也不会因此建出那张表。回的和 GET 一样。"""
        action = provision.check_save_request(payload, self.settings)
        stamp = int(time.time() * 1000) if now_ms is None else now_ms
        found: list = []

        def change(current):
            value, notes = provision.save_order(current, payload, self.settings, stamp)
            found[:] = notes
            return value
        value = self._store().update_json(panel_settings.KEY_COLUMN_ORDER, change, {})
        state = self._column_order_payload(value, found, True)
        first = state["columns"][0]["name"] if state["columns"] else ""
        # 只打来源和第一列，不打整串列名。
        self.log(f"🧱 默认列顺序（{action}）→ "
                 f"{'存的默认顺序' if state['source'] == 'stored' else '标准顺序'}，第一列「{first}」")
        return state

    def preview_thresholds(self, record_id: str, values: dict) -> dict:
        """改阈值之前先算给人看。**不花钱**——用表里已有的评论数就能算。

        这是改阈值唯一的真实副作用：热度档是**棘轮（只升不降）**的，
        改完不回溯。调低门槛的行下一轮会升上去；调高门槛的行**不会降回来**，
        于是表里会短暂并存两套口径打出来的标签。
        """
        entries = {e.record_id: e for e in self.list()}
        entry = entries.get(record_id)
        if entry is None:
            raise registry.RegistryError("登记表里没有这一行")
        old = registry.apply_overrides(self.settings, entry)
        after = registry.Entry(label=entry.label,
                               thresholds={**entry.thresholds, **values})
        override = registry.read_overrides(after, self.settings)
        new = registry.apply_overrides(self.settings, after)

        table = self._bitable(entry.app_token, entry.table_id)
        meta = table.fields_meta()
        if not meta:
            raise feishu.FeishuError(-1, provision.NOT_A_COLLABORATOR)
        f = self.settings.fields
        # 估花费要的列和 cron 选行一样多（到期、帖龄、失效退避、评论数都要看）。
        # 「评论数观测时间」cron 有就读（runner.load_rows）：认在原行重发过的行要它。
        wanted = [c for c in dict.fromkeys(
            (*f.must_read(), f.resolved_id, f.count_observed_at)) if c in meta]
        filter_spec = None
        if f.monitoring in meta:
            filter_spec = {"conjunction": "and", "conditions": [
                {"field_name": f.monitoring, "operator": "is", "value": ["true"]}]}
        records = table.search(wanted, filter_spec=filter_spec)
        shift = summary.preview_tier_shift(records, old, new)
        # 「老帖继续查」名单上的老帖也算进去（cron 真会照最后一档查它们）。读不到就不算，
        # 和没有名单时一样——这里只是估个数，不因此多查或少查。
        try:
            kept: Optional[keep_mod.Book] = keep_mod.parse(self._store().read_one(keep_mod.KEY))
        except Exception:                                       # noqa: BLE001
            kept = None
        before, after = summary.preview_cost(records, old, new,
                                             keys=self.config.api_keys or None, kept=kept)
        return {"describe": shift.describe(), "changed": shift.changed,
                "up": shift.up, "down_blocked": shift.down_blocked,
                "examples": shift.examples, "problems": override.problems,
                "effective": override.values,
                "cost": {"days": after.days, "before": _forecast_json(before),
                         "after": _forecast_json(after),
                         "describe": summary.describe_forecast(before, after)}}

    def set_thresholds(self, record_id: str, values: dict) -> dict:
        """写参数；刷新频率、归档天数变了的话，把这张表「下次检查时间」那一列的
        公式也按这张表自己的参数换掉——不然表里显示的下次检查时间和机器真正
        用的对不上。换公式不丢数据（公式列不存人填的东西），换不了就说一声。"""
        shown = "、".join(f"{k}={v}" for k, v in sorted(values.items()))
        self.log(f"⚙ 改参数 {record_id}：{shown or '（清空，回到全局默认）'}")
        made = registry.set_thresholds(self._registry(), record_id, values)
        result = {"created_columns": made, "formula": ""}
        if not any(c in values for c in (*registry.INTERVAL_COLUMNS, registry.COL_ARCHIVE_DAYS)):
            return result
        entry = next((e for e in self.list() if e.record_id == record_id), None)
        if entry is None or not entry.table_id:
            return result
        # 公式按**这次写进去的值**算，不靠刚写完立刻读回来：读回来要是还是旧值，
        # 算出来的就是旧公式，结果会是一句「公式本来就对」，表里一个字都没变。
        # None = 这一格清空、回到全局默认。
        merged = {**entry.thresholds, **values}
        entry = dataclasses.replace(
            entry, thresholds={k: v for k, v in merged.items() if v is not None})
        per_table = registry.apply_overrides(self.settings, entry)
        running = per_table.refresh.describe()
        result["refresh"] = running
        column = provision.NEXT_CHECK_COLUMN
        try:
            table = self._bitable(entry.app_token, entry.table_id)
            plan = provision.next_check_plan(per_table, table.fields_meta() or {})
            column = plan.column
            if plan.action == "update":
                table.set_formula(column, plan.wanted, result_type=feishu.DATE_RESULT)
                result["formula"] = (f"「{column}」的公式已按新频率换好，"
                                     f"表里的下次时间会按「{running}」重算")
            elif plan.action == "up_to_date":
                result["formula"] = f"「{column}」的公式本来就是「{running}」"
            else:
                result["formula"] = (f"「{column}」没换（{plan.reason or plan.action}），"
                                     "表里那一列显示的时间可能和新频率对不上")
        except Exception as exc:  # noqa: BLE001
            result["formula"] = (f"「{column}」的公式没换成（{exc}），"
                                 "参数已经生效，只是表里那一列显示的时间还是旧的")
        return result

    def set_blue_word_excludes(self, record_id: str, text: str) -> dict:
        """改这张表的「蓝词排除词」（竞品名等不往「蓝词字段」里记的词）。

        只写登记表那一格，cron 下一轮读注册表时就用上（registry.apply_overrides）。
        **格子里已经记下的竞品词不会因此被删**——那要跑 tools/purge_blue_word_excludes.py。
        """
        words = registry.parse_blue_word_excludes(text)
        self.log(f"⚙ 改蓝词排除词 {record_id}：{'、'.join(words) or '（清空）'}")
        made = registry.set_blue_word_excludes(self._registry(), record_id, words)
        return {"words": words, "created_columns": made}

    def set_search_check(self, record_id: str, on: bool) -> dict:
        """改这张表的「搜索检查」开关（搜索可见试跑、每天的日检读不读它）。

        只写登记表那一格；老的登记表没有这一列就先建上。勾上本身不发请求，但会花钱：
        owner 设了每月上限（search_daily.ENV）的话，每天 11:00 以后巡查收尾时会按这张表的
        「搜索关键词」查一遍（search_daily.py，算在每月上限里）；没设就只有人在「搜索可见试跑」
        那一栏亲手点了才发。
        """
        self.log(f"⚙ 改搜索检查 {record_id}：{'开' if on else '关'}")
        made = registry.set_search_check(self._registry(), record_id, on)
        return {"on": bool(on), "created_columns": made}

    def trial_tables(self) -> list:
        """搜索可见试跑读哪几张表：登记表里开了「搜索检查」、正在巡查的那些。
        → [(项目名, 飞书表)]。和命令行同一个口径（cli._search_trial_tables）。"""
        out = []
        for e in self.list():
            if e.usable and e.search_check:
                table = self._bitable(e.app_token, e.table_id)
                table.route = e.route         # 拼「搜到的帖子」那一行的飞书链接要用
                out.append((e.label, table))
        return out

    def trial_store(self) -> "trial_mod.TrialStore":
        """试跑的账本、租约存在哪：登记表 base 里的「面板设置」表（见 trial.py）。"""
        return trial_mod.TrialStore(self._store(), log=self.log)

    def set_enabled(self, record_id: str, enabled: bool) -> None:
        self.log(f"📋 {'启用' if enabled else '停用'} 登记表行 {record_id}")
        registry.set_enabled(self._registry(), record_id, enabled)

    def remove(self, record_id: str) -> None:
        """从注册表删一行 = 不再监控。**业务表和它的数据一个字都不动。**"""
        self.log(f"📋 移除登记表行 {record_id}（业务表数据不动）")
        registry.remove(self._registry(), record_id)


# 「已解决」的 table_id / record_id：飞书的 id 只有字母数字和 _-。
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class PeriodCloses:
    """每一期日报结算那一刻（北京时间 16:00）各项目的负面处置数，给工作台指标卡的
    「比上一期」用（2026-11-11）。

    以前没有任何地方存「上一期结算时是几篇」：表里的状态每次检查都被覆盖，「已处理」
    记录也只有现在的样子。所以面板在每期结算后自己记一笔。**不靠有人开着面板**：
    没人看的时候后台不读表（见 Cache），所以另有一个线程每分钟看一眼钟（run），
    过了结算时刻而这一期还没记，就取一趟数、记下来——一天多读一趟表。

    只在结算后 GRACE_SECONDS 内记：面板那会儿停着（部署、宕机）的话，过了这段时间
    再记的就不是「结算时」的数了，这一期宁可没有——页面上没有基准就不显示变化，
    不拿一个晚了几小时的数冒充。

    存在注册表 base「面板设置」的 metrics.closes：`{table_id: {结算时刻毫秒: {at,
    checked, negative, pending, processing, resolved}}}`，留 KEEP_DAYS 天。只有这个
    线程写它；get() 只看内存，出页面的请求从不为它等飞书。

    同一趟读表还记日报正文要的几样（2026-12-07）：已失效、风控中、爆贴、大爆、置顶掉了，
    2026-12-08 起加第六样爆了没置顶，按归档线拆成 no_pin / no_pin_archived 两个键
    （summary.report_flags，键是 summary.FLAG_KEYS），存在另一格 metrics.close_flags：
    `{table_id: {结算时刻毫秒: {at, n: 每个键的行数, new: 比上一次结算新出现的行数或 null,
    ids: 每个键的 record_id}}}`。new = 这一次的名单减去上一次结算（结算时刻减一天）记下的
    名单（daily_report.new_flags）；上一次没记下就是 null，日报写「待核实」。第六样上线之前记的
    结算没有 no_pin 那两个键：读出来是「待核实」，上线后第一次结算的 new 里这两个键也是 null，
    不把当时挂着的全报成新出现。ids 只留最近两次结算，更早的只留 n 和 new，也留 KEEP_DAYS 天。
    记不记和负面数分开判：「流量状态」列在就记，不要求「负面状态」列。两格也分开写、分开
    认：一格写成了、另一格飞书报错，下一分钟（还在宽限内）只补没写成的那一格。
    每张表也分开认（2026-12-17）：这一趟有的表读成了、有的没读成（飞书限流、超时），读成的
    先记下，下一分钟只给还没记的表补记，已记的不重写；所有表都读成了才算这一期记完。某张表
    一直读不到，读满 MAX_PARTIAL_READS 趟就停，那张表这一期没有基准——不在宽限内每分钟
    整表重读。面板重启后不知道上一个进程记全了没有，所以宽限内重启会多读一趟、只补缺的。
    """

    GRACE_SECONDS = 3600
    # 一期里「读成了但还有表没读成」最多再读几趟。整趟读失败（cache 报错）不算在内，照旧宽限内每分钟重试。
    MAX_PARTIAL_READS = 5
    KEEP_DAYS = 35
    DAY_MS = 86_400_000
    # 整份存在「面板设置」的一格里，飞书一格最多 10 万字（panel_settings.CELL_MAX_CHARS），
    # 超了整笔写不进去。留余量；超了从最早的一期丢起（见 tick）。
    MAX_CHARS = 90_000

    def __init__(self, projects: Projects, resolutions: Optional["Resolutions"] = None, *,
                 wall: Callable[[], float] = time.time,
                 log: Callable[[str], None] = print):
        self.projects = projects
        self.resolutions = resolutions
        self._wall = wall
        self.log = log
        self._lock = threading.Lock()
        self._data: Optional[dict] = None
        self._flags: Optional[dict] = None
        self._recorded: Optional[int] = None
        # (结算时刻毫秒, 这一期已经有几趟读成了但还有表没读成)
        self._partial_reads: tuple = (None, 0)

    def load(self) -> dict:
        """把存着的读进内存（只读成一次；读失败照抛，run 记一句、下一分钟再试）。"""
        with self._lock:
            if self._data is not None and self._flags is not None:
                return self._data
        store = self.projects._store()
        raw = store.get_json(panel_settings.KEY_CLOSES, {})
        flags = store.get_json(panel_settings.KEY_CLOSE_FLAGS, {})
        with self._lock:
            if self._data is None:
                self._data = raw if isinstance(raw, dict) else {}
            if self._flags is None:
                self._flags = flags if isinstance(flags, dict) else {}
            return self._data

    def get(self, table_id: str, close_ms: int) -> Optional[dict]:
        """这张表在那一次结算时记下的数；没记过 → None。只看内存。"""
        return self._read(self._data, table_id, close_ms)

    def get_flags(self, table_id: str, close_ms: int) -> Optional[dict]:
        """这张表在那一次结算时记下的各样数（含逐行名单，只在服务端用）；没记过 → None。"""
        return self._read(self._flags, table_id, close_ms)

    def settling(self, close_ms: int, now_ms: int) -> bool:
        """那一次结算的数可能还没记完：存着的还没读进内存（面板刚起来），或者刚结算、还在
        宽限内、这一期还没记好。这时候 get / get_flags 的 None 不等于「没记下」。只看内存。"""
        with self._lock:
            loaded = self._data is not None and self._flags is not None
        return not loaded or (self._recorded != close_ms
                              and 0 <= now_ms - close_ms <= self.GRACE_SECONDS * 1000)

    def _read(self, data: Optional[dict], table_id: str, close_ms: int) -> Optional[dict]:
        with self._lock:
            per_table = (data or {}).get(table_id)
        record = per_table.get(str(close_ms)) if isinstance(per_table, dict) else None
        return copy.deepcopy(record) if isinstance(record, dict) else None

    def tick(self, cache: "Cache") -> bool:
        """到点了就记一笔。返回这一次有没有记。"""
        now_ms = int(self._wall() * 1000)
        from . import daily_report
        close_ms = daily_report.last_close_ms(now_ms)
        data = self.load()
        if self._recorded == close_ms:
            return False
        if now_ms - close_ms > self.GRACE_SECONDS * 1000:
            return False
        # 两格、每张表都分开认：合在一起认的话，一格（一张表）写成了就当整期记过，另一格、
        # 另一张表这一期就永远缺着。这里只拿到已经记了这一期的表，宽限内只补其余的。
        def kept(cell: Optional[dict]) -> set:
            return {table_id for table_id, per in (cell or {}).items()
                    if isinstance(per, dict) and str(close_ms) in per}

        has_closes, has_flags = kept(data), kept(self._flags)
        cache.refresh()
        overview, error, _ = cache.snapshot()
        if overview is None or error:
            return False                        # 这一趟没读成，下一分钟再试（还在宽限内的话）
        resolved = self.resolutions.snapshot() if self.resolutions is not None else {}
        records, flags = {}, {}
        items = summary.snapshot_report(overview, resolved, self.projects.settings,
                                        close_ms - self.DAY_MS, close_ms, now_ms)
        read_all = all(item.get("available") for item in items)
        for item in items:
            states = item.get("post_states") or {}
            record = {"at": now_ms, "checked": item.get("window_checked_posts"),
                      "negative": item.get("negative_posts"),
                      **{k: states.get(k) for k in ("pending", "processing", "resolved")}}
            if item.get("available") and all(
                    isinstance(record[k], int) and not isinstance(record[k], bool)
                    for k in ("negative", "pending", "processing", "resolved")):
                records[item["table_id"]] = record
            ids = item.get("flag_ids")
            if item.get("available") and isinstance(ids, dict) and any(
                    v is not None for v in ids.values()):
                flags[item["table_id"]] = {"at": now_ms, "n": dict(item["flags"]), "ids": ids}
        # 已经记了这一期的表不重写：结算时刻的数以第一次读成的为准。
        records = {k: v for k, v in records.items() if k not in has_closes}
        flags = {k: v for k, v in flags.items() if k not in has_flags}
        gave_up = False
        if not read_all:
            # 这一趟有表没读成（飞书限流时写失败和读失败常常一起来）：读成的照记，没读成的
            # 宽限内下一分钟再试；读满 MAX_PARTIAL_READS 趟还没读成就停，不每分钟整表重读。
            tries = self._partial_reads[1] + 1 if self._partial_reads[0] == close_ms else 1
            self._partial_reads = (close_ms, tries)
            gave_up = tries >= self.MAX_PARTIAL_READS
        if not records and not flags:
            # 记了一格、另一格这一期真没有可记的，才算记完。有表没读成的话，空着不等于没有。
            if gave_up or ((has_closes or has_flags) and read_all):
                self._seal(close_ms, gave_up)
            return False
        if records:
            self._save_closes(records, close_ms)
        if flags:
            self._save_flags(flags, close_ms)
        later = "" if read_all or gave_up else "；还有项目的表没读成，下一分钟再补"
        self.log(f"📌 记下这一期结算时的负面处置数（{len(records)} 个项目）和失效、爆贴、"
                 f"置顶掉了、爆了没置顶的数（{len(flags)} 个项目），工作台「比上一期」、日报正文"
                 f"和策略面板用{later}")
        if read_all or gave_up:
            self._seal(close_ms, gave_up)
        return True

    def _seal(self, close_ms: int, gave_up: bool) -> None:
        self._recorded = close_ms
        if gave_up:
            self.log(f"⚠ 这一期结算时的数读了 {self.MAX_PARTIAL_READS} 趟还有项目的表没读成，"
                     "不再重试：那几个项目这一期没有「比上一期」的基准")

    def _save_closes(self, records: dict, close_ms: int) -> None:
        floor = close_ms - self.KEEP_DAYS * self.DAY_MS

        def change(current):
            merged = {}
            for table_id, per in (current if isinstance(current, dict) else {}).items():
                kept = {k: v for k, v in (per if isinstance(per, dict) else {}).items()
                        if k.isdigit() and int(k) >= floor}
                if kept:
                    merged[table_id] = kept
            for table_id, record in records.items():
                merged.setdefault(table_id, {})[str(close_ms)] = record
            # 项目多了（二十几个 × 35 天）一格装不下。超了就从最早的一期丢起，刚记的
            # 这一期不丢：宁可历史短一点，不能让每天这一笔都写不进去、基准从此断掉。
            while len(json.dumps(merged, ensure_ascii=False)) > self.MAX_CHARS:
                oldest = min(int(k) for per in merged.values() for k in per)
                if oldest >= close_ms:
                    break
                for table_id in list(merged):
                    merged[table_id].pop(str(oldest), None)
                    if not merged[table_id]:
                        del merged[table_id]
            return merged

        value = self.projects._store().update_json(panel_settings.KEY_CLOSES, change, {})
        with self._lock:
            self._data = value

    def _save_flags(self, flags: dict, close_ms: int) -> None:
        """记六样。new 在 change 里按存着的上一次名单算（存着的才是准的），和日报、策略面板
        同一个函数（daily_report.new_flags）。"""
        from . import daily_report
        floor = close_ms - self.KEEP_DAYS * self.DAY_MS
        before = str(close_ms - self.DAY_MS)

        def change(current):
            merged = {}
            for table_id, per in (current if isinstance(current, dict) else {}).items():
                kept = {k: v for k, v in (per if isinstance(per, dict) else {}).items()
                        if k.isdigit() and int(k) >= floor and isinstance(v, dict)}
                if kept:
                    merged[table_id] = kept
            for table_id, record in flags.items():
                previous = (merged.get(table_id) or {}).get(before) or {}
                new = daily_report.new_flags(record["ids"], previous.get("ids"))
                merged.setdefault(table_id, {})[str(close_ms)] = {**record, "new": new}
            # 名单只留最近两次结算（这一次和上一次）：再早的用不上了。
            for per in merged.values():
                for k, v in per.items():
                    if int(k) < int(before):
                        v.pop("ids", None)
            # 超了一格：先从最早的一期丢起；只剩这一期还超，就丢名单最长的那个项目的名单，
            # 它下一期的 new 记 null（日报写待核实）。宁可写待核实，也不报错数。
            while len(json.dumps(merged, ensure_ascii=False)) > self.MAX_CHARS:
                oldest = min(int(k) for per in merged.values() for k in per)
                if oldest < close_ms:
                    for table_id in list(merged):
                        merged[table_id].pop(str(oldest), None)
                        if not merged[table_id]:
                            del merged[table_id]
                    continue
                heavy = [per[str(close_ms)] for per in merged.values()
                         if per.get(str(close_ms), {}).get("ids")]
                if not heavy:
                    break
                max(heavy, key=lambda r: len(json.dumps(r["ids"], ensure_ascii=False)))["ids"] = None
            return merged

        value = self.projects._store().update_json(panel_settings.KEY_CLOSE_FLAGS, change, {})
        with self._lock:
            self._flags = value

    def run(self, cache: "Cache", stop: Optional[threading.Event] = None) -> None:
        """后台线程：每分钟看一眼。任何失败只记一句日志，不能把线程带走。"""
        stop = stop or threading.Event()
        while not stop.is_set():
            try:
                self.tick(cache)
            except Exception as exc:                            # noqa: BLE001
                self.log(f"⚠ 记这一期结算数失败（不影响面板，下一分钟再试）：{exc}")
            stop.wait(60)


class DailyReports:
    """日报免费读取与短缓存；与监控面板读表解耦，不在请求中触发巡检。"""

    def __init__(self, projects: Projects, *, journal=None,
                 wall: Callable[[], float] = time.time):
        self.projects = projects
        self._journal_value = journal
        self._wall = wall
        self._cache: dict = {}
        self._lock = threading.Lock()
        self._read_lock = threading.Lock()
        self._journal_lock = threading.Lock()
        self._version = 0
        self.warning = ""
        self.resolutions = None
        # 每期结算时记下的数（PeriodCloses）。没接 = 页面上不显示「比上一期」。
        self.closes: Optional[PeriodCloses] = None
        # 趋势图读回来的三周扫描事件：(起点, 读的时刻, 事件)。见 trend()。
        self._trend_scans: Optional[tuple] = None
        self._trend_lock = threading.Lock()

    def _journal(self):
        if self._journal_value is not None:
            return self._journal_value
        with self._journal_lock:
            if self._journal_value is None:
                from .daily_report import Journal
                target = tablespec.parse_target(self.projects.config.registry_target,
                                                default_label="registry")
                self._journal_value = Journal(self.projects._workspace(),
                                              self.projects._bitable, target.app_token,
                                              allow_create=False)
            return self._journal_value

    def get(self, overview: Optional[summary.Overview], *, date: str = "",
            table_id: str = "", with_events: bool = False, notes=None):
        """`notes`：「项目要事」Feed 内存里那一份（manual_numbers.Feed.notes_view()；飞轮更新第 8 步，见 `_near_nodes`）。
        不给（None，AI 草稿等别的调用方）= 汇报和以前一字不差。"""
        from . import daily_report
        now = self._wall()
        today = datetime.fromtimestamp(now, daily_report.SHANGHAI).date()
        try:
            day = datetime.strptime(date, "%Y-%m-%d").date() if date else today
        except ValueError as exc:
            raise ValueError("date 请使用 YYYY-MM-DD，表示日报截止日") from exc
        if not today - timedelta(days=90) <= day <= today + timedelta(days=1):
            raise ValueError("可查看最近 90 天及当前周期的日报")
        start_ms, end_ms = daily_report.window_for_date(day)
        if start_ms >= int(now * 1000):
            raise ValueError("这个日报周期还未开始；请在北京时间 16 点后查看下一期")
        if overview is None:
            payload = {"reports": [], "error": "监控数据还未就绪，请稍后再试", "as_of": now}
            # with_events 的调用方（AI 草稿）按元组解包，早退也必须同一个形状，
            # 否则冷启动时打开日报会变成一个「AI 生成失败」的假错误。
            return (payload, []) if with_events else payload
        projects = [p for p in overview.projects if not table_id or p.table_id == table_id]
        if table_id and not projects:
            raise ValueError("项目不在当前监控清单里")
        if self.resolutions is not None:
            self.resolutions.flush_journal(self)
        resolved = self.resolutions.snapshot() if self.resolutions is not None else {}
        snapshots = {item["table_id"]: item for item in summary.snapshot_report(
            overview, resolved, self.projects.settings, start_ms, end_ms, int(now * 1000))}
        journal_error = ""
        # 同一时间窗只读一次留痕；并发浏览器不各扫一遍飞书。
        with self._read_lock:
            with self._lock:
                version = self._version
                cached = self._cache.get(start_ms)
            if cached and cached[0] == version and now - cached[1] < 60:
                events = cached[2]
                events_wall = cached[1]
            else:
                try:
                    events = self._journal().read_window(start_ms, min(end_ms, int(now * 1000)))
                except Exception as exc:                        # noqa: BLE001
                    events = []
                    journal_error = str(exc)
                events_wall = now
                with self._lock:
                    if version == self._version and not journal_error:
                        self._cache[start_ms] = (version, now, events)
                        while len(self._cache) > 8:
                            self._cache.pop(next(iter(self._cache)))
        reports = [daily_report.aggregate(events, start_ms, end_ms, p.table_id, p.label,
                                          as_of_ms=int(events_wall * 1000)) for p in projects]
        for report, project in zip(reports, projects):
            if project.error or project.incomplete:
                reason = project.error or project.incomplete_reason or "读取未完成"
                report["limitations"].append("当前业务表读取失败：" + reason)
            if self.warning:
                report["limitations"].append(self.warning)
                report["window"]["coverage_complete"] = False
        # 失效、爆贴、置顶掉了的基准（PeriodCloses 记的 metrics.close_flags）：当期预览要
        # 本期开始那次结算的名单，已结算的期要本期截止那次结算记下的数。没接就都是 None。
        # *_settling：那一次结算刚过、还在记（或面板刚起来还没读进来），没有不等于没记下。
        now_ms = int(now * 1000)

        def flag_closes(table: str) -> dict:
            if self.closes is None:
                return {"start": None, "end": None}
            return {"start": self.closes.get_flags(table, start_ms),
                    "end": self.closes.get_flags(table, end_ms),
                    "start_settling": self.closes.settling(start_ms, now_ms),
                    "end_settling": self.closes.settling(end_ms, now_ms)}

        recheck = self.projects.settings.safety.breaker_recheck_hours
        reports = [daily_report.present_report(report, snapshots.get(report["table_id"]),
                                               int(now * 1000), journal_error=journal_error,
                                               close_flags=flag_closes(report["table_id"]),
                                               recheck_hours=recheck)
                   for report in reports]
        if self.closes is not None:
            # 「比上一期」的基准：这一期开始那一刻（= 上一期结算时）记下的数。没记过就是 None。
            # latest = 看的是最近这一期：还在进行，或者刚结算完不到一天（16 点到零点之间
            # 默认打开的就是刚结算的那一期，运营正是这会儿来看）。页面上的处置数是此刻的
            # 快照，只有最近这一期才拿它和开始那一刻比；更早的期比了没有意义。
            latest = int(now * 1000) < end_ms + PeriodCloses.DAY_MS
            for shown in reports:
                shown["closes"] = {"start": self.closes.get(shown["table_id"], start_ms),
                                   "latest": latest}
        if self.warning:
            # 加在 present_report **之后**：它会整段重写 text，加在前面就只剩页面上的
            # 限制说明里有，运营复制出去的那段汇报里看不到「可能不完整」。
            for shown in reports:
                if shown.get("text"):
                    shown["text"] = "部分处理状态留痕待同步，本报可能不完整。" + shown["text"]
        if notes is not None and now_ms < end_ms + PeriodCloses.DAY_MS:
            # 「7 天内要到的节点」只加在当前这一期和刚结算的那一期：旧日子的汇报对不上那天的「7 天内」。
            self._near_nodes(reports, overview, notes, today)
        payload = {"reports": reports, "error": self.warning, "as_of": events_wall}
        # 原始留痕只供服务端 AI 证据抽取；普通日报 API 永远不返回它。
        return (payload, events) if with_events else payload

    @staticmethod
    def _near_nodes(reports: list, overview: summary.Overview, notes: Any, today) -> None:
        """「复制汇报」里每个项目正文末尾加一行「7 天内要到的节点：…」（飞轮更新第 8 步，project_notes.near_nodes_line，
        只有日子和事项）。浏览器拼「注意点」是接在所有项目正文后面，这一行自然在注意点前面。
        只在「项目要事」表读好了（state=ready）、没缺列时加；同一个代号只加在第一份有正文的汇报（「全部项目」时
        同一个项目的几张表不重复）。表那一份是 Feed 后台读的，这里不读飞书。出任何错都一行不加，日志只记类名。"""
        if getattr(notes, "state", "") != "ready" or getattr(notes, "missing", ()):
            return
        try:
            closed = list(getattr(overview, "disabled_tables", None) or [])
            found = project_notes.sheet(getattr(notes, "rows", ()) or (), [p.label for p in overview.projects],
                                        today, closed=closed)
            lines, seen = [], set()
            for shown in reports:
                code = period_check.project_code(shown.get("label") or "")
                if not shown.get("text") or not code or code in seen:
                    continue
                seen.add(code)
                line = project_notes.near_nodes_line(found.notes, code, today)
                if line:
                    lines.append((shown, line))
        except Exception as exc:                                # noqa: BLE001
            print(f"⚠ 汇报里「{project_notes.NEAR_LINE}…」那一行没加上（{type(exc).__name__}）", flush=True)
            return
        for shown, line in lines:
            shown["text"] += "\n" + line

    # 趋势图的扫描事件隔多久重读一次。三周的扫描是一次不小的读；图上的「新出现负面」
    # 半小时变不了多少。处理状态不走这份缓存（见下），点了「已处理」马上就在图上。
    TREND_TTL_SECONDS = 1800

    def trend(self, overview: Optional[summary.Overview], *, table_id: str = "") -> dict:
        """工作台趋势图：最近 14 期每期新出现负面、标为已处理各几篇（daily_report.trend）。
        只读留痕、不发付费请求。读失败不抛，带着错误原因回去——图画不出来不该弄坏页面。"""
        from . import daily_report
        if overview is None:
            return {"periods": [], "error": "监控数据还未就绪，请稍后再试"}
        projects = [p for p in overview.projects if not table_id or p.table_id == table_id]
        if table_id and not projects:
            raise ValueError("项目不在当前监控清单里")
        now = self._wall()
        now_ms = int(now * 1000)
        span = daily_report.TREND_PERIODS + daily_report.TREND_LOOKBACK_DAYS
        start = daily_report.last_close_ms(now_ms) + daily_report.DAY_MS - span * daily_report.DAY_MS
        try:
            if self.resolutions is not None:
                self.resolutions.flush_journal(self)
            with self._trend_lock:
                cached = self._trend_scans
                if cached and cached[0] == start and now - cached[1] < self.TREND_TTL_SECONDS:
                    scans = cached[2]
                else:
                    scans = self._journal().read_scans(start, now_ms)
                    self._trend_scans = (start, now, scans)
                history = self._journal().read_history(now_ms)
        except Exception as exc:                                # noqa: BLE001
            return {"periods": [], "error": f"读取留痕失败：{exc}"}
        # warning：点了「已处理」、状态存下了，但留痕没写进去（flush_journal 不抛错，只记在
        # self.warning 里）。那几条还不在留痕里，「标为已处理」会少算——和日报一样说出来。
        return {"periods": daily_report.trend([*scans, *history],
                                              [p.table_id for p in projects], now_ms),
                "error": "", "warning": self.warning, "as_of": now}

    def record_status(self, table_id: str, record_id: str, state: str, *,
                      at_ms: Optional[int] = None) -> None:
        self.record_events([{"type": "status", "at": (int(self._wall() * 1000)
                                                       if at_ms is None else at_ms),
                             "table_id": table_id, "record_id": record_id, "state": state}])

    def record_events(self, events: list[dict]) -> None:
        self._journal().append(events)
        with self._lock:
            self._version += 1
            self._cache.clear()
        self.warning = ""


class Upkeep:
    """「评论维护汇总」（/upkeep，口径见 upkeep.py）的读数。**只读、不花钱、有人打开这一页才读。**

    读三样，都缓存 TTL_SECONDS（结案时一天看几次，不必每次整段重读）：
    * 「巡检留痕」：最近 RETENTION_DAYS 天的扫描（所有项目一次读）+ 全部处理状态和启用记录
      （Journal.read_history 自己攒着）。和日报、趋势图读的是同一张表，读法也一样。
    * 业务表：每张按需 search 一趟，只请求那几列（upkeep.wanted_columns）。监控面板平时那一趟
      不读「笔记状态」「已删除评论留底」，不为这一页去改它。
    * 攒负面记录：「面板设置」里 negatives.<表> 那一格（开了「最新评论」「展开楼中楼」的表才有）。
    一次只有一趟在读（_lock）：两个人同时打开，第二个等第一个读完拿缓存。"""

    TTL_SECONDS = 1800

    def __init__(self, projects: Projects, reports: "DailyReports", *,
                 wall: Callable[[], float] = time.time):
        self.projects = projects
        self.reports = reports
        self._wall = wall
        self._lock = threading.Lock()
        self._events: Optional[tuple] = None                 # (读的时刻, 事件)
        self._facts: dict = {}                               # table_id → (读的时刻, facts, 说明)
        self._ledgers: dict = {}                             # table_id → (读的时刻, rows, 说明)

    def get(self, overview: Optional[summary.Overview], *, table_id: str = "",
            since_ms: Optional[int] = None, until_ms: Optional[int] = None) -> "upkeep_mod.Found":
        from . import upkeep as upkeep_mod
        if overview is None:
            return upkeep_mod.Found(error="监控数据还未就绪，请稍后再试")
        chosen = [p for p in overview.projects if not table_id or p.table_id == table_id]
        if table_id and not chosen:
            raise ValueError("项目不在当前监控清单里")
        with self._lock:
            now = self._wall()
            try:
                events, read_at = self._journal_events(now)
            except Exception as exc:                            # noqa: BLE001
                return upkeep_mod.Found(error=f"读取「巡检留痕」失败：{exc}")
            items = []
            for project in chosen:
                facts, fact_note = self._table_facts(project, now)
                ledger, ledger_note = self._ledger(project, now)
                totals, lines = upkeep_mod.summarize(
                    project.label, project.table_id, events, facts=facts, ledger_rows=ledger,
                    accumulating=project.negatives_accumulate or bool(ledger),
                    since_ms=since_ms, until_ms=until_ms)
                totals.notes[:0] = [n for n in (fact_note, ledger_note) if n]
                items.append((totals, lines))
        warning = self.reports.warning
        return upkeep_mod.Found(items=items, as_of=read_at,
                                warning=("部分处理状态留痕待同步，「已处理」「转交」可能少算。"
                                         if warning else ""))

    def _journal_events(self, now: float) -> tuple[list, float]:
        from . import daily_report
        cached = self._events
        if cached and now - cached[0] < self.TTL_SECONDS:
            return cached[1], cached[0]
        reports = self.reports
        if reports.resolutions is not None:
            # 刚点的「已处理」「转交」先写进留痕（和日报、趋势图一样），不然这一页看不到。
            reports.resolutions.flush_journal(reports)
        now_ms = int(now * 1000)
        journal = reports._journal()
        start = now_ms - (daily_report.RETENTION_DAYS + 1) * daily_report.DAY_MS
        events = [*journal.read_scans(start, now_ms + 1), *journal.read_history(now_ms + 1)]
        self._events = (now, events)
        return events, now

    def _table_facts(self, project, now: float) -> tuple[Optional["upkeep_mod.TableFacts"], str]:
        from . import upkeep as upkeep_mod
        if not project.columns:
            reason = project.error or project.incomplete_reason or "还没读完"
            return None, f"业务表这一趟没读到（{reason}），表里那几样不知道。"
        cached = self._facts.get(project.table_id)
        if cached and now - cached[0] < self.TTL_SECONDS:
            return cached[1], cached[2]
        settings = self.projects.settings
        label_column = self.projects.config.label_column
        try:
            records = self.projects._bitable(project.app_token, project.table_id).search(
                upkeep_mod.wanted_columns(project.columns, settings, label_column), filter_spec=None)
            facts, note = upkeep_mod.table_facts(records, project.columns, settings, label_column), ""
        except Exception as exc:                                # noqa: BLE001
            facts, note = None, f"业务表读不到（{exc}），表里那几样不知道。"
        self._facts[project.table_id] = (now, facts, note)
        return facts, note

    def _ledger(self, project, now: float) -> tuple[Optional[dict], str]:
        cached = self._ledgers.get(project.table_id)
        if cached and now - cached[0] < self.TTL_SECONDS:
            return cached[1], cached[2]
        try:
            raw = self.projects._store().get_json(negatives.store_key(project.table_id), {})
            rows, note = (raw.get("rows") if isinstance(raw, dict) else None), ""
        except Exception as exc:                                # noqa: BLE001
            rows, note = None, f"攒负面记录读不到（{type(exc).__name__}），只按留痕算。"
        self._ledgers[project.table_id] = (now, rows, note)
        return rows, note


class Standby:
    """面板上那个「SocialDataX 备用通道」开关。存什么、关着意味着什么，见 standby.py。

    读：只读这一个键（`read_one` 带筛选条件，不把试跑账本那几十万字拉回来），
    结果在进程里留 CACHE_SECONDS；读失败一分钟后再试，期间显示「读不到」——cron 那头
    读不到也按关，两边说的是同一件事。
    写：只有面板写它。读和写在同一把锁里：一次慢的读不会在写完之后把旧值盖回来。
    """

    RETRY_SECONDS = 60.0

    def __init__(self, projects: "Projects", settings: Settings, api_keys: Any, *,
                 environ: Optional[dict] = None,
                 clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time):
        self.projects = projects
        self.settings = settings
        self.keys = standby_mod.keys_of(api_keys)
        self._environ = os.environ if environ is None else environ
        self._clock = clock
        self._wall = wall
        self._lock = threading.Lock()
        self._state: Optional[standby_mod.State] = None
        self._read_at: Optional[float] = None

    def platforms(self) -> list:
        """按**通道顺序**判它在哪儿是备胎，不看面板自己配了哪些 Key：文档建议面板服务上
        不配上游 Key，面板看不到 cron 那边的 Key，开关照样得摆出来。"""
        return standby_mod.standby_platforms(self.settings.channels, None)

    def _forced(self) -> Optional[standby_mod.State]:
        """钉在环境变量里的（或者环境变量写错了）。None = 听面板的。"""
        try:
            forced = standby_mod.env_override(self._environ)
        except ValueError as exc:
            # cron 那头遇到它会直接退出；面板不退出，把话说出来。
            return standby_mod.State(error=str(exc), source=standby_mod.SOURCE_ENV)
        if forced is None:
            return None
        return standby_mod.State(enabled=forced, source=standby_mod.SOURCE_ENV)

    def state(self) -> standby_mod.State:
        """此刻的开关。**从不抛。**"""
        forced = self._forced()
        if forced is not None:
            return forced
        if not self.projects.enabled:
            return standby_mod.State(error="开关还没地方存，截图发 owner")
        with self._lock:
            now = self._clock()
            if self._state is not None and self._read_at is not None:
                ttl = self.RETRY_SECONDS if self._state.error else panel_settings.CACHE_SECONDS
                if now - self._read_at < ttl:
                    return self._state
            state = standby_mod.resolve(
                {}, lambda: self.projects._store().read_one(standby_mod.KEY))
            self._state, self._read_at = state, now
            return state

    def view(self) -> standby_mod.View:
        state = self.state()
        why = ""
        if state.locked:
            why = (state.error or
                   f"后台把它定成了「{'开' if state.enabled else '关'}」，面板上改不了；要改截图发 owner。")
        elif not self.projects.enabled:
            why = self.projects.why_disabled()
        return standby_mod.View(state=state, platforms=tuple(self.platforms()), why_locked=why,
                                key_seen=bool(self.keys.get(standby_mod.NAME)))

    def set(self, enabled: bool) -> standby_mod.State:
        """改开关。改不了（钉死了、没地方存）抛 PermissionError；写飞书失败照原样抛。"""
        view = self.view()
        if not view.writable:
            raise PermissionError(view.why_locked or "SocialDataX 在哪个平台上都不是备胎，"
                                  "这个开关管不着")
        now_ms = int(self._wall() * 1000)
        with self._lock:
            self.projects._store().set_json(standby_mod.KEY,
                                            standby_mod.stored_value(enabled, now_ms))
            self._state = standby_mod.State(enabled=bool(enabled), changed_at_ms=now_ms,
                                            source=standby_mod.SOURCE_PANEL)
            self._read_at = self._clock()
            return self._state

    def channels(self):
        """按开关算出来的通道顺序——「哪条通道下线了」要按 cron 真正会走的那几家算。"""
        return standby_mod.apply(self.settings.channels, self.keys, self.state().enabled)


class BoardPeriods:
    """流量看板每个项目的执行期：「面板设置」里 board.KEY（board.periods）那一格，一个项目一段。

    读走 SettingsStore 自己的缓存（几分钟；写完立刻失效），读不到不让页面挂掉：按「都没设」摆、
    把原因说出来。写只改请求里带的那几个项目，但要带上读到的那一份是哪一刻写的（base）：
    两个人同时改，后保存的那个会被拦下、让他刷新再改，不会悄悄盖掉前一个人的。
    **不写业务表、不发付费请求，cron 从不读它。**
    """

    def __init__(self, projects: "Projects", *, wall: Callable[[], float] = time.time):
        self.projects = projects
        self._wall = wall

    @property
    def enabled(self) -> bool:
        return self.projects.enabled

    def raw(self) -> tuple[Any, str]:
        """(那一格的值, 读不到的原因)。**从不抛。**"""
        if not self.projects.enabled:
            return {}, self.projects.why_disabled()
        try:
            return self.projects._store().get_json(board_mod.KEY, {}), ""
        except Exception as exc:                                # noqa: BLE001
            return {}, f"读执行期设置失败：{exc}"

    def save(self, payload: Any, overview: summary.Overview) -> dict:
        """存。base 对不上抛 board.Conflict，格式不对抛 ValueError，写飞书失败照原样抛。"""
        if not self.projects.enabled:
            raise PermissionError(self.projects.why_disabled())
        now_ms = int(self._wall() * 1000)
        known = {p.table_id: p.label for p in overview.projects}
        return self.projects._store().update_json(
            board_mod.KEY, lambda current: board_mod.save_value(current, payload, known, now_ms), {})


class Keeping:
    """「老帖继续查」名单的写入口（名单是什么、存在哪，见 keep.py）。

    读不在这里：cli 的 produce 每次取数现读一遍那一格（read_one 不走缓存），
    页面上的名单、待办上的「老帖·继续查」都跟着那一份。这里只管加和停。
    写走 update_json（读-改-写整段在锁里），上限在 `change` 里查：两个人同时点，
    后一个看到的是前一个写完的那份，过不了 20 篇。
    **不写业务表、不发付费请求**——只写「面板设置」那一格，cron 下一轮开跑时读到它。
    """

    def __init__(self, projects: "Projects", *, log: Callable[[str], None] = print,
                 wall: Callable[[], float] = time.time):
        self.projects = projects
        self.log = log
        self._wall = wall

    @property
    def enabled(self) -> bool:
        return self.projects.enabled

    def why_disabled(self) -> str:
        return self.projects.why_disabled()

    def add(self, key: str, aka: Iterable[str]) -> tuple[bool, int, int]:
        """加一篇 →（是不是早就在名单上, 哪天点的（毫秒）, 名单上现在几篇）。
        满了抛 keep.Full；键不对抛 ValueError；写飞书失败照原样抛。"""
        now_ms = int(self._wall() * 1000)
        aka = list(aka)
        seen: dict = {}

        def change(current):
            value, existed = keep_mod.add(current, key, aka, now_ms)
            seen["existed"] = existed
            return value

        value = self.projects._store().update_json(keep_mod.KEY, change, {})
        wanted = {key, *aka}
        at_ms = now_ms
        for stored, item in value.items():
            if {stored, *item.get("aka", [])} & wanted:
                at_ms = item.get("at", now_ms)
                break
        existed = bool(seen.get("existed"))
        # 日志只打篇数和键的尾巴：整条链接、作品 ID 不进 Railway 日志。
        self.log(f"📌 老帖继续查：{'已在名单上' if existed else '加了一篇'}（…{key[-6:]}），"
                 f"名单上 {len(value)} 篇")
        return existed, at_ms, len(value)

    def stop(self, key: str) -> int:
        """停掉一篇 → 名单上还剩几篇。没有这一篇也不报错。"""
        value = self.projects._store().update_json(
            keep_mod.KEY, lambda current: keep_mod.remove(current, key), {})
        self.log(f"📌 老帖继续查：停了一篇（…{key[-6:]}），名单上 {len(value)} 篇")
        return len(value)

    class _Unchanged(Exception):
        """锁里重读一遍发现没什么要并了：抛它，update_json 就不写。"""

    def reconcile(self, overview: summary.Overview) -> int:
        """读完表之后：名单上只记着短链摘要、巡检已经把它展开成作品 ID 的
        （summary.KeptPost.learned_key），把这个 ID 并进那一条的 aka（keep.learn）。
        不然那一行换成完整链接、删了按 ID 重新登记、别的表按 ID 登记的同一篇，都对不上名单，
        悄悄就不查了。返回并了几篇。

        只在有要并的时候才写，一趟写完；锁里按存着的那份再核一遍（期间停掉了、已经并过了的
        不动，一篇都不用并就不写）。只写「面板设置」这一格；cron 只读。失败照原样抛，
        由 reconciling 记一句。
        """
        if not self.enabled:
            return 0
        wanted = {p.key: p.learned_key for p in overview.keep if p.learned_key}
        if not wanted:
            return 0
        done: list = []

        def change(current):
            value = current
            for key, more in wanted.items():
                merged = keep_mod.learn(value, key, more)
                if merged is not None:
                    value = merged
                    done.append(key)
            if not done:
                raise Keeping._Unchanged
            return value

        try:
            self.projects._store().update_json(keep_mod.KEY, change, {})
        except Keeping._Unchanged:
            return 0
        # 日志只打篇数：链接、作品 ID 不进 Railway 日志。
        self.log(f"📌 老帖继续查：{len(done)} 篇短链已展开，作品 ID 记进名单")
        return len(done)


class Resolutions:
    """运营在面板上点的「已解决」。**不写业务表**——存在注册表 base 的「面板设置」
    表（键 todo.resolved，见 panel_settings），出页面之前按它把行收起来；
    什么时候再冒出来由 summary.apply_resolutions 定。每次读完表之后
    reconcile 把已经消掉的问题从记录里划掉，同一个问题再发生一次才会重新显示。

    读是热路径（每次出页面都要），所以内存里留一份：面板是单进程，点「已解决」
    写完就地换掉这一份；每 CACHE_SECONDS 才重读一次（有人在飞书里手改那张表也认），
    而且是**先给旧的、后台再读**——出页面不等飞书。只有进程起来后的第一次要等
    （serve 里起进程时就先读一遍，一般轮不到页面等）。
    **读失败不挡页面**：用上一份（第一次就失败 = 什么都不收），一分钟后再试——
    失败方向是「多显示几行」，不是「藏掉该看的」。
    """

    # 记录留多久。过期 = 那一行如果还挂着问题，会重新出现（多看一眼，不是少看）。
    # 读的时候就按它筛（_live），不用等下一次有人点按钮才生效。
    KEEP_DAYS = 90
    # 整份存在一格文本里，不能无限长。超了先丢最早点的。
    MAX_ENTRIES = 500
    # 按字数再收一道：一整份（记录 + 待补写 + 丢弃记账）都在「面板设置」的一格里，
    # 飞书单格上限 10 万字（panel_settings.CELL_MAX_CHARS）。记录本身控制在这个数以内，
    # 加上待补写的 OUTBOX_MAX_CHARS 和这次要加的那条也到不了上限——
    # 不然记录攒满 500 条（带帖子键的一条两百来字）以后，每一次点击都写不进去。
    ENTRIES_MAX_CHARS = 70_000
    RETRY_SECONDS = 60.0
    OUTBOX = "__journal_outbox__"
    # 留痕一直写不进去时，待补写的事件不能无限攒（整份在一格文本里）。超了先丢
    # 被同一篇帖子（同一行、同一个帖子键）后面的操作盖掉的，没有才丢最早的。
    # 每张表记 [最早丢的时刻, 丢了几条, 其中几条是帖子的最新状态]（DROPPED）。
    # 补写时：从最早丢的那一刻到补写这一刻，各期日报一律标「覆盖不完整」——
    # 不逐条推算哪几期受影响，这段时间留痕本来就是坏的。丢过最新状态的，那篇帖子
    # 之后的状态也不可信，缺口再往后标 LOST_STATE_DAYS 天。
    # 不能反过来拦住运营点「已处理」：显示状态是运营的工作，日报留痕只是记录，
    # 记录坏了不该让工作停下来。
    DROPPED = "__journal_outbox_dropped__"
    OUTBOX_MAX_EVENTS = 1000
    OUTBOX_MAX_CHARS = 20_000
    # 「撤销」记了几笔（negatives.REOPENED_KEY），留最近的这么多条。
    REOPENED_MAX = 300
    LOST_STATE_DAYS = KEEP_DAYS

    def __init__(self, projects: Projects, *, log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time,
                 spawn: Optional[Callable[[Callable[[], None]], None]] = None):
        self.projects = projects
        self.log = log
        self._clock = clock
        self._wall = wall
        self._spawn = spawn or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self._lock = threading.Lock()
        # 写飞书 + 换内存那一份，整段串起来：两个请求同时点，飞书那边有锁按顺序
        # 写进去了，但先写完的那个要是晚一步换内存，就会把后一个的结果盖回旧的。
        self._commit_lock = threading.Lock()
        self._transition_lock = threading.Lock()
        self._last_transition_ms = 0
        self._data: dict = {}
        self._loaded_at: Optional[float] = None
        self._failed_at: Optional[float] = None
        self._reading = False
        # 读的时候有人点了「已解决」：读回来的那份比内存里的旧，不能拿它盖掉。
        self._version = 0
        # 接了日报留痕（serve 里有 DailyReports 时打开）。没接就不往待补写里放东西——
        # 没人来补写，只会越攒越多。
        self.journaling = False

    @property
    def enabled(self) -> bool:
        return self.projects.enabled

    def snapshot(self) -> dict:
        """现在有哪些「已解决」。**从不抛**——见类注释。"""
        if not self.enabled:
            return {}
        now = self._clock()
        with self._lock:
            fresh = (self._loaded_at is not None
                     and now - self._loaded_at < panel_settings.CACHE_SECONDS)
            waiting = (self._failed_at is not None
                       and now - self._failed_at < self.RETRY_SECONDS)
            if fresh or waiting or self._reading:
                return self._live(self._data)
            self._reading = True
            first = self._loaded_at is None
            version = self._version
        if first:
            self._read(now, version)            # 手里什么都没有，只能等这一次
        else:
            try:
                self._spawn(lambda: self._read(now, version))
            except Exception as exc:            # noqa: BLE001 — 线程拉起失败不能把 _reading 永久锁死
                with self._lock:
                    self._reading = False
                    self._failed_at = now
                self.log(f"⚠ 后台重读「已解决」记录失败（{type(exc).__name__}: {exc}）")
        with self._lock:
            return self._live(self._data)

    def _live(self, data: dict) -> dict:
        """没过期的那些。存着的过期记录不在这里删（删要写飞书），下次有人点按钮时顺手删。"""
        since = int(self._wall() * 1000) - self.KEEP_DAYS * 86_400_000
        return {k: v for k, v in data.items()
                if isinstance(v, dict) and isinstance(v.get("at"), int) and v["at"] >= since}

    def reconcile(self, overview: summary.Overview) -> int:
        """读完表之后：问题已经消掉了的，从「已解决」记录里划掉。返回改了几条。

        overview 要是 panel.collect 读回来、**没截过**的那份（见 summary.trim_resolutions）。
        只在有东西要改时才写一次飞书。改的时候核对每条记录的 at：这期间有人
        重新点过「已解决」的，以那一次为准，不动。
        """
        if not self.enabled:
            return 0
        current = self.snapshot()
        edits = summary.trim_resolutions(overview, current)
        if not edits:
            return 0
        stamps = {key: current[key].get("at") for key in edits}
        now = int(self._wall() * 1000)
        # 这一行现在的两个帖子键。不只看待办：问题消了的行已经不在待办里，可它还在表里。
        rows = {summary.resolution_key(p.table_id, t.record_id): t for p in overview.projects
                for t in (*(p.report_rows or ()), *p.todos, *p.adhoc_todos)}

        def change(stored):
            data = dict(stored) if isinstance(stored, dict) else {}
            cleared = []
            for key, kept in edits.items():
                entry = data.get(key)
                if not isinstance(entry, dict) or entry.get("at") != stamps[key]:
                    continue
                if kept:
                    data[key] = {**entry, "reasons": kept}
                else:
                    data.pop(key)
                    if entry.get("state") == "processing" and self.journaling:
                        cleared.append((key, entry))
            # 「正在处理」被这里收掉了（问题消失），日报留痕里也得记一笔回到待处理：
            # 不然留痕里它一直是「正在处理」，过了 16 点按留痕出的日报还把它算成有人在跟，
            # 面板上却早已是待处理。「已处理」不用记：再出负面时日报自己会重新打开它。
            events = []
            for key, entry in cleared:
                table_id, _, record_id = key.partition("/")
                event = {"type": "status", "at": max(now, entry["at"] + 1),
                         "table_id": table_id, "record_id": record_id,
                         "state": "pending", "auto": True}
                if entry.get("post_key"):
                    event["post_key"] = entry["post_key"]
                    # 这一行还在表里、短链已经展开成作品 ID：留痕记作品 ID、带上链接那个键
                    # （transition 里同一个做法）。记录是展开之前按链接键点的也一样（展开
                    # 不收记录，它可能一直留到这里）——日报靠这层对照认出它和作品 ID 下的
                    # 扫描、之后在作品 ID 下点的状态是同一篇。
                    row = rows.get(key)
                    if (row is not None and row.post_alias
                            and entry["post_key"] in (row.post_key, row.post_alias)):
                        event["post_key"], event["post_alias"] = row.post_key, row.post_alias
                events.append(event)
            if events:
                self._enqueue(data, events)
            return data

        self._commit(change)
        self.log(f"↻ 「已解决」记录里 {len(edits)} 条的问题已经消掉了，划掉"
                 "（之后再出现就重新显示）")
        return len(edits)

    def _read(self, now: float, version: int) -> None:
        try:
            raw = self.projects._store().get_json(panel_settings.KEY_RESOLVED, {})
        except Exception as exc:                                # noqa: BLE001
            with self._lock:
                self._failed_at, self._reading = now, False
            self.log(f"⚠ 读「已解决」记录失败，先按上一份来、一分钟后再试：{exc}")
            return
        with self._lock:
            if version == self._version:
                self._data = raw if isinstance(raw, dict) else {}
                self._loaded_at, self._failed_at = now, None
            self._reading = False

    def mark(self, table_id: str, record_id: str, reasons: list,
             seen: Optional[int], *, state: str = "resolved",
             at_ms: Optional[int] = None, post_key: str = "",
             handoff: bool = False, post_alias: str = "") -> None:
        """记下「这一行的这几个问题处理完了」。seen = 点的时候看到的那一次检查。
        handoff = 这一下「正在处理」是点「转交评论区」进来的：多记一个转交的时刻。
        post_alias = 这一行短链展开之前的帖子键：只用来认被换掉的旧记录是不是同一篇。"""
        key = summary.resolution_key(table_id, record_id)
        if state not in ("processing", "resolved"):
            raise ValueError("state 只认 processing / resolved")
        at = int(self._wall() * 1000) if at_ms is None else at_ms

        def change(current):
            data = self._pruned(current, at, room=1, keep=(key,))
            replaced = data.pop(key, None)
            _note_reopened(data, key, None)
            data[key] = {"reasons": list(reasons), "seen": seen, "at": at}
            if state == "processing":
                data[key]["state"] = state
                _carry_handoffs(data[key], replaced, post_key, post_alias)
                if handoff:
                    data[key]["handoff"] = at
            if post_key:
                data[key]["post_key"] = post_key
            return data

        self._commit(change)
        self.log(f"✓ {'正在处理' if state == 'processing' else '已解决'} {key}：{'、'.join(reasons)}")

    def transition(self, table_id: str, record_id: str, reasons: list,
                   seen: Optional[int], state: str, reports=None, *, post_key: str = "",
                   handoff: str = "", post_alias: str = "") -> str:
        """同一个转换串行保存显示状态和日报留痕，共用时间戳，保持并发顺序。

        post_alias：这一行的短链已经展开成作品 ID 时，展开之前按链接文字算的那个帖子键
        （TodoRow.post_alias）。只进留痕的那条状态事件，和扫描事件的 post_alias 同一个
        意思：展开之前点的状态带的是它，日报靠这层对照认回同一篇（比如按链接键转交、
        展开之后按作品 ID 验收）。没有就不带，事件和以前一样。

        handoff：这一下「正在处理」是点「转交评论区」进来的，值是期望动作的代号
        （handoff.WANTS）。记录里多记一个转交的时刻，留痕的那条状态事件带上 handoff——
        不另开事件类型：没升级的那一方读到它，照常当一条「正在处理」。已转交的行上再记
        一次普通的「正在处理」，转交的时刻原样留着（_carry_handoffs，转交执行的时刻也是）。"""
        if handoff and state != "processing":
            raise ValueError("转交只和「正在处理」一起记")
        with self._transition_lock:
            at = self._next_at()
            self._last_transition_ms = at
            if reports is None:
                if state == "pending":
                    self.unmark(table_id, record_id)
                else:
                    self.mark(table_id, record_id, reasons, seen, state=state, at_ms=at,
                              post_key=post_key, handoff=bool(handoff), post_alias=post_alias)
                return ""
            key = summary.resolution_key(table_id, record_id)
            event = _status_event(at, table_id, record_id, state, post_key, post_alias)
            if handoff:
                event["handoff"] = handoff

            def change(current):
                data = self._pruned(current, at, room=int(state != "pending"), keep=(key,))
                self._enqueue(data, [event])
                undone = data.pop(key, None)
                if state == "pending":
                    if _was_negative_resolution(undone, self._found_label()):
                        _note_reopened(data, key, at)
                else:
                    _note_reopened(data, key, None)
                if state != "pending":
                    data[key] = {"reasons": list(reasons), "seen": seen, "at": at}
                    if state == "processing":
                        data[key]["state"] = state
                        _carry_handoffs(data[key], undone, post_key, post_alias)
                        if handoff:
                            data[key]["handoff"] = at
                    if post_key:
                        data[key]["post_key"] = post_key
                return data

            # 显示状态与待补写事件同一格原子保存。远程留痕失败后重启也能重试。
            self._commit(change)
            return self._flush_journal(reports)

    def transition_many(self, items: list[dict], reports=None) -> str:
        """一批行一起标成「正在处理」（「转交执行」用）：一次存「面板设置」那一格、一次写留痕。

        items 每一项：table_id、record_id、reasons、seen、post_key、post_alias，和
        exec_handoff——这一行转交执行的类别代号（handoff.EXEC_KINDS）。记录里多记一个
        exec_handoff（转交的时刻），留痕那条状态事件带上这个代号。和「转交评论区」的
        handoff 分开记、可以并存：旧代码不认这个键，读到的只是一条普通的「正在处理」，
        回滚之后不会被数成转交评论区。

        一行一行点会把同一格写几十遍，所以整批只存一次；时刻逐行加 1，留痕里先后照旧分得清。
        给新记录预留的字数按这一批实际的算（_pruned 的 reserve）：按一条一千字预留，一批
        五十行会挤掉几万字别人早先点的「已处理」，那些行会重新冒出来。"""
        if not items:
            return ""
        with self._transition_lock:
            first = self._next_at()
            self._last_transition_ms = first + len(items) - 1
            fresh, events = {}, []
            for at, item in enumerate(items, start=first):
                post_key, post_alias = item.get("post_key") or "", item.get("post_alias") or ""
                entry = {"reasons": list(item["reasons"]), "seen": item.get("seen"), "at": at,
                         "state": "processing"}
                event = _status_event(at, item["table_id"], item["record_id"], "processing",
                                      post_key, post_alias)
                if item.get("exec_handoff"):
                    entry["exec_handoff"], event["exec_handoff"] = at, item["exec_handoff"]
                if post_key:
                    entry["post_key"] = post_key
                fresh[summary.resolution_key(item["table_id"], item["record_id"])] = (
                    entry, post_key, post_alias)
                events.append(event)
            reserve = len(json.dumps({k: v[0] for k, v in fresh.items()}, ensure_ascii=False))

            def change(current):
                data = self._pruned(current, first, room=len(fresh), reserve=reserve, keep=fresh)
                if reports is not None:
                    self._enqueue(data, events)
                for key, (entry, post_key, post_alias) in fresh.items():
                    undone = data.pop(key, None)
                    _note_reopened(data, key, None)
                    entry = dict(entry)
                    _carry_handoffs(entry, undone, post_key, post_alias)
                    data[key] = entry
                return data

            self._commit(change)
            self.log(f"✓ 正在处理 {len(items)} 行（转交执行）")
            return self._flush_journal(reports) if reports is not None else ""

    def _next_at(self) -> int:
        """下一条状态的时刻（毫秒）：不早于此刻，也不早于已存的任何一条——同一行的先后靠它分。
        调用方持着 _transition_lock。"""
        self.snapshot()
        with self._lock:
            stamped = [v.get("at", 0) for v in self._data.values() if isinstance(v, dict)]
            stamped.extend(e.get("at", 0) for e in (self._data.get(self.OUTBOX) or [])
                           if isinstance(e, dict))
        previous = max((v for v in stamped if isinstance(v, int)), default=0)
        return max(int(self._wall() * 1000), self._last_transition_ms + 1, previous + 1)

    def _enqueue(self, data: dict, events: list[dict]) -> None:
        """把待补写的留痕事件放进 data 的 OUTBOX（就地改）。满了按 DROPPED 那段的规矩丢。"""
        outbox = list(data.get(self.OUTBOX) or [])
        outbox.extend(events)
        dropped = dict(data.get(self.DROPPED) or {})
        while len(outbox) > 1 and (
                len(outbox) > self.OUTBOX_MAX_EVENTS
                or len(json.dumps(outbox, ensure_ascii=False)) > self.OUTBOX_MAX_CHARS):
            index, superseded = _evictable(outbox)
            lost = outbox.pop(index)
            if (not isinstance(lost, dict) or not isinstance(lost.get("at"), int)
                    or not lost.get("table_id")):
                continue
            first, count, latest = _dropped_span(
                dropped.get(str(lost["table_id"]))) or (lost["at"], 0, 0)
            dropped[str(lost["table_id"])] = [
                min(first, lost["at"]), count + 1, latest + int(not superseded)]
        data[self.OUTBOX] = outbox
        if dropped:
            data[self.DROPPED] = dropped

    def flush_journal(self, reports) -> str:
        self.snapshot()
        with self._lock:
            unreadable = self._failed_at is not None
        if unreadable:
            reports.warning = "处理状态暂时读取失败，待补写记录可能尚未同步；日报可能不完整。"
            return reports.warning
        with self._transition_lock:
            return self._flush_journal(reports)

    def _flush_journal(self, reports) -> str:
        from . import daily_report
        with self._lock:
            events = list(self._data.get(self.OUTBOX) or [])
            dropped = dict(self._data.get(self.DROPPED) or {})
        gaps = []
        now = int(self._wall() * 1000)
        for table_id, span in sorted(dropped.items()):
            parsed = _dropped_span(span)
            if not table_id or parsed is None:
                continue
            first, count, latest = parsed
            reason = f"日报留痕积压过久，丢了 {count} 条待补写的处理状态记录"
            end = now
            if latest:
                reason += (f"，其中 {latest} 条是帖子当时的最新状态，"
                           f"之后 {self.LOST_STATE_DAYS} 天内这些帖子的状态可能不准")
                end = now + self.LOST_STATE_DAYS * 86_400_000
            gaps.extend(daily_report.gap_events(table_id, first, end, reason))
        if not events and not gaps:
            # 上一次留下的「待同步」提示到这里已经不成立了（比如之前读不到处理状态）。
            reports.warning = ""
            return ""
        try:
            reports.record_events(events + gaps)
            def acknowledge(current):
                data = dict(current) if isinstance(current, dict) else {}
                pending = [e for e in (data.get(self.OUTBOX) or []) if e not in events]
                if pending:
                    data[self.OUTBOX] = pending
                else:
                    data.pop(self.OUTBOX, None)
                if data.get(self.DROPPED) == dropped:
                    data.pop(self.DROPPED, None)
                return data
            self._commit(acknowledge)
        except Exception as exc:                                # noqa: BLE001
            warning = "状态已保存，日报留痕待同步；系统会自动重试。"
            lost = sum(parsed[1] for parsed in map(_dropped_span, dropped.values())
                       if parsed is not None)
            if lost:
                warning += f"积压过久，最早的 {lost} 条处理状态记录已丢弃，相关日报会标覆盖不完整。"
            reports.warning = warning
            self.log(f"⚠ 日报状态留痕待同步：{exc}")
            return warning
        reports.warning = ""
        return ""

    def unmark(self, table_id: str, record_id: str) -> None:
        key = summary.resolution_key(table_id, record_id)

        at = int(self._wall() * 1000)

        def change(current):
            data = self._pruned(current, at, keep=(key,))
            if _was_negative_resolution(data.pop(key, None), self._found_label()):
                _note_reopened(data, key, at)
            return data

        self._commit(change)
        self.log(f"↩ 撤销已解决 {key}")

    def _found_label(self) -> str:
        settings = getattr(self.projects, "settings", None)
        return getattr(getattr(settings, "negative_status", None), "found", "") \
            or Settings().negative_status.found

    def _pruned(self, current: Any, now_ms: int, *, room: int = 0,
                reserve: Optional[int] = None, keep: Collection[str] = ()) -> dict:
        """去掉过期的、坏掉的；超过上限丢最早点的。room = 给马上要加的那条留几个位置
        （只有 mark 要留：撤销本来就是删，留了位置会白白多挤掉一条别人的）。
        reserve = 给它们预留多少字；不给就按一条一千字（一条记录实际两百来字）。
        keep = 调用方接着要拿出来换掉（或删掉）的那几条：不挤掉、不占条数（换上去的算在
        room 里），字数照算。旧记录上的转交时刻、撤销那一笔都要从它读，挤掉了就丢了。"""
        if not isinstance(current, dict):
            return {}
        since = now_ms - self.KEEP_DAYS * 86_400_000
        kept = [(k, v) for k, v in current.items()
                if isinstance(v, dict) and isinstance(v.get("at"), int)
                and v["at"] >= since]
        kept.sort(key=lambda kv: kv[1]["at"])
        held = [kv for kv in kept if kv[0] in keep]
        kept = [kv for kv in kept if kv[0] not in keep]
        limit = self.MAX_ENTRIES - room
        kept = kept[-limit:] if limit > 0 else []
        # 超字数也丢最早点的：那一行如果还挂着问题会重新出现（多看一眼，不是少看）。
        size = len(json.dumps(dict(held + kept), ensure_ascii=False))
        budget = self.ENTRIES_MAX_CHARS - (room * 1000 if reserve is None else reserve)
        trimmed = 0
        while kept and size > budget:
            key, value = kept.pop(0)
            size -= len(json.dumps({key: value}, ensure_ascii=False))
            trimmed += 1
        if trimmed:
            self.log(f"⚠ 「已解决」记录快到飞书单格字数上限，先收掉最早的 {trimmed} 条"
                     "（那几行要是还有问题会重新出现）")
        data = dict(held + kept)
        if isinstance(current.get(self.OUTBOX), list) and current[self.OUTBOX]:
            data[self.OUTBOX] = list(current[self.OUTBOX])
        if isinstance(current.get(self.DROPPED), dict) and current[self.DROPPED]:
            data[self.DROPPED] = dict(current[self.DROPPED])
        reopened = current.get(negatives.REOPENED_KEY)
        if isinstance(reopened, dict):
            live = sorted(((k, v) for k, v in reopened.items()
                           if isinstance(v, int) and not isinstance(v, bool) and v >= since),
                          key=lambda kv: kv[1])[-self.REOPENED_MAX:]
            if live:
                data[negatives.REOPENED_KEY] = dict(live)
        return data

    def _commit(self, change) -> None:
        with self._commit_lock:
            value = self.projects._store().update_json(
                panel_settings.KEY_RESOLVED, change, {})
            with self._lock:
                self._data = value
                self._version += 1
                self._loaded_at, self._failed_at = self._clock(), None


def _kept_handoff(entry: Any, post_key: str, post_alias: str = "",
                  field: str = "handoff") -> Optional[int]:
    """被换掉的旧记录是同一篇帖子的「正在处理」、而且转交过：返回当时转交的时刻。
    field：handoff（转交评论区）或 exec_handoff（转交执行），两种各管各的。

    已转交的行上再点一次普通的「正在处理」（这一行多了个原因、显示回了待处理；或者另一个
    标签页还没同步到转交），记录整条重写，但转交没有被撤回——时刻原样带到新记录上，
    行上的「已转交」和日报里的这次转交都还在。换了链接（帖子键变了）的不带；短链展开
    之前按链接键记的（post_alias）是同一篇，带。"""
    if (isinstance(entry, dict) and entry.get("state") == "processing"
            and str(entry.get("post_key") or "") in (post_key, post_alias or post_key)):
        handed = entry.get(field)
        if isinstance(handed, int) and not isinstance(handed, bool):
            return handed
    return None


def _carry_handoffs(entry: dict, replaced: Any, post_key: str, post_alias: str = "") -> None:
    """把被换掉的旧记录上两种转交的时刻带到新的「正在处理」记录上（就地改，见 _kept_handoff）。"""
    for field in ("handoff", "exec_handoff"):
        handed = _kept_handoff(replaced, post_key, post_alias, field)
        if handed is not None:
            entry[field] = handed


def _status_event(at: int, table_id: str, record_id: str, state: str,
                  post_key: str = "", post_alias: str = "") -> dict:
    """留痕里的一条状态事件。短链展开之后点的带上展开之前的那个键（见 transition）。"""
    event = {"type": "status", "at": at, "table_id": table_id,
             "record_id": record_id, "state": state}
    if post_key:
        event["post_key"] = post_key
        if post_alias and post_alias != post_key:
            event["post_alias"] = post_alias
    return event


def _was_negative_resolution(entry: Any, found: str) -> bool:
    """撤销掉的是不是一条带着「有负面」的「已处理」——只有它会让攒着的负面评论被标成
    处理过，撤销时才要另记一笔（「正在处理」不标任何东西）。"""
    return (isinstance(entry, dict) and entry.get("state", "resolved") == "resolved"
            and isinstance(entry.get("reasons"), list) and found in entry["reasons"])


def _note_reopened(data: dict, key: str, at: Optional[int]) -> None:
    """「撤销」的那一刻另记一笔（negatives.REOPENED_KEY）：cron 那边攒着的负面评论里，
    之前那次「已处理」标掉的要回到待处理——光看「已解决」那条记录被删了，分不出是
    撤销还是问题消了。再点「已处理」/「正在处理」就把这一笔清掉。at=None = 清掉。"""
    marks = dict(data.get(negatives.REOPENED_KEY) or {})
    if at is None:
        marks.pop(key, None)
    else:
        marks[key] = at
    if marks:
        data[negatives.REOPENED_KEY] = marks
    else:
        data.pop(negatives.REOPENED_KEY, None)


def _evictable(outbox: list) -> tuple[int, bool]:
    """待补写满了先丢哪一条：(位置, 是否被同一篇帖子后面的操作盖掉)。
    「同一篇」= 同一行、同一个帖子键：一行换了链接，新帖子的操作盖不掉旧帖子的
    状态。盖掉的那篇最终状态还在；都没有才丢最早的。最新那条从不丢。"""
    later: set = set()
    superseded = [False] * len(outbox)
    for index in range(len(outbox) - 1, -1, -1):
        event = outbox[index]
        identity = ((event.get("table_id"), event.get("record_id"), event.get("post_key"))
                    if isinstance(event, dict) else ("", index, None))
        superseded[index] = identity in later
        later.add(identity)
    return next(((i, True) for i, flag in enumerate(superseded) if flag), (0, False))


def _dropped_span(value: Any) -> Optional[tuple[int, int, int]]:
    """DROPPED 里一张表的 [最早丢的时刻, 丢了几条, 其中几条是最新状态]。"""
    if (isinstance(value, list) and len(value) == 3
            and all(isinstance(v, int) and not isinstance(v, bool) for v in value)):
        return value[0], value[1], value[2]
    return None


def _clip_label(label: str, limit: int = 12) -> str:
    """回包里点名一行用的标题开头（素人编号空着时）。"""
    label = " ".join((label or "").split())
    return label if len(label) <= limit else label[:limit] + "…"


def _clean_reasons(value: Any) -> list[str]:
    """前端传来的「当时看到的问题」。只认短字符串，去重保序。"""
    if not isinstance(value, list):
        raise ValueError("reasons 要是数组")
    out: list[str] = []
    for item in value[:12]:
        # isprintable：这几个字会进日志，不让人往终端里塞控制字符
        if isinstance(item, str) and 0 < len(item.strip()) <= 16 and item.isprintable():
            out.append(item.strip())
    return list(dict.fromkeys(out))


# ---------- 鉴权 ----------

def issue_session(config: PanelConfig, *, now: Optional[float] = None) -> str:
    # `now if now is not None else ...`，不是 `now or ...`：
    # now=0（epoch）是合法值，用 or 会把它当成「没传」而悄悄取当前时间。
    expiry = int(_clock(now) + SESSION_TTL_SECONDS)
    return f"{expiry}.{_sign(config, expiry)}"


def valid_session(config: PanelConfig, token: str, *,
                  now: Optional[float] = None) -> bool:
    if not token or "." not in token:
        return False
    raw_expiry, _, signature = token.partition(".")
    try:
        expiry = int(raw_expiry)
    except ValueError:
        return False
    # 先验签名再看过期：反过来的话，一个过期时间字段就成了不需要签名也能
    # 走到的分支，而签名比较是这里唯一真正拦人的东西。
    if not hmac.compare_digest(signature, _sign(config, expiry)):
        return False
    return expiry > _clock(now)


def _clock(now: Optional[float]) -> float:
    return time.time() if now is None else now


def csrf_token(config: PanelConfig, session: str) -> str:
    """由会话派生出来的 CSRF token，**故意不等于会话本身**。

    它要放进页面的 DOM 里供前端 JS 读，而会话 Cookie 是 HttpOnly 的——
    把会话原值塞进 DOM 等于白设 HttpOnly：一次 XSS 就能把它抄走、
    带到任何一台机器上重放。派生值被抄走只能在这个源里发请求，
    而那本来就是 XSS 已经能做的事。
    """
    if not session:
        return ""
    return hmac.new(config.secret, b"csrf:" + session.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def _sign(config: PanelConfig, expiry: int) -> str:
    """会话签名里带上口令的摘要：换 PANEL_PASSWORD 就让所有已发出的会话一起失效。

    共享口令轮换是这个面板唯一的收回权限手段。只签过期时间的话，设了 PANEL_SECRET
    （跨重启固定）时只换口令，旧 Cookie 在剩下的有效期里照样能用。摘要定长 32 字节，
    和过期时间拼在一起不会有歧义；CSRF token 由会话派生，跟着一起变。
    """
    message = (b"session:" + hashlib.sha256(config.password.encode("utf-8")).digest()
               + str(expiry).encode("ascii"))
    return hmac.new(config.secret, message, hashlib.sha256).hexdigest()


def check_password(config: PanelConfig, attempt: str) -> bool:
    """常量时间比较。用 `==` 的话，响应时间会逐字符泄露口令。"""
    return hmac.compare_digest(attempt.encode("utf-8"),
                               config.password.encode("utf-8"))


class LoginThrottle:
    """登录失败限速。按来源分桶，不做全局锁定——全局锁定意味着任何人都能
    让整个团队登不进来。"""

    def __init__(self, max_failures: int = LOGIN_MAX_FAILURES,
                 window: float = LOGIN_WINDOW_SECONDS):
        self._max = max_failures
        self._window = window
        self._buckets: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def blocked(self, key: str, *, now: Optional[float] = None) -> bool:
        now = _clock(now)
        with self._lock:
            hits = [t for t in self._buckets.get(key, []) if now - t < self._window]
            self._buckets[key] = hits
            return len(hits) >= self._max

    def record_failure(self, key: str, *, now: Optional[float] = None) -> None:
        now = _clock(now)
        with self._lock:
            hits = [t for t in self._buckets.get(key, []) if now - t < self._window]
            hits.append(now)
            self._buckets[key] = hits
            # 桶数有上界：分桶键一旦能伪造（换了平台、边缘不写来源头，
            # 见 PanelHandler._client_key），伪造的人每次换一个键就能无限
            # 撑大这个 dict，那是把限速本身变成内存耗尽的洞。
            if len(self._buckets) > 4096:
                self._buckets = {key: hits}

    def clear(self, key: str) -> None:
        with self._lock:
            self._buckets.pop(key, None)


# ---------- HTTP ----------

COOKIE_NAME = "panel_session"
# 非 GET 请求要带这个头，值是**由会话派生**的 token（不是会话本身，见 csrf_token）。
# SameSite=Strict 已经挡掉了绝大多数 CSRF，但跨站请求带不上自定义头，
# 这一条是不依赖浏览器 SameSite 实现的第二道。
CSRF_HEADER = "X-Panel-Token"

_SAFE_LOG = {chr(c) for c in range(32)} | {"\x7f"}


def _sanitize_for_log(text: str) -> str:
    """日志行里的控制字符全部换掉。

    Python 3.12 才在 BaseHTTPRequestHandler 里做这件事，而这个项目钉在 3.11——
    不自己做的话，远端可以往你的终端里塞 ANSI 转义序列。
    """
    return "".join("?" if ch in _SAFE_LOG else ch for ch in text)[:200]


@dataclass
class _Deps:
    """handler 要用的东西。挂在 server 上，不用全局变量——
    测试要能起两个配置不同的实例。"""

    config: PanelConfig
    cache: Cache
    # 算「哪条通道下线了」要用 channels.order（CHANNEL_ORDER 可以改它），
    # 所以这一层得拿得到 settings。留 None 是给只测渲染的用例兜底。
    settings: Optional[Settings] = None
    logs: Optional["LogFeed"] = None
    # 只有表级汇总的那份日志（TableLogFeed），给告警往前数「自几点起」。None = 只用 logs 那一段。
    table_logs: Optional["TableLogFeed"] = None
    balances: Optional["BalanceFeed"] = None
    projects: Optional["Projects"] = None
    queueing: Optional["Queueing"] = None
    resolutions: Optional["Resolutions"] = None
    reports: Optional["DailyReports"] = None
    # 评论维护汇总（/upkeep）的读数。None = 没接登记表 / 只测渲染：页面只说一句。
    upkeep: Optional["Upkeep"] = None
    report_drafts: Optional["report_ai_mod.ReportDrafts"] = None
    # 「搜索可见试跑」那一栏（见 trial.py）。None = 没接登记表，那一栏只说一句怎么接。
    trial: Optional["trial_mod.Trial"] = None
    # 策略面板「搜索可见（每天一次）」那一块读的结果（见 search_daily.py，只读）。None = 没接登记表。
    search_daily: Optional["search_daily_mod.Feed"] = None
    # 「SocialDataX 备用通道」开关（见 standby.py）。None = 只测渲染的用例。
    standby: Optional[Standby] = None
    # 「老帖继续查」名单的加 / 停（见 keep.py）。None = 只测渲染的用例。
    keeping: Optional[Keeping] = None
    # 流量看板各项目的执行期（board.periods）。None = 没接登记表 / 只测渲染：看板按最近 30 天，不给改。
    board_periods: Optional[BoardPeriods] = None
    # 品牌对外视图每天查一遍的结果（见 brand_views.Watch），只并进监控面板的卡片。
    # None = 没接登记表 / 只测渲染的用例。
    brand_views: Optional["brand_views.Watch"] = None
    # 监控面板「搜索指数（每周一贴）」那一块和策略面板「这一期做出来没有」读的那张人工填的表
    # （manual_numbers.Feed）：后台读（带筛选条件读「面板设置」两格、再读那张表），有人看、离上次读
    # 超过 1 分钟才读，打开页面不等它。表只有人在监控面板那一块点了「建表」才建
    # （POST /api/projects/manual_table）。同一趟顺带读同一个 base 里的「项目要事」表（监控面板那一块下面，
    # POST /api/projects/notes_table 建）。None = 没接登记表。
    manual: Optional["manual_numbers.Feed"] = None
    # 运营面板（/ops）的写操作（ops.Ops：写「项目要事」表、交给写作台）。None = 没接登记表，页面只说一句。
    ops: Optional["ops_mod.Ops"] = None
    # 运营面板「行业知识」页（ops_knowledge.Knowledge：转给写作台）。None = 写作台没接上，页面只说一句。
    knowledge: Optional["ops_knowledge.Knowledge"] = None
    throttle: LoginThrottle = field(default_factory=LoginThrottle)
    render_login: Callable[..., str] = lambda message, **_kw: ""
    render_page: Callable[..., str] = lambda **kw: ""


class PanelHandler(BaseHTTPRequestHandler):
    # 保持 HTTP/1.0：每个响应后关连接，换掉一整类 keep-alive 上的
    # 请求走私/长度失配问题。代价只是多几个 TCP 连接。
    protocol_version = "HTTP/1.0"
    server_version = "linkcheck-panel"
    sys_version = ""
    timeout = SOCKET_TIMEOUT_SECONDS

    @property
    def deps(self) -> _Deps:
        return self.server.deps                                 # type: ignore[attr-defined]

    # —— 日志 ——
    def log_message(self, fmt, *args):                          # noqa: A003
        line = _sanitize_for_log(fmt % args)
        print(f"[panel] {self.address_string()} {line}", flush=True)

    def log_error(self, fmt, *args):
        self.log_message(fmt, *args)

    # —— 路由 ——
    def do_HEAD(self):                                          # noqa: N802
        return self.do_GET()

    def do_GET(self):                                           # noqa: N802
        path = urlparse(self.path).path
        if path == "/healthz":
            # 免鉴权：Railway 要拿它判活，而健康检查不该需要口令。
            # 它只回一个字面量，不泄露任何东西。
            return self._send(200, b"ok", "text/plain; charset=utf-8")
        if path.startswith("/fonts/"):
            # 面板自带的两份字体（panel_fonts）。免鉴权：登录页也要用，而且是公开的 OFL 字体。
            # 只认那张表里带内容哈希的 URL，不拼路径、不碰文件系统；URL 一变内容就变，
            # 所以可以缓存一年。
            font = panel_fonts.ROUTES.get(path)
            if font is None:
                return self._send(404, b"not found", "text/plain; charset=utf-8")
            return self._send(200, font, panel_fonts.CONTENT_TYPE,
                              cache=panel_fonts.CACHE_CONTROL)
        if path == "/":
            # 工作台首页：没登录给登录页（登录后回到 /）。首页不读飞书、不读写作台、不摆数，
            # 这里不取任何一份数（三个面板各管各的数）；_authed 照常记一笔「有人在看」，那只是记个时间。
            if not self._authed():
                return self._send_html(200, self._login_html(""))
            return self._send_html(200, panel_view.portal_page(title=self._portal_title()))
        if path == MONITOR_PATH:
            # 监控面板（原来的 /）：没登录给登录页，登录后回到这一页。
            if not self._authed():
                return self._send_html(200, self._login_html("", next_path=MONITOR_PATH))
            return self._send_html(200, self._page())
        if path == "/api/overview":
            if not self._authed():
                return self._send_json(401, {"error": "未登录"})
            return self._send_json(200, self._overview_payload())
        if path == STRATEGY_PATH:
            # 和监控面板同一道口令；没登录给登录页，登录后回到这一页。
            if not self._authed():
                return self._send_html(200, self._login_html("", next_path=STRATEGY_PATH))
            return self._send_html(200, self._strategy_page())
        if path == "/api/strategy":
            if not self._authed():
                return self._send_json(401, {"error": "未登录"})
            return self._send_json(200, self._strategy_payload())
        if path in (BOARD_PATH, DATA_PATH):
            # 和策略面板一样：没登录给登录页，登录后回到这一页（查询串不带过去）。
            if not self._authed():
                return self._send_html(200, self._login_html("", next_path=path))
            return self._send_html(200, self._board_page() if path == BOARD_PATH
                                   else self._data_page())
        if path in ("/api/board", "/api/data", BOARD_PATH + ".csv", DATA_PATH + ".csv"):
            if not self._authed():
                return self._send_json(401, {"error": "未登录"})
            return self._board_export(path)
        if path == PEOPLE_PATH:
            if not self._authed():
                return self._send_html(200, self._login_html("", next_path=path))
            return self._send_html(200, self._people_page())
        if path == OPS_PATH:
            if not self._authed():
                return self._send_html(200, self._login_html("", next_path=OPS_PATH))
            return self._send_html(200, self._ops_page())
        if path == KNOWLEDGE_PATH:
            if not self._authed():
                return self._send_html(200, self._login_html("", next_path=KNOWLEDGE_PATH))
            return self._send_html(200, self._knowledge_page())
        if path == OPS_FILE_PATH:
            if not self._authed():
                return self._send_html(200, self._login_html("", next_path=OPS_PATH))
            return self._ops_file()
        if path in ("/api/people", PEOPLE_PATH + ".csv"):
            if not self._authed():
                return self._send_json(401, {"error": "未登录"})
            return self._people_export(path)
        if path == UPKEEP_PATH:
            if not self._authed():
                return self._send_html(200, self._login_html("", next_path=UPKEEP_PATH))
            return self._send_html(200, self._upkeep_page())
        if path in (UPKEEP_CSV, UPKEEP_POSTS_CSV):
            if not self._authed():
                return self._send_json(401, {"error": "未登录"})
            return self._upkeep_export(path)
        if path == "/api/daily-report":
            if not self._authed():
                return self._send_json(401, {"error": "未登录"})
            reports = self.deps.reports
            if reports is None:
                return self._send_json(200, {"reports": [], "error": "日报的记录还没地方存，截图发 owner。"})
            query = parse_qs(urlparse(self.path).query)
            try:
                overview, _, _ = self._cached_view()
                return self._send_json(200, reports.get(
                    overview, date=(query.get("date") or [""])[0],
                    table_id=(query.get("table_id") or [""])[0], notes=self._notes_snapshot()))
            except ValueError as exc:
                return self._send_json(400, {"reports": [], "error": str(exc)})
            except Exception as exc:                            # noqa: BLE001
                return self._send_json(503, {"reports": [], "error": f"读取日报失败：{exc}"})
        if path == "/api/trend":
            if not self._authed():
                return self._send_json(401, {"error": "未登录"})
            reports = self.deps.reports
            if reports is None:
                return self._send_json(200, {"periods": [], "error": "日报的记录还没地方存，截图发 owner。"})
            query = parse_qs(urlparse(self.path).query)
            try:
                overview, _, _ = self._cached_view()
                return self._send_json(200, reports.trend(
                    overview, table_id=(query.get("table_id") or [""])[0]))
            except ValueError as exc:
                return self._send_json(400, {"periods": [], "error": str(exc)})
            except Exception as exc:                            # noqa: BLE001
                return self._send_json(503, {"periods": [], "error": f"读取趋势失败：{exc}"})
        if path == "/api/projects":
            if not self._authed():
                return self._send_json(401, {"error": "未登录"})
            return self._send_json(200, self._projects_payload())
        if path == "/api/chats":
            if not self._authed():
                return self._send_json(401, {"error": "未登录"})
            return self._chats_payload()
        if path == "/api/share":
            if not self._authed():
                return self._send_json(401, {"error": "未登录"})
            return self._share_payload()
        if path == "/api/trial":
            if not self._authed():
                return self._send_json(401, {"error": "未登录"})
            return self._trial_payload()
        if path == "/api/column-order":
            if not self._authed():
                return self._send_json(401, {"error": "未登录"})
            return self._column_order_get()
        return self._send(404, b"not found", "text/plain; charset=utf-8")

    def _column_order_get(self):
        """「直接新建一张」「补齐缺的列」用的默认列顺序（见 Projects.column_order_state）。只读，不花钱。"""
        projects = self.deps.projects
        if projects is None or not projects.enabled:
            return self._send_json(400, {
                "error": projects.why_disabled() if projects else NOT_LINKED})
        try:
            return self._send_json(200, projects.column_order_state())
        except Exception as exc:                                # noqa: BLE001
            return self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})

    def _column_order_action(self):
        """存默认列顺序 / 恢复标准顺序 / 恢复上一份。鉴权和 CSRF 在 do_POST 里已经过了。

        请求体 `{"base": 毫秒|null, "action": "save"|"standard"|"previous", "order": [列名…]}`
        （`order` 只有 save 要；里面建完再补的那 5 列不管）。**不发任何付费请求、不写业务表**——
        只写「面板设置」provision.column_order 那一格，下一次建表 / 补列读它。
        base 对不上（刚有人存过）给 409，请求不对给 400，写飞书失败给 502。"""
        projects = self.deps.projects
        if projects is None or not projects.enabled:
            return self._send_json(400, {
                "error": projects.why_disabled() if projects else NOT_LINKED})
        body = self._read_body()
        if body is None:
            return None
        try:
            payload = json.loads(body or b"{}")
        except ValueError as exc:
            return self._send_json(400, {"error": f"请求体不是 JSON：{exc}"})
        try:
            state = projects.save_column_order(payload)
        except provision.OrderConflict:
            return self._send_json(409, {"error": provision.ORDER_CONFLICT})
        except ValueError as exc:
            return self._send_json(400, {"error": str(exc)})
        except Exception as exc:                                # noqa: BLE001
            self.log_message("存默认列顺序失败：%s", type(exc).__name__)
            return self._send_json(502, {"error": provision.SAVE_WRITE_FAIL.format(
                type=type(exc).__name__, exc=exc)})
        return self._send_json(200, {"ok": True, **state})

    def _share_payload(self):
        """新建表给谁开权限：环境变量里的 + 面板上点出来的。只读。"""
        projects = self.deps.projects
        if projects is None or not projects.enabled:
            return self._send_json(400, {
                "error": projects.why_disabled() if projects else NOT_LINKED})
        try:
            return self._send_json(200, {"share": projects.share_state()})
        except feishu.FeishuError as exc:
            return self._send_json(400, {"error": exc.msg, "hint": exc.hint})
        except Exception as exc:                                # noqa: BLE001
            return self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})

    def _trial_payload(self):
        """「搜索可见试跑」那一栏的状态。只读，不花钱。

        `?job=1`（页面在任务跑着的时候每几秒拉一次）只回内存里那个任务的进度，
        不读飞书；不带就把表、词、账本、能点哪几个按钮都读一遍。
        词的原文（K01 是哪个词）只在这一份回包里，登录了才拿得到。
        """
        trial = self.deps.trial
        if trial is None:
            projects = self.deps.projects
            return self._send_json(200, {
                "enabled": False,
                "hint": "试跑的账本要记在面板设置那张飞书表里，现在记不了："
                        + (projects.why_disabled() if projects else NOT_LINKED)})
        if parse_qs(urlparse(self.path).query).get("job"):
            return self._send_json(200, {"enabled": True, "job": trial.job()})
        try:
            return self._send_json(200, {"enabled": True, **trial.status()})
        except Exception as exc:                                # noqa: BLE001
            return self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})

    def _trial_action(self, action: str):
        """「搜索可见试跑」的按钮。鉴权和 CSRF 在 do_POST 里已经过了。

        * `dry-run`：空跑，不花钱、不改账本。
        * `report`：只重出报告，不花钱、不改账本。
        * `start`：**会花钱。** 要带着页面上显示的那个「最多几次」（`confirm_calls`）；
          服务端重算，比确认的多就不跑。拿不到租约（别处在跑）也不跑。活在后台线程里做，
          这个请求只回「开始了」。
        """
        trial = self.deps.trial
        if trial is None:
            return self._send_json(400, {"error": "试跑没接上：要先有一张存面板设置的飞书表。截图发 owner。"})
        body = self._read_body()
        if body is None:
            return None
        try:
            payload = json.loads(body or b"{}")
            if not isinstance(payload, dict):
                raise ValueError("要一个 JSON 对象")
        except (ValueError, json.JSONDecodeError) as exc:
            return self._send_json(400, {"error": f"请求体不是 JSON：{exc}"})
        name = str(payload.get("round") or "first")
        try:
            if action == "dry-run":
                return self._send_json(200, trial.dry_run(name))
            if action == "report":
                return self._send_json(200, {"job": trial.report_only()})
            if action == "start":
                if payload.get("confirm") is not True:
                    raise trial_mod.Refused("要先在页面上点「确认」")
                return self._send_json(200, {"job": trial.start(
                    name, payload.get("confirm_calls"))})
        except trial_mod.Refused as exc:
            return self._send_json(409, {"error": str(exc)})
        except Exception as exc:                                # noqa: BLE001
            return self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
        return self._send_json(404, {"error": f"没有这个动作：{action}"})

    def _chats_payload(self):
        """应用所在的群和 chat_id。只读；是给填 FEISHU_TABLE_EDITOR_CHATS 找值用的。"""
        projects = self.deps.projects
        if projects is None or not self.deps.config.app_id:
            return self._send_json(400, {"error": NOT_LINKED})
        try:
            chats = projects.list_chats()
        except feishu.FeishuError as exc:
            return self._send_json(400, {
                "error": f"列群失败：{exc.msg}",
                "hint": "多半是应用没开 im:chat:readonly（读群信息）权限：开放平台 → "
                        "权限管理 → 搜 im:chat → 开通，然后发布一个新版本。"})
        except Exception as exc:                                # noqa: BLE001
            return self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
        return self._send_json(200, {"chats": chats})

    def do_POST(self):                                          # noqa: N802
        path = urlparse(self.path).path
        if path == "/login":
            return self._do_login()
        if not self._authed():
            return self._send_json(401, {"error": "未登录"})
        # 除 /login、/logout 外的写路径（下面这张白名单）都要带自定义头 X-Panel-Token，
        # 跨站请求带不上它。GET 全是只读的，所以不管。
        if path != "/logout" and not self._csrf_ok():
            return self._send_json(403, {"error": "缺少 " + CSRF_HEADER})
        if path == "/logout":
            self.send_response(303)
            self.send_header("Location", "/")
            self.send_header(
                "Set-Cookie",
                f"{COOKIE_NAME}=; Max-Age=0; {self._cookie_flags()}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        if path.startswith("/api/projects/"):
            return self._project_action(path.rsplit("/", 1)[-1])
        if path == "/api/ops/tables_create":
            # 运营面板「两张表一起建」（12-13 夜）：建表走项目页写路径那一套（同样的校验、同样的出错翻译）。
            return self._project_action("tables_create")
        if path == KNOWLEDGE_API:
            # 行业知识（12-18）：转给写作台，不靠飞书的登记表，所以排在通用的 /api/ops/<动作> 前面。
            return self._knowledge_action()
        if path.startswith("/api/ops/"):
            return self._ops_action(path.rsplit("/", 1)[-1])
        if path == "/api/report-ai":
            return self._report_ai_action()
        if path.startswith("/api/trial/"):
            return self._trial_action(path.rsplit("/", 1)[-1])
        if path == "/api/queue":
            return self._queue_action()
        if path == "/api/resolve":
            return self._resolve_action()
        if path == "/api/handoff":
            return self._handoff_action()
        if path == "/api/handoff-exec":
            return self._handoff_exec_action()
        if path == "/api/standby":
            return self._standby_action()
        if path == "/api/keep":
            return self._keep_action()
        if path == "/api/board/periods":
            return self._board_periods_action()
        if path == "/api/column-order":
            return self._column_order_action()
        if path == "/api/refresh":
            # 只是让缓存立刻重取一遍飞书数据和 Railway 日志。
            # **不发任何付费请求。**
            self.deps.cache.refresh()
            if self.deps.logs is not None:
                self.deps.logs.get(force=True)
            if self.deps.balances is not None:
                self.deps.balances.get(force=True)
            if self.deps.manual is not None:
                self.deps.manual.prime(force=True)     # 后台重读「搜索指数」表，不等它
            return self._send_json(200, self._overview_payload())
        return self._send_json(404, {"error": "not found"})

    def _standby_action(self):
        """开 / 关 SocialDataX 备用通道。**不发任何付费请求**——只写「面板设置」那一格，
        cron 下一轮开跑时读到它。"""
        sb = self.deps.standby
        if sb is None:
            return self._send_json(400, {"error": "面板没接上这个开关"})
        body = self._read_body()
        if body is None:
            return None
        try:
            payload = json.loads(body or b"{}")
            if not isinstance(payload, dict) or not isinstance(payload.get("enabled"), bool):
                raise ValueError("要 {\"enabled\": true|false}")
        except (ValueError, TypeError) as exc:
            return self._send_json(400, {"error": f"请求体不对：{exc}"})
        try:
            state = sb.set(payload["enabled"])
        except PermissionError as exc:
            return self._send_json(409, {"error": str(exc)})
        except Exception as exc:                                # noqa: BLE001
            return self._send_json(502, {"error": f"写「面板设置」失败（{type(exc).__name__}: "
                                                  f"{exc}），开关没改，稍后再试"})
        return self._send_json(200, {"enabled": state.enabled,
                                     "changed_at_ms": state.changed_at_ms})

    def _keep_action(self):
        """「老帖继续查」：预览 / 加一篇 / 停一篇。**不发任何付费请求、不写业务表**——
        只写「面板设置」keep.posts 那一格，cron 下一轮 sweep 开跑时读到它。

        * `{"link": 文本, "preview": true}`：只说对上了哪几行，什么都不写；
        * `{"link": 文本}` 或 `{"table_id", "record_id"}`：加；
        * `{"stop": 帖子键}`：停。
        认链接只拿面板手里那份快照对（summary.find_posts），短链不展开。
        """
        keeping = self.deps.keeping
        if keeping is None:
            return self._send_json(400, {"error": "面板没接上「老帖继续查」"})
        if not keeping.enabled:
            return self._send_json(400, {"error": keeping.why_disabled()})
        body = self._read_body()
        if body is None:
            return None
        try:
            payload = json.loads(body or b"{}")
            if not isinstance(payload, dict):
                raise ValueError("要一个 JSON 对象")
        except (ValueError, TypeError) as exc:
            return self._send_json(400, {"error": f"请求体不对：{exc}"})

        if "stop" in payload:
            key = payload.get("stop")
            if not keep_mod.valid_key(key):
                return self._send_json(400, {"error": "要停的是哪一篇没说清楚"})
            try:
                total = keeping.stop(key)
            except feishu.FeishuError as exc:
                return self._send_json(400, {"error": exc.msg})
            except Exception as exc:                            # noqa: BLE001
                return self._send_json(500, {"error": f"写「面板设置」失败（{type(exc).__name__}），"
                                                      "名单没改，稍后再试"})
            self.deps.cache.refresh()
            return self._send_json(200, {"ok": True, "stopped": key, "total": total,
                                         "max": keep_mod.MAX_POSTS})

        link = payload.get("link")
        table_id, record_id = payload.get("table_id"), payload.get("record_id")
        if link is not None:
            if not isinstance(link, str) or not link.strip():
                return self._send_json(400, {"error": "贴一条帖子链接"})
            if len(link) > 2000:
                return self._send_json(400, {"error": "太长了，贴一条帖子链接就行"})
        elif not (isinstance(table_id, str) and _ID_RE.fullmatch(table_id)
                  and isinstance(record_id, str) and _ID_RE.fullmatch(record_id)):
            return self._send_json(400, {"error": "要 link，或者 table_id + record_id"})
        overview, _, _ = self.deps.cache.view()
        if overview is None:
            return self._send_json(409, {"error": "监控数据还未就绪"})
        if link is not None:
            found = summary.find_posts(overview, link)
            if found is None:
                return self._send_json(400, {"error": "认不出是小红书或抖音的链接"})
        else:
            project = next((p for p in overview.projects if p.table_id == table_id), None)
            if project is not None and (project.error or project.incomplete):
                return self._send_json(409, {
                    "error": "项目暂时读取未完成（当前仅只读展示上次快照），请等恢复完整后再试"})
            found = summary.find_record(overview, table_id, record_id)
            if found is not None and not found.keys:
                return self._send_json(404, {
                    "error": "这一行的链接认不出是小红书或抖音的哪一篇，加不了"})
        if found is None or not found.matches:
            if found is not None and found.unmonitored:
                where = "」「".join(found.unmonitored)
                return self._send_json(409, {
                    "error": f"这一篇在「{where}」里，但没勾「是否巡查」：先在飞书里勾上再来"})
            return self._send_json(404, {
                "error": "面板在管的表里没有这条链接。短链请贴表里那一格原样的链接，"
                         "或贴带作品 ID 的完整链接；刚加的行等一分钟或点「重新取数」再试"})
        key, aka = found.key_and_aka()
        if payload.get("preview"):
            return self._send_json(200, {
                "ok": True, "preview": True, "key": key,
                "matches": [{"project": m.project, "label": m.label,
                             "past_line": m.past_line, "archive_days": m.archive_days,
                             "interval_hours": m.interval_hours} for m in found.matches],
                "confirm": _keep_confirm_text(found)})
        try:
            existed, at_ms, total = keeping.add(key, aka)
        except keep_mod.Full as exc:
            return self._send_json(409, {"error": f"{exc}，先停掉不用再查的"})
        except feishu.FeishuError as exc:
            return self._send_json(400, {"error": exc.msg})
        except Exception as exc:                                # noqa: BLE001
            return self._send_json(500, {"error": f"写「面板设置」失败（{type(exc).__name__}），"
                                                  "名单没改，稍后再试"})
        self.deps.cache.refresh()
        return self._send_json(200, {"ok": True, ("already" if existed else "added"): True,
                                     "key": key, "at_ms": at_ms, "total": total,
                                     "max": keep_mod.MAX_POSTS})

    def _report_ai_action(self):
        """按需生成单项目日报草稿。AI 调用是 POST + CSRF，不进入任何轮询。"""
        if self.deps.reports is None:
            return self._send_json(400, {"error": "日报的记录还没地方存，截图发 owner。"})
        if self.deps.report_drafts is None:
            return self._send_json(200, {
                "status": "unavailable", "error": "AI 草稿没开，可人工填写；要开，截图发 owner。",
                "features": "", "competitors": []})
        body = self._read_body()
        if body is None:
            return None
        try:
            payload = json.loads(body or b"{}")
            if not isinstance(payload, dict):
                raise ValueError("请求体必须是 JSON 对象")
            date = payload.get("date") or ""
            table_id = payload.get("table_id") or ""
            force = payload.get("force", False)
            if not isinstance(date, str) or len(date) > 10:
                raise ValueError("date 格式不正确")
            if not isinstance(table_id, str) or not _ID_RE.fullmatch(table_id):
                raise ValueError("请选择一个具体项目")
            if not isinstance(force, bool):
                raise ValueError("force 必须是布尔值")
            overview, _, _ = self.deps.cache.view()
            # 日报快照自己套「已解决」，要原样那份。AI 归纳的「仍有负面的帖子」
            # 含已处理的（和正文那 N 篇同一批），所以也用原样那份。
            result = self.deps.report_drafts.generate(
                overview, date=date, table_id=table_id, force=force)
            return self._send_json(200, result)
        except ValueError as exc:
            return self._send_json(400, {"error": str(exc)})
        except report_ai_mod.ReportAIError as exc:
            return self._send_json(502, {"error": str(exc), "status": "error"})
        except Exception:                                       # noqa: BLE001
            return self._send_json(500, {"error": "AI 草稿生成失败，请稍后重试", "status": "error"})

    # —— 登录 ——
    def _do_login(self):
        source = self._client_key()
        if self.deps.throttle.blocked(source):
            return self._send_html(
                429, self._login_html(LOGIN_BLOCKED))
        body = self._read_body()
        if body is None:
            return None
        form = parse_qs(body.decode("utf-8", "replace"))
        password = (form.get("password") or [""])[0]
        # 登录后回哪一页：只认 LOGIN_TARGETS 里的常量，别的一律回工作台首页 /（不做开放跳转）。
        asked = (form.get("next") or [""])[0]
        target = next((t for t in LOGIN_TARGETS if t == asked), "/")
        if not check_password(self.deps.config, password):
            self.deps.throttle.record_failure(source)
            self.log_message("登录失败")
            return self._send_html(401, self._login_html(LOGIN_WRONG, next_path=target))
        self.deps.throttle.clear(source)
        token = issue_session(self.deps.config)
        self.send_response(303)
        self.send_header("Location", target)
        self.send_header(
            "Set-Cookie",
            f"{COOKIE_NAME}={token}; Max-Age={SESSION_TTL_SECONDS}; "
            f"{self._cookie_flags()}")
        self.send_header("Content-Length", "0")
        self.end_headers()
        return None

    def _portal_title(self) -> str:
        return getattr(self.deps.config, "portal_title", "") or panel_view.PORTAL_TITLE

    def _login_html(self, message: str, *, next_path: str = "") -> str:
        """登录页（大标题是工作台首页的标题）。`next_path` 只放 LOGIN_TARGETS 里的常量。"""
        return self.deps.render_login(message, next_path=next_path, title=self._portal_title())

    def _cookie_flags(self) -> str:
        """会话 Cookie 的属性。

        `Secure` 在生产上必须有：Railway 的边缘是 HTTPS，没有它 Cookie 会
        在任何一次降级到明文的请求里裸奔。但本地开发是 `http://localhost:8080`，
        带了 `Secure` 就永远登不进去。

        所以只在**能确定是明文的 localhost** 时才去掉它——判断不出来就照加，
        失败方向是「更严」而不是「更松」。
        """
        proto = (self.headers.get("X-Forwarded-Proto") or "").strip().lower()
        host = (self.headers.get("Host") or "").split(":")[0].strip().lower()
        local = host in ("localhost", "127.0.0.1", "::1", "[::1]")
        plain = proto in ("", "http")
        secure = "" if (local and plain) else " Secure;"
        return f"Path=/;{secure} HttpOnly; SameSite=Strict"

    def _client_key(self) -> str:
        """限速的分桶键。

        先认 X-Real-IP（边缘代理自己写的），再认 X-Forwarded-For 的**最右边**一段
        ——那一段是离我们最近的那一跳代理追加的，客户端改不了；最左边那段是客户端
        自己就能塞进请求头的，拿它分桶等于让攻击者每次换个桶，限速形同虚设。
        都没有就用 TCP 对端地址。

        同名头出现不止一行时取**最后一行**（X-Forwarded-For 是把各行拼起来再取最右边
        一段）。Railway 文档只说边缘会带 X-Real-IP，没说客户端自己带了一行时边缘是
        覆盖还是再加一行；取最后一行，两种做法下拿到的都是边缘写的那行。
        `self.headers.get` 只给第一行，边缘是追加的话那正好是客户端写的那行。

        判断错了的两个方向：
        - 换了平台、边缘不写这两个头：退到客户端能伪造的值，限速变松。桶数有上界
          （见 LoginThrottle），最坏是限速失效，不会变成内存耗尽。
        - 键变成某一层代理的地址，全员共用一个桶：任何人连错 LOGIN_MAX_FAILURES 次
          就把整个团队锁在门外 LOGIN_WINDOW_SECONDS 秒，正是 LoginThrottle 说不做的
          全局锁定。会这样的三种情况：① 请求里根本没有 X-Real-IP（不在 Railway 上），
          又有内网代理往 X-Forwarded-For 最右边追加自己的地址；② 边缘和应用之间的
          内网代理把 X-Real-IP 重设成它看到的对端（比如 nginx 的
          `proxy_set_header X-Real-IP $remote_addr`，写进去的是边缘的地址）——这种
          代理要把边缘写的 X-Real-IP 原样传下去，不要重设；③ 在 Railway 边缘前面再挂
          CDN 或别的代理：边缘写的 X-Real-IP 就是那层的出口地址，配置救不回来，
          得改这里的代码，改认那层自己写的客户端 IP 头。
        - X-Real-IP 被某一跳合并成一行逗号分隔的值时，整串会被当成键（客户端能在
          前面塞值）；Railway 边缘没见过这样做，换平台时再核。
        """
        reals = self.headers.get_all("X-Real-IP") or []
        real = reals[-1].strip() if reals else ""
        if real:
            return real[:64]
        forwarded = ",".join(self.headers.get_all("X-Forwarded-For") or [])
        hops = [h.strip() for h in forwarded.split(",") if h.strip()]
        last = hops[-1] if hops else ""
        return (last or self.client_address[0] or "?")[:64]

    # —— 会话 ——
    def _authed(self) -> bool:
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE_NAME:
                ok = valid_session(self.deps.config, value.strip())
                if ok and not self._polling():
                    # 登录后的请求都算「有人在看」，后台取数照常（见 Cache）。页面
                    # 自己定时拉的不算：开着不动的标签页不能让后台整夜整表读。
                    self.deps.cache.touch()
                return ok
        return False

    def _polling(self) -> bool:
        """页面定时器发的请求（X-Panel-Poll: 1），不是人点的。"""
        headers = getattr(self, "headers", None)
        return headers is not None and headers.get("X-Panel-Poll") == "1"

    def _cached_view(self):
        """定时轮询只拿现成的快照，不记「有人在看」、不叫醒停下的后台取数。"""
        return self.deps.cache.snapshot() if self._polling() else self.deps.cache.view()

    def _session_token(self) -> str:
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE_NAME:
                return value.strip()
        return ""

    def _csrf_ok(self) -> bool:
        session = self._session_token()
        if not session:
            return False
        sent = (self.headers.get(CSRF_HEADER) or "").strip()
        return bool(sent) and hmac.compare_digest(
            sent, csrf_token(self.deps.config, session))

    # —— 请求体 ——
    def _read_body(self, limit: int = MAX_BODY_BYTES) -> Optional[bytes]:
        """`limit` 只有运营面板上传那一个路由放宽（ops.UPLOAD_BODY_BYTES），别的路由一律 MAX_BODY_BYTES。"""
        raw = self.headers.get("Content-Length")
        if raw is None:
            self._send(411, b"need Content-Length", "text/plain; charset=utf-8")
            return None
        try:
            length = int(raw)
        except ValueError:
            self._send(400, b"bad Content-Length", "text/plain; charset=utf-8")
            return None
        if length < 0 or length > limit:
            # 先拒再读。读了再判等于已经把内存吃进去了。
            self._send(413, b"body too large", "text/plain; charset=utf-8")
            return None
        return self.rfile.read(length)

    # —— 响应 ——
    def _send(self, status: int, body: bytes, content_type: str, *,
              cache: str = "no-store", download: str = "") -> None:
        self.send_response(status)
        # 响应头全部是写死的常量：send_header 不校验 CRLF，
        # 任何把用户输入放进头里的路径都是头注入。`cache` 也只会是常量
        # （默认 no-store；只有带哈希的字体文件用 panel_fonts.CACHE_CONTROL）。
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", cache)
        if download:
            # 导出文件名是服务端拼的（看板 / 数据大库 + 日期），只放 ASCII 的字母数字和 ._-：
            # 不是那几样就不带这个头（宁可浏览器自己起名，也不往头里放别的东西）。
            if re.fullmatch(r"[A-Za-z0-9._-]{1,80}", download):
                self.send_header("Content-Disposition", f'attachment; filename="{download}"')
        self.send_header(
            "Content-Security-Policy",
            # connect-src 少了这一条，fetch() 会退到 default-src 'none'，
            # 于是页面上每一个 fetch 都被**浏览器**拦下，显示
            # `TypeError: Failed to fetch`——项目列表、加表、体检、新建、
            # 重新取数、勾排队刷新，全都点不动，而服务端一切正常、
            # 请求根本没发出去。CSP 只有真浏览器认，urllib 测试看不见它。
            # font-src 'self'：面板自带的字体从自己的 /fonts/ 路由来（panel_fonts），
            # 不放开任何外部来源。
            "default-src 'none'; connect-src 'self'; style-src 'unsafe-inline'; "
            "script-src 'unsafe-inline'; img-src data:; font-src 'self'; form-action 'self'; "
            "base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_html(self, status: int, html: str) -> None:
        self._send(status, html.encode("utf-8"), "text/html; charset=utf-8")

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    # —— 页面数据 ——
    def _view(self):
        """缓存里那份快照，按「已解决」收掉该收的行、再按条数上限截（顺序见
        summary.for_display）。缓存里的那份不动。"""
        overview, error, fetched_at = self._cached_view()
        if overview is not None:
            resolutions = self.deps.resolutions
            resolved = resolutions.snapshot() if resolutions is not None else {}
            overview = summary.for_display(overview, resolved,
                                           self.deps.settings or Settings())
            # 对外视图露了名单以外的列：并进卡片的体检。**只在这里并**——日报正文、
            # 策略面板、看板走 _cached_view()，看不到这几行（交付材料 22 §七：只在内部报）。
            if self.deps.brand_views is not None:
                overview = self.deps.brand_views.annotate(overview)
        return overview, error, fetched_at

    def _monitor_context(self, overview) -> dict:
        """监控面板待办用的项目背景：从「项目要事」内存快照里取每个项目最新方向 / 知识，0 额外请求、不抛。"""
        try:
            if overview is None:
                return {}
            feed = getattr(self.deps, "manual", None)
            notes_view = getattr(feed, "notes_view", None)
            if not callable(notes_view):
                return {}
            labels = [p.label for p in getattr(overview, "projects", ()) or ()]
            closed = list(getattr(overview, "disabled_tables", None) or [])
            return direction_notes.monitor_context(notes_view(), labels, int(time.time() * 1000),
                                                   closed=closed)
        except Exception as exc:                                # noqa: BLE001
            self.log_message("监控面板项目背景算不出来：%s", type(exc).__name__)
            return {}

    def _page(self) -> str:
        for feed in (self.deps.logs, getattr(self.deps, "table_logs", None), self.deps.balances):
            if feed is not None and feed.enabled:
                feed.prime()
        overview, error, fetched_at = self._view()
        runs, log_error = self._runs()
        balances, balance_error = self._balances()
        resolutions = self.deps.resolutions
        sb = self.deps.standby
        return self.deps.render_page(
            overview=overview, error=error, fetched_at=fetched_at,
            config=self.deps.config, runs=runs, log_error=log_error,
            balances=balances, balance_error=balance_error,
            runway=runway_from_runs(balances, runs),
            outages=self._outages(balances),
            standby=sb.view() if sb is not None else None,
            streak=self._streaks(runs),
            trouble=channels_mod.run_trouble(runs),
            resolvable=bool(resolutions and resolutions.enabled),
            keep_enabled=bool(self.deps.keeping and self.deps.keeping.enabled),
            risk_tag=(self.deps.settings or Settings()).tags.risk,
            csrf=csrf_token(self.deps.config, self._session_token()),
            project_context=self._monitor_context(overview),
            **self._search_daily_brief(overview),
            **self._manual_section(overview, paste=self._paste_reminder()))

    def _search_daily_brief(self, overview) -> dict:
        """「搜索可见试跑」上面那一小段「今天的日检拿没拿到页」：只拿日检 Feed 内存里那一份（不等飞书，
        和策略面板同一个 Feed）。没接登记表、骨架页都不摆。"""
        if overview is None or getattr(self.deps, "search_daily", None) is None:
            return {}
        return {"search_daily_html": search_daily_view.monitor_brief(self._search_daily_view())}

    def _manual_section(self, overview, paste: str = "") -> dict:
        """「搜索指数（每周一贴）」那一块：只拿 Feed 内存里那一份（不等飞书）。没接登记表也摆出来，
        说一句没开。概览还没读出来（骨架页）就不摆。`paste`：标题下面那一两行「今天该补：… 补贴 … 的指数」「之后要补：…」
        （`_paste_reminder` 拼好的 HTML，没有是空串）。"""
        if overview is None:
            return {}
        # getattr：只测渲染的用例拿一个只带几样东西的 deps 来调 _page。
        feed = getattr(self.deps, "manual", None)
        projects = getattr(self.deps, "projects", None)
        if feed is None and (projects is None or projects.enabled):
            # 没有 Feed 只有一种正经情况：登记表没配（serve() 只在接上登记表时建 Feed）。
            # 配了却没给 Feed 的是只测别的东西的用例，不摆这一块。
            return {}
        # 停用了的表（整个项目结案）也交过去：只属于它们的代号，表里那些行是对的历史，不算要改。
        snapshot = feed.view() if feed is not None else None
        labels = [p.label for p in overview.projects]
        feishu_base = getattr(self.deps.config, "feishu_base", "")
        now_ms = int(time.time() * 1000)
        closed = list(getattr(overview, "disabled_tables", None) or [])
        html, count = period_view.monitor_section(snapshot, None, labels, feishu_base=feishu_base,
                                                  now_ms=now_ms, closed=closed, paste=paste)
        # 「项目要事」（飞轮更新第 1 步）：接在后面，同一个 Feed 后台读的那一份；侧栏的数不算它。
        # getattr：只测渲染的用例拿的是只带 view() 的假 Feed，那时不摆这一小块。
        notes_view = getattr(feed, "notes_view", None)
        if callable(notes_view):
            html += period_view.notes_section(snapshot, notes_view(), labels, feishu_base=feishu_base,
                                              now_ms=now_ms, closed=closed)
        return {"manual_html": html, "manual_count": count}

    def _paste_reminder(self) -> str:
        """监控面板「搜索指数（每周一贴）」标题下面那一句（飞轮更新第 9 步）：有搜索指数的项目出现起量组、组的
        起点 a 到 a+2 有哪天还没贴，就说「今天该补：DEMO 12-14 中午后补贴 12-11～12-13 的指数」（以后才该补的写「之后要补：…」）；补上了就不再提。
        数照策略页块③那一路算（_strategy_board → _this_period → _by_direction → _after_burst）：同一份面板缓存、
        Feed 内存里同一份搜索指数表和执行期，不另读飞书、不加新的读。没接登记表、概览还没读出来、块②块③算不出来
        都是空串；出错只记类名。策略页不放这一句（三个面板各管各的）。"""
        if getattr(self.deps, "manual", None) is None:
            return ""
        try:
            board, _error, _fetched_at, overview = self._strategy_board()
            if board is None:
                return ""
            post_cache = {}
            result, failed = self._this_period(board, overview, post_cache)
            if failed or result is None:
                return ""
            by_direction, _ = self._by_direction(board, overview, self._read_periods(result), post_cache)
            after, failed = self._after_burst(board, overview, result, by_direction)
            if failed:
                return ""
            return period_view.paste_note(after, period_check.beijing_today(board.as_of_ms))
        except Exception as exc:                                # noqa: BLE001
            self.log_message("「监控投流补贴指数」那一句算不出来：%s", type(exc).__name__)
            return ""

    def _notes_snapshot(self):
        """「项目要事」Feed 内存里那一份（manual_numbers.Feed.notes_view()，从不等飞书）：「复制汇报」里
        「7 天内要到的节点」那一行用（飞轮更新第 8 步）。没接登记表、只带 view() 的假 Feed、拿不到 = None。"""
        notes_view = getattr(getattr(self.deps, "manual", None), "notes_view", None)
        if not callable(notes_view):
            return None
        try:
            return notes_view()
        except Exception as exc:                                # noqa: BLE001
            self.log_message("「项目要事」那一份拿不到：%s", type(exc).__name__)
            return None

    def _strategy_board(self):
        """策略面板要的东西：就是监控面板那份缓存（_cached_view），换个方式摆。不另读飞书、
        不写任何东西；不套「已解决」（那是待办列表的事，这一页数的是表里此刻的值）。
        项目条「比上次结算新出现」用 PeriodCloses 内存里那份上一次结算的名单（get_flags 只看内存，
        不为它等飞书）；面板没接结算记录（没配登记表）就不传，页面写待核实。
        回 (board, 读飞书的错, 读到的时刻, overview)：overview 是同一份缓存，「这一期做出来没有」拿它现算发帖数。"""
        overview, error, fetched_at = self._cached_view()
        if overview is None:
            return None, error, fetched_at, None
        from . import daily_report
        now = datetime.now(timezone.utc)
        now_ms = int(now.timestamp() * 1000)
        closes = self.deps.reports.closes if self.deps.reports is not None else None
        last = None
        if closes is not None:
            at = daily_report.last_close_ms(now_ms)
            records = {p.table_id: closes.get_flags(p.table_id, at) for p in overview.projects}
            last = strategy_mod.LastClose(
                at_ms=at, records={k: v for k, v in records.items() if v is not None},
                settling=closes.settling(at, now_ms))
        board = strategy_mod.build(overview, self.deps.settings or Settings(), now=now,
                                   last_close=last)
        return board, error, fetched_at, overview

    def _this_period(self, board, overview, post_cache=None):
        """「这一期做出来没有」：(period_check.Result 或 None, 出错时的类名)。只拿 Feed 内存里那一份
        （manual_numbers.Feed.view()：执行期、表里的行都是后台读的，打开页面不等飞书），网址里的 `vs`
        照页面那样解析（加了不存）。没接登记表 = (None, "")；出错只记类名，不带值。"""
        feed = getattr(self.deps, "manual", None)
        if feed is None or board is None:
            return None, ""
        try:
            vs = parse_qs(urlparse(self.path).query)
            result = period_check.build(overview, self.deps.settings or Settings(), board.projects,
                                        feed.view(), vs, now_ms=board.as_of_ms, post_cache=post_cache)
            return result, ""
        except Exception as exc:                                # noqa: BLE001
            name = type(exc).__name__
            self.log_message("「这一期做出来没有」算不出来：%s", name)
            return None, name

    @staticmethod
    def _read_periods(result) -> Optional[dict]:
        """「这一期做出来没有」那一份里的执行期（Feed 后台读的那一格，页面不等飞书）；一次都还没读成
        （没接登记表、还在读第一遍、算不出来）= None。「自己查（数据大库）」和块④「各方向这一期怎么样？」用它。"""
        if result is not None and result.read_at_ms is not None:
            return result.periods
        return None

    def _by_direction(self, board, overview, periods, post_cache=None):
        """块④「各方向这一期怎么样？」：(directions.Result 或 None, 出错时的类名)。就是策略面板那份缓存
        （overview）现算，执行期用和「自己查」同一份（periods，None = 还没读到），不另读飞书。出错只记类名。"""
        if board is None:
            return None, ""
        try:
            return directions.build(overview, self.deps.settings or Settings(), board.projects, periods,
                                    now_ms=board.as_of_ms, post_cache=post_cache), ""
        except Exception as exc:                                # noqa: BLE001
            name = type(exc).__name__
            self.log_message("「各方向这一期怎么样」算不出来：%s", name)
            return None, name

    def _after_burst(self, board, overview, this_period, by_direction):
        """块③「爆帖之后搜索动没动？」：(after_burst.Result 或 None, 出错时的类名)。搜索指数用块②已经算好的那一份
        （this_period，None = 没接登记表或块②没算出来），爆帖、产品帖用块④那一份（by_direction，None = 块④没算出来），
        投流记录、表里有哪些列用面板缓存（overview）；都是这一刻已经在内存里的，不另读飞书。出错只记类名。"""
        if board is None:
            return None, ""
        try:
            return after_burst.build(this_period, by_direction, overview, self.deps.settings or Settings()), ""
        except Exception as exc:                                # noqa: BLE001
            name = type(exc).__name__
            self.log_message("「爆帖之后搜索动没动」算不出来：%s", name)
            return None, name

    def _rising(self, board, by_direction, periods):
        """块①「近 3 天有没有冒头的帖？」：(rising.Result 或 None, 出错时的类名)。帖子就是策略面板清单②那一份
        （board.new_posts）；各方向本期的数用块④已经算好的那一份（by_direction，None = 块④没算出来，那半句不说），
        不再算一遍；执行期（判同一个代号的老表要不要单独摆）也是块④那一份。不另读飞书，出错只记类名。"""
        if board is None:
            return None, ""
        try:
            return rising.build(board, self.deps.settings or Settings(), by_direction,
                                now_ms=board.as_of_ms, periods=periods), ""
        except Exception as exc:                                # noqa: BLE001
            name = type(exc).__name__
            self.log_message("「近 %d 天有没有冒头的帖」算不出来：%s", rising.window_days(), name)
            return None, name

    def _milestones(self, board, overview, periods):
        """「项目要事」那几处：(milestones.Result 或 None, direction_notes.Result 或 None, 出错时的类名)。
        节点和指标（飞轮更新第 2 步）先算；方向、知识、发现（第 3 步）接着用同一份（同一次解析、同一个「今天」）。
        表那一份是 Feed 后台读的（notes_view，和搜索指数同一趟），执行期和「自己查」同一份（periods，None = 还没读到），
        篇数、爆贴这些用面板缓存（overview）现算；都是这一刻已经在内存里的，不另读飞书。没接登记表、只带 view() 的
        假 Feed = (None, None, "")；表没建是 state=off（页面一个字不多）。出错只记类名，不带表里的字。"""
        notes_view = getattr(getattr(self.deps, "manual", None), "notes_view", None)
        if board is None or not callable(notes_view):
            return None, None, ""
        try:
            found = milestones.build(notes_view(), overview, self.deps.settings or Settings(), board.projects,
                                     periods, now_ms=board.as_of_ms)
            return found, direction_notes.build(found), ""
        except Exception as exc:                                # noqa: BLE001
            name = type(exc).__name__
            self.log_message("「项目要事」那几处算不出来：%s", name)
            return None, None, name

    def _summary_block(self, question: str, failed: str, lines, result) -> tuple:
        """页头「复制小结」里的一块（PR-5b）：(这一块的问题, [(项目名, 那一句)])，用这一块自己的 summary_lines、
        和页面上那一块同一份结果，句子不另拼。页面上这一块是「没算出来」那一句（failed 有类名）= (问题, None)；
        summary_lines 自己出错也当没算出来，日志只打类名。"""
        if failed:
            return question, None
        try:
            return question, lines(result)
        except Exception as exc:                                # noqa: BLE001
            self.log_message("「复制小结」里「%s」那几行拼不出来：%s", question, type(exc).__name__)
            return question, None

    def _strategy_page(self) -> str:
        # 不带 CSRF 令牌：这一页只看不改，脚本不发请求；「退出」是普通表单，不要这个头。
        board, error, fetched_at, overview = self._strategy_board()
        # 「这一期做出来没有」那一块、页头「搜索指数填到 …」、第一句里「执行期 … 结束了」：流量看板读出来以后才有。
        # 「自己查（数据大库）」的「本期」也用同一份执行期（Feed 后台读的那一格，页面不等飞书）；一次都还没读成
        # （没接登记表、还在读第一遍、算不出来）= None，那一块都按最近 30 天、说一句执行期还没读到。
        # 块④「各方向这一期怎么样？」也用这一份（每次刷新跟着面板缓存重算）。块①「近 3 天有没有冒头的帖？」用块④
        # 算好的那一份（同一个结果传两处，不再算一遍）。块③「爆帖之后搜索动没动？」用块②、块④算好的那两份；
        # 块④产品方向那张卡上「发在爆帖起量后 2 天内」那一行是块③的数，所以块③先算、块④后拼。块②图上的小三角
        # 是块③分好的组（4c），所以块②的页面也等块③算完再拼；块③没算出来，块②图上只画投流记录的竖线。
        period_html, period_head, ended, periods, direction_html = "", "", (), None, ""
        rising_html, after_html, summary_blocks = "", "", []
        notes_head, notes_note, notes_rows = "", "", None
        notes_fold, notes_comment, notes_summary = "", "", []
        index_head = ""
        if board is not None:
            post_cache = {}
            result, period_failed = self._this_period(board, overview, post_cache)
            if not period_failed:
                period_head = period_view.head_bit(result)
            periods = self._read_periods(result)
            if result is not None:
                try:
                    ended = period_check.ended_recently(board.projects, result.periods,
                                                        board.as_of_ms, tables=overview.projects)
                except Exception as exc:                        # noqa: BLE001
                    self.log_message("执行期刚结束的项目算不出来：%s", type(exc).__name__)
            by_direction, direction_failed = self._by_direction(board, overview, periods, post_cache)
            after, after_failed = self._after_burst(board, overview, result, by_direction)
            # 「项目要事」（飞轮更新第 2、3 步）：块④上面的方向要它，所以在块④之前算。表没建，下面几样都是空的。
            notes, steer, notes_failed = self._milestones(board, overview, periods)
            after_html = (after_burst_view.failed(after_failed) if after_failed
                          else after_burst_view.section(after))
            period_html = (period_view.failed(period_failed) if period_failed
                           else period_view.section(result, surges=after_burst.surges_by_table(after)))
            # 页头「指数异动：…」（飞轮更新第 7 步）：块②那一份、块③那几组（块③没算出来 = None，写「起量组待核实」；
            # 块③那张表帖子没读全、没有起量时间的也写「待核实」，不写 0 组，所以连 grouped_tables 一起给）。
            # 块②没算出来就不说；一个异动都没有是空串，页头一字不变。
            if not period_failed:
                index_head = period_view.index_head(
                    result, surges=None if after_failed else after_burst.surges_by_table(after),
                    known=None if after_failed else after_burst.grouped_tables(after))
            direction_html = (directions_view.failed(direction_failed) if direction_failed
                              else directions_view.section(by_direction, after_burst.products_by_table(after),
                                                           steer.steer if steer is not None else None))
            found, rising_failed = self._rising(board, by_direction, periods)
            rising_html = rising_view.failed(rising_failed) if rising_failed else rising_view.section(found)
            # 页头「复制小结」：照页面顺序 ① ② ③ ④，每块用自己的 summary_lines、和上面同一份结果。
            summary_blocks = [
                self._summary_block(rising_view.title(), rising_failed, rising_view.summary_lines, found),
                self._summary_block(period_view.BLOCK_TITLE, period_failed, period_view.summary_lines, result),
                self._summary_block(after_burst_view.BLOCK_TITLE, after_failed, after_burst_view.summary_lines,
                                    after),
                self._summary_block(directions_view.BLOCK_TITLE, direction_failed, directions_view.summary_lines,
                                    by_direction)]
            # 「项目要事」：页头「14 天内要到的」、项目条下面那一格（进度那一行，加「方向 N 天前 · 知识 N 天前」）、
            # 块④下面的折叠、清单③标题下面的本周方向、「复制小结」那两句。表没建全是空的，页面和以前一字不差。
            notes_head = milestones_view.head(notes, bool(notes_failed))
            notes_note = milestones_view.strip_note(notes)
            notes_rows = milestones_view.progress_rows(notes, direction_notes_view.strip_lines(steer))
            notes_fold = direction_notes_view.recent_fold(steer)
            notes_comment = direction_notes_view.comment_lines(steer)
            notes_summary = direction_notes_view.summary_lines(notes, steer, bool(notes_failed))
        return panel_view.strategy_page(
            board=board, error=error, fetched_at=fetched_at,
            settings=self.deps.settings or Settings(),
            search_daily_html=search_daily_view.section(self._search_daily_view()),
            period_html=period_html, period_head=period_head, ended=ended, periods=periods,
            direction_html=direction_html, by_direction=by_direction,
            rising_html=rising_html, after_html=after_html,
            summary_blocks=summary_blocks, notes_head=notes_head, notes_note=notes_note,
            notes_rows=notes_rows, notes_fold=notes_fold, notes_comment=notes_comment,
            notes_summary=notes_summary, index_head=index_head)

    def _search_daily_view(self) -> Optional[dict]:
        """日检结果（只拿内存里那一份，不等飞书）。None = 没接登记表。"""
        feed = self.deps.search_daily
        return feed.view() if feed is not None else None

    def _strategy_payload(self) -> dict:
        board, error, fetched_at, overview = self._strategy_board()
        payload = strategy_mod.board_json(board) if board is not None else {
            "as_of_ms": None, "close_ms": None, "close_settling": False, "projects": [],
            "others": [], "quiet": [], "live": [], "archived": [],
            "new_post_hours": strategy_mod.NEW_POST_HOURS, "writer_column": False, "new_posts": [],
            "comments": [], "comment_archived": 0, "comment_gaps": [], "dropped": [],
            "dropped_archived": [], "drop_gaps": [], "drop_preview": strategy_mod.DROP_PREVIEW}
        # 先日检、再「这一期」（两样都可能在后台排一趟读，顺序照旧）；块④用「这一期」那一份执行期，不另算一遍；
        # 块①用块④算好的那一份（只算一次，两处都用它）。
        search_daily = self._search_daily_view()
        post_cache = {}
        period = self._this_period(board, overview, post_cache)
        periods = self._read_periods(period[0])
        by_direction = self._by_direction(board, overview, periods, post_cache)
        out = {"error": error, "fetched_at": fetched_at, **payload,
               "freshness": strategy_mod.freshness_json(board, self.deps.settings or Settings()),
               "search_daily": search_daily,
               "this_period": self._this_period_json(board, overview, period),
               "by_direction": self._by_direction_json(board, overview, periods, by_direction),
               "rising": self._rising_json(board, by_direction[0], periods),
               "after_burst": self._after_burst_json(board, overview, period[0], by_direction[0])}
        self._notes_json(out, board, overview, periods)
        self._index_marks_json(out, period)
        return out

    def _index_marks_json(self, out: dict, period) -> None:
        """/api/strategy 的 `index_marks`（飞轮更新第 7 步，键见 index_marks.as_json）：块②那一份里至少一张表有搜索指数
        异动才加这个键，{table_id: {spikes, drop}}，只有日子和数。没有异动、块②没算出来、拼不出来（日志只记类名）都不加，
        回包和加它以前一字不差。`period` 是已经算好的 _this_period 那一对。"""
        result, failed = period
        if failed or result is None:
            return
        try:
            marks = index_marks.as_json(result)
        except Exception as exc:                                # noqa: BLE001
            self.log_message("/api/strategy index_marks 拼不出来：%s", type(exc).__name__)
            return
        if marks:
            out["index_marks"] = marks

    def _notes_json(self, out: dict, board, overview, periods) -> None:
        """「项目要事」：表建了才加键——`notes_head`、项目条每个项目一个 `progress`（这一行下面没摆进度是 null；
        飞轮更新第 2 步）、`notes_directions`（每个代号最近一条方向和上一条、方向和知识几天前）、`notes_recent`
        （最近 14 天的发现和知识；第 3 步）。表没建、没接登记表一个键都不加，回包和加它以前一字不差。别的键不动。"""
        found, steer, failed = self._milestones(board, overview, periods)
        try:
            head = milestones.head_json(found, bool(failed))
            if head is None:
                return
            progress = found.progress if found is not None and found.state == milestones.READY else {}
            lines = [dict(line, progress=milestones.progress_json(progress.get(line.get("table_id"))))
                     for line in out.get("projects") or []]
            directions_out, recent = direction_notes.directions_json(steer), direction_notes.recent_json(steer)
        except Exception as exc:                                # noqa: BLE001
            self.log_message("/api/strategy notes_head 拼不出来：%s", type(exc).__name__)
            head, lines = milestones.head_json(None, True), [dict(line, progress=None)
                                                              for line in out.get("projects") or []]
            directions_out, recent = direction_notes.directions_json(None), direction_notes.recent_json(None)
        out["notes_head"] = head
        out["projects"] = lines
        out["notes_directions"] = directions_out
        out["notes_recent"] = recent

    def _after_burst_json(self, board, overview, this_period, by_direction) -> Optional[list]:
        """/api/strategy 的 `after_burst`（键见 after_burst.as_json）：一个项目一条，只有数和日子。流量看板还没读出来、
        块②一条搜索指数都没有 = []；算不出来 = null（日志只记类名）。"""
        result, failed = self._after_burst(board, overview, this_period, by_direction)
        if failed:
            return None
        try:
            return after_burst.as_json(result)
        except Exception as exc:                                # noqa: BLE001
            self.log_message("/api/strategy after_burst 拼不出来：%s", type(exc).__name__)
            return None

    def _rising_json(self, board, by_direction, periods) -> Optional[list]:
        """/api/strategy 的 `rising`（键见 rising.as_json）：一个项目一条。流量看板还没读出来 = []；
        算不出来 = null（日志只记类名）。`by_direction` 是块④已经算好的那一份（None = 块④没算出来）。"""
        result, failed = self._rising(board, by_direction, periods)
        if failed:
            return None
        try:
            return rising.as_json(result)
        except Exception as exc:                                # noqa: BLE001
            self.log_message("/api/strategy rising 拼不出来：%s", type(exc).__name__)
            return None

    def _by_direction_json(self, board, overview, periods, computed=None) -> Optional[list]:
        """/api/strategy 的 `by_direction`（键见 directions.as_json）：一个项目一条。流量看板还没读出来 = []；
        算不出来 = null（日志只记类名）。`computed` = 已经算好的 _by_direction 那一对（不给就现算）。"""
        result, failed = computed if computed is not None else self._by_direction(board, overview, periods)
        if failed:
            return None
        try:
            return directions.as_json(result)
        except Exception as exc:                                # noqa: BLE001
            self.log_message("/api/strategy by_direction 拼不出来：%s", type(exc).__name__)
            return None

    def _this_period_json(self, board, overview, period=None) -> Optional[dict]:
        """/api/strategy 的 `this_period`（键见 period_check.as_json）。没接登记表、流量看板还没读出来 = null；
        算不出来时 table 写 "failed"、read_error 写类名，别的键照摆（空）。`period` = 已经算好的
        _this_period 那一对（不给就现算）。"""
        result, failed = period if period is not None else self._this_period(board, overview)
        if failed:
            now_ms = board.as_of_ms
            result = period_check.Result(state="failed", now_ms=now_ms,
                                         today=period_check.beijing_today(now_ms),
                                         expected=period_check.expected_to(now_ms), read_error=failed)
        try:
            return period_check.as_json(result)
        except Exception as exc:                                # noqa: BLE001
            self.log_message("/api/strategy this_period 拼不出来：%s", type(exc).__name__)
            return None

    # —— 流量看板 / 数据大库（board.py）——
    def _board_periods(self) -> tuple[Any, str]:
        """(「面板设置」board.periods 那一格, 读不到的原因)。没接登记表 = 空、不说原因。"""
        holder = self.deps.board_periods
        return holder.raw() if holder is not None else ({}, "")

    def _board_state(self):
        """(BoardQuery, 看不懂的筛选条件, Board 或 None, 读飞书的错, 读到的时刻, 存着的执行期那一格,
        读执行期的错)。和策略面板一样用 _cached_view：不套「已解决」，数的是表里此刻的值。时间范围默认
        按各项目自己的执行期（没设的看最近 30 天），查询串里写了时间就所有项目按同一段。"""
        query, problems = board_mod.parse_board_query(parse_qs(urlparse(self.path).query))
        raw, periods_error = self._board_periods()
        overview, error, fetched_at = self._cached_view()
        if overview is None:
            return query, problems, None, error, fetched_at, raw, periods_error
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        board = board_mod.build(overview, self.deps.settings or Settings(), query, now_ms=now_ms,
                                periods=board_mod.stored_periods(raw))
        return query, problems, board, error, fetched_at, raw, periods_error

    def _board_page(self) -> str:
        query, problems, board, error, fetched_at, raw, periods_error = self._board_state()
        editable = self.deps.board_periods is not None and self.deps.board_periods.enabled
        return panel_view.board_page(
            query=query, problems=problems, board=board, error=error, fetched_at=fetched_at,
            settings=self.deps.settings or Settings(),
            periods_base=board_mod.stored_at(raw), periods_error=periods_error,
            editable=editable,
            csrf=csrf_token(self.deps.config, self._session_token()) if editable else "",
            via=self._via())

    def _via(self) -> str:
        """流量看板、数据大库是不是从策略面板点进来的（via=strategy，board.parse_via）：只换顶栏、带着链接，不碰取数。"""
        return board_mod.parse_via(parse_qs(urlparse(self.path).query))

    def _board_periods_action(self):
        """存流量看板的执行期。**不发任何付费请求**，只写「面板设置」那一格。"""
        holder = self.deps.board_periods
        if holder is None:
            return self._send_json(400, {"error": "面板没接上执行期设置"})
        overview, error, _ = self._cached_view()
        if overview is None:
            return self._send_json(503, {"error": error or "面板还在第一次读表，稍后再存"})
        body = self._read_body()
        if body is None:
            return None
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            return self._send_json(400, {"error": "请求体不是 JSON"})
        try:
            value = holder.save(payload, overview)
        except board_mod.Conflict as exc:
            return self._send_json(409, {"error": str(exc)})
        except (PermissionError, ValueError) as exc:
            return self._send_json(400, {"error": str(exc)})
        except Exception as exc:                                # noqa: BLE001
            self.log_message("存执行期失败：%s", exc)
            return self._send_json(502, {"error": f"写「面板设置」失败（{type(exc).__name__}），"
                                                  "执行期没存上，稍后再试"})
        return self._send_json(200, {"ok": True, "stored_at": value.get("at"),
                                     "periods": value.get("periods", {})})

    def _data_query(self):
        query, problems = board_mod.parse_query(parse_qs(urlparse(self.path).query))
        overview, error, fetched_at = self._cached_view()
        if overview is None:
            return query, problems, None, error, fetched_at
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        found = board_mod.search(overview, self.deps.settings or Settings(), query, now_ms=now_ms)
        return query, problems, found, error, fetched_at

    def _data_page(self) -> str:
        query, problems, found, error, fetched_at = self._data_query()
        return panel_view.data_page(query=query, problems=problems, found=found, error=error,
                                    fetched_at=fetched_at, settings=self.deps.settings or Settings(),
                                    via=self._via())

    def _board_export(self, path: str):
        settings = self.deps.settings or Settings()
        day = datetime.now(board_mod.SHANGHAI).strftime("%Y%m%d")
        if path in ("/api/board", BOARD_PATH + ".csv"):
            _query, problems, board, error, fetched_at, _raw, periods_error = self._board_state()
            if path == "/api/board":
                return self._send_json(200, {
                    "error": error, "fetched_at": fetched_at, "problems": problems,
                    "periods_error": periods_error,
                    **(board_mod.board_json(board, settings) if board is not None else {})})
            if board is None:
                return self._send_json(503, {"error": error or "面板还在第一次读表，稍后再导出"})
            return self._send(200, board_mod.board_csv(board, settings).encode("utf-8"),
                              "text/csv; charset=utf-8", download=f"board-{day}.csv")
        query, problems, found, error, fetched_at = self._data_query()
        if path == "/api/data":
            return self._send_json(200, {
                "error": error, "fetched_at": fetched_at, "problems": problems,
                "query": board_mod.query_params(query),
                "total": len(found.posts) if found is not None else None,
                "posts": ([board_mod.post_json(p) for p in found.posts]
                          if found is not None else [])})
        if found is None:
            return self._send_json(503, {"error": error or "面板还在第一次读表，稍后再导出"})
        return self._send(200, board_mod.data_csv(found.posts).encode("utf-8"),
                          "text/csv; charset=utf-8", download=f"data-{day}.csv")

    # —— 素人发帖明细（people.py）——
    def _people_query(self):
        query, problems = people_mod.parse_query(parse_qs(urlparse(self.path).query))
        overview, error, fetched_at = self._cached_view()
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        if overview is None:
            return query, problems, None, error, fetched_at, now_ms
        found = people_mod.search(overview, self.deps.settings or Settings(), query, now_ms=now_ms)
        return query, problems, found, error, fetched_at, now_ms

    def _people_page(self) -> str:
        query, problems, found, error, fetched_at, now_ms = self._people_query()
        return panel_view.people_page(query=query, problems=problems, found=found, error=error,
                                      fetched_at=fetched_at, now_ms=now_ms)

    # —— 评论维护汇总（/upkeep，2026-12-17 加，见 upkeep.py）——

    def _upkeep_query(self):
        """查询串 → (项目清单, 选的 table_id, 起止日期, 问题, 结果, 现在)。日期写错不读，只说哪里错。"""
        from . import upkeep as upkeep_mod
        query = parse_qs(urlparse(self.path).query)
        first = lambda name: (query.get(name) or [""])[0].strip()[:40]       # noqa: E731
        table_id, problems = first("t"), []
        overview, error, _fetched_at = self._cached_view()
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        listed = [(p.table_id, p.label) for p in overview.projects] if overview is not None else []
        if table_id and overview is not None and table_id not in dict(listed):
            problems.append("选的项目不在当前监控清单里（停用了或者移除了），下面按全部项目算。")
            table_id = ""
        try:
            since = upkeep_mod.parse_day(first("from"), "开始日期")
            until = upkeep_mod.parse_day(first("to"), "结束日期")
            since_ms, until_ms = upkeep_mod.window(since, until)
        except ValueError as exc:
            problems.append(str(exc))
            return listed, table_id, first("from"), first("to"), problems, None, error, now_ms
        if overview is None:
            return listed, table_id, first("from"), first("to"), problems, None, error, now_ms
        if self.deps.upkeep is None:
            found = upkeep_mod.Found(error="没接登记表：「巡检留痕」在登记表 base 里，读不到。截图发 owner。")
        else:
            found = self.deps.upkeep.get(overview, table_id=table_id, since_ms=since_ms, until_ms=until_ms)
        return (listed, table_id, since.isoformat() if since else "", until.isoformat() if until else "",
                problems, found, error, now_ms)

    def _upkeep_page(self) -> str:
        listed, table_id, since, until, problems, found, error, now_ms = self._upkeep_query()
        return panel_view.upkeep_page(projects=listed, table_id=table_id, since=since, until=until,
                                      problems=problems, found=found, error=error, now_ms=now_ms)

    def _upkeep_export(self, path: str):
        from . import upkeep as upkeep_mod
        _listed, _table_id, _since, _until, problems, found, error, now_ms = self._upkeep_query()
        if found is None:
            return self._send_json(503 if not problems else 400,
                                   {"error": "；".join(problems) or error or "面板还在第一次读表，稍后再导出"})
        if found.error:
            return self._send_json(503, {"error": found.error})
        day = datetime.now(board_mod.SHANGHAI).strftime("%Y%m%d")
        if path == UPKEEP_CSV:
            text = upkeep_mod.summary_csv([t for t, _ in found.items], now_ms)
            return self._send(200, text.encode("utf-8"), "text/csv; charset=utf-8",
                              download=f"upkeep-{day}.csv")
        return self._send(200, upkeep_mod.posts_csv(found.items).encode("utf-8"),
                          "text/csv; charset=utf-8", download=f"upkeep-posts-{day}.csv")

    # —— 运营面板（/ops，2026-12-11 加）——

    def _ops_labels(self) -> tuple:
        """面板上的项目名、停用了的表名（同一份缓存，不另读飞书）。概览还没读出来（刚部署 / 重启的头几秒）项目名是
        None（和「面板上确实没有项目」的空表分开），停用的表名是空的。"""
        overview, _, _ = self._cached_view()
        if overview is None:
            return None, []
        return ([p.label for p in overview.projects],
                list(getattr(overview, "disabled_tables", None) or []))

    def _ops_page(self) -> str:
        """一页：表在不在、每个项目五小节。写作台那一份（每个项目对上的写作台代号、写作台的代号表、整理结果）
        在 ops.Ops.desk_view 里一起拿：整理结果每个写作台代号 60 秒内只问一次、代号表 5 分钟一次（ops_desk 的缓存），
        没接上 / 读挂了只那一小节说一句。"""
        feed = self.deps.manual
        labels, closed = self._ops_labels()
        labels_ready = labels is not None
        labels = labels or []
        notes = feed.notes_view() if feed is not None else None
        manual = feed.view() if feed is not None else None
        view = None
        if self.deps.ops is not None and notes is not None and notes.state == "ready" and not notes.missing:
            view = self.deps.ops.desk_view(labels)
        return ops_view.page(notes=notes, manual=manual, labels=labels, closed=closed,
                             now_ms=int(time.time() * 1000), desk=view.statuses if view is not None else None,
                             links=view.links if view is not None else None,
                             desk_codes=view.codes if view is not None else None,
                             desk_denied=view is not None and view.denied,
                             csrf=csrf_token(self.deps.config, self._session_token()),
                             ai_on=self.deps.ops is not None and self.deps.ops.ai is not None,
                             feishu_base=getattr(self.deps.config, "feishu_base", ""),
                             labels_ready=labels_ready)

    def _ops_file(self):
        """`GET /ops/file?record=…&i=…`：换飞书的临时下载地址，302 过去；拿不到就说一句「原文件暂时打不开」。"""
        query = parse_qs(urlparse(self.path).query)
        rid = (query.get("record") or [""])[0]
        try:
            index = int((query.get("i") or ["0"])[0])
        except ValueError:
            index = -1
        url = ""
        if self.deps.ops is not None and rid and index >= 0:
            try:
                url = ops_mod.safe_download_url(self.deps.ops.file_url(rid, index))
            except Exception as exc:                            # noqa: BLE001
                self.log_message("/ops/file 没拿到地址：%s", type(exc).__name__)
        if not url:
            return self._send_html(404, ops_view.file_error_page())
        # Location 是飞书给的地址：ops.safe_download_url 只放行 https、飞书的域名、没有空白和控制字符的，
        # 不会把别的东西带进响应头。
        self.send_response(302)
        self.send_header("Location", url)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", "0")
        self.end_headers()
        return None

    def _knowledge_page(self) -> str:
        """`GET /ops/knowledge?pack=…&key=…`：每次打开都现问写作台（不缓存：团队刚改完要马上看到）。查询串里的包代号、
        条目编号字不对就当没带。"""
        query = parse_qs(urlparse(self.path).query)

        def ident(name: str) -> str:
            raw = (query.get(name) or [""])[0]
            return raw if KNOWLEDGE_ID.fullmatch(raw) else ""

        pack = ident("pack")
        key = ident("key") if pack else ""
        knowledge = self.deps.knowledge
        reply = knowledge.view(pack, key) if knowledge is not None else None
        collecting = None
        if knowledge is not None and reply is not None and isinstance(reply.data, dict):
            detail = reply.data.get("pack_detail")
            current = detail.get("pack") if isinstance(detail, dict) else ""
            collecting = knowledge.collecting(current if isinstance(current, str) else "")
        return knowledge_view.page(reply=reply, desk_on=knowledge is not None, pack=pack, key=key,
                                   csrf=csrf_token(self.deps.config, self._session_token()), collecting=collecting)

    def _knowledge_action(self):
        """`POST /api/ops/knowledge`（`{action: save | status | pack | subscribe | draft, …}`）。登录和 CSRF 在 do_POST
        里已经过了。面板这头就看出不对的 400；写作台没收 400 / 409（带 `problems`、`conflict`）；写作台不认钥匙、没回 502；
        知识库表还没建 503。都带一句中文。填了小红书搜索词的 `draft` 开采成了回 202（后台采完自动交给写作台）。"""
        knowledge = self.deps.knowledge
        if knowledge is None:
            return self._send_json(400, {"error": ops_knowledge.DESK_OFF})
        body = self._read_body(MAX_BODY_BYTES)
        if body is None:
            return None
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            return self._send_json(400, {"error": "请求体不是 JSON"})
        try:
            status, reply = knowledge.act(payload)
        except Exception as exc:                                # noqa: BLE001 —— 只打类名，不打条目里的字
            self.log_message("/api/ops/knowledge 出错：%s", type(exc).__name__)
            return self._send_json(500, {"error": "出错了，稍后再试"})
        return self._send_json(status, reply)

    def _ops_action(self, action: str):
        """`POST /api/ops/<动作>`（add / edit / delete / upload / resend / files_column / desk_code / draft / add_many；
        `tables_create`「两张表一起建」不走这里，do_POST 交给 `_project_action`）。
        登录和 CSRF 在 do_POST 里已经过了。表单不对 400，飞书没成 502，都带一句中文；只有上传这一个路由的请求体上限放宽到 15 MB。
        `draft`（AI 找节点和指标）AI 那边没成也是 200 + `{status, message}`，从不 500；`add_many` 有几条不对时 400 的回包
        另带每一条的结果（`results`）。"""
        ops = self.deps.ops
        if ops is None:
            return self._send_json(400, {"error": "运营面板没开：面板还没接上飞书里的登记表，截图发 owner"})
        body = self._read_body(ops_mod.UPLOAD_BODY_BYTES if action == "upload" else MAX_BODY_BYTES)
        if body is None:
            return None
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            return self._send_json(400, {"error": "请求体不是 JSON"})
        if not isinstance(payload, dict):
            return self._send_json(400, {"error": "请求体要是一个 JSON 对象"})
        labels, closed = self._ops_labels()
        labels = labels or []                   # 项目列表还没读到：照旧当空的，写动作那边回「过几秒刷新再试」
        partial = (self.headers.get("X-Ops-Partial") or "") == "1"
        try:
            return self._send_json(200, ops.act(action, payload, labels=labels, closed=closed,
                                                now_ms=int(time.time() * 1000), partial=partial))
        except ops_mod.Invalid as exc:
            refused = {"error": str(exc)}
            if exc.results is not None:
                refused["results"] = exc.results
            if getattr(exc, "receipt", None) is not None:
                refused["receipt"] = exc.receipt
            if getattr(exc, "regions", None) is not None:
                refused["regions"] = exc.regions
            return self._send_json(400, refused)
        except ops_mod.Failed as exc:
            return self._send_json(502, {"error": str(exc)})
        except Exception as exc:                                # noqa: BLE001 —— 只打类名，不打表里的字
            self.log_message("/api/ops/%s 出错：%s", action[:20], type(exc).__name__)
            return self._send_json(500, {"error": "出错了，稍后再试"})

    def _people_export(self, path: str):
        query, problems, found, error, fetched_at, now_ms = self._people_query()
        if path == "/api/people":
            return self._send_json(200, {
                "error": error, "fetched_at": fetched_at, "problems": problems,
                "query": people_mod.query_params(query),
                **(people_mod.found_json(found, now_ms) if found is not None else {})})
        if found is None:
            return self._send_json(503, {"error": error or "面板还在第一次读表，稍后再导出"})
        day = datetime.now(board_mod.SHANGHAI).strftime("%Y%m%d")
        name = "people" if query.view == people_mod.VIEW_PEOPLE else "posts"
        return self._send(200, people_mod.found_csv(found, now_ms).encode("utf-8"),
                          "text/csv; charset=utf-8", download=f"{name}-{day}.csv")

    def _outages(self, balances) -> list:
        """哪条通道此刻发不出请求了。算不出就当没有——**绝不猜**。

        这一步不花钱：余额是 BalanceFeed 早取好的，其余全是本地常量。
        """
        settings = self.deps.settings
        if settings is None:
            return []
        if self.deps.standby is not None:
            # 备用通道关着时 cron 根本不会走 SocialDataX：TikHub 空了就是「巡查停了」，
            # 不是「降到了 SocialDataX」。按 cron 真正会走的顺序算。
            settings = dataclasses.replace(settings, channels=self.deps.standby.channels())
        return channels_mod.outages(balances, settings, self.deps.config.api_keys)

    def _balances(self):
        if self.deps.balances is None:
            return [], ""
        return self.deps.balances.get()

    def _runs(self):
        if self.deps.logs is None:
            return [], ""
        lines, error = self.deps.logs.get()
        return railway.build_runs(lines), error

    def _streaks(self, runs) -> list:
        """每个平台「连着几轮全部刷新失败」（channels.failing_streaks）。

        最近这一段用原始日志那份（最新）；更早的从只有表级汇总的那份（TableLogFeed）接上，
        「自几点起」才说得准。两份里同一轮以原始日志那份为准，它缺了的表（500 行刚好截在
        这一轮中间）用表级那份补齐。
        """
        feed = getattr(self.deps, "table_logs", None)
        deep: list = []
        if feed is not None and feed.enabled:
            lines, _ = feed.get()
            deep = railway.build_runs(lines, limit=400)
        return channels_mod.failing_streaks(_merge_runs(runs, deep))

    def _alerts(self) -> tuple[str, list]:
        """顶上那几条告警（余额 / 巡查卡住了 / 连着几轮全部刷新失败）和正在出事的平台。

        给 /api/overview 用：页面开着就每 15 秒换一次，不用刷新页面。余额只拿手上那一份
        （peek，不为定时轮询去打余额接口）；日志那份过期了照常在后台重取——Railway 一分钟
        一次，离它每小时 1000 次的上限远着。
        """
        from . import panel_view
        runs, _ = self._runs()
        balances = self.deps.balances.peek()[0] if self.deps.balances is not None else []
        sb = self.deps.standby
        view = sb.view() if sb is not None else None
        outages = self._outages(balances)
        streaks = self._streaks(runs)
        html = panel_view.alerts_html(outages=outages, trouble=channels_mod.run_trouble(runs),
                                      streaks=streaks, standby=view)
        # 只有确是数据通道的事才交给页面去改标待办（「刷新失败 · 通道故障」、不再算红）：
        # 链接认不出这类没发出去的失败也会连着几轮全挂，那些行正要人去改链接。
        return html, channels_mod.outage_marks(streaks)

    def _resolve_action(self):
        """「已解决」/ 撤销。**不写业务表**——只写注册表 base 里的「面板设置」
        （见 Resolutions）。不花钱，也不碰飞书表里那一行。"""
        resolutions = self.deps.resolutions
        if resolutions is None or not resolutions.enabled:
            projects = self.deps.projects
            why = projects.why_disabled() if projects else NOT_LINKED
            return self._send_json(400, {"error": f"「已处理」要记在面板设置那张飞书表里，现在记不了：{why}"})
        body = self._read_body()
        if body is None:
            return None
        try:
            payload = json.loads(body or b"{}")
            if not isinstance(payload, dict):
                raise ValueError("要是一个对象")
            table_id = str(payload.get("table_id") or "")
            record_id = str(payload.get("record_id") or "")
            if not (_ID_RE.match(table_id) and _ID_RE.match(record_id)):
                raise ValueError("table_id / record_id 不对")
            state = "pending" if payload.get("undo") is True else payload.get("state", "resolved")
            if state not in ("pending", "processing", "resolved"):
                raise ValueError("state 只认 pending / processing / resolved")
            undo = state == "pending"
            reasons = [] if undo else _clean_reasons(payload.get("reasons"))
            if not undo and not reasons:
                raise ValueError("reasons 不能是空的")
            seen = payload.get("checked_at_ms")
            if seen is not None and (isinstance(seen, bool) or not isinstance(seen, int)):
                raise ValueError("checked_at_ms 要是整数")
        except (ValueError, TypeError) as exc:
            return self._send_json(400, {"error": f"请求体不对：{exc}"})
        # 只操作服务端完整快照中确有的记录；不信任浏览器伪造的理由或检查时刻。
        overview, error, _ = self.deps.cache.view()
        if overview is None:
            return self._send_json(409, {"error": error or "监控数据还未就绪，请稍后再试"})
        project = next((p for p in overview.projects if p.table_id == table_id), None)
        if project is None or project.error or project.incomplete:
            return self._send_json(409, {"error": "项目已移除或暂时读取失败，请刷新后再试"})
        todo = next((t for t in (*project.todos, *project.adhoc_todos)
                     if t.record_id == record_id), None)
        stored = resolutions.snapshot().get(summary.resolution_key(table_id, record_id))
        if todo is None and not (undo and isinstance(stored, dict)):
            return self._send_json(409, {"error": "这条记录已不在待办中，请刷新后再试"})
        if not undo:
            if (set(reasons) != set(todo.reasons)
                    or (seen is not None and seen != todo.checked_at_ms)):
                return self._send_json(409, {"error": "扫描结果已更新，请查看最新问题后再标记"})
            reasons, seen = todo.reasons, todo.checked_at_ms
        try:
            warning = resolutions.transition(table_id, record_id, reasons, seen, state,
                                              self.deps.reports,
                                              post_key=todo.post_key if todo else "",
                                              post_alias=todo.post_alias if todo else "")
        except feishu.FeishuError as exc:
            return self._send_json(400, {"error": f"没存上：{exc.msg}", "hint": exc.hint})
        except Exception as exc:                                # noqa: BLE001
            return self._send_json(500, {"error": f"没存上：{type(exc).__name__}: {exc}"})
        return self._send_json(200, {"ok": True, "undo": undo, "state": state,
                                     "work_stats": self._work_stats(), "warning": warning})

    def _handoff_action(self):
        """「转交评论区」：把这一行的负面拼成一段转交单回给页面（handoff.ticket），同时
        这一行进入「正在处理」、记成转交（Resolutions.transition，和点「正在处理」同一条路）。

        **不发消息、不写业务表、不花钱**——转交单由人自己复制去发。已经转交过、还在
        处理中的行再点一次，只是把转交单重拼一遍，不重复记。验收不另造：下一轮巡查后
        还是点「已处理」。"""
        resolutions = self.deps.resolutions
        if resolutions is None or not resolutions.enabled:
            projects = self.deps.projects
            why = projects.why_disabled() if projects else NOT_LINKED
            return self._send_json(400, {"error": f"转交记录要记在面板设置那张飞书表里，现在记不了：{why}"})
        body = self._read_body()
        if body is None:
            return None
        try:
            payload = json.loads(body or b"{}")
            if not isinstance(payload, dict):
                raise ValueError("要是一个对象")
            table_id = str(payload.get("table_id") or "")
            record_id = str(payload.get("record_id") or "")
            if not (_ID_RE.match(table_id) and _ID_RE.match(record_id)):
                raise ValueError("table_id / record_id 不对")
            want, cause = payload.get("want", "control"), payload.get("cause", "unsure")
            if (not isinstance(want, str) or want not in handoff_mod.WANTS
                    or not isinstance(cause, str) or cause not in handoff_mod.CAUSES):
                raise ValueError("want / cause 不认识")
            reasons = _clean_reasons(payload.get("reasons"))
            seen = payload.get("checked_at_ms")
            if seen is not None and (isinstance(seen, bool) or not isinstance(seen, int)):
                raise ValueError("checked_at_ms 要是整数")
        except (ValueError, TypeError) as exc:
            return self._send_json(400, {"error": f"请求体不对：{exc}"})
        # 和「已处理」一样：只认服务端完整快照里确有的行，转交单也只用那一行拼。
        overview, error, _ = self.deps.cache.view()
        if overview is None:
            return self._send_json(409, {"error": error or "监控数据还未就绪，请稍后再试"})
        project = next((p for p in overview.projects if p.table_id == table_id), None)
        if project is None or project.error or project.incomplete:
            return self._send_json(409, {"error": "项目已移除或暂时读取失败，请刷新后再试"})
        todo = next((t for t in (*project.todos, *project.adhoc_todos)
                     if t.record_id == record_id), None)
        if todo is None:
            return self._send_json(409, {"error": "这条记录已不在待办中，请刷新后再试"})
        if (set(reasons) != set(todo.reasons)
                or (seen is not None and seen != todo.checked_at_ms)):
            return self._send_json(409, {"error": "扫描结果已更新，请查看最新问题后再转交"})
        settings = self.deps.settings or Settings()
        if settings.negative_status.found not in todo.reasons:
            return self._send_json(409, {"error": "这一行现在没有负面评论，转交评论区只用于有负面的帖子"})
        text = handoff_mod.ticket(todo, want=want, cause=cause, settings=settings,
                                  show_comments=self.deps.config.show_digest)
        key = summary.resolution_key(table_id, record_id)
        shown = summary.apply_resolutions(overview, resolutions.snapshot(), settings)
        current = next((t for p in shown.projects if p.table_id == table_id
                        for t in (*p.todos, *p.adhoc_todos) if t.record_id == record_id), None)
        at = current.handoff_at_ms if current is not None else None
        repeat, warning = at is not None, ""
        if not repeat:
            try:
                warning = resolutions.transition(
                    table_id, record_id, todo.reasons, todo.checked_at_ms, "processing",
                    self.deps.reports, post_key=todo.post_key, handoff=want,
                    post_alias=todo.post_alias)
            except feishu.FeishuError as exc:
                return self._send_json(400, {"error": f"没存上：{exc.msg}", "hint": exc.hint})
            except Exception as exc:                            # noqa: BLE001
                return self._send_json(500, {"error": f"没存上：{type(exc).__name__}: {exc}"})
            at = (resolutions.snapshot().get(key) or {}).get("handoff")
        return self._send_json(200, {"ok": True, "state": "processing", "text": text,
                                     "repeat": repeat, "handoff_at_ms": at,
                                     "work_stats": self._work_stats(), "warning": warning})

    def _handoff_exec_action(self):
        """「转交执行」（2026-12-07）：勾选的行里已失效、风控中的那几行拼成一段名单回给页面
        （handoff.exec_list），这些行一起进入「正在处理」、记成转交执行
        （Resolutions.transition_many：一次存、一次写留痕）。

        和「转交评论区」同一套规矩：不发消息、不写业务表、不花钱；只认服务端快照里确有的行。
        一次只收一个项目。整批不因为一行不对就失败：不在待办里的、原因或最近检查对不上的那一行
        跳过、写明为什么；不是失效 / 风控的行不进名单，只报几行。已经转交过执行、还在处理中的行
        照样进名单，不重复记（多了个原因、显示回了待处理的也是：按存着的记录认）。"""
        resolutions = self.deps.resolutions
        if resolutions is None or not resolutions.enabled:
            projects = self.deps.projects
            why = projects.why_disabled() if projects else NOT_LINKED
            return self._send_json(400, {"error": f"转交记录要记在面板设置那张飞书表里，现在记不了：{why}"})
        body = self._read_body()
        if body is None:
            return None
        try:
            payload = json.loads(body or b"{}")
            if not isinstance(payload, dict):
                raise ValueError("要是一个对象")
            table_id = str(payload.get("table_id") or "")
            if not _ID_RE.match(table_id):
                raise ValueError("table_id 不对")
            rows = payload.get("rows")
            if not isinstance(rows, list) or not rows:
                raise ValueError("rows 要是非空数组")
            if len(rows) > MAX_QUEUE_ROWS:
                raise ValueError(f"一次最多勾 {MAX_QUEUE_ROWS} 行")
            asked: dict[str, tuple] = {}
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError("rows 里每一项要是对象")
                if str(row.get("table_id") or table_id) != table_id:
                    raise ValueError("一次只能转交一个项目的行")
                record_id = str(row.get("record_id") or "")
                if not _ID_RE.match(record_id):
                    raise ValueError("record_id 不对")
                seen = row.get("checked_at_ms")
                if seen is not None and (isinstance(seen, bool) or not isinstance(seen, int)):
                    raise ValueError("checked_at_ms 要是整数")
                asked.setdefault(record_id, (_clean_reasons(row.get("reasons")), seen))
        except (ValueError, TypeError) as exc:
            return self._send_json(400, {"error": f"请求体不对：{exc}"})
        overview, error, _ = self.deps.cache.view()
        if overview is None:
            return self._send_json(409, {"error": error or "监控数据还未就绪，请稍后再试"})
        project = next((p for p in overview.projects if p.table_id == table_id), None)
        if project is None or project.error or project.incomplete:
            return self._send_json(409, {"error": "项目已移除或暂时读取失败，请刷新后再试"})
        settings = self.deps.settings or Settings()
        todos = {t.record_id: t for t in (*project.todos, *project.adhoc_todos)}
        picked, skipped, other = [], [], 0
        for record_id, (reasons, seen) in asked.items():
            todo = todos.get(record_id)
            name = (todo.persona or _clip_label(todo.label) or record_id) if todo else record_id
            if todo is None:
                skipped.append(f"{name} 已不在待办中")
            elif not handoff_mod.exec_kinds(todo, settings):
                # 先按服务端这一行看能不能转交：页面把勾着的行全送来（勾选框和排队刷新共用），
                # 有负面、卡住了的行扫描变了，也不该说「刷新后再转交」，它刷新了也进不了名单。
                other += 1
            elif (set(reasons) != set(todo.reasons)
                    or (seen is not None and seen != todo.checked_at_ms)):
                skipped.append(f"{name} 扫描结果已更新，刷新后再转交")
            else:
                picked.append(todo)
        if len(picked) > handoff_mod.EXEC_MAX_ROWS:
            return self._send_json(400, {"error": f"一批最多转交 {handoff_mod.EXEC_MAX_ROWS} 行"
                                                  f"（这次 {len(picked)} 行），分几批来"})
        if not picked:
            return self._send_json(409, {
                "error": "勾的行里没有能转交执行的（已失效 / 风控中）"
                         + (f"；{'；'.join(skipped)}" if skipped else ""),
                "skipped": skipped, "other": other})
        before = resolutions.snapshot()
        shown = summary.apply_resolutions(overview, before, settings)
        handed = {t.record_id: t.exec_handoff_at_ms for p in shown.projects
                  if p.table_id == table_id for t in (*p.todos, *p.adhoc_todos)}
        # 转交过没有，看存着的记录、不只看显示：转交过的行多了个原因（比如赶上一轮刷新失败），
        # 显示回了待处理、行上没有转交时刻，记录里的转交还在。这种行重新标成正在处理
        # （转交时刻由 transition_many 原样带过去），留痕只记一条普通的「正在处理」：
        # 再记一次转交，日报会把这次转交挪到后一期、再数一遍。
        kept = {t.record_id for t in picked if _kept_handoff(
            before.get(summary.resolution_key(table_id, t.record_id)), t.post_key,
            t.post_alias, "exec_handoff") is not None}
        fresh = [t for t in picked if handed.get(t.record_id) is None]
        warning = ""
        if fresh:
            try:
                warning = resolutions.transition_many(
                    [{"table_id": table_id, "record_id": t.record_id, "reasons": t.reasons,
                      "seen": t.checked_at_ms, "post_key": t.post_key, "post_alias": t.post_alias,
                      "exec_handoff": ("" if t.record_id in kept
                                       else handoff_mod.exec_kinds(t, settings)[0])}
                     for t in fresh],
                    self.deps.reports)
            except feishu.FeishuError as exc:
                return self._send_json(400, {"error": f"没存上：{exc.msg}", "hint": exc.hint})
            except Exception as exc:                            # noqa: BLE001
                return self._send_json(500, {"error": f"没存上：{type(exc).__name__}: {exc}"})
        stored = resolutions.snapshot()
        at = {t.record_id: (stored.get(summary.resolution_key(table_id, t.record_id)) or {})
              .get("exec_handoff") for t in picked}
        text = handoff_mod.exec_list(picked, settings=settings,
                                     now_ms=int(resolutions._wall() * 1000))
        return self._send_json(200, {"ok": True, "state": "processing", "text": text,
                                     "records": [t.record_id for t in picked],
                                     "repeat": [t.record_id for t in picked
                                                if handed.get(t.record_id) is not None
                                                or t.record_id in kept],
                                     "exec_handoff_at_ms": at, "skipped": skipped,
                                     "other": other, "work_stats": self._work_stats(),
                                     "warning": warning})

    def _queue_action(self):
        """把选中的行勾上「排队刷新」。**面板对业务表数据唯一的写路径。**

        面板自己一个付费请求都不发——勾上之后 cron 五分钟内接手，
        和运营手工勾同一条路，同样受 MAX_RECORDS_PER_RUN 这些硬预算约束。
        """
        if not self._authed():
            return self._send_json(401, {"error": "未登录"})
        if not self._csrf_ok():
            return self._send_json(403, {"error": "缺少 " + CSRF_HEADER})
        if self.deps.queueing is None:
            return self._send_json(400, {"error": NOT_LINKED})
        body = self._read_body()
        if body is None:
            return None
        try:
            payload = json.loads(body or b"{}")
            rows = payload["rows"]
            if not isinstance(rows, list):
                raise ValueError("rows 要是数组")
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            return self._send_json(400, {"error": f"请求体不对：{exc}"})
        if len(rows) > MAX_QUEUE_ROWS:
            # 「全选」一次勾几千行 = 下一轮直接顶穿预算。硬上限。
            return self._send_json(400, {
                "error": f"一次最多勾 {MAX_QUEUE_ROWS} 行（这次 {len(rows)} 行）。"
                         "分几次来，或者先想想是不是该调分层刷新的节奏"})

        # 按表分组：一张表一次 batch_update，飞书官方建议同一张表
        # 同一时刻只做一个写操作。
        grouped: dict[tuple, list] = {}
        for item in rows:
            if not isinstance(item, dict):
                continue
            key = (str(item.get("app_token") or ""), str(item.get("table_id") or ""))
            record_id = str(item.get("record_id") or "")
            if all(key) and record_id:
                grouped.setdefault(key, []).append(record_id)

        # 只给**还在监控中**的表勾。勾上去的行由 cron 接手，而 cron 每轮只跑
        # 注册表里启用的表——给停用/已移除/配置有误的表勾，勾会写进飞书、
        # 面板回一句「等 cron 接手」，然后永远没人来接：那句话是假的，而且
        # 这些勾会一直悬着，哪天一启用就集中花一笔钱。
        # 这种情况的典型来源正是「停用之后页面还没重载，对着旧待办勾」。
        skipped: list[str] = []
        projects = self.deps.projects
        if projects is not None and projects.enabled and grouped:
            try:
                # 同一张表在注册表里可能不止一行：一行在用、一行停用的历史
                # （registry.read 的查重只看在用的行，刻意放行这种形态）。
                # 按 table_id 归并时**在用的那行优先**，不能让后面那行停用的
                # 历史把正在巡查的表盖成「已停用」。
                entries: dict = {}
                for e in projects.list():
                    if not (e.app_token and e.table_id):
                        continue
                    ekey = (e.app_token, e.table_id)
                    seen = entries.get(ekey)
                    if seen is None or (e.usable and not seen.usable):
                        entries[ekey] = e
            except Exception as exc:                            # noqa: BLE001
                # 读不到注册表就确认不了这些表还在不在监控中。宁可这次不勾：
                # 勾错了要悬到下次启用才发现，重试只是再点一下。
                return self._send_json(400, {
                    "error": f"读不到登记表，没法确认这些表还在监控中，"
                             f"这次一行都没勾。稍后再试：{exc}"})
            # 移除和停用的表页面上本来就不显示，还能勾到它，说明这页是在那之前
            # 打开的——要把「页面过期了、刷新」说出来，不然运营只看到一句
            # 「不在清单里」，不知道发生了什么、该做什么。
            stale = "多半是这页打开之后表被{}了，页面已过期，刷新页面再看"
            for key in list(grouped):
                entry = entries.get(key)
                name = entry.label if entry and entry.label else key[1]
                if entry is None:
                    why, hint = "不在监控清单里", stale.format("移除")
                elif not entry.enabled:
                    # 指向那一节用它的标题（2026-12-13 M-3：「项目」改叫「加表 / 改配置」）。
                    why, hint = "已停用", (stale.format("停用")
                                           + "，真要刷它就先在下面「加表 / 改配置」那一节里点「启用」再勾")
                elif entry.problem:
                    why, hint = f"配置有误（{entry.problem}）", ""
                else:
                    continue
                skipped.append(f"「{name}」{why}，机器不会刷它，"
                               f"这 {len(grouped.pop(key))} 行没勾"
                               + (f"——{hint}" if hint else ""))

        cached_overview, _, _ = self._cached_view()
        if cached_overview is not None and grouped:
            incomplete_by_pair = {
                (p.app_token, p.table_id): p
                for p in cached_overview.projects
                if (p.error or p.incomplete) and p.app_token and p.table_id
            }
            incomplete_by_id = {
                p.table_id: p
                for p in cached_overview.projects
                if (p.error or p.incomplete) and p.table_id
            }
            for key in list(grouped):
                proj = incomplete_by_pair.get(key) or incomplete_by_id.get(key[1])
                if proj is not None:
                    skipped.append(
                        f"「{proj.label or key[1]}」本次未完整读回（当前仅只读展示上次完整快照或暂不可用），"
                        f"暂不执行批量排队刷新，这 {len(grouped.pop(key))} 行没勾"
                    )

        queued, failures = 0, []
        # 真勾上了的行。前端只给它们标「排队中」：拒掉的表、整表写炸的、
        # 逐行失败的，一个都不在里面——标了就是在替 cron 做一个它不会兑现的承诺。
        queued_records: list[str] = []
        # D-233 U1：同一张短号（record_id）可能出现在不同的表里，只给 record_id
        # 前端没法确定勾上的是哪一张表的那一行。带上 table_id 的键是新增字段，
        # queued_records 原样保留，老前端照旧能用。
        queued_keys: list[str] = []
        for (app_token, table_id), record_ids in grouped.items():
            try:
                result = self.deps.queueing.queue(app_token, table_id, record_ids)
            except feishu.FeishuError as exc:
                failures.append(f"{table_id}：{exc.msg}")
                continue
            except Exception as exc:                            # noqa: BLE001
                failures.append(f"{table_id}：{type(exc).__name__}: {exc}")
                continue
            queued += result.queued
            failures.extend(result.failures)
            queued_records.extend(result.record_ids)
            queued_keys.extend(f"{table_id}/{rid}" for rid in result.record_ids)
        if grouped:
            self.deps.cache.refresh()
        return self._send_json(200, {"queued": queued, "failures": failures,
                                     "skipped": skipped,
                                     "queued_records": queued_records,
                                     "queued_keys": queued_keys})

    def _projects_payload(self) -> dict:
        projects = self.deps.projects
        if projects is None or not projects.enabled:
            return {"enabled": False,
                    "hint": projects.why_disabled() if projects else "",
                    "entries": []}
        try:
            entries = projects.list()
        except Exception as exc:                                # noqa: BLE001
            return {"enabled": True, "error": str(exc), "entries": []}
        return {"enabled": True, "error": "",
                "allow_option_patch": self.deps.config.allow_option_patch,
                "entries": [_entry_json(e, self.deps.settings or Settings()) for e in entries]}

    def _project_action(self, action: str):
        """项目页的写路径。全部要 CSRF 头，且都不碰业务表的**数据**。"""
        projects = self.deps.projects
        if not self._authed():
            return self._send_json(401, {"error": "未登录"})
        if not self._csrf_ok():
            return self._send_json(403, {"error": "缺少 " + CSRF_HEADER})
        if projects is None or not projects.enabled:
            return self._send_json(
                400, {"error": projects.why_disabled() if projects else "没配"})
        body = self._read_body()
        if body is None:
            return None
        try:
            payload = json.loads(body or b"{}")
            if not isinstance(payload, dict):
                raise ValueError("要一个 JSON 对象")
        except (ValueError, json.JSONDecodeError) as exc:
            return self._send_json(400, {"error": f"请求体不是 JSON：{exc}"})

        try:
            return self._send_json(200, self._run_action(action, payload))
        except _HalfBuilt as half:
            # 「两张表一起建」只成了一半：状态码、错误照第二步原来的翻，那句话前面接上第一步的结果，不淡出。
            status, said = self._action_error(half.cause, action)
            said = dict(said, error=ops_view.tables_half_said(half.index, str(said.get("error") or "")),
                        stay=True, share_failures=list(half.index.get("share_failures") or []))
            return self._send_json(status, said)
        except Exception as exc:                                # noqa: BLE001
            return self._send_json(*self._action_error(exc, action))

    @staticmethod
    def _action_error(exc: Exception, action: str) -> tuple:
        """项目页写路径出错 → (状态码, 回给页面的 JSON)。"""
        if isinstance(exc, tablespec_BadTarget):
            return 400, {"error": str(exc)}
        if isinstance(exc, feishu.FeishuError):
            return 400, {"error": exc.msg, "hint": exc.hint, "code": exc.code}
        if isinstance(exc, registry.RegistryError):
            return 400, {"error": str(exc)}
        if isinstance(exc, ValueError):
            # _run_action 里对请求内容的校验（空项目名、不认识的模板、阈值不是
            # 整数）都抛 ValueError——那是请求的错，不是服务器的错，给 400。
            return 400, {"error": str(exc)}
        if isinstance(exc, NotImplementedError):
            return 404, {"error": f"没有这个动作：{action}"}
        return 500, {"error": f"{type(exc).__name__}: {exc}"}

    def _run_action(self, action: str, payload: dict) -> dict:
        projects = self.deps.projects
        text = lambda key: str(payload.get(key) or "").strip()   # noqa: E731

        if action == "check":
            result = projects.check(text("label"), text("target"))
            return {"checkup": _checkup_json(result)}
        if action == "add":
            record_id = projects.add(
                text("label"), text("target"), text("note"),
                # 幂等键由前端生成：连点两次「加」不该多出两行。
                # 前端拼的是 `add-<表链接>-<项目名>`——带 `://`、`?`、空格、
                # 中文，**不是** UUID，而飞书的 client_token 只吃标准 UUID。
                # 在这里（不可信输入进飞书之前的最后一道）转成 UUIDv5：
                # 同样的种子永远算出同一个键，幂等性原样保留。
                client_token=feishu.idempotency_key(text("client_token")))
            self.deps.cache.refresh()
            return {"record_id": record_id}
        if action == "create":
            name = text("name")
            if not name:
                raise ValueError("要填个项目名")
            template = text("template") or "full"
            if template not in provision.TEMPLATES:
                raise ValueError(f"template 只认 {'/'.join(provision.TEMPLATES)}"
                                 + ("（只建必备列的模板停用了：表要求统一，新建一律按标准业务表建齐）"
                                    if template == "monitor" else ""))
            return {"created": projects.create(name, template=template)}
        if action == "share_chats":
            chats = payload.get("chats")
            if not isinstance(chats, list):
                raise ValueError("chats 要是数组")
            return {"ok": True, "share": projects.set_editor_chats(chats)}
        # 刻意**没有** share_manager 这个动作：可管理的人只在后台环境变量里定
        # （见 Projects 里那段说明），面板上不能加。
        if action == "share_apply":
            result = projects.apply_share(text("app_token"))
            return {"granted": result.granted, "failures": result.failures,
                    "ok": not result.failures}
        if action == "build":
            decisions = payload.get("decisions") or {}
            if not isinstance(decisions, dict):
                raise ValueError("decisions 要是对象：{标准列名: {action, from}}")
            for name, choice in decisions.items():
                if not isinstance(choice, dict) or choice.get("action") not in (
                        "rename", "create", "skip"):
                    raise ValueError(f"「{name}」的选择不认识：action 只认 rename / create / skip")
            # 选完相近的列再点一次时，页面把这一轮前几次建的列带回来，拖列提示一起重新算。
            placed = payload.get("placed") or []
            if (not isinstance(placed, list) or len(placed) > provision.MAX_ORDER_NAMES
                    or not all(isinstance(n, str) and len(n) <= provision.MAX_ORDER_NAME_CHARS
                               for n in placed)):
                raise ValueError("placed 要是一串列名")
            result = projects.build(text("app_token"), text("table_id"),
                                    decisions=decisions, **({"placed": placed} if placed else {}))
            return {"summary": result.summary(), "created": result.created,
                    "options_added": result.options_added,
                    "skipped_options": result.skipped_options,
                    "failures": result.failures, "ok": result.ok,
                    "manual_steps": result.manual_steps,
                    "renamed": [{"from": old, "to": new} for old, new in result.renamed],
                    "pending": [_conflict_json(c) for c in result.pending],
                    "left_alone": result.left_alone, "waiting": result.waiting,
                    "placement": result.placement, "order_notes": result.order_notes}
        if action == "thresholds":
            values = payload.get("values")
            if not isinstance(values, dict):
                raise ValueError("values 要是对象")
            clean = {k: (None if v in ("", None) else int(v))
                     for k, v in values.items()
                     if k in registry.THRESHOLD_COLUMNS}
            if payload.get("preview"):
                return projects.preview_thresholds(text("record_id"), clean)
            saved = projects.set_thresholds(text("record_id"), clean)
            # 项目卡上的「刷新频率」和「下次时间对不上」都从概览里来：
            # 不刷新的话，存完之后卡片还要等一个缓存周期才变，像是没存上。
            self.deps.cache.refresh()
            return {"ok": True, **saved}
        if action == "excludes":
            raw = payload.get("text")
            if raw is not None and not isinstance(raw, str):
                raise ValueError("text 要是字符串")
            return {"ok": True, **projects.set_blue_word_excludes(text("record_id"), raw or "")}
        if action == "search_check":
            on = payload.get("on")
            if not isinstance(on, bool):
                raise ValueError("on 要是 true / false")
            return {"ok": True, **projects.set_search_check(text("record_id"), on)}
        if action == "manual_table":
            # 「搜索指数（每周一贴）」那张人工填的表：已经有了就什么都不做（manual_numbers.create）。
            result = manual_numbers.create(projects._workspace(), projects._store(),
                                           projects.share_plan, log=projects.log)
            if self.deps.manual is not None:
                self.deps.manual.created(result)
            return {key: value for key, value in result.items() if key != "location"}
        if action == "notes_table":
            # 「项目要事」表：只建在搜索指数那个 base 里，不建 base、不开权限、不发通知（manual_numbers.create_notes）；
            # 那个 base 还没有是 ValueError（400）。已经有了就什么都不做。
            result = manual_numbers.create_notes(projects._workspace(), projects._store(),
                                                 log=projects.log)
            if self.deps.manual is not None:
                self.deps.manual.notes_created(result)
            return {key: value for key, value in result.items() if key != "location"}
        if action == "tables_create":
            # 运营面板「两张表一起建」（POST /api/ops/tables_create，12-13 夜）：先走上面 manual_table 那一套
            # （建多维表格和「搜索指数」表、按「新建的表给谁开权限」开权限，选了群的群里收到一条飞书通知），
            # 再走 notes_table 那一套（同一个多维表格里建「项目要事」，不另开权限、不发通知）。已经有的那张不再建；
            # 第二步没成时第一步建好的留着，页面刷新出来就是「建「项目要事」表」那个按钮；回的错误前面接上第一步的结果
            # （_HalfBuilt：哪几处权限没开成只在这一次回包里有，丢了以后就没人知道）。
            index = self._run_action("manual_table", payload)
            try:
                notes = self._run_action("notes_table", payload)
            except Exception as exc:                            # noqa: BLE001
                raise _HalfBuilt(index, exc) from exc
            # 有没开成的权限：那句话不淡出（stay），留到下一次点按钮。
            return {"index": index, "notes": notes, "message": ops_view.tables_said(index),
                    "stay": bool(index.get("share_failures"))}
        if action == "enable":
            projects.set_enabled(text("record_id"), bool(payload.get("enabled")))
            self.deps.cache.refresh()
            return {"ok": True}
        if action == "remove":
            projects.remove(text("record_id"))
            self.deps.cache.refresh()
            return {"ok": True}
        raise NotImplementedError(action)

    def _overview_payload(self) -> dict:
        overview, error, fetched_at = self._view()
        todos = overview.todos() if overview else []
        contexts = self._monitor_context(overview)
        payload = {
            "error": error,
            "fetched_at": fetched_at,
            "incomplete": bool(overview and overview.incomplete),
            "partial": bool(overview and overview.partial),
            "coverage_note": overview.coverage_note if overview else "",
            "projects": [_project_json(p, (contexts[p.label].text
                                           if p.label in contexts else None))
                         for p in (overview.projects if overview else [])],
            "todos": [_todo_json(t) for t in todos],
            "resolved": [_todo_json(t) for t in (overview.resolved if overview else [])],
            "archived_todos": [_todo_json(t) for t in (overview.archived_todos() if overview else [])],
            "work_stats": self._work_stats(),
            "revision": self.deps.resolutions._version if self.deps.resolutions else 0,
            "todos_hidden": (overview.todos_dropped + overview.todos_dropped_by()
                              if overview else 0),
            # 「最急」那一格带不带「+」：没列出来的行里还可能有红档（见 panel_view.worst_more）。
            "worst_more": panel_view.worst_more(overview, todos) if overview else False,
            # 详情抽屉里给不给「继续查这一篇 / 停止继续查」（见 panel_view.keep_usable）。
            "keep_on": panel_view.keep_usable(
                overview, bool(self.deps.keeping and self.deps.keeping.enabled)),
        }
        try:
            payload["alerts_html"], payload["outages"] = self._alerts()
        except Exception as exc:                                # noqa: BLE001
            # 告警拼不出来不能拖垮整个待办同步：不带这两项，页面上那几条保持原样。
            self.log_message("/api/overview 告警拼不出来：%s", type(exc).__name__)
        return payload

    def _work_stats(self) -> list[dict]:
        overview, _, _ = self._cached_view()
        if overview is None:
            return []
        resolutions = self.deps.resolutions
        return summary.work_stats(overview, resolutions.snapshot() if resolutions else {},
                                  self.deps.settings or Settings())


def _entry_json(entry, settings: Optional[Settings] = None) -> dict:
    return {"record_id": entry.record_id, "label": entry.label,
            "target": entry.target, "enabled": entry.enabled,
            "note": entry.note, "status": entry.status,
            "problem": entry.problem, "usable": entry.usable,
            "app_token": entry.app_token, "table_id": entry.table_id,
            "thresholds": dict(entry.thresholds or {}),
            "threshold_columns": list(registry.THRESHOLD_COLUMNS),
            "blue_word_excludes": list(entry.blue_word_excludes or []),
            "search_check": bool(getattr(entry, "search_check", False)),
            "params": registry.param_specs(settings or Settings())}


def _forecast_json(forecast) -> dict:
    return {"yuan": round(forecast.yuan, 2), "per_day": round(forecast.per_day, 2),
            "refreshes": forecast.refreshes, "rows": forecast.rows,
            "latest_yuan": round(forecast.latest_yuan, 2), "latest_rows": forecast.latest_rows,
            "reply_yuan": round(forecast.reply_yuan, 2), "reply_rows": forecast.reply_rows}


def _checkup_json(c) -> dict:
    return {
        "label": c.label, "target": c.target,
        "app_token": c.app_token, "table_id": c.table_id,
        "reachable": c.reachable, "error": c.error,
        "duplicate": c.duplicate, "ready": c.ready,
        "sample_rows": c.sample_rows,
        "buildable": [col.describe() for col in c.buildable],
        "similar": [_conflict_json(x) for x in getattr(c, "conflicts", [])],
        "manual": c.manual,
        "order_notes": list(getattr(c, "order_notes", [])),
    }


def _conflict_json(c) -> dict:
    return {"column": c.column, "type_label": c.type_label,
            "existing": c.existing, "existing_type": c.existing_type,
            "can_rename": c.can_rename, "why_not": c.why_not, "note": c.note,
            "describe": c.describe()}


def _keep_confirm_text(found: summary.FoundPost) -> str:
    """「继续查」确认框里那一段：对上了哪几行、什么时候起查、大概花多少。
    价钱是默认档位下的参考数（docs/运营手册.md §3.4）；加上之后名单里按这一篇的真实情况算。"""
    lines = []
    for m in found.matches:
        state = (f"已满 {m.archive_days} 天，下一轮起接着查" if m.past_line
                 else f"还没满 {m.archive_days} 天，照常查，满了接着查")
        lines.append(f"「{m.project}」{m.label or m.record_id}（{state}）")
    first = found.matches[0]
    if first.interval_hours:
        rule = f"满 {first.archive_days} 天后照这个项目最后一档（每 {first.interval_hours:g} 小时）接着查"
    else:
        rule = "这个项目没有分层刷新的档位，满了也不会查"
    return ("\n".join(lines) + "\n" + rule +
            "；默认档位下小红书一篇约 ¥0.7/月，开了最新评论约 ¥1.4；抖音约 ¥0.15")


def _project_json(p: summary.ProjectSnapshot, context_hint: str | None = None) -> dict:
    return {
        "label": p.label, "table_id": p.table_id, "app_token": p.app_token,
        "context_hint": context_hint,
        "table_url": p.table_url, "error": p.error,
        "incomplete": p.incomplete, "complete": p.complete,
        "incomplete_reason": p.incomplete_reason,
        "retained_snapshot": p.retained_snapshot,
        "snapshot_at_ms": p.snapshot_at_ms, "read_state": p.read_state,
        "health": p.health, "total_rows": p.total_rows,
        "refresh_text": p.refresh_text, "refresh_custom": p.refresh_custom,
        "negatives_accumulate": p.negatives_accumulate,
        "archived_rows": p.archived_rows, "kept_rows": p.kept_rows,
        "queued_rows": p.queued_rows,
        "due_rows": p.due_rows, "due_yuan": round(p.due_yuan, 2),
        "estimate_blocked": p.estimate_blocked,
        "stale_rows": p.stale_rows, "never_checked_rows": p.never_checked_rows,
        "missing_publish_time_rows": p.missing_publish_time_rows,
        "oldest_checked_ms": p.oldest_checked_ms,
        "refresh_status_counts": p.refresh_status_counts,
        "traffic_tag_counts": p.traffic_tag_counts,
        "negative_rows": p.negative_rows, "pin_lost_rows": p.pin_lost_rows,
        "recollect_rows": p.recollect_rows,
        "seed_keyword_rows": p.seed_keyword_rows,
        "negative_keyword_rows": p.negative_keyword_rows,
        "needs_attention": p.needs_attention,
    }


def _todo_json(t: summary.TodoRow) -> dict:
    return {
        "record_id": t.record_id, "project": t.project, "record_url": t.record_url,
        "app_token": t.app_token, "table_id": t.table_id, "key": t.key,
        "link_cell": t.link_cell, "reasons": t.reasons,
        "label": t.label, "persona": t.persona, "post_url": t.post_url,
        "post_key": t.post_key,
        "archived": t.archived, "kept": t.kept, "kept_key": t.kept_key,
        "keep_ok": t.keepable, "adhoc": t.adhoc, "recent": t.recent,
        "refresh_status": t.refresh_status, "diagnosis": t.diagnosis,
        "comment_count": t.comment_count, "traffic_tags": t.traffic_tags,
        "seed_keywords": t.seed_keywords, "negative_keywords": t.negative_keywords,
        "checked_at_ms": t.checked_at_ms, "queued": t.queued,
        # 通道整片报错时，这一行的刷新失败是不是链接本身的问题：是就不改标成「通道故障」。
        "link_problem": channels_mod.link_problem(t.diagnosis),
        "digest": t.digest, "negative_digest": t.negative_digest,
        "work_state": t.work_state, "working_at_ms": t.working_at_ms,
        "handoff_at_ms": t.handoff_at_ms, "exec_handoff_at_ms": t.exec_handoff_at_ms,
        "resolved_at_ms": t.resolved_at_ms,
    }


class PanelServer(ThreadingHTTPServer):
    daemon_threads = True
    # 重启时端口还在 TIME_WAIT 就起不来，容器里每次部署都会撞上。
    allow_reuse_address = True

    def __init__(self, address, deps: _Deps):
        self.deps = deps
        super().__init__(address, PanelHandler)


def _table_key(table: Any) -> tuple:
    """同一张表的同一条汇总在两份日志里长得一样：表名、行数、各状态行数。"""
    counts = getattr(table, "counts", None) or {}
    return (getattr(table, "label", ""), getattr(table, "rows", 0),
            tuple(sorted((str(k), str(v)) for k, v in counts.items())))


def _merge_runs(recent: list, deep: list) -> list:
    """原始日志那份（最近、带收尾）和只有表级汇总那份（往前深）合成一串，最近的排前面。

    同一轮两份都有：以原始日志那份为准，表级那份里有、它没有的表补进来（500 行截在这一轮中间）。
    按表认，不按张数整份换：表级那份 TTL 长，可能是这一轮早些时候的样子——有前面几张（全失败），
    没有后面刚跑完的那张（刷成了）；整份换掉会把恢复丢了，凭空拼出一条故障。
    """
    by_id = {run.run_id: run for run in deep}
    merged = []
    for run in recent:
        other = by_id.pop(run.run_id, None)
        if other is not None:
            have = {_table_key(t) for t in run.tables}
            missing = [t for t in other.tables if _table_key(t) not in have]
            if missing:
                # 缺的是被截掉的开头那几张：排在前面，和这一轮里发出来的先后一致。
                run = dataclasses.replace(run, tables=missing + list(run.tables))
            # 开跑时刻取早的那个：被截的那份没有 run_start，时刻是它剩下那几张表的检查时刻，
            # 比被截掉的开头晚；表级那份从更早那几张的 checked_from 算出来的才准。原始日志那份
            # 有 run_start 时它本来就最早，取早的不会错。
            if other.started_at is not None and (run.started_at is None
                                                 or other.started_at < run.started_at):
                run = dataclasses.replace(run, started_at=other.started_at)
        merged.append(run)
    merged.extend(by_id.values())
    merged.sort(key=lambda r: (r.started_at or 0.0, r.run_id), reverse=True)
    return merged


def build_server(config: PanelConfig, cache: Cache, *, logs: Optional[LogFeed] = None,
                 table_logs: Optional[TableLogFeed] = None,
                 balances: Optional["BalanceFeed"] = None,
                 projects: Optional[Projects] = None,
                 queueing: Optional[Queueing] = None,
                 settings: Optional[Settings] = None,
                 resolutions: Optional[Resolutions] = None,
                 reports: Optional["DailyReports"] = None,
                 upkeep: Optional["Upkeep"] = None,
                 report_drafts: Optional["report_ai_mod.ReportDrafts"] = None,
                 trial: Optional["trial_mod.Trial"] = None,
                 standby: Optional[Standby] = None,
                 keeping: Optional[Keeping] = None,
                 board_periods: Optional[BoardPeriods] = None,
                 search_daily: Optional["search_daily_mod.Feed"] = None,
                 brand_views: Optional["brand_views.Watch"] = None,
                 manual: Optional["manual_numbers.Feed"] = None,
                 ops: Optional["ops_mod.Ops"] = None,
                 knowledge: Optional["ops_knowledge.Knowledge"] = None,
                 render_login=None, render_page=None,
                 host: str = "0.0.0.0") -> PanelServer:
    from . import panel_view
    deps = _Deps(
        config=config, cache=cache, settings=settings, logs=logs, table_logs=table_logs,
        balances=balances, projects=projects, queueing=queueing,
        resolutions=resolutions, reports=reports, upkeep=upkeep, report_drafts=report_drafts,
        trial=trial, standby=standby, keeping=keeping, board_periods=board_periods,
        search_daily=search_daily, brand_views=brand_views, manual=manual, ops=ops, knowledge=knowledge,
        render_login=render_login or panel_view.login_page,
        render_page=render_page or panel_view.overview_page,
    )
    return PanelServer((host, config.port), deps)


def build_report_drafts(config: PanelConfig,
                        reports: Optional["DailyReports"]) -> Optional["report_ai_mod.ReportDrafts"]:
    """日报「AI 归纳」。没有日报或没配 DEEPSEEK_API_KEY 就没有它（两栏退回人工填写）；
    一天最多真问 REPORT_AI_DAILY_CAP 次（可选，默认 report_ai.DAILY_CAP）。"""
    if reports is None or not config.deepseek_api_key:
        return None
    return report_ai_mod.ReportDrafts(config.deepseek_api_key, reports,
                                      timeout=config.deepseek_timeout,
                                      daily_cap=config.report_ai_daily_cap)


def build_trial(config: PanelConfig, projects: Projects,
                settings: Settings) -> Optional["trial_mod.Trial"]:
    """「搜索可见试跑」那一栏。没接登记表就没有它——账本没地方存，就不许花钱。"""
    if not projects.enabled:
        return None
    key = config.api_keys.get(balance_mod.TIKHUB, "")

    def balance() -> Optional[float]:
        # TikHub 余额（美元），零费用的端点（见 balance.py）。只用来对一下失败的页收没收钱。
        found = balance_mod.read_tikhub(key, base=config.tikhub_base,
                                        usd_to_cny=config.usd_to_cny)
        return found.amount if found.ok else None

    return trial_mod.Trial(projects.trial_tables, projects.trial_store(), settings, key,
                           balance=balance if key and config.tikhub_base else None,
                           feishu_base=config.feishu_base)


def build_knowledge(config: PanelConfig, projects: Projects,
                    desk: Optional[ops_desk.Desk]) -> Optional["ops_knowledge.Knowledge"]:
    """「行业知识」页。写作台没接上就没有它。「自动起草」采小红书先用 TikHub 那把钥匙，面板还配了 SocialDataX 的，
    TikHub 没通就换它（和余额、备用通道拿的是同一份 config.api_keys）；账本记在「面板设置」，没接登记表就不采小红书
    （单子照下，只按「要覆盖什么」上网起草）。"""
    if desk is None:
        return None
    keys = {name: config.api_keys.get(name, "") for name in (balance_mod.TIKHUB, balance_mod.SOCIALDATAX)}
    collector = knowledge_collect.build(keys, projects._store if projects.enabled else None)
    return ops_knowledge.from_desk(desk, collector=collector)


def reconciling(produce: Callable[[], summary.Overview], resolutions: Resolutions,
                log: Callable[[str], None] = print,
                keeping: Optional[Keeping] = None) -> Callable[[], summary.Overview]:
    """每次读完表，顺手把「已解决」里已经消掉的问题划掉（Resolutions.reconcile），
    把「老帖继续查」名单上短链展开出来的作品 ID 记进名单（Keeping.reconcile）。
    这两步失败都只记一句日志，不能让面板读不出数。"""
    def run() -> summary.Overview:
        overview = produce()
        if resolutions.enabled:
            try:
                resolutions.reconcile(overview)
            except Exception as exc:                            # noqa: BLE001
                log(f"⚠ 收拾「已解决」记录失败（不影响面板，下一轮再试）：{exc}")
        if keeping is not None and keeping.enabled:
            try:
                keeping.reconcile(overview)
            except Exception as exc:                            # noqa: BLE001
                log(f"⚠ 「老帖继续查」名单记作品 ID 失败（不影响面板和巡检，下一轮再试）："
                    f"{type(exc).__name__}: {exc}")
        return overview
    return run


def serve(config: PanelConfig, produce: Callable[[], summary.Overview],
          settings: Optional[Settings] = None) -> int:
    """起面板。阻塞到进程被杀。"""
    resolved = settings or Settings()
    projects = Projects(config, resolved)
    resolutions = Resolutions(projects)
    reports = DailyReports(projects) if projects.enabled else None
    closes = PeriodCloses(projects, resolutions) if reports is not None else None
    if reports is not None:
        reports.resolutions = resolutions
        reports.closes = closes
        resolutions.journaling = True
    report_drafts = build_report_drafts(config, reports)
    keeping = Keeping(projects)
    cache = Cache(reconciling(produce, resolutions, keeping=keeping), config.cache_seconds,
                  idle_seconds=config.idle_minutes * 60 or None)
    logs = LogFeed(config, config.cache_seconds)
    table_logs = TableLogFeed(config, config.cache_seconds * 5)
    balances = BalanceFeed(config, config.cache_seconds)
    queueing = Queueing(config, resolved) if config.app_id else None
    # 策略面板的「搜索可见（每天一次）」：只读 cron 写好的那一格，面板这边从不发搜索请求。
    search_daily = (search_daily_mod.Feed(projects._store, feishu_base=config.feishu_base)
                    if projects.enabled else None)
    # 品牌对外视图每天看一眼（只读视图，不花钱；结果只进监控面板的卡片）。
    watch = (brand_views.Watch(projects.list, projects._bitable, resolved)
             if projects.enabled else None)
    # 监控面板「搜索指数（每周一贴）」：后台读人工填的那张表（不建表，建表要人点按钮）。
    manual = (manual_numbers.Feed(projects._store, projects._workspace, log=projects.log)
              if projects.enabled else None)
    # 运营面板（/ops）：写「项目要事」表；写作台两个环境变量都可选，缺一个就是没接上（文件照存）。
    desk = ops_desk.from_env()
    # 运营面板的「AI 找节点和指标」：和日报草稿同一把 DEEPSEEK_API_KEY，没配就没有那个按钮。
    ops_drafts = ops_ai.Drafts(config.deepseek_api_key) if config.deepseek_api_key else None
    ops = (ops_mod.Ops(manual, projects._workspace, desk, ai=ops_drafts)
           if manual is not None else None)
    server = build_server(config, cache, logs=logs, table_logs=table_logs, balances=balances,
                          projects=projects, queueing=queueing,
                          settings=resolved, resolutions=resolutions, reports=reports,
                          upkeep=Upkeep(projects, reports) if reports is not None else None,
                          report_drafts=report_drafts,
                          trial=build_trial(config, projects, resolved),
                          standby=Standby(projects, resolved, config.api_keys),
                          keeping=keeping, search_daily=search_daily,
                          board_periods=BoardPeriods(projects),
                          brand_views=watch, manual=manual, ops=ops,
                          # 行业知识页（12-18）：只要写作台接上了就有，不靠飞书的登记表。
                          knowledge=build_knowledge(config, projects, desk))
    cache.start()
    if search_daily is not None:
        search_daily.prime()
    if manual is not None:
        manual.prime()
    # 日志和余额也先在后台取一趟：第一个打开面板的人不用等 Railway 和两家余额接口。
    if logs.enabled:
        logs.prime()
    if balances.enabled:
        balances.prime()
    if resolutions.enabled:
        # 先把「已解决」读进来，第一个打开面板的人就不用等这一趟飞书。
        threading.Thread(target=resolutions.snapshot, daemon=True).start()
    if closes is not None:
        # 每期结算（北京时间 16:00）后记一笔各项目的数，给「比上一期」用。
        threading.Thread(target=closes.run, args=(cache,), name="panel-closes",
                         daemon=True).start()
    if watch is not None:
        threading.Thread(target=watch.run, name="panel-brand-views", daemon=True).start()
    print(f"面板已启动：0.0.0.0:{config.port}"
          f"（缓存 {config.cache_seconds:.0f} 秒刷一次，"
          + (f"{config.idle_minutes:g} 分钟没人看就停，有人来先取一趟新的，"
             if config.idle_minutes else "一直刷，")
          + f"评论区快照{'展示' if config.show_digest else '不展示'}，"
            "负面评论快照在待办详情里展示）", flush=True)
    # 不打标题本身（真名字只在 Railway 变量里），只说用的是哪一个。
    print("工作台首页（/）：三张卡进监控面板（/monitor）、运营面板（/ops）、策略面板（/strategy），不读数据；标题"
          + ("是默认的「系统工作台」" if config.portal_title == panel_view.PORTAL_TITLE
             else "取自 PANEL_PORTAL_TITLE"), flush=True)
    if logs.enabled:
        print("Railway 日志：已接入", flush=True)
    else:
        print(f"Railway 日志：未接入（差 "
              f"{'、'.join(config.railway.missing())}）", flush=True)
    if projects.enabled:
        print("在面板上加表删表：已就绪", flush=True)
    else:
        print(f"在面板上加表删表：未就绪（{projects.why_disabled()}）", flush=True)
    print("⚠ 这个进程不发巡检付费请求：要刷新就在飞书表里勾「排队刷新」，"
          "由 cron 那个服务处理", flush=True)
    print("搜索可见试跑：" + ("已就绪（只有人在页面上点了确认才发请求，上限 280 次 / ¥20）"
          if projects.enabled else "未就绪（要先配 FEISHU_REGISTRY）"), flush=True)
    print("搜索可见日检：" + ("策略面板只读 cron 写的结果，这个进程不发搜索请求"
          if search_daily is not None else "未就绪（要先配 FEISHU_REGISTRY）"), flush=True)
    print("搜索指数（每周一贴）：" + ("监控面板后台读「linkcheck · 人工填的数」那张表；表要人在那一块点「建表」才建"
          if manual is not None else "未就绪（要先配 FEISHU_REGISTRY）"), flush=True)
    print("运营面板（/ops）：" + (("写「项目要事」表；写作台" + ("已接上" if desk is not None
                                                          else "没接上（OPS_DESK_URL、OPS_DESK_TOKEN 没配齐，文件照存）")
                                  + "；AI 找节点和指标" + ("已接上（人点了才调，每天最多 "
                                                           f"{ops_ai.DAILY_CAP} 次）" if ops_drafts is not None
                                                           else "没开（没配 DEEPSEEK_API_KEY）"))
                                 if ops is not None else "未就绪（要先配 FEISHU_REGISTRY）"), flush=True)
    print("品牌对外视图：" + ("每天查一遍「帖子清单」开头的视图露没露名单以外的列，补列时新列自动藏"
          if watch is not None else "未就绪（要先配 FEISHU_REGISTRY）"), flush=True)
    print("DeepSeek 日报草稿：" + ("已接入 deepseek-flash（单项目日报里人点了「AI 归纳」才调，"
                                  f"每天最多 {report_drafts.daily_cap} 次）"
          if report_drafts is not None else "未配置 DEEPSEEK_API_KEY"), flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\n收到中断，关闭面板", flush=True)
    finally:
        cache.stop()
        server.server_close()
    return 0
