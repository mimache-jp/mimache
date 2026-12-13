// 本番公開の前の仕上げ：テスト環境の記録の片づけ、livemode=false の通知を無視、公開前の事案を流さない、通数の上限
import test from "node:test";
import assert from "node:assert/strict";
import { setup, post } from "./helpers.mjs";
import { route } from "../src/index.js";
import { hmac, jstDate } from "../src/util.js";
import { kpiDaily } from "../src/kpi.js";
import { flushOutbox, monthUsage } from "../src/outbox.js";
import { launchWaitlist } from "../src/waitlist.js";
import { answerMenu } from "../src/webhook.js";
import { launchedAt } from "../src/launch.js";
import { config } from "../src/config.js";

const auth = { authorization: "Bearer deliver-token" };
const multicasts = (sent) => sent.filter((s) => s.url.endsWith("/message/multicast"));
const deliver = (env, kind, i, extra = {}) => route(post("/api/deliver", {
  incident_id: i, service_id: "amazon", kind, free_text: `free-${kind}-${i}`, paid_text: `paid-${kind}-${i}`,
  record: { official_url: "https://x", compensation_status: "あり", has_compensation: true }, ...extra,
}, auth), env);
async function user(env, id, plan = "free", extra = "") {
  await env.DB.prepare(`INSERT INTO users (user_id, created_at, plan, blocked, registered_at${extra ? ", stripe_customer_mode" : ""}) VALUES (?, 'x', ?, 0, 'x'${extra ? ", ?" : ""})`)
    .bind(id, plan, ...(extra ? [extra] : [])).run();
  await env.DB.prepare("INSERT INTO user_services (user_id, service_id) VALUES (?, 'amazon')").bind(id).run();
}
const signed = async (env, obj) => {
  const body = JSON.stringify(obj);
  const t = Math.floor(Date.now() / 1000);
  const sig = await hmac("whsec_test", `${t}.${body}`, "SHA-256", "hex");
  return route(new Request("https://w/stripe/webhook", { method: "POST", headers: { "stripe-signature": `t=${t},v1=${sig}` }, body }), env);
};

test("本番（active=live）では、テスト環境（livemode=false）の通知でプラン・支払い回数・集計を変えない", async () => {
  assert.equal(config.stripe.active, "live");
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc", STRIPE_WEBHOOK_SECRET: "whsec_test" } });
  await user(env, "U1");
  const inv = { id: "evt_t", type: "invoice.paid", livemode: false, data: { object: { id: "in_1", customer: "cus_1", subscription: "sub_1", amount_paid: 300, billing_reason: "subscription_cycle" } } };
  const r = await signed(env, inv);
  assert.equal(r.status, 200);
  assert.equal((await r.json()).ignored, "test_mode");
  assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM events").first("n")), 0);
  const done = { id: "evt_c", type: "checkout.session.completed", livemode: false, data: { object: { client_reference_id: "U1", customer: "cus_1", subscription: "sub_1" } } };
  assert.equal((await signed(env, done)).status, 200);
  assert.equal((await env.DB.prepare("SELECT plan FROM users WHERE user_id = 'U1'").first("plan")), "free");
  // 署名がちがうものは今までどおり断る
  const bad = await route(new Request("https://w/stripe/webhook", { method: "POST", headers: { "stripe-signature": "t=1,v1=00" }, body: "{}" }), env);
  assert.equal(bad.status, 400);
  // 知らない種類の本番の通知（公開前の点検の ping）は、何も変えずに 200
  assert.equal((await signed(env, { id: "evt_p", type: "preflight.ping", livemode: true, data: { object: {} } })).status, 200);
});

