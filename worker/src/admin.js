// 運営者だけが見るダッシュボード（A11）。
// ログインの仕組みは作らない：運営者が LINE で「ダッシュボード」と送ると、10分だけ有効な署名つきURLを返す。
// 署名がない・期限切れ・違う署名のときは 404。読むのは集計表（kpi_daily・kpi_monthly・cohorts など）だけ
import { hmac, jstDate, jstMonth, timingSafeEqual } from "./util.js";
import { summarizeMonth, prevMonth } from "./kpi.js";
import { D1_LIMITS } from "./usage.js";
import { lineSummary } from "./lineplan.js";
import { config } from "./config.js";
import { publicServices } from "./public.js";
import { cancelReasonCounts } from "./portal.js";
import linePlans from "../../config/line_plans.json" with { type: "json" };
import costs from "../../config/costs.json" with { type: "json" };
import { stopsForDashboard } from "./stops.js";
import { candidatesForDashboard } from "./candidates.js";
import { reviewStats } from "./reviews.js";
import { affiliateDashboard, markPaid, payouts, payoutsCsv } from "./affiliate.js";
import { snsFile, snsList } from "./sns.js";

export const LINK_MINUTES = 10;
const notFound = () => new Response(JSON.stringify({ error: "not found" }), { status: 404, headers: { "content-type": "application/json; charset=utf-8" } });
const signKey = (env) => `admin:${env.DELIVER_TOKEN || ""}`;

export async function signAdmin(env, nowMs = Date.now()) {
  const exp = Math.floor(nowMs / 1000) + LINK_MINUTES * 60;
  const sig = await hmac(signKey(env), String(exp));
  return `exp=${exp}&sig=${sig}`;
}

export async function verifyAdmin(env, url, nowMs = Date.now()) {
  if (!env.DELIVER_TOKEN) return false;
  const exp = Number(url.searchParams.get("exp"));
  const sig = url.searchParams.get("sig") || "";
  if (!exp || exp < nowMs / 1000 || exp > nowMs / 1000 + LINK_MINUTES * 60 + 5) return false;
  return timingSafeEqual(await hmac(signKey(env), String(exp)), sig);
}

// LINE で「ダッシュボード」と送られたとき（運営者だけ）
export async function adminLinkFor(env, uid) {
  if (!env.OPERATOR_USER_ID || uid !== env.OPERATOR_USER_ID) return null;
  return `${config.worker_url}/admin?${await signAdmin(env)}`;
}

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const yen = (n) => (n === null || n === undefined ? "—" : `${Math.round(n).toLocaleString("ja-JP")}円`);
const num = (n) => (n === null || n === undefined ? "—" : Number(n).toLocaleString("ja-JP"));
const pct = (n) => (n === null || n === undefined ? "—" : `${n}%`);
const parse = (s, d = {}) => { try { return s ? JSON.parse(s) : d; } catch { return d; } };

export async function loadDashboard(env, now = new Date()) {
  const month = jstMonth(now);
  const q = async (sql, ...b) => (await env.DB.prepare(sql).bind(...b).all()).results;
  const daily = await q("SELECT * FROM kpi_daily ORDER BY day DESC LIMIT 400");
  daily.reverse();
  const monthly = await q("SELECT * FROM kpi_monthly ORDER BY month");
  const cohorts = await q("SELECT * FROM cohorts ORDER BY cohort, months_since");
  const usage = await env.DB.prepare("SELECT * FROM usage_daily ORDER BY day DESC LIMIT 1").first();
  const todayDeliveries = await env.DB.prepare("SELECT COALESCE(SUM(messages), 0) n FROM deliveries WHERE day = ? AND dry_run = 0").bind(jstDate(now)).first("n");
  const inMonth = (m) => daily.filter((d) => d.day.startsWith(m));
  const lastBefore = (m) => [...daily].reverse().find((d) => d.day < `${m}-01`) || null;
  const cur = summarizeMonth(month, inMonth(month), lastBefore(month));
  const pm = prevMonth(month);
  const prev = monthly.find((m) => m.month === pm) || summarizeMonth(pm, inMonth(pm), lastBefore(pm));
  cur.messages += todayDeliveries;
  const pipelineLast = await env.DB.prepare("SELECT value FROM settings WHERE key = 'pipeline_last_run'").first("value");
  return { month, daily, monthly, cohorts, usage, cur, prev, latest: daily.at(-1) || null, line: await lineSummary(env, cur.mrr), pipelineLast, cancelReasons: await cancelReasonCounts(env, now), tracking: await loadTracking(env, month), plans: await loadPlanFunnel(env, now), affiliate: await affiliateDashboard(env, now) };
}

function arrow(a, b, goodUp = true) {
  if (a === null || a === undefined || b === null || b === undefined || a === b) return `<span class="flat">→ 前月と同じ</span>`;
  const up = a > b;
  const good = up === goodUp;
  return `<span class="${good ? "good" : "bad"}">${up ? "↑" : "↓"} 前月 ${esc(typeof b === "number" ? b.toLocaleString("ja-JP") : b)}</span>`;
}

function tile(label, value, sub = "") {
  return `<div class="tile"><div class="label">${esc(label)}</div><div class="value">${value}</div><div class="sub">${sub}</div></div>`;
}

