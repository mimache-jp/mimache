"""巡回の状態のうち、指定した会社の事案と「確認中」の記録を出す（読むだけ。GitHub Actions の state-show で動かす）。
出すのは公式発表の事実（会社名・URL・題名・見舞金の有無と額・期限・言い方）だけで、利用者のデータは state に無い。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import common, official  # noqa: E402
from pipeline.common import load_json  # noqa: E402

FIELDS = ("compensation_status", "amount_yen", "amount_text", "application_required", "deadline", "leak_word",
          "leak_certainty", "affected_count", "money_pending", "has_compensation")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("match", help="会社名・サービス id の一部（カンマ区切り）")
    args = ap.parse_args()
    from pipeline.confirm import core_name
    keys = [k.strip() for k in args.match.split(",") if k.strip()]
    hit = lambda *texts: any(k in t or core_name(k) in core_name(t) for k in keys for t in texts if t)  # noqa: E731
    services = common.load_services()
    incidents = load_json(common.STATE / "incidents.json", {})
    for inc in sorted(incidents.values(), key=lambda i: i.get("noticed_at") or ""):
        rec = inc.get("record") or {}
        name = (services.get(inc["service_id"]) or {}).get("name", "")
        if not hit(inc["id"], inc["service_id"], rec.get("company") or "", name):
            continue
        print(f"\n== 事案 {inc['id']}（{name}）状態 {inc.get('status')}・確認 {inc.get('verified_by') or '直接'}・見つけた日 {(inc.get('noticed_at') or '')[:10]}")
        print(f"  URL：{inc['url']}")
        print(f"  題名：{inc.get('title') or ''}{'（第' + str(inc['report_no']) + '報）' if inc.get('report_no') else ''}")
        for u in inc.get("extra_urls") or []:
            print(f"  関連：{u}")
        print("  " + "・".join(f"{f}={rec.get(f)}" for f in FIELDS if f in rec))
        if inc.get("sent_kinds"):
            print(f"  送った種類：{inc['sent_kinds']}")
        if inc.get("service_ids"):
            print(f"  サービス：{inc['service_ids']}")
    for c in load_json(official.spath(official.PENDING), {}).values():
        if hit(c.get("company") or "", *(c.get("aliases") or [])):
            print(f"\n== 確認中の記録 {c.get('company')}：{c.get('status')}・理由 {c.get('reason')}・確認 {c.get('checks')}回・事案 {c.get('incident')}")
    for lid, l in (load_json(common.STATE / "leads.json", {}).get("leads") or {}).items():
        if hit(l.get("company") or "", l.get("title") or ""):
            print(f"\n== 手がかり {lid}：{l.get('title')}・会社 {l.get('company')}・状態 {l.get('status')}・理由 {l.get('reason') or ''}")
            for u in (l.get("urls") or [])[:3]:
                print(f"  {u}")
    for sid, s in load_json(common.STATE / "services_auto.json", {}).items():
        if hit(sid, s.get("name") or ""):
            print(f"\n== 自動で足した会社 {sid}：{s.get('name')}（{'・'.join(s.get('domains') or [])}）根拠 {s.get('evidence_url')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
