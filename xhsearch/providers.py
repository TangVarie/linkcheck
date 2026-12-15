"""双通道：同一个业务逻辑，可以走 SocialDataX，也可以走 TikHub。

**这一层存在的唯一理由是把两家的响应差异挡在这里。**
`analyze.py` 只认一种形状的字典，两家的原始响应都在这里归一化成那一种。
换供应商、加供应商，都不该让判定逻辑改一行。

    build(...)  → Request   组包（两家一个用 POST+JSON，一个用 GET+query）
    parse(...)  → Ok | Err  解包 + 归一化 + 错误分类

归一化后的形状（就是 SocialDataX 的原生形状，因为 analyze 是照它写的）：

    评论页  {"items": [{content, like_count, is_pinned, is_author_comment,
                        ip_location, author,
                        replies: [同形状的条目], reply_count, replies_more,
                        author_ids}],
             "comment_count": int|None, "top_level_comment_count": int|None}
            （replies / reply_count / replies_more 只有 TikHub 那一路给：一级评论
            下面跟着露出来的楼中楼，见 _xhs_comment_items / _douyin_comment_items；
            author_ids 只有抖音给，抖音评论没有作者标记，贴主靠账号 ID 认）
    楼中楼  {"items": [同形状的条目]}（TikHub，Settings.reply_pages_per_post）

    ⚠️ **通道能力由 `_capabilities` 声明**（见 XHS_COMMENT_CAPABILITIES）：小红书
    评论页的响应里要带上它，说清这一家的 `is_pinned` / `is_author_comment`
    值可不可信。这件事**不能**留给 analyze 从响应里推断——推断只认得出
    「这家不说话」，认不出「这家说了假话」，而后者是实测到的真实形态。

    `is_pinned` 和 `is_author_comment` 这两个键的有无仍然是个兜底信号：会报的
    通道对**每一条**评论都写上（True / False 都写，照 _xhs_comment_items 的
    写法），一条都不写 = 这家不报。没有 `_capabilities` 时 analyze 退回看它。
    两个维度的处置不同、都在 analyze 那边：

    * 置顶不报 → 「置顶状态」那一列**完全不碰**（和抖音一个待遇）
    * 作者不报 → 负面判定**照常出结论**（漏掉真负面更糟），但诊断信息里
      说明「自家账号的回复这一轮没被排除」

    SocialDataX 走的是原样透传，所以它报不报由它的**真实**响应说了算——
    而那一侧至今一次真实调用都没发过（见 docs/供应商对比.md 开头的警告）。
    新接一家通道时，要么保证这两个键恒定写，要么就让它缺着——
    **唯独不能补一个假的 False**，那等于让一家看不见的通道去证明
    「置顶没了」「这条不是自家回的」。
    详情    {"like_count", "collect_count", "share_count", "comment_count",
             "_censored": bool|None, "_post_author_ids": [str]（抖音：发视频的账号）}

以下全部是 2026-08 用真 Key 实测得到的，不是读文档推的：

* TikHub 的小红书评论接口**有置顶标记**，但不叫 `is_pinned`——
  在 `show_tags_v2` 里，形如 `{"type": "user_top", "text": "Pinned"}`。
  作者本人的评论是 `{"type": "is_author"}`。
  ⚠️ 认 `type` 不要认 `text`：`text` 实测返回的是英文 "Pinned"/"Author"。
* TikHub 的评论接口对**不存在的笔记**返回 HTTP 200 + `code:0` + `success:true`，
  评论列表为空、`comment_count` 为 0 —— 和「一条真实存在但零评论的笔记」
  长得几乎一样。唯二的区别是 `user_id` 为空串、`all_sort_strategies` 为空数组。
  这是启发式判断，不是厂商契约，所以只当**嫌疑**，交给两击定罪去确认。
  里层 `success` 不是 true（或 `code` 不是成功码）时不认空壳、也不认 detail 的
  `data: []`：那是这一次没查成（`inner_error`，刷新失败），见 _tikhub_refused。
* 真正干净的死亡信号在 detail 接口：小红书 `data` 直接是 `[]`；
  抖音 `aweme_detail` 为 null 且 `filter_list` 里带着那条 aweme_id。
  这两个是确定性的，可以一次定罪。
* TikHub 的错误响应会把**你提交的 API Key 原样回显**在 message 里。
  错误文案会被写进飞书的诊断列，所以 `_redact()` 必须在落库前把它抹掉。
* TikHub 挂在 Cloudflare 后面，**不带浏览器 UA 会被判成机器人**
  （HTTP 403 / error_code 1010 browser_signature_banned），连业务层都到不了。
* 大陆网络必须用 `api.tikhub.dev`，`api.tikhub.io` 被墙。
"""

from __future__ import annotations

import json
import re
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, Callable, Optional

# 直接导名字，不要 `from . import protocol`（历史习惯：这份代码曾被打包成
# 扁平单文件粘进扣子，模块前缀在那种命名空间里会 NameError；打包路径已
# 退役，写法保留——零成本，还省了模块前缀噪音）。
from . import transport
from .links import is_xhs_url, xhs_id_in_url, xhs_token_in_url
from .protocol import Err, Failure, Ok, Result, build_body, endpoint, headers, parse_response  # noqa: E501

SOCIALDATAX = "socialdatax"
TIKHUB = "tikhub"
BUDGET_EXCEEDED_CODE = "budget_exceeded"

# 评论排序：抽象名（rows.SORT_*）→ 两家各自的参数值。
TIKHUB_SORTS = {"default": "default", "latest": "latest_v2"}
SDX_SORTS = {"default": "default", "latest": "time_descending"}

# 每家通道在**小红书评论页**上，哪几个维度的值可信。
#
# ⚠️ 这不是「响应里有没有这个字段」。能力必须由通道**声明**，不能从响应里推断，
# 因为推断只认得出「这家不说话」，认不出「这家说了假话」——而后者正是实测到的：
#
#   2026-09-21，同一条笔记、同一条 comment_id `6aa749520000000000000004`：
#     TikHub       show_tags_v2: [{"type": "user_top", "text": "Pinned"}]   ← 置顶
#     SocialDataX  "is_pinned": false                                        ← 说没置顶
#   整页 10 条，SocialDataX 的 is_pinned 全是 false。字段在、值是错的。
#
# 后果不是少一列数据，是**假告警**：那一轮「置顶状态」会从「置顶成功」被刷成
# 「置顶掉了」，运营对着一屋子好好的置顶去补置顶。所以 SocialDataX 在验收通过
# 之前一律不获准对置顶下结论（和抖音一个待遇：那一列完全不碰）。
#
# author 那一格是**未验**，不是已证错：这次实测里两家的 is_author_comment 都是
# 全 false，但作者的回复全在楼中楼（sub_comments）里、第一页一条都没有，所以
# 这一轮分不出对错。同一家已经在另一个字段上给过错值，在拿到反证之前按不可信
# 算——代价只是负面判定多一句「自家回复没被排除」的提醒，比静默误报便宜得多。
# blue_words：评论正文里的蓝词标记 `#词[搜索高亮]#` 还在不在。同一次实测
# （2026-09-21）里，同一条评论 TikHub 给 `#SPX[搜索高亮]#`、SocialDataX
# 给光秃秃的 `SPX` —— 它把上游的富文本标记归一化掉了。
# 这一维也进判定：通道声明不报时那一轮整个不扫蓝词（analyze.Snapshot.
# blue_words_reported）——不然爆贴/大爆那一次复扫会被记成「扫过了、没有新词」，
# 从此不再扫。面板也拿它说清「降到备胎之后到底丢了什么」，不在那边再硬编一份清单。
XHS_COMMENT_CAPABILITIES: dict[str, dict[str, bool]] = {
    TIKHUB: {"pinned": True, "author": True, "blue_words": True},
    SOCIALDATAX: {"pinned": False, "author": False, "blue_words": False},
}

# TikHub 有两个同功能的域名，**按你的服务器在哪选**（对方文档要求「请勿跨区使用」）：
#   api.tikhub.dev   境内可直连（api.tikhub.io 在大陆被防火墙拦截）
#   api.tikhub.io    主域名，境外服务器（Railway / GitHub Actions）用这个
# 默认取 .dev：它两边都通（境外也实测可用），配错了最多是慢一点，不会不通。
# 跑在境外就设环境变量 TIKHUB_BASE=https://api.tikhub.io。
TIKHUB_BASE = "https://api.tikhub.dev"

# 允许把 Authorization 头发过去的主机。改 base 等于改「API Key 发到哪台机器」，
# 一个拼错的域名或一个 http:// 就是把生产 Key 明文送给别人。
TIKHUB_ALLOWED_HOSTS = frozenset({"api.tikhub.dev", "api.tikhub.io"})


class EndpointRejected(ValueError):
    """给定的接入地址不安全，拒绝使用。"""


def set_tikhub_base(url: str, *, allow_unsafe: bool = False) -> None:
    """改 TikHub 的接入域名。

    做成函数而不是在这里读环境变量：宿主（cli.py）负责从环境里读，
    库代码保持与运行环境无关（历史上也因此能整段粘进无环境变量的运行时）。

    只接受 HTTPS + 白名单主机。真要指到自建代理/测试端点，
    调用方显式传 allow_unsafe=True（cli 里对应
    ALLOW_UNSAFE_ENDPOINT_OVERRIDE=1，并且会打印醒目告警）。
    """
    global TIKHUB_BASE
    cleaned = (url or "").strip().rstrip("/")
    if not cleaned:
        return
    parsed = urllib.parse.urlsplit(cleaned)
    host = (parsed.hostname or "").lower()
    if not allow_unsafe:
        if parsed.scheme != "https":
            raise EndpointRejected(
                f"TIKHUB_BASE 必须是 https://（当前 {cleaned!r}）——"
                "明文 HTTP 等于把 API Key 摊在网络上")
        if host not in TIKHUB_ALLOWED_HOSTS:
            raise EndpointRejected(
                f"TIKHUB_BASE 的主机 {host!r} 不在白名单里"
                f"（可选：{'、'.join(sorted(TIKHUB_ALLOWED_HOSTS))}）。"
                "确实要指向别的端点就设 ALLOW_UNSAFE_ENDPOINT_OVERRIDE=1")
    TIKHUB_BASE = cleaned

# Cloudflare 会按 UA 拦截，裸的 Python-urllib/3.x 直接 403。
# 定义在 transport 里：余额那条路（balance.py）故意不 import providers，
# 两边各写一份字符串的结果就是它漏了 UA、被 Cloudflare 403 挡了一整天。
_BROWSER_UA = transport.BROWSER_UA

