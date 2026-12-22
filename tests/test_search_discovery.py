"""検索での発見（pipeline/discover.search_discovery）：有効なときだけ、間隔をあけて、確認用の検索を残して使う。"""
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from pipeline import discover

JST = timezone(timedelta(hours=9))
T = datetime(2026, 12, 21, 12, 0, tzinfo=JST)


def fake_call(results):
    calls = []

    def call(model, system, user, purpose, **kw):
        calls.append(user)
        return {"content": [{"type": "web_search_tool_result",
                             "content": [{"type": "web_search_result", "url": u, "title": tt} for u, tt in results]}]}
    call.calls = calls
    return call


class SearchDiscoveryTest(unittest.TestCase):
    def cfg(self, **kw):
        base = {"enabled": True, "every_hours": 2, "per_run": 2, "reserve": 40, "quiet": [1, 6]}
        return mock.patch("pipeline.discover.discovery_cfg", return_value={**base, **kw})

    def test_off_by_default_does_nothing(self):
        call = fake_call([])
        with self.cfg(enabled=False):
            self.assertEqual(discover.search_discovery({}, T, call), [])
        self.assertEqual(call.calls, [])

    def test_finds_official_notices_as_leads(self):
        call = fake_call([("https://www.sompo-japan.example.jp/news/1.pdf", "外部委託先システムへの不正アクセスによるお客さま情報の漏えいについて"),
                          ("https://www.security-next.com/2", "見本社で個人情報が流出 - 見本社"),
                          ("https://www.example.jp/campaign", "冬のキャンペーンのお知らせ")])
        state = {}
        with self.cfg(), mock.patch("pipeline.ai.searches_left", return_value=100):
            ids = discover.search_discovery(state, T, call)
        self.assertEqual(len(ids), 2)                                     # キャンペーンは手がかりにしない
        leads = state["leads"]
        direct = [l for l in leads.values() if l.get("direct_urls")]
        self.assertEqual(len(direct), 1)                                  # 報道のページは公式の候補にしない
        self.assertIn("2026年12月21日", call.calls[0])
        self.assertEqual(len(call.calls), 2)
        with self.cfg(), mock.patch("pipeline.ai.searches_left", return_value=100):
            self.assertEqual(discover.search_discovery(state, T + timedelta(hours=1), call), [])   # 2時間あける
        self.assertEqual(len(call.calls), 2)

    def test_keeps_searches_for_confirmation_and_rests_at_night(self):
        call = fake_call([])
        with self.cfg(), mock.patch("pipeline.ai.searches_left", return_value=40):
            discover.search_discovery({}, T, call)
        with self.cfg(), mock.patch("pipeline.ai.searches_left", return_value=100):
            discover.search_discovery({}, T.replace(hour=3), call)
        self.assertEqual(call.calls, [])


class AlertDiscoveryTest(unittest.TestCase):
    def test_alert_items_become_leads(self):
        state = {}
        items = [{"title": "外部委託先システムへの不正アクセスによるお客さま情報の漏えいについて", "url": "https://www.sompo-japan.example.co.jp/a.pdf"},
                 {"title": "見本社、不正アクセスで顧客情報流出の可能性", "url": "https://www.nikkei.com/article/1"},
                 {"title": "年末年始の営業のお知らせ", "url": "https://www.example.co.jp/info"}]
        ids = discover.alert_discovery(state, T, items)
        self.assertEqual(len(ids), 2)
        self.assertEqual(sum(1 for l in state["leads"].values() if l.get("direct_urls")), 1)   # 報道は公式の候補にしない
        self.assertTrue(all("google-alert" in l["sources"] for l in state["leads"].values()))


class OddLeadTest(unittest.TestCase):
    def test_leads_without_all_fields_do_not_stop_intake(self):
        state = {"leads": {"v-1": {"title": "見本（i-entryへの不正アクセス）", "urls": ["https://www.mihon.co.jp/a"], "status": "checking",
                                   "first_seen": T.isoformat(), "source": "vendor"}}}
        ids = discover.alert_discovery(state, T, [{"title": "見本社に不正アクセス、顧客情報が流出", "url": "https://www.example.co.jp/n/1"}])
        self.assertEqual(len(ids), 1)


class NoFetchTest(unittest.TestCase):
    def test_yahoo_news_and_sns_pages_are_not_opened(self):
        from pipeline import confirm

        class P:
            calls = []

            def fetch(self, url, *a):
                self.calls.append(url)
                return {"text": ""}
        p = P()
        for u in ("https://news.yahoo.co.jp/articles/1", "https://x.com/i/trending/1", "https://twitter.com/a/status/1"):
            self.assertEqual(confirm.article_candidates(p, u), [])
        self.assertEqual(p.calls, [])


class AlertCapTest(unittest.TestCase):
    def test_daily_cap_on_new_alert_leads(self):
        state = {}
        names = ["青空商事", "北斗電機", "若葉食品", "銀河通販", "大地建設", "港町銀行"]
        items = [{"title": f"{n}に不正アクセス（{n}）", "url": f"https://www.example{i}.co.jp/n"} for i, n in enumerate(names)]
        with mock.patch("pipeline.discover.ALERT_DAILY_NEW", 4), mock.patch("pipeline.outbound.notify_operator") as notify:
            ids = discover.alert_discovery(state, T, items)
        self.assertEqual(len(ids), 4)
        notify.assert_called_once()


class ReadCostTest(unittest.TestCase):
    def test_small_model_for_notices_without_money(self):
        from pipeline import ai, extract
        used = []

        def call(model, system, user, purpose, **kw):
            used.append((model, purpose, len(user)))
            return {"content": [{"type": "text", "text": "{}"}]}
        menu = "メニュー " * 2000
        extract.read(menu + "不正アクセスによる個人情報漏えいのお詫び。当社は…", "https://x.co.jp/1", call=call)
        extract.read("不正アクセスのお詫び。お見舞いとしてQUOカード500円分をお送りします。", "https://x.co.jp/2", call=call)
        self.assertEqual(used[0][:2], (ai.SMALL, "read_small"))
        self.assertEqual(used[1][:2], (ai.LARGE, "read"))
        self.assertLess(used[0][2], 2000)                    # 本文の前のメニューは読まない


if __name__ == "__main__":
    unittest.main()
