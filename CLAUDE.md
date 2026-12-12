# みまチェ｜見舞金チェッカー

LINE で、登録したサービスの個人情報漏えい・見舞金・補償・集団訴訟の「公式発表」を知らせる個人運営のサービス。
無料版（16歳以上）と みまもりプラン（月300円／年3,000円・税込・14日無料・18歳以上）。

## 構成
- worker/ : Cloudflare Workers + D1。LINE Webhook、Stripe Webhook、配信API、LIFF ページと公開ページの配信（静的アセット）
- pipeline/ : GitHub Actions で30分ごとに巡回し、公式発表を読み取って worker の配信APIに渡す（Python）
- config/public.json : 秘密ではない設定値はすべてここ（LIFF ID、チャネルID、D1 ID、URL など）
- 鍵は GitHub Secrets のみ。scripts/secrets.ps1 で入れる
- デプロイは main への push で GitHub Actions が自動で行う。利用者のPCに Node.js も Python も入っていない前提。PCで動かすのは PowerShell の scripts/secrets.ps1 と git・gh だけ。それ以外のスクリプト（Stripe 設定、書き出し、サービス終了）は GitHub Actions の手動実行（workflow_dispatch、入力欄つき）で動かす

## 絶対に守ること
- 鍵・トークン・シークレットをコード、ログ、コミット、チャットに出さない。利用者に貼り付けを求めない
- plan.html（申込前の最終確認）には特商法12条の6の表示事項を必ず残す：プラン名、価格（税込）、無料期間、初回請求日、支払方法、更新、解約方法、返金なし、18歳以上の確認、規約・プライバシーへの同意
- 「必ずもらえる」「取りこぼしゼロ」「誰でも」などの言い切り、個別に受け取れるかの判断、申請や請求の代行と受け取られる表現を入れない（弁護士法72条・景品表示法）
- 企業の評価語・ランキングを書かない。お知らせは公式発表の事実と出典URLだけ
- 利用者の名前・メール・会員番号・口座・カード番号は持たない。パスワードや口座を聞かないことを画面に明記する
- DRY_RUN が "0" でない限り配信しない
- 変更したら tests を通してから push する

## このリポジトリでの約束（以前からの決まり）
- 利用者に誤った金額や偽のリンクを送らないことが最優先
- 配信の判断は `pipeline/verify.py` に集める。照合を弱める変更（引用チェックを外す、許可ドメインを広げる等）はしない
- 配信文は `pipeline/templates.py` のひな形だけを使う。AIに自由な文章を書かせて配信しない
- 利用者のLINE IDはCloudflare D1にだけ置く。このリポジトリは公開なので、個人情報・利用者データ・集計の数字・鍵をコミットしない
- `data/services.json` に会社を足すときは、公式ドメインと公式ニュースのURLを公式サイトで確かめてから入れる
- 法務文書の文言は、渡された文案（tools/legal/*.md）から変えない。改定は新しい文案が渡されたときだけ。事業者名・連絡先・制定日は tools/legal.json の1か所

## テスト
- Python：`python -m unittest discover -q -s tests -t .`
- Worker（Node 24）：`node --test "worker/test/*.test.mjs"`
- このPCには Python も Node も無いので、作業ブランチに push して GitHub Actions の `test` が緑になってから main に入れる
