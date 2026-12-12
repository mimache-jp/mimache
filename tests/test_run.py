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


def raw(**over):
    """読み取り（extract）の生の出力。SOURCE（見舞金あり）に合わせた根拠つき。"""
    r = {
        "company": None, "service_names": [], "announced_at": None, "report_no": None, "affected_count": None,
        "leaked_items": [], "who_is_affected": "2026年10月1日時点で会員登録されていたお客様",
        "compensation": {"status": "あり", "amount_yen": 500, "form": "500円分のQUOカード"},
        "application_required": True, "application_url": "https://www.example.co.jp/owabi/apply",
        "deadline": "2027-01-31", "how_notified": None, "scam_warning": None,
        "steps": [], "needed": [],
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
            who_is_affected=None, compensation={"status": "検討中", "amount_yen": None, "form": None},
            application_required=None, application_url=None, deadline=None)
    r["evidence"].update(company="株式会社エグザンプル", affected_count="個人情報約12万件が流出",
                         leaked_items="氏名、住所、電話番号、メールアドレス", who_is_affected=None,
                         compensation="お詫びの対応については現在検討しております", application_required=None,
                         application_url=None, deadline=None)
    r.update(over)
    return r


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
        ]
        for p in self.patches:
            p.start()
        self.root = root

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def state(self):
        return json.loads((self.root / "state" / "incidents.json").read_text(encoding="utf-8"))

    def kinds(self):
        return [k["kind"] for _, k in self.sent]


