"""守卫：xhsearch/ 下所有 .py 里会显示给人看的字，不再叫人去找技术 / 工程 / 负责人，也不再叫「注册表」（12-13 夜）。

团队里没有技术、工程、负责人这些人可找，整套系统只有 owner 一个人维护：页面上叫人求助的话一律「截图发 owner」；
存表清单的那张飞书表全站统一叫「登记表」。今晚四批各改了自己的页面，这条把全包扫一遍，以后谁再写回来就红。

怎么扫：用 ast 读每个文件里所有的字符串常量（f-string 里写死的那几段也算），跳过文档串（模块、类、函数第一条
语句是字符串的那种）；注释本来就不在 ast 里。页面 HTML、接口回的 error / message、诊断、试跑报告、日报、日志里
的话都是字符串常量，都在扫的范围里。

只给机器用、不上页面的字符串（极少）也照样扫，不开白名单：真碰上了就换个写法（比如认老数据用的正则）。
失败时报出 文件:行号:原句，照着就能找到。
"""

import ast
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "xhsearch"

# 叫人去找技术 / 工程 / 负责人的说法。短的盖住长的（「找技术」盖住「找技术配」「找技术核对」「找技术看一下」，
# 「发给技术」盖住「负责人发给技术」），长的也照样列出来，一眼看得出要拦的是哪些。后面几个「工程」的是
# 12-13 夜扫出来的另一种写法（「这条截图发给工程」），一起拦。
ASK_FOR_HELP = (
    "找技术", "找工程", "告诉工程", "告诉技术", "截图给技术", "截图告诉技术", "发给技术", "交给技术",
    "问技术", "技术配", "找技术配", "找技术核对", "找技术看一下", "技术看", "给技术看", "技术已配",
    "找负责人", "负责人发给技术",
    "截图给工程", "发给工程", "交给工程", "问工程", "给工程看", "工程配",
)
OLD_TABLE_NAME = "注册表"


def _docstrings(tree: ast.AST) -> set:
    """模块、类、函数第一条语句是字符串的那种（文档串）——它们的 id。"""
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                docs.add(id(first.value))
    return docs


def strings_in(source: str) -> list:
    """一份源码里所有不是文档串的字符串常量：[(行号, 值)]。f-string 里写死的那几段在 ast 里也是 Constant，一起算。"""
    tree = ast.parse(source)
    docs = _docstrings(tree)
    return [(node.lineno, node.value) for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs]


def package_strings() -> list:
    """xhsearch/ 下每个 .py 的字符串常量：[(相对路径, 行号, 值)]。"""
    out = []
    for path in sorted(PACKAGE.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        out += [(rel, line, value) for line, value in strings_in(path.read_text(encoding="utf-8"))]
    return out


def hits(strings: list, words) -> list:
    """含 words 里任一个的那几处，每处一行「文件:行号:原句」。多行的字符串（页面 HTML、脚本）报出命中的那一行，
    行号按字符串开头往下数。"""
    found = []
    for rel, start, value in strings:
        for offset, line in enumerate(value.split("\n")):
            if any(word in line for word in words):
                found.append(f"{rel}:{start + offset}:{line.strip()}")
    return found


class TestScanner(unittest.TestCase):
    """扫描本身：文档串跳过，f-string 里的常量片段、普通字符串、多行字符串都扫到，行号对得上。"""

    SAMPLE = '\n'.join([
        '"""模块文档串：找技术。"""',
        'class A:',
        '    """类文档串：找技术。"""',
        '    def f(self, n):',
        '        """函数文档串：找技术。"""',
        '        x = "普通字符串：找技术"',
        '        return f"第 {n} 行：找技术" + x',
        'PAGE = """<p>一行</p>',
        '<p>找技术</p>"""',
    ])

    def test_docstrings_are_skipped_and_the_rest_are_found(self):
        found = hits([("demo.py", line, value) for line, value in strings_in(self.SAMPLE)], ("找技术",))
        self.assertEqual(sorted(found), sorted([
            "demo.py:6:普通字符串：找技术",
            "demo.py:7:行：找技术",          # f-string 里写死的那一段
            "demo.py:9:<p>找技术</p>",       # 多行字符串里第二行
        ]))

    def test_the_whole_package_is_read(self):
        strings = package_strings()
        files = {rel for rel, _line, _value in strings}
        self.assertIn("xhsearch/panel.py", files)
        self.assertIn("xhsearch/panel_view.py", files)
        self.assertGreater(len(files), 40)
        self.assertGreater(len(strings), 10000)
        # 回给页面的一句话确实在扫的范围里
        values = {value for _rel, _line, value in strings}
        self.assertIn("面板还没接上飞书，截图发 owner。", values)


class TestNoOneIsToldToFindTech(unittest.TestCase):
    def test_no_ask_for_tech_engineer_or_lead(self):
        found = hits(package_strings(), ASK_FOR_HELP)
        self.assertEqual(found, [], "叫人求助一律写「截图发 owner」（团队里没有技术、工程、负责人可找）：\n"
                         + "\n".join(found))

    def test_the_table_list_is_called_dengjibiao(self):
        found = hits(package_strings(), (OLD_TABLE_NAME,))
        self.assertEqual(found, [], "存表清单的那张飞书表全站统一叫「登记表」：\n" + "\n".join(found))


if __name__ == "__main__":
    unittest.main()
