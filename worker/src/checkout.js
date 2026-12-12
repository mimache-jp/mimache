// みまもりプランの申込み：申込みのたびに Stripe Checkout Session を作る
// - 無料期間（14日）は、その LINE ユーザーが過去に無料期間を使っていないときだけ付ける（利用規約 第4条2項）
// - 無料期間を使った記録は D1 の trial_uses に LINE ユーザーIDとモードごとに残す（Stripe の Webhook で記録）
// - live では利用規約への同意（consent_collection）を必須にする。test（サンドボックス）は Stripe に規約URLを入れられないので付けない
import { json, logEvent, nowIso, verifyIdToken } from "./util.js";
import { config, stripeConf } from "./config.js";
import { survey } from "./survey.js";
import { shutdownState } from "./shutdown.js";
import { statusData } from "./status.js";

export const TRIAL_DAYS = 14;
const PLANS = { monthly: { price: 300, unit: "月", every: "毎月" }, annual: { price: 3000, unit: "年", every: "毎年" } };
const yen = (n) => n.toLocaleString("en-US");

// Stripe の支払いボタンの下に出す説明。plan.html の表示と同じ内容にする
export function submitMessage(plan, trial) {
  const p = PLANS[plan];
  const head = trial
    ? `${TRIAL_DAYS}日間の無料期間のあと、${p.unit}${yen(p.price)}円（税込）を${p.every}自動で請求します。無料期間中に解約すれば料金はかかりません。`
    : `お申し込みの日に${p.unit}${yen(p.price)}円（税込）を請求し、以後${p.every}自動で請求します（2回目以降のお申し込みのため無料期間はありません）。`;
  return head + "解約はLINEのメニューからいつでもでき、日割り・月割りの返金はなく、支払い済みの期間の終わりまで使えます。18歳以上の方が対象です。";
}

export const stripeMode = () => (config.stripe.active === "live" ? "live" : "test");

// モードに合う鍵だけを使う（本番とテストの取り違えを防ぐ）
export function stripeSecret(env, mode = stripeMode()) {
  const cands = mode === "live" ? [env.STRIPE_SECRET_KEY] : [env.STRIPE_TEST_SECRET_KEY, env.STRIPE_SECRET_KEY];
  return cands.find((k) => k && /^(sk|rk)_/.test(k) && k.split("_")[1] === mode) || null;
}

export async function trialUsed(env, uid, mode = stripeMode()) {
  return !!(await env.DB.prepare("SELECT 1 FROM trial_uses WHERE user_id = ? AND mode = ?").bind(uid, mode).first());
}

export async function recordTrial(env, uid, mode) {
  await env.DB.prepare("INSERT OR IGNORE INTO trial_uses (user_id, mode, used_at) VALUES (?, ?, ?)").bind(uid, mode, nowIso()).run();
}

// Checkout Session の中身（テストで確かめられるように、送る前の形で返す）
export function sessionParams({ uid, plan, trial, mode, price, customer = null }) {
  const p = {
    mode: "subscription",
    locale: "ja",
    client_reference_id: uid,
    "line_items[0][price]": price,
    "line_items[0][quantity]": "1",
    success_url: `${config.worker_url}/checkout/done.html`,
    cancel_url: `${config.worker_url}/checkout/cancel.html`,
    "metadata[mimache]": plan,
    "subscription_data[metadata][mimache]": plan,
    "custom_text[submit][message]": submitMessage(plan, trial),
  };
  // 同じ LINE ユーザーの申し込み直しは、前の Stripe 顧客を使う（顧客を増やさない。そのモードで作った顧客だけ）
  if (customer) p.customer = customer;
  if (trial) p["subscription_data[trial_period_days]"] = String(TRIAL_DAYS);
  if (mode === "live") p["consent_collection[terms_of_service]"] = "required";
  return p;
}

async function body(req) {
  try { return await req.json(); } catch { return {}; }
}

async function userState(env, uid) {
  const u = await env.DB.prepare("SELECT plan, sub_status, age_band, stripe_customer, stripe_customer_mode FROM users WHERE user_id = ?").bind(uid).first();
  const minor = !!(u && (u.age_band === survey.minor || u.age_band === survey.underage));
  const paid = !!(u && u.plan === "paid");
  return { u, minor, paid, trial: !(await trialUsed(env, uid)) };
}

