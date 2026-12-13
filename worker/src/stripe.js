// Stripe の通知（プランの切り替え・紹介報酬の確定）
// 再送されても結果が同じになるように作る：
//  - 申込み・契約の状態（checkout.session.completed、customer.subscription.*）は、そのとき Stripe にある状態で上書きする
//  - 回数や金額を足すもの（invoice.paid、charge.refunded）は、処理済みのイベントIDを stripe_events に残して二重に数えない
//  - Stripe への問い合わせに失敗したときは 500 を返し、Stripe に再送させる（失敗を 200 で握りつぶさない）
import { hmac, json, logEvent, nowIso, timingSafeEqual } from "./util.js";
import { attributeSignup } from "./upsell.js";
import { config } from "./config.js";
import { recordTrial, stripeSecret } from "./checkout.js";
import { onPayment, onRefund, qualifyReferral } from "./affiliate.js";

export const STRIPE_API_VERSION = "2025-03-31.basil";
export class StripeRetry extends Error {}

export async function stripeWebhook(req, env) {
  const body = await req.text();
  const header = req.headers.get("stripe-signature") || "";
  const parts = Object.fromEntries(header.split(",").map((kv) => kv.split("=")));
  if (!env.STRIPE_WEBHOOK_SECRET) return json({ error: "not configured" }, 400);
  const expected = await hmac(env.STRIPE_WEBHOOK_SECRET, `${parts.t}.${body}`, "SHA-256", "hex");
  if (!parts.v1 || !timingSafeEqual(expected, parts.v1) || Math.abs(Date.now() / 1000 - Number(parts.t)) > 300) {
    return json({ error: "bad signature" }, 400);
  }
  const ev = JSON.parse(body);
  // 本番（active=live）のときは、テスト環境（livemode=false）の通知で利用者のプラン・紹介報酬・集計を変えない。
  // テスト環境での確認（stripe-clock-check）は handleStripeEvent をメモリ上のデータベースで直接呼ぶので、ここは通らない
  if (config.stripe.active === "live" && ev.livemode !== true) return json({ received: true, ignored: "test_mode" });
  try {
    await handleStripeEvent(env, ev);
  } catch (e) {
    console.error("stripe webhook failed", e instanceof StripeRetry ? e.message : String(e));
    return json({ error: "retry later" }, 500);
  }
  return json({ received: true });
}

async function stripeGet(env, livemode, path) {
  const key = stripeSecret(env, livemode ? "live" : "test");
  if (!key) throw new StripeRetry(`no ${livemode ? "live" : "test"} key`);
  const r = await fetch(`https://api.stripe.com/v1${path}`, {
    headers: { authorization: `Bearer ${key}`, "stripe-version": STRIPE_API_VERSION },
  });
  const out = await r.json().catch(() => null);
  if (!r.ok || !out) throw new StripeRetry(`GET ${path.split("?")[0]} -> ${r.status}`);
  return out;
}

// 請求書からサブスクリプションIDを取る（API の版によって場所が違う）
export function invoiceSubscription(inv) {
  if (typeof inv.subscription === "string") return inv.subscription;
  const p = inv.parent && inv.parent.subscription_details;
  if (p && p.subscription) return typeof p.subscription === "string" ? p.subscription : p.subscription.id;
  const line = inv.lines && inv.lines.data && inv.lines.data[0];
  const s = line && ((line.parent && line.parent.subscription_item_details && line.parent.subscription_item_details.subscription) || line.subscription);
  return typeof s === "string" ? s : null;
}

// Stripe の顧客から LINE ユーザーを探す。まだ紐づいていなければ、そのサブスクリプションを作った
// Checkout Session の client_reference_id から探して紐づける（invoice.paid が申込み完了より先に届いても取りこぼさない）
async function resolveUser(env, livemode, customer, subscription) {
  if (customer) {
    const u = await env.DB.prepare("SELECT user_id FROM users WHERE stripe_customer = ?").bind(customer).first();
    if (u) return u.user_id;
  }
  if (!subscription) return null;
  const list = await stripeGet(env, livemode, `/checkout/sessions?subscription=${encodeURIComponent(subscription)}&limit=1`);
  const uid = list.data && list.data[0] && list.data[0].client_reference_id;
  if (!uid) return null;
  const known = await env.DB.prepare("SELECT 1 FROM users WHERE user_id = ?").bind(uid).first();
  if (!known) return null;
  return uid;
}