class FlashTest(Base):
    def test_agree_sends_flash_with_facts_and_archive(self):
        with mock.patch("pipeline.extract.read_twice", return_value=(raw(), raw())):
            run.main()
        inc = list(self.state().values())[0]
        self.assertEqual(inc["status"], "tracking")
        self.assertEqual(self.kinds(), ["flash"])
        args, kw = self.sent[0]
        self.assertIn("【漏えいの公式発表】", args[2])
        self.assertIn("続報（見舞金・補償・申請期限など）", args[2])
        self.assertTrue(kw["big"])                                  # 見舞金あり：登録していない人にも聞く
        self.assertIn("使っていますか", kw["ask_text"])
        self.assertNotIn("対象者ですか", kw["ask_text"])
        self.assertIn("サービスAからの案内でご確認ください", kw["answer_text"])
        self.assertTrue((self.root / "docs" / "incidents" / f"{inc['id']}.html").exists())

    def test_leak_flash_counts_and_big_by_count(self):
        self.page = LEAK_SOURCE
        with mock.patch("pipeline.extract.read_twice", return_value=(leak_raw(), leak_raw())):
            run.main()
        args, kw = self.sent[0]
        self.assertIn("株式会社エグザンプルが、不正アクセスによる個人情報の漏えいを発表しました（公表件数：約12万件／漏えいした情報：氏名・住所・電話番号など）", args[2])
        self.assertTrue(kw["big"])
        inc = list(self.state().values())[0]
        self.assertEqual(inc["record"]["compensation_status"], "検討中")
        self.assertEqual(run.tier(inc, date.fromisoformat(inc["published"]) + timedelta(days=90)), "hot")   # 検討中は決まるまで hot

    def test_small_leak_is_not_big(self):
        self.page = LEAK_SOURCE.replace("約12万件", "約300件")
        r = leak_raw(affected_count=300)
        r["evidence"]["affected_count"] = "個人情報約300件が流出"
        with mock.patch("pipeline.extract.read_twice", return_value=(r, dict(r))):
            run.main()
        self.assertFalse(self.sent[0][1]["big"])
        self.assertEqual(self.sent[0][1]["ask_text"], "")

    def test_disagree_retries_then_safe_notice(self):
        b = raw(application_required=False)
        with mock.patch("pipeline.extract.read_twice", return_value=(raw(), b)):
            run.main()
        self.assertEqual(list(self.state().values())[0]["status"], "retry")
        self.assertEqual(self.sent, [])
        st = self.state()
        for v in st.values():
            v["retry_after"] = "2000-01-01T00:00:00+09:00"
        (self.root / "state" / "incidents.json").write_text(json.dumps(st), encoding="utf-8")
        with mock.patch("pipeline.run.collect", return_value=[]), \
             mock.patch("pipeline.extract.read_twice", return_value=(raw(), b)), \
             mock.patch("pipeline.extract.arbitrate", return_value=raw(application_required=None)):
            run.main()
        self.assertEqual(list(self.state().values())[0]["status"], "safe")
        args, kw = self.sent[0]
        self.assertEqual(kw["kind"], "safe")
        self.assertNotIn("500", args[2])

    def test_over_budget_defers_to_next_day(self):
        with mock.patch("pipeline.extract.read_twice", side_effect=ai.OverBudget("read")):
            run.main()
        inc = list(self.state().values())[0]
        self.assertEqual(inc["status"], "deferred")
        self.assertGreater(inc["retry_after"], common.now().isoformat())
        self.assertEqual(self.sent, [])

    def test_urgent_words(self):
        self.assertTrue(run.is_urgent(SOURCE))
        self.assertFalse(run.is_urgent("不正アクセスの調査の進み具合について"))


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
        with mock.patch("pipeline.extract.read_twice", return_value=(raw(), raw())):
            run.main()
        self.sent.clear()

    def age(self, minutes):
        st = self.state()
        for v in st.values():
            v["last_check"] = (common.now() - timedelta(minutes=minutes)).isoformat()
        (self.root / "state" / "incidents.json").write_text(json.dumps(st), encoding="utf-8")

    def test_unchanged_page_uses_no_ai(self):
        self.age(40)
        with mock.patch("pipeline.run.collect", return_value=[]), \
             mock.patch("pipeline.extract.judge_change", side_effect=AssertionError("呼ばない")):
            run.main()
        self.assertEqual(self.sent, [])

    def test_meaningless_change_only_asks_small_model(self):
        self.age(40)
        self.page = SOURCE + "\n調査の進み具合は次のとおりです。"
        with mock.patch("pipeline.run.collect", return_value=[]), \
             mock.patch("pipeline.extract.judge_change", return_value={"meaningful": False, "kinds": ["other"]}) as jc, \
             mock.patch("pipeline.extract.read_twice", side_effect=AssertionError("読み直さない")):
            run.main()
        self.assertEqual(jc.call_args.args[0], ["調査の進み具合は次のとおりです。"])   # 増えた行だけを送る
        self.assertEqual(self.sent, [])

    def test_scam_warning_sends_follow_up(self):
        self.age(40)
        self.page = SOURCE + "\n弊社をかたる不審なメールにご注意ください。"
        new = raw(scam_warning="弊社をかたる不審なメールにご注意ください", ev_scam_warning="弊社をかたる不審なメールにご注意ください")
        with mock.patch("pipeline.run.collect", return_value=[]), \
             mock.patch("pipeline.extract.judge_change", return_value={"meaningful": True, "kinds": ["scam"]}), \
             mock.patch("pipeline.extract.read_twice", return_value=(new, new)):
            run.main()
        self.assertEqual(self.kinds(), ["followup_scam"])

    def test_cold_change_goes_to_batch(self):
        st = self.state()
        for v in st.values():
            v["published"] = (common.now().date() - timedelta(days=400)).isoformat()
            v["record"]["deadline"] = None
            v["record"]["application_required"] = None
            v["last_check"] = (common.now() - timedelta(days=8)).isoformat()
        (self.root / "state" / "incidents.json").write_text(json.dumps(st), encoding="utf-8")
        self.page = SOURCE + "\n対象の方の条件を見直しました。"
        with mock.patch("pipeline.run.collect", return_value=[]), \
             mock.patch("pipeline.extract.judge_change", return_value={"meaningful": True, "kinds": ["eligibility"]}), \
             mock.patch("pipeline.ai.batch_submit", return_value="batch-1") as bs, \
             mock.patch("pipeline.extract.read_twice", side_effect=AssertionError("すぐには読まない")):
            run.main()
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
