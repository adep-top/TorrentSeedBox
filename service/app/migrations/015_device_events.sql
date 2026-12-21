-- 015 D4：设备活动事件表 + 任务重试计数。
-- 事件类型：install_done/install_failed/device_online/device_offline/
-- transfer_done/transfer_failed/screenshot_failed/notify_test/auto_action。
-- 投递结果 delivery：sent/failed/skipped/disabled/unconfigured/deduped/rate_limited/pending。
-- Webhook 地址与 token 只走环境变量/配置文件引用，不入库、不入日志。
CREATE TABLE IF NOT EXISTS device_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id TEXT NOT NULL DEFAULT '',
  event_type TEXT NOT NULL,
  level TEXT NOT NULL DEFAULT 'info' CHECK (level IN ('info', 'warning', 'critical')),
  message TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '{}',
  delivery TEXT NOT NULL DEFAULT 'pending',
  dedup_key TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL,
  delivered_at INTEGER
);
CREATE INDEX IF NOT EXISTS device_events_device_idx ON device_events(device_id, id DESC);
CREATE INDEX IF NOT EXISTS device_events_dedup_idx ON device_events(dedup_key, created_at);

-- 设备任务失败重试计数（自动化规则：失败任务自动重试 N 次）。
ALTER TABLE device_tasks ADD COLUMN retries INTEGER NOT NULL DEFAULT 0;
