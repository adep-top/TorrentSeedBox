# 03 系统架构（v2：Hub + Agent + Service）

## 总体形态

系统分三层：

1. **Hub（阿里云）**：adep 控制面（登录、节点/服务/卷/构建元数据、调度器 Phase 1 单节点）、HTTP 网关（管理/元数据/目录；大文件默认不代理）、隧道汇聚；BT TCP 中转（16881）降级为实验项（默认关闭）。只存元数据与短期日志，不存游戏数据；复用现有 `adep-app` 与 1Panel OpenResty（不新增 Caddy）。
2. **adep-agent（家里 NAS，Docker 容器）**：主动出站 WSS 连接 Hub；管理本机 Docker 容器与本地目录卷；执行 Agent 端镜像构建；提供本地代理与状态上报；Hub 断连时继续维持容器运行。
3. **TorrentSeedBox Service（NAS 上的容器）**：Python 3.11 + libtorrent 常驻服务；前端 Vue 3 SPA 打包在同一镜像；业务 SQLite、种子数据、目录缓存与导出快照都落在节点 Volume。

```
        浏览器 / TorrentShopNX 客户端 / 下载客户端
          │  HTTPS (80/443，现有 1Panel OpenResty)   │  IPv6 直连（默认主数据路径）
          ▼                                          │
┌────────────────────────────────────────┐           │
│     阿里云 Hub（2C/1.8G，复用现有）     │           │
│  adep API / 控制台 / OIDC 登录（/opt/adep）│        │
│  Node Registry · Service · Volume       │           │
│  BuildJob · 调度器（Phase1 单节点）      │           │
│  ┌────────────────┐  ┌──────────────┐  │           │
│  │ HTTP 网关+鉴权  │  │ BT TCP 中转   │  │           │
│  │ box.<域名> 443  │  │ 16881 实验项  │  │           │
│  │ 大文件默认不代理 │  │ 默认关闭      │  │           │
│  └───────┬────────┘  └──────┬───────┘  │           │
│          └── 反向隧道汇聚 ───┘           │           │
└──────────────────┬─────────────────────┘           │
                   │ Agent 主动出站 WSS/443          │
┌──────────────────▼─────────────────────┐           │
│      家里 NAS：adep-agent（容器）         │◀──────────┘ 直连发布 [::]:6881 tcp/udp、[::]:18080
│  隧道客户端 · Docker 适配 · buildx        │
│  Volume 管理 / 本地代理 / 日志指标 / IPv6 上报 │
│  ┌──────────────────────────────────┐  │
│  │ TorrentSeedBox Service 容器       │  │
│  │ FastAPI + libtorrent + Vue3 SPA   │  │
│  │ Volume → /var/lib/torrentseedbox  │  │
│  └──────────────────────────────────┘  │
│  Volume（宿主机 /vol1/adep/...，~395G 可用）│
└────────────────────────────────────────┘
```

管理请求始终经 Hub 网关（`https://box.<域名>`）完成鉴权并注入签名头；公开只读路由 `/s/*`、`/catalog/*`、`/c/{token}/*`、`/healthz` 免登录（不注入身份头，但注入 `X-Adep-Direct-Base` + 短签名头）。IPv6 直连只面向公开路由与 BT 端口（宿主 HTTP `18080`、BT `6881 tcp/udp`），`/api/*` 无 Hub 签名时由 Service 拒绝。**大文件分享不走 Hub 代理**（阿里云出方向实测 ~3.6 Mbps）：稳定分享页 URL 走 `https://box.<域名>/s/{token}`，`direct_url` 由 Hub 按节点最新 IPv6 动态生成并注入（用于 API/直连入口展示）；**分享页内下载链接一律用相对路径跟随当前访问地址**（域名访问走 Hub 转发/IPv4，`http://[IPv6]:18080` 直连访问走 IPv6），不再用注入的直连基地址改写页面链接（2026-12-19 r20）；接受明文 HTTP 与旧直连链接随地址变化失效。

## 模块划分

### Hub（adep 仓库新增/扩展）

