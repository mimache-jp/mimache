import test from "node:test";
import assert from "node:assert/strict";
import { setup, post, STAGE1 } from "./helpers.mjs";
import { route } from "../src/index.js";
import { answerMenu } from "../src/webhook.js";
import { handleStripeEvent, invoiceSubscription, StripeRetry } from "../src/stripe.js";
import { hmac } from "../src/util.js";
import { stripeMode } from "../src/checkout.js";

const T = 1800000000; // 2027-01-15 08:00 UTC
const subObj = (id, status, extra = {}) => ({
  id, object: "subscription", customer: "cus_new", status, trial_end: status === "trialing" ? T : null,
  items: { data: [{ price: { recurring: { interval: "month" } }, current_period_end: T }] }, ...extra,
});

// Stripe の偽物：サブスクリプションと、サブスクリプションから引く Checkout Session
function stripeFake({ subs = {}, sessions = {}, fail = false } = {}) {
  const base = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.startsWith("https://api.stripe.com/v1/")) {
      calls.push(u);
      if (fail) return new Response(JSON.stringify({ error: { message: "boom" } }), { status: 500 });
      const m = u.match(/\/subscriptions\/([^?]+)(?:\?.*)?$/);
      if (m) return subs[m[1]] ? new Response(JSON.stringify(subs[m[1]]), { status: 200 }) : new Response("{}", { status: 404 });
      const s = u.match(/\/checkout\/sessions\?subscription=([^&]+)/);
      if (s) return new Response(JSON.stringify({ data: sessions[s[1]] ? [{ client_reference_id: sessions[s[1]] }] : [] }), { status: 200 });
    }
    return base(url, init);
  };
  return calls;
}

const reg = (env, uid) => route(post("/api/register", { idToken: uid, services: ["amazon"], answers: STAGE1 }), env);
const completed = (id, uid, sub, customer = "cus_new") => ({
  id, type: "checkout.session.completed", livemode: false,
  data: { object: { client_reference_id: uid, customer, subscription: sub } },
});
const userRow = (env, uid) => env.DB.prepare("SELECT * FROM users WHERE user_id = ?").bind(uid).first();

test("申込み完了（無料期間あり）で plan・状態・期間の終わりが入り、「プラン」は契約中の案内を返す。再送しても同じ", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  stripeFake({ subs: { sub_1: subObj("sub_1", "trialing") } });
  await reg(env, "U1");
  const ev = completed("evt_1UlkDy4vs9pGEmAN2Ar77NhV", "U1", "sub_1");
  await handleStripeEvent(env, ev);
  let u = await userRow(env, "U1");
  assert.equal(u.plan, "paid");
  assert.equal(u.sub_status, "trialing");
  assert.equal(u.stripe_customer, "cus_new");
  assert.equal(u.stripe_subscription, "sub_1");
  assert.equal(u.period_end, new Date(T * 1000).toISOString());
  assert.ok(await env.DB.prepare("SELECT 1 FROM trial_uses WHERE user_id = 'U1' AND mode = 'test'").first());
  const r = await answerMenu(env, "U1", "プラン");
  assert.match(r.messages[0].text, /ご利用中です/);
  assert.match(r.messages[0].text, /無料期間中です。2027年1月15日に無料期間が終わり、月300円（税込）の請求が始まります/);
  assert.doesNotMatch(r.messages[0].text, /plan\.html/);
  // 再送
  await handleStripeEvent(env, ev);
  u = await userRow(env, "U1");
  assert.equal(u.plan, "paid");
  const starts = await env.DB.prepare("SELECT COUNT(*) n FROM events WHERE type = 'trial_start'").first("n");
  assert.equal(starts, 1);
});

test("Stripe への問い合わせに失敗したら 500 を返して再送させ、plan を free で上書きしない", async () => {
  const { env } = setup({ env: { STRIPE_SECRET_KEY: "sk_live_abc", STRIPE_WEBHOOK_SECRET: "whsec_test" } });
  stripeFake({ fail: true });
  await reg(env, "U1");
  await env.DB.prepare("UPDATE users SET plan = 'paid', sub_status = 'active' WHERE user_id = 'U1'").run();
  const body = JSON.stringify({ ...completed("evt_x", "U1", "sub_1"), livemode: true });
  const t = Math.floor(Date.now() / 1000);
  const sig = await hmac("whsec_test", `${t}.${body}`, "SHA-256", "hex");
  const res = await route(new Request("https://w/stripe/webhook", { method: "POST", headers: { "stripe-signature": `t=${t},v1=${sig}` }, body }), env);
  assert.equal(res.status, 500);
  assert.equal((await userRow(env, "U1")).plan, "paid");
  await assert.rejects(handleStripeEvent(env, JSON.parse(body)), StripeRetry);
});

test("鍵が無いときも 200 で握りつぶさない", async () => {
  const { env } = setup();
  stripeFake({ subs: { sub_1: subObj("sub_1", "active") } });
  await reg(env, "U1");
  await assert.rejects(handleStripeEvent(env, completed("evt_2", "U1", "sub_1")), StripeRetry);
  assert.equal((await userRow(env, "U1")).plan, "free");
});

