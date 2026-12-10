#!/usr/bin/env python3
"""倒推每张表里的「已失效」「疑似受限」大约是哪天出现的。只读，不花钱。

    python3 tools/gone_history.py                 # 所有登记的表
    python3 tools/gone_history.py --table 某张表   # 只看一张（标签同 cli.py --table）
    python3 tools/gone_history.py --list 40        # 明细多列几行（默认 30）

Windows 上把 python3 换成 python。Key 从环境变量或仓库根的 .env 读（同 cli.py）。

为什么要倒推：表里没有「判失效的时刻」这一列，「巡检留痕」也不记每一行的巡查
状态（它只记成功扫到的负面评论、面板上的处理状态、每轮开始和结束）。能用的只有
每行现在的三格：「巡查状态」「连续失败次数」「最近检查时间」。

已失效的行按 72 → 144 → 288 小时退避复查（rows.Row.gone_backoff_hours），每复查
一次「连续失败次数」加 1。所以从现在的次数和最近检查时间往回减，就是它被判失效的
大致时刻。这是**估计**，三处会偏：

* 巡检只会比到期晚、不会早，所以算出来的是「最晚这一天」，真实时刻可能更早；
* 有人手动勾「排队刷新」复查过的行，次数涨得比退避快，算出来会偏早；
* 后来又取到了、已经回到「正常」的行不在这里——只数**现在**还是失效的；
* 2026-12-08 起，主通道读到小红书空壳会当场用详情接口确认，确认了第一次就判失效
  （错误码 shell_no_note）。之后的复查不再确认，诊断里的错误码被覆盖成 empty_shell，
  分不出是第 1 次还是第 2 次判的。这种行按第 2 次算（最晚），另外标出可能早一档的日期。

只发飞书的读请求（注册表一次、每张表一次整表读），不调 TikHub / SocialDataX。
"""

from __future__ import annotations

import pathlib
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

SHANGHAI = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000

# 第一次看到就定罪的错误码（providers / protocol 里 definitive=True 的 GONE）：
# TikHub 小红书详情 data 为空、评论空壳经详情确认（shell_no_note）、抖音详情 filter_list 命中、
# SocialDataX 1008。这些行「连续失败次数」= 1 的那一次就已经是「已失效」了。
DEFINITIVE_CODES = frozenset({"no_note", "shell_no_note", "filtered", "1008"})

# 从这天（北京时间）起，小红书空壳可以第一次就定罪（见模块说明最后一条）。
SHELL_ONE_SHOT_SINCE_MS = int(datetime(2026, 12, 8, tzinfo=SHANGHAI).timestamp() * 1000)

_CODE = re.compile(r"错误码\s*([0-9A-Za-z_.\-]+)")


def error_code(text: str) -> str:
    """从「诊断信息」里抠出错误码（operator_text 的写法：「…（错误码 X，request_id=…）」）。"""
    found = _CODE.search(text or "")
    return found.group(1) if found else ""


def conviction_ms(last_ms: int, strikes: int, slowest_hours: float,
                  definitive: bool) -> int:
    """按退避节奏从「最近检查时间」倒推判失效的时刻。

    判失效那一次的计数是 c（权威码 1，启发式 2）。之后第 s 次（s ≥ c）确认到下一次
    复查的间隔是 slowest × 2^max(0, s − 2)，和 rows.Row.gone_backoff_hours 同一个算法。
    """
    first = 1 if definitive else 2
    hours = sum(slowest_hours * 2 ** min(max(0, s - 2), 10)
                for s in range(first, max(first, strikes)))
    return last_ms - int(hours * HOUR_MS)


@dataclass
class Finding:
    table: str
    record_id: str
    kind: str            # "已失效" / "疑似受限" / "熔断记过一次"
    at_ms: int           # 已失效：估计的判定时刻；另外两种：第一次没取到的时刻
    strikes: int
    last_ms: int
    code: str
    platform: str
    # 已失效、但判定时刻分不清是第 1 次还是第 2 次（见模块说明最后一条）：
    # 按第 1 次算的那个更早的时刻。None = 没有歧义，at_ms 就是估计。
    earliest_ms: Optional[int] = None


def classify(table: str, record_id: str, status: str, strikes: int,
             last_ms: Optional[int], diag: str, platform: str,
             slowest_hours: float, tags: tuple[str, ...] = ()) -> Optional[Finding]:
    """一行 → 一条发现；不是失效 / 嫌疑的行返回 None。纯函数。"""
    from xhsearch.rows import STATUS_FAILED, STATUS_GONE, STATUS_OK, STATUS_SUSPECT

    if last_ms is None:
        return None
    code = error_code(diag)
    if status == STATUS_GONE:
        at = conviction_ms(last_ms, strikes, slowest_hours, code in DEFINITIVE_CODES)
        earliest = None
        if platform == "xhs" and code == "empty_shell" and strikes >= 2:
            one_shot = conviction_ms(last_ms, strikes, slowest_hours, True)
            if one_shot >= SHELL_ONE_SHOT_SINCE_MS:
                earliest = one_shot
        return Finding(table, record_id, "已失效", at, strikes, last_ms, code, platform,
                       earliest)
    if (status == STATUS_SUSPECT
            or STATUS_SUSPECT in (tags or ())
            or (status == STATUS_OK and strikes >= 1)):
        return Finding(table, record_id, "疑似受限", last_ms, strikes, last_ms, code, platform)
    if status == STATUS_FAILED and strikes >= 1:
        # 熔断拦下的那一次：写成「刷新失败」，但已经记过一次失败。
        return Finding(table, record_id, "熔断记过一次", last_ms, strikes, last_ms, code,
                       platform)
    return None


