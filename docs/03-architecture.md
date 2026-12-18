# 03 系统架构（v2：Hub + Agent + Service）

## 总体形态

系统分三层：

1. **Hub（阿里云）**：adep 控制面（登录、节点/服务/卷/构建元数据、调度器 Phase 1 单节点）、HTTP 流式网关、固定 BT TCP 中转入口、隧道汇聚。只存元数据与短期日志，不存游戏数据。
2. **adep-agent（家里 NAS，Docker 容器）**：主动出站 WSS 连接 Hub；管理本机 Docker 容器与本地目录卷；执行 Agent 端镜像构建；提供本地代理与状态上报；Hub 断连时继续维持容器运行。
3. **TorrentSeedBox Service（NAS 上的容器）**：Python 3.11 + libtorrent 常驻服务；前端 Vue 3 SPA 打包在同一镜像；业务 SQLite、种子数据、目录缓存与导出快照都落在节点 Volume。

```
        浏览器 / TorrentShopNX 客户端 / 下载客户端
          │  HTTPS (80/443)                    │  IPv6 直连（可选，Phase 0 验证后）
          ▼                                     │
┌──────────────────────────────────────┐        │
│         阿里云 Hub（轻量）            │        │
│  adep API / 控制台 / OIDC 登录        │        │
│  Node Registry · Service · Volume     │        │
│  BuildJob · 调度器（Phase1 单节点）    │        │
│  ┌────────────────┐  ┌─────────────┐ │        │
│  │ HTTP 流式网关   │  │ BT TCP 中转  │ │        │
│  │ box.<域名>      │  │ 固定端口16881│ │        │
│  └───────┬────────┘  └──────┬──────┘ │        │
│          └── 反向隧道汇聚 ───┘         │        │
└──────────────────┬───────────────────┘        │
                   │ Agent 主动出站 WSS/443       │
┌──────────────────▼───────────────────┐        │
│      家里 NAS：adep-agent（容器）      │◀───────┘ 直连发布 6881/8080
│  隧道客户端 · Docker 适配 · buildx     │
│  Volume 管理 / 本地代理 / 日志指标     │
│  ┌─────────────────────────────────┐ │
│  │ TorrentSeedBox Service 容器      │ │
│  │ FastAPI + libtorrent + Vue3 SPA  │ │
│  │ Volume → /var/lib/torrentseedbox │ │
│  └─────────────────────────────────┘ │
│  Volume（宿主机 /volume1/adep/...）    │
└──────────────────────────────────────┘
```

管理请求始终经 Hub 网关（`https://box.<域名>`）完成鉴权并注入签名头；公开只读路由 `/s/*`、`/catalog/*`、`/c/{token}/*`、`/healthz` 直接放行。IPv6 直连只面向公开路由与 BT 端口，`/api/*` 无 Hub 签名时由 Service 拒绝。

## 模块划分

### Hub（adep 仓库新增/扩展）

| 模块 | 职责 |
| --- | --- |
| `server/domains/nodes/` | 节点加入令牌、注册、心跳、标签、资源/IPv6 上报、在线状态、cordon/drain（Phase 2） |
| `server/domains/services/` | Service/Release/Instance/Ports/Events、单节点部署与 reconcile（Phase 1 单节点；多节点调度 Phase 2） |
| `server/domains/volumes/` | Volume 创建/绑定节点/用量/删除保护（配额/快照 Phase 2） |
| `server/domains/builds/`（或并入 services） | `build_jobs` 状态机、构建上下文下发、日志流、取消/重试 |
| `server/domains/tunnel/` 或 `adep-hub-relay` | 接受 Agent WSS、多路复用流表、HTTP/TCP 流转发、流控、限速与流量统计 |
| `server/domains/gateway/` + `deploy/edge` | 服务子域路由、Hub 登录校验、签名头注入、流式透传、WebSocket 升级 |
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
| ipv6 reporter | 采集 NAS 全局 IPv6 地址与端口发布能力上报 Hub（DDNS 自动化 Phase 2） |
| autonomy | 持久化期望状态与当前状态；Hub 断连时维持容器；重连按 revision 对账 |

