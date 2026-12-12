import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from pipeline import ai, common, run, verify
from tests.test_verify import SOURCE

SERVICES = {"example": {"name": "サービスA", "category": "その他", "keywords": ["サービスA"],
                        "domains": ["example.co.jp"], "rss": [], "news_pages": []}}
URL = "https://www.example.co.jp/news/1"
LEAK_SOURCE = """不正アクセスによる個人情報漏えいに関するお詫び
株式会社エグザンプルは、不正アクセスにより、お客様の個人情報約12万件が流出した可能性があることを確認しました。
流出した可能性がある情報：氏名、住所、電話番号、メールアドレス
お詫びの対応については現在検討しております。
"""
# 2回目の読み取り（小さいモデル）が SOURCE から返すはずの値
CHECK_OK = {"status": "あり", "amount_yen": 500, "application_required": True, "deadline": "2027-01-31"}
CHECK_LEAK = {"status": "検討中", "amount_yen": None, "application_required": None, "deadline": None}


def raw(**over):
    """読み取り（extract）の生の出力。SOURCE（見舞金あり）に合わせた根拠つき。"""
    r = {
        "company": None, "service_names": [], "announced_at": None, "report_no": None, "affected_count": None,
        "leaked_items": [], "leak_certainty": "不明", "who_is_affected": "2026年10月1日時点で会員登録されていたお客様",
        "compensation": {"status": "あり", "amount_yen": 500, "form": "500円分のQUOカード"},
        "application_required": True, "application_url": "https://www.example.co.jp/owabi/apply",
        "deadline": "2027-01-31", "how_notified": None, "scam_warning": None,
        "payout_method": "", "user_action": "", "notify_method": "", "payout_schedule": "",
        "steps": [], "needed": [], "via_vendor": "", "affected_companies": [], "is_vendor": False, "retracted": False,
        "evidence": {"company": None, "service_names": None, "announced_at": None, "report_no": None, "affected_count": None,
                     "leaked_items": None, "who_is_affected": "対象：2026年10月1日時点で会員登録されていたお客様",
                     "compensation": "お詫びとして500円分のQUOカードをお送りします", "application_required": "申請はこちら",
                     "application_url": "https://www.example.co.jp/owabi/apply", "deadline": "申請期限：2027年1月31日",
                     "how_notified": None, "scam_warning": None, "steps": None, "needed": None},
    }
    for k, v in over.items():
        if k.startswith("ev_"):
            r["evidence"][k[3:]] = v
        else:
            r[k] = v
    return r


def leak_raw(**over):
    r = raw(company="株式会社エグザンプル", affected_count=120000, leaked_items=["氏名", "住所", "電話番号", "メールアドレス"],
            leak_certainty="可能性", who_is_affected=None, compensation={"status": "検討中", "amount_yen": None, "form": None},
            application_required=None, application_url=None, deadline=None)
    r["evidence"].update(company="株式会社エグザンプル", affected_count="個人情報約12万件が流出", leak_certainty="流出した可能性がある",
                         leaked_items="氏名、住所、電話番号、メールアドレス", who_is_affected=None,
                         compensation="お詫びの対応については現在検討しております", application_required=None,
                         application_url=None, deadline=None)
    r.update(over)
    return r


def reading(r, chk):
    """extract.read と extract.check を差し替える。"""
    return [mock.patch("pipeline.extract.read", return_value=r), mock.patch("pipeline.extract.check", return_value=chk)]


class Base(unittest.TestCase):
    page = SOURCE

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "data").mkdir()
        (root / "data" / "services.json").write_text(json.dumps(SERVICES, ensure_ascii=False), encoding="utf-8")
        self.sent = []
        self.patches = [
            mock.patch.object(common, "DATA", root / "data"),
            mock.patch.object(common, "STATE", root / "state"),
            mock.patch.object(common, "DOCS", root / "docs"),
            mock.patch.object(run, "STATE", root / "state"),
            mock.patch("pipeline.archive.DOCS", root / "docs"),
            mock.patch("pipeline.run.discover"),
            mock.patch("pipeline.run.confirm", return_value=[]),
            mock.patch("pipeline.run.collect", return_value=[{"service_id": "example", "url": URL, "title": "お詫び"}]),
            mock.patch("pipeline.run.fetch_text", side_effect=lambda url: self.page),
            mock.patch("pipeline.outbound.deliver", side_effect=lambda *a, **k: self.sent.append((a, k))),
            mock.patch("pipeline.outbound.post_x"),
            mock.patch("pipeline.outbound.notify_operator"),
            mock.patch("pipeline.stops.report"),
        ]
        for p in self.patches:
            p.start()
        self.root = root

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def run_with(self, *patches):
        for p in patches:
            p.start()
        try:
            run.main()
        finally:
            for p in patches:
                p.stop()

    def state(self):
        return json.loads((self.root / "state" / "incidents.json").read_text(encoding="utf-8"))

    def save(self, st):
        (self.root / "state" / "incidents.json").write_text(json.dumps(st), encoding="utf-8")

    def kinds(self):
        return [k["kind"] for _, k in self.sent if k["kind"] != "touch"]


