import test from "node:test";
import assert from "node:assert/strict";
import { setup, post, STAGE1 } from "./helpers.mjs";
import { route } from "../src/index.js";
import { handleStripeEvent } from "../src/stripe.js";
import { cohortsFor, kpiDaily, kpiMonthly, pruneEvents, dayRange } from "../src/kpi.js";
import { nightly, checkUsage } from "../src/cron.js";
import { countingDB, overLimit } from "../src/usage.js";
import { jstDate } from "../src/util.js";

const sub = (status, interval, end) => ({
  customer: "cus_1", status, items: { data: [{ price: { recurring: { interval } }, current_period_end: Math.floor(Date.parse(end) / 1000) }] },
});

test("操作がすべて日時つきで1行ずつ残る", async () => {
  const { env } = setup();
  await route(post("/api/me", { idToken: "U1" }), env);
  await route(post("/api/register", { idToken: "U1", services: ["amazon", "mercari"], answers: STAGE1 }), env);
  await route(post("/api/register", { idToken: "U1", services: ["amazon"] }), env);
  await route(post("/api/event", { idToken: "U1", type: "plan" }), env);
  await route(post("/api/event", { idToken: "U1", type: "checkout", plan: "annual" }), env);
  assert.equal((await route(post("/api/event", { idToken: "U1", type: "hack" }), env)).status, 400);
  const types = (await env.DB.prepare("SELECT type FROM events ORDER BY id").all()).results.map((r) => r.type);
  assert.deepEqual(types.filter((t) => !["status_view", "upsell_show"].includes(t)), ["form_open", "register", "service_add", "service_add", "register", "service_remove", "plan_open", "checkout_click"]);
  assert.ok(types.includes("status_view"));                                    // 登録の完了画面で「あなたの状況」を見た（追加 B の7）
  const at = await env.DB.prepare("SELECT at FROM events LIMIT 1").first("at");
  assert.match(at, /^\d{4}-\d\d-\d\dT/);
});

test("Stripe：無料期間の開始・支払い・返金を記録し、有料開始日・解約日を残す", async () => {
  const { env } = setup();
  await route(post("/api/register", { idToken: "U1", services: [], answers: STAGE1 }), env);
  await env.DB.prepare("UPDATE users SET stripe_customer = 'cus_1' WHERE user_id = 'U1'").run();
  await handleStripeEvent(env, { type: "customer.subscription.updated", data: { object: sub("trialing", "year", "2027-01-01T00:00:00Z") } });
  await handleStripeEvent(env, { type: "invoice.paid", data: { object: { customer: "cus_1", amount_paid: 3000 } } });
  await handleStripeEvent(env, { type: "charge.refunded", data: { object: { customer: "cus_1", amount_refunded: 1500 }, previous_attributes: { amount_refunded: 500 } } });
  await handleStripeEvent(env, { type: "customer.subscription.deleted", data: { object: sub("canceled", "year", "2027-01-01T00:00:00Z") } });
  const ev = (await env.DB.prepare("SELECT type, detail FROM events WHERE type IN ('trial_start','payment','refund','cancel') ORDER BY id").all()).results;
  assert.deepEqual(ev.map((e) => e.type), ["trial_start", "payment", "refund", "cancel"]);
  assert.equal(JSON.parse(ev[2].detail).amount, 1000);
  const u = await env.DB.prepare("SELECT * FROM users WHERE user_id = 'U1'").first();
  assert.ok(u.paid_started_at);
  assert.ok(u.canceled_at);
  assert.equal(u.plan, "free");
});

test("配信ごとに件数・種類・対象サービスを残す（試運転でも記録、送信はしない）", async () => {
  const { env, sent } = setup({ env: { DRY_RUN: "1" } });
  const body = { incident_id: "i1", service_id: "amazon", kind: "alert", free_text: "f", paid_text: "p" };
  await route(post("/api/deliver", body, { authorization: "Bearer deliver-token" }), env);
  assert.equal(sent.filter((s) => s.url.includes("/message/")).length, 0);
  const d = await env.DB.prepare("SELECT * FROM deliveries").first();
  assert.equal(d.kind, "alert");
  assert.equal(d.service_id, "amazon");
  assert.equal(d.dry_run, 1);
});

test("毎晩の集計：その日の events だけを読み、MRR と前受金を出す", async () => {
  const { env } = setup();
  const now = Date.now();
  for (const [uid, cycle, status] of [["A", "annual", "active"], ["B", "monthly", "active"], ["C", "monthly", "trialing"]]) {
    await route(post("/api/register", { idToken: uid, services: ["amazon"], answers: STAGE1 }), env);
    await env.DB.prepare("UPDATE users SET plan = 'paid', cycle = ?, sub_status = ?, period_end = ? WHERE user_id = ?")
      .bind(cycle, status, new Date(now + 200 * 864e5).toISOString(), uid).run();
  }
  // 前日の events は数えない
  await env.DB.prepare("INSERT INTO events (at, user_id, type) VALUES (?, 'X', 'follow')").bind(new Date(now - 3 * 864e5).toISOString()).run();
  await env.DB.prepare("INSERT INTO events (at, user_id, type, detail) VALUES (?, 'A', 'payment', '{\"amount\":3000,\"livemode\":true}')").bind(new Date().toISOString()).run();
  const row = await kpiDaily(env, jstDate());
  assert.equal(row.friends, 3);
  assert.equal(row.friends_new, 0);
  assert.equal(row.registers, 3);
  assert.equal(row.paid, 3);
  assert.equal(row.trialing, 1);
  assert.equal(row.mrr, 250 + 300);
  assert.ok(row.deferred >= 1500 && row.deferred <= 3000 + 300);
  assert.equal(row.revenue, 3000);
  const b = JSON.parse(row.breakdown);
  assert.equal(b.services.amazon, 3);
  assert.equal(b.age["30代"], 3);
});

