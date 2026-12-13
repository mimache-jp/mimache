// LINE の Webhook（友だち追加・ブロック・ボタン・メニュー）。返事はすべて reply（通数に入らない）
import { hmac, json, jstMonth, logEvent, nowIso, timingSafeEqual } from "./util.js";
import { reply, text } from "./line.js";
import { answerPostback, editQuestion, maybeAsk, settingsMenu, survey } from "./survey.js";
import { deleteUserStatements } from "./retention.js";
import { trialUsed } from "./checkout.js";
import { config } from "./config.js";
import { NO_CONTRACT } from "./portal.js";
import { adminLinkFor, LINK_MINUTES } from "./admin.js";
import { xAuthLinkFor } from "./xauth.js";
import { menuRows, ongoingFor, statusCard } from "./status.js";
import { applyLine, maybeUpsell, upsellEnabled } from "./upsell.js";
import { joinWaitlist, paidOpen } from "./waitlist.js";
import { affiliateMenu } from "./affiliate.js";
import { limitText, planFlex, planPageUrl } from "./plans.js";
import { reviewPostback, reviewUrlPaste } from "./reviews.js";

const liffUrl = () => `https://liff.line.me/${config.liff_id}`;

export async function lineWebhook(req, env, ctx) {
  const body = await req.text();
  const sig = req.headers.get("x-line-signature") || "";
  if (!env.LINE_CHANNEL_SECRET || !timingSafeEqual(await hmac(env.LINE_CHANNEL_SECRET, body, "SHA-256", "base64"), sig)) {
    return json({ error: "bad signature" }, 401);
  }
  const { events = [] } = JSON.parse(body);
  for (const ev of events) {
    const uid = ev.source && ev.source.userId;
    if (!uid) continue;
    await handle(env, ev, uid, ctx);
  }
  return json({ ok: true });
}

async function handle(env, ev, uid, ctx) {
  if (ev.type === "follow") {
    const before = await env.DB.prepare("SELECT blocked FROM users WHERE user_id = ?").bind(uid).first();
    await env.DB.prepare(
      "INSERT INTO users (user_id, created_at) VALUES (?, ?) ON CONFLICT(user_id) DO UPDATE SET blocked = 0, blocked_at = NULL"
    ).bind(uid, nowIso()).run();
    await logEvent(env, uid, before ? (before.blocked ? "unblock" : "follow_again") : "follow");
    return reply(env, ev.replyToken, [text(
      "友だち追加ありがとうございます。みまチェです。\n使ったことのあるサービスを選ぶだけで、見舞金の発表と個人情報の漏えいの発表をお知らせします。\n" +
      "名前・メールアドレス・会員番号・口座・パスワードは一切お聞きしません。そうした情報を求める連絡は、当アカウントを名乗っていても偽物です。\n" +
      `サービスを選ぶ：${liffUrl()}`)]);
  }
  if (ev.type === "unfollow") {
    // ブロック後は送れないので、アンケートの代わりに離脱の様子を記録する
    const u = await env.DB.prepare("SELECT created_at, last_action FROM users WHERE user_id = ?").bind(uid).first();
    const n = await env.DB.prepare("SELECT COUNT(*) n FROM user_services WHERE user_id = ?").bind(uid).first("n");
    const days = u ? Math.floor((Date.now() - Date.parse(u.created_at)) / 864e5) : null;
    await env.DB.prepare("UPDATE users SET blocked = 1, blocked_at = ? WHERE user_id = ?").bind(nowIso(), uid).run();
    await logEvent(env, uid, "block", { days, last_action: u ? u.last_action : null, services: n });
    return;
  }
  if (ev.type === "postback") {
    // 運営者の確認待ちのボタン（運営者だけ・署名つき・1回だけ）
    const rv = await reviewPostback(env, uid, ev.postback.data || "");
    if (rv) return reply(env, ev.replyToken, [text(rv)]);
    const p = new URLSearchParams(ev.postback.data);
    if (p.get("waitlist")) return reply(env, ev.replyToken, [text((await joinWaitlist(env, uid)).message)]);   // 「開始したら知らせてもらう」
    const edit = editQuestion(p);
    if (edit) return reply(env, ev.replyToken, [edit]);
    const answered = await answerPostback(env, uid, p);
    if (answered) return reply(env, ev.replyToken, [text(answered)]);
    // 速報の「使っていますか」への答え。使っている・以前使っていた → そのサービスを登録して続報を送る／使っていない → この件はここまで
    const use = { yes: "using", past: "used_before", unsure: "unsure", no: "not_using" }[p.get("u")];
    if (use && p.get("i")) {
      const first = text(await answerFlash(env, uid, p.get("i"), use));
      if (use === "not_using") return reply(env, ev.replyToken, [first]);
      const inc = await env.DB.prepare("SELECT service_id FROM incidents WHERE id = ?").bind(p.get("i")).first();
      return reply(env, ev.replyToken, [first, ...(inc ? await ongoingMessages(env, uid, [inc.service_id], p.get("i")) : [])].slice(0, 5));
    }
    const status = { applied: "applied", na: "not_eligible", later: "later" }[p.get("s")];
    if (status && p.get("i")) {
      await env.DB.prepare(
        "INSERT INTO statuses (user_id, incident_id, status, updated_at) VALUES (?, ?, ?, ?) " +
        "ON CONFLICT(user_id, incident_id) DO UPDATE SET status = excluded.status, updated_at = excluded.updated_at"
      ).bind(uid, p.get("i"), status, nowIso()).run();
      await logEvent(env, uid, "incident_button", { status, incident: p.get("i") });
      const msg = status === "applied" ? "記録しました。この件の期限前のお知らせは止めます。" :
        status === "not_eligible" ? "記録しました。" : "了解しました。期限の7日前と前日にお知らせします。";
      return reply(env, ev.replyToken, await maybeAsk(env, uid, [text(msg)]));
    }
    return;
  }
  if (ev.type === "message" && ev.message.type === "text") {
    // 運営者が貼った公式URL（確認待ちに公式URLの候補がないとき）
    const pasted = await reviewUrlPaste(env, uid, ev.message.text);
    if (pasted) return reply(env, ev.replyToken, [text(pasted)]);
    const r = await answerMenu(env, uid, ev.message.text);
    const messages = r.button ? await maybeAsk(env, uid, r.messages) : r.messages;
    return reply(env, ev.replyToken, messages);
  }
}

