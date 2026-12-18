"""「行业知识」页的「自动起草」（2026-12-18 续）：采小红书（knowledge_collect）、面板这头收拾单子和转一手
（ops_knowledge 的 draft）、页面上那一块（knowledge_view）。

全部离线：TikHub、SocialDataX 是注入的假 `send`（组包、SocialDataX 的解包走真的 providers 那一层），写作台是假的，
「面板设置」是内存里的一格。搜索词、标题、评论、名字、钥匙都是编的。
"""

import json
import unittest

from tests.test_ops_desk import FakeSend
from tests.test_ops_knowledge import (
    NAME,
    FakeDesk,
    body_of,
    desk,
    ok,
    render,
    with_detail,
)
from xhsearch import knowledge_collect as kc
from xhsearch import knowledge_view, ops_desk, ops_knowledge, providers
from xhsearch.protocol import Err, Failure, Ok

SEED_A, SEED_B = "示例搜索词甲", "示例搜索词乙"
TITLE_SECRET = "只在笔记标题里出现的字"
COMMENT_SECRET = "只在评论里出现的字"
NOW = 1_797_000_000.0          # 2026-12 里的某一刻（北京时间）


TIK, SDX = providers.TIKHUB, providers.SOCIALDATAX
KEYS = {TIK: "tik-key", SDX: "sdx-key"}
ONLY_TIK = {TIK: "tik-key"}


def note(i, *, likes="10", comments="3", ad=False, title=None):
    return {"note_id": f"{i:024x}", "ad": ad,
            "detail": {"title": title if title is not None else f"笔记{i}", "liked": likes, "comments": comments}}


def search_page(*notes):
    return Ok({"notes": list(notes), "items": len(notes)})


def comment_page(*items):
    return Ok({"items": list(items)})


def comment(text, likes=0, *, author=False):
    return {"content": text, "like_count": likes, "is_pinned": False, "is_author_comment": author}


def _sdx(purpose, raw):
    """SocialDataX 的原始回包 → 过一遍 providers 真的那一层解析（看解出来的形状 collect 认不认）。"""
    return providers.get_provider(SDX).parse("xhs", purpose, 200, "application/json", json.dumps(raw), "req", "")


def sdx_search_page(*numbers):
    """SocialDataX 搜索那一页：只有笔记号和广告标记（负数 = 广告位），没有标题、赞数。"""
    return _sdx(providers.SEARCH, {"items": [{"note_id": f"{abs(n):024x}", "is_ad": n < 0} for n in numbers],
                                   "next_page_token": "", "points": {"cost": 10}})


def sdx_comment_page(*items):
    return _sdx(kc.COMMENTS, {"items": list(items), "next_page_token": "", "points": {"cost": 10}})


DOWN = Err(Failure.TRANSPORT, "timeout", "读超时")


class Vendor:
    """一家假的接口：按（用途, 词或笔记号）回编好的，表里没有的回空的一页（接口是通的，就是没有）。
    `down`：每个请求都像挂死那样等满超时、重试一回还是没回（两次尝试都算发出去了）；`fail`：这几个请求回没通；
    `flaky`：这几个请求头几次没通、之后照表回；`boom`：这几个请求直接抛。"""

    def __init__(self, searches=None, comments=None, *, down=False, fail=(), flaky=None, boom=()):
        self.searches = searches or {}
        self.comments = comments or {}
        self.down = down
        self.fail = set(fail)
        self.flaky = dict(flaky or {})
        self.boom = set(boom)

    def answer(self, purpose, what):
        if self.down or what in self.fail:
            return DOWN
        if self.flaky.get(what):
            self.flaky[what] -= 1
            return DOWN
        if what in self.boom:
            raise RuntimeError("连不上")
        if purpose == providers.SEARCH:
            return self.searches.get(what, search_page())
        return self.comments.get(what, comment_page())


class FakeXhs:
    """替 providers.send_with_retry：每家一份 Vendor。照真的那样：先用真的那一层组包（参数两家都得认、钥匙对得上），
    每次尝试先 reserve_attempt、拿不到就不发；没通的请求重试一回（max_attempts=2），每次尝试等满超时（记在 elapsed）。"""

    def __init__(self, tikhub=None, socialdatax=None):
        self.vendors = {TIK: tikhub or Vendor(), SDX: socialdatax or Vendor()}
        self.calls = []                 # 每个请求一条：(用途, 词或笔记号, 哪家)
        self.attempts = 0
        self.elapsed = 0.0

    def __call__(self, provider, key, platform, purpose, arguments, *, timeout, max_attempts, reserve_attempt):
        assert platform == "xhs" and key == KEYS[provider], (provider, key)
        provider_obj = providers.get_provider(provider)
        provider_obj.build(key, platform, purpose, arguments)
        price = provider_obj.yuan_per_call(platform, purpose)
        what = arguments.get("keyword") or arguments.get("note_id")
        result = Err(Failure.UNKNOWN, providers.BUDGET_EXCEEDED_CODE, "没额度")
        sent = 0
        for _ in range(max_attempts):
            ticket = reserve_attempt(1, price)
            if ticket is None:
                return providers.AttemptOutcome(result, attempts=sent, budget_blocked=True)
            if not sent:
                self.calls.append((purpose, what, provider))
            sent += 1
            self.attempts += 1
            result = self.vendors[provider].answer(purpose, what)
            ticket.commit()
            if result is DOWN:
                self.elapsed += timeout
                continue
            break
        return providers.AttemptOutcome(result, attempts=sent, billed_calls=sent)

    def by(self, provider):
        return [(purpose, what) for purpose, what, p in self.calls if p == provider]


def FakeTikHub(searches=None, comments=None, **kw):
    """只有 TikHub 那一家在回（SocialDataX 那一家空着）。"""
    return FakeXhs(Vendor(searches, comments, **kw))


class MemStore:
    def __init__(self, value=None, *, fail=False):
        self.value = value
        self.fail = fail
        self.writes = 0

    def update_json(self, key, change, default):
        assert key == kc.KEY_SPEND
        if self.fail:
            raise OSError("飞书挂了")
        current = self.value if self.value is not None else default
        self.value = json.loads(json.dumps(change(current)))
        self.writes += 1
        return self.value


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


def price(vendor=TIK):
    got = providers.get_provider(vendor)
    return max(got.yuan_per_call("xhs", p) for p in (providers.SEARCH, kc.COMMENTS))


# ---------- 小件 ----------


