# 08 adep 后端 + Vue 3 前端可行性评估

结论先行：**Vue 3 前端完全可行；adep 承担控制面（API、数据库、登录、实时推送、前端托管）可行；但 adep 云函数不能承担 BT 下载做种与大文件 HTTP 分享的数据面**，这部分必须保留本机常驻的 Seeder 服务。整体采用「adep 控制面 + 本机 Seeder 数据面」的混合架构即可落地。

## 1. adep 平台硬约束（依据官方文档）

| 能力 | 平台事实 | 对本项目的影响 |
| --- | --- | --- |
| 云函数运行时 | TypeScript/JavaScript，沙箱仅注入 Web 标准 API + 定时器；`process`、`Buffer`、`fs`、`os`、`http` 等 Node 内置模块不可用 | 无法加载 libtorrent 原生库、无法启动子进程、无法读写本地磁盘 |
| 执行预算 | 缺省 10s，`timeoutMs` 声明后受 `FUNCTIONS_EXEC_TIMEOUT_MAX_MS`（缺省 60s）钳制；内存 128MB | 无法常驻运行 BT session，无法等待 magnet 元数据、长时间做种 |
| 网络 | 沙箱默认无网络，出网只能用 `cloud.fetch` 访问 HTTPS 域名白名单；无法监听入站端口 | 无法监听 TCP/UDP 6881 接收入站 peer、无法对外提供大文件下载 |
| 文件存储 | 单文件 ≤50MB，云函数通道项目桶配额 1GB；静态托管非 HTML 支持单段 Range | 放不下单个游戏（数 GB~十几 GB）；目录 JSON（约 20+ MB）可放但接近上限、随条目增长会超限，且 ETag 行为不可控 |
| 云数据库 | 项目 SQLite/PG 型数据库，支持链式查询、事务、裸 SQL | 适合目录元数据、任务快照、分享记录、设置等控制面数据 |
| 实时通道 | WebSocket 订阅 + 广播；函数侧为订阅/轮询语义，不持有长连接 | 适合把 Seeder 上报的进度推给浏览器 |
| 状态对象 | 单写者、落库、Alarm（服务端 30s tick）、广播 | 可选用，不适合承载秒级 BT 事件 |
| 定时触发器 | cron 触发器可用 | 可触发上游目录同步、对账任务 |
| 自托管 / 导出包 | 单实例 Bun 进程 + SQLite，`adep export` 得到 Docker 单体包（`adep serve`）；导出包**无鉴权/限流/配额**，需自行反代；函数沙箱语义不变 | 可作为本机/内网部署形态，但仍不能让云函数做 BT 引擎 |
| 前端 | `adep init` 默认 fullstack 模板即 Vue 3 + Vite（`web/src/`），`adep publish --only frontend` 构建并托管 | Vue 3 前端与 adep 原生契合，无需额外适配 |

参考文档：<https://doc.adep.top/features/functions>、<https://doc.adep.top/sdk/cloud>、<https://doc.adep.top/features/storage>、<https://doc.adep.top/features/realtime>、<https://doc.adep.top/deploy/self-host>。

## 2. 为什么纯 adep 不可行

本项目的核心数据面需要同时满足：监听 TCP/UDP 6881、持续数小时到数周的做种、随机读写十几 GB 文件、对外流式提供大文件 Range 下载、读写大容量本地磁盘。adep 云函数是请求级沙箱（10–60s、128MB、无入站网络、无文件系统），对象存储单文件 50MB，均与之冲突。强行用云函数只能做出「目录展示 + 管理面板」，无法真正下载、做种和分享游戏文件。

## 3. 推荐架构：adep 控制面 + 本机 Seeder 数据面

