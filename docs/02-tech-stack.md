# 02 技术栈选型（v2）

## 结论

采用 **「adep Hub 控制面（阿里云）+ adep-agent 工作节点（家里 NAS，Docker 容器）+ TorrentSeedBox Service（容器化 Python 数据面）+ Vue 3 SPA」** 的分层方案。

- 控制面：直接基于 adep 平台源码（Bun + TypeScript + Elysia + Drizzle + SQLite/PG，控制台 Nuxt/Vue 3 + Naive UI），新增节点/服务/卷/隧道/构建等域。
- 工作节点：新增 `packages/agent`（TypeScript + Bun 编译为单文件二进制并打成 Docker 镜像），容器内挂载宿主机 Docker 通道与专属数据目录。
- 数据面：TorrentSeedBox 仍是 **Python 3.11 + libtorrent 2.1 + FastAPI + SQLite(WAL)** 的常驻容器，挂载节点本地大磁盘 Volume；前端为 Vue 3 + TypeScript + Vite + Naive UI，构建产物由 Service 自身托管。
- 公网入口：复用阿里云现有 1Panel OpenResty（不再新起 Caddy）+ 反向隧道；IPv6 直连为主数据路径（Phase 0 已通过，地址动态）；**BT TCP 固定端口中转降级为实验项（默认关闭，Phase 1 不验收）**；Hub 不代理大文件（阿里云出方向实测 ~3.6 Mbps）。

做种能力完全取决于 BT 引擎质量。`libtorrent`（qBittorrent / Deluge 同款内核）在 DHT、µTP、ut_metadata、大文件做种与快速恢复上最成熟；adep 的云函数沙箱（10–60s、128MB、无入站网络、无文件系统）与 50MB 对象存储不适合数据面，必须由常驻 Service 承担。

## 分层技术栈

### 1. 阿里云 Hub（基于 adep 源码扩展）

| 组件 | 选型 | 说明 |
| --- | --- | --- |
| 运行时 | Bun + TypeScript | 沿用 adep 现有后端宿主；`adep serve` 可本地跑 |
| API 框架 | Elysia | 沿用 adep 现有 HTTP/WS 栈 |
| 数据库 | Drizzle ORM + SQLite（单机默认）/ PostgreSQL（可选） | Hub 只存节点、Service、Volume、BuildJob、端口与事件等元数据；不存游戏数据 |
| 控制台 | Nuxt 4 / Vue 3 + Naive UI | 沿用 adep 控制台；新增「工作节点」「服务」「存储卷」「构建」面板 |
| 登录鉴权 | adep 现有 OIDC/账号体系 + 管理员白名单 | TorrentSeedBox 复用平台登录，不自建管理员密码 |
| 边缘/网关 | **现有 1Panel OpenResty**（复用 80/443，不新增 Caddy）+ Hub gateway 扩展 | `adep.<域名>`/`box.<域名>` 转发、TLS、透传 Range/304/WS；不做响应缓冲；大文件分享默认直连 IPv6（Hub 代理 `share.hub_proxy_enabled=false`） |
| 隧道汇聚 | `server/domains/tunnel` 或独立进程 `adep-hub-relay` | Phase 1 可同机进程，独立部署留作 Phase 2/3 |
| 镜像/制品 | 无内置 registry（Phase 1） | Agent 本地构建并 `--load`；跨节点镜像同步/外部 registry 后置 |
| CLI | 扩展现有 `packages/cli` | `adep nodes ...`、`adep services ...`、`adep agent join` |

### 2. adep-agent（NAS 工作节点）

