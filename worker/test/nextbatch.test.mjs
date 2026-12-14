// next-batch.md 追加 A・D（Worker 側）
import test from "node:test";
import assert from "node:assert/strict";
import { setup, post } from "./helpers.mjs";
import { route } from "../src/index.js";
import { answerFlash, ongoingMessages } from "../src/webhook.js";
import { quickReply } from "../src/outbox.js";
import { checkPipelineStale, isQuiet, notifyStops, postStops } from "../src/stops.js";
import { every10 } from "../src/pipeline.js";
import { checkFeed, titlesOf } from "../src/watch.js";
import { matchService } from "../src/public.js";
import { correctIncident } from "../src/deliver.js";

const auth = { authorization: "Bearer deliver-token" };
const pushes = (sent) => sent.filter((s) => s.url.endsWith("/message/push"));
const multicastTo = (sent) => sent.filter((s) => s.url.endsWith("/message/multicast")).flatMap((s) => s.body.to);
const user = (env, id, plan = "free") =>
  env.DB.prepare("INSERT INTO users (user_id, created_at, plan, blocked, registered_at) VALUES (?, 'x', ?, 0, 'x')").bind(id, plan).run();
const reg = (env, id, sid) => env.DB.prepare("INSERT INTO user_services (user_id, service_id) VALUES (?, ?)").bind(id, sid).run();

const flash = (over = {}) => ({
  incident_id: "inc1", service_id: "rakuten-ichiba", kind: "flash", free_text: "【漏えいの公式発表】テスト", paid_text: "【漏えいの公式発表】テスト",
  record: { official_url: "https://corp.example.co.jp/n/1", compensation_status: "検討中" },
  service_ids: ["rakuten-ichiba", "rakuten-card"], published: "2026-12-11", noticed_at: "2026-12-11T01:00:00Z",
  evidence: { url: "https://corp.example.co.jp/n/1", fetched_at: "2026-12-11T01:05:00Z", page_hash: "abc", quotes: { company: "株式会社見本" }, money_ok: true },
  unsure_text: "対象かどうかは見本からの案内でご確認ください。", ...over,
});

test("A の1・2：関係するサービスを登録している人に届き、証拠は D1 に残る。touch は更新日だけ変える", async () => {
  const { env, sent } = setup();
  await user(env, "card"); await reg(env, "card", "rakuten-card");
  await user(env, "other"); await reg(env, "other", "au");
  const r = await (await route(post("/api/deliver", flash(), auth), env)).json();
  assert.equal(r.free, 1);
  assert.deepEqual((await env.DB.prepare("SELECT user_id FROM outbox").all()).results.map((x) => x.user_id), ["card"]);   // 無料版は19時のまとめ送り
  const links = (await env.DB.prepare("SELECT service_id FROM incident_services WHERE incident_id = 'inc1' ORDER BY service_id").all()).results.map((x) => x.service_id);
  assert.deepEqual(links, ["rakuten-card", "rakuten-ichiba"]);
  const ev = await env.DB.prepare("SELECT * FROM incident_evidence WHERE incident_id = 'inc1'").first();
  assert.equal(ev.page_hash, "abc");
  assert.equal(JSON.parse(ev.quotes).company, "株式会社見本");
  const before = await env.DB.prepare("SELECT free_text, updated_at FROM incidents WHERE id = 'inc1'").first();
  await new Promise((ok) => setTimeout(ok, 5));
  assert.deepEqual(await (await route(post("/api/deliver", { incident_id: "inc1", service_id: "rakuten-ichiba", kind: "touch", silent: true }, auth), env)).json(), { touched: true });
  const after = await env.DB.prepare("SELECT free_text, updated_at FROM incidents WHERE id = 'inc1'").first();
  assert.equal(after.free_text, before.free_text);
  assert.notEqual(after.updated_at, before.updated_at);
});

test("D の4：確認中の配信は前に確認した金額を消さない", async () => {
  const { env } = setup();
  await route(post("/api/deliver", flash({ record: { compensation_status: "あり", amount_yen: 500, amount_text: "500円分", application_required: true, deadline: "2027-01-31" } }), auth), env);
  await route(post("/api/deliver", flash({ kind: "followup_compensation", record: { compensation_status: "確認中", money_pending: true } }), auth), env);
  const i = await env.DB.prepare("SELECT amount_yen, app_required, deadline, comp_status, money_pending FROM incidents WHERE id = 'inc1'").first();
  assert.deepEqual({ ...i }, { amount_yen: 500, app_required: 1, deadline: "2027-01-31", comp_status: "あり", money_pending: 1 });
});

