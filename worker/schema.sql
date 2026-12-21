-- Cloudflare D1（無料枠）。持つのはLINEの利用者IDと、登録したサービス・プラン・アンケートの回答・操作の記録だけ。
-- 名前・メール・会員番号・口座・カード番号・LINEの表示名やプロフィール画像は持たない。
-- 既存のDBに足す列は migrations.sql にも書く（デプロイのたびに、まだ無い列だけ足される）。
CREATE TABLE IF NOT EXISTS users (
  user_id TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,               -- 友だち追加日
  blocked INTEGER NOT NULL DEFAULT 0,
  blocked_at TEXT,
  plan TEXT NOT NULL DEFAULT 'free',      -- free / paid
  cycle TEXT,                             -- monthly / annual
  stripe_customer TEXT,
  stripe_customer_mode TEXT,              -- stripe_customer を作ったモード（test / live）。申し込み直しで同じ顧客を使う
  ref_code TEXT,                          -- 紹介コード（最初に来た経路だけ記録）
  ref_at TEXT,                            -- 紹介コードを記録した日時（90日以内の申込みだけ成果の対象）
  ref_sub TEXT,                           -- 成果の対象になったサブスクリプション（対象外なら excluded:理由）
  ref_paid INTEGER NOT NULL DEFAULT 0,    -- そのサブスクリプションの支払い成功の回数
  pay_fp TEXT,                           -- 支払い手段の識別子のハッシュ（同じ支払い手段かどうかの比較だけに使う。カード番号ではない）
  paid_count INTEGER NOT NULL DEFAULT 0,  -- 支払い回数（紹介報酬の確定に使う）
  age_band TEXT,                          -- 登録時アンケート（段階1）
  pref TEXT,                              -- 旧版の任意項目（今は使わない）
  free_leak_month TEXT,                   -- 無料版で漏えいのお知らせを最後に送った月（YYYY-MM）
  gender TEXT,                            -- 登録時アンケート（段階1）
  source TEXT,                            -- 登録時アンケート（段階1）：知ったきっかけ
  survey_version TEXT,                    -- 段階1に答えたときの質問の版
  registered_at TEXT,                     -- 初めて登録フォームを送った日時
  last_action TEXT,                       -- 最後の操作の種類（離脱の傾向を見るため）
  last_action_at TEXT,
  last_survey_ask TEXT,                   -- 段階3の質問を最後に添えた日（JST、YYYY-MM-DD）。1日1問まで
  sub_status TEXT,                        -- Stripe のサブスクリプションの状態（trialing / active / past_due / canceled など）
  period_end TEXT,                        -- 支払い済み期間（または無料期間）の終わり
  paid_started_at TEXT,                   -- 有料（無料期間を含む）を始めた日時
  canceled_at TEXT,                       -- 有料をやめた日時
  stripe_subscription TEXT,               -- いまの（最後の）サブスクリプションID。前の契約の知らせで上書きしないため
  cancel_at_period_end INTEGER NOT NULL DEFAULT 0, -- 解約の手続き済み（期間の終わりで終了）
  last_push_day TEXT                      -- 最後にお知らせを push した日（JST）。1日1通にまとめるため
);
CREATE TABLE IF NOT EXISTS user_services (
  user_id TEXT NOT NULL,
  service_id TEXT NOT NULL,
  PRIMARY KEY (user_id, service_id)
);
CREATE INDEX IF NOT EXISTS idx_user_services_service ON user_services(service_id);
CREATE TABLE IF NOT EXISTS incidents (
  id TEXT PRIMARY KEY,
  service_id TEXT NOT NULL,
  official_url TEXT NOT NULL,
  deadline TEXT,
  free_text TEXT NOT NULL,
  paid_text TEXT NOT NULL,
  kind TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  comp_status TEXT,                       -- 見舞金・補償：なし／検討中／あり／不明
  big INTEGER NOT NULL DEFAULT 0,         -- 大きな事案（公表件数10万件以上か見舞金あり）：登録していない人にも聞く
  ask_text TEXT,                          -- 登録していない人への速報（使っているかを聞く）
  answer_text TEXT,                       -- 「使っている」と答えた人への返事
  flashed_at TEXT,                        -- 速報を出した日時（受付中の新着に使う）
  unsure_text TEXT,                       -- 「分からない」と答えた人への返事
  published TEXT,                         -- 公式発表の日（YYYY-MM-DD）
  announced_at TEXT,                      -- 公式発表に書かれた発表日
  noticed_at TEXT,                        -- みまチェが手がかりを見つけた日時
  amount_yen INTEGER,                     -- 公表された1人あたりの額（一律の部分。確認できたときだけ）
  amount_text TEXT,                       -- 額の書き方（例：500円分のQUOカード）
  app_required INTEGER,                   -- 申請が必要か（1／0／不明は NULL）
  money_pending INTEGER NOT NULL DEFAULT 0, -- 金額・手続きを確認中
  ended INTEGER NOT NULL DEFAULT 0,       -- 受付終了・撤回
  conditions INTEGER NOT NULL DEFAULT 0,  -- 対象の条件がある（「あなたの状況」の「対象条件あり」）
  first_seen_at TEXT,                     -- この事案の行を初めて書いた日時（公開より前の事案は、公開後に push しない。launch.js）
  amount_state TEXT,                         -- 公式で見舞金ありと確認したが1人あたりの額がない：未定／一律の額なし（合計に入れない）
  review_pending INTEGER NOT NULL DEFAULT 0 -- 報道で金額が出ているが、運営者の確認待ち（「あなたの状況」で「報道あり・公式で確認中」。合計に入れない）
);

