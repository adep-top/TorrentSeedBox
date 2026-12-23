# 04 数据模型（v2）

数据分两套，职责不重叠：

- **Hub 数据库**（adep 的 SQLite/PostgreSQL）：平台资源与生命周期元数据——节点、Service、Release、Instance、Volume、BuildJob、端口映射、事件。**不存游戏、任务、分享内容或种子文件。**
- **TorrentSeedBox Service SQLite**（位于节点 Volume，WAL 模式）：业务唯一真源——上游目录源、聚合目录缓存、任务、分享链接、设置。

所有时间统一 Unix 秒（UTC）。

## 一、Hub 数据表（adep 新增域）

### nodes（工作节点）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | TEXT PK | 节点 ID（Agent 生成或 Hub 分配） |
| project_id | TEXT | 所属项目 |
| name | TEXT | 显示名，如 `nas-01` |
| token_hash | TEXT | 加入/节点令牌哈希（仅创建时显示明文一次） |
| labels_json | TEXT | 标签，如 `disk=large`、`arch=amd64`、`builder=true`、`ipv6=true` |
| arch / os / docker_version | TEXT | 主机信息 |
| cpu_cores / memory_mb | INTEGER | 资源快照 |
| disk_total_gb / disk_free_gb | REAL | 数据盘容量与剩余 |
| ipv6_addresses_json | TEXT | NAS 全局 IPv6 地址与可用端口（Agent 周期采集/变化时上报，供 Hub 生成 `direct_url` 与 `X-Adep-Direct-Base`） |
| status | TEXT | `pending / online / offline / cordoned / draining` |
| last_heartbeat_at | INTEGER | 最近心跳 |
| revision | INTEGER | 期望状态版本（对账用） |
| created_at / updated_at | INTEGER | 时间戳 |

- `node_events`：注册、上下线、标签变更、令牌轮换等审计事件。

### services / service_releases / service_instances / service_ports / service_events

| 表 | 关键字段 | 说明 |
| --- | --- | --- |
| services | id、project_id、name、desired_revision、current_release_id、placement_json（node/labels）、status、deleted_at、created_at/updated_at | 一个 Service 的期望声明与当前指针；实际 status：`draft / deploying / running / unhealthy / failed / stopped`（1a 已写入 `draft`/`deploying`，`running/failed/stopped/unhealthy` 由对账回写；清债 D2 新增 `unhealthy` 与软删 `deleted_at`：`stop` → `desiredState=stopped`，`DELETE` → `deleted_at` 非空且 `status=stopped`，列表/详情隐藏，期望态剔除） |
| service_releases | id、service_id、revision、image_ref、image_digest、command_json、ports_json、volumes_json、resources_json、env_json（仅非敏感配置）、secret_refs_json（仅引用名，如 `["ADEP_GATEWAY_SECRET"]`）、healthcheck_json、restart_policy、created_at | 不可变版本（`(service_id, revision)` 唯一），支持回滚；镜像由 Agent 本地构建时 `image_ref` 为本地 tag |
| service_instances | id、project_id、service_id、node_id、release_id、revision、container_name、container_id、image、docker_state、status、error、hub_revision、observed_at、created_at/updated_at | 由 Agent `current_state` 回报 upsert，`(service_id, node_id)` 唯一；实际 `status`：`running / stopped / created / failed / skipped / unknown / unhealthy`（`unhealthy` 为清债 D2 健康探活失败状态，`error` 记「健康检查失败（GET ...）：原因」；原文档列出的 pending/starting/unreachable 未采用） |
| service_ports | id、instance_id、name、position、container_port、protocol（`http/tcp/udp`）、exposure、public_port、enabled | **实际按 `instance_id` + `position` 组织**（每次回报按当前 Release 的 ports 全量替换，先删后插，无唯一索引），不是按 `service_id` 直接关联；`probe_status/probe_at` 仍未实现（清债 D2 探活结果记在 `service_instances.status` / `services.status`，不写端口级字段） |
| service_events | id、service_id、type（`declared/deploy_requested/rollback_requested/stop_requested/restart_requested/delete_requested/reconcile_reported/health_check_failed/health_recovered/...`）、payload_json、created_at | 审计与排障 |