const seen = async (env, ev) => !!(ev.id && (await env.DB.prepare("SELECT 1 FROM stripe_events WHERE id = ?").bind(ev.id).first()));
const markSeen = (env, ev) => ev.id
  ? env.DB.prepare("INSERT OR IGNORE INTO stripe_events (id, type, at) VALUES (?, ?, ?)").bind(ev.id, ev.type, nowIso()).run()
  : null;

export async function handleStripeEvent(env, ev) {
  const o = ev.data.object;
  if (ev.type === "checkout.session.completed" && o.client_reference_id && o.subscription) {
    const uid = o.client_reference_id;
    const known = await env.DB.prepare("SELECT 1 FROM users WHERE user_id = ?").bind(uid).first();
    if (!known) { console.error("checkout for unknown user"); return; }
    const subId = typeof o.subscription === "string" ? o.subscription : o.subscription.id;
    const sub = await stripeGet(env, ev.livemode, `/subscriptions/${encodeURIComponent(subId)}?expand[]=default_payment_method`);
    const applied = await setPlan(env, uid, o.customer, sub);
    // 申し込み直しのときに同じ Stripe 顧客を使う（顧客を増やさない）。モードごとに別の顧客なので、作ったモードも残す
    if (applied && o.customer) await env.DB.prepare("UPDATE users SET stripe_customer = ?, stripe_customer_mode = ? WHERE user_id = ?").bind(typeof o.customer === "string" ? o.customer : o.customer.id, ev.livemode ? "live" : "test", uid).run();
    // 無料期間を使った記録（2回目以降の申込みには付けない。checkout.js）
    if (sub.status === "trialing" || sub.trial_end) await recordTrial(env, uid, ev.livemode ? "live" : "test");
    // 紹介の成果の対象かどうか（90日以内・自己紹介でない・同じカードの2件目でない）
    if (applied) await qualifyReferral(env, uid, sub.id || subId, cardFingerprint(sub));
  } else if (ev.type === "customer.subscription.updated" || ev.type === "customer.subscription.deleted") {
    const uid = await resolveUser(env, ev.livemode, o.customer, o.id);
    if (!uid) return;
    if (await setPlan(env, uid, o.customer, o)) await recordCancel(env, ev, o, uid);
  } else if (ev.type === "invoice.paid" && o.amount_paid > 0) {
    if (await seen(env, ev)) return;
    const uid = await resolveUser(env, ev.livemode, o.customer, invoiceSubscription(o));
    if (uid) {
      // 紹介の成果の判定がまだなら（申込み完了の知らせより先に支払いが届いたとき）、ここで先に判定する。
      // Stripe への問い合わせに失敗したら、支払いを数える前に再送させる（二重に数えない）
      const subId = invoiceSubscription(o);
      const r = await env.DB.prepare("SELECT cycle, ref_code, ref_sub FROM users WHERE user_id = ?").bind(uid).first();
      let cyc = r && r.cycle;
      if (r && r.ref_code && !r.ref_sub && subId) {
        const s = await stripeGet(env, ev.livemode, `/subscriptions/${encodeURIComponent(subId)}?expand[]=default_payment_method`);
        await qualifyReferral(env, uid, s.id || subId, cardFingerprint(s));
        cyc = cycleOf(s);
      }
      await env.DB.prepare("UPDATE users SET paid_count = paid_count + 1 WHERE user_id = ?").bind(uid).run();
      await logEvent(env, uid, "payment", { amount: o.amount_paid, livemode: !!ev.livemode });
      await onPayment(env, uid, subId, o.id, cyc);
    }
    await markSeen(env, ev);
  } else if (ev.type === "charge.refunded") {
    if (await seen(env, ev)) return;
    // amount_refunded はそれまでの合計なので、前回からの差だけを記録する
    const prev = ((ev.data.previous_attributes || {}).amount_refunded) || 0;
    const uid = await resolveUser(env, ev.livemode, o.customer, null);
    // test モードで Worker が知らない顧客（Stripe のテストクロックでの確認など）の返金は記録しない（KPI に混ぜない）
    if (uid || ev.livemode) await logEvent(env, uid, "refund", { amount: Math.max(0, (o.amount_refunded || 0) - prev), livemode: !!ev.livemode });
    await onRefund(env, uid, o.id);
    await markSeen(env, ev);
  } else if (ev.type === "charge.dispute.created") {
    // チャージバック：紹介の報酬は返金と同じ扱い（保留は取り消し、確定済みは次回以降から差し引く）
    if (await seen(env, ev)) return;
    const chargeId = typeof o.charge === "string" ? o.charge : o.charge && o.charge.id;
    const ch = chargeId ? await stripeGet(env, ev.livemode, `/charges/${encodeURIComponent(chargeId)}`) : null;
    const uid = ch ? await resolveUser(env, ev.livemode, ch.customer, null) : null;
    if (uid || ev.livemode) await logEvent(env, uid, "dispute", { amount: o.amount || 0, livemode: !!ev.livemode });
    await onRefund(env, uid, o.id);
    await markSeen(env, ev);
  }
}

