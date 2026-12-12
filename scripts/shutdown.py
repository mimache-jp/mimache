"""サービス終了（Actions の shutdown から実行する。PC では動かさない）。

モードは2つ。どちらも --execute を付けなければ、結果を表示するだけで何も変えない。
  --mode wind-down（原則）：（以前の）支払いリンクが残っていれば止める → すべてのサブスクリプションを「期間の終わりで解約」にする
      → 終了日（最後の有料期間が終わる日。少なくとも30日後）を決めて Worker に知らせる → 予告のお知らせを送る。
      有料の人には期間の終わりまでお知らせを続け、無料の人には予告から30日後まで続ける。前日のお知らせは Worker が送る。
  --mode refund（続けられない場合だけ）：人ごとの返金額と合計を表示 → 未使用分を部分返金し、すぐに解約する
      → 配信を止め、返金完了のお知らせを送る。
年払いの返金は 3,000円 × 終了日の翌月以降の未使用の月数 ÷ 12（円未満切り捨て）、月払いは残りの日数分の日割り。
無料期間中の人は請求せずに解約する。

Actions のログは公開リポジトリでは誰でも見られるので、顧客IDは末尾4文字だけを表示する。
"""
from __future__ import annotations

import argparse
import math
import os
import sys
from datetime import date, datetime, timedelta, timezone

from pipeline import templates
from pipeline.common import CONFIG, env, http_post_json, worker_url
from scripts.stripe_setup import TAG, SetupError, make_client, pick_key

JST = timezone(timedelta(hours=9))
NOTICE_DAYS = 30          # 予告から終了までの最短の日数
LIVE_STATUSES = ("active", "trialing", "past_due")


# ---- 計算（テストで確かめる部分） ----

def jst_date(ts: int) -> date:
    return datetime.fromtimestamp(ts, JST).date()


def period(sub: dict) -> tuple[int, int]:
    """(期間の始まり, 期間の終わり)。新しい API では items 側にある。"""
    item = ((sub.get("items") or {}).get("data") or [{}])[0]
    start = sub.get("current_period_start") or item.get("current_period_start")
    end = sub.get("current_period_end") or item.get("current_period_end")
    return int(start or 0), int(end or 0)


def cycle(sub: dict) -> str:
    item = ((sub.get("items") or {}).get("data") or [{}])[0]
    interval = ((item.get("price") or {}).get("recurring") or {}).get("interval")
    return "annual" if interval == "year" else "monthly"


def wind_down_dates(subs: list[dict], today: date) -> tuple[date, date]:
    """(終了日, 無料の人への配信を止める日)。終了日は最後の有料期間が終わる日で、少なくとも30日後。"""
    free_stop = today + timedelta(days=NOTICE_DAYS)
    ends = [jst_date(period(s)[1]) for s in subs if s.get("status") in ("active", "past_due") and period(s)[1]]
    return max([free_stop, *ends]), free_stop


def unused_months(end: date, period_end: date) -> int:
    """終了日の翌月以降の未使用の月数（期間の終わりの月は、1日ちょうどでなければ1か月に数える）。worker/src/money.js と同じ。"""
    if not period_end > end:
        return 0
    start_y, start_m = end.year, end.month + 1
    months = (period_end.year - start_y) * 12 + (period_end.month - start_m)
    if period_end.day > 1:
        months += 1
    return max(0, min(12, months))


def annual_refund(end: date, period_end: date, price: int | None = None) -> int:
    price = CONFIG["price"]["annual"] if price is None else price
    return (price * unused_months(end, period_end)) // 12


def monthly_refund(end_ts: int, start_ts: int, end_of_period_ts: int, price: int | None = None) -> int:
    price = CONFIG["price"]["monthly"] if price is None else price
    if not (end_of_period_ts > end_ts and end_of_period_ts > start_ts):
        return 0
    day = 86400
    total = round((end_of_period_ts - start_ts) / day)
    left = math.ceil((end_of_period_ts - max(end_ts, start_ts)) / day)
    return (price * min(left, total)) // total


def mask(customer: str | None) -> str:
    return f"…{(customer or '')[-4:]}" if customer else "（なし）"


def refund_plan(subs: list[dict], end_ts: int) -> list[dict]:
    """人ごとの返金額。無料期間中は0円（請求せずに解約）。"""
    end = jst_date(end_ts)
    out = []
    for s in subs:
        if s.get("status") not in LIVE_STATUSES:
            continue
        start, pend = period(s)
        c = cycle(s)
        if s.get("status") == "trialing":
            amount = 0
        elif c == "annual":
            amount = annual_refund(end, jst_date(pend))
        else:
            amount = monthly_refund(end_ts, start, pend)
        out.append({"sub": s["id"], "customer": s.get("customer"), "who": mask(s.get("customer")),
                    "cycle": c, "status": s["status"], "amount": amount})
    return out


# ---- Stripe と Worker ----

def list_all(call, path: str, params: dict) -> list[dict]:
    out, after = [], None
    while True:
        page = call("GET", path, {**params, "limit": 100, **({"starting_after": after} if after else {})})
        out += page["data"]
        if not page.get("has_more") or not page["data"]:
            return out
        after = page["data"][-1]["id"]


def live_subs(call) -> list[dict]:
    return [s for s in list_all(call, "/subscriptions", {"status": "all"}) if s.get("status") in LIVE_STATUSES]


def stop_links(call) -> int:
    n = 0
    for link in list_all(call, "/payment_links", {"active": True}):
        if (link.get("metadata") or {}).get(TAG):
            call("POST", f"/payment_links/{link['id']}", {"active": False})
            n += 1
    return n


