"""data/claude_checks/ に push された Claude（チャット側）の確認結果を取り込む（Actions の claude-check から）。

--changed：この push で変わったファイルの一覧（1行に1つ）。data/claude_checks/ 以外が入っていたら、取り込まずに運営者に知らせる。
すべてのチェックが合えば運営者を通さずに送り、合わなければ送らずに運営者にボタンつきのカードを出す（pipeline/claude_check.py）。
利用者への配信は DRY_RUN が "0" でない限りしない（運営者への知らせは届く）。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline import claude_check, common, outbound, review  # noqa: E402
from pipeline.common import load_json, now, save_json  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--changed", required=True, help="変わったファイルの一覧（1行に1つ）")
    a = ap.parse_args()
    changed = [x.strip() for x in Path(a.changed).read_text(encoding="utf-8").splitlines() if x.strip()]
    other = claude_check.outside(changed)
    if other:
        outbound.notify_operator("【みまチェ】data/claude_checks/ 以外の変更が同じ push に入っているため、Claude の確認を取り込みませんでした"
                                 f"（{'・'.join(other[:5])}{' ほか' if len(other) > 5 else ''}）。確認の JSON だけを別に push してください。")
        print("× data/claude_checks/ 以外の変更が入っている：" + "・".join(other))
        return 0
    files = [ROOT / p for p in changed if p.endswith(".json") and (ROOT / p).exists()]
    if not files:
        print("取り込む JSON がない")
        return 0
    services = common.load_services()
    incidents = load_json(common.STATE / "incidents.json", {})
    rows = review._worker("GET", "/api/reviews").get("reviews") or []
    from pipeline.run import polite
    p, t = polite(), now()
    for f in files:
        rel = f.relative_to(ROOT).as_posix()
        try:
            checks = claude_check.load_checks(f)
        except Exception as e:
            outbound.notify_operator(f"【みまチェ】Claude の確認（{rel}）を読めませんでした（JSON の形が違う）。")
            print(f"× {rel}：読めない（{str(e)[:80]}）")
            continue
        for c in checks:
            status, why = claude_check.apply(c, services, incidents, rows, t, polite=p, source=rel)
            print(f"{'○' if status == 'sent' else '×'} {rel} {c.get('id') if isinstance(c, dict) else ''}：{status} {'・'.join(why)}")
    save_json(common.STATE / "incidents.json", incidents)
    return 0


if __name__ == "__main__":
    sys.exit(main())
