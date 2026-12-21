"""Claude（チャット側）の確認結果の取り込み（pipeline/claude_check.py）と、確認待ちの一覧（data/pending_checks.json）。"""
import json
from unittest import mock

from pipeline import claude_check, review, verify
from tests.test_official import Base, Pages, T

SERVICES = {"shop": {"name": "サンプル証券", "domains": ["sample-sec.co.jp"], "keywords": ["サンプル証券"]}}
URL = "https://info.sample-sec.co.jp/press/pdf/press_2.pdf"
Q1 = ("上記 1.②に記載の本人確認書類画像データの漏えいが確認されたお客様に対し、ご心配とご負担をおかけしていることを重く受け止め、"
      "お見舞いとして現金 5,000 円または 5,000 円相当の金券等を当社からお渡しさせていただきます。")
Q2 = "詳細については現在検討中のため、決定次第、対象となるお客様へご案内いたします。"
PAGE = "第2報\n" + Q1.replace("、", "、\n") + "\n" + Q2 + "\nほかの文。" * 30


def check(**kw):
    c = {"id": "shop-1", "official_url": URL, "quotes": [Q1, Q2], "amount_yen": 5000,
         "amount_text": "現金5,000円または5,000円相当の金券等", "who": "本人確認書類の画像データの漏えいが確認された人（メールアドレスのみの漏えいの人は対象外）",
         "procedure": "会社から対象者へ個別に案内（詳細は検討中）", "deadline": "公表なし", "checked_at": "2026-12-13",
         "method": "Claude がブラウザで確認"}
    c.update(kw)
    return c


def incident(**kw):
    inc = {"id": "shop-1", "service_id": "shop", "url": URL, "status": "tracking", "review": "rv-x",
           "record": {"has_compensation": True, "compensation_status": "あり", "amount_yen": None, "amount_text": "現金",
                      "official_url": URL, "steps": ["公式ページの手順"]},
           "press": [{"outlet": "日本経済新聞", "url": "https://www.nikkei.com/a", "yen": [3000]},
                     {"outlet": "Impress", "url": "https://www.watch.impress.co.jp/a", "yen": [5000, 2000]}]}
    inc.update(kw)
    return inc


ROW = {"id": "rv-x", "type": "amount", "incident_id": "shop-1", "company": "サンプル証券", "status": "open", "test": 0,
       "service_ids": ["shop"], "official_url": URL,
       "proposal": {"domains": ["sample-sec.co.jp"], "amount_yen": None, "press_amounts": "日本経済新聞 3,000円・Impress 5,000円／2,000円",
                    "press": [{"outlet": "日本経済新聞", "url": "https://www.nikkei.com/a", "yen": [3000]}]}}


def haiku(amount=5000, ok=True, comp=True):
    seen = []

    def call(model, system, user, purpose, max_tokens, schema):
        seen.append(user)
        return {"content": [{"type": "text", "text": json.dumps({"amount_yen": amount, "who": "本人確認書類画像データの漏えいが確認されたお客様",
                                                                  "who_consistent": ok, "compensation_consistent": comp})}]}
    call.seen = seen
    return call


