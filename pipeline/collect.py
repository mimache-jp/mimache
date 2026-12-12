"""発表の収集。各社の公式ニュース（RSSまたは一覧ページ）を巡回し、
漏えい・お詫びに関係しそうな新しい記事だけを候補にする。

報道（Googleニュースの検索RSS）は「見落としの検知」にだけ使い、
配信の根拠には必ず公式ページを使う。

相手のサイトに負担をかけないための決まり：
- 1つの巡回先（RSS・一覧ページ）を読むのは2時間に1回（30分ごとの巡回で、巡回先を4つの組に分けて順に読む）
- 読む前に毎回 robots.txt を確かめ、禁止されていれば読まない。robots.txt が読めない（5xx・接続できない）ときも、その回は読まない
- 同じサイトへの連続アクセスは5秒以上あける（robots.txt の Crawl-delay があればそれに従う）
- 前回取れなかった巡回先（403・応答なしなど）は、1日1回だけ試す
- gzip で受け取り、1ページ2MBより先は読まない。1つの URL は1回の巡回で1回だけ読む（複数のサービスで同じ URL を使っても）
- 初めて読む巡回先は、いま載っている記事を「既読」にするだけで候補にしない（過去の発表を新着として送らない）
"""
from __future__ import annotations

import re
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
import zlib
from datetime import timedelta

from . import common, verify
from .common import UA, env, html_to_text, http_get, load_json, log_event, now, save_json, sha

LEAK_WORDS = ["漏えい", "漏洩", "流出", "不正アクセス", "不正ログイン", "サイバー攻撃", "ランサムウェア", "個人情報"]
COMP_WORDS = ["お詫び", "見舞", "補償", "QUOカード", "クオカード", "ポイント", "集団訴訟", "返金"]

BOT_NAME = "mimache-bot"
SLOT_MINUTES = 30           # 巡回の間隔（Worker の Cron）
CRAWL_EVERY_HOURS = 2       # 1つの巡回先を読む間隔
SLOTS = CRAWL_EVERY_HOURS * 60 // SLOT_MINUTES
HOST_GAP_SECONDS = 5        # 同じサイトへの連続アクセスの間隔
MAX_CRAWL_DELAY = 120       # robots.txt の Crawl-delay に従う上限
LIST_MAX_BYTES = 2_000_000  # 一覧ページ1つあたりの読み込み量の上限
RETRY_FAILED_HOURS = 24     # 取れなかった巡回先を次に試すまでの時間


class Skip(Exception):
    """robots.txt などの理由で、この回は読まない。"""


def looks_relevant(title: str) -> bool:
    return any(w in title for w in LEAK_WORDS) or ("お詫び" in title and "個人情報" in title)


def parse_rss(xml_text: str) -> list[tuple[str, str]]:
    """(link, title) の一覧。RSS 2.0・RSS 1.0（RDF）・Atom を読む。"""
    out = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out
    for item in root.iter():
        tag = item.tag.split("}")[-1]
        if tag not in ("item", "entry"):
            continue
        title = link = ""
        for c in item:
            ctag = c.tag.split("}")[-1]
            if ctag == "title":
                title = (c.text or "").strip()
            elif ctag == "link":
                link = (c.text or c.attrib.get("href") or "").strip()
        if link:
            out.append((link, title))
    return out


_REFRESH = re.compile(r"""<meta[^>]+http-equiv=["']?refresh["']?[^>]*content=["']?\s*\d+\s*;\s*(?:url\s*=\s*)?([^"'>\s]+)""", re.I)


def meta_refresh(html: str, base: str) -> str | None:
    """「この年の一覧へ移動」だけの小さなページ（meta refresh）の行き先。同じサイトの中だけ。"""
    if len(html) > 5000:
        return None
    m = _REFRESH.search(html)
    if not m:
        return None
    url = urllib.parse.urljoin(base, m.group(1))
    return url if urllib.parse.urlsplit(url).netloc == urllib.parse.urlsplit(base).netloc else None


def fetch_status(url: str, timeout: int = 15) -> tuple[int, str]:
    """robots.txt 用。HTTP エラーも状態コードとして返す。"""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(500_000)
            if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                raw = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(raw, 500_000)
            return r.status, common.decode_body(raw, r.headers.get_content_charset())
    except urllib.error.HTTPError as e:
        return e.code, ""


