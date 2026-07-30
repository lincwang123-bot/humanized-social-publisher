from __future__ import annotations

import unittest

from src.accounts import list_accounts, resolve_account


def _config() -> dict:
    return {
        "accounts": {
            "xhs": {
                "platform": "xhs",
                "label": "小红书",
                "profile_dir": "storage/profiles/xhs",
            },
            "douyin_main": {
                "platform": "douyin",
                "label": "抖音主号",
                "profile_dir": "storage/profiles/douyin-main",
                "identity_hint": "主号昵称",
            },
            "douyin_secondary": {
                "platform": "douyin",
                "label": "抖音副号",
                "profile_dir": "storage/profiles/douyin-secondary",
                "identity_hint": "副号昵称",
            },
        }
    }


class AccountConfigTests(unittest.TestCase):
    def test_lists_only_requested_platform_without_exposing_profile_path(self):
        accounts = list_accounts(_config(), platform="douyin")

        self.assertEqual(
            [a["key"] for a in accounts],
            ["douyin_main", "douyin_secondary"],
        )
        self.assertNotIn("profile_dir", accounts[0])
        self.assertEqual(accounts[0]["label"], "抖音主号")
        self.assertTrue(accounts[0]["identity_configured"])

    def test_requires_explicit_choice_when_platform_has_multiple_accounts(self):
        with self.assertRaisesRegex(ValueError, "请选择具体账号"):
            resolve_account(_config(), "douyin")

    def test_resolves_explicit_account_and_rejects_cross_platform_account(self):
        account = resolve_account(_config(), "douyin", "douyin_secondary")
        self.assertEqual(account["key"], "douyin_secondary")

        with self.assertRaisesRegex(ValueError, "不属于平台"):
            resolve_account(_config(), "xhs", "douyin_main")

    def test_legacy_single_platform_key_remains_compatible(self):
        cfg = {
            "accounts": {
                "douyin": {
                    "profile_dir": "storage/profiles/douyin",
                    "home_url": "https://creator.douyin.com/",
                }
            }
        }
        account = resolve_account(cfg, "douyin")
        self.assertEqual(account["key"], "douyin")
        self.assertEqual(account["platform"], "douyin")

    def test_rejects_two_accounts_sharing_the_same_profile(self):
        cfg = _config()
        cfg["accounts"]["douyin_secondary"]["profile_dir"] = "storage/profiles/douyin-main"

        with self.assertRaisesRegex(ValueError, "共用了同一个浏览器档案"):
            resolve_account(cfg, "douyin", "douyin_main")


if __name__ == "__main__":
    unittest.main()
