"""運営者の確認待ち（pipeline/review.py）と、検索の上限の調整。"""
from datetime import timedelta
from unittest import mock

from pipeline import common, official, review, templates, verify
from tests.test_official import Base, Pages, T

SERVICES = {"shop": {"name": "サンプル通販", "domains": ["sample-shop.co.jp"], "keywords": ["サンプル通販"],
                     "news_pages": ["https://www.sample-shop.co.jp/news/"]}}
NHK = "https://www3.nhk.or.jp/news/html/20261210/k1.html"
ASAHI = "https://www.asahi.com/articles/A1.html"
YOMIURI_KYODO = "https://www.yomiuri.co.jp/national/1/"
KYODO = "https://www.47news.jp/1.html"
BLOG = "https://example-blog.jp/1"
BODY = ("<p>サンプル通販は、不正アクセスで約120万件の会員情報が流出した可能性があると発表した。"
        "対象の会員には、おわびとして500円分のQUOカードを送付する。申請は不要という。被害額は約3億円。</p>") * 2


def pages(extra=None):
    p = {NHK: BODY, ASAHI: BODY, YOMIURI_KYODO: BODY + "（共同）", KYODO: BODY + "（共同）", BLOG: BODY}
    p.update(extra or {})
    return Pages(p)


class PressTest(Base):
    def test_outlets_and_syndication(self):
        self.assertEqual(review.outlet_of(NHK), "NHK")
        self.assertEqual(review.outlet_of("https://xtech.nikkei.com/a"), "日経クロステック")   # 長いドメインから
        self.assertEqual(review.outlet_of(YOMIURI_KYODO, "…という。（共同）"), "共同通信")   # 転載は配信元
        self.assertIsNone(review.outlet_of(BLOG))

    def test_money_and_count_from_press(self):
        self.assertEqual([v for v, _ in review.money_in("おわびとして500円分のQUOカードを送付する。被害額は約3億円の見舞い。")], [500])   # 被害額は拾わない
        self.assertEqual(review.count_in(BODY), 1_200_000)

    def test_two_outlets_needed_and_same_wire_counts_once(self):
        two_wire = review.read_press(pages(), [YOMIURI_KYODO, KYODO, BLOG])
        self.assertEqual(review.press_amount(two_wire)[0], None)                       # 共同の転載2件＋ブログ＝1社
        ok = review.read_press(pages(), [NHK, KYODO, ASAHI])
        amount, picked = review.press_amount(ok)
        self.assertEqual(amount, 500)
        self.assertEqual(len(picked), 2)


    def test_search_skips_domains_the_search_tool_refuses(self):
        seen = []

        def call(model, system, user, purpose, max_tokens, tools, effort):
            seen.append(tools[0]["allowed_domains"])
            if len(seen) == 1:
                raise RuntimeError("HTTP 400：The following domains are not accessible to our user agent: ['security-next.com']")
            return {"content": []}
        with mock.patch("pipeline.ai.searches_left", return_value=10):
            self.assertEqual(review.search_press("サンプル通販", call=call), ([], {}))
        self.assertEqual(len(seen), 2)
        self.assertNotIn("nhk.or.jp", seen[0])                                       # 断っているドメインは初めから使わない
        self.assertIn("security-next.com", seen[0])
        self.assertNotIn("security-next.com", seen[1])                               # 返事で断られたドメインを外して1回だけやり直す


    def test_split_amounts_are_not_proposed(self):
        p = lambda o, yen: {"outlet": o, "url": f"https://{o}/", "yen": yen}
        self.assertEqual(review.press_amount([p("日本経済新聞", [3000]), p("Impress", [5000, 2000])])[0], None)   # 額が分かれている
        self.assertEqual(review.press_amount([p("A", [3000]), p("B", [3000, 2000]), p("C", [2000])])[0], None)   # 同数
        self.assertEqual(review.press_amount([p("A", [3000]), p("B", [3000, 2000]), p("C", [3000])])[0], 3000)
        self.assertEqual(review.press_amounts_note([p("日本経済新聞", [3000]), p("Impress", [5000, 2000])]), "日本経済新聞 3,000円・Impress 5,000円／2,000円")


