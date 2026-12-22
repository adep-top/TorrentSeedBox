-- 017 D23：设备心跳透出 SD 挂载状态与总/剩余空间。
-- 列可空：旧版本心跳不带这些字段，留 NULL 表示「未知」，不覆盖上次探测值。
ALTER TABLE devices ADD COLUMN sd_mounted INTEGER;
ALTER TABLE devices ADD COLUMN sd_free INTEGER;
ALTER TABLE devices ADD COLUMN sd_total INTEGER;
