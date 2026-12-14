// 配信の送り方（A13・tracking-design.md 6. E）。通数＝push の回数 × 届けた人数。返信（reply）は数えない。
// - お知らせはすぐに送る。ただし1人1日1通まで：その日すでに送った人の分は outbox に入れ、次の push（翌日以降の
//   次のお知らせ、または毎日19時のまとめ送り）に1通（吹き出し5個まで）にまとめる
// - 例外：有料の期限前日のお知らせ（reminder_eve）と訂正は、その日2通目でもすぐに送る
// - 届ける順位：1 有料の人へのすべて・訂正／2 無料の人への見舞金の発表・申請開始／3 無料の人への期限3日前／4 無料の人への漏えい速報
// - 毎月の枠から、有料の人の分（今月の見込み × 1.5）を先に取り置き、足りなければ低い順位から止める
import { jstDate, jstMonth, nowIso } from "./util.js";
import { lineCall, liveDelivery, text } from "./line.js";
import { recordDelivery } from "./deliver.js";
import { deliveryGate, shutdownState } from "./shutdown.js";
import { ensureLaunched, lineConsumption } from "./launch.js";
import linePlans from "../../config/line_plans.json" with { type: "json" };

export const FREE_PRIORITY = { alert: 2, correction: 1, followup_correction: 1, followup_compensation: 2, followup_application: 2, press_notice: 2, reminder_free: 3, leak: 4, safe: 4, flash: 4 };
export const MAX_BUBBLES = 5;
export const RESERVE_FACTOR = 1.5;

export const currentPlan = (plans = linePlans) => plans.plans.find((p) => p.id === plans.current) || plans.plans[0];

// 吹き出しのボタン。ask：速報の「使っていますか」、status：申請した／対象外／あとで
export function quickReply(qr) {
  if (!qr) return undefined;
  const [type, id] = [qr.slice(0, qr.indexOf(":")), qr.slice(qr.indexOf(":") + 1)];
  const items = type === "ask"
    ? [["使っている", "yes"], ["以前使っていた", "past"], ["分からない", "unsure"], ["使っていない", "no"]].map(([label, v]) => ["u", label, v])
    : [["申請した", "applied"], ["対象外", "na"], ["あとで", "later"]].map(([label, v]) => ["s", label, v]);
  return { items: items.map(([key, label, v]) => ({ type: "action", action: { type: "postback", label, data: `${key}=${v}&i=${id}`, displayText: label } })) };
}

// 1回の push の吹き出し：順位の高い順に5個まで。ボタンは最後の吹き出しにしか出ないので、ボタンつきを最後に置く
export function bubbles(rows) {
  const picked = [...rows].sort((a, b) => a.priority - b.priority || (a.id || 0) - (b.id || 0)).slice(0, MAX_BUBBLES);
  const withQr = picked.filter((r) => r.qr);
  const keep = withQr.length ? withQr.at(-1) : null;
  const ordered = [...picked.filter((r) => r !== keep), ...(keep ? [keep] : [])];
  return { picked, messages: ordered.map((r) => text(r.text, r === keep ? quickReply(r.qr) : undefined)) };
}

export async function enqueue(env, entries, { kind, incident_id }) {
  const now = nowIso(), day = jstDate();
  for (let i = 0; i < entries.length; i += 15) {
    const part = entries.slice(i, i + 15);
    await env.DB.prepare(
      `INSERT INTO outbox (user_id, created_at, day, priority, kind, incident_id, text, qr) VALUES ${part.map(() => "(?, ?, ?, ?, ?, ?, ?, ?)").join(", ")}`
    ).bind(...part.flatMap((e) => [e.user_id, now, day, e.priority, kind, incident_id || null, e.text, e.qr || null])).run();
  }
}

