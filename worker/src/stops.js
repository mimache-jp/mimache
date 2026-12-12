// 「止まっています」（next-batch.md 追加 D の5）
// - pipeline が巡回の終わりに、いま止まっているもの（AI の費用の上限・API の残高不足や上限超過・一時的なエラーの継続）を /api/stops に渡す
// - Worker は巡回そのものが止まっていないか（最後の成功から60分）を10分ごとに見る
// - 運営者には、止まったらすぐ1回、その後は30分ごとに「何が・いつから・どう直すか」を送る。夜間（0〜7時）は繰り返さず、7時に1回
// - 直ったら「復旧しました」を1回だけ送る。記録はダッシュボードに出す
// 運営者への通知なので、試運転中（DRY_RUN）も送る
import { json, nowIso } from "./util.js";
import { operatorPush } from "./line.js";
import costs from "../../config/costs.json" with { type: "json" };

export const STOP_CONFIG = { repeat_minutes: 30, quiet_start: 0, quiet_end: 7, stale_minutes: 60, ...(costs.stop_alert || {}) };
const PIPELINE_KEYS = new Set(["budget", "api_credit", "transient"]);
// 本番での試験（運営者だけに届く）。巡回の報告では消えず、試験の「解除」でだけ直る。夜間の設定に関わらず30分ごとに送る
export const DRILL_KEY = "drill";

async function drillLog(env, kind, ok, now) {
  const prev = await env.DB.prepare("SELECT value FROM settings WHERE key = 'stop_drill_log'").first("value");
  const list = [...(prev ? JSON.parse(prev) : []), { at: now.toISOString(), kind, ok }].slice(-20);
  await env.DB.prepare("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES ('stop_drill_log', ?, ?)").bind(JSON.stringify(list), nowIso()).run();
}

const jstHour = (d) => new Date(d.getTime() + 9 * 3600e3).getUTCHours();
export const isQuiet = (d, c = STOP_CONFIG) =>
  c.quiet_start <= c.quiet_end ? jstHour(d) >= c.quiet_start && jstHour(d) < c.quiet_end : jstHour(d) >= c.quiet_start || jstHour(d) < c.quiet_end;

const since = (iso, now) => {
  const m = Math.max(0, Math.round((now.getTime() - Date.parse(iso)) / 60000));
  return m >= 60 ? `${Math.floor(m / 60)}時間${m % 60 ? `${m % 60}分` : ""}` : `${m}分`;
};
const jst = (iso) => new Date(Date.parse(iso) + 9 * 3600e3).toISOString().slice(5, 16).replace("-", "/").replace("T", " ");

export const stopText = (s, now) =>
  `【みまチェ】止まっています：${s.label}\n` +
  `いつから：${jst(s.since)}（${since(s.since, now)}前から）\n` +
  (s.detail ? `内容：${s.detail}\n` : "") +
  `直し方：${s.fix || "ダッシュボードと GitHub の Actions の実行結果を確認してください"}\n` +
  "※止まっているあいだも、AI を使わない部分（公式ページの確認・速報の事実部分）は続けています。";

export const resolvedText = (s, now) => `【みまチェ】復旧しました：${s.label}（${since(s.since, now)}止まっていました）`;

async function setStop(env, { key, since: at, label, fix = "", detail = "" }) {
  await env.DB.prepare(
    "INSERT INTO stops (key, since, label, fix, detail) VALUES (?, ?, ?, ?, ?) " +
    "ON CONFLICT(key) DO UPDATE SET label = excluded.label, fix = excluded.fix, detail = excluded.detail"
  ).bind(key, at, String(label).slice(0, 200), String(fix).slice(0, 300), String(detail).slice(0, 200)).run();
}

async function resolve(env, row, now) {
  await env.DB.batch([
    env.DB.prepare("DELETE FROM stops WHERE key = ?").bind(row.key),
    env.DB.prepare("INSERT INTO stop_history (key, label, since, resolved_at, notices) VALUES (?, ?, ?, ?, ?)")
      .bind(row.key, row.label, row.since, now.toISOString(), row.notices || 0),
  ]);
  if (row.notices) {                                                     // 知らせたものだけ「復旧しました」を送る
    const ok = await operatorPush(env, resolvedText(row, now));
    if (row.key === DRILL_KEY) await drillLog(env, "resolved", ok, now);
  }
}

