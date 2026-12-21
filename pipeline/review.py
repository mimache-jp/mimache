"""運営者の確認待ち：公式ページを自動で読めない「金額あり」の事案を、運営者の LINE ですぐ確かめてから送る。

対象（どちらか）：
- press：自動で公式確認できず「確認中」の事案のうち、主要な報道機関の2社以上が見舞金・補償の金額を報じているもの
  （同じ配信元の転載は1社と数える。config/press.json）。報道が2社に満たなければ、検索の上限の範囲で報道機関を検索する
- amount：公式で見舞金「あり」は確認できたが、金額を読み取れなかった事案（最初の読み直し（1時間後）でも読めなかったもの。報道が0件でも届ける）

流れ：見つけたら Worker（POST /api/reviews）に置く → Worker が運営者に Flex で知らせる（静かな時間でも）。
運営者が決めたら Worker が巡回を起動し、ここで送る（文面は templates.py のひな形だけ・公式URLは公式ドメインかをコードで確かめる）。
押されないとき：12時間ごとに最大3回知らせ直し、24時間で金額なしの案内を1回だけ送る。自動で確かめられたら取り消す。
利用者への配信は outbound.deliver を通すので、DRY_RUN が "0" でない限り送らない（運営者への知らせは届く）。
"""
from __future__ import annotations

import json
import re
import unicodedata
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timedelta

from . import common, official, outbound, templates, verify
from .common import ROOT, env, http_post_json, load_json, log_event, now, save_json, sha, worker_url

PRESS = json.loads((ROOT / "config" / "press.json").read_text(encoding="utf-8"))
INTERIM_HOURS = 24
RENOTIFY_HOURS = 12
MAX_NOTIFY = 4                  # 最初の1回＋知らせ直し3回（Worker も同じ数で止める）
SCAN_EVERY_HOURS = 12           # 報道を読み直す間隔
PRESS_SEARCHES_PER_CASE = 2     # 報道の検索は1事案につき2回まで（費用を抑える。報道は手がかりでしかない）
MAX_PRESS_READ = 6
MIN_OUTLETS = 2
COMP_WORDS = ("見舞", "おわび", "お詫び", "補償", "返金", "ポイント", "クーポン", "QUOカード", "クオカード", "商品券", "ギフト")
NOT_COMP = ("被害額", "損害", "売上", "利益", "億", "資本金", "株価", "罰金", "制裁金", "賠償額", "請求額")
YEN_RE = re.compile(r"([0-9][0-9,]*)\s*円")
MAN_YEN_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*万円")
COUNT_RE = re.compile(r"(?:約|最大)?([0-9][0-9,.]*)\s*(万)?\s*(?:件|人|名)")


def nfkc(t: str) -> str:
    return unicodedata.normalize("NFKC", t or "")


# ---- 報道を読む ----

def outlet_of(url: str, text: str = "") -> str | None:
    """報道機関の名前。転載（（共同）など）は配信元の名前。主要な報道機関でなければ None。"""
    for s in PRESS["syndication"]:
        if any(m in (text or "")[:6000] for m in s["marks"]):
            return s["name"]
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    best = None
    for o in PRESS["outlets"]:
        for d in o["domains"]:
            if (host == d or host.endswith("." + d)) and (best is None or len(d) > best[0]):
                best = (len(d), o["name"])
    return best[1] if best else None


def sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"[。\n]", nfkc(text)) if s.strip()]


def money_in(text: str) -> list[tuple[int, str]]:
    """報道の本文から、見舞金・補償の1人あたりの額（100円〜10万円）と、その文。"""
    out = []
    for s in sentences(text):
        if not any(w in s for w in COMP_WORDS) or any(w in s for w in NOT_COMP):
            continue
        vals = [int(m.group(1).replace(",", "")) for m in YEN_RE.finditer(s) if m.group(1).replace(",", "").isdigit()]
        vals += [int(float(m.group(1)) * 10000) for m in MAN_YEN_RE.finditer(s)]
        for v in vals:
            if 100 <= v <= 100000:
                out.append((v, s[:100]))
    return out


PHRASE_RE = re.compile(r"[0-9][0-9,]*円(?:分|相当)?(?:の[^をがはにとで、。\s]{1,12})?")


def amount_phrase(sentence: str, value: int) -> str:
    """「500円分のQUOカード」のような短い書き方（見つからなければ「500円」）。"""
    for m in PHRASE_RE.finditer(nfkc(sentence)):
        if int(re.match(r"[0-9,]+", m.group(0)).group(0).replace(",", "")) == value:
            return m.group(0)
    return f"{value:,}円"


def first_sentence(text: str, words: tuple[str, ...], also: tuple[str, ...] = ()) -> str:
    for s in sentences(text):
        if any(w in s for w in words) and (not also or any(w in s for w in also)) and 8 <= len(s) <= 160:
            return s[:100]
    return ""


