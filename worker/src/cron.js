// 定期実行（Cloudflare Cron Triggers）
//  "0 15 * * *"  … 毎日 0:00（JST）：前日の集計、LINE の配信統計、使用量の見張り。月曜は友だち属性、1日は月次
import { jstDate, nowIso } from "./util.js";
import { operatorPush } from "./line.js";
import { cohortsFor, kpiDaily, kpiMonthly, lineDemographic, lineStats, prevMonth, pruneEvents } from "./kpi.js";
import { overLimit } from "./usage.js";

export async function getSetting(env, key) {
  return env.DB.prepare("SELECT value FROM settings WHERE key = ?").bind(key).first("value");
}
export async function setSetting(env, key, value) {
  await env.DB.prepare("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)").bind(key, String(value), nowIso()).run();
}

// 0:00 JST に動く。now を渡せばテストできる
export async function nightly(env, now = new Date()) {
  const today = jstDate(now);
  const yesterday = jstDate(new Date(now.getTime() - 12 * 3600e3));
  const done = [];
  await kpiDaily(env, yesterday); done.push("kpi_daily");
  try { await lineStats(env, yesterday); done.push("line_stats"); } catch (e) { console.error(e); }
  if (new Date(Date.parse(`${today}T12:00:00+09:00`)).getUTCDay() === 1) {
    try { await lineDemographic(env, today); done.push("line_demographic"); } catch (e) { console.error(e); }
  }
  if (today.endsWith("-01")) {
    const month = prevMonth(today.slice(0, 7));
    await kpiMonthly(env, month); done.push("kpi_monthly");
    await cohortsFor(env, month); done.push("cohorts");
    await pruneEvents(env, today); done.push("prune");
  }
  await checkUsage(env, yesterday);
  return done;
}

// D1 の無料枠の8割を超えたら、その日のうちに1回だけ運営者に知らせる
export async function checkUsage(env, day) {
  const row = await env.DB.prepare("SELECT * FROM usage_daily WHERE day = ?").bind(day).first();
  const over = overLimit(row);
  if (!over.length) return [];
  if ((await getSetting(env, "usage_alert_day")) === day) return over;
  const names = { rows_read: "読み取り行数", rows_written: "書き込み行数", size_bytes: "容量" };
  await operatorPush(env, `【みまチェ】D1 の無料枠の8割を超えました（${day}）：${over.map((k) => names[k]).join("・")}。ダッシュボードで確認してください。`);
  await setSetting(env, "usage_alert_day", day);
  return over;
}

export async function scheduled(event, env) {
  if (event.cron === "0 15 * * *") return nightly(env, new Date(event.scheduledTime));
}
