"""30分ごとに GitHub Actions から呼ばれる本体（tracking-design.md）。

① 発見（手がかり）→ ② 確認（公式ページ）→ ③ 読み取り（項目と根拠）→ ④ 追跡（事案ごとの見張り）→ ⑥ 届け方
配信の判断は verify.py、配信文は templates.py、誰に届けるか（登録・プラン・1日1通）は Worker が決める。
"""
from __future__ import annotations

import sys
import traceback
from datetime import date, datetime, timedelta

from . import ai, archive, common, extract, outbound, templates, verify
from .collect import Polite, collect
from .common import STATE, html_to_text, load_json, log_event, now, save_json, sha
from .confirm import confirm
from .discover import discover

REMIND_DAYS = (7, 1)   # みまもりプラン
FREE_REMIND_DAY = 3    # 無料版（1回だけ）
HOT_DAYS = 30
NORMAL_DAYS = 180
INTERVAL = {"hot": timedelta(minutes=25), "normal": timedelta(hours=24), "cold": timedelta(days=7)}
BIG_COUNT = 100_000    # 登録していない人にも速報を送る公表件数
# 新しい見舞金・申請開始の可能性がある語（AI の上限に達していても、これがあれば読む）
URGENT_WORDS = ["見舞金", "お詫びの品", "おわびの品", "補償", "賠償", "返金", "QUOカード", "クオカード", "ポイント", "ギフト",
                "申請", "受付", "お申し込み", "お申込み"]
MAX_LINES = 400
_polite: Polite | None = None


def polite() -> Polite:
    global _polite
    if _polite is None:
        _polite = Polite()
    return _polite


def fetch_text(url: str) -> str:
    res = polite().fetch(url)
    if res.get("pdf"):
        return res.get("text", "")
    text, _ = html_to_text(res.get("text", ""))
    return text


def lines_of(text: str) -> list[str]:
    return [l.strip() for l in text.splitlines() if len(l.strip()) >= 4]


def line_hashes(text: str) -> list[str]:
    return [sha(l)[:12] for l in lines_of(text)][:MAX_LINES]


def added_lines(text: str, old: list[str]) -> list[str]:
    old = set(old or [])
    out = []
    for l in lines_of(text):
        if sha(l)[:12] not in old and l not in out:
            out.append(l)
    return out


def is_urgent(text: str) -> bool:
    return any(w in text for w in URGENT_WORDS)


def company_of(inc: dict, rec: dict, services: dict) -> str:
    return rec.get("company") or services[inc["service_id"]]["name"]


def next_day(t: datetime) -> str:
    return (t + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0).isoformat()


# ---- ③ 読み取り ----

def read_and_decide(inc: dict, text: str, allowed: list[str], urgent: bool, call=None) -> dict:
    call = call or ai.call
    a_raw, b_raw = extract.read_twice(text, inc["url"], urgent=urgent, call=call)
    a = verify.finalize(a_raw, text, inc["service_id"], inc["url"])
    b = verify.finalize(b_raw, text, inc["service_id"], inc["url"])
    published = date.fromisoformat(inc.get("published") or now().date().isoformat())
    d = verify.decide(a, b, text, allowed, published, inc.get("attempt", 0))
    if d["action"] == "safe_notice":
        arb = verify.finalize(extract.arbitrate(text, inc["url"], a_raw, b_raw, urgent=urgent, call=call),
                              text, inc["service_id"], inc["url"])
        d = verify.decide(a, b, text, allowed, published, inc.get("attempt", 0), arbiter=arb)
    return d


def deliver(inc: dict, kind: str, free: str, paid: str, rec: dict | None = None, **extra) -> None:
    if templates.lint(free, paid, extra.get("ask_text", ""), extra.get("answer_text", "")):
        log_event("lint_blocked", incident=inc["id"], message_kind=kind)
        return
    outbound.deliver(inc["id"], inc["service_id"], free, paid, kind=kind, record=rec, **extra)
    inc.setdefault("sent_kinds", []).append(kind)


def send_flash(inc: dict, rec: dict, services: dict, source_text: str) -> None:
    """A：新しい事案の速報。登録している人にはすぐ、登録していない人には大きな事案だけ（使っているかを聞く）。"""
    service = services[inc["service_id"]]
    company = company_of(inc, rec, services)
    cause = templates.cause_text(source_text)
    text = templates.flash(company, rec, cause)
    if rec.get("application_required") is False and rec.get("has_compensation"):
        text += "\n" + templates.no_application(company)
    big = (rec.get("affected_count") or 0) >= BIG_COUNT or rec.get("compensation_status") == "あり"
    deliver(inc, "flash", text, text, rec, big=big,
            ask_text=templates.flash_ask(company, service["name"], rec, cause) if big else "",
            answer_text=templates.answer_using(company, rec))
    common.bump_metric("flashed", 1)
    if rec.get("has_compensation"):
        try:
            outbound.post_x(templates.x_post(service["name"], rec))
        except Exception as e:
            log_event("x_error", error=str(e)[:200])


