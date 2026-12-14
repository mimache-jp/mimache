// 配信（GitHub Actions の pipeline から）。だれに何を届けるかは tracking-design.md 6. のとおり
// A 速報：そのサービスを登録している人にはすぐ。登録していない人への「使っていますか」は、みまもりプランの人だけ（大きな事案と、登録した分野の事案）
// B 続報：登録している人だけ、5つの条件のときだけ（見舞金の発表・申請開始・期限前・対象者の変更や訂正・詐欺の注意喚起）
// D 無料：速報は月1件まで（見舞金ありの速報と B の1・2は無制限）、期限前は3日前に1回。有料：A・B すべて、期限は7日前と前日
// E 1人1日1通まで（同じ日の分は1通にまとめる）。有料の期限前日と訂正だけは例外
// F 続報：中身（金額・対象・手続き・期限・件数）が前に送ったものと同じなら送らない。同じ事案の2通目からはその日は送らず、
//   当日分を1通にまとめて次に回す（訂正は例外で、すぐ送る）
import { json, jstDate, jstMonth, nowIso } from "./util.js";
import { lineCall, liveDelivery, operatorPush, text } from "./line.js";
import { AFTER_LAUNCH_OK, beforeLaunch, ensureLaunched } from "./launch.js";
import { deliveryGate, shutdownState } from "./shutdown.js";
import { enqueue, enqueueMerged, pushNow } from "./outbox.js";
import { sameCategoryIds, serviceNames } from "./public.js";

// kind ごとの届け先。free: 無料の人に届けるか（"capA"＝月1件まで）、prio: 無料の人の順位（A13）、exempt: 1日1通の例外
// 公式で見舞金・補償ありと確認したが、1人あたりの額がないとき（「あなたの状況」で額を出さず、合計に入れない）
export const AMOUNT_STATES = new Set(["未定", "一律の額なし"]);

export const KINDS = {
  flash: { free: "capA", prio: 4, ask: true, buttons: false },
  safe: { free: "capA", prio: 4 },
  leak: { free: "capA", prio: 4 },                       // 以前の名前
  alert: { free: true, prio: 2 },                        // 以前の名前（見舞金の発表）
  followup_compensation: { free: true, prio: 2 },
  followup_application: { free: true, prio: 2 },
  followup_eligibility: { free: false },
  followup_scam: { free: false },
  followup_correction: { free: true, prio: 1, exempt: true },   // 訂正は有料と同じ順位
  correction: { free: true, prio: 1, exempt: true },
  reminder: { free: false, notDone: true },
  reminder_eve: { free: false, notDone: true, exempt: true },
  reminder_free: { free: true, paid: false, prio: 3, notDone: true },
  followup_lawsuit: { free: false },                     // 集団訴訟の原告募集（弁護団などの公式ページの事実だけ。有料の人へ）
  press_notice: { free: true, prio: 2 },                 // 運営者の確認が24時間ない事案の、金額なしの案内（1回だけ。続報と同じ扱い）
};
// 訂正：無料・有料にかかわらず、前のお知らせを受け取った全員に送る（受け取った記録がない古い事案は、登録している人へ）
export const CORRECTION_KINDS = new Set(["followup_correction", "correction"]);
// 続報のまとまり（F）。同じまとまりで中身が同じなら送らない。訂正・速報・期限前の知らせは入れない
export const FOLLOWUP_GROUP = {
  alert: "money", followup_compensation: "money", followup_application: "money", followup_eligibility: "money", press_notice: "money",
  followup_scam: "scam", followup_lawsuit: "lawsuit",
};
// 続報の中身：金額・対象・手続き・期限・件数（と見舞金の有無）
const CONTENT_FIELDS = ["compensation_status", "amount_yen", "amount_text", "eligibility", "who_is_affected", "application_required", "application_url", "deadline", "affected_count"];
export const followupPrint = (record = {}) => JSON.stringify(CONTENT_FIELDS.map((f) => record[f] ?? null));
const ID_OK = /^[A-Za-z0-9_.:-]{1,120}$/;

