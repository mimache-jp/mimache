"""秘密でない設定は config/public.json が元。ほかのファイルに書いた値がずれていないかを確かめる。"""
import json
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / "config" / "public.json").read_text(encoding="utf-8"))
SECRET_PATTERNS = re.compile(r"sk_(live|test)_[0-9A-Za-z]{8}|rk_(live|test)_[0-9A-Za-z]{8}|whsec_[0-9A-Za-z]{8}|ghp_[0-9A-Za-z]{20}|github_pat_[0-9A-Za-z_]{20}|sk-ant-[0-9A-Za-z_-]{20}")


class ConfigTest(unittest.TestCase):
    def test_wrangler_matches_config(self):
        t = (ROOT / "worker" / "wrangler.toml").read_text(encoding="utf-8")
        self.assertIn(f'name = "{CONFIG["worker_name"]}"', t)
        self.assertIn(f'database_name = "{CONFIG["d1_name"]}"', t)
        self.assertIn(f'database_id = "{CONFIG["d1_id"]}"', t)

    def test_worker_url_matches_name_and_account(self):
        self.assertTrue(CONFIG["worker_url"].startswith(f"https://{CONFIG['worker_name']}."))

    def test_top_page_uses_config_values(self):
        # トップページは検索向けの静的HTMLなので値を直接書いている。config とずれていないこと
        t = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
        self.assertIn(CONFIG["line_add_url"], t)
        self.assertIn(CONFIG["contact_email"], t)
        self.assertIn(CONFIG["worker_url"], t)

    def test_legal_contact_matches(self):
        legal = json.loads((ROOT / "tools" / "legal.json").read_text(encoding="utf-8"))
        self.assertEqual(legal["email"], CONFIG["contact_email"])

    def test_liff_pages_read_config(self):
        for name in ("index.html", "plan.html", "account.html"):
            t = (ROOT / "docs" / "liff" / name).read_text(encoding="utf-8")
            self.assertIn('fetch("/config.json")', t)
            self.assertNotIn(CONFIG["liff_id"], t)
            self.assertNotIn("workers.dev", t)

    def test_no_secrets_committed(self):
        # Git で管理しているファイルだけを見る
        files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
        for name in files:
            p = ROOT / name
            if not p.is_file() or p.suffix in (".png", ".jpg", ".ico"):
                continue
            text = p.read_text(encoding="utf-8", errors="ignore")
            self.assertIsNone(SECRET_PATTERNS.search(text), f"鍵のような文字列: {p.relative_to(ROOT)}")


if __name__ == "__main__":
    unittest.main()
