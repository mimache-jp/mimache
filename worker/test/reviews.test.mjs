// 運営者の確認待ち（reviews.js）・訂正の届け先・「あなたの状況」の表示
import test from "node:test";
import assert from "node:assert/strict";
import { setup, post } from "./helpers.mjs";
import { route } from "../src/index.js";
import { checkToken, newToken, officialUrlOk, reviewPostback, reviewStats, reviewUrlPaste, TOKEN_HOURS } from "../src/reviews.js";
import { recordRecipients } from "../src/outbox.js";
import { statusData, statusText } from "../src/status.js";

const auth = { authorization: "Bearer deliver-token" };
const pushes = (sent) => sent.filter((s) => s.url.endsWith("/message/push"));
const user = (env, id, plan = "free") =>
  env.DB.prepare("INSERT INTO users (user_id, created_at, plan, blocked, registered_at) VALUES (?, 'x', ?, 0, 'x')").bind(id, plan).run();
const reg = (env, id, sid) => env.DB.prepare("INSERT INTO user_services (user_id, service_id) VALUES (?, ?)").bind(id, sid).run();

const REVIEW = {
  id: "rv-abc123", type: "press", incident_id: "shop-press-1", company: "サンプル通販", service_ids: ["shop"],
  official_url: "https://www.sample-shop.co.jp/news/",
  proposal: { amount_yen: 500, amount_text: "おわびとして500円分のQUOカードを送付する", who: "対象の会員", procedure: "申請は不要という",
    url_kind: "list", domains: ["sample-shop.co.jp"], press: [{ outlet: "NHK", url: "https://www3.nhk.or.jp/n/1" }, { outlet: "朝日新聞", url: "https://www.asahi.com/a/1" }] },
};
const create0 = async (env, over = {}) => (await route(post("/api/reviews", { ...REVIEW, ...over }, auth), env)).json();
// Claude の確認と合わなかったとき（card）：合わない点とボタンつきのカード。ボタンの試験はこの形で
const card = async (env, id = REVIEW.id, extra = {}) => (await route(post("/api/reviews", { id, card: true, note: "合わない点：金額", ...extra }, auth), env)).json();
const create = async (env, over = {}) => { const r = await create0(env, over); await card(env, over.id || REVIEW.id); return r; };
const flexOf = (sent) => pushes(sent).at(-1).body.messages.find((m) => m.type === "flex");
const dataOf = (flex, label) => flex.contents.footer.contents.find((b) => b.action.label === label).action;

test("作ると運営者にだけ短い知らせ（リンクもボタンもなし）。Claude の確認と合わないときだけ、合わない点とカード（ボタン3つ・候補URL・報道2件）", async () => {
  const { env, sent } = setup({ env: { DRY_RUN: "1" } });
  const r = await create0(env);
  assert.equal(r.created, true);
  let p = pushes(sent);
  assert.equal(p.length, 1);
  assert.equal(p[0].body.to, "Uoperator");                                             // 試運転中も運営者には届く
  assert.deepEqual(p[0].body.messages, [{ type: "text", text: "確認待ち：サンプル通販。Claude が確認します（急ぐときはチャットに『確認』と送ってください）" }]);
  assert.equal((await env.DB.prepare("SELECT COUNT(*) AS n FROM review_tokens").first()).n, 0);   // ボタンの合図も作らない
  await route(post("/api/reviews", { id: REVIEW.id, renotify: true }, auth), env);
  assert.match(pushes(sent)[1].body.messages[0].text, /^（1回目の知らせ直し）確認待ち：サンプル通販。/);
  const c = await card(env, REVIEW.id, { patch: { amount_yen: 5000, amount_text: "現金5,000円", who: "対象の人", procedure: "個別に案内", deadline: null, official_url: "https://evil.example.com/x" } });
  assert.equal(c.card, true);
  p = pushes(sent);
  assert.equal(p.length, 3);
  assert.deepEqual(p[2].body.messages[0], { type: "text", text: "合わない点：金額" });
  const flex = p[2].body.messages[1];
  assert.ok(JSON.stringify(flex.contents.body).includes("現金5,000円"));                   // Claude が読んだ内容をカードに出す
  assert.ok(!JSON.stringify(flex.contents.body).includes("evil.example.com"));             // 公式ドメインでない URL は差し替えない
  await route(post("/api/reviews/done", { id: REVIEW.id, status: "canceled" }, auth), env);
  assert.equal((await card(env)).skipped, "not_open");
});

