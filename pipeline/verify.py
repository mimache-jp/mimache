"""読み取り結果の照合（規則チェックと2つの結果の一致確認）。

ここは外部通信をしない純粋な関数だけにして、テストで確かめられるようにする。
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, timedelta
from urllib.parse import urlparse

# 配信文に入れてはいけない言い切り・代行を連想させる語
BANNED_WORDS = ["必ず", "確実", "絶対", "誰でも", "もれなく", "代行", "代わりに申請", "保証します"]

# 2つの読み取りで一致していなければならない項目
KEY_FIELDS = ["service_id", "has_compensation", "compensation_status", "amount_yen", "deadline", "application_required"]

# 原文に根拠（引用）が必要な項目
QUOTED_FIELDS = ["amount_text", "deadline", "eligibility"]


def normalize(text: str) -> str:
    """全角半角をそろえ、空白とカンマを除く。原文との突き合わせ用。"""
    t = unicodedata.normalize("NFKC", text or "")
    return re.sub(r"[\s,、]", "", t)


def registrable_domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    parts = host.split(".")
    # co.jp / or.jp / ne.jp / go.jp などは3段で見る
    if len(parts) >= 3 and parts[-1] == "jp" and parts[-2] in {"co", "or", "ne", "go", "ac", "ad", "ed", "gr", "lg"}:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def domain_ok(url: str | None, allowed: list[str]) -> bool:
    """URLが許可された公式ドメイン（またはそのサブドメイン）か。"""
    if not url:
        return False
    if urlparse(url).scheme != "https":
        return False
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in allowed)


def quotes_found(record: dict, source_text: str) -> list[str]:
    """引用が原文にない項目の名前を返す（空なら合格）。"""
    src = normalize(source_text)
    missing = []
    quotes = record.get("quotes") or {}
    for field in QUOTED_FIELDS:
        if record.get(field) in (None, "", []):
            continue
        q = quotes.get(field)
        if not q or normalize(q) not in src:
            missing.append(field)
    return missing


def amount_found(record: dict, source_text: str) -> bool:
    amt = record.get("amount_yen")
    if amt is None:
        return True
    return str(int(amt)) in normalize(source_text)


def deadline_ok(record: dict, published: date) -> bool:
    d = record.get("deadline")
    if not d:
        return True
    try:
        dl = date.fromisoformat(d)
    except ValueError:
        return False
    return published - timedelta(days=1) <= dl <= published + timedelta(days=730)


def banned_words_in(*texts: str) -> list[str]:
    joined = "".join(t or "" for t in texts)
    return [w for w in BANNED_WORDS if w in joined]


def check_record(record: dict, source_text: str, allowed: list[str], published: date) -> list[str]:
    """1つの読み取り結果の規則チェック。問題の一覧を返す（空なら合格）。"""
    problems = []
    if not domain_ok(record.get("official_url"), allowed):
        problems.append("official_url_domain")
    if record.get("application_url") and not domain_ok(record["application_url"], allowed):
        problems.append("application_url_domain")
    problems += [f"quote_missing:{f}" for f in quotes_found(record, source_text)]
    if not amount_found(record, source_text):
        problems.append("amount_not_in_source")
    if not deadline_ok(record, published):
        problems.append("deadline_out_of_range")
    if banned_words_in(record.get("eligibility", ""), " ".join(record.get("steps") or [])):
        problems.append("banned_words")
    return problems


def same(a: dict, b: dict) -> list[str]:
    """2つの読み取りで食い違う項目の一覧。"""
    diff = []
    for f in KEY_FIELDS:
        if a.get(f) != b.get(f):
            diff.append(f)
    ua, ub = a.get("application_url"), b.get("application_url")
    if (ua or ub) and (not ua or not ub or registrable_domain(ua) != registrable_domain(ub)):
        diff.append("application_url")
    return diff


def decide(a: dict, b: dict, source_text: str, allowed: list[str], published: date,
           attempt: int, arbiter: dict | None = None) -> dict:
    """配信してよいかを決める。

    返り値の action:
      send        … 全項目一致。受け取りガイドまで配信する
      retry       … 1時間後に取り直す（1回目の食い違い）
      safe_notice … 金額を載せず「詳細確認中」と公式リンクだけ送る
      drop        … 公式の出どころが確認できないので配信しない
    """
    if not domain_ok(a.get("official_url") or b.get("official_url"), allowed):
        return {"action": "drop", "reason": "official_url_domain"}
    pa = check_record(a, source_text, allowed, published)
    pb = check_record(b, source_text, allowed, published)
    diff = same(a, b)
    if not pa and not pb and not diff:
        return {"action": "send", "record": a}
    if attempt == 0:
        return {"action": "retry", "reason": {"a": pa, "b": pb, "diff": diff}}
    if arbiter is not None:
        pc = check_record(arbiter, source_text, allowed, published)
        if not pc and ((not same(arbiter, a) and not pa) or (not same(arbiter, b) and not pb)):
            return {"action": "send", "record": arbiter}
    return {"action": "safe_notice", "reason": {"a": pa, "b": pb, "diff": diff}}


# ---- ③ 読み取りの根拠の確かめ（tracking-design.md 3.） ----

# 根拠（evidence）が要る項目。根拠がページに実在しなければ、その項目を空（不明）にする
EVIDENCED = ["company", "service_names", "announced_at", "report_no", "affected_count", "leaked_items", "leak_certainty",
             "who_is_affected", "compensation", "application_required", "application_url", "deadline",
             "payout_method", "user_action", "notify_method", "payout_schedule",
             "how_notified", "scam_warning", "steps", "needed", "via_vendor", "affected_companies"]
EMPTY = {"service_names": [], "leaked_items": [], "steps": [], "needed": [], "affected_companies": [],
         "leak_certainty": "不明", "payout_method": "", "user_action": "", "notify_method": "", "payout_schedule": "",
         "via_vendor": "",
         "compensation": {"status": "不明", "amount_yen": None, "form": None}}


def _empty(v) -> bool:
    if isinstance(v, dict):
        return v.get("status") in (None, "不明") and not v.get("amount_yen") and not v.get("form")
    if v == "不明":
        return True
    return v in (None, "", [])


def number_in(text: str, n: int) -> bool:
    """数字（件数など）が引用の中に書かれているか。「約3万件」「12,345件」などの書き方も見る。"""
    t = normalize(text)
    forms = {str(n)}
    if n >= 10000:
        man, rest = divmod(n, 10000)
        forms.add(f"{man}万" + (str(rest) if rest else ""))
        if rest and rest % 1000 == 0:
            forms.add(f"{man}万{rest // 1000}千")
        if n % 1000 == 0:
            forms.add(f"{n / 10000:g}万")
    return any(f in t for f in forms)


def _date_in(text: str, iso: str) -> bool:
    try:
        d = date.fromisoformat(iso)
    except (TypeError, ValueError):
        return False
    t = normalize(text)
    return (f"{d.month}月{d.day}日" in t or f"{d.month}/{d.day}" in t or f"{d.month:02d}/{d.day:02d}" in t
            or f"{d.month}.{d.day}" in t or d.isoformat() in t)


def strip_unsupported(raw: dict, source_text: str) -> tuple[dict, list[str]]:
    """根拠の引用がページにない項目・値と引用が合わない項目を空にする。返り値は (直した記録, 空にした項目)。"""
    rec = dict(raw)
    ev = dict(rec.get("evidence") or {})
    src = normalize(source_text)
    emptied = []
    for f in EVIDENCED:
        v = rec.get(f)
        if _empty(v):
            ev[f] = None
            continue
        q = ev.get(f)
        ok = bool(q) and normalize(q) in src
        if ok and f == "affected_count":
            ok = number_in(q, int(v))
        if ok and f in ("deadline", "announced_at"):
            ok = _date_in(q, v)
        if ok and f == "compensation" and v.get("amount_yen"):
            ok = str(int(v["amount_yen"])) in normalize(q) or number_in(q, int(v["amount_yen"]))
        if ok and f == "application_url":
            ok = normalize(v) in src
        if not ok:
            rec[f] = EMPTY.get(f, None)
            ev[f] = None
            emptied.append(f)
    rec["evidence"] = ev
    return rec, emptied


def finalize(raw: dict, source_text: str, service_id: str, official_url: str) -> dict:
    """読み取り結果を、根拠を確かめたうえで配信に使う形にする（以前の項目名も合わせて持つ）。"""
    rec, emptied = strip_unsupported(raw, source_text)
    comp = rec.get("compensation") or EMPTY["compensation"]
    ev = rec["evidence"]
    rec.update(service_id=service_id, official_url=official_url, unknown=emptied, leak_word=leak_word(source_text),
               compensation_status=comp.get("status") or "不明",
               has_compensation=comp.get("status") == "あり",
               amount_yen=comp.get("amount_yen"),
               amount_text=comp.get("form"),
               eligibility=rec.get("who_is_affected"),
               quotes={"amount_text": ev.get("compensation") if comp.get("form") else None,
                       "deadline": ev.get("deadline"), "eligibility": ev.get("who_is_affected")})
    return rec


# ---- お金に関わる項目の確かめ（next-batch.md 追加 D の4。承認なしで自動で回す） ----

# お金に関わる項目：金額・形態・対象条件・申請の要否・期限
MONEY_FIELDS = ["compensation", "who_is_affected", "application_required", "application_url", "deadline",
                "payout_method", "user_action", "payout_schedule", "steps", "needed"]
PENDING_NOTE = "金額や手続きは公式ページでご確認ください（みまチェで確認中）。"


def money_mismatch(rec: dict, check: dict | None, published: date) -> list[str]:
    """お金に関わる項目が、利用者に出してよい条件を満たさない理由の一覧（空なら出してよい）。

    1. 標準モデルの読み取りに根拠の引用がある 2. 引用がページにそのまま存在する 3. 数字が引用の中にある
    （1〜3は strip_unsupported で確かめ、満たさない項目は unknown に入る） 4. 小さいモデルの2回目の読み取りと
    金額・申請の要否・期限が一致する。"""
    out = [f"evidence:{f}" for f in rec.get("unknown") or [] if f in MONEY_FIELDS]
    if check is None:
        return out + ["no_check"]
    if rec.get("compensation_status") != check.get("status"):
        out.append("status")
    if rec.get("amount_yen") != check.get("amount_yen"):
        out.append("amount_yen")
    if rec.get("application_required") != check.get("application_required"):
        out.append("application_required")
    if (rec.get("deadline") or None) != (check.get("deadline") or None):
        out.append("deadline")
    if not deadline_ok(rec, published):
        out.append("deadline_range")
    return out


def facts_only(rec: dict) -> dict:
    """確認できた事実（会社名・公表日・漏えいの内容・公式リンク）だけを残し、お金に関わる項目を空にする。"""
    r = dict(rec)
    for f in MONEY_FIELDS:
        r[f] = EMPTY.get(f, None)
    r.update(compensation_status="確認中", has_compensation=False, amount_yen=None, amount_text=None, eligibility=None,
             quotes={}, money_pending=True)
    return r


def judge(raw: dict, check: dict | None, source_text: str, service_id: str, official_url: str,
          allowed: list[str], published: date) -> dict:
    """読み取りを配信に使う形にする。action は send（届ける）か drop（公式の出どころが確認できない）。
    money_ok が False のときは facts_only の記録を返し、お金に関わる項目は確認中として送る。"""
    if not domain_ok(official_url, allowed):
        return {"action": "drop", "reason": "official_url_domain"}
    rec = finalize(raw, source_text, service_id, official_url)
    if rec.get("application_url") and not domain_ok(rec["application_url"], allowed):
        rec["application_url"] = None
        rec["unknown"] = list(rec.get("unknown") or []) + ["application_url"]
    if banned_words_in(rec.get("who_is_affected") or "", " ".join(rec.get("steps") or []), rec.get("user_action") or ""):
        rec["unknown"] = list(rec.get("unknown") or []) + ["who_is_affected"]
    mismatch = money_mismatch(rec, check, published)
    if mismatch:
        return {"action": "send", "record": facts_only(rec), "money_ok": False, "mismatch": mismatch, "full": rec}
    rec["money_pending"] = False
    return {"action": "send", "record": rec, "money_ok": True, "mismatch": []}


def merge(old: dict, new: dict) -> dict:
    """変わった部分だけを読んだ結果を、前の記録に重ねる（新しく値が取れた項目だけ上書き）。"""
    out = dict(old)
    for k, v in new.items():
        if k in ("evidence", "unknown", "quotes"):
            continue
        if new.get("money_pending") and k in ("compensation_status", "has_compensation", "amount_yen", "amount_text",
                                               "eligibility", "money_pending"):
            continue
        if k == "compensation" and isinstance(v, dict) and v.get("status") in (None, "不明"):
            continue
        if k in ("compensation_status", "has_compensation", "amount_yen", "amount_text") and \
                (new.get("compensation") or {}).get("status") in (None, "不明"):
            continue
        if v in (None, "", []) or v == "不明":
            continue
        out[k] = v
    ev = dict(old.get("evidence") or {})
    ev.update({k: v for k, v in (new.get("evidence") or {}).items() if v})
    out["evidence"] = ev
    return out


# ---- 公式ページを直接読めないとき（HTTP 403・429 など）の根拠：検索結果に含まれる公式ページの本文の一部 ----
# 使うのは、検索 API が検索結果のページから「そのまま」切り出して付ける引用（citations の cited_text）だけ。
# モデルが書いた文は一切使わない。次の両方をコードで確かめたものだけを採用する：
#   1. 引用元の URL が https で、公式ドメインにある
#   2. 引用元の URL が、同じ答えの検索結果の一覧（web_search_tool_result）に実在する
# 取り出した本文に対して、直接読んだときと同じ照合（金額・期限・件数などが本文にそのまま有るか）を行う。
METHOD_DIRECT, METHOD_SEARCH, METHOD_OPERATOR = "直接", "検索結果", "運営者の確認"
METHOD_CLAUDE = "Claude がブラウザで確認"     # チャット側の Claude が公式ページを読み、システムが二重にチェックして合ったもの（pipeline/claude_check.py）


def leak_word(text: str) -> str:
    """公式発表の言い方（「流出」だけを使っていれば「流出」、それ以外は「漏えい」）。"""
    t = unicodedata.normalize("NFKC", text or "")
    return "流出" if "流出" in t and not any(w in t for w in ("漏えい", "漏洩")) else "漏えい"


def search_result_urls(res: dict) -> set[str]:
    urls = set()
    for block in res.get("content") or []:
        if block.get("type") == "web_search_tool_result" and isinstance(block.get("content"), list):
            urls |= {r["url"] for r in block["content"] if isinstance(r, dict) and isinstance(r.get("url"), str)}
    return urls


def cited_official_text(res: dict, allowed: list[str]) -> tuple[str, list[dict]]:
    """(照合に使う本文, [{"url", "text"}])。公式ドメインの検索結果から API が切り出した引用だけをつなぐ。"""
    listed = search_result_urls(res)
    parts, seen = [], set()
    for block in res.get("content") or []:
        if block.get("type") != "text":
            continue
        for c in block.get("citations") or []:
            if not isinstance(c, dict) or c.get("type") != "web_search_result_location":
                continue
            url, text = c.get("url") or "", (c.get("cited_text") or "").strip()
            if not text or (url, text) in seen:
                continue
            if not url.startswith("https://") or not domain_ok(url, allowed) or url not in listed:
                continue
            seen.add((url, text))
            parts.append({"url": url, "text": text})
    return "\n".join(p["text"] for p in parts), parts


def quote_in_results(quote: str, parts: list[dict]) -> bool:
    """根拠の引用が、検索結果の本文（公式ドメインのもの）にそのまま含まれているか。"""
    q = normalize(quote)
    return bool(q) and any(q in normalize(p["text"]) for p in parts)
