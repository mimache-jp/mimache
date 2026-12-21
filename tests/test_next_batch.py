"""next-batch.md（追加 A・D）のうち、ほかのテストに入らないもの。"""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from pipeline import common, confirm, outbound, stops, templates, verify

T = datetime(2026, 12, 12, 9, 0, tzinfo=common.JST)
ROOT = Path(__file__).resolve().parent.parent


class Pages:
    def __init__(self, pages):
        self.pages = pages

    def fetch(self, url, cache=None):
        if url not in self.pages:
            raise RuntimeError("HTTP 404")
        return {"status": 200, "text": self.pages[url], "pdf": False}


class LawsuitTest(unittest.TestCase):
    """A の10：弁護団・法律事務所（または裁判所）の公式ページで確認できる事実だけ。参加を勧めない。"""

    def test_lawsuit_is_confirmed_only_on_the_law_firm_page(self):
        services = {"shop": {"name": "サンプル通販", "domains": ["sample-shop.co.jp"], "keywords": ["サンプル通販"]}}
        lead = {"company": "サンプル通販", "urls": ["https://www.security-next.com/law"]}
        pages = Pages({"https://www.security-next.com/law": '<a href="https://www.mihon-law.jp/case">弁護団</a>',
                       "https://www.mihon-law.jp/case": "<p>サンプル通販の個人情報漏えいについて、見本弁護団は原告を募集しています。</p>"})
        hit = confirm.check_lawsuit(pages, lead, services)
        self.assertEqual(hit["service_id"], "shop")
        self.assertEqual(hit["group"], "見本弁護団")
        msg = templates.lawsuit("サンプル通販", hit["group"], hit["url"])
        self.assertIn("見本弁護団が原告の募集を公表しています（公式ページ）", msg)
        for w in ("参加", "おすすめ", "すべき", "もらえ"):
            self.assertNotIn(w, msg)
        self.assertIsNone(confirm.check_lawsuit(pages, {**lead, "company": "登録のない会社"}, services))
        self.assertTrue(confirm.is_lawsuit("サンプル通販の漏えいで集団訴訟、原告を募集"))

    def test_terms_table_only_with_quotes_found_on_the_page(self):
        page = ("サンプル通販集団訴訟ですが、資産年収等の漏洩のある方は11万円、それ以外の方は1万1000円請求いたします。"
                "訴訟参加費用は、11万請求の方は2500円、1万1000円請求の方は、1200円とさせていただきました。"
                "成功報酬ですが、回収した金額の16%(税別)とさせていただきました。")
        rows = [{"label": "請求額", "value": "資産年収等の漏洩のある方：11万円／それ以外：1万1000円",
                 "quote": "資産年収等の漏洩のある方は11万円、それ以外の方は1万1000円請求いたします。"},
                {"label": "参加費用", "value": "2500円または1200円",
                 "quote": "訴訟参加費用は、11万請求の方は2500円、1万1000円請求の方は、1200円とさせていただきました。"},
                {"label": "成功報酬", "value": "回収額の20%",                                     # 引用にない数字
                 "quote": "成功報酬ですが、回収した金額の16%(税別)とさせていただきました。"},
                {"label": "着手金", "value": "無料", "quote": "着手金は無料です。"}]          # 引用がページにない

        def call(model, system, user, purpose, **kw):
            self.assertEqual(purpose, "lawsuit_terms")
            return {"content": [{"type": "text", "text": json.dumps({"rows": rows}, ensure_ascii=False)}]}
        terms = confirm.lawsuit_terms(page, "サンプル通販", call)
        self.assertEqual([r["label"] for r in terms], ["請求額", "参加費用"])
        msg = templates.lawsuit("サンプル通販", "見本弁護団", "https://www.mihon-law.jp/case", terms)
        self.assertIn("・請求額：資産年収等の漏洩のある方：11万円／それ以外：1万1000円", msg)
        self.assertIn("受け取れる額ではありません", msg)
        self.assertIn("参加をおすすめするものではありません", msg)
        self.assertTrue(msg.endswith("公式ページ：https://www.mihon-law.jp/case"))
        self.assertEqual(templates.lint("", msg), [])
        for w in ("すべき", "もらえ", "必ず"):
            self.assertNotIn(w, msg)

    def test_news_page_alone_is_not_enough(self):
        services = {"shop": {"name": "サンプル通販", "domains": ["sample-shop.co.jp"], "keywords": ["サンプル通販"]}}
        pages = Pages({"https://www.security-next.com/law": "<p>サンプル通販に集団訴訟</p>"})
        self.assertIsNone(confirm.check_lawsuit(pages, {"company": "サンプル通販", "urls": ["https://www.security-next.com/law"]}, services))


class OperatorTest(unittest.TestCase):
    def test_operator_from_copyright(self):
        self.assertEqual(confirm.operator_of("トップ\n© 2026 Mihon Shoji Co., Ltd. All rights reserved."), "Mihon Shoji Co., Ltd")
        self.assertEqual(confirm.operator_of("Copyright(C) 株式会社見本商事"), "株式会社見本商事")
        self.assertEqual(confirm.operator_of("なにもない"), "")


class OperatorNoticeTest(unittest.TestCase):
    def test_operator_notice_is_sent_even_in_dry_run(self):
        """D の6：試運転中も運営者への通知だけは届ける（利用者への配信は止めたまま）。"""
        with mock.patch.dict("os.environ", {"DRY_RUN": "1", "DELIVER_TOKEN": "t"}), \
             mock.patch("pipeline.outbound.worker_url", return_value="https://w.example"), \
             mock.patch("pipeline.outbound.http_post_json") as post:
            outbound.notify_operator("テスト")
            self.assertEqual(post.call_args.args[0], "https://w.example/api/notify-operator")
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(common, "STATE", Path(tmp)):
                self.assertEqual(outbound.deliver("i", "s", "f", "p", kind="flash"), {"dry_run": True})
            self.assertEqual(post.call_count, 1)