class TestSmallParts(unittest.TestCase):
    def test_cap_from_env(self):
        cases = {None: 50.0, "": 50.0, "  ": 50.0, "abc": 50.0, "-3": 50.0, "nan": 50.0, "inf": 50.0,
                 "0": 0.0, "12.5": 12.5, "5000": 1000.0}
        for raw, want in cases.items():
            env = {} if raw is None else {kc.CAP_ENV: raw}
            self.assertEqual(kc.cap_from_env(env), want, raw)

    def test_clean_seeds(self):
        self.assertEqual(kc.clean_seeds(""), [])
        self.assertEqual(kc.clean_seeds(None), [])
        self.assertEqual(kc.clean_seeds(f"{SEED_A}、{SEED_B}，{SEED_A}\n ; "), [SEED_A, SEED_B])
        self.assertEqual(kc.clean_seeds([" 甲  乙 ", "丙"]), ["甲 乙", "丙"])
        self.assertIsNone(kc.clean_seeds("、".join(f"词{i}" for i in range(6))), "最多 5 个")
        self.assertIsNone(kc.clean_seeds("字" * 21), "每个最多 20 字")
        self.assertIsNone(kc.clean_seeds([1]))
        self.assertIsNone(kc.clean_seeds({"a": 1}))

    def test_likes_of(self):
        cases = [(12, 12), ("12", 12), ("1.2万", 12000), ("3w+", 30000), ("999+", 999), ("2k", 2000), ("", 0),
                 (None, 0), ("赞", 0), (True, 0), (-5, 0), (float("nan"), 0)]
        for raw, want in cases:
            self.assertEqual(kc.likes_of(raw), want, raw)

    def test_beijing_month(self):
        self.assertEqual(kc.beijing_month(1_798_758_000.0), "2027-01", "UTC 12-31 23:00 = 北京 1 月 1 日早上")


# ---------- 账本 ----------


class TestLedger(unittest.TestCase):
    def test_reserve_then_settle(self):
        store = MemStore()
        ledger = kc.Ledger(lambda: store, 10.0, clock=Clock())
        self.assertEqual(ledger.reserve(1.5), (True, 0.0))
        self.assertEqual(store.value, {"month": "2026-12", "yuan": 0.0, "held": 1.5, "runs": 0})
        ledger.settle(1.5, 0.43)
        self.assertEqual(store.value, {"month": "2026-12", "yuan": 0.43, "held": 0.0, "runs": 1})

    def test_over_the_cap_is_refused_and_counts_what_is_held(self):
        store = MemStore({"month": "2026-12", "yuan": 8.0, "held": 1.5, "runs": 3})
        ledger = kc.Ledger(lambda: store, 10.0, clock=Clock())
        self.assertEqual(ledger.reserve(1.0), (False, 9.5))
        self.assertEqual(store.value["held"], 1.5, "拿不到就不动账")
        self.assertEqual(ledger.reserve(0.5), (True, 9.5))

    def test_new_month_starts_from_zero(self):
        store = MemStore({"month": "2026-11", "yuan": 49.0, "held": 1.0, "runs": 9})
        ledger = kc.Ledger(lambda: store, 10.0, clock=Clock())
        self.assertEqual(ledger.reserve(2.0), (True, 0.0))
        self.assertEqual(store.value, {"month": "2026-12", "yuan": 0.0, "held": 2.0, "runs": 0})

    def test_junk_in_the_cell_is_read_as_nothing(self):
        for junk in ("坏了", [], {"month": "2026-12", "yuan": "x", "held": None}):
            store = MemStore(junk)
            self.assertEqual(kc.Ledger(lambda s=store: s, 10.0, clock=Clock()).reserve(1.0), (True, 0.0))


# ---------- 采 ----------


class TestCollect(unittest.TestCase):
    def test_one_search_page_and_the_hottest_notes_comments(self):
        notes = [note(1, likes="5"), note(2, likes="1.2万"), note(3, likes="300"), note(4, likes="40"),
                 note(5, ad=True), note(6, title=""), note(7, likes="9", comments="0")]
        tik = FakeTikHub(
            searches={SEED_A: search_page(*notes)},
            comments={f"{2:024x}": comment_page(comment("一般", 1), comment("最热的", 99), comment("作者说", 500, author=True),
                                                comment("最热的", 3), comment("   ")),
                      f"{3:024x}": comment_page(comment("第二篇的评论", 2)),
                      f"{4:024x}": comment_page()})
        budget = kc._Budget(kc.worst_calls(1))
        got = kc.collect([SEED_A], keys=KEYS, budget=budget, send=tik, clock=Clock())
        self.assertEqual(got["v"], 1)
        self.assertEqual(got["source"], "xhs")
        self.assertTrue(got["collected_at"].startswith("20"))
        self.assertEqual(got["queries"], [{"q": SEED_A, "notes": 5}], "广告位、没标题的不留")
        self.assertEqual([n["title"] for n in got["notes"]], ["笔记1", "笔记2", "笔记3", "笔记4", "笔记7"])
        by_title = {n["title"]: n for n in got["notes"]}
        self.assertEqual(by_title["笔记2"]["comments"], ["最热的", "一般"], "按赞排、作者的不要、重复和空的不要")
        self.assertEqual(by_title["笔记2"]["likes"], 12000)
        self.assertEqual(by_title["笔记1"]["comments"], [], "只看赞最多的 3 篇（评论数是 0 的不看）")
        self.assertTrue(all(n["text"] == "" for n in got["notes"]), "搜索结果本来就不带正文")
        self.assertEqual(set(got["notes"][0]), {"q", "title", "text", "likes", "comments"}, "不带作者、笔记号、链接")
        self.assertEqual([c[0] for c in tik.calls], ["search", "comments", "comments", "comments"])
        self.assertEqual(tik.by(SDX), [], "TikHub 通着就不碰 SocialDataX（配了钥匙也不碰）")
        self.assertEqual((got["via"], got["down"]), ([TIK], []))
        self.assertEqual(budget.sent, 4)
        self.assertAlmostEqual(budget.yuan, 4 * price())

    def test_budget_stops_the_calls_and_keeps_what_was_found(self):
        tik = FakeTikHub(searches={SEED_A: search_page(note(1), note(2)), SEED_B: search_page(note(3))},
                         comments={f"{1:024x}": comment_page(comment("评论"))})
        budget = kc._Budget(2)
        got = kc.collect([SEED_A, SEED_B], keys=KEYS, budget=budget, send=tik, clock=Clock())
        self.assertEqual(len(tik.calls), 2, "次数用完就停，不算哪家没通、也不换家")
        self.assertEqual(budget.sent, 2)
        self.assertEqual([q["notes"] for q in got["queries"]], [2, 0])
        self.assertEqual((got["via"], got["down"]), ([TIK], []))

    def test_a_blip_is_tried_again_on_the_same_vendor(self):
        tik = FakeTikHub(searches={SEED_A: search_page(note(1)), SEED_B: search_page(note(3))},
                         flaky={SEED_A: 2}, boom={f"{3:024x}"})      # 一次请求里两次尝试都没通
        got = kc.collect([SEED_A, SEED_B], keys=KEYS, budget=kc._Budget(20), send=tik, clock=Clock())
        self.assertEqual(got["queries"], [{"q": SEED_A, "notes": 1}, {"q": SEED_B, "notes": 1}],
                         "搜索没回答当场再发一次；一页热评出错只少那一页")
        self.assertEqual(tik.by(TIK), [("search", SEED_A), ("search", SEED_A), ("comments", f"{1:024x}"),
                                       ("search", SEED_B), ("comments", f"{3:024x}")])
        self.assertEqual(tik.by(SDX), [], "没有连着两次没通，不换家")
        self.assertEqual(got["down"], [])

    def test_notes_are_taken_turn_by_turn_up_to_the_cap(self):
        seeds = [f"词{i}" for i in range(5)]
        tik = FakeTikHub(searches={s: search_page(*(note(100 * k + j) for j in range(8))) for k, s in enumerate(seeds)})
        got = kc.collect(seeds, keys=KEYS, budget=kc._Budget(100), send=tik, clock=Clock())
        self.assertEqual(len(got["notes"]), kc.NOTES_MAX)
        self.assertEqual([n["q"] for n in got["notes"][:5]], seeds, "每个词轮着取")

    def test_material_is_what_the_desk_accepts(self):
        tik = FakeTikHub(searches={SEED_A: search_page(note(1, title="标" * 200))},
                         comments={f"{1:024x}": comment_page(*(comment("评" * 200, i) for i in range(20)))})
        got = kc.collect([SEED_A], keys=KEYS, budget=kc._Budget(10), send=tik, clock=Clock())
        n = got["notes"][0]
        self.assertLessEqual(len(n["title"]), kc.NOTE_TITLE_MAX)
        self.assertLessEqual(len(n["comments"]), kc.NOTE_COMMENTS_MAX)
        self.assertTrue(all(len(c) <= kc.COMMENT_MAX for c in n["comments"]))


