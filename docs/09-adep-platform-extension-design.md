# 09 adep 平台扩展设计：Hub + adep-agent 分布式架构（去掉本机 Seeder）

> 前提：允许修改 / 扩展 `~/works/adep` 平台源码；主服务器是内存/磁盘有限的阿里云（有公网 IP，负责 80/443 与入口），家庭局域网有 NAS（大磁盘、大内存，无公网 IP，处于 NAT 后）。目标是用「中心控制面 + 可注册工作节点（adep-agent）」把 TorrentSeedBox 的全部功能和生命周期跑在 adep 上，不再要求用户在主服务器或本机常驻 Seeder。

## 1. 总体结论

平台扩展为 **Hub（控制面，阿里云）+ Agent（工作节点，家庭 NAS/Linux/Mac/Windows）** 两层：

- **Hub** 只保存元数据、调度与公网入口：登录/OIDC、项目与函数、Service/Volume 元数据、节点注册与调度、公网 HTTP 网关、L4 端口池、反向隧道接入、计费配额。运行在阿里云，内存占用小，不存游戏数据。
- **adep-agent** 是部署在 NAS 上的轻量守护进程：主动**出站**连接 Hub（无需公网 IP、无需路由器端口映射），上报资源、拉取镜像、运行常驻容器 Service、在本地大磁盘上管理 Volume、采集日志与指标；同时作为反向隧道终点，把 Service 端口通过隧道暴露给 Hub。
- **公网流量路径**：浏览器 / TorrentShopNX 客户端 / 下载客户端 → 阿里云 80/443（或 6881 等分配端口）→ Hub 网关 / L4 转发 → 反向隧道 → NAS 上的 adep-agent → 容器端口。
- **节点自治**：Hub 不可达时 NAS 上的 Service 继续运行（做种不中断），Agent 恢复连接后与 Hub 对账；容器与数据均不落在阿里云磁盘。

这组能力仍然需要上一版列出的原语（Service、Volume、L4 端口、流式 HTTP、Bridge、计费），但全部改为「面向多节点」：Service 调度到节点、Volume 绑定节点本地盘、端口在 Hub 路由、隧道由 Agent 主动建立。

## 2. 现有平台约束（源码证据）

| 现状 | 源码位置 | 影响 |
| --- | --- | --- |
| 函数为一次性 `docker run`，默认 `--network=none`、超时与内存限制 | `server/domains/functions/runtime/container-executor.ts` | 无法常驻、无法接收入站连接 |
| 函数默认 10s、上限 60s、128MB | `server/config-sections/ops.ts` | 无法长期做种 |
| 已有 OCI 镜像构建与运行时镜像 | `server/domains/functions/runtime/image-builder.ts`、`deploy/docker/adep-runtime.Dockerfile` | 可复用于 Service 镜像构建 |
| 存储单文件 50MiB、项目桶 1GiB | `server/domains/storage/routes.ts`（`MAX_UPLOAD_BYTES`） | 不能存游戏；不能替代 Volume |
| 网关只支持域名/路径 → 函数或静态托管 | `server/domains/gateway/*` | 需扩展服务上游与隧道转发 |
| 已有 `deploy/k8s`、`deploy/helm`、`deploy/edge`、`docker-compose.yml` | 仓库部署目录 | 可作为 Hub 部署与边缘层基础 |
| 长驻进程与 serverless 计费/伸缩模型有冲突（已有评估） | `docs/plans/chenfei-travel-migration-assessment.md` | Service 需独立计费维度与生命周期模型 |
| 已有 `jobs`、`realtime`、`appexport`、OIDC | `server/domains/*` | 复用为 Service 控制面、进度推送、导出与登录 |

## 3. Hub / Agent 架构