def refund_one(call, row: dict) -> str:
    """その人の支払いから返金する。同じサブスクリプションに返金済みなら、もう一度は返金しない。"""
    if row["amount"] <= 0:
        return "返金なし"
    for ch in list_all(call, "/charges", {"customer": row["customer"]}):
        if ch.get("status") != "succeeded" or not ch.get("paid"):
            continue
        refunds = call("GET", "/refunds", {"charge": ch["id"], "limit": 100})["data"]
        if any((r.get("metadata") or {}).get("mimache_sub") == row["sub"] for r in refunds):
            return "返金済み"
        if ch["amount"] - ch.get("amount_refunded", 0) >= row["amount"]:
            call("POST", "/refunds", {"charge": ch["id"], "amount": row["amount"], "reason": "requested_by_customer",
                                      "metadata": {"mimache_sub": row["sub"], TAG: "shutdown"}})
            return "返金しました"
    raise SetupError(f"{row['who']} の返金に使える支払いが見つかりません（Stripe の画面で確認してください）")


def worker(path: str, body: dict) -> dict:
    token = env("DELIVER_TOKEN")
    if not token:
        raise SetupError("DELIVER_TOKEN がありません")
    return http_post_json(worker_url() + path, body, headers={"Authorization": f"Bearer {token}"})


def run_wind_down(call, today: date, execute: bool) -> int:
    subs = live_subs(call)
    end, free_stop = wind_down_dates(subs, today)
    notice = templates.shutdown_notice(end.isoformat(), free_stop.isoformat(), CONFIG["contact_email"])
    eve = templates.shutdown_eve(end.isoformat(), CONFIG["contact_email"])
    if templates.lint(notice, eve):
        print(f"お知らせに禁止語があります：{templates.lint(notice, eve)}")
        return 1
    annual = sum(1 for s in subs if cycle(s) == "annual" and s["status"] != "trialing")
    print(f"有料・無料期間中のサブスクリプション：{len(subs)}件（年払い {annual}件・無料期間中 {sum(1 for s in subs if s['status'] == 'trialing')}件）")
    print(f"終了日：{end}（最後の有料期間の終わり。予告から少なくとも{NOTICE_DAYS}日後）")
    print(f"無料の人へのお知らせを止める日：{free_stop}")
    print("---- 予告のお知らせ ----\n" + notice + "\n---- 前日のお知らせ（Worker が送る）----\n" + eve + "\n----")
    if not execute:
        print("確認だけです。何も変えていません（実行するときは execute をオンにしてもう一度）")
        return 0
    print(f"支払いリンクを止めました：{stop_links(call)}件")
    for s in subs:
        if not s.get("cancel_at_period_end"):
            call("POST", f"/subscriptions/{s['id']}", {"cancel_at_period_end": True})
    print(f"すべてのサブスクリプションを期間の終わりで解約に設定しました：{len(subs)}件")
    print("Worker：", worker("/api/shutdown", {"end_date": end.isoformat(), "free_stop": free_stop.isoformat(), "eve_text": eve, "mode": "wind_down"}))
    print("予告のお知らせ：", worker("/api/broadcast", {"text": notice, "audience": "all", "kind": "notice", "once_key": f"shutdown_notice:{end}"}))
    return 0


def run_refund(call, now_ts: int, execute: bool) -> int:
    rows = refund_plan(live_subs(call), now_ts)
    text = templates.refund_done(CONFIG["contact_email"])
    if templates.lint(text):
        print(f"お知らせに禁止語があります：{templates.lint(text)}")
        return 1
    total = sum(r["amount"] for r in rows)
    print(f"対象：{len(rows)}件　返金の合計：{total:,}円（決済手数料は戻りません）")
    for r in rows:
        print(f"  {r['who']}  {'年払い' if r['cycle'] == 'annual' else '月払い'}  {r['status']}  {r['amount']:,}円")
    print("---- 返金完了のお知らせ ----\n" + text + "\n----")
    if not execute:
        print("確認だけです。何も変えていません（実行するときは execute をオンにしてもう一度）")
        return 0
    print(f"支払いリンクを止めました：{stop_links(call)}件")
    for r in rows:
        result = refund_one(call, r)
        call("DELETE", f"/subscriptions/{r['sub']}")  # すぐに解約（日割りの請求はしない）
        print(f"  {r['who']}：{result}・解約しました")
    today = jst_date(now_ts).isoformat()
    print("Worker：", worker("/api/shutdown", {"end_date": today, "mode": "refund"}))
    print("返金完了のお知らせ：", worker("/api/broadcast", {"text": text, "audience": "all", "kind": "notice", "once_key": f"refund_done:{today}"}))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["wind-down", "refund"], required=True)
    ap.add_argument("--stripe", choices=["test", "live"], default=None, help="省略時は config/public.json の stripe.active")
    ap.add_argument("--execute", action="store_true", help="付けないときは表示だけ")
    a = ap.parse_args(argv)
    stripe_mode = a.stripe or CONFIG["stripe"]["active"]
    try:
        call = make_client(pick_key(stripe_mode, dict(os.environ)))
        now = datetime.now(JST)
        print(f"Stripe：{stripe_mode}　モード：{a.mode}　{'本番実行' if a.execute else '確認だけ（dry-run）'}")
        if a.mode == "wind-down":
            return run_wind_down(call, now.date(), a.execute)
        return run_refund(call, int(now.timestamp()), a.execute)
    except SetupError as e:
        print(e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
