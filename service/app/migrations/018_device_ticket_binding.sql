-- 018 D24：下载/传输票据绑定设备与任务；终态立即撤销并脱敏。
--
-- 背景：D22（迁移 016）已把票据改为只存 SHA-256 哈希。本次补齐票据与
-- device_id / 设备任务（device_task_id）的绑定关系：票据只对对应设备、对应任务有效，
-- 跨设备/跨任务使用一律拒绝；任务进入 done/failed/canceled/timeout 任一终态即撤销哈希并
-- 脱敏关联任务行里的明文 URL/命令。
--
-- 旧库兼容：已签发但关联任务终态的在途票据在本迁移中一并撤销；未完成任务的历史票据
-- 按新 TTL（下载 1h / 传输 2h）由巡检惰性过期清理。

-- 下载票据：补 device_task_id（关联 install 任务），并用已有下载任务回填。
ALTER TABLE device_download_tickets ADD COLUMN device_task_id INTEGER;

UPDATE device_download_tickets
SET device_task_id = (
  SELECT j.device_task_id
  FROM device_download_jobs j
  WHERE j.ticket_hash = device_download_tickets.ticket_hash
  LIMIT 1
)
WHERE device_task_id IS NULL;

-- 传输票据：补 device_task_id（由任务发起传输时回填；当前手工传输为空）。
ALTER TABLE device_transfers ADD COLUMN device_task_id INTEGER;

-- 升级即撤销终态任务关联的在途下载票据（旧票据不再有效）。
DELETE FROM device_download_tickets
WHERE ticket_hash <> ''
  AND ticket_hash IN (
    SELECT j.ticket_hash
    FROM device_download_jobs j
    JOIN device_tasks t ON t.id = j.device_task_id
    WHERE t.state IN ('done', 'failed')
  );
