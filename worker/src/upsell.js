// 有料への案内（next-batch.md 追加 B の4）。同じ種類は30日に1回まで。返信（reply）や LIFF の画面に出すので通数に入らない
// - 有料の人・18歳未満の人には出さない。config/public.json の features.upsell が false なら出さない
// - 言い切りや、急がせる言葉は使わない（追加 B の2 の禁止語。tests/test_banned_words.py で確かめる）
import { config } from "./config.js";
import { logEvent, nowIso } from "./util.js";
import { survey } from "./survey.js";

export const UPSELL_DAYS = 30;
export const TRIAL_NOTE = "14日間無料（初めての方）。解約はいつでもできます。";
const planUrl = () => `https://liff.line.me/${config.liff_id}/plan.html`;
export const upsellEnabled = () => (config.features || {}).upsell !== false;

export function upsellText(type, v = {}) {
  const body = {
    status_first: "みまもりプランなら、見舞金の受け取りまでの手順（公式が示す申請方法・必要なもの・期限）と、申請期限の7日前・前日のお知らせが届き、登録したサービスの漏えいの速報もすべてお知らせします。登録できるサービスも無制限です。",
    apply_needed: `申請が必要な見舞金が${v.count || 1}件あります（${v.label || ""}）。みまもりプランなら、手続きの案内と、期限の7日前・前日のお知らせが届きます。`,
    no_comp: "補償はあとから発表されることがあります。みまもりプランなら、発表されしだいお知らせし、申請期限の7日前と前日にもお知らせします。",
    limit5: `無料版は${config.free_service_limit || 5}件までです。みまもりプランなら無制限に登録できます。`,
    flash_cap: `今月の速報は上限に達しました。ほかに${v.others || 1}件の公表があります（メニューの「受付中」で確認できます）。みまもりプランならすべてお知らせします。`,
  }[type];
  return body ? `${body}\n${TRIAL_NOTE}\n内容を確認して申し込む：${planUrl()}` : null;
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
