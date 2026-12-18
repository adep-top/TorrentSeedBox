# 09 adep 平台扩展设计：Hub + adep-agent 分布式架构

> 状态：**实施架构（v2，2026-12-18 评审定稿）**。替代 08 的混合方案。
>
> 前提与约束：
> - 允许修改/扩展 `~/works/adep` 平台源码。
> - 阿里云主服务器（中国大陆、已备案域名、公网 80/443）内存与磁盘有限，公网带宽规格待 Phase 0 实测；家里 NAS 磁盘大、内存大、可跑 Docker，但宽带无公网 IPv4、无法对外提供 80/443；公网 IPv6 是否存在与可入站待 Phase 0 实测。
> - 定位：**先自用私有化**（单管理员），接口与模块按可演进设计；平台化能力后置。
> - 「去掉本机 Seeder」的边界：**NAS 上仍需常驻 adep-agent（Docker 容器）与由其托管的 TorrentSeedBox 容器**，用户不再手工维护 Seeder；不追求完全零本地常驻组件。
> - Phase 1 只做**单节点最简闭环**；多节点调度、UDP 中转、通用 L4 端口池、计费、Service Bridge、K8s/Helm 全部后置。

## 1. 总体结论与设计原则

平台扩展为 **Hub（阿里云，控制面与轻量入口）+ adep-agent（家里 NAS，Docker 容器工作节点）**：

- **Hub**：保存节点/服务/卷/构建/端口/事件元数据；提供登录、控制台、调度（Phase 1 单节点）、反向隧道汇聚、HTTP 流式网关、**固定 BT TCP 中转端口**、IPv6 直连信息登记。**不存游戏数据、不跑数据面容器、不构建 Service 镜像**。
- **adep-agent**：部署在 NAS 的 Docker 容器；主动出站 WSS 连接 Hub（无需公网 IPv4/路由器映射）；管理宿主机 Docker（经收敛后的 socket 通道）；执行 Service 镜像 buildx 构建；管理节点本地 Volume；提供本地代理、日志/指标采集、IPv6 上报与离线自治。
- **TorrentSeedBox Service**：运行在 NAS 上的常驻容器（Python 3.11 + libtorrent + FastAPI + Vue 3 SPA）；Volume 落在 NAS 大磁盘；业务数据与文件不经过阿里云磁盘。
- **公网路径**：
  - 管理/目录源/分享：客户端 → 阿里云 443（`box.<域名>`）→ Hub 网关（登录校验 + 签名头）→ WSS 隧道 → NAS Agent → Service 8080（流式，不缓冲）。
  - BT 入站：优先 `[NAS IPv6]:6881` 直连（Phase 0 通过后启用）；IPv4 兜底走 `<阿里云IP>:16881/tcp` 固定端口中转（限速 + 月预算，可关闭）；出站做种始终可用。
- **安全边界**：Agent 挂载 Docker 通道接近宿主 root 权限，属于自用场景明确接受的残余风险；通过 docker-socket-proxy、标签白名单、专属目录、非特权容器等收敛，平台化前需 rootless BuildKit/gVisor 等强化。

**设计原则**：
1. **最小闭环优先**：先把「阿里云 Hub + 单 NAS Agent + 单 Service + 本地构建 + HTTP 流式 + BT TCP 兜底 + 统一登录」跑通，再扩分布式能力。
2. **数据面不上云**：游戏数据、种子、目录缓存、导出快照只在 NAS Volume；阿里云磁盘不随业务增长。
3. **控制面与数据面分离**：Hub 不放大文件/长连接业务状态；隧道转发流式零缓冲，必要时可拆独立 relay 进程。
4. **可演进**：域边界、协议类型进 `@adep/types`、表结构一次设计到位；Phase 1 实现子集，不强加多租户计费/强隔离。
5. **先实测后假设**：Phase 0（文档 11）不通过不进入 Phase 1 编码。

## 2. 现有平台约束（源码证据）

| 现状 | 源码位置 | 影响 |
| --- | --- | --- |
| 函数为一次性 `docker run`，默认 `--network=none`、超时与内存限制 | `server/domains/functions/runtime/container-executor.ts` | 无法常驻、无法接收入站连接 |
| 函数默认 10s、上限 60s、128MB | `server/config-sections/ops.ts` | 无法长期做种 |
| 已有 OCI 镜像构建与运行时镜像 | `server/domains/functions/runtime/image-builder.ts`、`deploy/docker/adep-runtime.Dockerfile` | 仅函数使用；Service 镜像改由 Agent 本地构建 |
| 存储单文件 50MiB、项目桶 1GiB | `server/domains/storage/routes.ts`（`MAX_UPLOAD_BYTES`） | 不能存游戏；不能替代 Volume |
| 网关只支持域名/路径 → 函数或静态托管 | `server/domains/gateway/*` | 需扩展服务子域上游、流式转发与签名头注入 |
| 已有 `deploy/k8s`、`deploy/helm`、`deploy/edge`、`docker-compose.yml` | 仓库部署目录 | Phase 1 只用 Compose + edge；K8s/Helm 后置 |
| 长驻进程与 serverless 计费/伸缩模型有冲突 | `docs/plans/chenfei-travel-migration-assessment.md` | 自用阶段不做计费；平台化时补独立计量 |
| 已有 `jobs`、`realtime`、`appexport`、OIDC、license | `server/domains/*` | 复用登录与控制台；构建任务可参考 jobs 模式 |
| AGENTS.md 约束 | `AGENTS.md` | 域插件只命名导出、跨域走 ctx/`shared/`/`packages/types`；`contracts/` 冻结；DB schema 高冲突区；改动需跑质量门（typecheck/lint/test/db:check-parity/test:contracts/build/test:e2e/audit:gate/validate:docs/validate:arch/test:mutation 或 `pnpm run gates`） |

