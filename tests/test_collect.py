import gzip
import json
import tempfile
import unittest
import urllib.parse
from datetime import datetime
from pathlib import Path
from unittest import mock

from pipeline import collect, common

ROOT = Path(__file__).resolve().parent.parent
SERVICES = json.loads((ROOT / "data" / "services.json").read_text(encoding="utf-8"))

LIST = """<ul>
<li><a href="/news/1.html">新サービスのお知らせ</a></li>
<li><a href="/news/2.html">不正アクセスによる個人情報漏えいに関するお詫び</a></li>
<li><a href="https://evil.example/x">個人情報流出のお知らせ</a></li>
</ul>"""
ONE = {"one": {"name": "会社A", "category": "その他", "keywords": ["会社A"], "domains": ["a.co.jp"],
               "rss": [], "news_pages": ["https://www.a.co.jp/news/"]}}


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.slept = []

    def sleep(self, s):
        self.slept.append(s)
        self.t += s

    def clock(self):
        return self.t


class ServicesDataTest(unittest.TestCase):
    """data/services.json の巡回先の形。"""

    def test_37_services_and_every_url_is_official_https(self):
        self.assertEqual(len(SERVICES), 37)
        for sid, s in SERVICES.items():
            urls = s["rss"] + s["news_pages"]
            self.assertEqual(len(urls), len(set(urls)), sid)
            for u in urls:
                p = urllib.parse.urlsplit(u)
                self.assertEqual(p.scheme, "https", u)
                self.assertTrue(any(p.netloc == d or p.netloc.endswith("." + d) for d in s["domains"]),
                                f"{sid}: {u} は公式ドメイン {s['domains']} の外")

    def test_services_without_sources_say_why(self):
        for sid, s in SERVICES.items():
            if not (s["rss"] or s["news_pages"]):
                self.assertTrue(s.get("crawl_note"), f"{sid}: 巡回先がない理由（crawl_note）を書く")
            else:
                self.assertNotIn("crawl_note", s, sid)

    def test_load_on_each_site_is_small(self):
        # 1回の巡回（30分ごと）で同じサイトに行くのは多くても robots.txt＋数ページ
        self.assertEqual(collect.CRAWL_EVERY_HOURS, 2)
        self.assertGreaterEqual(collect.HOST_GAP_SECONDS, 5)
        self.assertLessEqual(collect.LIST_MAX_BYTES, 2_000_000)
        hosts = {}
        for s in SERVICES.values():
            for u in set(s["rss"] + s["news_pages"]):
                hosts.setdefault(urllib.parse.urlsplit(u).netloc, set()).add(u)
        self.assertLessEqual(max(len(v) for v in hosts.values()), 3)


class PoliteTest(unittest.TestCase):
    def polite(self, robots=(200, ""), pages=None):
        self.c = FakeClock()
        self.gets = []
        pages = pages or {}

        def get(url):
            self.gets.append(url)
            return pages.get(url, LIST)
        return collect.Polite(sleep=self.c.sleep, clock=self.c.clock,
                              fetch_robots=lambda url: robots, get=get)

    def test_robots_disallow_is_respected(self):
        p = self.polite((200, "User-agent: *\nDisallow: /news/\n"))
        with self.assertRaises(collect.Skip):
            p.get("https://www.a.co.jp/news/")
        self.assertEqual(self.gets, [])
        p.get("https://www.a.co.jp/info/")
        self.assertEqual(self.gets, ["https://www.a.co.jp/info/"])

    def test_robots_for_our_bot_name(self):
        p = self.polite((200, "User-agent: mimache-bot\nDisallow: /\n\nUser-agent: *\nAllow: /\n"))
        with self.assertRaises(collect.Skip):
            p.get("https://www.a.co.jp/news/")

    def test_missing_robots_allows_but_unreachable_robots_skips(self):
        self.polite((404, "")).get("https://www.a.co.jp/news/")
        with self.assertRaises(collect.Skip):
            self.polite((503, "")).get("https://www.a.co.jp/news/")

    def test_gap_between_requests_to_the_same_site_and_crawl_delay(self):
        p = self.polite((200, "User-agent: *\nCrawl-delay: 30\nDisallow:\n"))
        p.get("https://www.a.co.jp/1")
        p.get("https://www.a.co.jp/2")
        self.assertEqual(self.c.slept, [30, 30])     # robots.txt → 1 → 2 の間を30秒ずつ
        p.get("https://www.b.co.jp/1")                # 別のサイトは a の待ち時間に関係なく、robots.txt → 1 の間だけ待つ
        self.assertEqual(self.c.slept, [30, 30, 30])

    def test_follows_meta_refresh_on_the_same_site_once(self):
        p = self.polite((404, ""), {
            "https://www.a.co.jp/info/": '<meta http-equiv="refresh"content="0;URL=/info/2026/">',
            "https://www.a.co.jp/x/": '<meta http-equiv="refresh" content="0; url=https://other.example/">'})
        self.assertEqual(p.get("https://www.a.co.jp/info/"), LIST)
        self.assertEqual(self.gets, ["https://www.a.co.jp/info/", "https://www.a.co.jp/info/2026/"])
        p.get("https://www.a.co.jp/x/")
        self.assertNotIn("https://other.example/", self.gets)


