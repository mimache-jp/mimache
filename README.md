# みまチェ｜見舞金チェッカー

LINE で、登録したサービスの個人情報漏えい・見舞金・補償・集団訴訟の「公式発表」を知らせる個人運営のサービスです。
無料版（16歳以上）と みまもりプラン（月300円／年3,000円・税込・14日無料・18歳以上）。

公開URL：https://mimache-worker.mimache-support.workers.dev/

困ったとき（「止まっています」が届いた・AI の費用・誤った情報の訂正・鍵の作り直し・紹介報酬の支払い・サービスの終了）は **docs/RUNBOOK.md** を見てください。

---

## 手作業（画面で行うこと）

コードや自動実行ではできない、運営者が画面で行う作業だけを並べています。上から順に進めてください。
鍵は scripts/secrets.ps1 で入れます（値は画面に出ず、どこにも貼り付けません）。

### 今すぐ（公開URLを Worker に移したことに合わせる）

- [ ] **LIFF のエンドポイントURL を変える**：LINE Developers → LINEログインのチャネル → LIFF → エンドポイントURL を
      `https://mimache-worker.mimache-support.workers.dev/liff/` にする
- [ ] **LINE の Webhook URL を確かめる**：LINE Developers → Messaging API のチャネル → Webhook URL が
      `https://mimache-worker.mimache-support.workers.dev/line/webhook` になっていて、「Webhookの利用」がオンか確かめ、「検証」を押して成功を確認する
- [ ] **LINE の応答設定**：LINE公式アカウントの管理画面 → 設定 → 応答設定 で「Webhook」をオン、「応答メッセージ」をオフにする
- [ ] **動作の確認**：運営者の LINE から「ダッシュボード」と送り、10分だけ有効なURLが届いて開けることを確かめる

### 巡回とバックアップを動かす

- [ ] **GH_DISPATCH_TOKEN を作る**：GitHub → 右上のアイコン → Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token
  - Repository access：Only select repositories → `mimache-jp/mimache` だけ
  - Permissions（Repository）：**Actions：Read and write**、**Secrets：Read and write**（Metadata は自動で Read）
  - Expiration：最長でよい。期限の1週間前にカレンダーへ「作り直す」を入れておく
  - できたら PowerShell で `scripts\secrets.ps1 GH_DISPATCH_TOKEN` を実行して入れる
- [ ] **Cloudflare の R2 を有効にする**：Cloudflare の管理画面 → R2 → 有効化（無料枠。支払い方法の登録を求められることがあります）。
      `scripts\secrets.ps1`（引数なし）で「R2 の権限：OK」と出なければ、表示に従って CLOUDFLARE_API_TOKEN を作り直す
- [ ] **ANTHROPIC_API_KEY を入れる**：console.anthropic.com でキーを作り、`scripts\secrets.ps1 ANTHROPIC_API_KEY`。入るまで巡回は動きません
- [ ] **Anthropic Console の月の上限を10ドルにする**：console.anthropic.com → Settings → Limits → Spend limits を **10ドル**にする（見込み 約6〜7ドル × 1.5。`config/costs.json` の ai.monthly_usd（9ドル）より少し上にして、こちらの上限で先に止まるようにする）。
      上限に近づくと運営者の LINE に「8割」の知らせが1回届き、上限に達すると AI を止めて金額を「確認中」として送る（AI を使わない部分は続ける）。上限を変えたら `ai.monthly_usd` も Console の上限 ÷ 1.1 くらいに合わせる
- [ ] （使うなら）**X の鍵を入れる**：`scripts\secrets.ps1 X_API_KEY X_API_SECRET X_ACCESS_TOKEN X_ACCESS_SECRET`
- [ ] **反映する**：GitHub → Actions → `deploy-worker` → Run workflow。運営者の LINE に「公開しました…すべてOK」が届けば完了
- [ ] **バックアップを1回試す**：Actions → `backup` → Run workflow が緑になることを確かめる（以後は毎週月曜に自動）

### 有料プランの準備（Stripe）

