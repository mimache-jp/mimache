"""公式発表の自動確認：自動で公式確認できない事案を、人の手なしで拾う仕組み（運営者の承認は求めない）。

止まる理由ごとの直し方：
- 公式ドメインが分からない → resolve_domains：services.json の登録 → 過去に確認できた URL → 検索結果のうち会社名と一致する
  ドメイン、の順で決め、決まったものは state/official_domains.json に記録して次から使う。確信が低いものは使わない
- 403・429・タイムアウト・robots.txt・JavaScript 表示などで本文を読めない → 公式ドメインに絞った検索の結果から API が切り出した
  引用（cited_text）を根拠にする（verify.cited_official_text の確認を通ったものだけ）。相手のサイトの制限を回り込んで読みには行かない
- PDF → 公式ドメインの PDF は本文を取り出し（common.pdf_text）、ほかのページと同じ金額の確かめ（run.read_and_judge）にかける
- お知らせ一覧から個別ページが見つからない → find_notices：公式サイトのお知らせ・ニュース・IR の一覧から、ルールで探す
  （手がかりは「不正アクセス」「第◯報」「お詫び」や事案名。AI は使わない）。運営者が取り込んだ URL の形も使う（learn_url）
- 続報 → 「第◯報」の事案は同じ一覧を見張り、新しい報が出たら見張り先に足して読み直す（follow_up_lists）
- 報道だけで公式発表がまだない → state/pending_official.json に「公式発表を確認中」として持ち、決まった時刻に確かめ直す
  （1時間後・12時間後・24時間後・48時間後、14日目までは毎日、90日目までは毎週）。公式で確かめられるまでは利用者に何も送らない

検索は1事案あたり1日 SEARCHES_PER_CASE_PER_DAY 回まで、月の回数は config/costs.json の monthly_searches に数える。
"""
from __future__ import annotations

import json
import re
import unicodedata
import urllib.error
import urllib.parse
from datetime import datetime, timedelta

from . import common, verify
from .common import html_to_text, load_json, log_event, now, save_json, sha

# 止まった理由（ダッシュボード・月次レポート・診断で使う言い方）
REASONS = {
    "no_domain": "公式ドメインが分からない",
    "blocked": "403・429などで取得できない",
    "timeout": "タイムアウト・接続できない",
    "robots": "robots.txt で読めない",
    "js": "本文がJavaScriptで表示される",
    "pdf": "PDFの本文を取り出せない",
    "not_found": "お知らせ一覧から個別ページが見つからない",
    "press_only": "報道だけで、公式発表がまだない",
    "search_none": "検索結果に公式ページの本文が出ない",
}
# 本文を直接読めないときに、検索結果の引用で確かめる理由
FALLBACK = {"blocked", "timeout", "robots", "js", "pdf"}
MIN_CHARS = 50
SEARCHES_PER_CASE_PER_DAY = 2          # 公式ドメインを決める検索1回＋公式ページの引用を探す検索1回
SEARCHES_BOOSTED = 4                   # 大きな事案（公表件数100万件以上・報道で見舞金）は、最初の7日間だけ1日4回まで
BOOST_DAYS = 7
BOOST_COUNT = 1_000_000
MAX_PENDING_PER_RUN = 3
MAX_LISTS = 6
GIVE_UP_DAYS = 90

DOMAINS, LEARNED, PENDING = "official_domains.json", "learned_urls.json", "pending_official.json"


def spath(name: str):
    """状態ファイルの場所（呼ばれたときの common.STATE で決める）。"""
    return common.STATE / name

