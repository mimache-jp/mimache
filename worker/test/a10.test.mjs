import test from "node:test";
import assert from "node:assert/strict";
import { setup, post } from "./helpers.mjs";
import { route } from "../src/index.js";
import { yearlyProfitEstimate } from "../src/kpi.js";
import { checkKaigyo } from "../src/cron.js";

const auth = { authorization: "Bearer deliver-token" };

test("全員へのお知らせは once_key で1回だけ、ブロックした人には送らない", async () => {
  const { env, sent } = setup();
  await env.DB.prepare("INSERT INTO users (user_id, created_at, blocked) VALUES ('a', 'x', 0), ('b', 'x', 1)").run();
  const body = { text: "お知らせ", once_key: "operator_change:A:D" };
  const r1 = await (await route(post("/api/broadcast", body, auth), env)).json();
  const r2 = await (await route(post("/api/broadcast", body, auth), env)).json();
  assert.equal(r1.users, 1);
  assert.equal(r2.skipped, "already_sent");
  const m = sent.filter((s) => s.url.endsWith("/message/multicast"));
  assert.equal(m.length, 1);
  assert.deepEqual(m[0].body.to, ["a"]);
});

test("全員へのお知らせも DRY_RUN では送らない。鍵がなければ受け付けない", async () => {
  const { env, sent } = setup({ env: { DRY_RUN: "1" } });
  await env.DB.prepare("INSERT INTO users (user_id, created_at) VALUES ('a', 'x')").run();
  const r = await (await route(post("/api/broadcast", { text: "x" }, auth), env)).json();
  assert.equal(r.dry_run, true);
  assert.equal(sent.length, 0);
  assert.equal((await route(post("/api/broadcast", { text: "x" }), env)).status, 401);
});

test("開業の目安：直近3か月の利益×4 が20万円を超えたら1回だけ知らせる", async () => {
  assert.equal(yearlyProfitEstimate([{ revenue: 1 }]), null);
  assert.equal(yearlyProfitEstimate([{ revenue: 20000, costs: 2000 }, { revenue: 20000, refunds: 1000 }, { revenue: 20000 }]), (60000 - 3000) * 4);
  const { env, sent } = setup();
  for (const [m, rev] of [["2026-10", 10000], ["2026-11", 20000], ["2026-12", 50000]]) {
    await env.DB.prepare("INSERT INTO kpi_monthly (month, revenue, refunds, costs, created_at) VALUES (?, ?, 0, 5000, 'x')").bind(m, rev).run();
  }
  assert.equal(await checkKaigyo(env), true);   // (80000 - 15000) × 4 = 260,000 円
  assert.equal(await checkKaigyo(env), false);
  assert.equal(sent.filter((s) => s.url.endsWith("/message/push")).length, 0);   // 急ぎでないので LINE には送らず記録だけ
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM operator_notices WHERE line = 0").first("n"), 1);
});
