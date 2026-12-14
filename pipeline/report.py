"""月報（毎月1日）。運営者のLINEに1通だけ届く。運営者がやることはこれを読むだけ。"""
from __future__ import annotations

import json
import sys
import urllib.request
from collections import Counter
from datetime import timedelta

from .common import STATE, UA, env, now, worker_url
from .official import unconfirmed_list
from .outbound import notify_operator


def main() -> int:
    since = (now() - timedelta(days=31)).isoformat()
    counts, unmatched, missing = Counter(), Counter(), Counter()
    path = STATE / "log.jsonl"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            e = json.loads(line)
            if e["at"] < since:
                continue
            k = e["kind"]
            counts[k if k != "decision" else "decision:" + e.get("action", "")] += 1
            if k == "news_unmatched":
                unmatched[e["title"][:40]] += 1
            if k == "news_without_official":
                missing[e["service_id"]] += 1
    stats = {}
    if env("DELIVER_TOKEN"):
        req = urllib.request.Request(worker_url() + "/api/stats",
                                     headers={"Authorization": f"Bearer {env('DELIVER_TOKEN')}", "User-Agent": UA})
        with urllib.request.urlopen(req, timeout=30) as r:
            stats = json.loads(r.read().decode())
    lines = [
        f"【みまチェ 月報】{now():%Y年%m月}",
        f"友だち：{stats.get('friends', '-')}人（今月 +{stats.get('new_friends', '-')}、ブロック {stats.get('blocked_month', '-')}）",
        f"有料会員：{stats.get('paid', '-')}人（月払い {stats.get('monthly', '-')} / 年払い {stats.get('annual', '-')}）",
        f"配信：{counts['delivered']}件　保留→再判定：{counts['decision:retry']}件　詳細確認中で送付：{counts['decision:safe_notice']}件",
        f"訂正・続報：{counts['watch_changed']}件　配信しなかったもの：{counts['decision:drop']}件　処理の失敗：{counts['error']}件",
        f"紹介報酬の確定：{stats.get('rewards_count', '-')}件（{stats.get('rewards_yen', '-')}円）",
    ]
    rows = unconfirmed_list()
    if rows:
        # 自動で公式確認できていない事案（承認は要らない。決まった時刻に自動で確かめ直す）。報道のリンクはダッシュボードで
        lines.append(f"自動で公式確認できていない事案：{len(rows)}件（利用者には送っていません）")
        lines += [f"・{r['company']}：{r['reason']}（{r['days']}日）" for r in rows[:8]]
    if missing:
        lines.append("報道はあったが公式の巡回先で見つからなかったサービス：" + "、".join(missing))
    if unmatched:
        lines.append("登録サービス外の漏えい報道（追加候補）：" + " / ".join(list(unmatched)[:5]))
    text = "\n".join(lines)
    print(text)
    notify_operator(text, quiet=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
