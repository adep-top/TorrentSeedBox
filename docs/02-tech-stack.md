# 02 技术栈选型

## 结论

采用 **Python 3.11 + libtorrent 2.1 + FastAPI + SQLite + Vue 3 SPA** 的单进程模块化单体架构，Docker 为主要部署形态。

核心判断依据：做种能力完全取决于 BT 引擎质量，`libtorrent`（qBittorrent / Deluge 同款内核）在 DHT、µTP、ut_metadata、大文件做种与快速恢复上最成熟；Python 只承担控制面与 Web，性能瓶颈不在这里。

## 候选方案对比

| 方案 | BT 引擎 | 优点 | 缺点 | 结论 |
| --- | --- | --- | --- | --- |
| **A. Python + libtorrent** | libtorrent 2.1（C++ 内核，Python 绑定） | 做种 / 磁力 / DHT 行为最完整；PyPI 有 macOS arm64 与 manylinux x86_64/aarch64 wheel（本机实测 2.1.3 可直接安装）；开发效率高 | 镜像体积略大；多进程共享 session 不便（用单进程规避） | **采用** |
| B. Go + anacrolix/torrent | 纯 Go | 单二进制、内存占用小 | 做种策略与元数据获取成熟度弱于 libtorrent；需要 Go 代码量更多；range / 丰富状态需自己补 | 备选 |
| C. Node + WebTorrent | webtorrent | 前后端同语言 | 10 GB+ 大文件与长时间做种稳定性一般，内存与文件存储需额外处理 | 不选 |
| D. 封装 TorrServer | TorrServer | 现成流媒体服务 | 做种与任务管理控制弱，不满足数据管理与分享链接要求 | 不选 |

## 技术栈明细

### 后端

| 组件 | 选型 | 说明 |
| --- | --- | --- |
| 运行时 | Python 3.11 | 3.11 的 libtorrent / pydantic 生态 wheel 最齐；避免用到 3.14 带来的轮子缺失风险 |
| 包管理 | uv | 生成 `pyproject.toml` + `uv.lock`，安装快、可复现 |
| BT 引擎 | python-libtorrent 2.1.x | 进程内 `lt.session`；alert 轮询驱动状态机；支持 `seed_mode` 与 fastresume |
| Web 框架 | FastAPI + Uvicorn | 同步控制面接口简单，WebSocket 原生支持；Pydantic v2 校验 |
| 数据访问 | SQLAlchemy 2 + SQLite（WAL） | 单文件、零运维；目录表加 FTS5 做搜索；任务与分享状态持久化 |
| 定时与后台 | asyncio 后台任务（内置，不额外引入调度器） | 目录定时同步、fastresume 落盘、状态快照 |
| 配置 | `config.toml` + `TSB_*` 环境变量覆盖 | 敏感项（登录密码哈希、代理凭据）不写入仓库；遵循环境变量/`~/.config` 引用原则 |
| 密码哈希 | argon2-cffi | 管理端账号 |
| 测试 / 质量 | pytest、pytest-asyncio、ruff、mypy | 单元测试 + 本地小种子互传的集成测试 |

### 前端

| 组件 | 选型 | 说明 |
| --- | --- | --- |
| 框架 | Vue 3 + TypeScript + Vite | 生态成熟、上手成本低 |
| 状态 | Pinia | 任务与目录状态 |
| 组件库 | Naive UI | 表格、虚拟列表、上传/进度组件齐全，主题定制方便 |
| 实时更新 | WebSocket（1 s 节流快照） | REST 负责操作，WS 推送任务进度与系统速率 |
| 交付形态 | 静态构建产物由 FastAPI 托管 | 单端口部署，无需单独前端服务 |

### 运行与部署

- Docker Compose（多阶段构建：Node 构建前端 → Python 运行时镜像），挂载 `/config`、`/data`、`/catalog`。
- 同时支持本机 `uv run` 直接启动（macOS 开发/个人使用）。
- 端口：Web `8080`；BT 监听 `6881`（TCP + UDP，可配置）。

## 关键设计约束

1. **单进程守护 BT session**：libtorrent session 不做多进程共享；所有任务操作经服务层串行化到一个引擎封装。Web 与引擎同进程，控制面 IO 都很轻，不存在扩展瓶颈。
2. **引擎回调不做重活**：alert 处理只更新内存快照和标记脏数据，SQLite 写入与 fastresume 导出由后台任务批量完成。
3. **HTTP 分享流式传输**：不把大文件读入内存，使用文件流 + Range 响应；限速在响应流层实现。
4. **目录数据可重建**：目录表本质是缓存，任何时候可以从远端 JSON 重新同步；任务表与分享表是用户数据，需要备份。
5. **目录发布走静态快照**：对外发布的整包与 diff 由后台在聚合结果变化时原子生成并落盘，公开请求直接读快照文件并比对 ETag，不在请求路径上查库或合并。