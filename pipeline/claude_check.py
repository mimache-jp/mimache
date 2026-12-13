"""Claude（チャット側）がブラウザで公式ページを読んだ結果（data/claude_checks/*.json）を、システムが二重にチェックして取り込む。

すべて合えば、運営者を通さずに送る（文面は templates.py のひな形と公式URLだけ。引用は証拠としてだけ持ち、利用者には出さない）。
合わなければ送らない。運営者の LINE に合わない点を書き、ボタンつきのカード（合っている・送る／金額を直す／違う・送らない）を出す。

チェック（すべて満たすこと）：
1. 形：引用は1〜3文・1文200字まで、確認方法は「Claude がブラウザで確認」、金額は整数（形が違えば取り込まない）
2. 公式URLが公式ドメインのもの（https・公式ドメインかそのサブドメイン・問い合わせなどのページではない）
3. 金額が引用の中にある（全角・半角、空白、改行、数字の区切りのカンマをそろえてから比べる）
4. Haiku が引用だけを読んで出した金額・対象と一致する
5. 報道の金額があれば、それとも一致する（同じ額を2社以上が報じていればその額。額が分かれていれば、報じられた額のどれか）
6. 公式ページを自動で読めるときは、引用がその本文にある（読めないときは、このチェックは省く）
利用者への配信は outbound.deliver を通すので、DRY_RUN が "0" でない限り送らない（運営者への知らせは届く）。
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime

from . import ai, common, official, outbound, review, verify
from .common import ROOT, env, log_event, now, sha

CHECK_DIR = ROOT / "data" / "claude_checks"
PREFIX = "data/claude_checks/"
MAX_QUOTES, MAX_QUOTE_CHARS = 3, 200
FIELDS = ("id", "official_url", "quotes", "amount_yen", "amount_text", "who", "procedure", "deadline", "checked_at", "method")
ID_RE = re.compile(r"^[a-z0-9_-]{3,80}$")

HAIKU_SYSTEM = (
    "あなたは照合係です。渡された「引用」だけを読んでください（ほかの知識や推測は使わない）。\n"
    "1. amount_yen：1人あたりの見舞金・補償の額（円・整数）。「現金5,000円または5,000円相当の金券」のように選べるときも、その額。引用に額がなければ null。\n"
    "2. who：見舞金・補償の対象者を、引用の言葉で短く。\n"
    "3. who_consistent：「提出された対象」が、引用と食い違わず、引用から言えるなら true（引用の対象をわかりやすく言い換えただけ・"
    "引用から当然に言える除外を添えただけなら true。引用にない条件を足している・広げている・狭めているなら false）。")
HAIKU_SCHEMA = {
    "type": "object",
    "properties": {"amount_yen": {"type": ["integer", "null"]}, "who": {"type": "string"}, "who_consistent": {"type": "boolean"}},
    "required": ["amount_yen", "who", "who_consistent"], "additionalProperties": False,
}


def norm(s: str) -> str:
    """比べるためにそろえる：全角・半角（NFKC）、空白・改行を除く、数字の区切りのカンマを除く。"""
    t = re.sub(r"\s+", "", unicodedata.normalize("NFKC", s or ""))
    return re.sub(r"(?<=\d),(?=\d)", "", t)


def shape_errors(c: dict) -> list[str]:
    """取り込む前の形のチェック。ひとつでもあれば取り込まない。"""
    errs = []
    if not isinstance(c, dict):
        return ["JSON の形が違う（1件ずつのオブジェクト）"]
    missing = [k for k in FIELDS if k not in c]
    if missing:
        errs.append("項目がない：" + "・".join(missing))
    if not ID_RE.match(str(c.get("id") or "")):
        errs.append("事案IDの形が違う")
    q = c.get("quotes")
    if not isinstance(q, list) or not 1 <= len(q) <= MAX_QUOTES or not all(isinstance(x, str) and x.strip() for x in q):
        errs.append(f"引用は1〜{MAX_QUOTES}文")
    elif any(len(x.strip()) > MAX_QUOTE_CHARS for x in q):
        errs.append(f"引用が{MAX_QUOTE_CHARS}字を超えている")
    if not isinstance(c.get("amount_yen"), int) or isinstance(c.get("amount_yen"), bool) or not 0 < c["amount_yen"] < 10_000_000:
        errs.append("金額（amount_yen）は1円以上の整数")
    if c.get("method") != verify.METHOD_CLAUDE:
        errs.append(f"確認方法は「{verify.METHOD_CLAUDE}」")
    if not str(c.get("official_url") or "").startswith("https://"):
        errs.append("公式URLは https")
    for k in ("amount_text", "who", "procedure"):
        if not isinstance(c.get(k), str) or len(c.get(k) or "") > 200:
            errs.append(f"{k} は200字までの文字")
    return errs


def deadline_of(c: dict) -> str | None:
    d = str(c.get("deadline") or "")
    return d if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) else None       # 「公表なし」などは期限なし


def target_of(cid: str, rows: list[dict], services: dict, incidents: dict) -> dict | None:
    """確認する事案：まだ開いている確認待ち（Worker）と、事案（amount）か確認中の事案（press）。"""
    row = next((r for r in rows if r.get("incident_id") == cid and r.get("status") == "open" and not r.get("test")), None)
    inc = incidents.get(cid)
    if inc:
        from .run import company_of
        sids = [s for s in (inc.get("service_ids") or [inc["service_id"]]) if s in services]
        company = (row or {}).get("company") or company_of(inc, inc.get("record") or {}, services)
        domains = ((row or {}).get("proposal") or {}).get("domains") or review.domains_of(sids, services, company)
        return {"type": "amount", "row": row, "inc": inc, "company": company, "service_ids": sids, "domains": domains,
                "press": inc.get("press") or []}
    if row and row.get("type") == "press":
        store = common.load_json(official.spath(official.PENDING), {})
        case = next((c for c in store.values() if c.get("review") == row["id"]), None)
        return {"type": "press", "row": row, "inc": None, "company": row["company"], "service_ids": row.get("service_ids") or [],
                "domains": (row.get("proposal") or {}).get("domains") or [], "press": (case or {}).get("press") or []}
    return None


def haiku_read(quotes: list[str], who: str, call=None) -> dict:
    call = call or ai.call
    user = "引用：\n" + "\n".join(f"- {q}" for q in quotes) + f"\n\n提出された対象：{who}"
    res = call(ai.SMALL, HAIKU_SYSTEM, user, purpose="claude_check", max_tokens=400, schema=HAIKU_SCHEMA)
    return ai.json_of(res)


def press_ok(amount: int, press: list[dict]) -> str | None:
    """報道の金額との照合。合わなければ理由。"""
    agreed, _ = review.press_amount(press)
    values = {v for p in press for v in p.get("yen") or []}
    if agreed is not None and agreed != amount:
        return f"報道の金額（{agreed:,}円・{review.press_amounts_note(press)}）と合わない"
    if agreed is None and values and amount not in values:
        return f"報道で報じられた額（{review.press_amounts_note(press)}）のどれとも合わない"
    return None


def mismatches(c: dict, target: dict, polite=None, call=None, seen: dict | None = None) -> list[str]:
    """合わない点の一覧。seen["page"] に、公式ページの本文と照らし合わせたかを入れる（取り込みの記録に出す）。"""
    from .confirm import not_official
    out = []
    seen = {} if seen is None else seen
    seen["page"] = "ほかのチェックが合わなかったため、行っていない"
    url = c["official_url"]
    if not verify.domain_ok(url, target["domains"]) or not_official(url):
        out.append(f"公式URLが公式ドメイン（{'・'.join(target['domains']) or 'なし'}）のものではない")
    quotes = [q.strip() for q in c["quotes"]]
    joined = norm("".join(quotes))
    yen = c["amount_yen"]
    if f"{yen}円" not in joined:
        out.append(f"金額 {yen:,}円 が引用の中にない")
    if str(yen) not in norm(c.get("amount_text") or ""):
        out.append("金額の書き方（amount_text）に金額がない")
    try:
        h = haiku_read(quotes, c.get("who") or "", call)
        if h.get("amount_yen") != yen:
            out.append(f"引用だけを読んだ金額（{h.get('amount_yen')}）と合わない")
        if not h.get("who_consistent"):
            out.append(f"引用だけを読んだ対象（{(h.get('who') or '')[:60]}）と合わない")
    except Exception as e:
        log_event("claude_check_ai_error", error=str(e)[:200])
        out.append("引用だけを読むチェック（Haiku）ができなかった")
    why = press_ok(yen, target["press"])
    if why:
        out.append(why)
    if polite is None and not out:
        seen["page"] = "行っていない（公式ページを読む道具なし）"
    if polite is not None and not out:
        text, err = official.get_page(polite, url)
        if err:
            seen["page"] = f"公式ページを自動で読めなかったため、省いた（{str(err)[:80]}）"
        else:
            page = norm(text)
            lost = [i + 1 for i, q in enumerate(quotes) if norm(q) not in page]
            seen["page"] = (f"照らし合わせた：引用{len(quotes) - len(lost)}/{len(quotes)}文が本文にあった"
                            f"（本文 {len(page):,}字）")
            if lost:
                out.append(f"引用{'・'.join(map(str, lost))}が公式ページの本文に見つからない")
    return out


def apply(c: dict, services: dict, incidents: dict, rows: list[dict], t: datetime | None = None, *, polite=None, call=None,
          source: str = "") -> tuple[str, list[str]]:
    """1件を取り込む。(結果, 理由)。結果：sent・mismatch・shape・no_target・already・canceled"""
    t = t or now()
    errs = shape_errors(c)
    if errs:
        outbound.notify_operator(f"【みまチェ】Claude の確認（{source or c.get('id')}）を取り込みませんでした：{'・'.join(errs)}")
        return "shape", errs
    cid = c["id"]
    target = target_of(cid, rows, services, incidents)
    if not target:
        outbound.notify_operator(f"【みまチェ】Claude の確認（{cid}）を取り込みませんでした：確認待ちの事案ではありません")
        return "no_target", ["確認待ちの事案ではない"]
    inc = target["inc"]
    if inc and isinstance((inc.get("record") or {}).get("amount_yen"), int):
        return "already", ["金額は確認済み"]            # 同じ事案は2回送らない。確認済みの金額を上書きしない
    if inc and not target["row"] and not review.money_open(inc, t):
        outbound.notify_operator(f"【みまチェ】Claude の確認（{cid}）を取り込みませんでした：金額の確認待ちになっていません")
        return "no_target", ["金額の確認待ちではない"]
    values = {"amount_yen": c["amount_yen"], "amount_text": c["amount_text"].strip(), "who": c["who"].strip(),
              "procedure": c["procedure"].strip(), "deadline": deadline_of(c), "official_url": c["official_url"]}
    seen: dict = {}
    bad = mismatches(c, target, polite, call, seen)
    print(f"  {cid}：公式ページの本文との照合：{seen.get('page')}")
    log_event("claude_check_page", incident=cid, page=seen.get("page"))
    row = target["row"]
    if bad:
        note = (f"【みまチェ】{target['company']}：Claude の確認と合わないため、送っていません。\n"
                + "\n".join(f"・{b}" for b in bad) + "\n下のカードで確かめてください（Claude が読んだ内容を出しています）。")
        if row:
            review._worker("POST", "/api/reviews", {"id": row["id"], "card": True, "note": note, "patch": values})
        else:
            outbound.notify_operator(note)
        log_event("claude_check_mismatch", incident=cid, reasons=bad)
        return "mismatch", bad
    r = {"id": row["id"] if row else f"cc-{sha(cid + str(c.get('checked_at')))[:12]}", "type": target["type"], "incident_id": cid,
         "company": target["company"], "service_ids": target["service_ids"], "proposal": {"domains": target["domains"]},
         "values": values, "status": "ok"}
    status = review.send_decided(r, services, incidents, t, by=verify.METHOD_CLAUDE)
    if status != "sent":
        return status, ["送れなかった"]
    sent_inc = incidents.get(cid)
    if sent_inc is not None:
        # 証拠（公式URL・原文の引用・確認日時・確認方法）。利用者向けの文面には使わない
        sent_inc["claude_check"] = {"url": c["official_url"], "quotes": [q.strip() for q in c["quotes"]], "checked_at": str(c.get("checked_at")),
                                    "method": verify.METHOD_CLAUDE, "imported_at": t.isoformat(), "file": source, "page_check": seen.get("page")}
    if row:
        review._worker("POST", "/api/reviews/done", {"id": row["id"], "status": "sent", "incident_id": cid})
    dry = "" if env("DRY_RUN") == "0" else "（試運転中のため、利用者にはまだ届いていません）"
    outbound.notify_operator(f"【みまチェ】Claude の確認で送りました（{target['company']}・{values['amount_text']}・{c['official_url']}）{dry}")
    log_event("claude_check_sent", incident=cid)
    return "sent", []


def outside(changed: list[str]) -> list[str]:
    """同じ push で data/claude_checks/ 以外が変わっていたら、そのファイル。"""
    return [p for p in changed if p.strip() and not p.strip().startswith(PREFIX)]


def load_checks(path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, list) else [data]
