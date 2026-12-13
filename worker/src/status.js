// 登録したサービスの「進行中の事案」（next-batch.md 追加 A の3）と「あなたの状況」（追加 B の1）
import { jstDate, logEvent } from "./util.js";
import { config } from "./config.js";
import { serviceNames } from "./public.js";
import { maybeUpsell } from "./upsell.js";

// 進行中：見舞金・補償が受付中か検討中で期限前、または公式発表から90日以内
export const ONGOING_DAYS = 90;

const inList = (ids) => `(${ids.map(() => "?").join(",")})`;

// 事案と、関係するサービス（incident_services。古い事案は incidents.service_id だけ）
const linked = (ids) =>
  `(i.service_id IN ${inList(ids)} OR EXISTS (SELECT 1 FROM incident_services x WHERE x.incident_id = i.id AND x.service_id IN ${inList(ids)}))`;

export async function ongoingFor(env, serviceIds, { exclude = null, limit = 3, now = new Date() } = {}) {
  const ids = [...new Set(serviceIds)].filter(Boolean).slice(0, 60);
  if (!ids.length) return [];
  const today = jstDate(now);
  const since = jstDate(new Date(now.getTime() - ONGOING_DAYS * 864e5));
  return (await env.DB.prepare(
    `SELECT i.* FROM incidents i WHERE ${linked(ids)} AND i.ended = 0 AND i.kind != 'followup_lawsuit' AND i.id != ? AND (` +
    "(i.comp_status IN ('あり','検討中') AND (i.deadline IS NULL OR i.deadline >= ?)) OR COALESCE(i.published, substr(i.updated_at, 1, 10)) >= ?) " +
    "ORDER BY i.updated_at DESC LIMIT ?"
  ).bind(...ids, ...ids, exclude || "", today, since, limit).all()).results;
}

// ---- 「あなたの状況」（追加 B の1） ----
export const STATUS_NOTE = "※各社が公表している1人あたりの額です。対象になるかどうかは各社の案内で確認でき、全額を受け取れるとは限りません。";
export const NO_COMP_TEXT = "いま公表されている見舞金はありません。補償はあとから発表されることがあります（例：タイムズカーは発覚から約1か月後に発表）。";
const EXTRA = /最大|追加|特別|上乗せ|別途|条件により|場合は/;
const CASHLIKE = /ポイント|クーポン|券|カード|ギフト|チケット|相当|電子マネー|割引/;

export const REPORTED_LABEL = "報道あり・公式で確認中";
const reportedLine = (d) => `${REPORTED_LABEL}：${d.reported.slice(0, 3).join("・")}（金額は公式で確かめてから合計に入れます）`;
// 公式で見舞金ありと確認したが、1人あたりの額がない事案（額は出さず、合計に入れない）
export const UNDECIDED_LABELS = { "未定": "見舞金あり（金額未定）", "一律の額なし": "補償あり（一律の金額なし）" };
const undecidedLines = (d) => Object.entries(UNDECIDED_LABELS)
  .map(([k, label]) => [label, (d.undecided || []).filter((u) => u.state === k).map((u) => u.name)])
  .filter(([, names]) => names.length).map(([label, names]) => `${label}：${names.slice(0, 3).join("・")}`);

export const yenStr = (n) => `${Number(n).toLocaleString("ja-JP")}円`;

// 1件の見舞金の書き方：「2,000円相当」と「対象条件あり・個別に案内」など
export function compLine(r) {
  const amount = `${yenStr(r.amount_yen)}${!r.amount_text || CASHLIKE.test(r.amount_text) ? "相当" : ""}`;
  const notes = [];
  if (r.conditions) notes.push("対象条件あり");
  if (r.app_required === 1) notes.push(`手続きが必要・期限 ${r.deadline ? r.deadline.replace(/^(\d{4})-(\d{2})-(\d{2})$/, (_, y, m, d) => `${Number(m)}月${Number(d)}日`) : "未公表"}`);
  else if (r.app_required === 0) notes.push("個別に案内");
  if (r.amount_text && EXTRA.test(r.amount_text)) notes.push("条件により追加あり");
  return { amount, notes: notes.join("・") };
}

