import test from "node:test";
import assert from "node:assert/strict";
import { setup, post } from "./helpers.mjs";
import { route } from "../src/index.js";
import { allocate, flushOutbox, pruneOutbox, splitByPriority } from "../src/outbox.js";
import { recommend, planCost, ltv, monthlyPlanCheck, planMessage } from "../src/lineplan.js";
import { answerMenu } from "../src/webhook.js";
import { loadDashboard, renderDashboard } from "../src/admin.js";
import linePlans from "../../config/line_plans.json" with { type: "json" };

const auth = { authorization: "Bearer deliver-token" };
const multicasts = (sent) => sent.filter((s) => s.url.endsWith("/message/multicast"));
const deliverBody = (kind, i = "i1", extra = {}) => ({ incident_id: i, service_id: "amazon", kind, free_text: `free-${kind}-${i}`, paid_text: `paid-${kind}-${i}`, record: { official_url: "https://x" }, ...extra });

async function users(env, list) {
  for (const [id, plan] of list) {
    await env.DB.prepare("INSERT INTO users (user_id, created_at, plan, blocked) VALUES (?, 'x', ?, 0)").bind(id, plan).run();
    await env.DB.prepare("INSERT INTO user_services (user_id, service_id) VALUES (?, 'amazon')").bind(id).run();
  }
}

test("有料の人の見舞金はすぐ、無料の人と漏えい速報は19時のまとめ送りへ", async () => {
  const { env, sent } = setup();
  await users(env, [["p", "paid"], ["f", "free"]]);
  const r = await (await route(post("/api/deliver", deliverBody("alert"), auth), env)).json();
  assert.deepEqual([r.sent_now, r.queued], [1, 1]);
  assert.deepEqual(multicasts(sent)[0].body.to, ["p"]);
  await route(post("/api/deliver", deliverBody("leak", "i2"), auth), env);
  assert.equal(multicasts(sent).length, 1);   // 漏えい速報は有料の人にもすぐには送らない
  const q = (await env.DB.prepare("SELECT user_id, priority FROM outbox ORDER BY id").all()).results;
  assert.deepEqual(q.map((x) => [x.user_id, x.priority]), [["f", 2], ["p", 1], ["f", 4]]);
});

test("19時：1人1回の push に順位の高い順で5個まで。同じ中身の人はまとめて送る", async () => {
  const { env, sent } = setup();
  await users(env, [["f1", "free"], ["f2", "free"], ["f3", "free"]]);
  for (let i = 0; i < 3; i++) await route(post("/api/deliver", deliverBody("leak", `L${i}`), auth), env);   // 漏えい速報は月1通まで → 1人1件
  await env.DB.prepare("DELETE FROM user_services WHERE user_id = 'f3'").run();   // f3 は漏えい速報だけ
  for (let i = 0; i < 6; i++) await route(post("/api/deliver", deliverBody("alert", `A${i}`), auth), env);
  await route(post("/api/deliver", deliverBody("reminder_free", "A0"), auth), env);   // f1・f2 だけ
  const r = await flushOutbox(env, new Date("2026-12-12T10:00:00Z"));
  assert.equal(r.users, 3);
  const m = multicasts(sent);
  assert.equal(m.length, 2);                                     // f1・f2 は同じ中身 → 1回、f3 → 1回
  const both = m.find((x) => x.body.to.length === 2);
  assert.equal(both.body.messages.length, 5);
  assert.deepEqual(both.body.messages.map((x) => x.text), ["free-alert-A0", "free-alert-A1", "free-alert-A2", "free-alert-A3", "free-alert-A4"]);
  const left = (await env.DB.prepare("SELECT status, COUNT(*) n FROM outbox GROUP BY status ORDER BY status").all()).results;
  assert.deepEqual(left.map((x) => [x.status, x.n]), [["sent", 11], ["skipped", 6]]);
  const d = await env.DB.prepare("SELECT * FROM deliveries WHERE kind = 'batch_p2'").first();
  assert.equal(d.messages, 2);                                   // 吹き出しが5個でも1人1通
  assert.equal((await flushOutbox(env)).users, 0);
});

test("枠の配分：有料の人は必ず、取り置きを残し、足りなければ低い順位から止める", () => {
  const u = (id, top) => ({ user_id: id, top });
  const list = [u("a", 4), u("b", 3), u("c", 2), u("d", 1), u("e", 2)];
  const r = allocate(list, { quota: 200, overage: null, used: 195, reserveLeft: 3 });
  assert.deepEqual(r.send.map((x) => x.user_id), ["d", "c"]);     // 残り 200-195-3=2 → d(有料) で1、c で1
  assert.deepEqual(r.skip.map((x) => x.user_id), ["e", "b", "a"]);
  const full = allocate(list, { quota: 200, overage: null, used: 200, reserveLeft: 0 });
  assert.deepEqual(full.send.map((x) => x.user_id), ["d"]);        // 枠が尽きても有料の人には送る
  const std = allocate(list, { quota: 100, overage: 3, used: 100, reserveLeft: 0 });
  assert.deepEqual(std.send.map((x) => x.user_id), ["d", "c", "e", "b"]);   // 超過できるプラン：2・3は届け、4は止める
});

test("サービス終了の予告から30日後は、無料の人のまとめ送りも止まる", async () => {
  const { env, sent } = setup();
  await users(env, [["p", "paid"], ["f", "free"]]);
  await route(post("/api/deliver", deliverBody("leak"), auth), env);
  await route(post("/api/shutdown", { end_date: "2099-01-01", free_stop: "2000-01-01" }, auth), env);
  await flushOutbox(env);
  assert.deepEqual(multicasts(sent).map((m) => m.body.to), [["p"]]);
});

