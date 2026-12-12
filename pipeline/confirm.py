"""② 確認：手がかりから、公式ドメイン上の発表ページを探して「事案」にする（tracking-design.md 2.）。

- 漏えいかどうか・会社名の取り出しは小さいモデル（見出しだけをまとめて1回）
- 公式ドメインは、既知の会社は services.json、未知の会社は検索結果・記事のリンク先の公式サイトから決める
  （その会社のトップページに会社名があることを確かめる）。決められなければ保留
- 公式ドメイン上に、会社名と漏えいの語を含むページ（お詫び・お知らせ・プレスリリース・PDF）が見つかったときだけ事案にする
- 見つからない手がかりは最長48時間、間をあけて確かめ直し、それでもなければ捨てる（利用者には一切出さない）
- 確認できた会社が登録できる一覧にないときは、自動で追加し（auto_added）、運営者に LINE で知らせる（承認は要らない）
"""
from __future__ import annotations

import re
import unicodedata
import urllib.parse
from datetime import datetime, timedelta

from . import ai, common, verify
from .common import html_to_text, load_json, log_event, now, save_json, sha

GIVE_UP_HOURS = 48
RECHECK_HOURS = 3
MAX_CANDIDATES = 4
CLASSIFY_CHUNK = 40
LEAK_WORDS = ["漏えい", "漏洩", "流出", "不正アクセス", "不正ログイン", "ランサム", "閲覧可能", "情報漏れ", "サイバー攻撃"]
# 報道・まとめ・SNS・プレスリリース配信など、会社の公式ドメインではないところ
NOT_OFFICIAL = ["security-next.com", "netsecurity.ne.jp", "prtimes.jp", "atpress.ne.jp", "value-press.com", "nikkei.com",
                "yahoo.co.jp", "google.com", "bing.com", "x.com", "twitter.com", "facebook.com", "instagram.com",
                "linkedin.com", "youtube.com", "wikipedia.org", "itmedia.co.jp", "impress.co.jp", "asahi.com",
                "yomiuri.co.jp", "mainichi.jp", "nhk.or.jp", "sankei.com", "jiji.com", "kyodonews.jp", "tokyo-np.co.jp",
                "zdnet.com", "gizmodo.jp", "newspicks.com", "note.com", "hatena.ne.jp", "hatenablog.com",
                "hatenadiary.jp", "tdnet.info", "kabutan.jp", "minkabu.jp", "nikkansports.com", "47news.jp",
                "businessinsider.jp", "toyokeizai.net", "diamond.jp", "president.jp", "cnet.com", "techcrunch.com",
                "gov-online.go.jp", "wordpress.com", "ameblo.jp", "line.me", "bit.ly", "t.co",
                "iid.co.jp", "newsnext.co.jp"]   # 手がかりの取得元（専門ニュース）の運営会社のサイト
# お知らせではないページ（問い合わせ・個人情報の方針・ログインなど）
NOT_NOTICE_PATH = re.compile(r"contact|inquiry|toiawase|privacy|policy|kiyaku|terms|form|login|signin|recruit|faq|sitemap|search", re.I)
HEAD_CHARS = 1500   # 漏えいの語は、お知らせの冒頭にあるはず
CORP_WORDS = ["株式会社", "(株)", "有限会社", "合同会社", "合資会社", "一般社団法人", "一般財団法人", "公益社団法人",
              "公益財団法人", "社会福祉法人", "医療法人", "学校法人", "グループ各社", "ホールディングス"]

CLASSIFY_SYSTEM = """あなたはニュースの見出しを仕分ける係です。推測で補わず、見出しに書かれていることだけで判断します。

各見出しについて次を答えてください。
- leak：ある組織が「自社が預かる個人情報（顧客・会員・利用者・従業員など）が漏えいした、または漏えいした可能性がある」と発表した事案の見出しなら true。
  脆弱性の修正、攻撃手法の解説、調査レポート、注意喚起だけ、製品の宣伝、逮捕・裁判だけのニュースは false。
- company：漏えいを発表した組織の正式名称（見出しにある表記そのまま）。見出しから分からなければ null。
- kind：その組織が企業なら "company"、国・自治体・公的機関なら "government"、学校・病院・団体などそれ以外は "other"。

出力は指定の JSON だけにしてください。"""

CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {"i": {"type": "integer"}, "leak": {"type": "boolean"},
                       "company": {"type": ["string", "null"]}, "kind": {"type": "string", "enum": ["company", "government", "other"]}},
        "required": ["i", "leak", "company", "kind"], "additionalProperties": False}}},
    "required": ["items"], "additionalProperties": False,
}

SEARCH_SYSTEM = """あなたは、ある組織が自社のウェブサイトに出した個人情報の漏えいに関するお知らせ（お詫び・お知らせ・プレスリリース・PDF）を探す係です。
ウェブ検索を1回だけ使い、その組織の公式サイト上のお知らせを探してください。返事は短く「見つかった」または「見つからない」だけで構いません。"""


def nfkc(t: str) -> str:
    return unicodedata.normalize("NFKC", t or "")


def core_name(name: str) -> str:
    """会社名の核（法人の種類・空白を除く）。照合用。"""
    t = nfkc(name)
    for w in CORP_WORDS:
        t = t.replace(nfkc(w), "")
    return re.sub(r"[\s・･、,.\-－()（）「」]", "", t)


def not_official(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in NOT_OFFICIAL)


def match_services(company: str, services: dict) -> list[str]:
    c = core_name(company)
    if len(c) < 2:
        return []
    hits = []
    for sid, s in services.items():
        for k in [s.get("name", "")] + s.get("keywords", []):
            k = core_name(k)
            if len(k) >= 2 and (k == c or k in c or (len(c) >= 3 and c in k)):
                hits.append(sid)
                break
    return hits


def notice_url(url: str) -> bool:
    """お知らせとして扱える URL か（報道・SNS・問い合わせや方針のページではない）。"""
    return url.startswith("https://") and not not_official(url) and not NOT_NOTICE_PATH.search(urllib.parse.urlsplit(url).path + "?" + urllib.parse.urlsplit(url).query)


def page_confirms(text: str, company: str) -> bool:
    """公式のお知らせとして扱える中身か：会社名（の核）を含み、冒頭に漏えいの語がある。"""
    t = core_name(text)
    head = nfkc(text)[:HEAD_CHARS]
    return core_name(company) in t and any(w in head for w in LEAK_WORDS)


def classify(leads: list[tuple[str, dict]], call=ai.call) -> None:
    """新しい手がかりの見出しを、小さいモデルでまとめて仕分ける。"""
    for start in range(0, len(leads), CLASSIFY_CHUNK):
        chunk = leads[start:start + CLASSIFY_CHUNK]
        lines = "\n".join(f"{i}. {l['title']}" for i, (_, l) in enumerate(chunk))
        try:
            res = call(ai.SMALL, CLASSIFY_SYSTEM, "見出し:\n" + lines, purpose="classify", max_tokens=200 + 60 * len(chunk),
                       schema=CLASSIFY_SCHEMA)
            items = {int(x["i"]): x for x in ai.json_of(res).get("items", [])}
        except Exception as e:
            log_event("classify_error", error=str(e)[:200])
            return
        for i, (_, l) in enumerate(chunk):
            x = items.get(i)
            if not x:
                continue
            if not x.get("leak"):
                l["status"] = "not_leak"
            elif x.get("kind") != "company":
                l["status"] = "low_priority"      # 自治体・学校・病院など（優先度低：登録できる会社には入れない）
                l["company"] = x.get("company") or l.get("company")
            else:
                l["status"] = "checking"
                l["company"] = x.get("company") or l.get("company")