class FlashTest(Base):
    def test_confirmed_money_sends_flash_with_facts_and_archive(self):
        self.run_with(*reading(raw(), CHECK_OK))
        inc = list(self.state().values())[0]
        self.assertEqual(inc["status"], "tracking")
        self.assertFalse(inc["money_pending"])
        self.assertEqual(self.kinds(), ["flash"])
        args, kw = self.sent[0]
        self.assertIn("【漏えいの公式発表】", args[2])
        self.assertIn("続報（見舞金・補償・申請期限など）", args[2])
        self.assertNotIn("確認中", args[2])
        self.assertTrue(kw["big"])                                  # 見舞金あり：登録していない人にも聞く
        self.assertIn("使っていますか", kw["ask_text"])
        self.assertNotIn("対象者ですか", kw["ask_text"])
        self.assertIn("サービスAからの案内でご確認ください", kw["answer_text"])
        self.assertIn("サービスAからの案内でご確認ください", kw["unsure_text"])
        self.assertEqual(kw["service_ids"], ["example"])
        self.assertEqual(kw["evidence"]["url"], URL)                # 証拠（A の8）
        self.assertTrue(kw["evidence"]["page_hash"])
        self.assertIn("compensation", kw["evidence"]["quotes"])
        self.assertTrue((self.root / "docs" / "incidents" / f"{inc['id']}.html").exists())

    def test_possible_leak_is_not_written_as_a_fact(self):
        self.page = LEAK_SOURCE
        self.run_with(*reading(leak_raw(), CHECK_LEAK))
        args, kw = self.sent[0]
        self.assertIn("株式会社エグザンプルが、不正アクセスにより個人情報が漏えいした可能性があると発表しました"
                      "（公表件数：約12万件／漏えいした情報：氏名・住所・電話番号など）", args[2])
        self.assertNotIn("漏えいしたと発表", args[2])
        self.assertTrue(kw["big"])
        inc = list(self.state().values())[0]
        self.assertEqual(inc["record"]["compensation_status"], "検討中")
        self.assertEqual(run.tier(inc, date.fromisoformat(inc["published"]) + timedelta(days=90)), "hot")   # 検討中は決まるまで hot

    def test_confirmed_leak_wording(self):
        self.page = LEAK_SOURCE.replace("流出した可能性があることを確認しました", "流出したことを確認しました")
        r = leak_raw(leak_certainty="漏えい")
        r["evidence"]["leak_certainty"] = "流出したことを確認しました"
        self.run_with(*reading(r, CHECK_LEAK))
        self.assertIn("個人情報が漏えいしたと発表しました", self.sent[0][0][2])

    def test_small_leak_is_not_big(self):
        self.page = LEAK_SOURCE.replace("約12万件", "約300件")
        r = leak_raw(affected_count=300)
        r["evidence"]["affected_count"] = "個人情報約300件が流出"
        self.run_with(*reading(r, CHECK_LEAK))
        self.assertFalse(self.sent[0][1]["big"])
        self.assertEqual(self.sent[0][1]["ask_text"], "")

    def test_money_mismatch_sends_facts_now_and_confirms_later(self):
        """D の4：小さいモデルの読み取りと金額が合わない → 確認中として事実だけすぐ送り、あとで自動で読み直す（承認は待たない）。"""
        self.run_with(*reading(raw(), {**CHECK_OK, "amount_yen": 1000}))
        args, kw = self.sent[0]
        self.assertEqual(kw["kind"], "flash")
        self.assertIn(verify.PENDING_NOTE, args[2])
        self.assertNotIn("500", args[2])
        inc = list(self.state().values())[0]
        self.assertTrue(inc["money_pending"])
        self.assertEqual(len(inc["money_retry"]), 3)               # 30分後・2時間後・6時間後
        self.assertEqual(inc["record"]["compensation_status"], "確認中")
        self.sent.clear()
        st = self.state()
        for v in st.values():
            v["money_retry"] = [(common.now() - timedelta(minutes=1)).isoformat()]
            v["last_check"] = (common.now() - timedelta(minutes=40)).isoformat()
        self.save(st)
        self.run_with(mock.patch("pipeline.run.collect", return_value=[]), *reading(raw(), CHECK_OK))
        self.assertEqual(self.kinds(), ["followup_compensation"])
        self.assertIn("確認できました", self.sent[0][0][3])
        inc = list(self.state().values())[0]
        self.assertFalse(inc["money_pending"])
        self.assertEqual(inc["record"]["amount_yen"], 500)

    def test_quote_missing_for_money_is_pending(self):
        r = raw(ev_compensation="お詫びとして1,000円分のQUOカードをお送りします")   # ページにない引用
        self.run_with(*reading(r, CHECK_OK))
        self.assertIn(verify.PENDING_NOTE, self.sent[0][0][2])

    def test_over_budget_sends_facts_without_ai(self):
        """D の5：上限に達しても、速報の事実部分（公式リンク）は AI なしで送る。金額は出さない。"""
        self.run_with(mock.patch("pipeline.extract.read", side_effect=ai.OverBudget("read")),
                      mock.patch("pipeline.extract.check", side_effect=AssertionError("呼ばない")))
        args, kw = self.sent[0]
        self.assertEqual(kw["kind"], "flash")
        self.assertIn("漏えいした可能性があると発表しました", args[2])
        self.assertIn(verify.PENDING_NOTE, args[2])
        self.assertIn(URL, args[2])
        self.assertTrue(list(self.state().values())[0]["money_pending"])

    def test_vendor_announcement_is_watched_but_not_sent(self):
        r = leak_raw(is_vendor=True, affected_companies=["サービスA"])
        self.page = LEAK_SOURCE
        self.run_with(*reading(r, CHECK_LEAK))
        self.assertEqual(self.sent, [])
        inc = list(self.state().values())[0]
        self.assertTrue(inc["vendor"])
        self.assertEqual(run.tier(inc, common.now().date() + timedelta(days=100)), "hot")   # 影響先を調査中は hot


