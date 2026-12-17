#!/usr/bin/env python3
"""命令行入口。

    python3 cli.py doctor              # 体检：不花积分，检查配置/权限/字段是否齐全
    python3 cli.py sweep               # 分层巡检：只刷到期的行
    python3 cli.py queue               # 只刷勾了「排队刷新」的行
    python3 cli.py row <record_id>...  # 刷指定行（无视冷却和分层节流）
    python3 cli.py estimate            # 只估算这一轮要花多少钱，不发请求
    python3 cli.py serve               # 起监控面板（常驻；不刷表、不发巡查的付费请求）
    python3 cli.py init-registry       # 建那张存表清单的飞书表（这辈子跑一次）
    python3 cli.py chats               # 列出应用所在的群和 chat_id（给新建表开群编辑权限用）
    python3 cli.py search-trial --dry-run   # 搜索可见试跑：先看会查什么、花多少（不花钱）
    python3 cli.py search-trial             # 真跑一轮（手工起，有硬上限，见 docs/搜索可见试跑.md；
                                            # 照着点的同事和运营不用命令行，在面板「搜索可见试跑」那一栏点）

sweep 收尾顺手做搜索可见日检（设了 SEARCH_VISIBILITY_MONTHLY_CAP_YUAN 才做，见 docs/面板.md）。

多表：设 FEISHU_TABLES 一次巡查多张表（见 .env.example），上面每个命令都会
逐表执行；`--table 标签` 可以只跑其中某几张（逗号分隔）。
单表继续用 FEISHU_APP_TOKEN + FEISHU_TABLE_ID，行为不变。

配置走环境变量，见 .env.example。
"""

from __future__ import annotations

import json
import os
import re
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from typing import Any

from xhsearch import (channels, daily_report, feishu, keep, negatives as negatives_mod, panel_settings,
                      providers, rows as rows_mod, runlock, runner, schema, standby,
                      tablespec)
from xhsearch.config import Budget, Channels, Settings
from xhsearch.envfile import load_dotenv


def _env(name: str, *, required: bool = True, default: str = "") -> str:
    value = os.environ.get(name, default).strip()
    if required and not value:
        sys.exit(f"缺少环境变量 {name}（参考 .env.example）")
    return value


def _numeric_env(name: str, cast, default, *, minimum=None, maximum=None):
    """数值型环境变量，带合法区间。

    越界**拒绝**而不是静默 clamp：clamp 会让人以为自己设的值生效了，
    然后按一个从没生效过的配置去解释运行结果。

    没有边界检查时，这里接受过 `MAX_CONCURRENCY=1000`（线程/FD 耗尽 +
    把供应商限流打出来）和 `SOFT_DEADLINE_SECONDS=-1`（每一行都立刻
    「留待下一轮」，任务表面正常、实际一行都不刷）。
    """
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = cast(raw)
    except ValueError:
        sys.exit(f"环境变量 {name} 的值 {raw!r} 不是数字（参考 .env.example）")
    if value != value or value in (float("inf"), float("-inf")):
        sys.exit(f"环境变量 {name} 的值 {raw!r} 不是有限数字")
    if minimum is not None and value < minimum:
        sys.exit(f"环境变量 {name} 的值 {raw} 太小，合法区间是 "
                 f"[{minimum}, {maximum if maximum is not None else '∞'}]")
    if maximum is not None and value > maximum:
        sys.exit(f"环境变量 {name} 的值 {raw} 太大，合法区间是 "
                 f"[{minimum if minimum is not None else '-∞'}, {maximum}]")
    return value


def _apply_endpoint_overrides() -> None:
    """按部署位置切 TikHub 的接入域名。

    对方文档要求「请勿跨区使用，会影响访问速度」：
        境内（国内 VPS）        → api.tikhub.dev（默认，不用设）
        境外（Railway、Actions）→ TIKHUB_BASE=https://api.tikhub.io

    只放行 HTTPS + 官方域名：改 base 等于改「API Key 发到哪台机器」，
    一个拼错的域名就是把生产 Key 明文送给别人。真要指到自建代理，
    显式设 ALLOW_UNSAFE_ENDPOINT_OVERRIDE=1。
    """
    unsafe = os.environ.get("ALLOW_UNSAFE_ENDPOINT_OVERRIDE", "").strip() in ("1", "true", "yes")
    raw = os.environ.get("TIKHUB_BASE", "")
    try:
        providers.set_tikhub_base(raw, allow_unsafe=unsafe)
    except providers.EndpointRejected as exc:
        sys.exit(f"TIKHUB_BASE 被拒绝：{exc}")
    if unsafe and raw.strip():
        print(f"⚠️⚠️ 已允许非官方 TikHub 端点：{providers.TIKHUB_BASE}"
              "——API Key 会发到这个地址，确认这是你自己的机器")


def load_env_or_exit() -> None:
    """读 .env，**看不懂的行当场拒跑**。

    本地跑时把仓库根的 .env 补进环境变量（已存在的环境变量优先）。
    Railway / Actions 由平台注入，这一步是空操作。

    为什么是拒跑而不是提示：严格解析器只有在调用方真的去看 issues 时才有意义。
    悄悄跳过一行畸形配置，产生的是一个「看起来配好了、实际值不对」的部署——
    比如 `MAX_YUAN_PER_RUN="10`（引号没配对）会被跳过，于是这一轮按
    「不限金额」跑，而运维以为自己设了上限。这正是这套严格解析要消灭的东西。
    """
    issues: list[str] = []
    load_dotenv(issues=issues)
    if issues:
        print("❌ .env 里有看不懂的行，已拒绝启动（怕你以为配好了、其实没生效）：")
        for problem in issues:
            print(f"  · {problem}")
        sys.exit("修好这些行再跑；语法说明见 .env.example 和 xhsearch/envfile.py")


def apply_pricing_overrides() -> None:
    """计价参数的环境变量覆盖。供应商改价时不用改代码重新发版。

    公开（不带下划线）是给 tools/estimate_cost.py 用的：两个入口必须共用
    同一份覆盖逻辑，否则运维改完价格之后，生产预算用新价、
    月度成本规划脚本还在报编译进代码的旧价。
    """
    overrides = {}
    if os.environ.get("TIKHUB_USD_XHS", "").strip():
        overrides["xhs"] = _numeric_env("TIKHUB_USD_XHS", float, None, minimum=0.0000001)
    if os.environ.get("TIKHUB_USD_DOUYIN", "").strip():
        overrides["douyin"] = _numeric_env("TIKHUB_USD_DOUYIN", float, None, minimum=0.0000001)
    try:
        providers.set_pricing(
            usd_to_cny=(_numeric_env("USD_TO_CNY", float, None, minimum=0.01, maximum=100.0)
                        if os.environ.get("USD_TO_CNY", "").strip() else None),
            tikhub_usd=overrides or None,
            socialdatax_yuan=(_numeric_env("SOCIALDATAX_YUAN", float, None, minimum=0.0000001)
                              if os.environ.get("SOCIALDATAX_YUAN", "").strip() else None),
        )
    except ValueError as exc:
        sys.exit(f"计价配置不合法：{exc}")


def _api_keys() -> dict[str, str]:
    """双通道的凭据。两个都配就自动开降级；只配一个也能跑。

    环境变量名和供应商名一一对应，加第三家时不用改这里的结构。
    """
    keys = {
        providers.TIKHUB: os.environ.get("TIKHUB_API_KEY", "").strip(),
        providers.SOCIALDATAX: os.environ.get("SOCIALDATAX_API_KEY", "").strip(),
    }
    return {k: v for k, v in keys.items() if v}


# 解析和校验都在 xhsearch/tablespec.py（注册表和面板要用同一套：报错文案不能漂、
# 安全校验不能漏）。这两个名字保留成别名，旧调用点和旧测试不用改。
valid_token = tablespec.valid_token
_TOKEN_RE = tablespec._TOKEN_RE


def _tables_from_env(environ) -> list:
    """解析要巡查的表清单，返回 `[tablespec.TableTarget, ...]`。

    返回 TableTarget 而不是三元组，是为了**保住 `route`**（原链接走的是
    /base/ 还是 /wiki/）。接口两种 token 通用，浏览器地址不通用——丢了它，
    用 wiki 链接登记的项目在面板上「去这一行」会指向打不开的地址，
    而行级直达是这个面板一半的价值。

    多表用 FEISHU_TABLES，**分号或换行**分隔，每一项的写法见
    `tablespec.parse_target`。标签用在日志分节和 `--table` 筛选上。

    单表继续用 FEISHU_APP_TOKEN + FEISHU_TABLE_ID；两种都配了以
    FEISHU_TABLES 为准。所有表共用同一个飞书应用（App ID/Secret），
    应用要逐张表「添加文档应用」授权。

    **这里的失败一律 `sys.exit`**：环境变量是部署方填的，填错了整个进程就该
    起不来。注册表那条路不一样——那是运营填的，一行错不该让其余表停摆，
    所以它自己 catch `BadTarget` 把那一行标成配置有误（见 xhsearch/registry.py）。
    """
    spec = environ.get("FEISHU_TABLES", "").strip()
    if spec:
        try:
            targets = tablespec.parse_many(spec)
        except tablespec.BadTarget as exc:
            sys.exit(f"FEISHU_TABLES 里有一项解析不了：{exc}（参考 .env.example）")
        if not targets:
            sys.exit("FEISHU_TABLES 设了但一张表都没解析出来，检查格式（参考 .env.example）")
        problem = tablespec.find_duplicate(targets)
        if problem:
            sys.exit(f"FEISHU_TABLES 里 {problem}")
        return targets

    app_token = environ.get("FEISHU_APP_TOKEN", "").strip()
    table_id = environ.get("FEISHU_TABLE_ID", "").strip()
    if not app_token or not table_id:
        sys.exit("没配任何表：多表设 FEISHU_TABLES，单表设 "
                 "FEISHU_APP_TOKEN + FEISHU_TABLE_ID（参考 .env.example）")
    for what, token in (("FEISHU_APP_TOKEN", app_token), ("FEISHU_TABLE_ID", table_id)):
        if not tablespec.valid_token(token):
            sys.exit(f"{what} 不合法：{token!r}。飞书的 token 只会是字母和数字")
    return [tablespec.TableTarget(table_id, app_token, table_id)]


def _registry_table(app_id: str, app_secret: str) -> feishu.Bitable | None:
    """FEISHU_REGISTRY 指向的那张表，没配返回 None。"""
    spec = os.environ.get("FEISHU_REGISTRY", "").strip()
    if not spec:
        return None
    try:
        target = tablespec.parse_target(spec, default_label="registry")
    except tablespec.BadTarget as exc:
        sys.exit(f"FEISHU_REGISTRY 看不懂：{exc}")
    return feishu.Bitable(app_id=app_id, app_secret=app_secret,
                          app_token=target.app_token, table_id=target.table_id)


def _daily_journal():
    """与面板共用注册表 base 的留痕表；没有注册表时不猜业务表写入位置。"""
    if not os.environ.get("FEISHU_REGISTRY", "").strip():
        print("⚠ 未配置 FEISHU_REGISTRY：本轮照常巡检，但不保存日报留痕，历史不可追溯")
        return None
    app_id, app_secret = _env("FEISHU_APP_ID"), _env("FEISHU_APP_SECRET")
    registry_table = _registry_table(app_id, app_secret)
    workspace = feishu.Workspace(app_id=app_id, app_secret=app_secret)
    # workspace.table 共用同一份 token：每次留痕都新建 Bitable 会各取一次 token，
    # 一轮下来一半的飞书调用都在取 token。
    return daily_report.Journal(workspace, workspace.table, registry_table.app_token)


def _panel_store(*, log=print) -> "panel_settings.SettingsStore | None":
    """注册表 base 里那张「面板设置」表（xhsearch/panel_settings.py）。没配 FEISHU_REGISTRY
    返回 None；FEISHU_REGISTRY 写得看不懂照旧直接退出（_registry_table）。"""
    if not os.environ.get("FEISHU_REGISTRY", "").strip():
        return None
    app_id, app_secret = _env("FEISHU_APP_ID"), _env("FEISHU_APP_SECRET")
    registry_table = _registry_table(app_id, app_secret)
    workspace = feishu.Workspace(app_id=app_id, app_secret=app_secret)
    return panel_settings.SettingsStore(workspace, workspace.table, registry_table.app_token,
                                        log=log)


def _comment_extra_budget(settings: Settings, mode: str) -> "runner.CommentExtraBudget | None":
    """评论多翻页（W-66）这一轮用的月账本。没开（默认）或 estimate 返回 None。

    账本存哪：设了 COMMENT_EXTRA_STATE_PATH 就存那个文件；没设、配了 FEISHU_REGISTRY 就存登记表
    base 的「面板设置」；都没有就退回运行租约旁边的临时目录。在 Railway 上文件账本留不住
    （见 _ephemeral_ledger）——那样月上限每轮清零，这一轮就不翻页：给一个零额度的账本，
    runner.refresh 不会再按 settings 自己建一份。
    """
    if mode == "estimate" or settings.comment_max_pages <= 1 or settings.comment_extra_monthly_cap_yuan <= 0:
        return None
    store = None if settings.comment_extra_state_path else _panel_store(log=lambda _m: None)
    fallback_path = (
        "" if (settings.comment_extra_state_path or store is not None)
        else os.path.join(os.path.dirname(runlock.default_path()), "comment_extra_budget.json")
    )
    problem = _ephemeral_ledger(settings.comment_extra_state_path or fallback_path)
    if problem:
        print(f"❌ 评论多翻页本轮不开（只看第 1 页，巡查照常）：{problem}")
        return runner.CommentExtraBudget(0.0)
    return runner.CommentExtraBudget.from_settings(
        settings, settings_store=store, default_state_path=fallback_path)


def _ephemeral_ledger(path: str) -> str:
    """评论多翻页的月账本文件在 Railway 上会不会每轮清零。会就返回原因，不会返回空串。

    Railway 的 cron 每 5 分钟起一个新容器、跑完就退，容器里写的文件下一轮就没了；只有这个服务
    挂了 Volume（Railway 注入 RAILWAY_VOLUME_MOUNT_PATH）、账本又在挂载目录下才留得住。
    不在 Railway 上（没有 RAILWAY_ENVIRONMENT_NAME）不管：本地和 VPS 的目录由部署方负责。
    """
    if not path or not os.environ.get("RAILWAY_ENVIRONMENT_NAME", "").strip():
        return ""
    mount = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
    if mount:
        real_mount = os.path.realpath(mount)
        try:
            if os.path.commonpath([real_mount, os.path.realpath(path)]) == real_mount:
                return ""
        except ValueError:       # 不在同一个盘符上（Windows）
            pass
    where = "不在这个服务挂的 Volume 目录下" if mount else "存在容器里，这个服务没挂 Volume"
    return (f"月账本文件{where}，Railway 每轮都是新容器，「本月上限」会变成每轮上限。"
            "把 COMMENT_EXTRA_STATE_PATH 留空、配上 FEISHU_REGISTRY（账本存进登记表 base 的「面板设置」），"
            "或者指到 Volume 挂载目录下")


def _negative_ledger(settings: Settings):
    """开了最新评论的表要攒负面评论（xhsearch/negatives.py），存在注册表 base 的
    「面板设置」里。没配注册表就攒不了：照老办法只看这一轮的命中，说一声。"""
    store = _panel_store()
    if store is None:
        print("⚠ 未配置 FEISHU_REGISTRY：开了「最新评论门槛」「楼中楼展开条数」的表攒不了负面评论，"
              "「负面状态」只按这一轮看到的写")
        return None
    return negatives_mod.Ledger(store, settings)