class TestVendors(unittest.TestCase):
    """TikHub 没通换 SocialDataX；两家都没通就立刻停（熔断）。"""

    def sdx_with(self, seed=SEED_A):
        return Vendor(searches={seed: sdx_search_page(-9, 1, 2, 3, 4)},
                      comments={f"{1:024x}": sdx_comment_page(
                                    {"content": COMMENT_SECRET, "like_count": 3, "is_pinned": False,
                                     "is_author_comment": False, "ip_location": "上海", "author": {"name": "路人"}},
                                    {"content": "作者回的", "like_count": 99, "is_pinned": False,
                                     "is_author_comment": True, "ip_location": "上海", "author": {"name": "作者"}}),
                                f"{2:024x}": sdx_comment_page()})

    def test_tikhub_down_switches_to_socialdatax_and_the_seed_is_not_lost(self):
        xhs = FakeXhs(Vendor(down=True), self.sdx_with())
        budget = kc._Budget(kc.worst_calls(1))
        got = kc.collect([SEED_A], keys=KEYS, budget=budget, send=xhs, clock=Clock())
        self.assertEqual(xhs.by(TIK), [("search", SEED_A)] * 2, "同一家连着两次没回答就熔断")
        self.assertEqual(xhs.by(SDX), [("search", SEED_A), ("comments", f"{1:024x}"), ("comments", f"{2:024x}"),
                                       ("comments", f"{3:024x}")],
                         "没通的那个搜索换 SocialDataX 再发一次；它那一页没标题没赞数，按页面顺序拉前 3 篇（广告位不算）")
        self.assertEqual(got["queries"], [{"q": SEED_A, "notes": 1}], "没标题又没热评的不带")
        self.assertEqual(got["notes"], [{"q": SEED_A, "title": "", "text": "", "likes": 0, "comments": [COMMENT_SECRET]}])
        self.assertEqual((got["via"], got["down"]), ([SDX], []))
        self.assertEqual(budget.sent, 2 * 2 + 4, "TikHub 白发 2 次请求（各 2 次尝试），SocialDataX 照常 4 次")
        self.assertLessEqual(budget.sent, kc.worst_calls(1), "换家之后也装得下")
        self.assertAlmostEqual(budget.yuan, 4 * price(TIK) + 4 * price(SDX), msg="按实际那一家的单价算钱")

    def test_tikhub_dies_midway_and_the_comment_page_that_tripped_it_goes_to_socialdatax(self):
        tik = Vendor(searches={SEED_A: search_page(note(1, likes="9"), note(2, likes="8"), note(3, likes="7"))},
                     comments={f"{3:024x}": comment_page(comment("TikHub 那页", 1))},
                     fail={f"{1:024x}", f"{2:024x}"})
        sdx = Vendor(searches={SEED_B: sdx_search_page(4)},
                     comments={f"{2:024x}": sdx_comment_page({"content": "换家拿到的", "like_count": 1,
                                                              "is_author_comment": False}),
                               f"{4:024x}": sdx_comment_page({"content": "第二个词", "like_count": 1})})
        xhs = FakeXhs(tik, sdx)
        got = kc.collect([SEED_A, SEED_B], keys=KEYS, budget=kc._Budget(kc.worst_calls(2)), send=xhs, clock=Clock())
        self.assertEqual(xhs.by(TIK), [("search", SEED_A), ("comments", f"{1:024x}"), ("comments", f"{2:024x}")])
        self.assertEqual(xhs.by(SDX), [("comments", f"{2:024x}"), ("comments", f"{3:024x}"), ("search", SEED_B),
                                       ("comments", f"{4:024x}")], "熔断之后这一单剩下的都走 SocialDataX，不回头")
        self.assertEqual({n["title"]: n["comments"] for n in got["notes"] if n["q"] == SEED_A},
                         {"笔记1": [], "笔记2": ["换家拿到的"], "笔记3": []})
        self.assertEqual((got["via"], got["down"]), ([TIK, SDX], []))
        job = kc.Job(pack="p", state=kc.SENT, by="", at=NOW, notes=4, vendors=(TIK, SDX), via=(TIK, SDX))
        self.assertEqual(job.outcome(), "TikHub 中途没通，后面改用 SocialDataX 采的")

    def test_both_down_stops_after_the_breakers_trip(self):
        xhs = FakeXhs(Vendor(down=True), Vendor(down=True))
        budget = kc._Budget(kc.worst_calls(5))
        seeds = [f"词{i}" for i in range(5)]
        got = kc.collect(seeds, keys=KEYS, budget=budget, send=xhs, clock=Clock())
        self.assertEqual(xhs.by(TIK), [("search", "词0")] * 2)
        self.assertEqual(xhs.by(SDX), [("search", "词0")] * 2, "最后一家也熔断就停：后面几个词一个请求都不发")
        self.assertEqual(budget.sent, 8)
        self.assertLess(budget.sent, kc.worst_calls(5))
        self.assertLessEqual(xhs.elapsed, 2 * 2 * 2 * kc.REQUEST_TIMEOUT, "挂死的时候最坏约 3 分钟就停")
        self.assertEqual(got["queries"], [{"q": s, "notes": 0} for s in seeds])
        self.assertEqual((got["notes"], got["via"], got["down"]), ([], [], [TIK, SDX]))

    def test_without_a_socialdatax_key_only_tikhub_is_tried(self):
        xhs = FakeXhs(Vendor(down=True), self.sdx_with())
        budget = kc._Budget(kc.worst_calls(2))
        got = kc.collect([SEED_A, SEED_B], keys=ONLY_TIK, budget=budget, send=xhs, clock=Clock())
        self.assertEqual(xhs.by(TIK), [("search", SEED_A)] * 2)
        self.assertEqual(xhs.by(SDX), [])
        self.assertEqual((got["via"], got["down"]), ([], [TIK]))
        self.assertEqual(kc.nothing_words(got["down"]),
                         "小红书接口没通（TikHub），单子照样交了：只按「要覆盖什么」上网起草")

    def test_a_vendor_that_answers_resets_its_count(self):
        tik = Vendor(searches={SEED_A: search_page(note(1), note(2), note(3)), SEED_B: search_page(note(4))},
                     fail={f"{1:024x}", f"{3:024x}"})
        xhs = FakeXhs(tik, self.sdx_with())
        got = kc.collect([SEED_A, SEED_B], keys=KEYS, budget=kc._Budget(kc.worst_calls(2)), send=xhs, clock=Clock())
        self.assertEqual(xhs.by(SDX), [], "没通、通了、没通：不是「连着」两次")
        self.assertEqual((got["via"], got["down"]), ([TIK], []))

    def test_a_gone_note_is_an_answer_not_an_outage(self):
        gone = Err(Failure.GONE, providers.EMPTY_SHELL, "这篇没了")
        tik = Vendor(searches={SEED_A: search_page(note(1), note(2))},
                     comments={f"{1:024x}": gone, f"{2:024x}": gone})
        xhs = FakeXhs(tik, self.sdx_with())
        got = kc.collect([SEED_A], keys=KEYS, budget=kc._Budget(kc.worst_calls(1)), send=xhs, clock=Clock())
        self.assertEqual(xhs.by(SDX), [])
        self.assertEqual(len(got["notes"]), 2)

    def test_only_socialdatax_configured(self):
        xhs = FakeXhs(Vendor(searches={SEED_A: search_page(note(1))}), self.sdx_with())
        got = kc.collect([SEED_A], keys={SDX: "sdx-key"}, budget=kc._Budget(kc.worst_calls(1)), send=xhs,
                         clock=Clock())
        self.assertEqual(xhs.by(TIK), [])
        self.assertEqual(got["via"], [SDX])
        self.assertEqual(kc.outcome_words(notes=1, vendors=[SDX], via=[SDX], down=[]), "用 SocialDataX 采的")

    def test_page_words(self):
        cases = [
            ({"notes": 5, "vendors": [TIK, SDX], "via": [TIK], "down": []}, ""),
            ({"notes": 5, "vendors": [TIK], "via": [TIK], "down": []}, ""),
            ({"notes": 5, "vendors": [TIK, SDX], "via": [SDX], "down": []}, "TikHub 没通，改用 SocialDataX 采的"),
            ({"notes": 0, "vendors": [TIK, SDX], "via": [SDX], "down": []}, "TikHub 没通，改用 SocialDataX 采的"),
            ({"notes": 3, "vendors": [TIK, SDX], "via": [TIK], "down": [TIK, SDX]},
             "采到一半两家接口都没通（TikHub、SocialDataX），只交了采到的这些"),
            ({"notes": 3, "vendors": [TIK], "via": [TIK], "down": [TIK]}, "采到一半接口没通（TikHub），只交了采到的这些"),
            ({"notes": 0, "vendors": [TIK, SDX], "via": [], "down": [TIK, SDX]}, ""),
            ({"notes": 0, "vendors": [], "via": [], "down": []}, ""),
        ]
        for kw, want in cases:
            self.assertEqual(kc.outcome_words(**kw), want, kw)
        self.assertEqual(kc.nothing_words([TIK, SDX]),
                         "小红书两家接口都没通（TikHub、SocialDataX），单子照样交了：只按「要覆盖什么」上网起草")
        self.assertEqual(kc.nothing_words([]), "小红书这次一篇都没采到（词太偏），单子照样交了：只按「要覆盖什么」上网起草")
        self.assertEqual(kc.nothing_words([]), kc.NOTHING_FOUND)

    def test_held_price_is_the_dearest_vendor_that_may_be_used(self):
        self.assertEqual(kc.vendor_chain(KEYS), [TIK, SDX])
        self.assertEqual(kc.vendor_chain(ONLY_TIK), [TIK])
        self.assertEqual(kc.vendor_chain({}), [])
        self.assertAlmostEqual(kc.held_price([TIK, SDX]), max(price(TIK), price(SDX)))
        self.assertAlmostEqual(kc.held_price([TIK, SDX]), providers.SOCIALDATAX_YUAN)
        self.assertGreater(providers.SOCIALDATAX_YUAN, price(TIK), "SocialDataX 比 TikHub 贵：预留按它算才不少留")
        self.assertAlmostEqual(kc.held_price([TIK]), price(TIK))


