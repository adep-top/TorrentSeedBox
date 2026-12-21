-- 012 设备远程控制动作扩展 + 磁力链下载并推送流水线
-- 1) device_tasks 扩展 action 白名单，新增 command（设备端直接执行）与 payload（原始参数）
CREATE TABLE IF NOT EXISTS device_tasks_v2 (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id TEXT NOT NULL,
  action TEXT NOT NULL DEFAULT 'install'
    CHECK (action IN ('install','note','reboot','shutdown','power_info','app_list','app_uninstall','fs_list','fs_tree','fs_delete','fs_mkdir','fs_move','album_list','screenshot')),
  title_id TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  nsp_url TEXT NOT NULL DEFAULT '',
  params TEXT NOT NULL DEFAULT '{}',
  command TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'dispatched'
    CHECK (state IN ('dispatched','downloading','installing','done','failed')),
  result_code INTEGER NOT NULL DEFAULT 0,
  result_msg TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '{}',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  reported_at INTEGER
);
INSERT INTO device_tasks_v2 (id, device_id, action, title_id, title, nsp_url, state, result_code, result_msg, detail, created_at, updated_at, reported_at)
  SELECT id, device_id, action, title_id, title, nsp_url, state, result_code, result_msg, detail, created_at, updated_at, reported_at FROM device_tasks;
DROP TABLE device_tasks;
ALTER TABLE device_tasks_v2 RENAME TO device_tasks;
CREATE INDEX IF NOT EXISTS device_tasks_device_idx ON device_tasks(device_id, id DESC);
CREATE INDEX IF NOT EXISTS device_tasks_state_idx ON device_tasks(state);

-- 2) 磁力链 -> 平台下载 -> 生成设备安装任务
CREATE TABLE IF NOT EXISTS device_download_jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id TEXT NOT NULL,
  torrent_task_id INTEGER NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  title_id TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'downloading'
    CHECK (state IN ('downloading','dispatching','dispatched','done','failed')),
  device_task_id INTEGER,
  ticket TEXT NOT NULL DEFAULT '',
  file_name TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS device_download_jobs_device_idx ON device_download_jobs(device_id, id DESC);
CREATE INDEX IF NOT EXISTS device_download_jobs_state_idx ON device_download_jobs(state);

-- 3) 设备下载票据：短期有效的匿名文件访问（供 Switch PUSH 拉取 NSP）
CREATE TABLE IF NOT EXISTS device_download_tickets (
  ticket TEXT PRIMARY KEY,
  device_id TEXT NOT NULL,
  file_path TEXT NOT NULL,
  file_name TEXT NOT NULL DEFAULT '',
  size INTEGER NOT NULL DEFAULT 0,
  expires_at INTEGER NOT NULL,
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS device_download_tickets_expires_idx ON device_download_tickets(expires_at);