| 模块 | 职责 |
| --- | --- |
| `server/domains/nodes/` | 节点加入令牌、注册、心跳、标签、资源/IPv6 上报、在线状态、cordon/drain（Phase 2） |
| `server/domains/services/` | Service/Release/Instance/Ports/Events、单节点部署与 reconcile（Phase 1 单节点；多节点调度 Phase 2） |
| `server/domains/volumes/` | Volume 创建/绑定节点/用量/删除保护（配额/快照 Phase 2） |
| `server/domains/builds/`（或并入 services） | `build_jobs` 状态机、构建上下文下发、日志流、取消/重试 |
| `server/domains/tunnel/` 或 `adep-hub-relay` | 接受 Agent WSS、多路复用流表、HTTP/TCP 流转发、流控、限速与流量统计（Phase 1 同进程；`tcp` 流为实验项） |
| `server/domains/gateway/` + `deploy/edge` | 服务子域路由、Hub 登录校验、签名头注入、**`X-Adep-Direct-Base` + 短签名头注入**、流式透传、WebSocket 升级；复用现有 1Panel OpenResty，不新增 Caddy；**大文件分享代理默认关闭** |
| `packages/agent` | Agent 容器内全部能力（隧道/容器/构建/卷/代理/采集/CLI） |
| `packages/types` | 隧道帧、reconcile、构建任务、节点/服务协议类型（契约测试） |
| `packages/cli` | `adep nodes ...`、`adep services ...`、Agent 加入与诊断命令 |

### Agent（NAS 容器内）

| 模块 | 职责 |
| --- | --- |
| tunnel | WSS 长连接、重连退避、心跳、流复用（control/http/tcp/build/logs/rpc） |
| docker runtime | 经 docker.sock / socket-proxy 管理带 `adep.*` 标签的容器/卷/网络；创建 `adep-net` 并连接 Service 容器；健康检查；日志环形缓冲 |
| builder | 接收构建上下文 tar → `docker buildx build --load` → 回传日志/镜像 tag/digest；构建缓存；超时/取消 |
| volume | 在 `--data-dir` 下创建 `volumes/<name>`；挂载到容器；统计用量；删除走回收目录或二次确认 |
| local proxy | 将 HTTP/TCP 流从 Agent 转发到 `adep-net` 中 Service 容器端口；不监听 LAN |
| ipv6 reporter | 采集默认路由接口的全局 IPv6 地址与端口发布能力，周期/变化时上报 Hub（DDNS 自动化 Phase 2） |
| autonomy | 持久化期望状态与当前状态；Hub 断连时维持容器；重连按 revision 对账 |

### TorrentSeedBox Service（业务模块；2026-12-19 已落地 S1 + M1 + S2/S3 + S6（SPA/设置/WS），其余增强按 07）

| 模块（实际文件） | 职责 |
| --- | --- |
| `app/main.py` / `app/config.py` / `app/auth.py` / `app/errors.py` | FastAPI 入口与生命周期、配置加载（`ADEP_GATEWAY_SECRET` fail loud）、网关签名与直连短签名校验、统一错误信封 |
| `app/db.py` + `app/migrations/001_init.sql`、`002_catalog.sql` | SQLite（WAL）初始化/迁移/默认设置；业务表含 catalog_sources/games/games_fts/tasks/share_links/published/settings 及 002 的 games.lang/raw_json、catalog_meta.content_hash、published_topics |
| `app/tasks.py` | 任务编排：magnet/`game_id` 创建与去重、状态同步、暂停/恢复/重校验/限速、删除（可删数据）、重启恢复、系统统计 |
| `app/shares.py` | 分享链接（创建/撤销/过期/限次）、文件列表与路径安全、Range/206/416/HEAD/If-Range、下载次数/流量统计、动态 `direct_url` |
| `app/engine.py` | libtorrent 2.x 会话适配（magnet、状态/文件、fastresume、限速、顺序下载与连续前缀口径）与测试 `FakeTorrentEngine` / 未安装 `UnavailableEngine` 兜底 |
| `app/web/share.py` | `/` 最小管理页（内联 JS/CSS，无 SPA 依赖）与 `/s/{token}` 独立分享页 |
| `app/settings.py` | 可热生效设置校验读写与全局限速热应用（`/api/settings`）；磁盘阈值/并发上限由任务创建应用 |
| `service/web/` | Vue 3 + Vite + Naive UI SPA（`/games`/`/tasks`/`/shares`/`/sources`/`/publish`/`/settings`、WebSocket 实时状态、移动端适配）；Dockerfile 两阶段 `oven/bun:1.3.14-alpine` 构建到 `/app/static` |
| `app/catalog.py` | 多上游目录源 CRUD/校验、`json_url` 主备镜像抓取与条件请求、`local_file` 根内读取、解析规范化（btih/size/title_clean/坏条计数）、同源/跨源去重合并与冲突前缀、原子重建 `games`+FTS5、搜索/筛选/分页/详情 |
| `app/publish.py` | 按语言流式发布整包与 diff（原子替换、ETag/304/HEAD/IMS、墓碑）、`/c/{token}` 访问令牌、发布配置与预览、公开目录文件服务与路径/文件名白名单 |
| 进行中（S4/S5 增强） | 分享密码/单分享限速/导入已有数据做种（默认校验 + `seed_mode`，r14）已实现（2026-12-19）；剩余真实种子公网 IPv6 互传验收（D12/D10）、密码尝试速率限制（Phase 2）等 |

