# TorrentSeedBox

面向 TorrentShopNX 游戏数据库的独立下载加速 / 做种盒子。

加载 TorrentShopNX 的游戏目录（magnet 链接），在 Web 界面选择游戏下载；下载中与下载完成后自动做种，为其他磁力 / 种子下载加速；管理已下载数据，并为完成的游戏生成可分享的 HTTP 下载链接。

- 支持**配置多个上游目录源**聚合成一份本地目录，并可**对外发布与 TorrentShopNX 客户端兼容的目录源地址**（含 `catalog_diff.json`）。
- 采用 **阿里云 Hub（adep 控制面扩展）+ 家里 NAS 上的 adep-agent 工作节点 + TorrentSeedBox Service** 架构：游戏数据只落在 NAS 大磁盘，阿里云只做轻量控制面、网关与可选实验性 BT TCP 中转；不再需要用户手工维护本机 Seeder。
- 管理统一走 Hub 登录；默认 IPv6 直连为主数据路径（Phase 0 已通过，需路由器动态 IPv6 放行 + Agent 上报地址）；Hub 不代理大文件（阿里云出方向实测 ~3.6 Mbps）；BT TCP 中转（16881）**降级为实验项，默认关闭**（见下）；上游目录使用已就绪的 Gitea `zh_hans` 镜像（仍支持多上游/本地文件）。

> 当前状态（2026-12-19 审查 v3）：**Phase 0 已完成（2026-12-18，结论：调整后 Go）；Phase 1 已完成（2026-12-19，1c 十条验收全部通过，tag `phase1-complete`）**。
> - **平台线 1a**：单元 A–R 已实现（Hub `nodes`/`services`/`builds`/`volumes`/HTTP 网关、`@adep/agent` 隧道/Docker 适配/对账/构建/日志/卷等），详细证据见 [docs/12-implementation-progress.md](docs/12-implementation-progress.md)；P0 验证债（D1/D1b/D2/D3/D9）已清，P1 D11 最小 CLI `adep services list/status/deploy/logs` 已交付（控制台面板后置 Phase 2），**D4（构建与全量门禁）、D6（多路复用流控/背压已知限制与验证）、D10（IPv6 长期/变化验证）均已清零（2026-12-19，见 12/13）**，见 [docs/13-verification-debt.md](docs/13-verification-debt.md)。单元 S（BT TCP 16881 中转）降级为实验项，移出 Phase 1 验收。
> - **业务线 1b**：**S1 真机联调、M1 真实小种子下载→做种与重启恢复、M2（S2 目录聚合 + S3 目录发布 + D13 定时调度自动同步）、S6 完整 Vue 3 SPA（目录/任务/分享/上游源/目录发布/设置 + WebSocket 1s 实时 + 设置热应用）、S5 增强（访问密码 + 单分享限速 + `/assets/*` HEAD）、S4 做种并发上限（`bt.max_active_seeds` 强制/`auto_paused` 排队）、S4 导入已有数据做种（`POST /api/tasks/import`：默认校验/`seed_mode`/目录名 infohash 匹配目录库）均已落地并真机验证（2026-12-19）**。生产镜像 `adep/torrentseedbox:r19`（rev48 / desiredRevision49，Hub 项目 `torrentseedbox` / Service `torrentseedbox`，Volume `/vol1/adep/volumes/torrentseedbox-data`，`https://box.adep.top` 网关 + 宿主 18080 直连）；已配置真实 `Gitea zh_hans` 上游源（7,387 条）并发布 `https://box.adep.top/catalog/zh_hans/ZH_Hans_catalog.json`（19.5 MB，公网 46.14s，ETag/304 校验一致）；SPA `/assets/*` 匿名 GET/HEAD 长缓存，`wss://box.adep.top/api/ws` 1s 快照（修复并部署 adep 网关 box WS 分流缺陷 `336916a9`）；r10–r12 修复 libtorrent 2.1 文件列表索引 API（过滤 pad）与 fastresume（告警流 + `save_info_dict` 含 info 元数据，重启无 peer 仍恢复做种）；r13 增加做种并发上限自动暂停/排队恢复与「等待做种槽位」提示；r14 增加导入已有数据做种（`/api/tasks/import`：显式磁力默认校验 / `seed_mode` 快速做种 / 目录名 infohash 匹配目录库，真机三场景 `seeding` 且分享 200/206 SHA-256 一致）；r15 修复磁力任务长时间停在「获取元数据」（引擎后台线程补发 DHT announce + 多 bootstrap 节点；部署后原 0 peer 任务 33s 内恢复 40 peers 并开始下载；单测 79 passed）；r16 增加下载排队等待机制（活跃下载达到 `bt.max_active_downloads` 时新建/恢复任务不再 409，而是 `state=queued` 入队等待并按 `queue_position` 展示，暂停/删除/下载完成/调高上限后 FIFO 自动出队；单测 82 passed）；r17 适配 libtorrent 2.1.3 status 字段（分享率缺 `ratio` 时按上传/下载计算，错误读 `error`/`errc`）；r18 上传量改用 `all_time_upload` 保留重启后累计上传/分享率（真机独立 leecher 拉取 4.21 MB 校验通过，上传速率/分享率实时更新）；r19 磁力任务追加公共 tracker（`bt.extra_trackers` 默认 8 个 / `bt.auto_public_trackers` 默认 true，运行时合并入 params 不修改库内磁力）；单测 **94 passed**，Playwright 真机页面交互/密码分享表单/移动端 390px 通过、console error 0；平台线 D4 构建与全量门禁、D6 流控/背压验证已收口（2026-12-19，见 12/13）；1c 第 10 条安全抽查已通过（r15 首查 + r19 复测：Service 非 privileged/只读根/capDrop ALL/唯一数据卷，Agent 未挂 `docker.sock`，密钥日志与仓库零泄露，路由器默认拒绝仅放行 18080/6881，见 12）；1c 第 9 条停 Agent/停 Hub 演练通过（TSB 容器未重启、任务持续推进、Agent 重连对账 revision 49 failed 0，见 12）；D11 最小 CLI `adep services list/status/deploy/logs` 已交付（adep `86ac8548`）。**2026-12-19 15:30–16:25 补齐**：外部 IPv6 客户端直连 `curl -r` 206 与旧地址失效（D12/D10）、真实 TorrentShopNX Windows PC 客户端拉取/增量/304（D13）、真实 Hub OAuth 浏览器登录回跳（D14）；**1c 十条验收全部通过，Phase 1 完成（tag `phase1-complete`）**；源码落本仓 `service/`（前端 `service/web/`），证据见 [docs/12-implementation-progress.md](docs/12-implementation-progress.md)。
> - **关键口径**：Phase 1 BT 只承诺出站做种 + IPv6 直连（6881 TCP/UDP、18080 HTTP）；**IPv4-only 用户无 HTTP 分享兜底、无 BT 入站兜底**；分享 `page_url` 稳定为 `https://box.adep.top/s/{token}`，`direct_url` 由 Hub 按节点最新 IPv6 动态生成并注入签名头（明文 HTTP 风险已接受，旧直连链接随地址变化失效）。
> - 实测与前置项记录见 [docs/11-phase0-validation.md](docs/11-phase0-validation.md)；四轮审查决策见 [docs/10-review-and-decisions.md](docs/10-review-and-decisions.md) §九。

