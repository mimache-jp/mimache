// 秘密ではない設定（config/public.json）。デプロイ時に一緒に取り込まれる
import config from "../../config/public.json" with { type: "json" };

export { config };
export const stripeConf = () => config.stripe[config.stripe.active] || {};
export const portalUrl = () => stripeConf().portal_url || "";
