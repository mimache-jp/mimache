import test from "node:test";
import assert from "node:assert/strict";
import { setup } from "./helpers.mjs";
import { route } from "../src/index.js";

test("/services.json は名前と分野だけを出す（巡回先やドメインは出さない）", async () => {
  const { env } = setup();
  const r = await route(new Request("https://w.example/services.json"), env);
  const list = await r.json();
  assert.ok(list.length > 10);
  assert.deepEqual(Object.keys(list[0]).sort(), ["category", "id", "name"]);
  assert.equal(r.headers.get("access-control-allow-origin"), null);
});

test("/config.json に鍵は入っていない", async () => {
  const { env } = setup();
  const text = await (await route(new Request("https://w.example/config.json"), env)).text();
  const c = JSON.parse(text);
  assert.equal(c.liff_id, "2013111353-Urd0mmKs");
  assert.doesNotMatch(text, /sk_(live|test)_|whsec_|ghp_|github_pat_/);
});
