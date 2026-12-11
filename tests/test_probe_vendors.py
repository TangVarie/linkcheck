"""tools/probe_vendors.py 的参数检查和字段计数（Codex 审查 PR 160）。

这个脚本带 --yes 才真发请求、会扣费；这里只测「发之前就该拦下来的」和纯函数，一个请求都不发。
"""

from __future__ import annotations

import contextlib
import io
import unittest

from tools import probe_vendors as pv

NOTE = "https://www.xiaohongshu.com/explore/6740e5a0000000000703a1b2"
OTHER = "https://www.xiaohongshu.com/explore/6740e5a0000000000703a1b3"


def dry_run(*argv: str) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        pv.main(list(argv))
    return out.getvalue()


class TestArguments(unittest.TestCase):
    def test_misspelled_call_type_is_refused_before_anything_is_planned(self):
        with self.assertRaises(SystemExit) as caught:
            dry_run("--xhs", f"a={NOTE}", "--what", "detial", "--yes")
        self.assertIn("detial", str(caught.exception))

    def test_two_posts_with_one_name_on_one_platform_are_refused(self):
        with self.assertRaises(SystemExit) as caught:
            dry_run("--xhs", f"a={NOTE}", "--xhs", f"a={OTHER}")
        self.assertIn("'a'", str(caught.exception))

    def test_latest_on_adds_the_latest_sort_probe_for_those_posts_only(self):
        plan = dry_run("--xhs", f"a={NOTE}", "--xhs", f"b={OTHER}", "--only", "tikhub",
                       "--latest-on", "b")
        latest = [line for line in plan.splitlines() if "comments_latest" in line]
        self.assertTrue(latest)
        self.assertTrue(all(" b " in line for line in latest))

    def test_latest_on_a_post_that_was_not_given_is_refused(self):
        with self.assertRaises(SystemExit):
            dry_run("--xhs", f"a={NOTE}", "--latest-on", "typo")


class TestFlags(unittest.TestCase):
    def test_tags_from_every_array_are_counted(self):
        payload = {"comments": [{"content": "x", "show_tags": ["is_author"],
                                 "show_tags_v2": [{"type": "user_top"}]}]}
        flags = pv._flags(payload)
        self.assertEqual(flags.get("置顶"), 1)
        self.assertTrue(flags.get("作者本人"))


if __name__ == "__main__":
    unittest.main()
