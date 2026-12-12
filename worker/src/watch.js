// 登録された会社のお知らせ一覧・RSS を10分ごとに見る（next-batch.md 追加 D の8）。AI は使わない
// - 条件つき GET（ETag・Last-Modified）で、変わっていなければ本文を読まない
// - 漏えいの言葉がある新しい題名が出たら、巡回（pipeline）をすぐ起動する。はじめて見る一覧は、今ある題名を「見た」とするだけ
// - Cloudflare の無料プランは1回の実行で外部への取得が50回までなので、1回に MAX_FEEDS 件ずつ、古い順に回す
import services from "../../data/services.json" with { type: "json" };
import { config } from "./config.js";
import { nowIso } from "./util.js";

export const MAX_FEEDS = 30;
// 相手のサイトに負担をかけない間隔：同じ URL は30分以上あけ、1回の実行では同じサイト（ホスト）を1回しか読まない
export const MIN_INTERVAL_MINUTES = 30;
export const LEAK_WORDS = ["漏えい", "漏洩", "流出", "不正アクセス", "不正ログイン", "ランサム", "サイバー攻撃", "個人情報", "情報漏れ", "閲覧可能"];
const UA = `mimache-bot/1.0 (+${config.worker_url || "https://mimache.example"}/)`;

const strip = (s) => s.replace(/<!\[CDATA\[|\]\]>/g, "").replace(/<[^>]+>/g, " ").replace(/&amp;/g, "&").replace(/&[a-z#0-9]+;/gi, " ").replace(/\s+/g, " ").trim();

export function titlesOf(body) {
  const out = [];
  for (const m of body.matchAll(/<(?:item|entry)\b[\s\S]*?<title[^>]*>([\s\S]*?)<\/title>/gi)) out.push(strip(m[1]));
  if (!out.length) for (const m of body.matchAll(/<a\b[^>]*>([\s\S]*?)<\/a>/gi)) out.push(strip(m[1]));
  return [...new Set(out.filter((t) => t.length >= 6 && t.length <= 200))];
}

export const isLeakTitle = (t) => LEAK_WORDS.some((w) => t.includes(w));

export function hashTitle(t) {
  let h = 0x811c9dc5;
  for (let i = 0; i < t.length; i++) { h ^= t.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0; }
  return h.toString(36);
}

// 見張る URL：data/services.json の会社はすべて（確かめて入れた会社）。自動で追加した会社は、利用者が1人以上登録しているものだけ
export async function watchUrls(env) {
  const ids = new Set((await env.DB.prepare("SELECT DISTINCT service_id FROM user_services").all()).results.map((r) => r.service_id));
  let autos = {};
  try {
    const row = await env.DB.prepare("SELECT body FROM pipeline_state WHERE name = 'services_auto.json'").first();
    autos = row ? JSON.parse(row.body) : {};
  } catch { autos = {}; }
  // 利用者が登録している会社の URL を先に（同じ間隔の中で先に見る）
  const first = [], rest = [];
  for (const [id, s] of Object.entries({ ...autos, ...services })) {
    if (!s || (!services[id] && !ids.has(id))) continue;
    for (const u of [...(s.rss || []), ...(s.news_pages || [])]) if (/^https:\/\//.test(u)) (ids.has(id) ? first : rest).push(u);
  }
  const out = [...new Set([...first, ...rest])];
  out.registered = new Set(first);
  return out;
}

export async function checkFeed(env, url, row, fetcher = fetch, at = new Date()) {
  const headers = { "user-agent": UA, accept: "text/html,application/rss+xml,application/xml;q=0.9,*/*;q=0.8" };
  if (row && row.etag) headers["if-none-match"] = row.etag;
  if (row && row.last_modified) headers["if-modified-since"] = row.last_modified;
  const res = await fetcher(url, { headers, redirect: "follow", cf: { cacheTtl: 0 } });
  const now = at.toISOString();
  if (res.status === 304 || !res.ok) {
    await env.DB.prepare("INSERT INTO watch_feeds (url, checked_at) VALUES (?, ?) ON CONFLICT(url) DO UPDATE SET checked_at = excluded.checked_at").bind(url, now).run();
    return { url, status: res.status, hits: [] };
  }
  const body = (await res.text()).slice(0, 600_000);
  const titles = titlesOf(body);
  const seen = row && row.seen ? JSON.parse(row.seen) : null;
  const known = new Set(seen || []);
  const hits = seen ? titles.filter((t) => !known.has(hashTitle(t)) && isLeakTitle(t)) : [];
  const next = [...new Set([...titles.map(hashTitle), ...(seen || [])])].slice(0, 300);
  await env.DB.prepare(
    "INSERT INTO watch_feeds (url, etag, last_modified, seen, checked_at, hit_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(url) DO UPDATE SET " +
    "etag = excluded.etag, last_modified = excluded.last_modified, seen = excluded.seen, checked_at = excluded.checked_at, hit_at = COALESCE(excluded.hit_at, watch_feeds.hit_at)"
  ).bind(url, res.headers.get("etag"), res.headers.get("last-modified"), JSON.stringify(next), now, hits.length ? now : null).run();
  return { url, status: res.status, hits };
}

// 10分ごと：古い順に MAX_FEEDS 件を見る。新しい漏えいの題名があれば true
export async function watchFeeds(env, fetcher = fetch, now = new Date()) {
  const urls = await watchUrls(env);
  if (!urls.length) return { checked: 0, hits: [] };
  const rows = Object.fromEntries((await env.DB.prepare("SELECT * FROM watch_feeds").all()).results.map((r) => [r.url, r]));
  const due = now.getTime() - MIN_INTERVAL_MINUTES * 60000 + 30000;
  const hosts = new Set();
  const order = urls
    .filter((u) => !(rows[u] && rows[u].checked_at && Date.parse(rows[u].checked_at) > due))
    .sort((a, b) => {
      const pa = urls.registered.has(a), pb = urls.registered.has(b);       // 利用者が登録している会社を先に
      if (pa !== pb) return pa ? -1 : 1;
      return String((rows[a] || {}).checked_at || "").localeCompare(String((rows[b] || {}).checked_at || ""));
    })
    .filter((u) => { const h = new URL(u).hostname; if (hosts.has(h)) return false; hosts.add(h); return true; })
    .slice(0, MAX_FEEDS);
  const hits = [];
  for (const u of order) {
    try {
      const r = await checkFeed(env, u, rows[u], fetcher, now);
      hits.push(...r.hits.map((t) => ({ url: u, title: t })));
    } catch (e) {
      console.error("watch", u, String(e).slice(0, 200));
    }
  }
  return { checked: order.length, hits };
}