```text
                浏览器（Vue 3 SPA，控制台 / TorrentSeedBox 页面）
                                    │ HTTPS
                    ┌───────────────▼──────────────────────────┐
                    │  阿里云 Hub（内存/磁盘受限，无业务数据）  │
                    │  ┌────────────────┐  ┌────────────────┐  │
                    │  │ adep API/控制台 │  │ 调度器 / 配额   │  │
                    │  │ 函数·OIDC·DB    │  │ Volume 元数据   │  │
                    │  └────────────────┘  └────────────────┘  │
                    │  ┌────────────────┐  ┌────────────────┐  │
                    │  │ HTTP 流式网关  │  │ L4 TCP/UDP 入口 │  │
                    │  │ + 隧道汇聚     │  │ （端口池）      │  │
                    │  └───────┬────────┘  └───────┬────────┘  │
                    └──────────┼───────────────────┼───────────┘
                               │  反向隧道（Agent 主动出站 WSS/QUIC）
                 ┌─────────────┴───────────────────┴─────────────┐
                 │        adep-agent（家里 NAS，大磁盘/大内存）    │
                 │  ┌────────────┐ ┌──────────┐ ┌────────────┐   │
                 │  │ 隧道客户端 │ │ 容器运行时│ │ Volume 管理│   │
                 │  │ + 本地 HTTP │ │ Docker/  │ │ 本地磁盘   │   │
                 │  │   /L4 代理 │ │ containerd│ │ 配额/快照  │   │
                 │  └────────────┘ └──────────┘ └────────────┘   │
                 │  Service 容器：Python 3.11 + libtorrent（做种） │
                 │  Volume：/data（大容量硬盘）                   │
                 └───────────────────────────────────────────────┘
```

### 3.1 adep-agent（工作节点守护进程）

**形态**：
- 新增 `packages/agent`（TypeScript + Bun，`bun build --compile` 产出 Linux/Mac/Windows 单文件二进制），仓库与平台共享 `@adep/types` 中的隧道/调度协议类型；后续若中转性能成为瓶颈，可把隧道数据面换成 Go/Rust 实现但协议不变。
- 部署方式：`systemd` 服务、Docker 容器（挂载 `/var/run/docker.sock` 与数据盘目录）或 NAS 套件（Synology/TrueNAS 用 Docker 即可）。
- 注册流程：控制台「工作节点」生成一次性加入令牌 → 在 NAS 执行 `adep-agent join --hub https://<hub> --token <token> --data-dir /volume1/adep`（或 Docker 一行命令）→ Agent 生成节点 ID 与长期节点密钥 → 主动出站连接 Hub 隧道端点 → 上报主机名、架构、CPU/内存/磁盘容量、标签、IPv6 可达性 → 上线。

**职责**：
1. **隧道**：与 Hub 维持一条（或按需多条）出站长连接，承载控制 RPC、日志/指标上报、HTTP 代理流、L4 TCP 流、UDP 数据报；断线自动退避重连。
2. **容器运行时**：通过 Docker Engine API（默认，兼容 Podman）或 containerd 启动/停止/重启常驻容器；控制健康检查、资源限额（cgroup v2）、日志轮转、镜像拉取（优先 Hub 镜像仓库/内网缓存，其次公共源）。
3. **Volume 管理**：在 `--data-dir` 下按 Volume 创建目录/块设备（默认目录 + 配额；可选 ext4/xfs project quota、ZFS/btrfs dataset、loop 文件）；执行挂载、扩容、删除、用量统计、本地快照（有 ZFS/LVM 时）。
4. **本地代理**：只监听 `127.0.0.1` 随机端口；隧道客户端把 Hub 转发的连接/数据流转发到本机容器端口；L4 TCP/UDP 由隧道流经本地代理入容器端口，避免暴露 NAS 到整个局域网。
5. **可观测**：容器 stdout/stderr 采集（本地环形缓冲 + 批量上报），CPU/内存/磁盘/网络指标采样，健康状态上报；支持 `adep-agent logs/tail` 经隧道实时拉取。
6. **本地自治与对账**：持久化期望状态（desired state）与当前状态；与 Hub 断连时继续维持容器运行与定时任务，重连后按 revision 对账（重建/迁移/删除）；节点重启后自动恢复所有 `restartPolicy: always` 的 Service。

**节点安全**：节点密钥只用于隧道认证与节点作用域 API；Agent 不持有 Hub 数据库凭据与平台主密钥；Hub 永不需要主动拨号到 Agent（全部出站）；隧道 TLS 由 Hub 边缘终结（可选证书固定）。

### 3.2 Hub 新增组件

