# 01 需求与范围

## 背景

TorrentShopNX 使用公开目录数据库分发游戏磁力链接，客户端直接从公网 swarm 下载。热门老种或冷门资源常因缺少做种者而速度缓慢。本项目做一个常驻的「做种盒子」：把目录里的游戏下载到本地并持续做种，同时把完成的文件通过 HTTP 分享出去。

## 目标

1. **加载游戏数据库（多上游）**：配置多个上游目录源地址（不同镜像、不同语言、不同提供方或本地文件），同步、去重合并成一份本地目录，本地检索、分页展示。
2. **对外发布目录源**：把聚合后的目录发布为一个 TorrentShopNX 客户端可直接配置的自定义目录源 URL（兼容客户端整包、`catalog_diff.json`、ETag/304 规则）。
3. **Web 选游戏下载**：在浏览器里搜索、筛选、一键开始下载。
4. **自动做种**：任务开始即参与上传；下载完成后自动保持做种，无需人工干预；重启后自动恢复。
5. **数据管理**：查看任务与磁盘占用，暂停 / 恢复 / 重新校验 / 导入已有数据 / 删除（可选是否删文件）。
6. **HTTP 分享**：为已完成的任务生成带随机令牌的下载链接，支持断点续传（Range），可撤销、可设过期时间。

## 用户场景

| 场景 | 流程 |
| --- | --- |
| 加速冷门游戏 | 在目录中搜索游戏 → 点击下载 → 下载完成后持续做种 → 其他人从该节点获取数据 |
| 已有数据入库 | 指向已下载好的目录 → 匹配种子并校验 → 直接进入做种 |
| 分享给朋友 / 设备 | 对已完成任务生成 HTTP 链接 → 对方浏览器或 Switch 直接下载，支持断点续传 |
| 多上游合并 | 配置官方 GitHub 源、镜像源、自建源或本地目录文件；同步后按 infohash 去重合并，任一上游失败不影响其他源 |
| 给其他客户端提供目录源 | 在 TorrentShopNX 中把目录源 URL 改成本工具发布的地址，客户端按原有逻辑拉取整包与增量 diff，无需改客户端 |
| 日常运维 | 查看总上传/下载速率、分享率、磁盘剩余；清理不需要的任务与数据 |

## 功能清单

### P0（首版必备）

- 多上游目录源：增删改查多个上游（URL 或本地文件、语言标签、优先级、启停、主备镜像地址）；手动 / 定时同步；单源失败隔离并保留上次成功数据。
- 聚合发布：按语言合并去重生成对外目录 JSON 与 `catalog_diff.json`，提供可复制的客户端配置 URL；支持 ETag / 304、按需更新、访问令牌开关。
- 目录浏览：关键词搜索、按类型/语言/大小筛选、分页、封面与详情。
- 下载任务：添加、暂停、恢复、删除；显示进度、速率、peer 数、上传量、分享率。
- 自动做种：下载完成自动进入做种；全局上传/下载限速；连接端口、DHT、PeX、LSD、UPnP/NAT-PMP 配置。
- 持久化与恢复：任务、快照、fastresume 落盘；程序重启后恢复任务。
- 管理：存储占用统计、删除任务可选保留/删除数据。
- HTTP 分享：令牌链接、文件列表、Range 断点续传、撤销、过期时间、下载次数与流量统计。
- 管理端登录认证。

### P1（增强）

- 导入本机已有数据（目录扫描 + infohash 匹配或手动指定任务）并快速做种。
- 分享限速、单链接最大下载次数、可选访问密码。
- 任务级限速、队列与并发上限、顺序下载。
- WebSocket 实时刷新；移动端适配。
- 多语言目录合并去重（同一 `topic_id` / infohash 只保留一条）。

### P2（后续）

- 多用户与权限、TOTP 二次验证。
- RSS / 自动订阅规则自动下载。
- 上传量排行、做种健康度（可用性）统计。
- 反向代理场景下的 HTTPS 与域名分享。

## 非目标

- 不做游戏安装、解压、NSZ 转换或推送到 Switch 的功能（那是 TorrentShopNX 客户端的事）。
- 不做站点爬虫，只消费现成目录 JSON 与磁力链接。
- 不内置任何游戏内容，不修改目录数据。
- 不做 BT 协议自研，直接使用成熟引擎。

## 约束与前提

- 目录数据来自 `https://raw.githubusercontent.com/Langegen/switch-game-collection/refs/heads/main/ZH_Hans_catalog.json`（另有 RU/EN/ES/FR/DE/IT/PT_BR 等），上游不限于此，可配任意兼容格式的地址。
- 客户端自定义目录源的兼容规则（已从 TorrentShopNX 源码确认）：
  - 整包为 JSON 数组，条目字段与 `Game` 结构一致（`title`、`size`、`magnet`、`topic_id`、`url`、`year`、`genre`、`developer`、`publisher`、`image_format`、`interface_lang`、`voice_lang`、`languages`、`cover`、`screenshots`、`description`、`multiplayer`、`update_version`、`version`、`titles`、`is_romset`、`content_type`、`title_id`）。
  - 客户端自动把目录 URL 同目录下的 `catalog_diff.json` 作为增量地址；两者都支持 `If-None-Match` 返回 304。
  - 客户端通过 URL 里的文件名识别语言与缓存槽位：`ZH_Hans_catalog`、`EN_catalog`、`RU_catalog`、`ES_catalog`、`FR_catalog`、`DE_catalog`、`IT_catalog`、`PT_BR_catalog`；其他文件名走 `CUSTOM` 槽位、语言键回退为 `ru`。
  - diff 文件结构：`{"deleted_topic_ids": [...], "added_or_updated": {"<langKey>": [game...]}}`；客户端按 `topic_id` 做新增/更新/删除。
- 目录条目字段：`title`、`size`、`magnet`、`topic_id`、`url`、`year`、`genre`、`developer`、`publisher`、`image_format`、`interface_lang`、`voice_lang`、`multiplayer`、`cover`、`screenshots`、`description`，可能含 `titles`。
- 单游戏体积通常在数 GB 到十几 GB，存储与上传带宽是主要资源约束。
- 需要公网可达才能有效做种（至少端口映射或公网服务器）。

## 待确认事项

1. 部署位置：常驻本机 Mac，还是 Linux 服务器 / Docker？是否要求 7×24 在线？
2. 是否需要公网访问 Web 界面与分享链接（决定是否配反向代理、域名、HTTPS、端口映射）。
3. 默认目录语言（中文 `ZH_Hans` 是否足够），是否需要同时合并多语言。
4. 下载目录放在哪块盘、预留多少空间、是否设自动清理阈值。
5. 是否已有下载完成的游戏目录需要首版就支持导入做种。
6. 对外发布的目录地址是否需要公网可访问、是否需要访问令牌（路径前缀带随机串）或仅内网/局域网使用。
7. 上游与对外发布需要哪些语言（例如只发布 `ZH_Hans` 还是同时发布 EN/RU 等）。