class CandidateTest(Base):
    def case(self, urls):
        return official.add_pending("株式会社サンプル通販", press_urls=urls, reason="blocked", t=T)

    def test_press_case_becomes_a_review_with_list_url(self):
        self.case([NHK, ASAHI])
        review.scan_cases(pages(), T)
        put = []
        with mock.patch.object(review, "put", side_effect=put.append):
            made = review.find_new(pages(), SERVICES, {}, T)
        self.assertEqual(len(made), 1)
        p = put[0]
        self.assertEqual((p["type"], p["service_ids"], p["proposal"]["amount_yen"]), ("press", ["shop"], 500))
        self.assertEqual((p["official_url"], p["proposal"]["url_kind"]), ("https://www.sample-shop.co.jp/news/", "list"))
        self.assertEqual(len(p["proposal"]["press"]), 2)
        with mock.patch.object(review, "put", side_effect=put.append):
            self.assertEqual(review.find_new(pages(), SERVICES, {}, T), [])           # 同じ事案は2回作らない

    def test_one_outlet_is_not_enough(self):
        self.case([NHK, BLOG])
        with mock.patch.object(review, "search_press", return_value=([], {})) as s:
            review.scan_cases(pages(), T)
        s.assert_called_once()                                                        # 2社に満たない：報道を検索する
        with mock.patch.object(review, "put") as put:
            self.assertEqual(review.find_new(pages(), SERVICES, {}, T), [])
            put.assert_not_called()

    def test_official_comp_without_amount_goes_to_operator_after_first_reread(self):
        inc = {"id": "shop-1", "service_id": "shop", "url": "https://www.sample-shop.co.jp/news/1", "status": "tracking",
               "record": {"has_compensation": True, "compensation_status": "あり", "amount_yen": None, "amount_text": "現金"},
               "money_since": T.isoformat(), "money_retry": [(T + timedelta(hours=h)).isoformat() for h in (1, 2, 6)]}
        with mock.patch.object(review, "put") as put, mock.patch.object(review, "search_press", return_value=([], {})):
            self.assertEqual(review.find_new(pages(), SERVICES, {"shop-1": inc}, T + timedelta(minutes=59)), [])   # 最初の読み直しの前
            self.assertEqual(len(review.find_new(pages(), SERVICES, {"shop-1": inc}, T + timedelta(hours=1))), 1)  # 残りの読み直しを待たない
        p = put.call_args[0][0]
        self.assertEqual((p["type"], p["official_url"], p["proposal"]["url_kind"]), ("amount", inc["url"], "notice"))
        self.assertEqual((p["proposal"]["amount_yen"], p["proposal"]["press"]), (None, []))       # 報道が0件でも届ける

    def test_lead_articles_and_searched_press_are_recorded(self):
        blocked = "https://www.security-next.com/180000"
        inc = {"id": "shop-1", "service_id": "shop", "url": "https://www.sample-shop.co.jp/news/1", "status": "tracking",
               "record": {"has_compensation": True, "compensation_status": "あり", "amount_yen": None, "amount_text": "現金"},
               "money_since": T.isoformat(), "press_urls": [NHK, BLOG]}
        cited = {blocked: "サンプル通販は、対象の会員に、おわびとして500円分のQUOカードを送付する。"}
        with mock.patch.object(review, "search_press", return_value=([blocked], cited)) as s:
            p = review.proposal_for_incident(pages(), inc, SERVICES, {"shop-1": inc}, t=T + timedelta(hours=1))
        s.assert_called_once()                                                        # NHK の1社だけ：報道を検索
        self.assertEqual(p["proposal"]["amount_yen"], 500)
        self.assertEqual(p["proposal"]["amount_text"], "500円分のQUOカード")
        self.assertEqual([x["outlet"] for x in p["proposal"]["press"]], ["NHK", "Security NEXT"])   # 読めないページは検索の引用で
        self.assertIn(blocked, inc["press_urls"])
        self.assertEqual(sorted(x["outlet"] for x in inc["press"]), ["NHK", "Security NEXT"])
        self.assertEqual(sum(inc["searches"].values()), 1)                            # 検索の回数に数える

    def test_new_outlets(self):
        self.assertEqual(review.outlet_of("https://scan.netsecurity.ne.jp/article/2026/12/01/1.html"), "ScanNetSecurity")
        self.assertEqual(review.outlet_of("https://internet.watch.impress.co.jp/docs/news/1.html"), "Impress（INTERNET Watch など）")
        self.assertEqual(review.outlet_of("https://www.nikkei.com/article/1/"), "日本経済新聞")
        self.assertEqual(review.amount_phrase("おわびとして1,000円相当のポイントを付与する", 1000), "1,000円相当のポイント")