-- 1つの事案に関係するサービス（委託先経由・グループのブランド。next-batch.md 追加 A の1・2）
CREATE TABLE IF NOT EXISTS incident_services (
  incident_id TEXT NOT NULL,
  service_id TEXT NOT NULL,
  PRIMARY KEY (incident_id, service_id)
);
CREATE INDEX IF NOT EXISTS idx_incident_services_service ON incident_services(service_id);

-- 根拠にした公式ページ（追加 A の8）：URL・取得日時・ページのハッシュ・短い引用だけ
CREATE TABLE IF NOT EXISTS incident_evidence (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  incident_id TEXT NOT NULL,
  url TEXT NOT NULL,
  fetched_at TEXT,
  page_hash TEXT,
  quotes TEXT,                            -- JSON：項目 → 引用（各200字まで）
  money_ok INTEGER NOT NULL DEFAULT 0,
  at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_incident_evidence ON incident_evidence(incident_id);

-- 「止まっています」（追加 D の5）：いま止まっているものと、これまでの記録
CREATE TABLE IF NOT EXISTS stops (
  key TEXT PRIMARY KEY,                   -- budget・api_credit・transient・pipeline
  since TEXT NOT NULL,
  label TEXT NOT NULL,
  fix TEXT,
  detail TEXT,
  notified_at TEXT,
  notices INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS stop_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT NOT NULL,
  label TEXT NOT NULL,
  since TEXT NOT NULL,
  resolved_at TEXT NOT NULL,
  notices INTEGER NOT NULL DEFAULT 0
);

-- 有料への案内を出した記録（追加 B の4：同じ種類は30日に1回まで）。「データ削除」で消す
-- みまもりプランの開始待ち（「開始したら知らせてもらう」を押した人。開始のお知らせを1回だけ送る。データの削除で消える）
CREATE TABLE IF NOT EXISTS waitlist (
  user_id TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,
  notified_at TEXT
);

CREATE TABLE IF NOT EXISTS upsells (
  user_id TEXT NOT NULL,
  type TEXT NOT NULL,                     -- status_first・apply_needed・no_comp・limit5・flash_cap
  shown_at TEXT NOT NULL,
  PRIMARY KEY (user_id, type)
);

-- 一覧にないサービスとして入力された名前（追加 A の4）。だれが入れたかは残さない
CREATE TABLE IF NOT EXISTS watch_candidates (
  key TEXT PRIMARY KEY,                   -- 正規化した名前
  name TEXT NOT NULL,
  count INTEGER NOT NULL DEFAULT 1,
  first_at TEXT NOT NULL,
  last_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'new',     -- new・added・not_found
  service_id TEXT
);

-- 登録された会社のお知らせ一覧・RSS の10分ごとの見張り（追加 D の8）。条件つき GET の記録と、見た題名のハッシュ
CREATE TABLE IF NOT EXISTS watch_feeds (
  url TEXT PRIMARY KEY,
  etag TEXT,
  last_modified TEXT,
  seen TEXT,                              -- JSON：見た題名のハッシュ（新しい順に100件まで）
  checked_at TEXT,
  hit_at TEXT
);

-- 速報の「使っていますか」への答え（使っている／以前使っていた／使っていない）。ダッシュボードの件数と、使っていない人に続報を送らないため
CREATE TABLE IF NOT EXISTS flash_answers (
  user_id TEXT NOT NULL,
  incident_id TEXT NOT NULL,
  answer TEXT NOT NULL,                   -- using / used_before / not_using
  at TEXT NOT NULL,
  PRIMARY KEY (user_id, incident_id)
);
CREATE INDEX IF NOT EXISTS idx_flash_answers_incident ON flash_answers(incident_id, answer);
CREATE TABLE IF NOT EXISTS statuses (
  user_id TEXT NOT NULL,
  incident_id TEXT NOT NULL,
  status TEXT NOT NULL,                   -- applied / not_eligible / later
  updated_at TEXT NOT NULL,
  PRIMARY KEY (user_id, incident_id)
);
CREATE TABLE IF NOT EXISTS referrers (
  code TEXT PRIMARY KEY,
  label TEXT NOT NULL,                    -- 紹介者の呼び名（支払い先の情報はここに置かない）
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rewards (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT NOT NULL,
  user_id TEXT NOT NULL UNIQUE,           -- 1人につき1回だけ
  amount INTEGER NOT NULL,
  confirm_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending'  -- pending / confirmed / cancelled
);
-- アンケートの回答（A1・A2）。1人・1版・1問につき1行。回答日時と版番号を必ず残す
CREATE TABLE IF NOT EXISTS survey_answers (
  user_id TEXT NOT NULL,
  survey_version TEXT NOT NULL,
  question TEXT NOT NULL,
  stage INTEGER NOT NULL,                 -- 1 登録時 / 2 登録完了画面 / 3 使いながら
  status TEXT NOT NULL,                   -- answered / skipped / asked（聞いたが答えなかった）
  answer TEXT,                            -- 選択肢の文字。複数選択は JSON の配列
  asks INTEGER NOT NULL DEFAULT 1,        -- 聞いた回数（段階2の再質問は1回だけ）
  asked_at TEXT NOT NULL,
  answered_at TEXT,
  PRIMARY KEY (user_id, survey_version, question)
);
-- 操作の記録（A3）。1操作1行。detail は JSON（個人が分かる情報は入れない）
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  user_id TEXT,
  type TEXT NOT NULL,
  detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_at ON events(at);
CREATE INDEX IF NOT EXISTS idx_events_type_at ON events(type, at);
-- 配信ごとの記録（A3）。stats は翌日に LINE から取った開封などの統計（種類ごと・日ごとの値）
CREATE TABLE IF NOT EXISTS deliveries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  day TEXT NOT NULL,                      -- JST の日付
  incident_id TEXT,
  service_id TEXT,
  kind TEXT NOT NULL,                     -- alert / leak / reminder / reminder_free / correction / safe / notice
  priority INTEGER,                       -- 1 有料 / 2 無料の見舞金 / 3 無料の期限前 / 4 無料の漏えい
  paid_users INTEGER NOT NULL DEFAULT 0,
  free_users INTEGER NOT NULL DEFAULT 0,
  messages INTEGER NOT NULL DEFAULT 0,    -- LINE の通数（push の回数 × 届けた人数）
  queued INTEGER NOT NULL DEFAULT 0,      -- 19時のまとめ送信に回した人数
  dry_run INTEGER NOT NULL DEFAULT 0,
  stats TEXT
);
CREATE INDEX IF NOT EXISTS idx_deliveries_day ON deliveries(day);
-- 日次の数字（A3）。ダッシュボードはこの表と kpi_monthly・cohorts だけを読む
CREATE TABLE IF NOT EXISTS kpi_daily (
  day TEXT PRIMARY KEY,
  friends INTEGER, friends_new INTEGER, blocks INTEGER, unblocks INTEGER, registers INTEGER,
  paid INTEGER, paid_monthly INTEGER, paid_annual INTEGER, trialing INTEGER,
  trial_starts INTEGER, paid_starts INTEGER, cancels INTEGER,
  mrr INTEGER, deferred INTEGER, revenue INTEGER, refunds INTEGER,
  messages INTEGER, line_sent TEXT,
  survey_answers INTEGER, survey_skips INTEGER,
  breakdown TEXT,                          -- 年代・性別・経路・よく登録されるサービス上位20（JSON）
  created_at TEXT NOT NULL
);
-- 月次の数字（A3・A10）。過去にさかのぼって作れないので最初の月から残す
CREATE TABLE IF NOT EXISTS kpi_monthly (
  month TEXT PRIMARY KEY,
  friends INTEGER, friends_new INTEGER, friends_net INTEGER, blocks INTEGER, block_rate REAL,
  paid INTEGER, paid_new INTEGER, paid_canceled INTEGER, churn_rate REAL, conv_rate REAL,
  mrr INTEGER, revenue INTEGER, refunds INTEGER, costs INTEGER, profit INTEGER, deferred INTEGER,
  messages INTEGER, line_plan TEXT,
  acquisitions TEXT,                       -- 経路別の獲得数（JSON）
  survey_rates TEXT,                       -- アンケートの回答率（JSON）
  created_at TEXT NOT NULL
);
-- 登録月別の継続（A3・A10）。毎月1日に、その時点の状態で1か月分ずつ足していく
CREATE TABLE IF NOT EXISTS cohorts (
  cohort TEXT NOT NULL,                    -- 友だち追加の月
  month TEXT NOT NULL,                     -- 数えた月
  months_since INTEGER NOT NULL,
  size INTEGER NOT NULL, active INTEGER NOT NULL, paid INTEGER NOT NULL,
  PRIMARY KEY (cohort, month)
);
-- LINE の友だち属性の推計（週1回）
CREATE TABLE IF NOT EXISTS line_demographic (
  week TEXT PRIMARY KEY,
  data TEXT NOT NULL,
  created_at TEXT NOT NULL
);
-- 13か月より古い events を置き換える月次の件数
CREATE TABLE IF NOT EXISTS events_monthly (
  month TEXT NOT NULL,
  type TEXT NOT NULL,
  n INTEGER NOT NULL,
  PRIMARY KEY (month, type)
);
-- D1 の使用量（無料枠の見張り）
CREATE TABLE IF NOT EXISTS usage_daily (
  day TEXT PRIMARY KEY,
  rows_read INTEGER NOT NULL DEFAULT 0,
  rows_written INTEGER NOT NULL DEFAULT 0,
  size_bytes INTEGER
);
-- 小さな設定・状態（通知済みの印など）
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT,
  updated_at TEXT NOT NULL
);

