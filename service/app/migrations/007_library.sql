-- 007 自建游戏库：自定义游戏（本站上传/本地文件夹制种）与分片上传会话。
-- 自定义游戏存放在 games 表（is_custom=1，id 从 1e9 起避免与上游重建冲突），
-- 归属一个隐藏的 catalog_sources 行（url='custom://library'，hidden=1，不参与上游同步与展示）。

ALTER TABLE games ADD COLUMN is_custom INTEGER NOT NULL DEFAULT 0;
ALTER TABLE catalog_sources ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0;
ALTER TABLE catalog_meta ADD COLUMN upstream_hash TEXT;
ALTER TABLE catalog_meta ADD COLUMN custom_hash TEXT;

CREATE INDEX IF NOT EXISTS games_is_custom_idx ON games(is_custom);

CREATE TABLE IF NOT EXISTS library_uploads (
  id TEXT PRIMARY KEY,
  folder TEXT NOT NULL,
  rel_path TEXT NOT NULL,
  filename TEXT NOT NULL,
  total_size INTEGER NOT NULL DEFAULT 0,
  received INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'uploading' CHECK (status IN ('uploading', 'done', 'canceled')),
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS library_uploads_status_idx ON library_uploads(status, updated_at DESC);

INSERT INTO catalog_sources
  (id, name, type, url, mirrors_json, lang, priority, enabled, last_status, hidden, created_at, updated_at)
SELECT -1, '本站自建游戏', 'local_file', 'custom://library', '[]', 'zh_hans', 0, 0, 'never', 1,
       CAST(strftime('%s', 'now') AS INTEGER), CAST(strftime('%s', 'now') AS INTEGER)
WHERE NOT EXISTS (SELECT 1 FROM catalog_sources WHERE url = 'custom://library');