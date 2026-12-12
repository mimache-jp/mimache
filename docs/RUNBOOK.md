# みまチェ 困ったときの手順書（RUNBOOK）

運営者が画面で行う手順だけを書いています。鍵の値はどこにも貼り付けません（入れるのは PowerShell の `scripts\secrets.ps1` だけ）。
「Actions」は GitHub → Actions → 名前を選ぶ → Run workflow のことです。

---

## 1. 「【みまチェ】止まっています」が届いたとき

止まっているものと、直し方の目安が LINE に書かれています。止まっているあいだは **30分ごと**に同じ知らせが届き、直ると「【みまチェ】復旧しました」が1回届いて止まります。
夜0時〜7時は送らず、7時に1回まとめて届きます（設定は `config/costs.json` の stop_alert）。

| 知らせの内容 | まず見るところ | 直し方 |
| --- | --- | --- |
| 巡回（GitHub Actions の pipeline）が60分以上動いていません | GitHub → Actions → `pipeline` の最近の実行 | 赤い実行を開いて原因を見る。GitHub 側の障害なら待つ。`GH_DISPATCH_TOKEN` の期限切れなら作り直して `scripts\secrets.ps1 GH_DISPATCH_TOKEN` → Actions `deploy-worker` |
| AI の費用が config/costs.json の月の上限に達しました | ダッシュボードの「今月の AI 費用」「AI 費用の内訳」 | 下の「2.」 |
| Anthropic の API が残高不足・上限超過のエラーを返しています | console.anthropic.com の Billing（残高）と Limits（月の上限） | 残高を足すか上限を上げる。キーが無効なら作り直して `scripts\secrets.ps1 ANTHROPIC_API_KEY` |
| AI の呼び出しが一時的なエラー（障害・タイムアウトなど）で失敗し続けています | status.anthropic.com と Actions → `pipeline` の実行結果 | 障害なら待つ（直れば自動で「復旧しました」が届きます） |

- 試しに1回発生させるときは Actions → `stop-drill`（本番の運営者の LINE にだけ「【試験】…」が届き、30分後の再通知と「復旧しました」まで確かめて自動で元に戻します）

## 2. AI の費用が上限に近いとき

- 月の上限は `config/costs.json` の `ai.monthly_usd`（いま9ドル）。8割に達すると運営者の LINE に1回知らせが届きます
- 上限に達すると AI を止め、AI を使わない部分（発見・ルールでの確認・追跡・速報の事実部分）だけ続けます。金額などお金に関わる項目は「公式ページでご確認ください（確認中）」として送ります。**誤った金額は送りません**
- ウェブ検索（公式ページを読み込めない事案の確認）の月の回数は `ai.monthly_searches`（いま60回）
- やること
  1. ダッシュボードの「今月の AI 費用」と「AI 費用の内訳」で、何に使っているかを見る
  2. 一時的な増え方（大きな事案が続いた等）なら、そのままにする（月が替われば戻ります）
  3. 上限を上げるときは、先に console.anthropic.com → Settings → Limits の上限を上げ、`config/costs.json` の `ai.monthly_usd` を Console の上限 ÷ 1.1 くらいにして Commit する

## 3. 誤った情報を送ってしまったとき（訂正の送り方）

訂正は決まった文面（`pipeline/templates.py` の own_correction）だけで送ります。AI や手書きの文章は送りません。

1. まず元を直す：誤りの元（`data/import/incidents.json` の取り込み・巡回の読み取り）を直し、テストを通して push する。直すまで同じ誤りがまた出ないよう、必要なら Actions → `pipeline` を止める（Settings → Actions で無効化）
2. Actions → `correct` を開き、次を入れて **execute はオフ**で実行する
   - incident_id：送ったお知らせに載っている「公式発表：」の URL をそのまま（事案の id でも可）
   - what：誤っていたところ（amount 金額／deadline 期限／link 申請ページのリンク／eligibility 対象の条件／content 発表の内容）