test("invoice.paid が申込み完了より先に届いても、Checkout Session から利用者を探して数える。再送では二重に数えない", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  stripeFake({ subs: { sub_2: subObj("sub_2", "active") }, sessions: { sub_2: "U1" } });
  await reg(env, "U1");
  const inv = { id: "evt_inv", type: "invoice.paid", livemode: false,
    data: { object: { customer: "cus_new", amount_paid: 300, parent: { subscription_details: { subscription: "sub_2" } } } } };
  await handleStripeEvent(env, inv);
  await handleStripeEvent(env, inv);  // 再送
  await handleStripeEvent(env, completed("evt_c2", "U1", "sub_2"));
  const u = await userRow(env, "U1");
  assert.equal(u.paid_count, 1);
  assert.equal(u.plan, "paid");
  assert.equal(u.sub_status, "active");
  const pays = (await env.DB.prepare("SELECT user_id FROM events WHERE type = 'payment'").all()).results;
  assert.deepEqual(pays.map((p) => p.user_id), ["U1"]);
  const r = await answerMenu(env, "U1", "プラン");
  assert.match(r.messages[0].text, /次の更新日は2027年1月15日です（月300円（税込））/);
});

test("前の契約（解約済み）の知らせや再送で、いまの契約を上書きしない", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  stripeFake({
    subs: { sub_old: subObj("sub_old", "canceled", { customer: "cus_old" }), sub_new: subObj("sub_new", "active") },
    sessions: { sub_old: "U1", sub_new: "U1" },
  });
  await reg(env, "U1");
  await handleStripeEvent(env, completed("evt_new", "U1", "sub_new"));
  // 前の申込みの完了イベントの再送と、前の契約の終了の知らせ
  await handleStripeEvent(env, completed("evt_old", "U1", "sub_old", "cus_old"));
  await handleStripeEvent(env, { id: "evt_del", type: "customer.subscription.deleted", livemode: false,
    data: { object: subObj("sub_old", "canceled", { customer: "cus_old" }) } });
  const u = await userRow(env, "U1");
  assert.equal(u.plan, "paid");
  assert.equal(u.stripe_subscription, "sub_new");
  assert.equal(u.stripe_customer, "cus_new");
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM events WHERE type = 'cancel'").first("n"), 0);
});

test("解約の手続き済み・未払いのときの「プラン」の返事", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  stripeFake();
  await reg(env, "U1");
  await env.DB.prepare("UPDATE users SET stripe_customer = 'cus_new' WHERE user_id = 'U1'").run();
  await handleStripeEvent(env, { id: "evt_u", type: "customer.subscription.updated", livemode: false,
    data: { object: subObj("sub_1", "active", { cancel_at_period_end: true }), previous_attributes: { cancel_at_period_end: false } } });
  let r = await answerMenu(env, "U1", "プラン");
  assert.match(r.messages[0].text, /解約の手続きが済んでいます。2027年1月15日までお使いいただけ/);
  await handleStripeEvent(env, { id: "evt_u2", type: "customer.subscription.updated", livemode: false,
    data: { object: subObj("sub_1", "past_due") } });
  r = await answerMenu(env, "U1", "プラン");
  assert.match(r.messages[0].text, /お支払いが確認できていません/);
});

test("無料の人への「プラン」：無料期間を使ったかどうかで案内を変える", async () => {
  const { env } = setup();
  await reg(env, "U1");
  await reg(env, "U2");
  await env.DB.prepare("INSERT INTO trial_uses (user_id, mode, used_at) VALUES ('U2', ?, '2026-12-01T00:00:00Z')").bind(stripeMode()).run();
  const a = (await answerMenu(env, "U1", "プラン")).messages[0].altText;
  const b = (await answerMenu(env, "U2", "プラン")).messages[0].altText;
  assert.match(a, /初めてお申し込みの方は、最初の14日間が無料です/);
  assert.doesNotMatch(b, /14日間が無料/);
  assert.match(b, /お申し込みの日から料金がかかります/);
  assert.match(b, /plan\.html/);
});

test("請求書のサブスクリプションIDは、API の版が違っても取れる", () => {
  assert.equal(invoiceSubscription({ subscription: "sub_a" }), "sub_a");
  assert.equal(invoiceSubscription({ parent: { subscription_details: { subscription: "sub_b" } } }), "sub_b");
  assert.equal(invoiceSubscription({ lines: { data: [{ parent: { subscription_item_details: { subscription: "sub_c" } } }] } }), "sub_c");
  assert.equal(invoiceSubscription({}), null);
});

test("test モードで知らない顧客の返金・チャージバックは記録しない（テストクロックでの確認が KPI に混ざらない）", async () => {
  const { setup } = await import("./helpers.mjs");
  const { handleStripeEvent } = await import("../src/stripe.js");
  const { env } = setup();
  await handleStripeEvent(env, { id: "evt_r1", type: "charge.refunded", livemode: false, data: { object: { id: "ch_x", customer: "cus_unknown", amount_refunded: 300 } } });
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM events WHERE type = 'refund'").first("n"), 0);
  await handleStripeEvent(env, { id: "evt_r2", type: "charge.refunded", livemode: true, data: { object: { id: "ch_y", customer: "cus_unknown", amount_refunded: 300 } } });
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM events WHERE type = 'refund'").first("n"), 1);   // 本番（live）の返金は記録する
});