def _read_standby_cell() -> str | None:
    """面板上那个「SocialDataX 备用通道」开关此刻存的原文（没有那一行 = None）。

    只读这一个键（带筛选条件去读）：「面板设置」里还存着试跑的账本分段，整张表拉回来
    是几十万字，每五分钟一轮不值。读不到就抛，由 standby.resolve 按「关」处理。
    """
    store = _panel_store(log=lambda _message: None)
    if store is None:
        raise LookupError("没配 FEISHU_REGISTRY，面板上的开关没地方存；"
                          f"要常开就设 {standby.ENV}=on")
    return store.read_one(standby.KEY)


def _read_keep(*, quiet: bool = False, store=None) -> keep.Book:
    """「老帖继续查」名单（面板上点的，见 xhsearch/keep.py）。只读这一个键。

    没配 FEISHU_REGISTRY = 没有名单，空的、不说话。读不到 = 这一轮**一篇都不多查**：
    返回带着原因的空名单，日志里说一句（quiet=True 不说：面板每分钟取一次数，
    每次都说一遍只会把日志淹掉）。`store` 给面板用：启动时建好一份，每次取数复用。
    """
    try:
        if store is None:
            store = _panel_store(log=lambda _message: None)
        if store is None:
            return keep.Book()
        book = keep.parse(store.read_one(keep.KEY))
    except Exception as exc:                                    # noqa: BLE001
        if not quiet:
            print(f"⚠ 读不到「老帖继续查」名单（{type(exc).__name__}: {exc}）："
                  "这一轮满归档天数的帖子一篇都不查（不多花钱），下一轮再读")
        return keep.unreadable(f"{type(exc).__name__}: {exc}")
    if not quiet:
        line = f"⚙ 老帖继续查：名单上 {len(book.entries)} 篇（上限 {keep.MAX_POSTS}）"
        if book.over_cap:
            line += f"；超出上限 {len(book.over_cap)} 篇没算"
        if book.dropped:
            line += f"；{book.dropped} 条坏了没认"
        print(line)
    return book


def _apply_standby(settings: Settings, api_keys: dict[str, str]):
    """按面板上的开关定这一轮 SocialDataX 当不当备胎（见 xhsearch/standby.py）。

    → (settings, State)；SocialDataX 在哪个平台上都不是备胎（没配它的 Key、或者它就是
    主通道）时开关管不着，不读飞书，State 是 None。
    """
    if not standby.standby_platforms(settings.channels, api_keys):
        return settings, None
    try:
        state = standby.resolve(os.environ, _read_standby_cell)
    except ValueError as exc:
        sys.exit(f"❌ {exc}")
    settings.channels = standby.apply(settings.channels, api_keys, state.enabled)
    return settings, state


def _journal_report(journal, table, report, run_id: str, *, started: bool = True,
                    mode: str = "") -> bool:
    """先保存成功扫描，再闭合批次；失败不挡业务表写回，但必须返回失败。"""
    if journal is None:
        return True
    try:
        events = [{**out.scan_event, "table_id": table.table_id}
                  for out in (report.outcomes if report is not None else [])
                  if out.scan_event is not None]
        if events:
            journal.append(events)
        # 若预先写 run_start 失败，留下明确 gap，而不是用 run_end 假装本轮完整。
        closing = {"type": "run_end" if started else "gap",
                   "at": int(time.time() * 1000), "table_id": table.table_id,
                   "run_id": run_id, "mode": mode,
                   "reason": "本轮开始留痕失败" if not started else ""}
        # 这一轮这张表熔断了没有（日报「有没有熔断轮」那一句靠它）。在跨表熔断和写回
        # 之后才走到这里，值是定下来的；样本是这张表在作废之前记下的。gap 那条不带。
        if started and isinstance(getattr(report, "breaker_tripped", None), bool):
            closing.update(breaker_tripped=report.breaker_tripped,
                           breaker_gone=report.breaker_gone,
                           breaker_attempted=report.breaker_attempted)
            if report.breaker_tripped and getattr(report, "breaker_scope", ""):
                closing["breaker_scope"] = report.breaker_scope
        journal.append([closing])
        if events:
            print(f"🧾 已留痕 {len(events)} 条成功扫描；日报按帖子和评论分别去重")
        return started
    except Exception as exc:  # noqa: BLE001
        print(f"❌ 日报留痕写入失败：{type(exc).__name__}: {exc}；"
              "本轮业务结果继续写回，日报统计可能不全，请检查「巡检留痕」及运行日志")
        return False


def _journal_upkeep(journal) -> None:
    """sweep 顺手清理「巡检留痕」（表写满了另有自动换表，见 daily_report.Journal）。
    失败只打警告：这是记账的维护，不是巡检本身，不改退出码。"""
    try:
        result = journal.prune(int(time.time() * 1000))
        if result.get("deleted"):
            print(f"🧹 巡检留痕清理：删掉 {result['deleted']} 行超期记录"
                  + (f"，旧处理状态里被后来状态盖掉的 {result['folded']} 条合并掉了"
                     if result.get("folded") else ""))
    except Exception as exc:  # noqa: BLE001
        print(f"⚠ 巡检留痕清理没做成：{type(exc).__name__}: {exc}；下一轮 sweep 再试")


class NoTables(RuntimeError):
    """一张能巡查的表都没有。`str(exc)` 是可以直接给人看的中文。"""


def _entries_or_raise(app_id: str, app_secret: str, *,
                      allow_empty: bool = False) -> list:
    """表清单（`TableTarget` 列表）：优先注册表，读不到就退回 FEISHU_TABLES
    并**大声警告**。走不通时 `raise NoTables`，不 `sys.exit`。

    ⚠️ **绝不静默降级成零张表。** 那种失败长这样：进程正常退出、日志一切
    正常、退出码 0，而实际一行都没刷。等有人发现的时候已经过去几天了。

    `allow_empty` 只给 `serve` 用：面板存在的意义之一就是**在上面加第一张
    表**，而刚 `init-registry` 出来的注册表是空的。在这条路上拒绝启动，
    等于「要用面板加表，得先有表」——那一整块功能根本走不到。
    停用最后一个项目之后同样再也起不来。付费的那几条命令（sweep / queue /
    estimate）不给这个开关，零表照旧拒跑。

    抛异常而不是 `sys.exit`：面板的后台刷新线程会调它，而 `sys.exit` 在
    子线程里只是悄悄杀掉那个线程——页面会一直显示上一份快照，看着一切正常。
    """
    registry = _registry_table(app_id, app_secret)
    if registry is None:
        _REGISTRY_ROWS.clear()
        _REGISTRY_DISABLED.clear()
        return _tables_from_env(os.environ)

    from xhsearch import registry as registry_mod
    try:
        entries = registry_mod.read(registry)
    except Exception as exc:                                    # noqa: BLE001
        print(f"⚠ 读不到登记表（{exc}）")
        if os.environ.get("FEISHU_TABLES", "").strip() or \
                os.environ.get("FEISHU_APP_TOKEN", "").strip():
            print("  退回环境变量里的表清单。**这份清单可能是旧的**——"
                  "在登记表里停用过的表会在这一轮复活并花钱，注意看下面刷了哪些表")
            # 上一次读到的逐表阈值一并丢掉。cron 每轮是全新进程，读不到注册表
            # 就是「没有逐表覆盖」；面板是常驻的，留着上一次的会让它和 cron
            # 用不同的口径算同一张表——而面板正是用来看这件事的。
            _REGISTRY_ROWS.clear()
            _REGISTRY_DISABLED.clear()
            return _tables_from_env(os.environ)
        raise NoTables("  而且没有 FEISHU_TABLES 可以兜底。本轮拒跑——"
                       "静默跑成「零张表」比报错难发现得多") from exc

    for entry in entries:
        if entry.problem:
            print(f"⚠ 登记表里「{entry.label or entry.record_id}」这一行有问题，"
                  f"本轮跳过：{entry.problem}")
    _REGISTRY_ROWS.clear()
    _REGISTRY_ROWS.update({e.table_id: e for e in entries if e.usable})
    # 只记「人主动停用」的：配置有误的那些上面已经逐行打印过，
    # 面板的「项目」清单里也红着，不是同一件事。
    _REGISTRY_DISABLED[:] = [e.label or e.table_id or e.record_id
                             for e in entries if not e.enabled]
    usable = registry_mod.to_targets(entries)
    if not usable and not allow_empty:
        raise NoTables(f"登记表里没有一张可用的表（共 {len(entries)} 行，"
                       "要么没勾「启用」，要么配置有误）。本轮拒跑")
    return usable


def _entries(app_id: str, app_secret: str) -> list:
    """`_entries_or_raise` 的 `sys.exit` 版。付费命令走这条。"""
    try:
        return _entries_or_raise(app_id, app_secret)
    except NoTables as exc:
        sys.exit(str(exc))


# 注册表里那一行，按 table_id 索引。逐表阈值从这儿来；没用注册表时是空的。
_REGISTRY_ROWS: dict[str, Any] = {}
# 注册表里**停用了**的表的名字。面板要把它们写在页面上：停用的表是从页面
# 整体消失的，不说一句，「停用了」和「读不到了」在运营眼里长得一模一样。
# 和 _REGISTRY_ROWS 同一处更新、同一处清空。
_REGISTRY_DISABLED: list[str] = []


def _tables(selected: list[str] | None = None) -> list[tuple[str, feishu.Bitable]]:
    app_id = _env("FEISHU_APP_ID")
    app_secret = _env("FEISHU_APP_SECRET")
    return _bitables(_env_filtered(_entries(app_id, app_secret), selected),
                     app_id, app_secret)


def _env_filtered(targets: list, selected: list[str] | None) -> list:
    """按 `--table` 筛。指定了不存在的标签就退出——静默跑成别的表更糟。"""
    if not selected:
        return targets
    by_label = {t.label: t for t in targets}
    missing = [s for s in selected if s not in by_label]
    if missing:
        sys.exit(f"--table 指定的表不存在：{'、'.join(missing)}。"
                 f"可选：{'、'.join(t.label for t in targets)}")
    return [by_label[s] for s in selected]


def _bitables(targets: list, app_id: str, app_secret: str
              ) -> list[tuple[str, feishu.Bitable]]:
    workspace = feishu.Workspace(app_id, app_secret)
    return [(t.label, workspace.table(t.app_token, t.table_id, route=t.route)) for t in targets]


