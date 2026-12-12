"""規約類の公開ページ（docs/legal/）を作る。

文面の元は tools/legal/*.md（渡された文案をそのまま置いたもの）。ここでは見出し・段落・箇条書き・表を
HTML にするだけで、文言は変えない。【business_name】などの【】は tools/legal.json の値で置き換える。

使い方: python tools/build_legal.py [--out DIR]   （既定は docs/legal）
"""
import argparse
import html
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONF = ROOT / "tools" / "legal.json"
SRC = ROOT / "tools" / "legal"
OUT = ROOT / "docs" / "legal"
PAGES = [("terms", "利用規約"), ("privacy", "プライバシーポリシー"), ("tokushoho", "特定商取引法に基づく表記"), ("affiliate", "紹介プログラム規約")]
KEYS = ("business_name", "owner_name", "email", "service_name", "effective_date")

CSS = ("body{margin:0;font-family:'BIZ UDPGothic','Hiragino Sans','Hiragino Kaku Gothic ProN','Yu Gothic UI','Meiryo',system-ui,sans-serif;font-size:18px;background:#fff;color:#12343b;line-height:1.8}"
       "main{max-width:720px;margin:0 auto;padding:24px 18px 60px}h1{font-size:24px}h2{font-size:19px;margin-top:1.8em}"
       "ol,ul{padding-left:1.6em}table{width:100%;border-collapse:collapse;font-size:16px;margin:8px 0}"
       "th,td{border:1px solid #c7d8de;padding:8px;text-align:left;vertical-align:top}"
       "th{background:#dff0f0}tbody th{width:30%}nav{display:flex;flex-wrap:wrap;gap:0 16px}"
       "nav a{display:inline-flex;align-items:center;min-height:44px;font-size:16px;color:#0e6a6f}"
       "@media(max-width:520px){table:not(:has(th:nth-child(3))) thead{display:none}table:not(:has(th:nth-child(3))) :is(tbody th,tbody td){display:block;width:auto}table:not(:has(th:nth-child(3))) tbody th{border-bottom:0;padding-bottom:2px}table:not(:has(th:nth-child(3))) tbody td{border-top:0}}")


class LegalError(Exception):
    pass


def load_values(path: Path = CONF) -> dict:
    c = json.loads(path.read_text(encoding="utf-8"))
    missing = [k for k in KEYS if not c.get(k)]
    if missing:
        raise LegalError(f"tools/legal.json に値がありません：{', '.join(missing)}")
    return c


def fill(text: str, values: dict) -> str:
    """【key】を legal.json の値に置き換える。知らない【】が残ったら止める。"""
    out = re.sub(r"【([a-z_]+)】", lambda m: values[m.group(1)] if m.group(1) in values else m.group(0), text)
    left = re.findall(r"【[a-z_]+】", out)
    if left:
        raise LegalError(f"置き換えられない項目があります：{', '.join(sorted(set(left)))}")
    return out


def cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def to_html(md: str) -> tuple[str, str]:
    """文案の Markdown（見出し・番号つき・箇条書き・表・段落だけ）を HTML にする。(h1, 本文) を返す。"""
    e = html.escape
    lines = md.splitlines()
    title, body, i = "", [], 0
    while i < len(lines):
        s = lines[i].strip()
        if not s:
            i += 1
            continue
        m = re.fullmatch(r"\*\*(.+)\*\*", s)
        if m and not title:
            title = m.group(1)
            i += 1
            continue
        if s.startswith("### "):
            body.append(f"<h2>{e(s[4:])}</h2>")
            i += 1
            continue
        if s.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(cells(lines[i]))
                i += 1
            head, rest = rows[0], [r for r in rows[1:] if not all(re.fullmatch(r":?-+:?", c) for c in r)]
            t = "<table><thead><tr>" + "".join(f"<th>{e(c)}</th>" for c in head) + "</tr></thead><tbody>"
            t += "".join("<tr><th>" + e(r[0]) + "</th>" + "".join(f"<td>{e(c)}</td>" for c in r[1:]) + "</tr>" for r in rest)
            body.append(t + "</tbody></table>")
            continue
        for pat, tag in ((r"(\d+)\. (.+)", "ol"), (r"- (.+)", "ul")):
            if re.fullmatch(pat, s):
                items = []
                while i < len(lines) and re.fullmatch(pat, lines[i].strip()):
                    mm = re.fullmatch(pat, lines[i].strip())
                    item = e(mm.group(mm.lastindex))
                    i += 1
                    # 番号つきの項目の下に字下げした「- 」があれば、その項目の中の箇条書きにする（番号を振り直さない）
                    sub = []
                    while tag == "ol" and i < len(lines) and re.fullmatch(r"\s+- (.+)", lines[i]):
                        sub.append(re.fullmatch(r"\s+- (.+)", lines[i]).group(1))
                        i += 1
                    items.append(item + ("<ul>" + "".join(f"<li>{e(x)}</li>" for x in sub) + "</ul>" if sub else ""))
                body.append(f"<{tag}>" + "".join(f"<li>{x}</li>" for x in items) + f"</{tag}>")
                break
        else:
            body.append(f"<p>{e(s)}</p>")
            i += 1
    return title, "".join(body)


def render(name: str, short: str, values: dict) -> str:
    h1, body = to_html(fill((SRC / f"{name}.md").read_text(encoding="utf-8"), values))
    nav = "".join(f'<a href="{n}.html">{t}</a>' for n, t in PAGES) + '<a href="../">トップ</a>'
    return (f'<!doctype html><html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{html.escape(short)}｜みまチェ</title><style>{CSS}</style></head><body><main><nav>{nav}</nav>'
            f'<h1>{html.escape(h1 or short)}</h1>{body}</main></body></html>\n')


def build(out: Path = OUT, values: dict | None = None) -> list[Path]:
    values = values or load_values()
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for name, short in PAGES:
        p = out / f"{name}.html"
        p.write_text(render(name, short, values), encoding="utf-8", newline="\n")
        written.append(p)
    return written


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args(argv)
    print("wrote", [p.name for p in build(a.out)])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