### volumes

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | TEXT PK | Volume ID |
| project_id | TEXT | 所属项目（FK cascade） |
| service_id | TEXT | 所属 Service（FK cascade）；卷归属到 Service，不单独建挂载表（挂载路径见 `service_releases.volumes_json`） |
| name | TEXT | 卷名，如 `torrentseedbox`（`(service_id, name)` 唯一，软删账本 `revive`） |
| node_id | TEXT NULL | 最近上报/删除操作的节点 |
| size_bytes / file_count | INTEGER | 最近用量（Agent 上报，缺省 0） |
| status | TEXT | `active / trash / deleting / deleted` |
| used_at | TIMESTAMP NULL | 用量采样时间 |
| created_at / updated_at / deleted_at | TIMESTAMP | 时间戳；移入回收目录时记 `deleted_at` |

### build_jobs / build_logs

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | TEXT PK | 构建任务 ID |
| project_id | TEXT | 归属（实际 schema 未含 service_id / release_id 列；与 Service 的关联由调用方/后续单元补，如需要） |
| node_id | TEXT NULL | 执行构建的 Agent 节点（派发/开始时写入） |
| image_ref | TEXT | 目标镜像引用（如 `adep/torrentseedbox:r1`） |
| dockerfile / platform / target | TEXT | 相对构建上下文的 Dockerfile 路径（空 = 默认）；平台（默认 `linux/amd64`）；多阶段 target（可选） |
| no_cache | BOOLEAN | 禁用构建缓存 |
| build_args_json / labels_json | TEXT | 非敏感构建参数（敏感键名在服务层拒绝）/ 镜像标签 |
| status | TEXT | 实际：`queued / running / succeeded / failed / cancelled` |
| image_id / error | TEXT NULL | 成功后的镜像 ID（`sha256:...`）/ 失败或取消原因（脱敏摘要） |
| source_size_bytes | INTEGER | 源码归档字节数 |
| started_at / finished_at / created_at | INTEGER | 时间；源码归档本体落 Hub 数据目录 `<DATA_DIR>/builds/<buildId>.tar`，不入库、不入日志 |

- `build_logs`：只追加构建日志，`build_id`、`seq`（每 build 从 1 递增，`(build_id, seq)` 唯一）、`stream`（`stdout/stderr/system`）、`line`。原文档的 `log_tail` / `timeout_sec` / `platforms_json` / `release_id` 字段未采用。

### 配置与密钥（不在 DB 明文保存）

- **Phase 1a 共享密钥方案（2026-12-19 审查决定）**：Hub 环境变量/secret 文件 `BOX_GATEWAY_SECRET` 与 Agent 环境变量/secret 文件 `ADEP_GATEWAY_SECRET` 配置为同一个值，缺失即 fail loud；Agent 仅在 Service 的 `secretRefs` 含 `ADEP_GATEWAY_SECRET` 时把该值注入容器环境变量（`SENSITIVE_ENV_RE` 对该白名单名放行）。**不在 Hub 为每个 Service 生成/轮换 `gateway_secret`**（Phase 2 再引入）；secret 值不写库、不写日志、不入仓库。
- Agent 节点密钥保存在节点本地（默认 `~/.config/adep-agent/state.json`，容器内对应挂载目录）；Hub 只存 `sha256` 摘要（`nodes.token_hash`）。
- 阿里云域名证书与边缘配置由现有 1Panel OpenResty 管理；环境变量与配置文件引用原则不变。

## 二、TorrentSeedBox Service SQLite 表

位于 Volume：`config/app.db`。

