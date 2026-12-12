// アンケート（A1・A2）。質問の中身は config/survey.json。版番号と回答日時を必ず一緒に保存する
import survey from "../../config/survey.json" with { type: "json" };
import { jstDate, logEvent, nowIso } from "./util.js";

export { survey };
const ALL = [...survey.stage1, ...survey.stage2, ...survey.stage3];
const STAGE = Object.fromEntries([[1, survey.stage1], [2, survey.stage2], [3, survey.stage3]].flatMap(([s, qs]) => qs.map((q) => [q.key, s])));
export const question = (key) => ALL.find((q) => q.key === key);

// 段階1（登録時・必須）の回答を確かめる。正しければ { age_band, gender, source } を返す
export function validStage1(answers = {}) {
  const out = {};
  for (const q of survey.stage1) {
    const v = answers[q.key];
    if (!q.options.includes(v)) return null;
    out[q.key] = v;
  }
  return out;
}

// 段階1の回答を保存する文（登録と同じ batch で実行する）
export function stage1Statements(env, uid, values) {
  const at = nowIso();
  return [
    env.DB.prepare("UPDATE users SET age_band = ?, gender = ?, source = ?, survey_version = ?, registered_at = COALESCE(registered_at, ?) WHERE user_id = ?")
      .bind(values.age_band, values.gender, values.source, survey.version, at, uid),
    ...survey.stage1.map((q) => upsert(env, uid, q.key, 1, "answered", values[q.key], at)),
  ];
}

function upsert(env, uid, key, stage, status, answer, at) {
  return env.DB.prepare(
    "INSERT INTO survey_answers (user_id, survey_version, question, stage, status, answer, asks, asked_at, answered_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?) " +
    "ON CONFLICT(user_id, survey_version, question) DO UPDATE SET stage = excluded.stage, status = excluded.status, answer = excluded.answer, " +
    "asks = survey_answers.asks + 1, asked_at = excluded.asked_at, answered_at = excluded.answered_at"
  ).bind(uid, survey.version, key, stage, status, answer === undefined ? null : answer, at, status === "answered" ? at : null);
}

// 段階2（登録完了画面・任意）。skip=true、または答えなかった問いは skipped として残す
export async function saveStage2(env, uid, answers = {}, skip = false) {
  const at = nowIso();
  const stmts = [];
  for (const q of survey.stage2) {
    let v = skip ? undefined : answers[q.key];
    if (q.multi) {
      v = Array.isArray(v) ? [...new Set(v.filter((x) => q.options.includes(x)))] : [];
      v = v.length ? JSON.stringify(v) : undefined;
    } else if (!q.options.includes(v)) v = undefined;
    stmts.push(upsert(env, uid, q.key, 2, v === undefined ? "skipped" : "answered", v, at));
    await logEvent(env, uid, v === undefined ? "survey_skip" : "survey_answer", { q: q.key, stage: 2 });
  }
  await env.DB.batch(stmts);
}

async function rowsFor(env, uid) {
  const r = await env.DB.prepare("SELECT question, stage, status, asks FROM survey_answers WHERE user_id = ? AND survey_version = ?")
    .bind(uid, survey.version).all();
  return Object.fromEntries(r.results.map((x) => [x.question, x]));
}

// 段階3で次に聞く質問（なければ null）。
// 順番：段階2をスキップした人への再質問（1回だけ）→ interest → wtp → family → job。
// 一度聞いた質問（答えた・スキップ・無回答）は二度と聞かない。1日1問まで
export function nextQuestion(user, rows, today) {
  if (!user || !user.registered_at || user.blocked) return null;
  if (user.last_survey_ask === today) return null;
  for (const q of survey.stage2) {
    const r = rows[q.key];
    if (!r || (r.status === "skipped" && r.stage === 2)) return q;
  }
  for (const q of survey.stage3) {
    if (q.only === "adult_free" && (user.plan === "paid" || [survey.underage, survey.minor, null, undefined].includes(user.age_band))) continue;
    if (!rows[q.key]) return q;
  }
  return null;
}

export function quickReplyFor(q) {
  const items = q.options.map((o, i) => ({
    type: "action",
    action: { type: "postback", label: o.slice(0, 20), data: `sv=${survey.version}&q=${q.key}&a=${i}`, displayText: o },
  }));
  items.push({ type: "action", action: { type: "postback", label: "スキップ", data: `sv=${survey.version}&q=${q.key}&a=skip`, displayText: "スキップ" } });
  return { items: items.slice(0, 13) };
}

// 返信に1問だけ添える。添えたら「聞いた」と記録する（答えなければ二度と聞かない）
export async function maybeAsk(env, uid, messages) {
  if (messages.length >= 5) return messages;
  const user = await env.DB.prepare("SELECT * FROM users WHERE user_id = ?").bind(uid).first();
  const today = jstDate();
  const q = nextQuestion(user, await rowsFor(env, uid), today);
  if (!q) return messages;
  const prompt = `（任意のアンケート・1問だけ）${q.label.replace("（複数選択可）", "")}を教えてください。${q.multi ? "いちばん近いものを1つ選んでください。" : ""}答えたくない場合は「スキップ」を押してください。`;
  await env.DB.batch([
    upsert(env, uid, q.key, 3, "asked", null, nowIso()),
    env.DB.prepare("UPDATE users SET last_survey_ask = ? WHERE user_id = ?").bind(today, uid),
  ]);
  return [...messages, { type: "text", text: prompt, quickReply: quickReplyFor(q) }];
}

