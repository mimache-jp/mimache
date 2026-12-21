"""再発防止：過去の報（古い発表日の公式ページ）と、確認済みの金額を下げる訂正は自動で送らない。おわびと訂正のひな形。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipeline import review, run, templates
from scripts import correct

FOURTH = {"announced_at": "2026-12-11", "compensation_status": "あり", "has_compensation": True,
          "amount_yen": 2000, "amount_text": "お一人あたり2,000円の現金相当", "official_url": "https://sec.example/press-4.pdf"}


def incs():
    return {"sec-4": {"id": "sec-4", "service_id": "sec", "status": "tracking", "url": FOURTH["official_url"], "record": dict(FOURTH)},
            "sec-old": {"id": "sec-old", "service_id": "sec", "status": "pending", "url": "https://sec.example/old.html"}}


class PastReportTest(unittest.TestCase):
    def test_older_announcement_of_same_company_is_past_report(self):
        i = incs()
        self.assertTrue(run.is_past_report(i["sec-old"], {"announced_at": "2026-12-04"}, i))
        self.assertFalse(run.is_past_report(i["sec-old"], {"announced_at": "2026-12-11"}, i))   # 同じ日は過去の報にしない
        self.assertFalse(run.is_past_report(i["sec-old"], {"announced_at": "2026-12-12"}, i))
        self.assertFalse(run.is_past_report(i["sec-old"], {}, i))                                 # 発表日が読めないときは決めない
        other = {"id": "x", "service_id": "other", "status": "pending"}
        self.assertFalse(run.is_past_report(other, {"announced_at": "2020-01-01"}, i))           # 別の会社とは比べない

    def test_process_new_records_past_report_only(self):
        i = incs()
        old = i["sec-old"]
        old["parent"] = {"record": i["sec-4"]["record"]}
        rec = {"announced_at": "2026-12-04", "compensation_status": "検討中", "has_compensation": False, "official_url": old["url"],
               "scam_warning": "不審なメールにご注意ください"}
        services = {"sec": {"name": "証券", "domains": ["sec.example"]}}
        with mock.patch("pipeline.run.first_text", return_value="本文"), \
                mock.patch("pipeline.run.read_and_judge", return_value={"action": "send", "record": rec, "money_ok": True}), \
                mock.patch("pipeline.run.send_follow_up") as fu, mock.patch("pipeline.run.send_flash") as fl, \
                mock.patch("pipeline.outbound.past_report") as pr:
            run.process_new(old, services, incidents=i)
        fu.assert_not_called()
        fl.assert_not_called()
        pr.assert_not_called()                     # まだ何も送っていない事案は Worker に知らせなくてよい
        self.assertEqual(old["status"], "past_report")
        self.assertTrue(old["ended"])

    def test_listed_past_report_is_removed_from_worker_once(self):
        i = incs()
        i["sec-old"].update(status="tracking", sent_kinds=["followup_correction"])
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "past.json"
            p.write_text(json.dumps({"sec-old": "同じ漏えいの過去の報"}), encoding="utf-8")
            with mock.patch("pipeline.run.PAST_REPORTS", p), mock.patch("pipeline.outbound.past_report") as pr:
                run.apply_past_reports(i)
                run.apply_past_reports(i)
        pr.assert_called_once_with("sec-old")
        self.assertEqual(i["sec-old"]["status"], "past_report")
        self.assertEqual(i["sec-4"]["status"], "tracking")


class DowngradeTest(unittest.TestCase):
    def test_is_downgrade(self):
        self.assertTrue(run.is_downgrade(FOURTH, {**FOURTH, "compensation_status": "検討中"}))
        self.assertTrue(run.is_downgrade(FOURTH, {**FOURTH, "compensation_status": "なし"}))
        self.assertTrue(run.is_downgrade(FOURTH, {**FOURTH, "amount_yen": 1000}))
        self.assertTrue(run.is_downgrade(FOURTH, {**FOURTH, "amount_yen": None}))
        self.assertTrue(run.is_downgrade(FOURTH, {**FOURTH, "retracted": True}))
        self.assertFalse(run.is_downgrade(FOURTH, {**FOURTH, "amount_yen": 3000}))
        self.assertFalse(run.is_downgrade(FOURTH, dict(FOURTH)))
        self.assertFalse(run.is_downgrade({"compensation_status": "検討中"}, {"compensation_status": "なし"}))

    def test_downgrade_is_held_not_sent(self):
        inc = {"id": "sec-4", "service_id": "sec", "url": FOURTH["official_url"], "record": dict(FOURTH), "status": "tracking"}
        services = {"sec": {"name": "証券", "domains": ["sec.example"]}}
        new = {**FOURTH, "compensation_status": "検討中", "has_compensation": False, "amount_yen": None}
        with mock.patch("pipeline.run.send_follow_up") as fu, mock.patch("pipeline.outbound.notify_operator") as no, \
                mock.patch("pipeline.archive.write_incident"):
            run.apply_new_record(inc, new, services)
        fu.assert_not_called()
        no.assert_called_once()
        self.assertNotIn("quiet", no.call_args.kwargs)       # 確認待ちは LINE に送る
        self.assertEqual(inc["record"]["amount_yen"], 2000)     # 確認済みの金額のまま
        self.assertEqual(inc["record"]["compensation_status"], "あり")
        self.assertEqual(inc["held_downgrade"]["record"]["compensation_status"], "検討中")
        checks = review.downgrade_checks({"sec-4": inc})
        self.assertEqual(checks[0]["type"], "downgrade")
        self.assertEqual(checks[0]["read"]["compensation_status"], "検討中")
        body = review.pending_checks([], checks)
        self.assertEqual(body["checks"][0]["id"], "sec-4")
        # Claude が公式で確かめて send と書いたら、預けた読み取りで訂正を送る
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "dec.json"
            p.write_text(json.dumps({"sec-4": "send"}), encoding="utf-8")
            with mock.patch("pipeline.run.DOWNGRADE_DECISIONS", p), mock.patch("pipeline.run.send_follow_up") as fu2:
                run.apply_downgrade_decisions({"sec-4": inc}, services)
        fu2.assert_called_once()
        self.assertEqual(fu2.call_args.args[3], "correction")
        self.assertNotIn("held_downgrade", inc)
        self.assertEqual(inc["record"]["compensation_status"], "検討中")

    def test_discard_drops_held(self):
        inc = {"id": "a", "service_id": "sec", "record": dict(FOURTH), "held_downgrade": {"record": {}}}
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "dec.json"
            p.write_text(json.dumps({"a": "discard"}), encoding="utf-8")
            with mock.patch("pipeline.run.DOWNGRADE_DECISIONS", p), mock.patch("pipeline.run.send_follow_up") as fu:
                run.apply_downgrade_decisions({"a": inc}, {"sec": {"name": "証券"}})
        fu.assert_not_called()
        self.assertNotIn("held_downgrade", inc)
        self.assertEqual(inc["record"]["amount_yen"], 2000)


    def test_decision_only_applies_to_the_reading_it_was_made_for(self):
        inc = {"id": "a", "service_id": "sec", "record": dict(FOURTH), "held_downgrade": {"record": {}, "at": "2026-12-22T00:00:00+09:00"}}
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "dec.json"
            p.write_text(json.dumps({"a": {"decision": "discard", "held_at": "2026-12-20T00:00:00+09:00"}}), encoding="utf-8")
            with mock.patch("pipeline.run.DOWNGRADE_DECISIONS", p), mock.patch("pipeline.run.send_follow_up"):
                run.apply_downgrade_decisions({"a": inc}, {"sec": {"name": "証券"}})
                self.assertIn("held_downgrade", inc)                     # 前の読み取りへの判断は、新しい訂正には効かない
                p.write_text(json.dumps({"a": {"decision": "discard", "held_at": "2026-12-22T00:00:00+09:00"}}), encoding="utf-8")
                run.apply_downgrade_decisions({"a": inc}, {"sec": {"name": "証券"}})
        self.assertNotIn("held_downgrade", inc)

    def test_downgrade_check_carries_held_at(self):
        checks = review.downgrade_checks({"a": {"record": {}, "held_downgrade": {"record": {}, "url": "https://x.jp/", "at": "T1"}}})
        self.assertEqual(checks[0]["held_at"], "T1")


class ApologyTest(unittest.TestCase):
    def test_template(self):
        t = templates.apology_correction("楽天証券", "2026-12-11", 4, 2000, "お一人あたり2,000円の現金相当", "https://sec.example/press-4.pdf")
        self.assertEqual(t, "【おわびと訂正】楽天証券\n"
                            "先ほどお送りした楽天証券のお知らせに誤りがありました。おわびして訂正します。"
                            "最新の公式発表（12月11日の第4報）では、見舞金は2,000円相当とされています。"
                            "対象かどうかは、楽天証券の公式の案内で確かめられます。\n公式発表：https://sec.example/press-4.pdf")
        self.assertEqual(templates.lint(t), [])
        self.assertIn("見舞金は500円とされています", templates.apology_correction("A", "2026-01-02", None, 500, "500円", "https://a"))

    def test_script_sends_only_with_ref_and_hides_count(self):
        calls = []
        info = {"incident_id": "old", "service_ids": ["sec"], "service_name": "楽天証券", "official_url": "https://sec.example/old.html", "users": 3,
                "ref": {"id": "new", "official_url": "https://sec.example/press-4.pdf", "amount_yen": 2000,
                        "amount_text": "お一人あたり2,000円の現金相当", "announced_at": "2026-12-11"}}

        def post(url, body, headers=None):
            calls.append(body)
            return info if not body.get("execute") else {**info, "sent": 3}
        with mock.patch.dict("os.environ", {"DELIVER_TOKEN": "t"}), mock.patch("scripts.correct.worker_url", return_value="https://w"), \
                mock.patch("builtins.print") as pr:
            self.assertEqual(correct.main(["--incident", "old", "--ref", "new", "--report-no", "4", "--execute"], post=post), 0)
        out = "\n".join(str(c.args[0]) for c in pr.call_args_list)
        self.assertNotIn("3人", out)
        self.assertEqual(calls[1]["ref_incident_id"], "new")
        self.assertEqual(calls[1]["once_key"], "apology:old")
        self.assertIn("12月11日の第4報", calls[1]["text"])
        self.assertTrue(calls[1]["text"].endswith("公式発表：https://sec.example/press-4.pdf"))

    def test_script_refuses_without_confirmed_amount(self):
        info = {"service_name": "楽天証券", "official_url": "https://x", "users": 1, "ref": {"official_url": "https://y", "amount_yen": None, "announced_at": "2026-12-11"}}
        with mock.patch.dict("os.environ", {"DELIVER_TOKEN": "t"}), mock.patch("scripts.correct.worker_url", return_value="https://w"), \
                mock.patch("builtins.print"):
            self.assertEqual(correct.main(["--incident", "old", "--ref", "new", "--execute"], post=lambda *a, **k: info), 1)


if __name__ == "__main__":
    unittest.main()