### catalog_sources（上游目录源，可多个）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | INTEGER PK | 导出冲突前缀也引用此值 |
| name | TEXT | 显示名，如「官方中文」「镜像源」 |
| type | TEXT | `json_url`（远端 JSON）/ `local_file`（本地文件） |
| url | TEXT | 主地址（URL 或相对路径） |
| mirrors_json | TEXT | 可选备用镜像地址数组，顺序故障转移 |
| lang | TEXT | 语言标签：`zh_hans` / `en` / `ru` / `auto` 等 |
| priority | INTEGER | 聚合优先级，越小越优先 |
| enabled | INTEGER | 是否参与同步与聚合 |
| sync_interval_hours | INTEGER NULL | 空 = 跟随全局 |
| headers_json | TEXT | 可选请求头（敏感值建议引用环境变量） |
| etag / last_modified | TEXT | 条件请求缓存 |
| last_synced_at | INTEGER | 上次成功同步时间 |
| last_status | TEXT | `ok / error / never` |
| last_error | TEXT | 最近一次错误信息 |
| last_count | INTEGER | 上次成功解析条目数 |
| cache_path | TEXT | 上次成功抓取的原文缓存路径 |
| created_at / updated_at | INTEGER | 时间戳 |

### games（目录缓存，可重建）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | INTEGER PK | |
| topic_id | TEXT | 主记录的目录条目标识 |
| exported_topic_id | TEXT UNIQUE | 对外发布唯一标识；撞号时为 `src{source_id}-{topic_id}`，多次导出稳定 |
| source_id | INTEGER | 主记录来源源 id |
| source_ids_json | TEXT | 提供过该游戏的所有源 id |
| alt_topic_ids_json | TEXT | 其他源的 topic_id 列表 |
| title / title_clean | TEXT | 原始标题 / 清理后展示标题 |
| size_text / size_bytes | TEXT / INTEGER | 原始大小文本与解析后的字节数 |
| btih | TEXT INDEX | 从 magnet 提取的 40 位小写 hex |
| magnet | TEXT | 磁力链接原文 |
| url | TEXT | 原帖地址 |
| year / genre / developer / publisher | TEXT | 元数据 |
| image_format / interface_lang / voice_lang / multiplayer | TEXT | 元数据 |
| cover | TEXT | 封面 URL |
| screenshots_json | TEXT | 截图数组 |
| description | TEXT | 简介 |
| titles_json | TEXT | `titles` 字段原样保存 |
| lang | TEXT | 主记录语言（源 `lang`；`auto` 取 `catalog.default_lang`），发布按语言过滤 |
| raw_json | TEXT | 上游条目原文 JSON（发布原样透传，仅把 `topic_id` 替换为 `exported_topic_id`） |
| first_seen_at / updated_at | INTEGER | 入库与更新时间 |

- `games_fts`：FTS5 虚拟表，索引 `title_clean`、`genre`、`developer`、`description`。
- 全量同步用临时表替换，避免查询半成品；同一 `btih` 跨源去重（高优先级主记录 + 低优先级补空）。
- `catalog_meta`：单行表，记录 `catalog_version`、`built_at`、条目数、各源贡献计数与 `content_hash`（聚合内容 SHA-256，变化才自增 `catalog_version`）。

### published_catalogs / catalog_tombstones

| 表 | 关键字段 | 说明 |
| --- | --- | --- |
| published_catalogs | id、lang、file_name、catalog_version、item_count、sha256、etag、diff_sha256、diff_etag、published_at、access_token、enabled、public_path | 每语言一行当前生效记录；保留最近 N 份快照用于回滚 |
| catalog_tombstones | topic_id、deleted_at | 曾发布、当前不存在的 topic_id，用于 diff 的 `deleted_topic_ids`；重新出现则删除墓碑 |
| published_topics | lang、topic_id | （迁移 002 内部表）每语言最近一次成功发布的 `exported_topic_id` 集合，用于计算墓碑删除；不作为对外接口 |

