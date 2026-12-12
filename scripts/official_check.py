"""自動の公式確認の診断（GitHub Actions の official-check で動かす。本番の状態は読むだけで書き戻さない）。

指定した会社ごとに：
1. これまでの記録（手がかり・取り込みで確かめられなかった理由・事案）から、どの段階で止まったかを出す
2. 運営者の確認での取り込み（learned_urls・official_domains の運営者の分）を使わずに、自動の仕組みだけで
   公式発表を確かめられるかを試す（ドメインの決定 → お知らせ一覧 → 本文 → 読めなければ検索結果の引用）
3. 確かめられたら、ほかの事案と同じ読み取りとお金の確かめ（run.read_and_judge）にかけ、見舞金・金額・手続き・漏えいの言い方を出す
利用者には何も送らない。検索・AI の費用はかかる（最後に表示）。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import ai, common, official, verify  # noqa: E402

CASES = {
    "times": {"company": "パーク24", "aliases": ["タイムズカー", "タイムズ"], "expect": "見舞金あり・3,000円・手続きが必要"},
    "skyticket": {"company": "株式会社アドベンチャー", "aliases": ["skyticket", "スカイチケット"], "expect": "見舞金なし・流出"},
    "nitori": {"company": "株式会社ニトリホールディングス", "aliases": ["ニトリ"], "expect": "見舞金なし・流出した可能性"},
    "monex": {"company": "マネックス証券株式会社", "aliases": ["マネックス証券"], "expect": "見舞金あり（5,000円相当）"},
    "capcom": {"company": "株式会社カプコン", "aliases": ["カプコン", "CAPCOM ID"], "expect": "見舞金なし"},
    "sagawa": {"company": "佐川急便株式会社", "aliases": ["佐川急便"], "expect": "見舞金なし"},
    "ryohin": {"company": "株式会社良品計画", "aliases": ["無印良品", "MUJIアプリ"], "expect": "見舞金なし"},
    "andst": {"company": "株式会社アンドエスティHD", "aliases": ["アンドエスティ", "and ST"], "expect": "公式発表の有無が分からない"},
}


def history(case: dict, state: Path) -> list[str]:
    """これまでの記録から、止まった段階を拾う。"""
    from pipeline.confirm import core_name
    names = {core_name(n) for n in [case["company"], *case["aliases"]] if core_name(n)}
    out = []
    leads = json.loads((state / "leads.json").read_text(encoding="utf-8")).get("leads", {}) if (state / "leads.json").exists() else {}
    for lead in leads.values():
        text = core_name(lead.get("company") or "") + core_name(lead.get("title") or "")
        if any(n in text for n in names):
            out.append(f"手がかり：{lead.get('first_seen', '')[:10]} {lead.get('status')}（確認{lead.get('checks', 0)}回"
                       f"{'・検索済み' if lead.get('searched') else ''}{'・' + lead['found_by'] if lead.get('found_by') else ''}）{(lead.get('title') or '')[:50]}")
    unv = json.loads((state / "unverified.json").read_text(encoding="utf-8")) if (state / "unverified.json").exists() else {}
    for u in unv.values():
        if any(n in core_name(u.get("company") or "") or any(n in core_name(a) for a in u.get("aliases") or []) for n in names):
            out.append(f"取り込み：確かめられない（{u.get('reason')}）{u.get('url') or ''}")
    incs = json.loads((state / "incidents.json").read_text(encoding="utf-8")) if (state / "incidents.json").exists() else {}
    for inc in incs.values():
        rec = inc.get("record") or {}
        if any(n in core_name(rec.get("company") or "") for n in names):
            out.append(f"事案：{inc['id']} {inc.get('status')}（確認：{inc.get('verified_by') or '直接'}）")
    return out or ["これまでの記録：なし（手がかりとしても見つかっていない）"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default=",".join(CASES))
    ap.add_argument("--no-read", action="store_true", help="読み取り（sonnet・haiku）をしない")
    args = ap.parse_args()
    prod_state = common.STATE
    tmp = Path(tempfile.mkdtemp())
    # 本番の状態の写しで動かす（書き戻さない）。運営者の取り込みで覚えた URL の形・ドメインは使わない
    if prod_state.exists():
        shutil.copytree(prod_state, tmp / "state")
    for name in ("learned_urls.json", "official_domains.json", "pending_official.json"):
        (tmp / "state" / name).unlink(missing_ok=True)
    services = common.load_services()
    services = {k: v for k, v in services.items() if v.get("added_by") != "import"}   # 取り込みで足した会社は使わない
    summary = []
    from pipeline.run import polite, read_and_judge
    with mock.patch.object(common, "STATE", tmp / "state"):
        before = ai.used()
        print(f"今月の検索：{before['searches']}回（上限 {ai.limits()['searches']}回・残り {ai.searches_left()}回）・今月の AI 費用：約 {before['usd']:.2f} ドル（上限 {ai.limits()['month_usd']} ドル）")
        incidents = {}          # 取り込み済みの事案（運営者・検索の分）から答えを借りない
        for key in [k for k in args.cases.split(",") if k in CASES]:
            case = dict(CASES[key])
            print(f"\n=== {key}：{case['company']}（取り込みの内容：{case['expect']}）")
            for line in history(case, prod_state):
                print("  " + line)
            r = official.auto_confirm(polite(), {"company": case["company"], "aliases": case["aliases"], "title": ""}, services, incidents)
            for s in r["steps"]:
                print("  - " + s)
            if not r["ok"]:
                why = official.REASONS.get(r["reason"], r["reason"])
                print(f"  → 自動では確かめられない：{why}")
                summary.append((key, "×", why, ""))
                continue
            print(f"  → 確かめられた（{r['method']}）：{r['url']}")
            got = ""
            if not args.no_read:
                sid = r.get("service_id") or "check"
                try:
                    d = read_and_judge({"url": r["url"], "service_id": sid, "published": None}, r["text"], r["domains"])
                    rec = d.get("record") or {}
                    got = (f"見舞金：{rec.get('compensation_status')}・金額：{rec.get('amount_yen')}・手続き：{rec.get('application_required')}"
                           f"・言い方：{rec.get('leak_word')}／{rec.get('leak_certainty')}・お金の確かめ：{'合格' if d.get('money_ok') else '確認中 ' + str(d.get('mismatch'))}")
                except Exception as e:
                    got = f"読み取りできない：{str(e)[:120]}"
                print("  → " + got)
            summary.append((key, "○", r["method"], got))
        after = ai.used()
    print("\n=== まとめ ===")
    for key, ok, how, got in summary:
        print(f"{ok} {key}：{how}{('｜' + got) if got else ''}")
    print(f"この確認でかかった AI の費用：約 {after['usd'] - before['usd']:.3f} ドル・検索 {after['searches'] - before['searches']}回（本番の数には足さない）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
