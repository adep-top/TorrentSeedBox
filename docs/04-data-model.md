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
| ipv6_addresses_json | TEXT | NAS 全局 IPv6 地址与可用端口（Phase 1 上报供展示） |
| status | TEXT | `pending / online / offline / cordoned / draining` |
| last_heartbeat_at | INTEGER | 最近心跳 |
| revision | INTEGER | 期望状态版本（对账用） |
| created_at / updated_at | INTEGER | 时间戳 |

- `node_events`：注册、上下线、标签变更、令牌轮换等审计事件。

### services / service_releases / service_instances / service_ports / service_events

| 表 | 关键字段 | 说明 |
| --- | --- | --- |
| services | id、project_id、name、desired_revision、current_release_id、placement_json（node/labels）、status、created_at/updated_at | 一个 Service 的期望声明与当前指针 |
| service_releases | id、service_id、image_ref、image_digest、command_json、ports_json、volumes_json、resources_json、env_json（仅非敏感引用）、healthcheck_json、restart_policy、created_at | 不可变版本，支持回滚；镜像由 Agent 本地构建时 `image_ref` 为本地 tag |
| service_instances | id、service_id、release_id、node_id、container_id、container_name、status（`pending/starting/running/unhealthy/stopped/failed/unreachable`）、exit_code、message、started_at/updated_at | Phase 1 单节点每 Service 一条实例；Phase 2 可多实例 |
| service_ports | id、service_id、name、protocol（`http/tcp/udp`）、container_port、exposure（`hub_http/ipv6_direct/bt_tcp_relay`）、public_port、enabled、probe_status、probe_at | 端口与公网入口映射；BT 直连端口与中转端口均在此登记 |
| service_events | id、service_id、type（`deploy/build_failed/unhealthy/restart/route_changed...`）、payload_json、created_at | 审计与排障 |

### volumes / volume_mounts

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | TEXT PK | Volume ID |
| project_id | TEXT | 所属项目 |
| name | TEXT | 卷名，如 `torrentseedbox` |
| node_id | TEXT | 绑定节点（创建后不迁移；迁移走导出/快照） |
| driver | TEXT | Phase 1：`dir`；Phase 2：`project-quota / zfs / btrfs / loop` |
| size_limit_gb / used_gb | REAL | 上限（Phase 1 仅记录与告警）与最近用量 |
| host_path | TEXT | 节点上相对 data-dir 的路径（如 `volumes/torrentseedbox`） |
| status | TEXT | `creating / ready / deleting / deleted / error` |
| created_at / updated_at | INTEGER | 时间戳 |

- `volume_mounts`：volume_id、service_id、mount_path（如 `/var/lib/torrentseedbox`）、read_only。Phase 1 一个 Service 挂一个主卷即可，但表结构保留多卷挂载。

### build_jobs

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | TEXT PK | 构建任务 ID |
| project_id / service_id | TEXT | 归属 |
| release_id | TEXT NULL | 成功后关联的 release |
| node_id | TEXT | 执行构建的 Agent 节点 |
| status | TEXT | `queued / sending_context / building / succeeded / failed / cancelled` |
| dockerfile | TEXT | Dockerfile 相对路径 |
| platforms_json | TEXT | 如 `["linux/amd64"]`（当前 NAS 为 amd64；多架构 Phase 2） |
| image_ref / image_digest | TEXT NULL | 成功后的本地镜像 tag 与 digest |
| log_tail | TEXT | 最近 N KB 日志（完整日志在 Agent 本地） |
| error | TEXT | 失败原因 |
| timeout_sec / started_at / finished_at | INTEGER | 超时与时间 |
| created_at | INTEGER | 创建时间 |

### 配置与密钥（不在 DB 明文保存）

- Hub 为每个 Service 生成 `gateway_secret`（HMAC 密钥），通过 `reconcile` 经隧道下发给 Agent 并以容器环境变量/文件注入；Hub DB 可存加密引用或版本号，不写日志、不入库明文。
- Agent 节点密钥保存在节点本地 `/vol1/adep/agent/`；Hub 只存公钥/令牌哈希。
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
| first_seen_at / updated_at | INTEGER | 入库与更新时间 |

- `games_fts`：FTS5 虚拟表，索引 `title_clean`、`genre`、`developer`、`description`。
- 全量同步用临时表替换，避免查询半成品；同一 `btih` 跨源去重（高优先级主记录 + 低优先级补空）。
- `catalog_meta`：单行表，记录 `catalog_version`、`built_at`、条目数与各源贡献计数。

### published_catalogs / catalog_tombstones

