-- 031 H2：相册全量分层枚举的分片游标持久化（docs/17 §H H2）。
-- walk_cursor JSON：分层遍历队列 / 已访问 / 死目录 / 失败目录 / 阶段与进度计数；
-- 后台分片推进可中断续跑，重启后凭游标恢复，不重复枚举已访问目录。
ALTER TABLE device_media_sync ADD COLUMN walk_cursor TEXT NOT NULL DEFAULT '{}';
