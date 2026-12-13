"""自動の公式確認（pipeline/official.py）と、運営者の確認での取り込み。"""
import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from pipeline import common, importer, official, run, templates, verify
from pipeline.collect import Skip

T = datetime(2026, 12, 13, 9, 0, tzinfo=common.JST)
SERVICES = {"shop": {"name": "サンプル通販", "domains": ["sample-shop.co.jp"], "keywords": ["サンプル通販"],
                     "news_pages": ["https://www.sample-shop.co.jp/news/"]}}
LEAK = "<h1>不正アクセスによる個人情報流出の可能性に関するお知らせ（第2報）</h1><p>株式会社サンプル通販は、お客様の個人情報が流出した可能性があることを確認しました。</p>" * 2


class Pages:
    """URL → 本文（文字列）または例外。"""

    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def fetch(self, url, cache=None):
        self.calls.append(url)
        v = self.pages.get(url)
        if v is None:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        if isinstance(v, Exception):
            raise v
        return {"status": 200, "text": v, "pdf": url.endswith(".pdf")}


def forbidden(url="https://x"):
    return urllib.error.HTTPError(url, 403, "Forbidden", {}, None)


def cited(url, text, title="t"):
    """検索 API の返事の形：検索結果の一覧と、本文の引用。"""
    return {"content": [
        {"type": "web_search_tool_result", "content": [{"type": "web_search_result", "url": url, "title": title}]},
        {"type": "text", "text": "見つかった", "citations": [{"type": "web_search_result_location", "url": url, "cited_text": text}]}]}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.p = [mock.patch.object(common, "STATE", root / "state"), mock.patch("pipeline.outbound.notify_operator"),
                  mock.patch("pipeline.ai.searches_left", return_value=50)]
        for x in self.p:
            x.start()
        self.root = root

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.tmp.cleanup()