## 核心流程

### 1. 发布与构建（Agent 端 buildx）

1. 用户在 Hub 控制台/CLI 对 Service 发起构建：Hub 创建 `build_jobs`（`queued`），记录项目、Service、release 草稿、dockerfile、目标平台、超时。
2. 调度到目标节点（Phase 1：唯一在线节点；偏好 Service 数据所在节点）；经隧道 `build` 流下发构建上下文 tar（或按授权的 git 引用拉取，Phase 1 用源码 tar 足够）。
3. Agent 在临时目录解包，执行 `docker buildx build --load -t adep/<project>-<service>:<releaseId> ...`；日志实时经 `logs`/`build` 流回传；成功返回镜像 tag/digest。
4. Hub 写入 `service_releases`（`image_ref`、`image_digest`），再下发 `reconcile`。
5. Agent 用本地镜像创建容器：接入 `adep-net`，挂载 Volume，应用资源限制/重启策略，若声明了 IPv6 直连端口则显式发布到宿主机（`[::]:18080` HTTP 公开路由、`[::]:6881 tcp/udp`；需 LAN IPv4 时另加 `0.0.0.0` binding，因实测 `-p [::]` 为 IPv6-only）；回传实例状态。首次部署创建 Volume 目录并写入必需配置。
6. 失败回滚：保留上一 release；健康检查由 Agent 本地 HTTP 探活（`healthcheck.httpGet`，不转 Docker `HEALTHCHECK`）执行，不通过时上报 `unhealthy`（Hub 标记 `unhealthy` 并记 `health_check_failed`，恢复记 `health_recovered`），按策略自动重启未实现，重启由 Hub `restart` 触发。

### 2. 管理访问与统一鉴权

1. 浏览器访问 `https://adep.<域名>`（Hub 控制台）登录；访问 `https://box.<域名>`（TorrentSeedBox）时由 Hub 网关检查登录会话/OIDC。
2. 网关剥离客户端自带的 `X-Adep-*` 头，校验登录后注入 `X-Adep-User-Id`、`X-Adep-Email`、`X-Adep-Service`、`X-Adep-Ts`、`X-Adep-Signature`（HMAC-SHA256）。**Phase 1a 密钥方案**：Hub 与 Agent 共享同一个 `BOX_GATEWAY_SECRET`（Hub 环境变量/secret 文件 `BOX_GATEWAY_SECRET` = Agent 环境变量/secret 文件 `ADEP_GATEWAY_SECRET`，缺失即 fail loud）；Agent 仅在 Service 的 `secretRefs` 含 `ADEP_GATEWAY_SECRET` 时注入容器环境变量（明文 env 校验放行该白名单名），不在平台侧生成/轮换，Phase 2 再引入按 Service 生成与轮换。
3. 网关打开隧道 `http` 流 → Agent 本地代理 → `http://<service-container>:8080`；全程流式转发，不落 Hub 磁盘。此路径用于管理 API、分享页/元数据、目录 JSON；**不默认代理大文件字节**。对所有 box 请求（含公开路由 `/s/*`、`/catalog/*`、`/c/{token}/*`、`/healthz`）网关额外注入 `X-Adep-Direct-Base`（按节点最新 IPv6 动态拼出 `http://[IPv6]:18080`）与对应的短签名头 `X-Adep-Direct-Signature`/`X-Adep-Direct-Ts`；公开路由不注入身份头。
4. Service 对 `/api/*` 校验签名与时间窗（±60 秒），不通过返回 401；对 `/s/*`、`/catalog/*`、`/c/{token}/*`、`/healthz` 跳过身份校验（`X-Adep-Direct-Base` 短签名仅用于 API `direct_url`/目录直连地址，校验失败忽略；分享页下载链接始终为相对路径）；**SPA 静态资源 `/assets/*` 必须对匿名分享页访问者放行**（不返回登录跳转或 401），公开路由只读且无敏感数据。
5. 直接通过 IPv6 访问 `http://[IPv6]:18080` 时只能使用公开路由；管理 API 因无签名被拒，管理操作统一走 Hub。直连 18080 不依赖 `X-Adep-Direct-Base`，页面链接一律用相对路径；接受明文 HTTP，IPv6 变化后旧直连链接失效（以 Hub 生成的 `direct_url` 为准）。

