"""30分ごとに GitHub Actions から呼ばれる本体（tracking-design.md）。

① 発見（手がかり）→ ② 確認（公式ページ）→ ③ 読み取り（項目と根拠）→ ④ 追跡（事案ごとの見張り）→ ⑥ 届け方
配信の判断は verify.py、配信文は templates.py、誰に届けるか（登録・プラン・1日1通）は Worker が決める。
"""
from __future__ import annotations

import sys
import traceback
from datetime import date, datetime, timedelta

from . import ai, archive, candidates, common, coverage, extract, official, outbound, review, stops, templates, verify
from .collect import Polite, collect
from .common import ROOT, STATE, html_to_text, load_json, log_event, now, save_json, sha
from .confirm import confirm, core_name
from .discover import discover

REMIND_DAYS = (7, 1)   # みまもりプラン
FREE_REMIND_DAY = 3    # 無料版（1回だけ）
HOT_DAYS = 30
NORMAL_DAYS = 180
INTERVAL = {"hot": timedelta(minutes=25), "normal": timedelta(hours=24), "cold": timedelta(days=7)}
BIG_COUNT = 100_000    # 登録していない人にも速報を送る公表件数
# 新しい見舞金・申請開始の可能性がある語（AI の上限に達していても、これがあれば読む）
URGENT_WORDS = ["見舞金", "お詫びの品", "おわびの品", "補償", "賠償", "返金", "QUOカード", "クオカード", "ポイント", "ギフト",
                "申請", "受付", "お申し込み", "お申込み"]
MAX_LINES = 400
# 追跡中のページで増えた文にこの言葉がなければ AI を使わない（next-batch.md 追加 D の3）
MONEY_WORDS = ["見舞金", "補償", "お詫び", "おわび", "ポイント", "円", "申請", "期限", "対象"]
# 確認できなかったお金に関わる項目を読み直す時刻（D の4。ほかにページが変わったときも読み直す）
MONEY_RETRY = [timedelta(hours=1), timedelta(hours=2), timedelta(hours=6)]   # 1時間後に読めなければ運営者の確認待ちにする（review.money_open）
_polite: Polite | None = None


def polite() -> Polite:
    global _polite
    if _polite is None:
        _polite = Polite()
    return _polite


def fetch_text(url: str) -> str:
    res = polite().fetch(url)
    if res.get("pdf"):
        return res.get("text", "")
    text, _ = html_to_text(res.get("text", ""))
    return text


def lines_of(text: str) -> list[str]:
    return [l.strip() for l in text.splitlines() if len(l.strip()) >= 4]


def line_hashes(text: str) -> list[str]:
    return [sha(l)[:12] for l in lines_of(text)][:MAX_LINES]


def added_lines(text: str, old: list[str]) -> list[str]:
    old = set(old or [])
    out = []
    for l in lines_of(text):
        if sha(l)[:12] not in old and l not in out:
            out.append(l)
    return out


def is_urgent(text: str) -> bool:
    return any(w in text for w in URGENT_WORDS)


def company_of(inc: dict, rec: dict, services: dict) -> str:
    return rec.get("company") or services[inc["service_id"]]["name"]


def next_day(t: datetime) -> str:
    return (t + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0).isoformat()


# ---- ③ 読み取り（next-batch.md 追加 D の3・4） ----

def rule_record(inc: dict) -> dict:
    """AI を使わない記録（費用の上限に達したとき）。公式リンクだけで、漏えいは「可能性」の言い方にする。"""
    rec = {"official_url": inc["url"], "service_id": inc["service_id"], "unknown": [], "evidence": {},
           "leak_certainty": "不明", "service_names": [], "leaked_items": [], "affected_count": None}
    return verify.facts_only(rec)


def schedule_money_retry(inc: dict, t: datetime) -> None:
    inc["money_pending"] = True
    inc.setdefault("money_since", t.isoformat())
    inc["money_retry"] = [(t + d).isoformat() for d in MONEY_RETRY]


def read_and_judge(inc: dict, text: str, allowed: list[str], call=None) -> dict:
    call = call or ai.call
    raw = extract.read(text, inc["url"], call=call)
    try:
        chk = extract.check(text, inc["url"], call=call)
    except ai.OverBudget:
        chk = None
    published = date.fromisoformat(inc.get("published") or now().date().isoformat())
    return verify.judge(raw, chk, text, inc["service_id"], inc["url"], allowed, published)


def evidence_of(inc: dict, rec: dict) -> dict:
    """証拠（A の8）：根拠にした公式ページの URL・取得日時・ページのハッシュ・根拠の文。D1 にだけ置く。"""
    ev = {k: v for k, v in (rec.get("evidence") or {}).items() if v}
    return {"url": inc["url"], "fetched_at": inc.get("fetched_at") or now().isoformat(), "page_hash": inc.get("source_hash", ""),
            "quotes": ev, "money_ok": not rec.get("money_pending")}


