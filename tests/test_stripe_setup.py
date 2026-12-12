import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from scripts import stripe_setup as s


class FakeStripe:
    """Stripe API の偽物（メモリ上）。"""

    def __init__(self):
        self.objs = {"/products": [], "/prices": [], "/payment_links": [], "/billing_portal/configurations": [], "/webhook_endpoints": []}
        self.posts = []
        self.n = 0

    def __call__(self, method, path, params=None):
        params = params or {}
        if method == "GET":
            return {"data": list(self.objs[path])}
        if method == "DELETE":
            base = path.rsplit("/", 1)[0]
            self.objs[base] = [o for o in self.objs[base] if o["id"] != path.rsplit("/", 1)[1]]
            return {}
        self.posts.append((path, params))
        if path in self.objs:  # 作成
            self.n += 1
            o = {"id": f"id{self.n}", **params}
            if path == "/payment_links":
                o["url"] = f"https://buy.stripe.com/test_{self.n}"
            if path == "/billing_portal/configurations":
                o["login_page"] = {"enabled": True, "url": "https://billing.stripe.com/p/login/test_x"}
            if path == "/webhook_endpoints":
                o["secret"] = "whsec" + "_" + "s" * 24
            self.objs[path].append(o)
            return o
        base, oid = path.rsplit("/", 1)
        o = next(x for x in self.objs[base] if x["id"] == oid)
        o.update(params)
        return o


class StripeSetupTest(unittest.TestCase):
    def test_idempotent_and_complete(self):
        f = FakeStripe()
        r1 = s.setup(f, "test", "https://w.example", "https://w.example")
        self.assertEqual(set(r1["created"]), {"product", "price_monthly", "price_annual", "portal", "webhook"})
        self.assertTrue(r1["webhook_secret"].startswith("whsec_"))
        r2 = s.setup(f, "test", "https://w.example", "https://w.example")
        self.assertEqual(r2["created"], [])          # 2回目は何も作らない
        self.assertIsNone(r2["webhook_secret"])
        self.assertEqual(r1["price_monthly"], r2["price_monthly"])
        self.assertEqual(f.objs["/payment_links"], [])  # 支払いリンクは作らない
        prices = f.objs["/prices"]
        self.assertEqual(sorted(p["unit_amount"] for p in prices), [300, 3000])
        self.assertTrue(all(p["tax_behavior"] == "inclusive" and p["currency"] == "jpy" for p in prices))
        monthly = next(p for p in prices if p["metadata"]["mimache"] == "monthly")
        self.assertEqual(r1["price_monthly"], monthly["id"])
        portal = f.objs["/billing_portal/configurations"][0]
        self.assertFalse(portal["features"]["subscription_cancel"]["cancellation_reason"]["enabled"])  # 理由は LINE で聞く
        self.assertEqual(portal["features"]["subscription_cancel"]["mode"], "at_period_end")
        upd = portal["features"]["subscription_update"]
        self.assertTrue(upd["enabled"])
        self.assertEqual(upd["products"][0]["prices"], [r1["price_monthly"], r1["price_annual"]])
        hook = f.objs["/webhook_endpoints"][0]
        self.assertEqual(hook["url"], "https://w.example/stripe/webhook")
        self.assertEqual(set(hook["enabled_events"]), set(s.EVENTS))
        self.assertIn("checkout.session.completed", s.EVENTS)

    def test_old_payment_links_are_deactivated(self):
        f = FakeStripe()
        f.objs["/payment_links"] = [{"id": "plink_m", "active": True, "metadata": {"mimache": "monthly"}},
                                    {"id": "plink_a", "active": True, "metadata": {"mimache": "annual"}},
                                    {"id": "plink_other", "active": True, "metadata": {}}]
        r = s.setup(f, "live", "https://w.example", "https://w.example")
        self.assertEqual(sorted(r["deactivated"]), ["plink_a", "plink_m"])
        self.assertIn(("/payment_links/plink_m", {"active": False}), f.posts)
        self.assertNotIn("/payment_links/plink_other", [p for p, _ in f.posts])

    def test_recreate_webhook(self):
        f = FakeStripe()
        s.setup(f, "test", "https://w.example", "https://w.example")
        r = s.setup(f, "test", "https://w.example", "https://w.example", recreate_webhook=True)
        self.assertEqual(r["created"], ["webhook"])
        self.assertEqual(len(f.objs["/webhook_endpoints"]), 1)

    def test_key_must_match_mode(self):
        self.assertEqual(s.pick_key("test", {"STRIPE_SECRET_KEY": "sk_test_abc"}), "sk_test_abc")
        self.assertEqual(s.pick_key("test", {"STRIPE_SECRET_KEY": "sk_live_x", "STRIPE_TEST_SECRET_KEY": "sk_test_y"}), "sk_test_y")
        with self.assertRaises(s.SetupError):
            s.pick_key("live", {"STRIPE_SECRET_KEY": "sk_test_abc"})
        with self.assertRaises(s.SetupError):
            s.pick_key("test", {"STRIPE_SECRET_KEY": "sk_live_abc"})

    def test_flatten_nested_params(self):
        self.assertEqual(s.flatten({"a": {"b": [{"c": 1}], "d": True}, "e": ["x"]}), [("a[b][0][c]", "1"), ("a[d]", "true"), ("e[0]", "x")])

    def test_main_writes_config_and_secret_file_but_never_prints_secret(self):
        f = FakeStripe()
        with tempfile.TemporaryDirectory() as d:
            conf = Path(d) / "public.json"
            conf.write_text((s.CONFIG_PATH).read_text(encoding="utf-8"), encoding="utf-8")
            out = io.StringIO()
            with mock.patch.object(s, "CONFIG_PATH", conf), mock.patch.object(s, "make_client", return_value=f), \
                 mock.patch.dict("os.environ", {"STRIPE_SECRET_KEY": "sk_test_abc"}), redirect_stdout(out):
                code = s.main(["--mode", "test", "--secret-out", str(Path(d) / "whsec")])
            self.assertEqual(code, 0)
            self.assertNotIn("whsec_", out.getvalue())
            self.assertTrue((Path(d) / "whsec").read_text().startswith("whsec_"))
            c = json.loads(conf.read_text(encoding="utf-8"))
            self.assertEqual(c["stripe"]["active"], "test")
            self.assertTrue(c["stripe"]["test"]["price_annual"].startswith("id"))
            self.assertNotIn("payment_link_annual", c["stripe"]["test"])
            self.assertTrue(c["stripe"]["test"]["portal_url"].startswith("https://billing.stripe.com/"))
            self.assertTrue(c["stripe"]["test"]["portal_configuration"].startswith("id"))


if __name__ == "__main__":
    unittest.main()