技术栈：Bun 宿主 + Elysia + Drizzle（SQLite/PG）+ Nuxt/Vue 3 + Naive UI。新增代码遵循现有目录与质量门；Phase 1 不修改 `contracts/` 冻结契约，协议类型先放 `packages/types` 并在实现时评估是否升格。

## 3. 总体架构

```text
        浏览器 / TorrentShopNX 客户端 / 下载客户端
          │ HTTPS 443 (主入口)                    │ IPv6 直连（Phase 0 通过后）
          ▼                                       │
┌─────────────────────────────────────────────┐   │
│            阿里云 Hub（内存/磁盘受限）          │   │
│  adep API / 控制台 / OIDC 登录                │   │
│  Node Registry · Service · Volume · BuildJob │   │
│  ┌──────────────────┐  ┌──────────────────┐  │   │
│  │ HTTP 流式网关      │  │ 固定 BT TCP 中转   │  │   │
│  │ box.<域名> 443     │  │ :16881（限速/预算）│  │   │
│  └────────┬─────────┘  └────────┬─────────┘  │   │
│           └── 隧道汇聚（多路复用 WSS）──┘        │   │
└──────────────────────┬──────────────────────┘   │
                       │ Agent 主动出站 WSS/443      │
┌──────────────────────▼──────────────────────┐   │
│        家里 NAS：adep-agent（Docker 容器）      │◀──┘ 6881 TCP/UDP、8080（公开路由）
│  隧道客户端 · Docker 适配（socket-proxy）        │
│  buildx 镜像构建 · 本地代理 · 日志/指标 · IPv6  │
│  ┌─────────────────────────────────────────┐ │
│  │ TorrentSeedBox Service 容器（adep-net）  │ │
│  │ FastAPI + libtorrent + Vue 3 SPA         │ │
│  │ Volume → /var/lib/torrentseedbox         │ │
│  └─────────────────────────────────────────┘ │
│  Volume：/volume1/adep/volumes/...（大磁盘）   │
└───────────────────────────────────────────────┘
```

### 3.1 adep-agent（Docker 容器工作节点）

**交付形态**：
- 新增 `packages/agent`（TypeScript + Bun，编译为单文件二进制或直接 Bun 运行时打进 Docker 镜像 `adep-agent`）。
- NAS 上以 Docker Compose 运行：`adep-agent` + 可选 `docker-socket-proxy`（Agent 经 proxy 访问 Docker API）；`/volume1/adep:/adep` 挂载为数据根。
- 加入流程：Hub 控制台生成一次性加入令牌 → NAS 配置 `agent_token` secret → `docker compose up -d` → Agent 用令牌向 Hub 注册，生成节点 ID 与长期密钥（保存在 `/volume1/adep/agent/`）→ 主动连接 `wss://adep.<域名>/api/v1/agent/tunnel` → 上报主机名、架构、CPU/内存/磁盘、标签（`arch=arm64`、`builder=true` 等）、IPv6 地址 → online。

**职责**：
1. **隧道**：维护出站 WSS（Phase 1 单连接多路复用；后续可多连接池化），承载 control/logs/metrics/http/tcp/build/rpc 流；心跳与断线指数退避重连。
2. **Docker 适配**：经 `docker-socket-proxy` 调用 Docker API；只操作带 `adep.*` 标签的容器/卷/网络；创建共享 bridge 网络 `adep-net` 并让 Service 容器加入；容器以非 root、只读根文件系统（Volume/临时目录除外）、drop capabilities、no-new-privileges 运行；按声明发布 IPv6 直连端口；健康检查本地执行；日志环形缓冲。
3. **镜像构建**：镜像内置 docker CLI + buildx 插件，经宿主机 Docker 通道调用 BuildKit 执行 `docker buildx build --load`；接收构建上下文 tar、回传日志/镜像 tag/digest；支持超时与取消（详见 §4.6）。
4. **Volume**：在 `/adep/volumes/<name>` 创建目录并只挂载白名单路径；统计用量；删除默认移入 `/adep/trash/<name>-<ts>` 延迟清理；Phase 2 增配额/快照驱动。
5. **本地代理**：Service 的 HTTP/业务端口默认只在 `adep-net` 内可达；Agent 将隧道流转发到 `http://<service-container>:<port>`，不在 LAN 监听；仅显式声明的直连端口由 Docker 发布到宿主 `[::]`。
6. **IPv6 上报**：采集 NAS 全局 IPv6 地址与发布能力上报 Hub 展示；Phase 1 地址变化需手动/重启刷新，DDNS 自动化 Phase 2。
7. **可观测**：容器 stdout/stderr 环形缓冲 + 批量上报；CPU/内存/磁盘采样；支持经 `rpc` 流拉日志、探活、重启。
8. **本地自治与对账**：持久化 `desired-state.json` 与 `current-state.json`；Hub 断连时继续维持容器与做种；重连按 revision 对账（创建/重建/删除/配置变化）；Agent 或 NAS 重启后自动恢复 `restartPolicy: always` 的 Service。