LEAK_WORDS = ("漏えい", "漏洩", "流出", "不正アクセス", "不正ログイン", "ランサム", "サイバー攻撃", "情報漏れ", "閲覧可能")
REPORT_RE = re.compile(r"第\s*([0-9一二三四五六七八九十]+)\s*報|(最終報)")
KANJI = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
APOLOGY = ("お詫び", "おわび", "お知らせ", "ご報告", "ご案内", "について", "に関する", "の発生")
FRESH_DAYS = 180                       # 確認中になった日より、これだけ前に出たお知らせまでを同じ事案として扱う
DATE_RE = re.compile(r"(20\d\d)\s*[年./\-_]\s*(\d{1,2})\s*[月./\-_]\s*(\d{1,2})")
URL_DATE_RE = re.compile(r"(20\d\d)/(\d{2})(\d{2})(?=[/._]|$)")               # /news/2026/1125/1830.html
EN_DATE_RE = re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2}),\s*(20\d\d)\b")
EN_MONTHS = {m: i + 1 for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"])}
FOREIGN_PATH = re.compile(r"/(en|english|eng|zh|cn|ko|kr)(/|$|-|_)", re.I)   # 日本語の利用者に送るので、外国語のページは使わない


def dates_in(text: str, url: str = "") -> list:
    """本文（と URL）に書かれた日付。"""
    from datetime import date
    t = nfkc(text or "")
    raw = DATE_RE.findall(t) + DATE_RE.findall(url or "") + URL_DATE_RE.findall(url or "")
    raw += [(y, EN_MONTHS[m], d) for m, d, y in EN_DATE_RE.findall(t)]
    out = []
    for y, m, d in raw:
        try:
            out.append(date(int(y), int(m), int(d)))
        except ValueError:
            pass
    return out


def freshness(text: str, url: str, since) -> str | None:
    """"new"：since 以後の日付がある／"old"：日付はあるが、どれも since より前（別の古い事案）／None：日付が分からない。"""
    ds = dates_in((text or "")[:4000], url)
    if ds:
        return "new" if max(ds) >= since else "old"
    years = [int(y) for y in re.findall(r"(20\d\d)\s*年", nfkc((text or "")[:4000]))]
    if years:
        return "new" if max(years) >= since.year else "old"
    return None
LIST_PATHS = ["/news/", "/info/", "/information/", "/topics/", "/important/", "/notice/", "/notices/", "/ir/news/", "/ir/"]


def nfkc(t: str) -> str:
    return unicodedata.normalize("NFKC", t or "")


def report_no(title: str) -> int | None:
    """題名の「第◯報」の番号（最終報は 99）。"""
    m = REPORT_RE.search(nfkc(title))
    if not m:
        return None
    if m.group(2):
        return 99
    s = m.group(1)
    if s.isdigit():
        return int(s)
    if s == "十":
        return 10
    if s.startswith("十"):
        return 10 + KANJI.get(s[1:], 0)
    if s.endswith("十"):
        return KANJI.get(s[0], 0) * 10
    if "十" in s:
        a, b = s.split("十", 1)
        return KANJI.get(a, 0) * 10 + KANJI.get(b, 0)
    return KANJI.get(s)


# ---- 本文の取得と、読めない理由の切り分け ----

JS_MARKS = ("enable javascript", "javascriptを有効", "javascript を有効", "__next_data__", 'id="root"', "id='root'", 'id="app"', "window.__nuxt__")


def flat_len(text: str) -> int:
    return len(re.sub(r"\s", "", nfkc(text)))


def fetch_reason(exc: Exception) -> str:
    from .collect import Skip
    if isinstance(exc, Skip):
        return "robots"
    if isinstance(exc, urllib.error.HTTPError):
        return "blocked" if exc.code in (401, 403, 405, 406, 429, 451, 503) else ("not_found" if exc.code in (404, 410) else "blocked")
    return "timeout"


def get_page(polite, url: str) -> tuple[str, str | None]:
    """(本文, 読めなかった理由)。理由が None なら本文を直接読めた。"""
    try:
        res = polite.fetch(url)
    except Exception as e:
        return "", fetch_reason(e)
    body = res.get("text", "") or ""
    if res.get("pdf"):
        return (body, None) if flat_len(body) >= MIN_CHARS else ("", "pdf")
    text, _ = html_to_text(body)
    if flat_len(text) >= MIN_CHARS:
        return text, None
    low = body.lower()
    return "", "js" if (any(m in low for m in JS_MARKS) or "<script" in low) else "blocked"


# ---- 公式ドメインの決め方（記録して次から使う） ----

def _stores() -> tuple[dict, dict]:
    return load_json(spath(DOMAINS), {}), load_json(spath(LEARNED), {})


def remember_domain(company: str, url: str, by: str) -> None:
    """確認できた公式ページのドメインを、会社名の核ごとに記録する（次回から最初に使う）。"""
    from .confirm import core_name
    key = core_name(company)
    if len(key) < 2 or not url:
        return
    store = load_json(spath(DOMAINS), {})
    d = verify.registrable_domain(url)
    cur = store.setdefault(key, {"domains": [], "by": by, "at": now().date().isoformat()})
    if d not in cur["domains"]:
        cur["domains"].append(d)
        cur.update(by=by, at=now().date().isoformat())
        save_json(spath(DOMAINS), store)


HOME_SEGS = {"jp", "ja", "ja-jp", "jp-ja", "index.html", "index.htm", "top", "home"}


def domains_from_search(company: str, res: dict, aliases: list[str] | None = None, top_ok=None) -> list[str]:
    """検索結果のうち、題名に会社名・別名（の核）があるページのドメイン。確信が低いものは使わない：
    同じドメインが2件以上あるとき、または英字の別名がドメインの名前そのもの（skyticket → skyticket.jp）のときだけ。"""
    from .confirm import core_name, not_official
    keys = [k for k in {core_name(n) for n in [company, *(aliases or [])]} if len(k) >= 2]
    ascii_names = {re.sub(r"[^a-z0-9]", "", k.lower()) for k in keys if re.fullmatch(r"[A-Za-z0-9 .\-]+", k)}
    counts: dict[str, int] = {}
    exact, homepage = set(), set()
    for block in res.get("content") or []:
        if block.get("type") != "web_search_tool_result" or not isinstance(block.get("content"), list):
            continue
        for r in block["content"]:
            url, title = (r or {}).get("url") or "", (r or {}).get("title") or ""
            if not url.startswith("https://") or not_official(url) or not any(k in core_name(title) for k in keys):
                continue
            d = verify.registrable_domain(url)
            counts[d] = counts.get(d, 0) + 1
            if d.split(".")[0] in ascii_names:
                exact.add(d)
            segs = [s for s in urllib.parse.urlsplit(url).path.lower().split("/") if s]
            if all(s in HOME_SEGS for s in segs):
                homepage.add(d)            # その会社のトップページが、題名に会社名を含んで検索結果に出ている
    LAST["domain_counts"] = dict(sorted(counts.items(), key=lambda x: -x[1])[:3])
    out = sorted(exact, key=lambda d: -counts[d])                  # 英字の別名がドメインの名前そのもの
    # それ以外は、題名に名前がある結果が2件以上あり、そのサイトのトップページが題名に会社名を含んで検索結果に出ているか、
    # トップページに正式な会社名があるときだけ（比較サイト・求人サイトなどを除く）
    for d, n in sorted(counts.items(), key=lambda x: -x[1]):
        if d not in out and n >= 2 and (d in homepage or (top_ok is not None and top_ok(d))):
            out.append(d)
    return out[:3]


DOMAIN_SEARCH_SYSTEM = """あなたは、ある組織の公式サイトを探す係です。
必ずウェブ検索を使い（最大2回。組織名・サービス名で）、指定された組織の公式サイトを探してください。見つかったら、公式サイトのページを検索結果から引用して短く答えてください。見つからなければ「見つからない」とだけ答えてください。"""


def resolve_domains(company: str, aliases: list[str], services: dict, incidents: dict | None = None,
                    search=None, top_ok=None) -> tuple[list[str], str | None, str | None]:
    """(公式ドメイン, 決め方, 登録できる会社の id)。決め方：services（登録）／past（過去に確認できた URL）／search（検索結果）。"""
    from .confirm import core_name, match_services
    names = [n for n in [company, *(aliases or [])] if n]
    for n in names:
        known = match_services(n, services)
        if known:
            return [d for sid in known for d in services[sid]["domains"]], "services", known[0]
    store, _ = _stores()
    for n in names:
        hit = store.get(core_name(n))
        if hit and hit.get("domains"):
            return hit["domains"], "past", None
    for inc in (incidents or {}).values():
        rec = inc.get("record") or {}
        if rec.get("company") and any(core_name(n) and core_name(n) == core_name(rec["company"]) for n in names) and inc.get("url"):
            return [verify.registrable_domain(inc["url"])], "past", inc.get("service_id")
    if search is None:
        return [], None, None
    try:
        res = search(company)
    except Exception as e:
        log_event("domain_search_error", error=str(e)[:200])
        return [], None, None
    found = domains_from_search(company, res or {}, aliases, top_ok)
    if found:
        for d in found:                     # 決まったものは記録して次回から使う
            remember_domain(company, f"https://{d}/", "search")
        return found, "search", None
    return [], None, None


def search_domain(company: str, call=None, aliases: list[str] | None = None) -> dict:
    from . import ai
    if ai.searches_left() <= 0:
        return {}
    call = call or ai.call
    # 基本の検索（20250305）：20260318 ではドメインの検索の検索語が誤った形になることがあった（2026-12-13 の診断）
    tools = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 1}]
    names = "・".join([company, *(aliases or [])][:3])
    user = f"組織名：{names}"
    # effort が low だと検索を省くことがある。検索を強制する指定（tool_choice）を付けると、Haiku が検索語を誤った形で送った（2026-12-13 の診断）
    res = call(ai.SMALL, DOMAIN_SEARCH_SYSTEM, user, purpose="search", max_tokens=600, tools=tools, effort="medium")
    LAST["domain_results"] = len(verify.search_result_urls(res))
    LAST["domain_query"] = [json.dumps(b.get("input"), ensure_ascii=False)[:80] for b in res.get("content") or [] if b.get("type") == "server_tool_use"]
    LAST["domain_debug"] = [b.get("type") + (":" + str((b.get("content") or {}).get("error_code")) if isinstance(b.get("content"), dict) else "")
                            for b in res.get("content") or []] + [str(res.get("stop_reason"))]
    return res


