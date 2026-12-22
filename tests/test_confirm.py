import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from pipeline import common, confirm, discover

T = datetime(2026, 12, 12, 9, 0, tzinfo=common.JST)
SERVICES = {"shop": {"name": "サンプル通販", "domains": ["sample-shop.co.jp"], "keywords": ["サンプル通販"]}}

LEAK_PAGE = "<h1>不正アクセスによる個人情報漏えいに関するお詫び</h1><p>株式会社見本商事は…当社が管理するお客様の個人情報が流出した可能性…</p>"
SHOP_PAGE = "<h1>不正アクセスによるお客様情報の流出について</h1><p>サンプル通販をご利用のお客様…</p>"


class Pages:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def fetch(self, url, cache=None):
        self.calls.append(url)
        if url not in self.pages:
            raise RuntimeError("HTTP 404")
        return {"status": 200, "text": self.pages[url], "pdf": False}


def fake_call(classify_items=None, search_urls=None):
    """classify_items：見出しの一部 → 仕分け結果。"""
    calls = []

    def call(model, system, user, purpose, **kw):
        calls.append(purpose)
        if purpose == "classify":
            items = []
            for line in user.splitlines()[1:]:
                i, title = line.split(". ", 1)
                for key, x in (classify_items or {}).items():
                    if key in title:
                        items.append({**x, "i": int(i)})
            return {"content": [{"type": "text", "text": json.dumps({"items": items}, ensure_ascii=False)}]}
        if purpose == "find":
            return {"content": [{"type": "text", "text": json.dumps({"picks": []})}]}
        if purpose == "search":
            return {"content": [{"type": "web_search_tool_result",
                                 "content": [{"type": "web_search_result", "url": u, "title": "x"} for u in (search_urls or [])]}]}
        raise AssertionError(purpose)
    call.calls = calls
    return call


class ConfirmTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.patches = [mock.patch.object(common, "STATE", root / "state"),
                        mock.patch("pipeline.outbound.notify_operator")]
        for p in self.patches:
            p.start()
        self.root = root

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def lead(self, title, url, t=T):
        state = common.load_json(common.STATE / "leads.json", {})
        lid, _ = discover.add_lead(state, title, url, "security-next", t)
        common.save_json(common.STATE / "leads.json", state)
        return lid

    def leads(self):
        return common.load_json(common.STATE / "leads.json", {})["leads"]

    def test_news_site_or_old_page_is_not_taken_as_the_official_site(self):
        # 報道・まとめのサイト（「同社」と書く）や、何年も前の別の事案のページを、公式と取り違えない
        for page in ("<h1>見本商事で個人情報が流出</h1><p>同社によると、不正アクセスにより顧客情報が漏えいした。</p>",
                     "<h1>2020年11月16日 不正アクセスによる個人情報漏えいに関するお詫び</h1><p>当社は見本商事…</p>"):
            with self.subTest(page=page[:20]):
                common.save_json(common.STATE / "leads.json", {})
                self.lead("顧客情報が流出 - 見本商事", "https://www.security-next.com/1")
                pages = Pages({"https://www.security-next.com/1": '<a href="https://www.matome.example.jp/a.html">記事</a>',
                               "https://www.matome.example.jp/a.html": page,
                               "https://www.matome.example.jp/": "<title>見本商事の話題 まとめ</title>"})
                call = fake_call({"見本商事": {"leak": True, "company": "株式会社見本商事", "kind": "company"}})
                with mock.patch("pipeline.outbound.notify_operator"):
                    added = confirm.confirm(pages, dict(SERVICES), {}, T, call)
                self.assertEqual(added, [])

    def test_vendor_incident_finds_client_company_notices(self):
        # 提供会社の発表（利用企業の名前なし）→ 検索で利用企業自身のお知らせを見つけ、その会社の事案として確かめる
        vendor = ("<h1>当社連結子会社のアンケートフォームシステムへの不正アクセスによる個人情報流出に関するお詫び</h1>"
                  "<p>当社の子会社が提供する「i-entry」が不正アクセスを受け、i-entryの利用企業のうち一部の企業の情報が流出しました。</p>")
        client = ("<h1>外部委託先システムへの不正アクセスによるお客さま情報の漏えいについて（2026年12月21日）</h1>"
                  "<p>見本損保株式会社　当社が利用しているアンケートフォームシステム「i-entry」への不正アクセスにより…</p>")
        pages = Pages({"https://www.vendor-example.co.jp/news/1": vendor,
                       "https://www.mihon-sonpo.co.jp/announce/1": client,
                       "https://www.mihon-sonpo.co.jp/": "<title>【公式】見本損保｜保険</title>",
                       "https://www.news-example.co.jp/a": "<p>同社によると i-entry が不正アクセス</p>"})
        call = fake_call(search_urls=["https://www.news-example.co.jp/a", "https://www.mihon-sonpo.co.jp/announce/1",
                                      "https://www.vendor-example.co.jp/news/1"])
        incidents = {"auto-vendor-1": {"id": "auto-vendor-1", "service_id": "auto-vendor", "url": "https://www.vendor-example.co.jp/news/1",
                                       "noticed_at": T.isoformat(), "status": "tracking"}}
        services = {**SERVICES, "auto-vendor": {"name": "見本コミュニケーションズ", "domains": ["vendor-example.co.jp"]}}
        common.save_json(common.STATE / "leads.json", {"leads": {}})
        with mock.patch("pipeline.ai.searches_left", return_value=5):
            confirm.confirm(pages, services, incidents, T, call)
            leads = self.leads()
            self.assertEqual([l["company"] for l in leads.values()], ["見本損保"])          # 報道・提供会社自身のページは足さない
            self.assertTrue(incidents["auto-vendor-1"]["vendor"])
            confirm.confirm(pages, services, incidents, T, call)                           # 同じ時刻にもう一度：検索は2回目まで（3日後）
        self.assertEqual(call.calls.count("search"), 1)
        lead = next(iter(self.leads().values()))
        self.assertEqual(lead["status"], "confirmed")                                     # 次の確認で、その会社の公式ページとして確かめた
        self.assertTrue(incidents[lead["incident"]]["url"].startswith("https://www.mihon-sonpo.co.jp/"))

    def test_sent_incident_from_a_news_site_is_withdrawn_and_rechecked(self):
        common.save_json(common.STATE / "services_auto.json", {
            "auto-techno-edge-net": {"name": "食べログ", "domains": ["techno-edge.net"], "auto_added": True,
                                     "evidence_url": "https://www.techno-edge.net/"}})
        incidents = {"x": {"id": "x", "service_id": "auto-techno-edge-net", "status": "tracking", "sent_kinds": ["flash"], "lead_id": "L"}}
        leads = {"L": {"status": "confirmed", "incident": "x", "checks": 5, "searched": True}}
        with mock.patch("pipeline.outbound.dry_run", return_value=False), mock.patch("pipeline.outbound.notify_operator") as notify:
            confirm.purge_bad_autos({"auto-techno-edge-net": {}}, incidents, leads)
            confirm.purge_bad_autos({"auto-techno-edge-net": {}}, incidents, leads)       # 2回目は知らせない
        self.assertEqual(incidents["x"]["status"], "withdrawn")                              # これ以上は送らない
        self.assertTrue(incidents["x"]["ended"])
        self.assertEqual(leads["L"]["status"], "checking")                                   # 本当の公式ページを探し直す
        self.assertNotIn("searched", leads["L"])
        self.assertEqual(notify.call_count, 1)
        self.assertIn("correct", notify.call_args.args[0])

    def test_self_voice_ignores_news_with_operator_footer(self):
        news = "見本損保で不正アクセス、顧客情報が流出か。同社によると…同社は調査中。" + "…" * 50 + "運営会社：当社は情報セキュリティの記事を配信しています"
        self.assertFalse(confirm.self_voice(news))
        self.assertTrue(confirm.self_voice("外部委託先への不正アクセスによるお客さま情報の漏えいについて。当社が利用する…当社は"))

    def test_same_company_leads_are_checked_once(self):
        state = {"leads": {}}
        titles = ["見本損保、顧客情報流出か", "委託先への不正アクセスで最大二千万件", "保険会社で個人情報が漏えいの可能性", "契約者の口座番号も対象に",
                  "大手損保に不正アクセス、調査中"]
        for i, tt in enumerate(titles):
            discover.add_lead(state, tt, f"https://news{i}.example.jp/a", "google-alert", T)
        self.assertEqual(len(state["leads"]), 5)
        for l in state["leads"].values():
            l.update(status="checking", company="見本損保", next_check=T.isoformat())
        common.save_json(common.STATE / "leads.json", state)
        checked = []
        with mock.patch("pipeline.confirm.check_lead", side_effect=lambda *a, **k: checked.append(a[1]) or None):
            confirm.confirm(Pages({}), dict(SERVICES), {}, T, fake_call())
        self.assertEqual(len(checked), 1)
        leads = self.leads()
        self.assertEqual(sum(1 for l in leads.values() if l["status"] == "duplicate"), 4)
        self.assertEqual(len(leads[checked[0]]["urls"]), 5)

    def test_known_company_matches_formal_name_on_its_page(self):
        services = {"sj": {"name": "見本損保", "operator": "見本損害保険株式会社", "keywords": ["見本損保"], "domains": ["mihon-sonpo.co.jp"],
                           "rss": [], "news_pages": ["https://www.mihon-sonpo.co.jp/news/"]}}
        pages = Pages({"https://www.mihon-sonpo.co.jp/news/": '<a href="/files/1.pdf">外部委託先システムへの不正アクセスによるお客さま情報の漏えいについて</a>',
                       "https://www.mihon-sonpo.co.jp/files/1.pdf": "外部委託先システムへの不正アクセスによるお客さま情報の漏えいについて 見本損害保険株式会社"})
        lead = {"company": "見本損保", "urls": ["https://news.yahoo.co.jp/articles/1"], "title": "見本損保、顧客情報流出か"}
        hit = confirm.check_lead(pages, "L", lead, services, fake_call())
        self.assertEqual(hit["url"], "https://www.mihon-sonpo.co.jp/files/1.pdf")

    def test_site_name_from_title(self):
        self.assertEqual(confirm.site_name("<title>【公式】損保ジャパン</title>"), "損保ジャパン")
        self.assertEqual(confirm.site_name("<title>見本商事 | 公式サイト</title>"), "見本商事")

    def test_auto_added_from_a_news_site_is_removed(self):
        common.save_json(common.STATE / "services_auto.json", {
            "auto-techno-edge-net": {"name": "食べログ", "domains": ["techno-edge.net"], "auto_added": True,
                                     "evidence_url": "https://www.techno-edge.net/article/2026/12/15/6018.html"}})
        incidents = {"auto-techno-edge-net-1": {"id": "auto-techno-edge-net-1", "service_id": "auto-techno-edge-net"}}
        services = {"auto-techno-edge-net": {}}
        self.assertEqual(confirm.purge_bad_autos(services, incidents), ["auto-techno-edge-net"])
        self.assertEqual(incidents, {})

    def test_unknown_company_is_confirmed_on_its_official_site_and_auto_added(self):
        lid = self.lead("顧客情報が流出 - 見本商事", "https://www.security-next.com/1")
        pages = Pages({"https://www.security-next.com/1": '<a href="https://www.mihon.co.jp/news/owabi.html">発表</a>'
                                                          '<a href="https://x.com/mihon">X</a>',
                       "https://www.mihon.co.jp/news/owabi.html": LEAK_PAGE,
                       "https://www.mihon.co.jp/": "<title>株式会社見本商事</title>"})
        call = fake_call({"見本商事": {"leak": True, "company": "株式会社見本商事", "kind": "company"}})
        services = dict(SERVICES)
        incidents = {}
        with mock.patch("pipeline.outbound.notify_operator") as notify:
            added = confirm.confirm(pages, services, incidents, T, call)
        self.assertEqual(len(added), 1)
        inc = incidents[added[0]]
        self.assertEqual(inc["url"], "https://www.mihon.co.jp/news/owabi.html")
        self.assertEqual(inc["service_id"], "auto-mihon-co-jp")
        autos = common.load_json(common.STATE / "services_auto.json", {})
        self.assertTrue(autos["auto-mihon-co-jp"]["auto_added"])
        self.assertEqual(autos["auto-mihon-co-jp"]["evidence_url"], inc["url"])
        self.assertEqual(autos["auto-mihon-co-jp"]["added_at"], "2026-12-12")
        self.assertIn("見本商事", notify.call_args.args[0])
        self.assertIn("自動追加", notify.call_args.args[0])
        self.assertEqual(self.leads()[lid]["status"], "confirmed")
        self.assertNotIn("https://x.com/mihon", pages.calls)                 # SNS は公式ページとして扱わない
        self.assertIn("auto-mihon-co-jp", common.load_services())             # 登録できる会社に出る

    def test_known_company_is_found_by_rule_in_its_news_list(self):
        """D の2：登録済みの会社は、公式のお知らせ一覧から漏えいの言葉がある題名を探す（AI も検索も使わない）。"""
        self.lead("通販サイトに不正アクセス - サンプル通販", "https://www.security-next.com/2")
        services = {"shop": {**SERVICES["shop"], "news_pages": ["https://www.sample-shop.co.jp/info/"]}}
        pages = Pages({"https://www.security-next.com/2": '<a href="https://fake-sample-shop.example/owabi">発表</a>',
                       "https://www.sample-shop.co.jp/info/": '<a href="/info/1">不正アクセスによるお客様情報の流出について</a>'
                                                                '<a href="/info/2">年末年始の営業</a>',
                       "https://www.sample-shop.co.jp/info/1": SHOP_PAGE})
        call = fake_call({"サンプル通販": {"leak": True, "company": "サンプル通販", "kind": "company"}})
        incidents = {}
        added = confirm.confirm(pages, services, incidents, T, call)
        self.assertEqual([incidents[i]["service_id"] for i in added], ["shop"])
        self.assertNotIn("https://fake-sample-shop.example/owabi", pages.calls)   # 公式ドメインの外は読まない
        self.assertEqual(call.calls, ["classify"])
        self.assertEqual(self.leads()[list(self.leads())[0]]["found_by"], "rule")

    def test_haiku_picks_from_titles_then_search_only_on_the_last_check(self):
        lid = self.lead("顧客情報が流出か - サンプル通販", "https://www.security-next.com/9")
        services = {"shop": {**SERVICES["shop"], "news_pages": ["https://www.sample-shop.co.jp/info/"]}}
        pages = Pages({"https://www.security-next.com/9": "<p>本文</p>",
                       "https://www.sample-shop.co.jp/info/": '<a href="/info/7">お客様へのお知らせ</a>'})
        call = fake_call({"サンプル通販": {"leak": True, "company": "サンプル通販", "kind": "company"}}, [])
        incidents = {}
        times = []
        for h in range(0, 50):
            before = len(call.calls)
            confirm.confirm(pages, services, incidents, T + timedelta(hours=h), call)
            if len(call.calls) > before:
                times.append((h, call.calls[before:]))
        self.assertEqual([h for h, _ in times], [0, 1, 12, 24, 48])            # 1時間後・12時間後・24時間後・48時間後
        self.assertEqual(times[0][1], ["classify", "find"])
        self.assertEqual(times[-1][1], ["find", "search"])                      # 検索は最後の確認だけ
        self.assertEqual(sum(c == "search" for c in call.calls), 1)
        self.assertEqual(self.leads()[lid]["status"], "discarded")

    def test_lead_without_official_page_is_never_an_incident_and_is_dropped_after_48h(self):
        lid = self.lead("顧客情報が流出か - 見本商事", "https://www.security-next.com/3")
        pages = Pages({"https://www.security-next.com/3": "<p>本文</p>"})
        call = fake_call({"見本商事": {"leak": True, "company": "見本商事", "kind": "company"}}, [])
        incidents = {}
        for h in range(0, 52, 3):
            confirm.confirm(pages, dict(SERVICES), incidents, T + timedelta(hours=h), call)
        self.assertEqual(incidents, {})
        self.assertEqual(self.leads()[lid]["status"], "discarded")
        self.assertFalse((common.STATE / "services_auto.json").exists())

    def test_page_without_company_name_or_leak_words_does_not_confirm(self):
        self.lead("顧客情報が流出 - 見本商事", "https://www.security-next.com/4")
        pages = Pages({"https://www.security-next.com/4": '<a href="https://www.other.co.jp/a">x</a>',
                       "https://www.other.co.jp/a": "<p>株式会社ほかの会社 個人情報の流出について</p>",
                       "https://www.other.co.jp/": "<p>ほかの会社</p>"})
        call = fake_call({"見本商事": {"leak": True, "company": "見本商事", "kind": "company"}}, [])
        incidents = {}
        confirm.confirm(pages, dict(SERVICES), incidents, T, call)
        self.assertEqual(incidents, {})

    def test_not_leak_and_government_leads_are_not_checked(self):
        a = self.lead("「Chrome」の新しい版 - 見本", "https://www.security-next.com/5")
        b = self.lead("市の委託先でランサム被害 - 見本市", "https://www.security-next.com/6")
        call = fake_call({"Chrome": {"leak": False, "company": None, "kind": "other"},
                          "ランサム": {"leak": True, "company": "見本市", "kind": "government"}})
        pages = Pages({})
        confirm.confirm(pages, dict(SERVICES), {}, T, call)
        self.assertEqual(self.leads()[a]["status"], "not_leak")
        self.assertEqual(self.leads()[b]["status"], "low_priority")
        self.assertEqual(pages.calls, [])
        self.assertEqual(call.calls, ["classify"])           # 見出しはまとめて1回


