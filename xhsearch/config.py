"""列名映射与判定口径。

这个文件是整套东西唯一需要按你们实际表结构改的地方。列名必须与多维表格
表头**逐字相同**（飞书按名字寻址，差一个空格就报 1254045 FieldNameNotFound）。

判定阈值（爆文/风控）没有通用答案，默认值是占位的，上线前必须按你们自己的
历史数据校准一次。口径没定死就上生产，是这类监控表最大的返工来源。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional


@dataclass
class FieldNames:
    """多维表格列名。左边是代码里的角色，右边是表头文字。

    默认值按 OKMAN 系列表的实际结构对齐（2026-08 以「OKMAN第一期」为准）：
    巡查三件套（是否巡查/巡查状态/最近检查时间）由本系统接管，
    「实时数据.评论数」是评论数落点。
    表里还没有的列（评论关键词、置顶状态、上次点赞数等）要先在飞书里建好——
    doctor 会列出缺哪些；没建的列会被自动跳过并在日志里提示，不会写坏表。

    「蓝词字段」（评论里变成搜索超链接的词）现在**机器会回填**：小红书评论
    正文里蓝词带着 `#词[搜索高亮]#` 的原始标记（TikHub 透传，2026-09 实测）。
    不是每轮都扫：还没抓到过就一直扫，抓到一次就停；帖子到爆贴、到大爆时
    各再扫一次（见 analyze.plan_blue_word_scan）。截图提醒只在爆贴（含）以上发。
    它和「评论关键词」（查我们自己的种子评论有没有显示出来）仍是两回事。
    """

    # —— 人工维护 ——
    link: str = "反馈链接"
    publish_time: str = "发布时间"
    seed_keywords: str = "评论关键词"         # 多选或文本（顿号/逗号分隔）：一组词，
                                              # 任一出现在第一页任一条评论里 = 我们的
                                              # 评论显示出来了。注意不是「蓝词字段」！
    negative_keywords: str = "负面词"         # 多选或文本，格式同「评论关键词」：
                                              # 负面词 + 竞品词。命中的是**别人**写的东西，
                                              # 和「评论关键词」查自己的种子评论正好相反
    monitoring: str = "是否巡查"              # 复选框；取消勾选即停止刷新
    queued: str = "排队刷新"                  # 复选框；勾上=手动请求刷新，机器处理完自动清掉

    # —— 机器写入 · 运营主视图 ——
    platform: str = "平台"
    comment_count: str = "实时数据.评论数"
    previous_comment_count: str = "上次评论数"
    # 这一行**第一次**被判定为起量的那一次巡查时刻（判据见 Thresholds.surged）。
    # 写一次就不再改：它回答的是「什么时候起来的」，那是个历史事实。
    # 第二波、第三波由「评论增量」和热度档位表达，不该把第一次的答案覆盖掉。
    # ⚠️ 分辨率受分层刷新节奏限制：写进去的是**发现**起量的那一刻，
    # 真正起飞发生在上一次巡查到这一次之间（0-2 天档 8 小时，往后更粗）。
    surge_time: str = "起量时间"
    # 「评估中」增长判据的基线：评论数和记下它的时刻（见 Thresholds.eval_*）。
    # 只在量到了评论数的轮次写——「最近检查时间」不能代替它，巡查失败的
    # 轮次也会推进那一格，拿它当基线时刻会把窗口算短。
    eval_baseline_count: str = "评估基线评论数"
    eval_baseline_time: str = "评估基线时间"
    # 机器打「疑似限流」那一刻，掉量**之前**的评论数（2026-10-26 加）。评论数回到
    # 它的 Thresholds.throttle_recovery_ratio 以上，机器自己摘「疑似限流」、这一格
    # 写回 0。「上次评论数」每轮都推进，代替不了它。0 / 空 = 没有在跟的一次掉量。
    throttle_baseline: str = "限流前评论数"
    # 「点赞数 / 上次点赞数 / 收藏数 / 上次收藏数」四列已经去掉了。
    # 小红书的赞藏只能从 detail 接口拿（评论接口不带），而 detail 占了
    # 月成本的 39%——运营确认这两个数字不看，那就没有理由继续为它付费。
    # 判定链路本来也只用评论数（见 Thresholds），赞藏一直只是参考值。
    # 「实时数据.评论数」那个数是**哪一刻量到的**（2026-11-15 加，机器写）。
    # 和「最近检查时间」不是一回事：那一格记的是最近一次**去查**的时刻，查失败
    # （刷新失败 / 疑似受限 / 已失效）的轮次照样推进，而评论数还是上一次量到的
    # 那个——拿它当「这个数是什么时候的」会给旧数盖一个新时间。这一格只在这一轮
    # 真的把评论数写进表的时候才写（和「实时数据.评论数」同写同不写、同一个时刻），
    # 别的轮次一个字都不碰。下游（数据仓库）按它给评论数定观测时刻。
    count_observed_at: str = "评论数观测时间"
    pinned_status: str = "置顶状态"           # 单选：置顶成功/置顶掉了/无置顶。
                                              # 自家帖子置顶必为我方，只记状态不记内容；
                                              # 抖音接口没有置顶字段，抖音行不写
    comment_status: str = "评论状态"          # 单选，由关键词命中驱动：
                                              # 命中=显示评论，未命中=没有显示；
                                              # 没填关键词的行不碰。只写空格子和
                                              # 自己写过的那两个值，手填的不覆盖
    comment_digest: str = "评论区快照"        # 命中的那条评论排最前并带「命中」标记，
                                              # 其余按 置顶优先 接在后面
    # 「评论区快照」的**机器可读版**（2026-11-15 加，机器写，文本列里放一行 JSON）：
    # 第一页每条评论的平台评论 ID、发布时刻、作者 / 置顶标记、赞数、是否命中这一行
    # 的「评论关键词」、楼中楼回复的父评论 ID、正文（截到 analyze.RECORD_TEXT_CHARS
    # 字并标明截没截），外加这一页是哪一刻看到的。**不带昵称和 IP 属地**。
    # 和「评论区快照」同写同不写；格式见 analyze.format_records 和 docs/表结构.md。
    comment_records: str = "评论区明细"
    # —— 读者评论拆分（2026-12-15 加，W-66，只给下游数据仓库，见 schema.downstream_columns）——
    # 按 D-155 口径把本轮可见评论（第 1 页 + 可选额外翻页，含露出的楼中楼，按平台评论 ID 去重）拆成：
    #   * 填了「评论关键词」：读者评论拆分="已拆分"，同时写本轮可见评论数、素人评论数、路人评论数、贴主评论数
    #     （命中关键词 = 素人；未命中且带作者标记 = 贴主；其余 = 路人）；
    #   * 没填「评论关键词」：读者评论拆分="分不出"，只写本轮可见评论数，不写素人/路人/贴主评论数（不算路人）。
    comment_split_status: str = "读者评论拆分"
    seen_comment_count: str = "本轮可见评论数"
    seeded_comment_count: str = "素人评论数"
    passerby_comment_count: str = "路人评论数"
    author_comment_count: str = "贴主评论数"
    negative_status: str = "负面状态"         # 单选，由「负面词」命中驱动直接覆盖：
                                              # 有负面 / 无负面；没填负面词的行不碰
    negative_digest: str = "负面评论快照"     # 只放命中负面词的那几条，每条标出命中的是哪个词。
                                              # 判定过但一条没中时写「（未命中）」——
                                              # 空单元格要留给「这一轮压根没查过」
    traffic_status: str = "流量状态"          # 多选，人机共用（爆帖预备等人工值不碰）
    refresh_status: str = "巡查状态"
    failure_reason: str = "诊断信息"
    last_updated: str = "最近检查时间"
    alive_confirmed: str = "已确认存活"       # 复选框：本轮真的量到数字（哪怕是0）=勾上，确认失效=取消

    # —— 蓝词三件套（人机共用）+ 蓝词来源（机器写）——
    # 蓝词 = 评论里被平台变成搜索超链接的词。小红书评论正文里它带着
    # `#词[搜索高亮]#` 标记（上游原始格式，TikHub 原样透传）。
    # 什么时候扫（2026-10-22 运营定的口径，见 analyze.plan_blue_word_scan）：
    #   * 「蓝词字段」还空着 → 每轮都扫，抓到一次就停；
    #   * 帖子到「爆贴」、到「大爆」→ 各再扫一次，扫完照样停。
    # 扫到表里还没有的词就**追加**进「蓝词字段」（只加不减，人工填的、竞品词
    # 都原样保留），并在「蓝词来源」里记下是哪条评论、什么时候扫到的。
    # 「是否截图」只在爆贴（含大爆）以上的那次扫描里翻成「未截图」——运营去
    # 手机上截图放进「蓝词图片」，再手动改回「已截图」。其余轮次这几列都不碰。
    blue_words: str = "蓝词字段"              # 多选：机器追加新词，人工可编辑
    blue_word_shot: str = "是否截图"          # 单选：机器只写「未截图」，「已截图」由人改
    blue_word_images: str = "蓝词图片"        # 附件：机器不写，人工放截图
    # 文本，只追加：每个蓝词一行「时刻 【当时的档位】词 ← 出自哪条评论」。
    # 行首的档位同时是复扫的账本——记过的最高档位 = 已经在哪一档扫过，
    # 所以别手改行首；整格清空 = 让机器按「流量状态」重新记账。
    blue_word_sources: str = "蓝词来源"

    # —— 数据整理基线（见 analyze.recollect_check）——
    # 运营把后台截图丢进「相关截图」，AI 捷径读出「数据整理」那一行字
    # （曝光量：600；阅读量：43；互动量：2）。机器第一次看到一份新的整理时，
    # 把那一刻的评论数记下来当基线；之后评论数比基线涨了一大截，就说明
    # 后台数据已经旧了，提醒运营重新截图整理。
    # ⚠️ collation_source 必须和 readout.DATA_COLUMN 是同一个名字（有测试盯着）。
    collation_source: str = "数据整理"         # 只读：AI 捷径写的那一列
    collation_status: str = "整理状态"          # 单选：已整理 / 需重新整理（机器写）
    collation_comments: str = "整理时评论数"    # 数字：这份整理对应的评论数基线（机器写）
    collation_interactions: str = "整理时互动数"  # 数字：基线记的是哪一份整理（机器写）

    # —— 机器写入 · 系统列（建议在运营视图里隐藏）——
    consecutive_failures: str = "连续失败次数"   # 两击定罪的计数器
    # 抖音短链第一次展开出来的作品 ID，形如 `7584… ← https://v.douyin.com/abc/`。
    # 之后这一行直接按 ID 走 TikHub，不用每轮现场展开；换了链接自动作废。
    resolved_id: str = "作品ID"

    # —— 搜索可见（2026-11-16 加，只有试跑在读，见 visibility.py）——
    # 运营填：这张表要查的全部词（多选，或文本里隔开写）。词是整张表的：所有行里写过的
    # 词合起来算，每行填一样的或只填一行都行；一个词都没写的表不查、不花钱。
    # **不在 must_read 里，也不在 schema.expected_schema 里**：它跟着登记表里这张表的
    # 「搜索检查」开关走（Settings.search_check），没开的表不读、缺了不报、
    # 「补齐缺的列」也不建（见 schema.search_columns）。巡查一个字都不碰它。
    search_keywords: str = "搜索关键词"

    def must_read(self) -> list[str]:
        """search 时必须拉回来的列。少读一个就会写错。"""
        return [
            self.link,
            self.publish_time,
            self.seed_keywords,
            self.negative_keywords,       # 负面/竞品词，和种子词共用同一份评论页
            self.monitoring,
            self.queued,
            self.traffic_status,          # 合并多选必须先读现值
            self.comment_count,           # 判定掉量必须知道上一次的数
            self.last_updated,            # 分层刷新靠它判断到期
            self.consecutive_failures,    # 两击定罪
            self.refresh_status,          # 熔断记过失败的行要提前复查（rows.Row.breaker_strike_pending）
            self.blue_words,              # 回填蓝词要先知道表里已有哪些（只提醒新词）
            self.blue_word_sources,       # 复扫的账本：在哪一档扫过（只扫爆贴/大爆各一次）
            self.pinned_status,           # 「掉了」和「从来没有」的区分全看这列的历史
            self.comment_status,          # 手填的值（改评发布等）不覆盖，得先知道现值
            self.surge_time,              # 已经写过就不再改，得先知道那一格空不空
            self.eval_baseline_count,     # 评估中的增长判据：拿这一轮和基线比
            self.eval_baseline_time,
            self.throttle_baseline,       # 疑似限流恢复了没有：拿这一轮和掉量前比
            self.resolved_id,             # 短链展开过就不再展开
            self.collation_source,        # 数据整理：判断有没有新的一份整理
            self.collation_status,        # 没变化就不重写
            self.collation_comments,      # 基线：整理那一刻的评论数
            self.collation_interactions,  # 基线对应的是哪一份整理
        ]


@dataclass
class Tags:
    """机器管辖的标签。必须穷举——漏一个，那个标签就再也撤不回来。

    热度档位（观察中 / 无水花 / 评估中 / 爆贴 / 大爆）是**互斥**的：一条帖子
    同时挂着几个没有意义，所以每轮只留最高的那一个。而且只升不降（棘轮）——
    爆过就是爆过，评论被删导致数字掉下去不该让它从「大爆」退回「爆贴」，
    那种异常该由 疑似限流 表达。两个例外都在爆贴以下（2026-10-22）：评估中
    满窗口涨不够判无水花；无水花没到爆贴门槛之前不回评估中（analyze.held_tier）。

    「观察中」是最低档，代表**还没到下结论的时候**：发布不满
    Thresholds.flop_hours（默认 48 小时）且评论数还够不上「评估中」。
    这一档存在的唯一理由是**不留空格**——它出现之前，冷启动窗口内的新帖
    一个标签都不打，`流量状态` 那一格是空的，而空格在运营眼里有三种读法
    （还没巡查 / 巡查了没结论 / 机器坏了），分不出来就只能一条条手工去填。
    到点之后它会自动升成「无水花」或更高档，不需要任何人去清。
    留空值（`TAG_OBSERVING=`）可以关掉这一档，行为退回从前。注意 .env 里留空不生效
    （本地 .env 的空值一律跳过，见 envfile.load_dotenv）；要关掉请在平台环境变量里设成空串。

    风控中只认**硬证据**：上游返回了审查/受限标记。评论数的异常都不进风控——
    腰斩是 疑似限流，起不来是 无水花，口径分开，运营才知道每个标签背后是什么证据。

    链接失效（两击定罪之后）打它自己的标签（2026-10-26 运营定）：以前打
    「风控中」，而下游参考库把带「风控中」的帖子一律当风控处理，一条爆过、后来
    被删的帖会因此被撤出参考库。这是机器的结论，链接又取得到了，
    下一轮机器自己摘掉（可撤回，不在 sticky 里）。2026-12-09 起这个标签叫「待确认」
    （运营定：品牌方看到「链接失效」太重；不叫「待处理」，免得和面板的处理进度
    「待处理 / 正在处理 / 已处理」撞名）；旧名「链接失效」进 retired_dead，
    下一次写这一行时换成新名，统计里新旧两个名字都算失效（dead_tags）。

    第一次查不到 / 疑似受限（两击定罪的第 1 击，2026-12-10 运营定）也打在
    「流量状态」里（`suspect = "疑似受限"`），「巡查状态」保持「正常」，方便运营在
    同一列里把第 1 击和第 2 击一起筛出来。同样可撤回（不在 sticky 里）：第 2 次仍
    查不到时换成「待确认」，链接又打得开时机器自己摘掉。

    **机器只加不减（2026-09-15，owner 拍板）**：风控中 / 疑似限流 一旦在行上，
    机器永远不摘——运营人工判定的风控（比如搜索里搜不到这种机器看不出来的），
    不能被下一轮的「无水花」覆盖掉。摘标签是人的事。
    唯一的例外（2026-10-26 运营定）：机器自己因为评论数腰斩打的「疑似限流」，
    评论数回到限流前的水平之后机器自己摘（见 analyze.decide 和「限流前评论数」）。
    可撤回的只剩热度档位（含退役的旧档位名）和机器判的失效/疑似标签：「观察中」升成
    「无水花」、「爆贴」升成「大爆」时低档让位，帖子恢复可见时摘掉「疑似受限」「待确认」。
    见 sticky() / retractable()。
    """

    observing: str = "观察中"
    flop: str = "无水花"
    evaluating: str = "评估中"
    hot: str = "爆贴"
    super_hot: str = "大爆"
    risk: str = "风控中"
    throttled: str = "疑似限流"
    suspect: str = "疑似受限"
    link_dead: str = "待确认"

    # 已退役的机器标签：不再产出，但仍算机器管辖——留在 namespace 里，
    # 旧行上残留的「已失效」才会在下一轮被自动摘掉（失效现在并入「风控中」）。
    # 关掉「观察中」时它的默认名也会被追加进来（见 cli.build_settings），
    # 否则已经写出去的那些「观察中」会永远撤不回来。
    retired: tuple[str, ...] = ("已失效",)

    # 失效标签用过的旧名字（2026-12-09 前叫「链接失效」）。和 retired 一样算机器管辖、
    # 下一次写这一行时摘掉换成 link_dead；但它们说的仍是「这篇取不到了」：日报、项目条、
    # 待办数失效时照样算（dead_tags），「待确认」选项还没建的表上也先留着不摘
    # （dead_group 当互斥组传给 tags.merge）。
    retired_dead: tuple[str, ...] = ("链接失效",)

    def heat_tiers(self) -> list[str]:
        """热度档位，由低到高。互斥，同时只留一个。

        空名字 = 这一档被关掉了，不参与排序也不产出（见 observing）。
        """
        return [t for t in (self.observing, self.flop, self.evaluating,
                            self.hot, self.super_hot) if t]

    def namespace(self) -> list[str]:
        """机器管辖的全部标签（含退役标签）——机器**会写**的范围。

        可撤回的是热度档位、疑似受限、失效标签及退役旧名（见 retractable / sticky）。
        """
        return [*self.heat_tiers(), self.risk, self.throttled,
                *([self.suspect] if self.suspect else []),
                *([self.link_dead] if self.link_dead else []), *self.retired,
                *(t for t in self.retired_dead if t != self.link_dead)]

    def dead_tags(self) -> list[str]:
        """算「这篇取不到了」的标签：现在的 link_dead 加上它的旧名字。

        数失效（日报、项目条、待办原因）用这个，不要只认 link_dead——改名之前打上去、
        之后再没刷过的行（勾掉了巡查的、归档了的）还挂着旧名字。
        link_dead 被配成空串时返回空列表，调用方改按「巡查状态=已失效」数。
        """
        if not self.link_dead:
            return []
        return list(dict.fromkeys((self.link_dead, *self.retired_dead)))

    def has_dead(self, labels) -> bool:
        """这一行的流量状态里有没有失效标签（新名字或旧名字）。"""
        dead = self.dead_tags()
        return any(t in dead for t in (labels or []))

    def has_suspect(self, labels) -> bool:
        """这一行的流量状态里有没有「疑似受限」标签（两击定罪的第 1 击）。"""
        return bool(self.suspect) and self.suspect in (labels or [])

    def dead_group(self) -> tuple[str, ...]:
        """传给 tags.merge 的互斥组：「待确认」写不进去（选项没建）时留住行上的旧名字。"""
        return tuple(self.dead_tags())

    def retractable(self) -> list[str]:
        """机器可以摘掉的标签：热度档位（升档时低档让位）、疑似受限 / 失效标签（恢复可见
        或升档时摘掉）和退役的旧名字（比如改名 / 关掉「观察中」之后残留的旧值）。"""
        return [t for t in self.namespace() if t not in self.sticky()]

    def sticky(self) -> list[str]:
        """机器会写、但**永远不摘**的标签：风控中 / 疑似限流。

        行上已有的这两个，不管是机器打的还是人打的，每轮原样保留；
        机器只在自己判定成立时**加**上去。摘掉它们是运营的事。
        """
        return [self.risk, self.throttled]

    def machine_written(self) -> list[str]:
        """机器仍会写的标签。doctor 只要求表里建这些选项，退役的不用建。"""
        return [*self.heat_tiers(), self.risk, self.throttled,
                *([self.suspect] if self.suspect else []),
                *([self.link_dead] if self.link_dead else [])]

    def rank(self, tag: str) -> int:
        """热度档位的高低。不是热度标签返回 -1。"""
        tiers = self.heat_tiers()
        return tiers.index(tag) if tag in tiers else -1

    def top_tier(self, labels) -> str | None:
        """一组标签里最高的热度档位；一个都没有返回 None。"""
        return max((t for t in (labels or []) if self.rank(t) >= 0),
                   key=self.rank, default=None)


@dataclass
class CommentStatus:
    """「评论状态」单选列的取值：我们的种子评论有没有显示出来。

    判定完全由「评论关键词」的命中结果驱动。**只写空格子和机器自己写过的
    那两个值**（2026-10-26 运营定）：手填的「改评发布 / 二次评论 / 改评显示」
    这类值原样保留，以前会被下一轮的结论冲掉：

        显示评论  —— 任一关键词出现在第一页任一条评论里
        没有显示  —— 配了关键词，但第一页一条都没命中

    没填关键词的行、以及本轮没看到评论页内容的行机器完全不碰这一列。
    两个平台都能判——匹配的是第一页评论内容，不依赖置顶字段，
    所以抖音行同样有效。
    """

    displayed: str = "显示评论"
    not_displayed: str = "没有显示"

    def machine_written(self) -> list[str]:
        """机器会写入的值——doctor 检查选项是否建好用这个清单。"""
        return [self.displayed, self.not_displayed]


@dataclass
class NegativeStatus:
    """「负面状态」单选列的取值：第一页评论里有没有出现负面词或竞品词。

    和「评论状态」是同一套机制、**相反的方向**：
    评论状态查的是「我们自己种的评论显示出来没有」（希望命中），
    负面状态查的是「别人有没有在底下说难听的、或者提竞品」（不希望命中）。

    两者共用**同一份**第一页评论快照，不额外发任何请求、不翻页——
    多一列判定不该多花一分钱。代价要说清楚：只看得到第一页，
    埋在第二页往后的负面评论这里看不见，这一列是**预警**不是**普查**。

        有负面  —— 任一负面词/竞品词出现在第一页任一条评论里
        无负面  —— 配了负面词，但第一页一条都没命中

    没填负面词的行、以及本轮没看到评论页内容的行完全不碰这一列。
    """

    found: str = "有负面"
    clean: str = "无负面"

    def machine_written(self) -> list[str]:
        return [self.found, self.clean]


@dataclass
class BlueWordShot:
    """「是否截图」单选列的取值：爆贴帖子上的蓝词有没有人去截过图。

    这一列是**人机共用**的提醒开关，方向和别的状态列不一样——机器只会
    把它翻成「未截图」，从不写「已截图」：

        未截图  —— 帖子在爆贴（含大爆）以上，这一轮扫蓝词时评论里看得到蓝词（机器写）
        已截图  —— 运营截完图放进「蓝词图片」后手动改回（人写）

    只针对爆贴蓝词提醒（2026-10-22 运营定的）：爆贴以下抓到的词只记进
    「蓝词字段」和「蓝词来源」，不叫人截图——三五条评论的帖子不值得截。
    一条帖子最多被提醒两次：到爆贴那次、到大爆那次（见 analyze.plan_blue_word_scan）；
    不扫的轮次机器完全不碰这一列，不会把运营刚改的「已截图」撤销掉。
    """

    pending: str = "未截图"
    done: str = "已截图"

    def machine_written(self) -> list[str]:
        return [self.pending]

    def all_options(self) -> list[str]:
        """建列时两个选项都要有：「已截图」虽然机器不写，但人得选得到。"""
        return [self.pending, self.done]


@dataclass
class CollationStatus:
    """「整理状态」单选列的取值：「数据整理」里那份后台数据还新不新。

        已整理      —— 有一份整理，而且评论数没比整理时涨多少
        需重新整理  —— 评论数比整理那一刻涨了一大截（判据见 Thresholds.recollect），
                       后台的曝光 / 阅读 / 互动多半也早变了，请重新截图整理

    两个值都是机器写的、也都是机器摘的：运营重新传了截图、AI 吐出一份
    互动量不同的新整理，下一轮机器就看得见，基线重记、状态回到「已整理」，
    不需要人去改这一格。「数据整理」是空的（或者认不出互动量）的行不碰。
    """

    fresh: str = "已整理"
    stale: str = "需重新整理"

    def machine_written(self) -> list[str]:
        return [self.fresh, self.stale]


@dataclass
class PinStatus:
    """「置顶状态」单选列的取值：我们的置顶评论还在不在。

    自家帖子置顶必为我方，所以只记状态、不记内容，机器直接覆盖：

        置顶成功  —— 本轮第一页有置顶评论
        置顶掉了  —— 此前置顶成功过（本列历史是 成功/掉了），现在没了
        无置顶    —— 从来没成功过，现在也没有

    「掉了」和「从来没有」的区分全看这一列自己的历史；掉了之后一直
    没恢复保持「置顶掉了」，不退回「无置顶」——曾经置顶过这件事不抹掉。
    只有小红书能判（抖音评论接口没有置顶字段），抖音行完全不碰这一列；
    本轮没看到评论页内容的空壳轮也不碰、不误报。
    """

    pinned_ok: str = "置顶成功"
    pinned_lost: str = "置顶掉了"
    never_pinned: str = "无置顶"

    def machine_written(self) -> list[str]:
        return [self.pinned_ok, self.pinned_lost, self.never_pinned]

    def ever_pinned(self, current: str) -> bool:
        return current in (self.pinned_ok, self.pinned_lost)


@dataclass
class Thresholds:
    """判定口径。

    热度按评论数分三档，互斥，取最高：
        ≥ 20 → 评估中
        ≥ 50 → 爆贴
        ≥ 100 → 大爆

    够不上 20 条的行由**发布时长**决定落在哪一档：
        发布不满 flop_hours → 观察中（还在冷启动窗口，没到下结论的时候）
        发布满 flop_hours   → 无水花（给了足够时间还是没起来）

    评估中（20–50 条）的帖发布满 eval_start_hours 之后看**增长**（2026-10-22
    运营定的口径，见 analyze.decide）：记一个基线（评论数 + 时刻），满
    eval_window_hours 再看——涨了不到 eval_min_gain 条 → 无水花；够了 →
    继续评估中、基线重记，下一个窗口接着看。正好涨够算有增长。
    判过的无水花（含人手改的）没到爆贴之前不回评估中。

    另外两组是**和上一次比**的口径，一涨一跌，互为镜像，**两边都含边界**：
        跌幅 ≥ risk_drop_ratio（基线 ≥ 20）→ 疑似限流
        涨幅 ≥ surge_ratio 且增量 ≥ surge_min_gain → 起量，记一个时刻
    正好 50% 那一档算命中（100 → 50 判限流，40 → 60 判起量）。
    """

    tier_evaluating: int = 20
    tier_hot: int = 50
    tier_super_hot: int = 100

    # 评论数相对上次下跌超过这个比例，判定疑似风控（限流/删评/折叠）。
    risk_drop_ratio: float = 0.5
    # 上次评论数低于这个值时不做掉量判定——从 3 掉到 1 没有意义。
    risk_drop_min_baseline: int = 20
    # 机器打的「疑似限流」，评论数回到掉量前（「限流前评论数」）的这个比例以上
    # 就算恢复、机器自己摘（2026-10-26 运营定「评论数恢复之后机器删除」）。
    # 不要求回到 100%：运营控评本来就会删几条。环境变量 THROTTLE_RECOVERY_RATIO。
    throttle_recovery_ratio: float = 0.8

    # —— 起量：掉量那一对的镜像，两个闸门都要过 ——
    # 涨幅比例够 + 绝对增量够，才算「这一轮起来了」，时刻写进「起量时间」。
    # 两个都是**含边界**（≥），和掉量那边的 `<=` 对称：正好涨 50% 也算。
    surge_ratio: float = 0.5
    surge_min_gain: int = 20

    # —— 数据整理过时：评论数比整理那一刻涨了多少，就该重新回收后台数据 ——
    # 和起量是同一种双闸门：比例闸挡住大体量帖子的日常波动，绝对闸挡住
    # 小基数的假暴涨（2 条涨到 6 条是 +200%，但后台数据不会因此变样）。
    # 两个都含边界（≥）。基线是「这份整理对应的评论数」，见 analyze.recollect_check。
    recollect_ratio: float = 0.5
    recollect_min_gain: int = 20

    # 发布这么多小时后评论数仍够不上「评估中」门槛，判「无水花」。
    # 太短会把正常冷启动误标——刚发两小时只有几条评论再正常不过。
    flop_hours: int = 48

    # —— 评估中的增长判据（评论数在 [评估中门槛, 爆贴门槛) 的帖）——
    # 发布满 eval_start_hours 才开始看；每 eval_window_hours 一个窗口，
    # 窗口里涨不到 eval_min_gain 条就判无水花。环境变量 EVAL_MIN_GAIN /
    # EVAL_START_HOURS / EVAL_WINDOW_HOURS 可以覆盖。
    eval_min_gain: int = 10
    eval_start_hours: int = 48
    eval_window_hours: int = 24

    def recollect(self, count: int | None, baseline: int | None) -> bool:
        """评论数比数据整理时涨得够多了吗——涨幅和绝对增量**两个闸门都要过**。

        乘法不写除法：基线是 0（整理时一条评论都没有）时天然退化成只看增量。
        """
        if count is None or baseline is None:
            return False
        return (count >= baseline * (1 + self.recollect_ratio)
                and count - baseline >= self.recollect_min_gain)

    def heat_tier(self, count: int, tags: "Tags") -> str | None:
        """按评论数算热度档位。返回 None 表示还够不上最低档。"""
        if count >= self.tier_super_hot:
            return tags.super_hot
        if count >= self.tier_hot:
            return tags.hot
        if count >= self.tier_evaluating:
            return tags.evaluating
        return None

    def surged(self, count: int | None, previous: int | None) -> bool:
        """这一轮算不算「起量」——涨幅和绝对增量**两个闸门都要过**。

        `previous is None` 一律判否，这一条最要紧：那是**第一次量这一行**
        （「上次评论数」还空着），手里只有一个孤零零的数字，没有任何速率信息。
        一张刚入册的老表里每条都有几百条评论，漏了这一条会给全表盖上同一个
        「起量时间」——正好是入册那天，而且是错的。

        两个闸门的分工，照掉量那一对的镜像来读：

        * 比例闸 `surge_ratio` 挡住「大体量帖子的正常增长」——
          1000 涨到 1100 是日常波动，不是起飞。
        * 绝对闸 `surge_min_gain` 挡住「小基数的假暴涨」——
          2 涨到 6 是 +200%，但那是三条评论的事。
          掉量那边用的是**基线**下限（跌之前得先有量），起量这边必须换成
          **增量**下限：起飞的基数按定义就是低的，拿基线卡会把真正的起量全滤掉。

        比例写成乘法不是除法：`previous` 为 0（上一轮真的量到 0 条）时
        除法要炸，而乘法天然退化成「只看绝对增量」，正是想要的语义。

        两个闸门都**含边界**（`>=`），和掉量那边的 `<=` 对称：100 → 50
        算腰斩，那么 40 → 60 也该算起量。散文里写「涨幅超 50%」是不准的，
        文档一律写 `≥`——边界差一档就够让一条真起量的行错过它唯一一次盖戳。
        """
        if count is None or previous is None:
            return False
        return (count >= previous * (1 + self.surge_ratio)
                and count - previous >= self.surge_min_gain)


@dataclass
class DigestFormat:
    """评论区快照的排版。计费按页不按条，所以能存多少存多少。

    ⚠️ 数据最小化：这一列会把**别人写的评论正文、昵称和 IP 属地**长期存进
    飞书。这些是个人信息，保留期、访问范围和跨境传输都该由你们的法务/信息
    安全先过一遍（见 docs/待验证清单.md）。两个开关给的是「不必改代码就能
    收窄」的能力：

        show_author_name=False   不落库昵称，只留评论正文
        show_ip_location=False   不落库 IP 属地

    环境变量 DIGEST_SHOW_AUTHOR_NAME / DIGEST_SHOW_IP_LOCATION 可以覆盖。
    默认保持原行为（都写），因为改默认值会让已经在跑的表突然少两列信息；
    要不要收窄是业务/合规决定，不是代码能替人做的决定。
    """

    max_comments: int = 8
    per_comment_chars: int = 40
    total_chars: int = 700
    show_like_count: bool = True
    show_ip_location: bool = True
    show_author_name: bool = True


@dataclass
class RefreshTiers:
    """分层刷新：越新的帖子刷得越勤。

    这不是一套调度代码，就是筛选时的一个条件：
    「发布时间落在这一层 且 最后更新时间早于 now - interval_hours」= 该刷了。
    """

    tiers: list[tuple[int, int]] = field(
        default_factory=lambda: [
            (2, 8),      # 发布 0-2 天：每 8 小时一次（风控和置顶的关键窗口）
            (7, 24),     # 3-7 天：每天一次
            (30, 72),    # 8-30 天：每 3 天一次
        ]
    )
    archive_after_days: int = 30     # 超过就不再自动刷，只保留手动触发
    # 「发布时间」空着、拿链接 ID 推发布时刻时的保守量：ID 在**排期**那一刻就有了，
    # 定时发布的帖子真正发出去要晚这么多天。按最晚可能的发布时刻算帖龄，
    # 推出来的帖龄只会偏小——宁可多刷几次，不会把还活着的帖子提前归档
    # （见 rows.Row.schedule_publish_ms）。14 天是两个平台定时发布的最长提前量，
    # 没在真表上核对过，见 docs/待验证清单.md C1。
    inferred_publish_margin_days: int = 14
    # 到期判断留的余量（分钟）：离到期只差这么一点的行，这一轮就算到期。
    #
    # 默认 0，给「一个服务每 5 分钟跑 queue && sweep」的标准部署：差几分钟的行
    # 下一个 5 分钟自然会刷到，用不着余量。
    #
    # sweep 一天只在固定几个时刻跑时（比如 UTC 00:05 / 08:05 / 16:05）必须设：
    # 「最近检查时间」记的是一行**处理完**的时刻，比 sweep 启动晚一两分钟；
    # 8 小时后下一轮 sweep 启动时它还差一两分钟才到期，就得再等一整轮——
    # 8 小时档实际变成 16 小时，24 小时档变成 32 小时，72 小时档变成 80 小时。
    # 余量要盖过一轮 sweep 跑完的时长再加上启动漂移，30 就够了。
    # 不会多刷：余量最多算到间隔的一半，到期的行在两个 sweep 之间本来就刷不到。
    # 评估中的 24 小时窗口（Thresholds.eval_window_hours）用同一个余量，见 window_reached。
    # 环境变量 DUE_SLACK_MINUTES 覆盖。
    due_slack_minutes: int = 0

    def slack_hours(self, interval_hours: float) -> float:
        """这个间隔实际让出的余量（小时）。最多让到间隔的一半——
        配错成一个很大的数，也不会变成每一轮都刷。"""
        return min(self.due_slack_minutes / 60, interval_hours / 2)

    def window_reached(self, elapsed_hours: float, interval_hours: float) -> bool:
        """过了这么久，算不算到了这个间隔（算上余量）。到期判断和评估中的
        增长窗口共用这一个口径——两边对「满没满」说法不一，一行就会被刷了
        却不判，或者判了却还没到刷的时候。"""
        return elapsed_hours >= interval_hours - self.slack_hours(interval_hours)

    def interval_hours_for_age(self, age_days: float) -> int | None:
        """返回该年龄的帖子应有的刷新间隔；None 表示已归档。

        **档位按「完整天数」算**（29.7 天算 29 天），和飞书公式里的
        `DATEDIF(…, "D")` 是同一个口径。以前这里拿浮点天数直接比，于是
        「发布 2.5 天」在代码里已经进了 24 小时档、而表里那列公式
        （DATEDIF 得 2）还显示 8 小时档——运营看到的下次检查时间和机器
        真正的判断差一整天，而且没有任何地方能看出这个差别。
        代价是每篇笔记一生多刷三四次（跨档那天多刷几轮），换的是
        「表里写的时间就是真的」。

        归档界线由 archive_after_days 决定；tiers 只决定归档前的刷新节奏，
        超出最后一档年龄但还没到归档线的，沿用最后一档的间隔。
        （默认两者都是 30 天，行为不变；把 archive_after_days 调大才有差别。）
        """
        whole_days = math.floor(age_days)
        if whole_days > self.archive_after_days:
            return None
        for max_age_days, interval_hours in self.tiers:
            if whole_days <= max_age_days:
                return interval_hours
        return self.tiers[-1][1] if self.tiers else None

    def fastest_interval_hours(self) -> int | None:
        """最快的那一档间隔。从没刷过、或者「最近检查时间」是脏数据时用它兜底。
        （帖龄算不出来的行以前也用它兜底，现在不自动巡查了，见
        rows.Row.refresh_interval_hours。）

        「发布时间那一格是空的」以前等于**无条件到期**——`is_due` 在看
        「最近检查时间」之前就返回 True，于是这一行每一轮 cron（5 分钟）
        都重刷一次，一条小红书一天能烧掉二十块，而且每轮都占掉
        MAX_RECORDS_PER_RUN 的名额，把真正到期的行顶到下一轮。
        兜底成最快的那一档，既保留「宁可多刷也别让它永远不更新」的初衷，
        又给了它一个上界。
        """
        return min((hours for _days, hours in self.tiers), default=None)

    def slowest_interval_hours(self) -> int | None:
        """最慢的那一档间隔。已失效的行从这里起步退避（见 rows.Row.gone_backoff_hours）。"""
        return max((hours for _days, hours in self.tiers), default=None)

    def kept_interval_hours(self) -> int | None:
        """「老帖继续查」名单上的帖子满归档天数之后按几小时查：最后一档（默认 8–30 天那一档，
        72 小时）。这张表在注册表里改过「8天起间隔小时」就是改过的那个数（apply_overrides
        改的正是这一档）。一档都没配 = None，不查（见 rows.Row.refresh_interval_hours）。"""
        return self.tiers[-1][1] if self.tiers else None

    def describe(self) -> str:
        """给人看的刷新节奏：「0–2 天每 8 小时 · 3–7 天每 24 小时 · 8 天起每 72 小时 ·
        满 30 天归档」。面板项目卡和改参数的回执都用它——运营要能一眼核对
        「我刚改的那个数，机器现在是不是就按它在跑」。"""
        if not self.tiers:
            return "不自动刷新"
        parts = []
        start = 0
        for index, (max_age_days, hours) in enumerate(self.tiers):
            last = index == len(self.tiers) - 1
            span = f"{start} 天起" if last else f"{start}–{max_age_days} 天"
            parts.append(f"{span}每 {hours:g} 小时")
            start = max_age_days + 1
        parts.append(f"满 {self.archive_after_days} 天不再自动查")
        return " · ".join(parts)


@dataclass
class Safety:
    """防误伤参数。这一组的每个默认值都是为了「宁可少报，不可错报」。"""

    # 连续多少次取不到才敢判「已失效」。一次网络抖动就把好帖子标成风控，
    # 运营会全线停投，信任一旦丢了就补不回来。
    strikes_before_gone: int = 2

    # 一批里判定为「失效」的比例超过这个数（且样本够大）就整批作废。
    # 几百条笔记不可能在同一小时里被集体删除 —— 那是上游故障或话术改版。
    breaker_gone_ratio: float = 0.2
    breaker_min_sample: int = 10

    # 小样本的第二道熔断：比例闸门在样本 <10 时完全不生效，而 queue 模式
    # 的一批经常只有三五行。如果这一批里**每一行都失败、且失败原因是同一个
    # 错误码**，那是上游 schema 漂移的典型形态（比如所有笔记都被译成
    # empty_shell），不是这三五条内容恰好同时被删。达到这个行数就熔断。
    breaker_uniform_min_sample: int = 3

    # 熔断**不是**作废重来，是「记一次失败，过这么久再看一次」。
    # 熔断轮照常盖「最近检查时间」、连续失败次数 +1、不改流量状态、不清排队勾；
    # 这段时间内这些行谁都不接（排队勾也不接），到点复查一次——还取不到
    # 就按两击定罪判「已失效」往下走。
    #
    # 以前熔断轮什么都不写、下一轮原样重刷，cron 每 5 分钟一轮，同一批行
    # 每轮重刷、每轮再熔断，一天烧两百多块，而且没有任何东西让它停下来
    # （2026-09「LNKT复查」表，50 行 × ¥0.81 × 每 5 分钟）。
    # 1 小时够 TikHub 这种通道级抖动恢复；真是内容集体没了，1 小时后照样判得出来。
    breaker_recheck_hours: float = 1.0

    # 同一家通道的同一个接口（平台 × 用途：小红书评论、小红书详情……）**连续**这么多次
    # 「收了钱、却回了一份认不出的响应」（HTTP 200 但契约坏了：no_data / unexpected_shape），
    # 本轮这一步就不再打它，直接走备胎；同平台别的接口照旧（runner.ContractWatch）。
    # 上游改版的时候每一行都会这样：以前是每一行先付主通道一次钱、再付备胎一次钱，
    # 一轮 300 行小红书白扔 ¥21.6。
    # 只在**还有备胎**时才停：没有备胎的话停掉它只是把同样的钱挪到下一轮花，
    # 还会把这一轮报成故障。
    contract_failures_before_disable: int = 3

    # 同一行在这个时间窗内刚成功刷过就跳过，不花积分。
    # 有人连点 200 次按钮 = 1 次真实调用。
    cooldown_seconds: int = 90


@dataclass
class Budget:
    """单次运行的硬预算。**在发请求之前**预留，不是事后统计。

    没有它的时候，单轮费用是没有上界的：所有行同时被勾上「排队刷新」、
    首次上线全表到期、「最近检查时间」列被误清空，任意一个都会让一轮
    把整张表刷一遍。文档里写着「queue 每轮 ≤40 行」，代码里从来没有这条限制。

    三个闸门任一触顶就停止派发新行，**已到手的结果照常写回**，
    没轮到的行保持 queued / 到期状态，下一轮自然继续。

    0 = 不限（保持老行为）。默认给 records 一个上界、金额留给部署方按
    自己的规模填——一个拍脑袋的金额上限比没有上限更容易误伤。

    **三个闸门的强度不一样，别当成一回事：**

    * `max_yuan_per_run` 是**硬上限**。预留按「这一行可能被收到的最多的钱」算
      ——主通道收了钱却没给出能用的结果、再降到备胎，是两家都收，预留的是
      两家之和，不是贵的那一家（rows._call_price）——跑完再按实际开销退还
      差额。没预留的只剩两种要先撞上别的故障才会出现的账：读超时那几次
      「发出去了没回答」按已扣费记的，和限流退避之后重打的那一次；真撞上时
      这一行最多比预留多记一次主通道的单价，照实入账，后面的行按真实余量放行。
    * `max_calls_per_run` 记的是**实际发出的 HTTP 请求数**（含传输层重试和
      降级到备胎的那几次）。预留按「计划调用数 × 可用通道数」算，覆盖降级；
      但传输层的重试（最多 3 次，只在网络故障/5xx 上发生）无法提前预留，
      所以单行最多会超出它自己的重试次数，超出部分在下一行的闸门上体现。
      要卡死钱就用金额闸门。
    * `max_records_per_run` 是精确的行数闸。
    """

    max_records_per_run: int = 0
    max_calls_per_run: int = 0
    max_yuan_per_run: float = 0.0

    def describe(self) -> str:
        parts = []
        if self.max_records_per_run:
            parts.append(f"最多 {self.max_records_per_run} 行")
        if self.max_calls_per_run:
            parts.append(f"最多 {self.max_calls_per_run} 次调用")
        if self.max_yuan_per_run:
            parts.append(f"最多 ¥{self.max_yuan_per_run:.2f}")
        return "、".join(parts) or "无上限"


@dataclass
class Channels:
    """双通道：每个平台走哪几家数据供应商，按顺序降级。

    默认两个平台都优先 TikHub，SocialDataX 作备胎。理由（都是实测的，
    完整对比见 docs/供应商对比.md）：

    * 抖音便宜 93%（¥0.10 → ¥0.0072 一次），小红书便宜 28%
    * TikHub 的置顶标记藏在 `show_tags_v2` 里，名字不叫 is_pinned，但确实有，
      而且实测准（2026-08、2026-09 各验过一次）
    * ⚠️ **备胎不是等价替身**：SocialDataX 的 `is_pinned` 实测是错的——对真正
      置顶的评论也返回 false（2026-09-21，同一条 comment_id 两家对打），
      而且它把评论正文里的蓝词标记 `#词[搜索高亮]#` 也抹平了。所以走备胎的
      那几轮，「置顶状态」按设计**完全不碰**（见 providers.XHS_COMMENT_CAPABILITIES），
      蓝词也扫不到。降级保的是「评论数/评论内容/负面词这条主线不断」，
      不是「什么都不少」——主通道余额别断，这是省不掉的运维动作
    * SocialDataX 的错误码是有契约的（1006 封控 / 1008 已删除，
      厂商自己标了「不要重试」），TikHub 没有这张表。所以它更适合当备胎：
      平时不花钱，主通道挂了或余额空了立刻顶上

    降级只在**主通道自己有问题**时发生（网络故障、Key 失效、余额耗尽），
    不会因为「这条笔记没了」而去第二家再花一次钱——那是行级结论，不是故障。

    只想用一家：把列表写成单元素即可，行为和改造前完全一致。
        settings.channels.order = {"xhs": ["socialdatax"], "douyin": ["socialdatax"]}
    """

    order: dict[str, list[str]] = field(default_factory=lambda: {
        "xhs": ["tikhub", "socialdatax"],
        "douyin": ["tikhub", "socialdatax"],
    })

    def for_platform(self, platform: str) -> list[str]:
        return list(self.order.get(platform) or ["socialdatax"])

    def all_names(self) -> list[str]:
        seen: list[str] = []
        for names in self.order.values():
            for name in names:
                if name not in seen:
                    seen.append(name)
        return seen

    def primary(self, platform: str) -> str:
        names = self.for_platform(platform)
        return names[0] if names else "socialdatax"


@dataclass
class Display:
    """日志里时间怎么显示。**只影响给人看的文字，不影响任何判定或日期列的值。**

    这一段存在的理由是「日志和表对不上」这个具体的坑：

    * 表里的「最近检查时间」是飞书按**租户时区**渲染的（国内租户 = 北京时间）
    * Railway / GitHub Actions 的日志时间戳是**容器的 UTC**

    两边差 8 小时，谁去对都会觉得对不上。所以运行日志里的每一个时间
    都按这里的偏移打印一遍，让日志里看到的时刻和表里那一格**逐字相同**。

    用固定偏移而不是 IANA 时区名，是因为 `zoneinfo` 依赖系统 tzdata，
    精简容器里经常没有——一个日志格式化的小功能不该让整轮跑不起来。
    中国不实行夏令时，固定 +8 就是正确答案；别的时区按需改
    `DISPLAY_UTC_OFFSET`（支持 5.5 这样的半小时偏移）。
    """

    utc_offset_hours: float = 8.0

    def tz(self) -> timezone:
        return timezone(timedelta(hours=self.utc_offset_hours))

    def label(self) -> str:
        """时区标签，例如 +08 / +05:30 / -03。"""
        total = round(self.utc_offset_hours * 60)
        sign = "-" if total < 0 else "+"
        hours, minutes = divmod(abs(total), 60)
        return f"{sign}{hours:02d}" + (f":{minutes:02d}" if minutes else "")

    def clock(self, moment: datetime) -> str:
        """只有时分秒。给逐行进度用——同一轮里日期不会变，占宽度没意义。"""
        return moment.astimezone(self.tz()).strftime("%H:%M:%S")

    def stamp(self, moment: datetime) -> str:
        """完整时刻 + 时区标签。给一轮的开跑/收尾这种关键节点用。"""
        return f"{moment.astimezone(self.tz()):%Y-%m-%d %H:%M:%S} {self.label()}"

    def minute(self, moment: datetime) -> str:
        """到分钟、不带时区标签——和表里日期列显示的样子一样。
        写进文本列给人看的时刻用它（「蓝词来源」）。"""
        return f"{moment.astimezone(self.tz()):%Y-%m-%d %H:%M}"


@dataclass
class Settings:
    fields: FieldNames = field(default_factory=FieldNames)
    tags: Tags = field(default_factory=Tags)
    comment_status: CommentStatus = field(default_factory=CommentStatus)
    negative_status: NegativeStatus = field(default_factory=NegativeStatus)
    pin_status: PinStatus = field(default_factory=PinStatus)
    collation_status: CollationStatus = field(default_factory=CollationStatus)
    blue_word_shot: BlueWordShot = field(default_factory=BlueWordShot)
    thresholds: Thresholds = field(default_factory=Thresholds)
    digest: DigestFormat = field(default_factory=DigestFormat)
    refresh: RefreshTiers = field(default_factory=RefreshTiers)
    safety: Safety = field(default_factory=Safety)
    channels: Channels = field(default_factory=Channels)
    budget: Budget = field(default_factory=Budget)
    display: Display = field(default_factory=Display)
    # 这张表不往「蓝词字段」里记的词（竞品名之类）。按表配：登记表里的
    # 「蓝词排除词」那一格，见 registry.apply_overrides 和 analyze.excluded_by。
    blue_word_excludes: tuple[str, ...] = ()

    # 小红书「最新」排序也扫一页（2026-10-30 运营要的）：None = 不扫（老行为）；
    # N = 这一轮评论数超过 N 条的小红书帖子，在默认排序那一页之外再取一页按时间
    # 倒序的（10 条），负面词两页一起查。默认排序第一页被自家铺的评论、高赞评论
    # 占满时，新冒出来的负面评论排不进去，只看默认那一页就扫不到。
    #
    # 只对小红书：抖音评论接口没有排序参数（两家都是，见 docs/待验证清单.md）。
    # 每扫一次多一次评论调用的钱（TikHub ¥0.072），所以按表配：登记表里的
    # 「最新评论门槛」那一格，见 registry.apply_overrides。开了的表，扫到的负面
    # 评论攒着，点了「已处理」才收（见 negatives.py）——最新那一页翻得快，
    # 下一轮它可能已经被新评论挤出去了，不能因为这一轮没看到就当没事了。
    latest_comments_over: Optional[int] = None

    # 展开楼中楼（2026-11-05 运营要的，小红书、抖音都管）：0 = 不展开（老行为）；N = 每查一次，
    # 挑回复比露出来的多的一级评论（按藏着的回复数从多到少），最多 N 条，每条
    # 多取一页它下面的回复，负面词一起查。
    #
    # 不展开也照样查**露出来的那几条**回复：评论页本来就带着每条一级评论下面
    # 直接显示的那 1–3 条（providers._xhs_comment_items），不花钱。这一项管的是
    # 「回复多、负面藏在折叠里」的那种（TUGE：负面全在别人评论下面的回复里）。
    #
    # 每展开一条多一次调用的钱（TikHub 楼中楼接口和各自的评论接口同价：小红书
    # ¥0.072、抖音 ¥0.0072），所以按表配：登记表里的「楼中楼展开条数」那一格，
    # 见 registry.apply_overrides。只有 TikHub 有这个接口，降到备胎的那一轮不展开；
    # 抖音还得有作品 ID（短链展不开的行不展开）。抖音评论没有作者标记，贴主的
    # 回复靠账号 ID 对 detail 里发视频的账号排除（analyze.by_post_author）。开了的表，扫到的负面评论
    # 攒着，点了「已处理」才收（见 negatives.py）——每轮展开的不一定是同几条。
    reply_pages_per_post: int = 0

    # 这张表开没开「搜索检查」（2026-11-16 加）。按表配：登记表里的「搜索检查」
    # 那个复选框，见 registry.apply_overrides。默认关——关着的表，「搜索关键词」
    # 那一列缺了体检不报、「补齐缺的列」不建，试跑（面板那一栏 / cli.py search-trial）也不读它。
    # 巡查本身不看这个开关；sweep 收尾的日检（search_daily.py，2026-12 加）看：owner 设了
    # SEARCH_VISIBILITY_MONTHLY_CAP_YUAN 的话，每天按开了的表的词查一遍，算在每月上限里。
    search_check: bool = False

    # 小红书笔记发布多少天内额外调一次 detail。**默认 0 = 不调。**
    #
    # 这个调用原本只为「点赞数/收藏数」两列而存在，而那四列已经去掉了
    # （运营确认不看）。它占月成本的 39%——每天 100 条笔记的量级下
    # 是 ¥2,592/月，买的东西全部落不到表里，所以默认关掉。
    #
    # 关掉之后**小红书**失去两样（抖音不受影响，它的 detail 是恒定追加的）：
    # 1. 「仅作者可见」这种风控的**唯一**证据（2026-09-14 实测）：笔记被限制后
    #    发帖人自己看得到、别人点开是「笔记不存在」，评论接口照常返回（笔记
    #    没删，评论都在），只有 detail 回一个 `model_type: "error"` /
    #    `Note is not available` 的占位——providers 把它译成审核标记，
    #    analyze.decide 据此打「风控中」。关掉 detail 这种风控基本看不见（例外：
    #    评论接口「有数没条」的行会补查一次，见下面 hidden_comments_detail；
    #    要全部看见开下面的 visibility_check，它不看帖龄）。
    #    （in_censor 本身的语义仍没验过，只见过 false。）
    # 2. 「确定性」的死讯。detail 返回空 data 是 definitive=True，一轮定罪；
    #    只有评论接口时退回 definitive=False 的空壳启发式，走两击定罪，
    #    在 0-2 天档（每 8 小时一轮）意味着晚约 16 小时确认。
    #
    # 判定链路一点没变：打标签、评论状态、负面词、置顶全都只看评论接口。
    # 想要回来就把这个值调回 7（或 2 —— 风控和删帖最可能发生在头两天）。
    # 生产 2026-12-15 起按 D-224 设 DETAIL_WITHIN_DAYS=7（盯发布后 7 天高危窗口，
    # 代替全帖龄的 visibility_check）；代码默认值不变。
    detail_within_days: int = 0

    # 小红书评论接口说「有 N 条评论」、却一条都不给（analyze.comments_hidden）时，
    # 当场多发一次 detail，看这篇对外还看不看得到（runner._check_visibility）。
    # **默认开。** 环境变量 HIDDEN_COMMENTS_DETAIL=0 关。
    #
    # 为什么（2026-12-09）：BJS 一条帖子电脑、手机都打不开，TikHub 评论接口却回
    # 「评论数 1、作者和排序策略都在、评论列表是空的」——不是空壳，巡查写「正常」。
    # 「对外不可见」评论接口看不出来，只有 detail 看得出（2026-09-14 实测：回
    # 「Note is not available」占位），而 detail 平时关着（上面 detail_within_days）。
    # 「有数没条」正是这种帖子在评论接口上露出来的样子，又很少见（12-08 那 14 个
    # 小时 179 行里 3 行），只给它们补这一次：一行 ¥0.072，一天几毛钱。
    #
    # detail 回占位（审核标记）→ 打「风控中」（只回「当前内容存在限制无法展示」的除外，那是数据通道看不到、
    # 别人打得开，2026-12-14 起算没查成，见 providers.RESTRICTED）；查不到 → 不打风控中（2026-12-09 起风控中留给人工判的
    # 内容被封），两击定罪：第 1 次流量状态「疑似受限」，1 小时后复查仍查不到判「已失效」+「待确认」；
    # detail 查得到笔记本体 → 诊断里说一句「对外可见，看不到的只是评论」。
    # 行上已经挂着「风控中」的照样查（同篇几行共用一次取数，按标签挑会漏；恢复可见时
    # 诊断会说一句）；计划里本来就有 detail 的（表开了 detail_within_days）用那一次，不多发。
    hidden_comments_detail: bool = True

    # 可见性检查：小红书**每次**巡查都多调一次 detail，看这篇对外还打不打得开。
    # **默认关**，环境变量 VISIBILITY_CHECK=1 开。生产 2026-12-09 开过，2026-12-15 起
    # 按 D-224 关闭，改用 DETAIL_WITHIN_DAYS=7 + HIDDEN_COMMENTS_DETAIL=1。
    #
    # 为什么（2026-12-09 用两篇测试帖实测，docs/待验证清单.md §8c）：帖子被藏起来
    # （仅自己可见、被平台限制）时，评论接口和一篇正常帖**一模一样**——作者 id、
    # 排序策略都在，没评论的回「还没有评论哦」，有评论的照常回评论。只有 detail
    # 说「该笔记已被用户删除或隐藏，无法查看」。上面 hidden_comments_detail 那条窄路
    # 只抓得到「有数没条」的那一种；零评论的、评论照常显示的，运营不手点就永远发现
    # 不了，品牌先点到更糟。
    #
    # 判法（runner._check_visibility）：评论页是正常形态、detail 却查不到 → 打
    # 「风控中」（机器写诊断，请人工确认），**不判已失效**——detail 自己也分不清删了
    # 还是藏了（它的原话就是「删除或隐藏」），刚删的帖评论接口也还是正常形态。评论页
    # 是空壳的照旧走 _confirm_gone 判已失效。detail 查得到 → 行上挂着风控中时说一句
    # 「对外可见」，运营确认后可以摘。
    #
    # 钱：小红书每次巡查从 ¥0.072 变 ¥0.144（翻倍），按 12-08 的量一个月多 ¥600 左右。
    # 单轮金额上限（MAX_YUAN_PER_RUN）要跟着翻倍，不然批量刷新会被拆成更多轮。
    # 和 detail_within_days 叠加时只发一次（都只是「计划里有没有 detail」）。
    visibility_check: bool = False

    def xhs_detail_window_days(self) -> float:
        """小红书计划里排 detail 的帖龄窗口（天）：开了可见性检查就是全部帖龄。

        plan_calls 和成本估算（tools/estimate_cost.py）都按它算，两边口径一致。
        """
        if self.visibility_check:
            return float("inf")
        return float(self.detail_within_days)

    # SocialDataX 官方 skill 明文要求最多 3 并发，不要突发请求。留一档余量。
    max_concurrency: int = 2

    # 单次运行的软截止。给受执行时限约束的运行时准备（曾经的扣子代码
    # 节点硬上限 60 秒，默认 45 由此而来）；Railway 独立服务跑批量时
    # cli 会用环境变量 SOFT_DEADLINE_SECONDS（默认 0 = 不限）覆盖。
    soft_deadline_seconds: float = 45.0

    # 评论默认排序最多拿几页（W-66，2026-12-15 加）。**默认 1 = 不翻页（0 元新增成本）**。
    # 设为 > 1 时，必须同时设正数的 `comment_extra_monthly_cap_yuan`（按北京时间自然月封顶，默认 0 = 关），
    # 第 1 页成功后钉死同一家通道向后翻页（不跨供应商传 cursor，每页单独走定点数预算预留）；
    # 置顶、评论状态、评论区快照和蓝词仍只看第 1 页，多翻回的评论只进「评论区明细」与读者评论拆分列。
    comment_max_pages: int = 1
    comment_extra_monthly_cap_yuan: float = 0.0
    # 月账本文件（COMMENT_EXTRA_STATE_PATH）：只给本地或 VPS 的持久目录用。Railway 上留空，
    # 账本存进登记表 base 的「面板设置」；在 Railway 上指到挂载的 Volume 以外，cli 这一轮就不翻页
    # （每轮新容器，文件账本留不住，月上限会变成每轮上限，见 cli._ephemeral_ledger）。
    comment_extra_state_path: str = ""
