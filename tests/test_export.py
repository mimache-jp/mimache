import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from pipeline import templates, verify
from scripts import announce, export_kpi

ROOT = Path(__file__).resolve().parent.parent
UID = "U" + "0123456789abcdef" * 2


def wrangler(rows):
    return json.dumps([{"results": rows, "success": True, "meta": {}}])


class ExportTest(unittest.TestCase):
    def test_csv_has_no_user_ids_and_only_allowed_columns(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.csv"
            rows = export_kpi.rows_from_wrangler(wrangler([{"month": "2026-12", "friends": 10, "user_id": UID, "acquisitions": json.dumps({"X": 5, "検索": 1})}]))
            export_kpi.to_csv("kpi_monthly", rows, p)
            text = p.read_text(encoding="utf-8-sig")
            self.assertNotIn(UID, text)
            header = next(csv.reader(io.StringIO(text)))
            self.assertNotIn("user_id", header)
            self.assertIn("その他（少人数）", text)   # 1人だけの区分はまとめる
            self.assertNotIn("検索", text)

    def test_stops_when_user_id_slips_in(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(export_kpi.PersonalDataError):
                export_kpi.to_csv("cohorts", [{"cohort": UID, "month": "2026-12"}], Path(d) / "c.csv")

    def test_gitignore_keeps_data_out_of_public_repo(self):
        g = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for pat in ("exports/", "*.csv", ".env"):
            self.assertIn(pat, g)

    def test_assets_ledger_exists_and_is_not_served(self):
        self.assertTrue((ROOT / "docs" / "ASSETS.md").exists())
        self.assertIn("ASSETS.md", (ROOT / "docs" / ".assetsignore").read_text(encoding="utf-8"))
        text = (ROOT / "docs" / "ASSETS.md").read_text(encoding="utf-8")
        for name in ("GitHub", "Cloudflare", "LINE公式アカウント", "LINE Developers", "Stripe", "Anthropic", "X", "Instagram", "Threads", "TikTok", "Gmail"):
            self.assertIn(name, text)


class AnnounceTest(unittest.TestCase):
    def test_operator_change_text_is_clean(self):
        t = templates.operator_change("合同会社みまチェ", "2027年4月1日", "mimache.support@gmail.com")
        self.assertEqual(templates.lint(t), [])
        self.assertEqual(verify.banned_words_in(t), [])
        self.assertIn("合同会社みまチェ", t)
        self.assertIn("解約", t)

    def test_without_execute_nothing_is_sent(self):
        with mock.patch("scripts.announce.http_post_json") as post, redirect_stdout(io.StringIO()):
            code = announce.main(["--template", "operator_change", "--new-operator", "A", "--date", "2027年4月1日"])
        self.assertEqual(code, 0)
        post.assert_not_called()

    def test_execute_sends_once_key(self):
        with mock.patch("scripts.announce.http_post_json", return_value={"users": 1}) as post, \
             mock.patch.dict("os.environ", {"DELIVER_TOKEN": "t"}), redirect_stdout(io.StringIO()):
            announce.main(["--template", "operator_change", "--new-operator", "A", "--date", "D", "--execute"])
        body = post.call_args[0][1]
        self.assertEqual(body["once_key"], "operator_change:A:D")


if __name__ == "__main__":
    unittest.main()
