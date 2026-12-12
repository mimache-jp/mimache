// LIFF の登録フォームの受け口（A1）
import { json, logEvent, nowIso, verifyIdToken } from "./util.js";
import { saveStage2, stage1Statements, survey, validStage1 } from "./survey.js";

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
  const { idToken, services = [], ref, answers } = await body(req);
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
  const clean = [...new Set((Array.isArray(services) ? services : []).filter((s) => /^[a-z0-9_-]{1,40}$/.test(s)))].slice(0, 60);
  const before = (await env.DB.prepare("SELECT service_id FROM user_services WHERE user_id = ?").bind(uid).all()).results.map((r) => r.service_id);
  const stmts = [
    env.DB.prepare("INSERT INTO users (user_id, created_at) VALUES (?, ?) ON CONFLICT(user_id) DO NOTHING").bind(uid, nowIso()),
    env.DB.prepare("DELETE FROM user_services WHERE user_id = ?").bind(uid),
    ...clean.map((s) => env.DB.prepare("INSERT INTO user_services (user_id, service_id) VALUES (?, ?)").bind(uid, s)),
  ];
  if (ref && /^[A-Za-z0-9_-]{1,32}$/.test(ref)) {
    stmts.push(env.DB.prepare(
      "UPDATE users SET ref_code = ? WHERE user_id = ? AND ref_code IS NULL AND EXISTS (SELECT 1 FROM referrers WHERE code = ?)"
    ).bind(ref, uid, ref));
  }
  if (first) stmts.push(...stage1Statements(env, uid, values));
  await env.DB.batch(stmts);
  await logEvent(env, uid, "register", { services: clean.length, first });
  for (const s of clean.filter((s) => !before.includes(s))) await logEvent(env, uid, "service_add", { service: s });
  for (const s of before.filter((s) => !clean.includes(s))) await logEvent(env, uid, "service_remove", { service: s });
  const open = clean.length ? (await env.DB.prepare(
    `SELECT service_id, free_text FROM incidents WHERE service_id IN (${clean.map(() => "?").join(",")}) ` +
    "AND (comp_status = 'あり' OR (comp_status IS NULL AND kind NOT IN ('leak','safe','flash'))) AND (deadline IS NULL OR deadline >= date('now'))"
  ).bind(...clean).all()).results : [];
  const s2 = await env.DB.prepare("SELECT COUNT(*) n FROM survey_answers WHERE user_id = ? AND survey_version = ? AND stage >= 2")
    .bind(uid, survey.version).first("n");
  return json({ ok: true, open, ask_stage2: s2 === 0 });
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