**权限边界（重要）**：
- 挂载 `docker.sock` 等价于接近宿主机 root；自用已接受。缓解：
  - Agent 不直接挂 `/var/run/docker.sock`，经 `docker-socket-proxy` 限制可用 API（containers/images/build/volumes/networks；关闭 exec/privileged/host 等非必要项）。
  - Agent 自身非 privileged、无 host network/PID、capabilities 裁剪、根文件系统只读（`/adep` 可写）；不挂宿主机业务目录。
  - 数据目录白名单与资源标签由 Agent 强制检查；节点密钥只用于隧道认证，不持有 Hub DB 凭据/主密钥。
  - 明确残余风险：构建与创建容器仍可能通过 Docker API 影响宿主机；平台化前需 rootless/独立 buildkitd/Kata/gVisor。
- Hub 永不主动拨号到 Agent；全部 Agent 出站连接。

### 3.2 Hub 新增组件

| 组件 | 说明 |
| --- | --- |
| Node Registry（新域 `nodes`） | 节点令牌/一次性加入令牌、心跳、标签、资源/IPv6 快照、在线状态；cordon/drain 表结构预留，Phase 2 实现 |
| Service 管理（新域 `services` + `builds`） | services/releases/instances/ports/events、`build_jobs`；Phase 1 单节点调度与 reconcile；多节点 Phase 2 |
| Volume 元数据（新域 `volumes`） | 卷绑定节点、挂载关系、用量、删除保护；配额/快照 Phase 2 |
| Tunnel Hub（`tunnel` 域或独立进程 `adep-hub-relay`） | 接受 Agent WSS；维护节点连接与流表；为 HTTP 网关与 BT TCP 中转打开流；流控、限速、流量统计。Phase 1 可同机进程，内存受限；Phase 2/3 可拆独立进程/独立 VPS |
| HTTP 网关 + 鉴权（`gateway` + `deploy/edge`） | `box.<域名>` 路由、Hub 登录检查、剥离伪造头、注入签名头、流式转发、WS 升级；目录 JSON 不 gzip |
| BT TCP 中转（Hub 或 relay 进程内） | 固定端口（默认 16881）监听 → 查服务映射 → 隧道 `tcp` 流 → Service 6881；速率限制与月流量预算、开关、统计 |
| 控制台 | adep 控制台新增「工作节点」「服务」「存储卷」「构建/日志」「流量与中转」面板；TorrentSeedBox SPA 由 Service 自己托管 |
| 镜像/制品 | Phase 1 无 registry：Agent 本地构建并 `--load`；Agent 镜像本身提前构建后 `docker load`/私有 registry；Phase 2 增跨节点同步或外部 registry |

**控制面轻量化**：
- 日志与指标完整数据存节点本地环形缓冲，Hub 只存最近 N 条摘要与指标聚合；按需拉取日志。
- 目录发布文件与游戏数据只在 NAS Volume，不存 Hub；Hub 数据库只存元数据（SQLite 足够单机自用）。
- 阿里云出方向带宽是公网分享与大流量的瓶颈，不是 Hub 内存；Phase 0 实测后决定中转限速/预算，必要时拆独立大带宽 relay。

## 4. 核心原语

### 4.1 Service（常驻服务，Phase 1 单节点）

**声明**（`adep.config.ts` 或 Hub 控制台）：

```ts
export default {
  name: 'torrentseedbox',
  services: {
    box: {
      dockerfile: './service/Dockerfile',       // 或 image（Phase 1 以 Agent 本地 buildx 为主）
      command: ['python', '-m', 'app'],
      ports: [
        { name: 'http', containerPort: 8080, protocol: 'http', exposure: 'hub_http' },
        { name: 'http-direct', containerPort: 8080, protocol: 'http', exposure: 'ipv6_direct', enabledByDefault: false },
        { name: 'bt', containerPort: 6881, protocol: 'tcp+udp', exposure: 'ipv6_direct', enabledByDefault: false },
        { name: 'bt-relay', containerPort: 6881, protocol: 'tcp', exposure: 'bt_tcp_relay' },
      ],
      volumes: [{ name: 'torrentseedbox', mountPath: '/var/lib/torrentseedbox' }],
      resources: { cpu: 2, memoryMb: 2048 },
      healthcheck: { httpGet: '/healthz', intervalSec: 15 },
      restartPolicy: 'always',
      env: { TSB_PUBLISH_BASE_URL: 'https://box.example.com' },
      secretRefs: ['ADEP_GATEWAY_SECRET'],
    },
  },
}
```