```text
            浏览器（Vue 3 SPA，adep 托管）
                         │ HTTPS / WebSocket
┌────────────────────────▼───────────────────────────┐
│  adep 控制面（云函数 + 云数据库 + 实时通道 + OIDC） │
│  - 管理员登录（OIDC + 管理员白名单）                 │
│  - 目录聚合结果 / 搜索 / 任务命令 / 分享记录 / 设置  │
│  - 控制命令队列：tasks 变更、目录源同步、发布指令    │
│  - 实时通道：把 Seeder 上报的快照推给浏览器          │
└────────────────────────▲───────────────────────────┘
                         │ Seeder 主动出站 HTTPS（轮询命令 + 批量上报快照）
┌────────────────────────┴───────────────────────────┐
│  本机 Seeder（Mac mini，Docker 常驻）               │
│  Python 3.11 + libtorrent 2.1（唯一能做 BT 的部分）  │
│  - BT session：监听 6881、下载、自动做种、fastresume │
│  - 本地 SQLite：任务/分享/目录快照/状态，本地权威    │
│  - 本地 HTTP 服务：/s/{token} 大文件 Range 下载、    │
│    /catalog/{lang}/... 目录源（含 catalog_diff.json）│
│  - 数据盘 /Volumes/data/TorrentSeedBox/data          │
└─────────────────────────────────────────────────────┘
```

### 3.1 职责划分

| 能力 | 归属 | 说明 |
| --- | --- | --- |
| 页面（目录、任务、上游源、发布、分享、设置） | adep 托管的 Vue 3 SPA | `adep init` fullstack 模板默认即 Vue 3 + Vite |
| 管理端 API、登录、权限 | adep 云函数 | 建议用平台 OIDC + 管理员 `ctx.user.id` 白名单；自托管导出包无鉴权时需自建登录或反代鉴权 |
| 目录元数据、任务快照、分享记录、设置 | adep 云数据库 | 控制面副本，供列表/搜索/展示 |
| 任务命令下发、状态上报 | 云数据库命令队列 + Seeder 出站轮询（约 2s） | 家里 Mac mini 无公网入口，必须由 Seeder 主动出站；命令带幂等 `command_id`，至少一次执行 |
| 进度实时刷新 | adep 实时通道（WS） | 云函数把 Seeder 上报的快照 `publish` 给浏览器；本地 `adep dev` 仅内存广播，联调用轮询接口 |
| 上游目录抓取与聚合 | Seeder 本地执行（Node/Python 均可，建议与 Seeder 同进程） | 目录 JSON 约 20+ MB 且需稳定落盘，避免受云函数 10s / 响应体限制；adep 定时触发器可调用 `sync` 命令触发 |
| 目录源发布文件（整包 + diff + ETag/304） | Seeder 本地 HTTP | 保证与 TorrentShopNX 客户端兼容的 ETag/304、无压缩、目录穿越校验；可选把 <50MB 的快照同步一份到 adep 静态托管做外网镜像 |
| BT 引擎、做种、校验、磁盘管理 | Seeder（Python + libtorrent） | 不可由 adep 云函数替代 |
| 分享大文件下载（Range） | Seeder 本地 HTTP `/s/{token}` | 局域网直连；需要外网时用 Tunnel/frp 暴露 Seeder 的 HTTP 端口，不经过 adep 存储 |
| 公网目录源 `/catalog/*` | Seeder 本地 HTTP（或 Tunnel 后） | 同上 |

### 3.2 关键交互流程

1. **开始下载**：浏览器 → adep 函数 `POST /api/task-command`（写 `pending` 命令）→ Seeder 每 2s 轮询拉取命令 → 校验后调用 libtorrent 入队 → Seeder 回传执行结果与最新快照 → 函数写库并经实时通道推给浏览器。
2. **进度刷新**：Seeder 每 2–5s 批量上报一次任务快照（进度、速率、peers、做种状态）→ 函数写库 + `realtime.publish` → 前端 WS 更新。
3. **自动做种**：完全在 Seeder 本地完成（libtorrent 下载完成后同一句柄继续上传），不依赖 adep 在线；adep 仅展示状态。
4. **目录源发布**：Seeder 聚合多上游后生成 `/exports/{lang}/...` 并直接提供 `/catalog/{lang}/ZH_Hans_catalog.json` 与 `catalog_diff.json`；管理端展示的客户端配置地址来自 `public_base_url`（局域网 IP 或隧道域名）。
5. **分享链接**：浏览器 → adep 函数创建分享记录写库 → 随命令/同步下发到 Seeder → Seeder 本地生成/校验 `/s/{token}`，下载流量走 Seeder，不经 adep。
6. **断网容忍**：adep 不可达时 Seeder 继续做种与本地服务；恢复后按 `command_id` / 快照版本对账补齐。

### 3.3 两种部署形态

