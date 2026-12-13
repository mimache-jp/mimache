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
                print(f"× {iid}：条件に当たらない（金額が読めている・見舞金なし・読み直しの予定が残っている）")
                continue
            prop = review.proposal_for_incident(p, inc, services, incidents, test=test)
            if not prop:
                print(f"× {iid}：登録できる会社ではない")
                continue
            res = review.put(prop)
            if not test:
                inc.update(review=prop["id"], review_at=t.isoformat())
            v = prop["proposal"]
            print(f"○ {iid}（{'試し' if test else '本物'}）→ {prop['id']}：{res}")
            print(f"   会社 {prop['company']}・金額 {v['amount_yen']}・書き方 {v['amount_text']}・対象 {v['who'][:40]}・手続き {v['procedure']}")
            print(f"   公式URL（{v['url_kind']}）{prop['official_url']}・報道 {[x['outlet'] + ' ' + x['url'] for x in v['press']]}")
    save_json(common.STATE / "incidents.json", incidents)
    return 0


if __name__ == "__main__":
    sys.exit(main())
