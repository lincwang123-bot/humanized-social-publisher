from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.configuration import (
    build_interactive_config,
    sanitize_check,
    validate_config,
    write_config,
)


def valid_config() -> dict:
    return {
        "accounts": {
            "xhs_main": {
                "platform": "xhs",
                "label": "示例账号",
                "profile_dir": "storage/profiles/xhs-main",
                "home_url": "https://creator.xiaohongshu.com/",
                "publish_url": "https://creator.xiaohongshu.com/publish/publish",
            }
        },
        "schedules": {"default_slots": ["10:30", "19:45"]},
        "safety": {
            "max_posts_per_account_per_day": 2,
            "max_posts_per_platform_per_day": 4,
            "min_interval_minutes": 60,
        },
    }


class ConfigurationTests(unittest.TestCase):
    def test_validates_account_and_schedule(self):
        self.assertEqual(validate_config(valid_config()), [])

    def test_rejects_duplicate_profile_and_bad_slot(self):
        cfg = valid_config()
        cfg["accounts"]["xhs_second"] = {
            **cfg["accounts"]["xhs_main"],
            "label": "第二账号",
        }
        cfg["schedules"]["default_slots"] = ["25:00"]
        errors = validate_config(cfg)
        self.assertTrue(any("共用了同一个浏览器档案" in item for item in errors))
        self.assertTrue(any("无效排期时间" in item for item in errors))

    def test_written_config_is_private_and_not_scanned(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "config.yaml"
            write_config(path, valid_config())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(sanitize_check(root), ["禁止提交的文件: config.yaml"])

    def test_sanitize_finds_absolute_user_path(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "README.md").write_text(
                "private=/" + "Users/example/Documents/data", encoding="utf-8"
            )
            self.assertEqual(
                sanitize_check(root),
                ["macOS 用户绝对路径: README.md"],
            )

    def test_first_run_wizard_builds_custom_account_and_schedule(self):
        answers = iter(
            [
                "demo-project",
                "Asia/Shanghai",
                "xhs",
                "1",
                "xhs_brand",
                "品牌账号",
                "brand-id",
                "09:15,20:45",
                "",
                "y",
                "3",
                "90",
            ]
        )
        with patch("builtins.input", side_effect=lambda _prompt: next(answers)):
            cfg = build_interactive_config()
        self.assertEqual(validate_config(cfg), [])
        self.assertEqual(cfg["schedules"]["default_slots"], ["09:15", "20:45"])
        self.assertEqual(cfg["accounts"]["xhs_brand"]["identity_hint"], "brand-id")


if __name__ == "__main__":
    unittest.main()