# ---------- 后台采、交单、结账 ----------


class Spawned:
    def __init__(self):
        self.work = []

    def __call__(self, work):
        self.work.append(work)

    def run(self):
        while self.work:
            self.work.pop(0)()


def collector(*, keys=ONLY_TIK, store=None, cap=10.0, tik=None, logs=None, clock=None):
    clock = clock or Clock()
    store = MemStore() if store is None else store
    ledger = kc.Ledger(lambda: store, cap, clock=clock) if store is not False else None
    spawn = Spawned()
    c = kc.Collector(keys=keys, ledger=ledger, send=tik or FakeTikHub(), spawn=spawn, clock=clock,
                     log=(logs.append if logs is not None else (lambda *_: None)))
    return c, spawn, store


def draft_body(seeds=(SEED_A,), pack="demo_pack"):
    return {"action": "draft", "editor": NAME, "pack": pack, "scope": "示例范围", "seeds": list(seeds), "want": 20}


class TestCollector(unittest.TestCase):
    def test_refusals_before_any_money(self):
        cases = [({"keys": {}}, 400, kc.NO_KEY), ({"keys": {TIK: "  ", SDX: ""}}, 400, kc.NO_KEY),
                 ({"store": False}, 400, kc.NO_LEDGER), ({"cap": 0.0}, 400, kc.CAP_OFF)]
        for kw, status, said in cases:
            with self.subTest(kw=kw):
                c, spawn, store = collector(**kw)
                self.assertEqual(c.start(draft_body(), lambda b: (200, {})), (status, {"error": said}))
                self.assertEqual(spawn.work, [])
                if store:
                    self.assertEqual(store.writes, 0)

    def test_over_the_monthly_cap(self):
        store = MemStore({"month": "2026-12", "yuan": 9.9, "held": 0.0, "runs": 1})
        c, spawn, _ = collector(store=store)
        status, reply = c.start(draft_body(), lambda b: (200, {}))
        self.assertEqual(status, 400)
        self.assertIn("¥9.90", reply["error"])
        self.assertEqual(spawn.work, [])
        self.assertIsNone(c.job_for("demo_pack"), "没采就不在页面上留一行")

    def test_ledger_down_means_no_collecting(self):
        c, spawn, _ = collector(store=MemStore(fail=True))
        self.assertEqual(c.start(draft_body(), lambda b: (200, {})), (503, {"error": kc.NO_LEDGER}))
        self.assertEqual(spawn.work, [])
        self.assertIsNone(c.busy())

    def test_happy_path(self):
        tik = FakeTikHub(searches={SEED_A: search_page(note(1, title=TITLE_SECRET))},
                         comments={f"{1:024x}": comment_page(comment(COMMENT_SECRET, 3))})
        logs = []
        c, spawn, store = collector(tik=tik, logs=logs)
        sent = []

        def submit(body):
            sent.append(body)
            return 200, {"ok": True, "message": "排上了：写作台说的"}

        status, reply = c.start(draft_body(), submit)
        self.assertEqual(status, 202)
        self.assertTrue(reply["ok"])
        held = round(kc.worst_calls(1) * price(), 4)
        self.assertEqual(store.value["held"], held, "先记账再发")
        self.assertEqual(c.job_for("demo_pack").state, kc.COLLECTING)
        self.assertEqual(c.start(draft_body(pack="other"), submit)[0], 409, "同一时刻只采一单")
        spawn.run()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["material"]["notes"][0]["title"], TITLE_SECRET)
        self.assertEqual({k: v for k, v in sent[0].items() if k != "material"}, draft_body())
        job = c.job_for("demo_pack")
        self.assertEqual((job.state, job.notes, job.calls), (kc.SENT, 1, 2))
        self.assertEqual(job.message, "排上了：写作台说的")
        self.assertEqual(store.value["held"], 0.0)
        self.assertAlmostEqual(store.value["yuan"], round(2 * price(), 4))
        self.assertEqual(store.value["runs"], 1)
        joined = "\n".join(logs)
        for secret in (SEED_A, TITLE_SECRET, COMMENT_SECRET, NAME):
            self.assertNotIn(secret, joined)
        self.assertIn("demo_pack", joined)

    def test_nothing_found_still_sends_without_material(self):
        c, spawn, store = collector(keys=KEYS, tik=FakeTikHub())
        sent = []
        c.start(draft_body(), lambda b: (sent.append(b), (200, {"ok": True, "message": "x"}))[1])
        spawn.run()
        self.assertIsNone(sent[0]["material"])
        job = c.job_for("demo_pack")
        self.assertEqual(job.message, kc.NOTHING_FOUND, "接口是通的、一篇都没有：词太偏")
        self.assertEqual((job.via, job.down), ((TIK,), ()))
        self.assertGreater(store.value["yuan"], 0, "没采到也照样算钱（发出去了）")
        html = body_of(render(with_drafts(), collecting=job))
        self.assertIn("小红书这次一篇都没采到（词太偏），单子照样交了：只按「要覆盖什么」上网起草", html)

    def test_both_vendors_down_still_sends_and_says_so(self):
        xhs = FakeXhs(Vendor(down=True), Vendor(down=True))
        logs = []
        c, spawn, store = collector(keys=KEYS, tik=xhs, logs=logs)
        sent = []
        self.assertEqual(c.start(draft_body(seeds=(SEED_A, SEED_B)),
                                 lambda b: (sent.append(b), (200, {"ok": True, "message": "x"}))[1])[0], 202)
        spawn.run()
        self.assertEqual(len(xhs.calls), 4, "每家 2 次请求就停，第二个词一个请求都不发")
        self.assertEqual(len(sent), 1, "单子照样交")
        self.assertIsNone(sent[0]["material"])
        job = c.job_for("demo_pack")
        self.assertEqual((job.state, job.notes, job.calls, job.down), (kc.SENT, 0, 8, (TIK, SDX)))
        self.assertEqual(job.message,
                         "小红书两家接口都没通（TikHub、SocialDataX），单子照样交了：只按「要覆盖什么」上网起草")
        self.assertAlmostEqual(store.value["yuan"], round(4 * price(TIK) + 4 * price(SDX), 4))
        self.assertEqual(store.value["held"], 0.0)
        html = body_of(render(with_drafts(), collecting=job))
        self.assertIn("上一次小红书：采了 0 篇笔记，发了 8 次请求", html)
        self.assertIn("小红书两家接口都没通（TikHub、SocialDataX），单子照样交了", html)
        self.assertNotIn("负责人", html)
        joined = "\n".join(logs)
        self.assertIn("都没通：tikhub、socialdatax", joined)
        for secret in (SEED_A, SEED_B, NAME, KEYS[TIK], KEYS[SDX]):
            self.assertNotIn(secret, joined)

    def test_tikhub_down_without_a_socialdatax_key_names_only_tikhub(self):
        xhs = FakeXhs(Vendor(down=True), Vendor(searches={SEED_A: sdx_search_page(1)}))
        c, spawn, _ = collector(keys=ONLY_TIK, tik=xhs)
        c.start(draft_body(), lambda b: (200, {"ok": True, "message": "x"}))
        spawn.run()
        self.assertEqual(xhs.by(SDX), [])
        job = c.job_for("demo_pack")
        self.assertEqual(job.message, "小红书接口没通（TikHub），单子照样交了：只按「要覆盖什么」上网起草")
        self.assertNotIn("SocialDataX", body_of(render(with_drafts(), collecting=job)))

    def test_switched_to_socialdatax_is_said_on_the_page(self):
        sdx = Vendor(searches={SEED_A: sdx_search_page(1)},
                     comments={f"{1:024x}": sdx_comment_page({"content": COMMENT_SECRET, "like_count": 2})})
        xhs = FakeXhs(Vendor(down=True), sdx)
        logs = []
        c, spawn, store = collector(keys=KEYS, tik=xhs, logs=logs)
        sent = []
        c.start(draft_body(), lambda b: (sent.append(b), (200, {"ok": True, "message": "排上了"}))[1])
        self.assertEqual(store.value["held"], round(kc.worst_calls(1) * providers.SOCIALDATAX_YUAN, 4),
                         "配了两家：预留按贵的那家（SocialDataX）算")
        spawn.run()
        material = sent[0]["material"]
        self.assertEqual(material["notes"][0]["comments"], [COMMENT_SECRET])
        self.assertEqual((material["via"], material["down"]), ([SDX], []), "摘要里记着是哪家采的（写作台丢掉这两个键）")
        job = c.job_for("demo_pack")
        self.assertEqual((job.state, job.notes, job.via), (kc.SENT, 1, (SDX,)))
        self.assertAlmostEqual(store.value["yuan"], round(4 * price(TIK) + 2 * price(SDX), 4),
                               msg="结账按实际发出的、实际那一家的单价")
        html = body_of(render(with_drafts(), collecting=job))
        self.assertIn("上一次小红书：采了 1 篇笔记，发了 6 次请求，约 ¥0.49；TikHub 没通，改用 SocialDataX 采的", html)
        self.assertIn("socialdatax", "\n".join(logs))

    def test_desk_refusing_the_job(self):
        c, spawn, _ = collector(tik=FakeTikHub(searches={SEED_A: search_page(note(1))}))
        c.start(draft_body(), lambda b: (409, {"error": "这个包已经有一单在排队"}))
        spawn.run()
        job = c.job_for("demo_pack")
        self.assertEqual((job.state, job.message), (kc.FAILED, "这个包已经有一单在排队"))
        self.assertIsNone(c.busy())

    def test_a_crash_is_settled_and_logged_by_class_only(self):
        logs = []
        c, spawn, store = collector(logs=logs)

        def submit(body):
            raise ValueError(SEED_A)

        c.start(draft_body(), submit)
        spawn.run()
        self.assertEqual(c.job_for("demo_pack").state, kc.FAILED)
        self.assertEqual(store.value["held"], 0.0)
        self.assertNotIn(SEED_A, "\n".join(logs))
        self.assertIn("ValueError", "\n".join(logs))

    def test_finished_jobs_fade_from_the_page(self):
        clock = Clock()
        c, spawn, _ = collector(clock=clock)
        c.start(draft_body(), lambda b: (200, {"ok": True}))
        spawn.run()
        self.assertIsNotNone(c.job_for("demo_pack"))
        clock.t += kc.JOB_MEMORY_SECONDS + 1
        self.assertIsNone(c.job_for("demo_pack"))

    def test_build(self):
        store = MemStore()
        c = kc.build(ONLY_TIK, lambda: store, env={kc.CAP_ENV: "20"})
        self.assertEqual(c.ledger.cap, 20.0)
        self.assertEqual(c.vendors, (TIK,))
        self.assertIsNone(kc.build(ONLY_TIK, None, env={}).ledger)
        self.assertEqual(kc.build({}, None, env={}).refusal(), (400, kc.NO_KEY))
        self.assertEqual(kc.build({TIK: "", SDX: ""}, None, env={}).refusal(), (400, kc.NO_KEY))
        both = kc.build({SDX: "s", TIK: "t", "deepseek": "x"}, lambda: store, env={})
        self.assertEqual(both.vendors, (TIK, SDX), "先 TikHub 再 SocialDataX，别的钥匙不认")
        self.assertIsNone(both.refusal())
        only_sdx = kc.build({SDX: "s"}, lambda: store, env={})
        self.assertEqual(only_sdx.vendors, (SDX,))
        self.assertIsNone(only_sdx.refusal(), "只配了 SocialDataX 也能采")


