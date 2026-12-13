// SNS（X・スレッズ）の自動投稿の記録と予定（投稿そのものは GitHub Actions の pipeline/sns_post.py が行う）
// - 漏えいの速報・見舞金の公表：pipeline が公式発表を照合（verify.py）して配信したときに /api/sns/queue に預ける。
//   公開（launched_at）より前は受け付けない。速報は公開より後に確かめた事案だけ。1日 daily_news_limit 件まで。48時間を過ぎた速報は投稿しない
// - 漏えい対策のコツ：毎日12時台（JST）に1件（data/sns_tips.json を順番に）
// - 週のまとめ：日曜20時台（JST）に1回
// - 同じもの（種類と事案ID・日付・週）は2回投稿しない（sns_posts の UNIQUE）
// - 投稿の失敗・X の上限の8割・スレッズの鍵の延長の失敗は運営者の LINE へ。0〜7時（JST）は送らず、7時以降にまとめて1回（停止の知らせと同じ）
import { json, jstDate, nowIso } from "./util.js";
import { operatorPush } from "./line.js";
import { config } from "./config.js";
import { launchedAt } from "./launch.js";
import { weekKey } from "./sns.js";

const KINDS = new Set(["leak", "money", "tip", "weekly"]);
const NEWS = ["leak", "money"];
const ID_OK = /^[A-Za-z0-9_.:-]{1,120}$/;
const STALE_MS = 48 * 3600e3;
export const snsConf = () => ({ x_monthly_limit: 90, daily_news_limit: 3, ...(config.sns || {}) });
const jstHour = (now) => new Date(now.getTime() + 9 * 3600e3).getUTCHours();
const jstDay = (now) => new Date(now.getTime() + 9 * 3600e3).getUTCDay();   // 0 = 日曜
const quiet = (now) => jstHour(now) < 7;
const getSetting = (env, k) => env.DB.prepare("SELECT value FROM settings WHERE key = ?").bind(k).first("value");
const setSetting = (env, k, v) => env.DB.prepare("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)").bind(k, v, nowIso()).run();

function cleanTexts(t) {
  if (!t || typeof t !== "object") return null;
  const x = typeof t.x === "string" ? t.x.slice(0, 600) : "";
  const threads = typeof t.threads === "string" ? t.threads.slice(0, 600) : "";
  return x || threads ? { x, threads } : null;
}

// POST /api/sns/queue（DELIVER_TOKEN）{ kind: leak|money, incident_id, texts: {x, threads} }
export async function queueSns(req, env, now = new Date()) {
  const b = await req.json().catch(() => null);
  const texts = cleanTexts(b && b.texts);
  if (!b || !NEWS.includes(b.kind) || !ID_OK.test(b.incident_id || "") || !texts) return json({ error: "bad request" }, 400);
  const launched = await launchedAt(env);
  if (!launched || now.toISOString() < launched) return json({ queued: false, reason: "before_launch" });
  const inc = await env.DB.prepare("SELECT first_seen_at FROM incidents WHERE id = ?").bind(b.incident_id).first();
  if (!inc) return json({ queued: false, reason: "unknown_incident" });
  // 速報は、公開より後に確かめた事案だけ（公開前の事案を、公開の瞬間にまとめて流さない）
  if (b.kind === "leak" && (!inc.first_seen_at || inc.first_seen_at < launched)) return json({ queued: false, reason: "before_launch" });
  // すでに投稿したものと文面がちがう（額の訂正など）：投稿し直さず、運営者に知らせる（投稿の削除・訂正は運営者が判断）
  const old = await env.DB.prepare("SELECT status, texts FROM sns_posts WHERE kind = ? AND ref = ?").bind(b.kind, b.incident_id).first();
  if (old && old.status === "posted" && old.texts !== JSON.stringify(texts)) {
    await snsAlert(env, `SNS に投稿した${b.kind === "money" ? "見舞金の公表" : "漏えいの速報"}（${b.incident_id}）と、新しい公式発表の内容がちがいます。投稿の削除や訂正を検討してください（自動では投稿し直しません）。`, now);
    return json({ queued: false, reason: "changed_after_post" });
  }
  const r = await env.DB.prepare("INSERT OR IGNORE INTO sns_posts (created_at, kind, ref, texts, status) VALUES (?, ?, ?, ?, 'queued')")
    .bind(now.toISOString(), b.kind, b.incident_id, JSON.stringify(texts)).run();
  return json({ queued: !!(r.meta && r.meta.changes) });
}