// 前のお知らせを受け取った人（19時のまとめ送りを待っている人を含む。ブロックした人を除く）
export async function recipientsOf(env, incidentIds) {
  const ids = [...new Set(incidentIds.filter((i) => ID_OK.test(i || "")))].slice(0, 10);
  if (!ids.length) return [];
  const inIds = `(${ids.map(() => "?").join(",")})`;
  return (await env.DB.prepare(
    `SELECT DISTINCT u.user_id, u.plan FROM users u WHERE u.blocked = 0 AND (` +
    `EXISTS (SELECT 1 FROM incident_recipients r WHERE r.user_id = u.user_id AND r.incident_id IN ${inIds}) OR ` +
    `EXISTS (SELECT 1 FROM outbox o WHERE o.user_id = u.user_id AND o.status = 'queued' AND o.incident_id IN ${inIds}))`
  ).bind(...ids, ...ids).all()).results;
}
const STATUS_BUTTON_KINDS = new Set(["alert", "followup_compensation", "followup_application", "reminder", "reminder_eve"]);

export async function deliver(req, env) {
  const b = await req.json();
  const { incident_id, service_id, kind, free_text, paid_text, record = {} } = b;
  // ページは変わったが、お金に関わる言葉は増えていない：「受付中」の更新日だけ変える（追加 D の3）
  if (kind === "touch") {
    await env.DB.prepare("UPDATE incidents SET updated_at = ? WHERE id = ?").bind(nowIso(), incident_id).run();
    return json({ touched: true });
  }
  // 関係するサービス（委託先経由・グループのブランド・あとから登録できる会社に入れた同じ会社）。公式に確認できたものだけが pipeline から来る
  const sids = [...new Set([service_id, ...(Array.isArray(b.service_ids) ? b.service_ids : [])].filter((s) => /^[a-z0-9_-]{1,40}$/.test(s || "")))].slice(0, 20);
  // 事案をほかのサービスにもひもづけるだけ（文面・金額は変えない。だれにも送らない）
  if (kind === "link") {
    if (!(await env.DB.prepare("SELECT 1 FROM incidents WHERE id = ?").bind(incident_id).first())) return json({ linked: 0 });
    await env.DB.batch(sids.map((s) => env.DB.prepare("INSERT OR IGNORE INTO incident_services (incident_id, service_id) VALUES (?, ?)").bind(incident_id, s)));
    return json({ linked: sids.length });
  }
  const k = KINDS[kind];
  if (!k) return json({ error: "unknown kind" }, 400);
  // 公開より前に確かめた事案か（この下で事案の行を書く前に見る）
  const launched = liveDelivery(env) ? await ensureLaunched(env) : null;
  const preLaunch = await beforeLaunch(env, incident_id, launched);
  if (!kind.startsWith("reminder")) {
    const money = record.money_pending ? null : record;
    await env.DB.prepare(
      "INSERT INTO incidents (id, service_id, official_url, deadline, free_text, paid_text, kind, updated_at, comp_status, big, ask_text, answer_text, flashed_at, " +
      "unsure_text, published, announced_at, noticed_at, amount_yen, amount_text, app_required, money_pending, ended, conditions, review_pending, amount_state, first_seen_at) " +
      "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET deadline = COALESCE(excluded.deadline, incidents.deadline), " +
      "free_text = COALESCE(NULLIF(excluded.free_text, ''), incidents.free_text), paid_text = COALESCE(NULLIF(excluded.paid_text, ''), incidents.paid_text), " +
      "kind = excluded.kind, updated_at = excluded.updated_at, comp_status = COALESCE(excluded.comp_status, incidents.comp_status), " +
      "big = MAX(incidents.big, excluded.big), ask_text = COALESCE(NULLIF(excluded.ask_text, ''), incidents.ask_text), " +
      "answer_text = COALESCE(NULLIF(excluded.answer_text, ''), incidents.answer_text), flashed_at = COALESCE(incidents.flashed_at, excluded.flashed_at), " +
      "unsure_text = COALESCE(NULLIF(excluded.unsure_text, ''), incidents.unsure_text), published = COALESCE(incidents.published, excluded.published), " +
      "announced_at = COALESCE(excluded.announced_at, incidents.announced_at), noticed_at = COALESCE(incidents.noticed_at, excluded.noticed_at), " +
      "amount_yen = CASE WHEN excluded.money_pending = 1 THEN incidents.amount_yen ELSE excluded.amount_yen END, " +
      "amount_text = CASE WHEN excluded.money_pending = 1 THEN incidents.amount_text ELSE excluded.amount_text END, " +
      "app_required = CASE WHEN excluded.money_pending = 1 THEN incidents.app_required ELSE excluded.app_required END, " +
      "money_pending = excluded.money_pending, ended = MAX(incidents.ended, excluded.ended), " +
      "conditions = CASE WHEN excluded.money_pending = 1 THEN incidents.conditions ELSE excluded.conditions END, " +
      // 公式で見舞金ありと確認したが1人あたりの額がない（未定・一律の額なし）。額が分かったら消す
      "amount_state = CASE WHEN excluded.money_pending = 1 THEN incidents.amount_state WHEN excluded.amount_yen IS NOT NULL THEN NULL ELSE COALESCE(excluded.amount_state, incidents.amount_state) END, " +
      // 運営者の確認待ち：pipeline が review_pending を渡したときだけ変える
      "review_pending = CASE WHEN ? IS NULL THEN incidents.review_pending ELSE excluded.review_pending END"
    ).bind(incident_id, service_id, record.official_url || "", (money && money.deadline) || null, free_text || paid_text || "", paid_text || free_text || "", kind, nowIso(),
      record.money_pending ? null : (record.compensation_status || null), b.big ? 1 : 0, b.ask_text || "", b.answer_text || "", kind === "flash" && !b.silent ? nowIso() : null,
      b.unsure_text || "", b.published || null, b.announced_at || null, b.noticed_at || null,
      money && Number.isInteger(money.amount_yen) ? money.amount_yen : null, (money && money.amount_text) || null,
      money && typeof money.application_required === "boolean" ? (money.application_required ? 1 : 0) : null,
      record.money_pending ? 1 : 0, record.retracted || record.compensation_status === "終了" ? 1 : 0,
      money && (money.eligibility || money.who_is_affected) && !/^(全て|すべて|全)(の)?(お客様|会員|利用者)$/.test(money.eligibility || money.who_is_affected) ? 1 : 0,
      b.review_pending ? 1 : 0, money && AMOUNT_STATES.has(money.amount_state) ? money.amount_state : null, nowIso(), typeof b.review_pending === "boolean" ? 1 : null).run();
    if (sids.length) {
      await env.DB.batch(sids.map((s) => env.DB.prepare("INSERT OR IGNORE INTO incident_services (incident_id, service_id) VALUES (?, ?)").bind(incident_id, s)));
    }
    const ev = b.evidence;
    if (ev && typeof ev.url === "string" && /^https:\/\//.test(ev.url)) {
      const quotes = Object.fromEntries(Object.entries(ev.quotes || {}).filter(([, v]) => typeof v === "string").slice(0, 30).map(([q, v]) => [q.slice(0, 40), v.slice(0, 200)]));
      await env.DB.prepare("INSERT INTO incident_evidence (incident_id, url, fetched_at, page_hash, quotes, money_ok, at) VALUES (?, ?, ?, ?, ?, ?, ?)")
        .bind(incident_id, ev.url.slice(0, 500), String(ev.fetched_at || "").slice(0, 40), String(ev.page_hash || "").slice(0, 80), JSON.stringify(quotes), ev.money_ok ? 1 : 0, nowIso()).run();
    }
  }
  // 初期データの取り込み（⑧）：事案を「受付中」で見られるようにするだけで、だれにも送らない
  if (b.silent) return json({ saved: true, paid: 0, free: 0 });
  if (!liveDelivery(env)) {
    await recordDryRun(env, { incident_id, service_id, kind });
    return json({ paid: 0, free: 0, dry_run: true });
  }
  if (preLaunch && !AFTER_LAUNCH_OK.has(kind)) {
    // 公開より前に確かめた事案：push しない（「あなたの状況」「受付中」で見られる）
    await recordDelivery(env, { incident_id, service_id, kind, dry_run: 1 });
    return json({ paid: 0, free: 0, held: "before_launch" });
  }
  const gate = deliveryGate(await shutdownState(env));
  if (!gate.all) return json({ paid: 0, free: 0, ended: true });
  if (CORRECTION_KINDS.has(kind)) {
    // 前のお知らせ（この事案と、続きの前の事案）を受け取った全員へ。無料・有料の別なく、1日1通の例外ですぐ送る
    const prior = [incident_id, ...(Array.isArray(b.prior_ids) ? b.prior_ids : [])];
    const got = await recipientsOf(env, prior);
    if (got.length) {
      const entries = got.map((r) => ({ user_id: r.user_id, priority: 1, paid: r.plan === "paid",
        text: r.plan === "paid" ? paid_text || free_text : free_text || paid_text, qr: null })).filter((e) => e.text);
      const r = await pushNow(env, entries, { kind, incident_id, service_id, exempt: true });
      return json({ paid: entries.filter((e) => e.paid).length, free: entries.filter((e) => !e.paid).length, to: "recipients", ...r });
    }
  }
  // F：中身が変わらない続報は送らない。同じ事案の続報をきょうすでに送っていたら、当日分は1通にまとめて次に回す
  const grp = FOLLOWUP_GROUP[kind];
  let mergeDay = false;
  if (grp) {
    const fp = followupPrint(record);
    const prev = await env.DB.prepare("SELECT fp FROM followup_sent WHERE incident_id = ? AND grp = ?").bind(incident_id, grp).first("fp");
    if (prev === fp) return json({ paid: 0, free: 0, skipped: "unchanged" });
    const today = jstDate();
    mergeDay = !!(await env.DB.prepare("SELECT 1 FROM followup_sent WHERE incident_id = ? AND day = ?").bind(incident_id, today).first());
    await env.DB.prepare("INSERT INTO followup_sent (incident_id, grp, fp, day, at) VALUES (?, ?, ?, ?, ?) " +
      "ON CONFLICT(incident_id, grp) DO UPDATE SET fp = excluded.fp, day = excluded.day, at = excluded.at")
      .bind(incident_id, grp, fp, today, nowIso()).run();
  }
  const month = jstMonth();
  const compensation =record.compensation_status === "あり" || record.has_compensation === true;
  const capA = k.free === "capA" && !compensation;       // 見舞金ありの速報は B-1 と同じく無制限
  const freePrio = kind === "flash" && compensation ? 2 : k.prio;
  const inList = `(${sids.map(() => "?").join(",")})`;
  const notUsing = " AND NOT EXISTS (SELECT 1 FROM flash_answers a WHERE a.user_id = u.user_id AND a.incident_id = ? AND a.answer = 'not_using')";
  const notDone = k.notDone ? " AND NOT EXISTS (SELECT 1 FROM statuses t WHERE t.user_id = u.user_id AND t.incident_id = ? AND t.status IN ('applied','not_eligible'))" : "";
  const registered = (await env.DB.prepare(
    `SELECT u.user_id, u.plan, u.free_leak_month FROM users u WHERE u.blocked = 0 AND EXISTS (SELECT 1 FROM user_services s WHERE s.user_id = u.user_id AND s.service_id IN ${inList})` + notUsing + notDone
  ).bind(...sids, incident_id, ...(k.notDone ? [incident_id] : [])).all()).results;
  const entries = [];
  const freeOk = (r) => gate.free && k.free && (!capA || r.free_leak_month !== month);
  const statusQr = STATUS_BUTTON_KINDS.has(kind) ? `status:${incident_id}` : null;
  for (const r of registered) {
    if (r.plan === "paid" && k.paid !== false) { if (paid_text || free_text) entries.push({ user_id: r.user_id, priority: 1, text: paid_text || free_text, qr: statusQr, paid: true }); }
    else if (r.plan !== "paid" && freeOk(r) && free_text) entries.push({ user_id: r.user_id, priority: freePrio, text: free_text, qr: null, capA });
  }
  // 登録していない人に「使っていますか」と聞く（答えた人・登録を済ませていない人には聞かない）
  // みまもりプランの人だけ：大きな事案＋登録した分野（同じ category）の事案（追加 B の3）。無料版には聞かない（通知を減らすため）
  if (k.ask && b.ask_text) {
    const cat = b.big ? [] : await sameCategoryIds(env, sids);
    if (b.big || cat.length) {
      const catSql = b.big ? " AND u.plan = 'paid'" : ` AND u.plan = 'paid' AND EXISTS (SELECT 1 FROM user_services c WHERE c.user_id = u.user_id AND c.service_id IN (${cat.map(() => "?").join(",")}))`;
      const others = (await env.DB.prepare(
        "SELECT u.user_id, u.plan, u.free_leak_month FROM users u WHERE u.blocked = 0 AND u.registered_at IS NOT NULL " +
        `AND NOT EXISTS (SELECT 1 FROM user_services s WHERE s.user_id = u.user_id AND s.service_id IN ${inList}) ` +
        "AND NOT EXISTS (SELECT 1 FROM flash_answers a WHERE a.user_id = u.user_id AND a.incident_id = ?)" + catSql
      ).bind(...sids, incident_id, ...cat).all()).results;
      for (const r of others) {
        if (r.plan === "paid") entries.push({ user_id: r.user_id, priority: 1, text: b.ask_text, qr: `ask:${incident_id}`, paid: true });
      }
    }
  }
  // 有料の人と訂正はすぐ。無料版は1日1回まとめて（19時。追加 B の3）。A13 の順位と枠のルールはまとめ送りでもそのまま
  // F：同じ事案の続報をきょうすでに送っていたら、だれにもすぐには送らず、待っている分に1通にまとめる
  const immediate = mergeDay ? [] : entries.filter((e) => e.paid || k.exempt);
  const later = mergeDay ? entries : entries.filter((e) => !e.paid && !k.exempt);
  const r = await pushNow(env, immediate, { kind, incident_id, service_id, exempt: !!k.exempt, merge: !!grp });
  if (later.length) await (grp ? enqueueMerged : enqueue)(env, later, { kind, incident_id });

  // 無料の速報は月1件まで：実際に届けた人（またはまとめ送りに入れた人）の月を記録する
  const capped = entries.filter((e) => e.capA).map((e) => e.user_id);
  for (let i = 0; i < capped.length; i += 90) {
    const ids = capped.slice(i, i + 90);
    await env.DB.prepare(`UPDATE users SET free_leak_month = ? WHERE user_id IN (${ids.map(() => "?").join(",")})`).bind(month, ...ids).run();
  }
  return json({ paid: entries.filter((e) => e.paid).length, free: entries.filter((e) => !e.paid).length, ...r, queued: (r.queued || 0) + later.length });
}

