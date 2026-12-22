"""① 発見：漏えい事案の「手がかり」を広く集める（tracking-design.md 2.）。

- 専門ニュースの RSS だけでは、大きな会社の発表（2026-12 の損保ジャパン・大和証券など、委託先の事案）を取りこぼす。
  config/costs.json の ai.discovery を有効にすると、決まった間隔で検索 API（小さいモデル＋ウェブ検索）を使い、
  会社が自社サイトに出した漏えいのお知らせを直接探して手がかりにする（見出しと URL だけ。事実としては使わない）

- 取得元は data/lead_sources.json（セキュリティ専門ニュースの RSS など）。30分ごとに、条件付き取得（ETag / If-Modified-Since）で読む
- 見出しのキーワードで、漏えいと関係ない記事（キャンペーン・採用・脆弱性の修正だけの記事など）を落とす
- URL の正規化と見出しの似ている度合いで、同じ事案の別記事を1件の手がかりにまとめる
- 記事の本文は保存しない（見出し・URL・日時だけ）。手がかりは事実として使わず、② 確認で公式ページが見つかったものだけを事案にする
"""
from __future__ import annotations

import re
import unicodedata
import urllib.parse
from datetime import datetime, timedelta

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
        # 委託先の事案から足した手がかりなど、形の違う手がかりがあっても止まらないように、足りない項目を補う
        l.setdefault("urls", [])
        l.setdefault("norm_urls", [normalize_url(u) for u in l["urls"]])
        l.setdefault("key", title_key(l.get("title") or ""))
        l.setdefault("sources", [l.get("source") or "unknown"])
        l.setdefault("first_seen", t.isoformat())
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


DISCOVERY_SYSTEM = """あなたは、日本の企業・団体が自社のウェブサイトに出した「個人情報の漏えい・不正アクセス」のお知らせを探す係です。
報道やまとめではなく、会社・団体自身の公式サイトのお知らせ（お詫び・お知らせ・プレスリリース・PDF）を探します。
指定の検索語を参考に、ウェブ検索を使ってください。返事は短く「見つかった」または「見つからない」だけで構いません。"""
DISCOVERY_QUERIES = ["個人情報 漏えい お詫び {d}", "不正アクセス お客様情報 お知らせ {d}", "委託先 不正アクセス 個人情報 流出 {d}",
                     "ランサムウェア 被害 個人情報 お知らせ {d}", "情報漏えいの可能性 お詫び {d}"]


def discovery_cfg() -> dict:
    cfg = (load_json(common.ROOT / "config" / "costs.json", {}).get("ai") or {}).get("discovery") or {}
    return {"enabled": bool(cfg.get("enabled")), "every_hours": float(cfg.get("every_hours", 2)),
            "per_run": int(cfg.get("searches_per_run", 2)), "reserve": int(cfg.get("reserve_searches", 40)),
            "quiet": cfg.get("quiet_hours_jst", [1, 6])}


def search_discovery(state: dict, t, call=None) -> list[str]:
    """検索 API で、会社の公式サイトに出た漏えいのお知らせを直接探す。手がかり（direct_urls つき）の id を返す。
    確認（confirm）に使う検索の分（reserve）は残す。"""
    from . import ai
    from .confirm import not_official, notice_url
    call = call or ai.call
    c = discovery_cfg()
    if not c["enabled"]:
        return []
    meta = state.setdefault("discovery", {})
    last = meta.get("at")
    if last and t < datetime.fromisoformat(last) + timedelta(hours=c["every_hours"]):
        return []
    if c["quiet"] and c["quiet"][0] <= t.hour < c["quiet"][1]:
        return []
    meta["at"] = t.isoformat()
    new_ids = []
    d = f"{t.year}年{t.month}月{t.day}日"
    start = int(meta.get("next", 0))
    tools = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 1}]
    for i in range(c["per_run"]):
        if ai.searches_left(t) <= c["reserve"]:
            break
        q = DISCOVERY_QUERIES[(start + i) % len(DISCOVERY_QUERIES)].format(d=d)
        try:
            res = call(ai.SMALL, DISCOVERY_SYSTEM, f"検索語：{q}", purpose="discovery", max_tokens=400, tools=tools, effort="low")
        except Exception as e:
            log_event("discovery_error", error=str(e)[:200])
            continue
        for block in res.get("content", []):
            if block.get("type") != "web_search_tool_result" or not isinstance(block.get("content"), list):
                continue
            for r in block["content"]:
                url, title = (r or {}).get("url") or "", (r or {}).get("title") or ""
                if not url.startswith("https://") or not is_lead_title(title):
                    continue
                lid, is_new = add_lead(state, title, url, "web-search", t)
                if is_new:
                    if notice_url(url) and not not_official(url):
                        state["leads"][lid]["direct_urls"] = [url]      # 会社自身のページかもしれない：まずそのページで確かめる
                    new_ids.append(lid)
    meta["next"] = (start + c["per_run"]) % len(DISCOVERY_QUERIES)
    print(f"- 検索での発見：新しい手がかり {len(new_ids)}件")
    return new_ids