export async function answerFlash(env, uid, incidentId, use) {
  const inc = await env.DB.prepare("SELECT service_id, answer_text, unsure_text FROM incidents WHERE id = ?").bind(incidentId).first();
  if (!inc) return "このお知らせは見つかりませんでした。";
  const stmts = [env.DB.prepare(
    "INSERT INTO flash_answers (user_id, incident_id, answer, at) VALUES (?, ?, ?, ?) " +
    "ON CONFLICT(user_id, incident_id) DO UPDATE SET answer = excluded.answer, at = excluded.at"
  ).bind(uid, incidentId, use, nowIso())];
  // 「分からない」は使っている人と同じく登録して続報を送る（next-batch.md 追加 A の4）
  let limited = false;
  if (use !== "not_using") {
    // 無料版は5件まで（追加 B の3）。上限なら登録せず、答えだけ記録する
    const u = await env.DB.prepare("SELECT plan, (SELECT COUNT(*) FROM user_services s WHERE s.user_id = users.user_id) n, " +
      "(SELECT COUNT(*) FROM user_services s WHERE s.user_id = users.user_id AND s.service_id = ?) has FROM users WHERE user_id = ?").bind(inc.service_id, uid).first();
    limited = !!(u && u.plan !== "paid" && !u.has && u.n >= (config.free_service_limit || 5));
  }
  if (use !== "not_using" && !limited) {

    stmts.push(env.DB.prepare("INSERT INTO users (user_id, created_at) VALUES (?, ?) ON CONFLICT(user_id) DO NOTHING").bind(uid, nowIso()));
    stmts.push(env.DB.prepare("INSERT INTO user_services (user_id, service_id) VALUES (?, ?) ON CONFLICT DO NOTHING").bind(uid, inc.service_id));
  }
  await env.DB.batch(stmts);
  await logEvent(env, uid, "flash_answer", { answer: use, incident: incidentId });
  if (use !== "not_using" && !limited) await logEvent(env, uid, "service_add", { service: inc.service_id, via: "flash" });
  if (use === "not_using") return "わかりました。この件のお知らせはここまでにします。";
  if (limited) return `記録しました。無料版で登録できるサービスは${config.free_service_limit || 5}件までのため、このサービスは登録していません（続報は届きません）。登録の変更：${liffUrl()}${upsellEnabled() ? `\n${limitText(true)}${applyLine()}` : ""}`;
  if (use === "unsure") return inc.unsure_text || "対象かどうかは、会社からの案内でご確認ください。続報が公式に発表されたらお知らせします。";
  return inc.answer_text || "続報が公式に発表されたらお知らせします。";
}

