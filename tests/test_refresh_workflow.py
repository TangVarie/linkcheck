"""公开仓的手动工作流（.github/workflows/refresh.yml）只跑不花钱的模式（D-235）。

Actions 日志谁都能看，运行租约又拦不住 Actions 和 Railway 两个付费执行者：这里只留
doctor / estimate，也不读仓库 secrets 里的付费 Key——estimate 拿的是固定占位 Key。
"""

from __future__ import annotations

import pathlib
import re
import unittest

WORKFLOW = pathlib.Path(__file__).resolve().parent.parent / ".github" / "workflows" / "refresh.yml"


class TestRefreshWorkflowStaysFree(unittest.TestCase):

    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def options(self) -> list[str]:
        lines = self.text.splitlines()
        start = next(n for n, line in enumerate(lines) if line.strip() == "options:")
        out = []
        for line in lines[start + 1:]:
            match = re.match(r"\s*-\s+([\w-]+)", line)
            if not match:
                break
            out.append(match.group(1))
        return out

    def test_only_doctor_and_estimate_can_be_picked(self):
        self.assertEqual(self.options(), ["doctor", "estimate"])
        self.assertIn("doctor|estimate)", self.text, "运行前那道 case 拦截不能丢")
        self.assertNotRegex(self.text, r"(?m)^\s*schedule:", "不许有定时")

    def test_paid_keys_are_not_read_from_secrets(self):
        for name in ("TIKHUB_API_KEY", "SOCIALDATAX_API_KEY"):
            self.assertNotIn(f"secrets.{name}", self.text, f"{name} 不该从 Actions secrets 里读")
        self.assertRegex(self.text, r"(?m)^\s*TIKHUB_API_KEY: placeholder-not-a-real-key\s*$")

    def test_structured_log_stays_off(self):
        self.assertIn('RUN_LOG_JSON: "0"', self.text)


if __name__ == "__main__":
    unittest.main()
