// お金の流れの確認（Stripe の test モードとテストクロック）。GitHub Actions の stripe-clock-check で動かす。
// - test の鍵（sk_test_ / rk_test_）だけを使う。live の鍵なら何もしないで止まる
// - 各場面ごとにテストクロック・顧客・サブスクリプションを作り、時計を進めて Stripe に実際の支払い・返金・チャージバックを起こす
// - Stripe が出したイベントを、Worker の handleStripeEvent に（本番の D1 ではなく）メモリ上のデータベースで渡して、紹介の報酬と契約の状態を確かめる
// - 終わったら（失敗しても）テストクロックを消す。クロックを消すと、そこで作った顧客・サブスクリプションも Stripe から消える
// 本番の Worker にも同じイベントが Webhook で届くが、Worker が知らない顧客なので何も記録しない（stripe.js）
import { readFileSync } from "node:fs";
import { makeDB } from "../worker/test/d1.mjs";
import { handleStripeEvent, STRIPE_API_VERSION } from "../worker/src/stripe.js";
import { confirmDue } from "../worker/src/affiliate.js";
import { sessionParams, trialUsed } from "../worker/src/checkout.js";

const KEY = process.env.STRIPE_TEST_SECRET_KEY || "";
if (!/^(sk|rk)_test_/.test(KEY)) {
  console.error("test の鍵（STRIPE_TEST_SECRET_KEY）がありません。live の鍵は使いません");
  process.exit(2);
}
const conf = JSON.parse(readFileSync(new URL("../config/public.json", import.meta.url), "utf8"));
const PRICE = { monthly: conf.stripe.test.price_monthly, annual: conf.stripe.test.price_annual };
const DAY = 86400;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Stripe API（フォーム形式）。LINE への送信は偽物にして、外に出さない
const realFetch = globalThis.fetch;
globalThis.fetch = async (url, init = {}) => {
  const u = String(url);
  if (u.startsWith("https://api.stripe.com/")) return realFetch(url, { ...init, headers: { ...(init.headers || {}), authorization: `Bearer ${KEY}` } });
  return new Response("{}", { status: 200 });
};
function form(obj, prefix = "", out = new URLSearchParams()) {
  for (const [k, v] of Object.entries(obj || {})) {
    const key = prefix ? `${prefix}[${k}]` : k;
    if (v === undefined || v === null) continue;
    if (typeof v === "object") form(v, key, out); else out.append(key, String(v));
  }
  return out;
}
async function api(method, path, params) {
  let url = `https://api.stripe.com/v1${path}`;
  const init = { method, headers: { "stripe-version": STRIPE_API_VERSION } };
  if (params && method === "GET") url += (url.includes("?") ? "&" : "?") + form(params).toString();
  else if (params) { init.body = form(params).toString(); init.headers["content-type"] = "application/x-www-form-urlencoded"; }
  const res = await fetch(url, init);
  const body = await res.json();
  if (!res.ok) throw new Error(`${method} ${path}: ${res.status} ${(body.error && body.error.message) || ""}`);
  return body;
}

const clocks = [];
async function newClock(name, t) {
  const c = await api("POST", "/test_helpers/test_clocks", { frozen_time: t, name: `mimache-check ${name}` });
  clocks.push(c.id);
  return c;
}
async function advance(clock, t) {
  await api("POST", `/test_helpers/test_clocks/${clock}/advance`, { frozen_time: t });
  for (let i = 0; i < 90; i++) {
    const c = await api("GET", `/test_helpers/test_clocks/${clock}`);
    if (c.status === "ready") return;
    if (c.status === "internal_failure") throw new Error("テストクロックが進められません");
    await sleep(2000);
  }
  throw new Error("テストクロックが時間内に進みません");
}
const periodEnd = (s) => s.current_period_end || (s.items && s.items.data[0] && s.items.data[0].current_period_end);

