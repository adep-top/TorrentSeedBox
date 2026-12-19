-- 005 目录增强：精选合集（Top 100 / 新游 / 分类精选）、Metacritic 评分、移植判定、语言标签与热度。

ALTER TABLE games ADD COLUMN title_id TEXT NOT NULL DEFAULT '';
ALTER TABLE games ADD COLUMN lang_codes TEXT NOT NULL DEFAULT '';
ALTER TABLE games ADD COLUMN lang_primary TEXT NOT NULL DEFAULT '';
ALTER TABLE games ADD COLUMN is_port INTEGER NOT NULL DEFAULT 0;
ALTER TABLE games ADD COLUMN metacritic REAL;
ALTER TABLE games ADD COLUMN collection_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE games ADD COLUMN hot_score REAL NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS games_metacritic_idx ON games(metacritic);
CREATE INDEX IF NOT EXISTS games_hot_score_idx ON games(hot_score);
CREATE INDEX IF NOT EXISTS games_is_port_idx ON games(is_port);
CREATE INDEX IF NOT EXISTS games_lang_codes_idx ON games(lang_codes);

CREATE TABLE IF NOT EXISTS game_collections (
  collection_id TEXT NOT NULL,
  game_id INTEGER NOT NULL,
  position INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (collection_id, game_id)
);
CREATE INDEX IF NOT EXISTS game_collections_col_idx ON game_collections(collection_id, position);
CREATE INDEX IF NOT EXISTS game_collections_game_idx ON game_collections(game_id);

CREATE TABLE IF NOT EXISTS collection_sync_meta (
  collection_id TEXT PRIMARY KEY,
  fetched_at INTEGER,
  entry_count INTEGER NOT NULL DEFAULT 0,
  matched_count INTEGER NOT NULL DEFAULT 0,
  last_status TEXT NOT NULL DEFAULT 'never',
  last_error TEXT
);