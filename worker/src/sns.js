// SNS 投稿の素材（自動では投稿しない）
// - GitHub Actions（pipeline/sns.py）が、ここから「いま受付中の見舞金・補償の公式発表」を受け取り、
//   決まったひな形の投稿文の案（Instagram・Threads・X・TikTok）と Instagram 用の画像を作って /api/sns に預ける
// - Worker は素材を保存し、運営者の LINE に「投稿の素材ができました」と知らせる（利用者には送らない）
// - 運営者はダッシュボードの「SNS 投稿の素材」からダウンロードして、自分で投稿する
import { json, jstDate, nowIso } from "./util.js";
import { operatorPush } from "./line.js";
import { serviceNames } from "./public.js";

const KEEP = 20;
const MAX_IMAGE_B64 = 1_500_000;

// いま受付中と公表されている見舞金・補償（受付終了・期限切れ・集団訴訟の続報は除く）。トップページの件数にも使う
export async function openCompensations(env, now = new Date()) {
  const today = jstDate(now);
  return (await env.DB.prepare(
    "SELECT id, service_id, official_url, deadline, amount_yen, amount_text, published, announced_at, flashed_at, updated_at FROM incidents " +
    "WHERE comp_status = 'あり' AND ended = 0 AND kind != 'followup_lawsuit' AND (deadline IS NULL OR deadline >= ?) " +
    "ORDER BY COALESCE(published, substr(updated_at, 1, 10)) DESC, id"
  ).bind(today).all()).results;
}

const getSetting = (env, k) => env.DB.prepare("SELECT value FROM settings WHERE key = ?").bind(k).first("value");
const setSetting = (env, k, v) => env.DB.prepare("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)").bind(k, v, nowIso()).run();

// 月曜始まりの週（JST）。週1回の素材を作ったかどうかに使う
export function weekKey(now = new Date()) {
  const d = new Date(now.getTime() + 9 * 3600e3);
  const day = (d.getUTCDay() + 6) % 7;
  return new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate() - day)).toISOString().slice(0, 10);
}

// GET /api/sns/source（DELIVER_TOKEN）
export async function snsSource(env, now = new Date()) {
  const names = await serviceNames(env);
  const seen = new Set(JSON.parse((await getSetting(env, "sns_seen_ids")) || "[]"));
  const open = (await openCompensations(env, now)).map((r) => ({ ...r, name: names[r.service_id] || r.service_id }));
  return json({
    today: jstDate(now), week: weekKey(now), week_done: (await getSetting(env, "sns_week")) === weekKey(now),
    open, new_ids: open.filter((r) => !seen.has(r.id)).map((r) => r.id), first_run: !(await getSetting(env, "sns_seen_ids")),
  });
}

// POST /api/sns（DELIVER_TOKEN）：素材を預かる
export async function postSns(req, env, now = new Date()) {
  const b = await req.json().catch(() => null);
  const kinds = ["weekly", "new", "seen"];
  if (!b || !kinds.includes(b.kind)) return json({ error: "bad request" }, 400);
  const ids = Array.isArray(b.ids) ? b.ids.filter((x) => typeof x === "string").slice(0, 200) : [];
  // 「seen」：はじめて動いたとき、いまある発表を「新しい発表」として扱わないための記録だけ
  if (b.kind !== "seen") {
    const t = b.texts || {};
    const texts = Object.fromEntries(["instagram", "threads", "x", "tiktok"].map((k) => [k, String(t[k] || "").slice(0, 4000)]));
    const img = String(b.image_b64 || "");
    if (!texts.instagram || !texts.x || img.length > MAX_IMAGE_B64 || (img && !img.startsWith("iVBORw0KGgo"))) return json({ error: "bad request" }, 400);
    const title = String(b.title || "").slice(0, 100);
    await env.DB.prepare("INSERT INTO sns_materials (created_at, kind, title, texts, image) VALUES (?, ?, ?, ?, ?)")
      .bind(now.toISOString(), b.kind, title, JSON.stringify(texts), img).run();
    await env.DB.prepare("DELETE FROM sns_materials WHERE id NOT IN (SELECT id FROM sns_materials ORDER BY id DESC LIMIT ?)").bind(KEEP).run();
    if (b.kind === "weekly") await setSetting(env, "sns_week", weekKey(now));
    await operatorPush(env, `【みまチェ】投稿の素材ができました（${title}）\nダッシュボードの「SNS 投稿の素材」から、投稿文の案と画像をダウンロードできます。自動では投稿しません。`, { quiet: true });
  }
  const seen = new Set(JSON.parse((await getSetting(env, "sns_seen_ids")) || "[]"));
  for (const id of ids) seen.add(id);
  await setSetting(env, "sns_seen_ids", JSON.stringify([...seen].slice(-500)));
  return json({ ok: true });
}

export async function snsList(env) {
  return (await env.DB.prepare("SELECT id, created_at, kind, title FROM sns_materials ORDER BY id DESC LIMIT 10").all()).results;
}

// ダッシュボードからのダウンロード：/admin/sns/<id>.png・/admin/sns/<id>.txt
export async function snsFile(env, path) {
  const m = /^\/admin\/sns\/(\d+)\.(png|txt)$/.exec(path);
  if (!m) return null;
  const row = await env.DB.prepare("SELECT * FROM sns_materials WHERE id = ?").bind(Number(m[1])).first();
  if (!row) return null;
  const name = `mimache-sns-${row.id}`;
  if (m[2] === "png") {
    if (!row.image) return null;
    const bin = Uint8Array.from(atob(row.image), (c) => c.charCodeAt(0));
    return new Response(bin, { headers: { "content-type": "image/png", "content-disposition": `attachment; filename="${name}.png"`, "cache-control": "no-store" } });
  }
  const t = JSON.parse(row.texts);
  const label = { instagram: "Instagram", threads: "Threads", x: "X", tiktok: "TikTok" };
  const body = `${row.title}（${row.created_at.slice(0, 10)} 作成・自動では投稿しません）\r\n\r\n` +
    Object.entries(label).map(([k, l]) => `==== ${l} ====\r\n${(t[k] || "").replace(/\n/g, "\r\n")}`).join("\r\n\r\n") + "\r\n";
  return new Response("﻿" + body, { headers: { "content-type": "text/plain; charset=utf-8", "content-disposition": `attachment; filename="${name}.txt"`, "cache-control": "no-store" } });
}

// トップページに出す件数（公開。件数と日付だけ。金額の合計は出さない）
export async function openCount(env, now = new Date()) {
  const n = (await openCompensations(env, now)).length;
  return json({ open: n, as_of: jstDate(now) }, 200, { "cache-control": "max-age=600" });
}