class RulesTest(Base):
    def test_report_numbers(self):
        self.assertEqual([official.report_no(t) for t in ["（第6報）", "【第二報】", "第十二報", "第 3 報", "最終報", "お知らせ"]],
                         [6, 2, 12, 3, 99, None])

    def test_url_shapes_of_the_three_operator_imports(self):
        times = official.url_pattern("https://share.timescar.jp/news/2026/1125/1830.html")
        self.assertEqual(times["lists"], ["https://share.timescar.jp/news/"])
        self.assertRegex("/news/2026/1201/1901.html", times["pattern"])
        sky = official.url_pattern("https://skyticket.jp/news/maintenance/67603")
        self.assertEqual(sky["lists"], ["https://skyticket.jp/news/maintenance/", "https://skyticket.jp/news/"])
        self.assertRegex("/news/maintenance/67700", sky["pattern"])
        nitori = official.url_pattern("https://www.nitori-net.jp/ec/notices/info261109/")
        self.assertEqual(nitori["lists"][0], "https://www.nitori-net.jp/ec/notices/")
        self.assertRegex("/ec/notices/info261220/", nitori["pattern"])
        self.assertNotRegex("/ec/notices/other/", nitori["pattern"])

    def test_list_finder_uses_rules_only_and_stays_on_the_official_domain(self):
        pages = Pages({"https://www.sample-shop.co.jp/news/":
                       '<a href="/news/10">不正アクセスによる個人情報流出に関するお詫び（第2報）</a>'
                       '<a href="/news/11">年末年始の営業について</a>'
                       '<a href="/news/12">お詫び（配送の遅れ）</a>'
                       '<a href="https://fake.example/owabi">不正アクセスに関するお詫び</a>'})
        found, reason = official.find_notices(pages, ["https://www.sample-shop.co.jp/news/"], ["sample-shop.co.jp"], ["サンプル通販"], [])
        self.assertIsNone(reason)
        self.assertEqual([u for u, _ in found], ["https://www.sample-shop.co.jp/news/10"])

    def test_domain_order_services_then_past_then_search_with_two_matching_titles(self):
        self.assertEqual(official.resolve_domains("サンプル通販", [], SERVICES)[:2], (["sample-shop.co.jp"], "services"))
        official.remember_domain("株式会社見本", "https://www.mihon.co.jp/news/1", "operator")
        self.assertEqual(official.resolve_domains("見本", [], {})[:2], (["mihon.co.jp"], "past"))

        def res(titles):
            return {"content": [{"type": "web_search_tool_result", "content": [
                {"type": "web_search_result", "url": f"https://www.{d}/{i}", "title": t} for i, (d, t) in enumerate(titles)]}]}
        two = res([("tameshi.co.jp", "株式会社ためし｜会社概要"), ("tameshi.co.jp", "ためし お知らせ"), ("prtimes.jp", "ためし")])
        self.assertEqual(official.resolve_domains("株式会社ためし", [], {}, search=lambda c: two, top_ok=lambda d: False)[:2], ([], None))   # トップページに会社名がない（比較サイトなど）
        self.assertEqual(official.resolve_domains("株式会社ためし", [], {}, search=lambda c: two, top_ok=lambda d: True)[:2], (["tameshi.co.jp"], "search"))
        self.assertEqual(official.resolve_domains("ためし", [], {})[:2], (["tameshi.co.jp"], "past"))      # 記録して次回から使う
        one = res([("tameshi.co.jp", "株式会社ためし"), ("other.co.jp", "別の会社")])
        self.assertEqual(official.resolve_domains("株式会社ためし2", [], {}, search=lambda c: one)[:2], ([], None))   # 確信が低い
        home = {"content": [{"type": "web_search_tool_result", "content": [
            {"type": "web_search_result", "url": "https://www.monex.co.jp/", "title": "マネックス証券｜ネット証券"},
            {"type": "web_search_result", "url": "https://info.monex.co.jp/news/", "title": "ニュース｜マネックス証券"},
            {"type": "web_search_result", "url": "https://kakaku.com/x", "title": "マネックス証券の評判"}]}]}
        self.assertEqual(official.resolve_domains("マネックス証券株式会社", [], {}, search=lambda c: home, top_ok=lambda d: False)[:2],
                         (["monex.co.jp"], "search"))                                           # トップページが会社名つきで検索結果に出ている
        sky = res([("skyticket.jp", "skyticket（スカイチケット）格安航空券"), ("ota-matome.example", "skyticket の評判"), ("ota-matome.example", "skyticket の口コミ")])
        self.assertEqual(official.resolve_domains("株式会社アドベンチャー", ["skyticket"], {}, search=lambda c: sky)[:2],
                         (["skyticket.jp"], "search"))                                          # 英字の別名がドメインの名前そのもの

    def test_pending_schedule(self):
        first = T.isoformat()
        got = [official.next_check(first, n) for n in range(0, 40)]
        offs = [datetime.fromisoformat(g) - T for g in got if g]
        self.assertEqual(offs[:5], [timedelta(hours=1), timedelta(hours=12), timedelta(hours=24), timedelta(hours=48), timedelta(days=3)])
        self.assertEqual(offs[4:16], [timedelta(days=d) for d in range(3, 15)])      # 14日目までは毎日
        self.assertEqual(offs[16:18], [timedelta(days=21), timedelta(days=28)])      # そのあと毎週
        self.assertEqual(offs[-1], timedelta(days=90))
        self.assertIsNone(got[-1])


