// Google アラートのメールから取り出した「手がかり」（見出しと URL だけ）の受け口。
// 運営用の Gmail で動く Google Apps Script（tools/alerts/Code.gs）が10分ごとに送ってくる。
// 鍵は使わない：スクリプトが Google の ID トークン（ScriptApp.getIdentityToken）で名乗り、ここで署名・期限・
// メールアドレス（config の contact_email）を確かめる。最初に受け付けたスクリプト（aud）だけをその後も受け付ける。
// 手がかりは事実として使わない。巡回（pipeline/discover.py）が取りに来て、会社の公式ページで確かめたものだけが事案になる。
import { config } from "./config.js";
import { json } from "./util.js";

const CERTS_URL = "https://www.googleapis.com/oauth2/v3/certs";
const ISSUERS = new Set(["https://accounts.google.com", "accounts.google.com"]);
const MAX_ITEMS = 100;          // 1回に受け付ける数
const MAX_WAITING = 1000;       // まだ巡回が取りに来ていない数の上限（それ以上は受け付けない）
const KEEP_DAYS = 14;
let certs = null;               // { at, keys }
export const resetCertsForTest = () => (certs = null);

const b64urlBytes = (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4)), (c) => c.charCodeAt(0));
const b64urlJson = (s) => JSON.parse(new TextDecoder().decode(b64urlBytes(s)));

async function googleKeys(fetchImpl = fetch) {
  if (certs && Date.now() - certs.at < 3600_000) return certs.keys;
  const r = await fetchImpl(CERTS_URL);
  if (!r.ok) throw new Error(`certs ${r.status}`);
  certs = { at: Date.now(), keys: (await r.json()).keys || [] };
  return certs.keys;
}

// Google の ID トークンを確かめ、中身（payload）を返す。合わなければ null
export async function verifyGoogleToken(token, { fetchImpl = fetch, now = Date.now() } = {}) {
  const parts = String(token || "").split(".");
  if (parts.length !== 3) return null;
  let head, body;
  try {
    head = b64urlJson(parts[0]);
    body = b64urlJson(parts[1]);
  } catch {
    return null;
  }
  if (head.alg !== "RS256") return null;
  const jwk = (await googleKeys(fetchImpl)).find((k) => k.kid === head.kid);
  if (!jwk) return null;
  const key = await crypto.subtle.importKey("jwk", jwk, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["verify"]);
  const ok = await crypto.subtle.verify("RSASSA-PKCS1-v1_5", key, b64urlBytes(parts[2]), new TextEncoder().encode(`${parts[0]}.${parts[1]}`));
  if (!ok || !ISSUERS.has(body.iss) || !(body.exp * 1000 > now)) return null;
  if (body.email_verified !== true && body.email_verified !== "true") return null;
  if (String(body.email || "").toLowerCase() !== String(config.contact_email || "").toLowerCase()) return null;
  return body;
}

const cleanTitle = (t) => String(t || "").replace(/<[^>]*>/g, "").replace(/\s+/g, " ").trim().slice(0, 200);

function cleanUrl(u) {
  try {
    const x = new URL(String(u || ""));
    if (x.protocol !== "https:" || x.href.length > 1000) return null;
    return x.href;
  } catch {
    return null;
  }
}

async function sha(text) {
  const d = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(d)].slice(0, 8).map((b) => b.toString(16).padStart(2, "0")).join("");
}

// POST /inbox/alerts（Authorization: Bearer <Google の ID トークン>）{ items: [{ title, url, at }] }
export async function receiveAlerts(req, env, opts = {}) {
  const tok = (req.headers.get("authorization") || "").replace(/^Bearer\s+/i, "");
  const who = await verifyGoogleToken(tok, opts).catch(() => null);
  if (!who) return json({ error: "unauthorized" }, 401);
  const known = await env.DB.prepare("SELECT value FROM settings WHERE key = 'alerts_aud'").first("value");
  if (known && known !== who.aud) return json({ error: "unauthorized" }, 401);
  const now = new Date().toISOString();
  if (!known) {
    await env.DB.prepare("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES ('alerts_aud', ?, ?)").bind(who.aud, now).run();
  }
  const body = await req.json().catch(() => ({}));
  const items = Array.isArray(body.items) ? body.items.slice(0, MAX_ITEMS) : [];
  const waiting = await env.DB.prepare("SELECT COUNT(*) n FROM alert_leads WHERE taken = 0").first("n");
  if (waiting >= MAX_WAITING) return json({ ok: false, error: "full" }, 429);
  let added = 0;
  for (const it of items) {
    const url = cleanUrl(it && it.url), title = cleanTitle(it && it.title);
    if (!url || title.length < 8) continue;
    const r = await env.DB.prepare("INSERT OR IGNORE INTO alert_leads (id, title, url, received_at, taken) VALUES (?, ?, ?, ?, 0)")
      .bind(await sha(url), title, url, now).run();
    added += r.meta.changes || 0;
  }
  return json({ ok: true, added });
}

// GET /api/alert-leads（巡回から）：まだ受け取りの済んでいない手がかりを渡す。古いものは消す
export async function takeAlertLeads(env) {
  const old = new Date(Date.now() - KEEP_DAYS * 86400_000).toISOString();
  await env.DB.prepare("DELETE FROM alert_leads WHERE received_at < ?").bind(old).run();
  const { results } = await env.DB.prepare("SELECT id, title, url, received_at FROM alert_leads WHERE taken = 0 ORDER BY received_at LIMIT 300").all();
  return json({ items: results.map(({ id, title, url, received_at }) => ({ id, title, url, at: received_at })) });
}

// POST /api/alert-leads/ack（巡回から）{ ids }：手がかりとして保存し終えたものに印を付ける（途中で止まったら、次の回にもう一度渡す）
export async function ackAlertLeads(req, env) {
  const body = await req.json().catch(() => ({}));
  const ids = Array.isArray(body.ids) ? body.ids.slice(0, 300).map(String) : [];
  for (const id of ids) await env.DB.prepare("UPDATE alert_leads SET taken = 1 WHERE id = ?").bind(id).run();
  return json({ ok: true, acked: ids.length });
}