// 1つの場面：顧客・DB・イベントの取り込み
class Scene {
  constructor(name, card) { this.name = name; this.card = card; this.uid = `Uclock-${name}`; this.done = new Set(); this.charges = new Set(); }
  async start({ cycle, trial }) {
    this.t0 = Math.floor(Date.now() / 1000);
    this.since = this.t0 - 60;
    this.clock = (await newClock(this.name, this.t0)).id;
    this.env = { DB: makeDB(), STRIPE_TEST_SECRET_KEY: KEY, DRY_RUN: "1" };
    const now = new Date().toISOString();
    // 紹介した人（紹介コード TESTCODE）と、紹介された利用者
    await this.env.DB.prepare("INSERT INTO users (user_id, created_at) VALUES ('Ureferrer', ?)").bind(now).run();
    await this.env.DB.prepare("INSERT INTO affiliates (user_id, code, joined_at) VALUES ('Ureferrer', 'TESTCODE', ?)").bind(now).run();
    await this.env.DB.prepare("INSERT INTO users (user_id, created_at, ref_code, ref_at) VALUES (?, ?, 'TESTCODE', ?)").bind(this.uid, now, now).run();
    this.cus = (await api("POST", "/customers", { test_clock: this.clock, payment_method: this.card, invoice_settings: { default_payment_method: this.card },
                                                  metadata: { mimache_check: "1" } })).id;
    this.sub = await api("POST", "/subscriptions", { customer: this.cus, items: { 0: { price: PRICE[cycle] } },
                                                     ...(trial ? { trial_period_days: 14 } : {}), metadata: { mimache_check: "1" } });
    // 申込み画面（Checkout）の完了の知らせと同じ形を Worker に渡す（Checkout はブラウザが要るので、知らせの中身だけを作る）
    await handleStripeEvent(this.env, { id: `evt_synth_${this.name}`, type: "checkout.session.completed", livemode: false,
                                        data: { object: { client_reference_id: this.uid, customer: this.cus, subscription: this.sub.id } } });
  }
  // Stripe のイベントのうち、この顧客のものを古い順に Worker に渡す
  async pull() {
    const out = [];
    let after = null;
    for (let page = 0; page < 20; page++) {
      const r = await api("GET", "/events", { limit: 100, created: { gte: this.since }, ...(after ? { starting_after: after } : {}) });
      out.push(...r.data);
      if (!r.has_more) break;
      after = r.data[r.data.length - 1].id;
    }
    out.sort((a, b) => a.created - b.created);
    for (const ev of out) {
      if (this.done.has(ev.id)) continue;
      const o = ev.data.object;
      let mine = o.customer === this.cus;
      if (ev.type === "charge.dispute.created") {
        const ch = await api("GET", `/charges/${o.charge}`);
        mine = ch.customer === this.cus;
      }
      if (!mine) continue;
      if (o.object === "charge") this.charges.add(o.id);
      this.done.add(ev.id);
      if (["customer.subscription.updated", "customer.subscription.deleted", "invoice.paid", "charge.refunded", "charge.dispute.created"].includes(ev.type)) {
        await handleStripeEvent(this.env, ev);
      }
    }
  }
  async until(check, what) {
    for (let i = 0; i < 30; i++) {
      await this.pull();
      if (await check()) return true;
      await sleep(4000);
    }
    throw new Error(`${this.name}：${what} を待ちましたが届きません`);
  }
  rewards() { return this.env.DB.prepare("SELECT kind, amount, status FROM affiliate_rewards WHERE referred = ? ORDER BY id").bind(this.uid).all().then((r) => r.results); }
  user() { return this.env.DB.prepare("SELECT plan, cycle, sub_status, cancel_at_period_end, ref_sub, ref_paid, paid_count FROM users WHERE user_id = ?").bind(this.uid).first(); }
  async paidCount() { return (await this.user()).paid_count; }
  async nextPeriod() {
    const s = await api("GET", `/subscriptions/${this.sub.id}`);
    return periodEnd(s);
  }
}

const results = [];
const check = (no, label, ok, detail) => { results.push({ no, label, ok, detail }); console.log(`${ok ? "OK" : "NG"} ${no} ${label}：${detail}`); };
const sum = (rows) => rows.filter((r) => r.status === "confirmed").reduce((a, r) => a + r.amount, 0);
const fmt = (rows) => rows.map((r) => `${r.kind} ${r.amount}円（${r.status}）`).join("・") || "なし";

