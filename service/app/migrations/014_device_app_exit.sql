-- 014 D2：设备任务 action 白名单扩展 `app_exit`（退出当前游戏）。
-- SQLite 不能 ALTER CHECK 约束，按 012 口径重建 device_tasks 并复制既有数据。
CREATE TABLE IF NOT EXISTS device_tasks_v3 (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id TEXT NOT NULL,
  action TEXT NOT NULL DEFAULT 'install'
    CHECK (action IN ('install','note','reboot','shutdown','power_info','app_list','app_uninstall','app_exit','fs_list','fs_tree','fs_delete','fs_mkdir','fs_move','album_list','screenshot')),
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
INSERT INTO device_tasks_v3 (id, device_id, action, title_id, title, nsp_url, params, command, state, result_code, result_msg, detail, created_at, updated_at, reported_at)
  SELECT id, device_id, action, title_id, title, nsp_url, params, command, state, result_code, result_msg, detail, created_at, updated_at, reported_at FROM device_tasks;
DROP TABLE device_tasks;
ALTER TABLE device_tasks_v3 RENAME TO device_tasks;
CREATE INDEX IF NOT EXISTS device_tasks_device_idx ON device_tasks(device_id, id DESC);
CREATE INDEX IF NOT EXISTS device_tasks_state_idx ON device_tasks(state);
