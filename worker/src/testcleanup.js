// テスト環境（Stripe の test モード）の契約の記録の片づけ（Actions の stripe-test-cleanup から1回だけ。POST /api/test-cleanup）
// - execute なし（確認モード）：対象の件数だけを返す。何も変えない
// - execute: true：テスト環境の契約の利用者（testUsers）を無料に戻し、テストの契約から生まれた紹介報酬・支払い回数・
//   支払い・返金・チャージバックの記録を、集計と支払い予定に入らないようにする
// - trial_uses の mode='test' は残す（本番の無料期間の判定は mode='live' だけを見る）
// - 利用者の ID は返さない（件数だけ）
import { json, logEvent } from "./util.js";
import { planFlex, planPageUrl } from "./plans.js";
import { stripeSecret, trialUsed } from "./checkout.js";
import { STRIPE_API_VERSION } from "./stripe.js";
import { paidOpen } from "./waitlist.js";

// テスト環境の支払い・返金・チャージバック（livemode=false）。名前を test_ つきに変えて、集計（kpi.js）に入らないようにする
const MONEY = ["payment", "refund", "dispute"];
// テストの契約をした利用者の、契約まわりの記録（無料期間の開始・有料の開始・解約・解約理由・案内からの申込み）
const CONTRACT = ["trial_start", "paid_start", "cancel", "cancel_reason", "upsell_signup"];
// 有料会員数・売上などの日ごと・月ごとの集計の列（本番の契約がないときだけ 0 にする）
const DAILY_PAID = ["paid", "paid_monthly", "paid_annual", "trialing", "trial_starts", "paid_starts", "cancels", "mrr", "deferred", "revenue", "refunds"];
const MONTHLY_PAID = ["paid", "paid_new", "paid_canceled", "mrr", "revenue", "refunds", "deferred"];

const inList = (ids) => `(${ids.map(() => "?").join(",")})`;

// 本番（live）の Stripe にその ID があるか。ない（404）なら false、あれば true、確かめられなければ null
async function liveHas(env, path) {
  const key = stripeSecret(env, "live");
  if (!key) return null;
  try {
    const r = await fetch(`https://api.stripe.com/v1${path}`, { headers: { authorization: `Bearer ${key}`, "stripe-version": STRIPE_API_VERSION } });
    if (r.status === 404) return false;
    return r.ok ? true : null;
  } catch {
    return null;
  }
}

// テスト環境の契約の利用者：stripe_customer_mode = 'test'、または、モードの記録より前の契約（モードが空で Stripe の記録がある）のうち、
// 本番の Stripe にそのサブスクリプションも顧客もないと確かめられた人。確かめられない人は変えない（unverified に数える）
async function testUsers(env) {
  const ids = (await env.DB.prepare("SELECT user_id FROM users WHERE stripe_customer_mode = 'test'").all()).results.map((r) => r.user_id);
  const legacy = (await env.DB.prepare(
    "SELECT user_id, stripe_customer, stripe_subscription FROM users WHERE stripe_customer_mode IS NULL AND " +
    "(plan = 'paid' OR stripe_customer IS NOT NULL OR stripe_subscription IS NOT NULL OR sub_status IS NOT NULL OR paid_count > 0 OR ref_paid > 0)"
  ).all()).results;
  let unverified = 0;
  for (const u of legacy) {
    const checks = [];
    if (u.stripe_subscription) checks.push(await liveHas(env, `/subscriptions/${encodeURIComponent(u.stripe_subscription)}`));
    if (u.stripe_customer) checks.push(await liveHas(env, `/customers/${encodeURIComponent(u.stripe_customer)}`));
    if (checks.some((c) => c === true)) continue;                 // 本番の契約
    if (!checks.length && !stripeSecret(env, "live")) { unverified += 1; continue; }
    if (checks.some((c) => c === null)) { unverified += 1; continue; }
    ids.push(u.user_id);
  }
  return { ids, legacy: legacy.length, unverified };
}

