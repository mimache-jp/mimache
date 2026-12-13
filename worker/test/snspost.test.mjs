// SNS（X・スレッズ）の自動投稿：公開前は預からない・1日3件・コツは12時台・まとめは日曜20時台・2回は投稿しない・夜は知らせを7時に
import test from "node:test";
import assert from "node:assert/strict";
import { setup, post } from "./helpers.mjs";
import { route } from "../src/index.js";
import { snsPlan, snsResult, queueSns } from "../src/snspost.js";

const auth = { authorization: "Bearer deliver-token" };
const T = { x: "【漏えいの公式発表】テスト", threads: "【漏えいの公式発表】テスト\n公式発表：https://a.co.jp" };
const pushes = (sent) => sent.filter((s) => s.url.endsWith("/message/push")).map((s) => s.body.messages[0].text);
const at = (iso) => new Date(iso);
const req = (body) => post("/x", body, auth);
const launch = (env, iso = "2026-12-01T00:00:00.000Z") => env.DB.prepare("INSERT INTO settings (key, value, updated_at) VALUES ('launched_at', ?, 'x')").bind(iso).run();
const inc = (env, id, first) => env.DB.prepare("INSERT INTO incidents (id, service_id, official_url, free_text, paid_text, kind, updated_at, first_seen_at, published) VALUES (?, 'amazon', 'https://a', 'f', 'p', 'flash', 'x', ?, '2026-12-10')").bind(id, first).run();
const plan = async (env, iso) => (await snsPlan(env, at(iso))).json();

test("公開前は預からない。速報は公開後に確かめた事案だけ。見舞金は公開後なら前の事案も。同じものは1回", async () => {
  const { env } = setup();
  await inc(env, "new", "2026-12-05T00:00:00.000Z");
  await inc(env, "old", "2026-11-01T00:00:00.000Z");
  assert.equal((await (await queueSns(req({ kind: "leak", incident_id: "new", texts: T }), env, at("2026-12-06T00:00:00Z"))).json()).reason, "before_launch");
  await launch(env);
  const q = async (kind, id) => (await queueSns(req({ kind, incident_id: id, texts: T }), env, at("2026-12-06T00:00:00Z"))).json();
  assert.equal((await q("leak", "new")).queued, true);
  assert.equal((await q("leak", "new")).queued, false);                     // 2回目は預からない
  assert.equal((await q("leak", "old")).reason, "before_launch");
  assert.equal((await q("money", "old")).queued, true);
  assert.equal((await q("leak", "nothing")).reason, "unknown_incident");
  assert.equal((await route(post("/api/sns/queue", { kind: "leak", incident_id: "new", texts: T }), env)).status, 401);
  assert.equal((await route(post("/api/sns/queue", { kind: "tip", incident_id: "new", texts: T }, auth), env)).status, 400);
});

test("1日3件まで・48時間を過ぎた速報は投稿しない・コツは12時台・まとめは日曜20時台", async () => {
  const { env } = setup();
  await launch(env);
  for (let i = 0; i < 5; i++) {
    await inc(env, `n${i}`, "2026-12-05T00:00:00.000Z");
    await queueSns(req({ kind: "leak", incident_id: `n${i}`, texts: T }), env, at("2026-12-13T00:00:00Z"));
  }
  await inc(env, "stale", "2026-12-05T00:00:00.000Z");
  await queueSns(req({ kind: "leak", incident_id: "stale", texts: T }), env, at("2026-12-10T00:00:00Z"));
  // 2026-12-13 は日曜。12時台（JST）= 03時台（UTC）
  let p = await plan(env, "2026-12-13T03:10:00Z");
  assert.deepEqual(p.queue.map((q) => q.ref), ["n0", "n1", "n2"]);
  assert.equal(p.tip_due, true);
  assert.equal(p.weekly_due, false);
  for (const q of p.queue) await snsResult(req({ ...q, x: { status: "posted", id: "1" }, threads: { status: "posted", id: "2" } }), env, at("2026-12-13T03:11:00Z"));
  p = await plan(env, "2026-12-13T04:10:00Z");
  assert.equal(p.queue.length, 0);                                           // きょうは3件まで
  assert.equal(p.tip_due, false);                                            // 12時台だけ
  assert.equal((await env.DB.prepare("SELECT status FROM sns_posts WHERE ref = 'stale'").first("status")), "skipped");
  p = await plan(env, "2026-12-13T11:10:00Z");                               // 日曜 20時台（JST）
  assert.equal(p.weekly_due, true);
  assert.equal(p.week, "2026-12-07");
  assert.deepEqual([p.weekly.leaks, p.weekly.from, p.weekly.to], [6, "2026-12-07", "2026-12-13"]);
  p = await plan(env, "2026-12-14T03:10:00Z");
  assert.deepEqual(p.queue.map((q) => q.ref), ["n3", "n4"]);                 // 翌日に残り
});

