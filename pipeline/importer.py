"""⑧ 初期データ：運営者が確かめた「受付中・検討中」の事案を取り込む（tracking-design.md 8.）。

使い方：data/import/incidents.json（形式は data/import/incidents.example.json）を置き、
GitHub Actions の import-incidents を手動で実行する。取り込んだ事案は「受付中」で見られるようになり、
次の巡回から ④ 追跡の対象になる。取り込みではだれにも送らない（LINE の push はしない）。

確かめること：公式URL・申請ページが https で公式ドメインにあること、日付の形、見舞金の状態の値。
1件でも合わなければ、その件は取り込まずに理由を表示する。
"""
from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from datetime import date
from pathlib import Path

from . import common, official, outbound, templates, verify
from .common import STATE, load_json, now, save_json, sha

STATUSES = {"あり", "検討中", "なし", "不明", "終了"}
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def check(item: dict, services: dict) -> tuple[str | None, list[str], list[str]]:
    """(service_id, 公式ドメイン, 問題の一覧)。"""
    problems = []
    sid = item.get("service_id")
    if sid:
        if sid not in services:
            problems.append(f"service_id {sid} が登録できる会社の一覧にない")
            return sid, [], problems
        domains = services[sid]["domains"]
    else:
        domain = (item.get("domain") or "").lower().strip()
        if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", domain):
            problems.append("service_id がないときは domain（公式ドメイン）が要る")
            return None, [], problems
        if not item.get("company"):
            problems.append("service_id がないときは company（会社名）が要る")
        domains = [domain]
    if not verify.domain_ok(item.get("official_url"), domains):
        problems.append("official_url が https の公式ドメインではない")
    if item.get("application_url") and not verify.domain_ok(item["application_url"], domains):
        problems.append("application_url が https の公式ドメインではない")
    for f in ("announced_at", "deadline"):
        if item.get(f) and not DATE.match(item[f]):
            problems.append(f"{f} は YYYY-MM-DD で書く")
    comp = item.get("compensation") or {}
    if comp.get("status") not in STATUSES:
        problems.append("compensation.status は あり／検討中／なし／不明 のどれか")
    if comp.get("amount_yen") is not None and not isinstance(comp["amount_yen"], int):
        problems.append("compensation.amount_yen は整数")
    if item.get("application_required") not in (True, False, None):
        problems.append("application_required は true／false／null")
    if templates.lint(item.get("who_is_affected") or "", comp.get("form") or ""):
        problems.append("言い切りの語が入っている")
    return sid, domains, problems


# ---- next-batch.md 追加 C：公式ページで裏が取れた項目だけを採用する（ルールで確かめる。AI は使わない） ----
# status：action_required（要手続き）／open（受付中）／waiting（案内待ち・検討中）／auto（自動付与）／closed（終了）
#         ／watch（補償の発表なし・見張りのみ）／unverified（公式ページで確かめられない。利用者には出さない）
ITEM_STATUSES = {"action_required", "open", "waiting", "auto", "closed", "watch", "unverified"}
APPLY_WORDS = ("申請", "手続", "受け取り", "受取", "フォーム", "マイページ")
NO_APPLY_WORDS = ("付与", "自動", "個別に", "個別の", "ご案内", "お支払い")
COMP_WORDS = ("見舞", "お詫びの品", "補償", "補填", "補てん", "クーポン", "ポイント")


def flat(text: str) -> str:
    """照合用：全角を半角に、桁区切り・空白を外す。"""
    return re.sub(r"[,，、\s]", "", unicodedata.normalize("NFKC", text or ""))


def number_on_page(n: int, page: str) -> bool:
    forms = {str(n)}
    if n >= 10000:
        forms.add(f"{n // 10000}万" + (str(n % 10000) if n % 10000 else ""))
    return any(f in page for f in forms)


def check_on_page(item: dict, text: str) -> list[str]:
    """公式ページの本文で確かめられない項目を外す（item を書き換える）。外した項目名を返す。"""
    page, dropped = flat(text), []
    comp = item.setdefault("compensation", {})
    amt = comp.get("amount_yen")
    if amt is not None and not re.search(rf"{amt}(円|ポイント|pt|P|相当)", page):
        comp["amount_yen"], comp["form"] = None, None
        dropped.append("金額")
    if comp.get("form") and not any(w in page for w in COMP_WORDS):
        comp["form"] = None
        dropped.append("補償の形")
    if item.get("deadline"):
        y, m, d = (int(x) for x in item["deadline"].split("-"))
        if f"{m}月{d}日" not in page and f"{m}/{d}" not in page:
            item["deadline"] = None
            dropped.append("期限")
    if item.get("affected_count") is not None and not number_on_page(int(item["affected_count"]), page):
        item["affected_count"] = None
        dropped.append("件数")
    who = item.get("who_is_affected")
    if who and not all(number_on_page(int(x), page) or x in page for x in re.findall(r"\d{2,}", flat(who))):
        item["who_is_affected"] = None
        dropped.append("対象者")
    app = item.get("application_required")
    if app is True and not any(w in page for w in APPLY_WORDS) or app is False and not any(w in page for w in NO_APPLY_WORDS):
        item["application_required"] = None
        dropped.append("申請の要否")
    st = comp.get("status")
    if st in ("あり", "終了") and not any(w in page for w in COMP_WORDS):
        comp.update(status="不明", amount_yen=None, form=None)
        dropped.append("補償")
    if st == "検討中" and not ("見舞" in page and "検討" in page):
        comp["status"] = "不明"
        dropped.append("検討中")
    return dropped


