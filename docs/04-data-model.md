# 04 数据模型

使用 SQLite（WAL 模式），所有时间存 UTC ISO8601 字符串或 Unix 时间戳（统一用 Unix 秒）。表名与字段如下。

## catalog_sources（目录源）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | INTEGER PK | |
| name | TEXT | 显示名，如「简体中文目录」 |
| url | TEXT | 远端 URL 或本地文件路径 |
| lang | TEXT | 语言代码，如 `zh_hans`、`en` |
| enabled | INTEGER | 是否启用 |
| etag / last_modified | TEXT | 条件请求缓存 |
| last_synced_at | INTEGER | 上次成功同步时间 |
| last_status | TEXT | `ok` / `error` |
| last_error | TEXT | 最近一次错误信息 |

## games（游戏目录，可重建缓存）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | INTEGER PK | |
| topic_id | TEXT UNIQUE | 目录条目标识 |
| source_id | INTEGER FK | 来源目录 |
| title | TEXT | 原始标题 |
| title_clean | TEXT | 去掉 `[ENG]` 等后缀的展示标题 |
| size_text | TEXT | 原始大小文本，如 `3.29 GB` |
| size_bytes | INTEGER | 解析后的字节数，用于排序/筛选，可为空 |
| btih | TEXT INDEX | 从 magnet 提取的 40 位小写 hex infohash |
| magnet | TEXT | 磁力链接原文 |
| url | TEXT | 原帖地址 |
| year / genre / developer / publisher | TEXT | 元数据 |
| image_format | TEXT | 如 `.NSZ` 及说明 |
| interface_lang / voice_lang | TEXT | 语言 |
| multiplayer | TEXT | 多人信息 |
| cover | TEXT | 封面 URL |
| screenshots_json | TEXT | 截图 URL 数组 |
| description | TEXT | 简介 |
| titles_json | TEXT | 目录中的 `titles` 字段原样保存 |
| first_seen_at / updated_at | INTEGER | 入库与更新时间 |

- `games_fts`：FTS5 虚拟表，索引 `title_clean`、`genre`、`developer`、`description`，用于搜索。
- 切换目录源或重新全量同步时，以「先写临时表、成功后再替换」的方式避免查询到半成品数据；若多个语言目录指向同一 `topic_id` / `btih`，保留一条主记录并合并语言字段。

## tasks（下载 / 做种任务，用户数据）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | INTEGER PK | |
| btih | TEXT UNIQUE | infohash，去重键 |
| topic_id | TEXT | 关联目录条目（可空，直接磁力创建时为空） |
| title | TEXT | 任务名（元数据就绪后用种子名，否则用目录标题） |
| magnet | TEXT | 原始磁力 |
| save_path | TEXT | 相对数据根目录的路径（默认 `<btih>/`） |
| state | TEXT | `queued / fetching_metadata / downloading / seeding / paused / checking / error` |
| wanted | INTEGER | 1 下载+做种，0 仅做种（下载完成或导入） |
| seeding | INTEGER | 是否允许做种 |
| download_limit / upload_limit | INTEGER | 单任务限速，字节/秒，0 表示跟随全局 |
| total_size | INTEGER | 总字节数（元数据就绪后） |
| downloaded_bytes | INTEGER | 已完成字节 |
| uploaded_bytes | INTEGER | 累计上传字节 |
| ratio | REAL | 分享率 |
| error | TEXT | 错误信息 |
| added_at / started_at / completed_at | INTEGER | 时间戳 |
| updated_at | INTEGER | 状态最近更新 |
| share_enabled | INTEGER | 是否有有效分享链接 |
| notes | TEXT | 备注（如导入来源） |

- 运行时不变量：同一 `btih` 只允许一条未删除任务。
- 实时进度与速率不逐秒写库，由内存快照提供，定时回写 `downloaded_bytes / uploaded_bytes / ratio / state`。

## share_links（分享链接）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | INTEGER PK | |
| task_id | INTEGER FK | 所属任务 |
| token | TEXT UNIQUE | 128 bit URL 安全随机串 |
| created_at | INTEGER | |
| expires_at | INTEGER NULL | 过期时间，空为永久 |
| max_downloads | INTEGER NULL | 最大下载次数，空为不限 |
| download_count | INTEGER | 已下载次数（完整响应计数） |
| traffic_bytes | INTEGER | 出站流量累计 |
| password_hash | TEXT NULL | 可选访问密码 |
| enabled | INTEGER | 撤销后置 0 |
| last_access_at | INTEGER | 最近访问 |

## settings（键值）

| key | 示例值 | 说明 |
| --- | --- | --- |
| admin.username / admin.password_hash | — | 管理端账号，初始化时写入 |
| bt.listen_port | `6881` | BT 监听端口（TCP/UDP） |
| bt.dht / pex / lsd / upnp | `true` | 网络发现开关 |
| bt.global_download_limit / global_upload_limit | `0` | 字节/秒，0 不限 |
| bt.max_active_downloads / max_active_seeds | `3` / `0` | 并发任务数，做种不限 |
| bt.seed_after_download | `true` | 下载完成自动做种 |
| bt.min_free_space_gb | `20` | 磁盘保护阈值 |
| catalog.sync_interval_hours | `12` | 自动同步间隔 |
| share.default_expire_days | `0` | 0 为永不过期 |
| share.global_download_limit | `0` | 分享总限速 |

配置项写入 `config.toml`（可被环境变量 `TSB_*` 覆盖），运行时修改后同步写入 settings 表并热应用。敏感值（密码哈希、代理凭据）只通过环境变量或运行目录配置文件提供。

## 目录字段解析规则（摘要）

- `btih`：从 `magnet:?xt=urn:btih:<hash>` 取 hash；40 位 hex 转小写；32 位 base32 转 hex；无法解析的条目跳过磁力操作但仍可在目录中展示。
- `size_bytes`：解析 `3.29 GB` / `780 MB` 之类文本，按 1024 进制换算；解析失败为空。
- `title_clean`：去掉末尾 `[...]` 标签（与 TorrentShopNX 的 `cleanTitle` 逻辑一致）。
- 语言字段：`interface_lang` 里提取 `[ENG]` 等标签用于筛选。