export async function testCleanup(env, { execute = false } = {}) {
  const one = async (sql, ...b) => (await env.DB.prepare(sql).bind(...b).first()) || {};
  const { ids, legacy, unverified } = await testUsers(env);
  const live = await one(
    "SELECT COUNT(*) n FROM users WHERE plan = 'paid' AND stripe_customer_mode = 'live'");
  const livePay = await one(
    "SELECT COUNT(*) n FROM events WHERE type IN ('payment', 'refund', 'dispute') AND json_extract(detail, '$.livemode') = 1");
  const testMoney = await one(
    `SELECT COUNT(*) n FROM events WHERE type IN ${inList(MONEY)} AND COALESCE(json_extract(detail, '$.livemode'), 0) = 0`, ...MONEY);
  const counts = {
    users_test: ids.length, users_no_mode_checked: legacy, users_unverified: unverified,
    users_test_paid: 0, rewards: 0, rewards_confirmed_yen: 0, old_rewards: 0, paid_counts: 0, contract_events: 0,
    money_events: testMoney.n || 0, live_paid_users: live.n || 0, live_money_events: livePay.n || 0,
  };
  for (let i = 0; i < ids.length; i += 90) {
    const part = ids.slice(i, i + 90);
    const w = inList(part);
    counts.users_test_paid += (await one(`SELECT COUNT(*) n FROM users WHERE plan = 'paid' AND user_id IN ${w}`, ...part)).n || 0;
    counts.paid_counts += (await one(`SELECT COUNT(*) n FROM users WHERE (paid_count > 0 OR ref_paid > 0 OR ref_sub IS NOT NULL) AND user_id IN ${w}`, ...part)).n || 0;
    const r = await one(`SELECT COUNT(*) n, COALESCE(SUM(CASE WHEN status = 'confirmed' THEN amount ELSE 0 END), 0) y FROM affiliate_rewards WHERE status != 'void' AND referred IN ${w}`, ...part);
    counts.rewards += r.n || 0;
    counts.rewards_confirmed_yen += r.y || 0;
    counts.old_rewards += (await one(`SELECT COUNT(*) n FROM rewards WHERE status != 'cancelled' AND user_id IN ${w}`, ...part)).n || 0;
    counts.contract_events += (await one(`SELECT COUNT(*) n FROM events WHERE type IN ${inList(CONTRACT)} AND user_id IN ${w}`, ...CONTRACT, ...part)).n || 0;
  }
  // 本番の契約・本番の支払いがまだないとき：これまでの集計の有料会員数・売上は、すべてテスト環境のもの
  const resetKpi = !counts.live_paid_users && !counts.live_money_events;
  counts.kpi_days = resetKpi ? (await one("SELECT COUNT(*) n FROM kpi_daily WHERE paid > 0 OR revenue > 0 OR refunds > 0 OR trial_starts > 0 OR paid_starts > 0 OR cancels > 0")).n || 0 : 0;
  counts.kpi_months = resetKpi ? (await one("SELECT COUNT(*) n FROM kpi_monthly WHERE paid > 0 OR revenue > 0 OR refunds > 0 OR paid_new > 0 OR paid_canceled > 0")).n || 0 : 0;
  if (!execute) return json({ mode: "check", counts, reset_kpi: resetKpi, operator: await operatorCheck(env) });

  for (let i = 0; i < ids.length; i += 90) {
    const part = ids.slice(i, i + 90);
    const w = inList(part);
    await env.DB.prepare(`UPDATE affiliate_rewards SET status = 'void' WHERE status != 'void' AND referred IN ${w}`).bind(...part).run();
    await env.DB.prepare(`UPDATE rewards SET status = 'cancelled' WHERE status != 'cancelled' AND user_id IN ${w}`).bind(...part).run();
    await env.DB.prepare(`UPDATE events SET type = 'test_' || type WHERE type IN ${inList(CONTRACT)} AND user_id IN ${w}`).bind(...CONTRACT, ...part).run();
    await env.DB.prepare(
      "UPDATE users SET plan = 'free', cycle = NULL, sub_status = NULL, period_end = NULL, stripe_subscription = NULL, cancel_at_period_end = 0, " +
      "stripe_customer = NULL, stripe_customer_mode = NULL, paid_count = 0, ref_paid = 0, ref_sub = NULL, paid_started_at = NULL, canceled_at = NULL " +
      `WHERE COALESCE(stripe_customer_mode, 'test') = 'test' AND user_id IN ${w}`
    ).bind(...part).run();
  }
  await env.DB.prepare(
    `UPDATE events SET type = 'test_' || type WHERE type IN ${inList(MONEY)} AND COALESCE(json_extract(detail, '$.livemode'), 0) = 0`
  ).bind(...MONEY).run();
  if (resetKpi) {
    await env.DB.prepare(`UPDATE kpi_daily SET ${DAILY_PAID.map((c) => `${c} = 0`).join(", ")}`).run();
    await env.DB.prepare(`UPDATE kpi_monthly SET ${MONTHLY_PAID.map((c) => `${c} = 0`).join(", ")}, churn_rate = 0, conv_rate = 0, profit = 0 - COALESCE(costs, 0)`).run();
    await env.DB.prepare("UPDATE cohorts SET paid = 0").run().catch(() => null);
  }
  await logEvent(env, null, "test_cleanup", { users: counts.users_test, rewards: counts.rewards, money_events: counts.money_events, reset_kpi: resetKpi });
  return json({ mode: "executed", counts, reset_kpi: resetKpi, operator: await operatorCheck(env) });
}

// 運営者のいまのプランと、「プラン」と送ったときの返信の形（利用者の ID は返さない）
export async function operatorCheck(env) {
  const uid = env.OPERATOR_USER_ID;
  if (!uid) return null;
  const u = await env.DB.prepare("SELECT plan, sub_status, period_end, stripe_customer_mode FROM users WHERE user_id = ?").bind(uid).first();
  if (!u) return { registered: false };
  const trial = !(await trialUsed(env, uid));
  const reply = u.plan === "paid" ? "（有料の人向け：契約の状態）" : planFlex({ applyUrl: planPageUrl(), note: trial ? "初めてお申し込みの方は、最初の14日間が無料です。" : "", wait: !paidOpen() }).altText;
  return { plan: u.plan, sub_status: u.sub_status, period_end: u.period_end, mode: u.stripe_customer_mode, trial_offered: trial, plan_reply: reply };
}
