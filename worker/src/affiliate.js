// 紹介プログラム（affiliate-terms.md「実装の仕様」）
// - LINE で「紹介」→ 説明・規約・参加ボタン。参加は LIFF（affiliate.html）で18歳以上と規約への同意を確かめてから
// - 紹介コードは英数字8文字（推測されにくいもの）。紹介された人には最初の1回だけ記録し、登録から90日以内の有料申込みだけ対象
// - 報酬：月払い 1回目の支払い300円・6回目700円／年払い 1回目から30日（返金・解約なし）1,500円・2年目の更新300円。1段階のみ
// - 対象外：無料期間中の解約（支払いがないので発生しない）、返金・チャージバック、自己紹介（同じ LINE ユーザー・同じカード）、同じカードの2件目以降
// - 確定後の返金・チャージバックは次回以降から差し引く。月末締め・翌々月15日払い・1,000円未満は繰り越し
// - 支払いは自動で行わない。運営者がダウンロードする CSV には紹介コードと金額だけを出す（氏名・口座はこのシステムに置かない）
import { config } from "./config.js";
import { json, jstDate, jstMonth, logEvent, nowIso, verifyIdToken } from "./util.js";
import { text } from "./line.js";
import { survey } from "./survey.js";

export const REWARDS = { m1: 300, m6: 700, a1: 1500, a2: 300 };
export const MIN_PAYOUT = 1000;
export const REF_DAYS = 90;
export const ANNUAL_HOLD_DAYS = 30;
const CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";   // 見間違えやすい 0/O・1/I を除く
const liffUrl = () => `https://liff.line.me/${config.liff_id}`;
export const termsUrl = () => `${config.worker_url}/legal/affiliate.html`;
export const validCode = (c) => typeof c === "string" && /^[A-Z0-9]{8}$/.test(c);

export function newCode() {
  const b = crypto.getRandomValues(new Uint8Array(8));
  return Array.from(b, (x) => CODE_CHARS[x % CODE_CHARS.length]).join("");
}

export const refLink = (code) => `${liffUrl()}?ref=${code}`;

// 紹介者向けの投稿の文例（PR 表示つき・禁止語なし。見舞金の額は出さない）
export const SAMPLE_POSTS = [
  "【PR】登録したサービスで個人情報の漏えいや見舞金・補償の公式発表があったとき、LINE で知らせてくれる「みまチェ」を使っています。お知らせは公式発表の内容と出典のリンクだけです。",
  "【広告】使っているサービスを登録しておくと、漏えいや補償の公式発表を LINE で知らせてくれる「みまチェ」。無料版もあります。対象になるかどうかは各社の案内で確かめられます。",
  "【PR】ニュースを追いかけなくても、登録したサービスの漏えい・補償の公式発表が LINE に届く「みまチェ」を紹介します。パスワードや口座を聞かれることはありません。",
];

export const GUIDE = [
  "紹介プログラムのお約束",
  "・投稿には「広告」「PR」など、広告であることが分かる表示を必ず付けてください",
  "・見舞金や補償を確実に受け取れるかのような言葉や、事実と異なる言葉は使わないでください（規約第5条）",
  "・見舞金の額を出すときは「各社が公表している額」と書き、対象かどうかは各社の案内で確認できることを添えてください",
].join("\n");

// LINE の「紹介」への返事
export async function affiliateMenu(env, uid) {
  const a = await env.DB.prepare("SELECT code, status FROM affiliates WHERE user_id = ?").bind(uid).first();
  if (a && a.status === "active") {
    const s = await affiliateSummary(env, a.code);
    return [text(
      `あなたの紹介コード：${a.code}\n紹介用のリンク：${refLink(a.code)}\n\n` +
      `紹介による登録 ${s.signups}件・申込み ${s.paid}件・確定した報酬の合計 ${s.confirmed.toLocaleString("ja-JP")}円\n\n${GUIDE}\n\n規約：${termsUrl()}`),
    text("投稿の文例（そのまま使えます）\n\n" + SAMPLE_POSTS.map((p, i) => `${i + 1}. ${p}`).join("\n\n"))];
  }
  if (a) return [text("紹介プログラムへの参加は停止しています。お問い合わせは、規約に記載の連絡先までお願いします。")];
  return [text(
    "みまチェ 紹介プログラム\n紹介用のリンクから登録した方が、90日以内にみまもりプランを申し込むと、規約に定める報酬をお支払いします（月払い：1回目の支払いで300円・6回目で700円、年払い：30日後に1,500円・2年目の更新で300円）。\n" +
    `18歳以上の方が参加できます。参加の前に規約をお読みください：${termsUrl()}\n\n${GUIDE}\n\n参加する：${liffUrl()}/affiliate.html`)];
}

