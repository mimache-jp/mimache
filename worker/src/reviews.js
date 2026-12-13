// 運営者の確認待ち（公式ページを自動で読めない「金額あり」の事案）。
// - pipeline が見つけたら POST /api/reviews で置き、運営者の LINE には短い知らせだけを送る（公式ページの確認は Claude（チャット側）が行う。静かな時間でも送る）
// - Claude の確認と合わなかったとき（card）だけ、ボタンつきの Flex を送る（予備の確かめ方）
// - ボタンは3つ：合っている・送る／金額を直す（LIFF の小さな画面）／違う・送らない
// - ボタンと LIFF は運営者の LINE ユーザーIDだけ。合図は署名つき・1回だけ・72時間まで
// - 決めた内容はここに置くだけ。利用者への配信は pipeline が templates.py のひな形で行う（決めたらすぐ巡回を起動する）
import { hmac, json, nowIso, timingSafeEqual, verifyIdToken } from "./util.js";
import { lineCall } from "./line.js";
import { config } from "./config.js";
import { dispatch } from "./pipeline.js";

export const TOKEN_HOURS = 72;
export const RENOTIFY_HOURS = 12;
export const MAX_NOTIFY = 4;                      // 最初の1回＋知らせ直し3回
export const ACTIONS = { ok: "合っている・送る", edit: "金額を直す", reject: "違う・送らない" };
const OPEN = "open";
const FINAL = new Set(["sent", "canceled", "test_done", "rejected_done"]);
const ID_RE = /^[a-z0-9-]{4,60}$/;

const signKey = (env) => `review:${env.DELIVER_TOKEN || ""}`;
const parse = (s, d) => { try { return s ? JSON.parse(s) : d; } catch { return d; } };
const yen = (n) => `${Number(n).toLocaleString("ja-JP")}円`;
export const isOperator = (env, uid) => !!env.OPERATOR_USER_ID && !!uid && uid === env.OPERATOR_USER_ID;

// 公式ドメインかどうか（https で、ホストが公式ドメインそのものかそのサブドメイン）。pipeline も送る前に verify.domain_ok で確かめ直す
export function officialUrlOk(url, domains) {
  try {
    const u = new URL(String(url));
    if (u.protocol !== "https:" || u.username || u.password) return false;
    const h = u.hostname.toLowerCase();
    return (domains || []).some((d) => d && (h === d || h.endsWith(`.${d}`)));
  } catch {
    return false;
  }
}

// ---- 合図（1回だけ・72時間・署名つき） ----

export async function newToken(env, reviewId, action, nowMs = Date.now()) {
  const id = crypto.randomUUID().replace(/-/g, "").slice(0, 24);
  const exp = Math.floor(nowMs / 1000) + TOKEN_HOURS * 3600;
  const sig = (await hmac(signKey(env), `${id}.${reviewId}.${action}.${exp}`)).slice(0, 32);
  await env.DB.prepare("INSERT INTO review_tokens (token, review_id, action, exp) VALUES (?, ?, ?, ?)").bind(id, reviewId, action, exp).run();
  return `${id}.${exp}.${sig}`;
}

// 合図を確かめる。use=true なら使ったことにする（2回目からは使えない）。正しければ { review_id, action }
export async function checkToken(env, token, { use = false, action = null, nowMs = Date.now() } = {}) {
  if (!env.DELIVER_TOKEN) return null;
  const [id, expS, sig] = String(token || "").split(".");
  const exp = Number(expS);
  if (!id || !exp || !sig || exp < nowMs / 1000) return null;
  const row = await env.DB.prepare("SELECT * FROM review_tokens WHERE token = ?").bind(id).first();
  if (!row || row.used_at || row.exp !== exp || (action && row.action !== action)) return null;
  const want = (await hmac(signKey(env), `${id}.${row.review_id}.${row.action}.${exp}`)).slice(0, 32);
  if (!timingSafeEqual(want, sig)) return null;
  if (use) {
    const r = await env.DB.prepare("UPDATE review_tokens SET used_at = ? WHERE token = ? AND used_at IS NULL").bind(nowIso(), id).run();
    if (!r.meta.changes) return null;
  }
  return { review_id: row.review_id, action: row.action };
}