### TorrentSeedBox Service（业务模块，沿用 v1 设计）

| 模块 | 职责 |
| --- | --- |
| `app/web/` | FastAPI 路由、网关签名校验、WebSocket、静态 SPA、异常处理 |
| `app/services/catalog.py` | 多上游目录源管理、同步、去重合并、搜索查询 |
| `app/services/catalog_publish.py` | 导出客户端兼容整包与 `catalog_diff.json` 快照、ETag |
| `app/services/tasks.py` | 任务编排：创建、暂停、恢复、重校验、删除、导入 |
| `app/services/shares.py` | 分享链接、统计、限速 |
| `app/services/settings.py` / `stats.py` | 设置热应用、磁盘与速率统计 |
| `app/engine/` | libtorrent session 生命周期、alert 泵、句柄封装、fastresume |
| `app/repo/` | SQLite 模型与查询（catalog_sources / games / published / tasks / shares / settings） |
| `app/catalog_http/` | 对外目录 HTTP 路由：整包、diff、ETag/304、可选令牌 |
| `app/share/` | 公开分享路由、路径安全校验、Range 响应、限速 |
| `web/` | Vue 3 SPA；目录页 `/games`，`/catalog/*` 让给目录源接口 |

## 核心流程

### 1. 发布与构建（Agent 端 buildx）

1. 用户在 Hub 控制台/CLI 对 Service 发起构建：Hub 创建 `build_jobs`（`queued`），记录项目、Service、release 草稿、dockerfile、目标平台、超时。
2. 调度到目标节点（Phase 1：唯一在线节点；偏好 Service 数据所在节点）；经隧道 `build` 流下发构建上下文 tar（或按授权的 git 引用拉取，Phase 1 用源码 tar 足够）。
3. Agent 在临时目录解包，执行 `docker buildx build --load -t adep/<project>-<service>:<releaseId> ...`；日志实时经 `logs`/`build` 流回传；成功返回镜像 tag/digest。
4. Hub 写入 `service_releases`（`image_ref`、`image_digest`），再下发 `reconcile`。
5. Agent 用本地镜像创建容器：接入 `adep-net`，挂载 Volume，应用资源限制/健康检查，若声明了 IPv6 直连端口则显式发布到宿主机 `[::]`；回传实例状态。首次部署创建 Volume 目录并写入必需配置。
6. 失败回滚：保留上一 release；健康检查不通过时 Agent 按策略重启并上报，Hub 标记 `unhealthy/failed`。

### 2. 管理访问与统一鉴权

1. 浏览器访问 `https://adep.<域名>`（Hub 控制台）登录；访问 `https://box.<域名>`（TorrentSeedBox）时由 Hub 网关检查登录会话/OIDC。
2. 网关剥离客户端自带的 `X-Adep-*` 头，校验登录后注入 `X-Adep-User-Id`、`X-Adep-Email`、`X-Adep-Service`、`X-Adep-Ts`、`X-Adep-Signature`（HMAC-SHA256，密钥为 Service 的 gateway secret，由 Agent 通过环境变量/secret 注入容器）。
3. 网关打开隧道 `http` 流 → Agent 本地代理 → `http://<service-container>:8080`；全程流式转发，不落 Hub 磁盘。
4. Service 对 `/api/*` 校验签名与时间窗（±60 秒），不通过返回 401；对 `/s/*`、`/catalog/*`、`/c/{token}/*`、`/healthz` 跳过校验；SPA 静态资源可公开读取但无敏感数据。
5. 直接通过 IPv6 访问 `http://[IPv6]:8080` 时只能使用公开路由；管理 API 因无签名被拒，管理操作统一走 Hub。

### 3. 公网 HTTP 分享与目录源

