// Google アラートの手がかりの受け口：Google の ID トークン（運営用 Gmail・最初のスクリプトだけ）で受け付け、巡回に1回だけ渡す
import test from "node:test";
import assert from "node:assert/strict";
import { setup } from "./helpers.mjs";
import { route } from "../src/index.js";
import { resetCertsForTest, verifyGoogleToken } from "../src/alerts.js";
import { config } from "../src/config.js";

const enc = (o) => Buffer.from(JSON.stringify(o)).toString("base64url");

async function keys() {
  const kp = await crypto.subtle.generateKey({ name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" }, true, ["sign", "verify"]);
  const jwk = { ...(await crypto.subtle.exportKey("jwk", kp.publicKey)), kid: "k1", alg: "RS256", use: "sig" };
  const sign = async (payload) => {
    const h = enc({ alg: "RS256", kid: "k1", typ: "JWT" }), b = enc(payload);
    const sig = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", kp.privateKey, new TextEncoder().encode(`${h}.${b}`));
    return `${h}.${b}.${Buffer.from(sig).toString("base64url")}`;
  };
  return { jwk, sign };
}

const good = (over = {}) => ({ iss: "https://accounts.google.com", aud: "script-1", email: config.contact_email, email_verified: true,
  exp: Math.floor(Date.now() / 1000) + 600, ...over });

test("ID トークン：署名・発行元・期限・運営用のメールアドレスを確かめる", async () => {
  resetCertsForTest();
  const { jwk, sign } = await keys();
  const fetchImpl = async () => new Response(JSON.stringify({ keys: [jwk] }));
  assert.ok(await verifyGoogleToken(await sign(good()), { fetchImpl }));
  assert.equal(await verifyGoogleToken(await sign(good({ email: "someone@example.com" })), { fetchImpl }), null);
  assert.equal(await verifyGoogleToken(await sign(good({ exp: 1 })), { fetchImpl }), null);
  assert.equal(await verifyGoogleToken(await sign(good({ iss: "https://evil.example" })), { fetchImpl }), null);
  const other = await keys();
  assert.equal(await verifyGoogleToken(await other.sign(good()), { fetchImpl }), null);    // 別の鍵で署名
});

test("受け口：最初のスクリプトだけ受け付け、見出しと URL を巡回に1回だけ渡す", async () => {
  const { env } = setup();
  resetCertsForTest();
  const { jwk, sign } = await keys();
  const prev = globalThis.fetch;
  globalThis.fetch = async (u, init) => (String(u).includes("oauth2/v3/certs") ? new Response(JSON.stringify({ keys: [jwk] })) : prev(u, init));
  const send = async (tok, items) => route(new Request("https://w.example/inbox/alerts", { method: "POST",
    headers: { authorization: `Bearer ${tok}`, "content-type": "application/json" }, body: JSON.stringify({ items }) }), env);
  const items = [{ title: "外部委託先システムへの不正アクセスによるお客さま情報の漏えいについて", url: "https://www.example.co.jp/news/1.pdf" },
                 { title: "短い", url: "https://www.example.co.jp/2" }, { title: "http は受け付けないお知らせの見出し", url: "http://x.jp/" }];
  assert.equal((await send("bad", items)).status, 401);
  const r = await send(await sign(good()), items);
  assert.equal((await r.json()).added, 1);
  assert.equal((await send(await sign(good({ aud: "script-2" })), items)).status, 401);    // 別のスクリプトは受け付けない
  assert.equal((await (await send(await sign(good()), items)).json()).added, 0);          // 同じ URL は1回だけ
  const take = () => route(new Request("https://w.example/api/alert-leads", { headers: { authorization: "Bearer deliver-token" } }), env);
  assert.equal((await route(new Request("https://w.example/api/alert-leads"), env)).status, 401);
  const got = await (await take()).json();
  assert.deepEqual(got.items.map((x) => x.url), ["https://www.example.co.jp/news/1.pdf"]);
  assert.equal((await (await take()).json()).items.length, 1);                            // 受け取りの印がなければ、もう一度渡す
  await route(new Request("https://w.example/api/alert-leads/ack", { method: "POST", headers: { authorization: "Bearer deliver-token", "content-type": "application/json" },
    body: JSON.stringify({ ids: got.items.map((x) => x.id) }) }), env);
  assert.equal((await (await take()).json()).items.length, 0);
  globalThis.fetch = prev;
});
