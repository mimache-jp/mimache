"""設定・状態ファイル・HTTPの共通処理（標準ライブラリだけで動く）。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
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


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")


def log_event(kind: str, **fields) -> None:
    """月報用の記録。個人情報は入れない。"""
    STATE.mkdir(exist_ok=True)
    with (STATE / "log.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": now().isoformat(), "kind": kind, **fields}, ensure_ascii=False) + "\n")


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def http_get(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(3_000_000)
        charset = r.headers.get_content_charset() or "utf-8"
    try:
        return raw.decode(charset, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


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
