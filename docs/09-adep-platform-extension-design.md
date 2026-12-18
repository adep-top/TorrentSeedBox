# 09 adep 平台扩展设计：让 TorrentSeedBox 全生命周期跑在 adep 上（去掉本机 Seeder）

> 前提：允许修改 / 扩展 `~/works/adep` 平台源码。目标是把「本机常驻 Seeder」变成 adep 平台的一等能力（托管常驻服务 + 持久卷 + 公网端口 + 流式 HTTP），TorrentSeedBox 不再需要用户自备 Mac mini / Docker，部署、运行、做种、分享、目录源发布、备份、导出、销毁全部在 adep 内完成。

## 1. 结论

仅靠现有云函数（10–60s、128MB、无入站网络、无本地盘、存储单文件 50MB）无法承载 BT 引擎。需要在 adep 平台新增一组**有状态应用原语**，把平台从「Serverless 函数 + 静态托管」扩展到「Serverless 函数 + 常驻服务（容器）」两类计算形态：

| 新原语 | 解决的问题 | TorrentSeedBox 对应能力 |
| --- | --- | --- |
| **Service（常驻服务容器）** | 进程长驻、可重启、有状态、可暴露多协议端口 | libtorrent 做种进程、Web/API、本地调度 |
| **Volume（持久卷）** | 大容量持久块存储（百 GB–TB 级），跨发布保留 | 游戏数据、SQLite、fastresume、导出快照 |
| **L4 Port（TCP/UDP 公网端口）** | 入站裸 TCP/UDP 转发（BT 需要 TCP + UDP） | 6881 做种、µTP、DHT、入站 peer |
| **Streaming HTTP Gateway** | 大文件 Range、长连接、不缓冲的反代 | `/s/{token}` 分享、`/catalog/*` 目录源 |
| **Service Bridge（服务↔平台能力）** | 容器访问项目数据库/实时/日志/内部调用 | 控制面与数据面同库同权限 |
| **Lifecycle & Metering** | 发布/回滚/健康检查/指标/备份/配额计费 | 生命周期完整闭环 |

「本机 Seeder」被替代为平台上的一个 **Service 实例**（OCI 容器，镜像里打包 Python 3.11 + libtorrent + 后端），挂载 Volume、绑定 TCP/UDP 端口、由平台网关暴露 HTTP。

## 2. 现状约束（源码证据）

| 现状 | 源码位置 | 影响 |
| --- | --- | --- |
| 函数容器一次性执行，`docker run` 后即销毁；默认 `--network=none`、内存/超时限制 | `server/domains/functions/runtime/container-executor.ts` | 无法常驻、无法接收入站连接 |
| 函数默认 10s、上限 60s，内存 128MB | `server/config-sections/ops.ts`（`FUNCTIONS_EXEC_TIMEOUT_MAX_MS`、`FUNCTIONS_ASYNC_MAX_INFLIGHT_PER_PROJECT`） | 无法长时间做种与等待元数据 |
| 已有 OCI 镜像构建能力（发布时为带自定义依赖的函数构建镜像） | `server/domains/functions/runtime/image-builder.ts`，`deploy/docker/adep-runtime.Dockerfile` | 可复用为 Service 镜像构建，补 Python/自定义 Dockerfile 支持 |
| 存储单文件 50MiB、项目桶配额 1GiB；公开托管非 HTML 支持单段 Range | `server/domains/storage/routes.ts`（`MAX_UPLOAD_BYTES`）、`server/domains/storage/hosting/*` | 放不下游戏与长期增长的目录源，但 Range 语义已有实现可参考 |
| HTTP 网关只做域名/路径 → 函数或静态托管路由 | `server/domains/gateway/*`（`routing.ts` / `route-table.ts` / `handle.ts`） | 需扩展 L7 流式反代 + 新 L4 转发层 |
| 容器编排与边缘已有资产：K8s/Helm、Docker Compose、Caddy/OpenResty 边缘层 | `deploy/k8s/`、`deploy/helm/`、`docker-compose.yml`、`deploy/edge/` | Service/Volume 有了天然落点，不需要从零造调度 |
| 长驻进程与当前 serverless 计费/伸缩模型存在冲突（已有评估结论） | `docs/plans/chenfei-travel-migration-assessment.md` | 需要新增「常驻服务」计费维度与生命周期模型，不混入函数模型 |
| 已有长任务编排（jobs）、实时通道、OIDC、项目数据库、导出包（appexport） | `server/domains/jobs/`、`realtime/`、`appexport/` | 可直接复用为 Service 的控制面、鉴权、进度推送与自托管导出 |