def _bool_env(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    sys.exit(f"环境变量 {name} 的值 {raw!r} 看不懂，填 1/0（或 true/false）")


# INFERRED_PUBLISH_MARGIN_DAYS 的上限。tools/check_id_time.py 的建议值不会超过它——
# 超过了照着改，cron 和面板两个服务都会起不来。
INFERRED_MARGIN_MAX_DAYS = 60


def build_settings() -> Settings:
    _apply_endpoint_overrides()
    apply_pricing_overrides()
    settings = Settings()
    # 独立服务跑批量不需要软截止（那是给有执行时限的运行时准备的）。
    # 负数会让每一行立刻「留待下一轮」——一个看起来在跑、实际一行都不刷的任务。
    settings.soft_deadline_seconds = _numeric_env(
        "SOFT_DEADLINE_SECONDS", float, 0.0, minimum=0.0, maximum=86400.0)
    # 上限 3 是 SocialDataX 官方 skill 的明文要求（最多 3 并发，不要突发请求）。
    settings.max_concurrency = _numeric_env(
        "MAX_CONCURRENCY", int, settings.max_concurrency, minimum=1, maximum=3)
    settings.detail_within_days = _numeric_env(
        "DETAIL_WITHIN_DAYS", int, settings.detail_within_days, minimum=0, maximum=3650)
    # 小红书「评论接口报有评论、却一条都不给」时补查一次 detail（见 config.Settings）。
    settings.hidden_comments_detail = _bool_env(
        "HIDDEN_COMMENTS_DETAIL", settings.hidden_comments_detail)
    # 小红书每次巡查都查一次对外可见性（见 config.Settings.visibility_check）。
    settings.visibility_check = _bool_env("VISIBILITY_CHECK", settings.visibility_check)
    # 评论默认排序多翻页开关（W-66，默认 1 = 不翻页、0 元新增成本；> 1 还要配正数的每月上限才生效）。
    settings.comment_max_pages = _numeric_env(
        "COMMENT_MAX_PAGES", int, settings.comment_max_pages, minimum=1, maximum=50)
    settings.comment_extra_monthly_cap_yuan = _numeric_env(
        "COMMENT_EXTRA_MONTHLY_CAP_YUAN", float, settings.comment_extra_monthly_cap_yuan,
        minimum=0.0, maximum=5000.0)
    settings.comment_extra_state_path = os.environ.get("COMMENT_EXTRA_STATE_PATH", "").strip()
    # 「发布时间」空着时，按链接 ID 推发布时刻的保守量（天）。默认 14，照顾定时发布；
    # 改之前先跑 tools/check_id_time.py 看你们的表里 ID 时间和发布时间最多差几天。
    settings.refresh.inferred_publish_margin_days = _numeric_env(
        "INFERRED_PUBLISH_MARGIN_DAYS", int, settings.refresh.inferred_publish_margin_days,
        minimum=0, maximum=INFERRED_MARGIN_MAX_DAYS)
    # 到期判断的余量（分钟）。sweep 一天只在固定几个时刻跑时设 30，见
    # config.RefreshTiers.due_slack_minutes；每 5 分钟跑一次的标准部署不用设。
    settings.refresh.due_slack_minutes = _numeric_env(
        "DUE_SLACK_MINUTES", int, settings.refresh.due_slack_minutes,
        minimum=0, maximum=120)
    # 「评估中」的增长判据（见 config.Thresholds.eval_*）：满多少小时开始看、
    # 窗口多长、一个窗口里至少涨几条才算还在涨。
    settings.thresholds.eval_min_gain = _numeric_env(
        "EVAL_MIN_GAIN", int, settings.thresholds.eval_min_gain, minimum=1, maximum=100000)
    settings.thresholds.eval_start_hours = _numeric_env(
        "EVAL_START_HOURS", int, settings.thresholds.eval_start_hours,
        minimum=1, maximum=24 * 365)
    settings.thresholds.eval_window_hours = _numeric_env(
        "EVAL_WINDOW_HOURS", int, settings.thresholds.eval_window_hours,
        minimum=1, maximum=24 * 30)
    # 机器打的「疑似限流」，评论数回到掉量前的多少算恢复（见 config.Thresholds）。
    # 下限 0.5：再低就和「掉了一半判限流」那条线重叠，刚打上下一轮就摘。
    settings.thresholds.throttle_recovery_ratio = _numeric_env(
        "THROTTLE_RECOVERY_RATIO", float, settings.thresholds.throttle_recovery_ratio,
        minimum=0.5, maximum=1.0)

    # —— 单轮硬预算（0 = 不限）——
    settings.budget = Budget(
        max_records_per_run=_numeric_env("MAX_RECORDS_PER_RUN", int, 0, minimum=0),
        max_calls_per_run=_numeric_env("MAX_CALLS_PER_RUN", int, 0, minimum=0),
        max_yuan_per_run=_numeric_env("MAX_YUAN_PER_RUN", float, 0.0, minimum=0.0),
    )

    # —— 评论区快照的数据最小化开关 ——
    settings.digest.show_author_name = _bool_env(
        "DIGEST_SHOW_AUTHOR_NAME", settings.digest.show_author_name)
    settings.digest.show_ip_location = _bool_env(
        "DIGEST_SHOW_IP_LOCATION", settings.digest.show_ip_location)

    # —— 日志里时间按哪个时区打印（只影响打印，见 config.Display）——
    # 默认 +8：飞书国内租户就是按北京时间渲染「最近检查时间」的，
    # 而容器日志的时间戳是 UTC——不对齐的话两边差 8 小时，谁看都对不上。
    settings.display.utc_offset_hours = _numeric_env(
        "DISPLAY_UTC_OFFSET", float, settings.display.utc_offset_hours,
        minimum=-12.0, maximum=14.0)

    # —— 最低热度档「观察中」的名字；留空 = 关掉这一档 ——
    # 关掉之后冷启动窗口内的新帖又会一个标签都不打（`流量状态` 留空），
    # 所以默认开着。改名要**同时**去飞书把多选选项建好，否则机器写不进去
    # （会被安全跳过并在「诊断信息」里说明，不会写坏表）。
    raw_observing = os.environ.get("TAG_OBSERVING")
    if raw_observing is not None:
        default_observing = settings.tags.observing
        settings.tags.observing = raw_observing.strip()
        if settings.tags.observing != default_observing:
            # 改名或关掉，都要把**旧名字**留在机器命名空间里，下一轮才摘得掉。
            # 漏了这一条，已经写出去的「观察中」就掉到命名空间外面，
            # 被 merge 当成人工标签保护起来——于是一行会同时挂着「观察中」和
            # 改名后的（或升上去的）档位，两个热度档并排，棘轮形同虚设。
            settings.tags.retired = tuple(
                dict.fromkeys((*settings.tags.retired, default_observing)))

    # CHANNEL_ORDER="xhs=tikhub,socialdatax; douyin=tikhub"
    # 想把某个平台钉死在一家时用，不改代码。
    # 在**默认配置的基础上合并**：只写 douyin 就只改 douyin，
    # 没提到的平台保持默认双通道——整体替换会让缺席的平台静默退回
    # socialdatax 单通道，既贵又丢掉降级能力，且没有任何提示。
    spec = os.environ.get("CHANNEL_ORDER", "").strip()
    if spec:
        order = dict(Channels().order)
        for chunk in spec.split(";"):
            if not chunk.strip():
                continue
            if "=" not in chunk:
                sys.exit(f"CHANNEL_ORDER 里这一段看不懂：{chunk.strip()!r}。"
                         "格式：平台=第一家,第二家；平台=……（参考 .env.example）")
            platform, names = chunk.split("=", 1)
            platform = platform.strip().lower()
            if platform not in ("xhs", "douyin"):
                sys.exit(f"CHANNEL_ORDER 里的平台 {platform!r} 不认识，可选：xhs、douyin")
            picked = [n.strip().lower() for n in names.split(",") if n.strip()]
            for name in picked:
                if name not in providers.REGISTRY:
                    sys.exit(f"CHANNEL_ORDER 里的供应商 {name!r} 不存在，"
                             f"可选：{'、'.join(sorted(providers.REGISTRY))}")
            if len(set(picked)) != len(picked):
                # 同一家写两遍 = 可降级错误发生后再打它一次，白花一次钱
                # 拿到同一个答案。这是配置笔误，报出来而不是默默去重。
                sys.exit(f"CHANNEL_ORDER 里 {platform} 的通道有重复："
                         f"{'、'.join(picked)}——同一家排两遍会重复花钱")
            if picked:
                order[platform] = picked
        settings.channels = Channels(order=order)
    return settings


# 表结构的期望值和体检判据都在 xhsearch/schema.py 里（面板也要用，
# 留在这里就是循环依赖）。这几个名字保留成别名：调用点和测试都不用改，
# 而「唯一一份定义」的性质没变。
_FIELD_TYPE_NAMES = schema.FIELD_TYPE_NAMES
_EXOTIC_UI_TYPES = schema.EXOTIC_UI_TYPES
_type_name = schema.type_name
_expected_schema = schema.expected_schema
_schema_problems = schema.schema_problems
_options_from_meta = schema.options_from_meta


def _doctor_table(settings: Settings, table: feishu.Bitable) -> int:
    """体检一张表（①token ②列名/类型/选项 ③试读），就地打印问题，返回问题数。"""
    f = settings.fields
    problems: list[str] = []

    print("① 取 tenant_access_token …", end=" ", flush=True)
    try:
        table.token()
        print("OK")
    except Exception as exc:
        print("失败")
        print(f"   {exc}")
        return 1

    print("② 全量字段体检（列名、类型、选项）…", end=" ", flush=True)
    meta = table.fields_meta()
    if not meta:
        # None（读失败）和空 dict（0 列）同罪：多维表格的主字段不可删，
        # 健康的表不可能一列都没有——空结果正是权限没配全的典型症状。
        print("读不到字段列表" if meta is None else "字段列表为空")
        problems.append(
            f"读不到字段列表。多半是应用没被加进这张多维表格："
            f"表格右上角「…」→「添加文档应用」把应用加成协作者。"
            f"若这张表开了「高级权限」，还要在高级权限里给应用「可管理」——"
            f"漏这一步的表现是读到空结果而不是报错。"
        )
    else:
        print(f"OK（表里共 {len(meta)} 列）")
        problems.extend(_schema_problems(settings, meta))
        # 只给下游用的两列缺了不算问题（老表照常跑），说一句就够。
        note = schema.downstream_note(schema.downstream_missing(settings, meta))
        if note:
            print(f"   {note}")

    print("③ 试读一行 …", end=" ", flush=True)
    try:
        # 只问表里真有的列。按名字请求一个不存在的列，飞书会整个 search 报
        # 1254045、一行都读不到——那时这一步会用一句原始 API 错误盖住②已经
        # 说清楚的「缺哪几列」，把「少建了一列」显示成「读不了表」。
        # 真正在跑的读侧（load_rows）本来就按 known_fields 过滤，这里对齐它。
        wanted = [c for c in f.must_read() if not meta or c in meta]
        sample = table.search(wanted, max_records=1)
        print(f"OK（读到 {len(sample)} 行）")
        if sample:
            present = set((sample[0].get("fields") or {}).keys())
            # 飞书不会为空单元格返回键，所以只能提示而不能断言。
            print(f"   本行有值的列：{'、'.join(sorted(present)) or '（全空）'}")
    except Exception as exc:
        print("失败")
        problems.append(str(exc))

    if problems:
        print(f"⚠ 这张表发现 {len(problems)} 个问题：")
        for index, problem in enumerate(problems, 1):
            print(f"  {index}. {problem}")
    else:
        print("✅ 这张表检查通过")
    return len(problems)


def _schema_settings(settings: Settings, table: feishu.Bitable) -> Settings:
    """体检这张表用的 Settings：全局那份 + 登记表里这张表的开关。

    体检要知道这张表开没开「搜索检查」（开了才查「搜索关键词」那一列在不在，
    见 schema.search_columns）。和 `settings_for_table` 是同一份覆盖，只是不打
    「用的是这张表自己的参数」那几行日志——体检的输出只说表有没有问题。
    没用登记表、或表不在登记表里：原样返回全局那份。
    """
    row = _REGISTRY_ROWS.get(table.table_id)
    if row is None:
        return settings
    from xhsearch import registry as registry_mod
    return registry_mod.apply_overrides(settings, row)


def cmd_doctor(selected: list[str] | None = None) -> int:
    """上线前体检。不花一分钱，但能挡掉九成的「配好了跑不通」。"""
    settings = build_settings()
    tables = _tables(selected)
    total = 0
    for index, (label, table) in enumerate(tables):
        if len(tables) > 1:
            print(("\n" if index else "") + f"━━━━ 表：{label} ━━━━")
        total += _doctor_table(_schema_settings(settings, table), table)

    print("\n④ 数据通道 …")
    keys = _api_keys()
    settings, standby_state = _apply_standby(settings, keys)
    if standby_state is not None:
        print(f"   SocialDataX 备用通道：{standby_state.describe()}")
    for platform in ("xhs", "douyin"):
        order = settings.channels.for_platform(platform)
        live = providers.usable_order(settings.channels, platform, keys)
        label = "小红书" if platform == "xhs" else "抖音"
        if not live:
            print(f"   {label}：❌ 配置的是 {'、'.join(order)}，但一个 Key 都没有")
            total += 1
        elif len(live) == 1:
            print(f"   {label}：⚠ 只有 {live[0]} 一条通道，它挂了这一轮就全丢")
        else:
            print(f"   {label}：✅ {live[0]} 为主，{'、'.join(live[1:])} 兜底")
    if keys:
        print(f"   已配置的 Key：{'、'.join(sorted(keys))}"
              "（是否有效需要真实调用一次才知道）")

    print("\n⑤ 单轮花费的上界 …")
    budget = settings.budget
    if budget.max_yuan_per_run:
        print(f"   ✅ 金额上限 ¥{budget.max_yuan_per_run:.2f}/轮")
    else:
        # 这一段存在的全部理由：没设上限时**以前一个字都不打**。
        # Budget.describe() 返回「无上限」，而运行时只在 != 无上限 时才打印
        # ——最危险的那种配置反而是最安静的。
        print("   ⚠️  没设 MAX_YUAN_PER_RUN：**单轮花费没有上界**")
        print("      「全表被误勾排队刷新」「最近检查时间列被清空」"
              "「上游故障导致每轮重刷」这三类事故，")
        print("      单轮成本都是没有上界的，而且都不会报错。"
              "建议按你们一轮的正常花费给 3–5 倍。")
        total += 0        # 不算问题，但要吵闹：拒跑是部署方的决定，不是这里的
    print(f"   行数上限：{budget.max_records_per_run or '无'}"
          f"   调用数上限：{budget.max_calls_per_run or '无'}")

    print()
    if total:
        print(f"共发现 {total} 个问题（明细见上）")
        return 1
    print("✅ 全部通过，可以开跑")
    return 0


def _refresh_table(mode: str, record_ids: list[str] | None, settings: Settings,
                   api_keys: dict[str, str], table: feishu.Bitable, now: datetime,
                   *, quiet_missing: bool = False,
                   deadline: float | None = None,
                   disabled: set[str] | None = None,
                   budget: runner.RunBudget | None = None,
                   stop: threading.Event | None = None,
                   share: runner.FetchShare | None = None,
                   watch: runner.ContractWatch | None = None,
                   estimate_seen: set | None = None,
                   before_scan=None,
                   negatives=None,
                   kept: "keep.Book | None" = None,
                   comment_extra_budget: runner.CommentExtraBudget | None = None):
    """在一张表上执行 mode 的**刷新阶段**（读表 + 打上游），不写回。

    返回（退出码, 找到的 record_id, 待刷行数, 预估元, 待写回材料）。
    待写回材料是 (report, fields_meta)，None 表示这张表本轮没有要写的
    （estimate、没有待刷行、缺列护栏拦下）。写回推迟到所有表都刷完之后
    （见 _run）：跨表熔断要先看全局样本再定罪，作废的判定不能已经落了表。

    quiet_missing：多表 row 模式下，某张表没有目标行属于正常（行在别的
    表里），静默跳过；缺不缺由调用方汇总所有表之后统一报。

    kept：「老帖继续查」名单（_read_keep 每轮读一次、各表共用）。只有 sweep / estimate 传。
    """
    print(f"读表（模式：{mode}）…")
    # 字段元数据读一次、处处共用：读侧过滤 search 请求的列（请求不存在的
    # 列会让整个 search 失败），写侧过滤还没建的机器列，两个选择列的
    # 选项清单也从同一份里取——省两次分页请求。
    fields_meta = table.fields_meta()
    if fields_meta is None:
        # 失败关闭（ROB-007）：元数据读不到时，读侧不知道该请求哪些列、
        # 写侧不知道该挡掉哪些列、两个选择列的选项清单也拿不到。
        # 原来的行为是「不过滤，宁可试着写」——那等于先花钱把整表刷一遍，
        # 再赌写回不会撞上不存在的列/选项。宁可这一轮不跑。
        print("❌ 读不到这张表的字段元数据（权限或网络问题），本轮不跑："
              "没有列清单就无法安全地读写，继续下去会先花钱、再赌写回。"
              "先跑 `python3 cli.py doctor` 看具体原因")
        return 1, set(), 0, (None if mode == "estimate" else 0.0), None
    known_fields = set(fields_meta)
    blockers = _scheduling_blockers(settings, fields_meta)
    if blockers and mode in ("sweep", "queue"):
        # 在**花钱之前**拦下来。这两列写不进去会让每一轮重新付费刷同一批行，
        # 而进程一路返回 0——跳过一轮是有界的损失，循环付费不是。
        print("❌ 调度地基列的类型不对，本轮不跑（一行都没花钱）：")
        for problem in blockers:
            print(f"  {problem}")
        print("  这两列写不进去，刷过的行下一轮还会被判成到期，"
              "于是每一轮都重新付费刷同一批行，而且不会报错。"
              "去飞书把类型改对，或跑 `python3 cli.py doctor` 看完整体检。")
        return 1, set(), 0, 0.0, None
    if blockers:
        # row 模式是人工点名要这几行的数据，拦住不如给：照跑，但把后果说清楚。
        print("⚠ 调度地基列的类型不对，这几行刷完不会被记成「已检查」：")
        for problem in blockers:
            print(f"  {problem}")
    if mode in ("sweep", "estimate") and settings.fields.publish_time not in known_fields:
        # 帖龄是分层刷新的全部依据。这一列不存在 = 只有完整链接（ID 里编着
        # 时刻）还算得出帖龄，其余的行**一行都不巡查**（见
        # Row.refresh_interval_hours）。不拒跑，但要在日志里说清楚。
        print(f"⚠ 表里没有「{settings.fields.publish_time}」列：除了完整链接（按链接 ID 推时间），"
              "别的行都算不出帖龄，一行都不会巡查。先去建这一列、把发布时间填上。")
    seen_rows: list = []
    row_list = runner.load_rows(
        table,
        settings,
        only_record_ids=record_ids,
        # estimate 的语义是「这一轮要花多少钱」，所以必须和 sweep 用同一套
        # 到期筛选——把未到期、已归档的行也算进去，报出来的数字会虚高一个量级。
        only_due=(mode in ("sweep", "estimate")),
        only_queued=(mode == "queue"),
        now=now,
        known_fields=known_fields,
        seen=seen_rows,
        kept=kept,
    )
    if mode == "estimate":
        # 三个最容易悄悄多花钱的形态，在在管的全部行上数一遍（读表不花钱）。
        for line in _waste_report(seen_rows, settings, now):
            print(line)
    # 帖龄算不出来的行（「发布时间」空着、链接里也解不出发布时刻）**不巡查**
    # （见 Row.refresh_interval_hours）。它们安静地停着、表里一点痕迹都没有——
    # 只有数出来，才有人去补那一格。数的是读回来的**全部**在管行：它们永远
    # 不会到期，在 row_list 里数永远是 0；也要赶在下面「没有需要刷新的行」
    # 提前返回之前说，整张表都是这种行的时候才最该说。
    if mode in ("sweep", "estimate") and not record_ids:
        blind = sum(1 for r in seen_rows
                    if r.monitoring and r.schedule_age_days(settings, now) is None)
        if blind:
            print(f"⚠ 有 {blind} 行的「{settings.fields.publish_time}」是空的、"
                  "链接里也解不出发布时刻（短链）：算不出帖龄，不巡查。"
                  "把发布时间补上，下一轮就开始查。")
        # 满归档天数、在「老帖继续查」名单上的行（面板上点的）：这一轮照最后一档查。
        held = [r for r in seen_rows
                if r.keep_watching and r.past_archive_line(settings, now)]
        if held:
            due_held = sum(1 for r in row_list if r.keep_watching and not r.ride_along
                           and r.past_archive_line(settings, now))
            print(f"📌 老帖继续查：这张表 {len(held)} 行"
                  f"（满 {settings.refresh.archive_after_days} 天后每 "
                  f"{settings.refresh.kept_interval_hours()} 小时查），这一轮到期 {due_held} 行")
    found = {r.record_id for r in row_list}
    if mode == "queue" and not row_list and known_fields is not None \
            and settings.fields.queued not in known_fields:
        print(f"⚠ 表里还没建「{settings.fields.queued}」列，queue 模式无法工作，先去建列")
        return 1, found, 0, 0.0, None
    if mode in ("sweep", "estimate") and not row_list and known_fields is not None \
            and settings.fields.last_updated not in known_fields:
        # 花费返回 **None（未知）而不是 0.0**。这条护栏让 load_rows 直接
        # return []，于是 estimate 会报「待刷 0 行 ≈ ¥0.00」——而真相是
        # 「这张表还没法估算」。把列建出来之后全表 last_updated 全空、
        # 一轮 sweep 全判到期，而人刚刚才看着那个 0 放下心来。
        print(f"⚠ 表里还没建「{settings.fields.last_updated}」列：分层刷新没有依据，"
              "每一轮 sweep 都会全表重刷烧钱，先去建列")
        print("  这张表的「预计花费」**无法估算**（不是 ¥0.00）——"
              "建完这一列之后全表都会判到期，先看清有多少行再开跑")
        return 1, found, 0, None, None
    if record_ids and not quiet_missing:
        missing = [rid for rid in record_ids if rid not in found]
        if missing:
            print(f"⚠ 这些 record_id 在表里没找到（可能拼错或已删除）：{'、'.join(missing)}")
    if not row_list:
        if not (record_ids and quiet_missing):
            print("没有需要刷新的行。")
        return (1 if record_ids and not quiet_missing else 0), found, 0, 0.0, None

    # queue 不看「是否巡查」（见 runner.load_rows）：没开巡查的行勾了排队照刷。
    # 这是主动的单次取数，但它花的是同一笔钱，所以要在运行历史里看得见——
    # 一批「结案很久的老行忽然被勾了」不该只能靠对账单发现。
    if mode == "queue":
        off = sum(1 for r in row_list if not r.monitoring)
        if off:
            print(f"🔎 这批里有 {off} 行没开「{settings.fields.monitoring}」，"
                  "是有人主动勾了「排队刷新」要单次取数——照刷，刷完清勾。")

    # 首轮小闸：整张表**一个**「最近检查时间」都没有 = 要么是全新表，要么是
    # 刚把这一列建出来。两种情况下每一行都判到期，一轮就是全表付费。
    # 这个闸和 MAX_RECORDS_PER_RUN 不是一回事：那个是整次运行共享的，
    # 这个是**单张新表**的，防的是「一张 800 行的表刚入册就吃掉整轮预算」。
    first_run_cap = _numeric_env("FIRST_RUN_MAX_RECORDS", int, 50, minimum=0)
    if (first_run_cap and len(row_list) > first_run_cap
            and all(r.last_updated_ms is None for r in row_list)):
        print(f"🐣 这张表一个「{settings.fields.last_updated}」都没有"
              f"（{len(row_list)} 行全是新的或刚建完列），本轮只刷前 "
              f"{first_run_cap} 行。剩下的每轮再来一批，几轮之后就铺满了。"
              "（想一次刷完：FIRST_RUN_MAX_RECORDS=0）")
        row_list = row_list[:first_run_cap]
        found = {r.record_id for r in row_list}

    # 同一篇内容一轮只付一次钱、搭车的行不花钱：按真正要付钱的行估。
    # estimate_seen 跨表共用：同一篇在两张表里都到期，只算在先跑的那张表头上
    # （cron 跨表共享 FetchShare，真花销就是这样）。
    paying = rows_mod.paying_rows(row_list, settings, now, seen=estimate_seen)
    yuan = rows_mod.estimate_yuan(paying, settings, now, keys=api_keys)
    riders = sum(1 for r in row_list if r.ride_along)
    if len(paying) < len(row_list):
        print(f"♻ 其中 {len(row_list) - len(paying)} 行和别的行是同一篇内容"
              + (f"（{riders} 行是自己没到期、跟着同篇的到期行一起刷）" if riders else "")
              + "，这一轮不另花钱")

    # 显示的通道要和计价用的是同一套选择逻辑（第一家配了 key 的），
    # 否则只配备胎 key 时会按 SDX 计价、嘴上却说走 TikHub，自相矛盾。
    def _display_channel(platform: str) -> str:
        for name in settings.channels.for_platform(platform):
            if api_keys.get(name):
                return name
        return settings.channels.primary(platform)

    print(f"待刷 {len(row_list)} 行，预计花费 ≈ ¥{yuan:.2f}"
          f"（按各行实际会走的通道计价："
          f"小红书主走 {_display_channel('xhs')}，"
          f"抖音主走 {_display_channel('douyin')}"
          + ("；提不出数字 ID 的抖音链接按 socialdatax 计）"
             if api_keys.get(providers.SOCIALDATAX)
             and providers.SOCIALDATAX in settings.channels.for_platform("douyin")
             else "）"))
    if settings.budget.describe() != "无上限":
        print(f"  本轮硬预算：{settings.budget.describe()}（超出的行保持原样，留给下一轮）")

    if mode == "estimate":
        return 0, found, len(row_list), yuan, None

    collation_ready = _collation_ready(settings, known_fields)
    eval_unready = _eval_unready(settings, fields_meta)
    throttle_ready = _throttle_ready(settings, fields_meta)
    if before_scan is not None:
        before_scan()
    report = runner.refresh(
        row_list, api_keys, settings,
        now=now,
        known_options=_options_from_meta(fields_meta, settings.fields.traffic_status),
        comment_status_options=_options_from_meta(fields_meta, settings.fields.comment_status),
        negative_status_options=_options_from_meta(fields_meta, settings.fields.negative_status),
        pin_status_options=_options_from_meta(fields_meta, settings.fields.pinned_status),
        blue_word_shot_options=_options_from_meta(fields_meta, settings.fields.blue_word_shot),
        collation_status_options=_options_from_meta(fields_meta,
                                                    settings.fields.collation_status),
        collation_ready=collation_ready,
        eval_unready=eval_unready,
        throttle_ready=throttle_ready,
        forced=(record_ids is not None),
        progress=print,
        deadline=deadline,
        disabled=disabled,
        budget=budget,
        stop=stop,
        share=share,
        watch=watch,
        negatives=negatives,
        comment_extra_budget=comment_extra_budget,
    )
    return 0, found, len(row_list), yuan, (report, fields_meta)


def _collation_ready(settings: Settings, known_fields: set[str] | None) -> bool:
    """「数据整理过时提醒」要的四列齐不齐。缺了就说一句、整个不判。

    半套列比没有更糟：缺「整理时互动数」的话，机器认不出「这还是上回那份整理」，
    基线每轮重记，评论数涨到天上也报不出来。所以要么全在，要么一格都不碰。
    """
    f = settings.fields
    if known_fields is None or f.collation_source not in known_fields:
        return False     # 这张表没有「数据整理」：本来就没有可比的东西
    needed = (f.collation_status, f.collation_comments, f.collation_interactions)
    missing = [c for c in needed if c not in known_fields]
    if missing:
        print(f"ℹ 「数据整理过时提醒」没开：表里缺 {'、'.join(missing)}。"
              "面板上点这张表的「补齐缺的列」建上，下一轮就开始记基线")
        return False
    return True


def _eval_unready(settings: Settings, fields_meta: dict | None) -> str:
    """「评估中」增长判据要的两列能不能用。能用返回空串，不能用返回原因。

    两列要么都能写、要么整个不判：只写得进评论数、写不进时刻（或者反过来）
    的话，下一轮读回来还是「没有基线」，每轮重记、永远判不出来。
    原因写进走到这条判断的那几行的「诊断信息」，这里再在运行日志里说一次。
    """
    f = settings.fields
    if fields_meta is None:
        return ""        # 读不到元数据的轮次根本不会走到这里（run 开头就拒跑了）
    wanted = ((f.eval_baseline_count, 2, "数字"), (f.eval_baseline_time, 5, "日期"))
    missing = [name for name, _, _ in wanted if name not in fields_meta]
    if missing:
        reason = "表里没建" + "、".join(f"「{name}」" for name in missing)
    else:
        wrong = [f"「{name}」不是{label}列" for name, code, label in wanted
                 if fields_meta[name].get("type") != code]
        if not wrong:
            return ""
        reason = "、".join(wrong)
    print(f"ℹ 「评估中 → 无水花」的增长判断没开：{reason}。"
          "面板上点这张表的「补齐缺的列」建上，下一轮就开始记基线")
    return reason


def _throttle_ready(settings: Settings, fields_meta: dict | None) -> bool:
    """「限流前评论数」能不能写。不能写就不跟：机器打的「疑似限流」照旧只能人摘。"""
    name = settings.fields.throttle_baseline
    if fields_meta is None:
        return False
    info = fields_meta.get(name)
    if info is not None and info.get("type") == 2:
        return True
    why = "表里没建" if info is None else "不是数字列"
    print(f"ℹ 「疑似限流」恢复后自动摘没开：「{name}」{why}。"
          "面板上点这张表的「补齐缺的列」建上，之后新打的疑似限流就会跟")
    return False


def _waste_report(rows: list, settings: Settings, now: datetime) -> list[str]:
    """estimate 用：这张表里三种「花了钱买不到新东西」的形态各有几行。

    都只看**在管**的行（sweep 读回来的就是「是否巡查」勾着的那些）。
    数出来不等于在浪费——这一版已经分别把它们管住了（见每行的括号）——
    但数字大了说明表的录入习惯值得改一改。
    """
    f = settings.fields
    lines: list[str] = []
    groups: dict = {}
    for row in rows:
        key = row.content_key()
        if key is not None:
            groups.setdefault(key, []).append(row)
    dup_rows = sum(len(g) for g in groups.values() if len(g) > 1)
    dup_notes = sum(1 for g in groups.values() if len(g) > 1)
    inferred = sum(1 for r in rows if r.publish_time_inferred(now))
    blind = sum(1 for r in rows if r.schedule_age_days(settings, now) is None)
    gone = [r for r in rows if r.refresh_status == runner.STATUS_GONE
            and r.refresh_interval_hours(settings, now) is not None]
    lines.append(f"🧮 在管 {len(rows)} 行里：")
    lines.append(f"  · 同一篇内容登记了多行：{dup_notes} 篇 / {dup_rows} 行"
                 "（同一轮只付一次钱，到期的那行会带上同篇的其它行）")
    lines.append(f"  · 「{f.publish_time}」空着：{inferred + blind} 行，"
                 f"其中 {inferred} 行按链接 ID 推了保守帖龄、照常分层归档；"
                 f"{blind} 行连 ID 也解不出（短链），不巡查——补上发布时间才开始查")
    lines.append(f"  · 已失效、还没归档：{len(gone)} 行（退避复查，越查越慢）")
    kept = sum(1 for r in rows if r.keep_watching and r.past_archive_line(settings, now))
    lines.append(f"  · 满 {settings.refresh.archive_after_days} 天还在「老帖继续查」名单上：{kept} 行"
                 f"（照最后一档每 {settings.refresh.kept_interval_hours()} 小时查，面板上点的）")
    return lines


def _scheduling_blockers(settings: Settings, fields_meta: dict) -> list[str]:
    """「调度地基」两列里类型建错的那些，翻译成人话。

    `最近检查时间` 和 `排队刷新` 和别的机器列不是一个量级：别的列写不进去
    只是这一列没数据，这两列写不进去会**循环烧钱**——刷过的行 last_updated
    没推进，下一轮 sweep 照样判它到期，于是每一轮都重新付费刷同一批行；
    勾选清不掉的话 queue 模式同理。而进程一路返回 0，cron 和云平台看到的
    是一片绿色的成功。

    所以这两列的类型不对时，自动模式在**花钱之前**就拒跑：跳过一轮的代价
    是有界的，循环付费的代价不是。缺列不归这里管（另有护栏）。
    """
    expected = {name: (allowed, label)
                for name, allowed, label, _o, _n in _expected_schema(settings)}
    problems = []
    for name in (settings.fields.last_updated, settings.fields.queued):
        info = fields_meta.get(name)
        if info is None:
            continue
        allowed, label = expected[name]
        if info["type"] not in allowed:
            problems.append(f"「{name}」现在是「{_type_name(info['type'])}」，"
                            f"需要「{label}」")
    return problems


def _mistyped_warning(mistyped: set[str], fields_meta: dict | None,
                      settings: Settings, label: str = "") -> str:
    """写回时按类型摘掉的列，翻译成运营看得懂的一段话。

    这段话必须说清三件事：哪一列、现在建成了什么、应该是什么。只报
    「跳过了 N 列」等于让人回头再体检一遍——而这时候钱已经花了。
    """
    expected = {name: (allowed, type_label)
                for name, allowed, type_label, _opts, _note in _expected_schema(settings)}
    lines = [
        "❌ 这些列的**字段类型**和机器要写的值对不上，本轮已跳过这几列"
        "（其余列照常写回，不会写坏表）："
    ]
    for name in sorted(mistyped):
        actual = _type_name((fields_meta or {}).get(name, {}).get("type"))
        want = expected.get(name, (None, "见 docs/表结构.md"))[1]
        lines.append(f"  「{name}」现在是「{actual}」，需要「{want}」")
    scope = f" --table {label}" if label else ""
    lines.append(f"  去飞书把类型改过来，或跑 `python3 cli.py doctor{scope}` 看完整体检。"
                 "不改的话这几列的数据每一轮都落不下来。")
    return "\n".join(lines)


def _write_back_table(table: feishu.Bitable, report,
                      fields_meta: dict | None,
                      settings: Settings, label: str = "") -> int:
    """写回阶段。summary 也在这里打印——跨表熔断可能刚作废过判定，
    这时各行显示的才是真正落表的最终状态。"""
    print(report.summary())

    write_errors: list = []
    dropped_fields: set = set()
    mistyped_fields: set = set()
    try:
        written = runner.write_back(
            table, report, errors=write_errors,
            known_fields=None if fields_meta is None else set(fields_meta),
            # 列名之外还要带上类型：一列被建错类型（比如「流量状态」建成单选）
            # 会让飞书回 1254063，整表已付费的结果全部落空。
            field_types=None if fields_meta is None
            else {name: info.get("type") for name, info in fields_meta.items()},
            dropped_fields=dropped_fields,
            mistyped_fields=mistyped_fields,
            say=print)
    except feishu.FeishuError as exc:
        # 表级错误（权限、列名、token）：逐行重试无意义，说清楚原因退出。
        # 未写回的行 last_updated 没动，下一轮会自然重捞。
        print(f"❌ 写回失败（表级错误）：{exc}")
        return 1
    # 报出去的时间跨度只能覆盖**真的写进去了**的行：逐行失败的那些
    # （读表之后记录被删等）时间戳压根没落表，「最近检查时间」整列被挡下来时
    # （列没建、类型建错）更是一行都没盖上。报一个表里不存在的时刻，
    # 恰恰就是这次要修的「日志和表对不上」。
    stamp_column = settings.fields.last_updated
    span = "" if stamp_column in dropped_fields or stamp_column in mistyped_fields \
        else report.checked_span(settings.display,
                                 skip=[record_id for record_id, _ in write_errors])
    print(f"已写回 {written} 行" + (f"，本轮「最近检查时间」= {span}" if span else ""))
    # 只给下游用的两列（评论数观测时间 / 评论区明细）老表没有是常态，不当警告报。
    quiet = sorted(dropped_fields & set(schema.downstream_columns(settings)))
    loud = sorted(dropped_fields - set(quiet))
    if loud:
        print(f"⚠ 这些列在表里还没建，本轮已跳过（建好后下一轮自动补上）："
              f"{'、'.join(loud)}")
    if quiet:
        print(schema.downstream_note(quiet))
    if mistyped_fields:
        print(_mistyped_warning(mistyped_fields, fields_meta, settings, label))
    if write_errors:
        print(f"⚠ {len(write_errors)} 行写回失败（其余行不受影响）：")
        for record_id, exc in write_errors:
            print(f"  {record_id}: {exc}")
    # 退出码语义：到软截止「留给下一轮」是正常运行返回 0（返回非零会让
    # cron / 云平台的重启策略把它当失败反复重启）；真故障（Key/余额）和
    # 「花了钱但有行没写回」都返回非零——花出去的钱没落进表里，
    # 不能让 cron 和 Actions 显示一个绿色的成功。
    #
    # 类型建错的列同样非零：钱花了，那一列的数据没落表，而且不改配置的话
    # 每一轮都会这样。缺列（dropped_fields）不算——那是「还没建，建好就补上」
    # 的正常过渡态，不该每轮都把 cron 染红。
    return 1 if (report.fatal or write_errors or mistyped_fields) else 0


def _install_stop_handlers(stop: threading.Event) -> None:
    """SIGTERM / SIGINT → 只置一个标志位，不在信号处理器里干活（ROB-009）。

    收到信号后：停止派发新行、让在跑的行跑完、把**已经付过钱**的结果照常
    写回，然后正常退出。原来没有这一步，Railway redeploy / 容器回收 /
    人工 Ctrl-C 都会让本轮所有未写回的付费结果直接蒸发，下一轮再付一次。

    信号处理器里只做 set()：它跑在主线程的任意指令边界上，
    在里面写飞书或打大段日志是重入地雷。那一行提示也不走 print：主线程正在
    print 时信号打进来，再进同一个 BufferedWriter 会抛
    `RuntimeError: reentrant call`，从任意位置冒进主线程。直接 os.write 到 stderr 的 fd。

    同时置模块级的 `_SIGNALLED`：巡查收到信号照常收尾、正常返回之后，sweep 收尾的
    搜索可见日检看它——要停机了就不再起新的付费请求（见 `_search_daily`）。
    """
    def handler(signum, _frame):
        _SIGNALLED.set()
        if not stop.is_set():
            stop.set()
            name = signal.Signals(signum).name
            try:
                os.write(2, f"\n⚠ 收到 {name}：停止派发新行，把已完成的结果写回后退出\n"
                         .encode("utf-8"))
            except OSError:
                pass

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, handler)
        except (ValueError, OSError):
            # 非主线程 / 平台不支持：优雅停机降级为不可用，不影响主流程。
            pass


