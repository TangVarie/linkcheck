"""搜索可见日检：每个词下排在前面的别人的帖（2026-12-11 加，块⑤下面那个折叠）。

日检本来就拉回每个词的第 1 页，这一步只是把里面排在前面、不是广告、也不是我们表里的 3 篇留下来
（标题前 20 字、赞数、链接），只放进今天那一块。全部离线：发请求是 `Sender`，页是造的，
标题是「示例标题一」这种，笔记 ID 是造的，钟停在北京时间 2026-12-08 12:00。
"""

import contextlib
import inspect
import json
import re
import unittest
from unittest import mock

from tests.test_search_daily import (BASE, LABEL_A, LABEL_B, NOON, WORD_A, WORD_B, Day, ResultWriteFails,
                                     bj, biz, fail_500, logged_store, many_words, one_table, page_for,
                                     query, record, watching)
from tests.test_search_trial import Sender, by_page, nid, ok
from xhsearch import daily_report, panel_settings, search_daily, search_daily_view, visibility

WORD_C = "占位词丙"
TOKEN = "AB" + "x" * 44 + "="


def note(n: int, title: str = "", *, liked=None, token: str = "", kind: str = "note", **extra) -> dict:
    """搜索结果里的一条笔记（app_v2 的形状：本体在 `note` 里）。`kind="ads"`：广告位。"""
    body = {"id": nid(n)}
    if title:
        body["title"] = title
    if liked is not None:
        body["liked_count"] = liked
    if token:
        body["xsec_token"] = token
    return {"model_type": kind, "note": body, **extra}


def first_page(pages: dict, default=by_page):
    """第 1 页按词给（{词: [条目]}），别的页照 `by_page`。"""
    def send(request):
        q = query(request)
        if q["page"] == "1" and q["keyword"] in pages:
            value = pages[q["keyword"]]
            return value(request) if callable(value) else ok(value)
        return default(request)
    return send


def words_of(result: dict, table: int = 0) -> list:
    return result["today"]["tables"][table]["words"]


def view(text, *, now=NOON + 600):
    return search_daily.view(text, cap=100.0, problem="", feishu_base=BASE, now=now)