// 「設定」：回答を変える質問を選ぶボタン（プライバシーポリシー 7.「LINE で『設定』と送ると、いつでも変更できます」）
const shortLabel = (q) => q.label.replace("（複数選択可）", "").slice(0, 20);
export function settingsMenu() {
  return {
    type: "text",
    text: "変えたい回答を選んでください。登録したサービスの変更は、メニューの「サービス」からできます。",
    quickReply: { items: ALL.slice(0, 13).map((q) => ({ type: "action", action: { type: "postback", label: shortLabel(q), data: `sv=${survey.version}&edit=${q.key}`, displayText: `${shortLabel(q)}を変える` } })) },
  };
}

// 選んだ質問の選択肢。登録時の3問（必須）は「スキップ」を出さず、15歳以下も出さない
export function editQuestion(params) {
  if (params.get("sv") !== survey.version || !params.has("edit")) return null;
  const q = question(params.get("edit"));
  if (!q) return null;
  const required = STAGE[q.key] === 1;
  const items = q.options
    .map((o, i) => ({ o, i }))
    .filter(({ o }) => !(q.key === "age_band" && o === survey.underage))
    .map(({ o, i }) => ({ type: "action", action: { type: "postback", label: o.slice(0, 20), data: `sv=${survey.version}&q=${q.key}&a=${i}&e=1`, displayText: o } }));
  if (!required) items.push({ type: "action", action: { type: "postback", label: "スキップ", data: `sv=${survey.version}&q=${q.key}&a=skip&e=1`, displayText: "スキップ" } });
  return { type: "text", text: `${shortLabel(q)}を選び直してください。${q.multi ? "いちばん近いものを1つ選んでください。" : ""}`, quickReply: { items: items.slice(0, 13) } };
}

// クイックリプライの回答を保存する。返事の文を返す（関係ない postback なら null）
export async function answerPostback(env, uid, params) {
  if (params.get("sv") !== survey.version) return params.has("sv") ? "このアンケートは終了しました。ありがとうございました。" : null;
  const q = question(params.get("q"));
  if (!q) return null;
  const a = params.get("a");
  const at = nowIso();
  const stage = STAGE[q.key];
  const edit = params.get("e") === "1";
  if (stage === 1) {
    // 登録時の必須の3問は「設定」からだけ変えられる。users の列もそろえる
    const opt = q.options[Number(a)];
    if (a === "skip" || opt === undefined) return "この質問は「答えない」を選べます（年代を除く）。";
    if (q.key === "age_band" && opt === survey.underage) return "みまチェは16歳以上の方がご利用いただけます。";
    const col = { age_band: "age_band", gender: "gender", source: "source" }[q.key];
    await env.DB.batch([
      env.DB.prepare(`UPDATE users SET ${col} = ? WHERE user_id = ?`).bind(opt, uid),
      upsert(env, uid, q.key, 1, "answered", opt, at),
    ]);
    await logEvent(env, uid, "survey_edit", { q: q.key, stage });
    return "変更しました。";
  }
  if (a === "skip") {
    await env.DB.prepare("UPDATE survey_answers SET status = 'skipped', stage = 3 WHERE user_id = ? AND survey_version = ? AND question = ?")
      .bind(uid, survey.version, q.key).run();
    await logEvent(env, uid, "survey_skip", { q: q.key, stage });
    return "スキップしました。この質問はもうお聞きしません。";
  }
  const opt = q.options[Number(a)];
  if (opt === undefined) return null;
  const value = q.multi ? JSON.stringify([opt]) : opt;
  await env.DB.prepare(
    "INSERT INTO survey_answers (user_id, survey_version, question, stage, status, answer, asks, asked_at, answered_at) VALUES (?, ?, ?, 3, 'answered', ?, 1, ?, ?) " +
    "ON CONFLICT(user_id, survey_version, question) DO UPDATE SET status = 'answered', answer = excluded.answer, answered_at = excluded.answered_at"
  ).bind(uid, survey.version, q.key, value, at, at).run();
  await logEvent(env, uid, "survey_answer", { q: q.key, stage });
  return edit ? "変更しました。" : "ご回答ありがとうございます。サービスの改善に使います。";
}

// 回答率（段階ごと・質問ごと）。聞いた人のうち答えた人の割合。月報と kpi_monthly で使う
export async function responseRates(env) {
  const r = await env.DB.prepare(
    "SELECT question, stage, SUM(status = 'answered') answered, COUNT(*) asked FROM survey_answers WHERE survey_version = ? GROUP BY question, stage"
  ).bind(survey.version).all();
  const byQuestion = {}, byStage = {};
  for (const x of r.results) {
    const q = (byQuestion[x.question] ||= { answered: 0, asked: 0 });
    q.answered += x.answered; q.asked += x.asked;
    const s = (byStage[x.stage] ||= { answered: 0, asked: 0 });
    s.answered += x.answered; s.asked += x.asked;
  }
  const rate = (o) => Object.fromEntries(Object.entries(o).map(([k, v]) => [k, { ...v, rate: v.asked ? Math.round((v.answered / v.asked) * 1000) / 10 : null }]));
  return { version: survey.version, by_stage: rate(byStage), by_question: rate(byQuestion) };
}
