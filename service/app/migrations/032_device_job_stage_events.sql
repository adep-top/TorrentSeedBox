-- 032 I1：安装/下载任务五阶段事件时间线（docs/17 §I I1）。
-- 阶段：download（平台下载）/ convert（NSZ→NSP 转换）/ dispatch（票据派发）/
-- install（设备安装）/ cleanup（产物清理）；事件：enter / finish / fail / retry。
-- 口径：
-- - 事件在状态机关键推进点落库（进入/结束/失败/重试）；`meta_json` 仅存非敏感上下文
--   （如 result_code、bytes、convert_mode），绝不存票据/URL/密钥明文；
-- - 旧任务或缺事件由 timeline 视图用既有时间锚点（job created_at/convert_started_at、
--   device_tasks created_at/updated_at/reported_at）派生兜底，响应标 `derived=true`；
--   无法确定的锚点返回 `null` + `note`，不编造时间。
-- 兼容：新增表，既有行为不变。

CREATE TABLE IF NOT EXISTS device_job_stage_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL,
    stage TEXT NOT NULL CHECK (stage IN ('download', 'convert', 'dispatch', 'install', 'cleanup')),
    event TEXT NOT NULL CHECK (event IN ('enter', 'finish', 'fail', 'retry')),
    at INTEGER NOT NULL,
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_device_job_stage_events_job
    ON device_job_stage_events (job_id, stage, id);