TIKHUB_PATHS = {
    ("xhs", "comments"): "/api/v1/xiaohongshu/app_v2/get_note_comments",
    # 图文接口对视频笔记同样返回完整互动数据（只是没有播放地址，我们不需要），
    # 所以两种笔记共用一个端点，不必先判类型再选接口。实测已确认。
    ("xhs", "detail"): "/api/v1/xiaohongshu/app_v2/get_image_note_detail",
    # 详情的「网页那一代」：只在上面那个 app_v2 详情没查成、又没扣钱时，runner._call 拿它补一次
    # （运营定的顺序：app_v2 → web_v3 → 都不行再提示要不要开 SocialDataX 备用通道）。
    # 同价 $0.010，但 allow_free_credit=0（不能吃每日免费额度）。2026-12-11 实测：
    # app_v2 详情对所有帖都回 HTTP 400 的那天它是好的；公开 / 私密 / 删除三种分得开
    # （code 0 / -510001「当前内容无法展示」/ -510000「笔记不存在」，见 docs/供应商对比.md 8.4）。
    # 光给笔记 ID 不行：要么 note_id + xsec_token，要么分享链接（share_text），
    # 不然回 300031「未传 xsec_token」照扣钱——所以 can_handle 先挡。
    ("xhs", "detail_web"): "/api/v1/xiaohongshu/web_v3/fetch_note_detail",
    # 楼中楼：某条一级评论下面的回复（第一页）。和评论接口同价（$0.010、
    # allow_discount=0），对方文档同样写着「传错评论 ID 也正常计费」。
    # 只在 Settings.reply_pages_per_post 开了的表上用，要展开哪几条见 runner。
    ("xhs", "replies"): "/api/v1/xiaohongshu/app_v2/get_note_sub_comments",
    ("douyin", "comments"): "/api/v1/douyin/app/v3/fetch_video_comments",
    # 抖音楼中楼：$0.001、allow_discount=1，和抖音评论接口同价。参数是 item_id（不是 aweme_id）。
    ("douyin", "replies"): "/api/v1/douyin/app/v3/fetch_video_comment_replies",
    ("douyin", "detail"): "/api/v1/douyin/app/v3/fetch_one_video",
    # 按关键词搜笔记（2026-11-16 加，只给「搜索可见」试跑用，见 visibility.py）。
    # **巡查不走这一条**：rows.plan_calls 从不排它，只有人亲手起的试跑会发
    # （面板「搜索可见试跑」那一栏，或 `cli.py search-trial`）。
    # 对方计价表里小红书搜笔记有七个端点，只有这一个在公开 OpenAPI 里；另外六个
    # 只挂在计价表上——和上面那三个 404 的打折端点是同一种情况，别换。
    ("xhs", "search"): "/api/v1/xiaohongshu/app_v2/search_notes",
}

# 抽象的用途名（rows.PURPOSE_REPLIES 是同一个字符串；providers 不反过来 import rows）。
REPLIES = "replies"
# 小红书详情的网页那一代（见 TIKHUB_PATHS）。rows 从不排它，只有 runner._call 在 app_v2
# 详情没查成时临时换成它发一次。
DETAIL_WEB = "detail_web"
# 小红书调用参数里给网页详情用的那条链接（分享短链或带 xsec_token 的长链，links.xhs_share_url）。
# 只有网页详情读它；别的端点、别的厂商都不用，指纹（rows.share_key）也不算它。
SHARE_URL = "share_url"
# TikHub 小红书评论接口回空壳（无作者、无排序策略、无评论）时的错误码：启发式死讯。
# runner._confirm_gone 认这个码，当场拿 detail 确认。
EMPTY_SHELL = "empty_shell"
# 评论接口回空壳、detail 也查不到（data 为 []）：两个接口都说没了。runner._confirm_gone
# 产出这个码，当场判「已失效」，而且熔断不拦它（见 runner._breaker_exempt）。
SHELL_NO_NOTE = "shell_no_note"
SEARCH = "search"

# 搜索排序：抽象名（和评论排序同一对名字）→ TikHub 的 sort_type。
# general = 综合（App 里默认那一种），time_descending = 最新。
TIKHUB_SEARCH_SORTS = {"default": "general", "latest": "time_descending"}

# 单价（元/次）。TikHub 的数字来自它自己公开免鉴权的计价接口
# https://api.tikhub.dev/api/v1/tikhub/user/get_all_endpoints_info
# ⚠️ 小红书那两个端点 allow_discount=0，走量折扣对它们不生效。
#
# 别再查第二遍了（2026-08-25 已经查过）：小红书 92 个端点里能吃折扣的只有
# 3 个（web/sign、web/get_note_info_v5、web/get_note_id_and_xsec_token，都是
# $0.001），看着像是能把 detail 成本砍到十分之一——**但这三个实测全部 404**，
# api.tikhub.io 和 .dev 两台都试过。它们在计价表里挂着，不在公开 OpenAPI 里，
# 服务器上也没有。抓评论的 10 个端点（web/web_v2/web_v3/app/app_v2 五代）
# 则一律 $0.010 且 allow_discount=0，换哪一代都一样贵。
# 判据是 401 和 404 的区别，用假 key 就能免费验：路由在会先过鉴权返回 401，
# 路由不在直接 404。工具见 tools/probe_endpoint.py。
#
# 抖音那边相反：fetch_video_comments 是 allow_discount=1，评论调用能打折。
#
# 价格和汇率**会变**，而「预计花费」一旦不可信就等于没有。所以：
# 1. 这里的数字带一个核对日期，看到就知道它有多旧；
# 2. 部署方可以用环境变量覆盖（见 cli._apply_pricing_overrides），
#    不必改代码重新发版。
PRICING_CHECKED_ON = "2026-08-24"
_USD_TO_CNY = 7.2
TIKHUB_USD = {"xhs": 0.010, "douyin": 0.001}
# 搜笔记那个端点的单价（美元/次，一次 = 一页结果）。和评论接口同价，但它是计价表里
# 单独的一行，所以单独记、单独带核对日期：allow_discount=0，每日免费额度不能用。
# 一次失败的搜索收不收钱**没验过**（另一个仓库见过 HTTP 400 的搜索页，没对过账），
# 试跑、日检按「发出去就算花了」记（visibility.State）；只有 HTTP 400 的回答里 TikHub
# 自己写明不扣费的那一次不记钱（visibility.not_charged，2026-12-09 加），次数照算。
TIKHUB_SEARCH_USD = 0.010
SEARCH_PRICING_CHECKED_ON = "2026-11-16"
SOCIALDATAX_YUAN = 0.10   # 10 积分 × ¥0.01，全平台统一价


def usd_to_cny() -> float:
    """当前汇率。给面板折算 TikHub 余额用——那边不该去读私有变量。"""
    return _USD_TO_CNY


def set_pricing(*, usd_to_cny: Optional[float] = None,
                tikhub_usd: Optional[dict[str, float]] = None,
                socialdatax_yuan: Optional[float] = None) -> None:
    """覆盖计价参数。只接受有限正数——一个 0 或 NaN 会让预算闸门直接失效。"""
    global _USD_TO_CNY, SOCIALDATAX_YUAN

    def _positive(value: Any, label: str) -> float:
        number = float(value)
        if not (number > 0) or number in (float("inf"),):
            raise ValueError(f"{label} 必须是正的有限数字，当前 {value!r}")
        return number

    if usd_to_cny is not None:
        _USD_TO_CNY = _positive(usd_to_cny, "汇率")
    if socialdatax_yuan is not None:
        SOCIALDATAX_YUAN = _positive(socialdatax_yuan, "SocialDataX 单价")
    for platform, price in (tikhub_usd or {}).items():
        TIKHUB_USD[platform] = _positive(price, f"TikHub {platform} 单价")


_SAFE = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.~"
)


def _quote(value: Any) -> str:
    """百分号编码。刻意不用 urllib.parse（历史原因：曾要粘进禁用 http.client
    的扣子运行时，urllib 可用范围没有保证）。六行的编码器没有维护负担，
    保留它避免无谓改动。"""
    out = []
    for byte in str(value).encode("utf-8"):
        char = chr(byte)
        out.append(char if char in _SAFE else f"%{byte:02X}")
    return "".join(out)


def _query(params: dict[str, Any]) -> str:
    return "&".join(f"{_quote(k)}={_quote(v)}" for k, v in params.items())


@dataclass
class Request:
    method: str
    url: str
    headers: dict[str, str]
    body: str = ""


def _handles_everything(platform: str, purpose: str, arguments: dict[str, Any]) -> bool:
    return True


def _sdx_can_handle(platform: str, purpose: str, arguments: dict[str, Any]) -> bool:
    """SocialDataX 不接楼中楼：它那边一次真实调用都还没发过（docs/供应商对比.md），
    楼中楼的字段更没人见过。降到它那一轮就不展开，由 runner 说一声。
    搜索也不接：它有搜索端点，只在日检显式选择时使用，不在一次排名中途换源。"""
    return purpose not in (REPLIES, SEARCH, DETAIL_WEB)


def _tikhub_can_handle(platform: str, purpose: str, arguments: dict[str, Any]) -> bool:
    """TikHub 吃不吃这种参数形态。

    抖音的图文和视频共用同一对端点（aweme 本来就两种都算），**形态无关**；
    但这对端点只收数字 aweme_id，不收链接——OpenAPI 写明 aweme_id 是「作品id」，
    解析分享链接是另外的端点。把 v.douyin.com 短链塞进 aweme_id 必然失败，
    还会被归一化成 GONE 嫌疑：两轮之后一条活着的内容就被标成「已失效」，钱照扣。
    所以这种行让 TikHub 直接让位给吃链接的 SocialDataX。

    开跑时 runner 会先用 shortlink.py 把短链免费展开成 aweme_id（跟一次 302），
    展开成功的行到这里已经是 ID 形态、照走 TikHub；这个判据管的是**展不开**的
    那些（短链过期、落地页改版、网络抖动）。
    小红书不受影响：share_text 参数长链短链分享文案都吃（实测）。
    """
    if (platform, purpose) not in TIKHUB_PATHS:
        return False
    if purpose == DETAIL_WEB:
        return _web_detail_params(arguments) is not None
    if purpose == SEARCH:
        return bool(str(arguments.get("keyword") or "").strip())
    if platform == "douyin" and not arguments.get("aweme_id"):
        return False
    return True


@dataclass
class Provider:
    name: str
    label: str
    build: Callable[[str, str, str, dict[str, Any]], Request]
    parse: Callable[..., Result]
    yuan_per_call: Callable[[str, str], float]
    # 「查不到内容」这种业务失败，这家收不收钱。
    #
    # TikHub：**收**。它自己的接口文档写着「传入错误或不存在的笔记ID……
    # 该请求同样会正常计费扣费」，实测余额确实少了 $0.01。
    # SocialDataX：**未知**，只有蒲公英那组工具明文写了失败不扣费。
    # 这里保守当作不收——宁可少报一点点备胎的钱，也不要凭猜测把账单虚高，
    # 一个天天虚报成本的监控没人会信。验完见 docs/待验证清单.md 第 6 项。
    bills_failed_lookups: bool = False
    # 这家能不能处理这种（平台, 用途, 参数）组合。挑通道时先过这一关，
    # 免得把请求发给一个注定报错的端点——白花钱还可能把行判成失效。
    can_handle: Callable[[str, str, dict[str, Any]], bool] = _handles_everything


# =============================================================================
#  SocialDataX：原样透传，因为 analyze 就是照它的字段写的
# =============================================================================


def _sdx_build(api_key: str, platform: str, purpose: str, arguments: dict[str, Any]) -> Request:
    args = dict(arguments)
    args.pop(SHARE_URL, None)   # 只给 TikHub 网页详情用，不往 SocialDataX 的请求体里塞
    if platform == "xhs" and purpose == SEARCH:
        # 日检显式选用，不加入巡查的自动降级列表。续页只认前一页的不透明令牌。
        body = {"keyword": args["keyword"], "sort_type": TIKHUB_SEARCH_SORTS[args["sort"]]}
        if args.get("page_token"):
            body["page_token"] = args["page_token"]
        return Request("POST", endpoint(platform, purpose), headers(api_key), build_body(body))
    # 抽象参数 → SocialDataX 的参数名
    if platform == "xhs" and purpose == "comments":
        sort = args.pop("sort", "default")
        # 规范里的枚举是 default / time_descending / like_count_descending
        # （docs/待验证清单.md「数据能力」）。
        args["sort_type"] = SDX_SORTS.get(sort, sort)
    else:
        args.pop("sort", None)
    if "url" in args and platform == "xhs":
        args["note_url"] = args.pop("url")
    return Request(
        "POST",
        endpoint(platform, purpose),
        headers(api_key),
        build_body(args),
    )