def count_in(text: str) -> int | None:
    """報道にある件数・人数のいちばん大きいもの（漏えいの文から）。"""
    best = None
    for s in sentences(text):
        if not any(w in s for w in official.LEAK_WORDS):
            continue
        for m in COUNT_RE.finditer(s):
            try:
                n = float(m.group(1).replace(",", ""))
            except ValueError:
                continue
            n = int(n * 10000) if m.group(2) else int(n)
            best = max(best or 0, n)
    return best


def read_press(polite, urls: list[str], cited: dict | None = None) -> list[dict]:
    """報道を読む：[{outlet, url, yen: [..], quote, who, procedure, count}]（主要な報道機関のものだけ）。
    cited：{url: 検索で API が切り出した引用}。ページを直接読めないときはそれを使う。"""
    out = []
    cited = cited or {}
    for u in list(dict.fromkeys(urls))[-MAX_PRESS_READ:]:
        if not u or not u.startswith("http"):
            continue
        text, why = official.get_page(polite, u)
        if why:
            text = cited.get(u, "")
            if not text:
                continue
        name = outlet_of(u, text)
        if not name:
            continue
        money = money_in(text)
        out.append({"outlet": name, "url": u, "yen": [v for v, _ in money], "quote": money[0][1] if money else "",
                    "phrase": amount_phrase(money[0][1], money[0][0]) if money else "",
                    "who": first_sentence(text, ("対象",), COMP_WORDS), "procedure": first_sentence(text, ("申請", "手続き", "送付", "付与"), COMP_WORDS),
                    "count": count_in(text)})
    return out


def press_amount(press: list[dict]) -> tuple[int | None, list[dict]]:
    """報道機関（配信元ごとに1社）ごとに報じた額をまとめ、同じ額を2社以上が報じていて、ほかの額より多くの社が報じているときだけ、
    その額と、その額を報じた報道（2件）。額が分かれているとき（同数）は None（運営者が「金額を直す」で入れる）。"""
    by_outlet: dict[str, set] = {}
    for p in press:
        if p["yen"]:
            by_outlet.setdefault(p["outlet"], set()).update(p["yen"])
    firsts = list({p["outlet"]: p for p in reversed(press) if p["yen"]}.values())[::-1]
    votes = Counter(v for s in by_outlet.values() for v in s).most_common()
    if not votes or votes[0][1] < MIN_OUTLETS or (len(votes) > 1 and votes[1][1] == votes[0][1]):
        return None, firsts
    amount = votes[0][0]
    picked = []
    for o, s in by_outlet.items():
        if amount in s:
            picked.append(next(p for p in press if p["outlet"] == o and amount in p["yen"]))
    return amount, picked[:2]


def press_amounts_note(press: list[dict]) -> str:
    """カードに載せる、報道機関ごとの額（例：日本経済新聞 3,000円・Impress 5,000円／2,000円）。"""
    by_outlet: dict[str, list] = {}
    for p in press:
        for v in p["yen"]:
            if v not in by_outlet.setdefault(p["outlet"], []):
                by_outlet[p["outlet"]].append(v)
    return "・".join(f"{o} " + "／".join(f"{v:,}円" for v in vs[:3]) for o, vs in by_outlet.items())[:300]


def press_domains() -> list[str]:
    return [d for o in PRESS["outlets"] for d in o["domains"]]


def is_press_url(url: str) -> bool:
    return bool(url) and url.startswith("http") and outlet_of(url) is not None


def press_urls_for(company: str, holder: dict | None = None) -> list[str]:
    """その事案の報道のリンク：記録したもの（手がかりにした記事・検索で見つけた記事）と、手がかり（leads）から。"""
    from .confirm import core_name
    holder = holder or {}
    urls = list(holder.get("press_urls") or [])
    leads = load_json(common.STATE / "leads.json", {}).get("leads") or {}
    if holder.get("lead_id") in leads:
        urls += leads[holder["lead_id"]].get("urls") or []
    key = core_name(company)
    for lead in leads.values():
        if len(key) >= 2 and key in core_name(lead.get("company") or lead.get("title") or ""):
            urls += lead.get("urls") or []
    return list(dict.fromkeys(u for u in urls if u))


PRESS_SEARCH_SYSTEM = (
    "あなたは報道記事を探す係です。web_search で、指定した組織の個人情報の漏えい（不正アクセス・流出など）と、"
    "見舞金・補償（おわびのQUOカード・ポイント・返金など）を報じた記事を探してください。検索は最大2回です。"
    "見つけた記事ごとに、組織名と、見舞金・補償の金額や対象・手続きが書かれた文をそのまま引用してください。"
    "推測・要約・意見は書かないでください。見つからなければ「見つからない」とだけ答えてください。")