class TestBudget(unittest.TestCase):
    """钱在拿票时就记上，确认没收钱 / 根本没发才退（解回包抛了也不少记）。"""

    def test_reserve_counts_and_only_free_or_unsent_refunds(self):
        budget = kc._Budget(5)
        kept = budget.reserve(1, 0.10)
        self.assertEqual((budget.left, budget.sent), (4, 1))
        self.assertAlmostEqual(budget.yuan, 0.10)
        kept.commit()
        self.assertAlmostEqual(budget.yuan, 0.10, msg="commit 不再加一遍")
        free = budget.reserve(1, 0.072)
        free.release_free()
        free.release_free()
        self.assertEqual(budget.sent, 2, "确认没收钱：次数照算")
        self.assertAlmostEqual(budget.yuan, 0.10, msg="钱退回，只退一次")
        unsent = budget.reserve(1, 0.10)
        unsent.abort_unsent()
        unsent.abort_unsent()
        self.assertEqual((budget.left, budget.sent), (3, 2), "没发：次数、额度都退回")
        self.assertAlmostEqual(budget.yuan, 0.10)
        kept.release_free()
        self.assertAlmostEqual(budget.yuan, 0.10, msg="认过的票不再退")
        self.assertIsNone(kc._Budget(0).reserve(1, 0.1))

    def test_a_parse_error_after_sending_keeps_the_charge(self):
        sends = []

        def send(provider, key, platform, purpose, arguments, *, timeout, max_attempts, reserve_attempt):
            ticket = reserve_attempt(1, providers.get_provider(provider).yuan_per_call(platform, purpose))
            self.assertIsNotNone(ticket)
            sends.append(provider)
            raise ValueError("回包里某个字段的类型怪")         # 发出去了，解回包那一步抛了：没 commit、也没退

        c, spawn, store = collector(keys=ONLY_TIK, tik=send)
        c.start(draft_body(), lambda b: (200, {"ok": True}))
        spawn.run()
        self.assertEqual(sends, [TIK, TIK], "连着两次出错，TikHub 熔断（没配 SocialDataX 就停）")
        job = c.job_for("demo_pack")
        self.assertEqual((job.calls, job.down), (2, (TIK,)))
        self.assertAlmostEqual(job.yuan, round(2 * price(TIK), 4))
        self.assertAlmostEqual(store.value["yuan"], round(2 * price(TIK), 4), msg="结账按记上的那两笔，不退")
        self.assertEqual(store.value["held"], 0.0)

    def test_real_send_with_retry_refunds_free_and_unsent_attempts(self):
        """真的 send_with_retry：429（没进计费那一层）退钱、次数照算；第二次没额度就不发。"""
        from xhsearch import transport

        budget = kc._Budget(1)
        calls = []

        def fake_request(method, url, headers, body, *, timeout):
            calls.append(url)
            return transport.Response(429, "application/json", '{"detail": {"message": "too many"}}', "r")

        original = transport.request
        transport.request = fake_request
        try:
            out = providers.send_with_retry(TIK, "tik-key", "xhs", kc.COMMENTS, {"note_id": f"{1:024x}"},
                                            timeout=1, max_attempts=2, sleep=lambda s: None,
                                            reserve_attempt=budget.reserve)
        finally:
            transport.request = original
        self.assertEqual(len(calls), 1)
        self.assertFalse(isinstance(out.result, Ok))
        self.assertEqual((budget.sent, budget.left), (1, 0))
        self.assertAlmostEqual(budget.yuan, 0.0, msg="对方没收钱的那一次退回")


