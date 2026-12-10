// みまチェ Worker（Cloudflare Workers 無料枠）
// - LINEのWebhook（友だち追加・ブロック・ボタン）… 返事は Reply API なので通数に入らない
// - LIFFの登録フォームの受け口（サービスの登録・紹介コード）
// - Stripeの通知（プランの切り替え・紹介報酬の確定）
// - GitHub Actions からの配信依頼（登録サービスとプランで出し分け）

const LINE_API = "https://api.line.me/v2/bot";

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    if (req.method === "OPTIONS" && url.pathname === "/api/register") return cors(env, new Response(null, { status: 204 }));
    try {
      if (req.method === "POST" && url.pathname === "/line/webhook") return await lineWebhook(req, env);
      if (req.method === "POST" && url.pathname === "/api/register") return cors(env, await register(req, env));
      if (req.method === "POST" && url.pathname === "/stripe/webhook") return await stripeWebhook(req, env);
      if (url.pathname.startsWith("/api/") && !authorized(req, env)) return json({ error: "unauthorized" }, 401);
      if (req.method === "POST" && url.pathname === "/api/deliver") return await deliver(req, env);
      if (req.method === "POST" && url.pathname === "/api/notify-operator") return await notifyOperator(req, env);
      if (req.method === "GET" && url.pathname === "/api/stats") return await stats(env);
      return json({ error: "not found" }, 404);
    } catch (e) {
      console.error(e);
      return json({ error: "internal" }, 500);
    }
  },
};

// ---------- 共通 ----------
const json = (body, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json; charset=utf-8" } });
const nowIso = () => new Date().toISOString();

// LIFFのページ（GitHub Pages）からの登録だけを受け付ける
function cors(env, res) {
  const h = new Headers(res.headers);
  h.set("access-control-allow-origin", env.LIFF_ORIGIN || "");
  h.set("access-control-allow-methods", "POST, OPTIONS");
  h.set("access-control-allow-headers", "content-type");
  return new Response(res.body, { status: res.status, headers: h });
}

function authorized(req, env) {
  const got = req.headers.get("authorization") || "";
  return env.DELIVER_TOKEN && timingSafeEqual(got, `Bearer ${env.DELIVER_TOKEN}`);
}

function timingSafeEqual(a, b) {
  if (a.length !== b.length) return false;
  let r = 0;
  for (let i = 0; i < a.length; i++) r |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return r === 0;
}

async function hmac(secret, data, hash, encoding) {
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(secret), { name: "HMAC", hash }, false, ["sign"]);
  const sig = new Uint8Array(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(data)));
  if (encoding === "base64") return btoa(String.fromCharCode(...sig));
  return [...sig].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function lineCall(env, path, body) {
  const res = await fetch(`${LINE_API}${path}`, {
    method: "POST",
    headers: { "content-type": "application/json", authorization: `Bearer ${env.LINE_CHANNEL_TOKEN}` },
    body: JSON.stringify(body),
  });
  if (!res.ok) console.error("LINE API", path, res.status, await res.text());
  return res.ok;
}

const reply = (env, token, messages) => lineCall(env, "/message/reply", { replyToken: token, messages });
const text = (t, quickReply) => (quickReply ? { type: "text", text: t, quickReply } : { type: "text", text: t });

