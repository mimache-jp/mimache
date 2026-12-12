"""SNS 投稿の素材を作る（自動では投稿しない）。

- 週1回（月曜の朝）：いま受付中と公表されている見舞金・補償の一覧
- 見舞金・補償の新しい公式発表があったとき：その1件
Instagram・Threads・X・TikTok 向けの投稿文の案（決まったひな形だけ。AI は使わない）と、Instagram 用の画像
（1080×1350、画面と同じデザイン）を作り、Worker の /api/sns に預ける。運営者の LINE に「投稿の素材ができました」が届く。

守ること：公式発表の事実と出典だけ。金額は「各社が公表している額」と書き、対象かどうかは各社の案内で確認できることを添える。
禁止語（templates.lint）が1つでもあれば預けない。
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import sys
import urllib.parse
from datetime import date, datetime, timezone, timedelta

from . import templates
from .common import CONFIG, UA, http_post_json
TOP = CONFIG["worker_url"] + "/"
NOTE = "金額は各社が公表している額です。対象かどうかや手続きは、各社の公式の案内で確認できます。"
ABOUT = "みまチェは、登録したサービスの漏えい・見舞金・補償の公式発表を LINE でお知らせする個人運営のサービスです。"
TAGS = "#個人情報漏えい #見舞金 #情報セキュリティ"
JST = timezone(timedelta(hours=9))
MAX_ROWS = 5


def md(iso: str | None) -> str:
    if not iso:
        return ""
    d = date.fromisoformat(iso[:10])
    return f"{d.month}月{d.day}日"


def amount(r: dict) -> str:
    """各社が公表している1人あたりの額（確かめた一律の額だけ）。額がなければ「公式発表を確認」。"""
    if r.get("amount_yen"):
        t = r.get("amount_text") or ""
        cash = not t or any(w in t for w in ("ポイント", "クーポン", "券", "カード", "ギフト", "相当", "電子マネー", "割引"))
        return f"{int(r['amount_yen']):,}円" + ("相当" if cash else "")
    return ""


def amount_line(r: dict, sep: str = "：") -> str:
    """「各社が公表している額：500円相当」。額が公表されていない（確かめられない）ときは公式発表を見てもらう。"""
    a = amount(r)
    return f"各社が公表している額{sep}{a}" if a else "額は各社の公式発表で確認できます"


def deadline(r: dict) -> str:
    return f"期限 {md(r['deadline'])}" if r.get("deadline") else "期限の公表なし"


def domain(url: str) -> str:
    return urllib.parse.urlsplit(url).hostname or url


def x_weight(text: str) -> int:
    """X の文字数の数え方（全角は2、URL は23）。280 以下で投稿できる。"""
    n = 0
    for part in text.replace("\n", " \n ").split(" "):
        if part.startswith("https://"):
            n += 23
        else:
            n += sum(1 if ord(c) < 0x1100 else 2 for c in part)
        n += 1
    return n - 1


def weekly_texts(open_: list[dict], today: str) -> tuple[str, dict]:
    title = f"見舞金・補償の公式発表（{md(today)}時点・受付中 {len(open_)}件）"
    rows = open_[:MAX_ROWS]
    more = f"（ほか{len(open_) - len(rows)}件）" if len(open_) > len(rows) else ""
    if rows:
        items = "\n".join(f"・{r['name']}：{amount_line(r, ' ')}・{deadline(r)}\n  出典：{r['official_url']}" for r in rows)
    else:
        items = "いま受付中と公表されている見舞金・補償はありません。"
    ig = (f"【今週の見舞金・補償の公式発表】{md(today)}時点\n受付中と公表されているもの：{len(open_)}件\n\n{items}{more}\n\n"
          f"{NOTE}\n{ABOUT}\n{TOP}\n\n{TAGS}")
    th_items = "\n".join(f"・{r['name']}：{amount_line(r, ' ')}・{deadline(r)}\n{r['official_url']}" for r in rows[:3])
    th = (f"{md(today)}時点で受付中と公表されている見舞金・補償は{len(open_)}件です。\n\n{th_items or items}\n\n{NOTE}\n{TOP}")
    x = f"【見舞金・補償の公式発表】{md(today)}時点で受付中は{len(open_)}件。各社が公表している額と期限、出典の一覧です。対象かどうかは各社の案内で確認できます。{TOP}"
    tt = (f"【キャプション】\n{md(today)}時点で受付中と公表されている見舞金・補償は{len(open_)}件。出典は各社の公式発表です。"
          f"{NOTE} {TAGS}\n\n【画面に出す文字の案】\n1. 見舞金・補償の公式発表 {len(open_)}件（{md(today)}時点）\n"
          + "".join(f"{i}. {r['name']}：{amount_line(r, ' ')}\n" for i, r in enumerate(rows[:3], 2))
          + f"{min(len(rows), 3) + 2}. 対象かどうかは各社の公式の案内で確認できます")
    return title, {"instagram": ig, "threads": th, "x": x, "tiktok": tt}


def new_texts(r: dict) -> tuple[str, dict]:
    name = r["name"]
    title = f"{name}の見舞金・補償の公式発表"
    body = f"{amount_line(r)}\n{deadline(r)}\n出典：{r['official_url']}"
    check = f"金額は各社が公表している額です。対象かどうかや手続きは、{name}の公式の案内で確認できます。"
    ig = f"【公式発表】{name}が見舞金・補償について発表しました（{md(r.get('published') or r.get('announced_at'))}）\n\n{body}\n\n{check}\n{ABOUT}\n{TOP}\n\n{TAGS}"
    th = f"{name}が見舞金・補償について公式に発表しました。\n\n{body}\n\n{check}"
    x = f"【公式発表】{name}が見舞金・補償について発表。{amount_line(r)}・{deadline(r)}。金額は各社が公表している額、対象かどうかは公式の案内で確認できます。{r['official_url']}"
    tt = (f"【キャプション】\n{name}が見舞金・補償について公式に発表しました。{check} {TAGS}\n\n【画面に出す文字の案】\n"
          f"1. {name} 見舞金・補償の公式発表\n2. {amount_line(r)}\n3. {deadline(r)}\n4. 対象かどうかは公式の案内で確認できます")
    return title, {"instagram": ig, "threads": th, "x": x, "tiktok": tt}


def check_texts(texts: dict) -> list[str]:
    problems = templates.lint(*texts.values())
    if x_weight(texts["x"]) > 280:
        problems.append("X の文字数")
    for k, t in texts.items():
        if "各社が公表している額" not in t and "公表している額" not in t:
            problems.append(f"{k}：「各社が公表している額」がない")
        if "確認できます" not in t:
            problems.append(f"{k}：各社の案内で確認できることがない")
    return problems


# ---- 画像（1080×1350）。画面と同じ配色：背景 #edf4f8・白いカード・主色 #0e6a6f・期限の札 #f3c14b ----
BG, CARD, INK, SUB, TEAL, LINE, SUN, SUN_INK = "#edf4f8", "#ffffff", "#12343b", "#4a6268", "#0e6a6f", "#c7d8de", "#f3c14b", "#3a2a00"
FONTS = ["/usr/share/fonts/opentype/noto/NotoSansCJK-{w}.ttc", "/usr/share/fonts/noto-cjk/NotoSansCJK-{w}.ttc"]


def _font(size: int, bold: bool = False):
    from PIL import ImageFont
    for f in FONTS:
        try:
            return ImageFont.truetype(f.format(w="Bold" if bold else "Regular"), size)
        except OSError:
            continue
    raise RuntimeError("日本語のフォント（fonts-noto-cjk）がありません")


def _fit(draw, text: str, font, width: int) -> str:
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text + "…"


def _wrap(draw, text: str, font, width: int) -> list[str]:
    lines, cur = [], ""
    for c in text:
        if draw.textlength(cur + c, font=font) > width:
            lines.append(cur)
            cur = c
        else:
            cur += c
    return lines + ([cur] if cur else [])


def _pill(draw, x_right: int, y: int, r: dict) -> None:
    """状態の札：色＋記号＋文字（期限の札は時計の記号、それ以外は●）。"""
    f = _font(30, True)
    label = f"期限 {md(r['deadline'])}" if r.get("deadline") else "公表あり"
    w = int(draw.textlength(label, font=f)) + 74
    x0 = x_right - w
    fill, ink = (SUN, SUN_INK) if r.get("deadline") else (TEAL, "#ffffff")
    draw.rounded_rectangle([x0, y, x_right, y + 50], radius=12, fill=fill)
    cx, cy = x0 + 28, y + 25
    if r.get("deadline"):
        draw.ellipse([cx - 12, cy - 12, cx + 12, cy + 12], outline=ink, width=3)
        draw.line([cx, cy, cx, cy - 8], fill=ink, width=3)
        draw.line([cx, cy, cx + 7, cy], fill=ink, width=3)
    else:
        draw.ellipse([cx - 10, cy - 10, cx + 10, cy + 10], fill=ink)
    draw.text((x0 + 50, y + 6), label, font=f, fill=ink)


def render_image(title: str, heading: str, rows: list[dict], today: str) -> bytes:
    from PIL import Image, ImageDraw
    W, H, M = 1080, 1350, 64
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.text((M, 60), "みまチェ｜見舞金チェッカー", font=_font(34, True), fill=TEAL)
    y = 120
    for line in _wrap(d, heading, _font(62, True), W - 2 * M)[:2]:
        d.text((M, y), line, font=_font(62, True), fill=INK)
        y += 84
    d.text((M, y + 4), f"{md(today)}時点・受付中と公表されているもの {len(rows)}件" if len(rows) != 1 else f"{md(today)}時点", font=_font(32), fill=SUB)
    y += 70
    card_top, card_bottom = y, H - 236
    d.rounded_rectangle([M - 16, card_top, W - M + 16, card_bottom], radius=36, fill=CARD)
    d.rectangle([M + 20, card_top + 30, W - M - 20, card_top + 36], fill=TEAL)
    y = card_top + 56
    inner_l, inner_r = M + 20, W - M - 20
    if not rows:
        for line in _wrap(d, "いま受付中と公表されている見舞金・補償はありません。", _font(36), inner_r - inner_l):
            d.text((inner_l, y), line, font=_font(36), fill=INK)
            y += 54
    ROW = 128
    cap = max(1, (card_bottom - y - 10) // ROW)
    shown = rows if len(rows) <= cap else rows[:cap - 1]
    for r in shown:
        _pill(d, inner_r, y + 4, r)
        name_w = inner_r - inner_l - 280
        d.text((inner_l, y - 2), _fit(d, r["name"], _font(38, True), name_w), font=_font(38, True), fill=INK)
        d.text((inner_l, y + 50), _fit(d, amount_line(r), _font(30), inner_r - inner_l), font=_font(30), fill=INK)
        d.text((inner_l, y + 90), _fit(d, f"出典：{domain(r['official_url'])}", _font(25), inner_r - inner_l), font=_font(25), fill=TEAL)
        y += ROW
        d.line([inner_l, y - 10, inner_r, y - 10], fill=LINE, width=2)
    if len(shown) < len(rows):
        d.text((inner_l, y + 4), f"ほか{len(rows) - len(shown)}件（出典の一覧は投稿文に載せています）", font=_font(30, True), fill=SUB)
    fy = H - 206
    for line in _wrap(d, NOTE, _font(30), W - 2 * M):
        d.text((M, fy), line, font=_font(30), fill=INK)
        fy += 46
    d.text((M, H - 104), f"出典は各社の公式発表です（{md(today)}時点）", font=_font(26), fill=SUB)
    d.text((M, H - 66), _fit(d, TOP, _font(26), W - 2 * M), font=_font(26), fill=SUB)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


# ---- 実行 ----
def _worker(path: str, body: dict | None = None):
    import os
    headers = {"authorization": f"Bearer {os.environ['DELIVER_TOKEN']}"}
    url = CONFIG["worker_url"] + path
    if body is not None:
        return http_post_json(url, body, headers=headers)
    import urllib.request
    req = urllib.request.Request(url, headers={**headers, "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def build(src: dict, mode: str) -> list[dict]:
    """預ける素材の一覧（mode：auto・weekly・new）。"""
    out = []
    now = datetime.now(JST)
    weekly_due = mode == "weekly" or (mode == "auto" and not src["week_done"] and now.weekday() == 0 and now.hour >= 7)
    open_ = src["open"]
    if weekly_due:
        title, texts = weekly_texts(open_, src["today"])
        out.append({"kind": "weekly", "title": title, "texts": texts, "rows": open_, "heading": "今週の見舞金・補償の公式発表",
                    "ids": [r["id"] for r in open_]})
    if src.get("first_run") and mode == "auto":
        out.append({"kind": "seen", "ids": [r["id"] for r in open_]})      # はじめは、いまある発表を「新しい」としない
        return out
    if mode in ("auto", "new"):
        for r in [x for x in open_ if x["id"] in set(src["new_ids"])][:3]:
            title, texts = new_texts(r)
            out.append({"kind": "new", "title": title, "texts": texts, "rows": [r], "heading": "見舞金・補償の新しい公式発表", "ids": [r["id"]]})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["auto", "weekly", "new"], default="auto")
    ap.add_argument("--dry", action="store_true", help="預けずに文面を表示する")
    ap.add_argument("--check", action="store_true", help="作る素材があるかだけを調べる（GITHUB_OUTPUT に need=1/0）")
    a = ap.parse_args()
    src = _worker("/api/sns/source")
    items = build(src, a.mode)
    if a.check:
        import os
        need = "1" if items else "0"
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
                f.write(f"need={need}\n")
        print("作る素材：" + ("あり" if items else "なし"))
        return 0
    if not items:
        print("作る素材はありません（週1回の分は作成済み・新しい見舞金・補償の発表なし）")
        return 0
    failed = 0
    for it in items:
        if it["kind"] == "seen":
            if not a.dry:
                _worker("/api/sns", {"kind": "seen", "ids": it["ids"]})
            print(f"はじめての実行：いまある発表 {len(it['ids'])}件を記録しました（素材は作りません）")
            continue
        problems = check_texts(it["texts"])
        if problems:
            failed += 1
            print(f"預けない：{it['title']}：" + "・".join(problems))
            continue
        png = render_image(it["title"], it["heading"], it["rows"], src["today"])
        import os, pathlib
        out = pathlib.Path("sns-out")
        out.mkdir(exist_ok=True)
        (out / f"{it['kind']}-{len(list(out.iterdir())) + 1}.png").write_bytes(png)   # 確認用（Actions の成果物に3日だけ残す）
        print(f"素材：{it['title']}（画像 {len(png) // 1024}KB）")
        if a.dry:
            print(json.dumps(it["texts"], ensure_ascii=False, indent=1))
            continue
        _worker("/api/sns", {"kind": it["kind"], "title": it["title"], "texts": it["texts"], "ids": it["ids"],
                             "image_b64": base64.b64encode(png).decode("ascii")})
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