def search_press(company: str, title: str = "", call=None) -> tuple[list[str], dict]:
    """報道機関のドメインだけを検索する。([記事のURL], {URL: API が切り出した引用})。月の上限は ai が数える。"""
    from . import ai
    if ai.searches_left() <= 0:
        return [], {}
    call = call or ai.call
    doms = [d for d in press_domains() if d not in set(PRESS.get("search_excluded") or [])]
    user = f"組織名：{company}\n" + (f"事案：{title}\n" if title else "") + "見舞金・補償の金額を報じた記事を探してください。"
    res = None
    for _ in range(2):
        tools = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 1, "allowed_domains": doms}]
        try:
            res = call(ai.SMALL, PRESS_SEARCH_SYSTEM, user, purpose="search_press", max_tokens=900, tools=tools, effort="medium")
            break
        except Exception as e:
            # 報道機関の側でクローラーを断っているドメインは、検索の道具が受け付けない：そのドメインを外して1回だけやり直す
            refused = set(re.findall(r"'([a-z0-9.-]+\.[a-z]{2,})'", str(e).split("not accessible", 1)[1])) if "not accessible" in str(e) else set()
            log_event("press_search_error", company=company, error=str(e)[:300])
            if not refused:
                return [], {}
            doms = [d for d in doms if d not in refused]
    if res is None or not doms:
        return [], {}
    _, parts = verify.cited_official_text(res, doms)
    cited: dict[str, str] = {}
    for p in parts:
        cited[p["url"]] = (cited.get(p["url"], "") + "\n" + p["text"]).strip()
    urls = [u for u in sorted(verify.search_result_urls(res), key=lambda u: u not in cited) if u.startswith("https://") and is_press_url(u)]
    return urls[:6], cited


def outlets_with_money(press: list[dict]) -> int:
    return len({p["outlet"] for p in press if p["yen"]})


def gather_press(polite, holder: dict, company: str, t: datetime, *, search: bool = True, call=None) -> list[dict]:
    """事案の報道を読み、記録する（holder：確認中の事案か、事案）。金額を報じた報道機関が2社に満たなければ、
    検索の上限（1事案1日の回数と月の回数）の範囲で報道機関のドメインを検索し、見つけた記事のURLと金額を記録する。"""
    urls = [u for u in press_urls_for(company, holder) if is_press_url(u)]
    cited = dict(holder.get("press_cited") or {})
    press = read_press(polite, urls, cited)
    if search and outlets_with_money(press) < MIN_OUTLETS and official.search_allowed(holder, t) \
            and (holder.get("press_searched") or "") <= (t - timedelta(hours=SCAN_EVERY_HOURS)).isoformat() \
            and int(holder.get("press_search_count", 0)) < PRESS_SEARCHES_PER_CASE:
        found, more = search_press(company, holder.get("title") or "", call)
        official.count_search(holder, t)
        holder["press_searched"] = t.isoformat()
        holder["press_search_count"] = int(holder.get("press_search_count", 0)) + 1
        if found:
            cited.update({u: x[:600] for u, x in more.items() if u in found})
            urls = list(dict.fromkeys(urls + found))
            press = read_press(polite, urls, cited)
    holder["press_urls"] = list(dict.fromkeys((holder.get("press_urls") or []) + [p["url"] for p in press] + urls))[-8:]
    holder["press_cited"] = {u: x for u, x in cited.items() if u in holder["press_urls"]}
    holder["press"] = [{k: p.get(k) for k in ("outlet", "url", "yen", "quote", "phrase", "who", "procedure")} for p in press][:6]
    holder["press_money"] = any(p["yen"] for p in press)
    holder["press_scanned"] = t.isoformat()
    counts = [p["count"] for p in press if p.get("count")]
    if counts:
        holder["affected_count"] = max(counts + [holder.get("affected_count") or 0])
    return press


def scan_cases(polite, t: datetime | None = None, call=None) -> int:
    """確認中の事案の報道を読み、金額・件数を記録する（検索の上限の調整と、確認待ちの条件に使う）。読んだ数を返す。
    報道機関の検索は、最初の7日間だけ（検索の上限の範囲で）。"""
    t = t or now()
    store = load_json(official.spath(official.PENDING), {})
    n = 0
    for case in store.values():
        if case.get("status") != "pending":
            continue
        if (case.get("press_scanned") or "") > (t - timedelta(hours=SCAN_EVERY_HOURS)).isoformat():
            continue
        young = t - datetime.fromisoformat(case.get("first_seen") or t.isoformat()) < timedelta(days=official.BOOST_DAYS)
        if not young and not press_urls_for(case["company"], case):
            continue
        gather_press(polite, case, case["company"], t, search=young, call=call)
        n += 1
    if n:
        save_json(official.spath(official.PENDING), store)
    return n