def match_alias(item: dict, services: dict) -> str | None:
    """service_id がないとき、会社名・別名から登録できる会社を探す（パーク24 → times など）。"""
    from .confirm import core_name
    names = [core_name(n) for n in [item.get("company") or "", *(item.get("aliases") or [])] if n]
    for sid, s in services.items():
        own = [core_name(x) for x in [s.get("name", ""), *s.get("keywords", []), *s.get("aliases", [])] if x]
        if any(n and n in own for n in names):
            return sid
    return None


def check_operator(item: dict, domains: list[str]) -> list[str]:
    """「運営者の確認」で取り込むときの確かめ：確認日・根拠の引用があること、関連する公式URLも公式ドメインであること、
    金額が根拠の引用にそのまま書かれていること（利用者に誤った金額を送らないため。ほかの項目は運営者の確認に従う）。"""
    op = item.get("operator_check") or {}
    problems = []
    if not DATE.match(op.get("checked_on") or ""):
        problems.append("operator_check.checked_on（確認日）は YYYY-MM-DD で書く")
    quotes = [q for q in op.get("quotes") or [] if isinstance(q, str) and q.strip()]
    if not quotes:
        problems.append("operator_check.quotes（公式ページの本文からの引用）が要る")
    for u in item.get("related_urls") or []:
        if not verify.domain_ok(u, domains):
            problems.append(f"related_urls の {u} が https の公式ドメインではない")
    amt = (item.get("compensation") or {}).get("amount_yen")
    if amt is not None and not re.search(rf"{amt}(円|ポイント|pt|P|相当)", flat("\n".join(quotes))):
        problems.append("金額が根拠の引用に書かれていない")
    if item.get("leak_certainty") not in (None, "漏えい", "可能性"):
        problems.append("leak_certainty は 漏えい／可能性 のどちらか")
    return problems


def to_record(item: dict, sid: str, text: str = "") -> dict:
    comp = item.get("compensation") or {}
    rec = {
        "company": item.get("company"), "service_names": [item["service_name"]] if item.get("service_name") else [],
        "announced_at": item.get("announced_at"), "report_no": None, "affected_count": item.get("affected_count"),
        "leaked_items": item.get("leaked_items") or [], "who_is_affected": item.get("who_is_affected"),
        "compensation": {"status": comp.get("status", "不明"), "amount_yen": comp.get("amount_yen"), "form": comp.get("form")},
        "application_required": item.get("application_required"), "application_url": item.get("application_url"),
        "deadline": item.get("deadline"), "how_notified": None, "scam_warning": None, "steps": list(item.get("steps") or [])[:4], "needed": [],
        "evidence": {}, "unknown": [], "source": "operator",
        "leak_certainty": "漏えい" if item.get("leak_certainty") == "漏えい" else "可能性", "leak_word": verify.leak_word(text),
    }
    rec.update(service_id=sid, official_url=item["official_url"], compensation_status=rec["compensation"]["status"],
               has_compensation=rec["compensation"]["status"] == "あり", amount_yen=comp.get("amount_yen"),
               amount_text=comp.get("form"), eligibility=item.get("who_is_affected"), quotes={})
    return rec


def unverified(store: dict, item: dict, reason: str, today) -> None:
    """公式ページで確かめられなかった事案：記録だけ残し、利用者には出さない（受付中にも出さない）。（state/unverified.json）"""
    key = sha(item.get("company") or "")[:12]
    store[key] = {"id": key, "status": "unverified", "company": item.get("company"), "aliases": item.get("aliases") or [],
                      "reason": reason, "imported": today.isoformat(), "url": item.get("official_url")}


SEARCH_EVIDENCE_SYSTEM = """あなたは、ある組織が自社の公式サイトに出した個人情報の漏えいのお知らせを確かめる係です。
ウェブ検索を1回だけ使い、指定されたお知らせのページを探してください。見つかったら、漏えいの内容、見舞金・補償の有無と額、申請の期限、対象者、件数が書かれた箇所を、検索結果から引用して短く答えてください。見つからなければ「見つからない」とだけ答えてください。"""
SEARCH_LEAK_WORDS = ("漏えい", "漏洩", "流出", "不正アクセス", "不正ログイン", "ランサム", "サイバー攻撃", "個人情報", "閲覧可能")