// ---- 運営者に届く Flex ----

export function reviewValues(r) {
  const p = parse(r.proposal, {});
  const d = parse(r.decided, null);
  return { ...p, ...(d || {}), official_url: (d && d.official_url) || r.official_url || null };
}

export function reviewFlex(r, tokens, { renotify = 0 } = {}) {
  const v = reviewValues(r);
  const t = (s, o = {}) => ({ type: "text", text: String(s), wrap: true, size: "sm", color: "#1f2a28", ...o });
  const row = (label, value) => ({ type: "box", layout: "vertical", margin: "md", contents: [t(label, { size: "xs", color: "#55615e" }), t(value || "（なし・送りません）")] });
  const head = r.test ? "【試し・利用者には送りません】" : "";
  const title = r.type === "amount" ? "公式で見舞金ありと確認。金額を読み取れません" : "報道で見舞金・補償の金額が出ています";
  const amount = Number.isInteger(v.amount_yen) ? yen(v.amount_yen) : "";
  const src = r.type === "amount" ? "（公式・報道から）" : "（報道から）";
  const press = (v.press || []).slice(0, 2);
  const urlLabel = { notice: "確認できた公式ページ", list: "公式ドメインのお知らせ一覧", top: "公式サイトのトップ" }[v.url_kind] || "公式サイト";
  const body = [
    t(`${head}${renotify ? `（${renotify}回目の知らせ直し）` : ""}運営者の確認`, { size: "xs", color: "#b4443a", weight: "bold" }),
    t(v.company || r.company, { size: "lg", weight: "bold" }),
    t(title, { color: "#55615e" }),
    row(`金額${src}`, amount || "読み取れません。「金額を直す」で入れてください"),
    row("お知らせに書く公表額", v.amount_text),
    row(`対象${src}`, v.who),
    row(`手続き${src}`, v.procedure),
    row(`期限${src}`, v.deadline),
    row(v.official_url ? urlLabel : "公式URL", v.official_url || "候補がありません。公式ページのURLを、このトークに貼ってください（公式ドメインかをこちらで確かめます）"),
    row("報道機関ごとの額", v.press_amounts || "なし"),
    row("報道", press.length ? press.map((p) => `${p.outlet}${p.yen && p.yen.length ? `（${p.yen.map(yen).join("／")}）` : ""}：${p.url}`).join("\n") : "なし"),
    t("「合っている・送る」で、この金額・公表額・対象・手続き・期限・公式URLをそのまま送ります（「なし」の項目は送りません）。違うところがあれば「金額を直す」で直してから送れます。", { size: "xs", color: "#1f2a28", margin: "lg" }),
    t(`送る相手：登録している人（無料の人には公表額・期限・公式URL、有料の人には対象・手続きも）。押さないときは12時間ごとに知らせ直し、24時間で金額なしの案内を1回だけ送ります。ボタンは${TOKEN_HOURS}時間まで・1回だけ有効です。`, { size: "xxs", color: "#55615e", margin: "lg" }),
  ];
  const button = (action, style) => ({
    type: "button", style, height: "sm", margin: "sm",
    action: action === "edit"
      ? { type: "uri", label: ACTIONS.edit, uri: `https://liff.line.me/${config.liff_id}/review.html?t=${encodeURIComponent(tokens.edit)}` }
      : { type: "postback", label: ACTIONS[action], data: `rv=${tokens[action]}`, displayText: ACTIONS[action] },
  });
  const alt = [`${head}運営者の確認：${v.company || r.company}`, title, amount ? `金額：${amount}` : "", v.official_url ? `公式：${v.official_url}` : "公式URLの候補なし"]
    .filter(Boolean).join("\n").slice(0, 390);
  return {
    type: "flex", altText: alt,
    contents: {
      type: "bubble", size: "mega",
      body: { type: "box", layout: "vertical", contents: body },
      footer: { type: "box", layout: "vertical", contents: [button("ok", "primary"), button("edit", "secondary"), button("reject", "secondary")] },
    },
  };
}

