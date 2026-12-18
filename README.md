# TorrentSeedBox

面向 TorrentShopNX 游戏数据库的独立下载加速 / 做种盒子。

加载 TorrentShopNX 的游戏目录（magnet 链接），在 Web 界面选择游戏下载；下载中与下载完成后自动做种，为其他磁力 / 种子下载加速；管理已下载数据，并为完成的游戏生成可分享的 HTTP 下载链接。

- 支持**配置多个上游目录源**聚合成一份本地目录，并可**对外发布与 TorrentShopNX 客户端兼容的目录源地址**（含 `catalog_diff.json`）。
- 采用 **阿里云 Hub（adep 控制面扩展）+ 家里 NAS 上的 adep-agent 工作节点 + TorrentSeedBox Service** 架构：游戏数据只落在 NAS 大磁盘，阿里云只做轻量控制面、网关与固定 BT TCP 中转；不再需要用户手工维护本机 Seeder。
- 管理统一走 Hub 登录；默认 IPv6 直连为主数据路径（Phase 0 已通过，需路由器动态 IPv6 放行 + Agent 上报地址）；Hub 不代理大文件（阿里云出方向实测 ~3.6 Mbps）；BT TCP 中转兜底（默认 1024 kbps / 100 GB 月预算，安全组 16881 已放行并实测可达，relay 服务 Phase 1 实现，可关闭）；上游目录使用已就绪的 Gitea `zh_hans` 镜像（仍支持多上游/本地文件）。

> 当前状态：**Phase 0 已完成（2026-12-18，结论：调整后 Go）；Phase 1 前置项已基本就绪**——阿里云安全组 `16881/tcp` 已放行并实测连通；路由器动态 IPv6 放行（`tsb_nas6` 集合 + `TSB-NAS-*` 规则）已安装并实测 `18080/tcp`、`6881/tcp` 外部可达；自建 Gitea 上游目录镜像已发布，NAS 拉取整包约 0.23 s；`*.jajabjbj.top`（18:02）与 `adep.top`/`*.adep.top`（18:34）两张证书均已在 2026-12-18 续期成功并外部验证，有效期均至 **2027-03-18**；`box.adep.top` 已解析到 Hub，作为 Phase 1 服务域名。仍只做文档与准备，未落地业务代码。实测与前置项记录见 [docs/11-phase0-validation.md](docs/11-phase0-validation.md)。

## 文档目录

| 文档 | 内容 |
| --- | --- |
| [01-requirements.md](docs/01-requirements.md) | 目标、定位边界、场景、功能清单、非目标、约束与已确认决策基线（v2） |
| [02-tech-stack.md](docs/02-tech-stack.md) | 分层技术选型：adep Hub / Agent（Docker 容器 + buildx）/ Service（Python + libtorrent + Vue 3） |
| [03-architecture.md](docs/03-architecture.md) | Hub + Agent + Service 总体架构、核心流程、鉴权、IPv6 直连、BT TCP 中转、目录发布、状态机、存储布局 |
| [04-data-model.md](docs/04-data-model.md) | Hub 数据表、TorrentSeedBox SQLite 表、配置项、发布字段映射、节点本地状态 |
| [05-api-design.md](docs/05-api-design.md) | Hub 管理 API、Agent 隧道协议、Service API、网关签名头、目录/分享/中转接口 |
| [06-deployment.md](docs/06-deployment.md) | 阿里云 Hub 与 NAS Agent 部署、Compose 示意、IPv6/中转配置、安全设计、备份运维 |
| [07-roadmap.md](docs/07-roadmap.md) | Phase 0 验证门、Phase 1 单节点最小闭环与十条端到端验收、Phase 2/3 |
| [08-adep-feasibility.md](docs/08-adep-feasibility.md) | 历史记录：adep 平台硬约束与源码证据（混合 Seeder 结论已被 09 取代） |
| [09-adep-platform-extension-design.md](docs/09-adep-platform-extension-design.md) | adep 平台扩展设计：Agent 容器、Service/Volume、隧道、入口与鉴权、Agent 端 buildx、代码落点、分期、风险 |
| [10-review-and-decisions.md](docs/10-review-and-decisions.md) | 主动审查发现、三轮澄清问答、最终决策、需修改文档清单 |
| [11-phase0-validation.md](docs/11-phase0-validation.md) | Phase 0 实测结果与判定：阿里云带宽/内存/磁盘、家宽上行、IPv6 入站与动态地址、NAS Docker/buildx、Hub 基线、上游/证书/安全组、调整后 Go 与前置动作 |

## 当前默认基线（摘要）

| 项目 | 决策 |
| --- | --- |
| 定位 | 先自用私有化（单管理员，阿里云 + 家里 NAS），预留平台化模块边界 |
| 部署 | 阿里云复用现有 `/opt/adep`（`adep-app` + 1Panel OpenResty，80/443；不新增 Caddy）+ 家里 NAS adep-agent（Docker 容器，`/vol1/adep`，amd64） |
| 数据路径 | 游戏数据与 Service 容器只跑在 NAS；数据在 `/vol1/adep`（实测可用 ~395 GB）；阿里云不存游戏数据、不代理大文件；HTTP 分享默认 `http://[IPv6]:18080/s/...` 直连 |
| 鉴权 | 统一走 Hub 登录；网关剥离伪造头并注入 HMAC 签名头；Service 只校验签名，不做独立管理员密码；Hub 文件代理默认关闭 |
| BT | IPv6 直连优先（`ipv6_direct=true`，有条件；路由器动态放行已安装、待 Agent 上报地址）；阿里云固定 `16881/tcp` 中转兜底（1024 kbps / 100 GB，安全组已放行并实测端口可达，relay 服务待 Phase 1 实现，可关）；UDP 中转 Phase 2 |
| 构建 | Agent 本地 buildx 构建 Service 镜像（NAS 实测 0.85 s，linux/amd64）；Hub 不构建 Service 镜像 |
| 目录源 | 默认仅 `zh_hans`；**Gitea 自建镜像已就绪**：`https://git.a.jajabjbj.top:6602/a/switch-game-collection/raw/branch/main/zh_hans/ZH_Hans_catalog.json`（同目录 `catalog_diff.json`；NAS 实测整包 0.23 s，与上游 git blob 一致）。仍支持多上游与 `local_file`；发布 `/catalog/zh_hans/ZH_Hans_catalog.json` 与同目录 `catalog_diff.json`，客户端直接填自定义目录源 |
| 节奏 | Phase 0 已完成 → 前置项已基本就绪（16881 已验证、动态 IPv6 放行已安装、Gitea 上游已发布、两张通配证书均已续期至 2027-03-18，`box.adep.top` 已解析到 Hub）→ Phase 1 编码；当前不写业务代码 |

## 与 TorrentShopNX 的关系

- 独立仓库、独立进程，不修改 TorrentShopNX 源码。
- 只复用它所用的公开目录数据库（`Langegen/switch-game-collection` 下的 `*_catalog.json`）与 magnet 链接。
- 上游不限于官方地址：可配置多个上游源（不同镜像、语言、提供方或本地文件），聚合去重成一份本地目录。
- 对外发布 `/catalog/{lang}/...` 目录源地址（含 `catalog_diff.json`），格式与客户端自定义目录源完全兼容，可直接填进 TorrentShopNX 设置中。