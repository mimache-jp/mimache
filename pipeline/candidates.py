"""見張り候補（一覧にないサービスとして利用者が入力した名前。next-batch.md 追加 A の4）。

Worker（/api/candidates）から名前を受け取り、ウェブ検索1回（月の検索の上限の内側）で公式サイトを探す。
検索結果の URL のうち、トップページにその名前があるサイトだけを公式サイトとして自動で巡回先に加える。
見つからなければ「見つからない」として返し、繰り返し検索しない。1回の巡回で MAX_PER_RUN 件まで。
"""
from __future__ import annotations

import json
import urllib.parse

from . import ai, confirm
from .common import env, http_post_json, log_event, now, worker_url

MAX_PER_RUN = 2
SYSTEM = """あなたは、あるサービス・会社の公式サイトを探す係です。ウェブ検索を1回だけ使ってください。
返事は短く「見つかった」または「見つからない」だけで構いません。"""


def fetch_list(getter=None) -> list[dict]:
    url, token = worker_url(), env("DELIVER_TOKEN")
    if not url or not token:
        return []
    if getter is None:
        import urllib.request
        from .common import UA
        req = urllib.request.Request(url + "/api/candidates", headers={"Authorization": f"Bearer {token}", "User-Agent": UA})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read()).get("candidates", [])
    return getter(url + "/api/candidates").get("candidates", [])


def search_official(name: str, call=ai.call) -> list[str]:
    tools = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 2}]   # 基本の検索（20260318 では検索語が誤った形になることがあった）
    res = call(ai.SMALL, SYSTEM, f"名前：{name}\n検索の例：{name} 公式サイト", purpose="search", max_tokens=600, tools=tools, effort="medium")
    urls = []
    for block in res.get("content", []):
        if block.get("type") == "web_search_tool_result" and isinstance(block.get("content"), list):
            urls += [r["url"] for r in block["content"] if isinstance(r, dict) and str(r.get("url", "")).startswith("https://")]
    return urls


def check_one(polite, name: str, call=ai.call, t=None) -> str | None:
    """公式サイトが確かめられたら、自動で加えた会社の id を返す。"""
    for u in search_official(name, call)[:5]:
        if confirm.not_official(u):
            continue
        host = urllib.parse.urlsplit(u).hostname
        top = f"https://{host}/"
        try:
            text = confirm.read_page(polite, top)
        except Exception:
            continue
        if len(confirm.core_name(name)) >= 2 and confirm.core_name(name) in confirm.core_name(text):
            sid, _ = confirm.add_auto_service(name, top, t or now(), confirm.operator_of(text))
            return sid
    return None


def run(polite, call=ai.call, getter=None, poster=None, t=None) -> list[dict]:
    done = []
    try:
        items = fetch_list(getter)
    except Exception as e:
        log_event("candidates_error", error=str(e)[:200])
        return done
    poster = poster or http_post_json
    url, token = worker_url(), env("DELIVER_TOKEN")
    for c in items[:MAX_PER_RUN]:
        if ai.searches_left() <= 0 or ai.over_limit():
            break
        try:
            sid = check_one(polite, c["name"], call, t)
        except ai.OverBudget:
            break
        except Exception as e:
            log_event("candidate_error", error=str(e)[:200])
            continue
        body = {"key": c["key"], "status": "added" if sid else "not_found", "service_id": sid}
        poster(url + "/api/candidates", body, headers={"Authorization": f"Bearer {token}"})
        done.append(body)
    return done