// pipeline から：いま止まっているものの一覧（空なら全部直った）
export async function postStops(req, env, now = new Date()) {
  const b = await req.json().catch(() => ({}));
  const items = (Array.isArray(b.active) ? b.active : []).filter((s) => s && PIPELINE_KEYS.has(s.key) && !Number.isNaN(Date.parse(s.since)));
  for (const s of items) await setStop(env, s);
  if (b.drill === "start") {
    await setStop(env, { key: DRILL_KEY, since: now.toISOString(), label: "【試験】止まっていますの通知の試験です",
      fix: "試験のため対応は不要です（運営者だけに届いています）", detail: "本番での通知の試験（利用者には届きません）" });
  }
  if (b.drill === "clear") {
    const d = await env.DB.prepare("SELECT * FROM stops WHERE key = ?").bind(DRILL_KEY).first();
    if (d) await resolve(env, d, now);
  }
  const keys = new Set(items.map((s) => s.key));
  const rows = (await env.DB.prepare("SELECT * FROM stops").all()).results;
  for (const r of rows) if (PIPELINE_KEYS.has(r.key) && !keys.has(r.key)) await resolve(env, r, now);
  await notifyStops(env, now);
  return json({ ok: true, active: items.length });
}

// 巡回そのものが止まっていないか（最後に成功してから stale_minutes 分）
export async function checkPipelineStale(env, now = new Date()) {
  if (!env.GH_DISPATCH_TOKEN) return null;                 // 準備前（トークン未設定）は見ない
  const get = async (k) => env.DB.prepare("SELECT value FROM settings WHERE key = ?").bind(k).first("value");
  let last = await get("pipeline_last_run");
  if (!last) {
    last = await get("pipeline_watch_since");
    if (!last) {
      await env.DB.prepare("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES ('pipeline_watch_since', ?, ?)").bind(now.toISOString(), nowIso()).run();
      return null;
    }
  }
  const minutes = (now.getTime() - Date.parse(last)) / 60000;
  const row = await env.DB.prepare("SELECT * FROM stops WHERE key = 'pipeline'").first();
  if (minutes < STOP_CONFIG.stale_minutes) {
    if (row) await resolve(env, row, now);
    return null;
  }
  const err = await get("pipeline_dispatch_error");
  if (!row) {
    await setStop(env, {
      key: "pipeline", since: last, label: `巡回（GitHub Actions の pipeline）が${STOP_CONFIG.stale_minutes}分以上動いていません`,
      fix: "GitHub の Actions → pipeline の実行結果を確認する" + (err ? `（起動のエラー：${err}。GH_DISPATCH_TOKEN の期限切れの可能性）` : ""),
      detail: `最後に成功：${jst(last)}`,
    });
  }
  return { stale: true, minutes: Math.round(minutes) };
}

// 止まっているものを運営者に知らせる：はじめはすぐ。その後は30分ごと。夜間は繰り返さず、明けたら1回
export async function notifyStops(env, now = new Date()) {
  const rows = (await env.DB.prepare("SELECT * FROM stops ORDER BY since").all()).results;
  const sent = [];
  for (const r of rows) {
    const quiet = r.key === DRILL_KEY ? false : isQuiet(now);
    const due = !r.notified_at
      ? true
      : !quiet && now.getTime() - Date.parse(r.notified_at) >= STOP_CONFIG.repeat_minutes * 60000 - 30000;
    if (!due) continue;
    const ok = await operatorPush(env, stopText(r, now));
    if (r.key === DRILL_KEY) await drillLog(env, r.notices ? "repeat" : "first", ok, now);
    await env.DB.prepare("UPDATE stops SET notified_at = ?, notices = notices + 1 WHERE key = ?").bind(now.toISOString(), r.key).run();
    sent.push(r.key);
  }
  return sent;
}

export async function stopsForDashboard(env) {
  const active = (await env.DB.prepare("SELECT * FROM stops ORDER BY since").all()).results;
  const history = (await env.DB.prepare("SELECT * FROM stop_history ORDER BY resolved_at DESC LIMIT 20").all()).results;
  return { active, history };
}

// 試験の様子（運営者の確認用。個人の情報は含まない）
export async function getStops(env) {
  const log = await env.DB.prepare("SELECT value FROM settings WHERE key = 'stop_drill_log'").first("value");
  const active = (await env.DB.prepare("SELECT key, since, notified_at, notices FROM stops ORDER BY since").all()).results;
  return json({ active, drill_log: log ? JSON.parse(log) : [] });
}