- `published_catalogs` 以 `(lang)` 唯一索引保存每语言当前生效记录；`catalog_diff.json` 结构为 `{"version":1,"deleted_topic_ids":[...],"added_or_updated":{"<langKey>":[全量...]}}`（不含时间戳，内容不变时文件字节与 ETag 稳定）；`catalog_releases` 保存每版 `topics_json`（topic_id→条目内容哈希前 16 位）与 `diff_etag`，用于按客户端 `If-None-Match` 命中历史版本生成增量 diff（保留近 `publish.keep_releases` 版，默认 5）。

- 发布文件落在 `exports/{lang}/` 静态文件，公开请求直接读文件，不查库。

### tasks（下载 / 做种任务，用户数据）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | INTEGER PK | |
| btih | TEXT UNIQUE | infohash，去重键 |
| topic_id | TEXT NULL | 关联目录条目（直接磁力创建为空） |
| title | TEXT | 任务名（元数据就绪后用种子名，否则目录标题） |
| magnet | TEXT | 原始磁力 |
| save_path | TEXT | 相对数据根目录路径（默认 `data/<btih>/`，实际数据目录 `<data-root>/data/<btih>/`；导入任务为 `data/` 下已有子目录如 `data/imports/<name>/`） |
| state | TEXT | `queued / fetching_metadata / downloading / seeding / paused / checking / error`；`queued` 表示下载排队等待活跃下载槽位（`bt.max_active_downloads` 已满时新建/恢复的任务进入，引擎处于暂停态，槽位释放或上限调整后按加入顺序自动恢复；对外视图另返回 1 起始的 `queue_position`） |
| wanted / seeding | INTEGER | 1 下载+做种 / 0 仅做种；是否允许做种 |
| auto_paused | INTEGER | 迁移 004 新增：因 `bt.max_active_seeds` 做种槽位已满被自动暂停时为 1（等待槽位，可在释放后自动恢复）；用户手工暂停为 0 |
| download_limit / upload_limit | INTEGER | 单任务限速字节/秒，0 跟随全局 |
| total_size / downloaded_bytes / uploaded_bytes | INTEGER | 进度与流量 |
| ratio | REAL | 分享率 |
| error | TEXT | 错误信息 |
| added_at / started_at / completed_at / updated_at | INTEGER | 时间戳 |
| share_enabled | INTEGER | 是否有有效分享链接 |
| notes | TEXT | 备注（导入来源：`import:<save_path>`，`seed_mode` 时追加 ` (seed_mode)`） |

- 同一 `btih` 只允许一条未删除任务；实时速率/进度存内存快照，约 15 秒回写一次。

### share_links（分享链接）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | INTEGER PK | |
| task_id | INTEGER FK | 所属任务 |
| token | TEXT UNIQUE | 128 bit URL 安全随机串 |
| created_at / expires_at | INTEGER | 过期时间为空表示永久 |
| max_downloads / download_count | INTEGER | 最大下载次数（空不限）与计数 |
| traffic_bytes | INTEGER | 出站流量累计 |
| password_hash | TEXT NULL | 可选访问密码（PBKDF2-HMAC-SHA256 加盐哈希 `pbkdf2_sha256$<iter>$<salt>$<hash>`，明文不入库） |
| download_limit | INTEGER | 单分享下载限速（字节/秒，迁移 003 新增）；0 跟随 `share.global_download_limit`，两者均非零取较小值 |
| max_concurrent | INTEGER | 单分享下载并发上限（迁移 008 新增）；0 跟随全局 `share.max_concurrent_downloads`，都为 0 不限 |
| enabled | INTEGER | 撤销置 0 |
| last_access_at | INTEGER | 最近访问 |

### settings（键值）

**移除** `admin.username / admin.password_hash`（管理登录统一由 Hub 负责）；**新增** 网关校验与公网地址相关配置。

