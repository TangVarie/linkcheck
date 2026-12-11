"""识别多维表格单元格里的链接属于哪个平台，并尽量抽出稳定 ID。

设计取舍：这里是纯函数，**不发任何网络请求**。我们只需要回答两个问题：

1. 这一格是小红书还是抖音（决定调哪个平台的端点）
2. 能不能直接拿到 ID（能拿到就走 by_id 入口，少一次链接解析，也更稳）

拿不到 ID 时把原始文本整个透传给 by_url 入口即可——SocialDataX 的 *_by_url
接口吃短链和完整分享文案。TikHub 的抖音端点**只吃数字 ID**，所以抖音短链
在开跑时会由 shortlink.py 跟一次 302 换成 aweme_id（免费），那一步刻意
不放在这里：解析一格文本不该有网络副作用。
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from typing import Literal, Optional

Platform = Literal["xhs", "douyin"]

# 小红书笔记 ID 固定 24 位小写十六进制。
_XHS_NOTE_ID = r"[0-9a-f]{24}"

# 域名白名单。匹配规则是 **hostname 等于它、或是它的子域**，
# 不是「字符串里出现过这几个字」——后者会把
# https://xiaohongshu.com.evil.example/ 认成小红书，
# 于是我们拿着运营的链接去给一个陌生域名发付费请求。
XHS_DOMAINS = ("xiaohongshu.com", "xhslink.com", "xhslink.cn",
               "xhsurl.com", "xhsurl.cn")
DOUYIN_DOMAINS = ("douyin.com", "iesdouyin.com")


def _bare_domain_re(domains: tuple[str, ...]) -> re.Pattern[str]:
    """没有 scheme 的裸域名匹配（运营有时只贴 `xiaohongshu.com/explore/xxx`）。

    左边界不许接字母数字和连字符（挡掉 `evil-xiaohongshu.com`），
    但允许 `.` 前缀，因为 `www.xiaohongshu.com` 是合法子域；
    右边界不许接字母数字连字符，也不许接 `.字母`
    （挡掉 `xiaohongshu.com.evil.example`）。
    """
    alternatives = "|".join(re.escape(d) for d in domains)
    return re.compile(
        rf"(?<![A-Za-z0-9-])(?:[A-Za-z0-9-]+\.)*(?:{alternatives})(?![A-Za-z0-9-])(?!\.[A-Za-z])",
        re.I,
    )


_XHS_BARE = _bare_domain_re(XHS_DOMAINS)
_DOUYIN_BARE = _bare_domain_re(DOUYIN_DOMAINS)

# 按优先级排列：越靠前的形式越明确。
_XHS_ID_PATTERNS = [
    re.compile(rf"/explore/({_XHS_NOTE_ID})", re.I),
    re.compile(rf"/discovery/item/({_XHS_NOTE_ID})", re.I),
    re.compile(rf"/search_result/({_XHS_NOTE_ID})", re.I),
    # 主页内笔记链接 /user/profile/<uid>/<note_id>
    re.compile(rf"/user/profile/[0-9a-f]{{24}}/({_XHS_NOTE_ID})", re.I),
]

_DOUYIN_ID_PATTERNS = [
    re.compile(r"douyin\.com/video/(\d{6,})", re.I),
    re.compile(r"douyin\.com/note/(\d{6,})", re.I),
    re.compile(r"[?&]modal_id=(\d{6,})", re.I),
    # v.douyin.com 短链 302 到的落地页：视频是 /share/video/<id>，
    # 图文是 /share/note/<id>（老版本叫 /share/slides/<id>）。
    re.compile(r"/share/(?:video|note|slides)/(\d{6,})", re.I),
]

# 从一段分享文案里把 URL 抠出来。中文分享文案常把链接和文字、标点黏在一起，
# 所以右边界除了常见中文标点，还要排掉整个 CJK 区段和左侧括号——
# 「看这条https://v.douyin.com/xxx很火」这种没有空格的写法，
# 不排 CJK 就会把「很火」吞进 URL 里，短链直接 404。
_URL_RE = re.compile(r"https?://[^\s，。、！？；：）】》（《【\"'<>一-鿿]+", re.I)

# URL 尾巴上要剥掉的标点。半角右括号必须在内：`(https://xhslink.com/abc)`
# 这种写法在飞书表里很常见，`)` 留在里面短链直接 404。
_TRAILING_PUNCT = ".,;:!?)]}>\"'）】》」』"

# 裸 ID：整格就是一个 ID 的情况（运营有时只贴 ID）。
_BARE_XHS_ID = re.compile(rf"^\s*({_XHS_NOTE_ID})\s*$", re.I)
# 抖音 aweme_id 是纯数字，歧义太大（订单号、手机号、其它平台 ID 都长这样），
# 所以只在文本里出现「抖音」二字时才认，且要求是独立的一串数字。
_STANDALONE_DOUYIN_ID = re.compile(r"(?<!\d)(\d{15,25})(?!\d)")


@dataclass(frozen=True)
class ParsedLink:
    """一格链接的解析结果。

    platform 为 None 表示无法判定平台，调用方应把该行标记为「链接无法识别」
    而不是硬猜——猜错会去调错平台的接口，白花积分还写回错数据。
    """

    platform: Optional[Platform]
    content_id: Optional[str]
    url: Optional[str]
    raw: str

    @property
    def usable(self) -> bool:
        return self.platform is not None and (self.content_id or self.url) is not None

    def describe_failure(self) -> str:
        if self.platform is None:
            return "无法判定平台：既没匹配到小红书域名/ID，也没匹配到抖音域名/ID"
        return "已识别平台但没有可用的 ID 或链接"


def _clean_url(candidate: str) -> str:
    """剥掉粘在 URL 尾巴上的标点。

    只剥**不配对**的收尾标点：`…/abc123)` 里的 `)` 是外面那对括号的右半边，
    但 `…/path_(x)` 里的 `)` 属于 URL 自己。判据是左右括号数量是否相等。
    """
    url = candidate
    while url and url[-1] in _TRAILING_PUNCT:
        tail = url[-1]
        pair = {")": "(", "]": "[", "}": "{", "）": "（", "】": "【",
                "》": "《", "」": "「", "』": "『"}.get(tail)
        if pair and url.count(pair) >= url.count(tail):
            break   # 括号是配对的，属于 URL 本身
        url = url[:-1]
    return url


def _urls(text: str) -> list[str]:
    return [_clean_url(u) for u in _URL_RE.findall(text)]


def first_url(cell: str) -> str:
    """一格文字里的第一条 http(s) 链接（剥掉粘在尾巴上的标点）；没有返回空串。

    给面板「帖子链接」那一栏用：运营贴进「反馈链接」的往往是一整段分享
    文案，链接夹在中间。全角冒号、斜杠先归一化，和 parse 一个口径。
    """
    text = (cell or "").replace("：", ":").replace("／", "/").replace("？", "?")
    found = _urls(text)
    return found[0] if found else ""


# 裸域名后面粘着的那一段路径。只剥域名的话，`xhslink.com/a/AbC` 会在文本里
# 留下一截 `/a/AbC`，比留着整条链接还难认。右边界和 `_URL_RE` 同一套。
_BARE_URL_TAIL = r"(?:/[^\s，。、！？；：）】》（《【\"'<>一-鿿]*)*"
_BARE_URL_RES = [
    re.compile(_XHS_BARE.pattern + _BARE_URL_TAIL, re.I),
    re.compile(_DOUYIN_BARE.pattern + _BARE_URL_TAIL, re.I),
]

# 抠完链接之后，两头常剩下孤零零的标点和分隔符。
_EDGE_JUNK = _TRAILING_PUNCT + "-—_|/\\，。、！？；：（【《「『 \t"


def text_without_urls(cell: str) -> str:
    """把一格里的链接全抠掉，返回剩下的文字。

    用在「这一行是哪一条」上：小红书的分享文案开头往往就是笔记标题
    （`77 露营装备清单 - 小红书 😆 abcDEF😆 https://…`），
    抠掉链接之后剩的那段比光秃秃的网址前缀好认得多——后者每一行都长一样，
    等于没有。

    **复用 `_URL_RE`**：那个正则的中文右边界是踩过坑调出来的
    （「看这条https://v.douyin.com/xxx很火」不排 CJK 会把「很火」吞进 URL），
    不要在别处另写一个。
    """
    text = _URL_RE.sub(" ", cell or "")
    for pattern in _BARE_URL_RES:
        text = pattern.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip().strip(_EDGE_JUNK)


def _host_matches(url: str, domains: tuple[str, ...]) -> bool:
    """URL 的 hostname 是不是白名单域名本身或它的子域。

    用 urlsplit 取 hostname 而不是在整串里搜字符串：后者会被
    `https://xiaohongshu.com.evil.example/x`（子串命中）、
    `https://evil.example/?u=xiaohongshu.com`（查询串命中）
    骗过去，然后我们拿着运营的链接去给陌生域名发付费请求。
    urlsplit 也顺带处理掉 userinfo（`https://xiaohongshu.com@evil.example/`
    的真实 host 是 evil.example）。
    """
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return any(host == d or host.endswith("." + d) for d in domains)


def is_douyin_url(url: str) -> bool:
    """这个 URL 的 hostname 是不是抖音自家域名（或其子域）。

    给短链展开用：跟着 302 走的时候，每一跳都要验一次——只对抖音自己的
    域名发请求，永远不拿运营贴的链接去敲陌生主机。
    """
    return _host_matches(url, DOUYIN_DOMAINS)


def is_xhs_url(url: str) -> bool:
    """这个 URL 的 hostname 是不是小红书自家域名（或其子域）。用途同 is_douyin_url。"""
    return _host_matches(url, XHS_DOMAINS)


def xhs_id_in_url(url: str) -> Optional[str]:
    """从一条小红书 URL 里抠笔记 ID；抠不出返回 None。和 parse() 用同一组正则。"""
    return _match_id(url or "", _XHS_ID_PATTERNS)


XHS_SHORT_DOMAINS = ("xhslink.com", "xhslink.cn", "xhsurl.com", "xhsurl.cn")


def xhs_token_in_url(url: str) -> Optional[str]:
    """小红书链接查询串里的 xsec_token；没有、或者不是小红书域名，返回 None。"""
    if not url or not is_xhs_url(url):
        return None
    try:
        query = urllib.parse.urlsplit(url).query
    except ValueError:
        return None
    token = (urllib.parse.parse_qs(query).get("xsec_token") or [""])[0].strip()
    return token or None


def xhs_share_url(cell: str) -> Optional[str]:
    """表里那一格链接能不能给「网页那一代」的详情接口用：能用就返回那条链接。

    那个接口（TikHub web_v3/fetch_note_detail）光给笔记 ID 不行——不带 xsec_token
    一律回「当前笔记暂时无法浏览」（2026-12-11 实测，照扣钱）。所以只有两种链接能用：
    分享短链（它自己跟一跳，落地页上带着分享时的 token），和带 xsec_token 的长链。
    裸 ID、不带 token 的长链返回 None。
    """
    text = (cell or "").strip().replace("：", ":").replace("／", "/").replace("？", "?")
    url = _first_url(text, XHS_DOMAINS)
    if not url and not _urls(text):
        # 没有 http(s) 的裸写法（`xhslink.cn/o/abc`）：和 parse() 一样退回裸域名，补上 scheme。
        bare = _BARE_URL_RES[0].search(text)
        url = ("https://" + bare.group(0).lstrip("./")) if bare else None
    if not url:
        return None
    if _host_matches(url, XHS_SHORT_DOMAINS) or xhs_token_in_url(url):
        return url
    return None


def douyin_id_in_url(url: str) -> Optional[str]:
    """从一条抖音 URL 里抠 aweme_id；抠不出返回 None。

    和 parse() 用同一组正则，短链落地页的形态改了只需要改一处。
    """
    return _match_id(url or "", _DOUYIN_ID_PATTERNS)


# ID 里自带的发布时刻不早于这一天（2013-01-01 UTC）。两个平台的 ID 都是
# 这之后才开始这么编的；解出来比它早 = 不是这种编码的 ID（测试固件里的
# `"a" * 24`、手填的假 ID），宁可当成「不知道」。
_ID_TIME_FLOOR = 1356998400


def id_timestamp(platform: Optional[str], content_id: Optional[str]) -> Optional[int]:
    """帖子 ID 里自带的创建时刻（Unix 秒）。解不出返回 None。**纯函数，不发请求。**

    * 小红书 note_id 是 24 位十六进制，前 8 位就是创建时刻的秒数
      （MongoDB ObjectId 的编码）。`6a8538d6…` → 2026-08-19，和那条笔记
      2026-09-14 的实测对得上。
    * 抖音 aweme_id 是十进制整数，右移 32 位就是秒数（雪花式编码）。
      `7683833454756102145` → 2026-09-10。

    这是**创建**时刻，不一定是发布时刻（定时发布的笔记在排期时就有 ID）。
    只拿来给**表里没填发布时间**的行定刷新节奏，而且是加了保守量之后
    （见 rows.Row.schedule_publish_ms）；不往「发布时间」那一列写——那是
    人工列。上界（不能在未来）由调用方按「此刻」判，这里只挡明显不是
    这种编码的值。
    """
    if not content_id:
        return None
    try:
        if platform == "xhs":
            if not re.fullmatch(_XHS_NOTE_ID, content_id, re.I):
                return None
            seconds = int(content_id[:8], 16)
        elif platform == "douyin":
            if not content_id.isdigit():
                return None
            seconds = int(content_id) >> 32
        else:
            return None
    except ValueError:
        return None
    return seconds if seconds >= _ID_TIME_FLOOR else None


def _first_url(text: str, domains: tuple[str, ...]) -> Optional[str]:
    for candidate in _urls(text):
        if _host_matches(candidate, domains):
            return candidate
    return None


def _match_id(text: str, patterns: list[re.Pattern[str]]) -> Optional[str]:
    for pattern in patterns:
        found = pattern.search(text)
        if found:
            return found.group(1)
    return None


def parse(cell: str) -> ParsedLink:
    """把一格原始文本解析成平台 + ID/链接。

    单格里出现多个链接时取第一个能识别的；这是刻意的——一行代表一篇笔记，
    一格塞多个链接本身就是数据录入问题，应该在表里暴露出来而不是在这里猜。
    """
    raw = (cell or "").strip()
    if not raw:
        return ParsedLink(None, None, None, raw)

    # 全角字符会让域名匹配失败，先归一化一遍常见的几个。
    text = raw.replace("：", ":").replace("／", "/").replace("？", "?")

    bare_xhs = _BARE_XHS_ID.match(text)
    if bare_xhs:
        return ParsedLink("xhs", bare_xhs.group(1).lower(), None, raw)

    # 平台判定的依据分两层，顺序不能反：
    # 1. 文本里有 http(s) 链接 → 只按**链接的 hostname** 判，其余文字一律不算数。
    #    这样 `https://evil.example/?u=xiaohongshu.com` 不会被认成小红书。
    # 2. 文本里一个 http(s) 链接都没有 → 才退回裸域名匹配（带边界），
    #    照顾「只粘了 xiaohongshu.com/explore/xxx」这种录入方式。
    xhs_url = _first_url(text, XHS_DOMAINS)
    douyin_url = _first_url(text, DOUYIN_DOMAINS)
    if _urls(text):
        has_xhs_domain, has_douyin_domain = bool(xhs_url), bool(douyin_url)
    else:
        has_xhs_domain = bool(_XHS_BARE.search(text))
        has_douyin_domain = bool(_DOUYIN_BARE.search(text))

    # 同时命中两个平台的域名 —— 拒绝猜测。
    if has_xhs_domain and has_douyin_domain:
        return ParsedLink(None, None, None, raw)

    if has_xhs_domain:
        # ID 只在**已确认属于这个平台**的那段文本里找：在整格文本里搜
        # `/explore/<24位十六进制>` 会把别的域名下的路径也当成笔记 ID。
        note_id = _match_id(xhs_url or text, _XHS_ID_PATTERNS)
        return ParsedLink(
            "xhs",
            note_id.lower() if note_id else None,
            None if note_id else (xhs_url or raw),
            raw,
        )

    if has_douyin_domain:
        aweme_id = _match_id(douyin_url or text, _DOUYIN_ID_PATTERNS)
        return ParsedLink(
            "douyin",
            aweme_id,
            None if aweme_id else (douyin_url or raw),
            raw,
        )

    # 没有域名。裸抖音 ID 只在文本里明确提到「抖音」时才认。
    if "抖音" in raw:
        bare_douyin = _STANDALONE_DOUYIN_ID.search(text)
        if bare_douyin:
            return ParsedLink("douyin", bare_douyin.group(1), None, raw)

    return ParsedLink(None, None, None, raw)


# post_link 只认的域名：和 parse 判平台是同一份白名单。
_PLATFORM_DOMAINS = {"xhs": XHS_DOMAINS, "douyin": DOUYIN_DOMAINS}


def post_link(cell: str, platform: Optional[str], content_id: Optional[str]) -> str:
    """给人点开这篇帖子的链接：只认**这一行自己平台**的域名。**纯函数，不发请求。**

    和 first_url 不一样：那个取一格里第一条 http(s) 链接，不管是谁家的。运营把
    别的链接（表单、商品页、别家的帖子）贴在帖子链接前面时，点开的就不是这篇。
    这里按 parse 同一个口径（hostname 是白名单域名本身或它的子域，见 _host_matches）
    取这一格里第一条本平台的链接；一条都没有、又知道小红书笔记 ID 的（裸 ID、
    没写协议头的、短链展开过的），拼成 `https://www.xiaohongshu.com/explore/<ID>`。
    都不行返回空串（页面上写「—」）。`platform` / `content_id` 传 Row.parsed 的。
    """
    domains = _PLATFORM_DOMAINS.get(platform or "")
    if domains:
        text = (cell or "").replace("：", ":").replace("／", "/").replace("？", "?")
        found = _first_url(text, domains)
        if found:
            return found
    if platform == "xhs" and content_id and re.fullmatch(_XHS_NOTE_ID, content_id, re.I):
        return "https://www.xiaohongshu.com/explore/" + content_id
    return ""
