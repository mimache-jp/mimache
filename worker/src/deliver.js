// 配信（GitHub Actions の pipeline から）。登録サービスとプランで出し分ける
import { json, nowIso, jstMonth } from "./util.js";
import { lineCall, liveDelivery, operatorPush, text } from "./line.js";

export async function deliver(req, env) {
  const { incident_id, service_id, kind, free_text, paid_text, record = {} } = await req.json();
  const isReminder = kind === "reminder" || kind === "reminder_free";
  if (!isReminder) {
    await env.DB.prepare(
      "INSERT INTO incidents (id, service_id, official_url, deadline, free_text, paid_text, kind, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) " +
      "ON CONFLICT(id) DO UPDATE SET deadline = excluded.deadline, free_text = excluded.free_text, paid_text = excluded.paid_text, kind = excluded.kind, updated_at = excluded.updated_at"
    ).bind(incident_id, service_id, record.official_url || "", record.deadline || null, free_text || paid_text, paid_text, kind, nowIso()).run();
  }
  if (!liveDelivery(env)) return json({ paid: 0, free: 0, dry_run: true });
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
  let freeRows = kind === "reminder" ? [] : rows.filter((r) => r.plan !== "paid");
  if (kind === "leak") freeRows = freeRows.filter((r) => r.free_leak_month !== month);
  const free = freeRows.map((r) => r.user_id);
  if (kind === "leak") {
    for (let i = 0; i < free.length; i += 90) {
      const ids = free.slice(i, i + 90);
      await env.DB.prepare(`UPDATE users SET free_leak_month = ? WHERE user_id IN (${ids.map(() => "?").join(",")})`).bind(month, ...ids).run();
    }
  }
  const withButtons = kind === "alert" || kind === "correction" || kind === "reminder";
  for (let i = 0; i < paid.length; i += 500) {
    await lineCall(env, "/message/multicast", { to: paid.slice(i, i + 500), messages: [text(paid_text, withButtons ? buttons : undefined)] });
  }
  for (let i = 0; i < free.length; i += 500) {
    await lineCall(env, "/message/multicast", { to: free.slice(i, i + 500), messages: [text(free_text)] });
  }
  return json({ paid: paid.length, free: free.length });
}

export async function notifyOperator(req, env) {
  const { text: t } = await req.json();
  await operatorPush(env, t);
  return json({ ok: true });
}