// LIFF の参加画面：18歳以上（登録時の年代）と規約への同意を確かめて、紹介コードを発行する
export async function affiliateJoin(req, env) {
  let b = {};
  try { b = await req.json(); } catch {}
  const uid = await verifyIdToken(env, b.idToken);
  if (!uid) return json({ error: "invalid token" }, 401);
  const u = await env.DB.prepare("SELECT age_band, registered_at FROM users WHERE user_id = ?").bind(uid).first();
  if (!u || !u.registered_at) return json({ error: "not registered", message: "先に LINE で友だち追加と登録をしてください。" }, 403);
  if (!u.age_band || u.age_band === survey.minor || u.age_band === survey.underage) {
    return json({ error: "age", message: "紹介プログラムは18歳以上の方が参加できます。" }, 403);
  }
  const have = await env.DB.prepare("SELECT code, status FROM affiliates WHERE user_id = ?").bind(uid).first();
  if (have) return have.status === "active" ? json({ code: have.code, link: refLink(have.code), posts: SAMPLE_POSTS }) : json({ error: "stopped" }, 403);
  if (b.view) return json({ joined: false });
  if (b.agree !== true) return json({ error: "consent required", message: "紹介プログラム規約への同意が必要です。" }, 400);
  for (let i = 0; i < 5; i++) {
    const code = newCode();
    const r = await env.DB.prepare("INSERT OR IGNORE INTO affiliates (user_id, code, joined_at, status) VALUES (?, ?, ?, 'active')").bind(uid, code, nowIso()).run();
    if (r.meta && r.meta.changes) {
      await logEvent(env, uid, "affiliate_join");
      return json({ code, link: refLink(code), posts: SAMPLE_POSTS });
    }
  }
  return json({ error: "retry" }, 503);
}

// 登録時：紹介コードを記録する（利用者ごとに最初の1回だけ。自分のコードは記録しない）
export function recordRefStatement(env, uid, code) {
  return env.DB.prepare(
    "UPDATE users SET ref_code = ?, ref_at = ? WHERE user_id = ? AND ref_code IS NULL " +
    "AND EXISTS (SELECT 1 FROM affiliates a WHERE a.code = ? AND a.status = 'active' AND a.user_id != ?)"
  ).bind(code, nowIso(), uid, code, uid);
}

async function sha256(s) {
  const d = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return Array.from(new Uint8Array(d), (x) => x.toString(16).padStart(2, "0")).join("");
}

// 申込みの完了時（Stripe の checkout.session.completed）：成果の対象になるかを決める
// fingerprint はカードの識別子（カード番号ではない）。ハッシュにして、同じカードかどうかの比較にだけ使う
export async function qualifyReferral(env, uid, subId, fingerprint, now = new Date()) {
  const fp = fingerprint ? await sha256(`mimache:${fingerprint}`) : null;
  if (fp) await env.DB.prepare("UPDATE users SET pay_fp = ? WHERE user_id = ?").bind(fp, uid).run();
  const u = await env.DB.prepare("SELECT ref_code, ref_at, ref_sub FROM users WHERE user_id = ?").bind(uid).first();
  if (!u || !u.ref_code || u.ref_sub || !subId) return null;
  const set = (v) => env.DB.prepare("UPDATE users SET ref_sub = ? WHERE user_id = ?").bind(v, uid).run().then(() => v);
  if (!u.ref_at || now.getTime() - Date.parse(u.ref_at) > REF_DAYS * 864e5) return set("excluded:expired");
  const a = await env.DB.prepare("SELECT a.user_id, a.status, r.pay_fp FROM affiliates a LEFT JOIN users r ON r.user_id = a.user_id WHERE a.code = ?").bind(u.ref_code).first();
  if (!a || a.status !== "active") return set("excluded:stopped");
  if (a.user_id === uid || (fp && a.pay_fp && a.pay_fp === fp)) return set("excluded:self");
  if (fp) {
    const dup = await env.DB.prepare("SELECT 1 FROM users WHERE pay_fp = ? AND user_id != ?").bind(fp, uid).first();
    if (dup) return set("excluded:samecard");
  }
  await logEvent(env, uid, "affiliate_signup", {});
  return set(subId);
}

