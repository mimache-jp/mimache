"""③ 読み取り：公式ページから項目を読み取る（tracking-design.md 3.・next-batch.md 追加 D の3・4）。

- 項目の読み取りは標準モデル（claude-sonnet-5-5）で1回。各項目に根拠（ページの原文の短い引用）を付けさせ、
  引用がページに実在するか・数字が引用の中にあるかはコードで確かめる（verify.strip_unsupported）
- お金に関わる項目（金額・申請の要否・期限）は、小さいモデル（claude-haiku-5-5）の2回目の読み取りと一致したときだけ使う
  （verify.judge）。一致しなければ「公式ページでご確認ください（確認中）」として送り、あとで自動で読み直す
- 追跡中の事案は、変わった部分だけを読み直す（read_diff）
- 固定の指示文（system）はプロンプトキャッシュに載せる
"""
from __future__ import annotations

import json
import unicodedata

from . import ai

FIELDS = ["company", "service_names", "announced_at", "report_no", "affected_count", "leaked_items", "leak_certainty",
          "who_is_affected", "compensation", "application_required", "application_url", "deadline",
          "payout_method", "user_action", "notify_method", "payout_schedule",
          "how_notified", "scam_warning", "steps", "needed", "via_vendor", "affected_companies", "is_vendor", "retracted"]
# 根拠を付けない項目（判定の印）
NO_EVIDENCE = ["is_vendor", "retracted"]
EVIDENCE_FIELDS = [f for f in FIELDS if f not in NO_EVIDENCE]

_S = {"type": ["string", "null"]}
_T = {"type": "string"}            # 空文字＝書かれていない（null を許す項目は API の制限で16個まで）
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
        "leak_certainty": {"type": "string", "enum": ["漏えい", "可能性", "不明"]},
        "who_is_affected": _S,
        "compensation": {"type": "object", "properties": {
            "status": {"type": "string", "enum": ["なし", "検討中", "あり", "不明"]},
            "amount_yen": {"type": ["integer", "null"]},
            "form": _S}, "required": ["status", "amount_yen", "form"], "additionalProperties": False},
        "application_required": {"type": ["boolean", "null"]},
        "application_url": _S,
        "deadline": _S,
        "payout_method": _T,
        "user_action": _T,
        "notify_method": _T,
        "payout_schedule": _T,
        "how_notified": _S,
        "scam_warning": _S,
        "steps": _LIST,
        "needed": _LIST,
        "via_vendor": _T,
        "affected_companies": _LIST,
        "is_vendor": {"type": "boolean"},
        "retracted": {"type": "boolean"},
        "evidence": {"type": "object", "properties": {f: {"type": "string"} for f in EVIDENCE_FIELDS},
                     "required": EVIDENCE_FIELDS, "additionalProperties": False},
    },
    "required": FIELDS + ["evidence"],
    "additionalProperties": False,
}

