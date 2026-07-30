from __future__ import annotations

import unittest

from src.publishers.douyin import _select_cover_paths


class DouyinCoverTests(unittest.TestCase):
    def test_recognizes_vertical_and_horizontal_cover_names(self):
        covers = _select_cover_paths(
            [
                "/tmp/douyin-vertical-1080x1440.png",
                "/tmp/douyin-horizontal-1440x1080.png",
            ]
        )

        assert covers is not None
        self.assertEqual(
            covers["vertical_cover"].name,
            "douyin-vertical-1080x1440.png",
        )
        self.assertEqual(
            covers["horizontal_cover"].name,
            "douyin-horizontal-1440x1080.png",
        )

    def test_rejects_an_incomplete_cover_pair(self):
        with self.assertRaisesRegex(ValueError, "必须同时提供"):
            _select_cover_paths(["/tmp/douyin-vertical-1080x1440.png"])

    def test_allows_video_packages_without_custom_covers(self):
        self.assertIsNone(_select_cover_paths([]))


if __name__ == "__main__":
    unittest.main()
