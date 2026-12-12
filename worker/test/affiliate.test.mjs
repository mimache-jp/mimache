// 紹介プログラム（affiliate-terms.md「実装の仕様」）
import test from "node:test";
import assert from "node:assert/strict";
import { setup, post, STAGE1 } from "./helpers.mjs";
import { route } from "../src/index.js";
import { answerMenu } from "../src/webhook.js";
import { handleStripeEvent } from "../src/stripe.js";
import { confirmDue, markPaid, payouts, payoutsCsv, affiliateDashboard, SAMPLE_POSTS, GUIDE } from "../src/affiliate.js";
import { deleteUserStatements } from "../src/retention.js";
import { admin } from "../src/admin.js";

const T = 1800000000;
const sub = (id, interval, fp, extra = {}) => ({
  id, object: "subscription", customer: `cus_${id}`, status: "active", trial_end: null,
  default_payment_method: fp ? { id: "pm_1", card: { fingerprint: fp } } : null,
  items: { data: [{ price: { recurring: { interval } }, current_period_end: T }] }, ...extra,
});
function stripeFake(subs) {
  const base = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const m = u.match(/^https:\/\/api\.stripe\.com\/v1\/subscriptions\/([^?]+)/);
    if (m) return subs[m[1]] ? new Response(JSON.stringify(subs[m[1]]), { status: 200 }) : new Response("{}", { status: 404 });
    if (u.startsWith("https://api.stripe.com/v1/checkout/sessions")) return new Response(JSON.stringify({ data: [] }), { status: 200 });
    if (u.startsWith("https://api.stripe.com/v1/charges/")) return new Response(JSON.stringify({ id: "ch_1", customer: "cus_sub_m" }), { status: 200 });
    return base(url, init);
  };
}
const reg = (env, uid, extra = {}) => route(post("/api/register", { idToken: uid, services: ["amazon"], answers: STAGE1, ...extra }), env);
const join = async (env, uid, body = { agree: true }) => {
  const r = await route(post("/api/affiliate", { idToken: uid, ...body }), env);
  return { status: r.status, out: await r.json() };
};
const completed = (id, uid, s) => ({ id, type: "checkout.session.completed", livemode: false, data: { object: { client_reference_id: uid, customer: `cus_${s}`, subscription: s } } });
let invN = 0;
const paid = (s) => ({ id: `evt_inv_${++invN}`, type: "invoice.paid", livemode: false,
  data: { object: { id: `in_${invN}`, customer: `cus_${s}`, amount_paid: 300, parent: { subscription_details: { subscription: s } } } } });
const rewards = async (env) => (await env.DB.prepare("SELECT kind, amount, status FROM affiliate_rewards ORDER BY id").all()).results;
const user = (env, uid) => env.DB.prepare("SELECT * FROM users WHERE user_id = ?").bind(uid).first();

async function referrer(env, uid = "Uaff") {
  await reg(env, uid);
  const { out } = await join(env, uid);
  return out.code;
}

test("参加：18歳以上と規約への同意を確かめて、推測されにくい英数字8文字のコードを1つだけ発行する", async () => {
  const { env } = setup();
  await reg(env, "Uminor", { answers: { ...STAGE1, age_band: "16〜17歳" } });
  let r = await join(env, "Uminor");
  assert.equal(r.status, 403);
  assert.match(r.out.message, /18歳以上/);
  r = await join(env, "Unobody");
  assert.equal(r.status, 403);
  await reg(env, "U1");
  r = await join(env, "U1", { view: true });
  assert.deepEqual(r.out, { joined: false });
  r = await join(env, "U1", {});
  assert.equal(r.status, 400);                                             // 同意なしでは参加しない
  r = await join(env, "U1");
  assert.match(r.out.code, /^[A-HJ-NP-Z2-9]{8}$/);
  assert.match(r.out.link, new RegExp(`\\?ref=${r.out.code}$`));
  assert.equal(r.out.posts.length, 3);
  const again = await join(env, "U1");
  assert.equal(again.out.code, r.out.code);
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM affiliates").first("n"), 1);
});

test("投稿の文例は3つ、どれも広告の表示つきで、禁止語・言い切りがない", () => {
  assert.equal(SAMPLE_POSTS.length, 3);
  for (const p of [...SAMPLE_POSTS, GUIDE]) {
    assert.doesNotMatch(p, /もらえ|稼げ|(?<![取獲習納])得する|必ず受け取|取りこぼし|誰でも|今すぐ|急いで/);
  }
  for (const p of SAMPLE_POSTS) assert.match(p, /^【(PR|広告)】/);
});

