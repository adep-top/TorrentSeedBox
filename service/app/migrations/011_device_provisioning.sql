-- 011 预配设备与机器状态上报（B6 阶段 1.5，设计见 docs/15 §13）
-- 平台先建设备与 token，设备拿 remote.conf 出站心跳后自动上线；保留自注册链路（source='self'）。
ALTER TABLE devices ADD COLUMN name TEXT NOT NULL DEFAULT '';
ALTER TABLE devices ADD COLUMN source TEXT NOT NULL DEFAULT 'self';
ALTER TABLE devices ADD COLUMN token_enc TEXT NOT NULL DEFAULT '';
ALTER TABLE devices ADD COLUMN token_hint TEXT NOT NULL DEFAULT '';
ALTER TABLE devices ADD COLUMN token_rotated_at INTEGER;
ALTER TABLE devices ADD COLUMN machine_state TEXT NOT NULL DEFAULT 'unknown';
ALTER TABLE devices ADD COLUMN foreground_title_id TEXT NOT NULL DEFAULT '';
ALTER TABLE devices ADD COLUMN foreground_title TEXT NOT NULL DEFAULT '';
ALTER TABLE devices ADD COLUMN battery INTEGER;
ALTER TABLE devices ADD COLUMN charging INTEGER;
ALTER TABLE devices ADD COLUMN storage_free INTEGER;
ALTER TABLE devices ADD COLUMN uptime_s INTEGER;
ALTER TABLE devices ADD COLUMN state_updated_at INTEGER;
ALTER TABLE devices ADD COLUMN created_by TEXT NOT NULL DEFAULT '';