def deliver(inc: dict, kind: str, free: str, paid: str, rec: dict | None = None, **extra) -> None:
    if templates.lint(free, paid, extra.get("ask_text", ""), extra.get("answer_text", "")):
        log_event("lint_blocked", incident=inc["id"], message_kind=kind)
        return
    if rec is not None:
        extra.setdefault("evidence", evidence_of(inc, rec))
    extra.setdefault("service_ids", inc.get("service_ids") or [inc["service_id"]])
    if kind in ("followup_correction", "correction") and inc.get("parent_id"):
        extra.setdefault("prior_ids", [inc["parent_id"]])   # 訂正は、前の事案のお知らせを受け取った人にも送る
    if inc.get("published"):
        extra.setdefault("published", inc["published"])
    if inc.get("noticed_at"):
        extra.setdefault("noticed_at", inc["noticed_at"])
    if rec and rec.get("announced_at"):
        extra.setdefault("announced_at", rec["announced_at"])
    outbound.deliver(inc["id"], inc["service_id"], free, paid, kind=kind, record=rec, **extra)
    inc.setdefault("sent_kinds", []).append(kind)


def touch(inc: dict) -> None:
    """ページは変わったが、お金に関わる言葉が増えていない：「受付中」の更新日だけ変える（だれにも送らない）。"""
    try:
        outbound.deliver(inc["id"], inc["service_id"], "", "", kind="touch", silent=True)
    except Exception as e:
        log_event("touch_error", incident=inc["id"], error=str(e)[:200])


def same_company(sid: str, services: dict) -> list[str]:
    """自動で足した会社（auto_added）・取り込みで足した会社（added_by import）と同じ公式ドメインの、運営者が確かめた会社
    （data/services.json）。あとから services.json に入れた会社を登録した人にも、その事案が出るようにする。"""
    me = services.get(sid, {})
    if not (me.get("auto_added") or me.get("added_by") == "import"):
        return []
    mine = set(me.get("domains") or [])
    return [o for o, s in services.items()
            if o != sid and not s.get("auto_added") and s.get("added_by") != "import" and mine & set(s.get("domains") or [])]


def relink(inc: dict, services: dict) -> None:
    """事案のサービスに、同じ会社の services.json の会社が増えていたら、D1 でもひもづける（だれにも送らない）。"""
    want = list(dict.fromkeys((inc.get("service_ids") or [inc["service_id"]]) + same_company(inc["service_id"], services)))
    if want == (inc.get("service_ids") or [inc["service_id"]]):
        return
    try:
        outbound.deliver(inc["id"], inc["service_id"], "", "", kind="link", silent=True, service_ids=want)
        inc["service_ids"] = want
    except Exception as e:
        log_event("relink_error", incident=inc["id"], error=str(e)[:200])


def related_services(inc: dict, rec: dict, services: dict) -> list[str]:
    """同じグループのブランドで、発表文にそのブランド名が出てくるもの（親会社の名前で出た発表も届けるため。A の2）。"""
    sid = inc["service_id"]
    out = [sid] + same_company(sid, services)
    me = services.get(sid, {})
    group = me.get("group")
    if not group:
        return out
    names = " ".join(rec.get("service_names") or []) + " " + (inc.get("title") or "")
    for other, s in services.items():
        if other == sid or s.get("group") != group:
            continue
        if any(k and k in names for k in [s.get("name", "")] + s.get("keywords", []) + s.get("aliases", [])):
            out.append(other)
    return out


def link_vendor(inc: dict, rec: dict, incidents: dict) -> dict | None:
    """委託先・外部サービス経由の発表：その外部サービスの事案（影響先を調査中）があれば、影響先としてひもづける（A の1）。"""
    via = (rec.get("via_vendor") or "").strip()
    if not via:
        return None
    key = core_name(via)
    for other in incidents.values():
        if not other.get("vendor") or other is inc:
            continue
        vr = other.get("record") or {}
        names = [vr.get("company") or ""] + list(vr.get("service_names") or [])
        if any(len(core_name(n)) >= 2 and (core_name(n) in key or key in core_name(n)) for n in names):
            aff = other.setdefault("affected", [])
            for s in inc.get("service_ids") or [inc["service_id"]]:
                if s not in aff:
                    aff.append(s)
            inc["vendor_id"] = other["id"]
            return other
    return None


def send_flash(inc: dict, rec: dict, services: dict, source_text: str) -> None:
    """A：新しい事案の速報。登録している人にはすぐ、登録していない人には大きな事案だけ（使っているかを聞く）。
    お金に関わる項目の確認を待たずに送る（確認できていなければ「確認中」と書く）。"""
    service = services[inc["service_id"]]
    company = company_of(inc, rec, services)
    cause = templates.cause_text(source_text)
    text = templates.flash(company, rec, cause)
    if rec.get("application_required") is False and rec.get("has_compensation"):
        text += "\n" + templates.no_application(company)
    big = (rec.get("affected_count") or 0) >= BIG_COUNT or rec.get("compensation_status") == "あり"
    deliver(inc, "flash", text, text, rec, big=big,
            ask_text=templates.flash_ask(company, service["name"], rec, cause) if big else "",
            answer_text=templates.answer_using(company, rec), unsure_text=templates.answer_unsure(company, rec))
    common.bump_metric("flashed", 1)
    inc["flashed_at"] = now().isoformat()
    queue_sns(inc, rec, company, cause, leak=True)