test("LINE の「紹介」：未参加なら説明・規約・参加のリンク、参加後はコードとリンク・成果の合計だけ", async () => {
  const { env } = setup();
  await reg(env, "U1");
  let r = await answerMenu(env, "U1", "紹介");
  assert.match(r.messages[0].text, /\/legal\/affiliate\.html/);
  assert.match(r.messages[0].text, /\/affiliate\.html$/);
  const code = (await join(env, "U1")).out.code;
  r = await answerMenu(env, "U1", "紹介");
  assert.match(r.messages[0].text, new RegExp(`紹介コード：${code}`));
  assert.match(r.messages[0].text, /紹介による登録 0件・申込み 0件・確定した報酬の合計 0円/);
  assert.match(r.messages[1].text, /【PR】/);
});

test("登録：紹介コードは最初の1つだけ記録し、自分のコード・知らないコードは記録しない", async () => {
  const { env } = setup();
  const code = await referrer(env);
  const other = await referrer(env, "Uaff2");
  await reg(env, "Uaff", { ref: code });
  assert.equal((await user(env, "Uaff")).ref_code, null);                // 自分のコード
  await reg(env, "U1", { ref: "ZZZZZZZZ" });
  assert.equal((await user(env, "U1")).ref_code, null);                  // 知らないコード
  await reg(env, "U1", { ref: code.toLowerCase() });                     // 手入力の小文字も受け付ける
  assert.equal((await user(env, "U1")).ref_code, code);
  await reg(env, "U1", { ref: other });
  assert.equal((await user(env, "U1")).ref_code, code);                  // 上書きしない
});

test("月払い：1回目の支払いで300円、6回目で700円。再送では二重にしない。紹介者には件数と合計だけ", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  stripeFake({ sub_m: sub("sub_m", "month", "fp_card_1") });
  const code = await referrer(env);
  await reg(env, "U1", { ref: code });
  await handleStripeEvent(env, completed("evt_c1", "U1", "sub_m"));
  assert.equal((await user(env, "U1")).ref_sub, "sub_m");
  assert.match((await user(env, "U1")).pay_fp, /^[0-9a-f]{64}$/);       // カードの識別子そのものは持たない
  const first = paid("sub_m");
  await handleStripeEvent(env, first);
  await handleStripeEvent(env, first);                                   // 再送
  assert.deepEqual(await rewards(env), [{ kind: "m1", amount: 300, status: "confirmed" }]);
  for (let i = 0; i < 5; i++) await handleStripeEvent(env, paid("sub_m"));
  assert.deepEqual((await rewards(env)).map((r) => [r.kind, r.amount]), [["m1", 300], ["m6", 700]]);
  for (let i = 0; i < 3; i++) await handleStripeEvent(env, paid("sub_m"));
  assert.equal((await rewards(env)).length, 2);                          // 7回目以降はなし
  const r = await answerMenu(env, "Uaff", "紹介");
  assert.match(r.messages[0].text, /紹介による登録 1件・申込み 1件・確定した報酬の合計 1,000円/);
  assert.doesNotMatch(r.messages[0].text, /U1/);
});

test("支払いが申込み完了の知らせより先に届いても、1回目の報酬を取りこぼさない", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  stripeFake({ sub_m: sub("sub_m", "month", "fp_card_1") });
  const code = await referrer(env);
  await reg(env, "U1", { ref: code });
  await env.DB.prepare("UPDATE users SET stripe_customer = 'cus_sub_m' WHERE user_id = 'U1'").run();
  await handleStripeEvent(env, paid("sub_m"));
  await handleStripeEvent(env, completed("evt_c1", "U1", "sub_m"));
  assert.deepEqual(await rewards(env), [{ kind: "m1", amount: 300, status: "confirmed" }]);
});

test("年払い：30日たって解約・返金がなければ1,500円、2年目の更新で300円。30日以内の返金・解約は取り消し", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  stripeFake({ sub_a: sub("sub_a", "year", "fp_a"), sub_b: sub("sub_b", "year", "fp_b") });
  const code = await referrer(env);
  await reg(env, "U1", { ref: code });
  await reg(env, "U2", { ref: code });
  await handleStripeEvent(env, completed("evt_a", "U1", "sub_a"));
  await handleStripeEvent(env, completed("evt_b", "U2", "sub_b"));
  await handleStripeEvent(env, paid("sub_a"));
  await handleStripeEvent(env, paid("sub_b"));
  assert.deepEqual((await rewards(env)).map((r) => r.status), ["pending", "pending"]);
  await confirmDue(env, new Date(Date.now() + 29 * 864e5));
  assert.deepEqual((await rewards(env)).map((r) => r.status), ["pending", "pending"]);
  await env.DB.prepare("UPDATE users SET cancel_at_period_end = 1 WHERE user_id = 'U2'").run();     // U2 は解約の手続き済み
  await confirmDue(env, new Date(Date.now() + 31 * 864e5));
  assert.deepEqual((await rewards(env)).map((r) => [r.kind, r.status]), [["a1", "confirmed"], ["a1", "void"]]);
  await handleStripeEvent(env, paid("sub_a"));                                                      // 2年目の更新
  assert.deepEqual((await rewards(env)).filter((r) => r.status === "confirmed").map((r) => [r.kind, r.amount]), [["a1", 1500], ["a2", 300]]);
});

