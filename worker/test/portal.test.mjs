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

// ── 解約の前の確認画面（account.html）──
import { accountInfo, cancelReasonCounts, CANCEL_REASONS, soonDeadlines } from "../src/portal.js";
import { loadDashboard, renderDashboard } from "../src/admin.js";

function stripeFull({ sub = { id: "sub_1", customer: "cus_1", status: "active", items: { data: [{ id: "si_1" }] } } } = {}) {
  const base = globalThis.fetch;
  const sessions = [];
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u === "https://api.stripe.com/v1/billing_portal/sessions") {
      sessions.push(Object.fromEntries(new URLSearchParams(init.body)));
      return new Response(JSON.stringify({ url: "https://billing.stripe.com/p/session/test_abc" }), { status: 200 });
    }
    if (u.startsWith("https://api.stripe.com/v1/subscriptions/")) return new Response(JSON.stringify(sub), { status: 200 });
    if (u.startsWith("https://api.stripe.com/v1/subscriptions?customer=")) return new Response(JSON.stringify({ data: [sub] }), { status: 200 });
    return base(url, init);
  };
  return sessions;
}
const account = (env, idToken) => route(post("/api/account", { idToken }), env);
const addIncident = (env, id, service, deadline, kind = "alert") =>
  env.DB.prepare("INSERT INTO incidents (id, service_id, official_url, deadline, free_text, paid_text, kind, updated_at) VALUES (?, ?, 'https://x', ?, 'f', 'p', ?, '2026-12-01T00:00:00Z')")
    .bind(id, service, deadline, kind).run();

test("確認画面：申請期限が近い見舞金・補償（件数と直近1件）、年払いへの切り替えは月払いの人だけ、理由の選択肢", withMode("test", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  config.stripe.test.price_annual = "price_a";
  await reg(env, "U1");
  await paid(env, "U1");
  await env.DB.prepare("UPDATE users SET cycle = 'monthly', period_end = '2027-01-15T08:00:00Z' WHERE user_id = 'U1'").run();
  const today = new Date().toISOString().slice(0, 10);
  const plus = (n) => new Date(Date.now() + n * 864e5).toISOString().slice(0, 10);
  await addIncident(env, "i1", "amazon", plus(20));
  await addIncident(env, "i2", "amazon", plus(5));
  await addIncident(env, "i3", "amazon", plus(3), "leak");      // 漏えいは数えない
  await addIncident(env, "i4", "amazon", plus(60));             // 30日より先
  await addIncident(env, "i5", "amazon", plus(2));              // 申請済みにした件
  await addIncident(env, "i6", "rakuten", plus(1));             // 登録していないサービス
  await env.DB.prepare("INSERT INTO statuses (user_id, incident_id, status, updated_at) VALUES ('U1', 'i5', 'applied', ?)").bind(today).run();
  const info = await (await account(env, "U1")).json();
  assert.equal(info.contract, true);
  assert.equal(info.deadlines.count, 2);
  assert.equal(info.deadlines.next.deadline, plus(5));
  assert.ok(info.deadlines.next.name && info.deadlines.next.name !== "amazon");  // 社名で出す
  assert.equal(info.can_switch_annual, true);
  assert.deepEqual(info.reasons.map((r) => r.key), CANCEL_REASONS.map((r) => r.key));
  await env.DB.prepare("UPDATE users SET cycle = 'annual' WHERE user_id = 'U1'").run();
  assert.equal((await (await account(env, "U1")).json()).can_switch_annual, false);
  // 契約のない人・本人確認できない人
  await reg(env, "U2");
  assert.deepEqual(await (await account(env, "U2")).json(), { contract: false, message: NO_CONTRACT });
  assert.equal((await account(env, "bad")).status, 401);
  assert.equal((await soonDeadlines(env, "U2")).count, 3);     // 申請済みにしたのは U1 だけ
  assert.equal((await soonDeadlines(env, "Unknown")).count, 0);
}));

