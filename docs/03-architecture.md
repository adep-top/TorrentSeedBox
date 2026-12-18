# 03 系统架构

## 总体形态

单进程模块化单体：一个 Python 进程内同时运行 **FastAPI Web 服务** 与 **libtorrent 引擎循环**，前端 SPA 作为静态资源由同一服务托管。对外只有两个端口：Web 端口与 BT 监听端口。

外部角色：管理浏览器（`/api`、WS、SPA）；TorrentShopNX 客户端（拉取 `/catalog/*` 发布的目录源）；下载客户端（`/s/*` 分享链接）；以及若干上游目录源（本工具主动抓取）。

```
┌──────────────────────────── 浏览器 / 下载客户端 ────────────────────────────┐
│  管理界面 SPA（目录 / 任务 / 分享 / 设置）        分享下载 GET /s/{token}    │
└───────────────────────────────┬─────────────────────────────────────────────┘
                                │ HTTP / WebSocket
┌───────────────────────────────▼─────────────────────────────────────────────┐
│                         TorrentSeedBox 进程                                  │
│                                                                             │
│  ┌──────────────┐   ┌────────────────┐   ┌──────────────┐  ┌─────────────┐  │
│  │ web/         │──▶│ services/      │──▶│ engine/      │  │ share/      │  │
│  │ 路由·鉴权·WS │   │ 目录·任务·分享 │   │ libtorrent   │  │ 令牌·Range  │  │
│  └──────────────┘   │ 设置·统计      │◀──│ 封装·告警    │  │ 限速·统计   │  │
│                     └───────┬────────┘   └──────┬───────┘  └──────┬──────┘  │
│                             │                   │                 │         │
│                     ┌───────▼───────────────────▼─────────────────▼──────┐  │
│                     │ repo/  SQLite(WAL) + 状态目录 + 数据目录           │  │
│                     └───────────────────────────────────────────────────┘  │
└───────────────────────────────┬─────────────────────────────────────────────┘
                                │ BT 协议 TCP/UDP 6881
                      DHT / Tracker / Peers（公网 swarm）
```

## 模块划分

| 目录 | 职责 | 关键点 |
| --- | --- | --- |
| `app/web/` | FastAPI 路由、认证依赖、WebSocket、静态前端、异常处理 | 不直接碰引擎，全部经 services |
| `app/services/catalog.py` | 管理多个上游目录源、同步、去重合并、搜索查询 | 上游失败隔离并保留旧数据；写入使用临时表替换或事务 |
| `app/services/catalog_publish.py` | 把聚合结果导出为客户端兼容的整包与 `catalog_diff.json` 快照 | 变化时才重新生成；原子替换 + 计算 ETag |
| `app/services/tasks.py` | 任务编排：创建、暂停、恢复、重校验、删除、导入 | 维护任务状态机与去重（按 infohash） |
| `app/services/shares.py` | 生成 / 撤销分享链接，统计下载 | 令牌随机不可枚举 |
| `app/services/settings.py` | 配置读写、运行时生效（限速等） | 写配置后热应用到引擎 |
| `app/services/stats.py` | 磁盘占用、会话速率、系统快照 | 定时采样 |
| `app/engine/session.py` | libtorrent session 生命周期、参数设置、alert 泵 | 独立线程 / asyncio executor 轮询 alert |
| `app/engine/handles.py` | 任务句柄封装：添加 magnet / torrent、状态读取、resume | 线程安全，句柄不跨层暴露 |
| `app/repo/` | SQLite 模型与查询 | games / catalog_sources / published / tasks / shares / settings |
| `app/catalog_http/` | 对外目录 HTTP 路由：整包、diff、ETag、304、可选令牌校验 | 只读已发布的快照文件，公开免登录 |
| `app/share/` | 公开分享路由、路径安全校验、Range 响应、限速 | 只读访问数据目录对应任务子目录 |
| `web/` | Vue 3 SPA 源码 | 构建产物输出到后端静态目录 |
| `config/` | 示例配置 | 真实配置在运行目录，不入库 |