LAST: dict = {}      # 直前の検索の件数（診断の表示用）


def search_note() -> str:
    if LAST.get("over"):
        return "（検索の月の上限に達している）"
    return f"（検索結果 {LAST.get('results', 0)}件・公式ドメインの引用 {LAST.get('cites', 0)}か所）" if "results" in LAST else ""


# ---- 運営者が取り込んだ URL の形を覚える（その会社の次の報から自動で拾う） ----

def url_pattern(url: str) -> dict:
    """URL の形（ホストと、数字を \\d+ にしたパス）と、その上の一覧らしい場所（数字を含まない階層）。"""
    p = urllib.parse.urlsplit(url)
    segs = [s for s in p.path.split("/") if s]
    trail = p.path.endswith("/")
    pat = "/" + "/".join(re.sub(r"\d+", r"\\d+", re.escape(s).replace("\\-", "-")) for s in segs) + ("/" if trail else "")
    lists = []
    for i in range(len(segs) - (0 if trail else 1), 0, -1):
        parent = segs[:i]
        if any(re.search(r"\d", s) for s in parent) or i == len(segs) and trail:
            continue
        lists.append(f"https://{p.hostname}/" + "/".join(parent) + "/")
    return {"host": p.hostname, "pattern": f"^{pat}$", "lists": lists[:2]}


