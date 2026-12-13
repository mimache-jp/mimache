// 集計（A3・A10）。events は「その日の分」だけを読む。ダッシュボードは集計表だけを読む
import { jstDate, nowIso } from "./util.js";
import { deferredOf, mrrOf } from "./money.js";
import { lineGet } from "./line.js";
import { responseRates } from "./survey.js";
import { config } from "./config.js";
import costs from "../../config/costs.json" with { type: "json" };
import linePlans from "../../config/line_plans.json" with { type: "json" };

// JST の日付 D の範囲（UTC の ISO 文字列）
export function dayRange(day) {
  const start = new Date(Date.parse(`${day}T00:00:00+09:00`));
  return [start.toISOString(), new Date(start.getTime() + 864e5).toISOString()];
}
export function monthRange(month) {
  const start = new Date(Date.parse(`${month}-01T00:00:00+09:00`));
  const [y, m] = month.split("-").map(Number);
  const end = new Date(Date.parse(`${m === 12 ? y + 1 : y}-${String(m === 12 ? 1 : m + 1).padStart(2, "0")}-01T00:00:00+09:00`));
  return [start.toISOString(), end.toISOString()];
}
export const prevMonth = (month) => {
  const [y, m] = month.split("-").map(Number);
  return m === 1 ? `${y - 1}-12` : `${y}-${String(m - 1).padStart(2, "0")}`;
};
const groupCount = async (env, sql, ...b) =>
  Object.fromEntries((await env.DB.prepare(sql).bind(...b).all()).results.map((r) => [r.k ?? "（未回答）", r.n]));

// 毎晩：前日の数字を1行にする
export async function kpiDaily(env, day) {
  const [from, to] = dayRange(day);
  const ev = await groupCount(env, "SELECT type k, COUNT(*) n FROM events WHERE at >= ? AND at < ? GROUP BY type", from, to);
  const money = (await env.DB.prepare(
    "SELECT type, detail FROM events WHERE at >= ? AND at < ? AND type IN ('payment', 'refund')"
  ).bind(from, to).all()).results;
  // 売上・返金は本番（livemode）の分だけ（本番に切り替えたあとは、テスト環境の支払いを数えない）
  const liveOnly = config.stripe.active === "live";
  const sum = (t) => money.filter((m) => m.type === t).map((m) => JSON.parse(m.detail || "{}"))
    .filter((d) => !liveOnly || d.livemode === true).reduce((a, d) => a + (d.amount || 0), 0);
  const users = (await env.DB.prepare(
    "SELECT plan, cycle, sub_status, period_end, stripe_customer_mode FROM users WHERE blocked = 0 OR plan = 'paid'"
  ).all()).results;
  const friends = await env.DB.prepare("SELECT COUNT(*) n FROM users WHERE blocked = 0").first("n");
  const paid = users.filter((u) => u.plan === "paid" && (u.stripe_customer_mode || "live") === "live");   // 本番の契約だけ
  const now = new Date(Date.parse(to));
  const msgs = await env.DB.prepare("SELECT COALESCE(SUM(messages), 0) n FROM deliveries WHERE day = ?").bind(day).first("n");
  const breakdown = {
    age: await groupCount(env, "SELECT age_band k, COUNT(*) n FROM users WHERE blocked = 0 AND registered_at IS NOT NULL GROUP BY age_band"),
    gender: await groupCount(env, "SELECT gender k, COUNT(*) n FROM users WHERE blocked = 0 AND registered_at IS NOT NULL GROUP BY gender"),
    source: await groupCount(env, "SELECT source k, COUNT(*) n FROM users WHERE blocked = 0 AND registered_at IS NOT NULL GROUP BY source"),
    services: await groupCount(env, "SELECT s.service_id k, COUNT(*) n FROM user_services s JOIN users u ON u.user_id = s.user_id WHERE u.blocked = 0 GROUP BY s.service_id ORDER BY n DESC LIMIT 20"),
  };
  const row = {
    day, friends, friends_new: ev.follow || 0, blocks: ev.block || 0, unblocks: ev.unblock || 0, registers: ev.register || 0,
    paid: paid.length, paid_monthly: paid.filter((u) => u.cycle !== "annual").length, paid_annual: paid.filter((u) => u.cycle === "annual").length,
    trialing: paid.filter((u) => u.sub_status === "trialing").length,
    trial_starts: ev.trial_start || 0, paid_starts: (ev.trial_start || 0) + (ev.paid_start || 0),
    cancels: ev.cancel || 0,
    mrr: paid.reduce((a, u) => a + mrrOf(u), 0), deferred: paid.reduce((a, u) => a + deferredOf(u, now), 0),
    revenue: sum("payment"), refunds: sum("refund"), messages: msgs,
    survey_answers: ev.survey_answer || 0, survey_skips: ev.survey_skip || 0,
    breakdown: JSON.stringify(breakdown),
  };
  const cols = Object.keys(row);
  await env.DB.prepare(
    `INSERT OR REPLACE INTO kpi_daily (${cols.join(", ")}, created_at) VALUES (${cols.map(() => "?").join(", ")}, ?)`
  ).bind(...cols.map((c) => row[c]), nowIso()).run();
  return row;
}