test("カードの中身（ボタン3つ・候補URL・報道2件）。同じ id は作り直さない", async () => {
  const { env, sent } = setup({ env: { DRY_RUN: "1" } });
  await create(env);
  const flex = flexOf(sent);
  assert.equal(flex.type, "flex");
  assert.ok(flex.altText.length <= 400);
  assert.deepEqual(flex.contents.footer.contents.map((b) => b.action.label), ["合っている・送る", "金額を直す", "違う・送らない"]);
  assert.match(dataOf(flex, "金額を直す").uri, /^https:\/\/liff\.line\.me\/[^/]+\/review\.html\?t=/);
  const body = JSON.stringify(flex.contents.body);
  for (const s of ["サンプル通販", "500円", "おわびとして500円分", "対象の会員", "申請は不要という", "https://www.sample-shop.co.jp/news/", "NHK", "朝日新聞", "公式ドメインのお知らせ一覧", "そのまま送ります"]) assert.ok(body.includes(s), s);
  assert.equal((await create0(env)).exists, true);
  assert.equal(pushes(sent).length, 2);
});

test("公式URLは公式ドメインの https だけ", () => {
  assert.equal(officialUrlOk("https://www.sample-shop.co.jp/news/1", ["sample-shop.co.jp"]), true);
  assert.equal(officialUrlOk("http://www.sample-shop.co.jp/", ["sample-shop.co.jp"]), false);
  assert.equal(officialUrlOk("https://sample-shop.co.jp.evil.com/", ["sample-shop.co.jp"]), false);
  assert.equal(officialUrlOk("https://evilsample-shop.co.jp/", ["sample-shop.co.jp"]), false);
});

test("ボタン：運営者だけ・1回だけ・押すとほかのボタンも使えなくなる", async () => {
  const { env, sent } = setup({ env: { DRY_RUN: "1" } });
  await create(env);
  const flex = flexOf(sent);
  const ok = dataOf(flex, "合っている・送る").data, no = dataOf(flex, "違う・送らない").data;
  assert.match(await reviewPostback(env, "Ustranger", ok), /使えません/);
  assert.equal((await env.DB.prepare("SELECT status FROM reviews").first()).status, "open");
  assert.match(await reviewPostback(env, "Uoperator", ok), /合っている・送る.*試運転中/);
  const r = await env.DB.prepare("SELECT status, decided_at FROM reviews").first();
  assert.equal(r.status, "ok");
  assert.ok(r.decided_at);
  assert.match(await reviewPostback(env, "Uoperator", ok), /使えません/);              // 2回目
  assert.match(await reviewPostback(env, "Uoperator", no), /使えません/);              // ほかのボタンも
  assert.equal((await env.DB.prepare("SELECT status FROM reviews").first()).status, "ok");
});

test("合図：署名を変えたもの・72時間を過ぎたものは使えない", async () => {
  const { env } = setup();
  await create(env);
  const tok = await newToken(env, REVIEW.id, "ok");
  assert.ok(await checkToken(env, tok));
  const [id, exp, sig] = tok.split(".");
  assert.equal(await checkToken(env, `${id}.${exp}.${sig.replace(/^./, (c) => (c === "a" ? "b" : "a"))}`), null);
  assert.equal(await checkToken(env, `${id}.${Number(exp) + 60}.${sig}`), null);
  assert.equal(await checkToken(env, tok, { nowMs: Date.now() + (TOKEN_HOURS * 3600 + 60) * 1000 }), null);
});