def search_candidates(company: str, call=ai.call) -> list[str]:
    """小さいモデルにウェブ検索を1回だけ使わせ、検索結果の URL だけを候補にする（モデルが書いた URL は使わない）。"""
    tools = [{"type": "web_search_20260318", "name": "web_search", "max_uses": 1}]
    try:
        res = call(ai.SMALL, SEARCH_SYSTEM, f"組織名：{company}\n検索の例：{company} 不正アクセス 個人情報 お知らせ",
                   purpose="search", max_tokens=300, tools=tools)
    except Exception as e:
        log_event("search_error", error=str(e)[:200])
        return []
    urls = []
    for block in res.get("content", []):
        if block.get("type") != "web_search_tool_result" or not isinstance(block.get("content"), list):
            continue
        for r in block["content"]:
            if isinstance(r, dict) and r.get("url"):
                urls.append(r["url"])
    return urls


def article_candidates(polite, url: str) -> list[str]:
    """手がかりの記事にある、外のサイトへのリンク（会社の発表へのリンクであることが多い）。"""
    try:
        res = polite.fetch(url)
    except Exception as e:
        log_event("lead_article_error", error=str(e)[:200])
        return []
    _, links = html_to_text(res.get("text", ""))
    own = verify.registrable_domain(url)
    out = []
    for h, _ in links:
        h = urllib.parse.urljoin(url, h or "")
        if h.startswith("https://") and verify.registrable_domain(h) != own:
            out.append(h)
    return out


def read_page(polite, url: str) -> str:
    res = polite.fetch(url)
    if res.get("pdf"):
        return res.get("text", "")
    text, _ = html_to_text(res.get("text", ""))
    return text


def official_top_ok(polite, url: str, company: str) -> bool:
    """未知の会社：そのサイトのトップページに会社名があるか（公式サイトかどうかの確かめ）。"""
    p = urllib.parse.urlsplit(url)
    try:
        return core_name(company) in core_name(read_page(polite, f"https://{p.hostname}/"))
    except Exception:
        return False


def auto_service_id(domain: str) -> str:
    return ("auto-" + re.sub(r"[^a-z0-9]+", "-", domain.lower()).strip("-"))[:40]


def add_auto_service(company: str, url: str, t) -> tuple[str, dict]:
    domain = verify.registrable_domain(url)
    sid = auto_service_id(domain)
    path = common.STATE / "services_auto.json"
    autos = load_json(path, {})
    if sid not in autos:
        autos[sid] = {"name": nfkc(company).strip()[:40], "domains": [domain], "keywords": [core_name(company)],
                      "category": "自動追加", "auto_added": True, "added_at": t.date().isoformat(), "evidence_url": url}
        save_json(path, autos)
        common.bump_metric("auto_added", 1, t)
        try:
            from . import outbound
            outbound.notify_operator(f"{autos[sid]['name']}（{domain}）を登録できる会社に自動追加しました。根拠：{url}")
        except Exception as e:
            log_event("notify_error", error=str(e)[:200])
    return sid, autos[sid]


def check_lead(polite, lid: str, lead: dict, services: dict, call=ai.call) -> dict | None:
    """公式ページが見つかれば {"service_id", "url"} を返す。"""
    company = lead.get("company") or ""
    if len(core_name(company)) < 2:
        return None
    known = match_services(company, services)
    candidates = [u for u in article_candidates(polite, lead["urls"][0]) if notice_url(u)]
    if known:
        domains = [d for sid in known for d in services[sid]["domains"]]
        candidates = [u for u in candidates if verify.domain_ok(u, domains)]
    if not candidates:
        found = [u for u in search_candidates(company, call) if notice_url(u)]
        if known:
            found = [u for u in found if verify.domain_ok(u, domains)]
        candidates = found
    seen = set()
    for url in candidates:
        if url in seen or len(seen) >= MAX_CANDIDATES:
            continue
        seen.add(url)
        try:
            text = read_page(polite, url)
        except Exception as e:
            log_event("candidate_error", url=url, error=str(e)[:200])
            continue
        if not page_confirms(text, company):
            continue
        if known:
            sid = next(s for s in known if verify.domain_ok(url, services[s]["domains"]))
            return {"service_id": sid, "url": url}
        if official_top_ok(polite, url, company):
            return {"service_id": None, "url": url}
    return None


