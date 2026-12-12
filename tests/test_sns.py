"""SNS 投稿の素材：決まったひな形だけ・禁止語なし・「各社が公表している額」と「各社の案内で確認できます」。"""
import unittest

from pipeline import sns, templates

OPEN = [
    {"id": "a-1", "name": "サンプル通販", "official_url": "https://www.sample-shop.co.jp/news/1", "deadline": "2027-01-31",
     "amount_yen": 500, "amount_text": "QUOカード500円分", "published": "2026-12-01"},
    {"id": "b-1", "name": "サンプル証券", "official_url": "https://sample-sec.co.jp/info", "deadline": None,
     "amount_yen": None, "amount_text": None, "published": "2026-12-05"},
]


class SnsTest(unittest.TestCase):
    def test_weekly_texts_follow_the_rules(self):
        title, texts = sns.weekly_texts(OPEN, "2026-12-14")
        self.assertEqual(sns.check_texts(texts), [])
        self.assertIn("受付中 2件", title)
        self.assertIn("各社が公表している額 500円相当・期限 1月31日", texts["instagram"])
        self.assertIn("出典：https://www.sample-shop.co.jp/news/1", texts["instagram"])
        self.assertLessEqual(sns.x_weight(texts["x"]), 280)
        self.assertNotIn("合計", "".join(texts.values()))          # 金額の合計は出さない

    def test_new_texts_follow_the_rules(self):
        for r in OPEN:
            _, texts = sns.new_texts(r)
            self.assertEqual(sns.check_texts(texts), [], texts)
            self.assertIn(r["official_url"], texts["x"])
            self.assertLessEqual(sns.x_weight(texts["x"]), 280)

    def test_banned_word_blocks_material(self):
        _, texts = sns.new_texts(OPEN[0])
        texts["x"] += "必ずもらえる"
        self.assertTrue(sns.check_texts(texts))

    def test_first_run_only_records_existing(self):
        src = {"today": "2026-12-14", "week_done": True, "open": OPEN, "new_ids": ["a-1", "b-1"], "first_run": True}
        self.assertEqual([i["kind"] for i in sns.build(src, "auto")], ["seen"])
        src["first_run"] = False
        self.assertEqual([i["kind"] for i in sns.build(src, "auto")], ["new", "new"])
        self.assertEqual([i["kind"] for i in sns.build({**src, "new_ids": []}, "weekly")], ["weekly"])

    def test_image_size_when_pillow_available(self):
        try:
            import PIL  # noqa: F401
            png = sns.render_image("t", "今週の見舞金・補償の公式発表", OPEN, "2026-12-14")
        except (ImportError, RuntimeError):
            self.skipTest("Pillow か日本語フォントがない")
        from PIL import Image
        import io
        self.assertEqual(Image.open(io.BytesIO(png)).size, (1080, 1350))


if __name__ == "__main__":
    unittest.main()
