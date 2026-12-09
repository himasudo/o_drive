import re
import unittest
from pathlib import Path

README = Path(__file__).resolve().parent.parent / "README.md"


def _usage_section():
    lines = README.read_text(encoding="utf-8").splitlines()
    start = level = None
    for i, line in enumerate(lines):
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m and "usage" in m.group(2).lower():
            start, level = i, len(m.group(1))
            break
    if start is None:
        raise AssertionError("README has no Usage heading")
    body = []
    for line in lines[start + 1:]:
        m = re.match(r"^(#{1,6})\s", line)
        if m and len(m.group(1)) <= level:
            break
        body.append(line)
    return "\n".join(body)


class ReadmeUsageTests(unittest.TestCase):
    def test_usage_section_names_the_three_commands(self):
        text = _usage_section()
        for command in ("o_drive scan", "o_drive summary", "o_drive serve"):
            self.assertIn(command, text, command)

    def test_usage_section_names_the_arguments_and_the_token(self):
        text = _usage_section()
        self.assertIn("--port", text)
        self.assertRegex(text, r"(?i)\bpath")
        self.assertRegex(text, r"(?i)token")


if __name__ == "__main__":
    unittest.main()