**Phase 1 支持子集**：单节点、单实例、单主卷、目录卷、http/tcp 端口、固定 BT TCP 中转、IPv6 直连（可选）、buildx 本地构建、健康检查、重启策略、资源限额（CPU/内存）、环境变量与 secret 注入、日志尾部。多实例、滚动发布、多节点亲和、Service Bridge 不在 Phase 1。

**数据模型**：见 `04-data-model.md`：`services`、`service_releases`、`service_instances`、`service_ports`、`service_events`、`build_jobs`。

**运行时**：
- Hub 下发 `reconcile`（完整期望状态 + revision）→ Agent 执行创建/重建/启动/健康检查 → 回传状态/事件。
- 容器安全：非 root、只读根文件系统（除 Volume 与 tmpfs）、drop caps、no-new-privileges；CPU/内存 cgroup 限额；日志轮转限制。
- 健康检查本地执行，失败按策略重启并上报；连续失败事件通知 Hub。
- 发布/回滚：构建成功 → 新 release → Agent 重建容器（保留 Volume）→ 健康通过更新当前版本；失败保留旧 release。

### 4.2 Volume（节点本地持久卷）

- **归属**：创建时绑定节点；绑定后不自动漂移；迁移走快照/导出（Phase 2）。
- **Phase 1 驱动**：`dir`（目录卷 `/adep/volumes/<name>`）+ 用量统计 + 删除保护（默认进回收目录，保留 N 天）。
- **Phase 2 驱动**：`project-quota`（ext4/xfs prjquota，需挂载选项支持）、`zfs`/`btrfs`（dataset/快照）、`loop` 兜底；扩容、快照、恢复。
- 模型：`volumes`、`volume_mounts`；配额/计量/计费后置。
- Volume 数据只在 NAS；Hub 仅元数据与最近用量。

### 4.3 调度（Placement）

- **Phase 1**：单节点；Service 必须调度到在线节点（通常只有一台 NAS）；`placement` 支持 `node`/`labels` 字段但不做复杂打分。
- **Phase 2**：显式 `node` > 标签匹配（`disk=large`、`arch=arm64`、`builder=true`、`ipv6=true`）> 项目默认节点；有状态 Service 固定 Volume 所在节点；无状态可多节点；资源门槛与 `cordon/drain`；节点离线保留本地运行与重连对账。
- 节点离线：Hub 显示 `unreachable`；经隧道请求返回 503/提示；Agent 本地继续运行容器与做种；重连对账。

### 4.4 反向隧道协议（核心）

Agent 主动连接 `wss://adep.<域名>/api/v1/agent/tunnel`（443 出站，穿透家用 NAT），TLS 由 Hub 边缘终结，握手阶段用节点密钥鉴权。单连接内多路复用多条逻辑流（WebSocket 二进制帧 + 自定义 `OPEN / DATA / END / RST / WINDOW`，或成熟 mux 库；每流独立流控窗口，避免大文件下载阻塞控制心跳）。

| 流类型 | 方向 | Phase 1 | 用途 |
| --- | --- | --- | --- |
| `control` | 双向 | ✅ | hello/心跳、reconcile、状态/事件、revision 对账（JSON 帧） |
| `http` | Hub → Agent | ✅ | HTTP 请求/响应（含 Range 流式、WebSocket 升级）→ 容器 8080 |
| `tcp` | Hub → Agent | ✅ | 固定 BT TCP 中转端口 → 容器 6881 |
| `build` | 双向 | ✅ | 构建上下文 tar、参数、构建日志/结果回流 |
| `logs` / `rpc` | 双向 | ✅ | 日志尾部、探活、重启、状态查询 |
| `metrics` | Agent → Hub | ✅ | CPU/内存/磁盘/容器状态/IPv6 采样（低频） |
| `udp` | 双向 | 后置 Phase 2 | BT UDP 中转数据报（长度前缀封装；后续评估 QUIC） |

- **吞吐**：HTTP/TCP 流分块（16–64KB）零缓冲转发，不落盘；大文件 Range 不进入 Hub 内存缓冲。
- **多连接**：Phase 1 单连接；后续大流量节点可开多连接池按负载分配，控制流独立不阻塞。
- **安全**：节点令牌作用域仅限本节点；Hub 只允许打开调度到该节点的 Service 端口与卷；流目标校验白名单，禁止任意端口探测/内网穿透。
- **断连**：指数退避重连；重连先上报当前状态，再接收 reconcile；revision 单调递增，幂等执行。

### 4.5 公网入口、IPv6 直连与 BT 连通

**HTTP/HTTPS（80/443，主入口）**：
- `https://box.<域名>` → Hub 网关校验登录 → 注入签名头 → 隧道 `http` 流 → Agent → Service 8080。
- 流式零缓冲，透传 `Range/If-Range/Content-Range/Content-Length/Content-Disposition/ETag/If-None-Match/Last-Modified`、长连接、WebSocket；目录 JSON 不 gzip；路由超时独立于普通 API。
- 公开路由白名单：`/s/*`、`/catalog/*`、`/c/{token}/*`、`/healthz`（免登录）；其他路径（含 `/api/*`、SPA）需要登录。未登录访问 `/api/*` 由网关直接 401/跳转，不进入隧道。