# 这个进程收到过 SIGTERM / SIGINT（`_install_stop_handlers` 置，`_run` 开头清）。
_SIGNALLED = threading.Event()


def _event_sink():
    """结构化运行日志（SUP-004）。RUN_LOG_JSON=1 时每行一条 JSON。

    控制台文本是给人看的，按 run/table/provider 聚合、定义 SLO、报警
    都需要机器可读的一行一条。写到 stderr，不和业务输出混在一起。
    """
    if not _bool_env("RUN_LOG_JSON", False):
        return None, ""
    run_id = f"{int(time.time())}-{os.getpid()}"

    def sink(event: dict) -> None:
        payload = {"run_id": run_id, "ts": round(time.time(), 3), **event}
        print(json.dumps(payload, ensure_ascii=False), file=sys.stderr, flush=True)

    return sink, run_id


def _run(mode: str, record_ids: list[str] | None,
         selected: list[str] | None = None) -> int:
    settings = build_settings()
    api_keys = _api_keys()
    if not api_keys:
        sys.exit("一个数据通道的 Key 都没配：需要 TIKHUB_API_KEY 或 SOCIALDATAX_API_KEY"
                 "（参考 .env.example）")
    # SocialDataX 当不当备胎听面板上的开关（默认关）。在拿租约之前定下来：
    # 环境变量写错了要在发任何请求之前退出。
    settings, standby_state = _apply_standby(settings, api_keys)

    # —— 运行租约（ROB-001）：同一时刻只允许一个付费执行者 ——
    # 拿不到就干净退出，一个付费请求都不发。RUN_LOCK_DISABLED=1 可以关掉
    # （只在明确知道自己在做什么时用，比如在两台机器上分别跑不同的表）。
    lease = None
    if not _bool_env("RUN_LOCK_DISABLED", False):
        try:
            lease = runlock.acquire(f"cli.py {mode}")
        except runlock.Busy as exc:
            print(f"⏭ {exc}\n"
                  "  本轮跳过：两个进程同时刷同一张表会重复花钱、互相覆盖写入。"
                  "  如果这是误报（比如上一轮真的挂死了），删掉锁文件即可；"
                  "  锁文件路径可用 RUN_LOCK_PATH 指定。")
            return 0     # 正常跳过，不是失败——返回非零会让云平台反复重启
        except OSError as exc:
            # 锁文件所在目录不可写（只读根文件系统、权限不对）：这不该
            # 让整轮跑不起来，但必须吵闹——此刻是没有互斥保护在跑的。
            print(f"⚠ 拿不到运行租约的锁文件（{exc}）：本轮**没有**跨进程互斥保护。"
                  "  设一个可写的 RUN_LOCK_PATH，或确认只有一个调度器在跑。")
    _SIGNALLED.clear()
    try:
        code = _run_locked(mode, record_ids, selected, settings, api_keys,
                           standby_state=standby_state)
        # 巡查跑完、结果写回之后，才轮到搜索可见日检；运行租约（文件锁）还拿着。
        # 只有 sweep、只有不点名表的那一种：queue / row / estimate、`--table` 都不做。
        # 它出什么错都不改这一轮的退出码（见 _search_daily）。
        if mode == "sweep" and not selected:
            _search_daily(settings, api_keys)
        return code
    finally:
        if lease is not None:
            lease.release()


