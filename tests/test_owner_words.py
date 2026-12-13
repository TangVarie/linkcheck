"""团队里没有技术，整套系统只有 owner 一个人维护（12-13 夜第二轮）：页面上叫人求助的话一律「截图发 owner」；
页面上不露设置名、钥匙名；「爆帖」展示给人看时写「爆贴」（飞书选项名照原样）。

这里钉的是批次 D2 管的几处：panel.py 回给页面的话（项目卡上的提示、各接口回的 error、悬停提示），
工作台首页、登录页、流量看板、数据大库、素人发帖。监控、策略、运营面板自己的页面字各有各的测试。
"""

import ast
import pathlib
import re
import unittest

from xhsearch import board, panel, panel_view, people
from xhsearch.config import Settings

from tests import test_board as tb
from tests import test_people as tp
from tests.test_strategy import visible_text

ROOT = pathlib.Path(__file__).resolve().parent.parent
HELP = ("找技术", "告诉工程", "截图给技术", "技术配", "找工程", "找负责人", "给技术看")
# XXX_API_KEY、XXX_TOKEN、XXX_URL 这类。两头不用 \b：Python 的正则里汉字也算 \w，「缺RAILWAY_API_TOKEN。」
# 这种紧贴着汉字写的，\b 抓不到；只认前后不是英文字母、数字、下划线。
SETTING_NAME = re.compile(r"(?<![A-Za-z0-9_])[A-Z][A-Z0-9]*_(?:[A-Z0-9]+_)*"
                          r"(?:KEY|TOKEN|URL|SECRET|ID|REGISTRY|PASSWORD)(?![A-Za-z0-9_])")
DOC = ROOT / "docs" / "面板.md"


def _literals(path: pathlib.Path) -> list:
    """一个文件里所有的字符串字面量（f-string 里写死的那几段也算），不含注释、文档串。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docs.add(id(first.value))
    return [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]


class TestSettingNamePattern(unittest.TestCase):
    """SETTING_NAME 本身：紧贴汉字、前后有标点的设置名都要抓到；普通英文、半截的不算。"""

    def test_catches(self):
        for text in ("运行记录还没接上，缺RAILWAY_API_TOKEN。", "运行记录还没接上，缺 RAILWAY_API_TOKEN。",
                     "没配FEISHU_REGISTRY的面板", "（PANEL_PUBLIC_URL）", "设置名是X_ID"):
            self.assertIsNotNone(SETTING_NAME.search(text), text)
        self.assertEqual(SETTING_NAME.search("缺RAILWAY_API_TOKEN。").group(0), "RAILWAY_API_TOKEN")

    def test_ignores(self):
        for text in ("截图发 owner。", "导出 CSV", "API_TOKENS", "my_API_KEY", "RAILWAY_API_TOKEN2", "爆贴、大爆"):
            self.assertIsNone(SETTING_NAME.search(text), text)


class TestDocsSayTheSame(unittest.TestCase):
    """docs/面板.md 跟着页面走（12-13 夜复核）。"""

    def test_monitor_row_names_execution(self):
        doc = DOC.read_text(encoding="utf-8")
        # 首页监控卡写「给监控投流、执行」：入口那张表 /monitor 一行也带上执行，按钮、标记照页面上的叫法写
        row = next(line for line in doc.splitlines() if line.startswith("| `/monitor` |"))
        self.assertIn("| 监控投流、执行：", row)
        self.assertIn("「已转交执行」", row)
        self.assertIn("「已处理」", row)
        self.assertNotIn("交给执行的行", doc)
        # 监控面板上那个按钮、那个标记确实叫这个
        self.assertIn("转交执行（<span id=execN>0</span>）</button>", panel_view._exec_button("风控中"))
        self.assertIn(">已转交执行</span>", panel_view._EXEC_CHIP)

    def test_ops_is_not_said_to_show_where_on_phones(self):
        # 手机上露「在哪」的只有流量看板、数据大库、素人发帖；运营面板和监控、策略面板一样窄屏藏着
        doc = DOC.read_text(encoding="utf-8")
        self.assertNotIn("和借同一套版式的运营面板", doc)
        self.assertIn("监控面板、策略面板、运营面板窄屏上先让给右边的按钮", doc)


class TestPanelPyMessages(unittest.TestCase):
    def test_no_one_is_told_to_find_tech(self):
        for text in _literals(ROOT / "xhsearch" / "panel.py"):
            for word in HELP:
                self.assertNotIn(word, text, text)

    def test_messages_that_reach_pages(self):
        self.assertEqual(panel.NOT_LINKED, "面板还没接上飞书，截图发 owner。")
        cfg = tb_config()
        cfg.show_balance = False
        self.assertEqual(panel.BalanceFeed(cfg, 60.0, read=lambda *a, **k: []).why_disabled(),
                         "余额这一块在后台关掉了；要看，截图发 owner")
        cfg.app_id = "cli_x"
        cfg.registry_target = ""
        self.assertEqual(panel.Projects(cfg, Settings()).why_disabled(),
                         "加表、删表、存面板设置，要先有一张存清单的飞书表，现在还没有。截图发 owner。")


class TestSubPagesAndPortal(unittest.TestCase):
    """首页、登录、流量看板、数据大库、素人发帖：看得见的字里没有叫人找技术的话、没有设置名。"""

    def pages(self):
        query, problems, found = tp.search(tp.mixed(), view="people")
        dquery, dproblems = board.parse_query({})
        dfound = board.search(tb.two_projects(), Settings(), dquery, now_ms=tb.NOW_MS)
        err = "读登记表失败：TimeoutError"
        return {
            "首页": panel_view.portal_page(),
            "登录": panel_view.login_page("口令不对"),
            "流量看板": tb.page(tb.build(tb.project([tb.row("a1", 1, tags=["爆贴"])]))),
            "流量看板（读挂了）": tb.page(tb.build(tb.project([tb.row("a1", 1)])), error=err),
            "流量看板（第一次没读成）": panel_view.board_page(query=board.BoardQuery(), problems=[], board=None,
                                                    error=err, fetched_at=0),
            "数据大库": panel_view.data_page(query=dquery, problems=dproblems, found=dfound, error="",
                                         fetched_at=tb.NOW_MS / 1000),
            "素人发帖": panel_view.people_page(query=query, problems=problems, found=found, error="",
                                           fetched_at=tb.NOW_MS / 1000, now_ms=tb.NOW_MS),
        }

    def test_help_words_and_setting_names(self):
        for name, html in self.pages().items():
            text = visible_text(html)
            for word in HELP:
                self.assertNotIn(word, text, name)
            self.assertIsNone(SETTING_NAME.search(text), name)

    def test_read_failed_sentences(self):
        self.assertTrue(panel_view.READ_FAILED.endswith("截图发 owner。"))
        self.assertTrue(panel_view.FIRST_READ_FAILED.endswith("截图发 owner。"))
        pages = self.pages()
        self.assertIn(panel_view.READ_FAILED, pages["流量看板（读挂了）"])
        self.assertIn(panel_view.FIRST_READ_FAILED, pages["流量看板（第一次没读成）"])

    def test_bao_tie_spelling(self):
        # 展示给人看的句子写「爆贴」；看板说明里「爆帖预备」是飞书里那个选项的原名，照原样写。
        for name, html in self.pages().items():
            text = visible_text(html).replace("「爆帖预备」", "")
            self.assertNotIn("爆帖", text, name)


def tb_config():
    return panel.PanelConfig.from_env({"PANEL_PASSWORD": "a-long-enough-password"})


if __name__ == "__main__":
    unittest.main()
