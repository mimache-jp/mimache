// 登録したサービスの「進行中の事案」（next-batch.md 追加 A の3）と「あなたの状況」（追加 B の1）
import { jstDate } from "./util.js";

// 進行中：見舞金・補償が受付中か検討中で期限前、または公式発表から90日以内
export const ONGOING_DAYS = 90;

const inList = (ids) => `(${ids.map(() => "?").join(",")})`;

// 事案と、関係するサービス（incident_services。古い事案は incidents.service_id だけ）
const linked = (ids) =>
  `(i.service_id IN ${inList(ids)} OR EXISTS (SELECT 1 FROM incident_services x WHERE x.incident_id = i.id AND x.service_id IN ${inList(ids)}))`;

export async function ongoingFor(env, serviceIds, { exclude = null, limit = 3, now = new Date() } = {}) {
  const ids = [...new Set(serviceIds)].filter(Boolean).slice(0, 60);
  if (!ids.length) return [];
  const today = jstDate(now);
  const since = jstDate(new Date(now.getTime() - ONGOING_DAYS * 864e5));
  return (await env.DB.prepare(
    `SELECT i.* FROM incidents i WHERE ${linked(ids)} AND i.ended = 0 AND i.kind != 'followup_lawsuit' AND i.id != ? AND (` +
    "(i.comp_status IN ('あり','検討中') AND (i.deadline IS NULL OR i.deadline >= ?)) OR COALESCE(i.published, substr(i.updated_at, 1, 10)) >= ?) " +
    "ORDER BY i.updated_at DESC LIMIT ?"
  ).bind(...ids, ...ids, exclude || "", today, since, limit).all()).results;
}
