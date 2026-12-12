"""「止まっています」の状態（next-batch.md 追加 D の5）。

pipeline が知る止まり方（AI の費用の上限・API の残高不足や上限超過・一時的なエラーの継続）を state/stops.json に持ち、
巡回の終わりに Worker（/api/stops）へ渡す。運営者への通知の繰り返し（30分ごと・夜間は7時にまとめて）と、
復旧の知らせ、巡回そのものが止まったときの見張りは Worker が行う。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from . import common
from .common import env, http_post_json, load_json, log_event, now, save_json, worker_url

LABELS = {
    "budget": "AI の費用が config/costs.json の月の上限に達しました",
    "api_credit": "Anthropic の API が残高不足・上限超過のエラーを返しています",
    "transient": "AI の呼び出しが一時的なエラー（障害・タイムアウトなど）で失敗し続けています",
}
FIXES = {
    "budget": "config/costs.json の ai.monthly_usd を上げる（Anthropic Console の上限も確認）",
    "api_credit": "Anthropic Console でクレジットの残高と月の上限を確認し、上げる",
    "transient": "status.anthropic.com と GitHub の Actions（pipeline）の実行結果を確認する",
}


def _path():
    return common.STATE / "stops.json"


def _load() -> dict:
    return load_json(_path(), {"active": {}})


def set_stop(key: str, detail: str = "", t: datetime | None = None) -> None:
    s = _load()
    if key not in s["active"]:
        s["active"][key] = {"since": (t or now()).isoformat(), "detail": detail[:200]}
        log_event("stop_on", key=key)
        save_json(_path(), s)


def clear(key: str) -> None:
    s = _load()
    if s["active"].pop(key, None) is not None:
        log_event("stop_off", key=key)
        save_json(_path(), s)


def transient_minutes() -> int:
    cfg = load_json(common.ROOT / "config" / "costs.json", {}).get("stop_alert", {})
    return int(cfg.get("transient_minutes", 30))


def active(t: datetime | None = None) -> list[dict]:
    """Worker に渡す「止まっています」の一覧。一時的なエラーは続いた時間が短いうちは入れない。"""
    t = t or now()
    out = []
    for key, v in _load()["active"].items():
        since = datetime.fromisoformat(v["since"])
        if key == "transient" and t - since < timedelta(minutes=transient_minutes()):
            continue
        out.append({"key": key, "since": v["since"], "label": LABELS.get(key, key), "fix": FIXES.get(key, ""),
                    "detail": v.get("detail", "")})
    return out


def report(t: datetime | None = None, poster=None) -> list[dict]:
    """いまの状態を Worker に渡す（なければ「直った」として渡す）。試運転中も渡す（運営者への通知だけは届ける）。"""
    items = active(t)
    url, token = worker_url(), env("DELIVER_TOKEN")
    if url and token:
        poster = poster or http_post_json
        try:
            poster(url + "/api/stops", {"active": items}, headers={"Authorization": f"Bearer {token}"})
        except Exception as e:
            log_event("stops_report_error", error=str(e)[:200])
    return items
