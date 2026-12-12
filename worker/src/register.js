// LIFF の登録フォームの受け口（A1）
import { json, logEvent, nowIso, verifyIdToken } from "./util.js";
import { saveStage2, stage1Statements, survey, validStage1 } from "./survey.js";
import { matchService, normName } from "./public.js";
import { NO_COMP_TEXT, ongoingFor, STATUS_NOTE, statusCard } from "./status.js";
import { maybeUpsell, upsellEnabled } from "./upsell.js";
import { config } from "./config.js";
import { recordRefStatement, validCode } from "./affiliate.js";

const UNDERAGE_MESSAGE = "みまチェは16歳以上の方がご利用いただけます。";
const PAGE_EVENTS = { plan: "plan_open", checkout: "checkout_click" };

async function body(req) {
  try { return await req.json(); } catch { return {}; }
}

// フォームを開いたとき：今の登録内容を返す（段階1に答え済みなら、もう聞かない）
export async function me(req, env) {
  const b = await body(req);
  const uid = await verifyIdToken(env, b.idToken);
  if (!uid) return json({ error: "invalid token" }, 401);
  const user = await env.DB.prepare("SELECT plan, age_band, registered_at FROM users WHERE user_id = ?").bind(uid).first();
  const svc = await env.DB.prepare("SELECT service_id FROM user_services WHERE user_id = ?").bind(uid).all();
  if (user) await logEvent(env, uid, "form_open");
  else await logEvent(env, null, "form_open");
  return json({
    registered: !!(user && user.registered_at),
    stage1_done: !!(user && user.registered_at && user.age_band),
    minor: !!(user && user.age_band === survey.minor),
    plan: (user && user.plan) || "free",
    services: svc.results.map((r) => r.service_id),
    limit: config.free_service_limit || 5,
  });
}

// プラン画面を開いた・申込ページへ進んだ、の記録
export async function pageEvent(req, env) {
  const b = await body(req);
  const type = PAGE_EVENTS[b.type];
  if (!type) return json({ error: "bad type" }, 400);
  const uid = await verifyIdToken(env, b.idToken);
  if (!uid) return json({ error: "invalid token" }, 401);
  const known = await env.DB.prepare("SELECT 1 FROM users WHERE user_id = ?").bind(uid).first();
  await logEvent(env, known ? uid : null, type, b.plan ? { plan: String(b.plan).slice(0, 10) } : undefined);
  return json({ ok: true });
}