// 運営者への知らせ。ふだんは短い文だけ（公式ページの確認は Claude（チャット側）が行う）。
// buttons=1（Claude の確認と合わなかった・公式URLを貼った）のときだけ、ボタンつきのカード（予備の確かめ方）
export const shortText = (r, renotify = 0) =>
  `${r.test ? "【試し】" : ""}${renotify ? `（${renotify}回目の知らせ直し）` : ""}確認待ち：${r.company}。Claude が確認します（急ぐときはチャットに『確認』と送ってください）`;

async function notify(env, r, renotify = 0, note = "", count = true) {
  let messages;
  if (r.buttons) {
    const tokens = {};
    for (const a of Object.keys(ACTIONS)) tokens[a] = await newToken(env, r.id, a);
    messages = [...(note ? [{ type: "text", text: note.slice(0, 1000) }] : []), reviewFlex(r, tokens, { renotify })];
  } else {
    messages = [{ type: "text", text: shortText(r, renotify) }];
  }
  // 運営者あての知らせは試運転中も届ける。静かな時間（0〜7時）でも送る（見舞金は早さが大事）
  const res = env.OPERATOR_USER_ID ? await lineCall(env, "/message/push", { to: env.OPERATOR_USER_ID, messages }) : null;
  // カード（合わなかった・URLを貼った）は知らせ直しの回数に数えない
  if (count) await env.DB.prepare("UPDATE reviews SET notified_at = ?, notify_count = notify_count + 1 WHERE id = ?").bind(nowIso(), r.id).run();
  return !!(res && res.ok);
}

// 金額などの項目を、受け付けてよい形にそろえる（作るとき・Claude の確認と合わなかったときの差し替え）
function cleanValues(p) {
  return {
    amount_yen: Number.isInteger(p.amount_yen) && p.amount_yen > 0 && p.amount_yen < 1e7 ? p.amount_yen : null,
    amount_text: String(p.amount_text || "").slice(0, 120), who: String(p.who || "").slice(0, 200),
    procedure: String(p.procedure || "").slice(0, 200), deadline: /^\d{4}-\d{2}-\d{2}$/.test(p.deadline || "") ? p.deadline : null,
  };
}

// ---- pipeline から（DELIVER_TOKEN が要る） ----

