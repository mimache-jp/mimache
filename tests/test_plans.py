"""無料版とみまもりプランの違い（config/plans.json）。表示する場所はすべてこのファイルを使い、
利用規約（tools/legal/terms.md）・config/public.json と食い違ったら落ちる。"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLANS = json.loads((ROOT / "config" / "plans.json").read_text(encoding="utf-8"))
CONFIG = json.loads((ROOT / "config" / "public.json").read_text(encoding="utf-8"))
TERMS = (ROOT / "tools" / "legal" / "terms.md").read_text(encoding="utf-8")
ROW = {r["key"]: r for r in PLANS["rows"]}


def article(n: int) -> str:
    """利用規約の第n条の本文。"""
    m = re.search(rf"### 第{n}条（[^）]*）\n(.*?)(?=\n### |\Z)", TERMS, re.S)
    assert m, f"利用規約に第{n}条がない"
    return m.group(1)


def item(n: int, k: int) -> str:
    m = re.search(rf"^{k}\. (.+)$", article(n), re.M)
    assert m, f"利用規約に第{n}条{k}項がない"
    return m.group(1)


class TermsMatchTest(unittest.TestCase):
    def test_free_service_limit_matches_terms_3_4(self):
        m = re.search(r"無料版で登録できるサービスは(\d+)件まで", item(3, 4))
        self.assertTrue(m, "第3条4項の書き方が変わった")
        n = int(m.group(1))
        self.assertEqual(ROW["services"]["free"], f"{n}件まで")
        self.assertEqual(CONFIG["free_service_limit"], n)

    def test_free_leak_notice_cap_matches_terms_3_3(self):
        m = re.search(r"無料版の漏えいのお知らせは、1か月につき(\d+)件まで", item(3, 3))
        self.assertTrue(m, "第3条3項の書き方が変わった")
        self.assertEqual(ROW["flash"]["free"], f"月{m.group(1)}件まで")

    def test_price_and_trial_match_terms_4_and_config(self):
        price = item(4, 1)
        mon, ann = CONFIG["price"]["monthly"], CONFIG["price"]["annual"]
        self.assertIn(f"月額{mon:,}円（税込）", price)
        self.assertIn(f"年額{ann:,}円（税込）", price)
        self.assertIn(f"{CONFIG['price']['trial_days']}日間の無料期間", item(4, 2))
        self.assertEqual(ROW["price"]["free"], "0円")
        self.assertEqual(ROW["price"]["paid"], f"月{mon:,}円 または 年{ann:,}円（税込）、初めての方は{CONFIG['price']['trial_days']}日間無料")

    def test_ages_match_terms(self):
        self.assertIn("「みまもりプラン」は18歳以上の方が申し込めます", TERMS)
        self.assertIn("16歳以上", TERMS)
        self.assertEqual((ROW["age"]["free"], ROW["age"]["paid"]), ("16歳以上", "18歳以上"))


class DataTest(unittest.TestCase):
    def test_rows_in_order(self):
        self.assertEqual([r["key"] for r in PLANS["rows"]],
                         ["price", "official", "services", "flash", "timing", "reminder", "followup", "guide", "lawsuit", "age"])

    def test_words_not_only_marks_and_no_banned_words(self):
        for r in PLANS["rows"]:
            for v in (r["label"], r["free"], r["paid"]):
                self.assertTrue(v and not re.fullmatch(r"[✓✔×✕○◯〇\-－ー\s]*", v), r)
        text = json.dumps(PLANS, ensure_ascii=False)
        for w in ("もらえる", "もらえ", "稼げる", "稼げ", "必ず", "誰でも", "取りこぼし"):
            self.assertNotIn(w, text)

    def test_short_enough_for_two_columns_on_a_phone(self):
        # 2列（各40%ほど）で折り返して読める長さ。長い料金の欄も4行ほどに収まる
        for r in PLANS["rows"]:
            self.assertLessEqual(len(r["label"]), 16, r)
            self.assertLessEqual(max(len(r["free"]), len(r["paid"])), 36, r)

    def test_display_order_points_and_price_display(self):
        """表の並び（大事な順）・主な違い・料金の見出しは、行と config/public.json と食い違わない。"""
        for k in PLANS["display_order"]:
            self.assertIn(k, ROW)
        self.assertEqual(len(PLANS["display_order"]), len(set(PLANS["display_order"])))
        for p in PLANS["points"]:
            self.assertIn(p["key"], ROW)
            self.assertNotEqual(ROW[p["key"]]["free"], ROW[p["key"]]["paid"], p)
            self.assertLessEqual(len(p["text"]), 20, p)
        pd, price = PLANS["price_display"], CONFIG["price"]
        self.assertEqual(pd["free"], ROW["price"]["free"])
        self.assertEqual(pd["paid"], f"月{price['monthly']:,}円")
        self.assertIn(f"年{price['annual']:,}円", pd["paid_sub"])
        self.assertIn("税込", pd["paid_sub"])
        self.assertEqual(pd["trial"], f"初めての方は{price['trial_days']}日間無料")

    def test_upsell_rows_exist(self):
        for keys in PLANS["upsell"].values():
            for k in keys:
                self.assertIn(k, ROW)


class PagesUseTheDataTest(unittest.TestCase):
    """料金表を出すページは /plans.json から作り、価格や件数を手で書いた表を持たない。"""

    def test_pages_render_from_plans_json(self):
        for name in ("index.html", "plan.html", "liff/plan.html", "liff/index.html"):
            t = (ROOT / "docs" / name).read_text(encoding="utf-8")
            self.assertIn('src="/assets/plans.js"', t, name)
            self.assertIn("data-plans", t, name)
            self.assertNotIn("無制限に登録できます", t, name)
        js = (ROOT / "docs" / "assets" / "plans.js").read_text(encoding="utf-8")
        self.assertIn('fetch("/plans.json")', js)
        self.assertIn("textContent", js)
        self.assertNotIn("innerHTML", js)

    def test_old_hand_written_tables_are_gone(self):
        top = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn('<table class="price">', top)
        liff = (ROOT / "docs" / "liff" / "plan.html").read_text(encoding="utf-8")
        self.assertNotIn('class="cmp"', liff)

    def test_worker_uses_the_same_file(self):
        src = (ROOT / "worker" / "src" / "plans.js").read_text(encoding="utf-8")
        self.assertIn('"../../config/plans.json"', src)
        for name in ("webhook.js", "upsell.js", "register.js"):
            self.assertIn('from "./plans.js"', (ROOT / "worker" / "src" / name).read_text(encoding="utf-8"), name)


    def test_messages_match_the_table_and_terms(self):
        """無料の人にも公表額を届け、有料との差は「すぐ届く・リマインド・受け取り手順の案内」。表と規約第3条と食い違わない。"""
        from datetime import date
        from pipeline import templates
        rec = {"official_url": "https://www.example.co.jp/n/1", "has_compensation": True, "amount_yen": 3000, "amount_text": "3,000円分の電子マネー",
               "application_required": True, "deadline": "2027-01-31", "steps": ["会員ページで申請する"], "application_url": "https://www.example.co.jp/apply"}
        free = templates.follow_up("見本", "見本", rec, "compensation", date(2026, 12, 13), paid=False)
        paid = templates.follow_up("見本", "見本", rec, "compensation", date(2026, 12, 13), paid=True)
        for t in (free, paid):
            self.assertIn("公表額（1人あたり・会社の発表）：3,000円分の電子マネー", t)
            self.assertEqual(t.count("【"), 1, t)                           # 見出しは1つ
            self.assertEqual(templates.lint(t), [])
        self.assertIn("公表額つき", ROW["followup"]["free"])
        self.assertEqual(ROW["guide"]["free"], "なし")
        for w in ("手続き（会社の案内の要約）", "申請ページ"):                    # 受け取り手順の案内は有料だけ
            self.assertNotIn(w, free)
            self.assertIn(w, paid)
        self.assertIn("みまもりプラン", free)
        terms = (ROOT / "tools" / "legal" / "terms.md").read_text(encoding="utf-8")
        art3 = terms.split("### 第3条")[1].split("### 第4条")[0]
        self.assertNotIn("金額", art3)                                       # 規約は無料版の金額の表示を制限していない
        self.assertNotIn("見舞金", art3)

if __name__ == "__main__":
    unittest.main()