// そのとき Stripe にあるサブスクリプションの状態で users を上書きする（何回やっても同じ結果）
// サブスクリプションの支払い手段のカードの識別子（カード番号ではない）。展開されていなければ null
const cardFingerprint = (s) => { const pm = s && s.default_payment_method; return pm && typeof pm === "object" && pm.card ? pm.card.fingerprint || null : null; };
const cycleOf = (s) => { const it = s && s.items && s.items.data && s.items.data[0]; return it && it.price && it.price.recurring && it.price.recurring.interval === "year" ? "annual" : "monthly"; };

async function setPlan(env, uid, customer, sub) {
  const active = ["active", "trialing", "past_due"].includes(sub.status);
  const item = sub.items && sub.items.data && sub.items.data[0];
  const interval = item && item.price && item.price.recurring && item.price.recurring.interval;
  const cycle = interval === "year" ? "annual" : "monthly";
  const endUnix = sub.current_period_end || (item && item.current_period_end) || sub.trial_end;
  const periodEnd = endUnix ? new Date(endUnix * 1000).toISOString() : null;
  const now = nowIso();
  const before = await env.DB.prepare("SELECT user_id, plan, stripe_subscription FROM users WHERE user_id = ?").bind(uid).first();
  if (!before) return false;
  // 前の契約（解約済み）の知らせ・再送で、いまの契約を上書きしない。新しく有効になった契約は上書きしてよい
  if (before.stripe_subscription && sub.id && before.stripe_subscription !== sub.id && !active) return false;
  await env.DB.prepare(
    `UPDATE users SET stripe_customer = COALESCE(?, stripe_customer), stripe_subscription = COALESCE(?, stripe_subscription), plan = ?, cycle = ?, sub_status = ?, period_end = ?, cancel_at_period_end = ?, ` +
    `paid_started_at = CASE WHEN ? THEN COALESCE(paid_started_at, ?) ELSE paid_started_at END, ` +
    `canceled_at = CASE WHEN ? THEN COALESCE(canceled_at, ?) ELSE NULL END WHERE user_id = ?`
  ).bind(customer || null, sub.id || null, active ? "paid" : "free", cycle, sub.status || null, periodEnd, sub.cancel_at_period_end ? 1 : 0,
    active ? 1 : 0, now, active ? 0 : 1, now, uid).run();
  if (before.plan !== "paid" && active) {
    await logEvent(env, uid, sub.status === "trialing" ? "trial_start" : "paid_start", { cycle });
    await attributeSignup(env, uid);
  }
  return true;
}


// 解約の記録（A2）。カスタマーポータルの「解約理由」は選択肢（feedback）だけを保存し、自由記入（comment）は保存しない
const FEEDBACK = ["customer_service", "low_quality", "missing_features", "other", "switched_service", "too_complex", "too_expensive", "unused"];
async function recordCancel(env, ev, sub, uid) {
  const prev = (ev.data && ev.data.previous_attributes) || {};
  const newlyCanceled = ev.type === "customer.subscription.deleted" ||
    (sub.cancel_at_period_end === true && prev.cancel_at_period_end === false);
  if (!newlyCanceled) return;
  const kind = ev.type === "customer.subscription.deleted" ? "ended" : "scheduled";
  await logEvent(env, uid, "cancel", { kind, status: sub.status });
  const d = sub.cancellation_details || {};
  if (d.feedback && FEEDBACK.includes(d.feedback)) await logEvent(env, uid, "cancel_reason", { feedback: d.feedback });
}