3. ログで文面と「送る相手：…を登録している N人」を確かめる。送る相手は、その事案のサービスを登録している人だけです
4. よければ execute をオンにしてもう一度実行する（DRY_RUN が "0" でなければ送らず、記録だけ残ります）
5. 公式発表そのものが訂正・撤回されたときは、巡回が自動で「【訂正・続報】」「【訂正】…撤回」を送るので、この手順は要りません

## 4. LINE や Stripe の鍵を作り直すとき

鍵が漏れたかもしれないときは、すぐに作り直します。どの鍵も「作り直す → `scripts\secrets.ps1 名前` → Actions `deploy-worker`」の順です。
`deploy-worker` のあと、運営者の LINE に「公開しました…すべてOK」が届けば完了です。

| 鍵 | 作り直す場所 | 入れる名前 |
| --- | --- | --- |
| LINE のチャネルアクセストークン | LINE Developers → Messaging API のチャネル → Messaging API設定 → チャネルアクセストークン（長期）→ 再発行 | `LINE_CHANNEL_TOKEN` |
| LINE のチャネルシークレット | LINE Developers → Messaging API のチャネル → チャネル基本設定 → チャネルシークレット → 再発行 | `LINE_CHANNEL_SECRET` |
| Stripe のシークレットキー（本番） | Stripe → 開発者 → API キー → シークレットキー → キーをロール | `STRIPE_SECRET_KEY` |
| Stripe のシークレットキー（テスト） | 同じ画面をテストモードにして → キーをロール | `STRIPE_TEST_SECRET_KEY` |
| Stripe の Webhook の署名シークレット | 画面では作らない。Actions → `stripe-setup`（mode を選び、recreate_webhook をオン）が作り直して GitHub Secrets に直接入れる | （自動） |
| ダッシュボード・配信の内部の鍵 | 自分で決めない。`scripts\secrets.ps1 DELIVER_TOKEN` を実行し、値を聞かれたら空のまま Enter（新しい値が自動で作られます） | `DELIVER_TOKEN` |

- LINE の鍵を入れ替えている間（数分）は、LINE の返事と配信が失敗することがあります。夜や利用の少ない時間に行います
- Stripe のキーをロールすると古いキーはすぐ使えなくなります（期限付きのロールを選べば、その間は両方使えます）

## 5. 紹介報酬を払うとき

報酬は確定した月の翌々月の15日にまとめて払います。合計が1,000円に満たない月は翌月以降に繰り越します（紹介プログラム規約）。

1. 運営者の LINE から「ダッシュボード」と送り、届いたURL（10分だけ有効）を開く
2. 「紹介プログラム」で支払いの月を選ぶ。紹介コードごとの「支払い額」「繰越額」が出ます。CSV でも書き出せます
3. 振込先は、紹介した人から規約の手順で受け取ったものを使う（このサービスは口座を保存しません）。銀行の画面で振り込む
4. 振り込んだ紹介コードの「支払い済み」にチェックを入れて保存する。未払いの合計は、この記録から計算されます（間違えたらチェックを外せば取り消せます）
5. 返金・チャージバックがあった紹介は、次回以降の報酬から自動で差し引かれます

## 6. サービスを終えるとき

原則は「返金せず、使い切ってもらう」です（README の「サービスを終了するとき」と同じ）。

1. Actions → `shutdown`（mode：wind-down、execute：オフ）で、終了日・人数・お知らせの文面を確かめる
2. よければ execute をオンにしてもう一度実行する。新しい申込みを止め、すべての契約を「期間の終わりで解約」にし、予告を送ります
3. 続けられない事情（LINE アカウントの停止など）があるときだけ mode：refund（残りの期間分を返金してすぐ解約）
4. 終了後、Actions → `export-kpi` で売上・返金の記録を CSV にして7年分保存する。利用者データはプライバシーポリシーに書いた期間で削除する
5. Stripe の Webhook とポータル、LINE公式アカウント、Cloudflare の Worker は、最後の契約が終わってから止める