-- A13：19時のまとめ送りを待つお知らせ。送った・止めたものは7日で消す（利用者IDと文面だけ）
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL,
  created_at TEXT NOT NULL,
  day TEXT NOT NULL,
  priority INTEGER NOT NULL,
  kind TEXT NOT NULL,
  incident_id TEXT,
  text TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued',
  sent_at TEXT,
  qr TEXT                                 -- 吹き出しにつけるボタン（ask:事案ID・status:事案ID）
);
CREATE INDEX IF NOT EXISTS idx_outbox_status ON outbox(status, user_id, priority);

-- A14：巡回の状態（公開リポジトリに置かない）と、速報アーカイブのページ（公式発表の事実だけ）
CREATE TABLE IF NOT EXISTS pipeline_state (
  name TEXT PRIMARY KEY,
  body TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS archive_pages (
  path TEXT PRIMARY KEY,
  html TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

-- 無料期間を使った記録（利用規約 第4条2項：無料期間は初めての申込みだけ）。契約の記録なので「データ削除」では消さず、7年で消す
CREATE TABLE IF NOT EXISTS trial_uses (
  user_id TEXT NOT NULL,
  mode TEXT NOT NULL,                     -- test / live
  used_at TEXT NOT NULL,
  PRIMARY KEY (user_id, mode)
);

-- Stripe の通知のうち、回数・金額を足すもの（invoice.paid、charge.refunded）を処理済みにした記録。再送で二重に数えない
CREATE TABLE IF NOT EXISTS stripe_events (
  id TEXT PRIMARY KEY,
  type TEXT NOT NULL,
  at TEXT NOT NULL
);

-- 解約理由（LINE の確認画面で選ばれたもの。任意）。だれの理由かは残さない
CREATE TABLE IF NOT EXISTS cancel_reasons (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  month TEXT NOT NULL,                    -- YYYY-MM（JST）
  reason TEXT NOT NULL,                   -- worker/src/portal.js の CANCEL_REASONS の key
  cycle TEXT                              -- monthly / annual
);
-- 紹介プログラム（affiliate-terms.md）。紹介者の氏名・振込先はここに置かない
CREATE TABLE IF NOT EXISTS affiliates (
  user_id TEXT PRIMARY KEY,
  code TEXT NOT NULL UNIQUE,              -- 英数字8文字
  joined_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active'   -- active / stopped（規約第6条）
);
CREATE TABLE IF NOT EXISTS affiliate_rewards (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT NOT NULL,
  referred TEXT NOT NULL,                 -- 紹介された利用者（データ削除で置き換える）
  kind TEXT NOT NULL,                     -- m1 / m6 / a1 / a2、差し引きは back-<kind>
  amount INTEGER NOT NULL,
  status TEXT NOT NULL,                   -- pending（年払いの30日）/ confirmed / void
  due_at TEXT NOT NULL,
  confirmed_at TEXT,
  source TEXT,
  created_at TEXT NOT NULL,
  UNIQUE (referred, kind)
);
CREATE INDEX IF NOT EXISTS idx_affiliate_rewards_code ON affiliate_rewards (code, status);
-- 紹介報酬を振り込んだ記録（運営者がダッシュボードで付ける）。紹介コードと支払い月と額だけ。未払いはこの記録から出す
CREATE TABLE IF NOT EXISTS affiliate_payouts (
  code TEXT NOT NULL,
  month TEXT NOT NULL,                    -- 支払い月（YYYY-MM、15日払い）
  amount INTEGER NOT NULL,
  paid_at TEXT NOT NULL,
  PRIMARY KEY (code, month)
);

-- SNS 投稿の素材（投稿文の案と Instagram 用の画像）。運営者がダッシュボードからダウンロードする。新しい20件だけ残す
CREATE TABLE IF NOT EXISTS sns_materials (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL,
  kind TEXT NOT NULL,                     -- weekly（週1回）／new（新しい見舞金・補償の発表）
  title TEXT NOT NULL,
  texts TEXT NOT NULL,                    -- JSON：instagram・threads・x・tiktok
  image TEXT                              -- PNG（base64）
);

-- 運営者の確認待ち（公式ページを自動で読めない「金額あり」の事案）。pipeline が作り、運営者が LINE のボタンで決める。
-- 配信は pipeline が templates.py のひな形で行う（ここには決めた内容だけを置く）
CREATE TABLE IF NOT EXISTS reviews (
  id TEXT PRIMARY KEY,
  type TEXT NOT NULL,                     -- press：確認中の事案で報道に金額／amount：公式で見舞金ありだが金額を読めない
  incident_id TEXT,
  company TEXT NOT NULL,
  service_ids TEXT NOT NULL,              -- JSON の配列
  proposal TEXT NOT NULL,                 -- JSON：報道の金額・対象・手続き・期限・公式URLの候補・報道のリンク・公式ドメイン
  official_url TEXT,                      -- 確かめた公式ページ（候補か、運営者が貼ったもの。公式ドメインかをコードで確かめる）
  status TEXT NOT NULL DEFAULT 'open',    -- open／ok（合っている・送る）／edit（直して送る）／reject（違う・送らない）／sent／canceled／test_done
  decided TEXT,                           -- JSON：運営者が直した内容
  test INTEGER NOT NULL DEFAULT 0,        -- 動作の確かめ用（利用者には決して送らない）
  buttons INTEGER NOT NULL DEFAULT 0,     -- 1：ボタンつきのカードを出した（Claude の確認と合わなかった・URLを貼った）。0：短い知らせだけ
  created_at TEXT NOT NULL,
  notified_at TEXT,
  notify_count INTEGER NOT NULL DEFAULT 0,
  decided_at TEXT,
  interim_at TEXT,                        -- 24時間たって金額なしの案内を送った日時
  done_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_reviews_status ON reviews(status);

-- 運営者のボタン・LIFF の合図（1回だけ使える。期限は72時間）
CREATE TABLE IF NOT EXISTS review_tokens (
  token TEXT PRIMARY KEY,
  review_id TEXT NOT NULL,
  action TEXT NOT NULL,                   -- ok／edit／reject
  exp INTEGER NOT NULL,                   -- UNIX 秒
  used_at TEXT
);

-- お知らせを受け取った人（訂正を、前のお知らせを受け取った全員に送るため）。13か月で消す（プライバシーポリシー 5.）
CREATE TABLE IF NOT EXISTS incident_recipients (
  incident_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  at TEXT NOT NULL,
  PRIMARY KEY (incident_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_incident_recipients_user ON incident_recipients(user_id);

-- SNS（X・スレッズ）の自動投稿の記録（worker/src/snspost.js）。同じもの（種類と ref）は2回投稿しない
CREATE TABLE IF NOT EXISTS sns_posts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL,
  kind TEXT NOT NULL,                     -- leak（漏えいの速報）/ money（見舞金の公表）/ tip（漏えい対策のコツ）/ weekly（週のまとめ）
  ref TEXT NOT NULL,                      -- 事案ID（leak・money）、日付（tip）、週の月曜（weekly）
  texts TEXT NOT NULL,                    -- {"x": ..., "threads": ...}
  status TEXT NOT NULL DEFAULT 'queued',  -- queued / posted / dry（試運転：運営者の LINE に送っただけ）/ failed / skipped
  x_id TEXT, x_status TEXT,               -- 投稿ID と結果（posted / dry / failed / off / cap / lint / none）
  threads_id TEXT, threads_status TEXT,
  posted_at TEXT,
  day TEXT,                               -- 投稿した日（JST）
  UNIQUE (kind, ref)
);

-- 外部サービスのトークン（X の OAuth 2.0 のリフレッシュトークンなど。worker/src/xauth.js）。利用者のデータとは別の表。
-- 値は AES-GCM で暗号化して置く（鍵は Worker の秘密から作る。D1 にもリポジトリにも置かない）
CREATE TABLE IF NOT EXISTS oauth_tokens (
  name TEXT PRIMARY KEY,                  -- x_refresh（リフレッシュトークン）/ x_pending（許可の途中の state と PKCE。10分・1回だけ）
  sealed TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

-- 続報の重複を防ぐ（worker/src/deliver.js の F）。事案と続報のまとまりごとに、最後に送った中身（金額・対象・手続き・期限・件数）と日付
CREATE TABLE IF NOT EXISTS followup_sent (
  incident_id TEXT NOT NULL,
  grp TEXT NOT NULL,                      -- money（見舞金・申請・対象）/ scam（詐欺の注意）/ lawsuit（集団訴訟）
  fp TEXT NOT NULL,                       -- 中身の指紋（同じなら送らない）
  day TEXT NOT NULL,                      -- その事案の続報を最後に送った日（JST。同じ日の2通目からはまとめる）
  at TEXT NOT NULL,
  PRIMARY KEY (incident_id, grp)
);
CREATE INDEX IF NOT EXISTS idx_followup_sent_day ON followup_sent(incident_id, day);

-- 運営者への知らせの記録（ダッシュボードに出す。line=1 は LINE にも送ったもの。90日で消す）
CREATE TABLE IF NOT EXISTS operator_notices (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  text TEXT NOT NULL,
  line INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_operator_notices_at ON operator_notices (at);

-- Google アラートのメールから取り出した手がかり（見出しと URL だけ。事実としては使わない）。巡回が取りに来たら taken = 1。14日で消す
CREATE TABLE IF NOT EXISTS alert_leads (
  id TEXT PRIMARY KEY,                    -- URL のハッシュ
  title TEXT NOT NULL,
  url TEXT NOT NULL,
  received_at TEXT NOT NULL,
  taken INTEGER NOT NULL DEFAULT 0
);
