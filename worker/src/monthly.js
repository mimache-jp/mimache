// (3) 有料の人へ、毎月1日の朝に1通：先月公表された漏えいの件数・見張っている会社の数・登録サービスでの動き
// - 何もない月でも送る。1日1通の決まり（outbox.js の pushNow）に入れる：その日すでに送った人には、次のまとめ送りで1通にまとめる
// - 文面は決まったひな形だけ。金額は書かない（「受付中」と「あなたの状況」で、確かめた額だけを見せる）
// - DRY_RUN が "0" でなければ送らない。サービス終了の手続き中（配信停止日以降）は送らない
import { liveDelivery } from "./line.js";
import { pushNow, shiftMonth } from "./outbox.js";
import { deliveryGate, shutdownState } from "./shutdown.js";
import { allServices } from "./public.js";
import { jstDate, nowIso } from "./util.js";

const KIND = "monthly_summary";
const MAX_LINES = 3;

const monthLabel = (m) => `${Number(m.slice(0, 4))}年${Number(m.slice(5, 7))}月`;
// その月の始まりと終わり（JST の日付 YYYY-MM-DD で比べる）
const range = (m) => [`${m}-01`, `${shiftMonth(m, 1)}-01`];
const dayOf = "COALESCE(i.published, substr(i.announced_at, 1, 10), substr(i.noticed_at, 1, 10), substr(i.updated_at, 1, 10))";

export function movementPhrase(r) {
  if (r.ended) return "受付終了の公式発表";
  if (r.comp_status === "あり") return "見舞金・補償の公式発表";
  if (r.comp_status === "検討中") return "見舞金・補償を検討中との公式発表";
  return "個人情報の漏えいに関する公式発表";
}

export function summaryText({ month, leaks, watched, moves }) {
  const lines = [
    `【みまもりプラン 月のまとめ】${monthLabel(month)}`,
    `・${Number(month.slice(5, 7))}月に公表された個人情報の漏えい：${leaks}件`,
    `・みまチェが公式発表を見張っている会社：${watched}社`,
    "・あなたが登録したサービスでの動き：",
  ];
  if (!moves.length) lines.push("　公式発表はありませんでした");
  for (const m of moves.slice(0, MAX_LINES)) lines.push(`　${m.name}：${movementPhrase(m)}`);
  if (moves.length > MAX_LINES) lines.push(`　ほか${moves.length - MAX_LINES}件`);
  lines.push("詳しくはメニューの「受付中」から、公式発表のリンクと一緒に確認できます。");
  return lines.join("\n");
}

// 先月に公表された漏えいの件数（同じ事案の続報・集団訴訟は1件として数える）
export async function leaksIn(env, month) {
  const [a, z] = range(month);
  const rows = (await env.DB.prepare(
    `SELECT i.id FROM incidents i WHERE i.kind != 'followup_lawsuit' AND ${dayOf} >= ? AND ${dayOf} < ?`
  ).bind(a, z).all()).results;
  return new Set(rows.map((r) => r.id.replace(/-law-.*/, ""))).size;
}

// 登録サービスで先月に動いた事案（公式発表・更新があったもの）
async function movesFor(env, uid, month, names) {
  const ids = (await env.DB.prepare("SELECT service_id FROM user_services WHERE user_id = ?").bind(uid).all()).results.map((r) => r.service_id);
  if (!ids.length) return [];
  const [a, z] = range(month);
  const q = `(${ids.map(() => "?").join(",")})`;
  const rows = (await env.DB.prepare(
    `SELECT i.id, i.service_id, i.comp_status, i.ended, (SELECT x.service_id FROM incident_services x WHERE x.incident_id = i.id AND x.service_id IN ${q} LIMIT 1) mine ` +
    `FROM incidents i WHERE (i.service_id IN ${q} OR EXISTS (SELECT 1 FROM incident_services x WHERE x.incident_id = i.id AND x.service_id IN ${q})) ` +
    `AND i.kind != 'followup_lawsuit' AND ((${dayOf} >= ? AND ${dayOf} < ?) OR (substr(i.updated_at, 1, 10) >= ? AND substr(i.updated_at, 1, 10) < ?)) ORDER BY i.updated_at DESC`
  ).bind(...ids, ...ids, ...ids, a, z, a, z).all()).results;
  const seen = new Set();
  const out = [];
  for (const r of rows) {
    const base = r.id.replace(/-law-.*/, "");
    if (seen.has(base)) continue;
    seen.add(base);
    const sid = ids.includes(r.service_id) ? r.service_id : r.mine;
    out.push({ name: names[sid] || sid, comp_status: r.comp_status, ended: r.ended });
  }
  return out;
}

// 毎月1日 8:00（JST）の cron から。同じ月に2回は送らない
export async function paidMonthlySummary(env, now = new Date()) {
  const today = jstDate(now);
  if (!today.endsWith("-01")) return { skipped: "not_first" };
  const month = shiftMonth(today.slice(0, 7), -1);
  const key = `monthly_summary:${month}`;
  if (await env.DB.prepare("SELECT 1 FROM settings WHERE key = ?").bind(key).first()) return { skipped: "done" };
  if (!liveDelivery(env)) return { skipped: "dry_run" };
  if (!deliveryGate(await shutdownState(env), today).all) return { skipped: "ended" };
  const services = await allServices(env);
  const names = Object.fromEntries(services.map((s) => [s.id, s.name]));
  const leaks = await leaksIn(env, month);
  const users = (await env.DB.prepare("SELECT user_id FROM users WHERE plan = 'paid' AND blocked = 0 AND COALESCE(stripe_customer_mode, 'live') = 'live'").all()).results;
  const entries = [];
  for (const u of users) {
    const moves = await movesFor(env, u.user_id, month, names);
    entries.push({ user_id: u.user_id, priority: 1, text: summaryText({ month, leaks, watched: services.length, moves }), qr: null });
  }
  await env.DB.prepare("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)").bind(key, today, nowIso()).run();
  const r = await pushNow(env, entries, { kind: KIND }, now);
  return { month, users: entries.length, ...r };
}
