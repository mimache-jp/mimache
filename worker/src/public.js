// 公開してよい JSON（LIFF と同じオリジンから配信するので CORS は不要）
import { config } from "./config.js";
import services from "../../data/services.json" with { type: "json" };
import { json } from "./util.js";

// 登録フォーム用のサービス一覧。名前と分野だけで、巡回先や内部情報は出さない
export const publicServices = () =>
  Object.entries(services).map(([id, s]) => ({ id, name: s.name, category: s.category || "その他" }));

export const servicesJson = () => json(publicServices(), 200, { "cache-control": "max-age=300" });
export const configJson = () => json(config, 200, { "cache-control": "max-age=300" });