class _DailyOverrun(BaseException):
    """搜索可见日检超过了硬闹钟（search_daily.HARD_STOP_SECONDS）。

    BaseException：里面那几层有 `except Exception` 兜着的地方（存账本、放租约），用 Exception
    会被吞掉、接着往下跑；它只在 `_search_daily` 里被接住。"""


def _search_daily(settings: Settings, api_keys: dict[str, str]) -> None:
    """sweep 收尾：搜索可见日检（xhsearch/search_daily.py）。没设每月上限就什么都不做。

    **这一步出任何错都只打一行、不改巡查的退出码和结果**：只打异常的类名，不打 str(exc)
    （里面可能有词或表名，cron 的日志是公开的）。sys.exit（比如飞书凭据没配）也接住。
    巡查收到过停止信号就不做；做的时候另有一个硬闹钟：5 分钟收不了尾（某一趟飞书或 HTTP
    卡住）也到点就停——占着 cron 的容器，Railway 会跳过后面每一轮巡查。花的钱在发之前都
    记在账上，停在哪儿都不会少记。

    两层 try：闹钟要是正好在里面那层的 finally（关闹钟）里响，抛出来的也还在外面这层里接住；
    响过一次就不会再响，所以接住之后打那一行时不会再被它打断。
    """
    failure: BaseException | None = None
    try:
        try:
            _search_daily_body(settings, api_keys)
        finally:
            _disarm_daily_alarm()
    except (Exception, SystemExit, _DailyOverrun) as exc:          # noqa: BLE001
        failure = exc
    if failure is not None:
        _disarm_daily_alarm()
        print(f"⚠ 搜索可见日检这一次没做成（{type(failure).__name__}），巡查结果不受影响，下一轮再试")


def _search_daily_body(settings: Settings, api_keys: dict[str, str]) -> None:
    """`_search_daily` 的正文（异常都交给它接）。"""
    from xhsearch import search_daily

    cap, problem = search_daily.monthly_cap(os.environ)
    if problem and search_daily.on_the_hour(time.time()):
        print(f"⚠ {problem}")
    if cap is None:
        return
    if _SIGNALLED.is_set():
        print("⏹ 收到过停止信号：搜索可见日检这一次不做，下一轮再说")
        return
    # 读不到登记表时巡查退回了环境变量里的表清单（_REGISTRY_ROWS 是空的）：不知道哪几张表
    # 开了「搜索检查」，不能当成「一张都没开」把今天记成查完了。
    registry_read = bool(_REGISTRY_ROWS) or not os.environ.get("FEISHU_REGISTRY", "").strip()
    store = _panel_store(log=lambda _message: None)
    tables = _search_daily_tables() if registry_read else None
    _arm_daily_alarm(search_daily.HARD_STOP_SECONDS)
    source = os.environ.get("SEARCH_DAILY_PROVIDER", "").strip().lower() or providers.TIKHUB
    search_daily.run_day(cap=cap, settings_store=store, tables=tables, settings=settings,
                         api_key=api_keys.get(source, ""), search_provider=source,
                         stop=_SIGNALLED.is_set, log=print)


# 定闹钟之前 SIGALRM 的处理器（关闹钟时还回去）。空 = 没定。
_ALARM_PREVIOUS: list = []


def _arm_daily_alarm(seconds: float) -> None:
    """定一个一次性的闹钟，到点在主线程里抛 `_DailyOverrun`。定不了（不在主线程、
    平台没有 SIGALRM）就算了：日检自己也按 5 分钟收尾，这只是兜底。"""
    def ring(_signum, _frame):
        raise _DailyOverrun()
    try:
        _ALARM_PREVIOUS[:] = [signal.signal(signal.SIGALRM, ring)]
        signal.setitimer(signal.ITIMER_REAL, seconds)
    except (AttributeError, ValueError, OSError):
        pass


def _disarm_daily_alarm() -> None:
    """关掉闹钟、还回原来的处理器。没定过就什么都不做；关两次也没事。"""
    if not _ALARM_PREVIOUS:
        return
    try:
        signal.setitimer(signal.ITIMER_REAL, 0)
        previous = _ALARM_PREVIOUS.pop()
        signal.signal(signal.SIGALRM, previous if previous is not None else signal.SIG_DFL)
    except (AttributeError, ValueError, OSError):
        pass


def _search_daily_tables() -> list[tuple[str, feishu.Bitable]]:
    """搜索可见日检读哪几张表：这一轮巡查读到的登记表里开了「搜索检查」的那些
    （和面板「搜索可见试跑」一个口径）。不再读一次登记表，不退出进程。"""
    app_id = os.environ.get("FEISHU_APP_ID", "").strip()
    app_secret = os.environ.get("FEISHU_APP_SECRET", "").strip()
    workspace = feishu.Workspace(app_id, app_secret)
    return [(e.label or e.table_id, workspace.table(e.app_token, e.table_id, route=e.route))
            for e in _REGISTRY_ROWS.values()
            if getattr(e, "usable", False) and getattr(e, "search_check", False)]