def day(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, SHANGHAI).strftime("%m-%d")


def stamp(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, SHANGHAI).strftime("%m-%d %H:%M")


def report(findings: list[Finding], *, cutoff: str = "12-07", detail: int = 30) -> str:
    """把发现汇成给人看的几张小表。纯函数（cutoff 是北京时间的「月-日」）。"""
    lines: list[str] = []
    gone = [f for f in findings if f.kind == "已失效"]
    by_day: dict[str, Counter] = defaultdict(Counter)
    for f in gone:
        by_day[day(f.at_ms)][f.table] += 1
    lines.append("一、现在仍是「已失效」的行，按估计的判定日期（北京时间，最晚这一天）")
    if not gone:
        lines.append("  （没有）")
    for d in sorted(by_day):
        parts = "，".join(f"{t} {n}" for t, n in by_day[d].most_common())
        lines.append(f"  {d}  共 {sum(by_day[d].values()):>3} 行：{parts}")
    unsure = sum(1 for f in gone if f.earliest_ms is not None)
    if unsure:
        lines.append(f"  其中 {unsure} 行可能早一档判的：12-08 起小红书空壳当场确认就判失效，"
                     "之后的复查不再确认，诊断里只剩 empty_shell")

    lines.append("")
    lines.append("二、已失效按错误码和平台（看是哪种信号判的）")
    codes = Counter((f.platform or "?", f.code or "（诊断信息里没有错误码）") for f in gone)
    for (platform, code), n in codes.most_common():
        lines.append(f"  {platform:<7} {code:<24} {n:>4} 行")

    lines.append("")
    lines.append("三、此刻还没定论的行（第一次没取到，下一次检查再定）")
    pending = [f for f in findings if f.kind != "已失效"]
    if not pending:
        lines.append("  （没有）")
    pend: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for f in pending:
        pend[(day(f.at_ms), f.kind)][f.table] += 1
    for (d, kind) in sorted(pend):
        parts = "，".join(f"{t} {n}" for t, n in pend[(d, kind)].most_common())
        lines.append(f"  {d} {kind}：{parts}")

    early = sorted((f for f in gone if day(f.earliest_ms or f.at_ms) < cutoff),
                   key=lambda f: f.earliest_ms or f.at_ms)
    lines.append("")
    lines.append(f"四、{cutoff} 之前就已判失效的行（明细，最多 {detail} 行）")
    if not early:
        lines.append("  （没有）")
    for f in early[:detail]:
        when = stamp(f.at_ms) if f.earliest_ms is None else \
            f"{stamp(f.earliest_ms)}～{stamp(f.at_ms)}"
        lines.append(f"  估计 {when}  {f.table}  {f.record_id}  {f.platform}  "
                     f"连续 {f.strikes} 次  最近检查 {stamp(f.last_ms)}  {f.code or '—'}")
    if len(early) > detail:
        lines.append(f"  ……另有 {len(early) - detail} 行没列出（加 --list N 多列）")
    return "\n".join(lines)


def _args(argv: list[str]) -> tuple[Optional[list[str]], int]:
    selected = None
    detail = 30
    rest = list(argv)
    while rest:
        flag = rest.pop(0)
        if flag == "--table" and rest:
            selected = [s for s in rest.pop(0).split(",") if s.strip()]
        elif flag == "--list" and rest:
            detail = max(0, int(rest.pop(0)))
        else:
            sys.exit(f"看不懂的参数：{flag}（可用 --table 表标签、--list 行数）")
    return selected, detail


def main(argv: list[str]) -> int:
    selected, detail = _args(argv)

    import cli
    cli.load_env_or_exit()
    from xhsearch import feishu, runner

    settings = cli.build_settings()
    findings: list[Finding] = []
    for label, table in cli._tables(selected):
        per = cli.settings_for_table(settings, table)
        f = per.fields
        slowest = per.refresh.slowest_interval_hours() or 72
        try:
            known = table.field_names() or set()
            wanted = [c for c in (f.link, f.refresh_status, f.traffic_status,
                                  f.consecutive_failures, f.last_updated,
                                  f.failure_reason, f.monitoring)
                      if not known or c in known]
            records = table.search(wanted)
        except feishu.FeishuError as exc:
            print(f"⚠ {label}：读不了（{exc}），跳过")
            continue
        found = 0
        for record in records:
            row = runner.row_from_record(record, per)
            diag = feishu.read_text((record.get("fields") or {}).get(f.failure_reason))
            item = classify(label, row.record_id, row.refresh_status,
                            row.consecutive_failures, row.last_updated_ms, diag,
                            row.parsed.platform or "", slowest,
                            tags=tuple(row.current_tags))
            if item is not None:
                findings.append(item)
                found += 1
        print(f"读完 {label}：{len(records)} 行，其中失效 / 嫌疑 {found} 行"
              f"（已失效从每 {slowest:g} 小时起退避）")
    print()
    print(report(findings, detail=detail))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
