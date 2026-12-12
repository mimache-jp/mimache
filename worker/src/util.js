// 共通の小さな道具
import { config } from "./config.js";
export const json = (body, status = 200, headers = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json; charset=utf-8", ...headers } });
export const nowIso = () => new Date().toISOString();
// 日本時間の日付（YYYY-MM-DD）と月（YYYY-MM）
export const jstDate = (d = new Date()) => new Date(d.getTime() + 9 * 3600e3).toISOString().slice(0, 10);
export const jstMonth = (d = new Date()) => jstDate(d).slice(0, 7);

export function timingSafeEqual(a, b) {
  a = String(a); b = String(b);
  if (a.length !== b.length) return false;
  let r = 0;
  for (let i = 0; i < a.length; i++) r |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return r === 0;
}

export async function hmac(secret, data, hash = "SHA-256", encoding = "hex") {
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(secret), { name: "HMAC", hash }, false, ["sign"]);
  const sig = new Uint8Array(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(data)));
  if (encoding === "base64") return btoa(String.fromCharCode(...sig));
  return [...sig].map((b) => b.toString(16).padStart(2, "0")).join("");
}

// 操作の記録（A3）。detail に個人が分かる情報を入れないこと
export async function logEvent(env, userId, type, detail) {
  const at = nowIso();
  const stmts = [env.DB.prepare("INSERT INTO events (at, user_id, type, detail) VALUES (?, ?, ?, ?)")
    .bind(at, userId || null, type, detail === undefined ? null : JSON.stringify(detail))];
  if (userId) stmts.push(env.DB.prepare("UPDATE users SET last_action = ?, last_action_at = ? WHERE user_id = ?").bind(type, at, userId));
  await env.DB.batch(stmts);
}

// LIFF の ID トークンを LINE に確かめて、利用者ID を返す（だめなら null）
export async function verifyIdToken(env, idToken) {
  if (!idToken) return null;
  const v = await fetch("https://api.line.me/oauth2/v2.1/verify", {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ id_token: idToken, client_id: env.LINE_LOGIN_CHANNEL_ID || config.line_login_channel_id }),
  });
  if (!v.ok) return null;
  return (await v.json()).sub || null;
}
