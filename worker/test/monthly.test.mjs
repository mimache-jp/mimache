// (3) 有料の人へ、毎月1日の朝に1通のまとめ
import test from "node:test";
import assert from "node:assert/strict";
import { setup, post, STAGE1 } from "./helpers.mjs";
import { route } from "../src/index.js";
import { paidMonthlySummary, summaryText } from "../src/monthly.js";
import { scheduled } from "../src/cron.js";
import { allServices } from "../src/public.js";

const FIRST = new Date("2026-11-30T23:00:00Z");          // 2026年12月1日 8:00（JST）
const reg = (env, uid, services = ["amazon"]) => route(post("/api/register", { idToken: uid, services, answers: STAGE1 }), env);
const paid = (env, uid) => env.DB.prepare("UPDATE users SET plan = 'paid', sub_status = 'active' WHERE user_id = ?").bind(uid).run();
const inc = (env, id, service, published, extra = {}) => env.DB.prepare(
  "INSERT INTO incidents (id, service_id, official_url, free_text, paid_text, kind, updated_at, published, comp_status, ended) VALUES (?, ?, ?, 'f', 'p', 'leak', ?, ?, ?, ?)"
).bind(id, service, `https://example.com/${id}`, `${published}T00:00:00Z`, published, extra.comp || null, extra.ended || 0).run();
const pushes = (sent) => sent.filter((s) => s.url.endsWith("/message/multicast"));

test("1日の朝、有料の人だけに1通：先月の漏えいの件数・見張っている会社の数・登録サービスでの動き。金額は書かない", async () => {
  const { env, sent } = setup();
  await reg(env, "U1");
  await reg(env, "U2");                                    // 無料版：届かない
  await reg(env, "U3", ["rakuten-ichiba"]);
  await paid(env, "U1"); await paid(env, "U3");
  await inc(env, "amz-1", "amazon", "2026-11-10", { comp: "あり" });
  await inc(env, "amz-1-law-x", "amazon", "2026-11-20");  // 同じ事案の集団訴訟は数えない
  await inc(env, "oth-1", "nitori", "2026-11-05");
  await inc(env, "old-1", "amazon", "2026-10-31");        // 先々月
  await env.DB.prepare("UPDATE incidents SET kind = 'followup_lawsuit' WHERE id = 'amz-1-law-x'").run();
  await scheduled({ cron: "0 23 * * *", scheduledTime: FIRST.getTime() }, env);
  const p = pushes(sent);
  const watched = (await allServices(env)).length;
  const byUser = Object.fromEntries(p.flatMap((x) => x.body.to.map((u) => [u, x.body.messages[0].text])));
  assert.deepEqual(Object.keys(byUser).sort(), ["U1", "U3"]);
  const names = Object.fromEntries((await allServices(env)).map((s) => [s.id, s.name]));
  assert.match(byUser.U1, /^【みまもりプラン 月のまとめ】2026年11月/);
  assert.match(byUser.U1, /11月に公表された個人情報の漏えい：2件/);
  assert.match(byUser.U1, new RegExp(`見張っている会社：${watched}社`));
  assert.match(byUser.U1, new RegExp(`${names.amazon}：見舞金・補償の公式発表`));
  assert.doesNotMatch(byUser.U1, /円|もらえ|稼げ|必ず|今すぐ/);
  assert.match(byUser.U3, /あなたが登録したサービスでの動き：\n　公式発表はありませんでした/);   // 何もない月でも送る
  // 同じ月に2回は送らない
  const n = p.length;
  await paidMonthlySummary(env, FIRST);
  assert.equal(pushes(sent).length, n);
});

test("1日以外・DRY_RUN では送らない。その日すでに送った人は1日1通の決まりでまとめ送りに回す", async () => {
  const { env, sent } = setup({ env: { DRY_RUN: "1" } });
  await reg(env, "U1"); await paid(env, "U1");
  assert.deepEqual(await paidMonthlySummary(env, new Date("2026-12-01T23:00:00Z")), { skipped: "not_first" });
  assert.deepEqual(await paidMonthlySummary(env, FIRST), { skipped: "dry_run" });
  env.DRY_RUN = "0";
  await reg(env, "U2"); await paid(env, "U2");
  await env.DB.prepare("UPDATE users SET last_push_day = '2026-12-01' WHERE user_id = 'U1'").run();
  const r = await paidMonthlySummary(env, FIRST);
  assert.equal(r.sent_now, 1);
  assert.equal(r.queued, 1);
  assert.deepEqual(pushes(sent).flatMap((x) => x.body.to), ["U2"]);
  const q = await env.DB.prepare("SELECT user_id, kind, priority FROM outbox WHERE status = 'queued'").all();
  assert.deepEqual(q.results, [{ user_id: "U1", kind: "monthly_summary", priority: 1 }]);
});

test("文面：4件以上の動きは3件まで書いて残りの件数を添える", () => {
  const t = summaryText({ month: "2027-01", leaks: 0, watched: 30, moves: [1, 2, 3, 4, 5].map((i) => ({ name: `社${i}`, comp_status: i === 2 ? "検討中" : null, ended: i === 3 ? 1 : 0 })) });
  assert.match(t, /2027年1月/);
  assert.match(t, /社2：見舞金・補償を検討中との公式発表/);
  assert.match(t, /社3：受付終了の公式発表/);
  assert.doesNotMatch(t, /社4/);
  assert.match(t, /ほか2件/);
});