// 続報（F）：同じ人・同じ事案の待っている続報があれば、1通にまとめる（新しい文を足す。長すぎるときは新しい文だけにする）
const MERGE_KINDS = ["alert", "followup_compensation", "followup_application", "followup_eligibility", "press_notice", "followup_scam", "followup_lawsuit"];
export async function enqueueMerged(env, entries, { kind, incident_id }) {
  const fresh = [];
  for (const e of entries) {
    const row = await env.DB.prepare(
      `SELECT id, text FROM outbox WHERE status = 'queued' AND user_id = ? AND incident_id = ? AND kind IN (${MERGE_KINDS.map(() => "?").join(",")}) ORDER BY id DESC LIMIT 1`
    ).bind(e.user_id, incident_id || "", ...MERGE_KINDS).first();
    if (!row) { fresh.push(e); continue; }
    const joined = row.text.includes(e.text) ? row.text : `${row.text}\n\n${e.text}`;
    await env.DB.prepare("UPDATE outbox SET text = ?, kind = ?, priority = MIN(priority, ?), qr = COALESCE(?, qr) WHERE id = ?")
      .bind(joined.length > 4900 ? e.text : joined, kind, e.priority, e.qr || null, row.id).run();
  }
  if (fresh.length) await enqueue(env, fresh, { kind, incident_id });
}

async function inChunks(env, sql, ids, ...head) {
  const out = [];
  for (let i = 0; i < ids.length; i += 90) {
    const part = ids.slice(i, i + 90);
    out.push(...(await env.DB.prepare(sql.replace("(?*)", `(${part.map(() => "?").join(",")})`)).bind(...head, ...part).all()).results);
  }
  return out;
}

// すぐに送る（1日1通の決まりと枠の配分のうえで）。entries: [{ user_id, priority, text, qr }]
export async function pushNow(env, entries, { kind, incident_id, service_id, exempt = false, merge = false }, now = new Date()) {
  if (!entries.length) {
    await recordDelivery(env, { incident_id, service_id, kind });
    return { sent_now: 0, queued: 0 };
  }
  const today = jstDate(now);
  let ready = entries, later = [];
  if (!exempt) {
    const pushed = new Set((await inChunks(env, "SELECT user_id FROM users WHERE last_push_day = ? AND user_id IN (?*)", entries.map((e) => e.user_id), today)).map((r) => r.user_id));
    later = entries.filter((e) => pushed.has(e.user_id));
    ready = entries.filter((e) => !pushed.has(e.user_id));
    const plan = currentPlan();
    const usage = await monthUsage(env);
    const reserve = await paidReserve(env);
    const { send, skip } = allocate(ready.map((e) => ({ ...e, top: e.priority })), { quota: plan.quota, overage: plan.overage, used: usage.total, reserveLeft: reserve.left });
    ready = send;
    later.push(...skip);
  }
  // 待っている分（前の日にまとめに回した分）も、この push に入れる
  const launchedQ = await ensureLaunched(env);
  const queuedAll = exempt || !ready.length ? [] : await inChunks(env, "SELECT * FROM outbox WHERE status = 'queued' AND user_id IN (?*)", ready.map((e) => e.user_id));
  // 公開より前に「あとで送る」に回った分は送らない（公開の瞬間にまとめて流さない）
  const stale = launchedQ ? queuedAll.filter((r) => r.created_at < launchedQ) : [];
  if (stale.length) await markRows(env, stale.map((r) => r.id), "skipped");
  const queued = queuedAll.filter((r) => !stale.includes(r));
  const byUser = new Map(ready.map((e) => [e.user_id, [{ ...e, id: Number.MAX_SAFE_INTEGER }]]));
  for (const r of queued) byUser.get(r.user_id).push(r);
  const groups = new Map();
  const sentRows = [];
  for (const [user_id, rows] of byUser) {
    const { picked, messages } = bubbles(rows);
    sentRows.push(...picked.filter((r) => r.id !== Number.MAX_SAFE_INTEGER).map((r) => r.id));
    const key = JSON.stringify(messages);
    if (!groups.has(key)) groups.set(key, { messages, top: Math.min(...picked.map((r) => r.priority)), ids: [] });
    groups.get(key).ids.push(user_id);
  }
  let paidUsers = 0, freeUsers = 0;
  for (const g of groups.values()) {
    for (let i = 0; i < g.ids.length; i += 500) {
      await lineCall(env, "/message/multicast", { to: g.ids.slice(i, i + 500), messages: g.messages, customAggregationUnits: [kind] });
    }
    if (g.top === 1) paidUsers += g.ids.length; else freeUsers += g.ids.length;
  }
  await markRows(env, sentRows, "sent");
  // だれがどの事案のお知らせを受け取ったか（訂正を、受け取った全員に送るため）
  const got = [];
  for (const [user_id, rows] of byUser) {
    for (const r of bubbles(rows).picked) got.push([r.id === Number.MAX_SAFE_INTEGER ? incident_id : r.incident_id, user_id]);
  }
  await recordRecipients(env, got);
  const extra = queued.filter((r) => !sentRows.includes(r.id)).map((r) => r.id);
  await markRows(env, extra, "skipped");                                  // 5個を超えた分は「受付中」で見られる
  if (!exempt) {
    const ids = [...byUser.keys()];
    for (let i = 0; i < ids.length; i += 90) {
      const part = ids.slice(i, i + 90);
      await env.DB.prepare(`UPDATE users SET last_push_day = ? WHERE user_id IN (${part.map(() => "?").join(",")})`).bind(today, ...part).run();
    }
  }
  if (later.length) await (merge ? enqueueMerged : enqueue)(env, later, { kind, incident_id });
  const top = ready.length ? Math.min(...ready.map((e) => e.priority)) : null;
  await recordDelivery(env, { incident_id, service_id, kind, priority: top, paid_users: paidUsers, free_users: freeUsers, messages: byUser.size, queued: later.length });
  return { sent_now: byUser.size, queued: later.length };
}