| key | 示例值 | 说明 |
| --- | --- | --- |
| bt.listen_port | `6881` | BT 监听端口（TCP/UDP） |
| bt.dht / pex / lsd / upnp | `true` | 网络发现开关（容器内 UPnP 一般关闭，端口由平台声明） |
| bt.global_download_limit / global_upload_limit | `0` | 字节/秒，0 不限 |
| bt.max_active_downloads / max_active_seeds | `3` / `0` | 活跃下载任务并发上限 / 活跃做种任务并发上限（0 不限）。**下载队列**：活跃下载（`fetching_metadata/downloading/checking`，不含 `notes=import:*` 导入做种任务）已达上限时，新建或手工恢复的任务入队 `state=queued`（引擎暂停，返回 201/200 不再 409），暂停/删除/下载完成进入做种/调高上限后按 `added_at, id` 顺序自动恢复；调低上限时较新的活跃任务自动暂停入队。**做种队列**：上限超出时按加入顺序保留较早任务，较新任务引擎暂停并标记 `auto_paused=1` 排队，槽位释放或上限调整时自动恢复；手工恢复被 409 `TSB_MAX_ACTIVE_SEEDS` 拒绝 |
| bt.seed_after_download | `true` | 下载完成自动做种 |
| bt.auto_public_trackers | `true` | 公共 tracker 追加开关：`true` 始终把 `bt.extra_trackers` 合并进任务（原 tracker 保持 tier 0，公共 tracker 放 tier 1，按规范化 URL 去重）；`false` 仅在磁力无 `tr=` 或 `bt.dht=false` 时追加 |
| bt.extra_trackers | `["https://tracker.opentrackr.org:443/announce", …]`（默认 8 个） | 追加的公共 tracker 列表（`http/https/udp/ws/wss`，最多 20 个、单条 ≤512 字符）；运行时并入 `add_torrent_params.trackers`，不修改 `tasks.magnet`/目录库/发布导出；修改后热补加到现有句柄（每个 tracker 只加一次并 `force_reannounce(60)` 一次） |
| bt.min_free_space_gb | `50` | 磁盘保护阈值；低于暂停新任务并提示，不自动删数据 |
| catalog.sync_interval_hours | `12` | 自动同步间隔（各源可覆盖） |
| catalog.default_lang | `zh_hans` | `lang=auto` 源与默认发布语言 |
| publish.enabled | `true` | 是否对外发布目录源 |
| publish.public_base_url | `https://box.<域名>` | 展示给客户端的完整地址前缀（稳定分享页/目录源入口） |
| publish.public_ipv6_base_url | （已移除，不持久化） | 2026-12-19 审查决定：`direct_url` 由 Hub 按节点最新 IPv6 **动态生成**（`X-Adep-Direct-Base` 注入页面），Service 不存 IPv6 地址；原字段废弃 |
| publish.languages | `["zh_hans"]` | 发布语言目录（v1 仅 `zh_hans`） |
| publish.access_token_enabled | `false` | 是否启用 `/c/{token}/lang/...` 令牌前缀 |
| publish.access_token | 随机串 | 令牌值（可由环境变量 `TSB_PUBLISH_TOKEN` 指定） |
| publish.auto_publish | `true` | 聚合结果变化后自动重新发布 |
| share.default_expire_days | `0` | 0 永不过期 |
| share.global_download_limit | `0` | 分享总限速（字节/秒） |
| share.max_concurrent_downloads | `0` | 全局分享下载并发上限（0 不限）；单分享 `max_concurrent` 非 0 时覆盖全局 |
| auth.gateway_max_skew_sec | `60` | Hub 网关签名时间窗校验 |
| automation.retry_failed | `false` | 失败任务自动重试开关；不回放开启前历史 failed；开启/调范围须 `confirmed=true` 并写审计 |
| automation.max_retries | `1` | 单任务最大重试次数（0–5），`device_tasks.retries` 计数 |
| automation.retry_devices | `[]` | 重试设备白名单（空 = 全部） |
| automation.retry_actions | `[]` | 重试动作白名单（空 = 默认安全动作；安装/开关机/卸载/删除/移动禁止自动重派） |
| automation.retry_window_sec | `0` | 重试时间窗（秒）；0 = 仅策略快照后新失败任务 |
| automation.retry_max_concurrent | `2` | 在途重试并发上限（1–20） |
| automation.retry_snapshot_at | 时间戳 | 策略生效快照（服务端写入，非 API 可编辑键）；早于该时间的失败任务不自动重派 |
| maintenance.cleanup_enabled | `false` | 定期自动清理开关（F3）；关闭时后台 tick 不跑清理 |
| maintenance.dry_run | `true` | 清理默认 dry-run 预演模式；执行模式须二次确认 + `confirmed=true` |
| maintenance.retention_days | `14` | 临时产物保留天数（1–3650） |
| maintenance.cleanup_scopes | `["convert_products"]` | 清理白名单范围：`convert_products` / `cache_temp` |
| maintenance.storage_enabled | `false` | 存储水位巡检开关；默认关闭 |
| maintenance.storage_free_mb | `2048` | SD 剩余字节阈值（MiB）；0 = 关闭 |
| maintenance.storage_free_pct | `10` | SD 剩余占比阈值（%）；0 = 关闭 |
| maintenance.offline_enabled | `false` | 离线巡检开关；默认关闭 |
| maintenance.offline_after_sec | `90` | 心跳超时判离线阈值（30–3600s） |
| maintenance.alert_cooldown_minutes | `30` | 巡检告警冷却/提醒窗口（1–1440 分钟） |
| maintenance.last_run | JSON | 最近一轮清理摘要（服务端写入，非 API 可编辑键）：模式/actor/候选/删除/释放字节/时间戳 |
| maintenance.inspect.state | JSON | 巡检状态（服务端写入，非 API 可编辑键）：`active` 活跃问题 / `sent` 已发送时间 / `last_check` |

