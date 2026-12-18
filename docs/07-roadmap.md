# 07 里程碑与验收（v2）

> 旧版 M0–M4（Mac mini 单机 Python/FastAPI 路线）已被下方 Phase 0–3 取代；TorrentSeedBox Service 的业务功能仍沿用原 M1–M4 的功能拆解，但纳入 Phase 1 的 Service 里程碑中实现。当前阶段仍只做文档与 Phase 0 验证，不落业务代码。

## Phase 0：实测验证门（先做，1–2 天）

- 内容见 [11-phase0-validation.md](11-phase0-validation.md)：实测阿里云带宽/规格、家宽上行、IPv6 入站可达性与稳定性、NAS Docker/buildx/磁盘、Hub 轻量基线、临时反向隧道路径。
- 产出：回填测试结果表与结论，确定 BT TCP 中转限速/月流量、是否启用 IPv6 直连、是否需要升级阿里云带宽或独立 relay、是否存在阻塞项。
- 验收：所有关键项有实测数据；给出明确的 go / 调整后 go / no-go 结论。
- **Phase 0 未完成前不开始平台编码**，避免按假设设计返工。

## Phase 1：Hub + 单 Agent 最小闭环（自用私有化）

目标：在阿里云 Hub + 家里 NAS Agent 上，通过平台完成 TorrentSeedBox 的构建、部署、访问、做种与分享的最小闭环；砍掉多节点调度、UDP 中转、通用 L4 端口池、计费、Service Bridge、K8s/Helm。

### 1a. adep 平台最小闭环

1. `packages/agent`（Docker 容器）：
   - 一次性令牌加入/节点注册、出站 WSS 隧道、心跳、资源与 IPv6 上报、断线退避重连。
   - Docker 适配（经 socket-proxy）：仅操作带 `adep.*` 标签的容器/卷/网络；创建/启动/停止/重启/删除 Service 容器；创建并使用 `adep-net`。
   - 本地目录 Volume（`--data-dir/volumes/<name>`）、用量统计、删除进回收目录。
   - 日志环形缓冲与按需拉取；desired/current 状态持久化与对账。
2. Hub 新域最小版：
   - `nodes`：加入令牌、节点列表/心跳/标签/在线状态。
   - `services` + `builds`：Service/Release/Instance/Ports 表、单节点部署与 reconcile、`build_jobs` 状态机。
   - `volumes`：创建/绑定/查询/删除。
3. Agent 端镜像构建：
   - 镜像内置 docker CLI + buildx；`build` 流接收源码 tar；`docker buildx build --load`；日志流式回传；超时/取消；构建缓存。
4. 隧道与入口：
   - 隧道汇聚 + `http` 流式网关：`https://box.<域名>` 路由到 Service 8080；支持 Range/HEAD/304/WebSocket；不落 Hub 磁盘。
   - 统一 Hub 登录与网关注入签名头；Service 端校验（与 1b 联调）。
   - BT TCP 固定端口中转（默认 `16881/tcp`）→ 隧道 `tcp` 流 → Service 6881；限速与月流量预算、开关、流量统计。
   - IPv6 直连：Agent 上报地址；Phase 0 通过时允许 Service 端口发布到 `[::]`（6881 TCP/UDP、可选 8080），控制台展示直连地址。
5. CLI/配置：Agent 加入/诊断命令，`adep services deploy/logs` 最小命令；配置段（nodes/services/tunnel/relay）与 `.env.example`。

### 1b. TorrentSeedBox Service MVP

- 骨架：FastAPI、配置加载、SQLite 初始化与迁移、网关签名校验（无独立登录）。
- 多上游目录：上游源 CRUD（URL/本地文件/镜像列表/语言/优先级/启停）、单源测试与同步、去重合并聚合 → 入库 → 搜索/筛选/分页接口。
- 目录发布：按语言导出 `ZH_Hans_catalog.json` 与 `catalog_diff.json`，ETag/304/HEAD，管理端可复制客户端配置地址。
- 引擎：libtorrent session 封装，添加 magnet、状态轮询、暂停/恢复/删除、下载完成自动做种、全局限速与端口/DHT 设置、fastresume 持久化与重启恢复。
- 数据管理与分享：存储统计、删除（保留/删除数据）、分享链接创建/撤销/过期/限次、文件列表、Range 断点续传、限速与流量统计（对应旧 M3；导入已有数据放 1b 后段/Phase 2）。
- 前端：Vue 3 SPA——目录浏览 `/games`、上游源、目录发布、任务、分享、设置；WebSocket 实时刷新；经 Hub 登录访问。
- 测试：目录解析/聚合、状态机、分享路径校验单测；小种子互传集成测试；镜像构建冒烟。

