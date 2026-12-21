// 無料版とみまもりプランの違い。/plans.json（元は config/plans.json）を読み、[data-plans] の場所に出す。
// 上：見出しの帯（hero）。次に、みまもりプランの主な違い（points）を、料金とあわせて大きく。下：くわしい違いの表（display_order の大事な順）。
// 表の下に小さな注意書き（foot_note）。表はスマホで横にスクロールしないよう、項目名の行と「無料｜みまもりプラン」の2列の行を交互に並べる。
// 読み込めたら document に "plans" のイベント（detail に中身）を出す（plan.html の「内容」の欄が使う）
(async () => {
  const boxes = [...document.querySelectorAll("[data-plans]")];
  let d;
  try {
    d = await (await fetch("/plans.json")).json();
  } catch (e) {
    boxes.forEach((b) => (b.textContent = "料金表を読み込めませんでした。時間をおいて開き直してください。"));
    return;
  }
  const el = (tag, attrs = {}, ...kids) => {
    const x = document.createElement(tag);
    Object.entries(attrs).forEach(([k, v]) => x.setAttribute(k, v));
    for (const k of kids) x.append(typeof k === "string" ? document.createTextNode(k) : k);
    return x;
  };
  const row = (k) => d.rows.find((r) => r.key === k);
  const pd = d.price_display || {};

  for (const box of boxes) {
    const wrap = el("div", { class: "pc" });

    // 見出しの帯（hero）：みまもりプランで変わることを、2行の大きな文字で
    if (d.hero) {
      const h = d.hero;
      wrap.append(el("section", { class: "pc-hero", "aria-label": h.kicker || d.names.paid },
        h.kicker ? el("p", { class: "pc-kicker" }, h.kicker) : "",
        el("p", { class: "pc-title" }, ...(h.lines || []).flatMap((l, i) => (i ? [el("br"), l] : [l]))),
        el("span", { class: "pc-bar", "aria-hidden": "true" }),
        h.sub ? el("p", { class: "pc-sub" }, h.sub) : ""));
    }

    // みまもりプランの主な違い（料金・無料期間と、大事な違い3〜4つ）
    const pts = el("ul", { class: "pc-points" });
    for (const p of d.points || []) {
      const r = row(p.key);
      pts.append(el("li", {}, el("span", { class: "pc-tx" }, p.text), r ? el("span", { class: "pc-vs" }, `${d.names.free}版：${r.free}`) : ""));
    }
    wrap.append(el("section", { class: "pc-paid", "aria-label": d.names.paid },
      el("p", { class: "pc-head" }, el("span", { class: "pc-name" }, d.names.paid), d.badge ? el("span", { class: "pc-badge" }, d.badge) : ""),
      el("p", { class: "pc-price" }, el("b", {}, pd.paid || ""), el("span", {}, pd.paid_sub || "")),
      pd.trial ? el("p", { class: "pc-trial" }, pd.trial) : "",
      pts));

    // くわしい違いの表（大事な順）。違いがある行は、みまもりプランの欄に ✓ を付けて強調。同じ行は「どちらも」とまとめる
    const t = el("table", { class: "plans-cmp", "aria-label": `${d.names.free}版と${d.names.paid}の違い` });
    t.append(el("caption", {}, "くわしい違い"));
    t.append(el("thead", {}, el("tr", {},
      el("th", { scope: "col" }, el("span", { class: "nm" }, d.names.free), el("span", { class: "pr" }, pd.free || "")),
      el("th", { scope: "col", class: "paid" }, el("span", { class: "nm" }, d.names.paid), el("span", { class: "pr" }, pd.paid || "")))));
    const body = el("tbody");
    const order = d.display_order || d.rows.map((r) => r.key);
    for (const k of order) {
      const r = row(k);
      if (!r) continue;
      body.append(el("tr", { class: "lbl" }, el("th", { colspan: "2", scope: "colgroup" }, r.label)));
      if (r.free === r.paid) {
        body.append(el("tr", { class: "same" }, el("td", { colspan: "2" }, `どちらも：${r.free}`)));
      } else {
        body.append(el("tr", { class: "diff" },
          el("td", { "data-name": d.names.free }, r.free),
          el("td", { class: "paid", "data-name": d.names.paid }, el("span", { class: "ck", "aria-hidden": "true" }, "✓"), r.paid,
            r.tag ? el("span", { class: "pc-tag" }, r.tag) : "")));
      }
    }
    t.append(body);
    wrap.append(t);

    // 料金のくわしい書き方と対象年齢は、表の下に小さく
    const price = row("price"), age = row("age");
    const fine = [];
    if (price) fine.push(`${price.label}：${d.names.free}版 ${price.free}／${d.names.paid} ${price.paid}`);
    if (age) fine.push(`${age.label}：${d.names.free}版 ${age.free}／${d.names.paid} ${age.paid}`);
    for (const f of fine) wrap.append(el("p", { class: "fine pc-fine" }, f));
    if (d.foot_note) wrap.append(el("p", { class: "pc-note" }, d.foot_note));

    box.replaceChildren(wrap);
  }
  document.dispatchEvent(new CustomEvent("plans", { detail: d }));
})();
