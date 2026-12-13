// Stripe の本番審査待ち：申し込みのボタンを「開始したら知らせてもらう」にし、本番が使えるようになったら押した人にだけ1回お知らせ
import test from "node:test";
import assert from "node:assert/strict";
import { setup, post } from "./helpers.mjs";
import { route } from "../src/index.js";
import { hmac } from "../src/util.js";
import { config } from "../src/config.js";
import { upsellText } from "../src/upsell.js";
import { every10 } from "../src/pipeline.js";
import { LAUNCH_TEXT, WAIT_DONE, WAIT_LABEL, launchWaitlist, paidOpen } from "../src/waitlist.js";

async function webhook(env, events) {
  const body = JSON.stringify({ events });
  const sig = await hmac(env.LINE_CHANNEL_SECRET, body, "SHA-256", "base64");
  return route(new Request("https://w.example/line/webhook", { method: "POST", headers: { "x-line-signature": sig }, body }), env);
}
const say = (uid, t) => ({ type: "message", replyToken: "r", source: { userId: uid }, message: { type: "text", text: t } });
const tap = (uid, data) => ({ type: "postback", replyToken: "r", source: { userId: uid }, postback: { data } });
const lastReply = (sent) => sent.filter((s) => s.url.endsWith("/message/reply")).at(-1).body.messages;
const user = (env, id, plan = "free", age = "30代") =>
  env.DB.prepare("INSERT INTO users (user_id, created_at, plan, blocked, registered_at, age_band) VALUES (?, 'x', ?, 0, 'x', ?)").bind(id, plan, age).run();

// 本番の価格ID と active を一時的に変える（stripe-setup（本番）が成功した状態）
function withLive(fn) {
  return async () => {
    const save = JSON.stringify(config.stripe);
    config.stripe.active = "live";
    config.stripe.live = { ...config.stripe.live, price_monthly: "price_live_m", price_annual: "price_live_a" };
    try { await fn(); } finally { config.stripe = JSON.parse(save); }
  };
}

// 本番の申し込みを受け付ける前の状態（active = test）にする。config/public.json が live になっていても同じ結果になるように
function withTest(fn) {
  return async () => {
    const save = JSON.stringify(config.stripe);
    config.stripe.active = "test";
    try { await fn(); } finally { config.stripe = JSON.parse(save); }
  };
}

test("本番キーなし：「開始したら知らせてもらう」が出て、押した人が記録される", withTest(async () => {
  const { env, sent } = setup();
  assert.equal(paidOpen(), false);
  assert.equal((await (await route(new Request("https://w.example/config.json"), env)).json()).paid_open, false);
  await user(env, "U1"); await user(env, "Uminor", "free", "16〜17歳");
  // LINE の「プラン」への返信：申し込みのボタンの代わりに「開始したら知らせてもらう」（表・料金はそのまま）
  await webhook(env, [say("U1", "プラン")]);
  const flex = lastReply(sent)[0];
  const btn = flex.contents.footer.contents[0].action;
  assert.deepEqual([btn.type, btn.label, btn.data], ["postback", WAIT_LABEL, "waitlist=1"]);
  assert.match(JSON.stringify(flex), /月300円 または 年3,000円/);
  assert.doesNotMatch(flex.altText, /内容を確認して申し込む/);
  // 押す → 記録して返事
  await webhook(env, [tap("U1", "waitlist=1")]);
  assert.equal(lastReply(sent)[0].text, WAIT_DONE);
  await webhook(env, [tap("U1", "waitlist=1")]);                                          // 2回押しても1件
  assert.equal((await env.DB.prepare("SELECT COUNT(*) AS n FROM waitlist").first()).n, 1);
  // 18歳未満は記録しない
  await webhook(env, [tap("Uminor", "waitlist=1")]);
  assert.equal((await env.DB.prepare("SELECT COUNT(*) AS n FROM waitlist WHERE user_id = 'Uminor'").first()).n, 0);
  // LIFF のボタン
  const r = await route(post("/api/waitlist", { idToken: "U2" }), env);
  assert.equal(r.status, 403);                                                            // 登録前は記録しない
  await user(env, "U2");
  const ok = await (await route(post("/api/waitlist", { idToken: "U2" }), env)).json();
  assert.deepEqual([ok.ok, ok.message], [true, WAIT_DONE]);
  // 有料の案内も同じ
  const up = upsellText("status_first");
  assert.match(up, new RegExp(`${WAIT_LABEL}：https://liff\\.line\\.me/.+/plan\\.html$`));
  assert.doesNotMatch(up, /内容を確認して申し込む/);
  // 開始前はお知らせを送らない
  assert.equal(await launchWaitlist(env), 0);
}));

test("本番キーあり：通常の申込ボタンに戻り、押した人にだけ開始のお知らせが1回出る", withLive(async () => {
  const { env, sent } = setup();
  assert.equal(paidOpen(), true);
  assert.equal((await (await route(new Request("https://w.example/config.json"), env)).json()).paid_open, true);
  for (const u of ["U1", "U2", "Ublocked", "Upaid", "Uother"]) await user(env, u, u === "Upaid" ? "paid" : "free");
  await env.DB.prepare("UPDATE users SET blocked = 1 WHERE user_id = 'Ublocked'").run();
  for (const u of ["U1", "U2", "Ublocked", "Upaid"]) await env.DB.prepare("INSERT INTO waitlist (user_id, created_at) VALUES (?, 'x')").bind(u).run();
  await webhook(env, [say("Uother", "プラン")]);
  const btn = lastReply(sent)[0].contents.footer.contents[0].action;
  assert.deepEqual([btn.type, btn.label], ["uri", "内容を確認して申し込む"]);
  assert.match(upsellText("status_first"), /内容を確認して申し込む：/);
  // 巡回の起動（10分ごと）のついでに送る
  const fetcher = async () => new Response("", { status: 200 });
  const r = await every10(env, new Date("2027-01-05T00:05:00Z"), fetcher);
  assert.equal(r.launched, 2);
  const mc = sent.filter((s) => s.url.endsWith("/message/multicast"));
  assert.equal(mc.length, 1);
  assert.deepEqual(mc[0].body.to.sort(), ["U1", "U2"]);                                    // 押した人だけ（ブロック・有料の人を除く）
  assert.equal(mc[0].body.messages[0].template.text, LAUNCH_TEXT);
  assert.match(mc[0].body.messages[0].template.actions[0].uri, /plan\.html$/);
  assert.equal(await launchWaitlist(env), 0);                                             // 2回目は送らない
}));

test("試運転中（DRY_RUN が 0 でない）は、開始のお知らせを送らずに残す", withLive(async () => {
  const { env, sent } = setup({ env: { DRY_RUN: "1" } });
  await user(env, "U1");
  await env.DB.prepare("INSERT INTO waitlist (user_id, created_at) VALUES ('U1', 'x')").run();
  assert.equal(await launchWaitlist(env), 0);
  assert.equal(sent.filter((s) => s.url.endsWith("/message/multicast")).length, 0);
  assert.equal((await env.DB.prepare("SELECT notified_at FROM waitlist").first()).notified_at, null);
}));