def _has_number(data: dict[str, Any], *keys: str) -> bool:
    return any(isinstance(data.get(k), (int, float)) and not isinstance(data.get(k), bool)
               for k in keys)


def _sdx_shape_error(platform: str, purpose: str, data: dict[str, Any]) -> Optional[str]:
    """成功响应的形状对不对。返回 None = 通过，返回字符串 = 哪里不对。

    ⚠️ 这道闸是**失败关闭**的，故意的。原来的写法是失败开放：任何
    HTTP<400、能解析成 dict、又没有 `code` 字段的 body 都被当成成功——
    网关返回 `{"message":"gateway fallback"}` 也算。后果不是「少一条数据」，
    而是这一行被记成巡查正常：死亡计数清零、最近检查时间推进、排队勾清掉，
    表上看起来一切正常，实际这一轮什么都没量到。
    """
    if purpose == "comments":
        # items 必须在，且必须是列表。空列表是合法的（真的零评论）。
        if not isinstance(data.get("items"), list):
            return "评论页响应里没有 items 列表"
        return None
    # detail：至少要有一个互动数字，否则这次调用没有任何业务价值。
    if not _has_number(data, "like_count", "collect_count", "share_count", "comment_count"):
        return "详情响应里一个互动数字都没有"
    return None


def _sdx_extract_next_page(data: dict[str, Any], *, api_key: str = "") -> Optional[dict[str, Any]]:
    """SocialDataX 评论页的下一页令牌（多翻页开关打开时才会被 runner 消费）。"""
    if data.get("has_more") not in (True, 1):
        return None
    tok = data.get("next_page_token")
    if isinstance(tok, str) and tok.strip() and not (api_key and api_key in tok):
        return {"page_token": tok.strip()}
    cur = data.get("cursor")
    if isinstance(cur, str) and cur.strip() and cur.strip() != "{}" and not (api_key and api_key in cur):
        return {"cursor": cur.strip()}
    if isinstance(cur, int) and not isinstance(cur, bool) and cur > 0:
        return {"cursor": cur}
    return None


def _tikhub_xhs_next_page(core: dict[str, Any]) -> Optional[dict[str, Any]]:
    """TikHub 小红书评论页的翻页游标（兼容 JSON 字符串、字典与不透明游标串；空 `{}` 视为无有效游标）。"""
    if core.get("has_more") is not True:
        return None
    raw = core.get("cursor")
    if isinstance(raw, dict):
        cur = str(raw.get("cursor") or "").strip()
        if not cur:
            return None
        idx = raw.get("index")
        out: dict[str, Any] = {"cursor": cur}
        if isinstance(idx, int) and not isinstance(idx, bool) and idx > 0:
            out["index"] = idx
        return out
    if isinstance(raw, str):
        text = raw.strip()
        if not text or text == "{}":
            return None
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
            except ValueError:
                return None
            if not isinstance(parsed, dict):
                return None
            cur = str(parsed.get("cursor") or "").strip()
            if not cur:
                return None
            idx = parsed.get("index")
            out = {"cursor": cur}
            if isinstance(idx, int) and not isinstance(idx, bool) and idx > 0:
                out["index"] = idx
            return out
        return {"cursor": text}
    return None


def _sdx_parse(platform: str, purpose: str, http_status: int, content_type: str,
               body: str, request_id: str = "", api_key: str = "") -> Result:
    result = parse_response(http_status, content_type, body, request_id)
    if not isinstance(result, Ok):
        if api_key and api_key in result.message:
            return Err(
                result.kind, result.code, _redact(result.message, api_key),
                http_status=result.http_status, request_id=result.request_id,
                definitive=result.definitive,
            )
        return result
    if platform == "xhs" and purpose == SEARCH:
        rows = result.data.get("items")
        token = result.data.get("next_page_token")
        if not isinstance(rows, list) or not isinstance(token, str) or (api_key and api_key in token):
            return Err(Failure.UNKNOWN, "search_shape", "搜索结果或分页字段异常", http_status=http_status)
        notes = []
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(row.get("note_id"), str)
                    or not row["note_id"].strip() or not isinstance(row.get("is_ad"), bool)):
                return Err(Failure.UNKNOWN, "search_shape", "搜索结果缺少笔记编号或广告标记", http_status=http_status)
            notes.append({"note_id": row["note_id"], "ad": row["is_ad"]})
        result.data = {"notes": notes, "items": len(notes), "page_token": token}
        return result
    problem = _sdx_shape_error(platform, purpose, result.data)
    if problem is None:
        # 声明这家在这一页上哪些维度可信。**必须在这里注入**，不能等 analyze
        # 去看字段在不在——它的 is_pinned 字段一直在，只是值是错的（见
        # XHS_COMMENT_CAPABILITIES 上面那段实测记录）。
        # 没登记就不注入，analyze 退回看键在不在：一家还没验过的新通道应该
        # 走兜底判据，而不是让整行解析炸在一个 KeyError 上。
        caps = XHS_COMMENT_CAPABILITIES.get(SOCIALDATAX)
        if platform == "xhs" and purpose == "comments" and caps is not None:
            result.data["_capabilities"] = caps
        if purpose == "comments":
            next_page = _sdx_extract_next_page(result.data, api_key=api_key)
            if next_page:
                result.data["_next_page"] = next_page
        return result
    # 形状不符：记成行级失败并把脱敏后的片段带上，方便对着 request_id 找厂商。
    #
    # 分类用 TRANSPORT 而不是 UNKNOWN，因为 Failure 决定的是「这次失败该怎么办」
    # 而不是「错在哪」：这是**这一家**的契约坏了，正确处置就是换另一家试试。
    # 归 UNKNOWN 的话它不在 FAILOVER_KINDS 里，配好的备胎一次都不会被尝试——
    # 主通道 schema 一漂移就是整轮全灭，而旁边有条好通道闲着，
    # 那正好否定了双通道存在的理由。
    snippet = _redact(json.dumps(result.data, ensure_ascii=False), api_key)[:300]
    return Err(
        Failure.TRANSPORT, "unexpected_shape",
        f"{platform}/{purpose} 的成功响应形状不对（{problem}）：{snippet}",
        http_status=http_status, request_id=result.request_id or request_id,
    )


# =============================================================================
#  TikHub：原始上游响应，需要归一化
# =============================================================================


def _web_detail_params(arguments: dict[str, Any]) -> Optional[dict[str, str]]:
    """网页详情（web_v3/fetch_note_detail）的参数；凑不出能用的返回 None。

    * 有笔记 ID、分享链接是带 xsec_token 的长链 → note_id + xsec_token（实测最稳）；
    * 分享链接是短链（或者长链却拿不到 ID）→ share_text，让它自己跟那一跳；
    * 只有笔记 ID → None：不带 token 它回 300031「未传 xsec_token」照扣钱，不发。
    """
    share = str(arguments.get(SHARE_URL) or "").strip()
    note_id = str(arguments.get("note_id") or "").strip()
    token = xhs_token_in_url(share) if share else None
    if share and token:
        note_id = note_id or (xhs_id_in_url(share) or "")
        if note_id:
            return {"note_id": note_id, "xsec_token": token}
    if share:
        return {"share_text": share}
    url = str(arguments.get("url") or "").strip()
    if url and is_xhs_url(url if "://" in url else "https://" + url):
        return {"share_text": url}
    return None


def _tikhub_build(api_key: str, platform: str, purpose: str, arguments: dict[str, Any]) -> Request:
    path = TIKHUB_PATHS.get((platform, purpose))
    if path is None:
        raise ValueError(f"TikHub 没有 {platform}/{purpose} 的端点")

    args = dict(arguments)
    params: dict[str, Any] = {}

    if platform == "xhs" and purpose == SEARCH:
        # 一次 = 一页结果。第 2 页起要把第 1 页给的 search_id / search_session_id
        # 原样传回去（对方 OpenAPI 的翻页说明）；别的参数（笔记类型、时间范围）
        # 一律不传，用对方的默认值——试跑要看的就是「什么都不筛」时排在哪。
        sort = args.get("sort", "default")
        params["keyword"] = str(args.get("keyword") or "").strip()
        params["page"] = max(1, int(args.get("page") or 1))
        params["sort_type"] = TIKHUB_SEARCH_SORTS.get(sort, sort)
        for name in ("search_id", "search_session_id"):
            if args.get(name):
                params[name] = args[name]
    elif platform == "xhs" and purpose == DETAIL_WEB:
        params.update(_web_detail_params(args) or {})
    elif platform == "xhs":
        if args.get("note_id"):
            params["note_id"] = args["note_id"]
        elif args.get("url"):
            # 分享链接走 share_text，长链短链都吃。
            params["share_text"] = args["url"]
        if purpose == "comments":
            if args.get("cursor"):
                params["cursor"] = str(args["cursor"]).strip()
                params["index"] = max(1, int(args.get("index") or 1))
            else:
                params["index"] = 0
            # 默认只取第一页（COMMENT_MAX_PAGES=1）；显式开启多翻页时才传 cursor 和递增的 index。
            # 「最新」那一页是 latest_v2（按时间倒序，对方 OpenAPI 的枚举）。
            sort = args.get("sort", "default")
            params["sort_strategy"] = TIKHUB_SORTS.get(sort, sort)
        elif purpose == REPLIES:
            # 只取第一页回复：首次请求 cursor 留空、index 传 1（对方 OpenAPI 原文）。
            # 露出来的那几条也会在这一页里再出现一次，按评论 ID 去重（analyze.negative_pool）。
            params["comment_id"] = args.get("comment_id") or ""
            params["index"] = 1
    elif purpose == REPLIES:
        # 抖音楼中楼那一页：作品 ID 叫 item_id；只取第一页（cursor=0），count 保持默认
        # （对方文档同样写着「请保持默认，否则会出现 BUG」）。
        params["item_id"] = args.get("aweme_id") or ""
        params["comment_id"] = args.get("comment_id") or ""
        params["cursor"] = 0
        params["count"] = 20
    else:
        if args.get("aweme_id"):
            params["aweme_id"] = args["aweme_id"]
        elif args.get("url"):
            params["aweme_id"] = args["url"]
        if purpose == "comments":
            params["cursor"] = max(0, int(args.get("cursor") or 0))
            # 对方文档明写「count 请保持默认，否则会出现 BUG」。
            params["count"] = 20

    return Request(
        "GET",
        f"{TIKHUB_BASE}{path}?{_query(params)}",
        {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "User-Agent": _BROWSER_UA,
        },
        "",
    )


def _redact(text: str, api_key: str) -> str:
    """把回显的 API Key 从错误文案里抹掉。

    TikHub 的 401 响应原文长这样：
        "无效的API令牌，您提交的API令牌为 <你的key>。..."
    这段文案会被 runner 写进飞书的诊断列。不抹掉就等于把 Key 贴在表里。
    """
    if api_key and len(api_key) >= 6:
        text = text.replace(api_key, "***")
        # 有些实现会截断后再回显，把前后缀也一起挡掉。
        text = text.replace(api_key[:8], "***").replace(api_key[-8:], "***")
    return text


_TIKHUB_HINTS: list[tuple[tuple[str, ...], Failure, bool]] = [
    (("余额", "充值", "insufficient", "balance"), Failure.QUOTA, True),
    (("令牌", "token", "unauthorized", "api key"), Failure.AUTH, True),
    (("频繁", "rate limit", "too many"), Failure.RATE_LIMIT, True),
]