## 核心流程

### 1. 多上游目录同步与聚合

1. **上游源（catalog_sources）**：可配置任意多个，每个源包含：名称、类型（`json_url` 远端 JSON / `local_file` 本地文件）、主地址与可选备用镜像地址列表、语言标签（`zh_hans` / `en` / `ru` ... 或 `auto`）、优先级（数值越小越优先）、启停开关、同步间隔（可为空跟随全局）、请求头（可选）。
2. **触发**：启动时（缓存过期）、定时任务（默认每 12 小时）、管理端手动「立即同步」（全部或单个源）。
3. **单源抓取**：按镜像顺序依次尝试，带 `If-None-Match` / `If-Modified-Since` 条件请求；304 直接跳过。超时、重试与失败原因记录在该源上，**单源失败不影响其他源**，且保留该源上次成功数据。
4. **解析与规范化**：流式解析 JSON 数组，逐条规范化：提取 `btih`（从 magnet 的 `xt=urn:btih:` 解析，统一为 40 位小写 hex，兼容 base32）、解析 `size` 文本大小、记录语言标签；无法解析的条目跳过并计数。
5. **去重合并（聚合规则）**：
   - 同一 `btih` 视为同一游戏，只保留一条逻辑记录；`source_ids` 记录所有提供过该游戏的源（来源追踪）。
   - 冲突时**按源优先级取主记录**（标题、封面、简介、磁力等整条采用优先级更高的源），低优先级源仅补充主记录缺失的空字段。
   - 若同一游戏在不同源里 `topic_id` 不同，保留主记录的 `topic_id` 作为对外标识，其他源的原值记入 `alt_topic_ids`。
   - 同一源内按 `topic_id` 去重（以最新出现的为准）。
   - 没有合法 magnet 的条目仍保留展示，但不参与下载与发布（可配置过滤）。
6. **原子入库**：所有源的结果合并完成后一次性替换目录快照（`catalog_version` 自增），期间查询继续读旧快照；每个源分别记录成功时间、条目数、错误。
7. 与任务表关联时只做运行时匹配（不把任务状态写回目录表）。

### 2. 目录发布（供 TorrentShopNX 客户端配置）

把聚合结果导出为客户端可直接使用的静态快照，兼容性规则来自 TorrentShopNX 源码：

- **目录 URL 结构**：每个语言一个目录，目录内含整包与 diff，客户端会自动派生 diff 地址：
  ```text
  /catalog/{lang}/ZH_Hans_catalog.json     ← 客户端「自定义目录源」填这个地址
  /catalog/{lang}/catalog_diff.json        ← 客户端自动请求同目录下的此文件
  ```
  整包文件名必须使用客户端可识别的命名，才能命中对应语言与缓存槽位：`ZH_Hans_catalog.json`、`EN_catalog.json`、`RU_catalog.json`、`ES_catalog.json`、`FR_catalog.json`、`DE_catalog.json`、`IT_catalog.json`、`PT_BR_catalog.json`；其他自定义语言用 `{LANG}_catalog.json`（客户端走 `CUSTOM` 缓存槽位，功能正常）。
- **整包格式**：JSON 数组，每个元素字段与客户端 `Game` 的 `from_json` 对齐（`title`、`title_id`、`size`、`magnet`、`topic_id`、`url`、`year`、`genre`、`developer`、`publisher`、`image_format`、`interface_lang`、`voice_lang`、`languages`、`cover`、`screenshots`、`description`、`multiplayer`、`update_version`、`version`、`titles`、`is_romset`、`content_type`）。原样透传上游字段值，不做改写；聚合不新增上游没有的字段。
- **导出规则**：按语言筛选参与发布的源（`lang` 匹配，`auto` 源并入默认语言），重新应用聚合优先级；保证导出的 `topic_id` 唯一——不同 infohash 撞上同一 `topic_id` 时，后加入者使用稳定前缀 `src{source_id}-{topic_id}`，并持久化映射，保证多次导出稳定、不破坏客户端增量匹配。
- **diff 格式**：
  ```json
  {
    "deleted_topic_ids": ["..."],
    "added_or_updated": { "zh_hans": [ /* 游戏对象数组 */ ] }
  }
  ```
  采取简化可靠策略：`added_or_updated[langKey]` 输出当前目录**全量**（客户端按 `topic_id` 全量 upsert），`deleted_topic_ids` 输出历史上曾被发布、但当前已不存在的 `topic_id`（墓碑集合）。这样无论客户端落后多少个版本都不会增量断链；客户端仍走 diff 流程并根据 ETag 判断是否需要重新下载。
