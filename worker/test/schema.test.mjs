import test from "node:test";
import assert from "node:assert/strict";
import { makeDB } from "./d1.mjs";

test("schema.sql が読み込める", async () => {
  const db = makeDB();
  const t = await db.prepare("SELECT COUNT(*) n FROM sqlite_master WHERE type = 'table'").first("n");
  assert.ok(t >= 5);
});
