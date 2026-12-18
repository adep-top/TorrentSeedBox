-- S5 增强：单分享下载限速（字节/秒，0 表示跟随 share.global_download_limit）
ALTER TABLE share_links ADD COLUMN download_limit INTEGER NOT NULL DEFAULT 0;
