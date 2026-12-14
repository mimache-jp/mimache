// 定期実行（Cloudflare Cron Triggers）
//  "0 15 * * *"  … 毎日 0:00（JST）：前日の集計、LINE の配信統計、使用量の見張り。月曜は友だち属性、1日は月次
import { jstDate, nowIso } from "./util.js";
import { operatorPush } from "./line.js";
import { cohortsFor, kpiDaily, kpiMonthly, KAIGYO_LINE, lineDemographic, lineStats, prevMonth, pruneEvents, yearlyProfitEstimate } from "./kpi.js";
import { pruneBlocked } from "./retention.js";
import { overLimit } from "./usage.js";
import { monthlySummary } from "./admin.js";
import { shutdownEve } from "./shutdown.js";
import { flushOutbox, pruneOutbox } from "./outbox.js";
import { monthlyPlanCheck } from "./lineplan.js";
import { dispatch, dispatchWorkflow, every10 } from "./pipeline.js";
import { flushHeldCorrections } from "./deliver.js";

import { confirmDue } from "./affiliate.js";
import { paidMonthlySummary } from "./monthly.js";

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
    // 週1回のバックアップ（backup.yml）を起動する（GitHub の schedule は60日コミットがないと止まるため）
    try { await dispatchWorkflow(env, "backup.yml"); done.push("backup_dispatch"); } catch (e) { console.error(e); }
  }
  if (today.endsWith("-01")) {
    const month = prevMonth(today.slice(0, 7));
    await kpiMonthly(env, month); done.push("kpi_monthly");
    if (await checkKaigyo(env)) done.push("kaigyo_notice");
    await cohortsFor(env, month); done.push("cohorts");
    await pruneEvents(env, today); done.push("prune");
    await pruneBlocked(env, today); done.push("prune_blocked");
  }
  try { await confirmDue(env, now); done.push("affiliate_confirm"); } catch (e) { console.error(e); }
  await pruneOutbox(env, now); done.push("prune_outbox");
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
  await operatorPush(env, `【みまチェ】D1 の無料枠の8割を超えました（${day}）：${over.map((k) => names[k]).join("・")}。ダッシュボードで確認してください。`, { quiet: true });
  await setSetting(env, "usage_alert_day", day);
  return over;
}

export async function scheduled(event, env) {
  if (event.cron === "0 15 * * *") return nightly(env, new Date(event.scheduledTime));
  if (event.cron === "0 23 * * *") {
    const now = new Date(event.scheduledTime);
    await shutdownEve(env, now);
    await monthlyPlanCheck(env, now);
    try { await paidMonthlySummary(env, now); } catch (e) { console.error(e); }   // 有料の人へ月1回のまとめ（1日だけ送る）
    if (jstDate(now).endsWith("-01")) await dispatch(env, "report");   // 月報（pipeline/report.py）
    return monthlyReport(env, now);
  }
  if (event.cron === "0 10 * * *") return flushOutbox(env, new Date(event.scheduledTime));
  if (event.cron === "*/10 * * * *" || event.cron === "*/30 * * * *") {
    try { await flushHeldCorrections(env, new Date(event.scheduledTime)); } catch (e) { console.error(e); }   // 夜中に頼まれた訂正を7時以降に1回
    return every10(env, new Date(event.scheduledTime));
  }
}

// 開業届と青色申告の検討を知らせる（1回だけ）
export async function checkKaigyo(env) {
  if (await getSetting(env, "kaigyo_notified")) return false;
  const months = (await env.DB.prepare("SELECT month, revenue, refunds, costs FROM kpi_monthly ORDER BY month DESC LIMIT 3").all()).results.reverse();
  const est = yearlyProfitEstimate(months);
  if (est === null || est <= KAIGYO_LINE) return false;
  await operatorPush(env, `【みまチェ】年間の利益の見込み（直近3か月×4）が ${est.toLocaleString("ja-JP")}円 になり、20万円を超えました。開業届と青色申告の検討をおすすめします（売上・費用・返金の記録は Actions の export-kpi で CSV にできます）。`, { quiet: true });
  await setSetting(env, "kaigyo_notified", est);
  return true;
}

// 毎月1日の朝 8:00（JST）：前月の要点5行を運営者に送る
export async function monthlyReport(env, now = new Date()) {
  const today = jstDate(now);
  if (!today.endsWith("-01")) return null;
  const month = prevMonth(today.slice(0, 7));
  let m = await env.DB.prepare("SELECT * FROM kpi_monthly WHERE month = ?").bind(month).first();
  if (!m) m = await kpiMonthly(env, month);
  const text = monthlySummary(m);
  await operatorPush(env, text, { quiet: true });
  return text;
}
