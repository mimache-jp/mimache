import io
import os
import unittest
from contextlib import redirect_stdout
from unittest import mock

from pipeline import templates
from scripts import correct


class OwnCorrectionTest(unittest.TestCase):
    def test_template_is_fixed_and_clean(self):
        for what in templates.OWN_CORRECTION_WHAT:
            t = templates.own_correction("サービスA", what, "https://a.co.jp/n/1")
            self.assertTrue(t.startswith("【訂正】サービスA"))
            self.assertIn("公式発表：https://a.co.jp/n/1", t)
            self.assertEqual(templates.lint(t), [])

    def run_main(self, args):
        calls = []

        def post(url, body, headers=None):
            calls.append(body)
            if not body["execute"]:
                return {"service_name": "サービスA", "service_ids": ["a"], "official_url": "https://a.co.jp/n/1", "users": 3}
            return {"users": 3, "dry_run": True}
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"DELIVER_TOKEN": "t"}), redirect_stdout(out):
            code = correct.main(args, post=post)
        return code, calls, out.getvalue()

    def test_check_only_without_execute(self):
        code, calls, out = self.run_main(["--incident", "inc1", "--what", "amount"])
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertIn("金額に誤りがありました", out)
        self.assertIn("3人", out)

    def test_execute_sends_template_text(self):
        code, calls, out = self.run_main(["--incident", "inc1", "--what", "deadline", "--execute"])
        self.assertEqual(code, 0)
        self.assertEqual(calls[1]["text"], templates.own_correction("サービスA", "deadline", "https://a.co.jp/n/1"))
        self.assertIn("DRY_RUN", out)


if __name__ == "__main__":
    unittest.main()
