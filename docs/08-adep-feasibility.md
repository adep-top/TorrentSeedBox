# 08 adep 后端 + Vue 3 可行性评估（历史记录，结论已被 09 取代）

> 状态：**历史背景与平台约束证据，不再作为实施架构**。本文第 3–5 节记录的「adep 控制面 + 本机 Seeder 数据面」混合方案及 A1/A2 待确认问题，已由 [09-adep-platform-extension-design.md](09-adep-platform-extension-design.md) 的「阿里云 Hub + 家里 NAS adep-agent」分布式方案取代；最终决策见 [10-review-and-decisions.md](10-review-and-decisions.md)，需求基线见 01–07 文档 v2。保留本文用于回溯 adep 平台硬约束与「为什么必须扩展平台 / 必须有常驻数据面」的论证。

## 结论（历史）

- Vue 3 前端完全可行：adep 默认 fullstack 模板即 Vue 3 + Vite；最终方案中 TorrentSeedBox 前端仍为 Vue 3 SPA，构建进 Service 镜像由 Service 托管（经 Hub 网关访问）。
- adep 云函数**不能**承担 BT 下载做种与大文件 HTTP 分享的数据面：沙箱 10–60s、128MB、默认无网络/无法监听端口、无本地文件系统、对象存储单文件 ≤50MB。
- 因此必须在某个常驻主机上运行数据面。最初提出的「本机 Seeder（Mac mini）」已被「家里 NAS 上的 adep-agent + 常驻 Service 容器」替代；平台扩展的完整设计见 09。

## adep 平台硬约束（源码与官方文档证据，仍有效）

| 能力 | 平台事实 | 对本项目的影响 |
| --- | --- | --- |
| 云函数运行时 | TypeScript/JavaScript 沙箱仅 Web 标准 API + 定时器；`process`、`Buffer`、`fs`、`os`、`http` 不可用；`node:crypto` 不可 import | 无法加载 libtorrent 原生库、无法启动子进程、无法读写本地磁盘 |
| 执行预算 | 缺省 10s，`timeoutMs` 受 `FUNCTIONS_EXEC_TIMEOUT_MAX_MS`（缺省 60s）钳制；内存 128MB | 无法常驻运行 BT session、等待元数据、长时间做种 |
| 网络 | 沙箱默认无网络，出网只能 `cloud.fetch` 且需 HTTPS 白名单；无法监听入站端口 | 无法监听 TCP/UDP 6881 接收入站 peer，无法对外提供大文件下载 |
| 文件存储 | 单文件 ≤50MB，云函数通道项目桶配额 1GB；静态托管/桶下载非 HTML 支持单段 Range（206/416） | 放不下单个游戏（数 GB~十几 GB）；目录 JSON 20+ MB 接近限制且 ETag 不可控 |
| 云数据库 | 项目 SQLite/PG 型数据库，支持事务与裸 SQL | 适合平台/业务元数据；最终方案中 Hub 只存平台元数据，游戏业务数据放 NAS Service SQLite |
| 实时通道 | WebSocket 订阅广播；函数侧为订阅/轮询语义，不持有长连接；`issueTicket` TTL ≤300s | 可做状态推送；大流量数据面不走实时通道 |
| 状态对象 | 单写者、落库 `_adep_state_objects`、Alarm 服务端 30s tick；方法不能访问 `ctx.cloud.*`、不能主动广播 | 不适合秒级 BT 事件或大流量转发 |
| 定时触发器 | cron 触发器可用 | 可触发同步/对账等控制面任务 |
| 自托管/导出 | `adep export` 导出单体 ZIP；`adep serve` 为 Bun 单进程 + SQLite；导出包**无鉴权/限流/配额**，需反代 | 可作本地开发；生产 Hub 需补登录与反代 |
| 前端 | `adep init` 默认 Vue 3 + Vite；`adep publish --only frontend` 可托管 | Vue 3 无适配问题 |

源码证据（`~/works/adep`，只读侦察）：

- `server/domains/functions/runtime/container-executor.ts`：一次性 `docker run`，默认 `--network=none`，超时/内存限制。
- `server/domains/functions/runtime/image-builder.ts`：发布时函数依赖 `docker build` OCI 镜像（5 分钟超时）；仅用于函数，最终方案 Service 镜像改在 Agent 端构建。
- `server/domains/storage/routes.ts`：`MAX_UPLOAD_BYTES = 50 * 1024 * 1024`。
- `server/config-sections/ops.ts`：`FUNCTIONS_EXEC_TIMEOUT_MAX_MS=60000`、`FUNCTIONS_ASYNC_RESULT_MAX_BYTES=65536`、`FUNCTIONS_ASYNC_MAX_INFLIGHT_PER_PROJECT=5` 等。
- `docs/plans/chenfei-travel-migration-assessment.md`：长驻进程模型与当前 serverless 计费/伸缩模型存在冲突，需独立 Service 生命周期与计量维度。

参考文档：<https://doc.adep.top/features/functions>、<https://doc.adep.top/sdk/cloud>、<https://doc.adep.top/features/storage>、<https://doc.adep.top/features/realtime>、<https://doc.adep.top/features/state-objects>、<https://doc.adep.top/deploy/self-host>。

## 为什么纯 adep 不可行

核心数据面需要同时满足：监听 TCP/UDP 6881、持续数小时到数周做种、随机读写十几 GB 文件、对外流式提供大文件 Range 下载、读写大容量本地磁盘。adep 云函数是请求级沙箱，对象存储单文件 50MB，均与之冲突。强行用云函数只能做「目录展示 + 管理面板」，无法真正下载、做种和分享。

## 从混合架构到 Hub + Agent（演进说明）

- 旧方案：adep 云函数做控制面，Mac mini 上常驻 Python Seeder 主动轮询命令。问题：Mac mini 磁盘/内存与 7×24 常驻不理想；两套数据库同步复杂；仍需用户自己维护 Seeder；无法共享家里 NAS 大磁盘；无法提供服务部署/卷/端口等平台能力。
- 新方案（09）：扩展 adep 源码，新增节点/服务/卷/构建/隧道/网关能力；阿里云只做 Hub 控制面与轻量中转，家里 NAS 上以 Docker 容器运行 adep-agent 托管 TorrentSeedBox Service。设计细节、代码落点、分期与风险全部见 09。

## 旧待确认问题的处置

- 「A1（adep SaaS + 本机 Seeder）还是 A2（adep 自托管 + Seeder 同机）」：**均不再采用**；改为自托管改造版 Hub（阿里云）+ NAS Agent。
- 「管理端登录用平台 OIDC 还是自建简单密码」：**统一走 Hub 登录**，Service 不维护独立管理员密码，只校验 Hub 网关签名头。
- 「A2 是否有 License 与环境」：当前为自用私有化改造，不涉及企业 License 门控；平台化阶段再评估。
- 旧「Vue 3 前端由 adep 静态托管」：最终为 Vue 3 SPA 构建进 Service 镜像、由 Service 托管，经 Hub 网关访问，避免跨域与双入口鉴权问题。