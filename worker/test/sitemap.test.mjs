import test from "node:test";
import assert from "node:assert/strict";
import { setup } from "./helpers.mjs";
import { route } from "../src/index.js";

test("sitemap.xml：固定のページと事案のページ（一覧のページは固定の側に入る）", async () => {
  const { env } = setup();
  await env.DB.prepare("INSERT INTO archive_pages (path, html, updated_at) VALUES ('sompo-1.html', '<p>x</p>', '2026-12-22T01:00:00Z'), ('index.html', 'i', '2026-12-22T01:00:00Z')").run();
  const r = await route(new Request("https://w.example/sitemap.xml"), env);
  assert.equal(r.status, 200);
  const x = await r.text();
  assert.match(x, /<loc>https:\/\/[^<]+\/incidents\/sompo-1\.html<\/loc><lastmod>2026-12-22<\/lastmod>/);
  assert.equal((x.match(/incidents\/index\.html/g) || []).length, 0);
  assert.match(x, /<loc>https:\/\/[^<]+\/<\/loc>/);
});