class StopsTest(unittest.TestCase):
    def test_report_sends_active_stops_to_worker(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(common, "STATE", Path(tmp)), \
             mock.patch.dict("os.environ", {"DELIVER_TOKEN": "t"}), \
             mock.patch("pipeline.stops.worker_url", return_value="https://w.example"):
            sent = []
            stops.set_stop("budget", "9.01／9.00ドル", T)
            items = stops.report(T, poster=lambda url, body, headers: sent.append((url, body)))
            self.assertEqual(sent[0][0], "https://w.example/api/stops")
            self.assertEqual([i["key"] for i in sent[0][1]["active"]], ["budget"])
            self.assertIn("costs.json", items[0]["fix"])
            stops.clear("budget")
            stops.report(T, poster=lambda url, body, headers: sent.append((url, body)))
            self.assertEqual(sent[-1][1]["active"], [])                     # 直ったことも渡す（Worker が「復旧しました」を送る）


class CostConfigTest(unittest.TestCase):
    def test_monthly_cap_is_under_the_console_limit(self):
        cfg = json.loads((ROOT / "config" / "costs.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["ai"]["monthly_usd"], 9)
        self.assertEqual(cfg["stop_alert"]["repeat_minutes"], 30)
        self.assertEqual((cfg["stop_alert"]["quiet_start"], cfg["stop_alert"]["quiet_end"]), (0, 7))


class MergeTest(unittest.TestCase):
    def test_diff_reading_keeps_earlier_values(self):
        old = {"amount_yen": 500, "compensation_status": "あり", "has_compensation": True, "scam_warning": None,
               "evidence": {"compensation": "500円"}}
        new = {"amount_yen": None, "compensation": {"status": "不明"}, "compensation_status": "不明", "has_compensation": False,
               "scam_warning": "不審なメールに注意", "evidence": {"scam_warning": "不審なメールに注意"}}
        out = verify.merge(old, new)
        self.assertEqual((out["amount_yen"], out["has_compensation"], out["scam_warning"]), (500, True, "不審なメールに注意"))
        pending = verify.merge(old, verify.facts_only({**new, "compensation": {"status": "あり", "amount_yen": 900}}))
        self.assertEqual(pending["amount_yen"], 500)


class CoverageAndCandidatesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = [mock.patch.object(common, "STATE", Path(self.tmp.name)), mock.patch("pipeline.outbound.notify_operator")]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.tmp.cleanup()

    def test_weekly_coverage_and_missed_leads_are_checked_again_once(self):
        from pipeline import coverage
        leads = {"a": {"first_seen": T.isoformat(), "status": "confirmed", "company": "見本"},
                 "b": {"first_seen": T.isoformat(), "status": "discarded", "company": "見本2", "checks": 5, "searched": True},
                 "c": {"first_seen": T.isoformat(), "status": "not_leak", "company": None}}
        common.save_json(common.STATE / "leads.json", {"leads": leads})
        row = coverage.weekly(T + timedelta(days=1))
        self.assertEqual((row["leads"], row["confirmed"], row["rate"], row["missed"]), (2, 1, 50, 1))
        b = common.load_json(common.STATE / "leads.json", {})["leads"]["b"]
        self.assertEqual((b["status"], b["checks"], b["retried"]), ("checking", len(confirm.CHECK_AT_HOURS) - 1, True))
        self.assertNotIn("searched", b)
        self.assertIsNone(coverage.weekly(T + timedelta(days=1, hours=1)))      # 同じ週は1回

    def test_candidate_is_added_only_when_its_official_top_page_has_the_name(self):
        from pipeline import ai, candidates

        def call(model, system, user, purpose, **kw):
            return {"content": [{"type": "web_search_tool_result", "content": [
                {"type": "web_search_result", "url": "https://x.com/mihon"},
                {"type": "web_search_result", "url": "https://www.mihon-shop.jp/about"}]}]}
        pages = Pages({"https://www.mihon-shop.jp/": "<title>見本の店 公式サイト</title><p>© 2026 株式会社見本の店</p>"})
        posted = []
        with mock.patch.object(ai, "searches_left", return_value=5), mock.patch.object(ai, "over_limit", return_value=False), \
             mock.patch.dict("os.environ", {"DELIVER_TOKEN": "t"}):
            out = candidates.run(pages, call, getter=lambda url: {"candidates": [{"key": "見本の店", "name": "見本の店", "count": 3},
                                                                              {"key": "なぞ", "name": "なぞのアプリ", "count": 1}]},
                                 poster=lambda url, body, headers: posted.append(body), t=T)
        self.assertEqual(out[0], {"key": "見本の店", "status": "added", "service_id": "auto-mihon-shop-jp"})
        self.assertEqual(out[1]["status"], "not_found")
        autos = common.load_json(common.STATE / "services_auto.json", {})
        self.assertEqual(autos["auto-mihon-shop-jp"]["operator"], "株式会社見本の店")
        with mock.patch.object(ai, "searches_left", return_value=0):
            self.assertEqual(candidates.run(pages, call, getter=lambda url: {"candidates": [{"key": "z", "name": "z店舗"}]},
                                            poster=lambda *a, **k: None), [])     # 月の検索の上限


if __name__ == "__main__":
    unittest.main()
