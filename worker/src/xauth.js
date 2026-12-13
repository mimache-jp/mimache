// X（旧 Twitter）への投稿：OAuth 2.0（Authorization Code + PKCE・ユーザーコンテキスト）
// - 2026年12月1日以降に作った X のアプリは OAuth 1.0a を使えないため、OAuth 2.0 で投稿する
// - 初回の許可：運営者が LINE で「X許可」と送ると、10分だけ有効な署名つきの開始URLを返す（/x/authorize）。
//   X の画面で許可すると /x/callback に戻り、リフレッシュトークンを暗号化して D1 の oauth_tokens に置く（利用者のデータとは別の表）
// - 暗号の鍵は Worker の秘密（DELIVER_TOKEN と X_CLIENT_SECRET）から作る（D1 にもリポジトリにも置かない）。どちらかを変えたら再許可
// - 投稿のたびにリフレッシュトークンでアクセストークン（2時間）を取り直し、新しいリフレッシュトークンを保存し直す。
//   取り直せないときは、運営者の LINE に「X の再許可が必要です」と1回だけ知らせる（再許可が済むまで繰り返さない）
// - トークンはログにも応答にも出さない。投稿は Worker が行い、アクセストークンは Worker の外に出さない
import { config } from "./config.js";
import { json, nowIso, timingSafeEqual } from "./util.js";
import { signAdmin, verifyAdmin, LINK_MINUTES } from "./admin.js";
import { snsAlert } from "./snspost.js";

const AUTHORIZE = "https://x.com/i/oauth2/authorize";
const TOKEN = "https://api.x.com/2/oauth2/token";
const TWEETS = "https://api.x.com/2/tweets";
const ME = "https://api.x.com/2/users/me";
export const X_SCOPES = "tweet.read tweet.write users.read offline.access";
const PENDING_MS = LINK_MINUTES * 60e3;
const UA = "mimache-bot/1.0";

export const clientId = () => String((config.sns && config.sns.x_client_id) || "");
export const redirectUri = () => `${config.worker_url}/x/callback`;
const enc = new TextEncoder();
const b64url = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const fromB64 = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
const toB64 = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf)));
const random = (n) => b64url(crypto.getRandomValues(new Uint8Array(n)));