test("対象外：自己紹介（同じカード）、同じカードの2件目、90日を過ぎた申込み", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  stripeFake({ s_aff: sub("s_aff", "month", "fp_self"), s1: sub("s1", "month", "fp_self"), s2: sub("s2", "month", "fp_x"),
    s3: sub("s3", "month", "fp_x"), s4: sub("s4", "month", "fp_y") });
  const code = await referrer(env);
  await handleStripeEvent(env, completed("e0", "Uaff", "s_aff"));                 // 紹介者本人も申し込んでいる
  for (const u of ["U1", "U2", "U3", "U4"]) await reg(env, u, { ref: code });
  await handleStripeEvent(env, completed("e1", "U1", "s1"));                       // 紹介者と同じカード
  await handleStripeEvent(env, completed("e2", "U2", "s2"));
  await handleStripeEvent(env, completed("e3", "U3", "s3"));                       // U2 と同じカード（2件目）
  await env.DB.prepare("UPDATE users SET ref_at = ? WHERE user_id = 'U4'").bind(new Date(Date.now() - 91 * 864e5).toISOString()).run();
  await handleStripeEvent(env, completed("e4", "U4", "s4"));
  const subs = Object.fromEntries((await env.DB.prepare("SELECT user_id, ref_sub FROM users WHERE user_id LIKE 'U_'").all()).results.map((r) => [r.user_id, r.ref_sub]));
  assert.deepEqual(subs, { U1: "excluded:self", U2: "s2", U3: "excluded:samecard", U4: "excluded:expired" });
  for (const s of ["s1", "s2", "s3", "s4"]) await handleStripeEvent(env, paid(s));
  assert.deepEqual((await rewards(env)).map((r) => r.kind), ["m1"]);              // U2 の分だけ
});

test("確定後の返金・チャージバックは、次回以降の報酬から差し引く（同じ報酬は1回だけ）", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  stripeFake({ sub_m: sub("sub_m", "month", "fp_1") });
  const code = await referrer(env);
  await reg(env, "U1", { ref: code });
  await handleStripeEvent(env, completed("evt_c", "U1", "sub_m"));
  await handleStripeEvent(env, paid("sub_m"));
  const refund = { id: "evt_r", type: "charge.refunded", livemode: false, data: { object: { id: "ch_1", customer: "cus_sub_m", amount_refunded: 300 } } };
  await handleStripeEvent(env, refund);
  await handleStripeEvent(env, { ...refund, id: "evt_r2" });
  await handleStripeEvent(env, { id: "evt_d", type: "charge.dispute.created", livemode: false, data: { object: { id: "dp_1", charge: "ch_1", amount: 300 } } });
  assert.deepEqual((await rewards(env)).map((r) => [r.kind, r.amount]), [["m1", 300], ["back-m1", -300]]);
});

