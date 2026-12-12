// 巡回（GitHub Actions の pipeline）を止めないための仕組み（A14）
// - 公開リポジトリは60日コミットがないと schedule が止まるので、30分ごとに Worker の Cron から workflow_dispatch で起動する
// - 巡回の状態（state/incidents.json・state/log.jsonl・state/seen.json）は公開リポジトリに置かず、D1 に預ける（集計の数字を公開しないため）
// - 速報アーカイブ（/incidents/）のページも D1 に置き、Worker が配信する
// - 巡回が6時間以上成功していなければ、運営者に LINE で知らせる
import { json, nowIso } from "./util.js";
import { operatorPush } from "./line.js";
import { config } from "./config.js";

export const STATE_NAMES = new Set(["incidents.json", "log.jsonl", "seen.json", "leads.json", "metrics.json", "services_auto.json"]);
export const MAX_BYTES = 1_500_000;
export const ALERT_HOURS = 6;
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

// 6時間以上成功していなければ、止まっているあいだに1回だけ知らせる
export async function checkPipeline(env, now = new Date()) {
  if (!env.GH_DISPATCH_TOKEN) return null;          // 準備前（トークン未設定）は知らせない
  let last = await getSetting(env, "pipeline_last_run");
  if (!last) {
    last = await getSetting(env, "pipeline_watch_since");
    if (!last) { await setSetting(env, "pipeline_watch_since", now.toISOString()); return null; }
  }
  const hours = (now.getTime() - Date.parse(last)) / 3600e3;
  if (hours < ALERT_HOURS) return null;
  if ((await getSetting(env, "pipeline_alerted_for")) === last) return null;
  const err = await getSetting(env, "pipeline_dispatch_error");
  await operatorPush(env, `【みまチェ】巡回が ${Math.floor(hours)}時間 動いていません（最後に成功：${last.slice(0, 16).replace("T", " ")} UTC）。` +
    `GitHub の Actions → pipeline の実行結果を確認してください。${err ? `起動のエラー：${err}（GH_DISPATCH_TOKEN の期限切れの可能性）` : ""}`);
  await setSetting(env, "pipeline_alerted_for", last);
  return { alerted: true, hours };
}

// 30分ごと
export async function every30(env, now = new Date()) {
  const d = await dispatch(env, "run");
  const c = await checkPipeline(env, now);
  return { dispatch: d, check: c };
}