// ---------- LINE ----------
async function lineWebhook(req, env) {
  const body = await req.text();
  const sig = req.headers.get("x-line-signature") || "";
  if (!timingSafeEqual(await hmac(env.LINE_CHANNEL_SECRET, body, "SHA-256", "base64"), sig)) return json({ error: "bad signature" }, 401);
  const { events = [] } = JSON.parse(body);
  for (const ev of events) {
    const uid = ev.source && ev.source.userId;
    if (!uid) continue;
    if (ev.type === "follow") {
      await env.DB.prepare(
        "INSERT INTO users (user_id, created_at) VALUES (?, ?) ON CONFLICT(user_id) DO UPDATE SET blocked = 0, blocked_at = NULL"
      ).bind(uid, nowIso()).run();
      await reply(env, ev.replyToken, [text(
        "友だち追加ありがとうございます。みまチェです。\n使ったことのあるサービスを選ぶだけで、見舞金の発表と個人情報の漏えいの発表をお知らせします。\n" +
        "名前・メールアドレス・会員番号・口座などは一切お聞きしません。そうした情報を求める連絡は、当アカウントを名乗っていても偽物です。\n" +
        `サービスを選ぶ：${env.LIFF_URL}`)]);
    } else if (ev.type === "unfollow") {
      await env.DB.prepare("UPDATE users SET blocked = 1, blocked_at = ? WHERE user_id = ?").bind(nowIso(), uid).run();
    } else if (ev.type === "postback") {
      const p = new URLSearchParams(ev.postback.data);
      const status = { applied: "applied", na: "not_eligible", later: "later" }[p.get("s")];
      if (status && p.get("i")) {
        await env.DB.prepare(
          "INSERT INTO statuses (user_id, incident_id, status, updated_at) VALUES (?, ?, ?, ?) " +
          "ON CONFLICT(user_id, incident_id) DO UPDATE SET status = excluded.status, updated_at = excluded.updated_at"
        ).bind(uid, p.get("i"), status, nowIso()).run();
        const msg = status === "applied" ? "記録しました。この件の期限前のお知らせは止めます。" :
          status === "not_eligible" ? "記録しました。" : "了解しました。期限の7日前と前日にお知らせします。";
        await reply(env, ev.replyToken, [text(msg)]);
      }
    } else if (ev.type === "message" && ev.message.type === "text") {
      await answerMenu(env, uid, ev.replyToken, ev.message.text);
    }
  }
  return json({ ok: true });
}

// リッチメニューのボタンは文字を送る形にして、すべて応答（無料）で返す
async function answerMenu(env, uid, token, t) {
  if (t.trim() === "ユーザーID") {
    // 本人のIDだけを返す（運営者が自分のIDを OPERATOR_USER_ID に設定するため）
    return reply(env, token, [text(`あなたのユーザーIDは次のとおりです。\n${uid}`)]);
  }
  if (t.trim() === "データ削除") {
    // プライバシーポリシー6項。有料会員は先に解約が必要（決済の記録はStripe側に残る）
    const u = await env.DB.prepare("SELECT plan FROM users WHERE user_id = ?").bind(uid).first();
    if (u && u.plan === "paid") return reply(env, token, [text(`先にみまもりプランを解約してください：${env.PORTAL_URL}\n解約後にもう一度「データ削除」と送ると削除します。`)]);
    await env.DB.batch([
      env.DB.prepare("DELETE FROM user_services WHERE user_id = ?").bind(uid),
      env.DB.prepare("DELETE FROM statuses WHERE user_id = ?").bind(uid),
      env.DB.prepare("DELETE FROM users WHERE user_id = ?").bind(uid),
    ]);
    return reply(env, token, [text("登録していたサービスなどの情報を削除しました。通知も届かなくなります。")]);
  }
  if (t.includes("受付中")) {
    const user = await env.DB.prepare("SELECT plan FROM users WHERE user_id = ?").bind(uid).first();
    const rows = await env.DB.prepare(
      "SELECT i.* FROM incidents i JOIN user_services s ON s.service_id = i.service_id " +
      "WHERE s.user_id = ? AND i.kind != 'leak' AND (i.deadline IS NULL OR i.deadline >= date('now')) ORDER BY i.updated_at DESC LIMIT 5"
    ).bind(uid).all();
    if (!rows.results.length) return reply(env, token, [text("登録したサービスで、いま受付中の見舞金はありません。発表があればお知らせします。")]);
    const paid = user && user.plan === "paid";
    return reply(env, token, rows.results.map((r) => text(paid ? r.paid_text : r.free_text)));
  }
  if (t.includes("プラン")) {
    return reply(env, token, [text(
      "みまもりプラン：受け取りガイド・期限前のお知らせ・受け取りの記録・集団訴訟の募集のお知らせ\n" +
      "年払い 3,000円・月払い 300円（税込）。最初の14日間は無料で、いつでもメニューから解約できます。18歳以上の方が対象です。\n" +
      `料金・解約などの内容を確認して申し込む：${env.LIFF_URL}/plan.html`)]);
  }
  if (t.includes("解約")) {
    return reply(env, token, [text(`解約・お支払い方法の変更はこちらから、いつでもできます：${env.PORTAL_URL}`)]);
  }
  if (t.includes("サービス")) return reply(env, token, [text(`使ったサービスの登録・変更：${env.LIFF_URL}`)]);
  // 個別の相談には答えない（弁護士法72条）。決まった文面で公式の窓口へ案内するだけにする
  if (/対象|参加|訴訟|裁判|弁護士|もらえ|受け取れ|請求|申請/.test(t)) {
    return reply(env, token, [text(
      "当アカウントでは、対象になるかどうかや、申請・訴訟に参加すべきかどうかの判断はお答えしていません。\n" +
      "見舞金の対象や手続きは各社の公式発表で、集団訴訟の条件は各法律事務所の公式ページでご確認ください。" +
      "ご自身の状況について相談したい場合は、消費者ホットライン（188）や弁護士にご相談ください。")]);
  }
  return reply(env, token, [text(
    "当アカウントは公式発表の案内をしています。個別の状況に応じた判断や助言はできません。" +
    "お困りの場合は、消費者ホットライン（188）や弁護士にご相談ください。")]);
}

