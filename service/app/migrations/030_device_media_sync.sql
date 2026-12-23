-- 030 G3：设备媒体素材增量同步（平台侧；设备端只读/下载，不写/删设备文件）。
-- 游标与清单持久化在 SQLite；归档文件落在 data_dir/media-sync/<device_id>/，不入库二进制。
-- device_media_sync：每设备一条同步运行状态与游标（重启后恢复，不重复拉取）。
CREATE TABLE IF NOT EXISTS device_media_sync (
  device_id TEXT PRIMARY KEY,
  state TEXT NOT NULL DEFAULT 'idle'
    CHECK (state IN ('idle', 'running', 'done', 'failed', 'cleared')),
  last_cursor INTEGER NOT NULL DEFAULT 0,        -- 最近一次成功完成同步的 epoch 游标
  last_sync_at INTEGER NOT NULL DEFAULT 0,
  last_summary TEXT NOT NULL DEFAULT '{}',     -- JSON：新增/跳过/失败/字节/原因/耗时
  pending_count INTEGER NOT NULL DEFAULT 0,
  error TEXT NOT NULL DEFAULT '',
  updated_at INTEGER NOT NULL
);

-- device_media_items：素材清单（去重幂等：同设备同来源路径唯一）。
-- state: pending 待拉取 / synced 已归档 / skipped 跳过（超限等）/ failed 失败。
CREATE TABLE IF NOT EXISTS device_media_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id TEXT NOT NULL,
  source_path TEXT NOT NULL,                    -- 设备侧绝对路径（只读来源）
  rel_path TEXT NOT NULL DEFAULT '',            -- 归档相对路径（相对归档根，已做越界校验）
  file_name TEXT NOT NULL,
  ext TEXT NOT NULL DEFAULT '',
  size INTEGER NOT NULL DEFAULT 0,
  sha256 TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'pending'
    CHECK (state IN ('pending', 'synced', 'skipped', 'failed')),
  transfer_id INTEGER NOT NULL DEFAULT 0,      -- 关联 device_transfers.id（设备→平台上传通道）
  error TEXT NOT NULL DEFAULT '',
  sync_at INTEGER NOT NULL DEFAULT 0,
  last_seen_at INTEGER NOT NULL DEFAULT 0,
  UNIQUE (device_id, source_path)
);
CREATE INDEX IF NOT EXISTS device_media_items_device_idx ON device_media_items(device_id, state);
