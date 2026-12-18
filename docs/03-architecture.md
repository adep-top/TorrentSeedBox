# 03 系统架构

## 总体形态

单进程模块化单体：一个 Python 进程内同时运行 **FastAPI Web 服务** 与 **libtorrent 引擎循环**，前端 SPA 作为静态资源由同一服务托管。对外只有两个端口：Web 端口与 BT 监听端口。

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
| `app/services/catalog.py` | 同步目录 JSON、规范化入库、搜索查询 | 远端失败时保留旧数据；写入使用临时表替换或事务 |
| `app/services/tasks.py` | 任务编排：创建、暂停、恢复、重校验、删除、导入 | 维护任务状态机与去重（按 infohash） |
| `app/services/shares.py` | 生成 / 撤销分享链接，统计下载 | 令牌随机不可枚举 |
| `app/services/settings.py` | 配置读写、运行时生效（限速等） | 写配置后热应用到引擎 |
| `app/services/stats.py` | 磁盘占用、会话速率、系统快照 | 定时采样 |
| `app/engine/session.py` | libtorrent session 生命周期、参数设置、alert 泵 | 独立线程 / asyncio executor 轮询 alert |
| `app/engine/handles.py` | 任务句柄封装：添加 magnet / torrent、状态读取、resume | 线程安全，句柄不跨层暴露 |
| `app/repo/` | SQLite 模型与查询 | games / tasks / shares / settings |
| `app/share/` | 公开分享路由、路径安全校验、Range 响应、限速 | 只读访问数据目录对应任务子目录 |
| `web/` | Vue 3 SPA 源码 | 构建产物输出到后端静态目录 |
| `config/` | 示例配置 | 真实配置在运行目录，不入库 |

## 核心流程

### 1. 目录同步

1. 触发：启动时若缓存过期、定时任务（默认每 12 小时）、或管理端手动点击。
2. 请求远端 catalog JSON（支持本地文件路径与自定义 URL）。
3. 流式解析 JSON 数组，逐条规范化：提取 `btih`（从 magnet 的 `xt=urn:btih:` 解析，统一为 40 位小写 hex，兼容 base32）、解析 `size` 文本、拼接多语言字段。
4. 写入 `games` 表（按 `topic_id` / `btih` upsert），更新 FTS 索引。
5. 全部成功后才更新 source 的同步时间与状态；失败则记录错误并保留旧数据。
6. 与任务表关联时只做运行时匹配（不把任务状态写回目录表）。

### 2. 开始下载与自动做种

1. 管理端 `POST /api/tasks`，提交 `game_id` 或直接 `magnet`。
2. services 查目录取 magnet，解析并规范化 infohash；若任务已存在则直接返回或恢复。
3. 在 `tasks` 写入 `queued` 记录，保存路径为 `data/<btih>/`（独立目录，避免文件名冲突）。
4. 调用引擎 `add_torrent(magnet, save_path, ...)`，状态进入 `fetching_metadata`。
5. 元数据就绪 → `downloading`，按当前全局限速与并发设置运行。
6. **下载完成即进入 `seeding`**：libtorrent 同一个 torrent 句柄在完成后自动继续上传，无需重建任务，这就是「自动做种」。
7. 用户暂停 → `paused`；恢复 → 回到下载或做种；删除 → 停止并从引擎移除，可选删除数据目录。
8. 对于**导入的已完成数据**：以 `seed_mode` 添加（跳过完整哈希校验直接做种），或先执行一次全量校验再进入 `seeding`（默认先校验，可配置为快速做种）。

### 3. 任务状态机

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

### 4. 持久化与恢复

- **SQLite（WAL）**：目录、任务元数据、分享链接、设置。
- **fastresume**：每 30 秒及任务状态变化 / 程序退出前，导出 libtorrent resume data 到 `state/<btih>.fastresume`；启动时优先用 fastresume 添加，失败再退回 magnet 重新获取元数据。
- **重启恢复**：启动时读取未删除任务，按状态恢复：下载中继续下载，做种中继续做种，暂停保持暂停。
- **状态快照**：内存字典保存实时速率 / 进度 / peers，由 alert 更新、定时写回 SQLite（约 15 秒一次，用于展示历史与异常退出后的近似值）。

### 5. HTTP 分享

1. 任务处于 `seeding`（或已完成且校验通过）时可创建分享：生成 128 bit 随机令牌，写入 `share_links`。
2. 公开地址 `/s/{token}`：返回该任务的种子文件列表与元数据（名称、大小、任务状态）。
3. 公开地址 `/s/{token}/{path}`：流式下载单个文件，支持 `HEAD` 与 `Range`（206 / 416），使用 `Content-Disposition` 输出原文件名。
4. 校验：令牌有效、未过期、下载次数未超限；路径经 `resolve()` 后必须仍位于该任务的保存目录内，防止目录穿越。
5. 可选限速：按令牌或全局限速，令牌桶实现，仅作用于分享流量，不影响 BT 上传。
6. 统计：下载次数、出站字节数累加；撤销即失效。

### 6. 并发与线程模型

- Uvicorn 单 worker（避免多进程重复启动 session）。
- libtorrent 的网络 IO 在其内部线程；Python 侧通过定时轮询 `session.pop_alerts()` 获取事件（约 0.5 秒一次），将状态更新写入内存快照。
- 控制操作（添加 / 暂停 / 删除）串行经过一把引擎锁，保证与 alert 处理不竞争。
- 耗时操作（目录解析写库、全量校验外的清理）放到 `asyncio.to_thread`，不阻塞 Web 请求。

## 存储布局

```
/config/
  config.toml                # 配置文件
  app.db                     # SQLite 主库（games / tasks / shares / settings）
  state/<btih>.fastresume    # 引擎恢复数据
/cache/
  catalog/<lang>.json        # 最近一次目录原文（离线可用）
/data/
  <btih>/...                 # 每个任务的种子内容（分享只读此目录）
```

- `/config` 需要备份；`/cache` 可删除重建；`/data` 体积最大，可按需清理。
- 删除任务时默认只删数据库记录与 state，数据目录由用户勾选后删除。

## 风险与对策

| 风险 | 对策 |
| --- | --- |
| 目录 JSON 体积大、拉取慢或失败 | 流式解析；本地缓存原文；失败保留旧库；可切本地文件源 |
| 冷门种子长时间无元数据 / 无 peer | 展示 peer 数与元数据等待状态；支持手动添加 tracker；可随时取消任务 |
| 磁盘写满 | 设置最低剩余空间阈值，低于阈值暂停新任务并告警 |
| 重启丢失进度 | fastresume 定时落盘 + 状态快照；启动自动恢复 |
| 公网暴露管理端与分享 | 管理端强制登录；分享令牌随机且可撤销；默认不暴露目录列表之外的写操作 |
| 大文件 HTTP 下载占满上行 | 分享并发与限速可配置；与 BT 上传限速分开统计 |