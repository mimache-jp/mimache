"""発表の収集。各社の公式ニュース（RSSまたは一覧ページ）を巡回し、
漏えい・お詫びに関係しそうな新しい記事だけを候補にする。

報道（Googleニュースの検索RSS）は「見落としの検知」にだけ使い、
配信の根拠には必ず公式ページを使う。
"""
from __future__ import annotations

import urllib.parse
import xml.etree.ElementTree as ET

from . import verify
from .common import DATA, STATE, html_to_text, http_get, load_json, log_event, save_json, sha

LEAK_WORDS = ["漏えい", "漏洩", "流出", "不正アクセス", "不正ログイン", "サイバー攻撃", "ランサムウェア", "個人情報"]
COMP_WORDS = ["お詫び", "見舞", "補償", "QUOカード", "クオカード", "ポイント", "集団訴訟", "返金"]


def looks_relevant(title: str) -> bool:
    return any(w in title for w in LEAK_WORDS) or ("お詫び" in title and "個人情報" in title)


def parse_rss(xml_text: str) -> list[tuple[str, str]]:
    """(link, title) の一覧。RSS 2.0 と Atom の両方を読む。"""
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


def official_candidates(company: dict) -> list[tuple[str, str]]:
    found = []
    for url in company.get("rss", []):
        try:
            found += parse_rss(http_get(url))
        except Exception as e:  # 1社の失敗で全体を止めない
            log_event("fetch_error", url=url, error=str(e)[:200])
    for url in company.get("news_pages", []):
        try:
            _, links = html_to_text(http_get(url))
            found += [(urllib.parse.urljoin(url, h), t) for h, t in links if h]
        except Exception as e:
            log_event("fetch_error", url=url, error=str(e)[:200])
    # 公式ドメインのものだけ残す
    return [(l, t) for l, t in found if verify.domain_ok(l, company["domains"]) and looks_relevant(t)]


def news_watch(services: dict) -> list[dict]:
    """報道から、登録サービス名を含む漏えいニュースを拾う（見落とし検知用）。"""
    hits = []
    for q in ["見舞金 漏えい", "個人情報 流出 お詫び", "不正アクセス 補償"]:
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": q, "hl": "ja", "gl": "JP", "ceid": "JP:ja"})
        try:
            items = parse_rss(http_get(url))
        except Exception as e:
            log_event("fetch_error", url=url, error=str(e)[:200])
            continue
        for link, title in items:
            matched = [sid for sid, s in services.items() if any(k in title for k in s["keywords"])]
            hits.append({"title": title, "link": link, "services": matched})
    return hits


def collect() -> list[dict]:
    services = load_json(DATA / "services.json", {})
    seen = load_json(STATE / "seen.json", {})
    new = []
    for sid, s in services.items():
        for link, title in official_candidates(s):
            key = sha(link)
            if key in seen:
                continue
            seen[key] = {"link": link, "title": title, "service_id": sid}
            new.append({"service_id": sid, "url": link, "title": title})
    # 報道で拾ったのに公式の候補がないもの → 月報で知らせる（会社の巡回先の追加漏れ）
    official_sids = {c["service_id"] for c in new}
    for h in news_watch(services):
        key = "news:" + sha(h["link"])
        if key in seen:
            continue
        seen[key] = {"title": h["title"]}
        if not h["services"]:
            log_event("news_unmatched", title=h["title"][:120])
        for sid in h["services"]:
            if sid not in official_sids:
                log_event("news_without_official", service_id=sid, title=h["title"][:120])
    save_json(STATE / "seen.json", seen)
    return new