def send_follow_up(inc: dict, rec: dict, services: dict, condition: str) -> None:
    """B：続報。条件（compensation・application・action・eligibility/correction・retraction・scam・confirmed）のときだけ。"""
    service = services[inc["service_id"]]
    company = company_of(inc, rec, services)
    today = now().date()
    free = templates.follow_up(company, service["name"], rec, condition, today, paid=False)
    paid = templates.follow_up(company, service["name"], rec, condition, today, paid=True)
    kind = {"confirmed": "followup_compensation" if rec.get("has_compensation") else "followup_eligibility",
            "retraction": "followup_correction", "action": "followup_application"}.get(condition, f"followup_{condition}")
    deliver(inc, kind, free, paid, rec)
    if kind != "followup_correction":
        queue_sns(inc, rec, company)


def queue_sns(inc: dict, rec: dict, company: str, cause: str = "", leak: bool = False) -> None:
    """SNS の自動投稿に預ける（照合を通って配信したものだけ）。速報は1回、見舞金は額が確かめられたときに1回（Worker が同じものを断る）。"""
    try:
        if leak:
            outbound.queue_sns("leak", inc["id"], templates.sns_leak(company, rec, cause))
        if rec.get("has_compensation") and not rec.get("money_pending"):
            outbound.queue_sns("money", inc["id"], templates.sns_money(company, rec))
    except Exception as e:
        log_event("sns_queue_error", incident=inc.get("id"), error=str(e)[:200])


# ---- 再発防止：過去の報と、確認済みの金額を下げる訂正 ----

PAST_REPORTS = ROOT / "data" / "past_reports.json"          # 運営が過去の報と確かめた事案（公開してよい事案IDと理由だけ）
DOWNGRADE_DECISIONS = ROOT / "data" / "downgrade_decisions.json"   # Claude（チャット側）が公式で確かめた結果：{事案ID: "send" | "discard"}
HELD_KEYS = ("compensation_status", "has_compensation", "amount_yen", "amount_text", "retracted")


def announced_day(rec: dict | None) -> str:
    v = (rec or {}).get("announced_at")
    return str(v)[:10] if v else ""


def is_past_report(inc: dict, rec: dict, incidents: dict) -> bool:
    """同じ会社で、記録済みの最新の発表日より古い発表日の公式ページ（過去の報）。発表日が読めないときは決めない。"""
    day = announced_day(rec)
    if not day:
        return False
    newest = max((announced_day(o.get("record")) for o in incidents.values()
                  if o is not inc and o.get("service_id") == inc["service_id"] and o.get("record")
                  and o.get("status") not in ("dropped", "past_report")), default="")
    return bool(newest) and day < newest


def mark_past_report(inc: dict, why: str = "") -> None:
    """過去の報：記録だけ（新しい事案・続報・訂正のきっかけにしない）。Worker の「受付中」「あなたの状況」からも外す。"""
    first = inc.get("status") != "past_report"
    inc.update(status="past_report", ended=True)
    inc.pop("held_downgrade", None)
    if first:
        log_event("past_report", incident=inc["id"], announced_at=announced_day(inc.get("record")), why=why[:100])
        if inc.get("sent_kinds"):
            try:
                outbound.past_report(inc["id"])
            except Exception as e:
                log_event("past_report_error", incident=inc["id"], error=str(e)[:200])


def apply_past_reports(incidents: dict) -> None:
    for iid, why in load_json(PAST_REPORTS, {}).items():
        if iid in incidents and incidents[iid].get("status") != "past_report":
            mark_past_report(incidents[iid], str(why))


def is_downgrade(old: dict, new: dict) -> bool:
    """確認済みの見舞金を「検討中」「なし」に戻す・金額を下げる・金額を消す・発表の撤回（見舞金ありの事案）。"""
    old = old or {}
    had = old.get("compensation_status") == "あり" or isinstance(old.get("amount_yen"), int)
    if not had:
        return False
    if new.get("retracted") and not old.get("retracted"):
        return True
    if new.get("compensation_status") in ("なし", "検討中"):
        return True
    oa, na = old.get("amount_yen"), new.get("amount_yen")
    return isinstance(oa, int) and (not isinstance(na, int) or na < oa)


