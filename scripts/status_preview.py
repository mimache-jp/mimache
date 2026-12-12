"""「受付中」（あなたの状況）で、指定したサービスを登録した人に出る文面を、本番の Worker から取ってきて表示する。
利用者のデータは使わない（/api/status-preview。DELIVER_TOKEN が要る）。import-incidents の確かめに使う。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline.common import env, http_post_json, worker_url  # noqa: E402


def main() -> int:
    ids = [s for s in (sys.argv[1] if len(sys.argv) > 1 else "").split(",") if s]
    if not ids:
        return 0
    res = http_post_json(worker_url() + "/api/status-preview", {"service_ids": ids},
                         headers={"Authorization": f"Bearer {env('DELIVER_TOKEN')}"})
    print("== あなたの状況 ==\n" + res.get("status", ""))
    for r in res.get("rows", []):
        print(f"\n== {r['service_id']} ==\n{r['free_text']}")
    print("\n" + json.dumps(res.get("items", []), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
