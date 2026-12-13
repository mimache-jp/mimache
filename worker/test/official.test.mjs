// 自動で公式確認できていない事案の一覧（ダッシュボード）と、「受付中」の文面の確認用 API（運営者の確認での取り込みのあと）
import test from "node:test";
import assert from "node:assert/strict";
import { setup, post } from "./helpers.mjs";
import { route } from "../src/index.js";
import { compLine } from "../src/status.js";
import { unconfirmedCases } from "../src/admin.js";

const auth = { authorization: "Bearer deliver-token" };
const today = new Date().toISOString().slice(0, 10);

test("タイムズカー：現金またはeチケットは「3,000円相当」・手続きが必要", () => {
  const r = compLine({ amount_yen: 3000, amount_text: "現金3,000円または3,000円分のカーシェアeチケット（退会済み・未入会の方は現金3,000円）", app_required: 1 });
  assert.equal(r.amount, "3,000円相当");
  assert.equal(r.notes, "手続きが必要・期限 未公表");
});

test("status-preview：指定したサービスを登録した人に「受付中」で出る文面（鍵が要る。利用者のデータは使わない）", async () => {
  const { env } = setup();
  await route(post("/api/deliver", { incident_id: "times-op", service_id: "times", kind: "alert", silent: true, published: today,
    free_text: "【見舞金】タイムズカー", paid_text: "【見舞金】タイムズカー",
    record: { compensation_status: "あり", amount_yen: 3000, amount_text: "現金3,000円または3,000円分のカーシェアeチケット", application_required: true } }, auth), env);
  await route(post("/api/deliver", { incident_id: "nitori-op", service_id: "nitori", kind: "flash", silent: true, published: today,
    free_text: "【漏えいの公式発表】株式会社ニトリホールディングスが、不正アクセスにより個人情報が流出した可能性があると発表しました。",
    paid_text: "x", record: { compensation_status: "なし" } }, auth), env);
  assert.equal((await route(post("/api/status-preview", { service_ids: ["times"] }), env)).status, 401);
  const res = await (await route(post("/api/status-preview", { service_ids: ["times", "nitori", "../x"] }, auth), env)).json();
  assert.match(res.status, /タイムズ（パーク24）\s+3,000円相当\s+手続きが必要・期限 未公表/);
  assert.ok(res.rows.some((r) => r.service_id === "nitori" && r.free_text.includes("流出した可能性")));
});

test("自動で公式確認できていない事案：会社名・止まった理由・経過日数・報道のリンク（確認済みは出さない）", () => {
  const now = new Date("2026-12-20T00:00:00Z");
  const rows = unconfirmedCases({
    a: { status: "pending", company: "見本の会社", reason: "press_only", first_seen: "2026-12-13T09:00:00+09:00", press_urls: ["https://www.security-next.com/1"] },
    b: { status: "confirmed", company: "済んだ会社", reason: "blocked", first_seen: "2026-12-01T09:00:00+09:00" },
    c: { status: "pending", company: "別の会社", reason: "blocked", first_seen: "2026-12-19T09:00:00+09:00", press_urls: ["javascript:alert(1)"] },
  }, now);
  assert.deepEqual(rows, [
    { company: "見本の会社", reason: "報道だけで、公式発表がまだない", days: 7, press_url: "https://www.security-next.com/1" },
    { company: "別の会社", reason: "403・429などで取得できない", days: 1, press_url: null },
  ]);
});

test("link：事案をあとから登録できる会社にもひもづける（文面・金額は変えず、だれにも送らない）", async () => {
  const { env, sent } = setup();
  await route(post("/api/deliver", { incident_id: "auto-muji-com-1", service_id: "auto-muji-com", kind: "flash", silent: true, published: today,
    free_text: "【漏えいの公式発表】見本", paid_text: "【漏えいの公式発表】見本", record: { compensation_status: "あり", amount_yen: 1000 } }, auth), env);
  const before = sent.length;
  const r = await (await route(post("/api/deliver", { incident_id: "auto-muji-com-1", service_id: "auto-muji-com", kind: "link", silent: true,
    free_text: "", paid_text: "", service_ids: ["auto-muji-com", "muji", "../x"] }, auth), env)).json();
  assert.equal(r.linked, 2);
  assert.equal(sent.length, before);
  const links = (await env.DB.prepare("SELECT service_id FROM incident_services WHERE incident_id = ? ORDER BY service_id").bind("auto-muji-com-1").all()).results.map((x) => x.service_id);
  assert.deepEqual(links, ["auto-muji-com", "muji"]);
  const inc = await env.DB.prepare("SELECT free_text, amount_yen, kind FROM incidents WHERE id = ?").bind("auto-muji-com-1").first();
  assert.deepEqual({ ...inc }, { free_text: "【漏えいの公式発表】見本", amount_yen: 1000, kind: "flash" });
  assert.deepEqual(await (await route(post("/api/deliver", { incident_id: "nothing", service_id: "x", kind: "link", service_ids: ["muji"] }, auth), env)).json(), { linked: 0 });
});
