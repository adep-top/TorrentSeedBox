# 01 需求与范围（v2，2026-12-18 评审定稿）

## 背景

TorrentShopNX 使用公开目录数据库分发游戏磁力链接，客户端直接从公网 swarm 下载。热门老种或冷门资源常因缺少做种者而速度缓慢。本项目做一个常驻的「做种盒子」：把目录里的游戏下载到本地并持续做种，同时把完成的文件通过 HTTP 分享出去，并可对外发布与 TorrentShopNX 客户端兼容的目录源。

部署现实：阿里云服务器内存、磁盘有限，但承担公网入口与 80/443；家里 NAS 磁盘大、内存大且可跑 Docker，但宽带无公网 IPv4、无法对外提供 80/443（Phase 0 需实测是否具备公网 IPv6 及入站放行条件）。因此本项目采用 **阿里云 Hub 控制面 + 家里 NAS 上的 adep-agent 工作节点**，并通过对 adep 平台源码的扩展，让 TorrentSeedBox 的全部功能与生命周期由平台管理，用户不再手工维护本机 Seeder。

## 目标

1. **加载游戏数据库（多上游）**：配置多个上游目录源地址（不同镜像、语言、提供方或本地文件），同步、去重合并成一份本地目录，本地检索、分页展示。
2. **对外发布目录源**：把聚合后的目录发布为一个 TorrentShopNX 客户端可直接配置的自定义目录源 URL（兼容客户端整包、`catalog_diff.json`、ETag/304 规则）。
3. **Web 选游戏下载**：在浏览器里搜索、筛选、一键开始下载。
4. **自动做种**：任务开始即参与上传；下载完成后自动保持做种，无需人工干预；重启后自动恢复。
5. **数据管理**：查看任务与磁盘占用，暂停 / 恢复 / 重新校验 / 导入已有数据 / 删除（可选是否删文件）。
6. **HTTP 分享**：为已完成的任务生成带随机令牌的下载链接，支持断点续传（Range），可撤销、可设过期时间。
7. **平台化管理（替代本机 Seeder）**：阿里云 Hub + NAS adep-agent 负责节点注册、镜像构建、服务部署、卷管理、公网路由与登录鉴权；NAS 上的 Service 容器继续运行 TorrentSeedBox，游戏数据只落在 NAS。

## 定位与边界

- **定位：先自用私有化，再平台化**。当前只服务自己的阿里云 + 家里 NAS（单管理员）；接口和模块边界按可演进设计，但 Phase 1 不做多租户计费、配额账务、模板市场、gVisor 强隔离、K8s/Helm、License 门控。
- **「去掉本机 Seeder」的准确含义**：不再需要用户在 Mac mini 或服务器上手工部署、看护一个 Seeder 进程；但**仍需在家里 NAS 上常驻 adep-agent（Docker 容器）与由它托管的 TorrentSeedBox 容器**。NAS 是数据面宿主，平台负责其生命周期。不追求「完全零本地常驻组件」（那需要云端大磁盘或大磁盘服务器，成本与架构完全不同）。
- **与 TorrentShopNX 的关系**：本仓库独立，不修改 TorrentShopNX 源码；只复用其目录数据格式与客户端兼容规则。

## 用户场景

| 场景 | 流程 |
| --- | --- |
| 加速冷门游戏 | 在目录中搜索游戏 → 点击下载 → 下载完成后持续做种 → 其他人从该节点获取数据 |
| 已有数据入库 | 指向已下载好的目录 → 匹配种子并校验 → 直接进入做种（Phase 1 后段/Phase 2，接口与模型先保留） |
| 分享给朋友 / 设备 | 对已完成任务生成 HTTP 链接 → 对方浏览器或 Switch 直接下载，支持断点续传 |
| 多上游合并 | 配置官方 GitHub 源、镜像源、自建源或本地目录文件；同步后按 infohash 去重合并，任一上游失败不影响其他源 |
| 给其他客户端提供目录源 | 在 TorrentShopNX 中把目录源 URL 改成本工具发布的地址，客户端按原有逻辑拉取整包与增量 diff，无需改客户端 |
| 通过平台部署与运维 | 在阿里云 Hub 控制台创建/发布 Service → NAS 上的 Agent 本地构建镜像并启动容器、挂载大磁盘 Volume → 浏览器经 Hub 登录访问管理页；节点离线时 NAS 继续做种，重连后对账 |
| 公网分享 / BT 连通 | 优先使用家里 IPv6 直连（Phase 0 实测通过后启用）；IPv4-only 客户端走阿里云 HTTP 网关或固定 BT TCP 中转端口（限速/月流量预算） |