def send_follow_up(inc: dict, rec: dict, services: dict, condition: str) -> None:
    """B：続報。5つの条件（compensation・application・eligibility/correction・scam、期限前は remind）のときだけ。"""
    service = services[inc["service_id"]]
    company = company_of(inc, rec, services)
    today = now().date()
    free = templates.follow_up(company, service["name"], rec, condition, today, paid=False)
    paid = templates.follow_up(company, service["name"], rec, condition, today, paid=True)
    deliver(inc, f"followup_{condition}", free, paid, rec)


def follow_up_conditions(old: dict, new: dict, kinds: list[str] | None = None) -> list[str]:
    """前回の読み取りと比べて、続報を送る条件を返す（tracking-design.md 6. B の1・2・4・5）。"""
    conds = []
    if new.get("has_compensation") and not old.get("has_compensation"):
        conds.append("compensation")
    elif new.get("has_compensation") and (
            (new.get("application_url") and not old.get("application_url")) or
            (new.get("application_required") and old.get("application_required") is None) or
            "application" in (kinds or [])):
        conds.append("application")
    changed = [f for f in ("amount_yen", "deadline", "application_required") if old.get(f) is not None and old.get(f) != new.get(f)]
    if old.get("who_is_affected") and new.get("who_is_affected") and old["who_is_affected"] != new["who_is_affected"]:
        conds.append("eligibility")
    elif changed or (old.get("compensation_status") == "あり" and new.get("compensation_status") in ("なし", "検討中")):
        conds.append("correction")
    if new.get("scam_warning") and not old.get("scam_warning"):
        conds.append("scam")
    return conds


def process_new(inc: dict, services: dict, call=None) -> None:
    """新しい事案（または取り直し）を読み取り、速報を送る。"""
    service = services[inc["service_id"]]
    text = fetch_text(inc["url"])
    inc["source_hash"], inc["lines"] = sha(text), line_hashes(text)
    try:
        d = read_and_decide(inc, text, service["domains"], urgent=is_urgent(text), call=call)
    except ai.OverBudget:
        inc.update(status="deferred", retry_after=next_day(now()))   # AI の上限：翌日に回す
        log_event("deferred", incident=inc["id"])
        return
    action = d["action"]
    log_event("decision", incident=inc["id"], action=action)
    if action == "retry":
        inc.update(status="retry", attempt=inc.get("attempt", 0) + 1, retry_after=(now() + timedelta(hours=1)).isoformat())
        return
    if action == "drop":
        inc["status"] = "dropped"
        return
    if action == "safe_notice":
        msg = templates.safe_notice(service["name"], inc["url"])
        deliver(inc, "safe", msg, msg)
        inc.update(status="safe", last_check=now().isoformat())
        return
    rec = d["record"]
    parent = inc.get("parent")
    inc.update(record=rec, last_check=now().isoformat(), status="tracking")
    if parent:
        # 同じ会社の続きの発表：速報ではなく、前の事案と比べた続報だけ
        for cond in follow_up_conditions(parent.get("record") or {}, rec):
            send_follow_up(inc, rec, services, cond)
    else:
        send_flash(inc, rec, services, text)
    if rec.get("has_compensation"):
        archive.write_incident(inc, service["name"])


# ---- ④ 追跡 ----

def tier(inc: dict, today: date) -> str:
    rec = inc.get("record") or {}
    dl = rec.get("deadline")
    if inc.get("ended") or (dl and dl < today.isoformat()):
        return "ended"
    if rec.get("compensation_status") == "検討中":
        return "hot"                                    # 検討中は決まるまで hot
    if rec.get("has_compensation") and rec.get("application_required") and dl:
        return "hot"                                    # 申請受付中
    age = (today - date.fromisoformat(inc.get("published") or today.isoformat())).days
    if age <= HOT_DAYS:
        return "hot"
    if age <= NORMAL_DAYS:
        return "normal"
    return "cold"


def watch_urls(inc: dict, services: dict) -> list[str]:
    """事案ごとの見張り先：最初の発表・専用ページ（申請ページなど、公式ドメインのものだけ）。
    会社のお知らせ一覧は collect が2時間ごとに読み、新しい発表は同じ会社の事案の続きとして扱う。"""
    urls = [inc["url"]]
    app = (inc.get("record") or {}).get("application_url")
    if app and verify.domain_ok(app, services[inc["service_id"]]["domains"]) and app not in urls:
        urls.append(app)
    return urls