class Polite:
    """robots.txt の確認と、サイトごとのアクセス間隔を受け持つ。"""

    def __init__(self, sleep=time.sleep, clock=time.monotonic, fetch_robots=fetch_status, get=None, fetcher=None):
        self.sleep, self.clock, self.fetch_robots = sleep, clock, fetch_robots
        if fetcher is None and get is not None:
            fetcher = lambda url, etag=None, last_modified=None: {"status": 200, "text": get(url), "pdf": False}
        self.fetcher = fetcher or (lambda url, etag=None, last_modified=None: common.http_fetch(
            url, max_bytes=LIST_MAX_BYTES, etag=etag, last_modified=last_modified))
        self.robots: dict[str, object] = {}
        self.last: dict[str, float] = {}

    def _wait(self, host: str, gap: float) -> None:
        if host in self.last:
            rest = gap - (self.clock() - self.last[host])
            if rest > 0:
                self.sleep(rest)
        self.last[host] = self.clock()

    def _rules(self, url: str):
        """RobotFileParser（規則あり）・None（制限なし）・False（確かめられない）。"""
        p = urllib.parse.urlsplit(url)
        host = p.netloc
        if host not in self.robots:
            self._wait(host, HOST_GAP_SECONDS)
            try:
                status, text = self.fetch_robots(f"{p.scheme}://{host}/robots.txt")
            except Exception:
                status, text = 0, ""
            if 200 <= status < 300:
                rp = urllib.robotparser.RobotFileParser()
                rp.parse(text.splitlines())
                self.robots[host] = rp
            elif 400 <= status < 500:
                self.robots[host] = None   # robots.txt がない（RFC 9309：制限なし）
            else:
                self.robots[host] = False
        return self.robots[host]

    def gap(self, url: str) -> float:
        rules = self._rules(url)
        delay = rules.crawl_delay(BOT_NAME) if rules else None
        return max(HOST_GAP_SECONDS, min(float(delay or 0), MAX_CRAWL_DELAY))

    def allowed(self, url: str) -> bool:
        rules = self._rules(url)
        return rules is not False and (rules is None or rules.can_fetch(BOT_NAME, url))

    def fetch(self, url: str, cache: dict | None = None) -> dict:
        """robots.txt を確かめ、間隔をあけて条件付き取得する。cache は前回の etag / last_modified。"""
        rules = self._rules(url)
        if rules is False:
            raise Skip("robots.txt を確かめられない")
        if rules is not None and not rules.can_fetch(BOT_NAME, url):
            raise Skip("robots.txt で巡回が禁止されている")
        host = urllib.parse.urlsplit(url).netloc
        self._wait(host, self.gap(url))
        cache = cache or {}
        res = self.fetcher(url, etag=cache.get("etag"), last_modified=cache.get("last_modified"))
        nxt = meta_refresh(res.get("text", ""), url) if res.get("status") == 200 and not res.get("pdf") else None
        if nxt and nxt != url:
            if rules is not None and not rules.can_fetch(BOT_NAME, nxt):
                raise Skip("robots.txt で巡回が禁止されている")
            self._wait(host, self.gap(url))
            res = self.fetcher(nxt)
        return res

    def get(self, url: str) -> str:
        return self.fetch(url).get("text", "")


