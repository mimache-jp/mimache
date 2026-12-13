// 利用者の情報の削除（プライバシーポリシー 5. 保存期間）
import { logEvent } from "./util.js";

// 1人分の情報を消す文。events は利用者IDだけを外して、集計に使う件数は残す
export function deleteUserStatements(env, uid) {
  return [
    env.DB.prepare("DELETE FROM user_services WHERE user_id = ?").bind(uid),
    env.DB.prepare("DELETE FROM statuses WHERE user_id = ?").bind(uid),
    env.DB.prepare("DELETE FROM flash_answers WHERE user_id = ?").bind(uid),
    env.DB.prepare("DELETE FROM survey_answers WHERE user_id = ?").bind(uid),
    env.DB.prepare("DELETE FROM outbox WHERE user_id = ?").bind(uid),
    env.DB.prepare("DELETE FROM incident_recipients WHERE user_id = ?").bind(uid),
    env.DB.prepare("DELETE FROM upsells WHERE user_id = ?").bind(uid),
    env.DB.prepare("DELETE FROM waitlist WHERE user_id = ?").bind(uid),
    env.DB.prepare("UPDATE events SET user_id = NULL WHERE user_id = ?").bind(uid),
    // 紹介の記録は支払いの義務のために金額とコードだけ残し、LINE ユーザーIDを外す
    env.DB.prepare("UPDATE affiliate_rewards SET referred = 'deleted:' || id WHERE referred = ?").bind(uid),
    env.DB.prepare("UPDATE affiliates SET user_id = 'deleted:' || code WHERE user_id = ?").bind(uid),
    env.DB.prepare("DELETE FROM users WHERE user_id = ?").bind(uid),
  ];
}

// 毎月1日：ブロックから2年を過ぎた人の情報を消す（契約中の人は除く。契約・請求の記録は Stripe 側に残る）
export async function pruneBlocked(env, today) {
  const cut = new Date(Date.parse(`${today}T00:00:00+09:00`));
  cut.setUTCFullYear(cut.getUTCFullYear() - 2);
  const rows = (await env.DB.prepare(
    "SELECT user_id FROM users WHERE blocked = 1 AND blocked_at IS NOT NULL AND blocked_at < ? AND (plan IS NULL OR plan != 'paid')"
  ).bind(cut.toISOString()).all()).results;
  for (const r of rows) await env.DB.batch(deleteUserStatements(env, r.user_id));
  // 無料期間を使った記録（契約の記録）は7年で消す
  const old = new Date(Date.parse(`${today}T00:00:00+09:00`));
  old.setUTCFullYear(old.getUTCFullYear() - 7);
  await env.DB.prepare("DELETE FROM trial_uses WHERE used_at < ?").bind(old.toISOString()).run();
  if (rows.length) await logEvent(env, null, "retention_deleted", { n: rows.length });
  return rows.length;
}