## 3. 核心原语设计

### 3.1 Service（常驻服务容器）

**定位**：项目内的一个长期运行 OCI 容器（后续可支持多副本，BT 场景固定 1 副本），与函数并列的第二种计算形态。

**声明方式**（`adep.config.ts` 增补，`adep init` 模板同步）：

```ts
export default {
  name: 'torrentseedbox',
  services: {
    box: {
      dockerfile: './service/Dockerfile', // 或 image: 'registry/xxx:tag'
      command: ['python', '-m', 'app'],
      ports: [
        { name: 'http', containerPort: 8080, protocol: 'http', public: true },
        { name: 'bt', containerPort: 6881, protocol: 'tcp+udp', public: true },
      ],
      volumes: [{ name: 'data', mountPath: '/data' }],
      resources: { cpu: 2, memoryMb: 2048 },
      healthcheck: { httpGet: '/healthz', intervalSec: 15 },
      restartPolicy: 'always',
    },
  },
}
```

**数据模型**（新域 `server/domains/services/`，表进 `server/db/schema/`）：
- `services`：项目、名称、当前版本、副本数、启用状态、创建/更新时间。
- `service_releases`：不可变版本（镜像 digest、命令、端口、卷挂载、资源、健康检查、环境变量快照），支持回滚。
- `service_instances`：实例状态（pending/starting/running/unhealthy/stopped/failed）、所在节点、容器 ID、启动时间、最近退出码。
- `service_ports`：分配的公网 TCP/UDP 端口、协议、边缘节点、状态。
- `service_events`：生命周期事件审计（发布、重启、OOM、健康检查失败等）。

**运行时**（`server/domains/services/runtime/`）：
- 抽象 `ServiceDriver`：`DockerServiceDriver`（单机，复用现有 Docker 能力）与 `K8sServiceDriver`（StatefulSet/Deployment + PVC + Service，对应 `deploy/k8s`）。
- 与函数容器执行的差别：长驻、`restart: always`、健康检查、优雅停止（SIGTERM + 超时 SIGKILL）、资源限额（cgroup v2：CPU/内存/磁盘 IO/pid 数）、日志轮转。
- 安全隔离：用户镜像为不可信代码，默认非 root、只读 rootfs（除挂载卷）、去掉特权能力、seccomp/AppArmor；生产推荐 gVisor / Kata / Firecracker 级隔离（与 `docs/adr/0020-m6-elastic-deployment-shape.md` 的隔离路线一致）。
- 镜像来源：构建（Dockerfile 构建，产物 push 到平台镜像仓库）或预构建镜像（私有 registry 凭据走 secret）。
- 部署事务：构建镜像 → 创建 release 记录 → 拉取启动 → 健康检查通过 → 切流；失败保留旧版本并回滚。

**管理 API / CLI**：`POST/GET/PATCH/DELETE /api/v1/projects/:id/services`，`POST .../services/:name/deploy|start|stop|restart|rollback`，`GET .../logs?tail=`；CLI `adep services deploy|list|logs|stop|restart|scale`。

### 3.2 Volume（持久卷）

**定位**：服务可挂载的持久块存储，独立于容器生命周期，支持大容量与配额管理。

- **驱动**：`local`（宿主机目录 / 本地 SSD，单机）、`block`（云盘，如阿里云 ESSD / 腾讯云 CBS，按需挂载）、后续 `csi`（K8s PVC）。
- **数据模型**：`volumes`（项目、名称、容量上限、已用、状态、挂载节点）、`volume_mounts`（service ↔ volume ↔ mountPath 只读/读写）、`volume_snapshots`（可选，定时/手动快照）。
- **配额与计量**：按项目/空间限制单卷大小与卷总量；用量按 GB·月计量接入 `billing` 域；支持扩容（在线扩容）与阈值告警（80%/90%/已满）。
- **生命周期**：创建 → 挂载到服务 → 重发布时保留 → 卸载/删除（二次确认，带回收站保护期可选）→ 快照恢复。
- **性能**：BT 需要随机读写与 fsync，不能放在对象存储；Volume 必须落在本地盘/云盘上。

### 3.3 L4 Port（TCP/UDP 公网接入）

BT 做种需要入站 **TCP + UDP（µTP、DHT）**，这是与云函数差别最大的能力。

