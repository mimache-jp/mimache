"""① 発見：漏えい事案の「手がかり」を広く集める（tracking-design.md 2.）。AI は使わない。

- 取得元は data/lead_sources.json（セキュリティ専門ニュースの RSS など）。30分ごとに、条件付き取得（ETag / If-Modified-Since）で読む
- 見出しのキーワードで、漏えいと関係ない記事（キャンペーン・採用・脆弱性の修正だけの記事など）を落とす
- URL の正規化と見出しの似ている度合いで、同じ事案の別記事を1件の手がかりにまとめる
- 記事の本文は保存しない（見出し・URL・日時だけ）。手がかりは事実として使わず、② 確認で公式ページが見つかったものだけを事案にする
"""
from __future__ import annotations

import re
import unicodedata
import urllib.parse
from datetime import timedelta

from . import common
from .common import html_to_text, load_json, log_event, now, save_json, sha

LEAK_WORDS = ["漏えい", "漏洩", "流出", "不正アクセス", "不正ログイン", "ランサム", "サイバー攻撃", "個人情報", "情報漏れ"]
HARD_WORDS = ["漏えい", "漏洩", "流出", "不正アクセス", "不正ログイン", "ランサム", "情報漏れ", "閲覧可能"]
EXCLUDE_WORDS = ["セミナー", "ウェビナー", "キャンペーン", "採用", "求人", "発売", "新製品", "新サービス", "提供開始",
                 "調査結果", "ランキング", "特集", "解説", "寄稿", "インタビュー", "イベント", "まとめ", "月例パッチ",
                 "資金調達", "受賞", "レポートを公開", "白書",
                 # 2026-12 の見直し（過去30日の not_leak から）：登壇・導入事例・月次のまとめ、個人情報保護委員会のサイトの案内ページ
                 "登壇", "導入", "Summary", "Executive", "等対応", "等の対応", "等報告", "リーフレット", "ハンドブック",
                 "パンフレット", "ガイドライン", "研修用", "相談ダイヤル", "名義の使", "改正個人情報保護法", "マンガで",
                 "レッスン", "考える週間", "懇談会", "活動方針", "監督方針", "委員会について", "庁舎"]
# 見出しが短すぎるもの（サイトの案内のリンクなど）は手がかりにしない。過去30日の漏えいの見出しはどれも20字以上
MIN_TITLE_CHARS = 14
VULN_WORDS = ["脆弱性", "アップデート", "パッチ", "修正版", "セキュリティ更新"]
TRACKING_PARAMS = ("utm_", "fbclid", "gclid", "yclid", "ref", "from", "cmpid")
SIMILAR = 0.5          # 見出しがこれ以上似ていれば同じ事案
DEDUPE_DAYS = 7        # 見出しで重複をまとめる期間
KEEP_DAYS = 30         # 手がかりを残す日数（重複のまとめに使う）
MAX_URLS = 5


def nfkc(t: str) -> str:
    return unicodedata.normalize("NFKC", t or "")


def is_lead_title(title: str) -> bool:
    """漏えい事案の手がかりになりそうな見出しか。"""
    t = nfkc(title)
    if len(t.strip()) < MIN_TITLE_CHARS:
        return False
    if not any(w in t for w in LEAK_WORDS):
        return False
    if any(w in t for w in EXCLUDE_WORDS):
        return False
    if any(w in t for w in VULN_WORDS) and not any(w in t for w in HARD_WORDS):
        return False
    return True


def normalize_url(url: str) -> str:
    p = urllib.parse.urlsplit((url or "").strip())
    host = (p.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    query = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
             if not k.lower().startswith(TRACKING_PARAMS)]
    path = p.path.rstrip("/") or "/"
    return f"{host}{path}" + ("?" + urllib.parse.urlencode(sorted(query)) if query else "")


def title_key(title: str) -> str:
    return re.sub(r"[\s\W_]+", "", nfkc(title)).lower()


