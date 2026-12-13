// 月報用の数字（pipeline/report.py から）
import { json, nowIso } from "./util.js";

export async function stats(env) {
  const one = async (sql, ...b) => (await env.DB.prepare(sql).bind(...b).first()) || {};
  const monthAgo = new Date(Date.now() - 31 * 864e5).toISOString();
  const f = await one("SELECT COUNT(*) n FROM users WHERE blocked = 0");
  const nf = await one("SELECT COUNT(*) n FROM users WHERE created_at >= ?", monthAgo);
  const bl = await one("SELECT COUNT(*) n FROM users WHERE blocked_at >= ?", monthAgo);
  // 有料会員は本番（live）の契約だけ（テスト環境の契約は数えない）
  const p = await one("SELECT COUNT(*) n, SUM(cycle = 'monthly') m, SUM(cycle = 'annual') a FROM users WHERE plan = 'paid' AND COALESCE(stripe_customer_mode, 'live') = 'live'");
  // 紹介報酬（affiliate_rewards）：この1か月に確定した件数と金額（差し引きを含む）
  const r = await one("SELECT SUM(amount > 0) n, COALESCE(SUM(amount), 0) y FROM affiliate_rewards WHERE status = 'confirmed' AND confirmed_at >= ?", monthAgo);
  return json({ friends: f.n, new_friends: nf.n, blocked_month: bl.n, paid: p.n, monthly: p.m || 0, annual: p.a || 0, rewards_count: r.n || 0, rewards_yen: r.y });
}
