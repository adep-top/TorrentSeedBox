-- 025 E5：单设备访问控制表（docs/17 §E5，设计见 docs/05-api-design.md）。
-- 按「身份 + 设备」授予分级权限：view / transfer / install / danger。
-- 管理员白名单账号全权 bypass；未配置 ACL 的普通/只读账号语义与现状一致（只读、不可写）。
-- 兼容迁移：旧库空表即可，不回填任何授权；既有管理员与生产设备不受影响。
CREATE TABLE IF NOT EXISTS device_acl (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  actor_kind TEXT NOT NULL CHECK (actor_kind IN ('email', 'subject')),
  actor_key TEXT NOT NULL,
  device_id TEXT NOT NULL,
  permissions TEXT NOT NULL DEFAULT '["view"]',
  created_at INTEGER NOT NULL,
  created_by TEXT NOT NULL DEFAULT '',
  UNIQUE (actor_kind, actor_key, device_id)
);
CREATE INDEX IF NOT EXISTS device_acl_device_idx ON device_acl(device_id);
CREATE INDEX IF NOT EXISTS device_acl_actor_idx ON device_acl(actor_kind, actor_key);