class DueTest(unittest.TestCase):
    def test_each_source_once_per_two_hours(self):
        url = "https://www.a.co.jp/news/"
        base = datetime(2026, 12, 12, 0, 0, tzinfo=common.JST).timestamp()
        hits = [collect.due(url, datetime.fromtimestamp(base + i * 1800, common.JST)) for i in range(48)]
        self.assertEqual(sum(hits), 12)              # 1日に12回（2時間に1回）
        self.assertTrue(collect.due(url, datetime.now(common.JST), crawl_all=True))

    def test_reads_again_when_a_turn_was_missed(self):
        t = datetime(2026, 12, 12, 12, 0, tzinfo=common.JST)
        self.assertTrue(collect.due("https://www.a.co.jp/news/", t, last={"at": "2026-12-12T07:00:00+09:00"}))

    def test_failed_source_is_tried_once_a_day(self):
        url = "https://www.a.co.jp/news/"
        t = datetime(2026, 12, 12, 12, 0, tzinfo=common.JST)
        failed = {"at": "2026-12-12T01:00:00+09:00", "last_ok": False}
        base = t.timestamp()
        self.assertFalse(any(collect.due(url, datetime.fromtimestamp(base + i * 1800, common.JST), last=failed) for i in range(20)))
        self.assertTrue(collect.due(url, datetime(2026, 12, 13, 1, 30, tzinfo=common.JST), last=failed))


class CollectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "data").mkdir()
        (root / "data" / "services.json").write_text(json.dumps(ONE, ensure_ascii=False), encoding="utf-8")
        self.patches = [mock.patch.object(common, "DATA", root / "data"),
                        mock.patch.object(common, "STATE", root / "state"),
                        mock.patch.object(collect, "news_watch", return_value=[])]
        for p in self.patches:
            p.start()
        self.root = root
        self.page = LIST

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def run_once(self):
        c = FakeClock()
        polite = collect.Polite(sleep=c.sleep, clock=c.clock, fetch_robots=lambda u: (404, ""), get=lambda u: self.page)
        with mock.patch("builtins.print"):
            return collect.collect(crawl_all=True, polite=polite)

    def test_first_read_only_marks_existing_articles_then_new_ones_become_candidates(self):
        self.assertEqual(self.run_once(), [])        # 初回：今ある記事は送らない
        self.assertEqual(self.run_once(), [])
        self.page = LIST + '<a href="/news/3.html">ランサムウェア被害による情報流出の可能性について</a>'
        new = self.run_once()
        self.assertEqual(new, [{"service_id": "one", "url": "https://www.a.co.jp/news/3.html",
                                "title": "ランサムウェア被害による情報流出の可能性について"}])
        seen = json.loads((self.root / "state" / "seen.json").read_text(encoding="utf-8"))
        self.assertTrue(seen["sources"]["https://www.a.co.jp/news/"]["ok"])
        self.assertFalse(any("evil.example" in v.get("link", "") for v in seen["items"].values()))  # 公式ドメインの外は扱わない

    def test_failed_first_read_is_retried_as_first(self):
        self.page = "<p>JavaScript を有効にしてください</p>"
        self.run_once()
        self.page = LIST
        self.assertEqual(self.run_once(), [])        # 初めて取れた回も既読にするだけ

    def test_report_lists_each_company(self):
        c = FakeClock()
        polite = collect.Polite(sleep=c.sleep, clock=c.clock, fetch_robots=lambda u: (200, "User-agent: *\nDisallow: /news/"),
                                get=lambda u: LIST)
        with mock.patch("builtins.print") as pr:
            collect.collect(crawl_all=True, polite=polite)
        out = "\n".join(str(a.args[0]) for a in pr.call_args_list)
        self.assertIn("会社A：取れない（robots.txt で巡回が禁止されている）", out)


class HttpTest(unittest.TestCase):
    def test_shift_jis_alias_and_meta_charset(self):
        raw = "重要なお知らせ".encode("cp932")
        self.assertEqual(common.decode_body(raw, "Windows-31J"), "重要なお知らせ")
        self.assertEqual(common.decode_body(b'<meta charset="Shift_JIS">' + raw, None)[-7:], "重要なお知らせ")

    def test_gzip_and_size_limit(self):
        body = ("あ" * 1000).encode("utf-8")

        class R:
            status = 200
            headers = mock.Mock()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n):
                return gzip.compress(body)[:n]
        R.headers.get = lambda k, d=None: "gzip" if k == "Content-Encoding" else d
        R.headers.get_content_charset = lambda: "utf-8"
        with mock.patch("urllib.request.urlopen", return_value=R()) as op:
            self.assertEqual(common.http_get("https://www.a.co.jp/", max_bytes=300), "あ" * 100)
        self.assertEqual(op.call_args.args[0].get_header("Accept-encoding"), "gzip")


if __name__ == "__main__":
    unittest.main()
