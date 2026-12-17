#!/usr/bin/env python3
"""按当前配置算月度成本，两家供应商分开报。

    python3 tools/estimate_cost.py [每天新发条数] [小红书占比]

计价（都已实地核实）：
    SocialDataX  全平台 10 积分/页，1 积分 = ¥0.01 → 一次调用 ¥0.10
    TikHub       小红书 $0.010/次（不参与走量折扣），抖音 $0.001/次
                 数字来自它自己公开免鉴权的计价接口 get_all_endpoints_info

调用次数（已从接口实测核实）：
    小红书 = 1 次评论调用（评论数 + 置顶 + 前 N 条一次拿全）
             + DETAIL_WITHIN_DAYS 天内的新笔记额外 1 次 detail（**默认 0 = 不调**）；
               开了 VISIBILITY_CHECK 则每次都额外 1 次 detail，不看帖龄
    抖音   = 1 次评论调用 + 恒定 1 次 detail
             （SocialDataX 的 comment_count 是 integer|null，必须兜底；
               detail 还是抖音删帖的确定信号和审核中标记的唯一来源）

对照组（全表日刷 / 纯手动 / 开或关 detail）和主表一样**两家分开报**、
按当前的 detail 配置算——以前它们按 SocialDataX 单价、并假定小红书开着
detail，报出来的「全表日刷」比真实贵了快一倍，拿它做决策会选错。

这里算的是**每篇只登记一行**、发布时间都填了、没有已失效行的理想表。
真表里同篇多行（一轮只付一次）、空发布时间（短链不巡查）、已失效
（退避复查）各有多少，跑 `python3 cli.py estimate` 看开头那几行计数。
不含「老帖继续查」名单上的帖子（这里满归档天数就停刷）；它们多花多少看面板那一栏的「30 天多花」。
也不含搜索可见日检（SEARCH_VISIBILITY_MONTHLY_CAP_YUAN）和评论多翻页（W-66，COMMENT_MAX_PAGES +
COMMENT_EXTRA_MONTHLY_CAP_YUAN）：这两项各按自己的月上限封顶，和巡查扣同一家供应商的余额，
脚本最后单列两行（开了写月上限，没开写「关」），充值时要加上。
"""

from __future__ import annotations

import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import cli  # noqa: E402  —— 复用同一份 .env 加载和计价覆盖，见 main()
from xhsearch import providers, search_daily  # noqa: E402
from xhsearch.config import Settings  # noqa: E402


def _yuan_per_call() -> float:
    """SocialDataX 单价，用作对照基准。

    每次调用时现取，不在导入时固化：计价覆盖是在 main() 里应用的，
    模块级常量会把覆盖前的旧价钉死。
    """
    return providers.SOCIALDATAX_YUAN


def tier_segments(settings: Settings) -> list[tuple[float, float, int]]:
    """把刷新分层切成 [(起始天, 结束天, 刷新间隔小时)] 的**区间**清单。

    ⚠️ 这里是这个脚本最容易算错的地方，之前就错过：

    1. 归档线不等于最后一档的端点。`archive_after_days` 比 tiers 末端**小**时
       （比如 tiers 到 30 天、archive 设 14 天），超过 14 天的帖子根本不再刷，
       但旧算法照样把整个 8–30 天档算进人口，成本凭空多算一倍多。
       反过来 archive 比末端大时，末档要按「沿用最后一档间隔」延长。
       两条都要和 RefreshTiers.interval_hours_for_age 的口径完全一致。
    2. 区间要真的按天切，不能拿档位端点代表整档。
    3. **端点要 +1。** 档位按完整天数判（`interval_hours_for_age` 里的
       `math.floor`，和飞书 DATEDIF 同口径），所以「2 天档」覆盖的是
       第 0、1、2 天，连续时间上是 [0, 3)；归档线 30 同理是「满 31 天才停」。
       少了这个 +1，projection 会比真实少算整整一天的高频刷新。
    """
    # +1 见上面第 3 条：配置里的天数是**完整天数**的上界，不是连续时间的端点。
    archive = float(settings.refresh.archive_after_days) + 1.0
    segments: list[tuple[float, float, int]] = []
    start = 0.0
    for max_age_days, interval_hours in settings.refresh.tiers:
        end = min(float(max_age_days) + 1.0, archive)
        if end > start:
            segments.append((start, end, interval_hours))
        start = float(max_age_days) + 1.0
        if start >= archive:
            return segments
    # 超出最后一档年龄但还没到归档线：沿用最后一档的间隔。
    if settings.refresh.tiers and archive > start:
        segments.append((start, archive, settings.refresh.tiers[-1][1]))
    return segments