def _tikhub_error(payload: dict[str, Any], http_status: int, api_key: str,
                  purpose: str = "") -> Err:
    # Cloudflare 的拦截长得完全不像 TikHub 的业务错误：没有 detail 信封，
    # 带的是 error_code / error_name / ray_id，而且 HTTP 是 403。
    # 403 默认会被归成 AUTH，那是错的——这不是 Key 的问题，是这条出口被拦了。
    # 归错的代价很大：AUTH 会把这个通道整轮标死，而它换个网络就好了。
    if payload.get("error_code") or payload.get("ray_id"):
        return Err(
            Failure.TRANSPORT,
            str(payload.get("error_code") or f"http_{http_status}"),
            f"被 Cloudflare 拦截（{payload.get('error_name') or payload.get('title') or '未知原因'}）"
            "：多半是 User-Agent 或出口 IP 的问题，不是 API Key 的问题",
            http_status=http_status,
            definitive=True,
        )

    # 成功和失败是两套信封：成功时 code/message 在顶层，失败时整个塞进 detail。
    envelope = payload.get("detail") if isinstance(payload.get("detail"), dict) else payload
    code = envelope.get("code", http_status)
    # 先脱敏再截断（反过来的话 Key 横跨截断边界时会有半截漏出去）。
    message = _redact(
        str(envelope.get("message_zh") or envelope.get("message")
            or json.dumps(payload, ensure_ascii=False)),
        api_key,
    )[:300]
    request_id = str(envelope.get("request_id") or "")

    # TikHub 没有公开的业务错误码表，只能按 HTTP 状态 + 文案归类。
    # 这一点比 SocialDataX 差：那边每个码的语义和「要不要重试」都是写在规范里的。
    haystack = message.lower()
    for needles, kind, definitive in _TIKHUB_HINTS:
        if any(n.lower() in haystack for n in needles):
            return Err(kind, str(code), message, http_status=http_status,
                       request_id=request_id, definitive=definitive)

    if http_status in (401, 403):
        kind, definitive = Failure.AUTH, True
    elif http_status == 402:
        kind, definitive = Failure.QUOTA, True
    elif http_status == 404:
        kind, definitive = Failure.GONE, False
    elif http_status == 429:
        kind, definitive = Failure.RATE_LIMIT, True
    elif http_status >= 500 or http_status == 0:
        kind, definitive = Failure.TRANSPORT, True
    elif http_status == 400 and purpose != SEARCH:
        # 2026-11-28 北京时间 07:36–13:11，TikHub 对**每一个**请求都回 400
        # 「请求失败，请重试……本次请求不会被扣费」。以前这里归 UNKNOWN（行级失败），
        # 它不在 FAILOVER_KINDS 里，配好的 SocialDataX 一次都没被尝试：五个半小时
        # 每一行都是「刷新失败」，备胎一分没花、一行没救。
        #
        # 单看一次 400 分不清是「参数它不认」（实测 note_id=zzzz 也回 400、不计费）
        # 还是「它自己那一步挂了」（这次事故、2026-10 它跟短链时好时坏）——但两种的
        # 正确处置一样：换一家试。TikHub 明说 400 不计费，换通道不会让这一次花两份钱。
        # 备胎开没开由运营在面板上定（standby.py）；没开时和以前一样，这一行
        # 「刷新失败」、原文写进诊断信息。
        #
        # 搜索不在内：搜索可见试跑只走 TikHub，没有备胎可换，而它的账本把
        # TRANSPORT 当「再试一次」——为一句分不清的 400 多记一笔账不值。
        kind, definitive = Failure.TRANSPORT, False
    else:
        kind, definitive = Failure.UNKNOWN, False

    return Err(kind, str(code), message, http_status=http_status,
               request_id=request_id, definitive=definitive)


def _tag_types(comment: dict[str, Any]) -> set[str]:
    """把 show_tags / show_tags_v2 里的 type 值收成一个集合。

    置顶 = "user_top"，作者 = "is_author"。实测 v1 的 show_tags 一直是空数组，
    标记全在 v2 里，但两个都收，免得哪天上游改回去。
    """
    out: set[str] = set()
    for key in ("show_tags", "show_tags_v2"):
        for tag in comment.get(key) or []:
            if isinstance(tag, dict) and tag.get("type"):
                out.add(str(tag["type"]))
            elif isinstance(tag, str):
                out.add(tag)
    return out


# TikHub 透传的是小红书 App 原始响应，IP 属地实测是英文（"Shanghai"、"Guizhou"）。
# 「评论区快照」是运营每天要扫的一列，中英混排读起来很别扭，所以在这里翻回中文。
# 查不到的原样保留——宁可显示 "Shanghai" 也别显示空白。
_CN_LOCATION = {
    "beijing": "北京", "tianjin": "天津", "shanghai": "上海", "chongqing": "重庆",
    "hebei": "河北", "shanxi": "山西", "liaoning": "辽宁", "jilin": "吉林",
    "heilongjiang": "黑龙江", "jiangsu": "江苏", "zhejiang": "浙江", "anhui": "安徽",
    "fujian": "福建", "jiangxi": "江西", "shandong": "山东", "henan": "河南",
    "hubei": "湖北", "hunan": "湖南", "guangdong": "广东", "hainan": "海南",
    "sichuan": "四川", "guizhou": "贵州", "yunnan": "云南", "shaanxi": "陕西",
    "gansu": "甘肃", "qinghai": "青海", "taiwan": "台湾",
    "inner mongolia": "内蒙古", "guangxi": "广西", "tibet": "西藏", "xizang": "西藏",
    "ningxia": "宁夏", "xinjiang": "新疆", "hong kong": "香港", "macao": "澳门",
    "macau": "澳门", "china": "中国",
}


def _cn_location(value: Any) -> str:
    text = str(value or "").strip()
    return _CN_LOCATION.get(text.lower(), text)