// ---------- LIFF の登録フォーム ----------
async function register(req, env) {
  const { idToken, services = [], ref, ageBand, pref } = await req.json();
  const v = await fetch("https://api.line.me/oauth2/v2.1/verify", {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ id_token: idToken || "", client_id: env.LINE_LOGIN_CHANNEL_ID }),
  });
  if (!v.ok) return json({ error: "invalid token" }, 401);
  const uid = (await v.json()).sub;
  const clean = services.filter((s) => /^[a-z0-9_-]{1,40}$/.test(s)).slice(0, 60);
  const stmts = [
    env.DB.prepare("INSERT INTO users (user_id, created_at) VALUES (?, ?) ON CONFLICT(user_id) DO NOTHING").bind(uid, nowIso()),
    env.DB.prepare("DELETE FROM user_services WHERE user_id = ?").bind(uid),
    ...clean.map((s) => env.DB.prepare("INSERT INTO user_services (user_id, service_id) VALUES (?, ?)").bind(uid, s)),
  ];
  if (ref && /^[A-Za-z0-9_-]{1,32}$/.test(ref)) {
    stmts.push(env.DB.prepare(
      "UPDATE users SET ref_code = ? WHERE user_id = ? AND ref_code IS NULL AND EXISTS (SELECT 1 FROM referrers WHERE code = ?)"
    ).bind(ref, uid, ref));
  }
  if (ageBand !== undefined || pref !== undefined) {
    stmts.push(env.DB.prepare("UPDATE users SET age_band = ?, pref = ? WHERE user_id = ?").bind(ageBand || null, pref || null, uid));
  }
  await env.DB.batch(stmts);
  const open = await env.DB.prepare(
    `SELECT service_id, free_text FROM incidents WHERE service_id IN (${clean.map(() => "?").join(",") || "''"}) ` +
    "AND kind != 'leak' AND (deadline IS NULL OR deadline >= date('now'))"
  ).bind(...clean).all();
  return json({ ok: true, open: open.results });
}

// ---------- Stripe ----------
async function stripeWebhook(req, env) {
  const body = await req.text();
  const header = req.headers.get("stripe-signature") || "";
  const parts = Object.fromEntries(header.split(",").map((kv) => kv.split("=")));
  const expected = await hmac(env.STRIPE_WEBHOOK_SECRET, `${parts.t}.${body}`, "SHA-256", "hex");
  if (!parts.v1 || !timingSafeEqual(expected, parts.v1) || Math.abs(Date.now() / 1000 - Number(parts.t)) > 300) {
    return json({ error: "bad signature" }, 400);
  }
  const ev = JSON.parse(body);
  const o = ev.data.object;
  if (ev.type === "checkout.session.completed" && o.client_reference_id && o.subscription) {
    const sub = await (await fetch(`https://api.stripe.com/v1/subscriptions/${o.subscription}`, {
      headers: { authorization: `Bearer ${env.STRIPE_SECRET_KEY}` },
    })).json();
    await setPlan(env, o.customer, sub, o.client_reference_id);
  } else if (ev.type === "customer.subscription.updated" || ev.type === "customer.subscription.deleted") {
    await setPlan(env, o.customer, o);
  } else if (ev.type === "invoice.paid" && o.amount_paid > 0) {
    await env.DB.prepare("UPDATE users SET paid_count = paid_count + 1 WHERE stripe_customer = ?").bind(o.customer).run();
    await maybeReward(env, o.customer);
  } else if (ev.type === "charge.refunded") {
    await env.DB.prepare(
      "UPDATE rewards SET status = 'cancelled' WHERE status = 'pending' AND user_id = (SELECT user_id FROM users WHERE stripe_customer = ?)"
    ).bind(o.customer).run();
  }
  return json({ received: true });
}

