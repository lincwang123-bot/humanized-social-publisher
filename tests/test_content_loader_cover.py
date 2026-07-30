import json
import tempfile
import unittest
from pathlib import Path

from src.content_loader import load_post


class ContentLoaderCoverTests(unittest.TestCase):
    def test_resolves_declared_cover_without_mixing_it_into_post_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / "package"
            media = root / "media"
            covers = root / "covers"
            package.mkdir()
            media.mkdir()
            covers.mkdir()
            video = media / "final.mp4"
            cover = covers / "xhs-cover.png"
            video.write_bytes(b"video")
            cover.write_bytes(b"png")
            (package / "post.json").write_text(
                json.dumps(
                    {
                        "platform": "xhs",
                        "title": "测试",
                        "videos": ["../media/final.mp4"],
                        "cover": "../covers/xhs-cover.png",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            post = load_post(package)

            self.assertEqual(post["cover"], str(cover.resolve()))
            self.assertEqual(post["images"], [])
            self.assertEqual(post["videos"], [str(video.resolve())])


if __name__ == "__main__":
    unittest.main()