class VendorAndBrandTest(Base):
    def test_company_announcement_via_vendor_is_linked_and_worded_officially(self):
        vendor = {"id": "v1", "service_id": "example", "url": "https://www.example.co.jp/v", "vendor": True, "affected": [],
                  "status": "tracking", "published": common.now().date().isoformat(),
                  "record": {"company": "配信ツール株式会社", "service_names": ["配信ツールX"]}, "last_check": common.now().isoformat()}
        inc = {"id": "c1", "service_id": "example", "url": URL, "title": "お詫び", "published": common.now().date().isoformat()}
        self.page = LEAK_SOURCE
        r = leak_raw(via_vendor="配信ツールX")
        r["evidence"]["via_vendor"] = "不正アクセスにより"
        incidents = {"v1": vendor, "c1": inc}
        patches = reading(r, CHECK_LEAK)
        for p in patches:
            p.start()
        try:
            run.process_new(inc, SERVICES, incidents=incidents)
        finally:
            for p in patches:
                p.stop()
        self.assertEqual(vendor["affected"], ["example"])
        self.assertEqual(inc["vendor_id"], "v1")
        self.assertIn("利用していた外部サービス（配信ツールX）への不正アクセスにより", self.sent[0][0][2])

    def test_group_announcement_reaches_the_named_brand(self):
        services = {"ly": {"name": "Yahoo! JAPAN", "group": "LINEヤフー", "keywords": ["ヤフー"], "domains": ["example.co.jp"]},
                    "line": {"name": "LINE", "group": "LINEヤフー", "keywords": ["LINE"], "domains": ["line.me"]},
                    "pp": {"name": "PayPay", "group": "LINEヤフー", "keywords": ["PayPay"], "domains": ["paypay.ne.jp"]}}
        inc = {"id": "g", "service_id": "ly", "title": "「LINE」の一部情報について"}
        self.assertEqual(run.related_services(inc, {"service_names": ["LINE"]}, services), ["ly", "line"])
        from pipeline import confirm
        self.assertEqual(set(confirm.match_services("LINEヤフー株式会社", services)), {"ly", "line", "pp"})
        self.assertEqual(confirm.match_services("ヤフー株式会社", {"ly": {**services["ly"], "former_names": ["ヤフー株式会社"]}}), ["ly"])