// POST /api/reviews：新しい確認待ちを置いて運営者に知らせる／renotify：知らせ直す
// card：Claude の確認と合わなかった。合わない点（note）とボタンつきのカードを送る（patch：Claude が読んだ内容をカードに出す）
export async function putReview(req, env) {
  const b = await req.json().catch(() => ({}));
  const id = String(b.id || "");
  if (!ID_RE.test(id)) return json({ error: "bad id" }, 400);
  const cur = await env.DB.prepare("SELECT * FROM reviews WHERE id = ?").bind(id).first();
  if (b.card) {
    if (!cur || cur.status !== OPEN) return json({ skipped: "not_open" });
    const p = parse(cur.proposal, {});
    const next = b.patch ? { ...p, ...cleanValues(b.patch) } : p;
    const official = b.patch && b.patch.official_url && officialUrlOk(b.patch.official_url, p.domains) ? String(b.patch.official_url).slice(0, 500) : cur.official_url;
    await env.DB.prepare("UPDATE reviews SET buttons = 1, proposal = ?, official_url = ? WHERE id = ?").bind(JSON.stringify(next), official, id).run();
    const r = await env.DB.prepare("SELECT * FROM reviews WHERE id = ?").bind(id).first();
    return json({ notified: await notify(env, r, 0, String(b.note || ""), false), card: true });
  }
  if (b.renotify) {
    if (!cur || cur.status !== OPEN) return json({ skipped: "not_open" });
    if (cur.notify_count >= MAX_NOTIFY) return json({ skipped: "max" });
    const ok = await notify(env, cur, cur.notify_count);
    return json({ notified: ok, count: cur.notify_count + 1 });
  }
  if (cur) return json({ exists: true, status: cur.status });
  const sids = (Array.isArray(b.service_ids) ? b.service_ids : []).filter((s) => /^[a-z0-9_-]{1,40}$/.test(s)).slice(0, 20);
  const p = b.proposal || {};
  const domains = (p.domains || []).filter((d) => /^[a-z0-9.-]{3,80}$/.test(d)).slice(0, 10);
  const proposal = {
    company: String(b.company || "").slice(0, 60),
    amount_yen: Number.isInteger(p.amount_yen) && p.amount_yen > 0 && p.amount_yen < 1e7 ? p.amount_yen : null,
    amount_text: String(p.amount_text || "").slice(0, 120), who: String(p.who || "").slice(0, 200),
    procedure: String(p.procedure || "").slice(0, 200), deadline: /^\d{4}-\d{2}-\d{2}$/.test(p.deadline || "") ? p.deadline : null,
    url_kind: ["notice", "list", "top"].includes(p.url_kind) ? p.url_kind : null, domains,
    press: (p.press || []).filter((x) => x && /^https:\/\//.test(x.url || "")).slice(0, 2).map((x) => ({ outlet: String(x.outlet || "").slice(0, 30), url: String(x.url).slice(0, 300),
      yen: (Array.isArray(x.yen) ? x.yen : []).filter((v) => Number.isInteger(v) && v > 0 && v < 1e7).slice(0, 3) })),
    press_amounts: String(p.press_amounts || "").slice(0, 300),
  };
  const official = b.official_url && officialUrlOk(b.official_url, domains) ? String(b.official_url).slice(0, 500) : null;
  if (!proposal.company || !sids.length || !domains.length) return json({ error: "company, service_ids and domains required" }, 400);
  await env.DB.prepare("INSERT INTO reviews (id, type, incident_id, company, service_ids, proposal, official_url, test, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)")
    .bind(id, b.type === "amount" ? "amount" : "press", b.incident_id || null, proposal.company, JSON.stringify(sids), JSON.stringify(proposal), official, b.test ? 1 : 0, nowIso()).run();
  if (b.incident_id && !b.test) await env.DB.prepare("UPDATE incidents SET review_pending = 1 WHERE id = ?").bind(b.incident_id).run();
  const r = await env.DB.prepare("SELECT * FROM reviews WHERE id = ?").bind(id).first();
  return json({ created: true, notified: await notify(env, r) });
}

// GET /api/reviews：まだ終わっていない確認待ち（pipeline が、決まったものを送り、期限を見る）
export async function listReviews(env) {
  const rows = (await env.DB.prepare("SELECT * FROM reviews WHERE done_at IS NULL ORDER BY created_at").all()).results;
  return json({ reviews: rows.map((r) => ({ ...r, service_ids: parse(r.service_ids, []), proposal: parse(r.proposal, {}), decided: parse(r.decided, null), values: reviewValues(r) })) });
}