class ClaudeCheckTest(Base):
    def run_apply(self, c, incidents, call=None, pages=None, rows=None):
        worker, sent, notes = [], [], []
        with mock.patch.object(review, "_worker", side_effect=lambda m, p, b=None: worker.append((m, p, b)) or {}), \
                mock.patch("pipeline.outbound.deliver", side_effect=lambda *a, **k: sent.append((a, k))), \
                mock.patch("pipeline.outbound.notify_operator", side_effect=lambda t, **k: notes.append(t)):
            res = claude_check.apply(c, SERVICES, incidents, [ROW] if rows is None else rows, T,
                                     polite=pages if pages is not None else Pages({URL: PAGE}), call=call or haiku(), source="data/claude_checks/x.json")
        return res, worker, sent, notes

    def test_all_checks_pass_and_it_is_sent_without_the_operator(self):
        incidents = {"shop-1": incident()}
        call = haiku()
        (status, why), worker, sent, notes = self.run_apply(check(), incidents, call)
        self.assertEqual((status, why), ("sent", []))
        (args, kw), = sent
        free, paid, rec = args[2], args[3], kw["record"]
        self.assertEqual((rec["amount_yen"], rec["verified_by"]), (5000, verify.METHOD_CLAUDE))
        for text in (free, paid):
            self.assertIn("公表額（1人あたり・会社の発表）：現金5,000円または5,000円相当の金券等", text)
            self.assertNotIn("重く受け止め", text)                                    # 引用は利用者向けの文面に出さない
            self.assertNotIn("公式ページの手順", text)                                # カード（確認結果）に無い項目は送らない
            self.assertIn(URL, text)
        self.assertIn("本人確認書類の画像データの漏えいが確認された人", paid)
        self.assertIn(("POST", "/api/reviews/done", {"id": "rv-x", "status": "sent", "incident_id": "shop-1"}), worker)
        self.assertEqual(len(notes), 1)
        self.assertTrue(notes[0].startswith("【みまチェ】Claude の確認で送りました（サンプル証券・現金5,000円または5,000円相当の金券等・" + URL + "）"))
        inc = incidents["shop-1"]
        self.assertEqual(inc["claude_check"]["quotes"], [Q1, Q2])                    # 証拠として残す
        self.assertEqual(inc["operator_checked"]["by"], verify.METHOD_CLAUDE)
        self.assertNotIn("ほかの文", call.seen[0])                                    # Haiku には引用と対象だけを渡す
        # 同じ確認がもう一度来ても、2回は送らない
        (status, _), _, again, _ = self.run_apply(check(), incidents)
        self.assertEqual((status, again), ("already", []))

    def test_shape_errors_are_not_imported(self):
        for bad in (check(quotes=["あ" * 201]), check(quotes=[Q2, Q2, Q2, Q2]), check(method="運営者"), check(amount_yen="5000"),
                    {k: v for k, v in check().items() if k != "quotes"}):
            (status, why), worker, sent, notes = self.run_apply(bad, {"shop-1": incident()})
            self.assertEqual(status, "shape", bad)
            self.assertEqual(sent, [])
            self.assertIn("取り込みませんでした", notes[0])

    def assert_mismatch(self, c, incidents, call=None, pages=None, words=""):
        (status, why), worker, sent, notes = self.run_apply(c, incidents, call, pages)
        self.assertEqual(status, "mismatch")
        self.assertEqual(sent, [])
        card = [b for m, p, b in worker if p == "/api/reviews"]
        self.assertEqual(len(card), 1)                                                 # 合わない点とボタンつきのカード
        self.assertTrue(card[0]["card"])
        self.assertIn(words, card[0]["note"])
        self.assertEqual(card[0]["patch"]["amount_yen"], c["amount_yen"])
        return why

    def test_amount_must_be_in_the_quotes(self):
        self.assert_mismatch(check(amount_yen=3000, amount_text="3,000円"), {"shop-1": incident()}, haiku(3000), words="引用の中にない")

    def test_haiku_must_agree(self):
        self.assert_mismatch(check(), {"shop-1": incident()}, haiku(5000, ok=False), words="対象")
        self.assert_mismatch(check(), {"shop-1": incident()}, haiku(500), words="金額")

    def test_press_amount_must_agree(self):
        press = [{"outlet": "A", "url": "https://a/", "yen": [3000]}, {"outlet": "B", "url": "https://b/", "yen": [3000]}]
        self.assert_mismatch(check(), {"shop-1": incident(press=press)}, words="報道の金額")
        split_without = [{"outlet": "A", "url": "https://a/", "yen": [3000]}, {"outlet": "B", "url": "https://b/", "yen": [2000]}]
        self.assert_mismatch(check(), {"shop-1": incident(press=split_without)}, words="どれとも合わない")

    def test_official_domain_and_page_text(self):
        self.assert_mismatch(check(official_url="https://evil.example.com/p.pdf"), {"shop-1": incident()}, words="公式ドメイン")
        self.assert_mismatch(check(), {"shop-1": incident()}, pages=Pages({URL: "第2報\n" + Q2 + "\nほかの文。" * 30}), words="引用1")
        # 公式ページを自動で読めないときは、本文との突き合わせだけ省く
        (status, _), _, sent, _ = self.run_apply(check(), {"shop-1": incident()}, pages=Pages({}))
        self.assertEqual((status, len(sent)), ("sent", 1))

    def test_spaces_and_widths_are_ignored(self):
        self.assertIn("5000円", claude_check.norm("現金 5,000\n円"))
        self.assertEqual(claude_check.norm("５，０００ 円"), "5000円")

    def test_not_a_pending_case(self):
        (status, _), _, sent, notes = self.run_apply(check(id="other-1"), {"shop-1": incident()}, rows=[])
        self.assertEqual((status, sent), ("no_target", []))
        self.assertIn("確認待ちの事案ではありません", notes[0])

    def test_other_files_in_the_same_push(self):
        self.assertEqual(claude_check.outside(["data/claude_checks/a.json"]), [])
        self.assertEqual(claude_check.outside(["data/claude_checks/a.json", "pipeline/verify.py"]), ["pipeline/verify.py"])
        self.assertEqual(claude_check.outside(["data/claude_checks/a.json", "data/downgrade_decisions.json"]), [])