class AutoConfirmTest(Base):
    def test_blocked_page_is_confirmed_by_search_citation_of_the_same_official_page(self):
        url = "https://www.sample-shop.co.jp/news/10"
        pages = Pages({"https://www.sample-shop.co.jp/news/": f'<a href="{url}">不正アクセスに関するお詫び（第2報）</a>', url: forbidden(url)})
        calls = []

        def call(model, system, user, purpose, **kw):
            calls.append((purpose, kw["tools"][0]["allowed_domains"]))
            return cited(url, "不正アクセスにより、お客様の個人情報が流出した可能性があります。お見舞いとして500円分のポイントを付与します。")
        r = official.auto_confirm(pages, {"company": "サンプル通販"}, SERVICES, {}, T, call)
        self.assertTrue(r["ok"])
        self.assertEqual((r["url"], r["method"]), (url, verify.METHOD_SEARCH))
        self.assertIn("500円分", r["text"])
        self.assertEqual(calls, [("search_evidence", ["sample-shop.co.jp"])])       # 公式ドメインだけを検索

    def test_citation_from_another_site_or_page_is_not_used(self):
        url = "https://www.sample-shop.co.jp/news/10"
        pages = Pages({"https://www.sample-shop.co.jp/news/": f'<a href="{url}">不正アクセスに関するお詫び</a>', url: forbidden(url)})
        r = official.auto_confirm(pages, {"company": "サンプル通販"}, SERVICES, {}, T,
                                  lambda *a, **k: cited("https://www.sample-shop.co.jp/news/99", "不正アクセスにより流出"))
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "search_none")

    def test_reasons_robots_javascript_pdf_timeout(self):
        js = '<html><body><div id="root"></div><script src="/app.js"></script></body></html>'
        pages = Pages({"https://a.jp/1": Skip("robots.txt で巡回が禁止されている"), "https://a.jp/2": js,
                       "https://a.jp/3.pdf": "", "https://a.jp/4": TimeoutError("timed out"), "https://a.jp/5": LEAK})
        self.assertEqual([official.get_page(pages, f"https://a.jp/{n}")[1] for n in ("1", "2", "3.pdf", "4", "5")],
                         ["robots", "js", "pdf", "timeout", None])

    def test_search_is_capped_per_case_per_day(self):
        url = "https://www.sample-shop.co.jp/news/10"
        pages = Pages({"https://www.sample-shop.co.jp/news/": f'<a href="{url}">不正アクセスに関するお詫び</a>', url: forbidden(url)})
        calls = []

        def call(*a, **k):
            calls.append(1)
            return {"content": []}
        case = {"company": "サンプル通販"}
        for h in range(5):
            official.auto_confirm(pages, case, SERVICES, {}, T + timedelta(hours=h), call)
        self.assertEqual(len(calls), official.SEARCHES_PER_CASE_PER_DAY)
        official.auto_confirm(pages, case, SERVICES, {}, T + timedelta(days=1), call)
        self.assertEqual(len(calls), official.SEARCHES_PER_CASE_PER_DAY + 1)

    def test_operator_learned_shape_finds_the_next_report(self):
        official.learn_url("https://share.timescar.jp/news/2026/1125/1830.html")
        services = {"times": {"name": "タイムズカー", "domains": ["timescar.jp"], "keywords": ["タイムズカー"]}}
        nxt = "https://share.timescar.jp/news/2026/1220/1999.html"
        pages = Pages({"https://share.timescar.jp/news/": f'<a href="{nxt}">タイムズカーWebシステムへの不正アクセスについて（第7報）</a>',
                       nxt: "<p>タイムズカーWebシステムへの不正アクセスについて（第7報）。不正アクセスにより…</p>" * 3})
        r = official.auto_confirm(pages, {"company": "タイムズカー"}, services, {}, T, lambda *a, **k: {"content": []})
        self.assertEqual((r["ok"], r["url"], r["method"]), (True, nxt, verify.METHOD_DIRECT))

    def test_follow_up_report_is_added_to_the_watch_list(self):
        inc = {"id": "shop-1", "service_id": "shop", "url": "https://www.sample-shop.co.jp/news/10",
               "title": "「サンプル会員サイト」への不正アクセスに関するお詫び（第2報）"}
        pages = Pages({"https://www.sample-shop.co.jp/news/":
                       '<a href="/news/10">「サンプル会員サイト」への不正アクセスに関するお詫び（第2報）</a>'
                       '<a href="/news/20">「サンプル会員サイト」への不正アクセスに関するお詫び（第3報）</a>'
                       '<a href="/news/21">「別のサイト」への不正アクセスについて（第5報）</a>'})
        found = official.new_reports(pages, inc, SERVICES)
        self.assertEqual([u for u, _ in found], ["https://www.sample-shop.co.jp/news/20"])
        self.assertTrue(official.add_reports(inc, found))
        self.assertEqual((inc["extra_urls"], inc["report_no"]), (["https://www.sample-shop.co.jp/news/20"], 3))
        self.assertIn("https://www.sample-shop.co.jp/news/20", run.watch_urls(inc, SERVICES))