export async function register(req, env) {
  const b = await body(req);
  const { idToken, services = [], ref, answers } = b;
  const uid = await verifyIdToken(env, idToken);
  if (!uid) return json({ error: "invalid token" }, 401);
  const user = await env.DB.prepare("SELECT registered_at, age_band FROM users WHERE user_id = ?").bind(uid).first();
  const first = !(user && user.registered_at && user.age_band);
  let values = null;
  if (first) {
    values = validStage1(answers);
    if (!values) return json({ error: "survey_required" }, 400);
    if (values.age_band === survey.underage) {
      // 15歳以下は登録しない（回答も保存しない）
      await logEvent(env, null, "underage_rejected");
      return json({ error: "underage", message: UNDERAGE_MESSAGE }, 403);
    }
  }
  const picked = [...new Set((Array.isArray(services) ? services : []).filter((s) => /^[a-z0-9_-]{1,40}$/.test(s)))].slice(0, 60);
  // 一覧にないサービスの入力：別名などで見つかれば登録し、見つからなければ見張り候補に入れる（だれが入れたかは残さない）
  const others = (Array.isArray(b.others) ? b.others : []).map((s) => String(s).normalize("NFKC").trim().slice(0, 40)).filter((s) => s.length >= 2).slice(0, 5);
  const matched = [], candidates = [];
  for (const name of others) {
    const id = await matchService(env, name);
    if (id) { if (!picked.includes(id)) picked.push(id); matched.push({ name, id }); }
    else candidates.push(name);
  }
  const clean = picked;
  // 無料版は5件まで（追加 B の3）。すでに5件を超えている人は、件数を増やさなければそのまま残す
  const plan = (await env.DB.prepare("SELECT plan FROM users WHERE user_id = ?").bind(uid).first("plan")) || "free";
  const limit = config.free_service_limit || 5;
  const had = (await env.DB.prepare("SELECT COUNT(*) n FROM user_services WHERE user_id = ?").bind(uid).first("n")) || 0;
  if (plan !== "paid" && clean.length > Math.max(limit, had)) {
    await logEvent(env, uid, "service_limit_hit", { tried: clean.length });
    return json({ error: "limit", limit, message: `無料版は${limit}件までです。${upsellEnabled() ? "みまもりプランなら無制限に登録できます。" : ""}` }, 409);
  }


  const before = (await env.DB.prepare("SELECT service_id FROM user_services WHERE user_id = ?").bind(uid).all()).results.map((r) => r.service_id);
  const stmts = [
    env.DB.prepare("INSERT INTO users (user_id, created_at) VALUES (?, ?) ON CONFLICT(user_id) DO NOTHING").bind(uid, nowIso()),
    env.DB.prepare("DELETE FROM user_services WHERE user_id = ?").bind(uid),
    ...clean.map((s) => env.DB.prepare("INSERT INTO user_services (user_id, service_id) VALUES (?, ?)").bind(uid, s)),
  ];
  // 紹介コード（リンクの ref= か、フォームの手入力）。利用者ごとに最初の1回だけ記録する
  const refCode = typeof ref === "string" ? ref.trim().toUpperCase() : "";
  if (validCode(refCode)) stmts.push(recordRefStatement(env, uid, refCode));
  if (first) stmts.push(...stage1Statements(env, uid, values));
  await env.DB.batch(stmts);
  await logEvent(env, uid, "register", { services: clean.length, first });
  for (const s of clean.filter((s) => !before.includes(s))) await logEvent(env, uid, "service_add", { service: s });
  for (const s of before.filter((s) => !clean.includes(s))) await logEvent(env, uid, "service_remove", { service: s });
  for (const name of candidates) {
    await env.DB.prepare(
      "INSERT INTO watch_candidates (key, name, count, first_at, last_at) VALUES (?, ?, 1, ?, ?) " +
      "ON CONFLICT(key) DO UPDATE SET count = watch_candidates.count + 1, last_at = excluded.last_at"
    ).bind(normName(name).slice(0, 40) || name, name, nowIso(), nowIso()).run();
  }
  if (candidates.length) await logEvent(env, uid, "service_unlisted", { n: candidates.length });
  // 新しく登録したサービスの進行中の事案（追加 A の3）。完了画面に出す
  const added = clean.filter((s) => !before.includes(s));
  const open = (await ongoingFor(env, added.length ? added : clean, { limit: 5 })).map((r) => ({ service_id: r.service_id, free_text: r.free_text }));

  const s2 = await env.DB.prepare("SELECT COUNT(*) n FROM survey_answers WHERE user_id = ? AND survey_version = ? AND stage >= 2")
    .bind(uid, survey.version).first("n");
  // 「あなたの状況」（追加 B の1）と、出してよい有料の案内（5件に達した・状況を初めて見た など）
  const card = await statusCard(env, uid);
  if (plan !== "paid" && clean.length >= limit && had < limit) {
    const u = await maybeUpsell(env, uid, "limit5");
    if (u) card.upsells.unshift(u);
  }
  const status = { ...card.data, show_total: card.showTotal, note: STATUS_NOTE, no_comp: NO_COMP_TEXT, upsells: card.upsells.slice(0, 1) };
  return json({ ok: true, open, matched, candidates, status, limit, plan, ask_stage2: s2 === 0 });
}

// 登録完了画面の任意の2問（A1 段階2）
export async function stage2(req, env) {
  const { idToken, answers, skip } = await body(req);
  const uid = await verifyIdToken(env, idToken);
  if (!uid) return json({ error: "invalid token" }, 401);
  const user = await env.DB.prepare("SELECT registered_at FROM users WHERE user_id = ?").bind(uid).first();
  if (!user || !user.registered_at) return json({ error: "not registered" }, 400);
  await saveStage2(env, uid, answers || {}, !!skip);
  return json({ ok: true });
}
