-- 022 E1：流式转换 ETA 字段（ADR docs/15 §14.11）。
-- `convert_started_at` 记录阶段 B 流式转换进入 converting 的 epoch 秒（可为 NULL）；
-- API 仅在 converting 且进度 > 0 时按 elapsed/progress 估算 ETA，终态/失败/回退/重置时清空。
-- SQLite 不能 ALTER CHECK，按 012/014/020/021 口径重建表。
CREATE TABLE IF NOT EXISTS device_download_jobs_v4 (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id TEXT NOT NULL,
  torrent_task_id INTEGER NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  title_id TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'downloading'
    CHECK (state IN ('downloading','converting','dispatching','dispatched','done','failed')),
  device_task_id INTEGER,
  ticket_hash TEXT NOT NULL DEFAULT '',
  file_name TEXT NOT NULL DEFAULT '',
  source_format TEXT NOT NULL DEFAULT 'unknown'
    CHECK (source_format IN ('nsp','nsz','xci','xcz','unknown')),
  converted_format TEXT NOT NULL DEFAULT '',
  convert_state TEXT NOT NULL DEFAULT 'none'
    CHECK (convert_state IN ('none','pending','converting','done','convert_failed')),
  convert_error TEXT NOT NULL DEFAULT '',
  convert_mode TEXT NOT NULL DEFAULT 'after_download'
    CHECK (convert_mode IN ('after_download','streaming')),
  convert_progress REAL NOT NULL DEFAULT 0.0,
  convert_bytes INTEGER NOT NULL DEFAULT 0,
  convert_total INTEGER NOT NULL DEFAULT 0,
  convert_started_at INTEGER,
  source_sha256 TEXT NOT NULL DEFAULT '',
  product_sha256 TEXT NOT NULL DEFAULT '',
  product_path TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
INSERT INTO device_download_jobs_v4 (
  id, device_id, torrent_task_id, title, title_id, state, device_task_id, ticket_hash,
  file_name, source_format, converted_format, convert_state, convert_error,
  convert_mode, convert_progress, convert_bytes, convert_total, convert_started_at,
  source_sha256, product_sha256, product_path, error, created_at, updated_at
)
  SELECT id, device_id, torrent_task_id, title, title_id, state, device_task_id, ticket_hash,
    file_name, source_format, converted_format, convert_state, convert_error,
    convert_mode, convert_progress, convert_bytes, convert_total, NULL,
    source_sha256, product_sha256, product_path, error, created_at, updated_at
  FROM device_download_jobs;
DROP TABLE device_download_jobs;
ALTER TABLE device_download_jobs_v4 RENAME TO device_download_jobs;
CREATE INDEX IF NOT EXISTS device_download_jobs_device_idx ON device_download_jobs(device_id, id DESC);
CREATE INDEX IF NOT EXISTS device_download_jobs_state_idx ON device_download_jobs(state);