SYSTEM = """あなたは、企業が自社サイトに出した「個人情報の漏えい」に関する公式発表から、事実だけを項目に写し取る係です。
推測・補足・言い換えによる情報の追加はしません。発表文に書かれていないことは null（文字の項目は空文字、配列は空）にします。分からないことは分からないままにします。

項目の決まり：
- company：発表した会社の名前（発表文の表記どおり）
- service_names：影響を受けたサービス・ブランド・店舗・サイトの名前（発表文にあるものだけ）
- announced_at：この発表の日付（YYYY-MM-DD）。発表文に日付がなければ null
- report_no：第何報か（例「第2報」）。書かれていなければ null
- affected_count：漏えいした（または可能性がある）件数・人数の数字。「約」「最大」なども数字だけにする。範囲や複数の数字があれば最も大きい合計。書かれていなければ null
- leaked_items：漏えいした（可能性がある）情報の種類（例：氏名、住所、電話番号、メールアドレス、クレジットカード番号）
- leak_certainty：漏えいが確認されたと書かれていれば「漏えい」、「漏えいした可能性」「おそれ」と書かれていれば「可能性」、どちらとも読めなければ「不明」
- who_is_affected：対象になる人の条件（発表文に沿って短く。例「2024年4月1日から6月30日に会員登録した方」）
- compensation：お詫びの金品・補償・返金・ポイント付与について
  - status：「あり」＝金額や品物・方法が発表されている／「検討中」＝検討中・追って知らせる等と書かれている／「なし」＝行わないと明記／「不明」＝触れていない
  - amount_yen：1人あたりの金額（例：QUOカード500円分なら500）。一律分と特別分など複数の区分があれば一律分。金額が書かれていなければ null
  - form：形態の原文どおりの短い表現（例「QUOカード500円分」「1,000ポイント」）
- application_required：受け取りに本人の申請が要るなら true、申請不要（会社から送る・自動で付与）と書かれていれば false、書かれていなければ null
- application_url：申請・受付のページの URL（発表文に書かれているものだけ）
- deadline：申請・受け取りの期限（YYYY-MM-DD）。書かれていなければ null
- payout_method：受け取り方（現金・振込、ポイント、電子マネー、QUOカード等の郵送など。発表文の表現どおり）
- user_action：利用者がすること（申請が必要、住所・メールの登録や更新が必要、何もしなくてよい、など。発表文に沿って短く）
- notify_method：会社からの連絡の手段（メール・郵送・アプリ内など）と、発表文が示す本物の見分け方（例：メールにURLを載せない）
- payout_schedule：支払い・発送の予定時期（発表文の表現どおり）
- how_notified：会社から対象者への連絡方法（例「対象のお客様にはメールでご連絡します」）
- scam_warning：会社をかたる不審なメール・電話などへの注意の呼びかけ（原文に沿って短く）。なければ null
- steps：申請の手順（発表文に沿って短く。なければ空）
- needed：申請に必要なもの（なければ空）
- via_vendor：漏えいが、この会社が利用していた外部サービス・委託先への不正アクセス等によるものなら、その外部サービス・委託先の名前（発表文の表記どおり）。なければ空文字
- affected_companies：この会社が外部サービス・委託先で、その利用企業（影響先）の名前が書かれていれば、その名前（なければ空）
- is_vendor：発表した会社が、他社から委託を受けたり他社にサービスを提供したりしていて、漏えいしたのが主にその利用企業の顧客の情報なら true
- retracted：前の発表が誤りだった・漏えいはなかったと訂正・撤回している発表なら true

根拠（evidence）の決まり：
- evidence には、上の各項目について、その値の根拠になる発表文の一節を、一字一句そのまま（要約・言い換えなし）50字以内で入れます
- 値が null・空の項目は、evidence を空文字（""）にします
- 根拠を発表文から引けない値は書かないでください（値を null にする）

出力は指定の JSON だけです。"""

INSTRUCT = "次の公式発表を最初から順に読み、項目ごとに値と根拠を写し取ってください。"
INSTRUCT_DIFF = ("次は、前に読んだ公式発表のページに新しく加わった文です。この文に書かれていることだけを項目に写し取ってください。"
                 "この文にない項目は null（文字の項目は空文字、配列は空）にしてください。")
# 以前の名前（Batch の読み直しで使う）
INSTRUCT_A = INSTRUCT
INSTRUCT_B = INSTRUCT

# 2回目の読み取り（小さいモデル）：お金に関わる項目だけ
CHECK_SYSTEM = """あなたは、企業の公式発表から、お詫び・見舞金・補償について書かれていることだけを写し取る係です。推測はしません。
- status：金品・補償の実施や金額・品物が書かれていれば「あり」、検討中・追って知らせるなら「検討中」、行わないと明記なら「なし」、触れていなければ「不明」
- amount_yen：1人あたりの金額の数字（一律分と特別分などがあれば一律分）。書かれていなければ null
- application_required：受け取りに本人の申請が要るなら true、申請不要なら false、書かれていなければ null
- deadline：申請・受け取りの期限（YYYY-MM-DD）。書かれていなければ null
出力は指定の JSON だけです。"""
CHECK_SCHEMA = {
    "type": "object",
    "properties": {"status": {"type": "string", "enum": ["なし", "検討中", "あり", "不明"]},
                   "amount_yen": {"type": ["integer", "null"]},
                   "application_required": {"type": ["boolean", "null"]},
                   "deadline": {"type": ["string", "null"]}},
    "required": ["status", "amount_yen", "application_required", "deadline"], "additionalProperties": False,
}

CHANGE_SYSTEM = """あなたは、企業の公式発表のページに追加された文を見て、利用者に知らせるべき変化かどうかを判定する係です。
判定は追加された文に書かれていることだけで行い、推測はしません。

kinds に入れる値：
- "compensation"：見舞金・補償・賠償・返金・ポイント付与の実施や金額が新たに書かれた
- "application"：申請の受付開始・申請方法・申請ページが新たに書かれた
- "action"：利用者がすること（住所・メールの登録や更新など）が新たに書かれた
- "deadline"：申請・受け取りの期限が書かれた、または変わった
- "eligibility"：対象となる人の条件が変わった、または訂正された
- "correction"：件数・漏えいした情報など、前の内容の訂正
- "retraction"：前の発表が誤りだった・漏えいはなかったという撤回
- "scam"：会社をかたる不審なメール・電話への注意喚起
- "other"：それ以外（調査の進み具合、再発防止策、問い合わせ窓口の時間など）
meaningful は、kinds に "other" 以外が1つでもあれば true。出力は指定の JSON だけ。"""

