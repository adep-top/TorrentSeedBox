-- 021 阶段 B（边下边转）：NSZ 流式转换进度字段（ADR docs/15 §14.11）。
-- `convert_mode` 标记产物来自流式转换还是下载完成后整包转换；
-- `convert_progress/convert_bytes/convert_total` 透出流式转换进度。
-- SQLite 不能 ALTER CHECK，按 012/014/020 口径重建表。
CREATE TABLE IF NOT EXISTS device_download_jobs_v3 (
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
  source_sha256 TEXT NOT NULL DEFAULT '',
  product_sha256 TEXT NOT NULL DEFAULT '',
  product_path TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
INSERT INTO device_download_jobs_v3 (
  id, device_id, torrent_task_id, title, title_id, state, device_task_id, ticket_hash,
  file_name, source_format, converted_format, convert_state, convert_error,
  convert_mode, convert_progress, convert_bytes, convert_total,
  source_sha256, product_sha256, product_path, error, created_at, updated_at
)
  SELECT id, device_id, torrent_task_id, title, title_id, state, device_task_id, ticket_hash,
    file_name, source_format, converted_format, convert_state, convert_error,
    'after_download', 0.0, 0, 0,
    source_sha256, product_sha256, product_path, error, created_at, updated_at
  FROM device_download_jobs;
DROP TABLE device_download_jobs;
ALTER TABLE device_download_jobs_v3 RENAME TO device_download_jobs;
CREATE INDEX IF NOT EXISTS device_download_jobs_device_idx ON device_download_jobs(device_id, id DESC);
CREATE INDEX IF NOT EXISTS device_download_jobs_state_idx ON device_download_jobs(state);