**IPv6 直连（Phase 0 通过后启用，一等增强路径）**：
- Agent 上报 NAS 全局 IPv6；Service 声明 `ipv6_direct` 端口后，Docker 将容器 6881 TCP/UDP 与可选 8080 发布到宿主 `[::]`。
- BT：客户端/peer 直接连 `[IPv6]:6881`，流量不经阿里云；分享/目录源：`http://[IPv6]:8080/s/...`、`/catalog/...`，不占阿里云带宽。管理 API 无 Hub 签名仍被 Service 拒绝。
- 地址变化：Phase 1 展示最近上报地址（可手动/重启刷新）；Phase 2 自动 DDNS/更新提示。
- 若 Phase 0 不通过：保持 `ipv6_direct` 关闭，仅用 Hub 中转 + 出站做种；不阻塞 Phase 1。

**BT TCP 兜底中转（Phase 1）**：
- Hub/relay 监听固定端口 `16881/tcp`（可配）→ 查表 → 隧道 `tcp` 流 → Agent → Service `6881/tcp`。
- 默认开启（用户决策），但带 `max_kbps`（总限速，Phase 0 后定值）与 `monthly_budget_gb`（月流量预算，超限拒绝新连接并事件告警）及一键关闭开关；统计中转字节数。
- 固定单端口，不做通用多端口 L4 端口池（Phase 2）；不进 80/443。
- **带宽方向提醒**：NAS 上传给 peer 的数据路径为 NAS →（阿里云入方向）→ 阿里云 →（出方向）→ peer；阿里云**出方向带宽**是瓶颈/计费点。Phase 0 必须测阿里云出方向带宽与流量单价。

**BT UDP**：Phase 1 不做中转；依赖 IPv6 直连 6881/udp 与出站；Phase 2 再做 WSS 数据报封装或 QUIC。

**流量缓解组合**：
1. 出站做种（基础能力，不经云）。
2. IPv6 直连（Phase 0 通过后优先，绕过云）。
3. 目录源体积小且 304 命中流量低，经 Hub 成本可忽略。
4. 分享与 BT TCP 中转限速/月预算；超预算自动停中转。
5. 同局域网直连 NAS；用户可自行另配 frp/Cloudflare Tunnel 仅作备选（不作为交付依赖）。
6. Phase 2/3 可选独立大带宽 relay 部署包。

**合规**：阿里云大陆节点上中转 BT 流量存在云厂商风控/投诉风险；遵守当地法律法规与版权要求，BT 中转使用非 80/443 端口、可随时关闭，优先 IPv6 直连/出站做种。

### 4.6 鉴权与网关身份传递

- 登录统一由 Hub 负责（adep OIDC/账号 + 管理员白名单）；TorrentSeedBox Service 不再有 `/api/auth/login` 与管理员密码。
- Hub 网关对管理路由：
  1. 删除客户端传入的所有 `X-Adep-*` 头；
  2. 校验 Hub 会话/OIDC，未登录返回 401 或跳转登录；
  3. 生成 `X-Adep-User-Id`、`X-Adep-Email`、`X-Adep-Service`、`X-Adep-Ts`、`X-Adep-Signature = hex(HMAC-SHA256(gateway_secret, METHOD\nPATH\nX-Adep-User-Id\nX-Adep-Ts))`；
  4. 打开隧道 `http` 流转发。
- Service 中间件：`/api/*` 必须校验签名与时间窗（默认 ±60s），失败 401；`/healthz`、`/s/*`、`/catalog/*`、`/c/{token}/*` 免校验；SPA 静态文件可公开读取（不含敏感数据）。
- `gateway_secret`：Hub 按 Service 生成，随 reconcile 经隧道下发，Agent 以 secret 文件/环境变量注入容器；不写日志、不入库明文、不进前端、不入仓库；Phase 2 支持轮换。Phase 1 可用 Hub 配置文件中的一个共享 secret 简化，Service 仍按上述头校验。
- 日志脱敏：不打印完整磁力私密 tracker 参数、分享令牌、gateway_secret、节点密钥。

### 4.7 镜像构建（adep-agent 本地 buildx）

**结论**：Service 镜像由 **adep-agent 在 NAS 本地构建**；Hub 不构建 Service 镜像（现有 `image-builder.ts` 仅函数使用）。用户已确认首版即做 Agent 端 buildx。

**节点要求**：
- 能力标签 `builder=true`；Docker Engine、`docker buildx` 插件；Phase 0 实测 NAS 架构与 buildx 可用性。
- Agent 容器内置 docker CLI + buildx，经挂载的宿主机 Docker 通道（socket-proxy）调用宿主 Docker Engine/BuildKit；构建缓存由宿主 BuildKit 管理（可选独立 buildkitd/缓存卷）。
- 构建基础镜像拉取：NAS 出网访问 Docker Hub/镜像加速；Phase 0 确认可用性；可配基础镜像镜像源。

