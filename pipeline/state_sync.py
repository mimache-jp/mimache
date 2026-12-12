"""巡回の状態を Worker（D1）と受け渡しする。公開リポジトリには状態も集計の数字もコミットしない。

  python -m pipeline.state_sync pull               … 前回の state/ を取ってくる（初回は何もない）
  python -m pipeline.state_sync push --since EPOCH  … state/ と、この回に書いた速報アーカイブのページを預ける
  python -m pipeline.state_sync heartbeat --task run … 巡回が成功したことを Worker に知らせる（6時間なければ運営者に通知）
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from datetime import timedelta

from .common import DOCS, STATE, UA, env, http_post_json, now, worker_url

NAMES = ("incidents.json", "log.jsonl", "seen.json", "leads.json", "metrics.json", "services_auto.json", "stops.json", "unverified.json", "pending_official.json", "official_domains.json", "learned_urls.json")   # pending_official：公式発表を確認中の事案、official_domains：確かめた公式ドメイン、learned_urls：取り込んだ公式発表の URL の形。seen.json：既読の記事と、各巡回先を最後に読んだ時刻  leads：手がかり（見出し・URL・日時だけ）、metrics：月ごとの件数と AI の使用量、services_auto：自動で追加した会社
LOG_KEEP_DAYS = 40   # 月報が31日分を読むので、少し多めに残す


def _req(method: str, path: str, data: bytes | None = None) -> tuple[int, bytes]:
    token = env("DELIVER_TOKEN")
    if not token:
        raise RuntimeError("DELIVER_TOKEN がありません")
    req = urllib.request.Request(worker_url() + path, data=data, method=method,
                                 headers={"Authorization": f"Bearer {token}", "User-Agent": UA,
                                          "Content-Type": "text/plain; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def trim_log(text: str, keep_days: int = LOG_KEEP_DAYS) -> str:
    since = (now() - timedelta(days=keep_days)).isoformat()
    keep = []
    for line in text.splitlines():
        try:
            if json.loads(line).get("at", "") >= since:
                keep.append(line)
        except ValueError:
            continue
    return "\n".join(keep) + ("\n" if keep else "")


def pull() -> int:
    STATE.mkdir(exist_ok=True)
    for name in NAMES:
        status, body = _req("GET", f"/api/state/{name}")
        if status == 200 and body:
            (STATE / name).write_bytes(body)
            print(f"pull {name}: {len(body)} bytes")
        elif status == 404:
            print(f"pull {name}: まだありません（初回）")
        else:
            raise RuntimeError(f"pull {name}: HTTP {status}")
    return 0


def changed_pages(since: float) -> list:
    folder = DOCS / "incidents"
    if not folder.exists():
        return []
    return sorted(p for p in folder.glob("*.html") if p.stat().st_mtime >= since)


def push(since: float) -> int:
    for name in NAMES:
        path = STATE / name
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        if name == "log.jsonl":
            text = trim_log(text)
        status, body = _req("PUT", f"/api/state/{name}", text.encode("utf-8"))
        if status != 200:
            raise RuntimeError(f"push {name}: HTTP {status} {body[:200]!r}")
        print(f"push {name}: {len(text)} chars")
    pages = changed_pages(since)
    for p in pages:
        http_post_json(worker_url() + "/api/archive", {"path": p.name, "html": p.read_text(encoding="utf-8")},
                       headers={"Authorization": f"Bearer {env('DELIVER_TOKEN')}"})
    print(f"push archive pages: {len(pages)}")
    return 0


def heartbeat(task: str) -> int:
    http_post_json(worker_url() + "/api/heartbeat", {"task": task}, headers={"Authorization": f"Bearer {env('DELIVER_TOKEN')}"})
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["pull", "push", "heartbeat"])
    ap.add_argument("--since", type=float, default=0.0)
    ap.add_argument("--task", default="run")
    a = ap.parse_args(argv)
    if a.cmd == "pull":
        return pull()
    if a.cmd == "push":
        return push(a.since)
    return heartbeat(a.task)


if __name__ == "__main__":
    sys.exit(main())
