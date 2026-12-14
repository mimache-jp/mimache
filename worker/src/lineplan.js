// LINE の料金プランの勧め（A13）。毎月20日に計算して運営者に LINE で知らせる。切り替えは運営者が画面で行う
import { jstDate, jstMonth } from "./util.js";
import { operatorPush } from "./line.js";
import { currentPlan, shiftMonth, splitByPriority, usageByPriority, monthUsage, paidReserve } from "./outbox.js";
import linePlans from "../../config/line_plans.json" with { type: "json" };
import costs from "../../config/costs.json" with { type: "json" };

const STRIPE_KEEP = 0.964;      // 決済手数料 3.6% を引いた残り
const MIN_CHURN = 1 / 24;       // 解約率が0のときは、2年で解約とみなす

// 来月そのプランでかかる費用（超過できないプランで入りきらないときは null）
export function planCost(plan, messages) {
  if (messages <= plan.quota) return plan.fee;
  return plan.overage ? plan.fee + (messages - plan.quota) * plan.overage : null;
}
const cheapestFor = (plans, n) => plans.map((p) => ({ p, c: planCost(p, n) })).filter((x) => x.c !== null).sort((a, b) => a.c - b.c)[0]?.p || plans.at(-1);

export function ltv({ avgMonthly, churnRate }) {
  return Math.round((avgMonthly * STRIPE_KEEP) / Math.max(churnRate, MIN_CHURN));
}

// 勧めるプランを決める（計算だけ。テストで確かめる）
// need：来月の必要通数（順位別）、monthsSinceStart：開始から何か月目か（開始月を1）
export function recommend({ plans, current, need, freeCount, convRate, avgMonthly, churnRate, monthsSinceStart, budget, mrr, cheaperStreak = 0, unprofitableStreak = 0 }) {
  const cur = plans.find((p) => p.id === current) || plans[0];
  const n1 = need[1], n123 = need[1] + need[2] + need[3], nAll = n123 + need[4];
  const value = ltv({ avgMonthly, churnRate });
  const expectedConversions = freeCount * convRate;
  const out = { current: cur.id, need, ltv: value, expected_conversions: Math.round(expectedConversions * 10) / 10, action: "stay", reasons: [], stops: [], cheaperStreak: 0, unprofitableStreak: 0 };
  // 1：有料の人の分が入らない → 緊急
  if (planCost(cur, n1) === null) {
    const to = cheapestFor(plans, n1);
    return { ...out, action: "upgrade", urgent: true, to: to.id, reasons: [`有料の人へのお知らせ（見込み ${n1}通）が${cur.name}の枠 ${cur.quota}通に入りません。すぐに${to.name}へ切り替えてください`] };
  }
  // 2・3 を届けるのに上位プランが要るか
  if (planCost(cur, n123) === null) {
    const to = cheapestFor(plans, n123);
    const diff = planCost(to, n123) - cur.fee;
    const pays = expectedConversions * value >= diff;
    const early = monthsSinceStart <= 4 && planCost(to, n123) <= budget;
    out.diff = diff;
    if (pays || early) {
      out.action = "upgrade"; out.to = to.id;
      out.reasons.push(pays
        ? `無料の人が来月有料になる見込み ${out.expected_conversions}人 × LTV ${value.toLocaleString("ja-JP")}円 ＝ ${Math.round(expectedConversions * value).toLocaleString("ja-JP")}円 が、プランの差額 ${diff.toLocaleString("ja-JP")}円 以上です`
        : `開始から${monthsSinceStart}か月目で転換率のデータが少ないため、LINE の上限予算 ${budget.toLocaleString("ja-JP")}円 までは${to.name}を勧めます`);
    } else {
      out.reasons.push(`上位の${to.name}にしても元が取れる見込みがありません（見込み ${out.expected_conversions}人 × LTV ${value.toLocaleString("ja-JP")}円 < 差額 ${diff.toLocaleString("ja-JP")}円）`);
      out.stops.push(`無料の人への期限3日前のリマインド（順位3）から止まり、足りなければ見舞金の発表（順位2）の一部も止まります（「受付中」の返信では見られます）`);
    }
  } else if (planCost(cur, nAll) === null) {
    out.stops.push("無料の人への漏えい速報（順位4）の一部が止まります（漏えい速報のためだけに上位プランは勧めません）");
  }
  // 下位プランで足りる月が2か月続いたら下位へ
  if (out.action === "stay") {
    const cheaper = plans.filter((p) => p.fee < cur.fee && planCost(p, n123) !== null && planCost(p, n123) < cur.fee).sort((a, b) => a.fee - b.fee)[0];
    out.cheaperStreak = cheaper ? cheaperStreak + 1 : 0;
    if (cheaper && out.cheaperStreak >= 2) {
      out.action = "downgrade"; out.to = cheaper.id;
      out.reasons.push(`${cheaper.name}で足りる月が${out.cheaperStreak}か月続いています（来月の見込み ${n123}通）`);
    }
  }
  // 赤字の歯止め：5か月目以降、LINE の費用が MRR の40%を超え、元も取れていない月が2か月続いたら節約モード
  const lineCost = planCost(plans.find((p) => p.id === (out.action === "upgrade" ? out.to : cur.id)), n123) ?? cur.fee;
  const unprofitable = monthsSinceStart >= 5 && lineCost > 0.4 * mrr && expectedConversions * value < lineCost;
  out.unprofitableStreak = unprofitable ? unprofitableStreak + 1 : 0;
  if (unprofitable && out.unprofitableStreak >= 2) {
    out.saving_mode = true;
    out.reasons.push(`LINE の費用 ${lineCost.toLocaleString("ja-JP")}円 が MRR ${mrr.toLocaleString("ja-JP")}円 の40%を超え、元が取れない月が${out.unprofitableStreak}か月続いています。無料の人へは月1回のまとめだけにする「節約モード」を勧めます（有料の人へのお知らせは削りません）`);
  }
  return out;
}