test("ダッシュボード：有料会員数・売上は本番の分だけ", async () => {
  const { env } = setup();
  await user(env, "L", "paid", "live");
  await user(env, "T", "paid", "test");
  await env.DB.prepare("UPDATE users SET cycle = 'monthly', sub_status = 'active'").run();
  const at = new Date().toISOString();
  await env.DB.prepare("INSERT INTO events (at, user_id, type, detail) VALUES (?, 'L', 'payment', ?), (?, 'T', 'payment', ?)")
    .bind(at, JSON.stringify({ amount: 300, livemode: true }), at, JSON.stringify({ amount: 3000, livemode: false })).run();
  const row = await kpiDaily(env, jstDate());
  assert.equal(row.paid, 1);
  assert.equal(row.revenue, 300);
  const s = await (await route(new Request("https://w/api/stats", { headers: auth }), env)).json();
  assert.equal(s.paid, 1);
});

test("テスト環境の記録の片づけ：確認モードは件数だけで何も変えず、実行で無料に戻して報酬・支払い・集計から外す", async () => {
  const { env } = setup();
  await user(env, "Uoperator", "paid", "test");
  await user(env, "R", "free");
  await env.DB.prepare("UPDATE users SET cycle = 'annual', sub_status = 'trialing', period_end = '2027-01-12T00:00:00.000Z', stripe_subscription = 'sub_t', stripe_customer = 'cus_t', paid_count = 1, ref_paid = 1, ref_sub = 'sub_t', cancel_at_period_end = 1 WHERE user_id = 'Uoperator'").run();
  await env.DB.prepare("INSERT INTO trial_uses (user_id, mode, used_at) VALUES ('Uoperator', 'test', 'x')").run();
  await env.DB.prepare("INSERT INTO affiliate_rewards (code, referred, kind, amount, status, due_at, created_at) VALUES ('c', 'Uoperator', 'a1', 1500, 'confirmed', 'x', 'x')").run();
  const at = new Date().toISOString();
  await env.DB.prepare("INSERT INTO events (at, user_id, type, detail) VALUES (?, 'Uoperator', 'payment', ?), (?, 'Uoperator', 'trial_start', NULL), (?, 'R', 'register', NULL)")
    .bind(at, JSON.stringify({ amount: 3000, livemode: false }), at, at).run();
  await env.DB.prepare("INSERT INTO kpi_daily (day, paid, revenue, friends, created_at) VALUES ('2026-12-01', 1, 3000, 2, 'x')").run();
  const call = (execute) => route(post("/api/test-cleanup", execute === undefined ? {} : { execute }, auth), env);
  assert.equal((await route(post("/api/test-cleanup", {}), env)).status, 401);

  const check = await (await call()).json();
  assert.equal(check.mode, "check");
  assert.equal(check.counts.users_test, 1);
  assert.equal(check.counts.users_test_paid, 1);
  assert.equal(check.counts.rewards, 1);
  assert.equal(check.counts.rewards_confirmed_yen, 1500);
  assert.equal(check.counts.money_events, 1);
  assert.equal(check.reset_kpi, true);
  assert.equal(check.counts.kpi_days, 1);
  assert.equal((await env.DB.prepare("SELECT plan FROM users WHERE user_id = 'Uoperator'").first("plan")), "paid");   // 何も変えていない
  assert.equal(JSON.stringify(check).includes("Uoperator"), false);                                                   // 利用者の ID は返さない
  assert.equal((await (await call("yes")).json()).mode, "check");                                                    // true 以外は確認だけ

  const done = await (await call(true)).json();
  assert.equal(done.mode, "executed");
  const u = await env.DB.prepare("SELECT * FROM users WHERE user_id = 'Uoperator'").first();
  assert.deepEqual([u.plan, u.cycle, u.sub_status, u.period_end, u.stripe_subscription, u.cancel_at_period_end, u.stripe_customer, u.stripe_customer_mode, u.paid_count, u.ref_paid, u.ref_sub],
    ["free", null, null, null, null, 0, null, null, 0, 0, null]);
  assert.equal((await env.DB.prepare("SELECT status FROM affiliate_rewards").first("status")), "void");
  assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM events WHERE type IN ('payment', 'trial_start')").first("n")), 0);
  assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM events WHERE type = 'register'").first("n")), 1);
  const k = await env.DB.prepare("SELECT paid, revenue, friends FROM kpi_daily").first();
  assert.deepEqual([k.paid, k.revenue, k.friends], [0, 0, 2]);
  assert.ok(await env.DB.prepare("SELECT 1 FROM trial_uses WHERE mode = 'test'").first());                         // 残す
  // 運営者の「プラン」への返信は、無料の人向け（14日間無料の案内つき）
  assert.equal(done.operator.plan, "free");
  assert.equal(done.operator.trial_offered, true);
  const reply = await answerMenu(env, "Uoperator", "プラン");
  assert.equal(reply.messages[0].type, "flex");
  assert.match(JSON.stringify(reply.messages[0]), /14日間が無料/);
  assert.doesNotMatch(JSON.stringify(reply.messages[0]), /ご利用中です/);
  // 2回目は対象なし
  assert.equal((await (await call(true)).json()).counts.users_test, 0);
});

