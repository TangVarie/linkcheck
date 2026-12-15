"""测试包公共小工具。"""

import os
import shutil
import subprocess
import tempfile


def run_node_program(program: str, *, check: bool = True, timeout=None):
    """把 Node 脚本写到临时 .js 文件再执行：长脚本不走命令行 -e（Linux 单参数有上限、Windows 32KB 就报错）。"""
    node = shutil.which("node")
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
        fh.write(program)
        path = fh.name
    try:
        return subprocess.run([node, path], capture_output=True, text=True, check=check, timeout=timeout)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
