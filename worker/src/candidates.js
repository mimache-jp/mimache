// 見張り候補（一覧にないサービスとして入力された名前。next-batch.md 追加 A の4）
// pipeline が名前を受け取り、公式サイトを確かめられたものだけ自動で巡回先に加え、結果を返す
import { json, nowIso } from "./util.js";

export async function candidatesList(env) {
  const rows = (await env.DB.prepare(
    "SELECT key, name, count FROM watch_candidates WHERE status = 'new' ORDER BY count DESC, first_at LIMIT 20"
  ).all()).results;
  return json({ candidates: rows });
}

export async function candidateResult(req, env) {
  const b = await req.json().catch(() => ({}));
  const status = { added: "added", not_found: "not_found" }[b.status];
  if (!status || typeof b.key !== "string") return json({ error: "bad request" }, 400);
  const sid = typeof b.service_id === "string" && /^[a-z0-9_-]{1,40}$/.test(b.service_id) ? b.service_id : null;
  await env.DB.prepare("UPDATE watch_candidates SET status = ?, service_id = ?, last_at = ? WHERE key = ?").bind(status, sid, nowIso(), b.key.slice(0, 40)).run();
  return json({ ok: true });
}

export async function candidatesForDashboard(env) {
  const rows = (await env.DB.prepare("SELECT name, count, status FROM watch_candidates ORDER BY count DESC LIMIT 30").all()).results;
  const total = (await env.DB.prepare("SELECT COUNT(*) n, COALESCE(SUM(count), 0) c FROM watch_candidates WHERE status = 'new'").first()) || { n: 0, c: 0 };
  return { rows, open: total.n, inputs: total.c };
}
