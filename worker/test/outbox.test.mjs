import test from "node:test";
import assert from "node:assert/strict";
import { setup, post } from "./helpers.mjs";
import { route } from "../src/index.js";
import { allocate, flushOutbox, pruneOutbox, splitByPriority } from "../src/outbox.js";
import { recommend, planCost, ltv, monthlyPlanCheck, planMessage } from "../src/lineplan.js";
import { answerMenu, answerFlash } from "../src/webhook.js";
import { loadDashboard, renderDashboard } from "../src/admin.js";
import { jstDate } from "../src/util.js";
import linePlans from "../../config/line_plans.json" with { type: "json" };

const auth = { authorization: "Bearer deliver-token" };
const multicasts = (sent) => sent.filter((s) => s.url.endsWith("/message/multicast"));
const deliverBody = (kind, i = "i1", extra = {}) => ({ incident_id: i, service_id: "amazon", kind, free_text: `free-${kind}-${i}`, paid_text: `paid-${kind}-${i}`, record: { official_url: "https://x" }, ...extra });
const deliver = (env, kind, i, extra) => route(post("/api/deliver", deliverBody(kind, i, extra), auth), env);
const comp = { record: { official_url: "https://x", compensation_status: "あり", has_compensation: true } };

async function users(env, list, service = "amazon") {
  for (const [id, plan] of list) {
    await env.DB.prepare("INSERT INTO users (user_id, created_at, plan, blocked, registered_at) VALUES (?, 'x', ?, 0, 'x')").bind(id, plan).run();
    if (service) await env.DB.prepare("INSERT INTO user_services (user_id, service_id) VALUES (?, ?)").bind(id, service).run();
  }
}

test("速報：有料の人にはすぐ、無料版は19時のまとめ送り（追加 B の3）。知らない種類は断る", async () => {
  const { env, sent } = setup();
  await users(env, [["p", "paid"], ["f", "free"]]);
  const r = await (await deliver(env, "flash")).json();
  assert.deepEqual([r.paid, r.free, r.sent_now, r.queued], [1, 1, 1, 1]);
  assert.deepEqual(multicasts(sent).map((x) => [x.body.to, x.body.messages[0].text]), [[["p"], "paid-flash-i1"]]);
  await flushOutbox(env);
  assert.deepEqual(multicasts(sent).at(-1).body.to, ["f"]);
  assert.equal(multicasts(sent).at(-1).body.messages[0].text, "free-flash-i1");
  assert.equal((await deliver(env, "nonsense")).status, 400);
});

test("1日1通：無料版は同じ日の分を19時に1通（吹き出し5個まで）にまとめる", async () => {
  const { env, sent } = setup();
  await users(env, [["f", "free"]]);
  await deliver(env, "followup_compensation", "A1", comp);
  await deliver(env, "followup_application", "A2", comp);
  assert.equal(multicasts(sent).length, 0);                                   // すぐには送らない
  assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM outbox WHERE status = 'queued'").first("n")), 2);
  assert.equal((await flushOutbox(env)).users, 1);
  assert.deepEqual(multicasts(sent).at(-1).body.messages.map((x) => x.text).sort(), ["free-followup_application-A2", "free-followup_compensation-A1"]);   // 1通にまとめる
  assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM outbox WHERE status = 'queued'").first("n")), 0);
});


test("1日1通の例外：有料の期限前日と訂正は、その日2通目でもすぐ送る", async () => {
  const { env, sent } = setup();
  await users(env, [["p", "paid"]]);
  await deliver(env, "flash", "A1");
  await deliver(env, "reminder_eve", "A1");
  await deliver(env, "followup_correction", "A1");
  await deliver(env, "followup_scam", "A1");
  assert.deepEqual(multicasts(sent).map((m) => m.body.messages[0].text), ["paid-flash-A1", "paid-reminder_eve-A1", "paid-followup_correction-A1"]);
  assert.equal((await env.DB.prepare("SELECT kind FROM outbox WHERE status = 'queued'").first("kind")), "followup_scam");
});

test("無料の速報は月1件まで。見舞金ありの速報と、見舞金・申請開始の続報は無制限", async () => {
  const { env } = setup();
  await users(env, [["f", "free"]]);
  const free = async (kind, i, extra) => (await (await deliver(env, kind, i, extra)).json()).free;
  assert.equal(await free("flash", "L1"), 1);
  assert.equal(await free("flash", "L2"), 0);                                // 同じ月の2件目は送らない（受付中では見られる）
  assert.equal(await free("flash", "L3", comp), 1);                          // 見舞金ありの速報
  assert.equal(await free("followup_compensation", "L1", comp), 1);
  assert.equal(await free("followup_application", "L1", { record: { ...comp.record, application_required: true, application_url: "https://x/apply" } }), 1);   // 申請開始（中身が変わった続報）
  assert.equal(await free("followup_scam", "L1"), 0);                        // 無料版に届く続報は見舞金・申請開始だけ
  assert.equal(await free("followup_eligibility", "L1"), 0);
  assert.equal(await free("reminder", "L1"), 0);
  assert.equal(await free("reminder_free", "L1"), 1);
});