- **Node Registry & Scheduler（新域 `server/domains/nodes/`）**：节点注册/令牌、心跳、标签、资源快照、在线状态；调度器为 Service 选节点（见 §4.3）。
- **Tunnel Hub（新模块 `server/domains/tunnel/` 或独立进程 `adep-hub-relay`）**：接受 Agent 出站连接，维护 `nodeId ↔ 连接` 映射与多路复用流表；为 HTTP 网关和 L4 入口打开到指定节点/容器端口的流。建议**独立进程/服务**（而非塞进 Bun API 进程）：数据面转发占用连接与内存，独立后可按需重启、限制内存、避免影响控制面（也便于用 Go/Rust 实现高吞吐转发）。
- **镜像分发（可选）**：Hub 上运行轻量 registry 或缓存代理（NAS 出站拉取），镜像层只在节点落盘；阿里云磁盘有限时可直接让 Agent 从公共 registry/私有 registry 拉取，Hub 只存镜像引用与 digest。
- **控制面轻量化**：日志与指标默认存在节点本地（环形缓冲），Hub 仅保存指标聚合与最近 N 条日志，按需拉取完整日志；目录发布文件与游戏数据只在节点卷上，不占阿里云磁盘；静态前端可放 Hub 或节点不敏感。

## 4. 核心原语（面向多节点重新设计）

### 4.1 Service（常驻服务，调度到节点）

**声明**（`adep.config.ts`）：

```ts
export default {
  name: 'torrentseedbox',
  services: {
    box: {
      dockerfile: './service/Dockerfile', // 或 image
      command: ['python', '-m', 'app'],
      ports: [
        { name: 'http', containerPort: 8080, protocol: 'http', public: true },
        { name: 'bt', containerPort: 6881, protocol: 'tcp+udp', public: true },
      ],
      volumes: [{ name: 'data', mountPath: '/data' }],
      resources: { cpu: 2, memoryMb: 2048 },
      placement: { labels: ['disk=large'], node: 'nas-01' }, // 可选：指定节点或标签
      healthcheck: { httpGet: '/healthz', intervalSec: 15 },
      restartPolicy: 'always',
    },
  },
}
```

**数据模型**（`server/db/schema/service*.ts`）：
- `services`：项目、名称、期望 revision、目标节点约束、状态。
- `service_releases`：不可变版本（镜像 digest、命令、端口、卷、资源、健康检查、环境变量快照），支持回滚。
- `service_instances`：实例（service_id、node_id、容器 ID/名称、状态 `pending/starting/running/unhealthy/stopped/failed/unreachable`、退出码、时间戳）。
- `service_ports`：协议、容器端口、公网端口（或 HTTP 路径/域名）、隧道状态、可达性探测结果。
- `service_events`：审计事件。

**运行时**：
- 调度到节点后，Hub 通过隧道下发 `reconcile` 指令（携带完整期望状态与 revision）；Agent 执行 `docker pull` / 创建 / 启动 / 健康检查；状态与事件回传。
- 资源限额：cgroup v2 CPU/内存、pids、磁盘 IO 权重；日志大小/份数限制；容器非 root、只读根文件系统（除挂载卷）、去掉特权能力、seccomp。
- 健康检查：HTTP/TCP 探针由 Agent 本地执行，失败按策略重启并上报；连续失败通知 Hub。
- 发布/回滚：构建（或拉取）新镜像 → 新 release → Agent 用新配置重建容器（保留 Volume）→ 健康通过后更新当前版本；失败回滚旧 release。
- 隔离：NAS 上默认 Docker 容器隔离；平台可对不可信多租户场景升级 gVisor/Kata 选项。

### 4.2 Volume（节点本地持久卷）

- **归属**：Volume 创建时绑定目标节点（默认调度到满足 placement 的节点，创建后不可跨节点漂移；需要迁移时走快照/导出，而不是热迁移）。
- **数据模型**：`volumes`（项目、名称、node_id、容量上限、已用、driver、状态、路径标识）、`volume_mounts`（service ↔ volume ↔ mountPath ↔ 读写）、`volume_snapshots`（节点支持时）。
- **驱动**（在 Agent 内）：`dir`（默认，目录 + 配额/用量统计）、`project-quota`（ext4/xfs project quota 强制限额）、`zfs` / `btrfs`（dataset + 快照）、`loop`（块文件 + 文件系统，跨平台兜底）。Hub 只记录元数据与配额，实际数据落在 NAS 大磁盘上。
- **生命周期**：创建 → 挂载到 Service → 发布保留 → 扩容（Agent 在线时执行；离线时排队）→ 快照/恢复 → 删除（二次确认；节点离线时记录待执行，Agent 上线后执行）。
- **配额与计量**：Hub 配额限制单卷/项目总容量；Agent 上报用量（定时 + 变更时），接入计费（GB·月）。
- **数据保护**：节点支持快照时按策略定时快照；删除默认延迟清理（回收站目录保留 N 天可配）。

### 4.3 调度（Placement）

