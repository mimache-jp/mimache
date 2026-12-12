"""⑧ 初期データ：運営者が確かめた「受付中・検討中」の事案を取り込む（tracking-design.md 8.）。

使い方：data/import/incidents.json（形式は data/import/incidents.example.json）を置き、
GitHub Actions の import-incidents を手動で実行する。取り込んだ事案は「受付中」で見られるようになり、
次の巡回から ④ 追跡の対象になる。取り込みではだれにも送らない（LINE の push はしない）。

確かめること：公式URL・申請ページが https で公式ドメインにあること、日付の形、見舞金の状態の値。
1件でも合わなければ、その件は取り込まずに理由を表示する。
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import date
from pathlib import Path

from . import common, outbound, templates, verify
from .common import STATE, load_json, now, save_json, sha

STATUSES = {"あり", "検討中", "なし", "不明"}
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def check(item: dict, services: dict) -> tuple[str | None, list[str], list[str]]:
    """(service_id, 公式ドメイン, 問題の一覧)。"""
    problems = []
    sid = item.get("service_id")
    if sid:
        if sid not in services:
            problems.append(f"service_id {sid} が登録できる会社の一覧にない")
            return sid, [], problems
        domains = services[sid]["domains"]
    else:
        domain = (item.get("domain") or "").lower().strip()
        if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", domain):
            problems.append("service_id がないときは domain（公式ドメイン）が要る")
            return None, [], problems
        if not item.get("company"):
            problems.append("service_id がないときは company（会社名）が要る")
        domains = [domain]
    if not verify.domain_ok(item.get("official_url"), domains):
        problems.append("official_url が https の公式ドメインではない")
    if item.get("application_url") and not verify.domain_ok(item["application_url"], domains):
        problems.append("application_url が https の公式ドメインではない")
    for f in ("announced_at", "deadline"):
        if item.get(f) and not DATE.match(item[f]):
            problems.append(f"{f} は YYYY-MM-DD で書く")
    comp = item.get("compensation") or {}
    if comp.get("status") not in STATUSES:
        problems.append("compensation.status は あり／検討中／なし／不明 のどれか")
    if comp.get("amount_yen") is not None and not isinstance(comp["amount_yen"], int):
        problems.append("compensation.amount_yen は整数")
    if item.get("application_required") not in (True, False, None):
        problems.append("application_required は true／false／null")
    if templates.lint(item.get("who_is_affected") or "", comp.get("form") or ""):
        problems.append("言い切りの語が入っている")
    return sid, domains, problems


def to_record(item: dict, sid: str) -> dict:
    comp = item.get("compensation") or {}
    rec = {
        "company": item.get("company"), "service_names": [item["service_name"]] if item.get("service_name") else [],
        "announced_at": item.get("announced_at"), "report_no": None, "affected_count": item.get("affected_count"),
        "leaked_items": item.get("leaked_items") or [], "who_is_affected": item.get("who_is_affected"),
        "compensation": {"status": comp.get("status", "不明"), "amount_yen": comp.get("amount_yen"), "form": comp.get("form")},
        "application_required": item.get("application_required"), "application_url": item.get("application_url"),
        "deadline": item.get("deadline"), "how_notified": None, "scam_warning": None, "steps": [], "needed": [],
        "evidence": {}, "unknown": [], "source": "operator",
    }
    rec.update(service_id=sid, official_url=item["official_url"], compensation_status=rec["compensation"]["status"],
               has_compensation=rec["compensation"]["status"] == "あり", amount_yen=comp.get("amount_yen"),
               amount_text=comp.get("form"), eligibility=item.get("who_is_affected"), quotes={})
    return rec


def run(path: Path, fetch=None) -> int:
    from .run import fetch_text, line_hashes
    fetch = fetch or fetch_text
    data = load_json(path, {})
    services = common.load_services()
    incidents = load_json(STATE / "incidents.json", {})
    autos = load_json(STATE / "services_auto.json", {})
    today = now().date()
    ok = ng = 0
    for n, item in enumerate(data.get("incidents", []), 1):
        sid, domains, problems = check(item, services)
        if problems:
            ng += 1
            print(f"{n}. 取り込まない：{item.get('company') or sid}：" + "・".join(problems))
            continue
        if not sid:
            sid = ("imp-" + re.sub(r"[^a-z0-9]+", "-", verify.registrable_domain(item["official_url"])).strip("-"))[:40]
            if sid not in services:
                autos[sid] = {"name": item.get("service_name") or item["company"], "domains": domains,
                              "keywords": [item["company"]], "category": "その他", "auto_added": False,
                              "added_at": today.isoformat(), "evidence_url": item["official_url"], "added_by": "import"}
                services[sid] = autos[sid]
        rec = to_record(item, sid)
        iid = f"{sid}-{sha(item['official_url'])}"
        inc = incidents.get(iid) or {"id": iid, "service_id": sid, "url": item["official_url"], "title": item.get("title") or "",
                                     "published": item.get("announced_at") or today.isoformat(), "attempt": 1, "errors": 0}
        inc.update(status="tracking", record=rec, imported=today.isoformat(), last_check=now().isoformat())
        try:
            text = fetch(item["official_url"])
            inc["source_hash"], inc["lines"] = sha(text), line_hashes(text)
        except Exception as e:
            print(f"{n}. 公式ページを読めなかった（追跡の最初の回で読み直す）：{e}")
        incidents[iid] = inc
        name = services[sid]["name"]
        company = item.get("company") or name
        if rec["has_compensation"]:
            free, paid = templates.free_alert(name, rec, today), templates.paid_guide(name, rec, today)
            if rec.get("application_required") is False:
                free = paid = "\n".join([f"【受付中】{name}の見舞金・補償", templates.no_application(company), f"公式発表：{rec['official_url']}"])
        else:
            free = paid = templates.flash(company, rec)
        if templates.lint(free, paid):
            print(f"{n}. 取り込まない：配信文に言い切りの語が入る")
            ng += 1
            continue
        outbound.deliver(iid, sid, free, paid, kind="alert" if rec["has_compensation"] else "flash", record=rec, silent=True)
        ok += 1
        print(f"{n}. 取り込んだ：{name}（見舞金：{rec['compensation_status']}・期限：{rec.get('deadline') or 'なし'}）")
    save_json(STATE / "incidents.json", incidents)
    save_json(STATE / "services_auto.json", autos)
    print(f"== 取り込み：{ok}件・取り込まなかった {ng}件 ==")
    return 0 if ng == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file", nargs="?", default=str(common.DATA / "import" / "incidents.json"))
    return run(Path(ap.parse_args().file))


if __name__ == "__main__":
    sys.exit(main())
