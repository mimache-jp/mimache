"""LIFF ページの静的な確認。"""
import unittest
from pathlib import Path

LIFF = Path(__file__).resolve().parent.parent / "docs" / "liff"


class LiffTest(unittest.TestCase):
    def test_preview_mode_skips_liff_and_sending(self):
        for name in ("index.html", "plan.html"):
            t = (LIFF / name).read_text(encoding="utf-8")
            self.assertIn('get("preview") === "1"', t)
            self.assertIn('id="preview"', t)
            # プレビューでは liff.init より前に分岐する
            self.assertLess(t.index("if (PREVIEW)"), t.index("liff.init("))

    def test_form_preview_never_posts(self):
        t = (LIFF / "index.html").read_text(encoding="utf-8")
        self.assertIn("const post = (path, body) => PREVIEW", t)

    def test_plan_page_keeps_required_disclosures(self):
        # 特商法12条の6：申込前の最終確認に必ず残す表示
        t = (LIFF / "plan.html").read_text(encoding="utf-8")
        for words in ["みまもりプラン", "税込", "14日間が無料", "初回の料金", "クレジットカード", "自動で更新",
                      "解約", "返金はなく", "返金はありません", "18歳以上", "利用規約", "プライバシーポリシー", "特定商取引法に基づく表記"]:
            self.assertIn(words, t)

    def test_no_password_or_account_questions(self):
        t = (LIFF / "index.html").read_text(encoding="utf-8")
        self.assertIn("パスワードは一切お聞きしません", t)

    def test_account_page_opens_portal_only_after_line_login(self):
        t = (LIFF / "account.html").read_text(encoding="utf-8")
        self.assertIn("liff.getIDToken()", t)
        self.assertIn('fetch("/api/portal"', t)
        self.assertNotIn("billing.stripe.com", t)  # ログイン画面のURLは使わない
        self.assertIn("パスワード", t)
        self.assertLess(t.index("if (PREVIEW)"), t.index("liff.init("))


if __name__ == "__main__":
    unittest.main()