def hold_if_downgrade(inc: dict, old: dict, new: dict) -> dict:
    """金額を下げる訂正は自動で送らない：読み取りは held_downgrade に預け、確認済みの金額のまま記録する。
    Claude（チャット側）が data/pending_checks.json を見て公式で確かめ、data/downgrade_decisions.json に結果を書く。"""
    if not is_downgrade(old, new):
        return new
    inc["held_downgrade"] = {"record": new, "url": inc.get("url"), "at": now().isoformat()}
    log_event("downgrade_held", incident=inc["id"])
    try:
        outbound.notify_operator(f"【みまチェ】確認待ち：{inc['service_id']} の公式ページの読み取りで、確認済みの見舞金が"
                                 f"「{new.get('compensation_status') or '金額なし'}」に変わりました。誤りのおそれがあるため自動では送らず、"
                                 f"Claude の確認待ち（data/pending_checks.json）に回しました。{inc.get('url')}")
    except Exception as e:
        log_event("notify_error", error=str(e)[:200])
    return {**new, **{k: (old or {}).get(k) for k in HELD_KEYS}}


def apply_downgrade_decisions(incidents: dict, services: dict) -> None:
    """Claude が公式で確かめた結果：send は預けた読み取りで訂正を送る、discard は預けた読み取りを捨てる。"""
    for iid, what in load_json(DOWNGRADE_DECISIONS, {}).items():
        inc = incidents.get(iid)
        if not inc or not inc.get("held_downgrade") or inc["service_id"] not in services:
            continue
        # {"decision": "send|discard", "held_at": "..."}：その時に預けた読み取りにだけ効かせる（あとで別の訂正が来たら、また確かめる）。
        # 文字列だけの古い書き方は、預けた時刻を問わずに効く
        if isinstance(what, dict):
            if what.get("held_at") and what["held_at"] != inc["held_downgrade"].get("at"):
                continue
            # held_at がないときは、確かめた日（checked_at）までに預けた読み取りにだけ効かせる
            if not what.get("held_at") and what.get("checked_at") and (inc["held_downgrade"].get("at") or "")[:10] > what["checked_at"]:
                continue
            what = what.get("decision")
        if what not in ("send", "discard"):
            continue
        held = inc.pop("held_downgrade")
        if what == "send":
            rec = held["record"]
            inc["record"] = rec
            send_follow_up(inc, rec, services, "retraction" if rec.get("retracted") else "correction")
            log_event("downgrade_sent", incident=iid)
        else:
            log_event("downgrade_discarded", incident=iid)


def follow_up_conditions(old: dict, new: dict, kinds: list[str] | None = None) -> list[str]:
    """前回の読み取りと比べて、続報を送る条件を返す（tracking-design.md 6. B・next-batch.md 追加 A の5・6）。"""
    conds = []
    if new.get("retracted") and not old.get("retracted"):
        return ["retraction"]
    if new.get("has_compensation") and not old.get("has_compensation"):
        conds.append("compensation")
    elif new.get("has_compensation") and (
            (new.get("application_url") and not old.get("application_url")) or
            (new.get("application_required") and old.get("application_required") is None) or
            "application" in (kinds or [])):
        conds.append("application")
    elif new.get("user_action") and new.get("user_action") != old.get("user_action") and \
            not any(w in new["user_action"] for w in ("何もしなくて", "不要", "必要ありません")):
        conds.append("action")
    changed = [f for f in ("amount_yen", "deadline", "application_required") if old.get(f) is not None and old.get(f) != new.get(f)]
    if old.get("who_is_affected") and new.get("who_is_affected") and old["who_is_affected"] != new["who_is_affected"]:
        conds.append("eligibility")
    elif changed or (old.get("compensation_status") == "あり" and new.get("compensation_status") in ("なし", "検討中")):
        conds.append("correction")
    if new.get("scam_warning") and not old.get("scam_warning"):
        conds.append("scam")
    return conds


def process_new(inc: dict, services: dict, call=None, incidents: dict | None = None) -> None:
    """新しい事案を読み取り、速報を送る（お金に関わる項目の確認は待たない）。"""
    service = services[inc["service_id"]]
    text = first_text(inc)
    t = now()
    inc["source_hash"], inc["lines"], inc["fetched_at"] = sha(text), line_hashes(text), t.isoformat()
    try:
        d = read_and_judge(inc, text, service["domains"], call=call)
    except ai.OverBudget:
        d = {"action": "send", "record": rule_record(inc), "money_ok": False, "mismatch": ["budget"]}
    action = d["action"]
    log_event("decision", incident=inc["id"], action=action, money_ok=d.get("money_ok"), mismatch=d.get("mismatch"))
    if action == "drop":
        inc["status"] = "dropped"
        return
    rec = d["record"]
    if not d.get("money_ok"):
        schedule_money_retry(inc, t)
    else:
        inc["money_pending"] = False
    parent = inc.get("parent")
    inc.update(record=rec, last_check=t.isoformat(), status="tracking")
    if incidents is not None and is_past_report(inc, rec, incidents):
        mark_past_report(inc, "記録済みの最新の発表より古い発表日")   # 過去の報：新しい事案・続報・訂正のきっかけにしない
        return
    if rec.get("is_vendor"):
        # 委託先・外部サービスの発表：影響先を調査中として熱い状態で見張る。委託先の名前だけでは知らせない
        inc.update(vendor=True, affected=inc.get("affected", []))
        log_event("vendor_incident", incident=inc["id"])
        return
    inc["service_ids"] = related_services(inc, rec, services)
    if incidents is not None:
        link_vendor(inc, rec, incidents)
    if parent:
        # 同じ会社の続きの発表：速報ではなく、前の事案と比べた続報だけ
        rec = hold_if_downgrade(inc, parent.get("record") or {}, rec)
        inc["record"] = rec
        for cond in follow_up_conditions(parent.get("record") or {}, rec):
            send_follow_up(inc, rec, services, cond)
    else:
        send_flash(inc, rec, services, text)
    if not inc.get("vendor") and (rec.get("has_compensation") or inc.get("sent_kinds")):
        archive.write_incident(inc, service["name"])        # 検索からの入口：速報を送った事案はすべてページにする


