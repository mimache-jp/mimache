// 配信（GitHub Actions の pipeline から）。登録サービスとプランで出し分ける
import { json, jstDate, jstMonth, nowIso } from "./util.js";
import { lineCall, liveDelivery, operatorPush, text } from "./line.js";
import { deliveryGate, shutdownState } from "./shutdown.js";
import { enqueue, FREE_PRIORITY, IMMEDIATE_PAID } from "./outbox.js";

export async function deliver(req, env) {
  const { incident_id, service_id, kind, free_text, paid_text, record = {} } = await req.json();
  const isReminder = kind === "reminder" || kind === "reminder_free";
  if (!isReminder) {
    await env.DB.prepare(
      "INSERT INTO incidents (id, service_id, official_url, deadline, free_text, paid_text, kind, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) " +
      "ON CONFLICT(id) DO UPDATE SET deadline = excluded.deadline, free_text = excluded.free_text, paid_text = excluded.paid_text, kind = excluded.kind, updated_at = excluded.updated_at"
    ).bind(incident_id, service_id, record.official_url || "", record.deadline || null, free_text || paid_text, paid_text, kind, nowIso()).run();
  }
  if (!liveDelivery(env)) {
    await recordDelivery(env, { incident_id, service_id, kind, dry_run: 1 });
    return json({ paid: 0, free: 0, dry_run: true });
  }
  const gate = deliveryGate(await shutdownState(env));
  if (!gate.all) return json({ paid: 0, free: 0, ended: true });
  const base = "SELECT u.user_id, u.plan, u.free_leak_month FROM users u JOIN user_services s ON s.user_id = u.user_id WHERE s.service_id = ? AND u.blocked = 0";
  const notDone = " AND NOT EXISTS (SELECT 1 FROM statuses t WHERE t.user_id = u.user_id AND t.incident_id = ? AND t.status IN ('applied','not_eligible'))";
  const q = kind === "reminder" ? env.DB.prepare(base + " AND u.plan = 'paid'" + notDone).bind(service_id, incident_id)
    : kind === "reminder_free" ? env.DB.prepare(base + " AND u.plan != 'paid'" + notDone).bind(service_id, incident_id)
    : env.DB.prepare(base).bind(service_id);
  const rows = (await q.all()).results;
  const buttons = {
    items: [["申請した", "applied"], ["対象外", "na"], ["あとで", "later"]].map(([label, s]) => ({
      type: "action", action: { type: "postback", label, data: `s=${s}&i=${incident_id}`, displayText: label },
    })),
  };
  const paid = kind === "reminder_free" ? [] : rows.filter((r) => r.plan === "paid").map((r) => r.user_id);
  // 無料版の漏えいのお知らせは1人につき月1通まで（通数を抑える）
  const month = jstMonth();
  let freeRows = kind === "reminder" || !gate.free ? [] : rows.filter((r) => r.plan !== "paid");
  if (kind === "leak") freeRows = freeRows.filter((r) => r.free_leak_month !== month);
  const free = freeRows.map((r) => r.user_id);
  if (kind === "leak") {
    for (let i = 0; i < free.length; i += 90) {
      const ids = free.slice(i, i + 90);
      await env.DB.prepare(`UPDATE users SET free_leak_month = ? WHERE user_id IN (${ids.map(() => "?").join(",")})`).bind(month, ...ids).run();
    }
  }
  // 有料の人の見舞金・期限前日リマインドはすぐに送る。それ以外は19時のまとめ送り（outbox.js）
  const now = IMMEDIATE_PAID.has(kind) ? paid : [];
  for (let i = 0; i < now.length; i += 500) {
    await lineCall(env, "/message/multicast", { to: now.slice(i, i + 500), messages: [text(paid_text, buttons)], customAggregationUnits: [kind] });
  }
  const laterPaid = IMMEDIATE_PAID.has(kind) ? [] : paid;
  if (laterPaid.length) await enqueue(env, laterPaid, { priority: 1, kind, incident_id, text: paid_text });
  if (free.length) await enqueue(env, free, { priority: FREE_PRIORITY[kind] || 4, kind, incident_id, text: free_text });
  await recordDelivery(env, { incident_id, service_id, kind, priority: now.length ? 1 : null, paid_users: now.length, messages: now.length, queued: laterPaid.length + free.length });
  return json({ paid: paid.length, free: free.length, sent_now: now.length, queued: laterPaid.length + free.length });
}

// 配信ごとの記録（A3）。件数・種類・対象サービスだけ（だれに送ったかは残さない）
export async function recordDelivery(env, d) {
  await env.DB.prepare(
    "INSERT INTO deliveries (at, day, incident_id, service_id, kind, priority, paid_users, free_users, messages, queued, dry_run) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
  ).bind(nowIso(), jstDate(), d.incident_id || null, d.service_id || null, d.kind, d.priority ?? null, d.paid_users || 0, d.free_users || 0, d.messages || 0, d.queued || 0, d.dry_run || 0).run();
}

export async function notifyOperator(req, env) {
  const { text: t } = await req.json();
  await operatorPush(env, t);
  return json({ ok: true });
}

// 全員（または有料・無料だけ）へのお知らせ（運営者の変更・サービス終了など）。
// 文面は pipeline/templates.py で作ったものだけを受け取る。once_key があれば1回だけ送る
export async function broadcast(req, env) {
  const { text: body, audience = "all", once_key: onceKey, kind = "notice" } = await req.json();
  if (!body || typeof body !== "string") return json({ error: "text required" }, 400);
  return json(await broadcastText(env, { text: body, audience, onceKey, kind }));
}

export async function broadcastText(env, { text: body, audience = "all", onceKey, kind = "notice" }) {
  if (onceKey && (await env.DB.prepare("SELECT 1 FROM settings WHERE key = ?").bind(`once:${onceKey}`).first())) {
    return { skipped: "already_sent" };
  }
  const where = audience === "paid" ? " AND plan = 'paid'" : audience === "free" ? " AND plan != 'paid'" : "";
  const ids = (await env.DB.prepare(`SELECT user_id FROM users WHERE blocked = 0${where}`).all()).results.map((r) => r.user_id);
  if (!liveDelivery(env)) {
    await recordDelivery(env, { kind, dry_run: 1, free_users: ids.length });
    return { dry_run: true, users: ids.length };
  }
  for (let i = 0; i < ids.length; i += 500) {
    await lineCall(env, "/message/multicast", { to: ids.slice(i, i + 500), messages: [text(body.slice(0, 4900))], customAggregationUnits: [kind] });
  }
  await recordDelivery(env, { kind, free_users: ids.length, messages: ids.length });
  if (onceKey) {
    await env.DB.prepare("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)").bind(`once:${onceKey}`, String(ids.length), nowIso()).run();
  }
  return { users: ids.length };
}
