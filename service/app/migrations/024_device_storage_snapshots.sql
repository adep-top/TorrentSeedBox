-- 024 E4：设备 SD 存储轻量快照表（可观测性趋势，docs/17 §E4）。
-- 心跳上报 sd_free/sd_total/sd_mounted 时落一条快照；旧版本心跳不带这些字段时留 NULL（未知）。
-- 历史设备在迁移时回填一条当前快照（取 last_seen_at/created_at），避免趋势空窗；旧数据兼容不变。
CREATE TABLE IF NOT EXISTS device_storage_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id TEXT NOT NULL,
  captured_at INTEGER NOT NULL,
  sd_free INTEGER,
  sd_total INTEGER,
  sd_mounted INTEGER,
  source TEXT NOT NULL DEFAULT 'heartbeat'
);
CREATE INDEX IF NOT EXISTS device_storage_snapshots_device_idx ON device_storage_snapshots(device_id, captured_at);

-- 回填：仅为尚无快照的历史设备补一条当前状态快照，不覆盖后续心跳采集。
INSERT INTO device_storage_snapshots (device_id, captured_at, sd_free, sd_total, sd_mounted, source)
SELECT d.device_id, COALESCE(d.last_seen_at, d.created_at), d.sd_free, d.sd_total, d.sd_mounted, 'migration_backfill'
FROM devices d
WHERE NOT EXISTS (
  SELECT 1 FROM device_storage_snapshots s WHERE s.device_id = d.device_id
);