### 3. 公网 HTTP 分享与目录源（大文件直连优先）

1. `GET https://box.<域名>/s/{token}` → 网关放行（公开路由）→ 隧道 → Service 返回分享页/元数据；**分享页内下载链接一律用相对路径跟随当前访问地址**：经 `https://box.<域名>` 访问 → 链接解析回域名（IPv4，经 Hub 隧道转发）；经 `http://[IPv6]:18080` 直连访问 → 相对链接自然解析为 IPv6 直连。不再使用 `X-Adep-Direct-Base` 改写页面链接（2026-12-19 r20）；`direct_url` 仍由 Hub 按节点最新 IPv6 动态生成（API/直连入口展示），Service 不持久化它；`page_url` 是稳定的 `https://box.<域名>/s/{token}`。
2. **默认文件下载走 IPv6 直连**：`GET http://[IPv6]:18080/s/{token}/{path}` 支持 `HEAD`、`Range`（206/416）、`If-Range`，响应头透传 `Accept-Ranges`、`Content-Length`、`Content-Range`、`Content-Disposition`；Service 按令牌/全局限速并统计流量，不经过阿里云。经 Hub 打开的分享页内下载链接为直连绝对地址；经直连 18080 打开的页面使用相对链接（避免写死已失效的 IPv6）。
3. 目录源兼容经 Hub：`GET https://box.<域名>/catalog/zh_hans/ZH_Hans_catalog.json` 与 `/catalog/zh_hans/catalog_diff.json`，透传 `ETag`、`Last-Modified`、`If-None-Match` → 304，并支持 `Accept-Encoding: gzip`（静态文件用同目录 `.gz` 预压缩缓存，整包/diff 约 19.5 MB → 7.4 MB；304 后流量可忽略）；也可提供 IPv6 直连目录地址。Hub 公网出方向硬上限 3 Mbps（~0.4 MB/s），大包下载耗时主要受此约束。
4. **Hub 大文件代理默认关闭**（`share.hub_proxy_enabled=false`）：Phase 0 实测阿里云公网出方向仅 ~3.6 Mbps（~0.45 MB/s），经云代理大文件不可用且产生流量成本；仅显式开启时供小文件/测试并独立限速。管理仍走 Hub。
5. 带宽控制：Service 对 IPv6 直连分享按令牌/全局限速；BT TCP 中转独立限速（1024 kbps）与月预算（100 GB，见流程 4）；IP 直连流量不经过 Hub，不计入阿里云。

### 4. BT 连通：IPv6 直连为主，IPv4 兜底降级为实验项

1. **出站做种**：libtorrent 默认主动连接 tracker/DHT/peer 并上传，不依赖入站端口，是基础能力。
2. **IPv6 直连（Phase 0 已通过，默认启用，有条件）**：外部经路由器临时放行后验证 NAS 18080/18081 可达，NAS IPv6 出站正常；Docker 发布 `6881/tcp`、`6881/udp`（以及 HTTP `18080/tcp`）到 `[::]`。**地址是动态的**（LAN 前缀约 2.8 天租期、NAS DHCPv6 续租，旧静态规则已失效）：路由器按 NAS MAC/DUID 维护动态 nft set，只放行固定端口；Agent 周期采集并上报最新默认路由接口 IPv6，Hub 自动更新展示与直连链接（Phase 1 已实现周期上报，完整 DDNS Phase 2）。
3. **IPv4 兜底 TCP 中转（实验项，默认关闭）**：Hub/relay 监听固定端口（默认 `16881/tcp`，可配）→ 查 Service 映射 → 打开隧道 `tcp` 流 → Agent → Service `6881/tcp`；受 `max_kbps=1024` 与 `monthly_budget_gb=100` 约束。**2026-12-19 审查结论**：该中转只能服务单个固定端口，标准 tracker/DHT 只会通告 Service 的 6881 且看到的是家庭出口 IP，没有对等发现机制，无法作为 IPv4-only 用户的入站兜底；因此**从默认 compose/1a/1c 中移除**，仅保留默认关闭的实验开关；IPv4-only 用户接受「仅出站做种」限制，不提供 HTTP 分享兜底或 BT 入站兜底。
4. **UDP（µTP/DHT）**：Phase 1 不做中转，依赖 IPv6 直连与出站；Phase 2 评估 WSS 数据报封装或 QUIC。
5. 端口对客户端展示：`[NAS IPv6]:6881`（直连为主）；`16881` 仅在显式开启实验开关时展示，且不作为 Phase 1 验收项。若动态 IPv6 防火墙/上报未就绪，将 `ipv6_direct` 设为 `false`，退回出站做种（IPv4-only 用户同样仅出站做种）。

