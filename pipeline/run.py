"""30分ごとに GitHub Actions から呼ばれる本体。

収集 → 公式ページ取得 → 2回の読み取り → 照合 → 配信 → SNS → アーカイブ
に加えて、配信済みの事案を7日間見張り（訂正）、期限前の再通知を送る。
"""
from __future__ import annotations

import sys
import traceback
from datetime import date, timedelta

from . import archive, common, extract, outbound, templates, verify
from .collect import Polite, collect
from .confirm import confirm
from .discover import discover
from .common import DATA, STATE, html_to_text, http_get, load_json, log_event, now, save_json, sha

WATCH_DAYS = 7
WATCH_EVERY_HOURS = 6
REMIND_DAYS = (7, 1)   # みまもりプラン
FREE_REMIND_DAY = 3    # 無料版（1回だけ）


def fetch_text(url: str) -> str:
    text, _ = html_to_text(http_get(url))
    return text


def _decide(inc: dict, text: str, allowed: list[str]) -> dict:
    a, b = extract.read_twice(text, inc["url"])
    for r in (a, b):
        r["service_id"], r["official_url"] = inc["service_id"], inc["url"]
    published = now().date()
    d = verify.decide(a, b, text, allowed, published, inc["attempt"])
    if d["action"] == "safe_notice":
        arb = extract.arbitrate(text, inc["url"], a, b)
        arb["service_id"], arb["official_url"] = inc["service_id"], inc["url"]
        d = verify.decide(a, b, text, allowed, published, inc["attempt"], arbiter=arb)
    return d


def _send_full(inc: dict, rec: dict, service: dict, kind: str = "alert", changed: list[str] | None = None) -> None:
    today = now().date()
    name = service["name"]
    free = templates.free_alert(name, rec, today)
    paid = templates.correction(name, rec, changed, today) if changed else templates.paid_guide(name, rec, today)
    if templates.lint(free, paid):
        log_event("lint_blocked", incident=inc["id"])
        free, paid = (templates.safe_notice(name, rec["official_url"]),) * 2
        kind = "safe"
    outbound.deliver(inc["id"], inc["service_id"], free, paid, kind=kind, record=rec)
    if kind == "alert":
        try:
            outbound.post_x(templates.x_post(name, rec))
        except Exception as e:
            log_event("x_error", error=str(e)[:200])


def process_new_or_retry(inc: dict, services: dict) -> None:
    service = services[inc["service_id"]]
    text = fetch_text(inc["url"])
    inc["source_hash"] = sha(text)
    d = _decide(inc, text, service["domains"])
    action = d["action"]
    log_event("decision", incident=inc["id"], action=action)
    if action == "retry":
        inc.update(status="retry", attempt=inc["attempt"] + 1,
                   retry_after=(now() + timedelta(hours=1)).isoformat())
        return
    if action == "drop":
        inc["status"] = "dropped"
        return
    if action == "safe_notice":
        msg = templates.safe_notice(service["name"], inc["url"])
        outbound.deliver(inc["id"], inc["service_id"], msg, msg, kind="safe")
        inc.update(status="safe", last_check=now().isoformat())
        return
    rec = d["record"]
    inc["record"] = rec
    inc["last_check"] = now().isoformat()
    if not rec.get("has_compensation"):
        # 漏えいのお知らせを配信し、見張りを続ける（後から見舞金が出たら速報を配信する）
        name = service["name"]
        free, paid = templates.leak_alert(name, rec, False), templates.leak_alert(name, rec, True)
        if templates.lint(free, paid):
            log_event("lint_blocked", incident=inc["id"])
            free = paid = templates.safe_notice(name, rec["official_url"])
        outbound.deliver(inc["id"], inc["service_id"], free, paid, kind="leak", record=rec)
        inc["status"] = "leak_sent"
        return
    _send_full(inc, rec, service)
    inc["status"] = "sent"
    archive.write_incident(inc, service["name"])


