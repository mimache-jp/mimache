"""D1 のバックアップ（Actions の backup・restore から使う）。

  python -m scripts.backup slot           … 今週の保存先の番号（0〜7。2024-01-01（月）からの週の数 % 8。8週分が順に上書きされる）
  python -m scripts.backup check FILE     … 書き出したファイルの利用者に結びつく表に、ユーザーID以外の個人情報らしきものがないか調べる
                                             （見つけたら止める。見つけた値そのものはログに出さない）
"""
from __future__ import annotations

import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from pipeline.common import CONFIG

SLOTS = 8
EPOCH_MONDAY = date(2024, 1, 1)   # 月曜日
JST = timezone(timedelta(hours=9))
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
CARD = re.compile(r"(?<!\d)(?:\d[ -]?){15,16}(?!\d)")
PHONE = re.compile(r"(?<!\d)0\d{1,4}-\d{1,4}-\d{3,4}(?!\d)|(?<!\d)0[789]0\d{8}(?!\d)")
# 公開している連絡先（お知らせの文面に入る）は個人情報ではない
ALLOWED_EMAILS = {CONFIG["contact_email"]}
# 公式発表・巡回の状態・運営者向けの記録など、利用者のデータではない表。企業の問い合わせ窓口のメールアドレスや電話番号が
# 公式発表の文として入るので、ここは調べない（利用者に結びつく表だけを調べる）
PUBLIC_TABLES = {"archive_pages", "incidents", "incident_evidence", "incident_services", "pipeline_state", "reviews",
                 "review_tokens", "sns_materials", "sns_posts", "operator_notices", "settings", "kpi_daily", "kpi_monthly",
                 "events_monthly", "usage_daily", "followup_sent", "stripe_events", "oauth_tokens", "cohorts",
                 "line_demographic", "cancel_reasons",
                 "outbox", "alert_leads"}   # alert_leads：Google アラートの見出しと URL。outbox：送る文面（ひな形と公式発表の窓口だけ。利用者のメールアドレスは持たない）
INSERT = re.compile(r'^INSERT INTO\s+"?([A-Za-z0-9_]+)"?', re.M)


def user_part(text: str) -> str:
    """書き出し（SQL）のうち、利用者に結びつく表の行だけを返す。INSERT 以外の行（表の定義など）は除く。"""
    keep = []
    for line in text.splitlines():
        m = INSERT.match(line)
        if m and m.group(1) not in PUBLIC_TABLES:
            keep.append(line)
    return "\n".join(keep)


def slot(d: date | None = None) -> int:
    d = d or datetime.now(JST).date()
    # ISO の週番号は年が変わると1に戻る（53週の年もある）ので、決まった月曜日からの週の数で数える
    return ((d - EPOCH_MONDAY).days // 7) % SLOTS


def find_personal(text: str) -> dict[str, int]:
    found = {}
    emails = [m for m in EMAIL.findall(text) if m not in ALLOWED_EMAILS]
    if emails:
        found["メールアドレス"] = len(emails)
    cards = CARD.findall(text)
    if cards:
        found["カード番号らしき数字"] = len(cards)
    phones = PHONE.findall(text)
    if phones:
        found["電話番号"] = len(phones)
    return found


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["slot"]:
        print(slot())
        return 0
    if argv[:1] == ["check"] and len(argv) == 2:
        found = find_personal(user_part(Path(argv[1]).read_text(encoding="utf-8", errors="replace")))
        if found:
            print("ユーザーID以外の個人情報らしきものがあります。保存を止めました：" + "、".join(f"{k} {v}件" for k, v in found.items()))
            return 1
        print("ユーザーID以外の個人情報は見つかりませんでした")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
