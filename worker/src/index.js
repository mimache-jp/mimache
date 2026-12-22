// みまチェ Worker（Cloudflare Workers 無料枠）
// - LINEのWebhook（友だち追加・ブロック・ボタン）… 返事は Reply API なので通数に入らない
// - LIFFの登録フォームの受け口（サービスの登録・アンケート）
// - Stripeの通知（プランの切り替え・紹介報酬の確定）
// - GitHub Actions からの配信依頼（登録サービスとプランで出し分け）
import { waitlistApi } from "./waitlist.js";
import { json, timingSafeEqual } from "./util.js";
import { lineWebhook } from "./webhook.js";
import { me, pageEvent, register, stage2 } from "./register.js";
import { stripeWebhook } from "./stripe.js";
import { createCheckout, planStatus } from "./checkout.js";
import { accountInfo, createPortal } from "./portal.js";
import { broadcast, correctIncident, deliver, notifyOperator, pastReport } from "./deliver.js";
import { stats } from "./stats.js";
import { statusPreview } from "./status.js";
import { survey } from "./survey.js";
import { configJson, servicesJson } from "./public.js";
import { plansJson } from "./plans.js";
import { health } from "./health.js";
import { admin, adminPost } from "./admin.js";
import { affiliateJoin } from "./affiliate.js";
import { publicNotice, setShutdown } from "./shutdown.js";
import { getState, heartbeat, putArchive, putState, serveArchive } from "./pipeline.js";
import { getStops, postStops } from "./stops.js";
import { openCount, postSns, snsSource } from "./sns.js";
import { queueSns, snsAlertRoute, snsPlan, snsResult } from "./snspost.js";
import { xAuthorize, xCallback, xCheck, xPost } from "./xauth.js";
import { candidateResult, candidatesList } from "./candidates.js";
import { doneReview, listReviews, putReview, reviewEdit } from "./reviews.js";
import { countingDB, flushUsage } from "./usage.js";
import { scheduled } from "./cron.js";
import { testCleanup } from "./testcleanup.js";
import { launchAudit } from "./launch.js";
import { ackAlertLeads, receiveAlerts, takeAlertLeads } from "./alerts.js";
import { sitemap } from "./sitemap.js";

function authorized(req, env) {
  const got = req.headers.get("authorization") || "";
  return !!env.DELIVER_TOKEN && timingSafeEqual(got, `Bearer ${env.DELIVER_TOKEN}`);
}

