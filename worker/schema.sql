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
  ref_code TEXT,                          -- 紹介コード（最初に来た経路だけ記録）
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
  last_survey_ask TEXT                    -- 段階3の質問を最後に添えた日（JST、YYYY-MM-DD）。1日1問まで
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
  updated_at TEXT NOT NULL
);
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
