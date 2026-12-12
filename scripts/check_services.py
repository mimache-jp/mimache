"""見張る会社の候補を確かめる（GitHub Actions の check-services で動かす）。

会社ごとに次を確かめ、結果を JSON に書く。data/services.json には自動では書き込まない（運営者・作業者が結果を見て入れる）。
1. robots.txt：巡回用の名前（mimache-bot）で、お知らせ一覧の URL を読んでよいか（robots.txt を確かめられないときは「入れない」）
2. 規約：公式サイトの利用規約などのページに、ロボット・クローラーによる収集を禁じる文がないか（あれば「入れない」）
3. お知らせ一覧：公式ドメインの URL が 200 で返り、日付つきの題名が並んでいるか。RSS があれば使う
相手のサイトに負担をかけないよう、同じサイトへの取得は1.5秒以上あけ、1社あたり最大8回まで。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / "config" / "public.json").read_text(encoding="utf-8"))
UA = f"mimache-bot/1.0 (+{CONFIG['worker_url']}/)"
BOT = "mimache-bot"
DATE = re.compile(r"20[12]\d\s*[年./-]\s*\d{1,2}\s*[月./-]\s*\d{1,2}")
NEWS_LINK = re.compile(r"news|release|press|topics|information|/info|notice|oshirase|お知らせ|ニュース|プレス|新着|リリース", re.I)
TERMS_LINK = re.compile(r"利用規約|ご利用にあたって|サイトのご利用|サイトポリシー|ご利用条件|当サイトについて|このサイトについて|サイト利用|ウェブサイトのご利用|Webサイトのご利用|ホームページのご利用")
BAN = re.compile(r"(ロボット|クローラ|クローリング|スクレイピング|自動的に(?:収集|取得|アクセス)|自動化された(?:手段|方法|プログラム)|機械的(?:な方法)?に(?:収集|取得)|プログラム等?を用いて)"
                 r"[^。]{0,80}?(禁止|禁じ|ご遠慮|お断り|認めて(?:おり)?ません|行わないで)")
MAX_PER_COMPANY = 8
_last: dict[str, float] = {}


class Budget(Exception):
    pass


def get(url: str, n: list[int], timeout: int = 20) -> tuple[int, str, str]:
    """(status, content-type, 本文)。同じサイトへの取得は1.5秒以上あける。"""
    if n[0] >= MAX_PER_COMPANY:
        raise Budget()
    n[0] += 1
    host = urllib.parse.urlsplit(url).hostname or ""
    wait = 1.5 - (time.time() - _last.get(host, 0))
    if wait > 0:
        time.sleep(wait)
    _last[host] = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/rss+xml,application/xml;q=0.9,*/*;q=0.5"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(2_000_000)
            ctype = r.headers.get("content-type", "")
            m = re.search(r"charset=([\w-]+)", ctype)
            enc = m.group(1) if m else None
            if not enc:
                mm = re.search(rb'<meta[^>]+charset=["\']?([\w-]+)', raw[:4000], re.I)
                enc = mm.group(1).decode() if mm else "utf-8"
            try:
                return r.status, ctype, raw.decode(enc, "replace")
            except LookupError:
                return r.status, ctype, raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, "", ""
    except Exception as e:  # 接続できない・時間切れ
        return 0, "", str(e)[:120]


_robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}


def robots_ok(url: str, n: list[int]) -> tuple[bool, str]:
    p = urllib.parse.urlsplit(url)
    base = f"{p.scheme}://{p.netloc}"
    if base not in _robots:
        status, _, body = get(base + "/robots.txt", n)
        rp = urllib.robotparser.RobotFileParser()
        if status == 200:
            rp.parse(body.splitlines())
        elif status in (401, 403):
            rp.disallow_all = True
        elif 400 <= status < 500:
            rp.allow_all = True
        else:
            _robots[base] = None
            return False, f"robots.txt を確かめられない（{status or body[:60]}）"
        _robots[base] = rp
    rp = _robots[base]
    if rp is None:
        return False, "robots.txt を確かめられない"
    return (True, "") if rp.can_fetch(BOT, url) else (False, "robots.txt で巡回が禁止されている")


def same_site(url: str, domain) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in ([domain] if isinstance(domain, str) else domain))


def links(html: str, base: str) -> list[tuple[str, str]]:
    out = []
    for m in re.finditer(r'<a\b[^>]*href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', html, re.S | re.I):
        text = re.sub(r"<[^>]+>|\s+", " ", m.group(2)).strip()
        out.append((urllib.parse.urljoin(base, m.group(1)), text))
    return out


def news_page_ok(status: int, ctype: str, body: str) -> tuple[bool, str]:
    if status != 200:
        return False, f"HTTP {status or body[:60]}"
    if "<item" in body or "<entry" in body:
        return True, "RSS"
    dates = len(DATE.findall(body))
    return (dates >= 3, f"日付 {dates}件")


def terms_check(top_html: str, top_url: str, domain: str, n: list[int]) -> tuple[bool, str]:
    """規約などのページに、ロボットによる収集を禁じる文がないか。見つかればその文を返す。"""
    cands = [u for u, t in links(top_html, top_url) if TERMS_LINK.search(t) and same_site(u, domain)][:2]
    for u in cands:
        ok, _ = robots_ok(u, n)
        if not ok:
            continue
        status, _, body = get(u, n)
        text = re.sub(r"<[^>]+>|\s+", "", body)
        m = BAN.search(text)
        if m:
            return False, text[max(0, m.start() - 20):m.end() + 10]
    return True, f"確かめたページ {len(cands)}件"


def check(c: dict) -> dict:
    n = [0]
    domain = c["domain"]
    official = [domain, *c.get("also", [])]
    res = {"id": c["id"], "name": c["name"], "ok": False, "news_pages": [], "rss": [], "notes": []}
    try:
        top_url, top_html = None, ""
        for t in (f"https://www.{domain}/", f"https://{domain}/"):
            if not robots_ok(t, n)[0]:
                continue
            status, _, body = get(t, n)
            if status == 200:
                top_url, top_html = t, body
                break
        if top_url:
            ok, note = terms_check(top_html, top_url, domain, n)
            if not ok:
                res["notes"].append(f"規約で禁止の可能性：{note}")
                res["excluded"] = "規約"
                return res
        tried = list(dict.fromkeys(c.get("urls") or []))
        if top_url:
            tried += [u for u, t in links(top_html, top_url) if same_site(u, domain) and (NEWS_LINK.search(u) or NEWS_LINK.search(t)) and u.startswith("https://")][:4]
        for u in dict.fromkeys(tried):
            if not same_site(u, official):
                res["notes"].append(f"{u}：公式ドメインでない")
                continue
            ok, why = robots_ok(u, n)
            if not ok:
                res["notes"].append(f"{u}：{why}")
                if "禁止" in why:
                    res["excluded"] = "robots.txt"
                continue
            status, ctype, body = get(u, n)
            ok, why = news_page_ok(status, ctype, body)
            res["notes"].append(f"{u}：{why}")
            if ok:
                (res["rss"] if why == "RSS" else res["news_pages"]).append(u)
                m = re.search(r'<link[^>]+type=["\']application/(?:rss|atom)\+xml["\'][^>]*href=["\']([^"\']+)', body, re.I)
                if m and not res["rss"]:
                    rss = urllib.parse.urljoin(u, m.group(1))
                    if same_site(rss, official) and robots_ok(rss, n)[0]:
                        s2, c2, b2 = get(rss, n)
                        if news_page_ok(s2, c2, b2) == (True, "RSS"):
                            res["rss"].append(rss)
                break
    except Budget:
        res["notes"].append("取得の回数の上限（1社8回）に達した")
    res["ok"] = bool(res["news_pages"] or res["rss"]) and not res.get("excluded")
    if res["ok"]:
        res.pop("excluded", None)
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file", nargs="?", default=str(ROOT / "tools" / "services" / "candidates.json"))
    ap.add_argument("--out", default="check-result.json")
    a = ap.parse_args()
    cands = json.loads(Path(a.file).read_text(encoding="utf-8"))["candidates"]
    results = []
    for c in cands:
        r = check(c)
        results.append(r)
        mark = "OK " if r["ok"] else ("除外" if r.get("excluded") else "NG ")
        print(f"{mark} {c['id']:<16} {c['name']}  {' '.join(r['news_pages'] + r['rss'])}  {' / '.join(r['notes'][-2:])[:200]}", flush=True)
    Path(a.out).write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"== OK {sum(r['ok'] for r in results)}社・除外 {sum(bool(r.get('excluded')) for r in results)}社・確かめられない "
          f"{sum(not r['ok'] and not r.get('excluded') for r in results)}社 ==")
    return 0


if __name__ == "__main__":
    sys.exit(main())