// 公開ページ・LIFF（docs/）は静的アセットとして Worker から配信する。ここに来るのはファイルが無いパスだけ
export async function route(req, env, ctx) {
  const p = new URL(req.url).pathname;
  if (req.method === "GET" && p === "/services.json") return servicesJson(env);
  if (req.method === "GET" && p === "/config.json") return configJson();
  if (req.method === "GET" && p === "/plans.json") return plansJson();
  if (req.method === "GET" && p === "/health") return health(env);
  if (req.method === "GET" && p === "/sitemap.xml") return sitemap(env);
  if (req.method === "GET" && p === "/x/authorize") return xAuthorize(req, env);   // 運営者だけ（署名つき・10分）
  if (req.method === "GET" && p === "/x/callback") return xCallback(req, env);
  if (req.method === "GET" && (p === "/admin" || p.startsWith("/admin/"))) return admin(req, env);
  if (req.method === "POST" && p === "/admin/affiliate/paid") return adminPost(req, env);
  if (req.method === "POST" && p === "/line/webhook") return lineWebhook(req, env, ctx);
  if (req.method === "POST" && p === "/stripe/webhook") return stripeWebhook(req, env);
  if (req.method === "POST" && p === "/api/me") return me(req, env);
  if (req.method === "POST" && p === "/api/register") return register(req, env);
  if (req.method === "POST" && p === "/api/survey") return stage2(req, env);
  if (req.method === "POST" && p === "/api/event") return pageEvent(req, env);
  if (req.method === "POST" && p === "/api/plan") return planStatus(req, env);
  if (req.method === "POST" && p === "/api/waitlist") return waitlistApi(req, env);
  if (req.method === "POST" && p === "/api/checkout") return createCheckout(req, env);
  if (req.method === "POST" && p === "/api/portal") return createPortal(req, env);
  if (req.method === "POST" && p === "/api/account") return accountInfo(req, env);
  if (req.method === "POST" && p === "/api/affiliate") return affiliateJoin(req, env);
  if (req.method === "POST" && p === "/api/review-edit") return reviewEdit(req, env);   // LIFF（運営者だけ。ID トークンと1回だけの合図で確かめる）
  if (req.method === "GET" && p === "/survey.json") return json(survey, 200, { "cache-control": "max-age=300" });
  if (req.method === "GET" && p === "/notice.json") return publicNotice(env);
  if (req.method === "GET" && p === "/open-count.json") return openCount(env);
  if (req.method === "GET" && (p === "/incidents" || p.startsWith("/incidents/"))) {
    const page = await serveArchive(p, env);
    if (page) return page;
  }
  if (req.method === "POST" && p === "/inbox/alerts") return receiveAlerts(req, env);   // 運営用 Gmail の Apps Script（Google の ID トークンで確かめる）
  if (p.startsWith("/api/") && !authorized(req, env)) return json({ error: "unauthorized" }, 401);
  if (req.method === "GET" && p === "/api/alert-leads") return takeAlertLeads(env);
  if (req.method === "POST" && p === "/api/alert-leads/ack") return ackAlertLeads(req, env);
  if (req.method === "POST" && p === "/api/deliver") return deliver(req, env);
  if (req.method === "POST" && p === "/api/notify-operator") return notifyOperator(req, env);
  if (req.method === "POST" && p === "/api/broadcast") return broadcast(req, env);
  if (req.method === "POST" && p === "/api/correct") return correctIncident(req, env);
  if (req.method === "POST" && p === "/api/past-report") return pastReport(req, env);
  if (req.method === "POST" && p === "/api/shutdown") return setShutdown(req, env);
  if (p.startsWith("/api/state/")) {
    const name = decodeURIComponent(p.slice("/api/state/".length));
    if (req.method === "GET") return getState(env, name);
    if (req.method === "PUT") return putState(req, env, name);
  }
  if (req.method === "POST" && p === "/api/archive") return putArchive(req, env);
  if (req.method === "POST" && p === "/api/heartbeat") return heartbeat(req, env);
  if (req.method === "POST" && p === "/api/stops") return postStops(req, env);
  if (req.method === "GET" && p === "/api/stops") return getStops(env);
  if (req.method === "GET" && p === "/api/sns/source") return snsSource(env);
  if (req.method === "POST" && p === "/api/sns") return postSns(req, env);
  if (req.method === "POST" && p === "/api/sns/queue") return queueSns(req, env);
  if (req.method === "GET" && p === "/api/sns/plan") return snsPlan(env);
  if (req.method === "POST" && p === "/api/sns/result") return snsResult(req, env);
  if (req.method === "POST" && p === "/api/sns/alert") return snsAlertRoute(req, env);
  if (req.method === "POST" && p === "/api/sns/x-post") return xPost(req, env);
  if (req.method === "GET" && p === "/api/sns/x-check") return xCheck(env);
  if (req.method === "GET" && p === "/api/candidates") return candidatesList(env);
  if (req.method === "POST" && p === "/api/candidates") return candidateResult(req, env);
  if (req.method === "GET" && p === "/api/stats") return stats(env);
  if (req.method === "POST" && p === "/api/status-preview") return statusPreview(req, env);
  if (req.method === "POST" && p === "/api/reviews") return putReview(req, env);
  if (req.method === "GET" && p === "/api/reviews") return listReviews(env);
  if (req.method === "POST" && p === "/api/reviews/done") return doneReview(req, env);
  if (req.method === "POST" && p === "/api/test-cleanup") return testCleanup(env, { execute: (await req.json().catch(() => ({}))).execute === true });
  if (req.method === "POST" && p === "/api/launch-audit") return json(await launchAudit(env));
  return json({ error: "not found" }, 404);
}

// D1 の使用量を数えてから本体を動かす
function counted(env) {
  const counter = { read: 0, written: 0, size: 0 };
  return [{ ...env, DB: countingDB(env.DB, counter) }, () => flushUsage(env.DB, counter).catch((e) => console.error(e))];
}

export default {
  async fetch(req, env, ctx) {
    const [e2, flush] = counted(env);
    try {
      return await route(req, e2, ctx);
    } catch (e) {
      console.error(e);
      return json({ error: "internal" }, 500);
    } finally {
      ctx.waitUntil(flush());
    }
  },
  async scheduled(event, env, ctx) {
    const [e2, flush] = counted(env);
    try {
      await scheduled(event, e2, ctx);
    } finally {
      ctx.waitUntil(flush());
    }
  },
};