1. `GET https://box.<域名>/s/{token}` → 网关放行（公开路由）→ 隧道 → Service 返回分享页/元数据。
2. `GET https://box.<域名>/s/{token}/{path}` 支持 `HEAD`、`Range`（206/416）、`If-Range`；零缓冲流式转发，响应头透传 `Accept-Ranges`、`Content-Length`、`Content-Range`、`Content-Disposition`；Hub 可对分享流限速（按令牌/全局）并统计中转流量。
3. 目录源：`GET https://box.<域名>/catalog/zh_hans/ZH_Hans_catalog.json` 与 `/catalog/zh_hans/catalog_diff.json`，透传 `ETag`、`Last-Modified`、`If-None-Match` → 304，不 gzip。MB 级且 304 命中后流量可忽略。
4. IPv6 直连（Phase 0 通过后）：NAS Docker 将 Service `8080` 发布到宿主 `[::]:8080`（或单独直连端口）；分享/目录源链接可直接给 `http://[IPv6]:8080/...`，不占阿里云带宽。管理仍走 Hub。
5. 带宽控制：Hub 侧对 `/s/*` 响应按配置限速；BT TCP 中转独立限速与月流量预算（见流程 4）；IP 直连流量不经过 Hub，不计入阿里云。

### 4. BT 连通：IPv6 直连优先 + 固定 TCP 中转兜底

1. **出站做种**：libtorrent 默认主动连接 tracker/DHT/peer 并上传，不依赖入站端口，是基础能力。
2. **IPv6 直连**：Agent 上报 NAS 全局 IPv6 地址；Phase 0 验证路由防火墙可放行后，Service 声明发布 `6881/tcp` 与 `6881/udp` 到 `[::]`；Hub 展示 `[IPv6]:6881` 供客户端/分享页面复制；IPv6 地址变化时需更新（Phase 1 手动/重启上报，Phase 2 自动 DDNS）。
3. **IPv4 兜底 TCP 中转**：Hub/relay 监听固定端口（默认 `16881/tcp`，可配）→ 查 Service 映射 → 打开隧道 `tcp` 流 → Agent → Service `6881/tcp`。入站连接全部经阿里云，消耗出/入带宽；默认开启但受 `relay.bt_tcp.max_kbps` 与 `relay.bt_tcp.monthly_budget_gb` 约束，超限拒绝新连接并告警，可一键关闭。
4. **UDP（µTP/DHT）**：Phase 1 不做中转，依赖 IPv6 直连与出站；Phase 2 评估 WSS 数据报封装或 QUIC。
5. 端口对客户端展示：`<阿里云 IP>:16881`（TCP 中转）与 `[NAS IPv6]:6881`（直连）；Hub 做 TCP 探测并标记可用性。

### 5. 多上游目录同步与聚合

1. **上游源（catalog_sources）**：可配置任意多个：名称、类型（`json_url` / `local_file`）、主地址与备用镜像列表、语言标签（`zh_hans`/`en`/`ru`/`auto`）、优先级、启停、同步间隔、可选请求头。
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
- diff 结构：`{"deleted_topic_ids":[...],"added_or_updated":{"<langKey>":[全量...]}}`；`added_or_updated` 输出当前全量，墓碑记录历史已发布但当前不存在的 `topic_id`。
- ETag/304：整包与 diff 各自用发布字节 SHA-256 生成强 ETag，支持 `If-None-Match`→304、`HEAD`、`Last-Modified`、`Cache-Control: no-cache`；不 gzip。
- 发布时机：聚合成功且导出内容哈希变化时自动原子替换（先写临时目录再 rename）；管理端可手动重建。
- 访问控制：默认公开；可开启令牌前缀 `/c/{token}/{lang}/...`（默认关闭，公网暴露时开启并轮换）；`public_base_url` 默认 `https://box.<域名>`，也可展示 IPv6 直连 URL。

### 7. 开始下载与自动做种

1. 管理端 `POST /api/tasks` 提交 `game_id` 或 `magnet`；查目录取 magnet、规范化 infohash；已存在则返回/恢复。
2. 写入 `tasks`（`queued`），保存路径 `data/<btih>/`（位于 Volume 内）。
3. 调 libtorrent `add_torrent` → `fetching_metadata` → 元数据就绪 `downloading` → 完成后同一句柄继续上传进入 `seeding`（自动做种）。
4. 用户暂停 → `paused`；恢复回到下载/做种；删除停止并移除，可选删数据目录。
5. 导入已下载数据：按 `seed_mode` 快速做种或先全量校验（默认校验，可配）；Phase 1 后段/Phase 2 实现。

