// 無料版とみまもりプランの違い（config/plans.json の1か所）：/plans.json・LINE の「プラン」の Flex・有料の案内
import test from "node:test";
import assert from "node:assert/strict";
import { setup } from "./helpers.mjs";
import { route } from "../src/index.js";
import { compareLines, planFlex, plans } from "../src/plans.js";
import { upsellText } from "../src/upsell.js";

test("/plans.json：表の中身をそのまま返す（運営向けの note は出さない）", async () => {
  const { env } = setup();
  const r = await route(new Request("https://w.example/plans.json"), env);
  assert.equal(r.status, 200);
  const d = await r.json();
  assert.equal(d.note, undefined);
  assert.deepEqual(d.rows, plans.rows);
  assert.equal(d.rows.find((x) => x.key === "services").free, "5件まで");
});

test("「プラン」の Flex：全部の行が、無料とみまもりプランの2列で入る。申し込みのボタンは渡したときだけ", () => {
  const f = planFlex({ applyUrl: "https://liff.line.me/x/plan.html", note: "18歳以上の方が対象です。" });
  const s = JSON.stringify(f);
  for (const r of plans.rows) for (const v of [r.label, r.free, r.paid]) assert.ok(s.includes(JSON.stringify(v)), v);
  assert.equal(f.contents.footer.contents[0].action.uri, "https://liff.line.me/x/plan.html");
  assert.ok(f.altText.length <= 400);
  assert.ok(f.altText.includes("料金：無料 0円／みまもりプラン 月300円 または 年3,000円（税込）"));
  assert.ok(f.altText.endsWith("内容を確認して申し込む：https://liff.line.me/x/plan.html"));
  assert.equal(planFlex().contents.footer, undefined);
});

test("有料の案内は、表の行をそのまま使う（言い切りの言葉は使わない）", () => {
  for (const type of Object.keys(plans.upsell)) {
    const t = upsellText(type, { count: 1, label: "見本", others: 1 });
    for (const line of compareLines(plans.upsell[type])) assert.ok(t.includes(line), `${type}: ${line}`);
    assert.doesNotMatch(t, /もらえ|稼げ|必ず|誰でも/);
  }
  assert.equal(upsellText("unknown"), null);
});
