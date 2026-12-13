// 無料版とみまもりプランの違い（元は config/plans.json の1か所）。
// トップページ・plan.html・LIFF は /plans.json を読み、LINE の「プラン」への返信（Flex）と有料の案内はここから作る
import plans from "../../config/plans.json" with { type: "json" };
import { config } from "./config.js";
import { json } from "./util.js";

export { plans };
export const planPageUrl = () => `https://liff.line.me/${config.liff_id}/plan.html`;
// 本番の申し込みを受け付ける前（Stripe の本番審査待ち）に、申し込みのボタンの代わりに出す（waitlist.js）
export const WAIT_LABEL = "開始したら知らせてもらう";
const row = (key) => plans.rows.find((r) => r.key === key);

// 公開してよい JSON（note は出さない）
export const plansJson = () => {
  const { note, ...pub } = plans;
  return json(pub, 200, { "cache-control": "max-age=300" });
};

// 文字だけの比較（Flex の代わりの文・有料の案内）。keys を渡すとその行だけ
export function compareLines(keys = null) {
  const rows = keys ? keys.map(row).filter(Boolean) : plans.rows;
  return rows.map((r) => `・${r.label}：${plans.names.free} ${r.free}／${plans.names.paid} ${r.paid}`);
}

// LINE の「プラン」への返信（Flex のカード）。applyUrl を渡すと申し込みのボタンを付ける
// wait=true（本番の受付の前）なら、申し込みのボタンの代わりに「開始したら知らせてもらう」（postback）を付ける
export function planFlex({ applyUrl = null, note = "", wait = false } = {}) {
  const t = (text, o = {}) => ({ type: "text", text, wrap: true, size: "sm", color: "#1f2a2c", ...o });
  const cell = (name, value, paid) => ({
    type: "box", layout: "vertical", flex: 1, spacing: "xs",
    contents: [t(name, { size: "xxs", color: "#5b6b6e" }), t(value, paid ? { weight: "bold", color: "#0f6b6f" } : {})],
  });
  const pd = plans.price_display || {};
  const body = [
    { type: "box", layout: "horizontal", contents: [
      t(plans.names.paid, { size: "lg", weight: "bold", color: "#0a5357", flex: 1 }),
      ...(plans.badge ? [t(plans.badge, { size: "xs", weight: "bold", color: "#3a2a00", align: "end", gravity: "center", flex: 0 })] : [])] },
    { type: "box", layout: "baseline", spacing: "sm", margin: "sm", contents: [
      t(pd.paid || "", { size: "xxl", weight: "bold", flex: 0 }), t(pd.paid_sub || "", { size: "xs", color: "#5b6b6e" })] },
  ];
  if (pd.trial) body.push(t(pd.trial, { size: "sm", weight: "bold", color: "#0f6b6f", margin: "sm" }));
  for (const p of plans.points || []) {
    const r = row(p.key);
    body.push({ type: "box", layout: "horizontal", spacing: "sm", margin: "md", contents: [
      t("✓", { weight: "bold", color: "#0f6b6f", flex: 0 }),
      { type: "box", layout: "vertical", flex: 1, contents: [
        t(p.text, { weight: "bold" }), ...(r ? [t(`${plans.names.free}版：${r.free}`, { size: "xs", color: "#5b6b6e" })] : [])] }] });
  }
  body.push({ type: "separator", margin: "lg" });
  body.push(t("くわしい違い", { size: "sm", weight: "bold", margin: "lg" }));
  const order = [...(plans.display_order || []), ...plans.rows.map((r) => r.key).filter((k) => !(plans.display_order || []).includes(k))];
  for (const r of order.map(row).filter(Boolean)) {
    body.push({ type: "separator", margin: "md" });
    body.push(t(r.label, { size: "xs", weight: "bold", color: "#5b6b6e", margin: "md" }));
    body.push({ type: "box", layout: "horizontal", spacing: "md", margin: "xs",
      contents: [cell(plans.names.free, r.free, false), cell(plans.names.paid, r.paid, true)] });
  }
  if (note) body.push(t(note, { size: "xs", color: "#5b6b6e", margin: "lg" }));
  const bubble = { type: "bubble", size: "mega", body: { type: "box", layout: "vertical", contents: body } };
  if (applyUrl) {
    const action = wait
      ? { type: "postback", label: WAIT_LABEL, data: "waitlist=1", displayText: WAIT_LABEL }
      : { type: "uri", label: "内容を確認して申し込む", uri: applyUrl };
    bubble.footer = { type: "box", layout: "vertical", contents: [
      { type: "button", style: "primary", color: "#0f6b6f", height: "sm", action }] };
  }
  // 代わりの文（通知や一覧に出る）は短く：料金の行・添え書き・申し込みのリンク
  const link = applyUrl ? (wait ? `みまもりプランは準備中です。${WAIT_LABEL}：${applyUrl}` : `内容を確認して申し込む：${applyUrl}`) : "";
  const alt = ["無料版とみまもりプランの違い", ...compareLines(["price"]), note, link].filter(Boolean).join("\n");
  return { type: "flex", altText: alt.slice(0, 380), contents: bubble };
}

// 無料版の登録の上限に当たったときの一文（withPaid：みまもりプランの欄も添える）
export const limitText = (withPaid) => {
  const r = row("services");
  return withPaid ? `登録できるサービスは、${plans.names.free}版は${r.free}、${plans.names.paid}は${r.paid}です。` : `${plans.names.free}版で登録できるサービスは${r.free}です。`;
};
