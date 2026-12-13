// 公開前の点検（Actions の preflight・go-live から）。本番（live）の Stripe と Worker を確かめる。利用者には何も送らない
// 1. 本番の Checkout Session を1つ作ってすぐ無効にする（規約への同意 consent_collection が付くこと。規約URLが未設定なら分かるように）
// 2. 本番の解約画面（ポータル）のセッションが作れること（点検用の顧客を作り、終わったら消す）
// 3. Webhook の署名キー：Worker が持っているキーと、GitHub Secrets のキー（本番の stripe-setup が入れたもの）が同じこと、
//    本番の Webhook の宛先が Worker で、必要なイベントが有効なこと、最近の本番のイベントが届いていること
// 4. 価格ID・無料期間・料金が、config/public.json と利用規約（tools/legal/terms.md 第4条）と合っていること
// 5. DRY_RUN を "0" にしたときに送られるものの件数（Worker の /api/launch-audit）
// 結果は件数と合否だけを出す（鍵や利用者の ID は出さない）。ひとつでも落ちたら終了コード 1
import { readFileSync, writeFileSync } from "node:fs";
import { createHmac } from "node:crypto";
import { sessionParams, TRIAL_DAYS } from "../worker/src/checkout.js";
import { portalParams } from "../worker/src/portal.js";
import { STRIPE_API_VERSION } from "../worker/src/stripe.js";

const KEY = process.env.STRIPE_SECRET_KEY || "";
const HOOK_SECRET = process.env.STRIPE_WEBHOOK_SECRET || "";
const DELIVER = process.env.DELIVER_TOKEN || "";
const conf = JSON.parse(readFileSync(new URL("../config/public.json", import.meta.url), "utf8"));
const terms = readFileSync(new URL("../tools/legal/terms.md", import.meta.url), "utf8");
const results = [];
const ok = (name, pass, detail = "") => { results.push({ name, pass: !!pass, detail }); console.log(`${pass ? "○" : "×"} ${name}${detail ? `：${detail}` : ""}`); };

function form(obj) {
  const out = new URLSearchParams();
  for (const [k, v] of Object.entries(obj || {})) if (v !== undefined && v !== null) out.append(k, String(v));
  return out;
}
async function stripe(method, path, params) {
  let url = `https://api.stripe.com/v1${path}`;
  const init = { method, headers: { authorization: `Bearer ${KEY}`, "stripe-version": STRIPE_API_VERSION } };
  if (params && method === "GET") url += `?${form(params)}`;
  else if (params) { init.body = form(params); init.headers["content-type"] = "application/x-www-form-urlencoded"; }
  const r = await fetch(url, init);
  const body = await r.json().catch(() => ({}));
  return { ok: r.ok, status: r.status, body };
}
const errText = (r) => ((r.body && r.body.error && r.body.error.message) || `HTTP ${r.status}`).slice(0, 200);