test("A の10：集団訴訟の募集は有料の人だけ", async () => {
  const { env, sent } = setup();
  await user(env, "f"); await reg(env, "f", "au");
  await user(env, "p", "paid"); await reg(env, "p", "au");
  const r = await (await route(post("/api/deliver", { incident_id: "law1", service_id: "au", kind: "followup_lawsuit", free_text: "", paid_text: "見本弁護団が原告の募集を公表しています（公式ページ）" }, auth), env)).json();
  assert.equal(r.paid, 1);
  assert.equal(r.free, 0);
  assert.deepEqual(multicastTo(sent), ["p"]);
});

test("A の4：「分からない」は登録して続報を送り、決まった返事をする", async () => {
  const { env } = setup();
  await route(post("/api/deliver", flash({ silent: true }), auth), env);
  assert.deepEqual(quickReply("ask:inc1").items.map((i) => i.action.label), ["使っている", "以前使っていた", "分からない", "使っていない"]);
  assert.equal(await answerFlash(env, "u1", "inc1", "unsure"), "対象かどうかは見本からの案内でご確認ください。");
  assert.ok(await env.DB.prepare("SELECT 1 FROM user_services WHERE user_id = 'u1' AND service_id = 'rakuten-ichiba'").first());
});

test("A の3：あとから登録した人にも、そのサービスの進行中の事案を返す（90日以内か、受付中・検討中で期限前）", async () => {
  const { env } = setup();
  const today = new Date().toISOString().slice(0, 10);
  await route(post("/api/deliver", flash({ silent: true, published: today }), auth), env);
  await route(post("/api/deliver", flash({ silent: true, incident_id: "old", published: "2025-01-01", record: { compensation_status: "なし" } }), auth), env);
  await user(env, "late");
  const msgs = await ongoingMessages(env, "late", ["rakuten-card"]);
  assert.equal(msgs.length, 1);
  assert.match(msgs[0].text, /^【進行中の公式発表】/);
});

test("A の4：一覧にない入力は別名で照らし、なければ見張り候補に数える", async () => {
  const { env } = setup();
  assert.equal(await matchService(env, "パーク２４"), "times");
  assert.equal(await matchService(env, "ＬＩＮＥヤフー株式会社"), "yahoo");
  assert.equal(await matchService(env, "見本の店"), null);
  await env.DB.prepare("INSERT INTO watch_candidates (key, name, first_at, last_at) VALUES ('見本の店', '見本の店', 'x', 'x')").run();
  const list = await (await route(new Request("https://w.example/api/candidates", { headers: auth }), env)).json();
  assert.equal(list.candidates[0].name, "見本の店");
  await route(post("/api/candidates", { key: "見本の店", status: "not_found" }, auth), env);
  assert.equal((await (await route(new Request("https://w.example/api/candidates", { headers: auth }), env)).json()).candidates.length, 0);
});

test("D の5：止まったらすぐ知らせ、30分ごとに繰り返す。夜間（0〜7時）は繰り返さず7時に1回。直ったら1回だけ「復旧しました」", async () => {
  const { env, sent } = setup({ env: { DRY_RUN: "1" } });                 // 試運転中も運営者には届く
  const at = (h, m = 0) => new Date(Date.UTC(2026, 11, 12, h - 9, m));    // 日本時間
  const since = at(14).toISOString();
  const report = (items, now) => postStops(post("/api/stops", { active: items }, auth), env, now);
  await report([{ key: "budget", since, label: "AI の費用が上限に達しました", fix: "costs.json を上げる" }], at(14));
  assert.equal(pushes(sent).length, 1);
  assert.match(pushes(sent)[0].body.messages[0].text, /止まっています：AI の費用が上限に達しました[\s\S]*直し方：costs\.json を上げる/);
  await notifyStops(env, at(14, 20));
  assert.equal(pushes(sent).length, 1);
  await notifyStops(env, at(14, 30));
  assert.equal(pushes(sent).length, 2);                                     // 30分後にもう一度
  assert.equal(isQuiet(at(23, 59)), false);
  for (const h of [24 + 0, 24 + 1, 24 + 3, 24 + 6]) await notifyStops(env, at(h, 30));
  const n = pushes(sent).length;
  await notifyStops(env, at(24 + 7, 0));
  assert.equal(pushes(sent).length, n + 1);                                 // 7時に1回
  await report([], at(24 + 7, 10));
  const last = pushes(sent).at(-1).body.messages[0].text;
  assert.match(last, /^【みまチェ】復旧しました：AI の費用が上限に達しました/);
  await report([], at(24 + 7, 20));
  assert.equal(pushes(sent).at(-1).body.messages[0].text, last);
  assert.equal(pushes(sent).filter((p) => /復旧しました/.test(p.body.messages[0].text)).length, 1);
  const h = await env.DB.prepare("SELECT key, notices FROM stop_history").all();
  assert.equal(h.results[0].key, "budget");
});

