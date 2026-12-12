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


class TestPosts(unittest.TestCase):
    def test_douyin_link_forms_the_main_program_knows(self):
        """?modal_id= 这种主程序认得的形态，脚本也要认出 ID，不然那篇的调用会被悄悄跳过。"""
        post = pv.parse_post("douyin", "d=https://www.douyin.com/jingxuan?modal_id=7683833454756102145")
        self.assertEqual(post.post_id, "7683833454756102145")

    def test_xhs_link_forms(self):
        for link in (NOTE, NOTE.replace("/explore/", "/discovery/item/") + "?xsec_token=x",
                     NOTE.replace("/explore/", "/item/"), "6740e5a0000000000703a1b2"):
            self.assertEqual(pv.parse_post("xhs", f"a={link}").post_id, "6740e5a0000000000703a1b2", link)

    def test_a_name_that_cannot_be_a_file_name_is_refused_before_sending(self):
        for bad in ("public/private", "a\\b", "..", ".hidden", "a:b"):
            with self.assertRaises(SystemExit, msg=bad):
                pv.parse_post("xhs", f"{bad}={NOTE}")
        self.assertEqual(pv.parse_post("xhs", f"置顶帖={NOTE}").label, "置顶帖")


class TestCommentCount(unittest.TestCase):
    def test_tag_arrays_and_replies_are_not_counted_as_the_page(self):
        """置顶评论的 show_tags_v2 里两个对象都带 text（真实响应形态，见 test_providers.PINNED_COMMENT），
        楼中楼也带 content：这一页只有一条评论。"""
        from tests.test_providers import PINNED_COMMENT
        comment = dict(PINNED_COMMENT, sub_comments=[{"content": "回复1"}, {"content": "回复2"},
                                                     {"content": "回复3"}])
        result = pv.Result(call=None, status=200, payload={"data": {"comments": [comment]}})
        self.assertEqual(pv.digest(result)["这一页评论条数"], 1)


class TestEmptyPlan(unittest.TestCase):
    def test_nothing_to_send_ends_cleanly_without_writing(self):
        """选的组合一家都测不了（EveryInfra 没有网页详情）：带 --yes 也正常结束、不建目录。"""
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "never"
            plan = dry_run("--xhs", f"a={NOTE}", "--only", "everyinfra", "--what", "detail_web",
                           "--out", str(out), "--yes")
            self.assertIn("一次调用都没排上", plan)
            self.assertFalse(out.exists())


class TestFlags(unittest.TestCase):
    def test_tags_from_every_array_are_counted(self):
        payload = {"comments": [{"content": "x", "show_tags": ["is_author"],
                                 "show_tags_v2": [{"type": "user_top"}]}]}
        flags = pv._flags(payload)
        self.assertEqual(flags.get("置顶"), 1)
        self.assertTrue(flags.get("作者本人"))

    def test_an_author_like_is_not_an_author_comment(self):
        flags = pv._flags({"comments": [{"content": "读者的评论", "is_author": False,
                                         "liked_by_author": True}]})
        self.assertNotIn("作者本人", flags)
        self.assertEqual(flags.get("作者赞过"), 1)


if __name__ == "__main__":
    unittest.main()
