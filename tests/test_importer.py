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


    def run_page(self, items, page, search=lambda item, domains: ("", [])):
        path = self.root / "in.json"
        path.write_text(json.dumps({"incidents": items}, ensure_ascii=False), encoding="utf-8")
        with mock.patch("builtins.print"):
            return importer.run(path, fetch=lambda url: page, search=search)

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


URL = "https://www.sample-shop.co.jp/news/1"


def search_answer(cites, listed=None, model_text="（モデルの文）お見舞金は10,000円です。"):
    """検索 API の答えの形：検索結果の一覧と、API が付けた引用（cited_text）。"""
    listed = listed if listed is not None else [c[0] for c in cites]
    return {"content": [
        {"type": "server_tool_use", "name": "web_search"},
        {"type": "web_search_tool_result", "content": [{"type": "web_search_result", "url": u, "title": "t"} for u in listed]},
        {"type": "text", "text": model_text, "citations": [
            {"type": "web_search_result_location", "url": u, "title": "t", "cited_text": t} for u, t in cites]},
    ]}


class SearchEvidenceTest(ImporterTest):
    ITEM = {"service_id": "shop", "company": "サンプル通販株式会社", "official_url": URL, "status": "open",
            "compensation": {"status": "あり", "amount_yen": 500, "form": "QUOカード"}, "deadline": "2027-01-31"}

    def run_search(self, answer, item=None):
        from pipeline import ai
        calls = []
        def call(*a, **k):
            calls.append(k.get("tools"))
            return answer
        with mock.patch.object(ai, "searches_left", return_value=5):
            self.run_page([dict(item or self.ITEM)], "", search=lambda it, d: importer.search_evidence(it, d, call=call))
        return calls

    def test_uses_only_api_quotes_from_the_official_page(self):
        calls = self.run_search(search_answer([(URL, PAGE)]))
        self.assertEqual(calls[0][0]["allowed_domains"], ["sample-shop.co.jp"])   # 公式ドメインだけを検索
        inc = next(iter(common.load_json(common.STATE / "incidents.json", {}).values()))
        self.assertEqual(inc["verified_by"], "検索結果")
        self.assertEqual(inc["evidence_quotes"][0]["url"], URL)
        self.assertEqual(inc["record"]["amount_yen"], 500)
        self.assertEqual(inc["record"]["deadline"], "2027-01-31")

    def test_model_text_and_other_domains_are_not_evidence(self):
        # 金額はモデルの文と公式でないサイトにしかない → 金額は外す。公式ページの引用に漏えいの語はある
        other = "https://news.example.com/a"
        self.run_search(search_answer([(URL, "不正アクセスによる個人情報漏えいに関するお詫び。調査を進めております。詳細は判明しだいお知らせします。"),
                                       (other, "お見舞金としてQUOカード500円分、2027年1月31日まで")]))
        inc = next(iter(common.load_json(common.STATE / "incidents.json", {}).values()))
        self.assertIsNone(inc["record"]["amount_yen"])
        self.assertIsNone(inc["record"]["deadline"])
        self.assertEqual([q["url"] for q in inc["evidence_quotes"]], [URL])

    def test_quote_not_in_search_results_list_is_rejected(self):
        # 検索結果の一覧に無い URL の引用は使わない → 確かめられない
        self.run_search(search_answer([(URL, PAGE)], listed=["https://www.sample-shop.co.jp/other"]))
        self.assertEqual(common.load_json(common.STATE / "incidents.json", {}), {})
        self.assertEqual(self.sent, [])

    def test_no_search_when_monthly_limit_reached(self):
        from pipeline import ai
        called = []
        with mock.patch.object(ai, "searches_left", return_value=0):
            self.run_page([dict(self.ITEM)], "", search=lambda it, d: importer.search_evidence(it, d, call=lambda *a, **k: called.append(1)))
        self.assertEqual(called, [])
        self.assertEqual(common.load_json(common.STATE / "incidents.json", {}), {})

    def test_direct_read_is_recorded_as_direct(self):
        self.run_page([dict(self.ITEM)], PAGE)
        inc = next(iter(common.load_json(common.STATE / "incidents.json", {}).values()))
        self.assertEqual(inc["verified_by"], "直接")


class CitedTextTest(unittest.TestCase):
    def test_quote_in_results(self):
        from pipeline import verify
        text, parts = verify.cited_official_text(search_answer([(URL, "お見舞金 500円"), ("http://www.sample-shop.co.jp/x", "1,000円")]),
                                                 ["sample-shop.co.jp"])
        self.assertEqual(text, "お見舞金 500円")                       # http の引用は使わない
        self.assertTrue(verify.quote_in_results("お見舞金500円", parts))
        self.assertFalse(verify.quote_in_results("1,000円", parts))
