"""③ 読み取り：公式ページから項目を読み取る（tracking-design.md 3.）。

- 項目の読み取りは上位モデル（claude-sonnet-5-5）だけ。同じページを指示の違う2回の読み取りにかけ、
  食い違ったときだけ3回目（判定役）を行う。照合は verify.py
- 各項目には根拠（ページの原文の短い引用）を付けさせる。引用がページに実在するかはコードで確かめ、
  なければその項目を空にする（verify.strip_unsupported）。分からない項目は「不明」（null）で、推測させない
- 固定の指示文（system）はプロンプトキャッシュに載せる
- 意味のある変化かどうかの判定は小さいモデル（claude-haiku-5-5）に、増えた行だけを送る
"""
from __future__ import annotations

import json

from . import ai

FIELDS = ["company", "service_names", "announced_at", "report_no", "affected_count", "leaked_items",
          "who_is_affected", "compensation", "application_required", "application_url", "deadline",
          "how_notified", "scam_warning", "steps", "needed"]

_S = {"type": ["string", "null"]}
_LIST = {"type": "array", "items": {"type": "string"}}
SCHEMA = {
    "type": "object",
    "properties": {
        "company": _S,
        "service_names": _LIST,
        "announced_at": _S,
        "report_no": _S,
        "affected_count": {"type": ["integer", "null"]},
        "leaked_items": _LIST,
        "who_is_affected": _S,
        "compensation": {"type": "object", "properties": {
            "status": {"type": "string", "enum": ["なし", "検討中", "あり", "不明"]},
            "amount_yen": {"type": ["integer", "null"]},
            "form": _S}, "required": ["status", "amount_yen", "form"], "additionalProperties": False},
        "application_required": {"type": ["boolean", "null"]},
        "application_url": _S,
        "deadline": _S,
        "how_notified": _S,
        "scam_warning": _S,
        "steps": _LIST,
        "needed": _LIST,
        "evidence": {"type": "object", "properties": {f: {"type": "string"} for f in FIELDS}, "required": FIELDS, "additionalProperties": False},
    },
    "required": FIELDS + ["evidence"],
    "additionalProperties": False,
}

SYSTEM = """あなたは、企業が自社サイトに出した「個人情報の漏えい」に関する公式発表から、事実だけを項目に写し取る係です。
推測・補足・言い換えによる情報の追加はしません。発表文に書かれていないことは null（配列は空）にします。分からないことは分からないままにします。

項目の決まり：
- company：発表した会社の名前（発表文の表記どおり）
- service_names：影響を受けたサービス・店舗・サイトの名前（発表文にあるものだけ）
- announced_at：この発表の日付（YYYY-MM-DD）。発表文に日付がなければ null
- report_no：第何報か（例「第2報」）。書かれていなければ null
- affected_count：漏えいした（または可能性がある）件数・人数の数字。「約」「最大」なども数字だけにする。範囲や複数の数字があれば最も大きい合計。書かれていなければ null
- leaked_items：漏えいした（可能性がある）情報の種類（例：氏名、住所、電話番号、メールアドレス、クレジットカード番号）
- who_is_affected：対象になる人の条件（発表文に沿って短く。例「2024年4月1日から6月30日に会員登録した方」）
- compensation：お詫びの金品・補償・返金・ポイント付与について
  - status：「あり」＝金額や品物・方法が発表されている／「検討中」＝検討中・追って知らせる等と書かれている／「なし」＝行わないと明記／「不明」＝触れていない
  - amount_yen：1人あたりの金額（例：QUOカード500円分なら500）。金額が書かれていなければ null
  - form：形態の原文どおりの短い表現（例「QUOカード500円分」「1,000ポイント」）
- application_required：受け取りに本人の申請が要るなら true、申請不要（会社から送る・自動で付与）と書かれていれば false、書かれていなければ null
- application_url：申請・受付のページの URL（発表文に書かれているものだけ）
- deadline：申請・受け取りの期限（YYYY-MM-DD）。書かれていなければ null
- how_notified：会社から対象者への連絡方法（例「対象のお客様にはメールでご連絡します」）
- scam_warning：会社をかたる不審なメール・電話などへの注意の呼びかけ（原文に沿って短く）。なければ null
- steps：申請の手順（発表文に沿って短く。なければ空）
- needed：申請に必要なもの（なければ空）

根拠（evidence）の決まり：
- evidence には、上の各項目について、その値の根拠になる発表文の一節を、一字一句そのまま（要約・言い換えなし）50字以内で入れます
- 値が null・空の項目は、evidence を空文字（""）にします
- 根拠を発表文から引けない値は書かないでください（値を null にする）

出力は指定の JSON だけです。"""

