import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipeline import common, importer

ROOT = Path(__file__).resolve().parent.parent
SERVICES = {"shop": {"name": "サンプル通販", "domains": ["sample-shop.co.jp"], "keywords": ["サンプル通販"]}}


class ImporterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "data").mkdir()
        (root / "data" / "services.json").write_text(json.dumps(SERVICES, ensure_ascii=False), encoding="utf-8")
        self.sent = []
        self.p = [mock.patch.object(common, "DATA", root / "data"), mock.patch.object(common, "STATE", root / "state"),
                  mock.patch.object(importer, "STATE", root / "state"),
                  mock.patch("pipeline.outbound.deliver", side_effect=lambda *a, **k: self.sent.append((a, k)))]
        for x in self.p:
            x.start()
        self.root = root

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.tmp.cleanup()

    def run_file(self, items):
        path = self.root / "in.json"
        path.write_text(json.dumps({"incidents": items}, ensure_ascii=False), encoding="utf-8")
        with mock.patch("builtins.print"):
            return importer.run(path, fetch=lambda url: "公式発表の本文")

    def test_example_file_imports_without_sending(self):
        example = json.loads((ROOT / "data" / "import" / "incidents.example.json").read_text(encoding="utf-8"))
        self.assertEqual(self.run_file(example["incidents"]), 0)
        args, kw = self.sent[0]
        self.assertTrue(kw["silent"])                       # だれにも送らない
        self.assertEqual(kw["kind"], "alert")
        inc = list(common.load_json(common.STATE / "incidents.json", {}).values())[0]
        self.assertEqual(inc["status"], "tracking")         # 次の巡回から追跡
        self.assertTrue(inc["source_hash"])
        self.assertEqual(inc["record"]["deadline"], "2027-01-31")
        autos = common.load_json(common.STATE / "services_auto.json", {})
        self.assertEqual(list(autos.values())[0]["added_by"], "import")

    def test_rejects_unofficial_urls_and_bad_values(self):
        bad = [{"service_id": "shop", "official_url": "https://evil.example/x", "compensation": {"status": "あり"}},
               {"service_id": "shop", "official_url": "https://www.sample-shop.co.jp/a", "compensation": {"status": "たぶん"}},
               {"service_id": "shop", "official_url": "https://www.sample-shop.co.jp/a", "compensation": {"status": "あり"},
                "application_url": "https://phish.example/apply"},
               {"service_id": "nope", "official_url": "https://www.sample-shop.co.jp/a", "compensation": {"status": "あり"}}]
        self.assertEqual(self.run_file(bad), 1)
        self.assertEqual(self.sent, [])
        self.assertEqual(common.load_json(common.STATE / "incidents.json", {}), {})

    def test_considering_is_imported_as_flash_text(self):
        ok = [{"service_id": "shop", "company": "サンプル通販株式会社", "official_url": "https://www.sample-shop.co.jp/a",
               "compensation": {"status": "検討中", "amount_yen": None, "form": None}, "affected_count": 300}]
        self.assertEqual(self.run_file(ok), 0)
        args, kw = self.sent[0]
        self.assertEqual(kw["kind"], "flash")
        self.assertIn("【漏えいの公式発表】サンプル通販株式会社が", args[2])


if __name__ == "__main__":
    unittest.main()
