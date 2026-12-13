// next-batch.md 追加 B（あなたの状況・無料版5件・19時のまとめ・有料への案内）
import test from "node:test";
import assert from "node:assert/strict";
import { setup, post } from "./helpers.mjs";
import { route } from "../src/index.js";
import { answerMenu, answerFlash } from "../src/webhook.js";
import { NO_COMP_TEXT, STATUS_NOTE, statusCard, statusData, statusFlex, statusText } from "../src/status.js";
import { maybeUpsell, upsellText } from "../src/upsell.js";

const auth = { authorization: "Bearer deliver-token" };
const user = (env, id, plan = "free", age = "30代") =>
  env.DB.prepare("INSERT INTO users (user_id, created_at, plan, blocked, registered_at, age_band) VALUES (?, 'x', ?, 0, 'x', ?)").bind(id, plan, age).run();
const reg = (env, id, sid) => env.DB.prepare("INSERT INTO user_services (user_id, service_id) VALUES (?, ?)").bind(id, sid).run();
const today = new Date().toISOString().slice(0, 10);

async function seed(env) {
  const d = (id, sid, rec, extra = {}) => route(post("/api/deliver", { incident_id: id, service_id: sid, kind: "followup_compensation", silent: true,
    free_text: `【見舞金】${id}`, paid_text: `【見舞金】${id}`, published: today, record: rec, ...extra }, auth), env);
  await d("rakuten-sec-1", "rakuten-sec", { compensation_status: "あり", amount_yen: 2000, amount_text: "楽天ポイント2,000ポイント", application_required: false, eligibility: "対象のお客様" });
  await d("times-1", "times", { compensation_status: "あり", amount_yen: 3000, amount_text: "3,000円分のクーポン", application_required: true });
  await d("docomo-1", "docomo", { compensation_status: "検討中" });
  await d("ended-1", "times", { compensation_status: "あり", amount_yen: 9999, application_required: true, deadline: "2020-01-01" });
  await d("pending-1", "rakuten-sec", { compensation_status: "確認中", money_pending: true });
}

test("B の1：合計は公表済み・終了していない・金額が確かめられた分だけ。注意書きは合計のすぐ下", async () => {
  const { env } = setup();
  await seed(env);
  await user(env, "u");
  for (const s of ["rakuten-sec", "times", "docomo"]) await reg(env, "u", s);
  const names = { "rakuten-sec": "楽天証券", times: "タイムズカー", docomo: "NTTドコモ" };
  const d = await statusData(env, "u", { names });
  assert.equal(d.total, 5000);
  assert.deepEqual(d.items.map((i) => [i.name, i.amount, i.notes]).sort(), [
    ["タイムズカー", "3,000円相当", "手続きが必要・期限 未公表"],
    ["楽天証券", "2,000円相当", "対象条件あり・個別に案内"],
  ].sort());
  assert.deepEqual(d.considering, ["NTTドコモ"]);
  const t = statusText(d).split("\n");
  const at = t.findIndex((l) => l.startsWith("公表額の合計"));
  assert.equal(t[at], "公表額の合計　5,000円");
  assert.equal(t[at + 1], STATUS_NOTE);                                       // 合計のすぐ下
  assert.ok(t.includes("補償を検討中と発表：1件（NTTドコモ）"));
  const flex = statusFlex(d).contents.body.contents;
  const ti = flex.findIndex((c) => c.type === "box" && c.contents.some((x) => x.text === "公表額の合計"));
  assert.equal(flex[ti + 1].text, STATUS_NOTE);
  assert.ok(["md", "lg", "xl", "xxl"].includes(flex[ti + 1].size));          // 本文（md）と同じ大きさ以上
  assert.equal(statusText(d, { showTotal: false }).includes("公表額の合計"), false);   // config の features.status_total で止められる
});