class EvidenceTest(unittest.TestCase):
    def test_fields_without_real_evidence_are_emptied(self):
        r = raw(affected_count=50000, ev_affected_count="約5万件のお客様情報",        # ページにない引用
                ev_deadline="申請期限：2027年2月28日")                                  # ページにない引用
        rec = verify.finalize(r, SOURCE, "example", URL)
        self.assertIsNone(rec["affected_count"])
        self.assertIsNone(rec["deadline"])
        self.assertEqual(set(rec["unknown"]), {"affected_count", "deadline"})
        self.assertEqual(rec["amount_yen"], 500)                                       # 根拠がある項目は残る

    def test_value_must_match_its_quote(self):
        rec = verify.finalize(raw(deadline="2027-03-31"), SOURCE, "example", URL)       # 引用は1月31日
        self.assertIsNone(rec["deadline"])
        rec = verify.finalize(raw(compensation={"status": "あり", "amount_yen": 5000, "form": "QUOカード"}), SOURCE, "example", URL)
        self.assertEqual(rec["compensation_status"], "不明")
        self.assertFalse(rec["has_compensation"])

    def test_number_forms(self):
        self.assertTrue(verify.number_in("約12万件", 120000))
        self.assertTrue(verify.number_in("123,456件", 123456))
        self.assertTrue(verify.number_in("1万2千件", 12000))
        self.assertFalse(verify.number_in("約1万件", 120000))


class FollowUpTest(unittest.TestCase):
    """続報は5つの条件のときだけ（見舞金の発表・申請開始・対象者の変更や訂正・詐欺の注意喚起。期限前は remind）。"""

    def rec(self, **over):
        base = verify.finalize(raw(), SOURCE, "example", URL)
        base.update(over)
        return base

    def test_conditions(self):
        no_comp = self.rec(has_compensation=False, compensation_status="検討中", amount_yen=None, application_url=None,
                           application_required=None, deadline=None)
        self.assertEqual(run.follow_up_conditions(no_comp, self.rec()), ["compensation"])
        self.assertEqual(run.follow_up_conditions(self.rec(application_url=None, application_required=None), self.rec()), ["application"])
        self.assertEqual(run.follow_up_conditions(self.rec(), self.rec(deadline="2027-02-28")), ["correction"])
        self.assertEqual(run.follow_up_conditions(self.rec(), self.rec(who_is_affected="全会員")), ["eligibility"])
        self.assertEqual(run.follow_up_conditions(self.rec(), self.rec(scam_warning="不審なメールにご注意ください")), ["scam"])

    def test_other_changes_do_not_send(self):
        self.assertEqual(run.follow_up_conditions(self.rec(), self.rec(how_notified="メールで連絡します",
                                                                       report_no="第2報", affected_count=10)), [])
        self.assertEqual(run.follow_up_conditions(self.rec(), self.rec()), [])