test("kpi_monthly に前月分を保存する（最初の月から）", async () => {
  const { env } = setup();
  const days = ["2026-11-30", "2026-12-01", "2026-12-31"];
  const vals = [[10, 0, 0, 0, 0], [12, 2, 1, 1000, 1], [15, 3, 2, 600, 2]];
  for (let i = 0; i < 3; i++) {
    const [friends, fnew, paid, revenue, starts] = vals[i];
    await env.DB.prepare("INSERT INTO kpi_daily (day, friends, friends_new, blocks, paid, paid_starts, cancels, revenue, refunds, messages, mrr, deferred, created_at) VALUES (?, ?, ?, 0, ?, ?, 0, ?, 0, 5, 300, 0, 'x')")
      .bind(days[i], friends, fnew, paid, starts, revenue).run();
  }
  const m = await kpiMonthly(env, "2026-12");
  const saved = await env.DB.prepare("SELECT * FROM kpi_monthly WHERE month = '2026-12'").first();
  assert.equal(saved.friends, 15);
  assert.equal(saved.friends_new, 5);
  assert.equal(saved.friends_net, 5);
  assert.equal(saved.revenue, 1600);
  assert.equal(saved.paid_new, 3);
  assert.equal(saved.costs, 0);           // config/costs.json の 2026-12
  assert.equal(saved.profit, 1600);
  assert.equal(m.line_plan, "communication");
});

test("コホート：登録月ごとの人数・継続・有料を、その月の分だけ足す", async () => {
  const { env } = setup();
  await env.DB.prepare("INSERT INTO users (user_id, created_at, blocked, plan) VALUES ('a', '2026-10-05T00:00:00Z', 0, 'paid'), ('b', '2026-10-06T00:00:00Z', 1, 'free'), ('c', '2026-11-02T00:00:00Z', 0, 'free')").run();
  await cohortsFor(env, "2026-11");
  const rows = (await env.DB.prepare("SELECT * FROM cohorts ORDER BY cohort").all()).results;
  assert.deepEqual(rows.map((r) => [r.cohort, r.months_since, r.size, r.active, r.paid]), [["2026-10", 1, 2, 1, 1], ["2026-11", 0, 1, 1, 0]]);
});

test("13か月より古い events は月ごとの件数に置き換えて消す", async () => {
  const { env } = setup();
  await env.DB.prepare("INSERT INTO events (at, type) VALUES ('2025-01-10T00:00:00Z', 'follow'), ('2025-01-11T00:00:00Z', 'follow'), ('2026-12-01T00:00:00Z', 'follow')").run();
  await pruneEvents(env, "2026-12-12");
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM events").first("n"), 1);
  assert.equal(await env.DB.prepare("SELECT n FROM events_monthly WHERE month = '2025-01' AND type = 'follow'").first("n"), 2);
});

test("毎月1日の夜は月次の集計まで動く", async () => {
  const { env } = setup();
  const done = await nightly(env, new Date("2026-12-31T15:00:00Z")); // 2027-01-01 0:00 JST
  assert.ok(done.includes("kpi_daily") && done.includes("kpi_monthly") && done.includes("cohorts") && done.includes("prune"));
  assert.ok(await env.DB.prepare("SELECT 1 FROM kpi_daily WHERE day = '2026-12-31'").first());
  assert.ok(await env.DB.prepare("SELECT 1 FROM kpi_monthly WHERE month = '2026-12'").first());
});

test("使用量：読み書きの行数を数え、無料枠の8割で1日1回だけ運営者に知らせる", async () => {
  const { env, sent } = setup();
  const c = { read: 0, written: 0 };
  const db = countingDB({ prepare: () => ({ bind() { return this; }, all: async () => ({ results: [{ n: 1 }], meta: { rows_read: 7, rows_written: 0 } }), run: async () => ({ meta: { rows_read: 1, rows_written: 2 } }) }) }, c);
  await db.prepare("x").first("n");
  await db.prepare("y").run();
  assert.deepEqual([c.read, c.written], [8, 2]);
  assert.deepEqual(overLimit({ rows_read: 4_000_000, rows_written: 1, size_bytes: 0 }), ["rows_read"]);
  await env.DB.prepare("INSERT INTO usage_daily (day, rows_read, rows_written) VALUES ('2026-12-11', 4500000, 10)").run();
  await checkUsage(env, "2026-12-11");
  await checkUsage(env, "2026-12-11");
  assert.equal(sent.filter((s) => s.url.endsWith("/message/push")).length, 0);   // 急ぎでないので LINE には送らず記録だけ
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM operator_notices WHERE line = 0").first("n"), 1);
});

test("JST の日付の範囲", () => {
  assert.deepEqual(dayRange("2026-12-12"), ["2026-12-11T15:00:00.000Z", "2026-12-12T15:00:00.000Z"]);
});