// POST /api/reviews/done：{ id, status: sent|canceled|test_done|rejected_done } または { id, interim: true, incident_id }
export async function doneReview(req, env) {
  const b = await req.json().catch(() => ({}));
  const r = await env.DB.prepare("SELECT * FROM reviews WHERE id = ?").bind(String(b.id || "")).first();
  if (!r) return json({ error: "not found" }, 404);
  if (b.interim) {
    await env.DB.prepare("UPDATE reviews SET interim_at = COALESCE(interim_at, ?), incident_id = COALESCE(incident_id, ?) WHERE id = ?").bind(nowIso(), b.incident_id || null, r.id).run();
    return json({ ok: true });
  }
  if (!FINAL.has(b.status)) return json({ error: "bad status" }, 400);
  if (b.status === "canceled") {
    // 確認待ちの間に自動で確かめられた：押せなくする
    await env.DB.prepare("UPDATE review_tokens SET used_at = ? WHERE review_id = ? AND used_at IS NULL").bind(nowIso(), r.id).run();
  }
  await env.DB.prepare("UPDATE reviews SET status = ?, done_at = ?, incident_id = COALESCE(?, incident_id) WHERE id = ?").bind(b.status, nowIso(), b.incident_id || null, r.id).run();
  const iid = b.incident_id || r.incident_id;
  if (iid) await env.DB.prepare("UPDATE incidents SET review_pending = 0 WHERE id = ?").bind(iid).run();
  return json({ ok: true });
}

// ---- 運営者の操作 ----

async function decide(env, reviewId, status, decided = null) {
  const r = await env.DB.prepare("UPDATE reviews SET status = ?, decided = COALESCE(?, decided), decided_at = ? WHERE id = ? AND status = 'open'")
    .bind(status, decided ? JSON.stringify(decided) : null, nowIso(), reviewId).run();
  if (!r.meta.changes) return false;
  // ほかのボタンも押せなくする（同じ事案を2回送らない）
  await env.DB.prepare("UPDATE review_tokens SET used_at = ? WHERE review_id = ? AND used_at IS NULL").bind(nowIso(), reviewId).run();
  if (status !== "reject") {
    try { await dispatch(env, "run"); } catch (e) { console.error("dispatch", e); }   // すぐ巡回を起動して送る
  }
  return true;
}

// LINE のボタン（postback の rv=…）。運営者以外・期限切れ・使用済みは何もしない
export async function reviewPostback(env, uid, data) {
  if (!data.startsWith("rv=")) return null;
  if (!isOperator(env, uid)) return "このボタンは使えません。";
  const tok = await checkToken(env, data.slice(3));
  if (!tok || tok.action === "edit") return "このボタンは使えません（期限切れか、すでに使われています）。";
  const r = await env.DB.prepare("SELECT * FROM reviews WHERE id = ?").bind(tok.review_id).first();
  if (!r || r.status !== OPEN) return "この件はすでに決まっています。";
  if (tok.action === "ok") {
    const v = reviewValues(r);
    if (!Number.isInteger(v.amount_yen) || !v.official_url) {
      return v.official_url ? "金額が分からないため、このまま送れません。「金額を直す」から金額を入れてください。" : "公式URLがまだありません。公式ページのURLをこのトークに貼るか、「金額を直す」から入れてください。";
    }
  }
  if (!(await checkToken(env, data.slice(3), { use: true }))) return "このボタンは使えません（すでに使われています）。";
  if (!(await decide(env, r.id, tok.action))) return "この件はすでに決まっています。";
  const live = env.DRY_RUN === "0" && !r.test;
  if (tok.action === "reject") return `「違う・送らない」と記録しました。${r.company}は送らずに「確認中」に戻します。`;
  return `「合っている・送る」と記録しました（運営者の確認）。${live ? "数分のうちに対象の人へ送ります。" : "試運転中（または試し）のため、利用者には送りません。"}`;
}

// 運営者がトークに貼った公式URL：公式URLがまだない、いちばん新しい確認待ちに付けて、知らせ直す
export async function reviewUrlPaste(env, uid, raw) {
  if (!isOperator(env, uid)) return null;
  const m = String(raw).trim().match(/^https:\/\/\S+$/);
  if (!m) return null;
  const r = await env.DB.prepare("SELECT * FROM reviews WHERE status = 'open' AND official_url IS NULL ORDER BY created_at DESC LIMIT 1").first();
  if (!r) return null;
  const v = reviewValues(r);
  if (!officialUrlOk(m[0], v.domains)) return `公式ドメイン（${(v.domains || []).join("・")}）のURLではないため、受け付けませんでした。`;
  await env.DB.prepare("UPDATE reviews SET official_url = ? WHERE id = ?").bind(m[0].slice(0, 500), r.id).run();
  await env.DB.prepare("UPDATE reviews SET buttons = 1 WHERE id = ?").bind(r.id).run();
  await notify(env, { ...r, buttons: 1, official_url: m[0] }, r.notify_count, "", false);
  return `${r.company}の公式URLとして受け付けました。新しいボタンで確認してください。`;
}

