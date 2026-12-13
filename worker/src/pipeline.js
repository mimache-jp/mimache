// 巡回（GitHub Actions の pipeline）を止めないための仕組み（A14）
// - 公開リポジトリは60日コミットがないと schedule が止まるので、30分ごとに Worker の Cron から workflow_dispatch で起動する
// - 巡回の状態（state/incidents.json・state/log.jsonl・state/seen.json）は公開リポジトリに置かず、D1 に預ける（集計の数字を公開しないため）
// - 速報アーカイブ（/incidents/）のページも D1 に置き、Worker が配信する
// - 巡回が60分以上成功していなければ「止まっています」として運営者に知らせる（stops.js）
import { launchWaitlist } from "./waitlist.js";
import { json, nowIso } from "./util.js";
import { operatorPush } from "./line.js";
import { config } from "./config.js";
import { watchFeeds } from "./watch.js";
import { checkPipelineStale, notifyStops } from "./stops.js";

export const STATE_NAMES = new Set(["incidents.json", "log.jsonl", "seen.json", "leads.json", "metrics.json", "services_auto.json", "stops.json", "unverified.json", "pending_official.json", "official_domains.json", "learned_urls.json"]);
export const MAX_BYTES = 1_500_000;
const PAGE = /^[A-Za-z0-9_-]{1,120}\.html$/;

const getSetting = async (env, k) => (await env.DB.prepare("SELECT value FROM settings WHERE key = ?").bind(k).first("value")) ?? null;
const setSetting = (env, k, v) => env.DB.prepare("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)").bind(k, String(v), nowIso()).run();

export async function getState(env, name) {
  if (!STATE_NAMES.has(name)) return json({ error: "unknown state" }, 404);
  const row = await env.DB.prepare("SELECT body FROM pipeline_state WHERE name = ?").bind(name).first();
  if (!row) return new Response("", { status: 404 });
  return new Response(row.body, { headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store" } });
}

export async function putState(req, env, name) {
  if (!STATE_NAMES.has(name)) return json({ error: "unknown state" }, 404);
  const body = await req.text();
  if (new TextEncoder().encode(body).length > MAX_BYTES) return json({ error: "too large" }, 413);
  await env.DB.prepare("INSERT OR REPLACE INTO pipeline_state (name, body, updated_at) VALUES (?, ?, ?)").bind(name, body, nowIso()).run();
  return json({ ok: true, bytes: body.length });
}

export async function putArchive(req, env) {
  const { path, html } = await req.json();
  if (!PAGE.test(path || "") || typeof html !== "string") return json({ error: "bad page" }, 400);
  if (html.length > 200_000) return json({ error: "too large" }, 413);
  await env.DB.prepare("INSERT OR REPLACE INTO archive_pages (path, html, updated_at) VALUES (?, ?, ?)").bind(path, html, nowIso()).run();
  return json({ ok: true });
}

// 公開：/incidents/ と /incidents/<id>.html
export async function serveArchive(pathname, env) {
  let p = pathname.replace(/^\/incidents\/?/, "");
  if (p === "") p = "index.html";
  if (!PAGE.test(p)) return null;
  const row = await env.DB.prepare("SELECT html FROM archive_pages WHERE path = ?").bind(p).first();
  if (!row) return null;
  return new Response(row.html, { headers: { "content-type": "text/html; charset=utf-8", "cache-control": "public, max-age=300" } });
}

export async function heartbeat(req, env) {
  const b = await req.json().catch(() => ({}));
  await setSetting(env, "pipeline_last_run", nowIso());
  if (b.task) await setSetting(env, `pipeline_last_${b.task === "report" ? "report" : "run"}`, nowIso());
  return json({ ok: true });
}

// GitHub の workflow_dispatch で巡回（pipeline.yml）を起動する
export const dispatch = (env, task = "run") => dispatchWorkflow(env, "pipeline.yml", { task });

// GitHub の workflow_dispatch でワークフローを起動する（巡回・週1回のバックアップ）
export async function dispatchWorkflow(env, file, inputs = {}) {
  if (!env.GH_DISPATCH_TOKEN) return { skipped: "no_token" };
  const res = await fetch(`https://api.github.com/repos/${config.github_repo}/actions/workflows/${file}/dispatches`, {
    method: "POST",
    headers: {
      authorization: `Bearer ${env.GH_DISPATCH_TOKEN}`, accept: "application/vnd.github+json",
      "x-github-api-version": "2022-11-28", "user-agent": "mimache-worker", "content-type": "application/json",
    },
    body: JSON.stringify({ ref: "main", inputs }),
  });
  if (res.status !== 204) {
    await setSetting(env, "pipeline_dispatch_error", `${file} ${res.status} ${nowIso()}`);
    return { error: res.status };
  }
  return { ok: true };
}

// 10分ごと（追加 D の8）：登録された会社の一覧・RSS を見て、新しい漏えいの題名があればすぐ巡回を起動する。
// それ以外は30分ごと（:00 と :30）に起動する。あわせて「止まっています」の見張りと通知
export async function every10(env, now = new Date(), fetcher = fetch) {
  let feeds = { checked: 0, hits: [] };
  try { feeds = await watchFeeds(env, fetcher, now); } catch (e) { console.error("watchFeeds", e); }
  const slot = now.getUTCMinutes() % 30 < 10;
  let d = null;
  if (feeds.hits.length) {
    d = await dispatch(env, "run");
    await setSetting(env, "fast_dispatch_at", now.toISOString());
    await setSetting(env, "fast_dispatch_title", feeds.hits[0].title.slice(0, 120));
  } else if (slot) {
    d = await dispatch(env, "run");
  }
  const stale = await checkPipelineStale(env, now);
  const notified = await notifyStops(env, now);
  let launched = 0;
  try { launched = await launchWaitlist(env, now); } catch (e) { console.error("launchWaitlist", e); }   // みまもりプランの開始のお知らせ（押した人にだけ1回）
  return { dispatch: d, feeds: { checked: feeds.checked, hits: feeds.hits.length }, stale, notified, launched };
}

// 以前の名前（30分ごと）
export const every30 = (env, now = new Date()) => every10(env, now);