# ---------- 面板这头：收拾单子、转一手 ----------


class TestDraftAction(unittest.TestCase):
    def test_clean(self):
        got = ops_knowledge.clean({"action": "draft", "editor": f" {NAME} ", "pack": "demo_pack",
                                   "scope": "  示例\n范围  ", "seeds": f"{SEED_A}，{SEED_B}", "want": "12", "junk": 1})
        self.assertEqual(got, {"action": "draft", "editor": NAME, "pack": "demo_pack", "scope": "示例 范围",
                               "seeds": [SEED_A, SEED_B], "want": 12})
        self.assertEqual(ops_knowledge.clean({"action": "draft", "editor": NAME, "pack": "p", "scope": "s"})["want"],
                         kc.WANT_DEFAULT)
        bad = [({"scope": "  "}, ops_knowledge.NO_SCOPE), ({"scope": "字" * 201}, None),
               ({"seeds": "、".join("甲乙丙丁戊己")}, ops_knowledge.BAD_SEEDS),
               ({"want": 4}, ops_knowledge.BAD_WANT), ({"want": "41"}, ops_knowledge.BAD_WANT),
               ({"want": True}, ops_knowledge.BAD_WANT), ({"want": "几条"}, ops_knowledge.BAD_WANT),
               ({"editor": ""}, ops_knowledge.NO_EDITOR), ({"pack": ""}, ops_knowledge.BAD_FORM)]
        for over, said in bad:
            with self.subTest(over=over):
                payload = dict({"action": "draft", "editor": NAME, "pack": "p", "scope": "s"}, **over)
                with self.assertRaises(ops_knowledge.Invalid) as caught:
                    ops_knowledge.clean(payload)
                if said:
                    self.assertEqual(str(caught.exception), said)

    def test_without_seeds_goes_straight_to_the_desk(self):
        fake = FakeDesk(ok(with_detail()), act=ops_desk.Knowledge(
            ops_desk.OK, "排上了", data={"ok": True, "message": "排上了", "job": {"id": "abcd1234"}}))
        c, spawn, _ = collector()
        got = ops_knowledge.Knowledge(fake, collector=c).act(
            {"action": "draft", "editor": NAME, "pack": "demo_pack", "scope": "示例范围"})
        self.assertEqual(got, (200, {"ok": True, "message": "排上了", "job": {"id": "abcd1234"}}))
        self.assertEqual(fake.acts[0]["seeds"], [])
        self.assertNotIn("material", fake.acts[0])
        self.assertEqual(fake.view_calls, [], "不搜小红书就不用先问")
        self.assertEqual(spawn.work, [])

    def payload(self):
        return {"action": "draft", "editor": NAME, "pack": "demo_pack", "scope": "示例范围", "seeds": SEED_A}

    def test_with_seeds_but_no_collector(self):
        fake = FakeDesk(ok(with_detail()))
        self.assertEqual(ops_knowledge.Knowledge(fake).act(self.payload()), (400, {"error": kc.NO_KEY}))
        self.assertEqual(fake.acts, [])

    def test_checks_the_desk_before_spending(self):
        detail = dict(with_detail(), pack_detail=dict(with_detail()["pack_detail"], drafts=[], drafts_ready=True))
        busy = dict(detail, pack_detail=dict(detail["pack_detail"],
                                             drafts=[{"status": "running", "requested_by": "示例乙"}]))
        not_ready = dict(detail, pack_detail=dict(detail["pack_detail"], drafts_ready=False))
        cases = [
            (ok(with_detail()), 502, ops_knowledge.DRAFTS_OLD),
            (ok(not_ready), 503, ops_knowledge.DRAFTS_NOT_READY),
            (ok(busy), 409, "这个包已经有一单在起草（「示例乙」下的）：等它跑完再下"),
            (ops_desk.Knowledge(ops_desk.REJECTED, "这个知识包不在了：刷新页面再看"), 400, "这个知识包不在了：刷新页面再看"),
            (ops_desk.Knowledge(ops_desk.FAILED), 502, ops_knowledge.FAILED),
        ]
        for view, status, said in cases:
            with self.subTest(said=said):
                fake = FakeDesk(view)
                c, spawn, store = collector()
                got = ops_knowledge.Knowledge(fake, collector=c).act(self.payload())
                self.assertEqual(got[0], status)
                self.assertEqual(got[1]["error"], said)
                self.assertEqual(spawn.work, [])
                self.assertEqual(store.writes, 0, "没花钱")
                self.assertEqual(fake.acts, [])
        fake = FakeDesk(ok(detail))
        c, spawn, _ = collector(tik=FakeTikHub(searches={SEED_A: search_page(note(1))}))
        status, _reply = ops_knowledge.Knowledge(fake, collector=c).act(self.payload())
        self.assertEqual(status, 202)
        self.assertEqual(fake.view_calls, [("demo_pack", "")])
        spawn.run()
        self.assertEqual(fake.acts[0]["material"]["notes"][0]["title"], "笔记1")
        self.assertEqual(ops_knowledge.Knowledge(fake, collector=c).collecting("demo_pack").state, kc.SENT)
        self.assertIsNone(ops_knowledge.Knowledge(fake).collecting("demo_pack"))

    def test_any_draft_waits_while_the_same_pack_is_being_collected(self):
        detail = dict(with_detail(), pack_detail=dict(with_detail()["pack_detail"], drafts=[], drafts_ready=True))
        fake = FakeDesk(ok(detail), act=ops_desk.Knowledge(
            ops_desk.OK, "排上了", data={"ok": True, "message": "排上了", "job": {"id": "abcd1234"}}))
        c, spawn, _ = collector(tik=FakeTikHub(searches={SEED_A: search_page(note(1))}))
        knowledge = ops_knowledge.Knowledge(fake, collector=c)
        self.assertEqual(knowledge.act(self.payload())[0], 202)          # 采着（后台那一下还没跑）
        seedless = {"action": "draft", "editor": "示例乙", "pack": "demo_pack", "scope": "另一个范围"}
        said = f"这个包正在采小红书（{NAME}下的），采完自动交给写作台：等它交了再下"
        self.assertEqual(knowledge.act(seedless), (409, {"error": said}), "不带搜索词也不先转")
        self.assertEqual(knowledge.act(self.payload()), (409, {"error": said}), "带搜索词的同一个包也是这一句")
        self.assertEqual(fake.acts, [], "写作台一单都没收到")
        other = knowledge.act(dict(seedless, pack="other_pack"))
        self.assertEqual(other[0], 200, "别的包照常转")
        self.assertEqual([a["pack"] for a in fake.acts], ["other_pack"])
        spawn.run()
        self.assertEqual([a["pack"] for a in fake.acts], ["other_pack", "demo_pack"], "采完的那一单交得过去")
        self.assertEqual(knowledge.act(seedless)[0], 200, "采完了就不拦")

    def test_desk_not_ready_message_is_passed_on(self):
        said = "写作台的自动起草表还没建（migrations/030），截图发 owner；手动加条目照常能用"
        fake = FakeDesk(ok(with_detail()), act=ops_desk.Knowledge(ops_desk.NOT_READY, said))
        got = ops_knowledge.Knowledge(fake).act({"action": "draft", "editor": NAME, "pack": "p", "scope": "s"})
        self.assertEqual(got, (503, {"error": said}))


