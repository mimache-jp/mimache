// X の OAuth 2.0（Authorization Code + PKCE）：運営者だけが始められる・state は1回だけ・トークンは暗号化して保存・
// 投稿のたびに取り直してローテーションを保存・取り直せないときは「再許可が必要」を1回だけ
import test from "node:test";
import assert from "node:assert/strict";
import { setup, post } from "./helpers.mjs";
import { route } from "../src/index.js";
import { config } from "../src/config.js";
import { signAdmin } from "../src/admin.js";
import { xAuthLinkFor, xAuthorize, xCallback, xPost, xCheck, unseal } from "../src/xauth.js";

const NOON = new Date("2026-12-14T03:00:00Z");       // JST 12時（静かな時間の外）
const auth = { authorization: "Bearer deliver-token" };
const b64url = (buf) => Buffer.from(buf).toString("base64url");

function xSetup({ refreshStatus = 200, rotate = true } = {}) {
  config.sns.x_client_id = "cid";
  const s = setup({ env: { X_CLIENT_SECRET: "csecret" } });
  const line = globalThis.fetch;
  const x = [];
  let n = 0;
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u === "https://api.x.com/2/oauth2/token") {
      const p = Object.fromEntries(new URLSearchParams(init.body));
      x.push({ kind: "token", p, auth: init.headers.authorization });
      if (p.grant_type === "authorization_code") {
        return new Response(JSON.stringify({ access_token: "A-0", refresh_token: "R-1", scope: "tweet.read tweet.write users.read offline.access" }), { status: 200 });
      }
      if (refreshStatus !== 200) return new Response(JSON.stringify({ error: "invalid_request" }), { status: refreshStatus });
      n += 1;
      return new Response(JSON.stringify({ access_token: `A-${n}`, ...(rotate ? { refresh_token: `R-${n + 1}` } : {}) }), { status: 200 });
    }
    if (u === "https://api.x.com/2/users/me") {
      x.push({ kind: "me", auth: init.headers.authorization });
      return new Response(JSON.stringify({ data: { id: "1", username: "mimache" } }), { status: 200 });
    }
    if (u === "https://api.x.com/2/tweets") {
      x.push({ kind: "tweet", auth: init.headers.authorization, body: JSON.parse(init.body) });
      return new Response(JSON.stringify({ data: { id: "999" } }), { status: 201 });
    }
    return line(url, init);
  };
  return { ...s, x };
}
const pushes = (sent) => sent.filter((s) => s.url.endsWith("/message/push")).map((s) => s.body.messages[0].text);
const stored = (env, name) => env.DB.prepare("SELECT sealed FROM oauth_tokens WHERE name = ?").bind(name).first("sealed");

async function authorize(env, now = Date.now()) {
  const res = await xAuthorize(new Request(`https://w.example/x/authorize?${await signAdmin(env, now)}`), env, now);
  assert.equal(res.status, 302);
  return new URL(res.headers.get("location"));
}

test("開始URLは運営者だけ・署名つき。state と PKCE（S256）で X の許可画面へ", async () => {
  const { env } = xSetup();
  assert.equal(await xAuthLinkFor(env, "Uother"), null);
  assert.match(await xAuthLinkFor(env, "Uoperator"), /\/x\/authorize\?exp=\d+&sig=/);
  assert.equal((await route(new Request("https://w.example/x/authorize"), env)).status, 404);
  const loc = await authorize(env);
  assert.equal(loc.origin + loc.pathname, "https://x.com/i/oauth2/authorize");
  const q = loc.searchParams;
  assert.equal(q.get("response_type"), "code");
  assert.equal(q.get("client_id"), "cid");
  assert.equal(q.get("scope"), "tweet.read tweet.write users.read offline.access");
  assert.equal(q.get("redirect_uri"), `${config.worker_url}/x/callback`);
  assert.equal(q.get("code_challenge_method"), "S256");
  assert.ok(q.get("state").length >= 40);
  const sealed = await stored(env, "x_pending");
  assert.ok(sealed.startsWith("v1.") && !sealed.includes(q.get("state")));   // 平文では置かない
  const pending = JSON.parse(await unseal(env, sealed));
  assert.equal(b64url(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(pending.verifier))), q.get("code_challenge"));
});