# ---- 確認待ちを作る ----

def review_id(kind: str, key: str) -> str:
    return f"rv-{sha(kind + ':' + key)[:16]}"


def domains_of(sids: list[str], services: dict, company: str) -> list[str]:
    from .confirm import core_name
    doms = []
    for s in sids:
        doms += (services.get(s) or {}).get("domains") or []
    rec = load_json(official.spath(official.DOMAINS), {}).get(core_name(company)) or {}
    doms += rec.get("domains") or []
    return list(dict.fromkeys(d for d in doms if d))


def candidate_url(sid: str, services: dict, domains: list[str], notice: str | None = None) -> tuple[str | None, str | None]:
    """公式サイトの候補URL：確認できた公式ページ → 公式ドメインのお知らせ一覧 → トップ。"""
    if notice and verify.domain_ok(notice, domains):
        return notice, "notice"
    for u in (services.get(sid) or {}).get("news_pages") or []:
        if verify.domain_ok(u, domains):
            return u, "list"
    for u in official.list_pages(domains, services.get(sid), official.learned_for(domains)):
        if verify.domain_ok(u, domains) and urllib.parse.urlsplit(u).path not in ("", "/"):
            return u, "list"
    return (f"https://www.{domains[0]}/", "top") if domains else (None, None)


def procedure_of(rec: dict) -> str:
    if rec.get("application_required") is True:
        return "申請が必要（公式発表）"
    if rec.get("application_required") is False:
        return "申請は不要（公式発表）"
    return ""


def proposal_for_case(polite, case: dict, services: dict) -> dict | None:
    """press：確認中の事案で、金額を報じた主要な報道機関が2社以上。"""
    from .confirm import match_services
    sids = match_services(case["company"], services)
    if not sids:
        return None                                  # 登録できる会社でなければ、送る相手がいない
    press = case.get("press") or []
    amount, picked = press_amount(press)
    if amount is None or case.get("review_rejected") == amount:
        return None
    domains = domains_of(sids, services, case["company"])
    if not domains:
        return None
    url, kind = candidate_url(sids[0], services, domains)
    top = picked[0]
    return {"id": review_id("press", case["id"]), "type": "press", "incident_id": f"{sids[0]}-press-{case['id']}",
            "company": case["company"], "service_ids": sids, "official_url": url,
            "proposal": {"amount_yen": amount, "amount_text": top.get("phrase") or f"{amount:,}円", "who": top.get("who", ""),
                         "procedure": top.get("procedure", ""), "deadline": None, "url_kind": kind, "domains": domains,
                         "press": press_links(picked, press), "press_amounts": press_amounts_note(press)}}


def press_links(picked: list[dict], press: list[dict]) -> list[dict]:
    """カードに載せる報道のリンク2件（金額を報じたものから。足りなければほかの報道で埋める）。"""
    out = list(picked)
    for p in press:
        if len(out) >= 2:
            break
        if p["url"] not in {x["url"] for x in out}:
            out.append(p)
    return [{"outlet": p["outlet"], "url": p["url"], "yen": sorted(set(p["yen"]))[:3]} for p in out[:2]]


FIRST_RETRY = timedelta(hours=1)


def money_open(inc: dict, t: datetime) -> bool:
    """公式で見舞金ありだが金額がない。最初の読み直し（1時間後）で読めなければ、残りの読み直しを待たずに運営者へ
    （そのあと自動で読めたら、確認待ちは sync で取り消す）。"""
    rec = inc.get("record") or {}
    if not (rec.get("has_compensation") or rec.get("compensation_status") == "あり"):
        return False
    cc = inc.get("claude_check") or {}
    if cc.get("result") in ("amount_pending", "no_fixed_amount") and (inc.get("fetched_at") or "") <= (cc.get("imported_at") or ""):
        return False                                   # Claude の確認で「額なし」と確かめたあと、公式ページは変わっていない
    if isinstance(rec.get("amount_yen"), int) or rec.get("retracted") or rec.get("compensation_status") == "終了":
        return False
    since = inc.get("money_since") or inc.get("fetched_at") or inc.get("last_check")
    return not since or t - datetime.fromisoformat(since) >= FIRST_RETRY