test("大きな事案は、登録していないみまもりプランの人だけに「使っていますか」と聞く（無料版には聞かない）。対象者かどうかは聞かない", async () => {
  const { env, sent } = setup();
  await users(env, [["reg", "free"]]);
  await users(env, [["other", "free"], ["otherp", "paid"]], null);
  await env.DB.prepare("INSERT INTO users (user_id, created_at, plan, blocked) VALUES ('friend', 'x', 'free', 0)").run();   // 登録を済ませていない人には聞かない
  const ask = { big: true, ask_text: "【漏えいの公式発表】…アマゾンを使っていますか（以前使っていましたか）？", answer_text: "続報が公式に発表されたらお知らせします。" };
  await deliver(env, "flash", "B1", ask);
  const m = multicasts(sent);
  const asked = m.filter((x) => x.body.messages[0].text.startsWith("【漏えいの公式発表】"));
  assert.deepEqual(asked.flatMap((x) => x.body.to).sort(), ["otherp"]);          // 有料はすぐ
  const q = (await env.DB.prepare("SELECT user_id, qr FROM outbox WHERE status = 'queued' ORDER BY user_id").all()).results;
  assert.deepEqual(q.map((x) => [x.user_id, x.qr]), [["reg", null]]);   // 無料版は登録した人の速報だけ（19時）。「使っていますか」は送らない
  const qr = asked[0].body.messages[0].quickReply.items.map((x) => [x.action.label, x.action.data]);
  assert.deepEqual(qr, [["使っている", "u=yes&i=B1"], ["以前使っていた", "u=past&i=B1"], ["分からない", "u=unsure&i=B1"], ["使っていない", "u=no&i=B1"]]);
  assert.ok(!JSON.stringify(m).includes("対象者ですか"));
  // 小さな事案は聞かない
  const before = multicasts(sent).length;
  await env.DB.prepare("UPDATE users SET last_push_day = NULL, free_leak_month = NULL").run();
  await env.DB.prepare("DELETE FROM outbox").run();
  await deliver(env, "flash", "B2", { ...ask, big: false });
  assert.equal(multicasts(sent).length, before);
  assert.deepEqual((await env.DB.prepare("SELECT user_id FROM outbox WHERE incident_id = 'B2'").all()).results.map((x) => x.user_id), ["reg"]);
});

test("「使っている」で、そのサービスを自動で登録し、続報を届ける。「使っていない」人にはこの件を送らない", async () => {
  const { env, sent } = setup();
  await users(env, [["a", "free"], ["b", "free"]], null);
  await deliver(env, "flash", "C1", { big: true, ask_text: "ask", answer_text: "続報（見舞金・補償・申請期限など）が公式に発表されたらお知らせします。" });
  assert.match(await answerFlash(env, "a", "C1", "using"), /続報（見舞金・補償・申請期限など）/);
  assert.match(await answerFlash(env, "b", "C1", "not_using"), /ここまで/);
  const svc = (await env.DB.prepare("SELECT user_id, service_id FROM user_services ORDER BY user_id").all()).results;
  assert.deepEqual(svc.map((r) => [r.user_id, r.service_id]), [["a", "amazon"]]);
  await env.DB.prepare("UPDATE users SET last_push_day = NULL").run();
  const before = multicasts(sent).length;
  await deliver(env, "followup_compensation", "C1", comp);
  assert.deepEqual((await env.DB.prepare("SELECT user_id FROM outbox WHERE kind = 'followup_compensation'").all()).results.map((x) => x.user_id), ["a"]);
  const counts = (await env.DB.prepare("SELECT answer, COUNT(*) n FROM flash_answers GROUP BY answer ORDER BY answer").all()).results;
  assert.deepEqual(counts.map((r) => [r.answer, r.n]), [["not_using", 1], ["using", 1]]);
});

