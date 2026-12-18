-- 002 目录聚合与发布扩展（S2/S3）：透传原始条目、语言列、发布内容哈希、每语言唯一发布行与已发布 topic 集合。

ALTER TABLE games ADD COLUMN lang TEXT NOT NULL DEFAULT 'zh_hans';
ALTER TABLE games ADD COLUMN raw_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE catalog_meta ADD COLUMN content_hash TEXT;

CREATE INDEX IF NOT EXISTS games_lang_idx ON games(lang);
CREATE INDEX IF NOT EXISTS games_size_bytes_idx ON games(size_bytes);

CREATE UNIQUE INDEX IF NOT EXISTS published_catalogs_lang_uniq ON published_catalogs(lang);

CREATE TABLE IF NOT EXISTS published_topics (
  lang TEXT NOT NULL,
  topic_id TEXT NOT NULL,
  PRIMARY KEY (lang, topic_id)
);
