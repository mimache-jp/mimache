import test from "node:test";
import assert from "node:assert/strict";
import { setup, post } from "./helpers.mjs";
import { route } from "../src/index.js";
import { deliveryGate, shutdownEve } from "../src/shutdown.js";
import { annualRefund, monthlyRefund, unusedMonths } from "../src/money.js";

const auth = { authorization: "Bearer deliver-token" };
const get = (env, p) => route(new Request("https://w.example" + p), env);

async function users(env) {
  await env.DB.prepare("INSERT INTO users (user_id, created_at, plan, blocked) VALUES ('p', 'x', 'paid', 0), ('f', 'x', 'free', 0)").run();
  await env.DB.prepare("INSERT INTO user_services (user_id, service_id) VALUES ('p', 'amazon'), ('f', 'amazon')").run();
}
const alert = { incident_id: "i1", service_id: "amazon", kind: "alert", free_text: "free", paid_text: "paid", record: { official_url: "https://x" } };

test("終了日の設定は鍵が要り、公開の notice.json には終了日だけが出る", async () => {
  const { env } = setup();
  assert.equal((await route(post("/api/shutdown", { end_date: "2027-08-05" }), env)).status, 401);
  assert.equal((await route(post("/api/shutdown", { end_date: "8/5" }, auth), env)).status, 400);
  assert.deepEqual(await (await get(env, "/notice.json")).json(), { shutdown: null });
  await route(post("/api/shutdown", { end_date: "2027-08-05", free_stop: "2027-02-09", eve_text: "前日" }, auth), env);
  const n = await (await get(env, "/notice.json")).json();
  assert.deepEqual(n, { shutdown: { end_date: "2027-08-05", free_stop: "2027-02-09" } });
  await route(post("/api/shutdown", { clear: true }, auth), env);
  assert.deepEqual(await (await get(env, "/notice.json")).json(), { shutdown: null });
});

test("配信の停止：無料の人は free_stop から、全員は終了日から", async () => {
  assert.deepEqual(deliveryGate(null), { all: true, free: true });
  const s = { end_date: "2027-08-05", free_stop: "2027-02-09" };
  assert.deepEqual(deliveryGate(s, "2027-02-08"), { all: true, free: true });
  assert.deepEqual(deliveryGate(s, "2027-02-09"), { all: true, free: false });
  assert.deepEqual(deliveryGate(s, "2027-08-05"), { all: false, free: false });

  const { env, sent } = setup();
  await users(env);
  await route(post("/api/shutdown", { end_date: "2099-01-01", free_stop: "2000-01-01" }, auth), env);
  const r = await (await route(post("/api/deliver", alert, auth), env)).json();
  assert.deepEqual([r.paid, r.free], [1, 0]);
  await route(post("/api/shutdown", { end_date: "2000-01-02", free_stop: "2000-01-01" }, auth), env);
  const before = sent.length;
  const r2 = await (await route(post("/api/deliver", alert, auth), env)).json();
  assert.equal(r2.ended, true);
  assert.equal(sent.length, before);
});

test("前日のお知らせは終了日の前日に1回だけ", async () => {
  const { env, sent } = setup();
  await users(env);
  await route(post("/api/shutdown", { end_date: "2027-08-05", eve_text: "明日で終了します" }, auth), env);
  assert.equal(await shutdownEve(env, new Date("2027-08-02T23:00:00Z")), null);       // 8/3 の朝
  const r = await shutdownEve(env, new Date("2027-08-03T23:00:00Z"));                 // 8/4 の朝
  assert.equal(r.users, 2);
  assert.equal((await shutdownEve(env, new Date("2027-08-03T23:30:00Z"))).skipped, "already_sent");
  assert.equal(sent.filter((s) => s.url.endsWith("/message/multicast")).length, 1);
});

test("返金額の計算は scripts/shutdown.py と同じ（同じ例で確かめる）", () => {
  assert.equal(unusedMonths("2027-03-15T00:00:00Z", "2027-09-10T00:00:00Z"), 6);
  assert.equal(annualRefund("2027-03-15T00:00:00Z", "2027-09-10T00:00:00Z", 3000), 1500);
  assert.equal(unusedMonths("2027-03-15T00:00:00Z", "2027-04-01T00:00:00Z"), 0);
  assert.equal(annualRefund("2027-03-15T00:00:00Z", "2028-03-20T00:00:00Z", 3000), 3000);
  const t = Date.UTC(2027, 0, 1);
  assert.equal(monthlyRefund(new Date(t + 10 * 864e5).toISOString(), new Date(t).toISOString(), new Date(t + 30 * 864e5).toISOString(), 300), 200);
});