def _overlap(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    return max(0.0, min(a_end, b_end) - max(a_start, b_start))


def tier_population(settings: Settings, per_day: float) -> list[tuple[str, float, int, float]]:
    """返回 [(档位说明, 该档笔记数, 刷新间隔小时, 每天刷新次数)]"""
    return [
        (f"{start:g}-{end:g} 天", per_day * (end - start), interval, 24 / interval)
        for start, end, interval in tier_segments(settings)
    ]


def _calls_by_platform(per_day: float, xhs_share: float, settings: Settings):
    """按区间交集算调用次数，返回（小红书调用/天, 抖音调用/天, 评论调用, detail 调用）。

    小红书的 detail 只在 `xhs_detail_window_days()` 之内补（开了可见性检查 = 全部帖龄），而这个窗口可以落在
    某一档的**中间**（比如 detail 7 天、档位是 3–7/8–30）。按「整档有或没有」
    近似会整档算错；这里取区间交集，误差为零。
    """
    xhs_calls = dy_calls = 0.0
    comment_calls = detail_calls = 0.0
    detail_window = settings.xhs_detail_window_days()
    for start, end, interval_hours in tier_segments(settings):
        refreshes = 24 / interval_hours
        population = per_day * (end - start)
        xhs_posts = population * xhs_share
        dy_posts = population * (1 - xhs_share)

        # 评论调用：这一段里每篇每天刷 refreshes 次。
        xhs_calls += xhs_posts * refreshes
        dy_calls += dy_posts * refreshes
        comment_calls += population * refreshes

        # 小红书 detail：只算落在 detail 窗口里的那部分天数。
        detail_days = _overlap(start, end, 0.0, detail_window)
        xhs_detail = per_day * detail_days * xhs_share * refreshes
        xhs_calls += xhs_detail
        # 抖音 detail：恒定追加（评论接口的 comment_count 可能为 null）。
        dy_calls += dy_posts * refreshes
        detail_calls += xhs_detail + dy_posts * refreshes
    return xhs_calls, dy_calls, comment_calls, detail_calls


def estimate(per_day: float, xhs_share: float, settings: Settings) -> dict:
    tiers = tier_population(settings, per_day)
    total_posts = sum(t[1] for t in tiers)
    xhs_calls, dy_calls, comment_calls, detail_calls = _calls_by_platform(
        per_day, xhs_share, settings)

    rows = []
    for (start, end, interval_hours), (label, population, _, refreshes) in zip(
            tier_segments(settings), tiers):
        detail_days = _overlap(start, end, 0.0, settings.xhs_detail_window_days())
        tier_calls = (
            population * refreshes                                        # 评论
            + per_day * detail_days * xhs_share * refreshes               # 小红书 detail
            + population * (1 - xhs_share) * refreshes                    # 抖音 detail
        )
        rows.append({"label": label, "posts": population,
                     "interval": interval_hours, "calls": tier_calls})

    total_calls = comment_calls + detail_calls
    return {
        "posts": total_posts,
        "rows": rows,
        "comment_calls": comment_calls,
        "detail_calls": detail_calls,
        "calls_per_day": total_calls,
        "xhs_calls_per_day": xhs_calls,
        "douyin_calls_per_day": dy_calls,
        "yuan_per_day": total_calls * _yuan_per_call(),
        "yuan_per_month": total_calls * _yuan_per_call() * 30,
    }


def _split_by_platform(per_day: float, xhs_share: float, settings: Settings):
    """把每天的调用次数按平台拆开。双通道之后两家单价差 10 倍，不拆就算不出钱。"""
    xhs_calls, dy_calls, _, _ = _calls_by_platform(per_day, xhs_share, settings)
    return xhs_calls, dy_calls


def _month(xhs_calls: float, dy_calls: float) -> tuple[float, float]:
    """每天的调用次数 → (走 TikHub 的月成本, 走 SocialDataX 的月成本)。"""
    sdx = providers.get_provider("socialdatax")
    tik = providers.get_provider("tikhub")
    return ((xhs_calls * tik.yuan_per_call("xhs", "comments")
             + dy_calls * tik.yuan_per_call("douyin", "comments")) * 30,
            (xhs_calls * sdx.yuan_per_call("xhs", "comments")
             + dy_calls * sdx.yuan_per_call("douyin", "comments")) * 30)


def capped_extras(settings: Settings, environ=None) -> list[str]:
    """不在分层刷新那些数里、各按自己的月上限封顶的两项，一项一行：搜索可见日检、评论多翻页（W-66）。

    这两项和巡查从同一家供应商（默认 TikHub）的余额里扣钱，做月度充值决策时要加上；开了的按月上限算（花不满就更少），
    没开写「关」。开没开的判法和生产一致：日检看 `search_daily.monthly_cap`，多翻页要
    `COMMENT_MAX_PAGES > 1` 且月上限是正数（`cli._comment_extra_budget`）。
    """
    env = os.environ if environ is None else environ
    cap, problem = search_daily.monthly_cap(env)
    if cap is not None:
        search = f"按月上限封顶，≤ ¥{cap:,.2f}/月（{search_daily.ENV}）"
    else:
        search = f"关（{problem or '没设 ' + search_daily.ENV}）"
    if settings.comment_max_pages > 1 and settings.comment_extra_monthly_cap_yuan > 0:
        comment = (f"按月上限封顶，≤ ¥{settings.comment_extra_monthly_cap_yuan:,.2f}/月"
                   f"（COMMENT_EXTRA_MONTHLY_CAP_YUAN，每篇最多 {settings.comment_max_pages} 页）")
    else:
        comment = "关（COMMENT_MAX_PAGES 是 1，或 COMMENT_EXTRA_MONTHLY_CAP_YUAN 没设正数）"
    return [f"  搜索可见日检：{search}", f"  评论多翻页：{comment}"]


def flat_daily(total_posts: float, xhs_share: float, xhs_detail_posts: float = 0.0) -> dict:
    """对照组：不分层，每天全表刷一遍。

    xhs_detail_posts = 落在 DETAIL_WITHIN_DAYS 窗口里的小红书篇数：只有它们
    每天多一次 detail（和生产一样按帖龄判），不是全部小红书都翻倍。
    """
    xhs = total_posts * xhs_share + xhs_detail_posts
    dy = total_posts * (1 - xhs_share) * 2
    tik, sdx = _month(xhs, dy)
    return {"calls_per_day": xhs + dy, "xhs_calls": xhs, "dy_calls": dy,
            "tikhub_month": tik, "socialdatax_month": sdx,
            # 老字段名：SocialDataX 口径，留给还在读它的调用方。
            "yuan_per_month": sdx}


def main() -> int:
    # 这个脚本是用来**做月度成本决策**的，所以它必须和生产读同一份配置：
    # 不只是计价覆盖（USD_TO_CNY / TIKHUB_USD_*），还包括 DETAIL_WITHIN_DAYS。
    # 自己 new 一个裸 Settings() 的话，生产设了 DETAIL_WITHIN_DAYS=0
    # （关掉小红书 detail）时，这里仍按编译进代码的 7 天窗口算，
    # 把每一次合格的小红书刷新都多算一个付费调用，成本被系统性高估。
    cli.load_env_or_exit()

    per_day = float(sys.argv[1]) if len(sys.argv) > 1 else 20.0
    xhs_share = float(sys.argv[2]) if len(sys.argv) > 2 else 0.7
    if per_day <= 0:
        print("每天新发条数要大于 0", file=sys.stderr)
        return 2
    if not 0 <= xhs_share <= 1:
        print("小红书占比要在 0 和 1 之间（如 0.7）", file=sys.stderr)
        return 2

    settings = cli.build_settings()
    result = estimate(per_day, xhs_share, settings)

    print(f"假设：每天新发 {per_day:.0f} 条，小红书占 {xhs_share:.0%}，"
          f"{settings.refresh.archive_after_days} 天后归档停刷")
    print(f"稳态在管：{result['posts']:.0f} 条\n")

    print(f"{'档位':<14}{'条数':>8}{'刷新间隔':>10}{'调用/天':>10}")
    print("-" * 44)
    for row in result["rows"]:
        print(f"{row['label']:<14}{row['posts']:>8.0f}{row['interval']:>8}h{row['calls']:>10.0f}")
    print("-" * 44)
    print(f"{'合计':<14}{result['posts']:>8.0f}{'':>10}{result['calls_per_day']:>10.0f}")
    print(f"\n  其中评论调用 {result['comment_calls']:.0f}／detail 调用 {result['detail_calls']:.0f}")
    xhs_calls, dy_calls = _split_by_platform(per_day, xhs_share, settings)
    sdx = providers.get_provider("socialdatax")
    tik = providers.get_provider("tikhub")
    sdx_month = (xhs_calls * sdx.yuan_per_call("xhs", "comments")
                 + dy_calls * sdx.yuan_per_call("douyin", "comments")) * 30
    tik_month = (xhs_calls * tik.yuan_per_call("xhs", "comments")
                 + dy_calls * tik.yuan_per_call("douyin", "comments")) * 30

    print(f"\n  按平台拆：小红书 {xhs_calls:.0f} 次/天，抖音 {dy_calls:.0f} 次/天")
    print(f"\n【分层刷新 · 全走 SocialDataX】 {result['calls_per_day']:.0f} 次/天 "
          f"= ¥{sdx_month:,.0f}/月")
    print(f"【分层刷新 · 全走 TikHub】     同样次数 = ¥{tik_month:,.0f}/月"
          f"（省 {100 * (1 - tik_month / sdx_month):.0f}%）")
    print(f"  其中抖音那段：¥{dy_calls * _yuan_per_call() * 30:,.0f} → "
          f"¥{dy_calls * tik.yuan_per_call('douyin', 'comments') * 30:,.0f}/月"
          f"（这是省得最狠的一块）")
    print(f"\n  当前配置：小红书主通道 {settings.channels.primary('xhs')}，"
          f"抖音主通道 {settings.channels.primary('douyin')}")

    print("\n对照组（两家分开报，按当前的 detail 配置）：")
    in_window = _overlap(0.0, float(settings.refresh.archive_after_days) + 1.0,
                         0.0, settings.xhs_detail_window_days())
    flat = flat_daily(result["posts"], xhs_share,
                      xhs_detail_posts=per_day * in_window * xhs_share)
    print(f"【全表日刷】 {flat['calls_per_day']:.0f} 次/天 = "
          f"TikHub ¥{flat['tikhub_month']:,.0f}/月，"
          f"SocialDataX ¥{flat['socialdatax_month']:,.0f}/月")

    clicked = result["posts"] * 0.15
    manual_xhs = clicked * xhs_share
    manual_dy = clicked * (1 - xhs_share) * 2
    tik, sdx = _month(manual_xhs, manual_dy)
    print(f"【纯手动点】 {manual_xhs + manual_dy:.0f} 次/天（按 15% 行被点到估）"
          f" = TikHub ¥{tik:,.0f}/月，SocialDataX ¥{sdx:,.0f}/月"
          f"  ⚠ 没被点到的行永远不更新，最坏陈旧度无穷大")

    if settings.xhs_detail_window_days() > 0:
        other = estimate(per_day, xhs_share, _with_xhs_detail(settings, 0))
        label = "【分层 + 关掉小红书 detail】"
        cost = "（代价：被藏起来、别人打不开的帖看不见，死讯晚一轮定罪）"
    else:
        other = estimate(per_day, xhs_share, _with_xhs_detail(settings, 7))
        label = "【分层 + 开小红书 detail 7 天】"
        cost = "（多买的：「仅作者可见」风控的唯一证据、一轮定罪的死讯；赞藏不落表）"
    tik, sdx = _month(other["xhs_calls_per_day"], other["douyin_calls_per_day"])
    print(f"{label} {other['calls_per_day']:.0f} 次/天 = "
          f"TikHub ¥{tik:,.0f}/月，SocialDataX ¥{sdx:,.0f}/月  {cost}")

    print("\n另有两项不在上面这些数里，各按自己的月上限封顶（和巡查扣同一家供应商的余额，充值时加上）：")
    for line in capped_extras(settings):
        print(line)
    return 0


def _with_xhs_detail(settings: Settings, days: int) -> Settings:
    other = Settings()
    other.refresh = settings.refresh
    other.detail_within_days = days
    other.visibility_check = False
    return other


def simulate_old_post_backoff(
    *,
    per_day: float = 20.0,
    xhs_share: float = 0.7,
    old_tier_interval_hours: int = 168,
    trajectories: list[dict] | None = None,
    settings: Settings | None = None,
) -> dict:
    """仅限离线模拟：估算 8–30 日老帖刷新间隔放宽（如 72h → 168h）的理论成本上限与评论档位跃迁漏报/延迟。

    **严禁直接修改线上 `Settings.refresh.tiers` 默认调度**：
    * 投流中、置顶变化、疑似受限、人工排队刷新、无可靠时间、观察窗内新帖必须排除在退避范围之外；
    * 在未确定可接受预警漏报上限前，生产维持现行 `8h / 24h / 72h` 分层基线。
    """
    import copy as _copy

    base = _copy.deepcopy(settings or Settings())
    base.detail_within_days = 0
    base.visibility_check = False

    cand = _copy.deepcopy(base)
    tiers = list(cand.refresh.tiers)
    if tiers:
        last_days, _last_hours = tiers[-1]
        tiers[-1] = (last_days, int(old_tier_interval_hours))
        cand.refresh.tiers = tuple(tiers)

    base_xhs, base_dy = _split_by_platform(per_day, xhs_share, base)
    cand_xhs, cand_dy = _split_by_platform(per_day, xhs_share, cand)
    base_tik, base_sdx = _month(base_xhs, base_dy)
    cand_tik, cand_sdx = _month(cand_xhs, cand_dy)
    saving_pct = (1.0 - cand_tik / base_tik) * 100.0 if base_tik > 0 else 0.0

    hot_line = base.thresholds.tier_hot
    eval_line = base.thresholds.tier_evaluating
    sample_trajectories = trajectories if trajectories is not None else [
        {"id": "synthetic_step_40_50_60", "age_days": 12, "points": [(0, 40), (72, 50), (144, 60)]},
        {"id": "synthetic_midpoint_spike", "age_days": 15, "points": [(0, 40), (72, 52), (168, 45)]},
        {"id": "synthetic_excluded_boost", "age_days": 14, "boosted": True, "points": [(0, 40), (72, 55)]},
    ]
    excluded = 0
    delayed_hot = 0
    missed_midpoint_hot = 0
    for item in sample_trajectories:
        if (
            item.get("boosted")
            or item.get("pin_changed")
            or item.get("suspect")
            or item.get("manual_queued")
            or item.get("unreliable_time")
            or float(item.get("age_days", 0)) < 8.0
        ):
            excluded += 1
            continue
        pts = sorted(item.get("points") or [], key=lambda p: p[0])
        seen_72 = [c for t, c in pts if t % 72 == 0]
        hit_72_t = next((t for t, c in pts if t % 72 == 0 and c >= hot_line), None)
        hit_cand_t = next(
            (t for t, c in pts if (t % int(old_tier_interval_hours) == 0) and c >= hot_line),
            None,
        )
        if any(c >= hot_line for c in seen_72) and not any(
            c >= hot_line for t, c in pts if t % int(old_tier_interval_hours) == 0
        ):
            if pts and pts[-1][1] >= hot_line:
                delayed_hot += 1
            else:
                missed_midpoint_hot += 1
        elif hit_72_t is not None and (hit_cand_t is None or hit_cand_t > hit_72_t):
            delayed_hot += 1

    return {
        "offline_only": True,
        "live_tiers_unchanged": tuple(Settings().refresh.tiers),
        "eval_threshold": eval_line,
        "hot_threshold": hot_line,
        "baseline_tikhub_month_cny": round(base_tik, 2),
        "candidate_tikhub_month_cny": round(cand_tik, 2),
        "baseline_socialdatax_month_cny": round(base_sdx, 2),
        "candidate_socialdatax_month_cny": round(cand_sdx, 2),
        "theoretical_max_saving_cny": round(base_tik - cand_tik, 2),
        "theoretical_max_saving_pct": round(saving_pct, 2),
        "trajectory_total": len(sample_trajectories),
        "excluded_from_backoff": excluded,
        "delayed_hot_alerts": delayed_hot,
        "missed_midpoint_hot_alerts": missed_midpoint_hot,
    }


def simulate_cross_table_fairness(
    table_queues: dict[str, list[dict]],
    *,
    max_records_per_run: int,
    min_share_per_table: int = 1,
) -> dict:
    """仅限离线模拟：比较按表遍历顺序截断与「跨表最久逾期优先 + 各表最小保底份额」调度，不受表顺序反转影响。"""
    labels = list(table_queues.keys())
    seq_forward: list[tuple[str, str]] = []
    for lbl in labels:
        for row in sorted(table_queues[lbl], key=lambda r: float(r["overdue_hours"]), reverse=True):
            if len(seq_forward) < max_records_per_run:
                seq_forward.append((lbl, str(row["id"])))
    seq_reverse: list[tuple[str, str]] = []
    for lbl in reversed(labels):
        for row in sorted(table_queues[lbl], key=lambda r: float(r["overdue_hours"]), reverse=True):
            if len(seq_reverse) < max_records_per_run:
                seq_reverse.append((lbl, str(row["id"])))

    ranked_tables = sorted(
        ((lbl, sorted(rows, key=lambda r: (float(r["overdue_hours"]), str(r["id"])), reverse=True))
         for lbl, rows in table_queues.items() if rows),
        key=lambda item: (-float(item[1][0]["overdue_hours"]), item[0]),
    )
    picked: list[tuple[str, str, float]] = []
    used_ids: set[tuple[str, str]] = set()
    if min_share_per_table > 0:
        for round_idx in range(min_share_per_table):
            for lbl, rows in ranked_tables:
                if len(picked) >= max_records_per_run:
                    break
                if round_idx < len(rows):
                    r = rows[round_idx]
                    key = (lbl, str(r["id"]))
                    used_ids.add(key)
                    picked.append((lbl, str(r["id"]), float(r["overdue_hours"])))
    if len(picked) < max_records_per_run:
        pool = [
            (float(r["overdue_hours"]), lbl, str(r["id"]))
            for lbl, rows in ranked_tables
            for r in rows
            if (lbl, str(r["id"])) not in used_ids
        ]
        pool.sort(key=lambda x: (-x[0], x[1], x[2]))
        for ov_h, lbl, rid in pool[: max_records_per_run - len(picked)]:
            picked.append((lbl, rid, ov_h))

    return {
        "offline_only": True,
        "sequential_forward": seq_forward,
        "sequential_reverse": seq_reverse,
        "sequential_order_dependent": set(seq_forward) != set(seq_reverse),
        "fair_schedule": [(lbl, rid) for lbl, rid, _ in picked],
    }


if __name__ == "__main__":
    raise SystemExit(main())