def learn_url(url: str, by: str = "operator") -> dict:
    """取り込んだ公式発表の URL の形を記録する（ドメインごと）。"""
    store = load_json(spath(LEARNED), {})
    d = verify.registrable_domain(url)
    pat = url_pattern(url)
    rows = store.setdefault(d, [])
    if not any(r["host"] == pat["host"] and r["pattern"] == pat["pattern"] for r in rows):
        rows.append({**pat, "from": url, "by": by, "at": now().date().isoformat()})
        save_json(spath(LEARNED), store)
    return pat


def learned_for(domains: list[str]) -> list[dict]:
    _, store = _stores()
    return [r for d in domains for r in store.get(d, [])]


def matches_learned(url: str, learned: list[dict]) -> bool:
    p = urllib.parse.urlsplit(url)
    return any(p.hostname == r["host"] and re.match(r["pattern"], p.path) for r in learned)


# ---- お知らせ一覧から個別ページを探す（ルールだけ。AI は使わない） ----

def list_pages(domains: list[str], service: dict | None, learned: list[dict]) -> list[str]:
    out = []
    for r in learned:
        out += r.get("lists") or []
    if service:
        out += (service.get("news_pages") or []) + (service.get("rss") or [])
    hosts = [r["host"] for r in learned] + [f"www.{d}" for d in domains[:1]]
    for h in hosts[:1]:
        out += [f"https://{h}{p}" for p in LIST_PATHS[:4]]
    seen, uniq = set(), []
    for u in out:
        if u not in seen and any(verify.domain_ok(u, [d]) for d in domains):
            seen.add(u)
            uniq.append(u)
    return uniq[:MAX_LISTS]


def notice_score(title: str, url: str, names: list[str], learned: list[dict]) -> int:
    """一覧の1行が、漏えいのお知らせ（または続報）らしいか。0 なら違う。"""
    t = nfkc(title)
    leak = any(w in t for w in LEAK_WORDS)
    no = report_no(t) is not None
    apology = any(w in t for w in APOLOGY)
    named = any(n and n in t for n in names)
    shaped = matches_learned(url, learned)
    if leak and (apology or no or named or shaped):
        return 3 + no + named + shaped
    if no and (apology or named) and (shaped or named):
        return 2
    return 0


def find_notices(polite, lists: list[str], domains: list[str], names: list[str], learned: list[dict],
                 since=None) -> tuple[list[tuple[str, str]], str | None]:
    """一覧ページから、公式ドメインのお知らせ（URL, 題名）を良い順に（新しい日付のものから）。読めた一覧がなければ理由を返す。
    since（日付）を渡すと、それより前の日付しかないお知らせ（別の古い事案）は除く。"""
    from .collect import parse_rss
    from .confirm import notice_url
    found, read_any, reason = [], False, None
    for url in lists:
        try:
            res = polite.fetch(url)
        except Exception as e:
            reason = reason or fetch_reason(e)
            continue
        body = res.get("text", "") or ""
        read_any = True
        if "<rss" in body[:500] or "<rdf" in body[:500] or "<feed" in body[:500]:
            links = parse_rss(body)
        else:
            _, raw = html_to_text(body)
            links = [(urllib.parse.urljoin(url, h), tx) for h, tx in raw if h and tx]
        for u, tx in links:
            u = u.split("#")[0]
            if not verify.domain_ok(u, domains) or not notice_url(u) or FOREIGN_PATH.search(urllib.parse.urlsplit(u).path):
                continue
            s = notice_score(tx, u, names, learned)
            if not s:
                continue
            if since and freshness(tx, u, since) == "old":
                continue
            ds = dates_in(tx, u)
            found.append((max(ds).toordinal() if ds else 0, s, report_no(tx) or 0, u, " ".join(tx.split())[:120]))
    found.sort(key=lambda x: (-x[0], -x[1], -x[2]))
    seen, out = set(), []
    for _, _, _, u, tx in found:
        if u not in seen:
            seen.add(u)
            out.append((u, tx))
    return out[:5], (None if read_any else (reason or "not_found"))


# ---- 検索結果の引用で確かめる ----

SEARCH_SYSTEM = """あなたは、ある組織が自社の公式サイトに出した個人情報の漏えいのお知らせを確かめる係です。
必ずウェブ検索を使い（最大2回。組織名・サービス名と「不正アクセス」「お詫び」などで）、指定された組織の公式サイト上のお知らせ（お詫び・お知らせ・第◯報・PDF）を探してください。見つかったら、漏えいの内容、見舞金・補償の有無と額、申請の要否と期限、対象者、件数が書かれた箇所を、検索結果から引用して短く答えてください。見つからなければ「見つからない」とだけ答えてください。"""