def _run_locked(mode: str, record_ids: list[str] | None,
                selected: list[str] | None,
                settings: Settings, api_keys: dict[str, str], *,
                standby_state: "standby.State | None" = None) -> int:
    tables = _tables(selected)
    now = datetime.now(timezone.utc)
    multi = len(tables) > 1

    # 开跑先把时间打出来，两个时区都打。容器日志的行首时间戳是 UTC，
    # 表里的「最近检查时间」是飞书按租户时区渲染的——不把换算摆在眼前，
    # 每一次「日志和表对不上」都要有人重新算一遍 8 小时。
    print(f"⏱ {mode} 开跑：{settings.display.stamp(now)}"
          f"（UTC {now:%H:%M:%S}，容器日志用的就是这个）")
    if mode in ("sweep", "queue", "row") and not settings.budget.max_yuan_per_run:
        # 以前这里是沉默的：Budget.describe() 说「无上限」，而收尾只在
        # 有上限时才打印。于是唯一真正能兜住烧钱事故的那道闸没设时，
        # 日志里一个字都没有。
        print("⚠ 本轮**没有金额上界**（MAX_YUAN_PER_RUN 未设）"
              "——建议设一个，见 .env.example")
    if standby_state is not None:
        # 每一轮都打：「TikHub 出事那几轮为什么没降级」第一个要查的就是这一行。
        print(f"⚙ SocialDataX 备用通道：{standby_state.describe()}")
    # 「老帖继续查」名单每轮只读一次，各表共用同一份。queue 和点名刷几行不看到期，不读。
    kept = _read_keep() if mode in ("sweep", "estimate") else None

    # 软截止是整次运行的预算，不是每张表各领一份——在这里算一次绝对
    # 截止点传给每张表共享，五张表就不会把时限放大成五倍。
    deadline = (time.monotonic() + settings.soft_deadline_seconds
                if settings.soft_deadline_seconds else None)
    # 「某家 Key 失效/余额耗尽」的死讯同理跨表共享：第一张表用真实
    # 请求换来的结论，后面的表直接沿用，不再逐表花钱重新发现。
    disabled: set[str] = runner.Disabled()
    # 硬预算同理是整次运行的，不是每张表各领一份。
    budget = runner.RunBudget(settings.budget)
    comment_extra_budget = _comment_extra_budget(settings, mode)
    # 同一篇内容一轮只付一次钱：跨表也算（复查表和项目表里重复登记的那种）。
    share = runner.FetchShare()
    # 「收了钱、回的东西认不出来」的连续次数同样跨表数，否则每张表三五行永远数不到门槛。
    watch = runner.ContractWatch(settings.safety.contract_failures_before_disable)
    # 估算同理跨表去重，各表的「预计花费」加起来才等于真花销。
    estimate_seen: set = set()
    stop = threading.Event()
    _install_stop_handlers(stop)
    on_event, run_id = _event_sink()
    # 一轮的开头也发一条：面板靠「有 run_start 没有 run_end」认出
    # 跑到一半被杀掉的那些轮（Railway redeploy、容器回收、OOM）。
    # 只看结束事件的话，那种轮在看板上根本不存在。
    runner.emit(on_event, runner.EVENT_RUN_START, mode=mode,
                tables=[label for label, _ in tables],
                started_at=now.isoformat(),
                budget=settings.budget.describe(),
                # None = 开关管不着（SocialDataX 在哪儿都不是备胎）。
                standby=None if standby_state is None else standby_state.enabled)

    def _finish(code: int, error: str = "") -> int:
        """收尾事件。**每一条退出路径都要经过它。**

        面板靠「有 run_start 没有 run_end」认出被杀掉的轮子。要是某条正常
        退出路径漏发了，那一轮在看板上就长得和「跑到一半被容器回收」一模一样
        ——一个假的故障信号比没有信号更糟。
        """
        runner.emit(on_event, runner.EVENT_RUN_END, mode=mode,
                    tables=len(tables), exit_code=code, error=error,
                    rows=sum(len(r.outcomes) for _l, _t, r, _m, _c in pending),
                    cost_yuan=round(
                        sum(r.cost_yuan for _l, _t, r, _m, _c in pending), 6),
                    channels_dead=channels_dead, stopped=stop.is_set(),
                    budget_stopped=budget.stopped_reason,
                    # 「跑完剩」：这一轮最后看到的 SocialDataX 积分余额。
                    # 取最小的那个（宁可低报）。全走 TikHub 的轮子是 None，
                    # 面板显示「—」而不是 ¥0——两者要人做的事不一样。
                    points_balance=min(
                        (r.points_balance for _l, _t, r, _m, _c in pending
                         if r.points_balance is not None), default=None))
        return code

    worst = 0
    found_all: set[str] = set()
    total_rows, total_yuan = 0, 0.0
    # 有几张表压根估不出来（缺「最近检查时间」列或读表/分页失败）。合计里必须说出来——
    # 把它们当成 ¥0 加进去，报出来的数字就是个假的下界。
    unknown_cost = 0
    unread_cost = 0
    # 先把所有表都刷完、攒起来，写回放到跨表熔断之后（见下）。
    pending: list[tuple[str, feishu.Bitable, runner.RunReport,
                       set[str] | None, Settings]] = []
    channels_dead = False
    journal = None
    # 开了最新评论的表攒负面评论用的（第一张开了的表才建，见 _negative_ledger）。
    ledger = None
    ledger_tried = False
    journal_run_id = feishu.idempotency_key()
    journal_started: dict[str, bool] = {}
    if mode != "estimate":
        try:
            journal = _daily_journal()
        except Exception as exc:  # noqa: BLE001
            print(f"❌ 日报留痕初始化失败：{type(exc).__name__}: {exc}；本轮照常巡检，日报覆盖不完整")
            worst = 1
    try:
        for index, (label, table) in enumerate(tables):
            if multi:
                print(("\n" if index else "") + f"━━━━ 表：{label} ━━━━")
            if channels_dead:
                print("⚠ 数据通道已全部不可用（Key 失效或余额耗尽），这张表本轮"
                      "不再尝试；行都没动过，修好通道后下一轮自然补上")
                worst = 1
                continue
            if stop.is_set():
                print("⚠ 运行已被终止，这张表本轮不再尝试；行都没动过，下一轮自然补上")
                worst = 1
                continue
            # 逐表阈值：深拷贝 + 浅覆盖，绝不就地改基准 Settings——
            # 就地改会让第一张表的阈值串味到后面所有表，而那种 bug 只在
            # 多表部署上出现，看起来像「判定口径莫名其妙」。
            per_table = settings_for_table(settings, table)
            def begin_journal():
                nonlocal worst
                try:
                    journal_at = int(time.time() * 1000)
                    journal.start(table.table_id, journal_at)
                    # mode：queue / sweep 各是一个定时服务，同一种自己不会重叠。日报靠它
                    # 认出「后面又开了一轮同种的」= 这一轮（被杀掉的）早就结束了。
                    journal.append([{"type": "run_start", "at": journal_at,
                                     "table_id": table.table_id, "run_id": journal_run_id,
                                     "mode": mode}])
                    journal_started[table.table_id] = True
                except Exception as exc:  # noqa: BLE001
                    journal_started[table.table_id] = False
                    worst = 1
                    print(f"❌ 日报批次开始留痕失败：{type(exc).__name__}: {exc}；本轮照常巡检，日报覆盖不完整")
            journal_kwargs = {"before_scan": begin_journal} if journal is not None else {}
            if negatives_mod.accumulates(per_table) and mode != "estimate":
                if not ledger_tried:
                    ledger_tried = True
                    try:
                        ledger = _negative_ledger(settings)
                    except Exception as exc:  # noqa: BLE001
                        print(f"⚠ 攒负面评论的地方没接上（{type(exc).__name__}: {exc}）："
                              "「负面状态」这一轮只按这一轮看到的写")
                if ledger is not None:
                    journal_kwargs["negatives"] = ledger.for_table(table.table_id, per_table)
            try:
                code, found, row_count, yuan, prep = _refresh_table(
                    mode, record_ids, per_table, api_keys, table, now,
                    quiet_missing=multi, deadline=deadline, disabled=disabled,
                    budget=budget, stop=stop, share=share, watch=watch,
                    estimate_seen=estimate_seen, kept=kept, comment_extra_budget=comment_extra_budget, **journal_kwargs)
            except feishu.FeishuError as exc:
                # 一张表的表级故障（权限被收回、表被删、分页残缺）不该拖垮其余表的巡查。
                print(f"❌ 这张表读写失败（表级错误）：{exc}；继续处理其余表")
                worst = 1
                unread_cost += 1
                continue
            worst = max(worst, code)
            found_all |= found
            total_rows += row_count
            if yuan is None:
                unknown_cost += 1
            else:
                total_yuan += yuan
            if prep is not None:
                report, fields_meta = prep
                pending.append((label, table, report, fields_meta, per_table))
                if report.fatal and not [k for k in api_keys if k not in disabled]:
                    channels_dead = True
    except BaseException:
        # 刷新阶段炸了（含 KeyboardInterrupt）：**已经付过钱**的表照样写回，
        # 再把异常抛出去。不这么做的话，一次意外就让这一轮花的钱全部蒸发，
        # 下一轮按原样的 last_updated 再付一次。
        if pending:
            print("\n⚠ 运行中断，先把已经完成的表写回（避免已付费的结果丢失）…")
            for label, table, report, fields_meta, per_table in pending:
                try:
                    _write_back_table(table, report, fields_meta, per_table, label)
                except Exception as exc:  # noqa: BLE001
                    print(f"❌ 表 {label} 写回失败：{exc}")
                _journal_report(journal, table, report, journal_run_id,
                                started=journal_started.get(table.table_id, False),
                                mode=mode)
        if ledger is not None:
            ledger.save(int(time.time() * 1000))
        _finish(1, error=type(sys.exc_info()[1]).__name__)
        raise

    # 跨表熔断：单表可能只有三五行，永远凑不满熔断的最小样本，但上游
    # 故障是通道级的——把这一轮所有表的观测合起来再判一次，该作废的
    # 失效判定在写回**之前**作废掉。
    # 跨表熔断用**全局** settings：熔断参数刻意不允许逐表（见 registry.py），
    # 逐表不同的熔断口径会让「这一轮到底该不该熔」说不清。
    if len(pending) > 1 and runner.apply_cross_run_breaker(
            [report for _, _, report, _, _ in pending], settings):
        print("\n🛑 跨表熔断：本轮各表合计的失效比例异常偏高，疑似上游故障，"
              "已作废所有表的失效判定（明细见各表结果）")

    # 结构化事件在**所有**熔断（含上面这次跨表熔断）定案之后才发：
    # 提前发的话，被熔断改写过的行会让看板和告警看到一个比实际落表更吓人的
    # 结论，而那正好发生在上游故障、最不该误报的时候。
    for label, _table, report, _meta, _cfg in pending:
        runner.emit_run_events(report, on_event, table=label, mode=mode)

    for label, table, report, fields_meta, per_table in pending:
        if multi:
            print(f"\n━━━━ 表：{label}（结果）━━━━")
        else:
            print()
        try:
            code = _write_back_table(table, report, fields_meta, per_table, label)
        except feishu.FeishuError as exc:
            print(f"❌ 这张表写回失败（表级错误）：{exc}；继续处理其余表")
            worst = 1
            continue
        worst = max(worst, code)

    # 攒着的负面评论在写回之后存：写回没成也存（下一轮按存的这份重算）。
    if ledger is not None and not ledger.save(int(time.time() * 1000)):
        worst = 1

    # 留痕放在写回**之后**：先保住付费结果（飞书慢的时候留痕要重试好几轮，
    # 排在前面就是拿已经花了钱的结果去等它）。留痕失败也不影响已写回的结果。
    for _label, table, report, _meta, _cfg in pending:
        if not _journal_report(journal, table, report, journal_run_id,
                               started=journal_started.get(table.table_id, False),
                               mode=mode):
            worst = 1
    if journal is not None and mode == "sweep":
        _journal_upkeep(journal)

    if run_id:
        print(f"\nrun_id={run_id}（结构化日志已写到 stderr）")
    if budget.stopped_reason:
        print(f"💰 {budget.stopped_reason}"
              f"（本轮实际：{budget.records} 行 / {budget.calls} 次调用 / ≈¥{budget.yuan:.2f}）")

    if record_ids and multi:
        missing = [rid for rid in record_ids if rid not in found_all]
        if missing:
            print(f"\n⚠ 这些 record_id 在所有已配置的表里都没找到："
                  f"{'、'.join(missing)}")
            if not found_all:
                return _finish(1)
    stuck = _stuck_line([report for _l, _t, report, _m, _c in pending], standby_state)
    if stuck:
        print("\n" + stuck)
    if mode == "estimate":
        if multi:
            notes = []
            if unknown_cost:
                notes.append(f"另有 {unknown_cost} 张表**无法估算**（缺「最近检查时间」列或元数据不可读，"
                             "建完之后会全表判到期）")
            if unread_cost:
                notes.append(f"另有 {unread_cost} 张表读取失败或分页残缺、**无法估算**"
                             "（以上仅为已完整读回表的部分合计）")
            tail = ("，" + "；".join(notes)) if notes else ""
            print(f"\n合计：待刷 {total_rows} 行，预计花费 ≈ ¥{total_yuan:.2f}{tail}")
        print(ESTIMATE_EXTRAS)
    return _finish(worst)


# estimate 只算巡查这一轮；sweep 收尾的搜索可见日检、开了的评论多翻页（W-66）不在这个数里，
# 它们和巡查扣同一家供应商的余额。日志是公开的，这里不打上限金额，金额看 tools/estimate_cost.py。
ESTIMATE_EXTRAS = ("  另有搜索可见日检、评论多翻页，各按自己的月上限封顶，不在此数内"
                   "（开没开、上限多少：python3 tools/estimate_cost.py）")


def _stuck_line(reports: list, standby_state: "standby.State | None") -> str:
    """数据通道停了时，日志最后一句白话：哪一家、什么原因、该做什么（channels.run_cause）。

    Railway 每一轮退出码 1 都发一封「崩溃」邮件，点进去先看到的是日志最后几行——
    2026-12-11 TikHub 余额不足那次，往上翻几十行才找得到原因。没停就不说。"""
    class _Run:
        tables = reports
        error = ""
        exit_code = 0
    trouble = channels.run_cause(_Run)
    if trouble is None or trouble.cause not in channels.CHANNEL_CAUSES:
        return ""
    left = sum(1 for r in reports for o in r.outcomes if o.status == runner.STATUS_DEFERRED)
    where = "，".join(x for x in (trouble.where, f"{left} 行没刷、留到下一轮" if left else "") if x)
    lead = "⚠ " if trouble.covered else "❌ 本轮卡住了："
    line = f"{lead}{trouble.title}{f'（{where}）' if where else ''}。{trouble.advice}"
    for other in trouble.also:
        line += f"另外：{other.label}。{other.advice}"
    if trouble.any_standby_helps and standby_state is not None and not standby_state.enabled:
        # 和监控面板告警带同一句：开不开由 owner 定（12-12），不叫人自己先开（2026-12-13）。
        line += channels.standby_ask(line)
    return line


def _line_buffer_stdout() -> None:
    """逐行 flush。**这是「日志乱序」的根治办法，不是性能微调。**

    stdout 不接终端时 Python 默认是块缓冲：几十行攒够 8KB 才一起吐出去，
    云平台（Railway / Actions）按**收到的时刻**给整块打同一个时间戳，
    块内的顺序还可能被打乱。线上真实出现过的样子是：

        08:45:15  没有需要刷新的行。
        08:45:15  ━━━━ 表：XIWU_phase1 ━━━━     ← 表头跑到结论后面
        15:05:35  已写回 8 行
        15:05:35    recYYYYYYYYYYY → 正常 …     ← 写回打完了还在出逐行结果

    于是「哪一行属于哪张表」「先后发生了什么」全都读不出来，
    拿日志去对表自然对不上。逐行 flush 之后每一行都带自己真实的时刻。

    代价是每行一次 write 系统调用——一轮几百行，完全不值得权衡。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(line_buffering=True)
        except (AttributeError, ValueError, OSError):
            # 被重定向成非 TextIOWrapper（测试里的 StringIO、某些托管运行时）：
            # 日志格式的优化不该让整个进程起不来。
            pass


def cmd_init_registry() -> int:
    """建那张存表清单的飞书表，打印一行环境变量。**这辈子跑一次。**

    为什么要有它、为什么不是「每次启动自己去云盘里找」：见
    `xhsearch/registry.py` 的模块说明。一句话——面板和 cron 是两个不共享
    任何东西的容器，「你点了加表」必须落到一个 cron 五分钟后读得到的地方；
    而隐式发现（找不到 / 找错 / 找到两张）的失败模式比一次复制粘贴贵得多。
    """
    from xhsearch import registry as registry_mod

    existing = os.environ.get("FEISHU_REGISTRY", "").strip()
    if existing:
        print(f"FEISHU_REGISTRY 已经配了：{existing}")
        print("要重建就先把这个变量清掉。（重建会得到一张空表，"
              "原来那张里的项目不会自动搬过去。）")
        return 1

    app_id = _env("FEISHU_APP_ID")
    app_secret = _env("FEISHU_APP_SECRET")
    workspace = feishu.Workspace(app_id=app_id, app_secret=app_secret)

    print("① 建多维表格 …", end=" ", flush=True)
    base = workspace.create_base("linkcheck 监控台")
    if not base["app_token"]:
        sys.exit("失败：飞书没返回 app_token")
    print(f"OK（{base['app_token']}）")

    print("② 建登记表数据表 …", end=" ", flush=True)
    table_id = workspace.create_table(
        base["app_token"], "被监控的表", registry_mod.REGISTRY_FIELDS)
    if not table_id:
        sys.exit("失败：飞书没返回 table_id")
    print(f"OK（{table_id}）")

    print("\n✅ 建好了。把这一行加进 Railway 的变量，**这辈子只加这一次**：\n")
    print(f"    FEISHU_REGISTRY={base['app_token']}:{table_id}\n")
    if base["url"]:
        print(f"表在这儿（平时不用打开）：{base['url']}")
    print("之后加表删表都在面板上做。留着这张表能进去改，是为了面板挂了的时候"
          "还有个地方能止损（去掉某张表的「启用」）。")
    return 0


def cmd_chats() -> int:
    """列出应用（作为机器人）所在的群——`FEISHU_TABLE_EDITOR_CHATS` 要填的
    就是这里打印的 chat_id。

    为什么要有它：飞书界面上普通成员看不到群的 ID，只有接口能列。
    要在开放平台给应用开 `im:chat:readonly`（读群信息）；加群协作者本身
    不需要额外权限，但**应用得先在那个群里**（群设置 → 群机器人 → 添加）。
    """
    workspace = feishu.Workspace(app_id=_env("FEISHU_APP_ID"),
                                 app_secret=_env("FEISHU_APP_SECRET"))
    try:
        chats = workspace.list_chats()
    except feishu.FeishuError as exc:
        sys.exit(f"列群失败：{exc}\n多半是应用没开 im:chat:readonly 权限"
                 "（开放平台 → 权限管理 → 搜 im:chat），开完要发布新版本。")
    if not chats:
        print("应用还没在任何群里。到要开编辑权限的那个群：群设置 → 群机器人 → "
              "添加机器人 → 搜应用名，加进去再来跑一次。")
        return 1
    print(f"应用在 {len(chats)} 个群里：\n")
    for chat in chats:
        print(f"    {chat['chat_id']}  {chat['name']}")
    print("\n把要开「可编辑」的群的 chat_id 填进面板服务的变量（多个用逗号分开）：\n")
    print(f"    FEISHU_TABLE_EDITOR_CHATS={chats[0]['chat_id']}\n")
    print("再配 FEISHU_TABLE_MANAGERS=你的飞书邮箱（可管理）。之后每一张"
          "「直接新建」的表都会自动加上这些协作者。")
    return 0


def cmd_serve(selected: list[str] | None = None) -> int:
    """起监控面板。**常驻进程，但不刷表、不发巡检付费请求。**

    计费外呼只有三处，都是人在页面上亲手点了才发、不参与任何轮询：日报 AI 草稿（见 report_ai）、
    运营面板 AI 读文件（见 ops_ai）——这两处不配 `DEEPSEEK_API_KEY` 就完全不会发生；
    「搜索可见试跑」（见 trial，人点确认才跑、有写死的总上限）。写操作只走 panel.py 的白名单。

    它和 cron 那个服务是两个独立的 Railway service，彼此不通信——
    只通过飞书表间接耦合。面板挂了巡检照跑；面板重启，状态从表里重新读一遍就有。

    ⚠️ 这个命令**绝不能**配 cron，也绝不能和 `queue`/`sweep` 配在同一个
    Start Command 里。两个容器同时刷同一张表 = 钱花两份 + 人工标签被旧快照
    覆盖 + 飞书写冲突，而 runlock 是文件锁，跨容器拦不住。
    """
    from xhsearch import panel

    try:
        config = panel.PanelConfig.from_env()
    except panel.ConfigError as exc:
        sys.exit(f"❌ {exc}")

    settings = build_settings()
    api_keys = _api_keys()
    # Key 有两个用途，**都不花钱**：
    # ① 给「预计花费」选对单价（不同通道差十几倍）——纯本地计算；
    # ② 查两家的余额——两个端点都是官方标明零费用的（见 xhsearch/balance.py
    #    开头那张表，以及那里为什么是单独一个模块）。
    # 没配也能起：那时按默认通道计价、余额那一块显示「没配 Key」。
    from xhsearch import protocol
    config.api_keys = dict(api_keys)
    config.tikhub_base = providers.TIKHUB_BASE
    config.socialdatax_base = protocol.BASE
    config.usd_to_cny = providers.usd_to_cny()
    app_id = _env("FEISHU_APP_ID")
    app_secret = _env("FEISHU_APP_SECRET")

    def resolve_tables():
        """**每一轮刷新都重新读一次表清单。**

        只在启动时读一次的话：在面板上加表/启用，概览里永远不出现；
        停用/移除，面板还在读它。cron 下一轮就看见了，面板要重启才看见——
        两边显示的「在管哪些表」长期分叉，而面板正是用来看这件事的。

        `allow_empty=True`：刚 `init-registry` 出来的注册表是空的，
        而在面板上加第一张表正是它存在的理由。付费那几条命令不给这个开关。
        """
        targets = _entries_or_raise(app_id, app_secret, allow_empty=True)
        return _bitables(_env_filtered(targets, selected), app_id, app_secret)

    def settings_for(table_id: str):
        """这张表自己的 Settings。**和 cron 用同一个函数算**，口径不会打架。

        `_run_locked` 的表循环里是 `registry.apply_overrides`；面板这边不做
        同一件事的话，逐表 `归档天数` 改过之后，面板算出的到期/超期/归档/
        预估花费和 cron 不是一回事，待办行还会被放进错误的「在管/已归档」分区。
        """
        row = _REGISTRY_ROWS.get(table_id)
        if row is None:
            return settings
        from xhsearch import registry as registry_mod
        # log=None：面板一分钟刷一次，逐表阈值那句话打一遍就够了，
        # 每分钟重复一遍只会把日志淹掉。cron 那边照常打。
        return registry_mod.apply_overrides(settings, row)

    try:
        tables = resolve_tables()
    except NoTables as exc:
        sys.exit(str(exc))
    if tables:
        print(f"面板要看 {len(tables)} 张表："
              f"{'、'.join(label for label, _ in tables)}")
    else:
        print("⚠ 登记表里还没有可用的表。面板照常启动——"
              "到面板「加表 / 改配置」那一节的「owner 用的设置」里加第一张")

    # 「老帖继续查」名单存在「面板设置」里：启动时建好那张表的读写，每次取数只读那一个键
    # （不走缓存：面板上刚点的，下一次取数就看得到）。没配注册表就没有名单。
    keep_store = _panel_store(log=lambda _message: None)

    def produce():
        return panel.collect(
            resolve_tables(), settings, api_keys,
            show_digest=config.show_digest,
            feishu_base=config.feishu_base,
            secrets=config.secrets,
            settings_for=settings_for,
            label_column=config.label_column,
            # resolve_tables() 刚刷新过这份清单，这里读到的就是这一趟的。
            disabled_tables=list(_REGISTRY_DISABLED),
            kept=_read_keep(quiet=True, store=keep_store) if keep_store is not None else None)

    return panel.serve(config, produce, settings)


# ---------- 搜索可见试跑（手工起，不在任何定时任务里）----------

SEARCH_TRIAL_USAGE = """用法：python3 cli.py search-trial [选项]

  --dry-run         只演练：读表、算要查几页、要花多少，不发任何付费请求
  --round 名字      跑哪一轮，一次一轮（默认 first）：
                      first    综合排序，每个词 3 页（最多 45 次）
                      latest   最新排序，每个词 2 页（最多 30 次）
                      repeat1  隔一小时再查一遍（最多 45 次）
                      repeat2  隔一天再查一遍（最多 45 次）
                      depth    前两个词翻到第 10 页（最多 20 次）
  --report-only     不查，只按已经拿到的页重新出一份报告
  --repair-first-only K07[,K12]
                    只做定向修复：对账本里旧的第 1 页「没给翻页用的值」记录（nosid），
                    只重拿这些词的第 1 页一次，不翻后面的页、不动其他词和其他页。
                    K 编号看账本/面板；默认只预览不发请求，也不改账本；加 --apply 才执行
  --apply           配合 --repair-first-only：真正发出重拿第 1 页的请求
  --state 哪儿      账本和拿到过的页存在哪：
                      local     本机的目录里（默认；开发用，见 --state-dir）
                      registry  登记表 base 的「面板设置」表里——**面板用的就是这一份**，
                                和面板是同一本账、同一把锁（要配 FEISHU_REGISTRY）
  --state-dir 目录  --state local 时进度文件和报告放哪（默认 ~/.linkcheck/search-trial，不能在仓库里）
  --show-keywords   在屏幕上列出 K01… 各是哪个词（只打在屏幕上，不进报告）
  --table A,B       只查这几张表（没用登记表时必须点名）

