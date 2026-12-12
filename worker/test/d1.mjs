// テスト用：Cloudflare D1 と同じ呼び方ができる、メモリ上の SQLite（Node 24 の node:sqlite）
import { DatabaseSync } from "node:sqlite";
import { readFileSync } from "node:fs";

export function makeDB() {
  const db = new DatabaseSync(":memory:");
  db.exec(readFileSync(new URL("../schema.sql", import.meta.url), "utf8"));
  const norm = (a) => a.map((v) => (v === undefined ? null : typeof v === "boolean" ? (v ? 1 : 0) : v));
  const plain = (r) => (r ? { ...r } : null);
  const stmt = (sql, args = []) => ({
    bind: (...a) => stmt(sql, a),
    async first(col) {
      const r = plain(db.prepare(sql).get(...norm(args)));
      return r && col ? r[col] : r;
    },
    async all() {
      return { results: db.prepare(sql).all(...norm(args)).map(plain), meta: { rows_read: 0, rows_written: 0 } };
    },
    async run() {
      const r = db.prepare(sql).run(...norm(args));
      return { meta: { changes: Number(r.changes), last_row_id: Number(r.lastInsertRowid), rows_read: 0, rows_written: Number(r.changes) } };
    },
  });
  return {
    prepare: (sql) => stmt(sql),
    async batch(list) {
      db.exec("BEGIN");
      try {
        const out = [];
        for (const s of list) out.push(await s.run());
        db.exec("COMMIT");
        return out;
      } catch (e) {
        db.exec("ROLLBACK");
        throw e;
      }
    },
    raw: db,
  };
}
