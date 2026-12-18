# TorrentSeedBox

面向 TorrentShopNX 游戏数据库的独立下载加速 / 做种盒子。

加载 TorrentShopNX 的游戏目录（magnet 链接），在 Web 界面选择游戏下载；下载中与下载完成后自动做种，为其他磁力 / 种子下载加速；管理已下载数据，并为完成的游戏生成可分享的 HTTP 下载链接。

- 支持**配置多个上游目录源**聚合成一份本地目录，并可**对外发布与 TorrentShopNX 客户端兼容的目录源地址**（含 `catalog_diff.json`）。
- 采用 **阿里云 Hub（adep 控制面扩展）+ 家里 NAS 上的 adep-agent 工作节点 + TorrentSeedBox Service** 架构：游戏数据只落在 NAS 大磁盘，阿里云只做轻量控制面、网关与固定 BT TCP 中转；不再需要用户手工维护本机 Seeder。
- 管理统一走 Hub 登录；优先 IPv6 直连（Phase 0 实测通过后启用）；BT TCP 中转兜底（限速 + 月流量预算 + 可关闭）。

> 当前状态：**规划与验证阶段（仅文档，未落地业务代码）**。文档已完成一轮质疑式审查与三轮澄清并统一为 v2；下一步先执行 **Phase 0 实测验证**（见 [docs/11-phase0-validation.md](docs/11-phase0-validation.md)），通过后再进入 Phase 1 编码。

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
| [11-phase0-validation.md](docs/11-phase0-validation.md) | Phase 0 实测清单：阿里云带宽、家宽上行、IPv6 入站、NAS Docker/buildx、Hub 基线、判定门槛与记录模板 |

## 当前默认基线（摘要）

| 项目 | 决策 |
| --- | --- |
| 定位 | 先自用私有化（单管理员，阿里云 + 家里 NAS），预留平台化模块边界 |
| 部署 | 阿里云 Hub（中国大陆、备案域名、80/443 TLS）+ 家里 NAS adep-agent（Docker 容器） |
| 数据面 | TorrentSeedBox Service 容器只跑在 NAS；数据在 `/volume1/adep` 的 Volume；阿里云不存游戏数据 |
| 鉴权 | 统一走 Hub 登录；网关剥离伪造头并注入 HMAC 签名头；Service 只校验签名，不做独立管理员密码 |
| BT | IPv6 直连优先（Phase 0 通过后）；阿里云固定 `16881/tcp` 中转兜底（限速/月预算/可关）；UDP 中转 Phase 2 |
| 构建 | Agent 本地 buildx 构建 Service 镜像；不依赖 registry；仅本机架构 |
| 目录源 | 默认仅 `zh_hans`；发布 `/catalog/zh_hans/ZH_Hans_catalog.json` 与同目录 `catalog_diff.json`，客户端直接填自定义目录源 |
| 节奏 | Phase 0 实测 → 回填参数 → Phase 1 编码；当前不写代码 |

## 与 TorrentShopNX 的关系

- 独立仓库、独立进程，不修改 TorrentShopNX 源码。
- 只复用它所用的公开目录数据库（`Langegen/switch-game-collection` 下的 `*_catalog.json`）与 magnet 链接。
- 上游不限于官方地址：可配置多个上游源（不同镜像、语言、提供方或本地文件），聚合去重成一份本地目录。
- 对外发布 `/catalog/{lang}/...` 目录源地址（含 `catalog_diff.json`），格式与客户端自定义目录源完全兼容，可直接填进 TorrentShopNX 设置中。