// /health：DB につながるかと、必須の設定値が入っているかだけを返す（値そのものは返さない）
import { json } from "./util.js";

export const REQUIRED = ["LINE_CHANNEL_SECRET", "LINE_CHANNEL_TOKEN", "DELIVER_TOKEN", "OPERATOR_USER_ID"];
export const OPTIONAL = ["STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET", "GH_DISPATCH_TOKEN"];

export async function health(env) {
  let db = false;
  try {
    db = (await env.DB.prepare("SELECT 1 AS ok").first("ok")) === 1;
  } catch (e) {
    db = false;
  }
  const missing = REQUIRED.filter((k) => !env[k]);
  const ok = db && missing.length === 0;
  return json({ ok, db, missing, optional_missing: OPTIONAL.filter((k) => !env[k]), dry_run: env.DRY_RUN !== "0" }, ok ? 200 : 503, { "cache-control": "no-store" });
}