test("公開前に確かめた事案は、公開後に push しない。公開後の新しい事案と続報は送る", async () => {
  const { env, sent } = setup();
  await user(env, "p", "paid", "live");
  await user(env, "f", "free");
  // 公開前（DRY_RUN=1）に確かめた事案
  const dry = { ...env, DRY_RUN: "1" };
  await deliver(dry, "alert", "OLD");
  assert.equal(multicasts(sent).length, 0);
  assert.equal(await launchedAt(env), null);
  await env.DB.prepare("UPDATE incidents SET first_seen_at = '2026-01-01T00:00:00.000Z'").run();   // 公開より前の日時
  // 公開（DRY_RUN=0）
  const r = await (await deliver(env, "alert", "OLD")).json();
  assert.equal(r.held, "before_launch");
  assert.ok(await launchedAt(env));
  assert.equal((await deliver(env, "reminder", "OLD")).status, 200);
  assert.equal((await deliver(env, "correction", "OLD")).status, 200);
  assert.equal(multicasts(sent).length, 0);
  // 事案の行は保存される（「あなたの状況」で見られる）
  assert.ok(await env.DB.prepare("SELECT 1 FROM incidents WHERE id = 'OLD'").first());
  // 公開後に出た続報は送る
  await deliver(env, "followup_application", "OLD");
  assert.equal(multicasts(sent).length, 1);
  // 公開後の新しい事案は送る
  const n = await (await deliver(env, "alert", "NEW")).json();
  assert.equal(n.held, undefined);
});

test("公開前に「あとで送る」に回った分は、公開後に送らない", async () => {
  const { env, sent } = setup();
  await user(env, "f", "free");
  await env.DB.prepare("INSERT INTO outbox (user_id, created_at, day, priority, kind, incident_id, text) VALUES ('f', '2026-01-01T00:00:00.000Z', '2026-01-01', 2, 'alert', 'X', 'old')").run();
  await env.DB.prepare("INSERT INTO settings (key, value, updated_at) VALUES ('launched_at', '2026-06-01T00:00:00.000Z', 'x')").run();
  await flushOutbox(env);
  assert.equal(multicasts(sent).length, 0);
  assert.equal((await env.DB.prepare("SELECT status FROM outbox").first("status")), "skipped");
});

