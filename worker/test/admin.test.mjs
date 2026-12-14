import test from "node:test";
import assert from "node:assert/strict";
import { writeFileSync } from "node:fs";
import { setup, post } from "./helpers.mjs";
import { route } from "../src/index.js";
import { answerMenu } from "../src/webhook.js";
import { signAdmin, loadDashboard, renderDashboard, monthlySummary } from "../src/admin.js";
import { monthlyReport } from "../src/cron.js";

const get = (env, path) => route(new Request("https://w.example" + path), env);

async function seed(env) {
  const days = [];
  const d0 = Date.now() - 70 * 864e5;
  for (let i = 0; i < 70; i++) {
    const day = new Date(d0 + i * 864e5 + 9 * 3600e3).toISOString().slice(0, 10);
    days.push(day);
    const breakdown = JSON.stringify({ age: { "20代": 5 + i, "30代": 8 }, gender: { 女性: 7, 男性: 6 }, source: { X: 4 + i, 検索: 3 }, services: { amazon: 10 + i, mercari: 4 } });
    await env.DB.prepare("INSERT INTO kpi_daily (day, friends, friends_new, blocks, paid, paid_starts, cancels, revenue, refunds, messages, mrr, deferred, breakdown, created_at) VALUES (?, ?, 1, 0, ?, 0, 0, ?, 0, 3, ?, 1500, ?, 'x')")
      .bind(day, 10 + i, Math.floor(i / 10), i % 7 ? 0 : 300, 300 * Math.floor(i / 10), breakdown).run();
  }
  await env.DB.prepare("INSERT INTO cohorts (cohort, month, months_since, size, active, paid) VALUES ('2026-10', '2026-10', 0, 10, 10, 0), ('2026-10', '2026-11', 1, 10, 7, 1), ('2026-11', '2026-11', 0, 6, 6, 0)").run();
}

test("/admin：署名なし・違う署名・期限切れは 404", async () => {
  const { env } = setup();
  assert.equal((await get(env, "/admin")).status, 404);
  const qs = await signAdmin(env);
  assert.equal((await get(env, "/admin?" + qs.replace(/sig=([0-9a-f])/, (m, c) => "sig=" + (c === "0" ? "1" : "0")))).status, 404);   // 必ず別の署名にする（たまたま 00 で始まる署名でも）
  const old = await signAdmin(env, Date.now() - 11 * 60 * 1000);
  assert.equal((await get(env, "/admin?" + old)).status, 404);
  const ok = await get(env, "/admin?" + qs);
  assert.equal(ok.status, 200);
  assert.match(await ok.text(), /ダッシュボード/);
});

test("/admin：鍵が違えば別の署名になる（他の環境の URL は使えない）", async () => {
  const a = setup().env;
  const b = setup({ env: { DELIVER_TOKEN: "other" } }).env;
  assert.equal((await get(b, "/admin?" + (await signAdmin(a)))).status, 404);
});

test("「ダッシュボード」は運営者にだけ URL を返す", async () => {
  const { env } = setup();
  const op = await answerMenu(env, "Uoperator", "ダッシュボード");
  assert.match(op.messages[0].text, /\/admin\?exp=\d+&sig=[0-9a-f]{64}/);
  const other = await answerMenu(env, "Uother", "ダッシュボード");
  assert.doesNotMatch(other.messages[0].text, /admin/);
});

