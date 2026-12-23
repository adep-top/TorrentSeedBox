# D41 历史 device_crash deduped 行治理 — 证据（2026-12-23 20:23 CST）

## 口径

- 工具：`tools/prune_device_events.py`（仅依赖 Python 标准库 sqlite3）。
- 只清理 `event_type='device_crash'` 且 `delivery='deduped'` 的历史重复行；
  全部 `sent` 行、其他投递结果、其他事件类型（含 `device_crash_parse_failed`）原样保留。
- 按 `dedup_key` 分组，每组保留最近 N 条 deduped（`--keep-recent`，本轮 5）；
  默认 dry-run，`--apply` 才写库；apply 前自动整库备份（SQLite backup API），
  审计写入既有 `audit_logs`（`action='device.events_prune'`），只记口径/计数/备份路径，
  不落消息、摘要、URL、IP 等敏感内容。

## 文件

- `baseline-stats.txt`：apply 前只读快照（SSH→容器 sqlite3 ro）。
- `apply-run.txt`：dry-run 计划 + apply 执行输出（备份路径、删除数、审计 id）。
- `post-stats.txt`：apply 后只读复核快照。

## 生产结果（设备 `sw-qodznsrvkt`，单 dedup_key `…f14fe3ef76ad`）

| 指标 | apply 前 | apply 后 |
| --- | --- | --- |
| device_events 总行数 | 489 | 225 |
| device_crash / sent | 11 | 11（id 不变） |
| device_crash / deduped | 269 | 5（保留最近，id 538–542） |
| device_crash_parse_failed | 0 | 0 |
| 非崩溃事件 | 209 | 209（分类计数不变） |

- 删除：264 行；备份：`/var/lib/torrentseedbox/config/app.db.prune-20261223-122315.bak`
  （76,800,000 B；备份库内 489 行 / 11 sent / 269 deduped，自包含无 WAL 残留）。
- 审计：`audit_logs` id=137，actor `ops-cli`，detail `{scope, device, keep_recent:5,
  delete_count:264, backup_path, dry_run:false}`。
- 设备复核：online、`firmware=v46`，心跳 `last_seen_at` 在 apply 前后持续推进；
  `/healthz` 仍为 `r89/03b726e`（本轮无应用运行时代码改动，未重新部署）。
- settings 三项 automation 未变：`retry_failed=false`、`max_retries=1`、
  `timeout_cleanup_sec=3600`、`on_install_done_action=none`。
- 本轮未关机/未重启设备、未删正式游戏、未触碰 Boomerang、未轮换设备 token。

## 门禁（本机）

- pytest **447 passed**（基线 438 + 新增 9 例 `test_prune_device_events.py`）；
- ruff 新增文件全过；前端 `bun run build` 成功；readonly e2e（`TMPDIR=service/.tmp-e2e`）全过。
