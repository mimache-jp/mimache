"""B2：リッチメニューの画像と設定が、LINE の決まりと webhook の言葉に合っていること（LINE には送らない）。"""
import json
import unittest

from scripts import richmenu


class RichMenuTest(unittest.TestCase):
    def test_image_and_areas(self):
        menu = json.loads(richmenu.MENU.read_text(encoding="utf-8"))
        self.assertEqual(richmenu.check(menu, richmenu.IMAGE.read_bytes()), [])
        cover = sum(a["bounds"]["width"] * a["bounds"]["height"] for a in menu["areas"])
        self.assertEqual(cover, 2500 * 1686)

    def test_dry_run_sends_nothing(self):
        self.assertEqual(richmenu.main([]), 0)


if __name__ == "__main__":
    unittest.main()
