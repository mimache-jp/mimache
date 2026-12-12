import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipeline import common, importer

ROOT = Path(__file__).resolve().parent.parent
PAGE = ("不正アクセスによる個人情報漏えいに関するお詫び。漏えい件数は120,000件。お見舞金としてQUOカード500円分をお送りします。"
        "申請フォームから2027年1月31日までにお手続きください。")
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
            return importer.run(path, fetch=lambda url: PAGE)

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


    def run_page(self, items, page):
        path = self.root / "in.json"
        path.write_text(json.dumps({"incidents": items}, ensure_ascii=False), encoding="utf-8")
        with mock.patch("builtins.print"):
            return importer.run(path, fetch=lambda url: page)

    def test_only_facts_on_the_official_page_are_kept(self):
        # 追加 C：公式ページにない金額・期限・件数は外す。ページにあるものだけ採用
        page = ("不正アクセスに関するお詫び。漏えいの対象は12万3,456件です。お見舞金として現金３，０００円をお支払いします。"
                "マイページからお手続きください。受付は2027年1月31日までです。" * 2)
        item = {"service_id": "shop", "company": "サンプル通販株式会社", "official_url": "https://www.sample-shop.co.jp/a", "status": "action_required",
                "affected_count": 123456, "compensation": {"status": "あり", "amount_yen": 3000, "form": "現金3,000円"},
                "application_required": True, "deadline": "2027-01-31"}
        wrong = dict(item, official_url="https://www.sample-shop.co.jp/b", affected_count=999999, deadline="2027-02-28",
                     compensation={"status": "あり", "amount_yen": 5000, "form": "5,000円"})
        self.assertEqual(self.run_page([item, wrong], page), 0)
        recs = {i["url"]: i for i in common.load_json(common.STATE / "incidents.json", {}).values()}
        ok, ng = recs["https://www.sample-shop.co.jp/a"], recs["https://www.sample-shop.co.jp/b"]
        self.assertEqual((ok["record"]["amount_yen"], ok["record"]["deadline"], ok["record"]["affected_count"]), (3000, "2027-01-31", 123456))
        self.assertEqual(ok["dropped"], [])
        self.assertEqual((ng["record"]["amount_yen"], ng["record"]["deadline"], ng["record"]["affected_count"]), (None, None, None))
        self.assertEqual(sorted(ng["dropped"]), sorted(["金額", "期限", "件数"]))

    def test_no_official_page_is_unverified_and_not_shown(self):
        items = [{"status": "unverified", "company": "株式会社みつからない", "official_url": None, "compensation": {"status": "なし"}},
                 {"service_id": "shop", "company": "サンプル通販株式会社", "official_url": "https://www.sample-shop.co.jp/c", "status": "watch",
                  "compensation": {"status": "なし"}}]
        self.assertEqual(self.run_page(items, ""), 0)                 # 2件目はページを読めない
        self.assertEqual(self.sent, [])                                # どちらも利用者には出さない
        unv = common.load_json(common.STATE / "unverified.json", {})
        self.assertEqual(sorted(u["company"] for u in unv.values()), ["サンプル通販株式会社", "株式会社みつからない"])
        self.assertEqual(common.load_json(common.STATE / "incidents.json", {}), {})

    def test_watch_and_closed_and_alias(self):
        page = "不正アクセスによる個人情報の漏えいについてお詫び申し上げます。お詫びとして3,000ポイントを11月20日まで受け取れます。手続きはマイページから。"
        items = [{"service_id": None, "company": "サンプル通販", "aliases": ["サンプル通販"], "official_url": "https://www.sample-shop.co.jp/d",
                  "status": "closed", "compensation": {"status": "終了", "amount_yen": 3000, "form": "3,000ポイント"},
                  "application_required": True, "deadline": "2026-11-20"},
                 {"service_id": "shop", "company": "サンプル通販株式会社", "official_url": "https://www.sample-shop.co.jp/e", "status": "watch",
                  "compensation": {"status": "なし"}}]
        self.assertEqual(self.run_page(items, page), 0)
        kinds = [(a[1], k["kind"], k["record"]["compensation_status"]) for a, k in self.sent]
        self.assertEqual(kinds, [("shop", "flash", "終了"), ("shop", "flash", "なし")])   # 別名から会社を見つけ、終了は ended として残す
        self.assertTrue(all(k["silent"] for a, k in self.sent))

    def test_initial_data_file_is_well_formed(self):
        data = json.loads((ROOT / "data" / "import" / "incidents.json").read_text(encoding="utf-8"))
        services = json.loads((ROOT / "data" / "services.json").read_text(encoding="utf-8"))
        with mock.patch.object(common, "DATA", ROOT / "data"):
            for item in data["incidents"]:
                self.assertIn(item["status"], importer.ITEM_STATUSES)
                if item["status"] == "unverified":
                    continue
                sid, _, problems = importer.check(dict(item), services)
                self.assertEqual(problems, [], item["company"])


if __name__ == "__main__":
    unittest.main()