test("B の1：見舞金がない人には合計の代わりの文を出す", async () => {
  const { env } = setup();
  await user(env, "n"); await reg(env, "n", "au");
  const d = await statusData(env, "n");
  assert.equal(d.items.length, 0);
  assert.ok(statusText(d).includes(NO_COMP_TEXT));
  assert.ok(!statusText(d).includes("公表額の合計"));
});

test("B の1・4：メニュー「受付中」の先頭に「あなたの状況」、有料への案内は同じ種類を30日に1回", async () => {
  const { env } = setup();
  await seed(env);
  await user(env, "u"); await reg(env, "u", "times");
  const r1 = await answerMenu(env, "u", "受付中");
  assert.equal(r1.messages[0].type, "flex");
  const up = r1.messages.at(-1).text;
  assert.match(up, /申請が必要な見舞金が1件あります（タイムズ（パーク24）・3,000円相当）。\n・受け取り手順の案内：無料 なし／みまもりプラン あり\n・期限のリマインド：無料 3日前／みまもりプラン 7日前と前日\n/);
  assert.match(up, /14日間無料（初めての方）。解約はいつでもできます。/);
  const r2 = await answerMenu(env, "u", "受付中");
  assert.ok(!r2.messages.some((m) => m.type === "text" && /内容を確認して申し込む/.test(m.text)));   // 30日に1回まで
  await user(env, "p", "paid"); await reg(env, "p", "times");
  assert.equal(await maybeUpsell(env, "p", "no_comp"), null);                  // 有料の人には出さない
  await user(env, "m", "free", "16〜17歳");
  assert.equal(upsellText("no_comp").includes("補償はあとから発表されることがあります。"), true);
});

test("B の3：無料版は5件まで（すでに超えている人はそのまま）。上限で案内を出す", async () => {
  const { env } = setup();
  await user(env, "u");
  const five = ["amazon", "au", "times", "docomo", "lawson"];
  const regReq = (services) => route(post("/api/register", { idToken: "u", services }), env);
  const ok = await (await regReq(five)).json();
  assert.equal(ok.ok, true);
  assert.ok(ok.status.upsells.some((u) => u.startsWith("無料版は5件までです。\n・登録できるサービス：無料 5件まで／みまもりプラン 無制限\n")));
  const r = await regReq([...five, "yahoo"]);
  assert.equal(r.status, 409);
  assert.equal((await r.json()).message, "登録できるサービスは、無料版は5件まで、みまもりプランは無制限です。");
  // すでに7件の人：増やさなければ入れ替えもできる
  await user(env, "old");
  for (const s of [...five, "yahoo", "line"]) await reg(env, "old", s);
  assert.equal((await route(post("/api/register", { idToken: "old", services: [...five, "yahoo", "paypay"] }), env)).status, 200);
  // 速報の「使っている」も上限なら登録しない
  await route(post("/api/deliver", { incident_id: "f1", service_id: "mercari", kind: "flash", free_text: "x", paid_text: "x", silent: true, record: {} }, auth), env);
  assert.match(await answerFlash(env, "u", "f1", "using"), /無料版で登録できるサービスは5件まで/);
  assert.equal(await env.DB.prepare("SELECT COUNT(*) n FROM user_services WHERE user_id = 'u'").first("n"), 5);
});

test("B の3：無料版のお知らせは19時のまとめ送りに入れ、有料はすぐ。訂正は無料でもすぐ", async () => {
  const { env, sent } = setup();
  await user(env, "f"); await reg(env, "f", "au");
  await user(env, "p", "paid"); await reg(env, "p", "au");
  const r = await (await route(post("/api/deliver", { incident_id: "c1", service_id: "au", kind: "followup_compensation", free_text: "【見舞金】無料", paid_text: "【見舞金】有料",
    record: { compensation_status: "あり", amount_yen: 500 } }, auth), env)).json();
  assert.equal(r.paid, 1);
  assert.equal(r.free, 1);
  const to = sent.filter((s) => s.url.endsWith("/message/multicast")).flatMap((s) => s.body.to);
  assert.deepEqual(to, ["p"]);
  const q = await env.DB.prepare("SELECT user_id, status FROM outbox").all();
  assert.deepEqual(q.results.map((x) => [x.user_id, x.status]), [["f", "queued"]]);
  await route(post("/api/deliver", { incident_id: "c1", service_id: "au", kind: "followup_correction", free_text: "【訂正】", paid_text: "【訂正】", record: {} }, auth), env);
  assert.ok(sent.filter((s) => s.url.endsWith("/message/multicast")).flatMap((s) => s.body.to).includes("f"));
});