class TestWhatIsKept(unittest.TestCase):
    def test_ads_and_our_posts_are_skipped_and_the_first_three_others_are_kept(self):
        """广告（类型名是 ads、带 ads_info）不算；我们表里的帖不算——对名次的那篇（发布 5 天）、
        发了 30 天的、没勾巡查的都是我们的。剩下的从上往下留 3 篇。"""
        day = Day()
        day.sender = Sender(default=first_page({WORD_A: [
            note(1, "示例广告甲", kind="ads"),
            note(2, "示例广告乙", ads_info={"x": 1}),
            note(105, "示例我们的帖"),
            note(500, "示例我们的老帖"),
            note(600, "示例没勾巡查的帖"),
            note(3, "示例标题一", liked="12", token=TOKEN),
            note(4, "示例标题二", liked="1.2万"),
            note(5, "示例标题三"),
            note(6, "示例标题四"),
        ]}))
        table = biz([record(105, WORD_A, 5), record(500, WORD_A, 30),
                     record(600, WORD_A, 6, monitored=False)])
        day.run([(LABEL_A, table)])
        others = words_of(day.result())[0][search_daily.OTHERS]
        self.assertEqual([o["title"] for o in others], ["示例标题一", "示例标题二", "示例标题三"])
        self.assertEqual([o["liked"] for o in others], [12, 12000, None])
        self.assertEqual(others[0]["url"], visibility.note_url(nid(3), TOKEN))
        self.assertIn("xsec_token=", others[0]["url"])
        self.assertEqual(others[1]["url"], visibility.note_url(nid(4)))
        # 账本里也只留这 3 篇（没有广告、没有我们的）。
        kept = day.state().data["top"][visibility.keyword_hash(WORD_A)]["notes"]
        self.assertEqual([n["id"] for n in kept], [nid(3), nid(4), nid(5)])
        # 我们那篇的名次照旧算（广告不占名次）。
        self.assertEqual(day.result()["today"]["tables"][0]["found"][0]["rank"], 1)

    def test_a_post_from_another_searched_table_is_ours_too(self):
        """两张开了搜索检查的表：乙表的帖排在甲表的词下面，也不算别人的。"""
        day = Day()
        day.sender = Sender(default=first_page({WORD_A: [note(700, "示例乙表的帖"),
                                                         note(7, "示例标题一")]}))
        tables = [(LABEL_A, biz([record(105, WORD_A, 5)])),
                  (LABEL_B, biz([record(700, WORD_B, 40)], table_id="tblB"))]
        day.run(tables)
        others = words_of(day.result())[0][search_daily.OTHERS]
        self.assertEqual([o["url"] for o in others], [visibility.note_url(nid(7))])

    def test_fewer_than_three_others_keeps_what_there_is(self):
        day = Day()
        day.sender = Sender(default=first_page({
            WORD_A: [note(105, "示例我们的帖"), note(7, "示例标题一")],
            WORD_B: [note(1, "示例广告甲", kind="ads"), note(106, "示例我们的另一篇")]}))
        day.run([(LABEL_A, biz([record(105, f"{WORD_A}，{WORD_B}", 5), record(106, WORD_A, 6)]))])
        words = {w["word"]: w for w in words_of(day.result())}
        self.assertEqual([o["title"] for o in words[WORD_A][search_daily.OTHERS]], ["示例标题一"])
        self.assertEqual(words[WORD_B][search_daily.OTHERS], [], "第 1 页拿到了，只是没有别人的帖")

    def test_titles_are_cut_to_20_chars_without_newlines_or_control_chars(self):
        long = "示例\n标题\t一\x07二‮三​四五六七八九十甲乙丙丁戊己庚辛壬癸"
        day = Day()
        day.sender = Sender(default=first_page({WORD_A: [note(8, long)]}))
        day.run(one_table())
        title = words_of(day.result())[0][search_daily.OTHERS][0]["title"]
        self.assertEqual(title, "示例 标题 一 二三四五六七八九十甲乙丙")
        self.assertEqual(len(title), search_daily.OTHERS_TITLE_CHARS)
        self.assertFalse(re.search(r"[\x00-\x1f\x7f​‮]", title))

    def test_short_title_and_likes_by_themselves(self):
        self.assertEqual(search_daily.short_title("  示例\r\n\n标题  "), "示例 标题")
        self.assertEqual(search_daily.short_title(None), "")
        self.assertEqual(search_daily.short_title("\ud800示例"), "示例", "落单的代理字符写不进飞书")
        cases = {"12": 12, " 3,456 ": 3456, "1.2万": 12000, "1.2w": 12000, "10万+": 100000,
                 "3千": 3000, "2k": 2000, 7: 7, "": None, None: None, "赞": None, "nan": None,
                 "1e400": None, "-3": None, -1: None, True: None, "12.6": 13}
        for raw, want in cases.items():
            self.assertEqual(search_daily.likes(raw), want, raw)


class TestNotTodayNotKept(unittest.TestCase):
    def test_history_and_yesterdays_ledger_have_no_others(self):
        day = Day()
        day.run(one_table())
        self.assertTrue(day.state().data["top"])
        day.clock.at = bj(9)
        day.run(one_table((105, 6)))
        result = day.result()
        self.assertTrue(words_of(result)[0][search_daily.OTHERS])
        self.assertEqual(result["today"]["day"], "2026-12-09")
        self.assertEqual(len(result["history"]), 2)
        self.assertNotIn(search_daily.OTHERS, json.dumps(result["history"]))
        self.assertEqual(list(day.state().data["top"]), [visibility.keyword_hash(WORD_A)])

    def test_a_past_day_written_the_next_day_carries_no_others(self):
        """前一天的结果第二天才补写：补写的那一份是前一天的，不带排在前面的别人的帖。"""
        day = Day()
        tables = one_table()
        day.run(tables, store=ResultWriteFails(logged_store(day.table, day.store_logs)))
        day.clock.at = bj(9)
        seen = []
        day.run(tables, send=watching(day, seen))
        old = seen[0]["today"]
        self.assertEqual(old["day"], "2026-12-08")
        self.assertNotIn(search_daily.OTHERS, json.dumps(old))
        self.assertTrue(words_of(day.result())[0][search_daily.OTHERS])

    def test_merge_drops_others_for_a_day_that_is_not_today(self):
        today = {"day": "2026-12-08", "tables": [{"label": LABEL_A, "app_token": "bascnA",
                 "table_id": "tblA", "counts": {"词": 1}, "words": [
                     {"k": "K01", "word": WORD_A, search_daily.OTHERS: [{"title": "示例标题一"}]}]}]}
        kept = search_daily.merge_result(None, today, {}, cap=100.0, price=0.07, now=NOON)
        self.assertIn(search_daily.OTHERS, kept["today"]["tables"][0]["words"][0])
        later = search_daily.merge_result(None, today, {}, cap=100.0, price=0.07, now=bj(9))
        self.assertNotIn(search_daily.OTHERS, later["today"]["tables"][0]["words"][0])
        self.assertIn(search_daily.OTHERS, today["tables"][0]["words"][0], "传进来的那一份不改")