# ---- ④ 追跡 ----

def tier(inc: dict, today: date) -> str:
    rec = inc.get("record") or {}
    dl = rec.get("deadline")
    if inc.get("ended") or (dl and dl < today.isoformat()):
        return "ended"
    if inc.get("vendor") or inc.get("money_pending"):
        return "hot"                                    # 影響先を調査中・確認中の項目がある
    if rec.get("compensation_status") == "検討中":
        return "hot"                                    # 検討中は決まるまで hot
    if rec.get("has_compensation") and rec.get("application_required") and dl:
        return "hot"                                    # 申請受付中
    age = (today - date.fromisoformat(inc.get("published") or today.isoformat())).days
    if age <= HOT_DAYS:
        return "hot"
    if age <= NORMAL_DAYS:
        return "normal"
    return "cold"


def watch_urls(inc: dict, services: dict) -> list[str]:
    """事案ごとの見張り先：最初の発表・専用ページ（申請ページなど、公式ドメインのものだけ）。
    会社のお知らせ一覧は collect が読み、新しい発表は同じ会社の事案の続きとして扱う。"""
    urls = [inc["url"], *[u for u in inc.get("extra_urls") or [] if verify.domain_ok(u, services[inc["service_id"]]["domains"])]]
    app = (inc.get("record") or {}).get("application_url")
    if app and verify.domain_ok(app, services[inc["service_id"]]["domains"]) and app not in urls:
        urls.append(app)
    return urls


def fetch_all(inc: dict, services: dict) -> str:
    """見張り先（最初の発表＋専用ページ）をつないだ文。読み取りの根拠もこの中で確かめる。"""
    return "\n".join(fetch_text(u) for u in watch_urls(inc, services))


def first_text(inc: dict) -> str:
    """新しい事案の本文。直接読めないとき（403・JavaScript 表示など）は、確かめたときの検索結果の引用を使う。"""
    try:
        text = fetch_text(inc["url"])
    except Exception:
        if inc.get("evidence_text"):
            return inc["evidence_text"]
        raise
    if official.flat_len(text) < official.MIN_CHARS and inc.get("evidence_text"):
        return inc["evidence_text"]
    return text


FOLLOW_EVERY = timedelta(hours=2)


def follow_reports(inc: dict, services: dict, t: datetime) -> None:
    """「第◯報」の事案は、同じお知らせ一覧を2時間に1回見て、新しい報が出たら見張り先に足す（次の取得で読み直される）。"""
    if not (inc.get("report_no") or official.report_no(inc.get("title") or "")):
        return
    if inc.get("lists_checked", "") > (t - FOLLOW_EVERY).isoformat():
        return
    inc["lists_checked"] = t.isoformat()
    try:
        if official.add_reports(inc, official.new_reports(polite(), inc, services)):
            inc["source_hash"] = None            # 足した報の本文を次の取得で読み直す
    except Exception as e:
        log_event("follow_reports_error", incident=inc["id"], error=str(e)[:200])


def money_words_added(lines: list[str]) -> bool:
    joined = "".join(lines)
    return any(w in joined for w in MONEY_WORDS)


def recheck_money(inc: dict, services: dict, t: datetime, text: str | None = None, call=None) -> None:
    """確認できなかったお金に関わる項目を、ページ全体からもう一度読む（30分後・2時間後・6時間後・ページが変わったとき）。"""
    service = services[inc["service_id"]]
    text = text if text is not None else fetch_all(inc, services)
    try:
        d = read_and_judge(inc, text, service["domains"], call=call)
    except ai.OverBudget:
        return
    if d["action"] != "send" or not d.get("money_ok"):
        log_event("money_still_pending", incident=inc["id"], mismatch=d.get("mismatch"))
        return
    old = inc.get("record") or {}
    new = keep_operator_money(inc, d["record"])
    held = is_downgrade(old, new)
    new = hold_if_downgrade(inc, old, new)
    inc.update(record=new, money_pending=False, money_retry=[])
    inc.pop("money_since", None)
    log_event("money_confirmed", incident=inc["id"])
    if new.get("compensation_status") in ("あり", "なし", "検討中") and (inc.get("sent_kinds") or inc.get("imported")) and not held:
        send_follow_up(inc, new, services, "confirmed")
    if new.get("has_compensation"):
        archive.write_incident(inc, service["name"])
    for cond in follow_up_conditions(old, new):
        if cond not in ("compensation", "application"):
            send_follow_up(inc, new, services, cond)