// LIFF（review.html）：POST /api/review-edit { idToken, token, values? }。values がなければ今の内容を返す
export async function reviewEdit(req, env) {
  const b = await req.json().catch(() => ({}));
  const uid = await verifyIdToken(env, b.idToken);
  if (!isOperator(env, uid)) return json({ error: "forbidden" }, 403);
  const tok = await checkToken(env, b.token, { action: "edit" });
  if (!tok) return json({ error: "expired" }, 410);
  const r = await env.DB.prepare("SELECT * FROM reviews WHERE id = ?").bind(tok.review_id).first();
  if (!r || r.status !== OPEN) return json({ error: "decided" }, 409);
  const cur = reviewValues(r);
  if (!b.values) {
    return json({ company: r.company, type: r.type, test: !!r.test, values: { amount_yen: cur.amount_yen, amount_text: cur.amount_text, who: cur.who, procedure: cur.procedure, deadline: cur.deadline, official_url: cur.official_url }, domains: cur.domains });
  }
  const v = b.values;
  const amount = Number(String(v.amount_yen ?? "").replace(/[,，円\s]/g, ""));
  const errors = [];
  if (!Number.isInteger(amount) || amount <= 0 || amount >= 1e7) errors.push("金額は1円以上の整数で入れてください");
  if (!officialUrlOk(v.official_url, cur.domains)) errors.push(`公式URLは公式ドメイン（${(cur.domains || []).join("・")}）の https のページにしてください`);
  if (v.deadline && !/^\d{4}-\d{2}-\d{2}$/.test(v.deadline)) errors.push("期限は 2026-12-31 の形で入れてください（なければ空欄）");
  if (errors.length) return json({ error: "invalid", errors }, 400);
  const decided = {
    amount_yen: amount, amount_text: String(v.amount_text || "").slice(0, 120), who: String(v.who || "").slice(0, 200),
    procedure: String(v.procedure || "").slice(0, 200), deadline: v.deadline || null, official_url: String(v.official_url).slice(0, 500),
  };
  if (!(await checkToken(env, b.token, { use: true, action: "edit" }))) return json({ error: "expired" }, 410);
  if (!(await decide(env, r.id, "edit", decided))) return json({ error: "decided" }, 409);
  return json({ ok: true, live: env.DRY_RUN === "0" && !r.test });
}

// ダッシュボード：確認待ちの件数と、運営者が押すまでにかかった時間
export async function reviewStats(env, now = new Date()) {
  const open = await env.DB.prepare("SELECT COUNT(*) n FROM reviews WHERE status = 'open' AND test = 0").first("n");
  const since = new Date(now.getTime() - 90 * 864e5).toISOString();
  const rows = (await env.DB.prepare("SELECT created_at, decided_at, status FROM reviews WHERE decided_at IS NOT NULL AND test = 0 AND created_at >= ?").bind(since).all()).results;
  const mins = rows.map((r) => (Date.parse(r.decided_at) - Date.parse(r.created_at)) / 60000).filter((m) => m >= 0).sort((a, b) => a - b);
  const median = mins.length ? Math.round(mins[Math.floor((mins.length - 1) / 2)]) : null;
  const max = mins.length ? Math.round(mins.at(-1)) : null;
  const interim = await env.DB.prepare("SELECT COUNT(*) n FROM reviews WHERE interim_at IS NOT NULL AND test = 0 AND created_at >= ?").bind(since).first("n");
  return { open, decided: mins.length, median_min: median, max_min: max, interim };
}