def similarity(a: str, b: str) -> float:
    """見出しの似ている度合い（2文字ずつの組の重なり）。"""
    ga = {a[i:i + 2] for i in range(len(a) - 1)}
    gb = {b[i:i + 2] for i in range(len(b) - 1)}
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)


def company_hint(title: str) -> str | None:
    """「〜が流出 - 会社名」の形の見出しから会社名を取る（専門ニュースに多い形）。"""
    m = re.search(r"\s[-－‐]\s*([^-－‐]{2,40})\s*$", nfkc(title))
    return m.group(1).strip() if m else None


def add_lead(state: dict, title: str, url: str, source: str, t) -> tuple[str, bool]:
    """手がかりを足す。同じ URL・似た見出しの手がかりがあれば、そこにまとめる。返り値は (id, 新しいか)。"""
    leads = state.setdefault("leads", {})
    norm = normalize_url(url)
    for lid, l in leads.items():
        if norm in l["norm_urls"]:
            return lid, False
    key = title_key(title)
    since = (t - timedelta(days=DEDUPE_DAYS)).isoformat()
    for lid, l in leads.items():
        if l["first_seen"] >= since and similarity(key, l["key"]) >= SIMILAR:
            if len(l["urls"]) < MAX_URLS:
                l["urls"].append(url)
            l["norm_urls"].append(norm)
            if source not in l["sources"]:
                l["sources"].append(source)
            return lid, False
    lid = sha(norm)
    leads[lid] = {"title": title[:160], "key": key, "urls": [url], "norm_urls": [norm], "sources": [source],
                  "first_seen": t.isoformat(), "status": "new", "company": company_hint(title), "checks": 0}
    return lid, True


def prune(state: dict, t) -> None:
    old = (t - timedelta(days=KEEP_DAYS)).isoformat()
    leads = state.get("leads", {})
    for lid in [lid for lid, l in leads.items() if l["first_seen"] < old]:
        del leads[lid]


def lead_sources() -> list[dict]:
    return [s for s in load_json(common.DATA / "lead_sources.json", {}).get("sources", []) if s.get("enabled")]


def items_from(kind: str, url: str, body: str) -> list[tuple[str, str]]:
    from .collect import parse_rss
    if kind == "rss":
        return parse_rss(body)
    _, links = html_to_text(body)
    return [(urllib.parse.urljoin(url, h), tx) for h, tx in links if h and tx]


def discover(polite, t=None) -> list[str]:
    """取得元を読み、新しい手がかりの id を返す。状態は state/leads.json。"""
    t = t or now()
    state = load_json(common.STATE / "leads.json", {})
    feeds = state.setdefault("feeds", {})
    new_ids = []
    print("== 手がかりの取得元 ==")
    for src in lead_sources():
        prev = feeds.get(src["id"], {})
        try:
            res = polite.fetch(src["url"], prev)
        except Exception as e:
            log_event("lead_source_error", source=src["id"], error=str(e)[:200])
            feeds[src["id"]] = {**prev, "at": t.isoformat(), "ok": False, "note": str(e)[:120]}
            print(f"- {src['name']}：取れない（{str(e)[:80]}）")
            continue
        if res.get("status") == 304:
            feeds[src["id"]] = {**prev, "at": t.isoformat(), "ok": True, "note": "変化なし"}
            print(f"- {src['name']}：変化なし")
            continue
        items = items_from(src["kind"], src["url"], res.get("text", ""))
        hits = 0
        for link, title in items:
            if not is_lead_title(title):
                continue
            hits += 1
            lid, is_new = add_lead(state, title, link, src["id"], t)
            if is_new:
                new_ids.append(lid)
        feeds[src["id"]] = {"at": t.isoformat(), "ok": True, "note": "", "etag": res.get("etag"),
                            "last_modified": res.get("last_modified"), "items": len(items)}
        print(f"- {src['name']}：{len(items)}件・漏えいの手がかり {hits}件（うち新しい事案 {sum(1 for i in new_ids if src['id'] in state['leads'][i]['sources'])}件）")
    prune(state, t)
    save_json(common.STATE / "leads.json", state)
    common.bump_metric("leads", len(new_ids), t)
    return new_ids