- **语言键**：`added_or_updated` 同时写入全部已发布语言的键（内容与该语言目录一致），避免客户端因无法识别自定义文件名回退到 `ru` 时取不到数据。
- **ETag / 304 / HEAD**：整包与 diff 各自以发布字节的 SHA-256 生成强 ETag（`"sha256-..."`）与 `Last-Modified`；`If-None-Match` 命中返回 304 且无正文；支持 `HEAD`。`Cache-Control: no-cache`（允许缓存但每次校验）。
- **发布时机**：每次聚合成功且导出内容哈希变化时自动发布（也可在管理端手动「重新发布」）；文件先写入临时目录后原子替换，并记录 `published_at`、条目数、内容哈希与 ETag。
- **访问控制**：默认公开只读；可开启令牌前缀 `/c/{token}/{lang}/...`（填给客户端的 URL 带随机串，可随时轮换），或仅内网使用不暴露公网。
- **可复制地址**：管理端「目录发布」页展示每个语言的完整 URL、条目数、最近发布时间与「复制配置地址」按钮；`public_base_url` 可在设置中指定（反向代理 / 域名场景）。

### 3. 开始下载与自动做种

1. 管理端 `POST /api/tasks`，提交 `game_id` 或直接 `magnet`。
2. services 查目录取 magnet，解析并规范化 infohash；若任务已存在则直接返回或恢复。
3. 在 `tasks` 写入 `queued` 记录，保存路径为 `data/<btih>/`（独立目录，避免文件名冲突）。
4. 调用引擎 `add_torrent(magnet, save_path, ...)`，状态进入 `fetching_metadata`。
5. 元数据就绪 → `downloading`，按当前全局限速与并发设置运行。
6. **下载完成即进入 `seeding`**：libtorrent 同一个 torrent 句柄在完成后自动继续上传，无需重建任务，这就是「自动做种」。
7. 用户暂停 → `paused`；恢复 → 回到下载或做种；删除 → 停止并从引擎移除，可选删除数据目录。
8. 对于**导入的已完成数据**：以 `seed_mode` 添加（跳过完整哈希校验直接做种），或先执行一次全量校验再进入 `seeding`（默认先校验，可配置为快速做种）。

### 4. 任务状态机

```
queued ──▶ fetching_metadata ──▶ downloading ──▶ seeding
   │              │                   │              │
   │              ▼                   ▼              ▼
   └────────▶ checking ◀──────────── paused ◀────────┘
                  │                   │
                  ▼                   ▼
               seeding             (resume) ──▶ downloading / seeding
  任意状态 ──▶ error（带原因）   删除 ──▶ 移除记录（可选删数据）
```

- 状态映射：libtorrent 的 `checking_files / downloading_metadata / downloading / finished / seeding / paused / queued` 归一化为上表状态。
- `finished` 仅作瞬时态，短暂停留后进入 `seeding`。

### 5. 持久化与恢复

- **SQLite（WAL）**：目录、任务元数据、分享链接、设置。
- **fastresume**：每 30 秒及任务状态变化 / 程序退出前，导出 libtorrent resume data 到 `state/<btih>.fastresume`；启动时优先用 fastresume 添加，失败再退回 magnet 重新获取元数据。
- **重启恢复**：启动时读取未删除任务，按状态恢复：下载中继续下载，做种中继续做种，暂停保持暂停。
- **状态快照**：内存字典保存实时速率 / 进度 / peers，由 alert 更新、定时写回 SQLite（约 15 秒一次，用于展示历史与异常退出后的近似值）。