// 利用者の状況。serviceIds を渡せば（LIFF の完了画面など）それで数える
export async function statusData(env, uid, { now = new Date(), names = {}, serviceIds = null } = {}) {
  const ids = serviceIds || (await env.DB.prepare("SELECT service_id FROM user_services WHERE user_id = ?").bind(uid).all()).results.map((r) => r.service_id);
  const empty = { items: [], total: 0, considering: [], reported: [], undecided: [], leaks12: 0, services: ids.length, apply: [] };
  if (!ids.length) return empty;
  const today = jstDate(now);
  const year = jstDate(new Date(now.getTime() - 365 * 864e5));
  const rows = (await env.DB.prepare(
    `SELECT i.*, (SELECT x.service_id FROM incident_services x WHERE x.incident_id = i.id AND x.service_id IN ${inList(ids)} LIMIT 1) AS mine ` +
    `FROM incidents i WHERE ${linked(ids)} AND i.kind != 'followup_lawsuit' ORDER BY i.updated_at DESC LIMIT 200`
  ).bind(...ids, ...ids, ...ids).all()).results;
  const name = (r) => names[r.mine || r.service_id] || r.mine || r.service_id;
  const seen = new Set();
  const items = [], considering = [], reported = [], undecided = [];
  for (const r of rows) {
    const key = r.mine || r.service_id;
    const open = !r.ended && (!r.deadline || r.deadline >= today);
    // 報道に金額が出ているが運営者の確認待ち：「報道あり・公式で確認中」とだけ出し、合計に入れない
    if (open && r.review_pending) {
      if (!reported.includes(name(r))) reported.push(name(r));
      seen.add(r.id);
      continue;
    }
    if (open && r.comp_status === "あり" && !r.money_pending && Number.isInteger(r.amount_yen) && r.amount_yen > 0 && !seen.has(r.id)) {
      seen.add(r.id);
      items.push({ id: r.id, service_id: key, name: name(r), yen: r.amount_yen, app_required: r.app_required, deadline: r.deadline, ...compLine(r) });
    } else if (open && r.comp_status === "あり" && !r.money_pending && UNDECIDED_LABELS[r.amount_state] && !Number.isInteger(r.amount_yen) && !seen.has(r.id)) {
      seen.add(r.id);
      if (!undecided.some((u) => u.name === name(r) && u.state === r.amount_state)) undecided.push({ name: name(r), state: r.amount_state });
    } else if (open && r.comp_status === "検討中" && !considering.includes(name(r))) {
      considering.push(name(r));
    }
  }
  const leaks12 = new Set(rows.filter((r) => (r.published || r.updated_at.slice(0, 10)) >= year && r.kind !== "followup_lawsuit").map((r) => r.id.replace(/-law-.*/, ""))).size;
  return { items, total: items.reduce((a, b) => a + b.yen, 0), considering, reported, undecided, leaks12, services: ids.length, apply: items.filter((i) => i.app_required === 1) };
}

// 「受付中」で状況の下に並べる事案：登録したサービスの、受付中の見舞金・補償と30日以内の発表（続報で送らなかった変化もここで見られる）
export async function menuRows(env, ids) {
  if (!ids.length) return [];
  const inIds = inList(ids);
  return (await env.DB.prepare(
    `SELECT i.* FROM incidents i WHERE (i.service_id IN ${inIds} OR EXISTS (SELECT 1 FROM incident_services x WHERE x.incident_id = i.id AND x.service_id IN ${inIds})) AND i.ended = 0 AND (` +
    "((i.comp_status = 'あり' OR (i.comp_status IS NULL AND i.kind NOT IN ('leak','safe','flash'))) AND (i.deadline IS NULL OR i.deadline >= date('now'))) " +
    "OR i.updated_at >= datetime('now', '-30 days')) ORDER BY i.updated_at DESC LIMIT 3"
  ).bind(...ids, ...ids).all()).results;
}

// 運営者の確認用（POST /api/status-preview、DELIVER_TOKEN が要る）：指定したサービスを登録した人に「受付中」で出る文面。利用者のデータは使わない
export async function statusPreview(req, env) {
  const body = await req.json().catch(() => ({}));
  const ids = [...new Set((body.service_ids || []).map(String))].filter((s) => /^[a-z0-9-]{1,40}$/.test(s)).slice(0, 10);
  const names = await serviceNames(env);
  const data = await statusData(env, null, { names, serviceIds: ids });
  const rows = await menuRows(env, ids);
  return new Response(JSON.stringify({ status: statusText(data), items: data.items,
    rows: rows.map((r) => ({ id: r.id, service_id: r.service_id, free_text: r.free_text })) }), { headers: { "content-type": "application/json; charset=utf-8" } });
}