- **架构**：在边缘节点（复用 `deploy/edge` / 网关机群）增加 L4 转发进程：`adep-l4`。
  - 维护「公网端口 ↔ 边缘 ↔ 服务实例内网地址:容器端口」映射表（来自平台控制面）。
  - **TCP**：监听分配端口 → 按映射转发到服务实例（长连接、半关闭透传、空闲超时）。
  - **UDP**：监听端口 → 按源地址维护会话表（例如 60s 超时）转发到实例，回包按表反向转发。
  - 端口池：平台配置可用端口区间（例如 30000–39999，或高端口/专用端口段，避开 80/443/3080 等），按项目分配、释放回收、冲突检测。
  - 实例重启/迁移时更新映射（UDP 会话自然失效重建，TCP 重连）。
- **展示**：`service_ports` 暴露 `host:port`、协议、可达性探测结果（从公网回连测试端口是否开放）。
- **安全**：服务级开关（默认关闭公网端口），允许来源端口白名单可选；防止用户扫描/滥用平台端口，可加连接数与新建速率限制；绑定 License/套餐能力。
- **替代/补充**：私网部署时可用内网端口或自托管 `adep serve` 部署包直接映射宿主机端口。

### 3.4 Streaming HTTP Gateway（大文件流式反代）

服务容器的 HTTP 端口（8080）通过平台域名暴露，例如 `https://{slug}.{platform-domain}/api/...` 走函数、`https://{slug}.{platform-domain}/s/...` 与 `/catalog/...` 走服务（按路径前缀路由）。

对现有 `gateway` 的扩展：
- 路由表新增「service HTTP 上游」目标类型（实例内网地址 + 端口）。
- **流式透传**：`requestBody`/`responseBody` 不落盘不缓冲（流式管道），透传 `Range` / `If-Range` / `Content-Range` / `Content-Length` / `Content-Disposition` / `ETag` / `If-None-Match` / `304`。
- 放宽超时与响应大小限制（普通函数网关的 10s/响应体限制不适用于服务路由）；支持 WebSocket 升级（实时日志/进度可选）。
- 可配置路径前缀剥离、上游健康检查、失败返回 502/503 页面。
- 保留现有静态托管与函数路由优先级；避免与 `/api/{fn}` 冲突（服务路由使用显式前缀或独立子域，例如 `box.{slug}.{domain}` / `/{service}/...`）。

### 3.5 Service Bridge（服务 ↔ 平台能力互通）

服务容器不是函数沙箱，需要访问项目数据库、实时通道、日志、平台鉴权，同时不能让任意容器拿到平台主密钥。

- 注入到服务容器的环境变量：`ADEP_SERVICE_ID`、`ADEP_SERVICE_TOKEN`（短期/可轮换，绑定项目与服务名）、`ADEP_INTERNAL_URL`（平台内网 API）。
- 内网 API 能力：`project db` 代理（受限 SQL / 链式，或直接给项目独立 DB 连接串，推荐后者，项目 DB 本就按项目隔离）、`realtime.publish`、`logs.write`、`secrets.get`（仅绑定给该服务的环境变量）、`storage.*`（如可读项目桶）。
- 反向通道：云函数可通过 `ctx.cloud.service.invoke(serviceName, { method, path, body, headers })` 调用服务内网端口（走内网，不绕公网），用于管理面快速操作（可选，TorrentSeedBox 若全部逻辑在服务内则不需要）。
- 统一身份：浏览器携带平台 OIDC access token 调服务路由时，网关可透传 `X-Adep-User`（签名）或服务自行调平台 userinfo 验证；分享页 `/s/*` 与 `/catalog/*` 设为公开路由，无需登录。

### 3.6 Lifecycle、可观测、数据安全与计费

- **状态机**：`draft → deploying → running → (unhealthy|stopped|failed) → running`，支持启停、重启、版本回滚、删除（软删+定时清理卷/镜像）。
- **健康检查与自愈**：HTTP/TCP 探针、失败阈值、自动重启（退避）、连续失败告警；BT 服务还需暴露「已连接 peer 数 / 做种数」业务指标。
- **日志与指标**：容器 stdout/stderr 采集（复用函数日志链路或独立服务日志存储 + 轮转）；CPU/内存/磁盘/网络流量/连接数指标；`/healthz` 面板。
- **备份**：Volume 快照（按项目策略定时 + 手动），导出包可带数据；恢复时新建卷并挂载。
- **配额与计费**：Service 运行时长（CPU/内存规格）、Volume 容量与快照、L4 流量与端口数、服务 HTTP 出站流量，接入 `billing` / `wallet` / 配额闸（超限暂停服务并提示，保留数据）。
- **导出与自托管**（扩展 `server/domains/appexport`）：`adep export` 包新增 `services/`（Dockerfile、compose 片段含 ports/volumes/healthcheck）、`volumes/` 数据导出选项；`adep serve`（本地/导出包运行时）也支持启动服务容器与映射本地端口，使线上/本地语义一致。
- **K8s / Helm**：`deploy/k8s` 与 `deploy/helm` 增加 `Service`/`StatefulSet`/`PVC`/`Service(LoadBalancer 或 hostPort)` 资源模板与 L4 边缘 DaemonSet。

