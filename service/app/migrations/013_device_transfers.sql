-- 013 D1：设备文件传输票据（upload=设备→平台，download=平台→设备；设计见 docs/15 §13.12 / docs/17 §D1）
-- 票据明文仅在创建响应与设备待办负载中下发一次，库内只存 SHA-256 哈希；过期与重放由服务端校验。
CREATE TABLE IF NOT EXISTS device_transfers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id TEXT NOT NULL,
  direction TEXT NOT NULL CHECK (direction IN ('upload', 'download')),
  ticket_hash TEXT NOT NULL,
  device_path TEXT NOT NULL,
  file_name TEXT NOT NULL DEFAULT '',
  size INTEGER NOT NULL DEFAULT 0,
  progress INTEGER NOT NULL DEFAULT 0,
  sha256 TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'queued'
    CHECK (state IN ('queued', 'downloading', 'uploading', 'done', 'failed', 'canceled')),
  error TEXT NOT NULL DEFAULT '',
  created_by TEXT NOT NULL DEFAULT '',
  staged_path TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS device_transfers_device_idx ON device_transfers(device_id, id DESC);
CREATE INDEX IF NOT EXISTS device_transfers_state_idx ON device_transfers(state);