- **约束优先**：显式 `node` 指定 > 标签匹配（`disk=large`、`arch=arm64`、`ipv6=true`、`region=home`）> 项目默认节点。
- **有状态服务**：已挂载 Volume 的 Service 固定在其 Volume 所在节点；仅当该节点下线时允许人工迁移（通过快照/重新下载到新节点），不自动迁移。
- **无状态服务**：可调度到任意满足资源的在线节点，支持在线扩容/滚动发布。
- **资源门槛**：过滤内存/CPU 不足、磁盘剩余低于阈值的节点；支持节点 `cordon/drain`（停止新调度、迁移无状态服务、等待任务结束）。
- **节点离线**：`unreachable` → 服务保留为「未知运行」（Agent 本地继续运行）；Hub 网关对经隧道路由的请求返回 503 并提示节点离线；Agent 重连后按 revision 对账恢复。

### 4.4 反向隧道协议（核心）

Agent 主动连接 `wss://<hub>/api/v1/agent/tunnel`（443 出站，穿透家用 NAT 与公司网络），TLS 由 Hub 边缘终结，使用节点令牌鉴权。单条连接内**多路复用**多条流：

| 流类型 | 方向 | 用途 |
| --- | --- | --- |
| `control` | 双向 | 心跳、reconcile 指令、状态/事件上报（JSON 帧） |
| `logs` / `metrics` | Agent → Hub | 日志批量上报 / 指标采样 |
| `http` | Hub → Agent | 一个 HTTP 请求/响应（含 Range 流式转发、WebSocket 升级） |
| `tcp` | Hub → Agent | L4 公网 TCP 端口转发到容器端口 |
| `udp` | 双向数据报 | L4 公网 UDP（µTP/DHT）数据报，按源地址会话封装 |
| `rpc` | 双向 | 控制台发起的临时操作：拉日志、探测端口、重启、查看容器状态 |
| `build` | Hub → Agent / 日志回流 | 下发构建上下文与参数、回传构建日志与结果（镜像引用/digest） |

- **多路复用实现**：基于 WebSocket 二进制帧 + 自定义流帧（`OPEN / DATA / END / RST / WINDOW`）或 yamux 风格库；每流独立流控窗口，避免大文件下载阻塞控制心跳。
- **吞吐**：HTTP/TCP 流零拷贝或分块转发（16–64KB 块），不落盘；大文件 Range 下载全程流式通过隧道，不进入 Hub 内存缓冲。
- **UDP 封装**：Phase 1 在 WSS 上以长度前缀帧封装 UDP 数据报，Hub 维护 `(公网端口, 客户端源地址) → 隧道/会话` 表，60s 空闲超时；Phase 2 可切到 QUIC 连接承载数据报以减少开销（Agent 出站 UDP 443/8443，需 NAT 允许 UDP 出站）。
- **多连接**：大流量节点可按需开多条隧道（池化），Hub 按负载分配流；心跳与控制在独立流，互不阻塞。
- **安全**：节点令牌作用域仅限本节点；隧道只允许访问被调度到该节点的容器端口与卷；Hub 校验流目标在允许列表内，禁止任意端口探测/内网穿透（与「内网穿透产品」区分开）。

### 4.5 公网 HTTP / L4 入口（阿里云）

Hub 上的入口层（复用 `deploy/edge` 的 Caddy/OpenResty 或独立 `adep-hub-relay`）：

