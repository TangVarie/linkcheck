#!/usr/bin/env python3
"""几家候选数据厂商拿**同一批帖子**各走一遍，把原始返回存下来、列出字段，看它们到底回什么。

    # 先看计划和预计花费（不发请求）
    python3 tools/probe_vendors.py --xhs 置顶=<小红书链接> --xhs 隐藏=<链接> --douyin 抖音=<链接>

    # 真发（会扣费），只测其中几家、几种调用
    python3 tools/probe_vendors.py --xhs ... --only everyinfra,anyapi --what detail --yes

    # TikHub 小红书「网页那一代」的详情（app_v2 详情坏了时的候选，见供应商对比 8.2）
    python3 tools/probe_vendors.py --xhs ... --only tikhub --what detail_web --yes

和 `probe_channel.py` 的分工：那个走 `providers.py` 里接好的两家（TikHub / SocialDataX），
验的是线上那一份代码；这个**不碰 providers.py**，直接按各家公开文档发原始请求，
用来给还没接入的厂商「把返回跑明白」——字段叫什么、置顶 / 作者 / 评论数在哪、
帖子被藏 / 被删时说什么、哪些调用收钱。结论写进 docs/供应商对比.md。

厂商（请求格式出自各家公开 OpenAPI，2026-12-11 查）：

| 名字 | 主机 | Key 怎么带 | 环境变量 |
|---|---|---|---|
| tikhub | api.tikhub.io | `Authorization: Bearer` | TIKHUB_API_KEY |
| everyinfra | api.everyinfra.com | `Authorization: Bearer` | EVERYINFRA_API_KEY |
| anyapi | api.getanyapi.com | `Authorization: Bearer` | ANYAPI_API_KEY |
| socialcrawl | www.socialcrawl.dev | `Authorization: Bearer` | SOCIALCRAWL_API_KEY |
| justoneapi | api.justoneapi.com | **网址里的 `?token=`** | JUSTONEAPI_TOKEN |

在云端会话里跑时，Key 存在环境的网络密钥里、由代理在请求头上换进去，脚本拿不到它：
没设环境变量的那几家照样发，请求头里带一个占位值。JustOneAPI 的 Key 在网址里，代理换不了，
**只有设了 JUSTONEAPI_TOKEN 才测它**（在自己电脑上跑）。

存下来的东西（`--out`，默认 ./vendor_probe/）：每次调用一份脱敏后的原始返回（`<厂商>/<平台>_<帖子>__<调用>.json`），
一份字段清单（同名 `.fields.txt`：每个 JSON 路径、类型、第一个例子），和一份 `summary.json`。
脱敏：环境变量里的 Key 原样抹掉；另外凡是 40 位以上的 base64 一类的串都抹掉——TikHub 的 401
会把**代理换进去的真 Key** 原样回显，脚本不知道它长什么样，只能按形状挡（xsec_token 之类会被一起挡掉，
诊断用，不碍事）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

# 认帖子 ID 和主程序用同一套（xhsearch.links）：抖音的 ?modal_id=、/share/slides/ 这些形态
# 主程序认得，这里自己写一份正则就会漏，漏了 plan() 会悄悄把那篇的调用全跳过（Codex 审查 PR 160）。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from xhsearch.links import douyin_id_in_url, xhs_id_in_url  # noqa: E402

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
PLACEHOLDER = "proxy-injected-placeholder"
USD_TO_CNY = 7.2
TIMEOUT = 90

KEY_ENV = {
    "tikhub": "TIKHUB_API_KEY",
    "everyinfra": "EVERYINFRA_API_KEY",
    "anyapi": "ANYAPI_API_KEY",
    "socialcrawl": "SOCIALCRAWL_API_KEY",
    "justoneapi": "JUSTONEAPI_TOKEN",
}
VENDORS = tuple(KEY_ENV)

# 一次调用大约多少钱（元）。各家公开价，2026-12-11 查；SocialCrawl 按积分包 £15/2500 积分折算。
SC_CREDIT_CNY = 15 / 2500 * 9.1
PRICE_CNY = {
    ("tikhub", "xhs"): 0.010 * USD_TO_CNY,
    ("tikhub", "douyin"): 0.001 * USD_TO_CNY,
    ("everyinfra", "xhs"): 0.037157,
    ("everyinfra", "douyin"): 0.003716,
    ("anyapi", "xhs_detail"): 0.02932 * USD_TO_CNY,
    ("anyapi", "xhs_comments"): 0.02932 * USD_TO_CNY,   # 标价 $0.01，换源时最多 $0.02932，按贵的记
    ("anyapi", "douyin_detail"): 0.001 * USD_TO_CNY,
    ("anyapi", "douyin_comments"): 0.0012 * USD_TO_CNY,
    ("socialcrawl", "xhs_detail"): 5 * SC_CREDIT_CNY,
    ("socialcrawl", "xhs_comments"): 5 * 5 * SC_CREDIT_CNY,   # limit=5，一条 5 积分
    ("socialcrawl", "douyin_detail"): 10 * SC_CREDIT_CNY,
    ("socialcrawl", "douyin_comments"): 2 * SC_CREDIT_CNY,
    ("justoneapi", "xhs"): 0.0221 * USD_TO_CNY,
    ("justoneapi", "douyin"): 0.0148 * USD_TO_CNY,
}

WHATS = ("comments", "comments_latest", "detail", "detail_web")

_BARE_XHS_ID = re.compile(r"^[0-9a-f]{24}$")
# 主程序不认、这个脚本以前认的一种：.../item/<ID>（不带 discovery）。留着，免得原来能测的链接测不了。
_XHS_ITEM_ID = re.compile(r"/item/([0-9a-f]{24})")
# 帖子名字要进文件名：斜杠、反斜杠、Windows 不认的字符、开头的点都不行。
_UNSAFE_LABEL = re.compile(r'[/\\:*?"<>|\x00-\x1f]')
_LONG_TOKEN = re.compile(r"[A-Za-z0-9+/=_\-]{40,}")


@dataclass
class Post:
    platform: str          # xhs / douyin
    label: str
    given: str             # 原样给的链接或 ID
    post_id: str = ""      # 认出来的笔记 / 作品 ID（短链展开后）
    canonical: str = ""    # 拼出来的标准链接
    short: bool = False


@dataclass
class Call:
    vendor: str
    post: Post
    what: str
    method: str
    url: str
    headers: dict[str, str]
    body: Optional[dict[str, Any]] = None
    cost_cny: float = 0.0
    note: str = ""


@dataclass
class Result:
    call: Call
    status: int = 0
    seconds: float = 0.0
    payload: Any = None
    text: str = ""
    error: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------- 帖子

def _location(url: str) -> str:
    """短链只要第一跳的 Location，不跟到小红书 / 抖音的页面上去。"""
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args: Any, **kwargs: Any) -> None:  # noqa: D401
            return None

    opener = urllib.request.build_opener(NoRedirect)
    req = urllib.request.Request(url, headers={"User-Agent": UA}, method="GET")
    try:
        opener.open(req, timeout=30)
    except urllib.error.HTTPError as exc:
        if exc.code in (301, 302, 303, 307, 308):
            return exc.headers.get("Location", "")
    except Exception:  # noqa: BLE001 —— 展不开就当认不出 ID
        return ""
    return ""


def parse_post(platform: str, spec: str) -> Post:
    label, _, given = spec.partition("=")
    if not given:
        raise SystemExit(f"--{platform} 要写成 名字=链接：{spec!r}")
    label = label.strip()
    if not label or label.startswith(".") or _UNSAFE_LABEL.search(label):
        # 名字进文件名：带斜杠的要到付完钱、写文件时才报错，那份返回就丢了。发请求之前拦下。
        raise SystemExit(f"--{platform} 的名字 {label!r} 不能当文件名（不要斜杠、冒号、引号这些）")
    post = Post(platform, label, given.strip())
    target = post.given
    if platform == "xhs":
        if "xhslink." in target:
            post.short = True
            target = _location(target) or target
        item = _XHS_ITEM_ID.search(target)
        found = xhs_id_in_url(target) or (item.group(1) if item else None)
        if found:
            post.post_id = found
        elif _BARE_XHS_ID.match(target):
            post.post_id = target
        if post.post_id:
            post.canonical = f"https://www.xiaohongshu.com/explore/{post.post_id}"
    else:
        if "v.douyin.com" in target:
            post.short = True
            target = _location(target) or target
        found = douyin_id_in_url(target)
        if found:
            post.post_id = found
        elif target.isdigit():
            post.post_id = target
        if post.post_id:
            post.canonical = f"https://www.douyin.com/video/{post.post_id}"
    return post


# ---------------------------------------------------------------- 请求

def _key(vendor: str) -> str:
    return os.environ.get(KEY_ENV[vendor], "")


def _bearer(vendor: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {_key(vendor) or PLACEHOLDER}",
            "Accept": "application/json", "User-Agent": UA}


def _link(post: Post) -> str:
    """要链接的厂商：短链原样给（看它自己认不认）；带 xsec_token 的长链也原样给
    （EveryInfra 说要保留它），其余给标准链接。"""
    if post.short or "xsec_token=" in post.given:
        return post.given
    return post.canonical or post.given


def plan(vendor: str, post: Post, what: str) -> Optional[Call]:
    """这一家、这一篇、这一种调用怎么发；这一家没有这种调用就是 None。"""
    xhs = post.platform == "xhs"
    pid = post.post_id
    if what == "detail_web" and not (vendor == "tikhub" and xhs):
        return None   # 只有 TikHub 小红书有「网页那一代」的详情
    if vendor == "tikhub":
        base = "https://api.tikhub.io"
        price = PRICE_CNY[("tikhub", post.platform)]
        if xhs:
            ident = {"note_id": pid} if pid else {"share_text": post.given}
            if what == "detail_web":
                # 网页那一代的详情。2026-12-11 app_v2 详情整个 400 时它是好的；要 xsec_token，
                # 链接里带了就一起给，没带就给分享链接让它自己解析。
                token = urllib.parse.parse_qs(urllib.parse.urlparse(post.given).query).get("xsec_token")
                params = ({"note_id": pid, "xsec_token": token[0]} if pid and token
                          else {"share_text": post.given})
                return Call(vendor, post, what, "GET",
                            f"{base}/api/v1/xiaohongshu/web_v3/fetch_note_detail?{urllib.parse.urlencode(params)}",
                            _bearer(vendor), cost_cny=price)
            if what == "detail":
                path, params = "/api/v1/xiaohongshu/app_v2/get_image_note_detail", ident
            else:
                sort = "latest_v2" if what == "comments_latest" else "default"
                path = "/api/v1/xiaohongshu/app_v2/get_note_comments"
                params = {**ident, "index": 0, "sort_strategy": sort}
        else:
            if what == "comments_latest" or not pid:
                return None
            if what == "detail":
                path, params = "/api/v1/douyin/app/v3/fetch_one_video", {"aweme_id": pid}
            else:
                path, params = "/api/v1/douyin/app/v3/fetch_video_comments", {
                    "aweme_id": pid, "cursor": 0, "count": 20}
        return Call(vendor, post, what, "GET", f"{base}{path}?{urllib.parse.urlencode(params)}",
                    _bearer(vendor), cost_cny=price)

    if vendor == "everyinfra":
        price = PRICE_CNY[("everyinfra", post.platform)]
        params: dict[str, Any] = {"url": _link(post)}
        if xhs:
            action = "note" if what == "detail" else "comments"
            if what == "comments_latest":
                params["sort"] = "newest"
            elif what == "comments":
                params["sort"] = "default"
        else:
            if what == "comments_latest":
                return None
            action = "video" if what == "detail" else "comments"
        body = {"platform": "xiaohongshu" if xhs else "douyin", "action": action, "params": params}
        headers = {**_bearer(vendor), "Content-Type": "application/json"}
        return Call(vendor, post, what, "POST", "https://api.everyinfra.com/api/v1/social",
                    headers, body, cost_cny=price)

    if vendor == "anyapi":
        if what == "comments_latest":
            return None   # 没有排序参数
        if xhs:
            if not pid:
                return None
            sku = "rednote.note" if what == "detail" else "rednote.note_comments"
            body = {"noteId": pid}
            price = PRICE_CNY[("anyapi", "xhs_detail" if what == "detail" else "xhs_comments")]
        else:
            if what == "detail":
                sku, body = "douyin.video", {"url": _link(post)}
            else:
                if not pid:
                    return None
                sku, body = "douyin.video_comments", {"videoId": pid}
            price = PRICE_CNY[("anyapi", "douyin_detail" if what == "detail" else "douyin_comments")]
        headers = {**_bearer(vendor), "Content-Type": "application/json"}
        return Call(vendor, post, what, "POST", f"https://api.getanyapi.com/v1/run/{sku}",
                    headers, body, cost_cny=price)

    if vendor == "socialcrawl":
        base = "https://www.socialcrawl.dev/v1"
        plat = "xiaohongshu" if xhs else "douyin"
        # max_age_s=0：要现查的，不要它的缓存（缓存不收钱，可看不出帖子刚被藏）。
        params = {"url": _link(post), "max_age_s": 0}
        if what == "detail":
            path = f"/{plat}/post"
            price = PRICE_CNY[("socialcrawl", f"{post.platform}_detail")]
        else:
            if not xhs and what == "comments_latest":
                return None
            path = f"/{plat}/post/comments"
            # 按条收费（小红书一条 5 积分）：只要前 5 条，够看字段。
            params["limit"] = 5 if xhs else 2
            if xhs:
                params["sort"] = "latest" if what == "comments_latest" else "relevance"
                params["max_credits"] = 25
            price = PRICE_CNY[("socialcrawl", f"{post.platform}_comments")]
        return Call(vendor, post, what, "GET", f"{base}{path}?{urllib.parse.urlencode(params)}",
                    _bearer(vendor), cost_cny=price)

    if vendor == "justoneapi":
        token = _key(vendor)
        if not token:
            return None
        base = "https://api.justoneapi.com"
        price = PRICE_CNY[("justoneapi", post.platform)]
        if xhs:
            if not pid:
                return None
            if what == "detail":
                path, params = "/api/xiaohongshu/get-note-detail/v1", {"noteId": pid}
            else:
                path = "/api/xiaohongshu/get-note-comment/v2"
                params = {"noteId": pid, "sort": "latest" if what == "comments_latest" else "normal"}
        else:
            if what == "comments_latest" or not pid:
                return None
            if what == "detail":
                path, params = "/api/douyin/get-video-detail/v2", {"videoId": pid}
            else:
                path, params = "/api/douyin/get-video-comment/v1", {"awemeId": pid, "page": 1}
        params = {"token": token, **params}
        return Call(vendor, post, what, "GET", f"{base}{path}?{urllib.parse.urlencode(params)}",
                    {"Accept": "application/json", "User-Agent": UA}, cost_cny=price)
    raise ValueError(vendor)


def redact(text: str) -> str:
    for vendor in VENDORS:
        key = _key(vendor)
        if key and len(key) >= 6:
            text = text.replace(key, "***").replace(urllib.parse.quote(key, safe=""), "***")
    return _LONG_TOKEN.sub("«long-token»", text)


def send(call: Call) -> Result:
    data = json.dumps(call.body, ensure_ascii=False).encode() if call.body is not None else None
    req = urllib.request.Request(call.url, data=data, headers=call.headers, method=call.method)
    started = time.monotonic()
    result = Result(call)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            result.status = resp.status
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        result.status = exc.code
        raw = exc.read() or b""
    except Exception as exc:  # noqa: BLE001 —— 连不上也是一条要记的结果
        result.error = f"{type(exc).__name__}: {exc}"
        raw = b""
    result.seconds = round(time.monotonic() - started, 2)
    result.text = redact(raw.decode("utf-8", "replace"))
    try:
        result.payload = json.loads(result.text) if result.text else None
    except ValueError:
        result.payload = None
    return result


# ---------------------------------------------------------------- 看返回

def outline(value: Any, path: str = "$", out: Optional[list[str]] = None, depth: int = 0) -> list[str]:
    """每个 JSON 路径一行：路径、类型、第一个例子。列表只展开第一项。"""
    out = [] if out is None else out
    if depth > 9:
        return out
    if isinstance(value, dict):
        if not value:
            out.append(f"{path}  {{}}")
        for k, v in value.items():
            outline(v, f"{path}.{k}", out, depth + 1)
    elif isinstance(value, list):
        out.append(f"{path}  list[{len(value)}]")
        if value:
            outline(value[0], f"{path}[0]", out, depth + 1)
    else:
        example = json.dumps(value, ensure_ascii=False)
        if len(example) > 80:
            example = example[:77] + "…"
        out.append(f"{path}  {type(value).__name__}  {example}")
    return out


_COUNT_KEYS = ("comment_count", "comments_count", "commentCount", "comment_total",
               "item_comment_total", "post_comment_count", "total")
_TEXT_KEYS = ("content", "text")
# 不是「这一页的评论」的数组：标签（置顶评论的 show_tags_v2 里两个对象都带 text）、
# 楼中楼（挂在某一条评论底下的回复）。算进去会把「这一页几条」数错。
_NOT_COMMENT_LISTS = frozenset({
    "show_tags", "show_tags_v2", "comment_tags", "tags", "at_users", "mentioned_users",
    "sub_comments", "reply_comments", "replies", "reply_comment", "children", "images",
    "pictures", "image_list", "text_extra",
})


def _walk(value: Any):
    if isinstance(value, dict):
        yield value
        for v in value.values():
            yield from _walk(v)
    elif isinstance(value, list):
        for v in value:
            yield from _walk(v)


def _comment_lists(payload: Any) -> list[list[dict]]:
    lists = []
    for node in _walk(payload):
        for key, v in node.items():
            if key in _NOT_COMMENT_LISTS:
                continue
            if (isinstance(v, list) and v and all(isinstance(i, dict) for i in v)
                    and any(any(k in i for k in _TEXT_KEYS) for i in v)):
                lists.append(v)
    if isinstance(payload, list) and payload and all(isinstance(i, dict) for i in payload):
        lists.append(payload)
    return lists


def _flags(payload: Any) -> dict[str, Any]:
    """置顶 / 作者本人 / IP 属地：按**值**数，不按键在不在数。

    EveryInfra 的评论行带着 `is_author` 键、值却全是 null（它自己说 null = 没拿到），
    只看键在不在会把「没拿到」当成「有」。"""
    pinned = author = author_null = author_liked = ip = ip_null = 0
    for node in _walk(payload):
        # 几个数组都收（和 xhsearch/providers.py 的 _tag_types 一样）：只取第一个非空的，
        # show_tags 里有作者、置顶在 show_tags_v2 里时会把置顶漏掉。
        tags = [t for key in ("show_tags", "show_tags_v2", "comment_tags")
                for t in (node.get(key) or []) if isinstance(t, (dict, str))]
        types = [t.get("type") if isinstance(t, dict) else t for t in tags]
        if "user_top" in types or node.get("is_pinned") is True or node.get("pinned") is True \
                or node.get("stick_position") == 1 or node.get("is_top") is True:
            pinned += 1
        if "is_author" in types or node.get("is_author") is True:
            author += 1
        elif "is_author" in node and node.get("is_author") is None:
            author_null += 1
        # 「作者赞过」是另一回事：读者的评论被作者点了赞，不是作者自己写的。单独数。
        if node.get("liked_by_author") is True:
            author_liked += 1
        if "ip_location" in node:
            if node.get("ip_location"):
                ip += 1
            else:
                ip_null += 1
    out: dict[str, Any] = {}
    if pinned:
        out["置顶"] = pinned
    if author or author_null:
        out["作者本人"] = f"{author} 条为真" + (f"，{author_null} 条是 null（没拿到）" if author_null else "")
    if author_liked:
        out["作者赞过"] = author_liked
    if ip or ip_null:
        out["IP属地"] = f"{ip} 条有值" + (f"，{ip_null} 条为空" if ip_null else "")
    return out


def digest(result: Result) -> dict[str, Any]:
    """一眼能比的几项。拿不准的都说「没认出」，细看字段清单。"""
    payload = result.payload
    text = result.text
    out: dict[str, Any] = {"http": result.status, "秒": result.seconds}
    if result.error:
        out["连接"] = result.error
    if payload is None:
        out["返回"] = (text[:160] + "…") if len(text) > 160 else text
        return out
    counts = []
    for node in _walk(payload):
        for k in _COUNT_KEYS:
            if isinstance(node.get(k), (int, float)) and not isinstance(node.get(k), bool):
                counts.append(f"{k}={node[k]}")
    if counts:
        out["评论数字段"] = sorted(set(counts))[:4]
    lists = _comment_lists(payload)
    if lists:
        out["这一页评论条数"] = max(len(x) for x in lists)
    out.update(_flags(payload))
    # 帖子没了 / 看不到 / 出错时各家怎么说
    said = []
    for node in _walk(payload):
        for k in ("empty_reason", "reason", "found", "code", "message", "message_zh", "msg", "error",
                  "type", "model_type", "is_deleted", "is_private"):
            v = node.get(k)
            if isinstance(v, (str, int, bool)) and v not in ("", None) and k in node:
                if k == "type" and not isinstance(v, str):
                    continue
                said.append(f"{k}={str(v)[:60]}")
        if len(said) > 12:
            break
    if said:
        out["状态字段"] = said[:8]
    for k in ("billing", "costUsd", "credits_used", "cost"):
        for node in _walk(payload):
            if k in node:
                out["计费"] = f"{k}={json.dumps(node[k], ensure_ascii=False)[:80]}"
                break
        if "计费" in out:
            break
    return out


# ---------------------------------------------------------------- 主流程

def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--xhs", action="append", default=[], help="名字=小红书链接（可写多次）")
    ap.add_argument("--douyin", action="append", default=[], help="名字=抖音链接（可写多次）")
    ap.add_argument("--only", default=",".join(VENDORS), help="只测这几家，逗号分隔")
    ap.add_argument("--what", default="comments,detail",
                    help=f"测哪几种调用，逗号分隔（{', '.join(WHATS)}）")
    ap.add_argument("--latest-on", default="",
                    help="只在这几篇（名字，逗号分隔）上加测「最新」排序（会自动加上 comments_latest）")
    ap.add_argument("--out", default="vendor_probe", help="原始返回存到哪")
    ap.add_argument("--yes", action="store_true", help="真的发（会扣费）；不带只打计划")
    args = ap.parse_args(argv)

    vendors = [v.strip() for v in args.only.split(",") if v.strip()]
    unknown = [v for v in vendors if v not in VENDORS]
    if unknown:
        raise SystemExit(f"不认识的厂商：{unknown}，可选 {VENDORS}")
    whats = [w.strip() for w in args.what.split(",") if w.strip()]
    # 拼错的调用种类（比如 detial）不能放过去：plan() 认不出的会落到评论那一支，
    # 付了钱测的是评论，存下来却叫 detial，对比的证据就乱了。
    bad = [w for w in whats if w not in WHATS]
    if bad:
        raise SystemExit(f"不认识的调用种类：{bad}，可选 {WHATS}")
    latest_on = {x.strip() for x in args.latest_on.split(",") if x.strip()}
    if latest_on and "comments_latest" not in whats:
        whats.append("comments_latest")
    posts = [parse_post("xhs", s) for s in args.xhs] + [parse_post("douyin", s) for s in args.douyin]
    if not posts:
        raise SystemExit("至少给一篇：--xhs 名字=链接")
    # 同一平台两篇同名：存原始返回时会互相覆盖（文件名带平台，跨平台同名不冲突）。
    seen: set[tuple[str, str]] = set()
    for p in posts:
        if (p.platform, p.label) in seen:
            raise SystemExit(f"--{p.platform} 里有两篇都叫 {p.label!r}，换个名字")
        seen.add((p.platform, p.label))
    unknown_latest = latest_on - {p.label for p in posts}
    if unknown_latest:
        raise SystemExit(f"--latest-on 里这几篇没给链接：{sorted(unknown_latest)}")

    for p in posts:
        print(f"· {p.platform} {p.label}: id={p.post_id or '认不出'}{'（短链）' if p.short else ''}")

    calls: list[Call] = []
    for vendor in vendors:
        for post in posts:
            for what in whats:
                if what == "comments_latest" and latest_on and post.label not in latest_on:
                    continue
                call = plan(vendor, post, what)
                if call is not None:
                    calls.append(call)
        if vendor == "justoneapi" and not _key(vendor):
            print("· justoneapi：没设 JUSTONEAPI_TOKEN，跳过（它的 Key 在网址里，代理换不了）")

    total = sum(c.cost_cny for c in calls)
    print(f"\n计划 {len(calls)} 次调用，最多约 ¥{total:.2f}（失败不收费的家实际更少）")
    for c in calls:
        print(f"  {c.vendor:11} {c.post.label:8} {c.what:16} ≈¥{c.cost_cny:.3f}")
    if not calls:
        # 选的厂商都跳过了（比如 justoneapi 没 Key）、或者选的组合没有一家能测：什么都不发、不存。
        print("\n一次调用都没排上，什么都不发。")
        return 0
    if not args.yes:
        print("\n没带 --yes，只打计划。")
        return 0

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = []
    for c in calls:
        result = send(c)
        d = digest(result)
        folder = out_dir / c.vendor
        folder.mkdir(parents=True, exist_ok=True)
        stem = f"{c.post.platform}_{c.post.label}__{c.what}"
        body = (json.dumps(result.payload, ensure_ascii=False, indent=1)
                if result.payload is not None else result.text)
        (folder / f"{stem}.json").write_text(body, encoding="utf-8")
        if result.payload is not None:
            (folder / f"{stem}.fields.txt").write_text("\n".join(outline(result.payload)), encoding="utf-8")
        row = {"厂商": c.vendor, "平台": c.post.platform, "帖子": c.post.label, "调用": c.what, **d}
        summary.append(row)
        print(json.dumps(row, ensure_ascii=False))
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n原始返回和字段清单在 {out_dir}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