async function monthCount(env, now, platform) {
  const month = jstDate(now).slice(0, 7);
  return env.DB.prepare(`SELECT COUNT(*) n FROM sns_posts WHERE ${platform}_status = 'posted' AND day >= ? AND day < ?`)
    .bind(`${month}-01`, `${month}-32`).first("n");
}

// 夜（0〜7時）に止めておいた運営者への知らせを、7時以降に1回で送る
async function flushAlerts(env, now) {
  if (quiet(now)) return 0;
  const pending = JSON.parse((await getSetting(env, "sns_alerts")) || "[]");
  if (!pending.length) return 0;
  await setSetting(env, "sns_alerts", "[]");
  await operatorPush(env, `【みまチェ】SNS の自動投稿について（${pending.length}件）\n` + pending.map((p) => `・${p}`).join("\n"));
  return pending.length;
}

export async function snsAlert(env, text, now = new Date()) {
  if (!quiet(now)) return operatorPush(env, `【みまチェ】${text}`);
  const pending = JSON.parse((await getSetting(env, "sns_alerts")) || "[]");
  pending.push(String(text).slice(0, 300));
  await setSetting(env, "sns_alerts", JSON.stringify(pending.slice(-20)));
  return false;
}

// GET /api/sns/plan（DELIVER_TOKEN）：いま投稿するもの
export async function snsPlan(env, now = new Date()) {
  await flushAlerts(env, now);
  const conf = snsConf();
  const today = jstDate(now);
  // 古い速報は投稿しない（その日のうちに投稿できなかったものを、何日も後に流さない）
  await env.DB.prepare("UPDATE sns_posts SET status = 'skipped' WHERE status = 'queued' AND kind = 'leak' AND created_at < ?")
    .bind(new Date(now.getTime() - STALE_MS).toISOString()).run();
  const done = await env.DB.prepare("SELECT COUNT(*) n FROM sns_posts WHERE kind IN ('leak', 'money') AND day = ? AND status IN ('posted', 'dry')").bind(today).first("n");
  const room = Math.max(0, conf.daily_news_limit - done);
  const queue = room ? (await env.DB.prepare("SELECT kind, ref, texts FROM sns_posts WHERE status = 'queued' AND kind IN ('leak', 'money') ORDER BY id LIMIT ?")
    .bind(room).all()).results.map((r) => ({ kind: r.kind, ref: r.ref, texts: JSON.parse(r.texts) })) : [];
  const tipDone = await env.DB.prepare("SELECT 1 FROM sns_posts WHERE kind = 'tip' AND ref = ?").bind(today).first();
  const tipIndex = await env.DB.prepare("SELECT COUNT(*) n FROM sns_posts WHERE kind = 'tip' AND status IN ('posted', 'dry')").first("n");
  const week = weekKey(now);
  const weeklyDone = await env.DB.prepare("SELECT 1 FROM sns_posts WHERE kind = 'weekly' AND ref = ?").bind(week).first();
  return json({
    today, hour: jstHour(now), queue,
    tip_due: jstHour(now) === 12 && !tipDone, tip_ref: today, tip_index: tipIndex,
    weekly_due: jstDay(now) === 0 && jstHour(now) === 20 && !weeklyDone, week, weekly: await weeklyCounts(env, now),
    x_month: await monthCount(env, now, "x"), x_limit: conf.x_monthly_limit, launched: !!(await launchedAt(env)),
  });
}

// 週のまとめの件数：この週（月曜〜日曜・JST）に公表された漏えい・見舞金の発表（事案の公表日で数える。集団訴訟の募集は除く）
export async function weeklyCounts(env, now = new Date()) {
  const from = weekKey(now);
  const to = jstDate(now);
  const pub = "COALESCE(published, substr(announced_at, 1, 10), substr(first_seen_at, 1, 10))";
  const leaks = await env.DB.prepare(`SELECT COUNT(*) n FROM incidents WHERE kind != 'followup_lawsuit' AND ${pub} >= ? AND ${pub} <= ?`).bind(from, to).first("n");
  const money = await env.DB.prepare(`SELECT COUNT(*) n FROM incidents WHERE kind != 'followup_lawsuit' AND comp_status = 'あり' AND ${pub} >= ? AND ${pub} <= ?`).bind(from, to).first("n");
  return { leaks, money, from, to };
}

