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


def main(argv=None, post=http_post_json) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--incident", required=True)
    ap.add_argument("--what", choices=list(templates.OWN_CORRECTION_WHAT), required=True)
    ap.add_argument("--execute", action="store_true")
    a = ap.parse_args(argv)
    token = env("DELIVER_TOKEN")
    if not token:
        print("DELIVER_TOKEN がありません")
        return 1
    hdr = {"Authorization": f"Bearer {token}"}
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
