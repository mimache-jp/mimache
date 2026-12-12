import test from "node:test";
import assert from "node:assert/strict";
import { setup, post, STAGE1 } from "./helpers.mjs";
import { route } from "../src/index.js";
import { config } from "../src/config.js";
import { handleStripeEvent } from "../src/stripe.js";
import { pruneBlocked } from "../src/retention.js";
import { answerMenu } from "../src/webhook.js";
import { sessionParams, stripeSecret, submitMessage, TRIAL_DAYS } from "../src/checkout.js";

// Stripe の偽物：Checkout Session の作成と、サブスクリプションの取得
function stripeFake(sub = { status: "trialing", trial_end: 1800000000 }) {
  const base = globalThis.fetch;
  const sessions = [];
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u === "https://api.stripe.com/v1/checkout/sessions") {
      sessions.push({ key: init.headers.authorization, params: Object.fromEntries(new URLSearchParams(init.body)) });
      return new Response(JSON.stringify({ id: "cs_test_1", url: "https://checkout.stripe.com/c/pay/cs_test_1" }), { status: 200 });
    }
    if (u.startsWith("https://api.stripe.com/v1/subscriptions/")) {
      return new Response(JSON.stringify({ id: "sub_1", customer: "cus_1", items: { data: [{ price: { recurring: { interval: "month" } }, current_period_end: 1800000000 }] }, ...sub }), { status: 200 });
    }
    return base(url, init);
  };
  return sessions;
}

function withMode(mode, fn) {
  return async () => {
    const before = JSON.parse(JSON.stringify(config.stripe));
    config.stripe.active = mode;
    config.stripe[mode].price_monthly = `price_${mode}_m`;
    config.stripe[mode].price_annual = `price_${mode}_a`;
    try { await fn(); } finally { config.stripe = before; }
  };
}

const reg = (env, uid, answers = STAGE1) => route(post("/api/register", { idToken: uid, services: ["amazon"], answers }), env);
const checkout = (env, uid, extra = {}) =>
  route(post("/api/checkout", { idToken: uid, plan: "monthly", adult: true, agree: true, ...extra }), env);
const completed = (uid, livemode = false) => ({
  type: "checkout.session.completed", livemode,
  data: { object: { client_reference_id: uid, customer: "cus_1", subscription: "sub_1" } },
});

test("初めての申込みは14日の無料期間つき、test では規約の同意欄を付けない", withMode("test", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  const sessions = stripeFake();
  await reg(env, "U1");
  const st = await (await route(post("/api/plan", { idToken: "U1" }), env)).json();
  assert.deepEqual({ ...st, status: undefined }, { trial: true, paid: false, minor: false, status: undefined });
  assert.deepEqual(Object.keys(st.status).sort(), ["apply", "services", "show_total", "total"]);   // 比較の上に出す数字だけ（追加 B の5）
  const r = await checkout(env, "U1", { trial: true });
  assert.equal(r.status, 200);
  assert.equal((await r.json()).url, "https://checkout.stripe.com/c/pay/cs_test_1");
  const p = sessions[0].params;
  assert.equal(sessions[0].key, "Bearer sk_test_abc");
  assert.equal(p.mode, "subscription");
  assert.equal(p.client_reference_id, "U1");
  assert.equal(p["line_items[0][price]"], "price_test_m");
  assert.equal(p["subscription_data[trial_period_days]"], String(TRIAL_DAYS));
  assert.equal(p["consent_collection[terms_of_service]"], undefined);
  assert.match(p["custom_text[submit][message]"], /14日間の無料期間のあと、月300円（税込）/);
  assert.ok(p.success_url.startsWith(config.worker_url) && p.cancel_url.startsWith(config.worker_url));
}));