async function main() {
  ok("本番の鍵（STRIPE_SECRET_KEY が sk_live_／rk_live_）", /^(sk|rk)_live_/.test(KEY));
  ok("config の active が live", conf.stripe && conf.stripe.active === "live");
  const live = (conf.stripe && conf.stripe.live) || {};
  if (!/^(sk|rk)_live_/.test(KEY)) return;

  // 4. 価格・無料期間・料金
  const want = { monthly: [live.price_monthly, conf.price.monthly, "month"], annual: [live.price_annual, conf.price.annual, "year"] };
  for (const [cyc, [id, yen, interval]] of Object.entries(want)) {
    const r = await stripe("GET", `/prices/${encodeURIComponent(id || "none")}`);
    const p = r.body || {};
    ok(`価格（${cyc === "monthly" ? "月払い" : "年払い"}）が本番にあり、有効`, r.ok && p.livemode === true && p.active === true, r.ok ? "" : errText(r));
    if (r.ok) {
      ok(`価格（${cyc === "monthly" ? "月払い" : "年払い"}）の金額・周期が config と合う`, p.unit_amount === yen && p.currency === "jpy" && p.recurring && p.recurring.interval === interval,
        `${p.unit_amount}${p.currency}／${p.recurring && p.recurring.interval}（config：${yen}円／${interval}）`);
      ok(`価格（${cyc === "monthly" ? "月払い" : "年払い"}）が税込`, p.tax_behavior !== "exclusive", `tax_behavior=${p.tax_behavior}`);
    }
  }
  ok("無料期間（Checkout の日数）が config と合う", TRIAL_DAYS === conf.price.trial_days, `${TRIAL_DAYS}日／config ${conf.price.trial_days}日`);
  const fmt = (n) => n.toLocaleString("en-US");
  ok("利用規約 第4条の料金・無料期間が config と合う",
    terms.includes(`月額${fmt(conf.price.monthly)}円（税込）`) && terms.includes(`年額${fmt(conf.price.annual)}円（税込）`) && terms.includes(`${conf.price.trial_days}日間の無料期間`));

  // 1. Checkout Session（作ってすぐ無効にする）
  const params = sessionParams({ uid: "preflight", plan: "monthly", trial: true, mode: "live", price: live.price_monthly });
  ok("申込画面に規約への同意（consent_collection）を付ける", params["consent_collection[terms_of_service]"] === "required");
  const cs = await stripe("POST", "/checkout/sessions", { ...params, "metadata[preflight]": "1" });
  if (cs.ok) {
    ok("本番の Checkout Session を作れる", cs.body.livemode === true, cs.body.consent_collection ? `consent=${cs.body.consent_collection.terms_of_service}` : "");
    ok("Checkout Session に規約への同意が付いている", cs.body.consent_collection && cs.body.consent_collection.terms_of_service === "required");
    const ex = await stripe("POST", `/checkout/sessions/${cs.body.id}/expire`);
    ok("作った Checkout Session を無効にした", ex.ok && ex.body.status === "expired", ex.ok ? "" : errText(ex));
  } else {
    const msg = errText(cs);
    const tos = /terms of service|利用規約/i.test(msg);
    ok("本番の Checkout Session を作れる", false, tos ? `Stripe に利用規約のURLが未設定です（Stripe → 設定 → 公開情報 → 利用規約に ${conf.worker_url}/legal/terms.html を入れる）：${msg}` : msg);
  }

  // 2. ポータル（点検用の顧客を作り、終わったら消す）
  const cu = await stripe("POST", "/customers", { description: "みまチェ preflight（すぐ消す）", "metadata[preflight]": "1" });
  if (cu.ok) {
    const ps = await stripe("POST", "/billing_portal/sessions", portalParams(cu.body.id, live.portal_configuration));
    ok("本番の解約画面（ポータル）のセッションを作れる", ps.ok && ps.body.livemode === true && !!ps.body.url, ps.ok ? `設定 ${live.portal_configuration ? "あり" : "なし"}` : errText(ps));
    const del = await stripe("DELETE", `/customers/${cu.body.id}`);
    ok("点検用の顧客を消した", del.ok && del.body.deleted === true);
  } else {
    ok("本番の解約画面（ポータル）のセッションを作れる", false, `点検用の顧客を作れない：${errText(cu)}`);
  }

  // 3. Webhook
  const hooks = await stripe("GET", "/webhook_endpoints", { limit: 100 });
  const mine = hooks.ok ? (hooks.body.data || []).filter((h) => (h.url || "").startsWith(conf.worker_url)) : [];
  const need = ["checkout.session.completed", "customer.subscription.updated", "customer.subscription.deleted", "invoice.paid", "charge.refunded", "charge.dispute.created"];
  const h = mine[0];
  ok("本番の Webhook の宛先が Worker", mine.length === 1 && h.livemode === true && h.status === "enabled", hooks.ok ? `${mine.length}件` : errText(hooks));
  if (h) ok("本番の Webhook で必要な通知が有効", need.every((e) => (h.enabled_events || []).includes(e) || (h.enabled_events || []).includes("*")), need.filter((e) => !(h.enabled_events || []).includes(e)).join("・"));
  if (HOOK_SECRET) {
    // GitHub Secrets のキー（本番の stripe-setup が作ったもの）で署名した点検用の通知を Worker に送る。
    // Worker が受け付ければ、Worker のキーと同じ。点検用の通知は何も変えない（知らない種類は読み飛ばす）
    const body = JSON.stringify({ id: `evt_preflight_${Date.now()}`, type: "preflight.ping", livemode: true, data: { object: {} } });
    const t = Math.floor(Date.now() / 1000);
    const sig = createHmac("sha256", HOOK_SECRET).update(`${t}.${body}`).digest("hex");
    const r = await fetch(`${conf.worker_url}/stripe/webhook`, { method: "POST", headers: { "content-type": "application/json", "stripe-signature": `t=${t},v1=${sig}` }, body });
    ok("Worker の Webhook の署名キーが、本番の stripe-setup が入れたキーと同じ", r.status === 200, `HTTP ${r.status}`);
  } else {
    ok("Worker の Webhook の署名キーを確かめる", false, "GitHub Secrets に STRIPE_WEBHOOK_SECRET がない（stripe-setup を本番で動かす）");
  }
  // 最近の本番のイベントのうち、届いていないもの（1時間より前で pending_webhooks > 0）があれば、キーが違う・Worker が落ちている
  const evs = await stripe("GET", "/events", { limit: 30, "types[]": need[0] });
  const stuck = evs.ok ? (evs.body.data || []).filter((e) => e.pending_webhooks > 0 && Date.now() / 1000 - e.created > 3600).length : 0;
  ok("本番の通知で、Worker に届いていないものがない", evs.ok && stuck === 0, evs.ok ? `届いていない ${stuck}件` : errText(evs));

  // 5. DRY_RUN を 0 にしたときに送られるもの
  if (DELIVER) {
    const r = await fetch(`${conf.worker_url}/api/launch-audit`, { method: "POST", headers: { authorization: `Bearer ${DELIVER}` } });
    const a = await r.json().catch(() => null);
    ok("公開の瞬間に送られるものを数えた", r.ok && a, r.ok ? "" : `HTTP ${r.status}`);
    if (a) writeFileSync(process.env.AUDIT_OUT || "launch-audit.json", JSON.stringify(a, null, 1));
  }
}

const webhookPath = () => {
  const src = readFileSync(new URL("../worker/src/index.js", import.meta.url), "utf8");
  return src.includes('"/stripe/webhook"');
};

try {
  if (!webhookPath()) console.log("（注意）Worker の Webhook の道筋が /stripe/webhook ではありません");
  await main();
} catch (e) {
  ok("点検の途中で止まった", false, String(e).slice(0, 200));
}
writeFileSync(process.env.PREFLIGHT_OUT || "preflight.json", JSON.stringify(results, null, 1));
const failed = results.filter((r) => !r.pass);
console.log(failed.length ? `\n× 通らなかった点検：${failed.length}件` : "\n○ すべての点検を通りました");
process.exit(failed.length ? 1 : 0);
