import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from pipeline import ai, common

T = datetime(2026, 12, 12, 9, 0, tzinfo=common.JST)


def reply(tokens_in=1000, tokens_out=100, text="{}"):
    return {"stop_reason": "end_turn", "content": [{"type": "text", "text": text}],
            "usage": {"input_tokens": tokens_in, "output_tokens": tokens_out}}


class AiBudgetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = [mock.patch.object(common, "STATE", Path(self.tmp.name) / "state"),
                  mock.patch.object(ai, "limits", return_value={"month_usd": 0.001, "alert": 0.8, "searches": 2, "yen_per_usd": 150}),
                  mock.patch("pipeline.stops.transient_minutes", return_value=30),
                  mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "test"})]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.tmp.cleanup()

    def test_request_shape_has_cache_and_no_sampling_params(self):
        sent = []
        ai.call(ai.LARGE, "固定の指示", "本文", purpose="read",
                poster=lambda url, body, headers: sent.append((body, headers)) or reply())
        body, headers = sent[0]
        self.assertEqual(body["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertNotIn("temperature", body)
        self.assertEqual(body["thinking"], {"type": "between_tools"})
        self.assertEqual(headers["anthropic-version"], ai.VERSION)
        self.assertEqual(ai.build(ai.SMALL, "s", "u")["thinking"], {"type": "disabled"})

    def test_usage_is_recorded_with_cost(self):
        with mock.patch("pipeline.outbound.notify_operator"):
            ai.call(ai.LARGE, "s", "u", purpose="read", poster=lambda *a: reply(1000, 100))
        s = ai.month_summary()
        self.assertEqual(s["tokens"], 1100)
        self.assertAlmostEqual(s["usd"], (1000 * 2 + 100 * 10) / 1_000_000)
        self.assertEqual(ai.cost_usd(ai.SMALL, {"input_tokens": 1_000_000}, batch=True), 0.05)
        self.assertAlmostEqual(ai.cost_usd(ai.LARGE, {"cache_read_input_tokens": 1_000_000}), 0.10)

    def test_switches_at_the_limit(self):
        """D の5：8割で1回知らせ、上限に達したら AI を止めて「止まっています」にする（小さいモデルも呼ばない）。"""
        from pipeline import stops
        with mock.patch("pipeline.outbound.notify_operator") as notify:
            ai.call(ai.SMALL, "s", "u", purpose="classify", poster=lambda *a: reply(8000, 100))      # 0.00085 ドル
            self.assertIn("80%", notify.call_args.args[0])
            self.assertEqual(stops.active(), [])
            ai.call(ai.SMALL, "s", "u", purpose="classify", poster=lambda *a: reply(2000, 100))
            self.assertEqual([s["key"] for s in stops.active()], ["budget"])
            for model in (ai.LARGE, ai.SMALL):
                with self.assertRaises(ai.OverBudget):
                    ai.call(model, "s", "u", purpose="read", urgent=True, poster=lambda *a: self.fail("呼ばない"))
            self.assertEqual(notify.call_count, 1)                         # 同じ知らせは1回だけ（繰り返しは Worker）

    def test_credit_error_stops_now_and_transient_after_30_minutes(self):
        import io
        import urllib.error
        from pipeline import stops

        def fail(code, msg):
            def poster(*a):
                raise urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(json.dumps({"error": {"message": msg}}).encode()))
            return poster
        with self.assertRaises(RuntimeError):
            ai.call(ai.SMALL, "s", "u", purpose="x", poster=fail(400, "Your credit balance is too low"))
        self.assertEqual([s["key"] for s in stops.active()], ["api_credit"])
        ai.call(ai.SMALL, "s", "u", purpose="x", poster=lambda *a: reply(1, 1))           # 成功したら解除
        self.assertEqual(stops.active(), [])
        with self.assertRaises(RuntimeError):
            ai.call(ai.SMALL, "s", "u", purpose="x", poster=fail(529, "Overloaded"))
        self.assertEqual(stops.active(), [])                                            # すぐには知らせない
        later = common.now() + __import__("datetime").timedelta(minutes=31)
        self.assertEqual([s["key"] for s in stops.active(later)], ["transient"])

    def test_search_cap(self):
        self.assertEqual(ai.searches_left(), 2)
        with mock.patch("pipeline.outbound.notify_operator"):
            ai.record(ai.SMALL, {"input_tokens": 1, "server_tool_use": {"web_search_requests": 2}}, "search")
        self.assertEqual(ai.searches_left(), 0)

    def test_batch_results_are_half_price(self):
        line = json.dumps({"custom_id": "inc-1", "result": {"type": "succeeded", "message": {
            "model": ai.LARGE, "content": [{"type": "text", "text": "{}"}], "usage": {"input_tokens": 1_000_000, "output_tokens": 0}}}})

        def getter(url):
            if url.endswith("/results"):
                return line.encode()
            return json.dumps({"processing_status": "ended", "results_url": url + "/results"}).encode()
        out = ai.batch_results("b1", getter)
        self.assertIn("inc-1", out)
        self.assertAlmostEqual(ai.used()["usd"], 1.0)
        pending = lambda url: json.dumps({"processing_status": "in_progress"}).encode()
        self.assertIsNone(ai.batch_results("b2", pending))


if __name__ == "__main__":
    unittest.main()


class SchemaLimitTest(unittest.TestCase):
    def test_structured_output_schemas_stay_under_the_union_limit(self):
        """API の制限：null を許す（type が配列・anyOf の）項目は1つのスキーマに16個まで。"""
        from pipeline import confirm, extract

        def unions(s):
            n = 0
            if isinstance(s, dict):
                if isinstance(s.get("type"), list) or "anyOf" in s:
                    n += 1
                for v in s.values():
                    n += unions(v)
            elif isinstance(s, list):
                for v in s:
                    n += unions(v)
            return n
        for schema in (extract.SCHEMA, extract.CHANGE_SCHEMA, confirm.CLASSIFY_SCHEMA):
            self.assertLessEqual(unions(schema), 16)