class TestDeskTransport(unittest.TestCase):
    def test_a_job_with_material_fits_and_is_labelled(self):
        logs = []
        send = FakeSend((200, {"ok": True, "message": "排上了"}))
        material = {"v": 1, "notes": [{"title": "标" * 60, "comments": ["评" * 80] * 8} for _ in range(40)]}
        got = desk(send, logs).knowledge_act(dict(draft_body(), material=material))
        self.assertEqual(got.outcome, ops_desk.OK)
        self.assertEqual(len(send.calls), 1)
        self.assertIn("（draft）", logs[-1])
        self.assertNotIn(SEED_A, "\n".join(logs))


# ---------- 页面 ----------


def with_drafts(drafts=(), ready=True):
    data = with_detail()
    data["pack_detail"] = dict(data["pack_detail"], drafts=list(drafts), drafts_ready=ready)
    return data


DONE = {"id": "a1b2c3d4", "status": "done", "scope": "示例范围<b>", "seeds": [SEED_A], "want": 20, "notes": 12,
        "requested_by": "示例甲", "created_at": "2026-12-18T08:00:00Z",
        "result": {"added": 14, "existing": 2, "invalid": 1, "dropped": 0, "topics": 20, "searches": 30}}
FAILED = {"id": "b1", "status": "failed", "scope": "另一个范围", "seeds": [], "want": 10, "notes": 0,
          "requested_by": "", "created_at": "2026-12-17T08:00:00Z", "result": {},
          "error": "这个月的自动起草额度用完了：下个月再下，或者找 owner 调额度"}
