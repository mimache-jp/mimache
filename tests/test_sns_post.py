"""SNS（X・スレッズ）の自動投稿：ひな形・文例60件・試運転・スイッチ・上限・1回だけのやり直し。"""
import json
import os
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from pipeline import sns_post, templates

ROOT = Path(__file__).resolve().parent.parent
PUBLIC_DOMAINS = ("go.jp",)
REC = {"official_url": "https://www.sample.co.jp/news/1", "leak_certainty": "可能性", "affected_count": 123456,
       "leaked_items": ["氏名", "住所", "電話番号", "メールアドレス"]}


class TipsTest(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((ROOT / "data" / "sns_tips.json").read_text(encoding="utf-8"))

    def test_sixty_tips_within_the_rules(self):
        tips = self.data["tips"]
        self.assertEqual([t["id"] for t in tips], list(range(1, 61)))
        self.assertEqual(len({t["text"] for t in tips}), 60)                     # 同じ文例はない
        for t in tips:
            self.assertLessEqual(len(t["text"]), 140, t["id"])
            src = self.data["sources"][t["source"]]
            host = urllib.parse.urlsplit(src["url"]).hostname
            self.assertTrue(src["url"].startswith("https://") and host.endswith(PUBLIC_DOMAINS), src)   # 公的機関の出典
            texts = templates.sns_tip(t["text"], src["name"], src["url"])
            self.assertEqual(templates.sns_check(texts), [], t["id"])
            self.assertIn(f"（出典：{src['name']}）", texts["x"])
            self.assertNotIn("http", texts["x"])                                # X に URL は入れない
            self.assertIn(src["url"], texts["threads"])                         # スレッズは出典の URL つき

    def test_tips_go_round_in_order(self):
        first = sns_post.tip_texts(0)
        self.assertEqual(sns_post.tip_texts(60), first)                         # 60件で一周
        self.assertNotEqual(sns_post.tip_texts(1), first)


class TemplatesTest(unittest.TestCase):
    def test_leak_keeps_the_official_wording(self):
        t = templates.sns_leak("サンプル株式会社", REC)
        self.assertIn("漏えいした可能性があると発表しました", t["x"])
        self.assertIn("公表件数：約12.3万件", t["x"])
        self.assertIn("氏名・住所・電話番号など", t["x"])
        self.assertIn(templates.SNS_X_FOOTER, t["x"])
        self.assertNotIn("http", t["x"])
        self.assertIn("公式発表：https://www.sample.co.jp/news/1", t["threads"])
        self.assertEqual(templates.sns_check(t), [])
        sure = templates.sns_leak("サンプル株式会社", {**REC, "leak_certainty": "漏えい"})
        self.assertIn("漏えいしたと発表しました", sure["x"])
        self.assertNotIn("可能性", sure["x"])

    def test_leak_is_shortened_to_fit_x(self):
        long = {**REC, "via_vendor": "とても長い名前の外部サービス" * 3, "leaked_items": ["とても長い項目の名前" * 3] * 4}
        t = templates.sns_leak("とても長い名前のサンプル株式会社" * 2, long)
        self.assertTrue(t["x"])
        self.assertLessEqual(templates.x_weight(t["x"]), 280)
        self.assertIn("可能性", t["x"])                                        # 短くしても「可能性」は残す

    def test_money_once_amount_is_confirmed(self):
        t = templates.sns_money("サンプル株式会社", {"official_url": "https://s.co.jp/a", "amount_yen": 500})
        self.assertIn("見舞金500円を公表しました", t["x"])
        self.assertEqual(templates.sns_check(t), [])
        self.assertIsNone(templates.sns_money("サンプル株式会社", {"amount_yen": 500, "money_pending": True}))
        self.assertIsNone(templates.sns_money("サンプル株式会社", {"official_url": "https://s.co.jp/a"}))
        q = templates.sns_money("サンプル株式会社", {"official_url": "https://s.co.jp/a", "amount_yen": 500, "amount_text": "QUOカード500円分"})
        self.assertIn("見舞金（QUOカード500円分）を公表しました", q["x"])

    def test_weekly_counts_only(self):
        t = templates.sns_weekly("12月7日〜12月13日", 4, 1)
        self.assertIn("漏えいは4件、見舞金の発表は1件", t["x"])
        self.assertEqual(templates.sns_check(t), [])

    def test_check_blocks_banned_words_and_urls_on_x(self):
        self.assertTrue(templates.sns_check({"x": "見舞金がもらえる", "threads": ""}))
        self.assertTrue(templates.sns_check({"x": "くわしくは https://example.com", "threads": ""}))
        self.assertTrue(templates.sns_check({"x": "あ" * 141, "threads": ""}))


PLAN = {"queue": [{"kind": "leak", "ref": "i1", "texts": {"x": "【漏えいの公式発表】テスト", "threads": "【漏えいの公式発表】テスト\n公式発表：https://a.co.jp"}}],
        "tip_due": True, "tip_ref": "2026-12-13", "tip_index": 0, "weekly_due": False, "x_month": 0, "x_limit": 90}
# X は OAuth 2.0（Worker が投稿）。テストでは Client ID があるかを環境の印で切り替える
KEYS = {"TEST_X_CLIENT_ID": "cid", "THREADS_ACCESS_TOKEN": "th", "THREADS_USER_ID": "1"}


class RunTest(unittest.TestCase):
    def run_with(self, env: dict, plan=PLAN, feats=None, senders=None):
        posted = []
        with mock.patch.dict("os.environ", env, clear=True), \
             mock.patch.object(sns_post, "_worker_post", lambda path, body: posted.append(body) or {}), \
             mock.patch.object(sns_post, "features", lambda: feats or {"x": True, "threads": True}), \
             mock.patch.object(sns_post, "x_client_id", lambda: os.environ.get("TEST_X_CLIENT_ID", "")), \
             mock.patch.dict(sns_post.SENDERS, senders or {}), mock.patch("time.sleep"):
            sns_post.run(plan)
        return posted

    def test_trial_without_keys(self):
        out = self.run_with({"DRY_RUN": "0"})
        self.assertEqual([(r["kind"], r["x"]["status"], r["threads"]["status"]) for r in out], [("leak", "dry", "dry"), ("tip", "dry", "dry")])

    def test_trial_while_dry_run_even_with_keys(self):
        out = self.run_with({**KEYS, "DRY_RUN": "1"})
        self.assertEqual({r["x"]["status"] for r in out}, {"dry"})

    def test_switch_off_and_monthly_cap(self):
        out = self.run_with({"DRY_RUN": "0"}, feats={"x": False, "threads": True})
        self.assertEqual({r["x"]["status"] for r in out}, {"off"})
        out = self.run_with({**KEYS, "DRY_RUN": "0"}, plan={**PLAN, "x_month": 90},
                            senders={"x": lambda t: "x1", "threads": lambda t: "t1"})
        self.assertEqual([(r["x"]["status"], r["threads"]["status"]) for r in out], [("cap", "posted"), ("cap", "posted")])

    def test_posts_and_retries_once(self):
        calls = []
        def flaky(text):
            calls.append(text)
            if len(calls) == 1:
                raise sns_post.PostError("HTTP 503", retry=True)
            return "x9"
        out = self.run_with({**KEYS, "DRY_RUN": "0"}, plan={**PLAN, "tip_due": False}, senders={"x": flaky, "threads": lambda t: "t9"})
        self.assertEqual(out[0]["x"], {"status": "posted", "id": "x9"})
        self.assertEqual(len(calls), 2)

    def test_fails_after_one_retry_and_does_not_retry_client_errors(self):
        calls = []
        def down(text):
            calls.append(text)
            raise sns_post.PostError("HTTP 503", retry=True)
        out = self.run_with({**KEYS, "DRY_RUN": "0"}, plan={**PLAN, "tip_due": False}, senders={"x": down, "threads": lambda t: "t"})
        self.assertEqual(out[0]["x"]["status"], "failed")
        self.assertEqual(len(calls), 2)                                          # 1回だけやり直す
        calls.clear()
        def bad(text):
            calls.append(text)
            raise sns_post.PostError("HTTP 403", retry=False)
        out = self.run_with({**KEYS, "DRY_RUN": "0"}, plan={**PLAN, "tip_due": False}, senders={"x": bad, "threads": lambda t: "t"})
        self.assertEqual((out[0]["x"]["status"], len(calls)), ("failed", 1))

    def test_lint_stops_both(self):
        plan = {**PLAN, "tip_due": False, "queue": [{"kind": "leak", "ref": "i2", "texts": {"x": "見舞金がもらえる", "threads": "見舞金がもらえる"}}]}
        out = self.run_with({**KEYS, "DRY_RUN": "0"}, plan=plan, senders={"x": lambda t: self.fail("posted"), "threads": lambda t: self.fail("posted")})
        self.assertEqual((out[0]["x"]["status"], out[0]["threads"]["status"]), ("lint", "lint"))

    def test_x_never_gets_a_url(self):
        with self.assertRaises(sns_post.PostError):
            sns_post.post_x("くわしくは https://example.com")


class CheckTest(unittest.TestCase):
    def test_check_reads_only_and_keeps_ids_out_of_the_log(self):
        import io, tempfile
        from contextlib import redirect_stdout
        calls = []
        def fake_get(url, headers=None):
            calls.append(url)
            if "/me?" in url:
                return 200, {"id": "987654321"}
            if "publishing_limit" in url:
                return 200, {"data": [{"quota_usage": 0, "config": {"quota_total": 250}}]}
            return 200, {"access_token": "NEWTOKEN", "expires_in": 5184000}
        with tempfile.TemporaryDirectory() as d, mock.patch.dict("os.environ", KEYS | {"THREADS_USER_ID": ""}, clear=True), \
             mock.patch.object(sns_post, "x_client_id", lambda: "cid"), mock.patch.object(sns_post, "_worker_get", lambda p: calls.append(p) or {"ok": True, "status": 200}), \
             mock.patch.object(sns_post, "_get", fake_get), redirect_stdout(io.StringIO()) as out:
            self.assertTrue(sns_post.check(d))
            self.assertEqual((Path(d) / "threads-user-id").read_text(), "987654321")
            self.assertEqual((Path(d) / "threads-token").read_text(), "NEWTOKEN")
        log = out.getvalue()
        self.assertNotIn("987654321", log)
        self.assertNotIn("NEWTOKEN", log)
        self.assertIn("あと約60日", log)
        self.assertIn("X：認証 OK（OAuth 2.0）", log)
        self.assertIn("/api/sns/x-check", calls)
        self.assertFalse(any("tweets" in u or "threads_publish?" in u or u.endswith("/threads") for u in calls))   # 投稿の API は呼ばない


class XViaWorkerTest(unittest.TestCase):
    def test_post_x_goes_through_the_worker_once(self):
        seen = []
        def send(req):
            seen.append((req.full_url, req.get_method(), json.loads(req.data)))
            return {"id": "123"}
        with mock.patch.dict("os.environ", {"DELIVER_TOKEN": "d"}, clear=True), mock.patch.object(sns_post, "_send", send), \
             mock.patch.object(sns_post, "worker_url", lambda: "https://w"):
            self.assertEqual(sns_post.post_x("本文"), "123")
        self.assertEqual(seen, [("https://w/api/sns/x-post", "POST", {"text": "本文"})])

    def test_reauth_is_not_retried(self):
        with mock.patch.dict("os.environ", {"DELIVER_TOKEN": "d"}, clear=True), mock.patch.object(sns_post, "worker_url", lambda: "https://w"), \
             mock.patch.object(sns_post, "_send", lambda req: {"error": "reauth"}):
            with self.assertRaises(sns_post.PostError) as c:
                sns_post.post_x("本文")
        self.assertFalse(c.exception.retry)


if __name__ == "__main__":
    unittest.main()
