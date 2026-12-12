"""設定・状態ファイル・HTTPの共通処理（標準ライブラリだけで動く）。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
import zlib
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
STATE = ROOT / "state"
DOCS = ROOT / "docs"
JST = timezone(timedelta(hours=9))
# 秘密ではない設定（LIFF ID・URL など）は config/public.json だけに置く
CONFIG = json.loads((ROOT / "config" / "public.json").read_text(encoding="utf-8"))
UA = f"mimache-bot/1.0 (+{CONFIG['worker_url']}/)"


def now() -> datetime:
    return datetime.now(JST)


def env(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(name)
    return v if v else default


def worker_url() -> str:
    """Worker の URL。環境変数 WORKER_URL があればそれ（テスト用）、なければ config/public.json。"""
    return (env("WORKER_URL") or CONFIG["worker_url"]).rstrip("/")


def load_json(path: Path, default):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def load_services() -> dict:
    """登録できるサービスの一覧：data/services.json（運営者が確かめた37社）＋自動で追加した会社（state/services_auto.json）。"""
    services = load_json(DATA / "services.json", {})
    for sid, s in load_json(STATE / "services_auto.json", {}).items():
        services.setdefault(sid, s)
    return services


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")


def bump_metric(name: str, n: float = 1, t: datetime | None = None) -> None:
    """ダッシュボード用の月ごとの数（手がかり・確認できた事案・速報など）。state/metrics.json に足していく。個人の情報は入れない。"""
    if not n:
        return
    month = (t or now()).strftime("%Y-%m")
    path = STATE / "metrics.json"
    m = load_json(path, {})
    months = m.setdefault("months", {})
    cur = months.setdefault(month, {})
    cur[name] = round(cur.get(name, 0) + n, 6)
    for k in sorted(months)[:-13]:
        del months[k]
    save_json(path, m)


def log_event(kind: str, **fields) -> None:
    """月報用の記録。個人情報は入れない。"""
    STATE.mkdir(exist_ok=True)
    with (STATE / "log.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": now().isoformat(), "kind": kind, **fields}, ensure_ascii=False) + "\n")


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# 日本の会社のサイトに多い Shift_JIS の別名を、Python の cp932 に寄せる
CHARSET_ALIASES = {"windows-31j": "cp932", "shift_jis": "cp932", "shift-jis": "cp932", "x-sjis": "cp932",
                   "sjis": "cp932", "ms932": "cp932"}
_META_CHARSET = re.compile(rb"""<meta[^>]+charset=["']?([A-Za-z0-9_-]+)""", re.I)


def decode_body(raw: bytes, charset: str | None) -> str:
    if not charset:
        m = _META_CHARSET.search(raw[:4096])
        charset = m.group(1).decode("ascii") if m else "utf-8"
    charset = CHARSET_ALIASES.get(charset.lower(), charset)
    try:
        return raw.decode(charset, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def pdf_text(raw: bytes) -> str:
    """PDF の文字（公式発表は PDF のことが多い）。pypdf が無い環境では空。"""
    try:
        import io
        from pypdf import PdfReader
    except ImportError:
        return ""
    try:
        reader = PdfReader(io.BytesIO(raw))
        return "\n".join((p.extract_text() or "") for p in reader.pages[:30])
    except Exception:
        return ""


def http_fetch(url: str, timeout: int = 20, max_bytes: int = 3_000_000,
               etag: str | None = None, last_modified: str | None = None) -> dict:
    """条件付き GET（ETag / If-Modified-Since）。変わっていなければ status 304 で中身を読まない。
    gzip で受け取り、max_bytes より先は読まない。PDF は文字を取り出す。"""
    headers = {"User-Agent": UA, "Accept-Encoding": "gzip"}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(max_bytes)
            if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                raw = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(raw, max_bytes)
            ctype = (r.headers.get("Content-Type") or "").lower()
            res = {"status": getattr(r, "status", 200), "etag": r.headers.get("ETag"),
                   "last_modified": r.headers.get("Last-Modified"), "content_type": ctype}
            charset = r.headers.get_content_charset()
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return {"status": 304, "text": "", "etag": etag, "last_modified": last_modified, "content_type": ""}
        raise
    is_pdf = "pdf" in ctype or raw[:5] == b"%PDF-"
    res["pdf"] = is_pdf
    res["text"] = pdf_text(raw) if is_pdf else decode_body(raw, charset)
    return res


def http_get(url: str, timeout: int = 20, max_bytes: int = 3_000_000) -> str:
    """GET。gzip で受け取り（相手の転送量を減らす）、max_bytes より先は読まない。"""
    return http_fetch(url, timeout=timeout, max_bytes=max_bytes)["text"]


def http_post_json(url: str, body: dict, headers: dict | None = None, timeout: int = 60) -> dict:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": UA, **(headers or {})})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                text = r.read().decode("utf-8")
                return json.loads(text) if text else {}
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 529) and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            raise
    return {}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._skip = 0
        self._href: str | None = None
        self._atext: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self._skip += 1
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._atext = []
        if tag in ("p", "br", "li", "div", "tr", "h1", "h2", "h3", "h4"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self._skip:
            self._skip -= 1
        if tag == "a" and self._href:
            self.links.append((self._href, "".join(self._atext).strip()))
            self._href = None

    def handle_data(self, data):
        if self._skip:
            return
        self.parts.append(data)
        if self._href is not None:
            self._atext.append(data)


def html_to_text(html: str) -> tuple[str, list[tuple[str, str]]]:
    p = _Text()
    p.feed(html)
    text = re.sub(r"\n\s*\n+", "\n", "".join(p.parts))
    return text.strip(), p.links
