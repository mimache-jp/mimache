"""配信文のひな形。AIに文章は書かせず、照合を通った項目を差し込むだけにする。

文面は弁護士の確認を受けたものに置き換える前提（ここは仮の文面）。
"""
from __future__ import annotations

from datetime import date

from . import verify

NOT_GUARANTEED = "受け取れることを保証するものではありません。"
NO_JUDGE = "当アカウントは対象かどうかを判定せず、申請の代行もしません。"


def days_left(deadline: str | None, today: date) -> int | None:
    if not deadline:
        return None
    return (date.fromisoformat(deadline) - today).days


def free_alert(service_name: str, rec: dict, today: date) -> str:
    """無料・有料共通の速報（中身は公式発表へ）。"""
    lines = [f"【速報】{service_name}で見舞金の発表がありました。",
             f"公式発表：{rec['official_url']}"]
    left = days_left(rec.get("deadline"), today)
    teaser = "金額・条件・手順をまとめた受け取りガイドは、みまもりプランでお届けしています。"
    if left is not None and left >= 0:
        teaser = f"期限まであと{left}日です。" + teaser
    lines.append(teaser)
    return "\n".join(lines)


def paid_guide(service_name: str, rec: dict, today: date) -> str:
    lines = [f"【受け取りガイド】{service_name}の見舞金"]
    if rec.get("amount_text"):
        lines.append(f"内容：{rec['amount_text']}")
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


def x_post(service_name: str, rec: dict) -> str:
    """X用。URLを入れると1投稿の料金が上がるので入れない（導線はプロフィールに置く）。"""
    deadline = f" 期限 {rec['deadline']}" if rec.get("deadline") else ""
    return (f"【見舞金の発表】{service_name}{deadline}\n"
            f"詳しくは{service_name}の公式発表をご確認ください。対象かどうかは公式でのみ確認できます。\n"
            "登録したサービスの発表をLINEでお知らせ → プロフィールのリンクから #みまチェ")


def lint(*texts: str) -> list[str]:
    """配信前の最終点検。禁止語があれば配信しない（決まった注意書きの文は除いて調べる）。"""
    cleaned = [t.replace(NO_JUDGE, "").replace(NOT_GUARANTEED, "") for t in texts]
    return verify.banned_words_in(*cleaned)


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
            "登録の情報は、プライバシーポリシーに書いた期間のあとに削除します。今すぐ削除したい場合は「データ削除」と送ってください。\n"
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