def _reply_count(value: Any) -> Optional[int]:
    """楼中楼条数。小红书 web 端给的是字符串（"3"），App 端是整数，两种都认。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _xhs_comment_items(comments: list[Any], *, with_replies: bool = True) -> list[dict[str, Any]]:
    """小红书评论条目 → 归一化形状。

    with_replies：一级评论下面**跟着露出来**的那几条楼中楼（原始的 `sub_comments`，
    App 里不用点「展开」就看得到的 1–3 条）也收进来，放在 `replies` 里，形状和
    一级评论一样。这一页本来就带着它们，不多花一分钱；以前全丢了，负面藏在别人
    评论下面的回复里时（TUGE，2026-11）一条都查不到。`reply_count` 是上游报的这条
    下面一共几条回复，比露出来的多 = 还有折叠的（要不要展开见 runner）。
    回复下面不再有楼中楼，只收一层。
    """
    items = []
    for c in comments:
        if not isinstance(c, dict):
            continue
        types = _tag_types(c)
        user = c.get("user") if isinstance(c.get("user"), dict) else {}
        if not user and isinstance(c.get("user_info"), dict):
            user = c["user_info"]
        item = {
            "content": c.get("content") or "",
            "comment_id": c.get("id") or c.get("comment_id") or "",
            "create_time": c.get("create_time") or c.get("timestamp"),
            "like_count": c.get("like_count") or 0,
            "is_pinned": "user_top" in types,
            "is_author_comment": "is_author" in types,
            # 实测返回的是英文地名（"Shanghai" / "Guizhou"），翻回中文，
            # 好让两家通道在「评论区快照」这一列里长得一样。
            "ip_location": _cn_location(c.get("ip_location")),
            "author": {"nickname": user.get("nickname") or ""},
        }
        if with_replies:
            subs = c.get("sub_comments")
            item["replies"] = (_xhs_comment_items(subs, with_replies=False)
                               if isinstance(subs, list) else [])
            item["reply_count"] = _reply_count(c.get("sub_comment_count"))
            item["replies_more"] = c.get("sub_comment_has_more") is True
        items.append(item)
    return items


def _douyin_user_ids(user: Any, *extra: Any) -> list[str]:
    """抖音账号的几个 ID（uid、sec_uid），认「是不是同一个人」用。哪个在就收哪个。"""
    user = user if isinstance(user, dict) else {}
    ids: list[str] = []
    for value in (user.get("uid"), user.get("sec_uid"), *extra):
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            continue
        text = str(value).strip()
        if text and text != "0" and text not in ids:
            ids.append(text)
    return ids


def _douyin_comment_items(comments: list[Any], *, with_replies: bool = True) -> list[dict[str, Any]]:
    """抖音评论条目 → 归一化形状。

    with_replies：一级评论下面跟着露出来的回复（原始的 `reply_comment`，实测多半是
    作者的回复）收进 `replies`，`reply_comment_total` 是这条下面一共几条回复。
    抖音评论**没有作者标记**，贴主的评论和回复靠账号 ID 对（`author_ids` 对
    detail 里的 `_post_author_ids`，见 analyze.by_post_author）。
    """
    items = []
    for c in comments:
        if not isinstance(c, dict):
            continue
        user = c.get("user") if isinstance(c.get("user"), dict) else {}
        item = {
            "content": c.get("text") or "",
            "comment_id": c.get("cid") or c.get("comment_id") or "",
            "create_time": c.get("create_time") or c.get("timestamp"),
            "like_count": c.get("digg_count") or 0,
            # 抖音一律不判置顶——接口里那个 label_type 的语义没验过，
            # 而错判置顶比不判置顶伤害大得多。见 config.CommentStatus。
            "is_pinned": False,
            "is_author_comment": False,
            "ip_location": _cn_location(c.get("ip_label")),
            "author": {"nickname": user.get("nickname") or ""},
            "author_ids": _douyin_user_ids(user),
        }
        if with_replies:
            subs = c.get("reply_comment")
            item["replies"] = (_douyin_comment_items(subs, with_replies=False)
                               if isinstance(subs, list) else [])
            item["reply_count"] = _reply_count(c.get("reply_comment_total"))
        items.append(item)
    return items


_XHS_NOTE_ID_CHARS = frozenset("0123456789abcdef")

# 搜索结果里「这一条是广告位」的几种写法。**没实测过**——TikHub 透传的是平台原文，
# 广告怎么标对方文档没写。这里只认键名或类型名里明摆着带 ad 的；认出来的不计入
# 自然排名。试跑报告会把一页里出现过的键名和类型名列出来，对着改这张表。
_SEARCH_AD_KEYS = ("ads_info", "ad_info", "is_ads", "is_ad", "ads", "ad")
_SEARCH_AD_TYPE_WORDS = frozenset({"ad", "ads", "advert", "advertisement"})


def is_ad_type(kind: Any) -> bool:
    """条目类型名看起来是不是广告（`ads`、`ad_card` 这种，按词认，不按子串）。
    2026-11-25 第一轮实测：广告条目的类型就叫 `ads`，里面没有认得出的笔记 ID。"""
    words = set(str(kind or "").lower().replace("_", " ").replace("-", " ").split())
    return bool(words & _SEARCH_AD_TYPE_WORDS)


def _is_xhs_note_id(value: Any) -> bool:
    return (isinstance(value, str) and len(value) == 24
            and all(ch in _XHS_NOTE_ID_CHARS for ch in value.lower()))


def _search_card(item: dict[str, Any]) -> dict[str, Any]:
    """app_v2 把笔记本体包在 `items[].note` 里（web 端是 `note_card`），两种都认，
    都不是就当它自己是笔记本体。"""
    for key in ("note", "note_card"):
        if isinstance(item.get(key), dict):
            return item[key]
    return item


# 排在前面的笔记留几样给人看（2026-11-25 负责人定的：要能打开的链接、标题、点赞数）。
# 字段名**没实测过**：第一轮只量了条目外层的键名（ads、model_type、note…），`note` 里面
# 长什么样没看过。下面几种常见叫法都认，认不到就空着；`note_keys` 把 `note` 里出现过的
# 键名（只有名字）带回去，对着改这张表。
_DETAIL_TITLE = ("title", "display_title", "name")
_DETAIL_COUNTS = {
    "liked": ("liked_count", "like_count", "likes"),
    "comments": ("comments_count", "comment_count"),
    "collected": ("collected_count", "collect_count"),
}
_XSEC_TOKEN = re.compile(r"^[A-Za-z0-9+/=_.\-]{8,200}$")
TITLE_MAX_CHARS = 60


def _present(holder: Any, names: tuple[str, ...]) -> Any:
    if not isinstance(holder, dict):
        return None
    for name in names:
        value = holder.get(name)
        if value is not None and value != "" and not isinstance(value, (dict, list, bool)):
            return value
    return None


def _search_details(item: dict[str, Any], card: dict[str, Any]) -> dict[str, str]:
    """一条笔记结果里给人看的几样 → {"title", "liked", "comments", "collected", "type",
    "token"}，没有的键不出现。全是字符串：点赞数对方可能给「1.2万」这种。"""
    out: dict[str, str] = {}
    title = _present(card, _DETAIL_TITLE)
    if title is not None:
        text = " ".join(str(title).split())[:TITLE_MAX_CHARS]
        if text:
            out["title"] = text
    interact = card.get("interact_info")
    for name, keys in _DETAIL_COUNTS.items():
        value = _present(card, keys)
        if value is None:
            value = _present(interact, keys)
        if value is not None:
            out[name] = str(value).strip()[:12]
    kind = _present(card, ("type",))
    if kind is not None:
        out["type"] = str(kind)[:20]
    token = _present(card, ("xsec_token",)) or _present(item, ("xsec_token",))
    if token is not None and _XSEC_TOKEN.match(str(token)):
        out["token"] = str(token)
    return out


def _search_item(item: Any) -> tuple[Optional[str], bool, str]:
    """搜索结果里的一条 →（笔记 ID 或 None, 像不像广告位, 类型名）。

    ID 认 `note_id` 或 `id`，必须是 24 位十六进制
    ——话题卡、搜索建议卡这些也有 id，但不是这个形状。
    """
    if not isinstance(item, dict):
        return None, False, "非对象"
    card = _search_card(item)
    kind = str(item.get("model_type") or card.get("model_type") or "")[:40]
    note_id = next((str(card[k]).lower() for k in ("note_id", "id")
                    if _is_xhs_note_id(card.get(k))), None)
    is_ad = is_ad_type(kind)
    for holder in (item, card):
        if any(holder.get(k) for k in _SEARCH_AD_KEYS):
            is_ad = True
    return note_id, is_ad, kind


SEARCH_SESSION_KEYS = ("search_id", "search_session_id")
# 翻页的两个值原来就找的那两层（从整个回答的最外层数起）：里层信封、里层的 data。
SEARCH_SESSION_USUAL = ("data", "data.data")
# 往深里找翻页的值、画「只有键名」的样子：最多往下几层，一个列表只看前几个。
SEARCH_PROBE_DEPTH = 5
SEARCH_PROBE_LIST = 5
# 「只有键名」的样子最多多少字（按 JSON 算）；超了就少画几层。
SEARCH_SHAPE_MAX_CHARS = 3000
# 一层最多列几个键，多出来的只记个数；整个样子最多画多少个节点（再大的回答也只花这么多工夫）。
SEARCH_SHAPE_KEYS = 40
SEARCH_SHAPE_NODES = 400
# 键名像个名字（字母或下划线开头、只有字母数字下划线、不太长）才照原样写，
# 带一长串十六进制或三位以上数字的（多半是拿 ID 当键）一律写成「<键>」。
_PLAIN_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,40}")
_ID_IN_KEY = re.compile(r"[0-9A-Fa-f]{8,}|[0-9]{3,}")
MASKED_KEY = "<键>"


def _session_value(value: Any) -> bool:
    return (isinstance(value, (str, int)) and not isinstance(value, bool)
            and value not in ("", 0))


def _key_name(key: Any) -> str:
    """键名 → 能写进报告的样子：像个名字的照写，别的（中文、带 ID 的、太长的）写成「<键>」。"""
    text = str(key)
    if _PLAIN_KEY.fullmatch(text) and not _ID_IN_KEY.search(text):
        return text
    return MASKED_KEY


def _join_path(parts: list[Any]) -> str:
    """[键名或下标] → 「data.data.items[0].note」这样的一串。最外层是空串。"""
    out = ""
    for part in parts:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += ("." if out else "") + part
    return out


def _find_session(root: Any) -> Optional[tuple[dict[str, Any], str]]:
    """在整个回答里一层一层往下找第一个 search_id 和 search_session_id **两个都有**的对象
    →（那个对象, 它在哪：键名和下标连成的一串）。先找浅的；最多往下 `SEARCH_PROBE_DEPTH` 层，
    列表只看前 `SEARCH_PROBE_LIST` 个。找不到是 None。
    只有一个的不算：深处单独一个 search_id 多半是结果里别的卡片自己带的，拿它翻页，
    对方不认就白花钱，而且第 1 页留着、这个值不会换，每次再跑都为第 2 页再付一次。"""
    level: list[tuple[Any, list[Any]]] = [(root, [])]
    for depth in range(SEARCH_PROBE_DEPTH + 1):
        below: list[tuple[Any, list[Any]]] = []
        for node, path in level:
            if isinstance(node, dict):
                if all(_session_value(node.get(k)) for k in SEARCH_SESSION_KEYS):
                    return node, _join_path(path)
                below.extend((v, path + [_key_name(k)]) for k, v in node.items()
                             if isinstance(v, (dict, list)))
            elif isinstance(node, list):
                below.extend((v, path + [i]) for i, v in enumerate(node[:SEARCH_PROBE_LIST])
                             if isinstance(v, (dict, list)))
        level = below
    return None


def _skeleton(node: Any, depth: int, left: list[int]) -> Any:
    """回答 → 只有键名的样子：值换成类型（字符串带长度），列表写成 {"list": 几个, "first": 第一个的样子}。
    **一个值都不留**。键名按 `_key_name` 处理；同一层被写成「<键>」的几个只画第一个，键名后面记个数。
    `left`：还能画几个节点，画完了里面的对象只写「dict(几个键)」。"""
    left[0] -= 1
    if isinstance(node, dict):
        if depth <= 0 or left[0] <= 0:
            return f"dict({len(node)})"
        out: dict[str, Any] = {}
        masked = skipped = 0
        for key, value in node.items():
            name = _key_name(key)
            if name == MASKED_KEY:
                masked += 1
                if masked > 1:
                    continue
            elif len(out) >= SEARCH_SHAPE_KEYS:
                skipped += 1
                continue
            out[name] = _skeleton(value, depth - 1, left)
        if masked > 1:
            out[f"{MASKED_KEY}×{masked}"] = out.pop(MASKED_KEY)
        if skipped:
            out["…"] = f"还有 {skipped} 个键"
        return out
    if isinstance(node, list):
        if depth <= 0 or left[0] <= 0 or not node:
            return {"list": len(node)}
        return {"list": len(node), "first": _skeleton(node[0], depth - 1, left)}
    if isinstance(node, bool):
        return "bool"
    if isinstance(node, str):
        return f"str({len(node)})"
    if isinstance(node, (int, float)) or node is None:
        return type(node).__name__
    return type(node).__name__[:20]


def key_skeleton(root: Any) -> Any:
    """`_skeleton`：往下第 `SEARCH_PROBE_DEPTH` 层（和找翻页的值一样深）的对象还列出键名；
    JSON 超过 `SEARCH_SHAPE_MAX_CHARS` 字就少画一层，直到装得下（最少只剩最外层的「dict(几个键)」）。"""
    for depth in range(SEARCH_PROBE_DEPTH + 1, -1, -1):
        shape = _skeleton(root, depth, [SEARCH_SHAPE_NODES])
        if len(json.dumps(shape, ensure_ascii=False)) <= SEARCH_SHAPE_MAX_CHARS:
            return shape
    return type(root).__name__


def _search_session(inner: dict[str, Any], core: dict[str, Any],
                    root: Optional[dict[str, Any]] = None) -> dict[str, str]:
    """翻页要回传的那两个值 → {"search_id", "search_session_id", "session_at"}
    （原来那两层有哪个给哪个；往深里找的，两个都有才算）。

    在哪一层对方没写（TikHub 的文档只说「传第一次搜索返回的 search_id 和 search_session_id」）。
    先找原来那两层（里层的 data、里层信封），每个值各找各的；都没有，再在整个回答里往深里找
    （`_find_session`：2026-12-09 试跑有两个新词的第 1 页三次都没在这两层给，另一个仓库 12-07
    也是 33 个第 1 页里 32 个这样），两个值得在同一个对象里都有才算，都从那个对象里拿。
    `session_at` 是找到的那一层（`SEARCH_SESSION_USUAL` 里的就是原来那两层），只有键名和下标。
    `root` 是整个回答（带外层信封）；不给就从里层信封算起。"""
    out: dict[str, str] = {}
    spot = ""
    for name in SEARCH_SESSION_KEYS:
        for holder, where in ((core, "data.data" if core is not inner else "data"),
                              (inner, "data")):
            value = holder.get(name)
            if _session_value(value):
                out[name] = str(value)
                spot = spot or where
                break
    # app_v2 在响应信封用 searchId/sessionId，续页请求仍是下划线参数。
    # 一对必须来自同一层，不能拿卡片或请求回显里的 sessionId 拼接。
    if len(out) < 2:
        for holder, where in ((inner, "data"), (core, "data.data")):
            if all(_session_value(holder.get(k)) for k in ("searchId", "sessionId")):
                return {"search_id": str(holder["searchId"]),
                        "search_session_id": str(holder["sessionId"]), "session_at": where}
    if out:
        out["session_at"] = spot
        return out
    found = _find_session(root if isinstance(root, dict) else {"data": inner})
    if found is not None:
        holder, where = found
        out.update((name, str(holder[name])) for name in SEARCH_SESSION_KEYS)
        out["session_at"] = where
    return out


def _tikhub_search(inner: dict[str, Any], http_status: int, request_id: str,
                   api_key: str, envelope: Optional[dict[str, Any]] = None) -> Result:
    """搜索那一页 → 归一化形状。留 ID、顺序、几个计数，和每条笔记给人看的几样
    （标题、赞评藏、图文还是视频、打开链接要带的 xsec_token；2026-11-25 加的）。
    作者、正文、图片一个字都不往外带：

        {"notes": [{"note_id", "ad": bool, "detail": {见 _search_details}}]
                  （按页面顺序，只有认得出笔记 ID 的；detail 一样都没认到就没有这个键）,
         "items": 这一页一共几条, "other_items": 认不出笔记 ID 的有几条,
         "model_types": {类型名: 条数}, "item_keys": [条目里出现过的键名],
         "note_keys": [笔记本体里出现过的键名],
         "search_id", "search_session_id"（没给就没有这两个键）,
         "session_at": 这两个值在哪一层找到的（见 `_search_session`；没找到就没有这个键）,
         "shape": 一个值都没找到、这一页又有笔记时，整个回答只有键名的样子（`key_skeleton`）}

    成功信封实测过的只有外层（另一个仓库在用同一个端点）：
    `{code: 200, data: {code: 0, success: true, data: {items: [...]}}}`。
    列表的键名对方没有公开的字段清单，几种常见叫法都认。
    """
    core = inner.get("data") if isinstance(inner.get("data"), dict) else inner
    raw_items = next((core[k] for k in ("items", "notes", "note_list")
                      if isinstance(core.get(k), list)), None)
    # 里层说没成功就是没成功，**不管带没带列表**：拒掉的搜索常常顺手带一个空的
    # `items: []`，当成「这一页一条都没有」就会被永久记成翻到底了、报成没搜到。
    if _tikhub_refused(inner):
        # HTTP 200、里层说没成功：上游拒了这一次搜索（关键词、会话过期……）。
        # 行级的事，不是这家的契约坏了。
        return Err(Failure.UNKNOWN, "search_refused",
                   "搜索接口里层报错："
                   + _redact(json.dumps(inner, ensure_ascii=False), api_key)[:200],
                   http_status=http_status, request_id=request_id)
    if raw_items is None:
        return Err(Failure.TRANSPORT, "unexpected_shape",
                   _redact(json.dumps(inner, ensure_ascii=False), api_key)[:300],
                   http_status=http_status, request_id=request_id)
    notes: list[dict[str, Any]] = []
    model_types: dict[str, int] = {}
    keys: set[str] = set()
    note_keys: set[str] = set()
    other = 0
    for item in raw_items:
        note_id, is_ad, kind = _search_item(item)
        model_types[kind or "（没写）"] = model_types.get(kind or "（没写）", 0) + 1
        if isinstance(item, dict):
            keys.update(str(k)[:40] for k in item)
        if note_id is None:
            other += 1
            continue
        card = _search_card(item)
        if card is not item:
            note_keys.update(str(k)[:40] for k in card)
        note: dict[str, Any] = {"note_id": note_id, "ad": is_ad}
        detail = _search_details(item, card)
        if detail:
            note["detail"] = detail
        notes.append(note)
    root = envelope if isinstance(envelope, dict) else {"data": inner}
    session = _search_session(inner, core, root)
    out = {
        "notes": notes,
        "items": len(raw_items),
        "other_items": other,
        "model_types": model_types,
        "item_keys": sorted(keys)[:60],
        "note_keys": sorted(note_keys)[:80],
        **session,
    }
    if notes and not session:
        # 有笔记、哪儿都没找到翻页的值：留一份只有键名的样子，下次好知道它们在哪（或者根本没给）。
        out["shape"] = key_skeleton(root)
    return Ok(out, request_id=request_id)


def _tikhub_refused(inner: dict[str, Any]) -> bool:
    """里层信封说没成功：`success` 明说 false，或者没说 true、`code` 也不是成功码。

    外层 HTTP 200 不代表这一次查成了。实测的成功信封是
    `{code: 200, data: {code: 0, success: true, data: ...}}`。
    """
    return (inner.get("success") is False
            or (inner.get("success") is not True
                and inner.get("code") not in (None, 0, 200, "0", "200")))


# 网页详情（web_v3/fetch_note_detail）里层 code 的实测含义（2026-12-11，真 Key）。
# 两个「看不到」都是死讯，和 app_v2 详情 `data: []` 那一支同一个归类（GONE、definitive）：
# app_v2 对私密和删除本来就是同一句「该笔记已被用户删除或隐藏」，下游按两击定罪走。
WEB_DETAIL_GONE = {
    -510000: ("no_note", "网页详情接口说笔记不存在（已删除）"),
    -510001: ("not_visible", "网页详情接口说当前内容无法展示（私密 / 仅自己可见，或被平台限制）"),
}
# 没带 xsec_token（或 token 不认）：这一次没查成，不是笔记的事。
# 同一个码还有另一句「当前笔记暂时无法浏览」：那是数据通道看不到这篇（RESTRICTED），不是 token 的事。
WEB_DETAIL_NO_TOKEN = 300031

# 详情接口说「这篇我这边看不到」、别人其实打得开的那一类（2026-12-14 实测，见 app_v2 详情那一支）：
# app_v2 回 model_type=error 占位「当前内容存在限制无法展示」，web_v3 回 300031「当前笔记暂时无法浏览」。
# 归 UNKNOWN：不打「风控中」、不算查不到、不换备胎、不算接口坏了，这一轮可见性算没查成。
RESTRICTED = "restricted"
RESTRICTED_MARKS = ("存在限制", "暂时无法浏览")
# 诊断里认这一类的那几个字：面板的待办（summary._todo_reasons）凭它出「数据通道看不到」。
# 只能是 RESTRICTED_TAIL 里的原话，改了这句要一起改。
RESTRICTED_MARK = "是数据通道那边看不到这篇"
RESTRICTED_TAIL = (f"：{RESTRICTED_MARK}，不代表别人打不开（2026-12-14 实测这样回的帖，"
                   "没登录也打得开），不算风控证据")


def _restricted_text(text: Any) -> bool:
    return isinstance(text, str) and any(mark in text for mark in RESTRICTED_MARKS)


def _int_text(value: Any) -> Optional[int]:
    """网页详情的互动数是字符串（"164"）；也可能是「1万+」这种，认不出就 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _tikhub_web_detail(inner: dict[str, Any], http_status: int, request_id: str,
                       api_key: str) -> Result:
    """网页详情的里层信封：`{ok, success, code, msg, data}`。

    * code 0 + success：`data.items[0].note_card` 是笔记本体，互动数在 `interact_info`；
    * -510000 / -510001：看不到（WEB_DETAIL_GONE）；
    * 300031「当前笔记暂时无法浏览」：数据通道看不到这篇、别人打得开 —— RESTRICTED（UNKNOWN），不算失效；
    * 300031 别的话（「未传 xsec_token」）：没带 / 不认 xsec_token —— UNKNOWN，不算失效；
    * 别的里层错误：UNKNOWN（行级、这一轮没查成）；形状不认识：TRANSPORT（协议漂移，
      和 app_v2 那一支的 unexpected_shape 同一个归类）。
    """
    code = inner.get("code")
    try:
        code_number = int(code)
    except (TypeError, ValueError):
        code_number = None
    if code_number in WEB_DETAIL_GONE:
        short, text = WEB_DETAIL_GONE[code_number]
        return Err(Failure.GONE, short, f"{text}（{inner.get('msg') or code}）",
                   http_status=http_status, request_id=request_id, definitive=True)
    if code_number == WEB_DETAIL_NO_TOKEN and _restricted_text(inner.get("msg")):
        return Err(Failure.UNKNOWN, RESTRICTED,
                   f"网页详情接口回「{str(inner.get('msg'))[:60]}」" + RESTRICTED_TAIL,
                   http_status=http_status, request_id=request_id)
    if code_number == WEB_DETAIL_NO_TOKEN:
        return Err(Failure.UNKNOWN, "no_xsec_token",
                   "网页详情接口要分享链接里的 xsec_token，这条链接的不认："
                   + str(inner.get("msg") or "")[:120],
                   http_status=http_status, request_id=request_id)
    if _tikhub_refused(inner):
        return Err(Failure.UNKNOWN, "inner_error",
                   "网页详情接口回了 HTTP 200，但里层报错，这一轮没取到（不算失效）："
                   + _redact(json.dumps(inner, ensure_ascii=False), api_key)[:200],
                   http_status=http_status, request_id=request_id)
    core = inner.get("data") if isinstance(inner.get("data"), dict) else {}
    items = core.get("items") if isinstance(core.get("items"), list) else []
    card = items[0].get("note_card") if items and isinstance(items[0], dict) else None
    if not isinstance(card, dict) or not isinstance(card.get("interact_info"), dict):
        return Err(Failure.TRANSPORT, "unexpected_shape",
                   _redact(json.dumps(inner, ensure_ascii=False), api_key)[:300],
                   http_status=http_status, request_id=request_id)
    counts = card["interact_info"]
    return Ok({
        "like_count": _int_text(counts.get("liked_count")),
        "collect_count": _int_text(counts.get("collected_count")),
        "share_count": _int_text(counts.get("share_count")),
        "comment_count": _int_text(counts.get("comment_count")),
    }, request_id=request_id)


