// 配信のまとめ送り（A13）。通数＝push の回数 × 届けた人数。返信（reply）は数えない。
// - 有料の人の見舞金（alert・correction）と期限前日リマインド（reminder）だけは、すぐに送る
// - それ以外（無料の人へのすべて、有料の人への漏えいのお知らせなど）は outbox に入れ、毎日19時に1人1回の push にまとめる
//   （1回の push に吹き出し5個まで。5個を超えた分は「受付中」の返信で見られる）
// - 届ける順位：1 有料の人へのすべて／2 無料の人への見舞金の発表／3 無料の人への期限3日前リマインド／4 無料の人への漏えい速報
// - 毎月の枠から、有料の人の分（今月の見込み × 1.5）を先に取り置き、足りなければ低い順位から止める
import { jstDate, jstMonth, nowIso } from "./util.js";
import { lineCall, liveDelivery, text } from "./line.js";
import { recordDelivery } from "./deliver.js";
import { deliveryGate, shutdownState } from "./shutdown.js";
import linePlans from "../../config/line_plans.json" with { type: "json" };

export const IMMEDIATE_PAID = new Set(["alert", "correction", "reminder"]);
export const FREE_PRIORITY = { alert: 2, correction: 2, reminder_free: 3, leak: 4, safe: 4 };
export const MAX_BUBBLES = 5;
export const RESERVE_FACTOR = 1.5;

export const currentPlan = (plans = linePlans) => plans.plans.find((p) => p.id === plans.current) || plans.plans[0];

export async function enqueue(env, userIds, { priority, kind, incident_id, text: body }) {
  const now = nowIso(), day = jstDate();
  for (let i = 0; i < userIds.length; i += 20) {
    const ids = userIds.slice(i, i + 20);
    await env.DB.prepare(
      `INSERT INTO outbox (user_id, created_at, day, priority, kind, incident_id, text) VALUES ${ids.map(() => "(?, ?, ?, ?, ?, ?, ?)").join(", ")}`
    ).bind(...ids.flatMap((u) => [u, now, day, priority, kind, incident_id || null, body])).run();
  }
}

// 今月使った通数（試運転は数えない）と、そのうち有料の人の分
export async function monthUsage(env, month = jstMonth()) {
  const r = await env.DB.prepare(
    "SELECT COALESCE(SUM(messages), 0) total, COALESCE(SUM(paid_users), 0) paid FROM deliveries WHERE day >= ? AND day < ? AND dry_run = 0"
  ).bind(`${month}-01`, `${month}-32`).first();
  return { total: r.total, paid: r.paid };
}

// 有料の人の取り置き（今月の見込み × 1.5 − 今月すでに使った分）
export async function paidReserve(env, month = jstMonth()) {
  const hist = await env.DB.prepare(
    "SELECT COALESCE(SUM(d.paid_users), 0) msgs FROM deliveries d WHERE d.dry_run = 0 AND d.day >= ? AND d.day < ?"
  ).bind(`${shiftMonth(month, -3)}-01`, `${month}-01`).first("msgs");
  const base = await env.DB.prepare("SELECT COALESCE(SUM(paid), 0) n FROM kpi_monthly WHERE month >= ? AND month < ?").bind(shiftMonth(month, -3), month).first("n");
  const rate = base > 0 ? hist / base : linePlans.default_rates["1"];
  const paidNow = await env.DB.prepare("SELECT COUNT(*) n FROM users WHERE plan = 'paid' AND blocked = 0").first("n");
  const expected = Math.ceil(rate * paidNow * RESERVE_FACTOR);
  const used = (await monthUsage(env, month)).paid;
  return { expected, used, left: Math.max(0, expected - used) };
}

export function shiftMonth(month, n) {
  const [y, m] = month.split("-").map(Number);
  const d = new Date(Date.UTC(y, m - 1 + n, 1));
  return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
}

// だれに送るかを決める（計算だけ。テストで確かめる）
// users: [{ user_id, top }]（top はその人の一番高い順位）。返り値は送る人と止める人
export function allocate(users, { quota, overage, used, reserveLeft }) {
  const sorted = [...users].sort((a, b) => a.top - b.top);
  const send = [], skip = [];
  let count = used;
  for (const u of sorted) {
    if (u.top === 1) { send.push(u); count += 1; continue; }          // 1：有料の人は必ず
    const room = quota - count - reserveLeft;                           // 取り置きを除いた残り
    const ok = u.top <= 3 ? (overage ? true : room > 0) : room > 0;     // 2・3：超過できるプランなら届ける／4：枠が余っているときだけ
    if (ok) { send.push(u); count += 1; } else skip.push(u);
  }
  return { send, skip, count: count - used };
}