class FreshnessTest(Base):
    """2026-12-13 の誤り：古い事案のお知らせ（2023年の第三報・2020年の英語のIR）や問い合わせのページを、いまの事案として使った。"""

    def test_dates_and_freshness(self):
        from datetime import date
        since = date(2026, 6, 15)
        self.assertEqual(official.dates_in("2023.03.31 重要なお知らせ（第3報）"), [date(2023, 3, 31)])
        self.assertEqual(official.dates_in("", "https://share.timescar.jp/news/2026/1125/1830.html"), [date(2026, 11, 25)])
        self.assertEqual(official.dates_in("", "https://info.monex.co.jp/press/pdf/press2026_11_27_monex_pr.pdf"), [date(2026, 11, 27)])
        self.assertEqual(official.dates_in("Tokyo, November 16, 2020 - Capcom"), [date(2020, 11, 16)])
        self.assertEqual(official.freshness("2023年3月31日 不正アクセスに関する調査結果のご報告（第三報）", "https://x.jp/1", since), "old")
        self.assertEqual(official.freshness("2026年11月4日 当社業務サーバーへの不正アクセスの発生について", "https://x.jp/2", since), "new")
        self.assertEqual(official.freshness("2023年3月31日 第一報。2026年12月10日 第四報", "https://x.jp/3", since), "new")
        self.assertIsNone(official.freshness("不正アクセスについて", "https://x.jp/4", since))

    def test_list_skips_old_reports_and_puts_the_newest_first(self):
        from datetime import date
        page = ('<a href="/news/notice/entry-15787/">2023.03.31 重要なお知らせ 不正アクセスに関する調査結果のご報告（第三報）</a>'
                '<a href="/news/notice/entry-17100/">2026.11.04 重要なお知らせ 当社業務サーバーへの不正アクセスの発生について</a>'
                '<a href="/news/notice/entry-17258/">2026.12.10 重要なお知らせ 当社業務サーバーへの不正アクセスに関するお知らせ（第2報）</a>'
                '<a href="/en/news/1/">2026.12.10 Notice of unauthorized access 不正アクセス</a>')
        pages = Pages({"https://www.andst-hd.co.jp/news/notice/": page})
        found, why = official.find_notices(pages, ["https://www.andst-hd.co.jp/news/notice/"], ["andst-hd.co.jp"], ["アンドエスティHD"], [], date(2026, 6, 15))
        self.assertIsNone(why)
        self.assertEqual([u for u, _ in found], ["https://www.andst-hd.co.jp/news/notice/entry-17258/", "https://www.andst-hd.co.jp/news/notice/entry-17100/"])

    def test_contact_sites_and_information_paths(self):
        from pipeline.confirm import notice_url
        self.assertFalse(notice_url("https://contact.muji.com/jp/ja/"))
        self.assertFalse(notice_url("https://support.example.co.jp/news/1"))
        self.assertTrue(notice_url("https://www2.sagawa-exp.co.jp/information/detail/123/"))   # information は問い合わせのフォームではない
        self.assertFalse(notice_url("https://www.example.co.jp/form/contact"))
        self.assertTrue(notice_url("https://www.example.co.jp/research/1"))

    def test_search_result_from_an_old_incident_or_english_page_is_not_used(self):
        case = {"company": "サンプル通販", "first_seen": T.isoformat()}
        old = lambda *a, **k: ("https://www.sample-shop.co.jp/ir/news/e201116.html", "Tokyo, November 16, 2020 - unauthorized access 不正アクセス", [{"url": "u", "text": "t"}])  # noqa: E731
        en = lambda *a, **k: ("https://www.sample-shop.co.jp/en/news/1.html", "2026年12月1日 不正アクセス", [{"url": "u", "text": "t"}])  # noqa: E731
        new = lambda *a, **k: ("https://www.sample-shop.co.jp/news/1.html", "2026年12月1日 不正アクセスによる流出", [{"url": "u", "text": "t"}])  # noqa: E731
        pages = Pages({"https://www.sample-shop.co.jp/news/": forbidden()})
        for fn, ok in ((old, False), (en, False), (new, True)):
            r = official.auto_confirm(pages, dict(case), SERVICES, {}, T, search_fn=fn)
            self.assertEqual(r["ok"], ok, r["steps"])