def watch(inc: dict, services: dict, t: datetime, call=None) -> None:
    """見張り：ページが変わっていなければ AI を使わない。変わっていても、お金に関わる言葉が増えていなければ AI を使わず
    「受付中」の更新日だけ変える。増えていれば、変わった部分だけを読み直す（next-batch.md 追加 D の3）。"""
    call = call or ai.call
    inc["last_check"] = t.isoformat()
    follow_reports(inc, services, t)
    try:
        text = fetch_all(inc, services)
    except Exception as e:
        if inc.get("verified_by") in (verify.METHOD_SEARCH, verify.METHOD_OPERATOR, verify.METHOD_CLAUDE):
            # 公式ページを直接読めない事案（検索結果・運営者の確認で確かめたもの）：失敗として数えず、一覧の見張りで続報を拾う
            inc["unreadable"] = official.fetch_reason(e)
            return
        raise
    h = sha(text)
    due_money = inc.get("money_pending") and any(x <= t.isoformat() for x in inc.get("money_retry") or [])
    if h == inc.get("source_hash"):
        if due_money:
            inc["money_retry"] = [x for x in inc["money_retry"] if x > t.isoformat()]
            recheck_money(inc, services, t, text, call)
        return
    new_lines = added_lines(text, inc.get("lines"))
    inc["source_hash"], inc["lines"], inc["fetched_at"] = h, line_hashes(text), t.isoformat()
    if not new_lines:
        return                                          # 行が減っただけ・並びが変わっただけ
    if inc.get("money_pending"):
        recheck_money(inc, services, t, text, call)     # 確認中の項目は、ページが変わったら読み直す
    if not money_words_added(new_lines):
        inc["page_updated"] = t.isoformat()
        touch(inc)
        return
    try:
        judged = extract.judge_change(new_lines, inc.get("record") or {}, call=call)
    except ai.OverBudget:
        touch(inc)
        return
    except Exception as e:
        log_event("change_judge_error", incident=inc["id"], error=str(e)[:200])
        return
    if not judged.get("meaningful"):
        touch(inc)
        return
    kinds = judged.get("kinds") or []
    urgent = bool({"compensation", "application", "retraction"} & set(kinds))
    if inc.get("tier") == "cold" and not urgent:
        submit_batch(inc, text, new_lines)
        return
    reread(inc, text, new_lines, services, kinds, call)


def reread(inc: dict, text: str, new_lines: list[str], services: dict, kinds: list[str], call=None) -> None:
    """変わった部分だけを標準モデルで読み、お金に関わる項目は小さいモデルの読み取りと照らす。"""
    call = call or ai.call
    service = services[inc["service_id"]]
    diff = "\n".join(new_lines)
    try:
        raw = extract.read_diff(new_lines, inc["url"], call=call)
        chk = extract.check(diff, inc["url"], call=call)
    except ai.OverBudget:
        inc["money_pending"] = True
        return
    published = date.fromisoformat(inc.get("published") or now().date().isoformat())
    d = verify.judge(raw, chk, text, inc["service_id"], inc["url"], service["domains"], published)
    log_event("watch_changed", incident=inc["id"], action=d["action"], kinds=kinds, money_ok=d.get("money_ok"))
    if d["action"] != "send":
        return
    apply_new_record(inc, verify.merge(inc.get("record") or {}, d["record"]), services, kinds)
    if not d.get("money_ok"):
        schedule_money_retry(inc, now())


OPERATOR_MONEY = ("compensation_status", "has_compensation", "amount_yen", "amount_text", "deadline", "application_required", "eligibility", "user_action")


def keep_operator_money(inc: dict, new: dict) -> dict:
    """運営者が確かめた金額などは、読み直しで読めなかった（空・不明）ときに残す（読めないだけで「訂正」を送らない）。"""
    if not inc.get("operator_checked"):
        return new
    old = inc.get("record") or {}
    keep = {k: old[k] for k in OPERATOR_MONEY if old.get(k) not in (None, "", "不明") and new.get(k) in (None, "", "不明")}
    return {**new, **keep}


def apply_new_record(inc: dict, new: dict, services: dict, kinds: list[str] | None = None) -> None:
    old = inc.get("record") or {}
    new = keep_operator_money(inc, new)
    new = hold_if_downgrade(inc, old, new)
    conds = follow_up_conditions(old, new, kinds)
    inc["record"] = new
    if any(w in "".join(new.get("steps") or []) for w in ("受付を終了", "受付は終了")):
        inc["ended"] = True
    if inc.get("vendor"):
        return                                          # 委託先の事案そのものは知らせない
    for cond in conds:
        send_follow_up(inc, new, services, cond)
    if new.get("has_compensation"):
        archive.write_incident(inc, services[inc["service_id"]]["name"])


