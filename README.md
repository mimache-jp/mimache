# みまチェ 自動運用の仕組み（初版）

見舞金・補償・集団訴訟の公式発表を30分ごとに集め、2回の読み取りと規則での照合を通ったものだけを
LINEで配信します。運営者が公式発表の文面を確認する工程はありません。月1回、運営者のLINEに月報が届きます。

## 月の費用（目安）

| 項目 | 費用 |
| --- | --- |
| GitHub Actions・GitHub Pages（公開リポジトリ） | 0円 |
| Cloudflare Workers・D1（無料枠） | 0円 |
| LINE公式アカウント | 月200通まで0円（以降は通数に応じて） |
| Claude API | 月500〜1,000円程度 |
| X API（URLなしの投稿のみ） | 月100円程度 |
| Stripe | 売れた分の3.6%（固定費なし） |

エルメ・独自ドメイン・バーチャルオフィスは使いません。

## 仕組み

```
GitHub Actions（30分ごと）
  pipeline/collect.py   各社の公式ニュースを巡回（報道は見落とし検知にだけ使う）
  pipeline/extract.py   公式ページを2回読み取る（指示文を変える）。割れたら判定役のモデル
  pipeline/verify.py    規則で照合：公式ドメイン、引用が原文にあるか、金額、期限、禁止語
  pipeline/run.py       配信の判断、1時間後の再判定、7日間の見張り（訂正）、期限前の再通知
                        （見舞金なしの漏えいもお知らせ。無料版は漏えい月1通まで・期限3日前に1回）
  pipeline/templates.py 配信文のひな形（AIは文章を書かない）
  pipeline/outbound.py  Workerへ配信依頼、Xへ投稿
  pipeline/archive.py   速報アーカイブ（docs/、GitHub Pagesで公開）
Cloudflare Worker（worker/）
  LINEのWebhook・登録フォームの受け口・Stripeの通知・配信（利用者IDはここのD1だけに置く）
docs/liff/index.html    サービスを選ぶ登録フォーム（LIFF）
```

照合の結果は4つです。全部一致なら受け取りガイドまで配信（send）、1回目の食い違いは1時間後に取り直し（retry）、
2回目も割れて判定役でも決まらなければ金額を載せず公式リンクだけ（safe_notice）、公式の出どころが確認できなければ配信しない（drop）。

## 初回の準備（運営者がやること）

アカウントの作成と鍵の発行は、本人が行ってください。

1. **GitHub**：このフォルダを**公開リポジトリ**として作る（実行時間が無料になる）。鍵類は絶対にコミットしない。
   Settings → Pages で `docs/` を公開する。
2. **LINE Developers**：Messaging API チャネル（公式アカウント）と、LINEログインのチャネルを作る。
   LINEログイン側で LIFF アプリを作り、エンドポイントを `https://<ユーザー名>.github.io/<リポジトリ名>/liff/` にする。
   LIFFの「友だち追加オプション」をオンにする。
3. **Cloudflare**（無料プラン）：パソコンに Node.js は不要。D1 は管理画面で作り（名前 mimache）、ID を `wrangler.toml` に書く。
   APIトークン（Workers の編集と D1 の編集）とアカウントIDを作り、下の鍵と一緒に GitHub の Secrets に入れて、
   Actions の `deploy-worker` を実行すると、表の作成・公開・鍵の登録まで自動で行う。手元で動かす場合は次のとおり：
   ```
   cd worker
   npx wrangler d1 create mimache          # 出たIDを wrangler.toml に書く
   npx wrangler d1 execute mimache --remote --file=schema.sql
   npx wrangler secret put LINE_CHANNEL_SECRET
   npx wrangler secret put LINE_CHANNEL_TOKEN
   npx wrangler secret put LINE_LOGIN_CHANNEL_ID
   npx wrangler secret put STRIPE_SECRET_KEY
   npx wrangler secret put STRIPE_WEBHOOK_SECRET
   npx wrangler secret put DELIVER_TOKEN     # 長いランダムな文字列
   npx wrangler secret put OPERATOR_USER_ID  # 運営者自身のLINEユーザーID（月報の送り先）
   npx wrangler deploy
   ```
   LINEのWebhook URL を `https://<worker>/line/webhook` にする。
4. **Stripe**：月300円と年3,000円の定期料金（14日間の無料期間つき）を作り、それぞれ Payment Link を作る。
   Webhook を `https://<worker>/stripe/webhook` に向け、`checkout.session.completed`・`customer.subscription.updated`・
   `customer.subscription.deleted`・`invoice.paid`・`charge.refunded` を送る。カスタマーポータルを有効にする。
   `wrangler.toml` の各リンクを書き換える。
5. **GitHub の Secrets**：`ANTHROPIC_API_KEY`、`WORKER_URL`、`DELIVER_TOKEN`、（使うなら）`X_API_KEY`・`X_API_SECRET`・
   `X_ACCESS_TOKEN`・`X_ACCESS_SECRET`。Variables に `LINE_ADD_URL`。`DRY_RUN` は入れない（未設定は試運転で、配信しない）。
6. `docs/liff/index.html` の `LIFF_ID` と `WORKER_URL`、`docs/liff/plan.html`（申込みの確認画面）の `LIFF_ID`・支払いリンク・`SITE` を書き換える。
   規約類のページは `tools/legal.json`（name・email・date）を作って `python tools/build_legal.py` で `docs/legal/` に出力する。
7. **サービスの登録**：`data/services.json` に、各サービスの公式ドメインと公式ニュース（RSSか一覧ページ）を入れる。
   ここに入っていないドメインからは配信しない。
8. **リッチメニュー**：ボタンは「受付中」「サービス」「プラン」「解約」の文字を送る形にする（返事は応答なので通数に入らない）。
9. 2週間は `DRY_RUN=1` のまま動かし、月報の数字（保留・詳細確認中の割合）を見てから Variables に `DRY_RUN=0` を入れて本番配信にする。

## 公開前に必ずやること

- 利用規約・プライバシーポリシー・特定商取引法に基づく表記を `docs/legal/` に公開する（申込みの確認画面からリンク）。
- LINEのプロフィール・配信・広告で「もらえる」「稼げる」「〇〇するだけ」を使わない（LINEの禁止業種「情報商材」と見られないため）。
- 使うモデル名（`MODEL_FAST`・`MODEL_ARBITER`）と料金を docs.claude.com で確認する。

## テスト

```
python -m unittest -q tests.test_verify tests.test_run
```

## まだ入っていないもの

- Instagramの自動投稿（画像カードの生成が必要。`outbound.post_instagram` はあるが未接続）
- 3か月に1回の見逃しレポート（D1の登録サービスと配信済み事案から作る）
- 紹介報酬の支払い（月報の確定件数を見て、運営者が振り込む）

## 公式アカウント

すべて同じ名前（mimache_jp）にそろえています。連絡先は mimache.support@gmail.com です。

| SNS | アカウント |
| --- | --- |
| X | https://x.com/mimache_jp |
| Instagram | https://www.instagram.com/mimache_jp/ |
| Threads | https://www.threads.net/@mimache_jp |
| TikTok | https://www.tiktok.com/@mimache_jp |
| LINE（友だち追加） | https://lin.ee/pvOxOCq |