test("19時：まだ送っていない人に、1人1回の push に順位の高い順で5個まで。同じ中身の人はまとめて送る", async () => {
  const { env, sent } = setup();
  await users(env, [["f1", "free"], ["f2", "free"]]);
  const today = jstDate();
  for (let i = 0; i < 6; i++) {
    await env.DB.prepare("INSERT INTO outbox (user_id, created_at, day, priority, kind, incident_id, text) VALUES ('f1', 'x', ?, ?, 'k', ?, ?), ('f2', 'x', ?, ?, 'k', ?, ?)")
      .bind(today, i === 5 ? 3 : 2, `A${i}`, `t${i}`, today, i === 5 ? 3 : 2, `A${i}`, `t${i}`).run();
  }
  const r = await flushOutbox(env, new Date());
  assert.equal(r.users, 2);
  const m = multicasts(sent);
  assert.equal(m.length, 1);
  assert.deepEqual(m[0].body.to, ["f1", "f2"]);
  assert.deepEqual(m[0].body.messages.map((x) => x.text), ["t0", "t1", "t2", "t3", "t4"]);
  const left = (await env.DB.prepare("SELECT status, COUNT(*) n FROM outbox GROUP BY status ORDER BY status").all()).results;
  assert.deepEqual(left.map((x) => [x.status, x.n]), [["sent", 10], ["skipped", 2]]);
  assert.equal((await flushOutbox(env)).users, 0);
});

test("枠の配分：有料の人は必ず、取り置きを残し、足りなければ低い順位から止める", () => {
  const u = (id, top) => ({ user_id: id, top });
  const list = [u("a", 4), u("b", 3), u("c", 2), u("d", 1), u("e", 2)];
  const r = allocate(list, { quota: 200, overage: null, used: 195, reserveLeft: 3 });
  assert.deepEqual(r.send.map((x) => x.user_id), ["d", "c"]);     // 残り 200-195-3=2 → d(有料) で1、c で1
  assert.deepEqual(r.skip.map((x) => x.user_id), ["e", "b", "a"]);
  const full = allocate(list, { quota: 200, overage: null, used: 200, reserveLeft: 0 });
  assert.deepEqual(full.send.map((x) => x.user_id), ["d"]);        // 枠が尽きても有料の人には送る
  const std = allocate(list, { quota: 100, overage: 3, used: 100, reserveLeft: 0 });
  assert.deepEqual(std.send.map((x) => x.user_id), ["d", "c", "e", "b"]);   // 超過できるプラン：2・3は届け、4は止める
});

test("サービス終了の予告から30日後は、無料の人には送らない", async () => {
  const { env, sent } = setup();
  await users(env, [["p", "paid"], ["f", "free"]]);
  await route(post("/api/shutdown", { end_date: "2099-01-01", free_stop: "2000-01-01" }, auth), env);
  await deliver(env, "flash");
  assert.deepEqual(multicasts(sent).map((m) => m.body.to), [["p"]]);
});

test("送らなかったお知らせも「受付中」で見られる。登録していないサービスの7日以内の速報は新着で見られる", async () => {
  const { env } = setup();
  await users(env, [["f", "free"]]);
  await deliver(env, "flash", "i1");
  await deliver(env, "flash", "i2");                                      // 月1件の上限で送らなかった分
  await route(post("/api/deliver", { ...deliverBody("flash", "n1"), service_id: "rakuten" }, auth), env);
  const r = await answerMenu(env, "f", "受付中");
  const texts = r.messages.map((m) => m.text);
  assert.ok(texts.includes("free-flash-i2"));
  assert.ok(texts.includes("【新着】free-flash-n1"));
});

test("送った・止めたものは7日、待っているものも40日で消す", async () => {
  const { env } = setup();
  const old = new Date(Date.now() - 8 * 864e5).toISOString(), older = new Date(Date.now() - 41 * 864e5).toISOString();
  await env.DB.prepare("INSERT INTO outbox (user_id, created_at, day, priority, kind, text, status) VALUES ('a', ?, 'd', 2, 'alert', 't', 'sent'), ('b', ?, 'd', 2, 'alert', 't', 'queued'), ('c', ?, 'd', 2, 'alert', 't', 'queued')").bind(old, old, older).run();
  await pruneOutbox(env);
  assert.deepEqual((await env.DB.prepare("SELECT user_id FROM outbox").all()).results.map((r) => r.user_id), ["b"]);
});

test("A13 より前の記録も種類から順位に分ける", () => {
  assert.deepEqual(splitByPriority([{ kind: "alert", paid: 2, free: 5 }, { kind: "leak", free: 3 }, { kind: "batch_p3", priority: 3, free: 4 }, { kind: "reminder_free", free: 1 }]),
    { 1: 2, 2: 5, 3: 5, 4: 3 });
});

const plans = linePlans.plans;
const base = { plans, current: "communication", freeCount: 100, convRate: 0.02, avgMonthly: 300, churnRate: 0.05, monthsSinceStart: 6, budget: 5500, mrr: 3000 };