// ---- 暗号（AES-GCM。鍵は Worker の秘密から HKDF で作る）----
async function aesKey(env) {
  if (!env.DELIVER_TOKEN || !env.X_CLIENT_SECRET) throw new Error("no key");
  const base = await crypto.subtle.importKey("raw", enc.encode(`${env.DELIVER_TOKEN}\n${env.X_CLIENT_SECRET}`), "HKDF", false, ["deriveKey"]);
  return crypto.subtle.deriveKey({ name: "HKDF", hash: "SHA-256", salt: enc.encode("mimache-x-oauth"), info: enc.encode("token-store-v1") },
    base, { name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"]);
}

export async function seal(env, text) {
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const ct = await crypto.subtle.encrypt({ name: "AES-GCM", iv }, await aesKey(env), enc.encode(text));
  return `v1.${toB64(iv)}.${toB64(ct)}`;
}

export async function unseal(env, sealed) {
  const [v, iv, ct] = String(sealed || "").split(".");
  if (v !== "v1" || !iv || !ct) throw new Error("bad sealed value");
  const pt = await crypto.subtle.decrypt({ name: "AES-GCM", iv: fromB64(iv) }, await aesKey(env), fromB64(ct));
  return new TextDecoder().decode(pt);
}

const getSealed = (env, name) => env.DB.prepare("SELECT sealed FROM oauth_tokens WHERE name = ?").bind(name).first("sealed");
const putSealed = async (env, name, value) => env.DB.prepare("INSERT OR REPLACE INTO oauth_tokens (name, sealed, updated_at) VALUES (?, ?, ?)")
  .bind(name, await seal(env, value), nowIso()).run();
const dropSealed = (env, name) => env.DB.prepare("DELETE FROM oauth_tokens WHERE name = ?").bind(name).run();
const flag = (env) => env.DB.prepare("SELECT value FROM settings WHERE key = 'x_reauth_notified'").first("value");
const setFlag = (env, v) => env.DB.prepare("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES ('x_reauth_notified', ?, ?)").bind(v, nowIso()).run();

// LINE で「X許可」と送られたとき（運営者だけ）
export async function xAuthLinkFor(env, uid) {
  if (!env.OPERATOR_USER_ID || uid !== env.OPERATOR_USER_ID) return null;
  return `${config.worker_url}/x/authorize?${await signAdmin(env)}`;
}

const page = (title, body, status = 200) => new Response(
  `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex"><title>${title}</title>` +
  `<body style="font-family:sans-serif;max-width:36em;margin:2em auto;padding:0 1em;line-height:1.7"><h1 style="font-size:1.2em">${title}</h1><p>${body}</p></body>`,
  { status, headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store", "x-robots-tag": "noindex", "referrer-policy": "no-referrer" } });
const notFound = () => json({ error: "not found" }, 404);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// GET /x/authorize?exp&sig：署名つき（運営者だけ・10分）。state と PKCE（S256）を作って X の許可画面へ
export async function xAuthorize(req, env, now = Date.now()) {
  const url = new URL(req.url);
  if (!(await verifyAdmin(env, url, now))) return notFound();
  if (!clientId() || !env.X_CLIENT_SECRET) return page("X の許可の準備ができていません", "config/public.json の sns.x_client_id と、GitHub Secrets の X_CLIENT_SECRET を入れてから、もう一度 LINE で「X許可」と送ってください。", 503);
  const state = random(32);
  const verifier = random(64);                       // 86文字（43〜128文字の決まり）
  const challenge = b64url(await crypto.subtle.digest("SHA-256", enc.encode(verifier)));
  await putSealed(env, "x_pending", JSON.stringify({ state, verifier, exp: now + PENDING_MS }));
  const q = new URLSearchParams({ response_type: "code", client_id: clientId(), redirect_uri: redirectUri(), scope: X_SCOPES,
    state, code_challenge: challenge, code_challenge_method: "S256" });
  return new Response(null, { status: 302, headers: { location: `${AUTHORIZE}?${q}`, "cache-control": "no-store", "referrer-policy": "no-referrer" } });
}

const basic = (env) => `Basic ${btoa(`${clientId()}:${env.X_CLIENT_SECRET}`)}`;
async function tokenRequest(env, params) {
  const res = await fetch(TOKEN, { method: "POST", headers: { "content-type": "application/x-www-form-urlencoded", authorization: basic(env), "user-agent": UA },
    body: new URLSearchParams({ ...params, client_id: clientId() }) });
  const body = await res.json().catch(() => ({}));
  return { status: res.status, body };
}

// GET /x/callback?code&state：state を確かめ（1回だけ・10分）、コードをトークンに換えてリフレッシュトークンを保存する
export async function xCallback(req, env, now = Date.now()) {
  const url = new URL(req.url);
  const sealed = await getSealed(env, "x_pending");
  if (!sealed) return page("X の許可を確かめられませんでした", "許可の開始URLの期限が切れたか、すでに使われています。LINE で「X許可」と送り、新しいURLからやり直してください。", 400);
  let pending;
  try { pending = JSON.parse(await unseal(env, sealed)); } catch { pending = null; }
  const state = url.searchParams.get("state") || "";
  if (!pending || pending.exp < now || !state || !timingSafeEqual(state, pending.state)) {
    return page("X の許可を確かめられませんでした", "許可の開始URLの期限が切れたか、別の画面からの戻りです。LINE で「X許可」と送り、新しいURLからやり直してください。", 400);
  }
  await dropSealed(env, "x_pending");                 // state は1回だけ
  if (url.searchParams.get("error")) return page("X の許可が取り消されました", "X の画面で許可されませんでした。投稿するときは、LINE で「X許可」と送ってやり直してください。", 400);
  const code = url.searchParams.get("code");
  if (!code) return page("X の許可を確かめられませんでした", "X から許可のコードが届きませんでした。やり直してください。", 400);
  const { status, body } = await tokenRequest(env, { grant_type: "authorization_code", code, redirect_uri: redirectUri(), code_verifier: pending.verifier });
  if (status !== 200 || !body.refresh_token) {
    return page("X の許可を確かめられませんでした", `X でトークンを受け取れませんでした（HTTP ${status}）。開発者画面のコールバックURLが ${esc(redirectUri())} と同じか、アプリの種類が「ウェブアプリ」（機密クライアント）か確かめて、やり直してください。`, 502);
  }
  const scopes = String(body.scope || "").split(" ");
  if (!scopes.includes("tweet.write") || !scopes.includes("offline.access")) {
    return page("X の許可が足りません", "投稿（tweet.write）と、継続して使う許可（offline.access）が必要です。アプリの権限を「読み取りと書き込み」にしてから、やり直してください。", 400);
  }
  await putSealed(env, "x_refresh", body.refresh_token);
  await setFlag(env, "");
  const me = await fetch(ME, { headers: { authorization: `Bearer ${body.access_token}`, "user-agent": UA } }).then((r) => r.json()).catch(() => ({}));
  const who = me && me.data && me.data.username ? `@${esc(me.data.username)} として` : "";
  return page("X の許可が済みました", `${who}投稿できるようになりました。GitHub の Actions で sns-post を mode=check で動かし、「X：認証 OK」になったら、config/public.json の features.sns_x を true に戻してください。この画面は閉じてかまいません。`);
}

// リフレッシュトークンでアクセストークン（2時間）を取り直す。新しいリフレッシュトークンは保存し直す
export async function xAccessToken(env, now = new Date()) {
  const sealed = await getSealed(env, "x_refresh");
  let refresh = null;
  try { refresh = sealed ? await unseal(env, sealed) : null; } catch { refresh = null; }   // 鍵が変わった（秘密を入れ替えた）ときも再許可
  if (!refresh || !clientId() || !env.X_CLIENT_SECRET) return reauth(env, now, sealed ? "保存したトークンを読めません" : "まだ許可されていません");
  let r;
  try { r = await tokenRequest(env, { grant_type: "refresh_token", refresh_token: refresh }); } catch { return { error: "temporary", status: 0 }; }
  if (r.status === 200 && r.body.access_token) {
    if (r.body.refresh_token && r.body.refresh_token !== refresh) await putSealed(env, "x_refresh", r.body.refresh_token);
    return { token: r.body.access_token };
  }
  if (r.status === 429 || r.status >= 500) return { error: "temporary", status: r.status };
  return reauth(env, now, `トークンを取り直せません（HTTP ${r.status}）`);
}

async function reauth(env, now, why) {
  if ((await flag(env)) !== "1") {
    await setFlag(env, "1");
    await snsAlert(env, `X の再許可が必要です（${why}）。LINE で「X許可」と送ると、許可の開始URL（${LINK_MINUTES}分だけ有効）を返します。それまで X には投稿しません（スレッズは続けます）。`, now);
  }
  return { error: "reauth" };
}

// POST /api/sns/x-post（DELIVER_TOKEN）{ text }：X に投稿する（URL は入れない）
export async function xPost(req, env, now = new Date()) {
  const b = await req.json().catch(() => null);
  const text = b && typeof b.text === "string" ? b.text : "";
  if (!text || text.length > 280 || /https?:/i.test(text)) return json({ error: "bad request" }, 400);
  if (env.DRY_RUN !== "0") return json({ error: "dry_run" }, 409);
  const t = await xAccessToken(env, now);
  if (!t.token) return json({ error: t.error, status: t.status || 0, retry: t.error === "temporary" });
  const res = await fetch(TWEETS, { method: "POST", headers: { authorization: `Bearer ${t.token}`, "content-type": "application/json", "user-agent": UA }, body: JSON.stringify({ text }) });
  const body = await res.json().catch(() => ({}));
  if (res.status === 201 || res.status === 200) return json({ id: String((body.data && body.data.id) || "") });
  return json({ error: "x_error", status: res.status, retry: res.status === 429 || res.status >= 500 });
}

// GET /api/sns/x-check（DELIVER_TOKEN）：投稿はせず、アクセストークンを取り直して /2/users/me を読むだけ
export async function xCheck(env, now = new Date()) {
  const t = await xAccessToken(env, now);
  if (!t.token) return json({ ok: false, error: t.error, status: t.status || 0 });
  const res = await fetch(ME, { headers: { authorization: `Bearer ${t.token}`, "user-agent": UA } });
  return json({ ok: res.status === 200, status: res.status });
}
