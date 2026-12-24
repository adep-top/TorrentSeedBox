-- L1 真实「拾取」锚点：设备 v49+ 在真正取走任务时上报 picked_at（epoch 秒），
-- 平台据此计算 派发→拾取 / 拾取→回包；缺 picked_at 的旧行保持 NULL，
-- 聚合回退 updated_at 代理锚点并在 note 里明示（不回填、不造假）。
ALTER TABLE device_tasks ADD COLUMN picked_at INTEGER;
-- 顺带记录设备端上报的轮询间隔 poll_gap（上次回包到本次取任务的秒数），
-- 仅用于验证空闲退避是否符合预期；旧行/旧固件为 NULL。
ALTER TABLE device_tasks ADD COLUMN poll_gap_sec INTEGER;
