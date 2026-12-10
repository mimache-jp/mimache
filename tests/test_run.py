import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipeline import common, run
from tests.test_verify import SOURCE, rec

SERVICES = {"example": {"name": "サービスA", "category": "その他", "keywords": ["サービスA"],
                        "domains": ["example.co.jp"], "rss": [], "news_pages": []}}
URL = "https://www.example.co.jp/news/1"


class RunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "data").mkdir()
        (root / "data" / "services.json").write_text(json.dumps(SERVICES, ensure_ascii=False), encoding="utf-8")
        self.patches = [
            mock.patch.object(common, "DATA", root / "data"),
            mock.patch.object(common, "STATE", root / "state"),
            mock.patch.object(common, "DOCS", root / "docs"),
            mock.patch.object(run, "DATA", root / "data"),
            mock.patch.object(run, "STATE", root / "state"),
            mock.patch("pipeline.archive.DOCS", root / "docs"),
            mock.patch("pipeline.run.collect", return_value=[{"service_id": "example", "url": URL, "title": "お詫び"}]),
            mock.patch("pipeline.run.http_get", return_value="<p>" + SOURCE.replace("\n", "</p><p>") + "</p>"),
        ]
        for p in self.patches:
            p.start()
        self.root = root
        self.sent = []
        self.patches.append(mock.patch("pipeline.outbound.deliver", side_effect=lambda *a, **k: self.sent.append((a, k))))
        self.patches.append(mock.patch("pipeline.outbound.post_x"))
        self.patches[-2].start(); self.patches[-1].start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def state(self):
        return json.loads((self.root / "state" / "incidents.json").read_text(encoding="utf-8"))

    def test_agree_sends_guide(self):
        with mock.patch("pipeline.extract.read_twice", return_value=(rec(), rec())):
            run.main()
        inc = list(self.state().values())[0]
        self.assertEqual(inc["status"], "sent")
        args, kw = self.sent[0]
        self.assertIn("期限まであと", args[2])          # 無料の速報
        self.assertIn("受け取りガイド", args[3])        # 有料のガイド
        self.assertNotIn("必ず", args[3])
        self.assertTrue((self.root / "docs" / "incidents" / f"{inc['id']}.html").exists())

    def test_disagree_retries_then_arbiter(self):
        with mock.patch("pipeline.extract.read_twice", return_value=(rec(), rec(amount_yen=1000))):
            run.main()
        inc = list(self.state().values())[0]
        self.assertEqual(inc["status"], "retry")
        self.assertEqual(self.sent, [])
        # 1時間後の再判定（時刻を進めたことにする）
        st = self.state()
        for v in st.values():
            v["retry_after"] = "2000-01-01T00:00:00+09:00"
        (self.root / "state" / "incidents.json").write_text(json.dumps(st), encoding="utf-8")
        with mock.patch("pipeline.run.collect", return_value=[]), \
             mock.patch("pipeline.extract.read_twice", return_value=(rec(), rec(amount_yen=1000))), \
             mock.patch("pipeline.extract.arbitrate", return_value=rec(amount_yen=1000)):
            run.main()
        inc = list(self.state().values())[0]
        self.assertEqual(inc["status"], "safe")
        args, kw = self.sent[0]
        self.assertEqual(kw["kind"], "safe")
        self.assertNotIn("500", args[2])  # 金額は載せない

    def test_leak_without_compensation_is_sent(self):
        r = rec(has_compensation=False, amount_yen=None, amount_text=None, deadline=None,
                application_url=None, eligibility=None, application_required=None, steps=[], quotes={})
        with mock.patch("pipeline.extract.read_twice", return_value=(r, dict(r))):
            run.main()
        inc = list(self.state().values())[0]
        self.assertEqual(inc["status"], "leak_sent")
        args, kw = self.sent[0]
        self.assertEqual(kw["kind"], "leak")
        self.assertIn("漏えい", args[2])
        self.assertIn("見舞金の発表はありません", args[2])
        self.assertIn("集団訴訟", args[3])   # 有料版は続報の案内つき

    def test_free_reminder_once_three_days_before(self):
        from datetime import timedelta
        deadline = (common.now().date() + timedelta(days=3)).isoformat()
        inc = {"id": "x", "service_id": "example", "record": rec(deadline=deadline)}
        run.remind(inc, SERVICES)
        run.remind(inc, SERVICES)
        kinds = [kw["kind"] for _, kw in self.sent]
        self.assertEqual(kinds, ["reminder_free"])
        self.assertIn("あと3日", self.sent[0][0][2])

    def test_no_free_reminder_when_no_application_needed(self):
        from datetime import timedelta
        deadline = (common.now().date() + timedelta(days=3)).isoformat()
        inc = {"id": "y", "service_id": "example", "record": rec(deadline=deadline, application_required=False)}
        run.remind(inc, SERVICES)
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
