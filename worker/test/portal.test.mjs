import test from "node:test";
import assert from "node:assert/strict";
import { setup, post, STAGE1 } from "./helpers.mjs";
import { route } from "../src/index.js";
import { config } from "../src/config.js";
import { answerMenu } from "../src/webhook.js";
import { NO_CONTRACT, portalParams } from "../src/portal.js";

function stripeFake({ status = 200 } = {}) {
  const base = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    if (String(url) === "https://api.stripe.com/v1/billing_portal/sessions") {
      calls.push({ key: init.headers.authorization, params: Object.fromEntries(new URLSearchParams(init.body)) });
      return status === 200
        ? new Response(JSON.stringify({ id: "bps_1", url: "https://billing.stripe.com/p/session/test_abc" }), { status })
        : new Response(JSON.stringify({ error: { message: "No such customer" } }), { status });
    }
    return base(url, init);
  };
  return calls;
}

function withMode(mode, fn) {
  return async () => {
    const before = JSON.parse(JSON.stringify(config.stripe));
    config.stripe.active = mode;
    config.stripe[mode].portal_configuration = `bpc_${mode}`;
    try { await fn(); } finally { config.stripe = before; }
  };
}

const reg = (env, uid) => route(post("/api/register", { idToken: uid, services: ["amazon"], answers: STAGE1 }), env);
const paid = (env, uid, customer = "cus_1") =>
  env.DB.prepare("UPDATE users SET plan = 'paid', sub_status = 'active', stripe_customer = ? WHERE user_id = ?").bind(customer, uid).run();
const portal = (env, idToken) => route(post("/api/portal", { idToken }), env);

test("LINE のログインで本人を確かめ、その人の顧客IDでポータルを作って URL を返す（test の鍵）", withMode("test", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc", STRIPE_SECRET_KEY: "sk_live_should_not_use" } });
  const calls = stripeFake();
  await reg(env, "U1");
  await reg(env, "U2");
  await paid(env, "U1", "cus_U1");
  await paid(env, "U2", "cus_U2");
  const r = await portal(env, "U1");
  assert.equal(r.status, 200);
  assert.equal((await r.json()).url, "https://billing.stripe.com/p/session/test_abc");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].key, "Bearer sk_test_abc");
  assert.equal(calls[0].params.customer, "cus_U1");                 // 本人の顧客IDだけ
  assert.equal(calls[0].params.configuration, "bpc_test");
  assert.equal(calls[0].params.return_url, `${config.worker_url}/portal/return.html`);
  assert.ok(await env.DB.prepare("SELECT 1 FROM events WHERE type = 'portal_open' AND user_id = 'U1'").first());
}));

test("live では live の鍵を使う", withMode("live", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc", STRIPE_SECRET_KEY: "sk_live_xyz" } });
  const calls = stripeFake();
  await reg(env, "U1");
  await paid(env, "U1");
  assert.equal((await portal(env, "U1")).status, 200);
  assert.equal(calls[0].key, "Bearer sk_live_xyz");
  assert.equal(calls[0].params.configuration, "bpc_live");
}));

test("本人確認できない・契約がない人にはポータルを作らない", withMode("test", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  const calls = stripeFake();
  await reg(env, "U1");
  assert.equal((await portal(env, "bad")).status, 401);
  assert.equal((await portal(env, "")).status, 401);
  const none = await portal(env, "U1");                              // 無料の人
  assert.equal(none.status, 404);
  assert.equal((await none.json()).message, NO_CONTRACT);
  assert.equal((await portal(env, "Unknown")).status, 404);         // 登録していない人
  // 解約して無料に戻った人（顧客IDは残っている）も「契約がありません」
  await env.DB.prepare("UPDATE users SET plan = 'free', sub_status = 'canceled', stripe_customer = 'cus_old' WHERE user_id = 'U1'").run();
  assert.equal((await portal(env, "U1")).status, 404);
  assert.equal(calls.length, 0);
}));

test("モードに合う鍵が無い・Stripe が失敗したときは URL を返さない", withMode("live", async () => {
  const { env } = setup({ env: { STRIPE_SECRET_KEY: "sk_test_wrong" } });
  const calls = stripeFake();
  await reg(env, "U1");
  await paid(env, "U1");
  assert.equal((await portal(env, "U1")).status, 503);
  assert.equal(calls.length, 0);
  const { env: env2 } = setup({ env: { STRIPE_SECRET_KEY: "sk_live_xyz" } });
  stripeFake({ status: 400 });
  await reg(env2, "U1");
  await paid(env2, "U1");
  const r = await portal(env2, "U1");
  assert.equal(r.status, 502);
  assert.equal((await r.json()).url, undefined);
}));

test("LINE の「解約」：契約のない人には「契約がありません」、契約中の人には LIFF のページ（ログイン画面のURLは出さない）", async () => {
  const { env } = setup();
  await reg(env, "U1");
  const free = (await answerMenu(env, "U1", "解約")).messages[0].text;
  assert.match(free, /みまもりプランの契約がありません/);
  assert.doesNotMatch(free, /https:\/\//);
  await paid(env, "U1");
  const p = (await answerMenu(env, "U1", "解約")).messages[0].text;
  assert.ok(p.includes(`https://liff.line.me/${config.liff_id}/account.html`));
  assert.doesNotMatch(p, /billing\.stripe\.com/);
  const plan = (await answerMenu(env, "U1", "プラン")).messages[0].text;
  assert.ok(plan.includes("/account.html"));
  assert.doesNotMatch(plan, /billing\.stripe\.com\/p\/login/);
});

test("ポータルの設定IDが無いときは Stripe の既定の設定を使う", () => {
  assert.deepEqual(portalParams("cus_1", ""), { customer: "cus_1", return_url: `${config.worker_url}/portal/return.html`, locale: "ja" });
});
