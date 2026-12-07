"""「老帖继续查」名单的格式（xhsearch/keep.py）。全是编的数据。"""

import ast
import json
import sys
import unittest
from pathlib import Path

from xhsearch import keep

A = "xhs:" + "a" * 24
B = "xhs:" + "b" * 24
C = "douyin:" + "7" * 19
URL_A = "xhs:url:" + "0" * 64
URL_B = "xhs:url:" + "1" * 64


def stored(*items):
    """[(键, 时刻, [别的认法…]), …] → 存着的那一格（dict）。"""
    return {key: {"at": at, "aka": list(aka)} for key, at, aka in items}


class TestParse(unittest.TestCase):
    def test_nothing_is_an_empty_book_not_an_error(self):
        for text in (None, "", "   ", "{坏", "[1, 2]", "null"):
            book = keep.parse(text)
            self.assertEqual(book.entries, (), text)
            self.assertEqual(book.error, "", text)
            self.assertFalse(book)

    def test_bad_entries_are_dropped_and_counted(self):
        value = stored((A, 1, [URL_A]))
        value.update({
            "row:recX": {"at": 2, "aka": []},                 # 连链接都没有的行
            "None:url:" + "1" * 64: {"at": 3, "aka": []},     # 认不出平台
            "xhs:" + "c" * 65: {"at": 4, "aka": []},          # 太长
            B: {"at": "5", "aka": []},                        # at 不是数
            "xhs:" + "d" * 24: {"at": True, "aka": []},       # bool 不算数
            "xhs:" + "e" * 24: {"at": 6, "aka": "xhs:x"},     # aka 不是数组
            "xhs:" + "f" * 24: {"at": 7, "aka": ["row:recY"]},  # aka 里有坏键
            C: "不是对象",
        })
        book = keep.parse(json.dumps(value))
        self.assertEqual([e.key for e in book.entries], [A])
        self.assertEqual(book.entries[0].aka, (URL_A,))
        self.assertEqual(book.dropped, 8)

    def test_cap_keeps_the_earliest_whatever_the_order(self):
        items = [(f"xhs:{i:024d}", 1000 - i, []) for i in range(25)]
        forward = keep.parse(json.dumps(stored(*items)))
        backward = keep.parse(json.dumps(stored(*reversed(items))))
        for book in (forward, backward):
            self.assertEqual(len(book.entries), keep.MAX_POSTS)
            self.assertEqual(len(book.over_cap), 5)
            # 最早点的（at 最小 = i 最大）算数，超出的是最晚点的那 5 篇。
            self.assertEqual({e.key for e in book.over_cap},
                             {f"xhs:{i:024d}" for i in range(5)})
        self.assertEqual(forward.entries, backward.entries)

    def test_same_moment_breaks_ties_by_key(self):
        book = keep.parse(json.dumps(stored((B, 5, []), (A, 5, []))))
        self.assertEqual([e.key for e in book.entries], [A, B])

    def test_an_entry_that_names_other_posts_is_dropped(self):
        """手改那一格、在一条的 aka 里塞别的帖子：整条不认。不然 20 条能装下 100 篇，
        上限形同虚设。"""
        value = {}
        for i in range(keep.MAX_POSTS):
            ids = [f"xhs:{i * 5 + j:024x}" for j in range(5)]
            value[ids[0]] = {"at": i, "aka": ids[1:]}
        book = keep.parse(json.dumps(value))
        self.assertEqual((book.entries, book.over_cap, book.dropped), ((), (), keep.MAX_POSTS))
        for i in range(100):
            self.assertIsNone(book.match([f"xhs:{i:024x}"]), i)
        # 跨平台的也不认。
        mixed = keep.parse(json.dumps(stored((A, 1, [C]))))
        self.assertEqual((mixed.entries, mixed.dropped), ((), 1))

    def test_one_post_with_its_link_aliases_is_still_accepted(self):
        """面板写进去的样子：一个作品 ID 加几条链接摘要（同一篇登记成不同的短链），
        或者链接摘要当键、作品 ID 在 aka 里。"""
        url_b = "xhs:url:" + "1" * 64
        url_c = "xhs:url:" + "2" * 64
        book = keep.parse(json.dumps(stored((A, 1, [URL_A]), (url_c, 2, [B, url_b]))))
        self.assertEqual(book.dropped, 0)
        self.assertEqual([e.key for e in book.entries], [A, url_c])
        self.assertEqual(book.match([B]).key, url_c)

    def test_unreadable_is_empty_with_the_reason(self):
        book = keep.unreadable("网络挂了")
        self.assertFalse(book)
        self.assertEqual(book.error, "网络挂了")
        self.assertIsNone(book.match([A]))


