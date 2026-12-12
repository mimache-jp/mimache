"""判定の見直し（GitHub Actions の review-leads で動かす。状態は読むだけで書き戻さない）。

過去30日の手がかり（state/leads.json：見出し・URL・日時と仕分けの結果だけ。利用者の情報は含まない）を、
「漏えいではない（not_leak）」「確認済み（confirmed）」などの結果ごとに並べ、見出しの絞り込み（discover.is_lead_title）の
調整前（OLD_*）と調整後（いまのコード）で、誤って拾った件数（not_leak なのに通る）と取りこぼした件数
（確認済み・優先度低の漏えいなのに落ちる）を数える。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import discover  # noqa: E402

# 調整前の絞り込み（2026-12-13 時点の discover.py）
OLD_LEAK = ["漏えい", "漏洩", "流出", "不正アクセス", "不正ログイン", "ランサム", "サイバー攻撃", "個人情報", "情報漏れ"]
OLD_HARD = ["漏えい", "漏洩", "流出", "不正アクセス", "不正ログイン", "ランサム", "情報漏れ", "閲覧可能"]
OLD_EXCLUDE = ["セミナー", "ウェビナー", "キャンペーン", "採用", "求人", "発売", "新製品", "新サービス", "提供開始",
               "調査結果", "ランキング", "特集", "解説", "寄稿", "インタビュー", "イベント", "まとめ", "月例パッチ",
               "資金調達", "受賞", "レポートを公開", "白書"]
OLD_VULN = ["脆弱性", "アップデート", "パッチ", "修正版", "セキュリティ更新"]


def old_is_lead(title: str) -> bool:
    t = discover.nfkc(title)
    if not any(w in t for w in OLD_LEAK) or any(w in t for w in OLD_EXCLUDE):
        return False
    return not (any(w in t for w in OLD_VULN) and not any(w in t for w in OLD_HARD))


LEAK_OK = {"confirmed", "low_priority"}          # 漏えいの事案だった（取りこぼしてはいけない）
NOT_LEAK = {"not_leak"}                          # 漏えいではなかった（拾わなくてよい）


def counts(leads: list[dict], fn) -> dict:
    fp = [l for l in leads if l["status"] in NOT_LEAK and fn(l["title"])]
    fn_ = [l for l in leads if l["status"] in LEAK_OK and not fn(l["title"])]
    return {"誤って拾った": len(fp), "取りこぼした": len(fn_), "fp": fp, "fn": fn_}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default=str(ROOT / "state"))
    ap.add_argument("--days", type=int, default=30)
    a = ap.parse_args()
    data = json.loads((Path(a.state) / "leads.json").read_text(encoding="utf-8")) if (Path(a.state) / "leads.json").exists() else {}
    leads = data.get("leads", data)
    since = (datetime.now(timezone.utc) - timedelta(days=a.days)).isoformat()
    items = [l for l in leads.values() if isinstance(l, dict) and l.get("first_seen", "") >= since]
    print(f"== 過去{a.days}日の手がかり：{len(items)}件 ==")
    print("結果ごと：", dict(Counter(l.get("status") for l in items)))
    for st in ("confirmed", "low_priority", "checking", "discarded", "not_leak", "new"):
        rows = [l for l in items if l.get("status") == st]
        if rows:
            print(f"\n-- {st}（{len(rows)}件） --")
            for l in sorted(rows, key=lambda x: x.get("first_seen", "")):
                print(f"{l.get('first_seen', '')[:10]} | {l['title']} | {l.get('company') or ''} | {' '.join(l.get('sources') or [])}")
    words = Counter()
    for l in items:
        if l.get("status") in NOT_LEAK:
            for w in ("脆弱性", "注意喚起", "逮捕", "判決", "訴訟", "公表", "調査", "警察", "攻撃", "フィッシング", "詐欺", "なりすまし", "被害", "懸念", "対策", "サービス", "提供"):
                if w in l["title"]:
                    words[w] += 1
    print("\nnot_leak の見出しに多い語：", words.most_common())
    before, after = counts(items, old_is_lead), counts(items, discover.is_lead_title)
    print(f"\n== 調整前：誤って拾った {before['誤って拾った']}件・取りこぼした {before['取りこぼした']}件 ==")
    print(f"== 調整後：誤って拾った {after['誤って拾った']}件・取りこぼした {after['取りこぼした']}件 ==")
    for l in after["fn"]:
        print("調整後に落ちる漏えいの見出し：", l["title"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
