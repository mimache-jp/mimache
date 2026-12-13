"""運営者の確認待ちを、指定した事案で運営者の LINE に知らせる（Actions の review-send から）。

- --test：動作の確かめ用。ボタンを押しても利用者には決して送らない（条件に当たらない事案でも作れる）
- --real：条件（公式で見舞金ありだが金額を読めない）に当たる事案だけ、本物の確認待ちとして作る（巡回で作るものと同じ id）
運営者への知らせは DRY_RUN でも届く。利用者への配信は、運営者が決めたあとも DRY_RUN が "0" でない限りしない。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline import common, review  # noqa: E402
from pipeline.common import load_json, now, save_json  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", default="", help="試しで知らせる事案の id（カンマ区切り）")
    ap.add_argument("--real", default="", help="本物の確認待ちにする事案の id（カンマ区切り）")
    a = ap.parse_args()
    services = common.load_services()
    incidents = load_json(common.STATE / "incidents.json", {})
    from pipeline.run import polite
    p, t = polite(), now()
    for test, ids in ((True, a.test), (False, a.real)):
        for iid in [x.strip() for x in ids.split(",") if x.strip()]:
            inc = incidents.get(iid)
            if not inc:
                print(f"× {iid}：事案がない")
                continue
            if not test and not review.money_open(inc, t):
                print(f"× {iid}：条件に当たらない（金額が読めている・見舞金なし・最初の読み直し（1時間後）の前）")
                continue
            inc.pop("press_searched", None)                 # 運営者が動かしたとき：12時間の間隔は待たない（1日の回数の上限は守る）
            prop = review.proposal_for_incident(p, inc, services, incidents, test=test, t=t)
            if not prop:
                print(f"× {iid}：登録できる会社ではない")
                continue
            # 送り直し：同じ事案のまだ開いている確認待ちを、すべて取り消す（ボタンも使えなくなる）。そのあと新しい id で知らせる
            opened = [r["id"] for r in (review._worker("GET", "/api/reviews").get("reviews") or [])
                      if r.get("incident_id") == iid and r.get("status") == "open"]
            for old in opened:
                review._worker("POST", "/api/reviews/done", {"id": old, "status": "canceled"})
                print(f"   前の確認待ち {old} を取り消し")
            res = review.put(prop)
            if res.get("exists"):
                prop["id"] = review.review_id("test" if test else "amount", f"{iid}:{t.isoformat()}")
                res = review.put(prop)
            if not test:
                inc.update(review=prop["id"], review_at=t.isoformat())
            v = prop["proposal"]
            print(f"○ {iid}（{'試し' if test else '本物'}）→ {prop['id']}：{res}")
            print(f"   会社 {prop['company']}・金額 {v['amount_yen']}・書き方 {v['amount_text']}・対象 {v['who'][:40]}・手続き {v['procedure']}")
            print(f"   公式URL（{v['url_kind']}）{prop['official_url']}・報道 {[x['outlet'] + ' ' + x['url'] for x in v['press']]}")
            for x in inc.get("press") or []:
                print(f"   読んだ報道：{x['outlet']} {x['url']} 金額 {x['yen']} 書き方 {x.get('phrase')}")
            print(f"   記録した報道のURL {len(inc.get('press_urls') or [])}件・報道の検索 {inc.get('searches')}")
    save_json(common.STATE / "incidents.json", incidents)
    return 0


if __name__ == "__main__":
    sys.exit(main())
