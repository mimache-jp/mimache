"""運営者の誤りの訂正（Actions の correct から実行。手順は docs/RUNBOOK.md）。

その事案（incidents の id）のサービスを登録している人だけに、pipeline/templates.py の決まった文面（own_correction）を送る。
--execute を付けないときは、文面と送る相手の人数を表示するだけ。付けたときも、DRY_RUN が "0" でなければ Worker は送らない。
"""
from __future__ import annotations

import argparse
import sys
import urllib.error

from pipeline import templates
from pipeline.common import env, http_post_json, worker_url


def apology(a, post, hdr) -> int:
    """おわびと訂正：誤った続報・訂正（--incident）を受け取った人だけに1回、最新の公式発表（--ref）の金額と URL を知らせる。
    ログ（公開）には人数を出さない。夜中（0〜7時）に実行したときは、Worker が7時以降に送る。"""
    body = {"incident_id": a.incident.strip(), "ref_incident_id": a.ref.strip(), "execute": False}
    try:
        info = post(worker_url() + "/api/correct", body, headers=hdr)
    except urllib.error.HTTPError as e:
        print(f"事案が見つかりません（{e.code}）")
        return 1
    ref = info.get("ref") or {}
    day = str(ref.get("announced_at") or ref.get("published") or "")[:10]
    if not isinstance(ref.get("amount_yen"), int) or len(day) != 10 or not str(ref.get("official_url", "")).startswith("https://"):
        print("最新の公式発表の金額・発表日・URL がそろっていないため送りません")
        return 1
    text = templates.apology_correction(info["service_name"], day, a.report_no, ref["amount_yen"], ref.get("amount_text") or "", ref["official_url"])
    banned = templates.lint(text)
    print(text)
    print("----")
    print("送る相手：前のお知らせを受け取った人だけ（人数はログに出しません）")
    if banned:
        print(f"禁止語があるため送りません：{banned}")
        return 1
    if not a.execute:
        print("確認だけです（送るときは execute をオンにしてもう一度実行）")
        return 0
    res = post(worker_url() + "/api/correct", {**body, "execute": True, "text": text, "once_key": f"apology:{a.incident.strip()}"}, headers=hdr)
    if res.get("skipped") == "already_sent":
        print("すでに送ってあるため送りません")
    elif res.get("dry_run"):
        print("DRY_RUN のため送っていません")
    elif res.get("scheduled"):
        print("夜中のため、7時以降に送ります")
    else:
        print("送りました")
    return 0


def main(argv=None, post=http_post_json) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--incident", required=True)
    ap.add_argument("--what", choices=list(templates.OWN_CORRECTION_WHAT))
    ap.add_argument("--ref", help="おわびと訂正：最新の公式発表の事案 id（D1）")
    ap.add_argument("--report-no", type=int, help="おわびと訂正：最新の公式発表の第何報か")
    ap.add_argument("--execute", action="store_true")
    a = ap.parse_args(argv)
    if not a.ref and not a.what:
        ap.error("--what か --ref が要ります")
    token = env("DELIVER_TOKEN")
    if not token:
        print("DELIVER_TOKEN がありません")
        return 1
    hdr = {"Authorization": f"Bearer {token}"}
    if a.ref:
        return apology(a, post, hdr)
    try:
        info = post(worker_url() + "/api/correct", {"incident_id": a.incident.strip(), "execute": False}, headers=hdr)
    except urllib.error.HTTPError as e:
        print(f"事案が見つかりません（{e.code}）。送ったお知らせの「公式発表：」の URL をそのまま入れてください")
        return 1
    text = templates.own_correction(info["service_name"], a.what, info["official_url"])
    banned = templates.lint(text)
    print(text)
    print("----")
    print(f"送る相手：{info['service_name']} など（{', '.join(info['service_ids'])}）を登録している {info['users']}人")
    if banned:
        print(f"禁止語があるため送りません：{banned}")
        return 1
    if not a.execute:
        print("確認だけです（送るときは execute をオンにしてもう一度実行）")
        return 0
    res = post(worker_url() + "/api/correct", {"incident_id": a.incident.strip(), "execute": True, "text": text}, headers=hdr)
    if res.get("dry_run"):
        print(f"DRY_RUN のため送っていません（{res.get('users')}人分を記録だけ）")
    else:
        print(f"送りました：{res.get('sent')}人")
    return 0


if __name__ == "__main__":
    sys.exit(main())
