// おわびと訂正（誤った続報・訂正を受け取った人だけに1回・夜中は7時以降）と、過去の報の取り外し、運営者への知らせの記録
import test from "node:test";
import assert from "node:assert/strict";
import { setup, post } from "./helpers.mjs";
import { route } from "../src/index.js";
import { correctIncident, flushHeldCorrections } from "../src/deliver.js";

const auth = { authorization: "Bearer deliver-token" };
const multicasts = (sent) => sent.filter((s) => s.url.endsWith("/message/multicast"));
const DAY = new Date("2026-12-14T03:00:00Z");        // 12:00 JST
const NIGHT = new Date("2026-12-14T18:00:00Z");      // 3:00 JST
const MORNING = new Date("2026-12-14T22:05:00Z");    // 7:05 JST
const TEXT = "【おわびと訂正】楽天証券\n…\n公式発表：https://sec.example/press-4.pdf";

async function seed(env) {
  await env.DB.prepare("INSERT INTO incidents (id, service_id, official_url, free_text, paid_text, kind, updated_at) VALUES ('old-1', 'rakuten-sec', 'https://sec.example/old.html', 'f', 'p', 'followup_scam', 'x')").run();
  await env.DB.prepare("INSERT INTO incidents (id, service_id, official_url, free_text, paid_text, kind, updated_at, amount_yen, amount_text, announced_at) VALUES ('new-4', 'rakuten-sec', 'https://sec.example/press-4.pdf', 'f', 'p', 'followup_compensation', 'x', 2000, 'お一人あたり2,000円の現金相当', '2026-12-11')").run();
  await env.DB.prepare("INSERT INTO incidents (id, service_id, official_url, free_text, paid_text, kind, updated_at) VALUES ('other', 'amazon', 'https://amazon.example/n', 'f', 'p', 'flash', 'x')").run();
  for (const u of ["R-a", "R-b", "R-c"]) {
    await env.DB.prepare("INSERT INTO users (user_id, created_at, plan, blocked) VALUES (?, 'x', 'paid', 0)").bind(u).run();
    await env.DB.prepare("INSERT INTO incident_recipients (incident_id, user_id, at) VALUES ('old-1', ?, 'x')").bind(u).run();
  }
  // 同じサービスを登録しているが、前のお知らせを受け取っていない人（送らない）
  await env.DB.prepare("INSERT INTO users (user_id, created_at, plan, blocked) VALUES ('N-x', 'x', 'free', 0)").run();
  await env.DB.prepare("INSERT INTO user_services (user_id, service_id) VALUES ('N-x', 'rakuten-sec')").run();
}
const req = (b) => post("/api/correct", b, auth);

test("おわびと訂正：前のお知らせを受け取った人だけに、最新の公式発表の URL つきで1回だけ送る", async () => {
  const { env, sent } = setup();
  await seed(env);
  const info = await (await correctIncident(req({ incident_id: "old-1", ref_incident_id: "new-4" }), env, DAY)).json();
  assert.equal(info.users, 3);
  assert.equal(info.ref.amount_yen, 2000);
  assert.equal(info.ref.official_url, "https://sec.example/press-4.pdf");
  // 別のサービスの事案は最新の発表にできない
  assert.equal((await correctIncident(req({ incident_id: "old-1", ref_incident_id: "other" }), env, DAY)).status, 400);
  // 文面は最新の公式発表の URL を含むこと
  assert.equal((await correctIncident(req({ incident_id: "old-1", ref_incident_id: "new-4", execute: true, text: "【おわびと訂正】… https://sec.example/old.html" }), env, DAY)).status, 400);
  const r = await (await correctIncident(req({ incident_id: "old-1", ref_incident_id: "new-4", execute: true, text: TEXT, once_key: "apology:old-1" }), env, DAY)).json();
  assert.equal(r.sent, 3);
  assert.deepEqual([...multicasts(sent)[0].body.to].sort(), ["R-a", "R-b", "R-c"]);
  assert.equal(multicasts(sent)[0].body.messages[0].text, TEXT);
  const again = await (await correctIncident(req({ incident_id: "old-1", ref_incident_id: "new-4", execute: true, text: TEXT, once_key: "apology:old-1" }), env, DAY)).json();
  assert.equal(again.skipped, "already_sent");
  assert.equal(multicasts(sent).length, 1);
});

test("おわびと訂正：夜中（0〜7時）に頼んだら送らずに預け、7時以降に1回だけ送る", async () => {
  const { env, sent } = setup();
  await seed(env);
  const r = await (await correctIncident(req({ incident_id: "old-1", ref_incident_id: "new-4", execute: true, text: TEXT, once_key: "apology:old-1" }), env, NIGHT)).json();
  assert.equal(r.scheduled, "07:00");
  assert.equal(multicasts(sent).length, 0);
  assert.equal(await flushHeldCorrections(env, new Date("2026-12-14T21:50:00Z")), 0);   // 6:50 はまだ
  assert.equal(multicasts(sent).length, 0);
  assert.equal(await flushHeldCorrections(env, MORNING), 3);
  assert.equal(multicasts(sent).length, 1);
  assert.equal(await flushHeldCorrections(env, MORNING), 0);                            // 2回は送らない
  const again = await (await correctIncident(req({ incident_id: "old-1", ref_incident_id: "new-4", execute: true, text: TEXT, once_key: "apology:old-1" }), env, DAY)).json();
  assert.equal(again.skipped, "already_sent");
  assert.equal(multicasts(sent).length, 1);
});

test("過去の報：事案を外し、まだ送っていない分を止める。受け取った人の記録は残す", async () => {
  const { env } = setup();
  await seed(env);
  await env.DB.prepare("INSERT INTO outbox (user_id, created_at, day, priority, kind, incident_id, text) VALUES ('R-a', 'x', 'd', 1, 'followup_scam', 'old-1', 't')").run();
  await env.DB.prepare("INSERT INTO outbox (user_id, created_at, day, priority, kind, incident_id, text) VALUES ('R-a', 'x', 'd', 1, 'flash', 'other', 't')").run();
  assert.equal((await route(post("/api/past-report", { incident_id: "old-1" }), env)).status, 401);
  const r = await (await route(post("/api/past-report", { incident_id: "old-1" }, auth), env)).json();
  assert.equal(r.skipped_queued, 1);
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM incidents WHERE id = 'old-1'").first("n"), 0);
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM incident_recipients WHERE incident_id = 'old-1'").first("n"), 3);
  assert.equal(await env.DB.prepare("SELECT status FROM outbox WHERE incident_id = 'other'").first("status"), "queued");
});

test("運営者への知らせ：急ぎでないもの（quiet）は LINE に送らず記録だけ。急ぎのものは LINE にも送る", async () => {
  const { env, sent } = setup();
  await route(post("/api/notify-operator", { text: "自動追加しました", quiet: true }, auth), env);
  assert.equal(sent.filter((s) => s.url.endsWith("/message/push")).length, 0);
  await route(post("/api/notify-operator", { text: "確認待ち" }, auth), env);
  assert.equal(sent.filter((s) => s.url.endsWith("/message/push")).length, 1);
  const rows = (await env.DB.prepare("SELECT text, line FROM operator_notices ORDER BY id").all()).results;
  assert.deepEqual(rows.map((r) => [r.text, r.line]), [["自動追加しました", 0], ["確認待ち", 1]]);
});