CHANGE_SCHEMA = {
    "type": "object",
    "properties": {"meaningful": {"type": "boolean"},
                   "kinds": {"type": "array", "items": {"type": "string", "enum": [
                       "compensation", "application", "action", "deadline", "eligibility", "correction", "retraction",
                       "scam", "other"]}}},
    "required": ["meaningful", "kinds"], "additionalProperties": False,
}

MAX_CHARS = 9000
# お金に関わる言葉。これがない発表は、小さいモデルで読む（標準モデルの約3分の1の費用）。ある発表は標準モデルで読み、小さいモデルの2回目と照らす
MONEY_WORDS = ("見舞", "補償", "賠償", "返金", "円", "ポイント", "QUO", "クオ", "商品券", "ギフト", "お詫びの品", "おわびの品",
               "金券", "クーポン", "割引", "減額", "無料")
LEAK_HINTS = ("漏えい", "漏洩", "流出", "不正アクセス", "不正ログイン", "ランサム", "サイバー攻撃", "情報漏れ", "閲覧可能", "お詫び", "おわび")


def trim(text: str) -> str:
    """サイトのメニューなど本文の前の部分を落とし、上限の長さにする（読む量を減らして費用を抑える）。
    漏えい・お詫びの語が最初に出るところの少し前から読む。見つからなければ先頭から。"""
    t = text or ""
    hits = [t.find(w) for w in LEAK_HINTS if w in t]
    start = max(0, min(hits) - 400) if hits else 0
    return t[start:start + MAX_CHARS]


def has_money(text: str) -> bool:
    t = unicodedata.normalize("NFKC", text or "")
    return any(w in t for w in MONEY_WORDS)


def user_text(instruct: str, text: str, url: str, extra: str = "") -> str:
    return f"{instruct}\n{extra}\n公式発表（URL: {url}）:\n<<<\n{trim(text)}\n>>>"


def request(instruct: str, text: str, url: str, extra: str = "") -> dict:
    """Batch API にも使えるリクエストの本体。"""
    return ai.build(ai.LARGE, SYSTEM, user_text(instruct, text, url, extra), max_tokens=3000, schema=SCHEMA)


def read_one(instruct: str, text: str, url: str, urgent: bool = False, call=ai.call, extra: str = "") -> dict:
    # お金の言葉がない発表は小さいモデルで読む（金額・補償は「なし／不明」になり、送る判断は verify が決める）
    model = ai.LARGE if has_money(text) else ai.SMALL
    res = call(model, SYSTEM, user_text(instruct, text, url, extra), purpose="read" if model == ai.LARGE else "read_small",
               max_tokens=3000, schema=SCHEMA, urgent=urgent)
    return ai.json_of(res)


def read(text: str, url: str, call=ai.call) -> dict:
    """新しい事案：標準モデルで1回読む。"""
    return read_one(INSTRUCT, text, url, call=call)


def read_diff(added: list[str], url: str, call=ai.call) -> dict:
    """追跡中の事案：変わった部分だけを読む（根拠はページ全体と照らす）。"""
    return read_one(INSTRUCT_DIFF, "\n".join(added), url, call=call)


def check(text: str, url: str, call=ai.call) -> dict:
    """お金に関わる項目の2回目の読み取り（小さいモデル）。"""
    res = call(ai.SMALL, CHECK_SYSTEM, user_text("次の公式発表を読んでください。", text, url), purpose="check",
               max_tokens=200, schema=CHECK_SCHEMA)
    return ai.json_of(res)


def judge_change(added_lines: list[str], previous: dict, call=ai.call) -> dict:
    """増えた行だけを小さいモデルに見せて、知らせるべき変化かを判定する。"""
    prev = {k: previous.get(k) for k in ("compensation", "application_required", "deadline", "who_is_affected")}
    user = ("前回の読み取り（参考）：" + json.dumps(prev, ensure_ascii=False) +
            "\n追加された文：\n" + "\n".join(added_lines)[:6000])
    res = call(ai.SMALL, CHANGE_SYSTEM, user, purpose="change", max_tokens=200, schema=CHANGE_SCHEMA)
    return ai.json_of(res)
