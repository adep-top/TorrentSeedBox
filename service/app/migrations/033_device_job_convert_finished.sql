-- 033 I2 收口：记录 NSZ→NSP 转换完成时间，让健康面板能算出真实转换耗时。
-- 背景：`convert_started_at` 在转换终态会被清空（ETA/派生锚点口径），而健康面板
-- `_aggregate_conversion` 只在 state='done' 且 convert_started_at 非空时统计耗时，
-- 导致真实转换任务永远出不了样本。新增 `convert_finished_at` 在转换完成（流式/整包）
-- 时写入，转换开始时确保 `convert_started_at` 有值并在完成后保留；耗时 =
-- convert_finished_at - convert_started_at，与后续派发/安装耗时解耦。
-- 兼容：仅加列，旧行保持 NULL；聚合对旧行沿用 state='done' + updated_at 兜底。

ALTER TABLE device_download_jobs ADD COLUMN convert_finished_at INTEGER;