// 文字だけの形（Flex が出せないところ・テスト・altText）
export function statusText(d, { showTotal = true } = {}) {
  const lines = ["あなたが登録したサービスで", "公表されている見舞金・お詫び", ""];
  if (d.items.length) {
    for (const i of d.items) lines.push(`${i.name}　${i.amount}${i.notes ? `　${i.notes}` : ""}`);
    if (showTotal) lines.push("─────────", `公表額の合計　${yenStr(d.total)}`, STATUS_NOTE);
    else lines.push(STATUS_NOTE);
  } else {
    lines.push(NO_COMP_TEXT);
  }
  if ((d.reported || []).length) lines.push("", reportedLine(d));
  for (const l of undecidedLines(d)) lines.push(l);
  lines.push("");
  if (d.considering.length) lines.push(`補償を検討中と発表：${d.considering.length}件（${d.considering.slice(0, 3).join("・")}）`);
  lines.push(`過去12か月に公表された漏えい：${d.leaks12}件`);
  return lines.join("\n");
}

// LINE の Flex メッセージ（合計は大きく。注意書きは合計のすぐ下に、本文と同じ大きさで）
export function statusFlex(d, { showTotal = true } = {}) {
  const t = (text, o = {}) => ({ type: "text", text, wrap: true, size: "md", color: "#1f2a28", ...o });
  const body = [t("あなたが登録したサービスで", { size: "sm", color: "#55615e" }), t("公表されている見舞金・お詫び", { weight: "bold" })];
  if (d.items.length) {
    for (const i of d.items) {
      body.push({ type: "box", layout: "vertical", margin: "md", contents: [
        { type: "box", layout: "baseline", contents: [t(i.name, { flex: 3 }), t(i.amount, { flex: 2, align: "end", weight: "bold" })] },
        ...(i.notes ? [t(i.notes, { color: "#55615e" })] : []),
      ] });
    }
    if (showTotal) {
      body.push({ type: "separator", margin: "lg" });
      body.push({ type: "box", layout: "baseline", margin: "lg", contents: [t("公表額の合計", { flex: 3, weight: "bold" }), t(yenStr(d.total), { flex: 3, size: "xxl", weight: "bold", align: "end" })] });
      body.push(t(STATUS_NOTE, { margin: "sm" }));
    } else {
      body.push(t(STATUS_NOTE, { margin: "md" }));
    }
  } else {
    body.push(t(NO_COMP_TEXT, { margin: "md" }));
  }
  if ((d.reported || []).length) body.push(t(reportedLine(d), { margin: "lg", size: "sm" }));
  for (const l of undecidedLines(d)) body.push(t(l, { margin: "sm", size: "sm" }));
  if (d.considering.length) body.push(t(`補償を検討中と発表：${d.considering.length}件（${d.considering.slice(0, 3).join("・")}）`, { margin: "lg", size: "sm" }));
  body.push(t(`過去12か月に公表された漏えい：${d.leaks12}件`, { margin: d.considering.length ? "sm" : "lg", size: "sm" }));
  return { type: "flex", altText: statusText(d, { showTotal }).slice(0, 380), contents: { type: "bubble", body: { type: "box", layout: "vertical", contents: body } } };
}

// 合計の分布（ダッシュボード用。金額そのものは残さず、区分だけ）
export const totalBucket = (n) => (n <= 0 ? "0" : n < 1000 ? "1-999" : n < 3000 ? "1000-2999" : n < 5000 ? "3000-4999" : n < 10000 ? "5000-9999" : "10000+");

// 「あなたの状況」を作り、見たことを記録し、出してよい有料の案内を添える
export async function statusCard(env, uid, { now = new Date(), log = true } = {}) {
  const names = await serviceNames(env);
  const data = await statusData(env, uid, { now, names });
  const showTotal = (config.features || {}).status_total !== false;
  if (log) await logEvent(env, uid, "status_view", { bucket: showTotal ? totalBucket(data.total) : "off", items: data.items.length });
  const upsells = [];
  const first = !(await env.DB.prepare("SELECT 1 FROM upsells WHERE user_id = ? AND type = 'status_first'").bind(uid).first());
  const push = async (type, v) => { const u = await maybeUpsell(env, uid, type, v, now); if (u) upsells.push(u); };
  if (first) await push("status_first");
  if (data.apply.length) await push("apply_needed", { count: data.apply.length, label: data.apply.slice(0, 2).map((i) => `${i.name}・${i.amount}`).join("、") });
  else if (!data.items.length) await push("no_comp");
  // 同じ返信に案内が重ならないよう、いちばん具体的なもの1つだけ
  const one = upsells.length > 1 ? [upsells.at(-1)] : upsells;
  return { data, showTotal, text: statusText(data, { showTotal }), message: statusFlex(data, { showTotal }), upsells: one };
}
