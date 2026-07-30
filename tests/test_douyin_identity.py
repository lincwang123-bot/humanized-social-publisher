from __future__ import annotations

import unittest

from src.publishers.douyin import (
    _identity_hints,
    _identity_matches,
    _is_verified_manage_context,
    _needs_publish_verification,
)


class DouyinIdentityTests(unittest.TestCase):
    def test_accepts_string_or_list_hints(self):
        self.assertEqual(_identity_hints("creator_demo"), ["creator_demo"])
        self.assertEqual(
            _identity_hints(["creator_demo", "account-123"]),
            ["creator_demo", "account-123"],
        )

    def test_requires_every_configured_hint(self):
        body = "创作者中心 creator_demo 账号：account-123 内容管理"
        self.assertTrue(_identity_matches(body, ["creator_demo", "account-123"]))
        self.assertFalse(_identity_matches(body, ["creator_demo", "另一个账号"]))

    def test_recognizes_publish_verification_challenge(self):
        self.assertTrue(_needs_publish_verification("接收短信验证码 获取验证码"))
        self.assertFalse(_needs_publish_verification("作品管理 已发布"))

    def test_requires_real_manage_status_before_marking_success(self):
        self.assertTrue(_is_verified_manage_context("目标作品 审核中"))
        self.assertTrue(_is_verified_manage_context("目标作品 已发布"))
        self.assertFalse(_is_verified_manage_context("目标作品 继续编辑"))


if __name__ == "__main__":
    unittest.main()