**流程**：
1. CLI/控制台发起构建：Hub 建 `build_jobs`（`queued`），记录项目、Service、dockerfile、源码引用/tar、目标平台（默认本机架构 `linux/arm64`）、超时（默认 15–30 分钟）、是否需要部署。
2. 调度 builder：Phase 1 选在线节点（优先 Service 目标节点）；经隧道 `build` 流发送构建上下文 tar（分块）与参数。
3. Agent 在临时目录解包，执行 `docker buildx build --load -t adep/<project>-<service>:<releaseId> ...`；日志实时回传（Hub 仅存尾部，完整在节点）。
4. 成功：返回本地 tag、镜像 ID/digest、大小、耗时；Hub 写 `service_releases.image_ref/image_digest`，状态 `succeeded` → 下发 reconcile 启动。
5. 失败/超时/取消：状态对应写入，保留日志；release 不生效；可重试。
6. 清理：临时构建目录删除；缓存按策略保留/清理。

**特性**：
- 状态机：`queued → sending_context → building → succeeded | failed | cancelled`。
- 多架构：Phase 1 构建本机架构（NAS arm64 或 amd64）；需要交叉架构时 Phase 2 配 QEMU/buildx 多平台或外部 CI。
- 缓存：宿主 BuildKit 缓存；可挂载独立缓存卷；定期清理策略由 Hub 下发。
- Secret：`docker build --secret` 一次性下发，不写入日志与 release 快照。
- 构建安全：临时目录隔离；禁止 `--privileged`/宿主网络；默认不把节点令牌传入构建上下文；构建出网默认允许（拉依赖），后续可加白名单。**残余风险**：不可信 Dockerfile ≈ 在 NAS 上执行任意代码（构建阶段）；自用可接受，平台化前需 rootless BuildKit / 独立构建节点 / 强隔离。
- 跨节点镜像（Phase 2）：同节点构建（Phase 1 默认）；节点间 `docker save/load` 经隧道（流量经阿里云，仅小镜像）；外部/自建 registry push/pull（多节点推荐）。

## 5. TorrentSeedBox 在 Hub + Agent 上的映射

| 能力 | 承载位置 |
| --- | --- |
| Vue 3 SPA | 构建进 Service 镜像，由 Service 托管；经 Hub `box.<域名>` 访问（IPv6 直连仅公开路由） |
| 管理登录 | Hub 登录 + 管理员白名单；Service 校验 Hub 网关签名头，无独立管理员密码 |
| 管理 API | Service 容器 `/api`；业务数据只在 Service SQLite（Volume） |
| 多上游目录同步与聚合 | Service 容器内执行（大内存、可写缓存）；定时任务在 Service 进程内 |
| 下载 / 做种 / fastresume | Service 容器（Python 3.11 + libtorrent），Volume 挂 `/var/lib/torrentseedbox` |
| BT 连通 | 出站做种 + IPv6 直连（Phase 0 通过后）+ Hub 固定 TCP 中转兜底（限速/预算/开关） |
| 数据管理 | Service 读写 Volume；删除/清理在节点本地；Hub 只做 Volume 删除确认 |
| HTTP 分享 `/s/{token}` | Hub 443 流式网关 → 隧道 → Service 8080（或 IPv6 直连 8080）；Range 透传；分享限速 |
| 目录源 `/catalog/{lang}/...` | 同上；MB 级、ETag/304、不 gzip；可配 `public_base_url` 与 IPv6 直连前缀 |
| 镜像构建与部署 | Hub 发 build_jobs → 隧道 → Agent buildx → 本地镜像 → reconcile 启动 |
| 重启/升级/回滚 | Hub 发布 release → Agent 重建容器（保留 Volume）→ 健康检查 → fastresume 恢复做种；失败回滚旧 release |
| 节点离线 | NAS 上做种继续；Hub 显示 unreachable；重连对账 |
| 备份/迁移 | Volume 本地备份/SQLite 在线备份；Phase 2 快照与导出迁移；游戏数据可在必要时重新下载 |
| 流量与配额 | Phase 1 仅记录中转/分享流量与月预算门限；计费配额 Phase 2/3 |

**用户流程**：
1. 阿里云部署改造后的 Hub（Compose + Caddy + 域名/证书）；控制台登录。
2. 控制台生成 Agent 加入令牌 → 在 NAS 上配置 `agent_token` 并 `docker compose up -d` → Agent 上线。
3. 控制台创建 Service（或导入 `adep.config.ts`）→ 发起构建 → Agent 本地 buildx 构建并启动 → 自动创建 Volume 与 `box.<域名>` 路由。
4. 浏览器打开 `https://box.<域名>`（Hub 登录后）→ 配置上游目录 → 同步 → 选游戏下载/做种/分享/发布目录源。
5. 阿里云全程只跑轻量控制面、网关与固定 TCP 中转，不落游戏数据。

## 6. 代码落点（adep 仓库）

