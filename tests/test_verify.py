import unittest
from datetime import date

from pipeline import verify

SOURCE = """お客様各位
弊社サービスにおける不正アクセスについて
対象のお客様には、お詫びとして500円分のQUOカードをお送りします。
対象：2026年10月1日時点で会員登録されていたお客様
申請期限：2027年1月31日
申請はこちら https://www.example.co.jp/owabi/apply
"""
ALLOWED = ["example.co.jp"]
PUB = date(2026, 12, 9)


def rec(**over):
    r = {
        "service_id": "example",
        "has_compensation": True,
        "amount_yen": 500,
        "amount_text": "500円分のQUOカード",
        "deadline": "2027-01-31",
        "application_required": True,
        "application_url": "https://www.example.co.jp/owabi/apply",
        "official_url": "https://www.example.co.jp/news/1",
        "eligibility": "2026年10月1日時点で会員登録されていたお客様",
        "steps": ["申請ページで会員IDを入力"],
        "quotes": {
            "amount_text": "500円分のQUOカード",
            "deadline": "申請期限：2027年1月31日",
            "eligibility": "対象：2026年10月1日時点で会員登録されていたお客様",
        },
    }
    r.update(over)
    return r


class VerifyTest(unittest.TestCase):
    def test_send_when_all_agree(self):
        d = verify.decide(rec(), rec(), SOURCE, ALLOWED, PUB, attempt=0)
        self.assertEqual(d["action"], "send")

    def test_retry_then_safe_notice_on_amount_mismatch(self):
        b = rec(amount_yen=1000)
        self.assertEqual(verify.decide(rec(), b, SOURCE, ALLOWED, PUB, 0)["action"], "retry")
        self.assertEqual(verify.decide(rec(), b, SOURCE, ALLOWED, PUB, 1)["action"], "safe_notice")

    def test_arbiter_can_settle(self):
        b = rec(amount_yen=1000)
        d = verify.decide(rec(), b, SOURCE, ALLOWED, PUB, 1, arbiter=rec())
        self.assertEqual(d["action"], "send")
        self.assertEqual(d["record"]["amount_yen"], 500)

    def test_arbiter_wrong_does_not_send(self):
        b = rec(amount_yen=1000)
        d = verify.decide(rec(), b, SOURCE, ALLOWED, PUB, 1, arbiter=rec(amount_yen=1000))
        self.assertEqual(d["action"], "safe_notice")

    def test_drop_unofficial_domain(self):
        bad = rec(official_url="https://example-owabi.com/news")
        d = verify.decide(bad, bad, SOURCE, ALLOWED, PUB, 0)
        self.assertEqual(d["action"], "drop")

    def test_fake_application_url_is_caught(self):
        r = rec(application_url="https://example.co.jp.evil.com/apply")
        self.assertIn("application_url_domain", verify.check_record(r, SOURCE, ALLOWED, PUB))

    def test_quote_not_in_source(self):
        r = rec(quotes={**rec()["quotes"], "eligibility": "全てのお客様"})
        self.assertIn("quote_missing:eligibility", verify.check_record(r, SOURCE, ALLOWED, PUB))

    def test_amount_must_appear_in_source(self):
        r = rec(amount_yen=700)
        self.assertIn("amount_not_in_source", verify.check_record(r, SOURCE, ALLOWED, PUB))

    def test_deadline_range(self):
        self.assertFalse(verify.deadline_ok({"deadline": "2030-01-01"}, PUB))
        self.assertFalse(verify.deadline_ok({"deadline": "2026-13-01"}, PUB))
        self.assertTrue(verify.deadline_ok({"deadline": None}, PUB))

    def test_banned_words(self):
        r = rec(steps=["必ずもらえます"])
        self.assertIn("banned_words", verify.check_record(r, SOURCE, ALLOWED, PUB))

    def test_http_not_allowed(self):
        self.assertFalse(verify.domain_ok("http://www.example.co.jp/x", ALLOWED))

    def test_fullwidth_normalized(self):
        src = "５００円分のＱＵＯカード 申請期限：２０２７年１月３１日 対象：2026年10月1日時点で会員登録されていたお客様"
        self.assertEqual(verify.check_record(rec(), src, ALLOWED, PUB), [])


if __name__ == "__main__":
    unittest.main()