const addReward = (env, code, referred, kind, amount, status, due, source) =>
  env.DB.prepare(
    "INSERT OR IGNORE INTO affiliate_rewards (code, referred, kind, amount, status, due_at, confirmed_at, source, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
  ).bind(code, referred, kind, amount, status, due, status === "confirmed" ? due : null, source || null, nowIso()).run();

// 支払いの成功（invoice.paid、金額 > 0）：対象のサブスクリプションの何回目かで報酬を決める
export async function onPayment(env, uid, subId, invoiceId, cycle, now = new Date()) {
  const u = await env.DB.prepare("SELECT ref_code, ref_sub FROM users WHERE user_id = ?").bind(uid).first();
  if (!u || !u.ref_code || !subId || u.ref_sub !== subId) return null;
  await env.DB.prepare("UPDATE users SET ref_paid = ref_paid + 1 WHERE user_id = ?").bind(uid).run();
  const n = await env.DB.prepare("SELECT ref_paid FROM users WHERE user_id = ?").bind(uid).first("ref_paid");
  const at = now.toISOString();
  if (cycle === "annual") {
    if (n === 1) await addReward(env, u.ref_code, uid, "a1", REWARDS.a1, "pending", new Date(now.getTime() + ANNUAL_HOLD_DAYS * 864e5).toISOString(), invoiceId);
    if (n === 2) await addReward(env, u.ref_code, uid, "a2", REWARDS.a2, "confirmed", at, invoiceId);
  } else {
    if (n === 1) await addReward(env, u.ref_code, uid, "m1", REWARDS.m1, "confirmed", at, invoiceId);
    if (n === 6) await addReward(env, u.ref_code, uid, "m6", REWARDS.m6, "confirmed", at, invoiceId);
  }
  return n;
}

// 返金・チャージバック：保留中の報酬は取り消し、確定済みの報酬は次回以降から差し引く（同じ報酬は1回だけ）
export async function onRefund(env, uid, sourceId) {
  if (!uid) return;
  await env.DB.prepare("UPDATE affiliate_rewards SET status = 'void' WHERE referred = ? AND status = 'pending'").bind(uid).run();
  const last = await env.DB.prepare(
    "SELECT r.* FROM affiliate_rewards r WHERE r.referred = ? AND r.status = 'confirmed' AND r.amount > 0 " +
    "AND NOT EXISTS (SELECT 1 FROM affiliate_rewards c WHERE c.referred = r.referred AND c.kind = 'back-' || r.kind) ORDER BY r.id DESC LIMIT 1"
  ).bind(uid).first();
  if (last) await addReward(env, last.code, uid, `back-${last.kind}`, -last.amount, "confirmed", nowIso(), sourceId);
}

// 毎日：年払いの30日の保留が明けたものを確定する（その間に解約・返金があれば取り消し）
export async function confirmDue(env, now = new Date()) {
  const due = (await env.DB.prepare(
    "SELECT r.id, u.sub_status, u.cancel_at_period_end, u.plan FROM affiliate_rewards r JOIN users u ON u.user_id = r.referred WHERE r.status = 'pending' AND r.due_at <= ?"
  ).bind(now.toISOString()).all()).results;
  for (const r of due) {
    const ok = r.plan === "paid" && r.sub_status !== "canceled" && !r.cancel_at_period_end;
    await env.DB.prepare("UPDATE affiliate_rewards SET status = ?, confirmed_at = ? WHERE id = ?").bind(ok ? "confirmed" : "void", now.toISOString(), r.id).run();
  }
  return due.length;
}

const monthOf = (iso) => jstMonth(new Date(iso));
function addMonths(month, k) {
  const [y, m] = month.split("-").map(Number);
  const d = new Date(Date.UTC(y, m - 1 + k, 1));
  return d.toISOString().slice(0, 7);
}