- [ ] **Stripe の公開情報**：Stripe → 設定 → ビジネス → 公開情報 に次を入れる
  - ウェブサイト：`https://mimache-worker.mimache-support.workers.dev/`
  - 利用規約：`https://mimache-worker.mimache-support.workers.dev/legal/terms.html`
  - プライバシーポリシー：`https://mimache-worker.mimache-support.workers.dev/legal/privacy.html`
- [ ] **Stripe のお知らせメール**：Stripe → 設定 → Billing → サブスクリプションとメール で
      「無料期間が終わる前のお知らせ」と「更新前のお知らせ（年払い）」を送る設定にする（API では変えられません）。
      あわせて、支払い成功・返金のメールを顧客に送る設定をオンにする
- [x] **テストモードの確認**（2026年12月13日）：`stripe-setup`（test）でチャージバックの知らせを足し、`stripe-clock-check` でテストクロックを使って、紹介報酬・継続ボーナス・年払い・無料期間中の解約・返金とチャージバック・2回目の申込み・解約後の無料版をすべて確かめた（作った顧客はクロックごと削除済み）。本番に切り替える前にもう一度 `stripe-clock-check` を実行するとよい
- [ ] **テストの鍵を入れて設定を作る**：`scripts\secrets.ps1 STRIPE_TEST_SECRET_KEY` → Actions → `stripe-setup`（mode：test）→ Run workflow。
      LINE のメニュー「プラン」から、Stripe のテスト用カードで申し込み、メニューの「解約」から（メールアドレスの入力なしで）解約まで試す。解約後にもう一度申し込むと、確認画面に「今回は無料期間なし」と出て、Stripe の画面でもすぐ請求になることを確かめる
- [ ] **本番に切り替える**：本番の鍵を `scripts\secrets.ps1 STRIPE_SECRET_KEY` で入れ → Actions → `stripe-setup`（mode：live）→ Run workflow

### 法務文書

- [x] **利用規約・プライバシーポリシー・特商法表記**：2026年12月版の文案を反映済み（制定日 2026年12月12日）。
      文面の元は `tools/legal/*.md`、事業者名・連絡先・制定日は `tools/legal.json` の1か所。改定するときは、新しい文案を
      渡して作り直してもらう（`docs/legal/` を手で直さない。テストが元の文案との違いを見つけて止めます）
- [ ] **Stripe の本番の公開情報**に、上の利用規約・プライバシーポリシーのURLを入れる（live に切り替える前に。入れていないと、利用規約への同意を必須にした本番の申し込み画面を Stripe が作れません）

### 本番配信を始める

- [ ] 2週間ほど試運転（何もしなければ試運転のまま）し、運営者の LINE に届く月報・ダッシュボードで「保留」「詳細確認中」の割合を確かめる
- [ ] よければ GitHub → Settings → Secrets and variables → Actions → **Variables** に `DRY_RUN` = `0` を作る（消すと試運転に戻る）

### 毎月・ときどき

- [ ] **毎月はじめ**：GitHub の画面で `config/costs.json` を開き（鉛筆のボタンで編集）、前の月の費用（LINE・Claude API・X API・その他）を入れて Commit する。利益と撤退ラインの判定に使います
- [ ] **毎月20日に LINE のプランの勧めが届いたら**：切り替えるときは LINE公式アカウントの管理画面でプランを変え、`config/line_plans.json` の `current`（節約モードは `saving_mode`）を同じように直す
- [ ] **GH_DISPATCH_TOKEN の期限の前**に作り直して入れ直す（切れると巡回が止まり、60分後に LINE に「止まっています」が届きます）
- [ ] **会社を足すとき**：`tools/services/candidates.json` に候補を書き → Actions `check-services` で robots.txt・規約・一覧を確かめ → OK のものだけ `data/services.json` に入れる
- [ ] **毎週**：ダッシュボードの「SNS 投稿の素材」から画像と文案をダウンロードし、内容を確かめてから各 SNS に手で投稿する
- [ ] **毎月15日**：紹介報酬を振り込み、ダッシュボードの「紹介プログラム」で「支払い済み」にチェックする（docs/RUNBOOK.md の5.）
- [ ] **ときどき**：`pipeline` を `all` に印を付けて動かし、ログの「巡回先の取得結果」で「取れない」になった会社のお知らせページが移っていないか確かめる（会社を足す・URL を直すときは、公式サイトで確かめてから `data/services.json` を直す。巡回先がない会社は `crawl_note` に理由がある）
- [ ] **ログイン情報の控え**：各サービスのログイン用メールと2段階認証の控えを、パスワード管理アプリなど**非公開の場所**に残す（一覧は docs/ASSETS.md。リポジトリは公開なので、ここには書かない）
- [ ] （新しいURLに移って1か月ほどしたら）GitHub → Settings → Pages で GitHub Pages を止める

