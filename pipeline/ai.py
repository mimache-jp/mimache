"""Claude API の呼び出しと、使用量・費用の上限（tracking-design.md 3.）。標準ライブラリだけで動く。

- 小さいモデル（claude-haiku-5-5）：漏えいかどうか・会社名の取り出し・意味のある変化かの判定
- 上位モデル（claude-sonnet-5-5）：項目の読み取りだけ
- 固定の指示文（system）はプロンプトキャッシュに載せる。急がない読み直しは Batch API（半額）
- 1日・1か月のトークン上限は config/costs.json の ai。80%で運営者に LINE、上限では小さいモデルだけにして
  読み取りは翌日に回す（新しい見舞金・申請開始の可能性がある件だけは読む）
- 使用量は state/metrics.json に月・日ごとに足す（個人の情報は入れない）
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request

from . import common
from .common import env, http_post_json, load_json, log_event, now, save_json

API = "https://api.anthropic.com/v1"
VERSION = "2026-10-21"
SMALL = "claude-haiku-5-5"
LARGE = "claude-sonnet-5-5"
# 100万トークンあたりのドル（入力・出力）。キャッシュの読み出しは入力の0.1倍（Sonnet 5.5 は0.05倍）、書き込みは1.25倍、Batch は半額
PRICES = {SMALL: (0.10, 0.50), LARGE: (2.00, 10.00)}
CACHE_READ = {SMALL: 0.1, LARGE: 0.05}


class OverBudget(Exception):
    """上限に達したので、この読み取りは翌日に回す。"""


def limits() -> dict:
    cfg = load_json(common.ROOT / "config" / "costs.json", {}).get("ai", {})
    return {"day": int(cfg.get("daily_tokens", 1_500_000)), "month": int(cfg.get("monthly_tokens", 20_000_000)),
            "alert": float(cfg.get("alert_ratio", 0.8)), "yen_per_usd": float(cfg.get("yen_per_usd", 155))}


def cost_usd(model: str, usage: dict, batch: bool = False) -> float:
    pin, pout = PRICES.get(model, PRICES[LARGE])
    inp = usage.get("input_tokens", 0)
    cw = usage.get("cache_creation_input_tokens", 0)
    cr = usage.get("cache_read_input_tokens", 0)
    out = usage.get("output_tokens", 0)
    usd = (inp * pin + cw * pin * 1.25 + cr * pin * CACHE_READ.get(model, 0.1) + out * pout) / 1_000_000
    searches = (usage.get("server_tool_use") or {}).get("web_search_requests", 0)
    usd += searches * 0.01          # ウェブ検索は1回 0.01 ドル
    return usd * (0.5 if batch else 1)


def tokens_of(usage: dict) -> int:
    return sum(usage.get(k, 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"))


def _metrics() -> dict:
    return load_json(common.STATE / "metrics.json", {})


def used(t=None) -> dict:
    t = t or now()
    m = _metrics()
    day = m.get("days", {}).get(t.strftime("%Y-%m-%d"), {})
    month = m.get("months", {}).get(t.strftime("%Y-%m"), {})
    return {"day": day.get("ai_tokens", 0), "month": month.get("ai_tokens", 0)}


def over_limit(t=None) -> bool:
    u, lim = used(t), limits()
    return u["day"] >= lim["day"] or u["month"] >= lim["month"]


def record(model: str, usage: dict, purpose: str, batch: bool = False, t=None) -> None:
    """使用量を足し、80%を超えたら運営者に1回だけ知らせる。"""
    t = t or now()
    toks, usd = tokens_of(usage), cost_usd(model, usage, batch)
    path = common.STATE / "metrics.json"
    m = load_json(path, {})
    day_key, month_key = t.strftime("%Y-%m-%d"), t.strftime("%Y-%m")
    days = m.setdefault("days", {})
    d = days.setdefault(day_key, {})
    mo = m.setdefault("months", {}).setdefault(month_key, {})
    for bucket in (d, mo):
        bucket["ai_tokens"] = bucket.get("ai_tokens", 0) + toks
        bucket["ai_usd"] = round(bucket.get("ai_usd", 0) + usd, 6)
        by = bucket.setdefault("ai_by_purpose", {})
        by[purpose] = by.get(purpose, 0) + toks
    for k in sorted(days)[:-40]:
        del days[k]
    lim = limits()
    alerts = m.setdefault("ai_alerts", {})
    msgs = []
    for span, key, cur, cap in (("今日", day_key, d["ai_tokens"], lim["day"]), ("今月", month_key, mo["ai_tokens"], lim["month"])):
        for level, ratio in (("80", lim["alert"]), ("100", 1.0)):
            mark = f"{key}:{level}"
            if cur >= cap * ratio and mark not in alerts:
                alerts[mark] = t.isoformat()
                msgs.append(f"AI の使用量が{span}の上限の{int(ratio * 100)}%に達しました（{cur:,}／{cap:,} トークン）。"
                            + ("上限を超えた分は小さいモデルだけで動かし、読み取りは翌日に回します（新しい見舞金・申請開始の可能性がある件は読みます）。" if level == "100" else ""))
    for k in sorted(alerts)[:-20]:
        del alerts[k]
    save_json(path, m)
    for msg in msgs:
        try:
            from . import outbound
            outbound.notify_operator(msg)
        except Exception as e:
            log_event("ai_alert_error", error=str(e)[:200])


def _headers() -> dict:
    key = env("ANTHROPIC_API_KEY")
    if not key:
        raise RuntimeError("ANTHROPIC_API_KEY が設定されていません")
    return {"x-api-key": key, "anthropic-version": VERSION}


def build(model: str, system: str, user: str, max_tokens: int = 1500, schema: dict | None = None,
          tools: list | None = None) -> dict:
    """リクエストの本体。固定の system をキャッシュに載せる（512トークン未満なら API 側で黙って載らないだけ）。"""
    body = {"model": model, "max_tokens": max_tokens,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": user}],
            "output_config": {"effort": "low"}}
    # 考える過程は使わない（費用を抑える）。Haiku 5.5 は disabled、Sonnet 5.5 は between_tools で止める
    body["thinking"] = {"type": "disabled"} if model == SMALL else {"type": "between_tools"}
    if schema:
        body["output_config"]["format"] = {"type": "json_schema", "schema": schema}
    if tools:
        body["tools"] = tools
    return body


def text_of(res: dict) -> str:
    return "".join(b.get("text", "") for b in res.get("content", []) if b.get("type") == "text")


def json_of(res: dict):
    text = text_of(res)
    try:
        return json.loads(text)
    except ValueError:
        m = re.search(r"[\[{].*[\]}]", text, re.S)
        if not m:
            raise ValueError("JSONが返らなかった")
        return json.loads(m.group(0))


def call(model: str, system: str, user: str, purpose: str, max_tokens: int = 1500, schema: dict | None = None,
         tools: list | None = None, urgent: bool = False, poster=None) -> dict:
    """1回呼ぶ。上限に達していたら：小さいモデルの判定はそのまま、上位モデルの読み取りは urgent のときだけ。"""
    if over_limit():
        if model != SMALL and not urgent:
            raise OverBudget(purpose)
        if model != SMALL:
            log_event("ai_over_budget_urgent", purpose=purpose)
    poster = poster or (lambda url, body, headers: http_post_json(url, body, headers=headers, timeout=120))
    try:
        res = poster(f"{API}/messages", build(model, system, user, max_tokens, schema, tools), _headers())
    except urllib.error.HTTPError as e:
        # API の答えの理由（鍵は含まれない）をログに出す
        detail = ""
        try:
            detail = json.loads(e.read().decode("utf-8")).get("error", {}).get("message", "")
        except Exception:
            pass
        log_event("ai_error", purpose=purpose, model=model, status=e.code, detail=detail[:300])
        print(f"AI の呼び出しに失敗：{purpose}・{model}・HTTP {e.code}：{detail[:300]}")
        raise RuntimeError(f"AI HTTP {e.code} {detail[:200]}") from None
    if res.get("stop_reason") == "refusal":
        raise ValueError("refusal")
    record(model, res.get("usage") or {}, purpose)
    return res


# ---- Batch API（急がない読み直し。半額） ----

def batch_submit(requests: list[dict], poster=None) -> str:
    """requests: [{"custom_id": ..., "params": build(...)}]。batch の id を返す。"""
    poster = poster or (lambda url, body, headers: http_post_json(url, body, headers=headers, timeout=120))
    res = poster(f"{API}/messages/batches", {"requests": requests}, _headers())
    return res["id"]


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={**_headers(), "User-Agent": common.UA})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def batch_results(batch_id: str, getter=None) -> dict | None:
    """終わっていれば {custom_id: message}、まだなら None。使用量はここで半額として記録する。"""
    getter = getter or _get
    info = json.loads(getter(f"{API}/messages/batches/{batch_id}"))
    if info.get("processing_status") != "ended":
        return None
    out = {}
    for line in getter(info["results_url"]).decode("utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        result = row.get("result", {})
        if result.get("type") == "succeeded":
            msg = result["message"]
            record(msg.get("model", LARGE), msg.get("usage") or {}, "batch", batch=True)
            out[row["custom_id"]] = msg
        else:
            out[row["custom_id"]] = None
    return out


def month_summary(t=None) -> dict:
    """ダッシュボード・報告用：今月の AI の使用量と費用。"""
    t = t or now()
    mo = _metrics().get("months", {}).get(t.strftime("%Y-%m"), {})
    usd = mo.get("ai_usd", 0)
    return {"tokens": mo.get("ai_tokens", 0), "usd": round(usd, 4), "yen": round(usd * limits()["yen_per_usd"]),
            "by_purpose": mo.get("ai_by_purpose", {})}


def wait(seconds: float) -> None:
    time.sleep(seconds)
