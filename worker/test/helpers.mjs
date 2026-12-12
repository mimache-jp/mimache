// テスト用の env と、外部APIの偽物
import { makeDB } from "./d1.mjs";

export function setup(extra = {}) {
  const sent = [];
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.startsWith("https://api.line.me/oauth2/v2.1/verify")) {
      const tok = new URLSearchParams(init.body).get("id_token");
      if (!tok || tok === "bad") return new Response("{}", { status: 400 });
      return new Response(JSON.stringify({ sub: tok }), { status: 200 });
    }
    sent.push({ url: u, body: init.body ? JSON.parse(init.body) : null, method: init.method || "GET" });
    return new Response(JSON.stringify(extra.lineResponse || {}), { status: 200 });
  };
  const env = {
    DB: makeDB(),
    LINE_CHANNEL_SECRET: "line-secret",
    LINE_CHANNEL_TOKEN: "line-token",
    LINE_LOGIN_CHANNEL_ID: "1",
    DELIVER_TOKEN: "deliver-token",
    OPERATOR_USER_ID: "Uoperator",
    DRY_RUN: "0",
    ...extra.env,
  };
  return { env, sent };
}

export const post = (path, body, headers = {}) =>
  new Request("https://w.example" + path, { method: "POST", headers: { "content-type": "application/json", ...headers }, body: JSON.stringify(body) });

export const STAGE1 = { age_band: "30代", gender: "答えない", source: "X" };