def proposal_for_incident(polite, inc: dict, services: dict, incidents: dict, *, test: bool = False, t: datetime | None = None,
                          call=None) -> dict | None:
    """amount：公式で見舞金ありと確認できたが、金額を読み取れなかった事案（test は動作の確かめ用）。"""
    from .run import company_of
    rec = inc.get("record") or {}
    sid = inc["service_id"]
    if sid not in services:
        return None
    sids = inc.get("service_ids") or [sid]
    company = company_of(inc, rec, services)
    press = gather_press(polite, inc, company, t or now(), call=call)
    amount, picked = press_amount(press)
    values = {v for p in press for v in p["yen"]}
    if amount is None and len(values) == 1:          # 公式で見舞金ありと確かめてある：額が1つにまとまるなら、1社の報道でも運営者に見せる
        amount = next(iter(values))
    # 報道で額が分かれているときは金額を空けたまま（カードに報道機関ごとの額を出し、運営者が「金額を直す」で入れる）
    if test and isinstance(rec.get("amount_yen"), int):
        amount = rec["amount_yen"]
    domains = domains_of(sids, services, company)
    url, kind = candidate_url(sid, services, domains, inc.get("url"))
    top = picked[0] if picked else {}
    text = rec.get("amount_text") or ""
    if isinstance(amount, int) and not re.search(r"[0-9]", nfkc(text)):
        text = top["phrase"] if top.get("phrase") and amount in top.get("yen", []) else f"{text}{amount:,}円"
    return {"id": review_id("test" if test else "amount", inc["id"]), "type": "amount", "incident_id": inc["id"], "test": test,
            "company": company, "service_ids": sids, "official_url": url,
            "proposal": {"amount_yen": amount, "amount_text": text[:120],
                         "who": (rec.get("who_is_affected") or top.get("who") or "")[:200],
                         "procedure": procedure_of(rec) or top.get("procedure", ""), "deadline": rec.get("deadline"),
                         "url_kind": kind, "domains": domains, "press": press_links(picked, press),
                         "press_amounts": press_amounts_note(press)}}