### 5. 多上游目录同步与聚合

1. **上游源（catalog_sources）**：可配置任意多个：名称、类型（`json_url` / `local_file`）、主地址与备用镜像列表、语言标签（`zh_hans`/`en`/`ru`/`auto`）、优先级、启停、同步间隔、可选请求头。**Phase 0 实测 NAS 无法稳定访问 GitHub raw，免费镜像也不可用；已自建 Gitea 镜像 `a/switch-game-collection`（`zh_hans` catalog/diff，NAS 整包 0.23 s）作为 Phase 1 主源，并保留 `local_file`/多上游**，官方 raw 仅作可选配置。
2. **触发**：启动时（缓存过期）、定时任务（默认 12 小时）、管理端手动同步。
3. **单源抓取**：按镜像顺序尝试，带 `If-None-Match`/`If-Modified-Since`；304 跳过；超时/重试/失败记录在该源；**单源失败不影响其他源**并保留上次成功数据。
4. **解析规范化**：流式解析 JSON 数组；从 magnet 提取 `btih`（40 位小写 hex，兼容 base32）；解析 `size`；记录语言；坏条目跳过计数。
5. **去重合并**：同一 `btih` 只保留一条；冲突按源优先级取主记录，低优先级补空字段；不同源 `topic_id` 主记录为准，其余记入 `alt_topic_ids`；同源内按 `topic_id` 去重；无合法 magnet 仍展示但不参与下载/发布。
6. **原子入库**：合并完成后一次性替换目录快照（`catalog_version` 自增），期间查询读旧快照。

### 6. 目录发布（TorrentShopNX 兼容）

- URL 结构：
  ```text
  https://box.<域名>/catalog/{lang}/ZH_Hans_catalog.json   ← 客户端「自定义目录源」填这个
  https://box.<域名>/catalog/{lang}/catalog_diff.json     ← 客户端自动派生
  ```
- 文件名映射：`zh_hans → ZH_Hans_catalog.json`，`en → EN_catalog.json`，`ru → RU_catalog.json`，`es/fr/de/it → ES/FR/DE/IT_catalog.json`，`pt_br → PT_BR_catalog.json`；其他自定义语言 `{LANG}_catalog.json` 走 `CUSTOM` 槽位（回退 `ru`）。
- 整包为 JSON 数组，字段与客户端 `Game::from_json` 对齐，原样透传上游值，不新增字段。
- `topic_id` 唯一性：不同 infohash 撞号时后加入者用稳定前缀 `src{source_id}-{topic_id}` 并持久化映射。
- diff 结构：`{"version":1,"deleted_topic_ids":[...],"added_or_updated":{"<langKey>":[...]}}`；全量 diff 的 `added_or_updated` 输出当前全量（含所有已发布语言 key），墓碑记录历史已发布但当前不存在的 `topic_id`；diff 不含时间戳，内容未变时字节与 ETag 保持稳定。
- 增量 diff：客户端请求 diff 时携带历史 `If-None-Match`（客户端保存的 diff ETag），若该 ETag 命中 `catalog_releases` 中保留的历史版本快照（且当前发布与最新快照一致，非回滚等异常态），只返回相对该快照内容哈希有变化的条目（`added_or_updated` 仅请求语言 key 的变更/新增条目）与该快照中存在而当前已删除的 `deleted_topic_ids`；响应仍带当前已发布 diff ETag，客户端下次即可 304。无/未知/过旧 ETag 时回落全量 diff（并可使用 gzip）。
- ETag/304：整包与 diff 各自用发布字节 SHA-256 生成强 ETag，支持 `If-None-Match`→304、`HEAD`、`Last-Modified`、`Cache-Control: no-cache`；gzip 与 identity 表示共用同一 ETag 并带 `Vary: Accept-Encoding`（按 `Accept-Encoding` 协商，`gzip;q=0` 视为不接受）。
- 发布时机：聚合成功且导出内容哈希变化时自动原子替换（先写临时目录再 rename）；管理端可手动重建。
- 访问控制：默认公开；可开启令牌前缀 `/c/{token}/{lang}/...`（默认关闭，公网暴露时开启并轮换）；`public_base_url` 默认 `https://box.<域名>`，也可展示 IPv6 直连 URL。

