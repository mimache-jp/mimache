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
KEY_FIELDS = ["service_id", "has_compensation", "amount_yen", "deadline", "application_required"]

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