test("金額がないときは「合っている」で送れない（合図も残る）。公式URLは貼ったものを公式ドメインか確かめて受け付ける", async () => {
  const { env, sent } = setup();
  await create(env, { official_url: null, proposal: { ...REVIEW.proposal, amount_yen: null } });
  const ok = dataOf(flexOf(sent), "合っている・送る").data;
  assert.match(await reviewPostback(env, "Uoperator", ok), /公式URLがまだありません/);
  assert.equal(await reviewUrlPaste(env, "Ustranger", "https://www.sample-shop.co.jp/news/9"), null);
  assert.match(await reviewUrlPaste(env, "Uoperator", "https://evil.example.com/news/9"), /受け付けませんでした/);
  assert.match(await reviewUrlPaste(env, "Uoperator", "https://www.sample-shop.co.jp/news/9"), /受け付けました/);
  assert.equal((await env.DB.prepare("SELECT official_url FROM reviews").first()).official_url, "https://www.sample-shop.co.jp/news/9");
  assert.equal(pushes(sent).length, 3);                                                // 作る（短い知らせ）・カード・新しいボタンで知らせ直し
  assert.match(await reviewPostback(env, "Uoperator", dataOf(flexOf(sent), "合っている・送る").data), /金額が分からない/);
  assert.equal((await env.DB.prepare("SELECT status FROM reviews").first()).status, "open");
});

test("LIFF で直す：運営者のログインだけ・公式ドメインと金額を確かめて記録・1回だけ", async () => {
  const { env, sent } = setup();
  await create(env);
  const t = new URL(dataOf(flexOf(sent), "金額を直す").uri).searchParams.get("t");
  const call = async (idToken, values) => route(post("/api/review-edit", { idToken, token: t, values }), env);
  assert.equal((await call("Ustranger")).status, 403);
  const cur = await (await call("Uoperator")).json();
  assert.equal(cur.values.amount_yen, 500);
  assert.deepEqual(cur.domains, ["sample-shop.co.jp"]);
  const bad = await call("Uoperator", { amount_yen: "500", official_url: "https://evil.example.com/" });
  assert.equal(bad.status, 400);
  const good = await call("Uoperator", { amount_yen: "1,000", amount_text: "1,000円分の電子マネー", who: "会員", procedure: "申請は不要", deadline: "2027-01-31", official_url: "https://www.sample-shop.co.jp/news/9" });
  assert.equal(good.status, 200);
  const r = await env.DB.prepare("SELECT status, decided FROM reviews").first();
  assert.equal(r.status, "edit");
  assert.equal(JSON.parse(r.decided).amount_yen, 1000);
  assert.equal((await call("Uoperator", { amount_yen: "2000", official_url: "https://www.sample-shop.co.jp/news/9" })).status, 410);
  const list = await (await route(new Request("https://w.example/api/reviews", { headers: auth }), env)).json();
  assert.equal(list.reviews[0].values.amount_yen, 1000);                                // pipeline が送る内容
});

test("pipeline からの終わり：review_pending を外す。知らせ直しは4回まで", async () => {
  const { env, sent } = setup();
  await env.DB.prepare("INSERT INTO incidents (id, service_id, official_url, free_text, paid_text, kind, updated_at) VALUES ('shop-press-1', 'shop', 'u', 'f', 'p', 'press_notice', 'x')").run();
  await create(env);
  assert.equal((await env.DB.prepare("SELECT review_pending FROM incidents").first()).review_pending, 1);
  for (let i = 0; i < 5; i++) await route(post("/api/reviews", { id: REVIEW.id, renotify: true }, auth), env);
  assert.equal(pushes(sent).length, 5);                                                // 作る・カード（2回）のあと、知らせ直しは4回まで
  await route(post("/api/reviews/done", { id: REVIEW.id, status: "canceled" }, auth), env);
  assert.equal((await env.DB.prepare("SELECT review_pending FROM incidents").first()).review_pending, 0);
  const tokens = (await env.DB.prepare("SELECT used_at FROM review_tokens").all()).results;
  assert.ok(tokens.every((x) => x.used_at));                                          // 取り消したらボタンは使えない
  const s = await reviewStats(env);
  assert.equal(s.open, 0);
});

test("「あなたの状況」：確認待ちは「報道あり・公式で確認中」と出し、合計に入れない", async () => {
  const { env } = setup();
  await user(env, "u1"); await reg(env, "u1", "shop"); await reg(env, "u1", "other");
  const ins = (id, sid, yen, pending) => env.DB.prepare("INSERT INTO incidents (id, service_id, official_url, free_text, paid_text, kind, updated_at, comp_status, amount_yen, review_pending) VALUES (?, ?, 'u', 'f', 'p', 'followup_compensation', '2026-12-13', 'あり', ?, ?)").bind(id, sid, yen, pending).run();
  await ins("a", "shop", 500, 1);
  await ins("b", "other", 1000, 0);
  const d = await statusData(env, "u1", { names: { shop: "サンプル通販", other: "見本" } });
  assert.equal(d.total, 1000);
  assert.deepEqual(d.reported, ["サンプル通販"]);
  assert.match(statusText(d), /報道あり・公式で確認中：サンプル通販/);
});