### 7. 开始下载与自动做种

1. 管理端 `POST /api/tasks` 提交 `game_id` 或 `magnet`；查目录取 magnet、规范化 infohash；已存在则返回/恢复。
2. 写入 `tasks`（`queued`），保存路径 `data/<btih>/`（位于 Volume 内）。
3. 调 libtorrent `add_torrent` → `fetching_metadata` → 元数据就绪 `downloading` → 完成后同一句柄继续上传进入 `seeding`（自动做种）。
4. 用户暂停 → `paused`；恢复回到下载/做种；删除停止并移除，可选删数据目录。
5. 导入已下载数据（2026-12-19 r14 实现）：`POST /api/tasks/import` 指定 `data/` 下已有目录与 `magnet`/`game_id`（或目录名为 40 hex/32 base32 infohash 时匹配目录库 `games.btih`），默认先全量哈希校验，`seed_mode=true` 跳过校验快速做种；导入目录直接作为任务 `save_path`，`notes` 记录来源；批量目录扫描增强留 Phase 2。

### 7.1 NSZ/NCZ 安装包转换边界（2026-12-22 调研定稿，详见 15 §14）

- 目录中大量本体/补丁以 NSZ（外层 PFS0，内含压缩 NCA 即 NCZ）分发；设备内置安装器 `tseed_install_nsp` 只解析标准 PFS0/NSP，**不感知 NCZ**（无 zstd 解压/段表解析分支）。
- 第一版闭环：**平台侧预转换保底**——BT 完成后在平台容器内把 NSZ 离线转成标准 NSP 入暂存，再沿用现有设备 `PUSH` 下载 + 内置安装器链路；设备端不做解压。
- 平台侧转换器为纯 Python 最小实现（`app/nsz_convert.py`，依赖 `zstandard`/`pycryptodome`），口径对照 nsz 参考解压；解压重建所需段密钥已内嵌 NCZ，默认路径不依赖平台持有 prod.keys；确需密钥时只从环境变量/只读 secret 文件注入，不入库/日志/文档示例。**2026-12-22 阶段 A 已落地**：格式识别、NSZ→NSP 转换（整包 zstd + NCZBLOCK、AES-CTR 重加密、NCA SHA-256 校验、分块流式、失败清理/重试）、下载流水线集成；直通 NSP 不变；真机闭环待第 3 步。**2026-12-22 阶段 B 本地/单测级落地**：下载期间按连续可读前缀增量重建（顺序下载 + 前缀口径，后台线程不阻塞轮询），产物就绪后直接签票据；失败/超时/块表回退阶段 A；真机在线重叠与性能待节点恢复复测（15 §14.11、13 D29）。
- 路线对比（平台侧流式转换 / 设备端流式解压 / 预转换保底）、状态机与错误码、失败回退见 15 §14.4–§14.6；设备端 sysmodule 自做 zstd+流式安装列为远期 R&D，不进 v1。
- 信任边界：设备本地 `/switch/prod.keys`、`/switch/title.keys` 不上传平台；平台转换产物须过 NCA SHA-256 校验（`VERIFIED` 口径），失败保留源 NSZ 并置 `convert_failed`，不产生半成品 NSP。

### 8. 任务状态机

```
queued ──▶ fetching_metadata ──▶ downloading ──▶ seeding
   │              │                   │              │
   │              ▼                   ▼              ▼
   └────────▶ checking ◀──────────── paused ◀────────┘
                  │                   │
                  ▼                   ▼
               seeding             (resume) ──▶ downloading / seeding（下载槽位满时回到 queued 排队）
  任意状态 ──▶ error（带原因）   删除 ──▶ 移除记录（可选删数据）
```

- **下载排队（2026-12-19 r16）**：`queued` 也是「等待活跃下载槽位」的持久状态：`bt.max_active_downloads` 已满时新建/手工恢复的任务以 `queued` 落库并在引擎中暂停，不报 409；槽位释放（暂停/删除/下载完成进入做种/调高上限）时由 `_rebalance_downloads` 按 `added_at, id` 顺序恢复；调低上限时较新的活跃下载自动暂停入队。导入已有数据做种（`notes=import:*`）不占下载槽位。重启后 `queued` 仍以暂停态恢复到引擎，再按上限决定是否出队。