def submit_batch(inc: dict, text: str, new_lines: list[str]) -> None:
    key = sha(inc["id"])[:20]
    diff = "\n".join(new_lines)
    reqs = [{"custom_id": f"{key}-r", "params": extract.request(extract.INSTRUCT_DIFF, diff, inc["url"])},
            {"custom_id": f"{key}-c", "params": ai.build(ai.SMALL, extract.CHECK_SYSTEM,
                                                         extract.user_text("次の公式発表を読んでください。", diff, inc["url"]),
                                                         max_tokens=200, schema=extract.CHECK_SCHEMA)}]
    try:
        inc["batch"] = {"id": ai.batch_submit(reqs), "hash": sha(text), "at": now().isoformat()}
    except Exception as e:
        log_event("batch_error", incident=inc["id"], error=str(e)[:200])


def collect_batch(inc: dict, services: dict) -> None:
    b = inc["batch"]
    try:
        out = ai.batch_results(b["id"])
    except Exception as e:
        log_event("batch_error", incident=inc["id"], error=str(e)[:200])
        return
    if out is None:
        return
    del inc["batch"]
    key = sha(inc["id"])[:20]
    mr, mc = out.get(f"{key}-r"), out.get(f"{key}-c")
    if not mr:
        return
    text = fetch_all(inc, services)
    if sha(text) != b["hash"]:
        return                                          # 読み取りの間にページが変わった：次の見張りで読み直す
    service = services[inc["service_id"]]
    d = verify.judge(ai.json_of(mr), ai.json_of(mc) if mc else None, text, inc["service_id"], inc["url"],
                     service["domains"], date.fromisoformat(inc["published"]))
    if d["action"] == "send":
        apply_new_record(inc, verify.merge(inc.get("record") or {}, d["record"]), services)
        if not d.get("money_ok"):
            schedule_money_retry(inc, now())


def remind(inc: dict, services: dict) -> None:
    """B-3：申請期限が近い（無料は3日前に1回、有料は7日前と前日）。申請が要らない事案には送らない。"""
    rec = inc.get("record") or {}
    if not rec.get("has_compensation") or rec.get("application_required") is False:
        return
    left = templates.days_left(rec.get("deadline"), now().date())
    if left is None:
        return
    name = services[inc["service_id"]]["name"]
    done = inc.setdefault("reminded", [])
    for d in REMIND_DAYS:
        if left == d and d not in done:
            outbound.deliver(inc["id"], inc["service_id"], "", templates.reminder(name, rec, left),
                             kind="reminder_eve" if d == 1 else "reminder", record=rec)
            done.append(d)
    if left == FREE_REMIND_DAY and "free" not in done:
        outbound.deliver(inc["id"], inc["service_id"], templates.free_reminder(name, rec, left), "",
                         kind="reminder_free", record=rec)
        done.append("free")


def send_lawsuit(inc: dict, services: dict) -> None:
    """集団訴訟・原告募集：弁護団・法律事務所（または裁判所）の公式ページの事実だけを、そのサービスを登録している人へ。"""
    name = services[inc["service_id"]]["name"]
    msg = templates.lawsuit(name, inc.get("group") or "弁護団", inc["url"], inc.get("terms"))
    deliver(inc, "followup_lawsuit", "", msg, None)
    inc.update(status="lawsuit_sent", ended=True)


def attach_parent(inc: dict, incidents: dict, today: date) -> None:
    """同じ会社の、追跡中の事案があれば、その続きの発表として扱う。"""
    for other in incidents.values():
        if other is inc or other["service_id"] != inc["service_id"] or not other.get("record"):
            continue
        if tier(other, today) != "ended" and other["id"] != inc["id"]:
            inc["parent_id"] = other["id"]
            return


def print_summary(incidents: dict, services: dict, t: datetime) -> None:
    """Actions のログに出す一覧（公式発表の事実だけ。利用者の情報や人数は出さない）。"""
    since = (t.date() - timedelta(days=30)).isoformat()
    recent = [i for i in incidents.values() if i.get("published", "") >= since]
    print(f"== 追跡中の事案（30日以内に見つけたもの {len(recent)}件） ==")
    for i in sorted(recent, key=lambda x: x.get("published", ""), reverse=True)[:40]:
        rec = i.get("record") or {}
        name = services.get(i["service_id"], {}).get("name", i["service_id"])
        facts = [f"見舞金：{rec.get('compensation_status', '未読')}"]
        if rec.get("affected_count"):
            facts.append(f"件数：{rec['affected_count']:,}")
        if rec.get("deadline"):
            facts.append(f"期限：{rec['deadline']}")
        print(f"- {name}［{i.get('status')}・{i.get('tier') or tier(i, t.date()) if rec else '-'}］{'・'.join(facts)} {i['url']}")
    autos = load_json(STATE / "services_auto.json", {})
    print(f"== 自動で追加した会社 {len(autos)}社 ==")
    for sid, s in autos.items():
        print(f"- {s.get('name')}（{'・'.join(s.get('domains', []))}・{s.get('added_at')}） 根拠：{s.get('evidence_url')}")


