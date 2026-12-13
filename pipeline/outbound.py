"""外への送信：LINE配信（Cloudflare Worker経由）とSNS投稿。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
import urllib.parse

from .common import env, http_post_json, log_event, worker_url


def dry_run() -> bool:
    """試運転かどうか。DRY_RUN を "0" にしたときだけ本番配信する（未設定は試運転）。"""
    return env("DRY_RUN", "1") != "0"


# ---- LINE（Worker経由。利用者IDはWorkerのデータベースにだけある）----

def deliver(incident_id: str, service_id: str, free_text: str, paid_text: str,
            kind: str = "alert", record: dict | None = None, **extra) -> dict:
    """extra：速報の big（登録していない人にも送る大きな事案か）・ask_text（使っているかを聞く文）・answer_text（答えへの返事）"""
    url = worker_url()
    token = env("DELIVER_TOKEN")
    if not url or not token:
        log_event("deliver_skipped", incident=incident_id, reason="DELIVER_TOKEN 未設定")
        return {"skipped": True}
    if dry_run() and not extra.get("silent"):   # silent（初期データの取り込み）は送らずに保存するだけなので試運転でも行う
        log_event("deliver_dry_run", incident=incident_id, service_id=service_id, message_kind=kind)
        return {"dry_run": True}
    res = http_post_json(url + "/api/deliver", {
        "incident_id": incident_id, "service_id": service_id, "kind": kind,
        "free_text": free_text, "paid_text": paid_text, "record": record or {}, **extra,
    }, headers={"Authorization": f"Bearer {token}"})
    log_event("delivered", incident=incident_id, service_id=service_id, message_kind=kind,
              free=res.get("free", 0), paid=res.get("paid", 0))
    return res


def notify_operator(text: str) -> None:
    url, token = worker_url(), env("DELIVER_TOKEN")
    # 試運転中も運営者への通知だけは届ける（next-batch.md 追加 D の6）。利用者への配信は止めたまま
    if url and token:
        http_post_json(url + "/api/notify-operator", {"text": text},
                       headers={"Authorization": f"Bearer {token}"})


# ---- SNS（X・スレッズ）の自動投稿：照合を通って配信した事案を Worker に預ける。投稿は sns-post（pipeline/sns_post.py）が行う ----

def queue_sns(kind: str, incident_id: str, texts: dict | None) -> None:
    """kind：leak（漏えいの速報）/ money（見舞金の公表）。試運転（DRY_RUN が 0 でない）や禁止語があるときは預けない。
    Worker は公開（launched_at）より前のものや、公開前に確かめた事案の速報を受け付けない。"""
    from . import templates
    url, token = worker_url(), env("DELIVER_TOKEN")
    if not texts or not url or not token or dry_run():
        log_event("sns_queue_skipped", incident=incident_id, sns_kind=kind)
        return
    problems = templates.sns_check(texts)
    if problems:
        log_event("sns_queue_blocked", incident=incident_id, sns_kind=kind, problems=problems)
        return
    res = http_post_json(url + "/api/sns/queue", {"kind": kind, "incident_id": incident_id, "texts": texts},
                         headers={"Authorization": f"Bearer {token}"})
    log_event("sns_queued", incident=incident_id, sns_kind=kind, queued=bool(res.get("queued")), reason=res.get("reason", ""))


# ---- X（URLなしの投稿だけ。1投稿約0.015ドル）----

def _oauth1_header(method: str, url: str, keys: dict) -> str:
    oauth = {
        "oauth_consumer_key": keys["ck"], "oauth_nonce": secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1", "oauth_timestamp": str(int(time.time())),
        "oauth_token": keys["at"], "oauth_version": "1.0",
    }
    q = lambda s: urllib.parse.quote(s, safe="")
    params = "&".join(f"{q(k)}={q(v)}" for k, v in sorted(oauth.items()))
    base = "&".join([method, q(url), q(params)])
    signing_key = f"{q(keys['cs'])}&{q(keys['as'])}"
    sig = base64.b64encode(hmac.new(signing_key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    oauth["oauth_signature"] = sig
    return "OAuth " + ", ".join(f'{q(k)}="{q(v)}"' for k, v in sorted(oauth.items()))


def post_x(text: str) -> None:
    keys = {"ck": env("X_API_KEY"), "cs": env("X_API_SECRET"),
            "at": env("X_ACCESS_TOKEN"), "as": env("X_ACCESS_SECRET")}
    if not all(keys.values()) or dry_run():
        log_event("x_skipped")
        return
    if "http" in text:
        raise ValueError("URL入りの投稿は料金が高いので送らない")
    url = "https://api.x.com/2/tweets"
    http_post_json(url, {"text": text[:280]}, headers={"Authorization": _oauth1_header("POST", url, keys)})
    log_event("x_posted")


# ---- Instagram（無料。画像は公開URLが必要なので GitHub Pages に置いたカードを使う）----

def post_instagram(image_url: str, caption: str) -> None:
    token, user = env("IG_ACCESS_TOKEN"), env("IG_USER_ID")
    if not token or not user or dry_run():
        log_event("instagram_skipped")
        return
    base = f"https://graph.facebook.com/v21.0/{user}"
    created = http_post_json(f"{base}/media", {"image_url": image_url, "caption": caption, "access_token": token})
    http_post_json(f"{base}/media_publish", {"creation_id": created["id"], "access_token": token})
    log_event("instagram_posted")