## 功能清单

### P0（Phase 1 首版必备）

- **平台最小闭环（adep Hub + Agent）**
  - Agent 以 Docker 容器运行在 NAS，使用一次性令牌加入 Hub；出站 WSS 隧道，无需公网 IPv4/端口映射。
  - Agent 管理本机 Docker（只操作带 `adep.*` 标签的容器/卷/网络），挂载专属数据目录 `/volume1/adep`；建议经 docker-socket-proxy 收敛 API 范围。
  - 节点注册、心跳、资源与 IPv6 地址上报、在线状态。
  - 单节点单 Service：发布/构建/启动/停止/重启/删除、健康检查、reconcile、状态与日志尾部。
  - Agent 端镜像构建（docker CLI + buildx，经宿主机 Docker sock）：`build_jobs` 状态、日志回流、构建缓存、超时与取消。
  - Volume：节点本地目录卷，绑定节点；用量统计；删除保护。
  - Hub HTTP 流式网关：`box.<域名>` 路由到 Service 8080，透传 Range/HEAD/ETag/304/WebSocket，不落 Hub 磁盘。
  - 统一 Hub 登录：管理路由经 Hub 鉴权；网关注入签名身份头，Service 校验签名；公开路由免登录。
  - BT 兜底入口：IPv6 直连端口发布（Phase 0 通过后启用）；阿里云固定 BT TCP 中转端口（默认开启，限速 + 月度流量预算 + 可开关；非通用 L4 端口池）。
- **TorrentSeedBox Service**
  - 多上游目录源：增删改查多个上游（URL 或本地文件、语言标签、优先级、启停、主备镜像地址）；手动 / 定时同步；单源失败隔离并保留上次成功数据。
  - 聚合发布：按语言合并去重生成对外目录 JSON 与 `catalog_diff.json`，提供可复制的客户端配置 URL；支持 ETag / 304、按需更新、访问令牌开关。
  - 目录浏览：关键词搜索、按类型/语言/大小筛选、分页、封面与详情。
  - 下载任务：添加、暂停、恢复、删除；显示进度、速率、peer 数、上传量、分享率。
  - 自动做种：下载完成自动进入做种；全局上传/下载限速；BT 端口、DHT、PeX、LSD、UPnP/NAT-PMP 配置（容器内按需关闭 UPnP，端口由平台控制）。
  - 持久化与恢复：任务、fastresume 落盘；容器/Agent/NAS 重启后恢复任务。
  - 数据管理：存储占用统计、删除任务可选保留/删除数据。
  - HTTP 分享：令牌链接、文件列表、Range 断点续传、撤销、过期时间、下载次数与流量统计；支持经 Hub 域名及 IPv6 直连（若实测可用）。
  - 管理端鉴权：不做独立管理员密码，统一走 Hub 登录；Service 只信任 Hub 网关签名头。

### P1（Phase 1 后段 / Phase 2 增强）

- 导入 NAS 上已有数据（目录扫描 + infohash 匹配或手动指定任务）并快速做种。
- 分享限速、单链接最大下载次数、可选访问密码。
- 任务级限速、队列与并发上限。
- WebSocket 实时刷新；移动端适配。
- 多语言目录合并去重（同一 `topic_id` / infohash 只保留一条）。
- IPv6 地址变化自动上报 / DDNS 提示；代理/镜像源加速上游访问。
- 多节点调度、节点 cordon/drain、离线对账增强。

### P2（平台化后续）

