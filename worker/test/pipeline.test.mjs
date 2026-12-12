import test from "node:test";
import assert from "node:assert/strict";
import { setup, post } from "./helpers.mjs";
import { route } from "../src/index.js";
import { checkPipeline, dispatch } from "../src/pipeline.js";
import { scheduled } from "../src/cron.js";

const auth = { authorization: "Bearer deliver-token" };
const req = (method, path, body, headers = {}) => new Request("https://w.example" + path, { method, headers, body });

test("巡回の状態は鍵つきで預けて取り出せる。知らない名前・大きすぎるものは断る", async () => {
  const { env } = setup();
  assert.equal((await route(req("GET", "/api/state/incidents.json"), env)).status, 401);
  assert.equal((await route(req("GET", "/api/state/incidents.json", undefined, auth), env)).status, 404);
  assert.equal((await route(req("PUT", "/api/state/incidents.json", '{"a":1}', auth), env)).status, 200);
  assert.equal(await (await route(req("GET", "/api/state/incidents.json", undefined, auth), env)).text(), '{"a":1}');
  assert.equal((await route(req("PUT", "/api/state/seen.json", "{}", auth), env)).status, 200);   // 既読の記事・巡回先を最後に読んだ時刻
  assert.equal((await route(req("PUT", "/api/state/secret.txt", "x", auth), env)).status, 404);
  assert.equal((await route(req("PUT", "/api/state/log.jsonl", "x".repeat(1_600_000), auth), env)).status, 413);
});

test("速報アーカイブは預けたページだけを公開し、おかしな名前は受け付けない", async () => {
  const { env } = setup();
  assert.equal((await route(post("/api/archive", { path: "index.html", html: "<h1>一覧</h1>" }, auth), env)).status, 200);
  await route(post("/api/archive", { path: "amazon-abc.html", html: "<h1>A</h1>" }, auth), env);
  assert.equal((await route(post("/api/archive", { path: "../x.html", html: "x" }, auth), env)).status, 400);
  assert.equal((await route(post("/api/archive", { path: "a.html", html: "x" }), env)).status, 401);
  const list = await route(req("GET", "/incidents/"), env);
  assert.equal(list.status, 200);
  assert.match(list.headers.get("content-type"), /text\/html/);
  assert.equal(await list.text(), "<h1>一覧</h1>");
  assert.equal(await (await route(req("GET", "/incidents/amazon-abc.html"), env)).text(), "<h1>A</h1>");
  assert.equal((await route(req("GET", "/incidents/none.html"), env)).status, 404);
});

test("workflow_dispatch：トークンがなければ呼ばない。失敗は記録する", async () => {
  const { env } = setup();
  assert.deepEqual(await dispatch(env), { skipped: "no_token" });
  const calls = [];
  globalThis.fetch = async (url, init) => { calls.push({ url: String(url), init }); return new Response(null, { status: calls.length === 1 ? 204 : 401 }); };
  env.GH_DISPATCH_TOKEN = "gh";
  assert.deepEqual(await dispatch(env, "report"), { ok: true });
  assert.equal(calls[0].url, "https://api.github.com/repos/mimache-jp/mimache/actions/workflows/pipeline.yml/dispatches");
  assert.deepEqual(JSON.parse(calls[0].init.body), { ref: "main", inputs: { task: "report" } });
  assert.equal(calls[0].init.headers.authorization, "Bearer gh");
  assert.deepEqual(await dispatch(env), { error: 401 });
  assert.match(await env.DB.prepare("SELECT value FROM settings WHERE key = 'pipeline_dispatch_error'").first("value"), /^pipeline.yml 401 /);
});

test("巡回が6時間成功していなければ、止まっているあいだに1回だけ運営者に知らせる", async () => {
  const { env, sent } = setup({ env: { GH_DISPATCH_TOKEN: "gh" } });
  const pushes = () => sent.filter((s) => s.url.endsWith("/message/push")).length;
  const t0 = Date.parse("2026-12-12T00:00:00Z");
  assert.equal(await checkPipeline(env, new Date(t0)), null);                       // 見張りを始める
  assert.equal(await checkPipeline(env, new Date(t0 + 5 * 3600e3)), null);
  assert.equal((await checkPipeline(env, new Date(t0 + 6 * 3600e3))).alerted, true);
  assert.equal(await checkPipeline(env, new Date(t0 + 9 * 3600e3)), null);          // 同じ停止では1回だけ
  assert.equal(pushes(), 1);
  await route(post("/api/heartbeat", { task: "run" }, auth), env);                  // 動き出した
  const last = Date.parse(await env.DB.prepare("SELECT value FROM settings WHERE key = 'pipeline_last_run'").first("value"));
  assert.equal(await checkPipeline(env, new Date(last + 1 * 3600e3)), null);
  assert.equal((await checkPipeline(env, new Date(last + 7 * 3600e3))).alerted, true);   // また止まった
  assert.equal(pushes(), 2);
  const none = setup();
  assert.equal(await checkPipeline(none.env, new Date(t0 + 99 * 3600e3)), null);    // トークンがない準備前は知らせない
});

test("30分ごとの Cron で巡回を起動する", async () => {
  const { env } = setup({ env: { GH_DISPATCH_TOKEN: "gh" } });
  const urls = [];
  globalThis.fetch = async (url) => { urls.push(String(url)); return new Response(null, { status: 204 }); };
  const r = await scheduled({ cron: "*/30 * * * *", scheduledTime: Date.parse("2026-12-12T00:30:00Z") }, env);
  assert.deepEqual(r.dispatch, { ok: true });
  assert.ok(urls[0].endsWith("/pipeline.yml/dispatches"));
});

test("巡回が自動で追加した会社は、登録フォームの一覧（/services.json）にも出る。おかしな id は出さない", async () => {
  const { env } = setup();
  const before = await (await route(req("GET", "/services.json"), env)).json();
  const autos = { "auto-mihon-co-jp": { name: "見本商事", domains: ["mihon.co.jp"], auto_added: true, added_at: "2026-12-12", evidence_url: "https://www.mihon.co.jp/a" },
    "Bad ID": { name: "x" } };
  assert.equal((await route(req("PUT", "/api/state/services_auto.json", JSON.stringify(autos), auth), env)).status, 200);
  const list = await (await route(req("GET", "/services.json"), env)).json();
  assert.equal(list.length, before.length + 1);
  const added = list.find((s) => s.id === "auto-mihon-co-jp");
  assert.deepEqual(added, { id: "auto-mihon-co-jp", name: "見本商事", category: "自動追加", auto_added: true });   // 巡回先・根拠などの内部情報は出さない
});