test("訂正は、前のお知らせを受け取った全員へ（無料・有料・いまの登録にかかわらず）", async () => {
  const { env, sent } = setup();
  await user(env, "paid1", "paid"); await reg(env, "paid1", "shop");
  await user(env, "free1"); // 受け取ったあと登録を外した無料の人
  await user(env, "free2"); await reg(env, "free2", "shop");   // 登録しているが、前のお知らせは受け取っていない
  await recordRecipients(env, [["inc1", "paid1"], ["inc0", "free1"]]);
  const r = await (await route(post("/api/deliver", { incident_id: "inc1", service_id: "shop", kind: "followup_correction",
    free_text: "【訂正】無料", paid_text: "【訂正】有料", record: { official_url: "https://www.sample-shop.co.jp/n/1" }, prior_ids: ["inc0"] }, auth), env)).json();
  assert.equal(r.to, "recipients");
  const mc = sent.filter((s) => s.url.endsWith("/message/multicast"));
  const to = Object.fromEntries(mc.flatMap((m) => m.body.to.map((u) => [u, m.body.messages[0].text])));
  assert.deepEqual(to, { paid1: "【訂正】有料", free1: "【訂正】無料" });
});

test("お知らせを送ると、受け取った人が残る", async () => {
  const { env } = setup();
  await user(env, "paid1", "paid"); await reg(env, "paid1", "shop");
  await route(post("/api/deliver", { incident_id: "inc9", service_id: "shop", kind: "followup_compensation", free_text: "f", paid_text: "p",
    record: { official_url: "https://www.sample-shop.co.jp/n/1", compensation_status: "あり" } }, auth), env);
  const rows = (await env.DB.prepare("SELECT incident_id, user_id FROM incident_recipients").all()).results;
  assert.deepEqual(rows, [{ incident_id: "inc9", user_id: "paid1" }]);
});

test("「あなたの状況」：公式で見舞金ありと確認したが額がないものは「見舞金あり（金額未定）」などと出し、合計に入れない。額が出たら消える", async () => {
  const { env } = setup();
  await user(env, "u1"); await reg(env, "u1", "shop"); await reg(env, "u1", "other"); await reg(env, "u1", "third");
  const send = (id, sid, record) => route(post("/api/deliver", { incident_id: id, service_id: sid, kind: "followup_compensation", free_text: "f", paid_text: "p",
    record: { official_url: "https://www.sample-shop.co.jp/n/1", compensation_status: "あり", ...record }, review_pending: false }, auth), env);
  await send("p1", "shop", { amount_state: "未定" });
  await send("p2", "other", { amount_state: "一律の額なし" });
  await send("p3", "third", { amount_yen: 1000, amount_text: "1,000円" });
  await send("p4", "shop", { amount_state: "勝手な値" });                                   // 決まった値のほかは入れない
  const names = { shop: "サンプル通販", other: "見本", third: "三番目" };
  let d = await statusData(env, "u1", { names });
  assert.equal(d.total, 1000);
  assert.deepEqual([...d.undecided].sort((a, b) => a.state.localeCompare(b.state)), [{ name: "見本", state: "一律の額なし" }, { name: "サンプル通販", state: "未定" }].sort((a, b) => a.state.localeCompare(b.state)));
  const text = statusText(d);
  assert.match(text, /見舞金あり（金額未定）：サンプル通販/);
  assert.match(text, /補償あり（一律の金額なし）：見本/);
  await send("p1", "shop", { amount_yen: 3000, amount_text: "3,000円" });                    // 額が公式に出た
  d = await statusData(env, "u1", { names });
  assert.equal(d.total, 4000);
  assert.deepEqual(d.undecided, [{ name: "見本", state: "一律の額なし" }]);
});