// 今月使った通数（試運転は数えない）と、そのうち有料の人の分
export async function monthUsage(env, month = jstMonth()) {
  const r = await env.DB.prepare(
    "SELECT COALESCE(SUM(messages), 0) total, COALESCE(SUM(paid_users), 0) paid FROM deliveries WHERE day >= ? AND day < ? AND dry_run = 0"
  ).bind(`${month}-01`, `${month}-32`).first();
  // LINE が数えた数（運営者あての連絡・開始のお知らせなども入る）のほうが多ければ、そちらで数える
  return { total: month === jstMonth() ? Math.max(r.total, await lineConsumption(env)) : r.total, paid: r.paid };
}

// 有料の人の取り置き（今月の見込み × 1.5 − 今月すでに使った分）
export async function paidReserve(env, month = jstMonth()) {
  const hist = await env.DB.prepare(
    "SELECT COALESCE(SUM(d.paid_users), 0) msgs FROM deliveries d WHERE d.dry_run = 0 AND d.day >= ? AND d.day < ?"
  ).bind(`${shiftMonth(month, -3)}-01`, `${month}-01`).first("msgs");
  const base = await env.DB.prepare("SELECT COALESCE(SUM(paid), 0) n FROM kpi_monthly WHERE month >= ? AND month < ?").bind(shiftMonth(month, -3), month).first("n");
  const rate = base > 0 ? hist / base : linePlans.default_rates["1"];
  const paidNow = await env.DB.prepare("SELECT COUNT(*) n FROM users WHERE plan = 'paid' AND blocked = 0").first("n");
  const expected = Math.ceil(rate * paidNow * RESERVE_FACTOR);
  const used = (await monthUsage(env, month)).paid;
  return { expected, used, left: Math.max(0, expected - used) };
}

export function shiftMonth(month, n) {
  const [y, m] = month.split("-").map(Number);
  const d = new Date(Date.UTC(y, m - 1 + n, 1));
  return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
}

