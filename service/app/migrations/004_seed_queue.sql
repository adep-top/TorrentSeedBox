-- 004 做种并发上限：因 bt.max_active_seeds 自动暂停等待做种槽位的任务标记（0 普通/用户暂停，1 等待槽位可自动恢复）
ALTER TABLE tasks ADD COLUMN auto_paused INTEGER NOT NULL DEFAULT 0;