- Service 的网关共享密钥（`ADEP_GATEWAY_SECRET`）与 `TSB_*` 敏感项通过 Agent 注入的环境变量/secret 文件提供，不写进 SQLite 明文，不入仓库。管理端不能再直接登录 Service，所有 `/api/*` 请求必须带有效 Hub 网关签名头。Phase 1a 的签名密钥即共享密钥，无按 Service 轮换（清债 D1 验收项之一）。

## 目录字段解析规则（摘要）

- `btih`：从 `magnet:?xt=urn:btih:<hash>` 取 hash；40 位 hex 转小写；32 位 base32 转 hex；无法解析的条目跳过磁力操作但仍可在目录展示。
- `size_bytes`：解析 `3.29 GB` / `780 MB` 文本，按 1024 进制换算；解析失败为空。
- `title_clean`：去掉末尾 `[...]` 标签（与 TorrentShopNX 的 `cleanTitle` 一致）。
- 语言字段：从 `interface_lang` 提取 `[ENG]` 等标签用于筛选。

## 对外发布字段映射（与 TorrentShopNX 客户端对齐）

导出对象按客户端 `Game::from_json` 字段输出，全部透传上游原值：

| 输出字段 | 来源 / 说明 |
| --- | --- |
| title / size / magnet / url / year / genre / developer / publisher / image_format / interface_lang / voice_lang / languages / cover / description / multiplayer / title_id / update_version / version / titles / is_romset / content_type | 主记录原值；低优先级源可补空 |
| screenshots | 字符串数组 |
| topic_id | 使用 `exported_topic_id`，保证唯一且多次导出一致 |

文件名与语言键映射：

| 语言标签 | 文件名 | 客户端语言键（diff 中的 key） |
| --- | --- | --- |
| `zh_hans` | `ZH_Hans_catalog.json` | `zh_hans` |
| `zh_hant` | `ZH_Hant_catalog.json` | 客户端识别为 `CUSTOM`（回退 `ru`） |
| `en` | `EN_catalog.json` | `en` |
| `ru` | `RU_catalog.json` | `ru` |
| `es` / `fr` / `de` / `it` | `ES_catalog.json` 等 | 对应小写 |
| `pt_br` | `PT_BR_catalog.json` | `pt_br` |