class WatchTest(Base):
    def setUp(self):
        super().setUp()
        self.run_with(*reading(raw(), CHECK_OK))
        self.sent.clear()

    def age(self, minutes):
        st = self.state()
        for v in st.values():
            v["last_check"] = (common.now() - timedelta(minutes=minutes)).isoformat()
        self.save(st)

    def test_unchanged_page_uses_no_ai(self):
        self.age(40)
        self.run_with(mock.patch("pipeline.run.collect", return_value=[]),
                      mock.patch("pipeline.extract.judge_change", side_effect=AssertionError("呼ばない")))
        self.assertEqual(self.sent, [])

    def test_change_without_money_words_uses_no_ai_and_only_touches(self):
        """D の3：増えた文に見舞金・補償・申請などの言葉がなければ AI を使わず、受付中の更新日だけ変える。"""
        self.age(40)
        self.page = SOURCE + "\n調査の進み具合は次のとおりです。"
        self.run_with(mock.patch("pipeline.run.collect", return_value=[]),
                      mock.patch("pipeline.extract.judge_change", side_effect=AssertionError("呼ばない")),
                      mock.patch("pipeline.extract.read_diff", side_effect=AssertionError("読み直さない")))
        self.assertEqual([k["kind"] for _, k in self.sent], ["touch"])
        self.assertTrue(self.sent[0][1]["silent"])

    def test_meaningless_money_word_change_only_asks_small_model(self):
        self.age(40)
        self.page = SOURCE + "\n申請についてのお問い合わせ窓口の時間を変更しました。"
        self.run_with(mock.patch("pipeline.run.collect", return_value=[]),
                      mock.patch("pipeline.extract.judge_change", return_value={"meaningful": False, "kinds": ["other"]}),
                      mock.patch("pipeline.extract.read_diff", side_effect=AssertionError("読み直さない")))
        self.assertEqual(self.kinds(), [])

    def test_scam_warning_reads_only_the_diff_and_sends_follow_up(self):
        self.age(40)
        line = "申請を装った、弊社をかたる不審なメールにご注意ください。"
        self.page = SOURCE + "\n" + line
        new = {k: (v if not isinstance(v, (list, dict)) else type(v)()) for k, v in raw().items()}
        new.update(compensation={"status": "不明", "amount_yen": None, "form": None}, scam_warning=line, leak_certainty="不明",
                   application_required=None, evidence={"scam_warning": line})
        rd = mock.patch("pipeline.extract.read_diff", return_value=new)
        self.run_with(mock.patch("pipeline.run.collect", return_value=[]),
                      mock.patch("pipeline.extract.judge_change", return_value={"meaningful": True, "kinds": ["scam"]}),
                      rd, mock.patch("pipeline.extract.check", return_value={"status": "不明", "amount_yen": None,
                                                                              "application_required": None, "deadline": None}))
        self.assertEqual(self.kinds(), ["followup_scam"])
        rec = list(self.state().values())[0]["record"]
        self.assertEqual(rec["amount_yen"], 500)                   # 前に確認した金額は残る
        self.assertEqual(rec["scam_warning"], line)

    def test_cold_change_goes_to_batch(self):
        st = self.state()
        for v in st.values():
            v["published"] = (common.now().date() - timedelta(days=400)).isoformat()
            v["record"]["deadline"] = None
            v["record"]["application_required"] = None
            v["last_check"] = (common.now() - timedelta(days=8)).isoformat()
        self.save(st)
        self.page = SOURCE + "\n対象の方の条件を見直しました。"
        with mock.patch("pipeline.ai.batch_submit", return_value="batch-1") as bs:
            self.run_with(mock.patch("pipeline.run.collect", return_value=[]),
                          mock.patch("pipeline.extract.judge_change", return_value={"meaningful": True, "kinds": ["eligibility"]}),
                          mock.patch("pipeline.extract.read_diff", side_effect=AssertionError("すぐには読まない")))
        self.assertEqual(len(bs.call_args.args[0]), 2)
        self.assertEqual(list(self.state().values())[0]["batch"]["id"], "batch-1")

    def test_hot_is_checked_every_run_and_normal_daily(self):
        inc = list(self.state().values())[0]
        today = common.now().date()
        inc["record"].update(deadline=None, application_required=None, compensation_status="なし", has_compensation=False)
        inc["published"] = (today - timedelta(days=10)).isoformat()
        self.assertEqual(run.tier(inc, today), "hot")
        inc["published"] = (today - timedelta(days=60)).isoformat()
        self.assertEqual(run.tier(inc, today), "normal")
        inc["published"] = (today - timedelta(days=200)).isoformat()
        self.assertEqual(run.tier(inc, today), "cold")
        inc["record"]["deadline"] = (today - timedelta(days=1)).isoformat()
        self.assertEqual(run.tier(inc, today), "ended")


class RemindTest(Base):
    def test_free_reminder_once_three_days_before(self):
        deadline = (common.now().date() + timedelta(days=3)).isoformat()
        inc = {"id": "x", "service_id": "example", "record": verify.finalize(raw(deadline=deadline), SOURCE, "example", URL)}
        inc["record"]["deadline"] = deadline
        run.remind(inc, SERVICES)
        run.remind(inc, SERVICES)
        self.assertEqual(self.kinds(), ["reminder_free"])
        self.assertIn("あと3日", self.sent[0][0][2])

    def test_paid_day_before_is_its_own_kind(self):
        deadline = (common.now().date() + timedelta(days=1)).isoformat()
        rec = verify.finalize(raw(), SOURCE, "example", URL)
        rec["deadline"] = deadline
        run.remind({"id": "z", "service_id": "example", "record": rec}, SERVICES)
        self.assertEqual(self.kinds(), ["reminder_eve"])

    def test_no_reminder_when_no_application_needed(self):
        deadline = (common.now().date() + timedelta(days=3)).isoformat()
        rec = verify.finalize(raw(application_required=False), SOURCE, "example", URL)
        rec["deadline"] = deadline
        run.remind({"id": "y", "service_id": "example", "record": rec}, SERVICES)
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()


class DryRunLogTest(unittest.TestCase):
    def test_dry_run_delivery_is_logged_without_error(self):
        from pipeline import outbound
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(common, "STATE", Path(tmp)), \
             mock.patch.dict("os.environ", {"DRY_RUN": "1", "DELIVER_TOKEN": "t", "WORKER_URL": "https://w.example"}):
            self.assertEqual(outbound.deliver("i1", "example", "f", "p", kind="flash", record={}, big=True), {"dry_run": True})
            line = json.loads((Path(tmp) / "log.jsonl").read_text(encoding="utf-8").splitlines()[-1])
            self.assertEqual((line["kind"], line["message_kind"]), ("deliver_dry_run", "flash"))