### 1c. 端到端验收（全部通过才算 Phase 1 完成）

1. 阿里云 Hub 启动、域名 HTTPS 可用；NAS 上 Agent 使用一次性令牌加入并显示 online；`docker-socket-proxy` 生效。
2. 从 Hub 控制台触发 TorrentSeedBox 构建：Agent 本地 buildx 构建成功，镜像/日志/digest 在 Hub 可见。
3. 部署 Service：Volume 创建在 NAS `/volume1/adep/volumes/...`，容器启动健康；阿里云磁盘无明显增长（游戏数据只在 NAS）。
4. 浏览器经 `https://box.<域名>` 登录 Hub 后可使用 TorrentSeedBox；未登录访问 `/api/*` 返回 401/redirect；伪造 `X-Adep-*` 头无效。
5. 添加两个以上上游（其中一个故意错误地址）互不影响完成聚合；中文目录同步成功；搜索并开始下载小体量种子；重启 Agent/Service 后任务与做种自动恢复。
6. 用 `curl -r` 经 `https://box.<域名>/s/...` 验证 206；带 `If-None-Match` 验证目录整包与 diff 304/200；撤销/过期分享返回 404/410；路径穿越请求被拒绝。
7. 经 TorrentShopNX 客户端填 `https://box.<域名>/catalog/zh_hans/ZH_Hans_catalog.json` 能拉取目录并触发增量更新。
8. BT 连通：从外部经 `<阿里云IP>:16881` 能连接 Service 的 6881（做种入站）；若 Phase 0 IPv6 通过，经 `[NAS IPv6]:6881` 直连可用；中转限速与流量统计生效，超月预算自动拒绝新连接。
9. 断开 Hub（或停 Hub 容器）时 NAS 做种继续；恢复 Hub 后节点重连并对账；停掉 Agent 容器再启动，托管容器与做种恢复。
10. 安全抽查：Service 容器非 privileged、无 host network；Agent 容器未挂宿主机业务目录；secret/令牌未出现在日志与仓库。

## Phase 2：分布式与生产化增强

1. 多节点调度（标签、资源、亲和、cordon/drain）、多 Agent 扩容、离线对账增强。
2. 通用 L4 端口池与 UDP 中转（WSS 数据报封装，后续评估 QUIC）；IPv6 地址自动 DDNS/变化上报；端口可达性探测与告警。
3. Volume driver 增强（project quota、ZFS/btrfs 快照、扩容、回收站策略）、用量与快照恢复。
4. Service Bridge（项目 DB、realtime、secrets、日志、`service.invoke`）；指标面板与告警。
5. 计费/配额（节点资源、卷、Hub 中转流量限速与预算）、独立 `adep-hub-relay` 部署包。
6. 镜像分发增强：跨节点 `docker save/load` 或外部/自建 registry、rootless BuildKit/独立 buildkitd、构建出网白名单。
7. 导入已有数据做种完整实现；分享限速/密码/并发控制增强。
8. 安全加固：容器隔离选项（gVisor/Kata）、节点密钥自动轮换、审计、socket-proxy/权限进一步收敛。

验收：两个 NAS Agent 分别跑不同 Volume 的 Service 并正常调度；拔掉一个节点网络时其容器继续做种、恢复后对账；Volume 快照恢复；中转流量限额生效；UDP 中转在测试网络可用。

## Phase 3：平台化与体验

1. 多租户计费/配额与权限、管理员/普通用户角色。
2. Service 模板市场（TorrentSeedBox 一键模板：建卷、端口、HTTP 路由、节点选择）。
3. 独立大带宽 relay 安装包与文档；边缘节点 NAS 套件/安装脚本。
4. `adep export`/`adep serve` 支持 services/volumes 导出与本地运行。
5. 导出包与自托管形态完善；License/商业化能力（如需要）。
6. 多语言目录发布、RSS 自动订阅、上传量排行、移动端优化。

## 文档与决策跟踪

- 本轮评审与决策见 [10-review-and-decisions.md](10-review-and-decisions.md)。
- Phase 0 测试方法见 [11-phase0-validation.md](11-phase0-validation.md)；测试完成后将结果回填并更新本文的 Phase 1 参数（中转限速/预算、IPv6 开关）。
- 当前状态：**文档已统一，下一步执行 Phase 0 实测；仍不落地代码。**