## 4. TorrentSeedBox 功能与生命周期映射

| TorrentSeedBox 能力 | adep 承载方式 |
| --- | --- |
| Web UI（Vue 3 SPA） | 平台静态托管，或由服务容器的 HTTP 端口提供；推荐 SPA 走平台托管/网关，API 走服务 |
| 管理 API、登录 | 平台 OIDC（管理员白名单）+ 服务内 API；或全部在服务的 `/api` 内，网关透传 OIDC 身份 |
| 多上游目录同步、聚合 | 服务内定时任务（或平台 cron 触发器调用服务 HTTP 接口触发） |
| 选游戏下载、暂停/恢复/删除 | 服务内 libtorrent 引擎，控制面经服务 HTTP API |
| 自动做种、fastresume | 服务常驻进程 + Volume（`/config/state`、`/data/<btih>`） |
| BT 入站连通性 | L4 Port：6881 TCP + UDP 公网映射到服务 |
| 数据管理（磁盘占用、清理） | 服务 API 读 Volume 用量/目录；删除走服务与卷内文件 |
| HTTP 分享 `/s/{token}`（Range 大文件） | Streaming HTTP Gateway → 服务 8080 端口，流式透传 |
| 目录源发布 `/catalog/{lang}/...`（含 diff、ETag/304） | 同上，由服务生成并直接提供；无需依赖 50MB 对象存储 |
| 重启/升级 | adep Service 发布/回滚 + Volume 保留 + 健康检查；重启后 libtorrent fastresume 恢复做种 |
| 7×24 在线 | 平台服务常驻 + restartPolicy + 健康自愈 |
| 备份/迁移 | Volume 快照 + `adep export --with-data` 导出包迁移到其他 adep 实例/本机 |
| 配额与费用 | 服务规格 + 卷容量 + 端口/流量计费；磁盘阈值低于阈值由服务自身暂停新任务，超配额平台侧暂停 |

**部署后用户流程**：`adep publish`（或控制台发布 Service）→ 分配公网 `https` 域名 + `host:6881` TCP/UDP 端口 → 创建并挂载 Volume `/data` → 服务启动后打开 Web 界面 → 配置上游 → 下载做种 → 分享链接/目录源地址直接可用。全程无需用户本机常驻任何进程。

## 5. 代码落点（adep 仓库）

| 变更 | 位置 | 说明 |
| --- | --- | --- |
| 新域 `services` | `server/domains/services/{index,routes,service,runtime,releases,logs,events}.ts`，`server/db/schema/service*.ts` | 插件按 AGENTS.md 四导出、zod 校验、契约同步；不 import 其他域内部文件 |
| 新域 `volumes` | `server/domains/volumes/*` + schema | 卷 CRUD、挂载、快照、用量、配额 |
| L4 转发 | `server/domains/gateway/l4/*` + 边缘组件（`deploy/edge` 或新进程） | 端口池、TCP/UDP 映射、健康探测、控制面下发 |
| HTTP 流式反代 | `server/domains/gateway/handle.ts`、`routing.ts`、`route-table.ts` 扩展上游类型 | 不缓冲、Range/304 透传、长连接/WS、独立超时 |
| 服务内网桥 | `server/domains/cloud/*` 或新 `serverbridge` 路由 + 容器环境变量注入 | 项目 DB、realtime、日志、secrets、service.invoke |
| 运行时驱动 | `server/domains/services/runtime/docker.ts`、`k8s.ts` | 复用 `image-builder.ts` 思路，支持 Dockerfile/预构建镜像 |
| 配置 | `server/config-sections/services.ts`（端口池、卷根目录、默认规格、配额开关、边缘地址） | 新增 Config 段须 fail loud + 同步 `.env.example` |
| CLI / 配置模型 | `packages/cli`（`adep services ...`）、`adep.config.ts` 类型（`packages/types`） | `adep dev/serve` 本地也要能起服务容器（语义对齐） |
| 导出/自托管 | `server/domains/appexport/*`、`packages/cli` | 导出包包含服务 compose、卷数据；`adep serve` 支持 services |
| 部署制品 | `deploy/k8s`、`deploy/helm`、`docker-compose.yml` | StatefulSet/PVC/Service/L4 DaemonSet |
| 计费配额 | `server/domains/billing/*`、`server/domains/license/*` | 服务规格、卷 GB·月、流量计量 |
| 控制台 UI | `app/` 项目工作台新增「服务」「存储卷」「端口」面板 | 复用 `docs/design-spec.md` token |