- **HTTP/HTTPS（80/443）**：`/{service}` 路径或子域（如 `box.<slug>.<域名>`）路由到隧道 `http` 流 → Agent → 容器 HTTP 端口。**流式不缓冲**，透传 `Range/If-Range/Content-Range/Content-Length/Content-Disposition/ETag/If-None-Match/304`、支持大响应、长连接、WebSocket；路由超时独立于云函数网关。
- **L4 TCP（6881 等）**：从平台端口池（如 30000–39999，或按需指定段）分配公网端口给 Service；入口按端口查表打开 `tcp` 流到节点容器端口；空闲超时、连接数上限、可选来源限速。
- **L4 UDP（6881/udp）**：入口监听 UDP 端口，按源地址建会话表，经 `udp` 流封装给 Agent；Agent 侧以临时 socket 向容器端口发包并回传响应。
- **端口地址展示**：控制台显示 `<阿里云公网 IP 或域名>:<分配端口>` 与协议，并自动从公网回连探测 TCP/UDP 可达性。
- **流量现实与直连增强**（重要）：家用宽带无公网 IP 时，所有 Inbound 流量必须经阿里云中转，会消耗阿里云带宽。平台提供以下缓解与增强：
  1. **按量限速与预算**：分享下载、L4 转发按 Service/令牌限速，配置月度流量上限（接入计费/配额）。
  2. **目录源流量很小**：目录 JSON + diff 仅 MB 级且 ETag 命中 304，经隧道中转成本可忽略。
  3. **BT 出站做种**：BT 节点本身可主动出站连接其他 peer 并上传（不依赖入站）；L4 中转用于补齐入站连通性，可单独开关/限制。
  4. **IPv6 直连**：若家庭宽带分配了公网 IPv6（国内宽带常见），Agent 上报 AAAA/端口，Hub 展示 `[IPv6]:端口` 直连地址，可绕过阿里云中转；TorrentShopNX 与下载客户端支持 IPv6 时优先直连。
  5. **同局域网直连 / 用户自定义隧道**：家庭内客户端可直连 NAS 局域网地址；高级用户可自行把 NAS 上的 `frp/Cloudflare Tunnel` 指向 Agent 本地端口，Hub 仅登记直连 URL。
  6. **大带宽中继可选**：如阿里云带宽不足，可将 `adep-hub-relay` 单独部署到带宽更大的 VPS（只做隧道汇聚与转发，不存数据、不跑控制面）。

### 4.6 Service ↔ 平台能力（Bridge）

- Agent 注入到容器的环境变量：`ADEP_SERVICE_ID`、`ADEP_NODE_ID`、`ADEP_SERVICE_TOKEN`（短期、可轮换、作用域=本服务）、`ADEP_INTERNAL_URL`。
- 节点隧道提供内网能力代理：项目数据库（受限 SQL/链式或项目直连串）、`realtime.publish`、`secrets.get`（仅本服务绑定）、`storage.*`、日志写入；由 Hub 校验服务身份。
- 云函数可通过 `ctx.cloud.service.invoke(serviceName, ...)` 经隧道调用服务内网端口（可选；TorrentSeedBox 全逻辑在服务内时不需要）。
- OIDC：浏览器访问 Service 公网路由时携带平台 access token，Hub 网关校验后透传签名身份头 `X-Adep-User`，Service 自行做权限；`/s/*`、`/catalog/*` 设为公开路由。

### 4.7 镜像构建（放在 adep-agent 上，Hub 不构建 Service 镜像）

**结论**：Service 的 Docker 镜像构建默认由 **adep-agent 在节点本地执行**（构建节点称为 builder），Hub 只编排构建任务、保存镜像 digest/元数据与构建日志摘要。现有 `server/domains/functions/runtime/image-builder.ts` 的 Hub 端 `docker build` 仅保留给函数使用，不用于 Service（阿里云内存/磁盘有限，不适合拉构建上下文、跑 BuildKit 与存层缓存）。

**构建节点要求**：
- 能力标签：`builder=true`（默认所有安装了 Docker 的 Agent 都带，可按需关闭）；NAS 内核支持 cgroup v2、overlayfs 即可。
- 工具：Docker Engine + `docker buildx`（BuildKit）；推荐 rootless BuildKit 或独立 `buildkitd` 容器，避免 Dockerfile 构建期获得宿主 Docker 特权。
- 磁盘：单独 `build-cache` 卷（如 `/var/lib/adep/buildkit`）持久化层缓存，避免重复构建；定期清理策略由 Hub 下发。

**构建流程**：
1. `adep publish` / 控制台发起构建：Hub 创建 `build_jobs` 记录（项目、service、release、git 引用或源码快照、dockerfile 路径、目标平台 `linux/amd64` / `linux/arm64`、环境变量/secret 引用）。
2. 调度器选一个 `builder=true` 且在线的节点（可指定节点或标签；优先选择 Service 目标节点以减少镜像搬运）。
3. Hub 通过隧道 `build` 流下发任务与构建上下文（源码 tar 分块传输，或由节点直接按授权 git 拉取）；Agent 在隔离的临时目录解包。
4. Agent 执行 `docker buildx build`（默认 `--load` 载入本地 Docker；多架构时 `--platform` 列表构建）。构建日志经隧道实时流式回 Hub 并落日志。
5. 成功：Agent 返回镜像本地 tag（如 `adep/<slug>-<service>:<releaseId>`）、镜像 ID/digest、大小、耗时；Hub 写 `service_releases.image_ref` / `image_digest`。失败：返回最后 N KB 日志与错误原因，release 不写入。
6. 随后 `reconcile` 直接用本机镜像启动容器（无需再 `docker pull`）；若 Service 被调度到其他节点，见下「跨节点镜像」。

