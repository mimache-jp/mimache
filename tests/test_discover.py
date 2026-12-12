import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from pipeline import common, discover

ROOT = Path(__file__).resolve().parent.parent
T = datetime(2026, 12, 12, 9, 0, tzinfo=common.JST)

RSS = """<?xml version="1.0"?><rss><channel>
<item><title>通販サイトに不正アクセス、顧客情報が流出 - サンプル商事</title><link>https://news.example/a?utm_source=rss</link></item>
<item><title>サンプル商事の通販サイトに不正アクセス 顧客情報が流出か</title><link>https://other.example/b</link></item>
<item><title>「Chrome」に脆弱性 - 修正版を公開</title><link>https://news.example/c</link></item>
<item><title>個人情報保護セミナーを開催</title><link>https://news.example/d</link></item>
<item><title>市の委託先でランサム被害、住民情報流出の可能性 - 見本市</title><link>https://news.example/e</link></item>
</channel></rss>"""


class FakePolite:
    def __init__(self, res):
        self.res = res
        self.calls = []

    def fetch(self, url, cache=None):
        self.calls.append((url, dict(cache or {})))
        return self.res


class TitleTest(unittest.TestCase):
    def test_keeps_leak_titles_and_drops_unrelated(self):
        self.assertTrue(discover.is_lead_title("通販サイトに不正アクセス、顧客情報が流出 - サンプル商事"))
        self.assertTrue(discover.is_lead_title("委託先でランサムウェア被害 個人情報流出の可能性"))
        self.assertFalse(discover.is_lead_title("「Chrome」に脆弱性 - 修正版を公開"))
        self.assertFalse(discover.is_lead_title("個人情報保護セミナーを開催"))
        self.assertFalse(discover.is_lead_title("新製品の発売のお知らせ"))
        self.assertFalse(discover.is_lead_title("決算発表のお知らせ"))

    def test_company_hint(self):
        self.assertEqual(discover.company_hint("顧客情報が流出 - サンプル商事"), "サンプル商事")
        self.assertIsNone(discover.company_hint("サンプル商事、顧客情報が流出"))

    def test_url_normalization(self):
        self.assertEqual(discover.normalize_url("https://www.Example.co.jp/news/1/?utm_source=x&id=3#top"),
                         discover.normalize_url("http://example.co.jp/news/1?id=3"))


class DedupeTest(unittest.TestCase):
    def test_same_url_and_similar_titles_become_one_lead(self):
        state = {}
        a, new_a = discover.add_lead(state, "通販サイトに不正アクセス、顧客情報が流出 - サンプル商事", "https://news.example/a", "s1", T)
        b, new_b = discover.add_lead(state, "通販サイトに不正アクセス、顧客情報が流出 - サンプル商事", "https://news.example/a?utm_medium=x", "s1", T)
        c, new_c = discover.add_lead(state, "サンプル商事の通販サイトに不正アクセス 顧客情報が流出か", "https://other.example/b", "s2", T)
        d, new_d = discover.add_lead(state, "市の委託先でランサム被害、住民情報流出の可能性 - 見本市", "https://news.example/e", "s1", T)
        self.assertTrue(new_a and new_d)
        self.assertFalse(new_b or new_c)
        self.assertEqual(a, b)
        self.assertEqual(a, c)
        self.assertNotEqual(a, d)
        self.assertEqual(state["leads"][a]["sources"], ["s1", "s2"])
        self.assertEqual(len(state["leads"][a]["urls"]), 2)

    def test_similar_title_after_a_week_is_a_new_lead(self):
        state = {}
        a, _ = discover.add_lead(state, "通販サイトに不正アクセス、顧客情報が流出 - サンプル商事", "https://news.example/a", "s1", T)
        b, new = discover.add_lead(state, "通販サイトに不正アクセス、顧客情報が流出 - サンプル商事", "https://news.example/z", "s1", T + timedelta(days=8))
        self.assertTrue(new)
        self.assertNotEqual(a, b)


class DiscoverTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "data").mkdir()
        (root / "data" / "lead_sources.json").write_text(json.dumps({"sources": [
            {"id": "s1", "name": "ニュースA", "kind": "rss", "url": "https://news.example/feed", "enabled": True},
            {"id": "off", "name": "使わない", "kind": "rss", "url": "https://off.example/feed", "enabled": False, "note": "x"},
        ]}), encoding="utf-8")
        self.patches = [mock.patch.object(common, "DATA", root / "data"), mock.patch.object(common, "STATE", root / "state")]
        for p in self.patches:
            p.start()
        self.root = root

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_collects_leads_once_and_uses_conditional_get(self):
        polite = FakePolite({"status": 200, "text": RSS, "etag": '"v1"', "last_modified": None})
        with mock.patch("builtins.print"):
            ids = discover.discover(polite, T)
        self.assertEqual(len(ids), 2)                  # サンプル商事（2記事を1件に）と見本市
        self.assertEqual([u for u, _ in polite.calls], ["https://news.example/feed"])   # 使わない取得元は読まない
        state = json.loads((self.root / "state" / "leads.json").read_text(encoding="utf-8"))
        self.assertEqual(state["feeds"]["s1"]["etag"], '"v1"')
        for l in state["leads"].values():             # 本文は持たない（見出し・URL・日時だけ）
            self.assertLessEqual(set(l), {"title", "key", "urls", "norm_urls", "sources", "first_seen", "status", "company", "checks"})
        polite2 = FakePolite({"status": 304, "text": ""})
        with mock.patch("builtins.print"):
            self.assertEqual(discover.discover(polite2, T + timedelta(minutes=30)), [])
        self.assertEqual(polite2.calls[0][1]["etag"], '"v1"')   # 前回の ETag を付けて聞く
        metrics = json.loads((self.root / "state" / "metrics.json").read_text(encoding="utf-8"))
        self.assertEqual(metrics["months"]["2026-12"]["leads"], 2)


class SourcesDataTest(unittest.TestCase):
    def test_lead_sources(self):
        data = json.loads((ROOT / "data" / "lead_sources.json").read_text(encoding="utf-8"))
        for s in data["sources"]:
            self.assertTrue(s["url"].startswith("https://"))
            self.assertTrue(s.get("note"), s["id"])        # 使う理由・使わない理由を残す
        on = {s["id"] for s in data["sources"] if s["enabled"]}
        self.assertNotIn("google-news", on)                 # robots.txt で禁止
        self.assertNotIn("tdnet", on)


if __name__ == "__main__":
    unittest.main()


class Review202612Test(unittest.TestCase):
    """2026-12 の見直し：過去30日の手がかりから調整した絞り込み。漏えいの見出しは落とさない。"""

    LEAKS = ["「フコク生命お客さまマイページ」に不正アクセス、約52万人の顧客情報が漏えいした可能性",
             "IT人材・案件のマッチングサービス「アサインナビ」でプログラム不具合、個人情報が第三者に取得された可能性",
             "看護部の問い合わせフォームで個人情報が流出 - 広南病院",
             "ウェブサイトで顧客の個人情報が流出 - モンベル",
             "ビューカード会員サイト「VIEW’s NET」に不正アクセス、4,838件の個人情報が漏えい"]
    NOT_LEAKS = ["漏えい等対応", "リーフレット(漏えい等報告)", "STOP！名簿流出", "個人情報ハンドブック（会員名簿）",
                 "12/10・11開催「SamuraiDX 2026 冬」にHENNGEの石川祐樹氏が登壇 ～ DXを止めない不正アクセス対策とID管理を",
                 "ランサム攻撃受け体制強化、YCC情報システムが「AI SOC」導入",
                 "AI 攻撃基盤が消防・救急システムに不正アクセスし出動情報取得 ほか [Scan PREMIUM Monthly Executive Summary 2026年10月度]"]

    def test_rules(self):
        from pipeline import discover
        for t in self.LEAKS:
            self.assertTrue(discover.is_lead_title(t), t)
        for t in self.NOT_LEAKS:
            self.assertFalse(discover.is_lead_title(t), t)

    def test_core_name_drops_service_words(self):
        from pipeline.confirm import core_name
        self.assertEqual(core_name("ニューバランス公式オンラインストア"), "ニューバランス")
        self.assertEqual(core_name("ビューカード会員サイト"), "ビューカード")
        self.assertEqual(core_name("株式会社六花亭オンラインショップ"), "六花亭")
        self.assertEqual(core_name("ストア"), "ストア")                   # 残りが短すぎるときは外さない
        self.assertEqual(core_name("株式会社 物語コーポレーション"), "物語コーポレーション")