- 映射 libtorrent 状态：`checking_files / downloading_metadata / downloading / finished / seeding / paused / queued` 归一化；`finished` 仅瞬时态。

### 9. 持久化、重启恢复与节点自治

- **Service SQLite（WAL）**：目录、任务、分享、设置，位于 Volume `config/app.db`。
- **fastresume**：每 30 秒及状态变化/退出前导出 `state/<btih>.fastresume`；启动优先 fastresume，失败退回 magnet。
- **容器重启**：Agent 按 `restartPolicy: always` 拉起；Service 启动读取任务恢复下载/做种/暂停。
- **Hub 不可达**：Agent 与容器继续运行，做种不中断；Agent 保留期望状态与当前状态，重连后按 revision 对账。
- **NAS/Agent 重启**：Agent 容器自动启动，重连 Hub 并恢复所有托管容器；Docker 容器重启策略兜底。

### 10. 并发与线程模型

- Uvicorn 单 worker；libtorrent 内部线程，Python 侧约 0.5s 轮询 `pop_alerts` 写内存快照。
- 控制操作串行经引擎锁；耗时目录解析/写库放 `asyncio.to_thread`，不阻塞 Web。
- 状态快照约每 1s 经 WebSocket 推给浏览器；DB 约每 15s 回写一次。

## 存储布局

### NAS 宿主机（Agent 数据根，默认 `/vol1/adep/`）

```
/vol1/adep/
  agent/                          # Agent 配置、节点身份、本地期望/当前状态、日志缓冲
  volumes/
    torrentseedbox/               # TorrentSeedBox Volume（绑定本节点）
      config/
        config.toml               # Service 配置（不含管理员密码）
        app.db                    # SQLite 主库
        state/<btih>.fastresume   # 引擎恢复数据
      cache/
        catalog/<source_id>.json  # 各上游最近一次成功抓取原文
      exports/                    # 对外发布目录快照（可重建）
        zh_hans/ZH_Hans_catalog.json
        zh_hans/catalog_diff.json
      data/
        <btih>/...                # 种子内容（分享只读此目录）
```

### 阿里云 Hub

```
Hub 数据：
  adep 数据库（SQLite/PG）           # nodes/services/releases/instances/volumes/build_jobs/events
  Hub 配置与 secret（环境变量/配置文件）
  OpenResty 证书与边缘配置（现有 1Panel）
  relay 短期状态（不落业务数据、不落游戏文件）
```

- Service Volume 挂载为容器内 `/var/lib/torrentseedbox`；`/config` 与 `/data` 需备份/视重要性保留，`/cache`、`/exports` 可重建。
- 删除任务默认只删 DB 记录与 state，数据目录由用户勾选后删除；Volume 删除需 Hub 二次确认，Agent 执行时默认进入回收目录（保留 N 天，可配）。
- 阿里云磁盘不应随下载/做种/分享增长；日志与指标只在节点本地保留近期，Hub 仅存短摘要。

## 风险与对策

