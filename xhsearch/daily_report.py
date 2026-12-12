"""巡检留痕与 16 点工作日报。

留痕单独存在注册表 base 的「巡检留痕」表，不使用容器磁盘，也不把历史塞进
面板设置的一格。扫描只记真实拿到评论页的成功结果；评论条数是本期检出并
去重的预警评论，既不是全站普查，也不是按评论发布时间计算的新增量。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, time as dt_time, timedelta, timezone
import hashlib
import json
import re
import threading
import time
from typing import Any, Callable, Optional

from . import feishu
from .config import Tags

# 失效标签现在的名字（2026-12-09 起「待确认」，以前叫「链接失效」）。日报只拿快照，
# 没有 Settings；标签名不随表配置，取默认值。
DEAD_TAG = Tags().link_dead or "已失效"

TABLE_NAME = "巡检留痕"
COL_KEY = "留痕键"
COL_PROJECT = "项目表"
COL_KIND = "事件类型"
COL_START = "开始毫秒"
COL_END = "结束毫秒"
COL_PART = "分片序号"
COL_PARTS = "分片总数"
COL_DATA = "留痕内容"
FIELDS = [{"field_name": n, "type": 1} for n in
          (COL_KEY, COL_PROJECT, COL_KIND, COL_DATA)] + [
    {"field_name": n, "type": 2, "property": {"formatter": "0"}}
    for n in (COL_START, COL_END, COL_PART, COL_PARTS)]
FIELD_NAMES = [f["field_name"] for f in FIELDS]
CHUNK_CHARS = 12_000
MAX_BATCH_EVENTS = 100
KINDS = frozenset({"scan", "status", "coverage", "run_start", "run_end", "gap"})
# 开跑没多久、还没收尾的批次算「进行中」，不算「未闭合」：日报窗口正好落在
# 一轮巡检中间时（当期实时预览、或者一轮跨过 16:00），不能报覆盖不完整。
RUN_GRACE_MS = 2 * 3_600_000
# 状态 / 启用记录要读「截止时的全部历史」。每次都整段重读，几个月后每次刷新
# 日报都要翻完几千条点击记录（还拿着读锁，其他人一起等）。所以记在内存里，
# 之后只往前多读这么一段补新的；隔一阵整段重读一次，纠正任何漏读。
HISTORY_KINDS = ("status", "coverage")
HISTORY_OVERLAP_MS = 2 * 86_400_000
HISTORY_FULL_SECONDS = 6 * 3600
# 留痕启用之后，一期里过了这么久还一个巡检批次都没留下，就不能说「覆盖完整」：
# 留痕整段写不进去时什么痕迹都不会留（缺口和批次本身也写在同一张表里），
# 报出来的就是一张「0 篇、0 条」的完整日报。
QUIET_RUNS_MS = 12 * 3_600_000
# 定期清理（Journal.prune）：扫描、批次、缺口留这么多天。面板只看得到最近 90 天的
# 日报，但评论处置底稿（tools/export_comment_handling.py 的发现时间、处置时间）也从
# 这里出，要留得更久。写满会自动换表，档位限的是同时开着几张：每天约 300 行时，单表
# 2,000 行那一档留 200 天约 30 张，所以最多留 200 天；确认是 2 万行以上那一档（200 天
# 3–4 张，400 天 6–7 张）再改成 400 天（I-45）。超期的处理状态折叠成每篇最后一条，不删。
RETENTION_DAYS = 200
# 超期的状态批次攒到这么多个才折叠一次（折叠后通常只剩几个）。
COMPACT_MIN_BATCHES = 20
# 飞书多维表格单表行数上限按版本不同（帮助中心「多维表格行数扩容」）：基础版 / 商业
# 标准版默认 2,000 行（管理员可免费领到 2 万行），商业旗舰版和企业版 5 万行，买扩容包
# 最多 200 万行。满了新增记录报这个码（RecordExceedLimit），Journal 就开下一张表。
TABLE_FULL_CODE = 1254103
# 留痕表单记多久重新列一次：别的进程换了新表、删了旧表，常驻的面板要跟上。
TABLES_TTL_SECONDS = 600
# 每张表管的时间段前后放这么多余量（换表那一刻前后写进去的、晚一点才写的）。
TABLE_SPAN_SLACK_MS = 2 * 86_400_000
STATES = ("pending", "processing", "resolved")
SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _ms(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    # 飞书数字列可能返回 1.0；NaN、无穷及小数均不是有效的毫秒/分片序号。
    if value < 0 or value != value or value == float("inf") or value != int(value):
        return None
    return int(value)


def event_key(event: dict) -> str:
    """相同事实的稳定身份；分片重试、重复返回都不应重复计数。"""
    return hashlib.sha256(_json(event).encode("utf-8")).hexdigest()


def window_for_date(day: date | str) -> tuple[int, int]:
    """day 是日报结束日；北京时间前一天 16:00 至当天 16:00。"""
    if isinstance(day, str):
        day = date.fromisoformat(day)
    end = datetime.combine(day, dt_time(16), SHANGHAI)
    return int((end - timedelta(days=1)).timestamp() * 1000), int(end.timestamp() * 1000)


def last_close_ms(now_ms: int) -> int:
    """此刻之前最近的一次日报结算时刻（北京时间 16:00，含正好等于的那一刻），毫秒。"""
    moment = datetime.fromtimestamp(now_ms / 1000, SHANGHAI)
    _, end = window_for_date(moment.date() - timedelta(days=int(moment.hour < 16)))
    return end


# 趋势图：画最近几期；判「新出现负面」时往前看几天。
TREND_PERIODS = 14
TREND_LOOKBACK_DAYS = 7
DAY_MS = 86_400_000


def trend(events: list[dict], table_ids: list[str], now_ms: int, *,
          periods: int = TREND_PERIODS, lookback_days: int = TREND_LOOKBACK_DAYS) -> list[dict]:
    """最近 `periods` 期（最后一期是进行中的这一期），每期两个数。**纯函数。**

    * found   新出现负面的帖子：这一期有扫描看到负面评论，而此前 `lookback_days` 天里
              没看到过（第一次看到也算）。同一篇负面一直挂着，只在冒出来的那一期算一次——
              不然一篇老负面每查一次都算一遍，图上全是它。
    * handled 标为已处理的帖子：这一期里运营在面板上点了「已处理」（面板自己补的不算）。

    某个项目在那一期开始时还没启用留痕，它那一期的数是未知，不当成 0：这种项目不计入，
    `partial` 标出来；一个有留痕的项目都没有时两个数都是 None。
    留痕有缺口（分片缺失/损坏，或面板补写的「丢了处理状态记录」）的那几期照样给数，但标
    `gaps`——数可能不准，不能当成完整的。扫描分片坏了连它之后 `lookback_days` 天的各期
    一起标：那几期判「此前没看到过」要用到它，少了它老负面会被当成新出现。
    `events` 要含这段时间（连同往前 `lookback_days` 天）的扫描、缺口和全部状态、留痕起点事件。
    """
    end = last_close_ms(now_ms) + DAY_MS
    windows = [(end - (i + 1) * DAY_MS, end - i * DAY_MS) for i in range(periods - 1, -1, -1)]
    lookback = lookback_days * DAY_MS
    wanted = set(table_ids)
    unique = {event_key(e): e for e in events if isinstance(e, dict)
              and e.get("table_id") in wanted and _ms(e.get("at")) is not None
              and e["at"] < now_ms}
    per_table: dict[str, dict] = {t: {"started": None, "negative": defaultdict(list),
                                      "handled": [], "gaps": []} for t in wanted}
    aliases: dict[tuple[str, str], str] = {}
    for event in unique.values():
        if event.get("type") == "scan" and event.get("post_alias") and event.get("post_key"):
            aliases[(event["table_id"], str(event["post_alias"]))] = str(event["post_key"])
    for event in unique.values():
        table = per_table[event["table_id"]]
        kind = event.get("type")
        if kind == "coverage":
            table["started"] = (event["at"] if table["started"] is None
                                else min(table["started"], event["at"]))
        elif kind == "scan":
            if any(isinstance(hit, dict) for hit in event.get("hits") or []):
                post = str(event.get("post_key") or f"row:{event.get('record_id', '')}")
                post = aliases.get((event["table_id"], post), post)
                table["negative"][post].append(event["at"])
        elif kind == "status" and event.get("state") == "resolved" and not event.get("auto"):
            post = str(event.get("post_key") or f"row:{event.get('record_id', '')}")
            table["handled"].append((event["at"], aliases.get((event["table_id"], post), post)))
        elif kind == "gap":
            last = _ms(event.get("end"))
            if last is None:
                # 没记到哪为止：状态分片坏了按「到现在」算（宁可多标），其余按那一刻。
                last = now_ms if event.get("history") else event["at"]
            # 坏的是扫描分片（有分片键、不是状态历史）才牵连之后往前看的那几天。
            reach = lookback if event.get("chunk") and not event.get("history") else 0
            table["gaps"].append((event["at"], max(last, event["at"]) + reach))
    out = []
    for start, stop in windows:
        found = handled = 0
        covered = 0
        gaps = False
        for table in per_table.values():
            if table["started"] is None or table["started"] > start:
                continue
            covered += 1
            gaps = gaps or any(first < stop and last >= start for first, last in table["gaps"])
            for times in table["negative"].values():
                if (any(start <= t < stop for t in times)
                        and not any(start - lookback <= t < start for t in times)):
                    found += 1
            handled += len({post for at, post in table["handled"] if start <= at < stop})
        out.append({"start_ms": start, "end_ms": stop, "complete": now_ms >= stop,
                    "found": found if covered else None,
                    "handled": handled if covered else None,
                    "partial": 0 < covered < len(per_table), "gaps": gaps})
    return out


def gap_events(table_id: str, first_ms: int, last_ms: int, reason: str) -> list[dict]:
    """一段留痕缺口按日报窗口切开写：每一期只往前后各多读一天的 gap，
    跨了好几天的缺口只写一条，中间那几期就读不到它。"""
    events, at = [], first_ms
    while at <= last_ms:
        moment = datetime.fromtimestamp(at / 1000, SHANGHAI)
        _, end = window_for_date(moment.date() + timedelta(days=int(moment.hour >= 16)))
        events.append({"type": "gap", "at": at, "end": min(last_ms, end - 1),
                       "table_id": table_id, "reason": reason})
        at = end
    return events


class Journal:
    """专用飞书追加表。读操作从不建表；缺片/坏 JSON 显式返回 gap 元数据。

    一批同项目同类型事件用 JSON 装箱，再分成有序文本片。内容长也不截断；
    只有所有分片齐全才采纳该批次。每批 client_token 与事件内容绑定。
    """

    def __init__(self, workspace, bitable_factory: Callable, app_token: str, *,
                 log: Callable[[str], None] = print,
                 wall: Callable[[], float] = time.time, allow_create: bool = True):
        self.workspace = workspace
        self._bitable = bitable_factory
        self.app_token = app_token
        self.log, self._wall = log, wall
        self.allow_create = allow_create
        # 所有留痕表 [(开用时刻毫秒, table_id)]，最后一张是正在写的（见 _tables）。
        self._tables_cache: list[tuple[int, str]] = []
        self._tables_at = 0.0
        self._lock = threading.RLock()
        # (kind, table_id) -> {"events": {身份: 事件}, "through": 毫秒, "full_at": 秒}
        self._history: dict[tuple[str, str], dict] = {}
        # 自己写进去的历史事件：(kind, table_id) -> {身份: (写入时刻秒, 事件)}。
        # **不管缓存建没建都记**：整段读（包括面板起来后的第一次）正赶上补写时，
        # 飞书那边读回来的可能还没有它，靠这里补回去。留 HISTORY_FULL_SECONDS，
        # 之后的整段重读一定已经读得到。
        self._written: dict[tuple[str, str], dict[str, tuple[float, dict]]] = {}

    # ---------- 表：满了自动开下一张 ----------
    #
    # 飞书单表行数有上限（见 TABLE_FULL_CODE 那段说明），满了新增记录报 1254103。
    # 谁写的时候撞上（cron 或面板都行），就在同一个 base 里新开一张「巡检留痕
    # 2026-11-10」接着写，不用管理员去点扩容。读的时候按每张表管的时间段挑着读、
    # 合在一起；旧表里的东西都过期清掉了，整张表删掉（见 prune）。

    def _tables(self, refresh: bool = False) -> list[tuple[int, str]]:
        """所有留痕表 [(开用时刻毫秒, table_id)]，按开用时刻排，最后一张是正在写的。

        面板一开几个月：别的进程开了新表、删了旧表它要知道，所以隔 TABLES_TTL_SECONDS
        重新列一次。两个进程同时撞满、各开了一张的，两张都算（读的时候都读）。"""
        with self._lock:
            now = self._wall()
            if refresh or not self._tables_cache or now - self._tables_at > TABLES_TTL_SECONDS:
                found = []
                for t in self.workspace.list_tables(self.app_token):
                    begun = _table_start(str(t.get("name") or ""))
                    if begun is not None and t.get("table_id"):
                        found.append((begun, str(t["table_id"])))
                self._tables_cache, self._tables_at = sorted(found), now
            return list(self._tables_cache)

    def _find(self, refresh: bool = False) -> str:
        """正在写的那张（没有就是空串）。"""
        tables = self._tables(refresh)
        return tables[-1][1] if tables else ""

    def _ensure(self) -> str:
        found = self._find()
        if found:
            return found
        if not self.allow_create:
            raise ValueError("巡检留痕尚未初始化，请等待首次巡检建立留痕表")
        found = self.workspace.create_table(self.app_token, TABLE_NAME, FIELDS)
        if not found:
            raise ValueError("创建「巡检留痕」失败：飞书未返回 table_id")
        self._tables(refresh=True)
        self.log("🧾 已建立「巡检留痕」表，历史数据从启用时开始积累")
        return found

    def _next_table(self, full: str) -> str:
        """`full` 那张写满了：别人已经开了更新的就用它，否则开一张。

        第一张表只有 cron 建（allow_create）；之后的换表谁撞上谁开，面板也开——
        不然队列空着的那几个小时里，运营点的「已处理」都要等着。"""
        with self._lock:
            tables = self._tables(refresh=True)
            if tables and tables[-1][1] != full:
                return tables[-1][1]
            latest = tables[-1][0] if tables else -1
            day = datetime.fromtimestamp(self._wall(), SHANGHAI).date().isoformat()
            names = [f"{TABLE_NAME} {day}"] + [f"{TABLE_NAME} {day} {n}" for n in range(2, 100)]
            # 名字得排在现在这张后面，不然「最后一张」还是写满的那张（排在后面的也就没人占）。
            name = next((n for n in names if _table_start(n) > latest), "")
            if not name:
                raise ValueError("「巡检留痕」写满了，但今天已经开不出排在后面的新表")
            try:
                created = self.workspace.create_table(self.app_token, name, FIELDS)
            except feishu.FeishuError:
                # 另一个进程刚好抢先开了（或者建表请求超时重发、其实建成了）：用那张。
                fresh = self._find(refresh=True)
                if fresh and fresh != full:
                    return fresh
                raise
            if not created:
                raise ValueError(f"新开「{name}」失败：飞书未返回 table_id")
            self._tables(refresh=True)
            self.log(f"🧾 「巡检留痕」那张表写满了（飞书单表行数上限），已新开「{name}」接着写")
            return created

    def append(self, events: list[dict]) -> None:
        if not events:
            return
        self._write(_plan(events))

    def _write(self, planned: list[dict]) -> None:
        """把 _plan 排好的一批批写进正在写的那张（不持锁）；写满了换下一张再写。"""
        if not planned:
            return
        # 锁只护「找/建表」和内存缓存，**不护飞书请求**：面板点「已处理」要写留痕，
        # 日报那边正在翻好几页留痕时，这一下不能排在它后面干等。
        with self._lock:
            table_id = self._ensure()
        for item in planned:
            project, kind, batch, key = item["project"], item["kind"], item["batch"], item["key"]
            records = item["records"]
            try:
                created = self._create(table_id, records, key)
            except feishu.FeishuError as exc:
                if exc.code == TABLE_FULL_CODE:
                    table_id = self._next_table(table_id)
                else:
                    # 手里的表单过期了（那张被清理删掉了、别人换了新表）：换到现在那张重写一次。
                    latest = self._find(refresh=True)
                    if not latest or latest == table_id:
                        raise
                    table_id = latest
                created = self._create(table_id, records, key)
            if len(created) != len(records) or not all(created):
                raise ValueError("巡检留痕未完整写入，日报不能视为完整")
            # 自己写进去的历史事件直接记进内存：面板补写的状态可能带着
            # 好几天前的时刻，增量读往前那一段不一定够得着。
            if kind in HISTORY_KINDS:
                written_at = self._wall()
                with self._lock:
                    for scope in (project, ""):
                        mine = self._written.setdefault((kind, scope), {})
                        cached = self._history.get((kind, scope))
                        for e in batch:
                            mine[_history_id(e)] = (written_at, e)
                            if cached is not None:
                                cached["events"][_history_id(e)] = e

    def _create(self, table_id: str, records: list[dict], key: str) -> list[str]:
        # 幂等键带上表：同一批换到新表重写，不能被飞书当成旧表那次的重发。
        return self._bitable(self.app_token, table_id).batch_create(
            records, client_token=feishu.idempotency_key(
                f"journal:{self.app_token}:{table_id}:{key}"))

    def prune(self, now_ms: int, *, retention_days: int = RETENTION_DAYS) -> dict:
        """定期清理，不让留痕越攒越多（每张表都有行数上限，满了就要开新表）。

        - 扫描、批次、缺口：超过 retention_days 天的整批删掉。面板只看得到最近
          90 天的日报，但评论处置底稿也从这里读，所以留 200 天（见 RETENTION_DAYS）。
        - 处理状态：是累积的，不能直接删——把超期的那些折叠成「每篇帖子（没有帖子键
          的按行）最后一条」，原时刻原样保留，先写折叠后的、再删旧的（中途断了
          只会多几条重复的，读的时候按事实去重）。旧状态批次不到 COMPACT_MIN_BATCHES
          个就不折叠，省得每次都重写一遍。缺片、内容对不上的批次不动。
        - 启用记录（coverage）一条都不删：日报靠它知道从什么时候开始有记录。
        - 写满换下来的旧表，扫描、批次都过期删光了：剩下的状态和启用记录搬到正在写
          的那张，删掉整张旧表（见 _drop_empty_tables；还没到能删的旧表不读）。
        """
        tables = self._tables(refresh=True)
        if not tables:
            return {"deleted": 0, "folded": 0, "dropped_tables": 0}
        cutoff = now_ms - retention_days * 86_400_000
        groups: dict[str, dict] = {}
        _collect(groups, self._search(
            lambda ts: [tid for _begun, tid in ts],
            {"conjunction": "and", "conditions": [
                {"field_name": COL_END, "operator": "isLess", "value": [str(cutoff)]}]}),
            before=cutoff)
        doomed: dict[str, list[str]] = defaultdict(list)
        for g in groups.values():
            if g["kind"] in ("scan", "run_start", "run_end", "gap"):
                for tid, rid in g["ids"]:
                    doomed[tid].append(rid)
        folded = 0
        old_status = {key: g for key, g in groups.items() if g["kind"] == "status"}
        parsed = {key: events for key, g in old_status.items()
                  if (events := _parse_group(key, g)) is not None}
        if len(parsed) >= COMPACT_MIN_BATCHES:
            latest: dict[tuple, dict] = {}
            for events in parsed.values():
                for e in events:
                    if e.get("type") != "status" or _ms(e.get("at")) is None:
                        continue
                    who = ((str(e.get("table_id")), "post", str(e["post_key"])) if e.get("post_key")
                           else (str(e.get("table_id")), "row", str(e.get("record_id") or "")))
                    if who not in latest or (e["at"], event_key(e)) > (
                            latest[who]["at"], event_key(latest[who])):
                        latest[who] = e
            planned = _plan(list(latest.values()))
            keep = {item["key"] for item in planned}
            fresh = [item for item in planned if item["key"] not in parsed]
            self._write(fresh)
            for key in parsed:
                if key not in keep:
                    for tid, rid in old_status[key]["ids"]:
                        doomed[tid].append(rid)
            # 实际少掉的状态条数（被同一篇后来的状态盖掉的那些）
            folded = (sum(len(events) for key, events in parsed.items() if key not in keep)
                      - sum(len(item["batch"]) for item in fresh))
        for tid, ids in doomed.items():
            self._bitable(self.app_token, tid).batch_delete(ids)
        dropped = self._drop_empty_tables(self._tables(refresh=True), cutoff)
        return {"deleted": sum(len(ids) for ids in doomed.values()), "folded": folded,
                "dropped_tables": dropped}

    def _drop_empty_tables(self, tables: list[tuple[int, str]], cutoff: int) -> int:
        """写满换下来的旧表只剩处理状态和启用记录了（扫描、批次都过期删光了）：
        这些原样搬到正在写的那张，删掉整张旧表。

        这张表管的时间段（到接班那张开用为止，再加 TABLE_SPAN_SLACK_MS 余量）还没
        整段落到清理线 `cutoff` 之前的，整张都不读：里面可能还有没过期的扫描、批次，
        删不掉，每次 sweep 都翻一整张是白读。接班那张刚开、别的进程手里的表单还没
        刷新、正往旧表里写的，也在这一条里。有一批读不全、内容对不上的，整张表留着不动。"""
        dropped = 0
        for i, (_begun, tid) in enumerate(tables[:-1]):
            if tables[i + 1][0] + TABLE_SPAN_SLACK_MS >= cutoff:
                continue
            groups: dict[str, dict] = {}
            _collect(groups, [(tid, row) for row in
                              self._bitable(self.app_token, tid).search(FIELD_NAMES)])
            if any(g["kind"] not in HISTORY_KINDS for g in groups.values()):
                continue
            moving = {key: _parse_group(key, g) for key, g in groups.items()}
            if any(events is None or not all(e.get("type") == groups[key]["kind"]
                                             for e in events)
                   for key, events in moving.items()):
                continue
            self._write(_plan([e for events in moving.values() for e in events]))
            try:
                self.workspace.delete_table(self.app_token, tid)
            except feishu.FeishuError:
                # 删表请求超时重发、其实第一次已经删掉了：表单里没它了就算删成。
                if tid in {t for _begun, t in self._tables(refresh=True)}:
                    raise
            dropped += 1
        if dropped:
            self._tables(refresh=True)
            self.log(f"🧹 「巡检留痕」写满换下来的旧表清空了 {dropped} 张，已删除"
                     "（剩下的处理状态和启用记录已搬到在用的那张）")
        return dropped

    def _search(self, pick: Callable[[list[tuple[int, str]]], list[str]],
                filter_spec: Optional[dict]) -> list[tuple[str, dict]]:
        """在 pick 从表单里挑出的几张表里搜，返回 [(table_id, 行)]。手里的表单过期了
        （有张旧表刚被清理删掉）搜不动，就重新列一次表、再搜一遍。"""
        tables = self._tables()
        for attempt in range(2):
            try:
                return [(tid, row) for tid in pick(tables)
                        for row in self._bitable(self.app_token, tid).search(
                            FIELD_NAMES, filter_spec=filter_spec)]
            except feishu.FeishuError:
                fresh = self._tables(refresh=True)
                if attempt or fresh == tables:
                    raise
                tables = fresh
        raise AssertionError("unreachable")

    def _read_kind(self, kind: str, start_ms: Optional[int], end_ms: int,
                   table_id: str = "", whole: Optional[dict] = None) -> list[dict]:
        """`whole` 给了就把这次完整读回来的分片记进去：键 → 这一批的**全部**事件
        （不按时间截）。历史缓存靠它清掉旧缺口、补回整批。"""
        tables = self._tables()
        if not tables:
            return []
        conditions = [
            {"field_name": COL_KIND, "operator": "is", "value": [kind]},
            {"field_name": COL_START, "operator": "isLess", "value": [str(end_ms)]},
        ]
        if start_ms is not None:
            conditions.append({"field_name": COL_END, "operator": "isGreaterEqual",
                               "value": [str(start_ms)]})
        if table_id:
            conditions.append({"field_name": COL_PROJECT, "operator": "is", "value": [table_id]})
        rows = self._search(lambda ts: _tables_for(ts, kind, start_ms, end_ms),
                            {"conjunction": "and", "conditions": conditions})
        chunks: dict[str, dict] = {}
        for _tid, record in rows:
            cells = record.get("fields") or {}
            key = feishu.read_text(cells.get(COL_KEY))
            project = feishu.read_text(cells.get(COL_PROJECT))
            first = _ms(cells.get(COL_START))
            last = _ms(cells.get(COL_END))
            # 测试替身/手改表也再核一次过滤条件，不能把邻窗算进来。
            if (feishu.read_text(cells.get(COL_KIND)) != kind
                    or (table_id and project != table_id)
                    or first is None or last is None or first >= end_ms
                    or (start_ms is not None and last < start_ms)):
                continue
            group = chunks.setdefault(key, {"project": project, "at": first, "last": last,
                                            "parts": {}, "count": cells.get(COL_PARTS),
                                            "bad": False})
            group["last"] = max(group["last"], last)
            index = _ms(cells.get(COL_PART))
            text = feishu.read_text(cells.get(COL_DATA))
            if (not key or index is None or group["count"] != cells.get(COL_PARTS)
                    or (index in group["parts"] and group["parts"][index] != text)):
                group["bad"] = True
            else:
                group["parts"][index] = text
        events: list[dict] = []
        for key, group in chunks.items():
            count = _ms(group["count"])
            try:
                if (group["bad"] or not count or set(group["parts"]) != set(range(count))):
                    raise ValueError("缺少分片")
                payload = "".join(group["parts"][i] for i in range(count))
                if hashlib.sha256(payload.encode("utf-8")).hexdigest() != key:
                    raise ValueError("内容校验失败")
                parsed = json.loads(payload)
                if not isinstance(parsed, list) or not all(isinstance(e, dict) for e in parsed):
                    raise ValueError("JSON 不是事件列表")
                if not all(e.get("type") == kind and e.get("table_id") == group["project"]
                           and _ms(e.get("at")) is not None for e in parsed):
                    raise ValueError("事件与分片索引不一致")
                events.extend(e for e in parsed if e["at"] < end_ms
                              and (start_ms is None or e["at"] >= start_ms))
                if whole is not None:
                    whole[key] = parsed
            except (ValueError, TypeError):
                # kind：读不出来的是哪一种（日报的熔断那一句要知道缺的是不是巡检批次）。
                gap = {"type": "gap", "at": max(start_ms or 0, group["at"]),
                       "end": max(start_ms or 0, group["at"], group["last"]),
                       "table_id": group["project"], "chunk": key, "kind": kind,
                       "reason": "留痕分片缺失或内容损坏，统计可能不全"}
                if kind in HISTORY_KINDS:
                    # 状态是累积的：坏掉的那批之后的每一期都受影响，不只它自己那一期。
                    gap["history"] = True
                events.append(gap)
        return events

    def start(self, table_id: str, at_ms: int) -> None:
        """项目首次启用留痕的真实时刻，不能补写成过去的日报起点。"""
        with self._lock:
            existing = self._read_kind("coverage", None, at_ms + 1, table_id)
            if not any(e.get("type") == "coverage" for e in existing):
                self.append([{"type": "coverage", "at": at_ms, "table_id": table_id}])

    def read_window(self, start_ms: int, end_ms: int, table_id: str = "") -> list[dict]:
        """扫描按窗口读（外加判转交验收要用的更早几期，见下），状态读到截止时的全部历史；
        调用方只应公开 aggregate 结果。

        run 留痕前后各多读一天：往前，识别跨窗口未完成的批次；往后，一轮在截止
        前开跑、截止后收尾的，要看得到它的 run_end（aggregate 只拿截止前的事实
        统计，收尾事件只用来判「闭合了没有」）。批次不是扫描成功数。
        """
        if end_ms <= start_ms:
            raise ValueError("日报结束时间必须晚于开始时间")
        events = self._read_kind("scan", start_ms, end_ms, table_id)
        for kind in HISTORY_KINDS:
            events.extend(self._read_history(kind, end_ms, table_id))
        # 转交的验收结清没有，aggregate 要看验收那一期的扫描：用得上的那几期也读回来，
        # 只要扫描（那几期自己的缺口不算到本期头上）。
        for begun in _acceptance_periods(events, start_ms):
            events.extend(e for e in self._read_kind(
                "scan", begun, min(begun + DAY_MS, start_ms), table_id) if e["type"] == "scan")
        for kind in ("run_start", "run_end", "gap"):
            events.extend(self._read_kind(kind, start_ms - 86_400_000,
                                          end_ms + 86_400_000, table_id))
        return events

    def read_scans(self, start_ms: int, end_ms: int) -> list[dict]:
        """一段时间里的扫描事件（所有项目），连同这段时间的留痕缺口：读不全的扫描分片
        （_read_kind 报成 gap）和面板补写的缺口记录。趋势图一次读三周，由调用方缓存。"""
        if end_ms <= start_ms:
            raise ValueError("结束时间必须晚于开始时间")
        events = self._read_kind("scan", start_ms, end_ms, "")
        events.extend(self._read_kind("gap", start_ms - 86_400_000, end_ms + 86_400_000, ""))
        return events

    def read_history(self, end_ms: int) -> list[dict]:
        """到 end_ms 为止的全部处理状态和留痕起点（内存里攒着，只补读最近一段）。"""
        events: list[dict] = []
        for kind in HISTORY_KINDS:
            events.extend(self._read_history(kind, end_ms, ""))
        return events

    def _read_history(self, kind: str, end_ms: int, table_id: str) -> list[dict]:
        """截止时的全部历史，读过的记在内存里，之后只补最近那一段。"""
        now = self._wall()
        through = int(now * 1000) + 86_400_000      # 时钟偏一点的未来事件也收进来
        with self._lock:
            known_cache = self._history.get((kind, table_id))
            full = known_cache is None or now - known_cache["full_at"] > HISTORY_FULL_SECONDS
            since = None if full else known_cache["through"] - HISTORY_OVERLAP_MS
        whole: dict[str, list[dict]] = {}
        fresh = self._read_kind(kind, since, through, table_id, whole)    # 不持锁
        with self._lock:
            return self._merge_history(kind, table_id, full, now, through, fresh, whole, end_ms)

    def _merge_history(self, kind: str, table_id: str, full: bool, now: float,
                       through: int, fresh: list[dict], whole: dict, end_ms: int) -> list[dict]:
        """把一次读回来的并进缓存（调用方持锁）。"""
        cached = self._history.get((kind, table_id))
        if full or cached is None:
            cached = {"events": {}, "full_at": now, "through": through}
            # 整段读期间（或之前不久）自己写进去的：飞书那边读回来的可能还没有，补上。
            mine = self._written.get((kind, table_id), {})
            for identity, (written_at, event) in list(mine.items()):
                cached["events"][identity] = event
                if written_at < now - HISTORY_FULL_SECONDS:
                    del mine[identity]
            self._history[(kind, table_id)] = cached
        for event in fresh:
            identity = _history_id(event)
            known = cached["events"].get(identity)
            # 还没读全的那批：增量读报的缺口时刻被截到了截止线，留最早那个，
            # 不然更早那几期会悄悄变成「覆盖完整」。
            if (known is not None and event.get("type") == "gap"
                    and known["at"] <= event["at"]):
                continue
            cached["events"][identity] = event
        # 完整读回来的分片整批进缓存：增量读按时间截掉的那部分旧事件也要（一批
        # 可能跨在截止线上，比如上次没读全、记成缺口的那批，旧事件从没进过缓存）。
        # 它之前的缺口作废，不然日报要一直标「不完整」到下一次整段重读。
        for key, batch in whole.items():
            cached["events"].pop("gap:" + key, None)
            cached["events"].update((_history_id(e), e) for e in batch)
        cached["through"] = max(cached["through"], through)
        return [e for e in cached["events"].values() if e["at"] < end_ms]


def _table_start(name: str) -> Optional[int]:
    """留痕表名 → 开用时刻（毫秒，北京时间当天零点）。最早那张就叫「巡检留痕」，记 0；
    之后写满一张开一张，叫「巡检留痕 2026-11-10」，同一天再开一张后面带序号，
    按序号往后排。不是留痕表返回 None。"""
    if name == TABLE_NAME:
        return 0
    m = re.fullmatch(re.escape(TABLE_NAME) + r" (\d{4}-\d{2}-\d{2})(?: (\d{1,2}))?", name)
    if not m:
        return None
    try:
        day = date.fromisoformat(m.group(1))
    except ValueError:
        return None
    return int(datetime.combine(day, dt_time(0), SHANGHAI).timestamp() * 1000) + int(m.group(2) or 0)


def _tables_for(tables: list[tuple[int, str]], kind: str, start_ms: Optional[int],
                end_ms: int) -> list[str]:
    """读一种留痕要翻哪几张表。扫描、批次是 cron 当场写的，只会落在那一刻正在写的
    那张：按每张表管的时间段（前后各放 TABLE_SPAN_SLACK_MS 余量）挑。读全部历史、
    或者是缺口（面板补写的缺口带着好几天前的时刻，落在新表里）就每张都翻。"""
    if start_ms is None or kind == "gap":
        return [tid for _begun, tid in tables]
    picked = []
    for i, (begun, tid) in enumerate(tables):
        until = tables[i + 1][0] + TABLE_SPAN_SLACK_MS if i + 1 < len(tables) else None
        if begun - TABLE_SPAN_SLACK_MS < end_ms and (until is None or until >= start_ms):
            picked.append(tid)
    return picked


def _collect(groups: dict, rows: list[tuple[str, dict]], *, before: Optional[int] = None) -> None:
    """把读回来的 [(table_id, 行)] 按批（分片键）归拢，记下每一行在哪张表、行号是什么。"""
    for table_id, record in rows:
        cells = record.get("fields") or {}
        last = _ms(cells.get(COL_END))
        record_id = str(record.get("record_id") or "")
        if not record_id or (before is not None and (last is None or last >= before)):
            continue
        key = feishu.read_text(cells.get(COL_KEY)) or record_id
        group = groups.setdefault(key, {"kind": feishu.read_text(cells.get(COL_KIND)),
                                        "ids": [], "parts": {}, "count": cells.get(COL_PARTS)})
        group["ids"].append((table_id, record_id))
        index = _ms(cells.get(COL_PART))
        if index is not None:
            group["parts"][index] = feishu.read_text(cells.get(COL_DATA))


def _parse_group(key: str, group: dict) -> Optional[list[dict]]:
    """一批读全了、内容对得上就返回它的事件；缺片 / 对不上返回 None（这批不能动）。"""
    count = _ms(group["count"])
    if not count or set(group["parts"]) != set(range(count)):
        return None
    payload = "".join(group["parts"][i] for i in range(count))
    if hashlib.sha256(payload.encode("utf-8")).hexdigest() != key:
        return None
    try:
        events = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(events, list) or not all(isinstance(e, dict) for e in events):
        return None
    return events


def _plan(events: list[dict]) -> list[dict]:
    """把事件按（项目, 类型）装箱、分片，排成要写的一批批。内容定了键就定了：
    同一批内容重发是同一个幂等键，清理时也靠这个键认出「已经写过了」。"""
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for event in events:
        if (not isinstance(event, dict) or event.get("type") not in KINDS
                or _ms(event.get("at")) is None or not event.get("table_id")):
            raise ValueError("留痕事件缺少 type、at 或 table_id")
        if event["type"] == "status" and event.get("state") not in STATES:
            raise ValueError("状态留痕必须是 pending / processing / resolved")
        groups[(str(event["table_id"]), event["type"])].append(dict(event))
    planned = []
    for (project, kind), grouped in sorted(groups.items()):
        # 有界装箱让重试和单格长度都稳定；同一批事件去重后按事实键排序。
        unique = {event_key(e): e for e in grouped}
        ordered = [unique[k] for k in sorted(unique)]
        for start in range(0, len(ordered), MAX_BATCH_EVENTS):
            batch = ordered[start:start + MAX_BATCH_EVENTS]
            payload = _json(batch)
            key = hashlib.sha256(payload.encode("utf-8")).hexdigest()
            parts = [payload[i:i + CHUNK_CHARS] for i in range(0, len(payload), CHUNK_CHARS)]
            first, last = min(e["at"] for e in batch), max(e["at"] for e in batch)
            planned.append({"project": project, "kind": kind, "batch": batch, "key": key,
                            "records": [{"fields": {
                                COL_KEY: key, COL_PROJECT: project, COL_KIND: kind,
                                COL_START: first, COL_END: last, COL_PART: i,
                                COL_PARTS: len(parts), COL_DATA: part,
                            }} for i, part in enumerate(parts)]})
    return planned


def _acceptance_periods(events: list[dict], start_ms: int) -> list[int]:
    """读 start_ms 起的这一期时，还要回头读扫描的那几期（各自的起点毫秒）。

    此前转交过、本期在任何新转交之前又出现验收（点了「已处理」，或被面板自动收掉）的
    帖子：那次转交之后、本期之前每点一次「已处理」（或退回、被自动收掉），它所在的那
    一期。aggregate 靠那一期的扫描判这次验收结清没有。本期还没验收就重新转交的（老问题
    帖最常见的走法）不用读：旧转交被新转交整个替换，读不读结果一样。没有要读的帖子就
    一期也不多读。帖子按 aggregate 同一层别名认（_post_aliases）：按链接键转交、展开
    之后按作品 ID 验收的是同一篇。"""
    marked: dict[tuple, set[int]] = {}       # 帖子 → 最近一次转交之后验收过的那几期
    wanted: set[int] = set()
    aliases = _post_aliases(events)
    for event in sorted((e for e in events if e.get("type") == "status"), key=lambda e: e["at"]):
        key = event.get("post_key") or event.get("record_id")
        post = (event.get("table_id"), aliases.get((event.get("table_id"), str(key)), key))
        state = event.get("state")
        if event["at"] >= start_ms:
            if state == "processing" and event.get("handoff"):
                marked.pop(post, None)
            elif state == "resolved" or (state == "pending" and event.get("auto")):
                wanted |= marked.pop(post, set())
        elif state != "processing":
            if post in marked:
                marked[post].add(last_close_ms(event["at"]))
        elif event.get("handoff"):
            marked[post] = set()
    return sorted(wanted)


def _post_aliases(events) -> dict[tuple, str]:
    """（项目表, 展开之前按链接文字算的帖子键）→ 展开后的帖子键。

    短链展开那一轮的扫描事件带这层对照（runner）；面板记处理状态时，这一行已经同时认得
    两个键的也带（Resolutions.transition / reconcile）。状态是读到截止时的全部历史，
    所以对照不随周期丢：展开那次扫描落在更早一期、没读回来，验收那条状态自己带着。
    按时刻先后取，同一个链接键以最后一次为准。"""
    carrying = sorted((e for e in events if e.get("type") in ("scan", "status")
                       and e.get("post_alias") and e.get("post_key")),
                      key=lambda e: (e["at"], event_key(e)))
    return {(e.get("table_id"), str(e["post_alias"])): str(e["post_key"]) for e in carrying}


def _history_id(event: dict) -> str:
    """内存里历史事件的身份。坏分片报的 gap 每次读的时刻可能不同，按分片认。"""
    if event.get("type") == "gap" and event.get("chunk"):
        return "gap:" + str(event["chunk"])
    return event_key(event)


def _stamp(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, SHANGHAI).strftime("%m月%d日 %H:%M")


def _state_counts(states: dict) -> str:
    """「已处理 X 篇，正在处理 Y 篇，待处理 Z 篇」。读不到的那一档写「待核实」，不写 0。"""
    return "，".join(
        (f"{label} {states[state]} 篇" if states.get(state) is not None else f"{label}待核实")
        for state, label in (("resolved", "已处理"), ("processing", "正在处理"),
                             ("pending", "待处理")))


def _day(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, SHANGHAI).strftime("%m月%d日")


def _handoff_line(handoff: dict) -> str:
    """「时段内转交评论区 N 篇，其中 M 篇已验收。」一篇都没有就是空串，不写「转交 0 篇」。

    已验收里有面板自动收起的（这一行不再挂着问题，没有人点过「已处理」）就在括号里
    单说：自动收起不一定是负面被压下去了（没勾巡查的行过了 24 小时也会收起），
    不能和人点的验收混成一个数。"""
    def auto(count) -> str:
        return f"（{count} 篇是不再挂着问题、自动收起的，没人点「已处理」）" if count else ""

    parts = []
    if handoff.get("sent"):
        parts.append(f"时段内转交评论区 {handoff['sent']} 篇，"
                     f"其中 {handoff.get('accepted') or 0} 篇已验收"
                     + auto(handoff.get("accepted_auto")))
    if handoff.get("accepted_earlier"):
        parts.append(f"此前转交评论区、时段内验收 {handoff['accepted_earlier']} 篇"
                     + auto(handoff.get("accepted_earlier_auto")))
    return "；".join(parts) + "。" if parts else ""


def _exec_handoff_line(handed: dict) -> str:
    """「时段内转交执行 N 篇（链接失效 a、风控中 b），其中 M 篇已验收……」。一篇都没有是空串。

    和转交评论区分开数（收件人、验收的判据都不一样）。自动收起的在括号里单说：链接恢复、
    摘了标签、取消巡查、换了链接，或者没勾巡查的行过了 24 小时，面板都会自己收起，没人
    看过。"""
    def auto(count) -> str:
        return f"（{count} 篇是不再挂着失效或风控、自动收起的，没人点「已处理」）" if count else ""

    parts = []
    if handed.get("sent"):
        split = "、".join(f"{label} {handed[key]}" for key, label in
                          (("sent_gone", "已失效"), ("sent_risk", "风控中")) if handed.get(key))
        parts.append(f"时段内转交执行 {handed['sent']} 篇" + (f"（{split}）" if split else "")
                     + f"，其中 {handed.get('accepted') or 0} 篇已验收"
                     + auto(handed.get("accepted_auto")))
    if handed.get("accepted_earlier"):
        parts.append(f"此前转交执行、时段内验收 {handed['accepted_earlier']} 篇"
                     + auto(handed.get("accepted_earlier_auto")))
    return "；".join(parts) + "。" if parts else ""


def _current_negative_line(snapshot: dict) -> str:
    """表里**此刻**仍有负面的帖子及处理进度——和工作台顶上那排「仍有负面的帖子 /
    待处理 / 正在处理 / 已处理」同一个口径、同一组数。

    「负面状态」每次检查都会被覆盖，所以「当前负面」的准确意思是「最近一次检查时
    第一页评论里仍有负面词」——它不是某个时段的累计。正文要把这句话说出来，再写清
    这批帖子的最近一次检查落在哪几天：老帖查得少，常常整批都在上述时段之前，不写
    出来读的人会问「从什么时候算到什么时候」。

    上一行只算上述时段里检查过的帖子。不补这一行，复制出去的汇报会写「已处理 0、
    正在处理 0」，而顶上那排写着「正在处理 1、已处理 6」——两处数字对不上。
    """
    total = snapshot.get("negative_posts")
    as_of = snapshot.get("as_of_ms")
    when = f"截至 {_stamp(as_of)}，" if as_of else ""
    if total is None:
        return "最近一次检查仍看到负面评论的帖子数量及处理进度待核实。"
    if total == 0:
        return f"{when}没有帖子在最近一次检查时看到负面评论。"
    first, last = snapshot.get("negative_checked_from_ms"), snapshot.get("negative_checked_to_ms")
    span = ""
    if first is not None and last is not None:
        a, b = _day(first), _day(last)
        span = (f"（这 {total} 篇最近一次检查都在 {a}）" if a == b
                else f"（这 {total} 篇最近一次检查在 {a}—{b}之间）")
    return (f"{when}最近一次检查仍看到负面评论的帖子共 {total} 篇{span}："
            + _state_counts(snapshot.get("post_states") or {}) + "。")


# 和 summary.FLAG_KEYS 是同一份（这个模块不 import summary，cron 也用它），两处一起改，tests 钉着。
# 第六样「爆了没置顶」按归档线拆成 no_pin（归档线以内）和 no_pin_archived（已归档）两个键。
FLAG_KEYS = ("link_dead", "risk", "hot", "super_hot", "pin_lost", "no_pin", "no_pin_archived")
# 「新出现」要合起来比的几个键：一行在两次结算之间从归档线以内走到已归档，还是同一笔老账，不算新出现。
_SAME_FLAG = {"no_pin": ("no_pin", "no_pin_archived"),
              "no_pin_archived": ("no_pin", "no_pin_archived")}


def new_flags(now_ids: Any, base_ids: Any) -> Optional[dict]:
    """此刻的名单比上一次结算记下的名单，每一样新出现几行：{键: 行数或 None}。**纯函数。**

    日报正文（_flag_lines）、每期结算（panel.PeriodCloses）和策略面板项目条都用这一个，
    所以三处的「新出现」是同一个数。新出现 = 现在挂着、那一次结算时没挂着的 record_id；
    摘掉了的不算负的。「爆了没置顶」线内和已归档两个键合起来当一份旧名单比（_SAME_FLAG）。
    那一次结算没记下名单（base_ids 不是 dict）→ None，整句写待核实；某一样此刻读不到、
    或那一次没记这一样（列缺着，或这一样上线之前记的结算）→ 那一样是 None，写待核实，
    不把整张名单都当成新出现的。"""
    fresh = new_ids(now_ids, base_ids)
    if fresh is None:
        return None
    return {key: None if ids is None else len(ids) for key, ids in fresh.items()}


def new_ids(now_ids: Any, base_ids: Any) -> Optional[dict]:
    """new_flags 的逐行版：{键: 新出现的 record_id 集合，或 None}。口径和 None 的意思同 new_flags
    （new_flags 就是数它）。策略面板清单④拿它给每一行标「上次结算后新出现」：每一样里标出来的行数和
    项目条、日报那一样的「新出现」是同一个数；一行失效、风控两样都是新挂上的只标一次，所以标了几行
    可以比「失效 + 风控」少。**纯函数。**"""
    if not isinstance(base_ids, dict):
        return None
    now_ids = now_ids if isinstance(now_ids, dict) else {}
    out: dict = {}
    for key in FLAG_KEYS:
        ids = now_ids.get(key)
        old = [base_ids.get(k) for k in _SAME_FLAG.get(key, (key,))]
        if not isinstance(ids, list) or not all(isinstance(o, list) for o in old):
            out[key] = None
            continue
        out[key] = set(ids) - {i for o in old for i in o}
    return out


def _counted(items: list[tuple[str, Optional[int]]]) -> str:
    """「链接失效 3 条、风控中 0 条」。读不到的写「待核实」，不写 0；全读不到合成一句。"""
    if all(n is None for _, n in items):
        return "、".join(label for label, _ in items) + "的条数待核实"
    return "、".join(f"{label} {n} 条" if n is not None else f"{label}待核实"
                    for label, n in items)


def _ids(record: Any) -> Optional[dict]:
    ids = record.get("ids") if isinstance(record, dict) else None
    return ids if isinstance(ids, dict) else None


def _flag_lines(snapshot: dict, live: bool, close_flags: Optional[dict]) -> tuple[list[str], dict]:
    """链接失效、风控中、爆贴、大爆、置顶掉了、爆了没置顶各几条，其中几条是上一期结算后新出现的。

    当期预览：数取此刻的表（snapshot_report 的 flags），新出现 = 此刻的名单减去本期开始
    那次结算（= 上一期结算）记下的名单。已结算的期：数和新出现都取本期截止那次结算
    记下的（PeriodCloses）。没记下的写待核实，不拿此刻的数冒充那一刻的。那一次结算刚过、
    面板还在记（start_settling / end_settling），不说「没记下」，说还在记、稍后再看。"""
    close_flags = close_flags if isinstance(close_flags, dict) else {}
    if live:
        if not snapshot.get("available"):
            return (["失效、风控、爆贴、置顶掉了、爆了没置顶的条数待核实（现有表暂未读到）。"],
                    {"at": None})
        counts = dict.fromkeys(FLAG_KEYS)
        counts.update(snapshot.get("flags") or {})
        new = new_flags(snapshot.get("flag_ids"), _ids(close_flags.get("start")))
        lead, suspect = "此刻", snapshot.get("suspect_rows")
        blank = snapshot.get("pin_blank_rows")
        dead_by_status = bool(snapshot.get("flags_dead_by_status"))
    else:
        record = close_flags.get("end")
        if not isinstance(record, dict) or not isinstance(record.get("n"), dict):
            if record is None and close_flags.get("end_settling"):
                return (["面板还在记这一期结算时的失效、爆贴、置顶掉了、爆了没置顶的数，稍后再看。"],
                        {"at": None})
            return ["这一期结算时面板没记下失效、爆贴、置顶掉了、爆了没置顶的数。"], {"at": None}
        counts = dict.fromkeys(FLAG_KEYS)
        counts.update(record["n"])
        new = record.get("new") if isinstance(record.get("new"), dict) else None
        lead, suspect, blank = "结算时", None, None
        dead_by_status = bool(snapshot.get("flags_dead_by_status"))
    counts = {k: v if isinstance(v, int) and not isinstance(v, bool) else None
              for k, v in counts.items()}
    if new is not None:
        new = {k: v if isinstance(v, int) and not isinstance(v, bool) else None
               for k, v in ((k, new.get(k)) for k in FLAG_KEYS)}
    dead = "已失效（按巡查状态数）" if dead_by_status else DEAD_TAG

    def since(pairs: list[tuple[str, str]], first: bool) -> str:
        """「；上一期结算后新出现失效 2 条、风控 0 条」。这一行的数都读不到就不写。"""
        if all(counts[key] is None for key, _ in pairs) or new is None:
            return ""
        return "；" + ("上一期结算后" if first else "") + "新出现" + _counted(
            [(label, new[key] if counts[key] is not None else None) for key, label in pairs])

    first = f"{lead}{_counted([(dead, counts['link_dead']), ('风控中', counts['risk'])])}"
    if suspect:
        first += f"（另有 {suspect} 条第一次没取到，下次检查再定）"
    lines = [first + since([("link_dead", "失效"), ("risk", "风控")], True) + "。",
             _counted([("爆贴", counts["hot"]), ("大爆", counts["super_hot"])])
             + since([("hot", "爆贴"), ("super_hot", "大爆")], False) + "。"]

    def with_new(text: str, key: str) -> str:
        """「置顶掉了 1 条」+「，新出现 1 条」/「，新出现的待核实」；没有上一次的名单就不接。"""
        if new is None:
            return text
        return text + ("，新出现" + (f" {new[key]} 条" if new[key] is not None else "的待核实"))

    if counts["pin_lost"] is None:
        lines.append("置顶掉了的条数待核实。")
    else:
        lines.append(with_new(f"置顶掉了 {counts['pin_lost']} 条", "pin_lost") + "。")
    # 第六样：小红书爆贴里置顶状态是「无置顶」的，归档线以内和已归档分开写（和「置顶掉了」不重叠）。
    # 置顶状态还空着的爆贴（机器还没判过）算不进来，当期预览在线内那一半后面单说一句待核实。
    if not live and "no_pin" not in record["n"] and "no_pin_archived" not in record["n"]:
        lines.append("这一期结算时还没记爆了没置顶。")
    elif counts["no_pin"] is None and counts["no_pin_archived"] is None:
        lines.append("爆了没置顶（只算小红书）的条数待核实。")
    else:
        blank_note = (f"（另有 {blank} 条置顶状态还空着，待核实）"
                      if isinstance(blank, int) and not isinstance(blank, bool) and blank > 0
                      else "")
        lines.append("爆了没置顶（只算小红书）：" + "；".join(
            with_new(f"{label} {counts[key]} 条{note}", key) if counts[key] is not None
            else f"{label}待核实"
            for key, label, note in (("no_pin", "归档线内", blank_note),
                                     ("no_pin_archived", "已归档", ""))) + "。")
    if new is None and any(v is not None for v in counts.values()):
        settling = live and close_flags.get("start") is None and close_flags.get("start_settling")
        lines.append("面板还在记上一期结算时的名单，新出现几条稍后再看。" if settling
                     else "上一期结算时面板没记下名单，新出现几条待核实。")
    return lines, {"at": "now" if live else "close", "counts": counts, "new": new}


def _breaker_line(breaker: Optional[dict], journal_error: str, recheck_hours: float) -> str:
    """上述时段有没有熔断轮（aggregate 的 breaker）。记录不齐就说哪里不齐，不写「没有」。"""
    if journal_error or not isinstance(breaker, dict):
        return "巡检记录没读到，有没有熔断待核实。"
    if not breaker.get("started"):
        return "这个项目还没有巡检记录，有没有熔断待核实。"
    # 开跑那批读不出来、收尾读得到的那一轮也算 quiet：收尾记着的照写（熔断了就写熔断），
    # 没读到的那半句接在后面。一批都没记到、也没有读不出的批次，才是真没记到。
    if breaker.get("quiet") and not (breaker.get("rounds") or breaker.get("unread")):
        return "上述时段没有记到巡检批次，有没有熔断待核实。"
    rounds, unknown, unclosed = breaker["rounds"], breaker["unknown"], breaker["unclosed"]
    unread = breaker.get("unread", 0)
    if rounds:
        sample = ""
        if breaker.get("gone") is not None and breaker.get("attempted"):
            # 样本只算第一次看的行（runner._apply_circuit_breaker），第二次看的不在里面。
            share = f"{breaker['gone']}/{breaker['attempted']} 行取不到"
            sample = (f"，那一轮是几个项目一起取不到触发的，本项目第一次看的 {share}"
                      if breaker.get("cross") else f"，那一轮第一次看的 {share}")
        line = (f"上述时段有 {rounds} 轮巡检熔断（最近一次 {_stamp(breaker['last_ms'])}{sample}）："
                "机器按上游故障处理，那一轮没写爆贴升档，第一次取不到的也没写失效，"
                f"{recheck_hours:g} 小时后自动复查，复查还取不到的才进「{DEAD_TAG}」；"
                f"之前已经取不到过一次的照常进「{DEAD_TAG}」")
    elif unknown or unclosed or unread:
        line = (f"上述时段记下的 {breaker['recorded']} 轮巡检没有熔断"
                if breaker.get("recorded") else "")
    else:
        line = "上述时段没有熔断轮"
    tails = []
    if unknown:
        tails.append(f"{unknown} 轮巡检没记熔断情况（最晚一轮 {_stamp(breaker['unknown_last_ms'])} 开跑）")
    if unclosed:
        tails.append(f"{unclosed} 轮没收尾，熔断情况不明")
    if tails:
        line += ("；另有 " if line else "上述时段有 ") + "；".join(tails)
    if unread:
        line += ("；另有部分巡检记录没读到，那几批里有没有熔断待核实" if line
                 else "上述时段部分巡检记录没读到，有没有熔断待核实")
    if breaker.get("since_ms"):
        line += f"（{_stamp(breaker['since_ms'])} 之前没有巡检记录）"
    return line + "。"


def present_report(report: dict, current_snapshot: Optional[dict], now_ms: int,
                   *, journal_error: str = "", close_flags: Optional[dict] = None,
                   recheck_hours: float = 1.0) -> dict:
    """展示与复制层：优先交代可确认的数字，不把缺失留痕写成零工作量。

    close_flags：PeriodCloses 记的失效、爆贴、置顶掉了的基准，{"start": 本期开始那次
    结算的, "end": 本期截止那次结算的, "start_settling" / "end_settling": 那一次还在记}
    （见 _flag_lines）。recheck_hours：熔断之后多久
    自动复查（Safety.breaker_recheck_hours），熔断那一句要说。"""
    shown = dict(report)
    window = report["window"]
    live = window["start_ms"] <= now_ms < window["end_ms"]
    snapshot = dict(current_snapshot or {"available": False})
    # 逐行名单只在服务端用：算完「新出现」就拿掉，不进 API 响应。
    flag_ids = snapshot.pop("flag_ids", None)
    snapshot["window_is_current"] = live
    snapshot["reason"] = snapshot.get("error") or (
        "现有业务表尚未读取完成" if not snapshot.get("available") else "")
    shown["current_snapshot"] = snapshot
    shown["journal_error"] = journal_error
    if live and snapshot.get("available"):
        mode = "snapshot"
    elif not journal_error and (window.get("coverage_complete") or report.get("scan_count")):
        mode = "journal"
    else:
        mode = "unavailable"
    shown["display_mode"] = mode
    shown["source_label"] = {"snapshot": "现有表快照", "journal": "巡检记录",
                              "unavailable": "尚无完整记录"}[mode]
    shown["limitations"] = list(report.get("limitations") or [])
    if mode == "snapshot":
        shown["limitations"].insert(0, "本期已检查按现有表最近一次成功检查统计；负面评论和处理状态是现在表里的，不是每一轮检查的历史。")
    if journal_error:
        shown["limitations"].append("巡检明细暂未同步，现有表的当前统计仍可查看。")
    actual_end = min(window["end_ms"], now_ms if mode == "snapshot" else
                     window.get("as_of_ms", now_ms), now_ms)
    period = f"{_stamp(window['start_ms'])}—{_stamp(actual_end)}"
    if mode == "unavailable":
        shown["text"] = ""
        shown["unavailable_reason"] = ("所选周期没有可追溯的巡检记录，不能据此认定没有扫描或负面。"
                                         if not live else "巡检记录和现有表数据暂未就绪，请稍后再试。")
        return shown
    # 正文里有失效、风控的条数（见 _flag_lines），抬头就注明内部，和转交执行的名单一样。
    lines = [f"{shown['label']}｜{period}（北京时间，内部，勿外发）"]
    if mode == "snapshot":
        checked = snapshot.get("window_checked_posts")
        monitoring = snapshot.get("monitoring_posts")
        negative = snapshot.get("window_negative_posts")
        comments = snapshot.get("window_negative_comments")
        lower = snapshot.get("window_negative_comments_lower_bound")
        if checked is not None:
            scope = (f"项目已纳入监测 {monitoring} 篇帖子；"
                     if monitoring is not None and monitoring >= checked else "")
            lines.append(scope + f"上述时段已检查 {checked} 篇帖子。")
        else:
            lines.append("所选时段的检查数量待核实。")
        if negative is not None:
            lines[-1] += f"其中 {negative} 篇看到负面评论。"
        states = snapshot.get("window_post_states") or {}
        if negative:
            # 只在上述时段里确有负面帖子时，才写这些帖子的评论数和处理进度。
            # 一篇都没有时还写「快照可见 0 条、已处理 0 篇……」，收汇报的人会
            # 读成「什么负面都没有」，而运营手上可能还挂着之前查出来的帖子。
            if comments is not None:
                lines.append(f"这些帖子快照里有{'至少 ' if lower else ' '}{comments} 条负面评论。")
            else:
                lines.append("负面评论条数待核实。")
            lines.append("上述帖子：" + _state_counts(states) + "。")
        elif negative is None:
            lines.append("所选时段的负面数量及处理进度待核实。")
        lines.append(_current_negative_line(snapshot))
        lines.append("按现有表最近检查及评论快照统计。")
    else:
        prefix = "已扫描" if window.get("coverage_complete") else "已记录扫描"
        lines.append(f"{prefix} {report['scanned_posts']} 篇帖子，{report['negative_posts']} 篇检出预警，"
                     f"共{'约 ' if report.get('comment_count_estimated') else ' '}{report['negative_comments']} 条评论。")
        states = report.get("post_states") or {}
        lines.append("负面帖子：" + "，".join(
            f"{label} {states.get(state, 0)} 篇" for state, label in
            (("resolved", "已处理"), ("processing", "正在处理"), ("pending", "待处理"))) + "。")
        peak = report.get("peak")
        if peak:
            lines.append(f"检出集中时段：{_stamp(peak['start_ms'])}—{_stamp(peak['end_ms'])}。")
        words = [item["word"] for item in report.get("keywords", [])[:5]]
        if words:
            lines.append("主要命中词：" + "、".join(words) + "。")
        if not window.get("coverage_complete"):
            lines.append("该时段记录覆盖不完整。")
    lines.insert(2, "巡检按发布时间分批进行：新帖高频检查，历史帖分批复查。")
    kept = snapshot.get("kept_posts") if mode == "snapshot" else None
    if kept and snapshot.get("archive_days") and snapshot.get("kept_interval_hours"):
        # 面板上点了「老帖继续查」的（见 keep.py）。只说现有表快照里此刻在查的篇数；
        # 往期（巡检记录）不知道当时名单上有几篇，不写。
        lines.insert(3, f"另有 {kept} 篇发布满 {snapshot['archive_days']} 天的帖子按要求继续检查"
                        f"（每 {snapshot['kept_interval_hours']:g} 小时一次）。")
    operations = report.get("operations") or {}
    if operations.get("resolved"):
        lines.append(f"时段内完成处理操作 {operations['resolved']} {report.get('operations_unit', '行')}（含存量问题）。")
    for handed in (_handoff_line(report.get("handoff") or {}),
                   _exec_handoff_line(report.get("exec_handoff") or {})):
        if handed:
            lines.append(handed)
    # 失效、爆贴、置顶掉了和熔断那一句（2026-12-07 会议要的）紧接抬头，原有的几行接在后面。
    flags, shown["flags"] = _flag_lines({**snapshot, "flag_ids": flag_ids}, live, close_flags)
    lines[1:1] = [*flags, _breaker_line(report.get("breaker"), journal_error, recheck_hours)]
    shown["text"] = "\n".join(lines)
    return shown


def aggregate(events: list[dict], start: int, end: int, table_id: str, label: str,
              as_of: Optional[int] = None, *, as_of_ms: Optional[int] = None) -> dict:
    """由结构化事实生成可公开的汇总，不返回评论正文或原始事件。"""
    if end <= start:
        raise ValueError("日报结束时间必须晚于开始时间")
    if as_of_ms is not None:
        as_of = as_of_ms
    current = int(time.time() * 1000) if as_of is None else as_of
    cutoff = min(end, current)
    selected = [e for e in events if isinstance(e, dict)
                and e.get("table_id") == table_id and _ms(e.get("at")) is not None
                and e["at"] < cutoff]
    selected = list({event_key(e): e for e in selected}.values())
    scans = [e for e in selected if e.get("type") == "scan" and start <= e["at"]]
    scans.sort(key=lambda e: (e["at"], event_key(e)))
    started = min((e["at"] for e in selected if e.get("type") == "coverage"), default=None)
    limitations = ["仅统计成功读取的第一页评论；负面与竞品关键词命中属于预警，需人工复核。",
                   "评论为本期检出并去重的数量，不代表本期发布的新增评论；集中时段按发现时间计算。",
                   "处理状态按整帖标记，评论处理数随所属帖子状态统计；再次检出负面会重新打开已处理帖子。",
                   "覆盖依据已保存留痕与可见批次闭合情况，异常退出及留痕故障仍需结合运行日志核对。"]
    gaps = [e for e in selected if e.get("type") == "gap"
            and (e.get("history") or e.get("end", e["at"]) >= start)]
    begun = {str(e.get("run_id")): e for e in selected
             if e.get("type") == "run_start" and e.get("run_id")}
    # 收尾看**所有**读到的 run_end（含截止之后的）：一轮 15:58 开跑、16:03 收尾，
    # 截止 16:00 的那一期它是闭合的。开跑不到 RUN_GRACE_MS 还没收尾的是进行中。
    runs = sorted((e for e in events if isinstance(e, dict) and e.get("table_id") == table_id
                   and e.get("type") in ("run_start", "run_end") and _ms(e.get("at")) is not None),
                  key=lambda e: e["at"])
    closed = {str(e.get("run_id")) for e in runs if e["type"] == "run_end"}

    def ended_before_window(run: dict) -> bool:
        # 被杀掉的那一轮没有 run_end。同一种巡检（queue / sweep 各一个定时服务，
        # 自己不会重叠）后来又开过一轮，它就在那之前结束了；那一刻还在本期开始
        # 之前，就和本期无关。没记 mode 的老记录证明不了，照旧算。
        if not run.get("mode"):
            return False
        later = next((e["at"] for e in runs if e["at"] > run["at"]
                      and e.get("mode") == run["mode"]
                      and str(e.get("run_id")) != str(run.get("run_id"))), None)
        return later is not None and later <= start

    unclosed = [e for key, e in begun.items()
                if key not in closed and current - e["at"] >= RUN_GRACE_MS
                and not ended_before_window(e)]
    quiet = (started is not None and started <= start and cutoff - start >= QUIET_RUNS_MS
             and not any(e.get("type") == "run_start" and e["at"] >= start for e in selected))
    if started is None:
        limitations.append("尚无项目启用留痕记录，历史不可追溯；空白统计不能视为实际为零。")
    elif started > start:
        limitations.append(f"本期仅从{_stamp(started)}开始留痕，启用前的工作不可追溯。")
    if gaps or unclosed:
        limitations.append(f"发现 {len(gaps)} 处留痕缺口、{len(unclosed)} 个未闭合批次，本期统计可能不全。")
    if quiet:
        limitations.append("本期没有留痕到任何巡检批次：可能确实没有到期的帖子，也可能是留痕一直"
                           "写不进去；空白统计不能视为实际为零，请对照运行日志。")

    # 贴着短链的行有两个帖子键：展开之前按链接文字算的，和展开之后的作品 ID。展开那一轮
    # 的扫描事件记作品 ID、把链接那个键带在 post_alias 里；面板在这一行同时认得两个键
    # 之后记的状态事件也带。这里把链接键下记的东西——状态和扫描都是——认回作品 ID 那
    # 一篇：按链接键转交、按作品 ID 验收是同一篇；展开没成的那一轮记在链接键下的负面，
    # 也是这一篇的负面。对照取读到的全部扫描和状态（状态是全部历史；扫描除了本期，还有
    # read_window 为判验收读回来的更早几期），所以带别名的那一条落在更早一期也认得。
    # 旧留痕的状态不带别名，只靠读到的扫描；换了链接的行没有这层别名，旧帖的状态照旧
    # 不会套到新帖上。
    aliases = {alias: post for (_table, alias), post in _post_aliases(selected).items()}

    post_records: dict[str, set[str]] = defaultdict(set)
    latest_negative: dict[str, int] = {}
    comments: dict[tuple[str, str], dict] = {}
    post_estimated = False
    unchecked = set()
    for scan in scans:
        post = str(scan.get("post_key") or f"row:{scan.get('record_id', '')}")
        post = aliases.get(post, post)
        post_estimated |= bool(scan.get("post_key_estimated")) or not bool(scan.get("post_key"))
        post_records[post].add(str(scan.get("record_id") or ""))
        if not scan.get("negative_checked"):
            unchecked.add(post)
        for hit in scan.get("hits") or []:
            if not isinstance(hit, dict):
                continue
            cid = str(hit.get("id") or "")
            estimated = not bool(cid)
            if estimated:
                body = " ".join(str(hit.get("content") or "").split())
                cid = "text:" + hashlib.sha256(body.encode("utf-8")).hexdigest()
            key = (post, cid)
            words = {str(w) for w in (hit.get("keywords") or []) if isinstance(w, str) and w}
            if key not in comments:
                comments[key] = {"post": post, "at": scan["at"], "estimated": estimated,
                                 "words": words}
            else:
                comments[key]["words"].update(words)
            latest_negative[post] = max(latest_negative.get(post, 0), scan["at"])

    legacy_statuses: dict[str, dict] = {}
    post_statuses: dict[str, dict] = {}
    # auto：面板自己补的状态（问题消失、「正在处理」被自动收掉），不是运营点的。
    operation_events = [e for e in selected if e.get("type") == "status"
                        and e.get("state") in STATES and start <= e["at"]
                        and not e.get("auto")]
    operations_unit = "篇" if operation_events and all(e.get("post_key") for e in operation_events) else "行"
    operations = {state: len({str(e.get("post_key") if operations_unit == "篇"
                                 else e.get("record_id")) for e in operation_events
                             if e["state"] == state}) for state in STATES}
    # 转交评论区（面板上的按钮）：留痕里是一条带 handoff 的「正在处理」。一篇帖子按时间
    # 走一遍，handoffs：帖子 → {at 转交时刻, done 验收时刻, auto 是不是自动收掉的}。
    #   带 handoff 的正在处理 = 开一次转交；
    #   已处理 = 验收。验收过又点一次的（复开后再验收、同一篇登记了两行各点一次），
    #     验收时刻跟到最后这一次；
    #   面板自动收掉「正在处理」（auto 的待处理）= 还没验收的算验收，验收过的不动；
    #     验收之后又扫到过负面（那次验收复开了）的，按还没验收算；
    #   不带 handoff 的正在处理 = 还是这次转交，回到没验收；
    #   人手退回待处理 = 这次转交不算了。只有这一种会把转交从计数里拿掉。
    # 验收到它所在那一期结算时还成立的转交就结清了（那一期的日报已经把它报成已验收）：
    # 这篇帖子之后再有什么状态（几周后又出负面、监控的人自己处理掉）都不算到它头上，
    # 除非再转交一次。验收之后、那一期结算之前又扫到负面的，那一期报的是没验收，这次
    # 转交还开着：之后的「已处理」算它的验收，落在哪一期报在哪一期。每次转交只报一次。
    # 所以这里要看本期**之前**的扫描（read_window 按需多读回来的那几期），不能只看 scans；
    # 那一期的扫描没读到的，按结清算。帖子和上面一样过一遍别名：复开那次验收的扫描可能
    # 记在链接键下（那一轮短链没展开成），转交和验收已经认到作品 ID 上了。
    # 转交执行（带 exec_handoff 的「正在处理」，2026-12-07）按（类别, 帖子）分开记，之后的
    # 状态走同一套；只是不看负面扫描——留痕里失效没有扫描记录（取数成功才记扫描），
    # 验收那一期结算过就算结清，自动收起也不因为扫到负面复开。
    negative_at: dict[str, list[int]] = defaultdict(list)
    for scan in (e for e in selected if e.get("type") == "scan"):
        if any(isinstance(hit, dict) for hit in scan.get("hits") or []):
            post = str(scan.get("post_key") or f"row:{scan.get('record_id', '')}")
            negative_at[aliases.get(post, post)].append(scan["at"])

    def settled(kind: str, post: str, done: int, at: int) -> bool:
        """done 那次验收所在的一期已经结算（at 在那之后），而且到结算都没再扫到负面
        （转交执行不看负面）。"""
        close = last_close_ms(done) + DAY_MS
        return at >= close and (kind == "exec" or not any(
            done < seen < close for seen in negative_at.get(post, ())))

    handoffs: dict[tuple[str, str], dict] = {}
    for event in sorted(selected, key=lambda e: (e["at"], event_key(e))):
        if event.get("type") == "status" and event.get("state") in STATES:
            if event.get("post_key"):
                key = str(event["post_key"])
                post = aliases.get(key, key)
                post_statuses[post] = event
            else:
                post = f"row:{event.get('record_id') or ''}"
                legacy_statuses[str(event.get("record_id") or "")] = event
            for kind, field in (("comment", "handoff"), ("exec", "exec_handoff")):
                handed = handoffs.get((kind, post))
                if event["state"] == "processing" and event.get(field):
                    handoffs[(kind, post)] = {"at": event["at"], "done": None, "auto": False,
                                              "what": event[field]}
                elif handed is None or (handed["done"] is not None
                                        and settled(kind, post, handed["done"], event["at"])):
                    pass
                elif event["state"] == "resolved":
                    handed.update(done=event["at"], auto=False)
                elif event["state"] == "processing":
                    handed.update(done=None, auto=False)
                elif not event.get("auto"):
                    del handoffs[(kind, post)]
                elif handed["done"] is None or (kind == "comment" and any(
                        handed["done"] < seen <= event["at"] for seen in negative_at.get(post, ()))):
                    handed.update(done=event["at"], auto=True)
    post_states = dict.fromkeys(STATES, 0)
    comment_states = dict.fromkeys(STATES, 0)
    state_for = {}
    for post in latest_negative:
        candidates = [legacy_statuses[r] for r in post_records[post] if r in legacy_statuses]
        if post in post_statuses:
            candidates.append(post_statuses[post])
        marked = max(candidates, key=lambda e: e["at"], default=None)
        state = marked["state"] if marked else "pending"
        if (state == "resolved" and marked["at"] < latest_negative[post]):
            state = "pending"
        state_for[post] = state
        post_states[state] += 1
    def handoff_counts(kind: str) -> dict:
        mine = {post: h for (k, post), h in handoffs.items() if k == kind}
        # 验收之后本期又扫到负面的不算已验收（和上面「已处理之后又检出就回到待处理」同一条）。
        # 转交执行不看负面。
        accepted = {post: h for post, h in mine.items() if h["done"] is not None
                    and (kind == "exec" or latest_negative.get(post, 0) <= h["done"])}
        earlier = [h for h in accepted.values() if h["at"] < start <= h["done"]]
        return {
            # 本期转交出去的帖子（转交后又退回待处理的不算），其中截至截止时已验收的；
            # accepted_auto = 已验收里这一行不再挂着问题、面板自动收掉的（没有人点已处理）；
            # accepted_earlier = 此前各期转交、本期才验收的（转交到验收常常跨过 16 点，
            # 不单列就永远看不到），accepted_earlier_auto = 其中自动收掉的。
            "sent": sum(h["at"] >= start for h in mine.values()),
            "accepted": sum(h["at"] >= start for h in accepted.values()),
            "accepted_auto": sum(h["at"] >= start and h["auto"] for h in accepted.values()),
            "accepted_earlier": len(earlier),
            "accepted_earlier_auto": sum(h["auto"] for h in earlier),
        }

    handoff = handoff_counts("comment")
    # 转交执行多拆一层：本期转交的里面链接失效、风控中各几篇（按转交时记的类别）。
    exec_handoff = handoff_counts("exec")
    exec_handoff.update({f"sent_{what}": sum(h["at"] >= start and h["what"] == what
                                             for (k, _), h in handoffs.items() if k == "exec")
                         for what in ("gone", "risk")})
    hours: Counter[int] = Counter()
    keywords: Counter[str] = Counter()
    for comment in comments.values():
        comment_states[state_for[comment["post"]]] += 1
        hours[(comment["at"] // 3_600_000) * 3_600_000] += 1
        keywords.update(comment["words"])
    peak = None
    if hours:
        hour, count = min(hours.items(), key=lambda pair: (-pair[1], pair[0]))
        peak = {"start_ms": hour, "end_ms": hour + 3_600_000, "count": count}
    estimated = any(c["estimated"] for c in comments.values())
    if estimated:
        limitations.append("部分评论缺少上游评论 ID，按同帖正文归一化去重；相同文案可能合并，评论数为估计。")
    if post_estimated:
        limitations.append("部分帖子缺少作品 ID，使用链接或业务行识别，跨链接去重可能不完整。")
    if unchecked:
        limitations.append(f"本期 {len(unchecked)} 篇帖子至少一次扫描未进行负面词判定。")
    coverage_complete = (started is not None and started <= start and not gaps
                         and not unclosed and not quiet)
    # 熔断（2026-12-07）：开跑落在本期的那几轮，各自的 run_end 上记着熔断了没有
    # （cli._journal_report，跨表熔断和写回之后才写，值是定下来的）。开跑时刻按 run_id
    # 配 run_start，配不上就用 run_end 的时刻。不读 Railway 日志：只留最近几百行，盖不住一期。
    began_at = {str(e.get("run_id")): e["at"] for e in runs if e["type"] == "run_start"}
    breaker = {"rounds": 0, "last_ms": None, "gone": None, "attempted": None, "cross": False,
               "recorded": 0, "unknown": 0, "unknown_last_ms": None,
               "unclosed": len(unclosed), "quiet": quiet,
               "since_ms": started if started is not None and started > start else None,
               "started": started is not None,
               # 开跑 / 收尾（和开跑失败记的缺口）那几批读不出来，读回来只有一个不带 run_id
               # 的缺口，里面可能就有熔断的一轮：有这种缺口落在本期，就不能说「没有熔断」。
               # 只认 kind：带 kind 的只有 _read_kind 报的缺口；key 那一格空了的坏行 chunk 是空串。
               "unread": sum(e.get("kind") in ("run_start", "run_end", "gap") for e in gaps)}
    ended: dict[str, dict] = {}
    for e in runs:
        if e["type"] == "run_end":
            ended.setdefault(str(e.get("run_id")), e)
    rounds = [(began_at.get(run_id, e["at"]), e) for run_id, e in ended.items()]
    # 开跑留痕没写成的那几轮只留了一条 gap（不带熔断字段），也算没记。
    rounds += [(e["at"], e) for e in gaps if e.get("run_id") and str(e["run_id"]) not in ended]
    for at, e in sorted(rounds, key=lambda pair: pair[0]):
        if not start <= at < cutoff:
            continue
        if e.get("type") != "run_end" or "breaker_tripped" not in e:
            breaker["unknown"] += 1
            breaker["unknown_last_ms"] = at
            continue
        breaker["recorded"] += 1
        if e["breaker_tripped"]:
            breaker.update(rounds=breaker["rounds"] + 1, last_ms=at,
                           gone=_ms(e.get("breaker_gone")),
                           attempted=_ms(e.get("breaker_attempted")),
                           cross=e.get("breaker_scope") == "cross")
    report = {
        "table_id": table_id, "label": label,
        "window": {"start_ms": start, "end_ms": end, "as_of_ms": cutoff,
                   "timezone": "Asia/Shanghai", "complete": current >= end,
                   "coverage_complete": coverage_complete, "coverage_started_at_ms": started},
        "scanned_posts": len(post_records), "scan_count": len(scans),
        "negative_posts": len(latest_negative), "negative_comments": len(comments),
        "comment_count_estimated": estimated, "post_count_estimated": post_estimated,
        "post_states": post_states, "comment_states": comment_states,
        "operations": operations, "operations_unit": operations_unit,
        "handoff": handoff, "exec_handoff": exec_handoff, "breaker": breaker,
        "peak": peak, "keywords": [{"word": w, "count": n}
                                 for w, n in sorted(keywords.items(), key=lambda p: (-p[1], p[0]))[:12]],
        "competitors": "待人工复核填写", "limitations": limitations,
    }
    prefix = "实时预览；" if current < end else ""
    if not coverage_complete:
        prefix += "留痕覆盖不完整，以下仅为已留痕数据；"
    estimate = "约 " if estimated else ""
    body = (f"{_stamp(start)}—{_stamp(end)}（北京时间），{prefix}"
            f"机器成功扫描{label} {len(post_records)} 篇帖子，"
            f"{len(latest_negative)} 篇帖子检出负面/竞品词预警，"
            f"本期检出去重预警评论共 {estimate}{len(comments)} 条。"
            f"本期检出预警的截至截止时状态（按整帖标记）：已处理 {post_states['resolved']} 篇（涉及 {comment_states['resolved']} 条），"
            f"正在处理 {post_states['processing']} 篇（涉及 {comment_states['processing']} 条），"
            f"待实施处理 {post_states['pending']} 篇（涉及 {comment_states['pending']} 条）。")
    body += (f"本期运营操作（含存量问题）：已处理 {operations['resolved']} {operations_unit}、"
             f"标为正在处理 {operations['processing']} {operations_unit}、"
             f"退回待处理 {operations['pending']} {operations_unit}"
             f"（同一{operations_unit}可有状态流转，不重复推算存量评论条数）。")
    body += _handoff_line(handoff) + _exec_handoff_line(exec_handoff)
    if peak:
        body += f"检出较集中的时段：{_stamp(peak['start_ms'])}—{_stamp(peak['end_ms'])}（{peak['count']} 条）。"
    else:
        body += "暂无可统计的负面检出集中时段。"
    features = "、".join(f"{k['word']}（{k['count']}条）" for k in report["keywords"])
    # 内容特征与疑似竞品由面板 AI 草稿 + 人工修订补在正文之后（见 panel_view
    # composeReport）。这里再写一句「待人工填写」会和草稿同时出现，自相矛盾。
    body += f"主要命中词：{features or '暂无'}。"
    body += "统计仅覆盖成功取得的第一页评论；评论按检出时间归属，不代表本期新增。"
    if estimated:
        body += "部分评论缺少 ID，按正文去重，评论数为估计。"
    report["text"] = body
    return report