| 形态 | 组成 | 适用 | 注意 |
| --- | --- | --- | --- |
| A1. adep SaaS + 本机 Seeder | 云函数/静态站/数据库在 adep.top；Seeder 跑在 Mac mini Docker，仅出站访问 adep；文件分享与目录源走局域网 | 最省事，免维护平台 | Mac mini 需能出网访问 adep；若未来要外网分享，用 Tunnel 暴露 Seeder 的 HTTP 端口 |
| A2. adep 自托管 + Seeder 侧车 | Mac mini 用 Docker Compose 同时起 `adep serve`（前端 + 函数 + SQLite）与 Seeder 容器 | 全部数据本地、不依赖公网、隐私最好 | 自托管/企业版需 License（见官方 License 页）；导出包无鉴权/限流，管理端需自建登录或反代；成本与运维更重 |

若只是想先在局域网跑通，A2 的「`adep serve`（无云函数或仅本地函数）+ Seeder」也能工作；若想最快上线并保留现有 adep 使用习惯，选 A1。

## 4. 对现有规划文档的影响（采用本方案时需改写）

| 文档 | 调整 |
| --- | --- |
| 02-tech-stack.md | 前端确定为 Vue 3（不变）；后端改为「adep 云函数（TypeScript）+ 云数据库 + 实时通道」；明确 Seeder 仍为 Python 3.11 + libtorrent，二者通过命令队列 + HTTPS 同步；部署改为 adep 发布 + Seeder Docker 侧车 |
| 03-architecture.md | 增加控制面/数据面分层图；API 路径改为 adep 函数路由 `/api/{fn}`；Seagate 的引擎/持久化/HTTP 分享/目录发布保留在 Seeder 进程；增加命令队列、快照上报、断网对账 |
| 04-data-model.md | 拆分：adep 云数据库（users/admins、games 聚合、tasks 视图、share_links、settings、commands、snapshots）；Seeder 本地 SQLite（libtorrent fastresume、任务真源、本地分享/目录快照、上报游标） |
| 05-api-design.md | 管理 API 改为 adep 云函数（含登录用 OIDC）；新增 Seeder 内部接口 `/api/seeder/poll-commands`、`/api/seeder/report`（共享密钥鉴权）；`/s/*` 与 `/catalog/*` 仍由 Seeder 本地 HTTP 提供，协议不变 |
| 06-deployment.md | 改为两种形态 A1/A2 的部署步骤；Compose 从「单服务」变为「adep serve + seeder」或「仅 seeder + adep 云」；补充 OIDC 回调白名单、命令队列密钥管理（环境变量） |
| 07-roadmap.md | M1 改为 adep 项目初始化 + Seeder 骨架 + 命令通道；M2 起 Seeder 本地做种与持久化；M4 前端改为 adep 托管发布 |

## 5. 风险与待确认

| 风险 / 问题 | 说明 | 建议 |
| --- | --- | --- |
| Seeder 轮询延迟 | 控制操作约 2s 生效，进度 2–5s 刷新 | 可接受；秒级操作可用本地直连作为可选增强 |
| 双库一致性 | 云库为控制面副本，Seeder 本地为真源 | 命令带幂等 ID、快照带单调 revision、启动/恢复时全量对账 |
| 目录 JSON 与发布文件 | 云存储单文件 50MB、项目桶 1GB，无法稳定承载持续增长的目录与多语言 diff | 默认由 Seeder 本地 HTTP 提供；云存储仅作可选镜像 |
| 自托管导出包无鉴权 | 官方明确 `adep serve` 导出包无鉴权/限流/配额 | 自托管时必须自建登录或反代鉴权；A1 用平台 OIDC |
| 命令行/凭据纪律 | adep CLI 凭据在 `~/.adep/credentials`，平台 Key 只在签发时返回一次 | 按既有约定只走环境变量/配置文件引用，不入仓库与文档 |
| `adep serve` 本地与线上差异 | 本地实时通道为内存广播、`cloud.fetch` 白名单语义不同 | 前端进度接口保留轮询兜底；本地联调按官方边界设计 |

待确认：

1. 选择 **A1（adep SaaS + 本机 Seeder）** 还是 **A2（adep 自托管 + Seeder 同机）**？
2. 管理端登录用 **平台 OIDC（管理员账号白名单）** 还是保留独立的简单管理员密码（函数内自建会话）？
3. 若选 A2，是否已有 adep 自托管/企业版 License 与部署环境？