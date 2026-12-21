-- A3：单分享下载并发上限（0 表示跟随全局 share.max_concurrent_downloads）
ALTER TABLE share_links ADD COLUMN max_concurrent INTEGER NOT NULL DEFAULT 0;
