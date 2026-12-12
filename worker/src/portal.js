// みまもりプランの解約・お支払い方法の変更・年払いへの切り替え
// 「解約」→ LIFF の確認画面（account.html）1つ → Stripe のカスタマーポータル（ログインなしの billing portal session）
// - LIFF の ID トークンで本人を確かめ、その LINE ユーザーの Stripe 顧客IDでだけ画面を作る
// - 鍵は test / live でモードに合うものだけ（checkout.js の stripeSecret）。契約のない人には作らない
// - 解約理由は任意（選ばなくても進める）。個人と結びつけずに cancel_reasons に残し、ダッシュボードで集計する
import { json, jstDate, jstMonth, logEvent, nowIso, verifyIdToken } from "./util.js";
import { config, stripeConf } from "./config.js";
import { stripeMode, stripeSecret } from "./checkout.js";
import { STRIPE_API_VERSION } from "./stripe.js";
import { serviceNames } from "./public.js";

export const NO_CONTRACT = "みまもりプランの契約がありません。";
export const SOON_DAYS = 30;
export const CANCEL_REASONS = [
  { key: "price", label: "料金が合わない" },
  { key: "few", label: "お知らせが少ない" },
  { key: "many", label: "お知らせが多い" },
  { key: "free_enough", label: "無料版で足りる" },
  { key: "other_way", label: "ほかの方法で調べる" },
  { key: "pause", label: "しばらく使わない" },
  { key: "other", label: "その他" },
];
// 以前の Stripe のポータルで選ばれた理由（events の cancel_reason）も同じ集計に出す
export const STRIPE_REASON_LABELS = {
  too_expensive: "料金が合わない", unused: "しばらく使わない", missing_features: "ほしい機能がない", switched_service: "ほかの方法で調べる",
  customer_service: "その他", too_complex: "その他", low_quality: "その他", other: "その他",
};

const FLOWS = ["manage", "cancel", "annual"];
const RETURN_URL = () => `${config.worker_url}/portal/return.html`;

async function body(req) {
  try { return await req.json(); } catch { return {}; }
}

async function contractOf(env, uid) {
  const u = await env.DB.prepare(
    "SELECT plan, cycle, sub_status, period_end, cancel_at_period_end, stripe_customer, stripe_subscription FROM users WHERE user_id = ?"
  ).bind(uid).first();
  return u && u.plan === "paid" && u.stripe_customer ? u : null;
}

// 登録中のサービスで、申請期限が近い見舞金・補償（受付中と同じ条件。申請済み・対象外にした件は除く）
export async function soonDeadlines(env, uid, today = jstDate()) {
  const until = new Date(Date.parse(`${today}T00:00:00Z`) + SOON_DAYS * 864e5).toISOString().slice(0, 10);
  const rows = (await env.DB.prepare(
    "SELECT i.service_id, i.deadline FROM incidents i JOIN user_services s ON s.service_id = i.service_id AND s.user_id = ? " +
    "LEFT JOIN statuses st ON st.user_id = s.user_id AND st.incident_id = i.id " +
    "WHERE (i.comp_status = 'あり' OR (i.comp_status IS NULL AND i.kind NOT IN ('leak','safe','flash'))) AND i.deadline IS NOT NULL AND i.deadline >= ? AND i.deadline <= ? " +
    "AND (st.status IS NULL OR st.status NOT IN ('applied', 'not_eligible')) ORDER BY i.deadline, i.service_id"
  ).bind(uid, today, until).all()).results;
  if (!rows.length) return { count: 0, next: null, days: SOON_DAYS };
  const names = await serviceNames(env);
  return { count: rows.length, next: { name: names[rows[0].service_id] || rows[0].service_id, deadline: rows[0].deadline }, days: SOON_DAYS };
}

// 確認画面に出す内容
export async function accountInfo(req, env) {
  const uid = await verifyIdToken(env, (await body(req)).idToken);
  if (!uid) return json({ error: "invalid token", message: "LINE の中で開いてください（メニューの「解約」から開けます）。" }, 401);
  const u = await contractOf(env, uid);
  if (!u) return json({ contract: false, message: NO_CONTRACT });
  return json({
    contract: true,
    cycle: u.cycle || "monthly",
    status: u.sub_status || null,
    period_end: u.period_end || null,
    cancel_scheduled: !!u.cancel_at_period_end,
    can_switch_annual: (u.cycle || "monthly") === "monthly" && !u.cancel_at_period_end && !!stripeConf().price_annual,
    deadlines: await soonDeadlines(env, uid),
    reasons: CANCEL_REASONS,
  });
}

async function stripeCall(key, method, path, params) {
  const r = await fetch(`https://api.stripe.com/v1${path}`, {
    method,
    headers: { authorization: `Bearer ${key}`, "content-type": "application/x-www-form-urlencoded", "stripe-version": STRIPE_API_VERSION },
    body: params ? new URLSearchParams(params).toString() : undefined,
  });
  const out = await r.json().catch(() => ({}));
  return { ok: r.ok, status: r.status, out };
}

