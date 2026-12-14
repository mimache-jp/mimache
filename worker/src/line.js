// LINE Messaging API
const LINE_API = "https://api.line.me/v2/bot";

export async function lineCall(env, path, body, method = "POST") {
  const res = await fetch(`${LINE_API}${path}`, {
    method,
    headers: { "content-type": "application/json", authorization: `Bearer ${env.LINE_CHANNEL_TOKEN}` },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) console.error("LINE API", path, res.status, await res.text());
  return res;
}
export async function lineGet(env, path) {
  const res = await fetch(`${LINE_API}${path}`, { headers: { authorization: `Bearer ${env.LINE_CHANNEL_TOKEN}` } });
  if (!res.ok) return null;
  return res.json();
}

export const text = (t, quickReply) => (quickReply ? { type: "text", text: t, quickReply } : { type: "text", text: t });

// 返信（reply）は通数に入らない
export const reply = (env, token, messages) => lineCall(env, "/message/reply", { replyToken: token, messages });

// 利用者への push は DRY_RUN が "0" のときだけ（運営者あての連絡は operatorPush を使う）
export const liveDelivery = (env) => env.DRY_RUN === "0";

// 運営者への知らせ。すべて D1（operator_notices）に記録し、ダッシュボードの「運営者への知らせ」に出す。
// LINE に送るのは急ぎのもの（停止アラート・確認待ち・X の再許可・誤送信のおそれ）だけ。急ぎでないものは { quiet: true } で記録だけ
export async function operatorPush(env, t, { quiet = false } = {}) {
  const body = String(t).slice(0, 4900);
  try {
    await env.DB.prepare("INSERT INTO operator_notices (at, text, line) VALUES (?, ?, ?)").bind(new Date().toISOString(), body, quiet ? 0 : 1).run();
    await env.DB.prepare("DELETE FROM operator_notices WHERE at < ?").bind(new Date(Date.now() - 90 * 864e5).toISOString()).run();
  } catch (e) { console.error(e); }
  if (quiet || !env.OPERATOR_USER_ID) return false;
  const res = await lineCall(env, "/message/push", { to: env.OPERATOR_USER_ID, messages: [text(body)] });
  return res.ok;
}
