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
                         ["price", "official", "services", "flash", "timing", "reminder", "followup", "guide", "age"])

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


if __name__ == "__main__":
    unittest.main()
