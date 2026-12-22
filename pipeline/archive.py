"""速報アーカイブ（docs/incidents/。Worker の静的アセットとして公開する）。

検索からの入口にする。無料版と同じ範囲（事案名・期限・公式リンク）だけを載せ、
受け取りガイドの中身は載せない。
"""
from __future__ import annotations

import html

from .common import CONFIG, DOCS
from .templates import public_amount

# 共通のデザイン（docs/assets/ui.css と同じ色・端末の標準フォント・本文18px）。フォントは外部から読み込まない
CSS = """body{font-family:"BIZ UDPGothic","Hiragino Sans","Hiragino Kaku Gothic ProN","Yu Gothic UI","Meiryo",system-ui,sans-serif;font-size:18px;max-width:720px;margin:0 auto;padding:24px 18px 48px;color:#12343b;background:#edf4f8;line-height:1.75}
a{color:#0e6a6f}.note{font-size:15px;color:#4a6268}.cta{display:inline-block;background:#06c755;color:#fff;padding:14px 24px;min-height:48px;border-radius:24px;text-decoration:none;font-weight:700}
li{margin:10px 0}"""


def _page(title: str, body: str, description: str = "", path: str = "") -> str:
    base = CONFIG.get("worker_url", "").rstrip("/")
    meta = (f"<meta name='description' content='{html.escape(description)}'>" if description else "") + \
           (f"<link rel='canonical' href='{html.escape(base + '/' + path)}'>" if base and path else "")
    return (f"<!doctype html><html lang='ja'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)}｜みまチェ</title>{meta}<style>{CSS}</style></head><body>{body}"
            "<p class='note'>みまチェは公式発表を案内する情報サービスです。対象かどうかの判定や申請の代行はしません。"
            "受け取れることを保証するものではありません。</p></body></html>")


def comp_state(rec: dict) -> str:
    """見舞金・補償の状況（公式発表に書かれたことだけ）。"""
    if rec.get("has_compensation") and not rec.get("money_pending"):
        amt = public_amount(rec)
        return f"あり（公表額：{amt}）" if amt else "あり（内容は公式発表をご確認ください）"
    if rec.get("compensation_status") == "検討中" or rec.get("amount_state") == "未定":
        return "検討中・金額未定と発表"
    return "公式発表の時点で記載なし（発表されたらLINEでお知らせします）"


def page_title(service_name: str, inc: dict) -> str:
    """検索で探されやすい題名（「〇〇 情報漏えい 見舞金」）。言い切りはしない。"""
    return f"{service_name}の情報漏えい 見舞金・補償の公式発表（{inc.get('published', '')}）"


def write_incident(inc: dict, service_name: str) -> str:
    """事案ごとの公開ページ（漏えいの速報を送った事案すべて）。公式発表の事実と公式リンクだけを載せる。"""
    rec = inc.get("record") or {}
    title = page_title(service_name, inc)
    deadline = html.escape(rec.get("deadline") or "公式発表をご確認ください")
    line_url = html.escape(CONFIG["line_add_url"])
    official = rec.get("official_url") or inc.get("url") or ""
    state = comp_state(rec)
    body = (f"<h1>{html.escape(title)}</h1>"
            f"<p>発表日：{html.escape(inc.get('published', ''))}<br>見舞金・補償：{html.escape(state)}<br>期限：{deadline}</p>"
            f"<p>公式発表：<a href='{html.escape(official)}' rel='nofollow'>{html.escape(official)}</a></p>"
            f"<p>{html.escape(service_name)}が見舞金・補償や申請の期限を公式に発表したら、LINEでお知らせします（無料）。</p>"
            f"<p><a class='cta' href='{line_url}'>LINEで友だち追加</a></p>"
            "<p><a href='index.html'>漏えい・見舞金の公式発表の一覧へ</a></p>")
    desc = f"{service_name}の個人情報漏えいについて、見舞金・補償の状況（{state}）と公式発表のリンク。発表があればLINEでお知らせします。"
    inc["page"] = True
    path = DOCS / "incidents" / f"{inc['id']}.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_page(title, body, desc[:150], f"incidents/{inc['id']}.html"), encoding="utf-8")
    return f"incidents/{inc['id']}.html"


SHOWN = ("sent", "corrected", "tracking", "leak_sent", "no_compensation")


def write_index(incidents: dict, services: dict) -> None:
    rows = []
    for inc in sorted(incidents.values(), key=lambda i: i.get("published") or "", reverse=True):
        # ページを書いた事案（inc["page"]）。以前の版で見舞金ありの事案だけ書いていたものも含める
        if inc.get("status") not in SHOWN or not inc.get("record") or inc.get("vendor"):
            continue
        if not (inc.get("page") or inc["record"].get("has_compensation")):
            continue
        name = services.get(inc["service_id"], {}).get("name", inc["service_id"])
        rows.append(f"<li>{html.escape(inc.get('published', ''))} <a href='{inc['id']}.html'>{html.escape(name)}の情報漏えい 見舞金・補償"
                    f"（{html.escape(comp_state(inc['record']).split('（')[0])}）</a></li>")
    body = "<h1>情報漏えい・見舞金の公式発表 一覧</h1><ul>" + "".join(rows[:300]) + "</ul>"
    # 速報の一覧は docs/incidents/index.html（トップページ docs/index.html は上書きしない）。
    # 登録フォーム用のサービス一覧（/services.json）は Worker が data/services.json から出す
    out = DOCS / "incidents"
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.html").write_text(_page("情報漏えい・見舞金の公式発表 一覧", body,
                                          "公表された個人情報の漏えいと、見舞金・補償の公式発表の一覧。発表があればLINEでお知らせします。",
                                          "incidents/"), encoding="utf-8")