async function sceneMonthly() {
  // ①②⑤（返金）⑥：月払い・14日無料 → 1回目の支払い → 6回目 → 返金 → 2回目の申込み
  const s = new Scene("monthly", "pm_card_visa");
  await s.start({ cycle: "monthly", trial: true });
  const u0 = await s.user();
  check("①", "初回の14日間無料", u0.sub_status === "trialing" && (await s.rewards()).length === 0 && (await trialUsed(s.env, s.uid, "test")),
        `状態 ${u0.sub_status}・報酬 ${fmt(await s.rewards())}・無料期間の記録 ${await trialUsed(s.env, s.uid, "test") ? "あり" : "なし"}`);
  await advance(s.clock, s.t0 + 14 * DAY + 2 * 3600);
  await s.until(async () => (await s.paidCount()) >= 1, "1回目の支払い");
  let r = await s.rewards();
  check("①", "1回目の支払いで紹介報酬300円が確定", r.length === 1 && r[0].kind === "m1" && r[0].amount === 300 && r[0].status === "confirmed", fmt(r));
  for (let n = 2; n <= 6; n++) {
    await advance(s.clock, (await s.nextPeriod()) + 2 * 3600);
    await s.until(async () => (await s.paidCount()) >= n, `${n}回目の支払い`);
  }
  r = await s.rewards();
  check("②", "6回目の支払いで継続ボーナス700円", r.some((x) => x.kind === "m6" && x.amount === 700 && x.status === "confirmed") && sum(r) === 1000, `${fmt(r)}（合計 ${sum(r)}円）`);
  const ch = (await api("GET", "/charges", { customer: s.cus, limit: 1 })).data[0];
  await api("POST", "/refunds", { charge: ch.id });
  await s.until(async () => (await s.rewards()).some((x) => x.kind.startsWith("back-")), "返金の知らせ");
  r = await s.rewards();
  check("⑤", "返金で差し引き", r.some((x) => x.kind === "back-m6" && x.amount === -700) && sum(r) === 300, `${fmt(r)}（合計 ${sum(r)}円）`);
  // ⑥ 2回目の申込み：無料期間を使った記録があるので、申込み画面に無料期間を付けない（実際に test の Checkout を作って確かめ、すぐ無効にする）
  const used = await trialUsed(s.env, s.uid, "test");
  const p = sessionParams({ uid: s.uid, plan: "monthly", trial: !used, mode: "test", price: PRICE.monthly, customer: s.cus });
  const session = await api("POST", "/checkout/sessions", p);
  await api("POST", `/checkout/sessions/${session.id}/expire`);
  check("⑥", "2回目の申込みで無料期間なし", used && !("subscription_data[trial_period_days]" in p) && session.mode === "subscription",
        `無料期間の記録 ${used ? "あり" : "なし"}・申込み画面の無料期間 ${"subscription_data[trial_period_days]" in p ? "あり" : "なし"}（test の Checkout を作成して無効化）`);
}

async function sceneAnnual() {
  // ③：年払い・14日無料 → 1回目の支払いで1,500円（30日保留）→ 30日後に確定 → 更新で300円
  const s = new Scene("annual", "pm_card_mastercard");
  await s.start({ cycle: "annual", trial: true });
  await advance(s.clock, s.t0 + 14 * DAY + 2 * 3600);
  await s.until(async () => (await s.paidCount()) >= 1, "年払いの1回目の支払い");
  let r = await s.rewards();
  const pending = r.length === 1 && r[0].kind === "a1" && r[0].amount === 1500 && r[0].status === "pending";
  await confirmDue(s.env, new Date(Date.now() + 29 * DAY * 1000));
  const still = (await s.rewards())[0].status === "pending";
  await confirmDue(s.env, new Date(Date.now() + 31 * DAY * 1000));
  r = await s.rewards();
  check("③", "年払い：30日後に1,500円", pending && still && r[0].status === "confirmed", `支払い直後 保留・29日目 ${still ? "保留のまま" : "確定してしまう"}・31日目 ${r[0].status}`);
  await advance(s.clock, (await s.nextPeriod()) + 2 * 3600);
  await s.until(async () => (await s.paidCount()) >= 2, "年払いの更新");
  r = await s.rewards();
  check("③", "年払い：更新で300円", r.some((x) => x.kind === "a2" && x.amount === 300 && x.status === "confirmed") && sum(r) === 1800, `${fmt(r)}（合計 ${sum(r)}円）`);
}

