"""法務文書（利用規約・プライバシーポリシー・特商法表記）が、渡された文案のとおりに公開ページになっているか。
あわせて、申込前の確認画面（plan.html）やトップページとの食い違いがないかを確かめる。"""
import html
import json
import re
import tempfile
import unittest
from pathlib import Path

from tools import build_legal as b

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
VALUES = json.loads((ROOT / "tools" / "legal.json").read_text(encoding="utf-8"))
CONFIG = json.loads((ROOT / "config" / "public.json").read_text(encoding="utf-8"))


def visible(page: str) -> str:
    """HTML の見える文字だけ（タグを外して空白を詰める）。"""
    body = page.split("<body>", 1)[1]
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", body)))


def plain_lines(md: str) -> list[str]:
    """文案の各行から、Markdown の記号だけを外した文言。"""
    out = []
    for line in md.splitlines():
        s = line.strip()
        if not s or re.fullmatch(r"\|?[\s:|-]+\|?", s):
            continue
        s = re.sub(r"^(### |\d+\. |- )", "", s)
        s = re.sub(r"^\*\*(.+)\*\*$", r"\1", s)
        if s.startswith("|"):
            out.extend(b.cells(s))
        else:
            out.append(s)
    return out


class LegalPagesTest(unittest.TestCase):
    def test_committed_pages_are_generated_from_drafts(self):
        # docs/legal は tools/build_legal.py の出力そのもの（手で直さない）
        with tempfile.TemporaryDirectory() as d:
            for p in b.build(Path(d)):
                committed = (DOCS / "legal" / p.name).read_text(encoding="utf-8")
                self.assertEqual(committed, p.read_text(encoding="utf-8"), f"docs/legal/{p.name} を作り直してください")

    def test_every_sentence_of_the_drafts_is_published_unchanged(self):
        for name, _ in b.PAGES:
            md = b.fill((b.SRC / f"{name}.md").read_text(encoding="utf-8"), VALUES)
            text = visible(b.render(name, "x", VALUES))
            for line in plain_lines(md):
                self.assertIn(re.sub(r"\s+", " ", line), text, f"{name}: 文言が見つかりません：{line[:30]}")

    def test_values_come_from_legal_json_and_none_are_left(self):
        for name, _ in b.PAGES:
            t = (DOCS / "legal" / f"{name}.html").read_text(encoding="utf-8")
            self.assertNotIn("【", t)
            self.assertNotIn("当方", t)  # 旧版の呼び方が残っていない
            # 紹介プログラム規約の文案は事業者名と氏名を空けずに続けて書いている（文案のまま）
            self.assertRegex(t, re.escape(html.escape(VALUES["business_name"])) + " ?" + re.escape(html.escape(VALUES["owner_name"])))
        self.assertIn(VALUES["email"], (DOCS / "legal" / "tokushoho.html").read_text(encoding="utf-8"))
        self.assertEqual(VALUES["email"], CONFIG["contact_email"])
        with self.assertRaises(b.LegalError):
            b.fill("【unknown_key】", VALUES)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "legal.json"
            p.write_text(json.dumps({"email": "x@example.com"}), encoding="utf-8")
            with self.assertRaises(b.LegalError):
                b.load_values(p)

    def test_structure(self):
        terms = (DOCS / "legal" / "terms.html").read_text(encoding="utf-8")
        self.assertEqual(terms.count("<h2>"), 12)  # 第1条〜第12条
        self.assertIn("<h1>みまチェ｜見舞金チェッカー 利用規約</h1>", terms)
        privacy = (DOCS / "legal" / "privacy.html").read_text(encoding="utf-8")
        self.assertEqual(privacy.count("<table>"), 2)
        toku = (DOCS / "legal" / "tokushoho.html").read_text(encoding="utf-8")
        self.assertEqual(toku.count("<tr>"), 17)  # 見出し行＋16項目（サービス内容を追加 B の6で足した）


class ConsistencyTest(unittest.TestCase):
    """plan.html（申込前の最終確認）の文言が、規約・特商法表記と食い違っていないか。"""

    plan_src = (DOCS / "liff" / "plan.html").read_text(encoding="utf-8")
    terms = visible((DOCS / "legal" / "terms.html").read_text(encoding="utf-8"))
    toku = visible((DOCS / "legal" / "tokushoho.html").read_text(encoding="utf-8"))

    def test_price(self):
        self.assertIn("月額300円（税込）または年額3,000円（税込）", self.terms)
        self.assertIn("月額300円（税込）、または年額3,000円（税込）", self.toku)
        self.assertIn("年3,000円（税込）", self.plan_src)
        self.assertIn("月300円（税込）", self.plan_src)
        self.assertEqual(CONFIG["price"], {**CONFIG["price"], "monthly": 300, "annual": 3000})

    def test_trial_and_first_charge(self):
        self.assertIn("初めて申し込む方には14日間の無料期間があります", self.terms)
        self.assertIn("初めてお申し込みの方は、最初の14日間が無料です", self.plan_src)
        self.assertIn("初回は14日間の無料期間の終了時", self.toku)
        self.assertIn("無料期間が終わる${fmt(firstCharge)}に初回の料金がかかり", self.plan_src)

    def test_auto_renewal(self):
        self.assertIn("自動的に更新され", self.terms)
        self.assertIn("毎月自動で更新されます", self.plan_src)
        self.assertIn("毎年自動で更新されます", self.plan_src)

    def test_payment_method(self):
        self.assertIn("クレジットカード等（Stripe による決済）", self.toku)
        self.assertIn("クレジットカード等（Stripe による決済）", self.plan_src)

    def test_cancel_and_no_refund(self):
        self.assertIn("LINE のメニュー「解約」からいつでも", self.toku)
        self.assertIn("LINEのメニューの「解約」から、いつでもできます", self.plan_src)
        self.assertIn("日割り・月割りの返金はありません", self.terms)
        self.assertIn("日割り・月割りの返金はなく", self.plan_src)
        self.assertIn("お申込み後の返金はいたしません", self.toku)
        self.assertIn("お申し込み後の返金はありません", self.plan_src)
        self.assertIn("利用規約第9条3項", self.plan_src)
        self.assertNotIn("日割りの返金はなく", self.plan_src)  # 月割りを書き落とした旧文言

    def test_age(self):
        self.assertIn("「みまもりプラン」は18歳以上の方が申し込めます", self.terms)
        self.assertIn("18歳以上の方", self.toku)
        self.assertIn("18歳以上です", self.plan_src)

    def test_plan_page_links_to_all_three(self):
        for name in ("terms", "privacy", "tokushoho"):
            self.assertIn(f'SITE + "{name}.html"', self.plan_src)

    def test_top_page_footer_links(self):
        t = (DOCS / "index.html").read_text(encoding="utf-8")
        footer = t[t.rindex("<footer"):] if "<footer" in t else t
        for name in ("terms", "privacy", "tokushoho"):
            self.assertIn(f'href="legal/{name}.html"', footer)

    def test_no_absolute_promises_on_any_page(self):
        for p in DOCS.rglob("*.html"):
            t = visible(p.read_text(encoding="utf-8")) if "<body>" in p.read_text(encoding="utf-8") else p.read_text(encoding="utf-8")
            for w in ("必ずもらえ", "必ず受け取れ", "取りこぼしゼロ", "取りこぼしなし", "誰でももらえ", "誰でも受け取れ"):
                self.assertNotIn(w, t, f"{p.relative_to(ROOT)} に「{w}」")


if __name__ == "__main__":
    unittest.main()
