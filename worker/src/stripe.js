// Stripe の通知（プランの切り替え・紹介報酬の確定）
import { hmac, json, logEvent, nowIso, timingSafeEqual } from "./util.js";
import { config } from "./config.js";
import { recordTrial } from "./checkout.js";

export async function stripeWebhook(req, env) {
  const body = await req.text();
  const header = req.headers.get("stripe-signature") || "";
  const parts = Object.fromEntries(header.split(",").map((kv) => kv.split("=")));
  if (!env.STRIPE_WEBHOOK_SECRET) return json({ error: "not configured" }, 400);
  const expected = await hmac(env.STRIPE_WEBHOOK_SECRET, `${parts.t}.${body}`, "SHA-256", "hex");
  if (!parts.v1 || !timingSafeEqual(expected, parts.v1) || Math.abs(Date.now() / 1000 - Number(parts.t)) > 300) {
    return json({ error: "bad signature" }, 400);
  }
  await handleStripeEvent(env, JSON.parse(body));
  return json({ received: true });
}

const stripeKey = (env, livemode) => (livemode ? env.STRIPE_SECRET_KEY : env.STRIPE_TEST_SECRET_KEY || env.STRIPE_SECRET_KEY);

export async function handleStripeEvent(env, ev) {
  const o = ev.data.object;
  if (ev.type === "checkout.session.completed" && o.client_reference_id && o.subscription) {
    const sub = await (await fetch(`https://api.stripe.com/v1/subscriptions/${o.subscription}`, {
      headers: { authorization: `Bearer ${stripeKey(env, ev.livemode)}` },
    })).json();
    await setPlan(env, o.customer, sub, o.client_reference_id);
    // 無料期間を使った記録（2回目以降の申込みには付けない。checkout.js）
    if (sub.status === "trialing" || sub.trial_end) await recordTrial(env, o.client_reference_id, ev.livemode ? "live" : "test");
  } else if (ev.type === "customer.subscription.updated" || ev.type === "customer.subscription.deleted") {
    await setPlan(env, o.customer, o);
    await recordCancel(env, ev, o);
  } else if (ev.type === "invoice.paid" && o.amount_paid > 0) {
    await env.DB.prepare("UPDATE users SET paid_count = paid_count + 1 WHERE stripe_customer = ?").bind(o.customer).run();
    await logEvent(env, await userOf(env, o.customer), "payment", { amount: o.amount_paid, livemode: !!ev.livemode });
    await maybeReward(env, o.customer);
  } else if (ev.type === "charge.refunded") {
    // amount_refunded はそれまでの合計なので、前回からの差だけを記録する
    const prev = ((ev.data.previous_attributes || {}).amount_refunded) || 0;
    await logEvent(env, await userOf(env, o.customer), "refund", { amount: Math.max(0, (o.amount_refunded || 0) - prev), livemode: !!ev.livemode });
    await env.DB.prepare(
      "UPDATE rewards SET status = 'cancelled' WHERE status = 'pending' AND user_id = (SELECT user_id FROM users WHERE stripe_customer = ?)"
    ).bind(o.customer).run();
  }
}

async function setPlan(env, customer, sub, userId) {
  const active = ["active", "trialing", "past_due"].includes(sub.status);
  const item = sub.items && sub.items.data[0];
  const interval = item && item.price.recurring.interval;
  const cycle = interval === "year" ? "annual" : "monthly";
  const endUnix = sub.current_period_end || (item && item.current_period_end) || sub.trial_end;
  const periodEnd = endUnix ? new Date(endUnix * 1000).toISOString() : null;
  const now = nowIso();
  const where = userId ? "user_id = ?" : "stripe_customer = ?";
  const before = await env.DB.prepare(`SELECT user_id, plan FROM users WHERE ${where}`).bind(userId || customer).first();
  await env.DB.prepare(
    `UPDATE users SET stripe_customer = ?, plan = ?, cycle = ?, sub_status = ?, period_end = ?, ` +
    `paid_started_at = CASE WHEN ? THEN COALESCE(paid_started_at, ?) ELSE paid_started_at END, ` +
    `canceled_at = CASE WHEN ? THEN ? ELSE NULL END WHERE ${where}`
  ).bind(customer, active ? "paid" : "free", cycle, sub.status, periodEnd, active ? 1 : 0, now, active ? 0 : 1, now, userId || customer).run();
  if (before && before.plan !== "paid" && active) {
    await logEvent(env, before.user_id, sub.status === "trialing" ? "trial_start" : "paid_start", { cycle });
  }
}

// 紹介報酬：月払いは2回目の支払い完了で確定、年払いは支払いから30日で確定（返金があれば取り消し）
async function maybeReward(env, customer) {
  const u = await env.DB.prepare(
    "SELECT u.user_id, u.ref_code, u.cycle, u.paid_count FROM users u WHERE u.stripe_customer = ? AND u.ref_code IS NOT NULL " +
    "AND NOT EXISTS (SELECT 1 FROM rewards r WHERE r.user_id = u.user_id)"
  ).bind(customer).first();
  if (!u) return;
  if (u.cycle === "monthly" && u.paid_count >= 2) {
    await env.DB.prepare("INSERT INTO rewards (code, user_id, amount, confirm_at, status) VALUES (?, ?, ?, ?, 'confirmed')")
      .bind(u.ref_code, u.user_id, config.reward_monthly, nowIso()).run();
  } else if (u.cycle === "annual" && u.paid_count >= 1) {
    const due = new Date(Date.now() + 30 * 864e5).toISOString();
    await env.DB.prepare("INSERT INTO rewards (code, user_id, amount, confirm_at, status) VALUES (?, ?, ?, ?, 'pending')")
      .bind(u.ref_code, u.user_id, config.reward_annual, due).run();
  }
}

// 解約の記録（A2）。カスタマーポータルの「解約理由」は選択肢（feedback）だけを保存し、自由記入（comment）は保存しない
const FEEDBACK = ["customer_service", "low_quality", "missing_features", "other", "switched_service", "too_complex", "too_expensive", "unused"];
async function recordCancel(env, ev, sub) {
  const prev = (ev.data && ev.data.previous_attributes) || {};
  const newlyCanceled = ev.type === "customer.subscription.deleted" ||
    (sub.cancel_at_period_end === true && prev.cancel_at_period_end === false);
  if (!newlyCanceled) return;
  const u = await env.DB.prepare("SELECT user_id FROM users WHERE stripe_customer = ?").bind(sub.customer).first();
  const uid = u ? u.user_id : null;
  const kind = ev.type === "customer.subscription.deleted" ? "ended" : "scheduled";
  await logEvent(env, uid, "cancel", { kind, status: sub.status });
  const d = sub.cancellation_details || {};
  if (d.feedback && FEEDBACK.includes(d.feedback)) await logEvent(env, uid, "cancel_reason", { feedback: d.feedback });
}

async function userOf(env, customer) {
  const u = await env.DB.prepare("SELECT user_id FROM users WHERE stripe_customer = ?").bind(customer).first();
  return u ? u.user_id : null;
}