// 1系列の折れ線（凡例なし・最後の値だけ直接表示・各点にホバーの説明）
export function lineChart(points, { title, format = num, height = 150 }) {
  if (points.length < 2) return `<section><h2>${esc(title)}</h2><p class="empty">データがたまると表示されます</p></section>`;
  const W = 640, H = height, L = 8, R = 110, T = 14, B = 30;
  const ys = points.map((p) => p.y || 0);
  const max = Math.max(...ys, 1), min = Math.min(0, ...ys);
  const x = (i) => L + (i * (W - L - R)) / (points.length - 1);
  const y = (v) => T + (H - T - B) * (1 - (v - min) / (max - min || 1));
  const path = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.y || 0).toFixed(1)}`).join("");
  const hits = points.map((p, i) => `<circle class="hit" cx="${x(i).toFixed(1)}" cy="${y(p.y || 0).toFixed(1)}" r="9"><title>${esc(p.x)}：${esc(format(p.y))}</title></circle>`).join("");
  const last = points.at(-1);
  return `<section><h2>${esc(title)}</h2><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(title)}">` +
    `<line class="grid" x1="${L}" x2="${W - R}" y1="${y(max)}" y2="${y(max)}"/><line class="axis" x1="${L}" x2="${W - R}" y1="${y(min)}" y2="${y(min)}"/>` +
    `<text class="tick" x="${W - R + 6}" y="${y(max) + 4}">${esc(format(max))}</text>` +
    `<path class="line" d="${path}"/><circle class="dot" cx="${x(points.length - 1)}" cy="${y(last.y || 0)}" r="4"/>` +
    `<text class="end" x="${W - R + 6}" y="${y(last.y || 0) + 4}">${esc(format(last.y))}</text>` +
    `<text class="tick" x="${L}" y="${H - 6}">${esc(points[0].x)}</text><text class="tick" text-anchor="end" x="${W - R}" y="${H - 6}">${esc(last.x)}</text>` +
    `${hits}</svg></section>`;
}

// 内訳の横棒（1色・値は文字で併記）
export function barList(title, counts, limit = 20) {
  const rows = Object.entries(counts || {}).sort((a, b) => b[1] - a[1]).slice(0, limit);
  if (!rows.length) return `<section><h2>${esc(title)}</h2><p class="empty">データがたまると表示されます</p></section>`;
  const max = Math.max(...rows.map((r) => r[1]), 1);
  return `<section><h2>${esc(title)}</h2><table class="bars">` + rows.map(([k, v]) =>
    `<tr title="${esc(k)}：${v}人"><th>${esc(k)}</th><td><span class="bar" style="width:${Math.max(2, (v / max) * 100).toFixed(1)}%"></span></td><td class="n">${num(v)}</td></tr>`).join("") +
    "</table></section>";
}

function cohortTable(cohorts) {
  if (!cohorts.length) return `<section><h2>登録月別の継続率（コホート）</h2><p class="empty">毎月1日に1か月分ずつ増えます</p></section>`;
  const byCohort = {};
  for (const c of cohorts) (byCohort[c.cohort] ||= {})[c.months_since] = c;
  const maxM = Math.max(...cohorts.map((c) => c.months_since));
  const head = `<tr><th>登録月</th><th>人数</th>${Array.from({ length: maxM + 1 }, (_, i) => `<th>${i}か月後</th>`).join("")}</tr>`;
  const body = Object.entries(byCohort).map(([k, row]) => {
    const size = Object.values(row)[0].size;
    const cells = Array.from({ length: maxM + 1 }, (_, i) => {
      const c = row[i];
      if (!c) return "<td></td>";
      const r = c.size ? Math.round((c.active / c.size) * 100) : 0;
      return `<td style="--a:${(r / 100).toFixed(2)}"${r >= 50 ? ' class="dark"' : ""} title="${esc(k)}：${i}か月後 ${c.active}/${c.size}人が継続、有料 ${c.paid}人">${r}%</td>`;
    }).join("");
    return `<tr><th>${esc(k)}</th><td>${size}</td>${cells}</tr>`;
  }).join("");
  return `<section><h2>登録月別の継続率（コホート）</h2><div class="scroll"><table class="cohort">${head}${body}</table></div></section>`;
}

