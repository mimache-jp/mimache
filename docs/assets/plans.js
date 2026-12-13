// 無料版とみまもりプランの違い。/plans.json（元は config/plans.json）を読み、[data-plans] の場所に表を出す。
// スマホで横にスクロールしないよう、項目名の行と「無料｜みまもりプラン」の2列の行を交互に並べる。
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
  const el = (tag, attrs = {}, text = "") => {
    const x = document.createElement(tag);
    Object.entries(attrs).forEach(([k, v]) => x.setAttribute(k, v));
    if (text) x.textContent = text;
    return x;
  };
  for (const box of boxes) {
    const t = el("table", { class: "plans-cmp", "aria-label": `${d.names.free}版と${d.names.paid}の違い` });
    const head = el("tr");
    head.append(el("th", { scope: "col" }, d.names.free), el("th", { scope: "col", class: "paid" }, d.names.paid));
    const thead = el("thead");
    thead.append(head);
    t.append(thead);
    const body = el("tbody");
    for (const r of d.rows) {
      const lab = el("tr", { class: "lbl" });
      lab.append(el("th", { colspan: "2", scope: "colgroup" }, r.label));
      const val = el("tr", { class: r.free === r.paid ? "same" : "diff" });
      val.append(el("td", { "data-name": d.names.free }, r.free), el("td", { class: "paid", "data-name": d.names.paid }, r.paid));
      body.append(lab, val);
    }
    t.append(body);
    box.replaceChildren(t);
  }
  document.dispatchEvent(new CustomEvent("plans", { detail: d }));
})();