**构建特性**：
- **超时与重试**：构建属于长任务，不能挂在 HTTP 请求上；`build_jobs` 状态机 `queued → sending_context → building → succeeded|failed|cancelled`，默认超时 15–30 分钟可配，支持取消与重试；构建期间 Agent 上报心跳与阶段（解析 Dockerfile、拉基础镜像、执行各 step）。
- **多架构**：NAS 多为 arm64、部分节点 x86；构建时声明 `platforms: ['linux/amd64','linux/arm64']`，Agent 有 `buildx`+QEMU 时可交叉构建，否则只构建本机架构并在 Hub 提示目标节点不匹配。
- **构建缓存**：Agent 本地 BuildKit 缓存持久化在 `build-cache` 卷；支持 `--cache-from/--cache-to`（可选接 registry cache）；Hub 记录缓存命中概览。
- **安全**：构建不可信 Dockerfile 约等于在节点上执行任意代码——构建使用独立临时工作目录、隔离 buildkit 实例、默认禁止 `--privileged`/宿主网络，构建期允许出网拉依赖但需经节点出站白名单（可选），构建镜像基础层来源可配镜像加速；节点令牌不暴露给构建上下文。
- **Secret**：`docker build --secret` 或构建环境变量由 Hub 下发一次性 secret 引用（不写入日志、不落 release 快照）。

**跨节点镜像**（Service 需要在非构建节点运行时）三种方式，按需选择：
1. **同节点构建（默认）**：有 Volume 的有状态 Service（如 TorrentSeedBox）固定在其数据节点，直接让该节点当 builder，镜像不搬。
2. **节点间镜像同步**：Hub 下发 `image.export/import` 任务，从构建节点 `docker save` 经隧道流式传给目标节点 `docker load`（不经过 Hub 磁盘，流量经阿里云中转，大镜像不划算，仅适合内网或小镜像）。
3. **镜像仓库**：配置项目级 registry（Hub 轻量 registry 仅存元数据不可行时，用外部/自建 registry 或仅让 Agent 推送到配置的仓库），构建完成后 push、目标节点 pull；Hub 只保存镜像引用与 digest。

**配置与 API**：
- 配置：`services.build.enabled`、默认超时、`build-cache` 路径、是否允许构建期出网、允许的基础镜像/registry 列表。
- API：`POST /api/v1/projects/:id/services/:name/build`（可 `release` 一起）、`GET .../builds/:id`、`POST .../builds/:id/cancel`；CLI `adep services build`。
- 数据表：`build_jobs`（id、项目、service、release 草稿、builder_node_id、状态、日志尾部、错误、开始/结束时间、镜像引用与 digest、平台列表）。

## 5. TorrentSeedBox 在 Hub + Agent 上的映射

| 能力 | 承载位置 |
| --- | --- |
| Vue 3 SPA | Hub 静态托管（API 走函数或 Service 路由） |
| 管理 API、登录 | Hub 函数 + OIDC 管理员白名单；或全部在 Service 容器 `/api` 内，网关透传身份 |
| 多上游目录同步与聚合 | NAS 上的 Service 容器内执行（大内存；定时任务在容器内或 Hub cron 经隧道触发） |
| 下载 / 做种 / fastresume | NAS Service 容器（Python 3.11 + libtorrent），Volume 挂载 `/data`、`/config/state` |
| BT 连通性 | Agent 出站 + Hub L4 端口转发（TCP/UDP）；IPv6 直连优先；出站做种兜底 |
| 数据管理 | Service API 读 Volume 用量与目录；删除/清理在节点本地执行 |
| HTTP 分享 `/s/{token}` | Hub 443 流式网关 → 隧道 → NAS Service 8080；大文件 Range 流式透传（带宽经阿里云，受限速/预算控制，或 IPv6/局域网直连） |
| 目录源 `/catalog/{lang}/...` | 同上；文件仅 MB 级，304 命中后几乎无流量 |
| 重启/升级/回滚 | Hub 发布 release → 隧道下发 → Agent 重建容器（保留 Volume）→ 健康检查；fastresume 恢复做种 |
| 节点离线 | NAS 上做种继续；Hub 显示 `unreachable`，页面提示；重连对账 |
| 备份/迁移 | Volume 本地快照；`adep export --with-data` 打包配置+卷数据；迁到新节点/新 Hub |
| 计费与配额 | 节点资源（CPU/内存/卷容量）+ Hub 中转流量（分享/L4）+ 端口数，按项目计量 |