def _tikhub_normalize(platform: str, purpose: str, payload: dict[str, Any],
                      http_status: int, request_id: str, api_key: str) -> Result:
    inner = payload.get("data")
    if not isinstance(inner, dict):
        # 先脱敏再截断：反过来的话，Key 恰好横跨截断边界时会有半截漏出去。
        # TRANSPORT（而不是 UNKNOWN）：成功信封里连 data 都没有 = 这家的契约坏了，
        # 该换另一家试试，而不是把行判死然后接着捶同一个坏通道。
        return Err(Failure.TRANSPORT, "no_data",
                   _redact(json.dumps(payload, ensure_ascii=False), api_key)[:300],
                   http_status=http_status, request_id=request_id)

    if platform == "xhs" and purpose == SEARCH:
        return _tikhub_search(inner, http_status, request_id, api_key, payload)

    if platform == "xhs" and purpose == DETAIL_WEB:
        return _tikhub_web_detail(inner, http_status, request_id, api_key)

    if platform == "xhs" and purpose in ("comments", "detail") and _tikhub_refused(inner):
        # HTTP 200、里层说没成功：这一次没查成，不是笔记没了。不管带没带一个空的
        # data（拒掉的请求常顺手带 `data: []` 或缺 data），都不能译成空壳 / no_note——
        # 两个接口都这样回时会被当成「双接口确认」直接判失效、还绕过熔断
        # （Codex 审查 2026-12-08）。行级的事，和搜索的 search_refused 同一个归类。
        return Err(Failure.UNKNOWN, "inner_error",
                   ("评论" if purpose == "comments" else "详情")
                   + "接口回了 HTTP 200，但里层报错，这一轮没取到（不算失效）："
                   + _redact(json.dumps(inner, ensure_ascii=False), api_key)[:200],
                   http_status=http_status, request_id=request_id)

    if platform == "xhs" and purpose == "comments":
        core = inner.get("data") if isinstance(inner.get("data"), dict) else {}
        raw_comments = core.get("comments")
        comments = raw_comments if isinstance(raw_comments, list) else []
        # 死亡嫌疑：活笔记一定带着作者 user_id 和三个排序策略；
        # 不存在的笔记这两样都是空的。启发式，所以不 definitive——交给两击定罪。
        alive = bool(core.get("user_id")) or bool(core.get("all_sort_strategies"))
        if not alive and not comments:
            # 只认实测过的空壳形状：评论列表在（空的），作者 / 排序策略这两个键也在
            # （只是空的）。缺键、缺 data = 协议漂移，不是「笔记没了」，和 detail 的
            # unexpected_shape 同一个处理：归 TRANSPORT，让备胎接手。
            if not (isinstance(raw_comments, list)
                    and ("user_id" in core or "all_sort_strategies" in core)):
                return Err(Failure.TRANSPORT, "unexpected_shape",
                           _redact(json.dumps(inner, ensure_ascii=False), api_key)[:300],
                           http_status=http_status, request_id=request_id)
            return Err(Failure.GONE, EMPTY_SHELL,
                       "评论接口返回了空壳（无作者、无排序策略、无评论），疑似笔记已不存在",
                       http_status=http_status, request_id=request_id, definitive=False)
        return Ok({
            "items": _xhs_comment_items(comments),
            "comment_count": core.get("comment_count"),
            # comment_count 是含楼中楼的总数，和 detail 的 comments_count 一致（实测）；
            # comment_count_l1 只算一级评论。阈值用总数，跟 App 里显示的口径对齐。
            "top_level_comment_count": core.get("comment_count_l1"),
            # 上游给的**确实是一个空列表**（不是缺字段、不是别的类型、也不是一堆
            # 解析不了的条目被滤空）。只有这时，「说有几条、一条都不给」才是平台的
            # 真话，analyze 才会按「别人看不到」处理（见 analyze.comments_hidden）。
            # 只在这条实测过的通道（TikHub × 小红书）上作证。
            "_empty_page": isinstance(raw_comments, list) and not raw_comments,
            # 没登记就不带这个键（同 _sdx_parse：analyze 退回看键在不在，
            # 而不是让整行炸在 KeyError 上）。
            **({"_capabilities": XHS_COMMENT_CAPABILITIES[TIKHUB]}
               if TIKHUB in XHS_COMMENT_CAPABILITIES else {}),
            **({"_next_page": nxt}
               if (nxt := _tikhub_xhs_next_page(core)) is not None else {}),
        }, request_id=request_id)

    if platform == "xhs" and purpose == REPLIES:
        # 楼中楼那一页：`$.data.data.comments`（对方 OpenAPI 只写了游标在
        # `$.data.data.cursor`，列表的键名没写，两种常见叫法都认）。
        # 传错评论 ID 时对方「正常响应，data 里是上游的服务异常信息」，照样计费——
        # 认不出回复列表就是这种，记一句、这条评论这一轮不算展开过。
        # 不归 unexpected_shape：那个码会给通道记「契约坏了」的一击，而一条评论
        # 被删了（评论 ID 失效）不该把整条通道往停用那边推。
        core = inner.get("data") if isinstance(inner.get("data"), dict) else {}
        raw_replies = next((core[k] for k in ("comments", "sub_comments")
                            if isinstance(core.get(k), list)), None)
        if raw_replies is None:
            return Err(Failure.UNKNOWN, "no_replies",
                       "楼中楼接口没回回复列表："
                       + _redact(json.dumps(inner, ensure_ascii=False), api_key)[:200],
                       http_status=http_status, request_id=request_id)
        return Ok({
            "items": _xhs_comment_items(raw_replies, with_replies=False),
            **({"_capabilities": XHS_COMMENT_CAPABILITIES[TIKHUB]}
               if TIKHUB in XHS_COMMENT_CAPABILITIES else {}),
        }, request_id=request_id)

    if platform == "xhs" and purpose == "detail":
        core = inner.get("data")
        if core == []:
            # 干净的死亡信号：不存在的笔记，data 直接是 []（实测）。
            return Err(Failure.GONE, "no_note", "详情接口没有返回任何笔记，笔记已不存在或不可见",
                       http_status=http_status, request_id=request_id, definitive=True)
        if not (isinstance(core, list) and core and isinstance(core[0], dict)
                and "note_list" in core[0] and isinstance(core[0]["note_list"], list)):
            # 形状不认识（比如上游把 data / note_list 改成了 dict、缺键或 null）：这是协议漂移，
            # 不是「笔记没了」。按 GONE 定罪会造成一击误杀；归 TRANSPORT 让备胎接手。
            return Err(Failure.TRANSPORT, "unexpected_shape",
                       _redact(json.dumps(inner, ensure_ascii=False), api_key)[:300],
                       http_status=http_status, request_id=request_id)
        note_list = core[0]["note_list"]
        if not note_list:
            # 干净的死亡信号：上游给了空 note_list。
            return Err(Failure.GONE, "no_note", "详情接口没有返回任何笔记，笔记已不存在或不可见",
                       http_status=http_status, request_id=request_id, definitive=True)
        note = note_list[0] if isinstance(note_list[0], dict) else {}
        if note.get("model_type") == "error" and _restricted_text(note.get("text")):
            # 「当前内容存在限制无法展示」：数据通道那边看不到，不是别人打不开。2026-12-14 运营
            # 拿来 11 条面板报「风控中」的帖，客服都打得开、没登录也能看；同一刻这 11 条里 10 条
            # app_v2 回这个占位、web_v3 回 300031「当前笔记暂时无法浏览」，公开的对照帖 web_v3
            # 照常 code 0。所以它不是风控证据，也不是「查不到」：这一轮可见性算没查成。
            return Err(Failure.UNKNOWN, RESTRICTED,
                       f"详情接口只回「{note.get('text')}」" + RESTRICTED_TAIL,
                       http_status=http_status, request_id=request_id)
        if note.get("model_type") == "error":
            # 实测（2026-09-14）：笔记被限制成**仅作者可见**时，笔记没删、评论接口
            # 照常返回（评论、作者 id、排序策略都在），detail 却不给笔记本体，
            # 而是给一个错误占位：`model_type: "error"`、`text: "Note is not
            # available"`、`countdown: 3`——正是别人点开分享链接看到的那个
            # 「笔记不存在」页面的数据形态。
            #
            # 不译成 GONE：runner 在评论接口有活证据时会把 detail 的死讯当
            # 上游自相矛盾丢掉（_looks_alive），而这里恰恰是「在，但别人看不见」，
            # 两个接口都没说错。译成审核/受限标记 → analyze.decide 打「风控中」，
            # 巡查状态仍是「正常」（数据确实量到了）。「风控中」机器只加不减，
            # 恢复可见后也留着，由运营去摘（见 config.Tags.sticky）。
            return Ok({
                "like_count": None, "collect_count": None, "share_count": None,
                "comment_count": None,
                "_censored": True,
                "_censor_reason": f"详情接口不给笔记本体，只回「{note.get('text') or 'error'}」"
                                  "——笔记对外不可见（作者自己可能仍看得到）",
            }, request_id=request_id)
        return Ok({
            "like_count": note.get("liked_count"),
            "collect_count": note.get("collected_count"),
            "share_count": note.get("shared_count"),
            "comment_count": note.get("comments_count"),
            # 上游自己的审核标记。运营定的口径：返回 True 就打「风控中」
            # （analyze.decide 负责）。语义还没实地验过（只见过 false），
            # 所以打标签的同时诊断信息里仍请人工确认。见 docs/待验证清单.md。
            "_censored": note.get("in_censor"),
        }, request_id=request_id)

    if platform == "douyin" and purpose == "comments":
        comments = inner.get("comments") if isinstance(inner.get("comments"), list) else []
        dy_cur = inner.get("cursor")
        dy_next = (
            {"cursor": dy_cur}
            if inner.get("has_more") in (True, 1)
            and isinstance(dy_cur, int) and not isinstance(dy_cur, bool) and dy_cur > 0
            else None
        )
        # 实测 total 是实打实的整数，不像 SocialDataX 那边是 integer|null。
        return Ok({
            "items": _douyin_comment_items(comments),
            "comment_count": inner.get("total"),
            **({"_next_page": dy_next} if dy_next is not None else {}),
        }, request_id=request_id)

    if platform == "douyin" and purpose == REPLIES:
        # 抖音楼中楼那一页：和评论页同一个信封（data.comments）。没有回复时上游给
        # null，那是「这条下面没有」，不是坏了；键整个不在才是认不出来。
        if "comments" not in inner or not isinstance(inner.get("comments"), (list, type(None))):
            return Err(Failure.UNKNOWN, "no_replies",
                       "楼中楼接口没回回复列表："
                       + _redact(json.dumps(inner, ensure_ascii=False), api_key)[:200],
                       http_status=http_status, request_id=request_id)
        return Ok({"items": _douyin_comment_items(inner.get("comments") or [],
                                                  with_replies=False)},
                  request_id=request_id)

    if platform == "douyin" and purpose == "detail":
        aweme = inner.get("aweme_detail")
        if not isinstance(aweme, dict):
            # 干净的死亡信号：视频没了的时候 aweme_detail 是 null，
            # 同时 filter_list 里会带着这条 aweme_id 和一个 reason（实测）。
            filtered = inner.get("filter_list")
            if isinstance(filtered, list) and filtered:
                reason = filtered[0].get("reason") if isinstance(filtered[0], dict) else ""
                return Err(Failure.GONE, "filtered",
                           f"视频已被下架或不可见（上游 filter reason={reason}）",
                           http_status=http_status, request_id=request_id, definitive=True)
            return Err(Failure.GONE, "no_aweme", "详情接口没有返回视频数据",
                       http_status=http_status, request_id=request_id, definitive=False)
        stats = aweme.get("statistics") if isinstance(aweme.get("statistics"), dict) else {}
        status = aweme.get("status") if isinstance(aweme.get("status"), dict) else {}
        censored = None
        if status:
            censored = bool(status.get("is_prohibited") or status.get("in_reviewing"))
        author = aweme.get("author") if isinstance(aweme.get("author"), dict) else {}
        return Ok({
            "like_count": stats.get("digg_count"),
            "collect_count": stats.get("collect_count"),
            "share_count": stats.get("share_count"),
            "comment_count": stats.get("comment_count"),
            "_censored": censored,
            # 发这条视频的账号（贴主）。抖音评论没有「作者」标记，负面判定靠它认出
            # 贴主自己的评论和回复（analyze.by_post_author）。
            "_post_author_ids": _douyin_user_ids(author, aweme.get("author_user_id")),
        }, request_id=request_id)

    return Err(Failure.UNKNOWN, "unsupported", f"TikHub 不支持 {platform}/{purpose}",
               http_status=http_status, request_id=request_id)


