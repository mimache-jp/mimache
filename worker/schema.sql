-- Cloudflare D1（無料枠）。持つのはLINEの利用者IDと、登録したサービス・プラン・任意の属性だけ。
-- 名前・メール・会員番号・口座は持たない。
CREATE TABLE IF NOT EXISTS users (
  user_id TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,
  blocked INTEGER NOT NULL DEFAULT 0,
  blocked_at TEXT,
  plan TEXT NOT NULL DEFAULT 'free',      -- free / paid
  cycle TEXT,                             -- monthly / annual
  stripe_customer TEXT,
  ref_code TEXT,                          -- 紹介コード（最初に来た経路だけ記録）
  paid_count INTEGER NOT NULL DEFAULT 0,  -- 支払い回数（紹介報酬の確定に使う）
  age_band TEXT,                          -- 任意。答えない人は NULL
  pref TEXT,                              -- 任意
  free_leak_month TEXT                    -- 無料版で漏えいのお知らせを最後に送った月（YYYY-MM）。月1通の上限に使う
);
-- 既存のDBには次を1回だけ実行：ALTER TABLE users ADD COLUMN free_leak_month TEXT;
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
