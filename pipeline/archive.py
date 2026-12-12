"""速報アーカイブ（docs/incidents/。Worker の静的アセットとして公開する）。

検索からの入口にする。無料版と同じ範囲（事案名・期限・公式リンク）だけを載せ、
受け取りガイドの中身は載せない。
"""
from __future__ import annotations

import html

from .common import CONFIG, DOCS

CSS = """body{font-family:system-ui,'Noto Sans JP',sans-serif;max-width:720px;margin:0 auto;padding:24px;color:#16302a;line-height:1.7}
a{color:#1f6f5c}.note{font-size:13px;color:#4d615c}.cta{display:inline-block;background:#1f6f5c;color:#fff;padding:10px 18px;border-radius:22px;text-decoration:none}
li{margin:6px 0}"""


def _page(title: str, body: str) -> str:
    return (f"<!doctype html><html lang='ja'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)}｜みまチェ</title><style>{CSS}</style></head><body>{body}"
            "<p class='note'>みまチェは公式発表を案内する情報サービスです。対象かどうかの判定や申請の代行はしません。"
            "受け取れることを保証するものではありません。</p></body></html>")


def write_incident(inc: dict, service_name: str) -> str:
    rec = inc["record"]
    title = f"{service_name}の見舞金の発表"
    deadline = html.escape(rec.get("deadline") or "公式発表をご確認ください")
    line_url = html.escape(CONFIG["line_add_url"])
    body = (f"<h1>{html.escape(title)}</h1>"
            f"<p>発表日：{html.escape(inc['published'])}<br>期限：{deadline}</p>"
            f"<p>公式発表：<a href='{html.escape(rec['official_url'])}' rel='nofollow'>{html.escape(rec['official_url'])}</a></p>"
            f"<p>登録したサービスで発表があるとLINEでお知らせします。</p><p><a class='cta' href='{line_url}'>LINEで友だち追加</a></p>"
            "<p><a href='index.html'>速報の一覧へ</a></p>")
    path = DOCS / "incidents" / f"{inc['id']}.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_page(title, body), encoding="utf-8")
    return f"incidents/{inc['id']}.html"


def write_index(incidents: dict, services: dict) -> None:
    rows = []
    for inc in sorted(incidents.values(), key=lambda i: i["published"], reverse=True):
        has_comp = (inc.get("record") or {}).get("has_compensation")
        if not (inc.get("status") in ("sent", "corrected") or (inc.get("status") == "tracking" and has_comp)):
            continue
        name = services.get(inc["service_id"], {}).get("name", inc["service_id"])
        rows.append(f"<li>{html.escape(inc['published'])} <a href='{inc['id']}.html'>{html.escape(name)}の見舞金の発表</a></li>")
    body = "<h1>見舞金・補償の発表 速報一覧</h1><ul>" + "".join(rows[:300]) + "</ul>"
    # 速報の一覧は docs/incidents/index.html（トップページ docs/index.html は上書きしない）。
    # 登録フォーム用のサービス一覧（/services.json）は Worker が data/services.json から出す
    out = DOCS / "incidents"
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.html").write_text(_page("見舞金・補償の発表 速報一覧", body), encoding="utf-8")
