// 公開してよい JSON（LIFF と同じオリジンから配信するので CORS は不要）
import { paidOpen } from "./waitlist.js";
import { config } from "./config.js";
import services from "../../data/services.json" with { type: "json" };
import { json } from "./util.js";

const pub = (id, s) => ({ id, name: s.name, category: s.category || "その他", ...(s.auto_added ? { auto_added: true } : {}) });

// 登録フォーム用のサービス一覧。名前と分野だけで、巡回先や内部情報は出さない
export const publicServices = () => Object.entries(services).map(([id, s]) => pub(id, s));

// 巡回が自動で追加した会社（D1 の pipeline_state の services_auto.json）。読めなければ空
export async function autoServices(env) {
  try {
    const row = await env.DB.prepare("SELECT body FROM pipeline_state WHERE name = ?").bind("services_auto.json").first();
    const all = row ? JSON.parse(row.body) : {};
    return Object.fromEntries(Object.entries(all).filter(([id, s]) => /^[a-z0-9_-]{1,40}$/.test(id) && !services[id] && s && s.name));
  } catch {
    return {};
  }
}

// services.json（運営者が確かめた会社）＋自動で追加した会社
export async function allServices(env) {
  const autos = await autoServices(env);
  return [...publicServices(), ...Object.entries(autos).map(([id, s]) => pub(id, { ...s, category: s.category || "自動追加" }))];
}

export const serviceNames = async (env) => Object.fromEntries((await allServices(env)).map((s) => [s.id, s.name]));

export const servicesJson = async (env) => json(await allServices(env), 200, { "cache-control": "max-age=300" });
// paid_open：みまもりプランの本番の申し込みを受け付けているか（まだなら各画面で「開始したら知らせてもらう」を出す）
export const configJson = () => json({ ...config, paid_open: paidOpen() }, 200, { "cache-control": "max-age=300" });

// 一覧にないサービスとして入力された名前を、登録できる会社の名前・別名・旧社名・運営会社と照らす（next-batch.md 追加 A の4）
export const normName = (s) => String(s || "").normalize("NFKC").toLowerCase()
  .replace(/株式会社|有限会社|\(株\)|（株）|合同会社|ホールディングス|holdings|inc\.?|co\.,?\s*ltd\.?|corporation/g, "")
  .replace(/[\s・･'’"“”「」『』()（）［］\[\]【】.,、。!！?？\-ー－‐_\/／]+/g, "");

export async function matchService(env, input) {
  const key = normName(input);
  if (key.length < 2) return null;
  let autos = {};
  try { autos = await autoServices(env); } catch { autos = {}; }
  const all = { ...autos, ...services };
  let hit = null;
  for (const [id, s] of Object.entries(all)) {
    const names = [s.name, s.operator, ...(s.keywords || []), ...(s.aliases || []), ...(s.former_names || [])].map(normName).filter((n) => n.length >= 2);
    if (names.includes(key)) return id;                 // 完全に一致
    if (!hit && names.some((n) => n.length >= 3 && key.length >= 3 && (n.startsWith(key) || key.startsWith(n)))) hit = id;
  }
  return hit;
}

// 同じ分野（category）のサービスの id（みまもりプランの「登録した分野の事案」。「その他」「自動追加」は分野として扱わない）
export async function sameCategoryIds(env, ids) {
  let autos = {};
  try { autos = await autoServices(env); } catch { autos = {}; }
  const all = { ...autos, ...services };
  const cats = new Set(ids.map((id) => (all[id] || {}).category).filter((c) => c && c !== "その他" && c !== "自動追加"));
  if (!cats.size) return [];
  return Object.entries(all).filter(([id, s]) => cats.has(s.category) && !ids.includes(id)).map(([id]) => id).slice(0, 200);
}
