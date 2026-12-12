// みまもりプランの解約・お支払い方法の変更：Stripe のカスタマーポータルを、ログインなしで開く
// LIFF の ID トークンで本人を確かめ、その LINE ユーザーの Stripe 顧客IDで billing portal session を作って URL を返す。
// 鍵は test / live でモードに合うものだけを使う（checkout.js の stripeSecret）。契約のない人には作らない。
import { json, logEvent, verifyIdToken } from "./util.js";
import { config, stripeConf } from "./config.js";
import { stripeMode, stripeSecret } from "./checkout.js";
import { STRIPE_API_VERSION } from "./stripe.js";

export const NO_CONTRACT = "みまもりプランの契約がありません。";

export function portalParams(customer, configuration) {
  const p = { customer, return_url: `${config.worker_url}/portal/return.html`, locale: "ja" };
  if (configuration) p.configuration = configuration;  // stripe-setup で作った設定（解約理由を聞く・期間の終わりで解約）
  return p;
}

export async function createPortal(req, env) {
  let b = {};
  try { b = await req.json(); } catch { /* 下で 401 */ }
  const uid = await verifyIdToken(env, b.idToken);
  if (!uid) return json({ error: "invalid token", message: "LINE の中で開いてください（メニューの「解約」から開けます）。" }, 401);
  const u = await env.DB.prepare("SELECT plan, stripe_customer FROM users WHERE user_id = ?").bind(uid).first();
  if (!u || u.plan !== "paid" || !u.stripe_customer) return json({ error: "no contract", message: NO_CONTRACT }, 404);
  const key = stripeSecret(env, stripeMode());
  if (!key) return json({ error: "not ready", message: `いまは手続きの画面を開けません。お問い合わせ：${config.contact_email}` }, 503);
  const r = await fetch("https://api.stripe.com/v1/billing_portal/sessions", {
    method: "POST",
    headers: { authorization: `Bearer ${key}`, "content-type": "application/x-www-form-urlencoded", "stripe-version": STRIPE_API_VERSION },
    body: new URLSearchParams(portalParams(u.stripe_customer, stripeConf().portal_configuration)).toString(),
  });
  const out = await r.json().catch(() => ({}));
  if (!r.ok || !out.url) {
    console.error("portal session failed", r.status, (out.error && out.error.message) || "");
    return json({ error: "stripe", message: `手続きの画面を開けませんでした。時間をおいてもう一度お試しください。続く場合のお問い合わせ：${config.contact_email}` }, 502);
  }
  await logEvent(env, uid, "portal_open");
  return json({ url: out.url });
}