def search_cited(company: str, domains: list[str], title: str = "", url: str | None = None, call=None, aliases: list[str] | None = None) -> tuple[str | None, str, list[dict]]:
    """公式ドメインだけを検索し、API が切り出した引用のうち、漏えいの語を含むお知らせのページのものを返す。
    url があるときはそのページの引用だけ（importer.same_page）。(根拠のページの URL, 本文, 引用)。"""
    from . import ai
    from .confirm import notice_url
    from .importer import SEARCH_LEAK_WORDS, same_page
    LAST.clear()
    if ai.searches_left() <= 0:
        LAST["over"] = True
        return None, "", []
    call = call or ai.call
    tools = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 1, "allowed_domains": domains}]
    names = "・".join([company, *(aliases or [])][:3])
    user = f"組織名：{names}\n公式ドメイン：{'、'.join(domains)}\n" + (f"お知らせのURL：{url}\n" if url else "") + (f"題名・事案：{title}" if title else "")
    try:
        res = call(ai.SMALL, SEARCH_SYSTEM, user, purpose="search_evidence", max_tokens=900, tools=tools, effort="medium")
    except Exception as e:
        log_event("search_cited_error", error=str(e)[:200])
        return None, "", []
    _, parts = verify.cited_official_text(res, domains)
    LAST.update(results=len(verify.search_result_urls(res)), cites=len(parts))
    by_url: dict[str, list[dict]] = {}
    for p in parts:
        if url and not same_page(p["url"], url):
            continue
        if not url and not notice_url(p["url"]):
            continue
        by_url.setdefault(p["url"], []).append(p)
    for u, ps in sorted(by_url.items(), key=lambda x: -len(x[1])):
        text = "\n".join(p["text"] for p in ps)
        if any(w in nfkc(text) for w in SEARCH_LEAK_WORDS):
            return u, text, ps
    return None, "", []


def search_cap(case: dict, t: datetime) -> int:
    """1事案1日の検索の上限。公表件数100万件以上か、報道で見舞金が出ている事案は、最初の7日間だけ4回（月の上限は変えない）。"""
    first = case.get("first_seen")
    young = bool(first) and t - datetime.fromisoformat(first) < timedelta(days=BOOST_DAYS)
    big = (case.get("affected_count") or 0) >= BOOST_COUNT or bool(case.get("press_money"))
    return SEARCHES_BOOSTED if young and big else SEARCHES_PER_CASE_PER_DAY


def search_allowed(case: dict, t: datetime) -> bool:
    day = t.date().isoformat()
    return case.setdefault("searches", {}).get(day, 0) < search_cap(case, t)


def count_search(case: dict, t: datetime) -> None:
    day = t.date().isoformat()
    s = case.setdefault("searches", {})
    s[day] = s.get(day, 0) + 1
    for k in sorted(s)[:-7]:
        del s[k]


# ---- まとめ：1つの事案を自動で公式確認する ----