// 支払い月（YYYY-MM、15日に払う月）の一覧：締めは月末、翌々月15日払い、1,000円未満は繰り越し
// 状態を持たずに、確定した報酬の記録から毎回同じ結果を計算する（運営者が何度ダウンロードしても同じ）
export async function payouts(env, payMonth) {
  // 支払い月 pm に払う額 ＝（pm の2か月前の月末までに確定した報酬）−（pm より前に「支払い済み」と記録した額）。
  // 1,000円未満は払わず繰り越す。支払い済みかどうかは、運営者がダッシュボードで付けた記録（affiliate_payouts）だけで決める
  const rows = (await env.DB.prepare(
    "SELECT r.code, r.amount, r.confirmed_at FROM affiliate_rewards r JOIN affiliates a ON a.code = r.code WHERE r.status = 'confirmed' AND a.status = 'active'"
  ).all()).results;
  const paidRows = (await env.DB.prepare("SELECT code, month, amount, paid_at FROM affiliate_payouts").all()).results;
  const closed = addMonths(payMonth, -2);
  const byCode = new Map();
  const get = (code) => { if (!byCode.has(code)) byCode.set(code, { earned: 0, before: 0, recorded: null }); return byCode.get(code); };
  for (const r of rows) if (monthOf(r.confirmed_at) <= closed) get(r.code).earned += r.amount;
  for (const p of paidRows) {
    if (p.month < payMonth) get(p.code).before += p.amount;
    else if (p.month === payMonth) get(p.code).recorded = p;
  }
  const out = [];
  for (const [code, x] of [...byCode.entries()].sort()) {
    const due = x.earned - x.before;
    const pay = x.recorded ? x.recorded.amount : due >= MIN_PAYOUT ? due : 0;
    const row = { code, pay, carry: due - pay, paidTotal: x.before + (x.recorded ? x.recorded.amount : 0) };
    if (x.recorded) row.paidAt = x.recorded.paid_at;
    if (due !== 0 || pay !== 0 || row.paidTotal !== 0) out.push(row);
  }
  return out;
}

// 運営者がダッシュボードで「支払い済み」と記録する／取り消す。額はその時点の支払い一覧の額
export async function markPaid(env, code, payMonth, paid, now = new Date()) {
  if (!validCode(code) || !/^\d{4}-(0[1-9]|1[0-2])$/.test(payMonth)) return { ok: false, error: "bad request" };
  if (!paid) {
    await env.DB.prepare("DELETE FROM affiliate_payouts WHERE code = ? AND month = ?").bind(code, payMonth).run();
    return { ok: true };
  }
  const row = (await payouts(env, payMonth)).find((r) => r.code === code);
  if (!row || row.pay <= 0) return { ok: false, error: "nothing to pay" };
  await env.DB.prepare("INSERT OR IGNORE INTO affiliate_payouts (code, month, amount, paid_at) VALUES (?, ?, ?, ?)")
    .bind(code, payMonth, row.pay, now.toISOString()).run();
  return { ok: true, amount: row.pay };
}

export function payoutsCsv(month, list) {
  const lines = ["支払い月,紹介コード,支払い額,繰越額"];
  for (const r of list.filter((x) => x.pay || x.carry)) lines.push(`${month}-15,${r.code},${r.pay},${r.carry}`);
  return "﻿" + lines.join("\r\n") + "\r\n";
}

export async function affiliateSummary(env, code) {
  const s = await env.DB.prepare(
    "SELECT COUNT(*) signups, SUM(CASE WHEN ref_sub IS NOT NULL AND ref_sub NOT LIKE 'excluded:%' THEN 1 ELSE 0 END) paid FROM users WHERE ref_code = ?"
  ).bind(code).first();
  const c = await env.DB.prepare("SELECT COALESCE(SUM(amount), 0) y FROM affiliate_rewards WHERE code = ? AND status = 'confirmed'").bind(code).first("y");
  return { signups: s.signups || 0, paid: s.paid || 0, confirmed: c };
}

// ダッシュボード：個人を特定しない数字だけ
export async function affiliateDashboard(env, now = new Date()) {
  const one = (sql, ...a) => env.DB.prepare(sql).bind(...a).first();
  const members = (await one("SELECT COUNT(*) n FROM affiliates WHERE status = 'active'")).n;
  const ref = await one(
    "SELECT COUNT(*) signups, SUM(CASE WHEN ref_sub IS NOT NULL AND ref_sub NOT LIKE 'excluded:%' THEN 1 ELSE 0 END) paid, " +
    "SUM(CASE WHEN ref_sub IS NOT NULL AND ref_sub NOT LIKE 'excluded:%' AND plan = 'paid' THEN 1 ELSE 0 END) still FROM users WHERE ref_code IS NOT NULL");
  const confirmed = (await one("SELECT COALESCE(SUM(amount), 0) y FROM affiliate_rewards WHERE status = 'confirmed'")).y;
  // 支払い済み＝運営者がダッシュボードで「支払い済み」と記録した額の合計。未払い＝確定した報酬の合計 − 支払い済み
  const paidOut = (await one("SELECT COALESCE(SUM(amount), 0) y FROM affiliate_payouts")).y;
  const unpaid = confirmed - paidOut;
  return { members, signups: ref.signups || 0, paid: ref.paid || 0, retention: ref.paid ? Math.round((100 * (ref.still || 0)) / ref.paid) : null,
    confirmed, unpaid, paidOut };
}
