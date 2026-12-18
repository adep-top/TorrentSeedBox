# 04 数据模型

使用 SQLite（WAL 模式），所有时间存 UTC ISO8601 字符串或 Unix 时间戳（统一用 Unix 秒）。表名与字段如下。

## catalog_sources（上游目录源，可多个）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | INTEGER PK | 导出冲突前缀也引用此值 |
| name | TEXT | 显示名，如「官方中文」「GitLab 镜像」 |
| type | TEXT | `json_url`（远端 JSON）/ `local_file`（本地文件） |
| url | TEXT | 主地址（URL 或文件路径） |
| mirrors_json | TEXT | 可选备用镜像地址数组，按顺序故障转移 |
| lang | TEXT | 语言标签：`zh_hans` / `en` / `ru` / `auto` 等 |
| priority | INTEGER | 聚合优先级，越小越优先；默认按创建顺序递增值 |
| enabled | INTEGER | 是否参与同步与聚合 |
| sync_interval_hours | INTEGER NULL | 空 = 跟随全局间隔 |
| headers_json | TEXT | 可选请求头（如需要鉴权的上游） |
| etag / last_modified | TEXT | 条件请求缓存（最近一次成功抓取的响应头） |
| last_synced_at | INTEGER | 上次成功同步时间 |
| last_status | TEXT | `ok` / `error` / `never` |
| last_error | TEXT | 最近一次错误信息 |
| last_count | INTEGER | 上次成功解析的条目数 |
| cache_path | TEXT | 上次成功抓取的原文缓存路径 |
| created_at / updated_at | INTEGER | 时间戳 |

## games（游戏目录，可重建缓存）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | INTEGER PK | |
| topic_id | TEXT | 主记录的目录条目标识（同一 btih 去重后保留优先级最高的源的值） |
| exported_topic_id | TEXT UNIQUE | 对外发布使用的唯一标识，默认等于 `topic_id`；撞号时为 `src{source_id}-{topic_id}`，保证多次导出稳定 |
| source_id | INTEGER FK | 提供主记录字段的来源源 |
| source_ids_json | TEXT | 所有提供过该游戏的源 id 数组（来源追踪） |
| alt_topic_ids_json | TEXT | 其他源对该游戏的 topic_id 列表 |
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
- 全量同步时以「先写临时表、成功后再替换」的方式避免查询到半成品数据；同一 `btih` 在多个上游出现时保留一条主记录（取优先级最高的源，低优先级源补空字段）。
- `catalog_meta`：单行表，记录当前聚合快照的 `catalog_version`、`built_at`、条目数，以及每个源的贡献计数。

## published_catalogs（对外发布的目录快照）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | INTEGER PK | |
| lang | TEXT | 发布语言，如 `zh_hans` |
| file_name | TEXT | 整包文件名，如 `ZH_Hans_catalog.json` |
| catalog_version | INTEGER | 对应的聚合快照版本 |
| item_count | INTEGER | 条目数 |
| sha256 | TEXT | 整包内容哈希 |
| etag | TEXT | 整包强 ETag |
| diff_sha256 / diff_etag | TEXT | diff 文件哈希与 ETag |
| published_at | INTEGER | 发布时间 |
| access_token | TEXT NULL | 可选访问令牌（开启令牌前缀时有效） |
| enabled | INTEGER | 是否对外提供 |
| public_path | TEXT | 相对发布根目录的路径，如 `/exports/zh_hans/` |

- 每个语言一行当前生效记录；历史版本最多保留最近 N 份快照（默认 2 份）用于回滚，发布时原子替换目录。
- `catalog_tombstones`：记录曾经发布、现已不在目录中的 `topic_id`（含删除时间），用于生成 `catalog_diff.json` 的 `deleted_topic_ids`；若该 `topic_id` 重新出现则移除墓碑。
- 发布内容本身（整包 JSON 与 `catalog_diff.json`）落在 `/exports/{lang}/` 静态文件中，公开请求直接读文件，不查库。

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
| bt.min_free_space_gb | `50` | 磁盘保护阈值；低于阈值暂停新任务并提示，v1 不自动删数据 |
| catalog.sync_interval_hours | `12` | 自动同步间隔（各源可单独覆盖） |
| catalog.default_lang | `zh_hans` | `lang=auto` 源与默认发布使用的语言；v1 仅启用中文目录 |
| publish.enabled | `true` | 是否对外发布目录源 |
| publish.public_base_url | `http://<Mac mini 固定 LAN IP>:8080` | 展示给客户端的完整地址前缀 |
| publish.languages | `["zh_hans"]` | 发布哪些语言目录（v1 仅 `zh_hans`） |
| publish.access_token_enabled | `false` | 是否启用 `/c/{token}/{lang}/...` 令牌前缀；默认关闭，公网暴露时开启 |
| publish.access_token | 随机串 | 令牌值（可通过环境变量 `TSB_PUBLISH_TOKEN` 指定） |
| publish.auto_publish | `true` | 聚合结果变化后自动重新发布 |
| share.default_expire_days | `0` | 0 为永不过期 |
| share.global_download_limit | `0` | 分享总限速 |

配置项写入 `config.toml`（可被环境变量 `TSB_*` 覆盖），运行时修改后同步写入 settings 表并热应用。敏感值（密码哈希、代理凭据）只通过环境变量或运行目录配置文件提供。

## 目录字段解析规则（摘要）

- `btih`：从 `magnet:?xt=urn:btih:<hash>` 取 hash；40 位 hex 转小写；32 位 base32 转 hex；无法解析的条目跳过磁力操作但仍可在目录中展示。
- `size_bytes`：解析 `3.29 GB` / `780 MB` 之类文本，按 1024 进制换算；解析失败为空。
- `title_clean`：去掉末尾 `[...]` 标签（与 TorrentShopNX 的 `cleanTitle` 逻辑一致）。
- 语言字段：`interface_lang` 里提取 `[ENG]` 等标签用于筛选。

## 对外发布字段映射（与 TorrentShopNX 客户端对齐）

导出的每个游戏对象按客户端 `Game::from_json` 字段输出，全部透传上游原值：

| 输出字段 | 来源 / 说明 |
| --- | --- |
| title / size / magnet / url / year / genre / developer / publisher / image_format / interface_lang / voice_lang / languages / cover / description / multiplayer / title_id / update_version / version / titles / is_romset / content_type | 主记录原值；低优先级源可补空 |
| screenshots | 字符串数组 |
| topic_id | 使用 `exported_topic_id`，保证唯一且多次导出一致 |

导出文件名与语言键映射：

| 语言标签 | 文件名 | 客户端语言键（diff 中的 key） |
| --- | --- | --- |
| `zh_hans` | `ZH_Hans_catalog.json` | `zh_hans` |
| `zh_hant` | `ZH_Hant_catalog.json` | 客户端识别为 `CUSTOM`（回退 `ru`） |
| `en` | `EN_catalog.json` | `en` |
| `ru` | `RU_catalog.json` | `ru` |
| `es` / `fr` / `de` / `it` | `ES_catalog.json` 等 | 对应小写 |
| `pt_br` | `PT_BR_catalog.json` | `pt_br` |

- diff 的 `added_or_updated` 同时写入所有已发布语言的 key（每个语言目录下内容对应该语言），确保客户端无论用哪个语言键查询都能取到。