async function recordDryRun(env, d) {
  await recordDelivery(env, { ...d, dry_run: 1 });
}

// 配信ごとの記録（A3）。件数・種類・対象サービスだけ（だれに送ったかは残さない）
export async function recordDelivery(env, d) {
  await env.DB.prepare(
    "INSERT INTO deliveries (at, day, incident_id, service_id, kind, priority, paid_users, free_users, messages, queued, dry_run) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
  ).bind(nowIso(), jstDate(), d.incident_id || null, d.service_id || null, d.kind, d.priority ?? null, d.paid_users || 0, d.free_users || 0, d.messages || 0, d.queued || 0, d.dry_run || 0).run();
}

export async function notifyOperator(req, env) {
  const { text: t, quiet } = await req.json();
  await operatorPush(env, t, { quiet: quiet === true });   // quiet：急ぎでない知らせ（ダッシュボードの記録だけ）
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

// 運営者の誤りの訂正（Actions の correct → scripts/correct.py）。その事案のサービスを登録している人だけに送る。
// execute なしは送る相手の人数と事案の情報を返すだけ。文面は pipeline/templates.py の own_correction だけ（【訂正】で始まり公式発表の URL を含む）
export async function correctIncident(req, env, now = new Date()) {
  const { incident_id: id, text: body, execute, ref_incident_id: refId, once_key: onceKey } = await req.json();
  // 事案の id か、送ったお知らせに載っている公式発表の URL で探す
  const inc = id ? await env.DB.prepare("SELECT id, service_id, official_url FROM incidents WHERE id = ? OR official_url = ? ORDER BY updated_at DESC LIMIT 1").bind(String(id), String(id)).first() : null;
  if (!inc) return json({ error: "not found" }, 404);
  // 最新の公式発表（おわびと訂正で案内する。同じサービスの事案だけ）
  const ref = refId ? await env.DB.prepare("SELECT id, service_id, official_url, amount_yen, amount_text, announced_at, published FROM incidents WHERE id = ?").bind(String(refId)).first() : null;
  if (refId && (!ref || ref.service_id !== inc.service_id)) return json({ error: "bad ref" }, 400);
  const more = (await env.DB.prepare("SELECT service_id FROM incident_services WHERE incident_id = ?").bind(inc.id).all()).results.map((r) => r.service_id);
  const sids = [...new Set([inc.service_id, ...more])];
  // 前のお知らせを受け取った全員（無料・有料の別なく）。受け取った記録がない古い事案は、登録している人へ
  const got = (await recipientsOf(env, [inc.id])).map((r) => r.user_id);
  const ids = got.length || refId ? got : (await env.DB.prepare(
    `SELECT DISTINCT u.user_id FROM users u JOIN user_services s ON s.user_id = u.user_id WHERE u.blocked = 0 AND s.service_id IN (${sids.map(() => "?").join(",")})`
  ).bind(...sids).all()).results.map((r) => r.user_id);
  const names = await serviceNames(env);
  const info = { incident_id: inc.id, service_ids: sids, service_name: names[inc.service_id] || inc.service_id, official_url: inc.official_url, users: ids.length,
    ...(ref ? { ref: { id: ref.id, official_url: ref.official_url, amount_yen: ref.amount_yen, amount_text: ref.amount_text, announced_at: ref.announced_at, published: ref.published } } : {}) };
  if (!execute) return json(info);
  const url = ref ? ref.official_url : inc.official_url;
  if (typeof body !== "string" || !/^【(おわびと)?訂正】/.test(body) || !body.includes(url)) return json({ error: "bad text" }, 400);
  const once = onceKey ? `once:correction:${String(onceKey).slice(0, 80)}` : null;
  if (once && (await env.DB.prepare("SELECT 1 FROM settings WHERE key = ?").bind(once).first())) return json({ ...info, skipped: "already_sent" });
  if (!ids.length) return json({ ...info, sent: 0 });
  if (!liveDelivery(env)) {
    await recordDelivery(env, { kind: "correction", incident_id: inc.id, dry_run: 1, free_users: ids.length });
    return json({ ...info, dry_run: true });
  }
  // 夜中（JST 0〜7時）は送らない：7時以降の見張り（10分ごと）で1回だけ送る
  if (new Date(now.getTime() + 9 * 3600e3).getUTCHours() < 7) {
    await env.DB.prepare("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)")
      .bind(`held_correction:${inc.id}`, JSON.stringify({ ids, body: body.slice(0, 4900), incident_id: inc.id, once }), nowIso()).run();
    return json({ ...info, scheduled: "07:00" });
  }
  await sendCorrection(env, { ids, body, incident_id: inc.id, once });
  return json({ ...info, sent: ids.length });
}

async function sendCorrection(env, { ids, body, incident_id, once }) {
  for (let i = 0; i < ids.length; i += 500) {
    await lineCall(env, "/message/multicast", { to: ids.slice(i, i + 500), messages: [text(body.slice(0, 4900))], customAggregationUnits: ["correction"] });
  }
  await recordDelivery(env, { kind: "correction", incident_id, free_users: ids.length, messages: ids.length });
  if (once) await env.DB.prepare("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)").bind(once, String(ids.length), nowIso()).run();
}

// 夜中に頼まれた訂正を、7時以降に1回だけ送る（cron の10分ごと）
export async function flushHeldCorrections(env, now = new Date()) {
  if (new Date(now.getTime() + 9 * 3600e3).getUTCHours() < 7) return 0;
  const rows = (await env.DB.prepare("SELECT key, value FROM settings WHERE key LIKE 'held_correction:%'").all()).results;
  let n = 0;
  for (const r of rows) {
    await env.DB.prepare("DELETE FROM settings WHERE key = ?").bind(r.key).run();     // 先に消す（2回送らない）
    const h = JSON.parse(r.value);
    if (h.once && (await env.DB.prepare("SELECT 1 FROM settings WHERE key = ?").bind(h.once).first())) continue;
    if (!liveDelivery(env) || !h.ids || !h.ids.length) continue;
    await sendCorrection(env, h);
    n += h.ids.length;
  }
  return n;
}

// 過去の報（同じ漏えいの、記録済みの最新の発表より古い公式ページ）：「受付中」「あなたの状況」などから外し、待っているお知らせも送らない。
// 受け取った人の記録（incident_recipients）は残す（おわびと訂正の送り先にするため）
export async function pastReport(req, env) {
  const b = await req.json().catch(() => null);
  const id = b && typeof b.incident_id === "string" && ID_OK.test(b.incident_id) ? b.incident_id : null;
  if (!id) return json({ error: "bad request" }, 400);
  const skipped = await env.DB.prepare("UPDATE outbox SET status = 'skipped' WHERE status = 'queued' AND incident_id = ?").bind(id).run();
  await env.DB.batch([
    env.DB.prepare("DELETE FROM incident_services WHERE incident_id = ?").bind(id),
    env.DB.prepare("DELETE FROM followup_sent WHERE incident_id = ?").bind(id),
    env.DB.prepare("DELETE FROM incidents WHERE id = ?").bind(id),
  ]);
  return json({ ok: true, skipped_queued: (skipped.meta && skipped.meta.changes) || 0 });
}
