# TorrentSeedBox

面向 TorrentShopNX 游戏数据库的独立下载加速 / 做种盒子。

加载 TorrentShopNX 的游戏目录（magnet 链接），在 Web 界面选择游戏下载；下载中与下载完成后自动做种，为其他磁力 / 种子下载加速；管理已下载数据，并为完成的游戏生成可分享的 HTTP 下载链接。

同时支持**配置多个上游目录源**聚合成一份本地目录，并可**对外发布一个与 TorrentShopNX 客户端兼容的目录源地址**（含 `catalog_diff.json`），直接在客户端「自定义目录源」中填写使用。

> 当前状态：**规划阶段（仅文档，未落地代码）**。技术方案与需求边界以 `docs/` 为准，评审确认后再进入实现。

## 文档目录

| 文档 | 内容 |
| --- | --- |
| [01-requirements.md](docs/01-requirements.md) | 目标、用户场景、功能清单、非目标与待确认事项 |
| [02-tech-stack.md](docs/02-tech-stack.md) | 技术选型、候选方案对比、依赖与版本基线 |
| [03-architecture.md](docs/03-architecture.md) | 系统架构、多上游聚合、目录发布、核心流程、状态机、存储布局 |
| [04-data-model.md](docs/04-data-model.md) | SQLite 表结构、目录数据映射、发布字段映射、配置项 |
| [05-api-design.md](docs/05-api-design.md) | REST / WebSocket 接口、目录发布接口与 HTTP 分享协议 |
| [06-deployment.md](docs/06-deployment.md) | 部署形态、Docker、网络与安全、客户端配置步骤 |
| [07-roadmap.md](docs/07-roadmap.md) | 里程碑拆分与验收标准 |
| [08-adep-feasibility.md](docs/08-adep-feasibility.md) | adep 后端 + Vue 3 前端可行性评估与混合架构方案 |
| [09-adep-platform-extension-design.md](docs/09-adep-platform-extension-design.md) | 扩展 adep 平台源码：Hub + adep-agent 分布式节点、常驻服务、持久卷、L4 端口与流式网关（去掉本机 Seeder） |

## 与 TorrentShopNX 的关系

- 独立仓库、独立进程，不修改 TorrentShopNX 源码。
- 只复用它所用的公开目录数据库（`Langegen/switch-game-collection` 下的 `*_catalog.json`）与 magnet 链接。
- 上游不限于官方地址：可配置多个上游源（不同镜像、语言、提供方或本地文件），聚合去重成一份本地目录。
- 对外发布 `/catalog/{lang}/...` 目录源地址（含 `catalog_diff.json`），格式与客户端自定义目录源完全兼容，可直接填进 TorrentShopNX 设置中。