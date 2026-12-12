"""PC で動かすスクリプトの確認（実行はせず、中身だけ確かめる）。"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PS1 = ROOT / "scripts" / "secrets.ps1"
NAMES = ["GH_DISPATCH_TOKEN", "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID", "LINE_CHANNEL_SECRET", "LINE_CHANNEL_TOKEN",
         "LINE_LOGIN_CHANNEL_ID", "DELIVER_TOKEN", "OPERATOR_USER_ID", "STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET",
         "ANTHROPIC_API_KEY", "X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET"]


class SecretsScriptTest(unittest.TestCase):
    def setUp(self):
        self.raw = PS1.read_bytes()
        self.text = self.raw.decode("utf-8-sig")

    def test_utf8_bom_for_windows_powershell(self):
        self.assertTrue(self.raw.startswith(b"\xef\xbb\xbf"))

    def test_all_secrets_listed(self):
        for n in NAMES:
            self.assertIn(f'"{n}"', self.text)

    def test_input_is_masked_and_never_printed(self):
        self.assertIn("-AsSecureString", self.text)
        for line in self.text.splitlines():
            if re.search(r"Write-(Host|Output)", line):
                self.assertNotIn("$plain", line)

    def test_shows_winget_when_gh_missing(self):
        self.assertIn("winget install --id GitHub.cli", self.text)


if __name__ == "__main__":
    unittest.main()
