// D1 の読み取り・書き込み行数と容量を数える（無料枠の見張り）
import { jstDate } from "./util.js";

export function countingDB(db, counter) {
  const add = (meta) => {
    if (!meta) return;
    counter.read += meta.rows_read || 0;
    counter.written += meta.rows_written || 0;
    if (meta.size_after) counter.size = Math.max(counter.size || 0, meta.size_after);
  };
  const wrap = (stmt) => ({
    _inner: stmt,
    bind: (...a) => wrap(stmt.bind(...a)),
    async first(col) {
      const r = await stmt.all();
      add(r.meta);
      const row = r.results[0] || null;
      return row && col ? row[col] : row;
    },
    async all() { const r = await stmt.all(); add(r.meta); return r; },
    async run() { const r = await stmt.run(); add(r.meta); return r; },
  });
  return {
    prepare: (sql) => wrap(db.prepare(sql)),
    async batch(list) {
      const out = await db.batch(list.map((s) => s._inner || s));
      out.forEach((r) => add(r && r.meta));
      return out;
    },
  };
}

export async function flushUsage(rawDB, counter) {
  if (!counter.read && !counter.written) return;
  await rawDB.prepare(
    "INSERT INTO usage_daily (day, rows_read, rows_written, size_bytes) VALUES (?, ?, ?, ?) " +
    "ON CONFLICT(day) DO UPDATE SET rows_read = rows_read + excluded.rows_read, rows_written = rows_written + excluded.rows_written, " +
    "size_bytes = COALESCE(excluded.size_bytes, size_bytes)"
  ).bind(jstDate(), counter.read, counter.written + 1, counter.size || null).run();
}

// 無料枠の上限（2026年12月時点）。8割で運営者に知らせる
export const D1_LIMITS = { rows_read: 5_000_000, rows_written: 100_000, size_bytes: 5 * 1024 ** 3 };
export function overLimit(row) {
  if (!row) return [];
  return Object.entries(D1_LIMITS).filter(([k, max]) => (row[k] || 0) >= max * 0.8).map(([k]) => k);
}
