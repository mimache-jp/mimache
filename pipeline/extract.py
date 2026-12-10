"""公式ページからの項目の読み取り（Claude API）。

同じページを、指示文の違う2回の読み取りにかける。食い違ったときだけ
3回目（判定役）を上位のモデルで行う。
"""
from __future__ import annotations

import json
import re

from .common import env, http_post_json

API = "https://api.anthropic.com/v1/messages"

SCHEMA = """{
 "has_compensation": true/false（見舞金・補償・返金・ポイント付与などがあるか）,
 "amount_yen": 整数または null（1人あたりの金額。QUOカード500円分なら500。金額がなければ null）,
 "amount_text": "金額や形式の原文どおりの短い表現" または null,
 "deadline": "YYYY-MM-DD" または null（申請や受け取りの期限）,
 "application_required": true/false/null（本人の申請が必要か）,
 "application_url": "公式の申請ページのURL" または null,
 "eligibility": "対象者の条件を原文に沿って短く" または null,
 "steps": ["手続きの手順を原文に沿って短く", ...],
 "needed": ["申請に必要なもの", ...],
 "quotes": {"amount_text": "根拠の原文（そのまま抜き出す）", "deadline": "根拠の原文", "eligibility": "根拠の原文"}
}"""

PROMPT_A = """あなたは公式発表から事実だけを抜き出す係です。推測や補足はしません。
次の発表文から、下の形式のJSONだけを出力してください。書かれていない項目は null か空の配列にします。
quotes には、各項目の根拠になる原文を一字一句そのまま入れてください（要約しない）。
形式:
{schema}

発表文（URL: {url}）:
<<<
{text}
>>>"""

PROMPT_B = """以下は企業の公式なお知らせです。まず、お詫びの品・金額・対象者・期限・申請方法について書かれた文を探し、
その文だけを根拠に、指定のJSONを作ってください。文中にない情報は入れず null にしてください。
quotes は根拠の文をそのまま写してください。出力はJSONのみ。

JSONの形式:
{schema}

お知らせ（{url}）:
---
{text}
---"""


def _call(model: str, prompt: str) -> dict:
    key = env("ANTHROPIC_API_KEY")
    if not key:
        raise RuntimeError("ANTHROPIC_API_KEY が設定されていません")
    res = http_post_json(API, {
        "model": model,
        "max_tokens": 1500,
        "temperature": 0,
        "messages": [{"role": "user", "content": prompt}],
    }, headers={"x-api-key": key, "anthropic-version": "2023-06-01"})
    text = "".join(b.get("text", "") for b in res.get("content", []) if b.get("type") == "text")
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("JSONが返らなかった")
    return json.loads(m.group(0))


def read_twice(text: str, url: str) -> tuple[dict, dict]:
    text = text[:15000]
    model = env("MODEL_FAST", "claude-haiku-4-5")
    a = _call(model, PROMPT_A.format(schema=SCHEMA, url=url, text=text))
    b = _call(env("MODEL_SECOND", model), PROMPT_B.format(schema=SCHEMA, url=url, text=text))
    return a, b


def arbitrate(text: str, url: str, a: dict, b: dict) -> dict:
    prompt = (PROMPT_A.format(schema=SCHEMA, url=url, text=text[:15000]) +
              "\n\n参考：別の2回の読み取り結果が食い違いました。原文だけを根拠に正しい方を判断してください。\n"
              f"A: {json.dumps(a, ensure_ascii=False)}\nB: {json.dumps(b, ensure_ascii=False)}")
    return _call(env("MODEL_ARBITER", "claude-sonnet-5-5"), prompt)