def auto_confirm(polite, case: dict, services: dict, incidents: dict | None = None, t: datetime | None = None,
                 call=None, search_domain_fn=None, search_fn=None, use_search: bool = True) -> dict:
    """case：{"company", "aliases", "title", "url"（分かっていれば）}。
    返り値：{"ok", "url", "title", "text", "method"（直接／検索結果）, "cited", "reason", "domains", "by", "service_id", "steps"}"""
    from .confirm import core_name
    t = t or now()
    steps: list[str] = []
    company = case.get("company") or ""
    names = [core_name(n) for n in [company, *(case.get("aliases") or [])] if core_name(n)]
    names += [w for w in re.findall(r"「([^」]{2,20})」", nfkc(case.get("title") or ""))]
    can_search = use_search and search_allowed(case, t)

    def searched():
        count_search(case, t)

    dom_search = None
    if can_search:
        def dom_search(c):
            searched()
            return (search_domain_fn or (lambda x: search_domain(x, call, case.get("aliases"))))(c)
    LAST.clear()
    from .confirm import official_top_ok

    def top_ok(d: str) -> bool:
        return official_top_ok(polite, f"https://www.{d}/", company) or official_top_ok(polite, f"https://{d}/", company)
    domains, by, sid = resolve_domains(company, case.get("aliases") or [], services, incidents, dom_search, top_ok)
    steps.append(f"ドメイン：{'・'.join(domains) or 'なし'}（{by or '決まらない'}）" + (f"・ドメインの検索結果 {LAST['domain_results']}件（会社名が題名にある結果：{LAST.get('domain_counts') or 'なし'}・返事 {LAST.get('domain_debug')}・検索語 {LAST.get('domain_query')}）" if "domain_results" in LAST else ""))
    base = {"ok": False, "domains": domains, "by": by, "service_id": sid, "steps": steps, "url": None, "title": case.get("title")}
    if not domains:
        return {**base, "reason": "no_domain"}
    can_search = use_search and search_allowed(case, t)
    learned = learned_for(domains)
    candidates = []
    if case.get("url") and verify.domain_ok(case["url"], domains):
        candidates.append((case["url"], case.get("title") or ""))
    from .confirm import article_candidates, notice_url
    for press in (case.get("press_urls") or [])[-2:]:
        # 報道の記事にある、公式ドメインのお知らせへのリンク
        for u in article_candidates(polite, press):
            if verify.domain_ok(u, domains) and notice_url(u) and u not in {c[0] for c in candidates}:
                candidates.append((u, case.get("title") or ""))
    lists = list_pages(domains, services.get(sid) if sid else None, learned)
    since = (datetime.fromisoformat(case.get("first_seen") or t.isoformat()) - timedelta(days=FRESH_DAYS)).date()

    def usable(u, text) -> bool:
        """検索で見つかったページを使ってよいか：古い事案のお知らせ・外国語のページは使わない。"""
        return bool(u) and not FOREIGN_PATH.search(urllib.parse.urlsplit(u).path) and freshness(text, u, since) != "old"
    notices, list_reason = find_notices(polite, lists, domains, names, learned, since)
    steps.append(f"一覧 {len(lists)}か所：見つかったお知らせ {len(notices)}件" + (f"（一覧を読めない：{REASONS.get(list_reason, list_reason)}）" if list_reason else ""))
    candidates += [n for n in notices if n[0] not in {c[0] for c in candidates}]
    reason = None
    for url, title in candidates[:3]:
        text, why = get_page(polite, url)
        steps.append(f"本文 {url}：{'直接読めた' if not why else REASONS.get(why, why)}")
        if not why:
            from .confirm import page_confirms
            if freshness(text, url, since) == "old":
                steps.append(f"  古いお知らせ（{since} より前の日付だけ）：別の事案として使わない")
                reason = reason or "not_found"
                continue
            if page_confirms(text, company) or any(w in nfkc(text)[:1500] for w in LEAK_WORDS):
                return {**base, "ok": True, "url": url, "title": title, "text": text, "method": verify.METHOD_DIRECT, "cited": [], "reason": None}
            reason = reason or "not_found"
            continue
        reason = reason or why
        if why in FALLBACK and can_search:
            searched()
            can_search = False
            u, text, cited = (search_fn or search_cited)(company, domains, title, url, call, aliases=case.get("aliases"))
            steps.append((f"検索結果の引用：{len(cited)}か所" if cited else "検索結果の引用：なし") + search_note())
            if cited and not usable(u, text):
                steps.append(f"  古いお知らせか外国語のページ：{u}")
                cited = []
            if cited:
                return {**base, "ok": True, "url": u, "title": title, "text": text, "method": verify.METHOD_SEARCH, "cited": cited, "reason": None}
            reason = "search_none" if why == reason else reason
    if not candidates and can_search:
        # 一覧から見つからない（または一覧を読めない）：公式ドメインに絞って検索し、お知らせのページの引用を探す
        searched()
        u, text, cited = (search_fn or search_cited)(company, domains, case.get("title") or "", None, call, aliases=case.get("aliases"))
        steps.append(f"検索（公式ドメインだけ）：{'見つかった ' + u if u else '見つからない'}" + search_note())
        if u and not usable(u, text):
            steps.append("  古いお知らせか外国語のページなので使わない")
            u = None
        if u:
            return {**base, "ok": True, "url": u, "title": case.get("title"), "text": text, "method": verify.METHOD_SEARCH, "cited": cited, "reason": None}
        # 公式ドメインの引用はあったが漏えいのお知らせではない：一覧から個別ページが見つからない。引用が1つもない：報道だけ
        reason = list_reason if list_reason in FALLBACK else ("not_found" if LAST.get("cites") else ("press_only" if not list_reason else "search_none"))
    return {**base, "reason": reason or list_reason or ("not_found" if lists else "press_only")}


# ---- 「公式発表を確認中」（報道だけで公式ページが見つからない事案） ----

def check_offsets() -> list[timedelta]:
    hours = [timedelta(hours=h) for h in (1, 12, 24, 48)]
    days = [timedelta(days=d) for d in range(3, 15)]
    weeks = [timedelta(days=d) for d in range(21, GIVE_UP_DAYS, 7)] + [timedelta(days=GIVE_UP_DAYS)]
    return hours + days + weeks


def next_check(first_seen: str, checks: int) -> str | None:
    """checks 回確かめたあとの、次に確かめる時刻（90日を過ぎたら None）。"""
    offs = check_offsets()
    if checks >= len(offs):
        return None
    return (datetime.fromisoformat(first_seen) + offs[checks]).isoformat()


def case_key(company: str) -> str:
    from .confirm import core_name
    return sha(core_name(company))[:12]


def add_pending(company: str, *, aliases=None, title: str = "", press_urls=None, reason: str = "press_only",
                first_seen: str | None = None, lead_id: str | None = None, t: datetime | None = None, checks: int | None = None) -> dict:
    """公式発表を確認中として持つ（すでにあれば報道のリンクを足すだけ）。利用者には何も出さない。"""
    t = t or now()
    store = load_json(spath(PENDING), {})
    key = case_key(company)
    first = first_seen or t.isoformat()
    case = store.get(key) or {"id": key, "company": company, "aliases": list(aliases or []), "title": title, "press_urls": [],
                              "first_seen": first, "checks": 0, "status": "pending", "reason": reason, "searches": {}}
    if checks is not None:
        case["checks"] = max(case.get("checks", 0), checks)
    for u in press_urls or []:
        if u and u not in case["press_urls"]:
            case["press_urls"].append(u)
    case["press_urls"] = case["press_urls"][-5:]
    if lead_id:
        case["lead_id"] = lead_id
    case["reason"] = reason or case.get("reason")
    case["next_check"] = next_check(case["first_seen"], case["checks"]) or t.isoformat()
    store[key] = case
    save_json(spath(PENDING), store)
    return case