async function setPlan(env, customer, sub, userId) {
  const active = ["active", "trialing", "past_due"].includes(sub.status);
  const interval = sub.items && sub.items.data[0] && sub.items.data[0].price.recurring.interval;
  const cycle = interval === "year" ? "annual" : "monthly";
  if (userId) {
    await env.DB.prepare("UPDATE users SET stripe_customer = ?, plan = ?, cycle = ? WHERE user_id = ?")
      .bind(customer, active ? "paid" : "free", cycle, userId).run();
  } else {
    await env.DB.prepare("UPDATE users SET plan = ?, cycle = ? WHERE stripe_customer = ?")
      .bind(active ? "paid" : "free", cycle, customer).run();
  }
}

// 紹介報酬：月払いは2回目の支払い完了で確定、年払いは支払いから30日で確定（返金があれば取り消し）
async function maybeReward(env, customer) {
  const u = await env.DB.prepare(
    "SELECT u.user_id, u.ref_code, u.cycle, u.paid_count FROM users u WHERE u.stripe_customer = ? AND u.ref_code IS NOT NULL " +
    "AND NOT EXISTS (SELECT 1 FROM rewards r WHERE r.user_id = u.user_id)"
  ).bind(customer).first();
  if (!u) return;
  if (u.cycle === "monthly" && u.paid_count >= 2) {
    await env.DB.prepare("INSERT INTO rewards (code, user_id, amount, confirm_at, status) VALUES (?, ?, ?, ?, 'confirmed')")
      .bind(u.ref_code, u.user_id, Number(env.REWARD_MONTHLY), nowIso()).run();
  } else if (u.cycle === "annual" && u.paid_count >= 1) {
    const due = new Date(Date.now() + 30 * 864e5).toISOString();
    await env.DB.prepare("INSERT INTO rewards (code, user_id, amount, confirm_at, status) VALUES (?, ?, ?, ?, 'pending')")
      .bind(u.ref_code, u.user_id, Number(env.REWARD_ANNUAL), due).run();
  }
}

// ---------- 配信（GitHub Actions から） ----------
async function deliver(req, env) {
  const { incident_id, service_id, kind, free_text, paid_text, record = {} } = await req.json();
  const isReminder = kind === "reminder" || kind === "reminder_free";
  if (!isReminder) {
    await env.DB.prepare(
      "INSERT INTO incidents (id, service_id, official_url, deadline, free_text, paid_text, kind, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) " +
      "ON CONFLICT(id) DO UPDATE SET deadline = excluded.deadline, free_text = excluded.free_text, paid_text = excluded.paid_text, kind = excluded.kind, updated_at = excluded.updated_at"
    ).bind(incident_id, service_id, record.official_url || "", record.deadline || null, free_text || paid_text, paid_text, kind, nowIso()).run();
  }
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
  // 無料版の漏えいのお知らせは1人につき月1通まで（通数を抑える）。見舞金の速報とリマインドは上限なし
  const month = new Date(Date.now() + 9 * 3600e3).toISOString().slice(0, 7);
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

async function notifyOperator(req, env) {
  const { text: t } = await req.json();
  if (env.OPERATOR_USER_ID) await lineCall(env, "/message/push", { to: env.OPERATOR_USER_ID, messages: [text(String(t).slice(0, 4900))] });
  return json({ ok: true });
}

async function stats(env) {
  const one = async (sql, ...b) => (await env.DB.prepare(sql).bind(...b).first()) || {};
  const monthAgo = new Date(Date.now() - 31 * 864e5).toISOString();
  const f = await one("SELECT COUNT(*) n FROM users WHERE blocked = 0");
  const nf = await one("SELECT COUNT(*) n FROM users WHERE created_at >= ?", monthAgo);
  const bl = await one("SELECT COUNT(*) n FROM users WHERE blocked_at >= ?", monthAgo);
  const p = await one("SELECT COUNT(*) n, SUM(cycle = 'monthly') m, SUM(cycle = 'annual') a FROM users WHERE plan = 'paid'");
  await env.DB.prepare("UPDATE rewards SET status = 'confirmed' WHERE status = 'pending' AND confirm_at <= ?").bind(nowIso()).run();
  const r = await one("SELECT COUNT(*) n, COALESCE(SUM(amount), 0) y FROM rewards WHERE status = 'confirmed' AND confirm_at >= ?", monthAgo);
  return json({ friends: f.n, new_friends: nf.n, blocked_month: bl.n, paid: p.n, monthly: p.m || 0, annual: p.a || 0, rewards_count: r.n, rewards_yen: r.y });
}
