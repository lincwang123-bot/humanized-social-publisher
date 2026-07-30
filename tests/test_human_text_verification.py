from __future__ import annotations

import unittest

from src.human import Human


class FakeLocator:
    def __init__(self, tag: str, value: str):
        self.tag = tag
        self.value = value

    def evaluate(self, _script: str) -> str:
        return self.tag.upper()

    def input_value(self) -> str:
        return self.value

    def inner_text(self) -> str:
        return self.value


class HumanTextVerificationTests(unittest.TestCase):
    def setUp(self):
        self.interaction = object.__new__(Human)

    def test_accepts_exact_text_and_append_suffix(self):
        self.interaction._verify_field_text(
            FakeLocator("input", "完整标题"),
            "完整标题",
            append=False,
        )
        self.interaction._verify_field_text(
            FakeLocator("div", "正文\n#标签"),
            "\n#标签",
            append=True,
        )

    def test_stops_when_page_text_differs(self):
        with self.assertRaisesRegex(RuntimeError, "文字与预期不一致"):
            self.interaction._verify_field_text(
                FakeLocator("textarea", "被截断"),
                "完整内容",
                append=False,
            )


if __name__ == "__main__":
    unittest.main()
