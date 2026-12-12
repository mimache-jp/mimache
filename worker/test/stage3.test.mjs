import test from "node:test";
import assert from "node:assert/strict";
import { setup, post, STAGE1 } from "./helpers.mjs";
import { route } from "../src/index.js";
import { hmac } from "../src/util.js";
import { handleStripeEvent } from "../src/stripe.js";
import { responseRates } from "../src/survey.js";

async function webhook(env, events) {
  const body = JSON.stringify({ events });
  const sig = await hmac(env.LINE_CHANNEL_SECRET, body, "SHA-256", "base64");
  return route(new Request("https://w.example/line/webhook", { method: "POST", headers: { "x-line-signature": sig }, body }), env);
}
const say = (uid, t) => ({ type: "message", replyToken: "r", source: { userId: uid }, message: { type: "text", text: t } });
const tap = (uid, data) => ({ type: "postback", replyToken: "r", source: { userId: uid }, postback: { data } });
const lastReply = (sent) => sent.filter((s) => s.url.endsWith("/message/reply")).at(-1).body.messages;
const asked = (msgs) => {
  const q = msgs.at(-1).quickReply;
  return q ? new URLSearchParams(q.items[0].action.data).get("q") : null;
};
async function newDay(env, uid) {
  await env.DB.prepare("UPDATE users SET last_survey_ask = '2000-01-01' WHERE user_id = ?").bind(uid).run();
}
async function registered(env, uid, answers = STAGE1, stage2skip = true) {
  await route(post("/api/register", { idToken: uid, services: ["amazon"], answers }), env);
  if (stage2skip) await route(post("/api/survey", { idToken: uid, skip: true }), env);
}

test("署名のない Webhook は受け付けない", async () => {
  const { env } = setup();
  const r = await route(new Request("https://w.example/line/webhook", { method: "POST", headers: { "x-line-signature": "x" }, body: "{}" }), env);
  assert.equal(r.status, 401);
});

test("段階3：段階2をスキップした人には1回だけ再質問し、そのあと決まった順に1日1問", async () => {
  const { env, sent } = setup();
  await registered(env, "U1");
  const order = [];
  for (let i = 0; i < 8; i++) {
    await webhook(env, [say("U1", "受付中")]);
    const q = asked(lastReply(sent));
    // 同じ日にもう一度押しても聞かない
    await webhook(env, [say("U1", "サービス")]);
    assert.equal(asked(lastReply(sent)), null);
    if (!q) break;
    order.push(q);
    await webhook(env, [tap("U1", `sv=v1&q=${q}&a=0`)]);
    await newDay(env, "U1");
  }
  assert.deepEqual(order, ["experience", "measures", "interest", "wtp", "family", "job"]);
});

test("段階3：スキップした質問・答えなかった質問は二度と聞かない", async () => {
  const { env, sent } = setup();
  await registered(env, "U1");
  await webhook(env, [say("U1", "受付中")]);
  assert.equal(asked(lastReply(sent)), "experience");
  await webhook(env, [tap("U1", "sv=v1&q=experience&a=skip")]);
  assert.match(lastReply(sent)[0].text, /もうお聞きしません/);
  await newDay(env, "U1");
  await webhook(env, [say("U1", "受付中")]);
  assert.equal(asked(lastReply(sent)), "measures");      // 答えずに放置
  await newDay(env, "U1");
  await webhook(env, [say("U1", "受付中")]);
  assert.equal(asked(lastReply(sent)), "interest");      // measures は聞かない
  const rows = Object.fromEntries((await env.DB.prepare("SELECT question, status FROM survey_answers WHERE user_id = 'U1'").all()).results.map((x) => [x.question, x.status]));
  assert.equal(rows.experience, "skipped");
  assert.equal(rows.measures, "asked");
});

test("段階3：段階2に答えた人には再質問しない。有料・16〜17歳には wtp を聞かない", async () => {
  const { env, sent } = setup();
  await registered(env, "Uteen", { ...STAGE1, age_band: "16〜17歳" }, false);
  await route(post("/api/survey", { idToken: "Uteen", answers: { experience: "分からない", measures: ["特にない"] } }), env);
  const order = [];
  for (let i = 0; i < 6; i++) {
    await webhook(env, [say("Uteen", "受付中")]);
    const q = asked(lastReply(sent));
    if (!q) break;
    order.push(q);
    await newDay(env, "Uteen");
  }
  assert.deepEqual(order, ["interest", "family", "job"]);
});

test("段階3：自由入力のメッセージへの返事や、登録前の人には添えない", async () => {
  const { env, sent } = setup();
  await webhook(env, [say("U0", "受付中")]);
  assert.equal(asked(lastReply(sent)), null);
  await registered(env, "U1");
  await webhook(env, [say("U1", "こんにちは")]);
  assert.equal(asked(lastReply(sent)), null);
});

test("ブロックしたら、日数・最後の操作・登録サービス数を記録する", async () => {
  const { env } = setup();
  await webhook(env, [{ type: "follow", replyToken: "r", source: { userId: "U1" } }]);
  await registered(env, "U1");
  await webhook(env, [{ type: "unfollow", source: { userId: "U1" } }]);
  const e = await env.DB.prepare("SELECT detail FROM events WHERE type = 'block'").first("detail");
  const d = JSON.parse(e);
  assert.equal(d.days, 0);
  assert.equal(d.services, 1);
  assert.equal(d.last_action, "survey_skip");
  await webhook(env, [{ type: "follow", replyToken: "r", source: { userId: "U1" } }]);
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM events WHERE type = 'unblock'").first("n"), 1);
});

test("解約理由は選択肢だけ保存し、自由記入は保存しない", async () => {
  const { env } = setup();
  await registered(env, "U1");
  await env.DB.prepare("UPDATE users SET stripe_customer = 'cus_1', plan = 'paid' WHERE user_id = 'U1'").run();
  await handleStripeEvent(env, {
    type: "customer.subscription.updated",
    data: {
      object: { customer: "cus_1", status: "active", cancel_at_period_end: true, items: { data: [{ price: { recurring: { interval: "month" } } }] },
        cancellation_details: { feedback: "too_expensive", comment: "山田です 090-xxxx" } },
      previous_attributes: { cancel_at_period_end: false },
    },
  });
  const rows = (await env.DB.prepare("SELECT type, detail FROM events WHERE type LIKE 'cancel%'").all()).results;
  assert.deepEqual(rows.map((r) => r.type), ["cancel", "cancel_reason"]);
  assert.equal(JSON.parse(rows[1].detail).feedback, "too_expensive");
  assert.ok(!JSON.stringify(rows).includes("山田"));
});

test("回答率を段階ごと・質問ごとに出す", async () => {
  const { env } = setup();
  await registered(env, "U1");
  await registered(env, "U2", STAGE1, false);
  await route(post("/api/survey", { idToken: "U2", answers: { experience: "分からない" } }), env);
  const r = await responseRates(env);
  assert.equal(r.by_stage[1].rate, 100);
  assert.equal(r.by_question.experience.rate, 50);
  assert.equal(r.by_question.measures.rate, 0);
});
