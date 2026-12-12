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
                  mock.patch.object(ai, "limits", return_value={"day": 10_000, "month": 100_000, "alert": 0.8, "yen_per_usd": 150}),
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
        with mock.patch("pipeline.outbound.notify_operator") as notify:
            ai.call(ai.SMALL, "s", "u", purpose="classify", poster=lambda *a: reply(8000, 100))
            self.assertIn("80%", notify.call_args.args[0])                # 80%で運営者に知らせる
            ai.call(ai.SMALL, "s", "u", purpose="classify", poster=lambda *a: reply(2000, 100))
            self.assertIn("100%", notify.call_args.args[0])
            n = notify.call_count
            # 上限：上位モデルの読み取りは翌日に回す
            with self.assertRaises(ai.OverBudget):
                ai.call(ai.LARGE, "s", "u", purpose="read", poster=lambda *a: self.fail("呼ばない"))
            # 小さいモデルの判定と、新しい見舞金・申請開始の可能性がある件の読み取りは続ける
            ai.call(ai.SMALL, "s", "u", purpose="classify", poster=lambda *a: reply(10, 10))
            ai.call(ai.LARGE, "s", "u", purpose="read", urgent=True, poster=lambda *a: reply(10, 10))
            self.assertEqual(notify.call_count, n)                         # 同じ知らせは1回だけ

    def test_batch_results_are_half_price(self):
        line = json.dumps({"custom_id": "inc-1", "result": {"type": "succeeded", "message": {
            "model": ai.LARGE, "content": [{"type": "text", "text": "{}"}], "usage": {"input_tokens": 1_000_000, "output_tokens": 0}}}})

        def getter(url):
            if url.endswith("/results"):
                return line.encode()
            return json.dumps({"processing_status": "ended", "results_url": url + "/results"}).encode()
        out = ai.batch_results("b1", getter)
        self.assertIn("inc-1", out)
        self.assertAlmostEqual(ai.month_summary()["usd"], 1.0)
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