// 来月の必要通数（過去3か月の1人あたり通数 × 来月の人数の見込み）
export async function forecast(env, month = jstMonth()) {
  const from = shiftMonth(month, -3);
  const rows = (await env.DB.prepare(
    "SELECT kind, priority, SUM(paid_users) paid, SUM(free_users) free FROM deliveries WHERE dry_run = 0 AND day >= ? AND day < ? GROUP BY kind, priority"
  ).bind(`${from}-01`, `${month}-01`).all()).results;
  const msgs = splitByPriority(rows);
  const hist = (await env.DB.prepare("SELECT * FROM kpi_monthly WHERE month >= ? AND month < ? ORDER BY month").bind(from, month).all()).results;
  const paidBase = hist.reduce((a, m) => a + (m.paid || 0), 0);
  const freeBase = hist.reduce((a, m) => a + Math.max(0, (m.friends || 0) - (m.paid || 0)), 0);
  const growth = hist.length ? Math.max(0, Math.round(hist.reduce((a, m) => a + (m.friends_net || 0), 0) / hist.length)) : 0;
  const friends = await env.DB.prepare("SELECT COUNT(*) n FROM users WHERE blocked = 0").first("n");
  const paid = await env.DB.prepare("SELECT COUNT(*) n FROM users WHERE blocked = 0 AND plan = 'paid'").first("n");
  const free = Math.max(0, friends + growth - paid);
  const rate = (p, base) => (base > 0 ? msgs[p] / base : linePlans.default_rates[String(p)]);
  const need = {
    1: Math.ceil(rate(1, paidBase) * paid),
    2: Math.ceil(rate(2, freeBase) * free),
    3: Math.ceil(rate(3, freeBase) * free),
    4: Math.ceil(rate(4, freeBase) * free),
  };
  const avg = (k) => (hist.length ? hist.reduce((a, m) => a + (m[k] || 0), 0) / hist.length / 100 : 0);
  const last = hist.at(-1) || {};
  return {
    need, freeCount: free, paid, convRate: avg("conv_rate"), churnRate: avg("churn_rate"),
    avgMonthly: paid > 0 && last.mrr ? last.mrr / paid : 300, mrr: last.mrr || 0,
  };
}

