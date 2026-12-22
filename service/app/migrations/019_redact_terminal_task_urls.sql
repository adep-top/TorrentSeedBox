-- 019 一次性回刷：r61 之前已终态 install/download 任务行里遗留的明文下载票据 URL 脱敏。
--
-- 背景：D22（迁移 016）起新签发票据只存哈希；D24（迁移 018）补齐全终态撤销脱敏。
-- 但 r61 之前已终态的历史 install 任务（#7–#12 类）在库内仍保留明文 nsp_url / command，
-- 未随主链路回刷。本迁移做一次性清理，口径与 `app/devices.py` 的 `_redact_terminal_fields` 一致。
--
-- 边界：只动 `state ∈ ('done','failed')` 的终态行；在途 / 未完成任务的明文按任务生命周期
-- 由主链路（终态撤销 / 过期巡检）脱敏，不在此列。非 HTTP 文本（`APP EXIT` / `ALBUM LIST` /
-- `SHUTTING DOWN` 等）保持原样，不误伤。

-- nsp_url 为 HTTP(S) 票据直链的终态任务 → 整列置 <redacted>（标题/TitleID 在其他列保留）。
UPDATE device_tasks
SET nsp_url = '<redacted>'
WHERE state IN ('done', 'failed')
  AND (nsp_url LIKE 'http://%' OR nsp_url LIKE 'https://%');

-- command 为 `PUSH <票据 URL> <目标路径>` 的终态安装任务 → 整列置 <redacted>。
UPDATE device_tasks
SET command = '<redacted>'
WHERE state IN ('done', 'failed')
  AND (command LIKE 'PUSH http://%' OR command LIKE 'PUSH https://%');