整个试跑最多 280 次请求 / ¥20，发之前查，到了就停。说明见 docs/搜索可见试跑.md。"""


def _search_trial_options(args: list[str]) -> dict:
    """解析 `search-trial` 后面的参数。看不懂的参数当场退出——悄悄忽略一个
    拼错的 `--dry-run`，就是把演练跑成了真花钱。"""
    from xhsearch import visibility
    options = {"dry_run": False, "report_only": False, "show_keywords": False,
               "repair_first_only": [], "apply": False,
               "round": visibility.DEFAULT_ROUND, "state_dir": "", "state": "local"}
    rest = list(args)
    while rest:
        flag = rest.pop(0)
        if flag == "--dry-run":
            options["dry_run"] = True
        elif flag == "--report-only":
            options["report_only"] = True
        elif flag == "--show-keywords":
            options["show_keywords"] = True
        elif flag == "--apply":
            options["apply"] = True
        elif flag == "--repair-first-only":
            if not rest or rest[0].startswith("-"):
                sys.exit(f"--repair-first-only 后面要跟 K 编号，例如 K07 或 K07,K12\n\n{SEARCH_TRIAL_USAGE}")
            if options["repair_first_only"]:
                sys.exit("--repair-first-only 只能给一次")
            options["repair_first_only"] = _search_trial_repair_labels(rest.pop(0))
        elif flag in ("--round", "--state-dir", "--state"):
            if not rest:
                sys.exit(f"{flag} 后面要跟一个值\n\n{SEARCH_TRIAL_USAGE}")
            options[flag[2:].replace("-", "_")] = rest.pop(0).strip()
        elif flag in ("-h", "--help"):
            print(SEARCH_TRIAL_USAGE)
            raise SystemExit(0)
        else:
            sys.exit(f"看不懂的参数：{flag}\n\n{SEARCH_TRIAL_USAGE}")
    if options["round"] not in visibility.ROUNDS:
        sys.exit(f"没有叫 {options['round']!r} 的轮次，可选："
                 f"{'、'.join(visibility.ROUNDS)}")
    if options["state"] not in ("local", "registry"):
        sys.exit(f"--state 只认 local 或 registry，不认 {options['state']}\n\n{SEARCH_TRIAL_USAGE}")
    if options["state"] == "registry" and options["state_dir"]:
        sys.exit("--state registry 的账本存在登记表 base 里，不用 --state-dir；两个只能给一个")
    if options["dry_run"] and options["report_only"]:
        sys.exit("--dry-run 和 --report-only 只能用一个")
    if options["apply"] and not options["repair_first_only"]:
        sys.exit("--apply 只能和 --repair-first-only 一起用")
    if options["repair_first_only"]:
        if options["report_only"]:
            sys.exit("--repair-first-only 和 --report-only 只能用一个")
        if options["dry_run"] and options["apply"]:
            sys.exit("--dry-run 和 --apply 只能用一个")
    return options


def _search_trial_repair_labels(raw: str) -> list[str]:
    """把 --repair-first-only 的 K07,K12 解析成 ['K07','K12']；格式不对当场退出。"""
    text = str(raw or "").strip()
    parts = [part.strip() for part in text.split(",")]
    if not text or any(not part for part in parts):
        sys.exit(f"--repair-first-only 要写 K 编号，例如 K07 或 K07,K12\n\n{SEARCH_TRIAL_USAGE}")
    labels: list[str] = []
    for part in parts:
        matched = re.fullmatch(r"[Kk](\d{1,3})", part)
        if not matched or int(matched.group(1)) < 1:
            sys.exit(f"--repair-first-only 的编号看不懂：{part!r}（要 K07 这样的编号）\n\n{SEARCH_TRIAL_USAGE}")
        label = f"K{int(matched.group(1)):02d}"
        if label in labels:
            sys.exit(f"--repair-first-only 里有重复的编号：{label}")
        labels.append(label)
    return labels


def _search_trial_tables(selected: list[str] | None) -> list[tuple[str, feishu.Bitable]]:
    """试跑读哪几张表：登记表里开了「搜索检查」的那些。

    没用登记表（只有 FEISHU_TABLES）就没有逐表开关可看，必须用 `--table` 点名
    ——点名就是开关。绝不退化成「所有表都读」。
    """
    tables = _tables(selected)
    if not _REGISTRY_ROWS:
        if not selected:
            sys.exit("没用登记表（或这一次读不到它），没有「搜索检查」开关可看："
                     "用 --table 点名要查哪几张表")
        return tables
    switched = [(label, table) for label, table in tables
                if getattr(_REGISTRY_ROWS.get(table.table_id), "search_check", False)]
    if selected and len(switched) != len(tables):
        on = {label for label, _table in switched}
        sys.exit("--table 点名的这几张表没开「搜索检查」："
                 f"{'、'.join(label for label, _t in tables if label not in on)}。"
                 "先在登记表里把这张表的「搜索检查」勾上")
    if not switched:
        sys.exit("没有一张表开了「搜索检查」。在登记表里给要试的表勾上「搜索检查」"
                 "（老登记表没有这一列：手工加一列同名的复选框），"
                 "再把要查的词写进那几张表的「搜索关键词」（每行一样，或者只写一行）")
    return switched


def _search_trial_rows(tables, settings: Settings) -> list:
    """逐表读出（行, 「搜索关键词」那一格），**一张表一份**。只读，不写。

    词是表的：一张表的词是它所有行里写过的词合起来，所以每一行都要读出来
    ——格子空着的行也是这张表的帖子，要拿去和这张表的词对。
    读表本身在 trial.read_tables（面板那一栏用的是同一个），这里只管怎么说。
    """
    from xhsearch import trial

    name = settings.fields.search_keywords
    groups: list = []
    for read in trial.read_tables(tables, settings):
        if read.column == trial.UNREADABLE:
            sys.exit(f"表「{read.label}」：{read.error}。一分钱没花")
        if read.column == trial.COLUMN_MISSING:
            print(f"⚠ 表「{read.label}」还没有「{name}」这一列，这张表不查。"
                  "在面板「项目」里点它的「补齐缺的列」，或在飞书里手工加一列同名的多选列（文本也认）")
            continue
        if read.column == trial.COLUMN_WRONG_TYPE:
            print(f"⚠ 表「{read.label}」的「{name}」不是多选或文本列，这张表不查")
            continue
        print(f"表「{read.label}」：读到 {read.rows} 行，填了「{name}」的 {read.filled} 行"
              + ("" if read.filled else "——一个词都没写，这张表不查"))
        groups.append(read.pairs)
    return groups


def _search_trial_store():
    """`--state registry`：试跑在登记表 base 里的那几行（账本、租约、最近一份报告）。
    和面板那一栏用的是同一份（见 xhsearch/trial.py）。"""
    from xhsearch import panel_settings, tablespec, trial

    app_id, app_secret = _env("FEISHU_APP_ID"), _env("FEISHU_APP_SECRET")
    spec = os.environ.get("FEISHU_REGISTRY", "").strip()
    if not spec:
        sys.exit("--state registry 要配 FEISHU_REGISTRY：账本存在登记表那个 base 里。一分钱没花")
    try:
        target = tablespec.parse_target(spec, default_label="registry")
    except tablespec.BadTarget as exc:
        sys.exit(f"FEISHU_REGISTRY 看不懂：{exc}")
    store = panel_settings.SettingsStore(
        feishu.Workspace(app_id=app_id, app_secret=app_secret),
        lambda app_token, table_id: feishu.Bitable(
            app_id=app_id, app_secret=app_secret, app_token=app_token, table_id=table_id),
        target.app_token, log=lambda _line: None)
    return trial.TrialStore(store)


def cmd_search_trial(args: list[str], selected: list[str] | None = None) -> int:
    """搜索可见试跑。**只有人手工敲这条命令才会跑**，没有任何定时任务调它。

    顺序是故意的：所有「配得对不对」的检查（参数、进度文件、Key、表、词数）都在
    发第一个付费请求之前做完，哪一步不对就退出，一分钱不花。
    """
    import pathlib
    from xhsearch import visibility

    options = _search_trial_options(args)
    round_ = visibility.ROUNDS[options["round"]]
    dry_run, report_only = options["dry_run"], options["report_only"]
    repair = bool(options["repair_first_only"])
    preview = dry_run or report_only or (repair and not options["apply"])
    in_registry = options["state"] == "registry"
    state_dir = None
    if not in_registry:
        state_dir = pathlib.Path(
            options["state_dir"] or visibility.default_state_dir()).expanduser()
        problem = visibility.check_state_dir(state_dir, pathlib.Path(__file__).resolve().parent)
        if problem:
            sys.exit(problem)

    settings = build_settings()
    key = _api_keys().get(providers.TIKHUB, "")
    if not key and not preview:
        sys.exit("没配 TIKHUB_API_KEY：搜索只走 TikHub（和巡查用的是同一个 Key）。一分钱没花")
    store = _search_trial_store() if in_registry else None
    # 真跑的时候**先拿锁、再读账本**，一直拿到最后一次存盘。反过来（先读账本，读表、
    # 展开短链之后才拿锁）的话，这中间另一个试跑跑完了，我们手里的就是一份旧账：
    # 它拿到的页会被再付一遍钱，存盘时还会把它记的账盖掉，上限就按少记的账在查。
    # 本机的目录用文件锁；存在登记表 base 里的用那张表里的租约（面板也看它）。
    lease = None
    if not preview:
        try:
            if store is not None:
                from xhsearch import trial
                try:
                    lease = store.acquire("命令行", round_.name)
                except trial.Busy as exc:
                    sys.exit(f"另一个试跑正在跑（{exc}）。两个一起跑会各记各的账，这次不跑")
                except visibility.StateError as exc:
                    sys.exit(f"{exc}。一分钱没花")
            else:
                lease = runlock.acquire("cli.py search-trial",
                                        path=str(state_dir / "trial.lock"))
        except runlock.Busy as exc:
            sys.exit(f"另一个试跑正在跑（{exc}）。两个一起跑会各记各的账，这次不跑")
    try:
        return _search_trial_locked(options, round_, state_dir, settings, key, selected,
                                    paid=lease is not None, store=store,
                                    lease=lease if store is not None else None)
    finally:
        if lease is not None:
            lease.release()


def _search_trial_locked(options: dict, round_, state_dir, settings: Settings, key: str,
                         selected: list[str] | None, *, paid: bool, store=None,
                         lease=None) -> int:
    """试跑的正文。`paid` 为真时调用方**已经拿着**锁（见 cmd_search_trial）；
    账本只在这里读，所以读到的一定是别的试跑存完盘之后的那一份。
    `store` 不是 None = 账本在登记表 base 里（`--state registry`），`lease` 是它的租约。"""
    from xhsearch import balance as balance_mod, shortlink, visibility

    dry_run = options["dry_run"]
    if lease is not None and lease.took_over:
        from xhsearch import trial
        print(f"上一个试跑没有正常收尾。先等 {int(trial.TAKEOVER_GRACE_SECONDS)} 秒："
              "它要是还有一个请求在路上，等那一页存进账本，免得同一页付两遍钱…")
        store.wait_out_previous(lease)
    try:
        state = (store.load_state(lease) if store is not None
                 else visibility.State.load(state_dir / "state.json"))
    except visibility.StateError as exc:
        sys.exit(str(exc))

    groups = _search_trial_rows(_search_trial_tables(selected), settings)
    repair = bool(options.get("repair_first_only"))
    resolver = None if (dry_run or (repair and not options.get("apply"))) else shortlink.Resolver()

    def resolve(url: str):
        if lease is not None:
            lease.keepalive()              # 读表、展开短链拖得久：别让租约在这期间过期
        return resolver.resolve(url).content_id

    if lease is not None:
        lease.keepalive()
    info = visibility.intake(groups, resolve=resolve if resolver else None)
    if repair:
        return _search_trial_repair(options, round_, state, info, settings, key, selected,
                                    store=store, state_dir=state_dir, lease=lease)
    if not info.keywords:
        if info.sentence_cells:
            print(f"有 {info.sentence_cells} 格「{settings.fields.search_keywords}」像一句话"
                  "（有句号、问号、冒号，或有一段太长），整格不查")
        sys.exit(f"没有可查的词：开了「搜索检查」的表里，要么「{settings.fields.search_keywords}」"
                 "一个词都没写，要么写了词的表里没有一篇对得了的帖子"
                 f"（小红书、没失效、拿得到笔记 ID、填了「{settings.fields.publish_time}」）。"
                 "一分钱没花")
    refusal = state.register(info.keywords, live_only=True)
    if refusal:
        sys.exit(refusal + "。一分钱没花")
    keywords = sorted(((state.number(visibility.keyword_hash(word)) or 0,
                        word, visibility.keyword_hash(word)) for word in info.keywords))
    if options["show_keywords"]:
        print("词的编号（只打在屏幕上，不进报告）：")
        for number, word, _digest in keywords:
            print(f"  K{number:02d} = {word}")
    ordered = [(word, digest) for _number, word, digest in keywords]
    price = providers.get_provider(providers.TIKHUB).yuan_per_call("xhs", providers.SEARCH)

    if dry_run:
        for line in visibility.dry_run_lines(round_, info, state, price,
                                             [digest for _word, digest in ordered]):
            print(line)
        if not key:
            print("  ⚠ 还没配 TIKHUB_API_KEY，真跑之前要配上")
        print("  去掉 --dry-run 才会真的查。")
        return 0

    result = None
    if paid:
        if lease is not None:
            problem = lease.check()        # 读表、展开短链可能拖了很久；先核租约再落盘
            if problem:
                sys.exit(f"{problem}。一分钱没花")
        try:
            state.save()                   # 词的编号先落盘
        except visibility.StateError as exc:
            sys.exit(f"账本存不上（{exc}）。一分钱没花")
        _all, now_digests, _left = visibility.select(
            round_, [d for _w, d in ordered], state)
        need, _have = visibility.plan(round_, now_digests, state)
        print(f"▶ {round_.label}：还要发最多 {need} 次（约 ¥{need * price:.2f}，失败重试的也算在这 "
              f"{need} 次里）；"
              f"账本上已经 {state.calls} 次 / ¥{state.yuan:.2f}，"
              f"上限 {visibility.MAX_CALLS} 次 / ¥{visibility.MAX_YUAN:.0f}")
        before = _tikhub_balance_usd(balance_mod, key) if need else None
        result = visibility.run_round(round_, ordered, state, key,
                                      guard=lease.check if lease is not None else None,
                                      budget=need)
        if (lease is not None and lease.lost) or getattr(state, "superseded", False):
            # 租约丢了 / 账本被别处存过：手里这份账本是旧的。不再写、不出报告
            # ——出了会把接手那一方存在登记表 base 里的报告盖掉。
            print(f"⏹ 这一边停了：{result.stopped or lease.lost}。这一边发了 {result.requests} 次请求"
                  "（发之前都已经记在账上）。另一个试跑接手了，账本和报告以它的为准，这一边不出报告")
            return 1
        if result.requests and before is not None:
            after = _tikhub_balance_usd(balance_mod, key)
            if after is not None:
                state.data["balance"].append(
                    visibility.record_balance_reconciliation(
                        round_.name,
                        result,
                        balance_before_usd=before,
                        balance_after_usd=after,
                        at=int(time.time()),
                    )
                )
        try:
            state.save()
        except visibility.StateError as exc:
            print(f"⚠ 最后一次存账本没存上（{exc}）；发出去的每一次在发之前都已经记上了")
            if getattr(state, "superseded", False):
                # 存的时候才发现账本被别处存过：另一个试跑接手了。不出报告，免得把它的报告盖掉
                print("⏹ 另一个试跑接手了，账本和报告以它的为准，这一边不出报告")
                return 1
        print(f"■ 这一轮：新拿到 {result.fetched} 页，沿用 {result.reused} 页，"
              f"没拿到 {result.failed} 页；发了 {result.requests} 次请求，"
              f"按多了算 ¥{result.yuan:.2f}"
              + (f"（TikHub 写明不扣费的 {result.free} 次没记钱）" if result.free else "")
              + (f"；{result.no_session} 个词的第 1 页没给翻页用的会话值，只看了第 1 页"
                 if result.no_session else ""))
        if result.stopped:
            print(f"⏹ 中途停了：{result.stopped}。还差 {result.todo} 页；拿到的页都留着，"
                  "再跑同一条命令只补没拿到的")
        elif result.todo:
            print(f"  还差 {result.todo} 页没拿到。再跑同一条命令只补这几页")

    return _search_trial_report(round_, state, info, settings, selected, store, state_dir, result)


def _search_trial_repair_targets(labels: list[str], round_, state, info):
    """把 K 编号落成（编号, 词, 哈希）；不允许的当场返回一句拒跑原因。"""
    from xhsearch import visibility

    by_number: dict[int, list[str]] = {}
    for digest, number in (state.data.get("keywords") or {}).items():
        if isinstance(number, int) and not isinstance(number, bool):
            by_number.setdefault(number, []).append(digest)
    word_by_digest = {visibility.keyword_hash(word): word for word in info.keywords}
    targets: list[tuple[int, str, str]] = []
    for label in labels:
        number = int(label[1:])
        digests = by_number.get(number) or []
        if len(digests) != 1:
            return f"{label} 在账本里不存在或编号不唯一，不能定向修复"
        digest = digests[0]
        record = state.page(round_.name, digest, 1)
        if record is None:
            return f"{label} 没有第 1 页记录，不能定向修复"
        if not (record.get("nosid") and record.get("ids")):
            return f"{label} 不是旧的第 1 页「没给翻页用的值」记录（没有 nosid），不用修"
        word = word_by_digest.get(digest)
        if not word:
            return f"{label} 对应的词现在不在开了「搜索检查」的表里，找不到原词，不能定向修复"
        targets.append((number, word, digest))
    return targets


def _search_trial_repair(options: dict, round_, state, info, settings: Settings, key: str,
                         selected: list[str] | None, *, store=None, state_dir=None,
                         lease=None) -> int:
    """定向修复旧 nosid 第 1 页：默认只预览；--apply 才每个词只重拿第 1 页一次。"""
    from xhsearch import balance as balance_mod, visibility

    targets = _search_trial_repair_targets(options["repair_first_only"], round_, state, info)
    if isinstance(targets, str):
        sys.exit(targets + "。一分钱没花")
    price = providers.get_provider(providers.TIKHUB).yuan_per_call("xhs", providers.SEARCH)
    for number, word, digest in targets:
        record = state.page(round_.name, digest, 1) or {}
        shown = f" = {word}" if options.get("show_keywords") else ""
        print(f"  K{number:02d}{shown}：第 1 页 {len(record.get('ids') or [])} 篇，旧记录没有翻页会话值；只重拿这一页")
    total = len(targets)
    print(f"定向修复：{total} 个词，每个词只重拿第 1 页 1 次（最多 {total} 次请求，约 ¥{total * price:.2f}）；"
          "不翻第 2、3 页，不动其他词和其他页。")
    print(f"账本当前 {state.calls} 次 / ¥{state.yuan:.2f}，总上限 {visibility.MAX_CALLS} 次 / ¥{visibility.MAX_YUAN:.0f}。")
    if state.calls + total > visibility.MAX_CALLS or state.yuan + total * price > visibility.MAX_YUAN + 1e-9:
        sys.exit(f"账本剩下的额度不够修这 {total} 个词。一分钱没花")
    if not options.get("apply"):
        print("这是预览：没发任何请求，也没改账本；确认后加 --apply 执行。")
        return 0
    if not key:
        sys.exit("没配 TIKHUB_API_KEY：搜索只走 TikHub。一分钱没花")
    if lease is not None:
        problem = lease.check()
        if problem:
            sys.exit(f"{problem}。一分钱没花")
    before = _tikhub_balance_usd(balance_mod, key)
    result = visibility.repair_first_only(
        round_, [(word, digest) for _number, word, digest in targets], state, key,
        guard=lease.check if lease is not None else None, log=print)
    if (lease is not None and lease.lost) or getattr(state, "superseded", False):
        print("⏹ 另一个试跑接手了，账本和报告以它的为准，这一边不出报告")
        return 1
    if result.requests and before is not None:
        after = _tikhub_balance_usd(balance_mod, key)
        if after is not None:
            state.data["balance"].append(
                visibility.record_balance_reconciliation(
                    round_.name, result, balance_before_usd=before,
                    balance_after_usd=after, at=int(time.time())))
    print(f"■ 定向修复：新拿到 {result.fetched} 页，没拿到 {result.failed} 页；"
          f"发了 {result.requests} 次请求，按多了算 ¥{result.yuan:.2f}"
          + (f"（TikHub 写明不扣费的 {result.free} 次没记钱）" if result.free else ""))
    if result.no_session:
        print("  重拿后第 1 页仍没给翻页用的会话值；后面的页还是翻不了")
    if result.stopped:
        print(f"⏹ 中途停了：{result.stopped}。已经响应重拿的词照常保存，其余没发")
    print("  这次只重拿了第 1 页；后面第 2、3 页要不要补，再跑普通 search-trial（或在面板上继续）。")
    return _search_trial_report(round_, state, info, settings, selected, store, state_dir, result)


def _search_trial_report(round_, state, info, settings: Settings, selected: list[str] | None,
                         store, state_dir, result) -> int:
    from xhsearch import visibility

    # 只报表里现在有的词（交给 `select` 的那些）：删掉的词还记在这一轮里，报告只说一句有几个。
    # 用 --table 只点了一部分表时不这么做：别的表的词不在这一次读到的词里，可它们没被删掉。
    report = visibility.build_report(
        state, info.posts, tz=settings.display.tz(),
        comment_floor=settings.thresholds.tier_evaluating, intake_info=info,
        current_words=None if selected else {visibility.keyword_hash(w) for w in info.keywords})
    print()
    print(visibility.render_report(report))
    if store is not None and result is None:
        stale = store.stale_for_report(state)
        if stale:
            # 没拿租约的「只重出报告」：别把正在跑 / 刚跑完那一方存的报告盖成旧数
            print(f"报告没存进登记表 base：{stale}")
            return 1
    if store is not None:
        # 账本在登记表 base 里：报告也存一份到那儿，面板那一栏打开就是这一份。本机不留文件。
        try:
            store.save_result({
                "at": int(time.time()), "kind": "run" if result is not None else "report",
                "round": round_.name if result is not None else "",
                "run": ({"fetched": result.fetched, "reused": result.reused,
                         "failed": result.failed, "requests": result.requests,
                         "yuan": round(result.yuan, 2), "todo": result.todo,
                         "stopped": result.stopped, "no_session": result.no_session}
                        if result is not None else None),
                "text": visibility.render_report(report)})
            print("报告也存了一份到登记表 base 里，面板「搜索可见试跑」那一栏看得到（只有计数）")
        except Exception as exc:                                # noqa: BLE001
            print(f"⚠ 报告没存进登记表 base（{type(exc).__name__}）；上面屏幕上这一份是完整的")
    else:
        text_path, json_path = visibility.write_report(state_dir, report)
        print(f"报告：{text_path}\n      {json_path}（都只有计数，没有词、链接、笔记 ID）")
    return 0 if result is None or result.clean else 1


def _tikhub_balance_usd(balance_mod, key: str):
    """TikHub 余额（美元）。零费用的端点（见 xhsearch/balance.py）；读不到返回 None，
    不打印原因——那句话里可能带着对方回的东西。"""
    try:
        found = balance_mod.read_tikhub(key, base=providers.TIKHUB_BASE,
                                        usd_to_cny=providers.usd_to_cny())
    except Exception:                                           # noqa: BLE001
        return None
    return found.amount if found.ok else None


def pop_table_flag(args: list[str]) -> list[str] | None:
    """从参数里取出 `--table A,B`（就地删掉这两项）。没传返回 None。

    tools/ 下的脚本也用它：同一种写法、同一套报错。
    """
    if "--table" not in args:
        return None
    index = args.index("--table")
    if index + 1 >= len(args):
        sys.exit("--table 后面要跟表标签（FEISHU_TABLES 里起的名字），多个用逗号分隔")
    selected = [s.strip() for s in args[index + 1].split(",") if s.strip()]
    if not selected:
        # 「--table ,」这类写法解析出空清单。空清单和「没传 --table」
        # 在下游没法区分，会静默变成全表都跑——必须在这里吵闹。
        sys.exit("--table 后面要跟表标签（FEISHU_TABLES 里起的名字），多个用逗号分隔")
    if len(set(selected)) != len(selected):
        # `--table A,A` 会让同一张表被读两遍、付费刷两遍，两次结果还可能
        # 互相覆盖。仓库对 FEISHU_TABLES 里的重复物理表已经是报错处理，
        # 这里保持同一口径。
        sys.exit(f"--table 里有重复的表标签：{'、'.join(selected)}——"
                 "同一张表刷两次是白花钱")
    del args[index:index + 2]
    return selected


def settings_for_table(settings: Settings, table: feishu.Bitable) -> Settings:
    """这张表专用的 Settings：全局那份 + 注册表里这一行的逐表阈值（归档天数等）。

    必须先调过 `_tables()`（它顺手把注册表读进 `_REGISTRY_ROWS`）。
    """
    row = _REGISTRY_ROWS.get(table.table_id)
    if row is None:
        return settings
    from xhsearch import registry as registry_mod
    return registry_mod.apply_overrides(settings, row, log=print)


def main(argv: list[str]) -> int:
    _line_buffer_stdout()
    load_env_or_exit()
    args = list(argv[1:])
    selected = pop_table_flag(args)
    if not args:
        print(__doc__)
        return 2
    command = args[0]
    if command == "doctor":
        return cmd_doctor(selected)
    if command == "serve":
        return cmd_serve(selected)
    if command == "init-registry":
        return cmd_init_registry()
    if command == "chats":
        return cmd_chats()
    if command == "search-trial":
        return cmd_search_trial(args[1:], selected)
    if command in ("sweep", "queue", "estimate"):
        return _run(command, None, selected)
    if command == "row":
        if len(args) < 2:
            sys.exit("用法：python3 cli.py row <record_id> [<record_id> ...] [--table 标签]")
        return _run("row", args[1:], selected)
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