class TestSize(unittest.TestCase):
    def test_a_full_table_of_15_words_with_long_titles_stays_in_one_cell(self):
        """一张表写满 15 个词，每个词第 1 页的标题都是最长的（解析那一步留 60 字）、token 也是最长的：
        查完以后那一格还在上限以内，15 个词各有 3 篇。"""
        long = "示例标题" * 15
        token = "T" * 200

        def page_one(request):
            base = int(query(request)["page"]) * 100
            return ok([note(base + i, long, liked="9999万", token=token) for i in range(20)])
        day = Day()
        day.sender = Sender(default=page_one)
        tables = [(LABEL_A, biz([record(105, many_words(search_daily.WORDS_PER_TABLE), 5)]))]
        for _ in range(3):                         # 一次最多发 120 次，45 页一次就够；多跑两次也不再花钱
            day.run(tables)
        text = day.table.value(search_daily.KEY_RESULT)
        self.assertLessEqual(len(text), panel_settings.CELL_MAX_CHARS)
        words = words_of(json.loads(text))
        self.assertEqual(len(words), search_daily.WORDS_PER_TABLE)
        for word in words:
            self.assertEqual([len(o["title"]) for o in word[search_daily.OTHERS]], [20, 20, 20])
            self.assertEqual({o["liked"] for o in word[search_daily.OTHERS]}, {99_990_000})

    def worst(self, tables: int, *, found: int = 30) -> dict:
        """最坏的那一份：每张表 15 个词（词的原文 30 字），每个词 3 篇（标题 20 字、token 200 字），
        每张表搜到我们 `found` 篇，14 天历史。"""
        url = visibility.note_url(nid(1), "T" * 200)
        rows = []
        for i in range(tables):
            words = [{"k": f"K{j + 1:02d}", "word": "占" * 30, "pages": 3, "complete": True, "ours": 1,
                      search_daily.OTHERS: [{"title": "示" * 20, "liked": 99_990_000, "url": url}] * 3}
                     for j in range(search_daily.WORDS_PER_TABLE)]
            rows.append({"label": f"示例表{i}", "app_token": "bascnA", "table_id": f"tbl{i:03d}",
                         "counts": {"词": 15, "帖子": 30, "前20": 3, "没搜到": 27},
                         "found": [{"k": "K01", "rank": r, "note_id": nid(r), "url": url,
                                    "record_id": f"rec{r}"} for r in range(1, found + 1)],
                         "words": words})
        return {"v": 1, "at": int(NOON), "cap": 100.0, "price": 0.072,
                "month": {"month": "2026-12", "calls": 900, "yuan": 64.8},
                "today": {"day": "2026-12-08", "done": True, "tables": rows},
                "history": [{"day": f"2026-11-{d:02d}", "done": True,
                             "tables": {f"bascnA|tbl{i:03d}": {"label": f"示例表{i}", "词": 15}
                                        for i in range(tables)}} for d in range(1, 15)]}

    def test_the_slices_at_the_end_go_first_and_nothing_else_is_cut(self):
        """装不下：从最后面的词往前砍别人的帖（记成 null），砍到装得下为止；搜到我们的帖、词的原文、
        历史、计数一样都不动。"""
        result = self.worst(4)
        text = search_daily.fit(result)
        self.assertLessEqual(len(text), panel_settings.CELL_MAX_CHARS)
        self.assertGreater(len(json.dumps(result, ensure_ascii=False, separators=(",", ":"))),
                           panel_settings.CELL_MAX_CHARS, "这一份本来装不下，不然测不到砍")
        kept = json.loads(text)
        slices = [w[search_daily.OTHERS] for t in kept["today"]["tables"] for w in t["words"]]
        self.assertIsInstance(slices[0], list)
        self.assertIsNone(slices[-1])
        cut = slices.index(None)
        self.assertTrue(all(s is None for s in slices[cut:]), "只砍最后面的那几个词")
        self.assertTrue(all(isinstance(s, list) and len(s) == 3 for s in slices[:cut]))
        for before, after in zip(result["today"]["tables"], kept["today"]["tables"]):
            self.assertEqual(after["counts"], before["counts"])
            self.assertEqual(after["found"], before["found"])
            self.assertNotIn("found_cut", after)
            self.assertEqual([w["word"] for w in after["words"]], [w["word"] for w in before["words"]])
        self.assertEqual(kept["history"], result["history"])
        self.assertEqual(kept["month"], result["month"])
        # 只砍到刚好装得下：少砍一个词就装不下了。
        back = json.loads(text)
        back["today"]["tables"][cut // 15]["words"][cut % 15][search_daily.OTHERS] = \
            result["today"]["tables"][cut // 15]["words"][cut % 15][search_daily.OTHERS]
        self.assertGreater(len(json.dumps(back, ensure_ascii=False, separators=(",", ":"))),
                           panel_settings.CELL_MAX_CHARS)

    def test_when_even_without_slices_it_does_not_fit_the_old_order_goes_on_and_counts_stay(self):
        result = self.worst(60)
        text = search_daily.fit(result)
        self.assertLessEqual(len(text), panel_settings.CELL_MAX_CHARS)
        kept = json.loads(text)
        self.assertTrue(kept["today"].pop(search_daily.OTHERS_CUT), "页面上说装不下，不说没查成")
        self.assertNotIn('"others"', json.dumps(kept["today"]))
        self.assertEqual([t["counts"] for t in kept["today"]["tables"]],
                         [t["counts"] for t in result["today"]["tables"]])
        self.assertEqual(kept["month"], result["month"])
        # 除了那一个记号，和没有这一步时砍出来的一样：别人的帖不挤掉原来那几样。
        plain = json.loads(json.dumps(result))
        for t in plain["today"]["tables"]:
            for w in t["words"]:
                w.pop(search_daily.OTHERS)
        self.assertEqual(kept, json.loads(search_daily.fit(plain)))

    def test_a_result_that_fits_is_written_as_is(self):
        result = self.worst(1)
        self.assertEqual(json.loads(search_daily.fit(result)), result)


class TestRequestsUnchanged(unittest.TestCase):
    """留别人的帖不多发一个请求、不换先后：同样的页，打开和关掉这一步，发的请求一模一样。"""

    def scenario(self, *, keep: bool):
        day = Day()

        def pages(request):
            q = query(request)
            if q["keyword"] == WORD_B and q["page"] == "2":
                return fail_500(request)               # 乙的第 2 页失败：第二遍只补它
            if q["page"] == "1":
                base = 10 if q["keyword"] == WORD_A else 40
                return ok([note(1, "示例广告甲", kind="ads")] +
                          [note(base + i, f"示例标题{i}", liked=str(i)) for i in range(20)])
            return by_page(request)
        day.sender = Sender(default=pages)
        tables = [(LABEL_A, biz([record(105, f"{WORD_A}，{WORD_B}", 5), record(11, WORD_A, 6)])),
                  (LABEL_B, biz([record(205, f"{WORD_B}，{WORD_C}", 4)], table_id="tblB"))]
        # 关掉这一步 = 拿到第 1 页时不留别人的帖（改之前就是这样）。
        patch = (contextlib.nullcontext() if keep else
                 mock.patch.object(search_daily.DailyState, "_keep_others", lambda self, *a, **k: None))
        with patch:
            day.run(tables)
            day.clock.at += 600
            day.run(tables)                            # 第二遍
            day.clock.at = bj(9)
            day.run(tables)                            # 第二天
        asked = [(query(r)["keyword"], query(r)["page"]) for r in day.sender.requests]
        writes = [re.sub(r"lease\.[0-9a-f]+$", "lease.*", key) for key, _value in day.table.writes]
        return asked, writes, day

    def test_the_same_requests_in_the_same_order_and_the_same_feishu_writes(self):
        on, on_writes, day = self.scenario(keep=True)
        off, off_writes, plain = self.scenario(keep=False)
        self.assertEqual(on, off)
        # 第一天：三个词各 3 次（乙的第 2 页失败、重试一次，后面不翻），第二遍只补乙的第 2 页（2 次）；
        # 第二天又是 9 次。
        self.assertEqual(len(on), 9 + 2 + 9)
        self.assertEqual(on_writes, off_writes)
        self.assertTrue(words_of(day.result())[0][search_daily.OTHERS])
        self.assertNotIn(search_daily.OTHERS, json.dumps(plain.result()))
        self.assertEqual(day.state().data["day_calls"], plain.state().data["day_calls"])

    def test_the_cron_log_has_no_titles_or_links(self):
        _on, _writes, day = self.scenario(keep=True)
        text = "\n".join(day.logs + day.store_logs)
        for secret in ("示例标题", "xiaohongshu", "http", nid(10)):
            self.assertNotIn(secret, text)


class TestPage(unittest.TestCase):
    def run_day(self, pages, tables=None) -> Day:
        day = Day()
        day.sender = Sender(default=first_page(pages))
        day.run(tables or one_table())
        return day

    def test_the_fold_lists_title_likes_and_a_link_opening_in_a_new_tab(self):
        day = self.run_day({WORD_A: [note(9, "示例标题一", liked="321", token=TOKEN),
                                     note(105, "示例我们的帖")]})
        html = search_daily_view.section(view(day.table.value(search_daily.KEY_RESULT)))
        fold = html[html.index("<details class=fold><summary>"):]
        self.assertIn(f"<span class=fold-t>{search_daily_view.OTHERS_TITLE}</span>", fold)
        self.assertIn("<td>示例标题一</td>", fold)
        self.assertIn("<td class='num nowrap'>321</td>", fold)
        link = re.search(r"<a class='act see-post' href='([^']+)'[^>]*target=_blank rel='noopener noreferrer'>看帖子</a>",
                         fold)
        self.assertIsNotNone(link)
        self.assertTrue(link.group(1).startswith(f"https://www.xiaohongshu.com/explore/{nid(9)}?xsec_token="))
        self.assertNotIn("示例我们的帖", html)
        self.assertLess(html.index(search_daily_view.OTHERS_TITLE), html.index("近 14 天"),
                        "在这张表的近 14 天折叠上面")
        # 块⑤原来的数和字不变。
        self.assertIn(f"<b>{LABEL_A}</b>：查了 <span class=num>1</span> 个词", html)
        self.assertIn(f"K01 {WORD_A} · 3 页 · 搜到我们 1 篇", html)
        self.assertIn("查完了", html)
        page = page_for(view(day.table.value(search_daily.KEY_RESULT)))
        self.assertIn(search_daily_view.OTHERS_TITLE, page)

    def test_a_word_whose_first_page_failed_says_not_checked_today(self):
        day = self.run_day({WORD_A: [note(9, "示例标题一")], WORD_B: fail_500},
                           tables=one_table(words=f"{WORD_A}，{WORD_B}"))
        result = day.result()
        self.assertNotIn(search_daily.OTHERS, words_of(result)[1])
        html = search_daily_view.section(view(day.table.value(search_daily.KEY_RESULT)))
        self.assertIn(f"<td class=nowrap>K02 {WORD_B}</td><td colspan=3 class=muted>今天没查成</td>", html)
        self.assertIn("<td>示例标题一</td>", html)

    def test_no_other_posts_and_a_slice_cut_for_size_say_so(self):
        result = json.loads(self.run_day({WORD_A: [note(105, "示例我们的帖")]})
                            .table.value(search_daily.KEY_RESULT))
        self.assertEqual(words_of(result)[0][search_daily.OTHERS], [])
        html = search_daily_view.section(view(json.dumps(result)))
        self.assertIn("第 1 页上没有别人的帖", html)
        words_of(result)[0][search_daily.OTHERS] = None
        html = search_daily_view.section(view(json.dumps(result)))
        self.assertIn(search_daily_view.TOO_BIG, html)
        # 整块都砍了（连 null 都没留）：查了的词说装不下，第 1 页没拿到的照旧是今天没查成。
        del words_of(result)[0][search_daily.OTHERS]
        html = search_daily_view.section(view(json.dumps(result)))
        self.assertIn(search_daily_view.NOT_TODAY, html)
        result["today"][search_daily.OTHERS_CUT] = True
        html = search_daily_view.section(view(json.dumps(result)))
        self.assertIn(search_daily_view.TOO_BIG, html)
        self.assertNotIn(search_daily_view.NOT_TODAY, html)
        words_of(result)[0]["pages"] = 0
        html = search_daily_view.section(view(json.dumps(result)))
        self.assertIn(search_daily_view.NOT_TODAY, html)

    def test_a_stored_day_that_is_not_today_shows_no_fold(self):
        day = self.run_day({WORD_A: [note(9, "示例标题一")]})
        text = day.table.value(search_daily.KEY_RESULT)
        for now in (bj(9, 9), bj(9, 13), bj(10, 14)):
            later = view(text, now=now)
            self.assertNotIn(search_daily.OTHERS, json.dumps(later), "旧的那一份连 /api/strategy 都不给")
            html = search_daily_view.section(later)
            self.assertNotIn(search_daily_view.OTHERS_TITLE, html)
            self.assertNotIn("示例标题一", html)
            self.assertNotIn(search_daily_view.NOT_TODAY, html)
        # 手改成别的日子、却留着 others 的：页面自己也对一次日子。
        stale = search_daily.view(text, cap=100.0, problem="", feishu_base=BASE, now=bj(9, 13))
        stale["result"]["today"]["tables"][0]["words"][0][search_daily.OTHERS] = [{"title": "示例标题一"}]
        self.assertNotIn("示例标题一", search_daily_view.section(stale))

    def test_titles_are_escaped_and_only_http_links_are_kept(self):
        day = self.run_day({WORD_A: [note(9, "<script>alert(1)</script>")]})
        html = search_daily_view.section(view(day.table.value(search_daily.KEY_RESULT)))
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/sc", html)
        result = day.result()
        words_of(result)[0][search_daily.OTHERS] = [
            {"title": "<img src=x onerror=alert(1)>", "liked": "<b>1</b>", "url": "javascript:alert(1)"},
            {"title": "示例标题二", "liked": True, "url": "https://example.invalid/'><script>"}]
        html = search_daily_view.section(view(json.dumps(result)))
        self.assertNotIn("<img src=x", html)
        self.assertNotIn("<b>1</b>", html)
        self.assertNotIn("javascript:", html)
        self.assertNotIn("'><script>", html)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html)

    def test_a_hand_edited_slice_only_affects_this_block(self):
        day = self.run_day({WORD_A: [note(9, "示例标题一")]})
        for bad in ("x", 5, {"a": 1}, [1, "x", None], [{"title": 5, "liked": "abc", "url": 7}]):
            with self.subTest(bad=bad):
                result = day.result()
                words_of(result)[0][search_daily.OTHERS] = bad
                html = search_daily_view.section(view(json.dumps(result)))
                self.assertIn("搜索可见（每天一次）", html)
                self.assertNotIn(search_daily.BROKEN, html)

    def test_the_section_still_has_no_button_form_or_script(self):
        day = self.run_day({WORD_A: [note(9, "示例标题一")]})
        html = search_daily_view.section(view(day.table.value(search_daily.KEY_RESULT)))
        for banned in ("<button", "<form", "<script", "fetch(", "onclick", "/api/"):
            self.assertNotIn(banned, html)

    def test_not_in_the_daily_report(self):
        source = inspect.getsource(daily_report)
        self.assertNotIn("search_daily", source)
        self.assertNotIn(search_daily.KEY_RESULT, source)


if __name__ == "__main__":
    unittest.main()
