-- 既存のDBに足す変更。1行に1文。デプロイのたびに上から実行し、「すでにある列」の失敗は無視する。
-- 列を足すときは schema.sql の CREATE TABLE にも同じ列を書くこと（テストで確かめる）。
ALTER TABLE users ADD COLUMN free_leak_month TEXT;
ALTER TABLE users ADD COLUMN gender TEXT;
ALTER TABLE users ADD COLUMN source TEXT;
ALTER TABLE users ADD COLUMN survey_version TEXT;
ALTER TABLE users ADD COLUMN registered_at TEXT;
ALTER TABLE users ADD COLUMN last_action TEXT;
ALTER TABLE users ADD COLUMN last_action_at TEXT;
ALTER TABLE users ADD COLUMN last_survey_ask TEXT;
ALTER TABLE users ADD COLUMN sub_status TEXT;
ALTER TABLE users ADD COLUMN period_end TEXT;
ALTER TABLE users ADD COLUMN paid_started_at TEXT;
ALTER TABLE users ADD COLUMN canceled_at TEXT;
ALTER TABLE users ADD COLUMN stripe_subscription TEXT;
ALTER TABLE users ADD COLUMN cancel_at_period_end INTEGER NOT NULL DEFAULT 0;
ALTER TABLE users ADD COLUMN last_push_day TEXT;
ALTER TABLE incidents ADD COLUMN comp_status TEXT;
ALTER TABLE incidents ADD COLUMN big INTEGER NOT NULL DEFAULT 0;
ALTER TABLE incidents ADD COLUMN ask_text TEXT;
ALTER TABLE incidents ADD COLUMN answer_text TEXT;
ALTER TABLE incidents ADD COLUMN flashed_at TEXT;
ALTER TABLE outbox ADD COLUMN qr TEXT;