test("公開の初日から：1人1日1通と、今月の通数の上限（LINE が数えた数も見る）が効く", async () => {
  // LINE が数えた今月の通数がすでに上限（200通）
  const { env, sent } = setup({ lineResponse: { totalUsage: 200, type: "limited", value: 200 } });
  await user(env, "p", "paid", "live");
  await user(env, "f", "free");
  for (let i = 0; i < 3; i++) await deliver(env, "alert", `N${i}`);
  // 1日1通：有料の人にも、すぐ送るのは1件目だけ（2件目からはまとめ送りに回る）
  assert.equal(multicasts(sent).filter((m) => m.body.to.includes("p")).length, 1);
  // LINE が数えた今月の通数（200）が、みまチェの記録より多ければそちらで数える
  assert.equal((await monthUsage(env)).total, 200);
  // 無料の人へのまとめ送りは、上限に達していれば送らない
  await flushOutbox(env);
  assert.equal(multicasts(sent).filter((m) => m.body.to.includes("f")).length, 0);
  // みまもりプランの開始のお知らせも、今月の残りがなければ送らない（次の回に回す）
  for (const id of ["w1", "w2"]) {
    await user(env, id);
    await env.DB.prepare("INSERT INTO waitlist (user_id, created_at) VALUES (?, 'x')").bind(id).run();
  }
  assert.equal(await launchWaitlist(env), 0);
  assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM waitlist WHERE notified_at IS NULL").first("n")), 2);
});

test("開始のお知らせは、今月の残りの通数の中だけで送る", async () => {
  const { env, sent } = setup({ lineResponse: { totalUsage: 198, type: "limited", value: 200 } });
  for (const id of ["w1", "w2", "w3"]) {
    await user(env, id);
    await env.DB.prepare("INSERT INTO waitlist (user_id, created_at) VALUES (?, 'x')").bind(id).run();
  }
  assert.equal(await launchWaitlist(env), 2);
  assert.equal(multicasts(sent).at(-1).body.to.length, 2);
  assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM waitlist WHERE notified_at IS NULL").first("n")), 1);
  assert.equal((await env.DB.prepare("SELECT messages FROM deliveries WHERE kind = 'waitlist_launch'").first("messages")), 2);
});

test("公開の瞬間の件数（launch-audit）は件数だけを返す", async () => {
  const { env } = setup({ lineResponse: { totalUsage: 5, type: "limited", value: 200 } });
  await user(env, "f", "free");
  await env.DB.prepare("INSERT INTO waitlist (user_id, created_at) VALUES ('f', 'x')").run();
  const a = await (await route(post("/api/launch-audit", {}, auth), env)).json();
  assert.equal(a.waitlist_to_send, 1);
  assert.equal(a.friends, 1);
  assert.equal(a.line_quota, 200);
  assert.equal(JSON.stringify(a).includes("\"f\""), false);
});

test("片づけ：モードの記録より前の契約（モードが空）は、本番の Stripe にないと確かめられた人だけを対象にする", async () => {
  const { env } = setup({ env: { STRIPE_SECRET_KEY: "sk_live_abc" } });
  const line = globalThis.fetch;
  // sub_test・cus_test は本番にない（404）。sub_live は本番にある。sub_err は確かめられない（500）
  globalThis.fetch = async (url, init) => {
    const u = String(url);
    if (!u.startsWith("https://api.stripe.com/")) return line(url, init);
    if (/sub_live/.test(u)) return new Response("{}", { status: 200 });
    if (/sub_err/.test(u)) return new Response("{}", { status: 500 });
    return new Response(JSON.stringify({ error: { code: "resource_missing" } }), { status: 404 });
  };
  for (const [id, sub] of [["Uoperator", "sub_test"], ["L", "sub_live"], ["E", "sub_err"]]) {
    await user(env, id, "paid");
    await env.DB.prepare("UPDATE users SET stripe_subscription = ?, stripe_customer = ?, sub_status = 'trialing' WHERE user_id = ?").bind(sub, `cus_${sub}`, id).run();
  }
  const check = await (await route(post("/api/test-cleanup", {}, auth), env)).json();
  assert.deepEqual([check.counts.users_test, check.counts.users_no_mode_checked, check.counts.users_unverified], [1, 3, 1]);
  assert.equal(check.operator.plan, "paid");
  await route(post("/api/test-cleanup", { execute: true }, auth), env);
  const plans = Object.fromEntries((await env.DB.prepare("SELECT user_id, plan FROM users").all()).results.map((r) => [r.user_id, r.plan]));
  assert.deepEqual(plans, { Uoperator: "free", L: "paid", E: "paid" });
  globalThis.fetch = line;
});