test("D の5：巡回が60分成功していなければ「止まっています」、動き出したら復旧", async () => {
  const { env, sent } = setup({ env: { GH_DISPATCH_TOKEN: "gh" } });
  const t0 = Date.parse("2026-12-12T00:00:00Z");
  assert.equal(await checkPipelineStale(env, new Date(t0)), null);
  assert.equal(await checkPipelineStale(env, new Date(t0 + 50 * 60e3)), null);
  assert.equal((await checkPipelineStale(env, new Date(t0 + 61 * 60e3))).stale, true);
  await notifyStops(env, new Date(t0 + 61 * 60e3));
  assert.match(pushes(sent)[0].body.messages[0].text, /巡回（GitHub Actions の pipeline）が60分以上動いていません/);
  await route(post("/api/heartbeat", { task: "run" }, auth), env);
  await checkPipelineStale(env, new Date());
  assert.match(pushes(sent).at(-1).body.messages[0].text, /復旧しました/);
  const none = setup();
  assert.equal(await checkPipelineStale(none.env, new Date(t0 + 99 * 3600e3)), null);   // トークンがない準備前は見ない
});

test("D の8：登録された会社の一覧を条件つき GET で見て、新しい漏えいの題名があればすぐ巡回を起動する", async () => {
  const { env } = setup({ env: { GH_DISPATCH_TOKEN: "gh" } });
  await user(env, "u"); await reg(env, "u", "times");
  const calls = [];
  let page = '<a href="/n/1">年末年始の営業について</a><a href="/n/2">新しいサービスのお知らせ</a>';
  const fetcher = async (url, init) => {
    calls.push({ url: String(url), headers: init.headers });
    if (!String(url).includes("park24")) return new Response("<a>年末年始の営業について</a>", { status: 200 });   // ほかの会社の一覧は変わらない
    if (init.headers["if-none-match"] === "v2") return new Response(null, { status: 304 });
    return new Response(page, { status: 200, headers: { etag: page.includes("不正アクセス") ? "v2" : "v1" } });
  };
  globalThis.fetch = async (url) => { calls.push({ url: String(url), headers: {} }); return new Response(null, { status: 204 }); };
  const at = (m) => new Date(Date.UTC(2026, 11, 12, 1, m));
  let r = await every10(env, at(10), fetcher);
  assert.equal(r.feeds.hits, 0);                                            // はじめは今ある題名を「見た」とするだけ
  assert.equal(r.dispatch, null);                                           // :10 は30分の起動ではない
  page = '<a href="/n/3">不正アクセスによるお客様情報の流出について</a>' + page;
  r = await every10(env, at(20), fetcher);
  assert.equal(r.feeds.hits, 0);                                            // 同じ URL は30分あける
  r = await every10(env, at(41), fetcher);
  assert.equal(r.feeds.hits, 1);
  assert.deepEqual(r.dispatch, { ok: true });
  assert.ok(calls.some((c) => c.url.endsWith("/pipeline.yml/dispatches")));
  assert.match(calls.find((c) => !c.url.includes("api.github.com")).headers["user-agent"], /^mimache-bot\//);   // ブラウザを名乗らない
  r = await every10(env, at(90), fetcher);
  assert.equal(r.feeds.hits, 0);                                            // 変わっていなければ 304
  assert.ok(calls.some((c) => c.headers["if-none-match"] === "v2"));
  assert.deepEqual(r.dispatch, { ok: true });                               // :30 → 30分ごとの起動
  assert.deepEqual(titlesOf("<rss><item><title><![CDATA[個人情報漏えいのお詫び]]></title></item></rss>"), ["個人情報漏えいのお詫び"]);
});

test("本番での試験：夜間でも30分ごとに再通知、巡回の報告では消えず、解除で「復旧しました」", async () => {
  const { env, sent } = setup({ env: { OPERATOR_USER_ID: "Uop" } });
  const { postStops, notifyStops } = await import("../src/stops.js");
  const at = (h, m) => new Date(Date.UTC(2026, 11, 12, h - 9 + (h < 9 ? 24 : 0), m) - (h < 9 ? 86400e3 : 0));   // JST の時刻
  const post = (body, now) => postStops(new Request("https://w/api/stops", { method: "POST", body: JSON.stringify(body) }), env, now);
  await post({ active: [], drill: "start" }, at(2, 0));                      // 夜間（2時）
  assert.equal(sent.filter((s) => /試験/.test(JSON.stringify(s))).length, 1);
  await post({ active: [] }, at(2, 10));                                     // 巡回の報告では消えない
  assert.equal(sent.filter((s) => /復旧しました/.test(JSON.stringify(s))).length, 0);
  await notifyStops(env, at(2, 20));
  await notifyStops(env, at(2, 30));
  assert.equal(sent.filter((s) => /【みまチェ】止まっています/.test(JSON.stringify(s))).length, 2);   // 30分で再通知
  await post({ active: [], drill: "clear" }, at(2, 35));
  assert.equal(sent.filter((s) => /復旧しました/.test(JSON.stringify(s))).length, 1);
  await notifyStops(env, at(3, 10));
  assert.equal(sent.filter((s) => /【みまチェ】止まっています/.test(JSON.stringify(s))).length, 2);   // 止まった
  const log = JSON.parse(await env.DB.prepare("SELECT value FROM settings WHERE key = 'stop_drill_log'").first("value"));
  assert.deepEqual(log.map((x) => x.kind), ["first", "repeat", "resolved"]);
});

test("見張りの間隔：services.json の会社はすべて見る。1回の実行で同じサイトは1回だけ、同じ URL は30分あける", async () => {
  const { env } = setup();
  const { watchFeeds, watchUrls, MAX_FEEDS } = await import("../src/watch.js");
  const urls = await watchUrls(env);
  assert.ok(urls.length > MAX_FEEDS);                                        // 登録がなくても見る
  const got = [];
  const fetcher = async (url) => { got.push(new URL(String(url)).hostname); return new Response("<a>お知らせの一覧です</a>", { status: 200 }); };
  const t = (m) => new Date(Date.UTC(2026, 11, 12, 1, m));
  await watchFeeds(env, fetcher, t(0));
  assert.equal(new Set(got).size, got.length);                               // 同じサイトは1回だけ
  assert.ok(got.length <= MAX_FEEDS);
  const first = [...got];
  got.length = 0;
  await watchFeeds(env, fetcher, t(10));
  assert.equal(got.filter((h) => first.includes(h) && urls.filter((u) => new URL(u).hostname === h).length === 1).length, 0);   // 30分以内はもう一度読まない
});

test("訂正：その事案のサービスを登録している人だけに、決まった形の文面を送る（DRY_RUN なら送らない）", async () => {
  const { env, sent } = setup({ env: { DRY_RUN: "1" } });
  const auth = { authorization: "Bearer deliver-token" };
  await user(env, "u1"); await reg(env, "u1", "times");
  await user(env, "u2");
  await env.DB.prepare("INSERT INTO incidents (id, service_id, official_url, free_text, paid_text, kind, updated_at) VALUES ('inc1', 'times', 'https://times.example/n/1', 'f', 'p', 'compensation', '2026-12-12')").run();
  let r = await (await route(post("/api/correct", { incident_id: "https://times.example/n/1" }, auth), env)).json();   // 公式発表の URL でも探せる
  assert.equal(r.incident_id, "inc1");
  r = await (await route(post("/api/correct", { incident_id: "inc1" }, auth), env)).json();
  assert.equal(r.users, 1);
  assert.equal(r.official_url, "https://times.example/n/1");
  r = await route(post("/api/correct", { incident_id: "inc1", execute: true, text: "ほかの文面" }, auth), env);
  assert.equal(r.status, 400);                                                // 【訂正】で始まり公式 URL を含む文面だけ
  r = await (await route(post("/api/correct", { incident_id: "inc1", execute: true, text: "【訂正】… 公式発表：https://times.example/n/1" }, auth), env)).json();
  assert.equal(r.dry_run, true);
  assert.equal(sent.filter((s) => s.url.includes("multicast")).length, 0);
  env.DRY_RUN = "0";
  r = await (await correctIncident(post("/api/correct", { incident_id: "inc1", execute: true, text: "【訂正】… 公式発表：https://times.example/n/1" }, auth), env, new Date("2026-12-14T03:00:00Z"))).json();   // 昼（夜中は7時以降に回す）
  assert.equal(r.sent, 1);
  assert.deepEqual(sent.filter((s) => s.url.includes("multicast")).at(-1).body.to, ["u1"]);
  assert.equal((await route(post("/api/correct", { incident_id: "nope" }, auth), env)).status, 404);
  assert.equal((await route(post("/api/correct", { incident_id: "inc1" }), env)).status, 401);
});