RUNNING = {"id": "c1", "status": "running", "scope": "跑着的", "seeds": [], "want": 10, "notes": 0,
           "requested_by": "示例乙", "created_at": "2026-12-18T09:00:00Z", "result": {}, "quiet_min": 41,
           "stale": True}


class TestDraftsBlock(unittest.TestCase):
    def test_hidden_when_the_desk_cannot_draft_yet(self):
        html = body_of(render(with_detail()))
        self.assertNotIn(knowledge_view.DRAFT_TITLE, html)
        self.assertNotIn("data-kn=draft", html)

    def test_not_ready(self):
        html = body_of(render(with_drafts(ready=False)))
        self.assertIn(knowledge_view.DRAFT_NOT_READY, html)
        self.assertNotIn("data-kn=draft", html)

    def test_jobs_and_the_form(self):
        html = body_of(render(with_drafts([DONE, FAILED])))
        self.assertIn(knowledge_view.DRAFT_TITLE, html)
        self.assertIn("示例范围&lt;b&gt;", html, "写作台来的字过转义")
        self.assertIn("起草了 14 条待核；包里已有 2、不合格 1 条没收", html)
        self.assertIn(f"小红书：{SEED_A}（采了 12 篇）", html)
        self.assertIn("示例甲 12-18 16:00 下的", html)
        self.assertIn("有人 12-17 16:00 下的", html)
        self.assertIn(FAILED["error"], html)
        self.assertIn("data-kn=draft", html)
        self.assertIn("name=want value=20 min=5 max=40", html)
        self.assertLess(html.index(knowledge_view.DRAFT_TITLE), html.index("<p class=addbox-t>条目</p>"))
        self.assertEqual(html.count("class='sm primary'"), 1, "下单按钮不填色")

    def test_no_jobs_yet(self):
        self.assertIn(knowledge_view.DRAFT_NONE, body_of(render(with_drafts())))

    def test_a_running_job_hides_the_form(self):
        html = body_of(render(with_drafts([RUNNING])))
        self.assertIn("起草中", html)
        self.assertIn("已经 41 分钟没动静了", html)
        self.assertIn(knowledge_view.DRAFT_WAIT, html)
        self.assertNotIn("data-kn=draft", html)

    def test_collecting_line(self):
        busy = kc.Job(pack="demo_pack", state=kc.COLLECTING, by="示例丙", at=NOW, seeds=2)
        html = body_of(render(with_drafts([DONE]), collecting=busy))
        self.assertIn("正在采小红书（示例丙下的，2 个词）", html)
        self.assertNotIn("data-kn=draft", html)
        failed = kc.Job(pack="demo_pack", state=kc.FAILED, by="", at=NOW, notes=3, calls=5, yuan=0.36,
                        message="写作台没收<i>")
        html = body_of(render(with_drafts(), collecting=failed))
        self.assertIn("采了 3 篇笔记，发了 5 次请求，约 ¥0.36", html)
        self.assertIn("写作台没收&lt;i&gt;", html)
        self.assertIn("data-kn=draft", html)

    def test_finished_line_says_which_vendor_only_when_it_matters(self):
        plain = kc.Job(pack="demo_pack", state=kc.SENT, by="", at=NOW, notes=3, calls=5, yuan=0.36,
                       message="排上了", vendors=(TIK, SDX), via=(TIK,))
        html = body_of(render(with_drafts(), collecting=plain))
        self.assertIn("上一次小红书：采了 3 篇笔记，发了 5 次请求，约 ¥0.36</p>", html, "TikHub 采的：和以前一样")
        self.assertNotIn("排上了", html, "写作台那句在下面那一单里看")
        switched = kc.Job(pack="demo_pack", state=kc.FAILED, by="", at=NOW, notes=2, calls=7, yuan=0.49,
                          message="写作台没收", vendors=(TIK, SDX), via=(SDX,))
        html = body_of(render(with_drafts(), collecting=switched))
        self.assertIn("约 ¥0.49；TikHub 没通，改用 SocialDataX 采的", html)
        cut = kc.Job(pack="demo_pack", state=kc.SENT, by="", at=NOW, notes=2, calls=9, yuan=0.6, message="排上了",
                     vendors=(TIK, SDX), via=(TIK,), down=(TIK, SDX))
        html = body_of(render(with_drafts(), collecting=cut))
        self.assertIn("；采到一半两家接口都没通（TikHub、SocialDataX），只交了采到的这些", html)

    def test_script_sends_the_draft(self):
        script = knowledge_view._KN_SCRIPT
        self.assertIn('getAttribute("data-kn") === "draft"', script)
        self.assertIn('action: "draft"', script)


if __name__ == "__main__":
    unittest.main()
