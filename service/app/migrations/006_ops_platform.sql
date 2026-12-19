-- 006 运维增强：任务优先级/慢任务降级/做种生命周期/单文件选择，目录发布版本化，告警事件审计。

ALTER TABLE tasks ADD COLUMN priority INTEGER NOT NULL DEFAULT 1;
ALTER TABLE tasks ADD COLUMN auto_paused_reason TEXT;
ALTER TABLE tasks ADD COLUMN metadata_started_at INTEGER;
ALTER TABLE tasks ADD COLUMN seeding_since INTEGER;
ALTER TABLE tasks ADD COLUMN selected_file TEXT;
ALTER TABLE tasks ADD COLUMN selection_applied INTEGER NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS tasks_priority_idx ON tasks(state, priority, added_at, id);

CREATE TABLE IF NOT EXISTS catalog_releases (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  lang TEXT NOT NULL,
  catalog_version INTEGER NOT NULL DEFAULT 0,
  item_count INTEGER NOT NULL DEFAULT 0,
  sha256 TEXT NOT NULL,
  etag TEXT NOT NULL,
  diff_sha256 TEXT NOT NULL,
  diff_etag TEXT NOT NULL,
  published_at INTEGER NOT NULL,
  added_count INTEGER NOT NULL DEFAULT 0,
  updated_count INTEGER NOT NULL DEFAULT 0,
  deleted_count INTEGER NOT NULL DEFAULT 0,
  snapshot_dir TEXT NOT NULL,
  topics_json TEXT NOT NULL DEFAULT '{}',
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS catalog_releases_lang_idx ON catalog_releases(lang, id DESC);

CREATE TABLE IF NOT EXISTS alert_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  key TEXT NOT NULL DEFAULT '',
  level TEXT NOT NULL DEFAULT 'info',
  message TEXT NOT NULL DEFAULT '',
  delivery TEXT NOT NULL DEFAULT 'none',
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS alert_events_created_idx ON alert_events(created_at DESC);
