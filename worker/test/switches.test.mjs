// (6) config/public.json の features：status_total（公表額の合計）と upsell（有料の案内）を、それぞれ設定ひとつで止められる
import test from "node:test";
import assert from "node:assert/strict";
import { setup, post, STAGE1 } from "./helpers.mjs";
import { route } from "../src/index.js";
import { config } from "../src/config.js";
import { statusCard } from "../src/status.js";
import { maybeUpsell } from "../src/upsell.js";

const SIX = ["amazon", "nitori", "rakuten-ichiba", "rakuten-card", "rakuten-mobile", "rakuten-sec"];
const reg = (env, uid, services) => route(post("/api/register", { idToken: uid, services, answers: STAGE1 }), env);

async function withFeatures(f, fn) {
  const before = config.features;
  config.features = { ...(before || {}), ...f };
  try { await fn(); } finally { config.features = before; }
}

test("features.upsell = false：自動の案内も、5件の上限の案内も、有料の案内を出さない", async () => {
  await withFeatures({ upsell: false }, async () => {
    const { env } = setup();
    await reg(env, "U1", ["amazon"]);
    assert.equal(await maybeUpsell(env, "U1", "status_first"), null);
    const card = await statusCard(env, "U1");
    assert.deepEqual(card.upsells, []);
    const r = await reg(env, "U1", SIX);
    assert.equal(r.status, 409);
    assert.doesNotMatch((await r.json()).message, /みまもりプラン/);
  });
  // 戻せば出る
  const { env } = setup();
  await reg(env, "U2", ["amazon"]);
  const r = await reg(env, "U2", SIX);
  assert.match((await r.json()).message, /みまもりプランなら無制限/);
});

test("features.status_total = false：「あなたの状況」とプラン画面の数字から公表額の合計を外す", async () => {
  await withFeatures({ status_total: false }, async () => {
    const { env } = setup();
    await reg(env, "U1", ["amazon"]);
    await env.DB.prepare(
      "INSERT INTO incidents (id, service_id, official_url, free_text, paid_text, kind, updated_at, published, comp_status, amount_yen) VALUES ('a1', 'amazon', 'https://example.com/a1', 'f', 'p', 'alert', ?, ?, 'あり', 2000)"
    ).bind(new Date().toISOString(), new Date().toISOString().slice(0, 10)).run();
    const card = await statusCard(env, "U1");
    assert.equal(card.data.total, 2000);                                    // 数字はあるが、見せない
    assert.equal(card.showTotal, false);
    assert.doesNotMatch(JSON.stringify(card.message), /公表額の合計/);
    const r = await route(post("/api/plan", { idToken: "U1" }), env);
    assert.equal((await r.json()).status.show_total, false);
  });
});