**用户流程**：阿里云部署 Hub → 在 NAS 上用一行命令安装并注册 `adep-agent`（生成加入令牌）→ 控制台创建项目/发布 Service（选择节点标签 `disk=large`，自动建卷并挂载、分配 HTTP 路由与 6881 端口）→ 等待 Agent 拉镜像启动 → 浏览器打开 TorrentSeedBox → 选游戏下载/做种/分享/发布目录源。阿里云全程只跑轻量控制面与隧道转发，不落游戏数据。

## 6. 代码落点（adep 仓库）

| 变更 | 位置 | 说明 |
| --- | --- | --- |
| 新包 `packages/agent` | 隧道客户端/多路复用、容器运行时（Docker API）、**镜像构建（buildx/BuildKit + 构建上下文接收 + 构建缓存）**、Volume 驱动、日志指标采集、本地代理、CLI（`join/status/logs/leave`） | `bun build --compile` 发布多平台二进制；Docker 镜像入口；协议类型来自 `packages/types` |
| 新域 `nodes` | `server/domains/nodes/*` + `server/db/schema/node*.ts` | 节点令牌/注册/心跳/标签/资源/在线状态/`cordon/drain` |
| 新域 `services` | `server/domains/services/*` + `server/db/schema/service*.ts` | Service/Release/Instance/Ports/Events、调度器、reconcile 下发 |
| 新域 `volumes` | `server/domains/volumes/*` + schema | 卷绑定节点、配额、快照、用量 |
| 隧道汇聚 | `server/domains/tunnel/*` 或独立进程 `adep-hub-relay`（推荐独立进程） | 接受 Agent 出站连接、流表、HTTP/TCP/UDP 转发、流控与限速 |
| HTTP 网关扩展 | `server/domains/gateway/*`、`deploy/edge/*` | 服务路由类型、流式透传、WebSocket、路由到隧道 |
| L4 入口 | 新 L4 监听模块（Hub 或 relay 进程）+ 端口池配置 | TCP/UDP 监听、与端口映射表、会话表、探测 |
| 配置 | `server/config-sections/nodes.ts` / `services.ts` / `tunnel.ts`（端口池、隧道、卷配额、中转限速开关） | 新增 Config 段 fail loud + `.env.example` 同步 |
| CLI / 配置模型 | `packages/cli`（`adep nodes ...`、`adep services ...`）、`packages/types` | `adep.config.ts` 增补 `services`、`placement` |
| 导出/自托管 | `server/domains/appexport/*`、`adep serve` | 导出包包含服务 compose、Agent 可选、Volume 数据导出；`adep serve` 本地也能起服务容器 |
| 部署制品 | `deploy/k8s`、`deploy/helm`、`docker-compose.yml` | Hub 组件拆分（API / edge / relay）；Agent 安装脚本与 systemd 单元 |
| 计费配额 | `server/domains/billing/*`、`license/*` | 节点资源、卷、流量（中转/直连区分）、端口计量 |
| 控制台 UI | `app/` 新增「工作节点」「服务」「存储卷」「端口」面板 | 复用 `docs/design-spec.md` token |

## 7. 分期落地

### Phase 1：Hub + 单 Agent 最小闭环

0. Agent 端镜像构建：`adep-agent` 内置 `docker buildx` 构建任务与构建上下文传输、`build_jobs` 状态与日志流；默认在目标数据节点本地构建 `--load`，无需 Hub 构建镜像。

1. `packages/agent`：注册、出站 WSS 隧道、心跳、Docker 容器生命周期、日志尾部、本地目录 Volume。
2. `nodes` 域：节点令牌、在线状态、资源上报、控制台列表。
3. `services` 域最小版：发布/启动/停止/重启/删除、健康检查、单节点调度、reconcile。
4. Hub 隧道汇聚 + HTTP 流式路由：Service 的 8080 端口经 Hub `https://...` 暴露，Range/304 流式透传。
5. L4 TCP 转发（先支持 TCP；UDP 作为下一步）：分配公网端口 → 隧道 `tcp` 流 → 容器 6881。
6. CLI/配置：`adep-agent` 安装命令、`adep services deploy/logs`。
7. 验收：在阿里云 Hub + 家里 NAS Agent 环境部署 TorrentSeedBox 容器；外网 `curl -r` 验证 `/s/` 206；BT 客户端经 `<HubIP>:<端口>` 验证 TCP 做种入站；重启 Agent 后容器与做种自动恢复；阿里云磁盘基本不增长（游戏数据只在 NAS）。