def due(url: str, t, crawl_all: bool = False, last: dict | None = None) -> bool:
    """この回にこの巡回先を読むか。URL ごとに決まった組で、2時間に1回。取りこぼした回があれば次の回に読む。"""
    if crawl_all:
        return True
    if last and last.get("last_ok") is False:   # 前回取れなかった（403・応答なしなど）巡回先は1日1回だけ試す
        return last.get("at", "") < (t - timedelta(hours=RETRY_FAILED_HOURS)).isoformat()
    if last and last.get("at", "") < (t - timedelta(hours=CRAWL_EVERY_HOURS * 2)).isoformat():
        return True
    slot = int(t.timestamp() // (SLOT_MINUTES * 60)) % SLOTS
    return int(sha(url), 16) % SLOTS == slot


def fetch_source(polite: Polite, kind: str, url: str, cache: dict | None = None) -> dict:
    try:
        res = polite.fetch(url, cache)
        if res.get("status") == 304:
            return {"ok": True, "unchanged": True, "note": "", "links": [],
                    "etag": res.get("etag"), "last_modified": res.get("last_modified")}
        body = res.get("text", "")
        if kind == "rss":
            links = parse_rss(body)
        else:
            _, raw = html_to_text(body)
            links = [(urllib.parse.urljoin(url, h), t) for h, t in raw if h and t]
    except Skip as e:
        log_event("fetch_skip", url=url, reason=str(e))
        return {"ok": False, "note": str(e), "links": []}
    except urllib.error.HTTPError as e:
        log_event("fetch_error", url=url, error=f"HTTP {e.code}")
        return {"ok": False, "note": f"HTTP {e.code}", "links": []}
    except Exception as e:  # 1社の失敗で全体を止めない
        log_event("fetch_error", url=url, error=str(e)[:200])
        return {"ok": False, "note": (type(e).__name__ + " " + str(e))[:120], "links": []}
    if not links:
        return {"ok": False, "note": "記事のリンクが見つからない（画面を JavaScript で作っている可能性）", "links": []}
    return {"ok": True, "note": "", "links": links, "etag": res.get("etag"), "last_modified": res.get("last_modified")}


def print_report(services: dict, fetched: dict) -> None:
    """各社の取得結果（Actions のログに出す。利用者の情報は含まない）。"""
    print("== 巡回先の取得結果 ==")
    for sid, s in services.items():
        urls = s.get("rss", []) + s.get("news_pages", [])
        if not urls:
            print(f"- {s['name']}：巡回先なし（{s.get('crawl_note', '未設定')}）")
            continue
        for url in urls:
            r = fetched.get(url)
            if r is None:
                print(f"- {s['name']}：今回は読む回ではない {url}")
            elif r.get("unchanged"):
                print(f"- {s['name']}：取れた（前回から変化なし） {url}")
            elif r["ok"]:
                rel = sum(1 for l, t in r["links"] if verify.domain_ok(l, s["domains"]) and looks_relevant(t))
                first = "（初回：既読にしただけ）" if r.get("first") else ""
                print(f"- {s['name']}：取れた {len(r['links'])}件・漏えい等の見出し {rel}件{first} {url}")
            else:
                print(f"- {s['name']}：取れない（{r['note']}） {url}")


def collect(crawl_all: bool | None = None, polite: Polite | None = None, services: dict | None = None) -> list[dict]:
    """各社の公式のお知らせ一覧・RSS から、漏えいに関係しそうな新しい記事を候補にする（公式ページなので確認済み）。"""
    if crawl_all is None:
        crawl_all = env("CRAWL_ALL") == "1"
    if services is None:
        services = common.load_services()
    seen = load_json(common.STATE / "seen.json", {})
    items = seen.setdefault("items", {})
    sources = seen.setdefault("sources", {})
    polite = polite or Polite()
    t = now()

    fetched: dict[str, dict] = {}
    for s in services.values():
        for kind, urls in (("rss", s.get("rss", [])), ("page", s.get("news_pages", []))):
            for url in urls:
                if url in fetched or not due(url, t, crawl_all, sources.get(url)):
                    continue
                r = fetch_source(polite, kind, url, sources.get(url))
                r["first"] = r["ok"] and not sources.get(url, {}).get("ok")
                fetched[url] = r

    new = []
    for sid, s in services.items():
        for url in s.get("rss", []) + s.get("news_pages", []):
            r = fetched.get(url)
            if not r or not r["ok"]:
                continue
            for link, title in r["links"]:
                if not (verify.domain_ok(link, s["domains"]) and looks_relevant(title)):
                    continue
                key = sha(f"{sid} {link}")
                if key in items:
                    continue
                items[key] = {"link": link, "title": title[:120], "service_id": sid, "at": t.isoformat()}
                if not r["first"]:
                    new.append({"service_id": sid, "url": link, "title": title})
    for url, r in fetched.items():
        prev = sources.get(url, {})
        sources[url] = {"at": t.isoformat(), "ok": r["ok"] or prev.get("ok", False), "last_ok": r["ok"], "note": r["note"],
                        "etag": r.get("etag") or prev.get("etag") if r["ok"] else None,
                        "last_modified": r.get("last_modified") or prev.get("last_modified") if r["ok"] else None}
    print_report(services, fetched)
    # 以前の版の報道の既読（Google ニュースは robots.txt で禁止されているので使わない）は消す
    for k in [k for k in items if k.startswith("news:")]:
        del items[k]
    sources.pop("news", None)
    save_json(common.STATE / "seen.json", seen)
    return new