def unconfirmed_list(t: datetime | None = None) -> list[dict]:
    """自動で公式確認できていない事案（ダッシュボード・月次レポート用）：会社名・止まった理由・経過日数・報道のリンク。"""
    t = t or now()
    rows = []
    for c in load_json(spath(PENDING), {}).values():
        if c.get("status") != "pending":
            continue
        days = (t - datetime.fromisoformat(c["first_seen"])).days
        rows.append({"company": c["company"], "reason": REASONS.get(c.get("reason"), c.get("reason") or ""), "days": days,
                     "press_url": (c.get("press_urls") or [None])[-1], "next_check": c.get("next_check")})
    return sorted(rows, key=lambda r: -r["days"])


def process_pending(polite, services: dict, incidents: dict, t: datetime | None = None, call=None) -> list[str]:
    """決まった時刻になった「確認中」の事案を確かめ直す。公式で確かめられたら事案にする（読み取りと金額の確かめは
    run.process_new が、ほかの事案と同じ手順で行う）。足した事案の id を返す。"""
    t = t or now()
    adopt_unverified(incidents, t)
    store = load_json(spath(PENDING), {})
    added, done = [], 0
    for key, case in sorted(store.items(), key=lambda x: x[1].get("next_check") or ""):
        if case.get("status") == "pending" and case.get("incident") in incidents:
            case["status"] = "confirmed"          # すでに事案になっている（確かめ直さない）
            case["last_check"] = case.get("last_check") or t.isoformat()
            continue
        if case.get("status") != "pending" or (case.get("next_check") or "") > t.isoformat():
            continue
        if done >= MAX_PENDING_PER_RUN:
            break
        done += 1
        _, iid = check_case(polite, key, case, services, incidents, t, call)
        if iid:
            added.append(iid)
    for k in [k for k, c in store.items() if c.get("status") != "pending" and (c.get("last_check") or "") < (t - timedelta(days=120)).isoformat()]:
        del store[k]
    save_json(spath(PENDING), store)
    return added


def check_case(polite, key: str, case: dict, services: dict, incidents: dict, t: datetime, call=None) -> tuple[dict, str | None]:
    """「確認中」の1件を確かめ直す（case をその場で書き換える。保存は呼び出し側）。(auto_confirm の結果, 足した事案の id)。"""
    case["checks"] = case.get("checks", 0) + 1
    case["last_check"] = t.isoformat()
    try:
        r = auto_confirm(polite, case, services, incidents, t, call)
    except Exception as e:
        log_event("pending_error", case=key, error=str(e)[:200])
        r = {"ok": False, "reason": case.get("reason"), "steps": [f"エラー：{str(e)[:120]}"]}
    if r["ok"]:
        iid = make_incident(r, case, services, incidents, t)
        case.update(status="confirmed", incident=iid, confirmed_at=t.isoformat(), method=r["method"])
        log_event("pending_confirmed", case=key, method=r["method"])
        return r, iid
    case["reason"] = r.get("reason") or case.get("reason")
    nxt = next_check(case["first_seen"], case["checks"])
    if nxt is None:
        case["status"] = "gave_up"            # 90日たっても公式発表が見つからない：利用者には一切出さない
        log_event("pending_gave_up", case=key, reason=case["reason"])
    else:
        case["next_check"] = max(nxt, t.isoformat())
    return r, None