test("ダッシュボードはデータがなくても、あっても表示でき、CSV に利用者IDが出ない", async () => {
  const { env } = setup();
  const empty = renderDashboard(await loadDashboard(env), "q");
  assert.match(empty, /友だち数/);
  await seed(env);
  await env.DB.prepare("INSERT INTO users (user_id, created_at) VALUES ('U0123456789abcdef0123456789abcdef', 'x')").run();
  const html = renderDashboard(await loadDashboard(env), "q");
  for (const w of ["有料会員数", "MRR", "有料転換率", "解約率", "ブロック率", "アンケート回答率", "配信数", "利益", "前受金残高", "撤退ライン", "コホート", "上位20"]) assert.ok(html.includes(w), w);
  if (process.env.DASHBOARD_SAMPLE) writeFileSync(process.env.DASHBOARD_SAMPLE, html);
  const qs = await signAdmin(env);
  for (const p of ["/admin/report.csv", "/admin/finance.csv", "/admin/report.html"]) {
    const r = await get(env, `${p}?${qs}`);
    assert.equal(r.status, 200);
    assert.doesNotMatch(await r.text(), /U[0-9a-f]{32}/);
  }
});

test("月次レポート：毎月1日だけ、要点5行を運営者に送る", async () => {
  const { env, sent } = setup();
  assert.equal(await monthlyReport(env, new Date("2026-12-14T23:00:00Z")), null);
  const text = await monthlyReport(env, new Date("2026-12-31T23:00:00Z"));
  assert.match(text, /2026-12/);
  for (const w of ["友だち数", "有料会員数", "MRR", "解約率", "利益"]) assert.ok(text.includes(w));
  assert.equal(sent.filter((s) => s.url.endsWith("/message/push")).length, 0);   // 急ぎでないので LINE には送らず記録だけ
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM operator_notices WHERE line = 0").first("n"), 1);
  assert.equal(monthlySummary({ month: "2026-12", profit: null }).includes("未入力"), true);
});

test("ダッシュボード：手がかり→確認済み→速報の件数、自動で追加した会社、見舞金の事案の登録者数、使っているの件数、AI 費用", async () => {
  const { env } = setup();
  const month = new Date(Date.now() + 9 * 3600e3).toISOString().slice(0, 7);
  const put = (name, body) => env.DB.prepare("INSERT OR REPLACE INTO pipeline_state (name, body, updated_at) VALUES (?, ?, 'x')").bind(name, JSON.stringify(body)).run();
  await put("metrics.json", { months: { [month]: { leads: 42, confirmed: 5, flashed: 3, auto_added: 1, ai_tokens: 123456, ai_usd: 1.5 } } });
  await put("services_auto.json", { "auto-mihon-co-jp": { name: "見本商事", added_at: "2026-12-12", evidence_url: "https://www.mihon.co.jp/a", auto_added: true } });
  await env.DB.prepare("INSERT INTO incidents (id, service_id, official_url, deadline, free_text, paid_text, kind, updated_at, comp_status) VALUES ('c1', 'auto-mihon-co-jp', 'https://www.mihon.co.jp/a', '2027-01-31', 'f', 'p', 'flash', 'x', 'あり')").run();
  await env.DB.prepare("INSERT INTO user_services (user_id, service_id) VALUES ('u1', 'auto-mihon-co-jp'), ('u2', 'auto-mihon-co-jp')").run();
  await env.DB.prepare("INSERT INTO flash_answers (user_id, incident_id, answer, at) VALUES ('u1', 'c1', 'using', 'x'), ('u3', 'c1', 'not_using', 'x')").run();
  const d = await loadDashboard(env);
  assert.deepEqual([d.tracking.leads, d.tracking.confirmed, d.tracking.flashed], [42, 5, 3]);
  assert.equal(d.tracking.ai.yen, Math.round(1.5 * 155));
  assert.equal(d.tracking.ai.per_incident_yen, Math.round((1.5 * 155) / 5));
  assert.deepEqual(d.tracking.comp.map((r) => [r.service_id, r.registered]), [["auto-mihon-co-jp", 2]]);
  assert.deepEqual(d.tracking.answers.map((r) => [r.using_n, r.not_n]), [[1, 1]]);
  const html = renderDashboard(d, "q");
  for (const w of ["事案の追跡", "42 → 5 → 3", "今月の AI 費用", "事案1件あたりの AI 費用", "見本商事", "使っていない"]) assert.ok(html.includes(w), w);
});