class SyncTest(Base):
    def test_items_not_on_the_card_are_not_sent(self):
        inc = {"id": "shop-1", "service_id": "shop", "url": "https://www.sample-shop.co.jp/news/1", "status": "tracking",
               "record": {"has_compensation": True, "compensation_status": "あり", "amount_yen": None, "official_url": "https://www.sample-shop.co.jp/news/1",
                          "steps": ["会員ページで申請する"], "application_url": "https://www.sample-shop.co.jp/apply"}}
        r = self.row("ok", type="amount", incident_id="shop-1", values={"amount_yen": 500, "official_url": "https://www.sample-shop.co.jp/news/1"})
        _, sent = self.run_sync([r], {"shop-1": inc})
        (args, kw), = sent
        self.assertNotIn("会員ページで申請する", args[3])
        self.assertNotIn("/apply", args[3])
        self.assertEqual(inc["record"]["amount_yen"], 500)
        self.assertEqual(inc["record"]["steps"], ["会員ページで申請する"])                # 記録は残す（送らないだけ）

    def test_banned_words_are_not_sent(self):
        r = self.row("ok", values={"amount_yen": 500, "official_url": "https://www.sample-shop.co.jp/news/", "amount_text": "必ずもらえる500円"})
        with mock.patch.object(review.outbound, "notify_operator") as note:
            calls, sent = self.run_sync([r], {})
        self.assertEqual(sent, [])
        note.assert_called_once()
        self.assertEqual(calls[-1][2]["status"], "canceled")

    def row(self, status, **kw):
        r = {"id": "rv-1", "type": "press", "incident_id": "shop-press-x", "company": "サンプル通販", "service_ids": ["shop"],
             "status": status, "test": 0, "created_at": T.isoformat(), "notified_at": T.isoformat(), "notify_count": 1, "interim_at": None,
             "proposal": {"amount_yen": 500, "domains": ["sample-shop.co.jp"], "who": "報道の対象の文", "procedure": "申請は不要という"},
             "values": {"amount_yen": 500, "official_url": "https://www.sample-shop.co.jp/news/", "who": "報道の対象の文",
                        "procedure": "申請は不要という", "amount_text": "報道の文"}}
        r.update(kw)
        return r

    def run_sync(self, rows, incidents, t=T):
        calls, sent = [], []
        def worker(method, path, body=None):
            calls.append((method, path, body))
            return {"reviews": rows} if method == "GET" else {}
        with mock.patch.object(review, "_worker", side_effect=worker), mock.patch("pipeline.outbound.deliver", side_effect=lambda *a, **k: sent.append((a, k))):
            review.sync(SERVICES, incidents, t)
        return calls, sent

    def pending_with_review(self):
        official.add_pending("サンプル通販", t=T)
        store = common.load_json(official.spath(official.PENDING), {})
        next(iter(store.values()))["review"] = "rv-1"
        common.save_json(official.spath(official.PENDING), store)

    def test_ok_sends_everything_on_the_card_and_records_operator(self):
        self.pending_with_review()
        incidents = {}
        calls, sent = self.run_sync([self.row("ok")], incidents)
        (args, kw), = sent
        self.assertEqual(kw["kind"], "followup_compensation")
        self.assertIs(kw["review_pending"], False)
        rec = kw["record"]
        self.assertEqual((rec["amount_yen"], rec["amount_text"], rec["verified_by"]), (500, "報道の文", verify.METHOD_OPERATOR))
        self.assertEqual((rec["eligibility"], rec["user_action"], rec["application_required"]), ("報道の対象の文", "申請は不要という", False))
        free, paid = args[2], args[3]
        for text in (free, paid):
            self.assertIn("公表額（1人あたり・会社の発表）：報道の文", text)                # 無料の人にも公表額
        self.assertIn("報道の対象の文", paid)                                          # カードの対象・手続きも送る
        self.assertNotIn("報道の対象の文", free)                                       # 無料は公表額・期限・公式URL
        self.assertIn(("POST", "/api/reviews/done", {"id": "rv-1", "status": "sent", "incident_id": "shop-press-x"}), calls)
        inc = incidents["shop-press-x"]
        self.assertEqual(inc["operator_checked"]["by"], verify.METHOD_OPERATOR)
        self.assertEqual(inc["reread_after"], "9999")                               # 一覧のURLは本文として見張らない
        self.assertEqual(next(iter(common.load_json(official.spath(official.PENDING), {}).values()))["status"], "confirmed")
        # 送ったあと止まって同じ確認がもう一度来ても、2回は送らない
        _, again = self.run_sync([self.row("ok")], incidents)
        self.assertEqual(again, [])

    def test_bad_url_or_test_is_never_sent(self):
        bad = self.row("edit", values={"amount_yen": 500, "official_url": "https://evil.example.com/"})
        calls, sent = self.run_sync([bad], {})
        self.assertEqual(sent, [])
        self.assertIn(("POST", "/api/reviews/done", {"id": "rv-1", "status": "canceled", "incident_id": "shop-press-x"}), calls)
        calls, sent = self.run_sync([self.row("ok", test=1)], {})
        self.assertEqual(sent, [])
        self.assertEqual(calls[-1][2]["status"], "test_done")

    def test_edit_uses_operator_values(self):
        r = self.row("edit", values={"amount_yen": 1000, "amount_text": "1,000円分の電子マネー", "official_url": "https://www.sample-shop.co.jp/news/9",
                                     "who": "2026年11月時点の会員", "procedure": "申請は不要", "deadline": "2027-01-31"})
        _, sent = self.run_sync([r], {})
        rec = sent[0][1]["record"]
        self.assertEqual((rec["amount_yen"], rec["amount_text"], rec["application_required"], rec["deadline"], rec["eligibility"]),
                         (1000, "1,000円分の電子マネー", False, "2027-01-31", "2026年11月時点の会員"))

    def test_after_24h_one_interim_without_amount_then_renotify(self):
        self.pending_with_review()
        incidents = {}
        late = T + timedelta(hours=25)
        calls, sent = self.run_sync([self.row("open")], incidents, late)
        (args, kw), = sent
        self.assertEqual(kw["kind"], "press_notice")
        self.assertIs(kw["review_pending"], True)
        self.assertEqual(args[2], templates.press_reported("サンプル通販", "https://www.sample-shop.co.jp/news/"))
        self.assertNotIn("500", args[2])
        self.assertIn(("POST", "/api/reviews", {"id": "rv-1", "renotify": True}), calls)
        _, again = self.run_sync([self.row("open")], incidents, late)
        self.assertEqual(again, [])                                                  # 金額なしの案内は1回だけ

    def test_canceled_when_confirmed_automatically(self):
        calls, sent = self.run_sync([self.row("open")], {})                          # 確認中の事案がもうない
        self.assertEqual(calls[-1][2], {"id": "rv-1", "status": "canceled"})
        inc = {"id": "shop-1", "service_id": "shop", "record": {"amount_yen": 500}}
        calls, _ = self.run_sync([self.row("open", type="amount", incident_id="shop-1")], {"shop-1": inc})
        self.assertEqual(calls[-1][2]["status"], "canceled")

    def test_reread_keeps_operator_amount(self):
        from pipeline import run
        inc = {"operator_checked": {"at": "x"}, "record": {"amount_yen": 500, "compensation_status": "あり"}}
        new = run.keep_operator_money(inc, {"amount_yen": None, "compensation_status": "不明"})
        self.assertEqual(run.follow_up_conditions(inc["record"], new), [])          # 読めないだけで訂正を送らない


class SearchCapTest(Base):
    def test_big_cases_get_four_searches_for_seven_days(self):
        case = {"first_seen": T.isoformat()}
        self.assertEqual(official.search_cap(case, T), 2)
        self.assertEqual(official.search_cap({**case, "affected_count": 1_000_000}, T), 4)
        self.assertEqual(official.search_cap({**case, "press_money": True}, T + timedelta(days=6)), 4)
        self.assertEqual(official.search_cap({**case, "press_money": True}, T + timedelta(days=7)), 2)
        c = {**case, "press_money": True}
        for _ in range(4):
            self.assertTrue(official.search_allowed(c, T))
            official.count_search(c, T)
        self.assertFalse(official.search_allowed(c, T))


class TemplateTest(Base):
    def test_interim_text(self):
        t = templates.press_reported("サンプル通販", "https://www.sample-shop.co.jp/")
        self.assertEqual(templates.lint(t), [])
        self.assertTrue(t.startswith("サンプル通販が見舞金・補償について発表したと報じられています。金額や手続きは公式サイトでご確認ください"))