| 组件 | 选型 | 说明 |
| --- | --- | --- |
| 语言/交付 | TypeScript + Bun，`bun build --compile` 或直接 Bun 镜像 | 打成 Linux Docker 镜像运行在 NAS；协议类型与 Hub 共享 `@adep/types` |
| 容器运行时 | 宿主机 Docker Engine（经 `docker.sock` / socket-proxy） | 只操作带 `adep.*` 标签的容器/卷/网络；兼容 Podman 作为后续 |
| 镜像构建 | 容器内置 docker CLI + buildx 插件，经宿主机 Docker sock 调用 BuildKit | `docker buildx build --load`；缓存与宿主 BuildKit/独立 buildkitd 卷结合；不依赖外部 registry |
| 网络 | 出站 WSS 到 Hub 443；管理容器接入专属 bridge 网络 `adep-net` | 与 Service 容器同网络按容器名互访，默认不向宿主机/LAN 暴露端口；IPv6 直连端口由 Docker 显式发布（实测 `-p [::]` 为 IPv6-only；需 LAN IPv4 时加 `0.0.0.0` 双绑定）；路由侧动态放行 NAS IPv6 |
| Volume | 宿主机 `/vol1/adep/volumes/<name>` 目录卷（可配；实测 `/vol1` 可用约 395 GB，`/vol02` CIFS 5 TB 不作默认） | 配额/快照（btrfs 快照）放 Phase 2，Phase 1 用目录 + 用量统计 + 删除保护 |
| 安全收敛 | 建议 `docker-socket-proxy` 限制 API 端点；Agent 容器非 privileged、无 host network/PID；数据目录白名单 | 挂 docker.sock 仍具较高权限（已接受的自用风险），文档明确边界 |
| 可观测 | 容器日志环形缓冲 + 批量上报；CPU/内存/磁盘采样；心跳 | Hub 只存短期日志与指标聚合 |

### 3. TorrentSeedBox Service（数据面容器）

| 组件 | 选型 | 说明 |
| --- | --- | --- |
| 运行时 | Python 3.11 | libtorrent/pydantic 生态 wheel 齐全；本机已验证 3.11 可装 |
| 包管理 | uv | `pyproject.toml` + `uv.lock` |
| BT 引擎 | python-libtorrent 2.1.x | 进程内 `lt.session`；alert 轮询驱动状态机；支持 `seed_mode` 与 fastresume |
| Web 框架 | FastAPI + Uvicorn（单 worker） | REST + WebSocket；Pydantic v2 校验 |
| 数据访问 | SQLAlchemy 2 + SQLite（WAL） | 单文件、零运维；`games` 表加 FTS5 搜索；数据落在 Service Volume |
| 定时与后台 | asyncio 后台任务 | 目录定时同步、fastresume 落盘、状态快照 |
| 鉴权 | 校验 Hub 网关签名头（HMAC + 时间窗），不维护独立管理员密码；**Phase 1a 共享密钥**（Hub `BOX_GATEWAY_SECRET` = Agent `ADEP_GATEWAY_SECRET`，Agent 按 `secretRefs` 注入） | 公开路由白名单放行；管理 API 拒绝无签名/伪造请求；公开 `/s/*` 校验 `X-Adep-Direct-Base` 短签名 |
| 配置 | 配置文件 + `TSB_*` 环境变量 | 敏感值只走环境变量/挂载 secret/配置文件引用，不入仓库 |
| 前端 | Vue 3 + TypeScript + Vite + Pinia + Naive UI | 构建产物由 Service 托管；路由 `/games` 等，`/catalog/*` 留给目录源 |
| 测试/质量 | pytest、pytest-asyncio、ruff、mypy | 单元测试 + 小种子互传集成测试 |

### 4. 运行与交付

