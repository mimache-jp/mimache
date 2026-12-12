# みまチェ 資産台帳（移管・売却のときに使う）

このリポジトリは公開です。**鍵の値・パスワード・ログイン用メールアドレスはここに書きません。**
ログイン用メールアドレスと2段階認証の控えは、手元の非公開のメモ（パスワード管理アプリ）に置きます。
この表の「ログイン」欄には、どの控えを見ればよいかだけを書きます。

## 使っているサービス

| サービス | 何に使うか | 管理画面 | ログイン | 鍵（どこに入っているか） | 移管のときの手続き |
| --- | --- | --- | --- | --- | --- |
| GitHub | コード・自動実行（Actions）・鍵の保管（Secrets） | https://github.com/mimache-jp/mimache | 非公開の控え「GitHub」 | GH_DISPATCH_TOKEN（GitHub Secrets と Worker） | リポジトリの Transfer（Settings → General）。Secrets は引き継がれないので、新しい持ち主が scripts/secrets.ps1 で入れ直す |
| Cloudflare | Worker・D1（利用者データ）・R2（バックアップ） | https://dash.cloudflare.com/ | 非公開の控え「Cloudflare」 | CLOUDFLARE_API_TOKEN（GitHub Secrets） | アカウントにメンバーを招待して Super Administrator を渡す、またはアカウントごと引き継ぐ。D1 の ID が変わるときは config/public.json を直す |
| LINE公式アカウント | 友だち・配信 | https://manager.line.biz/ | 非公開の控え「LINE ビジネスID」 | — | 管理者の権限を新しい持ち主に付け、元の管理者を外す。料金プランの支払い方法も変える |
| LINE Developers | Messaging API・LINEログイン（LIFF） | https://developers.line.biz/console/ | 非公開の控え「LINE ビジネスID」 | LINE_CHANNEL_SECRET・LINE_CHANNEL_TOKEN・LINE_LOGIN_CHANNEL_ID（GitHub Secrets と Worker） | プロバイダーに新しい持ち主を Admin で追加。チャネルの移管は LINE への申請が要る場合がある（事前に問い合わせ） |
| Stripe | 有料プランの決済 | https://dashboard.stripe.com/ | 非公開の控え「Stripe」 | STRIPE_SECRET_KEY（本番）・STRIPE_TEST_SECRET_KEY（テストモード）・STRIPE_WEBHOOK_SECRET（GitHub Secrets と Worker） | 法人化のときは新しいアカウントを作り直すのが基本（事業者情報・振込先が変わるため）。既存の契約の移し替えは Stripe に相談 |
| Anthropic | 公式発表の読み取り（Claude API） | https://console.anthropic.com/ | 非公開の控え「Anthropic」 | ANTHROPIC_API_KEY（GitHub Secrets） | 新しい持ち主の組織でキーを作り、入れ替える |
| X | 速報の投稿 | https://developer.x.com/ ・ https://x.com/mimache_jp | 非公開の控え「X」 | X_API_KEY ほか4つ（GitHub Secrets） | アカウントのメールアドレスとパスワードを変えて引き渡す。API のアプリは作り直す |
| Instagram | 告知 | https://www.instagram.com/mimache_jp/ | 非公開の控え「Instagram」 | — | メールアドレスとパスワードを変えて引き渡す |
| Threads | 告知 | https://www.threads.net/@mimache_jp | Instagram と同じ | — | Instagram と一緒に移る |
| TikTok | 告知 | https://www.tiktok.com/@mimache_jp | 非公開の控え「TikTok」 | — | メールアドレスとパスワードを変えて引き渡す |
| Gmail | 問い合わせ窓口（mimache.support@gmail.com） | https://mail.google.com/ | 非公開の控え「Gmail」 | — | パスワードと再設定用の連絡先を変えて引き渡す。各サービスのログイン用メールを変える前に済ませる |
| （内部） | Worker と巡回の合言葉・運営者への通知先 | — | — | DELIVER_TOKEN（GitHub Secrets と Worker。scripts/secrets.ps1 で自動で作る）・OPERATOR_USER_ID（運営者の LINE ユーザーID） | 新しい持ち主が DELIVER_TOKEN を作り直し、OPERATOR_USER_ID を自分の LINE のユーザーID（LINE で「ユーザーID」と送ると届く）に入れ替える |

## 鍵の置き場所

- 鍵は GitHub Secrets だけに入れる（scripts/secrets.ps1）。デプロイのときに Worker にも入る
- 秘密でない設定（LIFF ID・URL・D1 の ID など）は config/public.json
- 事業者名・連絡先（特商法表記・規約・プライバシーポリシー）は tools/legal.json だけから作る
- フォントは外部（Google Fonts など）から読み込まず、端末の標準フォントだけを使う（docs/assets/ui.css）。契約の要るフォント・素材はない
- 鍵の作り直しの手順は docs/RUNBOOK.md の4.

## 移管の順番（法人化・売却）

1. 新しい運営者を決め、Actions の announce で「運営者の変更のお知らせ」を文面確認 → 送信（30日以上前）
2. tools/legal.json の事業者名・連絡先を変え、規約類を作り直す
3. 上の表の順に、管理者の追加 → 鍵の入れ直し（scripts/secrets.ps1）→ 元の管理者を外す
4. Stripe を作り直す場合は、Actions の stripe-setup（live）を新しい鍵で実行し、既存の契約の扱いを決める
5. Actions の export-kpi で月次の数字とコホート表を書き出して引き渡す（7日で消えるので保存しておく）

6. 未払いの紹介報酬は、ダッシュボードの「紹介プログラム」の支払い済みの記録から出る。移管の前に払い終えるか、未払いの額を引き継ぐ
7. 見張る会社の一覧（data/services.json）と候補（tools/services/candidates.json）、確かめる道具（Actions の check-services）はリポジトリごと引き継がれる