def watch(inc: dict, services: dict) -> None:
    """配信後7日間、公式ページの変更を見張る。"""
    service = services[inc["service_id"]]
    text = fetch_text(inc["url"])
    inc["last_check"] = now().isoformat()
    if sha(text) == inc.get("source_hash"):
        return
    inc["source_hash"] = sha(text)
    inc["attempt"] = 1
    d = _decide(inc, text, service["domains"])
    log_event("watch_changed", incident=inc["id"], action=d["action"])
    if d["action"] != "send":
        return
    new = d["record"]
    old = inc.get("record") or {}
    changed = verify.same(old, new) if old else []
    if inc["status"] in ("safe", "leak_sent", "no_compensation"):
        if new.get("has_compensation"):
            inc["record"] = new
            _send_full(inc, new, service)
            inc["status"] = "sent"
            archive.write_incident(inc, service["name"])
    elif changed:
        inc["record"] = new
        _send_full(inc, new, service, kind="correction", changed=changed)
        inc["status"] = "corrected"
        archive.write_incident(inc, service["name"])


def remind(inc: dict, services: dict) -> None:
    rec = inc.get("record") or {}
    left = templates.days_left(rec.get("deadline"), now().date())
    if left is None:
        return
    name = services[inc["service_id"]]["name"]
    done = inc.setdefault("reminded", [])
    for d in REMIND_DAYS:
        if left == d and d not in done:
            text = templates.reminder(name, rec, left)
            outbound.deliver(inc["id"], inc["service_id"], "", text, kind="reminder", record=rec)
            done.append(d)
    # 無料版は期限の3日前に1回だけ（本人の申請が要らないと発表された事案には送らない）
    if left == FREE_REMIND_DAY and "free" not in done and rec.get("application_required") is not False:
        text = templates.free_reminder(name, rec, left)
        outbound.deliver(inc["id"], inc["service_id"], text, "", kind="reminder_free", record=rec)
        done.append("free")


def main() -> int:
    services = common.load_services()
    incidents = load_json(STATE / "incidents.json", {})
    polite = Polite()
    try:
        discover(polite)   # ① 発見：手がかりを集める（AI なし）
    except Exception as e:
        log_event("error", stage="discover", error=str(e)[:300])
        traceback.print_exc()
    found = 0
    for c in collect(polite=polite, services=services):   # 各社の公式のお知らせ一覧（公式ページなので確認済み）
        iid = f"{c['service_id']}-{sha(c['url'])}"
        if iid not in incidents:
            found += 1
        incidents.setdefault(iid, {"id": iid, "service_id": c["service_id"], "url": c["url"],
                                   "title": c["title"], "published": now().date().isoformat(),
                                   "status": "pending", "attempt": 0, "errors": 0})
    common.bump_metric("confirmed", found)
    try:
        confirm(polite, services, incidents)   # ② 確認：手がかりから公式ページを探す
    except Exception as e:
        log_event("error", stage="confirm", error=str(e)[:300])
        traceback.print_exc()
    t = now()
    for inc in incidents.values():
        if inc["service_id"] not in services:
            continue
        try:
            st = inc["status"]
            if st == "pending" or (st == "retry" and inc.get("retry_after", "") <= t.isoformat()):
                process_new_or_retry(inc, services)
            elif st in ("sent", "corrected", "safe", "leak_sent", "no_compensation"):
                age = (t.date() - date.fromisoformat(inc["published"])).days
                last = inc.get("last_check", "")
                if age <= WATCH_DAYS and last <= (t - timedelta(hours=WATCH_EVERY_HOURS)).isoformat():
                    watch(inc, services)
                if inc["status"] in ("sent", "corrected"):
                    remind(inc, services)
        except Exception as e:
            inc["errors"] = inc.get("errors", 0) + 1
            log_event("error", incident=inc["id"], error=str(e)[:300])
            traceback.print_exc()
            if inc["errors"] == 3:
                outbound.notify_operator(f"自動処理で3回続けて失敗した事案があります：{inc['id']}（自動で再試行を続けます）")
    save_json(STATE / "incidents.json", incidents)
    archive.write_index(incidents, services)
    return 0


if __name__ == "__main__":
    sys.exit(main())