class PendingChecksTest(Base):
    def test_only_public_fields_and_empty_when_nothing(self):
        rows = [dict(ROW), {**ROW, "id": "rv-t", "incident_id": "shop-2", "test": 1}, {**ROW, "id": "rv-d", "incident_id": "shop-3", "status": "ok"}]
        d = review.pending_checks(rows)
        self.assertEqual(len(d["checks"]), 1)                                           # 試し・決まったものは出さない
        self.assertEqual(set(d["checks"][0]), {"id", "company", "official_url_candidate", "press_amount", "press_amounts", "press"})
        self.assertEqual(d["checks"][0]["id"], "shop-1")
        self.assertEqual(d["checks"][0]["press"], [{"outlet": "日本経済新聞", "url": "https://www.nikkei.com/a"}])
        self.assertEqual(review.pending_checks([])["checks"], [])
        with mock.patch.object(review, "_worker", return_value={"reviews": []}), mock.patch.object(review, "PENDING_CHECKS", self.root / "pc.json"):
            review.write_pending_checks()
            self.assertEqual(json.loads((self.root / "pc.json").read_text(encoding="utf-8"))["checks"], [])


class PageCheckRecordTest(Base):
    """公式ページの本文と照らし合わせたかを、取り込みの記録に残す。"""
    def seen_for(self, pages, c=None):
        seen = {}
        target = {"domains": ["sample-sec.co.jp"], "press": []}
        claude_check.mismatches(c or check(), target, pages, haiku(), seen)
        return seen["page"]

    def test_records_whether_the_page_was_read(self):
        self.assertTrue(self.seen_for(Pages({URL: PAGE})).startswith("照らし合わせた：引用2/2文"))
        self.assertTrue(self.seen_for(Pages({})).startswith("公式ページを自動で読めなかった"))
        self.assertTrue(self.seen_for(None).startswith("行っていない"))
        self.assertTrue(self.seen_for(Pages({URL: PAGE}), check(amount_yen=3000, amount_text="3,000円")).startswith("ほかのチェック"))


P1 = "このたびご迷惑をおかけしたお客さまへ、お見舞金をご用意いたします。"
P2 = "金額およびお受け取り方法につきましては、準備が整い次第、対象のお客さまへ改めてご連絡いたします。"


def pending_check(**kw):
    c = check(result="amount_pending", quotes=[P1, P2], amount_yen=None, compensation_text="見舞金（金額は未定）",
              who="サンプル証券の対象のお客さま", procedure="会社から対象者へ連絡", deadline=None)
    c.pop("amount_text")
    c.update(kw)
    return c