// 配信の翌日：LINE の配信数と、種類ごとの開封などの統計
export async function lineStats(env, day) {
  const d = day.replaceAll("-", "");
  const out = {};
  for (const t of ["multicast", "push", "reply"]) {
    const r = await lineGet(env, `/message/delivery/${t}?date=${d}`);
    if (r && r.status === "ready") out[t] = r.success || 0;
  }
  await env.DB.prepare("UPDATE kpi_daily SET line_sent = ? WHERE day = ?").bind(JSON.stringify(out), day).run();
  const kinds = (await env.DB.prepare("SELECT DISTINCT kind FROM deliveries WHERE day = ? AND dry_run = 0").bind(day).all()).results;
  for (const { kind } of kinds) {
    const s = await lineGet(env, `/insight/message/event/aggregation?customAggregationUnit=${kind}&from=${d}&to=${d}`);
    if (s) await env.DB.prepare("UPDATE deliveries SET stats = ? WHERE day = ? AND kind = ?").bind(JSON.stringify(s.overview || s), day, kind).run();
  }
  return out;
}

// 週1回：LINE の友だち属性の推計
export async function lineDemographic(env, day) {
  const r = await lineGet(env, "/insight/demographic");
  if (!r) return null;
  await env.DB.prepare("INSERT OR REPLACE INTO line_demographic (week, data, created_at) VALUES (?, ?, ?)").bind(day, JSON.stringify(r), nowIso()).run();
  return r;
}

const rate = (a, b) => (b ? Math.round((a / b) * 10000) / 100 : null);
export const monthCost = (month) => {
  const c = (costs.months || {})[month];
  if (!c) return null;
  const vals = Object.values(c).filter((v) => typeof v === "number");
  return vals.length ? vals.reduce((a, b) => a + b, 0) : null;
};

// 毎月1日：前の月の数字（kpi_daily から）を kpi_monthly に保存する
export async function kpiMonthly(env, month) {
  const days = (await env.DB.prepare("SELECT * FROM kpi_daily WHERE day >= ? AND day < ? ORDER BY day").bind(`${month}-01`, `${month}-32`).all()).results;
  const before = await env.DB.prepare("SELECT * FROM kpi_daily WHERE day < ? ORDER BY day DESC LIMIT 1").bind(`${month}-01`).first();
  const [from, to] = monthRange(month);
  const acquisitions = await groupCount(env,
    "SELECT source k, COUNT(*) n FROM users WHERE created_at >= ? AND created_at < ? GROUP BY source", from, to);
  const row = {
    ...summarizeMonth(month, days, before),
    acquisitions: JSON.stringify(acquisitions), survey_rates: JSON.stringify(await responseRates(env)),
  };
  const cols = Object.keys(row);
  await env.DB.prepare(
    `INSERT OR REPLACE INTO kpi_monthly (${cols.join(", ")}, created_at) VALUES (${cols.map(() => "?").join(", ")}, ?)`
  ).bind(...cols.map((c) => row[c]), nowIso()).run();
  return row;
}

