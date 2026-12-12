// みまチェ Worker（Cloudflare Workers 無料枠）
// - LINEのWebhook（友だち追加・ブロック・ボタン）… 返事は Reply API なので通数に入らない
// - LIFFの登録フォームの受け口（サービスの登録・アンケート）
// - Stripeの通知（プランの切り替え・紹介報酬の確定）
// - GitHub Actions からの配信依頼（登録サービスとプランで出し分け）
import { json, timingSafeEqual } from "./util.js";
import { lineWebhook } from "./webhook.js";
import { me, pageEvent, register, stage2 } from "./register.js";
import { stripeWebhook } from "./stripe.js";
import { deliver, notifyOperator } from "./deliver.js";
import { stats } from "./stats.js";
import { survey } from "./survey.js";
import { countingDB, flushUsage } from "./usage.js";
import { scheduled } from "./cron.js";

function authorized(req, env) {
  const got = req.headers.get("authorization") || "";
  return !!env.DELIVER_TOKEN && timingSafeEqual(got, `Bearer ${env.DELIVER_TOKEN}`);
}

// GitHub Pages のフォームからの呼び出し（A4 で同じオリジンにしたら消す）
const PUBLIC_API = ["/api/me", "/api/register", "/api/survey", "/api/event", "/survey.json"];
function cors(env, res) {
  const h = new Headers(res.headers);
  h.set("access-control-allow-origin", env.LIFF_ORIGIN || "");
  h.set("access-control-allow-methods", "GET, POST, OPTIONS");
  h.set("access-control-allow-headers", "content-type");
  return new Response(res.body, { status: res.status, headers: h });
}

export async function route(req, env, ctx) {
  const url = new URL(req.url);
  const p = url.pathname;
  if (PUBLIC_API.includes(p)) {
    if (req.method === "OPTIONS") return cors(env, new Response(null, { status: 204 }));
    return cors(env, await routeInner(req, env, ctx, p));
  }
  return routeInner(req, env, ctx, p);
}

async function routeInner(req, env, ctx, p) {
  if (req.method === "POST" && p === "/line/webhook") return lineWebhook(req, env, ctx);
  if (req.method === "POST" && p === "/stripe/webhook") return stripeWebhook(req, env);
  if (req.method === "POST" && p === "/api/me") return me(req, env);
  if (req.method === "POST" && p === "/api/register") return register(req, env);
  if (req.method === "POST" && p === "/api/survey") return stage2(req, env);
  if (req.method === "POST" && p === "/api/event") return pageEvent(req, env);
  if (req.method === "GET" && p === "/survey.json") return json(survey, 200, { "cache-control": "max-age=300" });
  if (p.startsWith("/api/") && !authorized(req, env)) return json({ error: "unauthorized" }, 401);
  if (req.method === "POST" && p === "/api/deliver") return deliver(req, env);
  if (req.method === "POST" && p === "/api/notify-operator") return notifyOperator(req, env);
  if (req.method === "GET" && p === "/api/stats") return stats(env);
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