class NameTest(unittest.TestCase):
    def test_core_name_and_matching(self):
        self.assertEqual(confirm.core_name("株式会社 見本商事"), "見本商事")
        self.assertEqual(confirm.match_services("サンプル通販株式会社", SERVICES), ["shop"])
        self.assertEqual(confirm.match_services("見本商事", SERVICES), [])
        self.assertTrue(confirm.not_official("https://www.security-next.com/a"))
        self.assertFalse(confirm.not_official("https://www.mihon.co.jp/a"))


if __name__ == "__main__":
    unittest.main()


class NoticeCheckTest(unittest.TestCase):
    def test_contact_policy_and_news_operator_pages_are_not_notices(self):
        for url in ("https://www.iid.co.jp/contact/media_contact.html?recipient=scan",
                    "https://www.example.co.jp/privacy/", "https://www.example.co.jp/inquiry/form",
                    "http://www.example.co.jp/news/1.html", "https://www.newsnext.co.jp/a"):
            self.assertFalse(confirm.notice_url(url), url)
        self.assertTrue(confirm.notice_url("https://www.example.co.jp/news/2026/1130.html"))

    def test_leak_word_must_be_near_the_top(self):
        self.assertTrue(confirm.page_confirms("見本商事　不正アクセスによる個人情報漏えいのお詫び", "見本商事"))
        far = "見本商事　会社案内　" + "あ" * 3000 + "個人情報の漏えい"
        self.assertFalse(confirm.page_confirms(far, "見本商事"))


class PurgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = mock.patch.object(common, "STATE", Path(self.tmp.name))
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def test_wrong_auto_add_is_removed_with_its_unsent_incident(self):
        common.save_json(common.STATE / "services_auto.json", {
            "auto-iid-co-jp": {"name": "イード", "domains": ["iid.co.jp"], "auto_added": True,
                               "evidence_url": "https://www.iid.co.jp/contact/media_contact.html?recipient=scan"},
            "auto-good-co-jp": {"name": "グッド", "domains": ["good.co.jp"], "auto_added": True,
                                "evidence_url": "https://www.good.co.jp/news/1.html"}})
        services = {"auto-iid-co-jp": {}, "auto-good-co-jp": {}}
        incidents = {"a": {"service_id": "auto-iid-co-jp", "sent_kinds": ["flash"]}, "b": {"service_id": "auto-good-co-jp"}}
        with mock.patch.dict("os.environ", {"DRY_RUN": "1"}), mock.patch("builtins.print"):
            self.assertEqual(confirm.purge_bad_autos(services, incidents), ["auto-iid-co-jp"])
        self.assertEqual(list(incidents), ["b"])
        self.assertEqual(list(services), ["auto-good-co-jp"])
        self.assertEqual(list(common.load_json(common.STATE / "services_auto.json", {})), ["auto-good-co-jp"])

    def test_really_sent_incident_is_kept(self):
        common.save_json(common.STATE / "services_auto.json", {
            "auto-x": {"name": "X", "auto_added": True, "evidence_url": "https://x.co.jp/contact/"}})
        incidents = {"a": {"service_id": "auto-x", "sent_kinds": ["flash"]}}
        with mock.patch.dict("os.environ", {"DRY_RUN": "0"}), mock.patch("builtins.print"):
            confirm.purge_bad_autos({"auto-x": {}}, incidents)
        self.assertIn("a", incidents)