// 毎月1日：登録月ごとに、いま何人残っていて何人が有料か（その月の分だけ足す）
export async function cohortsFor(env, month) {
  const rows = (await env.DB.prepare(
    "SELECT substr(datetime(created_at, '+9 hours'), 1, 7) cohort, COUNT(*) size, SUM(blocked = 0) active, SUM(plan = 'paid' AND COALESCE(stripe_customer_mode, 'live') = 'live') paid FROM users GROUP BY cohort"
  ).all()).results.filter((r) => r.cohort <= month);
  const since = (c) => {
    const [y1, m1] = c.split("-").map(Number), [y2, m2] = month.split("-").map(Number);
    return (y2 - y1) * 12 + (m2 - m1);
  };
  for (const r of rows) {
    await env.DB.prepare("INSERT OR REPLACE INTO cohorts (cohort, month, months_since, size, active, paid) VALUES (?, ?, ?, ?, ?, ?)")
      .bind(r.cohort, month, since(r.cohort), r.size, r.active, r.paid).run();
  }
  return rows.length;
}

// 毎月1日：13か月より古い events を月ごとの件数に置き換えて消す
export async function pruneEvents(env, today = jstDate()) {
  const cut = new Date(Date.parse(`${today}T00:00:00+09:00`));
  cut.setUTCMonth(cut.getUTCMonth() - 13);
  const before = cut.toISOString();
  await env.DB.batch([
    env.DB.prepare(
      "INSERT INTO events_monthly (month, type, n) SELECT substr(datetime(at, '+9 hours'), 1, 7) m, type, COUNT(*) FROM events WHERE at < ? GROUP BY m, type " +
      "ON CONFLICT(month, type) DO UPDATE SET n = n + excluded.n"
    ).bind(before),
    env.DB.prepare("DELETE FROM events WHERE at < ?").bind(before),
  ]);
  return before;
}

export { config };

// 開業の目安：直近3か月の利益 × 4 が20万円を超えたら、運営者に1回だけ知らせる
export const KAIGYO_LINE = 200000;
export function yearlyProfitEstimate(months) {
  const last3 = months.slice(-3);
  if (last3.length < 3) return null;
  return last3.reduce((a, m) => a + (m.revenue || 0) - (m.refunds || 0) - (m.costs || 0), 0) * 4;
}

// ある月の数字を、その月の kpi_daily と前の月の最後の行から計算する（月次の保存とダッシュボードで同じ計算を使う）
export function summarizeMonth(month, days, before) {
  const last = days.at(-1) || before || {};
  const s = (k) => days.reduce((a, d) => a + (d[k] || 0), 0);
  const startFriends = before ? before.friends : (days[0] ? days[0].friends - (days[0].friends_new || 0) : 0);
  const startPaid = before ? before.paid : 0;
  const revenue = s("revenue"), refunds = s("refunds"), cost = monthCost(month);
  return {
    month, friends: last.friends || 0, friends_new: s("friends_new"), friends_net: (last.friends || 0) - startFriends,
    blocks: s("blocks"), block_rate: rate(s("blocks"), startFriends + s("friends_new")),
    paid: last.paid || 0, paid_new: s("paid_starts"), paid_canceled: s("cancels"),
    churn_rate: rate(s("cancels"), startPaid), conv_rate: rate(s("paid_starts"), Math.max(0, startFriends - startPaid)),
    mrr: last.mrr || 0, revenue, refunds, costs: cost, profit: cost === null ? null : revenue - refunds - cost,
    deferred: last.deferred || 0, messages: s("messages"), line_plan: linePlans.current,
  };
}
