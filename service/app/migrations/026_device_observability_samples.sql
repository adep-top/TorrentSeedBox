-- 026 E4 收口：转换峰值内存采样、传输秒级轻量快照、存储日聚合（docs/17 §E4 D43/D44/D45）。
-- 口径：
-- - 转换任务在开始/进度回调/结束处采样进程 RSS（ru_maxrss），落峰值；历史空窗保持 NULL，不回填伪造。
-- - 传输进度按最小间隔（2s）落轻量快照点，供速率曲线；未采样过的传输无快照，不插值。
-- - 存储原始心跳快照保留近期窗口；超过保留期的旧快照按天聚合进 device_storage_daily，长周期趋势读日聚合。
-- 兼容：全部为新增列/新增表，旧数据行为不变。

ALTER TABLE device_download_jobs ADD COLUMN peak_memory_rss INTEGER;
ALTER TABLE device_download_jobs ADD COLUMN memory_sampled_at INTEGER;

CREATE TABLE IF NOT EXISTS device_transfer_samples (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  transfer_id INTEGER NOT NULL,
  captured_at INTEGER NOT NULL,
  bytes INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS device_transfer_samples_transfer_idx ON device_transfer_samples(transfer_id, captured_at);

CREATE TABLE IF NOT EXISTS device_storage_daily (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id TEXT NOT NULL,
  day TEXT NOT NULL,
  free_min INTEGER,
  free_avg INTEGER,
  free_max INTEGER,
  sd_total INTEGER,
  point_count INTEGER NOT NULL DEFAULT 0,
  aggregated_at INTEGER NOT NULL,
  UNIQUE(device_id, day)
);
CREATE INDEX IF NOT EXISTS device_storage_daily_device_idx ON device_storage_daily(device_id, day);
