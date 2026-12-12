"""集計の書き出し（Actions の export-kpi から実行）。個人が分からない形の CSV にする。

入力は `wrangler d1 execute --json` の出力（kpi_monthly・cohorts・kpi_daily）。
出力は exports/ に置き、Actions の実行結果の添付ファイル（7日で消える）にする。リポジトリにはコミットしない。
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

# 書き出してよい列だけ（user_id などは書き出さない）
COLUMNS = {
    "kpi_monthly": ["month", "friends", "friends_new", "friends_net", "blocks", "block_rate", "paid", "paid_new", "paid_canceled",
                    "churn_rate", "conv_rate", "mrr", "revenue", "refunds", "costs", "profit", "deferred", "messages",
                    "line_plan", "acquisitions", "survey_rates"],
    "cohorts": ["cohort", "month", "months_since", "size", "active", "paid"],
    "finance": ["day", "revenue", "refunds", "mrr", "deferred", "paid", "paid_monthly", "paid_annual"],
}
LINE_USER_ID = re.compile(r"U[0-9a-f]{32}")
SMALL = 3  # これより少ない人数の区分は「<3」にまとめる


class PersonalDataError(Exception):
    pass


def rows_from_wrangler(text: str) -> list[dict]:
    data = json.loads(text)
    if isinstance(data, list):
        out = []
        for part in data:
            out += part.get("results", []) if isinstance(part, dict) else []
        return out
    return data.get("results", [])


def mask_small(value):
    """{"X": 1, "検索": 12} のような人数の内訳で、少人数の区分をまとめる。"""
    if not isinstance(value, str) or not value.startswith("{"):
        return value
    try:
        d = json.loads(value)
    except ValueError:
        return value
    if not all(isinstance(v, int) for v in d.values()):
        return value
    out, small = {}, 0
    for k, v in d.items():
        if v < SMALL:
            small += v
        else:
            out[k] = v
    if small:
        out["その他（少人数）"] = f"<{SMALL}" if small < SMALL else small
    return json.dumps(out, ensure_ascii=False)


def to_csv(kind: str, rows: list[dict], path: Path) -> int:
    cols = COLUMNS[kind]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            vals = [mask_small(r.get(c)) if c == "acquisitions" else r.get(c) for c in cols]
            if any(LINE_USER_ID.search(str(v)) for v in vals if v is not None):
                raise PersonalDataError(f"{kind} に利用者IDのような値があります。書き出しを止めました")
            w.writerow(["" if v is None else v for v in vals])
    return len(rows)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--monthly", required=True)
    ap.add_argument("--cohorts", required=True)
    ap.add_argument("--daily", required=True)
    ap.add_argument("--out", default="exports")
    a = ap.parse_args(argv)
    out = Path(a.out)
    n1 = to_csv("kpi_monthly", rows_from_wrangler(Path(a.monthly).read_text(encoding="utf-8")), out / "kpi_monthly.csv")
    n2 = to_csv("cohorts", rows_from_wrangler(Path(a.cohorts).read_text(encoding="utf-8")), out / "cohorts.csv")
    n3 = to_csv("finance", rows_from_wrangler(Path(a.daily).read_text(encoding="utf-8")), out / "finance_daily.csv")
    print(f"kpi_monthly {n1} 行、cohorts {n2} 行、finance_daily {n3} 行を書き出しました（利用者IDは含みません）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