test("支払い一覧：月末締め・翌々月15日払い・1,000円未満は繰り越し。CSV はコードと金額だけ", async () => {
  const { env } = setup();
  await env.DB.prepare("INSERT INTO affiliates (user_id, code, joined_at) VALUES ('Ua', 'AAAA2222', '2027-01-01')").run();
  const add = (kind, amount, at) => env.DB.prepare(
    "INSERT INTO affiliate_rewards (code, referred, kind, amount, status, due_at, confirmed_at, created_at) VALUES ('AAAA2222', ?, ?, ?, 'confirmed', ?, ?, ?)"
  ).bind(`R${kind}${at}`, kind, amount, at, at, at).run();
  await add("m1", 300, "2027-01-10T00:00:00Z");
  await add("m1", 300, "2027-01-20T00:00:00Z");
  await add("a1", 1500, "2027-02-05T00:00:00Z");
  await add("back-m1", -300, "2027-03-03T00:00:00Z");
  assert.deepEqual(await payouts(env, "2027-02"), []);                                       // 1月分は3月15日まで払わない
  assert.deepEqual(await payouts(env, "2027-03"), [{ code: "AAAA2222", pay: 0, carry: 600, paidTotal: 0 }]);   // 600円は繰り越し
  assert.deepEqual(await payouts(env, "2027-04"), [{ code: "AAAA2222", pay: 2100, carry: 0, paidTotal: 0 }]);     // まだ支払い済みの記録はない
  // 4月分を「支払い済み」と記録していなければ、5月の一覧にそのまま残る（記録で決める）
  assert.deepEqual(await payouts(env, "2027-05"), [{ code: "AAAA2222", pay: 1800, carry: 0, paidTotal: 0 }]);
  assert.deepEqual(await markPaid(env, "AAAA2222", "2027-04", true, new Date("2027-04-15T03:00:00Z")), { ok: true, amount: 2100 });
  assert.deepEqual(await payouts(env, "2027-05"), [{ code: "AAAA2222", pay: 0, carry: -300, paidTotal: 2100 }]); // 差し引きは次回へ
  assert.equal((await affiliateDashboard(env)).unpaid, 1800 - 2100);                          // 未払い＝確定の合計 − 支払い済みの記録
  assert.deepEqual(await markPaid(env, "AAAA2222", "2027-04", false), { ok: true });          // 取り消し
  assert.equal((await affiliateDashboard(env)).paidOut, 0);
  assert.equal((await markPaid(env, "bad", "2027-04", true)).ok, false);
  const csv = payoutsCsv("2027-04", await payouts(env, "2027-04"));
  assert.equal(csv, "﻿支払い月,紹介コード,支払い額,繰越額\r\n2027-04-15,AAAA2222,2100,0\r\n");
  assert.doesNotMatch(csv, /Ua|口座|氏名/);
});

test("ダッシュボードと運営者用 CSV、データ削除では紹介の記録から LINE ユーザーIDを外す", async () => {
  const { env } = setup({ env: { STRIPE_TEST_SECRET_KEY: "sk_test_abc" } });
  stripeFake({ sub_m: sub("sub_m", "month", "fp_1") });
  const code = await referrer(env);
  await reg(env, "U1", { ref: code });
  await reg(env, "U2", { ref: code });
  await handleStripeEvent(env, completed("evt_c", "U1", "sub_m"));
  await handleStripeEvent(env, paid("sub_m"));
  const d = await affiliateDashboard(env);
  assert.equal(d.members, 1);
  assert.equal(d.signups, 2);
  assert.equal(d.paid, 1);
  assert.equal(d.retention, 100);
  assert.equal(d.confirmed, 300);
  assert.equal(d.unpaid, 300);
  const res = await admin(new Request("https://w/admin/affiliate.csv?exp=1&sig=x"), env);
  assert.equal(res.status, 404);                                          // 署名なしでは出さない
  await env.DB.batch(deleteUserStatements(env, "U1"));
  await env.DB.batch(deleteUserStatements(env, "Uaff"));
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM affiliate_rewards WHERE referred = 'U1'").first("n"), 0);
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM affiliates WHERE user_id = 'Uaff'").first("n"), 0);
  assert.equal(await env.DB.prepare("SELECT SUM(amount) y FROM affiliate_rewards").first("y"), 300);     // 金額の記録は残る
});

test("ダッシュボードの「支払い済み」のチェックは署名つきの URL からだけ記録する", async () => {
  const { env } = setup({ env: { DELIVER_TOKEN: "t0ken" } });
  await env.DB.prepare("INSERT INTO affiliates (user_id, code, joined_at) VALUES ('Ua', 'BBBB3333', '2027-01-01')").run();
  await env.DB.prepare("INSERT INTO affiliate_rewards (code, referred, kind, amount, status, due_at, confirmed_at, created_at) VALUES ('BBBB3333', 'R1', 'a1', 1500, 'confirmed', ?, ?, ?)")
    .bind("2027-01-05T00:00:00Z", "2027-01-05T00:00:00Z", "2027-01-05T00:00:00Z").run();
  const { signAdmin } = await import("../src/admin.js");
  const body = () => new URLSearchParams({ code: "BBBB3333", month: "2027-03", paid: "1" });
  const post = (qs) => route(new Request(`https://w/admin/affiliate/paid?${qs}`, { method: "POST", body: body() }), env);
  assert.equal((await post("exp=1&sig=x")).status, 404);
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM affiliate_payouts").first("n"), 0);
  const res = await post(await signAdmin(env));
  assert.equal(res.status, 303);
  assert.match(res.headers.get("location"), /pay_month=2027-03#affiliate/);
  assert.deepEqual({ ...(await env.DB.prepare("SELECT code, month, amount FROM affiliate_payouts").first()) }, { code: "BBBB3333", month: "2027-03", amount: 1500 });
  const page = await (await admin(new Request(`https://w/admin?${await signAdmin(env)}&pay_month=2027-03`), env)).text();
  assert.match(page, /BBBB3333/);
  assert.match(page, /checked/);
});