## 6. 分期落地

### Phase 1：最小闭环（能取代本机 Seeder）

1. Service 单机 Docker 驱动：Dockerfile/镜像构建、长驻运行、健康检查、重启、启停、日志尾部。
2. Volume 本地/云盘驱动：创建、挂载、扩容、删除、用量统计、配额。
3. L4 TCP/UDP 端口：端口池分配、边缘转发（单边缘节点即可）、端口连通性探测。
4. HTTP 流式反代：服务端口按路径/子域暴露，Range/304/长连接正常。
5. CLI/配置：`adep services deploy|logs|restart`，`adep.config.ts` services 段。
6. 验收：用一个打包了 Python 3.11 + libtorrent 的 TorrentSeedBox 镜像部署；外网用 `curl` 验证 `/s/` 的 206 Range；`nc -vz` / BT 客户端验证 6881 TCP/UDP 入站；重启服务后做种恢复；删除服务后卷保留/删除可控。

### Phase 2：生产化与全生命周期

1. 服务与平台能力互通（项目 DB 代理/直连、realtime、日志、secrets、service.invoke）。
2. Volume 快照/恢复、告警、容量阈值；服务指标与监控面板。
3. 计费/配额接入：运行时长、卷、流量、端口；超限暂停策略。
4. 导出包与 `adep serve` 支持 services + volumes；K8s/Helm 驱动与多节点调度。
5. 安全加固：gVisor/Kata 隔离、镜像扫描、端口防滥用限流、审计。
6. 验收：版本升级与回滚不丢卷；快照恢复后可继续做种；导出包在本机 `docker compose up` 一键起；多节点迁移后服务恢复。

### Phase 3：体验与生态

1. 服务模板市场（含 TorrentSeedBox 模板：一键部署、自动建卷、分配端口、生成访问地址）。
2. 边缘节点扩展（用户自有服务器/NAS 注册为 adep edge worker，跑 L4 与 Volume，适合大磁盘与家宽上行）——可作为给不想用平台云盘的用户的高阶选项。
3. 大文件对象存储增强（分片上传、>50MB、预签名直传、Range 优化）用于封面/日志归档等非做种数据。

## 7. 风险与取舍

| 风险 | 说明 | 应对 |
| --- | --- | --- |
| 平台定位与成本 | 常驻容器 + 大容量卷与 serverless 计费模型不同，已有评估指出「长驻进程与服务端伸缩冲突」 | 独立「服务」计费维度与配额；固定 1 副本、按规格（CPU/内存/磁盘）套餐售卖；不混用函数免费额度 |
| 资源滥用与安全 | 用户容器可执行任意代码、长期占用 CPU 与带宽 | 强隔离运行时（gVisor/microVM）、cgroup 限额、出/入流量限速、端口默认关闭、审计与滥用封禁 |
| 公网端口被扫描/攻击 | 用户服务暴露任意 TCP/UDP 端口 | 端口池白名单、服务声明式申请、异常流量告警、可封禁端口；不做任意端口透传 |
| 大文件分享带宽 | 游戏分享消耗平台上行 | 按量计费/限速、分享令牌、可配置并发上限；目录源缓存与 ETag 复用 |
| 卷数据可靠性 | 单机本地盘故障丢数据 | 生产用云盘驱动 + 快照；重要项目启用定时快照；导出包备份 |
| 迁移学习成本 | 现有函数项目模型与新增服务模型并存 | `adep.config.ts` 统一声明，CLI/导出包把 services 当作项目一等成员 |

## 8. 备选方案（不改造平台时）

- 保留上一版评估的混合架构：adep 控制面 + 用户侧 Seeder；或在 adep 所在的同一台宿主机上以 systemd/Docker 侧车运行 Seeder。两者都无法做到「用户零本机依赖」，只作为 Platform Extension 落地前的过渡。