"""守卫：xhsearch/ 下所有 .py（加上 cli.py、tools/ 下的脚本）里会显示给人看的字，不再叫人去找技术 / 工程 /
负责人 / 管理员，也不再叫「注册表」（12-13 夜）。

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
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "xhsearch"

# 叫人去找技术 / 工程 / 负责人 / 管理员的说法。不是一张写死的短语表（换个说法就漏），按句式拦：
# ① 动词（找 / 问 / 告诉 / 联系 / 请 / 让 / 等 / 交给 / 发给 / 转给 / 截图给 / 截图发 / 截图告诉……）后面跟这几个角色：
#    「截图发技术」「有问题问负责人」「联系技术」「请飞书管理员调高上限」都在这条里；
# ② 把技术、工程当成一个人：技术同事、工程师、技术看、技术配、技术已配……；
# ③「负责人」整个词不许出现（「负责人用」「负责人设了每月上限」都是这种），只放过「项目负责人」——投流预算、
#    投流人群两列的填写提示，说的是业务上谁填这一格，不是叫人求助；
# ④「飞书管理员」：团队里没有这个人可找。
# 这几条拦不到「技术」「工程」「管理员」本身：只给机器用的那两个式子（ops.py 把写作台原话里「找工程 / 找技术」
# 换掉的那个、监控面板认老报告「（给技术看）」打头的那个）里有这两个字，但前后都不成句，不会被当成叫人求助。
ASK_FOR_HELP = re.compile("|".join([
    r"(?:找|问|告诉|联系|请|让|等|交给?|发给?|转给?|截图(?:给|发给?|告诉)?)\s*(?:飞书|项目)?(?:技术|工程|负责人|管理员)",
    r"(?:技术|工程)(?:师|同事|人员|支持|看|配|已配|核对)",
    r"(?<!项目)负责人",
    r"飞书管理员",
]))
OLD_TABLE_NAME = re.compile("注册表")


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


def scanned_files() -> list:
    """扫哪些文件：xhsearch/ 下每个 .py（递归），加上 cli.py 和 tools/ 下的脚本——它们打到日志、终端里的话也是人看的。"""
    return sorted(PACKAGE.rglob("*.py")) + [ROOT / "cli.py"] + sorted((ROOT / "tools").glob("*.py"))


def package_strings() -> list:
    """要扫的每个 .py 的字符串常量：[(相对路径, 行号, 值)]。"""
    out = []
    for path in scanned_files():
        rel = path.relative_to(ROOT).as_posix()
        out += [(rel, line, value) for line, value in strings_in(path.read_text(encoding="utf-8"))]
    return out


def hits(strings: list, pattern) -> list:
    """命中 pattern（编译好的正则）的那几处，每处一行「文件:行号:原句」。多行的字符串（页面 HTML、脚本）报出命中的
    那一行，行号按字符串开头往下数。"""
    found = []
    for rel, start, value in strings:
        for offset, line in enumerate(value.split("\n")):
            if pattern.search(line):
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
        found = hits([("demo.py", line, value) for line, value in strings_in(self.SAMPLE)], re.compile("找技术"))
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
        self.assertIn("cli.py", files)
        self.assertIn("tools/export_comment_handling.py", files)
        self.assertGreater(len(files), 40)
        self.assertGreater(len(strings), 10000)
        # 回给页面的一句话确实在扫的范围里
        values = {value for _rel, _line, value in strings}
        self.assertIn("面板还没接上飞书，截图发 owner。", values)


class TestPatterns(unittest.TestCase):
    """拦的句式本身：换个说法也拦得住；只给机器用的式子、「项目负责人填」、「截图发 owner」不误报。"""

    CAUGHT = (
        # 12-13 夜复核时往代码里临时加、原来那张短语表没拦住的几种
        "截图发技术", "截图发工程", "有问题问负责人", "（负责人用）", "联系技术同事",
        # 这次从页面上删掉的老说法
        "要面板代劳找技术配", "这条截图发给工程", "截图告诉技术", "找技术看一下", "（给技术看）结果条目的类型：",
        "负责人设了每月上限", "负责人用的设置", "请飞书管理员调高上限，或者截图发 owner。",
        # 别的换法
        "发技术", "联系工程", "问一下工程师", "技术已配", "交给工程", "转给技术", "告诉管理员", "找项目负责人",
        "飞书管理员调高上限",
    )
    PASSED = (
        "截图发 owner", "（给 owner 看）结果条目的类型：", "项目负责人填", "执行投流的同事填", "登记表里没有这一行",
        # 只给机器用的两个式子（ops.py、panel_view.py 里原样）
        r"找(?:工程|技术)[^，。；：！？、,.;:!?\n（）()「」]*",
        "var TRIAL_TECH_MARK = /^（给(?: owner |技术)看）/;",
        # 「新建表给谁开权限」那段脚本注释：说的是不在面板上露可管理的人，不是叫人去找谁
        "// 是运营共用的，管理权限不能是面板上点一下就给自己的东西，管理员是谁也不该",
    )

    def test_caught(self):
        missed = [text for text in self.CAUGHT if not ASK_FOR_HELP.search(text)]
        self.assertEqual(missed, [])

    def test_not_flagged(self):
        flagged = [text for text in self.PASSED if ASK_FOR_HELP.search(text)]
        self.assertEqual(flagged, [])

    def test_planted_in_source_is_reported_with_its_line(self):
        source = "\n".join([
            'def f():',
            '    """文档串：问负责人。"""',
            '    a = "看不懂就截图发技术"',
            '    return f"第 {a} 行（负责人用）"',
        ])
        found = hits([("demo.py", line, value) for line, value in strings_in(source)], ASK_FOR_HELP)
        self.assertEqual(sorted(found), ["demo.py:3:看不懂就截图发技术", "demo.py:4:行（负责人用）"])


class TestNoOneIsToldToFindTech(unittest.TestCase):
    def test_no_ask_for_tech_engineer_or_lead(self):
        found = hits(package_strings(), ASK_FOR_HELP)
        self.assertEqual(found, [], "叫人求助一律写「截图发 owner」（团队里没有技术、工程、负责人、管理员可找）：\n"
                         + "\n".join(found))

    def test_the_table_list_is_called_dengjibiao(self):
        found = hits(package_strings(), OLD_TABLE_NAME)
        self.assertEqual(found, [], "存表清单的那张飞书表全站统一叫「登记表」：\n" + "\n".join(found))


if __name__ == "__main__":
    unittest.main()