---

## 自動で動くもの

| いつ | 何を | どこで |
| --- | --- | --- |
| 10分ごと・30分ごと | 10分ごとに、`data/services.json` の会社（105社。自動で足した会社は利用者がいるものだけ）のお知らせ一覧・RSS を条件つき GET で見て（AI なし。同じ URL は30分以上あけ、1回に同じサイトは1つだけ・最大30件、利用者がいる会社を先に）、漏えいの言葉がある新しい題名が出たらすぐ巡回を起動。それ以外は30分ごとに公式発表の巡回（Worker の Cron が `pipeline` を起動。GitHub の schedule は3時間ごとの予備）。各社の巡回先（`data/services.json` の rss・news_pages）は**2時間に1回**だけ読み、毎回 robots.txt を確かめ、同じサイトへは5秒以上あける。初めて読む巡回先は、いま載っている記事を既読にするだけで送らない。あわせて tracking-design.md のとおり、セキュリティ専門ニュースの RSS（`data/lead_sources.json`）から手がかりを集め、公式ページが見つかったものだけを事案にし、事案ごとに見張る（hot 30分・normal 1日・cold 1週）。AI の使用量の上限は `config/costs.json` の ai | GitHub Actions |
| 毎日 0:00 | 前日の集計（kpi_daily）、LINE の配信の統計、古い送信待ちの削除。月曜は年代・性別の統計と**バックアップの起動**。**毎月1日**は13か月より古い利用の記録を月ごとの件数に置き換え、ブロックから2年を過ぎた人（契約中を除く）の情報を削除（プライバシーポリシー 5.） | Worker |
| 毎日 8:00 | 終了日の前日のお知らせ（終了が決まったときだけ）。**毎月1日**は月次の数字・コホート表と運営者への5行の月次レポート・月報。**毎月20日**は LINE のプランの勧め | Worker |
| 毎日 19:00 | 無料の人へのお知らせのまとめ送り（1人1日1通・吹き出し5個まで） | Worker |
| 巡回が60分止まった・AI の上限やエラーが続いたとき | 運営者の LINE に「【みまチェ】止まっています」。止まっているあいだ30分ごとに再通知し、直ったら「復旧しました」（夜0〜7時は7時にまとめる。docs/RUNBOOK.md の1.） | Worker |
| 毎時15分 | SNS 投稿の素材：月曜の朝に週のまとめ、見舞金・補償の新しい発表があればその都度、Instagram・Threads・X・TikTok 向けの文案と Instagram 用の画像（1080×1350）を作り、ダッシュボードの「SNS 投稿の素材」に置いて運営者の LINE に知らせる（**自動では投稿しない**） | GitHub Actions（`sns`） |
| main に push したとき | テスト → 公開 → 公開後の確認 → 運営者の LINE に結果 | GitHub Actions |

有料の人への見舞金のお知らせと期限前日のリマインドだけは、発表を見つけたらすぐに送ります。

## Actions の手動実行（GitHub → Actions → 名前を選ぶ → Run workflow）

