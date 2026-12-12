import io
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from unittest import mock

from pipeline import templates, verify
from scripts import shutdown as sd

JST = sd.JST


def ts(y, m, d, h=12):
    return int(datetime(y, m, d, h, tzinfo=JST).timestamp())


def sub(i, status, interval, start, end, customer=None, cancel=False):
    return {"id": f"sub_{i}", "status": status, "customer": customer or f"cus_abcd{i:04d}", "cancel_at_period_end": cancel,
            "items": {"data": [{"current_period_start": start, "current_period_end": end,
                                "price": {"recurring": {"interval": interval}}}]}}


class FakeStripe:
    def __init__(self, subs, links=(), charges=None, refunds=None):
        self.subs, self.links = subs, list(links)
        self.charges = charges or {}
        self.refunds = refunds or {}
        self.calls = []

    def __call__(self, method, path, params=None):
        self.calls.append((method, path, params or {}))
        if method == "GET" and path == "/subscriptions":
            return {"data": self.subs, "has_more": False}
        if method == "GET" and path == "/payment_links":
            return {"data": self.links, "has_more": False}
        if method == "GET" and path == "/charges":
            return {"data": self.charges.get(params["customer"], []), "has_more": False}
        if method == "GET" and path == "/refunds":
            return {"data": self.refunds.get(params["charge"], [])}
        if method == "POST" and path == "/refunds":
            self.refunds.setdefault(params["charge"], []).append({"metadata": params["metadata"]})
        return {}

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


class RefundMathTest(unittest.TestCase):
    def test_annual_remaining_months(self):
        self.assertEqual(sd.unused_months(date(2027, 3, 15), date(2027, 9, 10)), 6)
        self.assertEqual(sd.annual_refund(date(2027, 3, 15), date(2027, 9, 10), 3000), 1500)
        self.assertEqual(sd.unused_months(date(2027, 3, 15), date(2027, 4, 1)), 0)   # 3月末までで使い切り
        self.assertEqual(sd.annual_refund(date(2027, 3, 15), date(2028, 3, 20), 3000), 3000)
        self.assertEqual(sd.annual_refund(date(2027, 3, 15), date(2027, 3, 10), 3000), 0)
        self.assertEqual(sd.annual_refund(date(2027, 3, 15), date(2027, 5, 2), 3000), 500)   # 4月・5月 → 2か月

    def test_monthly_daily_prorate(self):
        t = ts(2027, 1, 1, 0)
        self.assertEqual(sd.monthly_refund(t + 10 * 86400, t, t + 30 * 86400, 300), 200)
        self.assertEqual(sd.monthly_refund(t + 30 * 86400, t, t + 30 * 86400, 300), 0)
        self.assertEqual(sd.monthly_refund(t, t, t + 30 * 86400, 300), 300)

    def test_refund_plan_trial_is_free_and_canceled_skipped(self):
        now = ts(2027, 3, 15)
        subs = [sub(1, "active", "year", ts(2026, 9, 10), ts(2027, 9, 10)),
                sub(2, "trialing", "month", ts(2027, 3, 10), ts(2027, 3, 24)),
                sub(3, "canceled", "year", ts(2026, 9, 10), ts(2027, 9, 10))]
        rows = sd.refund_plan(subs, now)
        self.assertEqual([(r["sub"], r["amount"]) for r in rows], [("sub_1", 1500), ("sub_2", 0)])
        self.assertTrue(all(r["who"].startswith("…") and len(r["who"]) == 5 for r in rows))


class EndDateTest(unittest.TestCase):
    def test_end_is_last_paid_period_and_at_least_30_days(self):
        today = date(2027, 1, 10)
        subs = [sub(1, "active", "year", 0, ts(2027, 8, 5)), sub(2, "active", "month", 0, ts(2027, 1, 25)),
                sub(3, "trialing", "year", 0, ts(2028, 1, 1))]
        end, free_stop = sd.wind_down_dates(subs, today)
        self.assertEqual(end, date(2027, 8, 5))
        self.assertEqual(free_stop, date(2027, 2, 9))
        self.assertEqual(sd.wind_down_dates([], today), (date(2027, 2, 9), date(2027, 2, 9)))


class RunTest(unittest.TestCase):
    def setUp(self):
        self.subs = [sub(1, "active", "year", ts(2026, 9, 10), ts(2027, 9, 10)),
                     sub(2, "trialing", "month", ts(2027, 3, 10), ts(2027, 3, 24))]
        self.links = [{"id": "plink_1", "metadata": {"mimache": "monthly"}}, {"id": "plink_x", "metadata": {}}]

    def test_dry_run_changes_nothing(self):
        for mode in ("wind", "refund"):
            fake = FakeStripe(self.subs, self.links)
            with mock.patch.object(sd, "worker") as w, redirect_stdout(io.StringIO()):
                if mode == "wind":
                    sd.run_wind_down(fake, date(2027, 3, 15), execute=False)
                else:
                    sd.run_refund(fake, ts(2027, 3, 15), execute=False)
            self.assertEqual(fake.writes(), [])
            w.assert_not_called()

    def test_wind_down_execute(self):
        fake = FakeStripe(self.subs, self.links)
        with mock.patch.object(sd, "worker", return_value={}) as w, redirect_stdout(io.StringIO()):
            sd.run_wind_down(fake, date(2027, 3, 15), execute=True)
        writes = fake.writes()
        self.assertIn(("POST", "/payment_links/plink_1", {"active": False}), writes)
        self.assertNotIn("/payment_links/plink_x", [c[1] for c in writes])
        self.assertEqual(sum(1 for c in writes if c[2] == {"cancel_at_period_end": True}), 2)
        paths = [c.args[0] for c in w.call_args_list]
        self.assertEqual(paths, ["/api/shutdown", "/api/broadcast"])
        self.assertEqual(w.call_args_list[0].args[1]["end_date"], "2027-09-10")

    def test_refund_execute_refunds_once(self):
        charges = {"cus_abcd0001": [{"id": "ch_1", "status": "succeeded", "paid": True, "amount": 3000, "amount_refunded": 0}]}
        fake = FakeStripe(self.subs, self.links, charges=charges)
        with mock.patch.object(sd, "worker", return_value={}), redirect_stdout(io.StringIO()):
            sd.run_refund(fake, ts(2027, 3, 15), execute=True)
            sd.run_refund(fake, ts(2027, 3, 15), execute=True)   # もう一度実行しても二重に返金しない
        refunds = [c for c in fake.calls if c[:2] == ("POST", "/refunds")]
        self.assertEqual(len(refunds), 1)
        self.assertEqual(refunds[0][2]["amount"], 1500)
        self.assertEqual(sum(1 for c in fake.calls if c[0] == "DELETE"), 4)


class TemplateTest(unittest.TestCase):
    def test_notices_are_clean(self):
        texts = [templates.shutdown_notice("2027-09-10", "2027-04-14", "a@example.com"),
                 templates.shutdown_eve("2027-09-10", "a@example.com"),
                 templates.refund_done("a@example.com")]
        for t in texts:
            self.assertEqual(templates.lint(t), [], t)
            self.assertEqual(verify.banned_words_in(t), [], t)
            self.assertLess(len(t), 4900)
        self.assertIn("2027年9月10日", texts[0])
        self.assertIn("2027年4月14日", texts[0])


if __name__ == "__main__":
    unittest.main()
