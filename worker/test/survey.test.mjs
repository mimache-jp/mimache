import test from "node:test";
import assert from "node:assert/strict";
import { setup, post, STAGE1 } from "./helpers.mjs";
import { route } from "../src/index.js";
import { answerMenu } from "../src/webhook.js";

const reg = (env, uid, answers, services = ["amazon"]) => route(post("/api/register", { idToken: uid, services, answers }), env);

test("段階1：3問に答えないと登録できない", async () => {
  const { env } = setup();
  const r = await reg(env, "U1", { age_band: "30代" });
  assert.equal(r.status, 400);
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM user_services").first("n"), 0);
});

test("段階1：15歳以下は登録せず、回答も保存しない", async () => {
  const { env } = setup();
  const r = await reg(env, "U1", { ...STAGE1, age_band: "15歳以下" });
  assert.equal(r.status, 403);
  const b = await r.json();
  assert.equal(b.message, "みまチェは16歳以上の方がご利用いただけます。");
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM user_services").first("n"), 0);
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM survey_answers").first("n"), 0);
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM users").first("n"), 0);
});

test("段階1：回答は版番号と回答日時と一緒に保存される", async () => {
  const { env } = setup();
  const r = await reg(env, "U1", STAGE1);
  assert.equal(r.status, 200);
  assert.equal((await r.json()).ask_stage2, true);
  const u = await env.DB.prepare("SELECT * FROM users WHERE user_id = 'U1'").first();
  assert.equal(u.age_band, "30代");
  assert.equal(u.source, "X");
  assert.equal(u.survey_version, "v1");
  assert.ok(u.registered_at);
  const rows = (await env.DB.prepare("SELECT * FROM survey_answers WHERE user_id = 'U1' ORDER BY question").all()).results;
  assert.deepEqual(rows.map((x) => x.question), ["age_band", "gender", "source"]);
  for (const x of rows) {
    assert.equal(x.survey_version, "v1");
    assert.equal(x.stage, 1);
    assert.equal(x.status, "answered");
    assert.ok(x.answered_at);
  }
});

test("段階1：2回目の登録（サービスの変更）では聞かない", async () => {
  const { env } = setup();
  await reg(env, "U1", STAGE1);
  const r = await reg(env, "U1", undefined, ["amazon", "mercari"]);
  assert.equal(r.status, 200);
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM user_services WHERE user_id = 'U1'").first("n"), 2);
});

test("段階2：答えた問いは answered、空欄は skipped で残る", async () => {
  const { env } = setup();
  await reg(env, "U1", STAGE1);
  const r = await route(post("/api/survey", { idToken: "U1", answers: { measures: ["二段階認証", "不正な値"] } }), env);
  assert.equal(r.status, 200);
  const rows = Object.fromEntries((await env.DB.prepare("SELECT * FROM survey_answers WHERE stage = 2").all()).results.map((x) => [x.question, x]));
  assert.equal(rows.measures.status, "answered");
  assert.deepEqual(JSON.parse(rows.measures.answer), ["二段階認証"]);
  assert.equal(rows.experience.status, "skipped");
});

test("段階2：登録前は受け付けない", async () => {
  const { env } = setup();
  const r = await route(post("/api/survey", { idToken: "U9", skip: true }), env);
  assert.equal(r.status, 400);
});

test("16〜17歳には、プランのメニューで有料プランの申込リンクを出さない", async () => {
  const { env } = setup();
  await reg(env, "Uteen", { ...STAGE1, age_band: "16〜17歳" });
  await reg(env, "Uadult", STAGE1);
  const teen = await answerMenu(env, "Uteen", "プラン");
  const adult = await answerMenu(env, "Uadult", "プラン");
  assert.equal(teen.messages[0].type, "flex");
  assert.ok(!JSON.stringify(teen.messages[0]).includes("plan.html"));
  assert.ok(!JSON.stringify(teen.messages[0]).includes("https://"));
  assert.ok(teen.messages[0].altText.includes("18歳以上"));
  assert.ok(JSON.stringify(adult.messages[0]).includes("plan.html"));
});
