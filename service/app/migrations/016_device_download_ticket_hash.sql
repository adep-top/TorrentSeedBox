-- 016 D22：匿名 NSP 下载票据只存 SHA-256 哈希，不再明文落库。
-- 破坏性变更：旧表为明文票据，重建后已签发但在途的下载链接全部失效（设备任务失败后重试会重新签发）。
DROP TABLE IF EXISTS device_download_tickets;
CREATE TABLE device_download_tickets (
  ticket_hash TEXT PRIMARY KEY,
  device_id TEXT NOT NULL,
  file_path TEXT NOT NULL,
  file_name TEXT NOT NULL DEFAULT '',
  size INTEGER NOT NULL DEFAULT 0,
  expires_at INTEGER NOT NULL,
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS device_download_tickets_expires_idx ON device_download_tickets(expires_at);

-- 下载任务表里的 ticket 列同步改为只存哈希；旧明文值随旧票据一并清空。
ALTER TABLE device_download_jobs RENAME COLUMN ticket TO ticket_hash;
UPDATE device_download_jobs SET ticket_hash = '' WHERE ticket_hash != '';