const P_STATUS = new Set(["posted", "dry", "failed", "off", "cap", "none", "lint"]);
const label = { leak: "漏えいの速報", money: "見舞金の公表", tip: "漏えい対策のコツ", weekly: "週のまとめ" };

// POST /api/sns/result（DELIVER_TOKEN）{ kind, ref, texts, x: {status, id, error}, threads: {...}, tip_index }
export async function snsResult(req, env, now = new Date()) {
  const b = await req.json().catch(() => null);
  const texts = cleanTexts(b && b.texts);
  if (!b || !KINDS.has(b.kind) || !ID_OK.test(b.ref || "") || !texts) return json({ error: "bad request" }, 400);
  const p = (k) => {
    const o = (b[k] && typeof b[k] === "object") ? b[k] : {};
    return { status: P_STATUS.has(o.status) ? o.status : "none", id: typeof o.id === "string" ? o.id.slice(0, 64) : null, error: String(o.error || "").slice(0, 160) };
  };
  const x = p("x"), th = p("threads");
  const all = [x.status, th.status];
  const status = all.includes("posted") ? "posted" : all.includes("dry") ? "dry" : all.some((s) => s === "failed" || s === "lint") ? "failed" : "skipped";
  const prev = await env.DB.prepare("SELECT status FROM sns_posts WHERE kind = ? AND ref = ?").bind(b.kind, b.ref).first();
  if (prev && prev.status !== "queued") return json({ ok: false, reason: "already" });   // 2回は記録しない（2回は投稿しない）
  await env.DB.prepare(
    "INSERT INTO sns_posts (created_at, kind, ref, texts, status, x_id, x_status, threads_id, threads_status, posted_at, day) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) " +
    "ON CONFLICT(kind, ref) DO UPDATE SET texts = excluded.texts, status = excluded.status, x_id = excluded.x_id, x_status = excluded.x_status, " +
    "threads_id = excluded.threads_id, threads_status = excluded.threads_status, posted_at = excluded.posted_at, day = excluded.day"
  ).bind(now.toISOString(), b.kind, b.ref, JSON.stringify(texts), status, x.id, x.status, th.id, th.status, now.toISOString(), jstDate(now)).run();

  // 試運転：投稿する予定の文面を運営者の LINE へ（ログには出さない）
  if (status === "dry") {
    const parts = [];
    if (x.status === "dry") parts.push(`■ X\n${texts.x}`);
    if (th.status === "dry") parts.push(`■ スレッズ\n${texts.threads}`);
    await operatorPush(env, `【みまチェ】SNS の試運転：投稿する予定の文面（${label[b.kind]}・まだ投稿していません）\n\n${parts.join("\n\n")}`);
  }
  for (const [name, r] of [["X", x], ["スレッズ", th]]) {
    if (r.status === "failed") await snsAlert(env, `${name}への投稿に失敗しました（${label[b.kind]}・やり直しても失敗）：${r.error || "理由不明"}`, now);
    if (r.status === "lint") await snsAlert(env, `${name}への投稿を止めました（${label[b.kind]}・文面の点検で問題：${r.error}）`, now);
  }
  // X の費用：上限の8割で1か月に1回知らせる
  if (x.status === "posted") {
    const conf = snsConf();
    const n = await monthCount(env, now, "x");
    const month = jstDate(now).slice(0, 7);
    if (n >= Math.floor(conf.x_monthly_limit * 0.8) && (await getSetting(env, "sns_x_warned")) !== month) {
      await setSetting(env, "sns_x_warned", month);
      await snsAlert(env, `X の今月の投稿が ${n}件になりました（上限 ${conf.x_monthly_limit}件）。上限に達すると、今月は X への投稿を止めます（スレッズは続けます）。`, now);
    }
  }
  return json({ ok: true, status });
}

// POST /api/sns/alert（DELIVER_TOKEN）{ text }：スレッズの鍵の延長の失敗など。夜は7時以降にまとめる
export async function snsAlertRoute(req, env, now = new Date()) {
  const b = await req.json().catch(() => null);
  if (!b || typeof b.text !== "string" || !b.text) return json({ error: "bad request" }, 400);
  await snsAlert(env, b.text.slice(0, 300), now);
  return json({ ok: true });
}