test("試運転は記録だけ（どこにも送らない）。同じものは2回記録しない。コツの順番は本当に投稿した数で進む", async () => {
  const { env, sent } = setup();
  const r = { kind: "tip", ref: "2026-12-13", texts: T, x: { status: "dry" }, threads: { status: "dry" } };
  assert.equal((await (await snsResult(req(r), env, at("2026-12-13T03:10:00Z"))).json()).status, "dry");
  assert.equal(pushes(sent).length, 0);
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM sns_posts WHERE status = 'dry'").first("n"), 1);
  assert.equal((await (await snsResult(req(r), env, at("2026-12-13T03:20:00Z"))).json()).reason, "already");
  let p = await plan(env, "2026-12-14T03:10:00Z");
  assert.deepEqual([p.tip_due, p.tip_index], [true, 0]);                    // 試運転の日は進めない
  await snsResult(req({ ...r, ref: "2026-12-14", x: { status: "posted", id: "1" }, threads: { status: "dry" } }), env, at("2026-12-14T03:11:00Z"));
  assert.equal(pushes(sent).length, 0);
  p = await plan(env, "2026-12-15T03:10:00Z");
  assert.deepEqual([p.tip_due, p.tip_index], [true, 1]);
});

test("失敗は運営者へ。夜（0〜7時）は止めて、7時以降にまとめて1回", async () => {
  const { env, sent } = setup();
  const r = (ref) => ({ kind: "tip", ref, texts: T, x: { status: "failed", error: "HTTP 503" }, threads: { status: "posted", id: "t" } });
  await snsResult(req(r("2026-12-13")), env, at("2026-12-12T18:30:00Z"));   // JST 3時半
  assert.equal(pushes(sent).length, 0);
  await plan(env, "2026-12-12T21:05:00Z");                                   // JST 6時：まだ
  assert.equal(pushes(sent).length, 0);
  await plan(env, "2026-12-12T22:05:00Z");                                   // JST 7時
  assert.equal(pushes(sent).length, 1);
  assert.match(pushes(sent)[0], /Xへの投稿に失敗しました（漏えい対策のコツ・やり直しても失敗）：HTTP 503/);
  await plan(env, "2026-12-12T23:05:00Z");
  assert.equal(pushes(sent).length, 1);
  await snsResult(req(r("2026-12-14")), env, at("2026-12-14T03:10:00Z"));   // 昼はすぐ
  assert.equal(pushes(sent).length, 2);
});

test("X の上限の8割で月に1回知らせる。投稿後に内容が変わったら投稿し直さず知らせる", async () => {
  const { env, sent } = setup();
  for (let i = 0; i < 72; i++) {
    await snsResult(req({ kind: "tip", ref: `r${i}`, texts: T, x: { status: "posted", id: `${i}` }, threads: { status: "off" } }), env, at("2026-12-13T03:10:00Z"));
  }
  const warn = pushes(sent).filter((t) => /X の今月の投稿が 72件/.test(t));
  assert.equal(warn.length, 1);
  assert.equal((await plan(env, "2026-12-13T04:00:00Z")).x_month, 72);
  await launch(env);
  await inc(env, "m1", "2026-12-05T00:00:00.000Z");
  await queueSns(req({ kind: "money", incident_id: "m1", texts: T }), env, at("2026-12-13T03:00:00Z"));
  await snsResult(req({ kind: "money", ref: "m1", texts: T, x: { status: "posted", id: "9" }, threads: { status: "posted", id: "8" } }), env, at("2026-12-13T03:10:00Z"));
  const changed = await (await queueSns(req({ kind: "money", incident_id: "m1", texts: { ...T, x: "ちがう額" } }), env, at("2026-12-13T05:00:00Z"))).json();
  assert.equal(changed.reason, "changed_after_post");
  assert.match(pushes(sent).at(-1), /新しい公式発表の内容がちがいます/);
});
