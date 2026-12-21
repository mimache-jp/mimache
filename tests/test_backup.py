"""A15：バックアップ。保存するもの（= D1 の中身）に、ユーザーID以外の個人情報が入っていないことを確かめる。"""
import io
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta
from pathlib import Path

from scripts import backup
from tests.test_schema import tables

ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN = re.compile(r"mail|phone|tel$|address|addr|birth|password|passwd|card|bank|account_no|real_name|full_name|kana|zip|postal|ip_addr")
# 利用者を指すIDとして持ってよい列（名前・メール・カードは Stripe 側にだけある）
ID_COLUMNS = {"user_id", "stripe_customer", "stripe_subscription", "ref_code"}


class BackupContentTest(unittest.TestCase):
    def test_schema_has_no_personal_columns(self):
        for table, cols in tables().items():
            for c in cols:
                self.assertIsNone(FORBIDDEN.search(c.lower()), f"{table}.{c} は個人情報の列に見えます")

    def test_only_ids_identify_people(self):
        users = tables()["users"]
        idish = {c for c in users if c.endswith("_id") or c.endswith("_customer") or c in ID_COLUMNS}
        self.assertLessEqual(idish, ID_COLUMNS)

    def test_dump_check_finds_personal_data_but_not_ids(self):
        uid = "U" + "0123456789abcdef" * 2
        ok = (f"INSERT INTO users VALUES('{uid}','2026-12-12T01:02:03.456Z',0,NULL,'paid','annual','cus_Q1w2E3r4T5y6U7');\n"
              "INSERT INTO deliveries VALUES('2026-12-12T10:00:00Z','2026-12-12','amazon-1a2b3c','amazon','alert',1,12,345,357,0,0,NULL);\n"
              "INSERT INTO outbox VALUES(1,'x','t','d',2,'notice',NULL,'お問い合わせ：mimache.support@gmail.com');\n")
        self.assertEqual(backup.find_personal(ok), {})
        self.assertIn("メールアドレス", backup.find_personal(ok + "'taro@example.com'"))
        self.assertIn("カード番号らしき数字", backup.find_personal("'4242 4242 4242 4242'"))
        self.assertIn("電話番号", backup.find_personal("'090-1234-5678'"))

    def test_check_command_stops_without_printing_the_value(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "d1.sql"
            p.write_text("INSERT INTO users VALUES('U1','hanako@example.jp');", encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                code = backup.main(["check", str(p)])
            self.assertEqual(code, 1)
            self.assertNotIn("hanako", out.getvalue())


class PublicTablesTest(unittest.TestCase):
    def test_official_notice_contacts_are_not_user_data(self):
        dump = ("CREATE TABLE users (user_id TEXT);\n"
                "INSERT INTO \"incident_evidence\" VALUES('a','お問い合わせ：privacy-support@example.co.jp 0120-049-904');\n"
                "INSERT INTO archive_pages VALUES('/a','<p>support@example.com</p>','t');\n"
                "INSERT INTO users VALUES('U1','2026-12-12');\n")
        self.assertEqual(backup.find_personal(backup.user_part(dump)), {})
        self.assertIn("メールアドレス", backup.find_personal(backup.user_part(dump + "INSERT INTO survey_answers VALUES('U1','a@b.jp');")))

    def test_user_tables_are_checked(self):
        users = set(tables())
        for t in ("users", "user_services", "survey_answers", "flash_answers", "statuses", "affiliates", "referrers"):
            if t in users:
                self.assertNotIn(t, backup.PUBLIC_TABLES)


class RotationTest(unittest.TestCase):
    def test_eight_weekly_slots(self):
        for start in (date(2026, 12, 14), date(2027, 12, 20), date(2026, 3, 2)):   # 年をまたいでも（2026年は53週ある）
            slots = [backup.slot(start + timedelta(weeks=i)) for i in range(8)]
            self.assertEqual(sorted(slots), list(range(8)))       # 8週で全部の枠を1回ずつ使い、9週目に一番古いものを上書き
        start = date(2026, 12, 14)
        self.assertEqual(backup.slot(start), backup.slot(start + timedelta(days=6)))


class WorkflowTest(unittest.TestCase):
    def test_backup_and_restore_workflows(self):
        b = (ROOT / ".github" / "workflows" / "backup.yml").read_text(encoding="utf-8")
        self.assertIn("scripts.backup check", b)
        self.assertLess(b.index("scripts.backup check"), b.index("r2 object put"))   # 調べてから保存する
        self.assertNotIn("wc -l", b)                                                    # 件数を公開のログに出さない
        self.assertIn("URLは伏せる", b)                                                  # 書き出しのダウンロード URL を公開のログに出さない
        self.assertIn("steps.check.outcome", b)                                          # 止まった段階を書く（いつも R2 のせいにしない）
        r = (ROOT / ".github" / "workflows" / "restore.yml").read_text(encoding="utf-8")
        self.assertIn("d1 create", r)                                                   # いつも新しいデータベースに復元する
        self.assertNotIn("DROP", r.upper().replace("DROPPED", ""))
        self.assertIn("切り替える", r)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("復元", readme)


if __name__ == "__main__":
    unittest.main()