| 风险 | 对策 |
| --- | --- |
| 阿里云中转带宽不足 | Phase 0 实测出方向 ~3.6 Mbps（~0.45 MB/s）；大文件默认 IPv6 直连；Hub 大文件代理默认关闭；BT TCP 中转为默认关闭的实验项（1024 kbps + 月预算 100 GB）；目录源 MB 级且 304；必要时拆独立大带宽 relay（Phase 2/3） |
| 阿里云内存/磁盘紧张 | available 内存约 656 MiB、现有 adep-app RSS ~302 MiB、根盘可用 9.2 GB；复用现有 adep-app + 1Panel OpenResty，不新增 Caddy/独立 DB；日志/数据留 NAS；不随业务增长；上线前清理镜像/空闲 pool 容器或升配 |
| 阿里云出带宽 3 Mbps 硬上限 | 控制台已确认「按固定带宽」3 Mbps（不限流量、无按 GB 计费）——**不会产生流量超额费，但带宽是硬上限**；实测 3.6 Mbps 属短时波动 | 中转默认 1 Mbps + 月预算 100 GB 仍保留（防单点占满）；大文件不上云；出方向占满会拖慢控制面，需监控 |
| 大陆阿里云合规/风控 | 80/443 用已备案域名；BT 中转降级为默认关闭的实验项、启用时用非 80/443 固定端口并可关闭；限速限额；遵守法律与版权要求；流量异常可及时关闭 |
| IPv6 地址动态变化/防火墙难配 | 外部入站已验证可用，但前缀/地址会变化（旧静态规则已失效）；路由器按 NAS MAC/DUID 维护动态 nft set 只放行固定端口；Agent 周期上报 IPv6；不通过/未就绪则关闭 `ipv6_direct` 退回仅出站做种（IPv4-only 用户接受此限制，无 BT 入站兜底）；直连链接以 Hub 动态生成的 `direct_url` 为准，旧链接失效可接受；DDNS 自动化后置 |
| Agent 挂 docker.sock 权限过大 | 自用已接受；使用 docker-socket-proxy 收敛 API；只操作 adep 标签资源；专属数据目录白名单；非 privileged/host network；平台化时改 rootless/Kata/gVisor |
| Agent 容器内构建依赖宿主 BuildKit | Phase 0 实测 NAS 为 amd64、buildx 0.85 s 构建成功；Phase 1 构建本机架构；失败保留应急预构建镜像；Phase 2 支持独立 buildkitd/registry |
| Hub 不可达/节点离线 | Agent 本地自治继续做种；重连按 revision 对账；页面标注 unreachable；管理操作排队或提示 |
| 单节点单盘故障 | Volume 绑定节点；文档提示重要数据备份/快照；Phase 2 支持快照与迁移导出 |
| 目录 JSON 体积大/上游不通 | 流式解析；本地缓存；失败保留旧数据；**Phase 0 实测 GitHub raw 及常见镜像不可用/极慢**，已配置 Gitea 镜像 `a/switch-game-collection` 为主源，并保留 `local_file`/多上游与主备切换 |
| 客户端增量更新断链 | 客户端旧 ETag 命中历史版本快照时返回增量；未知/过旧 ETag 回落全量 diff + 删除墓碑；ETag 未变 304；gzip 将大包流量降约 2.6 倍 |
| 导出 `topic_id` 冲突 | 稳定来源前缀并持久化 |
| 冷门种子无元数据/无 peer | 展示状态与 peer 数；支持手动 tracker；可取消 |
| NSZ/NCZ 安装包无法被内置安装器直接消费 | 平台预转换为标准 NSP 后再 `PUSH`（15 §14）；转换前做格式识别与水位检查，NCA 哈希校验失败保留源 NSZ 并置 `convert_failed`，可重试；块压缩 NCZ/SkipLayerHash 等未覆盖变体显式拒绝并报格式不支持；设备端流式解压为远期 R&D |
| 磁盘写满 | 50GB 阈值暂停新任务并提示；不自动删数据 |
| 公网暴露管理端/分享 | 管理仅经 Hub 登录 + 签名头；公开路由只读（`/s/*`、`/catalog/*`、`/c/{token}/*`、`/healthz` 及匿名访问 SPA 所需的 `/assets/*`）；分享令牌随机可撤销；路径穿越防护；目录源令牌前缀可选；直连 18080 仅公开路由、明文 HTTP 风险已接受 |
| 大文件下载占满上行 | 分享按令牌/全局限速；BT 上传限速；IPv6 直连分流；流量统计；家宽实测上行 ≥28.7 Mbps（到 Cloudflare），分享默认经 IPv6 直连；IPv4-only 用户不做 HTTP 分享兜底 |
| 证书与公开入口 | 原 `*.jajabjbj.top` 已过期、`adep.top` 2026-12-25 到期；已修复 1Panel `website_ssls` id=4 SAN 冗余，`*.jajabjbj.top`（18:02）与 `adep.top`/`*.adep.top`（18:34）均续期成功，有效期至 2027-03-18，已外部验证；服务域名取 `box.adep.top`（已解析到 Hub，`*.adep.top` 覆盖，ssl id=3），`box.jajabjbj.top` 当前解析到家庭 IPv4（不可用）应删除或改指向 Hub；80/443 继续由现有 OpenResty 提供 |
| 跨域/子域 Cookie 与网关签名 | `box.<域名>` 子域隔离；网关剥离外部 `X-Adep-*` 再签名；Service 时间窗校验；Phase 1a 共享密钥 `BOX_GATEWAY_SECRET`/`ADEP_GATEWAY_SECRET`（env 或 secret 文件，缺失 fail loud），secret 不入日志/仓库；直连基地址短签名头防伪造 `X-Adep-Direct-Base`；Phase 2 再按 Service 生成与轮换 |