// だれに送るかを決める（計算だけ。テストで確かめる）
// users: [{ user_id, top }]（top はその人の一番高い順位）。返り値は送る人と止める人
export function allocate(users, { quota, overage, used, reserveLeft }) {
  const sorted = [...users].sort((a, b) => a.top - b.top);
  const send = [], skip = [];
  let count = used;
  for (const u of sorted) {
    if (u.top === 1) { send.push(u); count += 1; continue; }          // 1：有料の人は必ず
    const room = quota - count - reserveLeft;                           // 取り置きを除いた残り
    const ok = u.top <= 3 ? (overage ? true : room > 0) : room > 0;     // 2・3：超過できるプランなら届ける／4：枠が余っているときだけ
    if (ok) { send.push(u); count += 1; } else skip.push(u);
  }
  return { send, skip, count: count - used };
}

// 毎日19時（JST）：待っている分を、その日まだ送っていない人に1通（吹き出し5個まで）にまとめて送る
export async function flushOutbox(env, now = new Date()) {
  const today = jstDate(now);
  const launched = await ensureLaunched(env, now);
  const all = (await env.DB.prepare("SELECT * FROM outbox WHERE status = 'queued' ORDER BY user_id, priority, id").all()).results;
  if (!all.length) return { users: 0 };
  // 公開より前に「あとで送る」に回った分は送らない（公開の瞬間にまとめて流さない）
  const stale = launched ? all.filter((r) => r.created_at < launched) : [];
  const rows = all.filter((r) => !stale.includes(r));
  const skipIds = stale.map((r) => r.id);
  const gate = deliveryGate(await shutdownState(env), today);
  const saving = !!linePlans.saving_mode;
  const digestDay = today.endsWith("-01");
  const pushed = new Set((await inChunks(env, "SELECT user_id FROM users WHERE last_push_day = ? AND user_id IN (?*)", [...new Set(rows.map((r) => r.user_id))], today)).map((r) => r.user_id));
  const byUser = new Map();
  for (const r of rows) {
    const isFree = r.priority > 1;
    if (!gate.all || (isFree && !gate.free)) { skipIds.push(r.id); continue; }
    if (isFree && saving) {
      // 節約モード：無料の人には月1回、見舞金の発表（順位2）のまとめだけ
      if (r.priority > 2) { skipIds.push(r.id); continue; }
      if (!digestDay) continue;                                         // 1日まで待つ
    }
    if (pushed.has(r.user_id)) continue;                                // きょうはもう送った：あしたに回す
    if (!byUser.has(r.user_id)) byUser.set(r.user_id, []);
    byUser.get(r.user_id).push(r);
  }
  const users = [];
  for (const [user_id, list] of byUser) {
    const { picked, messages } = bubbles(list);                         // 順位の高い順に5個まで（残りは「受付中」で見られる）
    skipIds.push(...list.filter((r) => !picked.includes(r)).map((r) => r.id));
    users.push({ user_id, top: Math.min(...picked.map((r) => r.priority)), rows: picked, messages });
  }
  const plan = currentPlan();
  const usage = await monthUsage(env);
  const reserve = await paidReserve(env);
  const { send, skip } = allocate(users, { quota: plan.quota, overage: plan.overage, used: usage.total, reserveLeft: reserve.left });
  for (const u of skip) skipIds.push(...u.rows.map((r) => r.id));
  const live = liveDelivery(env);
  // 同じ中身の人どうしは multicast でまとめて送る
  const groups = new Map();
  for (const u of send) {
    const key = JSON.stringify(u.messages);
    if (!groups.has(key)) groups.set(key, { messages: u.messages, top: u.top, ids: [] });
    groups.get(key).ids.push(u.user_id);
  }
  const perPriority = {};
  for (const g of groups.values()) {
    if (live) {
      for (let i = 0; i < g.ids.length; i += 500) {
        await lineCall(env, "/message/multicast", { to: g.ids.slice(i, i + 500), messages: g.messages, customAggregationUnits: [`batch_p${g.top}`] });
      }
    }
    perPriority[g.top] = (perPriority[g.top] || 0) + g.ids.length;
  }
  for (const [p, n] of Object.entries(perPriority)) {
    const paidish = Number(p) === 1;
    await recordDelivery(env, { kind: `batch_p${p}`, priority: Number(p), paid_users: paidish ? n : 0, free_users: paidish ? 0 : n, messages: live ? n : 0, dry_run: live ? 0 : 1 });
  }
  await markRows(env, send.flatMap((u) => u.rows.map((r) => r.id)), live ? "sent" : "dry_run");
  await markRows(env, skipIds, "skipped");
  if (live) {
    await recordRecipients(env, send.flatMap((u) => u.rows.map((r) => [r.incident_id, u.user_id])));
    const ids = send.map((u) => u.user_id);
    for (let i = 0; i < ids.length; i += 90) {
      const part = ids.slice(i, i + 90);
      await env.DB.prepare(`UPDATE users SET last_push_day = ? WHERE user_id IN (${part.map(() => "?").join(",")})`).bind(today, ...part).run();
    }
  }
  return { users: send.length, skipped_users: skip.length, per_priority: perPriority };
}

