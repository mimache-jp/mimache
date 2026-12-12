import test from "node:test";
import assert from "node:assert/strict";
import { setup, post, STAGE1 } from "./helpers.mjs";
import { route } from "../src/index.js";
import { answerMenu } from "../src/webhook.js";
import { answerPostback, editQuestion, settingsMenu, survey } from "../src/survey.js";
import { pruneBlocked } from "../src/retention.js";

const reg = (env, uid) => route(post("/api/register", { idToken: uid, services: ["amazon"], answers: STAGE1 }), env);

test("ブロックから2年を過ぎた人（契約中を除く）の情報だけを消す", async () => {
  const { env } = setup();
  await env.DB.prepare(
    "INSERT INTO users (user_id, created_at, blocked, blocked_at, plan) VALUES " +
    "('old', '2023-01-01T00:00:00Z', 1, '2024-11-30T00:00:00Z', 'free'), " +
    "('recent', '2023-01-01T00:00:00Z', 1, '2025-01-10T00:00:00Z', 'free'), " +
    "('paid', '2023-01-01T00:00:00Z', 1, '2024-01-01T00:00:00Z', 'paid'), " +
    "('active', '2023-01-01T00:00:00Z', 0, NULL, 'free')"
  ).run();
  await env.DB.prepare("INSERT INTO user_services (user_id, service_id) VALUES ('old', 'amazon'), ('recent', 'amazon')").run();
  await env.DB.prepare("INSERT INTO events (at, user_id, type) VALUES ('2024-11-30T00:00:00Z', 'old', 'unfollow')").run();
  const n = await pruneBlocked(env, "2027-01-01");
  assert.equal(n, 1);
  const left = (await env.DB.prepare("SELECT user_id FROM users ORDER BY user_id").all()).results.map((r) => r.user_id);
  assert.deepEqual(left, ["active", "paid", "recent"]);
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM user_services WHERE user_id = 'old'").first("n"), 0);
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM events WHERE user_id = 'old'").first("n"), 0);
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM events WHERE type = 'unfollow'").first("n"), 1); // 件数は残る
});

test("「設定」で質問を選び、登録時の回答を変えられる（users の列もそろう）", async () => {
  const { env } = setup();
  await reg(env, "U1");
  const r = await answerMenu(env, "U1", "設定");
  const items = r.messages[0].quickReply.items;
  assert.equal(items.length, survey.stage1.length + survey.stage2.length + survey.stage3.length);
  assert.ok(items.every((i) => i.action.label.length <= 20));
  const pick = new URLSearchParams(items.find((i) => i.action.data.endsWith("edit=gender")).action.data);
  const q = editQuestion(pick);
  const labels = q.quickReply.items.map((i) => i.action.label);
  assert.ok(!labels.includes("スキップ"));                 // 必須の問いはスキップなし
  const ageQ = editQuestion(new URLSearchParams(`sv=${survey.version}&edit=age_band`));
  assert.ok(!ageQ.quickReply.items.some((i) => i.action.label === survey.underage));
  const ans = new URLSearchParams(q.quickReply.items.find((i) => i.action.label === "女性").action.data);
  assert.equal(await answerPostback(env, "U1", ans), "変更しました。");
  assert.equal(await env.DB.prepare("SELECT gender FROM users WHERE user_id = 'U1'").first("gender"), "女性");
  assert.equal(await env.DB.prepare("SELECT answer FROM survey_answers WHERE user_id = 'U1' AND question = 'gender'").first("answer"), "女性");
  // 15歳以下は保存しない
  const under = survey.stage1[0].options.indexOf(survey.underage);
  const msg = await answerPostback(env, "U1", new URLSearchParams(`sv=${survey.version}&q=age_band&a=${under}&e=1`));
  assert.match(msg, /16歳以上/);
  assert.equal(await env.DB.prepare("SELECT age_band FROM users WHERE user_id = 'U1'").first("age_band"), STAGE1.age_band);
});

test("任意の問いも「設定」から選び直せる", async () => {
  const { env } = setup();
  await reg(env, "U1");
  const q = editQuestion(new URLSearchParams(`sv=${survey.version}&edit=interest`));
  assert.ok(q.quickReply.items.some((i) => i.action.label === "スキップ"));
  const a = new URLSearchParams(q.quickReply.items[0].action.data);
  assert.equal(await answerPostback(env, "U1", a), "変更しました。");
  assert.equal(settingsMenu().quickReply.items.length <= 13, true);
});
