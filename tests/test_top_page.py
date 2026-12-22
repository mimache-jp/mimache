"""トップページの検索・共有向けの設定（タイトル・説明・OGP・構造化データ・サイトマップ・robots.txt）。"""
import json
import re
import struct
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
URL = json.loads((ROOT / "config" / "public.json").read_text(encoding="utf-8"))["worker_url"]


class TopPageTest(unittest.TestCase):
    def setUp(self):
        self.t = (DOCS / "index.html").read_text(encoding="utf-8")

    def test_meta_and_ogp(self):
        for prop in ("og:title", "og:description", "og:image", "og:url", "og:type"):
            self.assertIn(f'property="{prop}"', self.t)
        self.assertIn(f'content="{URL}/assets/og.png"', self.t)
        self.assertIn('name="twitter:card" content="summary_large_image"', self.t)
        self.assertIn(f'<link rel="canonical" href="{URL}/">', self.t)
        desc = re.search(r'<meta name="description" content="([^"]+)"', self.t).group(1)
        self.assertLessEqual(len(desc), 120)

    def test_structured_data_is_valid_json(self):
        block = re.search(r'<script type="application/ld\+json">(.*?)</script>', self.t, re.S).group(1)
        data = json.loads(block)
        self.assertEqual({g["@type"] for g in data["@graph"]}, {"WebSite", "Organization"})

    def test_og_image_size(self):
        raw = (DOCS / "assets" / "og.png").read_bytes()
        self.assertEqual(raw[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack(">II", raw[16:24]), (1200, 630))

    def test_robots_and_sitemap(self):
        robots = (DOCS / "robots.txt").read_text(encoding="utf-8")
        self.assertIn(f"Sitemap: {URL}/sitemap.xml", robots)
        for p in ("/admin", "/api/", "/liff/"):
            self.assertIn(f"Disallow: {p}", robots)
        # sitemap.xml は Worker が事案のページも含めて作る（worker/src/sitemap.js）。静的な複製は置かない
        self.assertFalse((DOCS / "sitemap.xml").exists())
        js = (DOCS.parent / "worker" / "src" / "sitemap.js").read_text(encoding="utf-8")
        self.assertIn('"/"', js)
        self.assertNotIn("/liff/", js)

    def test_count_only_no_money_total(self):
        self.assertIn('fetch("/open-count.json")', self.t)
        self.assertNotIn("合計", self.t)


if __name__ == "__main__":
    unittest.main()