- diff 的 `added_or_updated` 同时写入所有已发布语言的 key，确保客户端无法识别自定义文件名回退 `ru` 时也能取到数据。

## 节点本地 Agent 状态（文件，不在 DB）

```text
~/.config/adep-agent/state.json   # 节点 ID、Hub 地址、节点密钥（容器内挂载持久化目录）
<state.json 同目录>/current-state.json  # Agent 当前状态快照（重启对账）
/vol1/adep/build-work/            # Agent 端构建临时工作目录（解包上下文）
/vol1/adep/volumes/<name>/        # Service Volume 数据
/vol1/adep/trash/<name>-<ts>/     # 延迟删除回收目录（默认保留 N 天）
```

> 原设计中的 `node.json` / `desired-state.json` / `logs/` / `build-cache/` 落点与实际实现（`state.json` + `current-state.json` + `build-work`）不同，以实际为准；期望状态由 Agent 内存/状态文件按 revision 对账。

## 自建游戏库（迁移 `007_library.sql`，2026-12-20）

- `games.is_custom`（INTEGER，默认 0）：1 表示本站自建游戏（上传/本地目录制种或手动创建），`id` 从 `1_000_000_000` 起分配，避免与上游聚合重建的 1..N 冲突；上游聚合/重建只删除 `is_custom=0` 行及其 FTS 数据，自建游戏保留。
- `catalog_sources.hidden`（INTEGER，默认 0）：1 表示隐藏源，不参与上游同步、不出现在源列表/失败告警中。迁移预置一行固定 `id=-1`、`url='custom://library'`、`name='本站自建游戏'` 的隐藏源作为自建游戏归属，不占用自增序列。
- `catalog_meta.upstream_hash` / `catalog_meta.custom_hash`：分别记录上游条目与自建条目的聚合哈希，`content_hash = sha256("<upstream_hash>:<custom_hash>")`；任一变化都会触发目录重新发布，`item_count` 含自建数量。
- `library_uploads`：分片上传会话。`id`（TEXT 主键）、`folder`（目标文件夹）、`rel_path`（文件夹内相对路径）、`filename`、`total_size`、`received`、`status`（`uploading`/`done`/`canceled`）、时间戳。分片数据暂存 `data/library/.uploads/<id>.part`，完成后原子移动到 `data/library/<folder>/<rel_path>`。
- 文件布局：自建游戏数据 `data/library/<folder>/...`；封面/截图 `data/library/media/<uuid>.webp`（DB 存相对 URL `/media/custom/<uuid>.webp`，公开路由提供；目录发布导出时改写为 `public_base_url` 绝对地址）；种子文件 `state/torrents/<btih>.torrent`。


## 操作审计日志（迁移 `009_audit_logs.sql`，2026-12-21）

- `audit_logs`：记录所有 `/api/*` 写方法（POST/PUT/PATCH/DELETE）以及只读账号被拒绝的写请求；由 HTTP 中间件统一入账，新增写接口无需逐个埋点。
- 字段：`id`、`created_at`、`actor_email`、`actor_user_id`、`actor_role`（`admin`/`readonly`/`guest`）、`action`（如 `settings.update`、`publish.token.rotate`、`task.delete`）、`method`、`path`（不含 query 与请求体，避免令牌/密码/分享口令入库）、`target`（任务/源/版本等数字 ID 或上传 ID）、`status_code`、`result`（`ok`/`denied`/`error`）、`detail`（`METHOD path` 摘要）。
- 索引：`id DESC`、`(action, id DESC)`、`(actor_email, id DESC)`；分片上传 `PUT /api/library/uploads/{id}/chunk` 不逐片入账。日志写入失败只记服务端日志，不影响业务响应。

## 设备接入（迁移 `010_devices.sql` + `011_device_provisioning.sql`，2026-12-22）

