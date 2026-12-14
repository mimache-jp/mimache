// 続報（F）：中身（金額・対象・手続き・期限・件数）が同じなら送らない。同じ事案の当日の2通目からは1通にまとめて次に回す。訂正は例外
import test from "node:test";
import assert from "node:assert/strict";
import { setup, post } from "./helpers.mjs";
import { route } from "../src/index.js";
import { jstDate } from "../src/util.js";

const auth = { authorization: "Bearer deliver-token" };
const pushes = (sent) => sent.filter((s) => s.url.endsWith("/message/multicast"));
const rec = (extra = {}) => ({ official_url: "https://x", compensation_status: "あり", has_compensation: true, amount_yen: 2000, ...extra });
const deliver = (env, kind, text, record) =>
  route(post("/api/deliver", { incident_id: "i1", service_id: "amazon", kind, free_text: text, paid_text: text, record }, auth), env).then((r) => r.json());

async function users(env, list) {
  for (const [id, plan] of list) {
    await env.DB.prepare("INSERT INTO users (user_id, created_at, plan, blocked, registered_at) VALUES (?, 'x', ?, 0, 'x')").bind(id, plan).run();
    await env.DB.prepare("INSERT INTO user_services (user_id, service_id) VALUES (?, 'amazon')").bind(id).run();
  }
}
const queued = (env) => env.DB.prepare("SELECT user_id, kind, text FROM outbox WHERE status = 'queued' AND incident_id = 'i1' ORDER BY user_id").all().then((r) => r.results);

test("中身が同じ続報は送らない（別の日でも）。中身が変われば送る", async () => {
  const { env, sent } = setup();
  await users(env, [["p", "paid"]]);
  assert.equal((await deliver(env, "followup_compensation", "見舞金2000円", rec())).paid, 1);
  await env.DB.prepare("UPDATE users SET last_push_day = NULL").run();
  await env.DB.prepare("UPDATE followup_sent SET day = '2000-01-01'").run();               // 別の日
  const again = await deliver(env, "followup_compensation", "見舞金2000円（同じ中身）", rec());
  assert.equal(again.skipped, "unchanged");
  const app = await deliver(env, "followup_application", "見舞金2000円（同じ中身・別の種類）", rec());
  assert.equal(app.skipped, "unchanged");                                                 // 見舞金のまとまりは種類が違っても中身で見る
  assert.equal(pushes(sent).length, 1);
  const changed = await deliver(env, "followup_application", "申請の受付が始まりました", rec({ application_required: true, application_url: "https://x/apply" }));
  assert.equal(changed.paid, 1);
  assert.equal(pushes(sent).length, 2);
});

test("同じ事案の続報は1日1通：2通目からはすぐ送らず、待っている分に1通にまとめる。訂正だけはすぐ", async () => {
  const { env, sent } = setup();
  await users(env, [["p", "paid"], ["f", "free"]]);
  await deliver(env, "followup_compensation", "A：見舞金2000円", rec());
  assert.equal(pushes(sent).length, 1);                                                   // 有料はすぐ
  assert.deepEqual((await queued(env)).map((r) => [r.user_id, r.text]), [["f", "A：見舞金2000円"]]);   // 無料は19時
  await env.DB.prepare("UPDATE users SET last_push_day = NULL").run();                    // 1人1日1通の決まりとは別に、事案ごとにまとめる
  await deliver(env, "followup_application", "B：申請の受付開始", rec({ application_url: "https://x/apply" }));
  await deliver(env, "followup_scam", "C：不審なメールに注意", rec({ application_url: "https://x/apply" }));
  assert.equal(pushes(sent).length, 1);                                                   // きょうはもう送らない
  const q = await queued(env);
  assert.deepEqual(q.map((r) => r.user_id), ["f", "p"]);                                  // 1人1通
  assert.equal(q.find((r) => r.user_id === "p").text, "B：申請の受付開始\n\nC：不審なメールに注意");
  assert.equal(q.find((r) => r.user_id === "f").text, "A：見舞金2000円\n\nB：申請の受付開始");   // 詐欺の注意は無料版には送らない（もとの決まり）
  // 訂正は例外：同じ日でもすぐ
  await deliver(env, "followup_correction", "訂正：見舞金は1000円", rec({ amount_yen: 1000 }));
  assert.equal(pushes(sent).length, 2);
  assert.equal(pushes(sent)[1].body.messages[0].text, "訂正：見舞金は1000円");
  assert.equal(await env.DB.prepare("SELECT day FROM followup_sent WHERE incident_id = 'i1' AND grp = 'money'").first("day"), jstDate());
});