// プラン画面を開いたとき：無料期間が付くかどうか（申込前の最終確認に正しい初回請求日を出すため）
export async function planStatus(req, env) {
  const uid = await verifyIdToken(env, (await body(req)).idToken);
  if (!uid) return json({ error: "invalid token" }, 401);
  const s = await userState(env, uid);
  // 比較の上に小さく出す、その人の「あなたの状況」の数字（追加 B の5）。金額の合計・申請が必要な件数・登録数だけ
  const d = await statusData(env, uid, { names: {} });
  const status = { total: d.total, apply: d.apply.length, services: d.services, show_total: (config.features || {}).status_total !== false };
  return json({ trial: s.trial, paid: s.paid, minor: s.minor, status });
}

// 「上の内容で申し込む」：確認の結果を確かめてから Checkout Session を作り、その URL を返す
export async function createCheckout(req, env) {
  const b = await body(req);
  const uid = await verifyIdToken(env, b.idToken);
  if (!uid) return json({ error: "invalid token" }, 401);
  if (!PLANS[b.plan]) return json({ error: "bad plan" }, 400);
  if (b.adult !== true || b.agree !== true) return json({ error: "consent required", message: "18歳以上であることの確認と、利用規約・プライバシーポリシーへの同意が必要です。" }, 400);
  if (await shutdownState(env)) return json({ error: "closed", message: "サービスの終了が決まったため、新しいお申し込みは受け付けていません。" }, 403);
  const s = await userState(env, uid);
  if (!s.u) return json({ error: "not registered", message: "先に LINE で友だち追加と登録をしてください。" }, 403);
  if (s.minor) return json({ error: "minor", message: "みまもりプランは18歳以上の方がお申し込みいただけます。" }, 403);
  if (s.paid) return json({ error: "already", message: "すでにみまもりプランをお申し込み済みです。内容の確認や解約は LINE のメニューからできます。" }, 409);
  // 画面に出した無料期間と違う条件では申し込ませない（最終確認の表示どおりにする）
  if (typeof b.trial === "boolean" && b.trial !== s.trial) {
    return json({ error: "changed", trial: s.trial, message: "お申し込みの条件が変わりました。表示を更新しましたので、もう一度ご確認ください。" }, 409);
  }
  const mode = stripeMode();
  const price = stripeConf()[`price_${b.plan}`];
  const key = stripeSecret(env, mode);
  if (!price || !key) return json({ error: "not ready", message: "お申し込みの受付は準備中です。もうしばらくお待ちください。" }, 503);
  const params = sessionParams({ uid, plan: b.plan, trial: s.trial, mode, price, customer: s.u.stripe_customer_mode === mode ? s.u.stripe_customer : null });
  const send = (p) => fetch("https://api.stripe.com/v1/checkout/sessions", {
    method: "POST",
    headers: { authorization: `Bearer ${key}`, "content-type": "application/x-www-form-urlencoded", "stripe-version": "2025-03-31.basil" },
    body: new URLSearchParams(p).toString(),
  });
  let r = await send(params);
  let out = await r.json().catch(() => ({}));
  // 前の顧客が Stripe 側で消されていたら、その顧客は使わずに作り直す（そのあとの申込みで新しい顧客IDを記録する）
  if (!r.ok && params.customer && out.error && out.error.code === "resource_missing" && out.error.param === "customer") {
    await env.DB.prepare("UPDATE users SET stripe_customer = NULL, stripe_customer_mode = NULL WHERE user_id = ?").bind(uid).run();
    const { customer, ...rest } = params;
    r = await send(rest);
    out = await r.json().catch(() => ({}));
  }
  if (!r.ok || !out.url) {
    console.error("checkout session failed", r.status, (out.error && out.error.message) || "");
    return json({ error: "stripe", message: "申し込み画面を開けませんでした。時間をおいてもう一度お試しください。" }, 502);
  }
  await logEvent(env, uid, "checkout_session", { plan: b.plan, trial: s.trial });
  return json({ url: out.url, trial: s.trial });
}