- `devices`：一台远程 Switch 一行。
  - 身份与凭据：`device_id`（`sw-` + 10 位小写 base32，预配生成；自注册可为设备自报 ID）、`token_hash`（SHA-256 鉴权）、`token_enc`（HMAC-CTR + encrypt-then-MAC 可逆密文，仅预配设备有，供 admin 再次导出 `remote.conf`）、`token_hint`（掩码展示，如 `tsbd_ab12…k9x2`）、`token_rotated_at`。
  - 展示：`name`（用户命名，可改，不随设备上报覆盖）、`hostname`、`firmware`、`capabilities`（逗号分隔）、`source`（`provisioned`/`self`）、`created_by`、`created_at`。
  - 在线与机器状态：`last_seen_at`（心跳/拉任务刷新；空 = 待接入）、`status`（兼容旧口径 `online`/`offline`，由心跳维护）、`machine_state`（`idle`/`in_game`/`installing`/`sleeping`/`unknown`）、`foreground_title_id`、`foreground_title`、`battery`、`charging`、`storage_free`、`uptime_s`、`state_updated_at`。`link_state`（`pending`/`online`/`offline`，TTL 45 s）不入库，由 `last_seen_at` 派生。
- `device_tasks`：下发任务队列。`id`、`device_id`、`action`（`install`/`note`）、`title_id`、`title`、`nsp_url`、`state`（`dispatched`→`downloading`→`installing`→`done`/`failed`）、`result_code`、`result_msg`、`detail`（JSON）、`created_at`、`updated_at`、`reported_at`；设备只能读写自己名下的任务。删除设备时级联清理该设备的任务。终态（`done`/`failed`，含超时清理、取消）时 `nsp_url`/`command` 中票据脱敏为 `<redacted>`（D24）。

### 设备下载任务与票据（迁移 `012_device_remote_actions.sql`、`016_device_download_ticket_hash.sql`、`018_device_ticket_binding.sql`）

- `device_download_jobs`：磁力任务到设备安装任务的衔接。`id`、`device_id`、`torrent_task_id`、`device_task_id`、`state`（`downloading`/`dispatching`/`dispatched`/`done`/`failed`）、`ticket_hash`（仅 SHA-256，明文不落库）、`file_name`、`error`、`created_at`、`updated_at`。
- `device_download_tickets`：下载票据记录。`ticket_hash`（仅哈希）、`device_id`、`device_task_id`（绑定对应 install 任务，迁移 018 新增）、`file_path`、`file_name`、`size`、`expires_at`、`created_at`。票据只对绑定的设备 + 任务有效；跨设备 / 跨任务拒绝。TTL：下载票据 1 h（`_DOWNLOAD_TICKET_TTL_SEC`），过期巡检清理；终态立即撤销并脱敏任务行。
- 升级兼容：迁移 018 回填历史票据的 `device_task_id`，并撤销已终态任务关联的在途票据；旧库升级后旧票据失效。

### 设备传输（迁移 `013_device_transfers.sql`、`018_device_ticket_binding.sql`）

- `device_transfers`：设备 ↔ 平台文件传输。`id`、`device_id`、`direction`（`upload`/`download`）、`device_path`、`file_name`、`size`、`progress`、`sha256`、`staged_path`、`state`（`queued`/`uploading`/`downloading`/`done`/`failed`/`canceled`）、`ticket_hash`（仅哈希）、`device_task_id`（迁移 018 新增，任务发起传输时回填；手工传输为空）、`error`、`created_at`、`updated_at`、`expires_at`。`sha256`：upload 终态由平台从临时文件重算；download 优先取设备上报摘要，设备未上报时保留暂存阶段落库摘要（暂存记录缺失则从暂存文件重算），三者均不可得才留空。
- 传输票据 TTL 2 h（`_TRANSFER_TTL_SEC`）；终态（`done`/`failed`/`canceled`）清空 `ticket_hash`。设备端点按 `device_id` 隔离，token 不匹配拒绝。