## 文档目录

| 文档 | 内容 |
| --- | --- |
| [01-requirements.md](docs/01-requirements.md) | 目标、定位边界、场景、功能清单、非目标、约束与已确认决策基线（v3） |
| [02-tech-stack.md](docs/02-tech-stack.md) | 分层技术选型：adep Hub / Agent（Docker 容器 + buildx）/ Service（Python + libtorrent + Vue 3） |
| [03-architecture.md](docs/03-architecture.md) | Hub + Agent + Service 总体架构、核心流程、鉴权、IPv6 直连、目录发布、状态机、存储布局 |
| [04-data-model.md](docs/04-data-model.md) | Hub 数据表（按实际迁移对齐）、TorrentSeedBox SQLite 表、配置项、发布字段映射、节点本地状态 |
| [05-api-design.md](docs/05-api-design.md) | Hub 管理 API（已实现/计划分列）、Agent 隧道协议、Service API、网关签名头、目录/分享接口 |
| [06-deployment.md](docs/06-deployment.md) | 阿里云 Hub 与 NAS Agent 部署、Compose、IPv6/实验中转配置、安全设计、备份运维 |
| [07-roadmap.md](docs/07-roadmap.md) | **v3**：Phase 0 → Phase 1 双线（1a 清债 + 1b S1–S6 / M1）→ 1c 十条验收 → Phase 2/3 |
| [08-adep-feasibility.md](docs/08-adep-feasibility.md) | 历史记录：adep 平台硬约束与源码证据（混合 Seeder 结论已被 09 取代） |
| [09-adep-platform-extension-design.md](docs/09-adep-platform-extension-design.md) | adep 平台扩展设计：Agent 容器、Service/Volume、隧道、入口与鉴权、Agent 端 buildx、代码落点、分期、风险 |
| [10-review-and-decisions.md](docs/10-review-and-decisions.md) | 主动审查发现、三轮澄清问答、最终决策、文档修改清单；§九 为 2026-12-19 四轮审查决策 |
| [11-phase0-validation.md](docs/11-phase0-validation.md) | Phase 0 实测结果与判定：阿里云带宽/内存/磁盘、家宽上行、IPv6 入站与动态地址、NAS Docker/buildx、Hub 基线、上游/证书/安全组、调整后 Go 与前置动作 |
| [12-implementation-progress.md](docs/12-implementation-progress.md) | 1a 单元 A–R 与 1b S1/M1/M2/S6/S5 增强/S4 真实种子与 D13 调度详细实现与真机验证证据 |
| [13-verification-debt.md](docs/13-verification-debt.md) | 验证债与清债清单（P0 联调前 / P1 1c 前 / 豁免） |

