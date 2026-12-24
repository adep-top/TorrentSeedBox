-- K1 固件维度通道延迟：任务插入时从 devices.firmware 快照设备固件版本。
-- 旧行保持 NULL（聚合时归入 unknown 单列），不回填、不造假。
ALTER TABLE device_tasks ADD COLUMN device_firmware TEXT;