| 变更 | 位置 | Phase | 说明 |
| --- | --- | --- | --- |
| 新包 `packages/agent` | 隧道客户端/多路复用、Docker 适配（socket-proxy）、buildx 构建、Volume 目录管理、本地代理、日志指标、IPv6 上报、CLI（`join/status/logs/leave`） | P1 | Docker 镜像交付；协议类型共享 `@adep/types` |
| 新域 `nodes` | `server/domains/nodes/*` + `server/db/schema/node*.ts` | P1 | 加入令牌/节点/心跳/标签/资源/IPv6/状态；cordon/drain 预留 |
| 新域 `services`（含 builds） | `server/domains/services/*` + schema `service*.ts` | P1 | Service/Release/Instance/Ports/Events、build_jobs、单节点 reconcile；多节点调度 P2 |
| 新域 `volumes` | `server/domains/volumes/*` + schema | P1 | 目录卷创建/挂载/用量/删除保护；配额/快照 P2 |
| 隧道汇聚 | `server/domains/tunnel/*` 或独立 `adep-hub-relay` 进程 | P1 | 接受 Agent 出站 WSS、流表、HTTP/TCP 转发、流控、限速与统计 |
| HTTP 网关扩展 | `server/domains/gateway/*`、`deploy/edge/*` | P1 | 服务子域路由、登录校验、剥离/注入签名头、流式透传、WS 升级 |
| BT TCP 中转 | 隧道/relay 内固定端口监听 + 配置 | P1 | 16881 默认、限速、月预算、开关、统计；非通用 L4 端口池 |
| 配置段 | `server/config-sections/nodes.ts`、`services.ts`、`tunnel.ts`（含 relay 配置） | P1 | fail loud + `.env.example` 同步 |
| CLI / 类型 | `packages/cli`（`adep nodes ...`、`adep services ...`）、`packages/types` | P1 | `adep.config.ts` 增补 `services`；协议契约测试 |
| 导出/自托管 | `server/domains/appexport/*`、`adep serve` | P2 | 导出包包含 services/volumes 配置与可选 Agent；本地可起服务容器 |
| 部署制品 | `deploy/edge`、`docker-compose.yml`、Agent Compose 示例/安装文档 | P1 | Hub 拆分（API/edge/relay）与 Agent 部署模板；K8s/Helm 后置 P3 |
| 计费/配额、Bridge、市场 | `billing/*`、`license/*`、service bridge、控制台模板 | P2/P3 | 平台化阶段 |
| 控制台 UI | 新增「工作节点」「服务」「存储卷」「构建」「流量与中转」面板 | P1 | 复用现有设计 token；TorrentSeedBox 自有 SPA 在 Service 内 |

**adep 工程约束**：新增域只命名导出；跨域只走 ctx/`shared/`/`packages/types`；不改 `contracts/` 冻结契约（如确需改动另行 freeze 流程）；DB schema 变更走迁移与 `db:check-parity`；完成实现后跑 `pnpm run gates` 全套质量门。

## 7. 分期落地

### Phase 0：实测验证门（先做，文档 11）

- 实测阿里云规格/带宽（出方向）、家宽上行、IPv6 入站可达性与稳定性、NAS Docker/buildx/磁盘/架构、Hub 轻量基线、临时反向隧道路径。
- 输出实测数据与 go / 调整后 go / no-go 结论；确定 `ADEP_BT_RELAY_MAX_KBPS`、`ADEP_BT_RELAY_MONTHLY_BUDGET_GB`、是否启用 IPv6 直连、是否需要升级带宽或独立 relay。
- **不通过不进入 Phase 1 编码。**

### Phase 1：单节点最简闭环（自用）

1. `packages/agent`：Docker 镜像、加入/隧道/心跳/资源与 IPv6 上报、Docker 适配（socket-proxy、标签限制、`adep-net`）、目录 Volume、日志/状态、自治对账。
2. `nodes` 域：一次性令牌、注册、在线状态、标签/资源、控制台节点列表。
3. `services` + `builds` 域：Service 声明/部署/停止/重启/删除、reconcile、健康检查；`build_jobs` 状态机与日志。
4. Agent 端 buildx 构建：上下文传输、`--load`、缓存、超时/取消、镜像 tag/digest 回传。
5. 隧道汇聚 + HTTP 流式网关：`box.<域名>` 路由、Range/304/HEAD/WS、统一 Hub 登录与签名头注入、Service 端校验。
6. BT TCP 固定端口中转（默认 16881）+ 限速 + 月预算 + 开关 + 统计；IPv6 地址上报与直连端口发布（Phase 0 通过时）。
7. CLI/配置：Agent 加入与诊断、`adep services deploy/logs`、配置段与 Compose 示例。
8. TorrentSeedBox Service MVP：见 `07-roadmap.md` 1b（多上游、目录发布、libtorrent 下载/自动做种/fastresume、数据管理、分享 Range、Vue 3 SPA、签名校验）。
9. 端到端验收：见 `07-roadmap.md` 1c 的 10 条（阿里云磁盘不增长、`curl -r` 206、目录源 304、BT 中转/直连可用、重启恢复、鉴权拒绝伪造头等）。

**明确不在 Phase 1**：多节点调度、cordon/drain、UDP 中转、通用 L4 端口池、计费/配额、Service Bridge、gVisor/Kata、模板市场、K8s/Helm、导出包增强、自动 DDNS。

### Phase 2：分布式与生产化