def _worker(method: str, path: str, body: dict | None = None) -> dict:
    token = env("DELIVER_TOKEN")
    if not worker_url() or not token:
        return {"skipped": True}
    if method == "POST":
        return http_post_json(worker_url() + path, body or {}, headers={"Authorization": f"Bearer {token}"})
    req = urllib.request.Request(worker_url() + path, headers={"Authorization": f"Bearer {token}", "User-Agent": common.UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def put(p: dict) -> dict:
    """Worker に置き、運営者に知らせる（DRY_RUN でも運営者には届く）。"""
    res = _worker("POST", "/api/reviews", p)
    log_event("review_put", review=p["id"], type=p["type"], company=p["company"], result=str(res)[:200])
    return res


def find_new(polite, services: dict, incidents: dict, t: datetime | None = None) -> list[str]:
    """新しい確認待ちを作る。作った id を返す。"""
    t = t or now()
    made = []
    store = load_json(official.spath(official.PENDING), {})
    for case in store.values():
        if case.get("status") != "pending" or case.get("review"):
            continue
        p = proposal_for_case(polite, case, services)
        if p:
            put(p)
            case.update(review=p["id"], review_at=t.isoformat())
            made.append(p["id"])
    save_json(official.spath(official.PENDING), store)
    for inc in incidents.values():
        if inc.get("review") or inc.get("review_rejected") or inc.get("status") not in ("tracking", "sent") or not money_open(inc, t):
            continue
        p = proposal_for_incident(polite, inc, services, incidents, t=t)
        if p:
            put(p)
            inc.update(review=p["id"], review_at=t.isoformat())
            made.append(p["id"])
    return made


# ---- 決まったものを送る・期限を見る ----

def money_record(values: dict, by: str = verify.METHOD_OPERATOR) -> dict:
    """運営者が確かめた内容（カードに表示した、または LIFF で直した 金額・書き方・対象・手続き・期限・公式URL）を
    まとめて配信に使う。カードに無い項目は入れない（空欄の項目は送らない）。"""
    yen = values.get("amount_yen")
    proc = (values.get("procedure") or "").strip()
    state = values.get("amount_state") if values.get("amount_state") in AMOUNT_STATES else None
    rec = {"official_url": values["official_url"], "compensation_status": "あり", "has_compensation": True,
           "amount_yen": None if state else yen,
           "amount_text": None if state else ((values.get("amount_text") or "").strip()[:120] or f"{yen:,}円"),
           "deadline": values.get("deadline") or None, "verified_by": by,
           "application_required": (False if re.search(r"不要|必要(は)?(ありません|ない)", proc)
                                    else (True if "必要" in proc or "申請" in proc else None)),
           "eligibility": (values.get("who") or "").strip()[:120] or None,
           "user_action": proc[:120] or None}
    if state:
        # 公式で見舞金・補償ありと確認したが、1人あたりの額がない（未定・一律の額なし）。金額の欄は出さない
        rec.update(amount_state=state, compensation_text=(values.get("compensation_text") or "").strip()[:120] or None)
    return rec


AMOUNT_STATES = ("未定", "一律の額なし")      # Claude の確認で、1人あたりの額がないと確かめたもの（claude_check.RESULT_STATE）


def valid(values: dict, domains: list[str]) -> list[str]:
    from .confirm import not_official
    errs = []
    url = values.get("official_url") or ""
    if not url.startswith("https://") or not verify.domain_ok(url, domains) or not_official(url):
        errs.append("公式URLが公式ドメインではない")
    if values.get("amount_state") in AMOUNT_STATES:
        if not (values.get("compensation_text") or "").strip():
            errs.append("補償の中身がない")
    elif not isinstance(values.get("amount_yen"), int) or not 0 < values["amount_yen"] < 10_000_000:
        errs.append("金額がない")
    return errs


def send_decided(r: dict, services: dict, incidents: dict, t: datetime, by: str = verify.METHOD_OPERATOR) -> str:
    """運営者が「合っている」「直した」ものを送る（同じ事案は2回送らない）。結果の status を返す。"""
    from . import run
    values = r["values"]
    errs = valid(values, r["proposal"].get("domains") or [])
    if errs:
        outbound.notify_operator(f"【みまチェ】{r['company']}：確認の内容に問題があるため送りませんでした（{'・'.join(errs)}）。")
        log_event("review_invalid", review=r["id"], errors=errs)
        return "canceled"
    sids = [s for s in r["service_ids"] if s in services]
    if not sids:
        return "canceled"
    money = money_record(values, by)
    keep = {k: v for k, v in money.items() if v is not None}
    card = keep                                       # 送るのはカードの項目だけ（公式ページから読んだほかの項目は足さない）
    name = services[sids[0]]["name"]
    if card.get("amount_state"):
        free = templates.no_amount(r["company"], name, card, t.date(), paid=False)
        paid = templates.no_amount(r["company"], name, card, t.date(), paid=True)
    else:
        free = templates.follow_up(r["company"], name, card, "compensation", t.date(), paid=False)
        paid = templates.follow_up(r["company"], name, card, "compensation", t.date(), paid=True)
    bad = templates.lint(free, paid)
    if bad:
        outbound.notify_operator(f"【みまチェ】{r['company']}：配信文に使えない言葉（{'・'.join(bad)}）が入るため送りませんでした。"
                                 "この確認待ちは閉じました。review-send で作り直し、「金額を直す」で書き方を直してください。")
        log_event("review_lint", review=r["id"], words=bad)
        return "canceled"
    if r["type"] == "amount" and r.get("incident_id") in incidents:
        inc = incidents[r["incident_id"]]
        inc["record"] = {**(inc.get("record") or {}), **keep}
        if keep.get("amount_state"):
            # 額がない：古い額の項目を消す。金額未定は続報の見張りを続ける（ページが変わったら読み直し、額が出たら通常の流れ）
            for k in ("amount_yen", "amount_text"):
                inc["record"].pop(k, None)
            inc["record"]["money_pending"] = False
        inc.update(money_pending=keep.get("amount_state") == "未定", money_retry=[])
    else:
        iid = r.get("incident_id") or f"{sids[0]}-press-{sha(r['id'])[:12]}"
        inc = incidents.get(iid) or {"id": iid, "service_id": sids[0], "published": t.date().isoformat(), "errors": 0}
        inc.update(url=values["official_url"], title=f"{r['company']}の見舞金・補償（{'運営者の確認' if by == verify.METHOD_OPERATOR else 'Claude の確認'}）", status="tracking",
                   record={**(inc.get("record") or {}), "service_id": sids[0], "company": r["company"], **keep},
                   service_ids=sids, last_check=t.isoformat(), verified_by=by)
        incidents[iid] = inc
        _resolve_case(r, iid, t, by)
        url = values["official_url"]
        if urllib.parse.urlsplit(url).path in ("", "/") or url in ((services.get(sids[0]) or {}).get("news_pages") or []):
            inc["reread_after"] = "9999"                # お知らせ一覧・トップは本文として見張らない（一覧の見張りで続報を拾う）
    inc["operator_checked"] = {"at": t.isoformat(), "by": by, "url": values["official_url"], "review": r["id"]}
    if inc.get("review_sent") == r["id"]:
        return "sent"                                  # 送ったあとで止まった：2回は送らない
    run.deliver(inc, "followup_compensation", free, paid, inc["record"], review_pending=False, service_ids=sids)
    inc["review_sent"] = r["id"]
    run.queue_sns(inc, inc["record"], r["company"])     # 見舞金の額が確かめられたら SNS に1回（額がない・未定のときは投稿しない）
    log_event("review_sent", review=r["id"], incident=inc["id"], edited=r["status"] == "edit")
    return "sent"


def _resolve_case(r: dict, iid: str, t: datetime, by: str = verify.METHOD_OPERATOR) -> None:
    store = load_json(official.spath(official.PENDING), {})
    for c in store.values():
        if c.get("review") == r["id"]:
            c.update(status="confirmed", incident=iid, confirmed_at=t.isoformat(), method=by, last_check=t.isoformat())
    save_json(official.spath(official.PENDING), store)


def resolved(r: dict, incidents: dict) -> bool:
    """確認待ちの間に、自動で公式に確かめられた（金額が読めた・公式ページが見つかった）。"""
    if r["type"] == "amount":
        inc = incidents.get(r.get("incident_id") or "")
        return not inc or isinstance((inc.get("record") or {}).get("amount_yen"), int)
    store = load_json(official.spath(official.PENDING), {})
    case = next((c for c in store.values() if c.get("review") == r["id"]), None)
    return case is None or case.get("status") != "pending"


def send_interim(r: dict, services: dict, incidents: dict, t: datetime) -> bool:
    """24時間たっても押されない：金額なしの案内を1回だけ送る（公式サイトのリンクつき）。"""
    from . import run
    sids = [s for s in r["service_ids"] if s in services]
    domains = r["proposal"].get("domains") or []
    url = r["values"].get("official_url")
    if not url or not verify.domain_ok(url, domains):
        url = f"https://www.{domains[0]}/" if domains else None
    if not sids or not url:
        return False
    iid = r.get("incident_id") or f"{sids[0]}-press-{sha(r['id'])[:12]}"
    inc = incidents.get(iid)
    if inc and (inc.get("claude_check") or inc.get("operator_checked")):
        return True                                    # 公式で確認済み：「報じられています」の案内は送らない
    if inc and any(k in (inc.get("sent_kinds") or []) for k in ("followup_compensation", "alert", "press_notice")):
        return True                                    # 見舞金のお知らせは送ってある：2回は送らない
    if not inc:
        inc = {"id": iid, "service_id": sids[0], "url": url, "title": f"{r['company']}（報道あり・公式で確認中）", "status": "review_wait",
               "published": t.date().isoformat(), "errors": 0, "service_ids": sids}
        incidents[iid] = inc
    text = templates.press_reported(r["company"], url)
    run.deliver(inc, "press_notice", text, text, {"official_url": url, "service_id": sids[0]}, review_pending=True, service_ids=sids)
    log_event("review_interim", review=r["id"], incident=iid)
    return True


def sync(services: dict, incidents: dict, t: datetime | None = None) -> dict:
    """Worker の確認待ちを見て、決まったものを送り、期限（12時間の知らせ直し・24時間の案内）を見る。"""
    t = t or now()
    try:
        rows = _worker("GET", "/api/reviews").get("reviews") or []
    except Exception as e:
        log_event("review_list_error", error=str(e)[:200])
        return {"error": str(e)[:100]}
    out = Counter()
    for r in rows:
        try:
            created = datetime.fromisoformat(r["created_at"].replace("Z", "+00:00"))
            if r["status"] in ("ok", "edit"):
                status = "test_done" if r.get("test") else send_decided(r, services, incidents, t)
                _worker("POST", "/api/reviews/done", {"id": r["id"], "status": status, "incident_id": r.get("incident_id")})
                out[status] += 1
            elif r["status"] == "reject":
                _rejected(r, incidents)
                _worker("POST", "/api/reviews/done", {"id": r["id"], "status": "rejected_done"})
                out["rejected"] += 1
            elif r["status"] == "open" and not r.get("test"):
                if resolved(r, incidents):
                    _worker("POST", "/api/reviews/done", {"id": r["id"], "status": "canceled"})
                    out["canceled"] += 1
                    continue
                if not r.get("interim_at") and t - created >= timedelta(hours=INTERIM_HOURS):
                    if send_interim(r, services, incidents, t):
                        _worker("POST", "/api/reviews/done", {"id": r["id"], "interim": True, "incident_id": r.get("incident_id")})
                        out["interim"] += 1
                last = datetime.fromisoformat((r.get("notified_at") or r["created_at"]).replace("Z", "+00:00"))
                if r.get("notify_count", 0) < MAX_NOTIFY and t - last >= timedelta(hours=RENOTIFY_HOURS):
                    _worker("POST", "/api/reviews", {"id": r["id"], "renotify": True})
                    out["renotified"] += 1
        except Exception as e:
            log_event("review_error", review=r.get("id"), error=str(e)[:200])
    if rows:
        print("== 運営者の確認待ち == " + "・".join(f"{k}：{v}" for k, v in out.items()) + f"（未完了 {len(rows)}件）")
    return dict(out)


def _rejected(r: dict, incidents: dict) -> None:
    """「違う・送らない」：送らずに確認中に戻す（同じ金額では作り直さない）。"""
    if r["type"] == "amount":
        inc = incidents.get(r.get("incident_id") or "")
        if inc:
            inc.update(review=None, review_rejected=r["id"])
        return
    store = load_json(official.spath(official.PENDING), {})
    for c in store.values():
        if c.get("review") == r["id"]:
            c.update(review=None, review_rejected=(r.get("proposal") or {}).get("amount_yen"))
    save_json(official.spath(official.PENDING), store)


# ---- Claude（チャット側）に確認してもらう一覧（公開リポジトリの data/pending_checks.json） ----

PENDING_CHECKS = ROOT / "data" / "pending_checks.json"
PENDING_NOTE = ("Claude（チャット側）が公式ページを確認する事案の一覧。巡回のたびに作り直す（確認待ちがなければ空）。"
                "公開リポジトリのため、事案ID・会社名・公式URLの候補・報道の金額・報道のリンクだけを置く（利用者の情報や秘密は置かない）。"
                "確認の手順は docs/RUNBOOK.md の「Claude が公式ページを確認する」。type が downgrade のものは、確認済みの見舞金を下げる・なくす読み取り："
                "公式で確かめて data/downgrade_decisions.json に {事案ID: {\"decision\": \"send\"（訂正を送る）| \"discard\"（捨てる）, \"held_at\": その held_at, \"official_url\": 確かめたURL, \"checked_at\": 日付}} を書く")


def pending_checks(rows: list[dict], downgrades: list[dict] | None = None) -> dict:
    checks = []
    for r in rows:
        if r.get("status") != "open" or r.get("test") or not r.get("incident_id"):
            continue
        p = r.get("proposal") or {}
        checks.append({"id": r["incident_id"], "company": r.get("company") or p.get("company") or "",
                       "official_url_candidate": r.get("official_url") or (r.get("values") or {}).get("official_url"),
                       "press_amount": p.get("amount_yen") if isinstance(p.get("amount_yen"), int) else None,
                       "press_amounts": p.get("press_amounts") or "",
                       "press": [{"outlet": x.get("outlet"), "url": x.get("url")} for x in (p.get("press") or [])][:2]})
    return {"note": PENDING_NOTE, "checks": sorted(checks, key=lambda c: c["id"]) + list(downgrades or [])}


def downgrade_checks(incidents: dict) -> list[dict]:
    """金額を下げる訂正（run.hold_if_downgrade で止めたもの）。Claude が公式で確かめ、data/downgrade_decisions.json に send／discard を書く。"""
    out = []
    for iid, inc in (incidents or {}).items():
        h = inc.get("held_downgrade")
        if not h or inc.get("status") == "past_report":
            continue
        rec, new = inc.get("record") or {}, h.get("record") or {}
        out.append({"id": iid, "type": "downgrade", "company": rec.get("company") or "", "official_url_candidate": h.get("url"),
                    "held_at": h.get("at"),
                    "recorded": {"compensation_status": rec.get("compensation_status"), "amount_yen": rec.get("amount_yen")},
                    "read": {"compensation_status": new.get("compensation_status"), "amount_yen": new.get("amount_yen"),
                             "retracted": bool(new.get("retracted"))}})
    return sorted(out, key=lambda c: c["id"])


def _held_incidents() -> dict:
    from . import state_sync
    status, body = state_sync._req("GET", "/api/state/incidents.json")
    return json.loads(body.decode("utf-8")) if status == 200 and body else {}


def write_pending_checks() -> bool:
    """Worker のまだ開いている確認待ちから、data/pending_checks.json を作り直す（Worker に聞けないときは書き換えない）。変わったら True。"""
    try:
        rows = _worker("GET", "/api/reviews").get("reviews")
    except Exception as e:
        log_event("pending_checks_error", error=str(e)[:200])
        return False
    if rows is None:
        return False
    try:
        held = downgrade_checks(_held_incidents())
    except Exception as e:                            # 状態を読めないときは、前の一覧の downgrade をそのまま残す
        log_event("pending_checks_error", error=str(e)[:200])
        try:
            prev = json.loads(PENDING_CHECKS.read_text(encoding="utf-8")) if PENDING_CHECKS.exists() else {}
        except ValueError:
            prev = {}
        held = [c for c in prev.get("checks", []) if c.get("type") == "downgrade"]
    body = json.dumps(pending_checks(rows, held), ensure_ascii=False, indent=1) + "\n"
    old = PENDING_CHECKS.read_text(encoding="utf-8") if PENDING_CHECKS.exists() else ""
    if old == body:
        return False
    PENDING_CHECKS.write_text(body, encoding="utf-8")
    return True


if __name__ == "__main__":
    # python -m pipeline.review pending-checks：data/pending_checks.json を作り直す（Actions の pending-checks から）
    import sys
    if sys.argv[1:] == ["pending-checks"]:
        print("確認待ちの一覧を更新しました" if write_pending_checks() else "確認待ちの一覧は変更なし")