// いまのサブスクリプション（D1 に無ければ、その顧客の有効なものを Stripe から探す）
async function currentSubscription(key, u) {
  if (u.stripe_subscription) {
    const r = await stripeCall(key, "GET", `/subscriptions/${encodeURIComponent(u.stripe_subscription)}`);
    if (r.ok && r.out.customer === u.stripe_customer) return r.out;
  }
  const r = await stripeCall(key, "GET", `/subscriptions?customer=${encodeURIComponent(u.stripe_customer)}&status=all&limit=10`);
  if (!r.ok) return null;
  return (r.out.data || []).find((s) => ["trialing", "active", "past_due"].includes(s.status)) || null;
}

export function portalParams(customer, configuration, flow = null) {
  const p = { customer, return_url: RETURN_URL(), locale: "ja" };
  if (configuration) p.configuration = configuration;  // stripe-setup で作った設定（期間の終わりで解約・年払いへの切り替え）
  if (flow && flow.type === "cancel") {
    Object.assign(p, {
      "flow_data[type]": "subscription_cancel",
      "flow_data[subscription_cancel][subscription]": flow.subscription,
      "flow_data[after_completion][type]": "redirect",
      "flow_data[after_completion][redirect][return_url]": RETURN_URL(),
    });
  } else if (flow && flow.type === "annual") {
    Object.assign(p, {
      "flow_data[type]": "subscription_update_confirm",
      "flow_data[subscription_update_confirm][subscription]": flow.subscription,
      "flow_data[subscription_update_confirm][items][0][id]": flow.item,
      "flow_data[subscription_update_confirm][items][0][price]": flow.price,
      "flow_data[subscription_update_confirm][items][0][quantity]": "1",
      "flow_data[after_completion][type]": "redirect",
      "flow_data[after_completion][redirect][return_url]": RETURN_URL(),
    });
  }
  return p;
}

async function saveReason(env, reason, cycle) {
  if (!CANCEL_REASONS.some((r) => r.key === reason)) return false;
  await env.DB.prepare("INSERT INTO cancel_reasons (at, month, reason, cycle) VALUES (?, ?, ?, ?)").bind(nowIso(), jstMonth(), reason, cycle || null).run();
  return true;
}

export async function createPortal(req, env) {
  const b = await body(req);
  const uid = await verifyIdToken(env, b.idToken);
  if (!uid) return json({ error: "invalid token", message: "LINE の中で開いてください（メニューの「解約」から開けます）。" }, 401);
  const flow = FLOWS.includes(b.flow) ? b.flow : "manage";
  const u = await contractOf(env, uid);
  if (!u) return json({ error: "no contract", message: NO_CONTRACT }, 404);
  const key = stripeSecret(env, stripeMode());
  if (!key) return json({ error: "not ready", message: `いまは手続きの画面を開けません。お問い合わせ：${config.contact_email}` }, 503);
  const fail = (status) => {
    console.error("portal session failed", flow, status);
    return json({ error: "stripe", message: `手続きの画面を開けませんでした。時間をおいてもう一度お試しください。続く場合のお問い合わせ：${config.contact_email}` }, 502);
  };
  let flowData = null;
  if (flow === "cancel" && !u.cancel_at_period_end) {
    const sub = await currentSubscription(key, u);
    if (sub) flowData = { type: "cancel", subscription: sub.id };   // 見つからなければ通常のポータル（そこからも解約できる）
  } else if (flow === "annual") {
    const price = stripeConf().price_annual;
    if ((u.cycle || "monthly") !== "monthly" || u.cancel_at_period_end || !price) return json({ error: "not monthly", message: "年払いへの切り替えはできません。" }, 409);
    const sub = await currentSubscription(key, u);
    const item = sub && sub.items && sub.items.data && sub.items.data[0];
    if (!item) return fail("no subscription");
    flowData = { type: "annual", subscription: sub.id, item: item.id, price };
  }
  const r = await stripeCall(key, "POST", "/billing_portal/sessions", portalParams(u.stripe_customer, stripeConf().portal_configuration, flowData));
  if (!r.ok || !r.out.url) return fail(r.status);
  if (flow === "cancel") await saveReason(env, b.reason, u.cycle);
  await logEvent(env, uid, "portal_open", { flow });
  return json({ url: r.out.url });
}

// ダッシュボード：解約理由（直近12か月）。LINE の確認画面で選ばれたものと、以前の Stripe のポータルのもの
export async function cancelReasonCounts(env, now = new Date()) {
  const since = new Date(now.getTime() - 365 * 864e5).toISOString();
  const label = Object.fromEntries(CANCEL_REASONS.map((r) => [r.key, r.label]));
  const out = {};
  const a = (await env.DB.prepare("SELECT reason, COUNT(*) n FROM cancel_reasons WHERE at >= ? GROUP BY reason").bind(since).all()).results;
  for (const r of a) out[label[r.reason] || "その他"] = (out[label[r.reason] || "その他"] || 0) + r.n;
  const b = (await env.DB.prepare("SELECT detail FROM events WHERE type = 'cancel_reason' AND at >= ?").bind(since).all()).results;
  for (const r of b) {
    let k = "その他";
    try { k = STRIPE_REASON_LABELS[JSON.parse(r.detail).feedback] || "その他"; } catch { /* 読めないものはその他 */ }
    out[k] = (out[k] || 0) + 1;
  }
  return out;
}
