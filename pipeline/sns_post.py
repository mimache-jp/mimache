"""SNS（X・スレッズ）への自動投稿（GitHub Actions の sns-post から1時間ごと）。

- 何を投稿するかは Worker が決める（/api/sns/plan）：漏えいの速報・見舞金の公表（照合を通って配信したもの・1日3件まで）、
  漏えい対策のコツ（毎日12時台・data/sns_tips.json を順番に）、週のまとめ（日曜20時台）
- 文面は pipeline/templates.py の SNS 用のひな形だけ（AI は使わない）。投稿の前に禁止語・文字数・X に URL がないことを確かめる
- 試運転：鍵がそろっていない、または DRY_RUN が "0" でないときは投稿せず、投稿する予定の文面を運営者の LINE に送る（ログには出さない）
- 機能のスイッチ：config/public.json の features.sns_x・features.sns_threads を false にすると、その SNS には何もしない
- 投稿に失敗したら1回だけやり直す。それでも失敗したら運営者の LINE に知らせる（Worker が夜は7時以降にまとめる）
- X の1か月の上限（config の sns.x_monthly_limit）に達したら、その月は X だけ止める
- --refresh-threads：スレッズのアクセストークン（60日で切れる）を延長し、新しいトークンをファイルに書く（GitHub Secrets への保存はワークフロー）
- --preview：投稿も記録もせず、いま作れる文面の見本（コツ・週のまとめ・速報・見舞金）を1通にまとめて運営者の LINE に送る
鍵・トークンはログに出さない。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import outbound, templates
from .common import CONFIG, ROOT, UA, env, http_post_json, load_json, worker_url

TIPS_PATH = ROOT / "data" / "sns_tips.json"
X_URL = "https://api.x.com/2/tweets"
THREADS = "https://graph.threads.net/v1.0"


def features() -> dict:
    f = CONFIG.get("features") or {}
    return {"x": f.get("sns_x", True) is not False, "threads": f.get("sns_threads", True) is not False}


def x_keys() -> dict:
    return {"ck": env("X_API_KEY"), "cs": env("X_API_SECRET"), "at": env("X_ACCESS_TOKEN"), "as": env("X_ACCESS_SECRET")}


def live(platform: str) -> bool:
    """本当に投稿してよいか：鍵がそろっていて、DRY_RUN が "0"（サービスを公開した）とき。"""
    if outbound.dry_run():
        return False
    if platform == "x":
        return all(x_keys().values())
    return bool(env("THREADS_ACCESS_TOKEN") and env("THREADS_USER_ID"))


# ---- Worker ----
def _worker_get(path: str) -> dict:
    req = urllib.request.Request(worker_url() + path, headers={"authorization": f"Bearer {env('DELIVER_TOKEN')}", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def _worker_post(path: str, body: dict) -> dict:
    return http_post_json(worker_url() + path, body, headers={"Authorization": f"Bearer {env('DELIVER_TOKEN')}"})


# ---- 投稿（1回ずつ。http_post_json は 5xx で自動でやり直すので使わない：二重投稿を避ける）----
class PostError(Exception):
    def __init__(self, msg: str, retry: bool):
        super().__init__(msg)
        self.retry = retry


def _send(req: urllib.request.Request) -> dict:
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        # 429 と 5xx はやり直す価値がある。4xx（鍵・文面の問題）はやり直しても同じ
        raise PostError(f"HTTP {e.code}", retry=e.code == 429 or e.code >= 500) from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise PostError(type(e).__name__, retry=True) from None


def post_x(text: str) -> str:
    if "http" in text:
        raise PostError("X に URL", retry=False)
    keys = x_keys()
    req = urllib.request.Request(X_URL, data=json.dumps({"text": text}, ensure_ascii=False).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": UA,
                                          "Authorization": outbound._oauth1_header("POST", X_URL, keys)})
    out = _send(req)
    return str((out.get("data") or {}).get("id") or "")


def post_threads(text: str) -> str:
    token, user = env("THREADS_ACCESS_TOKEN"), env("THREADS_USER_ID")
    form = lambda d: urllib.parse.urlencode(d).encode("utf-8")
    hdr = {"Content-Type": "application/x-www-form-urlencoded", "User-Agent": UA}
    created = _send(urllib.request.Request(f"{THREADS}/{user}/threads", data=form({"media_type": "TEXT", "text": text, "access_token": token}),
                                           method="POST", headers=hdr))
    if not created.get("id"):
        raise PostError("作成の応答に id がない", retry=True)
    time.sleep(3)   # 作ってから公開するまで少し待つ（スレッズの案内どおり）
    done = _send(urllib.request.Request(f"{THREADS}/{user}/threads_publish", data=form({"creation_id": created["id"], "access_token": token}),
                                        method="POST", headers=hdr))
    return str(done.get("id") or "")


SENDERS = {"x": post_x, "threads": post_threads}


def post_once_retry(platform: str, text: str, wait: float = 20) -> dict:
    """投稿して、失敗したら1回だけやり直す。"""
    for attempt in range(2):
        try:
            return {"status": "posted", "id": SENDERS[platform](text)}
        except PostError as e:
            if attempt == 0 and e.retry:
                time.sleep(wait)
                continue
            return {"status": "failed", "error": str(e)}
        except Exception as e:   # 思わぬ失敗も知らせる（中身は出さない）
            if attempt == 0:
                time.sleep(wait)
                continue
            return {"status": "failed", "error": type(e).__name__}
    return {"status": "failed", "error": "unknown"}


# ---- 何を投稿するか ----
def tip_texts(index: int) -> dict:
    data = load_json(TIPS_PATH, {})
    tips = data["tips"]
    t = tips[index % len(tips)]
    src = data["sources"][t["source"]]
    return templates.sns_tip(t["text"], src["name"], src["url"])


def week_label(w: dict) -> str:
    f, t = w["from"], w["to"]
    return f"{int(f[5:7])}月{int(f[8:10])}日〜{int(t[5:7])}月{int(t[8:10])}日"


def items_of(plan: dict) -> list[dict]:
    items = [{"kind": q["kind"], "ref": q["ref"], "texts": q["texts"]} for q in plan.get("queue") or []]
    if plan.get("tip_due"):
        items.append({"kind": "tip", "ref": plan["tip_ref"], "texts": tip_texts(plan["tip_index"]), "tip_index": plan["tip_index"]})
    if plan.get("weekly_due"):
        w = plan["weekly"]
        items.append({"kind": "weekly", "ref": plan["week"], "texts": templates.sns_weekly(week_label(w), w["leaks"], w["money"])})
    return items


def run_item(it: dict, plan: dict, feats: dict, x_used: int) -> dict:
    texts = it["texts"]
    problems = templates.sns_check(texts)
    out = {"kind": it["kind"], "ref": it["ref"], "texts": texts}
    for p in ("x", "threads"):
        if not feats[p]:
            out[p] = {"status": "off"}
        elif not texts.get(p):
            out[p] = {"status": "none"}
        elif problems:
            out[p] = {"status": "lint", "error": "・".join(problems)[:150]}
        elif p == "x" and x_used >= int(plan.get("x_limit") or 0):
            out[p] = {"status": "cap"}
        elif not live(p):
            out[p] = {"status": "dry"}
        else:
            out[p] = post_once_retry(p, texts[p])
    return out


def run(plan: dict) -> list[dict]:
    feats = features()
    results = []
    x_used = int(plan.get("x_month") or 0)
    for it in items_of(plan):
        res = run_item(it, plan, feats, x_used)
        if res["x"]["status"] == "posted":
            x_used += 1
        _worker_post("/api/sns/result", res)
        results.append(res)
    return results


# ---- 見本（--preview）----
def latest_samples() -> list[tuple[str, dict]]:
    """前回の巡回の状態（state/incidents.json）から、照合を通った一番新しい事案で速報と見舞金の見本を作る。投稿も記録もしない。"""
    from .common import STATE
    from .run import company_of
    incs = load_json(STATE / "incidents.json", {})
    from .common import load_services
    services = load_services()
    out = []
    def recent(i):
        return i.get("flashed_at") or i.get("published") or ""
    cands = [i for i in incs.values() if (i.get("record") or {}).get("official_url") and i.get("service_id") in services]
    leak = next((i for i in sorted(cands, key=recent, reverse=True) if (i.get("record") or {}).get("leak_certainty")), None)
    if leak:
        out.append(("漏えいの速報", templates.sns_leak(company_of(leak, leak["record"], services), leak["record"])))
    money = next((i for i in sorted(cands, key=recent, reverse=True)
                  if isinstance(i["record"].get("amount_yen"), int) and not i["record"].get("money_pending")), None)
    if money:
        t = templates.sns_money(company_of(money, money["record"], services), money["record"])
        if t:
            out.append(("見舞金の公表", t))
    return out


def preview(plan: dict) -> str:
    parts = [("漏えい対策のコツ（次の分・" + f"{plan['tip_index'] % len(load_json(TIPS_PATH, {})['tips']) + 1}件目）", tip_texts(plan["tip_index"])),
             ("週のまとめ", templates.sns_weekly(week_label(plan["weekly"]), plan["weekly"]["leaks"], plan["weekly"]["money"]))]
    try:
        parts += latest_samples()
    except Exception as e:
        parts.append(("速報・見舞金の見本", {"x": f"（作れませんでした：{type(e).__name__}）", "threads": ""}))
    feats = features()
    head = (f"【みまチェ】SNS の試運転：文面の見本（投稿も記録もしていません）\n"
            f"X：{'投稿する' if feats['x'] and live('x') else ('止めています' if not feats['x'] else '試運転')}"
            f"／スレッズ：{'投稿する' if feats['threads'] and live('threads') else ('止めています' if not feats['threads'] else '試運転')}"
            f"／X の今月の投稿 {plan.get('x_month', 0)}件（上限 {plan.get('x_limit')}件）")
    body = []
    for name, t in parts:
        bad = templates.sns_check(t)
        body.append(f"◆ {name}" + (f"（点検で止まる：{'・'.join(bad)}）" if bad else "")
                    + f"\n■ X\n{t.get('x') or '（X には長すぎるため投稿しない）'}\n■ スレッズ\n{t.get('threads')}")
    return head + "\n\n" + "\n\n".join(body)


# ---- スレッズの鍵の延長 ----
def refresh_threads(out_path: str) -> bool:
    token = env("THREADS_ACCESS_TOKEN")
    if not token:
        print("スレッズの鍵がないため延長しません（試運転）")
        return True
    url = "https://graph.threads.net/refresh_access_token?" + urllib.parse.urlencode({"grant_type": "th_refresh_token", "access_token": token})
    try:
        out = _send(urllib.request.Request(url, headers={"User-Agent": UA}))
        new = out.get("access_token")
        if not new:
            raise PostError("応答に新しい鍵がない", retry=False)
    except PostError as e:
        _worker_post("/api/sns/alert", {"text": f"スレッズの鍵（60日で切れます）の延長に失敗しました（{e}）。期限が切れる前に、新しい鍵を scripts/secrets.ps1 で入れてください。"})
        print(f"スレッズの鍵の延長に失敗しました（{e}）")
        return False
    fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(new)
    days = int(out.get("expires_in") or 0) // 86400
    print(f"スレッズの鍵を延長しました（あと約{days}日）")
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--refresh-threads", metavar="OUT")
    a = ap.parse_args()
    if not env("DELIVER_TOKEN"):
        print("準備前のため実行しません（DELIVER_TOKEN がない）")
        return 0
    if a.refresh_threads:
        return 0 if refresh_threads(a.refresh_threads) else 1
    plan = _worker_get("/api/sns/plan")
    if a.preview:
        _worker_post("/api/notify-operator", {"text": preview(plan)[:4900]})
        print("見本を運営者の LINE に送りました（投稿も記録もしていません）")
        return 0
    results = run(plan)
    for r in results:   # ログには種類と結果だけ（文面は出さない）
        print(f"{r['kind']} {r['ref']}：X={r['x']['status']}／スレッズ={r['threads']['status']}")
    if not results:
        print("いま投稿するものはありません")
    return 1 if any("failed" in (r["x"]["status"], r["threads"]["status"]) for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