// お知らせを受け取った人の記録（[incident_id, user_id] の組）。13か月で消す（pruneOutbox）
export async function recordRecipients(env, pairs) {
  const rows = pairs.filter(([i, u]) => i && u);
  const at = nowIso();
  for (let i = 0; i < rows.length; i += 30) {
    const part = rows.slice(i, i + 30);
    await env.DB.prepare(`INSERT OR IGNORE INTO incident_recipients (incident_id, user_id, at) VALUES ${part.map(() => "(?, ?, ?)").join(", ")}`)
      .bind(...part.flatMap(([inc, u]) => [inc, u, at])).run();
  }
}

async function markRows(env, ids, status) {
  for (let i = 0; i < ids.length; i += 90) {
    const part = ids.slice(i, i + 90);
    await env.DB.prepare(`UPDATE outbox SET status = ?, sent_at = ? WHERE id IN (${part.map(() => "?").join(",")})`).bind(status, nowIso(), ...part).run();
  }
}

// 送った・止めたものは7日で消す（だれに何を送ったかを長く残さない）
export async function pruneOutbox(env, now = new Date()) {
  const cutoff = new Date(now.getTime() - 7 * 864e5).toISOString();
  await env.DB.prepare("DELETE FROM outbox WHERE status != 'queued' AND created_at < ?").bind(cutoff).run();
  // 節約モードで待っている分も、40日を過ぎたら消す
  await env.DB.prepare("DELETE FROM outbox WHERE created_at < ?").bind(new Date(now.getTime() - 40 * 864e5).toISOString()).run();
  // 受け取った記録（利用の記録）は13か月で消す（プライバシーポリシー 5. の1）
  await env.DB.prepare("DELETE FROM incident_recipients WHERE at < ?").bind(new Date(now.getTime() - 395 * 864e5).toISOString()).run();
}

// 今月の通数（順位別）
export async function usageByPriority(env, month = jstMonth()) {
  const rows = (await env.DB.prepare(
    "SELECT kind, priority, SUM(paid_users) paid, SUM(free_users) free FROM deliveries WHERE day >= ? AND day < ? AND dry_run = 0 GROUP BY kind, priority"
  ).bind(`${month}-01`, `${month}-32`).all()).results;
  return splitByPriority(rows);
}

// deliveries の行を順位別の通数に分ける（A13 より前の行は種類から順位を決める）
export function splitByPriority(rows) {
  const out = { 1: 0, 2: 0, 3: 0, 4: 0 };
  for (const r of rows) {
    out[1] += r.paid || 0;
    const p = r.priority && r.priority > 1 ? r.priority : FREE_PRIORITY[r.kind] || 4;
    out[p] += r.free || 0;
  }
  return out;
}
