-- 027 E5 D49 收口：设备 Token 轮换回滚保留位（docs/17 §E5 D49、docs/15 §13.36）。
-- 口径：
-- - 轮换（rotate）时把上一版 token 的哈希/密文/提示串保留到 prev_* 列，供闭环确认前回滚；
-- - revert 把上一版 token 恢复为当前 token 并清空 prev_*；无 prev 时回滚接口返回 409；
-- - prev_* 仅服务端保存，设备列表/视图/响应明文不回显；审计不落任何 token 明文。
-- 兼容：全部为新增列，旧数据行为不变。

ALTER TABLE devices ADD COLUMN prev_token_enc TEXT NOT NULL DEFAULT '';
ALTER TABLE devices ADD COLUMN prev_token_hash TEXT NOT NULL DEFAULT '';
ALTER TABLE devices ADD COLUMN prev_token_hint TEXT NOT NULL DEFAULT '';
ALTER TABLE devices ADD COLUMN prev_token_rotated_at INTEGER;
