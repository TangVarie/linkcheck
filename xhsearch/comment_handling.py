"""评论区处置的纯函数：把「巡检留痕」里的扫描、处理状态和攒负面记录拼成一条评论一份记录。

不读飞书、不写、不看钟。两处用它：
* tools/export_comment_handling.py —— 命令行导出评论处置底稿（逐条明细）；
* xhsearch/upkeep.py —— 监控面板「评论维护汇总」（/upkeep，只出数，不出评论正文）。

原来都写在 tools/export_comment_handling.py 里；面板不能 import tools/（那边要 import cli），
2026-12-17 原样搬到这里，那个脚本从这里 import，测试照旧从脚本那边拿。口径说明见那个脚本的开头。
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from typing import Any, Optional

from . import analyze, daily_report

SOURCE_PANEL = "面板「已处理」（帖子级）"
SOURCE_LEDGER = "攒负面记录（逐条）"


def _ms(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value < 0 or value != value or value == float("inf") or value != int(value):
        return None
    return int(value)


def comment_identity(hit: dict) -> str:
    """留痕里一条命中是哪条评论：平台评论 ID；没有 ID 的按正文摘要。
    和 negatives.comment_key 的 ID 那一支同一个写法，好和攒负面记录对上。"""
    cid = str(hit.get("id") or "")
    if cid:
        return "id:" + cid
    text = analyze._normalize(str(hit.get("content") or ""))
    return "txt:" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _alias_map(events: list[dict]) -> dict[tuple[str, str], str]:
    """短链展开前按链接文字算的帖子键 → 展开后的键（和 daily_report.trend 同一套）。"""
    out = {}
    for e in events:
        if e.get("type") == "scan" and e.get("post_alias") and e.get("post_key"):
            out[(str(e.get("table_id") or ""), str(e["post_alias"]))] = str(e["post_key"])
    return out


def _post_of(event: dict, aliases: dict) -> str:
    post = str(event.get("post_key") or f"row:{event.get('record_id', '')}")
    return aliases.get((str(event.get("table_id") or ""), post), post)


def handling_times(statuses: list[tuple[int, str]], since_ms: int
                   ) -> tuple[Optional[int], Optional[int]]:
    """一篇帖子的运营状态（按时刻排好的 [(毫秒, 状态)]，面板自己补的已剔掉）→
    （发现之后第一次标「正在处理」, 发现之后算数的那一次「已处理」）。**纯函数。**

    「已处理」之后又改回待处理 / 正在处理，等于撤销：那一下不算，往后找下一次。"""
    processing = handled = None
    for at, state in statuses:
        if at < since_ms:
            continue
        if state == "processing" and processing is None:
            processing = at
        if state == "resolved":
            if handled is None:
                handled = at
        elif handled is not None:
            handled = None
    return processing, handled


def collect_comments(events: list[dict], *, ledger_rows: Optional[dict] = None,
                     accumulating: bool = False) -> list[dict]:
    """一张表的留痕事件（扫描 + 处理状态）和攒负面记录 → 一条评论一份记录。**纯函数。**

    同一行换过链接（帖子键变了）的，按帖子分开算，状态也只认同一篇的。"""
    unique = {daily_report.event_key(e): e for e in events
              if isinstance(e, dict) and _ms(e.get("at")) is not None}
    events = list(unique.values())
    aliases = _alias_map(events)
    statuses: dict[str, list[tuple[int, Optional[str], str]]] = defaultdict(list)
    for e in events:
        if e.get("type") == "status" and not e.get("auto"):
            post = _post_of(e, aliases) if e.get("post_key") else None
            statuses[str(e.get("record_id") or "")].append(
                (e["at"], post, str(e.get("state") or "")))
    comments: dict[tuple[str, str, str], dict] = {}
    checks: dict[tuple[str, str], list[int]] = defaultdict(list)
    for scan in sorted((e for e in events if e.get("type") == "scan"), key=lambda e: e["at"]):
        record_id = str(scan.get("record_id") or "")
        post = _post_of(scan, aliases)
        if scan.get("negative_checked", True):
            checks[(record_id, post)].append(scan["at"])
        for hit in scan.get("hits") or []:
            if not isinstance(hit, dict):
                continue
            key = comment_identity(hit)
            item = comments.get((record_id, post, key))
            if item is None:
                item = comments[(record_id, post, key)] = _blank(
                    record_id, post, key, str(hit.get("id") or ""), scan["at"])
            if scan["at"] not in item["_seen"]:
                item["_seen"].add(scan["at"])
            item["first_seen_ms"] = min(item["first_seen_ms"], scan["at"])
            item["last_seen_ms"] = max(item["last_seen_ms"] or 0, scan["at"])
            content = str(hit.get("content") or "")
            if len(content) > len(item["content"]):
                item["content"] = content
            for word in hit.get("keywords") or []:
                if isinstance(word, str) and word and word not in item["keywords"]:
                    item["keywords"].append(word)
            created = _ms(hit.get("created_at_ms"))
            if created is not None:
                item["created_at_ms"] = created
    _merge_ledger(comments, ledger_rows, aliases)

    out = []
    for (record_id, post, _key), item in comments.items():
        mine = sorted((at, state) for at, p, state in statuses.get(record_id, [])
                      if p is None or p == post)
        processing, handled = handling_times(mine, item["first_seen_ms"])
        source = SOURCE_PANEL if handled is not None else ""
        if handled is None and item["ledger_handled_ms"] is not None:
            handled, source = item["ledger_handled_ms"], SOURCE_LEDGER
        gone = gone_note = None
        last = item["last_seen_ms"]
        if last is not None:
            later = [at for at in checks.get((record_id, post), []) if at > last]
            if later:
                gone = later[0]
                if accumulating and handled is not None and gone > handled:
                    gone, gone_note = None, "已处理后不再留痕，看不出"
        if accumulating or handled is None or last is None:
            after = "—" if accumulating and handled is not None else ""
        else:
            after = "是" if last > handled else "否"
        item.update(processing_ms=processing, handled_ms=handled, handled_source=source,
                    gone_ms=gone, gone_note=gone_note or "", seen_after_handled=after,
                    sightings=len(item.pop("_seen")))
        out.append(item)
    out.sort(key=lambda c: (c["first_seen_ms"], c["record_id"], c["key"]))
    return out


def _blank(record_id: str, post: str, key: str, comment_id: str, at: int) -> dict:
    return {"record_id": record_id, "post": post, "key": key, "comment_id": comment_id,
            "content": "", "keywords": [], "created_at_ms": None,
            "first_seen_ms": at, "last_seen_ms": None, "_seen": set(),
            "ledger_handled_ms": None, "from_ledger_only": False}


def _merge_ledger(comments: dict, ledger_rows: Optional[dict], aliases: dict) -> None:
    """攒负面记录（negatives.<表>）里的逐条记录并进来：首次扫到取更早的那个，
    逐条的「已处理」时刻记下备用；留痕里没有的（留痕写失败那几轮）补进来。"""
    if not isinstance(ledger_rows, dict):
        return
    for record_id, row in ledger_rows.items():
        if not isinstance(row, dict):
            continue
        post_key = str(row.get("p") or f"row:{record_id}")
        for table_alias, target in aliases.items():
            if table_alias[1] == post_key:
                post_key = target
        for entry in row.get("i") or []:
            if not (isinstance(entry, dict) and isinstance(entry.get("k"), str)
                    and _ms(entry.get("t")) is not None):
                continue
            key = entry["k"]
            item = comments.get((str(record_id), post_key, key))
            if item is None and not key.startswith("id:"):
                # 没有平台 ID 的那几条：攒负面记录按「正文 + 昵称」认，留痕里没昵称，
                # 只能按正文开头对。
                head = str(entry.get("c") or "")
                item = next((c for (rid, p, _k), c in comments.items()
                             if rid == str(record_id) and p == post_key and head
                             and c["content"].startswith(head)), None)
            if item is None:
                item = comments[(str(record_id), post_key, key)] = _blank(
                    str(record_id), post_key, key,
                    key[3:] if key.startswith("id:") else "", entry["t"])
                item["content"] = str(entry.get("c") or "")
                item["from_ledger_only"] = True
            item["first_seen_ms"] = min(item["first_seen_ms"], entry["t"])
            word = entry.get("w")
            if isinstance(word, str) and word and word not in item["keywords"]:
                item["keywords"].append(word)
            if _ms(entry.get("d")) is not None:
                item["ledger_handled_ms"] = entry["d"]


def within(comments: list[dict], since_ms: Optional[int], until_ms: Optional[int]) -> list[dict]:
    return [c for c in comments
            if (since_ms is None or c["first_seen_ms"] >= since_ms)
            and (until_ms is None or c["first_seen_ms"] < until_ms)]