### Phase 2：分布式扩容与生产化

1. 多节点调度（标签/资源/节点亲和、`cordon/drain`、多 Agent 扩容）、节点离线自治与对账。
2. Volume driver 增强（project quota、ZFS/btrfs 快照、扩容、回收站）、用量与快照。
3. UDP 转发（WSS 数据报封装，后评估 QUIC）、IPv6 直连上报、端口可达性探测。
4. Service Bridge（项目 DB、realtime、secrets、日志、`service.invoke`）、指标与面板。
5. 计费/配额（节点资源、卷、Hub 中转流量限速与预算）、告警。
6. 导出包与 `adep serve` 支持 services/volumes；安全加固（容器隔离选项、节点令牌轮换、审计）。
7. 验收：两个 NAS Agent 分别跑不同 Volume 的 Service 并正常调度；拔掉一个节点网络时其容器继续做种、恢复后对账；Volume 扩容/快照恢复；流量限额生效。

### Phase 3：体验与生态

1. Service 模板市场（TorrentSeedBox 一键模板：建卷、端口、HTTP 路由、节点选择）。
2. 大带宽独立 relay 部署包（`adep-hub-relay` 可单装到另一台 VPS）。
3. 边缘节点高级形态：Home Assistant 类 NAS 套件、节点监控告警推送。
4. 大文件对象存储增强（分片上传 >50MB、预签名直传、Range 优化）用于封面/日志归档等非做种数据。

## 8. 风险与取舍

| 风险 | 说明 | 应对 |
| --- | --- | --- |
| 阿里云中转带宽 | 无公网 IP 时分享与 BT 入站流量都经阿里云，带宽与流量成本高 | 转接限速与月度预算；目录源本身小；优先 IPv6 直连；BT 支持出站做种；relay 可独立部署到大带宽 VPS |
| 阿里云内存/磁盘有限 | 控制面 + 隧道 + 数据库要轻量 | 游戏数据与日志只在节点；Hub 只存元数据与短期指标；relay 独立进程定内存上限；静态前端可外置；不用 Hub 托管大文件 |
| 节点离线 / 机器休眠 | NAS 关机、断网或重启导致 Service 不可达 | Agent 重启自启；节点离线保留运行态与数据；重连对账；页面明确提示；BT 做种在 Agent 本地不受 Hub 影响 |
| 数据只在单节点 | Volume 绑定节点，节点坏盘丢数据 | 支持 ZFS/btrfs/云盘快照；导出包备份；重要项目定时快照；镜像可重新下载 |
| 用户容器安全 | 平台在用户机器上跑任意容器，Node 上执行不受信代码 | 容器非 root/只读根fs/能力裁剪/seccomp；可选 gVisor；节点令牌作用域限制；隧道只允许访问已调度容器端口，不能当内网穿透工具 |
| 端口被滥用 | 分配公网 TCP/UDP 端口可能被扫描/滥用 | 端口池白名单、默认不公网、按服务申请与限速、异常连接告警、可一键封禁端口 |
| NAT/UDP 穿透 | 部分家用网络限制 UDP 出站或要求特殊配置 | UDP 隧道走 WSS（TCP 443）作为默认；QUIC 仅作为优化；不可用时降级为仅 TCP 做种与出站连接 |
| 协议复杂度 | 隧道多路复用 + HTTP/TCP/UDP 流控实现门槛高 | Phase 1 聚焦 HTTP 流 + TCP 流 + 控制流，UDP 后置；复用成熟 mux 库；协议类型收敛在 `@adep/types` 并有契约测试 |

## 9. 备选方案（不改造平台时）

- 上一版混合架构（adep 控制面 + 用户本机 Seeder）或阿里云同机 Docker 侧车，作为 Platform Extension 落地前的过渡。
- 若只想要「立刻可用」而不等平台扩展：先在阿里云 Hub 之外，用一条现成的 frp/反向隧道把 NAS 上的 TorrentSeedBox 服务映射到阿里云端口，同时把 adep 作为前端/控制面——这验证了本方案的流量路径与带宽预期，但不具备节点调度、卷管理、一键部署等平台能力。