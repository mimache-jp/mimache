// 公開（DRY_RUN を "0" にした時刻）まわりの決まり
// - 公開の時刻は settings の launched_at に残す（Actions の go-live が入れる。入っていなければ、最初に配信できる状態になったときに入れる）
// - 公開より前に確かめた事案（incidents.first_seen_at が公開前・空）は、公開後に push しない。
//   その事案は、新しく友だちになった人への通常の案内（「あなたの状況」「受付中」）だけで知らせる。
//   ただし公開後に出た新しい公式発表（続報）は送る（1件ずつで、まとめて流れることはない）
// - 公開より前に「あとで送る」に回った分（outbox の queued）は送らない
// - 今月の通数は、みまチェの記録と LINE の数のうち多いほうで数える（公開の初日から上限が効くように）
import { lineGet, liveDelivery } from "./line.js";
import { nowIso } from "./util.js";

// 公開前に確かめた事案でも、公開後に送ってよい種類（公開後に出た新しい公式発表）。訂正・リマインド・速報は送らない
export const AFTER_LAUNCH_OK = new Set(["followup_compensation", "followup_application", "followup_eligibility", "followup_scam", "followup_lawsuit"]);

export async function launchedAt(env) {
  const r = await env.DB.prepare("SELECT value FROM settings WHERE key = 'launched_at'").first();
  return (r && r.value) || null;
}

// 配信できる状態（DRY_RUN が "0"）なのに公開の時刻がなければ、いまを公開の時刻にする
export async function ensureLaunched(env, now = new Date()) {
  if (!liveDelivery(env)) return null;
  const at = await launchedAt(env);
  if (at) return at;
  const iso = now.toISOString();
  await env.DB.prepare("INSERT OR IGNORE INTO settings (key, value, updated_at) VALUES ('launched_at', ?, ?)").bind(iso, nowIso()).run();
  return (await launchedAt(env)) || iso;
}

// その事案は公開前に確かめたものか（行がない＝新しい事案は false。first_seen_at が空の行は、この決まりより前からある＝公開前）
export async function beforeLaunch(env, incidentId, launched) {
  if (!launched || !incidentId) return false;
  const r = await env.DB.prepare("SELECT first_seen_at FROM incidents WHERE id = ?").bind(incidentId).first();
  if (!r) return false;
  return !r.first_seen_at || r.first_seen_at < launched;
}

// 今月使った通数：みまチェの記録（deliveries）と、LINE が数えた数（運営者あての連絡なども入る）の多いほう
export async function lineConsumption(env) {
  if (!liveDelivery(env)) return 0;
  try {
    const r = await lineGet(env, "/message/quota/consumption");
    return r && Number.isFinite(r.totalUsage) ? r.totalUsage : 0;
  } catch {
    return 0;
  }
}

// DRY_RUN を "0" にした瞬間に何が送られるか（Actions の preflight・go-live から。POST /api/launch-audit）。件数だけで、利用者の ID は返さない
export async function launchAudit(env, now = new Date()) {
  const one = async (sql, ...b) => ((await env.DB.prepare(sql).bind(...b).first()) || {}).n || 0;
  const today = now.toISOString().slice(0, 10);
  const week = new Date(now.getTime() + 8 * 864e5).toISOString().slice(0, 10);
  let quota = null, used = null;
  try {
    const q = await lineGet(env, "/message/quota");
    const c = await lineGet(env, "/message/quota/consumption");
    quota = q ? (q.type === "none" ? "none" : q.value) : null;
    used = c ? c.totalUsage : null;
  } catch { /* LINE に聞けないときは空 */ }
  return {
    launched_at: await launchedAt(env),
    friends: await one("SELECT COUNT(*) n FROM users WHERE blocked = 0"),
    registered: await one("SELECT COUNT(*) n FROM users WHERE blocked = 0 AND registered_at IS NOT NULL"),
    // 公開の直後（10分以内）に1回だけ送るもの：みまもりプランの開始のお知らせ（「知らせてもらう」を押した人だけ）
    waitlist_to_send: await one("SELECT COUNT(*) n FROM waitlist w JOIN users u ON u.user_id = w.user_id WHERE w.notified_at IS NULL AND u.blocked = 0 AND u.plan != 'paid'"),
    // 送らないもの：公開前に「あとで送る」に回った分（公開後に skipped にする）
    outbox_queued: await one("SELECT COUNT(*) n FROM outbox WHERE status = 'queued'"),
    // 送らないもの：公開前に確かめた事案（リマインド・速報・訂正を含め、公開後に push しない。続報だけは送る）
    incidents_before_launch: await one("SELECT COUNT(*) n FROM incidents WHERE first_seen_at IS NULL OR first_seen_at < COALESCE((SELECT value FROM settings WHERE key = 'launched_at'), '9999')"),
    deadlines_within_7_days: await one("SELECT COUNT(*) n FROM incidents WHERE ended = 0 AND deadline >= ? AND deadline <= ?", today, week),
    // 毎月1日の有料の人への月報（本番の契約の人だけ）
    paid_live: await one("SELECT COUNT(*) n FROM users WHERE plan = 'paid' AND blocked = 0 AND stripe_customer_mode = 'live'"),
    paid_other: await one("SELECT COUNT(*) n FROM users WHERE plan = 'paid' AND blocked = 0 AND COALESCE(stripe_customer_mode, '') != 'live'"),
    line_quota: quota, line_used_this_month: used,
  };
}
