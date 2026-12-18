-- S1 初始迁移：TorrentSeedBox Service 业务 SQLite（Volume 内 config/app.db，WAL）
-- 字段与 docs/04-data-model.md §二 对齐；后续单元用新迁移文件追加/变更，禁止改历史脚本。

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS catalog_sources (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  type TEXT NOT NULL CHECK (type IN ('json_url', 'local_file')),
  url TEXT NOT NULL,
  mirrors_json TEXT NOT NULL DEFAULT '[]',
  lang TEXT NOT NULL DEFAULT 'zh_hans',
  priority INTEGER NOT NULL DEFAULT 100,
  enabled INTEGER NOT NULL DEFAULT 1,
  sync_interval_hours INTEGER,
  headers_json TEXT NOT NULL DEFAULT '{}',
  etag TEXT,
  last_modified TEXT,
  last_synced_at INTEGER,
  last_status TEXT NOT NULL DEFAULT 'never' CHECK (last_status IN ('ok', 'error', 'never')),
  last_error TEXT,
  last_count INTEGER NOT NULL DEFAULT 0,
  cache_path TEXT,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS games (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  topic_id TEXT NOT NULL,
  exported_topic_id TEXT NOT NULL UNIQUE,
  source_id INTEGER NOT NULL REFERENCES catalog_sources(id) ON DELETE CASCADE,
  source_ids_json TEXT NOT NULL DEFAULT '[]',
  alt_topic_ids_json TEXT NOT NULL DEFAULT '[]',
  title TEXT NOT NULL,
  title_clean TEXT NOT NULL DEFAULT '',
  size_text TEXT,
  size_bytes INTEGER,
  btih TEXT,
  magnet TEXT NOT NULL,
  url TEXT,
  year TEXT,
  genre TEXT,
  developer TEXT,
  publisher TEXT,
  image_format TEXT,
  interface_lang TEXT,
  voice_lang TEXT,
  multiplayer TEXT,
  cover TEXT,
  screenshots_json TEXT NOT NULL DEFAULT '[]',
  description TEXT,
  titles_json TEXT NOT NULL DEFAULT '[]',
  first_seen_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS games_btih_idx ON games(btih);
CREATE INDEX IF NOT EXISTS games_title_clean_idx ON games(title_clean);

CREATE VIRTUAL TABLE IF NOT EXISTS games_fts USING fts5(
  title_clean,
  genre,
  developer,
  description
);

CREATE TABLE IF NOT EXISTS catalog_meta (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  catalog_version INTEGER NOT NULL DEFAULT 0,
  built_at INTEGER,
  item_count INTEGER NOT NULL DEFAULT 0,
  source_counts_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS published_catalogs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  lang TEXT NOT NULL,
  file_name TEXT NOT NULL,
  catalog_version INTEGER NOT NULL,
  item_count INTEGER NOT NULL DEFAULT 0,
  sha256 TEXT NOT NULL,
  etag TEXT NOT NULL,
  diff_sha256 TEXT NOT NULL,
  diff_etag TEXT NOT NULL,
  published_at INTEGER NOT NULL,
  access_token TEXT,
  enabled INTEGER NOT NULL DEFAULT 1,
  public_path TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS catalog_tombstones (
  topic_id TEXT PRIMARY KEY,
  deleted_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  btih TEXT NOT NULL UNIQUE,
  topic_id TEXT,
  title TEXT NOT NULL DEFAULT '',
  magnet TEXT NOT NULL,
  save_path TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'queued' CHECK (
    state IN ('queued', 'fetching_metadata', 'downloading', 'seeding', 'paused', 'checking', 'error')
  ),
  wanted INTEGER NOT NULL DEFAULT 1,
  seeding INTEGER NOT NULL DEFAULT 1,
  download_limit INTEGER NOT NULL DEFAULT 0,
  upload_limit INTEGER NOT NULL DEFAULT 0,
  total_size INTEGER NOT NULL DEFAULT 0,
  downloaded_bytes INTEGER NOT NULL DEFAULT 0,
  uploaded_bytes INTEGER NOT NULL DEFAULT 0,
  ratio REAL NOT NULL DEFAULT 0,
  error TEXT,
  added_at INTEGER NOT NULL,
  started_at INTEGER,
  completed_at INTEGER,
  updated_at INTEGER NOT NULL,
  share_enabled INTEGER NOT NULL DEFAULT 0,
  notes TEXT
);

CREATE TABLE IF NOT EXISTS share_links (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  token TEXT NOT NULL UNIQUE,
  created_at INTEGER NOT NULL,
  expires_at INTEGER,
  max_downloads INTEGER,
  download_count INTEGER NOT NULL DEFAULT 0,
  traffic_bytes INTEGER NOT NULL DEFAULT 0,
  password_hash TEXT,
  enabled INTEGER NOT NULL DEFAULT 1,
  last_access_at INTEGER
);
CREATE INDEX IF NOT EXISTS share_links_task_idx ON share_links(task_id);
