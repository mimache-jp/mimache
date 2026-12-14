// SNS 投稿の素材：受付中の一覧を渡す・素材を預かる・運営者にだけ知らせる・署名つきでダウンロード
import test from "node:test";
import assert from "node:assert/strict";
import { setup, post } from "./helpers.mjs";
import { route } from "../src/index.js";
import { admin, signAdmin } from "../src/admin.js";
import { weekKey } from "../src/sns.js";

const auth = { authorization: "Bearer deliver-token" };
const PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==";
const add = (env, id, comp, deadline, ended = 0) => env.DB.prepare(
  "INSERT INTO incidents (id, service_id, official_url, deadline, free_text, paid_text, kind, updated_at, comp_status, ended, amount_yen, published) VALUES (?, 'amazon', 'https://www.amazon.co.jp/n', ?, 'f', 'p', 'alert', '2026-12-01T00:00:00Z', ?, ?, 500, '2026-12-01')"
).bind(id, deadline, comp, ended).run();

test("受付中の見舞金・補償だけを渡し、素材を預かって運営者にだけ知らせる", async () => {
  const { env, sent } = setup();
  await add(env, "open1", "あり", "2099-01-31");
  await add(env, "past", "あり", "2020-01-01");
  await add(env, "ended", "あり", null, 1);
  await add(env, "wait", "検討中", null);
  const src = await (await route(new Request("https://w/api/sns/source", { headers: auth }), env)).json();
  assert.deepEqual(src.open.map((r) => r.id), ["open1"]);
  assert.equal(src.first_run, true);
  assert.equal((await route(new Request("https://w/api/sns/source"), env)).status, 401);
  const texts = { instagram: "i", threads: "t", x: "x", tiktok: "k" };
  assert.equal((await route(post("/api/sns", { kind: "weekly", title: "週", texts, image_b64: "bad", ids: ["open1"] }, auth), env)).status, 400);
  const res = await route(post("/api/sns", { kind: "weekly", title: "今週の分", texts, image_b64: PNG, ids: ["open1"] }, auth), env);
  assert.equal(res.status, 200);
  assert.equal(sent.filter((s) => s.url.endsWith("/message/push")).length, 0);   // 急ぎでないので LINE には送らず、ダッシュボードの記録だけ
  assert.match(await env.DB.prepare("SELECT text FROM operator_notices WHERE line = 0").first("text"), /投稿の素材ができました/);
  const src2 = await (await route(new Request("https://w/api/sns/source", { headers: auth }), env)).json();
  assert.equal(src2.week_done, true);
  assert.deepEqual(src2.new_ids, []);
  const qs = await signAdmin(env);
  const page = await (await admin(new Request(`https://w/admin?${qs}`), env)).text();
  assert.match(page, /SNS 投稿の素材/);
  const png = await admin(new Request(`https://w/admin/sns/1.png?${qs}`), env);
  assert.equal(png.headers.get("content-type"), "image/png");
  const txt = await (await admin(new Request(`https://w/admin/sns/1.txt?${qs}`), env)).text();
  assert.match(txt, /==== Instagram ====/);
  assert.equal((await admin(new Request("https://w/admin/sns/1.png?exp=1&sig=x"), env)).status, 404);
});

test("週は月曜始まり（JST）", () => {
  assert.equal(weekKey(new Date("2026-12-13T14:59:00Z")), "2026-12-07");   // 日曜 23:59 JST
  assert.equal(weekKey(new Date("2026-12-13T15:00:00Z")), "2026-12-14");   // 月曜 0:00 JST
});

test("トップページの件数：受付中の見舞金・補償の件数と日付だけ（金額は出さない）", async () => {
  const { env } = setup();
  await add(env, "o1", "あり", "2099-01-31");
  await add(env, "o2", "あり", null);
  await add(env, "x", "あり", "2020-01-01");
  const res = await route(new Request("https://w/open-count.json"), env);
  const c = await res.json();
  assert.equal(c.open, 2);
  assert.match(c.as_of, /^\d{4}-\d{2}-\d{2}$/);
  assert.deepEqual(Object.keys(c).sort(), ["as_of", "open"]);
});
