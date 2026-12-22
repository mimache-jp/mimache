"""配信文のひな形。AIに文章は書かせず、照合を通った項目を差し込むだけにする。

文面は弁護士の確認を受けたものに置き換える前提（ここは仮の文面）。
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date

from . import verify

NOT_GUARANTEED = "受け取れることを保証するものではありません。"
NO_JUDGE = "当アカウントは対象かどうかを判定せず、申請の代行もしません。"


def days_left(deadline: str | None, today: date) -> int | None:
    if not deadline:
        return None
    return (date.fromisoformat(deadline) - today).days


FREE_TEASER = "受け取り手順の案内と、期限7日前・前日のリマインドは、みまもりプランでお届けしています（無料版は毎日19時にまとめてお届け）。"


def public_amount(rec: dict) -> str | None:
    """会社が公表した1人あたりの額（公表額）。"""
    if rec.get("amount_text"):
        return rec["amount_text"][:80]
    if isinstance(rec.get("amount_yen"), int):
        return f"{rec['amount_yen']:,}円"
    return None


def free_alert(service_name: str, rec: dict, today: date, title: str | None = None) -> str:
    """無料版の見舞金・補償のお知らせ：公表額・期限・公式発表（受け取り手順の案内は、みまもりプラン）。見出しは1つ。"""
    lines = [title or f"【見舞金・補償の発表】{service_name}"]
    amt = public_amount(rec)
    if amt:
        lines.append(f"公表額（1人あたり・会社の発表）：{amt}")
    left = days_left(rec.get("deadline"), today)
    if rec.get("deadline"):
        lines.append(f"期限：{rec['deadline']}" + (f"（あと{left}日）" if left is not None and left >= 0 else ""))
    lines.append(f"対象かどうかや受け取り方は、公式発表でご確認ください。{NOT_GUARANTEED}")
    lines.append(f"公式発表：{rec['official_url']}")
    lines.append(FREE_TEASER)
    return "\n".join(lines)


def paid_guide(service_name: str, rec: dict, today: date, title: str | None = None) -> str:
    """みまもりプランの見舞金・補償のお知らせ（受け取りガイドつき）。見出しは1つ（title）。"""
    lines = [title or f"【受け取りガイド】{service_name}の見舞金"]
    amt = public_amount(rec)
    if amt:
        lines.append(f"公表額（1人あたり・会社の発表）：{amt}")
    for key, label in (("payout_method", "受け取り方"), ("payout_schedule", "予定の時期"),
                       ("user_action", "利用者がすること"), ("notify_method", "会社からの連絡")):
        if rec.get(key):
            lines.append(f"{label}（会社の発表）：{rec[key][:120]}")
    if rec.get("eligibility"):
        lines.append(f"会社が発表した対象条件：{rec['eligibility']}")
    steps = rec.get("steps") or []
    if steps:
        lines.append("手続き（会社の案内の要約）：")
        lines += [f"{i}. {s}" for i, s in enumerate(steps[:6], 1)]
    if rec.get("needed"):
        lines.append("必要なもの：" + "、".join(rec["needed"][:5]))
    if rec.get("application_url"):
        lines.append(f"申請ページ：{rec['application_url']}")
    left = days_left(rec.get("deadline"), today)
    if rec.get("deadline"):
        lines.append(f"期限：{rec['deadline']}" + (f"（あと{left}日）" if left is not None and left >= 0 else ""))
    else:
        lines.append("期限：公式発表をご確認ください")
    lines.append(f"対象かどうかは{service_name}の公式サイトでご確認ください。{NO_JUDGE}{NOT_GUARANTEED}")
    lines.append(f"出典：{rec['official_url']}（確認日：{today.isoformat()}）")
    return "\n".join(lines)


def leak_alert(service_name: str, rec: dict, paid: bool) -> str:
    """見舞金の発表がない漏えいのお知らせ（無料・有料とも）。事実と公式リンクだけを載せる。"""
    lines = [f"【お知らせ】{service_name}から、個人情報の漏えいに関する発表がありました。",
             "現時点で見舞金の発表はありません。",
             "不審なメールやSMSにご注意ください。パスワードの変更などは会社の案内に従ってください。",
             f"公式発表：{rec['official_url']}"]
    lines.append("見舞金や集団訴訟の募集が出たら、続報でお知らせします。" if paid
                 else "見舞金の発表が出たらお知らせします。")
    return "\n".join(lines)


def free_reminder(service_name: str, rec: dict, left: int) -> str:
    """無料版の期限前のお知らせ（1回だけ）。"""
    return (f"{service_name}の見舞金の期限が{rec['deadline']}です（あと{left}日）。\n"
            f"公式発表：{rec.get('application_url') or rec['official_url']}\n"
            "期限前のお知らせを毎回受け取れるのは、みまもりプランです。")


def safe_notice(service_name: str, official_url: str) -> str:
    return (f"【速報】{service_name}から、個人情報に関するお知らせが出ています。"
            f"内容は確認中のため、詳しくは公式発表をご確認ください。\n公式発表：{official_url}")


def correction(service_name: str, rec: dict, changed: list[str], today: date) -> str:
    names = {"amount_yen": "金額", "deadline": "期限", "application_url": "申請ページ",
             "has_compensation": "見舞金の有無", "application_required": "申請の要否"}
    what = "・".join(names.get(c, c) for c in changed)
    return (f"【訂正・続報】{service_name}の見舞金について、公式発表の{what}が更新されました。\n"
            + paid_guide(service_name, rec, today))


def reminder(service_name: str, rec: dict, left: int) -> str:
    return (f"{service_name}の見舞金の期限が{rec['deadline']}です（あと{left}日）。"
            f"手続きが済んだら「申請した」を押してください。\n申請ページ：{rec.get('application_url') or rec['official_url']}")


OWN_CORRECTION_WHAT = {"amount": "金額", "deadline": "期限", "link": "申請ページのリンク", "eligibility": "対象の条件", "content": "発表の内容"}


def own_correction(service_name: str, what: str, official_url: str) -> str:
    """運営者の誤りの訂正（scripts/correct.py から。その事案のサービスを登録している人だけに送る。docs/RUNBOOK.md）。"""
    return (f"【訂正】{service_name}について先日お送りしたお知らせの{OWN_CORRECTION_WHAT[what]}に誤りがありました。おわびして訂正します。\n"
            f"正しい内容は公式発表でご確認ください。\n公式発表：{official_url}")


def apology_correction(service_name: str, announced: str, report_no: int | None, amount_yen: int, amount_text: str, official_url: str) -> str:
    """おわびと訂正（誤った続報・訂正を送ってしまった人だけに1回。scripts/correct.py --ref から）。
    金額・発表日・公式URLは、照合済みの最新の公式発表（D1 の事案）からだけ入れる。"""
    m, d = int(announced[5:7]), int(announced[8:10])
    label = f"{m}月{d}日の第{report_no}報" if report_no else f"{m}月{d}日の発表"
    unit = "円相当" if "相当" in (amount_text or "") else "円"
    return (f"【おわびと訂正】{service_name}\n"
            f"先ほどお送りした{service_name}のお知らせに誤りがありました。おわびして訂正します。"
            f"最新の公式発表（{label}）では、見舞金は{amount_yen:,}{unit}とされています。"
            f"対象かどうかは、{service_name}の公式の案内で確かめられます。\n公式発表：{official_url}")


def x_post(service_name: str, rec: dict) -> str:
    """X用。URLを入れると1投稿の料金が上がるので入れない（導線はプロフィールに置く）。"""
    deadline = f" 期限 {rec['deadline']}" if rec.get("deadline") else ""
    return (f"【見舞金の発表】{service_name}{deadline}\n"
            f"詳しくは{service_name}の公式発表をご確認ください。対象かどうかは公式でのみ確認できます。\n"
            "登録したサービスの発表をLINEでお知らせ → プロフィールのリンクから #みまチェ")


def lint(*texts: str) -> list[str]:
    """配信前の最終点検。禁止語があれば配信しない（決まった注意書きの文は除いて調べる）。"""
    cleaned = [t.replace(NO_JUDGE, "").replace(NOT_GUARANTEED, "").replace(LAWSUIT_NOTE, "") for t in texts]
    return verify.banned_words_in(*cleaned) + message_banned(*cleaned)


# next-batch.md 追加 B の2：利用者に送る文面で使ってはいけない言葉（「取得する」などの「得する」は除く）
MESSAGE_BANNED = re.compile(r"もらえる|もらえます|稼げる|(?<![取獲習納])得する|[0-9０-９,，]*円ゲット|あなたは対象|見舞金が出るかも|出る可能性"
                            r"|損をします|今すぐ|急いで|見逃すと損")


def message_banned(*texts: str) -> list[str]:
    return sorted({m.group(0) for t in texts for m in MESSAGE_BANNED.finditer(t or "")})


# ---- 全員へのお知らせ（運営者の変更・サービス終了）。scripts/ から使う ----

def operator_change(new_operator: str, date: str, contact: str) -> str:
    """法人化・事業の引き継ぎのときに1回だけ送るお知らせ。"""
    return (f"【大切なお知らせ】{date}から、みまチェの運営者が「{new_operator}」に変わります。\n"
            "お知らせの内容・料金・お申し込み中のプランは、そのまま引き継がれます。"
            "登録いただいた情報は、これまでと同じ目的の範囲でだけ使います。\n"
            "引き継ぎを望まない場合は、メニューの「解約」からいつでも解約でき、「データ削除」と送ると登録の情報を削除します。\n"
            f"お問い合わせ：{contact}")


def jp_date(iso: str) -> str:
    y, m, d = (int(x) for x in iso.split("-"))
    return f"{y}年{m}月{d}日"


def shutdown_notice(end_date: str, free_stop: str, contact: str) -> str:
    """サービス終了の予告（終了日の30日以上前）。"""
    return (f"【大切なお知らせ】みまチェは {jp_date(end_date)} をもってサービスを終了します。\n"
            "本日から、新しいお申し込みと有料プランの自動更新を停止しました。これから料金が請求されることはありません。\n"
            f"・有料プランの方：お支払い済みの期間の終わりまで、これまでどおりお知らせを受け取れます。\n"
            f"・無料版の方：お知らせは {jp_date(free_stop)} まで続けます。\n"
            "・無料期間中の方：料金は請求されず、無料期間の終わりで終了します。\n"
            "登録の情報は、プライバシーポリシーに書いた期間のあとに削除します。すぐに削除したい場合は「データ削除」と送ってください。\n"
            f"これまでご利用いただき、ありがとうございました。お問い合わせ：{contact}")


def shutdown_eve(end_date: str, contact: str) -> str:
    """終了日の前日に送るお知らせ。"""
    return (f"【お知らせ】みまチェは明日 {jp_date(end_date)} でサービスを終了します。\n"
            "明日以降、お知らせは届かなくなります。料金が請求されることはありません。\n"
            "登録の情報は、プライバシーポリシーに書いた期間のあとに削除します。\n"
            f"これまでご利用いただき、ありがとうございました。お問い合わせ：{contact}")


def refund_done(contact: str) -> str:
    """続けられなくなって終了し、有料プランの未使用分を返金したときのお知らせ。"""
    return ("【大切なお知らせ】やむを得ない事情により、みまチェは本日でサービスを終了しました。\n"
            "有料プランの方には、お支払い済みのうち使わなかった分（年払いは翌月以降の月数分を月割り、月払いは残りの日数分を日割り）を、"
            "お支払いに使ったカードへ返金しました。カード会社によって、明細に反映されるまで日数がかかることがあります。\n"
            "これから料金が請求されることはありません。登録の情報は、プライバシーポリシーに書いた期間のあとに削除します。\n"
            f"ご迷惑をおかけし申し訳ありません。お問い合わせ：{contact}")


# ---- 追跡の設計（tracking-design.md 6.）の配信文 ----

FOLLOW_UP_PROMISE = "続報（見舞金・補償・申請期限など）が公式に発表されたらお知らせします。"


def count_text(n: int | None) -> str | None:
    if not n:
        return None
    if n >= 10000:
        return f"約{n / 10000:.1f}".rstrip("0").rstrip(".") + "万件"
    return f"{n:,}件"


def flash_facts(rec: dict) -> str:
    parts = []
    c = count_text(rec.get("affected_count"))
    if c:
        parts.append(f"公表件数：{c}")
    items = rec.get("leaked_items") or []
    if items:
        word = "流出" if rec.get("leak_word") == "流出" else "漏えい"
        parts.append(f"{word}した情報：" + "・".join(items[:3]) + ("など" if len(items) > 3 else ""))
    return f"（{'／'.join(parts)}）" if parts else ""


def cause_text(source_text: str) -> str:
    if "ランサム" in source_text:
        return "ランサムウェア被害により"
    if "不正アクセス" in source_text:
        return "不正アクセスにより"
    return ""


def vendor_cause(rec: dict) -> str:
    """委託先・外部サービス経由の漏えい（公式の説明どおり：外部サービスの名前は発表文の表記）。"""
    v = (rec.get("via_vendor") or "").strip()
    return f"利用していた外部サービス（{v[:30]}）への不正アクセスにより" if v else ""


def announced(rec: dict, cause: str) -> str:
    """「漏えいした」と「漏えいした可能性がある」を公式の言い方のまま分ける（可能性・不明のときは言い切らない）。"""
    cause = vendor_cause(rec) or cause
    word = "流出" if rec.get("leak_word") == "流出" else "漏えい"     # 公式発表が「流出」と書いていればその言い方
    if rec.get("leak_certainty") == "漏えい":
        return f"{cause}個人情報が{word}したと発表しました{flash_facts(rec)}"
    return f"{cause}個人情報が{word}した可能性があると発表しました{flash_facts(rec)}"


def pending_line(rec: dict) -> str:
    return ("\n" + verify.PENDING_NOTE) if rec.get("money_pending") else ""


def flash(company: str, rec: dict, cause: str = "") -> str:
    """A：新しい事案の速報（そのサービスを登録している人へ。質問はしない）。"""
    return (f"【漏えいの公式発表】{company}が、{announced(rec, cause)}。{pending_line(rec)}\n"
            f"{FOLLOW_UP_PROMISE}\n公式発表：{rec['official_url']}")


def flash_ask(company: str, service_name: str, rec: dict, cause: str = "") -> str:
    """A：登録していない人への速報（大きな事案だけ）。使っているかを聞く（対象者かどうかは聞かない）。"""
    return (f"【漏えいの公式発表】{company}が、{announced(rec, cause)}。\n"
            f"{service_name}を使っていますか（以前使っていましたか）？\n公式発表：{rec['official_url']}")


def answer_unsure(company: str, rec: dict) -> str:
    """「分からない」と答えた人への返事（続報は受け取る扱い）。"""
    return (f"対象かどうかは{company}からの案内でご確認ください。{FOLLOW_UP_PROMISE}\n"
            f"公式発表：{rec['official_url']}")


def answer_using(company: str, rec: dict) -> str:
    """「使っている／以前使っていた」と答えた人への返事（そのサービスを自動で登録したあと）。"""
    lines = [f"{FOLLOW_UP_PROMISE}対象になるかどうかは{company}からの案内でご確認ください。"]
    who = rec.get("who_is_affected")
    if who:
        lines.append(f"公式発表の対象の書き方：{who[:80]}")
    lines.append(f"公式発表：{rec['official_url']}")
    return "\n".join(lines)


def no_application(company: str) -> str:
    """C：申請が要らないと発表された事案に添える文。"""
    return (f"申請は不要で、{company}から個別に案内が届く予定です。\n"
            f"{company}をかたる不審なメール・電話に注意してください。")


FOLLOW_UP_TITLES = {
    "compensation": "見舞金・補償の発表",
    "application": "申請の受付・申請方法の発表",
    "eligibility": "対象者の条件の変更",
    "correction": "公式発表の訂正",
    "scam": "不審なメール・電話への注意の呼びかけ",
    "action": "利用者がすることの案内",
    "confirmed": "見舞金・補償の内容の確認",
    "retraction": "公式発表の訂正（撤回）",
}


def follow_up(company: str, service_name: str, rec: dict, condition: str, today: date, paid: bool) -> str:
    """B：続報（登録している人だけ。5つの条件のときだけ送る）。"""
    if condition == "confirmed":
        head = f"【続報】{service_name}：公式ページの見舞金・補償の内容を確認できました。"
        if rec.get("has_compensation"):
            return (paid_guide if paid else free_alert)(service_name, rec, today, title=head)
        return "\n".join([head, f"公式発表の内容：見舞金・補償は「{rec.get('compensation_status')}」です。", f"公式発表：{rec['official_url']}"])
    if condition == "retraction":
        return (f"【訂正】{service_name}：以前お知らせした発表について、{company}が訂正（撤回）を発表しました。\n"
                f"詳しくは公式発表をご確認ください。\n公式発表：{rec['official_url']}")
    head = f"【続報】{service_name}：{FOLLOW_UP_TITLES[condition]}がありました。"
    if condition in ("compensation", "application") and rec.get("has_compensation"):
        if rec.get("application_required") is False:
            amt = public_amount(rec)
            who = [f"会社が発表した対象条件：{rec['eligibility']}"] if paid and rec.get("eligibility") else []
            return "\n".join([head] + ([f"公表額（1人あたり・会社の発表）：{amt}"] if amt else []) + who + [no_application(company), f"公式発表：{rec['official_url']}"])
        return (paid_guide if paid else free_alert)(service_name, rec, today, title=head)
    lines = [head]
    if condition == "scam" and rec.get("scam_warning"):
        lines.append(f"公式発表の呼びかけ：{rec['scam_warning'][:100]}")
    if condition == "eligibility" and rec.get("who_is_affected"):
        lines.append(f"公式発表の対象の書き方：{rec['who_is_affected'][:100]}")
    if condition == "action" and rec.get("user_action"):
        lines.append(f"公式発表の案内：{rec['user_action'][:100]}")
        if rec.get("notify_method"):
            lines.append(f"会社からの連絡：{rec['notify_method'][:100]}")
    if rec.get("application_required") is False:
        lines.append(no_application(company))
    lines.append(f"詳しくは公式発表をご確認ください。{NO_JUDGE}")
    lines.append(f"公式発表：{rec['official_url']}")
    return "\n".join(lines)


AMOUNT_PENDING_LINE = "{company}が見舞金を用意すると発表しました。金額と受け取り方法は、準備ができ次第、対象者に連絡するとしています。"


def no_amount(company: str, service_name: str, rec: dict, today: date, paid: bool) -> str:
    """公式で見舞金・補償ありと確認したが、1人あたりの額がない（amount_state：未定／一律の額なし）。事実だけで、金額の欄は出さない。"""
    lines = [f"【続報】{service_name}：{FOLLOW_UP_TITLES['compensation']}がありました。"]
    if rec.get("amount_state") == "未定":
        lines.append(AMOUNT_PENDING_LINE.format(company=company))
    elif rec.get("compensation_text"):
        lines.append(f"補償の内容（会社の発表）：{rec['compensation_text'][:120]}")
    if paid and rec.get("eligibility"):
        lines.append(f"会社が発表した対象条件：{rec['eligibility'][:120]}")
    if paid and rec.get("user_action"):
        lines.append(f"手続き（会社の発表）：{rec['user_action'][:120]}")
    if rec.get("deadline"):
        left = days_left(rec["deadline"], today)
        lines.append(f"期限：{rec['deadline']}" + (f"（あと{left}日）" if left is not None and left >= 0 else ""))
    if rec.get("amount_state") == "未定":
        lines.append("金額が公式に発表されたら、あらためてお知らせします。")
    lines.append(f"対象かどうかや受け取り方は、公式発表でご確認ください。{NO_JUDGE if paid else ''}{NOT_GUARANTEED}")
    lines.append(f"公式発表：{rec['official_url']}")
    if not paid:
        lines.append(FREE_TEASER)
    return "\n".join(lines)


LAWSUIT_NOTE = ("※表は弁護団の公式ページの記載です。請求額は弁護団が会社に求める額で、受け取れる額ではありません。"
                "参加するかどうか、費用、敗訴したときの負担は、弁護団にご確認ください。"
                "みまチェは弁護団と関係がなく、参加をおすすめするものではありません。")


def lawsuit(company: str, group: str, url: str, terms: list[dict] | None = None) -> str:
    """集団訴訟・原告募集（next-batch.md 追加 A の10。有料プランの人だけ）。事実と公式ページだけ。参加を勧めない・判断しない。
    terms：弁護団の公式ページの引用で確かめた条件（confirm.lawsuit_terms）。あれば表にし、小さな注意書きを添える。"""
    head = f"【お知らせ】{company}の件で、{group}が原告の募集を公表しています（公式ページ）。"
    if not terms:
        return f"{head}\n公式ページ：{url}"
    rows = "\n".join(f"・{r['label']}：{r['value']}" for r in terms)
    return f"{head}\n――――――――\n{rows}\n――――――――\n{LAWSUIT_NOTE}\n公式ページ：{url}"


def press_reported(company: str, url: str) -> str:
    """運営者の確認が24時間ない「金額あり」の事案に、1回だけ送る金額なしの案内（金額・手続きは書かない）。"""
    return (f"{company}が見舞金・補償について発表したと報じられています。金額や手続きは公式サイトでご確認ください。\n"
            f"公式サイト：{url}")


# ---- SNS（X・スレッズ）の自動投稿。pipeline/sns_post.py が使う。AI は使わず、照合を通った項目を差し込むだけ ----
# X は本文に URL を入れない（URL 付きの投稿は料金が高い）。代わりにプロフィールの LINE へ案内する。スレッズは出典の URL を付ける
SNS_X_FOOTER = "くわしくはプロフィールのLINEから"
SNS_X_LIMIT = 280            # X の数え方（全角は2、URL は23）での上限
SNS_THREADS_LIMIT = 500


def x_weight(text: str) -> int:
    """X の文字数の数え方（全角は2、URL は23）。280 以下で投稿できる。"""
    n = 0
    for part in text.replace("\n", " \n ").split(" "):
        if part.startswith("https://") or part.startswith("http://"):
            n += 23
        else:
            n += sum(1 if ord(c) < 0x1100 else 2 for c in part)
        n += 1
    return n - 1


def hashtag(name: str) -> str:
    """会社名をハッシュタグにする（X で切れる記号・空白・かっこを除く）。2文字未満なら空。"""
    t = re.sub(r"[（(][^）)]*[）)]", "", unicodedata.normalize("NFKC", name or ""))
    t = re.sub(r"(株式会社|有限会社|合同会社)", "", t)
    t = re.sub(r"[^0-9A-Za-z_ぁ-んァ-ヶー一-龥々]", "", t)
    return f"#{t}" if len(t) >= 2 else ""


def _sns_pair(body_variants: list[str], url: str | None, tags: list[str] | None = None) -> dict:
    """X 用（URL なし・ハッシュタグとプロフィールへの案内つき）とスレッズ用（出典の URL つき）。
    X に収まらないときは、案内 → ハッシュタグの順に外し、短い言い方を順に試す。ハッシュタグは検索から見つけてもらうため"""
    x = ""
    tag_line = " ".join(t for t in (tags or []) if t)
    for b in body_variants:
        tries = ([f"{b}\n{tag_line}\n{SNS_X_FOOTER}", f"{b}\n{tag_line}"] if tag_line else []) + [f"{b}\n{SNS_X_FOOTER}", b]
        for t in tries:
            if x_weight(t) <= SNS_X_LIMIT:
                x = t
                break
        if x:
            break
    threads = f"{body_variants[0]}\n公式発表：{url}" if url else body_variants[0]
    return {"x": x, "threads": threads[:SNS_THREADS_LIMIT]}


def sns_leak(company: str, rec: dict, cause: str = "") -> dict:
    """漏えいの速報（公式発表の言い方のまま：件数・漏えいした情報・「可能性」の段階）。X に収まらなければ原因、次に件数などを省く。"""
    full = f"【漏えいの公式発表】{company}が、{announced(rec, cause)}。"
    no_cause = f"【漏えいの公式発表】{company}が、{announced({**rec, 'via_vendor': ''}, '')}。"
    word = "流出" if rec.get("leak_word") == "流出" else "漏えい"
    stage = "した" if rec.get("leak_certainty") == "漏えい" else "した可能性がある"
    short = f"【漏えいの公式発表】{company}が、個人情報が{word}{stage}と発表しました。"
    return _sns_pair([full, no_cause, short], rec.get("official_url"), ["#情報漏えい", hashtag(company)])


def sns_money(company: str, rec: dict) -> dict | None:
    """見舞金の公表（額が確かめられたときだけ。1事案1回）。額は会社が公表した言い方のまま。"""
    a = public_amount(rec)
    if not a or rec.get("money_pending"):
        return None
    what = f"見舞金{a}を公表しました" if a.endswith("円") else f"見舞金（{a}）を公表しました"
    body = f"【見舞金の公式発表】{company}が、{what}。対象かどうかや手続きは、{company}の公式の案内で確認できます。"
    return _sns_pair([body, f"【見舞金の公式発表】{company}が、{what}。"], rec.get("official_url"), ["#見舞金", hashtag(company)])


def sns_tip(text: str, source_name: str, source_url: str) -> dict:
    """漏えい対策のコツ（data/sns_tips.json の文例。出典の機関名を添える。X には URL を付けない）。"""
    body = f"【漏えい対策のコツ】{text}"
    x = f"{body}（出典：{source_name}）"
    if x_weight(x) > SNS_X_LIMIT:
        x = body if x_weight(body) <= SNS_X_LIMIT else ""
    return {"x": x, "threads": f"{body}\n出典：{source_name} {source_url}"[:SNS_THREADS_LIMIT]}


def sns_weekly(week_label: str, leaks: int, money: int) -> dict:
    """週のまとめ（日曜の夜）。件数だけ（会社の名前・評価・順位は書かない）。"""
    body = f"【今週の公式発表】{week_label}に公表された個人情報の漏えいは{leaks}件、見舞金の発表は{money}件でした。"
    return _sns_pair([body], None, ["#情報漏えい", "#見舞金"])


def sns_check(texts: dict) -> list[str]:
    """投稿の前の点検：禁止語・X の文字数・X に URL がないこと。"""
    problems = [f"禁止語：{w}" for w in lint(*texts.values())]
    x = texts.get("x") or ""
    if x and x_weight(x) > SNS_X_LIMIT:
        problems.append("X の文字数")
    if "http" in x:
        problems.append("X に URL")
    if len(texts.get("threads") or "") > SNS_THREADS_LIMIT:
        problems.append("スレッズの文字数")
    return problems