// 登録したばかりの人に、そのサービスの進行中の事案を見せる（追加 A の3）。返信なので通数に入らない
export async function ongoingMessages(env, uid, serviceIds, exclude = null) {
  const u = await env.DB.prepare("SELECT plan FROM users WHERE user_id = ?").bind(uid).first();
  const rows = await ongoingFor(env, serviceIds, { exclude, limit: 3 });
  return rows.map((r) => text(`【進行中の公式発表】${(u && u.plan === "paid" ? r.paid_text : r.free_text) || r.free_text}`.slice(0, 4900)));
}


// リッチメニューのボタンは文字を送る形。button: 自分でボタンを押した返事なら true（アンケートを1問添えてよい）
export async function answerMenu(env, uid, raw) {
  const t = raw.trim();
  // 解約・お支払い方法の変更：LIFF のページで LINE のログインを確かめてから、Stripe の画面（ログイン不要）を開く
  const portal = `${liffUrl()}/account.html`;
  const one = (s, button = false, event = null) => ({ messages: [text(s)], button, event });
  if (t === "ユーザーID") {
    // 本人のIDだけを返す（運営者が自分のIDを OPERATOR_USER_ID に設定するため）
    return one(`あなたのユーザーIDは次のとおりです。\n${uid}`);
  }
  if (t === "ダッシュボード") {
    // 運営者だけに、10分だけ有効な署名つきURLを返す（ほかの人には通常の案内）
    const link = await adminLinkFor(env, uid);
    if (link) return one(`ダッシュボード（${LINK_MINUTES}分だけ有効）：\n${link}`);
  }
  if (t === "X許可") {
    // 運営者だけに、X の投稿の許可（OAuth 2.0）を始めるURLを返す（10分だけ有効。ほかの人には通常の案内）
    const link = await xAuthLinkFor(env, uid);
    if (link) return one(`X の投稿の許可（${LINK_MINUTES}分だけ有効）：\n${link}\n\nパソコンかスマホのブラウザで開き、投稿に使う X のアカウントで「アプリにアクセスを許可」を押してください。`);
  }
  if (t === "データ削除") {
    const u = await env.DB.prepare("SELECT plan FROM users WHERE user_id = ?").bind(uid).first();
    if (u && u.plan === "paid") return one(`先に、みまもりプランの解約をお願いします：${portal}\n解約後にもう一度「データ削除」と送ると削除します。`);
    await env.DB.batch(deleteUserStatements(env, uid));
    await logEvent(env, null, "data_deleted");
    return one("登録していたサービスやアンケートの回答などの情報を削除しました。通知も届かなくなります。");
  }
  if (t === "設定") return { messages: [settingsMenu()], button: false };
  if (t === "紹介" || t === "紹介プログラム") return { messages: await affiliateMenu(env, uid), button: false };
  const menu = async (name) => logEvent(env, uid, "menu", { button: name });
  if (t.includes("受付中")) {
    await menu("open");
    const user = await env.DB.prepare("SELECT plan, free_leak_month FROM users WHERE user_id = ?").bind(uid).first();
    const ids = (await env.DB.prepare("SELECT service_id FROM user_services WHERE user_id = ?").bind(uid).all()).results.map((r) => r.service_id);
    // 「あなたの状況」（追加 B の1）をいちばん上に
    const card = await statusCard(env, uid);
    // 登録したサービスの、受付中の見舞金・補償と30日以内の発表（続報で送らなかった変化もここで見られる）
    const inIds = `(${ids.map(() => "?").join(",") || "''"})`;
    const rows = await menuRows(env, ids);
    // 新着：登録していないサービスの、7日以内の漏えいの公式発表（ここでは聞かずに見せるだけ）
    const fresh = (await env.DB.prepare(
      "SELECT i.* FROM incidents i WHERE i.flashed_at >= ? AND NOT EXISTS (SELECT 1 FROM user_services s WHERE s.user_id = ? AND s.service_id = i.service_id) " +
      "ORDER BY i.flashed_at DESC LIMIT ?"
    ).bind(new Date(Date.now() - 7 * 864e5).toISOString(), uid, rows.length ? 1 : 2).all()).results;
    const paid = user && user.plan === "paid";
    const msgs = [card.message, ...rows.map((r) => text(paid ? r.paid_text : r.free_text)), ...fresh.map((r) => text(`【新着】${r.free_text}`))];
    // 無料版の速報を今月使い切ったあと、ほかの公表が受付中に入っている（追加 B の4）
    if (!paid && user && user.free_leak_month === jstMonth() && ids.length) {
      const n = await env.DB.prepare(
        `SELECT COUNT(DISTINCT i.id) n FROM incidents i WHERE i.flashed_at >= ? AND (i.service_id IN ${inIds} OR EXISTS (SELECT 1 FROM incident_services x WHERE x.incident_id = i.id AND x.service_id IN ${inIds}))`
      ).bind(new Date(`${jstMonth()}-01T00:00:00+09:00`).toISOString(), ...ids, ...ids).first("n");
      if (n > 1) { const u = await maybeUpsell(env, uid, "flash_cap", { others: n - 1 }); if (u) card.upsells.push(u); }
    }
    if (card.upsells.length) msgs.push(text(card.upsells.join("\n\n")));
    return { messages: msgs.slice(0, 5), button: !card.upsells.length };
  }

  if (t.includes("プラン")) {
    await menu("plan");
    const u = await env.DB.prepare("SELECT age_band, plan, cycle, sub_status, period_end, cancel_at_period_end FROM users WHERE user_id = ?").bind(uid).first();
    if (u && u.plan === "paid") return one(planStatusText(u, portal), true);
    if (u && (u.age_band === survey.minor || u.age_band === survey.underage)) {
      // 16〜17歳には申込リンクを出さない（違いの表だけ）
      return { messages: [planFlex({ note: "みまもりプランは18歳以上の方が対象です。無料版のお知らせは、このままお使いいただけます。" })], button: true };
    }
    const trial = !(await trialUsed(env, uid));
    const note = (trial ? "初めてお申し込みの方は、最初の14日間が無料です。" : "以前に無料期間を使ったため、お申し込みの日から料金がかかります。") +
      "いつでもメニューから解約できます。18歳以上の方が対象です。";
    return { messages: [planFlex({ applyUrl: planPageUrl(), note, wait: !paidOpen() })], button: true };
  }
  if (t.includes("解約")) {
    await menu("cancel");
    const u = await env.DB.prepare("SELECT plan, stripe_customer FROM users WHERE user_id = ?").bind(uid).first();
    if (!u || u.plan !== "paid" || !u.stripe_customer) return one(`${NO_CONTRACT}無料版は、解約の手続きなしでお使いいただけます。`, true);
    return one(`解約・お支払い方法の変更はこちらから、いつでもできます。確認の画面を1つ見たあと、Stripe の手続きの画面が開きます（メールアドレスやパスワードの入力は要りません）：${portal}`, true);
  }
  if (t.includes("サービス")) {
    await menu("services");
    return one(`使ったサービスの登録・変更：${liffUrl()}`, true);
  }
  // 個別の相談には答えない（弁護士法72条）。決まった文面で公式の窓口へ案内するだけにする
  if (/対象|参加|訴訟|裁判|弁護士|もらえ|受け取れ|請求|申請/.test(t)) {
    return one(
      "当アカウントでは、対象になるかどうかや、申請・訴訟に参加すべきかどうかの判断はお答えしていません。\n" +
      "見舞金の対象や手続きは各社の公式発表で、集団訴訟の条件は各法律事務所の公式ページでご確認ください。" +
      "ご自身の状況について相談したい場合は、消費者ホットライン（188）や弁護士にご相談ください。");
  }
  return one(
    "当アカウントは公式発表の案内をしています。個別の状況に応じた判断や助言はできません。" +
    "お困りの場合は、消費者ホットライン（188）や弁護士にご相談ください。");
}