class TestMatch(unittest.TestCase):
    def setUp(self):
        self.book = keep.parse(json.dumps(stored((A, 2, [URL_A]), (B, 1, []))))

    def test_by_key_and_by_alias(self):
        self.assertEqual(self.book.match([A]).key, A)
        self.assertEqual(self.book.match(["xhs:" + "9" * 24, URL_A]).key, A)
        self.assertEqual(self.book.match([B]).key, B)

    def test_no_match(self):
        self.assertIsNone(self.book.match([C]))
        self.assertIsNone(self.book.match([]))

    def test_earliest_entry_wins(self):
        self.assertEqual(self.book.match([A, B]).key, B)


class TestAdd(unittest.TestCase):
    def test_new_post_is_added(self):
        value, existed = keep.add({}, A, [URL_A, "row:recX"], 1234)
        self.assertFalse(existed)
        self.assertEqual(value, {A: {"at": 1234, "aka": [URL_A]}})

    def test_repeat_via_shared_alias_merges_and_keeps_the_date(self):
        current = stored((URL_A, 100, []))
        value, existed = keep.add(current, A, [URL_A], 999)
        self.assertTrue(existed)
        self.assertEqual(value, {URL_A: {"at": 100, "aka": [A]}})
        again, existed = keep.add(value, A, [], 2000)
        self.assertTrue(existed)
        self.assertEqual(again, value)

    def test_full_at_the_cap(self):
        current = stored(*[(f"xhs:{i:024d}", i, []) for i in range(keep.MAX_POSTS)])
        with self.assertRaises(keep.Full) as raised:
            keep.add(current, A, [], 5000)
        self.assertEqual(raised.exception.count, keep.MAX_POSTS)
        self.assertIn("最多继续查 20 篇", str(raised.exception))
        # 已经在名单上的照样认：不占新名额。
        _, existed = keep.add(current, f"xhs:{3:024d}", [], 5000)
        self.assertTrue(existed)

    def test_malformed_entries_do_not_count_and_are_cleaned(self):
        current = stored(*[(f"xhs:{i:024d}", i, []) for i in range(keep.MAX_POSTS - 1)])
        current["row:recX"] = {"at": 1, "aka": []}
        current[B] = {"at": "坏", "aka": []}
        value, existed = keep.add(current, A, [], 5000)
        self.assertFalse(existed)
        self.assertEqual(len(value), keep.MAX_POSTS)
        self.assertNotIn("row:recX", value)
        self.assertNotIn(B, value)

    def test_bad_key_is_refused(self):
        for bad in ("row:recX", "None:url:" + "1" * 64, "", A + "\n"):     # 结尾带换行的也不认（整串匹配）
            with self.assertRaises(ValueError):
                keep.add({}, bad, [], 1)
        self.assertFalse(keep.valid_key(A + "\n"))

    def test_aliases_of_another_post_are_never_written(self):
        """写进去的每一条读回来都得认：别的帖子的 ID、别的平台的键不进 aka。"""
        value, existed = keep.add({}, A, [URL_A, B, C], 1)
        self.assertFalse(existed)
        self.assertEqual(value, {A: {"at": 1, "aka": [URL_A]}})
        merged, existed = keep.add(value, URL_A, [B], 2)
        self.assertTrue(existed)
        self.assertEqual(merged, value, "并进已有那一条时也不带别的帖子")
        for written in (value, merged):
            self.assertEqual(keep.parse_value(written).dropped, 0)

    def test_aka_is_capped(self):
        many = [f"xhs:url:{i:064d}" for i in range(9)]
        value, _ = keep.add({}, A, many, 1)
        self.assertEqual(len(value[A]["aka"]), keep.MAX_AKA)