def fetch_alert_items() -> list[dict]:
    """Google アラートのメールから取り出した手がかり（Worker の /api/alert-leads。渡されたものは Worker 側で印が付く）。"""
    import json as _json
    import urllib.request
    token = common.env("DELIVER_TOKEN")
    if not token:
        return []
    req = urllib.request.Request(common.worker_url() + "/api/alert-leads",
                                 headers={"Authorization": f"Bearer {token}", "User-Agent": common.UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return (_json.loads(r.read().decode("utf-8")) or {}).get("items") or []


ALERT_DAILY_NEW = 300


def alert_discovery(state: dict, t, items: list[dict] | None = None) -> list[str]:
    """Google アラート（運営用の Gmail に届くメール）の見出しと URL を手がかりにする。費用はかからない。"""
    from .confirm import not_official, notice_url
    items = fetch_alert_items() if items is None else items
    new_ids, hits = [], 0
    # 費用の歯止め：アラートから足す新しい手がかりは1日 ALERT_DAILY_NEW 件まで（見出しの振り分けに小さいモデルを使うため）。
    # ふだんはこの数に届かない。届いたら運営者に1回知らせる
    day = (t + timedelta(hours=9)).strftime("%Y-%m-%d") if t.utcoffset() in (None, timedelta(0)) else t.strftime("%Y-%m-%d")
    meta = state.setdefault("alert_day", {})
    if meta.get("day") != day:
        meta.clear()
        meta.update(day=day, new=0)
    for it in items:
        url, title = it.get("url") or "", it.get("title") or ""
        if not url.startswith("https://") or not is_lead_title(title):
            continue
        hits += 1
        if meta["new"] >= ALERT_DAILY_NEW:
            if not meta.get("told"):
                meta["told"] = True
                log_event("alert_cap", day=day)
                try:
                    from . import outbound
                    outbound.notify_operator(f"Google アラートの手がかりが今日 {ALERT_DAILY_NEW} 件に届いたので、今日の残りは足しません（費用の歯止め）。", quiet=True)
                except Exception:
                    pass
            continue
        lid, is_new = add_lead(state, title, url, "google-alert", t)
        if is_new:
            meta["new"] += 1
        if is_new:
            if notice_url(url) and not not_official(url):
                state["leads"][lid]["direct_urls"] = [url]      # 会社自身のページかもしれない：まずそのページで確かめる
            new_ids.append(lid)
    print(f"- Google アラート：{len(items)}件・漏えいの手がかり {hits}件（うち新しい事案 {len(new_ids)}件）")
    return new_ids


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
    alert_ids = []
    try:
        items = fetch_alert_items()
        new_ids += alert_discovery(state, t, items)
        alert_ids = [it["id"] for it in items if it.get("id")]
    except Exception as e:
        log_event("alert_leads_error", error=str(e)[:200])
        print(f"- Google アラート：取れない（{str(e)[:80]}）")
    try:
        new_ids += search_discovery(state, t)
    except Exception as e:
        log_event("discovery_error", error=str(e)[:200])
    prune(state, t)
    save_json(common.STATE / "leads.json", state)
    if alert_ids:
        try:   # 手がかりとして保存してから、Worker に受け取りの印を付けてもらう
            common.http_post_json(common.worker_url() + "/api/alert-leads/ack", {"ids": alert_ids},
                                  headers={"Authorization": f"Bearer {common.env('DELIVER_TOKEN')}"})
        except Exception as e:
            log_event("alert_ack_error", error=str(e)[:200])
    common.bump_metric("leads", len(new_ids), t)
    return new_ids
