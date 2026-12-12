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

export async function operatorPush(env, t) {
  if (!env.OPERATOR_USER_ID) return false;
  const res = await lineCall(env, "/message/push", { to: env.OPERATOR_USER_ID, messages: [text(String(t).slice(0, 4900))] });
  return res.ok;
}