def fetch_all(inc: dict, services: dict) -> str:
    """見張り先（最初の発表＋専用ページ）をつないだ文。読み取りの根拠もこの中で確かめる。"""
    return "\n".join(fetch_text(u) for u in watch_urls(inc, services))


def watch(inc: dict, services: dict, t: datetime, call=None) -> None:
    """見張り：ページが変わっていなければ AI を使わない。変わっていたら増えた行だけを小さいモデルで判定し、
    意味のある変化のときだけ上位モデルで読み直す（cold は Batch API で半額）。"""
    call = call or ai.call
    service = services[inc["service_id"]]
    inc["last_check"] = t.isoformat()
    text = fetch_all(inc, services)
    h = sha(text)
    if h == inc.get("source_hash"):
        return
    new_lines = added_lines(text, inc.get("lines"))
    inc["source_hash"], inc["lines"] = h, line_hashes(text)
    if not new_lines:
        return                                          # 行が減っただけ・並びが変わっただけ
    try:
        judged = extract.judge_change(new_lines, inc.get("record") or {}, call=call)
    except Exception as e:
        log_event("change_judge_error", incident=inc["id"], error=str(e)[:200])
        return
    if not judged.get("meaningful"):
        return
    kinds = judged.get("kinds") or []
    urgent = "compensation" in kinds or "application" in kinds
    if inc.get("tier") == "cold" and not urgent:
        submit_batch(inc, text)
        return
    reread(inc, text, services, kinds, urgent, call)


def reread(inc: dict, text: str, services: dict, kinds: list[str], urgent: bool, call=None) -> None:
    service = services[inc["service_id"]]
    inc["attempt"] = 1
    try:
        d = read_and_decide(inc, text, service["domains"], urgent=urgent, call=call)
    except ai.OverBudget:
        inc["reread_after"] = next_day(now())
        return
    log_event("watch_changed", incident=inc["id"], action=d["action"], kinds=kinds)
    if d["action"] != "send":
        return
    apply_new_record(inc, d["record"], services, kinds)


def apply_new_record(inc: dict, new: dict, services: dict, kinds: list[str] | None = None) -> None:
    old = inc.get("record") or {}
    conds = follow_up_conditions(old, new, kinds)
    inc["record"] = new
    if any(w in "".join(new.get("steps") or []) for w in ("受付を終了", "受付は終了")):
        inc["ended"] = True
    for cond in conds:
        send_follow_up(inc, new, services, cond)
    if new.get("has_compensation"):
        archive.write_incident(inc, services[inc["service_id"]]["name"])


def submit_batch(inc: dict, text: str) -> None:
    reqs = [{"custom_id": f"{sha(inc['id'])[:20]}-{x}", "params": extract.request(instruct, text, inc["url"])}
            for x, instruct in (("a", extract.INSTRUCT_A), ("b", extract.INSTRUCT_B))]
    try:
        inc["batch"] = {"id": ai.batch_submit(reqs), "hash": sha(text), "at": now().isoformat()}
    except Exception as e:
        log_event("batch_error", incident=inc["id"], error=str(e)[:200])


def collect_batch(inc: dict, services: dict) -> None:
    b = inc["batch"]
    try:
        out = ai.batch_results(b["id"])
    except Exception as e:
        log_event("batch_error", incident=inc["id"], error=str(e)[:200])
        return
    if out is None:
        return
    del inc["batch"]
    key = sha(inc["id"])[:20]
    ma, mb = out.get(f"{key}-a"), out.get(f"{key}-b")
    if not ma or not mb:
        return
    text = fetch_all(inc, services)
    if sha(text) != b["hash"]:
        return                                          # 読み取りの間にページが変わった：次の見張りで読み直す
    service = services[inc["service_id"]]
    a = verify.finalize(ai.json_of(ma), text, inc["service_id"], inc["url"])
    bb = verify.finalize(ai.json_of(mb), text, inc["service_id"], inc["url"])
    d = verify.decide(a, bb, text, service["domains"], date.fromisoformat(inc["published"]), 1)
    if d["action"] == "send":
        apply_new_record(inc, d["record"], services)


def remind(inc: dict, services: dict) -> None:
    """B-3：申請期限が近い（無料は3日前に1回、有料は7日前と前日）。申請が要らない事案には送らない。"""
    rec = inc.get("record") or {}
    if not rec.get("has_compensation") or rec.get("application_required") is False:
        return
    left = templates.days_left(rec.get("deadline"), now().date())
    if left is None:
        return
    name = services[inc["service_id"]]["name"]
    done = inc.setdefault("reminded", [])
    for d in REMIND_DAYS:
        if left == d and d not in done:
            outbound.deliver(inc["id"], inc["service_id"], "", templates.reminder(name, rec, left),
                             kind="reminder_eve" if d == 1 else "reminder", record=rec)
            done.append(d)
    if left == FREE_REMIND_DAY and "free" not in done:
        outbound.deliver(inc["id"], inc["service_id"], templates.free_reminder(name, rec, left), "",
                         kind="reminder_free", record=rec)
        done.append("free")


