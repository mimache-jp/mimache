"""運営者が確かめた公式ドメインを記録し、その会社の「公式発表を確認中」の事案をすぐ確かめ直す
（GitHub Actions の official-recheck で動かす。本番の状態を書き換える）。

1. ドメインのファイル（data/import/domains-*.json）を、記録済みドメイン（state/official_domains.json）に入れる
2. その会社の「確認中」の事案を、予定の時刻を待たずに確かめ直す（まだ持っていなければ「確認中」として足す）
3. 公式で確かめられたら、ほかの事案と同じ読み取りとお金の確かめ（run.process_new）にかける
   配信は DRY_RUN が "0" でない限りしない
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import ai, common, official  # noqa: E402
from pipeline.common import load_json, save_json  # noqa: E402


def find_case(store: dict, entry: dict) -> tuple[str | None, dict | None]:
    from pipeline.confirm import core_name
    names = {core_name(n) for n in [entry["company"], *(entry.get("aliases") or [])] if len(core_name(n)) >= 2}
    for key, c in store.items():
        cn = {core_name(n) for n in [c.get("company") or "", *(c.get("aliases") or [])] if len(core_name(n)) >= 2}
        if names & cn:
            return key, c
    return None, None


def describe(inc: dict) -> str:
    rec = inc.get("record") or {}
    parts = [f"状態 {inc.get('status')}", f"確認 {inc.get('verified_by') or '直接'}"]
    if rec:
        parts.append(f"見舞金 {rec.get('compensation_status') or '不明'}")
        if rec.get("amount_yen"):
            parts.append(f"金額 {rec['amount_yen']}円・手続き {rec.get('application_required')}")
        if rec.get("leak_certainty"):
            parts.append(f"言い方 {rec.get('leak_word') or '漏えい'}／{rec['leak_certainty']}")
    if inc.get("report_no"):
        parts.append(f"第{inc['report_no']}報")
    return "・".join(parts)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--reject", default="", help="自動の確認で誤って作った事案の id（カンマ区切り）。消して「確認中」に戻す")
    args = ap.parse_args()
    spec = json.loads(Path(args.file).read_text(encoding="utf-8"))
    done = official.register_operator_domains(spec["entries"], spec.get("checked_on") or "")
    print(f"記録済みドメインに入れた：{len(done)}社（確認日 {spec['checked_on']}・運営者の確認）")
    before = ai.used()
    services = common.load_services()
    incidents = load_json(common.STATE / "incidents.json", {})
    from pipeline.run import polite, process_new
    from pipeline import verify
    p, t = polite(), common.now()
    store = load_json(official.spath(official.PENDING), {})
    for iid in [x.strip() for x in args.reject.split(",") if x.strip()]:
        inc = incidents.get(iid)
        if not inc:
            print(f"取り消し：{iid} はない")
            continue
        if inc.get("verified_by") not in (verify.METHOD_DIRECT, verify.METHOD_SEARCH) or inc.get("status") in ("sent", "corrected"):
            print(f"取り消し：{iid} は自動の確認で作った未送信の事案ではないので消さない（{inc.get('verified_by')}・{inc.get('status')}）")
            continue
        del incidents[iid]
        for c in store.values():
            if c.get("incident") == iid:
                c.update(status="pending", incident=None, next_check=t.isoformat(), reason="not_found")
        print(f"取り消し：{iid}（{inc['url']}）を消して「確認中」に戻した")
    save_json(official.spath(official.PENDING), store)
    save_json(common.STATE / "incidents.json", incidents)
    summary = []
    for e in spec["entries"]:
        print(f"\n=== {e['company']}（{'・'.join(e['domains'])}）")
        key, case = find_case(store, e)
        if case is None:
            case = official.add_pending(e["company"], aliases=e.get("aliases"), reason="no_domain", t=t)
            store = load_json(official.spath(official.PENDING), {})
            key, case = case["id"], store[case["id"]]
            print("  - 確認中の事案はなかったので、確認中として足した")
        elif case.get("status") == "confirmed" or case.get("incident") in incidents:
            # すでに公式で確かめられて事案になっている：確かめ直さない（事案のほうは巡回が追跡する）
            case["status"] = "confirmed"
            save_json(official.spath(official.PENDING), store)
            inc = incidents.get(case.get("incident") or "")
            print(f"  → すでに公式で確かめられている（{case.get('method') or ''}・{(case.get('confirmed_at') or '')[:16]}）")
            if inc:
                print(f"  → 事案 {inc['id']}：{describe(inc)}・{inc.get('url')}")
            summary.append(f"○ {e['company']}：確認済み {inc['url'] if inc else ''}（{describe(inc) if inc else ''}）")
            continue
        elif case.get("status") != "pending":
            print(f"  - 確認中の事案の状態：{case.get('status')}。もう一度確かめる")
            case["status"] = "pending"
        r, iid = official.check_case(p, key, case, services, incidents, t)
        save_json(official.spath(official.PENDING), store)
        for s in r.get("steps") or []:
            print(f"  - {s}")
        if not r["ok"]:
            label = official.REASONS.get(r.get("reason"), r.get("reason"))
            print(f"  → 公式で確かめられない：{label}（次の再確認 {case.get('next_check', '')[:16]}）")
            summary.append(f"× {e['company']}：{label}")
            continue
        print(f"  → 公式で確かめられた（{r['method']}）：{r['url']}")
        inc = incidents.get(iid) if iid else next((i for i in incidents.values() if i.get("url") == r["url"]), None)
        if inc is None:
            summary.append(f"○ {e['company']}：{r['url']}")
            continue
        if inc.get("status") == "pending" and inc["service_id"] in services:
            try:
                process_new(inc, services, incidents=incidents)
            except Exception as ex:
                inc["errors"] = inc.get("errors", 0) + 1
                print(f"  ! 読み取りで失敗（次の巡回で再試行）：{str(ex)[:160]}")
        print(f"  → 事案 {inc['id']}：{describe(inc)}")
        summary.append(f"○ {e['company']}：{r['url']}（{describe(inc)}）")
    save_json(common.STATE / "incidents.json", incidents)
    after = ai.used()
    print("\n=== まとめ ===")
    print("\n".join(summary))
    print(f"この実行の AI の費用：約 {after['usd'] - before['usd']:.3f} ドル・検索 {after['searches'] - before['searches']}回")
    return 0


if __name__ == "__main__":
    sys.exit(main())
