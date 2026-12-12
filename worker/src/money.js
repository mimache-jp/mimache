// お金の計算（MRR・前受金・返金額）。scripts/shutdown.py と同じ考え方にそろえる
import { config } from "./config.js";

const DAY = 864e5;

// 年払いの未使用の月数：終了日の翌月1日から、支払い済み期間の終わりまで（途中の月も1か月と数える。最大12）
export function unusedMonths(endDate, periodEnd) {
  const e = new Date(endDate), p = new Date(periodEnd);
  if (!(p > e)) return 0;
  const startY = e.getUTCFullYear(), startM = e.getUTCMonth() + 1; // 翌月
  let months = (p.getUTCFullYear() - startY) * 12 + (p.getUTCMonth() - startM);
  if (p.getUTCDate() > 1 || p.getUTCHours() > 0) months += 1;
  return Math.max(0, Math.min(12, months));
}

// 年払いの返金額：3,000円 × 残り月数 ÷ 12（円未満切り捨て）
export const annualRefund = (endDate, periodEnd, price = config.price.annual) => Math.floor((price * unusedMonths(endDate, periodEnd)) / 12);

// 月払いの返金額：その期間の残り日数分の日割り（円未満切り捨て）
export function monthlyRefund(endDate, periodStart, periodEnd, price = config.price.monthly) {
  const s = Date.parse(periodStart), p = Date.parse(periodEnd), e = Date.parse(endDate);
  if (!(p > e) || !(p > s)) return 0;
  const total = Math.round((p - s) / DAY), left = Math.ceil((p - Math.max(e, s)) / DAY);
  return Math.floor((price * Math.min(left, total)) / total);
}

// 1人あたりの月額換算（無料期間中は0）
export function mrrOf(u) {
  if (u.plan !== "paid" || !["active", "past_due"].includes(u.sub_status || "active")) return 0;
  return u.cycle === "annual" ? Math.round(config.price.annual / 12) : config.price.monthly;
}

// 前受金残高：年払いの未経過分（いま終えたら返す最大額）と、月払いの今月の残り日数分
export function deferredOf(u, now = new Date()) {
  if (u.plan !== "paid" || !u.period_end || !["active", "past_due"].includes(u.sub_status || "active")) return 0;
  if (u.cycle === "annual") return annualRefund(now.toISOString(), u.period_end);
  const start = new Date(Date.parse(u.period_end) - 30 * DAY).toISOString();
  return monthlyRefund(now.toISOString(), start, u.period_end);
}
