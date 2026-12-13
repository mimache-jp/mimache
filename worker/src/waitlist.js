// みまもりプランの開始待ち（Stripe の本番審査が終わる前に、無料版だけ先に公開するとき）
// - 本番の価格ID が config/public.json に入り、active が live になるまで（stripe-setup（本番）が成功するまで）は、
//   申し込みのボタンを「開始したら知らせてもらう」に置き換える（トップ・/plan.html・LIFF・「プラン」への返信・有料の案内）
// - 押した人の LINE ユーザーIDだけを D1 に記録する（ほかの情報は持たない。データの削除で消える）
// - 本番が使えるようになったら、押した人にだけ開始のお知らせを1回送る（DRY_RUN が "0" のときだけ。every10 から）
import { config } from "./config.js";
import { json, logEvent, nowIso, verifyIdToken } from "./util.js";
import { lineCall, liveDelivery } from "./line.js";
import { currentPlan, monthUsage, paidReserve } from "./outbox.js";
import { recordDelivery } from "./deliver.js";
import { planPageUrl, WAIT_LABEL } from "./plans.js";
import { survey } from "./survey.js";

export { WAIT_LABEL };
export const WAIT_DONE = "みまもりプランの開始時にLINEでお知らせします。";
export const LAUNCH_TEXT = "みまもりプランの受付を開始しました。初めての方は14日間無料です";

// 本番の申し込みを受け付けられるか（本番キーが登録され、stripe-setup（本番）が成功して価格IDが入っている）
export const paidOpen = (c = config) => {
  const s = c.stripe || {};
  return s.active === "live" && !!(s.live && s.live.price_monthly && s.live.price_annual);
};

// 記録する。返事の文を返す（成人で、まだ有料でない、登録済みの人だけ）
export async function joinWaitlist(env, uid) {
  const u = await env.DB.prepare("SELECT plan, age_band FROM users WHERE user_id = ?").bind(uid).first();
  if (!u) return { status: 403, message: "先に LINE で友だち追加と登録をしてください。" };
  if (u.age_band === survey.minor || u.age_band === survey.underage) return { status: 403, message: "みまもりプランは18歳以上の方が対象です。" };
  if (u.plan === "paid") return { status: 409, message: "すでにみまもりプランをお申し込み済みです。" };
  if (paidOpen()) return { status: 200, open: true, message: "みまもりプランの受付を開始しています。メニューの「プラン」からお申し込みいただけます。" };
  await env.DB.prepare("INSERT OR IGNORE INTO waitlist (user_id, created_at) VALUES (?, ?)").bind(uid, nowIso()).run();
  await logEvent(env, uid, "waitlist_join", {});
  return { status: 200, ok: true, message: WAIT_DONE };
}

// POST /api/waitlist（LIFF の「開始したら知らせてもらう」）
export async function waitlistApi(req, env) {
  const b = await req.json().catch(() => ({}));
  const uid = await verifyIdToken(env, b.idToken);
  if (!uid) return json({ error: "invalid token" }, 401);
  const r = await joinWaitlist(env, uid);
  return json({ ok: !!r.ok, open: !!r.open, message: r.message }, r.status);
}

// 開始のお知らせ（押した人にだけ1回）。送った人数を返す
export async function launchWaitlist(env, now = new Date()) {
  if (!paidOpen() || !liveDelivery(env)) return 0;
  const rows = (await env.DB.prepare(
    "SELECT w.user_id FROM waitlist w JOIN users u ON u.user_id = w.user_id WHERE w.notified_at IS NULL AND u.blocked = 0 AND u.plan != 'paid' LIMIT 500",
  ).all()).results.map((r) => r.user_id);
  if (!rows.length) return 0;
  // 今月の残りの通数（有料の人の取り置きを除く）の中だけで送る。残りは次の回（10分ごと・翌月）に回す
  const plan = currentPlan();
  const room = plan.quota - (await monthUsage(env)).total - (await paidReserve(env)).left;
  if (room <= 0) return 0;
  rows.splice(room);
  const message = {
    type: "template", altText: `${LAUNCH_TEXT}\n申し込みの画面：${planPageUrl()}`,
    template: { type: "buttons", text: LAUNCH_TEXT, actions: [{ type: "uri", label: "申し込みの画面を見る", uri: planPageUrl() }] },
  };
  let sent = 0;
  for (let i = 0; i < rows.length; i += 500) {
    const to = rows.slice(i, i + 500);
    // 先に「送った」にしてから送る（途中で止まっても2回は送らない）
    await env.DB.batch(to.map((uid) => env.DB.prepare("UPDATE waitlist SET notified_at = ? WHERE user_id = ? AND notified_at IS NULL").bind(now.toISOString(), uid)));
    const res = await lineCall(env, "/message/multicast", { to, messages: [message] });
    if (res && res.ok) sent += to.length;
  }
  if (sent) await recordDelivery(env, { kind: "waitlist_launch", priority: 2, free_users: sent, messages: sent });
  return sent;
}