def purge_bad_autos(services: dict, incidents: dict) -> list[str]:
    """根拠がお知らせのページではない（問い合わせ・方針のページ、手がかりの取得元のサイトなど）自動追加を取り消す。
    まだ利用者に送っていない事案だけを消す（送ったものは訂正の扱いにするため残す）。"""
    path = common.STATE / "services_auto.json"
    autos = load_json(path, {})
    bad = [sid for sid, s in autos.items() if s.get("auto_added") and not notice_url(s.get("evidence_url") or "")]
    from .outbound import dry_run
    for sid in bad:
        # 本当に送った事案があるときは残す（試運転で記録だけしたものは送っていないので消してよい）
        if not dry_run() and any(i.get("service_id") == sid and i.get("sent_kinds") for i in incidents.values()):
            continue
        for iid in [k for k, i in incidents.items() if i.get("service_id") == sid]:
            del incidents[iid]
        services.pop(sid, None)
        log_event("auto_removed", service_id=sid, evidence_url=autos[sid].get("evidence_url"))
        print(f"自動追加を取り消し：{autos[sid].get('name')}（根拠がお知らせのページではない：{autos[sid].get('evidence_url')}）")
        del autos[sid]
    if bad:
        save_json(path, autos)
    return bad


def confirm(polite, services: dict, incidents: dict, t: datetime | None = None, call=ai.call) -> list[str]:
    """手がかりを確かめ、公式ページが見つかったものを incidents に足す。足した事案の id を返す。"""
    t = t or now()
    purge_bad_autos(services, incidents)
    path = common.STATE / "leads.json"
    state = load_json(path, {})
    leads = state.get("leads", {})
    fresh = sorted(((lid, l) for lid, l in leads.items() if l.get("status") == "new"), key=lambda x: x[1]["first_seen"])
    if fresh:
        classify(fresh, call)
    added = []
    for lid, lead in leads.items():
        if lead.get("status") != "checking" or lead.get("next_check", "") > t.isoformat():
            continue
        if datetime.fromisoformat(lead["first_seen"]) < t - timedelta(hours=GIVE_UP_HOURS):
            lead["status"] = "discarded"      # 公式ページが48時間見つからない：利用者には一切出さない
            continue
        lead["checks"] = lead.get("checks", 0) + 1
        try:
            hit = check_lead(polite, lid, lead, services, call)
        except Exception as e:
            log_event("confirm_error", lead=lid, error=str(e)[:200])
            hit = None
        if not hit:
            lead["next_check"] = (t + timedelta(hours=RECHECK_HOURS)).isoformat()
            continue
        sid = hit["service_id"]
        if sid is None:
            sid, svc = add_auto_service(lead["company"], hit["url"], t)
            services.setdefault(sid, svc)
        iid = f"{sid}-{sha(hit['url'])}"
        if iid not in incidents:
            incidents[iid] = {"id": iid, "service_id": sid, "url": hit["url"], "title": lead["title"],
                              "published": t.date().isoformat(), "status": "pending", "attempt": 0, "errors": 0,
                              "lead_id": lid}
            added.append(iid)
        lead.update(status="confirmed", incident=iid)
    common.bump_metric("confirmed", len(added), t)
    save_json(path, state)
    counts = {}
    for l in leads.values():
        counts[l.get("status")] = counts.get(l.get("status"), 0) + 1
    print("== 手がかりの確認 == " + "・".join(f"{k}：{v}" for k, v in sorted(counts.items(), key=lambda x: str(x[0]))) +
          f"（今回、公式ページで確認できた事案 {len(added)}件）")
    for iid in added:
        print(f"- 確認：{incidents[iid]['service_id']} {incidents[iid]['url']}")
    return added