class PendingTest(Base):
    def test_press_only_case_is_held_and_never_sent_then_confirmed_when_the_official_page_appears(self):
        case = official.add_pending("サンプル通販", title="通販サイトで情報流出か", press_urls=["https://www.security-next.com/1"],
                                    first_seen=T.isoformat(), t=T)
        self.assertEqual(case["next_check"], (T + timedelta(hours=1)).isoformat())
        pages = Pages({"https://www.security-next.com/1": "<p>記事</p>", "https://www.sample-shop.co.jp/news/": "<a href='/news/1'>年末年始</a>"})
        incidents = {}
        with mock.patch("pipeline.outbound.deliver") as deliver:
            self.assertEqual(official.process_pending(pages, SERVICES, incidents, T + timedelta(minutes=30), lambda *a, **k: {"content": []}), [])
            official.process_pending(pages, SERVICES, incidents, T + timedelta(hours=1), lambda *a, **k: {"content": []})
            rows = official.unconfirmed_list(T + timedelta(days=2))
            self.assertEqual((rows[0]["company"], rows[0]["days"], rows[0]["press_url"]), ("サンプル通販", 2, "https://www.security-next.com/1"))
            self.assertEqual(incidents, {})
            pages.pages["https://www.sample-shop.co.jp/news/"] = '<a href="/news/10">不正アクセスによる個人情報流出の可能性に関するお知らせ</a>'
            pages.pages["https://www.sample-shop.co.jp/news/10"] = LEAK
            added = official.process_pending(pages, SERVICES, incidents, T + timedelta(hours=12), lambda *a, **k: {"content": []})
            deliver.assert_not_called()                    # 公式で確かめられても、ここでは送らない（読み取りと金額の確かめは次の手順）
        self.assertEqual(incidents[added[0]]["status"], "pending")
        self.assertEqual(incidents[added[0]]["verified_by"], verify.METHOD_DIRECT)
        self.assertEqual(official.unconfirmed_list(T + timedelta(days=1)), [])

    def test_unverified_imports_move_to_pending_once_unless_already_an_incident(self):
        common.save_json(common.STATE / "unverified.json", {
            "a": {"company": "マネックス証券株式会社", "aliases": ["マネックス証券"], "url": "https://info.monex.co.jp/x.pdf", "imported": "2026-12-12"},
            "b": {"company": "株式会社アンドエスティHD", "url": None, "imported": "2026-12-12"},
            "c": {"company": "アフラック生命保険株式会社", "url": "https://www.aflac.co.jp/x", "imported": "2026-12-12"}})
        incidents = {"x": {"record": {"company": "アフラック生命保険株式会社"}}}
        self.assertEqual(official.adopt_unverified(incidents, T), 2)
        self.assertEqual(official.adopt_unverified(incidents, T), 0)
        rows = {r["company"]: r["reason"] for r in official.unconfirmed_list(T)}
        self.assertEqual(rows, {"マネックス証券株式会社": "検索結果に公式ページの本文が出ない", "株式会社アンドエスティHD": "報道だけで、公式発表がまだない"})

    def test_operator_domains_are_recorded_and_used_before_search(self):
        done = official.register_operator_domains(
            [{"company": "株式会社ためし計画", "aliases": ["ためし良品"], "domains": ["tameshi-keikaku.jp", "tameshi.com"]}], "2026-12-13")
        self.assertEqual(done, ["株式会社ためし計画"])
        store = common.load_json(official.spath(official.DOMAINS), {})
        self.assertTrue(all(v["by"] == verify.METHOD_OPERATOR and v["at"] == "2026-12-13" for v in store.values()))
        never = mock.Mock(side_effect=AssertionError("検索しない"))
        self.assertEqual(official.resolve_domains("ためし良品", [], {}, search=never)[:2], (["tameshi-keikaku.jp", "tameshi.com"], "past"))
        for bad in (["news.yahoo.co.jp"], ["https://x.jp/"], []):
            with self.assertRaises(ValueError):
                official.register_operator_domains([{"company": "株式会社ためし", "domains": bad}], "2026-12-13")
        with self.assertRaises(ValueError):
            official.register_operator_domains([{"company": "株式会社ためし", "domains": ["tameshi.jp"]}], "")

    def test_check_case_rechecks_one_case_now_and_reports_the_steps(self):
        official.add_pending("サンプル通販", first_seen=T.isoformat(), t=T)
        store = common.load_json(official.spath(official.PENDING), {})
        key = official.case_key("サンプル通販")
        pages = Pages({"https://www.sample-shop.co.jp/news/": '<a href="/news/10">不正アクセスによる個人情報流出の可能性に関するお知らせ</a>',
                       "https://www.sample-shop.co.jp/news/10": LEAK})
        incidents = {}
        r, iid = official.check_case(pages, key, store[key], SERVICES, incidents, T + timedelta(minutes=5), lambda *a, **k: {"content": []})
        self.assertTrue(r["ok"])
        self.assertTrue(r["steps"])
        self.assertEqual((store[key]["status"], store[key]["incident"]), ("confirmed", iid))
        self.assertEqual(incidents[iid]["status"], "pending")

    def test_confirmed_case_with_an_incident_is_never_rechecked(self):
        official.add_pending("サンプル通販", first_seen=T.isoformat(), t=T)
        store = common.load_json(official.spath(official.PENDING), {})
        key = official.case_key("サンプル通販")
        store[key]["incident"] = "shop-1"                  # 事案になったのに pending に戻っていた
        common.save_json(official.spath(official.PENDING), store)
        never = mock.Mock(side_effect=AssertionError("確かめ直さない"))
        with mock.patch.object(official, "auto_confirm", never):
            official.process_pending(Pages({}), SERVICES, {"shop-1": {"id": "shop-1"}}, T + timedelta(days=1), never)
        self.assertEqual(common.load_json(official.spath(official.PENDING), {})[key]["status"], "confirmed")
        self.assertEqual(official.unconfirmed_list(T + timedelta(days=1)), [])

    def test_auto_added_company_is_linked_to_the_registered_one_with_the_same_domain(self):
        services = {"muji": {"name": "無印良品（MUJI）", "domains": ["ryohin-keikaku.jp", "muji.com"]},
                    "auto-muji-com": {"name": "株式会社良品計画", "domains": ["muji.com"], "auto_added": True},
                    "imp-x": {"name": "X", "domains": ["x.co.jp"], "added_by": "import"},
                    "other": {"name": "別の会社", "domains": ["other.jp"]}}
        self.assertEqual(run.same_company("auto-muji-com", services), ["muji"])
        self.assertEqual(run.same_company("muji", services), [])
        self.assertEqual(run.same_company("imp-x", services), [])
        inc = {"id": "auto-muji-com-1", "service_id": "auto-muji-com"}
        with mock.patch("pipeline.outbound.deliver") as deliver:
            run.relink(inc, services)
            run.relink(inc, services)                      # 2回目は何もしない
        deliver.assert_called_once()
        self.assertEqual(deliver.call_args.kwargs["kind"], "link")
        self.assertTrue(deliver.call_args.kwargs["silent"])
        self.assertEqual(inc["service_ids"], ["auto-muji-com", "muji"])

    def test_gives_up_after_90_days(self):
        official.add_pending("見本の会社", first_seen=T.isoformat(), t=T, checks=len(official.check_offsets()) - 1)
        official.process_pending(Pages({}), {}, {}, T + timedelta(days=91), lambda *a, **k: {"content": []})
        self.assertEqual(common.load_json(official.spath(official.PENDING), {})[official.case_key("見本の会社")]["status"], "gave_up")

    def test_new_incident_from_search_evidence_is_read_from_the_cited_text(self):
        inc = {"id": "shop-x", "service_id": "shop", "url": "https://www.sample-shop.co.jp/news/10", "evidence_text": "不正アクセスにより流出"}
        with mock.patch.object(run, "fetch_text", side_effect=forbidden()):
            self.assertEqual(run.first_text(inc), "不正アクセスにより流出")
        with mock.patch.object(run, "fetch_text", side_effect=forbidden()):
            with self.assertRaises(urllib.error.HTTPError):
                run.first_text({"url": "https://www.sample-shop.co.jp/news/11"})


class OperatorImportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "data").mkdir()
        services = {"times": {"name": "タイムズカー", "domains": ["timescar.jp"], "keywords": ["タイムズカー"]},
                    "nitori": {"name": "ニトリ", "domains": ["nitori.co.jp", "nitori-net.jp"], "keywords": ["ニトリ"]}}
        (root / "data" / "services.json").write_text(json.dumps(services, ensure_ascii=False), encoding="utf-8")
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
        fetched = []
        with mock.patch("builtins.print"):
            code = importer.run(path, fetch=lambda url: fetched.append(url) or "", search=lambda *a: ("", []))
        return code, fetched

    def test_the_three_operator_cases_import_without_reading_the_pages_or_sending(self):
        data = json.loads((Path(__file__).resolve().parent.parent / "data" / "import" / "operator-2026-12-13.json").read_text(encoding="utf-8"))
        code, fetched = self.run_file(data["incidents"])
        self.assertEqual(code, 0)
        self.assertEqual(fetched, [])                                   # 公式ページを読みに行かない
        self.assertTrue(all(kw["silent"] for _, kw in self.sent))       # だれにも送らない
        incs = {i["service_id"]: i for i in common.load_json(common.STATE / "incidents.json", {}).values()}
        times = incs["times"]
        self.assertEqual(times["verified_by"], "運営者の確認")
        self.assertEqual(times["evidence_quotes"][1], {"url": "https://share.timescar.jp/news/2026/1125/1830.html",
                                                      "text": "現金3,000円または3,000円分のカーシェアeチケット", "checked_on": "2026-12-13"})
        rec = times["record"]
        self.assertEqual((rec["amount_yen"], rec["application_required"], rec["compensation_status"]), (3000, True, "あり"))
        sky = incs["imp-skyticket-jp"]
        self.assertEqual((sky["extra_urls"], sky["report_no"]), (["https://skyticket.jp/news/maintenance/67691"], 3))
        nitori_text = [a for a, kw in self.sent if a[1] == "nitori"][0][2]
        self.assertIn("個人情報が流出した可能性があると発表しました", nitori_text)
        sky_text = [a for a, kw in self.sent if a[1] == "imp-skyticket-jp"][0][2]
        self.assertIn("個人情報が流出したと発表しました", sky_text)
        learned = common.load_json(common.STATE / "learned_urls.json", {})
        self.assertEqual(sorted(learned), ["nitori-net.jp", "skyticket.jp", "timescar.jp"])
        self.assertEqual(len(learned["skyticket.jp"]), 1)                # 第1報と第3報は同じ形
        self.assertTrue(any("パーク24" in k for k in common.load_json(common.STATE / "official_domains.json", {})))

    def test_operator_import_refuses_wrong_amount_unofficial_urls_and_missing_quotes(self):
        base = {"service_id": "times", "company": "タイムズカー", "official_url": "https://share.timescar.jp/news/2026/1125/1830.html",
                "compensation": {"status": "あり", "amount_yen": 5000}, "operator_check": {"checked_on": "2026-12-13", "quotes": ["現金3,000円"]}}
        bad = [base,                                                                            # 金額が引用にない
               {**base, "compensation": {"status": "あり", "amount_yen": 3000}, "related_urls": ["https://evil.example/x"]},
               {**base, "compensation": {"status": "あり", "amount_yen": 3000}, "operator_check": {"checked_on": "12/13", "quotes": []}},
               {**base, "official_url": "https://timescar.example.com/news", "compensation": {"status": "あり", "amount_yen": 3000}}]
        code, _ = self.run_file(bad)
        self.assertEqual(code, 1)
        self.assertEqual(self.sent, [])

    def test_failed_import_is_held_as_pending_official(self):
        item = {"service_id": "times", "company": "タイムズカー", "official_url": "https://share.timescar.jp/news/x.html", "compensation": {"status": "なし"}}
        self.run_file([item])
        rows = official.unconfirmed_list()
        self.assertEqual([r["company"] for r in rows], ["タイムズカー"])


class WordingTest(unittest.TestCase):
    def test_official_wording_is_kept(self):
        rec = {"official_url": "https://www.nitori-net.jp/ec/notices/info261109/", "leak_word": verify.leak_word("最大3,762万件が外部に流出した可能性")}
        self.assertIn("個人情報が流出した可能性があると発表しました", templates.flash("ニトリ", rec))
        rec["leak_word"] = verify.leak_word("個人情報の漏えい・流出について")
        self.assertIn("個人情報が漏えいした可能性があると発表しました", templates.flash("ニトリ", rec))


if __name__ == "__main__":
    unittest.main()