### 8. 任务状态机

```
queued ──▶ fetching_metadata ──▶ downloading ──▶ seeding
   │              │                   │              │
   │              ▼                   ▼              ▼
   └────────▶ checking ◀──────────── paused ◀────────┘
                  │                   │
                  ▼                   ▼
               seeding             (resume) ──▶ downloading / seeding
  任意状态 ──▶ error（带原因）   删除 ──▶ 移除记录（可选删数据）
```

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

### NAS 宿主机（Agent 数据根，默认 `/volume1/adep/`）

```
/volume1/adep/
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
  Caddy 证书与边缘配置
  relay 短期状态（不落业务数据、不落游戏文件）
```

- Service Volume 挂载为容器内 `/var/lib/torrentseedbox`；`/config` 与 `/data` 需备份/视重要性保留，`/cache`、`/exports` 可重建。
- 删除任务默认只删 DB 记录与 state，数据目录由用户勾选后删除；Volume 删除需 Hub 二次确认，Agent 执行时默认进入回收目录（保留 N 天，可配）。
- 阿里云磁盘不应随下载/做种/分享增长；日志与指标只在节点本地保留近期，Hub 仅存短摘要。

## 风险与对策

| 风险 | 对策 |
| --- | --- |
| 阿里云中转带宽不足 | Phase 0 实测；HTTP 分享限速/预算；BT TCP 中转默认限速+月预算；优先 IPv6 直连与出站做种；必要时升级带宽或独立大带宽 relay（Phase 2/3） |
| 大陆阿里云合规/风控 | 80/443 用已备案域名；BT 中转使用非 80/443 固定端口并可关闭；限速限额；遵守法律与版权要求；流量异常可及时关闭中转切换 IPv6/出站 |
| IPv6 不可达/地址变化/防火墙难配 | Phase 0 硬验收；不通过则走中转兜底；Agent 上报 IPv6 供展示；DDNS 自动化后置 |
| Agent 挂 docker.sock 权限过大 | 自用已接受；使用 docker-socket-proxy 收敛 API；只操作 adep 标签资源；专属数据目录白名单；非 privileged/host network；平台化时改 rootless/Kata/gVisor |
| Agent 容器内构建依赖宿主 BuildKit | Phase 0 实测 buildx/arm64 构建；失败保留应急预构建镜像；Phase 2 支持独立 buildkitd/registry |
| Hub 不可达/节点离线 | Agent 本地自治继续做种；重连按 revision 对账；页面标注 unreachable；管理操作排队或提示 |
| 单节点单盘故障 | Volume 绑定节点；文档提示重要数据备份/快照；Phase 2 支持快照与迁移导出 |
| 目录 JSON 体积大/上游不通 | 流式解析；本地缓存；失败保留旧数据；可配镜像/本地源；NAS 需可访问所选上游 |
| 客户端增量更新断链 | diff 全量 + 删除墓碑；ETag 未变 304 |
| 导出 `topic_id` 冲突 | 稳定来源前缀并持久化 |
| 冷门种子无元数据/无 peer | 展示状态与 peer 数；支持手动 tracker；可取消 |
| 磁盘写满 | 50GB 阈值暂停新任务并提示；不自动删数据 |
| 公网暴露管理端/分享 | 管理仅经 Hub 登录 + 签名头；公开路由只读；分享令牌随机可撤销；路径穿越防护；目录源令牌前缀可选 |
| 大文件下载占满上行 | 分享/中转限速；BT 上传限速；IPv6 直连分流；流量统计 |
| 跨域/子域 Cookie 与网关签名 | `box.<域名>` 子域隔离；网关剥离外部 `X-Adep-*` 再签名；Service 时间窗校验；secret 不入日志/仓库 |