test("「解約手続きへ進む」：解約の画面を直接開き、選んだ理由をだれのものか分からない形で残す（理由なしでも進める）", withMode("test", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  const sessions = stripeFull();
  await reg(env, "U1");
  await paid(env, "U1");
  await env.DB.prepare("UPDATE users SET cycle = 'monthly', stripe_subscription = 'sub_1' WHERE user_id = 'U1'").run();
  const r = await route(post("/api/portal", { idToken: "U1", flow: "cancel", reason: "price" }), env);
  assert.equal(r.status, 200);
  const p = sessions[0];
  assert.equal(p.customer, "cus_1");
  assert.equal(p["flow_data[type]"], "subscription_cancel");
  assert.equal(p["flow_data[subscription_cancel][subscription]"], "sub_1");
  assert.equal(p["flow_data[after_completion][redirect][return_url]"], `${config.worker_url}/portal/return.html`);
  const rows = (await env.DB.prepare("SELECT * FROM cancel_reasons").all()).results;
  assert.equal(rows.length, 1);
  assert.equal(rows[0].reason, "price");
  assert.equal(rows[0].cycle, "monthly");
  assert.ok(!("user_id" in rows[0]));
  // 理由なし・知らない理由は保存しないが、手続きには進める
  assert.equal((await route(post("/api/portal", { idToken: "U1", flow: "cancel" }), env)).status, 200);
  assert.equal((await route(post("/api/portal", { idToken: "U1", flow: "cancel", reason: "<script>" }), env)).status, 200);
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM cancel_reasons").first("n"), 1);
  // 解約の手続き済みなら、通常のポータル（取り消し・支払い方法の変更）
  await env.DB.prepare("UPDATE users SET cancel_at_period_end = 1 WHERE user_id = 'U1'").run();
  await route(post("/api/portal", { idToken: "U1", flow: "cancel" }), env);
  assert.equal(sessions.at(-1)["flow_data[type]"], undefined);
}));

test("年払いへの切り替え：月払いの人だけ、切り替えの確認画面を開く", withMode("test", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  const sessions = stripeFull();
  config.stripe.test.price_annual = "price_a";
  await reg(env, "U1");
  await paid(env, "U1");
  await env.DB.prepare("UPDATE users SET cycle = 'monthly' WHERE user_id = 'U1'").run();   // サブスクリプションIDは Stripe から探す
  assert.equal((await route(post("/api/portal", { idToken: "U1", flow: "annual" }), env)).status, 200);
  const p = sessions[0];
  assert.equal(p["flow_data[type]"], "subscription_update_confirm");
  assert.equal(p["flow_data[subscription_update_confirm][subscription]"], "sub_1");
  assert.equal(p["flow_data[subscription_update_confirm][items][0][id]"], "si_1");
  assert.equal(p["flow_data[subscription_update_confirm][items][0][price]"], "price_a");
  await env.DB.prepare("UPDATE users SET cycle = 'annual' WHERE user_id = 'U1'").run();
  assert.equal((await route(post("/api/portal", { idToken: "U1", flow: "annual" }), env)).status, 409);
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM cancel_reasons").first("n"), 0);
}));

test("ダッシュボードに解約理由の集計を出す（以前の Stripe のポータルの理由も合わせる）", async () => {
  const { env } = setup();
  const now = new Date().toISOString();
  await env.DB.prepare("INSERT INTO cancel_reasons (at, month, reason, cycle) VALUES (?, '2026-12', 'price', 'monthly'), (?, '2026-12', 'price', 'annual'), (?, '2026-12', 'pause', 'monthly'), ('2024-01-01T00:00:00Z', '2024-01', 'few', 'monthly')")
    .bind(now, now, now).run();
  await env.DB.prepare("INSERT INTO events (at, type, detail) VALUES (?, 'cancel_reason', ?)").bind(now, JSON.stringify({ feedback: "too_expensive" })).run();
  const c = await cancelReasonCounts(env);
  assert.deepEqual(c, { "料金が合わない": 3, "しばらく使わない": 1 });
  const html = renderDashboard(await loadDashboard(env));
  assert.ok(html.includes("解約理由"));
  assert.ok(html.includes("料金が合わない"));
});

test("確認画面は1つだけ：解約のボタンが常に見え、不安をあおる言葉を使わない", async () => {
  const { readFile } = await import("node:fs/promises");
  const t = await readFile(new URL("../../docs/liff/account.html", import.meta.url), "utf8");
  assert.match(t, /<button class="go" id="go">解約手続きへ進む<\/button>/);
  assert.match(t, /\.bar\{position:fixed;[^}]*bottom:0/);        // 画面の下に固定して常に見える
  assert.match(t, /\.go\{background:var\(--teal\);color:#fff/);   // はっきりした色（共通のデザインの主色）
  assert.match(t, /button\{width:100%;min-height:56px/);          // ほかのボタンと同じ大きさ
  assert.doesNotMatch(t, /本当に|損をします|もったいない|後悔|二度と|失います|今だけ|見逃す/);
  assert.match(t, /選ばなくても手続きに進めます/);
  assert.doesNotMatch(t, /confirm\(/);                            // 追加の確認ダイアログを出さない
});