def attach_parent(inc: dict, incidents: dict, today: date) -> None:
    """同じ会社の、追跡中の事案があれば、その続きの発表として扱う。"""
    for other in incidents.values():
        if other is inc or other["service_id"] != inc["service_id"] or not other.get("record"):
            continue
        if tier(other, today) != "ended" and other["id"] != inc["id"]:
            inc["parent_id"] = other["id"]
            return


def print_summary(incidents: dict, services: dict, t: datetime) -> None:
    """Actions のログに出す一覧（公式発表の事実だけ。利用者の情報や人数は出さない）。"""
    since = (t.date() - timedelta(days=30)).isoformat()
    recent = [i for i in incidents.values() if i.get("published", "") >= since]
    print(f"== 追跡中の事案（30日以内に見つけたもの {len(recent)}件） ==")
    for i in sorted(recent, key=lambda x: x.get("published", ""), reverse=True)[:40]:
        rec = i.get("record") or {}
        name = services.get(i["service_id"], {}).get("name", i["service_id"])
        facts = [f"見舞金：{rec.get('compensation_status', '未読')}"]
        if rec.get("affected_count"):
            facts.append(f"件数：{rec['affected_count']:,}")
        if rec.get("deadline"):
            facts.append(f"期限：{rec['deadline']}")
        print(f"- {name}［{i.get('status')}・{i.get('tier') or tier(i, t.date()) if rec else '-'}］{'・'.join(facts)} {i['url']}")
    autos = load_json(STATE / "services_auto.json", {})
    print(f"== 自動で追加した会社 {len(autos)}社 ==")
    for sid, s in autos.items():
        print(f"- {s.get('name')}（{'・'.join(s.get('domains', []))}・{s.get('added_at')}） 根拠：{s.get('evidence_url')}")


def main() -> int:
    services = common.load_services()
    incidents = load_json(STATE / "incidents.json", {})
    p = polite()
    try:
        discover(p)   # ① 発見：手がかりを集める（AI なし）
    except Exception as e:
        log_event("error", stage="discover", error=str(e)[:300])
        traceback.print_exc()
    t = now()
    found = 0
    for c in collect(polite=p, services=services):   # 各社の公式のお知らせ一覧（公式ページなので確認済み）
        iid = f"{c['service_id']}-{sha(c['url'])}"
        if iid in incidents:
            continue
        found += 1
        incidents[iid] = {"id": iid, "service_id": c["service_id"], "url": c["url"], "title": c["title"],
                          "published": t.date().isoformat(), "status": "pending", "attempt": 0, "errors": 0}
        attach_parent(incidents[iid], incidents, t.date())
    common.bump_metric("confirmed", found)
    try:
        for iid in confirm(p, services, incidents):   # ② 確認：手がかりから公式ページを探す
            attach_parent(incidents[iid], incidents, t.date())
    except Exception as e:
        log_event("error", stage="confirm", error=str(e)[:300])
        traceback.print_exc()

    for inc in incidents.values():
        if inc["service_id"] not in services:
            continue
        try:
            st = inc["status"]
            if st == "pending" or (st in ("retry", "deferred") and inc.get("retry_after", "") <= t.isoformat()):
                if inc.get("parent_id") in incidents:
                    inc["parent"] = {"record": incidents[inc["parent_id"]].get("record")}
                process_new(inc, services)
                inc.pop("parent", None)
            elif st in ("tracking", "sent", "corrected", "leak_sent", "no_compensation"):
                inc["status"] = "tracking"
                inc["tier"] = tier(inc, t.date())
                if inc.get("batch"):
                    collect_batch(inc, services)
                elif inc["tier"] != "ended" and inc.get("reread_after", "") <= t.isoformat():
                    last = inc.get("last_check") or "2000-01-01T00:00:00+09:00"
                    if datetime.fromisoformat(last) + INTERVAL[inc["tier"]] <= t:
                        watch(inc, services, t)
                remind(inc, services)
        except Exception as e:
            inc["errors"] = inc.get("errors", 0) + 1
            log_event("error", incident=inc["id"], error=str(e)[:300])
            traceback.print_exc()
            if inc["errors"] == 3:
                outbound.notify_operator(f"自動処理で3回続けて失敗した事案があります：{inc['id']}（自動で再試行を続けます）")
    save_json(STATE / "incidents.json", incidents)
    archive.write_index(incidents, services)
    print_summary(incidents, services, t)
    s = ai.month_summary()
    print(f"== AI の使用量（今月） == {s['tokens']:,} トークン・約 {s['usd']:.2f} ドル（約 {s['yen']:,} 円） {s['by_purpose']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