- 多节点分布式扩容、通用 L4 端口池与 UDP 中转、Volume 快照/配额驱动。
- Service Bridge（项目 DB、realtime、secrets、日志）。
- 计费配额、告警、模板市场、独立大带宽 relay 部署包、导出/自托管增强。
- 多用户与权限、TOTP 二次验证、RSS 自动订阅、上传量排行。

## 非目标

- 不做游戏安装、解压、NSZ 转换或推送到 Switch 的功能（那是 TorrentShopNX 客户端的事）。
- 不做站点爬虫，只消费现成目录 JSON 与磁力链接。
- 不内置任何游戏内容，不修改目录数据。
- 不做 BT 协议自研，直接使用成熟引擎。
- Phase 1 不做多租户计费、强隔离（gVisor/Kata）、模板市场、K8s/Helm、独立 relay 包、UDP 中转、通用多端口 L4 端口池、Service Bridge。

## 约束与前提

- 目录数据默认来自 `https://raw.githubusercontent.com/Langegen/switch-game-collection/refs/heads/main/ZH_Hans_catalog.json`（另有 RU/EN/ES/FR/DE/IT/PT_BR 等），上游不限于此，可配任意兼容格式的地址、镜像或本地文件；国内网络访问 GitHub raw 不通时需配镜像/代理。
- 客户端自定义目录源的兼容规则（已从 TorrentShopNX 源码确认）：
  - 整包为 JSON 数组，条目字段与 `Game` 结构一致（`title`、`size`、`magnet`、`topic_id`、`url`、`year`、`genre`、`developer`、`publisher`、`image_format`、`interface_lang`、`voice_lang`、`languages`、`cover`、`screenshots`、`description`、`multiplayer`、`update_version`、`version`、`titles`、`is_romset`、`content_type`、`title_id`）。
  - 客户端自动把目录 URL 同目录下的 `catalog_diff.json` 作为增量地址；两者都支持 `If-None-Match` 返回 304。
  - 客户端通过 URL 里的文件名识别语言与缓存槽位：`ZH_Hans_catalog`、`EN_catalog`、`RU_catalog`、`ES_catalog`、`FR_catalog`、`DE_catalog`、`IT_catalog`、`PT_BR_catalog`；其他文件名走 `CUSTOM` 槽位、语言键回退为 `ru`。
  - diff 文件结构：`{"deleted_topic_ids": [...], "added_or_updated": {"<langKey>": [game...]}}`；客户端按 `topic_id` 做新增/更新/删除。
- 单游戏体积通常在数 GB 到十几 GB，存储与上传带宽是主要资源约束。
- 阿里云：中国大陆地域、已有备案域名，可用 80/443 + TLS；公网带宽规格未知，需 Phase 0 实测；服务器内存/磁盘有限，只跑控制面与轻量转发，不存游戏数据。
- 家里宽带：无公网 IPv4；是否有可用的公网 IPv6 及路由器防火墙放行能力未知，需 Phase 0 实测；NAS 可跑 Docker，磁盘大、内存大。
- Agent 容器需要访问宿主机 Docker，挂载 `docker.sock` 具备接近宿主 root 的权限——已接受该风险（自用场景），但必须按文档收敛（socket proxy、标签限制、专属目录、非特权选项）。
- 合规提示：BT 数据面若经阿里云中转，可能触发云厂商流量风控/投诉；需限速、限额、默认优先 IPv6 直连与出站做种，并遵守当地法律法规和版权要求；BT 中转端口不使用 80/443，便于与 Web 入口区分与单独关闭。

## 已确认决策（默认基线，2026-12-18）