### 6. HTTP 分享

1. 任务处于 `seeding`（或已完成且校验通过）时可创建分享：生成 128 bit 随机令牌，写入 `share_links`。
2. 公开地址 `/s/{token}`：返回该任务的种子文件列表与元数据（名称、大小、任务状态）。
3. 公开地址 `/s/{token}/{path}`：流式下载单个文件，支持 `HEAD` 与 `Range`（206 / 416），使用 `Content-Disposition` 输出原文件名。
4. 校验：令牌有效、未过期、下载次数未超限；路径经 `resolve()` 后必须仍位于该任务的保存目录内，防止目录穿越。
5. 可选限速：按令牌或全局限速，令牌桶实现，仅作用于分享流量，不影响 BT 上传。
6. 统计：下载次数、出站字节数累加；撤销即失效。

### 7. 并发与线程模型

- Uvicorn 单 worker（避免多进程重复启动 session）。
- libtorrent 的网络 IO 在其内部线程；Python 侧通过定时轮询 `session.pop_alerts()` 获取事件（约 0.5 秒一次），将状态更新写入内存快照。
- 控制操作（添加 / 暂停 / 删除）串行经过一把引擎锁，保证与 alert 处理不竞争。
- 耗时操作（目录解析写库、全量校验外的清理）放到 `asyncio.to_thread`，不阻塞 Web 请求。

## 存储布局

本机默认运行根目录为 `/Volumes/data/TorrentSeedBox/`，其下即 `config/`、`data/`、`cache/`、`exports/`（容器内挂载为 `/config`、`/data`、`/cache`、`/exports`）：

```
/config/
  config.toml                # 配置文件
  app.db                     # SQLite 主库（games / catalog_sources / published / tasks / shares / settings）
  state/<btih>.fastresume    # 引擎恢复数据
/cache/
  catalog/<source_id>.json   # 各上游最近一次成功抓取的原文（离线可用）
/exports/                    # 对外发布的目录快照（可重建）
  zh_hans/ZH_Hans_catalog.json
  zh_hans/catalog_diff.json
  ...
/data/
  <btih>/...                 # 每个任务的种子内容（分享只读此目录）
```

- `/config` 需要备份；`/cache`、`/exports` 可删除重建。
- 发布快照生成后是只读文件，公开目录请求不查库；数据库只记录发布元数据（哈希、ETag、时间）。
- 删除任务时默认只删数据库记录与 state，数据目录由用户勾选后删除。

## 风险与对策

| 风险 | 对策 |
| --- | --- |
| 目录 JSON 体积大、拉取慢或失败 | 流式解析；本地缓存原文；失败保留旧库；可配主备镜像与本地文件源；多个上游互不影响 |
| 某个上游格式异常或字段缺失 | 单源解析错误只记该源失败；条目级容错跳过坏条目；聚合时缺失字段由低优先级源补齐 |
| 客户端增量更新断链 | diff 的 `added_or_updated` 采用当前全量 + 删除墓碑，不依赖客户端版本差；ETag 未变直接 304 |
| 导出 `topic_id` 冲突 | 撞号时使用稳定来源前缀并持久化映射，保证多次导出稳定 |
| 冷门种子长时间无元数据 / 无 peer | 展示 peer 数与元数据等待状态；支持手动添加 tracker；可随时取消任务 |
| 磁盘写满 | 设置最低剩余空间阈值，低于阈值暂停新任务并告警 |
| 重启丢失进度 | fastresume 定时落盘 + 状态快照；启动自动恢复 |
| 公网暴露管理端与分享 | 管理端强制登录；分享令牌随机且可撤销；默认不暴露目录列表之外的写操作 |
| 大文件 HTTP 下载占满上行 | 分享并发与限速可配置；与 BT 上传限速分开统计 |