-- N1 设备时钟偏差留档：device_tasks 增 clock_offset_sec = server now − device_now（秒，带符号），
-- 在任务回包时按设备上报的 device_now 计算；旧行 / 旧固件（无 device_now）保持 NULL，不回填。
-- 偏差超过 ±1h 的样本按 L1 既有策略整条丢弃（锚点连同 offset 都不写），不制造假数据。
ALTER TABLE device_tasks ADD COLUMN clock_offset_sec REAL;