async function sceneTrialCancel() {
  // ④：無料期間中に解約 → 支払いなし・報酬なし
  const s = new Scene("trialcancel", "pm_card_amex");
  await s.start({ cycle: "monthly", trial: true });
  await advance(s.clock, s.t0 + 5 * DAY);
  await api("DELETE", `/subscriptions/${s.sub.id}`);
  await s.until(async () => (await s.user()).plan === "free", "解約の知らせ");
  await advance(s.clock, s.t0 + 16 * DAY);
  await sleep(8000);
  await s.pull();
  const r = await s.rewards();
  const u = await s.user();
  check("④", "無料期間中の解約で報酬なし", r.length === 0 && u.paid_count === 0 && u.plan === "free", `報酬 ${fmt(r)}・支払い ${u.paid_count}回・プラン ${u.plan}`);
}

async function sceneDispute() {
  // ⑤（チャージバック）：支払い → 300円確定 → チャージバックで差し引き
  const s = new Scene("dispute", "pm_card_createDispute");
  await s.start({ cycle: "monthly", trial: false });
  await s.until(async () => (await s.paidCount()) >= 1, "支払い");
  await s.until(async () => (await s.rewards()).some((x) => x.kind === "back-m1"), "チャージバックの知らせ");
  const r = await s.rewards();
  check("⑤", "チャージバックで差し引き", r.some((x) => x.kind === "m1" && x.amount === 300) && r.some((x) => x.kind === "back-m1" && x.amount === -300) && sum(r) === 0,
        `${fmt(r)}（合計 ${sum(r)}円）`);
}

async function sceneCancelAtEnd() {
  // ⑦：解約 → 期間の終わりまでは みまもりプラン、終わったら無料版
  const s = new Scene("cancelend", "pm_card_visa_debit");
  await s.start({ cycle: "monthly", trial: false });
  await s.until(async () => (await s.paidCount()) >= 1, "支払い");
  await api("POST", `/subscriptions/${s.sub.id}`, { cancel_at_period_end: true });
  await s.until(async () => (await s.user()).cancel_at_period_end === 1, "解約予約の知らせ");
  const before = await s.user();
  await advance(s.clock, (await s.nextPeriod()) + 2 * 3600);
  await s.until(async () => (await s.user()).plan === "free", "期間の終わりの知らせ");
  const after = await s.user();
  check("⑦", "解約で期間の終わりに無料版に戻る", before.plan === "paid" && after.plan === "free",
        `解約の予約のあと ${before.plan}（${before.sub_status}）→ 期間の終わり ${after.plan}（${after.sub_status}）`);
}

let failed = false;
try {
  for (const f of [sceneMonthly, sceneAnnual, sceneTrialCancel, sceneDispute, sceneCancelAtEnd]) {
    try { await f(); } catch (e) { failed = true; console.log(`NG ${f.name}：${e.message}`); results.push({ no: "-", label: f.name, ok: false, detail: e.message }); }
  }
} finally {
  // 作ったテストクロックを消す（顧客・サブスクリプション・請求も一緒に消える）
  for (const id of clocks) {
    try { await api("DELETE", `/test_helpers/test_clocks/${id}`); console.log(`テストクロックを削除：${id}`); }
    catch (e) { failed = true; console.log(`テストクロックを削除できません：${id}（${e.message}）`); }
  }
  // 申込み画面（⑥）は無効化済み。残っている mimache-check のクロックがないか確かめる
  const left = (await api("GET", "/test_helpers/test_clocks", { limit: 100 })).data.filter((c) => String(c.name || "").startsWith("mimache-check"));
  console.log(`残っている確認用のテストクロック：${left.length}件`);
  if (left.length) failed = true;
}
console.log("\n== 結果 ==");
for (const r of results) console.log(`${r.ok ? "OK" : "NG"}\t${r.no}\t${r.label}\t${r.detail}`);
process.exit(failed || results.some((r) => !r.ok) ? 1 : 0);