| 表 | 关键字段 | 说明 |
| --- | --- | --- |
| published_catalogs | id、lang、file_name、catalog_version、item_count、sha256、etag、diff_sha256、diff_etag、published_at、access_token、enabled、public_path | 每语言一行当前生效记录；保留最近 N 份快照用于回滚 |
| catalog_tombstones | topic_id、deleted_at | 曾发布、当前不存在的 topic_id，用于 diff 的 `deleted_topic_ids`；重新出现则删除墓碑 |

- 发布文件落在 `exports/{lang}/` 静态文件，公开请求直接读文件，不查库。

### tasks（下载 / 做种任务，用户数据）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | INTEGER PK | |
| btih | TEXT UNIQUE | infohash，去重键 |
| topic_id | TEXT NULL | 关联目录条目（直接磁力创建为空） |
| title | TEXT | 任务名（元数据就绪后用种子名，否则目录标题） |
| magnet | TEXT | 原始磁力 |
| save_path | TEXT | 相对数据根目录路径（默认 `<btih>/`） |
| state | TEXT | `queued / fetching_metadata / downloading / seeding / paused / checking / error` |
| wanted / seeding | INTEGER | 1 下载+做种 / 0 仅做种；是否允许做种 |
| download_limit / upload_limit | INTEGER | 单任务限速字节/秒，0 跟随全局 |
| total_size / downloaded_bytes / uploaded_bytes | INTEGER | 进度与流量 |
| ratio | REAL | 分享率 |
| error | TEXT | 错误信息 |
| added_at / started_at / completed_at / updated_at | INTEGER | 时间戳 |
| share_enabled | INTEGER | 是否有有效分享链接 |
| notes | TEXT | 备注（如导入来源） |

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
| password_hash | TEXT NULL | 可选访问密码 |
| enabled | INTEGER | 撤销置 0 |
| last_access_at | INTEGER | 最近访问 |

### settings（键值）

**移除** `admin.username / admin.password_hash`（管理登录统一由 Hub 负责）；**新增** 网关校验与公网地址相关配置。

| key | 示例值 | 说明 |
| --- | --- | --- |
| bt.listen_port | `6881` | BT 监听端口（TCP/UDP） |
| bt.dht / pex / lsd / upnp | `true` | 网络发现开关（容器内 UPnP 一般关闭，端口由平台声明） |
| bt.global_download_limit / global_upload_limit | `0` | 字节/秒，0 不限 |
| bt.max_active_downloads / max_active_seeds | `3` / `0` | 并发任务数，做种不限 |
| bt.seed_after_download | `true` | 下载完成自动做种 |
| bt.min_free_space_gb | `50` | 磁盘保护阈值；低于暂停新任务并提示，不自动删数据 |
| catalog.sync_interval_hours | `12` | 自动同步间隔（各源可覆盖） |
| catalog.default_lang | `zh_hans` | `lang=auto` 源与默认发布语言 |
| publish.enabled | `true` | 是否对外发布目录源 |
| publish.public_base_url | `https://box.<域名>` | 展示给客户端的完整地址前缀（可另配 IPv6 直连前缀） |
| publish.public_ipv6_base_url | `http://[2001:db8:...]:18080` | 可选，IPv6 直连展示地址（Agent 周期上报更新；宿主 18080→容器 8080；实际地址动态） |
| publish.languages | `["zh_hans"]` | 发布语言目录（v1 仅 `zh_hans`） |
| publish.access_token_enabled | `false` | 是否启用 `/c/{token}/lang/...` 令牌前缀 |
| publish.access_token | 随机串 | 令牌值（可由环境变量 `TSB_PUBLISH_TOKEN` 指定） |
| publish.auto_publish | `true` | 聚合结果变化后自动重新发布 |
| share.default_expire_days | `0` | 0 永不过期 |
| share.global_download_limit | `0` | 分享总限速（字节/秒） |
| auth.gateway_max_skew_sec | `60` | Hub 网关签名时间窗校验 |

- Service 的 gateway secret 与 `TSB_*` 敏感项通过 Agent 注入的环境变量/secret 文件提供，不写进 SQLite 明文，不入仓库。管理端不能再直接登录 Service，所有 `/api/*` 请求必须带有效 Hub 网关签名头。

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
/vol1/adep/agent/
  node.json           # 节点 ID、Hub 地址、证书/密钥引用
  desired-state.json  # 最近一次 Hub 下发的期望状态与 revision
  current-state.json  # 容器/卷当前状态（重启对账）
  logs/               # 容器日志环形缓冲（按容器名）
  build-cache/        # 可选构建缓存（或交给宿主 BuildKit 管理）
/vol1/adep/volumes/<name>/   # Service Volume 数据
/vol1/adep/trash/<name>-<ts>/ # 延迟删除回收目录（默认保留 N 天）
```