test("コールバック：state がちがえば断る。正しければコードを換え、リフレッシュトークンを暗号化して保存。state は1回だけ", async () => {
  const { env, x } = xSetup();
  const loc = await authorize(env);
  const state = loc.searchParams.get("state");
  const cb = (st) => xCallback(new Request(`https://w.example/x/callback?code=C1&state=${st}`), env);
  assert.equal((await cb("wrong")).status, 400);
  assert.equal(x.length, 0);
  const loc2 = await authorize(env);
  const ok = await cb(loc2.searchParams.get("state"));
  assert.equal(ok.status, 200);
  assert.match(await ok.text(), /X の許可が済みました/);
  const tok = x.find((c) => c.kind === "token");
  assert.equal(tok.p.grant_type, "authorization_code");
  assert.equal(tok.p.code, "C1");
  assert.ok(tok.p.code_verifier.length >= 43);
  assert.equal(tok.auth, `Basic ${btoa("cid:csecret")}`);
  const sealed = await stored(env, "x_refresh");
  assert.ok(sealed && !sealed.includes("R-1"));
  assert.equal(await unseal(env, sealed), "R-1");
  assert.equal((await cb(loc2.searchParams.get("state"))).status, 400);   // 2回目は使えない
  assert.equal(await stored(env, "x_pending"), null);
  void state;
});

test("投稿のたびにトークンを取り直し、新しいリフレッシュトークンを保存し直す。URL 入り・試運転は断る", async () => {
  const { env, x } = xSetup();
  const loc = await authorize(env);
  await xCallback(new Request(`https://w.example/x/callback?code=C1&state=${loc.searchParams.get("state")}`), env);
  const r1 = await (await route(post("/api/sns/x-post", { text: "本文" }, auth), env)).json();
  assert.equal(r1.id, "999");
  const t1 = x.filter((c) => c.kind === "tweet")[0];
  assert.equal(t1.auth, "Bearer A-1");
  assert.deepEqual(t1.body, { text: "本文" });
  assert.equal(await unseal(env, await stored(env, "x_refresh")), "R-2");
  await xPost(post("/x", { text: "二つめ" }), env, NOON);
  assert.equal(x.filter((c) => c.kind === "token").at(-1).p.refresh_token, "R-2");
  assert.equal(await unseal(env, await stored(env, "x_refresh")), "R-3");
  assert.equal((await route(post("/api/sns/x-post", { text: "くわしくは https://a.jp" }, auth), env)).status, 400);
  assert.equal((await route(post("/api/sns/x-post", { text: "本文" }), env)).status, 401);
  env.DRY_RUN = "1";
  assert.equal((await xPost(post("/x", { text: "本文" }), env, NOON)).status, 409);
  env.DRY_RUN = "0";
  const c = await (await xCheck(env, NOON)).json();
  assert.deepEqual(c, { ok: true, status: 200 });
});

test("取り直せないときは「X の再許可が必要です」を1回だけ。再許可で元に戻る。秘密を入れ替えたときも再許可", async () => {
  const { env, sent } = xSetup({ refreshStatus: 400 });
  assert.deepEqual(await (await xPost(post("/x", { text: "本文" }), env, NOON)).json(), { error: "reauth", status: 0, retry: false });
  assert.equal(pushes(sent).length, 1);
  assert.match(pushes(sent)[0], /X の再許可が必要です（まだ許可されていません）。LINE で「X許可」と送ると/);
  const loc = await authorize(env);
  await xCallback(new Request(`https://w.example/x/callback?code=C1&state=${loc.searchParams.get("state")}`), env);
  await xPost(post("/x", { text: "本文" }), env, NOON);
  await xPost(post("/x", { text: "本文" }), env, NOON);
  assert.equal(pushes(sent).length, 2);                                     // 再許可で印が消え、次の失敗で1回だけ
  assert.match(pushes(sent)[1], /トークンを取り直せません（HTTP 400）/);
  const other = xSetup();
  const loc2 = await authorize(other.env);
  await xCallback(new Request(`https://w.example/x/callback?code=C1&state=${loc2.searchParams.get("state")}`), other.env);
  other.env.X_CLIENT_SECRET = "rotated";
  assert.equal((await (await xCheck(other.env, NOON)).json()).error, "reauth");
  assert.match(pushes(other.sent)[0], /保存したトークンを読めません/);
});

test("テストのあと config を元に戻す", () => { config.sns.x_client_id = ""; });