def same_page(a: str, b: str) -> bool:
    """同じお知らせのページか（www の有無・末尾の / や index.html・# 以降の違いだけを同じとみなす）。"""
    def cut(u: str) -> str:
        u = re.sub(r"#.*$", "", u or "")
        u = re.sub(r"^https://www\.", "https://", u)
        return re.sub(r"/(index\.html?)?$", "", u)
    return cut(a) == cut(b)


def search_evidence(item: dict, domains: list[str], call=None) -> tuple[str, list[dict]]:
    """公式ページを直接読めないとき：検索 API で公式ドメインだけを検索し、そのお知らせのページから API が
    切り出した本文の一部を返す（verify.cited_official_text の確認を通ったものだけ）。検索は月の上限に数える。"""
    from . import ai
    if ai.searches_left() <= 0:
        print("   検索の月の上限に達しているため、検索結果での確認はしません")
        return "", []
    call = call or ai.call
    tools = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 2, "allowed_domains": domains}]
    user = (f"組織名：{item.get('company') or ''}\n公式ドメイン：{'、'.join(domains)}\n"
            f"お知らせのURL：{item['official_url']}\n題名：{item.get('title') or ''}")
    try:
        res = call(ai.SMALL, SEARCH_EVIDENCE_SYSTEM, user, purpose="search_evidence", max_tokens=800, tools=tools, effort="medium")
    except Exception as e:
        print(f"   検索できなかった：{str(e)[:120]}")
        return "", []
    _, official = verify.cited_official_text(res, domains)
    parts = [p for p in official if same_page(p["url"], item["official_url"])]   # そのお知らせのページの本文だけ
    text = "\n".join(p["text"] for p in parts)
    if not parts:
        listed = sorted(verify.search_result_urls(res))
        print(f"   検索結果で確かめられない：そのお知らせのページの引用がない（検索結果 {len(listed)}件・公式ドメインの引用 {len(official)}件"
              + (f"・例 {listed[0]}" if listed else "") + "）")
        return "", []
    if not any(w in unicodedata.normalize("NFKC", text) for w in SEARCH_LEAK_WORDS):
        print("   検索結果で確かめられない：引用に漏えいの語がない")
        return "", []
    return text, parts