test("B の3：有料の人には、登録した分野の事案でも「使っていますか」と聞く（無料は大きな事案だけ）", async () => {
  const { env, sent } = setup();
  await user(env, "p", "paid"); await reg(env, "p", "docomo");        // 通信
  await user(env, "f"); await reg(env, "f", "docomo");
  await route(post("/api/deliver", { incident_id: "s1", service_id: "softbank", kind: "flash", big: false, free_text: "【漏えい】", paid_text: "【漏えい】",
    ask_text: "【漏えいの公式発表】使っていますか", record: {} }, auth), env);
  const asked = sent.filter((s) => s.url.endsWith("/message/multicast") && s.body.messages[0].text.includes("使っていますか")).flatMap((s) => s.body.to);
  assert.deepEqual(asked, ["p"]);
});

test("B の7：ダッシュボードに状況を見た人数・合計の分布・案内の表示と申込・5件の人数", async () => {
  const { env } = setup();
  await seed(env);
  await user(env, "u"); for (const s of ["times", "rakuten-sec", "au", "docomo", "lawson"]) await reg(env, "u", s);
  await statusCard(env, "u");
  const { loadPlanFunnel, planFunnelSection } = await import("../src/admin.js");
  const p = await loadPlanFunnel(env);
  assert.equal(p.viewers, 1);
  assert.equal(p.buckets["5000-9999"], 1);
  assert.equal(p.atLimit, 1);
  assert.ok((p.shows.status_first || 0) + (p.shows.apply_needed || 0) >= 1);
  assert.match(planFunnelSection(p), /無料版で5件に達した人/);
});

test("追加 C の取り込み後：楽天証券とタイムズカーを登録した人の「あなたの状況」（タイムズは公式ページで確かめられず未取り込み）", async () => {
  const { env } = setup();
  // pipeline/importer.py が 2026-12-12 の取り込みで送った形（楽天証券 第4報）。タイムズ（第6報）は公式ページが 403 で unverified
  await route(post("/api/deliver", { incident_id: "rakuten-sec-imp", service_id: "rakuten-sec", kind: "alert", silent: true,
    free_text: "x", paid_text: "x", published: "2026-12-11", announced_at: "2026-12-11",
    record: { compensation_status: "あり", has_compensation: true, amount_yen: 2000, amount_text: "お一人あたり2,000円の現金相当",
      eligibility: "個人情報に加え、商品別資産情報・申告した年収情報・申告した資産情報のいずれか1つ以上が漏えいしたお客様",
      application_required: false, official_url: "https://www.rakuten-sec.co.jp/web/company/newsrelease/pdf/press2026121101.pdf" } }, auth), env);
  await user(env, "t"); await reg(env, "t", "rakuten-sec"); await reg(env, "t", "times");
  const d = await statusData(env, "t", { names: { "rakuten-sec": "楽天証券", times: "タイムズカー" }, now: new Date("2026-12-12T03:00:00Z") });
  assert.equal(statusText(d), [
    "あなたが登録したサービスで", "公表されている見舞金・お詫び", "",
    "楽天証券　2,000円相当　対象条件あり・個別に案内",
    "─────────", "公表額の合計　2,000円", STATUS_NOTE, "",
    "過去12か月に公表された漏えい：1件",
  ].join("\n"));
});
