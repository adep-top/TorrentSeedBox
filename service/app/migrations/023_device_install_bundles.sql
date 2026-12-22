-- 023 E2：合集一键安装（base+patch+DLC）任务与计划项（docs/17 §E2）。
-- 合集复用既有 NSZ 转换 / 票据 / PUSH / install / 续传重试 / 自动清理链路；
-- 每条计划项对应一个 device_download_jobs 行，逐项串行执行、失败隔离可重试。
-- 本迁移只新增表，不改动历史 job/task 口径。

CREATE TABLE IF NOT EXISTS device_install_bundles (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id TEXT NOT NULL,
  name TEXT NOT NULL DEFAULT '',
  torrent_task_id INTEGER,
  source_payload TEXT NOT NULL DEFAULT '{}',
  state TEXT NOT NULL DEFAULT 'queued'
    CHECK (state IN ('queued','installing','done','failed','canceled')),
  summary TEXT NOT NULL DEFAULT '{}',
  error TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  finished_at INTEGER
);
CREATE INDEX IF NOT EXISTS device_install_bundles_device_idx ON device_install_bundles(device_id, id DESC);
CREATE INDEX IF NOT EXISTS device_install_bundles_state_idx ON device_install_bundles(state);

CREATE TABLE IF NOT EXISTS device_bundle_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  bundle_id INTEGER NOT NULL,
  position INTEGER NOT NULL,
  title_id TEXT NOT NULL DEFAULT '',
  file_name TEXT NOT NULL DEFAULT '',
  source_file_rel TEXT NOT NULL DEFAULT '',
  content_type TEXT NOT NULL DEFAULT 'unknown'
    CHECK (content_type IN ('base','patch','dlc','unknown')),
  version INTEGER,
  contents INTEGER,
  state TEXT NOT NULL DEFAULT 'planned'
    CHECK (state IN ('planned','needs_review','skipped','installing','done','failed','canceled','conflict')),
  skip_reason TEXT NOT NULL DEFAULT '',
  result_code INTEGER NOT NULL DEFAULT 0,
  result_msg TEXT NOT NULL DEFAULT '',
  source_sha256 TEXT NOT NULL DEFAULT '',
  product_sha256 TEXT NOT NULL DEFAULT '',
  device_download_job_id INTEGER,
  device_task_id INTEGER,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS device_bundle_items_bundle_idx ON device_bundle_items(bundle_id, position);

-- 合集计划项绑定具体源文件（同一种子内多文件）；空串沿用既有「最大 NSP/NSZ」回退口径。
ALTER TABLE device_download_jobs ADD COLUMN source_file_rel TEXT NOT NULL DEFAULT '';