INSTRUCT_A = "次の公式発表を最初から順に読み、項目ごとに値と根拠を写し取ってください。"
INSTRUCT_B = ("次の公式発表から、まず金品・補償・対象者・期限・申請方法・件数・漏えいした情報について書かれた文を探し、"
              "その文だけを根拠に項目を埋めてください。文中にない情報は null にしてください。")

ARBITER = ("参考：別の2回の読み取り結果が食い違いました。発表文だけを根拠に、項目ごとに正しい値と根拠を写し取ってください。\n"
           "読み取りA: {a}\n読み取りB: {b}")

CHANGE_SYSTEM = """あなたは、企業の公式発表のページに追加された文を見て、利用者に知らせるべき変化かどうかを判定する係です。
判定は追加された文に書かれていることだけで行い、推測はしません。

kinds に入れる値：
- "compensation"：見舞金・補償・賠償・返金・ポイント付与の実施や金額が新たに書かれた
- "application"：申請の受付開始・申請方法・申請ページが新たに書かれた
- "deadline"：申請・受け取りの期限が書かれた、または変わった
- "eligibility"：対象となる人の条件が変わった、または訂正された
- "correction"：件数・漏えいした情報など、前の内容の訂正
- "scam"：会社をかたる不審なメール・電話への注意喚起
- "other"：それ以外（調査の進み具合、再発防止策、問い合わせ窓口の時間など）
meaningful は、kinds に "other" 以外が1つでもあれば true。出力は指定の JSON だけ。"""

CHANGE_SCHEMA = {
    "type": "object",
    "properties": {"meaningful": {"type": "boolean"},
                   "kinds": {"type": "array", "items": {"type": "string", "enum": [
                       "compensation", "application", "deadline", "eligibility", "correction", "scam", "other"]}}},
    "required": ["meaningful", "kinds"], "additionalProperties": False,
}

MAX_CHARS = 15000


def user_text(instruct: str, text: str, url: str, extra: str = "") -> str:
    return f"{instruct}\n{extra}\n公式発表（URL: {url}）:\n<<<\n{text[:MAX_CHARS]}\n>>>"


def request(instruct: str, text: str, url: str, extra: str = "") -> dict:
    """Batch API にも使えるリクエストの本体。"""
    return ai.build(ai.LARGE, SYSTEM, user_text(instruct, text, url, extra), max_tokens=3000, schema=SCHEMA)


def read_one(instruct: str, text: str, url: str, urgent: bool, call=ai.call, extra: str = "") -> dict:
    res = call(ai.LARGE, SYSTEM, user_text(instruct, text, url, extra), purpose="read", max_tokens=3000,
               schema=SCHEMA, urgent=urgent)
    return ai.json_of(res)


def read_twice(text: str, url: str, urgent: bool = False, call=ai.call) -> tuple[dict, dict]:
    return read_one(INSTRUCT_A, text, url, urgent, call), read_one(INSTRUCT_B, text, url, urgent, call)


def arbitrate(text: str, url: str, a: dict, b: dict, urgent: bool = False, call=ai.call) -> dict:
    extra = ARBITER.format(a=json.dumps(a, ensure_ascii=False), b=json.dumps(b, ensure_ascii=False))
    return read_one(INSTRUCT_A, text, url, urgent, call, extra)


def judge_change(added_lines: list[str], previous: dict, call=ai.call) -> dict:
    """増えた行だけを小さいモデルに見せて、知らせるべき変化かを判定する。"""
    prev = {k: previous.get(k) for k in ("compensation", "application_required", "deadline", "who_is_affected")}
    user = ("前回の読み取り（参考）：" + json.dumps(prev, ensure_ascii=False) +
            "\n追加された文：\n" + "\n".join(added_lines)[:6000])
    res = call(ai.SMALL, CHANGE_SYSTEM, user, purpose="change", max_tokens=200, schema=CHANGE_SCHEMA)
    return ai.json_of(res)
