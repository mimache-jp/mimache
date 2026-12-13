"""運営者の確認待ち：公式ページを自動で読めない「金額あり」の事案を、運営者の LINE ですぐ確かめてから送る。

対象（どちらか）：
- press：自動で公式確認できず「確認中」の事案のうち、主要な報道機関の2社以上が見舞金・補償の金額を報じているもの
  （同じ配信元の転載は1社と数える。config/press.json）
- amount：公式で見舞金「あり」は確認できたが、金額を読み取れなかった事案（読み直しの予定がもう残っていないもの）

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
MAX_PRESS_READ = 4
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


def first_sentence(text: str, words: tuple[str, ...]) -> str:
    for s in sentences(text):
        if any(w in s for w in words) and 8 <= len(s) <= 160:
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


def read_press(polite, urls: list[str]) -> list[dict]:
    """報道を読む：[{outlet, url, yen: [..], quote, who, procedure, count}]（主要な報道機関のものだけ）。"""
    out = []
    for u in list(dict.fromkeys(urls))[-MAX_PRESS_READ:]:
        if not u or not u.startswith("http"):
            continue
        text, why = official.get_page(polite, u)
        if why:
            continue
        name = outlet_of(u, text)
        if not name:
            continue
        money = money_in(text)
        out.append({"outlet": name, "url": u, "yen": [v for v, _ in money], "quote": money[0][1] if money else "",
                    "who": first_sentence(text, ("対象",)), "procedure": first_sentence(text, ("申請", "手続き", "送付", "案内", "付与")),
                    "count": count_in(text)})
    return out


def press_amount(press: list[dict]) -> tuple[int | None, list[dict]]:
    """金額を報じた報道機関（配信元ごとに1社）が2社以上なら、いちばん多く報じられた額と、その報道（2件）。"""
    by_outlet = {}
    for p in press:
        if p["yen"] and p["outlet"] not in by_outlet:
            by_outlet[p["outlet"]] = p
    if len(by_outlet) < MIN_OUTLETS:
        return None, list(by_outlet.values())
    votes = Counter(v for p in by_outlet.values() for v in set(p["yen"]))
    amount = votes.most_common(1)[0][0]
    picked = sorted(by_outlet.values(), key=lambda p: amount not in p["yen"])
    return amount, picked[:2]


def press_urls_for(company: str, case: dict | None = None) -> list[str]:
    """その会社の報道のリンク：確認中の事案と、手がかり（leads）から。"""
    from .confirm import core_name
    urls = list((case or {}).get("press_urls") or [])
    key = core_name(company)
    for lead in (load_json(common.STATE / "leads.json", {}).get("leads") or {}).values():
        if len(key) >= 2 and key in core_name(lead.get("company") or lead.get("title") or ""):
            urls += lead.get("urls") or []
    return list(dict.fromkeys(u for u in urls if u))


def scan_cases(polite, t: datetime | None = None) -> int:
    """確認中の事案の報道を読み、金額・件数を記録する（検索の上限の調整と、確認待ちの条件に使う）。読んだ数を返す。"""
    t = t or now()
    store = load_json(official.spath(official.PENDING), {})
    n = 0
    for case in store.values():
        if case.get("status") != "pending":
            continue
        if (case.get("press_scanned") or "") > (t - timedelta(hours=SCAN_EVERY_HOURS)).isoformat():
            continue
        urls = press_urls_for(case["company"], case)
        if not urls:
            continue
        press = read_press(polite, urls)
        case["press_scanned"] = t.isoformat()
        case["press"] = [{k: p[k] for k in ("outlet", "url", "yen", "quote", "who", "procedure")} for p in press][:4]
        case["press_money"] = any(p["yen"] for p in press)
        counts = [p["count"] for p in press if p.get("count")]
        if counts:
            case["affected_count"] = max(counts + [case.get("affected_count") or 0])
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
            "proposal": {"amount_yen": amount, "amount_text": top.get("quote", "")[:120], "who": top.get("who", ""),
                         "procedure": top.get("procedure", ""), "deadline": None, "url_kind": kind, "domains": domains,
                         "press": [{"outlet": p["outlet"], "url": p["url"]} for p in picked]}}


def money_open(inc: dict, t: datetime) -> bool:
    """公式で見舞金ありだが金額がなく、自動の読み直しの予定がもう残っていない。"""
    rec = inc.get("record") or {}
    if not (rec.get("has_compensation") or rec.get("compensation_status") == "あり"):
        return False
    if isinstance(rec.get("amount_yen"), int) or rec.get("retracted") or rec.get("compensation_status") == "終了":
        return False
    return not any(x > t.isoformat() for x in inc.get("money_retry") or [])


def proposal_for_incident(polite, inc: dict, services: dict, incidents: dict, *, test: bool = False) -> dict | None:
    """amount：公式で見舞金ありと確認できたが、金額を読み取れなかった事案（test は動作の確かめ用）。"""
    from .run import company_of
    rec = inc.get("record") or {}
    sid = inc["service_id"]
    if sid not in services:
        return None
    sids = inc.get("service_ids") or [sid]
    company = company_of(inc, rec, services)
    press = read_press(polite, press_urls_for(company))
    amount, picked = press_amount(press)
    picked = picked or [p for p in press if p["yen"]][:2] or press[:2]
    if test and isinstance(rec.get("amount_yen"), int):
        amount = rec["amount_yen"]
    domains = domains_of(sids, services, company)
    url, kind = candidate_url(sid, services, domains, inc.get("url"))
    top = picked[0] if picked else {}
    return {"id": review_id("test" if test else "amount", inc["id"]), "type": "amount", "incident_id": inc["id"], "test": test,
            "company": company, "service_ids": sids, "official_url": url,
            "proposal": {"amount_yen": amount, "amount_text": (rec.get("amount_text") or top.get("quote") or "")[:120],
                         "who": (rec.get("who_is_affected") or top.get("who") or "")[:200],
                         "procedure": procedure_of(rec) or top.get("procedure", ""), "deadline": rec.get("deadline"),
                         "url_kind": kind, "domains": domains, "press": [{"outlet": p["outlet"], "url": p["url"]} for p in picked]}}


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
        p = proposal_for_incident(polite, inc, services, incidents)
        if p:
            put(p)
            inc.update(review=p["id"], review_at=t.isoformat())
            made.append(p["id"])
    return made


# ---- 決まったものを送る・期限を見る ----

def money_record(values: dict, edited: bool) -> dict:
    """運営者が確かめた内容から、配信に使う項目。「合っている」のときは金額と公式URL（と期限）だけを使い、
    報道の書き方（対象・手続き）は送らない。直したときは運営者が入れた内容を使う。"""
    yen = values.get("amount_yen")
    rec = {"official_url": values["official_url"], "compensation_status": "あり", "has_compensation": True,
           "amount_yen": yen, "amount_text": (values.get("amount_text") if edited else "") or f"{yen:,}円",
           "deadline": values.get("deadline") or None, "verified_by": verify.METHOD_OPERATOR}
    if edited:
        proc = values.get("procedure") or ""
        rec["application_required"] = False if re.search(r"不要|必要(は)?(ありません|ない)", proc) else (True if "必要" in proc or "申請" in proc else None)
        if values.get("who"):
            rec["eligibility"] = values["who"][:120]
        if proc:
            rec["user_action"] = proc[:120]
    return rec


def valid(values: dict, domains: list[str]) -> list[str]:
    from .confirm import not_official
    errs = []
    url = values.get("official_url") or ""
    if not url.startswith("https://") or not verify.domain_ok(url, domains) or not_official(url):
        errs.append("公式URLが公式ドメインではない")
    if not isinstance(values.get("amount_yen"), int) or not 0 < values["amount_yen"] < 10_000_000:
        errs.append("金額がない")
    return errs


def send_decided(r: dict, services: dict, incidents: dict, t: datetime) -> str:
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
    money = money_record(values, r["status"] == "edit")
    if r["type"] == "amount" and r.get("incident_id") in incidents:
        inc = incidents[r["incident_id"]]
        inc["record"] = {**(inc.get("record") or {}), **money}
        inc.update(money_pending=False, money_retry=[])
    else:
        iid = r.get("incident_id") or f"{sids[0]}-press-{sha(r['id'])[:12]}"
        inc = incidents.get(iid) or {"id": iid, "service_id": sids[0], "published": t.date().isoformat(), "errors": 0}
        inc.update(url=values["official_url"], title=f"{r['company']}の見舞金・補償（運営者の確認）", status="tracking",
                   record={**(inc.get("record") or {}), "service_id": sids[0], "company": r["company"], **money},
                   service_ids=sids, last_check=t.isoformat(), verified_by=verify.METHOD_OPERATOR)
        incidents[iid] = inc
        _resolve_case(r, iid, t)
        url = values["official_url"]
        if urllib.parse.urlsplit(url).path in ("", "/") or url in ((services.get(sids[0]) or {}).get("news_pages") or []):
            inc["reread_after"] = "9999"                # お知らせ一覧・トップは本文として見張らない（一覧の見張りで続報を拾う）
    inc["operator_checked"] = {"at": t.isoformat(), "by": verify.METHOD_OPERATOR, "url": values["official_url"], "review": r["id"]}
    if inc.get("review_sent") == r["id"]:
        return "sent"                                  # 送ったあとで止まった：2回は送らない
    company = run.company_of(inc, inc["record"], services)
    name = services[inc["service_id"]]["name"]
    free = templates.follow_up(company, name, inc["record"], "compensation", t.date(), paid=False)
    paid = templates.follow_up(company, name, inc["record"], "compensation", t.date(), paid=True)
    run.deliver(inc, "followup_compensation", free, paid, inc["record"], review_pending=False, service_ids=sids)
    inc["review_sent"] = r["id"]
    log_event("review_sent", review=r["id"], incident=inc["id"], edited=r["status"] == "edit")
    return "sent"


def _resolve_case(r: dict, iid: str, t: datetime) -> None:
    store = load_json(official.spath(official.PENDING), {})
    for c in store.values():
        if c.get("review") == r["id"]:
            c.update(status="confirmed", incident=iid, confirmed_at=t.isoformat(), method=verify.METHOD_OPERATOR, last_check=t.isoformat())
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
