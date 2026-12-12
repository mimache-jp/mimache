"""Stripe の設定（Actions の stripe-setup から実行する。PC では動かさない）。

すでにあるものは作らない（何回実行しても同じ結果になる）。テストと本番で同じものを作れる。
  - 商品「みまもりプラン」と、価格 300円/月・3,000円/年（税込）
  - 支払いリンク2つ（14日無料・利用規約への同意必須・支払いボタン下の説明文。client_reference_id はURLで受け取る）
  - カスタマーポータル（解約を許可・解約理由を聞く）
  - Webhook（worker の /stripe/webhook）
支払いリンクとポータルのURLは config/public.json に書く。Webhook の署名シークレットは画面に出さず、
--secret-out のファイルにだけ書く（ワークフローがそれを GitHub Secrets に入れて消す）。

使い方: python -m scripts.stripe_setup --mode test [--recreate-webhook] [--secret-out PATH]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "public.json"
API = "https://api.stripe.com/v1"
TAG = "mimache"  # 作ったものの metadata に付ける印（見つけるのに使う）

EVENTS = ["checkout.session.completed", "customer.subscription.updated", "customer.subscription.deleted",
          "invoice.paid", "charge.refunded"]
CANCEL_REASONS = ["too_expensive", "missing_features", "switched_service", "unused", "customer_service",
                  "too_complex", "low_quality", "other"]
CUSTOM_TEXT = {
    "monthly": "14日間の無料期間のあと、月300円（税込）を毎月自動で請求します。無料期間中に解約すれば料金はかかりません。"
               "解約はLINEのメニューからいつでもでき、日割りの返金はなく、支払い済みの期間の終わりまで使えます。18歳以上の方が対象です。",
    "annual": "14日間の無料期間のあと、年3,000円（税込）を毎年自動で請求します。無料期間中に解約すれば料金はかかりません。"
              "解約はLINEのメニューからいつでもでき、日割りの返金はなく、支払い済みの期間の終わりまで使えます。18歳以上の方が対象です。",
}
PLANS = {"monthly": ("month", "price_monthly"), "annual": ("year", "price_annual")}


class SetupError(Exception):
    pass


def pick_key(mode: str, env: dict) -> str:
    """モードに合う鍵を選ぶ。本番とテストを取り違えないように、鍵の頭の文字で確かめる。"""
    want = "live" if mode == "live" else "test"
    cands = [env.get("STRIPE_TEST_SECRET_KEY"), env.get("STRIPE_SECRET_KEY")] if mode == "test" else [env.get("STRIPE_SECRET_KEY")]
    for k in cands:
        if k and k.split("_")[1:2] == [want]:
            return k
    raise SetupError(f"{mode} 用の Stripe の鍵がありません。scripts/secrets.ps1 で "
                     f"{'STRIPE_TEST_SECRET_KEY（sk_test_…）' if mode == 'test' else 'STRIPE_SECRET_KEY（sk_live_…）'} を入れてください。")


def flatten(params: dict, prefix: str = "") -> list[tuple[str, str]]:
    out = []
    for k, v in params.items():
        key = f"{prefix}[{k}]" if prefix else k
        if isinstance(v, dict):
            out += flatten(v, key)
        elif isinstance(v, list):
            for i, x in enumerate(v):
                out += flatten(x, f"{key}[{i}]") if isinstance(x, dict) else [(f"{key}[{i}]", str(x))]
        elif isinstance(v, bool):
            out.append((key, "true" if v else "false"))
        elif v is not None:
            out.append((key, str(v)))
    return out


def make_client(key: str):
    def call(method: str, path: str, params: dict | None = None) -> dict:
        data = urllib.parse.urlencode(flatten(params or {})).encode()
        url = f"{API}{path}"
        if method == "GET" and data:
            url, data = f"{url}?{data.decode()}", None
        req = urllib.request.Request(url, data=data if method != "GET" else None, method=method,
                                     headers={"Authorization": f"Bearer {key}", "Stripe-Version": "2025-03-31.basil"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            msg = json.loads(e.read().decode() or "{}").get("error", {}).get("message", str(e))
            if "terms of service" in msg.lower():
                msg += "\n→ Stripe の 設定 → ビジネス → 公開情報 に「利用規約のURL」を入れてから、もう一度実行してください（README の手作業）。"
            raise SetupError(f"Stripe API {method} {path}: {msg}") from None
    return call


def find(items: list[dict], kind: str) -> dict | None:
    return next((x for x in items if (x.get("metadata") or {}).get(TAG) == kind), None)


def link_consent(mode: str) -> dict:
    """支払いリンクで利用規約への同意を求める設定。

    live では必ず付ける。test（サンドボックス）は Stripe の公開情報に利用規約URLを
    入れられず、付けると作成が失敗するので付けない。plan.html の同意欄はどちらでも残る。
    """
    if mode == "live":
        return {"consent_collection": {"terms_of_service": "required"}}
    if mode == "test":
        return {}
    raise SetupError(f"不明なモードです：{mode}")


def setup(call, mode: str, worker_url: str, site: str, recreate_webhook: bool = False) -> dict:
    created = []
    # 商品
    product = find(call("GET", "/products", {"active": True, "limit": 100})["data"], "plan")
    if not product:
        product = call("POST", "/products", {"name": "みまもりプラン", "metadata": {TAG: "plan"},
                                             "description": "見舞金の受け取りガイド・期限前のお知らせ・集団訴訟の募集のお知らせ"})
        created.append("product")
    # 価格（税込）
    prices = call("GET", "/prices", {"product": product["id"], "active": True, "limit": 100})["data"]
    price_ids = {}
    for plan, (interval, _) in PLANS.items():
        amount = 300 if plan == "monthly" else 3000
        p = next((x for x in prices if (x.get("metadata") or {}).get(TAG) == plan and x.get("unit_amount") == amount), None)
        if not p:
            p = call("POST", "/prices", {"product": product["id"], "currency": "jpy", "unit_amount": amount,
                                         "recurring": {"interval": interval}, "tax_behavior": "inclusive",
                                         "metadata": {TAG: plan}})
            created.append(f"price_{plan}")
        price_ids[plan] = p["id"]
    # 支払いリンク
    links = call("GET", "/payment_links", {"active": True, "limit": 100})["data"]
    urls = {}
    for plan in PLANS:
        common = {"custom_text": {"submit": {"message": CUSTOM_TEXT[plan]}},
                  "after_completion": {"type": "hosted_confirmation",
                                       "hosted_confirmation": {"custom_message": "お申し込みありがとうございます。LINEに戻ってお使いください。"}}}
        link = find(links, plan)
        if not link:
            params = {"line_items": [{"price": price_ids[plan], "quantity": 1}],
                      "subscription_data": {"trial_period_days": 14},
                      "metadata": {TAG: plan}, **common}
            params.update(link_consent(mode))
            link = call("POST", "/payment_links", params)
            created.append(f"link_{plan}")
        else:
            call("POST", f"/payment_links/{link['id']}", common)  # 説明文を最新にそろえる
        urls[plan] = link["url"]
    # カスタマーポータル（解約を許可し、解約理由を聞く）
    portal_params = {
        "business_profile": {"privacy_policy_url": f"{site}/legal/privacy.html", "terms_of_service_url": f"{site}/legal/terms.html"},
        "features": {
            "subscription_cancel": {"enabled": True, "mode": "at_period_end",
                                    "cancellation_reason": {"enabled": True, "options": CANCEL_REASONS}},
            "payment_method_update": {"enabled": True},
            "invoice_history": {"enabled": True},
        },
        "login_page": {"enabled": True},
    }
    portal = find(call("GET", "/billing_portal/configurations", {"limit": 100})["data"], "portal")
    if not portal:
        portal = call("POST", "/billing_portal/configurations", {**portal_params, "metadata": {TAG: "portal"}})
        created.append("portal")
    else:
        portal = call("POST", f"/billing_portal/configurations/{portal['id']}", portal_params)
    # Webhook
    hook_url = f"{worker_url}/stripe/webhook"
    hooks = [h for h in call("GET", "/webhook_endpoints", {"limit": 100})["data"] if h.get("url") == hook_url]
    secret = None
    if recreate_webhook:
        for h in hooks:
            call("DELETE", f"/webhook_endpoints/{h['id']}")
        hooks = []
    if not hooks:
        h = call("POST", "/webhook_endpoints", {"url": hook_url, "enabled_events": EVENTS, "description": "みまチェ worker",
                                                "metadata": {TAG: "webhook"}})
        secret = h.get("secret")
        created.append("webhook")
    else:
        call("POST", f"/webhook_endpoints/{hooks[0]['id']}", {"enabled_events": EVENTS})
    return {"created": created, "payment_link_monthly": urls["monthly"], "payment_link_annual": urls["annual"],
            "portal_url": (portal.get("login_page") or {}).get("url") or "", "webhook_secret": secret}


def write_config(mode: str, result: dict, path: Path | None = None) -> bool:
    path = path or CONFIG_PATH
    conf = json.loads(path.read_text(encoding="utf-8"))
    new = {k: result[k] for k in ("payment_link_monthly", "payment_link_annual", "portal_url")}
    changed = conf["stripe"].get(mode) != new or conf["stripe"]["active"] != mode
    conf["stripe"][mode] = new
    conf["stripe"]["active"] = mode
    path.write_text(json.dumps(conf, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return changed


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["test", "live"], required=True)
    ap.add_argument("--recreate-webhook", action="store_true")
    ap.add_argument("--secret-out", default="")
    a = ap.parse_args(argv)
    conf = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    try:
        call = make_client(pick_key(a.mode, os.environ))
        r = setup(call, a.mode, conf["worker_url"], conf["worker_url"], a.recreate_webhook)
    except SetupError as e:
        print(f"エラー：{e}")
        return 1
    if r["webhook_secret"]:
        if not a.secret_out:
            print("エラー：Webhook を作りましたが、署名シークレットの保存先がありません。--recreate-webhook でやり直してください。")
            return 1
        Path(a.secret_out).write_text(r["webhook_secret"], encoding="utf-8")
    changed = write_config(a.mode, r)
    print(f"モード：{a.mode}")
    print("新しく作ったもの：" + ("、".join(r["created"]) or "なし（すべて作成済み）"))
    print(f"月払いのリンク：{r['payment_link_monthly']}")
    print(f"年払いのリンク：{r['payment_link_annual']}")
    print(f"ポータル：{r['portal_url']}")
    print("Webhook の署名シークレット：" + ("新しく作成（GitHub Secrets に保存します）" if r["webhook_secret"] else "作成済みのものを使う"))
    print("config/public.json：" + ("更新" if changed else "変更なし"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