// 毎日19時（JST）
export async function flushOutbox(env, now = new Date()) {
  const today = jstDate(now);
  const rows = (await env.DB.prepare("SELECT * FROM outbox WHERE status = 'queued' ORDER BY user_id, priority, id").all()).results;
  if (!rows.length) return { users: 0 };
  const skipIds = [];
  const gate = deliveryGate(await shutdownState(env), today);
  const saving = !!linePlans.saving_mode;
  const digestDay = today.endsWith("-01");
  const byUser = new Map();
  for (const r of rows) {
    const isFree = r.priority > 1;
    if (!gate.all || (isFree && !gate.free)) { skipIds.push(r.id); continue; }
    if (isFree && saving) {
      // 節約モード：無料の人には月1回、見舞金の発表（順位2）のまとめだけ
      if (r.priority > 2) { skipIds.push(r.id); continue; }
      if (!digestDay) continue;                                         // 1日まで待つ
    }
    if (!byUser.has(r.user_id)) byUser.set(r.user_id, []);
    byUser.get(r.user_id).push(r);
  }
  const users = [];
  for (const [user_id, list] of byUser) {
    const picked = list.slice(0, MAX_BUBBLES);                          // 順位の高い順に5個まで（残りは「受付中」で見られる）
    skipIds.push(...list.slice(MAX_BUBBLES).map((r) => r.id));
    users.push({ user_id, top: picked[0].priority, rows: picked });
  }
  const plan = currentPlan();
  const usage = await monthUsage(env);
  const reserve = await paidReserve(env);
  const { send, skip } = allocate(users, { quota: plan.quota, overage: plan.overage, used: usage.total, reserveLeft: reserve.left });
  for (const u of skip) skipIds.push(...u.rows.map((r) => r.id));
  const live = liveDelivery(env);
  // 同じ中身の人どうしは multicast でまとめて送る
  const groups = new Map();
  for (const u of send) {
    const key = u.rows.map((r) => r.text).join("\u0000");
    if (!groups.has(key)) groups.set(key, { rows: u.rows, top: u.top, ids: [] });
    groups.get(key).ids.push(u.user_id);
  }
  const perPriority = {};
  for (const g of groups.values()) {
    if (live) {
      for (let i = 0; i < g.ids.length; i += 500) {
        await lineCall(env, "/message/multicast", {
          to: g.ids.slice(i, i + 500), messages: g.rows.map((r) => text(r.text)), customAggregationUnits: [`batch_p${g.top}`],
        });
      }
    }
    perPriority[g.top] = (perPriority[g.top] || 0) + g.ids.length;
  }
  for (const [p, n] of Object.entries(perPriority)) {
    const paidish = Number(p) === 1;
    await recordDelivery(env, { kind: `batch_p${p}`, priority: Number(p), paid_users: paidish ? n : 0, free_users: paidish ? 0 : n, messages: live ? n : 0, dry_run: live ? 0 : 1 });
  }
  await markRows(env, send.flatMap((u) => u.rows.map((r) => r.id)), live ? "sent" : "dry_run");
  await markRows(env, skipIds, "skipped");
  return { users: send.length, skipped_users: skip.length, per_priority: perPriority };
}

async function markRows(env, ids, status) {
  for (let i = 0; i < ids.length; i += 90) {
    const part = ids.slice(i, i + 90);
    await env.DB.prepare(`UPDATE outbox SET status = ?, sent_at = ? WHERE id IN (${part.map(() => "?").join(",")})`).bind(status, nowIso(), ...part).run();
  }
}

// 送った・止めたものは7日で消す（だれに何を送ったかを長く残さない）
export async function pruneOutbox(env, now = new Date()) {
  const cutoff = new Date(now.getTime() - 7 * 864e5).toISOString();
  await env.DB.prepare("DELETE FROM outbox WHERE status != 'queued' AND created_at < ?").bind(cutoff).run();
  // 節約モードで待っている分も、40日を過ぎたら消す
  await env.DB.prepare("DELETE FROM outbox WHERE created_at < ?").bind(new Date(now.getTime() - 40 * 864e5).toISOString()).run();
}

// 今月の通数（順位別）
export async function usageByPriority(env, month = jstMonth()) {
  const rows = (await env.DB.prepare(
    "SELECT kind, priority, SUM(paid_users) paid, SUM(free_users) free FROM deliveries WHERE day >= ? AND day < ? AND dry_run = 0 GROUP BY kind, priority"
  ).bind(`${month}-01`, `${month}-32`).all()).results;
  return splitByPriority(rows);
}

// deliveries の行を順位別の通数に分ける（A13 より前の行は種類から順位を決める）
export function splitByPriority(rows) {
  const out = { 1: 0, 2: 0, 3: 0, 4: 0 };
  for (const r of rows) {
    out[1] += r.paid || 0;
    const p = r.priority && r.priority > 1 ? r.priority : FREE_PRIORITY[r.kind] || 4;
    out[p] += r.free || 0;
  }
  return out;
}
