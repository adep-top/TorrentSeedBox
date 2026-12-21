-- 010 设备接入与远程下发队列（B6 阶段 1，平台侧骨架；设备端轮询协议见 docs/15 §12）
-- 设备表：设备主动出站注册，独立设备 token（存哈希，明文仅注册响应返回一次）
CREATE TABLE IF NOT EXISTS devices (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id TEXT NOT NULL UNIQUE,
  token_hash TEXT NOT NULL,
  hostname TEXT NOT NULL DEFAULT '',
  firmware TEXT NOT NULL DEFAULT '',
  capabilities TEXT NOT NULL DEFAULT '[]',
  created_at INTEGER NOT NULL,
  last_seen_at INTEGER,
  status TEXT NOT NULL DEFAULT 'online' CHECK (status IN ('online', 'offline'))
);

-- 下发任务队列：平台 admin 分发，设备出站轮询领取并回写结果
CREATE TABLE IF NOT EXISTS device_tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id TEXT NOT NULL,
  action TEXT NOT NULL DEFAULT 'install' CHECK (action IN ('install', 'note')),
  title_id TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  nsp_url TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'dispatched'
    CHECK (state IN ('dispatched', 'downloading', 'installing', 'done', 'failed')),
  result_code INTEGER NOT NULL DEFAULT 0,
  result_msg TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '{}',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  reported_at INTEGER
);
CREATE INDEX IF NOT EXISTS device_tasks_device_idx ON device_tasks(device_id, id DESC);
CREATE INDEX IF NOT EXISTS device_tasks_state_idx ON device_tasks(state);
