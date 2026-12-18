# TorrentSeedBox

面向 TorrentShopNX 游戏数据库的独立下载加速 / 做种盒子。

加载 TorrentShopNX 的游戏目录（magnet 链接），在 Web 界面选择游戏下载；下载中与下载完成后自动做种，为其他磁力 / 种子下载加速；管理已下载数据，并为完成的游戏生成可分享的 HTTP 下载链接。

同时支持**配置多个上游目录源**聚合成一份本地目录，并可**对外发布一个与 TorrentShopNX 客户端兼容的目录源地址**（含 `catalog_diff.json`），直接在客户端「自定义目录源」中填写使用。

> 当前状态：
>
> **规划阶段（仅文档，未落地代码）**
>
> 。技术方案与需求边界以 
>
> `docs/`
>
>  为准，评审确认后再进入实现。

## 文档目录



| 文档                                            | 内容                             |
| --------------------------------------------- | ------------------------------ |
| [01-requirements.md](docs/01-requirements.md) | 目标、用户场景、功能清单、非目标与待确认事项         |
| [02-tech-stack.md](docs/02-tech-stack.md)     | 技术选型、候选方案对比、依赖与版本基线            |
| [03-architecture.md](docs/03-architecture.md) | 系统架构、模块划分、核心流程、状态机、存储布局        |
| [04-data-model.md](docs/04-data-model.md)     | SQLite 表结构、目录数据映射、配置项          |
| [05-api-design.md](docs/05-api-design.md)     | REST / WebSocket 接口与 HTTP 分享协议 |
| [06-deployment.md](docs/06-deployment.md)     | 部署形态、Docker、网络与安全              |
| [07-roadmap.md](docs/07-roadmap.md)           | 里程碑拆分与验收标准                     |

## 与 TorrentShopNX 的关系



* 独立仓库、独立进程，不修改 TorrentShopNX 源码。

* 只复用它所用的公开目录数据库（`Langegen/switch-game-collection` 下的 `*_catalog.json`）与 magnet 链接。

* 默认读取中文目录 `ZH_Hans_catalog.json`，可同时配置多个上游源（不同镜像、语言、提供方或本地文件）。

* 对外发布的目录地址可直接填进 TorrentShopNX 的「自定义目录源」，格式与客户端完全兼容。