test("無料期間を使った人（Webhook で記録）の2回目の申込みには無料期間を付けない", withMode("test", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  const sessions = stripeFake();
  await reg(env, "U1");
  await handleStripeEvent(env, completed("U1"));
  assert.ok(await env.DB.prepare("SELECT 1 FROM trial_uses WHERE user_id = 'U1' AND mode = 'test'").first());
  // 解約して無料に戻ったあと、もう一度申し込む
  await env.DB.prepare("UPDATE users SET plan = 'free', sub_status = 'canceled' WHERE user_id = 'U1'").run();
  const st = await (await route(post("/api/plan", { idToken: "U1" }), env)).json();
  assert.equal(st.trial, false);
  const r = await checkout(env, "U1", { plan: "annual", trial: false });
  assert.equal(r.status, 200);
  const p = sessions[0].params;
  assert.equal(p["subscription_data[trial_period_days]"], undefined);
  assert.equal(p["line_items[0][price]"], "price_test_a");
  assert.match(p["custom_text[submit][message]"], /お申し込みの日に年3,000円（税込）を請求/);
  // 別のユーザーは初めてなので付く
  await reg(env, "U2");
  await checkout(env, "U2", { trial: true });
  assert.equal(sessions[1].params["subscription_data[trial_period_days]"], "14");
}));

test("表示した無料期間と条件が違えば作らずに、正しい条件を返す", withMode("test", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  const sessions = stripeFake();
  await reg(env, "U1");
  await env.DB.prepare("INSERT INTO trial_uses (user_id, mode, used_at) VALUES ('U1', 'test', '2026-01-01T00:00:00Z')").run();
  const r = await checkout(env, "U1", { trial: true });
  assert.equal(r.status, 409);
  assert.equal((await r.json()).trial, false);
  assert.equal(sessions.length, 0);
}));

