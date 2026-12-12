"""週1回のカバー率の確認（next-batch.md 追加 A の9）。

外部のまとめ（discover が読む Security NEXT などの手がかり）に出た、会社の漏えいの件のうち、
公式ページで確認できて事案になった割合を「カバー率」として metrics.json に残す。
確認できずに捨てた件は「取りこぼし候補」として、もう一度だけ自動確認（confirm）に回す。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from . import common
from .confirm import CHECK_AT_HOURS
from .common import load_json, log_event, now, save_json

COUNTED = {"confirmed", "discarded", "checking", "new"}


def week_key(t: datetime) -> str:
    y, w, _ = t.isocalendar()
    return f"{y}-W{w:02d}"


def weekly(t: datetime | None = None) -> dict | None:
    t = t or now()
    mpath = common.STATE / "metrics.json"
    m = load_json(mpath, {})
    key = week_key(t)
    if (m.get("coverage") or {}).get(key):
        return None
    lpath = common.STATE / "leads.json"
    state = load_json(lpath, {})
    leads = state.get("leads", {})
    since = (t - timedelta(days=7)).isoformat()
    week = [l for l in leads.values() if l.get("first_seen", "") >= since and l.get("status") in COUNTED and l.get("company")]
    confirmed = sum(1 for l in week if l.get("status") == "confirmed")
    missed = [l for l in week if l.get("status") == "discarded" and not l.get("retried")]
    for l in missed:
        l.update(status="checking", checks=len(CHECK_AT_HOURS) - 1, next_check=t.isoformat(), retried=True)   # 検索も使う最後の確認をもう1回
        l.pop("searched", None)
    save_json(lpath, state)
    m = load_json(mpath, {})     # 上の保存で metrics は変わらないが、読み直して上書きを避ける
    row = {"leads": len(week), "confirmed": confirmed, "rate": round(confirmed * 100 / len(week)) if week else None,
           "missed": len(missed), "at": t.isoformat()}
    cov = m.setdefault("coverage", {})
    cov[key] = row
    for k in sorted(cov)[:-26]:
        del cov[k]
    save_json(mpath, m)
    log_event("coverage", **row)
    return row
