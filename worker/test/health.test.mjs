import test from "node:test";
import assert from "node:assert/strict";
import { setup } from "./helpers.mjs";
import { route } from "../src/index.js";

test("/health は DB と必須の設定があるかだけを返し、値は返さない", async () => {
  const { env } = setup();
  const r = await route(new Request("https://w.example/health"), env);
  assert.equal(r.status, 200);
  const text = await r.text();
  const b = JSON.parse(text);
  assert.equal(b.ok, true);
  assert.equal(b.db, true);
  assert.deepEqual(b.missing, []);
  for (const v of ["line-secret", "line-token", "deliver-token", "Uoperator"]) assert.ok(!text.includes(v));
});

test("/health：必須の鍵が無いと 503 と名前だけ", async () => {
  const { env } = setup({ env: { LINE_CHANNEL_TOKEN: "" } });
  const r = await route(new Request("https://w.example/health"), env);
  assert.equal(r.status, 503);
  assert.deepEqual((await r.json()).missing, ["LINE_CHANNEL_TOKEN"]);
});