test("test で使った無料期間は live の判定に数えない", withMode("live", async () => {
  const { env } = setup({ env: { STRIPE_SECRET_KEY: "sk_live_abc", STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  const sessions = stripeFake();
  await reg(env, "U1");
  await env.DB.prepare("INSERT INTO trial_uses (user_id, mode, used_at) VALUES ('U1', 'test', '2026-01-01T00:00:00Z')").run();
  const r = await checkout(env, "U1", { trial: true });
  assert.equal(r.status, 200);
  const p = sessions[0].params;
  assert.equal(sessions[0].key, "Bearer sk_live_abc");
  assert.equal(p["subscription_data[trial_period_days]"], "14");
  assert.equal(p["consent_collection[terms_of_service]"], "required");  // live は同意必須
  assert.equal(p["line_items[0][price]"], "price_live_m");
  await handleStripeEvent(env, completed("U1", true));
  assert.ok(await env.DB.prepare("SELECT 1 FROM trial_uses WHERE user_id = 'U1' AND mode = 'live'").first());
}));

test("18歳以上の確認・規約への同意がない、未成年、契約中、終了予告中は作らない", withMode("test", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  const sessions = stripeFake();
  await reg(env, "U1");
  assert.equal((await checkout(env, "U1", { adult: false })).status, 400);
  assert.equal((await checkout(env, "U1", { agree: false })).status, 400);
  assert.equal((await checkout(env, "U1", { agree: "yes" })).status, 400);
  assert.equal((await checkout(env, "U1", { plan: "weekly" })).status, 400);
  assert.equal((await checkout(env, "bad")).status, 401);
  assert.equal((await checkout(env, "Unknown")).status, 403);           // 友だち追加・登録していない
  await reg(env, "Uteen", { ...STAGE1, age_band: "16〜17歳" });
  assert.equal((await checkout(env, "Uteen")).status, 403);
  await env.DB.prepare("UPDATE users SET plan = 'paid', sub_status = 'trialing' WHERE user_id = 'U1'").run();
  assert.equal((await checkout(env, "U1")).status, 409);
  await reg(env, "U3");
  await env.DB.prepare("INSERT INTO settings (key, value, updated_at) VALUES ('shutdown', ?, '2026-12-01T00:00:00Z')")
    .bind(JSON.stringify({ end_date: "2027-02-01", free_stop: "2027-01-10", mode: "wind_down" })).run();
  assert.equal((await checkout(env, "U3")).status, 403);
  assert.equal(sessions.length, 0);
}));

test("鍵や価格IDが無い・モードと違う鍵のときは作らない", withMode("live", async () => {
  const { env } = setup({ env: { STRIPE_SECRET_KEY: "sk_test_wrong" } });
  const sessions = stripeFake();
  await reg(env, "U1");
  assert.equal((await checkout(env, "U1")).status, 503);
  assert.equal(sessions.length, 0);
  assert.equal(stripeSecret({ STRIPE_SECRET_KEY: "sk_live_x" }, "live"), "sk_live_x");
  assert.equal(stripeSecret({ STRIPE_SECRET_KEY: "sk_live_x" }, "test"), null);
  assert.equal(stripeSecret({ STRIPE_SECRET_KEY: "sk_live_x", STRIPE_TEST_SECRET_KEY: "sk_test_y" }, "test"), "sk_test_y");
}));

test("Checkout の説明文：言い切りなし・返金なし・18歳以上", () => {
  for (const plan of ["monthly", "annual"]) {
    for (const trial of [true, false]) {
      const m = submitMessage(plan, trial);
      assert.match(m, /日割り・月割りの返金はなく/);
      assert.match(m, /18歳以上/);
      assert.doesNotMatch(m, /必ず|誰でも/);
    }
  }
  const p = sessionParams({ uid: "U", plan: "annual", trial: false, mode: "test", price: "price_x" });
  assert.equal(p.customer, undefined);
  assert.equal(p.locale, "ja");
});

test("無料期間の記録は「データ削除」では消えず、7年で消える", async () => {
  const { env } = setup();
  await reg(env, "U1");
  await env.DB.prepare("INSERT INTO trial_uses (user_id, mode, used_at) VALUES ('U1', 'live', '2026-01-01T00:00:00Z'), ('Uold', 'live', '2019-12-01T00:00:00Z')").run();
  await answerMenu(env, "U1", "データ削除");
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM users WHERE user_id = 'U1'").first("n"), 0);
  assert.ok(await env.DB.prepare("SELECT 1 FROM trial_uses WHERE user_id = 'U1'").first());
  await pruneBlocked(env, "2027-01-01");
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM trial_uses WHERE user_id = 'Uold'").first("n"), 0);
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM trial_uses").first("n"), 1);
});

test("(1) 申し込み直しは前の Stripe 顧客を使う（同じモードだけ）。Stripe で消えていたら作り直す", withMode("test", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  const sessions = stripeFake();
  await reg(env, "U1");
  assert.equal((await checkout(env, "U1", { trial: true })).status, 200);
  assert.equal(sessions[0].params.customer, undefined);                     // 初めては Stripe が顧客を作る
  await handleStripeEvent(env, completed("U1"));
  const u = await env.DB.prepare("SELECT stripe_customer, stripe_customer_mode FROM users WHERE user_id = 'U1'").first();
  assert.deepEqual({ ...u }, { stripe_customer: "cus_1", stripe_customer_mode: "test" });
  await env.DB.prepare("UPDATE users SET plan = 'free', sub_status = 'canceled' WHERE user_id = 'U1'").run();
  await checkout(env, "U1", { trial: false });
  assert.equal(sessions[1].params.customer, "cus_1");                      // 同じ顧客
  // live の申込みには test の顧客を使わない
  await env.DB.prepare("UPDATE users SET stripe_customer_mode = 'live' WHERE user_id = 'U1'").run();
  await checkout(env, "U1", { trial: false });
  assert.equal(sessions[2].params.customer, undefined);
  // Stripe 側で顧客が消えていたら、顧客なしで作り直す
  await env.DB.prepare("UPDATE users SET stripe_customer_mode = 'test', stripe_customer = 'cus_gone' WHERE user_id = 'U1'").run();
  const base = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const p = Object.fromEntries(new URLSearchParams(init.body || ""));
    if (String(url).endsWith("/checkout/sessions") && p.customer === "cus_gone") {
      sessions.push({ params: p });
      return new Response(JSON.stringify({ error: { code: "resource_missing", param: "customer", message: "No such customer" } }), { status: 400 });
    }
    return base(url, init);
  };
  try {
    assert.equal((await checkout(env, "U1", { trial: false })).status, 200);
  } finally { globalThis.fetch = base; }
  assert.deepEqual(sessions.slice(-2).map((s) => s.params.customer), ["cus_gone", undefined]);
  assert.equal(await env.DB.prepare("SELECT stripe_customer FROM users WHERE user_id = 'U1'").first("stripe_customer"), null);
}));