test("プランの勧め：有料の人の分が入らなければ緊急で上位へ", () => {
  const r = recommend({ ...base, need: { 1: 250, 2: 0, 3: 0, 4: 0 } });
  assert.equal(r.action, "upgrade");
  assert.equal(r.urgent, true);
  assert.equal(r.to, "light");
});

test("プランの勧め：見込み人数 × LTV が差額以上なら上位へ、足りなければ止まるお知らせを伝える", () => {
  assert.equal(ltv({ avgMonthly: 300, churnRate: 0.05 }), 5784);   // 300 × 0.964 ÷ 0.05
  assert.equal(planCost(plans[0], 201), null);
  assert.equal(planCost(plans[2], 30010), 15030);
  const need = { 1: 50, 2: 150, 3: 50, 4: 10 };
  const yes = recommend({ ...base, need, freeCount: 1000 });         // 1000 × 0.02 × 5784 ≒ 115,680 ≥ 5,000
  assert.equal(yes.action, "upgrade");
  assert.equal(yes.to, "light");
  const no = recommend({ ...base, need, freeCount: 30 });            // 30 × 0.02 × 5784 ≒ 3,470 < 5,000
  assert.equal(no.action, "stay");
  assert.ok(no.stops.length > 0);
  const early = recommend({ ...base, need, freeCount: 30, monthsSinceStart: 3 });   // 4か月目まで：予算 5,500円 まで
  assert.equal(early.action, "upgrade");
  assert.ok(planMessage(no).includes("切り替えない場合"));
});

test("プランの勧め：漏えい速報のためだけに上位プランは勧めない", () => {
  const r = recommend({ ...base, need: { 1: 50, 2: 50, 3: 50, 4: 500 }, freeCount: 100000 });
  assert.equal(r.action, "stay");
  assert.match(r.stops[0], /順位4/);
});

test("プランの勧め：下位で足りる月が2か月続いたら下げる", () => {
  const args = { ...base, current: "light", need: { 1: 10, 2: 50, 3: 20, 4: 10 } };
  const first = recommend(args);
  assert.equal(first.action, "stay");
  assert.equal(first.cheaperStreak, 1);
  const second = recommend({ ...args, cheaperStreak: first.cheaperStreak });
  assert.equal(second.action, "downgrade");
  assert.equal(second.to, "communication");
});

test("プランの勧め：5か月目以降、LINE の費用が MRR の40%超で元が取れない月が2か月続いたら節約モード", () => {
  const args = { ...base, current: "light", need: { 1: 100, 2: 3000, 3: 500, 4: 0 }, freeCount: 20, mrr: 6000 };
  const first = recommend(args);
  assert.equal(first.saving_mode, undefined);
  const second = recommend({ ...args, unprofitableStreak: first.unprofitableStreak });
  assert.equal(second.saving_mode, true);
  assert.equal(recommend({ ...args, monthsSinceStart: 4, unprofitableStreak: 5 }).saving_mode, undefined);
});

test("毎月20日だけ計算して運営者に知らせ、ダッシュボードに出す", async () => {
  const { env, sent } = setup();
  assert.equal(await monthlyPlanCheck(env, new Date("2026-12-18T23:00:00Z")), null);
  const r = await monthlyPlanCheck(env, new Date("2026-12-19T23:00:00Z"));   // 12/20 の朝
  assert.match(r.text, /LINE のプラン/);
  assert.equal(sent.filter((s) => s.url.endsWith("/message/push")).length, 0);   // 急ぎでないので LINE には送らず記録だけ
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM operator_notices WHERE line = 0").first("n"), 1);
  const html = renderDashboard(await loadDashboard(env), "q");
  for (const w of ["LINE の配信", "取り置き", "1通あたりの費用", "LINE の費用 ÷ MRR", "来月の勧め", "無料・漏えい速報"]) assert.ok(html.includes(w), w);
});

test("初期データの取り込み（silent）は事案を保存するだけで、だれにも送らない", async () => {
  const { env, sent } = setup();
  await users(env, [["p", "paid"], ["f", "free"]]);
  const r = await (await deliver(env, "alert", "imp1", { silent: true, record: { official_url: "https://x", compensation_status: "あり", deadline: "2099-01-01" } })).json();
  assert.equal(r.saved, true);
  assert.equal(multicasts(sent).length, 0);
  const row = await env.DB.prepare("SELECT comp_status, flashed_at FROM incidents WHERE id = 'imp1'").first();
  assert.deepEqual([row.comp_status, row.flashed_at], ["あり", null]);
  const menu = await answerMenu(env, "p", "受付中");
  assert.ok(menu.messages.some((m) => m.text === "paid-alert-imp1"));
});