| 事项 | 决策 |
| --- | --- |
| 定位 | 先自用私有化（单管理员，阿里云 Hub + 家里 NAS），接口与模块按可演进设计；平台化能力后置 |
| 部署位置 | 阿里云 Hub（中国大陆、备案域名、80/443 TLS，仅控制面/网关/中转元数据）+ 家里 NAS Agent（Docker 容器，大磁盘数据面）；原「Mac mini 本机 Docker 主节点」方案作废，Mac mini 仅作开发/Phase 0 测试机 |
| 数据面宿主 | 游戏数据与 TorrentSeedBox Service 容器只跑在 NAS；阿里云磁盘不存游戏数据 |
| Agent 形态与权限 | Docker 容器运行 Agent；挂载 `docker.sock`（建议经 docker-socket-proxy 限制 API 范围）；只管理带 `adep.*` 标签的容器/卷/网络；只挂载专属数据目录 `/volume1/adep`；不使用 privileged / host PID / host network |
| 鉴权 | 统一走 Hub 登录（OIDC/管理员白名单）；Service 不做独立管理员密码；网关注入签名身份头，Service 校验；公开路由 `/s/*`、`/catalog/*`、`/c/*`、`/healthz` 免登录 |
| 公网入口 | 主入口 `https://box.<域名>` 经 Hub 网关 + 隧道到 Service；管理 API 必须经 Hub 网关；目录发布默认同域 `https://box.<域名>/catalog/...` |
| BT 连通策略 | IPv6 直连优先（Phase 0 实测通过后启用，NAS 发布 6881 TCP/UDP）；阿里云固定 BT TCP 中转端口兜底（默认开启，限速 + 月度流量预算 + 可一键关闭）；BT UDP 中转 Phase 2 |
| 镜像构建 | Service 镜像由 adep-agent 本地 buildx 构建（经宿主机 Docker sock），Hub 不构建 Service 镜像 |
| 默认目录语言 | 仅 `zh_hans`；上游默认官方 `ZH_Hans_catalog.json`，可另配镜像源作为第二上游 |
| 发布语言与路径 | v1 仅发布 `zh_hans`：`/catalog/zh_hans/ZH_Hans_catalog.json` 与同目录 `catalog_diff.json` |
| 运行目录 | NAS 宿主机 `/volume1/adep/`（Agent 数据根，可配）；TorrentSeedBox Volume 挂载到容器 `/var/lib/torrentseedbox`（内含 `config/`、`data/`、`cache/`、`exports/`）；阿里云不落业务数据 |
| 端口 | Service HTTP `8080`（仅容器网络，经隧道/IPv6 发布）；BT `6881` TCP/UDP；Hub 443/80；Hub BT TCP 中转固定端口（建议 `16881`，可配） |
| 磁盘保护 | 数据卷剩余空间低于 `50 GB` 时暂停新任务并在界面提示，不自动删数据 |
| 数据清理 | 仅手动删除任务/数据（删除时可选是否删文件） |
| 导入已有数据做种 | 放到 Phase 1 后段 / Phase 2，接口与数据模型先保留 |
| 目录源访问控制 | 令牌前缀 `/c/{token}/...` 实现但默认关闭；公网暴露时一键开启并复制带令牌地址 |
| 落地节奏 | 先做 Phase 0 实测验证（带宽、IPv6、NAS Docker/buildx、Hub 基线），结果回填后再进入 Phase 1 编码 |

## Phase 0 需要实测回答的问题（不阻塞文档评审）

- 阿里云公网带宽规格（出/入方向）与月流量预算，决定 HTTP 分享、BT TCP 中转限速与是否升级带宽/加独立 relay。
- 家里公网 IPv6 是否可入站、地址是否稳定、路由器/NAS 防火墙能否放行 6881/8080。
- 家宽上行带宽，决定做种与分享能力上限。
- NAS 架构（arm64/amd64）、Docker 版本、buildx 可用性、磁盘剩余与文件系统（是否支持配额/快照）。
- NAS 访问 GitHub raw / Docker Hub 的出网情况与可用镜像加速。

## 后续可再确认（不阻塞 Phase 1 骨架）

- 外网分享域名、证书与是否需要同时暴露 IPv6 直连地址给客户端。
- 是否需要额外发布 EN/RU 等语言目录（模型与导出逻辑已支持，加配置即可）。
- 是否已有大量下载完成的游戏需要提前导入做种。
- BT TCP 中转的限速/月流量具体数值（Phase 0 后定）。