class NoAmountTest(ClaudeCheckTest):
    def test_amount_pending_is_sent_without_an_amount_and_watching_continues(self):
        incidents = {"shop-1": incident(press=[])}
        (status, why), worker, sent, notes = self.run_apply(pending_check(), incidents, haiku(None), pages=Pages({}))
        self.assertEqual((status, why), ("sent", []))
        (args, kw), = sent
        free, paid, rec = args[2], args[3], kw["record"]
        for text in (free, paid):
            self.assertIn("サンプル証券が見舞金を用意すると発表しました。金額と受け取り方法は、準備ができ次第、対象者に連絡するとしています。", text)
            self.assertNotIn("公表額", text)
            self.assertNotIn("円", text)
            self.assertNotIn("ご用意いたします", text)                                  # 引用は出さない
            self.assertIn(URL, text)
        self.assertIn("会社が発表した対象条件：サンプル証券の対象のお客さま", paid)
        self.assertEqual((rec["amount_state"], rec.get("amount_yen"), rec.get("money_pending")), ("未定", None, False))
        inc = incidents["shop-1"]
        self.assertTrue(inc["money_pending"])                                          # 続報の見張りは続ける
        self.assertEqual(inc["claude_check"]["result"], "amount_pending")
        self.assertIn("金額未定", notes[0])
        self.assertIn(("POST", "/api/reviews/done", {"id": "rv-x", "status": "sent", "incident_id": "shop-1"}), worker)
        self.assertFalse(review.money_open(inc, T))                                    # 公式ページが変わるまで確認待ちを作り直さない
        with mock.patch("pipeline.run.deliver") as d:                                  # 24時間後の「報じられています」は送らない
            self.assertTrue(review.send_interim({**ROW, "values": {"official_url": URL}}, SERVICES, incidents, T))
            d.assert_not_called()
        (status, _), _, again, _ = self.run_apply(pending_check(), incidents, haiku(None), pages=Pages({}))
        self.assertEqual((status, again), ("already", []))
        inc.update(fetched_at="2099-01-01T00:00:00+00:00", money_since="2000-01-01T00:00:00+00:00")   # 公式ページが変わった
        self.assertTrue(review.money_open(inc, T))

    def test_no_fixed_amount(self):
        incidents = {"shop-1": incident(press=[])}
        c = pending_check(result="no_fixed_amount", quotes=["不正に交換されたポイントは、当社が全額を補填いたします。"],
                          compensation_text="不正に交換されたポイントの全額補填（一律の見舞金ではない）", procedure="不要（アカウントへ付与）")
        (status, why), _, sent, notes = self.run_apply(c, incidents, haiku(None), pages=Pages({}))
        self.assertEqual(status, "sent", why)
        free, paid = sent[0][0][2], sent[0][0][3]
        for text in (free, paid):
            self.assertIn("補償の内容（会社の発表）：不正に交換されたポイントの全額補填（一律の見舞金ではない）", text)
            self.assertNotIn("公表額", text)
        self.assertFalse(incidents["shop-1"]["money_pending"])
        self.assertEqual(sent[0][1]["record"]["amount_state"], "一律の額なし")
        self.assertIn("一律の金額なし", notes[0])

    def test_no_amount_shape_and_mismatches(self):
        for bad in (pending_check(amount_yen=5000), pending_check(compensation_text=""), pending_check(result="maybe")):
            (status, _), _, sent, _ = self.run_apply(bad, {"shop-1": incident(press=[])}, haiku(None))
            self.assertEqual((status, sent), ("shape", []))
        self.assert_mismatch(pending_check(), {"shop-1": incident(press=[])}, haiku(5000), words="金額")
        self.assert_mismatch(pending_check(), {"shop-1": incident(press=[])}, haiku(None, comp=False), words="補償の中身")
        press = [{"outlet": "A", "url": "https://a/", "yen": [3000]}, {"outlet": "B", "url": "https://b/", "yen": [3000]}]
        self.assert_mismatch(pending_check(), {"shop-1": incident(press=press)}, haiku(None), words="報じられている")