def register_operator_domains(entries: list[dict], checked_on: str) -> list[str]:
    """運営者が公式サイトで確かめた公式ドメインを記録する（会社名と別名の核ごと）。記録した会社名を返す。
    ドメインの形でないもの・報道や SNS のドメインは入れない。"""
    from .confirm import core_name, not_official
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", checked_on or ""):
        raise ValueError("確認日（YYYY-MM-DD）がありません")
    store = load_json(spath(DOMAINS), {})
    done = []
    for e in entries:
        doms = [d.strip().lower() for d in e.get("domains") or []]
        if not doms or any(not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", d) or not_official(f"https://{d}/") for d in doms):
            raise ValueError(f"{e.get('company')}：公式ドメインの形ではありません：{doms}")
        for n in [e["company"], *(e.get("aliases") or [])]:
            key = core_name(n)
            if len(key) < 2:
                continue
            cur = store.setdefault(key, {"domains": []})
            cur["domains"] = list(dict.fromkeys(doms + cur["domains"]))[:4]
            cur.update(by=verify.METHOD_OPERATOR, at=checked_on)
        done.append(e["company"])
    save_json(spath(DOMAINS), store)
    return done


def make_incident(r: dict, case: dict, services: dict, incidents: dict, t: datetime) -> str | None:
    """自動で確かめられた公式発表を事案にする（status pending：次の手順で読み取り・金額の確かめ・速報）。"""
    from .confirm import add_auto_service
    sid = r.get("service_id")
    if not sid:
        sid, svc = add_auto_service(case["company"], r["url"], t)
        services.setdefault(sid, svc)
    remember_domain(case["company"], r["url"], r.get("by") or "auto")
    iid = f"{sid}-{sha(r['url'])}"
    if iid in incidents:
        return None
    incidents[iid] = {"id": iid, "service_id": sid, "url": r["url"], "title": r.get("title") or case.get("title") or "",
                      "published": t.date().isoformat(), "status": "pending", "attempt": 0, "errors": 0,
                      "noticed_at": case.get("first_seen") or t.isoformat(), "verified_by": r["method"],
                      "evidence_quotes": (r.get("cited") or [])[:5], "lead_id": case.get("lead_id"),
                      "press_urls": list(case.get("press_urls") or [])[-8:], "press": case.get("press") or []}
    if r["method"] != verify.METHOD_DIRECT:
        incidents[iid]["evidence_text"] = r["text"]
    no = report_no(r.get("title") or "")
    if no:
        incidents[iid]["report_no"] = no
    return iid


# ---- 続報：「第◯報」の事案は同じ一覧を見張る ----

def follow_up_lists(inc: dict, services: dict) -> list[str]:
    service = services.get(inc["service_id"]) or {}
    domains = service.get("domains") or [verify.registrable_domain(inc["url"])]
    learned = learned_for(domains)
    lists = [lst for r in learned if r["host"] == urllib.parse.urlsplit(inc["url"]).hostname for lst in r["lists"]]
    if not lists:
        lists = url_pattern(inc["url"])["lists"]
    lists += service.get("news_pages") or []
    out = []
    for u in lists:
        if u not in out and verify.domain_ok(u, domains):
            out.append(u)
    return out[:3]


def topic_words(title: str) -> list[str]:
    """同じ事案の続報かを見分ける言葉：「」の中と、漏えいの語の前の名詞のかたまり。"""
    t = nfkc(title)
    words = re.findall(r"「([^」]{2,30})」", t)
    words += [w for w in re.findall(r"([^\s、。()（）「」]{3,20})(?:への|における|に対する|に関する)", t)]
    # 「不正アクセス」など、どの事案にもある言葉は見分けに使わない
    return [w for w in words if not REPORT_RE.search(w) and not any(x in w for x in LEAK_WORDS)][:4]


def new_reports(polite, inc: dict, services: dict) -> list[tuple[str, str]]:
    """見張っている一覧に出た、この事案の新しい報（前の報より番号が大きいもの）。"""
    cur = inc.get("report_no") or report_no(inc.get("title") or "") or 0
    if not cur:
        return []
    domains = (services.get(inc["service_id"]) or {}).get("domains") or [verify.registrable_domain(inc["url"])]
    words = topic_words(inc.get("title") or "")
    known = {inc["url"], *(inc.get("extra_urls") or [])}
    found, _ = find_notices(polite, follow_up_lists(inc, services), domains, words, learned_for(domains))
    out = []
    for u, tx in found:
        no = report_no(tx)
        if u in known or not no or no <= cur:
            continue
        if words and not any(w in nfkc(tx) for w in words) and not matches_learned(u, learned_for(domains)):
            continue
        out.append((u, tx))
    return out


def add_reports(inc: dict, reports: list[tuple[str, str]]) -> bool:
    """新しい報を見張り先に足す（次の見張りでページの変化として読み直される）。"""
    if not reports:
        return False
    extra = inc.setdefault("extra_urls", [])
    for u, tx in reports:
        if u not in extra:
            extra.append(u)
            inc["report_no"] = max(inc.get("report_no") or 0, report_no(tx) or 0)
            log_event("new_report", incident=inc["id"], url=u, report_no=report_no(tx))
    inc["extra_urls"] = extra[-5:]
    return True


def resolve_pending(company: str, incident_id: str) -> None:
    """取り込みや別の経路で公式に確かめられた事案を、「確認中」から外す。"""
    store = load_json(spath(PENDING), {})
    key = case_key(company)
    if key in store and store[key].get("status") == "pending":
        store[key].update(status="confirmed", incident=incident_id, confirmed_at=now().isoformat(), method="import")
        save_json(spath(PENDING), store)


def adopt_unverified(incidents: dict, t: datetime | None = None) -> int:
    """取り込みで確かめられなかった事案（state/unverified.json）を「公式発表を確認中」に移す（まだなければ）。
    同じ会社の事案がすでにあれば移さない。移した数を返す。"""
    from .confirm import core_name
    t = t or now()
    store = load_json(spath(PENDING), {})
    have = {core_name((i.get("record") or {}).get("company") or "") for i in incidents.values()}
    n = 0
    for u in load_json(common.STATE / "unverified.json", {}).values():
        company = u.get("company") or ""
        if not company or case_key(company) in store or core_name(company) in have:
            continue
        first = (u.get("imported") or t.date().isoformat()) + "T09:00:00+09:00"
        add_pending(company, aliases=u.get("aliases") or [], reason="search_none" if u.get("url") else "press_only",
                    first_seen=first, t=t)
        n += 1
    return n