1. 多节点调度（标签/资源/亲和、cordon/drain、多 Agent）、节点离线对账增强。
2. 通用 L4 端口池、UDP 中转（WSS 数据报封装，后评估 QUIC）、IPv6 自动 DDNS/变化上报、端口可达性探测。
3. Volume 驱动增强（project quota、ZFS/btrfs 快照、扩容、回收站策略）、用量与快照恢复。
4. Service Bridge（项目 DB、realtime、secrets、日志、`service.invoke`）、指标面板与告警。
5. 计费/配额（节点资源、卷、中转流量限速与预算）、独立 `adep-hub-relay` 包。
6. 镜像分发增强：跨节点 save/load 或外部/自建 registry、rootless BuildKit/独立 buildkitd、构建出网白名单。
7. 导入已有数据做种完整实现；分享限速/密码/并发增强；安全加固（密钥轮换、审计、隔离选项）。

### Phase 3：平台化与生态

1. 多租户计费/权限/角色；模板市场（TorrentSeedBox 一键模板）；独立大带宽 relay 安装包；NAS 安装脚本/套件；`adep export`/`adep serve` 支持 services/volumes；License/商业化（如需要）；多语言发布/RSS/排行等体验。

## 8. 风险与取舍

| 风险 | 说明 | 应对 |
| --- | --- | --- |
| 阿里云带宽未知/不足 | 无公网 IPv4 时 HTTP 分享与 BT 入站经阿里云中转，出方向带宽是瓶颈与费用点 | Phase 0 实测出方向带宽与单价；限速 + 月预算；优先 IPv6 直连与出站做种；目录源 MB 级；必要时升配或拆独立 relay（P2/3） |
| 大陆云厂商 BT 风控/合规 | 中转 BT 流量可能被警告/封禁；版权合规责任 | 非 80/443 固定端口、限速限额、可一键关闭；优先直连/出站；遵守法律与版权；监控流量异常 |
| 家宽 IPv6 不确定 | 路由器防火墙、前缀变化、光猫限制可能导致直连不可用 | Phase 0 硬验收；不通过则关闭 `ipv6_direct` 走中转+出站；地址上报展示，DDNS P2 |
| Agent 挂 docker.sock 权限大 | 容器内可经 Docker API 影响宿主机，socket-proxy 也不能完全消除 | 自用明确接受；proxy 限端点、标签白名单、专属目录、非特权容器；平台化前 rootless/Kata/gVisor |
| Agent 端构建风险 | 不可信 Dockerfile 在 NAS 执行任意代码；宿主机 BuildKit 依赖 | 自用接受；临时目录隔离、禁 privileged/host net、secret 不入上下文；P2 rootless/独立 buildkitd/出网白名单；Phase 0 先验证 buildx 可用 |
| 阿里云内存/磁盘有限 | Hub + 网关 + relay + 数据库需轻量 | Hub 只存元数据与短日志；游戏/导出/缓存只在 NAS；日志环形缓冲在节点；relay 独立定内存上限；Phase 0 实测基线 |
| 节点离线/休眠/重启 | NAS 关机、断网导致 Service 不可达 | Agent/容器自动重启策略；Hub 断连本地继续做种；重连对账；页面提示 unreachable；fastresume 恢复 |
| 单节点单盘故障 | Volume 绑定单节点，坏盘丢数据 | 提示重要数据备份；SQLite 在线备份到另一磁盘；P2 快照/导出迁移；游戏数据可重新下载 |
| 隧道实现复杂 | 多路复用 + 流控 + 大流量转发门槛高 | Phase 1 只做 control/http/tcp/build/logs/rpc；复用成熟 mux/流控设计；协议类型进 `@adep/types` 并有契约测试；UDP/QUIC 后置 |
| 网关签名/伪造头 | 客户端伪造 `X-Adep-*` 绕过鉴权 | 网关先剥离再注入；Service 校验 HMAC + 时间窗；secret 仅注入容器；公开路由白名单最小化；安全抽查 |
| 上游 GitHub raw 不通 | NAS 无法同步官方目录 | 配置镜像源（jsDelivr/GitLab/自建）或本地文件上游；主备镜像故障转移；Phase 0 测出网 |
| 端口被滥用/扫描 | 16881 与 IPv6 6881 暴露公网 | 固定单端口、限速限额、可关闭、连接与流量监控；目录源令牌前缀默认关闭可开启；阿里云安全组限制 22 来源 |
| 数据只在节点/无多副本 | 「分布式扩容」当前仅单节点，多副本需 P2 | 文档明确 Phase 1 单节点；多节点调度/快照迁移 P2；不承诺有状态服务自动迁移 |

## 9. 备选与过渡方案

- **Phase 0 临时验证**：不改造 adep 前，用现成 frp / SSH 反向隧道 / WireGuard 把 NAS 测试端口映射到阿里云，验证「NAS → 阿里云 → 公网」的 HTTP Range 与 BT 带宽；测完拆除，不作为交付架构。
- **Mac mini 单机方案**：旧 v1 架构保留在 git 历史，仅可作开发/离线试用，不作为生产数据面。
- **纯 adep 云函数**：不可行（见 08 平台约束）；只做目录展示无意义。
- **独立 relay**：若阿里云主服务器带宽/内存不足，Phase 2/3 可将 `adep-hub-relay` 单装到另一台大带宽 VPS（仅隧道汇聚与转发，不存数据、不跑控制面）。
- **外部 registry**：若 NAS buildx 不稳定或未来多节点，可用 CI/外部 registry 构建多架构镜像，Agent 只拉取；不改变 Hub/Agent 架构。