| 名前 | 何をするか |
| --- | --- |
| `deploy-worker` | Worker を公開し直す（鍵を入れ替えたあと） |
| `stripe-setup` | Stripe の商品・価格・ポータル・Webhook を作り、価格IDを config に書く。以前の支払いリンクは無効にする（何回実行しても同じ） |
| `export-kpi` | 月次の数字・コホート表・売上と返金の記録を CSV にする（個人が分からない形。添付は7日で消えるので保存する） |
| `import-incidents` | 運営者が確かめた受付中・検討中の事案（`data/import/incidents.json`、形式は `incidents.example.json`）を取り込む。だれにも送らず、受付中で見られるようにして追跡を始める。公式ページを読み込めない（403・429 など）ときは、検索結果に含まれる公式ページの本文で根拠を確かめ、確認の方法（直接／検索結果／運営者の確認）を記録する（検索は月の上限に含む）。`operator_check`（根拠の引用・確認日）を書いた事案は「運営者の確認」として取り込み、URL の形を覚えて次の報から自動で拾う。`preview` にサービスの id を入れると「あなたの状況」の文面をログに出す（docs/RUNBOOK.md の5.5） |
| `official-check` | 自動の公式確認の診断：会社ごとに、どの段階で止まったかと、自動の仕組みだけで公式発表を確かめられるかを出す（本番の状態は書き戻さない） |
| `official-recheck` | 運営者が公式サイトで確かめた公式ドメイン（`data/import/domains-*.json`）を記録済みドメインに入れ、その会社の「公式発表を確認中」の事案をすぐ確かめ直す（確かめられたら、ほかの事案と同じ読み取りとお金の確かめ。配信は DRY_RUN が "0" のときだけ） |
| `state-show` | 指定した会社の事案（公式URL・題名・見舞金の有無と額・期限・言い方）と「確認中」の記録を出す（読むだけ） |
| `review-send` | 運営者の確認待ち（公式ページを自動で読めない「金額あり」の事案）を、指定した事案で運営者の LINE に知らせる。test は動作の確かめ用で、ボタンを押しても利用者には送らない。ふだんは巡回が自動で作る（運営者への知らせは DRY_RUN でも届く） |
| `announce` | 全員へのお知らせ（運営者の変更）。execute オフで文面を確認 → オンで送る |
| `shutdown` | サービス終了（下の「サービスを終了するとき」） |
| `backup` / `restore` | バックアップと復元（下の「バックアップと復元」） |
| `pipeline` | 巡回を今すぐ1回動かす（report を選ぶと月報）。`all` に印を付けると、全社の巡回先を1回ずつ読み、ログの「巡回先の取得結果」に各社の取れた・取れないが出る |
| `correct` | 誤った情報を送ってしまったときの訂正（その事案のサービスを登録している人だけに決まった文面。docs/RUNBOOK.md の3.） |
| `stop-drill` | 「止まっています」の通知の試験（運営者にだけ届き、再通知と「復旧しました」まで確かめて元に戻す） |
| `sns` | SNS 投稿の素材を今すぐ作る（mode：weekly／new） |
| `stripe-clock-check` | Stripe の test モードのテストクロックで、お金の流れ（紹介報酬・返金・解約など）を確かめる。live には触れない |
| `check-services` | `tools/services/candidates.json` の会社の robots.txt・規約・お知らせ一覧を確かめる（会社を足す前に） |
| `review-leads` | 過去30日の手がかりを結果ごとに並べ、判定の絞り込みの誤り・取りこぼしを数える（状態は読むだけ） |
| `richmenu` | LINE のリッチメニューを反映する（画面で確認してから） |

## サービスを終了するとき

原則は「返金せず、使い切ってもらう」です。

1. Actions → `shutdown`（mode：wind-down、execute：オフ）で、終了日・人数・お知らせの文面を確かめる
2. よければ execute をオンにしてもう一度実行する。新しい申込みを止め（Worker が受け付けなくなる。以前の支払いリンクも念のため止める）、すべての契約を「期間の終わりで解約」にし、予告を送ります。
   終了日（最後の年払いの期間が終わる日。少なくとも30日後）はトップページと申込ページにも出ます。
   無料の人へのお知らせは予告から30日後に、全員へのお知らせは終了日に止まり、前日のお知らせは自動で送ります
3. 続けられない事情（LINE アカウントの停止など）があるときだけ mode：refund。年払いは翌月以降の未使用の月数分を月割り、
   月払いは残りの日数分を日割りで返金し、すぐに解約します（決済手数料は戻りません。ダッシュボードの「前受金残高」が返金の最大額）