test("止めたお知らせも「受付中」で見られる（漏えい速報は30日）", async () => {
  const { env } = setup();
  await users(env, [["f", "free"]]);
  await route(post("/api/deliver", deliverBody("leak"), auth), env);
  const r = await answerMenu(env, "f", "受付中");
  assert.ok(r.messages.some((m) => m.text === "free-leak-i1"));
});

test("送った・止めたものは7日、待っているものも40日で消す", async () => {
  const { env } = setup();
  const old = new Date(Date.now() - 8 * 864e5).toISOString(), older = new Date(Date.now() - 41 * 864e5).toISOString();
  await env.DB.prepare("INSERT INTO outbox (user_id, created_at, day, priority, kind, text, status) VALUES ('a', ?, 'd', 2, 'alert', 't', 'sent'), ('b', ?, 'd', 2, 'alert', 't', 'queued'), ('c', ?, 'd', 2, 'alert', 't', 'queued')").bind(old, old, older).run();
  await pruneOutbox(env);
  assert.deepEqual((await env.DB.prepare("SELECT user_id FROM outbox").all()).results.map((r) => r.user_id), ["b"]);
});

test("A13 より前の記録も種類から順位に分ける", () => {
  assert.deepEqual(splitByPriority([{ kind: "alert", paid: 2, free: 5 }, { kind: "leak", free: 3 }, { kind: "batch_p3", priority: 3, free: 4 }, { kind: "reminder_free", free: 1 }]),
    { 1: 2, 2: 5, 3: 5, 4: 3 });
});

const plans = linePlans.plans;
const base = { plans, current: "communication", freeCount: 100, convRate: 0.02, avgMonthly: 300, churnRate: 0.05, monthsSinceStart: 6, budget: 5500, mrr: 3000 };

test("プランの勧め：有料の人の分が入らなければ緊急で上位へ", () => {
  const r = recommend({ ...base, need: { 1: 250, 2: 0, 3: 0, 4: 0 } });
  assert.equal(r.action, "upgrade");
  assert.equal(r.urgent, true);
  assert.equal(r.to, "light");
});

test("プランの勧め：見込み人数 × LTV が差額以上なら上位へ、足りなければ止まるお知らせを伝える", () => {
  assert.equal(ltv({ avgMonthly: 300, churnRate: 0.05 }), 5784);   // 300 × 0.964 ÷ 0.05
  assert.equal(planCost(plans[0], 201), null);
  assert.equal(planCost(plans[2], 30010), 15030);
  const need = { 1: 50, 2: 150, 3: 50, 4: 10 };
  const yes = recommend({ ...base, need, freeCount: 1000 });         // 1000 × 0.02 × 5784 ≒ 115,680 ≥ 5,000
  assert.equal(yes.action, "upgrade");
  assert.equal(yes.to, "light");
  const no = recommend({ ...base, need, freeCount: 30 });            // 30 × 0.02 × 5784 ≒ 3,470 < 5,000
  assert.equal(no.action, "stay");
  assert.ok(no.stops.length > 0);
  const early = recommend({ ...base, need, freeCount: 30, monthsSinceStart: 3 });   // 4か月目まで：予算 5,500円 まで
  assert.equal(early.action, "upgrade");
  assert.ok(planMessage(no).includes("切り替えない場合"));
});

test("プランの勧め：漏えい速報のためだけに上位プランは勧めない", () => {
  const r = recommend({ ...base, need: { 1: 50, 2: 50, 3: 50, 4: 500 }, freeCount: 100000 });
  assert.equal(r.action, "stay");
  assert.match(r.stops[0], /順位4/);
});

test("プランの勧め：下位で足りる月が2か月続いたら下げる", () => {
  const args = { ...base, current: "light", need: { 1: 10, 2: 50, 3: 20, 4: 10 } };
  const first = recommend(args);
  assert.equal(first.action, "stay");
  assert.equal(first.cheaperStreak, 1);
  const second = recommend({ ...args, cheaperStreak: first.cheaperStreak });
  assert.equal(second.action, "downgrade");
  assert.equal(second.to, "communication");
});

test("プランの勧め：5か月目以降、LINE の費用が MRR の40%超で元が取れない月が2か月続いたら節約モード", () => {
  const args = { ...base, current: "light", need: { 1: 100, 2: 3000, 3: 500, 4: 0 }, freeCount: 20, mrr: 6000 };
  const first = recommend(args);
  assert.equal(first.saving_mode, undefined);
  const second = recommend({ ...args, unprofitableStreak: first.unprofitableStreak });
  assert.equal(second.saving_mode, true);
  assert.equal(recommend({ ...args, monthsSinceStart: 4, unprofitableStreak: 5 }).saving_mode, undefined);
});

test("毎月20日だけ計算して運営者に知らせ、ダッシュボードに出す", async () => {
  const { env, sent } = setup();
  assert.equal(await monthlyPlanCheck(env, new Date("2026-12-18T23:00:00Z")), null);
  const r = await monthlyPlanCheck(env, new Date("2026-12-19T23:00:00Z"));   // 12/20 の朝
  assert.match(r.text, /LINE のプラン/);
  assert.equal(sent.filter((s) => s.url.endsWith("/message/push")).length, 1);
  const html = renderDashboard(await loadDashboard(env), "q");
  for (const w of ["LINE の配信", "取り置き", "1通あたりの費用", "LINE の費用 ÷ MRR", "来月の勧め", "無料・漏えい速報"]) assert.ok(html.includes(w), w);
});