// 「プラン」：契約中の人には、いまの状態（D1 の users。Stripe の通知で更新）を返す
const jpDate = (iso) => {
  const d = new Date(Date.parse(iso) + 9 * 3600e3);
  return `${d.getUTCFullYear()}年${d.getUTCMonth() + 1}月${d.getUTCDate()}日`;
};
export function planStatusText(u, portal) {
  const price = u.cycle === "annual" ? "年3,000円（税込）" : "月300円（税込）";
  const kind = u.cycle === "annual" ? "年払い" : "月払い";
  const end = u.period_end ? jpDate(u.period_end) : null;
  const lines = [`みまもりプラン（${kind}）をご利用中です。`];
  if (u.cancel_at_period_end) {
    lines.push(end ? `解約の手続きが済んでいます。${end}までお使いいただけ、その後は無料版に戻ります（料金はかかりません）。` : "解約の手続きが済んでいます。期間の終わりまでお使いいただけます。");
  } else if (u.sub_status === "trialing") {
    lines.push(end ? `無料期間中です。${end}に無料期間が終わり、${price}の請求が始まります。` : "無料期間中です。");
  } else if (u.sub_status === "past_due") {
    lines.push("お支払いが確認できていません。下のページでお支払い方法をご確認ください。");
  } else if (end) {
    lines.push(`次の更新日は${end}です（${price}）。`);
  }
  lines.push(`お支払い方法の変更・解約はこちらから：${portal}`);
  return lines.join("\n");
}
