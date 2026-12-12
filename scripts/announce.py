"""全員へのお知らせ（Actions の announce から実行）。いまは運営者の変更のお知らせだけ。

--execute を付けないときは文面を表示するだけ。付けたときも、DRY_RUN が "0" でなければ Worker は送らない。
同じお知らせは1回しか送らない（Worker が once_key で止める）。
"""
from __future__ import annotations

import argparse
import sys

from pipeline import templates
from pipeline.common import CONFIG, env, http_post_json, worker_url


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--template", choices=["operator_change"], required=True)
    ap.add_argument("--new-operator", required=True)
    ap.add_argument("--date", required=True)
    ap.add_argument("--execute", action="store_true")
    a = ap.parse_args(argv)
    text = templates.operator_change(a.new_operator, a.date, CONFIG["contact_email"])
    banned = templates.lint(text)
    print(text)
    print("----")
    if banned:
        print(f"禁止語があるため送りません：{banned}")
        return 1
    if not a.execute:
        print("確認だけです（送るときは execute をオンにしてもう一度実行）")
        return 0
    token = env("DELIVER_TOKEN")
    if not token:
        print("DELIVER_TOKEN がありません")
        return 1
    res = http_post_json(worker_url() + "/api/broadcast",
                         {"text": text, "audience": "all", "kind": "notice", "once_key": f"{a.template}:{a.new_operator}:{a.date}"},
                         headers={"Authorization": f"Bearer {token}"})
    print(res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