def run(path: Path, fetch=None, search=None) -> int:
    from .run import fetch_text, line_hashes
    fetch = fetch or fetch_text
    data = load_json(path, {})
    services = common.load_services()
    incidents = load_json(STATE / "incidents.json", {})
    autos = load_json(STATE / "services_auto.json", {})
    unv = load_json(STATE / "unverified.json", {})
    today = now().date()
    ok = ng = skipped = 0
    for n, item in enumerate(data.get("incidents", []), 1):
        label = item.get("company") or item.get("service_id")
        status = item.get("status")
        if status is not None and status not in ITEM_STATUSES:
            ng += 1
            print(f"{n}. 取り込まない：{label}：status は {'／'.join(sorted(ITEM_STATUSES))} のどれか")
            continue
        if not item.get("service_id"):
            item["service_id"] = match_alias(item, services)
        if status == "unverified" or not item.get("official_url"):
            unverified(unv, item, item.get("note") or "公式発表のページが見つからない", today)
            official.add_pending(item.get("company") or label, aliases=item.get("aliases"), title=item.get("title") or "",
                                 press_urls=item.get("press_urls"), reason="press_only")
            skipped += 1
            print(f"{n}. 確かめられない（利用者には出さない）：{label}")
            continue
        sid, domains, problems = check(item, services)
        if problems:
            ng += 1
            print(f"{n}. 取り込まない：{label}：" + "・".join(problems))
            continue
        method, cited, text = verify.METHOD_DIRECT, [], ""
        if item.get("operator_check"):
            # 運営者が公式ページの本文で確かめた内容：引用と確認日を証拠に残す（公式ページを読みに行かない）
            op_problems = check_operator(item, domains)
            if op_problems:
                ng += 1
                print(f"{n}. 取り込まない：{label}：" + "・".join(op_problems))
                continue
            op = item["operator_check"]
            method = verify.METHOD_OPERATOR
            cited = [{"url": item["official_url"], "text": q, "checked_on": op["checked_on"]} for q in op["quotes"]]
            text = "\n".join(op["quotes"])
            print(f"{n}. 運営者の確認（{op['checked_on']}）：根拠の引用 {len(cited)}か所")
        else:
            try:
                text = fetch(item["official_url"])
            except Exception as e:
                text = ""
                print(f"{n}. 公式ページを読めなかった：{e}")
        if method != verify.METHOD_OPERATOR and len(flat(text)) < 50:
            # 直接読めない（403・429・中身が空など）：検索結果に含まれる公式ページの本文の一部で確かめる
            text, cited = (search or search_evidence)(item, domains)
            method = verify.METHOD_SEARCH
            if cited:
                print(f"{n}. 検索結果で確認：公式ページの本文の一部 {len(cited)}か所（{cited[0]['url']}）")
        if len(flat(text)) < 50:
            unverified(unv, item, "公式ページを読めなかった（検索結果でも確かめられない）", today)
            official.add_pending(item.get("company") or label, aliases=item.get("aliases"), title=item.get("title") or "",
                                 reason="search_none", first_seen=(item.get("announced_at") or today.isoformat()) + "T09:00:00+09:00")
            skipped += 1
            print(f"{n}. 確かめられない（公式ページを読めない・利用者には出さない）：{label}")
            continue
        # 運営者の確認は運営者が確かめた内容に従う（金額は check_operator で引用と照合済み）。それ以外は公式ページの本文で照合する
        dropped = [] if method == verify.METHOD_OPERATOR else check_on_page(item, text)
        if not sid:
            sid = ("imp-" + re.sub(r"[^a-z0-9]+", "-", verify.registrable_domain(item["official_url"])).strip("-"))[:40]
            if sid not in services:
                autos[sid] = {"name": item.get("service_name") or item["company"], "domains": domains,
                              "keywords": [item["company"], *(item.get("aliases") or [])], "aliases": item.get("aliases") or [],
                              "operator": item.get("company"), "category": "その他", "auto_added": False,
                              "added_at": today.isoformat(), "evidence_url": item["official_url"], "added_by": "import"}
                services[sid] = autos[sid]
        rec = to_record(item, sid, text)
        iid = f"{sid}-{sha(item['official_url'])}"
        inc = incidents.get(iid) or {"id": iid, "service_id": sid, "url": item["official_url"], "title": item.get("title") or "",
                                     "published": item.get("announced_at") or today.isoformat(), "attempt": 1, "errors": 0}
        inc.update(status="tracking", record=rec, imported=today.isoformat(), last_check=now().isoformat(),
                   source_hash=sha(text), lines=line_hashes(text), import_status=status, dropped=dropped,
                   verified_by=method, evidence_quotes=cited[:5])
        related = [u for u in item.get("related_urls") or [] if u != item["official_url"]]
        if related:
            inc["extra_urls"] = related[-5:]
        no = max([official.report_no(item.get("title") or "") or 0] + [official.report_no(t) or 0 for t in item.get("related_titles") or []])
        if no:
            inc["report_no"] = no
        if method == verify.METHOD_OPERATOR:
            # 運営者が取り込んだ URL の形を覚え、その会社の次の報からは自動で拾う
            for u in [item["official_url"], *related]:
                official.learn_url(u, "operator")
        official.remember_domain(item.get("company") or label, item["official_url"], "operator" if method == verify.METHOD_OPERATOR else "import")
        official.resolve_pending(item.get("company") or label, iid)
        unv.pop(sha(item.get("company") or "")[:12], None)
        rec["verified_by"] = method
        incidents[iid] = inc
        name = services[sid]["name"]
        company = item.get("company") or name
        if rec["has_compensation"]:
            free, paid = templates.free_alert(name, rec, today), templates.paid_guide(name, rec, today)
            if rec.get("application_required") is False:
                free = paid = "\n".join([f"【受付中】{name}の見舞金・補償", templates.no_application(company), f"公式発表：{rec['official_url']}"])
        else:
            free = paid = templates.flash(company, rec)
        if templates.lint(free, paid):
            print(f"{n}. 取り込まない：配信文に言い切りの語が入る")
            ng += 1
            continue
        outbound.deliver(iid, sid, free, paid, kind="alert" if rec["has_compensation"] else "flash", record=rec, silent=True,
                         published=item.get("announced_at"), announced_at=item.get("announced_at"))
        ok += 1
        note = f"・公式ページで確かめられず外した項目：{'・'.join(dropped)}" if dropped else ""
        print(f"{n}. 取り込んだ（確認：{method}）：{name}（見舞金：{rec['compensation_status']}・期限：{rec.get('deadline') or 'なし'}{note}）")
    save_json(STATE / "incidents.json", incidents)
    save_json(STATE / "services_auto.json", autos)
    save_json(STATE / "unverified.json", unv)
    print(f"== 取り込み：{ok}件・確かめられない {skipped}件・取り込まなかった {ng}件 ==")
    return 0 if ng == 0 else 1



def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file", nargs="?", default=str(common.DATA / "import" / "incidents.json"))
    return run(Path(ap.parse_args().file))


if __name__ == "__main__":
    sys.exit(main())