async function monthsSinceStart(env, month) {
  const first = await env.DB.prepare("SELECT MIN(day) d FROM kpi_daily").first("d");
  const start = (first || `${month}-01`).slice(0, 7);
  const [y1, m1] = start.split("-").map(Number), [y2, m2] = month.split("-").map(Number);
  return (y2 - y1) * 12 + (m2 - m1) + 1;
}

export function planMessage(r, plans = linePlans.plans) {
  const name = (id) => (plans.find((p) => p.id === id) || {}).name || id;
  const head = r.action === "upgrade" ? `${r.urgent ? "【緊急】" : ""}${name(r.to)}への切り替えを勧めます`
    : r.action === "downgrade" ? `${name(r.to)}への変更を勧めます` : "今のプランのままで大丈夫です";
  return [
    `【みまチェ LINE のプラン】${head}`,
    `今のプラン：${name(r.current)}`,
    `来月の必要通数：有料 ${r.need[1]}・見舞金 ${r.need[2]}・期限前 ${r.need[3]}・漏えい速報 ${r.need[4]}（通）`,
    ...r.reasons.map((x) => `理由：${x}`),
    ...(r.saving_mode ? [] : r.stops.map((x) => `切り替えない場合：${x}`)),
    r.action === "stay" && !r.saving_mode ? "" : "切り替えは LINE 公式アカウントの管理画面で行い、config/line_plans.json の current（節約モードは saving_mode）を直してください。",
  ].filter(Boolean).join("\n");
}

// 毎月20日の朝
export async function monthlyPlanCheck(env, now = new Date()) {
  const today = jstDate(now);
  if (!today.endsWith("-20")) return null;
  const month = today.slice(0, 7);
  const f = await forecast(env, month);
  const prev = JSON.parse((await env.DB.prepare("SELECT value FROM settings WHERE key = 'line_recommendation'").first("value")) || "{}");
  const r = recommend({
    plans: linePlans.plans, current: linePlans.current, need: f.need, freeCount: f.freeCount, convRate: f.convRate,
    avgMonthly: f.avgMonthly, churnRate: f.churnRate, monthsSinceStart: await monthsSinceStart(env, month),
    budget: costs.line_budget_yen, mrr: f.mrr, cheaperStreak: prev.cheaperStreak || 0, unprofitableStreak: prev.unprofitableStreak || 0,
  });
  r.month = month;
  await env.DB.prepare("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES ('line_recommendation', ?, ?)").bind(JSON.stringify(r), now.toISOString()).run();
  const text = planMessage(r);
  await operatorPush(env, text, { quiet: !r.urgent });
  return { recommendation: r, text };
}

// ダッシュボード用：今月の通数（順位別）・残り・取り置き・1通あたりの費用・LINE の費用 ÷ MRR
export async function lineSummary(env, mrr) {
  const plan = currentPlan();
  const used = await monthUsage(env);
  const by = await usageByPriority(env);
  const reserve = await paidReserve(env);
  const rec = JSON.parse((await env.DB.prepare("SELECT value FROM settings WHERE key = 'line_recommendation'").first("value")) || "null");
  return {
    plan, used: used.total, left: Math.max(0, plan.quota - used.total), by, reserve,
    per_message: used.total ? Math.round((plan.fee / used.total) * 10) / 10 : null,
    cost_to_mrr: mrr ? Math.round((plan.fee / mrr) * 1000) / 10 : null,
    saving_mode: !!linePlans.saving_mode, recommendation: rec,
  };
}