- Hub：复用阿里云现有 `/opt/adep`（`adep-app`，`127.0.0.1:3000` + 1Panel OpenResty 80/443；不新起 Caddy；Phase 1 不启用 relay 监听）；安全组 80/443 已通、`16881/tcp` 已放行并实测可达（**实验项默认关闭，Phase 1 不监听**）；available 内存 ~656 MiB、根盘可用 ~9.2 GB，扩展需控制内存；域名沿用现有 `adep.<域名>`/`box.<域名>`；两张证书（`*.jajabjbj.top`、`adep.top`/`*.adep.top`）均已续期至 2027-03-18 并外部验证；服务域名定为 `box.adep.top`（已解析到 Hub，`*.adep.top` 覆盖）。上游 `zh_hans` 主源使用自建 Gitea 镜像，仍支持 `local_file`/多上游。
- Agent：NAS 上 Docker Compose（`adep-agent` + 可选 `docker-socket-proxy`），宿主机目录 `/vol1/adep` 挂到 Agent；一次性加入令牌注册；NAS 为 amd64、Debian 12、Docker 28.5.2 / buildx 0.29.1；宿主机需配合路由器动态 IPv6 放行（Phase 1 提供脚本）。**镜像需重建含 1a 单元 R（http 流）**。
- Service 源码与镜像：源码落本仓 `service/`（FastAPI + libtorrent + Vue 3）；构建上下文由 adep CLI/脚本打包 tar 调 Hub `POST /api/v1/projects/:projectId/builds`；由 Agent 在 NAS 上 buildx 构建（Phase 0 冒烟 0.85 s，`linux/amd64`）；标签 `adep/<project>-<service>:<releaseId>`，固定在本机启动。**D9 实测结论（2026-12-19，见 13/12）**：基础镜像 `python:3.11-slim-bookworm`（NAS 本地已有），apt 默认源可用，pip 固定清华源 `PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple`（阿里云备用；默认 PyPI 的 `files.pythonhosted.org` 下载轮子超时），`libtorrent==2.1.3` manylinux x86_64 轮子可装且 `lt.session()` 可用，npm 用 npmmirror，前端 builder 用本地已有 `oven/bun:1.3.14-alpine`（构建阶段拉 npm）；临时两阶段 Dockerfile buildx 构建成功（16s），不需预构建基础镜像兜底。
- 开发环境：Mac mini 可用于写代码、跑单测与本地构建；Phase 0 已完成（2026-12-18，结论「调整后 Go」）；不作为生产数据面。

## 候选方案对比（数据面 BT 引擎）

| 方案 | BT 引擎 | 优点 | 缺点 | 结论 |
| --- | --- | --- | --- | --- |
| **A. Python + libtorrent** | libtorrent 2.1（C++ 内核，Python 绑定） | 做种 / 磁力 / DHT 行为最完整；PyPI 有 macOS arm64 与 manylinux x86_64/aarch64 wheel；开发效率高 | 镜像体积略大；多进程共享 session 不便（单进程规避） | **采用** |
| B. Go + anacrolix/torrent | 纯 Go | 单二进制、内存占用小 | 做种策略与元数据获取成熟度弱于 libtorrent；代码量更多 | 备选 |
| C. Node + WebTorrent | webtorrent | 前后端同语言 | 10 GB+ 大文件与长时间做种稳定性一般 | 不选 |
| D. 封装 TorrServer | TorrServer | 现成流媒体服务 | 做种与任务管理控制弱，不满足数据管理与分享链接要求 | 不选 |

## 关键设计约束

1. **单进程守护 BT session**：libtorrent session 不做多进程共享；所有任务操作经服务层串行化到一个引擎封装。Uvicorn 单 worker。
2. **引擎回调不做重活**：alert 处理只更新内存快照和标记脏数据，SQLite 写入与 fastresume 导出由后台任务批量完成。
3. **HTTP 分享流式传输**：不把大文件读入内存，使用文件流 + Range 响应；限速在响应流层实现。**默认直连 Service IPv6（宿主 18080）**，不经 Hub；仅在显式开启 Hub 代理（默认关闭）时经隧道零缓冲转发，且受阿里云出方向 ~3.6 Mbps 限制。
4. **目录数据可重建**：目录表本质是缓存，可从远端 JSON 重新同步；任务表与分享表是用户数据，需要备份。
5. **目录发布走静态快照**：整包与 diff 由后台在聚合结果变化时原子生成并落盘，公开请求直接读快照文件比对 ETag，不在请求路径上查库合并、不 gzip。
6. **双库职责分离**：Hub DB 只存平台资源与状态，不镜像游戏/任务数据；TorrentSeedBox 的 SQLite 是业务唯一真源，浏览器经 Hub 网关直接调 Service API。
7. **Phase 1 最小闭环优先**：Phase 1 双线并行——平台线只清 P0 验证债（D1/D1b/D2/D3/D9），业务线 S1–S6 完整拆分但先交付 M1 最小 Web 单游戏端到端切片；只实现单节点、单 Service、目录卷、HTTP 网关（管理/元数据/目录）、Agent buildx 与 IPv6 直连；**BT TCP 中转（16881）降级为实验项（默认关闭、不进 1c）**；多节点调度、UDP、计费、Bridge、K8s 后置。