def _tikhub_parse(platform: str, purpose: str, http_status: int, content_type: str,
                  body: str, request_id: str = "", api_key: str = "") -> Result:
    try:
        payload = json.loads(body or "")
    except json.JSONDecodeError:
        # 非 JSON 的 403 基本只有一种来源：Cloudflare 的 HTML 拦截页
        # （TikHub 的业务错误全是 JSON）。那是这条出口被拦，不是 Key 的问题，
        # 归 TRANSPORT 才能降级到备胎；归 UNKNOWN 会把行判死还不换通道。
        kind = (Failure.TRANSPORT
                if http_status >= 500 or http_status == 0 or http_status == 403
                else Failure.UNKNOWN)
        return Err(
            kind,
            f"http_{http_status}",
            _redact(body or f"HTTP {http_status}", api_key)[:500],
            http_status=http_status, request_id=request_id,
        )

    if not isinstance(payload, dict):
        return Err(Failure.UNKNOWN, "unexpected_body", _redact(body or "", api_key)[:500],
                   http_status=http_status, request_id=request_id)

    # 失败信封：整个错误对象塞在 detail 里。也兜住 Cloudflare 拦截时那种
    # 完全不同形状的响应（有 error_code / title，没有 detail）。
    if isinstance(payload.get("detail"), dict) or http_status >= 400:
        return _tikhub_error(payload, http_status, api_key, purpose)

    rid = str(payload.get("request_id") or request_id or "")
    return _tikhub_normalize(platform, purpose, payload, http_status, rid, api_key)


def _tikhub_yuan(platform: str, purpose: str) -> float:
    if purpose == SEARCH:
        return TIKHUB_SEARCH_USD * _USD_TO_CNY
    return TIKHUB_USD.get(platform, 0.010) * _USD_TO_CNY


def _sdx_yuan(platform: str, purpose: str) -> float:
    return SOCIALDATAX_YUAN


REGISTRY: dict[str, Provider] = {
    SOCIALDATAX: Provider(SOCIALDATAX, "SocialDataX", _sdx_build, _sdx_parse, _sdx_yuan,
                          bills_failed_lookups=False, can_handle=_sdx_can_handle),
    TIKHUB: Provider(TIKHUB, "TikHub", _tikhub_build, _tikhub_parse, _tikhub_yuan,
                     bills_failed_lookups=True, can_handle=_tikhub_can_handle),
}


def get_provider(name: str) -> Provider:
    """按名字取供应商。

    名字刻意叫 get_provider 而不是 get——模块级的 get 太容易在
    大命名空间里撞车（历史上还要被拼进扁平单文件，风险更大）。
    """
    provider = REGISTRY.get((name or "").strip().lower())
    if provider is None:
        raise ValueError(f"没有叫 {name!r} 的供应商，可选：{'、'.join(sorted(REGISTRY))}")
    return provider


# 「收了钱、回的东西却认不出来」的那几个错误码：成功信封里没有 data、
# 或者形状和实测登记的对不上。HTTP 是 200，所以「失败也收费」的通道照样扣钱。
CONTRACT_CODES = frozenset({"no_data", "unexpected_shape"})