4. 終了後、売上・返金の記録を `export-kpi` で CSV にして7年分保存する。利用者データはプライバシーポリシーに書いた期間で削除する

## バックアップと復元

- 毎週月曜に D1（利用者データ）を書き出し、R2 の非公開バケット `mimache-backup` に保存します。8つの枠（slot-0〜7）を週ごとに順に上書きするので、8週分が残ります
- 保存の前に、ユーザーID以外の個人情報（メールアドレス・電話番号・カード番号らしきもの）がないかを調べ、あれば保存を止めます

**復元の手順**（いまのデータベースは消さず、いつも新しいデータベースに読み込みます）

1. Actions → `restore` → slot：`latest`（または 0〜7）、switch：オフ → Run workflow。新しいデータベースに読み込めるかを確かめます
2. 問題なければ、もう一度 `restore` を switch：オン、confirm：`切り替える` で実行します。config/public.json を新しいデータベースに向け、
   自動で公開し直します。運営者の LINE に「公開しました…すべてOK」が届けば完了です
3. バックアップのあとに増えた登録・解約は戻りません。Stripe の画面で有料会員の状態を見比べてください
4. 1週間ほど様子を見て、古いデータベースと確認用に作ったデータベースを Cloudflare の画面（D1）で消します

## 構成

```
worker/   Cloudflare Workers + D1。LINE の Webhook、Stripe の Webhook、配信、まとめ送り、ダッシュボード（/admin）、
          公開ページ（docs/ を静的アセットとして配信）、速報アーカイブ（/incidents/）
pipeline/ 公式発表の巡回（Python）。collect → extract（2回の読み取り）→ verify（照合）→ templates（決まった文面）→ Worker へ
          巡回の状態は Worker（D1）に預け、公開リポジトリにはコミットしない
scripts/  secrets.ps1（PC で鍵を入れる）と、Actions から動かすスクリプト（stripe_setup・stripe_clock_check・shutdown・announce・correct・
          export_kpi・backup・check_services・review_leads・richmenu）
config/   秘密でない設定（public.json・survey.json・line_plans.json・costs.json）。plans.json は無料版とみまもりプランの違いの表（トップページ・plan.html・LIFF・LINE の「プラン」・有料の案内はすべてここから表示。利用規約と食い違うとテストで落ちる）
docs/     トップページ・LIFF（liff/）・規約類（legal/）・共通のデザイン（assets/ui.css。フォントは端末の標準フォントだけ）。
          docs/ASSETS.md は資産台帳、docs/RUNBOOK.md は困ったときの手順書（どちらもサイトでは公開しない）
```

- 鍵は GitHub Secrets だけ（scripts/secrets.ps1 で入れる）。デプロイのときに Worker にも入ります
- 利用者の LINE ID は Cloudflare D1 にだけ置きます。このリポジトリは公開なので、利用者データ・集計の数字・鍵はコミットしません
- `DRY_RUN` が `0` でない限り、LINE への配信も SNS への投稿もしません

## テスト

```
python -m unittest discover -q -s tests -t .
node --test "worker/test/*.test.mjs"
```

この PC には Python も Node も入っていないので、作業ブランチに push して GitHub Actions の `test` が緑になってから main に入れます。

## 月の費用（目安）

| 項目 | 費用 |
| --- | --- |
| GitHub Actions（公開リポジトリ） | 0円 |
| Cloudflare Workers・D1・R2（無料枠） | 0円 |
| LINE公式アカウント | 月200通まで0円（毎月20日にプランの勧めが届く） |
| Claude API | 月500〜1,000円程度 |
| X API（URLなしの投稿のみ） | 月100円程度 |
| Stripe | 売れた分の3.6%（固定費なし） |

## 公式アカウント

すべて同じ名前（mimache_jp）にそろえています。連絡先は mimache.support@gmail.com です。

| SNS | アカウント |
| --- | --- |
| X | https://x.com/mimache_jp |
| Instagram | https://www.instagram.com/mimache_jp/ |
| Threads | https://www.threads.net/@mimache_jp |
| TikTok | https://www.tiktok.com/@mimache_jp |
| LINE（友だち追加） | https://lin.ee/pvOxOCq |