// 撤退ラインの表示：開始から4か月目に黒字かどうか
function exitLine(monthly, cur) {
  const start = (monthly[0] && monthly[0].month) || cur.month;
  const [y, m] = start.split("-").map(Number);
  const d = new Date(Date.UTC(y, m - 1 + 3, 1));
  const fourth = `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
  const [cy, cm] = cur.month.split("-").map(Number);
  const elapsed = (cy - y) * 12 + (cm - m) + 1;
  const state = cur.profit === null ? "費用が未入力（config/costs.json）" : cur.profit >= 0 ? `黒字（${yen(cur.profit)}）` : `赤字（${yen(cur.profit)}）`;
  return `<section class="exit"><h2>撤退ライン</h2><p>開始 ${esc(start)} → 判定は ${esc(fourth)}（開始4か月目）に黒字かどうか。いまは ${elapsed}か月目・今月は ${esc(state)}。</p></section>`;
}

// 運営者への知らせ（直近30件。LINE に送らなかったものは「記録だけ」）
export function noticesSection(rows) {
  if (!rows || !rows.length) return `<section id="notices"><h2>運営者への知らせ</h2><p class="empty">まだありません</p></section>`;
  const jst = (s) => new Date(Date.parse(s) + 9 * 3600e3).toISOString().slice(5, 16).replace("T", " ");
  return `<section id="notices"><h2>運営者への知らせ（直近30件）</h2><table class="bars">` + rows.map((r) =>
    `<tr><th style="width:24%">${esc(jst(r.at))}${r.line ? "・LINE" : "・記録だけ"}</th><td style="white-space:pre-wrap">${esc(r.text)}</td></tr>`).join("") + `</table></section>`;
}

export function renderDashboard(d, qs) {
  const { cur, prev, monthly, daily, latest } = d;
  const names = { ...Object.fromEntries(publicServices().map((s) => [s.id, s.name])), ...Object.fromEntries(((d.tracking || {}).autos || []).map((s) => [s.id, s.name])) };
  const plan = linePlans.plans.find((p) => p.id === linePlans.current) || { quota: 0, name: "?" };
  const rates = parse((monthly.at(-1) || {}).survey_rates, {});
  const stageRate = (s) => pct(((rates.by_stage || {})[s] || {}).rate ?? null);
  const breakdown = parse(latest && latest.breakdown, {});
  const usage = d.usage || {};
  const usagePct = (k) => `${Math.round(((usage[k] || 0) / D1_LIMITS[k]) * 1000) / 10}%`;
  const tiles = [
    tile("友だち数", num(cur.friends), `今月の純増 ${num(cur.friends_net)} ${arrow(cur.friends_net, prev.friends_net)}`),
    tile("有料会員数", num(cur.paid), arrow(cur.paid, prev.paid)),
    tile("MRR（月額換算の売上）", yen(cur.mrr), arrow(cur.mrr, prev.mrr)),
    tile("有料転換率（今月）", pct(cur.conv_rate), arrow(cur.conv_rate, prev.conv_rate)),
    tile("有料の月次解約率", pct(cur.churn_rate), arrow(cur.churn_rate, prev.churn_rate, false)),
    tile("ブロック率（今月）", pct(cur.block_rate), arrow(cur.block_rate, prev.block_rate, false)),
    tile("アンケート回答率", `${stageRate(1)} / ${stageRate(2)} / ${stageRate(3)}`, "段階1 / 段階2 / 段階3（前月末時点）"),
    tile("今月の配信数", `${num(cur.messages)}通`, `${esc(plan.name)}の枠 ${num(plan.quota)}通・残り ${num(Math.max(0, plan.quota - cur.messages))}通`),
    tile("今月の利益（売上−返金−費用）", yen(cur.profit), cur.costs === null ? "費用が未入力" : `売上 ${yen(cur.revenue)}・費用 ${yen(cur.costs)}`),
    tile("前受金残高", yen(latest ? latest.deferred : 0), "年払いの未経過分など（いま返金するときの最大額）"),
  ].join("");
  const series = (k) => daily.slice(-120).map((r) => ({ x: r.day.slice(5), y: r[k] }));
  return `<!doctype html><html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>ダッシュボード｜みまチェ</title><style>
:root{--bg:#f4f6f5;--card:#fff;--ink:#16302a;--muted:#5b6d68;--line:#1f6f5c;--grid:#e3e9e7;--good:#1f6f5c;--bad:#b3261e}
@media (prefers-color-scheme:dark){:root{--bg:#121816;--card:#1b2321;--ink:#e6eeeb;--muted:#9fb1ab;--line:#5fc3a6;--grid:#2c3734;--good:#5fc3a6;--bad:#f2867d}}
body{margin:0;font-family:system-ui,'Noto Sans JP',sans-serif;background:var(--bg);color:var(--ink)}
main{max-width:760px;margin:0 auto;padding:12px}h1{font-size:18px;margin:6px 0 10px}h2{font-size:14px;margin:0 0 8px}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:8px}
.tile,section{background:var(--card);border-radius:12px;padding:10px 12px}section{margin-top:10px}
.label{font-size:12px;color:var(--muted)}.value{font-size:22px;font-weight:700;margin:2px 0;font-variant-numeric:tabular-nums}.sub{font-size:11px;color:var(--muted)}
.good{color:var(--good)}.bad{color:var(--bad)}.flat{color:var(--muted)}
svg{width:100%;height:auto;display:block}.line{fill:none;stroke:var(--line);stroke-width:2;stroke-linejoin:round}
.dot{fill:var(--line);stroke:var(--card);stroke-width:2}.grid{stroke:var(--grid)}.axis{stroke:var(--muted);stroke-width:1}
.tick,.end{font-size:20px;fill:var(--muted)}.end{fill:var(--ink);font-weight:700}.hit{fill:transparent}.hit:hover{fill:var(--line);fill-opacity:.25}
table{border-collapse:collapse;width:100%;font-size:12px}.bars th{text-align:left;font-weight:400;width:38%;padding:3px 6px 3px 0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:0}
.bars td{padding:3px 0}.bar{display:block;height:12px;border-radius:0 4px 4px 0;background:var(--line)}.n{text-align:right;width:3.5em;font-variant-numeric:tabular-nums}
.scroll{overflow-x:auto}.cohort th,.cohort td{padding:4px 6px;text-align:right;white-space:nowrap;border-bottom:1px solid var(--grid)}
.cohort td[style]{background:rgb(31 111 92 / var(--a))}.cohort td.dark{color:#fff}.empty{font-size:12px;color:var(--muted)}
.two{display:grid;grid-template-columns:1fr 1fr;gap:10px}.two section{margin-top:0}@media (max-width:560px){.two{grid-template-columns:1fr}}
.foot{font-size:11px;color:var(--muted);margin:12px 0}a{color:var(--line)}
</style></head><body><main>
<h1>みまチェ ダッシュボード（${esc(d.month)}）</h1>
<div class="tiles">${tiles}</div>
${exitLine(monthly, cur)}
${noticesSection(d.notices)}
${lineSection(d.line)}
${trackingSection(d.tracking, names)}
${planFunnelSection(d.plans)}
${affiliateSection(d.affiliate, d.affiliatePay, qs)}
${snsSection(d.sns, qs)}
${lineChart(series("friends"), { title: "友だち数の推移" })}
${lineChart(series("mrr"), { title: "MRR の推移", format: yen })}
${barList("獲得経路別の人数", breakdown.source)}
<div class="two">${barList("年代", breakdown.age)}${barList("性別", breakdown.gender)}</div>
${cohortTable(d.cohorts)}
${barList("解約理由（直近12か月・解約手続きへ進んだ人が選んだもの）", d.cancelReasons)}
${barList("よく登録されるサービス 上位20", Object.fromEntries(Object.entries(breakdown.services || {}).map(([k, v]) => [names[k] || k, v])), 20)}
<p class="foot">ダウンロード：<a href="/admin/report.html?${qs}">月次レポート（HTML）</a>・<a href="/admin/report.csv?${qs}">月次の数字（CSV）</a>・<a href="/admin/finance.csv?${qs}">売上・返金の記録（CSV）</a>・<a href="/admin/affiliate.csv?${qs}">紹介報酬の支払い一覧（CSV・今月15日払い）</a><br>
巡回の最後の成功：${esc(d.pipelineLast ? new Date(Date.parse(d.pipelineLast) + 9 * 3600e3).toISOString().slice(0, 16).replace("T", " ") + "（JST）" : "まだありません")}（6時間止まると LINE に通知）<br>
D1 の使用量（${esc(usage.day || "—")}）：読み取り ${usagePct("rows_read")}・書き込み ${usagePct("rows_written")}・容量 ${usagePct("size_bytes")}（8割でこのページの「運営者への知らせ」に記録）<br>
このページのURLは発行から${LINK_MINUTES}分で使えなくなります。LINE で「ダッシュボード」と送ると新しいURLが届きます。</p>
</main></body></html>`;
}

// CSV（個人が分からない形。user_id は含めない）
const MONTHLY_COLS = ["month", "friends", "friends_new", "friends_net", "blocks", "block_rate", "paid", "paid_new", "paid_canceled", "churn_rate", "conv_rate", "mrr", "revenue", "refunds", "costs", "profit", "deferred", "messages", "line_plan"];
const FINANCE_COLS = ["day", "revenue", "refunds", "mrr", "deferred", "paid", "paid_monthly", "paid_annual"];
export function toCsv(rows, cols) {
  const cell = (v) => (v === null || v === undefined ? "" : /[",\n]/.test(String(v)) ? `"${String(v).replace(/"/g, '""')}"` : String(v));
  return "﻿" + [cols.join(","), ...rows.map((r) => cols.map((c) => cell(r[c])).join(","))].join("\r\n") + "\r\n";
}

export function reportHtml(d) {
  const rows = d.monthly.map((m) => `<tr>${MONTHLY_COLS.map((c) => `<td>${esc(m[c] ?? "")}</td>`).join("")}</tr>`).join("");
  return `<!doctype html><html lang="ja"><head><meta charset="utf-8"><title>みまチェ 月次レポート</title><style>
body{font-family:system-ui,'Noto Sans JP',sans-serif;margin:24px;color:#16302a}table{border-collapse:collapse;font-size:12px}
th,td{border:1px solid #d9e1df;padding:4px 6px;text-align:right}th{background:#f3f6f5}</style></head><body>
<h1>みまチェ 月次レポート</h1><p>作成：${esc(jstDate())}。個人が分かる情報は含みません。金額は円（税込）、率は%。</p>
<table><tr>${MONTHLY_COLS.map((c) => `<th>${esc(c)}</th>`).join("")}</tr>${rows}</table>
${cohortTable(d.cohorts)}</body></html>`;
}

export async function admin(req, env) {
  const url = new URL(req.url);
  if (!(await verifyAdmin(env, url))) return notFound();
  const qs = `exp=${url.searchParams.get("exp")}&sig=${url.searchParams.get("sig")}`;
  const d = await loadDashboard(env);
  // 紹介報酬の支払い一覧（既定は今月15日払い）。?pay_month=YYYY-MM で別の月
  const pm = /^\d{4}-\d{2}$/.test(url.searchParams.get("pay_month") || "") ? url.searchParams.get("pay_month") : jstMonth();
  d.affiliatePay = { month: pm, list: await payouts(env, pm) };
  d.sns = await snsList(env);
  d.notices = (await env.DB.prepare("SELECT at, text, line FROM operator_notices ORDER BY id DESC LIMIT 30").all()).results;
  if (url.pathname.startsWith("/admin/sns/")) return (await snsFile(env, url.pathname)) || notFound();
  const html = (body) => new Response(body, { headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store", "x-robots-tag": "noindex" } });
  const csv = (body, name) => new Response(body, { headers: { "content-type": "text/csv; charset=utf-8", "content-disposition": `attachment; filename="${name}"`, "cache-control": "no-store" } });
  if (url.pathname === "/admin") return html(renderDashboard(d, qs));
  if (url.pathname === "/admin/report.html") return html(reportHtml(d));
  if (url.pathname === "/admin/report.csv") return csv(toCsv(d.monthly, MONTHLY_COLS), "mimache-monthly.csv");
  if (url.pathname === "/admin/finance.csv") return csv(toCsv(d.daily, FINANCE_COLS), "mimache-finance.csv");
  if (url.pathname === "/admin/affiliate.csv") {
    // 紹介報酬の支払い一覧（紹介コードと金額だけ）。month＝15日に払う月（既定は今月）
    const m = /^\d{4}-\d{2}$/.test(url.searchParams.get("month") || "") ? url.searchParams.get("month") : jstMonth();
    return csv(payoutsCsv(m, await payouts(env, m)), `mimache-affiliate-${m}.csv`);
  }
  return notFound();
}

// 毎月1日の朝：運営者に要点5行
export function monthlySummary(m) {
  return [
    `【みまチェ 月次】${m.month}`,
    `友だち数：${num(m.friends)}人（純増 ${num(m.friends_net)}）`,
    `有料会員数：${num(m.paid)}人`,
    `MRR：${yen(m.mrr)}`,
    `有料の解約率：${pct(m.churn_rate)}`,
    `利益：${m.profit === null || m.profit === undefined ? "費用が未入力（config/costs.json）" : yen(m.profit)}`,
    "ダッシュボードは、LINE で「ダッシュボード」と送ると開けます（CSV・HTML のレポートもそこから）。",
  ].join("\n");
}

// LINE の配信（A13）：今月の通数（順位別）と残り、取り置き、今のプラン、来月の勧め、1通あたりの費用、LINE の費用 ÷ MRR
const PRIORITY_NAMES = { 1: "有料の人", 2: "無料・見舞金", 3: "無料・期限前", 4: "無料・漏えい速報" };
export function lineSection(l) {
  if (!l) return "";
  const rec = l.recommendation;
  const plans = linePlans.plans;
  const name = (id) => (plans.find((p) => p.id === id) || {}).name || id;
  const recText = !rec ? "毎月20日に計算します"
    : rec.action === "upgrade" ? `${rec.urgent ? "【緊急】" : ""}${name(rec.to)}へ（${esc(rec.month)}の計算）`
    : rec.action === "downgrade" ? `${name(rec.to)}へ下げる（${esc(rec.month)}の計算）` : `今のまま（${esc(rec.month)}の計算）`;
  const rows = Object.entries(PRIORITY_NAMES).map(([p, n]) => `<tr><th>${p}. ${n}</th><td class="n">${num(l.by[p])}通</td></tr>`).join("");
  return `<section><h2>LINE の配信（${esc(l.plan.name)}${l.saving_mode ? "・節約モード" : ""}）</h2>
<div class="tiles">${[
    tile("今月の通数", `${num(l.used)}通`, `枠 ${num(l.plan.quota)}通・残り ${num(l.left)}通`),
    tile("有料の人の取り置き", `${num(l.reserve.left)}通`, `今月の見込み×1.5 ＝ ${num(l.reserve.expected)}通・使用 ${num(l.reserve.used)}通`),
    tile("1通あたりの費用", l.per_message === null ? "—" : `${l.per_message}円`, `月額 ${yen(l.plan.fee)}`),
    tile("LINE の費用 ÷ MRR", l.cost_to_mrr === null ? "—" : `${l.cost_to_mrr}%`, "40%を超える月が続いたら節約モードを検討"),
    tile("来月の勧め", recText, rec ? `必要通数 ${num(rec.need[1] + rec.need[2] + rec.need[3] + rec.need[4])}通` : ""),
  ].join("")}</div>
<table class="bars" style="margin-top:8px">${rows}</table></section>`;
}

// 自動で公式確認できていない事案（pipeline/official.py の state/pending_official.json）。止まった理由は official.REASONS と同じ言い方
export const UNCONFIRMED_REASONS = {
  no_domain: "公式ドメインが分からない", blocked: "403・429などで取得できない", timeout: "タイムアウト・接続できない",
  robots: "robots.txt で読めない", js: "本文がJavaScriptで表示される", pdf: "PDFの本文を取り出せない",
  not_found: "お知らせ一覧から個別ページが見つからない", press_only: "報道だけで、公式発表がまだない", search_none: "検索結果に公式ページの本文が出ない",
};
export function unconfirmedCases(store, now = new Date()) {
  return Object.values(store || {}).filter((c) => c && c.status === "pending")
    .map((c) => ({ company: String(c.company || ""), reason: UNCONFIRMED_REASONS[c.reason] || String(c.reason || ""),
      days: Math.max(0, Math.floor((now - Date.parse(c.first_seen)) / 864e5)) || 0,
      press_url: /^https:\/\//.test(String((c.press_urls || []).at(-1) || "")) ? (c.press_urls || []).at(-1) : null }))
    .sort((a, b) => b.days - a.days).slice(0, 50);
}

// ---- 事案の追跡（tracking-design.md 7.）。巡回の数字は D1 の pipeline_state（metrics.json・services_auto.json）から ----
const stateJson = async (env, name) => {
  const row = await env.DB.prepare("SELECT body FROM pipeline_state WHERE name = ?").bind(name).first();
  try { return row ? JSON.parse(row.body) : {}; } catch { return {}; }
};

export async function loadTracking(env, month) {
  const metrics = await stateJson(env, "metrics.json");
  const m = (metrics.months || {})[month] || {};
  const autos = Object.entries(await stateJson(env, "services_auto.json"))
    .map(([id, s]) => ({ id, name: s.name, added_at: s.added_at, evidence_url: s.evidence_url }))
    .sort((a, b) => String(b.added_at).localeCompare(String(a.added_at)));
  const comp = (await env.DB.prepare(
    "SELECT i.id, i.service_id, i.deadline, COUNT(s.user_id) registered FROM incidents i LEFT JOIN user_services s ON s.service_id = i.service_id " +
    "WHERE i.comp_status = 'あり' OR (i.comp_status IS NULL AND i.kind NOT IN ('leak','safe','flash')) GROUP BY i.id ORDER BY i.updated_at DESC LIMIT 30"
  ).all()).results;
  const answers = (await env.DB.prepare(
    "SELECT a.incident_id, i.service_id, SUM(a.answer = 'using') using_n, SUM(a.answer = 'used_before') before_n, SUM(a.answer = 'not_using') not_n " +
    "FROM flash_answers a LEFT JOIN incidents i ON i.id = a.incident_id GROUP BY a.incident_id ORDER BY MAX(a.at) DESC LIMIT 30"
  ).all()).results;
  const yenPerUsd = (costs.ai || {}).yen_per_usd || 155;
  const usd = m.ai_usd || 0;
  const confirmed = m.confirmed || 0;
  // 追加 D の5・8、追加 A の4・9：費用の内訳・止まった記録・確認中の件数・見張り候補・カバー率・速さ
  const byPurpose = m.ai_usd_by_purpose || {};
  const groups = { judge: ["classify", "judge"], find: ["find"], read: ["read", "read_diff"], check: ["check"], search: ["search"] };
  const breakdown = Object.fromEntries(Object.entries(groups).map(([k, ps]) => [k, ps.reduce((a, p) => a + (byPurpose[p] || 0), 0)]));
  breakdown.other = Math.max(0, usd - Object.values(breakdown).reduce((a, b) => a + b, 0));
  const pending = await env.DB.prepare("SELECT COUNT(*) n FROM incidents WHERE money_pending = 1 AND ended = 0").first("n");
  const cov = Object.entries(metrics.coverage || {}).sort(([a], [b]) => a.localeCompare(b)).slice(-8).map(([week, v]) => ({ week, ...v }));
  const times = (await env.DB.prepare(
    "SELECT announced_at, published, noticed_at, flashed_at FROM incidents WHERE noticed_at IS NOT NULL AND substr(noticed_at, 1, 7) >= ? ORDER BY noticed_at DESC LIMIT 200"
  ).bind(prevMonth(month)).all()).results;
  const median = (xs) => { const s = xs.filter((x) => x !== null && x >= 0).sort((a, b) => a - b); return s.length ? s[Math.floor(s.length / 2)] : null; };
  const mins = (a, b) => (a && b && !Number.isNaN(Date.parse(a)) && !Number.isNaN(Date.parse(b)) ? (Date.parse(b) - Date.parse(a)) / 60000 : null);
  // 発表日は日付だけのことが多いので、日本時間のその日の0時から数える（長めに出る）
  const dayStart = (d) => (d && /^\d{4}-\d{2}-\d{2}$/.test(d) ? `${d}T00:00:00+09:00` : d);
  const unconfirmed = unconfirmedCases(await stateJson(env, "pending_official.json"));
  return {
    leads: m.leads || 0, confirmed, flashed: m.flashed || 0, auto_added: m.auto_added || 0, autos, comp, answers,
    ai: { tokens: m.ai_tokens || 0, usd, yen: Math.round(usd * yenPerUsd), per_incident_yen: confirmed ? Math.round((usd * yenPerUsd) / confirmed) : null,
      limit_usd: (costs.ai || {}).monthly_usd || null, breakdown, searches: m.searches || 0, search_limit: (costs.ai || {}).monthly_searches || null },
    found: { rule: m.found_rule || 0, haiku: m.found_haiku || 0, search: m.found_search || 0, none: m.found_none || 0 },
    unconfirmed,
    pending, coverage: cov, stops: await stopsForDashboard(env), candidates: await candidatesForDashboard(env),
    reviews: await reviewStats(env),
    speed: { noticed: median(times.map((r) => mins(dayStart(r.announced_at || r.published), r.noticed_at))), sent: median(times.map((r) => mins(r.noticed_at, r.flashed_at))), n: times.length },
  };
}


export function trackingSection(t, names) {
  if (!t) return "";
  const nm = (id) => esc(names[id] || id);
  const rows = (list, f) => list.map(f).join("") || `<tr><td colspan="4" class="empty">まだありません</td></tr>`;
  return `<section><h2>事案の追跡（今月）</h2>
<div class="tiles">${tile("手がかり → 確認済み → 速報", `${num(t.leads)} → ${num(t.confirmed)} → ${num(t.flashed)}`, "見つけた手がかり・公式ページで確認できた事案・速報を出した事案")}
${tile("今月の AI 費用", yen(t.ai.yen), `約 ${t.ai.usd.toFixed(2)} ドル${t.ai.limit_usd ? `（上限 ${t.ai.limit_usd} ドル）` : ""}・検索 ${num(t.ai.searches)}回${t.ai.search_limit ? `／${num(t.ai.search_limit)}` : ""}`)}

${tile("事案1件あたりの AI 費用", t.ai.per_incident_yen === null ? "—" : yen(t.ai.per_incident_yen), "今月の AI 費用 ÷ 確認できた事案")}
${tile("自動で追加した会社", `${num(t.auto_added)}社`, `これまでに ${num(t.autos.length)}社`)}</div>
<h2 style="margin-top:10px">見舞金・補償が発表された事案と登録者数</h2>
<div class="scroll"><table class="cohort"><tr><th>サービス</th><th>期限</th><th>登録者</th></tr>${rows(t.comp, (r) => `<tr><td>${nm(r.service_id)}</td><td>${esc(r.deadline || "—")}</td><td>${num(r.registered)}</td></tr>`)}</table></div>
<h2 style="margin-top:10px">速報への答え（使っている／以前使っていた／使っていない）</h2>
<div class="scroll"><table class="cohort"><tr><th>サービス</th><th>使っている</th><th>以前</th><th>使っていない</th></tr>${rows(t.answers, (r) => `<tr><td>${nm(r.service_id)}</td><td>${num(r.using_n)}</td><td>${num(r.before_n)}</td><td>${num(r.not_n)}</td></tr>`)}</table></div>
<h2 style="margin-top:10px">自動で追加した会社</h2>
<div class="scroll"><table class="cohort"><tr><th>会社</th><th>追加日</th><th>根拠</th></tr>${rows(t.autos.slice(0, 30), (r) => `<tr><td>${esc(r.name)}</td><td>${esc(r.added_at || "")}</td><td><a href="${esc(r.evidence_url || "#")}" rel="nofollow noreferrer">公式発表</a></td></tr>`)}</table></div>
<h2 style="margin-top:10px">自動で公式確認できていない事案</h2>
<p class="note">報道などで見つけたが、公式発表をまだ自動で確かめられていない事案です。利用者には何も送っていません。決まった時刻（1・12・24・48時間後、14日目まで毎日、90日目まで毎週）に自動で確かめ直します。承認は要りません。</p>
<div class="scroll"><table class="cohort"><tr><th>会社</th><th>止まった理由</th><th>経過日数</th><th>報道</th></tr>${rows(t.unconfirmed || [], (r) => `<tr><td>${esc(r.company)}</td><td>${esc(r.reason)}</td><td>${num(r.days)}日</td><td>${r.press_url ? `<a href="${esc(r.press_url)}" rel="nofollow noreferrer">報道</a>` : "—"}</td></tr>`)}</table></div>
<h2 style="margin-top:10px">止まっています</h2>
<div class="scroll"><table class="cohort"><tr><th>内容</th><th>いつから</th><th>直った日時</th><th>通知</th></tr>${rows([...t.stops.active.map((s) => ({ ...s, resolved_at: "（止まっています）" })), ...t.stops.history], (r) => `<tr><td>${esc(r.label)}</td><td>${esc(String(r.since).slice(0, 16))}</td><td>${esc(String(r.resolved_at).slice(0, 16))}</td><td>${num(r.notices)}</td></tr>`)}</table></div>
<div class="tiles">${tile("AI 費用の内訳（ドル）", Object.entries({ 判定: t.ai.breakdown.judge, 探す: t.ai.breakdown.find, 読む: t.ai.breakdown.read, 確かめ: t.ai.breakdown.check, 検索: t.ai.breakdown.search }).map(([k, v]) => `${k} ${v.toFixed(2)}`).join("・"), "判定＝見出しの仕分けと変化の判断（haiku）、読む＝sonnet、確かめ＝お金の2回目（haiku）")}
${tile("公式ページの見つけ方（今月）", `ルール ${num(t.found.rule)}・haiku ${num(t.found.haiku)}・検索 ${num(t.found.search)}・なし ${num(t.found.none)}`, "48時間で見つからなかったものは利用者に出さない")}
${tile("金額・手続きを確認中", `${num(t.pending)}件`, "自動で読み直し中（1時間・2時間・6時間後とページの変化時。1時間で読めなければ運営者の確認待ち）")}
${t.reviews ? tile("運営者の確認待ち", `${num(t.reviews.open)}件`, `押すまでの時間（中央値）${t.reviews.median_min === null ? "—" : `${num(t.reviews.median_min)}分`}・最長 ${t.reviews.max_min === null ? "—" : `${num(t.reviews.max_min)}分`}（直近90日 ${num(t.reviews.decided)}件）・24時間で金額なしの案内 ${num(t.reviews.interim)}件`) : ""}
${tile("見張り候補（一覧にない入力）", `${num(t.candidates.open)}件`, `入力の合計 ${num(t.candidates.inputs)}回`)}
${tile("発表 → 気づくまで（中央値）", t.speed.noticed === null ? "—" : `${Math.round(t.speed.noticed)}分`, `気づく → 送るまで ${t.speed.sent === null ? "—" : `${Math.round(t.speed.sent)}分`}（直近${num(t.speed.n)}件）`)}
${tile("カバー率（週）", t.coverage.length ? pct(t.coverage.at(-1).rate) : "—", t.coverage.length ? `${esc(t.coverage.at(-1).week)}：外部のまとめ ${num(t.coverage.at(-1).leads)}件中 ${num(t.coverage.at(-1).confirmed)}件を確認` : "週1回計算")}</div>
<h2 style="margin-top:10px">見張り候補（多い順）</h2>
<div class="scroll"><table class="cohort"><tr><th>入力された名前</th><th>回数</th><th>状態</th></tr>${rows(t.candidates.rows, (r) => `<tr><td>${esc(r.name)}</td><td>${num(r.count)}</td><td>${esc({ new: "確認待ち", added: "追加済み", not_found: "公式サイトなし" }[r.status] || r.status)}</td></tr>`)}</table></div>
</section>`;
}


// ---- 「あなたの状況」と有料への案内（next-batch.md 追加 B の7）。今月（日本時間）の数字 ----
const UPSELL_NAMES = { status_first: "状況を初めて見た", apply_needed: "申請が必要な見舞金あり", no_comp: "見舞金なし", limit5: "5件に達した", flash_cap: "速報の上限" };
const BUCKETS = ["0", "1-999", "1000-2999", "3000-4999", "5000-9999", "10000+", "off"];

export async function loadPlanFunnel(env, now = new Date()) {
  const since = new Date(Date.parse(`${jstMonth(now)}-01T00:00:00+09:00`)).toISOString();
  const rows = (await env.DB.prepare("SELECT type, user_id, detail FROM events WHERE at >= ? AND type IN ('status_view','upsell_show','upsell_signup')").bind(since).all()).results;
  const viewers = new Set(rows.filter((r) => r.type === "status_view" && r.user_id).map((r) => r.user_id)).size;
  const buckets = Object.fromEntries(BUCKETS.map((b) => [b, 0]));
  const shows = {}, signups = {};
  for (const r of rows) {
    const d = parse(r.detail);
    if (r.type === "status_view" && d.bucket in buckets) buckets[d.bucket] += 1;
    if (r.type === "upsell_show" && d.type) shows[d.type] = (shows[d.type] || 0) + 1;
    if (r.type === "upsell_signup" && d.type) signups[d.type] = (signups[d.type] || 0) + 1;
  }
  const atLimit = await env.DB.prepare(
    "SELECT COUNT(*) n FROM (SELECT u.user_id FROM users u JOIN user_services s ON s.user_id = u.user_id WHERE u.plan != 'paid' AND u.blocked = 0 GROUP BY u.user_id HAVING COUNT(*) >= ?)"
  ).bind(config.free_service_limit || 5).first("n");
  return { viewers, buckets, shows, signups, atLimit };
}

export function planFunnelSection(p) {
  if (!p) return "";
  const types = Object.keys(UPSELL_NAMES);
  return `<section><h2>「あなたの状況」と有料への案内（今月）</h2>
<div class="tiles">${tile("「あなたの状況」を見た人", `${num(p.viewers)}人`, "メニュー「受付中」・登録の完了画面")}
${tile("無料版で5件に達した人", `${num(p.atLimit)}人`, "")}</div>
<h2 style="margin-top:10px">公表額の合計の分布（見た回数）</h2>
<div class="scroll"><table class="cohort"><tr>${BUCKETS.map((b) => `<th>${esc(b === "off" ? "合計を出さない設定" : `${b}円`)}</th>`).join("")}</tr><tr>${BUCKETS.map((b) => `<td>${num(p.buckets[b])}</td>`).join("")}</tr></table></div>
<h2 style="margin-top:10px">案内の種類ごとの表示数と申込数（申込は案内を見てから14日以内）</h2>
<div class="scroll"><table class="cohort"><tr><th>案内</th><th>表示</th><th>申込</th></tr>${types.map((t) => `<tr><td>${esc(UPSELL_NAMES[t])}</td><td>${num(p.shows[t] || 0)}</td><td>${num(p.signups[t] || 0)}</td></tr>`).join("")}</table></div>
</section>`;
}

// ---- 紹介プログラム（affiliate-terms.md）。個人を特定しない数字だけ ----
export function affiliateSection(a, pay, qs = "") {
  if (!a) return "";
  const yen = (v) => `${num(v)}円`;
  let table = "";
  if (pay) {
    const rows = pay.list.filter((r) => r.pay || r.carry || r.paidAt).map((r) => {
      const done = Boolean(r.paidAt);
      const form = r.pay > 0 || done
        ? `<form method="post" action="/admin/affiliate/paid?${esc(qs)}" style="margin:0"><input type="hidden" name="code" value="${esc(r.code)}"><input type="hidden" name="month" value="${esc(pay.month)}"><input type="hidden" name="paid" value="${done ? "0" : "1"}"><label><input type="checkbox" ${done ? "checked" : ""} onchange="this.form.submit()"> 支払い済み</label></form>`
        : "繰り越し";
      return `<tr><td>${esc(r.code)}</td><td>${yen(r.pay)}</td><td>${yen(r.carry)}</td><td>${form}</td></tr>`;
    }).join("");
    table = `<form method="get" action="/admin" class="foot"><input type="hidden" name="exp" value="${esc(qs.match(/exp=([^&]*)/)?.[1] || "")}"><input type="hidden" name="sig" value="${esc(qs.match(/sig=([^&]*)/)?.[1] || "")}">支払い月 <input type="month" name="pay_month" value="${esc(pay.month)}"> <button>表示</button></form>
<table><tr><th>紹介コード</th><th>支払い額</th><th>繰越額</th><th>記録</th></tr>${rows || `<tr><td colspan="4">この月に払う報酬はありません</td></tr>`}</table>`;
  }
  return `<section id="affiliate"><h2>紹介プログラム</h2>
<div class="tiles">${tile("参加者", `${num(a.members)}人`, "")}
${tile("紹介経由の登録", `${num(a.signups)}人`, "")}
${tile("紹介経由の有料", `${num(a.paid)}人`, a.retention === null ? "" : `継続率 ${a.retention}%`)}
${tile("確定した報酬の合計", yen(a.confirmed), "差し引きを含む")}
${tile("未払い", yen(a.unpaid), `支払い済みの記録 ${yen(a.paidOut)}`)}</div>
${table}
<p class="foot">支払いは自動では行いません。毎月15日に手作業で振り込み、振り込んだら上の表の「支払い済み」にチェックします（1,000円未満は繰り越し）。未払いの合計は、この記録から出しています。チェックしなかった月の額は、次の支払い月に繰り越されます。</p>
</section>`;
}

// ダッシュボードの「支払い済み」のチェック（POST）。署名つきの URL からだけ受け付ける
export async function adminPost(req, env) {
  const url = new URL(req.url);
  if (!(await verifyAdmin(env, url))) return notFound();
  if (url.pathname !== "/admin/affiliate/paid") return notFound();
  const f = await req.formData().catch(() => null);
  if (!f) return notFound();
  const month = String(f.get("month") || "");
  const r = await markPaid(env, String(f.get("code") || ""), month, f.get("paid") === "1");
  if (!r.ok) return new Response(JSON.stringify(r), { status: 400, headers: { "content-type": "application/json; charset=utf-8" } });
  const qs = `exp=${url.searchParams.get("exp")}&sig=${url.searchParams.get("sig")}`;
  return new Response(null, { status: 303, headers: { location: `/admin?${qs}&pay_month=${month}#affiliate`, "cache-control": "no-store" } });
}

// ---- SNS 投稿の素材（自動では投稿しない） ----
export function snsSection(list, qs) {
  if (!list) return "";
  const kind = { weekly: "週1回", new: "新しい発表" };
  const rows = list.map((r) => `<tr><td>${esc(r.created_at.slice(0, 16).replace("T", " "))}</td><td>${esc(kind[r.kind] || r.kind)}</td><td>${esc(r.title)}</td>` +
    `<td><a href="/admin/sns/${r.id}.txt?${esc(qs)}">投稿文の案</a>・<a href="/admin/sns/${r.id}.png?${esc(qs)}">画像</a></td></tr>`).join("");
  return `<section id="sns"><h2>SNS 投稿の素材</h2>
<table><tr><th>作成</th><th>きっかけ</th><th>内容</th><th>ダウンロード</th></tr>${rows || `<tr><td colspan="4">まだありません（毎週月曜の朝と、見舞金・補償の新しい発表があったときに作ります）</td></tr>`}</table>
<p class="foot">自動では投稿しません。内容は公式発表の事実と出典だけです。投稿する前に、出典のページを開いて内容を確かめてください。</p>
</section>`;
}