# 值得换一家再试的失败。**GONE 不在里面**：那是行级结论，不是通道故障，
# 换一家只会再花一次钱得到同一个答案。UNKNOWN 也不在——没看懂的错误
# 换个供应商多半还是看不懂，白烧钱。
FAILOVER_KINDS = frozenset({Failure.TRANSPORT, Failure.AUTH, Failure.QUOTA})


# 供应商在 JSON 错误信封（顶层或 detail 的 message / message_zh）里明确写明「本次请求不扣费」的原话。
# 只检查信封消息字段，绝不全文检索整个 body——避免回显的用户输入词里恰好含有「不扣费」导致误释放。
FREE_WAIVER_PHRASES = (
    "不会被扣费",
    "不会扣费",
    "不扣费",
    "not be charged",
    "will not be charged",
)


def is_explicit_free_response(response: transport.Response) -> bool:
    """响应是否由供应商在错误信封中明确声明免单（仅对非 in_doubt 的完整 HTTP JSON 响应成立）。"""
    if getattr(response, "in_doubt", False) or getattr(response, "status", 0) <= 0:
        return False
    try:
        payload = json.loads(getattr(response, "body", "") or "")
    except (TypeError, ValueError):
        return False
    if not isinstance(payload, dict):
        return False
    envelope = payload.get("detail") if isinstance(payload.get("detail"), dict) else payload
    said = " ".join(
        v for v in (envelope.get("message_zh"), envelope.get("message"))
        if isinstance(v, str)
    ).lower()
    return bool(said) and any(phrase in said for phrase in FREE_WAIVER_PHRASES)


def classify_attempt_charge(
    provider_name: str,
    response: transport.Response,
    result: Result,
) -> tuple[bool, bool]:
    """判定单次传输尝试的费用归属 → (billed, in_doubt_retained)。

    * (False, False)：确认免单（本地建连失败未发出 not_sent、供应商明确免单声明、
      429/401/402/403/400/5xx 等未进计费业务层的响应，或失败不计费通道的错误响应），
      可释放本次尝试预留的金额（已执行的出站请求仍计入调用次数闸门）。
    * (False, True)：请求已发出但结果未知（读超时、远端断开等 response.in_doubt=True），
      按可能收费保留预留金额并记入 unanswered。
    * (True, False)：明确计费（业务成功 Ok，或失败也计费通道在 HTTP 2xx 下的业务失败且无免单声明）。
    """
    if response.status == 0 and getattr(response, "not_sent", False):
        return False, False
    if getattr(response, "in_doubt", False):
        return False, True
    if is_explicit_free_response(response):
        return False, False
    if isinstance(result, Ok):
        return True, False
    provider = get_provider(provider_name)
    if provider.bills_failed_lookups and 200 <= response.status < 300:
        return True, False
    return False, False


@dataclass
class AttemptOutcome:
    """一次供应商调用（含传输层重试）的对账结果。"""

    result: Result
    attempts: int = 0
    billed_calls: int = 0
    unanswered_calls: int = 0
    waived_calls: int = 0
    budget_blocked: bool = False


def send_with_retry(
    provider_name: str,
    api_key: str,
    platform: str,
    purpose: str,
    arguments: dict[str, Any],
    *,
    timeout: float = 30.0,
    max_attempts: int = 3,
    base_delay: float = 2.0,
    deadline: Optional[float] = None,
    sleep: Optional[Callable[[float], None]] = None,
    reserve_attempt: Optional[Callable[[int, float], Any]] = None,
    can_afford_attempt: Optional[Callable[[int, float], bool]] = None,
    budget_stopped_reason: Optional[Callable[[], str]] = None,
) -> AttemptOutcome:
    """按每次可能收费的出站尝试执行预留、发送、对账与指数退避重试。

    每一次真正调用 `transport.request` 之前都必须先拿到 `reserve_attempt(1, price)` 的独立令牌：
    * 预留失败（触及次数或金额上限）→ 立即停止，绝不发出越界请求；
    * 已发出且计费或 `in_doubt=True` 结果未知 → `ticket.commit()` 保留预留作为实扣/待核账；
    * 已发出且确认免单（429、供应商明确免单信封、未进业务层的错误等）→ `ticket.release_free()`
      释放金额预留（次数仍如实保留）。
    """
    provider = get_provider(provider_name)
    req = provider.build(api_key, platform, purpose, arguments)
    price = provider.yuan_per_call(platform, purpose)

    sent = 0
    billed_calls = 0
    unanswered_calls = 0
    waived_calls = 0
    in_doubt_seen = 0
    budget_blocked = False
    last_result: Result = Err(Failure.UNKNOWN, "no_attempt", "未发起任何请求")

    for attempt in range(max(1, max_attempts)):
        if deadline is not None and time.monotonic() >= deadline:
            if sent == 0:
                cutoff = transport.Response(
                    0, "", "已到本次运行的软截止，剩余重试留给下一轮", attempts=0)
                last_result = provider.parse(
                    platform, purpose, cutoff.status, cutoff.content_type,
                    cutoff.body, cutoff.request_id, api_key)
            break

        ticket = None
        if reserve_attempt is not None:
            ticket = reserve_attempt(1, price)
            if ticket is None:
                budget_blocked = True
                if sent == 0:
                    reason = (
                        (budget_stopped_reason() if budget_stopped_reason is not None else "")
                        or "本轮预算已用完，剩余请求留给下一轮"
                    )
                    last_result = Err(Failure.UNKNOWN, BUDGET_EXCEEDED_CODE, reason)
                break

        # 一旦进入 transport.request，若中途发生未捕获的 BaseException（如取消/崩溃），
        # 无法排除请求已发往线路的可能，故不做自动退回，遵循「结果未知按可能收费保留」。
        resp = transport.request(req.method, req.url, req.headers, req.body, timeout=timeout)
        sent += 1
        resp.attempts = sent

        parsed = provider.parse(
            platform, purpose,
            resp.status, resp.content_type, resp.body,
            resp.request_id, api_key,
        )
        if (isinstance(parsed, Err)
                and parsed.retry_after_seconds is None
                and resp.retry_after is not None):
            parsed.retry_after_seconds = resp.retry_after
        last_result = parsed

        billed, in_doubt_retained = classify_attempt_charge(provider_name, resp, parsed)
        if billed:
            billed_calls += 1
            if ticket is not None:
                ticket.commit()
        elif in_doubt_retained:
            unanswered_calls += 1
            if ticket is not None:
                try:
                    ticket.commit(in_doubt=True)
                except TypeError:
                    ticket.commit()
        else:
            waived_calls += 1
            if ticket is not None:
                ticket.release_free()

        if resp.ok or resp.oversized:
            break
        should_retry = False
        if resp.status >= 500:
            should_retry = True
        elif resp.status == 0:
            if resp.in_doubt:
                in_doubt_seen += 1
                should_retry = (in_doubt_seen <= 1) if provider.bills_failed_lookups else True
            else:
                should_retry = True
        if not should_retry or attempt == max_attempts - 1:
            break

        if can_afford_attempt is not None and not can_afford_attempt(1, price):
            probe = reserve_attempt(1, price) if reserve_attempt is not None else None
            if probe is None:
                budget_blocked = True
                break
            probe.abort_unsent()

        delay = transport.backoff_delay(attempt, base_delay, resp.retry_after)
        if deadline is not None and time.monotonic() + delay >= deadline:
            break
        (sleep or time.sleep)(delay)

    return AttemptOutcome(
        result=last_result,
        attempts=sent,
        billed_calls=billed_calls,
        unanswered_calls=unanswered_calls,
        waived_calls=waived_calls,
        budget_blocked=budget_blocked,
    )


def credentials(api_key: Any) -> dict[str, str]:
    """把调用方传进来的 key 归一成 {供应商名: key}。

    裸字符串**只登记给 SocialDataX**——那是它在只有一家供应商时的历史含义，
    保持原样，老调用方的行为一个字都不会变。想开双通道就传字典：

        {"tikhub": "...", "socialdatax": "..."}

    只配一家 key 时，`usable_order()` 会自动把另一家从顺序里滤掉，
    所以 channels 里默认写着两家也不会去打一个没配 key 的通道。
    """
    if isinstance(api_key, dict):
        return {str(k).strip().lower(): str(v) for k, v in api_key.items() if v}
    key = str(api_key or "")
    return {SOCIALDATAX: key} if key else {}


def scoped(name: str, platform: str, purpose: str = "") -> str:
    """「这一家**只在这个平台上**本轮不可用」在 disabled 集合里的写法；给了 purpose
    就是「**只在这个平台的这一种调用上**」。

    Key 失效、余额耗尽是整家的事（直接放名字）；契约坏了是**某个端点**的事——
    TikHub 的小红书端点改版，抖音端点照样好好的，整家停掉会把抖音推到贵 14 倍的
    备胎上。同一个平台里也是一个端点一个端点坏的：小红书详情回认不出的东西，同平台的
    评论接口每行都照常回答；停整个平台会把好好的评论也推到备胎上，丢掉置顶 / 作者 / IP
    这些只有主通道给的字段。所以契约看门狗按（平台, 用途）停——用途和端点一一对应
    （TIKHUB_PATHS 的键），见 runner.ContractWatch。只写平台的那种照样认（is_disabled）。
    """
    return f"{name}:{platform}:{purpose}" if purpose else f"{name}:{platform}"


def is_disabled(name: str, platform: str, disabled: Optional[set[str]],
                purpose: str = "") -> bool:
    """这一家本轮在这个平台上停没停；给了 purpose，再看这一种调用单独停没停。

    不给 purpose 时，只停了某一种调用的（scoped(名字, 平台, 用途)）**不算停**：那问的是
    「这家还接不接这个平台」（预留几次调用、要不要先展开短链……），它别的接口还接着。
    单独停了某一种调用的那家，什么时候真的让位见 skip_tripped。
    """
    dead = disabled or set()
    return (name in dead or scoped(name, platform) in dead
            or bool(purpose) and scoped(name, platform, purpose) in dead)


def skip_tripped(names: list[str], platform: str, purpose: str,
                 disabled: Optional[set[str]]) -> list[str]:
    """一次具体调用的通道顺序里，拿掉契约看门狗**只停了这一种调用**的那几家——
    拿掉之后还剩别家能接才拿。

    names：已经按「有 Key、本轮没整家 / 整平台停、吃这种参数形态」筛过的顺序。

    看门狗只在后面还有一家能接时才停（runner._call），可本轮后来备胎自己也会停掉
    （Key 失效、余额耗尽），某一行的参数形态备胎也可能接不了。那时还躲着它，这一步
    就一家都不剩、白白报成「没有通道 / 不支持这种链接」；和「没有备胎就不停」同一个道理，
    照旧打它。runner._call、降级的基准和预算预留（rows._call_price）都走这一条，三处对得上。
    """
    kept = [n for n in names if not is_disabled(n, platform, disabled, purpose)]
    return kept or list(names)


def usable_order(channels: Any, platform: str, keys: dict[str, str],
                 disabled: Optional[set[str]] = None) -> list[str]:
    """这个平台此刻真正可用的供应商顺序：有 key、且本轮没被判死。

    按平台问，不分用途：契约看门狗只停了某一种调用的那家还在里面（它别的接口照常接）。
    要的是某一次调用实际怎么走，再过一遍 skip_tripped（runner._order）。

    channels 是 config.Channels；这里刻意用 Any 接住，好让 providers 不反过来
    依赖 config——依赖保持单向，模块图不成环。
    """
    return [n for n in channels.for_platform(platform)
            if keys.get(n) and not is_disabled(n, platform, disabled)]