## 当前默认基线（摘要）

| 项目 | 决策 |
| --- | --- |
| 定位 | 先自用私有化（单管理员，阿里云 + 家里 NAS），预留平台化模块边界 |
| 部署 | 阿里云复用现有 `/opt/adep`（`adep-app` + 1Panel OpenResty，80/443；不新增 Caddy）+ 家里 NAS adep-agent（Docker 容器，`/vol1/adep`，amd64） |
| 数据路径 | 游戏数据与 Service 容器只跑在 NAS；数据在 `/vol1/adep`（实测可用 ~395 GB）；阿里云不存游戏数据、不代理大文件 |
| 鉴权 | 统一走 Hub 登录；网关剥离伪造头并注入签名头；Service 校验 HMAC + 时间窗；Phase 1a 用共享密钥（Hub `BOX_GATEWAY_SECRET` = Agent `ADEP_GATEWAY_SECRET`，Agent 按 `secretRefs` 注入）；Hub 注入 `X-Adep-Direct-Base` + 短签名头（含公开 `/s/*`）；Service 不做独立管理员密码 |
| 分享 | 稳定 `page_url` = `https://box.adep.top/s/{token}`；`direct_url` 由 Hub 按节点最新 IPv6 动态生成（`http://[IPv6]:18080/s/...`），旧直连链接随地址变化失效；接受明文 HTTP；`share.hub_proxy_enabled=false` 默认关闭 |
| BT | IPv6 直连优先（`ipv6_direct=true`，有条件；路由器动态放行已安装）；**阿里云 16881 TCP 中转降级为实验项（默认关闭、移出 Phase 1 验收）**；UDP 中转 Phase 2；IPv4-only 用户无入站兜底 |
| 构建 | Agent 本地 buildx 构建 Service 镜像（NAS 实测 0.85 s，linux/amd64）；源码落本仓 `service/`，上下文由 adep CLI/脚本打包 tar 调 Hub build API；NAS 依赖源先实测（D9），失败切预构建基础镜像 |
| 目录源 | 默认仅 `zh_hans`；**Gitea 自建镜像已就绪**：`https://git.a.jajabjbj.top:6602/a/switch-game-collection/raw/branch/main/zh_hans/ZH_Hans_catalog.json`（同目录 `catalog_diff.json`；NAS 实测整包 0.23 s）；仍支持多上游与 `local_file`；发布 `/catalog/zh_hans/ZH_Hans_catalog.json` 与同目录 `catalog_diff.json` |
| 节奏 | Phase 0 已完成 → Phase 1 双线并行（1a 清 P0 债 D1/D1b/D2/D3/D9 + 1b M1 最小 Web 单游戏切片 → M2 目录/发布 → M3 SPA/1c） |

## 与 TorrentShopNX 的关系

- 独立仓库、独立进程，不修改 TorrentShopNX 源码。
- 只复用它所用的公开目录数据库（`Langegen/switch-game-collection` 下的 `*_catalog.json`）与 magnet 链接。
- 上游不限于官方地址：可配置多个上游源（不同镜像、语言、提供方或本地文件），聚合去重成一份本地目录。
- 对外发布 `/catalog/{lang}/...` 目录源地址（含 `catalog_diff.json`），格式与客户端自定义目录源完全兼容，可直接填进 TorrentShopNX 设置中。
