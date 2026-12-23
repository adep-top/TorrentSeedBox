-- 028 E5 D48 收口：高风险接口限流共享计数表（docs/17 §E5 D48、docs/05-api-design.md）。
-- 口径：
-- - 限流窗口事件按 `bucket = action|key|device_id` 落库，多进程/多实例共享同一窗口；
-- - 每个事件存时间戳 `ts`（epoch 秒，REAL）；计数前在事务内清理本桶过期事件；
-- - 计数/清理/插入在 `BEGIN IMMEDIATE` 事务内完成，避免并发竞态；
-- - 未调用 configure 的进程仍走进程内存兜底（单测隔离/降级），不依赖本表。
-- 兼容：新增表，既有行为不变。

CREATE TABLE IF NOT EXISTS rate_limit_events (
    bucket TEXT NOT NULL,
    ts REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_rate_limit_events_bucket_ts
    ON rate_limit_events (bucket, ts);
