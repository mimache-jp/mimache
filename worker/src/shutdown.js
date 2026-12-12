// サービス終了（A12）。終了日などは settings に置き、scripts/shutdown.py が /api/shutdown で書き込む。
// 文面は pipeline/templates.py で作ったものだけを受け取る（前日のお知らせも、予告のときに受け取っておく）
import { json, jstDate, nowIso } from "./util.js";
import { broadcastText } from "./deliver.js";

const KEY = "shutdown";

export async function shutdownState(env) {
  const row = await env.DB.prepare("SELECT value FROM settings WHERE key = ?").bind(KEY).first();
  if (!row) return null;
  try { return JSON.parse(row.value); } catch { return null; }
}

// 配信を止めるか：終了日を過ぎたら全員、無料の人は予告から30日後（free_stop）から
export function deliveryGate(state, today = jstDate()) {
  if (!state) return { all: true, free: true };
  if (state.end_date && today >= state.end_date) return { all: false, free: false };
  return { all: true, free: !(state.free_stop && today >= state.free_stop) };
}

const DATE = /^\d{4}-\d{2}-\d{2}$/;

export async function setShutdown(req, env) {
  const b = await req.json();
  if (b.clear) {
    await env.DB.prepare("DELETE FROM settings WHERE key = ?").bind(KEY).run();
    return json({ cleared: true });
  }
  if (!DATE.test(b.end_date || "") || (b.free_stop && !DATE.test(b.free_stop))) return json({ error: "end_date (YYYY-MM-DD) required" }, 400);
  const state = { end_date: b.end_date, free_stop: b.free_stop || null, mode: b.mode === "refund" ? "refund" : "wind_down", eve_text: b.eve_text || null, announced_at: nowIso() };
  await env.DB.prepare("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)").bind(KEY, JSON.stringify(state), nowIso()).run();
  return json({ ok: true, end_date: state.end_date, free_stop: state.free_stop });
}

// トップページ・申込ページが読む（鍵なし。終了日だけを返す）
export async function publicNotice(env) {
  const s = await shutdownState(env);
  return json({ shutdown: s ? { end_date: s.end_date, free_stop: s.free_stop } : null }, 200, { "cache-control": "public, max-age=300" });
}

// 毎朝：終了日の前日なら、受け取っておいた文面を全員に1回だけ送る
export async function shutdownEve(env, now = new Date()) {
  const s = await shutdownState(env);
  if (!s || !s.eve_text || !s.end_date) return null;
  const tomorrow = jstDate(new Date(now.getTime() + 864e5));
  if (tomorrow !== s.end_date) return null;
  return broadcastText(env, { text: s.eve_text, audience: "all", kind: "notice", onceKey: `shutdown_eve:${s.end_date}` });
}
