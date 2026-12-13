// 有料への案内（next-batch.md 追加 B の4）。同じ種類は30日に1回まで。返信（reply）や LIFF の画面に出すので通数に入らない
// - 有料の人・18歳未満の人には出さない。config/public.json の features.upsell が false なら出さない
// - 言い切りや、急がせる言葉は使わない（追加 B の2 の禁止語。tests/test_banned_words.py で確かめる）
import { config } from "./config.js";
import { logEvent, nowIso } from "./util.js";
import { survey } from "./survey.js";
import { compareLines, planPageUrl, plans, WAIT_LABEL } from "./plans.js";
import { paidOpen } from "./waitlist.js";

export const UPSELL_DAYS = 30;
export const TRIAL_NOTE = "14日間無料（初めての方）。解約はいつでもできます。";
export const upsellEnabled = () => (config.features || {}).upsell !== false;
// 申し込みへの一文。本番の受付の前は「開始したら知らせてもらう」（LIFF の画面にボタンがある）
export const applyLine = () => (paidOpen() ? `内容を確認して申し込む：${planPageUrl()}` : `みまもりプランは準備中です。${WAIT_LABEL}：${planPageUrl()}`);

// 案内の書き出し（その人の状況）と、違いの表（config/plans.json の upsell が選んだ行）
export function upsellText(type, v = {}) {
  const lead = {
    status_first: "無料版とみまもりプランのおもな違いです。",
    apply_needed: `申請が必要な見舞金が${v.count || 1}件あります（${v.label || ""}）。`,
    no_comp: "補償はあとから発表されることがあります。",
    limit5: `無料版は${config.free_service_limit || 5}件までです。`,
    flash_cap: `今月の速報は上限に達しました。ほかに${v.others || 1}件の公表があります（メニューの「受付中」で確認できます）。`,
  }[type];
  const keys = plans.upsell[type];
  if (!lead || !keys) return null;
  return `${lead}\n${compareLines(keys).join("\n")}\n${TRIAL_NOTE}\n${applyLine()}`;
}

// 出してよければ文面を返し、出したことを記録する
export async function maybeUpsell(env, uid, type, vars = {}, now = new Date()) {
  if (!upsellEnabled()) return null;
  const u = await env.DB.prepare("SELECT plan, age_band FROM users WHERE user_id = ?").bind(uid).first();
  if (!u || u.plan === "paid" || u.age_band === survey.minor || u.age_band === survey.underage) return null;
  const last = await env.DB.prepare("SELECT shown_at FROM upsells WHERE user_id = ? AND type = ?").bind(uid, type).first("shown_at");
  if (last && now.getTime() - Date.parse(last) < UPSELL_DAYS * 864e5) return null;
  const t = upsellText(type, vars);
  if (!t) return null;
  await env.DB.prepare("INSERT INTO upsells (user_id, type, shown_at) VALUES (?, ?, ?) ON CONFLICT(user_id, type) DO UPDATE SET shown_at = excluded.shown_at")
    .bind(uid, type, now.toISOString()).run();
  await logEvent(env, uid, "upsell_show", { type });
  return t;
}

// 申し込み（無料期間の開始・支払いの開始）のときに、直近14日に見た案内の種類を記録する（種類ごとの申込数）
export async function attributeSignup(env, uid) {
  const row = await env.DB.prepare("SELECT type FROM upsells WHERE user_id = ? AND shown_at >= ? ORDER BY shown_at DESC LIMIT 1")
    .bind(uid, new Date(Date.now() - 14 * 864e5).toISOString()).first();
  if (row) await logEvent(env, uid, "upsell_signup", { type: row.type });
  return row ? row.type : null;
}