class TestLearn(unittest.TestCase):
    """短链加进名单时还没展开，后来展开出来的作品 ID 并进 aka（panel.Keeping.reconcile 用）。"""

    def test_the_resolved_id_is_merged_and_the_date_kept(self):
        current = stored((URL_A, 100, []))
        value = keep.learn(current, URL_A, A)
        self.assertEqual(value, {URL_A: {"at": 100, "aka": [A]}})
        self.assertEqual(current, stored((URL_A, 100, [])), "纯函数：不改传进来的那份")
        self.assertEqual(keep.parse_value(value).match([A]).key, URL_A)
        self.assertEqual(keep.parse_value(value).dropped, 0)

    def test_existing_aliases_are_kept_when_the_id_is_added(self):
        value = keep.learn(stored((URL_A, 100, [URL_B])), URL_A, A)
        self.assertEqual(value, {URL_A: {"at": 100, "aka": [URL_B, A]}})

    def test_an_id_another_entry_already_has_is_not_merged(self):
        """同一篇点了两次（一条只有短链摘要、一条按 ID）：不把 ID 并进前一条，免得后一条在面板上显示找不到。"""
        self.assertIsNone(keep.learn(stored((URL_A, 100, []), (A, 200, [])), URL_A, A))
        self.assertIsNone(keep.learn(stored((URL_A, 100, []), (URL_B, 200, [A])), URL_A, A))

    def test_nothing_to_write_is_none(self):
        merged = stored((URL_A, 100, [A]))
        self.assertIsNone(keep.learn(merged, URL_A, A), "已经记着")
        self.assertIsNone(keep.learn(merged, A, URL_A), "名单上没有这个键的一条")
        self.assertIsNone(keep.learn(stored((A, 1, [])), A, A))
        self.assertIsNone(keep.learn({}, URL_A, A))
        self.assertIsNone(keep.learn(None, URL_A, A))
        self.assertIsNone(keep.learn(stored((URL_A, 1, [])), URL_A, "row:recX"))

    def test_a_foreign_id_or_platform_is_never_merged(self):
        has_id = stored((URL_A, 100, [B]))
        self.assertIsNone(keep.learn(has_id, URL_A, A), "已经记着别的作品 ID")
        self.assertIsNone(keep.learn(stored((URL_A, 100, [])), URL_A, C), "别的平台")

    def test_full_aka_is_left_alone(self):
        full = stored((URL_A, 100, [f"xhs:url:{i:064d}" for i in range(1, keep.MAX_AKA + 1)]))
        self.assertIsNone(keep.learn(full, URL_A, A))

    def test_other_entries_are_kept_and_bad_ones_cleaned(self):
        current = stored((URL_A, 100, []), (B, 5, []))
        current["row:recX"] = {"at": 1, "aka": []}
        value = keep.learn(current, URL_A, A)
        self.assertEqual(value, {URL_A: {"at": 100, "aka": [A]}, B: {"at": 5, "aka": []}})


class TestRemove(unittest.TestCase):
    def test_known_unknown_and_over_cap(self):
        current = stored(*[(f"xhs:{i:024d}", i, []) for i in range(keep.MAX_POSTS + 2)])
        last = f"xhs:{keep.MAX_POSTS + 1:024d}"
        self.assertIn(last, [e.key for e in keep.parse_value(current).over_cap])
        self.assertNotIn(last, keep.remove(current, last))
        self.assertNotIn(f"xhs:{0:024d}", keep.remove(current, f"xhs:{0:024d}"))
        self.assertEqual(keep.remove(current, C), current)
        self.assertEqual(keep.remove({"row:recX": 1}, C), {})


class TestStdlibOnly(unittest.TestCase):
    def test_imports_nothing_from_the_package(self):
        """cron 和面板拿同一个 parse 认名单：这个模块不能顺手拖进别的依赖。"""
        source = Path(keep.__file__).read_text(encoding="utf-8")
        names = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "不 import 包里的别的模块")
                names.add((node.module or "").split(".")[0])
        stdlib = set(sys.stdlib_module_names) | {"__future__"}
        self.assertLessEqual(names, stdlib, names - stdlib)


if __name__ == "__main__":
    unittest.main()