def main() -> int:
    services = common.load_services()
    incidents = load_json(STATE / "incidents.json", {})
    p = polite()
    try:
        apply_past_reports(incidents)                 # 運営が過去の報と確かめた事案（data/past_reports.json）
        apply_downgrade_decisions(incidents, services)   # Claude が確かめた「金額を下げる訂正」（data/downgrade_decisions.json）
    except Exception as e:
        log_event("error", stage="guards", error=str(e)[:300])
    try:
        discover(p)   # ① 発見：手がかりを集める（AI なし）
    except Exception as e:
        log_event("error", stage="discover", error=str(e)[:300])
        traceback.print_exc()
    t = now()
    found = 0
    for c in collect(polite=p, services=services):   # 各社の公式のお知らせ一覧（公式ページなので確認済み）
        iid = f"{c['service_id']}-{sha(c['url'])}"
        if iid in incidents:
            continue
        found += 1
        incidents[iid] = {"id": iid, "service_id": c["service_id"], "url": c["url"], "title": c["title"],
                          "published": t.date().isoformat(), "status": "pending", "attempt": 0, "errors": 0, "noticed_at": t.isoformat()}
        attach_parent(incidents[iid], incidents, t.date())
    common.bump_metric("confirmed", found)
    try:
        for iid in confirm(p, services, incidents):   # ② 確認：手がかりから公式ページを探す
            attach_parent(incidents[iid], incidents, t.date())
    except Exception as e:
        log_event("error", stage="confirm", error=str(e)[:300])
        traceback.print_exc()
    try:
        review.scan_cases(p, t)                       # 確認中の事案の報道を読む（金額・件数。検索の上限と確認待ちの条件に使う）
    except Exception as e:
        log_event("error", stage="review_scan", error=str(e)[:300])
    try:
        for iid in official.process_pending(p, services, incidents, t):   # 公式発表を確認中の事案を、決まった時刻に確かめ直す
            attach_parent(incidents[iid], incidents, t.date())
    except Exception as e:
        log_event("error", stage="pending_official", error=str(e)[:300])
        traceback.print_exc()
    try:
        coverage.weekly(t)                            # 週1回：カバー率と取りこぼし候補の再確認（A の9）
        candidates.run(p)                             # 見張り候補（利用者が入力した一覧にない名前）の公式サイト探し（A の4）
    except Exception as e:
        log_event("error", stage="candidates", error=str(e)[:300])

    for inc in incidents.values():
        if inc["service_id"] not in services:
            continue
        try:
            st = inc["status"]
            if st == "pending" or (st in ("retry", "deferred") and inc.get("retry_after", "") <= t.isoformat()):
                if inc.get("parent_id") in incidents:
                    inc["parent"] = {"record": incidents[inc["parent_id"]].get("record")}
                process_new(inc, services, incidents=incidents)
                inc.pop("parent", None)
            elif st == "lawsuit":
                send_lawsuit(inc, services)
            elif st in ("tracking", "sent", "corrected", "leak_sent", "no_compensation"):
                relink(inc, services)
                inc["status"] = "tracking"
                inc["tier"] = tier(inc, t.date())
                if inc.get("batch"):
                    collect_batch(inc, services)
                elif inc["tier"] != "ended" and inc.get("reread_after", "") <= t.isoformat():
                    last = inc.get("last_check") or "2000-01-01T00:00:00+09:00"
                    if datetime.fromisoformat(last) + INTERVAL[inc["tier"]] <= t:
                        watch(inc, services, t)
                remind(inc, services)
        except Exception as e:
            inc["errors"] = inc.get("errors", 0) + 1
            log_event("error", incident=inc["id"], error=str(e)[:300])
            traceback.print_exc()
            if inc["errors"] == 3:
                outbound.notify_operator(f"自動処理で3回続けて失敗した事案があります：{inc['id']}（自動で再試行を続けます）", quiet=True)
    try:
        review.sync(services, incidents, t)            # 運営者が決めたものを送る・知らせ直し・24時間の案内
        review.find_new(p, services, incidents, t)     # 新しい確認待ちを運営者に知らせる
    except Exception as e:
        log_event("error", stage="review", error=str(e)[:300])
        traceback.print_exc()
    save_json(STATE / "incidents.json", incidents)
    for inc in incidents.values():                    # 以前の事案もページにする（1回だけ。検索からの入口）
        if (not inc.get("page") and inc.get("sent_kinds") and inc.get("record") and not inc.get("vendor")
                and inc.get("status") in archive.SHOWN and inc["service_id"] in services):
            archive.write_incident(inc, services[inc["service_id"]]["name"])
    archive.write_index(incidents, services)
    print_summary(incidents, services, t)
    stops.report()
    s = ai.month_summary()
    print(f"== AI の使用量（今月） == {s['tokens']:,} トークン・約 {s['usd']:.2f} ドル（約 {s['yen']:,} 円） {s['by_purpose']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
